"""Floating panes and popups on the client (X7.1): the frame around each
floating pane, its mouse (drag the title bar to move, a corner to resize,
the buttons in the title bar to sink or close), and the handlers of the
commands (``client_x7c.commands`` lists them in the registry).

The server owns the geometry (``conmux.floats``): LAYOUT carries, per
window, ``floating`` (outer rectangles with a ``z``) and ``floats_hidden``.
The client draws, above the tiled views and in z order, a ``FloatFrame``
and the pane's ``PaneView`` (inside the frame, so the program's screen is
two cells smaller each way). While a mouse drag goes on, the rectangle is
also applied locally at once and sent to the server at most every
``DRAG_INTERVAL`` seconds (``float-move`` / ``float-resize`` with absolute
values, so a lost or late message cannot add up); the next LAYOUT is the
truth. Panes under a floating pane keep running; they are drawn first from
their own mirrors every frame, so nothing stale is left where a floating
pane was.

Why this is not ``demo/lab/desktop.py``'s ``Window`` / ``Desk`` promoted into
console_ui: ``Desk`` keeps the geometry itself (a dict in the page's state),
carries a taskbar and its own focus and key handling for demo windows, and
its children are plain widgets; here the server owns the rectangles (one
truth for every client and across a detach), the children are pane views
that already have their own focus and mouse handling, and a window's layout
is the server's. What conmux takes over from it is the pattern (z order
list, title bar moves, corner resizes, clamp on every layout), not the class.
"""
import shlex
import time

from console_ui.screen import BOX
from console_ui.widgets import Widget

from conmux import floats as _floats
from conmux import proto as P

__all__ = ["FloatFrame", "FloatClient", "drag_rect", "DRAG_INTERVAL"]

#: shortest gap between two geometry commands while a frame is dragged
DRAG_INTERVAL = 0.05
#: cells a key moves a floating pane (columns, rows)
MOVE_STEP = (4, 2)


def drag_rect(mode, rect, dx, dy, area):
    """The rectangle after a drag of ``(dx, dy)`` cells: ``mode`` is
    ``"move"`` or the corner held (``"tl" "tr" "bl" "br"``); the result is
    clamped to ``area`` and a corner that meets the minimum size stops
    moving the opposite edge."""
    x, y, w, h = rect
    if mode == "move":
        return _floats.clamp((x + dx, y + dy, w, h), area)
    nx, ny, nw, nh = x, y, w, h
    if "r" in mode:
        nw = w + dx
    if "l" in mode:
        nw = w - dx
    if "b" in mode:
        nh = h + dy
    if "t" in mode:
        nh = h - dy
    if "r" in mode:                         # an edge stops at the window's, never pushes the other
        nw = min(nw, area[0] - x)
    if "b" in mode:
        nh = min(nh, area[1] - y)
    if "l" in mode:
        nw = min(nw, x + w)
    if "t" in mode:
        nh = min(nh, y + h)
    nw = max(_floats.MIN_W if area[0] >= _floats.MIN_W else 1, nw)
    nh = max(_floats.MIN_H if area[1] >= _floats.MIN_H else 1, nh)
    if "l" in mode:
        nx = x + w - nw
    if "t" in mode:
        ny = y + h - nh
    return _floats.clamp((nx, ny, nw, nh), area)


