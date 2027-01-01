"""Files in other programs, and the private copies: those a program gets of a
file that is not on the disk, and those the editor of ConNAV works in.

``Outside`` (``app.outside``) starts a program on a file (``run``) and sees to
what comes after it: a file that changed is read again by the panels and
offered to the viewers that show it (``changed_hooks``), and a private copy
that changed goes back into its archive after a question. The copy the editor
works in is sent back by ``features._save``.

A console program gets the terminal, and ConNAV waits for it. While it is looked
up, what is typed is kept (``hold``), so that no key meant for it acts on a row:
it is dropped when the program begins, and typed after all when it does not.
Escape gives the start up. The same goes for the time in which a file is taken
out of an archive, for such a program or for the viewer and the editor of ConNAV
(``holds``); a copy that the user sends to the background holds no key any more.
A program with a window of its own runs beside ConNAV: a timer asks whether it
has ended and what its file looks like (``BEAT``). Many of those hand the file
to a process that runs already and end at once; one that ended within ``HANDED``
seconds counts as such, and its private copy is watched until ConNAV ends.

A private copy. The folder for them is made when the first one is needed,
beside the state files, under a name nobody can guess (``state.claim``). The
file engine makes it and takes the rights of everybody else away before
anything is in it; on Windows it has the rights of the folder above, which is
in the profile of the user. Each copy has a folder of its own there and its own
name, and is made by a copy job, so it carries the mark that it came from the
internet when its archive has that. It is removed when the program has ended
and what was changed is back in the archive; all of them at the end of ConNAV.

A ConNAV that died leaves its copies. The size and time of each are written
down when it is made (``Claim.note``), and the next start removes those that
still have them. One that changed since then, or that nothing is known of, can
be work that is nowhere else: it stays where it is, a message names it, and
the list of left-over files has it (``kept``) until the user removes it there.
A link that stands where such a folder was is not from ConNAV: it is not
followed and not removed, and a message names it (``planted``). The same holds
while ConNAV runs: before and after each use of the folder it has to be the
one that was made (``_check``).

The profile of the user may be on a server; nobody is asked about that. When
a link on the way to it leads away the user is asked at the start (``begin``),
and without a yes there are no private copies. Everything here asks the
engine by a look at the way right before it (``places.mode``).

Sending back. Size and time tell cheaply that nothing was written. When they
differ the engine compares the checksums of the copy and of the file in the
archive, and only different bytes lead to a question. A copy that could not be
sent back stays until ConNAV ends, and the message names it. When a signal
ends ConNAV nobody is asked: then such a copy stays for the next start.
"""
import contextlib
import os
import signal
import threading
import time

from console_ui.dialogs import buttons_box
from console_ui.widgets_files import DIR, LINK, SPECIAL

from .. import text
from ..core import engine as _engine
from ..core import places, programs, state
from ..ui import sizes
from ..ui.fit import cut_left, wrapped
from .fileops import fixed

__all__ = ["Copy", "NoRoom", "Outside", "facts_of"]

_POSIX = os.name != "nt"
#: The ends of names that a job gives to files it has not finished.
LEFTOVERS = (".connav-part", ".connav-new", ".connav-old")
#: Seconds a quiet job of the engine may take: making and removing folders,
#: and comparing two files.
SHORT, LONG = 10.0, 600.0
#: Seconds the end of ConNAV waits for the private folder to go.
LAST = 3.0


class NoRoom(Exception):
    """No private folder can be made; the text says why."""


def facts_of(engine, core, at, away=()):
    """``(size, time)`` of a file, None when it is not there. ``away``: that
    of the ``places.Way`` to it. Waits."""
    try:
        row = engine.stat(at, follow=True, away=away)
    except core.EngineError as e:
        if e.code in places.GONE:
            return None
        raise
    return row[1], row[5]


class Copy:
    """A private copy: ``at`` is where it is, ``location`` what it is a copy
    of. ``back``: changes go back there. For the editor of ConNAV
    (``features._save``): ``seen`` is what was at ``location`` when the copy
    was made or last sent, ``waiting`` who is told when a save has ended,
    ``new_rights`` that the user took the rights of a new file for this one."""

    __slots__ = ("location", "at", "folder", "back", "member", "refused", "unsent", "busy",
                 "again", "closed", "seen", "waiting", "new_rights")

    def __init__(self, location, folder, back):
        self.location, self.folder, self.back = location, folder, back
        self.at = None
        self.member = None              # size and time of the file in the archive when it was copied
        self.refused = None             # the checksum the user did not want back
        self.unsent = False             # changes that could not be sent back
        self.busy = self.again = self.closed = self.new_rights = False
        self.seen, self.waiting = None, []


