"""The engine's jobs as ConNAV's Python code sees them.

A job is a file operation the engine runs on its own threads: copy, move,
delete, make folders, make links, set attributes, checksum, folder size,
the search for what jobs left behind, and pack (a new archive). ``Jobs`` puts names on the plain
tuples of the engine calls (``rust/connav-py/src/jobs.rs`` has their exact
form, ``rust/connav-core/src/ops.rs`` what each kind does and every option).

    jobs = Jobs()                                   # of the process's engine
    id = jobs.submit("copy", [src], dst, exists="ask")
    ...                                             # the loop goes on
    job = jobs.get(id)                              # numbers, state, question
    if job.question:
        jobs.answer(id, job.question.id, "overwrite", for_all=True)

No call here waits for a file system. ``wait`` and ``leftovers`` wait for
a job, for a time they are given. The engine tells what happens through
its events
(``Pump.subscribe("job", fn)``):

    ("job", id, "state", state)     one of STATES
    ("job", id, "progress")         the numbers moved; read ``get(id)``
    ("job", id, "question", qid, kind, code, path, other,
            src_size, src_mtime_ns, dst_size, dst_mtime_ns)

A job posts one "progress" until its numbers are read, so a loop that reads
them when the event comes sees every change and is never flooded.

The engine gives codes, never sentences. ``question_text``, ``log_text``,
``choice_text``, ``kind_text`` and ``state_text`` make the sentences, from
``en.json``.

A text the file system encoding cannot hold (typed under ``LC_ALL=C``)
never raises ``UnicodeError`` out of these calls: as a location it fails
with the engine's error ``invalid-name``; as a new name for an entry (the
option ``name``, the ``name`` of an answer) it is a name the job refuses,
and the job asks about that entry (question ``name``) or leaves it out.
"""
import collections
import time

from .. import text
from . import engine as _engine

__all__ = ["KINDS", "MORE_KINDS", "STATES", "ENDED", "QUESTIONS", "EXISTS_CODES", "Job", "Question", "JobError", "LOG_KINDS", "LogLine",
           "Jobs", "replaces_row", "replaces_facts", "question_text", "log_text", "choice_text", "kind_text", "state_text"]

KINDS = ("copy", "move", "delete", "mkdir", "link", "attrs", "checksum", "size", "parts", "pack")
#: Kinds that ``core/find.py`` and ``core/rename.py`` start, the check of a
#: checksum file (its rows are in ``rust/connav-core/src/ops/verify.rs``), and
#: the three of ``core/compare.py``, which ``Jobs.submit`` refuses.
#: Each needs the text ``job.kind.<kind>`` before a screen shows it.
MORE_KINDS = ("find", "rename", "verify", "compare", "sync", "duplicates")
STATES = ("queued", "running", "paused", "waiting", "done", "failed", "cancelled")
#: The states a job does not leave.
ENDED = ("done", "failed", "cancelled")
#: The kinds of question a job asks; ``Jobs.choices(kind)`` has the answers.
QUESTIONS = ("exists", "error", "name", "trash", "unpack")
#: The codes of an ``exists`` question (see ``Question``).
EXISTS_CODES = ("exists", "twin", "folder-in-the-way")


def replaces_row(row, link=None):
    """The option ``replaces`` of a copy (``Jobs.submit``) for what
    ``Engine.stat(location)`` said of the entry at the name, ``row``, asked
    without ``follow``. ``link``: the text of the link, when it is one."""
    return (row[12], row[13], row[1], row[5], link, row[14])


def replaces_facts(facts, link=None):
    """``replaces_row`` for ``Reader.facts()``: ``(dev, ino, size, mtime_ns,
    ctime_ns, change_ns)``. These are of the file the reader had open. When that
    was behind a link, the name is the link's, and they are not for it. None
    (the reader cannot say what the file was) is a ``TypeError``: it is not
    "nothing had the name", which is ``()``."""
    dev, ino, size, mtime_ns, _ctime_ns, change_ns = facts
    return (dev, ino, size, mtime_ns, link, change_ns)


