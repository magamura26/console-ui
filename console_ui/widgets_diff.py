"""
widgets_diff.py — ``DiffView``: two texts compared, unified or side by side.

``DiffView(x, y, w, h, a_lines, b_lines, mode="unified", context=3,
a_title=None, b_title=None)`` compares the two line lists (:func:`line_opcodes`)
and shows the result:

* ``mode="unified"``: one column of rows; removed lines (``-``), added lines
  (``+``) and context, with a line number per side (``a`` then ``b``);
* ``mode="split"``: ``a`` on the left, ``b`` on the right, changed lines
  paired row by row, one line-number column per side.

Unchanged stretches longer than ``2 * context`` lines are folded into one
``⋯ N unchanged lines`` row; ``context`` lines stay visible next to every
change. Each run of visible rows between two folds starts with an ``@@ -a,n
+b,m @@`` hunk header. Inside a changed pair (the i-th removed line against the
i-th added line of the same block) the differing words are highlighted.

Keys (a compact ``key -> method`` table, ``DiffView.KEYS``; group M moves it
onto actions)::

    n  F7           next change          p  SHIFT_F7   previous change
    ENTER           expand the first fold in view (clicking a fold row too)
    e / c           expand all folds / fold everything again
    m               toggle unified <-> split
    UP DOWN PGUP PGDN HOME END   scroll        LEFT RIGHT   scroll sideways

Colours come only from existing theme roles, blended into the background at
draw time (no theme keys): ``success`` added lines, ``danger`` removed lines,
``warning`` changed words, ``info`` hunk headers, ``textDim`` / ``textMuted``
folds and line numbers.

Highlighter hook
------------------------------------------------------------
``highlighter`` (side ``a``) and ``highlighter_b`` (side ``b``; ``None`` means
side ``b`` uses ``highlighter`` too, which is right for a stateless one, a
stateful one wants a highlighter per side) default to ``None``: the widget then
paints plain text. For every visible line the widget calls
``highlighter.spans(index, text)``, ``index`` being the line's index in that
side's list and ``text`` the line with tabs expanded (4 columns), and paints
the returned ``(start, end, role)`` runs with the colours of
``highlighter.style(role)``: a colour string, a tuple ``(fg, attrs)`` (the
shape TextArea reads too) or ``(fg, bg, attrs)``, or a dict with ``fg`` / ``bg``
/ ``at``; ``None`` leaves the run as is. The
diff keeps the background (added / removed tint, changed words). Assigning a
highlighter that has ``attach`` calls ``attach(get_line, line_count)`` with a
callable ``get_line(i)`` and a callable ``line_count()`` for that side;
replacing ``a_lines`` / ``b_lines`` calls ``invalidate(0)`` (everything below
line 0 may change). The widget never imports a syntax module and never
resolves a ``syn.*`` role through the theme.
"""
import bisect
import difflib
import re

from . import _accel
from .screen import BOLD, display_width, resolve_color
from .actions import widget_action
from .widgets import (Widget, _nav, draw_scrollbar, register)

__all__ = ["DiffView", "diff_rows", "line_opcodes"]

#: The compiled accelerator or None (see _accel). Its kernel
#: ``line_opcodes`` diffs two lists of lines. It is found by name: with an
#: accelerator that lacks it (an older wheel of the same ``CORE_ABI``)
#: ``_line_opcodes_py`` does the work.
_core = _accel.core

_TOKEN = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
_WORD_CACHE_MAX = 512
_MIN_RATIO = 0.3          # below this a changed pair is too different for words
_MAX_TOKENS = 600         # longer lines skip the word diff

_BG = "winBg2"


_ANCHOR_MIN = 1500        # total lines from which unique-line anchors are used


