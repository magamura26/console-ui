"""
widgets_tree.py — ``TreeTable``.

A ``Tree`` with ``DataTable``-style columns: the expand / collapse model of
``widgets_data.Tree`` (opaque nodes, a ``children`` provider, lazy loading,
``▸`` / ``▾`` expanders) and the column dicts of ``widgets.Table``
(``{"title", "w", "align", "fmt"}``). Column 0 holds the indent and the
expander; the other columns are plain cells.

Like the other data views it is frameless: row 0 is the title row, the rest
are data rows, and the last column is the scrollbar. It is virtual: the
visible rows are flattened once per expand / collapse / sort (a list of
``(node, depth, marker)``), and ``draw`` formats the cells of the rows on
screen only, so a hundred thousand rows cost the same per frame as fifty.
"""
from .screen import BOLD, Screen, display_width
from .themes import part as _theme_part
import time

from .actions import widget_action
from .widgets import (Widget, _default_cell_text, _nav, _natural_keys,
                      draw_scrollbar, is_typeahead_key, register, typeahead)

__all__ = ["TreeTable"]


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _default_cells(node):
    """A tuple / list node is its own row of cells; anything else is one
    cell, ``str(node)``."""
    if isinstance(node, (tuple, list)):
        return node
    return (str(node),)


def _cell_str(s, width, right):
    """``s`` fitted to exactly ``width`` display columns (``…`` on a cut)."""
    if s.isascii():
        n = len(s)
        if n == width:
            return s
        if n < width:
            return s.rjust(width) if right else s.ljust(width)
        if width <= 0:
            return ""
        return s[:width - 1] + "…" if width > 1 else "…"
    dw = display_width(s)
    if dw > width:
        s = _fit(s, width)
        dw = display_width(s)
    pad = " " * max(0, width - dw)
    return pad + s if right else s + pad


def _fit(s, width):
    """Cut ``s`` to ``width`` display columns, marking the cut with ``…``."""
    return Screen.fit(s, width, ellipsis=True)


