"""
widgets_data.py — data-view widget family (E3).

Built on top of ``console_ui.widgets`` exactly the way ``widgets_ext.py`` is:
every class subclasses ``Widget`` directly, reuses the shared drawing helper
``draw_scrollbar``, never touches ``App`` privates, never stores palette hex
values (only theme *role names*, resolved at render time by ``Screen.render``),
and clips every string through ``Screen.text(clip=…, ellipsis=…)`` /
``Screen.fit`` rather than raw slicing. Status-bar hints are ``hint``
class attributes, so the module never imports ``app``.

Contents
--------
``Tree``          hierarchical list with ▸/▾ expanders and lazy children
``PropertyGrid``  two-column key/value editor (text/bool/enum/int rows)
``Sparkline``     one-row ▁▂▃▄▅▆▇█ trend line
``Gauge``         one-row LineGauge with an inline label
``BarChart``      vertical bars with eighth-block fractional tops
``Canvas``        Braille drawing surface, 2×4 dots per cell
``KeyValue``      read-only aligned label/value block
``HexView``       read-only offset / hex / ASCII dump

Chrome convention for this family
---------------------------------
The scrolling views here (``Tree``, ``PropertyGrid``, ``HexView``) are
*frameless*: all ``h`` rows are content and the rightmost column is the
scrollbar, so "scrolls when the content exceeds ``h``" is literally true.
That differs from ``ListBox``/``TextView`` (which spend two rows and two
columns on a box); wrap one of these in a ``Panel`` when a frame is wanted.
The scrollbar column is always drawn, so the content width is a stable
``w - 1``.

LogView (documentation-only item, no class here)
------------------------------------------------
The plan's ``LogView`` is deliberately *not* a new widget: ``forms.StatusLog``
is meant to grow into it in a later phase, gaining

* ``follow=True`` — stick to the bottom as lines arrive, and drop out of
  follow mode as soon as the user scrolls up manually;
* timestamps — an optional per-line ``%H:%M:%S`` (or caller-supplied strftime)
  prefix rendered in a dimmed role, stamped at append time;
* level filtering — per-line level (debug/info/warn/error) with a role per
  level and a ``min_level`` / visible-set filter applied at draw time.

Nothing in ``forms.py`` is modified by this phase; this note exists so the
intent is not lost.
"""
from .screen import BOLD, display_width
from .themes import part as _theme_part
import math
import time

from .actions import widget_action
from .widgets import (Widget, _nav, draw_caret, draw_scrollbar, is_typeahead_key,
                      register, typeahead)

__all__ = [
    "Tree", "PropertyGrid", "Sparkline", "Gauge", "BarChart", "Canvas",
    "LineChart", "KeyValue", "HexView", "BLOCKS", "BRAILLE_BASE", "BRAILLE_DOT_BITS",
]

# Eighth blocks, 1/8th cell .. full cell. Shared by Sparkline and BarChart.
BLOCKS = "▁▂▃▄▅▆▇█"


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _pad(s, width):
    """Right-pad ``s`` with spaces to ``width`` *display* columns."""
    return s + " " * max(0, width - display_width(s))