class FloatFrame(Widget):
    """The frame of one floating pane: a rounded box in the accent colour
    (the border colour while another pane is active, the warning colour in
    a synchronized group), the title and two buttons in the top border, a
    grip in the bottom right corner. Its interior belongs to the pane's
    view, drawn after it."""

    def __init__(self, client, pane):
        Widget.__init__(self, 0, 0, 1, 1, focusable=False, frame="none")
        object.__setattr__(self, "client", client)
        object.__setattr__(self, "pane", pane)

    # ---- drawing -----------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        c = self.client
        lay = c.layout
        x, y, w, h = self.x, self.y, self.w, self.h
        if lay is None or w < 4 or h < 2:
            return
        flags = lay.flags(self.pane)
        active = c.active_pane == self.pane
        role = "accent" if active else "border"
        if flags & P.PF_SYNC:
            role = "warning"
        b = BOX["round"]
        bar = b["tl"] + b["h"] * (w - 2) + b["tr"]
        scr.text(x, y, bar, role, "winBg")
        scr.text(x, y + h - 1, b["bl"] + b["h"] * (w - 2) + b["br"], role, "winBg")
        if h > 2:
            scr.vline(x, y + 1, h - 2, b["v"], role, "winBg")
            scr.vline(x + w - 1, y + 1, h - 2, b["v"], role, "winBg")
        buttons = w >= 14
        room = w - 4 - (8 if buttons else 0)
        title = lay.title(self.pane)
        if flags & P.PF_DEAD:
            title = "%s [ended]" % title
        if title and room > 2:
            scr.text(x + 2, y, " %s " % title, "accent" if active else "textMuted", "winBg", 0,
                     clip=room, ellipsis=True)
        if buttons:
            scr.text(x + w - 7, y, " ↓ × ", "text" if active else "textMuted", "winBg")
        if w >= 6 and h >= 3:
            scr.text(x + w - 1, y + h - 1, "◢", role, "winBg")

    # ---- mouse -------------------------------------------------------------------
    def _where(self, lx, ly):
        """What a cell of the frame is: ``"close"``, ``"sink"``, ``"move"``
        (the title bar) or a corner ``"tl" "tr" "bl" "br"``, else None."""
        w, h = self.w, self.h
        right, bottom = lx == w - 1, ly == h - 1
        if ly == 0:
            if lx == 0:
                return "tl"
            if right:
                return "tr"
            if w >= 14 and lx == w - 3:
                return "close"
            if w >= 14 and lx == w - 5:
                return "sink"
            return "move"
        if bottom:
            return "bl" if lx == 0 else "br" if right else None
        return None

    def on_click(self, app, lx, ly, btn=0):
        c = self.client
        c.select_pane(self.pane)
        if c.readonly:
            return
        where = self._where(lx, ly)
        if where == "close":
            c.command("kill-pane", {"pane": self.pane})
        elif where == "sink":
            c.command("sink-pane", {"pane": self.pane})
        elif where is not None:
            c.float_drag_start(self.pane, where, lx + self.x, ly + self.y)

    def on_drag(self, app, lx, ly):
        # ``lx`` is relative to the frame as it is now: the frame moves
        # with the drag, so the absolute cell is rebuilt from its position
        self.client.float_drag_to(lx + self.x, ly + self.y)

    def on_release(self, app, lx, ly):
        self.client.float_drag_end(lx + self.x, ly + self.y)


