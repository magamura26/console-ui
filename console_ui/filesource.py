"""
filesource.py -- a local directory as a row source for ``FileList``.

``LocalDirSource`` implements the row-source contract of
``console_ui.widgets_files`` over ``os.scandir``. The directory is read,
stat'ed and sorted in a thread; the thread hands over finished listings and
the UI thread takes them in ``poll()`` (or ``wait()``, which gives them some
time to come), the only place where the rows change by themselves. Every other
method answers from the listing taken last, so count, rows, indices and totals
always belong together::

    src = LocalDirSource(path)
    panel = FileList(0, 0, 60, 20, source=src, title=src.path)

    def tick():
        if src.poll():
            app.invalidate()
    app.call_every(0.1, tick)

Nobody else calls ``poll()``, and nobody but the owner ``close()``.

Standard library only.
"""
import errno
import operator
import os
import queue
import stat
import sys
import threading
import time

from .widgets_files import (BROKEN, DIR, EXEC, HIDDEN, LINK, PARENT, PENDING, SPECIAL,
                            compile_mask)

__all__ = ["LocalDirSource", "SORT_KEYS"]

#: The sort keys ``LocalDirSource.sort`` takes.
SORT_KEYS = ("name", "ext", "mtime", "size", "unsorted", "ctime", "atime")

_WINDOWS = sys.platform == "win32"
#: Does a stat tell when a file was created? Else its ctime is the last change
#: of the entry (owner, permissions, contents).
_BIRTH = _WINDOWS or hasattr(os.stat_result, "st_birthtime")
#: The extra columns, see ``LocalDirSource.columns``.
_COLUMNS = (
    ("owner", "Owner", 10, "text", None),
    ("group", "Group", 10, "text", None),
    ("perms", "Access", 10, "text", None),
    ("links", "Links", 5, "number", None),
    ("ctime", "Created" if _BIRTH else "Changed", None, "time", "ctime"),
    ("atime", "Accessed", None, "time", "atime"),
)
#: The letters of the Windows attributes, in the order they are shown.
_ATTRIBUTES = (
    (stat.FILE_ATTRIBUTE_READONLY, "R"), (stat.FILE_ATTRIBUTE_HIDDEN, "H"),
    (stat.FILE_ATTRIBUTE_SYSTEM, "S"), (stat.FILE_ATTRIBUTE_ARCHIVE, "A"),
    (stat.FILE_ATTRIBUTE_TEMPORARY, "T"), (stat.FILE_ATTRIBUTE_REPARSE_POINT, "L"),
    (stat.FILE_ATTRIBUTE_COMPRESSED, "C"), (stat.FILE_ATTRIBUTE_OFFLINE, "O"),
    (stat.FILE_ATTRIBUTE_ENCRYPTED, "E"))
#: Windows has no execute bit: these extensions stand for it.
_WINDOWS_EXEC = (".bat", ".cmd", ".com", ".exe")
_JUNCTION = 0xA0000003          # IO_REPARSE_TAG_MOUNT_POINT
_CANT_RESOLVE = 1921            # ERROR_CANT_RESOLVE_FILENAME: links in a circle
_PARENT_ROW = ("..", None, None, None, PARENT | DIR)

_FIRST_PAGE = 256               # entries before the first partial listing
_PAGE_SECONDS = 0.25            # a slow directory shows what it has this often
_SETTLE = 2.0                   # seconds a modification time needs to be told from the next


class NotFollowed(OSError):
    """A folder was not read: there is a link on the way that is not followed."""


