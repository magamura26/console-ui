"""What the tests of the screen share. Not a test module.

``Screen`` drives a real ``ConnavApp`` through its own loop without a
terminal (``console_ui.testing.Harness``). The engine works on threads of its
own, so the next key is given only when the app is quiet: no folder on its
way, no call on a worker, no document that is made ready or saved, no job that
works (one that is paused, or waits for an answer, does not).
"""
import os
import pathlib
import select
import threading
import time
import unittest
from unittest import mock

import connav_support as support
from connav_support import core, engine
from console_ui.testing import Frame, Harness

from apps.connav.app import ConnavApp
from apps.connav.core import places

_sleep = time.sleep                     # the harness makes time.sleep do nothing


class _Listing:
    """An engine listing that notes in ``eng`` when it is polled, read again
    and closed."""

    def __init__(self, eng, listing, error=None):
        self._eng, self._it, self._refused = eng, listing, error

    def __getattr__(self, name):
        return getattr(self._it, name)

    @property
    def error(self):
        return self._refused or self._it.error

    def count(self):
        return 0 if self._refused else self._it.count()

    def poll(self):
        self._eng.polled.append(self._it.location)
        return self._it.poll()

    def refresh(self):
        self._eng.listed.append(self._it.location)
        return self._it.refresh()

    def close(self):
        self._eng.closed.append(self._it.location)
        return self._it.close()


class Machine:
    """The engine, without what belongs to the machine the tests run on.

    ``drives``   what ``roots`` answers: the one drive the test is on. The
                 real ones are not asked for: a drive somebody has mapped
                 would change the menus and the questions of a test.
    ``trashed``  what a test tried to put in the trash. That is the user's,
                 so the job is refused, and the test fails (``ScreenCase``).
                 An archive has no trash; the engine asks there."""

    def __init__(self, real, at):
        self._engine = real
        self.drives = [(core.loc_root(at), "", "fixed", "", 10 ** 12, 10 ** 11)]
        self.trashed = []

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def roots(self, refresh=True, *, also=None):
        return list(self.drives)

    def submit(self, kind, sources, destination=None, options=None):
        options = {} if options is None else options
        if kind == "delete" and options.get("trash", True):
            real = [at for at in sources if core.loc_archive_parts(at) is None]
            if real:
                self.trashed += real
                raise AssertionError("a test puts nothing in the trash of the user: %s" % real)
        return self._engine.submit(kind, sources, destination, options)


def _own(fn):
    """A function of the extension that takes the engine itself and no
    stand-in for it."""
    def call(eng, *args, **kw):
        while isinstance(eng, (Machine, Counting)):
            eng = eng._engine
        return fn(eng, *args, **kw)
    return call


