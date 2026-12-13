"""
widgets_term.py -- a terminal grid as a widget (conmux plan, U6.1).

``TerminalView`` draws a cell grid that something else keeps: a VT emulator
(``console_ui.vt``), a client's mirror of a remote pane (``cellcodec.Mirror``
through ``MirrorSource``), a recording being replayed. It never parses
terminal output itself and never imports the emulator; what it reads is the
small ``GridSource`` protocol below.

GridSource (duck type; ``GridSource`` is a base class with the optional
members filled in)::

    cols, rows      int: the grid size (``rows`` is the height)
    row(y)          (ch, fg, bg, at) of row y, 0 <= y < rows: four lists of
                    one entry per column in Screen vocabulary (a glyph per
                    cell, a wide glyph followed by "", colours as role names
                    or "#rrggbb" -- never None --, attribute bits). A row may
                    be longer or shorter than ``cols``; the view cuts or
                    pads it to its own width. The view does not keep or
                    change the lists.
    cursor()        (x, y, visible, shape): shape None or DECSCUSR 0-6
    gen             int, grows whenever a row changes
    top             int, absolute line number of row 0; grows by one for
                    every line that scrolls into history
    epoch           compared with ==; changes when everything drawn so far is
                    void (resize, alternate screen, reset, style compaction)
    rows_since(g)   iterable of the y whose row changed after generation g
                    (default: every row, correct but slow)

    optional, for scrolling back:
    history         int, lines available above ``top`` (default 0)
    history_row(n)  (ch, fg, bg, at) of absolute line n, top - history <= n
                    < top; None while it is not at hand (a remote source asks
                    for the page and bumps ``gen`` when it arrives)

    optional:
    frozen          True while the grid is in the middle of an update that
                    must be shown whole (synchronized output, mode 2026):
                    the view then shows again what it drew last and reads
                    nothing (default False). The source ends it; a view
                    that has nothing kept, or that moved, draws the grid as
                    it is.
    blit(ch, fg, bg, at, base, stride, nrows, width, only)
                    write live rows straight into the four cell lists of a
                    ``Screen`` in frame mode, as ``row(y)`` through
                    ``Screen.cells`` would: row y < ``nrows``, its first
                    ``width`` columns, to the cells from ``base + y *
                    stride`` on; ``only`` is None or the list of the y to
                    write. True when it did; False, or no such method, and
                    the view writes the rows itself (``_draw_row``, the
                    reference for what a row looks like).
    failed          True once the emulator behind the source failed (a
                    panic in the native core, ``vt_core``): every read of it
                    raises RuntimeError from then on. The view draws blank
                    rows and reads nothing (default False). A RuntimeError
                    from a draw after which ``failed`` is True is taken the
                    same way; any other error goes on to the caller.

Drawing. ``App`` composes every frame from the desktop up, so the view
writes its whole rectangle every frame. It keeps the cells it wrote per row
and copies them back with four slice assignments; only rows the source
reports through ``rows_since`` (plus the rows a scroll of ``top`` brought
in) are read with ``row(y)`` and written with ``Screen.cells``, one call per
row. A changed epoch, size, position, scroll offset or selection redraws
every row. Outside ``App``'s frame mode, or when a clip cuts the view, every
row is written with ``Screen.cells`` and nothing is kept. A source with a
``blit`` writes the live rows to draw itself, in one call for the frame;
selected rows, history lines and a view that keeps nothing stay with
``row(y)`` and ``Screen.cells``, which is what a row must look like.

Events. While focused the view forwards keys, pastes and mouse events to
``sink(event)`` instead of handling them; the sink returns True when it took
the event. Shapes (mouse cells are view-local)::

    "a", "ENTER", "CTRL_C", "SHIFT_UP", ...      a key, as App delivers it
    ("PASTE", text)
    ("MOUSE_DOWN", x, y, btn)  ("MOUSE_DRAG", x, y, btn)  ("MOUSE_UP", x, y, btn)
    ("MOUSE_WHEEL_UP", x, y, None)  ("MOUSE_WHEEL_DOWN", x, y, None)

A mouse event the sink does not take selects text (left button: drag; a
double click selects a word); the wheel scrolls into history. Keys in
``view_keys`` never reach the sink (Shift+PgUp / Shift+PgDn: copy mode).
In copy mode (scrolled back, or ``enter_copy_mode()``) the view keeps every
key: arrows, PgUp/PgDn, Home/End move a copy cursor, Space starts or drops
a selection, Shift+move extends it, Enter or "y" copies (``App.copy``) and
leaves, Escape or "q" leaves. ``copy_text()`` returns the selection, so
``App.copy_key`` works as for any text widget. ``capture`` can be installed
as ``App.key_capture`` to give the view the keys the app would otherwise
take first (Tab, F10, Alt+letter, Ctrl+C, Ctrl+Q) while it has focus.
"""
from .actions import widget_action
from .screen import REVERSE
from .widgets import Widget