class LocalDirSource(object):
    """The rows of the local directory ``path``.

    ``hidden``
        False leaves hidden entries out: names with a leading dot on POSIX,
        entries with the hidden attribute on Windows.
    ``mask``
        a Far mask (``compile_mask``) or a ``callable(name) -> bool``, which
        the scan's thread calls; files it does not match are left out.
        Directories, and links to directories, always stay. None: every file.
    ``dot_hidden``
        True: a leading dot means hidden on Windows too, next to the
        attribute.

    ``links``
        may the system be asked where a link leads? True: every one, to learn
        whether it is a directory. False: none; the row of a link has ``LINK``
        and nothing that tells what is behind it. Or ``links(path) -> bool``
        for each, which the scan's thread calls with the path of the link; an
        exception counts as False. On Windows a question about a link to a
        path on a server logs in there.
    ``gate``
        a function without arguments that a thread calls each time before it
        touches the directory. When it says False, nothing is asked and
        ``error`` is a ``NotFollowed``. None: no such question.

    They are attributes too; a change shows after ``refresh()``.

    Rows. ``(name, size, mtime, mode, flags)`` of the entry itself, never of
    what a link points to:

    * ``name`` as the system gives it (on POSIX undecodable bytes arrive as
      lone surrogates; see ``FileList.display_name``);
    * ``size`` in bytes, None for a directory and a link to a directory;
    * ``mtime`` is ``st_mtime_ns / 1e9``;
    * ``mode`` is ``st_mode`` of ``DirEntry.stat(follow_symlinks=False)``;
    * ``flags``: ``DIR`` (a directory, or a link to one), ``LINK`` (a symbolic
      link; on Windows a junction too), ``BROKEN`` (a link to nothing),
      ``SPECIAL`` (neither file, directory nor link), ``HIDDEN`` (see
      ``hidden``) and ``EXEC`` (not a directory or a link, and an x bit; on
      Windows the extension .bat, .cmd, .com or .exe). ``ARCHIVE`` is never
      set: ``file_group`` tells it from the name.

    An entry whose stat fails is a row with size, mtime and mode None. The
    first row is ``..`` (``PARENT | DIR``, no values) unless ``path`` is a
    root.

    Order: the one of the row-source contract (``widgets_files``), for the
    keys "name", "ext", "mtime", "size" and "unsorted" (the order in which
    the system lists the entries), and two values more: "ctime", the value of
    that column, and "atime", the last access. The order is total, so the
    same directory always gives the same rows. ``sort`` works at once, on the
    calling thread, which it holds up for 0.08 seconds (name, ext) to 0.15
    seconds (the others) when there are 100,000 entries. ``set_sizes`` gives
    the order "size" what the app counted for folders.

    Extra columns (``columns()``, ``cell(i, key)``), read with the entry
    itself, never with what a link points to:

    * ``owner``, ``group``: the names, or the numbers when they have none.
      Asking for a name may mean the network, so a thread does it: the cell is
      None until ``poll()`` has taken the name. Empty strings on Windows;
    * ``perms``: "-rw-r--r--"; on Windows the letters of the attributes that
      are set, out of ``RHSATLCOE`` (read-only, hidden, system, archive,
      temporary, link or other reparse point, compressed, offline, encrypted);
    * ``links``: the number of hard links; None on Windows, where listing a
      directory does not tell it;
    * ``ctime``: when the entry was created on Windows and macOS, when it was
      last changed on Linux (the title of the column says which);
    * ``atime``: the last access, as exact as the file system keeps it.

    Every cell of an entry whose stat failed is None, every one of ``..`` "".

    Loading. The scan starts at once. ``count()`` is 1 (``..``) or 0 until
    the first page is in; a long scan then shows growing listings, each
    sorted, with a new ``epoch``. A later scan (``refresh()``, or a change
    seen by ``poll()``) keeps the old rows until it is complete. ``index_of``
    and ``find_prefix`` answer ``PENDING`` for what they do not find while a
    scan runs, ``names_matching`` until the first scan is complete.

    ``error`` is None or the exception that ended the last scan. The rows of
    an earlier complete scan stay then; when the first scan fails the listing
    is empty. It clears when a later scan succeeds.

    All methods belong to the UI thread.
    """

    #: Seconds between two looks at the directory's modification time (longer
    #: for a directory that takes long to read or to look at); None: none.
    #: ``poll`` starts each look in a thread and takes its answer later, so a
    #: file system that does not answer holds up nothing.
    check_every = 1.0

    _scandir = staticmethod(os.scandir)
    _clock = staticmethod(time.monotonic)

    def __init__(self, path, *, hidden=True, mask=None, dot_hidden=False, links=True,
                 gate=None):
        self.path = os.path.abspath(os.fsdecode(path))
        self.hidden = hidden
        self.mask = mask
        self.dot_hidden = dot_hidden
        self.links = links
        self.gate = gate
        self.gen = 0
        self.epoch = 0
        self.error = None
        self._parent = os.path.dirname(self.path) != self.path
        self._order = ("name", False, True, {})     # as ``_arrange`` takes it
        self._list = _Listing([], self._order, self._parent)
        self._complete = False          # a scan has succeeded: no partial listings
        self._scans = 0
        self._job = None
        self._again = False
        self._closed = False
        self._stamp = None              # the directory's mtime before the last scan
        self._look = None               # the look at the directory that runs
        self._next_check = 0.0
        self._recheck = None            # when to read once more, see ``_take``
        self._unnamed = set()           # (_Names, id) of the cells that wait for a name
        self._named = {}                # the names taken: (_Names, id) -> name
        self._start()

    # ---- the scan -----------------------------------------------------------
    def _start(self, quiet=False):
        """Scan in a thread. ``quiet``: nobody asked and nothing is known to
        have changed, so it shows only when it finds something new."""
        job = _Job(self.path, self._parent, self.hidden, self.mask, self.dot_hidden,
                   self._order, not self._complete, self._scandir, self.links, self.gate)
        self._stop()
        if quiet:
            job.quiet = self._list.entries
        self._job = job
        self._scans += 1
        self._recheck = None
        threading.Thread(target=_scan, args=(job,), daemon=True, name="dir-source").start()

    def _stop(self):
        if self._job is not None:
            self._job.cancel.set()
            self._job = None
        self._again = False

    def refresh(self):
        """Read the directory again. A scan that runs already is finished
        first and followed by another; it is dropped only when ``hidden``,
        ``mask``, ``dot_hidden`` or ``links`` changed since it began."""
        if self._closed:
            return
        job = self._job
        if job is not None and (job.hidden, job.mask, job.dot_hidden, job.links) == (
                self.hidden, self.mask, self.dot_hidden, self.links):
            self._again = True
        else:
            self._start()

    def close(self):
        """Stop a running scan and read the directory no more. The rows stay
        as they are. Waits for nothing."""
        self._closed = True
        self._stop()
        self._look = None

    def poll(self):
        """Take what the threads have ready; when no scan runs, have a look
        whether the directory changed and read it again if so (its
        modification time: entries that came, went or were renamed, not a
        file that grew). True when there is something new to draw. Never
        waits for the file system. The list follows by itself: its cursor
        stays on the same name, whether a draw or a key comes next."""
        got = self._take()
        named = [w for w in self._unnamed if w[1] in w[0].known]
        for w in named:
            self._unnamed.discard(w)
            self._named[w] = w[0].known[w[1]]
        if named:
            self.gen += 1
        return got or bool(named)

    def wait(self, seconds):
        """Take results as ``poll`` does until the listing is complete, for at
        most ``seconds``; True when nothing is loading any more. Then
        ``error`` tells whether the scan succeeded. After False the pages that
        came are in the rows, and ``poll`` takes the rest. ``poll`` does not
        report again what was taken here, so draw afterwards. A closed source
        loads nothing: True at once."""
        end = time.monotonic() + seconds
        while self.loading:
            try:
                got = self._job.results.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                break
            self._accept(got)
        return not self.loading

    def _take(self):
        """The part of ``poll`` that looks after the rows."""
        job = self._job
        if job is None:
            self._check()
            return False
        got = None
        while True:
            try:
                got = job.results.get_nowait()
            except queue.Empty:
                break
        return got is not None and self._accept(got)

    def _accept(self, got):
        """Make ``got``, a result of the scan that runs, the rows; is there
        something new to draw?"""
        job = self._job
        listing, done, error = got
        news = True
        if not done or error is None:
            news = not job.same
        elif self._complete:            # the rows of the last good scan stay
            listing = None
        else:
            listing = _Listing([], self._order, self._parent)
        if listing is not None and news:
            if not _same_order(listing.order, self._order):     # sorted anew since
                listing = listing.arranged(self._order)
            self._list = listing
            self.epoch += 1
        if done:
            news = news or self.error is not None
            self.error = error
            self._complete = self._complete or error is None
            again = self._again
            # A change in the same tick of the file system's clock as the last
            # one leaves the time as it is. When that is fresh, read once more
            # when the clock has moved on for certain, but not again for the same
            # time: a server's clock may be ahead of ours.
            fresh = job.fresh and (job.quiet is None or job.stamp != self._stamp)
            self._stamp = job.stamp
            self._job, self._again = None, False
            if again:
                self._start()
            elif self.check_every is not None:
                now = self._clock()
                self._next_check = now + max(self.check_every, 4 * job.seconds)
                self._recheck = now + _SETTLE if fresh and error is None else None
        if news:
            self.gen += 1
        return news

    def _check(self):
        """No scan runs: does the directory need one?"""
        if self._closed or self.check_every is None:
            return
        now = self._clock()
        look = self._look
        if look is not None:
            if not look.done:
                return                  # one at a time, however long it takes
            self._look = None
            self._next_check = now + max(self.check_every, 4 * look.seconds)
            if look.scans == self._scans and look.stamp != self._stamp:
                self._start()
        elif self._recheck is not None and now >= self._recheck:
            self._start(quiet=True)
        elif now >= self._next_check:
            self._look = _Look(self.path, self._scans, self.gate)
            threading.Thread(target=self._look.run, daemon=True, name="dir-source-look").start()

    # ---- the row source -----------------------------------------------------
    def count(self):
        return len(self._list.rows)

    def row(self, i):
        rows = self._list.rows
        return rows[i] if 0 <= i < len(rows) else None

    def rows(self, lo, hi):
        """``row(i)`` for lo <= i < hi, as a list; indices outside the
        listing are left out."""
        return self._list.rows[max(0, lo):max(0, hi)]

    def columns(self):
        """The extra columns, ``(key, title, width, kind, sort)`` each (see
        the class text)."""
        return _COLUMNS

    def cell(self, i, column):
        """The value of the extra column ``column`` in row ``i``, "" for a
        column that is not there."""
        lst = self._list
        if column not in _CELL or (lst.parent and i == 0):
            return ""
        i -= lst.parent
        if not 0 <= i < len(lst.ordered):
            return None
        e = lst.ordered[i]
        return None if e[3] is None else _CELL[column](self, e)

    def _name_of(self, names, num):
        if _WINDOWS:
            return ""
        if num is None:
            return None
        w = (names, num)
        name = self._named.get(w)
        if name is None and w not in self._unnamed:
            name = names.get(num)
            if name is None:
                self._unnamed.add(w)    # ``poll`` takes it, not a later call
            else:
                self._named[w] = name
        return name

    def sort_keys(self):
        """The keys ``sort`` takes."""
        return SORT_KEYS

    @property
    def loading(self):
        """True while the directory is being read (but not for a look on the
        off chance, which shows only when it finds something)."""
        return self._job is not None and (self._job.quiet is None or self._again)

    def sort(self, key, descending=False, dirs_first=True):
        """Put the rows in this order (see the class text) at once."""
        if key not in SORT_KEYS:
            raise ValueError("unknown sort key %r" % (key,))
        self._ask((key, bool(descending), bool(dirs_first), self._order[3]))

    def set_sizes(self, sizes):
        """What the app counted for rows without a size (folders): a dict
        name -> bytes, copied, in the place of the one before. The order
        "size" goes by it, at once; the rows and ``totals`` keep what they
        have. It stays over every scan."""
        if sizes != self._order[3]:
            self._ask(self._order[:3] + (dict(sizes),))

    def _ask(self, order):
        """Put the rows in ``order``."""
        self._order = order
        if self._job is not None:
            self._job.order = self._order
        if not _same_order(self._list.order, self._order):
            self._list = self._list.arranged(self._order)
            self.epoch += 1
            self.gen += 1

    def _unknown(self):
        """The answer for a row that is not there (yet)."""
        return PENDING if self.loading else None

    def index_of(self, name):
        i = self._list.index.get(name)
        return self._unknown() if i is None else i

    def find_prefix(self, prefix, start, forward=True):
        """Index of the nearest row whose name starts with ``prefix`` in any
        case, from row ``start`` itself on, wrapping (see the contract);
        never ``..``."""
        lows = self._list.lows
        n = len(lows)
        if n:
            q = prefix.lower()
            start = max(0, min(start, n - 1))
            if forward:
                order = (range(start, n), range(start))
            else:
                order = (range(start, -1, -1), range(n - 1, start, -1))
            for part in order:
                for i in part:
                    if lows[i].startswith(q) and (i or not self._parent):
                        return i
        return self._unknown()

    def names_matching(self, mask):
        """Names of the rows, directories included, that a Far mask selects;
        never ``..``. ``PENDING`` until a scan is complete."""
        pred = compile_mask(mask)
        if not self._complete and self._job is not None:
            return PENDING
        return [r[0] for r in self._list.rows if not r[4] & PARENT and pred(r[0])]

    def totals(self):
        """``(files, dirs, bytes)`` of the rows there are, without ``..``.
        Rows with ``DIR`` count as directories. Bytes are the sizes of the
        files, a link counting as itself and an unknown size as 0."""
        return self._list.totals

    @property
    def total_size(self):
        """The bytes of ``totals()``."""
        return self._list.totals[2]


