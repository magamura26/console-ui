"""The jobs of a running ConNAV on the screen: the progress box, the questions
a job asks, the jobs window, the counter in the key bar.

``JobBoard`` (``app.board``) is the one way a job of the user is started::

    app.board.submit("copy", sources, folder, away=(), what="one.txt", folders=[folder],
                     land=(pane, folder, "two.txt"), exists="skip")

It returns at once. What the job says afterwards comes through the engine's
pump, on the loop thread; nothing here waits for a job, but ``close`` at the
very end.

The job started last is *in front*: when it still works after ``BOX_AFTER``
seconds it gets a progress box, and what it asks is shown at once. Background
in that box, or a newer job, takes it out of the front. A job that is not in
front opens no dialog, because its question would take the keys the user is
typing: the counter and a message say that it asks, and Enter on it in the
jobs window shows the question. A question that comes while another dialog is
open waits until that is closed, and none is answered by a key that was typed
before it was on the screen (``app.unasked``).
"""
import time

from console_ui import i18n
from console_ui.dialogs import buttons_box, form_dialog, progress_dialog

from .. import text
from ..core import jobs as _jobs
from ..core import places
from . import sizes
from .fit import cut_left, wrapped
from .job_box import JobBox, Meter
from .pick import pick

__all__ = ["Entry", "JobBoard", "ask", "count_of", "entry_time", "meets"]

#: Ended jobs in the list: as many as the engine keeps the log of.
_KEPT = 64
#: The columns of a path in a box or a message.
_WIDE = 54
#: The columns from which a row of the jobs list has speed and time.
_ROW = 70
#: What two codes mean when a plan is run (``core.compare``): the compare looked
#: at the entry before.
_SINCE = {"exists": "taken-since", "changed": "changed-since"}


def _code(job, code):
    return _SINCE.get(code, code) if job.kind == "sync" else code


def _details(job, line):
    """What a sync says besides about an entry that changed under it, as rows of
    the log: what was deleted before it met that, or where in the trash is what
    went in the place of the entry."""
    if job.kind != "sync" or line.code != "changed" or not line.detail:
        return []
    first, *rest = line.detail.split("\n")
    if first.startswith("deleted before that: "):
        return [("  " + text.t("job.sync.deleted", count=first.rpartition(" ")[2]), "")] + \
            [("    ", path) for path in rest]
    out = []
    for said in rest:
        head, colon, place = said.partition("in the trash: ")
        if colon and not head:
            out.append(("  " + text.t("job.sync.trash") + " ", place))
        elif said.startswith("in the trash"):
            out.append(("  " + text.t("job.sync.trash.name"), ""))
    return out


def entry_time(ns):
    """A time of the engine in the user's format, "?" for None."""
    if ns is None:
        return "?"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ns // 10 ** 9))
    except (OverflowError, OSError, ValueError):
        return "?"


def count_of(names):
    """One name as it reads, or how many there are."""
    return text.shown(names[0]) if len(names) == 1 else text.t("files.count", count=len(names))


def meets(core, touches, location):
    """Is ``location`` one of ``touches`` or below one of them?"""
    way = {places.folded(at) for at in places.chain(core, location)}
    way.add(places.folded(places.outside(core, location)))
    return any(places.folded(at) in way for at in touches)


class Entry:
    """A job that was started here. ``job`` is what was last read of it;
    ``over`` says that its end was dealt with. ``since`` is when it was
    started, in ns. ``again(sources, what, **options)`` starts the same job for
    some of its ``sources``, with options changed. ``meter``: how far it is and
    how long it still takes."""

    __slots__ = ("id", "title", "job", "folders", "land", "done", "over", "stopping", "told",
                 "answered", "kept", "timer", "touches", "since", "sources", "again", "own",
                 "hushed", "meter")

    def __init__(self, id, title, job, folders, land, done, kept, touches, own=()):  # noqa: A002
        self.id, self.title, self.job = id, title, job
        self.folders, self.land, self.done, self.kept = folders, land, done, kept
        self.touches = touches          # the entries it writes, moves or removes
        self.since = time.time_ns()
        self.over = self.stopping = False
        self.told = None                # the question a message named
        self.answered = None            # the last question that has its answer
        self.timer = self.again = self.meter = None
        self.sources = ()
        self.own, self.hushed = own, False

    @property
    def asks(self):
        """Does the job wait for the user?"""
        question = self.job.question
        return not self.over and question is not None and question.id != self.answered


