"""
devtools.py — the live inspector.

``devtools.inspector`` (default ``Ctrl+F12``, global, rebindable) opens a
docked panel on the right of the screen (44 columns; the whole screen when it
is narrower than 100 columns). The panel is not a widget: it is never in
``App.widgets``, not even while open. ``App._compose`` calls ``Inspector.draw``
after everything else, and while it is open ``App._dispatch`` hands each key
and mouse event to ``Inspector.handle`` first (the app underneath only sees
what the panel lets through: F12 / Shift+F12 and the quit keys).

Tabs: **Tree** (a ``TreeTable`` of ``App.widgets`` through ``children()``),
**Focus** (the focus path and the focused widget's attributes), **Styles**
(the theme roles the selected widget's cells use, sampled from the screen
buffer), **Events** (a ring of the last 500 keys, mouse events and messages),
**Timers** (live ``call_later`` / ``call_every`` timers and animations),
**Actions** (the registry with keys, scope, enabled state for the current
focus, and the keymap's conflicts). ``p`` picks the widget under the mouse.

The event ring records while the panel is open or ``App.devtools`` is True;
otherwise the cost is one attribute test per event (``App._devon``).

Keys while open: ``1``..``6`` / Tab / Shift+Tab switch tabs, ``p`` pick,
Esc or the inspector key closes, arrows move in the lists.

Imported lazily by ``console_ui.app``; this module imports no UI module at
load time except ``widgets_tree`` and ``screen`` helpers on first use.
"""
import time
from collections import deque

from . import events as _events
from . import i18n

__all__ = ["Inspector", "toggle", "inspector", "sync", "RING", "WIDTH"]

#: events kept by the ring
RING = 500
#: columns of the docked panel
WIDTH = 44
#: below this many columns the panel covers the whole screen
DOCK_MIN = 100

TABS = ("tree", "focus", "styles", "events", "timers", "actions")
#: keys that reach the app even while the panel is open
_PASS = frozenset(("F12", "SHIFT_F12", "EOF", "FOCUS_IN", "FOCUS_OUT", "RESIZE"))

_BOLD = 1
_REVERSE = 8


def inspector(app):
    """The app's ``Inspector`` (created on first use)."""
    dev = app._dev
    if dev is None:
        dev = app._dev = Inspector(app)
    return dev


def toggle(app):
    """The ``devtools.inspector`` action: open or close the panel."""
    dev = inspector(app)
    if dev.open:
        dev.close()
    else:
        dev.show()


def sync(app):
    """Recompute whether the app records (panel open or ``App.devtools``)
    and install / remove the message listener."""
    dev = inspector(app)
    on = bool(app._dev_user or dev.open)
    dev._listen(on)
    app._devon = on


def _rect(w):
    return "%d,%d %dx%d" % (getattr(w, "x", 0), getattr(w, "y", 0),
                            getattr(w, "w", 0), getattr(w, "h", 0))


def _name(w):
    kind = getattr(w, "kind", None) or type(w).__name__
    name = getattr(w, "name", None)
    return "%s %s" % (kind, name) if name else str(kind)


def _flags(w):
    f = ("H" if getattr(w, "hidden", False) else ".") + \
        ("D" if getattr(w, "disabled", False) else ".") + \
        ("F" if getattr(w, "focusable", False) else ".")
    return f + " " + _cache_state(w)


def _cache_state(w):
    if not getattr(w, "cache_draw", False):
        return "-"
    if getattr(w, "_inv", False):
        return "dirty"
    return "cached" if getattr(w, "_wc", None) is not None else "cold"


def _short(v, n=26):
    try:
        s = repr(v)
    except Exception:  # noqa: BLE001
        s = "<?>"
    if callable(v) and not isinstance(v, type):
        s = getattr(v, "__name__", None) or type(v).__name__
        s = "<%s>" % s
    s = s.replace("\n", "\\n")
    return s if len(s) <= n else s[:n - 1] + "…"


def _clip(s, n):
    s = str(s)
    return s if len(s) <= n else s[:max(0, n - 1)] + "…"


