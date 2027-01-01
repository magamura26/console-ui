"""The file engine as ConNAV's Python code sees it.

The engine is the Rust extension ``connav._core`` (``apps.connav._core`` in
the checkout), built by ``tools/build-connav.ps1`` or ``.sh``. It owns its
data and its threads; a call takes and gives plain values, and it never calls
back. What it finishes later it says in ``engine.poll()``; ``pump(app)`` asks
from a timer on the loop thread and hands the events on. There is one pump
for an app and an engine: whoever takes the engine's events takes them all.

    core = load()                       # the module, or EngineMissing
    eng = get()                         # the one Engine of the process
    src = ListingSource(core.loc_local(os.getcwd()))
    pmp = pump(app)
    pmp.watch(src)                      # the pump polls it and redraws
    panel = FileList(0, 0, 60, 20, source=src)
    ...
    src.close()                         # its owner closes it; nobody else

``ListingSource`` is a row source for ``console_ui.widgets_files.FileList``
(the contract is in the text of that module); ``EngineSource`` is a byte
source for the viewer over a file of any provider.
"""
import collections
import importlib
import os
import queue
import sys
import threading
import time
import weakref

from console_ui.bytesource import PENDING as PENDING_BYTES
from console_ui.bytesource import BlockSource
from console_ui.widgets_files import PARENT, PENDING

from .. import text

__all__ = ["ENGINE_ABI", "ENV", "EngineMissing", "build_script", "helper_path", "load", "get",
           "AWAY_REASONS", "ListingSource", "read_rows", "EngineSource", "Pump", "pump"]

#: The interface of the engine this Python code is written against. The
#: extension carries the same number (``_core.ENGINE_ABI``).
ENGINE_ABI = 18
#: ``CONNAV_ENGINE=none`` makes ``load()`` behave as if the engine were not
#: built (for tests of that case).
ENV = "CONNAV_ENGINE"

#: What ``reason`` of the error "network-link" can be, and what
#: ``Engine.away_reason(location)`` answers (None: the text names a place of
#: this machine; with ``links=True`` no link on the way leads away from it
#: either). "server": a share, a drive letter a server serves, a network
#: mount. "windows-drive": a drive of Windows reached through the Linux
#: subsystem, of which nothing there says whether it is a disk of this
#: machine. "on-demand": the system mounts something there when it is entered.
#: "unknown": a device, a form of a path that is not known, a system whose
#: table of mounts cannot be read, or (with ``links=True``) a way that could not
#: be gone to its end: too many links or names, or a folder that may not be
#: entered. A way that ends at a missing name ends on this machine. "back": the
#: link is on another machine and leads back to this one. "unreadable": the
#: text of the link cannot be read, and no pair lets it pass. (An error
#: "unsupported" with the reason "junction" is another thing: a junction that
#: is on another machine is not followed, whatever the user says.)
AWAY_REASONS = ("server", "windows-drive", "on-demand", "unknown", "back", "unreadable")

_ROOT = __name__.rsplit(".", 2)[0]      # "connav", or "apps.connav"
_core = None
_engine = None
#: Past every row. The engine counts in 64 bits; an index beyond that is as
#: far outside as this one.
_FAR = 1 << 62


def _at(i):
    """The index ``i`` for the engine: -1 for one before the rows, ``_FAR``
    at the most."""
    return -1 if i < 0 else (i if i < _FAR else _FAR)


class EngineMissing(Exception):
    """The engine cannot be used; ``str()`` is the one message for the user,
    which names the build script."""


def build_script():
    """The script that builds the engine, as a path inside the checkout."""
    return "tools\\build-connav.ps1" if sys.platform == "win32" else "tools/build-connav.sh"


def load():
    """The extension module. Raises ``EngineMissing`` when it is not built,
    does not load, or is of another interface version."""
    global _core
    if _core is not None:
        return _core
    if os.environ.get(ENV, "").strip().lower() == "none":
        raise EngineMissing(text.t("engine.missing", reason=text.t("engine.off"),
                                   script=build_script()))
    try:
        core = importlib.import_module("._core", _ROOT)
    except ImportError as e:
        raise EngineMissing(text.t("engine.missing", reason=str(e), script=build_script()))
    found = getattr(core, "ENGINE_ABI", None)
    if found != ENGINE_ABI:
        raise EngineMissing(text.t("engine.abi", found=found, wanted=ENGINE_ABI,
                                   script=build_script()))
    _core = core
    return core


