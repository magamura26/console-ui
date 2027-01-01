"""``conmux desk``: every session of a server as a live window on one screen,
driven by menus and the mouse like a desktop's window manager.

Each window is a ``console_ui`` ``LocalTerminal`` running a normal client,
``conmux attach -L SERVER -t NAME --no-status``, in a ``raw`` window of a
``Desk``. So every client feature (prefix keys, copy mode, splits, the
mouse) works inside a window. The desk itself speaks to the server only
over control connections: ``list-sessions`` (polled, ``desk_poll``),
``list-panes`` at start, and ``new``, ``rename-session`` and
``kill-session`` from the menus.

Screen. Row 0 is the menu bar (``desk_menu``: Session, Edit, Pane, Tab,
Window, Desk; the desk key, a click on a label or on the ``≡`` at the left
of the taskbar opens it). Below it the desktop with the windows, then the
taskbar: one entry per window, then a dim entry (``·``) per session that
has no window here (a click opens it). A right click on a title bar, a taskbar entry or
the desktop opens a menu; inside a window it goes to the program.

Windows and sessions. One window per session, keyed ``s<id>`` (the id does
not change when the session is renamed); the title is what the client sets
(``session: pane title``), the session name until it does. Opening a window
attaches a client, so the session takes the window's size (the client used
last sets it). At the start at most ``AUTO_OPEN`` windows open (those that
were on top when the desk last closed first, then the oldest sessions);
the others wait in the taskbar and in Session > Open. Inside a conmux pane
(``--force``) the session the desk runs in is left out everywhere.

Keys. ``App.key_capture`` hands every key to the active window first, Tab,
Ctrl+C, F6, F8, F9, F10 and Alt letters included; only the desk key
(``DESK_KEY``, F12) stays with the desk. So every window action is also a
menu item. While a menu or a dialog is open, keys go to it.

Client commands. Each window's client has a pipe from the desk
(``desk_link``): the menu items that are client commands (split, zoom,
copy mode, the theme picker, the command palette ...) go through it by
command id, to that window's client only, which runs them on the session
it shows (and refuses when it shows another one). Kill pane and Kill tab
ask first.

Copy and paste. A client copies with OSC 52; its terminal here
(``clipboard=True``) hands the text to ``DeskApp.copy``, which keeps it in
``SessionDesk.clips`` (the last ``CLIPS``, newest first, in memory only)
and passes it on to the real terminal's clipboard. Edit > Paste writes the
newest into the active window's client as a paste (bracketed when the
client asked for it: the client then asks before a multi-line paste into a
pane that has bracketed paste off). The system clipboard comes in through
the terminal's own paste key, as a paste to the active window; a terminal
cannot read the clipboard on its own, and nothing can cut text out of a
program's output.

Closing a window detaches: the client is hung up (SIGHUP) and reaped, the
session runs on and gets a dim taskbar entry. "Kill session" (asked first)
ends a session. A client that ends by itself (``Ctrl+B d``, kill-session,
the server going) takes its window off the desk, and a toast says why (the
last line the client printed).

No server. The desk opens without one (or after the last session was
killed: the server then exits) as an empty desk; "New session" starts the
server (as ``conmux new`` does) and creates a session. A session made by
the desk starts in the home directory, and gets from the desk's
environment only what any client passes (``proto.PASSENV``, ``LC_*``):
never ``CONMUX``, ``CONMUX_PANE``, ``TERM`` or the size variables.

Quitting (Desk > Quit, SIGTERM, SIGHUP): the positions are saved, every
client is hung up, the loop runs on until each is reaped (``QUIT_WAIT``
seconds at most; the terminal sends SIGKILL after ``KILL_AFTER``), then
ends. A dialog open at that moment closes. ``finish`` after the loop reaps
whatever is left, whichever way the loop ended.

Positions are kept per session name in ``desk_store`` (``desk.json``) and
restored on the next start; a rename moves them to the new name. With
nothing saved the windows are tiled; a window alone gets four fifths of
the desk, so it can still be dragged.
"""
import os
import select
import signal
import sys
import time

from console_ui.app import App
from console_ui.widgets import Widget
from console_ui.widgets_localterm import LocalTerminal
from console_ui.widgets_window import Desk, Window

from conmux import control
from conmux import desk_link
from conmux import common_ui
from conmux import desk_menu
from conmux import desk_poll
from conmux import desk_store
from conmux import paths
from conmux import proto

__all__ = ["DESK_KEY", "AUTO_OPEN", "CLIPS", "SessionDesk", "DeskApp", "list_sessions",
           "own_session", "own_pane_session", "client_argv", "new_args", "run"]

