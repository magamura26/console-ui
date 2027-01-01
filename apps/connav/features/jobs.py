"""The jobs window, the question before ConNAV ends, and what jobs that did
not finish left behind.

A job that works for a moment longer than most writes the folder it fills
into the state file ``jobs`` and takes it out when it has ended::

    {"version": 1, "folders": [location, ...],
     "noted": {location: [when it was started in ns, bytes it copies or null]}}

A folder that is still there at the start belongs to a ConNAV that died in the
middle, or to one that runs beside this one. A message counts its left-over
files then; no dialog opens by itself. "Left-over files" in the Commands menu
lists them, and those in the folders of the panels.

The search knows the files by the form of their names, so a file of the user's
may be among them. ``fits`` compares size and time with what the job noted:
what does not fit, and what no job noted anything about, has a "?" in the list
and is not among "all". Nothing is removed without a yes, and it goes to the
trash. A file that was written a moment ago may belong to a job that works; it
is not counted at the start and has a "*" in the list.

The list also has the private copies of files from archives that were changed
when a ConNAV died (``features._outside``). They are never among "all".
"""
import collections
import functools
import re
import threading
import time

from console_ui.dialogs import form_dialog

from .. import text
from ..core import places, state
from ..core.jobs import LEFTOVER_FORMS, Jobs
from ..ui import sizes
from ..ui.fit import cut_left, wrapped
from ..ui.jobs_view import entry_time
from ..ui.pick import pick

__all__ = ["Leftovers", "register"]

STATE = "jobs"
#: Folders the file holds.
KEPT = 100
#: Seconds the search may take: in the folders themselves, and below them.
SECONDS, DEEP_SECONDS = 2.0, 5.0
#: A file written in the last so many seconds may still be in work.
FRESH = 60.0


#: The form of a private copy, beside ``LEFTOVER_FORMS``.
EDITED = "edited"
#: The name of an entry that stepped aside: the beginning of the one it had.
_OLD = re.compile(r"(.+)~[0-9a-f]{16}\.connav-old\Z", re.DOTALL)
#: Seconds the clock of a disk may differ from the one here.
SLACK = 5.0


def _noted(data):
    """``{location: (since, bytes or None)}`` of the state file."""
    found = data.get("noted") if isinstance(data, dict) else None
    return {at: (n[0], n[1] if type(n[1]) is int else None)
            for at, n in (found if isinstance(found, dict) else {}).items()
            if isinstance(n, list) and len(n) == 2 and type(n[0]) is int}


def _folders(data):
    found = data.get("folders") if isinstance(data, dict) else None
    return [f for f in found if isinstance(f, str) and f] if isinstance(found, list) else []