class Question(collections.namedtuple(
        "Question", "id kind code path other src_size src_mtime_ns dst_size dst_mtime_ns")):
    """What a job waits on. ``kind`` is one of ``QUESTIONS``; ``code`` says
    which case (an error code, or the word of the conflict); ``path`` is
    what it is about (the destination of a conflict, the entry of an
    error) and ``other`` the other side (the source of a conflict, the
    destination folder of a name), as location texts. Sizes and times are
    None where they are not known.

    The ``code`` of an ``exists`` question is one of ``EXISTS_CODES``:

    ``exists``
        the name was taken before the job came to it.
    ``twin``
        what has the name was written by this very job: two of its sources
        get one name in the destination (``A.txt`` and ``a.txt`` into a
        folder that is blind to case, or two sources of one name). It is
        asked each time: an answer "for all" is neither used for it nor
        kept from it. With an option in place of a caller
        (``exists="overwrite"`` and the like) the second one is left out
        with a log line and never written over the first; a move keeps
        that source.
    ``folder-in-the-way``
        a folder has the name a file or a link should get. Nothing writes
        over a folder: "skip", "rename" and "cancel" do what they say, and
        any other answer leaves the entry out with a log line.

    A ``trash`` question is asked only when the trash cannot take the
    entry (``no-trash``). Everything else that goes wrong on the way to
    the trash (the entry is gone, may not be touched, is in use) is an
    ``error`` question, whose answers hold no "delete".

    An ``unpack`` question comes before the first file of an archive is
    written, when the archive says that it unpacks to far more than it
    holds: ``src_size`` is the bytes packed, ``dst_size`` the bytes
    unpacked. The answers are "continue" and "cancel"."""
    __slots__ = ()


class JobError(collections.namedtuple("JobError", "code errno path detail link reason", defaults=(None, None))):
    """Why a job failed. ``detail`` is English of the engine or the system,
    for a log; the sentence comes from ``text.error(code, path)``. For the
    code "network-link" ``link`` is the text of the link ``path`` (None when
    it cannot be read) and ``reason`` why the place counts as away
    (``engine.AWAY_REASONS``)."""
    __slots__ = ()


#: The kinds of a line of a log, as ``Job.log_written`` counts them.
LOG_KINDS = ("error", "left-out", "note")


class LogLine(collections.namedtuple("LogLine", "code path errno detail kind number link reason",
                                     defaults=("error", None, None, None))):
    """One line of a job's log. ``kind`` says what the line is: "error"
    (an entry that is counted in ``errors``), "left-out" (an entry that is
    counted in ``skipped``) or "note" (something to know; no counter goes
    with it). ``number`` is the line's place among all lines the job
    wrote, from 0: the engine keeps the last 500 lines of each kind, and
    the numbers show where lines are no longer kept.

    A line with the code "network-link" is about an entry (``path``) the job
    did not come to, because of a link that leads away from this machine.
    ``link`` is ``(location of the link, its text)``: the pair for the option
    ``away`` of the next job, once the user said yes to it. The text is None
    when it cannot be read: no pair helps then. ``link`` is None for a row of
    a temp panel that waits for ``TempPanels.confirm``, and for every other
    line. ``reason`` says why the place counts as away
    (``engine.AWAY_REASONS``).

    A note with the code "nothing-summed": a job "checksum" that had no file
    to sum wrote no file of sums, and left one that was there alone.

    A line with the code "mount-inside" is about a source of a delete or a
    move that was not touched, because a mount of another machine is in it
    (``mounts``); or about a folder below a source that was left as it is,
    because it is such a mount itself, or one of which nothing is known."""
    __slots__ = ()

    @property
    def mounts(self):
        """Of a line "mount-inside": ``(how many mounts are in the folder,
        [path, ...])``, the paths of the first 8 of them, to be shown (a
        control character in one is a "?"). ``(0, [])`` when the engine does
        not know what is in it (``reason`` is "unknown"), and for every other
        line."""
        if self.code != "mount-inside" or self.reason is not None or not self.detail:
            return 0, []
        first, *paths = self.detail.split("\n")
        return int(first.split(" ", 1)[0]), paths


