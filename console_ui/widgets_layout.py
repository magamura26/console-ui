"""
widgets_layout.py — container / structure widget family (E1).

Built the same way as ``widgets_ext.py`` / ``widgets_data.py``: every class
subclasses ``Widget`` directly, never touches ``App`` privates other than the
documented container contract below, never stores palette hex values (only
theme *role names*, resolved at render time by ``Screen.render``), measures
with ``display_width`` and clips every string through
``Screen.text(clip=…, ellipsis=…)`` / ``Screen.fit``. Status-bar hints are
``hint`` class attributes, so the module never imports ``app``.

Contents
--------
``Tabs``         boxed page container with a tab strip on the frame line
``Segmented``    one-row exclusive choice, ``[ A │ B │ C ]``
``Collapsible``  ``▸ Title`` / ``▾ Title`` header with a foldable body
``SplitPane``    two children either side of a draggable divider
``Rule``         standalone horizontal (titled) or vertical divider
``ScrollView``   a scrolling viewport over children laid out in content
                 coordinates
``Flex``         children in a row or a column, sized by fixed / natural /
                 proportional tracks and re-laid out when a draw finds
                 that something the layout reads has changed
``Grid``         children in the cells of a row/column grid, with spans and
                 size-dependent variants

``Spacer`` from the plan is deliberately **not** here: it is a layout token for
the Group F spec format (a named gap a layout file can carry), not something
that draws, hit-tests or focuses. Nothing is gained by giving it a class now.

The container contract
----------------------
A *container* owns child widgets that are **not** registered with ``App.add``:
the app knows only the container. Two hooks make that work:

* ``Widget.children()`` — returns the container's *currently visible* children
  (the active ``Tabs`` page, an open ``Collapsible``'s body, both panes of a
  ``SplitPane``); ``()`` for a leaf widget, which is the base implementation,
  so nothing that existed before this module behaves differently.
* ``App._focus_ring()`` — walks ``focus_list`` and splices each container's
  children in, recursively, so Tab/Shift-Tab and the arrow keys reach them.
  A container that is a focus stop in its own right (the ``Tabs`` strip, the
  ``Collapsible`` header) sets the class attribute ``focus_self = True`` and
  keeps its place in front of its children; ``SplitPane`` sets it False and
  disappears from the ring entirely.

Everything else stays with the container: it **draws** its children (they are
not in ``app.widgets``), and it **routes** mouse events to whichever child is
under the pointer, because the app's hit-test only ever finds the container.

Child coordinates are absolute, exactly like every other widget — a container
does not re-origin its children. ``Tabs`` and ``Collapsible`` therefore expect
their children to be built inside their content rect; ``SplitPane`` is the one
exception, because resizing is its entire job: it *assigns* ``x/y/w/h`` to its
two children on every layout pass.

Hosts without a flattened ring
------------------------------
A container also carries its own focus index over its children (``focus_i``,
``focus_child()``, ``cycle_focus()``) and forwards keys to that child. That
path is used only when the host app does **not** expose ``_focus_ring`` (a
``FakeApp`` in tests, an older embedder); with the real ``App`` the children
are in the ring, hold focus themselves, and no key is ever routed twice.

Note on ``children`` the *attribute*
------------------------------------
``widgets_data.Tree`` stores a caller-supplied ``callable(node)`` in
``self.children``, which shadows the new base method on those instances. That
is why the ring resolves the hook through the **class**
(``type(w).children``), never through the instance — see ``App._focus_ring``.
Containers here consequently keep their child list under another name
(``Collapsible.body``, ``Tabs.pages``, ``SplitPane.first/second``).
"""
from operator import is_ as _is

from . import i18n
from .actions import widget_action
from . import widgets as _widgets   # the layout epoch (_widgets._layouts)
from .layout import distribute, offsets, pad4, parse_token
from .screen import BOLD, BOX, Screen, display_width
from .widgets import Widget, draw_scrollbar, paint, place, register

__all__ = ["Tabs", "Segmented", "Collapsible", "SplitPane", "Rule", "ScrollView",
           "Flex", "Grid", "place"]


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _shown(ws):
    """The non-hidden widgets of ``ws``, in draw order."""
    return [w for w in ws if not w.hidden]


def _hit(ws, ax, ay):
    """Topmost non-hidden widget of ``ws`` covering the absolute cell
    ``(ax, ay)``, or None. Reverse order, mirroring ``App._hit_test``: the
    last one added wins."""
    for w in reversed(ws):
        if w.hidden:
            continue
        if w.x <= ax < w.x + w.w and w.y <= ay < w.y + w.h:
            return w
    return None


def _inside(ws, target, depth=0):
    """Is ``target`` one of ``ws`` or shown somewhere inside one of them?"""
    for w in ws:
        if w is target:
            return True
        kids = getattr(type(w), "children", None)
        if kids is not None and depth < 32 and _inside(kids(w) or (), target, depth + 1):
            return True
    return False


def _focus(app, w):
    """Move the host's focus onto ``w`` when the flattened ring can reach it.

    Uses the public-by-contract ``App._focus_ring()`` when the host has it and
    falls back to ``focus_list`` otherwise; a host with neither is left alone.
    Returns True when the focus actually moved."""
    if app is None or w is None:
        return False
    ring = getattr(app, "_focus_ring", None)
    ring = ring() if callable(ring) else getattr(app, "focus_list", None)
    if not ring:
        return False
    for i, cand in enumerate(ring):
        if cand is w:
            app.focus_idx = i
            return True
    return False


def _flattened(app):
    """True when the host flattens containers into its focus ring, i.e. the
    children get real focus and the container must not re-route keys."""
    return callable(getattr(app, "_focus_ring", None))


def _host_focus(app):
    f = getattr(app, "focused", None)
    return f() if callable(f) else None


_KEY_OWNER = None


def _own_key(w, app):
    """``enabled`` of a container's key actions. Key bubbling hands a parent
    the keys its focused child declined, and a container's own keys (the
    Tabs arrows, the ScrollView pages, the Collapsible toggle) were never
    meant for that: the arrows of a focused button move the focus. So these
    actions run only from the container's own ``on_key`` (``_run_own``) or
    while the container itself is the focused widget."""
    return _KEY_OWNER is w or _host_focus(app) is w


def _paint_clipped(scr, ch, t, app, focused, area):
    """Paint ``ch`` so that it cannot write outside its own paint box
    (``cache_rect()``) nor outside ``area`` (the container's ``(x, y, w,
    h)``). On a screen stand-in without clipping it is simply painted."""
    push = getattr(scr, "push_clip", None)
    if push is None:
        paint(ch, scr, t, app, focused)
        return
    x0, y0, x1, y1 = ch.cache_rect()
    push(*area)
    push(x0, y0, x1 - x0, y1 - y0)
    try:
        paint(ch, scr, t, app, focused)
    finally:
        scr.pop_clip()
        scr.pop_clip()


def _stamp_shared(scr, cells, ends, role):
    """Finish the border line two boxed neighbours share.

    ``cells`` is that line in draw order and already shows the border of the
    neighbour drawn last. ``ends`` maps a cell index to the corner glyph of
    the *other* neighbour (a ``BOX`` key), merged in so the two corners
    become one tee. Every cell between keeps the glyph it has and only takes
    ``role``; anything that is not a border glyph (a caption on the line) is
    left alone."""
    for i, (cx, cy) in enumerate(cells):
        if not scr._in(cx, cy):
            continue
        cur = scr.ch[scr._i(cx, cy)]
        if Screen.border_dirs(cur) is None:
            continue                    # a scrollbar glyph, a caption: keep
        end = ends.get(i)
        if end is not None:
            scr.put_border(cx, cy, end, role, "winBg", join=True)
        else:
            scr.put(cx, cy, cur, role, "winBg")


# ---------------------------------------------------------------------------
class _Container(Widget):
    """Shared plumbing for the containers in this module.

    Subclasses implement ``children()`` (visible children, absolute coords)
    and get child drawing focus resolution, mouse routing (click / drag /
    release / wheel) and the fallback internal focus ring for free.
    """

    # Keep the container itself as a focus stop in front of its children
    # (the Tabs strip, the Collapsible header). SplitPane sets this False.
    focus_self = True

    # Bookkeeping no layout hook of these containers reads (see
    # ``Widget._layout_ignore``): who has the mouse, the fallback focus
    # index, a scrollbar drag, the caption, the hover and help texts.
    _layout_ignore = frozenset(("_mouse_child", "focus_i", "_sb_drag", "title",
                                "tooltip", "help", "name"))

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # Index into _focusables(), used only by hosts without a flattened
        # focus ring (see the module docstring).
        self.focus_i = 0
        # Child that received the last MOUSE_DOWN: the app hands the whole
        # drag/release to us, and it has to reach the same child.
        self._mouse_child = None

    def _run_own(self, key, app):
        """``run_key_action`` for a call from this container's own
        ``on_key`` (see ``_own_key``)."""
        global _KEY_OWNER
        prev, _KEY_OWNER = _KEY_OWNER, self
        try:
            return self.run_key_action(key, app)
        finally:
            _KEY_OWNER = prev

    # -- children ----------------------------------------------------------
    def children(self):
        """Currently visible children. Overridden by every subclass."""
        return ()

    def _focusables(self):
        return [c for c in self.children()
                if c.focusable and not c.disabled and not c.hidden]

    def focus_child(self):
        """The child this container considers focused (fallback ring)."""
        fs = self._focusables()
        if not fs:
            return None
        return fs[self.focus_i % len(fs)]

    def cycle_focus(self, d=1):
        """Move the fallback ring by ``d``. Returns True if there was one."""
        fs = self._focusables()
        if not fs:
            return False
        self.focus_i = (self.focus_i + d) % len(fs)
        return True

    # -- drawing -----------------------------------------------------------
    def _child_focused(self, app, ch, focused):
        """Should ``ch`` be drawn focused?

        With a flattened host the child is in the app's ring and the app's
        own ``focused()`` is the single source of truth. Without one, nothing
        inside the container can be focused unless the container itself is,
        and then the fallback index decides."""
        if _flattened(app):
            return _host_focus(app) is ch
        if not focused:
            return False
        return self.focus_child() is ch

    def draw_children(self, scr, t, app, focused):
        for ch in _shown(self.children()):
            paint(ch, scr, t, app, self._child_focused(app, ch, focused))

    # -- mouse -------------------------------------------------------------
    def child_at(self, lx, ly):
        """Child under the container-local cell ``(lx, ly)``, or None."""
        return _hit(self.children(), self.x + lx, self.y + ly)

    def _to_child(self, ch, lx, ly):
        return self.x + lx - ch.x, self.y + ly - ch.y

    def on_click(self, app, lx, ly, btn=0):
        ch = self.child_at(lx, ly)
        self._mouse_child = ch
        if ch is None or ch.disabled:
            return
        _focus(app, ch)
        cx, cy = self._to_child(ch, lx, ly)
        if btn:
            ch.on_click(app, cx, cy, btn)
        else:
            ch.on_click(app, cx, cy)

    def context_menu(self, app, lx, ly):
        """A right-click menu comes from the child under the pointer."""
        ch = self.child_at(lx, ly)
        if ch is None or ch.disabled:
            return None
        cx, cy = self._to_child(ch, lx, ly)
        return ch.context_menu(app, cx, cy)

    def on_paste(self, text, app):
        """Fallback-ring hosts: the paste goes to the container's own
        focused child. A flattening host delivers it to that child directly."""
        if _flattened(app):
            return False
        ch = self.focus_child()
        return bool(ch is not None and not ch.disabled and ch.on_paste(text, app))

    def on_drag(self, app, lx, ly):
        ch = self._mouse_child
        if ch is None or ch.disabled:
            return
        cx, cy = self._to_child(ch, lx, ly)
        ch.on_drag(app, cx, cy)

    def on_release(self, app, lx, ly):
        ch = self._mouse_child
        self._mouse_child = None
        if ch is None or ch.disabled:
            return
        cx, cy = self._to_child(ch, lx, ly)
        ch.on_release(app, cx, cy)

    def on_wheel(self, d, app):
        """The wheel goes to the child under the pointer, as the app's own
        wheel goes to the widget under it; a container in a container passes
        it on the same way. The wheel event carries no coordinates, so the
        place is the host's ``mouse_at``. Where the host tells none, or the
        child there does not take the wheel, it goes to the focused child if
        that is one of ours, else to the child that last saw a press, else
        nowhere."""
        kids = self.children()
        at = getattr(app, "mouse_at", None)
        under = _hit(kids, at[0], at[1]) if at else None
        if under is not None and not under.disabled and under.on_wheel(d, app):
            return True
        ch = _host_focus(app)
        if not any(c is ch for c in kids):
            ch = self._mouse_child
        if ch is None or ch is under or ch.disabled:
            return False
        return bool(ch.on_wheel(d, app))

    # -- keys --------------------------------------------------------------
    def forward_key(self, key, app):
        """Fallback-ring key routing: hand ``key`` to the container's own
        focused child and cycle with Tab/Shift-Tab. Does nothing (returns
        False) on a host that flattens the ring, where the child already has
        real focus and the app dispatched to it directly."""
        if _flattened(app):
            return False
        ch = self.focus_child()
        if ch is not None and not ch.disabled:
            if ch.on_key(key, app):
                return True
        if key == "TAB":
            return self.cycle_focus(1)
        if key == "BACKTAB":
            return self.cycle_focus(-1)
        return False