class FloatClient(object):
    """Handlers and state of the floating layer (a mixin of
    ``client_app.ClientApp``)."""

    fdrag = None                    # {"pane", "mode", "at", "rect", "sent", "last", "timer"}

    # ---- widgets ------------------------------------------------------------------
    def float_widgets(self, views):
        """The widget list: borders, tiled views, then each floating pane's
        frame and view in z order, then the status line."""
        lay = self.layout
        if lay is None or not lay.floating:
            return [self.border] + views + [self.status]
        frames = self.__dict__.setdefault("_frames", {})
        for pid in list(frames):
            if pid not in lay.float_rects:
                del frames[pid]
        tiled = [v for v in views if v.pane not in lay.float_rects]
        out = [self.border] + tiled
        for pid in lay.floating:
            fr = frames.get(pid)
            if fr is None:
                fr = frames[pid] = FloatFrame(self, pid)
            fr.x, fr.y, fr.w, fr.h = lay.float_rects[pid]
            out.append(fr)
            v = self.views.get(pid)
            if v is not None:
                out.append(v)
        out.append(self.status)
        return out

    # ---- the mouse drag ----------------------------------------------------------------
    def float_drag_start(self, pane, mode, mx, my):
        lay = self.layout
        r = lay.float_rects.get(pane) if lay is not None else None
        if r is None:
            return
        self.fdrag = {"pane": pane, "mode": mode, "at": (mx, my), "rect": r, "sent": r,
                      "now": r, "last": 0.0, "timer": None}

    def float_drag_to(self, mx, my):
        d = self.fdrag
        lay = self.layout
        if d is None or lay is None or d["pane"] not in lay.float_rects:
            return
        new = drag_rect(d["mode"], d["rect"], mx - d["at"][0], my - d["at"][1],
                        (lay.cols, lay.rows))
        if new == d["now"]:
            return
        d["now"] = new
        lay.float_rects[d["pane"]] = tuple(new)
        v = self.views.get(d["pane"])
        if v is not None:
            v.x, v.y, v.w, v.h = lay.view_rect(d["pane"])
        self._place_chrome()                # the frame and the view follow the pointer
        now = time.monotonic()
        wait = DRAG_INTERVAL - (now - d["last"])
        if wait <= 0:
            self.float_drag_flush()
        elif d["timer"] is None:
            d["timer"] = self.call_later(wait, self.float_drag_flush)

    def float_drag_flush(self):
        """Send the rectangle the drag has reached (at most one command per
        ``DRAG_INTERVAL``)."""
        d = self.fdrag
        if d is None:
            return
        if d["timer"] is not None:
            d["timer"].cancel()
            d["timer"] = None
        new = d["now"]
        if list(new) == list(d["sent"]):
            return
        if d["mode"] == "move":
            self.command("float-move", {"pane": d["pane"], "x": new[0], "y": new[1]})
        else:
            self.command("float-resize", {"pane": d["pane"], "x": new[0], "y": new[1],
                                          "w": new[2], "h": new[3]})
        d["sent"] = new
        d["last"] = time.monotonic()

    def float_drag_end(self, mx, my):
        if self.fdrag is None:
            return
        self.float_drag_to(mx, my)
        self.float_drag_flush()
        self.fdrag = None

    def float_drag_cancel(self):
        d = self.fdrag
        if d is not None and d["timer"] is not None:
            d["timer"].cancel()
        self.fdrag = None

    # ---- commands -------------------------------------------------------------------------
    def float_adopt(self, lay):
        """A LAYOUT arrived while a frame is dragged: the rectangle the
        pointer holds stays (the server's is a step behind)."""
        d = self.fdrag
        if d is not None and d["pane"] in lay.float_rects:
            lay.float_rects[d["pane"]] = tuple(d["now"])

    def float_active(self):
        """The active pane's id when it is floating, else 0."""
        lay = self.layout
        return self.active_pane if lay is not None and self.active_pane in lay.float_rects else 0

    def cmd_float_new(self, cwd=None):
        lay = self.layout
        if lay is None:
            return
        self.command("float", P.spawn_args(cwd=cwd, window=lay.window_id, inherit=cwd is None))

    def _popup(self, keep):
        lay = self.layout
        if lay is None:
            return
        text = self.input_box("Popup", "Command to run (words as a shell would split them,\n"
                                       "no pipes or variables; empty: a shell):", "")
        if text is None:
            return
        args = P.spawn_args(window=lay.window_id, inherit=True, keep=bool(keep))
        text = text.strip()
        if text:
            try:
                args["command"] = shlex.split(text)
            except ValueError as e:
                self.toast("not a command: %s" % e, "danger", 4)
                return
        self.command("popup", args)

    def cmd_popup(self):
        self._popup(False)

    def cmd_popup_keep(self):
        self._popup(True)

    def cmd_float_pane(self):
        """The active pane floats, or (when it floats) sinks into the tiles."""
        if not self.active_pane:
            return
        self.command("sink-pane" if self.float_active() else "float-pane",
                     {"pane": self.active_pane})

    def cmd_float_toggle(self):
        lay = self.layout
        if lay is None:
            return
        self.command("float-toggle", {"window": lay.window_id},
                     lambda res: self.flash("floating panes %s" % (
                         "hidden" if res.get("hidden") else "shown")))

    def cmd_float_move(self, dx, dy):
        pane = self.float_active()
        if pane:
            self.command("float-move", {"pane": pane, "dx": dx * MOVE_STEP[0],
                                        "dy": dy * MOVE_STEP[1]})

    def dead_float_key(self, pane, key):
        """A floating pane whose command ended (a popup kept open): Escape,
        q or Enter closes it. True when the key was taken."""
        lay = self.layout
        if (lay is None or pane not in lay.float_rects or key not in ("ESCAPE", "q", "ENTER")
                or not lay.flags(pane) & P.PF_DEAD or self.readonly):
            return False
        self.command("kill-pane", {"pane": pane})
        return True
