"""The server's file-system service (F1): listings, stat, ranged reads,
atomic writes and watches for the file manager. Wire format: the FS_*
messages of ``conmux.proto`` (spec: ``apps/conmux/docs/protocol.md``, "File
system"); a client may send them only after HELLO/WELCOME agreed on
``CAP_FS``.

Threading. The loop thread never waits on the file system for a client:
every request that touches it (open a listing, stat, read, write, add a
watch, the stats of a listing, a sort over many entries) runs on a small
pool of worker threads (``Pool``: at most ``MAX_THREADS``, started when a
job is queued, ended once the queue stayed empty for ``IDLE_LINGER``, so an
idle server runs no thread). Results come back through a pipe the loop selects on, as in
``conmux.host`` and ``conmux.worker``; every structure of this module is
changed on the loop thread only. The loop thread does the cheap parts
itself: decoding, cutting a window of rows (at most ``MAX_WINDOW``),
merging a batch of stats (slice assignments), sending.

Order. A client's requests form one queue and run one at a time, so the
answers go out in the order the requests came; different clients run in
parallel. The stats of a listing are not part of that queue: after the
open is answered (names, types and the first order are in), batches of
``STAT_BATCH`` lstat calls go through the pool, ``STAT_INFLIGHT`` at a time
(so other clients' requests are served between two batches), each merged
on the loop thread and announced with FS_EVENT; when all are in, the order is
computed again if stats change it, and the listing is ``LS_DONE``.

GIL. A worker holds the GIL while it runs Python code; the interpreter
hands it over every switch interval, which this module lowers to
``SWITCH_INTERVAL`` while a worker thread lives (restored when the last
ends). One C call that runs long holds the GIL throughout, so a sort of
more than ``SINGLE_SORT_MAX`` entries is cut into runs of ``SORT_CHUNK``
merged in Python.

Listings are stored packed: the names joined in one ``bytes`` with an
``array('I')`` of offsets, ``array('B')`` types and row flags, sizes and
mtimes (ns) ``array('q')``, modes ``array('I')``, the current order
``array('I')``. A listing keeps the directory open (``dir_fd``) until its
stats are in, so a directory replaced while it is listed is still the one
statted. A client holds at most ``MAX_LISTINGS``; they go when it closes
them or disconnects.

Watches: inotify through ``ctypes`` (``inotify_init1``,
``inotify_add_watch``), its fd on the loop. Where inotify cannot be used
(no inotify, out of watches, a network or 9p file system whose changes it
does not see, or ``CONMUX_FS_WATCH=poll``) a watch is polled: one timer of
``POLL_INTERVAL`` (``CONMUX_FS_POLL_INTERVAL``) seconds, armed only while a
polled watch exists, stats the polled paths on a worker.

The service acts with the user's own rights, like the shells: there is no
path sandbox. Standard library only; imports no UI module.
"""
import bisect
import collections
import errno
import fnmatch
import heapq
import os
import re
import stat
import struct
import sys
import threading
from array import array

from conmux import proto

__all__ = ["FsService", "FsError", "Pool", "scan", "stat_batch", "build_order",
           "read_range", "stat_path", "write_begin", "write_data", "write_commit",
           "write_abort", "mounts", "display_name"]

#: worker threads at most (they exist only while there is work)
MAX_THREADS = 4
#: live listings, watches and open writes per client
MAX_LISTINGS = 16
MAX_WATCHES = 64
MAX_WRITES = 8
#: entries of one listing at most (beyond: error ``too-large``)
MAX_ENTRIES = 4000000
#: lstat calls per job of a listing's stat phase
STAT_BATCH = 1024
#: entries sorted by one C call (the GIL is held through it): a listing of
#: up to SINGLE_SORT_MAX entries in one sort (measured 5.6 ms for 20 000
#: names at load 16), larger ones in runs of SORT_CHUNK (about 1 ms each)
#: merged in Python
SINGLE_SORT_MAX = 20000
SORT_CHUNK = 4096
#: entries a worker handles in one C call elsewhere (encode, free, extend)
CHUNK = 4096
#: stat batches of one listing in flight at once (measured: 2 makes a warm
#: listing slower, the batches fight for the GIL; it would help a cold one)
STAT_INFLIGHT = 1
#: seconds a worker thread waits for the next job before it ends
IDLE_LINGER = 0.05
#: requests queued per client (and their bytes) before its socket is not read
MAX_QUEUE = 512
MAX_QUEUE_BYTES = 64 << 20
#: the next request of a client waits while this much output is queued to it
OUT_LIMIT = 4 << 20
#: watch events queued per client before they collapse into W_OVERFLOW
MAX_EVENTS = 1024
#: seconds between two checks of polled watches
POLL_INTERVAL = 2.0
#: the interpreter's switch interval while a worker thread lives (None: keep)
SWITCH_INTERVAL = 0.0001
#: file systems where inotify does not see changes made elsewhere: polled
REMOTE_FS = frozenset(("9p", "drvfs", "nfs", "nfs4", "cifs", "smb3", "smbfs",
                       "fuse.sshfs", "sshfs", "afs", "ceph", "glusterfs", "davfs",
                       "fuse.rclone", "virtiofs"))

_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_NOCTTY = getattr(os, "O_NOCTTY", 0)
_O_PATH = getattr(os, "O_PATH", 0)

# inotify (linux/inotify.h)
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_UNMOUNT = 0x00002000
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ISDIR = 0x40000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000
WATCH_MASK = (IN_MODIFY | IN_ATTRIB | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE
              | IN_DELETE_SELF | IN_MOVE_SELF)
_IN_EVENT = struct.Struct("iIII")
_IN_MAP = ((IN_CREATE, proto.W_CREATE), (IN_DELETE, proto.W_DELETE),
           (IN_MODIFY, proto.W_MODIFY), (IN_MOVED_FROM, proto.W_MOVED_FROM),
           (IN_MOVED_TO, proto.W_MOVED_TO), (IN_ATTRIB, proto.W_ATTRIB),
           (IN_DELETE_SELF | IN_MOVE_SELF | IN_UNMOUNT, proto.W_GONE),
           (IN_ISDIR, proto.W_ISDIR))

_TYPE_NAMES = ("unknown", "file", "dir", "link", "fifo", "socket", "char", "block")
_ERRNO_CODES = {
    errno.ENOENT: "not-found", errno.EACCES: "permission", errno.EPERM: "permission",
    errno.ELOOP: "loop", errno.ENAMETOOLONG: "name-too-long", errno.ENOTDIR: "not-dir",
    errno.EISDIR: "is-dir", errno.EEXIST: "exists", errno.ENOSPC: "no-space",
    errno.EROFS: "read-only-fs", errno.EXDEV: "cross-device", errno.EBUSY: "busy",
    errno.EMFILE: "too-many", errno.ENFILE: "too-many",
}
_NEW, _RUNNING, _DONE = 0, 1, 2


class FsError(Exception):
    """A request failed for a reason of its own (not an OSError): ``code``
    is the FS_RESULT error code; ``extra`` goes into the result."""

    def __init__(self, code, message, **extra):
        Exception.__init__(self, message)
        self.code = code
        self.message = message
        self.extra = extra


def display_name(name):
    """A file name (bytes) as text to show; undecodable bytes as ``\\xNN``."""
    return proto.fs_display(name)


def error_result(exc):
    """The FS_RESULT error dict of an exception."""
    if isinstance(exc, FsError):
        d = {"error": exc.code, "message": exc.message}
        d.update(exc.extra)
        return d
    if isinstance(exc, OSError) and exc.errno is not None:
        return {"error": _ERRNO_CODES.get(exc.errno, "failed"), "errno": exc.errno,
                "message": exc.strerror or str(exc)}
    return {"error": "failed", "message": "internal error: %s" % (exc,)}


