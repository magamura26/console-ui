"""
widgets_input.py — the input widget family (Group E2).

Like ``widgets_ext.py``, this module *composes* the base ``Widget`` API rather
than modifying it: every class subclasses ``Widget`` (or an existing widget)
from ``console_ui.widgets``, reuses the shared drawing helpers
(``draw_scrollbar``) and the ``forms._wrap`` word-wrap helper, and registers
its status-bar hints at the bottom of the file. Nothing in ``widgets.py``,
``app.py`` or ``forms.py`` changes.

Contents
--------
``TextArea``       multi-line editor (wrap or horizontal scroll)
``MaskedInput``    fixed-format entry (``9`` digit / ``A`` letter / ``X`` any)
``SpinBox``        numeric entry with ``▴``/``▾`` arrows (alias ``NumberInput``)
``CheckList``      multi-select list, ``[✗]`` per row
``TimePicker``     ``hh:mm[:ss]`` with per-segment arrows
``PasswordInput``  ``TextInput(masked=True)`` plus a Ctrl+R reveal toggle
``ComboBox``       editable field with an autocomplete ``popup_list``

Conventions followed:

* text is clipped with ``Screen.text(..., clip=, ellipsis=)`` / ``Screen.fit``,
  never with a bare slice;
* widths that decide placement are measured with ``Screen.display_width``;
* colors are theme *role names* ("winBg", "inputBg", "accent", …) resolved by
  the palette at render time — never hex;
* every class declares ``PROPS`` (``Widget.PROPS`` plus its own) and a ``kind``
  that has a ``hint`` (or an ``app.HINTS`` entry).
"""
import datetime

from .actions import widget_action
from .screen import BOLD, display_width
from .gutter import LineGutter
from .widgets import (Widget, TextInput, _nav, clean_paste, col_of, draw_caret,
                      draw_field, draw_scrollbar, index_at_col, register,
                      slice_cols, split_shift, word_left, word_right)
from . import forms

__all__ = ["TextArea", "MaskedInput", "SpinBox", "NumberInput", "CheckList",
           "TimePicker", "PasswordInput", "ComboBox"]


def _text_move(id, base, shift, keys):
    """One TextArea caret-move action: ``base`` is the plain navigation key
    the move is made for, ``shift`` extends the selection."""
    @widget_action(id, keys=keys, label="@act." + id)
    def act(self, app):
        self._move(base, shift)
    return act


# ---------------------------------------------------------------------------
# TextArea
# ---------------------------------------------------------------------------
def _common_run(old, new, limit, from_end=False):
    """Length of the common prefix (suffix with ``from_end``) of the lists
    ``old`` and ``new``, at most ``limit``. Compares growing slices in C (list
    equality tries identity before ``==``, and undo snapshots share their
    strings), then bisects the first slice that differs: no per-line Python
    loop over a long unchanged run."""
    lo_n, ln_n = len(old), len(new)
    if from_end:
        def same(i, j):
            return old[lo_n - j:lo_n - i] == new[ln_n - j:ln_n - i]
    else:
        def same(i, j):
            return old[i:j] == new[i:j]
    k, step = 0, 16
    while k < limit:
        j = min(limit, k + step)
        if not same(k, j):
            lo, hi = k, j               # [k, lo) equal; a difference in [lo, hi)
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if same(lo, mid):
                    lo = mid
                else:
                    hi = mid
            return lo
        k = j
        step <<= 1
    return limit