# ---------------------------------------------------------------------------
# the cells of the extra columns
# ---------------------------------------------------------------------------
class _Names(object):
    """The names of users or groups by number, for the whole process. Each is
    looked up once, in a thread of its own; ``known`` only grows."""

    def __init__(self, lookup):
        self.lookup = lookup
        self.known = {}
        self.asked = set()

    def get(self, num):
        """The name, or None until it is known."""
        if num not in self.asked:
            self.asked.add(num)
            threading.Thread(target=self._find, args=(num,), daemon=True,
                             name="dir-source-names").start()
        return self.known.get(num)

    def _find(self, num):
        try:
            name = self.lookup(num)
        except Exception:               # no such user, no module: the number says it
            name = None
        self.known[num] = name or str(num)


def _user(num):
    import pwd
    return pwd.getpwuid(num).pw_name


def _group(num):
    import grp
    return grp.getgrgid(num).gr_name


_USERS, _GROUPS = _Names(_user), _Names(_group)


def _perms(src, e):
    if _WINDOWS:
        return "".join(c for bit, c in _ATTRIBUTES if (e[3][5] or 0) & bit)
    return stat.filemode(e[0][3])


#: column -> value for ``(source, entry)``
_CELL = {
    "owner": lambda src, e: src._name_of(_USERS, e[3][0]),
    "group": lambda src, e: src._name_of(_GROUPS, e[3][1]),
    "perms": _perms,
    "links": lambda src, e: e[3][2],
    "ctime": lambda src, e: e[3][3],
    "atime": lambda src, e: e[3][4],
}