def _blocks_to_opcodes(blocks, la, lb):
    """``(tag, i1, i2, j1, j2)`` opcodes from sorted matching ``(i, j, n)``
    blocks, merged where adjacent (the shape ``get_opcodes`` returns)."""
    ops = []
    i = j = 0
    for bi, bj, n in blocks:
        if n <= 0:
            continue
        if i < bi and j < bj:
            ops.append(("replace", i, bi, j, bj))
        elif i < bi:
            ops.append(("delete", i, bi, j, bj))
        elif j < bj:
            ops.append(("insert", i, bi, j, bj))
        if ops and ops[-1][0] == "equal" and ops[-1][2] == bi and ops[-1][4] == bj:
            last = ops[-1]
            ops[-1] = ("equal", last[1], bi + n, last[3], bj + n)
        else:
            ops.append(("equal", bi, bi + n, bj, bj + n))
        i, j = bi + n, bj + n
    if i < la and j < lb:
        ops.append(("replace", i, la, j, lb))
    elif i < la:
        ops.append(("delete", i, la, j, lb))
    elif j < lb:
        ops.append(("insert", i, la, j, lb))
    return ops


def line_opcodes(a, b):
    """Opcodes of ``a`` -> ``b`` like ``SequenceMatcher(...).get_opcodes()``.

    The accelerator does two lists of ``str`` when it is loaded. Its diff may
    match other lines than the Python one where both are right, and never
    changes more lines than that one, up to 2**30 pairs of lines that both
    sides have (beyond, it may). Anything else (tuples, a subclass of ``list``
    or ``str``, more than 2**26 lines) is diffed in Python also then, so the
    same text as lists and as tuples can give different opcodes, both valid.

    The call cannot be cancelled. The time of the accelerator grows about as
    the number of lines; its slow case is long texts with little in common and
    no unique line (400 000 lines a side of 20 distinct ones: about 5 s)."""
    fn = getattr(_core, "line_opcodes", None)
    ops = None
    if fn is not None:
        try:
            ops = fn(a, b)
        except Exception:  # noqa: BLE001 - no memory for the result, say
            ops = None
    return _line_opcodes_py(a, b) if ops is None else ops


def _line_opcodes_py(a, b):
    """:func:`line_opcodes` in Python, the reference.

    Small inputs go straight to ``SequenceMatcher``. A big one is first cut at
    its common prefix / suffix and at lines that occur exactly once on each
    side (kept in order by a longest-increasing-subsequence pass), so
    ``SequenceMatcher`` only sees the stretches between those anchors: a
    10 000-line file with a few hundred edits diffs in a few milliseconds."""
    la, lb = len(a), len(b)
    if la + lb < _ANCHOR_MIN:
        return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    pre = 0
    m = min(la, lb)
    while pre < m and a[pre] == b[pre]:
        pre += 1
    suf = 0
    while suf < m - pre and a[la - 1 - suf] == b[lb - 1 - suf]:
        suf += 1
    amid, bmid = a[pre:la - suf], b[pre:lb - suf]
    blocks = [(0, 0, pre)] if pre else []
    ca = {}
    for x in amid:
        ca[x] = ca.get(x, 0) + 1
    cb = {}
    for x in bmid:
        cb[x] = cb.get(x, 0) + 1
    bpos = {x: j for j, x in enumerate(bmid) if cb[x] == 1 and ca.get(x) == 1}
    pairs = [(i, bpos[x]) for i, x in enumerate(amid) if x in bpos]
    # longest increasing subsequence of the b positions
    tails, tail_idx, prev = [], [], [-1] * len(pairs)
    for k, (_i, j) in enumerate(pairs):
        lo = bisect.bisect_left(tails, j)
        if lo == len(tails):
            tails.append(j)
            tail_idx.append(k)
        else:
            tails[lo] = j
            tail_idx[lo] = k
        prev[k] = tail_idx[lo - 1] if lo else -1
    anchors = []
    k = tail_idx[-1] if tail_idx else -1
    while k >= 0:
        anchors.append(pairs[k])
        k = prev[k]
    anchors.reverse()
    anchors.append((len(amid), len(bmid)))       # sentinel closes the last gap
    pi = pj = 0
    for ai, aj in anchors:
        if ai > pi and aj > pj:
            sm = difflib.SequenceMatcher(None, amid[pi:ai], bmid[pj:aj],
                                         autojunk=False)
            for bi, bj, n in sm.get_matching_blocks():
                if n:
                    blocks.append((pre + pi + bi, pre + pj + bj, n))
        if ai < len(amid):
            blocks.append((pre + ai, pre + aj, 1))
        pi, pj = ai + 1, aj + 1
    if suf:
        blocks.append((la - suf, lb - suf, suf))
    return _blocks_to_opcodes(blocks, la, lb)