class _Box(JobBox):
    """The progress box. One that opened by itself takes no key and no click
    that was meant for the panel: none before it was on the screen, nor in the
    ``SETTLE`` seconds after that."""

    drawn = None
    by_itself = False

    def _early(self, app):
        return self.by_itself and (self.drawn is None
                                   or time.monotonic() - self.drawn < app.SETTLE)

    def draw(self, scr, *args, **kw):
        super().draw(scr, *args, **kw)
        if self.drawn is None:
            self.drawn = time.monotonic()

    def on_key(self, key, app):
        return True if self._early(app) else super().on_key(key, app)

    def on_click(self, app, lx, ly, btn=0):
        if not self._early(app):
            super().on_click(app, lx, ly, btn)


class JobBoard:
    """See the module text. All methods belong to the loop thread.

    ``started_hooks`` / ``ended_hooks``: ``fn(entry)``; the first when a job
    did not end at once (after ``BOX_AFTER``), the second at its end.
    ``before_hooks``: ``fn(touches)``, before a job is started, with the
    locations it writes, moves or removes (each with all that is below it):
    whoever shows one of those files lets it go."""

    #: Seconds a job works before its box is shown.
    BOX_AFTER = 0.3
    #: Seconds until a question is tried again that found another dialog.
    AGAIN = 0.2
    #: Seconds ``close`` waits for the jobs it cancels.
    PATIENCE = 2.0

    def __init__(self, app):
        self.app = app
        self.jobs = _jobs.Jobs(app.engine)
        self.entries = []               # the oldest first
        #: Jobs whose starter shows them itself (``quiet``), until they end.
        self.quiet = []
        self.front = None               # the ``Entry`` in front
        self.box = None                 # its progress box, or None
        self.before_hooks, self.started_hooks, self.ended_hooks = [], [], []
        #: ``fn(entry)`` for every news of a quiet job.
        self.watch_hooks = []
        #: True from ``close`` on: no worker reports any more.
        self.closing = False
        self._asking = False
        self._later = None
        self._leaving = None            # the box of "wait for the jobs", or None
        app.pump.subscribe("job", self._event)

    def clock(self):
        """The clock of the times and the speed that are shown of a job."""
        return time.monotonic()

    # ---- starting a job ---------------------------------------------------------------
    def submit(self, kind, sources, destination=None, *, away, what=None, folders=(),
               land=None, done=None, quiet=False, own=(), more=None, start=None, **options):
        """Start a job and put it in front; its ``Entry``, or None when the
        engine does not take it (the message says why).

        ``away``     the links that lead away on the ways to ``sources`` and
                     ``destination``, and no others (``places.Way``): those
                     the user said yes to when he saw what the job works on
        ``what``     what the job works on, as text for its title
        ``folders``  the folders whose entries it changes: a panel that shows
                     one of them, or a folder below, reads it again at the end
        ``land``     ``(pane, folder, name)``: the cursor goes to ``name``
                     when ``pane`` still shows ``folder``
        ``done``     ``fn(job)`` at the end of it
        ``quiet``    a job that changes nothing and that its starter shows
                     himself (a search, a size): no box, no message, and not
                     among the jobs; ``watch_hooks`` hear how it gets on
        ``own``      codes of errors about which its starter has a question of
                     his own when the job has ended: the job asks nothing about
                     them, leaves the entry out, and its end is not told. Nor
                     is that of a job that is done with no other error
        ``start``    ``fn() -> id``, which starts the job in the place of
                     ``Jobs.submit``: those of ``core.compare``. For a "sync"
                     ``sources`` are the sides it writes to

        The rest are the options of the engine; ``more``: those that have a
        name from above (the ``folders`` of a search)."""
        app = self.app
        options.update(more or {})
        touches = self._touches(kind, sources, destination, options)
        for hook in list(self.before_hooks):
            hook(touches)
        try:
            id = start() if start is not None else self.jobs.submit(  # noqa: A001
                kind, sources, destination, away=away, **options)
        except (app.core.EngineError, UnicodeError, ValueError) as e:
            app.say_error(getattr(e, "code", "invalid-name"), getattr(e, "path", None))
            return None
        title = _jobs.kind_text(kind)
        if what:
            title += " " + text.shown(what)
        kept = destination if destination is not None and kind in ("copy", "move", "link", "pack") \
            else None
        if kind == "pack":              # it is written beside its place, under another name
            kept = app.core.loc_parent(destination)
        entry = Entry(id, title, self.jobs.get(id), self._folders(folders, sources), land, done,
                      kept, touches, own)
        entry.sources = tuple(sources)
        entry.meter = Meter(app.core, lambda: self.clock(), kind, sources, destination,
                            options.get("trash", True))
        entry.meter.feed(entry.job)
        entry.again = lambda some, what, **new: self.submit(
            kind, some, destination, away=away, what=what, folders=folders, land=land, done=done,
            own=own, **dict(options, **new))
        if quiet:
            self.quiet.append(entry)
            app.pump.kick()
            return entry
        if land is not None:
            entry.land = tuple(land) + (land[0].list.current_name(),)
        for old in [e for e in self.entries if e.over][:-_KEPT]:
            self.entries.remove(old)
        self.entries.append(entry)
        self._to_front(entry)
        entry.timer = app.call_later(self.BOX_AFTER, self._slow, entry)
        app.pump.kick()
        return entry

    def _folders(self, folders, sources):
        """``folders`` as the panels name them: for a temp panel the folders
        its entries are in."""
        core, out = self.app.core, []
        for at in folders:
            if places.panel_of(core, at) is None:
                out.append(at)
            else:
                out += [core.loc_parent(self.app.temp.real(s)) for s in sources]
        return tuple(dict.fromkeys(at for at in out if at is not None))

    def _touches(self, kind, sources, destination, options):
        """The locations a job writes, moves or removes: the real ones of the
        rows of a temp panel. What a question of the job gives another name is
        not among them; the engine writes a new file under a name of its own
        until it is complete."""
        core, out, name = self.app.core, [], options.get("name")
        sources = [self.app.temp.real(at) for at in sources]
        if kind in ("move", "delete", "attrs", "mkdir", "rename", "sync"):
            out += sources
        if kind == "rename":
            for at, new in zip(sources, options["new_names"]):
                try:
                    out.append(core.loc_join(core.loc_parent(at), new))
                except (core.EngineError, UnicodeError):
                    pass
        if kind in ("copy", "move", "link"):
            for at in sources:
                try:
                    called = name or core.loc_name(at)
                    # the root of an archive has no name: its members go in
                    out.append(core.loc_join(destination, called) if called else destination)
                except (core.EngineError, UnicodeError):
                    pass                # the job says so itself
        elif kind == "pack" or kind == "checksum" and destination is not None:
            out.append(destination)
        # a change in an archive writes the file of the archive anew
        return tuple(out) + tuple({places.outside(core, at) for at in out
                                   if core.loc_archive_parts(at)})

    def touching(self, location):
        """Does a job that has not ended write, move or remove what is at
        ``location``, or a folder above it?"""
        return any(meets(self.app.core, entry.touches, location) for entry in self.running())

    def _to_front(self, entry):
        self._no_box()
        self.front = entry

    def _slow(self, entry):
        """The job did not end at once."""
        entry.timer = None
        if entry.over:
            return
        for hook in list(self.started_hooks):
            hook(entry)
        if self.front is entry:
            self._show_box(True)

    # ---- what the engine says -----------------------------------------------------------
    def _event(self, _kind, id, *_rest):  # noqa: A002
        entry = next((e for e in self.entries if e.id == id and not e.over), None)
        if entry is not None:
            self._read(entry)
            return
        entry = next((e for e in self.quiet if e.id == id), None)
        if entry is not None:
            entry.job = self.jobs.get(id) or entry.job._replace(state="cancelled", question=None)
            if entry.job.ended:
                entry.over = True
                self.quiet.remove(entry)
            for hook in list(self.watch_hooks):
                hook(entry)
            if entry.over and entry.done is not None:
                entry.done(entry.job)

    def _read(self, entry):
        job = self.jobs.get(entry.id)
        if job is None:                 # the engine dropped it with its end
            job = entry.job._replace(state="cancelled", question=None)
        entry.job = job
        entry.meter.feed(job)
        if job.ended:
            entry.over = True
            self._ended(entry)
        elif entry.asks and job.question.kind == "error" and job.question.code in entry.own:
            self.jobs.answer(entry.id, job.question.id, "skip", False, None)
            entry.answered, entry.hushed = job.question.id, True
            self.app.pump.kick()
        elif entry.asks:
            if self._pops(entry):
                self._ask_soon()
            elif entry.told != job.question.id:
                entry.told = job.question.id
                self.app.say(text.t("jobs.asks", title=entry.title), "warning", 6)
        self._update_box()
        self.app.invalidate()

    def _ended(self, entry):
        app, job = self.app, entry.job
        quiet = self.front is entry
        if quiet:
            self._no_box()
            self.front = None
        if entry.timer is not None:
            entry.timer.cancel()
            entry.timer = None
        for hook in list(self.ended_hooks):
            hook(entry)
        self.refresh(entry.folders, entry.land)
        if job.error is not None and job.error.code == "network-link" or \
                (job.errors or job.skipped) and any(
                    line.code == "network-link" for line in self.jobs.whole_log(entry.id)):
            # a link on the way may be another one since a panel was opened
            for pane in list(app.panes):
                pane.refused("network-link", False)
        if not entry.hushed and not self._left_to_starter(entry):
            self._say_end(entry, quiet)
        if entry.done is not None:
            entry.done(job)
        if self._leaving is not None and not self.running():
            self._stop_leaving()
            app.post(app.leave)

    def _left_to_starter(self, entry):
        """Is the job done, with errors that are all of its starter's? (A file
        that was written, but without its rights, is one.)"""
        job = entry.job
        if not entry.own or job.state != "done" or not job.errors or job.skipped:
            return False
        codes = [line.code for line in self.jobs.whole_log(entry.id) if line.kind == "error"]
        return bool(codes) and all(code in entry.own for code in codes)

    def _say_end(self, entry, quiet):
        job = entry.job
        if job.state == "failed":
            said = text.error(job.error.code, job.error.path, job.error.reason) if job.error else \
                _jobs.state_text("failed")
            self.app.say(text.t("jobs.failed", title=entry.title, why=said), "danger", 8)
        elif job.state == "cancelled":
            self.app.say(text.t("jobs.cancelled", title=entry.title), "warning")
        elif job.errors:
            self.app.say(text.t("jobs.left", title=entry.title, errors=job.errors,
                                skipped=job.skipped), "warning", 8)
        elif job.skipped:               # left out by a rule or an answer
            self.app.say(text.t("jobs.skipped", title=entry.title, skipped=job.skipped))
        elif job.log_written[2]:
            self.app.say(text.t("jobs.notes", title=entry.title), "warning", 8)
        elif not quiet:
            self.app.say(text.t("jobs.done", title=entry.title), "success")

    def refresh(self, folders, land=None):
        """Read the panels again that show one of ``folders``, or a folder
        below, because its entries changed. A panel that is on its way to
        another folder is left alone, and so is one that only names its
        folder. The rows of a temp panel can be in any folder. ``land``: that
        of an ``Entry``."""
        core = self.app.core
        touched = {places.folded(at) for at in folders}
        for pane in self.app.panes:
            if pane.held or (pane.move is not None and not pane.move.again):
                continue
            if not touched or pane.temp is None and not touched.intersection(
                    places.folded(at) for at in places.chain(core, pane.location)):
                continue
            cursor = None
            if land is not None and land[0] is pane:
                _pane, folder, name, was = land
                # unless the user went on with the cursor meanwhile
                stays = pane.list.current_name() in (was, None) or \
                    pane.source.index_of(was) is None
                if stays and places.folded(folder) == places.folded(pane.location):
                    cursor = name
            pane.refresh(cursor, ask=False)

    # ---- the progress box ----------------------------------------------------------------
    def _show_box(self, by_itself=False):
        entry = self.front
        if entry is None or entry.over or self.box is not None or self._leaving is not None:
            return
        self.box = _Box(
            self.app, cut_left(entry.title, _WIDE), entry.meter,
            lambda app: self.ask_cancel(entry),
            lambda app, on: self.pause(entry, on), lambda app: self.background())
        self.box.by_itself = by_itself
        self.box.show()
        self._update_box()

    def ask_cancel(self, entry):
        """Cancel and Escape in the box: a job is ended after a yes. The
        question goes when the job has ended by itself."""
        if not entry.over and self.app.ask_yes(
                text.t("jobs.cancel.title"), text.t("jobs.cancel", title=entry.title),
                until=lambda: entry.over) and not entry.over:
            self.cancel(entry)

    def _no_box(self):
        box, self.box = self.box, None
        if box is not None:
            box.close()

    def _update_box(self):
        if self.box is not None and self.front is not None:
            self.box.paused = self.front.job.state == "paused"
            self.box.news()
        if self._leaving is not None:
            left = self.running()
            if left:
                self._leaving.title = text.t("jobs.leaving", count=len(left))
                _fill(self._leaving, left[0].job)

    def background(self):
        """The job in front goes on without its box."""
        self._no_box()
        self.front = None

    def bring(self, entry):
        """The job of ``entry`` in front again, with its box or its
        question."""
        self._to_front(entry)
        self._read(entry)
        if not entry.over and not entry.asks:
            self._show_box()

    # ---- what the user does with a job -------------------------------------------------------
    def running(self):
        """The jobs that have not ended, the oldest first."""
        return [e for e in self.entries if not e.over]

    def cancel(self, entry):
        entry.stopping = True
        self.jobs.cancel(entry.id)
        self.app.pump.kick()

    def pause(self, entry, on):
        (self.jobs.pause if on else self.jobs.resume)(entry.id)
        self.app.pump.kick()

    def drop(self, entry):
        """Take an ended job off the list."""
        if entry.over and entry in self.entries:
            self.jobs.forget(entry.id)
            self.entries.remove(entry)

    # ---- questions ------------------------------------------------------------------------------
    def _pops(self, entry):
        """May this job open a dialog by itself?"""
        return entry is self.front or self._leaving is not None

    def _ask_soon(self):
        if self._later is None:
            self._later = self.app.call_later(0, self._ask_next)

    def _ask_next(self):
        self._later = None
        entry = next((e for e in self.entries if e.asks and self._pops(e)), None)
        if entry is None or self._asking:
            return
        if self.app.overlay is not None:        # another dialog has the keys
            self._later = self.app.call_later(self.AGAIN, self._ask_next)
            return
        self.answer(entry)

    def answer(self, entry):
        """Show the question of ``entry`` and give the engine the answer. When
        the job ends meanwhile, by another hand, the question is closed."""
        question = entry.job.question
        asked = question._replace(code=_code(entry.job, question.code))

        def gone():
            now = entry.job.question
            return entry.over or now is None or now.id != question.id

        self._asking = True
        try:
            choice, for_all, name = ask(self.app, entry.title, asked,
                                        self.jobs.choices(question.kind), gone)
            try:
                if gone():
                    self.app.say(text.t("jobs.gone", title=entry.title), "warning", 6)
                else:
                    self.jobs.answer(entry.id, question.id, choice, for_all, name)
                    entry.answered = question.id
            except (self.app.core.EngineError, UnicodeError, ValueError):
                self.app.say_error("invalid-name")      # the question stays
        finally:
            self._asking = False
        self.app.pump.kick()
        if not entry.over:
            self._read(entry)
        self._ask_soon()                # another job may ask too

    def left_out(self, job, places_):
        """The names a job did not finish with: those of its entries that it
        skipped or failed on, and None when it does not say all of them.
        ``places_``: ``[(folder, name), ...]``; an entry somewhere in one of
        the folders counts for its name there, or for ``name`` when that is
        given (the new name of the only entry)."""
        count = job.errors + job.skipped
        if not count:
            return set()
        lines = [line for line in self.jobs.whole_log(job.id) if line.kind != "note"]
        if job.log_written[:2] != job.log_kept[:2] or len(lines) < count:
            return None
        core, out = self.app.core, set()
        folders = [(places.folded(folder), name) for folder, name in places_]
        for at in [line.path for line in lines]:
            found = None
            way = places.chain(core, at) if at else []
            for above, below in zip(way, way[1:]):
                for folder, name in folders:
                    if places.folded(above) == folder:
                        found = name or core.loc_name(below)
            if found is None:
                return None             # it is not known what this is about
            out.add(found)
        return out

    # ---- the counter --------------------------------------------------------------------------------
    def status(self, _app=None):
        """The text at the right end of the key bar."""
        running = [e for e in self.running() if e.timer is None or e.asks]
        asks = sum(e.asks and not self._pops(e) for e in running)
        if asks:
            return text.t("jobs.status.asks", count=asks)
        if not running or (len(running) == 1 and self.box is not None):
            return ""
        part = running[0].meter.fraction if len(running) == 1 else None
        if part is None:
            return text.t("jobs.status", count=len(running))
        return text.t("jobs.status.part", count=len(running), part=int(part * 100))

    # ---- the jobs window -------------------------------------------------------------------------------
    def show(self, _app=None, _pane=None):
        """The jobs window, until Escape or a job is brought to the front."""
        at = next((i for i, e in enumerate(self.entries) if e.asks),
                  max(0, len(self.entries) - 1))
        while True:
            got = pick(self.app, text.t("jobs.title"), self.rows, at, ("p", "DELETE", "l"),
                       text.t("jobs.hint"))
            if got is None:
                return
            key, index = got
            if index is None or index >= len(self.entries):
                continue
            at = index
            if self.act(self.entries[index], key):
                return

    def act(self, entry, key):
        """What a key of the jobs window does with a job: "ENTER", "p", "l"
        or "DELETE". True when the job is in front of everything now."""
        if key == "ENTER" and entry.asks:
            self.answer(entry)
        elif key == "ENTER" and not entry.over:
            self.bring(entry)
            return True
        elif key in ("ENTER", "l"):
            self.show_log(entry)
        elif key == "p":
            if not entry.over:
                self.pause(entry, entry.job.state != "paused")
        elif entry.over:
            self.drop(entry)
        else:
            self.cancel(entry)
        return False

    def rows(self, room=None):
        """The jobs as rows of a list, the oldest first: percentage, speed and
        remaining time of one that works, the last two when the row has
        ``room`` columns for them."""
        rows, wide = [], (self.app.screen.cols if room is None else room) >= _ROW
        for e in self.entries:
            job = e.job
            part = "" if e.over else e.meter.row(wide)
            part += "  " if part else ""
            left = "" if not (job.errors or job.skipped) else \
                text.t("jobs.counts", errors=job.errors, skipped=job.skipped) + " "
            rows.append(("%s  %s%s " % (_jobs.state_text(job.state), part, left), e.title))
        return rows

    def show_log(self, entry):
        """What a job failed on, what it left out and what else it says, one
        sentence for each, and how many of them are not kept. The first line
        says that this is what the log holds; a log without any says so."""
        def row(code, path, link=None, reason=None):
            # a long path is cut, and what is said about it not
            if link is not None and link[1] is not None:
                # the entry is told by the link it was not looked for behind
                path = "%s (%s: %s)" % (path or "", link[0], link[1])
            what = text.error(_code(job, code), None, reason)
            return (what if not path else text.t("error.with_path", what=what, path=""), path or "")

        job, lines = self.jobs.told(entry.id)
        job, rows = job or entry.job, []
        if job.error is not None:
            rows.append(row(job.error.code, None if job.error.link else job.error.path,
                            job.error.link and (job.error.path, job.error.link), job.error.reason))
        for kind, written in zip(_jobs.LOG_KINDS, job.log_written):
            of = [line for line in lines if line.kind == kind]
            if written > len(of):
                rows.append((text.t("jobs.log.more." + kind, count=written - len(of)), ""))
            for line in of:
                rows += [row(line.code, line.path, line.link, line.reason)] + _details(job, line)
        if not rows:
            # (a job that was cancelled has not done all it was to do)
            rows.append((text.t("jobs.log.clean" if job.state == "done" else
                                "jobs.log.clean.far"), ""))
        rows.insert(0, (text.t("jobs.log.holds"), ""))
        pick(self.app, text.t("jobs.log", title=cut_left(entry.title, _WIDE)), rows, 0, (),
             text.t("jobs.log.hint"))

    # ---- the end of ConNAV -------------------------------------------------------------------------------
    def may_leave(self, app):
        """The quit hook: False while there are jobs. A job cannot go on
        without ConNAV, so the user says: wait for the jobs and leave then,
        cancel them and leave then, or stay. When all of them were cancelled
        and one still does not end (a call to a server that does not come
        back), leaving at once is offered."""
        running = self.running()
        if not running:
            return True
        stuck = all(e.stopping for e in running)
        lines = [text.t("jobs.leave.stuck" if stuck else "jobs.leave", count=len(running))]
        lines += [cut_left(e.title, _WIDE) for e in running[:5]]
        if stuck:
            lines.append(text.t("jobs.leave.part"))
        got = buttons_box(app, text.t("jobs.leave.title"), lines,
                          [text.t("jobs.leave.wait"),
                           text.t("jobs.leave.now" if stuck else "jobs.leave.cancel"),
                           text.t("jobs.leave.stay")], default=2, escape=2)
        if got in (None, 2):
            return False
        running = self.running()        # some may have ended under the question
        if not running:
            return True
        if got == 1 and stuck:
            return True
        if got == 1:
            for entry in running:
                self.cancel(entry)
        self.background()
        self._leaving = progress_dialog(app, "", on_cancel=lambda app: self._stop_leaving())
        self._update_box()
        if any(e.asks for e in running):
            self._ask_soon()
        return False

    def _stop_leaving(self):
        box, self._leaving = self._leaving, None
        if box is not None:
            box.close()

    def close(self):
        """The app does not run again: cancel what still works, and give it a
        moment to take its half-written file away."""
        self.closing = True
        for entry in self.running() + self.quiet:
            self.jobs.cancel(entry.id)
        end = time.monotonic() + self.PATIENCE
        for entry in self.running():
            while not entry.over:
                job = self.jobs.get(entry.id)
                if job is None or job.ended:
                    entry.over = True
                    for hook in list(self.ended_hooks):
                        hook(entry)
                elif time.monotonic() >= end:
                    break
                else:
                    time.sleep(0.002)
        self.app.pump.unsubscribe("job", self._event)