# ---------------------------------------------------------------------------
@register
class Tabs(_Container):
    """Boxed container with one page of widgets per tab.

        ┌ Files ┬ Search ┬──────────┐
        │ (the active page's widgets)│
        └────────────────────────────┘

    ``pages`` is ``[(title, [widgets]), …]``. Only the active page is drawn,
    hit-tested and focusable; switching pages changes what
    ``App._focus_ring()`` reaches, so a control on a hidden page can never be
    tabbed into.

    Keys (the strip itself is the focus stop, ahead of its page's widgets):
    ``←``/``→`` — previous / next page, ``Ctrl+PgUp``/``Ctrl+PgDn`` likewise
    (Windows console only: no POSIX terminal reports them). ``Tab`` from the
    strip walks into the page, because the ring is
    ``[…, tabs, page widget 1, page widget 2, …]``.

    A ``Flex`` or ``Grid`` with ``fill=True`` on a page is sized to the
    content rect (construction, every draw of its page, and whenever a
    layout places the Tabs), so a page can be one layout that follows the
    tab's size. Every other page widget stays where it was built.

    ``position`` picks the frame line the strip is drawn on: ``"top"`` (the
    default; ``"border"``, the plan's spelling, is an accepted alias) or
    ``"bottom"``. The strip always sits *on* the border row — it costs no
    content row of its own (density rule 2).
    """

    kind = "tabs"
    PART = "tabs"
    stretch = "both"
    min_wh = (3, 3)
    hint = "hint.tabs"

    PROPS = Widget.PROPS + (
        ("pages", "widgets", (), "[(title, [widgets]), …] — one entry per tab."),
        ("sel", "int", 0, "Index of the active page."),
        ("position", "enum:top|bottom|border", "top", "Frame line carrying the strip."),
        ("on_change", "callable", None, "on_change(index, app) after the page changed."),
    )

    def __init__(self, x, y, w, h, pages=None, sel=0, position="top",
                 on_change=None):
        super().__init__(x, y, max(2, w), max(2, h))
        self.pages = [(str(t), list(ws or ())) for t, ws in (pages or ())]
        self.sel = _clamp(int(sel), 0, max(0, len(self.pages) - 1))
        self.position = position
        self.on_change = on_change
        self._fit_pages(self.pages)

    # -- spec --------------------------------------------------------------
    # ``pages`` is not a flat widget list, so it gets its own encoding:
    #     "pages": [{"title": str, "widgets": [spec, …]}, …]
    def _spec_value(self, pname, ptype, value):
        if pname == "pages":
            return True, [{"title": t, "widgets": [w.to_spec() for w in ws]}
                          for t, ws in value]
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "pages":
            return [(p["title"],
                     [Widget.from_spec(w, actions) for w in p.get("widgets", ())])
                    for p in (value or ())]
        return super()._from_spec_value(pname, ptype, value, actions)

    # -- geometry ----------------------------------------------------------
    def placed(self, dx, dy):
        """Moved or resized by a layout: take every page's widgets along
        and size the ``fill`` layouts to the new content rect."""
        if dx or dy:
            for _title, ws in self.pages:
                for c in ws:
                    place(c, c.x + dx, c.y + dy, c.w, c.h)
        self._fit_pages(self.pages)

    def _fit_pages(self, pages):
        """Give every ``Flex`` / ``Grid`` with ``fill`` on ``pages`` the
        content rect. That is the one case where a page widget is not left
        at the coordinates it was built with: a layout that asked to fill
        fills the tab, not the screen."""
        x, y, w, h = self.content_rect()
        for _title, ws in pages:
            for c in ws:
                if isinstance(c, _Layout) and c.fill:
                    place(c, x, y, max(0, w), max(0, h))

    def strip_y(self):
        """Screen row the tab strip is drawn on."""
        return self.y + self.h - 1 if self.position == "bottom" else self.y

    def content_rect(self):
        """``(x, y, w, h)`` of the area inside the box, where the pages'
        widgets are expected to live."""
        return self.x + 1, self.y + 1, self.w - 2, self.h - 2

    def tab_spans(self):
        """``[(x0, x1, index, label)]`` for the tabs that fit, ``x1``
        exclusive. ``label`` already carries its one space of padding on each
        side and is clipped with '…' when only part of the last tab fits; a
        tab with no room left at all is dropped (and so are the ones after
        it), never drawn over the closing corner."""
        out = []
        cx = self.x + 1
        limit = self.x + self.w - 1          # the closing corner's column
        for i, (title, _ws) in enumerate(self.pages):
            sep = 1 if out else 0
            avail = limit - cx - sep
            if avail < 3:
                break
            label = " %s " % title
            if display_width(label) > avail:
                label = " %s " % Screen.fit(title, avail - 2, ellipsis=True)
            cx += sep
            width = display_width(label)
            out.append((cx, cx + width, i, label))
            cx += width
        return out

    # -- pages -------------------------------------------------------------
    def children(self):
        """The active page's widgets (``()`` when there are no pages)."""
        if not self.pages:
            return ()
        return tuple(self.pages[self.sel][1])

    def active(self):
        """``(title, [widgets])`` of the active page, or ``None``."""
        return self.pages[self.sel] if self.pages else None

    def select(self, i, app=None):
        """Switch to page ``i`` (wrapped). Fires ``on_change(i, app)`` and
        returns True only when the page actually changed."""
        if not self.pages:
            return False
        i = int(i) % len(self.pages)
        if i == self.sel:
            return False
        self.sel = i
        self.focus_i = 0
        self._mouse_child = None
        if self.on_change:
            self.on_change(i, app)
        return True

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        if self.pages:
            self._fit_pages((self.pages[self.sel],))
        p = self._part
        tbg = p(t, "bg")
        border = p(t, "borderFocus" if focused else "border")
        if focused:
            afg, abg = p(t, "focusFg"), p(t, "focusBg")
        else:
            afg, abg = p(t, "title"), tbg
        dim = p(t, "dim")
        scr.box(self.x, self.y, self.w, self.h, border, tbg)
        sy = self.strip_y()
        first = True
        for x0, x1, i, label in self.tab_spans():
            if not first:
                scr.put_border(x0 - 1, sy, "tt" if sy == self.y else "bt",
                               border, tbg)
            first = False
            active = (i == self.sel)
            if active:
                fg, bg, at = afg, abg, BOLD
            else:
                fg, bg, at = dim, tbg, 0
            scr.text(x0, sy, label, fg, bg, at, clip=x1 - x0, ellipsis=True)
        self.draw_children(scr, t, app, focused)

    # -- input -------------------------------------------------------------
    @widget_action("tabs.prev", keys=("LEFT", "CTRL_PGUP"), label="@act.tabs.prev",
                   enabled=_own_key)
    def act_prev(self, app):
        self.select(self.sel - 1, app)
        return len(self.pages) > 1

    @widget_action("tabs.next", keys=("RIGHT", "CTRL_PGDN"), label="@act.tabs.next",
                   enabled=_own_key)
    def act_next(self, app):
        self.select(self.sel + 1, app)
        return len(self.pages) > 1

    def on_key(self, key, app):
        if self._run_own(key, app):
            return True
        return self.forward_key(key, app)

    def on_click(self, app, lx, ly, btn=0):
        if self.y + ly == self.strip_y():
            self._mouse_child = None
            ax = self.x + lx
            for x0, x1, i, _label in self.tab_spans():
                if x0 <= ax < x1:
                    self.select(i, app)
                    return
            return
        super().on_click(app, lx, ly, btn)


