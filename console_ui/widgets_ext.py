"""
widgets_ext.py — extension widgets built on top of ``console_ui.widgets``.

This module composes the base ``Widget`` API (see ``widgets.py``) rather than
modifying it: every class here subclasses ``Widget`` directly and reuses the
shared drawing helpers (``draw_hot``, ``draw_scrollbar``) and the
``forms._wrap`` word-wrap helper.

Widget footprints and word wrapping measure in display cells
(``Screen.display_width`` / ``forms._wrap``), so a wide (CJK, full-width)
character counts as the two terminal columns it occupies. The remaining
character-indexed math is the highlight span mapping and ``TextView``'s
horizontal scroll window: both address positions inside an already-clipped
string, so a wide glyph in a highlighted or hscrolled line can still shift the
overlay by a cell. That limitation is inherited from the base library.

Structured for appending: one class per section, imports at top, ``__all__``
lists every public name and can be extended by later edits.
"""
import re
import time

from .actions import widget_action
from .screen import BOLD, Screen, display_width
from .widgets import (Widget, ListBox, TextInput, _nav, draw_scrollbar, register,
                      REVEAL_DEFAULTS, reveal_default, reveal_seconds)
from . import _lazy
from . import forms
from . import markdown
from . import markup
from . import textfx

__all__ = ["TextView", "MarkdownView", "Spinner", "HighlightListBox", "SearchInput"]

#: An address with a scheme (``https:``, ``mailto:`` ...): what MarkdownView
#: hands to the terminal as a hyperlink.
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]+:")


def _norm_style(st):
    """``(fg, attrs)`` of what ``highlighter.style(role)`` returned: None, a
    colour, ``(fg, attrs)`` or ``(fg, bg, attrs)`` (a bg is not used here)."""
    if st is None:
        return (None, 0)
    if isinstance(st, str):
        return (st, 0)
    if isinstance(st, dict):
        return (st.get("fg"), st.get("at", 0) or 0)
    return (st[0], (st[-1] or 0) if len(st) > 1 else 0)