class Counting:
    """The engine with some answers of its own. It notes which locations
    were listed (or read again) and looked at.

    ``network``  folders that count as the root of a network drive
    ``away``     locations that are links which lead to a server
    ``texts``    what such a link holds, ``HELD`` when it is not in there,
                 None for one that cannot be read
    ``reasons``  why it leads away, "server" when it is not in there
    ``denied``   locations that cannot be looked at
    ``gate``     while it is cleared, a look waits
    ``before``   ``fn(location)``, called when a folder is about to be listed;
                 what it returns is listed in its place

    All of them are folders of the test: no server is named or asked."""

    #: A device that is not there.
    HELD = "\\\\.\\connav-none\\x"

    def __init__(self, network=()):
        self._engine = engine.get()
        self.network = list(network)
        self.away, self.denied, self.texts, self.reasons = set(), set(), {}, {}
        self.listed, self.looked, self.polled, self.closed = [], [], [], []
        self.reached = []                       # what a look got to, no link that leads away before it
        self.also = []                          # the drives that were asked for by name
        self.asked = 0                          # how often the drives were asked for their sizes
        self.tables = 0                         # how often the table of the drives was read
        self.walks = []                         # the threads that asked for the links on a way
        self.before = None
        self.gate = threading.Event()
        self.gate.set()

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def roots(self, refresh=True, *, also=None):
        self.asked += bool(refresh)
        self.also += also or []
        self.tables += 1
        return self._engine.roots(False) + [
            (at, "", "network", "", None, None) for at in self.network]

    def away_reason(self, location, links=False):
        if links:
            self.walks.append(threading.current_thread())
        for at in places.chain(core, places.outside(core, location)):
            if places.folded(at) in [places.folded(root) for root in self.network]:
                return "server"
            if links and at in self.away:
                return self.reasons.get(at, "server")
        return self._engine.away_reason(location, links=links)

    def _go(self, location, follow, away, denied=True):
        """The way of the engine to ``location``: the error at a link that
        leads away, unless its pair is in ``away`` or it is the end and not
        followed. ``denied``: False for a listing, which may pass through a
        folder that cannot be looked at."""
        for at, end in self._met(places.outside(core, location)):
            if at in self.denied and denied:
                raise core.EngineError("permission", 13, at, "", "permission")
            if at in self.away and (follow or not end):
                held = self.texts.get(at, self.HELD)
                if held is None or (at, held) not in (away or ()):
                    raise core.EngineError("network-link", 0, at, "", "network-link", held,
                                           "unreadable" if held is None else self.reasons.get(at, "server"))

    def _met(self, location):
        """``(location, is it the end)`` of every entry the engine meets on
        its way: a link that stays on this machine is gone along, so what is
        behind it is met at another place than the text says."""
        path = core.loc_path(location)
        if path is None or path.startswith("\\\\"):
            whole = places.chain(core, location)
            for at in whole:
                yield at, at == whole[-1]
            return

        def split(said):
            root, rest = os.path.splitdrive(said)
            return root + os.sep, [name for name in rest.split(os.sep) if name]

        at, names = split(path)
        yield core.loc_local(at), not names
        links = 0
        while names:
            name = names.pop(0)
            if name == "..":
                at = os.path.dirname(at)
                continue
            full = os.path.join(at, name)
            yield core.loc_local(full), not names and not links
            if core.loc_local(full) in self.away or not os.path.islink(full):
                at = full
                continue
            links += 1
            leads = os.readlink(full)
            if leads.startswith("\\\\?\\"):
                leads = leads[4:]
            if leads.startswith("\\\\") or links > 40:
                return                          # the engine itself says what that is
            if os.path.isabs(leads):
                at, first = split(leads)
            else:
                first = [name for name in leads.split(os.sep) if name != "."]
            names = first + names

    def listing(self, location, away=(), **kw):
        error = None
        try:
            self._go(location, True, away, False)
        except core.EngineError as e:
            error = e.code, 0, e.path, None, None, e.link, e.reason
        if error is None:
            self.listed.append(location)
            if self.before is not None:
                location = self.before(location) or location
        return _Listing(self, self._engine.listing(location, away=away, **kw), error)

    def stat(self, location, follow=False, *, away=()):
        self.looked.append((location, follow))
        if not self.gate.wait(support.LIMIT):
            raise AssertionError("the gate stayed closed")
        self._go(location, follow, away)
        row = self._engine.stat(location, follow=follow, away=away)
        self.reached.append(location)
        if follow or location not in self.away:
            return row
        return tuple(row[:4]) + ((row[4] or 0) | places.LINK,) + tuple(row[5:])

    def reader(self, location, *, away=()):
        self._go(location, True, away)
        return self._engine.reader(location, away=away)

    def link_text(self, location, *, away=()):
        self._go(location, False, away)
        if location in self.away:
            return self.texts.get(location, self.HELD)
        return self._engine.link_text(location, away=away)


