"""Copy mode of the conmux client (X3.4).

``PageCache`` keeps the history pages of one pane: lines are fetched from
the server by absolute number (SCROLLBACK_REQ, at most ``PAGE_LINES`` per
request, page-aligned) and kept in a bounded LRU (``PAGES_KEPT`` per pane).
A page the view needs and does not have is asked for once; until it
arrives its lines show as loading, and the arrival redraws the view. A
page is asked for again only when it was cut at the live top when it
came and a line past that cut is needed now.

``CopyView`` is the copy mode of a pane view (``client_app.PaneView``
derives from it). Entering it freezes the view at its absolute first line
(``view_top``): output goes on underneath, the status line counts the new
lines. The copy cursor moves over the visible rows and up into history;
selections are pairs of absolute ``(line, col)``, so they stay on their
text while the pane scrolls. Keys::

    arrows, h j k l     move (Shift+arrow starts or extends a selection)
    PgUp / PgDn         a page up / down
    Home / End, 0 / $   start / end of the line
    g / G               top of history / bottom of the screen
    w / b               next / previous word
    / and ?             regex search down / up (the server searches the
                        whole history); n / N next hit / the other way;
                        the hits are highlighted
    Space or v          start (or drop) a selection
    V                   select whole lines
    [ and ] (Alt+Up / Alt+Down)
                        previous / next prompt, from the shell's OSC 133 marks
                        (``conmux shell-init``)
    o                   select the output of the command at the cursor
    Enter or y          copy and leave
    Esc or q            leave

Mouse: a drag selects (and enters copy mode), a double click selects a
word, a triple click a line, the wheel scrolls. The text of a selection is
made by the server (``copy-range``: soft-wrapped rows joined, trailing
blanks dropped, wide glyphs whole), not from the cells the client holds;
the client hands it to ``App.copy`` (OSC 52).
"""
import collections
import time

from console_ui.widgets_term import TerminalView, _word_class

from conmux import proto as P

__all__ = ["PageCache", "CopyView", "CopyState", "word_forward", "word_backward",
           "PAGE_LINES", "PAGES_KEPT", "SEARCH_HITS"]

#: history lines per page request (and per cached page)
PAGE_LINES = 256
#: pages kept per pane (least recently used dropped first)
PAGES_KEPT = 64
#: hits one search request asks for
SEARCH_HITS = 500
#: search requests one ``n`` may chain when the hits returned are all on
#: the wrong side of the cursor
_SEARCH_ROUNDS = 4
#: seconds between clicks of a triple click
TRIPLE_CLICK_SECS = 0.4
#: lines a word motion looks at before it gives up
_WORD_LINES = 200


class PageCache(object):
    """The history pages of one pane (see the module text).
    ``request(first, count)`` sends the request and returns its id (None
    when it could not be sent). An entry is ``[page, data]`` where data is
    whatever ``arrived`` was given (None for a page the server refused)."""

    def __init__(self, request, page_lines=PAGE_LINES, keep=PAGES_KEPT):
        self.request = request
        self.page_lines = page_lines
        self.keep = keep
        self.pages = collections.OrderedDict()    # page -> [first, end, data]
        self.wanted = {}                           # req -> page
        self.pending = set()                       # pages asked for
        self.sent = 0                              # requests sent (tests, stats)

    def clear(self):
        self.pages.clear()
        self.wanted.clear()
        self.pending.clear()

    def lookup(self, line, top):
        """The data of the page holding ``line`` when it holds the line,
        else None; a missing page (or one cut before ``line``) is asked for
        unless it is already on its way. ``top`` is the pane's live top:
        no line at or past it is in history."""
        page = line // self.page_lines
        e = self.pages.get(page)
        if e is not None:
            self.pages.move_to_end(page)
            if e[2] is None:
                return None                         # refused: never asked again
            if e[0] <= line < e[1]:
                return e[2]
            if line < e[0] or line >= top:
                return None                         # before the oldest line
        self._ask(page, top)
        return None

    def _ask(self, page, top):
        if page in self.pending:
            return
        first = page * self.page_lines
        count = min(self.page_lines, max(1, top - first))
        req = self.request(first, count)
        if req is None:
            return
        self.sent += 1
        self.wanted[req] = page
        self.pending.add(page)

    def loading(self, line):
        return line // self.page_lines in self.pending

    def arrived(self, req, first, end, data):
        """The answer to ``req``: lines ``first .. end - 1``. True when it
        was one of ours."""
        page = self.wanted.pop(req, None)
        if page is None:
            return False
        self.pending.discard(page)
        self.pages[page] = [first, end, data]
        self.pages.move_to_end(page)
        while len(self.pages) > self.keep:
            self.pages.popitem(last=False)
        return True

    def failed(self, req):
        page = self.wanted.pop(req, None)
        if page is None:
            return False
        self.pending.discard(page)
        if page not in self.pages:
            self.pages[page] = [0, 0, None]
            while len(self.pages) > self.keep:
                self.pages.popitem(last=False)
        return True