def helper_path():
    """Where the helper program for the questions of ssh is when it is built
    (``rust/connav-askpass``; the build script puts it there): beside the
    engine file. Looks at no disk."""
    name = "_askpass.exe" if sys.platform == "win32" else "_askpass"
    return os.path.join(os.path.dirname(load().__file__), name)


def get():
    """The one ``Engine`` of the process (made at the first call)."""
    global _engine
    if _engine is None:
        _engine = load().Engine()
    return _engine


# ---------------------------------------------------------------------------
# ListingSource
# ---------------------------------------------------------------------------

class ListingSource(object):
    """The rows of the folder at ``location`` (a location text of the
    engine: ``_core.loc_local(path)`` makes one), as a row source.

    ``hidden``
        False leaves hidden entries out.
    ``mask``
        a Far mask; files it does not match are left out, folders stay.
    ``facts``
        more that a file must be to be shown: None, or a dict with any of
        ``size_min``, ``size_max`` (bytes), ``mtime_min_ns``,
        ``mtime_max_ns``, ``attrs_set``, ``attrs_clear`` (attribute bits of
        Windows), ``mode_set``, ``mode_clear`` (mode bits of Unix),
        ``flags_set``, ``flags_clear`` (flags of a row). Both ends of a
        range count. Folders stay.

    ``check_every``
        seconds between two looks whether the folder changed on disk (the
        engine looks, on a thread of its own, when ``poll()`` finds one
        due); None: never.
    ``sync_limit``
        a listing of at most this many entries is sorted inside ``sort()``,
        a larger one on an engine thread (default: the engine's, 4096).

    ``hidden``, ``mask`` and ``facts`` are attributes too; a change shows
    after ``refresh()``.

    The engine reads, stats and sorts on its own threads. What they finish
    shows in ``poll()`` and nowhere else: between two calls of ``poll()``
    the same index is the same row. So ``sort()`` of a large folder returns
    at once and the new order is there when ``epoch`` has moved; a small
    folder is sorted in the call. Rows, order, flags and extra columns are
    those of ``console_ui.filesource.LocalDirSource``; a test holds the two
    against each other. The order is the same under a UTF-8 locale only:
    the engine sorts the names as the file system has them, the Python
    source sorts the ``str`` the interpreter makes of them, and with
    another file system encoding (``LC_ALL=C``) the two differ for names
    that are not ASCII.

    A text the file system encoding cannot hold names no file: a mask of
    that kind is refused with ``ValueError``, and ``index_of``,
    ``find_prefix`` and ``names_matching`` find nothing.

    ``error`` is None or a sentence, made of the engine's code and the path
    the error is about; ``error_code`` has the code and ``error_detail``
    what the engine or the system said in its own words (English, for a
    log or a line of details; None when it said nothing).
    ``away``: the links on the way that lead away from this machine and that
    the user said yes to, as pairs ``(location of the link, its text)``
    (``path`` and ``link`` of the error that names it). Any other such link
    ends the listing with the error "network-link", at any later look too:
    also one of the pairs that was made anew with another text. The rows
    stay as they were then. ``error_link`` is the text of the link that
    ended it, and the path of the error its location. A row that is itself
    such a link is never looked through. ``set_away`` gives other pairs.
    ``on_work``, when set, is called after a call that makes the engine
    work (``pump.watch`` sets it).

    All methods belong to the loop thread. Nobody but the owner calls
    ``close()``.
    """

    on_work = None

    def __init__(self, location, hidden=True, mask=None, engine=None, check_every=1.0,
                 sync_limit=None, away=(), *, facts=None):
        self.engine = engine if engine is not None else get()
        #: The pairs, a tuple.
        self.away = _pairs(away)
        self._hidden = bool(hidden)
        self._mask = mask
        self._facts = dict(facts) if facts else None
        more = {} if sync_limit is None else {"sync_limit": sync_limit}
        self._l = self.engine.listing(location, hidden=self._hidden, mask=mask,
                                      check_every=check_every, away=self.away, facts=self._facts, **more)
        #: The location in its normal form.
        self.location = self._l.location
        self._keys = tuple(self._l.sort_keys())
        self._columns = None
        self._error = (None, None)      # the engine's error tuple, its sentence

    # ---- what changes -----------------------------------------------------
    @property
    def gen(self):
        return self._l.gen

    @property
    def epoch(self):
        return self._l.epoch

    @property
    def loading(self):
        return self._l.loading

    @property
    def busy(self):
        """True while the engine works for this listing: a scan, a sort, or
        names of owners it looks up. ``poll()`` has news later."""
        return self._l.busy

    @property
    def error(self):
        raw = self._l.error
        if raw is None:
            return None
        if raw != self._error[0]:
            self._error = (raw, text.error(raw[0], raw[2]))
        return self._error[1]

    @property
    def error_code(self):
        raw = self._l.error
        return None if raw is None else raw[0]

    @property
    def error_detail(self):
        raw = self._l.error
        return None if raw is None else raw[3]

    @property
    def error_link(self):
        """For the error "network-link": ``(location of the link, its
        text)``, the pair that lets it be passed. The text is None when it
        cannot be read, and then nothing does. None for any other error."""
        raw = self._l.error
        return None if raw is None or raw[0] != "network-link" else (raw[2], raw[5])

    @property
    def error_reason(self):
        """For the error "network-link": why the place counts as away, one
        of ``AWAY_REASONS``. None for any other error."""
        raw = self._l.error
        return None if raw is None else raw[6]

    def set_away(self, away):
        """Other pairs, for every look from now on. It starts none:
        ``refresh()`` does."""
        away = _pairs(away)
        self._l.set_away(away)
        self.away = away

    @property
    def seconds(self):
        """Seconds the last complete scan took, 0.0 before the first."""
        return self._l.seconds

    def poll(self):
        """Show what the engine has ready; start a look whether the folder
        changed when one is due. True when there is something new to draw.
        Never waits for the file system."""
        return self._l.poll()

    def _work(self):
        f = self.on_work
        if f is not None:
            f()

    # ---- rows ---------------------------------------------------------------
    def count(self):
        return self._l.count()

    def row(self, i):
        return self._l.row(_at(i))

    def rows(self, lo, hi):
        return self._l.rows(_at(lo), _at(hi))

    def want(self, first, n):
        self._l.want(_at(first), _at(n))

    def totals(self):
        return self._l.totals()

    @property
    def total_size(self):
        return self._l.totals()[2]

    # ---- order and filter -----------------------------------------------------
    def sort_keys(self):
        return self._keys

    def sort(self, key, descending=False, dirs_first=True):
        """Ask for an order. It is in effect exactly when ``epoch`` has
        moved: in this call when the rows shown are at most ``sync_limit``
        (or none but ".."), after a later ``poll()`` otherwise. Rows that
        ``poll()`` shows after this call are in this order, the first ones
        of a folder that is still read included. The order in effect
        already changes nothing."""
        if key not in self._keys:
            raise ValueError("unknown sort key %r" % (key,))
        self._l.sort(key, bool(descending), bool(dirs_first))
        self._work()

    def set_sizes(self, sizes):
        """What was counted for rows without a size (folders): a dict name ->
        bytes, in the place of the one before. The order "size" goes by it,
        at the time ``sort`` says; nothing else changes. Nothing is looked
        up for a name."""
        self._l.set_sizes(sizes)
        self._work()

    @property
    def order(self):
        """``(key, descending, dirs_first)`` of the rows as they are shown."""
        return self._l.order()[1]

    @property
    def hidden(self):
        return self._hidden

    @hidden.setter
    def hidden(self, value):
        self._hidden = bool(value)
        self._l.set_filter(self._hidden, self._mask, facts=self._facts)

    @property
    def mask(self):
        return self._mask

    @mask.setter
    def mask(self, value):
        """Raises ``ValueError`` for a mask the file system encoding cannot
        hold; the engine's error for one that is no mask (``[z-a]``)."""
        try:
            self._l.set_filter(self._hidden, value, facts=self._facts)
        except UnicodeError as e:
            raise ValueError(text.error("invalid-mask")) from e
        self._mask = value

    @property
    def facts(self):
        return self._facts

    @facts.setter
    def facts(self, value):
        """Raises the engine's error (``invalid-argument``) for a fact that
        is none; the filter is then as it was."""
        value = dict(value) if value else None
        self._l.set_filter(self._hidden, self._mask, facts=value)
        self._facts = value

    def refresh(self):
        self._l.refresh()
        self._work()

    def close(self):
        """Stop the engine's work for this listing. The rows stay."""
        self._l.close()

    # ---- answers by name ----------------------------------------------------------
    def index_of(self, name):
        try:
            i = self._l.index_of(name)
        except (UnicodeError, TypeError):
            return None                 # no file can have this name
        return PENDING if i == -1 else i

    def find_prefix(self, prefix, start, forward=True):
        try:
            # a start outside the rows counts from the nearest row
            i = self._l.find_prefix(prefix, max(-_FAR, min(start, _FAR)), bool(forward))
        except (UnicodeError, TypeError):
            return None
        return PENDING if i == -1 else i

    def names_matching(self, mask, case=False):
        """Raises ``ValueError`` for a mask that is none (``[z-a]``) or is too
        long (more than 4096 characters). A mask the file system encoding
        cannot hold matches no name."""
        try:
            names = self._l.names_matching(str(mask), bool(case))
        except UnicodeError:
            return []
        except Exception as e:
            if getattr(e, "code", None) in ("invalid-mask", "limit"):
                raise ValueError(str(e))
            raise
        return PENDING if names is None else names

    # ---- extra columns ----------------------------------------------------------------
    def columns(self):
        cols = self._columns
        if cols is None:
            birth = self._l.ctime_is_birth
            cols = []
            for key, kind, sort, width in self._l.columns():
                title = "col." + key
                if key == "ctime":
                    title = "col.created" if birth else "col.changed"
                cols.append((key, text.t(title), width, kind, sort))
            cols = self._columns = tuple(cols)
        return cols

    def cell(self, i, column):
        return self._l.cell(_at(i), column)

    def rights(self, i):
        """What the account that is logged in on a server may do with the
        entry of row ``i``, by its mode bits: ``(who, bits)``, 4 read, 2 write,
        1 run or enter, ``who`` "owner", "group", "other" or "root". None: the
        entry is on no server, or it is not known, or not yet (``poll()`` has
        news then)."""
        return self._l.rights(_at(i))