#: The one key the desk keeps for itself.
DESK_KEY = "F12"
#: Seconds ``quit`` waits for the clients to go before the loop ends.
QUIT_WAIT = 3.0
#: Seconds a hung-up client has before SIGKILL.
KILL_AFTER = 1.0
#: Lines of history each window's terminal keeps (the client draws on the
#: alternate screen; its own history is the server's).
HISTORY = 200
#: Windows opened at the start; the other sessions get a taskbar entry.
#: Nine is a 3 x 3 tile, and about 120 MB for the nine clients.
AUTO_OPEN = 9
#: Copies the desk keeps for Edit > Paste an earlier copy.
CLIPS = 20


class DeskApp(App):
    """The desk's app: the menu bar on row 0 (``chrome = "one-row"``, the
    system menu and the desk's own menus), no tick (terminals, timers and
    resizes wake the loop), bracketed paste."""

    chrome = "one-row"
    show_size = False
    LOGO = "CONMUX"
    LOGO_PICTURE = True
    tick_interval = None
    idle_repaint = "auto"
    fps = 60
    paste = True
    hover = False
    ONE_ROW_KEYS = "%s: menu" % DESK_KEY
    #: F12 is the desk key, not the frame-rate indicator.
    SHORTCUTS = dict(App.SHORTCUTS, fps=None, uncapped=None)
    #: ``menu_source()`` gives the menu bar (built afresh each time).
    menu_source = None
    #: ``on_copy(text)``: told of every copy (a window's OSC 52 included)
    on_copy = None

    def __init__(self, transport=None, cols=None, rows=None):
        App.__init__(self, cols=cols, rows=rows, title="conmux desk", transport=transport,
                     system_menu=False)
        self.intro = None
        self.intro_fade = False
        self.caret_blink = 0

    about_lines = common_ui.about_lines

    def system_menu_items(self):
        return common_ui.system_menu(App.system_menu_items(self), "detach all")

    def menus(self):
        src = self.menu_source
        return App.menus(self) if src is None else src()

    def copy(self, text):
        """``App.copy`` (the real terminal's clipboard), and ``on_copy``."""
        text = str(text)
        if self.on_copy is not None:
            self.on_copy(text)
        App.copy(self, text)


class _Desk(Desk):
    """``Desk`` with a start button (the ``≡`` at the left of the taskbar
    opens the menu bar) and taskbar entries that stand for sessions with
    no window (``SessionDesk.shelf``: a press opens the session)."""

    def task(self, win):
        owner = getattr(self, "owner", None)
        if owner is not None and owner.on_task(win):
            return
        Desk.task(self, win)

    def _click(self, app, ax, ay, btn):
        owner = getattr(self, "owner", None)
        if (owner is not None and self.bar_rows() and ay == self.y + self.h - 1
                and self.x <= ax <= self.x + 2):
            app.post(owner.menu)            # after this press: no menu inside a click
            return "bar", None
        return Desk._click(self, app, ax, ay, btn)


class Slot(object):
    """One session on the desk: its window, the terminal of its client,
    the client's command and the desk's line to it (``desk_link.Link``)."""

    def __init__(self, sid, name, win, term, argv=None, link=None):
        self.sid, self.name, self.win, self.term = sid, name, win, term
        self.argv = argv
        self.link = link
        self.gen = 0

    def __repr__(self):
        return "<Slot %s %s>" % (self.sid, self.name)


def key_of(sid):
    return "s%s" % (sid,)


def shelf_key(sid):
    return "p%s" % (sid,)


def list_sessions(server):
    """The server's sessions (``list-sessions``), by id. Raises
    ``control.NoServer`` / ``control.ControlError`` / ``OSError``."""
    with control.Control(paths.socket_path(server)) as c:
        return c.command("list-sessions").get("sessions", [])


def own_pane_session(server):
    """``(id, name)`` of the session this process runs in, when it runs in
    a pane of ``server``; else None."""
    pane, sock = os.environ.get("CONMUX_PANE", ""), os.environ.get("CONMUX")
    if not (pane.isdigit() and sock):
        return None
    try:
        path = paths.socket_path(server)
        if os.path.realpath(sock) != os.path.realpath(path):
            return None
        with control.Control(path) as c:
            panes = c.command("list-panes", {"all": True}).get("panes", [])
    except (control.NoServer, control.ControlError, paths.PathError, OSError):
        return None
    for p in panes:
        if p.get("id") == int(pane):
            return p.get("session"), p.get("session_name")
    return None


def own_session(server):
    """The name of the session this process runs in (``own_pane_session``)."""
    got = own_pane_session(server)
    return got[1] if got else None


def client_argv(server, name):
    """The command of a window: a client without a status line. The values
    are joined to their options (``-tNAME``): a name may start with ``-``,
    and argparse would read ``-t -r`` as a missing value and an option."""
    return [sys.executable, "-m", "conmux", "attach", "-L" + server, "-t" + name, "--no-status"]


def client_env(link=None):
    """Changes to the desk's environment for a client: not inside a pane
    (no nesting guard, no CONMUX_PANE), this conmux on its path, and the
    client's end of ``link`` (a ``desk_link.Link``)."""
    from conmux.server import _pythonpath
    env = {"CONMUX": None, "CONMUX_PANE": None, "PYTHONPATH": _pythonpath()}
    if link is not None:
        env.update(link.env())
    return env