# ---- motions (pure: ``get(line)`` is the row's glyph list or None) -------------------

def _cls(ch, i):
    c = ch[i]
    if c == "" and i > 0:
        c = ch[i - 1]
    return _word_class(c)


def word_forward(get, line, col, hi):
    """``(line, col)`` of the start of the next word after ``(line, col)``,
    at most ``hi`` (the last line); a row not at hand counts as empty."""
    ch = get(line) or []
    n = len(ch)
    k = _cls(ch, col) if col < n else 0
    i = col
    if k:
        while i < n and (ch[i] == "" or _cls(ch, i) == k):
            i += 1
    while i < n and _cls(ch, i) == 0:
        i += 1
    if i < n:
        return line, i
    for nl in range(line + 1, min(hi, line + _WORD_LINES) + 1):
        ch = get(nl) or []
        for i in range(len(ch)):
            if ch[i] != "" and _cls(ch, i):
                return nl, i
        if not ch:
            return nl, 0
    return min(hi, line + 1), 0 if line < hi else col


def word_backward(get, line, col, lo):
    """``(line, col)`` of the start of the word before ``(line, col)``, at
    least line ``lo``."""
    start = line
    while True:
        ch = get(line) or []
        i = min(col, len(ch)) - 1
        while i >= 0 and (ch[i] == "" or _cls(ch, i) == 0):
            i -= 1
        if i >= 0:
            k = _cls(ch, i)
            while i > 0 and (ch[i - 1] == "" or _cls(ch, i - 1) == k):
                i -= 1
            return line, i
        if line <= lo or start - line >= _WORD_LINES:
            return line, 0
        line -= 1
        col = 1 << 20


class CopyState(object):
    """What copy mode keeps besides the view's cursor and selection."""

    __slots__ = ("entry_top", "line_mode", "anchor", "needle", "backward", "hits",
                 "searching")

    def __init__(self, top):
        self.entry_top = top        # live top when copy mode began
        self.line_mode = False      # V: whole lines
        self.anchor = None          # first line of a line selection
        self.needle = None
        self.backward = True
        self.hits = {}              # line -> [(x, cells)] of the last search
        self.searching = False