# ---------------------------------------------------------------------------
@register
class Segmented(Widget):
    """One-row exclusive choice — the space-saving ``RadioGroup``.

        [ Single │ Multi │ SHC ]

    ``←``/``→`` (and a click on a segment) select; ``on_change(index, app)``
    fires only on a real change. ``w`` is computed from the options, so the
    widget occupies exactly one row and never needs a frame (``frame="none"``).
    """

    kind = "segmented"          # reuses app.HINTS["segmented"]
    PART = "segmented"

    PROPS = Widget.PROPS + (
        ("options", "list[str]", (), "Segment labels, left to right."),
        ("sel", "int", 0, "Index of the selected segment."),
        ("on_change", "callable", None, "on_change(index, app) after a change."),
    )

    def __init__(self, x, y, options=None, sel=0, on_change=None,
                 disabled=False):
        opts = [str(o) for o in (options or ())]
        super().__init__(x, y, Segmented.width_for(opts), 1,
                         disabled=disabled, frame="none")
        self.options = opts
        self.sel = _clamp(int(sel), 0, max(0, len(opts) - 1))
        self.on_change = on_change

    @staticmethod
    def width_for(options):
        """Total width of the control for ``options``: two bracket columns,
        one separator between neighbours, and each label padded by a space on
        each side."""
        if not options:
            return 2
        return 2 + sum(display_width(o) + 2 for o in options) + len(options) - 1

    def spans(self):
        """``[(x0, x1, index)]`` absolute half-open column spans, one per
        segment (padding included, separators excluded)."""
        out = []
        cx = self.x + 1
        for i, o in enumerate(self.options):
            if i:
                cx += 1                     # the '│' separator column
            width = display_width(o) + 2
            out.append((cx, cx + width, i))
            cx += width
        return out

    def select(self, i, app=None):
        if not self.options:
            return False
        i = int(i) % len(self.options)
        if i == self.sel:
            return False
        self.sel = i
        if self.on_change:
            self.on_change(i, app)
        return True

    def draw(self, scr, t, app, focused):
        p = self._part
        base = p(t, "bg")
        edge = p(t, "disabled" if self.disabled else ("borderFocus" if focused else "border"))
        scr.put(self.x, self.y, "[", edge, base)
        scr.put(self.x + self.w - 1, self.y, "]", edge, base)
        for x0, x1, i in self.spans():
            if i:
                scr.put(x0 - 1, self.y, BOX["single"]["v"], edge, base)
            if self.disabled:
                fg, bg, at = edge, base, 0
            elif i == self.sel:
                fg = p(t, "focusFg" if focused else "selFg")
                bg = p(t, "focusBg" if focused else "selBg")
                at = BOLD
            else:
                fg, bg, at = p(t, "dim"), base, 0
            scr.text(x0, self.y, " " + self.options[i] + " ", fg, bg, at,
                     clip=x1 - x0, ellipsis=True)

    def _can_pick(self, app=None):
        return not self.disabled and bool(self.options)

    @widget_action("choice.prev", keys=("LEFT",), label="@act.choice.prev",
                   enabled=lambda w, app: w._can_pick(app))
    def act_prev(self, app):
        self.select(self.sel - 1, app)

    @widget_action("choice.next", keys=("RIGHT",), label="@act.choice.next",
                   enabled=lambda w, app: w._can_pick(app))
    def act_next(self, app):
        self.select(self.sel + 1, app)

    @widget_action("choice.first", keys=("HOME",), label="@act.choice.first",
                   enabled=lambda w, app: w._can_pick(app))
    def act_first(self, app):
        self.select(0, app)

    @widget_action("choice.last", keys=("END",), label="@act.choice.last",
                   enabled=lambda w, app: w._can_pick(app))
    def act_last(self, app):
        self.select(len(self.options) - 1, app)

    def on_key(self, key, app):
        return self.run_key_action(key, app)

    def on_click(self, app, lx, ly, btn=0):
        if self.disabled:
            return
        ax = self.x + lx
        for x0, x1, i in self.spans():
            if x0 <= ax < x1:
                self.select(i, app)
                return

    def on_wheel(self, d, app):
        if self.disabled or not self.options:
            return False
        self.select(self.sel + (1 if d > 0 else -1), app)
        return True


# ---------------------------------------------------------------------------
@register
class Collapsible(_Container):
    """Foldable section: a one-row header plus a body of child widgets.

        ▾ Advanced options          (open)
        ▸ Advanced options          (closed)

    ``Enter``/``Space`` (or a click on the header) toggle; ``→`` opens and
    ``←`` closes. The body's widgets are only drawn, hit-tested and reachable
    by the focus ring while open — ``children()`` returns ``()`` when closed,
    which is exactly what ``App._focus_ring()`` needs to keep them out of the
    Tab cycle.

    The children keep absolute coordinates (build them one row below the
    header); ``h`` is maintained for you: 1 while closed, and while open the
    header plus everything the body covers, so the app's hit-test finds the
    section where it is drawn.

    The constructor argument is ``children``; the widgets are stored as
    ``.body`` because ``children`` is the container hook's name.
    """

    kind = "collapsible"
    stretch = "w"
    hint = "hint.collapsible"

    PROPS = Widget.PROPS + (
        ("title", "str", "", "Header caption."),
        ("children", "widgets", (), "Body widgets, shown while open."),
        ("open", "bool", False, "Start unfolded."),
        ("on_toggle", "callable", None, "on_toggle(open, app) after a fold change."),
    )
    # ``children`` is the container hook's name, so the widgets live in .body.
    PROP_ATTRS = {"children": "body"}

    def __init__(self, x, y, w, title="", children=None, open=False,
                 on_toggle=None):
        super().__init__(x, y, max(1, w), 1, frame="none")
        self.title = str(title)
        self.body = list(children or ())
        self.open = bool(open)
        self.on_toggle = on_toggle
        self._relayout()

    # -- geometry ----------------------------------------------------------
    def body_height(self):
        """Rows the body covers below the header (0 when it is empty)."""
        rows = [w.y + w.h for w in _shown(self.body)]
        return max(0, max(rows) - (self.y + 1)) if rows else 0

    def _relayout(self):
        self._fit_body()
        self.h = 1 + (self.body_height() if self.open else 0)

    def _fit_body(self):
        """A ``Flex`` / ``Grid`` with ``fill`` in the body sits right under
        the header at the section's width and the height that width needs."""
        for c in self.body:
            if isinstance(c, _Layout) and c.fill:
                place(c, self.x, self.y + 1, self.w, c.height_for(self.w))

    def natural(self):
        """The size the section needs now: its width, and the header plus
        the open body."""
        self._relayout()
        return self.w, self.h

    def height_for(self, width):
        """Rows the section needs at ``width``: 1 closed; open, the header
        plus the body (a ``fill`` layout in it is measured at that width)."""
        if not self.open:
            return 1
        rows = [c.height_for(width) if isinstance(c, _Layout) and c.fill
                else c.y + c.h - (self.y + 1) for c in _shown(self.body)]
        return 1 + max([0] + rows)

    def placed(self, dx, dy):
        """Moved by a layout: take the body along (open or not). The
        height stays the section's own, whatever the layout asked for."""
        if dx or dy:
            for c in self.body:
                place(c, c.x + dx, c.y + dy, c.w, c.h)
        self._relayout()

    # -- state -------------------------------------------------------------
    def children(self):
        """The body widgets while open, ``()`` while closed."""
        return tuple(self.body) if self.open else ()

    def set_open(self, flag, app=None):
        flag = bool(flag)
        if flag == self.open:
            return False
        self.open = flag
        self.focus_i = 0
        self._mouse_child = None
        self._relayout()
        if self.on_toggle:
            self.on_toggle(self.open, app)
        return True

    def toggle(self, app=None):
        return self.set_open(not self.open, app)

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self._relayout()
        fg = "btnFocusFg" if focused else "title"
        bg = "btnFocusBg" if focused else "winBg"
        if self.disabled:
            fg, bg = "disabled", "winBg"
        scr.fill(self.x, self.y, self.w, 1, " ", fg, bg, 0)
        head = ("▾ " if self.open else "▸ ") + self.title
        scr.text(self.x, self.y, head, fg, bg, BOLD, clip=self.w, ellipsis=True)
        if self.open:
            self.draw_children(scr, t, app, focused)

    # -- input -------------------------------------------------------------
    @widget_action("tree.toggle", keys=("ENTER", " "), label="@act.tree.toggle",
                   enabled=lambda w, app: not w.disabled and _own_key(w, app))
    def act_toggle(self, app):
        self.toggle(app)

    @widget_action("tree.expand", keys=("RIGHT",), label="@act.tree.expand",
                   enabled=lambda w, app: not (w.disabled or w.open) and _own_key(w, app))
    def act_expand(self, app):
        self.set_open(True, app)

    @widget_action("tree.collapse", keys=("LEFT",), label="@act.tree.collapse",
                   enabled=lambda w, app: not w.disabled and w.open and _own_key(w, app))
    def act_collapse(self, app):
        self.set_open(False, app)

    def on_key(self, key, app):
        if self._run_own(key, app):
            return True
        if self.disabled:
            return False
        return self.forward_key(key, app)

    def on_click(self, app, lx, ly, btn=0):
        if self.disabled:
            return
        if ly == 0:
            self._mouse_child = None
            self.toggle(app)
            return
        super().on_click(app, lx, ly, btn)