def _lines_of(value):
    if value is None:
        return []
    if isinstance(value, str):
        return value.splitlines()
    return list(value)


def _blend(c1, c2, t):
    """``#rrggbb`` that is ``t`` of ``c1`` over ``c2`` (both ``(r, g, b)``)."""
    return "#%02x%02x%02x" % tuple(int(round(a * t + b * (1.0 - t)))
                                   for a, b in zip(c1, c2))


def _word_ranges(a, b):
    """Character ranges where ``a`` and ``b`` differ, as ``(ranges_a,
    ranges_b)``, or ``(None, None)`` when the lines are too different (or too
    long) to make a word diff useful."""
    ta = _TOKEN.findall(a)
    tb = _TOKEN.findall(b)
    if len(ta) > _MAX_TOKENS or len(tb) > _MAX_TOKENS:
        return None, None
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    if sm.ratio() < _MIN_RATIO:
        return None, None
    pa = [0]
    for t in ta:
        pa.append(pa[-1] + len(t))
    pb = [0]
    for t in tb:
        pb.append(pb[-1] + len(t))
    ra, rb = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            ra.append((pa[i1], pa[i2]))
        if j2 > j1:
            rb.append((pb[j1], pb[j2]))
    return ra, rb


def diff_rows(a_lines, b_lines, mode="unified", context=3, expanded=(), ops=None):
    """The display model of a diff: ``(rows, changes, maxw)``.

    ``rows`` is a list of ``(kind, ai, bi, x)`` tuples; ``kind`` is ``"c"``
    (context, both indices), ``"d"`` (removed, ``ai``; ``x`` = paired added
    line index or -1), ``"a"`` (added, ``bi``; ``x`` = paired removed line
    index or -1), ``"x"`` (split mode only: a changed pair, both indices),
    ``"h"`` (hunk header, ``x`` = text) and ``"f"`` (fold of ``x[0]``
    unchanged lines starting at ``ai`` / ``bi``, ``x[1]`` its key). ``changes``
    lists the row index where each change starts."""
    if ops is None:
        ops = line_opcodes(a_lines, b_lines)
    split = mode == "split"
    rows = []
    changes = []
    n = len(ops)
    hunk = None       # [row index of header, ai0, bi0, na, nb]
    ap, bp = rows.append, changes.append

    def open_hunk(ai, bi):
        nonlocal hunk
        hunk = [len(rows), ai, bi, 0, 0]
        ap(("h", ai, bi, ""))

    def close_hunk():
        nonlocal hunk
        if hunk is not None:
            h, ai0, bi0, na, nb = hunk
            rows[h] = ("h", ai0, bi0, "@@ -%d,%d +%d,%d @@" % (
                ai0 + 1 if na else ai0, na, bi0 + 1 if nb else bi0, nb))
            hunk = None

    for k, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            cnt = i2 - i1
            lead = 0 if k == 0 else context
            trail = 0 if k == n - 1 else context
            shown_all = cnt <= lead + trail + 1 or i1 in expanded
            if shown_all:
                lead, trail = cnt, 0
            for q in range(lead):
                if hunk is None:
                    open_hunk(i1 + q, j1 + q)
                ap(("c", i1 + q, j1 + q, 0))
                hunk[3] += 1
                hunk[4] += 1
            if not shown_all:
                close_hunk()
                ap(("f", i1 + lead, j1 + lead, (cnt - lead - trail, i1)))
                for q in range(cnt - trail, cnt):
                    if hunk is None:
                        open_hunk(i1 + q, j1 + q)
                    ap(("c", i1 + q, j1 + q, 0))
                    hunk[3] += 1
                    hunk[4] += 1
            continue
        if hunk is None:
            open_hunk(i1, j1)
        bp(len(rows))
        na, nb = i2 - i1, j2 - j1
        hunk[3] += na
        hunk[4] += nb
        if split:
            for q in range(max(na, nb)):
                ai = i1 + q if q < na else -1
                bi = j1 + q if q < nb else -1
                if ai >= 0 and bi >= 0:
                    ap(("x", ai, bi, 0))
                elif ai >= 0:
                    ap(("d", ai, -1, -1))
                else:
                    ap(("a", -1, bi, -1))
        else:
            for q in range(na):
                ap(("d", i1 + q, -1, j1 + q if q < nb else -1))
            for q in range(nb):
                ap(("a", -1, j1 + q, i1 + q if q < na else -1))
    close_hunk()
    maxw = 0
    for ln in a_lines:
        if len(ln) > maxw:
            maxw = len(ln)
    for ln in b_lines:
        if len(ln) > maxw:
            maxw = len(ln)
    return rows, changes, maxw


