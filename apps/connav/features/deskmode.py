"""Desk mode: the commands of the Window menu, the list of windows (F12), the
windows with a shell, and the layouts.

``app.layouts`` keeps the layouts of the desk (``core.layouts``) and makes the
windows of one again. Nobody asks for what is in a stored layout one by one,
so it does less than the user did: a folder on a server or behind a link that
leads to one is shown by name and not listed, a shell starts in its folder
and gets no command, and a file is opened only when it is a plain file of this
machine. What needs a look at the disk arrives after the first frame; such a
window goes behind the one that has the keys, so no key that was typed for a
panel gets to a shell.
"""
import collections
import json
import os
import re
import threading

from .. import text
from ..core import layouts, places, programs
from ..ui.desk import DeskWindow, JobsWindow, LeftOut, PaneWindow, WindowKind
from ..ui.fit import cut_middle
from ..ui.pick import pick
from ..ui.shellview import RemoteSession, SessionWindow
from ._console import Runner, start_folder, typed_in

__all__ = ["Layouts", "register"]

_WINDOWS = os.name == "nt"
#: Windows of one kind that a layout can open.
PANES, SESSIONS = 16, 8
#: Names in the message about windows that were not opened again.
NAMES = 3
#: The name of a conmux session or server.
_SESSION = re.compile(r"(?!\.\.?\Z)[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}\Z")
#: Sessions of one conmux server in the list; the bytes its answer has at the
#: most, and the seconds it may take.
LISTED, ANSWER, PATIENCE = 200, 1 << 16, 3.0


# ---------------------------------------------------------------------------
# windows with a shell or a program
# ---------------------------------------------------------------------------

def start(app, folder, location, argv=None, name=None):
    """A ``SessionWindow`` on no desk yet, or None after a message.
    ``folder``: the ``places.Here`` it starts in, None for the home folder;
    ``location``: what stands for that in the title and in a layout."""
    runner = Runner(app, argv)
    if not runner.begin(folder, lambda _status: app.invalidate()):
        return None
    return SessionWindow(app, runner, location, name, lambda win: close_session(app, win))


def close_session(app, win):
    """The user closes a window with a shell."""
    if win.runner.busy and not app.ask_yes(text.t("shell.leave.title"),
                                           text.t("session.leave")):
        return
    win.runner.end()
    app.desk_mode.remove(win)


def _home(app):
    return app.core.loc_local(os.path.expanduser("~"))


def _waiting(app, pane, argv=None, name=None):
    """A window for something that has yet to start: what the user types from
    now on is for that, and no panel gets it."""
    win = SessionWindow(app, Runner(app, argv), _home(app) if pane is None else pane.location,
                        name, lambda win: close_session(app, win))
    app.desk_mode.add(win, app.desk_mode.key("session"))
    return win


def _open(app, win):
    """Is the window still there? The user may have closed it."""
    return app.desk_mode.window_of(win) is not None


def _not_begun(app, win):
    """Nothing starts in the window: it goes, and what was typed there."""
    if _open(app, win):
        if typed_in(win.held):
            app.say(text.t("shell.dropped.start"), "warning", 8)
        app.desk_mode.remove(win)


def open_session(app, pane, argv=None, name=None, win=None):
    """A window with a shell in the folder of ``pane`` (the home folder when
    it is not one of this machine), or with the program ``argv``. ``win``: the
    window, when it is there already (``_waiting``)."""
    at = None if pane is None else pane.location
    if win is None:
        win = _waiting(app, pane, argv, name)

    def begin(_none=None):
        start_folder(app, pane, make)

    def failed(e):
        app.outside.failed(e)
        _not_begun(app, win)

    def make(folder):
        if not _open(app, win):
            return
        if win.runner.begin(folder, lambda _status: app.invalidate()):
            there = win.runner.began_in(folder)
            if not there and pane is not None and typed_in(win.held):
                app.say(text.t("shell.dropped.home"), "warning", 8)
            win.began(at if there else _home(app), there or pane is None)
        else:
            _not_begun(app, win)
    if argv is None:
        begin()
    else:                               # it was found some time ago, by its name
        app.work(programs.check, app.engine, argv[0], done=begin, failed=failed)