# ---------------------------------------------------------------------------
# a sorted listing
# ---------------------------------------------------------------------------
class _Listing(object):
    """Entries in one order; never changed once built, so a thread can build
    it and another read it. An entry is ``(row, sort name, lower extension,
    extra)``: the sort name is the lower name, a NUL (no name holds one) and
    the name, so that one comparison of strings does for both; ``extra`` is
    None or ``(uid, gid, links, ctime, atime, Windows attributes)``.
    ``entries`` holds them in the order of the directory, ``named`` by name
    and ``ordered`` in that of the rows."""

    __slots__ = ("entries", "named", "ordered", "order", "parent", "rows", "lows", "index",
                 "totals")

    def __init__(self, entries, order, parent, base=None):
        self.entries, self.order, self.parent = entries, order, parent
        if base is None:
            self.named = sorted(entries, key=_SORT_NAME)
            self.totals = _totals(entries)
        else:                           # the same entries in another order
            self.named, self.totals = base.named, base.totals
        got = self.ordered = _arrange(entries, self.named, order)
        self.rows = [e[0] for e in got]
        self.lows = [e[1] for e in got]
        if parent:
            self.rows.insert(0, _PARENT_ROW)
            self.lows.insert(0, "..")
        self.index = {r[0]: i for i, r in enumerate(self.rows)}

    def arranged(self, order):
        return _Listing(self.entries, order, self.parent, self)