# ---------------------------------------------------------------------------
# TextView
# ---------------------------------------------------------------------------
@register
class TextView(Widget):
    """Scrollable, optionally word-wrapped text pager.

    ``lines`` is a list[str] of logical (unwrapped) lines. When ``wrap`` is
    True, lines are word-wrapped to the inner content width for display and
    ``top``/scrolling operate on the wrapped visual rows; horizontal
    scrolling (LEFT/RIGHT) is disabled in that mode. When ``wrap`` is False,
    lines are shown as-is and ``hscroll`` shifts the visible window
    horizontally.

    ``highlight`` is either a list of substrings or a compiled regex
    (``re.Pattern``); matches are drawn per-character with the "hotkey" role
    foreground and the BOLD attribute.

    ``markup`` says how the lines are read: ``"none"`` (the default) shows
    them as they are, ``"tags"`` (or True) reads the inline colour tags of
    ``console_ui.markup`` (``"[danger]failed[-]"``), ``"ansi"`` reads ANSI
    colour sequences and drops every other escape sequence and control
    character, so command output can be shown as it was printed
    (``set_ansi(text)``). Wrapping, sideways scrolling, searching and
    ``highlight`` all work on the visible text.

    With ``markup="tags"`` the text can name *regions*
    (``"[@id]text[@]"``, see ``console_ui.markup``). ``region_ids()`` lists
    them, ``mark(*ids)`` draws the named ones selected (``marked``),
    ``scroll_to_region(id)`` brings one into view and ``region_at(lx, ly)``
    is the one at a widget-local position. ``]`` and ``[`` mark the next and
    the previous region and scroll to it; ENTER, or a click on a region,
    calls ``on_region(id, app)``. A region on several lines, or the same id
    used twice, is one region. ``[link=address]text[/link]`` makes the text
    a hyperlink the terminal can open (``Screen.link``, OSC 8).

    ``highlighter`` (a ``console_ui.syntax.Highlighter``, or a language name
    to make one) colours the lines of a plain text (``markup="none"``): its
    token spans are merged into the row styles at draw time, with the theme's
    colours, so a theme switch repaints without tokenizing again. Only the
    visible lines are tokenized; setting ``lines`` again tells the
    highlighter which lines changed. The ``markup`` modes ignore it, and
    ``highlight`` matches and marked regions are drawn on top of its colours.
    ``line_numbers=True`` puts a ``console_ui.gutter.LineGutter`` left of the
    text: the number of each logical line on its first row, wrapped
    continuation rows blank; the text is that much narrower.
    """
    kind = "textview"
    stretch = "both"
    min_wh = (3, 3)
    hint = "hint.textview"

    PROPS = Widget.PROPS + (
        ("lines", "list[str]", (), "Logical (unwrapped) lines of text."),
        ("title", "str", None, "Caption on the top border."),
        ("wrap", "bool", True, "Word-wrap to the inner width instead of scrolling sideways."),
        ("highlight", "list[str]", None, "Substrings to mark, or a compiled regex."),
        ("markup", "enum:none|tags|ansi", "none", "How lines are read: plain, inline tags, ANSI colours."),
        ("reveal", "enum:none|wipe|scramble|converge|sand", None,
         "Effect each row is revealed with the first time it shows, or None."),
        ("reveal_duration", "int", 0.0,
         "Seconds per row, 0.1 to 3.0 in steps of 0.1; 0 means the effect's default."),
        ("highlighter", "callable", None,
         "A console_ui.syntax.Highlighter (or language name) colouring a plain text."),
        ("line_numbers", "bool", False, "Show a line-number gutter left of the text."),
    )

    #: Default seconds per row for each reveal effect.
    REVEAL_DEFAULTS = REVEAL_DEFAULTS

    def __init__(self, x, y, w, h, lines=None, title=None, wrap=True, highlight=None,
                 markup="none", reveal=None, reveal_duration=0.0,
                 highlighter=None, line_numbers=False):
        super().__init__(x, y, w, h)
        self.lines = list(lines) if lines else []
        self.line_numbers = bool(line_numbers)
        self._gutter = None
        self._highlighter = None
        self._hl_snap = None    # the lines tuple the highlighter last saw
        self._offs = None       # parallel to _wrapped: row start in its line
        self.title = title
        self.wrap = wrap
        self.highlight = highlight
        self.markup = ("tags" if markup is True or markup == "tags"
                       else "ansi" if markup == "ansi" else "none")
        self.top = 0
        self.hscroll = 0
        self._cache_key = None
        self._wrapped = []  # list of (src_line_idx, text)
        self._styled = None  # parallel to _wrapped: the row's spans, or None
        self._regions = None  # parallel to _wrapped: the row's (id, start, end)
        # parallel to _wrapped: the row's hyperlinks (address, start, end),
        # or None when the text has none (Screen.link)
        self._links = None
        self.marked = []    # ids of the regions drawn selected
        self.on_region = None   # on_region(id, app): ENTER or a click on one
        # Reveal effects. The tracker reads ``_reveal_clock`` at call time so
        # the clock can be swapped after construction (tests).
        self.reveal = None if reveal in (None, "none") else reveal
        self._reveal_dur = None
        if reveal_duration:
            self.reveal_duration = reveal_duration
        self._reveal_clock = time.monotonic
        self._reveal = textfx.Reveal(lambda: self._reveal_clock())
        self._reveal_on = False     # start_reveal() called: new rows animate
        self._reveal_seen = set()   # row keys that already had their effect
        self._reveal_live = set()   # row keys started and maybe still running
        self._reveal_size = (w, h)
        if highlighter is not None:
            self.highlighter = highlighter

    def _spec_value(self, pname, ptype, value):
        # props added with the syntax hook are left out while at their
        # defaults (older specs stay as they were); a highlighter is an
        # object, not data
        if pname == "highlighter" or (pname == "line_numbers" and not value) \
                or (pname == "code_highlight" and value):
            return False, None
        return super()._spec_value(pname, ptype, value)

    # -- highlighter ---------------------------------------------------------
    @property
    def highlighter(self):
        """The syntax highlighter of a plain text, or None."""
        return self._highlighter

    @highlighter.setter
    def highlighter(self, hl):
        if hl is not None and not hasattr(hl, "spans"):
            from . import syntax            # a language name: make one
            hl = syntax.Highlighter(hl)
        self._highlighter = hl
        self._hl_snap = None
        self._cache_key = None
        self._hl_attach()

    def _hl_line(self, i):
        return self.lines[i]

    def _hl_count(self):
        return len(self.lines)

    def _hl_attach(self):
        """(Re)attach the highlighter to ``lines``: forgets what it knows."""
        attach = getattr(self._highlighter, "attach", None)
        if attach is not None:
            attach(self._hl_line, self._hl_count)

    def _hl_sync(self, new):
        """``lines`` is now the tuple ``new`` (None: not highlighted, as in
        the markup modes): tell the highlighter which lines changed since it
        last saw them. A few changed lines (an edit, an insert, a delete, an
        append) are ``invalidate`` calls; anything bigger starts it afresh."""
        old, self._hl_snap = self._hl_snap, new
        hl = self._highlighter
        if new is None or old is new:
            return
        if old is None:
            self._hl_attach()
            return
        if old == new:
            return
        n_old, n_new = len(old), len(new)
        top = min(n_old, n_new)
        p = 0                                   # first changed line
        step = 4096
        while step:
            while p + step <= top and old[p:p + step] == new[p:p + step]:
                p += step
            step //= 8
        s = 0                                   # unchanged lines at the end
        limit = top - p
        step = 4096
        while step:
            while s + step <= limit and \
                    old[n_old - s - step:n_old - s] == new[n_new - s - step:n_new - s]:
                s += step
            step //= 8
        changed = n_new - p - s
        inval = getattr(hl, "invalidate", None)
        if inval is None:
            return
        if changed <= 16:
            inval(p)
            for i in range(p + 1, p + changed):
                inval(i)
        elif p == n_old:                        # a long append
            inval(p)
        else:
            self._hl_attach()

    def _hl_row(self, scr, hl, memo, src, off, shown, x, y):
        """Draw ``shown``, the part of line ``src`` that starts at character
        ``off`` of it: the text in the widget's colours, then the tokens that
        have a style of their own over it, from the highlighter's spans
        (fewer ``Screen.text`` calls than one per gap and token)."""
        scr.text(x, y, shown, "text", "winBg2")
        n = len(shown)
        hi = off + n
        runs = []                       # [start, end, style] in ``shown``
        for a, b, role in hl.spans(src, self.lines[src]):
            if a >= hi:
                break
            if b <= off:
                continue
            a = a - off if a > off else 0
            b = b - off if b < hi else n
            st = memo.get(role, memo)
            if st is memo:
                st = memo[role] = _norm_style(hl.style(role))
            if b <= a or (st[0] is None and not st[1]):
                continue
            if runs and runs[-1][1] == a and runs[-1][2] is st:
                runs[-1][1] = b         # contiguous, same style: one run
            else:
                runs.append([a, b, st])
        ascii_only = shown.isascii()
        text = scr.text
        for a, b, st in runs:
            col = a if ascii_only else display_width(shown[:a])
            text(x + col, y, shown[a:b], st[0] or "text", "winBg2", st[1])

    # -- reveal ------------------------------------------------------------
    @property
    def reveal_duration(self):
        """Seconds per row: the set value, else the effect's default."""
        if self._reveal_dur is not None:
            return self._reveal_dur
        return reveal_default(self.reveal)

    @reveal_duration.setter
    def reveal_duration(self, value):
        self._reveal_dur = reveal_seconds(value)

    def _reveal_check_size(self):
        """A resize clears all reveal state (the wrap and row count change)."""
        if (self.w, self.h) != self._reveal_size:
            self._reveal_size = (self.w, self.h)
            self._reveal_on = False
            self._reveal.clear()
            self._reveal_seen.clear()
            self._reveal_live.clear()

    @property
    def animating(self):
        """True while any row's reveal effect is still running."""
        self._reveal_check_size()
        ended = False
        for key in list(self._reveal_live):
            if self._reveal.progress(key) is None:
                self._reveal_live.discard(key)
                ended = True
        if ended:
            # the row was last drawn in the middle of its effect: it has
            # to be drawn plain once more (idle_repaint="auto" composes
            # only when something says so)
            self.invalidate()
        return self._reveal.active()

    @staticmethod
    def _row_key(rows, idx):
        """``(src_idx, wrapped_idx)`` of visual row ``idx``."""
        src = rows[idx][0]
        k = idx
        while k > 0 and rows[k - 1][0] == src:
            k -= 1
        return (src, idx - k)

    def start_reveal(self):
        """Reveal the rows now visible, then each row the first time it
        scrolls into view. A no-op while ``reveal`` is None. A resize clears
        all reveal state and turns reveal off until the next call."""
        if self.reveal is None:
            return
        self._reveal_check_size()
        self._reveal_on = True
        self._reveal_scrolled = False
        self._reveal_seen.clear()
        self._reveal_start_visible()

    def _reveal_input(self):
        """A key, wheel or click: finish every running effect at once. Rows
        the input scrolls into view still start theirs on the next draw."""
        self.reveal_all()
        self._reveal_scrolled = True

    _reveal_scrolled = False    # key / wheel / click since start_reveal()

    def _reveal_start_visible(self):
        if not self._reveal_on or self.reveal is None:
            return
        rows = self._rows()
        vis = self._vis()
        top = max(0, min(self.top, len(rows) - vis))
        for idx in range(top, min(len(rows), top + vis)):
            key = self._row_key(rows, idx)
            if key not in self._reveal_seen:
                self._reveal_seen.add(key)
                # one seed per effect start (Reveal.start), reused every frame
                self._reveal.start(key, self.reveal, self.reveal_duration)
                self._reveal_live.add(key)

    def reveal_all(self):
        """Finish every running effect at once."""
        if self._reveal_live or self._reveal.active():
            self.invalidate()           # the rows are drawn plain again
        self._reveal.finish_all()
        self._reveal_live.clear()

    def _reveal_draw(self, scr, cx, cy, rows, vis, iw):
        """Paint running effects over the rows ``draw`` just drew. Only
        width-1 cells are replaced, each keeping its colours and attributes,
        so wide glyphs, markup and ANSI colours stay as drawn."""
        self._reveal_start_visible()
        if not self._reveal_live:
            return
        first = 0 if self.wrap else self.hscroll
        particles = []
        running = set()     # screen rows whose effect runs this frame
        for r in range(vis):
            idx = self.top + r
            if idx >= len(rows):
                break
            key = self._row_key(rows, idx)
            if key not in self._reveal_live:
                continue
            p = self._reveal.progress(key)
            if p is None:
                self._reveal_live.discard(key)
                continue
            running.add(r)
            effect = self.reveal
            import random
            rng = random.Random(self._reveal.seed(key))
            shown = rows[idx][1][first:first + iw]
            if effect == "wipe":
                out = textfx.wipe(shown, p)
            elif effect == "scramble":
                out = textfx.scramble(shown, p, rng)
            else:
                fx = textfx.converge if effect == "converge" else textfx.sand
                flying = fx(shown, p, rng, iw, vis, r)
                # textfx particle x is a char index into ``shown``: draw it at
                # that char's display column so nothing drifts after a wide char
                cols, col = [], 0
                for c in shown:
                    cols.append(col)
                    col += display_width(c)
                particles.extend((cols[x] if x < len(cols) else x, y, ch)
                                 for x, y, ch in flying)
                if effect == "converge":
                    out = shown if p >= 0.85 else " " * len(shown)
                else:
                    hidden = {x for x, _y, _c in flying}
                    out = "".join(" " if k in hidden else c for k, c in enumerate(shown))
            yy, col = cy + r, 0
            for k, c in enumerate(shown):
                wd = display_width(c)
                if wd == 1 and out[k] != c and col < iw:
                    i = scr._i(cx + col, yy)
                    scr.put(cx + col, yy, out[k], scr.fg[i], scr.bg[i], scr.at[i])
                col += wd
        # after a scroll, particles fly only over rows still revealing: a
        # row the scroll finished keeps its final cells. Without a scroll
        # they may cross any row of the view.
        clip = self._reveal_scrolled
        for x, y, ch in particles:
            if 0 <= x < iw and ((y in running) if clip else (0 <= y < vis)):
                scr.put(cx + x, cy + y, ch, "text", "winBg2")

    # -- content -----------------------------------------------------------
    def set_text(self, text):
        self.set_lines(str(text).splitlines() or [""])

    def set_lines(self, lines):
        self.lines = list(lines)
        self.top = 0
        self.hscroll = 0

    def set_ansi(self, text):
        """Show text that carries ANSI colour sequences (the output of a
        command): colours and bold / underline and the like are kept, every
        other escape sequence and control character is dropped."""
        self.markup = "ansi"
        self.set_lines(str(text).splitlines() or [""])

    def _inner_w(self):
        """Text width. In ``frame="box"`` the scrollbar rides the right border
        column, so the whole content rect is text (``w - 2``, unchanged); with
        no side borders the last column has to be reserved for it instead."""
        cw = self.frame_inset()[2]
        return max(1, (cw if self.frame == "box" else cw - 1) - self._gutter_w())

    def _gutter_w(self):
        """Columns of the line-number gutter (0 without ``line_numbers``)."""
        if not self.line_numbers:
            return 0
        if self._gutter is None:
            from .gutter import LineGutter
            self._gutter = LineGutter()
        cw = self.frame_inset()[2]
        room = (cw if self.frame == "box" else cw - 1) - 1     # keep a text column
        return max(0, min(self._gutter.width(len(self.lines)), room))

    def _rows(self):
        """Visual rows to display: wrapped rows when wrap=True, else the raw
        logical lines. Cached on (lines identity/content, w, wrap)."""
        key = (tuple(self.lines), self._inner_w(), self.wrap, self.markup)
        if key != self._cache_key:
            self._cache_key = key
            plain = self.markup == "none"
            if self._highlighter is not None:
                self._hl_sync(key[0] if plain else None)
            self._offs = None
            if self.markup != "none":
                tags = self.markup == "tags"
                iw = self._inner_w()
                out, styled, regions, links = [], [], [], []
                linked = False
                for idx, ln in enumerate(self.lines):
                    if tags:
                        spans, found, urls = markup._parse(ln)
                        linked = linked or bool(urls)
                    else:
                        spans, found, urls = markup.from_ansi(ln), [], []
                    bounds = (markup.wrap_offsets(spans, iw) if self.wrap
                              else [(0, len(markup.plain(spans)))])
                    for a, b in bounds:
                        row = markup.cut(spans, a, b)
                        out.append((idx, markup.plain(row)))
                        styled.append(row)
                        regions.append(markup.cut_regions(found, a, b))
                        links.append(markup.cut_regions(urls, a, b))
                self._wrapped = out if out else [(0, "")]
                self._styled = styled if out else [[]]
                self._regions = regions if out else [[]]
                self._links = links if linked and out else None
                return self._wrapped
            self._styled = self._regions = self._links = None
            offs = [] if self._highlighter is not None else None   # row starts in their lines
            if self.wrap:
                out = []
                iw = self._inner_w()
                for idx, ln in enumerate(self.lines):
                    if offs is None:
                        for seg in forms._wrap(ln, iw):
                            out.append((idx, seg))
                        continue
                    pos = 0
                    for seg in forms._wrap(ln, iw):
                        at = ln.find(seg, pos) if seg else pos
                        if at < 0:          # cannot happen; never lose text
                            at = pos
                        out.append((idx, seg))
                        offs.append(at)
                        pos = at + len(seg)
                self._wrapped = out if out else [(0, "")]
                if offs is not None and not out:
                    offs.append(0)
            else:
                self._wrapped = [(i, ln) for i, ln in enumerate(self.lines)] or [(0, "")]
                if offs is not None:
                    offs = [0] * len(self._wrapped)
            self._offs = offs
        return self._wrapped

    def _vis(self):
        return max(1, self.frame_inset()[3])

    def scroll_to(self, line):
        n = len(self._rows())
        v = self._vis()
        self.top = max(0, min(max(0, n - v), line))

    # -- regions -----------------------------------------------------------
    def region_ids(self):
        """The ids of the regions in the text, in reading order, each once."""
        self._rows()
        seen = []
        for row in self._regions or ():
            for rid, _a, _b in row:
                if rid not in seen:
                    seen.append(rid)
        return seen

    def mark(self, *ids):
        """Draw the regions ``ids`` selected; with no ids, none."""
        self.marked = list(ids)

    def scroll_to_region(self, rid):
        """Scroll as little as needed to show the first row of region
        ``rid``. False when the text has no such region."""
        self._rows()
        for i, row in enumerate(self._regions or ()):
            if any(r[0] == rid for r in row):
                break
        else:
            return False
        vis = self._vis()
        if i < self.top:
            self.scroll_to(i)
        elif i >= self.top + vis:
            self.scroll_to(i - vis + 1)
        return True

    def region_at(self, lx, ly):
        """The id of the region at widget-local ``(lx, ly)``, or None."""
        rows = self._rows()
        if self._regions is None:
            return None
        dx, dy, _cw, _ch = self.frame_inset()
        r, col = ly - dy, lx - dx - self._gutter_w()
        if not (0 <= r < self._vis() and 0 <= col < self._inner_w()):
            return None
        idx = self.top + r
        if not 0 <= idx < len(rows):
            return None
        text = rows[idx][1]
        k = 0 if self.wrap else self.hscroll
        while k < len(text):                # the character under the column
            col -= display_width(text[k])
            if col < 0:
                break
            k += 1
        else:
            return None
        for rid, a, b in self._regions[idx]:
            if a <= k < b:
                return rid
        return None

    def _step_region(self, step):
        ids = self.region_ids()
        if not ids:
            return False
        if self.marked and self.marked[0] in ids:
            i = (ids.index(self.marked[0]) + step) % len(ids)
        else:
            i = 0 if step > 0 else len(ids) - 1
        self.mark(ids[i])
        self.scroll_to_region(ids[i])
        return True

    def _match_iter(self):
        """Yield row indices (into _rows()) that contain a highlight match."""
        hl = self.highlight
        if not hl:
            return
        rows = self._rows()
        for i, (_, text) in enumerate(rows):
            if self._has_match(text):
                yield i

    def _has_match(self, text):
        hl = self.highlight
        if not hl:
            return False
        if hasattr(hl, "search"):
            return hl.search(text) is not None
        for term in hl:
            if term and term in text:
                return True
        return False

    def find_next(self, term=None):
        """Move top to the next row (after the current top) containing a
        highlight match (or ``term`` if given), wrapping around."""
        rows = self._rows()
        n = len(rows)
        if n == 0:
            return
        hl = [term] if term else self.highlight
        if not hl:
            return
        saved, self.highlight = self.highlight, hl
        try:
            matches = list(self._match_iter())
        finally:
            self.highlight = saved
        if not matches:
            return
        for m in matches:
            if m > self.top:
                self.scroll_to(m)
                return
        self.scroll_to(matches[0])

    def find_prev(self, term=None):
        rows = self._rows()
        n = len(rows)
        if n == 0:
            return
        hl = [term] if term else self.highlight
        if not hl:
            return
        saved, self.highlight = self.highlight, hl
        try:
            matches = list(self._match_iter())
        finally:
            self.highlight = saved
        if not matches:
            return
        for m in reversed(matches):
            if m < self.top:
                self.scroll_to(m)
                return
        self.scroll_to(matches[-1])

    # -- draw ----------------------------------------------------------------
    def _draw_palette(self, app):
        """Hand the app's palette to what resolves colours at draw time."""
        hl = self._highlighter
        pal = getattr(app, "palette", None)
        if hl is not None and pal is not None:
            hl.palette = pal

    def draw(self, scr, t, app, focused):
        br = "accent" if focused else "border"
        self.draw_frame(scr, self.title, br, "winBg2", "single")
        dx, dy, _, _ = self.frame_inset()
        self._draw_palette(app)
        cx, cy = self.x + dx, self.y + dy
        rows = self._rows()
        vis, iw = self._vis(), self._inner_w()
        gw = self._gutter_w()
        # lines may have been replaced since the last key: re-clamp the view
        self.top = max(0, min(self.top, len(rows) - vis))
        if gw:
            nums = []       # the logical line of each screen row, None for a
            for r in range(vis):                 # continuation / empty row
                idx = self.top + r
                if idx >= len(rows):
                    nums.append(None)
                    continue
                src = rows[idx][0]
                nums.append(src if idx == 0 or rows[idx - 1][0] != src else None)
            self._gutter.draw(scr, cx, cy, nums, width=gw)
            cx += gw
        hl = self._highlighter if self._offs is not None else None
        memo = {}
        for r in range(vis):
            idx = self.top + r
            if idx >= len(rows):
                break
            src, text = rows[idx]
            # hscroll is a horizontal *window*, not a truncation: no ellipsis,
            # the scroll position itself is the affordance.
            first = 0 if self.wrap else self.hscroll
            shown = text[first:first + iw]
            yy = cy + r
            if self._styled is not None:
                scr.text_spans(cx, yy, markup.cut(self._styled[idx], first, first + iw),
                               "text", "winBg2")
            elif hl is not None:
                self._hl_row(scr, hl, memo, src, self._offs[idx] + first, shown, cx, yy)
            else:
                scr.text(cx, yy, shown, "text", "winBg2")
            if self.highlight:
                self._draw_highlight(scr, cx, yy, shown)
            if self.marked and self._regions is not None:
                for rid, a, b in self._regions[idx]:
                    a, b = max(a, first), min(b, first + iw)
                    if a < b and rid in self.marked:
                        scr.text(cx + display_width(text[first:a]), yy, text[a:b],
                                 "selFg", "selBg")
        if self.reveal is not None or self._reveal_live:
            self._reveal_check_size()
            self._reveal_draw(scr, cx, cy, rows, vis, iw)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(rows), vis, self.top, focused, t=t)
        if self._links is not None:
            self._draw_links(scr, cx, cy, rows, vis, iw)

    def _draw_links(self, scr, cx, cy, rows, vis, iw):
        """Make the visible pieces of the text's hyperlinks clickable
        (``Screen.link``), after everything else is drawn."""
        first = 0 if self.wrap else self.hscroll
        for r in range(vis):
            idx = self.top + r
            if idx >= len(rows):
                break
            text = rows[idx][1]
            for url, a, b in self._links[idx]:
                a, b = max(a, first), min(b, first + iw)
                if a < b:
                    scr.link(cx + display_width(text[first:a]), cy + r,
                             display_width(text[a:b]), url)

    def _draw_highlight(self, scr, cx, yy, shown):
        hl = self.highlight
        spans = []
        if hasattr(hl, "finditer"):
            for m in hl.finditer(shown):
                spans.append((m.start(), m.end()))
        else:
            for term in hl:
                if not term:
                    continue
                start = 0
                while True:
                    i = shown.find(term, start)
                    if i < 0:
                        break
                    spans.append((i, i + len(term)))
                    start = i + len(term)
        for s, e in spans:
            for k in range(s, e):
                if 0 <= k < len(shown):
                    scr.put(cx + k, yy, shown[k], "hotkey", "winBg2", BOLD)

    # -- keys ------------------------------------------------------------
    def _scroll_key(self, key):
        """Scroll for the navigation ``key`` (the top row clamped to the text)."""
        n, v = len(self._rows()), self._vis()
        self.top = _nav(key, self.top, max(0, n - v) + 1, v)

    @widget_action("scroll.down", keys=("DOWN",), label="@act.scroll.down")
    def act_down(self, app):
        self._scroll_key("DOWN")

    @widget_action("scroll.up", keys=("UP",), label="@act.scroll.up")
    def act_up(self, app):
        self._scroll_key("UP")

    @widget_action("scroll.page_down", keys=("PGDN",), label="@act.scroll.page_down")
    def act_page_down(self, app):
        self._scroll_key("PGDN")

    @widget_action("scroll.page_up", keys=("PGUP",), label="@act.scroll.page_up")
    def act_page_up(self, app):
        self._scroll_key("PGUP")

    @widget_action("scroll.home", keys=("HOME",), label="@act.scroll.home")
    def act_home(self, app):
        self._scroll_key("HOME")

    @widget_action("scroll.end", keys=("END",), label="@act.scroll.end")
    def act_end(self, app):
        self._scroll_key("END")

    @widget_action("scroll.left", keys=("LEFT",), label="@act.scroll.left",
                   enabled=lambda w, a: not w.wrap)
    def act_left(self, app):
        self.hscroll = max(0, self.hscroll - 8)

    @widget_action("scroll.right", keys=("RIGHT",), label="@act.scroll.right",
                   enabled=lambda w, a: not w.wrap)
    def act_right(self, app):
        self.hscroll = self.hscroll + 8

    @widget_action("scroll.find_next", keys=("n",), label="@act.scroll.find_next")
    def act_find_next(self, app):
        self.find_next()

    @widget_action("scroll.find_prev", keys=("N",), label="@act.scroll.find_prev")
    def act_find_prev(self, app):
        self.find_prev()

    @widget_action("scroll.next_region", keys=("]",), label="@act.scroll.next_region")
    def act_next_region(self, app):
        return self._step_region(1)

    @widget_action("scroll.prev_region", keys=("[",), label="@act.scroll.prev_region")
    def act_prev_region(self, app):
        return self._step_region(-1)

    @widget_action("scroll.activate_region", keys=("ENTER",),
                   label="@act.scroll.activate_region",
                   enabled=lambda w, a: w.on_region is not None and bool(w.marked)
                   and w.marked[0] in w.region_ids())
    def act_activate_region(self, app):
        self.on_region(self.marked[0], app)

    def on_key(self, key, app):
        self._reveal_input()
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        self._reveal_input()
        rid = self.region_at(lx, ly)
        if rid is not None:
            self.mark(rid)
            if self.on_region is not None:
                self.on_region(rid, app)

    def on_wheel(self, d, app):
        self._reveal_input()
        n, v = len(self._rows()), self._vis()
        self.top = max(0, min(max(0, n - v), self.top + d * 3))