# ---------------------------------------------------------------------------
@register
class SplitPane(_Container):
    """Two child widgets either side of a draggable divider.

    ``orientation="h"`` lays the children out **horizontally** (side by side,
    the divider is a column); ``"v"`` stacks them (the divider is a row).
    ``ratio`` (0..1) is the divider's position along that axis and is clamped
    on every layout pass so neither side drops below ``min_size`` cells —
    an int applies to both sides, a ``(first, second)`` pair gives one each,
    ``None`` means 1.

    The children's rects are *assigned* by ``layout()`` — this is the one
    container here that positions what it owns, since resizing is the point.

    Shared border: when both children are boxed (``frame == "box"``) they are
    laid out overlapping by one cell, so their borders land in the same
    column/row; after both have drawn, that line is re-stamped with
    ``Screen.put_border(join=True)``, which merges the two glyph sets and
    turns the shared ends into ``┬``/``┴`` (or ``├``/``┤`` when stacked)
    instead of one child clobbering the other. When either child is not boxed
    the panes are laid out with a one-cell gap and the divider is drawn as a
    plain line instead.

    The pane itself is not a focus stop (``focus_self = False``): the focus
    ring shows only the two children. Resize with the mouse.
    """

    kind = "splitpane"
    stretch = "both"
    hint = "hint.splitpane"
    focus_self = False
    # the divider cell is worked out by layout() itself
    _layout_ignore = _Container._layout_ignore | {"_div", "_resizing"}

    PROPS = Widget.PROPS + (
        ("orientation", "enum:h|v", "h", "h = side by side, v = stacked."),
        ("ratio", "int", 0.5, "Divider position along the split axis, 0..1."),
        ("first", "widgets", None, "Left / top child."),
        ("second", "widgets", None, "Right / bottom child."),
        ("min_size", "int", None, "Cells each side keeps; int or (first, second)."),
    )

    def __init__(self, x, y, w, h, orientation="h", ratio=0.5, first=None,
                 second=None, min_size=None):
        super().__init__(x, y, max(3, w), max(3, h))
        self.orientation = "v" if str(orientation).startswith("v") else "h"
        self.ratio = float(ratio)
        self.first = first
        self.second = second
        self.min_size = min_size
        self._div = 0
        self._resizing = False
        self.layout()

    # -- geometry ----------------------------------------------------------
    def children(self):
        return tuple(c for c in (self.first, self.second) if c is not None)

    def mins(self):
        """``(first, second)`` minimum sizes in cells."""
        m = self.min_size
        if m is None:
            return 1, 1
        if isinstance(m, (tuple, list)):
            a = int(m[0]) if len(m) > 0 and m[0] is not None else 1
            b = int(m[1]) if len(m) > 1 and m[1] is not None else 1
            return max(1, a), max(1, b)
        return max(1, int(m)), max(1, int(m))

    def span(self):
        """Cells along the split axis."""
        return self.w if self.orientation == "h" else self.h

    def joined(self):
        """True when both children are boxed and can share one border line."""
        return (self.first is not None and self.second is not None
                and self.first.frame == "box" and self.second.frame == "box")

    def divider(self):
        """Offset of the divider cell from the widget's origin, clamped to
        ``min_size`` on both sides."""
        span = self.span()
        lo, hi = self.mins()
        d = int(round((span - 1) * _clamp(self.ratio, 0.0, 1.0)))
        low, high = lo, span - 1 - hi
        if low > high:                       # too small for both minimums
            return _clamp((span - 1) // 2, 0, max(0, span - 1))
        return _clamp(d, low, high)

    def set_ratio(self, ratio):
        """Set ``ratio`` (clamped to 0..1) and re-lay out. The stored value is
        snapped to the divider cell that survived the ``min_size`` clamp, so
        dragging past a minimum does not bank an out-of-range ratio."""
        self.ratio = _clamp(float(ratio), 0.0, 1.0)
        self.layout()
        span = self.span()
        if span > 1:
            self.ratio = self._div / float(span - 1)
        return self.ratio

    def layout(self):
        """Assign ``x/y/w/h`` to both children for the current ratio."""
        d = self._div = self.divider()
        join = self.joined()
        if self.orientation == "h":
            a_w = d + 1 if join else d
            b_x = self.x + d if join else self.x + d + 1
            b_w = self.w - d if join else self.w - d - 1
            if self.first is not None:
                place(self.first, self.x, self.y, max(0, a_w), self.h)
            if self.second is not None:
                place(self.second, b_x, self.y, max(0, b_w), self.h)
        else:
            a_h = d + 1 if join else d
            b_y = self.y + d if join else self.y + d + 1
            b_h = self.h - d if join else self.h - d - 1
            if self.first is not None:
                place(self.first, self.x, self.y, self.w, max(0, a_h))
            if self.second is not None:
                place(self.second, self.x, b_y, self.w, max(0, b_h))
        return d

    def placed(self, dx, dy):
        """Moved or resized by a layout: lay the two children out again."""
        self.layout()

    @property
    def min_wh(self):
        """Along the split axis: both panes at their ``min_size`` (three
        cells at least, the least a boxed pane can draw in) and the divider
        between them."""
        a, b = self.mins()
        along = max(3, a) + max(3, b) + 1
        return (along, 3) if self.orientation == "h" else (3, along)

    def divider_cells(self):
        """``[(x, y)]`` of the divider line, in draw order."""
        d = self._div
        if self.orientation == "h":
            return [(self.x + d, self.y + j) for j in range(self.h)]
        return [(self.x + i, self.y + d) for i in range(self.w)]

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self.layout()
        area = (self.x, self.y, self.w, self.h)
        kids = _shown(self.children())
        side = self.orientation == "h" and self.joined()
        # Joined panes overlap on the divider line and the one drawn last
        # owns it: side by side that is the first pane (its scrollbar sits
        # on that column), stacked the second (its title sits on that row).
        for ch in (reversed(kids) if side else kids):
            _paint_clipped(scr, ch, t, app,
                           self._child_focused(app, ch, focused), area)
        role = "borderFocus" if self._resizing else "border"
        cells = self.divider_cells()
        if not self.joined():
            glyph = BOX["single"]["v" if self.orientation == "h" else "h"]
            for cx, cy in cells:
                scr.put(cx, cy, glyph, role, "winBg")
            return
        # Both boxed: the shared line shows the border of the pane drawn
        # last. Merge the other pane's corners in so the ends become tees.
        if self.orientation == "h":
            ends = {0: "tl", len(cells) - 1: "bl"}      # the second pane's
        else:
            ends = {0: "bl", len(cells) - 1: "br"}      # the first pane's
        _stamp_shared(scr, cells, ends, role)

    # -- input -------------------------------------------------------------
    def on_divider(self, lx, ly):
        return (lx == self._div) if self.orientation == "h" else (ly == self._div)

    def on_click(self, app, lx, ly, btn=0):
        if self.on_divider(lx, ly):
            self._resizing = True
            self._mouse_child = None
            return
        self._resizing = False
        super().on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        if self._resizing:
            span = self.span()
            if span > 1:
                self.set_ratio((lx if self.orientation == "h" else ly) / float(span - 1))
            return
        super().on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        if self._resizing:
            self._resizing = False
            return
        super().on_release(app, lx, ly)


# ---------------------------------------------------------------------------
@register
class Rule(Widget):
    """Standalone divider.

    ``orientation="h"`` (the default) is one row of ``Screen.rule`` — a plain
    line, or a captioned one when ``title`` is given::

        ─ Activity ─────────────

    ``orientation="v"`` is a one-column ``│`` line. It takes **no** title:
    there is no unawkward way to set text sideways in a character cell, and
    inventing one (rotated glyphs, a one-letter break) would be worse than
    leaving it out — put a ``Label`` beside it instead. ``title`` is simply
    ignored in that mode.

    ``w`` is the divider's **length** in both orientations: a horizontal rule
    is ``w`` columns on one row, a vertical rule is one column over ``w``
    rows (so ``self.w`` is 1 and ``self.h`` is the length there).
    """

    kind = "rule"
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("title", "str", None, "Caption (horizontal only; ignored when vertical)."),
        ("orientation", "enum:h|v", "h", "h = one row of w columns, v = one column of w rows."),
        ("align", "enum:left|center|right", "left", "Caption placement on a horizontal rule."),
    )

    def __init__(self, x, y, w, title=None, orientation="h", align="left"):
        vertical = str(orientation).startswith("v")
        length = max(0, int(w))
        super().__init__(x, y, 1 if vertical else length,
                         length if vertical else 1, focusable=False,
                         frame="none")
        self.orientation = "v" if vertical else "h"
        self.title = title
        self.align = align

    def length(self):
        return self.h if self.orientation == "v" else self.w

    @property
    def stretch(self):
        """A rule grows along its length only."""
        return "h" if self.orientation == "v" else "w"

    def _spec_value(self, pname, ptype, value):
        # The constructor's ``w`` is the rule's *length* in both orientations,
        # but a vertical rule stores that length in ``h`` (and w = 1), so the
        # raw attribute would not rebuild the same rule.
        if pname == "w":
            return True, self.length()
        return super()._spec_value(pname, ptype, value)

    def draw(self, scr, t, app, focused):
        if self.orientation == "v":
            scr.vline(self.x, self.y, self.h, BOX["single"]["v"], "border", "winBg")
            return
        scr.rule(self.x, self.y, self.w, self.title, "border", "winBg",
                 "single", "title", self.align)


# ---------------------------------------------------------------------------
@register
class ScrollView(_Container):
    """Boxed viewport that scrolls vertically over a taller set of children.

    Unlike the other containers, the children live in **content
    coordinates**: ``(0, 0)`` is the top-left cell inside the frame, whatever
    ``scroll_y`` says, and a child may sit far below the visible rows. The
    content is ``w - 2`` columns wide and ``content_height()`` rows tall (the
    bottom edge of the lowest child). On every draw the children paint into
    a scratch ``Screen`` of that size and the ``h - 2`` rows from ``scroll_y``
    are copied into the real screen; a scrollbar sits on the right frame
    column.

    Scrolling: the wheel (three rows), ``PgUp``/``PgDn`` when the view itself
    gets keys, the scrollbar (click to page, drag the thumb), and
    ``scroll_to(child)`` / the automatic chase that keeps the host's focused
    child visible when Tab moves the focus into it. Mouse events are routed
    to the child under the pointer with ``scroll_y`` taken into account.

    The view is not a focus stop (``focus_self = False``); its children are
    spliced into the host's ring like those of every container. The
    constructor argument is ``children``; the widgets are stored as ``.body``
    because ``children`` is the container hook's name.
    """

    kind = "scrollview"
    stretch = "both"
    min_wh = (3, 3)
    focus_self = False
    # scrolling moves nothing a layout placed
    _layout_ignore = _Container._layout_ignore | {"top", "_scratch"}

    PROPS = Widget.PROPS + (
        ("children", "widgets", (), "Child widgets, in content coordinates."),
        ("scroll_y", "int", 0, "First content row shown."),
    )
    PROP_ATTRS = {"children": "body"}

    def __init__(self, x, y, w, h, children=None, scroll_y=0):
        super().__init__(x, y, max(3, w), max(3, h))
        self.body = list(children or ())
        self.top = max(0, int(scroll_y))
        self._scratch = None
        self._fit_fill()

    def _fit_fill(self):
        """A ``Flex`` / ``Grid`` with ``fill`` in the body takes the whole
        content width and the height it needs at that width, the viewport's
        at least: it scrolls when it is taller and fills the view when it
        is not."""
        cols, rows = self.viewport()
        for c in self.body:
            if isinstance(c, _Layout) and c.fill:
                place(c, 0, 0, cols, max(rows, c.height_for(cols)))

    def placed(self, dx, dy):
        """Resized by a layout: the children stay in content coordinates,
        a ``fill`` layout among them takes the new width."""
        self._fit_fill()

    # -- geometry ----------------------------------------------------------
    @property
    def scroll_y(self):
        return self.top

    @scroll_y.setter
    def scroll_y(self, v):
        self.top = max(0, int(v))

    def viewport(self):
        """``(cols, rows)`` of the visible content window."""
        return max(1, self.w - 2), max(1, self.h - 2)

    def content_height(self):
        """Rows the content spans: the lowest child's bottom edge, at least
        the viewport height."""
        rows = [c.y + c.h for c in _shown(self.body)]
        return max(self.viewport()[1], max(rows) if rows else 0)

    def max_scroll(self):
        return max(0, self.content_height() - self.viewport()[1])

    def _clamp_scroll(self):
        self.top = _clamp(self.top, 0, self.max_scroll())

    def scroll_to(self, child):
        """Move ``scroll_y`` the least amount that shows all of ``child``
        (or its top rows, when it is taller than the viewport)."""
        rows = self.viewport()[1]
        if child.y < self.top:
            self.top = child.y
        elif child.y + child.h > self.top + rows:
            self.top = child.y + child.h - rows
            if child.y < self.top:
                self.top = child.y
        self._clamp_scroll()

    def children(self):
        return tuple(self.body)

    # -- mouse routing in content coordinates ------------------------------
    def child_at(self, lx, ly):
        return _hit(self.children(), lx - 1, ly - 1 + self.top)

    def _to_child(self, ch, lx, ly):
        return lx - 1 - ch.x, ly - 1 + self.top - ch.y

    def _on_frame(self, lx, ly):
        return lx <= 0 or lx >= self.w - 1 or ly <= 0 or ly >= self.h - 1

    def on_click(self, app, lx, ly, btn=0):
        if self.scroll_click(lx, ly, self.content_height(), self.viewport()[1]):
            self._mouse_child = None
            return
        if self._on_frame(lx, ly):
            self._mouse_child = None
            return
        super().on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        if self.scroll_drag(lx, ly, self.content_height(), self.viewport()[1]):
            return
        super().on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        self._sb_drag = None
        super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        """The wheel scrolls the view, never a child."""
        self.top = _clamp(self.top + 3 * d, 0, self.max_scroll())
        return True

    @widget_action("scroll.page_down", keys=("PGDN",), label="@act.scroll.page_down",
                   enabled=_own_key)
    def act_page_down(self, app):
        self.top = _clamp(self.top + self.viewport()[1], 0, self.max_scroll())

    @widget_action("scroll.page_up", keys=("PGUP",), label="@act.scroll.page_up",
                   enabled=_own_key)
    def act_page_up(self, app):
        self.top = _clamp(self.top - self.viewport()[1], 0, self.max_scroll())

    def on_key(self, key, app):
        if self._run_own(key, app):
            return True
        return self.forward_key(key, app)

    # -- drawing -----------------------------------------------------------
    def _scratch_screen(self, cols, rows):
        sc = self._scratch
        if sc is None or sc.cols != cols or sc.rows != rows:
            sc = self._scratch = Screen(cols, rows)
        return sc

    def draw(self, scr, t, app, focused):
        border = "borderFocus" if focused else "border"
        self._fit_fill()
        cols, rows = self.viewport()
        ch = self.content_height()
        # Chase the host's focused child before clamping, so a Tab into a
        # child below the fold scrolls it into view.
        f = _host_focus(app)
        if f is not None and _inside(self.body, f):
            self.scroll_to(f)           # also when it sits in a nested layout
        self._clamp_scroll()
        scr.box(self.x, self.y, self.w, self.h, border, "winBg")
        sc = self._scratch_screen(cols, ch)
        sc.fill(0, 0, cols, ch, " ", "text", "winBg")
        if hasattr(scr, "cursor"):
            sc.cursor = None            # let the children park it on the scratch
        self.draw_children(sc, t, app, focused)
        # Blit rows top .. top + rows - 1 of the scratch into the viewport.
        x0, y0 = self.x + 1, self.y + 1
        cx0 = max(0, -x0)
        cx1 = min(cols, scr.cols - x0)
        if cx1 > cx0:
            blind = scr._blind
            for r in range(rows):
                yy = y0 + r
                if not 0 <= yy < scr.rows:
                    continue
                sb = (self.top + r) * cols
                db = yy * scr.cols + x0
                a, b = sb + cx0, sb + cx1
                da, db_ = db + cx0, db + cx1
                for src, dst in ((sc.ch, scr.ch), (sc.fg, scr.fg),
                                 (sc.bg, scr.bg), (sc.at, scr.at)):
                    want = src[a:b]
                    if dst[da:db_] != want:
                        dst[da:db_] = want
                        if not blind:
                            scr._dirty[da:db_] = b"\x01" * (db_ - da)
        cur = sc.cursor if hasattr(scr, "cursor") else None
        if cur:
            cxx, cyy = cur
            if self.top <= cyy < self.top + rows and 0 <= cxx < cols:
                scr.cursor = (x0 + cxx, y0 + cyy - self.top)
        draw_scrollbar(scr, self.x + self.w - 1, self.y, self.h, ch, rows,
                       self.top, focused, t=t)