def _fill(box, job):
    """Put the numbers of ``job`` into a progress box."""
    if job.state in ("queued", "paused", "waiting"):
        said = _jobs.state_text(job.state)
    else:
        said = "" if job.files_total is None else \
            "%s/%s  " % (i18n.fmt_number(job.files_done), i18n.fmt_number(job.files_total))
        said += cut_left(text.shown(job.current or ""), max(10, _WIDE - len(said)))
    done, total = job.bytes_done, job.bytes_total
    if not total:
        done, total = job.files_done, job.files_total
        box.update(said, done, total)
        return
    eta = (total - done) / job.speed if job.speed and total > done else None
    box.update(said, done, total, job.speed or None, eta)


# ---------------------------------------------------------------------------
# questions
# ---------------------------------------------------------------------------

#: The buttons of the questions that are asked with buttons, in the order
#: they are shown; Enter presses the first one. None of the first ones
#: removes or overwrites anything.
_BUTTONS = {"error": ("retry", "skip", "skip-all", "cancel"),
            "name": ("rename", "skip", "cancel"),
            "trash": ("skip", "delete", "cancel"),
            "unpack": ("cancel", "continue")}
#: The choices that an answer can keep for the rest of the job.
_KEEPS = {"exists": True, "error": True, "name": True, "trash": True}