def sessions_of(said):
    """The sessions in ``said``, the bytes that ``conmux ls --json`` wrote:
    ``(name, windows, is a terminal attached?)`` of each, the first ``LISTED``
    at the most. One whose name is not a name here (``_SESSION``) is left out,
    and so is everything when the bytes are something else. Never raises."""
    try:
        found = json.loads(said.decode("utf-8"))
    except (AttributeError, ValueError, RecursionError):
        return []
    out = []
    for one in found[:LISTED] if isinstance(found, list) else ():
        name = one.get("name") if isinstance(one, dict) else None
        if isinstance(name, str) and _SESSION.match(name):
            windows = one.get("windows")
            out.append((name, windows if type(windows) is int and windows > 0 else 0,
                        bool(one.get("attached"))))
    return out


def _running(engine, path, server):
    """On a worker: the sessions of the conmux server ``server``, as
    ``sessions_of`` gives them. There are none also when the program ``path``
    does not start, says nothing of use, ends with an error or takes too
    long: no server runs, as a rule. It has the environment of ConNAV, as the
    window of a session has, so both mean the same server. Raises
    ``NoProgram``."""
    programs.check(engine, path)        # it was found some time ago, by its name
    try:
        said, whole, status = programs.answer([path, "ls", "-L", server, "--json"],
                                              ANSWER, PATIENCE)
    except OSError:
        return []
    return sessions_of(said) if whole and status == 0 else []


def open_conmux(app, pane):
    """A window with a session of conmux: a program like any other, found in
    ``PATH``. It is asked which sessions run on its server "default": the user
    picks one of them, or types a name where there is none. What is typed
    until then is for no panel (``Outside.holds``)."""
    held = app.outside.holds(text.t("outside.given_up", name="conmux"))

    def failed(e):
        if app.outside.begins(held, True):
            return
        if not isinstance(e, programs.NoProgram):
            raise e
        app.say(text.t("conmux.none"), "danger")

    app.work(programs.find, app.engine, "conmux", failed=failed,
             done=lambda path: _ask_conmux(app, pane, path, "default", held))


def _ask_conmux(app, pane, path, server, held=None):
    """Ask the conmux server ``server`` for its sessions, then show the list
    of them, or the box for a name when it has none. ``held``: what is typed
    meanwhile; without it the user typed the name of the server, and is told
    when there is nothing to pick."""
    typed = held is None
    if typed:
        held = app.outside.holds(text.t("outside.given_up", name="conmux"))
    again = "" if server == "default" and not typed else server + "/"

    def got(found):
        # what was typed was for the box: a list takes none of it
        if app.outside.begins(held, bool(found)):
            return
        if found:
            _pick_conmux(app, pane, path, server, found, again)
        else:
            if typed:
                app.say(text.t("conmux.no_sessions", name=server), "warning", 6)
            _name_conmux(app, pane, path, again)

    def failed(e):
        if not app.outside.begins(held, True):
            app.outside.failed(e)

    app.work(_running, app.engine, path, server, done=got, failed=failed)


def _pick_conmux(app, pane, path, server, found, again):
    """The sessions ``found`` of ``server`` in a list, and a last row for a
    name that is not among them: the box, with ``again`` in it."""
    wide = max(len(name) for name, _windows, _attached in found)
    rows = [text.t("conmux.row.attached" if attached else "conmux.row",
                   name=name.ljust(wide), count=windows) for name, windows, attached in found]
    got = pick(app, text.t("conmux.pick", name=server), rows + [text.t("conmux.other")],
               cut=cut_middle)
    if got is None or got[1] is None:
        return
    if got[1] < len(found):
        _attach_conmux(app, pane, path, server, found[got[1]][0])
    else:
        _name_conmux(app, pane, path, again)


def _name_conmux(app, pane, path, said=""):
    """The box for a name: ``SESSION``, ``SERVER/SESSION``, or ``SERVER/`` for
    the list of the sessions of that server."""
    said = app.input_box(text.t("conmux.title"), text.t("conmux.prompt"), said)
    if not said:
        return
    server, slash, session = said.strip().rpartition("/")
    if slash and not session and _SESSION.match(server):
        _ask_conmux(app, pane, path, server)
        return
    server = server or "default"
    if not _SESSION.match(server) or not _SESSION.match(session):
        app.say(text.t("conmux.bad_name", name=said), "danger")
        return
    _attach_conmux(app, pane, path, server, session)