@register
class TextArea(Widget):
    """Multi-line text editor.

    ``TextArea(x, y, w=40, h=8, text="", wrap=True, read_only=False,
    on_change=None)``

    The content model is ``self.lines`` (a list of logical, unwrapped lines);
    ``.text`` reads and writes it as one newline-joined string. The caret is
    ``(self.row, self.col)`` — a logical line index and a column inside it.

    Display rows are the *visual* rows: with ``wrap=True`` each logical line is
    word-wrapped to the inner width with ``forms._wrap`` (the same helper
    ``TextView`` uses) and each wrapped segment is one display row; with
    ``wrap=False`` one logical line is one display row and ``hscroll`` shifts
    the window horizontally (in display columns). ``top`` scrolls vertically
    over display rows and the scrollbar sits on the right frame column,
    exactly like ``TextView``.

    Keys: printable characters insert, Enter splits, Backspace/Delete join or
    remove, ←/→ walk the text (crossing line ends), ``CTRL_LEFT``/``CTRL_RIGHT``
    by words, ↑/↓ move one *display* row keeping the goal column, Home/End
    jump to the start/end of the logical line, PgUp/PgDn move one page. The
    ``SHIFT_`` variants of the movement keys extend a selection from
    ``sel_anchor`` (a ``(row, col)``), which typing, Enter, Backspace and
    Delete replace or remove; :meth:`copy_text` returns it. ``CTRL_Z`` /
    ``CTRL_Y`` undo and redo — consecutive single-character inserts are one
    step, a paste (``on_paste``: multi-line insert at the caret) is one step.
    With ``read_only=True`` the editing keys and pastes are left unhandled
    (they fall through to the app) and only navigation works.

    ``on_change(text, app)`` fires after any key that actually changes the
    content, matching ``SearchInput.on_change``'s ``(value, app)`` shape.

    ``line_numbers=True`` draws a :class:`~console_ui.gutter.LineGutter` left
    of the text (wrapped continuation rows blank, the caret's line bold); the
    text gets the remaining width. It is left out while the widget is too
    narrow for both.

    Syntax highlighting: assign a highlighter, e.g.
    ``ta.highlighter = syntax.Highlighter("python")`` (``from console_ui
    import syntax``; ``syntax.Highlighter(syntax.get_language(filename=path))``
    picks the language from a file name, ``app=app`` lets it refine huge
    files in idle time). Every edit tells it which lines changed; each draw
    hands it ``app.palette`` so the colours follow the theme. None (the
    default) draws exactly as without the feature.
    """

    kind = "textarea"
    watched = ("text",)
    stretch = "both"
    min_wh = (3, 3)
    hint = "hint.textarea"

    PROPS = Widget.PROPS + (
        ("text", "str", "", "Initial content; '\\n' separates lines."),
        ("wrap", "bool", True, "Word-wrap to the inner width instead of scrolling horizontally."),
        ("read_only", "bool", False, "Navigation still works; editing keys are refused."),
        ("on_change", "callable", None, "on_change(text, app) after any edit."),
        ("line_numbers", "bool", False, "Line-number gutter left of the text."),
    )

    line_numbers = False
    _gutter = None              # LineGutter, made on first use

    # Optional highlighter: ``spans(index, text) -> [(start, end, role)]``
    # (str indices into the logical line, end exclusive), ``style(role)`` ->
    # None (default colours), ``"#rrggbb"`` / role name (foreground) or
    # ``(fg, attrs)``; ``invalidate(index)`` on edits; optional
    # ``attach(get_line, line_count)`` when assigned. None paints as before.
    _highlighter = None
    _hl_lines = None

    @property
    def highlighter(self):
        return self._highlighter

    @highlighter.setter
    def highlighter(self, hl):
        self._highlighter = hl
        self._hl_lines = list(self.lines) if hl is not None else None
        att = getattr(hl, "attach", None)
        if att is not None:
            att(lambda i: self.lines[i], lambda: len(self.lines))

    def _hl_sync(self, whole=False):
        """Tell the highlighter which lines an edit changed."""
        # The first changed line is invalidated first: a highlighter that
        # tracks ``line_count`` (syntax.Highlighter) moves its stored states
        # by the count difference at that line; then every other changed line.
        hl = self._highlighter
        if hl is None:
            return
        old, new = self._hl_lines, self.lines
        if whole:
            object.__setattr__(self, "_hl_lines", list(new))
            reset = getattr(hl, "reset", None)
            if reset is not None:       # a new text: forget every state
                reset()
            else:
                hl.invalidate(0)
            return
        if old is None or (len(old) == len(new) and old == new):
            return
        object.__setattr__(self, "_hl_lines", list(new))
        n = min(len(old), len(new))
        a = _common_run(old, new, n)
        b = _common_run(old, new, n - a, True)
        if a >= len(new):               # only trailing lines were deleted
            a = len(new) - 1
        for i in range(a, max(a + 1, len(new) - b)):
            hl.invalidate(i)

    UNDO_DEPTH = 200

    def __init__(self, x, y, w=40, h=8, text="", wrap=True, read_only=False,
                 on_change=None, line_numbers=False):
        super().__init__(x, y, w, h)
        self.lines = str(text).split("\n") if text else [""]
        self.wrap = wrap
        self.read_only = read_only
        self.on_change = on_change
        self.line_numbers = line_numbers
        self.row = 0
        self.col = 0
        self.top = 0
        self.hscroll = 0
        self._goal = 0
        self._cache_key = None
        self._rows_cache = []
        self.sel_anchor = None       # (row, col) or None
        self._undo, self._redo = [], []
        self._coalesce = False

    # -- content -----------------------------------------------------------
    @property
    def text(self):
        return "\n".join(self.lines)

    @text.setter
    def text(self, s):
        self.set_text(s)

    def set_text(self, s):
        self.lines = str(s).split("\n") if s else [""]
        self.row = self.col = self.top = self.hscroll = self._goal = 0
        self.sel_anchor = None
        self._undo, self._redo = [], []
        self._coalesce = False
        self._hl_sync(True)

    def _line(self):
        return self.lines[self.row]

    def _fire(self, app):
        if self.on_change:
            self.on_change(self.text, app)
        self.notify_changed("text", app)

    # -- selection / undo ---------------------------------------------------
    def selection(self):
        """``((r0, c0), (r1, c1))`` in document order, or None."""
        a, b = self.sel_anchor, (self.row, self.col)
        if a is None or a == b:
            return None
        return (a, b) if a < b else (b, a)

    def copy_text(self):
        r = self.selection()
        if not r:
            return ""
        (r0, c0), (r1, c1) = r
        if r0 == r1:
            return self.lines[r0][c0:c1]
        parts = [self.lines[r0][c0:]] + self.lines[r0 + 1:r1] + [self.lines[r1][:c1]]
        return "\n".join(parts)

    def _snapshot(self, coalesce=False):
        if coalesce and self._coalesce and self._undo:
            return
        self._undo.append((list(self.lines), self.row, self.col))
        del self._undo[:-self.UNDO_DEPTH]
        self._redo = []
        self._coalesce = coalesce

    def _restore(self, state):
        self.lines, self.row, self.col = list(state[0]), state[1], state[2]
        self.sel_anchor = None
        self._coalesce = False

    def undo(self):
        if not self._undo:
            return False
        self._redo.append((list(self.lines), self.row, self.col))
        self._restore(self._undo.pop())
        self._hl_sync()
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append((list(self.lines), self.row, self.col))
        self._restore(self._redo.pop())
        self._hl_sync()
        return True

    def _delete_selection(self):
        r = self.selection()
        self.sel_anchor = None
        if not r:
            return False
        (r0, c0), (r1, c1) = r
        self.lines[r0:r1 + 1] = [self.lines[r0][:c0] + self.lines[r1][c1:]]
        self.invalidate()               # ``lines`` changed in place
        self.row, self.col = r0, c0
        return True

    def _insert(self, text):
        """Insert ``text`` (may hold newlines) at the caret."""
        parts = text.split("\n")
        ln = self._line()
        head, tail = ln[:self.col], ln[self.col:]
        self.invalidate()               # ``lines`` changes in place below
        if len(parts) == 1:
            self.lines[self.row] = head + parts[0] + tail
            self.col += len(parts[0])
            return
        new = [head + parts[0]] + parts[1:-1] + [parts[-1] + tail]
        self.lines[self.row:self.row + 1] = new
        self.row += len(parts) - 1
        self.col = len(parts[-1])

    # -- geometry ----------------------------------------------------------
    def _inner_w(self):
        # -2 for the two frame columns; the scrollbar shares the right one.
        return max(1, self.w - 2 - self._gutter_w())

    def _gutter_w(self):
        """Columns of the line-number gutter (0 when off or too narrow)."""
        if not self.line_numbers:
            return 0
        g = self._gutter
        if g is None:
            g = LineGutter()
            object.__setattr__(self, "_gutter", g)
        gw = g.width(len(self.lines))
        return gw if self.w - 2 - gw >= 1 else 0

    def _draw_gutter(self, scr, rows, v, gw):
        """Line numbers for the visible display rows: a number on the first
        row of each logical line, blank on continuation rows and below."""
        out = []
        for r in range(v):
            idx = self.top + r
            if idx >= len(rows):
                out.append(None)
                continue
            li = rows[idx][0]
            out.append(li if idx == 0 or rows[idx - 1][0] != li else None)
        self._gutter.draw(scr, self.x + 1, self.y + 1, out, current=self.row, width=gw)

    def _vis(self):
        return max(1, self.h - 2)

    def _rows(self):
        """Display rows as ``(line_idx, start_col, text)``.

        ``start_col`` is the offset of the segment inside its logical line, so
        the caret's (row, col) can be mapped to a display cell and back.
        Cached on (content, inner width, wrap)."""
        key = (tuple(self.lines), self._inner_w(), self.wrap)
        if key != self._cache_key:
            self._cache_key = key
            out = []
            if self.wrap:
                iw = self._inner_w()
                for i, ln in enumerate(self.lines):
                    pos = 0
                    for seg in forms._wrap(ln, iw):
                        j = ln.find(seg, pos) if seg else pos
                        if j < 0:
                            j = pos
                        out.append((i, j, seg))
                        pos = j + len(seg)
            else:
                out = [(i, 0, ln) for i, ln in enumerate(self.lines)]
            self._rows_cache = out or [(0, 0, "")]
        return self._rows_cache

    def _caret_row(self):
        """(display row index, index inside that row's segment) for the caret."""
        rows = self._rows()
        last = 0
        for i, (li, st, seg) in enumerate(rows):
            if li < self.row:
                continue
            if li > self.row:
                break
            last = i
            if self.col <= st + len(seg):
                return i, max(0, self.col - st)   # col in blanks wrap dropped
        li, st, seg = rows[last]
        return last, max(0, min(len(seg), self.col - st))

    def _ensure(self):
        rows = self._rows()
        r, c = self._caret_row()
        v, n = self._vis(), len(rows)
        if r < self.top:
            self.top = r
        if r >= self.top + v:
            self.top = r - v + 1
        self.top = max(0, min(max(0, n - v), self.top))
        if not self.wrap:
            iw = self._inner_w()
            cc = col_of(rows[r][2], c)
            if cc < self.hscroll:
                self.hscroll = cc
            if cc >= self.hscroll + iw:
                self.hscroll = cc - iw + 1
        else:
            self.hscroll = 0

    # -- draw --------------------------------------------------------------
    def _sel_span(self, li, st, seg):
        """Selected index range ``(a, b)`` inside this display row, or None."""
        r = self.selection()
        if not r:
            return None
        (r0, c0), (r1, c1) = r
        if li < r0 or li > r1:
            return None
        a = c0 - st if li == r0 else 0
        b = c1 - st if li == r1 else len(seg) + (1 if li < r1 else 0)
        a, b = max(0, a), min(len(seg) + 1, b)
        return (a, b) if b > a else None

    def _draw_hl(self, scr, x0, yy, li, st, seg, iw, cache):
        """Paint the highlighter's spans over one display row (the selection
        is painted afterwards and wins)."""
        hl = self._highlighter
        if li not in cache:
            cache[li] = hl.spans(li, self.lines[li]) or []
        ascii_ = seg.isascii()          # columns == indices: plain slices
        for s0, e0, role in cache[li]:
            a, b = max(0, s0 - st), min(len(seg), e0 - st)
            if b <= a:
                continue
            key = ("style", role)       # hl.style() once per role and frame
            style = cache.get(key, key)
            if style is key:
                style = cache[key] = hl.style(role)
            if style is None:
                continue
            fg, at = (style if isinstance(style, tuple) else (style, 0))
            if ascii_:
                c0, c1 = max(self.hscroll, a), min(self.hscroll + iw, b)
                if c1 > c0:
                    scr.text(x0 + c0 - self.hscroll, yy, seg[c0:c1],
                             fg or "inputFg", "winBg2", at or 0, clip=c1 - c0)
                continue
            c0 = max(self.hscroll, col_of(seg, a))
            c1 = min(self.hscroll + iw, col_of(seg, b))
            if c1 > c0:
                scr.text(x0 + c0 - self.hscroll, yy, slice_cols(seg, c0, c1 - c0),
                         fg or "inputFg", "winBg2", at or 0, clip=c1 - c0)

    def draw(self, scr, t, app, focused):
        br = "accent" if focused else "border"
        scr.box(self.x, self.y, self.w, self.h, br, "winBg2", "single")
        hl = self._highlighter
        if hl is not None:
            self._hl_sync()             # ``lines`` assigned or changed outside the keys
            pal = getattr(app, "palette", None)
            if pal is not None and getattr(hl, "palette", pal) is not pal:
                hl.palette = pal        # theme-tuned colours from hl.style()
        self._ensure()
        rows, v, iw = self._rows(), self._vis(), self._inner_w()
        cr, cc = self._caret_row()
        gw = self._gutter_w()
        if gw:
            self._draw_gutter(scr, rows, v, gw)
        x0 = self.x + 1 + gw
        hlc = {}
        for r in range(v):
            idx = self.top + r
            if idx >= len(rows):
                break
            li, st, seg = rows[idx]
            yy = self.y + 1 + r
            shown = seg if self.wrap else slice_cols(seg, self.hscroll)
            scr.text(x0, yy, shown, "inputFg", "winBg2", 0,
                     clip=iw, ellipsis=not self.wrap)
            if self._highlighter is not None:
                self._draw_hl(scr, x0, yy, li, st, seg, iw, hlc)
            span = self._sel_span(li, st, seg)
            if span:
                a, b = span
                c0 = max(self.hscroll, col_of(seg, a))
                c1 = min(self.hscroll + iw, col_of(seg, min(b, len(seg))) + (b > len(seg)))
                if c1 > c0:
                    scr.text(x0 + c0 - self.hscroll, yy,
                             slice_cols(seg + " ", c0, c1 - c0), "selFg", "selBg",
                             0, clip=c1 - c0)
        if focused and self.top <= cr < self.top + v:
            _, _, seg = rows[cr]
            off = col_of(seg, cc) - self.hscroll
            if 0 <= off < iw:
                cch = seg[cc] if cc < len(seg) else " "
                draw_caret(scr, x0 + off, self.y + 1 + (cr - self.top), cch, "winBg2")
        draw_scrollbar(scr, self.x + self.w - 1, self.y, self.h,
                       len(rows), v, self.top, focused, t=t)

    # -- keys --------------------------------------------------------------
    def on_key(self, key, app):
        self._vertical = False
        self._drop_empty_anchor()
        handled = self.run_key_action(key, app) or self._type_key(key, app)
        self._hl_sync()
        if handled and not self._vertical:
            self._goal = self._caret_row()[1]
        return handled

    def _drop_empty_anchor(self):
        """An anchor on the caret (shift-move there and back) selects
        nothing; an edit would leave it pointing at a stale position (past a
        joined line: IndexError; before typed text: a phantom selection).
        A shifted move re-anchors at the caret, so dropping it is safe."""
        if self.sel_anchor is not None and not self.selection():
            self.sel_anchor = None

    def _nav_to(self, base, rows):
        """``(row, col, vertical)`` the caret moves to for a navigation
        ``base`` key, or None when ``base`` is not one."""
        if base == "LEFT":
            if self.col > 0:
                return self.row, self.col - 1, False
            if self.row > 0:
                return self.row - 1, len(self.lines[self.row - 1]), False
            return self.row, self.col, False
        if base == "RIGHT":
            if self.col < len(self._line()):
                return self.row, self.col + 1, False
            if self.row < len(self.lines) - 1:
                return self.row + 1, 0, False
            return self.row, self.col, False
        if base == "CTRL_LEFT":
            if self.col == 0 and self.row > 0:
                return self.row - 1, len(self.lines[self.row - 1]), False
            return self.row, word_left(self._line(), self.col), False
        if base == "CTRL_RIGHT":
            if self.col == len(self._line()) and self.row < len(self.lines) - 1:
                return self.row + 1, 0, False
            return self.row, word_right(self._line(), self.col), False
        if base in ("UP", "DOWN"):
            r, _ = self._caret_row()
            nr = r - 1 if base == "UP" else r + 1
            if 0 <= nr < len(rows):
                li, st, seg = rows[nr]
                return li, st + min(self._goal, len(seg)), True
            return self.row, self.col, True
        if base in ("PGUP", "PGDN"):
            r, _ = self._caret_row()
            step = self._vis()
            nr = max(0, min(len(rows) - 1, r - step if base == "PGUP" else r + step))
            li, st, seg = rows[nr]
            return li, st + min(self._goal, len(seg)), True
        if base == "HOME":
            return self.row, 0, False
        if base == "END":
            return self.row, len(self._line()), False
        return None

    def _move(self, base, shift):
        """Move the caret for the navigation key ``base``; ``shift`` extends
        the selection. Sets ``_vertical`` so ``on_key`` keeps the goal column
        after UP / DOWN / PGUP / PGDN."""
        row, col, vertical = self._nav_to(base, self._rows())
        if shift:
            if self.sel_anchor is None:
                self.sel_anchor = (self.row, self.col)
        else:
            self.sel_anchor = None
        self.row, self.col = row, col
        self._vertical = vertical
        self._coalesce = False

    # Navigation actions: one per move, plain and with the selection extended.
    act_left = _text_move("text.left", "LEFT", False, ("LEFT",))
    act_right = _text_move("text.right", "RIGHT", False, ("RIGHT",))
    act_word_left = _text_move("text.word_left", "CTRL_LEFT", False, ("CTRL_LEFT",))
    act_word_right = _text_move("text.word_right", "CTRL_RIGHT", False, ("CTRL_RIGHT",))
    act_up = _text_move("text.up", "UP", False, ("UP",))
    act_down = _text_move("text.down", "DOWN", False, ("DOWN",))
    act_page_up = _text_move("text.page_up", "PGUP", False, ("PGUP",))
    act_page_down = _text_move("text.page_down", "PGDN", False, ("PGDN",))
    act_home = _text_move("text.home", "HOME", False, ("HOME",))
    act_end = _text_move("text.end", "END", False, ("END",))
    act_select_left = _text_move("text.select_left", "LEFT", True, ("SHIFT_LEFT",))
    act_select_right = _text_move("text.select_right", "RIGHT", True, ("SHIFT_RIGHT",))
    act_select_word_left = _text_move("text.select_word_left", "CTRL_LEFT", True,
                                      ("CTRL_SHIFT_LEFT", "SHIFT_CTRL_LEFT"))
    act_select_word_right = _text_move("text.select_word_right", "CTRL_RIGHT", True,
                                       ("CTRL_SHIFT_RIGHT", "SHIFT_CTRL_RIGHT"))
    act_select_up = _text_move("text.select_up", "UP", True, ("SHIFT_UP",))
    act_select_down = _text_move("text.select_down", "DOWN", True, ("SHIFT_DOWN",))
    act_select_page_up = _text_move("text.select_page_up", "PGUP", True, ("SHIFT_PGUP",))
    act_select_page_down = _text_move("text.select_page_down", "PGDN", True, ("SHIFT_PGDN",))
    act_select_home = _text_move("text.select_home", "HOME", True, ("SHIFT_HOME",))
    act_select_end = _text_move("text.select_end", "END", True, ("SHIFT_END",))

    @widget_action("text.undo", keys=("CTRL_Z",), label="@act.text.undo",
                   enabled=lambda w, a: not w.read_only)
    def act_undo(self, app):
        if self.undo():
            self._fire(app)

    @widget_action("text.redo", keys=("CTRL_Y",), label="@act.text.redo",
                   enabled=lambda w, a: not w.read_only)
    def act_redo(self, app):
        if self.redo():
            self._fire(app)

    @widget_action("text.newline", keys=("ENTER",), label="@act.text.newline",
                   enabled=lambda w, a: not w.read_only)
    def act_newline(self, app):
        self._snapshot()
        self._delete_selection()
        self._insert("\n")
        self._fire(app)

    @widget_action("text.backspace", keys=("BACKSPACE",), label="@act.text.backspace",
                   enabled=lambda w, a: not w.read_only)
    def act_backspace(self, app):
        self.invalidate()           # ``lines`` changes in place below
        if self.selection():
            self._snapshot()
            self._delete_selection()
            self._fire(app)
        elif self.col > 0:
            self._snapshot()
            ln = self._line()
            self.lines[self.row] = ln[:self.col - 1] + ln[self.col:]
            self.col -= 1
            self._fire(app)
        elif self.row > 0:
            self._snapshot()
            prev = self.lines[self.row - 1]
            self.col = len(prev)
            self.lines[self.row - 1] = prev + self.lines.pop(self.row)
            self.row -= 1
            self._fire(app)

    @widget_action("text.delete", keys=("DELETE",), label="@act.text.delete",
                   enabled=lambda w, a: not w.read_only)
    def act_delete(self, app):
        self.invalidate()           # ``lines`` changes in place below
        ln = self._line()
        if self.selection():
            self._snapshot()
            self._delete_selection()
            self._fire(app)
        elif self.col < len(ln):
            self._snapshot()
            self.lines[self.row] = ln[:self.col] + ln[self.col + 1:]
            self._fire(app)
        elif self.row < len(self.lines) - 1:
            self._snapshot()
            self.lines[self.row] = ln + self.lines.pop(self.row + 1)
            self._fire(app)

    def _type_key(self, key, app):
        """Free typing: a printable character replaces the selection."""
        if self.read_only:
            return False
        if len(key) == 1 and key.isprintable():
            if self.selection():
                self._snapshot()
                self._delete_selection()
            else:
                self._snapshot(coalesce=True)
            self._insert(key)
            self._fire(app)
            return True
        return False

    def on_paste(self, text, app):
        """Insert the pasted text at the caret, newlines included, as one
        undo step (replacing the selection). Refused while read-only."""
        if self.read_only:
            return False
        self._drop_empty_anchor()
        self._snapshot()
        self._delete_selection()
        self._insert(clean_paste(text, newline="\n"))
        self._hl_sync()
        self._goal = self._caret_row()[1]
        self._fire(app)
        return True

    def _cell_to_caret(self, lx, ly):
        rows = self._rows()
        idx = self.top + (ly - 1)
        if not (0 <= idx < len(rows)):
            return None
        li, st, seg = rows[idx]
        col = max(0, lx - 1 - self._gutter_w()) + (0 if self.wrap else self.hscroll)
        return li, st + min(len(seg), index_at_col(seg, col))

    def on_click(self, app, lx, ly, btn=0):
        pos = self._cell_to_caret(lx, ly)
        if pos is None:
            return
        self.sel_anchor = None
        self.row, self.col = pos
        self._goal = self._caret_row()[1]
        self._coalesce = False

    def on_drag(self, app, lx, ly):
        """Dragging extends a selection from the pressed cell."""
        pos = self._cell_to_caret(lx, ly)
        if pos is None:
            return
        anchor = (self.row, self.col) if self.sel_anchor is None else self.sel_anchor
        self.row, self.col = pos
        self.sel_anchor = anchor if anchor != pos else None
        self._goal = self._caret_row()[1]

    def on_wheel(self, d, app):
        n, v = len(self._rows()), self._vis()
        self.top = max(0, min(max(0, n - v), self.top + d * 3))
        return True


