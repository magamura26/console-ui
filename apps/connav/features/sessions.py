"""The session manager: the list of the sessions, connecting and disconnecting.

A session is an entry of the user's list: a server, how it is reached (SFTP or
SCP through the ``ssh`` of the system, or FTP by the engine), and what is set for
it. ``features._session_list`` has the file and what an entry may hold,
``features._session_form`` the form.

In a location the session is a *site*, one word made out of its name: its
folders are ``sftp:<site>/<path>``, ``scp:<site>/<path>`` or ``ftp:<site>/<path>``,
and the panels, the jobs, the viewer and the editor take them like any other
place that is not on the disk. The code says "site" for that word (``name`` in the
methods here), and ``Sessions.entry`` finds the entry for it. The name of a
session can have folders in it, ``work/box``: the list walks them.

There is no way from here to a saved password. It is in the secret store
(``core.secret_store``), encrypted under the master password, and nowhere else;
what the user types into the form or a question goes to the engine in one call.
Two sessions with the same kind, user, host and port share one. It goes with the
last session that has the account, and when the account of a session is changed.
The menu of the list (F2) makes, changes, locks and resets the store. It has the
import of a NetBox file too (``features._import``).

The file is read again before every change and written at once, on a worker
thread, like the hotlist. What it holds is not trusted: an entry is checked
(``problems``) in the form, and again right before a connect, so a file that was
edited by hand never reaches ssh unchecked. A name that is not in the list is a
message and never a lookup.

Connecting is the user's own action, each time: a session picked in the location
menu or in the list, "Connect" in the form, ``sftp:<session>`` typed in the command
line, Enter on a panel that says it is not connected. ssh is started on a worker
thread (``Sessions.reach``); a box says so meanwhile, what is typed is dropped, and
Escape gives up and ends the session. Nothing here connects by itself: not at the
start for a panel that was on a site, and not after a session ended. Such a
panel shows its place by name and a line (``Sessions.line``), and Enter connects.

What ssh asks while it connects, it asks the engine (``core.remote``, module
text), and what the engine has no answer for is a dialog here (``asked``): a
password or a passphrase that is not saved and anything else that is typed,
in a field that does not show it; the key of a host as a question with the
words of ssh, to which No is the answer that is ready and which no code
answers. The box of the connect makes room for it, and Cancel in it gives the
connect up. A question whose ssh has ended closes by itself. A typed password
goes into the secret store when the user ticks "Save" and the server took it;
the store is made then, with a master password typed twice, or opened with
it. A saved password that the server does not take is given once: the connect
ends, a dialog says so and asks for the password, and connecting again with
what was typed is the user's act.

A session is on the server it was opened with, whatever the list says later.
So an entry that is connected keeps its name, kind, host, user, port and key file
in the form (the rest may change), and ``Sessions`` remembers what each
session was opened with: when the file has another entry by then, changed by
hand or by another ConNAV, ``connect`` goes on with nothing before the user
has said so (``_other``: disconnect and connect with the entry of the list, or
cancel).

A session stays open when no panel shows its site any more: jobs may work
there, and going back costs nothing. The right end of the key bar names the
sessions that are connected. "Disconnect" (the location menu, the menu of the
list, the Commands menu) ends one; the end of ConNAV ends all of them.
"""
import collections
import re
import threading
import time

from console_ui.dialogs import buttons_box, form_dialog
from console_ui.menus import popup_menu
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text
from ..core import engine, places, programs, remote, secret_store, state
from ..ui.ask_rows import ask_rows
from ..ui.fit import bounded, cut_middle, wrapped
from ..ui.pick import pick
from . import _ftp, _import, _session_form
from ._session_list import KINDS, MAX_SESSIONS, STATE, bound, entry_of, load, new_entry, problems, \
    site_name

__all__ = ["MENU_ENTRIES", "Sessions", "register"]

#: Sessions in the location menu. The list has all of them.
MENU_ENTRIES = 20
#: The keys of the list.
KEYS = ("INSERT", "F4", "F5", "F8", "DELETE", "F2")
#: Lines of what ssh said that a dialog shows, the characters of one, and the
#: columns they are broken at.
LINES, LONG, WIDE = 12, 400, 60
#: Columns of the name of a session in a message.
SHORT = 40
#: Seconds a worker waits in the engine for a question of ssh before it asks
#: again.
WATCH = 1.0
#: Seconds the login for the names of owners has to go after Escape. When the box
#: is still there then, the next Escape gives the session up too.
WAY_OUT = 3.0
#: How often a session that was given up is ended again while its connect goes on:
#: its ssh may not have been started when it was given up.
AGAIN = 0.1


def words(said, most=LINES):
    """What ssh or the engine said, as rows of a dialog: the last lines of
    it, each of a length a dialog can hold. They are made safe to draw where
    they are shown."""
    lines = [line.strip() for line in (said or "").splitlines() if line.strip()]
    return [("", bounded(line, LONG)) for line in lines[-most:]]


def _about(one):
    """An entry in one row: who, where, and the folder it starts in."""
    host, user, port, start = (one[key] for key in ("host", "user", "port", "start"))
    said = "%s" % (host,) if user is None else "%s@%s" % (user, host)
    if port is not None:
        said += ":%s" % (port,)
    said = "%s: %s" % (one["kind"], said)
    return said if start is None else "%s  %s" % (said, start)


def _short(name):
    """The name of a session in a message."""
    return cut_middle(text.shown(name), SHORT)


def _engine_script():
    """The script that builds the engine and the helper program."""
    return engine.build_script()