class Screen(Harness):
    """``ConnavApp`` at a size. ``play(*events)`` types, one event at a time;
    a callable among them is called at its turn (with this object), also
    while a dialog is open."""

    def __init__(self, size, *args, **kw):
        app = ConnavApp(*args, cols=size[0], rows=size[1], **kw)
        super().__init__(app, size)
        app.SETTLE = 0                          # the script types when the dialog is there
        self._due = 0.0
        self.shots = []
        #: False: the next event is given at once, whatever is under way.
        self.patient = True
        #: True: jobs that work are not waited for.
        self.busy = False
        #: Why what a test waits for cannot come any more; ends the wait.
        self.broken = None

    # ---- the script ----------------------------------------------------------------
    def quiet(self):
        app = self.app
        if app.console._line is not None and app.overlay is None:   # waits for the prompt of the shell
            return False
        # A job may have ended before the app has heard of it: then the panels
        # are not read again yet.
        if not self.busy and any(e.asks and app.board.front is e and app.overlay is None
                                 or e.job.state not in ("paused", "waiting")
                                 for e in app.board.running()):
            return False
        if not self.busy and app.board.quiet:
            return False
        if app.overlay is None and any(         # a question that waited for another dialog
                t.fn == app.when_free and not t.cancelled for _when, _n, t in app._timers):
            return False
        for win in app.documents.windows:
            pane = win.workspace.active_pane
            if pane is not None and (pane.steps or pane.session.saving) or \
                    win.copy is not None and win.copy.busy and app.overlay is None:
                return False
        return not (app.working or app._posted or any(
            pane.move is not None or pane.source.busy or pane.source.loading
            for pane in app.panes))

    def _read(self):
        """What the read of a real transport does for ``App.add_reader``:
        the terminal of a shell on POSIX is read by the loop."""
        for fd, (fn, args) in list((self.app._readers or {}).items()):
            # one that runs may close the next
            if fd in self.app._readers and select.select([fd], [], [], 0)[0]:
                fn(*args)

    def _pump(self, fd=None, first_timeout=None):
        if not support.WINDOWS:
            self._read()
        if self.patient and not self.quiet():
            if time.monotonic() > self._due:
                raise AssertionError("the screen does not come to rest")
            _sleep(0.001)
            return [("MODS", self.app.mods)]        # a pass that types nothing
        self._due = time.monotonic() + support.LIMIT
        if self._batches and self._batches[0] and callable(self._batches[0][0]):
            self._batches.pop(0)[0](self)
            return [("MODS", self.app.mods)]
        return super()._pump(fd, first_timeout)

    def play(self, *events):
        """Type ``events`` and wait until the app is quiet; the last frame."""
        self._due = time.monotonic() + support.LIMIT
        self.run([[e] for e in events], max_ticks=2)
        return self.frames[-1]

    def until(self, true):
        """Run the loop until ``true()``."""
        end = time.monotonic() + support.LIMIT
        while not true():
            if self.broken or time.monotonic() > end:
                raise AssertionError(self.broken or "it did not happen")
            _sleep(0.01)
            self.play()
        return self.frames[-1]

    def when(self, true):
        """A step of ``play``: the next event waits until ``true()``, also
        while a dialog is open."""
        end = []

        def step(_screen):
            end[:] = end or [time.monotonic() + support.LIMIT]
            if not true():
                if self.broken or time.monotonic() > end[0]:
                    raise AssertionError(self.broken or "it did not happen")
                _sleep(0.002)
                self._batches.insert(0, [step])
        return step

    def shot(self, _screen=None):
        """Keep the frame that is on the screen now (for ``play``)."""
        self.shots.append(Frame.from_screen(self.app.screen))

    def pages(self):
        """A step of ``play``: a ``shot`` of every page of the list in the dialog
        that is open. A question about long paths takes a Yes only after that."""
        seen = []

        def step(_screen):
            self.shot()
            page = inside(self.shots[-1])
            if page in seen:
                del self.shots[-1]
            else:
                seen.append(page)
                self._batches[:0] = [["PGDN"], [step]]
        return step

    # ---- what is there ------------------------------------------------------------------
    @property
    def left(self):
        return self.app.panels.pane_at(0)

    @property
    def right(self):
        return self.app.panels.pane_at(1)

    @property
    def pane(self):
        return self.app.pane

    def names(self, pane=None):
        return support.names((pane or self.pane).source)

    def cursor(self, pane=None):
        return (pane or self.pane).list.current_name()

    def marked(self, pane=None):
        return sorted((pane or self.pane).list.selected_names())

    def to(self, name):
        """A step of ``play``: the cursor on ``name``."""
        def move(_screen):
            self.pane.list.set_cursor_name(name)
            self.app.invalidate()
        return move