# ---------------------------------------------------------------------------
def _can_stretch(w, axis):
    """May a layout resize ``w`` along ``axis`` ("w" or "h")?"""
    s = getattr(w, "stretch", "none")
    return s == "both" or s == axis


def _merge_corner(scr, x, y, glyph):
    """Merge a neighbour's corner (a ``BOX`` key) into the border cell at
    ``(x, y)``, keeping that cell's colours. A cell that holds no border
    glyph — a scrollbar arrow, a caption — is left alone."""
    if scr._in(x, y) and Screen.border_dirs(scr.ch[scr._i(x, y)]) is not None:
        scr.put_border(x, y, glyph, None, None, join=True)


def _min_of(w, axis):
    """The least ``w`` may measure along ``axis`` (its ``min_wh``)."""
    mw, mh = getattr(w, "min_wh", (1, 1))
    return max(1, mw if axis == "w" else mh)


def _fit_axis(w, axis, natural, room, align):
    """``(size, offset, fits)`` for ``w`` along one axis of a slot ``room``
    cells long. A widget that may be resized there fills the slot when
    ``align`` is "stretch" and otherwise keeps its natural size (less when
    the slot is smaller); one that may not keeps its natural size and
    ``fits`` only if the slot can hold it."""
    if _can_stretch(w, axis):
        size = room if align == "stretch" else min(natural, room)
        fits = True
    else:
        size = natural
        fits = natural <= room
    if align == "center":
        off = (room - size) // 2
    elif align == "end":
        off = room - size
    else:
        off = 0
    return size, off, fits


def _tile(total, tokens, nats, gap, mins, joined):
    """``(sizes, starts)`` of the tracks along ``total`` cells; ``starts``
    are offsets from the first cell.

    Apart, the tracks sit ``gap`` cells from each other. Joined, each box
    shares its last line with the next one's first: the tracks tile
    ``total - 1`` cells edge to edge and every box is its track plus the
    one closing line. So a fixed size, a natural size and a minimum all
    still mean the whole box, borders included, and a box that got no room
    is 0, not a stray line."""
    if not joined:
        sizes = distribute(total, tokens, nats, gap, mins)
        return sizes, offsets(sizes, gap)
    toks = [max(0, t - 1) if isinstance(t, int) and not isinstance(t, bool)
            else t for t in tokens]
    cells = distribute(max(0, total - 1), toks, [max(0, n - 1) for n in nats],
                       0, [max(0, m - 1) for m in mins])
    return [c + 1 if c else 0 for c in cells], offsets(cells)


class _Layout(_Container):
    """What ``Flex`` and ``Grid`` share: a child list kept as ``.body``, the
    natural size each child came in with, the inner rect, ``fill``, ``join``
    and the bookkeeping of who the last ``layout()`` found room for."""

    stretch = "both"
    focus_self = False
    # ``children`` is the container hook's name, so the widgets live in .body.
    PROP_ATTRS = {"children": "body"}

    #: Keep the result of ``layout()`` and lay out again only when something
    #: it reads may have changed (see ``_layout_fresh``). False, on the
    #: class or on one instance: lay out on every draw, as before.
    layout_cache = True
    _lc = None                  # what the last layout() was computed for
    # results of layout(), read by draw and by children(), not by a layout
    _layout_ignore = _Container._layout_ignore | {"_kids", "_joined_now", "_order", "_pairs"}

    def _layout_extra(self):
        """A snapshot of the lists ``layout()`` reads besides the child
        list (track sizes, cells), so that one edited in place is seen."""
        return None

    def _layout_done(self, epoch):
        """Remember what the layout just computed was computed for. Called
        at the end of ``layout()`` with the layout epoch read at its start:
        a layout that moved a child (its own writes move the epoch) is
        thereby stale at once and runs again on the next draw, so a layout
        is only ever skipped after one that changed nothing."""
        pad = self.pad
        object.__setattr__(self, "_lc", (
            epoch, i18n.lang, self.x, self.y, self.w, self.h,
            list(self.body), self._layout_extra(),
            tuple(pad) if pad.__class__ is list else pad))

    def _layout_fresh(self):
        """``layout()``, unless the last one still holds.

        It holds while all of these are what they were when it started:
        the layout epoch (``widgets._layouts``: it moves when an attribute
        a layout can read is assigned a new value on any widget, on a
        resize, on a theme change and on ``Widget.layout_changed()``), the
        language, this container's rect, the widgets in ``body`` and their
        order, the track lists (``sizes``; ``rows``, ``columns``,
        ``cells``) and the padding. The last layout then changed nothing
        and the next one would change nothing either: every child has the
        rect it would be given, so nothing is computed and nothing is placed.

        ``body``, the track lists and a ``pad`` list are compared with a
        copy, so this layout sees one of them edited in place on its next
        draw. The
        children are compared by identity (the same objects in the same
        order), never with ``==``: a widget class may define ``__eq__``,
        and another widget that compares equal still has to be placed. A
        layout
        *around* it, which measured it before, sees that a frame later;
        ``add`` / ``remove`` / ``clear`` and ``layout_changed()`` tell all
        of them at once.

        A call of ``layout()`` itself always computes."""
        lc = self._lc
        if (lc is not None and self.layout_cache
                and lc[0] == _widgets._layouts and lc[1] == i18n.lang
                and lc[2] == self.x and lc[3] == self.y
                and lc[4] == self.w and lc[5] == self.h):
            was, body, pad = lc[6], self.body, self.pad
            if (len(was) == len(body) and all(map(_is, was, body))
                    and lc[7] == self._layout_extra()
                    and lc[8] == (tuple(pad) if pad.__class__ is list else pad)):
                return
            # One of our lists was edited in place and nobody said so
            # (``layout_changed()``): what the layouts around us measured
            # of us is stale as well. They have drawn already; they lay
            # out again on the next frame.
            _widgets.layouts_changed()
        self.layout()

    def _setup(self, pad, fill, join, title):
        pad4(pad)                           # refuse a bad one here, not in draw
        self.pad = list(pad) if isinstance(pad, tuple) else pad
        self.fill, self.join = bool(fill), bool(join)
        self.title = title
        self.body = []
        self._nat = {}                      # id(child) -> (w, h) when it came in
        self._kids = ()                     # who the last layout() let in
        self._joined_now = False
        self._placed = False                # a parent layout gave us our rect

    def children(self):
        """The children the last ``layout()`` found room for."""
        return self._kids

    def _natural(self, c):
        """The size child ``c`` asks for: what a layout or a section says it
        needs (``natural()``), else the size it had when it came in."""
        own = getattr(type(c), "natural", None)
        if own is not None:
            return own(c)
        nat = self._nat.get(id(c))
        if nat is None:                     # appended to .body directly
            nat = self._nat[id(c)] = (c.w, c.h)
        return nat

    def _with_chrome(self, w, h):
        """Content size ``(w, h)`` plus the padding and the frame."""
        top, right, bottom, left = pad4(self.pad)
        fx, fy = {"box": (2, 2), "rule": (0, 1)}.get(self.frame, (0, 0))
        return w + left + right + fx, h + top + bottom + fy

    def height_for(self, width):
        """Rows this layout needs when it is ``width`` columns wide. The
        same at every width, except for a wrapping ``Flex``."""
        return self.natural()[1]

    def inner_rect(self):
        """``(x, y, w, h)`` the children are laid out in: the widget's rect
        less its frame and its padding."""
        dx, dy, cw, ch = self.frame_inset()
        top, right, bottom, left = pad4(self.pad)
        return (self.x + dx + left, self.y + dy + top,
                max(0, cw - left - right), max(0, ch - top - bottom))

    def joined(self):
        """True when ``join`` is on and can apply: two or more shown
        children, every one of them boxed."""
        return self._can_join([c for c in self.body if not c.hidden])

    def _can_join(self, kids):
        return (self.join and len(kids) > 1 and not getattr(self, "wrap", False)
                and all(getattr(c, "frame", None) == "box" for c in kids))

    def placed(self, dx, dy):
        """A parent layout assigned our rect: lay the children out in it.
        From here on ``fill`` is the parent's business, not ours."""
        self._placed = True
        self._layout_fresh()

    def _take_page(self, app, scr):
        """``fill``: adopt the page rect, unless a parent placed us."""
        if self.fill and not self._placed:
            page = getattr(app, "page_rect", None)
            rect = page() if callable(page) else (0, 0, scr.cols, scr.rows)
            self.x, self.y, self.w, self.h = rect

    def on_key(self, key, app):
        return self.forward_key(key, app)