def _attach_conmux(app, pane, path, server, session):
    """The window of a session. Both names are names (``_SESSION``): they go
    out as arguments. The window is there at once, for what is typed next."""
    open_session(app, pane, [path, "attach", "-L", server, "-t", session, "--no-status"], session)


def look_session(app, kept):
    """On a worker: ``(path, location)`` of the folder a stored window had,
    None for the home folder: nobody asked for this one now, so it must be a
    folder of this machine with no link on the way that leads elsewhere."""
    found = places.stored(app.engine, app.core, kept.get("folder"), True)
    folder = None if found is None else places.start_in(app.engine, app.core, found[1])[0]
    return None if folder is None else (folder, found[1])


def make_session(app, _kept, found):
    folder, at = found or (None, _home(app))
    win = start(app, folder, at)
    if win is None:
        raise LeftOut(text.t("shell.title"))
    return win


# ---------------------------------------------------------------------------
# windows with a pane
# ---------------------------------------------------------------------------

def open_pane(app, pane):
    """One more pane window, with the folder of the active one."""
    mode = app.desk_mode
    pane = pane or mode.active
    new = mode.copy_of(pane)
    mode.add_pane(new)
    new.open_stored()


def make_pane(app, kept, _found):
    tabs, at = app.tabs_of(kept)
    if not tabs:
        raise LeftOut(text.t("menu.pane"))
    return PaneWindow(app, app.new_pane(*tabs, at=at))


# ---------------------------------------------------------------------------
# layouts
# ---------------------------------------------------------------------------