def _totals(entries):
    sizes = [e[0][1] or 0 for e in entries if not e[0][4] & DIR]
    return len(sizes), len(entries) - len(sizes), sum(sizes)


_SORT_NAME = operator.itemgetter(1)


def _of_extra(k):
    return lambda entries: [None if e[3] is None else e[3][k] for e in entries]


#: key -> the values it stands for, of a list of entries
_VALUE = {"size": lambda entries: [e[0][1] for e in entries],
          "mtime": lambda entries: [e[0][2] for e in entries],
          "ctime": _of_extra(3), "atime": _of_extra(4)}


def _same_order(a, b):
    """Do these two give the same rows? Counted sizes are for "size" only."""
    return a[:3] == b[:3] and (a[0] != "size" or a[3] == b[3])


def _arrange(entries, named, order):
    """``entries`` in ``order`` (``(key, descending, dirs_first, sizes)``, the
    last a dict: see ``LocalDirSource.set_sizes``): the one place that
    decides, see the row-source contract. ``named`` are the same ones by
    name: the sorts are stable, so ties stay in that order."""
    key, descending, dirs_first, sizes = order
    base = entries if key == "unsorted" else named
    if dirs_first:
        groups = ([e for e in base if e[0][4] & DIR], [e for e in base if not e[0][4] & DIR])
    else:
        groups = (base,)
    out = []
    for group in groups:
        if key == "ext":
            group = sorted(group, key=operator.itemgetter(2))
        elif key in _VALUE:
            values = _VALUE[key](group)
            if key == "size" and sizes:
                values = [sizes.get(e[0][0]) if v is None else v
                          for v, e in zip(values, group)]
            at = [i for i, v in enumerate(values) if v is not None]
            at.sort(key=values.__getitem__)         # no call of Python code per row
            if len(at) < len(group):
                at = [i for i, v in enumerate(values) if v is None] + at
            group = [group[i] for i in at]
        out += reversed(group) if descending else group
    return out