# ---------------------------------------------------------------------------
# MarkdownView
# ---------------------------------------------------------------------------
@register
class MarkdownView(TextView):
    """A scrolling view of Markdown text.

    ``MarkdownView(x, y, w, h, text)`` lays ``text`` out for its width with
    ``console_ui.markdown`` (see there for what is read) and lays it out
    again when the width changes. It scrolls, searches (``highlight``,
    ``n`` / ``N``) and frames like the ``TextView`` it is.

    Every link is a region: ``]`` and ``[`` mark the next and the previous
    link, ENTER or a click follows it. Following calls ``on_link(url,
    app)``, except for a link to a heading of the same text
    (``[up](#the-heading)``), which scrolls there. ``links`` lists the
    addresses in reading order, a region's id is the link's index in it as
    a string, and ``marked_link()`` is the address of the marked one.
    ``headings`` is ``(level, text, row)`` for every heading;
    ``scroll_to_heading()`` takes an index into it, the heading's text or
    its anchor.

    The view opens nothing itself: what a link does is up to ``on_link``.
    A link to an address with a scheme (``https:``, ``mailto:`` ...) is
    also a hyperlink the terminal can open (``Screen.link``, OSC 8).
    Control characters in the text are dropped, so a file from anywhere can
    be shown.

    A fenced code block whose info string names a known language
    (```` ```python ````) is coloured token by token, over the code
    background, with the colours of the app's theme (``code_highlight=False``
    turns that off). Other fences and indented code stay as they are. A
    theme switch lays the text out again (the tokens are cached, so nothing
    is tokenized twice).
    """
    kind = "markdown"
    hint = "hint.markdown"

    PROPS = Widget.PROPS + (
        ("text", "str", "", "The Markdown source."),
        ("title", "str", None, "Caption on the top border."),
        ("highlight", "list[str]", None, "Substrings to mark, or a compiled regex."),
        ("on_link", "callable", None, "on_link(url, app) when a link is followed."),
        ("reveal", "enum:none|wipe|scramble|converge|sand", None,
         "Effect each row is revealed with the first time it shows, or None."),
        ("reveal_duration", "int", 0.0,
         "Seconds per row, 0.1 to 3.0 in steps of 0.1; 0 means the effect's default."),
        ("code_highlight", "bool", True,
         "Colour fenced code blocks that name a known language."),
    )

    def __init__(self, x, y, w, h, text="", title=None, highlight=None, on_link=None,
                 reveal=None, reveal_duration=0.0, code_highlight=True):
        super().__init__(x, y, w, h, title=title, wrap=True, highlight=highlight,
                         reveal=reveal, reveal_duration=reveal_duration)
        self.code_highlight = bool(code_highlight)
        self._pal = None            # the app's palette, as of the last draw
        self._pal_sig = None        # what the laid-out colours were made for
        self._doc_syntax = False    # the laid-out text has coloured code
        self.text = "" if text is None else str(text)
        self.on_link = on_link
        self.on_region = self._follow
        self.links = []
        self.headings = []
        self._blocks = []

    def set_text(self, text):
        self.text = "" if text is None else str(text)
        self.top = self.hscroll = 0
        self.marked = []

    def set_lines(self, lines):
        self.set_text("\n".join(str(line) for line in lines))

    @staticmethod
    def _palette_sig(pal):
        """What of ``pal`` the coloured code depends on (a theme switch
        brings another palette; an edit of one in place changes a value)."""
        if pal is None:
            return None
        values = getattr(pal, "values", None)
        return (id(pal), tuple(values()) if values else None,
                id(getattr(pal, "syntax", None)))

    def _draw_palette(self, app):
        """Code colours depend on the palette: lay the text out again for
        a new one, but only when it has coloured code to begin with."""
        self._pal = pal = getattr(app, "palette", None)
        if self._doc_syntax and self._palette_sig(pal) != self._pal_sig:
            self._cache_key = None

    def _rows(self):
        key = (self.text, self._inner_w(), self.code_highlight)
        if key != self._cache_key:
            self._cache_key = key
            doc = markdown.render(self.text, key[1], syntax=self.code_highlight,
                                  palette=self._pal)
            self._doc_syntax = doc.syntax
            self._pal_sig = self._palette_sig(self._pal) if doc.syntax else None
            self._offs = None
            self._styled = doc.rows or [[]]
            self._regions = doc.regions or [[]]
            self._wrapped = [(i, markup.plain(row)) for i, row in enumerate(self._styled)]
            self.links, self.headings = doc.links, doc.headings
            self._blocks = doc.blocks
            # hyperlinks for the terminal: the links to an address with a
            # scheme (not "#heading", not a relative path)
            urls = {str(k): u for k, u in enumerate(self.links) if _SCHEME.match(u)}
            self._links = ([[(urls[rid], a, b) for rid, a, b in row if rid in urls]
                            for row in self._regions] if urls else None)
        return self._wrapped

    def row_of_line(self, line):
        """The row (from the top of the text, not of the view) that shows
        line ``line`` (0-based) of the Markdown source at the view's width:
        exact at the start of a block and in code, an estimate inside a
        wrapped paragraph. See ``markdown.Document.row_of_line``."""
        rows = self._rows()
        return markdown.row_of_line(self._blocks, len(rows), line)

    def marked_link(self):
        """The address of the marked link, or None."""
        self._rows()
        for rid in self.marked:
            if rid.isdigit() and int(rid) < len(self.links):
                return self.links[int(rid)]
        return None

    def scroll_to_heading(self, ref):
        """Put a heading on the top row: ``ref`` is an index into
        ``headings``, the heading's text or its anchor (``"#the-heading"``).
        False when there is no such heading."""
        self._rows()
        if isinstance(ref, int):
            found = [self.headings[ref]] if 0 <= ref < len(self.headings) else []
        else:
            want = markdown.slug(str(ref).lstrip("#"))
            found = [h for h in self.headings if markdown.slug(h[1]) == want]
        if not found:
            return False
        self.scroll_to(found[0][2])
        return True

    def _follow(self, rid, app):
        if not (rid.isdigit() and int(rid) < len(self.links)):
            return
        url = self.links[int(rid)]
        if url.startswith("#") and self.scroll_to_heading(url):
            return
        if self.on_link is not None:
            self.on_link(url, app)