class Layouts:
    """``app.layouts``. The loop thread, but for ``_write``."""

    def __init__(self, app):
        self.app = app
        #: The windows of a layout that wait for the disk, or None.
        self.pending = None
        self._todo = collections.deque()        # (name, layout or None), not yet in the file
        self._lock = threading.Lock()
        # where windows with a file open is kept beside the layouts
        self._place = app.desk_mode.wish = layouts.place(layouts.load())

    # ---- the start and the end -------------------------------------------------------
    def begin(self, name, named):
        """The desk of the last run, or the layout ``name``. ``named``: the
        folders of the command line, for the active pane and the target.
        False: there is none, and the two panels are what ConNAV begins
        with."""
        data = layouts.load()
        layout = layouts.read(data.get("last") if name is None else layouts.named(data).get(name))
        if layout is None:
            if name is not None:
                self.app.say(text.t("layout.none", name=name), "danger", 6)
            return False
        self.open(layout, named)
        return True

    def finish(self, app):
        """The end of the run: keep the desk as it is, or that there was
        none, and where the user left a window with a file."""
        self._write()
        mode, was, new = app.desk_mode, layouts.load(), {}
        for win in app.desk.order:
            mode.left(win)
        if mode.wish != self._place:
            new["document"] = list(mode.wish)
        if self.pending is None:        # else the file has more of it than the screen
            last = mode.layout() if mode.on else None
            if last is not None or was.get("last") is not None:
                new["last"] = last
        if new and app.save(layouts.NAME, dict(was, version=layouts.VERSION, **new), was):
            self._place = mode.wish

    # ---- the file ----------------------------------------------------------------------
    def _write(self):
        """Bring the changes that wait into the file. On any thread; why it
        failed, or None."""
        why = None
        with self._lock:
            while self._todo:
                why = layouts.change(*self._todo.popleft()) or why
        return why

    def _change(self, name, layout, said):
        self._todo.append((name, layout))

        def done(why):
            if why is not None:
                self.app.say(text.t("state.not_saved", why=why), "danger", 6)
            else:
                self.app.say(said)

        self.app.work(self._write, done=done)

    # ---- the commands ------------------------------------------------------------------
    def save(self, app, _pane):
        name = app.input_box(text.t("layout.save.title"), text.t("layout.save.prompt"), "")
        if not name:
            return
        name = name.strip()
        if not layouts.usable(name):
            app.say(text.t("layout.bad_name", count=layouts.LETTERS), "danger")
            return
        there = layouts.named(layouts.load())
        if name in there:
            if not app.ask_yes(text.t("layout.save.title"), text.t("layout.replace", name=name)):
                return
        elif len(there) >= layouts.NAMES:
            app.say(text.t("layout.full", count=layouts.NAMES), "warning")
            return
        self._change(name, app.desk_mode.layout(), text.t("layout.saved", name=name))

    def load(self, app, _pane):
        at = 0
        while True:
            there = layouts.named(layouts.load())
            names = list(there)
            got = pick(app, text.t("layout.load.title"), names, at, ("DELETE",),
                       text.t("layout.load.hint"))
            if got is None or got[1] is None:
                return
            key, at = got
            name = names[at]
            if key == "DELETE":
                if app.ask_yes(text.t("layout.load.title"), text.t("layout.remove", name=name)):
                    self._change(name, None, text.t("layout.removed", name=name))
                return
            layout = layouts.read(there[name])
            if layout is None:
                app.say(text.t("layout.none", name=name), "danger")
                continue
            self.open(layout)
            return

    # ---- the windows of a layout -------------------------------------------------------
    def open(self, layout, named=None):
        """Make the windows of ``layout``. The panes there are now go; so do
        shells that do nothing and files without changes. A shell at work
        and a text that is not saved stay, behind the others. ``named``: at
        the start, the folders of the command line; no pane has opened its
        folder yet then."""
        app, mode = self.app, self.app.desk_mode
        old, before, stay = list(app.panes), mode.windows, []
        if not mode.on:
            app.panels.drop_cover()
            mode.begin()
        for win in before:
            child = win.child
            if isinstance(child, SessionWindow):
                if child.runner.busy or child.runner.argv is not None and child.runner.running:
                    stay.append(win)
                    continue
                child.runner.end()
                mode.remove(child)
            elif getattr(child, "dirty", False):
                stay.append(win)
            elif isinstance(child, (PaneWindow, JobsWindow)):
                mode.remove(child)
            else:
                child.close()
        keys, late, lost, count = {}, [], [], collections.Counter()
        for key, name, state in layout.windows:
            kind = app.window_kinds.get(name)
            count[name] += 1
            if kind is None or kind.most is not None and count[name] > kind.most:
                said = "desk.kind." + name
                lost.append(text.t(said) if text.has(said) else name)
            elif kind.look is not None:
                late.append((key, name, kind, state))
            else:
                self._make(keys, lost, key, name, kind, state, None)
        panes = [w.child.pane for w in keys.values() if isinstance(w.child, PaneWindow)]
        reused = None
        if not panes:                   # there is always one
            reused = old[0] if old else app.panels.panes[0]
            old.remove(reused)
            mode.add_pane(reused)
            panes = [reused]
        self._stack(layout.desk, keys, stay)
        front = app.pane or next(
            (w.child.pane for w in reversed(app.desk.wins)
             if w.open and isinstance(w.child, PaneWindow)), panes[-1])
        mode.show(front)
        aim = keys.get(layout.target)
        rest = [p for p in panes if p is not front]
        mode.active = front
        mode.aim(aim.child.pane if aim is not None and isinstance(aim.child, PaneWindow)
                 else rest[-1] if rest else None)
        for pane in old:
            app.drop_pane(pane)
        if named is None:               # it shows what it did, open or by name only
            panes = [p for p in panes if p is not reused]
        self._folders(panes, front, named or ())
        lost += [text.t("layout.more", count=layout.more)] if layout.more else []
        if late:
            self._later(layout, keys, late, lost, stay)
        else:
            self._tell(lost)

    def _folders(self, panes, front, named):
        """List the folders; those of the command line go before the stored
        ones."""
        app = self.app
        given = dict(zip((front, app.desk_mode.target), named))
        for pane in panes:
            at = given.pop(pane, None)
            if at is not None:
                pane.go(at, None, step=None, climb=True, trust=places.NAMED)
            else:
                app.open_first(pane)
        for at in given.values():       # there is no target for it
            if at is not None:
                pane = app.desk_mode.copy_of(front)
                app.desk_mode.add_pane(pane)
                pane.go(at, None, step=None, climb=True, trust=places.NAMED)
                app.desk_mode.show(front)

    def _make(self, keys, lost, key, name, kind, state, found):
        app = self.app
        try:
            if kind.key is not None and app.desk.find(kind.key) is not None:
                return
            child = kind.make(app, state, found)
        except LeftOut as e:
            lost.append(str(e))
            return
        keys[key] = app.desk_mode.add(child, kind.key or app.desk_mode.key(name))

    def _stack(self, places_, keys, stay):
        """The windows of a layout at their places; those of ``stay``, which
        were there before, lie below all others."""
        desk = self.app.desk
        self.app.desk_mode.restack(places_, keys)
        for win in list(desk.wins):
            if win.open and win not in stay:
                desk.lift(win)

    def _later(self, layout, keys, late, lost, stay):
        """The windows that wait for the disk."""
        app = self.app
        self.pending = asked = object()

        def look():
            out = []
            for key, name, kind, state in late:
                if name == "session":
                    out.append((key, name, kind, state, None, None))
                    continue            # its folder is looked at right before the start
                try:
                    out.append((key, name, kind, state, kind.look(app, state), None))
                except LeftOut as e:
                    out.append((key, name, kind, state, None, str(e)))
            return out

        def done(found):
            if self.pending is not asked:
                return                  # another layout came
            mode, front = app.desk_mode, app.desk.active()
            if not mode.on:
                self.pending = None
                return
            while found:
                key, name, kind, state, got, why = found.pop(0)
                if why is not None:
                    lost.append(why)
                elif name == "session" and got is None:
                    app.work(kind.look, app, state, failed=failed,
                             done=lambda got, one=(key, name, kind, state): done(
                                 [one + (got or False, None)] + found))
                    return
                else:
                    self._make(keys, lost, key, name, kind, state, got)
                    if front is not None:
                        app.desk.lift(front)    # the next one may be looked at first
            self.pending = None
            for key, win in list(keys.items()):
                if win not in app.desk.wins:
                    del keys[key]       # the user has closed it meanwhile
            self._stack(self._late_places(layout.desk, keys, late), keys, stay)
            if front is not None:
                app.desk.lift(front)
            self._tell(lost)

        def failed(e):
            if self.pending is asked:
                self.pending = None
            app._pump_failed(e, None)

        app.work(look, done=done, failed=failed)

    def _late_places(self, desk, keys, late):
        """``desk``, with the windows that were there from the start where
        the user has them by now."""
        new, now = {entry[0] for entry in late}, {}
        for entry in self.app.desk.snapshot()["windows"]:
            now[entry["key"]] = entry
        out = []
        for entry in desk["windows"]:
            win = keys.get(entry["key"])
            if win is not None and entry["key"] not in new:
                entry = dict(now[win.key], key=entry["key"])
            out.append(entry)
        return {"version": 1, "windows": out}

    def _tell(self, lost):
        if lost:
            names = ", ".join(cut_middle(name, 40) for name in lost[:NAMES])
            if len(lost) > NAMES:
                names += " +%d" % (len(lost) - NAMES)
            self.app.say(text.t("layout.left_out", names=names), "warning", 8)