_ORIENT = {"h": "h", "row": "h", "v": "v", "col": "v", "column": "v"}


@register
class Flex(_Layout):
    """Children laid out in a row (``orientation="h"``) or a column (``"v"``).

        Flex(children=[Label(0, 0, "Name"), TextInput(0, 0), Button(0, 0, "Go")],
             gap=1, fill=True)

    The container assigns every child its rect, on construction and again
    on each draw that finds something the layout reads changed, so a resize
    or a changed size needs no call. Children are built with any
    coordinates; only their size at that moment matters (it is their
    *natural* size).

    A draw lays out again when the layout's rect, its children or their
    order, a track, the language or the theme changed, or when an attribute
    a layout can read was assigned on any widget. Data changed in place (a
    list appended to) is not seen: call ``layout_changed()`` on the widget
    it belongs to. ``layout_cache = False`` (on ``Flex``, ``Grid`` or one
    instance) lays out on every draw.

    ``sizes`` gives one track per child along the main axis:

    ==========  ==========================================================
    ``12``      that many cells
    ``"auto"``  the child's natural size
    ``"2fr"``   a share of what the others leave, by weight
    ``None``    (or no entry) ``"1fr"`` for a child that may be resized
                along the main axis, ``"auto"`` for one that may not
    ==========  ==========================================================

    Whether a child may be resized is its class's ``stretch``. A child that
    may not (a ``Button``, a ``Label``) is only moved: it sits at the start
    of its track at its natural size, and is left out for as long as the
    track or the container is too small to hold it. A child whose track
    shrank to nothing is left out too. Left out means not drawn, not
    clickable and not in the focus ring; ``children()`` lists who is in.

    ``align`` places children across the main axis: ``"stretch"`` (the
    default) fills the container where the child allows it, ``"start"``,
    ``"center"`` and ``"end"`` keep the natural size. ``justify`` places
    the tracks along the main axis when none of them grows: ``"start"``,
    ``"center"``, ``"end"`` or ``"between"``. ``gap`` is the space between
    tracks, ``pad`` the space inside the edge (an int, ``(vertical,
    horizontal)`` or all four sides clockwise from the top), ``mins`` the
    least an ``fr`` track may get (one int or a list).

    ``frame="box"`` / ``"rule"`` with ``title`` draws chrome around the
    children; the default ``"none"`` paints nothing of its own, so whatever
    lies under the gaps shows through.

    ``fill=True`` makes a top-level Flex take ``App.page_rect()`` on every
    draw (the whole screen on a host without it). Inside another layout the
    parent's rect wins.

    ``join=True`` lets boxed neighbours share a border line instead of
    sitting side by side: they overlap by one cell and the corners merge
    into tees. It needs every shown child to draw a box on the edge of its
    rect (``frame == "box"``); otherwise it is ignored and ``gap`` applies.
    In a row the shared column shows the left child's border, so a
    scrollbar there stays visible and clickable; in a column the shared row
    shows the lower child's, so its title stays.

    The Flex is not a focus stop: its children take its place in the ring,
    in order. A nested layout has no natural size of its own; give it an
    ``fr`` or a fixed track (the default does). The Flex paints its
    children itself on every frame: the app's draw cache replays top-level
    widgets only.
    """

    kind = "flex"
    PART = "panel"

    PROPS = Widget.PROPS + (
        ("orientation", "enum:h|v", "h", "h = a row, v = a column."),
        ("children", "widgets", (), "Child widgets, in layout order."),
        ("sizes", "list[str]", None, "Per child: cells, 'auto', 'Nfr' or null."),
        ("gap", "int", 0, "Cells between neighbours."),
        ("pad", "list[str]", 0, "Inner padding: int, [v, h] or [top, right, bottom, left]."),
        ("align", "enum:stretch|start|center|end", "stretch", "Placement across the main axis."),
        ("justify", "enum:start|center|end|between", "start", "Placement along it when nothing grows."),
        ("fill", "bool", False, "Take the page rect on every draw."),
        ("join", "bool", False, "Boxed neighbours share one border line."),
        ("title", "str", None, "Caption, when frame is box or rule."),
        ("mins", "list[str]", None, "Least size of an fr track: int or one per child."),
        ("wrap", "bool", False, "Children that do not fit continue on a new line."),
    )

    def __init__(self, x=0, y=0, w=0, h=0, orientation="h", children=None,
                 sizes=None, gap=0, pad=0, align="stretch", justify="start",
                 fill=False, join=False, title=None, frame="none", mins=None,
                 wrap=False):
        super().__init__(x, y, w, h, frame=frame)
        self.orientation = _ORIENT.get(str(orientation).lower(), "h")
        self.gap = max(0, int(gap))
        self.wrap = bool(wrap)
        self._setup(pad, fill, join, title)
        self.align, self.justify = align, justify
        self.mins = mins
        self.sizes = []
        sizes = list(sizes or ())
        for i, c in enumerate(children or ()):
            self._adopt(c, sizes[i] if i < len(sizes) else None)
        self.layout()

    # -- children ----------------------------------------------------------
    def _adopt(self, widget, size):
        if size is not None:
            parse_token(size)               # ValueError for a bad one
        self.body.append(widget)
        self.sizes.append(size)
        self._nat[id(widget)] = (widget.w, widget.h)

    def add(self, widget, size=None):
        """Append ``widget`` with the track ``size`` and lay out again."""
        self._adopt(widget, size)
        self.layout_changed()
        self.layout()
        return widget

    def remove(self, widget):
        """Take ``widget`` out (no error when it is not here)."""
        for i, c in enumerate(self.body):
            if c is widget:
                del self.body[i]
                if i < len(self.sizes):
                    del self.sizes[i]
                self._nat.pop(id(widget), None)
                break
        if self._mouse_child is widget:
            self._mouse_child = None
        self.layout_changed()
        self.layout()

    def clear(self):
        self.body, self.sizes, self._nat = [], [], {}
        self._mouse_child = None
        self.layout_changed()
        self.layout()

    def _layout_extra(self):
        return tuple(self.sizes)

    def _min(self, i):
        m = self.mins
        if isinstance(m, (list, tuple)):
            return m[i] if i < len(m) and m[i] else 0
        return m or 0

    # -- geometry ----------------------------------------------------------
    def natural(self):
        """``(w, h)`` the children need: along the main axis their natural
        sizes (a fixed track counts as its size) and the gaps, across it
        the largest; plus padding and frame. Independent of the rect the
        layout has now. For a wrapping Flex this is the single-line size;
        ``height_for(width)`` gives the wrapped one."""
        horiz = self.orientation == "h"
        items = [(i, c) for i, c in enumerate(self.body) if not c.hidden]
        mains, cross = [], 0
        for i, c in items:
            nw, nh = self._natural(c)
            tok = self.sizes[i] if i < len(self.sizes) else None
            fixed = isinstance(tok, int) and not isinstance(tok, bool)
            mains.append(tok if fixed else (nw if horiz else nh))
            cross = max(cross, nh if horiz else nw)
        between = -1 if self._can_join([c for _, c in items]) else self.gap
        main = sum(mains) + between * max(0, len(mains) - 1)
        return self._with_chrome(*((main, cross) if horiz else (cross, main)))

    def height_for(self, width):
        if not (self.wrap and self.orientation == "h"):
            return self.natural()[1]
        extra_w, extra_h = self._with_chrome(0, 0)
        lines = self._flow(max(0, width - extra_w))
        rows = sum(cross for _line, cross in lines)
        return rows + self.gap * max(0, len(lines) - 1) + extra_h

    def _flow(self, main):
        """Wrap mode: the children broken into lines that fit ``main`` cells
        along the main axis. Returns ``[(line, cross)]`` where ``line`` is
        ``[(child, basis, weight)]`` and ``cross`` the line's size across.
        A child starts from its natural size (or its fixed track), a
        resizable one from no more than the line; an ``fr`` track gives it
        a weight for the cells its line has left."""
        horiz = self.orientation == "h"
        ma = "w" if horiz else "h"
        lines, cur, used, cross = [], [], 0, 0
        for i, c in enumerate(self.body):
            if c.hidden:
                continue
            tok = self.sizes[i] if i < len(self.sizes) else None
            can = _can_stretch(c, ma)
            if tok is None:
                tok = "1fr" if can else "auto"
            kind, value = parse_token(tok)
            nw, nh = self._natural(c)
            basis = value if kind == "fixed" else (nw if horiz else nh)
            if can:
                basis = min(basis, main)
            need = basis + (self.gap if cur else 0)
            if cur and used + need > main:
                lines.append((cur, cross))
                cur, used, cross, need = [], 0, 0, basis
            cur.append((c, basis, value if kind == "fr" else 0))
            used += need
            cross = max(cross, nh if horiz else nw)
        if cur:
            lines.append((cur, cross))
        return lines

    def _layout_wrapped(self):
        horiz = self.orientation == "h"
        ix, iy, iw, ih = self.inner_rect()
        main, room = (iw, ih) if horiz else (ih, iw)
        ma, ca = ("w", "h") if horiz else ("h", "w")
        self._joined_now = False
        kids, at_c = [], 0
        for line, cross in self._flow(main):
            n = len(line)
            sizes = [basis for _c, basis, _w in line]
            spare = main - sum(sizes) - self.gap * (n - 1)
            lead, gaps = 0, [self.gap] * (n - 1)
            growers = [k for k, (_c, _b, weight) in enumerate(line) if weight]
            if spare > 0 and growers:
                extra = distribute(spare, ["%dfr" % line[k][2] for k in growers])
                for k, e in zip(growers, extra):
                    sizes[k] += e
            elif spare > 0:
                if self.justify == "end":
                    lead = spare
                elif self.justify == "center":
                    lead = spare // 2
                elif self.justify == "between" and n > 1:
                    gaps = [self.gap + e for e in distribute(spare, ["1fr"] * (n - 1))]
            fits_line = at_c + cross <= room
            pos = lead
            for k, (c, _basis, _weight) in enumerate(line):
                nw, nh = self._natural(c)
                nat_m, nat_c = (nw, nh) if horiz else (nh, nw)
                m, _off, fits_m = _fit_axis(c, ma, nat_m, sizes[k], "stretch")
                cs, off, fits_c = _fit_axis(c, ca, nat_c, cross, self.align)
                if sizes[k] > main:         # wider than a whole line
                    fits_m = False
                if fits_line and fits_m and fits_c:
                    if horiz:
                        place(c, ix + pos, iy + at_c + off, m, cs)
                    else:
                        place(c, ix + at_c + off, iy + pos, cs, m)
                    if m >= _min_of(c, ma) and cs >= _min_of(c, ca):
                        kids.append(c)
                pos += sizes[k] + (gaps[k] if k < n - 1 else 0)
            at_c += cross + self.gap
        self._kids = tuple(kids)

    def layout(self):
        """Assign every child its rect for the container's current one."""
        epoch = _widgets._layouts
        if self.wrap:
            self._layout_wrapped()
            self._layout_done(epoch)
            return
        horiz = self.orientation == "h"
        ix, iy, iw, ih = self.inner_rect()
        main, cross = (iw, ih) if horiz else (ih, iw)
        ma, ca = ("w", "h") if horiz else ("h", "w")
        items = [(i, c) for i, c in enumerate(self.body) if not c.hidden]
        n = len(items)
        tokens, nats, mins = [], [], []
        for i, c in items:
            tok = self.sizes[i] if i < len(self.sizes) else None
            if tok is None:
                tok = "1fr" if _can_stretch(c, ma) else "auto"
            nw, nh = self._natural(c)
            if not horiz and tok == "auto":
                # a child whose height depends on its width (a section, a
                # wrapping layout) is measured at the width it will get
                measure = getattr(type(c), "height_for", None)
                if measure is not None:
                    wide = (cross if self.align == "stretch"
                            and _can_stretch(c, "w") else min(nw, cross))
                    nh = measure(c, wide)
            tokens.append(tok)
            nats.append(nw if horiz else nh)
            # an fr track holds out for its child's own minimum too
            mins.append(max(self._min(i), _min_of(c, ma)))
        joined = self._joined_now = self._can_join([c for _, c in items])
        gap = self.gap
        sizes, starts = _tile(main, tokens, nats, gap, mins, joined)
        # justify: only matters when no track grew, and not for joined boxes
        spare = 0 if joined or not n else main - sum(sizes) - gap * (n - 1)
        if spare > 0:
            lead, gaps = 0, [gap] * (n - 1)
            if self.justify == "end":
                lead = spare
            elif self.justify == "center":
                lead = spare // 2
            elif self.justify == "between" and n > 1:
                gaps = [gap + e for e in distribute(spare, ["1fr"] * (n - 1))]
            starts, at = [], lead
            for k in range(n):
                starts.append(at)
                at += sizes[k] + (gaps[k] if k < n - 1 else 0)
        kids = []
        for k, (i, c) in enumerate(items):
            slot, pos = sizes[k], starts[k]
            nw, nh = self._natural(c)
            nat_m, nat_c = (nw, nh) if horiz else (nh, nw)
            if tokens[k] == "auto":
                nat_m = nats[k]             # as measured above
            m, _off, fits_m = _fit_axis(c, ma, nat_m, slot, "stretch")
            cs, off, fits_c = _fit_axis(c, ca, nat_c, cross, self.align)
            if fits_m and fits_c:
                # Placed even when it came out too small to show, so a child
                # with no room holds that rect rather than a stale one.
                if horiz:
                    place(c, ix + pos, iy + off, m, cs)
                else:
                    place(c, ix + off, iy + pos, cs, m)
                if m >= _min_of(c, ma) and cs >= _min_of(c, ca):
                    kids.append(c)
        self._kids = tuple(kids)
        self._layout_done(epoch)

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self._take_page(app, scr)
        self._layout_fresh()
        if self.frame != "none":
            self.draw_frame(scr, self.title, t=t)
        kids = _shown(self._kids)
        horiz = self.orientation == "h"
        # Joined neighbours overlap by one cell and whoever draws last owns
        # it. In a row that must be the left one (its scrollbar is on the
        # shared column); in a column the lower one (its title is on the
        # shared row).
        order = reversed(kids) if self._joined_now and horiz else kids
        area = self.inner_rect()
        for ch in order:
            _paint_clipped(scr, ch, t, app,
                           self._child_focused(app, ch, focused), area)
        if self._joined_now:
            for a, b in zip(kids, kids[1:]):
                if horiz:
                    _merge_corner(scr, b.x, b.y, "tl")
                    _merge_corner(scr, b.x, b.y + b.h - 1, "bl")
                else:
                    _merge_corner(scr, a.x, b.y, "bl")
                    _merge_corner(scr, a.x + a.w - 1, b.y, "br")

    # -- input -------------------------------------------------------------
    def child_at(self, lx, ly):
        if self._joined_now and self.orientation == "h":
            # the shared column is the left child's: first match, not last
            ax, ay = self.x + lx, self.y + ly
            for c in self._kids:
                if (not c.hidden and c.x <= ax < c.x + c.w
                        and c.y <= ay < c.y + c.h):
                    return c
            return None
        return super().child_at(lx, ly)


