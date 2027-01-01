"""The conmux client: a console_ui ``App`` that draws the panes of one
session from the server's frames.

Imported only by ``conmux.client`` when ``new`` or ``attach`` runs (it loads
console_ui's UI). What it does with each server message:

    LAYOUT      the active window's pane rectangles, borders, status line
    PANE_ROWS   one ``cellcodec.Mirror`` per pane; the view repaints the rows
                that changed, in the same loop pass (``invalidate`` from the
                reader callback, no timer)
    TITLE       pane title (border and status line, terminal title)
    BELL        bell, window flagged when not the active one
    TOAST       toast
    PANE_EXIT   toast
    CLIPBOARD   ``App.copy`` (OSC 52 to the user's terminal)
    REPLY       the callback of the command; an error becomes a toast
    SCROLLBACK_PAGE  history lines for a scrolled-back view
    ERROR       the client ends with the server's message

Keys go to the active pane as INPUT (sequence numbered, written at once);
the prefix key and the command registry are in ``conmux.commands``.
"""
import collections
import os
import time

from console_ui import cellcodec
from console_ui.app import App
from console_ui import config as _config
from console_ui.widgets import Widget
from console_ui import clipboard as _clipboard
from console_ui.widgets_term import MirrorSource

from conmux import client_commands as _commands
from conmux import common_ui
from conmux.client_copy import PAGE_LINES, PAGES_KEPT, CopyView, PageCache  # noqa: F401
from conmux import proto as P
from conmux.client_conn import Connection, ServerGone
from conmux.client_float import FloatClient
from conmux.client_layout import Layout
from conmux.client_overview import OverviewClient
from conmux.client_polish import PolishClient, _segment
from conmux.client_x7 import X7Client
from conmux.client_x7c import CLIENT_CAPS
from conmux.replay_ui import clock as _clock

APP_NAME = "conmux"
#: console_ui.keyboard.MOD_CTRL (the client imports the keyboard module lazily)
_MOD_CTRL = 16
#: Rows the status line takes at the bottom (``attach --no-status``: none,
#: see ``ClientApp.status_rows``).
STATUS_ROWS = 1
#: Seconds a terminal resize waits before RESIZE goes to the server.
RESIZE_DEBOUNCE = 0.05
#: Shortest gap between two resize-pane commands while a border is dragged.
DRAG_INTERVAL = 0.05
#: Typeahead kept until the first LAYOUT gives the client an active pane:
#: at most this many events and this many characters (older ones dropped).
TYPEAHEAD_EVENTS = 256
TYPEAHEAD_CHARS = 4096
#: Seconds a reconnect waits for WELCOME before the client gives up.
RECONNECT_TIMEOUT = 5.0
#: A connection lost again within this many seconds of a reconnect is not
#: retried (one retry per loss, never a loop against a server that drops us).
RECONNECT_REARM = 5.0
_TOAST_ROLES = {P.TOAST_INFO: "info", P.TOAST_WARN: "warning", P.TOAST_ERROR: "danger"}
#: messages for the file manager (``client_fm``, F3)
_FM_TYPES = (P.FS_SERVER_TYPES | frozenset((P.FM_STATE,)) | P.EDIT_SERVER_TYPES
             | P.JOB_SERVER_TYPES)


def palette_from(cfg):
    """256 colours: xterm's, the first 16 replaced by ``cfg["palette"]``
    (a list of ``"#rrggbb"``) where given."""
    pal = cellcodec.xterm_palette()
    ansi = cfg.get("palette") if isinstance(cfg, dict) else None
    if isinstance(ansi, list):
        for i, c in enumerate(ansi[:16]):
            if (isinstance(c, str) and len(c) == 7 and c[0] == "#"
                    and all(ch in "0123456789abcdefABCDEF" for ch in c[1:])):
                pal[i] = c.lower()
    return pal


class PaneSource(MirrorSource):
    """A pane's mirror as the view's ``GridSource``, plus history lines
    fetched from the server in pages (``client_copy.PageCache``) while the
    view is scrolled back or in copy mode."""

    def __init__(self, pane, app, palette):
        MirrorSource.__init__(self, cellcodec.Mirror(), palette, fg="text", bg="winBg")
        self.pane = pane
        self.app = app
        self.cache = PageCache(self._request)
        self.oldest = 0
        self._pages_epoch = None
        self.stale = False                        # a frame was rejected

    def _request(self, first, count):
        conn = self.app.conn
        if conn is None or conn.closed:
            return None
        try:
            return conn.page(self.pane, first, count)
        except (ServerGone, P.ProtocolError):
            return None

    @property
    def pages(self):
        return self.cache.pages

    @property
    def history(self):
        m = self.mirror
        return max(0, m.top - self.oldest) if m.valid else 0

    def _check_pages(self):
        e = self.mirror.epoch
        if e != self._pages_epoch:
            self._pages_epoch = e
            self.cache.clear()

    def bump(self):
        """Make the views draw every row again (search hits, copy mode)."""
        self._epoch += 1

    def loading(self, line):
        return self.cache.loading(line)

    def history_row(self, line):
        self._check_pages()
        entry = self.cache.lookup(line, self.mirror.top)
        if entry is None:
            return None
        m = entry[0]
        entry[1] = cellcodec.screen_table(m.styles, self.palette, self.fg, self.bg, entry[1])
        r = m.rows[line - m.top]
        return cellcodec.expand_row(r[0], r[1], entry[1])

    def page_arrived(self, req, oldest, frame):
        """A SCROLLBACK_PAGE for this pane; True when it was one we asked for."""
        if req not in self.cache.wanted:
            return False
        self.oldest = oldest
        m = None
        if frame is not None:
            m = cellcodec.Mirror()
            try:
                m.apply(frame)
            except cellcodec.CodecError:
                m = None
        if m is None:
            self.cache.failed(req)
        else:
            self.cache.arrived(req, m.top, m.top + m.height, [m, None])
        self._epoch += 1                # the view draws again whole
        return True

    def page_failed(self, req):
        return self.cache.failed(req)