class ScreenCase(support.Tree):
    """A test with a folder tree, state files of its own, and a screen."""

    SIZE = (80, 24)

    def setUp(self):
        super().setUp()
        machine = self.engine = Machine(self.engine, self.loc())
        for patch in [mock.patch.object(engine, "get", lambda: machine)] + [
                mock.patch.object(core, name, _own(getattr(core, name)))
                for name in ("job_results", "job_log", "job_forget", "job_limit",
                             "archive_probe", "archive_info", "rename_place",
                             "temp_add", "temp_remove", "temp_rows", "temp_set", "temp_real",
                             "temp_confirm", "temp_refresh",
                             "inode_flags", "owner", "file_info",
                             "compare_start", "compare_info", "compare_view", "compare_poll",
                             "compare_rows", "compare_index", "compare_fold",
                             "compare_exclude", "compare_pairs", "compare_places",
                             "compare_marks", "compare_forget", "sync_plan", "sync_info",
                             "sync_rows", "sync_run", "sync_forget", "duplicates_start",
                             "duplicates_info", "duplicates_rows",
                             "ftp_open", "sftp_open", "sftp_close", "sftp_state", "sftp_sites",
                             "sftp_question", "sftp_answer",
                             "sftp_leave_names", "ssh_version",
                             "ssh_build", "ssh_ask_password",
                             "ssh_ask_begin", "ssh_ask_question", "ssh_ask_answer",
                             "ssh_ask_hang_up", "ssh_ask_end",
                             "secrets_file", "secrets_state", "secrets_create", "secrets_unlock",
                             "secrets_lock", "secrets_change", "secrets_put", "secrets_has",
                             "secrets_drop", "secrets_reset",
                             "secrets_import_netbox")]:
            patch.start()
            self.addCleanup(patch.stop)
        # where the app has caught the error of the refused job
        self.addCleanup(lambda: self.assertEqual(machine.trashed, []))
        old = os.environ.get("CONUI_CONFIG")
        os.environ["CONUI_CONFIG"] = self.path("conui", "config.json")
        self.folder("conui")

        def back():
            if old is None:
                os.environ.pop("CONUI_CONFIG", None)
            else:
                os.environ["CONUI_CONFIG"] = old
        self.addCleanup(back)
        self.folder("a")
        self.folder(os.path.join("a", "sub"))
        self.folder(os.path.join("a", "sub", "deep"))
        self.folder("b")
        day = 86400 * 10 ** 9
        for name, size, when in (("one.txt", 30, 3), ("two.txt", 10, 1), ("three.py", 20, 2)):
            self.file(os.path.join("a", name), size, when * 365 * day)
        self.file(os.path.join("b", "other.txt"), 5)

    def counting(self, *network):
        """The engine of every screen made from now on is this ``Counting``."""
        eng = Counting(network)
        patch = mock.patch.object(engine, "get", lambda: eng)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(eng.gate.set)
        return eng

    def again(self, *args, **kw):
        """A screen that starts with the state files as they are."""
        s = Screen(self.SIZE, *args, **kw)
        self.addCleanup(s.app.close)
        s.play()
        return s

    def no_help_pages(self):
        """From now on ConNAV finds no help pages, whatever its package has:
        F1 shows the help that is built from the registry."""
        was = ConnavApp.HELP_SOURCE
        self.addCleanup(setattr, ConnavApp, "HELP_SOURCE", was)
        ConnavApp.HELP_SOURCE = pathlib.Path(self.path("no-help"))

    def screen(self, *args, size=None, **kw):
        """A screen on the folders ``a`` and ``b``, after its first frame."""
        if not args:
            args = (self.loc("a"), self.loc("b"))
        s = Screen(size or self.SIZE, *args, **kw)
        self.addCleanup(s.app.close)
        s.play()
        return s


def inside(shot):
    """The rows of the dialog on a frame, without its border and what is beside it."""
    rows = shot.text().split("\n")
    top = next(y for y, row in enumerate(rows) if "\u250c" in row)
    left, right = rows[top].index("\u250c"), rows[top].rindex("\u2510")
    low = next(y for y in range(top, len(rows)) if rows[y][left] == "\u2514")
    return [row[left + 1:right] for row in rows[top + 1:low]]


__all__ = ["Counting", "Machine", "Screen", "ScreenCase", "core", "engine", "inside", "unittest"]