# ---------------------------------------------------------------------------
def _tracks(value):
    """A ``rows`` / ``columns`` argument as a list of size tokens: ``None``
    is no declared track, an int that many default (``None``) tracks, a
    sequence its tokens. ``ValueError`` for a bad token."""
    if value is None:
        return []
    if isinstance(value, bool):
        raise ValueError("bad tracks %r" % (value,))
    if isinstance(value, int):
        if value < 0:
            raise ValueError("a track count cannot be negative: %r" % (value,))
        return [None] * value
    if isinstance(value, str):
        raise ValueError("tracks are a count or a list, got %r" % (value,))
    out = list(value)
    for tok in out:
        if tok is not None:
            parse_token(tok)
    return out


def _cell(value):
    """A ``cells`` entry normalised: ``None`` (next free cell), ``False``
    (left out) or ``[row, col, rowspan, colspan]``."""
    if value is None or value is False:
        return value
    ok = (isinstance(value, (list, tuple)) and len(value) in (2, 4)
          and all(isinstance(v, int) and not isinstance(v, bool) for v in value))
    if ok:
        r, c = value[0], value[1]
        rs, cs = (value[2], value[3]) if len(value) == 4 else (1, 1)
        if r >= 0 and c >= 0 and rs >= 1 and cs >= 1:
            return list(value)
    raise ValueError("bad cell %r ([row, col], [row, col, rowspan, colspan], "
                     "None or False)" % (value,))


def _cell4(cell):
    return (cell[0], cell[1], cell[2], cell[3]) if len(cell) == 4 else (cell[0], cell[1], 1, 1)


def _gap2(gap):
    """``(row_gap, col_gap)`` from an int or a pair."""
    if isinstance(gap, int) and not isinstance(gap, bool) and gap >= 0:
        return gap, gap
    if (isinstance(gap, (list, tuple)) and len(gap) == 2
            and all(isinstance(g, int) and not isinstance(g, bool) and g >= 0 for g in gap)):
        return gap[0], gap[1]
    raise ValueError("bad gap %r (an int or [row_gap, col_gap])" % (gap,))


def _overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0)


def _join_pairs(kids):
    """Neighbour pairs among joined boxes: ``("h", left, right)`` for two
    sharing a column, ``("v", upper, lower)`` for two sharing a row. Boxes
    that only touch at a corner cell are not neighbours."""
    pairs = []
    for a in kids:
        for b in kids:
            if a is b:
                continue
            if (a.x + a.w - 1 == b.x
                    and _overlap(a.y, a.y + a.h, b.y, b.y + b.h) > 1):
                pairs.append(("h", a, b))
            if (a.y + a.h - 1 == b.y
                    and _overlap(a.x, a.x + a.w, b.x, b.x + b.w) > 1):
                pairs.append(("v", a, b))
    return pairs


def _join_order(kids, pairs):
    """Draw order for joined boxes. Whoever is drawn last owns a shared
    line: the left box of a shared column (its scrollbar is there) and the
    lower box of a shared row (its title is there). So a left box is drawn
    after its right neighbours and a lower box after its upper ones."""
    first = {id(k): set() for k in kids}        # who must be drawn before k
    for kind, a, b in pairs:
        if kind == "h":
            first[id(a)].add(id(b))
        else:
            first[id(b)].add(id(a))
    order, done, left = [], set(), list(kids)
    while left:
        ready = [k for k in left if first[id(k)] <= done] or left
        k = ready[0]
        order.append(k)
        done.add(id(k))
        left.remove(k)
    return order