class Sessions:
    """The sessions of a running ConNAV (``app.sites``). All methods belong to
    the loop thread. ``name``: the site of a session, as its locations have it.

    ``reach``   ``fn(name, entry) -> remote.Opened``: starts ssh for an entry
                that was checked, and waits; ``Remote.connect``. Called on a
                worker thread."""

    def __init__(self, app):
        self.app = app
        self.remote = remote.Remote(app.engine)
        self.reach = self.remote.connect
        self._view = None                       # the list with the changes under way, or None
        self._waiting = collections.deque()     # changes no worker has taken yet
        self._out = 0                           # workers that have not reported
        self._why = None                        # a failure nobody was told of
        self._lock = threading.Lock()
        self._busy = set()                      # sites that are being connected
        self._leaving = set()                   # given up, and the connect has not ended yet
        self._opened = {}                       # site -> the entry its session was opened with
        self._words = {}                        # site -> the id of the entry that had it in this run
        self._naming = threading.Lock()
        self._told = {}                         # site -> the session whose end was said
        self._said = (0.0, "")                  # when the status was made, and the text
        self._store = None                      # the secret store, from the first connect on
        self.known = _ftp.Known(app)            # certificates, and sites without TLS

    # ---- the list --------------------------------------------------------------------
    def now(self):
        return self._read() if self._view is None else self._view

    def _read(self):
        """The list of the file. The sites in it are remembered, so that none of
        them gets to another session in this run (``placed``). On any thread."""
        data = load()
        with self._naming:
            for one in data["sessions"]:
                self._words.setdefault(one["site"], one["id"])
        return data

    def entry(self, name):
        """The entry whose site is ``name``, or None: it is not in the list."""
        return next((one for one in self.now()["sessions"] if one["site"] == name), None)

    def called(self, name):
        """What the user calls the session whose site is ``name``, for a
        message."""
        one = self.entry(name) or self._opened.get(name)
        return _short(name if one is None else one["name"])

    def change(self, fn):
        """Apply ``fn(data)`` to what the dialogs show, and to the file, read
        again, on a worker thread."""
        old = self.now()
        view = dict(old, sessions=list(old["sessions"]))
        fn(view)
        self._view = view
        self._waiting.append(fn)
        self._out += 1
        self.app.work(self._write, done=self._written, failed=self._written)

    def _write(self):
        """Apply the changes that wait to the file. On any thread."""
        with self._lock:
            data, n = None, 0
            while self._waiting:
                data = self._read() if data is None else data
                self._waiting.popleft()(data)
                n += 1
            if n:
                self._why = state.save(STATE, data)

    def _written(self, failure):
        self._out -= 1
        why, self._why = self._why if failure is None else str(failure), None
        if not self._out:
            self._view = None                   # the file has it all, or it never will
        if why is not None:
            self.app.say(text.t("state.not_saved", why=why), "danger", 6)

    def finish(self, app):
        """The end of the run: the workers report to nobody any more."""
        self._write()
        if self._why is not None:
            app.save_errors.append(self._why)
        self.known.finish(app)

    def replace(self, old, new):
        """Put ``new`` in the place of the entry ``old``, or take that out
        (None). It is found by its id: its name and its row may be other ones
        by now. What stands for it in a location is one of its own."""
        def fn(data):
            known = data["sessions"]
            for i, one in enumerate(known):
                if one["id"] == old["id"]:
                    known[i:i + 1] = [] if new is None else [self.placed(new, one, known)]
                    break
        self.change(fn)

    def add(self, new):
        self.change(lambda data: data["sessions"].append(self.placed(new, None, data["sessions"])))

    def placed(self, new, old, known):
        """``new`` with its site: that of ``old`` while the name is the same. It
        is never one that another session had in this run, also when that one is
        gone or has another name now: a place that is kept somewhere (a panel,
        the hotlist, the history) would lead to another server. On any thread."""
        if old is not None and old["name"] == new["name"]:
            return dict(new, site=old["site"])
        with self._naming:
            taken = {one["site"] for one in known if one["id"] != new["id"]}
            taken.update(site for site, whose in self._words.items() if whose != new["id"])
            site = site_name(new["name"], taken)
            self._words[site] = new["id"]
        return dict(new, site=site)

    # ---- sessions --------------------------------------------------------------------
    def state_of(self, name):
        """The ``remote.State`` of the site, None when it has no session (or
        when ``name`` can be no site)."""
        try:
            return self.remote.state(name)
        except (self.app.core.EngineError, TypeError, ValueError, UnicodeError):
            return None

    def opened_with(self, name):
        """The ``remote.Site`` the open session of ``name`` was opened with,
        whatever the list says now; None when it is not connected."""
        found, was = self.state_of(name), self._opened.get(name)
        if found is None or not found.connected or was is None:
            return None
        return entry_of(was)

    def sessions(self):
        """The sites that are connected now, sorted."""
        try:
            names = self.remote.sites()
        except self.app.core.EngineError:
            return []
        out = []
        for name in names:
            found = self.state_of(name)
            if found is not None and found.connected:
                out.append(name)
        return sorted(out)

    def line(self, name):
        """None when the site ``name`` is connected, else the line a panel
        shows in the place of its folders. A session that ended by itself is
        said once, with the last words of ssh. Nothing is started here."""
        found = self.state_of(name)
        if found is None:
            return text.t("sftp.pane.offline")
        if found.connected:
            return None
        if found.state != "closed":
            return text.t("sftp.pane.connecting")
        if self._told.get(name) != found.pid:
            self._told[name] = found.pid
            why = self._last_words(found)
            said = "%s: %s" % (text.error(found.code or "not-connected"), self.called(name))
            if why:
                said += " (%s)" % cut_middle(text.shown(why[0][1]), 80)
            self.app.say(said, "danger", 10)
            self._fresh()
        return text.t("sftp.pane.ended")

    @staticmethod
    def _last_words(found, most=6):
        """Why the session ``found`` (a ``remote.State``) ended, as rows of a
        dialog: what the engine says of it, then the last of what ssh wrote
        that is not in there already."""
        rows = words(found.detail, most)
        have = {said for _head, said in rows}
        return rows + [row for row in words(found.messages, most) if row[1] not in have]

    def status(self, _app):
        """The right end of the key bar: the sites that are connected, also
        those no panel shows."""
        at, said = self._said
        now = time.monotonic()
        if now - at > 1.0 or now < at:
            names = self.sessions()
            said = "" if not names else text.t(
                "sftp.status", sites=", ".join(self.called(name) for name in names[:3])
                + (", \u2026" if len(names) > 3 else ""))
            self._said = (now, said)
        return said

    def _fresh(self):
        """The sessions are other ones now: the status says so at once."""
        self._said = (0.0, "")
        self.app.invalidate()

    def _title(self, name):
        """The title of a dialog about the site ``name``."""
        one = self.entry(name) or self._opened.get(name) or {}
        kind = one.get("kind")
        return text.t((kind if kind in KINDS else KINDS[0]) + ".title", site=self.called(name))

    def _of_session(self, name, at):
        """The folder ``at`` of the site ``name``, a location, as the open
        session has it: an entry that was of another kind has left panels with
        locations of that one. The path is the same."""
        core, found = self.app.core, self.state_of(name)
        if found is None or not found.start or not places.can(core, at, "site"):
            return at
        return core.loc_scheme(found.start) + at[at.index(":"):]

    # ---- connecting ------------------------------------------------------------------
    def enter(self, pane, name, at):
        """Enter on a panel that shows a folder of the site ``name`` by name
        only. After a session that ended by itself the user sees why first,
        and "Connect again" is his answer."""
        found = self.state_of(name)
        if found is not None and found.state == "closed" and self.entry(name) is not None:
            lines = ["%s: %s" % (text.error(found.code or "not-connected"), self.called(name))]
            for _head, said in self._last_words(found):
                lines += wrapped(text.shown(said), WIDE)
            # (no key counts that was typed before the question was seen)
            got = self.app.unasked(
                buttons_box, self.app, self._title(name), lines[:LINES],
                [text.t("sftp.again"), text.t("dest.cancel")], default=0, escape=1, icon="!",
                role="warning")
            if got != 0:
                return False
        return self.connect(pane, name, at)

    def again(self, app, pane):
        """The command "Connect again": as Enter on such a panel."""
        return self.enter(pane, pane.source.site, pane.location)

    def connect(self, pane, name, at=None, password=None):
        """Show the site ``name`` in ``pane``: its folder ``at``, a location,
        or the one the session starts in. A site that has no session is
        connected first, after its entry was checked; one that is not in the
        list is a message. ``password``: what the user typed for this connect,
        given once in the place of a saved one. When no folder was named, the
        other panel goes to the local folder of a session that opens. False
        when the panel does not get there."""
        app = self.app
        if at is not None and places.can(app.core, at, "site") and "/" not in at:
            at = None                           # the site alone names no folder
        found = self.state_of(name)
        live = found is not None and found.connected
        one = self.entry(name)
        if name in self._leaving:
            # (also when a session is open: it is on its way out, and can be the
            # one on the server that the list does not name any more)
            app.say(text.t("sftp.leaving", site=self.called(name)), "warning")
            return False
        if live and self._bound(name, one):
            return self._arrive(pane, name, at or found.start)
        # From here on a session that is open is one on another server than the
        # list names now (the file was changed by hand, or by another ConNAV):
        # nothing goes on with it before the user has said so.
        if one is None:
            if not live:
                app.say(text.t("sftp.unknown", site=self.called(name)), "warning", 8)
            elif self._other(name, None):
                self.disconnect(name)
            return False
        wrong = problems(app.core, self.remote, one, places.LONGEST)
        if wrong:
            app.unasked(ask_rows, app, self._title(name),
                        text.t("sftp.refused"),
                        [(text.t("sftp.field." + field) + ": ", rule)
                         for field, rule in wrong.items()], [text.t("dest.ok")], whole=True)
            return False
        if live and not self._other(name, one):
            return False
        if name in self._busy:
            return False
        if _ftp.is_plain(one) and not self.known.plain(one, self._title(name)):
            return False
        if live and not app.remote_shells.may_end(name):
            return False
        if live:
            app.remote_shells.end_all(name)     # they are on the other server
        self._busy.add(name)

        def reach():
            if live:
                self.remote.close(name)         # the yes was for this: the old session ends first
            return self.reach(name, entry, **dict(pin, **given))

        def pinned():
            """What the engine is told besides: the certificate of the server."""
            return {"pin": self.known.pin(one)} if entry.kind == "ftp" else {}

        try:
            entry = entry_of(one)
            self.store()                        # the engine knows where the saved passwords are
            typed, pin = None if password is None else (password, False), pinned()
            given = {} if password is None else {"password": password}
            how, got = self._wait(name, reach)
            # The server did not take the password. It was given once; what
            # the user types now is tried once, and that is his act.
            while how == "error" and getattr(got, "code", None) == remote.WRONG_PASSWORD:
                typed = self._password(name, got)
                if typed is None:
                    how, got = "left", None
                    app.say(text.t("sftp.given_up", site=self.called(name)))
                    break
                pin = pinned()
                how, got = self._wait(name, lambda: self.reach(name, entry, password=typed[0],
                                                               save=typed[1], **pin))
        finally:
            self._busy.discard(name)
        self._fresh()
        if how != "ok":
            if live:
                self._opened.pop(name, None)
                self._reread(name)              # what they show is of a session that has ended
            if how == "error":
                self._failed(name, got)
            return False
        self._opened[name] = one
        app.remote_shells.connected(name, typed is not None and not typed[1])
        self._told.pop(name, None)
        found = self.state_of(name)
        if found is not None and found.notes:
            # (the start folder of the entry is none there, for one)
            app.say(cut_middle(text.shown(found.notes[-1]), 120), "warning", 8)
        if live:
            self._reread(name, pane)            # the rows of the other server go
        there = self._arrive(pane, name, at or got.start)
        if there and at is None and one["local"] is not None:
            # nobody typed or picked that folder now: when it leads to a server,
            # the panel asks
            other = app.other_pane if pane is app.pane else app.pane
            if other is not None and other is not pane:
                other.go(one["local"])
        return there

    def _bound(self, name, one):
        """Is the open session of the site ``name`` the one the entry ``one``
        of the list asks for? No for a site that is in no list any more."""
        was = self._opened.get(name)
        return one is not None and (was is None or bound(was) == bound(one))

    def _other(self, name, one):
        """The session of ``name`` was opened with another entry than ``one``,
        which the list has now (None: it has none). Say so and ask: True when
        the user wants the session ended, and with an entry the new one opened.
        Cancel comes first, and no key counts that was typed before."""
        app = self.app
        was = self._opened.get(name)
        rows = [] if was is None else [(text.t("sftp.other.open") + " ", bounded(_about(was), LONG))]
        if one is not None:
            rows.append((text.t("sftp.other.list") + " ", bounded(_about(one), LONG)))
        said = text.t("sftp.other" if one is not None else "sftp.other.gone", site=self.called(name))
        yes = text.t("sftp.other.yes" if one is not None else "sftp.other.gone.yes")
        return app.unasked(ask_rows, app, self._title(name), said, rows,
                           [yes, text.t("dest.cancel")], whole=True) == 0

    def reread(self, name):
        """A program has run on the server of the site ``name``: the panels
        there read their folders again, where they are."""
        app = self.app
        for pane in app.panes:
            if not pane.held and pane.move is None \
                    and places.site_of(app.core, pane.location) == name:
                pane.refresh(ask=False)

    def _reread(self, name, but=None):
        """The panels that show folders of the site ``name`` read them again:
        from the session it has now, or they say that it has none."""
        app = self.app
        for pane in app.panes:
            if pane is not but and not pane.held \
                    and places.site_of(app.core, pane.location) == name:
                pane.go(self._of_session(name, pane.location), step=None, ask=False)

    def _arrive(self, pane, name, at):
        """The site is connected: the panel goes to ``at``, and the panels
        that waited for the site show their folders again."""
        app = self.app
        at = self._of_session(name, at)
        # connecting was the yes to this server (the block ``places.way`` asks about)
        server = places.server_of(app.engine, app.core, at)
        if server is not None:
            places.allow(app.allowed, (places.Block(server, "server"),))
        for other in app.panes:
            if other is not pane and other.held and other.source.site == name \
                    and other.move is None:
                other.go(self._of_session(name, other.location), other.tab.cursor, step=None,
                         ask=False)
        return pane.go(at, trust=places.PICKED)

    def _box(self, title, lines):
        """``draw(scr)`` of a box that says what is being waited for."""
        app = self.app

        def draw(scr):
            pal = app.palette
            fg, bg = part(pal, "dialog", "fg"), part(pal, "dialog", "bg")
            w = min(scr.cols, max([display_width(line) for line in lines]
                                  + [display_width(title) + 2]) + 6)
            h = len(lines) + 2
            x, y = max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2)
            scr.shadow(x, y, w, h)
            scr.box(x, y, w, h, part(pal, "dialog", "border"), bg, "single")
            scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
            scr.text_center(x, y, w, " %s " % title, part(pal, "dialog", "titleFg"),
                            part(pal, "dialog", "titleBg"), BOLD, clip=w - 4, ellipsis=True)
            for i, line in enumerate(lines):
                scr.text(x + 3, y + 1 + i, line, fg, bg, clip=w - 6, ellipsis=True)

        return draw

    def _wait(self, name, call):
        """Run ``call()``, which connects, on a worker thread, with a box on
        the screen until it has ended: ``("ok", result)``, ``("error", e)``, or
        ``("left", None)`` when the user gave it up with Escape, or with
        Cancel in a question of ssh; the session is ended then, also one that
        opens a moment later. What else is typed meanwhile is for nobody.

        A second worker waits in the engine for a question of ssh
        (``Remote.question``), a second at a time. When one comes, the box
        makes room for its dialog (``asked``) and comes back after the
        answer.

        When the session is open and ``call`` has not ended, the login for the
        names of owners goes on (``Site.names``). The box and the title of a
        question say so. Escape, and Cancel in a question, end that login
        alone then (``Remote.leave_names``): its ssh goes, no question of it is
        shown any more, and the session stays. When the box is still there
        ``WAY_OUT`` seconds later, Escape gives everything up, and the box says
        that. A session that was there before ``call`` is none of this: ``call``
        ends it first."""
        app = self.app
        #: ``over``: when the login for the names was given up, None: it was not.
        box = {"got": None, "left": False, "asked": None, "seen": 0, "over": None,
               "watched": False, "timer": None}
        before = self.state_of(name)
        one = self.entry(name) or {}
        wanted = one.get("kind") == "sftp" and bool(one.get("names"))
        lines = [text.t("sftp.connecting", site=self.called(name)),
                 text.t("sftp.connecting.esc")]

        def close():
            """End the session, until ``call`` has ended: a session that it
            opens after this would ask its questions with nobody there."""
            last = gone()

            def closed(_was):
                self._fresh()
                if last:
                    self._leaving.discard(name)
                elif not gone():
                    box["timer"] = app.call_later(AGAIN, close)

            try:
                app.work(self.remote.close, name, done=closed, failed=closed)
            except Exception:
                if last:                        # nobody comes after this one
                    self._leaving.discard(name)
                raise

        def ended(how, got):
            box["got"] = (how, got)
            if box["left"]:
                if box["timer"] is not None:
                    box["timer"].cancel()
                close()

        def done(result):
            ended("ok", result)

        def failed(e):
            ended("error", e)

        def watch():
            if not box["watched"]:
                app.work(self.remote.question, name, box["seen"], WATCH, done=watched,
                         failed=lambda _e: box.update(watched=False))
                box["watched"] = True

        def for_names():
            """Is the session open, and the login for the names what goes on?"""
            state = self.state_of(name) if wanted else None
            return state is not None and state.connected \
                and (before is None or state.pid != before.pid)

        def late():
            """Is the time over that the login for the names had to end?"""
            return box["over"] is not None and time.monotonic() - box["over"] >= WAY_OUT

        def leave():
            if box["over"] is None:
                app.work(self.remote.leave_names, name, done=lambda _was: None, failed=stays)
                box["over"] = time.monotonic()

        def stays(_e):
            """The login for the names was not ended: Escape may try again."""
            box["over"] = None
            if box["asked"] is None and not gone():
                watch()

        def give(id, answer, save):  # noqa: A002
            """An answer for the login for the names; none is its end."""
            if answer is None:
                leave()
            elif box["over"] is None:
                self.remote.answer(name, id, answer, save)

        def watched(question):
            box["watched"] = False
            if box["got"] is not None or box["left"] or box["over"] is not None:
                return                          # nobody waits for a question any more
            if question is None:
                watch()
            else:
                box["asked"] = question

        def gone():
            return box["got"] is not None

        app.work(call, done=done, failed=failed)
        watch()
        title = self._title(name)
        draw = self._box(title, lines)

        def handle(ev):
            if ev == "ESCAPE" and for_names() and not late():
                leave()
                return app._CONTINUE
            return "left" if ev in ("ESCAPE", "EOF") else app._CONTINUE

        def finished():
            if for_names():
                # (what Escape does now)
                said = [text.t("sftp.names.title", site=self.called(name)),
                        text.t("sftp.connecting.esc" if late() else "sftp.names.esc")]
                if lines != said:
                    lines[:] = said
                    app.invalidate()
            return gone() or box["asked"] is not None

        while True:
            got = app.modal(handle, draw, finished=finished)
            app.drop_typed()
            if got == "left" or gone() or box["asked"] is None:
                break
            question, box["asked"] = box["asked"], None
            if box["over"] is not None:
                continue                        # it came while its login was ended
            if for_names():
                if not self.asked(name, question, gone, give,
                                  text.t("sftp.names.title", site=self.called(name))):
                    leave()
            elif not self.asked(name, question, gone):
                got = "left"
                break
            box["seen"] = question.id
            if box["over"] is None:
                watch()
        if got == "left" or box["got"] is None:
            box["left"] = True
            self._leaving.add(name)
            close()
            app.say(text.t("sftp.given_up", site=self.called(name)))
            return "left", None
        return box["got"]

    # ---- the questions of ssh --------------------------------------------------------
    def asked(self, name, question, gone, give=None, title=None):
        """Show a question of ssh (a ``remote.Question``) and give the user's
        answer to the engine. False: he gave the connect up. ``gone()``: the
        connect has ended, and the dialog closes. No key counts that was
        typed before the question was on the screen. ``give(id, answer,
        save)``: hands an answer on, by default to the session ``name``.
        ``title``: what asks, by default that session."""
        give = give or (lambda *said: self.remote.answer(name, *said))
        app = self.app
        title = title or self._title(name)
        said = [line for line in question.text.splitlines() if line.strip()]
        one = self.entry(name) or {}
        ftp = one.get("kind") == "ftp"
        if question.kind == _ftp.CERTIFICATE:
            if not ftp or not self.known.take(one, question, title, gone):
                return gone()                   # No gives the connect up
            self._answer(give, question, "yes")
            return True
        if question.kind == "unlock":
            # the secret store has what ssh asks for: with it open the engine
            # looks again, and without it the user is asked for the password
            self._answer(give, question, "" if self.master(gone) else None)
            return True
        if question.kind in ("yesno", "confirm"):
            # The words of ssh, all of them (the engine hands on 4096
            # characters at the most, and nothing is cut here); No is the
            # default and what Escape means, and there is no yes before every
            # row was on the screen.
            got = app.unasked(ask_rows, app, title, text.t("sftp.ask.said"),
                              [("", line) for line in said],
                              [text.t("sftp.ask.yes"), text.t("sftp.ask.no")], whole=True,
                              until=gone)
            no = "no" if question.kind == "yesno" else None
            self._answer(give, question, "yes" if got == 0 else no)
            return True
        store = self.store() if question.save else None
        while True:
            fields = [{"kind": "label",
                       "label": text.t("ftp.ask.said" if ftp else "sftp.ask.said")}]
            for line in said:
                fields += [{"kind": "label", "label": part_}
                           for part_ in wrapped(text.shown(line), WIDE)]
            fields.append({"id": "answer", "kind": "password",
                           "label": text.t("sftp.ask." + question.kind)})
            if store is not None:
                fields.append({"id": "save", "kind": "check", "label": text.t("sftp.ask.save"),
                               "value": False})
            got = app.unasked(form_dialog, app, title, fields, until=gone)
            if got is None:
                return gone()                   # Cancel gives the connect up
            save = bool(got.get("save")) and self.master(gone)
            if got.get("save") and not save:
                app.say(text.t("secrets.not_saved"), "warning", 6)
            if self._answer(give, question, got["answer"], save):
                return True

    def _answer(self, give, question, answer, save=False):
        """Give an answer to the engine. False: it is none this question
        takes, which is said; the question waits on."""
        try:
            give(question.id, answer, save)
        except self.app.core.EngineError as e:
            self.app.say(text.shown(getattr(e, "detail", None) or text.error(e.code)), "danger", 6)
            return False
        return True

    def _password(self, name, e):
        """The server did not take the password (``e``, the error of the
        connect, says which). Say so and ask for it: ``(password, save)``, or
        None when the user gives up."""
        app = self.app
        saved = getattr(e, "reason", None) == "saved"
        store = self.store()
        fields = [{"kind": "label", "label": line} for line in
                  wrapped(text.t("sftp.wrong.saved" if saved else "sftp.wrong.typed"), WIDE)]
        fields.append({"id": "answer", "kind": "password", "label": text.t("sftp.ask.password")})
        if store is not None:
            # a saved one that is wrong is in the way of every connect
            fields.append({"id": "save", "kind": "check", "label": text.t("sftp.ask.save"),
                           "value": saved})
        got = app.unasked(form_dialog, app, self._title(name), fields,
                          validate=lambda got: None if got["answer"] else text.t("sftp.ask.empty"))
        if got is None:
            return None
        save = bool(got.get("save")) and self.master()
        if got.get("save") and not save:
            app.say(text.t("secrets.not_saved"), "warning", 6)
        return got["answer"], save

    # ---- the secret store ------------------------------------------------------------
    def store(self):
        """The secret store of this ConNAV, None when its file can have no
        place (the state folder cannot be used). From the first call on the
        engine knows where the saved passwords are."""
        if self._store is None:
            try:
                self._store = secret_store.SecretStore(self.app.engine)
            except (state.StateError, self.app.core.EngineError):
                return None
        return self._store

    def item_of(self, one):
        """The name the secret store has for the password of an entry, None
        when it has none: no user, or a field that may not be what it is."""
        try:
            return self.remote.items(entry_of(one))[0]
        except (self.app.core.EngineError, TypeError, ValueError, OverflowError, UnicodeError):
            return None

    def has(self, item):
        """Is a password saved under ``item``?"""
        store = self.store()
        try:
            return item is not None and store is not None and store.has(item)
        except self.app.core.EngineError:
            return False

    def shared(self, item, others):
        """Has one of the entries ``others`` the account of ``item`` too?"""
        return item is not None and any(self.item_of(one) == item for one in others)

    def drop(self, item):
        """Take a saved password out of the store."""
        if self.has(item):
            try:
                self.store().drop(item)
            except self.app.core.EngineError as e:
                self.app.say(text.t("secrets.failed", why=text.error(e.code)), "danger", 8)

    def toil(self, call, title=None, line=None):
        """Run ``call()``, which takes a moment (a call of the secret store, by
        the texts it has without ``title`` and ``line``), on a worker thread,
        with a box on the screen: None, or the error. No key ends it."""
        app = self.app
        box = {}
        app.work(call, done=lambda _result: box.setdefault("got", None),
                 failed=lambda e: box.setdefault("got", e))
        app.modal(lambda ev: app._CONTINUE,
                  self._box(title or text.t("secrets.title"),
                            [line or text.t("secrets.working")]),
                  finished=lambda: "got" in box)
        app.drop_typed()
        return box.get("got")

    def master(self, gone=None):
        """Make sure that the secret store is open, with the master password
        of the user: one that is not there yet is made, with a master
        password typed twice. True when it is open. ``gone()``: what it was
        asked for is no more, and the dialog closes."""
        app = self.app
        store = self.store()
        while store is not None and not (gone is not None and gone()):
            try:
                found = store.state()
            except app.core.EngineError as e:
                app.say(text.error(e.code), "danger", 6)
                return False
            if found == "open":
                return True
            new = found == "none"
            fields = [{"kind": "label", "label": line} for line in
                      wrapped(text.t("secrets.set" if new else "secrets.unlock"), WIDE)]
            fields.append({"id": "master", "kind": "password", "label": text.t("secrets.master")})
            if new:
                fields.append({"id": "again", "kind": "password",
                               "label": text.t("secrets.again")})

            def refuses(got, new=new):
                if not got["master"]:
                    return text.t("secrets.empty")
                if new and got["master"] != got["again"]:
                    return text.t("secrets.differ")
                return None

            got = app.unasked(form_dialog, app, text.t("secrets.title"), fields, validate=refuses,
                              until=gone)
            if got is None:
                return False
            e = self.toil(lambda: (store.create if new else store.unlock)(got["master"]))
            code = getattr(e, "code", None)
            if e is None or code in ("exists", secret_store.LOCKED):
                continue                        # open; or another ConNAV was there: look again
            if code == secret_store.WRONG:
                app.say(text.t("secrets.wrong"), "danger", 6)
                continue
            app.say(text.t("secrets.failed", why=text.error(code) if code else str(e)),
                    "danger", 8)
            return False
        return False

    def store_state(self):
        """"none", "locked", "open", or None: the store cannot be used."""
        store = self.store()
        try:
            return None if store is None else store.state()
        except self.app.core.EngineError:
            return None

    def change_master(self):
        """Another master password, or the first one."""
        app = self.app
        while self.store_state() in ("locked", "open"):
            fields = [{"kind": "label", "label": line}
                      for line in wrapped(text.t("secrets.change"), WIDE)]
            fields += [{"id": key, "kind": "password", "label": text.t(label)} for key, label in (
                ("old", "secrets.old"), ("master", "secrets.new"), ("again", "secrets.again"))]

            def refuses(got):
                if not got["old"] or not got["master"]:
                    return text.t("secrets.empty")
                return text.t("secrets.differ") if got["master"] != got["again"] else None

            got = form_dialog(app, text.t("secrets.title"), fields, validate=refuses)
            if got is None:
                return
            e = self.toil(lambda: self.store().change(got["old"], got["master"]))
            code = getattr(e, "code", None)
            if code == secret_store.WRONG:
                app.say(text.t("secrets.wrong"), "danger", 6)
                continue
            if e is None:
                app.say(text.t("secrets.changed"))
            else:
                app.say(text.t("secrets.failed", why=text.error(code) if code else str(e)),
                        "danger", 8)
            return
        self.master()

    def lock(self):
        """Lock the store: the master password is asked for again."""
        store = self.store()
        if store is not None:
            store.lock()
            self.app.say(text.t("secrets.locked"))

    def reset(self):
        """Delete every saved password, after a question. The sessions stay."""
        app = self.app
        if buttons_box(app, text.t("secrets.title"), wrapped(text.t("secrets.reset"), WIDE),
                       [text.t("secrets.reset.yes"), text.t("dest.cancel")], default=1, escape=1,
                       icon="!", role="warning") != 0:
            return
        e = self.toil(self.store().reset)
        if e is None:
            app.say(text.t("secrets.gone"))
        else:
            code = getattr(e, "code", None)
            app.say(text.t("secrets.failed", why=text.error(code) if code else str(e)), "danger", 8)

    def _failed(self, name, e):
        """No session: the sentence of the code, and what ssh said."""
        app = self.app
        rows = ()
        if isinstance(e, programs.NoProgram):
            said = text.t("sftp.no_ssh")
        elif isinstance(e, app.core.EngineError):
            one = self.entry(name) or {}
            keys = [kind + ".failed." + e.code for kind in (one.get("kind"), KINDS[0])
                    if isinstance(kind, str)]
            said = next((text.t(key) for key in keys if text.has(key)), text.error(e.code))
            rows = words(getattr(e, "detail", None))
            if e.code == remote.WRONG_CERTIFICATE:
                rows = self.known.refused(one, e.detail or "")
            if not rows:                        # the engine had no words: those ssh left
                rows = words(getattr(self.state_of(name), "messages", None))
            # this ssh could ask nothing: a password or a new host key ends so
            why, version = self.remote.mute.get(name) or (None, None)
            if why is not None and e.code in ("not-connected", "timed-out"):
                rows = list(rows) + [("", text.t(
                    "sftp.mute." + why, version=text.shown(version or "?"),
                    script=_engine_script()))]
        else:
            said = text.t("app.failed", what="%s: %s" % (type(e).__name__, e))
        app.unasked(ask_rows, app, self._title(name), said, rows,
                    [text.t("dest.ok")], whole=True)

    # ---- disconnecting ---------------------------------------------------------------
    def disconnect(self, name):
        """End the session of the site ``name``, and the programs that run
        there in a terminal, after a question. False: the user wants them to
        go on. The panels that show the site say that they are not connected;
        a job that works there fails at its next step."""
        app = self.app
        if not app.remote_shells.may_end(name):
            return False
        app.remote_shells.end_all(name)

        def closed(_was):
            self._told.pop(name, None)
            self._opened.pop(name, None)
            self._fresh()
            app.say(text.t("sftp.disconnected", site=self.called(name)))
            self._reread(name)

        app.work(self.remote.close, name, done=closed)
        return True

    def ask_disconnect(self, app, _pane):
        """The command "Disconnect": the one site that is connected, or the
        one picked of several."""
        names = self.sessions()
        if not names:
            app.say(text.t("sftp.none_open"))
            return
        at = 0
        if len(names) > 1:
            got = pick(app, text.t("sftp.disconnect.title"), names, 0, (),
                       text.t("sftp.disconnect.hint"))
            if got is None or got[1] is None:
                return
            at = got[1]
        self.disconnect(names[at])

    def close(self, _app=None):
        """The end of ConNAV: every session ends, and its ssh with it. Waits a
        moment for each. The key of the secret store is wiped."""
        try:
            for name in self.remote.sites():
                self.remote.close(name)
        except self.app.core.EngineError:
            pass
        if self._store is not None:
            self._store.lock()

    # ---- the location menu and the command line ----------------------------------------
    def places(self, _app):
        """The sessions, "Disconnect" for each that is connected, and the list
        itself, for the location menu. Picking a session connects it."""
        known, live = self.now()["sessions"], self.sessions()
        out = []
        if len(known) > MENU_ENTRIES:
            out.append((text.t("sftp.place.first", shown=MENU_ENTRIES, count=len(known)), None))
        for one in known[:MENU_ENTRIES]:
            kind = text.shown(one["kind"].upper())
            out.append((text.t("sftp.place.open" if one["site"] in live else "sftp.place",
                               kind=kind, site=_short(one["name"])),
                        lambda app, pane, name=one["site"]: self.connect(pane, name)))
        out += [(text.t("sftp.place.disconnect", site=self.called(name)),
                 lambda app, pane, name=name: self.disconnect(name)) for name in live]
        out.append((text.t("sftp.place.sites"), self.show))
        return out

    def _meant(self, rest):
        """``(site, path or None)`` of what stands behind the prefix, or None
        when it names no session. The name of a session comes first, the longest
        that fits, with its folders and blanks: it is what the user sees. Then a
        site, as a location has it. When the text is the site of another session,
        a message says which one was taken."""
        site, slash, path = rest.partition("/")
        # (a site that left the list while it is connected: ``connect`` asks)
        if self.entry(site) is None and site not in self.sessions():
            site = None
        found = max((one for one in self.now()["sessions"]
                     if (rest + "/").startswith(one["name"] + "/")),
                    key=lambda one: len(one["name"]), default=None)
        if found is None:
            return None if site is None else (site, path if slash else None)
        if site is not None and site != found["site"]:
            self.app.say(text.t("sftp.meant", site=_short(found["name"]), other=self.called(site)),
                         "warning", 8)
        path = rest[len(found["name"]):]
        return found["site"], path[1:] if path else None

    def prefix(self, app, pane, rest):
        """``sftp:`` opens the list, ``sftp:<session>`` goes to a session of
        the list and ``sftp:<session>/<path>`` to a folder there. ``scp:`` and
        ``ftp:`` do the same: of which kind a session is, its entry says. A name
        that is not in the list is a message: nothing is looked up for it."""
        if not rest:
            self.show(app, pane)
            return
        found = self._meant(rest)
        if found is None:
            app.say(text.t("sftp.unknown", site=_short(rest.partition("/")[0])), "warning", 8)
            return
        name, path = found
        at = None
        if path is not None:
            try:
                at = app.core.loc_parse("sftp:%s/%s" % (name, path))
            except (app.core.EngineError, UnicodeError, ValueError):
                app.say_error("invalid-name", rest)
                return
        self.connect(pane, name, at)

    # ---- the list ------------------------------------------------------------------------
    @staticmethod
    def _inside(known, folder):
        """What the list shows in ``folder`` ("" or "work/"): the names of the
        folders there, and the entries."""
        folders, here = set(), []
        for one in known:
            if one["name"].startswith(folder):
                head, slash, _rest = one["name"][len(folder):].partition("/")
                if slash:
                    folders.add(head)
                else:
                    here.append(one)
        return (sorted(folders, key=lambda name: (name.casefold(), name)),
                sorted(here, key=lambda one: (one["name"].casefold(), one["name"])))

    def show(self, app, pane):
        """The list of the sessions, until one is connected or Escape."""
        folder, on = "", None               # on: the id of the entry, or the name of the folder
        while True:
            known, live = self.now()["sessions"], self.sessions()
            folders, here = self._inside(known, folder)
            if folder and not folders and not here:
                folder = folder[:-1].rpartition("/")[0]     # its last entry is gone
                folder += "/" * bool(folder)
                continue
            lines = [".."] * bool(folder) + folders + here
            names = [line + "/" * (line != "..") if isinstance(line, str)
                     else line["name"][len(folder):] for line in lines]
            names = [cut_middle(text.shown(name), 32) for name in names]
            wide = max([display_width(n) for n in names] or [0])
            rows = [("%s %s%s  " % ("*" if not isinstance(line, str) and line["site"] in live
                                    else " ", n, " " * (wide - display_width(n))),
                     "" if isinstance(line, str) else bounded(_about(line), LONG))
                    for n, line in zip(names, lines)]
            at = next((i for i, line in enumerate(lines)
                       if on is not None and on == (line if isinstance(line, str) else line["id"])),
                      0)
            title = text.t("sftp.sites.title") + (": " + folder[:-1] if folder else "")
            got = pick(app, cut_middle(title, 60), rows, at, KEYS, text.t("sftp.sites.hint"),
                       search=True)
            if got is None:
                return
            key, index = got
            line = None if index is None else lines[index]
            one = None if isinstance(line, str) else line
            on = line if isinstance(line, str) else None if one is None else one["id"]
            if key == "INSERT":
                new = new_entry(name=folder, port=22)
                if self._full(known):
                    continue
                form = self._form(text.t("sftp.add"), new, None, known, live)
            elif key == "F2":
                if self._menu(pane, one if one is not None and one["site"] in live else None):
                    return
                continue
            elif key == "ENTER" and isinstance(line, str):
                if line == "..":
                    on = folder[:-1].rpartition("/")[2]
                    folder = folder[:len(folder) - len(on) - 1]
                else:
                    folder, on = folder + line + "/", None
                continue
            elif one is None:
                continue
            elif key == "ENTER":
                self.connect(pane, one["site"])
                return
            elif key == "F4":
                form = self._form(text.t("sftp.edit"), one, one, known, live)
            elif key == "F5":
                if self._full(known):
                    continue
                new = new_entry(**{key: value for key, value in one.items() if key != "id"})
                new["name"] = self.another(one["name"], known)
                form = self._form(text.t("session.copy"), new, None, known, live)
            else:
                self._remove(one, known, live)
                continue
            if form is None:
                continue
            new, password = form
            on, folder = new["id"], new["name"][:new["name"].rfind("/") + 1]
            if password is not False:
                self.connect(pane, self._site_of(new), password=password)
                return

    def _full(self, known):
        """Is the list full? Said, then."""
        if len(known) < MAX_SESSIONS:
            return False
        self.app.say(text.t("sftp.full", count=MAX_SESSIONS), "warning")
        return True

    @staticmethod
    def another(name, known):
        """A name for a copy of the session ``name``: a number behind it."""
        taken, base, n = {one["name"] for one in known}, re.sub(r" \d+\Z", "", name)[:190], 2
        while "%s %d" % (base, n) in taken:
            n += 1
        return "%s %d" % (base, n)

    def _site_of(self, new):
        return next(one["site"] for one in self.now()["sessions"] if one["id"] == new["id"])

    def _form(self, title, one, old, known, live):
        """The form with the values of ``one``. ``old``: the entry that is
        changed, None for a new one. None: Cancel. Else ``(entry, password)``,
        and it is in the list: ``password`` is False when only OK was pressed,
        else what the session is to be connected with now: the password typed
        for this once, or None."""
        others = [other for other in known if old is None or other["id"] != old["id"]]
        form = _session_form.Form(self, title, one, old, others,
                                  old is not None and old["site"] in live)
        new = form.ask()
        if new is None:
            return None
        if old is None:
            self.add(new)
        else:
            self.replace(old, new)
        self._keep(form, others)
        typed, form.typed = form.typed, None
        return new, typed if form.connect else False

    def _keep(self, form, others):
        """Do what the form says about the saved passwords."""
        app = self.app
        if form.keep and form.typed is not None:
            kept = False
            if self.master():
                try:
                    self.store().put(form.item, form.typed)
                    kept, form.typed = True, None       # a connect takes the saved one
                except app.core.EngineError as e:
                    app.say(text.t("secrets.failed", why=text.error(e.code)), "danger", 8)
            if not kept:
                app.say(text.t("secrets.not_saved"), "warning", 6)
        elif not form.keep:
            self.drop(form.item)
        if form.old is not None and form.first != form.item and not self.shared(form.first, others):
            self.drop(form.first)

    def _remove(self, one, known, live):
        """Take an entry out of the list after a question, with its saved
        password when no other one has the account."""
        app = self.app
        others = [other for other in known if other["id"] != one["id"]]
        item = self.item_of(one)
        goes = self.has(item) and not self.shared(item, others)
        lines = wrapped(text.t("sftp.delete", site=_short(one["name"])), WIDE)
        if one["site"] in live:
            lines.append(text.t("sftp.delete.open"))
        if goes:
            lines.append(text.t("session.delete.password"))
        if buttons_box(app, text.t("sftp.delete.title"), lines,
                       [text.t("sftp.delete.yes"), text.t("dest.cancel")], default=1, escape=1,
                       icon="!") != 0:
            return
        if one["site"] in live and not self.disconnect(one["site"]):
            return
        self.replace(one, None)
        self.known.forget(one, others)
        if goes:
            self.drop(item)

    def _menu(self, pane, one):
        """The menu of the list. ``one``: the entry under the cursor when it
        is connected. True when the list closes."""
        app, found = self.app, self.store_state()
        items = [{"label": text.t("session.menu.disconnect"), "disabled": one is None,
                  "run": "off"},
                 {"label": text.t("session.menu.import"), "run": "import"},
                 {"sep": True},
                 {"label": text.t("session.menu.set" if found == "none" else "session.menu.change"),
                  "disabled": found is None, "run": "master"},
                 {"label": text.t("session.menu.lock"), "disabled": found != "open", "run": "lock"},
                 {"label": text.t("session.menu.reset"), "disabled": found in (None, "none"),
                  "run": "reset"}]
        got = popup_menu(app, max(0, app.screen.cols // 2 - 16), 4, items)
        run = None if got is None else got["run"]
        if run == "off":
            self.disconnect(one["site"])        # the list closes: the end takes a moment
            return True
        if run == "import":
            _import.run(self, pane)
        elif run is not None:
            {"master": self.change_master, "lock": self.lock, "reset": self.reset}[run]()
        return False

    def full(self, home, said):
        """The full path a text in the field of the key file means: what is no
        full path counts from the home folder of the user, with or without
        ``~`` before it. None when it is no path of this machine."""
        core = self.app.core
        if said[:2] in ("~/", "~\\"):
            said = said[2:]
        try:
            at = core.loc_resolve(home, said)
            return core.loc_path(at) if core.loc_scheme(at) == "file" else None
        except (core.EngineError, UnicodeError, ValueError):
            return None


def register(app):
    app.sites = sites = Sessions(app)
    app.location_providers.append(sites.places)
    app.save_hooks.append(sites.finish)
    app.close_hooks.append(sites.close)
    app.status_sources.append(sites.status)

    def prefix(app, pane, rest):
        sites.prefix(app, pane, rest)

    # a site is no folder of the disk: the line needs no shell for it, so it
    # works from a panel in which no command can be given
    prefix.anywhere = True
    for kind in KINDS:
        app.prefixes[kind] = prefix
    add = app.add_command
    add("sftp.sites", sites.show, menu="commands/44")
    add("sftp.connect", sites.again, menu="commands/45",
        when=lambda app, pane: pane.held and pane.source.site is not None and pane.move is None)
    add("sftp.disconnect", sites.ask_disconnect, menu="commands/46",
        when=lambda app, pane: bool(sites.sessions()))