# ---------------------------------------------------------------------------
# F12
# ---------------------------------------------------------------------------

def show_windows(app, _pane):
    """The list of all windows, the one in front first."""
    mode, at = app.desk_mode, 0
    while True:
        wins, rows = [], []
        for win in reversed(app.desk.wins):
            child = win.child
            if isinstance(child, PaneWindow):
                kind, said = "pane", child.pane.location
            elif child is app.panels:
                kind, said = "panels", " | ".join(p.location for p in app.panels.panes)
            elif isinstance(child, SessionWindow):
                kind, said = "session", child.name or child.at()
            elif isinstance(win, DeskWindow):
                kind = (mode.kind_of(child) or ("window",))[0]
                said = getattr(child, "location", None) or child.title_text()
            else:
                kind, said = "shell", text.t("shell.title")
            mark = "\u00bb" if isinstance(child, PaneWindow) and child.pane is mode.target else " "
            name = "desk.kind." + kind
            wins.append(win)
            rows.append(("%s %-9s" % (mark, text.t(name) if text.has(name) else kind), said))
        got = pick(app, text.t("desk.list.title"), rows, at, ("INSERT", "DELETE"),
                   text.t("desk.list.hint"), search=True)
        if got is None or got[1] is None:
            return
        key, at = got
        win = wins[at]
        if key == "ENTER":
            if win in app.desk.wins:
                app.desk.lift(win)
            return
        if key == "INSERT":
            if isinstance(win.child, PaneWindow):
                mode.aim(win.child.pane)
        elif isinstance(win, DeskWindow):
            win.child.close()
            if app.overlay is None and app.desk.find(win.key) is win:
                return                  # it stays, or something is still asked


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------