_IFMT_TYPE = {stat.S_IFREG: proto.T_FILE, stat.S_IFDIR: proto.T_DIR, stat.S_IFLNK: proto.T_LINK,
              stat.S_IFIFO: proto.T_FIFO, stat.S_IFSOCK: proto.T_SOCK, stat.S_IFCHR: proto.T_CHR,
              stat.S_IFBLK: proto.T_BLK}


def _etype(mode):
    if stat.S_ISREG(mode):
        return proto.T_FILE
    if stat.S_ISDIR(mode):
        return proto.T_DIR
    if stat.S_ISLNK(mode):
        return proto.T_LINK
    if stat.S_ISFIFO(mode):
        return proto.T_FIFO
    if stat.S_ISSOCK(mode):
        return proto.T_SOCK
    if stat.S_ISCHR(mode):
        return proto.T_CHR
    if stat.S_ISBLK(mode):
        return proto.T_BLK
    return proto.T_UNKNOWN


# ---- the worker pool -------------------------------------------------------------

class Pool(object):
    """Worker threads for blocking work. ``submit(fn, args, cb)`` queues
    ``fn(*args)``; ``cb(result, exc)`` runs on the loop thread afterwards.
    A thread starts when a job waits and fewer than ``max_threads`` run,
    and ends when the queue stayed empty for ``IDLE_LINGER`` seconds after
    its last job (one timed wait, not a poll). Only the loop thread
    submits."""

    def __init__(self, loop, max_threads=MAX_THREADS, on_error=None):
        self.loop = loop
        self.max_threads = max_threads
        self.on_error = on_error
        self._cv = threading.Condition(threading.Lock())
        self._jobs = collections.deque()
        self._done = collections.deque()
        self.threads = 0                # alive (loop thread reads it without the lock: a hint)
        self.busy = 0
        self.started = 0                # threads started so far (tests, stats)
        self.jobs = 0                   # jobs finished
        self._r = self._w = -1
        self._saved_switch = None
        self._stop = False

    def submit(self, fn, args, cb):
        if self._stop:
            return False
        if self._r < 0:
            r, w = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w, False)
            self._r, self._w = r, w
            self.loop.add_reader(r, self._drain)
        start = False
        with self._cv:
            self._jobs.append((fn, args, cb))
            self._cv.notify()               # a lingering thread takes it
            if self.threads < self.max_threads and self.threads - self.busy < len(self._jobs):
                if self.threads == 0 and SWITCH_INTERVAL is not None:
                    self._saved_switch = sys.getswitchinterval()
                    sys.setswitchinterval(min(SWITCH_INTERVAL, self._saved_switch))
                self.threads += 1
                self.started += 1
                start = True
        if start:
            threading.Thread(target=self._run, name="conmux-fs", daemon=True).start()
        return True

    def _run(self):
        cv = self._cv
        jobs = self._jobs
        while True:
            with cv:
                if not jobs and not self._stop:
                    # one wait for more work of the same burst (no thread
                    # start per job), then the thread ends
                    cv.wait(IDLE_LINGER)
                if not jobs or self._stop:
                    self.threads -= 1
                    if self.threads == 0 and self._saved_switch is not None:
                        sys.setswitchinterval(self._saved_switch)
                        self._saved_switch = None
                    cv.notify_all()
                    return
                fn, args, cb = jobs.popleft()
                self.busy += 1
            res = exc = None
            try:
                res = fn(*args)
            except BaseException as e:  # noqa: BLE001 - handed to the loop thread
                exc = e
            with cv:
                self.busy -= 1
                self.jobs += 1
                self._done.append((cb, res, exc))
            try:
                os.write(self._w, b"x")
            except OSError:
                pass                    # a wake byte is pending already (or closed)

    def _drain(self):
        try:
            while os.read(self._r, 4096):
                pass
        except (BlockingIOError, InterruptedError):
            pass
        self.run_done()

    def run_done(self):
        done = self._done
        while done:
            cb, res, exc = done.popleft()
            try:
                cb(res, exc)
            except Exception as e:  # noqa: BLE001 - one bad callback must not stop the rest
                if self.on_error is not None:
                    self.on_error(cb, e)

    @property
    def queued(self):
        return len(self._jobs)

    def close(self, timeout=5.0):
        """Drop queued jobs, wait for the running ones, run their callbacks."""
        with self._cv:
            self._stop = True
            self._jobs.clear()
            self._cv.wait_for(lambda: self.threads == 0, timeout)
        self.run_done()
        if self._r >= 0:
            self.loop.remove(self._r)
            os.close(self._r)
            os.close(self._w)
            self._r = self._w = -1


# ---- work done on the worker threads ---------------------------------------------
# These functions take and return plain data and touch no structure of the
# service, so they can be tested without a server.

class Scan(object):
    """The names phase of a listing (returned by ``scan``)."""
    __slots__ = ("dfd", "names", "offs", "types", "flags", "sizes", "mtimes", "modes", "n",
                 "order", "dir_ino", "dir_dev")


def _drop(lst):
    """Empty a big list piecewise: freeing 200 000 objects in one C call
    would hold the GIL for milliseconds."""
    while lst:
        del lst[-CHUNK:]