@register
class Grid(_Layout):
    """Children placed in the cells of a grid of rows and columns.

        Grid(columns=2, fill=True,
             children=[Label(0, 0, "Name"), TextInput(0, 0),
                       Label(0, 0, "Email"), TextInput(0, 0)])

    Like ``Flex`` the container assigns every child its rect, on
    construction and on each draw that finds something changed (see
    ``Flex``: ``layout_changed()``, ``layout_cache``), and a child's size
    when it comes in is its natural size.

    ``rows`` and ``columns`` are the tracks: a count (``columns=3``) or a
    list with one size per track, each a number of cells, ``"auto"`` (the
    largest natural size among the children that sit in that track alone),
    ``"Nfr"`` (a weighted share of the rest) or ``None``. A ``None`` track
    — every track of a count, and every row the children need beyond the
    ones declared — takes ``"1fr"`` when a child in it may be resized along
    that axis and ``"auto"`` when none may, so a column of labels is as
    wide as its longest and a column of inputs takes the rest. No
    ``columns`` at all is one column.

    ``cells`` places the children, one entry each: ``[row, col]``,
    ``[row, col, rowspan, colspan]``, ``None`` (or no entry) for the next
    free cell reading row by row, or ``False`` to leave the child out. A
    cell must lie inside the declared columns; rows grow as needed.

    ``align`` places a child inside its cell on both axes: ``"stretch"``
    fills the cell where the child's class allows it, ``"start"``,
    ``"center"`` and ``"end"`` keep the natural size. A child that may not
    be resized and does not fit its cell is left out, as is one whose cell
    shrank to nothing: not drawn, not clickable, not in the focus ring.

    ``gap`` is the space between tracks (an int, or ``(row_gap,
    col_gap)``), ``pad`` the space inside the edge, ``min_row`` /
    ``min_col`` the least an ``fr`` row / column may get. ``frame``,
    ``title``, ``fill`` and ``join`` are as on ``Flex``; joined boxes share
    border lines on both axes and meet in tees and crosses.

    ``variants`` makes the grid responsive: a list of ``(min_w, min_h,
    {"rows": …, "columns": …, "cells": …})``. On every layout the variant
    with the largest minimums that the inner size still meets replaces the
    base ``rows`` / ``columns`` / ``cells`` (only the keys it gives); with
    none met the base stands. So the base describes the small screen and
    each variant what to do with more room.

    The Grid is not a focus stop: its shown children take its place in the
    ring, row by row as currently placed.
    """

    kind = "grid"
    PART = "panel"

    PROPS = Widget.PROPS + (
        ("rows", "list[str]", None, "Row tracks: a count, or per row cells / 'auto' / 'Nfr' / null."),
        ("columns", "list[str]", None, "Column tracks, same forms."),
        ("children", "widgets", (), "Child widgets."),
        ("cells", "list[str]", None, "Per child: [row, col(, rowspan, colspan)], null = next free, false = left out."),
        ("gap", "list[str]", 0, "Cells between tracks: int or [row_gap, col_gap]."),
        ("pad", "list[str]", 0, "Inner padding: int, [v, h] or [top, right, bottom, left]."),
        ("align", "enum:stretch|start|center|end", "stretch", "Placement inside the cell."),
        ("fill", "bool", False, "Take the page rect on every draw."),
        ("join", "bool", False, "Boxed neighbours share their border lines."),
        ("title", "str", None, "Caption, when frame is box or rule."),
        ("min_row", "int", 0, "Least height of an fr row."),
        ("min_col", "int", 0, "Least width of an fr column."),
        ("variants", "list[str]", None, "[[min_w, min_h, {rows, columns, cells}], ...]: the largest that fits wins."),
    )

    def __init__(self, x=0, y=0, w=0, h=0, rows=None, columns=None,
                 children=None, cells=None, gap=0, pad=0, align="stretch",
                 fill=False, join=False, title=None, frame="none",
                 min_row=0, min_col=0, variants=None):
        super().__init__(x, y, w, h, frame=frame)
        self._setup(pad, fill, join, title)
        _gap2(gap)
        self.gap = list(gap) if isinstance(gap, tuple) else gap
        self.align = align
        self.min_row, self.min_col = max(0, int(min_row)), max(0, int(min_col))
        self.rows, self.columns = _tracks(rows), _tracks(columns)
        self.cells = []
        self.variants = [self._variant(v) for v in (variants or ())]
        self._order, self._pairs = (), ()
        cells = list(cells or ())
        for i, c in enumerate(children or ()):
            self.body.append(c)
            self.cells.append(_cell(cells[i]) if i < len(cells) else None)
            self._nat[id(c)] = (c.w, c.h)
        self._check()
        self.layout()

    # -- declaration -------------------------------------------------------
    @staticmethod
    def _variant(v):
        ok = (isinstance(v, (list, tuple)) and len(v) == 3
              and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0
                      for n in v[:2])
              and isinstance(v[2], dict))
        if not ok:
            raise ValueError("bad variant %r ((min_w, min_h, {...}))" % (v,))
        extra = set(v[2]) - {"rows", "columns", "cells"}
        if extra:
            raise ValueError("bad variant key(s) %s (rows, columns, cells)"
                             % ", ".join(sorted(map(repr, extra))))
        over = {}
        for key in ("rows", "columns"):
            if key in v[2]:
                over[key] = _tracks(v[2][key])
        if "cells" in v[2]:
            over["cells"] = [_cell(c) for c in (v[2]["cells"] or ())]
        return [v[0], v[1], over]

    def _check(self):
        """Every explicit cell, in the base and in each variant, must lie
        inside that layout's columns."""
        layouts = [(self.columns, self.cells, "")]
        for mw, mh, over in self.variants:
            layouts.append((over.get("columns", self.columns),
                            over.get("cells", self.cells),
                            " in the variant for %dx%d" % (mw, mh)))
        for columns, cells, where in layouts:
            ncols = max(1, len(columns))
            for cell in cells:
                if cell:
                    _r, c, _rs, cs = _cell4(cell)
                    if c + cs > ncols:
                        raise ValueError("cell %r is outside the %d column(s)%s"
                                         % (cell, ncols, where))

    # -- children ----------------------------------------------------------
    def add(self, widget, row=None, col=None, rowspan=1, colspan=1):
        """Append ``widget`` in the cell ``(row, col)`` — the next free one
        when neither is given — and lay out again."""
        if row is None and col is None:
            cell = None
        else:
            cell = _cell([row or 0, col or 0, rowspan, colspan])
        self.body.append(widget)
        self.cells.append(cell)
        try:
            self._check()
        except ValueError:
            self.body.pop()
            self.cells.pop()
            raise
        self._nat[id(widget)] = (widget.w, widget.h)
        self.layout_changed()
        self.layout()
        return widget

    def remove(self, widget):
        """Take ``widget`` out (no error when it is not here)."""
        for i, c in enumerate(self.body):
            if c is widget:
                del self.body[i]
                if i < len(self.cells):
                    del self.cells[i]
                self._nat.pop(id(widget), None)
                break
        if self._mouse_child is widget:
            self._mouse_child = None
        self.layout_changed()
        self.layout()

    def clear(self):
        self.body, self.cells, self._nat = [], [], {}
        self._mouse_child = None
        self.layout_changed()
        self.layout()

    # -- geometry ----------------------------------------------------------
    def _layout_extra(self):
        return (tuple(self.rows), tuple(self.columns),
                tuple([tuple(c) if c else c for c in self.cells]))

    def active(self):
        """``(rows, columns, cells)`` in force for the current inner size:
        the base, overridden by the largest variant that fits."""
        _x, _y, iw, ih = self.inner_rect()
        best = None
        for v in self.variants:
            if v[0] <= iw and v[1] <= ih and (best is None
                                               or (v[0], v[1]) >= (best[0], best[1])):
                best = v
        over = best[2] if best else {}
        return (over.get("rows", self.rows), over.get("columns", self.columns),
                over.get("cells", self.cells))

    def _placements(self, columns, cells):
        """``{child index: (row, col, rowspan, colspan)}`` for the children
        that take part: explicit cells first, then the rest flow row by row
        into the cells still free."""
        ncols = max(1, len(columns))
        shown = [i for i, c in enumerate(self.body) if not c.hidden]
        placed, taken = {}, set()
        for i in shown:
            cell = cells[i] if i < len(cells) else None
            if not cell:
                continue
            r, c, rs, cs = _cell4(cell)
            if c + cs > ncols:              # changed behind our back: skip
                continue
            placed[i] = (r, c, rs, cs)
            taken.update((rr, cc) for rr in range(r, r + rs)
                         for cc in range(c, c + cs))
        r = c = 0
        for i in shown:
            cell = cells[i] if i < len(cells) else None
            if cell is not None:            # explicit, or False
                continue
            while (r, c) in taken:
                c += 1
                if c >= ncols:
                    r, c = r + 1, 0
            placed[i] = (r, c, 1, 1)
            taken.add((r, c))
        return placed

    def _track_tokens(self, declared, n, placed, axis):
        """Tokens, natural sizes and minimums of ``n`` tracks along
        ``axis``. A track's minimum is the grid's (``min_col`` /
        ``min_row``) or the largest ``min_wh`` among the children that sit
        in it alone, whichever is more."""
        at, span, which = (1, 3, 0) if axis == "w" else (0, 2, 1)
        floor = self.min_col if axis == "w" else self.min_row
        tokens, nats, mins = [], [], []
        for t in range(n):
            alone = [self.body[i] for i, p in placed.items()
                     if p[at] == t and p[span] == 1]
            tok = declared[t] if t < len(declared) else None
            if tok is None:
                tok = "1fr" if any(_can_stretch(c, axis) for c in alone) else "auto"
            tokens.append(tok)
            nats.append(max([self._natural(c)[which] for c in alone] or [0]))
            mins.append(max([floor] + [_min_of(c, axis) for c in alone]))
        return tokens, nats, mins

    def natural(self):
        """``(w, h)`` the base layout needs: every column as wide and every
        row as high as its fixed size or the largest natural size among the
        children alone in it, plus the gaps, the padding and the frame."""
        placed = self._placements(self.columns, self.cells)
        if not placed:
            return self._with_chrome(0, 0)
        ncols = max(1, len(self.columns))
        nrows = max([len(self.rows)] + [p[0] + p[2] for p in placed.values()])
        rgap, cgap = _gap2(self.gap)
        size = []
        for declared, n, axis, gap in ((self.columns, ncols, "w", cgap),
                                       (self.rows, nrows, "h", rgap)):
            _tokens, nats, _mins = self._track_tokens(declared, n, placed, axis)
            total = 0
            for t in range(n):
                tok = declared[t] if t < len(declared) else None
                fixed = isinstance(tok, int) and not isinstance(tok, bool)
                total += tok if fixed else nats[t]
            size.append(total + gap * (n - 1))
        return self._with_chrome(size[0], size[1])

    def layout(self):
        """Assign every child its rect for the container's current one."""
        epoch = _widgets._layouts
        ix, iy, iw, ih = self.inner_rect()
        rows, columns, cells = self.active()
        placed = self._placements(columns, cells)
        ncols = max(1, len(columns))
        nrows = max([len(rows)] + [p[0] + p[2] for p in placed.values()])
        ctoks, cnats, cmins = self._track_tokens(columns, ncols, placed, "w")
        rtoks, rnats, rmins = self._track_tokens(rows, nrows, placed, "h")
        joined = self._joined_now = self._can_join(
            [self.body[i] for i in placed])
        rgap, cgap = _gap2(self.gap)
        cw, cx = _tile(iw, ctoks, cnats, cgap, cmins, joined)
        rh, ry = _tile(ih, rtoks, rnats, rgap, rmins, joined)

        def room(sizes, starts, first, span):
            # from the first track's start to the furthest end in the span
            ends = [starts[t] + sizes[t] for t in range(first, first + span)]
            return max(0, max(ends) - starts[first])

        kids = []
        for i in sorted(placed, key=lambda i: (placed[i][0], placed[i][1], i)):
            r, c, rs, cs = placed[i]
            ch = self.body[i]
            room_w, room_h = room(cw, cx, c, cs), room(rh, ry, r, rs)
            nw, nh = self._natural(ch)
            w, ox, fits_w = _fit_axis(ch, "w", nw, room_w, self.align)
            h, oy, fits_h = _fit_axis(ch, "h", nh, room_h, self.align)
            if fits_w and fits_h:
                place(ch, ix + cx[c] + ox, iy + ry[r] + oy, w, h)
                if w >= _min_of(ch, "w") and h >= _min_of(ch, "h"):
                    kids.append(ch)
        self._kids = tuple(kids)
        if joined:
            self._pairs = _join_pairs(kids)
            self._order = tuple(_join_order(kids, self._pairs))
        else:
            self._pairs, self._order = (), self._kids
        self._layout_done(epoch)

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self._take_page(app, scr)
        self._layout_fresh()
        if self.frame != "none":
            self.draw_frame(scr, self.title, t=t)
        area = self.inner_rect()
        for ch in _shown(self._order):
            _paint_clipped(scr, ch, t, app,
                           self._child_focused(app, ch, focused), area)
        for kind, a, b in self._pairs:
            if kind == "h":                 # b is right of a
                _merge_corner(scr, b.x, b.y, "tl")
                _merge_corner(scr, b.x, b.y + b.h - 1, "bl")
            else:                           # b is below a
                _merge_corner(scr, a.x, b.y, "bl")
                _merge_corner(scr, a.x + a.w - 1, b.y, "br")

    # -- input -------------------------------------------------------------
    def child_at(self, lx, ly):
        """The child under the pointer; on a line two joined boxes share,
        the one that owns it (the one drawn last)."""
        ax, ay = self.x + lx, self.y + ly
        for c in reversed(self._order):
            if (not c.hidden and c.x <= ax < c.x + c.w
                    and c.y <= ay < c.y + c.h):
                return c
        return None