def register(app):
    app.layouts = kept = Layouts(app)
    app.save_hooks.append(kept.finish)
    app.window_kinds.update({
        "pane": WindowKind(PaneWindow, lambda app, win: win.pane.state(), make_pane, most=PANES),
        # (a shell on a server is not opened again: nothing connects by itself)
        "session": WindowKind(SessionWindow, lambda app, win: None if isinstance(
            win, RemoteSession) else {"folder": win.at()}, make_session,
                              look_session, most=SESSIONS),
        "jobs": WindowKind(JobsWindow, lambda app, win: {}, lambda app, _kept, _found:
                           JobsWindow(app), key="jobs", most=1)})
    mode, desk = app.desk_mode, app.desk
    app.status_sources.append(lambda app: mode.aimed())

    def on(app):
        return mode.on

    def front(app=None):
        win = desk.active()
        return win if mode.on and isinstance(win, DeskWindow) else None

    def show_jobs(app, _pane):
        win = desk.find("jobs")
        if win is None:
            mode.add(JobsWindow(app), "jobs")
        else:
            desk.lift(win)

    def add(name, fn, menu, when=None, **kw):
        app.add_command(name, fn, menu="window/%d" % menu, scope="app", when=when, **kw)

    def of_desk(name, fn, menu, when=None, **kw):
        add(name, fn, menu, lambda app, pane: mode.on and (when is None or bool(when())),
            shown=on, **kw)

    add("desk.mode", lambda app, pane: mode.toggle(), 40, keys=("ALT_F9",),
        checked=lambda app, pane: mode.on)
    add("desk.list", show_windows, 41, keys=("F12",))
    of_desk("desk.pane", open_pane, 50)
    add("desk.session", lambda app, pane: open_session(app, pane or mode.active), 51)
    add("desk.conmux", lambda app, pane: open_conmux(app, pane or mode.active), 52,
        lambda app, pane: not _WINDOWS, shown=lambda app: not _WINDOWS)
    of_desk("desk.jobs", show_jobs, 53)
    app.add_command("desk.target", lambda app, pane: mode.aim_next(), keys=("SHIFT_F9",),
                    menu="window/60", scope="panels", shown=on,
                    when=lambda app, pane: mode.on and mode.target is not None)
    of_desk("desk.tile", lambda app, pane: mode.tile(), 70)
    of_desk("desk.cascade", lambda app, pane: mode.tile(cascade=True), 71)
    of_desk("desk.tile_documents", lambda app, pane: mode.tile_documents(), 72, mode.documents)
    of_desk("desk.cascade_documents", lambda app, pane: mode.tile_documents(cascade=True), 73,
            mode.documents)
    of_desk("desk.maximise", lambda app, pane: desk.toggle_max(front()), 74, front,
            checked=lambda app, pane: front().maxed)
    of_desk("desk.minimise", lambda app, pane: desk.close(front()), 75, front)
    of_desk("desk.move", lambda app, pane: desk.begin_move_size(), 76,
            lambda: front() is not None and not front().maxed)
    of_desk("desk.next", lambda app, pane: desk.cycle(), 77)
    of_desk("desk.close", lambda app, pane: front().child.close(), 78, front)
    of_desk("layout.save", kept.save, 80, lambda: kept.pending is None)
    add("layout.load", kept.load, 81)

    def in_jobs(name, fn, menu, key):
        app.add_command(name, fn, keys=(key,), menu="jobs/%d" % menu, scope=JobsWindow,
                        when=lambda app, win: win.entry is not None)

    in_jobs("jobs.window.open", lambda app, win: win.act("ENTER"), 10, "ENTER")
    in_jobs("jobs.window.pause", lambda app, win: win.act("p"), 11, "p")
    in_jobs("jobs.window.log", lambda app, win: win.act("l"), 12, "l")
    in_jobs("jobs.window.cancel", lambda app, win: win.act("DELETE"), 20, "DELETE")