def _pairs(away):
    """``away`` as a tuple of pairs; () for None and False. What is no
    collection of pairs goes to the engine as it is, which refuses it
    (``invalid-argument``)."""
    if not away:
        return ()
    return away if isinstance(away, (bool, str)) else tuple(away)


#: Seconds ``read_rows`` gives its time slice away instead of sleeping. Most
#: folders are read in less, and the shortest sleep takes longer than that.
_SPIN = 0.002
#: Folders ``read_many`` has open at a time; each is a thread of the engine.
AT_ONCE = 8


def read_rows(engine, location, seconds, hidden=True, stop=None, away=()):
    """The rows of the folder at ``location`` without "..", read once:
    ``(rows, error)`` with the engine's error tuple or None; "timed-out" in
    the same form when it took more than ``seconds``. ``stop()``: True gives
    up. ``away``: as for ``ListingSource``. Waits, so it is for a worker
    thread."""
    for _location, rows, error in read_many(engine, [location], seconds, hidden, stop, away):
        return rows, error


def read_many(engine, locations, seconds, hidden=True, stop=None, away=()):
    """``(location, rows, error)`` for each of ``locations``, in their order,
    as ``read_rows`` gives them. While one is waited for, the next ones are
    read already, ``AT_ONCE`` in all. ``away``: as for ``ListingSource``, for
    all of them together. Close the generator when it is not run to its
    end."""
    away = _pairs(away)
    left, open_ = collections.deque(locations), collections.deque()
    try:
        while left or open_:
            while left and len(open_) < AT_ONCE:
                at = left.popleft()
                listing = engine.listing(at, hidden=hidden, check_every=None, away=away)
                open_.append((at, listing, time.monotonic() + seconds))
            at, listing, end = open_[0]
            rows, error = _rows_of(listing, at, end, stop)
            open_.popleft()
            listing.close()
            yield at, rows, error
    finally:
        for _at, listing, _end in open_:
            listing.close()