class PaneView(CopyView):
    """One pane on screen. Keys come from the app's capture (see
    ``ClientApp.handle_key``); mouse events the pane asked for are
    forwarded, the others select text or scroll the history; copy mode
    is ``client_copy.CopyView``'s."""

    def __init__(self, app, pane, source):
        CopyView.__init__(self, 0, 0, 1, 1, source=source,
                              sink=lambda ev: app.pane_event(pane, ev),
                              name="pane-%d" % pane)
        object.__setattr__(self, "client", app)
        self.pane = pane

    # ---- a rewind or replay view in the pane's place (X6.5) --------------------
    @property
    def deck(self):
        """The ``replay_ui.ReplayDeck`` shown in this pane, or None."""
        return self.client.decks.get(self.pane)

    def draw(self, scr, t, app, focused):
        d = self.deck
        want = d.source if d is not None else self.client.source(self.pane)
        if self.source is not want:
            object.__setattr__(self, "source", want)
        if d is None:
            CopyView.draw(self, scr, t, app, focused)
            return
        h = self.h
        if h < 2:
            d.draw_bar(scr, self.x, self.y, self.w)
            return
        object.__setattr__(self, "h", h - 1)    # the scrub bar takes the last row
        try:
            CopyView.draw(self, scr, t, app, focused)
        finally:
            object.__setattr__(self, "h", h)
        d.draw_bar(scr, self.x, self.y + h - 1, self.w)

    def _deck_mouse(self, kind, lx, ly, btn=0):
        d = self.deck
        d.mouse((kind, self.x + lx, self.y + ly, btn), self.x, self.y + self.h - 1, self.w)

    def on_key(self, key, app):
        d = self.deck
        if d is None:
            if self.client.dead_float_key(self.pane, key):
                return True
            if self.copy_mode and key == "O":           # X7.10: open the link under the cursor
                self.client.open_link_at_copy_cursor(self)
                return True
            return CopyView.on_key(self, key, app)
        if key in ("ESCAPE", "q"):
            self.client.close_deck(self.pane)
        else:
            d.key(key)
        return True                             # nothing reaches the pane

    def on_paste(self, text, app):
        if self.deck is not None:
            return True
        if not self.copy_mode:
            text = self.client.paste_gate(self.pane, text)     # X7.10: asks before a multi-line paste
            if text is None:
                return True
        return CopyView.on_paste(self, text, app)

    def on_drag(self, app, lx, ly):
        if self.deck is not None:
            self._deck_mouse("MOUSE_DRAG", lx, ly)
            return
        CopyView.on_drag(self, app, lx, ly)

    def on_release(self, app, lx, ly):
        if self.deck is not None:
            return
        CopyView.on_release(self, app, lx, ly)

    def on_click(self, app, lx, ly, btn=0):
        self.client.pane_clicked(self.pane)
        if self.deck is not None:
            self._deck_mouse("MOUSE_DOWN", lx, ly, btn or 0)
            return
        CopyView.on_click(self, app, lx, ly, btn)

    def on_wheel(self, d, app):
        if self.deck is not None:
            self._deck_mouse("MOUSE_WHEEL_UP" if d < 0 else "MOUSE_WHEEL_DOWN", 0, 0)
            return True
        c = self.client
        if not self.copy_mode and c.layout is not None and \
                c.layout.flags(self.pane) & (P.PF_MOUSE | P.PF_ALTSCREEN):
            at = getattr(app, "mouse_at", None) or (self.x, self.y)
            c.send_input(self.pane, ("MOUSE_WHEEL_UP" if d < 0 else "MOUSE_WHEEL_DOWN",
                                     max(0, at[0] - self.x), max(0, at[1] - self.y), None))
            return True
        return CopyView.on_wheel(self, d, app)

    def context_menu(self, app, lx, ly):
        return self.client.pane_context_menu(self.pane)


class BorderView(Widget):
    """The shared borders of the active window, the active pane's in the
    accent colour, pane titles in the border row above each pane."""

    def __init__(self, client):
        Widget.__init__(self, 0, 0, 1, 1, focusable=False, frame="none")
        object.__setattr__(self, "client", client)

    def draw(self, scr, t, app, focused):
        c = self.client
        lay = c.layout
        if lay is None:
            return
        active = c.active_pane
        maxy = app.rows - c.status_rows
        for x, y, text, hi in lay.border_runs(active):
            if y < maxy:
                scr.text(x, y, text, ("warning" if hi == 2 else "accent") if hi else "border",
                         "winBg")
        badges = dict((p, (x, y, n)) for p, x, y, n in lay.badge_spots(active))
        for p, x, y, room in lay.title_spots(active):
            title = lay.title(p)
            b = badges.get(p)
            if b is not None and b[1] == y:
                room = max(0, min(room, b[0] - x - 1))   # the badge keeps the right end
            if title and y < maxy and room > 0:
                scr.text(x, y, " %s " % title, "accent" if p == active else "textMuted",
                         "winBg", 0, clip=room, ellipsis=True)
        for p, (x, y, n) in badges.items():
            if y < maxy:
                text, status = lay.badge(p)
                scr.text(x, y, " %s " % text, "textMuted" if status is None else
                         ("success" if status == 0 else "danger"), "winBg", 0, clip=n)


class StatusLine(Widget):
    """The bottom row: session, windows (active one marked), flags, the
    active pane's title and the clock."""

    cache_draw = True

    def __init__(self, client):
        Widget.__init__(self, 0, 0, 1, 1, focusable=False, frame="none")
        object.__setattr__(self, "client", client)
        object.__setattr__(self, "spans", [])       # [(x0, x1, window id)]

    def text_parts(self):
        """``(left, windows, right)``: windows as ``[(window id, text,
        active)]``."""
        c = self.client
        lay = c.layout
        wins = []
        if lay is not None:
            zoom = lay.zoomed
            wflags = {}
            for p in lay.panes.values():
                wflags[p["window"]] = wflags.get(p["window"], 0) | p.get("flags", 0)
            for w in lay.windows:
                flag = ""
                if w["id"] == lay.window_id:
                    flag = "*" + ("Z" if zoom else "")
                elif w["id"] == c.last_window:
                    flag = "-"
                if w["id"] in c.bells:
                    flag += "!"
                if w["id"] != lay.window_id:
                    if wflags.get(w["id"], 0) & P.PF_ACTIVITY:
                        flag += "#"
                    if wflags.get(w["id"], 0) & P.PF_SILENCE:
                        flag += "~"
                wins.append((w["id"], "%d:%s%s" % (w.get("index", 0), w.get("name", ""), flag),
                             w["id"] == lay.window_id))
        left, show, right = c.status_text()     # the segments of the config (X7.10)
        return left, (wins if show else []), right

    def draw(self, scr, t, app, focused):
        x0, y, w = self.x, self.y, self.w
        scr.fill(x0, y, w, 1, " ", "accentFg", "accent")
        left, wins, right = self.text_parts()
        rx = max(x0, x0 + w - len(right) - 1)
        scr.text(rx, y, right, "accentFg", "accent", clip=max(0, x0 + w - rx))
        x = x0
        scr.text(x, y, left, "accentFg", "accent", 1, clip=max(0, rx - x))
        x += len(left)
        spans = []
        msg = getattr(app, "_flash", "")
        if msg:
            scr.text(x, y, msg, "accentFg", "accent", 1, clip=max(0, rx - x - 1),
                     ellipsis=True)
            wins = ()
        for wid, text, active in wins:
            if x + len(text) >= rx:
                break
            if active:
                scr.text(x, y, text, "selFg", "selBg", 1)
            else:
                scr.text(x, y, text, "accentFg", "accent")
            spans.append((x, x + len(text), wid))
            x += len(text) + 1
        object.__setattr__(self, "spans", spans)

    def on_click(self, app, lx, ly, btn=0):
        for a, e, wid in self.spans:
            if a <= self.x + lx < e:
                self.client.select_window(wid)
                return


#: the segments drawn without a status line: state that changes what a key does
_MARKS = ("prefix", "copy", "sync", "ro", "rec")