class Inspector:
    """The panel's state. One per app (``app._dev``)."""

    def __init__(self, app):
        self.app = app
        self.open = False
        self.tab = 0
        self.pick = False
        self.hover = None           # widget under the mouse in pick mode
        self.target = None          # the selected widget
        self.ring = deque(maxlen=RING)
        self.scroll = {}            # tab -> first line shown
        self.tt = None              # the TreeTable (built on first show)
        self._listening = False
        self.rect = (0, 0, 0, 0)    # where the panel was last drawn
        self._styles = ()           # sampled (lines) for the Styles tab
        self._mk_handler()

    # ---- recording ---------------------------------------------------
    def _mk_handler(self):
        def record(msg, app):
            self._note_msg(msg)
        self._on_msg = record

    def _listen(self, on):
        app = self.app
        if on and not self._listening:
            _events.on(app, "*", self._on_msg)
            self._listening = True
        elif not on and self._listening:
            _events.off(app, "*", self._on_msg)
            self._listening = False

    def note(self, kind, what, took=""):
        """Append an entry; returns it (a list the caller may complete)."""
        e = [time.time(), kind, what, took]
        self.ring.append(e)
        return e

    def _note_msg(self, msg):
        app = self.app
        name = msg.name
        took = []
        sender = msg.sender
        try:
            path = _events.path_for(app, sender) if sender is not None else ()
        except Exception:  # noqa: BLE001
            path = (sender,)
        meth = "on_" + name
        for node in path:
            d = getattr(node, "__dict__", None) or {}
            hs = d.get("_msg_handlers") or {}
            if name in hs or "*" in hs or getattr(type(node), meth, None) is not None:
                took.append(_name(node))
        d = app.__dict__.get("_msg_handlers") or {}
        n = len(d.get(name, ())) + len(d.get("*", ())) - 1     # minus ours
        if n > 0:
            took.append("app")
        what = name
        extra = [(k, v) for k, v in sorted(msg.__dict__.items())
                 if k not in ("sender", "stopped", "handled")]
        if extra:
            what += " " + " ".join("%s=%s" % (k, _short(v, 14)) for k, v in extra)
        if sender is not None:
            what += " <" + _name(sender) + ">"
        self.note("msg", what, ", ".join(took))

    # ---- open / close ------------------------------------------------
    def show(self):
        if self.open:
            return
        self.open = True
        self.pick = False
        self.hover = None
        app = self.app
        app._dev_open = True
        if self.tt is None:
            self._build_tree()
        sync(app)
        app.invalidate()

    def close(self):
        if not self.open:
            return
        self.open = False
        self.pick = False
        self.hover = None
        app = self.app
        app._dev_open = False
        sync(app)
        app.invalidate()

    # ---- geometry ----------------------------------------------------
    def _geom(self, cols):
        if cols >= DOCK_MIN:
            return cols - WIDTH, WIDTH
        return 0, cols

    def _in_panel(self, x, y):
        x0, y0, w, h = self.rect
        return x0 <= x < x0 + w and y0 <= y < y0 + h

    # ---- the tree ----------------------------------------------------
    def _build_tree(self):
        from .widgets_tree import TreeTable
        app = self.app

        def kids(w):
            return app._children_of(w)

        def cells(w):
            return (_name(w), _rect(w), _flags(w))

        def pick(node, _app):
            self.target = node

        self.tt = TreeTable(0, 0, WIDTH - 2, 10, cols=[
            {"title": i18n.t("devtools.col.widget"), "w": 15},
            {"title": i18n.t("devtools.col.rect"), "w": 12},
            {"title": i18n.t("devtools.col.flags"), "w": 0}],
            roots=list(app.widgets), children=kids, cells=cells,
            on_select=pick, lazy=False)

    def _refresh_tree(self):
        tt, app = self.tt, self.app
        if len(tt.roots) != len(app.widgets) or any(
                a is not b for a, b in zip(tt.roots, app.widgets)):
            tt.roots = list(app.widgets)
            tt.invalidate()
        if tt.sel == 0 and self.target is None:
            self.target = tt.selected()

    def select(self, w):
        """Select ``w`` in the tree (expanding its parents) and make it the
        target."""
        if w is None:
            return
        self.target = w
        tt = self.tt
        self._refresh_tree()
        path = self.app.path_of(w)
        for p in path[1:]:
            tt.expand(p)
        tt._rows_ver += 1
        for i, r in enumerate(tt.rows()):
            if r[0] is w:
                tt.sel = i
                tt._ensure(len(tt.rows()))
                break

    def deep_hit(self, x, y):
        """The innermost visible widget at (x, y)."""
        app = self.app
        w = app._hit_test(x, y)
        while w is not None:
            inner = None
            for c in reversed(app._children_of(w)):
                if getattr(c, "hidden", False):
                    continue
                if c.x <= x < c.x + c.w and c.y <= y < c.y + c.h:
                    inner = c
                    break
            if inner is None:
                return w
            w = inner
        return None

    # ---- input -------------------------------------------------------
    def _close_keys(self):
        try:
            return tuple(self.app.keymap.keys_for("devtools.inspector"))
        except Exception:  # noqa: BLE001
            return ("CTRL_F12",)

    def handle(self, key):
        """True when the panel consumed ``key`` (a key name or a mouse /
        paste tuple)."""
        if isinstance(key, tuple):
            return self._handle_mouse(key)
        if key in _PASS:
            return False
        app = self.app
        if key in self._close_keys():
            self.close()
            return True
        if key in app.keymap.keys_for("app.quit"):
            return False
        if key == "ESCAPE":
            if self.pick:
                self.pick = False
                self.hover = None
            else:
                self.close()
            app.invalidate()
            return True
        if key == "TAB":
            self.tab = (self.tab + 1) % len(TABS)
        elif key in ("BACKTAB", "SHIFT_TAB"):
            self.tab = (self.tab - 1) % len(TABS)
        elif isinstance(key, str) and len(key) == 1 and key in "123456":
            self.tab = int(key) - 1
        elif key == "p":
            self.pick = not self.pick
            self.hover = None
        elif TABS[self.tab] == "tree" and self.tt is not None:
            self._refresh_tree()
            self.tt.on_key(key, app)
        elif key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            self._scroll_key(key)
        app.invalidate()
        return True

    def _scroll_key(self, key):
        name = TABS[self.tab]
        cur = self.scroll.get(name, 0)
        page = max(1, self.rect[3] - 7)
        d = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page}.get(key)
        if key == "HOME":
            cur = 0
        elif key == "END":
            cur = 10 ** 6
        else:
            cur += d
        self.scroll[name] = max(0, cur)

    def _handle_mouse(self, key):
        kind = key[0]
        if kind == "PASTE" or kind == "RESIZE" or len(key) < 3:
            return False
        x, y = key[1], key[2]
        app = self.app
        inside = self._in_panel(x, y)
        if self.pick:
            if inside:
                return True
            if kind == "MOUSE_MOVE":
                h = self.deep_hit(x, y)
                if h is not self.hover:
                    self.hover = h
                    app.invalidate()
                return True
            if kind == "MOUSE_DOWN":
                h = self.deep_hit(x, y)
                self.pick = False
                self.hover = None
                if h is not None:
                    self.tab = 0
                    self.select(h)
                app.invalidate()
                return True
            return True
        if not inside:
            return False
        px, py, pw, ph = self.rect
        if kind == "MOUSE_DOWN" and y == py + 1:
            for i, (lo, hi) in enumerate(self._tab_spans(px + 1)):
                if lo <= x < hi:
                    self.tab = i
                    app.invalidate()
                    break
            return True
        name = TABS[self.tab]
        if name == "tree" and self.tt is not None:
            tt = self.tt
            if kind == "MOUSE_DOWN":
                tt.on_click(app, x - tt.x, y - tt.y, key[3] if len(key) > 3 else 0)
            elif kind == "MOUSE_WHEEL_UP":
                tt.on_wheel(-1, app)
            elif kind == "MOUSE_WHEEL_DOWN":
                tt.on_wheel(1, app)
        elif kind == "MOUSE_WHEEL_UP":
            self.scroll[name] = max(0, self.scroll.get(name, 0) - 3)
        elif kind == "MOUSE_WHEEL_DOWN":
            self.scroll[name] = self.scroll.get(name, 0) + 3
        app.invalidate()
        return True

    # ---- drawing -----------------------------------------------------
    def _labels(self):
        return [i18n.t("devtools.tab." + n) for n in TABS]

    def _tab_spans(self, x):
        spans = []
        for lab in self._labels():
            spans.append((x, x + len(lab) + 2))
            x += len(lab) + 2
        return spans

    def draw(self, scr):
        """Paint the panel (last layer of the frame)."""
        app = self.app
        pal = app.palette
        px, pw = self._geom(scr.cols)
        ph = scr.rows
        self.rect = (px, 0, pw, ph)
        name = TABS[self.tab]
        target = self.target if self.target is not None else None
        # sample before anything of the panel is painted
        if name == "styles" and target is not None:
            self._styles = self._sample(scr, target, pal)
        # outlines of the target / the hovered widget (under the panel)
        if self.hover is not None:
            self._outline(scr, self.hover, "warning")
        elif target is not None and self.pick is False and name == "tree":
            self._outline(scr, target, "accent")
        ix, iw = px + 1, pw - 2
        scr.fill(px, 0, pw, ph, " ", "text", "winBg")
        scr.box(px, 0, pw, ph, "borderFocus", "winBg")
        title = " " + i18n.t("devtools.title") + " "
        if self.pick:
            title += i18n.t("devtools.picking") + " "
        scr.text(px + 2, 0, title, "title", "winBg", _BOLD, clip=pw - 4)
        # tab row
        x = ix
        for i, lab in enumerate(self._labels()):
            if i == self.tab:
                scr.text(x, 1, " %s " % lab, "selFg", "selBg", _BOLD)
            else:
                scr.text(x, 1, " %s " % lab, "textMuted", "winBg")
            x += len(lab) + 2
        body_y, body_h = 2, ph - 4
        if body_h > 0:
            getattr(self, "_draw_" + name)(scr, ix, body_y, iw, body_h)
        hint = i18n.t("devtools.hint")
        scr.text(ix, ph - 2, hint, "textMuted", "winBg", clip=iw)

    def _outline(self, scr, w, role):
        x0, y0 = w.x, w.y
        x1, y1 = x0 + w.w - 1, y0 + w.h - 1
        cols, rows = scr.cols, scr.rows

        def mark(x, y):
            if 0 <= x < cols and 0 <= y < rows:
                i = y * cols + x
                scr.put(x, y, scr.ch[i], "winBg", role, _BOLD)
        for x in range(x0, x1 + 1):
            mark(x, y0)
            mark(x, y1)
        for y in range(y0, y1 + 1):
            mark(x0, y)
            mark(x1, y)

    def _lines(self, scr, x, y, w, h, lines, name):
        """Draw ``lines`` ((text, role) pairs) scrolled by ``scroll[name]``."""
        top = min(self.scroll.get(name, 0), max(0, len(lines) - h))
        self.scroll[name] = top
        for i in range(h):
            j = top + i
            if j >= len(lines):
                break
            text, role = lines[j]
            scr.text(x, y + i, text, role, "winBg", clip=w)

    # -- tabs
    def _draw_tree(self, scr, x, y, w, h):
        tt = self.tt
        self._refresh_tree()
        det = 3 if h > 8 else 0
        tt.x, tt.y, tt.w, tt.h = x, y, w, h - det
        tt.draw(scr, app_palette(self.app), self.app, True)
        sel = self.target
        if det and sel is not None:
            dy = y + h - det
            scr.text(x, dy, "%s %s" % (i18n.t("devtools.rect"), _rect(sel)),
                     "label", "winBg", clip=w)
            scr.text(x, dy + 1, "%s %s" % (i18n.t("devtools.type"), type(sel).__name__),
                     "text", "winBg", clip=w)
            scr.text(x, dy + 2, "%s %s" % (i18n.t("devtools.cache"), _cache_state(sel)),
                     "text", "winBg", clip=w)

    def _draw_focus(self, scr, x, y, w, h):
        app = self.app
        path = app.focus_path()
        lines = []
        if not path:
            lines.append((i18n.t("devtools.nofocus"), "textMuted"))
        else:
            chain = " > ".join(_name(p) for p in reversed(path))
            lines.append((i18n.t("devtools.path"), "label"))
            lines.append((chain, "text"))
            fw = path[0]
            lines.append(("", "text"))
            lines.append((i18n.t("devtools.attrs"), "label"))
            for k in ("kind", "name", "x", "y", "w", "h", "hidden", "disabled",
                      "focusable"):
                lines.append(("%-10s %s" % (k, _short(getattr(fw, k, None))), "text"))
            lines.append(("", "text"))
            lines.append((i18n.t("devtools.props"), "label"))
            for p in getattr(fw, "PROPS", ()):
                pname = p[0]
                attr = getattr(fw, "PROP_ATTRS", {}).get(pname, pname)
                lines.append(("%-12s %s" % (_clip(pname, 12),
                                            _short(getattr(fw, attr, None), w - 13)),
                              "text"))
        self._lines(scr, x, y, w, h, lines, "focus")

    def _sample(self, scr, w, pal):
        """Role use of the cells of ``w``'s rect: ``[(count, fg, bg)]``."""
        from .screen import resolve_color
        cols, rows = scr.cols, scr.rows
        count = {}
        for yy in range(max(0, w.y), min(rows, w.y + w.h)):
            for xx in range(max(0, w.x), min(cols, w.x + w.w)):
                i = yy * cols + xx
                k = (scr.fg[i], scr.bg[i])
                count[k] = count.get(k, 0) + 1
        out = []
        for (fg, bg), n in sorted(count.items(), key=lambda kv: -kv[1]):
            out.append((n, str(fg), str(bg), resolve_color(pal, fg), resolve_color(pal, bg)))
        return out

    def _draw_styles(self, scr, x, y, w, h):
        t = self.target
        lines = []
        if t is None:
            lines.append((i18n.t("devtools.noselect"), "textMuted"))
        else:
            lines.append(("%s  %s" % (_name(t), _rect(t)), "label"))
            lines.append((i18n.t("devtools.styles.head"), "textMuted"))
            for n, fg, bg, rf, rb in self._styles:
                lines.append(("%4d %s / %s" % (n, fg, bg), "text"))
                lines.append(("     #%02x%02x%02x  #%02x%02x%02x" % (rf + rb), "textDim"))
        self._lines(scr, x, y, w, h, lines, "styles")

    def _draw_events(self, scr, x, y, w, h):
        lines = []
        for t, kind, what, took in reversed(self.ring):
            ts = time.strftime("%H:%M:%S", time.localtime(t))
            lines.append(("%s %-3s %s" % (ts, kind[:3], what), "text"))
            if took:
                lines.append(("         -> " + took, "textDim"))
        if not lines:
            lines.append((i18n.t("devtools.noevents"), "textMuted"))
        self._lines(scr, x, y, w, h, lines, "events")

    def _draw_timers(self, scr, x, y, w, h):
        app = self.app
        now = time.monotonic()
        lines = [(i18n.t("devtools.timers"), "label")]
        live = sorted((e for e in app._timers if not e[2].cancelled),
                      key=lambda e: e[0])
        if not live:
            lines.append((i18n.t("devtools.none"), "textMuted"))
        for when, _seq, hd in live:
            fn = getattr(hd.fn, "__name__", None) or _short(hd.fn)
            ev = " every %.2fs" % hd.interval if hd.interval else ""
            lines.append(("%+7.3fs %s%s" % (when - now, fn, ev), "text"))
        lines.append(("", "text"))
        lines.append((i18n.t("devtools.anims"), "label"))
        anims = [a for a in app._anims if not a.done]
        if not anims:
            lines.append((i18n.t("devtools.none"), "textMuted"))
        for a in anims:
            tgt = _name(a.target) if a.target is not None else "-"
            left = (a.t0 + a.duration - now) if a.t0 is not None else a.duration
            lines.append(("%+7.3fs %s.%s -> %s" % (left, tgt, a.attr or "-",
                                                  _short(a.to, 10)), "text"))
        self._lines(scr, x, y, w, h, lines, "timers")

    def _draw_actions(self, scr, x, y, w, h):
        app = self.app
        km = app.keymap
        lines = []
        try:
            conflicts = km.conflicts(app._action_classes())
        except Exception:  # noqa: BLE001
            conflicts = []
        lines.append((i18n.t("devtools.conflicts"), "label"))
        if not conflicts:
            lines.append((i18n.t("devtools.none"), "textMuted"))
        for key, scope, cls, ids in conflicts:
            lines.append(("! %s [%s] %s" % (app.key_text(key), scope, ", ".join(ids)),
                          "danger"))
        lines.append(("", "text"))
        lines.append((i18n.t("devtools.registry"), "label"))
        path = app.focus_path()
        classes = app._action_classes()
        for a in app.actions.all(classes):
            keys = " ".join(app.key_text(k) for k in km.keys_for(a.id, _cls(a)))
            tgt = app
            on = True
            if a.scope == "widget":
                tgt = _find_target(a, path)
                on = tgt is not None
            if on:
                try:
                    on = a.is_enabled(tgt, app)
                except Exception:  # noqa: BLE001
                    on = False
            lines.append(("%s %-18s %-8s %s" % ("+" if on else "-", _clip(a.id, 18),
                                                 a.scope, keys), "text" if on else "textMuted"))
        self._lines(scr, x, y, w, h, lines, "actions")


def _cls(a):
    k = a.kind
    if isinstance(k, (tuple, list)):
        return k[0] if k else None
    return k


def _find_target(a, path):
    k = a.kind
    if k is None:
        return None
    ks = tuple(k) if isinstance(k, (tuple, list)) else (k,)
    for w in path:
        if isinstance(w, ks):
            return w
    return None


def app_palette(app):
    return app.palette