class CopyView(TerminalView):
    """A ``TerminalView`` with conmux's copy mode (see the module text).
    ``client`` is the ``ClientApp`` and ``pane`` the pane id (set by the
    subclass); the source is a ``client_app.PaneSource``."""

    view_top = None                 # absolute first line while in copy mode
    copy = None                     # CopyState while in copy mode
    _clicks = None                  # (time, x, y, count) of the last presses

    # ---- entering and leaving -------------------------------------------------------
    def enter_copy_mode(self):
        if self.copy_mode or self.source is None:
            return
        TerminalView.enter_copy_mode(self)
        src = self.source
        self.copy = CopyState(src.top)
        self.view_top = src.top - self.scroll
        self.client.copy_changed(self)

    def exit_copy_mode(self):
        was = self.copy_mode
        TerminalView.exit_copy_mode(self)
        self.copy = None
        self.view_top = None
        if was:
            self.source.bump()
            self.client.copy_changed(self)

    def new_lines(self):
        """Lines that came into history since copy mode began."""
        st = self.copy
        return max(0, self.source.top - st.entry_top) if st is not None else 0

    # ---- the frozen view ------------------------------------------------------------
    def _bounds(self):
        src = self.source
        return src.top - self._history(src), src.top + max(0, src.rows - 1)

    def _sync_view(self):
        """``view_top`` and ``scroll`` agree, within the history held."""
        src = self.source
        top = src.top
        lo = top - self._history(src)
        vt = top - self.scroll if self.view_top is None else self.view_top
        vt = max(lo, min(top, vt))
        if vt != self.view_top:
            self.view_top = vt
        if top - vt != self.scroll:
            object.__setattr__(self, "scroll", top - vt)

    def first_line(self):
        if self.copy_mode and self.view_top is not None and self.source is not None:
            self._sync_view()
            return self.view_top
        return TerminalView.first_line(self)

    def scroll_by(self, n):
        TerminalView.scroll_by(self, n)
        if self.copy_mode and self.source is not None:
            self.view_top = self.source.top - self.scroll

    def draw(self, scr, t, app, focused):
        src = self.source
        if self.copy_mode and src is not None and self.view_top is not None:
            self._sync_view()
            st = self._st
            if st.top is not None and st.top != src.top:
                st.rows = None              # the live top moved: every row again
                st.top = src.top
        TerminalView.draw(self, scr, t, app, focused)

    def _draw_row(self, cells, src, line, x, y, w, sel):
        st = self.copy
        if st is not None and line < src.top:
            if src.history_row(line) is None and src.loading(line):
                text = "loading…"[:w]
                cells(x, y, list(text) + [" "] * (w - len(text)), ["textMuted"] * w,
                      [self.bg] * w, [0] * w)
                return
        hits = st.hits.get(line) if st is not None else None
        if hits:
            def marked(x0, y0, ch, fg, bg, at, _cells=cells):
                fg, bg = list(fg), list(bg)
                for hx, n in hits:
                    for k in range(max(0, hx), min(w, hx + max(1, n))):
                        fg[k], bg[k] = "accentFg", "accent"
                _cells(x0, y0, ch, fg, bg, at)
            cells = marked
        TerminalView._draw_row(self, cells, src, line, x, y, w, sel)

    # ---- moving ---------------------------------------------------------------------
    def _text(self, line):
        r = self._line_row(self.source, line)
        return None if r is None else r[0]

    def goto(self, line, col, extend=False):
        """Move the copy cursor to ``(line, col)`` (clamped), the view
        following; ``extend`` starts a selection when there is none."""
        src = self.source
        if src is None or not self.copy_mode:
            return
        lo, hi = self._bounds()
        old = self.copy_cursor
        line = max(lo, min(hi, line))
        col = max(0, min(self.w - 1, col))
        self.copy_cursor = (line, col)
        st = self.copy
        if extend and self.selection is None and old is not None:
            self.selection = (old, old)
        if self.selection is not None:
            if st.line_mode:
                a = st.anchor
                self.selection = ((min(a, line), 0), (max(a, line), max(0, self.w - 1)))
            else:
                self.selection = (self.selection[0], (line, col))
        self._sync_view()
        vt = self.view_top
        if line < vt:
            vt = line
        elif line >= vt + self.h:
            vt = line - self.h + 1
        self.view_top = max(lo, min(src.top, vt))
        self._sync_view()

    def _move_copy(self, dl, dc, shift, line=None, col=None):
        cur = self.copy_cursor
        if cur is None:
            return
        self.goto(cur[0] + dl if line is None else line, cur[1] + dc if col is None else col,
                  shift)

    def _line_end(self, line):
        ch = self._text(line)
        if not ch:
            return 0 if ch is not None else self.w - 1
        n = len(ch)
        while n > 0 and ch[n - 1] in (" ", ""):
            n -= 1
        return max(0, min(self.w - 1, n - 1))

    def page(self, d):
        cur = self.copy_cursor
        n = max(1, self.h - 1) * d
        self._sync_view()
        lo, _hi = self._bounds()
        self.view_top = max(lo, min(self.source.top, self.view_top + n))
        self.goto(cur[0] + n, cur[1])

    # ---- selecting ------------------------------------------------------------------
    def toggle_selection(self, lines=False):
        st = self.copy
        cur = self.copy_cursor
        if self.selection is not None and st.line_mode == lines:
            self.selection = None
            st.line_mode = False
            return
        st.line_mode = lines
        if lines:
            st.anchor = cur[0]
            self.selection = ((cur[0], 0), (cur[0], max(0, self.w - 1)))
        else:
            self.selection = (cur, cur)

    def copy_args(self):
        """The ``copy-range`` arguments of the selection, or None."""
        sel = self._norm_sel()
        if sel is None:
            return None
        (l0, c0), (l1, c1) = sel
        args = {"pane": self.pane, "line0": l0, "line1": l1}
        if self.copy is not None and self.copy.line_mode:
            args["lines"] = True
        else:
            args["col0"] = c0
            args["col1"] = c1 + 1
        return args

    def copy_selection(self):
        """Ask the server for the selection's text (it goes to the
        clipboard when it comes) and leave copy mode."""
        args = self.copy_args()
        if args is not None:
            self.client.copy_range(args)
        self.exit_copy_mode()

    # ---- searching ------------------------------------------------------------------
    def ask_search(self, backward):
        st = self.copy
        app = self.client
        text = app.input_box("Search up" if backward else "Search down",
                             "Regular expression (n: next, N: back):", "")
        if not text or self.copy is not st:
            return
        st.needle = text
        st.backward = backward
        self.search(backward)

    def search(self, backward, start=None, rounds=0):
        """Jump to the next hit of the copy state's needle from the cursor
        (``backward``: towards older lines); the request is answered in a
        REPLY, handled without blocking the loop."""
        st = self.copy
        if st is None or not st.needle or (st.searching and not rounds):
            return
        cur = self.copy_cursor
        flags = P.SB_REGEX | (P.SB_BACKWARD if backward else 0)
        if st.needle == st.needle.lower():
            flags |= P.SB_ICASE                     # smart case
        st.searching = True
        line = cur[0] if start is None else start

        def done(ok, result):
            if self.copy is not st:
                return
            st.searching = False
            if not ok:
                self.client.flash("search: %s" % (result.get("message") or result.get("error")))
                return
            self._search_result(st, backward, cur, result, rounds)
        if not self.client.search(self.pane, st.needle, max(0, line), flags, SEARCH_HITS, done):
            st.searching = False

    def _search_result(self, st, backward, cur, result, rounds):
        hits = [h for h in result.get("hits", ()) if len(h) >= 4 and h[0] == self.pane]
        if backward:
            cand = [h for h in hits if (h[1], h[2]) < cur]
        else:
            cand = [h for h in hits if (h[1], h[2]) > cur]
        if not cand:
            nxt = result.get("next")
            if nxt is not None and rounds < _SEARCH_ROUNDS:
                self.search(backward, start=nxt, rounds=rounds + 1)
                return
            self.client.flash("not found: %s" % st.needle)
            return
        h = cand[0]                 # forward: oldest first; backward: newest first
        marks = {}
        for _p, line, x, cells in hits:
            marks.setdefault(line, []).append((x, cells))
        st.hits = marks
        self.goto(h[1], h[2])
        self.source.bump()
        self.client.invalidate()
        self.client.copy_changed(self)

    # ---- shell integration (X7.4) -----------------------------------------------------
    def prompt_jump(self, step):
        """Move the copy cursor to the previous (``step`` -1) or next (+1)
        prompt, found by the server from the pane's OSC 133 marks."""
        st = self.copy
        cur = self.copy_cursor
        if st is None or cur is None:
            return

        def done(res):
            if self.copy is not st:
                return
            line = res.get("line")
            if line is None:
                self.client.flash("no %s prompt in this pane (marks come from conmux shell-init)"
                                  % ("earlier" if step < 0 else "later"))
                return
            self.goto(line, 0)
            self.client.invalidate()
            self.client.copy_changed(self)
        self.client.command("prompt-mark", {"pane": self.pane, "line": cur[0],
                                            "dir": "prev" if step < 0 else "next"}, done)

    def select_output(self):
        """Select the lines of the output of the command at the copy cursor
        (``y`` copies them)."""
        st = self.copy
        cur = self.copy_cursor
        if st is None or cur is None:
            return

        def done(res):
            if self.copy is not st:
                return
            l0, l1 = res.get("line0"), res.get("line1")
            if l0 is None or l1 is None:
                return
            st.line_mode = True
            st.anchor = l0
            self.selection = ((l0, 0), (l1, max(0, self.w - 1)))
            self.goto(l1, 0)
            self.client.flash("output selected: %d line%s, y copies it"
                              % (l1 - l0 + 1, "" if l1 == l0 else "s"))
            self.client.invalidate()
            self.client.copy_changed(self)
        self.client.command("command-output", {"pane": self.pane, "line": cur[0]}, done)

    # ---- keys -----------------------------------------------------------------------
    def _copy_key(self, key, app):
        if not isinstance(key, str) or self.copy is None:
            return True
        st = self.copy
        cur = self.copy_cursor
        if key in ("ESCAPE", "q"):
            self.exit_copy_mode()
            return True
        if key in ("ENTER", "y"):
            self.copy_selection()
            return True
        if key in (" ", "v"):
            self.toggle_selection(False)
            return True
        if key == "V":
            self.toggle_selection(True)
            return True
        if key in ("/", "?"):
            self.ask_search(key == "?")
            return True
        if key in ("n", "N"):
            if st.needle:
                self.search(st.backward if key == "n" else not st.backward)
            return True
        if key in ("[", "ALT_UP", "]", "ALT_DOWN"):
            self.prompt_jump(-1 if key in ("[", "ALT_UP") else 1)
            return True
        if key == "o":
            self.select_output()
            return True
        lo, hi = self._bounds()
        vi = {"h": "LEFT", "j": "DOWN", "k": "UP", "l": "RIGHT", "0": "HOME", "$": "END"}
        key = vi.get(key, key)
        shift = key.startswith("SHIFT_")
        base = key[6:] if shift else key
        moves = {"UP": (-1, 0), "DOWN": (1, 0), "LEFT": (0, -1), "RIGHT": (0, 1)}
        if base in moves:
            self._move_copy(moves[base][0], moves[base][1], shift)
        elif base == "PGUP":
            self.page(-1)
        elif base == "PGDN":
            self.page(1)
        elif base == "HOME":
            self.goto(cur[0], 0, shift)
        elif base == "END":
            self.goto(cur[0], self._line_end(cur[0]), shift)
        elif key == "g":
            self.goto(lo, 0)
        elif key == "G":
            self.goto(hi, 0)
        elif key == "w":
            self.goto(*word_forward(self._text, cur[0], cur[1], hi))
        elif key == "b":
            self.goto(*word_backward(self._text, cur[0], cur[1], lo))
        return True

    def on_paste(self, text, app):
        if self.copy_mode:
            return True                 # nothing reaches the pane from copy mode
        return TerminalView.on_paste(self, text, app)

    # ---- mouse ----------------------------------------------------------------------
    def on_click(self, app, lx, ly, btn=0):
        now = time.monotonic()
        c = self._clicks
        n = c[3] + 1 if (c is not None and now - c[0] <= TRIPLE_CLICK_SECS
                         and (c[1], c[2]) == (lx, ly)) else 1
        object.__setattr__(self, "_clicks", (now, lx, ly, n))
        if self.copy is not None:
            self.copy.line_mode = False
        TerminalView.on_click(self, app, lx, ly, btn)
        if n >= 3 and (btn or 0) == 0 and self._st.mouse_btn is None:
            line, _col = self._cell_at(lx, ly)
            self.enter_copy_mode()
            st = self.copy
            if st is not None:
                st.line_mode = True
                st.anchor = line
                self.selection = ((line, 0), (line, max(0, self.w - 1)))
                self.copy_cursor = (line, 0)
                self._drag_sel = True       # the release keeps it

    def _select_word(self, lx, ly):
        TerminalView._select_word(self, lx, ly)
        if self.selection is not None:
            sel = self.selection
            self.enter_copy_mode()
            self.selection = sel
            self.copy_cursor = sel[1]
            self._drag_sel = True

    def on_drag(self, app, lx, ly):
        TerminalView.on_drag(self, app, lx, ly)
        if (self.selection is not None and self._drag_sel and not self.copy_mode
                and self._st.mouse_btn is None):
            sel = self.selection
            self.enter_copy_mode()
            self.selection = sel
            self.copy_cursor = sel[1]