class Leftovers:
    """The folders in the state file, and the dialog."""

    def __init__(self, app):
        self.app = app
        #: (add it?, folder, what is noted), not yet in the file
        self._changes = collections.deque()
        self._lock = threading.Lock()
        self._mine = {}                         # entry id -> its folder, while it is recorded
        self._others = set()                    # folders another ConNAV had noted before
        self._written = set()                   # and those this one did
        self._looked = False
        self._copies = {}                       # a changed private copy -> what it is a copy of

    # ---- the record ---------------------------------------------------------------------
    def started(self, entry):
        """A job of the board did not end at once."""
        if entry.kept is None:
            return
        self._mine[entry.id] = at = self._place(entry.kept)
        # an archive that is written anew is as large as all that is in it
        plain = at == entry.kept and entry.job.kind in ("copy", "move")
        size = entry.job.bytes_total if plain else None
        self._note(True, at, [entry.since, size])
        if plain and size is None:

            def counted():
                if entry.id not in self._mine or self.app.board.closing:
                    return
                if entry.job.bytes_total is None:
                    self.app.call_later(1.0, counted)
                else:
                    self._note(True, at, [entry.since, entry.job.bytes_total])
            self.app.call_later(1.0, counted)

    def _place(self, at):
        """The folder a job that writes to ``at`` leaves its files in: an
        archive is written anew beside itself."""
        file = places.outside(self.app.core, at)
        return at if file == at else self.app.core.loc_parent(file) or at

    def ended(self, entry):
        at = self._mine.pop(entry.id, None)
        if at is not None and at not in self._mine.values():
            self._note(False, at)

    def left(self, at):
        """A job said that what had a name in the folder ``at`` is there under
        another one: the search looks there too, now and at the next start."""
        self._note(True, self._place(at), [time.time_ns(), None])

    def _note(self, add, at, noted=None):
        self._changes.append((add, at, noted))
        if self.app.board.closing:
            self._write()                       # no worker is waited for any more
        else:
            self.app.work(self._write, failed=lambda e: None)

    def _write(self):
        """Bring the file up to date; on any thread."""
        with self._lock:
            if not self._changes:
                return
            data = state.load(STATE)
            folders, noted = _folders(data), _noted(data)
            while self._changes:
                add, at, new = self._changes.popleft()
                if add:
                    if at in folders and at not in self._written:
                        self._others.add(at)
                    self._written.add(at)
                    if at in noted:         # two jobs: what fits one of them fits
                        since, size = noted[at]
                        known = None not in (size, new[1]) or since == new[0]
                        new = [min(since, new[0]),
                               max(size or 0, new[1] or 0) or None if known else None]
                    noted[at] = new
                elif at in self._others:
                    continue                # what the other one left may still be there
                else:
                    noted.pop(at, None)
                    self._written.discard(at)
                folders = [f for f in folders if f != at] + [at] * add
            folders = folders[-KEPT:]
            state.save(STATE, {"version": 1, "folders": folders,
                               "noted": {f: list(noted[f]) for f in folders if f in noted}})

    # ---- the search -----------------------------------------------------------------------
    def _search(self, near, noted, allowed):
        """``([(location, size, mtime_ns, form), ...], complete)`` in the
        folders ``near`` and, with what is below them, ``noted``. Waits. A
        folder that leads to a server nobody chose is left out."""
        app = self.app
        ask, away = Jobs(app.engine), {}

        def open_(at):
            found = places.way(app.engine, app.core, at, allowed)
            away[at] = found.away
            return found.block is None and found.missing is None and found.error is None

        def ways(folders):
            return functools.reduce(places.both, [away[at] for at in folders], ())

        near, noted = [f for f in near if open_(f)], [f for f in noted if open_(f)]
        out, complete, _t = ask.leftover_search(near + noted, False, SECONDS,
                                                away=ways(near + noted))
        more, all_, _t = ask.leftover_search(noted, True, DEEP_SECONDS, away=ways(noted))
        found = {row[0]: row for row in out}
        found.update((row[0], row) for row in more)
        return list(found.values()), complete and all_, noted

    def entered(self, app, _pane):
        """The first folder of the run is shown: look at the folders of the
        jobs of the last time, once."""
        if self._looked:
            return
        self._looked = True
        noted = [f for f in _folders(state.load(STATE)) if f not in self._mine.values()]
        if not noted:
            return

        def done(result):
            found, complete, searched = result
            count = sum(not _fresh(row) for row in found)
            if count:
                app.say(text.t("start.leftover.count", count=count), "warning", 10)
            elif complete and not found:
                for at in searched:
                    self._forget(at)

        app.work(self._search, [], noted, frozenset(app.allowed), done=done,
                 failed=lambda e: None)

    def show(self, app, pane):
        """The command: the folders of the panels, and the noted ones."""
        near = [p.location for p in app.panes
                if not p.held and app.core.loc_scheme(p.location) == "file"]
        data = state.load(STATE)
        noted = [f for f in _folders(data) if f not in self._mine.values()]

        def search(*args):
            found, complete, searched = self._search(*args)
            kept = app.outside.still_kept()
            self._copies = {row[0]: row[3] for row in kept}
            return [row for row in found if row[0] not in self._copies] + [
                row[:3] + (EDITED,) for row in kept], complete, searched

        def done(result):
            found, complete, _searched = result
            if found:
                app.when_free(self.offer, found, complete, _noted(data))
            else:
                app.say(text.t("leftover.none" if complete else "cli.leftover.incomplete"))

        app.work(search, list(dict.fromkeys(near)), noted, frozenset(app.allowed), done=done)

    def _forget(self, at):
        self._others.discard(at)
        self._note(False, at)

    def fits(self, row, noted):
        """Can a job that is noted have left this file? A part of a copy was
        written after the job was started and is not larger than all it had to
        copy; what stepped aside for a new entry is older than the job."""
        at, size, mtime, form = row
        if mtime is None or form == EDITED:
            return False
        for folder in places.chain(self.app.core, at):
            if folder in noted:
                since, most = noted[folder]
                if form == "old":
                    if mtime <= since + SLACK * 1e9:
                        return True
                elif mtime >= since - SLACK * 1e9 and (None in (size, most) or size <= most):
                    return True
        return False

    def _delete(self, rows):
        """Put the entries ``rows`` into the trash. The search went by the
        links the user said yes to; the ways are looked at once more."""
        app, core = self.app, self.app.core
        folders, allowed = list(dict.fromkeys(core.loc_parent(at) for at in rows)), \
            frozenset(app.allowed)

        def look():
            return functools.reduce(places.both, [
                places.mode(app.engine, core, at, allowed, places.PICKED) for at in folders], ())

        app.work(look, done=lambda away: app.board.submit(
            "delete", rows, away=away, trash=True, folders=folders,
            what=core.loc_name(rows[0]) if len(rows) == 1 else
            text.t("files.count", count=len(rows))))

    def put_back(self, row):
        """Give what stepped aside its name again: True when that is under
        way. Its name now has the beginning of the old one, which the user
        completes; a name that is taken by now is refused by the job."""
        app, core, at = self.app, self.app.core, row[0]
        folder, called = core.loc_parent(at), core.loc_name(at)
        first = _OLD.match(called)
        first = first.group(1) if first else called

        def name_of(got):
            said = text.unshown(got["name"], first).strip()
            try:
                return said if said and core.loc_name(core.loc_join(folder, said)) == said else None
            except (core.EngineError, UnicodeError, ValueError):
                return None

        lines = wrapped(text.t("leftover.back.about", path=cut_left(text.shown(at), 120)), 60)
        got = form_dialog(app, text.t("leftover.back.title"), [
            {"kind": "label", "label": line} for line in lines] + [
            {"id": "name", "kind": "text", "label": text.t("rename.to"),
             "value": text.shown(first)}],
            validate=lambda got: None if name_of(got) not in (None, called) else
            text.error("invalid-name"))
        if got is None:
            return False
        allowed = frozenset(app.allowed)
        app.work(places.mode, app.engine, core, folder, allowed, places.PICKED,
                 done=lambda away: app.board.submit(
                     "rename", [at], away=away, what=called, folders=(folder,),
                     new_names=[name_of(got)]))
        return True

    # ---- the dialog --------------------------------------------------------------------------
    def offer(self, rows, complete, noted=None):
        """Show what was found. Del removes the one under the cursor, F8 all
        that surely are left over, each after a yes. An entry that stepped
        aside can be the only copy of a file: F6 gives it its name back, F8
        leaves it out. Enter goes to the entry. No letter does anything."""
        app, core, at = self.app, self.app.core, 0
        # where a job works now its own files look the same
        busy = {places.folded(self._place(e.kept)) for e in app.board.running() if e.kept}
        rows = sorted((r for r in rows if not busy.intersection(
            places.folded(f) for f in places.chain(core, r[0]))), key=lambda r: r[0])
        title = text.t("leftover.title" if complete else "leftover.title.more")
        sure = {row[0] for row in rows if self.fits(row, noted or {})}

        def shown(row):
            return _head(row, row[0] in sure), row[0]

        while rows:
            got = pick(app, title, [shown(row) for row in rows], at, ("DELETE", "F6", "F8"),
                       text.t("leftover.hint"))
            if got is None:
                return
            key, at = got
            row = rows[at]
            if key == "ENTER":
                pane = app.pane
                above = core.loc_parent(row[0])
                if pane is not None and above is not None:
                    pane.go(above, core.loc_name(row[0]))
                return
            if key == "F6":
                if _form(row) != "old":
                    app.say(text.t("leftover.back.only"), "warning", 6)
                elif self.put_back(row):
                    rows = [r for r in rows if r is not row]
                continue
            if key == "DELETE":
                gone = [row]
                said = text.t("leftover.ask", path=text.shown(row[0]),
                              form=text.t("leftover.form." + _form(row),
                                          name=text.shown(self._copies.get(row[0]) or "?")))
                if row[0] not in sure and _form(row) != EDITED:
                    said = text.t("leftover.own") + "\n" + said
            else:
                gone = [r for r in rows if r[0] in sure and not _fresh(r) and _form(r) != "old"]
                said = text.t("leftover.ask.all", count=len(gone))
                if not gone:
                    app.say(text.t("leftover.none_sure"), "warning", 8)
                    continue
            said += "\n" + text.t("leftover.trash")
            if app.ask_yes(text.t("job.kind.delete"), said,
                           [shown(r) for r in gone] if key == "F8" else ()):
                self._delete([r[0] for r in gone])
                rows = [r for r in rows if r not in gone]


def _fresh(row):
    return row[2] is not None and row[2] / 1e9 > time.time() - FRESH


def _form(row):
    return row[3] if row[3] in LEFTOVER_FORMS + (EDITED,) else "part"


def _head(row, sure):
    """What is known of an entry, before its path."""
    size = "" if row[1] is None else sizes.said(row[1])
    return "%s%s%s %s %s  %s" % (" " if sure else "?", "*" if _fresh(row) else " ",
                                 text.t("leftover.short." + _form(row)), size,
                                 entry_time(row[2]),
                                 "" if sure or _form(row) == EDITED else text.t("leftover.own"))


def register(app):
    board = app.board
    left = app.leftovers = Leftovers(app)
    board.started_hooks.append(left.started)
    board.ended_hooks.append(left.ended)
    app.entered_hooks.append(left.entered)
    app.save_hooks.append(lambda app: left._write())
    app.quit_hooks.append(board.may_leave)
    app.status_sources.append(board.status)
    app.add_command("jobs.show", board.show, keys=("SHIFT_F12",), menu="commands/70",
                    scope="panels")
    app.add_command("jobs.leftovers", left.show, menu="commands/71", scope="panels")