__all__ = ["GridSource", "MirrorSource", "TerminalView"]


class GridSource(object):
    """Base class for a grid a ``TerminalView`` draws (see the module text).
    A subclass provides ``cols``, ``rows``, ``row(y)``, ``gen``, ``top``,
    ``epoch`` and ``cursor()``; ``rows_since``, ``history`` and
    ``history_row`` have working defaults here."""

    cols = 0
    rows = 0
    gen = 0
    top = 0
    epoch = 0
    history = 0
    frozen = False
    failed = False

    def row(self, y):
        raise NotImplementedError

    def cursor(self):
        return (0, 0, False, None)

    def rows_since(self, gen):
        return range(self.rows)

    def history_row(self, line):
        return None


class MirrorSource(GridSource):
    """A ``cellcodec.Mirror`` as a ``GridSource``: rows are expanded with
    ``cellcodec.screen_table`` / ``expand_row``, colours through
    ``palette`` (256 ``"#rrggbb"``, xterm defaults when None), the default
    colours as the roles ``fg`` / ``bg``. ``epoch`` also moves when the
    mirror takes a keyframe (its style table is then a new list), so a view
    redraws whole after one. Set ``palette`` and call ``reset_table()`` to
    change colours."""

    def __init__(self, mirror, palette=None, fg="text", bg="winBg"):
        self.mirror = mirror
        self.palette = palette
        self.fg, self.bg = fg, bg
        self._table = None
        self._tkey = None
        self._epoch = 0

    def reset_table(self):
        """Forget the expanded style table (after a palette change)."""
        self._table = None
        self._tkey = None
        self._epoch += 1

    def _check(self):
        m = self.mirror
        key = (m.epoch, id(m.styles))
        if key != self._tkey:
            if self._tkey is not None:
                self._epoch += 1
            self._tkey = key
            self._table = None
        return m

    @property
    def cols(self):
        return self.mirror.cols

    @property
    def rows(self):
        return self.mirror.height

    @property
    def gen(self):
        return self.mirror.gen

    @property
    def top(self):
        return self.mirror.top

    @property
    def epoch(self):
        self._check()
        return self._epoch

    def row(self, y):
        from .cellcodec import expand_row, screen_table
        m = self._check()
        self._table = screen_table(m.styles, self.palette, self.fg, self.bg, self._table)
        r = m.rows[y]
        return expand_row(r[0], r[1], self._table)

    def cursor(self):
        # DECSCUSR 0 is "the terminal's default": None leaves the shape to
        # the terminal (Screen.cursor_shape), which is the same thing
        x, y, visible, shape = self.mirror.cursor
        return x, y, visible, (shape or None)

    def rows_since(self, gen):
        return [y for y, r in enumerate(self.mirror.rows) if r[2] > gen]


class _State(object):
    """What the last draw left behind (kept off the widget's attributes so
    a frame does not count as a widget write, see ``Widget.__setattr__``)."""

    __slots__ = ("key", "gen", "top", "rows", "mouse_btn", "clicked", "wheel_copy",
                 "place", "cur")

    def __init__(self):
        self.key = None             # what a full redraw depends on
        self.gen = None
        self.top = None
        self.rows = None            # per view row: (ch, fg, bg, at) as written
        self.place = None           # where and how ``rows`` were drawn
        self.cur = None             # the source's cursor at that draw
        self.mouse_btn = None       # button of a press the sink took
        self.clicked = False        # a press, until the release or a drag
        self.wheel_copy = False     # copy mode was entered by the wheel