def _rows_of(listing, location, end, stop):
    spin = time.monotonic() + _SPIN
    while listing.loading and not (stop is not None and stop()):
        if listing.poll():
            continue
        now = time.monotonic()
        if now > end:
            return [], ("timed-out", 0, location, None)
        time.sleep(0 if now < spin else 0.001)
    listing.poll()
    rows, n = [], listing.count()
    for at in range(0, n, 1000):
        rows += [row for row in listing.rows(at, min(n, at + 1000))
                 if not (row[4] or 0) & PARENT]
    return rows, listing.error


# ---------------------------------------------------------------------------
# EngineSource
# ---------------------------------------------------------------------------

class EngineSource(BlockSource):
    """The bytes of the file at ``location``, of any provider, as a byte
    source for the viewer (``console_ui.bytesource``).

    Nothing here waits for a file system, the constructor included: the
    file is opened, read and looked at on a thread of this source (a share
    that went away answers after its timeout; a loop that waited for it
    would stand still that long).

    Until the file is open ``opened`` is False, ``size`` is 0 and a read
    answers ``PENDING``. Then the source says "size" (a file that is not
    empty) and "data"; the size is set before ``opened`` turns True, so a
    reader on another thread never sees an open file of length 0 that has
    bytes. A file that cannot be opened shows as the source's ``error``,
    ``("io", sentence)``; ``retry()`` tries again (one try at a time: a
    ``retry()`` while the file is being opened adds none), and an open that
    succeeds takes that error away.

    After that a read of a block that is not cached answers ``PENDING``,
    the thread reads the block from the engine and the source says "data".
    ``refresh()`` asks the same thread to look at the file's length; a new
    length is told with "size". A read that fails sets ``error`` to
    ``("fetch", sentence)`` (``retry()`` asks again), a look that fails to
    ``("io", sentence)``.

    The sentence of an error is made of the engine's code and the path.
    While ``error`` is set, ``error_code`` is the engine's code
    ("internal" for a failure that is not the engine's) and
    ``error_detail`` what the engine, the system or the exception said in
    its own words, for a log or a line of details.

    A subscriber is called on the thread of the source. One that raises
    does not stop it: the others are told all the same, the failure shows
    as the source's error (``error_code`` "internal") and the thread goes
    on with the next request.

    The engine holds no local file open between two reads, so a file that
    is shown can be replaced, renamed and deleted. No page is made of two
    files: with every read the engine says what the file was that it had open
    (its identity, length and time, not its name). When that is another one
    than at the start, or it is shorter than it was, or as long and changed
    since, the read fails with the code "changed", and so does every read
    after it: another source is needed for the new file. "Changed" goes by the
    change time, which no program can set back (it moves with the rights and
    the names of the file too), and by the time where there is no change time.

    A file that got longer, and of which nothing else is another but its times,
    is read on: that is what a log does. It is also what a program does that
    writes the file anew where it is and leaves it longer, which nobody can tell
    from a log. So the source says "size" and has ``grown`` set from then on,
    and whoever shows the file tells the user. A file of an archive, and one on a
    file system that has no identities, is not looked at.
    """

    #: True once the file has been opened.
    opened = False
    #: True once the file was found longer than it was.
    grown = False
    error_code = None
    error_detail = None

    def __init__(self, location, engine=None, block_size=256 * 1024, cache_blocks=64,
                 away=()):
        self.engine = engine if engine is not None else get()
        self.location = location
        self._away = _pairs(away)       # as for ``ListingSource``
        self._file = [None, None]       # the engine's reader, once the thread has opened it,
                                        # and what the file was then (``_the_same``)
        self._jobs = queue.Queue()
        self._thread = None
        self._closed = False
        self._opening = False           # an ``_OPEN`` waits or is in hand
        self._start = threading.Lock()
        self._about = threading.local()     # code and detail of the error a thread sets next
        BlockSource.__init__(self, self._fetch, 0, block_size, cache_blocks)
        self._ask(_OPEN)

    # ---- the thread -----------------------------------------------------------
    def _ask(self, job):
        with self._start:
            if self._closed:
                return
            if job is _OPEN:
                if self._opening:
                    return              # one try at a time
                self._opening = True
            self._jobs.put(job)
            self._serve()

    def _serve(self):
        """Start the thread unless one runs (the caller holds ``_start``)."""
        if self._thread is not None:
            return
        thread = threading.Thread(target=_serve, name="connav-reader", daemon=True,
                                  args=(weakref.ref(self), self.engine, self.location,
                                        self._jobs, self._file, self._away))
        self._thread = thread
        try:
            thread.start()
        except BaseException:
            self._thread = None
            raise

    def _left(self, thread, lost):
        """``thread`` ends. When it did not end because the source was
        closed, the next request (one that waits already, too) starts
        another, and the request it had in hand (``lost``, unless that is
        ``_IDLE``) is one that failed. True when the source is closed."""
        with self._start:
            closed = self._closed
            if lost is _OPEN:
                self._opening = False
            if self._thread is thread:
                self._thread = None
                if not closed and not self._jobs.empty():
                    self._serve()
        if not closed and lost is not _IDLE:
            try:
                self._about.next = ("internal", "the thread of the source ended")
                if lost is None or lost is _OPEN:
                    self._set_error(("io", text.error("internal")))
                else:
                    self.fail(lost[0], text.error("internal"))
            except BaseException:  # noqa: BLE001  (a subscriber; the thread is ending)
                pass
        return closed

    def _fetch(self, off, n):
        self._ask((off, n))
        return None

    # ---- what the thread found (called on it) -----------------------------------
    def _result(self, job, opened, size, data, failure):
        if job is _OPEN:
            with self._start:
                self._opening = False
        if opened is not None:
            try:
                err = self.error
                if err is not None and err[0] == "io":
                    self._set_error(None)   # what an earlier try said is over
                self.set_size(opened)       # first: an open file has its length
            finally:
                self.opened = True
            self._notify("data")        # a read that was pending has an answer now
        if failure is not None:
            code = getattr(failure, "code", None)
            if code:
                # the engine's error
                sentence = text.error(code, getattr(failure, "path", None))
                self._about.next = (code, getattr(failure, "detail", None))
            else:
                sentence = text.error("internal")
                self._about.next = ("internal", _words(failure))
            if job is None or job is _OPEN or not self.opened:
                self._set_error(("io", sentence))
            else:
                self.fail(job[0], sentence)
        elif job is None:
            self.set_size(size)
        elif job is not _OPEN:
            self.deliver(job[0], data)

    def _broke(self, job, failure):
        """A subscriber raised while it was told the result of ``job``. What
        was read is kept; the failure is the source's error."""
        self._about.next = ("internal", _words(failure))
        kind = "io" if job is None or job is _OPEN else "fetch"
        self._set_error((kind, text.error("internal")))

    def _set_error(self, err):
        about = getattr(self._about, "next", (None, None))
        self._about.next = (None, None)
        if err is None:
            about = (None, None)
        if err != self.error:
            self.error_code, self.error_detail = about
        BlockSource._set_error(self, err)

    def _notify(self, what):
        """Tell every subscriber, the ones after one that raised too; then
        raise what the first of them raised."""
        first = None
        for fn in list(self.__dict__.get("_subs", ())):
            try:
                fn(self, what)
            except BaseException as e:  # noqa: BLE001
                if first is None:
                    first = e
        if first is not None:
            raise first

    # ---- the byte source ------------------------------------------------------------
    def read(self, off, n):
        if not self.opened:
            return b"" if off < 0 or n <= 0 else PENDING_BYTES
        return BlockSource.read(self, off, n)

    def refresh(self):
        """Ask for a look at the file's length. Answers False: what changed
        is told later, through ``subscribe``."""
        self._ask(None)
        return False

    def retry(self):
        """Forget what failed and ask again: for the file itself when it
        could not be opened, for a block at its next read. A subscriber
        that raises while it is told does not keep the file from being
        tried again."""
        try:
            BlockSource.retry(self)
        finally:
            if not self.opened:
                self._ask(_OPEN)

    def close(self):
        """Give the file up. Waits for nothing: what the thread is doing
        ends by itself and its result is dropped."""
        with self._start:
            if self._closed:
                return
            self._closed = True
            served = self._thread is not None
            self._jobs.put(_END)
        if not served:
            _shut(self._file)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