# ---------------------------------------------------------------------------
# Spinner
# ---------------------------------------------------------------------------
@register
class Spinner(Widget):
    """Non-focusable busy indicator. Draws nothing while ``.active`` is
    False so the screen buffer stays byte-identical when idle."""
    kind = "spinner"

    PROPS = Widget.PROPS + (
        ("label", "str", "", "Caption drawn after the spinner glyph."),
        ("role", "role", "accent", "Theme role for glyph and caption."),
    )

    _FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, x, y, label="", role="accent"):
        super().__init__(x, y, display_width(label) + 2, 1, focusable=False)
        self.label, self.role = label, role
        self.active = False
        self._frame = 0

    def tick(self):
        self._frame = (self._frame + 1) % len(self._FRAMES)

    def draw(self, scr, t, app, focused):
        if not self.active:
            return
        ch = self._FRAMES[self._frame]
        scr.put(self.x, self.y, ch, self.role, "winBg", BOLD)
        if self.label:
            scr.text(self.x + 2, self.y, self.label, self.role, "winBg")


# ---------------------------------------------------------------------------
# HighlightListBox
# ---------------------------------------------------------------------------
@register
class HighlightListBox(ListBox):
    """ListBox with ENTER-to-activate, per-substring highlighting, and an
    optional per-item ``render`` callback for multi-role rows.

    ``on_select(index, app)`` keeps the parent's semantics unchanged (fires
    only when UP/DOWN/click actually change the selection). ENTER is new:
    it calls ``on_activate(index, app)`` and does not touch ``sel``.

    ``highlight`` is a list of substrings matched case-insensitively; matched
    characters are drawn with the "hotkey" role foreground and BOLD.

    ``render(item) -> [(text, role), ...]`` lets a row be composed of
    differently-styled segments (e.g. a tag then a title). When ``render``
    is None, a row falls back to ``str(item)`` drawn in the default
    selected/unselected role, matching plain ListBox rendering.
    """
    kind = "hlistbox"
    hint = "hint.hlistbox"

    PROPS = ListBox.PROPS + (
        ("on_activate", "callable", None, "on_activate(index, app) on Enter."),
        ("highlight", "list[str]", None, "Substrings matched case-insensitively."),
        ("render", "callable", None, "render(item) -> [(text, role), …] for styled rows."),
    )

    def __init__(self, x, y, items, sel=0, w=26, h=6, on_select=None,
                 on_activate=None, highlight=None, render=None):
        super().__init__(x, y, items, sel=sel, w=w, h=h, on_select=on_select)
        self.on_activate = on_activate
        self.highlight = highlight
        self.render = render

    def draw(self, scr, t, app, focused):
        p = self._part
        br = p(t, "borderFocus" if focused else "border")
        lbg, lfg = p(t, "bg"), p(t, "fg")
        sbg, sfg = p(t, "selBg"), p(t, "selFg")
        match = p(t, "match")
        self._ensure()
        cx, cy, iw = self._content()
        v = self._vis()
        n = min(v, len(self.items) - self.top)
        self.draw_frame_around(scr, cx, cy, iw, n, None, br, lbg, "single")
        for r in range(max(0, n)):
            idx = self.top + r
            if idx >= len(self.items):
                break
            on = idx == self.sel
            bg, fg = (sbg, sfg) if on else (lbg, lfg)
            yy = cy + r
            scr.fill(cx, yy, iw, 1, " ", fg, bg)
            item = self.items[idx]
            segs = self.render(item) if self.render else [(str(item), fg)]
            col, remaining = cx + 1, iw - 1  # leading blank column, like ListBox
            for text, role in segs:
                if remaining <= 0:
                    break
                # Hard cut per segment: rows are composed of several styled
                # runs, so an '…' would land mid-row rather than at its end.
                shown = Screen.fit(text, remaining, ellipsis=False)
                scr.text(col, yy, shown, role, bg, BOLD if on else 0)
                if self.highlight:
                    self._draw_highlight(scr, col, yy, shown, bg, fg=match)
                col += display_width(shown)
                remaining -= display_width(shown)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(self.items), v, self.top, focused, t=t)

    def _draw_highlight(self, scr, x0, yy, shown, bg, *, fg="hotkey"):
        low = shown.lower()
        for term in self.highlight:
            if not term:
                continue
            tl = term.lower()
            start = 0
            while True:
                i = low.find(tl, start)
                if i < 0:
                    break
                for k in range(i, i + len(term)):
                    if 0 <= k < len(shown):
                        scr.put(x0 + k, yy, shown[k], fg, bg, BOLD)
                start = i + len(term)

    @widget_action("list.activate", keys=("ENTER",), label="@act.list.activate")
    def act_activate_item(self, app):
        if self.on_activate:
            self.on_activate(self.sel, app)
        self.emit("activated", app, value=self.sel)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return super().on_key(key, app)