def _word_class(c):
    if not c or c.isspace():
        return 0
    if c.isalnum() or c in "_-./~:@%+=#?&":
        return 1
    return 2


class TerminalView(Widget):
    """A ``GridSource`` drawn into the widget's rectangle (see the module
    text). ``fg`` / ``bg`` colour what the source does not cover (a view
    larger than the grid, a history line not at hand)."""

    kind = "terminal"
    stretch = "both"
    #: More keys the view handles itself, never sent to the sink: key ->
    #: method (a subclass hook). Shift+PgUp / Shift+PgDn are the actions
    #: ``term.page_up`` / ``term.page_down``.
    view_keys = {}
    #: Keys ``capture`` lets through to the app.
    pass_keys = ()
    #: Lines one wheel step scrolls.
    wheel_lines = 3
    #: Let the source write its live rows itself when it can (``blit`` of
    #: the GridSource protocol). False: every row through ``_draw_row``, as
    #: in a subclass that overrides ``_draw_row``.
    use_blit = True

    def __init__(self, x, y, w, h, source=None, sink=None, fg="text", bg="winBg",
                 name=None, tooltip=None, hidden=False):
        super().__init__(x, y, w, h, focusable=True, name=name, tooltip=tooltip,
                         frame="none", hidden=hidden)
        self.source = source
        self.sink = sink
        self.fg, self.bg = fg, bg
        self.scroll = 0             # lines above live (0 = the live grid)
        self.selection = None       # ((line, col), (line, col)): anchor, end
        self.copy_mode = False
        self.copy_cursor = None     # (line, col) in copy mode
        object.__setattr__(self, "_st", _State())

    # ---- geometry -----------------------------------------------------------
    def _history(self, src):
        h = getattr(src, "history", 0) or 0
        return h if getattr(src, "history_row", None) is not None else 0

    def first_line(self):
        """Absolute line number shown on the view's first row."""
        src = self.source
        return (src.top if src is not None else 0) - self.scroll

    def _line_row(self, src, line):
        top = src.top
        if line < top:
            if line < top - self._history(src):
                return None
            return src.history_row(line)
        y = line - top
        if 0 <= y < src.rows:
            return src.row(y)
        return None

    # ---- drawing ------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        if self.w <= 0 or self.h <= 0:
            return
        src = self.source
        if src is not None and not getattr(src, "failed", False):
            try:
                self._draw_source(scr, src, focused)
                return
            except RuntimeError:
                # a failed emulator (a panic in the native core) is drawn
                # blank, any other error is the caller's
                if not getattr(src, "failed", False):
                    raise
        # no source, or one that failed: the view's colours, nothing read
        st = self._st
        scr.fill(self.x, self.y, self.w, self.h, " ", self.fg, self.bg)
        st.key = st.rows = st.place = None
        if src is not None:
            st.gen = st.top = st.cur = None

    def _draw_source(self, scr, src, focused):
        x0, y0, w, h = self.x, self.y, self.w, self.h
        st = self._st
        sel = self._norm_sel()
        cx0, cy0, cx1, cy1 = scr.clip_rect
        keep = (getattr(scr, "_blind", False) and cx0 <= x0 and cy0 <= y0
                and x0 + w <= cx1 and y0 + h <= cy1)
        rows = st.rows
        if (keep and rows is not None and getattr(src, "frozen", False)
                and st.key is not None
                and st.place == (x0, y0, w, h, self.scroll, sel, id(src),
                                 self.fg, self.bg, scr.cols)):
            # the source is in the middle of an update: the rows of the last
            # draw again, and nothing is read from it
            cols = scr.cols
            chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
            i = y0 * cols + x0
            for c in rows:
                e = i + w
                chl[i:e], fgl[i:e], bgl[i:e], atl[i:e] = c
                i += cols
            if focused:
                self._place_cursor(scr, src, st.top - self.scroll,
                                   (cx0, cy0, cx1, cy1), st.cur)
            return
        epoch, gen, top = src.epoch, src.gen, src.top
        hist = self._history(src)
        scroll = self.scroll
        if st.top is not None and top != st.top and (scroll or self.copy_mode):
            scroll += top - st.top          # stay on the same lines
        scroll = max(0, min(scroll, hist))
        if scroll != self.scroll:
            object.__setattr__(self, "scroll", scroll)
        key = (x0, y0, w, h, epoch, scroll, sel, src.cols, src.rows, id(src),
               self.fg, self.bg, scr.cols)
        todo = None                         # None: every row
        if keep and rows is not None and key == st.key and len(rows) == h:
            d = top - st.top
            if scroll:
                if d == 0 and gen == st.gen:
                    todo = ()
            elif 0 <= d < h:
                if d:
                    rows = rows[d:] + [None] * d
                todo = set(range(h - d, h)) if d else set()
                if gen != st.gen:
                    for yy in src.rows_since(st.gen):
                        if 0 <= yy < h:
                            todo.add(yy)
        if todo is None or not keep:
            rows = [None] * h
        first = top - scroll
        cols = scr.cols
        chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
        cells = scr.cells
        done = ()                           # the rows the source wrote itself
        if (keep and not scroll and self.use_blit
                and getattr(self._draw_row, "__func__", None) is TerminalView._draw_row):
            # (a subclass that draws its rows its own way keeps doing so)
            blit = getattr(src, "blit", None)
            n = min(h, src.rows) if blit is not None else 0
            if n > 0:
                # live rows that are not selected: the rows to draw, or all
                need = None if todo is None else [vy for vy in todo if vy < n]
                if sel is not None:
                    a, e = sel[0][0] - first, sel[1][0] - first
                    need = [vy for vy in (range(n) if need is None else need)
                            if not a <= vy <= e]
                if (need is None or need) and blit(
                        chl, fgl, bgl, atl, y0 * cols + x0, cols, n, w, need):
                    done = range(n) if need is None else set(need)
        for vy in range(h):
            yy = y0 + vy
            c = rows[vy]
            if c is not None and vy not in todo:
                i = yy * cols + x0
                e = i + w
                chl[i:e], fgl[i:e], bgl[i:e], atl[i:e] = c
                continue
            if vy not in done:
                self._draw_row(cells, src, first + vy, x0, yy, w, sel)
            if keep:
                i = yy * cols + x0
                e = i + w
                rows[vy] = (chl[i:e], fgl[i:e], bgl[i:e], atl[i:e])
        st.rows = rows if keep else None
        st.key, st.gen, st.top = key, gen, top
        st.place = (x0, y0, w, h, scroll, sel, id(src), self.fg, self.bg, cols)
        st.cur = None
        if focused:
            self._place_cursor(scr, src, first, (cx0, cy0, cx1, cy1))

    def _draw_row(self, cells, src, line, x, y, w, sel):
        r = self._line_row(src, line)
        if r is None:
            ch, fg, bg, at = [" "] * w, [self.fg] * w, [self.bg] * w, [0] * w
        else:
            ch, fg, bg, at = r
            n = len(ch)
            if n > w:
                ch, fg, bg, at = ch[:w], fg[:w], bg[:w], at[:w]
            elif n < w:
                pad = w - n
                ch = list(ch) + [" "] * pad
                fg = list(fg) + [self.fg] * pad
                bg = list(bg) + [self.bg] * pad
                at = list(at) + [0] * pad
        if sel is not None and sel[0][0] <= line <= sel[1][0]:
            c0 = sel[0][1] if line == sel[0][0] else 0
            c1 = sel[1][1] + 1 if line == sel[1][0] else w
            c0, c1 = max(0, c0), min(w, c1)
            if c0 < c1:
                at = list(at)
                for k in range(c0, c1):
                    at[k] ^= REVERSE
        cells(x, y, ch, fg, bg, at)

    def _place_cursor(self, scr, src, first, clip, cur=None):
        if self.copy_mode and self.copy_cursor is not None:
            line, col = self.copy_cursor
            cx, cy, visible, shape = col, line - first, True, None
        elif self.scroll:
            return
        else:
            # (``cur``: the cursor of the draw a frozen source shows again)
            cx, cy, visible, shape = self._st.cur = cur or src.cursor()
        if not visible or not (0 <= cx < self.w and 0 <= cy < self.h):
            return
        x, y = self.x + cx, self.y + cy
        if not (clip[0] <= x < clip[2] and clip[1] <= y < clip[3]):
            return
        if hasattr(scr, "cursor"):
            scr.cursor = (x, y)
            if hasattr(scr, "cursor_shape"):
                scr.cursor_shape = shape

    # ---- scrolling ----------------------------------------------------------
    def scroll_by(self, n):
        """Scroll ``n`` lines into history (negative: towards live)."""
        src = self.source
        if src is None:
            return
        self.scroll = max(0, min(self.scroll + n, self._history(src)))

    @widget_action("term.page_up", keys=("SHIFT_PGUP",), label="@act.term.page_up")
    def page_up(self, app=None):
        self.enter_copy_mode()
        self._move_copy(-max(1, self.h - 1), 0, False)

    @widget_action("term.page_down", keys=("SHIFT_PGDN",), label="@act.term.page_down")
    def page_down(self, app=None):
        if not self.copy_mode:
            return
        self._move_copy(max(1, self.h - 1), 0, False)

    def enter_copy_mode(self):
        """Keep the keys for the view (see the module text); the copy
        cursor starts on the terminal cursor."""
        if self.copy_mode or self.source is None:
            return
        src = self.source
        cx, cy, _vis, _shape = src.cursor()
        self.copy_mode = True
        self.copy_cursor = (src.top + max(0, min(cy, src.rows - 1)),
                            max(0, min(cx, self.w - 1)))

    def exit_copy_mode(self):
        """Back to live: no scroll, no selection, keys go to the sink."""
        self.copy_mode = False
        self.copy_cursor = None
        self.scroll = 0
        self.selection = None
        self._st.wheel_copy = False

    def _move_copy(self, dl, dc, shift, line=None, col=None):
        src = self.source
        cur = self.copy_cursor
        old = cur
        lo = src.top - self._history(src)
        hi = src.top + max(0, src.rows - 1)
        nl = cur[0] + dl if line is None else line
        nc = cur[1] + dc if col is None else col
        nl = max(lo, min(hi, nl))
        nc = max(0, min(self.w - 1, nc))
        self.copy_cursor = (nl, nc)
        if shift and self.selection is None:
            self.selection = (old, old)
        if self.selection is not None:
            self.selection = (self.selection[0], (nl, nc))
        first = src.top - self.scroll
        if nl < first:
            self.scroll = src.top - nl
        elif nl >= first + self.h:
            self.scroll = max(0, src.top - (nl - self.h + 1))

    # ---- selection ----------------------------------------------------------
    def _norm_sel(self):
        s = self.selection
        if s is None:
            return None
        a, b = s
        return (a, b) if a <= b else (b, a)

    def select(self, a, b):
        """Select from ``a`` to ``b`` (``(line, col)`` each, absolute lines,
        both ends included)."""
        self.selection = (tuple(a), tuple(b))

    def clear_selection(self):
        self.selection = None

    def copy_text(self):
        """The selected text, lines joined with newlines and their trailing
        blanks dropped; "" without a selection."""
        sel = self._norm_sel()
        src = self.source
        if sel is None or src is None:
            return ""
        (l0, c0), (l1, c1) = sel
        out = []
        for line in range(l0, l1 + 1):
            r = self._line_row(src, line)
            if r is None:
                out.append("")
                continue
            ch = r[0]
            a = c0 if line == l0 else 0
            e = c1 + 1 if line == l1 else len(ch)
            out.append("".join(ch[a:e]).rstrip())
        return "\n".join(out)

    def _cell_at(self, lx, ly):
        lx = max(0, min(self.w - 1, lx))
        ly = max(0, min(self.h - 1, ly))
        return (self.first_line() + ly, lx)

    def _select_word(self, lx, ly):
        src = self.source
        line, col = self._cell_at(lx, ly)
        r = self._line_row(src, line) if src is not None else None
        if r is None:
            return
        ch = list(r[0][:self.w])
        if not ch:
            return
        col = min(col, len(ch) - 1)
        if ch[col] == "" and col > 0:
            col -= 1
        k = _word_class(ch[col])
        if k == 0:
            return
        a = col
        while a > 0 and (ch[a - 1] == "" or _word_class(ch[a - 1]) == k):
            a -= 1
        e = col
        while e + 1 < len(ch) and (ch[e + 1] == "" or _word_class(ch[e + 1]) == k):
            e += 1
        self.selection = ((line, a), (line, e))

    # ---- events -------------------------------------------------------------
    def _send(self, ev):
        sink = self.sink
        return bool(sink is not None and sink(ev))

    # -- copy mode: while scrolled back every key belongs to the view ------
    def _in_copy_mode(self, app=None):
        return self.copy_mode

    @widget_action("term.copy_exit", keys=("ESCAPE", "q"), label="@act.term.copy_exit",
                   enabled=_in_copy_mode)
    def act_copy_exit(self, app):
        self.exit_copy_mode()

    @widget_action("term.copy_yank", keys=("ENTER", "y"), label="@act.term.copy_yank",
                   enabled=_in_copy_mode)
    def act_copy_yank(self, app):
        text = self.copy_text()
        if text and app is not None:
            app.copy(text)
        self.exit_copy_mode()

    @widget_action("term.copy_select", keys=(" ",), label="@act.term.copy_select",
                   enabled=_in_copy_mode)
    def act_copy_select(self, app):
        self.selection = None if self.selection is not None else (
            self.copy_cursor, self.copy_cursor)

    def _page(self):
        return max(1, self.h - 1)

    @widget_action("term.copy_up", keys=("UP",), label="@act.term.copy_up",
                   enabled=_in_copy_mode)
    def act_copy_up(self, app):
        self._move_copy(-1, 0, False)

    @widget_action("term.copy_down", keys=("DOWN",), label="@act.term.copy_down",
                   enabled=_in_copy_mode)
    def act_copy_down(self, app):
        self._move_copy(1, 0, False)

    @widget_action("term.copy_left", keys=("LEFT",), label="@act.term.copy_left",
                   enabled=_in_copy_mode)
    def act_copy_left(self, app):
        self._move_copy(0, -1, False)

    @widget_action("term.copy_right", keys=("RIGHT",), label="@act.term.copy_right",
                   enabled=_in_copy_mode)
    def act_copy_right(self, app):
        self._move_copy(0, 1, False)

    @widget_action("term.copy_page_up", keys=("PGUP",), label="@act.term.copy_page_up",
                   enabled=_in_copy_mode)
    def act_copy_page_up(self, app):
        self._move_copy(-self._page(), 0, False)

    @widget_action("term.copy_page_down", keys=("PGDN",), label="@act.term.copy_page_down",
                   enabled=_in_copy_mode)
    def act_copy_page_down(self, app):
        self._move_copy(self._page(), 0, False)

    @widget_action("term.copy_home", keys=("HOME",), label="@act.term.copy_home",
                   enabled=_in_copy_mode)
    def act_copy_home(self, app):
        self._move_copy(0, 0, False, col=0)

    @widget_action("term.copy_end", keys=("END",), label="@act.term.copy_end",
                   enabled=_in_copy_mode)
    def act_copy_end(self, app):
        self._move_copy(0, 0, False, col=self.w - 1)

    @widget_action("term.extend_up", keys=("SHIFT_UP",), label="@act.term.extend_up",
                   enabled=_in_copy_mode)
    def act_extend_up(self, app):
        self._move_copy(-1, 0, True)

    @widget_action("term.extend_down", keys=("SHIFT_DOWN",), label="@act.term.extend_down",
                   enabled=_in_copy_mode)
    def act_extend_down(self, app):
        self._move_copy(1, 0, True)

    @widget_action("term.extend_left", keys=("SHIFT_LEFT",), label="@act.term.extend_left",
                   enabled=_in_copy_mode)
    def act_extend_left(self, app):
        self._move_copy(0, -1, True)

    @widget_action("term.extend_right", keys=("SHIFT_RIGHT",), label="@act.term.extend_right",
                   enabled=_in_copy_mode)
    def act_extend_right(self, app):
        self._move_copy(0, 1, True)

    @widget_action("term.extend_home", keys=("SHIFT_HOME",), label="@act.term.extend_home",
                   enabled=_in_copy_mode)
    def act_extend_home(self, app):
        self._move_copy(0, 0, True, col=0)

    @widget_action("term.extend_end", keys=("SHIFT_END",), label="@act.term.extend_end",
                   enabled=_in_copy_mode)
    def act_extend_end(self, app):
        self._move_copy(0, 0, True, col=self.w - 1)

    def on_key(self, key, app):
        st = self._st
        if st.clicked and key == "ENTER":
            # the ENTER App adds to a double click: select a word instead
            st.clicked = False
            if st.mouse_btn is None and self._dc is not None:
                self._select_word(*self._dc)
            return True
        st.clicked = False
        if self.copy_mode and type(self)._copy_key is not TerminalView._copy_key:
            # a subclass that handles copy mode itself (the hook from before
            # the term.copy_* actions) keeps every copy-mode key
            return self._copy_key(key, app)
        if isinstance(key, str):
            if self.run_key_action(key, app):
                return True
            name = self.view_keys.get(key)
            if name is not None:
                getattr(self, name)(app)
                return True
        if self.copy_mode:
            return True             # every other key belongs to the view
        if self.selection is not None:
            self.selection = None
        return self._send(key)

    def _copy_key(self, key, app):
        """Copy-mode keys of a subclass (override). The base view runs its
        ``term.copy_*`` actions instead and never calls this; a subclass
        that overrides it gets every key while copy mode is on, as before
        the actions existed."""
        return True

    def on_paste(self, text, app):
        if self.copy_mode:
            self.exit_copy_mode()
        self.selection = None
        return self._send(("PASTE", text))

    _dc = None                      # where the last press was, for a double click

    def on_click(self, app, lx, ly, btn=0):
        st = self._st
        st.clicked = True
        object.__setattr__(self, "_dc", (lx, ly))
        btn = 0 if btn is None else btn
        if not self.copy_mode and self._send(("MOUSE_DOWN", lx, ly, btn)):
            st.mouse_btn = btn
            return
        st.mouse_btn = None
        if btn == 0:
            cell = self._cell_at(lx, ly)
            self.selection = (cell, cell)
            self._drag_sel = False
            if self.copy_mode:
                self.copy_cursor = cell

    _drag_sel = False

    def on_drag(self, app, lx, ly):
        st = self._st
        st.clicked = False
        if st.mouse_btn is not None:
            self._send(("MOUSE_DRAG", max(0, min(self.w - 1, lx)),
                        max(0, min(self.h - 1, ly)), st.mouse_btn))
            return
        if self.selection is None:
            return
        src = self.source
        if ly < 0 and src is not None and self.scroll < self._history(src):
            self.enter_copy_mode()
            self.scroll_by(1)
        elif ly >= self.h and self.scroll:
            self.scroll_by(-1)
        self._drag_sel = True
        self.selection = (self.selection[0], self._cell_at(lx, ly))
        if self.copy_mode:
            self.copy_cursor = self.selection[1]

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        st = self._st
        st.clicked = False
        if st.mouse_btn is not None:
            btn, st.mouse_btn = st.mouse_btn, None
            self._send(("MOUSE_UP", max(0, min(self.w - 1, lx)),
                        max(0, min(self.h - 1, ly)), btn))
            return
        if self.selection is not None and not self._drag_sel and \
                self.selection[0] == self.selection[1]:
            self.selection = None           # a plain click selects nothing

    def on_wheel(self, d, app):
        at = getattr(app, "mouse_at", None)
        if at is not None:
            lx, ly = at[0] - self.x, at[1] - self.y
        else:
            lx = ly = 0
        focused = app is not None and app.focused() is self
        if focused and not self.copy_mode and self._send(
                ("MOUSE_WHEEL_UP" if d < 0 else "MOUSE_WHEEL_DOWN", lx, ly, None)):
            return True
        src = self.source
        if src is None:
            return False
        if d < 0:
            if not self._history(src):
                return True
            if not self.copy_mode:
                self.enter_copy_mode()
                self._st.wheel_copy = True
            self.scroll_by(self.wheel_lines)
        else:
            self.scroll_by(-self.wheel_lines)
            if not self.scroll and self._st.wheel_copy and self.selection is None:
                self.exit_copy_mode()
        return True

    def capture(self, app, key):
        """``App.key_capture`` that hands every key to this view while it
        has focus (``app.key_capture = view.capture``): the view then sees
        Tab, F10, Alt+letter, Ctrl+C and Ctrl+Q before the app does. Keys
        in ``pass_keys`` and keys the view does not take go on to the app."""
        if self.hidden or app.focused() is not self or key in self.pass_keys:
            return key
        return None if self.on_key(key, app) else key