# ---------------------------------------------------------------------------
# the scan thread
# ---------------------------------------------------------------------------
class _Job(object):
    """One scan. The UI thread writes ``cancel`` and ``order``; the scan puts
    ``(listing, done, error)`` into ``results``. Every scan has a queue of its
    own, so nothing of a dropped one can arrive late."""

    def __init__(self, path, parent, hidden, mask, dot_hidden, order, partial, scandir,
                 links=True, gate=None):
        self.path, self.parent = path, parent
        self.hidden, self.mask, self.dot_hidden = hidden, mask, dot_hidden
        self.match = mask if mask is None or callable(mask) else compile_mask(mask)
        self.order = order
        self.partial = partial
        self.scandir = scandir
        self.links, self.gate = links, gate
        self.cancel = threading.Event()
        self.results = queue.Queue()
        self.stamp = None
        self.fresh = False              # is ``stamp`` younger than ``_SETTLE``?
        self.seconds = 0.0
        self.quiet = None               # the entries shown, for a scan nobody asked for
        self.same = False               # ... that found just these


class _Look(object):
    """One look at the modification time of a directory, in a thread."""

    def __init__(self, path, scans, gate=None):
        self.path, self.scans, self.gate = path, scans, gate
        self.stamp = None
        self.seconds = 0.0
        self.done = False

    def run(self):
        t0 = time.monotonic()
        # behind a closed gate it is None: the scan that follows says why
        self.stamp = _stamp(self.path) if self.gate is None or self.gate() else None
        self.seconds = time.monotonic() - t0
        self.done = True


def _stamp(path):
    """The directory's modification time, or None when it cannot be told."""
    try:
        return os.stat(path).st_mtime_ns
    except (OSError, ValueError):
        return None


def _scan(job):
    entries = []
    error = None
    clock = time.monotonic
    began = last = clock()
    shown, due, gap = 0, _FIRST_PAGE, _PAGE_SECONDS
    try:
        if job.gate is not None and not job.gate():
            raise NotFollowed(errno.EPERM, os.strerror(errno.EPERM), job.path)
        job.stamp = _stamp(job.path)    # before the scan: a change during it is seen later
        job.fresh = job.stamp is not None and time.time() - job.stamp / 1e9 < _SETTLE
        with job.scandir(job.path) as found:
            for item in found:
                if job.cancel.is_set():
                    return
                row, extra = _read(item, job.dot_hidden, job.links)
                if _wanted(row, job):
                    entries.append(_entry(row, extra))
                if job.partial and len(entries) > shown and (
                        len(entries) >= due or clock() - last >= gap):
                    # twice as many each time, so all the sorts together cost
                    # about as much as the last one
                    t0 = clock()
                    job.results.put((_Listing(entries[:], job.order, job.parent), False, None))
                    last = clock()
                    shown, due = len(entries), 2 * len(entries)
                    gap = max(_PAGE_SECONDS, 4 * (last - t0))
    except Exception as exc:            # whatever it was, the listing must end
        error = exc.with_traceback(None)
    if not job.cancel.is_set():
        job.same = job.quiet is not None and error is None and entries == job.quiet
        listing = None if job.same else _Listing(entries, job.order, job.parent)
        job.seconds = clock() - began
        job.results.put((listing, True, error))