def new_args(name=None, environ=None):
    """The ``new`` command of a session the desk creates: its shell starts in
    the home directory (``/`` when there is none), with only the variables
    a client passes from ``environ`` (default ``os.environ``):
    ``proto.PASSENV`` and ``LC_*``. The server adds ``TERM``, ``CONMUX``,
    ``CONMUX_PANE`` of its own."""
    home = os.path.expanduser("~")
    if not (os.path.isabs(home) and os.path.isdir(home)):
        home = "/"
    args = proto.spawn_args(cwd=home, environ=environ)
    if name:
        args["name"] = name
    return args


def _start_server(server):
    """Start the server (the call ``conmux new`` makes; tests replace it)."""
    from conmux import client
    return client._start_server(server)


def _last_words(term):
    """The last line the client printed before it ended (its exit message),
    without the terminal's own ``[exited N]`` mark."""
    try:
        lines = term.vt.text()
    except Exception:                   # noqa: BLE001 - only a message is lost
        return ""
    for line in reversed(lines):
        line = line.strip()
        if line and not line.startswith("[exited"):
            return line
    return ""


def _why(e):
    return (getattr(e, "message", None) or getattr(e, "strerror", None) or str(e)
            or type(e).__name__)


class SessionDesk(object):
    """The desk: a ``DeskApp`` with one ``Desk`` and a raw window per open
    session (see the module text).

    ``SessionDesk(server, app=None, transport=None, desk_key=DESK_KEY,
    own=None, interval=desk_poll.INTERVAL)``; ``own`` is ``(id, name)`` of
    the session the desk runs in (left out). ``open_all(sessions)`` with
    what ``list_sessions`` returns (None: no server), then ``run()``.
    ``slots`` maps a window key to its ``Slot``; ``shelf`` maps the key of a
    taskbar entry with no window to ``(window, session info)``; ``known`` is
    the server's sessions by id (None: no server); ``ended`` holds
    terminals closed and not yet reaped."""

    def __init__(self, server, app=None, transport=None, desk_key=DESK_KEY, own=None,
                 interval=desk_poll.INTERVAL):
        self.server = server
        self.app = app if app is not None else DeskApp(transport=transport)
        self.desk_key = desk_key
        self.own = tuple(own) if own else None
        self.desk = _Desk([], memory={}, taskbar=True, on_close=self._on_close,
                          on_menu=self._on_menu)
        self.desk.owner = self
        self.desk.pass_keys = (desk_key,)
        self.slots = {}
        self.shelf = {}
        self.known = None
        self.names = {}                 # window key -> session name, also after it closed
        self.renamed = set()            # old names of sessions renamed this run
        self.ended = []
        self.quitting = False
        self.closed_clients = []        # (session name, status, why) of clients that ended
        self.clips = []                 # the last CLIPS copies, newest first
        self._reg = None                # (config mtime, Registry, checked at) of bindings()
        self.saved = desk_store.load(server)
        self.watch = desk_poll.Watch(self.app, server, self._sessions_changed, interval)
        self._quit_by = None
        self._quit_timer = None
        self._signals = {}
        app = self.app
        app.add(self.desk)              # the one focus stop: the windows' children are not
        app.key_capture = self.capture
        app.on_resize = self._place
        app.menu_source = lambda: [(app.SYSTEM_MENU_LABEL, app.system_menu_items())] \
            + desk_menu.menubar(self)
        app.actions.add("app.quit", lambda *_: self.quit(), priority=20)
        app.help = desk_menu.keys_lines(desk_key)
        app.on_copy = self._copied
        app.ONE_ROW_KEYS = "%s: menu" % desk_key
        self._place(app)
        self._hint()

    # ---- geometry -------------------------------------------------------------
    def _place(self, app=None):
        x, y, w, h = self.app.page_rect()
        d = self.desk
        d.x, d.y, d.w, d.h = x, y, w, h
        d.layout()
        self.app.invalidate()

    def _lone(self, win):
        """Four fifths of the work area, centred: a window alone that can
        still be dragged."""
        _x, _y, ww, wh = self.desk.work()
        if ww < 1 or wh < 1:
            return
        w = min(ww, max(win.min_w, ww * 4 // 5))
        h = min(wh, max(win.min_h, wh * 4 // 5))
        win.maxed = False
        win.x, win.y, win.w, win.h = (ww - w) // 2, (wh - h) // 2, w, h

    def _place_new(self, win):
        """Where a window opened while the desk runs goes (with no position
        saved): three fifths of the work area, one cascade step from the
        active window; alone, as ``_lone``."""
        top = self.desk.active()
        if top is None:
            self._lone(win)
            return
        _x, _y, ww, wh = self.desk.work()
        if ww < 1 or wh < 1:
            return
        w = min(ww, max(win.min_w, ww * 3 // 5))
        h = min(wh, max(win.min_h, wh * 3 // 5))
        if top.maxed or top.x is None:
            x, y = (ww - w) // 2, (wh - h) // 2
        else:
            dx, dy = Desk.CASCADE_STEP
            x, y = top.x + dx, top.y + dy
            if x + w > ww or y + h > wh:
                x, y = 0, 0
        win.maxed = False
        win.x, win.y, win.w, win.h = x, y, w, h

    def _order(self):
        """The taskbar: windows by session id, then the dim entries."""
        def rank(w):
            if w.key in self.slots:
                return (0, self.slots[w.key].sid)
            got = self.shelf.get(w.key)
            return (1, got[1]["id"] if got else 0)
        self.desk.order.sort(key=rank)
        self.app.invalidate()

    # ---- windows --------------------------------------------------------------
    def open(self, info, place=True):
        """A window for session ``info`` (``{id, name}`` as ``list-sessions``
        gives it), on top; returns its ``Slot`` (the one there already when
        the session has a window). ``place``: a window with no position
        saved goes where ``_place_new`` puts it (else the desk's ``spot``)."""
        sid, name = info["id"], info["name"]
        key = key_of(sid)
        got = self.slots.get(key)
        if got is not None:
            self.desk.lift(got.win)
            return got
        holder = {}

        def on_exit(status):
            self._client_ended(holder["slot"], status)

        def on_title(title):
            slot = holder.get("slot")
            if slot is not None:
                slot.win.title = title or slot.name
                self.app.invalidate()

        argv = client_argv(self.server, name)
        link = desk_link.Link()
        try:
            term = LocalTerminal(self.app, argv, env=client_env(link),
                                 on_exit=on_exit, on_title=on_title, clipboard=True,
                                 history_limit=HISTORY, kill_after=KILL_AFTER)
        except BaseException:
            link.close()
            raise
        link.spawned()                  # the read end is the client's alone
        win = Window(key, name, term.view, spot=(0.5, 0.5, 0.6, 0.6), min_size=(20, 6), raw=True)
        g = self.saved["windows"].get(name)
        if g is not None and key not in self.desk.memory:
            self.desk.memory[key] = (g[0], g[1], g[2], g[3], True, g[4])
        if place and key not in self.desk.memory:
            self._place_new(win)
        slot = holder["slot"] = Slot(sid, name, win, term, argv, link)
        slot.gen = self.watch.gen       # the server it belongs to (see _still)
        self.slots[key] = slot
        self.names[key] = name
        self._unshelve(sid)
        self.desk.add(win)
        view = term.view
        if view.w > 0 and view.h > 0:
            term.resize(view.w, view.h)     # before the client reads its size
        if self.known is not None:
            self.known[sid] = dict(info)
        self._order()
        self._hint()
        return slot

    def open_all(self, sessions):
        """Start the desk with ``sessions`` (None: no server): a window for
        each of at most ``AUTO_OPEN`` of them (those on top when the desk
        last closed first, then by id), stacked as saved, a taskbar entry
        for the rest. With no position saved for any window opened they
        are tiled; a window new to a saved desk gets a cascade step of its
        own. Starts the poll."""
        own = self.own[0] if self.own else None
        if sessions is None:
            self.known = None
        else:
            sessions = [s for s in sessions if s["id"] != own]
            self.known = dict((s["id"], dict(s)) for s in sessions)
        sessions = sessions or []
        rank = dict((n, i) for i, n in enumerate(self.saved["z"]))
        top = sorted((s for s in sessions if s["name"] in rank),
                     key=lambda s: rank[s["name"]], reverse=True)
        rest = sorted((s for s in sessions if s["name"] not in rank), key=lambda s: s["id"])
        chosen = (top + rest)[:AUTO_OPEN]
        todo = sorted(chosen, key=lambda s: (rank.get(s["name"], len(rank)), s["id"]))
        fresh = [s for s in todo if s["name"] not in self.saved["windows"]]
        for s in todo:
            self.open(s, place=False)
        if fresh and len(fresh) == len(todo):
            self.tile()
        elif fresh:
            dx, dy = Desk.CASCADE_STEP
            for k, s in enumerate(fresh):
                win = self.slots[key_of(s["id"])].win
                win.maxed = False
                win.x, win.y = (k + 1) * dx, (k + 1) * dy
            self.desk.layout()
        for slot in self.slots.values():
            v = slot.term.view
            if v.w > 0 and v.h > 0:
                slot.term.resize(v.w, v.h)
        self.desk.remember()
        self._sync_shelf()
        self._hint()
        self.watch.start(None if self.known is None else list(self.known.values()))
        self.app.invalidate()

    # ---- the taskbar entries of sessions with no window -------------------------
    def not_open(self):
        """The sessions with no window here, by id (own left out)."""
        return sorted((info for _w, info in self.shelf.values()), key=lambda s: s["id"])

    def _sync_shelf(self):
        """A dim taskbar entry for every known session with no window, none
        for the others."""
        want = {}
        if self.known is not None and not self.quitting:
            for sid, info in self.known.items():
                if key_of(sid) not in self.slots:
                    want[sid] = info
        changed = False
        for k, (win, info) in list(self.shelf.items()):
            if info["id"] not in want:
                del self.shelf[k]
                self.desk.remove(win)
                changed = True
        for sid, info in want.items():
            k = shelf_key(sid)
            got = self.shelf.get(k)
            if got is not None:
                if got[0].title != info["name"]:
                    got[0].title = info["name"]
                self.shelf[k] = (got[0], dict(info))
                continue
            win = Window(k, info["name"], Widget(0, 0, 0, 0, focusable=False),
                         min_size=(1, 1), resizable=False)
            self.shelf[k] = (win, dict(info))
            self.desk.add(win)
            win.open = False
            self.desk.wins.remove(win)      # at the bottom: never drawn, never active
            self.desk.wins.insert(0, win)
            changed = True
        if changed:
            self._order()

    def _unshelve(self, sid):
        got = self.shelf.pop(shelf_key(sid), None)
        if got is not None:
            self.desk.remove(got[0])

    def on_task(self, win):
        """``_Desk.task``: a press on a dim entry opens its session."""
        got = self.shelf.get(win.key)
        if got is None:
            return False
        self.open_session(got[1])
        return True

    def _on_menu(self, win, app):
        """``Desk.on_menu``: the right-click menus (``desk_menu``)."""
        if self.quitting:
            return None
        if win is None:
            return desk_menu.desktop_menu(self)
        slot = self.slots.get(win.key)
        if slot is not None:
            return desk_menu.window_menu(self, slot)
        got = self.shelf.get(win.key)
        if got is not None:
            return desk_menu.shelf_menu(self, got[1])
        return None

    # ---- what the server says ---------------------------------------------------
    def _sessions_changed(self, sessions):
        """``Watch.on_change``: the session list changed (None: no server)."""
        if self.quitting:
            return
        if sessions is None:
            self.known = None
            self.own = None                 # a new server reuses ids
        else:
            own = self.own[0] if self.own else None
            self.known = dict((s["id"], dict(s)) for s in sessions if s["id"] != own)
            for slot in list(self.slots.values()):
                info = self.known.get(slot.sid)
                if info is not None and info["name"] != slot.name:
                    self._renamed(slot, info["name"])
        self._sync_shelf()
        self._hint()
        self.app.invalidate()

    def _renamed(self, slot, new):
        """The session of ``slot`` is called ``new`` now: its title, the
        name its position is saved under and its client's command follow."""
        old = slot.name
        if old == new:
            return
        slot.name = new
        self.names[slot.win.key] = new
        self.renamed.add(old)
        slot.argv = client_argv(self.server, new)
        t = slot.win.title
        if t == old or t.startswith(old + ":"):
            slot.win.title = new + t[len(old):]
        if self.known is not None and slot.sid in self.known:
            self.known[slot.sid]["name"] = new
        self.app.invalidate()

    # ---- closing and ending -------------------------------------------------------
    def _on_close(self, win, app):
        """``Desk.on_close`` (the close glyph, Close window): the client is
        hung up, so it detaches; the session runs on (a dim entry). The
        window is then removed."""
        slot = self.slots.pop(win.key, None)
        self.ended = [t for t in self.ended if not t.reaped]
        if slot is not None:
            slot.link.close()
            slot.term.close()
            if not slot.term.reaped:
                self.ended.append(slot.term)
        self._sync_shelf()
        self._hint()
        return True

    def _client_ended(self, slot, status):
        """A client ended by itself: its window goes, a toast says why."""
        why = _last_words(slot.term) or ("exited %d" % status)
        self.closed_clients.append((slot.name, status, why))
        slot.link.close()
        slot.term.close()
        if self.slots.get(slot.win.key) is slot:
            del self.slots[slot.win.key]
            self.desk.remove(slot.win)
        if not self.quitting:
            self.app.toast("%s: %s" % (slot.name, why), role="warning" if status else "info",
                           secs=6)
            self.watch.refresh(always=True)     # detached, killed or the server gone?
        self._hint()
        self.app.invalidate()

    def _hint(self):
        if self.known is None:
            t = "no server - Session > New session"
        elif not self.slots and not self.shelf:
            t = "no sessions - Session > New session"
        elif not self.slots:
            t = "click an entry to open it"
        else:
            t = ""
        if self.desk.hint_text != t:
            self.desk.hint_text = t

    # ---- keys and the menu ----------------------------------------------------------
    def capture(self, app, key):
        """``App.key_capture``: the desk key opens the menu bar, every other
        key goes to the active window first (``Desk.capture``)."""
        if key == self.desk_key:
            self.menu()
            return None
        return self.desk.capture(app, key)

    def menu(self):
        """What the desk key does: the menu bar opens on Session."""
        if not self.quitting:
            self.app.open_menubar(1)        # the system menu is before it

    def active_slot(self):
        win = self.desk.active()
        return self.slots.get(win.key) if win is not None else None

    # ---- the menu items (desk_menu) -------------------------------------------------
    def _target(self, slot, info):
        """``(session id, name, slot)`` a menu item acts on: ``slot``, else
        the session ``info``, else the active window."""
        if slot is None and info is None:
            slot = self.active_slot()
        if slot is not None:
            return slot.sid, slot.name, slot
        if info is not None:
            return info["id"], info["name"], None
        return None, None, None

    def _still(self, sid, slot, gen):
        """True while session ``sid`` (of ``slot``, when given) is the one
        picked: the poll has not lost the server since ``gen`` (a new server
        reuses ids), the server lists it, and ``slot`` is still on the desk."""
        if gen != self.watch.gen or self.known is None or sid not in self.known:
            return False
        return slot is None or (self.slots.get(slot.win.key) is slot and slot.gen == gen)

    def _create(self, name):
        args = new_args(name)
        try:
            return control.command(self.server, "new", args)
        except control.NoServer:
            pass
        _start_server(self.server)
        return control.command(self.server, "new", args)

    def new_session(self, name=None):
        """Session > New session: a session (``new_args``), started with
        the server when there is none, in a window on top. Returns its
        ``Slot`` or None (a toast says why)."""
        if self.quitting:
            return None
        try:
            res = self._create(name)
        except control.NoServer as e:
            self.app.toast("no server: %s" % _why(e), role="danger", secs=6)
            return None
        except (control.ControlError, paths.PathError, OSError) as e:
            self.app.toast("New session: %s" % _why(e), role="danger", secs=6)
            return None
        info = {"id": res["session"], "name": res["name"]}
        if self.known is None:
            self.known = {}
        self.known[info["id"]] = dict(info)
        slot = self.open_session(info)
        self.watch.refresh()
        return slot

    def new_named(self):
        """Session > New session named...: asks for the name first."""
        name = desk_menu.ask_name(self.app, "New session", "Name of the new session:")
        if name and not self.quitting:
            return self.new_session(name)
        return None

    def open_session(self, info):
        """A window for session ``info``, on top (a dim entry, Open)."""
        if self.quitting:
            return None
        try:
            slot = self.open(info)
        except OSError as e:                # the client could not be started
            self.app.toast("%s: %s" % (info["name"], _why(e)), role="danger", secs=6)
            return None
        self.desk.lift(slot.win)
        return slot

    def open_dialog(self):
        """Session > Open session...: pick one of the sessions with no window."""
        rest = self.not_open()
        got = desk_menu.pick(self.app, "Open session", [s["name"] for s in rest])
        if got is not None and not self.quitting:
            return self.open_session(rest[got])
        return None

    def open_rest(self):
        """Session > Open all: a window for every session with none."""
        for info in self.not_open():
            self.open_session(info)

    def rename_dialog(self, slot=None, info=None, gen=None):
        """Session > Rename session...: the active window's session (or
        ``slot`` / ``info``). ``gen``: the poll's ``gen`` when the menu was
        built (a session from before the server was lost is not touched)."""
        if gen is None:
            gen = self.watch.gen
        sid, old, slot = self._target(slot, info)
        if sid is None:
            return
        if not self._still(sid, slot, gen):
            self.app.toast("Rename: session %s has gone" % old, role="warning", secs=6)
            return
        new = desk_menu.ask_name(self.app, "Rename session", "New name for %s:" % old, old)
        if not new or new == old or self.quitting:
            return
        if not self._still(sid, slot, gen):
            self.app.toast("Rename: session %s has gone" % old, role="warning", secs=6)
            return
        try:
            control.command(self.server, "rename-session", {"target": sid, "name": new})
        except (control.NoServer, control.ControlError, paths.PathError, OSError) as e:
            self.app.toast("Rename: %s" % _why(e), role="danger", secs=6)
            return
        if slot is not None and self.slots.get(slot.win.key) is slot:
            self._renamed(slot, new)
        elif self.known is not None and sid in self.known:
            self.known[sid]["name"] = new
            self._sync_shelf()
        self.watch.refresh()

    def close_window(self, slot=None):
        """Session > Close window: detach (the session runs on)."""
        slot = slot or self.active_slot()
        if slot is not None and self.slots.get(slot.win.key) is slot:
            self.desk.request_close(slot.win, self.app)

    def kill_dialog(self, slot=None, info=None, gen=None):
        """Session > Kill session...: asks, then ``kill-session`` by id (a
        rename meanwhile does not matter). Nothing is killed when the
        session went, or the server was lost, since ``gen`` (the poll's
        ``gen`` when the menu was built) or while the question was open."""
        if gen is None:
            gen = self.watch.gen
        sid, name, slot = self._target(slot, info)
        if sid is None:
            return
        if not self._still(sid, slot, gen):
            self.app.toast("Kill: session %s has gone" % name, role="warning", secs=6)
            return
        if not self.app.confirm("Kill session",
                                ["Kill session %s?" % name,
                                 "Every program in it ends; this cannot be undone."],
                                yes="Kill", no="Cancel"):
            return
        if self.quitting:
            return
        if not self._still(sid, slot, gen):
            self.app.toast("Kill: session %s has gone" % name, role="warning", secs=6)
            return
        try:
            control.command(self.server, "kill-session", {"target": sid})
        except (control.NoServer, control.ControlError, paths.PathError, OSError) as e:
            self.app.toast("Kill: %s" % _why(e), role="danger", secs=6)
            return
        if self.known is not None:
            self.known.pop(sid, None)
        self._sync_shelf()
        self._hint()
        self.watch.refresh(always=True)

    def tile(self):
        """Window > Tile (a window alone: ``_lone``)."""
        shown = [w for w in self.desk.order if w.open and w.key in self.slots]
        if len(shown) == 1:
            self._lone(shown[0])
            self.desk.layout()
            self.desk.remember()
        else:
            self.desk.tile()

    def cascade(self):
        self.desk.cascade()

    def toggle_max(self, slot=None):
        slot = slot or self.active_slot()
        if slot is not None and slot.win in self.desk.wins:
            self.desk.lift(slot.win)
            self.desk.toggle_max(slot.win)

    def minimize(self, slot=None):
        slot = slot or self.active_slot()
        if slot is not None and slot.win in self.desk.wins:
            self.desk.close(slot.win)

    def cycle(self, d=1):
        self.desk.cycle(d)

    def raise_slot(self, slot):
        if slot is not None and slot.win in self.desk.wins:
            self.desk.lift(slot.win)

    def show_keys(self):
        """Desk > Keys and mouse...."""
        self.app.message_box("info", "Keys and mouse", desk_menu.keys_lines(self.desk_key),
                             buttons=("OK",))

    def bindings(self):
        """The client's command registry with the bindings of console_ui's
        config file (as each window's client reads them): re-read when the
        file changed, looked at once a second at most."""
        from console_ui import config as _config
        from conmux import client_commands as _cc
        now = time.monotonic()
        got = self._reg
        if got is not None and now - got[2] < 1.0:
            return got[1]
        try:
            mtime = os.stat(_config.path()).st_mtime_ns
        except OSError:
            mtime = None
        if got is not None and got[0] == mtime:
            self._reg = (mtime, got[1], now)
            return got[1]
        reg = _cc.Registry(_cc.default_commands(), _config.load(app="conmux"))
        self._reg = (mtime, reg, now)
        return reg

    def show_bindings(self):
        """Desk > Key bindings...: every conmux key as the config binds it,
        in a list the wheel scrolls (a click or Escape closes it)."""
        lines = [ln or " " for ln in self.bindings().help_lines()]
        self.app.choose("conmux key bindings (a click closes)", lines)

    # ---- client commands, copy and paste (desk_link) ------------------------------
    def run_in(self, slot, cid, confirm=None):
        """Run client command ``cid`` in ``slot``'s client (the active
        window's when None), after ``confirm`` = ``(title, question with
        %s for the session, warning)`` was answered Kill."""
        slot = slot or self.active_slot()
        if slot is None or self.quitting or self.slots.get(slot.win.key) is not slot:
            return False
        if confirm is not None:
            if slot.gen != self.watch.gen:  # opened before the server was lost: ids are reused
                self.app.toast("%s: the server was restarted since this window opened; "
                               "reopen it first" % slot.name, role="warning", secs=6)
                return False
            title, question, warning = confirm
            if not self.app.confirm(title, [question % slot.name, warning],
                                    yes="Kill", no="Cancel"):
                return False
            if (self.quitting or self.slots.get(slot.win.key) is not slot
                    or slot.gen != self.watch.gen):
                return False
        self.raise_slot(slot)
        err = slot.link.send(cid, slot.sid)
        if err:
            self.app.toast("%s: %s" % (slot.name, err), role="warning", secs=4)
            return False
        return True

    def _copied(self, text):
        """``DeskApp.on_copy``: a copy, from a window or the desk."""
        if not text:
            return
        if text in self.clips:
            self.clips.remove(text)
        self.clips.insert(0, text)
        del self.clips[CLIPS:]

    def paste(self, slot=None, text=None):
        """Edit > Paste: ``text`` (default: the newest copy) into ``slot``'s
        client (the active window's), as a paste."""
        slot = slot or self.active_slot()
        if text is None:
            text = self.clips[0] if self.clips else None
        if slot is None or text is None or self.slots.get(slot.win.key) is not slot:
            return False
        self.raise_slot(slot)
        try:
            taken = slot.term.paste(text)
        except OSError as e:
            self.app.toast("Paste: %s" % _why(e), role="danger", secs=4)
            return False
        if taken is False:
            # The terminal refuses a paste that does not fit its input queue
            # whole, so a command is never sent cut in the middle.
            self.app.toast("Paste: too large, nothing was pasted", role="danger", secs=4)
            return False
        return True

    def paste_dialog(self, slot=None):
        """Edit > Paste an earlier copy...: pick one of ``clips``."""
        slot = slot or self.active_slot()
        clips = list(self.clips)
        got = desk_menu.pick(self.app, "Paste an earlier copy",
                             [desk_menu.clip_label(t, 60) for t in clips])
        if got is not None and not self.quitting:
            return self.paste(slot, clips[got])
        return False

    # ---- the end --------------------------------------------------------------
    def quit(self, wait=QUIT_WAIT):
        """Save the positions, hang up every client and end the loop once
        they are reaped (``wait`` seconds at most)."""
        if self.quitting:
            return
        self.quitting = True
        self.watch.stop()
        self.save()
        for slot in list(self.slots.values()):
            slot.link.close()
            slot.term.close()
            self.ended.append(slot.term)
        self._quit_by = time.monotonic() + wait
        self._quit_check()

    def _quit_check(self):
        self._quit_timer = None
        self.ended = [t for t in self.ended if not t.reaped]
        if not self.ended or time.monotonic() >= self._quit_by:
            self.app.quit()
            return
        self._quit_timer = self.app.call_later(0.02, self._quit_check)

    def save(self):
        """Write the positions of the windows (open and closed this run) to
        ``desk_store``, under the sessions' names now; returns the error
        text or None."""
        d = self.desk
        if any(s.win.x is not None for s in self.slots.values()):
            d.remember()
        mem = d.memory
        wins = {}
        for key, name in self.names.items():
            g = mem.get(key)
            if not g or g[0] is None or g[2] is None:
                continue
            wins[name] = (int(g[0]), int(g[1]), max(1, int(g[2])), max(1, int(g[3])), bool(g[5]))
        z = [self.names[k] for k in mem.get("z", ()) if k in self.names]
        live = set(self.names.values())
        return desk_store.save(self.server, wins, z, drop=[n for n in self.renamed
                                                           if n not in live])

    def finish(self, wait=QUIT_WAIT):
        """After the loop: hang up and reap every client still there (SIGKILL
        after ``KILL_AFTER``). Returns the pids that could not be reaped."""
        if not self.quitting:
            self.quitting = True
            self.save()
        self.watch.stop()
        terms = [s.term for s in self.slots.values()] + list(self.ended)
        for s in self.slots.values():
            s.link.close()
        self.slots.clear()
        self.ended = []
        for t in terms:
            if not t.closed:
                t.close()
        left = [t.pid for t in terms if not t.reaped]
        start = time.monotonic()
        killed = False
        while left:
            left = [pid for pid in left if not _reap(pid)]
            now = time.monotonic()
            if not left or now >= start + wait:
                break
            if not killed and now >= start + KILL_AFTER:
                for pid in left:
                    _kill(pid)
                killed = True
            select.select([], [], [], 0.01)     # a short wait (no sleep in the package)
        return left

    def _install_signals(self):
        app = self.app

        def stop(_sig, _frame):
            app.post(self.quit)
            app.transport.wake()
        for name in ("SIGTERM", "SIGHUP"):
            sig = getattr(signal, name)
            self._signals[sig] = signal.signal(sig, stop)

    def _restore_signals(self):
        for sig, h in self._signals.items():
            signal.signal(sig, h)
        self._signals = {}

    def run(self, signals=False):
        """Run the loop until ``quit`` (or the app's own quit); ``finish``
        afterwards. ``signals``: SIGTERM and SIGHUP quit the desk (also
        while a dialog is open). Returns 0."""
        if signals:
            self._install_signals()
        try:
            self.app.run()
        finally:
            try:
                self.finish()
            finally:
                self._restore_signals()
        return 0


def _reap(pid):
    """True when ``pid`` is reaped now (or is not our child any more)."""
    try:
        got, _st = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return True
    except InterruptedError:
        return False
    return got != 0


def _kill(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def run(server):
    """``conmux desk [-L NAME]``; returns the exit status. With no server
    (or no session) the desk opens empty: Session > New session starts one."""
    try:
        sessions = list_sessions(server)
    except control.NoServer:
        sessions = None
    except control.ControlError as e:
        print("conmux: %s" % (e.message or e.code), file=sys.stderr)
        return 1
    except OSError as e:
        print("conmux: %s" % (e.strerror or e), file=sys.stderr)
        return 1
    own = own_pane_session(server) if sessions is not None else None
    dk = SessionDesk(server, own=own)
    dk.open_all(sessions)
    return dk.run(signals=True)