class _ListNav(Widget):
    """The six shared list actions (``list.down`` ... ``list.end``) for the
    scrolling views of this module. A subclass says where it stands and how
    to move: ``_list_pos()`` returns ``(index, count, page)`` (or None when
    there is nothing to navigate), ``_list_go(new, app)`` applies the new
    index. ``_LIST_EMPTY`` names the verbs that still consume their key when
    ``_list_pos()`` is None (the old behaviour of an empty tree)."""

    _LIST_EMPTY = frozenset()

    def _list_pos(self):
        return None

    def _list_go(self, new, app):
        pass

    def _list_nav(self, verb, app):
        pos = self._list_pos()
        if pos is None:
            return verb in self._LIST_EMPTY
        sel, n, page = pos
        new = _nav(_NAV_KEY[verb], sel, n, page)
        self._list_go(new, app)
        return True

    def _list_on(self, app):
        """``enabled`` of the list actions."""
        return True

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_down(self, app):
        return self._list_nav("down", app)

    @widget_action("list.up", keys=("UP",), label="@act.list.up",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_up(self, app):
        return self._list_nav("up", app)

    @widget_action("list.page_down", keys=("PGDN",), label="@act.list.page_down",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_page_down(self, app):
        return self._list_nav("page_down", app)

    @widget_action("list.page_up", keys=("PGUP",), label="@act.list.page_up",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_page_up(self, app):
        return self._list_nav("page_up", app)

    @widget_action("list.home", keys=("HOME",), label="@act.list.home",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_home(self, app):
        return self._list_nav("home", app)

    @widget_action("list.end", keys=("END",), label="@act.list.end",
                   enabled=lambda w, app: w._list_on(app))
    def act_list_end(self, app):
        return self._list_nav("end", app)


_NAV_KEY = {"down": "DOWN", "up": "UP", "page_down": "PGDN", "page_up": "PGUP",
            "home": "HOME", "end": "END"}


# ---------------------------------------------------------------------------
# Tree
# ---------------------------------------------------------------------------
@register
class Tree(_ListNav):
    """Hierarchical list with ``▸`` (collapsed) / ``▾`` (expanded) expanders.

    ``Tree(x, y, w, h, roots, children=None, label=None, on_select=None,
    on_activate=None, lazy=True)``

    Node objects are opaque — the widget never mutates them.

    * ``children`` — ``callable(node) -> iterable[node]``. When it is ``None``
      the widget falls back to the node's own ``.children`` attribute
      (``getattr(node, "children", ())``), so both a callable provider and
      self-describing node objects work. A node whose ``.children`` attribute
      is missing or empty is a leaf.
    * ``label`` — ``callable(node) -> str``; defaults to ``str(node)``.
    * ``lazy`` — when True (the default) ``children(node)`` is called the first
      time a node is expanded and the result is cached in an internal dict
      keyed by ``id(node)`` (the widget also keeps a reference to the node in
      that dict so the id can never be recycled while it is cached); the
      caller's objects are never written to. A consequence of never calling
      the provider before expansion is that an unvisited node is drawn with
      ``▸`` even if it turns out to be a leaf — expanding it once resolves the
      marker to blank. With ``lazy=False`` the provider is called on every
      relayout, so the markers are always exact and live data is picked up;
      that is slow for a large tree. ``reload(node)`` tells a lazy one that
      the children of a node are others now.

    Keys: ``↑/↓`` move the selection (fires ``on_select(node, app)``),
    ``←`` collapses (or steps to the parent when already collapsed), ``→``
    expands (or steps to the first child when already expanded), ``*`` expands
    the whole subtree under the selection, ``Home/End/PgUp/PgDn`` scroll the
    selection, ``Enter`` fires ``on_activate(node, app)``. Clicking a row
    selects it; clicking directly on the ``▸``/``▾`` glyph toggles it.
    """

    kind = "tree"
    PART = "tree"
    stretch = "both"
    hint = "hint.tree"

    PROPS = Widget.PROPS + (
        ("roots", "list[str]", (), "Top-level nodes."),
        ("children", "callable", None, "callable(node) -> child nodes; None = node.children."),
        ("label", "callable", None, "callable(node) -> row text; None = str(node)."),
        ("on_select", "callable", None, "Fired with (node, app) when the selection moves."),
        ("on_activate", "callable", None, "Fired with (node, app) on Enter."),
        ("lazy", "bool", True, "Load a node's children only on first expand."),
    )

    _MAX_DEPTH = 64  # guard against cyclic child providers

    def __init__(self, x, y, w=30, h=10, roots=None, children=None, label=None,
                 on_select=None, on_activate=None, lazy=True):
        super().__init__(x, y, w, h, frame="none")
        self.roots = list(roots) if roots else []
        self.children = children
        self.label = label
        self.on_select = on_select
        self.on_activate = on_activate
        self.lazy = lazy
        self.sel = 0
        self.top = 0
        self._kids = {}      # id(node) -> list[node]   (loaded children)
        self._ref = {}       # id(node) -> node         (keeps ids unique)
        self._expanded = {}  # id(node) -> bool
        self._rows_ver = 0   # bumped by expand/collapse; part of the rows() key
        self._rows_cache = (None, None)
        self._ta = ("", 0.0)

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
        """Children of ``node``, honouring the lazy cache."""
        k = self._key(node)
        if not self.lazy:
            kids = self._raw_children(node)
            self._kids[k] = kids
            return kids
        if k not in self._kids:
            self._kids[k] = self._raw_children(node)
        return self._kids[k]

    def loaded(self, node):
        """True when this node's children have already been fetched."""
        return id(node) in self._kids

    def is_expanded(self, node):
        return bool(self._expanded.get(id(node)))

    def _text_of(self, node):
        return self.label(node) if self.label else str(node)

    # -- layout ------------------------------------------------------------
    def invalidate(self, app=None):
        """Drop the cached ``rows()`` flattening (after mutating ``roots`` or a
        node's children in place while ``lazy`` is on) and the draw cache."""
        self._rows_ver += 1
        super().invalidate(app)

    def reload(self, node, app=None):
        """The children of ``node`` are others now. ``lazy`` keeps those it
        got before: an open node is asked for them again, a closed one is as
        if it had never been opened. Nothing else is asked for."""
        k = id(node)
        if self._kids.pop(k, None) is not None and self._expanded.get(k):
            self._kids[k] = self._raw_children(node)
        self.invalidate(app)

    def rows(self):
        """Flattened visible rows: list of ``(node, depth, marker)``.

        With ``lazy`` on, the flattening is cached until an expand/collapse,
        ``reload()``, ``invalidate()`` or a change to the ``roots`` list; with ``lazy`` off
        the provider is consulted on every call, as documented."""
        if self.lazy:
            key = (self._rows_ver, len(self.roots), tuple(map(id, self.roots)))
            ckey, cached = self._rows_cache
            if ckey == key:
                return cached
        out = []

        def walk(nodes, depth):
            if depth >= self._MAX_DEPTH:
                return
            for n in nodes:
                k = self._key(n)
                if self._expanded.get(k):
                    kids = self._children_of(n)
                    out.append((n, depth, "▾" if kids else " "))
                    walk(kids, depth + 1)
                else:
                    if self.lazy and k not in self._kids:
                        mark = "▸"          # unvisited: assume expandable
                    else:
                        mark = "▸" if self._children_of(n) else " "
                    out.append((n, depth, mark))

        walk(self.roots, 0)
        if self.lazy:
            self._rows_cache = (key, out)
        return out

    def _vis(self):
        return max(1, self.frame_inset()[3])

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

    # -- expand / collapse -------------------------------------------------
    def expand(self, node):
        self._expanded[self._key(node)] = True
        self._children_of(node)
        self._rows_ver += 1

    def collapse(self, node):
        self._expanded[self._key(node)] = False
        self._rows_ver += 1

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
        dx, dy, cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        iw = max(1, cw - 1)              # the last column is the scrollbar
        v = self._vis()
        n = max(0, min(v, len(rows) - self.top))
        p = self._part
        tbg, tfg, sbg, sfg = p(t, "bg"), p(t, "fg"), p(t, "selBg"), p(t, "selFg")
        if self.frame != "none":
            self.draw_frame(scr, None, p(t, "borderFocus" if focused else "border"), tbg)
        # Background below the last row only; the rows repaint their own cells.
        scr.fill(cx, cy + n, iw, ch - n, " ", tfg, tbg)
        for r in range(n):
            idx = self.top + r
            if idx >= len(rows):
                break
            node, depth, mark = rows[idx]
            on = idx == self.sel
            fg, bg = (sfg, sbg) if on else (tfg, tbg)
            yy = cy + r
            scr.fill(cx, yy, iw, 1, " ", fg, bg)
            line = "%s%s %s" % ("  " * depth, mark, self._text_of(node))
            scr.text(cx, yy, line, fg, bg, BOLD if on else 0,
                     clip=iw, ellipsis=True)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(rows), v, self.top, focused, t=t)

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

    _LIST_EMPTY = frozenset(("down", "up"))

    def _list_pos(self):
        rows = self.rows()
        if not rows:
            return None
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        return self.sel, len(rows), self._vis()

    def _list_go(self, new, app):
        self._move(new, self.rows(), app)

    def _cur(self):
        """``(rows, node, depth)`` of the selected row, or None when empty."""
        rows = self.rows()
        if not rows:
            return None
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        node, depth, _mark = rows[self.sel]
        return rows, node, depth

    @widget_action("tree.expand", keys=("RIGHT",), label="@act.tree.expand")
    def act_expand(self, app):
        cur = self._cur()
        if cur is None:
            return True
        rows, node, _depth = cur
        if not self.is_expanded(node):
            self.expand(node)
            self._ensure(len(self.rows()))
        else:
            return self._move(self.sel + 1, self.rows(), app)
        return True

    @widget_action("tree.collapse", keys=("LEFT",), label="@act.tree.collapse")
    def act_collapse(self, app):
        cur = self._cur()
        if cur is None:
            return True
        rows, node, depth = cur
        if self.is_expanded(node):
            self.collapse(node)
            self._ensure(len(self.rows()))
        else:
            # step to the parent: the nearest row above with less depth
            for i in range(self.sel - 1, -1, -1):
                if rows[i][1] < depth:
                    return self._move(i, rows, app)
        return True

    @widget_action("tree.expand_all", keys=("*",), label="@act.tree.expand_all")
    def act_expand_all(self, app):
        cur = self._cur()
        if cur is None:
            return True
        self.expand_all(cur[1])
        self._ensure(len(self.rows()))
        return True

    @widget_action("tree.activate", keys=("ENTER",), label="@act.tree.activate")
    def act_activate(self, app):
        cur = self._cur()
        if cur is None:
            return True
        if self.on_activate:
            self.on_activate(cur[1], app)
        self.emit("activated", app, value=cur[1])
        return True

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        rows = self.rows()
        if not rows:
            return False
        self.sel = _clamp(self.sel, 0, len(rows) - 1)
        if is_typeahead_key(key):
            labels = [self._text_of(n) for n, _d, _m in rows]
            self._ta, i = typeahead(self._ta, key, labels, self.sel, time.monotonic())
            if i is not None:
                self._move(i, rows, app)
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        rows = self.rows()
        if self.scroll_click(lx, ly, len(rows), self._vis()):
            self._sel_into_view(self._vis())
            return
        dx, dy = self.frame_inset()[:2]
        idx = self.top + ly - dy
        if not (0 <= idx < len(rows)):
            return
        node, depth, mark = rows[idx]
        self._move(idx, rows, app)
        if lx - dx == 2 * depth and mark in ("▸", "▾"):
            if self.is_expanded(node):
                self.collapse(node)
            else:
                self.expand(node)
            self._ensure(len(self.rows()))

    def on_drag(self, app, lx, ly):
        """Only the scrollbar thumb drags; rows are selected by clicks."""
        if self.scroll_drag(lx, ly, len(self.rows()), self._vis()):
            self._sel_into_view(self._vis())

    def on_wheel(self, d, app):
        rows = self.rows()
        self._move(self.sel + d, rows, app)
        return True


# ---------------------------------------------------------------------------
# PropertyGrid
# ---------------------------------------------------------------------------
@register
class PropertyGrid(_ListNav):
    """Two-column key/value editor — the designer's property inspector.

    ``PropertyGrid(x, y, w, h, items, on_change=None)`` where ``items`` is a
    list of ``(key, value, editor_spec)`` tuples. Items are copied into
    ``self.items`` as tuples and an edited row is *replaced* (never mutated in
    the caller's list).

    editor_spec grammar (deliberately tiny — Group F builds on this shape)::

        "text"           inline text edit
        "bool"           [✗] / [ ] checkbox, toggled with Enter/Space/click
        "enum:a|b|c"     cycles through the '|'-separated options on
                         Enter/Space/click, drawn as "◂ value ▸"
        "int"            inline numeric edit; while editing, ↑/↓ step by 1

    Anything else is treated as ``"text"``. Layout: the key label takes the
    left half of the content width (``max(4, (w - 1) // 2)``), the editor
    control the remaining right-hand column; both are clipped with ``…`` so
    long keys and values can never overflow into each other.

    Enter (or a click) on a ``text``/``int`` row opens its inline editor:
    printable keys insert, ``←/→ Home/End Backspace/Delete`` edit, ``Enter``
    commits and ``Escape`` cancels. Any committed change fires
    ``on_change(key, new_value, app)``. ``↑/↓`` move between rows while not
    editing, and the view scrolls when ``len(items) > h``.
    """

    kind = "propgrid"
    PART = "propertyGrid"
    stretch = "both"
    hint = "hint.propgrid"

    PROPS = Widget.PROPS + (
        ("items", "list[str]", (), "(key, value, editor_spec) rows."),
        ("on_change", "callable", None, "Fired with (key, new_value, app) after an edit."),
    )

    def __init__(self, x, y, w=40, h=8, items=None, on_change=None):
        super().__init__(x, y, w, h, frame="none")
        self.items = [tuple(it) for it in (items or [])]
        self.on_change = on_change
        self.sel = 0
        self.top = 0
        self.editing = False
        self._buf = ""
        self._caret = 0

    # -- spec helpers ------------------------------------------------------
    @staticmethod
    def spec_kind(spec):
        """``"enum:a|b"`` -> ``"enum"``; unknown specs fall back to ``"text"``."""
        s = str(spec or "text")
        base = s.split(":", 1)[0]
        return base if base in ("text", "bool", "enum", "int") else "text"

    @staticmethod
    def enum_options(spec):
        s = str(spec or "")
        if ":" not in s:
            return []
        return [o for o in s.split(":", 1)[1].split("|") if o != ""]

    def value_of(self, key):
        for k, v, _s in self.items:
            if k == key:
                return v
        return None

    # -- editing -----------------------------------------------------------
    def _set(self, idx, value, app):
        key, old, spec = self.items[idx]
        self.items[idx] = (key, value, spec)
        self.invalidate()               # ``items`` changed in place
        if self.on_change:
            self.on_change(key, value, app)

    def _display(self, idx):
        key, value, spec = self.items[idx]
        k = self.spec_kind(spec)
        if k == "bool":
            return "[✗]" if value else "[ ]"
        if k == "enum":
            return "◂ %s ▸" % ("" if value is None else value)
        return "" if value is None else str(value)

    def activate(self, app):
        """Enter/Space/click behaviour for the selected row."""
        if not self.items:
            return
        idx = self.sel
        key, value, spec = self.items[idx]
        k = self.spec_kind(spec)
        if k == "bool":
            self._set(idx, not bool(value), app)
            return
        if k == "enum":
            opts = self.enum_options(spec)
            if not opts:
                return
            try:
                nxt = opts[(opts.index(value) + 1) % len(opts)]
            except ValueError:
                nxt = opts[0]
            self._set(idx, nxt, app)
            return
        self.editing = True
        self._buf = "" if value is None else str(value)
        self._caret = len(self._buf)

    def _commit(self, app):
        idx = self.sel
        key, value, spec = self.items[idx]
        self.editing = False
        if self.spec_kind(spec) == "int":
            try:
                new = int(self._buf.strip() or "0")
            except ValueError:
                return  # unparsable: leave the old value alone
        else:
            new = self._buf
        if new != value:
            self._set(idx, new, app)

    def _edit_key(self, key, app):
        _k, _v, spec = self.items[self.sel]
        numeric = self.spec_kind(spec) == "int"
        if key == "ENTER":
            self._commit(app); return True
        if key == "ESCAPE":
            self.editing = False; return True
        if key == "LEFT":
            self._caret = max(0, self._caret - 1); return True
        if key == "RIGHT":
            self._caret = min(len(self._buf), self._caret + 1); return True
        if key == "HOME":
            self._caret = 0; return True
        if key == "END":
            self._caret = len(self._buf); return True
        if key == "BACKSPACE":
            if self._caret > 0:
                self._buf = self._buf[:self._caret - 1] + self._buf[self._caret:]
                self._caret -= 1
            return True
        if key == "DELETE":
            self._buf = self._buf[:self._caret] + self._buf[self._caret + 1:]
            return True
        if key in ("UP", "DOWN"):
            if numeric:
                try:
                    n = int(self._buf.strip() or "0")
                except ValueError:
                    n = 0
                self._buf = str(n + (1 if key == "UP" else -1))
                self._caret = len(self._buf)
            return True
        if len(key) == 1 and key.isprintable():
            if numeric and not (key.isdigit() or (key == "-" and self._caret == 0)):
                return True
            self._buf = self._buf[:self._caret] + key + self._buf[self._caret:]
            self._caret += 1
            return True
        return False

    # -- draw --------------------------------------------------------------
    def _inner_w(self):
        """Content columns: the frame's content width minus the scrollbar."""
        return max(1, self.frame_inset()[2] - 1)

    def _vis(self):
        return max(1, self.frame_inset()[3])

    def _key_w(self):
        return max(4, self._inner_w() // 2)

    def _ensure(self):
        n = len(self.items)
        self.sel = _clamp(self.sel, 0, max(0, n - 1))
        v = self._vis()
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + v:
            self.top = self.sel - v + 1
        self.top = _clamp(self.top, 0, max(0, n - v))

    def draw(self, scr, t, app, focused):
        self._ensure()
        dx, dy, _cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        iw = self._inner_w()
        kw = self._key_w()
        vw = max(1, iw - kw)
        v = self._vis()
        n = max(0, min(v, len(self.items) - self.top))
        p = self._part
        gbg, gfg, gkey = p(t, "bg"), p(t, "fg"), p(t, "key")
        sbg, sfg = p(t, "selBg"), p(t, "selFg")
        if self.frame != "none":
            self.draw_frame(scr, None, p(t, "borderFocus" if focused else "border"), gbg)
        scr.fill(cx, cy + n, iw, ch - n, " ", gfg, gbg)
        for r in range(n):
            idx = self.top + r
            if idx >= len(self.items):
                break
            key, value, spec = self.items[idx]
            on = idx == self.sel
            fg, bg = (sfg, sbg) if on else (gkey, gbg)
            yy = cy + r
            scr.fill(cx, yy, iw, 1, " ", fg, bg)
            scr.text(cx, yy, str(key), fg, bg, BOLD if on else 0,
                     clip=kw, ellipsis=True)
            if on and self.editing:
                # The value being edited is the part "input".
                shown = self._buf
                ifg, ibg = _theme_part(t, "input", "fg"), _theme_part(t, "input", "bg")
                scr.fill(cx + kw, yy, vw, 1, " ", ifg, ibg)
                scr.text(cx + kw, yy, shown, ifg, ibg, 0,
                         clip=vw, ellipsis=True)
                cp = cx + kw + min(self._caret, vw - 1)
                cch = shown[self._caret] if self._caret < len(shown) else " "
                draw_caret(scr, cp, yy, cch, t=t)
            else:
                vfg = sfg if on else gfg
                scr.text(cx + kw, yy, self._display(idx), vfg, bg,
                         BOLD if on else 0, clip=vw, ellipsis=True)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, len(self.items), v, self.top, focused, t=t)

    # -- input -------------------------------------------------------------
    def _list_on(self, app):
        return bool(self.items) and not self.editing

    def _list_pos(self):
        self.sel = _clamp(self.sel, 0, len(self.items) - 1)
        return self.sel, len(self.items), self._vis()

    def _list_go(self, new, app):
        self.sel = new
        self._ensure()

    @widget_action("list.activate", keys=("ENTER", " "), label="@act.list.activate",
                   enabled=lambda w, app: w._list_on(app))
    def act_activate(self, app):
        self.sel = _clamp(self.sel, 0, len(self.items) - 1)
        self.activate(app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        if not self.items:
            return False
        self.sel = _clamp(self.sel, 0, len(self.items) - 1)
        if self.editing:
            return self._edit_key(key, app)
        return False

    def on_click(self, app, lx, ly, btn=0):
        if self.scroll_click(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())
            return
        idx = self.top + ly - self.frame_inset()[1]
        if not (0 <= idx < len(self.items)):
            return
        if self.editing and idx != self.sel:
            self.editing = False
        self.sel = idx
        self._ensure()
        if not self.editing:
            self.activate(app)

    def on_drag(self, app, lx, ly):
        """Only the scrollbar thumb drags; a row drag must not re-activate."""
        if self.scroll_drag(lx, ly, len(self.items), self._vis()):
            self._sel_into_view(self._vis())

    def on_wheel(self, d, app):
        if self.editing or not self.items:
            return True
        self.sel = _clamp(self.sel + d, 0, len(self.items) - 1)
        self._ensure()
        return True


# ---------------------------------------------------------------------------
# Sparkline
# ---------------------------------------------------------------------------
@register
class Sparkline(Widget):
    """One-row trend line drawn with the eighth blocks ``▁▂▃▄▅▆▇█``.

    ``Sparkline(x, y, w, values)``. Non-focusable, ``h = 1``.

    * one glyph per column; ``len(values) <= w`` draws left-aligned, one glyph
      per value, and leaves the rest of the row blank;
    * ``len(values) > w`` downsamples by averaging contiguous buckets — column
      ``i`` averages ``values[i*n//w : (i+1)*n//w]``;
    * scaling is min→max of ``values`` mapped onto the 8 levels. A flat line
      (``min == max``, including a single value) renders the mid block ``▄``
      everywhere rather than dividing by zero.
    """

    kind = "sparkline"
    stretch = "w"

    PROPS = Widget.PROPS + (
        ("values", "list[str]", (), "Numeric samples, oldest first."),
    )

    ROLE = "accent"
    FLAT = BLOCKS[3]  # "▄" — neutral mid level for an all-equal series

    def __init__(self, x, y, w=20, values=None):
        super().__init__(x, y, w, 1, focusable=False)
        self.values = list(values) if values else []

    def buckets(self):
        """The per-column float values actually plotted."""
        vals = [float(v) for v in self.values]
        n, w = len(vals), max(0, self.w)
        if n == 0 or w == 0:
            return []
        if n <= w:
            return vals
        out = []
        for i in range(w):
            a = i * n // w
            b = max(a + 1, (i + 1) * n // w)
            seg = vals[a:b]
            out.append(sum(seg) / len(seg))
        return out

    def glyphs(self):
        """The string this sparkline renders (no padding)."""
        vals = self.buckets()
        if not vals:
            return ""
        lo, hi = min(vals), max(vals)
        if hi == lo:
            return self.FLAT * len(vals)
        span = hi - lo
        return "".join(BLOCKS[int(_clamp(round((v - lo) / span * 7), 0, 7))]
                       for v in vals)

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, 1, " ", self.ROLE, "winBg")
        scr.text(self.x, self.y, self.glyphs(), self.ROLE, "winBg", 0,
                 clip=self.w, ellipsis=False)


# ---------------------------------------------------------------------------
# Gauge
# ---------------------------------------------------------------------------
@register
class Gauge(Widget):
    """One-row LineGauge: a filled line plus an inline label.

    ``Gauge(x, y, w, value, lo=0, hi=100, label=None)``. Non-focusable,
    ``h = 1``.

    Layout is ``bar + one blank column + label``, the label pinned to the right
    end: the label text (``label`` or ``str(value)``) is clipped to at most
    half the width, the bar gets everything left over. The fill is
    ``round(frac * bar_w)`` cells of ``━`` in the "accent" role over ``─`` in
    "border"; ``frac = (value - lo) / (hi - lo)`` clamped to ``[0, 1]``
    (``hi == lo`` yields 0.0 rather than dividing by zero).
    """

    kind = "gauge"
    stretch = "w"

    PROPS = Widget.PROPS + (
        ("value", "int", 0, "Current value."),
        ("lo", "int", 0, "Value mapped to an empty bar."),
        ("hi", "int", 100, "Value mapped to a full bar."),
        ("label", "str", None, "Inline caption; None shows the raw value."),
    )

    def __init__(self, x, y, w=24, value=0, lo=0, hi=100, label=None):
        super().__init__(x, y, w, 1, focusable=False)
        self.value, self.lo, self.hi, self.label = value, lo, hi, label

    def frac(self):
        span = self.hi - self.lo
        if span == 0:
            return 0.0
        return _clamp((self.value - self.lo) / span, 0.0, 1.0)

    def _label_text(self):
        return str(self.value) if self.label is None else str(self.label)

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, 1, " ", "text", "winBg")
        if self.w <= 0:
            return
        text = scr.fit(self._label_text(), max(0, self.w // 2), ellipsis=True)
        lw = display_width(text)
        bar_w = self.w - lw - (1 if lw else 0)
        if bar_w < 0:
            bar_w = 0
        fill = int(round(self.frac() * bar_w))
        # the filled part and the rest, one row write each
        if fill:
            scr.text(self.x, self.y, "━" * fill, "accent", "winBg", BOLD)
        if bar_w > fill:
            scr.text(self.x + fill, self.y, "─" * (bar_w - fill), "border", "winBg", 0)
        if lw:
            scr.text(self.x + self.w - lw, self.y, text, "text", "winBg")


# ---------------------------------------------------------------------------
# BarChart
# ---------------------------------------------------------------------------
@register
class BarChart(Widget):
    """Vertical bars with eighth-block fractional tops.

    ``BarChart(x, y, w, h, series, labels=None)``. Non-focusable.

    ``series`` is either a flat list of numbers (one bar each) or a list of
    lists — a *grouped* chart, where each inner list becomes a run of adjacent
    bars and one blank column separates consecutive groups. ``labels`` are
    drawn on the last row (bars then use ``h - 1`` rows), one per bar for a
    flat series or one per group for a grouped one, clipped with ``…`` to the
    bar's (or the group's) column span.

    Bars are measured from a zero baseline against ``max(series)``; negative
    values clamp to empty, and a series whose maximum is <= 0 draws nothing.
    A bar's height in eighths is ``round(frac * rows * 8)``: whole cells are
    ``█`` bottom-up and the remainder picks ``▁``..``▇`` for the cell above.
    """

    kind = "barchart"
    stretch = "both"

    PROPS = Widget.PROPS + (
        ("series", "list[str]", (), "Values, or a list of value lists (grouped)."),
        ("labels", "list[str]", None, "Captions drawn on the bottom row."),
    )

    ROLE = "accent"

    def __init__(self, x, y, w=24, h=6, series=None, labels=None):
        super().__init__(x, y, w, h, focusable=False)
        self.series = list(series) if series else []
        self.labels = list(labels) if labels else None

    def grouped(self):
        return bool(self.series) and all(
            isinstance(s, (list, tuple)) for s in self.series)

    def bars(self):
        """Flat list of ``(value, group_index)``. A flat series is one group,
        so no separator columns are inserted between its bars."""
        if self.grouped():
            return [(float(v), gi)
                    for gi, grp in enumerate(self.series) for v in grp]
        return [(float(v), 0) for v in self.series]

    def layout(self):
        """``(bar_w, [(x_offset, value, group_index)], gaps_used)``."""
        bars = self.bars()
        if not bars:
            return 0, [], 0
        gaps = (len(self.series) - 1) if self.grouped() else 0
        avail = max(0, self.w - gaps)
        bw = max(1, avail // len(bars))
        placed = []
        col, prev_g = 0, None
        for value, gi in bars:
            if prev_g is not None and gi != prev_g:
                col += 1  # group separator
            if col + bw > self.w:
                break
            placed.append((col, value, gi))
            col += bw
            prev_g = gi
        return bw, placed, gaps

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", self.ROLE, "winBg")
        bw, placed, _gaps = self.layout()
        if not placed:
            return
        rows = self.h - 1 if self.labels else self.h
        if rows < 1:
            return
        top = max((v for _c, v, _g in placed), default=0.0)
        # The bars are laid into rows of glyphs, then each row with a bar in
        # it is one row write over the blanks the fill above left.
        grid = {}
        width = self.w
        for col, value, _gi in placed:
            if top > 0:
                frac = _clamp(value / top, 0.0, 1.0)
            else:
                frac = 0.0
            eighths = int(round(frac * rows * 8))
            full, rem = divmod(eighths, 8)
            for r in range(rows):
                if r < full:
                    ch = "█"
                elif r == full and rem:
                    ch = BLOCKS[rem - 1]
                else:
                    continue
                line = grid.get(r)                # r = 0 is the bottom row
                if line is None:
                    line = grid[r] = [" "] * width
                line[col:col + bw] = [ch] * bw
        for r, line in grid.items():
            scr.cells(self.x, self.y + rows - 1 - r, line, self.ROLE, "winBg")
        if self.labels:
            yy = self.y + self.h - 1
            if self.grouped():
                spans = {}
                for col, _v, gi in placed:
                    a, b = spans.get(gi, (col, col + bw))
                    spans[gi] = (min(a, col), max(b, col + bw))
                for gi, (a, b) in spans.items():
                    if gi < len(self.labels):
                        scr.text(self.x + a, yy, str(self.labels[gi]),
                                 "textDim", "winBg", 0, clip=b - a, ellipsis=True)
            else:
                for i, (col, _v, _g) in enumerate(placed):
                    if i < len(self.labels):
                        scr.text(self.x + col, yy, str(self.labels[i]),
                                 "textDim", "winBg", 0, clip=bw, ellipsis=True)


# ---------------------------------------------------------------------------
# Canvas (Braille)
# ---------------------------------------------------------------------------
# Unicode Braille Patterns (U+2800..U+28FF): the code point is U+2800 plus an
# 8-bit dot pattern. The dot numbering and the bit each dot maps to is fixed by
# the standard (Unicode 15.0, §22.7 "Braille Patterns": "the dots are numbered
# 1..8 and the bit values are 1, 2, 4, 8, 0x10, 0x20, 0x40, 0x80 respectively"):
#
#       dot layout          dot -> bit
#       1 4                 1 -> 0x01   4 -> 0x08
#       2 5                 2 -> 0x02   5 -> 0x10
#       3 6                 3 -> 0x04   6 -> 0x20
#       7 8                 7 -> 0x40   8 -> 0x80
#
# So a cell is 2 dots wide by 4 dots tall; the left column top-to-bottom is
# dots 1, 2, 3, 7 and the right column is dots 4, 5, 6, 8. All eight dots set
# is 0xFF -> U+28FF "⣿"; only dot 1 is U+2801 "⠁"; only dot 8 is U+2880 "⢀".
BRAILLE_BASE = 0x2800
BRAILLE_DOT_BITS = (
    (0x01, 0x08),   # sub-row 0: dots 1, 4
    (0x02, 0x10),   # sub-row 1: dots 2, 5
    (0x04, 0x20),   # sub-row 2: dots 3, 6
    (0x40, 0x80),   # sub-row 3: dots 7, 8
)


@register
class Canvas(Widget):
    """Braille dot-matrix drawing surface, 2×4 dots per character cell.

    ``Canvas(x, y, w, h)`` — ``w``/``h`` are *cells*, so the addressable pixel
    grid is ``w * 2`` columns by ``h * 4`` rows with the origin at the top
    left. ``plot(px, py)`` sets one dot (out-of-range coordinates are ignored,
    matching ``Screen.put``), ``unplot(px, py)`` clears one, ``get(px, py)``
    reports one, and ``clear()`` empties the surface. ``draw()`` blanks the
    widget rectangle and blits every non-empty cell as
    ``chr(0x2800 + bits)``. Non-focusable.
    """

    kind = "canvas"
    stretch = "both"

    PROPS = Widget.PROPS + ()

    ROLE = "accent"

    def __init__(self, x, y, w=20, h=5):
        super().__init__(x, y, w, h, focusable=False)
        self.cells = {}   # (cell_x, cell_y) -> 8-bit dot mask

    # -- pixel access ------------------------------------------------------
    def _addr(self, px, py):
        if not (0 <= px < self.w * 2 and 0 <= py < self.h * 4):
            return None
        return (px // 2, py // 4), BRAILLE_DOT_BITS[py % 4][px % 2]

    def plot(self, px, py):
        a = self._addr(px, py)
        if a is None:
            return False
        cell, bit = a
        cells = self.cells
        v = cells.get(cell, 0)
        if not v & bit:
            cells[cell] = v | bit
            self.invalidate()           # ``cells`` changed in place
        return True

    def unplot(self, px, py):
        a = self._addr(px, py)
        if a is None:
            return False
        cell, bit = a
        old = self.cells.get(cell, 0)
        if not old & bit:
            return True                 # the dot is not set: nothing changes
        v = old & ~bit
        if v:
            self.cells[cell] = v
        else:
            self.cells.pop(cell, None)
        self.invalidate()               # ``cells`` changed in place
        return True

    def get(self, px, py):
        a = self._addr(px, py)
        if a is None:
            return False
        cell, bit = a
        return bool(self.cells.get(cell, 0) & bit)

    def clear(self):
        self.cells = {}

    def glyph(self, cx, cy):
        """The braille character for cell ``(cx, cy)``."""
        return chr(BRAILLE_BASE + self.cells.get((cx, cy), 0))

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", self.ROLE, "winBg")
        rows = {}                       # cell row -> its glyphs, blanks between
        for (cx, cy), bits in self.cells.items():
            if bits and 0 <= cx < self.w and 0 <= cy < self.h:
                row = rows.get(cy)
                if row is None:
                    row = rows[cy] = [" "] * self.w
                row[cx] = chr(BRAILLE_BASE + bits)
        for cy, row in rows.items():
            scr.cells(self.x, self.y + cy, row, self.ROLE, "winBg")


# ---------------------------------------------------------------------------
# LineChart (Braille)
# ---------------------------------------------------------------------------
def _number(v):
    """``v`` as a finite float, or None: a missing point."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _axis_text(v):
    """A value as short axis text: whole numbers plain, others with one
    decimal, large ones as ``12k``, ``3.4M``, ``2G``."""
    unit = ""
    for limit, div, name in ((1e9, 1e9, "G"), (1e6, 1e6, "M"), (1e4, 1e3, "k")):
        if abs(v) >= limit:
            v, unit = v / div, name
            break
    if v == int(v) or abs(v) >= 100:
        return "%d%s" % (v, unit)
    return "%.1f%s" % (v, unit)


def _segment(a, b):
    """The dots of the straight line from ``a`` to ``b``, both included."""
    (x0, y0), (x1, y1) = a, b
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    out = []
    while True:
        out.append((x0, y0))
        if x0 == x1 and y0 == y1:
            return out
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x0 += sx
        if e2 <= dx:
            err += dx
            y0 += sy


@register
class LineChart(Widget):
    """One or more series as lines on braille dots, 2 x 4 dots a cell.

    ``LineChart(x, y, w, h, series)``: ``series`` is a list of values (one
    line) or a list of such lists (one line each, coloured in turn from
    ``ROLES``). A value of None, or anything that is not a finite number, is
    a gap: the line stops before it and starts again after.

    All lines share both scales. Across, point ``i`` of the longest series
    sits at ``i / (n - 1)`` of the plot width, so a shorter series ends
    early. Up, the plot spans the lowest to the highest value of all series;
    ``y_range=[low, high]`` fixes either end (None there fits the data) and
    values outside it are drawn on the edge. A chart whose values are all
    equal is one line through the middle.

    ``axis`` writes the highest and the lowest value in a gutter on the
    left, as wide as the longer of the two plus a space. A chart too narrow
    to keep two cells of plot beside it drops the gutter. ``labels`` names
    the series in a legend on the last row; the plot then has ``h - 1``
    rows. ``plot_rect()`` is what is left for the lines. Non-focusable.
    """

    kind = "linechart"
    stretch = "both"

    PROPS = Widget.PROPS + (
        ("series", "list[str]", (),
         "Values, or a list of value lists (one line each). None is a gap."),
        ("labels", "list[str]", None, "Series names, shown as a legend on the last row."),
        ("y_range", "list[str]", None,
         "[low, high] of the value axis; None in either place fits the data."),
        ("axis", "bool", True, "Write the highest and lowest value on the left."),
    )

    ROLES = ("accent", "success", "warning", "danger", "info", "secondary")
    BULLET = "●"
    MIN_PLOT_W = 2

    def __init__(self, x, y, w=30, h=8, series=None, labels=None, y_range=None,
                 axis=True):
        super().__init__(x, y, w, h, focusable=False)
        self.series = list(series) if series else []
        self.labels = list(labels) if labels else None
        self.y_range = list(y_range) if y_range else None
        self.axis = bool(axis)

    def grouped(self):
        return bool(self.series) and all(
            isinstance(s, (list, tuple)) for s in self.series)

    def lines(self):
        """The series as a list of lines, each a list of floats and None."""
        rows = self.series if self.grouped() else [self.series]
        return [[_number(v) for v in row] for row in rows]

    def value_range(self, lines=None):
        """``(low, high)`` of the value axis, or None with nothing to plot."""
        lines = self.lines() if lines is None else lines
        values = [v for line in lines for v in line if v is not None]
        if not values:
            return None
        lo, hi = min(values), max(values)
        fixed = list(self.y_range or ()) + [None, None]
        low, high = _number(fixed[0]), _number(fixed[1])
        if low is not None:
            lo = low
        if high is not None:
            hi = high
        return lo, max(lo, hi)

    def _layout(self, span):
        """``(gutter, legend)``: columns taken by the axis, rows by the legend."""
        gutter = 0
        if self.axis and span is not None:
            gutter = max(len(_axis_text(v)) for v in span) + 1
            if self.w - gutter < self.MIN_PLOT_W:
                gutter = 0
        legend = 1 if self.labels and self.h >= 2 else 0
        return gutter, legend

    def plot_rect(self):
        """``(x, y, w, h)`` of the cells the lines are drawn in: the rect
        less the axis gutter and the legend row."""
        gutter, legend = self._layout(self.value_range())
        return (self.x + gutter, self.y, max(0, self.w - gutter),
                max(0, self.h - legend))

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, " ", self.ROLES[0], "winBg")
        lines = self.lines()
        span = self.value_range(lines)
        gutter, legend = self._layout(span)
        px, py = self.x + gutter, self.y
        pw, ph = self.w - gutter, self.h - legend
        if legend:
            self._draw_legend(scr, px)
        if span is None or pw < 1 or ph < 1:
            return
        lo, hi = span
        dots_w, dots_h = pw * 2, ph * 4
        if gutter:
            top, bottom = _axis_text(hi), _axis_text(lo)
            if hi > lo:
                scr.text(px - 1 - len(top), py, top, "textDim", "winBg", 0)
                if ph > 1:
                    scr.text(px - 1 - len(bottom), py + ph - 1, bottom,
                             "textDim", "winBg", 0)
            else:                               # one value: beside its line
                scr.text(px - 1 - len(top), py + dots_h // 8, top,
                         "textDim", "winBg", 0)
        longest = max(len(line) for line in lines)
        cells = {}                              # (cell x, cell y) -> [dots, role]
        for k, line in enumerate(lines):
            role = self.ROLES[k % len(self.ROLES)]
            prev = None
            for i, v in enumerate(line):
                if v is None:
                    prev = None
                    continue
                x = int(i * (dots_w - 1) / (longest - 1) + 0.5) if longest > 1 else 0
                if hi > lo:
                    v = _clamp(v, lo, hi)
                    y = int((hi - v) / (hi - lo) * (dots_h - 1) + 0.5)
                else:
                    y = dots_h // 2
                here = (x, y)
                for qx, qy in (_segment(prev, here) if prev else (here,)):
                    bit = BRAILLE_DOT_BITS[qy & 3][qx & 1]
                    cell = cells.get((qx >> 1, qy >> 2))
                    if cell is None:
                        cells[(qx >> 1, qy >> 2)] = [bit, role]
                    else:                       # a later line wins the colour
                        cell[0] |= bit
                        cell[1] = role
                prev = here
        # one Screen.cells row write per plot row that has dots; the cells
        # between them are what the fill above left (blank, ROLES[0])
        rows = {}
        for (cx, cy), (bits, role) in cells.items():
            row = rows.get(cy)
            if row is None:
                row = rows[cy] = ([" "] * pw, [self.ROLES[0]] * pw)
            row[0][cx] = chr(BRAILLE_BASE + bits)
            row[1][cx] = role
        for cy, (glyphs, roles) in rows.items():
            scr.cells(px, py + cy, glyphs, roles, "winBg")

    def _draw_legend(self, scr, x):
        y, end = self.y + self.h - 1, self.x + self.w
        for k, label in enumerate(self.labels):
            if x >= end:
                break
            label = str(label)
            scr.put(x, y, self.BULLET, self.ROLES[k % len(self.ROLES)], "winBg")
            if end - x - 2 > 0:
                scr.text(x + 2, y, label, "textDim", "winBg", 0,
                         clip=end - x - 2, ellipsis=True)
            x += display_width(label) + 4


# ---------------------------------------------------------------------------
# KeyValue
# ---------------------------------------------------------------------------
@register
class KeyValue(Widget):
    """Read-only aligned ``label: value`` block — replaces a stack of Labels.

    ``KeyValue(x, y, w, pairs)``; ``h`` is ``len(pairs)`` (at least 1) and
    non-focusable. The label column is as wide as the widest label measured
    with ``display_width`` (so CJK labels align), capped at half the width so
    a runaway label can never squeeze the values out; labels are clipped with
    ``…`` at that cap and values clipped to whatever is left after
    ``"label: "``.
    """

    kind = "keyvalue"
    stretch = "w"
    min_wh = (2, 1)

    PROPS = Widget.PROPS + (
        ("pairs", "list[str]", (), "(label, value) rows, rendered in order."),
    )

    def __init__(self, x, y, w=30, pairs=None):
        pairs = [tuple(p) for p in (pairs or [])]
        super().__init__(x, y, w, max(1, len(pairs)), focusable=False)
        self.pairs = pairs

    def label_w(self):
        cap = max(1, self.w // 2)
        widest = max((display_width(str(k)) for k, _v in self.pairs), default=0)
        return min(widest, cap)

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, max(1, len(self.pairs)), " ", "text", "winBg")
        lw = self.label_w()
        vx = lw + 2                      # label, ':', ' '
        for i, (k, v) in enumerate(self.pairs):
            yy = self.y + i
            text = scr.fit(str(k), lw, ellipsis=True)
            scr.text(self.x, yy, _pad(text, lw), "label", "winBg")
            scr.put(self.x + lw, yy, ":", "textDim", "winBg")
            scr.text(self.x + vx, yy, str(v), "text", "winBg", 0,
                     clip=max(0, self.w - vx), ellipsis=True)


# ---------------------------------------------------------------------------
# HexView
# ---------------------------------------------------------------------------
@register
class HexView(_ListNav):
    """Read-only hex dump: ``offset  hex bytes  |ascii|``.

    ``HexView(x, y, w, h, data)`` where ``data`` is ``bytes``/``bytearray`` (or
    any iterable of ints 0..255; ``str`` is encoded UTF-8).

    One row costs ``13 + 4n`` columns for ``n`` bytes (8-digit offset, two
    spaces, ``3n - 1`` hex columns, two spaces, ``|`` + n chars + ``|``) plus
    one column for the scrollbar, so the widget shows
    ``n = clamp((w - 1 - 13) // 4, 1, 16)`` bytes per row: 16 bytes needs
    ``w >= 78`` and the **minimum usable width is 18** (one byte per row).
    Bytes outside ``0x20..0x7E`` render as ``.`` in the ASCII column.

    Focusable so it can scroll: ``↑/↓ PgUp/PgDn Home/End`` and the wheel move
    the view when the data is taller than ``h`` rows.
    """

    kind = "hexview"
    stretch = "both"
    hint = "hint.hexview"

    PROPS = Widget.PROPS + (
        ("data", "str", b"", "Bytes to dump."),
    )

    MIN_W = 18

    def __init__(self, x, y, w=78, h=8, data=b""):
        super().__init__(x, y, w, h, frame="none")
        self.data = self._coerce(data)
        self.top = 0
        self._rt_cache = (None, 0, {})   # (data, per_row, {index: text})

    @staticmethod
    def _coerce(data):
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        if isinstance(data, str):
            return data.encode("utf-8", "replace")
        return bytes(bytearray(data))

    # -- spec ---------------------------------------------------------------
    # ``data`` is bytes, which JSON cannot carry: encode it as a lowercase hex
    # string (unambiguous for a hex dump, and byte-exact both ways).
    def _spec_value(self, pname, ptype, value):
        if pname == "data":
            return True, self._coerce(value or b"").hex()
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "data":
            return bytes.fromhex(value) if isinstance(value, str) else value
        return super()._from_spec_value(pname, ptype, value, actions)

    def set_data(self, data):
        self.data = self._coerce(data)
        self.top = 0

    def _inner_w(self):
        """Content columns: the frame's content width minus the scrollbar."""
        return max(1, self.frame_inset()[2] - 1)

    def per_row(self):
        return int(_clamp((self.frame_inset()[2] - 1 - 13) // 4, 1, 16))

    def total_rows(self):
        n = self.per_row()
        return (len(self.data) + n - 1) // n

    def _vis(self):
        return max(1, self.frame_inset()[3])

    def _ensure(self):
        self.top = _clamp(self.top, 0, max(0, self.total_rows() - self._vis()))

    def row_text(self, index):
        """The full text of dump row ``index`` (``""`` past the end). Cached
        per row for the current ``data`` and bytes-per-row."""
        n = self.per_row()
        data, cn, rows = self._rt_cache
        if data is not self.data or cn != n:
            rows = {}
            self._rt_cache = (self.data, n, rows)
        text = rows.get(index)
        if text is None:
            text = rows[index] = self._format_row(index, n)
        return text

    def _format_row(self, index, n):
        off = index * n
        if off >= len(self.data):
            return ""
        chunk = self.data[off:off + n]
        hexs = " ".join("%02X" % b for b in chunk)
        hexs = _pad(hexs, 3 * n - 1)
        asc = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
        return "%08X  %s  |%s|" % (off, hexs, asc)

    def draw(self, scr, t, app, focused):
        self._ensure()
        dx, dy, _cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        iw = self._inner_w()
        n = self.per_row()
        v = self._vis()
        if self.frame != "none":
            self.draw_frame(scr, None, "accent" if focused else "border", "winBg2")
        scr.fill(cx, cy, iw, ch, " ", "text", "winBg2")
        hx = 10                      # 8 offset digits + two spaces
        ax = hx + (3 * n - 1) + 2    # hex columns + two spaces
        for r in range(v):
            idx = self.top + r
            text = self.row_text(idx)
            if not text:
                break
            yy = cy + r
            scr.text(cx, yy, text[:8], "textDim", "winBg2", 0,
                     clip=min(8, iw), ellipsis=False)
            scr.text(cx + hx, yy, text[hx:ax - 2], "text", "winBg2", 0,
                     clip=max(0, iw - hx), ellipsis=False)
            scr.text(cx + ax, yy, text[ax:], "textMuted", "winBg2", 0,
                     clip=max(0, iw - ax), ellipsis=False)
        sx, sy, sh = self.scrollbar_span()
        draw_scrollbar(scr, sx, sy, sh, self.total_rows(), v, self.top, focused, t=t)

    def _list_pos(self):
        n, v = self.total_rows(), self._vis()
        # Navigating ``top`` over its own range 0 .. n - v is a list of
        # ``max(0, n - v) + 1`` positions.
        return self.top, max(0, n - v) + 1, v

    def _list_go(self, new, app):
        self.top = new

    def on_key(self, key, app):
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        self.scroll_click(lx, ly, self.total_rows(), self._vis())

    def on_drag(self, app, lx, ly):
        self.scroll_drag(lx, ly, self.total_rows(), self._vis())

    def on_wheel(self, d, app):
        last = max(0, self.total_rows() - self._vis())
        self.top = _clamp(self.top + d * 3, 0, last)
        return True