# ---------------------------------------------------------------------------
# SearchInput
# ---------------------------------------------------------------------------
@register
class SearchInput(TextInput):
    """TextInput with ENTER-to-submit and change notification.

    ``on_submit(value, app)`` fires on ENTER (consumed, returns True).
    ``on_change(value, app)`` fires after any other key that both the
    parent handles and actually changes ``.value`` — e.g. typing or
    Backspace/Delete, but not caret-only movement like LEFT/RIGHT/HOME/END.
    No debouncing here; callers that want debounced search should do it in
    their own ``on_tick``.
    """
    kind = "searchinput"
    hint = "hint.searchinput"

    PROPS = TextInput.PROPS + (
        ("on_change", "callable", None, "on_change(value, app) after an edit."),
        ("on_submit", "callable", None, "on_submit(value, app) on Enter."),
    )

    def __init__(self, x, y, w=22, value="", placeholder="", on_change=None, on_submit=None):
        super().__init__(x, y, w=w, value=value, placeholder=placeholder)
        self.on_change = on_change
        self.on_submit = on_submit

    @widget_action("text.submit", keys=("ENTER",), label="@act.text.submit")
    def act_submit(self, app):
        if self.on_submit:
            self.on_submit(self.value, app)
        self.emit("submitted", app, value=self.value)

    def on_key(self, key, app):
        before = self.value
        r = self.run_key_action(key, app) or super().on_key(key, app)
        if r and self.value != before and self.on_change:
            self.on_change(self.value, app)
        return r


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"random": ("random", None)})
