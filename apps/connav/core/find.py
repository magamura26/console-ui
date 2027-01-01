"""Find files, over the engine's job of kind ``find``.

    finder = Finder(jobs)
    id = finder.start([folder], mask="*.py|test_*", contains="def ", every_line=True)
    ...                                             # the loop goes on
    job = jobs.get(id)                              # files_done, found, results, state
    rows = finder.results(id, have, 1000)           # what came since the last look
    finder.jobs.cancel(id)

The search runs on an engine thread; its results can be read while it goes
on. It asks no question: what it could not read is a line of the job's log.
``rust/connav-core/src/find.rs`` describes every option, the log lines and
what a search does about links and other machines; in short:

``mask``, ``contains``, ``search`` ("plain", "regex", "hex"), ``case``,
``words``, ``encoding`` (one of ``encodings()``), ``skip_binary``,
``every_line``, ``size_min``, ``size_max``, ``mtime_min_ns``,
``mtime_max_ns``, ``attrs_set``, ``attrs_clear``, ``mode_set``,
``mode_clear``, ``flags_set``, ``flags_clear``, ``folders``, ``depth``,
``follow_links``, ``away``, ``max_results``.

A line ends with ``\\n``; a ``\\r`` before that is no part of it, and any other
``\\r`` is a character of its line, for ``line`` as for ``^`` and ``$``. A
pattern that some text could make very slow (``x.{0,3000}y``: a match may be
at thousands of places at the same time) is ``pattern-too-large``; ``limit``
says which count is too large and what would do. A plain text is no pattern
(up to 64 KiB of it) unless it has letters and ``case`` is off, or ``words``
is on: then it has the bounds of a pattern (some 2500 letters without
``case``).

``away`` is the links that lead away from this machine and that the user said
yes to, as pairs ``(location of the link, its text)`` (``Jobs.submit``). A
source behind any other one is left out, and so is, with ``follow_links``, one
the search meets on its way: a line ``network-link`` in the log that names the
link (``LogLine.link``).
"""
import collections
import re

from . import engine as _engine
from . import jobs as _jobs

__all__ = ["SEARCHES", "Result", "Finder", "encodings", "position", "Limit", "limit"]

#: The values of the option ``search``.
SEARCHES = ("plain", "regex", "hex")


class Result(collections.namedtuple(
        "Result", "location flags size mtime_ns line offset text at length")):
    """One thing a search found. ``location`` is a location text, ``flags``
    are those of a listing's row, ``size`` is None for a folder and a link.

    The others are None unless the search looked into files: ``line``
    counts from 1, ``offset`` is the byte of the file the match begins at,
    ``text`` the line without its end (at most 512 bytes of it, with the
    match in it), ``at`` and ``length`` the match in ``text``, in
    characters. A match of hex bytes has only an ``offset``: the other four
    are None."""
    __slots__ = ()


def encodings():
    """The values of the option ``encoding``; the first is the default."""
    return tuple(_engine.load().find_encodings())


def position(error):
    """Which character of a pattern (from 0) an engine error with the code
    ``invalid-pattern`` or ``invalid-replacement`` is about; None when it is
    about the whole."""
    found = re.match(r"position (\d+):", getattr(error, "detail", None) or "")
    return int(found.group(1)) if found else None


class Limit(collections.namedtuple("Limit", "shape number")):
    """What makes a pattern too large for a search. ``shape`` is the counted
    repeat as it was typed, with ``N`` for its larger number (``.{0,N}``),
    and ``number`` one that is taken there, near the largest. ``shape`` is
    None for a plain text: ``number`` is how many characters of it may be.
    ``number`` was tried and is taken; a somewhat larger one may be, too."""
    __slots__ = ()


def limit(error):
    """The ``Limit`` an engine error with the code ``pattern-too-large``
    names; None when it names none (many alternatives, a repeat of a repeat:
    no one number is the reason)."""
    said = getattr(error, "detail", None) or ""
    found = re.search(r"the counted repeat (.*) is too large for a search; N may be (\d+), perhaps some more$", said, re.S)
    if found:
        return Limit(found.group(1), int(found.group(2)))
    found = re.search(r"the text is too long for this search; (\d+) characters may be, perhaps some more$", said)
    return Limit(None, int(found.group(1))) if found else None


class Finder(object):
    """The searches of one ``Jobs`` (default: a new one, of the engine of the
    process). All methods belong to the loop thread; none waits."""

    def __init__(self, jobs=None):
        self.jobs = jobs if jobs is not None else _jobs.Jobs()

    def check(self, **options):
        """Raises the error ``start`` would raise for these options (an
        ``EngineError``: ``invalid-mask``, ``invalid-pattern``,
        ``pattern-too-large``, ``invalid-argument``). Asks no file system.
        For a pattern with large counts it can take a second or two (the
        number of ``limit`` is tried out): not at every key on the loop
        thread."""
        self.jobs.core.find_check(options)

    def start(self, sources, **options):
        """Search ``sources`` (location texts: folders, files, ``tmp:1``);
        the id of the job."""
        return self.jobs.submit("find", sources, None, **options)

    def start_everywhere(self, **options):
        """Search the drives of this machine; the id of the job."""
        return self.jobs.submit("find", [], None, roots=True, **options)

    def results(self, id, start=0, limit=1000):
        """What job ``id`` has found so far, from the ``start``-th on, as
        ``Result``; None for a job that is not known. ``Job.results`` says
        how many can be read, ``Job.found`` how many there were."""
        rows = self.jobs.results(id, start, limit)
        return None if rows is None else [Result(*row) for row in rows]