class Job(collections.namedtuple(
        "Job", "id kind state files_done files_total bytes_done bytes_total current speed "
               "errors skipped question error log_lines results log_written log_kept found "
               "file_done file_total target counting",
        defaults=((0, 0, 0), (0, 0, 0), 0, None, None, "", False))):
    """A job as it was when it was read. ``files_total`` and
    ``bytes_total`` are None until the engine has counted; ``current`` is
    the entry in hand (a location text); ``speed`` is bytes a second;
    ``errors`` and ``skipped`` count entries that were left out (the log
    says which); ``question`` is a ``Question`` or None; ``error`` is a
    ``JobError`` or None; ``log_lines`` and ``results`` say how many there
    are to read. ``log_written`` and ``log_kept`` say how many lines of
    each kind the log got and how many of them the engine still keeps, as
    (errors, left out, notes). ``found`` counts all results; it is more than
    ``results`` when a search found more than it keeps.

    ``file_done`` and ``file_total`` are the bytes of the file in hand, from
    its start (a resumed copy begins with those that were there), and its size:
    None between two files, the size also when the source does not tell it.
    ``target`` is where ``current`` goes (a location text), "" until its name
    there is settled. ``counting``: the totals can still grow. A move counts
    first; what is on another machine it counts when it comes to it."""
    __slots__ = ()

    @property
    def ended(self):
        return self.state in ENDED

    @property
    def fraction(self):
        """How far the job is, 0.0 to 1.0, or None while that is not
        known: by bytes when it moves bytes, else by entries."""
        for done, total in ((self.bytes_done, self.bytes_total), (self.files_done, self.files_total)):
            if total:
                return min(1.0, done / total)
        return None


def _job(raw):
    question = None if raw[11] is None else Question(*raw[11])
    error = None if raw[12] is None else JobError(*raw[12])
    return Job(*(raw[:11] + (question, error) + raw[13:]))