@register
class TreeTable(Widget):
    """Hierarchical table: ``Tree`` rows with ``Table`` columns.

    ``TreeTable(x, y, w, h, cols, roots, children=None, cells=None,
    on_select=None, on_activate=None, lazy=True, separators=True, header=True)``

    * ``cols`` — column dicts ``{"title": str, "w": int, ["align": "right"],
      ["fmt": callable(value) -> str]}``. A column without ``"w"`` takes the
      width left over (at least 4); the last column is always stretched to
      the right edge when the declared widths fall short.
    * ``roots`` / ``children`` / ``lazy`` — as for ``Tree``: nodes are opaque
      and never written to; ``children(node)`` (or ``node.children``) gives
      the child nodes; with ``lazy`` they are fetched on first expand.
    * ``cells`` — ``callable(node) -> sequence`` of the raw cell values, one
      per column (column 0 first). Default: a tuple / list node is its own
      row of cells, anything else is the single cell ``str(node)``.
    * ``on_select(node, app)`` when the selection moves; ``on_activate(node,
      app)`` on Enter or a double click.

    Sorting orders the nodes *inside each level* (children stay under their
    parent): ``sort_by(col)`` sorts, the same column again reverses it, a
    click on a title does the same. Text sorts naturally (``"2"`` before
    ``"10"``, as ``Table``), ``None`` sorts last. The selection follows its
    node.

    Keys: ``↑ ↓ PgUp PgDn Home End`` move; ``→`` expands (or steps to the
    first child), ``←`` collapses (or steps to the parent), ``Space`` toggles,
    ``*`` expands the subtree, ``Enter`` activates, ``s`` sorts by column 0
    (again: reverses), ``S`` moves the sort to the next column. A click on a
    row selects it, a click on the glyph toggles it; the wheel moves.

    Draw cache: the widget redraws when an attribute changes or after an
    expand / collapse / sort. After mutating the node data in place (a cell
    value, a children list) call ``invalidate()``.
    """

    kind = "treetable"
    PART = "table"
    stretch = "both"
    hint = "hint.tree"
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("cols", "list[str]", (), "Column dicts: title/w/align/fmt."),
        ("roots", "list[str]", (), "Top-level nodes."),
        ("children", "callable", None, "callable(node) -> child nodes; None = node.children."),
        ("cells", "callable", None, "callable(node) -> cell values; None = the node itself / str(node)."),
        ("on_select", "callable", None, "Fired with (node, app) when the selection moves."),
        ("on_activate", "callable", None, "Fired with (node, app) on Enter."),
        ("lazy", "bool", True, "Load a node's children only on first expand."),
        ("separators", "bool", True, "Draw │ between the columns."),
        ("header", "bool", True, "Show the title row."),
    )

    _MAX_DEPTH = 64  # guard against cyclic child providers

    def __init__(self, x, y, w=60, h=12, cols=None, roots=None, children=None,
                 cells=None, on_select=None, on_activate=None, lazy=True,
                 separators=True, header=True):
        super().__init__(x, y, w, h, frame="none")
        self.cols = list(cols) if cols else [{"title": "", "w": 0}]
        self.roots = list(roots) if roots else []
        self.children = children
        self.cells = cells
        self.on_select = on_select
        self.on_activate = on_activate
        self.lazy = lazy
        self.separators = separators
        self.header = header
        self.sel = 0
        self.top = 0
        self.sort_col = -1
        self.sort_dir = 1
        self._kids = {}      # id(node) -> list[node]   (loaded children)
        self._ref = {}       # id(node) -> node         (keeps ids unique)
        self._expanded = {}  # id(node) -> bool
        self._sorted = {}    # id(parent) | "roots" -> (raw list, sorted list)
        self._rows_ver = 0   # bumped by expand / collapse / sort / invalidate
        self._ta = ("", 0.0)
        # caches, written with object.__setattr__ so that refreshing them
        # inside draw never marks the widget dirty
        object.__setattr__(self, "_rows_cache", (None, None))
        object.__setattr__(self, "_lay_cache", (None, None))

    # -- node bookkeeping --------------------------------------------------
    def _key(self, node):
        k = id(node)
        self._ref[k] = node
        return k

    def _raw_children(self, node):
        if self.children is not None:
            return list(self.children(node) or ())
        return list(getattr(node, "children", None) or ())

    def _children_of(self, node):
        """Children of ``node`` in the current sort order (lazy-cached)."""
        k = self._key(node)
        if not self.lazy:
            raw = self._raw_children(node)
            self._kids[k] = raw
        else:
            raw = self._kids.get(k)
            if raw is None:
                raw = self._kids[k] = self._raw_children(node)
        if self.sort_col < 0 or len(raw) < 2:
            return raw
        hit = self._sorted.get(k)
        if hit is None or hit[0] is not raw:
            hit = self._sorted[k] = (raw, self._sort_nodes(raw))
        return hit[1]

    def _roots(self):
        raw = self.roots
        if self.sort_col < 0 or len(raw) < 2:
            return raw
        hit = self._sorted.get("roots")
        if hit is None or hit[0] is not raw or len(hit[1]) != len(raw):
            hit = self._sorted["roots"] = (raw, self._sort_nodes(raw))
        return hit[1]

    def loaded(self, node):
        """True when this node's children have already been fetched."""
        return id(node) in self._kids

    def is_expanded(self, node):
        return bool(self._expanded.get(id(node)))

    def _cells_of(self, node):
        return (self.cells or _default_cells)(node)

    def _value(self, node, c):
        try:
            return self._cells_of(node)[c]
        except (IndexError, KeyError, TypeError):
            return None

    def _fmt(self, c):
        return self.cols[c].get("fmt") or _default_cell_text

    # -- sorting -----------------------------------------------------------
    def _sort_nodes(self, nodes):
        c, rev = self.sort_col, self.sort_dir < 0
        values = [self._value(n, c) for n in nodes]
        present = [v for v in values if v is not None]
        natural = self.cols[c].get("natural", True) if c < len(self.cols) else True
        keys = None
        if not any(isinstance(v, str) for v in present):
            try:
                sorted(present)
                keys = present
            except TypeError:
                pass
        if keys is None:
            keys = _natural_keys(present) if natural else [str(v) for v in present]
        it = iter(keys)
        deco = [((True, None) if v is None else (False, next(it)), i)
                for i, v in enumerate(values)]
        deco.sort(key=lambda p: p[0], reverse=rev)
        return [nodes[i] for _k, i in deco]

    def sort_by(self, c, app=None):
        """Sort every level by column ``c``; the same column again reverses.
        The selected node stays selected."""
        if not 0 <= c < len(self.cols):
            return
        node = self.selected()
        if self.sort_col == c:
            self.sort_dir = -self.sort_dir
        else:
            self.sort_col, self.sort_dir = c, 1
        self._sorted = {}
        self._rows_ver += 1
        self._reselect(node)

    def _reselect(self, node):
        if node is None:
            return
        rows = self.rows()
        for i, r in enumerate(rows):
            if r[0] is node:
                self.sel = i
                break
        self._ensure(len(rows))

    # -- layout ------------------------------------------------------------
    def invalidate(self, app=None):
        """Drop the flattened rows, the sort caches and the draw cache (after
        mutating ``roots``, a children list or cell data in place)."""
        self._rows_ver += 1
        self._sorted = {}
        super().invalidate(app)

    def rows(self):
        """Flattened visible rows: list of ``(node, depth, marker)``."""
        roots = self.roots
        if self.lazy:
            key = (self._rows_ver, id(roots), len(roots), self.sort_col, self.sort_dir)
            ckey, cached = self._rows_cache
            if ckey == key:
                return cached
        out = []
        append = out.append
        expanded, kids, lazy = self._expanded, self._kids, self.lazy
        maxd = self._MAX_DEPTH
        ref = self._ref

        def walk(nodes, depth):
            if depth >= maxd:
                return
            for n in nodes:
                k = id(n)
                ref[k] = n
                if expanded.get(k):
                    ch = self._children_of(n)
                    append((n, depth, "▾" if ch else " "))
                    if ch:
                        walk(ch, depth + 1)
                elif lazy and k not in kids:
                    append((n, depth, "▸"))      # unvisited: assume expandable
                else:
                    append((n, depth, "▸" if self._children_of(n) else " "))

        walk(self._roots(), 0)
        if self.lazy:
            object.__setattr__(self, "_rows_cache", (key, out))
        return out

    def _hdr(self):
        return 1 if (self.header and self.h >= 2) else 0

    def _vis(self):
        return max(1, self.h - self._hdr())

    def _ensure(self, n):
        v = self._vis()
        self.sel = _clamp(self.sel, 0, max(0, n - 1))
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + v:
            self.top = self.sel - v + 1
        self.top = _clamp(self.top, 0, max(0, n - v))

    def selected(self):
        rows = self.rows()
        if not rows:
            return None
        return rows[_clamp(self.sel, 0, len(rows) - 1)][0]

    def _layout(self):
        """``[(index, col, x offset, width)]`` clipped to the content width."""
        inner = max(1, self.w - 1)
        key = (inner, self.separators, len(self.cols),
               tuple(c.get("w") for c in self.cols))
        ckey, lay = self._lay_cache
        if ckey == key:
            return lay
        sep = 1 if self.separators else 0
        used = sum((c.get("w") or 0) + sep for c in self.cols)
        free = inner - used
        n = len(self.cols)
        lay, off = [], 0
        for i, col in enumerate(self.cols):
            cw = col.get("w") or 0
            if not cw:
                cw = max(4, free + sep) if free + sep > 4 else 4
                free = 0
            if i == n - 1 and off + cw < inner:
                cw = inner - off
            cw = min(cw, inner - off)
            if cw <= 0:
                break
            lay.append((i, col, off, cw))
            off += cw + sep
        object.__setattr__(self, "_lay_cache", (key, lay))
        return lay

    # -- expand / collapse -------------------------------------------------
    def expand(self, node):
        self._expanded[self._key(node)] = True
        self._children_of(node)
        self._rows_ver += 1

    def collapse(self, node):
        self._expanded[self._key(node)] = False
        self._rows_ver += 1

    def toggle(self, node):
        if self.is_expanded(node):
            self.collapse(node)
        else:
            self.expand(node)

    def expand_all(self, node, _seen=None):
        """Expand ``node`` and everything under it (loads children as needed)."""
        seen = set() if _seen is None else _seen
        k = self._key(node)
        if k in seen:
            return
        seen.add(k)
        self._expanded[k] = True
        self._rows_ver += 1
        for c in self._children_of(node):
            self.expand_all(c, seen)

    # -- draw --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        rows = self.rows()
        self._ensure(len(rows))
        iw = max(1, self.w - 1)
        lay = self._layout()
        sep = "│" if self.separators else " "
        x, y = self.x, self.y
        hdr = self._hdr()
        v = self._vis()
        n = max(0, min(v, len(rows) - self.top))
        # Every colour of this draw, looked up once (not per row).
        p = self._part
        tbg, tfg, sbg, sfg = p(t, "bg"), p(t, "fg"), p(t, "selBg"), p(t, "selFg")
        if hdr:
            hbg, hfg = _theme_part(t, "tableHead", "bg"), _theme_part(t, "tableHead", "fg")
            hsort, hsep = _theme_part(t, "tableHead", "sort"), _theme_part(t, "tableHead", "sep")
            scr.fill(x, y, iw, 1, " ", hfg, hbg, BOLD)
            for c, col, off, cw in lay:
                title = col.get("title", "")
                if c == self.sort_col:
                    title += " ▲" if self.sort_dir > 0 else " ▼"
                    scr.text(x + off, y, title, hsort, hbg, BOLD, clip=cw)
                else:
                    scr.text(x + off, y, title, hfg, hbg, BOLD, clip=cw)
                if self.separators and c < len(self.cols) - 1:
                    scr.put(x + off + cw, y, sep, hsep, hbg)
        by = y + hdr
        scr.fill(x, by + n, iw, v - n, " ", tfg, tbg)
        spec = [(cw, col.get("fmt") or _default_cell_text, col.get("align") == "right")
                for _c, col, _o, cw in lay]
        first = spec[0]
        rest = spec[1:]
        cells_of = self.cells or _default_cells
        sel, top = self.sel, self.top
        join = sep.join
        fill, text = scr.fill, scr.text
        for r in range(n):
            idx = top + r
            node, depth, mark = rows[idx]
            try:
                vals = cells_of(node)
                nv = len(vals)
            except Exception:  # noqa: BLE001 - a bad provider must not kill the frame
                vals, nv = (), 0
            cw, fmt, right = first
            s = fmt(vals[0] if nv else None)
            if s.__class__ is not str:
                s = str(s)
            parts = [_cell_str("%s%s %s" % ("  " * depth, mark, s), cw, right)]
            j = 1
            for cw, fmt, right in rest:
                s = fmt(vals[j] if j < nv else None)
                if s.__class__ is not str:
                    s = str(s)
                parts.append(_cell_str(s, cw, right))
                j += 1
            line = join(parts)
            on = idx == sel
            fg, bg = (sfg, sbg) if on else (tfg, tbg)
            yy = by + r
            if not (line.isascii() and len(line) >= iw):
                fill(x, yy, iw, 1, " ", fg, bg)
            text(x, yy, line, fg, bg, BOLD if on else 0, clip=iw)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy + hdr, sh - hdr, len(rows), v, self.top, focused,
                       t=t)

    # -- input -------------------------------------------------------------
    def _move(self, new, rows, app):
        new = _clamp(new, 0, max(0, len(rows) - 1))
        if new != self.sel:
            self.sel = new
            self._ensure(len(rows))
            if self.on_select and rows:
                self.on_select(rows[self.sel][0], app)
            if rows:
                self.emit("selected", app, value=rows[self.sel][0])
            return True
        self._ensure(len(rows))
        return True

    def _cur(self):
        rows = self.rows()
        if not rows:
            return rows, None
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        return rows, rows[self.sel]

    @widget_action("tree.expand", keys=("RIGHT",), label="@act.tree.expand")
    def expand_or_child(self, app):
        rows, cur = self._cur()
        if cur is None:
            return True
        if not self.is_expanded(cur[0]):
            self.expand(cur[0])
            self._ensure(len(self.rows()))
            return True
        return self._move(self.sel + 1, self.rows(), app)

    @widget_action("tree.collapse", keys=("LEFT",), label="@act.tree.collapse")
    def collapse_or_parent(self, app):
        rows, cur = self._cur()
        if cur is None:
            return True
        node, depth, _m = cur
        if self.is_expanded(node):
            self.collapse(node)
            self._ensure(len(self.rows()))
        else:
            for i in range(self.sel - 1, -1, -1):
                if rows[i][1] < depth:
                    return self._move(i, rows, app)
        return True

    @widget_action("tree.toggle", keys=(" ",), label="@act.tree.toggle")
    def toggle_current(self, app):
        rows, cur = self._cur()
        if cur is not None and cur[2] != " ":
            self.toggle(cur[0])
            self._ensure(len(self.rows()))
        return True

    @widget_action("tree.expand_all", keys=("*",), label="@act.tree.expand_all")
    def expand_current_all(self, app):
        rows, cur = self._cur()
        if cur is not None:
            self.expand_all(cur[0])
            self._ensure(len(self.rows()))
        return True

    @widget_action("tree.activate", keys=("ENTER",), label="@act.tree.activate")
    def activate_current(self, app):
        rows, cur = self._cur()
        if cur is not None and self.on_activate:
            self.on_activate(cur[0], app)
        if cur is not None:
            self.emit("activated", app, value=cur[0])
        return True

    @widget_action("table.sort", keys=("s",), label="@act.table.sort")
    def sort_current(self, app):
        if not self.rows():
            return False
        self.sort_by(max(0, self.sort_col))
        return True

    @widget_action("table.sort_next", keys=("S",), label="@act.table.sort_next")
    def sort_next_column(self, app):
        if not self.rows():
            return False
        self.sort_by((self.sort_col + 1) % len(self.cols) if self.sort_col >= 0 else 0)
        return True

    def _go(self, key, app):
        rows = self.rows()
        if not rows:
            return key in ("UP", "DOWN")
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        return self._move(_nav(key, self.sel, len(rows), self._vis()), rows, app)

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
    def act_down(self, app):
        return self._go("DOWN", app)

    @widget_action("list.up", keys=("UP",), label="@act.list.up")
    def act_up(self, app):
        return self._go("UP", app)

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down")
    def act_page_down(self, app):
        return self._go("PGDN", app)

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up")
    def act_page_up(self, app):
        return self._go("PGUP", app)

    @widget_action("list.home", keys=("HOME",), label="@act.list.home")
    def act_home(self, app):
        return self._go("HOME", app)

    @widget_action("list.end", keys=("END",), label="@act.list.end")
    def act_end(self, app):
        return self._go("END", app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        rows = self.rows()
        if not rows:
            return False
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        if is_typeahead_key(key):
            labels = [str(self._value(n, 0)) for n, _d, _m in rows]
            self._ta, i = typeahead(self._ta, key, labels, self.sel, time.monotonic())
            if i is not None:
                self._move(i, rows, app)
            return True
        return False

    def _col_at(self, lx):
        for c, _col, off, cw in self._layout():
            if off <= lx < off + cw:
                return c
        return None

    def on_click(self, app, lx, ly, btn=0):
        rows = self.rows()
        if self.scroll_click(lx, ly, len(rows), self._vis(),
                             span=self._bar_span()):
            self._sel_into_view(self._vis())
            return
        hdr = self._hdr()
        if hdr and ly == 0:
            c = self._col_at(lx)
            if c is not None:
                self.sort_by(c, app)
            return
        idx = self.top + ly - hdr
        if not (0 <= idx < len(rows)):
            return
        node, depth, mark = rows[idx]
        self._move(idx, rows, app)
        if lx == 2 * depth and mark in ("▸", "▾"):
            self.toggle(node)
            self._ensure(len(self.rows()))

    def _bar_span(self):
        sx, sy, sh = self.scrollbar_span()
        h = self._hdr()
        return sx, sy + h, sh - h

    def on_drag(self, app, lx, ly):
        """Only the scrollbar thumb drags; rows are selected by clicks."""
        if self.scroll_drag(lx, ly, len(self.rows()), self._vis(), span=self._bar_span()):
            self._sel_into_view(self._vis())

    def on_wheel(self, d, app):
        rows = self.rows()
        self._move(self.sel + d, rows, app)
        return True