_END = object()
_OPEN = object()
_IDLE = object()


def _words(failure):
    """An exception in its own words, for ``error_detail``."""
    said = str(failure)
    name = type(failure).__name__
    return "%s: %s" % (name, said) if said else name


def _shut(box):
    reader, box[0] = box[0], None
    if reader is not None:
        try:
            reader.close()
        except BaseException:  # noqa: BLE001
            pass


def _serve(ref, engine, location, jobs, box, away):
    """The thread of an ``EngineSource``: opens the file, reads blocks and
    looks at the length. It holds the source only while it hands a result
    over, so a source nobody uses any more can go. Nothing that a request
    raises ends it; when it ends all the same, the source starts another."""
    over, job = False, _IDLE
    try:
        while True:
            job = _IDLE
            job = jobs.get()
            if job is _END or not _serve_one(ref, engine, location, job, box, away):
                over = True
                break
    finally:
        src = ref()
        if src is None or src._left(threading.current_thread(), _IDLE if over else job) or over:
            _shut(box)
        del src


def _the_same(location, box):
    """Raise "changed" when what the reader read just now is not the file
    ``box`` was opened for, or that one was changed where it is. True when it
    is longer than before and nothing but its times is another: it got more at
    its end (a log), as far as anybody can tell. Of a file without an identity
    nothing is said here."""
    now, was = box[0].facts(), box[1]
    if now is None or None in now[:2]:
        return False
    grown = False
    if was is not None:
        size, before = now[2] or 0, was[2] or 0
        grown = size > before
        # (the fifth is when the file was made; where that is not known it is the change time)
        made = [one[4] for one in (now, was) if one[4] != one[5]]
        if now[:2] != was[:2] or size < before or len(made) == 2 and made[0] != made[1] \
                or not grown and (now[3], now[5]) != (was[3], was[5]):
            raise load().EngineError("changed", 0, location, None, "changed")
    box[1] = now
    return grown