class _Run:
    """A program that works on a file beside ConNAV. ``proc`` is None for one
    the system started."""

    __slots__ = ("proc", "location", "at", "copy", "facts", "last", "since", "handed", "busy")

    def __init__(self, proc, location, at, copy, facts):
        self.proc, self.location, self.at, self.copy = proc, location, at, copy
        self.facts = self.last = facts
        self.since = time.monotonic()
        self.handed = proc is None
        self.busy = False


class _Start:
    """A program that is to get the terminal, while it is looked up, or a file
    of an archive that is to be opened, while it is taken out. ``said``: the
    message when the user gives it up. ``entry``: the job that makes the copy."""

    __slots__ = ("said", "over", "entry")

    def __init__(self, said):
        self.said, self.over, self.entry = said, False, None

    def behind(self, board):
        """Did the user send the copy to the background?"""
        return self.entry is not None and not self.entry.over and board.front is not self.entry


class Outside:
    """See the module text. All methods belong to the loop thread, but those
    whose text says that they wait.

    ``release_hooks``   ``fn(location)``: another program gets this file, let
                        go of it
    ``changed_hooks``   ``fn(location, changed)``: a program that had the file
                        ended (``changed`` False), or wrote it (True)
    ``shown``           ``fn(location) -> bool``: does a viewer show it?"""

    BEAT = 1.0
    HANDED = 5.0

    def __init__(self, app):
        self.app = app
        self.release_hooks, self.changed_hooks = [], []
        self.shown = lambda location: False
        self.copies, self.runs = [], []
        self._starts, self._typed = [], []      # what is typed goes to no panel meanwhile
        #: Copies of ConNAVs that died, which were changed: ``[(location of
        #: the copy, size, time, what it is a copy of or None), ...]``
        self.kept = []
        #: Links that stand where a ConNAV that died had its private folder.
        self.planted = []
        self._notes = {}                # name of its folder -> [location, size, time]
        self._claim = self._root = None
        self._root_id = None            # volume and file id of the folder ``_root``
        self._count = 0
        self._lock = threading.Lock()
        self._timer = None
        self._closing = False

    def _facts(self, at, away):
        """``facts_of`` a file whose way was looked at right before this:
        that look gave ``away``. Waits."""
        return facts_of(self.app.engine, self.app.core, at, away)

    def _now(self, at, trust=None):
        """``facts_of`` a file the user opened some time ago. The way to it
        is looked at again: a link that has another text by now, or one the
        yes was not kept for, is the error "network-link". Waits."""
        return self._facts(at, self._mode(at, trust))

    def _mode(self, at, trust=places.PICKED):
        """The links the engine may pass to a place (``places.mode``), by
        default to one in ConNAV's own folder.
        That is where the profile of the user is, which may be on a server;
        a link on the way there that leads away was asked about at the
        start (``begin``)."""
        app = self.app
        return places.mode(app.engine, app.core, at, frozenset(app.allowed), trust)

    # ---- jobs nobody has to see (these wait) -------------------------------------------
    def ways_to(self, copy):
        """The links on the way to a private copy. Raises ``NoRoom`` when the
        folder it is in is not ConNAV's any more. Waits."""
        return self.ways_into(copy.at)

    def _ways(self, copy):
        """The links on the way to a private copy and to where it is from.
        Waits."""
        return places.both(self.ways_into(copy.at), self._mode(copy.location, None))

    def quiet(self, seconds, kind, sources, away, into=None, **options):
        """Run a job on this thread's time: ``(why, results)``, with the code
        of the first thing that failed, or None. It asks nothing."""
        jobs = self.app.board.jobs
        id = jobs.submit(kind, sources, into, errors="skip", away=away,  # noqa: A001
                         **options)
        job = jobs.wait(id, seconds)
        why = None
        if job is None or not job.ended:
            jobs.cancel(id)
            why = "timed-out"
        elif job.error is not None:
            why = job.error.code
        elif job.errors or job.skipped:
            # an error, and not what the job left out before it; but behind a
            # link that is another one by now it leaves out what it is for
            why = next((line.code for line in jobs.whole_log(id)
                        if line.kind == "error" or line.code == "network-link"),
                       "internal" if job.errors else None)
        found = jobs.results(id) or []
        jobs.forget(id)
        return why, found

    def _made(self, kind, at, **options):
        why, _found = self.quiet(SHORT, kind, [at], self._mode(at), **options)
        if why is not None:
            raise NoRoom(text.error(why, text.shown(at)))

    def room(self):
        """A new private folder; its location. Waits."""
        app = self.app
        core, engine = app.core, app.engine
        with self._lock:
            if self._closing:
                raise NoRoom(text.error("closed"))
            if self._root is None:
                self._give_up_claim()
                try:
                    self._claim = state.claim()
                except state.StateError as e:
                    raise NoRoom(text.shown(e))
                root = core.loc_local(self._claim.folder)
                self._made("mkdir", root)
                if _POSIX:
                    self._made("attrs", root, mode=0o700)
                row = engine.stat(root, follow=False, away=self._mode(root))
                if not self._private(row):
                    raise NoRoom(text.error("permission", text.shown(root)))
                self._root, self._root_id = root, tuple(row[12:14])
            self._check()
            self._count += 1
            folder = core.loc_join(self._root, str(self._count))
            self._made("mkdir", folder)
            self._check()               # it was not made behind a link
            return folder

    @staticmethod
    def _private(row):
        return not (row[4] or 0) & places.LINK and bool((row[4] or 0) & places.DIR) \
            and not (_POSIX and (row[3] is None or row[3] & 0o077))

    def _ours(self):
        """Is the private folder still the one that was made? Another program
        can put a link or a folder of its own in its place. Waits."""
        try:
            row = self.app.engine.stat(self._root, follow=False, away=self._mode(self._root))
        except self.app.core.EngineError:
            return False
        return self._private(row) and tuple(row[12:14]) == self._root_id

    def _check(self):
        """Raise ``NoRoom`` when the private folder is not ConNAV's any more.
        Before and after each use of it. Waits."""
        if self._root is not None and not self._ours():
            raise NoRoom(text.t("outside.not_ours", path=self.app.core.loc_path(self._root)))

    def _remove(self, folder, seconds=SHORT):
        """Delete a private folder for good; True when it is gone. Nothing is
        touched where the folder for all of them is another one by now.
        Waits."""
        if self._root is not None and not self._ours():
            return False
        for _try in (1, 2):
            try:
                away = self._mode(folder)
                if self._facts(folder, away) is None:
                    return True
                self.quiet(seconds, "delete", [folder], away, trash=False)
            except self.app.core.EngineError:
                return False
        return False

    def _give_up_claim(self, seconds=SHORT):
        if self._claim is not None:
            self._claim.end(self._remove(self.app.core.loc_local(self._claim.folder), seconds))
            self._claim = None

    def note(self, folder, location, facts):
        """Write down that the private ``folder`` has a copy of the file at
        ``location``, and the ``facts_of`` it with which it is no work of the
        user (None: there are none). Waits."""
        with self._lock:
            if self._claim is not None:
                facts = facts or (None, None)
                self._notes[self.app.core.loc_name(folder)] = [location] + list(facts)
                self._claim.note({"version": 1, "copies": self._notes})

    def begin(self):
        """At the start of the run: look at the way to ConNAV's own folder,
        ask once about a link on it that leads away, and remove what is left
        in there."""
        app = self.app
        try:
            home = app.core.loc_local(state.state_dir())
        except (state.StateError, app.core.EngineError, UnicodeError):
            return

        def look():
            return places.way(app.engine, app.core, home, frozenset(app.allowed), places.PICKED)

        def looked(found):
            if found.block is None:
                if found.error is None:
                    app.work(self.sweep, done=self.swept)
                elif found.error in places.REFUSED:     # nobody can say yes to it
                    app.say_error(found.error, found.at)
            else:
                app.when_free(ask, found.block)

        def ask(block):
            said, rows = places.question(block)
            if app.ask_yes(text.t("outside.ask.title"), said, rows, whole=True):
                places.allow(app.allowed, (block,))
                self.begin()

        app.work(look, done=looked)

    def sweep(self):
        """Remove what ConNAVs that died left, but no copy that was changed;
        those, as in ``kept``. What is a link by now was not made by ConNAV,
        and is left alone (``planted``). Waits."""
        core, kept, self.planted = self.app.core, [], []
        for old in state.unclaimed():
            gone = False
            try:
                root = core.loc_local(old.folder)
                try:
                    row = self.app.engine.stat(root, follow=False, away=self._mode(root))
                    if (row[4] or 0) & LINK:
                        self.planted.append(root)
                        continue
                except core.EngineError as e:
                    if e.code in places.REFUSED:
                        self.planted.append(root)
                        continue
                    if e.code not in places.GONE:
                        raise
                mine = self._changed(old)
                kept += mine
                gone = not mine and self._remove(self.app.core.loc_local(old.folder), LONG)
            except self.app.core.EngineError:
                pass                    # it is looked at again at the next start
            finally:
                old.end(gone)
        return kept

    def _changed(self, old):
        """The files below the folder of the claim ``old`` that are not as
        they were made. Folders with none of them are removed."""
        core, engine = self.app.core, self.app.engine
        data = old.noted()
        notes = data.get("copies") if isinstance(data, dict) else None
        notes = notes if isinstance(notes, dict) else {}
        root, out = core.loc_local(old.folder), []
        away = self._mode(root)

        def rows_of(at):
            rows, error = _engine.read_rows(engine, at, SHORT, away=away)
            if error is not None:
                if error[0] in places.GONE:
                    return []
                raise core.EngineError(*error)
            return rows

        def entry(at, location):
            row = engine.stat(at, follow=False, away=away)
            return at, row[1], row[5], location

        for row in rows_of(root):
            folder = core.loc_join(root, row[0])
            if (row[4] or 0) & LINK or not (row[4] or 0) & DIR:
                out.append(entry(folder, None))         # nothing of ConNAV's
                continue
            note = notes.get(row[0])
            if not (isinstance(note, list) and len(note) == 3 and isinstance(note[0], str)):
                note = [None, None, None]
            mine = []
            for file in rows_of(folder):
                at = core.loc_join(folder, file[0])
                if file[0].lower().endswith(LEFTOVERS) or (
                        not (file[4] or 0) & (DIR | LINK | SPECIAL)
                        and self._facts(at, away) == (note[1], note[2])):
                    continue
                mine.append(entry(at, note[0]))
            out += mine
            if not mine:
                self._remove(folder)
        return out

    def swept(self, kept):
        """Say what ``sweep`` has left."""
        core, self.kept = self.app.core, kept
        if self.planted:
            self.app.say(text.t("outside.planted", path=core.loc_path(self.planted[0])),
                         "danger", 15)
        for at, _size, _time, location in kept[:3]:
            key = "outside.kept" if location is not None else "outside.kept.unknown"
            self.app.say(text.t(key, name=core.loc_name(location or at),
                                place=location and (core.loc_parent(location) or location),
                                path=core.loc_path(at)), "danger", 15)
        if len(kept) > 3:
            self.app.say(text.t("outside.kept.more", count=len(kept) - 3), "danger", 15)

    def still_kept(self):
        """Those of ``kept`` that are there now. Waits."""
        core, engine = self.app.core, self.app.engine
        out = []
        for at, _size, _time, location in self.kept:
            try:
                row = engine.stat(at, follow=False, away=self._mode(at))
            except core.EngineError:
                continue
            out.append((at, row[1], row[5], location))
        return out

    # ---- a private copy ------------------------------------------------------------------
    def fetch(self, location, then, back, new=False, lost=None, away=(), seen=None,
              start=None):
        """Copy the file at ``location`` and call ``then(copy)``, or, after a
        message, ``lost()``. ``new``: it is not there yet, and the copy is
        only a name in a folder. ``away``: what the look at the way gave.
        ``seen()``: called on a worker before the copy is made, for
        ``Copy.seen``. A link on the disk is copied as the file it leads to.
        ``start``: what holds the keys meanwhile (``holds``); a start that is
        given up ends the copy, and the caller looks at ``start.over``."""
        app = self.app
        core = app.core

        def no_copy(copy=None, e=None):
            if copy is not None:
                self.discard(copy)
            if e is not None:
                self.failed(e)
            if lost is not None:
                lost()

        def prepare():
            was = None if seen is None else seen()
            folder = self.room()
            copy = Copy(location, folder, back)
            copy.seen = was
            if new:
                copy.at = core.loc_join(folder, core.loc_name(location))
                self.note(folder, location, None)
            return copy, self._mode(folder)

        def room(got):
            copy, way = got
            self.copies.append(copy)
            if new:
                then(copy)
                return
            if start is not None and start.over:
                no_copy(copy)
                return
            entry = app.board.submit("copy", [location], copy.folder,
                                     away=places.both(away, way), what=core.loc_name(location),
                                     done=lambda job: copied(job, copy), **self._how(location))
            if entry is None:
                no_copy(copy)
            elif start is not None:
                start.entry = entry

        def copied(job, copy):
            if job.state != "done" or job.errors or job.skipped:
                # the board said why; what it cannot say is how much is missing
                full = job.error is not None and job.error.code == "no-space" or any(
                    line.code == "no-space" for line in app.board.jobs.whole_log(job.id))
                no_copy(copy, NoRoom(text.t(
                    "outside.no_space", size=sizes.said(job.bytes_total or 0),
                    path=core.loc_path(core.loc_parent(copy.folder)))) if full else None)
            else:
                app.work(self._made_it, copy, away, done=lambda _r: then(copy),
                         failed=lambda e: no_copy(copy, e))

        app.work(prepare, done=room, failed=lambda e: no_copy(None, e))

    def _how(self, location):
        """The options of the job that makes a copy."""
        core = self.app.core
        return {"follow_links": True, "name": core.loc_name(location)} \
            if core.loc_scheme(location) == "file" else {}

    def _made_it(self, copy, away):
        """The job has made the copy. Waits."""
        app, core = self.app, self.app.core
        self._check()
        # a name this system does not take was changed on the way
        rows, _error = _engine.read_rows(app.engine, copy.folder, SHORT,
                                         away=self._mode(copy.folder))
        if len(rows) != 1:
            raise NoRoom(text.error("not-found", text.shown(copy.folder)))
        if (rows[0][4] or 0) & (DIR | LINK | SPECIAL):
            # a program would go to where a link leads, out of this folder
            raise NoRoom(text.t("outside.no_file",
                                name=text.shown(core.loc_name(copy.location))))
        copy.at = core.loc_join(copy.folder, rows[0][0])
        self.note(copy.folder, copy.location, self._now(copy.at, places.PICKED))
        copy.member = self._facts(copy.location, away)

    def fetch_now(self, location, seen):
        """A copy for the editor of a file nobody asked for now (a layout),
        without a job on the screen. The way to it has no link that leads
        away. Raises ``NoRoom`` or the error of the engine. Waits."""
        was, folder = seen(), self.room()
        copy = Copy(location, folder, True)
        copy.seen = was
        self.copies.append(copy)
        try:
            why, _found = self.quiet(LONG, "copy", [location], self._mode(folder), folder,
                                     **self._how(location))
            if why is not None:
                raise NoRoom(text.error(why, text.shown(location)))
            self._made_it(copy, ())
        except Exception:
            self.discard(copy)
            raise
        return copy

    def failed(self, e):
        """Say why something here did not work."""
        app = self.app
        if isinstance(e, programs.NoProgram):
            app.say(text.t("outside." + e.why, name=e.name), "danger", 8)
        elif isinstance(e, NoRoom):
            app.say(text.t("outside.no_room", why=e), "danger", 8)
        elif isinstance(e, app.core.EngineError):
            app.say_error(e.code, getattr(e, "path", None))
        else:
            app.say(text.t("outside.not_started", why=e), "danger", 8)

    def discard(self, copy):
        """The copy is not needed any more. From any thread."""
        if copy.unsent:
            return
        copy.closed = True

        def gone(there_is_none):
            if there_is_none and copy in self.copies:
                self.copies.remove(copy)

        self.app.post(lambda: self.app.work(self._remove, copy.folder, done=gone,
                                            failed=lambda e: None))

    def ways_into(self, folder):
        """The links on the way to a private folder. Raises ``NoRoom`` when
        that is not ConNAV's any more. Waits."""
        self._check()
        return self._mode(folder)

    def drop(self, folder):
        """Remove a private folder that no copy is in any more."""
        self.app.work(self._remove, folder, failed=lambda e: None)

    # ---- back into the archive --------------------------------------------------------------
    def _say_unsent(self, copy):
        core = self.app.core
        self.app.say(text.t("outside.unsent", name=core.loc_name(copy.location),
                            path=core.loc_path(copy.at)), "danger", 12)

    def send(self, copy, then):
        """Copy the private file over the one it came from; ``then(ok)``.
        A job goes where a link leads, so the way is looked at first."""
        app = self.app
        core = app.core
        name, folder = core.loc_name(copy.location), core.loc_parent(copy.location)

        def ended(job):
            ok = job.state == "done" and not job.errors and not job.skipped
            copy.unsent = not ok
            if not ok:
                self._say_unsent(copy)
                then(False)
                return
            app.work(self._now, copy.location, done=sent, failed=lambda e: sent(None))

        def sent(member):
            copy.member = member
            then(True)

        def start(away):
            entry = app.board.submit("copy", [copy.at], folder, away=away, what=name,
                                     folders=(folder,),
                                     done=ended, name=name, exists="overwrite")
            if entry is None:
                then(False)

        def closed(e):
            self.failed(e)
            self._say_unsent(copy)
            then(False)

        copy.unsent = True              # until the job says otherwise: ConNAV may end meanwhile
        app.work(self._ways, copy, done=start, failed=closed)

    def closed(self, copy):
        """The editor of ConNAV let go of the copy."""
        copy.closed = True
        if not copy.busy:
            self.discard(copy)

    def _compare(self, copy, final, then):
        """The copy changed: are the bytes others, and does the user want
        them in the archive? ``then()`` when that is settled."""
        app = self.app
        core = app.core

        def look():
            member = self._now(copy.location)
            there = [copy.at] + [copy.location] * (member is not None)
            _why, found = self.quiet(LONG, "checksum", there, self._ways(copy))
            sums = {places.folded(row[0]): row[1:] for row in found}
            return member, sums.get(places.folded(copy.at)), \
                sums.get(places.folded(copy.location))

        def looked(result):
            member, mine, theirs = result
            if mine is not None and mine in (theirs, copy.refused):
                copy.unsent = copy.unsent and mine != theirs
                then()
            else:
                app.when_free(ask, member, mine)

        def ask(member, mine):
            key = "outside.back" if member == copy.member else \
                "outside.back.gone" if member is None else "outside.back.changed"
            said = text.t(key, name=text.shown(core.loc_name(copy.location)),
                          place=text.shown(core.loc_parent(copy.location)))
            if final:
                said += "\n" + text.t("outside.back.final")
            if app.ask_yes(text.t("outside.back.title"), said):
                self.send(copy, lambda ok: then())
            else:
                copy.refused = mine
                then()

        def failed(e):
            # the archive cannot be read: the copy may be all there is
            copy.unsent = True
            self.failed(e)
            self._say_unsent(copy)
            then()

        app.work(look, done=looked, failed=failed)

    # ---- starting a program ---------------------------------------------------------------------
    def run(self, location, command=None, window=True, line=None, back=False, new=False,
            away=()):
        """Open the file at ``location`` with ``command``, a template of
        ``core.programs``, or with what the system has for it (None).
        ``window``: the program opens its own window. ``back``: what it
        writes into a private copy goes back. The way to ``location`` was
        looked at right before this, and gave ``away``."""
        app = self.app
        core = app.core
        if core.loc_name(location).lower().endswith(LEFTOVERS):
            app.say(text.t("outside.leftover", name=core.loc_name(location)), "warning", 6)
            return
        if self._taken(location):
            return
        if command is not None:
            try:
                programs.split(command)
            except programs.BadCommand:
                app.say(text.t("outside.command", command=command), "danger", 8)
                return
        self.release(location)
        if core.loc_scheme(location) == "file":
            self._prepare(location, location, None, command, window, line, away)
        else:
            start = None if command is None or window else self._program(command)

            def lost():
                self.begins(start, False)
                self._over(location, None)

            self.fetch(location, lambda copy: self._prepare(location, copy.at, copy, command,
                                                            window, line, start=start),
                       back and not fixed(app, location), new, lost, away, start=start)

    def release(self, location):
        for hook in list(self.release_hooks):
            hook(location)

    def _taken(self, location):
        """True, after a message, while a job works on the file."""
        if not self.app.board.touching(location):
            return False
        self.app.say(text.t("outside.job", name=self.app.core.loc_name(location)), "warning", 6)
        return True

    # ---- what is typed before a program has the terminal --------------------------------
    def holds(self, said):
        """From now on what is typed is for no panel, until ``begins`` is called
        with what comes from here; its ``over`` is True when the user gave it up
        with Escape, who then reads ``said``."""
        start = _Start(said)
        self._starts.append(start)
        return start

    def _program(self, command):
        return self.holds(text.t("outside.given_up", name=programs.split(command)[0]))

    def hold(self, event):
        """True: ``event`` is for no panel, since a program is about to get the
        terminal, or a file of an archive to be shown. A dialog that is open gets
        its keys as ever: one that waits for its answer reads them itself, and the
        others are ``_blockers``. Clicks are not kept: the panel may look different
        by then."""
        app = self.app
        if not self._starts or app._blockers and app._blockers[-1].blocks(app):
            return False
        self._starts = [start for start in self._starts if not start.behind(app.board)]
        if not self._starts:
            if not self._typed:
                return False
            self._typed.append(event)       # behind those that were typed before it
            self._give_back()
            return True
        if isinstance(event, tuple) and event[0] != "PASTE":
            return event[0] == "MOUSE_DOWN" or event[0].startswith("MOUSE_WHEEL")
        if event in ("EOF", "FOCUS_IN", "FOCUS_OUT"):
            return False
        if event == "ESCAPE":
            for start in self._starts:
                start.over = True
                if start.entry is not None and not start.entry.over:
                    start.entry.hushed = True       # one message is enough
                    app.board.cancel(start.entry)
            app.say(self._starts[-1].said)
            del self._starts[:], self._typed[:]
        else:
            self._typed.append(event)
        return True

    def _give_back(self):
        """What was typed goes to the panels after all."""
        self.app._pending.extendleft(reversed(self._typed))
        self.forget()
        self.app.post(self.app.invalidate)          # so that the loop comes to them

    def forget(self):
        """What was typed goes nowhere."""
        del self._typed[:]

    def begins(self, start, begins):
        """The program begins, or the file is open; or not. True: the user gave
        it up. ``start`` is None where nothing was held."""
        if start is None or start.over:
            return start is not None
        start.over = True
        if start in self._starts:           # (not when the copy was in the background)
            self._starts.remove(start)
            if begins:
                self.app.drop_typed()
            elif not self._starts:
                self._give_back()
        return False

    def _prepare(self, location, at, copy, command, window, line, away=(), start=None):
        """``start``: that of the copy, which goes on."""
        app = self.app
        core = app.core
        if start is not None:
            if start.over:
                self._over(location, copy)
                return
            if start not in self._starts:   # the copy was made in the background
                self._starts.append(start)
        elif command is not None and not window:
            start = self._program(command)

        def look():
            argv = None
            if command is not None:
                path = core.loc_path(at)
                programs.plain(path)
                argv = programs.argv_of(command, path, line)
                argv[0] = programs.find(app.engine, argv[0])
            self._facts(at, away if copy is None else self._mode(at))
            return argv

        def looked(argv):
            if self._closing:
                return
            if start is not None and start.over:
                self._over(location, copy)
            # a job may have begun meanwhile
            elif self._taken(location):
                self.begins(start, False)
                self._over(location, copy)
            elif start is None:
                self._detached(location, at, copy, argv, away)
            else:
                app.when_free(self._soon, location, at, copy, argv, away, start)

        def failed(e):
            if not self.begins(start, False):
                self.failed(e)
            self._over(location, copy)

        app.work(look, done=looked, failed=failed)

    def _ready(self, at, copy, argv, away):
        """The last look, right before a start that was put off: by a dialog,
        or by whatever else a worker had to do. Raises when the program is not
        there any more, or when the way to the file leads elsewhere by now.
        The facts of the file, as the program finds it. Waits."""
        if argv is not None:
            programs.check(self.app.engine, argv[0])
        return self._facts(at, away if copy is None else self._mode(at))

    def _soon(self, location, at, copy, argv, away, start=None):
        """The terminal is free: the program and the way to the file are
        looked at once more, since a dialog may have been open for long, and
        the program starts."""
        app = self.app

        def looked(facts):
            if self._closing:
                return
            if app.overlay is not None:
                app.when_free(self._soon, location, at, copy, argv, away, start)
            elif self.begins(start, True):
                self._over(location, copy)
            else:
                self._console(location, at, copy, argv, facts)

        def failed(e):
            if not self.begins(start, False):
                self.failed(e)
            self._over(location, copy)

        app.work(self._ready, at, copy, argv, away, done=looked, failed=failed)

    def _over(self, location, copy):
        """Nothing was started, or nothing was changed."""
        if copy is not None:
            self.discard(copy)
        for hook in list(self.changed_hooks):
            hook(location, False)

    def _console(self, location, at, copy, argv, facts):
        """Give the terminal to a program and wait for it."""
        try:
            with _interrupts():
                code = self.app.run_external(argv)
        except (OSError, ValueError) as e:
            self.failed(programs.NoProgram(argv[0]) if isinstance(e, FileNotFoundError) else e)
            self._over(location, copy)
            return
        if code:
            self.app.say(text.t("outside.code", name=argv[0], code=code), "warning", 6)
        run = _Run(None, location, at, copy, facts)
        self.runs.append(run)           # until it is settled
        self._look(run, True)

    def _detached(self, location, at, copy, argv, away):
        """Start a program beside ConNAV, off the loop thread: the system may
        take its time to find it."""
        app = self.app
        path = app.core.loc_path(at)

        def begin():
            facts = self._ready(at, copy, argv, away)
            return (programs.open_system(path) if argv is None else programs.start(argv)), facts

        def begun(result):
            proc, facts = result
            run = _Run(proc, location, at, copy, facts)
            run.handed = run.handed or argv is None
            self.runs.append(run)
            if self._timer is None:
                self._timer = app.call_every(self.BEAT, self._beat)

        def failed(e):
            self.failed(programs.NoProgram(argv[0] if argv else "xdg-open")
                        if isinstance(e, FileNotFoundError) and (argv or _POSIX) else e)
            self._over(location, copy)

        app.work(begin, done=begun, failed=failed)

    # ---- while it runs ------------------------------------------------------------------------------
    def _beat(self):
        for run in list(self.runs):
            if run.busy:
                continue
            ended = run.proc is not None and run.proc.poll() is not None
            if ended and not run.handed and time.monotonic() - run.since < self.HANDED:
                run.handed = True       # to a process that runs on, as far as anybody can tell
            if run.handed and run.copy is None and not self.shown(run.location):
                self.runs.remove(run)   # the panels look at their folders themselves
                continue
            self._look(run, ended and not run.handed)
        if not self.runs and self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _look(self, run, final):
        """What does the file look like now?"""
        app = self.app
        run.busy = True

        def looked(facts):
            steady, run.last = facts == run.last, facts
            if facts == run.facts:
                self._settled(run, final, False)
            elif not final and not steady:
                run.busy = False        # it is being written: at the next beat
            else:
                run.facts = facts
                self._settled(run, final, facts is not None)

        def failed(_e):
            self._settled(run, final, False)

        app.work(self._now, run.at, None if run.copy is None else places.PICKED, done=looked,
                 failed=failed)

    def _settled(self, run, final, changed):
        copy = run.copy

        def back(changed):
            for hook in list(self.changed_hooks):
                hook(run.location, changed)

        def done():
            run.busy = False
            if not final:
                return
            if run in self.runs:
                self.runs.remove(run)
            if copy is not None:
                self.discard(copy)

        if copy is not None and copy.back and changed:
            # the archive has what a viewer shows, sent back or not
            self._compare(copy, final, lambda: (back(False), done()))
            return
        if changed or final:
            back(changed and copy is None)
        if changed and copy is None:
            self.app.board.refresh((self.app.core.loc_parent(run.location) or run.location,))
        done()

    # ---- the end ----------------------------------------------------------------------------------------
    def may_leave(self, app):
        """The quit hook: copies whose changes would be lost. One that is on
        its way back is a job, and the jobs have a question of their own."""
        open_ = [run.copy for run in self.runs if run.copy is not None and run.copy.back]
        kept = open_ + [c for c in self.copies if c.unsent and c not in open_]
        if not kept:
            return True
        lines = wrapped(text.t("outside.leave"))
        lines += ["  " + cut_left(text.shown(c.location), 60) for c in kept[:5]]
        if len(kept) > 5:
            lines.append("  " + text.t("delete.more", count=len(kept) - 5))
        return buttons_box(app, text.t("jobs.leave.title"), lines,
                           [text.t("jobs.leave.now"), text.t("jobs.leave.stay")], default=1,
                           icon="!", role="warning", escape=1) == 0

    def close(self, _app=None):
        """The end of the run: the private folder goes. What cannot be
        removed now is found at the next start."""
        self._closing = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        with self._lock:
            if self.app.ended_by is not None and any(copy.unsent for copy in self.copies) \
                    and self._claim is not None:
                self._claim.end(False)
                self._claim = None
            self._give_up_claim(LAST)
            self._root = None


@contextlib.contextmanager
def _interrupts():
    """Ctrl+C in a program that has the terminal reaches ConNAV as well,
    which waits for it: that is no reason to end. The program gets the
    signal as ever."""
    try:
        old = signal.signal(signal.SIGINT, lambda _signum, _frame: None)
    except ValueError:                  # not the main thread: it gets no signals
        old = False
    try:
        yield
    finally:
        if old is not False:
            signal.signal(signal.SIGINT, signal.SIG_DFL if old is None else old)