def _facts(size, mtime_ns):
    said = "?" if size is None else sizes.said(size)
    return "%s  %s" % (said, entry_time(mtime_ns))


def _sentence(question):
    """The question in words, each path in quotes and cut to a length a
    dialog holds."""
    return _jobs.question_text(question._replace(**{
        key: '"%s"' % cut_left(text.shown(getattr(question, key)), 2 * _WIDE)
        for key in ("path", "other") if getattr(question, key)}))


def ask(app, title, question, choices, until=None):
    """Show a question of a job: ``(choice, for all, name)``. Escape is
    "cancel": it ends the job. ``until()``: True closes the question. A field with a name shows it through
    ``text.shown`` and gives the real one back while it was not edited."""
    core = app.core
    twin = question.code == "twin"
    said = _sentence(question)
    # Windows says "in use" for the folder itself, "denied" for one above it
    if question.kind == "error" and question.code in ("busy", "permission"):
        holder = app.console.holder(question.path)
        if holder is not None:
            said += "\n" + text.t("ask." + holder, key=app.key_hint(
                "shell.toggle" if holder == "shell" else "desk.list"))
    fields = [{"kind": "label", "label": line}
              for part in said.split("\n") for line in wrapped(text.shown(part), 70)]
    if question.kind == "exists":
        fields += [{"kind": "label", "label": text.t(key, facts=facts)} for key, facts in (
            ("ask.new", _facts(question.src_size, question.src_mtime_ns)),
            ("ask.old", _facts(question.dst_size, question.dst_mtime_ns)))]
        if question.code == "folder-in-the-way":
            # any other answer leaves the entry out as "skip" does
            choices = [c for c in choices if c in ("skip", "rename", "cancel")]
        fields.append({"id": "choice", "kind": "radio", "label": text.t("ask.choice"),
                       "value": "skip", "choices": [(c, _jobs.choice_text(c)) for c in choices
                                                    if c != "cancel"]})
        buttons = None
    else:
        order = [c for c in _BUTTONS.get(question.kind, ()) if c in choices]
        if question.code == "invalid-name":
            order.sort(key="retry".__eq__)      # no second try makes it a name
            order.sort(key="cancel".__eq__)
        order += [c for c in choices if c not in order]
        buttons = [(c, _jobs.choice_text(c)) for c in order]
    given = ""
    if question.kind in ("exists", "name") and "rename" in choices:
        given = core.loc_name(question.path) if question.path else ""
        if question.kind == "exists":
            fields.append({"kind": "label", "label": text.t("ask.rename")})
        fields.append({"id": "name", "kind": "text", "label": text.t("ask.name"),
                       "value": "" if question.kind == "exists" else text.shown(given)})
    if _KEEPS.get(question.kind) and not twin:
        fields.append({"id": "all", "kind": "check", "label": text.t("ask.all")})

    def wrong(result):
        choice = result.get("choice", result["button"])
        if question.kind == "name" and choice == "rename" and \
                result["name"] in ("", text.shown(given)):
            return text.t("ask.other_name")
        return None

    got = app.unasked(form_dialog, app, cut_left(title, _WIDE), fields, buttons=buttons,
                      validate=wrong, until=until)
    if got is None:
        return "cancel", False, None
    choice = got.get("choice", got["button"])
    name = got["name"] if choice == "rename" and got.get("name") else None
    # "for all" with one name for every entry makes no sense
    return choice, bool(got.get("all")) and name is None and choice != "retry", name