def scan(path, sort=proto.SORT_NAME, lflags=0, mask=""):
    """Open the directory ``path``, read its names and types (``d_type``, no
    stat), compute the first order. The returned ``Scan`` holds the open
    directory fd (``dfd``) for the stats; the caller closes it. Names are
    encoded ``CHUNK`` at a time (no C call over all of them)."""
    dfd = os.open(path, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
    try:
        st = os.fstat(dfd)
        names = bytearray()
        offs = array("I", [0])
        types = bytearray()
        chunk = []
        t_dir, t_file, t_link, t_unk = proto.T_DIR, proto.T_FILE, proto.T_LINK, proto.T_UNKNOWN
        add, addt, addo = chunk.append, types.append, offs.append
        fsencode = os.fsencode

        def flush():
            blob = fsencode("\0".join(chunk))  # names hold no NUL
            end = len(names)
            for part in blob.split(b"\0"):
                end += len(part)
                addo(end)
            names.extend(blob.replace(b"\0", b""))
            del chunk[:]
        with os.scandir(dfd) as it:          # an fd: names come as str, surrogateescape
            for e in it:
                add(e.name)
                if e.is_file(follow_symlinks=False):
                    addt(t_file)
                elif e.is_dir(follow_symlinks=False):
                    addt(t_dir)
                elif e.is_symlink():
                    addt(t_link)
                else:
                    addt(t_unk)             # fifo, socket, device: known after the stat
                if len(chunk) >= CHUNK:
                    flush()
                    if len(types) > MAX_ENTRIES:
                        raise FsError("too-large", "more than %d entries" % MAX_ENTRIES)
        if chunk:
            flush()
        n = len(types)
        s = Scan()
        s.dfd = dfd
        s.names = bytes(names)
        del names
        s.offs = offs
        s.types = array("B", types)
        s.flags = array("B", bytes([proto.RF_NOSTAT]) * n)
        s.sizes = array("q", bytes(8 * n))
        s.mtimes = array("q", bytes(8 * n))
        s.modes = array("I", bytes(4 * n))
        s.n = n
        s.dir_ino, s.dir_dev = st.st_ino, st.st_dev
        s.order = build_order(s.names, offs, s.types, s.flags, None, None, n, sort, lflags, mask)
        return s
    except BaseException:
        os.close(dfd)
        raise


class StatBatch(object):
    __slots__ = ("lo", "hi", "types", "flags", "sizes", "mtimes", "modes", "reorder", "gone")


def stat_batch(dfd, names, offs, lo, hi, types=None):
    """lstat entries ``lo:hi`` relative to the directory fd ``dfd``; a
    symbolic link is also followed (link to a directory, broken link or
    loop). ``types`` (the scan's) tells which entries changed type."""
    n = hi - lo
    b = StatBatch()
    b.lo, b.hi = lo, hi
    b.types = array("B", bytes(n))
    b.flags = array("B", bytes(n))
    b.sizes = array("q", bytes(8 * n))
    b.mtimes = array("q", bytes(8 * n))
    b.modes = array("I", bytes(4 * n))
    b.reorder = False
    b.gone = 0
    lstat = os.stat
    ifmt = _IFMT_TYPE.get
    t_link, t_dir, t_unk = proto.T_LINK, proto.T_DIR, proto.T_UNKNOWN
    btypes, bflags, bsizes, bmtimes, bmodes = b.types, b.flags, b.sizes, b.mtimes, b.modes
    for k in range(n):
        i = lo + k
        nm = names[offs[i]:offs[i + 1]]
        try:
            st = lstat(nm, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            bflags[k] = proto.RF_GONE
            btypes[k] = types[i] if types is not None else t_unk
            b.gone += 1
            b.reorder = True
            continue
        except OSError:
            bflags[k] = proto.RF_ERROR
            btypes[k] = types[i] if types is not None else t_unk
            continue
        mode = st.st_mode
        t = ifmt(mode & 0o170000, t_unk)
        if t == t_link:
            try:
                if stat.S_ISDIR(lstat(nm, dir_fd=dfd).st_mode):
                    bflags[k] = proto.RF_LINKDIR
                    b.reorder = True
            except OSError:                 # dangling, loop, no permission
                bflags[k] = proto.RF_BROKEN
        if types is not None and types[i] != t and (t == t_dir or types[i] == t_dir):
            b.reorder = True                # d_type was unknown or wrong: dirs-first moves it
        btypes[k] = t
        bmodes[k] = mode
        bsizes[k] = st.st_size
        bmtimes[k] = st.st_mtime_ns
    return b


def _mask_matcher(mask, case):
    """A predicate over a decoded name for a Far-style mask: globs separated
    by ``,`` or ``;``, an optional ``|`` followed by exclusions."""
    mask = mask.strip()
    if not mask:
        return None
    inc, _, exc = mask.partition("|")

    def rx(part):
        pats = [p.strip() for p in re.split(r"[,;]", part) if p.strip()]
        if not pats:
            return None
        return re.compile("|".join(fnmatch.translate(p) for p in pats),
                          0 if case else re.IGNORECASE)
    ri, re_ = rx(inc), rx(exc)
    if ri is None and re_ is None:
        return None

    def match(name):
        if ri is not None and not ri.match(name):
            return False
        return re_ is None or not re_.match(name)
    return match


def _sorted_positions(keys):
    """Positions 0..len(keys)-1 ordered by ``keys`` (stable). Up to
    ``SINGLE_SORT_MAX`` keys one C sort (it holds the GIL: about 6 ms for
    20 000 names); above, runs of ``SORT_CHUNK`` sorted in C and merged in
    Python, so no single call holds the GIL long."""
    n = len(keys)
    get = keys.__getitem__
    if n <= SINGLE_SORT_MAX:
        return sorted(range(n), key=get)
    runs = [sorted(range(lo, min(n, lo + SORT_CHUNK)), key=get) for lo in range(0, n, SORT_CHUNK)]
    out = list(heapq.merge(*runs, key=get))
    for r in runs:
        _drop(r)
    return out


def build_order(names, offs, types, flags, sizes, mtimes, n, sort, lflags, mask):
    """The view of a listing: indices of the entries that pass the filters
    (hidden names, the mask; directories always pass the mask; vanished
    entries never), directories first unless ``LF_MIXED``, sorted by
    ``sort``; equal keys keep the directory's order. ``sizes``/``mtimes``
    None: by name (the stats are not in)."""
    case = bool(lflags & proto.LF_CASE)
    hide = bool(lflags & proto.LF_HIDE_DOT)
    match = _mask_matcher(mask, case)
    t_dir = proto.T_DIR
    linkdir = proto.RF_LINKDIR
    gone = proto.RF_GONE
    if hide or match is not None or any(f & gone for f in flags):
        fsdecode = os.fsdecode
        keep = []
        for i in range(n):
            f = flags[i]
            if f & gone:
                continue
            a = offs[i]
            if hide and names[a:a + 1] == b".":
                continue
            if (match is not None and not (types[i] == t_dir or f & linkdir)
                    and not match(fsdecode(names[a:offs[i + 1]]))):
                continue
            keep.append(i)
    else:
        keep = range(n)
    if lflags & proto.LF_MIXED:
        groups = (keep,)
    else:
        dirs = [i for i in keep if types[i] == t_dir or flags[i] & linkdir]
        if dirs:
            files = [i for i in keep if not (types[i] == t_dir or flags[i] & linkdir)]
            groups = (dirs, files)
        else:
            groups = (keep,)
    if sort in (proto.SORT_SIZE, proto.SORT_TIME) and sizes is None:
        sort = proto.SORT_NAME
    out = array("I")
    for group in groups:
        if not group:
            continue
        if sort == proto.SORT_UNSORTED:
            order = group                       # a range or our own list
        else:
            keys = _keys(group, names, offs, sizes, mtimes, sort, case)
            pos = _sorted_positions(keys)
            _drop(keys)
            if isinstance(group, range):
                order = pos                     # positions are the indices
            else:
                order = [group[p] for p in pos]
                _drop(pos)
        if lflags & proto.LF_REVERSE:
            if isinstance(order, range):
                order = order[::-1]
            else:
                order.reverse()                 # pointer swaps, no allocation
        for lo in range(0, len(order), CHUNK):
            out.extend(order[lo:lo + CHUNK])    # range slices stay ranges
        if isinstance(order, list):
            _drop(order)
        if isinstance(group, list):
            _drop(group)
    if isinstance(keep, list):
        _drop(keep)
    return out


def _keys(group, names, offs, sizes, mtimes, sort, case):
    if case:
        nk = [names[offs[i]:offs[i + 1]] for i in group]
    else:                                   # per name: no C call over the whole blob
        nk = [names[offs[i]:offs[i + 1]].lower() for i in group]
    if sort == proto.SORT_NAME:
        return nk
    if sort == proto.SORT_EXT:
        out = []
        for k in nk:
            dot = k.rfind(b".")
            out.append((k[dot + 1:] if dot > 0 else b"", k))
        return out
    vals = sizes if sort == proto.SORT_SIZE else mtimes
    return [(-vals[i], k) for i, k in zip(group, nk)]


def find_name(names, offs, order, name):
    """Position of the entry called ``name`` (bytes) in ``order``, or None
    (no such entry, or one the filters leave out). Candidates come from
    ``bytes.find`` over the joined names, checked against the entry
    boundaries; one ``array.index`` gives the position (F3, LS_FIND)."""
    ln = len(name)
    last = len(offs) - 1
    start = 0
    while True:
        j = names.find(name, start)
        if j < 0:
            return None
        i = bisect.bisect_left(offs, j)
        if i < last and offs[i] == j and offs[i + 1] - j == ln:
            break
        start = j + 1
    try:
        return order.index(i)
    except ValueError:
        return None


def find_prefix(names, offs, order, start, backward, prefix, case):
    """The first position at or after ``start`` (before it when
    ``backward``), wrapping, whose name starts with ``prefix`` (a str;
    compared as bytes, ASCII case folded unless ``case``), or None
    (F3, LS_PREFIX: quick search)."""
    n = len(order)
    if not n:
        return None
    q = os.fsencode(prefix)
    if not case:
        q = q.lower()
    lq = len(q)
    start = max(0, min(start, n - 1))
    step = -1 if backward else 1
    for k in range(n):
        pos = (start + k * step) % n
        a = offs[order[pos]]
        head = names[a:a + lq]
        if (head if case else head.lower()) == q:
            return pos
    return None


def names_matching(names, offs, types, flags, order, mask, case, files_only, limit):
    """``(names, truncated)``: the decoded names of the entries of ``order``
    that the Far mask selects (``*.*`` is every name), at most ``limit``
    (F3, LS_NAMES: select by mask)."""
    parts = [("*" if q.strip() == "*.*" else q) for q in re.split(r"([,;|])", mask)]
    match = _mask_matcher("".join(parts), case)
    fsdecode = os.fsdecode
    t_dir, linkdir = proto.T_DIR, proto.RF_LINKDIR
    out = []
    for i in order:
        if files_only and (types[i] == t_dir or flags[i] & linkdir):
            continue
        nm = fsdecode(names[offs[i]:offs[i + 1]])
        if match is None or match(nm):
            if len(out) >= limit:
                return out, True
            out.append(nm)
    return out, False


def make_dir(path, mode):
    """F3: create the directory ``path`` (F7 of the panels)."""
    os.mkdir(path, mode)
    return {"path": os.fsdecode(path)}


def read_range(path, offset, length):
    """``(size, mtime_ns, offset, data)``: at most ``FS_READ_MAX`` bytes of
    the regular file ``path`` from ``offset``. Anything that is not a
    regular file is refused before it is opened for reading (a FIFO or a
    device is never opened: no hang, no side effect)."""
    length = min(length, proto.FS_READ_MAX)
    if _O_PATH:
        pfd = os.open(path, _O_PATH | _O_CLOEXEC)
        try:
            st = os.fstat(pfd)
            if not stat.S_ISREG(st.st_mode):
                raise FsError("not-regular", "not a regular file (%s)" % _TYPE_NAMES[_etype(st.st_mode)])
            # reopen the very inode that was checked (no race with a swap)
            fd = os.open("/proc/self/fd/%d" % pfd, os.O_RDONLY | _O_CLOEXEC | _O_NOCTTY | _O_NONBLOCK)
        finally:
            os.close(pfd)
    else:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise FsError("not-regular", "not a regular file (%s)" % _TYPE_NAMES[_etype(st.st_mode)])
        fd = os.open(path, os.O_RDONLY | _O_CLOEXEC | _O_NOCTTY | _O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FsError("not-regular", "not a regular file")
        parts = []
        got = 0
        while got < length:
            b = os.pread(fd, length - got, offset + got)
            if not b:
                break
            parts.append(b)
            got += len(b)
        data = parts[0] if len(parts) == 1 else b"".join(parts)
        return st.st_size, st.st_mtime_ns, offset, data
    finally:
        os.close(fd)


def _st_dict(st):
    return {"type": _TYPE_NAMES[_etype(st.st_mode)], "mode": st.st_mode, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "atime_ns": st.st_atime_ns, "ctime_ns": st.st_ctime_ns,
            "uid": st.st_uid, "gid": st.st_gid, "nlink": st.st_nlink, "ino": st.st_ino,
            "dev": st.st_dev, "rdev": st.st_rdev}


def _unescape_mount(field):
    return re.sub(rb"\\([0-7]{3})", lambda m: bytes((int(m.group(1), 8) & 0xFF,)), field)


def mounts(path="/proc/self/mounts"):
    """``[(device, mount point, fs type, options)]`` as bytes, the octal
    escapes of the kernel (``\\040`` ...) decoded."""
    out = []
    with open(path, "rb") as f:
        for line in f.read().split(b"\n"):
            parts = line.split(b" ")
            if len(parts) < 4:
                continue
            out.append(tuple(_unescape_mount(p) for p in parts[:4]))
    return out


def fs_type(path):
    """The file system type (str) of the mount ``path`` lies on, or ''."""
    try:
        real = os.path.realpath(path)
        best, kind = b"", ""
        for _dev, mp, typ, _opt in mounts():
            if (real == mp or real.startswith(mp.rstrip(b"/") + b"/")) and len(mp) >= len(best):
                best, kind = mp, os.fsdecode(typ)
        return kind
    except OSError:
        return ""


def mount_of(path):
    """``{"mount_dir", "fstype", "device"}`` of the mount ``path`` lies on
    (empty strings where the mount table cannot be read)."""
    out = {"mount_dir": "", "fstype": "", "device": ""}
    try:
        real = os.path.realpath(path)
        best = -1
        for dev, mp, typ, _opt in mounts():
            if (real == mp or real.startswith(mp.rstrip(b"/") + b"/")) and len(mp) >= best:
                best = len(mp)
                out = {"mount_dir": os.fsdecode(mp), "fstype": os.fsdecode(typ),
                       "device": os.fsdecode(dev)}
    except OSError:
        pass
    return out


def stat_path(kind, path):
    """The FS_RESULT of an FS_STAT."""
    if kind == proto.ST_MOUNTS:
        return {"mounts": [{"device": os.fsdecode(d), "dir": os.fsdecode(m), "type": os.fsdecode(t),
                            "options": os.fsdecode(o)} for d, m, t, o in mounts()]}
    if kind == proto.ST_STATVFS:
        v = os.statvfs(path)
        fr = v.f_frsize or v.f_bsize
        mount = mount_of(path)
        return dict(mount, **{"bsize": v.f_bsize, "frsize": fr, "blocks": v.f_blocks, "bfree": v.f_bfree,
                "bavail": v.f_bavail, "files": v.f_files, "ffree": v.f_ffree,
                "total": v.f_blocks * fr, "free": v.f_bfree * fr, "avail": v.f_bavail * fr,
                "readonly": bool(v.f_flag & getattr(os, "ST_RDONLY", 1)),
                "namemax": v.f_namemax})
    st = os.stat(path, follow_symlinks=kind == proto.ST_STAT)
    d = _st_dict(st)
    if stat.S_ISLNK(st.st_mode):
        d["target"] = os.fsdecode(os.readlink(path))
        try:
            d["target_type"] = _TYPE_NAMES[_etype(os.stat(path).st_mode)]
        except OSError as e:
            d["target_type"] = "broken"
            d["target_error"] = error_result(e)["error"]
    return d


class Write(object):
    """An atomic write in progress: a temporary file next to the target."""
    __slots__ = ("handle", "fd", "tmp", "target", "mode", "uid", "gid", "size", "mtime_ns",
                 "flags", "written", "existed")


def _changed(st, size, mtime_ns):
    """True when the file is not what the client read (``size``/``mtime_ns``
    -1: not checked; a file that is gone has changed when it was read)."""
    if size < 0 and mtime_ns < 0:
        return False
    if st is None:
        return True
    return (size >= 0 and st.st_size != size) or (mtime_ns >= 0 and st.st_mtime_ns != mtime_ns)


def _target_stat(path):
    """``(target path, stat or None)``: a symbolic link is written through
    (its target is replaced, the link stays)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return path, None
    if stat.S_ISLNK(st.st_mode):
        path = os.path.realpath(path)
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return path, None
    return path, st


def write_begin(handle, path, flags, mode, size, mtime_ns, data, umask):
    """Check the target and start a temporary file in its directory
    (0600 until the commit sets the final mode); write ``data``."""
    target, st = _target_stat(path)
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise FsError("not-regular", "not a regular file (%s)" % _TYPE_NAMES[_etype(st.st_mode)])
    if flags & proto.WF_EXCL and st is not None:
        raise FsError("exists", "the file exists")
    if not flags & proto.WF_FORCE and _changed(st, size, mtime_ns):
        raise _changed_error(st)
    w = Write()
    w.handle = handle
    w.target = target
    w.flags = flags
    w.size, w.mtime_ns = size, mtime_ns
    w.existed = st is not None
    if mode:
        w.mode = mode
    elif st is not None:
        w.mode = stat.S_IMODE(st.st_mode)
    else:
        w.mode = 0o666 & ~umask
    w.uid = st.st_uid if st is not None else -1
    w.gid = st.st_gid if st is not None else -1
    d = os.path.dirname(target)
    w.tmp = os.path.join(d, b".conmux-%s.tmp" % os.urandom(8).hex().encode())
    w.fd = os.open(w.tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC, 0o600)
    w.written = 0
    try:
        write_data(w, data)
    except BaseException:
        write_abort(w)
        raise
    return w


def _changed_error(st):
    if st is None:
        return FsError("changed", "the file was deleted since it was read", size=-1, mtime_ns=-1)
    return FsError("changed", "the file changed since it was read",
                   size=st.st_size, mtime_ns=st.st_mtime_ns)


def write_data(w, data):
    mv = memoryview(data)
    while mv:
        k = os.write(w.fd, mv)
        mv = mv[k:]
        w.written += k
    return w.written


#: the rename of a commit (tests replace it to fail between write and rename)
_rename = os.rename


def write_commit(w):
    """fsync the temporary file, give it the final mode (and owner where
    allowed), check once more that the target did not change, rename it
    over the target, fsync the directory. On any failure the temporary file
    is removed and the target is left as it was."""
    try:
        os.fsync(w.fd)
        os.fchmod(w.fd, w.mode)
        if w.uid >= 0 and (w.uid != os.getuid() or w.gid != os.getgid()):
            try:
                os.fchown(w.fd, w.uid, w.gid)
            except OSError:
                pass                        # not ours to give away: keep the user's
        os.close(w.fd)
        w.fd = -1
        if not w.flags & proto.WF_FORCE:
            _t, st = _target_stat(w.target)
            if _changed(st, w.size, w.mtime_ns):
                raise _changed_error(st)
        if w.flags & proto.WF_EXCL:
            try:
                os.link(w.tmp, w.target)    # fails if the name exists by now
            except FileExistsError:
                raise FsError("exists", "the file exists") from None
            except OSError:                 # no hard links here: check, then rename
                if os.path.lexists(w.target):
                    raise FsError("exists", "the file exists") from None
                _rename(w.tmp, w.target)
            else:
                os.unlink(w.tmp)
        else:
            _rename(w.tmp, w.target)
    except BaseException:
        write_abort(w)
        raise
    w.tmp = None
    d = os.path.dirname(w.target)
    try:
        dfd = os.open(d or b".", os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass                                # a file system without directory fsync
    st = os.stat(w.target)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "written": w.written}


def write_abort(w):
    if w.fd >= 0:
        try:
            os.close(w.fd)
        except OSError:
            pass
        w.fd = -1
    if w.tmp is not None:
        try:
            os.unlink(w.tmp)
        except OSError:
            pass
        w.tmp = None


def _watch_key(st):
    return (st.st_ino, st.st_dev, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def poll_stat(paths):
    """The keys of ``paths`` for the polled watches (None: gone)."""
    out = []
    for p in paths:
        try:
            out.append(_watch_key(os.stat(p)))
        except OSError:
            out.append(None)
    return out


def umask():
    """The process umask without changing it (``/proc/self/status``)."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError):
        pass
    m = os.umask(0o022)                     # old kernels; at start-up, before any thread
    os.umask(m)
    return m


# ---- inotify ---------------------------------------------------------------------

class Inotify(object):
    """inotify through ctypes. ``add`` may run on a worker thread (the call
    releases the GIL); ``read`` and ``rm`` run on the loop thread."""

    def __init__(self):
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        self._ct = ctypes
        self._init = libc.inotify_init1
        self._init.argtypes = [ctypes.c_int]
        self._init.restype = ctypes.c_int
        self._add = libc.inotify_add_watch
        self._add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self._add.restype = ctypes.c_int
        self._rm = libc.inotify_rm_watch
        self._rm.argtypes = [ctypes.c_int, ctypes.c_int]
        self._rm.restype = ctypes.c_int
        fd = self._init(IN_NONBLOCK | IN_CLOEXEC)
        if fd < 0:
            e = ctypes.get_errno()
            raise OSError(e, os.strerror(e))
        self.fd = fd

    def add(self, path):
        wd = self._add(self.fd, path, WATCH_MASK)
        if wd < 0:
            e = self._ct.get_errno()
            raise OSError(e, os.strerror(e), os.fsdecode(path))
        return wd

    def rm(self, wd):
        self._rm(self.fd, wd)

    def read(self):
        """``[(wd, mask, cookie, name bytes)]`` of what is queued."""
        out = []
        size = _IN_EVENT.size
        while True:
            try:
                buf = os.read(self.fd, 65536)
            except (BlockingIOError, InterruptedError):
                return out
            if not buf:
                return out
            p = 0
            while p + size <= len(buf):
                wd, mask, cookie, n = _IN_EVENT.unpack_from(buf, p)
                name = buf[p + size:p + size + n].rstrip(b"\0")
                out.append((wd, mask, cookie, name))
                p += size + n

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class WatchPrep(object):
    __slots__ = ("wd", "key", "mode")

    def __init__(self, wd, key, mode):
        self.wd, self.key, self.mode = wd, key, mode


def watch_prepare(ino, path, poll):
    """Worker side of FS_WATCH add: a ``WatchPrep`` (``wd`` -1 when polled).
    A path on a file system in ``REMOTE_FS``, a missing inotify or a full
    watch table give a polled watch."""
    key = _watch_key(os.stat(path))
    if ino is None or poll or fs_type(path) in REMOTE_FS:
        return WatchPrep(-1, key, "poll")
    try:
        return WatchPrep(ino.add(path), key, "inotify")
    except OSError as e:
        if e.errno in (errno.ENOSPC, errno.ENOMEM, errno.EMFILE):
            return WatchPrep(-1, key, "poll")
        raise


# ---- the service (loop thread) ---------------------------------------------------

class _Req(object):
    __slots__ = ("mtype", "req", "op", "params", "size", "state", "out")

    def __init__(self, mtype, req, op, params, size):
        self.mtype = mtype
        self.req = req
        self.op = op
        self.params = params
        self.size = size
        self.state = _NEW
        self.out = None


class Listing(object):
    __slots__ = ("id", "fc", "path", "dfd", "names", "offs", "types", "flags", "sizes",
                 "mtimes", "modes", "n", "statted", "order", "version", "sort", "lflags",
                 "mask", "state", "job", "next_lo", "closed", "sort_gen", "reorder", "gone")

    def nbytes(self):
        """Bytes the packed listing holds (objects as allocated)."""
        return sum(sys.getsizeof(a) for a in (self.names, self.offs, self.types, self.flags,
                                               self.sizes, self.mtimes, self.modes, self.order))


class _Watch(object):
    __slots__ = ("id", "fc", "path", "wd", "mode", "key")


class _FsClient(object):
    def __init__(self, c):
        self.c = c
        self.q = collections.deque()
        self.qbytes = 0
        self.running = None
        self.listings = {}
        self.next_lid = 1
        self.writes = {}
        self.watches = {}
        self.next_wid = 1
        self.events = collections.deque()
        self.overflow = set()
        self.due = set()                    # listings whose event waits for the socket
        self.dead = False
        self.paused = False


class FsService(object):
    """The FS_* messages of one server (``core.Server`` creates it)."""

    def __init__(self, srv):
        self.srv = srv
        self.loop = srv.loop
        self.pool = Pool(srv.loop, MAX_THREADS, on_error=lambda fn, e: srv.log_error(
            "fs callback %r: %r" % (fn, e)))
        self.clients = {}                   # core Client -> _FsClient
        self.umask = umask()
        mode = os.environ.get("CONMUX_FS_WATCH", "").strip().lower()
        self.force_poll = mode == "poll"
        try:
            self.poll_interval = float(os.environ.get("CONMUX_FS_POLL_INTERVAL") or POLL_INTERVAL)
        except ValueError:
            self.poll_interval = POLL_INTERVAL
        if not self.poll_interval > 0:
            self.poll_interval = POLL_INTERVAL
        self.ino = None                     # Inotify once the first watch asks for it
        self.ino_state = "unused"           # unused | on | unavailable | off
        self.wds = {}                       # wd -> set of _Watch
        self.polled = set()                 # polled _Watch
        self.poll_timer = None
        self.poll_running = False
        self._flush = set()                 # _FsClient with events or due listing events
        self._stalled = set()               # _FsClient waiting for its output to drain
        self.closed = False
        srv.loop.after_pass.append(self._after_pass)
        for t in proto.FS_CLIENT_TYPES:
            srv.msg_handlers[t] = self.on_message
        srv.on_client_gone.append(self.client_gone)
        srv.commands["fs-status"] = lambda c, args: self.status(c)

    # ---- entry points from core ------------------------------------------------
    def on_message(self, c, mtype, payload):
        if not c.caps & proto.CAP_FS:
            self.srv.close_client(c, proto.E_PROTOCOL, "%s without CAP_FS" % proto.NAMES[mtype])
            return
        if mtype == proto.FS_LIST:
            req, op, params = proto.decode_fs_list(payload)
        elif mtype == proto.FS_STAT:
            req, op, params = proto.decode_fs_stat(payload)
        elif mtype == proto.FS_READ:
            req, off, length, path = proto.decode_fs_read(payload)
            op, params = 0, (off, length, path)
        elif mtype == proto.FS_WRITE:
            req, op, params = proto.decode_fs_write(payload)
        elif mtype == proto.FS_ARC:             # F5.1: archives as folders
            req, op, params = proto.decode_fs_arc(payload)
        else:
            req, op, params = proto.decode_fs_watch(payload)
        fc = self.clients.get(c)
        if fc is None:
            fc = self.clients[c] = _FsClient(c)
        r = _Req(mtype, req, op, params, len(payload))
        fc.q.append(r)
        fc.qbytes += r.size
        if not fc.paused and (len(fc.q) > MAX_QUEUE or fc.qbytes > MAX_QUEUE_BYTES):
            fc.paused = True
            self.loop.remove_reader(c.fd)
        self._advance(fc)

    def client_gone(self, c):
        fc = self.clients.pop(c, None)
        if fc is None:
            return
        fc.dead = True
        fc.q.clear()
        self._flush.discard(fc)
        self._stalled.discard(fc)
        for w in list(fc.watches.values()):
            self._unwatch(w)
        for L in list(fc.listings.values()):
            self._close_listing(L)
        if fc.running is None:
            self._abort_writes(fc)
        # else: the callback of the running job releases what it holds,
        # then the writes (a write job may be using one of them now)

    def close(self):
        """Server shutdown: wait for running jobs, release everything."""
        self.closed = True
        for c in list(self.clients):
            self.client_gone(c)
        self.pool.close()
        if self.poll_timer is not None:
            self.poll_timer.cancel()
            self.poll_timer = None
        if self.ino is not None:
            self.loop.remove(self.ino.fd)
            self.ino.close()
            self.ino = None

    def status(self, c=None):
        """The ``fs-status`` command's result."""
        fc = self.clients.get(c) if c is not None else None
        mine = []
        if fc is not None:
            for L in fc.listings.values():
                mine.append({"listing": L.id, "path": os.fsdecode(L.path), "entries": L.n,
                             "total": len(L.order), "statted": L.statted, "state": L.state,
                             "version": L.version, "bytes": L.nbytes()})
        return {"threads": self.pool.threads, "busy": self.pool.busy,
                "jobs_queued": self.pool.queued, "threads_started": self.pool.started,
                "jobs_done": self.pool.jobs, "clients": len(self.clients),
                "listings": sum(len(f.listings) for f in self.clients.values()),
                "mine": mine, "writes": sum(len(f.writes) for f in self.clients.values()),
                "watches": {"inotify": sum(len(s) for s in self.wds.values()),
                            "poll": len(self.polled)},
                "inotify": self.ino_state, "poll_timer": self.poll_timer is not None,
                "poll_interval": self.poll_interval, "force_poll": self.force_poll,
                "switch_interval": sys.getswitchinterval()}

    # ---- the request queue -----------------------------------------------------
    def _advance(self, fc):
        c = fc.c
        q = fc.q
        while q and not fc.dead:
            r = q[0]
            if r.state == _DONE:
                q.popleft()
                fc.qbytes -= r.size
                for mtype, parts in r.out:
                    self.srv.send(c, mtype, *parts)
                continue
            if r.state == _RUNNING:
                break
            if c.writer.queued > OUT_LIMIT:
                self._stalled.add(fc)
                break
            try:
                self._start(fc, r)
            except FsError as e:
                self._fail(r, e)
        if fc.paused and len(q) <= MAX_QUEUE // 2 and fc.qbytes <= MAX_QUEUE_BYTES // 2:
            fc.paused = False
            if not fc.dead and not c.paused and not c.closing and self.srv.clients.get(c.fd) is c:
                self.loop.add_reader(c.fd, lambda c=c: self.srv._readable(c))

    def _ok(self, r, result=None):
        r.out = [(proto.FS_RESULT, (proto.encode_fs_result(r.req, True, result or {}),))]
        r.state = _DONE

    def _fail(self, r, exc):
        if not isinstance(exc, (OSError, FsError)):
            self.srv.log_error("fs request %s failed: %r" % (proto.NAMES.get(r.mtype), exc))
        r.out = [(proto.FS_RESULT, (proto.encode_fs_result(r.req, False, error_result(exc)),))]
        r.state = _DONE

    def _submit(self, fc, r, fn, args, then):
        r.state = _RUNNING
        fc.running = r

        def cb(res, exc):
            fc.running = None
            if fc.dead:
                if exc is None:
                    self._release(res)
                self._abort_writes(fc)
                return
            if exc is not None:
                self._fail(r, exc)
            else:
                try:
                    then(fc, r, res)
                except (FsError, OSError) as e:
                    self._fail(r, e)
            self._advance(fc)
        if not self.pool.submit(fn, args, cb):
            self._fail(r, FsError("failed", "server shutting down"))

    def _release(self, res):
        """A job finished for a client that is gone: free what it made."""
        if isinstance(res, Scan):
            os.close(res.dfd)
        elif isinstance(res, tuple) and res and isinstance(res[0], Write):
            if res[1] is None:              # begun, not committed
                self.pool.submit(write_abort, (res[0],), _ignore)
        elif isinstance(res, WatchPrep):
            if res.wd >= 0 and res.wd not in self.wds and self.ino is not None:
                self.ino.rm(res.wd)

    def _abort_writes(self, fc):
        for w in list(fc.writes.values()):
            self.pool.submit(write_abort, (w,), _ignore)
        fc.writes.clear()

    def _start(self, fc, r):
        mt, op, p = r.mtype, r.op, r.params
        if mt == proto.FS_LIST:
            if op == proto.LS_OPEN:
                if len(fc.listings) >= MAX_LISTINGS:
                    raise FsError("too-many", "at most %d listings per client" % MAX_LISTINGS)
                sort, lflags, mask, path = p
                self._submit(fc, r, scan, (path, sort, lflags, mask), self._opened)
            elif op == proto.LS_WINDOW:
                self._window(fc, r)
            elif op == proto.LS_SORT:
                L = self._listing(fc, p[0])
                L.sort, L.lflags, L.mask = p[1], p[2], p[3]
                L.sort_gen += 1
                self._submit(fc, r, build_order, self._order_args(L),
                             lambda fc, r, order, gen=L.sort_gen: self._sorted(fc, r, order, gen))
            elif op in (proto.LS_FIND, proto.LS_PREFIX, proto.LS_NAMES):
                self._query(fc, r, op, p)
            else:
                self._close_listing(self._listing(fc, p[0]))
                self._ok(r)
        elif mt == proto.FS_STAT:
            self._submit(fc, r, stat_path, (op, p), lambda fc, r, res: self._ok(r, res))
        elif mt == proto.FS_READ:
            self._submit(fc, r, read_range, (p[2], p[0], p[1]), self._read_done)
        elif mt == proto.FS_WRITE:
            if fc.c.readonly:
                raise FsError("read-only", "read-only client")
            if op == proto.WR_MKDIR:
                self._submit(fc, r, make_dir, (p[1], p[0]), lambda fc, r, res: self._ok(r, res))
            elif op == proto.WR_BEGIN:
                if r.req in fc.writes:
                    raise FsError("bad-args", "write handle %d is open" % r.req)
                if len(fc.writes) >= MAX_WRITES:
                    raise FsError("too-many", "at most %d open writes per client" % MAX_WRITES)
                flags, mode, size, mt_ns, path, data = p
                r.params = None             # the data is in the job now
                self._submit(fc, r, _begin_job, (r.req, path, flags, mode, size, mt_ns, data,
                                                 self.umask), self._began)
            else:
                w = fc.writes.get(p[0])
                if w is None:
                    raise FsError("no-such-write", "no open write %d" % p[0])
                if op == proto.WR_DATA:
                    data = p[1]
                    r.params = None
                    self._submit(fc, r, write_data, (w, data),
                                 lambda fc, r, n: self._ok(r, {"handle": w.handle, "written": n}))
                elif op == proto.WR_COMMIT:
                    del fc.writes[w.handle]
                    self._submit(fc, r, write_commit, (w,), lambda fc, r, res: self._ok(r, res))
                else:
                    del fc.writes[w.handle]
                    self._submit(fc, r, write_abort, (w,), lambda fc, r, res: self._ok(r))
        elif mt == proto.FS_ARC:
            from conmux import archives     # imported on first use (an idle server needs none)
            archives.start(self, fc, r)
        else:
            if op == proto.WA_ADD:
                if len(fc.watches) >= MAX_WATCHES:
                    raise FsError("too-many", "at most %d watches per client" % MAX_WATCHES)
                ino = self._inotify()
                self._submit(fc, r, watch_prepare, (ino, p, self.force_poll),
                             lambda fc, r, res: self._watched(fc, r, p, res))
            else:
                w = fc.watches.get(p)
                if w is None:
                    raise FsError("no-such-watch", "no watch %d" % p)
                self._unwatch(w)
                self._ok(r)

    # ---- listings --------------------------------------------------------------
    def _listing(self, fc, lid):
        L = fc.listings.get(lid)
        if L is None:
            raise FsError("no-such-listing", "no listing %d" % lid)
        return L

    def _opened(self, fc, r, s):
        sort, lflags, mask, path = r.params
        L = Listing()
        L.id = fc.next_lid
        fc.next_lid += 1
        L.fc = fc
        L.path = path
        L.dfd = s.dfd
        L.names, L.offs, L.types, L.flags, L.n = s.names, s.offs, s.types, s.flags, s.n
        L.sizes, L.mtimes, L.modes = s.sizes, s.mtimes, s.modes
        L.statted = 0
        L.order = s.order
        L.version = 1
        L.sort, L.lflags, L.mask = sort, lflags, mask
        L.state = proto.LS_STATTING
        L.job = 0                           # stat batches in flight (they use dfd)
        L.next_lo = 0
        L.closed = False
        L.sort_gen = 0
        L.reorder = False
        L.gone = 0
        fc.listings[L.id] = L
        if not L.n:
            # nothing to stat: done in the answer itself (an event sent now
            # would reach the client before the answer that names the listing)
            self._close_dfd(L)
            L.state = proto.LS_DONE
        self._ok(r, {"listing": L.id, "version": L.version, "total": len(L.order), "nraw": L.n,
                     "statted": 0, "state": L.state})
        if L.n:
            self._stat_next(L)

    def _query(self, fc, r, op, p):
        """LS_FIND / LS_PREFIX / LS_NAMES (F3): run over the current order on
        a worker; the answer names the version that order had."""
        L = self._listing(fc, p[0])
        ver = L.version
        case = bool(L.lflags & proto.LF_CASE)

        def answer(fc, r, res, L=L, ver=ver):
            if op == proto.LS_NAMES:
                self._ok(r, {"listing": L.id, "version": ver, "names": res[0],
                             "truncated": res[1]})
            else:
                self._ok(r, {"listing": L.id, "version": ver, "index": res})
        if op == proto.LS_FIND:
            self._submit(fc, r, find_name, (L.names, L.offs, L.order, p[1]), answer)
        elif op == proto.LS_PREFIX:
            self._submit(fc, r, find_prefix, (L.names, L.offs, L.order, p[1],
                                              bool(p[2] & proto.LP_BACKWARD), p[3], case), answer)
        else:
            self._submit(fc, r, names_matching, (L.names, L.offs, L.types, L.flags, L.order,
                                                 p[2], case, bool(p[1] & proto.LN_FILES),
                                                 proto.MAX_NAMES), answer)

    def _order_args(self, L):
        stats = L.state == proto.LS_DONE or L.statted > 0
        return (L.names, L.offs, L.types, L.flags, L.sizes if stats else None,
                L.mtimes if stats else None, L.n, L.sort, L.lflags, L.mask)

    def _sorted(self, fc, r, order, gen):
        L = fc.listings.get(r.params[0])
        if L is None:
            raise FsError("no-such-listing", "no listing %d" % r.params[0])
        if gen == L.sort_gen:               # else a newer order (stats came in) is on its way
            L.order = order
            L.version += 1
        self._ok(r, {"listing": L.id, "version": L.version, "total": len(L.order)})

    def _window(self, fc, r):
        lid, first, count = r.params
        L = self._listing(fc, lid)
        order = L.order
        end = min(len(order), first + count)
        names, offs, types, flags = L.names, L.offs, L.types, L.flags
        sizes, mtimes, modes = L.sizes, L.mtimes, L.modes
        pack = proto.FS_ROW.pack
        out = []
        for k in range(first, end):
            i = order[k]
            nm = names[offs[i]:offs[i + 1]]
            out.append(pack(types[i], flags[i], modes[i], sizes[i], mtimes[i], len(nm)))
            out.append(nm)
        nrows = max(0, end - first)
        r.out = [(proto.FS_ROWS, proto.fs_rows_parts(r.req, L.id, L.version, len(order), L.state,
                                                    first, nrows, b"".join(out)))]
        r.state = _DONE

    def _close_listing(self, L):
        fc = L.fc
        fc.listings.pop(L.id, None)
        fc.due.discard(L)
        L.closed = True
        if not L.job:
            self._close_dfd(L)

    def _close_dfd(self, L):
        if L.dfd >= 0:
            try:
                os.close(L.dfd)
            except OSError:
                pass
            L.dfd = -1

    def _stat_next(self, L):
        """Keep up to STAT_INFLIGHT stat batches of ``L`` in the pool; when
        the last one is merged, finish the listing."""
        if L.closed:
            if not L.job:
                self._close_dfd(L)
            return
        while L.job < STAT_INFLIGHT and L.next_lo < L.n:
            lo = L.next_lo
            hi = min(L.n, lo + STAT_BATCH)
            L.next_lo = hi
            L.job += 1
            self.pool.submit(stat_batch, (L.dfd, L.names, L.offs, lo, hi, L.types),
                             lambda res, exc, lo=lo, hi=hi: self._stat_merged(L, lo, hi, res, exc))
        if not L.job and L.next_lo >= L.n:
            self._stat_done(L)

    def _stat_merged(self, L, lo, hi, b, exc):
        L.job -= 1
        if L.closed:
            if not L.job:
                self._close_dfd(L)
            return
        if exc is not None:
            if not isinstance(exc, OSError):
                self.srv.log_error("fs stat batch failed: %r" % (exc,))
            for i in range(lo, hi):
                L.flags[i] = proto.RF_ERROR
        else:
            L.types[lo:hi] = b.types
            L.flags[lo:hi] = b.flags
            L.sizes[lo:hi] = b.sizes
            L.mtimes[lo:hi] = b.mtimes
            L.modes[lo:hi] = b.modes
            L.reorder = L.reorder or b.reorder
            L.gone += b.gone
        L.statted += hi - lo
        self._stat_next(L)
        if L.state == proto.LS_STATTING and L.statted < L.n:
            self._listing_event(L)

    def _stat_done(self, L):
        self._close_dfd(L)
        if L.reorder or L.sort in (proto.SORT_SIZE, proto.SORT_TIME):
            L.sort_gen += 1
            gen = L.sort_gen
            # statted == n here: the order uses the stats
            self.pool.submit(build_order, self._order_args(L),
                             lambda order, exc: self._resorted(L, gen, order, exc))
            return
        L.state = proto.LS_DONE
        self._listing_event(L)

    def _resorted(self, L, gen, order, exc):
        if L.closed:
            return
        if exc is None and gen == L.sort_gen:
            L.order = order
            L.version += 1
        elif exc is not None:
            self.srv.log_error("fs sort failed: %r" % (exc,))
        L.state = proto.LS_DONE
        self._listing_event(L)

    def _listing_event(self, L):
        fc = L.fc
        if fc.dead or L.closed:
            return
        if fc.c.writer.pending:
            fc.due.add(L)
            self._flush.add(fc)
            return
        fc.due.discard(L)
        self._send_listing_event(fc, L)

    def _send_listing_event(self, fc, L):
        self.srv.send(fc.c, proto.FS_EVENT, proto.encode_fs_listing_event(
            L.id, L.version, len(L.order), L.statted, L.n, L.state))

    # ---- reads and writes ------------------------------------------------------
    def _read_done(self, fc, r, res):
        size, mtime_ns, offset, data = res
        r.out = [(proto.FS_DATA, (proto.encode_fs_data(r.req, size, mtime_ns, offset, b""), data))]
        r.state = _DONE

    def _began(self, fc, r, res):
        w, result = res
        if result is not None:              # WF_COMMIT: done in one go
            self._ok(r, result)
            return
        fc.writes[w.handle] = w
        self._ok(r, {"handle": w.handle, "written": w.written})

    # ---- watches ---------------------------------------------------------------
    def _inotify(self):
        if self.force_poll:
            self.ino_state = "off"
            return None
        if self.ino is None and self.ino_state != "unavailable":
            try:
                self.ino = Inotify()
            except (OSError, AttributeError, ImportError) as e:
                self.ino_state = "unavailable"
                self.srv.log_error("inotify not usable, watches are polled: %s" % (e,))
                return None
            self.ino_state = "on"
            self.loop.add_reader(self.ino.fd, self._on_inotify)
        return self.ino

    def _watched(self, fc, r, path, res):
        wd, key, mode = res.wd, res.key, res.mode
        w = _Watch()
        w.id = fc.next_wid
        fc.next_wid += 1
        w.fc, w.path, w.wd, w.mode, w.key = fc, path, wd, mode, key
        fc.watches[w.id] = w
        if wd >= 0:
            self.wds.setdefault(wd, set()).add(w)
        else:
            self.polled.add(w)
            self._arm_poll()
        self._ok(r, {"watch": w.id, "mode": mode})

    def _unwatch(self, w):
        w.fc.watches.pop(w.id, None)
        if w.wd >= 0:
            s = self.wds.get(w.wd)
            if s is not None:
                s.discard(w)
                if not s:
                    del self.wds[w.wd]
                    if self.ino is not None:
                        self.ino.rm(w.wd)
            w.wd = -1
        self.polled.discard(w)
        if not self.polled and self.poll_timer is not None:
            self.poll_timer.cancel()
            self.poll_timer = None

    def _queue_event(self, w, mask, cookie=0, name=b""):
        fc = w.fc
        if fc.dead:
            return
        ev = (w.id, mask, cookie, name)
        if fc.events and fc.events[-1] == ev:
            return                          # the same event again: one is enough
        if w.id in fc.overflow:
            return
        if len(fc.events) >= MAX_EVENTS:
            fc.overflow.update(e[0] for e in fc.events)
            fc.overflow.add(w.id)
            fc.events.clear()
        else:
            fc.events.append(ev)
        self._flush.add(fc)

    def _on_inotify(self):
        if self.ino is None:
            return
        for wd, mask, cookie, name in self.ino.read():
            if mask & IN_Q_OVERFLOW:
                for s in self.wds.values():
                    for w in s:
                        self._queue_event(w, proto.W_OVERFLOW)
                continue
            s = self.wds.get(wd)
            if not s:
                continue
            if mask & IN_IGNORED:           # the kernel dropped the watch (path gone)
                del self.wds[wd]
                for w in s:
                    w.wd = -1
                    self._queue_event(w, proto.W_GONE)
                continue
            m = 0
            for bit, wbit in _IN_MAP:
                if mask & bit:
                    m |= wbit
            if not m & ~proto.W_ISDIR:
                continue
            for w in list(s):
                self._queue_event(w, m, cookie, name)

    def _arm_poll(self):
        if self.polled and self.poll_timer is None and not self.closed:
            self.poll_timer = self.loop.call_later(self.poll_interval, self._poll_tick)

    def _poll_tick(self):
        self.poll_timer = None
        if not self.polled:
            return
        if self.poll_running:
            self._arm_poll()
            return
        ws = list(self.polled)
        self.poll_running = True
        self.pool.submit(poll_stat, ([w.path for w in ws],),
                         lambda keys, exc: self._polled(ws, keys, exc))

    def _polled(self, ws, keys, exc):
        self.poll_running = False
        if exc is None:
            for w, key in zip(ws, keys):
                if w not in self.polled or key == w.key:
                    continue
                old, w.key = w.key, key
                if key is None or old is None or key[:2] != old[:2]:
                    self._queue_event(w, proto.W_GONE if key is None else proto.W_CHANGED)
                else:
                    self._queue_event(w, proto.W_CHANGED)
        self._arm_poll()

    # ---- after every loop pass ---------------------------------------------------
    def _after_pass(self):
        if self._stalled:
            for fc in list(self._stalled):
                if fc.dead or fc.c.writer.queued <= OUT_LIMIT:
                    self._stalled.discard(fc)
                    if not fc.dead:
                        self._advance(fc)
        if not self._flush:
            return
        for fc in list(self._flush):
            c = fc.c
            if fc.dead:
                self._flush.discard(fc)
                continue
            if c.writer.pending:
                continue                    # its drain makes another pass
            self._flush.discard(fc)
            for L in list(fc.due):
                if not L.closed:
                    self._send_listing_event(fc, L)
            fc.due.clear()
            for wid in fc.overflow:
                self.srv.send(c, proto.FS_EVENT, proto.encode_fs_watch_event(wid, proto.W_OVERFLOW))
            fc.overflow.clear()
            while fc.events:
                wid, mask, cookie, name = fc.events.popleft()
                self.srv.send(c, proto.FS_EVENT, proto.encode_fs_watch_event(wid, mask, cookie, name))


def _begin_job(handle, path, flags, mode, size, mtime_ns, data, um):
    w = write_begin(handle, path, flags, mode, size, mtime_ns, data, um)
    if flags & proto.WF_COMMIT:
        return w, write_commit(w)
    return w, None


def _ignore(res, exc):
    pass
