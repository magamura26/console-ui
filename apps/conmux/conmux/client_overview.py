"""The overview on the client (X7.11): every window of the session as a
live thumbnail on one screen.

The server draws the thumbnails (``conmux.overview``: each pane reduced to
braille dots, 2 x 4 cells per glyph) and sends them as EXT ``overview`` at
2 Hz while this panel is open (``overview-open {w, h}``); this module sizes
the grid to the screen, asks, paints what comes, and lets the user pick:

    arrows       move over the thumbnails        Enter, click   go to that window
    Home / End   first / last window             Esc, q         close
    0-9          the window with that index      Tab            next window

The active window is drawn with a double border and ``*``; the selected one
in the accent colour; the active pane of each window in the accent colour
too. A window's number and name stand under its thumbnail. A file-manager
pane has no dots: the server sends a label (``files``) for its place. A
read-only client may look and cannot switch windows (Enter closes).

Nothing is asked and no timer is armed while the panel is closed.
"""
import math

from conmux import overview as _ov
from conmux import proto as P

__all__ = ["OverviewClient", "OverviewPanel", "fit", "overview"]

#: cells between two thumbnails (columns, rows)
GAP = (2, 1)
#: rows above (title) and below (hints) the grid
TOP, BOTTOM = 1, 1


def fit(n, avail, aspect):
    """``(columns, W, H)`` for ``n`` thumbnails in ``avail`` ``(cols, rows)``
    cells: the most columns-by-rows grid whose thumbnails (``W`` x ``H``
    glyphs plus a one-cell box and a name row) are as large as they can be
    with the window's shape (``aspect`` = window rows / columns); when they
    cannot all fit at the smallest size the grid scrolls."""
    aw, ah = avail
    best = None
    for k in range(1, max(1, n) + 1):
        rows_n = int(math.ceil(n / float(k)))
        cw = (aw + GAP[0]) // k - GAP[0]
        W = min(_ov.W_MAX, cw - 2)
        if W < _ov.W_MIN:
            break
        H = max(_ov.H_MIN, min(_ov.H_MAX, int(round(W * aspect))))
        need = rows_n * (H + 3) + (rows_n - 1) * GAP[1]
        if need <= ah and (best is None or W > best[1]):
            best = (k, W, H)
        elif need > ah:
            # too tall: the same width at the height that fits
            Hf = min(H, (ah - (rows_n - 1) * GAP[1]) // rows_n - 3)
            if Hf >= _ov.H_MIN:
                Wf = min(W, int(Hf / aspect) if aspect else W)
                if Wf >= _ov.W_MIN and (best is None or Wf > best[1]):
                    best = (k, Wf, Hf)
    if best is None:
        k = max(1, min(n, max(1, (aw + GAP[0]) // (_ov.W_MIN + 2 + GAP[0])), 4))
        return k, _ov.W_MIN, _ov.H_MIN
    return best


class OverviewClient(object):
    """The messages and the reconnect of the overview (a mixin of
    ``client_app.ClientApp``)."""

    ov_panel = None             # the open OverviewPanel
    ov_data = None              # the last decoded message

    def on_ext(self, name, body):
        """An EXT message from the server."""
        if name == "overview":
            try:
                data = _ov.decode(body)
            except ValueError:
                return
            if self.ov_panel is not None:           # one in flight after the panel closed: dropped
                self.ov_data = data
                self.ov_panel.arrived()

    def overview_reconnected(self):
        """The connection came back (a restarted server): ask again."""
        if self.ov_panel is not None:
            self.ov_panel.requested = None
            self.ov_panel.ask()

    def cmd_overview(self):
        OverviewPanel(self).run()


def overview(app):
    """The overview (View > Overview)."""
    app.cmd_overview()


class OverviewPanel(object):
    def __init__(self, app):
        self.app = app
        self.sel = 0                # selected window id
        self.top = 0                # first grid row shown
        self.requested = None       # (w, h) of the last overview-open
        self.k = 1                  # columns of the grid
        self.open = False
        self.cells = []             # [(x0, y0, window id)] of the last paint, for the mouse
        lay = app.layout
        self.sel = lay.window_id if lay is not None else 0

    # ---- asking ---------------------------------------------------------------------------
    def want(self):
        """The thumbnail size for this screen and these windows."""
        app = self.app
        lay = app.layout
        n = max(1, len(lay.windows)) if lay is not None else 1
        scr = app.screen
        aspect = (lay.rows / float(lay.cols)) if lay is not None and lay.cols else 0.3
        k, W, H = fit(n, (max(1, scr.cols - 2), max(1, scr.rows - app.status_rows - TOP - BOTTOM)), aspect)
        return W, H

    def ask(self):
        w, h = self.want()
        if self.requested == (w, h):
            return
        from conmux.client_overlays import ask
        if ask(self.app, "overview-open", {"w": w, "h": h}, self.got):
            self.requested = (w, h)

    def got(self, ok, res):
        if not ok and self.open:
            self.app.toast("overview: %s" % (res.get("message") or res.get("error")), "danger", 4)
            self.requested = None

    def arrived(self):
        self.app.invalidate()

    # ---- running --------------------------------------------------------------------------
    def run(self):
        app = self.app
        if app.layout is None or app.ov_panel is not None:
            return
        app.ov_panel = self
        self.open = True
        self.ask()
        try:
            res = app.modal(self.handle, self.draw)
        finally:
            self.open = False
            app.ov_panel = None
            app.ov_data = None
            self.close_request()
        if res:
            if app.readonly:
                app.toast("read-only: the window is not switched", "info", 3)
            else:
                app.select_window(res)

    def close_request(self):
        app = self.app
        c = app.conn
        if c is None or c.closed:
            return
        from conmux.client_conn import ServerGone
        try:
            c.command("overview-close", {})
        except (ServerGone, P.ProtocolError):
            return
        app._after_send()

    # ---- geometry --------------------------------------------------------------------------
    def windows(self):
        d = self.app.ov_data
        return d["windows"] if d else []

    def index_of(self, wid):
        for i, w in enumerate(self.windows()):
            if w["id"] == wid:
                return i
        return 0

    def move(self, di, dj=0):
        ws = self.windows()
        if not ws:
            return
        i = self.index_of(self.sel)
        k = max(1, self.k)
        row, col = divmod(i, k)
        if dj:
            row = max(0, min((len(ws) - 1) // k, row + dj))
            i = min(len(ws) - 1, row * k + col)
        if di:
            i = max(0, min(len(ws) - 1, i + di))
        self.sel = ws[i]["id"]

    # ---- events ----------------------------------------------------------------------------
    def handle(self, ev):
        app = self.app
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN" and (len(ev) < 4 or ev[3] in (0, None)):
                for x0, y0, cw, ch, wid in self.cells:
                    if x0 <= ev[1] < x0 + cw and y0 <= ev[2] < y0 + ch:
                        return wid
            elif ev[0] == "MOUSE_WHEEL_UP":
                self.top = max(0, self.top - 1)
            elif ev[0] == "MOUSE_WHEEL_DOWN":
                self.top += 1
            return app._CONTINUE
        if ev in ("ESCAPE", "q", "Q"):
            return None
        ws = self.windows()
        if ev == "ENTER":
            return self.sel or None
        if ev == "LEFT":
            self.move(-1)
        elif ev == "RIGHT":
            self.move(1)
        elif ev == "UP":
            self.move(0, -1)
        elif ev == "DOWN":
            self.move(0, 1)
        elif ev in ("TAB", "BACKTAB"):
            self.move(1 if ev == "TAB" else -1)
        elif ev == "HOME" and ws:
            self.sel = ws[0]["id"]
        elif ev == "END" and ws:
            self.sel = ws[-1]["id"]
        elif isinstance(ev, str) and len(ev) == 1 and ev.isdigit():
            for w in ws:
                if w.get("index") == int(ev):
                    self.sel = w["id"]
                    break
        app.invalidate()
        return app._CONTINUE

    # ---- drawing ---------------------------------------------------------------------------
    def draw(self, scr):
        app = self.app
        self.ask_if_resized(scr)
        cols, rows = scr.cols, scr.rows - app.status_rows
        scr.fill(0, 0, cols, rows, " ", "text", "winBg2")
        lay = app.layout
        name = lay.session_name if lay is not None else ""
        scr.text(1, 0, " Overview: session %s " % name, "accent", "winBg2", 1, clip=max(0, cols - 2))
        hint = "arrows: move   Enter: go to the window   Esc: close"
        if app.readonly:
            hint += "   (read-only)"
        scr.text(1, rows - 1, hint, "textMuted", "winBg2", clip=max(0, cols - 2))
        d = app.ov_data
        self.cells = []
        if d is None or not d["windows"]:
            scr.text(2, 2, "asking the server ...", "textMuted", "winBg2")
            return
        W, H = d["w"], d["h"]
        ws = d["windows"]
        cw, ch = W + 2, H + 3
        k = max(1, min(len(ws), (cols - 2 + GAP[0]) // (cw + GAP[0])))
        self.k = k
        total_rows = int(math.ceil(len(ws) / float(k)))
        room = max(1, (rows - TOP - BOTTOM + GAP[1]) // (ch + GAP[1]))
        i = self.index_of(self.sel)
        srow = i // k
        self.top = max(0, min(self.top, max(0, total_rows - room)))
        if srow < self.top:
            self.top = srow
        elif srow >= self.top + room:
            self.top = srow - room + 1
        gridw = k * cw + (k - 1) * GAP[0]
        x0 = max(1, (cols - gridw) // 2)
        for n, w in enumerate(ws):
            r, c = divmod(n, k)
            if not self.top <= r < self.top + room:
                continue
            x = x0 + c * (cw + GAP[0])
            y = TOP + (r - self.top) * (ch + GAP[1])
            self.cells.append((x, y, cw, ch, w["id"]))
            self.draw_window(scr, x, y, w, W, H, w["id"] == self.sel, w["id"] == d["active"])
        if total_rows > room:
            scr.text(cols - 12, 0, " %d/%d " % (srow + 1, total_rows), "textMuted", "winBg2")

    def ask_if_resized(self, scr):
        if self.requested is not None and self.want() != self.requested:
            self.ask()

    def draw_window(self, scr, x, y, w, W, H, selected, active):
        role = "accent" if selected else ("text" if active else "border")
        scr.box(x, y, W + 2, H + 2, role, "winBg2", "double" if active else "single")
        masks = w["masks"]
        dim = "text" if active else "textMuted"
        rows = ["".join(chr(0x2800 + b) for b in masks[gy * W:(gy + 1) * W]) for gy in range(H)]
        for gy, text in enumerate(rows):
            scr.text(x + 1, y + 1 + gy, text, dim, "winBg2")
        for p in w["panes"]:
            if p["id"] == w.get("active_pane"):
                gx0, gy0, gx1, gy1 = p["r"]
                for gy in range(max(0, gy0), min(H, gy1)):
                    scr.text(x + 1 + gx0, y + 1 + gy, rows[gy][gx0:gx1], "accent", "winBg2")
        for gx, gy, text in w["labels"]:
            scr.text(x + 1 + gx, y + 1 + gy, text, "info", "winBg2")
        label = "%d:%s%s" % (w.get("index", 0), w.get("name", ""), " *" if active else "")
        if selected:
            scr.text(x, y + H + 2, label.center(W + 2)[:W + 2], "selFg", "selBg", 1)
        else:
            scr.text(x, y + H + 2, label.center(W + 2)[:W + 2], "text" if active else "textMuted",
                     "winBg2", 1 if active else 0)