@register
class DiffView(Widget):
    """Unified or side-by-side diff of two line lists (see the module doc).

    ``DiffView(x, y, w, h, a_lines, b_lines, mode="unified", context=3,
    a_title=None, b_title=None, frame="none")``

    ``a_lines`` / ``b_lines`` are lists of ``str`` (a single ``str`` is split
    into lines). Assigning either, ``mode`` or ``context`` recomputes the diff
    on the next draw; after an in-place change of a list call :meth:`refresh`.
    Public state: ``top`` (first row shown), ``left`` (sideways scroll),
    ``current`` (index of the change :meth:`next_change` / :meth:`prev_change`
    last went to, -1 before any), ``on_change`` (optional ``fn(index, app)``
    fired when ``current`` moves), ``highlighter`` / ``highlighter_b``.
    """

    kind = "diffview"
    stretch = "both"
    hint = "hint.diffview"

    PROPS = Widget.PROPS + (
        ("a_lines", "list[str]", (), "Lines of the old text."),
        ("b_lines", "list[str]", (), "Lines of the new text."),
        ("mode", "enum:unified|split", "unified", "One column or two side by side."),
        ("context", "int", 3, "Unchanged lines kept around each change."),
        ("a_title", "str", None, "Caption of the old text (header row)."),
        ("b_title", "str", None, "Caption of the new text (header row)."),
    )

    highlighter = None
    highlighter_b = None
    on_change = None
    _rows_c = None            # (key, rows, changes, maxw)
    _ops_c = None             # (a, b, len a, len b, ops)
    _words = None
    _style_pal = None

    def __init__(self, x, y, w=80, h=20, a_lines=(), b_lines=(), mode="unified",
                 context=3, a_title=None, b_title=None, frame="none"):
        super().__init__(x, y, w, h, frame=frame)
        self.a_lines = _lines_of(a_lines)
        self.b_lines = _lines_of(b_lines)
        self.mode = mode if mode in ("unified", "split") else "unified"
        self.context = max(0, int(context))
        self.a_title = a_title
        self.b_title = b_title
        self.top = 0
        self.left = 0
        self.current = -1
        self._expanded = frozenset()

    # -- cache / hook plumbing ------------------------------------------------
    @property
    def cache_draw(self):
        """The draw cache is sound only without a highlighter (its spans may
        change under the widget)."""
        return self.highlighter is None and self.highlighter_b is None

    def __setattr__(self, name, value):
        if name == "a_lines" or name == "b_lines":
            value = _lines_of(value)
            object.__setattr__(self, "_rows_c", None)
            object.__setattr__(self, "_ops_c", None)
            object.__setattr__(self, "_words", None)
            object.__setattr__(self, "_expanded", frozenset())
            if "top" in self.__dict__:
                self.current = -1
            Widget.__setattr__(self, name, value)
            hl = self._hl(name == "b_lines")
            if hl is not None:
                self._tell(hl, "invalidate", 0)
            return
        Widget.__setattr__(self, name, value)
        if name == "highlighter" or name == "highlighter_b":
            if value is not None:
                self._attach(value, name == "highlighter_b")
        elif name == "mode" or name == "context" or name == "_expanded":
            object.__setattr__(self, "_rows_c", None)

    def _hl(self, side_b):
        if side_b:
            return self.highlighter_b if self.highlighter_b is not None else self.highlighter
        return self.highlighter

    @staticmethod
    def _tell(hl, name, *args):
        fn = getattr(hl, name, None)
        if fn is not None:
            fn(*args)

    def _attach(self, hl, side_b):
        attach = getattr(hl, "attach", None)
        if attach is None:
            return
        name = "b_lines" if side_b else "a_lines"
        attach(lambda i: getattr(self, name)[i], lambda: len(getattr(self, name)))

    def refresh(self):
        """Recompute the diff after an in-place change of a list."""
        object.__setattr__(self, "_rows_c", None)
        object.__setattr__(self, "_ops_c", None)
        object.__setattr__(self, "_words", None)
        for side_b in (False, True):
            hl = self._hl(side_b)
            if hl is not None:
                self._tell(hl, "invalidate", 0)
        self.invalidate()

    def set_lines(self, a_lines, b_lines):
        self.a_lines = a_lines
        self.b_lines = b_lines
        self.top = 0

    # -- model ----------------------------------------------------------------
    def _model(self):
        a, b = self.a_lines, self.b_lines
        key = (self.mode, self.context, self._expanded, len(a), len(b))
        c = self._rows_c
        if c is not None and c[0] == key:
            return c[1], c[2], c[3]
        oc = self._ops_c
        if oc is None or oc[0] != (len(a), len(b)):
            ops = line_opcodes(a, b)
            oc = ((len(a), len(b)), ops)
            object.__setattr__(self, "_ops_c", oc)
        rows, changes, maxw = diff_rows(a, b, self.mode, self.context,
                                        self._expanded, oc[1])
        object.__setattr__(self, "_rows_c", (key, rows, changes, maxw))
        return rows, changes, maxw

    def rows(self):
        """The display rows (see :func:`diff_rows`)."""
        return self._model()[0]

    def changes(self):
        """Row index of the start of each change."""
        return self._model()[1]

    def change_count(self):
        return len(self._model()[1])

    def hunks(self):
        """The hunk header texts, in order."""
        return [r[3] for r in self._model()[0] if r[0] == "h"]

    # -- geometry -------------------------------------------------------------
    def _titled(self):
        return 1 if (self.a_title or self.b_title) else 0

    def _vis(self):
        return max(1, self.frame_inset()[3] - self._titled())

    def _max_top(self):
        return max(0, len(self._model()[0]) - self._vis())

    def _nw(self):
        return max(3, len(str(max(len(self.a_lines), len(self.b_lines), 1))))

    def _ensure(self):
        self.top = max(0, min(self.top, self._max_top()))
        self.left = max(0, min(self.left, self._model()[2]))

    # -- navigation -----------------------------------------------------------
    def goto_change(self, index, app=None):
        """Scroll so change ``index`` (0-based) is on screen near the top and
        make it the current one. Returns True when it exists."""
        ch = self._model()[1]
        if not ch or not 0 <= index < len(ch):
            return False
        row = ch[index]
        vis = self._vis()
        if not (self.top + 1 < row < self.top + vis - 2):
            self.top = max(0, min(row - 2, self._max_top()))
        if index != self.current:
            self.current = index
            cb = self.on_change
            if cb is not None:
                cb(index, app)
        return True

    @widget_action("diff.next_change", keys=("n", "F7"), label="@act.diff.next_change")
    def next_change(self, app=None):
        ch = self._model()[1]
        if not ch:
            return False
        if self.current < 0:
            # the first change at or below the top of the view
            idx = 0
            for i, r in enumerate(ch):
                if r >= self.top:
                    idx = i
                    break
            else:
                idx = len(ch) - 1
        else:
            idx = min(len(ch) - 1, self.current + 1)
        self.goto_change(idx, app)
        return True

    @widget_action("diff.prev_change", keys=("p", "SHIFT_F7"), label="@act.diff.prev_change")
    def prev_change(self, app=None):
        ch = self._model()[1]
        if not ch:
            return False
        if self.current < 0:
            idx = 0
            for i, r in enumerate(ch):
                if r < self.top:
                    idx = i
        else:
            idx = max(0, self.current - 1)
        self.goto_change(idx, app)
        return True

    @widget_action("diff.toggle_mode", keys=("m",), label="@act.diff.toggle_mode")
    def toggle_mode(self, app=None):
        self.mode = "split" if self.mode == "unified" else "unified"
        self.current = -1
        self.top = 0
        return True

    @widget_action("diff.expand_fold", keys=("ENTER",), label="@act.diff.expand_fold")
    def expand_fold(self, app=None, row=None):
        """Expand the fold at display row ``row`` (default: the first fold in
        view). Returns True when there was one."""
        rows = self._model()[0]
        if row is None:
            for r in range(self.top, min(len(rows), self.top + self._vis())):
                if rows[r][0] == "f":
                    row = r
                    break
        if row is None or not 0 <= row < len(rows) or rows[row][0] != "f":
            return False
        self._expanded = self._expanded | frozenset([rows[row][3][1]])
        return True

    @widget_action("diff.expand_all", keys=("e",), label="@act.diff.expand_all")
    def expand_all(self, app=None):
        keys = [r[3][1] for r in self._model()[0] if r[0] == "f"]
        if not keys:
            return False
        self._expanded = self._expanded | frozenset(keys)
        return True

    @widget_action("diff.collapse_all", keys=("c",), label="@act.diff.collapse_all")
    def collapse_all(self, app=None):
        if not self._expanded:
            return False
        self._expanded = frozenset()
        self.top = min(self.top, self._max_top())
        return True

    @widget_action("diff.scroll_left", keys=("LEFT",), label="@act.diff.scroll_left")
    def _scroll_left(self, app=None):
        self.left = max(0, self.left - 8)
        return True

    @widget_action("diff.scroll_right", keys=("RIGHT",), label="@act.diff.scroll_right")
    def _scroll_right(self, app=None):
        self.left = min(self._model()[2], self.left + 8)
        return True

    def _scroll_to(self, key):
        new = _nav(key, self.top, self._max_top() + 1, self._vis())
        self.top = new
        return True

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
    def act_down(self, app=None):
        return self._scroll_to("DOWN")

    @widget_action("list.up", keys=("UP",), label="@act.list.up")
    def act_up(self, app=None):
        return self._scroll_to("UP")

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down")
    def act_page_down(self, app=None):
        return self._scroll_to("PGDN")

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up")
    def act_page_up(self, app=None):
        return self._scroll_to("PGUP")

    @widget_action("list.home", keys=("HOME",), label="@act.list.home")
    def act_home(self, app=None):
        return self._scroll_to("HOME")

    @widget_action("list.end", keys=("END",), label="@act.list.end")
    def act_end(self, app=None):
        return self._scroll_to("END")

    def on_key(self, key, app):
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        total = len(self._model()[0])
        if self.scroll_click(lx, ly, total, self._vis()):
            return
        dy = self.frame_inset()[1] + self._titled()
        r = self.top + ly - dy
        self.expand_fold(app, row=r)

    def on_drag(self, app, lx, ly):
        self.scroll_drag(lx, ly, len(self._model()[0]), self._vis())

    def on_wheel(self, d, app):
        self.top = max(0, min(self.top + d * 3, self._max_top()))
        return True

    # -- colours --------------------------------------------------------------
    def _colors(self, pal):
        """Role blends for this palette, cached until the palette changes."""
        c = self._style_pal
        if c is not None and c[0] is pal:
            return c[1]
        base = resolve_color(pal, _BG)

        def tint(role, t, over=None):
            return _blend(resolve_color(pal, role), over or base, t)
        add_bg = tint("success", 0.20)
        del_bg = tint("danger", 0.20)
        cols = {
            "c_bg": _BG,
            "a_bg": add_bg, "d_bg": del_bg,
            "a_word": tint("warning", 0.55, resolve_color(pal, add_bg)),
            "d_word": tint("warning", 0.55, resolve_color(pal, del_bg)),
            "h_bg": tint("info", 0.16), "h_fg": "info",
            "f_bg": tint("textDim", 0.10), "f_fg": "textDim",
            "n_fg": "textMuted",
            "a_fg": "success", "d_fg": "danger",
            "x_bg": tint("warning", 0.12),
        }
        object.__setattr__(self, "_style_pal", (pal, cols))
        return cols

    @staticmethod
    def _hl_style(hl, role, memo):
        got = memo.get(role, 0)
        if got != 0:
            return got
        try:
            s = hl.style(role)
        except Exception:  # noqa: BLE001 - a broken highlighter must not break the frame
            s = None
        if s is None:
            out = None
        elif isinstance(s, str):
            out = (s, None, 0)
        elif isinstance(s, dict):
            out = (s.get("fg"), s.get("bg"), s.get("at", 0) or 0)
        else:
            t = tuple(s)
            if len(t) == 2:                     # (fg, attrs), as TextArea reads it
                out = (t[0], None, t[1] or 0)
            else:                               # (fg,) or (fg, bg, attrs)
                t = t + (None, None, 0)
                out = (t[0], t[1], t[2] or 0)
        memo[role] = out
        return out

    def _word_pair(self, ai, bi):
        cache = self._words
        if cache is None or len(cache) > _WORD_CACHE_MAX:
            cache = {}
            object.__setattr__(self, "_words", cache)
        key = (ai, bi)
        got = cache.get(key)
        if got is None:
            got = cache[key] = _word_ranges(self.a_lines[ai].expandtabs(4),
                                            self.b_lines[bi].expandtabs(4))
        return got

    # -- drawing --------------------------------------------------------------
    def _line(self, scr, x, y, width, side_b, index, bg, word_bg, ranges, memo):
        """One line of text at column ``x`` of row ``y`` over ``width`` columns."""
        if width <= 0:
            return
        lines = self.b_lines if side_b else self.a_lines
        text = lines[index]
        if "\t" in text:
            text = text.expandtabs(4)
        left = self.left
        hl = self._hl(side_b)
        spans = None
        if hl is not None:
            try:
                spans = hl.spans(index, text)
            except Exception:  # noqa: BLE001
                spans = None
        end = left + width
        seg = text[left:end]
        if not seg:
            return
        if not ranges and not spans:
            scr.text(x, y, seg, "text", bg, 0, clip=width)
            return
        # boundaries inside the visible slice
        cuts = {left, left + len(seg)}
        for s, e in ranges or ():
            cuts.add(max(left, min(left + len(seg), s)))
            cuts.add(max(left, min(left + len(seg), e)))
        for s, e, _role in spans or ():
            cuts.add(max(left, min(left + len(seg), s)))
            cuts.add(max(left, min(left + len(seg), e)))
        pts = sorted(cuts)
        col = x
        for k in range(len(pts) - 1):
            s, e = pts[k], pts[k + 1]
            if e <= s:
                continue
            piece = text[s:e]
            fg, b, at = "text", bg, 0
            if ranges:
                for rs, re_ in ranges:
                    if rs <= s and e <= re_:
                        b = word_bg
                        break
            if spans:
                for ss, se, role in spans:
                    if ss <= s and e <= se:
                        st = self._hl_style(hl, role, memo)
                        if st is not None:
                            if st[0]:
                                fg = st[0]
                            if st[1]:
                                b = st[1]
                            at = st[2]
            if col >= x + width:
                break
            scr.text(col, y, piece, fg, b, at, clip=x + width - col)
            col += display_width(piece)

    def draw(self, scr, t, app, focused):
        self._ensure()
        dx, dy, cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        iw = max(1, cw - 1)
        pal = app.palette if app is not None else {}
        co = self._colors(pal)
        if self.frame != "none":
            self.draw_frame(scr, None, "accent" if focused else "border", _BG)
        scr.fill(cx, cy, iw, ch, " ", "text", _BG)
        rows = self._model()[0]
        nw = self._nw()
        split = self.mode == "split"
        titled = self._titled()
        if titled:
            self._draw_titles(scr, cx, cy, iw, nw, split)
        v = max(1, ch - titled)
        y0 = cy + titled
        memo_a, memo_b = {}, {}
        hw = (iw - 1) // 2 if split else 0
        for r in range(v):
            idx = self.top + r
            if idx >= len(rows):
                break
            kind, ai, bi, xv = rows[idx]
            yy = y0 + r
            if kind == "h":
                scr.fill(cx, yy, iw, 1, " ", co["h_fg"], co["h_bg"])
                scr.text(cx, yy, xv, co["h_fg"], co["h_bg"], BOLD, clip=iw)
            elif kind == "f":
                scr.fill(cx, yy, iw, 1, " ", co["f_fg"], co["f_bg"])
                n = xv[0]
                scr.text(cx, yy, "  ⋯ %d unchanged line%s" % (n, "" if n == 1 else "s"),
                         co["f_fg"], co["f_bg"], 0, clip=iw)
            elif split:
                self._draw_split_row(scr, cx, yy, iw, hw, nw, kind, ai, bi, co,
                                     memo_a, memo_b)
            else:
                self._draw_unified_row(scr, cx, yy, iw, nw, kind, ai, bi, xv, co,
                                       memo_a, memo_b)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(rows), v, self.top, focused)

    def _draw_titles(self, scr, cx, cy, iw, nw, split):
        a = self.a_title or ""
        b = self.b_title or ""
        scr.fill(cx, cy, iw, 1, " ", "textDim", _BG)
        if split:
            hw = (iw - 1) // 2
            scr.text(cx, cy, "- " + a, "danger", _BG, BOLD, clip=hw, ellipsis=True)
            scr.text(cx + hw, cy, "│", "border", _BG)
            scr.text(cx + hw + 1, cy, "+ " + b, "success", _BG, BOLD,
                     clip=iw - hw - 1, ellipsis=True)
        else:
            s = "--- %s   +++ %s" % (a, b)
            scr.text(cx, cy, s, "textDim", _BG, BOLD, clip=iw, ellipsis=True)

    def _draw_unified_row(self, scr, cx, yy, iw, nw, kind, ai, bi, xv, co, ma, mb):
        gut = 2 * nw + 3
        if kind == "c":
            bg, fg, mark, numfg = _BG, "n_fg", " ", co["n_fg"]
        elif kind == "d":
            bg, fg, mark, numfg = co["d_bg"], "d_fg", "-", co["d_fg"]
        else:
            bg, fg, mark, numfg = co["a_bg"], "a_fg", "+", co["a_fg"]
        if bg != _BG:
            scr.fill(cx, yy, iw, 1, " ", "text", bg)
        an = str(ai + 1).rjust(nw) if ai >= 0 else " " * nw
        bn = str(bi + 1).rjust(nw) if bi >= 0 else " " * nw
        scr.text(cx, yy, an + " " + bn + " ", numfg, bg, 0, clip=iw)
        scr.text(cx + 2 * nw + 2, yy, mark, numfg, bg, BOLD, clip=max(0, iw - 2 * nw - 2))
        ranges = None
        if kind == "d":
            if xv >= 0:
                ranges = self._word_pair(ai, xv)[0]
            self._line(scr, cx + gut, yy, iw - gut, False, ai, bg, co["d_word"], ranges, ma)
        elif kind == "a":
            if xv >= 0:
                ranges = self._word_pair(xv, bi)[1]
            self._line(scr, cx + gut, yy, iw - gut, True, bi, bg, co["a_word"], ranges, mb)
        else:
            self._line(scr, cx + gut, yy, iw - gut, True, bi, bg, co["a_word"], None, mb)

    def _draw_split_row(self, scr, cx, yy, iw, hw, nw, kind, ai, bi, co, ma, mb):
        rw = iw - hw - 1
        scr.text(cx + hw, yy, "│", "border", _BG)
        gut = nw + 2
        for side_b in (False, True):
            idx = bi if side_b else ai
            x0 = cx + hw + 1 if side_b else cx
            width = rw if side_b else hw
            if idx < 0:
                # no line on this side: a hatched gap against the other side's change
                scr.fill(x0, yy, width, 1, " ", "textMuted", co["f_bg"])
                continue
            if kind == "c":
                bg, numfg, mark = _BG, co["n_fg"], " "
            elif side_b:
                bg, numfg, mark = co["a_bg"], co["a_fg"], "+"
            else:
                bg, numfg, mark = co["d_bg"], co["d_fg"], "-"
            if bg != _BG:
                scr.fill(x0, yy, width, 1, " ", "text", bg)
            scr.text(x0, yy, str(idx + 1).rjust(nw) + " ", numfg, bg, 0, clip=width)
            scr.text(x0 + nw + 1, yy, mark, numfg, bg, BOLD, clip=max(0, width - nw - 1))
            ranges = None
            if kind == "x":
                pair = self._word_pair(ai, bi)
                ranges = pair[1] if side_b else pair[0]
            self._line(scr, x0 + gut, yy, width - gut, side_b, idx, bg,
                       co["a_word"] if side_b else co["d_word"], ranges,
                       mb if side_b else ma)