# ---------------------------------------------------------------------------
# MaskedInput
# ---------------------------------------------------------------------------
_MASK_CLASSES = {
    "9": lambda c: c.isdigit(),
    "A": lambda c: c.isalpha(),
    "X": lambda c: c.isprintable(),
}


@register
class MaskedInput(Widget):
    """Fixed-format single-row entry (IP, MAC, serial, date, …).

    ``MaskedInput(x, y, w=None, mask="999.999.999.999", value="",
    on_change=None)``

    Mask characters: ``9`` a digit, ``A`` a letter, ``X`` any printable
    character. Anything else is a **literal**: it is drawn as-is, can never be
    typed over, and the caret skips across it. Unfilled editable slots show
    ``_``.

    ``w`` defaults to the mask width plus the two ``▏``/``▕`` edge columns, so
    the field is exactly as wide as the format it accepts.

    ``.value`` is the whole field including literals and ``_`` placeholders;
    ``.raw`` is just the characters typed into the editable slots, and
    ``.is_complete()`` says whether every slot is filled. ``set_value()``
    accepts either form (``"192.168.0.1"`` and ``"19216801"`` fill the same
    slots) — characters that do not fit the slot's class are ignored.

    ``on_change(value, app)`` fires whenever the buffer actually changes.
    """

    kind = "maskedinput"
    watched = ("value",)
    stretch = "w"
    hint = "hint.maskedinput"

    PLACEHOLDER = "_"

    PROPS = Widget.PROPS + (
        ("mask", "str", "999.999.999.999", "9 = digit, A = letter, X = any; other chars are literals."),
        ("value", "str", "", "Initial content, with or without the literals."),
        ("on_change", "callable", None, "on_change(value, app) after any edit."),
    )

    def __init__(self, x, y, w=None, mask="999.999.999.999", value="",
                 on_change=None):
        self.mask = str(mask)
        super().__init__(x, y, w or (display_width(self.mask) + 2), 1)
        self.on_change = on_change
        self._edit = [i for i, m in enumerate(self.mask) if m in _MASK_CLASSES]
        self._edit_set = set(self._edit)
        self.buf = list(self.mask)
        self.caret = self._edit[0] if self._edit else 0
        self.set_value(value)

    # -- content -----------------------------------------------------------
    def _blank(self):
        return [self.PLACEHOLDER if i in self._edit_set else m
                for i, m in enumerate(self.mask)]

    def set_value(self, s):
        """Fill the editable slots from ``s``.

        Characters that fit the current slot's class are placed; a character
        that instead matches the next *literal* jumps the cursor past that
        literal (so "192.168.0.1" moves on to the next group after "0" rather
        than dropping the "."); anything else is ignored."""
        self.buf = self._blank()
        n, pos = len(self.mask), 0
        for c in str(s or ""):
            while pos < n:
                if pos not in self._edit_set:
                    # A literal: the caller may have typed it (advance past
                    # it, consuming the character) or omitted it (skip and
                    # retry the same character in the next slot).
                    pos += 1
                    if self.mask[pos - 1] == c:
                        break
                    continue
                if _MASK_CLASSES[self.mask[pos]](c):
                    self.buf[pos] = c
                    pos += 1
                    break
                # Wrong class here: if the character is the literal that ends
                # this group, jump past it (so "…0.1" starts the next group);
                # otherwise drop it.
                j = pos
                while j < n and j in self._edit_set:
                    j += 1
                if j < n and self.mask[j] == c:
                    pos = j + 1
                break
            if pos >= n:
                break
        self.invalidate()               # ``buf`` was filled in place
        self.caret = self._edit[0] if self._edit else 0

    @property
    def value(self):
        return "".join(self.buf)

    @property
    def raw(self):
        return "".join(self.buf[i] for i in self._edit
                       if self.buf[i] != self.PLACEHOLDER)

    def is_complete(self):
        return all(self.buf[i] != self.PLACEHOLDER for i in self._edit)

    def _fire(self, app):
        if self.on_change:
            self.on_change(self.value, app)
        self.notify_changed("value", app)

    # -- caret over editable slots only ------------------------------------
    def _next(self, i):
        for j in self._edit:
            if j > i:
                return j
        return i

    def _prev(self, i):
        for j in reversed(self._edit):
            if j < i:
                return j
        return i

    def _snap(self, i):
        """Nearest editable slot at or after ``i``, else the last one."""
        for j in self._edit:
            if j >= i:
                return j
        return self._edit[-1] if self._edit else 0

    # -- draw --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        draw_field(scr, self.x, self.y, self.w, focused)
        inner = max(0, self.w - 2)
        text = self.value
        col = 0
        for k, ch in enumerate(self.buf):
            cw = display_width(ch)
            if col + cw > inner:
                break
            lit = k not in self._edit_set
            fg = "textDim" if (lit or ch == self.PLACEHOLDER) else "inputFg"
            scr.put(self.x + 1 + col, self.y, ch, fg, "inputBg",
                    BOLD if (focused and not lit and ch != self.PLACEHOLDER) else 0)
            col += cw
        if focused and self._edit:
            cc = col_of(text, self.caret)
            if cc < inner:
                draw_caret(scr, self.x + 1 + cc, self.y, self.buf[self.caret])

    # -- keys --------------------------------------------------------------
    @widget_action("text.left", keys=("LEFT",), label="@act.text.left")
    def act_left(self, app):
        self.caret = self._prev(self.caret)

    @widget_action("text.right", keys=("RIGHT",), label="@act.text.right")
    def act_right(self, app):
        self.caret = self._next(self.caret)

    @widget_action("text.home", keys=("HOME",), label="@act.text.home")
    def act_home(self, app):
        self.caret = self._edit[0]

    @widget_action("text.end", keys=("END",), label="@act.text.end")
    def act_end(self, app):
        self.caret = self._edit[-1]

    @widget_action("text.backspace", keys=("BACKSPACE",), label="@act.text.backspace")
    def act_backspace(self, app):
        self.invalidate()           # ``buf`` changes in place
        if self.buf[self.caret] != self.PLACEHOLDER:
            self.buf[self.caret] = self.PLACEHOLDER
        else:
            self.caret = self._prev(self.caret)
            self.buf[self.caret] = self.PLACEHOLDER
        self._fire(app)

    @widget_action("text.delete", keys=("DELETE",), label="@act.text.delete")
    def act_delete(self, app):
        if self.buf[self.caret] != self.PLACEHOLDER:
            self.buf[self.caret] = self.PLACEHOLDER
            self.invalidate()       # ``buf`` changed in place
            self._fire(app)

    def on_key(self, key, app):
        if not self._edit:
            return False
        if self.run_key_action(key, app):
            return True
        if len(key) == 1 and key.isprintable():
            if _MASK_CLASSES[self.mask[self.caret]](key):
                self.buf[self.caret] = key
                self.invalidate()       # ``buf`` changed in place
                self.caret = self._next(self.caret)
                self._fire(app)
            return True
        return False

    def on_paste(self, text, app):
        """Type the pasted characters through the mask from the caret:
        a character that fits the slot's class is placed, one that equals a
        literal of the mask is skipped, anything else is dropped."""
        if not self._edit:
            return True
        n = len(self.mask)
        changed = False
        for c in clean_paste(text):
            if _MASK_CLASSES[self.mask[self.caret]](c):
                if self.buf[self.caret] != c:
                    changed = True
                self.buf[self.caret] = c
                nxt = self._next(self.caret)
                if nxt == self.caret:
                    break
                self.caret = nxt
                continue
            # The literal that ends this group jumps to the next group, as
            # set_value does for "192.168.0.1"; anything else is dropped.
            j = self.caret
            while j < n and j in self._edit_set:
                j += 1
            if j < n and self.mask[j] == c:
                self.caret = self._snap(j + 1)
        if changed:
            self.invalidate()           # ``buf`` changed in place
            self._fire(app)
        return True

    def on_click(self, app, lx, ly, btn=0):
        if self._edit:
            self.caret = self._snap(index_at_col(self.value, max(0, lx - 1)))