class Jobs(object):
    """The job calls of one engine (default: the engine of the process).
    All methods belong to the loop thread.

    The engine keeps the last 64 jobs that ended. An older one is dropped,
    and its log and its results go with it: read what is wanted of a job
    when its end is told, or soon after."""

    def __init__(self, engine=None):
        self.core = _engine.load()
        self.engine = engine if engine is not None else _engine.get()

    def submit(self, kind, sources, destination=None, **options):
        """Queue a job; its id. ``sources`` is a list of location texts,
        ``destination`` a location text or None, ``options`` what
        ``ops.rs`` lists (``exists="skip"``, ``trash=False``, ...). Every
        kind takes ``away``, pairs ``(location of a link, its text)``: the
        links that lead away from this machine and that the user said yes to
        (``path`` and ``link`` of the error "network-link"). Without its pair
        the job does not pass such a link: a source behind one is left out
        (the log says which link), and for one on the way to the destination
        the job fails before it writes anything. The pairs of a row of a temp
        panel hold for that row besides these. False is taken as none.

        A link that a job with ``follow_links`` would go through is copied
        as a link when it has no pair: a line "left-out" with the code
        "network-link", and one more in ``skipped``. A pack that got nothing
        because of such links fails with "network-link" and leaves no
        archive. A checksum file that names a file behind such a link has an
        error line "network-link" for it.

        A "delete" (also to the trash) and a "move" leave a folder as it is
        when a mount of another machine is in it: an error line
        "mount-inside" (``LogLine.mounts``), and the job goes on with the
        next source. Once the user said yes, a job with ``mounts=True`` takes
        such a folder with everything in the mount. A mount that comes while
        the job is at work is left as it is, too, with a line of its own
        for that folder. Where the system tells no mounts (not Linux, or a
        table that cannot be read) such a job stays on the disk it is on:
        what is on another one is left, with the reason "unknown". A folder
        that would go as a whole there, by a rename or into the trash, is
        looked through first, and stays when something in it is on another
        disk or a folder in it cannot be read.

        A "copy" of one file with ``replaces=(dev, ino, size, mtime_ns,
        link, change_ns)`` writes over the file the caller looked at and over
        nothing else: ``link`` is None or the text of a link, the others are
        from ``Engine.stat(location)`` or ``Reader.facts()``. ``change_ns``
        may be None or left out by a caller that does not know it
        (``replaces_row`` and ``replaces_facts`` make the tuple). It also
        tells new rights, a new name and another hard link, and a job that
        failed at its last step may have changed it: look again before the
        next try. There is no
        question "exists" then. When something else has the name by now, or
        nothing, that is the error "changed", and nothing is written. (On
        Linux a file that is written in the very moment of the exchange, or
        by a program that has it open, is replaced all the same.)
        ``replaces=()`` says that nothing had the name: the file gets it only
        while it is free, else that is the error "exists", without a question.

        Beside ``replaces``, ``rights="keep"`` gives the new file the rights
        of the one it replaces: owner, group, mode and access list, on Windows
        the owner and the access list. When one of them cannot be kept, that is
        the error "rights-not-kept", and the old file stays as it is; the
        line's ``detail`` says what, words with ", " between them (``owner``,
        ``group``, ``mode``, ``access list``, ``label``, ``encryption``,
        ``link``, ``unread``, ``an archive keeps no rights``, or the name of an
        extended attribute).
        ``rights="owner-only"`` makes the new file one for its owner alone
        then, and a note with the code "owner-only" has that detail; where not
        even this is certain it is "rights-not-kept" too. With ``replaces=()``
        there is nothing to keep ("keep" is "invalid-argument"), and
        "owner-only" makes the new file one for its owner alone, without a
        note, or fails with "rights-not-kept".

        On Windows a program that opened the old file before, with the right to
        change its access list, can do that until the file is gone. The new
        file gets such a change too, but has the name for a moment without it.
        When the change cannot be put on, the file is for its owner alone and
        the log has the note "owner-only"; when not even that is certain, the
        log of the job, which is done, has the error "rights-not-kept" with a
        detail that begins with "the new file has the name" and says what
        rights it has.

        Returns at once. Raises the engine's error (``EngineError``, with a
        code) for a kind, an option or a location that is none."""
        if isinstance(sources, str):
            sources = [sources]
        return self.engine.submit(kind, list(sources), destination, options)

    def all(self):
        """Every job the engine knows, oldest first: those that run and
        the last ones that ended (until ``forget``)."""
        return [_job(raw) for raw in self.engine.jobs()]

    def get(self, id):
        """The job ``id``, or None when the engine does not know it."""
        found = self.engine.jobs(id)
        return _job(found[0]) if found else None

    def pause(self, id):
        """The job stops before its next chunk or entry. False: no such
        job, or it has ended."""
        return self.engine.pause(id)

    def resume(self, id):
        return self.engine.resume(id)

    def cancel(self, id):
        """The job ends at its next chunk or entry; the file it was
        writing leaves nothing. False: no such job, or it has ended."""
        return self.engine.cancel(id)

    def answer(self, id, question, choice, for_all=False, name=None):
        """Answer the question ``question`` (its ``id``) of job ``id`` with
        one of ``choices(kind)``; ``for_all`` keeps the answer for the
        rest of the job; ``name`` is the new name for "rename". False when
        the job does not wait on that question any more. Raises the
        engine's error for a choice the question does not take."""
        return self.engine.answer(id, question, choice, bool(for_all), name)

    def choices(self, kind):
        """The answers a question of ``kind`` takes."""
        return tuple(self.core.job_choices(kind))

    def results(self, id, start=0, limit=1000):
        """The results of job ``id`` from the ``start``-th on (tuples; what
        they hold depends on the kind), or None for a job that is not
        known."""
        return self.core.job_results(self.engine, id, start, limit)

    def log(self, id, start=0, limit=1000):
        """The log of job ``id`` from its ``start``-th line on, as
        ``LogLine``, in the order written; lines the engine no longer
        keeps are left out (``LogLine.number`` shows where). None for a
        job that is not known."""
        lines = self.core.job_log(self.engine, id, start, limit)
        return None if lines is None else [LogLine(*line) for line in lines]

    def whole_log(self, id):
        """All lines of the log of job ``id`` that the engine still keeps,
        the errors first, then what was left out, then the notes; each kind
        in the order written. [] for a job that is not known."""
        out = []
        while True:
            more = self.log(id, out[-1].number + 1 if out else 0)
            if not more:
                break
            out += more
        return sorted(out, key=lambda line: LOG_KINDS.index(line.kind))

    def told(self, id):
        """``(job, lines)`` of one moment: ``whole_log`` and the job whose
        counts belong to it. ``(None, [])`` for a job that is not known."""
        job = self.get(id)
        for _try in range(5):
            lines, before = self.whole_log(id), job
            job = self.get(id)
            if job is None:
                return None, []
            if before is not None and job.log_written == before.log_written:
                break
        return job, lines

    def forget(self, id):
        """Drop an ended job from the list, with its log and results: True.
        A job that has not ended is not dropped now, and the answer is
        False; it is marked, and the engine drops it by itself when it
        ends (cancel it first if it should end soon). False also for a job
        that is not known."""
        return self.core.job_forget(self.engine, id)

    def limit(self, n):
        """How many jobs run at the same time (the others wait)."""
        self.core.job_limit(self.engine, n)

    # ---- calls that wait (for a start-up step, a script or a test) -----------
    def wait(self, id, seconds=None):
        """Wait until job ``id`` has ended or asks a question; the job as
        it is then (None when it is not known). After ``seconds`` it is
        returned as it is. Waits: not for the loop thread of a screen."""
        end = None if seconds is None else time.monotonic() + seconds
        while True:
            job = self.get(id)
            if job is None or job.ended or job.question is not None:
                return job
            if end is not None and time.monotonic() >= end:
                return job
            time.sleep(0.002)

    def leftovers(self, folders, recursive=False, seconds=2.0, *, away=()):
        """What jobs that did not finish left in ``folders`` (location
        texts), and with ``recursive`` in the folders below them:
        ``(found, complete)``. ``found`` is a list of
        ``(location, size, mtime_ns, form)``, at most 10,000; ``form`` is
        one of ``LEFTOVER_FORMS``:

            "part"   ``<name>.connav-part``: a file that was not written to
                     its end
            "old"    ``<start of name>~<16 hex>.connav-old``: the file or
                     link that had a name and stepped aside for the entry
                     that replaced it; it is what was there before
            "new"    ``<start of name>~<16 hex>.connav-new``: the link or
                     folder that should have taken a name and did not

        The size of a folder is None. ``complete`` is False when the search
        did not get through in ``seconds``, a folder could not be read, or
        there were more. Nothing is removed and nothing is opened: this
        looks at names, so a file of the user's with such a name is named
        too. A link below a folder is never followed. ``away``: the links on
        the way to the folders that lead away and may be passed (``submit``);
        a folder behind another one is left out, and ``complete`` is False.

        Waits ``seconds`` at the most, in all. A search that is not through
        by then (a share that does not answer) is cancelled and not waited
        for: what it found so far is the answer, and the engine drops the
        job when the call it is in returns."""
        return self.leftover_search(folders, recursive, seconds, away=away)[:2]

    def leftover_search(self, folders, recursive=False, seconds=2.0, *, away=()):
        """``leftovers`` with a third value: ``(found, complete, in_time)``.
        ``in_time`` is False when the search was given up because
        ``seconds`` were over."""
        folders = list(folders)
        if not folders:
            return [], True, True
        id = self.submit("parts", folders, recursive=bool(recursive), errors="skip", away=away)
        job = self.wait(id, seconds)
        ended = job is not None and job.ended
        if not ended:
            self.cancel(id)
        found = []
        while True:
            more = self.results(id, len(found), 1000)
            if not more:
                break
            found.extend(more)
        complete = ended and job.state == "done" and not job.errors and not job.skipped
        self.forget(id)                 # now, or when it ends
        return found, complete, ended