def _wanted(row, job):
    if row[4] & HIDDEN and not job.hidden:
        return False
    return job.match is None or bool(row[4] & DIR) or job.match(row[0])


def _entry(row, extra):
    name = row[0]
    low = name.lower()
    dot = name.rfind(".")
    return row, low + "\0" + name, name[dot + 1:].lower() if dot > 0 else "", extra


def _extra(st):
    """What the extra columns need of a stat (see ``_Listing``); None for a
    value it does not have."""
    get = lambda name: getattr(st, name, None)      # noqa: E731
    born = get("st_birthtime_ns")                   # Windows, Python 3.12
    if born is None:
        born = get("st_birthtime")                  # macOS
        born = get("st_ctime_ns") if born is None else born * 1e9
    used = get("st_atime_ns")
    return (get("st_uid"), get("st_gid"), get("st_nlink") or None,
            None if born is None else born / 1e9, None if used is None else used / 1e9,
            get("st_file_attributes"))


def _is_link(st):
    """Is this the stat of a link itself? On Windows a junction is one too."""
    return stat.S_ISLNK(st.st_mode) or (
        _WINDOWS and getattr(st, "st_reparse_tag", 0) == _JUNCTION)


def _follows(links, path):
    """May the system be asked where the link ``path`` leads? ``links``: see
    ``LocalDirSource``."""
    if not callable(links):
        return bool(links)
    try:
        return bool(links(path))
    except Exception:                   # noqa: BLE001 - the caller's function
        return False


def _above(path):
    """``path`` and the folders above it, the outermost first, without the root."""
    out = []
    up = os.path.dirname(path)
    while up != path:
        out.append(path)
        path, up = up, os.path.dirname(up)
    out.reverse()
    return out


def _names(path):
    """The names on the way to ``path``, itself included: the full path of each,
    in the form that ``_may_ask`` compares."""
    return {os.path.normcase(at) for at in _above(path)}


def _may_ask(links, path, named=()):
    """May the system be asked about ``path``: is every link on the way there,
    ``path`` itself included, one that is followed? Looks at one name after the
    other, each as it is now, and stops at the first link that is not. The ones
    in ``named`` (see ``_names``) are not looked at: those are the user's own."""
    if links is True:
        return True
    try:
        for at in _above(path):
            if os.path.normcase(at) not in named and _is_link(os.lstat(at)) \
                    and not _follows(links, at):
                return False
    except (FileNotFoundError, NotADirectoryError, ValueError):
        pass                            # nothing there that could lead anywhere
    except OSError:
        return False
    return True


def _read(item, dot_hidden=False, links=True):
    """The row of a ``DirEntry`` and what ``_extra`` tells of it (see
    ``LocalDirSource``)."""
    name = item.name
    flags = 0
    hidden = (dot_hidden or not _WINDOWS) and name.startswith(".")
    try:
        st = item.stat(follow_symlinks=False)
    except OSError:
        # the kind of the entry often came with its name
        st = None
        link, isdir = _ask(item.is_symlink), _ask(item.is_dir, follow_symlinks=False)
    else:
        link, isdir = _is_link(st), stat.S_ISDIR(st.st_mode)
        if _WINDOWS:
            hidden = hidden or bool(st.st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
    if link:
        flags |= LINK
        isdir = False
        if _follows(links, item.path):
            try:
                isdir = stat.S_ISDIR(os.stat(item.path).st_mode)
            except OSError as exc:
                if (exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)
                        or getattr(exc, "winerror", None) == _CANT_RESOLVE):
                    flags |= BROKEN
    if isdir:
        flags |= DIR
    if hidden:
        flags |= HIDDEN
    if st is None:
        return (name, None, None, None, flags), None
    if not link and not isdir:
        if not stat.S_ISREG(st.st_mode):
            flags |= SPECIAL
        if name.lower().endswith(_WINDOWS_EXEC) if _WINDOWS else st.st_mode & 0o111:
            flags |= EXEC
    return ((name, None if isdir else st.st_size, st.st_mtime_ns / 1e9, st.st_mode, flags),
            _extra(st))


def _ask(test, **kw):
    try:
        return test(**kw)
    except OSError:
        return False