# ---------------------------------------------------------------------------
# SpinBox / NumberInput
# ---------------------------------------------------------------------------
@register
class SpinBox(Widget):
    """Numeric entry with ``▴``/``▾`` arrows at the right edge.

    ``SpinBox(x, y, w=12, value=0, lo=None, hi=None, step=1, fmt="{}",
    on_change=None)``

    Layout is one row: ``▏`` edge, the value (clipped to ``w - 4`` with an
    ellipsis), ``▴`` at ``x + w - 3``, ``▾`` at ``x + w - 2``, ``▕`` edge.
    Clicking either arrow cell steps the value; the wheel does the same
    (wheel-up increments); ↑/↓ step by ``step`` and PgUp/PgDn by ten steps.
    Home/End jump to ``lo``/``hi`` when those are set.

    Typing digits (and ``-`` / ``.``) builds an edit buffer that is re-parsed
    after every keystroke, so ``value`` is always current; Backspace shortens
    it and Enter (or any step/wheel action) commits and clears it. The result
    is clamped to ``[lo, hi]`` whenever those are not None, and stays an
    ``int`` unless a ``.`` is typed.

    ``on_change(value, app)`` fires whenever the numeric value changes.
    """

    kind = "spinbox"
    PART = "spinBox"
    watched = ("value",)
    stretch = "w"
    min_wh = (3, 1)
    hint = "hint.spinbox"

    PROPS = Widget.PROPS + (
        ("value", "int", 0, "Current number."),
        ("lo", "int", None, "Lower clamp, or None for unbounded."),
        ("hi", "int", None, "Upper clamp, or None for unbounded."),
        ("step", "int", 1, "Increment for the arrows, ↑/↓ and the wheel."),
        ("fmt", "str", "{}", "str.format pattern used to render the value."),
        ("on_change", "callable", None, "on_change(value, app) when the number changes."),
    )

    def __init__(self, x, y, w=12, value=0, lo=None, hi=None, step=1, fmt="{}",
                 on_change=None):
        super().__init__(x, y, max(6, w), 1)
        self.lo, self.hi, self.step, self.fmt = lo, hi, step, fmt
        self.on_change = on_change
        self.value = self.clamp(value)
        self._text = None  # in-progress typed number, or None

    # -- value -------------------------------------------------------------
    def clamp(self, v):
        if self.lo is not None and v < self.lo:
            v = self.lo
        if self.hi is not None and v > self.hi:
            v = self.hi
        return v

    def set_value(self, v, app=None):
        v = self.clamp(v)
        if v != self.value:
            self.value = v
            if self.on_change:
                self.on_change(self.value, app)
        else:
            self.value = v

    def _bump(self, n, app):
        self._text = None
        self.set_value(self.value + n * self.step, app)

    def _parse(self, app):
        s = self._text or ""
        try:
            v = float(s) if ("." in s) else int(s)
        except ValueError:
            return
        self.set_value(v, app)

    def _display(self):
        if self._text is not None:
            return self._text
        try:
            return self.fmt.format(self.value)
        except (ValueError, KeyError, IndexError):
            return str(self.value)

    # -- draw --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        draw_field(scr, self.x, self.y, self.w, focused, t=t, part=self.part or self.PART)
        scr.text(self.x + 1, self.y, self._display(), p(t, "fg"), bg,
                 BOLD if focused else 0, clip=self.w - 4, ellipsis=True)
        arrow = p(t, "focus" if focused else "arrow")
        scr.put(self.x + self.w - 3, self.y, "▴", arrow, bg)
        scr.put(self.x + self.w - 2, self.y, "▾", arrow, bg)

    # -- keys --------------------------------------------------------------
    @widget_action("choice.increase", keys=("UP",), label="@act.choice.increase")
    def act_increase(self, app):
        self._bump(1, app)

    @widget_action("choice.decrease", keys=("DOWN",), label="@act.choice.decrease")
    def act_decrease(self, app):
        self._bump(-1, app)

    @widget_action("choice.increase_page", keys=("PGUP",), label="@act.choice.increase_page")
    def act_increase_page(self, app):
        self._bump(10, app)

    @widget_action("choice.decrease_page", keys=("PGDN",), label="@act.choice.decrease_page")
    def act_decrease_page(self, app):
        self._bump(-10, app)

    @widget_action("choice.minimum", keys=("HOME",), label="@act.choice.minimum",
                   enabled=lambda w, a: w.lo is not None)
    def act_minimum(self, app):
        self._text = None
        self.set_value(self.lo, app)

    @widget_action("choice.maximum", keys=("END",), label="@act.choice.maximum",
                   enabled=lambda w, a: w.hi is not None)
    def act_maximum(self, app):
        self._text = None
        self.set_value(self.hi, app)

    @widget_action("choice.commit", keys=("ENTER",), label="@act.choice.commit")
    def act_commit(self, app):
        self._text = None

    @widget_action("text.backspace", keys=("BACKSPACE",), label="@act.text.backspace")
    def act_backspace(self, app):
        if self._text:
            self._text = self._text[:-1]
            self._parse(app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if len(key) == 1 and (key.isdigit() or key in "-+."):
            self._text = (self._text or "") + key
            self._parse(app)
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        if lx == self.w - 3:
            self._bump(1, app)
        elif lx == self.w - 2:
            self._bump(-1, app)

    def on_drag(self, app, lx, ly):
        """Deliberately inert: the base forwards drags to on_click, which
        would fire the arrow repeatedly for every motion report."""
        pass

    def on_wheel(self, d, app):
        # d is +1 for wheel-down, -1 for wheel-up (see ListBox.on_wheel).
        self._bump(-d, app)
        return True


NumberInput = SpinBox  # the plan names the widget both ways


# ---------------------------------------------------------------------------
# CheckList
# ---------------------------------------------------------------------------
@register
class CheckList(Widget):
    """Multi-select list: one ``[✗] label`` / ``[ ] label`` row per item.

    ``CheckList(x, y, items, checked=None, w=None, h=None, on_change=None)``

    ``checked`` is a set of item indices; it is **copied** into
    ``self.checked``, so passing the same set to two lists does not link them
    and the default (``None``) gives each instance a fresh empty set.

    ↑/↓/PgUp/PgDn/Home/End move the cursor, Space toggles the row under it,
    ``a`` checks everything and ``n`` clears everything. Clicking a row moves
    the cursor there and toggles it when the click lands on the ``[ ]`` marker.
    The list scrolls when it has more items than rows and the scrollbar sits on
    the right frame column.

    ``on_change(checked, app)`` fires after any change with the (live) set of
    checked indices — a set rather than one index, because ``a``/``n`` change
    many rows at once.
    """

    kind = "checklist"
    PART = "checkList"
    watched = ("checked",)
    stretch = "both"
    min_wh = (6, 3)
    hint = "hint.checklist"

    PROPS = Widget.PROPS + (
        ("items", "list[str]", (), "Row labels."),
        ("checked", "list[str]", (), "Indices that start checked."),
        ("on_change", "callable", None, "on_change(checked_set, app) after any toggle."),
    )

    def __init__(self, x, y, items, checked=None, w=None, h=None, on_change=None):
        items = list(items)
        if w is None:
            widest = max((display_width(str(i)) for i in items), default=0)
            w = max(12, widest + 8)
        if h is None:
            h = max(3, min(len(items) + 2, 10))
        super().__init__(x, y, w, h)
        self.items = items
        self.checked = set(checked) if checked else set()
        self.on_change = on_change
        self.sel = 0
        self.top = 0

    # -- spec ---------------------------------------------------------------
    # ``checked`` is a set, which JSON cannot carry: encode it as a sorted
    # list of indices (the constructor already accepts any iterable).
    def _spec_value(self, pname, ptype, value):
        if pname == "checked":
            return True, sorted(value or ())
        return super()._spec_value(pname, ptype, value)

    # -- model -------------------------------------------------------------
    def _vis(self):
        return max(1, self.h - 2)

    def _ensure(self):
        """Clamp ``sel``/``top`` to the model (it may have shrunk) and keep
        the cursor row visible."""
        n, v = len(self.items), self._vis()
        self.sel = max(0, min(self.sel, n - 1))
        self.top = max(0, min(self.top, n - v))
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + v:
            self.top = self.sel - v + 1

    def _fire(self, app):
        if self.on_change:
            self.on_change(self.checked, app)

    def toggle(self, idx, app=None):
        if not (0 <= idx < len(self.items)):
            return
        if idx in self.checked:
            self.checked.discard(idx)
        else:
            self.checked.add(idx)
        self.invalidate()               # ``checked`` changed in place
        self._fire(app)
        self.notify_changed("checked", app)

    def check_all(self, app=None):
        self.checked = set(range(len(self.items)))
        self._fire(app)

    def check_none(self, app=None):
        self.checked = set()
        self._fire(app)

    def values(self):
        """The checked items themselves, in list order."""
        return [it for i, it in enumerate(self.items) if i in self.checked]

    # -- draw --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        p = self._part
        list_bg, border = p(t, "bg"), p(t, "border")
        self._ensure()
        v, iw = self._vis(), max(1, self.w - 3)
        n = min(v, len(self.items) - self.top)
        self.draw_frame_around(scr, self.x + 1, self.y + 1, iw, n, None,
                               p(t, "borderFocus") if focused else border,
                               list_bg, "single", frame="box")
        for r in range(max(0, n)):
            idx = self.top + r
            if idx >= len(self.items):
                break
            on = idx == self.sel
            ck = idx in self.checked
            bg, fg = (p(t, "selBg"), p(t, "selFg")) if on else (list_bg, p(t, "fg"))
            yy = self.y + 1 + r
            scr.fill(self.x + 1, yy, iw, 1, " ", fg, bg)
            scr.put(self.x + 1, yy, "[", fg if on else border, bg)
            scr.put(self.x + 2, yy, "✗" if ck else " ",
                    fg if on else (p(t, "mark") if ck else "textDim"), bg,
                    BOLD if ck else 0)
            scr.put(self.x + 3, yy, "]", fg if on else border, bg)
            scr.text(self.x + 5, yy, str(self.items[idx]), fg, bg,
                     BOLD if on else 0, clip=max(1, iw - 4), ellipsis=True)
        draw_scrollbar(scr, self.x + self.w - 1, self.y, self.h,
                       len(self.items), v, self.top, focused, t=t)

    # -- keys --------------------------------------------------------------
    @widget_action("list.toggle", keys=(" ",), label="@act.list.toggle")
    def act_toggle(self, app):
        self.toggle(self.sel, app)

    @widget_action("list.check_all", keys=("a",), label="@act.list.check_all")
    def act_check_all(self, app):
        self.check_all(app)

    @widget_action("list.check_none", keys=("n",), label="@act.list.check_none")
    def act_check_none(self, app):
        self.check_none(app)

    def _go(self, key):
        """Move the cursor for the navigation ``key``; False on an empty list."""
        if not self.items:
            return False
        self.sel = _nav(key, self.sel, len(self.items), self._vis())

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
    def act_down(self, app):
        return self._go("DOWN")

    @widget_action("list.up", keys=("UP",), label="@act.list.up")
    def act_up(self, app):
        return self._go("UP")

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down")
    def act_page_down(self, app):
        return self._go("PGDN")

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up")
    def act_page_up(self, app):
        return self._go("PGUP")

    @widget_action("list.home", keys=("HOME",), label="@act.list.home")
    def act_home(self, app):
        return self._go("HOME")

    @widget_action("list.end", keys=("END",), label="@act.list.end")
    def act_end(self, app):
        return self._go("END")

    def on_key(self, key, app):
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        if self.scroll_click(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())
            return
        idx = self.top + (ly - 1)
        if not (0 <= idx < len(self.items)):
            return
        self.sel = idx
        if 1 <= lx <= 3:
            self.toggle(idx, app)

    def on_drag(self, app, lx, ly):
        """Drag moves the cursor but never toggles — otherwise sweeping the
        pointer across the marker column would flip every row it crosses."""
        if self.scroll_drag(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())
            return
        idx = self.top + (ly - 1)
        if 0 <= idx < len(self.items):
            self.sel = idx

    def on_wheel(self, d, app):
        if not self.items:
            return True
        self.sel = max(0, min(len(self.items) - 1, self.sel + d))
        return True


# ---------------------------------------------------------------------------
# TimePicker
# ---------------------------------------------------------------------------
@register
class TimePicker(Widget):
    """``hh:mm`` (or ``hh:mm:ss``) field edited one segment at a time.

    ``TimePicker(x, y, value=None, seconds=False)``

    ``value`` is a ``datetime.time``; ``None`` means **midnight** (00:00), so
    the widget is deterministic in tests and never depends on the clock —
    unlike ``DatePicker``, which shows a placeholder while empty, a time field
    always has a valid value to show.

    Interaction mirrors ``DatePicker``'s field style (``▏…▕`` edges, no box):
    ←/→ move between the hh / mm / ss segments, ↑/↓ and the wheel step the
    focused segment with wraparound (hours 0-23, minutes and seconds 0-59),
    Home/End jump to the first/last segment. Clicking a segment focuses it.
    The focused segment is drawn with the selection roles while the widget has
    focus.

    ``.text`` is the rendered string and ``.value`` the ``datetime.time``.
    """

    kind = "timepicker"
    hint = "hint.timepicker"

    PROPS = Widget.PROPS + (
        ("value", "str", None, "datetime.time, or None for midnight."),
        ("seconds", "bool", False, "Show and edit a seconds segment."),
    )

    def __init__(self, x, y, value=None, seconds=False):
        self.seconds = seconds
        n = 8 if seconds else 5
        super().__init__(x, y, n + 2, 1)
        self.value = value or datetime.time(0, 0, 0)
        self.seg = 0  # 0 = hours, 1 = minutes, 2 = seconds

    # -- spec ---------------------------------------------------------------
    # ``value`` is a datetime.time, which JSON cannot carry: encode it as an
    # ISO "HH:MM:SS" string.
    def _spec_value(self, pname, ptype, value):
        if pname == "value":
            return True, value.isoformat() if value is not None else None
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "value":
            if isinstance(value, str) and value:
                return datetime.time.fromisoformat(value)
            return value or None
        return super()._from_spec_value(pname, ptype, value, actions)

    # -- model -------------------------------------------------------------
    def _segs(self):
        return 3 if self.seconds else 2

    @property
    def text(self):
        return self.value.strftime("%H:%M:%S" if self.seconds else "%H:%M")

    def _span(self, seg):
        """(start, width) of a segment inside ``text``."""
        return (seg * 3, 2)

    def step(self, n):
        """Add ``n`` to the focused segment, wrapping inside its range."""
        h, m, s = self.value.hour, self.value.minute, self.value.second
        if self.seg == 0:
            h = (h + n) % 24
        elif self.seg == 1:
            m = (m + n) % 60
        else:
            s = (s + n) % 60
        self.value = datetime.time(h, m, s)

    # -- draw --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        draw_field(scr, self.x, self.y, self.w, focused)
        txt = self.text
        scr.text(self.x + 1, self.y, txt, "inputFg", "inputBg",
                 BOLD if focused else 0, clip=self.w - 2, ellipsis=False)
        if focused:
            st, n = self._span(self.seg)
            scr.text(self.x + 1 + st, self.y, txt[st:st + n], "selFg", "selBg",
                     BOLD, clip=n)
            if hasattr(scr, "cursor"):
                scr.cursor = (self.x + 1 + st, self.y)

    # -- keys --------------------------------------------------------------
    @widget_action("choice.prev", keys=("LEFT",), label="@act.choice.prev")
    def act_prev(self, app):
        self.seg = max(0, self.seg - 1)

    @widget_action("choice.next", keys=("RIGHT",), label="@act.choice.next")
    def act_next(self, app):
        self.seg = min(self._segs() - 1, self.seg + 1)

    @widget_action("choice.first", keys=("HOME",), label="@act.choice.first")
    def act_first(self, app):
        self.seg = 0

    @widget_action("choice.last", keys=("END",), label="@act.choice.last")
    def act_last(self, app):
        self.seg = self._segs() - 1

    @widget_action("choice.increase", keys=("UP",), label="@act.choice.increase")
    def act_increase(self, app):
        self.step(1)

    @widget_action("choice.decrease", keys=("DOWN",), label="@act.choice.decrease")
    def act_decrease(self, app):
        self.step(-1)

    def on_key(self, key, app):
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        seg = max(0, (lx - 1)) // 3
        self.seg = max(0, min(self._segs() - 1, seg))

    def on_wheel(self, d, app):
        self.step(-d)
        return True


# ---------------------------------------------------------------------------
# PasswordInput
# ---------------------------------------------------------------------------
@register
class PasswordInput(TextInput):
    """``TextInput(masked=True)`` plus a Ctrl+R reveal toggle.

    ``PasswordInput(x, y, w=22, value="", on_change=None)``

    Masking itself is not reimplemented: the parent already renders ``•`` per
    character when ``self.masked`` is true, so the toggle just flips that flag.
    ``CTRL_R`` (the key name both keyboard backends produce for Ctrl+R —
    ``"CTRL_" + chr(ord + 64)``) switches between hidden and revealed;
    ``.revealed`` reads the current state and ``reveal(bool)`` sets it.

    ``on_change(value, app)`` fires after any key that changes the value,
    matching ``SearchInput``.
    """

    kind = "passwordinput"
    hint = "hint.passwordinput"

    REVEAL_KEY = "CTRL_R"

    PROPS = Widget.PROPS + (
        ("value", "str", "", "Initial secret."),
        ("on_change", "callable", None, "on_change(value, app) after any edit."),
    )

    def __init__(self, x, y, w=22, value="", on_change=None):
        super().__init__(x, y, w=w, value=value, masked=True)
        self.on_change = on_change

    @property
    def revealed(self):
        return not self.masked

    def reveal(self, on=True):
        self.masked = not on

    def copy_text(self):
        """Nothing leaves a masked field; the revealed text copies normally."""
        return "" if self.masked else super().copy_text()

    @widget_action("text.reveal", keys=("CTRL_R",), label="@act.text.reveal")
    def act_reveal(self, app):
        self.masked = not self.masked

    def on_key(self, key, app):
        if key == self.REVEAL_KEY and key != "CTRL_R":
            self.masked = not self.masked       # a subclass moved the key
            return True
        before = self.value
        r = self.run_key_action(key, app) or super().on_key(key, app)
        if r and self.value != before and self.on_change:
            self.on_change(self.value, app)
        return r


# ---------------------------------------------------------------------------
# ComboBox
# ---------------------------------------------------------------------------
@register
class ComboBox(TextInput):
    """Editable field with an autocomplete dropdown.

    ``ComboBox(x, y, w=22, options=(), value="", on_change=None)``

    Typing edits the field like a ``TextInput`` and narrows ``matches()``:
    filtering is a **case-insensitive substring** test (an empty value matches
    every option), which finds "Splunk Heavy Forwarder" from "heavy" the way a
    prefix test would not.

    The dropdown is ``app.popup_list(x, y + 1, w, matches, 0)`` — the same
    modal ``Select`` uses; it returns the chosen index or ``None`` when
    cancelled. It opens on Enter, ↓ or a click on the field (typing does *not*
    open it, because ``popup_list`` is modal and blocks the whole loop, which
    would make per-keystroke opening unusable). Choosing an entry replaces the
    value; cancelling leaves it untouched.

    ``on_change(value, app)`` fires on both paths, whenever the value changes.
    """

    kind = "combobox"
    hint = "hint.combobox"

    PROPS = Widget.PROPS + (
        ("options", "list[str]", (), "Autocomplete candidates."),
        ("value", "str", "", "Initial text."),
        ("on_change", "callable", None, "on_change(value, app) when the text changes."),
    )

    def __init__(self, x, y, w=22, options=(), value="", on_change=None):
        super().__init__(x, y, w=w, value=value)
        self.options = list(options)
        self.on_change = on_change

    # -- model -------------------------------------------------------------
    def matches(self):
        """Options containing the current value, case-insensitively."""
        q = self.value.strip().lower()
        if not q:
            return list(self.options)
        return [o for o in self.options if q in str(o).lower()]

    def _fire(self, app):
        self._fired = self.value        # on_key: this change was announced
        if self.on_change:
            self.on_change(self.value, app)

    def open(self, app):
        """Show the filtered dropdown. No-op when nothing matches or when the
        app has no popup_list (headless FakeApp)."""
        items = self.matches()
        if not items or not hasattr(app, "popup_list"):
            return
        choice = app.popup_list(self.x, self.y + 1, self.w, items, 0)
        if choice is None or not (0 <= choice < len(items)):
            return
        before = self.value
        self.value = str(items[choice])
        self.caret = len(self.value)
        if self.value != before:
            self._fire(app)

    # -- draw --------------------------------------------------------------
    def _inner(self):
        return max(1, self.w - 3)       # the ▾ takes one column of the field

    def draw(self, scr, t, app, focused):
        draw_field(scr, self.x, self.y, self.w, focused)
        self._draw_body(scr, self.x + 1, self._inner(), focused,
                        BOLD if focused else 0, ellipsis=True)
        scr.put(self.x + self.w - 2, self.y, "▾",
                "accent" if focused else "textDim", "inputBg")

    # -- keys --------------------------------------------------------------
    @widget_action("choice.open", keys=("ENTER", "DOWN"), label="@act.choice.open")
    def act_open(self, app):
        self.open(app)

    def on_key(self, key, app):
        before = self.value
        self._fired = None
        r = self.run_key_action(key, app) or super().on_key(key, app)
        if r and self.value != before and self._fired != self.value:
            self._fire(app)
        return r

    def on_click(self, app, lx, ly, btn=0):
        self.open(app)