def _serve_one(ref, engine, location, job, box, away):
    """One request. False when the source is gone or closed."""
    opened = size = data = failure = None
    grown = False
    try:
        reader = box[0]
        if reader is None:
            reader = box[0] = engine.reader(location, away=away) if away else engine.reader(location)
            opened, box[1] = reader.size, None
        if job is None:
            size = reader.refresh()
        elif job is not _OPEN:
            data = reader.read(job[0], job[1])
        grown = _the_same(location, box)
    except BaseException as e:  # noqa: BLE001  (a panic of the engine is no Exception)
        failure = e
    src = ref()
    if src is None or src._closed:
        return False
    try:
        try:
            if grown:
                src.grown = True        # first: who hears of the length looks at it
            src._result(job, opened, size, data, failure)
            if grown and job is not None:
                src._notify("size")
        except BaseException as e:  # noqa: BLE001
            # a subscriber raised: say so through the source, once
            src._broke(job, e)
    except BaseException:  # noqa: BLE001
        pass                            # ... and it raised again; nothing more to tell
    return True


# ---------------------------------------------------------------------------
# the pump
# ---------------------------------------------------------------------------

class Pump(object):
    """Brings what the engine finishes to the loop thread.

    While the engine works, a timer (``app.call_every``) runs every ``FAST``
    seconds: it takes the engine's events, gives each to the functions that
    subscribed to its kind, polls the watched sources and asks for a redraw
    when one of them has news. When nothing works the fast timer stops, and
    a slow one (``SLOW`` seconds) keeps looking, so that a folder which
    changed on disk is seen. ``kick()`` starts the fast timer at once; a
    watched source kicks by itself.

    A job that has been inside one system call for more than two seconds (a
    share that does not answer) does not count as work (``engine.busy()``
    leaves it out), so it does not keep the fast timer running for as long
    as the call takes. What it says when the call returns is an event like
    any other: the slow timer sees it within ``SLOW`` seconds and starts the
    fast one again.

    An event is a tuple ``(kind, id, *values)``; a subscriber is called as
    ``fn(kind, id, *values)`` on the loop thread. The events of one look
    are taken from the engine together, so each of them is handed out
    whatever a subscriber does, and every watched source is polled whatever
    a subscriber or another source does: one that raises loses nothing for
    the others and does not stop the timer. The exception is counted in
    ``failures`` and kept in ``last_failure`` as ``(event, exception)``;
    for a source that raised in ``poll()`` the event is ``("source", 0)``.
    The first failure of a look is given to ``on_error(exception, event)``
    when that is set (for a log). What ``on_error`` itself raises is
    dropped and counted in ``failures``.

    ``KeyboardInterrupt`` and ``SystemExit`` are the two exceptions that
    pass: whoever raised one (a subscriber, a source, ``on_error``), it is
    counted like the others, the look goes on to its end, and then the
    first of them is raised out of ``step()``.

    One pump takes all events of its engine, so there is one for an app
    and an engine: get it from ``pump(app)``. The pump holds its sources
    weakly and never closes one, and it holds its app weakly too: the app
    holds the pump (through the timers), so the pump lives as long as the
    app does and is closed when the app is gone. (``App`` has no call for
    "the app ends", so none is used; an app object that cannot be referred
    to weakly is held until ``close()``.) ``close()`` stops the timers. All
    methods belong to the loop thread.
    """

    FAST = 0.02
    SLOW = 1.0

    #: ``fn(exception, event)``, or None.
    on_error = None

    def __init__(self, app, engine=None):
        self.engine = engine if engine is not None else get()
        key = (id(app), id(self.engine))
        try:
            self._app = weakref.ref(app, _AppGone(key))
        except TypeError:
            self._app = lambda: app
        self._sources = weakref.WeakSet()
        self._subs = {}
        self._fast = None
        self._closed = False
        #: How many times a subscriber, a source or ``on_error`` raised, and
        #: the last time a subscriber or a source did.
        self.failures = 0
        self.last_failure = None
        self._slow = app.call_every(self.SLOW, self._beat)

    @property
    def app(self):
        """The app, or None when it is gone."""
        return self._app()

    def watch(self, source):
        """Poll ``source`` (anything with ``poll()``; ``busy`` and
        ``on_work`` are used when it has them) until it is unwatched or
        gone."""
        self._sources.add(source)
        if hasattr(source, "on_work"):
            source.on_work = self.kick
        self.kick()

    def unwatch(self, source):
        self._sources.discard(source)
        if getattr(source, "on_work", None) == self.kick:
            source.on_work = None

    def subscribe(self, kind, fn):
        """Call ``fn(kind, id, *values)`` for every event of ``kind``."""
        subs = self._subs.setdefault(kind, [])
        if fn not in subs:
            subs.append(fn)

    def unsubscribe(self, kind, fn):
        subs = self._subs.get(kind)
        if subs and fn in subs:
            subs.remove(fn)

    def kick(self):
        """The engine was given work: look often until it is done."""
        if self._fast is None and not self._closed:
            app = self.app
            if app is not None:
                self._fast = app.call_every(self.FAST, self._tick)

    def step(self):
        """One look: events, sources, redraw. True while there is work."""
        events = self.engine.poll()
        failed = []                     # [the first failure, the first that passes]

        def note(event, e):
            self.failures += 1
            self.last_failure = (event, e)
            passes = isinstance(e, (KeyboardInterrupt, SystemExit))
            if not failed:
                failed.extend((None, None))
            if failed[passes] is None:
                failed[passes] = (event, e)

        for event in events:
            for fn in list(self._subs.get(event[0], ())):
                try:
                    fn(*event)
                except BaseException as e:  # noqa: BLE001  (the events are out of the engine)
                    note(event, e)
        news = False
        busy = self.engine.busy()
        for source in list(self._sources):
            try:
                if source.poll():
                    news = True
                if getattr(source, "busy", False):
                    busy = True
            except BaseException as e:  # noqa: BLE001  (the other sources are due all the same)
                note(("source", 0), e)
        passing = failed[1][1] if failed and failed[1] is not None else None
        if failed and failed[0] is not None:
            report = self.on_error
            if report is not None:
                try:
                    report(failed[0][1], failed[0][0])
                except BaseException as e:  # noqa: BLE001
                    self.failures += 1
                    if passing is None and isinstance(e, (KeyboardInterrupt, SystemExit)):
                        passing = e
        if news:
            app = self.app
            if app is not None:
                app.invalidate()
        if passing is not None:
            raise passing
        return busy

    def _tick(self):
        if not self.step() and self._fast is not None:
            self._fast.cancel()
            self._fast = None

    def _beat(self):
        if self._fast is None and self.step():
            self.kick()

    def close(self):
        """Stop the timers; ``pump(app)`` makes a new pump after this."""
        self._closed = True
        for timer in (self._fast, self._slow):
            if timer is not None:
                timer.cancel()
        self._fast = self._slow = None
        for key, known in list(_pumps.items()):
            if known is self:
                del _pumps[key]


class _AppGone(object):
    """Called when the app of a pump is gone: closes that pump. It knows
    the pump by its key, not by a reference, so it keeps nothing alive."""

    def __init__(self, key):
        self.key = key

    def __call__(self, _ref):
        found = _pumps.get(self.key)
        if found is not None and found.app is None:
            found.close()


#: The pump of every (app, engine) that has one. A pump holds its engine,
#: and its app weakly: when the app goes, the pump is closed and its key
#: taken out; ``Pump.close`` takes the key out too.
_pumps = {}


def pump(app, engine=None):
    """The ``Pump`` of ``app`` and ``engine`` (default: the process's
    engine): made at the first call, the same one after that, until it is
    closed or the app is gone. Two pumps on one engine would take each
    other's events."""
    if engine is None:
        engine = get()
    key = (id(app), id(engine))
    found = _pumps.get(key)
    if found is not None and found.app is not app:
        found.close()                   # the pump of an app that was at this address
        found = None
    if found is None:
        found = _pumps[key] = Pump(app, engine)
    return found