class ClientApp(X7Client, FloatClient, OverviewClient, PolishClient, App):
    """The client (see the module text). ``conn`` is a connected
    ``client_conn.Connection`` after its handshake."""

    fps = 60
    idle_repaint = "auto"
    capture_modals = True
    chrome = "none"
    paste = True
    hover = False
    #: Nothing in the client needs a periodic tick: the socket, the
    #: terminal and the timers (the clock once a minute) wake the loop.
    tick_interval = 3600.0
    #: The logo of the About box (``console_ui.logo``).
    LOGO = "CONMUX"
    LOGO_PICTURE = True

    #: Rows of the terminal the status line takes (HELLO ``status_rows``);
    #: 0: no status line (``set_status_rows``).
    status_rows = STATUS_ROWS

    def __init__(self, conn=None, transport=None, cols=None, rows=None, cfg=None,
                 readonly=False, theme="syard"):
        App.__init__(self, cols=cols, rows=rows, theme=theme, title="conmux",
                     transport=transport)
        self.intro = None
        self.intro_fade = False
        self.cfg = dict(_config.load(app=APP_NAME) if cfg is None else cfg)
        self.ansi = palette_from(self.cfg)
        self.conn = conn
        self.readonly = bool(readonly)
        self.layout = None
        self.sources = {}           # pane id -> PaneSource
        self.views = {}             # pane id -> PaneView (active window)
        self.active_pane = 0
        self.last_window = 0
        self.bells = set()          # window ids with a bell not yet seen
        self.prefix_pending = False
        self.exit_message = None
        self.exit_status = 0
        self.stats = {}
        self.border = BorderView(self)
        self.status = StatusLine(self)
        self.widgets = [self.border, self.status]
        self.focus_list = []
        self.key_capture = self._key_capture
        self.mouse_capture = self._mouse_capture
        self.on_resize = self._on_resize
        self._clock = None
        self._resize_timer = None
        self._flush_timer = None
        self._sent_size = None
        self._title = None
        self.typeahead = collections.deque()    # keys and pastes before the first layout
        self._typeahead_chars = 0
        self._handshaking = None    # the reason the old connection went, while reconnecting
        self._hs_timer = None
        self._retried_at = None     # time of the last reconnect
        self.reconnects = 0
        self.decks = {}             # pane id -> replay_ui.ReplayDeck (rewind, replay)
        self.session_recording = None   # session id of a session recording we started
        self.stopped = []           # record-stop results (file infos), newest last
        self.saved = []             # save-replay paths, newest last
        self._place_chrome()
        self.setup()
        from conmux.client_fm import FmClient
        #: file-manager panes (F3): ``client_fm.FmClient``
        self.fm = FmClient(self)
        self.polish_init()              # X7.10: the theme and the panes' colours from the config

    def setup(self):
        """The command registry with the bindings from the config."""
        self.registry = _commands.Registry(_commands.default_commands(), self.cfg)
        self._repeat_until = 0.0
        self.menubar = []
        self.actions.add("app.quit", lambda *_: self.run_command("detach"), priority=20)

    # ---- start / stop -------------------------------------------------------------
    def client_size(self):
        """The terminal size sent in HELLO and RESIZE; the server takes
        ``status_rows`` (HELLO ``status_rows``) off it, so LAYOUT ``size``
        is the area the panes are drawn in."""
        return max(1, self.cols), max(1, self.rows)

    def set_status_rows(self, rows):
        """1: the status line; 0: none, the panes take its row. Call before
        the handshake, which tells the server the number."""
        self.status_rows = rows
        self.status.hidden = not rows
        self._place_chrome()

    def _draw_status(self, scr):
        """Without a status line: its message and marks over the last row,
        only while there is something to say. Drawn here, not by a widget, so
        the mouse reaches the pane underneath, and below toasts and dialogs."""
        if self.status_rows:
            return
        y = scr.rows - 1
        marks = " ".join(t for t in (_segment(self, {}, m) for m in _MARKS) if t)
        rx = scr.cols
        if marks:
            marks = " %s " % marks
            rx = max(0, scr.cols - len(marks))
            scr.text(rx, y, marks, "accentFg", "accent", 1, clip=scr.cols - rx)
        if self._flash:
            scr.fill(0, y, rx, 1, " ", "accentFg", "accent")
            scr.text(0, y, self._flash, "accentFg", "accent", 1, clip=max(0, rx - 1),
                     ellipsis=True)

    #: ``(pane, line, col)`` a global search result waits to be shown at
    #: (``client_overlays.jump_to``): done when the pane's frame is there
    jump_target = None

    #: ``(name, args)`` of a command sent by ``start()`` (``new`` after a
    #: HELLO with ``new: true``); an error reply ends the client.
    startup = None

    def start(self):
        """Watch the socket, handle what the handshake left buffered and
        start the clock. Call before ``run()``."""
        self._sent_size = self.client_size()
        self.add_reader(self.conn.sock, self.on_readable)
        if self.status_rows:                  # the clock is on the status line only
            self._schedule_clock()
        if self.startup is not None:
            name, args = self.startup

            def done(ok, result):
                if not ok:
                    self.lost("%s: %s" % (name, result.get("message") or result.get("error")))
            try:
                self.conn.command(name, args, done)
            except (ServerGone, P.ProtocolError) as e:
                self.lost(getattr(e, "reason", None) or str(e))
        self.on_readable()

    def run_client(self):
        """``start()``, ``run()``; returns the exit status. The terminal is
        restored when this returns; ``exit_message`` is the line to print."""
        self.start()
        try:
            self.run()
        finally:
            self.stop()
        return self.exit_status

    def stop(self):
        fm = getattr(self, "fm", None)
        if fm is not None:
            fm.remote.close_all()           # F7.8: links to other hosts, transfers (journals stay)
        if self._clock is not None:
            self._clock.cancel()
        for pane in list(self.decks):
            self.close_deck(pane, reply=False)
        if self._hs_timer is not None:
            self._hs_timer.cancel()
            self._hs_timer = None
        c = self.conn
        if c is not None and not c.closed:
            try:
                self.remove_reader(c.sock)
            except (OSError, ValueError):
                pass
            if self.exit_message is None:
                try:
                    c.detach()
                except (ServerGone, P.ProtocolError):
                    pass
            c.close()

    def end(self, message, status=1):
        """Quit with ``message`` (printed once the terminal is restored)."""
        if self.exit_message is None:
            self.exit_message = message
            self.exit_status = status
        self.quit()

    def _drop_conn(self):
        c = self.conn
        if c is not None and not c.closed:
            try:
                self.remove_reader(c.sock)
            except (OSError, ValueError):
                pass
            c.closed = True
            try:
                c.sock.close()
            except OSError:
                pass

    def lost(self, reason, retry=False):
        """The connection is gone: ``reason`` is the line to print. With
        ``retry`` (the socket ended without an ERROR from the server) the
        client first tries once to connect again and resume its session."""
        self._drop_conn()
        if retry and self._reconnect(reason):
            return
        if self._hs_timer is not None:
            self._hs_timer.cancel()
            self._hs_timer = None
        self._handshaking = None
        self.end("conmux: %s" % reason, 1)

    # ---- reconnect ------------------------------------------------------------------
    def _reconnect(self, reason):
        """One new connection to the same socket, HELLO for the same
        session, from inside the loop: no sleep, no blocking wait for the
        answer (WELCOME arrives in ``on_readable``). False when nothing
        listens there any more (the server is really gone) or when this
        loss follows a reconnect too closely."""
        old = self.conn
        path = getattr(old, "path", None) if old is not None else None
        now = time.monotonic()
        if (path is None or self.exit_message is not None or self._handshaking is not None
                or (self._retried_at is not None and now - self._retried_at < RECONNECT_REARM)):
            return False
        self._retried_at = now
        session = None
        if self.layout is not None:
            session = self.layout.session_name
        elif old is not None:
            session = (old.welcome or {}).get("session")
        if not session:
            return False
        try:
            conn = Connection.connect(path, timeout=2.0)
        except OSError:
            return False
        try:
            conn.start_handshake(size=self.client_size(), session=session,
                                 readonly=self.readonly, status_rows=self.status_rows,
                                 caps=P.CAP_FS | P.CAP_JOBS | CLIENT_CAPS)
        except ServerGone:
            conn.close(0)
            return False
        self.conn = conn
        self._handshaking = reason
        self._sent_size = self.client_size()
        self._hs_timer = self.call_later(RECONNECT_TIMEOUT, self._reconnect_expired)
        self.add_reader(conn.sock, self.on_readable)
        return True

    def _reconnect_expired(self):
        self._hs_timer = None
        if self._handshaking is not None:
            self.lost(self._handshaking)

    def _welcome(self, mtype, payload):
        """The first message on a reconnected socket."""
        reason = self._handshaking
        self._handshaking = None
        if self._hs_timer is not None:
            self._hs_timer.cancel()
            self._hs_timer = None
        try:
            info = self.conn.accept_welcome(mtype, bytes(payload))
        except P.ProtocolError:
            self.lost(reason)
            return
        if not info.get("session"):
            self.lost(reason)
            return
        self.reconnects += 1
        for src in self.sources.values():
            src.stale = False           # the new connection starts with keyframes
        self.fm.reconnected()           # listings and watches were the old connection's
        self.overview_reconnected()
        self.flash("reconnected")

    # ---- timers ---------------------------------------------------------------------
    def _schedule_clock(self):
        """The status-line clock: one timer aimed just past the next minute
        boundary, so an idle client wakes once a minute."""
        delay = 60.0 - (time.time() % 60.0) + 0.02
        self._clock = self.call_later(delay, self._clock_tick)

    def _clock_tick(self):
        self.status.invalidate(self)
        self._schedule_clock()

    def flash(self, msg):
        """The message shows in the status line until the next key."""
        App.flash(self, msg)
        self.status.invalidate(self)

    def toast(self, text, role="info", secs=3):
        App.toast(self, text, role, secs)
        # No periodic tick: wake when it is due to go away.
        self.call_later(max(0.0, float(secs)) + 0.05, self.invalidate)

    # ---- socket ---------------------------------------------------------------------
    def on_readable(self):
        """Reader callback: every message that has arrived, then one paint
        in this same pass."""
        c = self.conn
        if c is None or c.closed:
            return
        try:
            for mtype, payload in c.messages():
                if self._handshaking is not None:
                    self._welcome(mtype, payload)
                else:
                    self.handle_message(mtype, payload)
                if c.closed or c is not self.conn:
                    return
        except ServerGone as e:
            self.lost(e.reason, retry=True)
        except P.ProtocolError as e:
            self.lost("protocol error from the server: %s" % e)
        self._after_send()

    def handle_message(self, mtype, payload):
        if mtype == P.PANE_ROWS:
            pane, frame = P.decode_pane_rows(payload)
            self.pane_rows(pane, frame)
        elif mtype == P.LAYOUT:
            self.set_layout(P.decode_layout(payload))
        elif mtype == P.TITLE:
            pane, title = P.decode_title(payload)
            self.set_title_of(pane, title)
        elif mtype == P.BELL:
            self.pane_bell(P.decode_bell(payload))
        elif mtype == P.TOAST:
            level, pane, text = P.decode_toast(payload)
            self.toast(text, _TOAST_ROLES.get(level, "info"), 4 if level else 3)
        elif mtype == P.PANE_EXIT:
            pane, status = P.decode_pane_exit(payload)
            how = "signal %d" % -status if status < 0 else "status %d" % status
            self.toast("pane %d exited (%s)" % (pane, how), "warning" if status else "info")
        elif mtype == P.CLIPBOARD:
            pane, target, data = P.decode_clipboard(payload)
            self.copy(data.decode("utf-8", "replace"))
        elif mtype == P.REPLY:
            req, ok, _result = self.conn.reply(payload)
            if not ok:
                for src in self.sources.values():
                    if src.page_failed(req):  # a page outside the history
                        break
        elif mtype == P.SCROLLBACK_PAGE:
            req, pane, oldest, frame = P.decode_scrollback_page(payload)
            src = self.sources.get(pane)
            if src is not None and src.page_arrived(req, oldest, frame):
                self.invalidate()
        elif mtype == P.STATS:
            self.stats = P.decode_stats(payload)
        elif mtype == P.ERROR:
            code, message, _details = P.decode_error(payload)
            if code == P.E_SHUTDOWN:
                self.lost("the server exited (%s)" % message)
            elif code == P.E_DETACHED:
                self._drop_conn()
                self.end("[%s]" % message, 0)
            else:
                self.lost("server error: %s" % message)
        elif mtype == P.WELCOME:
            raise P.ProtocolError("a second WELCOME")
        elif mtype in _FM_TYPES:
            self.fm.on_message(mtype, payload)
        elif mtype == P.EXT:
            name, body = P.decode_ext(payload)
            self.on_ext(name, body)         # "overview" (X7.11); other names are ignored

    def source(self, pane):
        src = self.sources.get(pane)
        if src is None:
            src = self.sources[pane] = PaneSource(pane, self, self.ansi)
        return src

    def pane_rows(self, pane, frame):
        src = self.source(pane)
        try:
            src.mirror.apply(frame)
        except cellcodec.CodecError:
            if not src.stale:
                src.stale = True
                # protocol gap: no message asks for a keyframe; try a
                # command the server may know, without a reply
                try:
                    self.conn.command("refresh-client", {"pane": pane})
                except P.ProtocolError:
                    pass
            return
        src.stale = False
        if self.jump_target is not None:
            from conmux import client_overlays
            client_overlays.try_jump(self)
        # a frame that acknowledges keys of ours (each key once) is painted
        # at once, not held by the fps cap: the server sends it at once too
        echo = self.conn.latency.acked(pane, src.mirror.ack) > 0
        v = self.views.get(pane)
        if v is not None:
            self.invalidate(now=echo)
            if v.copy_mode:
                self.status.invalidate(self)        # the count of new lines

    def _after_send(self):
        """Queued output: try again on a short timer until it is out (the
        loop watches the socket for reading only)."""
        c = self.conn
        if c is None or c.closed or not c.pending or self._flush_timer is not None:
            return
        # (F7.8: a backlog of more than 64 KiB, a copy between hosts writing 1 MiB messages, is
        # tried again after 1 ms: at 5 ms a socket buffer of 200 KiB would cap it at 40 MB/s)
        self._flush_timer = self.call_later(0.001 if c.writer.queued > 65536 else 0.005,
                                            self._flush_again)

    def _flush_again(self):
        self._flush_timer = None
        try:
            self.conn.flush()
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return
        self._after_send()

    # ---- layout -------------------------------------------------------------------
    def set_layout(self, obj):
        old = self.layout
        lay = Layout(obj)
        self.float_adopt(lay)
        if old is not None and old.window_id != lay.window_id:
            self.last_window = old.window_id
        self.layout = lay
        self.session_theme(lay)         # the session's own theme (client_polish)
        self.bells.discard(lay.window_id)
        for pane in list(self.sources):
            if pane not in lay.panes:
                del self.sources[pane]
        for pane in list(self.decks):
            if pane not in lay.panes:
                self.close_deck(pane)
        self.fm.layout_changed(lay)
        views = {}
        for pane in lay.order + lay.floating:
            rect = lay.view_rect(pane)
            if rect is None:
                continue
            v = self.views.get(pane)
            if v is None:
                if lay.panes.get(pane, {}).get("kind") == "fm":
                    v = self.fm.make_view(pane, self.source(pane))
                else:
                    v = PaneView(self, pane, self.source(pane))
            x, y, w, h = rect
            v.x, v.y, v.w, v.h = x, y, w, h
            views[pane] = v
        self.views = views
        self.active_pane = lay.active_pane
        self._place_chrome()
        self._update_title()
        if self.typeahead and self.active_pane:
            self._send_typeahead()

    # ---- typeahead ------------------------------------------------------------------
    def _queue_typeahead(self, ev):
        """Keep a key or paste typed before there is a pane to send it to."""
        n = len(ev[1]) if isinstance(ev, tuple) else len(ev)
        self.typeahead.append(ev)
        self._typeahead_chars += n
        while self.typeahead and (len(self.typeahead) > TYPEAHEAD_EVENTS
                                  or self._typeahead_chars > TYPEAHEAD_CHARS):
            old = self.typeahead.popleft()
            self._typeahead_chars -= len(old[1]) if isinstance(old, tuple) else len(old)

    def _send_typeahead(self):
        pane = self.active_pane
        while self.typeahead:
            self.send_input(pane, self.typeahead.popleft())
        self._typeahead_chars = 0

    def _dispatch_paste(self, text):
        if self.active_view is None and self.overlay is None:
            self._queue_typeahead(("PASTE", text))
            return
        App._dispatch_paste(self, text)

    def _place_chrome(self):
        self.border.x, self.border.y = 0, 0
        self.border.w, self.border.h = self.cols, max(0, self.rows - self.status_rows)
        self.status.x, self.status.y = 0, self.rows - self.status_rows
        self.status.w, self.status.h = self.cols, self.status_rows
        views = list(self.views.values())
        self.widgets = self.float_widgets(views)
        self.focus_list = views
        v = self.views.get(self.active_pane)
        if v is not None:
            self._focus_widget(v)
        self.status.invalidate()
        self.invalidate()

    def set_active(self, pane):
        """Show ``pane`` as active at once (the server's LAYOUT confirms)."""
        lay = self.layout
        if lay is None or (pane not in lay.rects and pane not in lay.float_rects):
            return
        self.active_pane = pane
        lay.raise_float(pane)
        if lay.window is not None:
            lay.window["active_pane"] = pane
        self._place_chrome()
        self._update_title()

    def set_title_of(self, pane, title):
        lay = self.layout
        if lay is not None and pane in lay.panes:
            lay.panes[pane]["title"] = title
            self.status.invalidate()
            self.invalidate()
            if pane == self.active_pane:
                self._update_title()

    def _update_title(self):
        lay = self.layout
        if lay is None:
            return
        t = lay.title(self.active_pane)
        title = "%s: %s" % (lay.session_name, t) if t else lay.session_name
        if title != self._title:
            self._title = title
            try:
                self.set_title(title)
            except (OSError, ValueError):
                pass

    def pane_bell(self, pane):
        lay = self.layout
        if lay is None:
            return
        p = lay.panes.get(pane)
        if p is not None and p.get("window") != lay.window_id:
            self.bells.add(p["window"])
            self.status.invalidate(self)
        self.bell()

    # ---- input ----------------------------------------------------------------------
    @property
    def active_view(self):
        return self.views.get(self.active_pane)

    def send_input(self, pane, event):
        if self.readonly or self.conn is None or self.conn.closed or self._handshaking is not None:
            return False
        try:
            self.conn.send_input(pane, event)
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return False
        except P.ProtocolError:
            return False                # e.g. a key name longer than 64 bytes
        self._after_send()
        return True

    def command(self, name, args=None, on_done=None):
        """COMMAND to the server; an error REPLY becomes a toast, an ok
        one calls ``on_done(result)``."""
        if self.conn is None or self.conn.closed:
            return

        def done(ok, result):
            if ok:
                if on_done is not None:
                    on_done(result)
            else:
                self.toast("%s: %s" % (name, result.get("message") or result.get("error")),
                           "danger", 4)
        try:
            self.conn.command(name, args or {}, done)
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return
        except P.ProtocolError as e:
            self.toast("%s: %s" % (name, e), "danger", 4)
            return
        self._after_send()

    def pane_event(self, pane, ev):
        """The views' sink: keys and pastes always go to the pane, mouse
        events only when its program asked for them (LAYOUT flags)."""
        if isinstance(ev, str) or ev[0] == "PASTE":
            self.send_input(pane, ev)
            return True
        flags = self.layout.flags(pane) if self.layout is not None else 0
        kind = ev[0]
        if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            want = flags & (P.PF_MOUSE | P.PF_ALTSCREEN)
        else:
            want = flags & P.PF_MOUSE
        if not want:
            return False
        self.send_input(pane, ev)
        return True

    def prefix_label(self):
        return _commands.key_text(self.registry.prefix)

    def _key_capture(self, app, key):
        if self.overlay is not None or self._bar_open is not None:
            return key                  # a dialog or menu is open: its key
        self.handle_key(key)
        return None                     # never the App's own bindings

    def handle_key(self, key):
        """A key from the terminal. After the prefix: its command (the
        prefix again sends a literal prefix to the pane); a global key: its
        command; anything else (Ctrl+C, Ctrl+Q and Escape included): the
        active pane, as INPUT."""
        reg = self.registry
        if self._flash:
            self.flash("")
        if self.prefix_pending:
            self.prefix_pending = False
            self.status.invalidate(self)
            if key == reg.prefix:
                self.run_command("send-prefix")
                return
            cid = reg.prefix_table().get(key)
            if cid is not None:
                self.run_command(cid)
            elif key != "ESCAPE":
                self.flash("no binding for %s %s" % (self.prefix_label(),
                                                     _commands.key_text(key)))
            return
        if self._repeat_until:
            if time.monotonic() < self._repeat_until:
                cid = reg.prefix_table().get(key)
                cmd = reg.get(cid) if cid else None
                if cmd is not None and cmd.repeat:
                    self.run_command(cid)
                    return
            self._repeat_until = 0.0
        if key == reg.prefix:
            self.prefix_pending = True
            self.status.invalidate(self)
            return
        cid = reg.global_table().get(key)
        if cid is not None:
            self.run_command(cid)
            return
        v = self.active_view
        if v is not None:
            v.on_key(key, self)
        else:
            self._queue_typeahead(key)          # no pane yet: sent with the first layout

    def run_command(self, cid):
        """Run registry command ``cid`` (a toast when it is not available)."""
        cmd = self.registry.get(cid)
        if cmd is None:
            return False
        if not cmd.enabled(self):
            self.toast("%s: not available" % cmd.plain_label, "warning", 2)
            return False
        cmd.handler(self)
        self._repeat_until = (time.monotonic() + self.registry.REPEAT_SECS
                              if cmd.repeat else 0.0)
        self.invalidate()
        return True

    # ---- commands (the registry's handlers) -----------------------------------------
    def not_yet(self, what):
        self.toast("%s: not available yet" % what, "warning", 2)

    def window_by_index(self, n):
        lay = self.layout
        if lay is None:
            return None
        return next((w for w in lay.windows if w.get("index", 0) == n), None)

    def _spawn(self, name, **extra):
        self.command(name, P.spawn_args(**extra))

    def cmd_new_window(self):
        self._spawn("new-window")

    def cmd_split(self, direction):
        self._spawn("split", dir=direction, pane=self.active_pane)

    def cmd_filemanager(self, window=True):
        """A file-manager pane (F3): a new window, or the active pane split
        left/right; both panels start in this client's directory."""
        if not self.fm.available:
            self.toast("the server has no file manager (no CAP_FS)", "warning", 3)
            return
        args = P.spawn_args(window=bool(window))
        if not window:
            args.update(pane=self.active_pane, dir="h")
        self.command("fm-new", args)

    def cmd_kill_pane(self):
        if self.active_pane:
            self.command("kill-pane", {"pane": self.active_pane})

    def cmd_kill_window(self):
        if self.layout is not None:
            self.command("kill-window", {"window": self.layout.window_id})

    def cmd_select_direction(self, direction):
        lay = self.layout
        if lay is None:
            return
        at = None
        r = lay.rects.get(self.active_pane)
        src = self.sources.get(self.active_pane)
        if r is not None and src is not None and src.mirror.valid:
            cx, cy = src.mirror.cursor[:2]
            at = r[1] + cy if direction in ("left", "right") else r[0] + cx
        self.select_pane(lay.neighbour(self.active_pane, direction, at))

    def cmd_next_pane(self):
        lay = self.layout
        order = lay.cycle() if lay else []
        if len(order) > 1 and self.active_pane in order:
            self.select_pane(order[(order.index(self.active_pane) + 1) % len(order)])

    def cmd_window_step(self, d):
        self.command("select-window", {"delta": d})

    def cmd_last_window(self):
        self.command("select-window", {"last": True})

    def cmd_select_window_index(self, n):
        self.command("select-window", {"index": n})

    def cmd_choose_session(self):
        """list-sessions, pick one, attach-session."""
        def got(result):
            sessions = [s for s in result.get("sessions", []) if isinstance(s, dict)]
            if not sessions:
                return
            cur = self.layout.session_id if self.layout is not None else 0
            items = ["%s  (%d windows%s)" % (s.get("name"), s.get("windows", 0),
                                             ", this one" if s.get("id") == cur else "")
                     for s in sessions]
            sel = next((i for i, s in enumerate(sessions) if s.get("id") == cur), 0)
            # the REPLY arrives in a reader callback: open the dialog after it
            self.call_later(0, self._pick_session, items, sessions, sel)
        self.command("list-sessions", {}, got)

    def _pick_session(self, items, sessions, sel):
        i = self.choose("Sessions", items, sel=sel)
        if i is not None:
            self.command("attach-session", {"target": sessions[i].get("id")})

    def cmd_choose_window(self):
        lay = self.layout
        if lay is None:
            return
        items = ["%d: %s%s" % (w.get("index", 0), w.get("name", ""),
                               "  (active)" if w["id"] == lay.window_id else "")
                 for w in lay.windows]
        sel = next((i for i, w in enumerate(lay.windows) if w["id"] == lay.window_id), 0)
        i = self.choose("Windows", items, sel=sel)
        if i is not None and self.layout is not None and i < len(self.layout.windows):
            self.select_window(self.layout.windows[i]["id"])

    def cmd_zoom(self):
        if self.active_pane:
            self.command("zoom-pane", {"pane": self.active_pane})

    def cmd_resize(self, direction, amount=1):
        """Move the active pane's border towards ``direction`` (tmux's
        ``resize-pane -L/-R/-U/-D``: the rightmost pane shrinks on
        "right", its left border moves)."""
        if self.active_pane:
            self.command("resize-pane", {"pane": self.active_pane, "move": direction,
                                         "amount": amount})

    def cmd_rename_window(self):
        lay = self.layout
        if lay is None or lay.window is None:
            return
        wid = lay.window_id
        name = self.input_box("Rename window", "Window name:", lay.window.get("name", ""))
        if name:
            self.command("rename-window", {"window": wid, "name": name})

    def cmd_rename_session(self):
        lay = self.layout
        if lay is None:
            return
        sid = lay.session_id
        name = self.input_box("Rename session", "Session name:", lay.session_name)
        if name:
            self.command("rename-session", {"target": sid, "name": name})

    def cmd_detach(self):
        name = self.layout.session_name if self.layout is not None else ""
        try:
            self.conn.detach()
        except (ServerGone, P.ProtocolError):
            pass
        self.end("[detached (from session %s)]" % name if name else "[detached]", 0)

    def cmd_kill_session(self):
        lay = self.layout
        if lay is None:
            return
        if self.confirm("Kill session", "Kill session %s and every pane in it?"
                        % lay.session_name):
            self.command("kill-session", {"target": lay.session_id})

    def cmd_kill_server(self):
        if self.confirm("Kill server", "Stop the server and every session in it?"):
            self.command("kill-server", {})

    def cmd_copy_mode(self):
        v = self.active_view
        if v is not None:
            v.enter_copy_mode()

    # ---- copy mode (client_copy) ----------------------------------------------------
    def copy_changed(self, view):
        """A view entered or left copy mode, or its search moved."""
        self.status.invalidate(self)
        self.invalidate()

    def search(self, pane, pattern, start, flags, max_hits, callback):
        """SCROLLBACK_REQ search; ``callback(ok, result)`` gets the REPLY.
        False when it could not be sent."""
        c = self.conn
        if c is None or c.closed:
            return False
        try:
            c.search(pane, pattern, start, flags, max_hits, callback)
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return False
        except P.ProtocolError as e:
            self.flash("search: %s" % e)
            return False
        self._after_send()
        return True

    #: the text of the last copy that reached the clipboard
    last_copy = None

    def copy_range(self, args):
        """``copy-range``: the server makes the selection's text; it goes to
        the user's clipboard (OSC 52) when the REPLY comes."""
        self.command("copy-range", args, lambda res: self.to_clipboard(res.get("text", "")))

    def to_clipboard(self, text):
        n = len(text.encode("utf-8", "surrogatepass"))
        if n > _clipboard.MAX_BYTES:
            self.toast("not copied: %d KiB is more than the terminal clipboard takes (%d KiB)"
                       % ((n + 1023) >> 10, _clipboard.MAX_BYTES >> 10), "warning", 4)
            return
        self.last_copy = text
        try:
            self.copy(text)
        except (OSError, ValueError) as e:
            self.toast("not copied: %s" % e, "danger", 4)

    # ---- recording, rewind, replay (X6.5) -------------------------------------------
    def recording(self):
        """True when a pane of the session is recorded (PF_RECORDING) or a
        session recording this client started is on."""
        lay = self.layout
        if lay is None:
            return False
        return (self.session_recording == lay.session_id
                or any(p.get("flags", 0) & P.PF_RECORDING for p in lay.panes.values()))

    RECORD_CHOICES = ("This pane, diff (default)", "This pane, stream (the exact bytes)",
                      "Whole session, diff", "Whole session, stream")

    def cmd_record_start(self):
        lay = self.layout
        pane = self.active_pane
        i = self.choose("Start recording", list(self.RECORD_CHOICES), sel=0)
        if i is None or self.layout is None:
            return
        args = {"mode": "stream" if i % 2 else "diff"}
        session = i >= 2
        if session:
            args["session"] = lay.session_name
        else:
            args["pane"] = pane

        def done(res):
            recs = [r for r in res.get("recordings", ()) if isinstance(r, dict)]
            if session:
                self.session_recording = lay.session_id
            if len(recs) == 1:
                self.toast("recording to %s" % recs[0].get("path"), "info", 4)
            else:
                self.toast("recording %d panes" % len(recs), "info", 4)
        self.command("record-start", args, done)

    def cmd_record_stop(self):
        lay = self.layout
        if lay is None:
            return
        if (self.session_recording == lay.session_id
                or not lay.flags(self.active_pane) & P.PF_RECORDING):
            args = {"session": lay.session_name}
            self.session_recording = None
        else:
            args = {"pane": self.active_pane}

        def done(res):
            stopped = [r for r in res.get("stopped", ()) if isinstance(r, dict)]
            self.stopped.extend(stopped)
            if len(stopped) == 1:
                self.toast("recording saved: %s" % stopped[0].get("path"), "success", 5)
            elif stopped:
                self.toast("%d recordings saved in %s" % (
                    len(stopped), os.path.dirname(stopped[0].get("path") or "")), "success", 5)
        self.command("record-stop", args, done)

    def cmd_record_mark(self):
        pane = self.active_pane
        text = self.input_box("Bookmark", "Text of the bookmark (may be empty):", "")
        if text is None:
            return
        self.command("record-mark", {"pane": pane, "text": text[:256]},
                     lambda res: self.flash("bookmark set"))

    def cmd_flight_recorder(self):
        pane = self.active_pane

        def got(res):
            on = res.get("ring") is None
            self.command("flight-recorder", {"pane": pane, "on": on},
                         lambda r: self.toast("flight recorder %s for pane %d"
                                              % ("on" if on else "off", pane), "info", 3))
        self.command("record-status", {"pane": pane}, got)

    def cmd_save_replay(self):
        pane = self.active_pane
        text = self.input_box("Save replay", "Minutes to save (empty: all of it):", "")
        if text is None:
            return
        args = {"pane": pane}
        if text.strip():
            try:
                minutes = float(text)
            except ValueError:
                minutes = 0
            if not minutes > 0:
                self.toast("save-replay: minutes must be a positive number", "danger", 4)
                return
            args["minutes"] = minutes

        def done(res):
            path = res.get("path")
            self.saved.append(path)
            self.toast("replay saved: %s" % path, "success", 5)
        self.command("save-replay", args, done)

    def cmd_rewind(self):
        pane = self.active_pane
        self.command("rewind-open", {"pane": pane},
                     lambda res: self.open_deck(pane, res.get("path"), "rewind"))

    def recordings_dir(self):
        from conmux import paths
        return os.path.join(paths.state_dir_path(), "recordings")

    def cmd_open_recording(self):
        pane = self.active_pane
        start = self.recordings_dir()
        if not os.path.isdir(start):
            start = os.path.dirname(start) if os.path.isdir(os.path.dirname(start)) else "."
        path = self.file_dialog("Open recording", start=start, mode="open",
                                filters=[("Recordings", "*.cmrec"), ("asciicast", "*.cast"),
                                         ("Any file", "*")])
        if path:
            self.open_deck(pane, path, "replay")

    def open_deck(self, pane, path, kind):
        """Show the recording at ``path`` in ``pane``'s place: ``kind``
        "rewind" (the pane's flight recorder from ``rewind-open``; opens at
        its end, paused) or "replay" (a file, played from the start). The
        pane's frames keep coming underneath."""
        from conmux import cmrec
        from conmux.player import ReplaySource
        from conmux.replay_ui import ReplayDeck
        if pane in self.decks:
            self.close_deck(pane)
        try:
            src = ReplaySource(path)
        except (OSError, ValueError, cmrec.FormatError) as e:
            self.toast("cannot open %s: %s" % (path, e), "danger", 4)
            if kind == "rewind":
                self.command("rewind-close", {"path": path})
            return False
        deck = ReplayDeck(self, src, on_change=lambda: self.status.invalidate(self),
                          palette=self.ansi)
        deck.kind, deck.path, deck.pane = kind, path, pane
        v = self.views.get(pane)
        if v is not None:
            v.exit_copy_mode()
        self.decks[pane] = deck
        if kind == "rewind":
            src.seek(src.duration)
        else:
            deck.play()
        self.status.invalidate(self)
        self.invalidate()
        return True

    def close_deck(self, pane, reply=True):
        """Back to the live pane; a rewind file is deleted (``rewind-close``)."""
        d = self.decks.pop(pane, None)
        if d is None:
            return
        d.close()
        if d.kind == "rewind" and self.conn is not None and not self.conn.closed:
            if reply:
                self.command("rewind-close", {"path": d.path})
            else:
                try:
                    self.conn.command("rewind-close", {"path": d.path})
                except (ServerGone, P.ProtocolError):
                    pass
        self.status.invalidate(self)
        self.invalidate()

    def cmd_page_up(self):
        v = self.active_view
        if v is not None:
            v.page_up(self)

    def cmd_send_prefix(self):
        if self.active_pane:
            self.send_input(self.active_pane, self.registry.prefix)

    def cmd_refresh(self):
        self.screen._prev = None
        self.screen.mark_all_dirty()
        self.invalidate()

    about_lines = common_ui.about_lines

    def system_menu_items(self):
        return common_ui.system_menu(App.system_menu_items(self), self.registry.hint("detach"))

    def build_menubar(self):
        self.menubar = self.registry.menubar(self, self.run_command)
        return self.menubar

    def cmd_menu(self):
        self.build_menubar()
        self.open_menubar(1)            # Session; the system menu is before it

    def cmd_palette(self):
        entries = self.registry.palette(self, self.run_command)
        if self.fm.active_ctl() is not None:
            entries = entries + self.fm.palette_entries()
        self.command_palette(entries, title="conmux commands")

    def cmd_help(self):
        lines = self.registry.help_lines()
        if self.fm.active_ctl() is not None:
            lines = lines + [""] + self.fm.help_lines()
        self.help_popup(lines, title="conmux keys")

    def read_one_key(self, prompt):
        """A modal that returns the next key pressed (None for a mouse
        click outside); Escape is a key here too."""
        def draw(scr):
            w = min(scr.cols - 2, max(30, len(prompt) + 4))
            x, y = max(0, (scr.cols - w) // 2), max(0, scr.rows // 2 - 1)
            scr.box(x, y, w, 3, "accent", "winBg2", "single")
            scr.text(x + 2, y + 1, prompt, "text", "winBg2", clip=w - 4)

        def handle(ev):
            if isinstance(ev, tuple):
                return None if ev[0] == "MOUSE_DOWN" else self._CONTINUE
            return ev
        return self.modal(handle, draw)

    def cmd_bind_key(self):
        """Pick a command, press the key for it (after the prefix);
        Backspace unbinds. Saved to the config file."""
        cmds = list(self.registry)
        items = ["%-28s %s" % (c.plain_label, self.registry.hint(c.id)) for c in cmds]
        i = self.choose("Bind a key", items)
        if i is None:
            return
        cmd = cmds[i]
        key = self.read_one_key("Key for %s after %s (Backspace: none)"
                                % (cmd.plain_label, self.prefix_label()))
        if key is None or key == "ESCAPE":
            return
        self.rebind(cmd.id, None if key == "BACKSPACE" else key)

    def rebind(self, cid, key, table="prefix"):
        """Bind and save (every surface reads the registry when shown)."""
        self.registry.bind(cid, key, table)
        self.save_bindings()
        self.flash("%s: %s" % (cid, self.registry.hint(cid) or "unbound"))

    def save_bindings(self):
        self.cfg = self.registry.to_config(self.cfg)
        try:
            _config.save(self.cfg, app=APP_NAME)
        except (OSError, TypeError, ValueError) as e:
            self.toast("cannot save the key bindings: %s" % e, "danger", 4)

    def pane_clicked(self, pane):
        if pane != self.active_pane:
            self.select_pane(pane)

    def select_pane(self, pane):
        if pane and pane != self.active_pane:
            self.set_active(pane)
            self.command("select-pane", {"pane": pane})

    def select_window(self, window):
        lay = self.layout
        if lay is None or not window or window == lay.window_id:
            return
        self.command("select-window", {"window": window})

    def pane_context_menu(self, pane):
        """The right-click menu of a pane (it becomes the active one first);
        none while its program takes the mouse (the click goes to it)."""
        if self.layout is not None and self.layout.flags(pane) & P.PF_MOUSE:
            return None
        self.select_pane(pane)
        items = self.registry.context_items(self, self.run_command)
        # text is selected: Copy selection on top (the popup may scroll)
        return ([it for it in items if it["command"] == "copy-selection"]
                + [it for it in items if it["command"] != "copy-selection"])

    # ---- mouse: dragging a border ---------------------------------------------------
    border_drag = None              # {"b", "sent", "target", "last", "timer"} while dragging

    def _mouse_capture(self, app, ev):
        """Border drags (a press on a border cell); everything else goes on
        to the App, which focuses and hands it to the pane under it."""
        if self.overlay is not None or self._bar_open is not None:
            return ev
        kind = ev[0]
        if (kind == "MOUSE_DOWN" and getattr(ev, "mods", 0) & _MOD_CTRL
                and self.open_link_at_screen(ev[1], ev[2])):
            return None                     # Ctrl+click on a link (X7.10)
        d = self.border_drag
        if d is not None:
            if kind == "MOUSE_DRAG":
                self._drag_border(ev[1], ev[2])
                return None
            if kind == "MOUSE_UP":
                self._drag_border(ev[1], ev[2])
                self._drag_flush()
                self.border_drag = None
                return None
            self._end_border_drag()
        if (kind == "MOUSE_DOWN" and (len(ev) < 4 or ev[3] in (0, None))
                and self.layout is not None and ev[2] < self.rows - self.status_rows
                and not self.layout.float_at(ev[1], ev[2])):
            b = self.layout.boundary_at(ev[1], ev[2])
            if b is not None:
                self.border_drag = {"b": b, "sent": b["pos"], "target": b["pos"],
                                    "last": 0.0, "timer": None}
                return None
        return ev

    def _drag_border(self, x, y):
        d = self.border_drag
        b = d["b"]
        a, nb = b["a"], b["b"]
        if b["split"] == "h":
            pos, lo, hi = x, a[0] + 1, nb[0] + nb[2] - 2
        else:
            pos, lo, hi = y, a[1] + 1, nb[1] + nb[3] - 2
        d["target"] = max(lo, min(hi, pos))
        if d["target"] == d["sent"]:
            return
        now = time.monotonic()
        wait = DRAG_INTERVAL - (now - d["last"])
        if wait <= 0:
            self._drag_flush()
        elif d["timer"] is None:
            d["timer"] = self.call_later(wait, self._drag_flush)

    def _drag_flush(self):
        """Send the boundary's move since the last command (throttled to
        one per ``DRAG_INTERVAL``)."""
        d = self.border_drag
        if d is None:
            return
        if d["timer"] is not None:
            d["timer"].cancel()
            d["timer"] = None
        delta = d["target"] - d["sent"]
        if not delta:
            return
        b = d["b"]
        # the boundary itself moves: named by a pane before it and the
        # depth of its split (a pane's nearest split of that direction may
        # be a nested one with a boundary of its own)
        if b["split"] == "h":
            move = "right" if delta > 0 else "left"
        else:
            move = "down" if delta > 0 else "up"
        self.command("resize-pane", {"pane": b["pane"], "move": move,
                                     "amount": abs(delta), "level": b["depth"]})
        d["sent"] = d["target"]
        d["last"] = time.monotonic()

    def _end_border_drag(self):
        d = self.border_drag
        if d is not None and d["timer"] is not None:
            d["timer"].cancel()
        self.border_drag = None

    # ---- resize ---------------------------------------------------------------------
    def _on_resize(self, app):
        self._place_chrome()
        if self._resize_timer is not None:
            self._resize_timer.cancel()
        self._resize_timer = self.call_later(RESIZE_DEBOUNCE, self._send_resize)

    def _send_resize(self):
        self._resize_timer = None
        size = self.client_size()
        if size == self._sent_size or self.conn is None or self.conn.closed:
            return
        self._sent_size = size
        try:
            self.conn.resize(*size)
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return
        self._after_send()