#: The forms of a leftover (``Jobs.leftovers``).
LEFTOVER_FORMS = ("part", "old", "new")


# ---------------------------------------------------------------------------
# sentences
# ---------------------------------------------------------------------------

def kind_text(kind):
    return text.t("job.kind." + kind)


def state_text(state):
    return text.t("job.state." + state)


def choice_text(choice):
    return text.t("job.choice." + choice)


def question_text(question):
    """The sentence of a ``Question``."""
    if question.kind == "error":
        return text.error(question.code, question.path)
    if question.kind == "trash":
        return text.t("job.ask.trash", path=question.path, why=text.error(question.code))
    if question.kind == "name":
        return text.t("job.ask.name", path=question.path, folder=question.other,
                      why=text.error(question.code))
    if question.kind == "unpack":
        return text.t("job.ask.unpack", path=question.path, packed=_count(question.src_size),
                      size=_count(question.dst_size))
    case = question.code if question.code in EXISTS_CODES else "exists"
    return text.t("job.ask." + case, path=question.path, other=question.other)


def _count(n):
    return "?" if n is None else format(n, ",")


def log_text(line):
    """The sentence of a ``LogLine``: made of its code and its path and of
    nothing else. The engine's ``detail`` is English of the engine or the
    system; it is not part of the sentence, and a screen that wants to
    show it has it beside (``line.detail``)."""
    return text.error(line.code, line.path)
