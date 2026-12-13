"""The job host (F2): copy, move, delete, mkdir, chmod/chown, symlink and
checksum jobs in a process of their own, so that a detached client, a
server crash or a server upgrade does not stop a copy.

Process model. The server starts the host on first use (``conmux.jobs``):
a socketpair, then fork + exec of ``python3 -m conmux.jobhost --name NAME
--fd N`` in a session of its own (``subprocess``, so the fork is safe in the
server's threads). The exec gives the host a fresh interpreter: it imports
the standard library, ``conmux.paths``, ``conmux.proto`` (framing) and
``conmux.loop``, never the emulator or a UI module (a test reads the
host's ``sys.modules``). It runs as the user that runs the server and
refuses to start with raised privileges.

The host listens on ``<runtime dir>/<name>.jobs.sock`` (0600, peer uid
checked) besides the socketpair: when its server goes (EOF), the host keeps
running its jobs and a new server reconnects there (``conmux.jobs`` tries
that socket before it starts a host); a new controller replaces the old one.
The host exits when it has no controller and no job left to run. Only one
host runs per server name: it holds ``flock`` on ``<state dir>/jobs/
<name>.lock``.

One thread, one selector (``conmux.loop.Loop``). Jobs are generators that
do a bounded piece of work per step (a chunk of a large file, a small
file); the loop steps the running jobs in turn for ``SLICE`` seconds each
and selects on the control sockets in between with a timeout of 0 while a
job runs, the time until the next bandwidth slot while jobs wait for one,
and no timeout at all otherwise: an idle host makes no wake-up.

Host protocol (socketpair or the listening socket): frames of
``conmux.proto`` (``[u32 length][u8 type][payload]``) with a JSON object as
payload: ``H_HELLO`` both ways first, then ``H_REQ`` ``{req, op, ...}``
answered by ``H_REPLY`` ``{req, ok, result}``, and ``H_EVENT`` ``{kind,
...}`` pushed by the host. Spec: ``apps/conmux/docs/protocol.md``, "Jobs".

Standard library only.
"""
import collections
import errno
import json
import os
import socket
import stat
import struct
import sys
import time

from conmux import jobops
from conmux import journal
from conmux import paths
from conmux import proto
from conmux.loop import Loop

__all__ = ["main", "Host", "HOST_TYPES", "H_HELLO", "H_REQ", "H_REPLY", "H_EVENT",
           "hdump", "hload", "PART_SUFFIX", "part_name", "socket_path"]

HOST_VERSION = 1
H_HELLO = 0x01
H_REQ = 0x02
H_REPLY = 0x03
H_EVENT = 0x04
HOST_TYPES = frozenset((H_HELLO, H_REQ, H_REPLY, H_EVENT))

#: bytes per copy_file_range / sendfile call of a large file (one step)
CHUNK = 8 << 20
#: buffer of the read/write fallback
BUF = 1 << 20
#: files larger than this are copied in steps and committed on their own;
#: smaller ones go through a batch (one file-system sync for many files)
LARGE = 8 << 20
#: a batch is committed at this many files, bytes or seconds
BATCH_FILES = 4096
BATCH_BYTES = 64 << 20
BATCH_AGE = 2.0
#: files of a batch when every part file stays open for its own fsync (no
#: syncfs on this system)
BATCH_FILES_FSYNC = 256
#: seconds a job runs before the loop looks at the sockets and other jobs
SLICE = 0.02
#: seconds between two progress events of one job
PROGRESS_INTERVAL = 0.5
#: jobs running at once; more wait in state "queued"
MAX_RUNNING = 2
#: entries of a walk handled per step
WALK_STEP = 256
#: a large file's part is synced and a PROGRESS record written every this
#: many bytes (a resume continues from the last one)
SYNC_BYTES = 64 << 20
#: ended jobs kept in memory (older ones are in the journals' history)
KEEP_ENDED = 100
#: finished journals listed as history at most
HISTORY_MAX = 200
_M64 = (1 << 64) - 1


def tune(environ=os.environ):
    """Thresholds from the environment (tests make them small, so that
    every kind of journal record appears with files of a few MiB)."""
    global LARGE, SYNC_BYTES, BATCH_FILES
    for var, name in (("CONMUX_JOB_LARGE", "LARGE"), ("CONMUX_JOB_SYNC_BYTES", "SYNC_BYTES"),
                      ("CONMUX_JOB_BATCH_FILES", "BATCH_FILES")):
        v = environ.get(var)
        if v:
            try:
                n = int(v)
            except ValueError:
                continue
            if n > 0:
                globals()[name] = n


PART_SUFFIX = b".conmux-part"
NAME_MAX = 255

OPS = ("copy", "move", "delete", "mkdir", "chmod", "chown", "symlink", "checksum")


def spec_to_header(spec):
    """A job description as JSON (paths as surrogate-escaped strings)."""
    return {"op": spec["op"], "sources": [_fs(x) for x in spec["sources"]],
            "target": _fs(spec.get("target")), "dests": [_fs(x) for x in spec.get("dests") or []],
            "options": spec.get("options") or {}}


def spec_from_header(h):
    t = h.get("target")
    return {"op": h["op"], "sources": [os.fsencode(x) for x in h.get("sources") or []],
            "target": os.fsencode(t) if t is not None else None,
            "dests": [os.fsencode(x) for x in h.get("dests") or []],
            "options": h.get("options") or {}}
ACTIVE = ("queued", "scanning", "running", "paused", "waiting")
ENDED = ("done", "failed", "cancelled")

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_NOCTTY = getattr(os, "O_NOCTTY", 0)
_DIR_FLAGS = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC
_SRC_FLAGS = os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC | _O_NONBLOCK | _O_NOCTTY
_PART_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _O_NOFOLLOW | _O_CLOEXEC
_SEEK_DATA = getattr(os, "SEEK_DATA", 3)
_SEEK_HOLE = getattr(os, "SEEK_HOLE", 4)
_PEERCRED = struct.Struct("3i")

#: errno values after which copy_file_range / sendfile are not tried again
#: for that pair of devices
_NO_FAST = frozenset(e for e in (errno.EXDEV, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP,
                                 getattr(errno, "ENOTSUP", errno.EOPNOTSUPP), errno.EBADF,
                                 errno.ETXTBSY, errno.EPERM) if e)
_NO_XATTR = frozenset(e for e in (errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", 0),
                                  errno.ENOSYS) if e)

#: errors that become a question (retry / skip) instead of a file error
_ASK_ERRNOS = frozenset(e for e in (errno.EACCES, errno.EPERM, errno.ENOSPC,
                                    getattr(errno, "EDQUOT", 0)) if e)

_ERRNO_CODES = {
    errno.ENOENT: "not-found", errno.EACCES: "permission", errno.EPERM: "permission",
    errno.ELOOP: "loop", errno.ENAMETOOLONG: "name-too-long", errno.ENOTDIR: "not-dir",
    errno.EISDIR: "is-dir", errno.EEXIST: "exists", errno.ENOSPC: "no-space",
    errno.EROFS: "read-only-fs", errno.EXDEV: "cross-device", errno.EBUSY: "busy",
    errno.ENOTEMPTY: "not-empty", errno.EMFILE: "too-many", errno.EIO: "io",
    getattr(errno, "EDQUOT", -1): "no-space",
}

# walk events
ENTER, ENTRY, LEAVE, ERROR = 0, 1, 2, 3


class JobError(Exception):
    """A per-file or per-job failure with a protocol error code."""

    def __init__(self, code, message=""):
        Exception.__init__(self, message or code)
        self.code = code
        self.message = message or code


def error_code(exc):
    if isinstance(exc, JobError):
        return exc.code, exc.message
    if isinstance(exc, OSError):
        return _ERRNO_CODES.get(exc.errno, "failed"), exc.strerror or str(exc)
    return "failed", str(exc)


def hdump(obj):
    """A host-protocol payload: compact ASCII JSON (surrogate-escaped paths
    survive)."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def hload(payload):
    obj = json.loads(bytes(payload).decode("ascii"))
    if not isinstance(obj, dict):
        raise ValueError("host message is not an object")
    return obj


def socket_path(name):
    """``<runtime dir>/<name>.jobs.sock``: where a host waits for a new
    controller (a server after a crash, F6.3)."""
    return os.path.join(paths.runtime_dir(), paths.valid_name(name) + ".jobs.sock")


def jobs_dir():
    """``<state dir>/jobs``: 0700, ours, not a symbolic link."""
    d = os.path.join(paths.state_dir(), "jobs")
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise paths.PathError("%s is not a directory of yours" % d)
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


def part_name(name):
    """The name a file is written under until it is complete: ``<name>
    .conmux-part``, or for a name too long for that a short name derived
    from it (still ending in ``.conmux-part``)."""
    if len(name) + len(PART_SUFFIX) <= NAME_MAX:
        return name + PART_SUFFIX
    import hashlib
    return b".cmx-" + hashlib.sha256(name).hexdigest()[:24].encode() + PART_SUFFIX


def free_name(dfd, name):
    """``name`` made unique in directory ``dfd``: ``stem (2).ext``,
    ``stem (3).ext`` ..."""
    stem, dot, ext = name.rpartition(b".")
    if not stem or not dot:
        stem, ext = name, b""
    else:
        ext = b"." + ext
    n = 2
    while True:
        cand = b"%s (%d)%s" % (stem, n, ext)
        if len(cand) > NAME_MAX:
            cand = cand[-NAME_MAX:]
        try:
            os.stat(cand, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            return cand
        n += 1


def _fs(p):
    return os.fsdecode(p) if p is not None else None


def _now():
    return time.monotonic()


def _join(a, b):
    if not b:
        return a
    if not a:
        return b
    return a + b"/" + b


def _libc():
    global _LIBC
    if _LIBC is None:
        try:
            import ctypes
            import ctypes.util
            _LIBC = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        except (OSError, ImportError):
            _LIBC = False
    return _LIBC


_LIBC = None
_SYNCFS = None


def have_syncfs():
    lib = _libc()
    return bool(lib) and hasattr(lib, "syncfs")


def checksum_line(digest, path):
    """One line of ``sha256sum`` / ``md5sum`` output; a name holding a
    newline or a backslash is escaped as coreutils does it."""
    if b"\\" in path or b"\n" in path:
        path = path.replace(b"\\", b"\\\\").replace(b"\n", b"\\n")
        return b"\\" + digest.encode() + b"  " + path + b"\n"
    return digest.encode() + b"  " + path + b"\n"


_SFR = None


def writeback(fd, off, n):
    """``sync_file_range(SYNC_FILE_RANGE_WRITE)``: start writing a range
    out without waiting, so the ``fdatasync`` at the next progress record
    finds little left to do. A no-op where it is not available."""
    global _SFR
    if _SFR is None:
        lib = _libc()
        f = getattr(lib, "sync_file_range", None) if lib else None
        if f is not None:
            import ctypes
            f.argtypes = (ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_uint)
        _SFR = f or False
    if _SFR and n > 0:
        _SFR(fd, off, n, 2)


def syncfs(fd):
    """``syncfs(2)`` through ctypes: flush every dirty page and the metadata
    of the file system ``fd`` is on. False when it is not available."""
    global _SYNCFS
    if _SYNCFS is None:
        lib = _libc()
        _SYNCFS = getattr(lib, "syncfs", False) if lib else False
    if not _SYNCFS:
        return False
    if _SYNCFS(fd) != 0:
        import ctypes
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))
    return True


# ---- walking a tree through directory descriptors -----------------------------

class Ref(object):
    """A directory fd shared by a walk and the batch entries in it; closed
    when the last holder lets go."""
    __slots__ = ("fd", "n", "_dev", "fresh")

    def __init__(self, fd, fresh=False):
        self.fd = fd
        self.n = 1
        self._dev = None
        self.fresh = fresh              # created by this job run: holds nothing else

    @property
    def dev(self):
        if self._dev is None:
            self._dev = os.fstat(self.fd).st_dev
        return self._dev

    def get(self):
        self.n += 1
        return self

    def put(self):
        self.n -= 1
        if self.n == 0 and self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


class _Level(object):
    __slots__ = ("ref", "it", "name", "rel", "st")


def open_dir(parent_fd, name, st=None):
    """Open directory ``name`` relative to ``parent_fd`` without following a
    symbolic link; when ``st`` is given the opened directory must be that
    inode (it was not swapped since the lstat)."""
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd) if parent_fd is not None else \
        os.open(name, _DIR_FLAGS)
    if st is not None:
        fst = os.fstat(fd)
        if fst.st_ino != st.st_ino or fst.st_dev != st.st_dev:
            os.close(fd)
            raise JobError("changed", "the directory changed while it was walked")
    return fd


class Walk(object):
    """An incremental walk of one tree: one open directory and one
    ``scandir`` iterator per level, so memory grows with the depth, not
    with the number of entries. Never follows a symbolic link (directories
    are opened with ``O_NOFOLLOW`` relative to their parent and checked to
    be the inode the entry named); with ``one_fs`` it does not enter
    another file system (an ERROR event ``mount`` instead).

    ``next()`` returns one event or None at the end:
    ``(ENTER, level, rel, st)`` a directory was opened (the root first;
    ``skip()`` leaves it at once), ``(ENTRY, level, name, rel, st)`` a
    non-directory in ``level``, ``(LEAVE, level, rel, st)`` a directory is
    done (its ``level.ref`` stays valid until the walk's own reference is
    put back by the next call), ``(ERROR, level, name, rel, exc)`` a
    directory that could not be entered. ``rel`` is the path below the
    root (bytes, ``b""`` for the root), ``name`` the entry's name (str,
    surrogate-escaped, as ``scandir`` of an fd gives it)."""

    def __init__(self, parent_fd, name, st, one_fs=False):
        self.root_dev = st.st_dev
        self.one_fs = one_fs
        self.stack = []
        self._pending = None
        self._root = (parent_fd, name, st)
        self._last = None

    def parent(self):
        """The level above the current one (None at the root)."""
        return self.stack[-2] if len(self.stack) >= 2 else None

    def _push(self, fd, name, rel, st):
        lv = _Level()
        lv.ref = Ref(fd)
        try:
            lv.it = os.scandir(fd)
        except OSError:
            lv.ref.put()
            raise
        lv.name = name
        lv.rel = rel
        lv.st = st
        self.stack.append(lv)
        return lv

    def _pop(self):
        lv = self.stack.pop()
        lv.it.close()
        self._last = lv
        return lv

    def skip(self):
        """Leave the directory just entered without walking it."""
        lv = self.stack.pop()
        lv.it.close()
        lv.ref.put()

    def close(self):
        if self._last is not None:
            self._last.ref.put()
            self._last = None
        while self.stack:
            self.skip()

    def next(self):
        if self._last is not None:
            self._last.ref.put()
            self._last = None
        if self._root is not None:
            pfd, name, st = self._root
            self._root = None
            fd = open_dir(pfd, name, st)
            return (ENTER, self._push(fd, name, b"", st), b"", st)
        while self.stack:
            lv = self.stack[-1]
            try:
                e = next(lv.it, None)
            except OSError as exc:
                e = None
                lv.it.close()
                lv.it = iter(())
                return (ERROR, lv, "", lv.rel, exc)
            if e is None:
                self._pop()
                return (LEAVE, lv, lv.rel, lv.st)
            name = e.name
            rel = _join(lv.rel, os.fsencode(name))
            try:
                st = e.stat(follow_symlinks=False)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    continue                    # vanished: nothing to do
                return (ERROR, lv, name, rel, exc)
            if not stat.S_ISDIR(st.st_mode):
                return (ENTRY, lv, name, rel, st)
            if self.one_fs and st.st_dev != self.root_dev:
                return (ERROR, lv, name, rel, JobError("mount", "a mount point: not entered"))
            try:
                fd = open_dir(lv.ref.fd, name, st)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    continue
                return (ERROR, lv, name, rel, exc)
            except JobError as exc:
                return (ERROR, lv, name, rel, exc)
            return (ENTER, self._push(fd, name, rel, st), rel, st)
        return None


# ---- the copy engine ------------------------------------------------------------

class Copier(object):
    """Moves bytes between two fds: ``copy_file_range`` (in the kernel),
    else ``sendfile``, else ``BUF`` bytes through ``preadv``/``pwrite``;
    which one works is remembered per pair of devices. Holes of a sparse
    file are found with ``SEEK_DATA``/``SEEK_HOLE`` and stay holes."""

    def __init__(self):
        self.method = {}                # (src dev, dst dev) -> 0 cfr, 1 sendfile, 2 rw
        self._buf = None
        self.used = [0, 0, 0]           # bytes per method (status)

    def _rw(self, sfd, dfd, off, n, buf=None):
        if buf is None:
            if self._buf is None:
                self._buf = bytearray(BUF)
            buf = self._buf
        mv = memoryview(buf)
        k = os.preadv(sfd, [mv[:min(n, BUF)]], off)
        done = 0
        while done < k:
            done += os.pwrite(dfd, mv[done:k], off + done)
        return k

    def chunks(self, sfd, dfd, off, end, key, chunk=CHUNK, buf=None):
        """Copy ``[off, end)`` of ``sfd`` to the same offsets of ``dfd``;
        a generator that yields the new offset after each call. Stops early
        when the source ends first (it shrank)."""
        m = self.method.get(key, 0)
        while off < end:
            n = min(chunk, end - off)
            k = 0
            if m == 0:
                try:
                    k = os.copy_file_range(sfd, dfd, n, off, off)
                except OSError as e:
                    if e.errno not in _NO_FAST:
                        raise
                    m = self.method[key] = 1
                    continue
            elif m == 1:
                try:
                    os.lseek(dfd, off, os.SEEK_SET)
                    k = os.sendfile(dfd, sfd, off, n)
                except OSError as e:
                    if e.errno not in _NO_FAST:
                        raise
                    m = self.method[key] = 2
                    continue
            else:
                k = self._rw(sfd, dfd, off, n, buf)
            if k <= 0 and m != 2:
                # some file systems answer 0 to the fast calls: read it
                k = self._rw(sfd, dfd, off, n, buf)
                if k > 0:
                    m = self.method[key] = 2
            if k <= 0:
                return
            self.used[m] += k
            off += k
            yield off

    @staticmethod
    def segments(sfd, start, size):
        """Data segments ``(begin, end)`` of a sparse file from ``start``."""
        off = start
        while off < size:
            try:
                d = os.lseek(sfd, off, _SEEK_DATA)
            except OSError as e:
                if e.errno == errno.ENXIO:
                    return                      # only a hole is left
                yield off, size                 # SEEK_DATA not supported
                return
            if d >= size:
                return
            try:
                h = os.lseek(sfd, d, _SEEK_HOLE)
            except OSError:
                h = size
            yield d, min(h, size)
            off = h


#: file systems where 1 MiB read/write beats copy_file_range and sendfile
RW_FS = frozenset(("9p", "v9fs", "drvfs", "nfs", "nfs4", "cifs", "smb3", "smbfs",
                   "fuse.sshfs", "virtiofs"))


def _unescape(field):
    return field.replace(b"\\040", b" ").replace(b"\\011", b"\t").replace(
        b"\\012", b"\n").replace(b"\\134", b"\\")


def fs_type_of_fd(fd):
    """The file system type of the mount an open directory is on (the
    longest mount point of ``/proc/self/mounts`` that holds its path), or
    "" when it cannot be told."""
    try:
        path = os.readlink(b"/proc/self/fd/%d" % fd)
        with open("/proc/self/mounts", "rb") as f:
            data = f.read()
    except OSError:
        return ""
    best, kind = b"", ""
    for line in data.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mp = _unescape(parts[1])
        if (path == mp or path.startswith(mp.rstrip(b"/") + b"/")) and len(mp) >= len(best):
            best, kind = mp, parts[2].decode("ascii", "replace")
    return kind


def is_sparse(st):
    return st.st_size > 0 and getattr(st, "st_blocks", 0) * 512 < st.st_size


def copy_meta(sfd, dfd, st, euid, egid, warn, created=None):
    """Owner (where the user may), xattrs, mode, times in ns of ``st`` onto
    ``dfd``. ``sfd`` is used for the xattrs (None: no xattrs). Order:
    chown first (it clears set-id bits), xattrs before the mode (a mode
    without write permission would refuse ``user.*`` xattrs), times last.
    ``created``: the mode ``dfd`` was created with (the mode is not set
    again when it is already right)."""
    chowned = False
    if st.st_uid != euid or st.st_gid != egid:
        chowned = True
        try:
            os.fchown(dfd, st.st_uid, st.st_gid)
        except OSError:
            try:
                os.fchown(dfd, -1, st.st_gid)   # a group of ours: allowed
            except OSError:
                pass
    if sfd is not None:
        try:
            names = os.listxattr(sfd)
        except OSError as e:
            if e.errno not in _NO_XATTR:
                warn("xattr", e)
            names = ()
        for n in names:
            try:
                os.setxattr(dfd, n, os.getxattr(sfd, n))
            except OSError as e:
                warn("xattr", e)
    mode = stat.S_IMODE(st.st_mode)
    if created != mode or chowned:
        os.fchmod(dfd, mode)
    os.utime(dfd, ns=(st.st_atime_ns, st.st_mtime_ns))


# ---- one batch of small files ----------------------------------------------------

class _Entry(object):
    __slots__ = ("dref", "part", "name", "fd", "size", "sref", "sname", "st", "idx", "rel",
                 "kind", "link")


class Batch(object):
    """Small files written as part files and committed together: one
    ``syncfs`` for their data, the renames, one ``syncfs`` for the
    directories, then (move) the sources are removed. Directory
    finalisations (mode and times, which a rename inside would change;
    removing an emptied source directory) wait in the batch after the
    files they follow."""

    def __init__(self, host, job):
        self.host = host
        self.job = job
        self.entries = []
        self.finals = []                # (fn, args, refs)
        self.bytes = 0
        self.born = 0.0

    def __len__(self):
        return len(self.entries) + len(self.finals)

    def add(self, e):
        if not self.entries and not self.finals:
            self.born = _now()
        self.entries.append(e)
        self.bytes += e.size

    def final(self, fn, args, refs=()):
        if not self.entries and not self.finals:
            self.born = _now()
        for r in refs:
            r.get()
        self.finals.append((fn, args, refs))

    def due(self):
        limit = BATCH_FILES if self.host.have_syncfs else BATCH_FILES_FSYNC
        return (len(self.entries) >= limit or self.bytes >= BATCH_BYTES
                or (len(self) and _now() - self.born >= BATCH_AGE))

    def _sync(self):
        fds = [e.fd for e in self.entries if e.fd >= 0]
        refs = []
        for e in self.entries:
            if e.dref not in refs:
                refs.append(e.dref)
        if self.host.have_syncfs:
            # the part files were closed after writing: sync their file system
            devs = set(r.dev for r in refs)
            if len(devs) == 1:
                try:
                    if syncfs(refs[0].fd):
                        return refs, True
                except OSError:
                    pass
            os.sync()
            return refs, False
        for fd in fds:
            os.fsync(fd)
        return refs, False

    def commit(self):
        """Make every entry durable and final; returns nothing, reports
        per-file failures to the job."""
        job = self.job
        entries, self.entries = self.entries, []
        finals, self.finals = self.finals, []
        self.bytes = 0
        try:
            if entries:
                self.entries = entries
                refs, whole = self._sync()
                self.entries = []
                for e in entries:               # synced: closed before the rename (9p)
                    if e.fd >= 0:
                        os.close(e.fd)
                        e.fd = -1
                ok = []
                for e in entries:
                    try:
                        if e.kind == "link":
                            os.link(e.link, e.name, dst_dir_fd=e.dref.fd)
                        else:
                            os.rename(e.part, e.name, src_dir_fd=e.dref.fd, dst_dir_fd=e.dref.fd)
                        ok.append(e)
                    except OSError as exc:
                        self._drop_part(e)
                        job.file_error(e.idx, e.rel, exc)
                if whole and refs:
                    syncfs(refs[0].fd)
                else:
                    for r in refs:
                        os.fsync(r.fd)
                self.host.batch_done(job, ok)
        finally:
            for e in entries:
                self.release(e)
            for fn, args, refs in finals:
                try:
                    fn(*args)
                except OSError as exc:
                    job.warn("dir", exc)
                finally:
                    for r in refs:
                        r.put()

    def _drop_part(self, e):
        if e.kind != "link" and e.part is not None:
            try:
                os.unlink(e.part, dir_fd=e.dref.fd)
            except OSError:
                pass
            e.part = None

    @staticmethod
    def release(e):
        if e.fd >= 0:
            os.close(e.fd)
            e.fd = -1
        e.dref.put()
        if e.sref is not None:
            e.sref.put()
            e.sref = None

    def abort(self):
        """Cancel: part files go, nothing is renamed, no source touched."""
        entries, self.entries = self.entries, []
        finals, self.finals = self.finals, []
        for e in entries:
            self._drop_part(e)
            self.release(e)
        for _fn, _args, refs in finals:
            for r in refs:
                r.put()


# ---- jobs --------------------------------------------------------------------------

WAIT = object()             # a job yields this when it waits (answers, nothing to do)
PARKED = object()           # an entry waits for an answer; the walk goes on

#: what a question offers, per kind
CHOICES = {
    "exists": ("overwrite", "skip", "rename", "newer", "cancel"),
    "denied": ("retry", "skip", "cancel"),
    "error": ("retry", "skip", "cancel"),
    "no-trash": ("delete", "skip", "cancel"),
    "limit": ("extract", "skip", "cancel"),     # F5.2: an archive's bomb limits
}
UNATTENDED = ("wait", "skip", "overwrite", "newer", "rename")
NICE = (None, "normal", "low", "idle")


def policy_answer(policy, kind):
    """The answer a job's ``unattended`` policy gives while nobody is
    attached (None: wait)."""
    if policy == "wait" or policy is None:
        return None
    if kind == "exists":
        return policy
    return "skip"


def _check_name(name):
    if not isinstance(name, str):
        raise JobError("bad-args", "name must be a string")
    b = os.fsencode(name)
    if not b or b in (b".", b"..") or b"/" in b or b"\0" in b or len(b) > NAME_MAX:
        raise JobError("bad-args", "name must be one path component")
    return b


def _check_path(p, what):
    if isinstance(p, str):
        p = os.fsencode(p)
    if not isinstance(p, bytes) or not p.startswith(b"/") or b"\0" in p:
        raise JobError("bad-args", "%s must be an absolute path" % what)
    while len(p) > 1 and p.endswith(b"/"):
        p = p[:-1]
    return p


def _opt_int(opts, key, default, lo, hi):
    v = opts.get(key, default)
    if v is None:
        return default
    if type(v) is not int or not lo <= v <= hi:
        raise JobError("bad-args", "option %s must be an integer %d..%d" % (key, lo, hi))
    return v


class Job(object):
    """One job: its description, counters, state and the generator that
    does the work."""

    def __init__(self, host, jid, spec):
        self.host = host
        self.id = jid
        self.op = spec["op"]
        self.sources = spec["sources"]
        self.target = spec.get("target")
        self.dests = spec.get("dests") or []
        self.opts = spec.get("options") or {}
        self.spec = spec
        self.state = "queued"
        self.created = spec.get("created") or time.time()
        self.started = None
        self.ended = None
        self.files = 0
        self.files_total = 0
        self.bytes = 0
        self.bytes_total = 0
        self.errors = 0
        self.skipped = 0
        self.warnings = 0
        self.current = b""
        self.message = ""
        self.gen = None
        self.not_before = 0.0
        self.blocked = False
        self.limit = _opt_int(self.opts, "limit", 0, 0, 1 << 62)
        self.nice = self.opts.get("nice")
        self.allow = 0.0
        self.batch = None
        self.dirty = False
        self.sent_at = 0.0
        self.speed = 0.0
        self._sp_t = 0.0
        self._sp_b = 0
        self.results = []               # checksum results (first ones)
        self.rows = []                  # result rows of find, du, verify, compare, checksum (F7)
        self.rows_total = 0
        self.rows_released = False
        self.max_rows = _opt_int(self.opts, "max_results", jobops.DEFAULT_ROWS, 1,
                                 jobops.MAX_ROWS) if isinstance(self.opts, dict) else \
            jobops.DEFAULT_ROWS
        self.out_fd = None
        self.links = {}                 # (dev, ino) -> target path of the first copy
        self.recent_errors = []
        self.journal = None             # journal.Journal while the job runs
        self.jpath = None               # its file
        self.resume = None              # journal.State of an interrupted run
        self.resumed = False
        self.questions = {}             # id -> question (public fields + "_do")
        self.answered = collections.deque()   # (question, answer, name) to act on
        self.auto = {}                  # kind -> answer given for all
        self.next_q = 0
        self.prev_state = None
        self.policy = self.opts.get("unattended", "wait")

    # ---- reporting ----
    def summary(self):
        eta = None
        if self.speed > 0 and self.bytes_total > self.bytes:
            eta = round((self.bytes_total - self.bytes) / self.speed, 1)
        d = {"job": self.id, "op": self.op, "state": self.state,
             "sources": [_fs(s) for s in self.sources], "target": _fs(self.target),
             "files": self.files, "files_total": self.files_total,
             "bytes": self.bytes, "bytes_total": self.bytes_total,
             "errors": self.errors, "skipped": self.skipped, "warnings": self.warnings,
             "current": _fs(self.current), "speed": round(self.speed), "eta": eta,
             "created": self.created, "started": self.started, "ended": self.ended,
             "limit": self.limit, "nice": self.nice, "message": self.message,
             "unattended": self.policy, "auto": dict(self.auto),
             "questions": [public_question(q) for q in self.questions.values()],
             # F6.2: resumed by itself after a restart (default) or waits for a yes
             "persistent": self.opts.get("persistent", True) is not False,
             "resumed": self.resumed}
        if self.op == "checksum" and self.results:
            d["results"] = self.results
        if self.has_rows():
            d["found"] = self.rows_total
        return d

    def has_rows(self):
        """Does this kind of job keep result rows (F7)?"""
        if self.op == "checksum":
            return True
        ext = jobops.OPS.get(self.op)
        return ext is not None and ext.rows

    def add_row(self, row):
        """One more result row (kept up to ``max_rows``; all are counted)."""
        self.rows_total += 1
        if len(self.rows) < self.max_rows and not self.rows_released:
            self.rows.append(row)
        self.dirty = True

    def progress(self):
        d = {"job": self.id, "state": self.state, "bytes": self.bytes,
             "bytes_total": self.bytes_total, "files": self.files,
             "files_total": self.files_total, "current": _fs(self.current),
             "speed": round(self.speed), "eta": self.summary()["eta"],
             "errors": self.errors, "skipped": self.skipped}
        if self.has_rows():
            d["found"] = self.rows_total
        return d

    def account(self, nbytes):
        """``nbytes`` more were written: counters, speed, bandwidth slot."""
        self.bytes += nbytes
        self.dirty = True
        now = _now()
        dt = now - self._sp_t
        if dt >= 0.5:
            inst = (self.bytes - self._sp_b) / dt
            self.speed = inst if not self.speed else 0.6 * inst + 0.4 * self.speed
            self._sp_t, self._sp_b = now, self.bytes
        if self.limit:
            self.allow = max(self.allow, now - 0.25) + nbytes / self.limit
            if self.allow > now:
                self.not_before = self.allow

    def chunk(self):
        """Bytes per step: smaller under a bandwidth limit, so the limit is
        kept smoothly."""
        if self.limit:
            return max(64 << 10, min(CHUNK, self.limit // 8))
        return CHUNK

    def file_done(self, nfiles=1):
        self.files += nfiles
        self.dirty = True

    def file_error(self, idx, rel, exc, skipped=True):
        code, msg = error_code(exc)
        self.errors += 1
        self.dirty = True
        path = self.src_path(idx, rel)
        self.host.event({"kind": "file", "job": self.id, "path": _fs(path),
                         "error": code, "message": msg})
        if len(self.recent_errors) < 100:
            self.recent_errors.append([_fs(path), code, msg])

    def warn(self, what, exc):
        self.warnings += 1

    def src_path(self, idx, rel):
        if idx is None or idx >= len(self.sources):
            return rel
        return _join(self.sources[idx], rel)

    def dst_path(self, idx, rel):
        return _join(self.dests[idx], rel)


def public_question(q):
    return dict((k, v) for k, v in q.items() if not k.startswith("_"))


class Ctrl(object):
    """A controller connection (the server)."""

    def __init__(self, sock):
        self.sock = sock
        self.sock.setblocking(False)
        self.fd = sock.fileno()
        self.reader = proto.Reader(sock, accept=HOST_TYPES)
        self.writer = proto.Writer(sock)
        self.hello = False


class Host(object):
    def __init__(self, name, ctrl_sock=None, listen=True):
        tune()
        self.name = name
        self.pid = os.getpid()
        self.euid = os.geteuid()
        self.egid = os.getegid()
        self.loop = Loop()
        self.loop.on_error = self._on_error
        self.ctrl = None
        self.listener = None
        self._sock_ino = None
        self.jobs = {}                  # id -> Job, in start order
        self.copier = Copier()
        self.attached = 0
        self.stopping = False
        self.events = 0                 # events sent (numbered, F6.3)
        self._next = 0
        self.lock_fd = -1
        self.dir = None
        self.started = time.time()
        self.exit_when_idle = False
        self._ioprio = None
        self.ioprio_ok = None
        self._hb = None
        self._syncfs = None
        self.umask = os.umask(0o022)
        os.umask(self.umask)
        if ctrl_sock is not None:
            self._set_ctrl(ctrl_sock)
        self.listen_ok = listen

    @property
    def have_syncfs(self):
        """Loaded on first use (ctypes costs memory an idle host does not
        need)."""
        if self._syncfs is None:
            self._syncfs = have_syncfs()
        return self._syncfs

    # ---- start-up ----
    def setup(self):
        """Lock, state dir, listening socket. Raises ``JobError("busy")``
        when another host of this name runs."""
        import fcntl
        self.dir = jobs_dir()
        lock = os.path.join(self.dir, self.name + ".lock")
        fd = paths.open_private(lock, os.O_RDWR, exist_ok=True)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise JobError("busy", "another job host of %r runs" % self.name)
        self.lock_fd = fd
        os.ftruncate(fd, 0)
        os.pwrite(fd, b"%d\n" % self.pid, 0)
        self._load_journals()
        if self.listen_ok:
            self._listen()

    def _load_journals(self):
        """Unfinished journals become jobs in state ``interrupted`` (only
        their headers are read); old finished ones are removed."""
        journal.remove_old(self.dir)
        for path in journal.list_journals(self.dir)[0]:
            h = journal.read_header(path)
            try:
                spec = spec_from_header(h["spec"])
                jid = str(h["job"])
            except (TypeError, KeyError, ValueError):
                continue                        # damaged: left for a person to look at
            spec["created"] = h.get("created")
            job = Job(self, jid, spec)
            job.state = "interrupted"
            job.jpath = path
            self.jobs[jid] = job

    def _listen(self):
        path = socket_path(self.name)
        try:
            os.unlink(path)                     # we hold the lock: a socket there is stale
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            s.bind(path)
        finally:
            os.umask(old)
        self._sock_ino = os.lstat(path).st_ino
        s.listen(4)
        s.setblocking(False)
        self.listener = s
        self.sock_path = path
        self.loop.add_reader(s.fileno(), self._accept)

    def _accept(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            try:
                _pid, uid, _gid = _PEERCRED.unpack(sock.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED.size))
            except OSError:
                sock.close()
                continue
            if uid != os.getuid():
                sock.close()
                continue
            self._set_ctrl(sock)

    def _set_ctrl(self, sock):
        """A new controller replaces the old one (whose connection closes)."""
        if self.ctrl is not None:
            self._drop_ctrl(replaced=True)
        c = Ctrl(sock)
        self.ctrl = c
        self.attached = 0
        self.loop.add_reader(c.fd, self._readable)

    def _drop_ctrl(self, replaced=False):
        c = self.ctrl
        if c is None:
            return
        self.ctrl = None
        self.loop.remove(c.fd)
        try:
            c.sock.close()
        except OSError:
            pass
        self.set_attached(0)
        if not replaced:
            self._maybe_exit()

    def _on_error(self, fn, exc):
        import traceback
        sys.stderr.write("conmux job host: error in %r: %s\n%s" % (fn, exc, traceback.format_exc()))
        sys.stderr.flush()

    # ---- the controller connection ----
    def _readable(self):
        c = self.ctrl
        if c is None:
            return
        try:
            for mtype, payload in c.reader.read():
                obj = hload(payload)
                if mtype == H_HELLO:
                    c.hello = True
                    self.send(H_HELLO, self.hello_info())
                elif mtype == H_REQ:
                    self._request(obj)
                if self.ctrl is not c:
                    return
        except (ValueError, OSError):
            self._drop_ctrl()
            return
        if c.reader.eof:
            self._drop_ctrl()

    def hello_info(self):
        return {"version": HOST_VERSION, "pid": self.pid, "name": self.name,
                "jobs": [j.summary() for j in self.jobs.values()]}

    def send(self, mtype, obj):
        c = self.ctrl
        if c is None:
            return
        try:
            if not c.writer.send(mtype, hdump(obj)):
                self.loop.add_writer(c.fd, self._writable)
        except OSError:
            self._drop_ctrl()

    def _writable(self):
        c = self.ctrl
        if c is None:
            return
        try:
            if c.writer.flush():
                self.loop.remove_writer(c.fd)
        except OSError:
            self._drop_ctrl()

    def event(self, obj):
        self.events += 1
        obj["n"] = self.events          # F6.3: a gap in "n" would be a lost event
        self.send(H_EVENT, obj)

    def _request(self, obj):
        req = obj.get("req", 0)
        op = obj.get("op")
        try:
            fn = getattr(self, "op_" + str(op), None)
            if fn is None:
                raise JobError("bad-args", "unknown host request %r" % (op,))
            result = fn(obj)
            self.send(H_REPLY, {"req": req, "ok": True, "result": result or {}})
        except JobError as e:
            self.send(H_REPLY, {"req": req, "ok": False,
                                "result": {"error": e.code, "message": e.message}})
        except (TypeError, ValueError, KeyError) as e:
            self.send(H_REPLY, {"req": req, "ok": False,
                                "result": {"error": "bad-args", "message": str(e)}})

    # ---- requests ----
    def op_start(self, obj):
        spec = self.parse_spec(obj.get("spec") or {})
        self._next += 1
        jid = "%s-%d-%d" % (time.strftime("%Y%m%d%H%M%S"), self.pid, self._next)
        spec["created"] = time.time()
        job = Job(self, jid, spec)
        ext = jobops.OPS.get(spec["op"])
        if ext is None or ext.journal:
            try:
                job.journal = journal.Journal.create(self.dir, jid, {
                    "job": jid, "spec": spec_to_header(spec), "created": spec["created"],
                    "host_pid": self.pid})
            except (OSError, paths.PathError) as e:
                raise JobError("journal", "cannot write the journal: %s" % e)
            job.jpath = job.journal.path
        self.jobs[jid] = job
        self.event(dict(job.summary(), kind="state"))
        self._schedule()
        return {"job": jid, "summary": job.summary()}

    def op_list(self, obj):
        """The jobs this host knows and the history: summaries of finished
        journals (the last ``HISTORY_MAX``, 7 days at most) of jobs that
        are no longer in memory."""
        hist = []
        if self.dir is not None:
            for path in journal.list_journals(self.dir)[1][-HISTORY_MAX:]:
                jid = os.path.basename(path)[:-len(journal.DONE_SUFFIX)]
                if jid in self.jobs:
                    continue
                final = journal.read_final(path)
                if final is not None:
                    hist.append(final)
        return {"jobs": [j.summary() for j in self.jobs.values()], "history": hist}

    def op_attached(self, obj):
        n = obj.get("n", 0)
        if type(n) is not int or n < 0:
            raise JobError("bad-args", "attached must be a count")
        self.set_attached(n)
        return {}

    def op_status(self, obj):
        return {"pid": self.pid, "rss_kb": rss_kb(), "modules": sorted(sys.modules),
                "jobs": len(self.jobs), "running": sum(1 for j in self.jobs.values()
                                                        if j.state in ("running", "scanning")),
                "attached": self.attached, "socket": getattr(self, "sock_path", None),
                "copy_methods": self.copier.used, "timers": self.loop.timers(),
                "ioprio": self.ioprio_ok, "events": self.events,
                "uptime": round(time.time() - self.started, 3)}

    def op_control(self, obj):
        job = self._job(obj)
        action = obj.get("action")
        value = obj.get("value")
        if action == "cancel":
            self.cancel(job)
        elif action == "resume" and job.state == "interrupted":
            self.resume_interrupted(job)
        elif action == "resume":
            self.unpause(job)
        elif action == "pause":
            self.pause(job)
        elif action == "limit":
            if type(value) is not int or not 0 <= value <= 1 << 62:
                raise JobError("bad-args", "limit must be bytes per second (0: none)")
            job.limit = value
            job.allow = 0.0
            job.not_before = 0.0
            self._state(job)
        elif action == "nice":
            if value not in NICE:
                raise JobError("bad-args", "nice must be idle, low, normal or null")
            job.nice = value
            self._state(job)
        elif action == "unattended":
            if value not in UNATTENDED:
                raise JobError("bad-args", "unattended must be one of %s" % ", ".join(UNATTENDED))
            job.policy = value
            if self.attached == 0:
                self._apply_policy(job)
            self._state(job)
        else:
            extra = jobops.control(self, job, action, value)
            if extra is None:
                raise JobError("bad-args", "unknown action %r" % (action,))
            return extra
        return {"summary": job.summary()}

    def resume_interrupted(self, job):
        """Read an interrupted job's journal and queue the job again."""
        try:
            st = journal.load(job.jpath)
        except (OSError, ValueError) as e:
            raise JobError("journal", "cannot read the journal: %s" % e)
        job.resume = st
        job.resumed = True
        job.journal = journal.Journal.reopen(job.jpath, st.valid)
        self.restore_answers(job, st.answers)
        job.state = "queued"
        self._state(job)
        self._schedule()

    def restore_answers(self, job, answers):
        """Answers given for all in an earlier run apply again."""
        for a in answers:
            if a.get("kind") in CHOICES and a.get("answer") in CHOICES[a["kind"]]:
                job.auto[a["kind"]] = a["answer"]

    # ---- pause, questions, policy ----
    def pause(self, job):
        """A paused job is not stepped (0 CPU); its batch is committed
        first, so what it did is durable and journaled."""
        if job.state not in ("queued", "scanning", "running", "waiting"):
            raise JobError("bad-state", "job %s is %s" % (job.id, job.state))
        job.prev_state = job.state
        job.state = "paused"
        if job.batch is not None and len(job.batch):
            try:
                job.batch.commit()
            except OSError as e:
                job.message = "%s: %s" % error_code(e)
        self._state(job)
        self._schedule()

    def unpause(self, job):
        if job.state != "paused":
            raise JobError("bad-state", "job %s is %s" % (job.id, job.state))
        prev = job.prev_state or "running"
        if job.gen is None:
            prev = "queued"
        elif job.blocked:
            prev = "waiting"
        elif prev in ("queued", "waiting"):
            prev = "running"
        job.state = prev
        job.not_before = 0.0
        job.allow = 0.0
        self._state(job)
        self._schedule()

    def ask(self, job, kind, path, target, info, do, rec=None):
        """Put a question about one entry; the job goes on with the other
        entries. ``do(answer, name)`` is a generator that acts on the
        answer later. An answer given for all, or the unattended policy
        while nobody is attached, answers at once."""
        q = {"job": job.id, "type": kind, "path": _fs(path), "target": _fs(target),
             "choices": list(CHOICES[kind]), "info": info, "_do": do, "_rec": rec}
        auto = job.auto.get(kind)
        if auto is None and self.attached == 0:
            auto = policy_answer(job.policy, kind)
        job.next_q += 1
        q["question"] = job.next_q
        if auto is not None and auto in CHOICES[kind]:
            q["auto"] = True
            job.answered.append((q, auto, None))
            return PARKED
        job.questions[q["question"]] = q
        self.event(dict(public_question(q), kind="question"))
        job.dirty = True
        return PARKED

    def op_answer(self, obj):
        job = self._job(obj)
        qid = obj.get("question")
        q = job.questions.get(qid)
        if q is None:
            raise JobError("no-such-question", "no question %r in job %s" % (qid, job.id))
        answer = obj.get("answer")
        if answer not in q["choices"]:
            raise JobError("bad-args", "answer must be one of %s" % ", ".join(q["choices"]))
        name = obj.get("name")
        if name is not None:
            if answer != "rename":
                raise JobError("bad-args", "a name goes with rename only")
            name = _check_name(name)
        if answer == "cancel":
            self.cancel(job)
            return {"summary": job.summary()}
        self._answer(job, q, answer, name)
        if obj.get("all") and answer != "retry":
            job.auto[q["type"]] = answer
            if job.journal is not None:
                job.journal.answer({"kind": q["type"], "answer": answer})
            for other in list(job.questions.values()):
                if other["type"] == q["type"]:
                    self._answer(job, other, answer, None)
        return {"summary": job.summary()}

    def _answer(self, job, q, answer, name):
        job.questions.pop(q["question"], None)
        job.answered.append((q, answer, name))
        self.event({"kind": "answered", "job": job.id, "question": q["question"],
                    "answer": answer})
        if job.blocked:
            job.blocked = False
            if job.state == "waiting":
                job.state = "running"
            self._state(job)
            self._schedule()

    def set_attached(self, n):
        self.attached = n
        if n == 0:
            for job in list(self.jobs.values()):
                if job.questions:
                    self._apply_policy(job)

    def _apply_policy(self, job):
        """Nobody is attached: the job's policy answers what waits."""
        for q in list(job.questions.values()):
            a = policy_answer(job.policy, q["type"])
            if a is not None:
                q["auto"] = True
                self._answer(job, q, a, None)

    def _drain(self, job):
        """Act on the answers that came in (a generator)."""
        while job.answered:
            q, answer, name = job.answered.popleft()
            if answer == "skip":
                job.skipped += 1
                job.dirty = True
                rec = q.get("_rec")
                if rec is not None and job.journal is not None:
                    job.journal.done(rec[0], rec[1], journal.K_SKIPPED)
                continue
            try:
                yield from q["_do"](answer, name)
            except (OSError, JobError) as exc:
                rec = q.get("_rec") or (None, b"")
                job.file_error(rec[0], rec[1], exc)

    def _wait_answers(self, job):
        """The walk is over: act on answers until no question is left,
        waiting (no CPU) while some are open."""
        while True:
            if job.answered:
                yield from self._drain(job)
                continue
            if job.questions:
                job.current = b""
                if job.batch is not None and len(job.batch):
                    job.batch.commit()          # what is done is final while it waits
                yield WAIT
                continue
            return

    def op_quit(self, obj):
        """Exit once no job is active (tests, ``kill-server``)."""
        self.exit_when_idle = True
        self.loop.call_later(0, self._maybe_exit)
        return {}

    def _job(self, obj):
        job = self.jobs.get(obj.get("job"))
        if job is None:
            raise JobError("no-such-job", "no job %r" % (obj.get("job"),))
        return job

    # ---- the job description ----
    def parse_spec(self, spec):
        op = spec.get("op")
        ext = jobops.OPS.get(op)
        if ext is not None:
            return ext.parse(self, spec)
        if op not in OPS:
            raise JobError("bad-args", "op must be one of %s"
                           % ", ".join(OPS + tuple(sorted(jobops.OPS))))
        opts = spec.get("options") or {}
        if not isinstance(opts, dict):
            raise JobError("bad-args", "options must be an object")
        srcs = spec.get("sources") or []
        if op in ("mkdir", "symlink"):
            srcs = []
        else:
            if not isinstance(srcs, list) or not srcs or len(srcs) > 100000:
                raise JobError("bad-args", "sources must be a list of paths")
            srcs = [_check_path(s, "source") for s in srcs]
        target = spec.get("target")
        if op in ("copy", "move", "mkdir", "symlink") or (op == "checksum" and target):
            target = _check_path(target, "target")
        else:
            target = None
        out = {"op": op, "sources": srcs, "target": target, "options": opts}
        if op in ("delete", "move"):
            for s in srcs:
                if s == b"/":
                    raise JobError("bad-args", "refusing to %s /" % op)
        if op in ("copy", "move"):
            out["dests"] = self._dests(srcs, target)
        elif op == "chown":
            uid = _opt_int(opts, "uid", -1, -1, (1 << 32) - 2)
            gid = _opt_int(opts, "gid", -1, -1, (1 << 32) - 2)
            if self.euid != 0:
                if uid not in (-1, self.euid):
                    raise JobError("permission", "only root may give files to another user")
                if gid != -1 and gid != self.egid and gid not in os.getgroups():
                    raise JobError("permission", "you are not a member of group %d" % gid)
        elif op == "chmod":
            if "mode" not in opts and "set" not in opts and "clear" not in opts:
                raise JobError("bad-args", "chmod needs mode, set or clear")
            for k in ("mode", "set", "clear"):
                _opt_int(opts, k, 0, 0, 0o7777)
        elif op == "symlink":
            lt = opts.get("link_to")
            if not isinstance(lt, str) or not lt or "\0" in lt:
                raise JobError("bad-args", "symlink needs link_to")
        elif op == "checksum":
            if opts.get("algo", "sha256") not in ("sha256", "md5"):
                raise JobError("bad-args", "algo must be sha256 or md5")
            if not isinstance(opts.get("relative", False), bool):
                raise JobError("bad-args", "relative must be true or false")
            _opt_int(opts, "max_results", jobops.DEFAULT_ROWS, 1, jobops.MAX_ROWS)
        _opt_int(opts, "limit", 0, 0, 1 << 62)
        if opts.get("unattended", "wait") not in UNATTENDED:
            raise JobError("bad-args", "unattended must be one of %s" % ", ".join(UNATTENDED))
        if opts.get("nice") not in NICE:
            raise JobError("bad-args", "nice must be idle, low or normal")
        return out

    def _dests(self, srcs, target):
        """Where each source goes: into ``target`` when it is a directory;
        else ``target`` is the new name of a single source (its parent must
        exist); several sources and no such directory: it is created."""
        try:
            tst = os.stat(target)
            is_dir = stat.S_ISDIR(tst.st_mode)
        except FileNotFoundError:
            tst = None
            is_dir = False
        if not is_dir and tst is not None and len(srcs) > 1:
            raise JobError("not-dir", "%s is not a directory" % _fs(target))
        if tst is None and len(srcs) > 1:
            os.mkdir(target, 0o777)
            is_dir = True
        dests = []
        for s in srcs:
            base = os.path.basename(s)
            d = _join(target, base) if is_dir else target
            if d == s:
                raise JobError("same-file", "%s is the source itself" % _fs(s))
            rs = os.path.realpath(s)
            rd = os.path.realpath(os.path.dirname(d))
            if rd == rs or rd.startswith(rs + b"/"):
                raise JobError("into-itself", "cannot copy %s into itself" % _fs(s))
            dests.append(d)
        if not is_dir:
            parent = os.path.dirname(target)
            if not os.path.isdir(parent):
                raise JobError("not-found", "%s does not exist" % _fs(parent))
        return dests

    # ---- scheduling ----
    def _schedule(self):
        running = sum(1 for j in self.jobs.values()
                      if j.gen is not None and j.state in ("running", "scanning"))
        for j in self.jobs.values():
            if running >= MAX_RUNNING:
                break
            if j.state == "queued" and j.gen is None:
                self._begin(j)
                running += 1

    def _begin(self, job):
        job.started = time.time()
        job.batch = Batch(self, job)
        job.gen = self._run_job(job)
        job.state = "running"
        job._sp_t = _now()
        self._state(job)

    def _state(self, job):
        job.dirty = False
        job.sent_at = _now()
        self.event(dict(job.summary(), kind="state"))

    def _runnable(self):
        return [j for j in self.jobs.values()
                if j.gen is not None and j.state in ("running", "scanning") and not j.blocked]

    def run(self):
        loop = self.loop
        while not self.stopping:
            now = _now()
            run = []
            wait = None
            for j in self._runnable():
                if j.not_before > now:
                    w = j.not_before - now
                    wait = w if wait is None or w < wait else wait
                else:
                    run.append(j)
                if j.dirty:
                    w = j.sent_at + PROGRESS_INTERVAL - now
                    if w <= 0:
                        self._progress(j)
                    else:
                        wait = w if wait is None or w < wait else wait
            if run:
                loop.run_once(limit=0)
                for j in run:
                    if j.gen is not None and j.state in ("running", "scanning") and not j.blocked:
                        self._step(j)
            else:
                loop.run_once(limit=wait)
        self.close()
        return 0

    def _progress(self, job):
        job.dirty = False
        job.sent_at = _now()
        self.event(dict(job.progress(), kind="progress"))

    def _step(self, job):
        self._set_ioprio(job.nice)
        end = _now() + SLICE
        gen = job.gen
        try:
            while True:
                r = next(gen)
                if r is WAIT:
                    if job.answered:
                        continue                # answered meanwhile: go on
                    job.blocked = True
                    if job.state in ("running", "scanning"):
                        job.state = "waiting"
                    self._state(job)
                    self._schedule()
                    break
                if job.gen is not gen or job.state not in ("running", "scanning"):
                    break
                now = _now()
                if now >= end or job.not_before > now:
                    break
        except StopIteration:
            self._finish(job, "done")
        except Exception as e:  # noqa: BLE001 - a bug fails the job, not the host
            code, msg = error_code(e)
            if not isinstance(e, (OSError, JobError)):
                self._on_error(self._step, e)
            job.message = "%s: %s" % (code, msg)
            self._finish(job, "failed")

    def _finish(self, job, state):
        if job.gen is not None:
            g, job.gen = job.gen, None
            if state != "done":
                try:
                    g.close()
                except Exception:  # noqa: BLE001
                    pass
        if job.batch is not None:
            # also on cancel: the files of the batch are complete; only the
            # part of a file in progress goes (its generator removed it)
            try:
                job.batch.commit()
            except OSError as e:
                job.message = "%s: %s" % error_code(e)
                state = "failed"
                job.batch.abort()
            job.batch = None
        job.state = state
        job.ended = time.time()
        job.current = b""
        self.job_ended(job)
        self._state(job)
        self._schedule()
        self._maybe_exit()

    def job_ended(self, job):
        """The job ended: its checksum output, the part files a killed run
        left (resumed jobs), the journal's final state; old journals and
        old ended jobs go."""
        if job.out_fd is not None:
            self._end_checksums(job)
        if job.resumed:
            self._cleanup_parts(job)
        if job.journal is not None:
            try:
                job.journal.finish(job.summary())
            except OSError as e:
                job.message = job.message or "journal: %s" % e
            job.journal = None
        job.resume = None
        jobops.release_old(self)
        if self.dir is not None:
            journal.remove_old(self.dir)
        ended = [j for j in self.jobs.values() if j.state in ENDED and j is not job]
        for j in ended[:max(0, len(ended) - KEEP_ENDED)]:
            del self.jobs[j.id]

    def _cleanup_parts(self, job):
        """Remove the part files named by the journal's PART records that
        are still there (completed files were renamed away)."""
        if job.jpath is None:
            return
        try:
            for _idx, path in journal.records(job.jpath, journal.R_PART):
                if not path.endswith(PART_SUFFIX):
                    continue
                try:
                    st = os.lstat(path)
                    if not stat.S_ISDIR(st.st_mode):
                        os.unlink(path)
                except OSError:
                    pass
        except (OSError, ValueError):
            pass

    def cancel(self, job):
        if job.state in ENDED:
            return
        for q in list(job.questions.values()):
            self.event({"kind": "answered", "job": job.id, "question": q["question"],
                        "answer": "cancel"})
        job.questions.clear()
        job.answered.clear()
        if job.gen is None:
            if job.state == "interrupted" and job.jpath is not None:
                try:
                    job.journal = journal.Journal.reopen(job.jpath, journal.scan_end(job.jpath))
                except (OSError, ValueError, paths.PathError):
                    job.journal = None
                job.resumed = True
            job.state = "cancelled"
            job.ended = time.time()
            self.job_ended(job)
            self._state(job)
            return
        self._finish(job, "cancelled")

    def _maybe_exit(self):
        if self.ctrl is not None and not self.exit_when_idle:
            return
        if any(j.state in ACTIVE for j in self.jobs.values()):
            return
        self.stopping = True

    def close(self):
        for j in list(self.jobs.values()):
            if j.gen is not None:
                try:
                    j.gen.close()
                except Exception:  # noqa: BLE001
                    pass
            if j.journal is not None:
                j.journal.close()
                j.journal = None
        if self.listener is not None:
            self.loop.remove(self.listener.fileno())
            self.listener.close()
            self.listener = None
            try:
                if os.lstat(self.sock_path).st_ino == self._sock_ino:
                    os.unlink(self.sock_path)
            except OSError:
                pass
        if self.ctrl is not None:
            try:
                while self.ctrl.writer.pending:
                    self.ctrl.sock.setblocking(True)
                    self.ctrl.writer.flush()
            except OSError:
                pass
            self.ctrl.sock.close()
            self.ctrl = None
        if self.lock_fd >= 0:
            os.close(self.lock_fd)
            self.lock_fd = -1

    def _set_ioprio(self, nice):
        if nice == self._ioprio:
            return
        self._ioprio = nice
        self.ioprio_ok = set_ioprio(nice)

    # ---- the work ----
    def _run_job(self, job):
        op = job.op
        if op in ("copy", "move"):
            yield from self._transfer(job)
        elif op == "delete":
            yield from self._delete(job)
        elif op == "mkdir":
            self._mkdir(job)
        elif op == "symlink":
            self._symlink(job)
        elif op in ("chmod", "chown"):
            yield from self._attrs(job)
        elif op == "checksum":
            yield from self._checksum(job)
        elif op in jobops.OPS:
            yield from jobops.OPS[op].run(self, job)
        yield from self._wait_answers(job)
        if job.batch is not None and len(job.batch):
            job.batch.commit()

    def batch_done(self, job, entries):
        """The entries of a batch are renamed and synced: count them and,
        for a move, remove the sources (only now: their targets are final
        and verified)."""
        verify = job.op == "move" or self.verify_algo(job)
        for e in entries:
            if verify and e.kind != "link" and not self._verify(job, e):
                continue
            self.file_committed(job, e)
        if job.journal is not None:
            job.journal.sync()
        job.dirty = True

    def file_committed(self, job, e):
        """A target is final, durable and verified: journal it; a move then
        removes the source (VERIFIED, unlink, REMOVED: in this order)."""
        jr = job.journal
        if job.op == "move":
            if jr is not None:
                jr.verified(e.idx, e.rel, e.size)
            if self._remove_source(job, e.idx, e.rel, e.sref.fd, e.sname, e.st) and jr is not None:
                jr.removed(e.idx, e.rel)
        elif jr is not None:
            jr.done(e.idx, e.rel, journal.K_COPIED, e.size)
        job.file_done()

    def _verify(self, job, e):
        """A committed target has the size the source had when it was read."""
        try:
            st = os.stat(e.name, dir_fd=e.dref.fd, follow_symlinks=False)
        except OSError as exc:
            job.file_error(e.idx, e.rel, exc)
            return False
        if stat.S_ISREG(st.st_mode) and st.st_size != e.size:
            job.file_error(e.idx, e.rel, JobError("verify", "target size %d, source %d"
                                                   % (st.st_size, e.size)))
            return False
        return True

    def _remove_source(self, job, idx, rel, dfd, name, st):
        """Remove a moved file's source, unless it changed since it was
        copied (then it stays and the file counts as an error)."""
        try:
            cur = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if (cur.st_ino, cur.st_size, cur.st_mtime_ns) != (st.st_ino, st.st_size, st.st_mtime_ns):
                job.file_error(idx, rel, JobError("changed", "the source changed while it "
                                                  "was copied: kept"))
                return False
            os.unlink(name, dir_fd=dfd)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            job.file_error(idx, rel, exc)
            return False

    # ---- copy and move ----
    def _scan(self, job, idx, src, st):
        """Count files and bytes of a source for the totals (cheap: names
        and lstat only, the dentry cache serves the copy afterwards)."""
        if not stat.S_ISDIR(st.st_mode):
            job.files_total += 1
            job.bytes_total += st.st_size if stat.S_ISREG(st.st_mode) else 0
            return
        try:
            w = Walk(None, src, st, one_fs=job.op in ("move", "delete"))
        except OSError:
            return
        n = 0
        try:
            while True:
                try:
                    ev = w.next()
                except OSError:
                    break
                if ev is None:
                    break
                if ev[0] == ENTRY:
                    job.files_total += 1
                    s = ev[4]
                    if stat.S_ISREG(s.st_mode):
                        job.bytes_total += s.st_size
                n += 1
                if n % WALK_STEP == 0:
                    yield
        finally:
            w.close()

    def _transfer(self, job):
        move = job.op == "move"
        starts = []
        job.state = "scanning"
        for idx, src in enumerate(job.sources):
            try:
                st = os.lstat(src)
            except OSError as exc:
                job.file_error(idx, b"", exc)
                starts.append(None)
                continue
            dst = job.dests[idx]
            try:
                dparent = os.stat(os.path.dirname(dst))
            except OSError as exc:
                job.file_error(idx, b"", exc)
                starts.append(None)
                continue
            same = move and st.st_dev == dparent.st_dev
            starts.append((st, same))
            if not same:
                yield from self._scan(job, idx, src, st)
        job.state = "running"
        self._state(job)
        for idx, src in enumerate(job.sources):
            if starts[idx] is None:
                continue
            st, same = starts[idx]
            yield from self._transfer_one(job, idx, src, job.dests[idx], st, same)

    def _transfer_one(self, job, idx, src, dst, st, same):
        """One source: renamed where it can be (same file system move),
        else copied (a file, a link, a FIFO, or a tree walked)."""
        sparent = os.path.dirname(src) or b"/"
        dparent = os.path.dirname(dst) or b"/"
        sname = os.path.basename(src)
        dname = os.path.basename(dst)
        spfd = os.open(sparent, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
        sref = Ref(spfd)
        try:
            dpfd = os.open(dparent, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
        except OSError:
            sref.put()
            raise
        dref = Ref(dpfd)
        try:
            if same and not self._exists(dref.fd, dname):
                try:
                    os.rename(sname, dname, src_dir_fd=sref.fd, dst_dir_fd=dref.fd)
                    job.current = b""
                    self.moved(job, idx, b"", st)
                    return
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        job.file_error(idx, b"", exc)
                        return
                    same = False
            if stat.S_ISDIR(st.st_mode):
                yield from self._tree(job, idx, sref, sname, st, dref, dname, same)
            else:
                yield from self._entry(job, idx, b"", sref, sname, st, dref, dname, same)
        finally:
            sref.put()
            dref.put()

    def moved(self, job, idx, rel, st):
        """A whole entry moved by one rename."""
        if job.journal is not None:
            job.journal.done(idx, rel, journal.K_MOVED, st.st_size)
        job.file_done()
        if not stat.S_ISDIR(st.st_mode) and stat.S_ISREG(st.st_mode):
            job.bytes += st.st_size

    @staticmethod
    def _exists(dfd, name):
        try:
            os.stat(name, dir_fd=dfd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def _tree(self, job, idx, sref, sname, st, dref, dname, same):
        """Walk a source directory: create the target directories, copy
        (or rename, ``same``) each entry; directories get their mode and
        times when their contents are in; a move removes each emptied
        source directory."""
        move = job.op == "move"
        w = Walk(sref.fd, sname, st, one_fs=move)
        dstack = []                     # (dst Ref, same) per level
        n = 0
        try:
            while True:
                if job.answered:
                    yield from self._drain(job)
                try:
                    ev = w.next()
                except (OSError, JobError) as exc:
                    job.file_error(idx, b"", exc)
                    break
                if ev is None:
                    break
                kind = ev[0]
                if kind == ENTRY:
                    _, lv, name, rel, est = ev
                    dtop, lsame = dstack[-1]
                    job.current = rel
                    yield from self._entry(job, idx, rel, lv.ref, name, est, dtop, name, lsame)
                elif kind == ENTER:
                    _, lv, rel, est = ev
                    if dstack:
                        pdst, psame = dstack[-1]
                        name = lv.name
                    else:
                        pdst, psame, name = dref, same, dname
                    if psame and (pdst.fresh or not self._exists(pdst.fd, name)):
                        parent = w.parent()
                        pfd = parent.ref.fd if parent is not None else sref.fd
                        try:
                            os.rename(lv.name, name, src_dir_fd=pfd, dst_dir_fd=pdst.fd)
                            w.skip()
                            self.moved(job, idx, rel, est)
                            continue
                        except OSError as exc:
                            if exc.errno != errno.EXDEV:
                                job.file_error(idx, rel, exc)
                                w.skip()
                                continue
                            psame = False
                    try:
                        dfd, fresh = self._target_dir(pdst.fd, name, pdst.fresh)
                    except (OSError, JobError) as exc:
                        job.file_error(idx, rel, exc)
                        w.skip()
                        continue
                    dstack.append((Ref(dfd, fresh), psame))
                elif kind == LEAVE:
                    _, lv, rel, est = ev
                    dtop, lsame = dstack.pop()
                    parent = w.stack[-1] if w.stack else None
                    pfd_ref = parent.ref if parent is not None else sref
                    refs = [dtop, lv.ref]
                    if move:
                        refs.append(pfd_ref)
                    job.batch.final(self._finish_dir, (job, idx, rel, dtop, lv, est, pfd_ref,
                                                       move), refs)
                    dtop.put()
                else:
                    _, lv, name, rel, exc = ev
                    job.file_error(idx, rel, exc)
                n += 1
                if job.batch.due():
                    job.batch.commit()
                if n % WALK_STEP == 0:
                    yield
        finally:
            for r, _s in dstack:
                r.put()
            w.close()

    def _target_dir(self, pfd, name, parent_fresh=False):
        """Create (0700 until its contents are in) or reuse a target
        directory; returns its fd and whether this run created it (then no
        entry in it needs an existence check)."""
        try:
            os.mkdir(name, 0o700, dir_fd=pfd)
            fresh = True
        except FileExistsError:
            st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            if not stat.S_ISDIR(st.st_mode):
                raise JobError("not-dir", "the target exists and is not a directory")
            fresh = False
        return open_dir(pfd, name), fresh

    def _finish_dir(self, job, idx, rel, dtop, lv, st, pref, remove_src):
        try:
            copy_meta(lv.ref.fd, dtop.fd, st, self.euid, self.egid, job.warn)
        except OSError as exc:
            job.warn("dir", exc)
        if remove_src:
            try:
                os.rmdir(lv.name, dir_fd=pref.fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    job.warn("rmdir", exc)

    def _entry(self, job, idx, rel, sref, name, st, dref, dname, same):
        """One non-directory: rename (``same``), or copy into a part file.
        A small regular file joins the batch; a large one is copied in
        steps and committed on its own."""
        bname = os.fsencode(dname) if isinstance(dname, str) else dname
        try:
            if job.resume is not None and self._resumed_entry(job, idx, rel, sref, name, st,
                                                               dref, bname):
                return
            if not dref.fresh and self._exists(dref.fd, bname):
                bname = yield from self._conflict(job, idx, rel, sref, name, st, dref, bname, same)
                if bname is PARKED:
                    return
                if bname is None:
                    if job.journal is not None:
                        job.journal.done(idx, rel, journal.K_SKIPPED)
                    return
            yield from self._do_entry(job, idx, rel, sref, name, st, dref, bname, same)
        except (OSError, JobError) as exc:
            if isinstance(exc, OSError) and exc.errno in _ASK_ERRNOS:
                self._ask_error(job, idx, rel, st, bname, same, exc)
            else:
                job.file_error(idx, rel, exc)

    def _do_entry(self, job, idx, rel, sref, name, st, dref, bname, same):
        """Write one non-directory (the target name is decided)."""
        mode = st.st_mode
        if same:
            try:
                os.rename(name, bname, src_dir_fd=sref.fd, dst_dir_fd=dref.fd)
                self.moved(job, idx, rel, st)
                return
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
        if stat.S_ISREG(mode):
            if st.st_nlink > 1 and self._hardlink(job, idx, rel, sref, name, st, dref, bname):
                return
            if st.st_size > LARGE or (job.limit and st.st_size > job.chunk()):
                yield from self._copy_large(job, idx, rel, sref, name, st, dref, bname)
            else:
                self._copy_small(job, idx, rel, sref, name, st, dref, bname)
        elif stat.S_ISLNK(mode):
            self._copy_link(job, idx, rel, sref, name, st, dref, bname)
        elif stat.S_ISFIFO(mode):
            self._copy_fifo(job, idx, rel, sref, name, st, dref, bname)
        else:
            raise JobError("special", "sockets and devices are not copied")

    def _places(self, job, idx, rel):
        """Source parent, source name, target parent, target name of an
        entry, as paths (for an entry acted on after its walk moved on)."""
        if rel:
            d, n = os.path.split(rel)
            sp = _join(job.sources[idx], d) if d else job.sources[idx]
            dp = _join(job.dests[idx], d) if d else job.dests[idx]
            return sp, n, dp, n
        src, dst = job.sources[idx], job.dests[idx]
        return (os.path.dirname(src) or b"/", os.path.basename(src),
                os.path.dirname(dst) or b"/", os.path.basename(dst))

    def _later(self, job, idx, rel, same, how):
        """A generator factory: act on an entry again by its paths, with
        ``how(answer, name, sref, name, st, dref, bname)`` deciding the
        target name (None: skip)."""
        def do(answer, newname):
            sp, sname, dp, dname = self._places(job, idx, rel)
            sref = Ref(os.open(sp, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC))
            try:
                dref = Ref(os.open(dp, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC))
            except OSError:
                sref.put()
                raise
            try:
                st = os.stat(sname, dir_fd=sref.fd, follow_symlinks=False)
                bname = how(answer, newname, st, dref, dname)
                if bname is None:              # (counted as skipped by _resolve)
                    if job.journal is not None:
                        job.journal.done(idx, rel, journal.K_SKIPPED)
                    return
                job.current = rel
                try:
                    yield from self._do_entry(job, idx, rel, sref, sname, st, dref, bname, same)
                except OSError as exc:
                    if exc.errno in _ASK_ERRNOS:
                        self._ask_error(job, idx, rel, st, bname, same, exc)
                        return
                    raise
                job.batch.commit()
                if job.op == "move":
                    self._prune_sources(job, idx, sp)
            finally:
                sref.put()
                dref.put()
        return do

    def _prune_sources(self, job, idx, sp):
        """After an entry acted on late, remove the source directories it
        left empty, up to the source itself."""
        top = job.sources[idx]
        cur = sp
        while cur == top or cur.startswith(top + b"/"):
            try:
                os.rmdir(cur)
            except OSError:
                return
            if cur == top:
                return
            cur = os.path.dirname(cur)

    def _ask_error(self, job, idx, rel, st, bname, same, exc):
        code, msg = error_code(exc)
        kind = "denied" if exc.errno in (errno.EACCES, errno.EPERM) else "error"
        sp, sname, dp, _dn = self._places(job, idx, rel)
        return self.ask(job, kind, _join(sp, sname), _join(dp, bname),
                        {"error": code, "message": msg},
                        self._later(job, idx, rel, same, lambda a, n, s, d, dn: bname),
                        (idx, rel))

    def _resumed_entry(self, job, idx, rel, sref, name, st, dref, bname):
        """A resumed job meets an entry: True when it is finished already
        (the done set says so, or its target equals the source: a DONE
        lost with the machine); a move then removes the source if its
        target is in place."""
        known = job.resume.has(idx, rel)
        same = self._target_equal(dref, bname, st)
        if not known and not same:
            return False
        if job.op == "move":
            if not same:
                return False                    # copied again over its own target
            jr = job.journal
            if not known and jr is not None:
                jr.verified(idx, rel, st.st_size)
            if self._remove_source(job, idx, rel, sref.fd, name, st) and jr is not None:
                jr.removed(idx, rel)
        elif not known and job.journal is not None:
            job.journal.done(idx, rel, journal.K_SAME, st.st_size)
        job.file_done()
        if stat.S_ISREG(st.st_mode):
            job.bytes += st.st_size
        return True

    @staticmethod
    def _target_equal(dref, bname, st):
        try:
            t = os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
        except OSError:
            return False
        if stat.S_IFMT(t.st_mode) != stat.S_IFMT(st.st_mode):
            return False
        if stat.S_ISREG(st.st_mode):
            return t.st_size == st.st_size and t.st_mtime_ns == st.st_mtime_ns
        return True

    def _conflict(self, job, idx, rel, sref, name, st, dref, bname, same=False):
        """The target exists. Returns the name to write (the same one to
        replace it, another one for ``rename``), None to skip the file, or
        PARKED: a question was put (``overwrite`` ``ask``, the default)
        and the walk goes on; the file is written when it is answered."""
        how = job.opts.get("overwrite", "ask")
        if how == "ask":
            how = job.auto.get("exists")
        if how is None:
            info = {"source": self._brief(st)}
            try:
                info["target"] = self._brief(os.stat(bname, dir_fd=dref.fd, follow_symlinks=False))
            except OSError:
                pass
            sp, sname, dp, _dn = self._places(job, idx, rel)

            def decide(answer, newname, cur, d, dn):
                if answer == "rename" and newname:
                    return newname
                return self._resolve(job, answer, cur, d, bname)
            return self.ask(job, "exists", _join(sp, sname), _join(dp, bname), info,
                            self._later(job, idx, rel, same, decide), (idx, rel))
        return self._resolve(job, how, st, dref, bname)
        yield  # noqa: unreachable - makes this a generator

    @staticmethod
    def _brief(st):
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "mode": st.st_mode}

    def _resolve(self, job, how, st, dref, bname):
        if how == "overwrite":
            return bname
        if how == "rename":
            return free_name(dref.fd, bname)
        if how == "newer":
            try:
                tst = os.stat(bname, dir_fd=dref.fd, follow_symlinks=False)
            except FileNotFoundError:
                return bname
            if st.st_mtime_ns > tst.st_mtime_ns:
                return bname
        if how in ("skip", "newer"):
            job.skipped += 1
            job.dirty = True
            return None
        raise JobError("exists", "the target exists")

    def _hardlink(self, job, idx, rel, sref, name, st, dref, bname):
        """A further name of a file copied in this run becomes a hard link
        to its copy (after the batch holding the copy is committed)."""
        key = (st.st_dev, st.st_ino)
        first = job.links.get(key)
        if first is None:
            job.links[key] = job.dst_path(idx, rel)
            return False
        job.batch.commit()
        os.link(first, bname, dst_dir_fd=dref.fd)
        os.fsync(dref.fd)
        jr = job.journal
        if job.op == "move":
            if jr is not None:
                jr.verified(idx, rel, st.st_size)
            if self._remove_source(job, idx, rel, sref.fd, name, st) and jr is not None:
                jr.removed(idx, rel)
        elif jr is not None:
            jr.done(idx, rel, journal.K_LINKED, st.st_size)
        job.file_done()
        return True

    def _open_src(self, sref, name, st):
        sfd = os.open(name, _SRC_FLAGS, dir_fd=sref.fd)
        try:
            fst = os.fstat(sfd)
        except OSError:
            os.close(sfd)
            raise
        if not stat.S_ISREG(fst.st_mode) or fst.st_ino != st.st_ino or fst.st_dev != st.st_dev:
            os.close(sfd)
            raise JobError("changed", "the source changed")
        return sfd, fst

    def _entry_obj(self, job, idx, rel, dref, part, bname, fd, size, sref, name, st, kind="file"):
        e = _Entry()
        e.dref = dref.get()
        e.part = part
        e.name = bname
        e.fd = fd
        e.size = size
        e.sref = sref.get()
        e.sname = name
        e.st = st
        e.idx = idx
        e.rel = rel
        e.kind = kind
        e.link = None
        return e

    def _copy_small(self, job, idx, rel, sref, name, st, dref, bname):
        """A small file: copied into its part file now, committed with the
        batch. (Worker threads were tried: on this kernel four threads
        creating files in one directory took 4x the time of one.)"""
        part = part_name(bname)
        self.part_created(job, idx, rel, part)
        e = self._entry_obj(job, idx, rel, dref, part, bname, -1, st.st_size, sref, name, st)
        try:
            self._small_work(e, job)
        except BaseException:
            Batch.release(e)
            raise
        job.account(e.size)
        job.batch.add(e)

    def _small_work(self, e, job):
        """Copy one small file into its part file."""
        sref, dref = e.sref, e.dref
        sfd = os.open(e.sname, _SRC_FLAGS, dir_fd=sref.fd)
        try:
            fst = os.fstat(sfd)
            st = e.st
            if not stat.S_ISREG(fst.st_mode) or fst.st_ino != st.st_ino or fst.st_dev != st.st_dev:
                raise JobError("changed", "the source changed")
            e.st = fst
            e.size = fst.st_size
            # created with its final bits (no fchmod later) plus owner write,
            # without which user.* xattrs could not be set
            perm = (stat.S_IMODE(fst.st_mode) & 0o777) | 0o200
            dfd = os.open(e.part, _PART_FLAGS, perm, dir_fd=dref.fd)
            try:
                key = self._copy_key(fst, dref)
                spans = Copier.segments(sfd, 0, fst.st_size) if is_sparse(fst) else \
                    ((0, fst.st_size),)
                for a, b in spans:
                    last = a
                    for last in self.copier.chunks(sfd, dfd, a, b, key, CHUNK):
                        pass
                    if last < b:
                        raise JobError("changed", "the source shrank while it was copied")
                if is_sparse(fst):
                    os.ftruncate(dfd, fst.st_size)
                copy_meta(sfd, dfd, fst, self.euid, self.egid, job.warn,
                          perm if perm & ~self.umask == perm else None)
                if self.verify_algo(job):
                    self._check_digest(job, sfd, dfd)
                if self.have_syncfs:
                    os.close(dfd)           # syncfs does not need it
                    dfd = -1
                e.fd = dfd
            except BaseException:
                if dfd >= 0:
                    os.close(dfd)
                try:
                    os.unlink(e.part, dir_fd=dref.fd)
                except OSError:
                    pass
                raise
        finally:
            os.close(sfd)

    @staticmethod
    def verify_algo(job):
        v = job.opts.get("verify", "size")
        return v if v in ("sha256", "md5") else None

    def _check_digest(self, job, sfd, dfd):
        """Compare the digests of source and target (``verify`` option);
        raises ``JobError("verify")`` when they differ."""
        algo = self.verify_algo(job)
        a = b = None
        for a in self._digest(sfd, algo):
            pass
        for b in self._digest(dfd, algo, reopen=True):
            pass
        if a != b:
            raise JobError("verify", "the copy differs from the source (%s)" % algo)

    def _digest(self, fd, algo, reopen=False):
        """Hash ``fd`` from offset 0 (``reopen``: through a new read-only
        open of the same file); a generator yielding None per MiB and the
        hex digest last."""
        import hashlib
        if reopen:
            fd = os.open("/proc/self/fd/%d" % fd, os.O_RDONLY | _O_CLOEXEC)
        try:
            h = hashlib.new(algo)
            mv = self._hbuf()
            off = 0
            while True:
                k = os.preadv(fd, [mv], off)
                if not k:
                    break
                h.update(mv[:k])
                off += k
                if k == BUF:
                    yield None
            yield h.hexdigest()
        finally:
            if reopen:
                os.close(fd)

    def _hbuf(self):
        if self._hb is None:
            self._hb = memoryview(bytearray(BUF))
        return self._hb

    def part_created(self, job, idx, rel, part):
        """A part file is about to be made: PART record with its path."""
        if job.journal is None:
            return
        if rel:
            d = os.path.dirname(rel)
            parent = _join(job.dests[idx], d) if d else job.dests[idx]
        else:
            parent = os.path.dirname(job.dests[idx])
        job.journal.part(idx, _join(parent, part))

    def _copy_key(self, fst, dref):
        """The (source dev, target dev) key of the copy method; the first
        time a target device is seen on a network or 9p file system the
        method starts at read/write (measured on WSL's /mnt/d: 1 MiB
        read/write 183 MB/s, sendfile 92-100 MB/s)."""
        key = (fst.st_dev, dref.dev)
        if key not in self.copier.method:
            self.copier.method[key] = 2 if fs_type_of_fd(dref.fd) in RW_FS else 0
        return key

    def _copy_data(self, job, sfd, dfd, fst, start, key):
        """Copy the data of a regular file from ``start`` (holes stay
        holes); a generator yielding the offset reached after each chunk."""
        size = fst.st_size
        sparse = is_sparse(fst)
        spans = Copier.segments(sfd, start, size) if sparse else ((start, size),)
        chunk = job.chunk()
        for a, b in spans:
            last = a
            for off in self.copier.chunks(sfd, dfd, a, b, key, chunk):
                job.account(off - last)
                last = off
                yield off
            if last < b:
                raise JobError("changed", "the source shrank while it was copied")
        if sparse:
            os.ftruncate(dfd, size)

    def _copy_large(self, job, idx, rel, sref, name, st, dref, bname):
        """A large file: copied in steps (other jobs and the controller run
        between them), synced, renamed, the directory synced; then a move
        removes the source."""
        sfd, fst = self._open_src(sref, name, st)
        part = part_name(bname)
        dfd = -1
        try:
            start = 0
            if job.resume is not None:
                dfd, start = self._reopen_part(job, idx, rel, fst, dref, part)
            if dfd < 0:
                self.part_created(job, idx, rel, part)
                dfd = os.open(part, _PART_FLAGS, 0o600, dir_fd=dref.fd)
            job.account(start)
            jr = job.journal
            mark = start + SYNC_BYTES
            last = start
            for off in self._copy_data(job, sfd, dfd, fst, start, self._copy_key(fst, dref)):
                writeback(dfd, last, off - last)    # start writing it out now
                last = off
                if off >= mark and jr is not None:
                    os.fdatasync(dfd)           # the data first, then the record
                    jr.progress(idx, rel, off, fst)
                    mark = off + SYNC_BYTES
                yield
            copy_meta(sfd, dfd, fst, self.euid, self.egid, job.warn)
            os.fsync(dfd)
            algo = self.verify_algo(job)
            if algo:
                a = b = None
                for a in self._digest(sfd, algo):
                    yield
                for b in self._digest(dfd, algo, reopen=True):
                    yield
                if a != b:
                    raise JobError("verify", "the copy differs from the source (%s)" % algo)
            # closed before the rename: on 9p (WSL's /mnt/c) a file renamed
            # while open cannot be found by its new name afterwards
            os.close(dfd)
            dfd = -1
            os.rename(part, bname, src_dir_fd=dref.fd, dst_dir_fd=dref.fd)
            part = None
            os.fsync(dref.fd)
            e = self._entry_obj(job, idx, rel, dref, None, bname, -1, fst.st_size, sref, name, fst)
            try:
                if self._verify(job, e):
                    self.file_committed(job, e)
                    if job.journal is not None:
                        job.journal.sync()
            finally:
                Batch.release(e)
        finally:
            os.close(sfd)
            if dfd >= 0:
                os.close(dfd)
            if part is not None:
                try:
                    os.unlink(part, dir_fd=dref.fd)
                except OSError:
                    pass

    @staticmethod
    def _reopen_part(job, idx, rel, fst, dref, part):
        """A resumed large file: its part file again, cut to the last
        journaled offset, when the source is the one that was being copied
        (size, mtime, inode) and the part holds that much. -> (fd, offset);
        fd -1 to start over."""
        p = job.resume.partial(idx, rel)
        if p is None:
            return -1, 0
        off, size, mtime, ino = p
        if (size, mtime, ino) != (fst.st_size, fst.st_mtime_ns & _M64, fst.st_ino) or off > size:
            return -1, 0
        try:
            fd = os.open(part, os.O_WRONLY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=dref.fd)
        except OSError:
            return -1, 0
        try:
            pst = os.fstat(fd)
            if not stat.S_ISREG(pst.st_mode) or pst.st_size < off:
                os.close(fd)
                return -1, 0
            os.ftruncate(fd, off)
        except OSError:
            os.close(fd)
            return -1, 0
        return fd, off

    def _copy_link(self, job, idx, rel, sref, name, st, dref, bname):
        target = os.readlink(name, dir_fd=sref.fd)
        part = part_name(bname)
        self.part_created(job, idx, rel, part)
        try:
            os.unlink(part, dir_fd=dref.fd)
        except FileNotFoundError:
            pass
        os.symlink(target, part, dir_fd=dref.fd)
        try:
            os.chown(part, st.st_uid, st.st_gid, dir_fd=dref.fd, follow_symlinks=False)
        except OSError:
            pass
        try:
            os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=dref.fd,
                     follow_symlinks=False)
        except (OSError, NotImplementedError):
            pass
        job.batch.add(self._entry_obj(job, idx, rel, dref, part, bname, -1, 0, sref, name, st,
                                      kind="symlink"))

    def _copy_fifo(self, job, idx, rel, sref, name, st, dref, bname):
        part = part_name(bname)
        self.part_created(job, idx, rel, part)
        try:
            os.unlink(part, dir_fd=dref.fd)
        except FileNotFoundError:
            pass
        os.mkfifo(part, 0o600, dir_fd=dref.fd)
        try:
            os.chmod(part, stat.S_IMODE(st.st_mode), dir_fd=dref.fd)
            os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=dref.fd)
        except OSError:
            pass
        job.batch.add(self._entry_obj(job, idx, rel, dref, part, bname, -1, 0, sref, name, st,
                                      kind="fifo"))

    # ---- delete ----
    def _delete(self, job):
        trash = bool(job.opts.get("trash"))
        one_fs = not job.opts.get("cross_mounts")
        job.state = "scanning"
        sts = []
        for idx, src in enumerate(job.sources):
            try:
                st = os.lstat(src)
            except OSError as exc:
                job.file_error(idx, b"", exc)
                sts.append(None)
                continue
            sts.append(st)
            if not trash:
                yield from self._scan(job, idx, src, st)
            else:
                job.files_total += 1
        job.state = "running"
        self._state(job)
        for idx, src in enumerate(job.sources):
            st = sts[idx]
            if st is None:
                continue
            job.current = src
            if job.answered:
                yield from self._drain(job)
            if trash:
                try:
                    move_to_trash(src, st)
                    job.file_done()
                except JobError as exc:
                    if exc.code != "no-trash":
                        job.file_error(idx, b"", exc)
                        continue
                    self.ask(job, "no-trash", src, None, {"message": exc.message},
                             self._delete_later(job, idx, src, one_fs), (idx, b""))
                except OSError as exc:
                    job.file_error(idx, b"", exc)
                continue
            if not stat.S_ISDIR(st.st_mode):
                try:
                    os.unlink(src)
                    job.file_done()
                    job.bytes += st.st_size if stat.S_ISREG(st.st_mode) else 0
                except OSError as exc:
                    job.file_error(idx, b"", exc)
                continue
            parent = os.path.dirname(src) or b"/"
            pfd = os.open(parent, os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
            try:
                yield from self._delete_tree(job, idx, pfd, os.path.basename(src), st, one_fs)
            finally:
                os.close(pfd)

    def _delete_later(self, job, idx, src, one_fs):
        """No trash on that volume and the answer was ``delete``."""
        def do(answer, name):
            st = os.lstat(src)
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(src)
                job.file_done()
                return
            pfd = os.open(os.path.dirname(src) or b"/", os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
            try:
                yield from self._delete_tree(job, idx, pfd, os.path.basename(src), st, one_fs)
            finally:
                os.close(pfd)
        return do

    def _delete_tree(self, job, idx, pfd, name, st, one_fs):
        """Post-order removal through directory fds; symbolic links are
        removed, never followed; with ``one_fs`` a mount point inside is
        left alone (an error for that entry)."""
        w = Walk(pfd, name, st, one_fs=one_fs)
        n = 0
        try:
            while True:
                ev = w.next()
                if ev is None:
                    break
                kind = ev[0]
                if kind == ENTRY:
                    _, lv, nm, rel, est = ev
                    job.current = rel
                    try:
                        os.unlink(nm, dir_fd=lv.ref.fd)
                        job.file_done()
                        if stat.S_ISREG(est.st_mode):
                            job.bytes += est.st_size
                    except OSError as exc:
                        if exc.errno != errno.ENOENT:
                            job.file_error(idx, rel, exc)
                elif kind == LEAVE:
                    _, lv, rel, est = ev
                    parent = w.stack[-1] if w.stack else None
                    try:
                        os.rmdir(lv.name, dir_fd=parent.ref.fd if parent is not None else pfd)
                    except OSError as exc:
                        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                            job.file_error(idx, rel, exc)
                elif kind == ERROR:
                    _, lv, nm, rel, exc = ev
                    job.file_error(idx, rel, exc)
                n += 1
                if n % WALK_STEP == 0:
                    job.dirty = True
                    yield
        finally:
            w.close()

    # ---- small operations ----
    def _mkdir(self, job):
        mode = _opt_int(job.opts, "mode", 0o777, 0, 0o7777)
        job.files_total = 1
        if job.opts.get("parents"):
            os.makedirs(job.target, mode, exist_ok=True)
        else:
            try:
                os.mkdir(job.target, mode)
            except FileExistsError:
                if not (job.resumed and os.path.isdir(job.target)):
                    raise
        job.file_done()

    def _symlink(self, job):
        job.files_total = 1
        to = os.fsencode(job.opts["link_to"])
        try:
            os.symlink(to, job.target)
        except FileExistsError:
            if not (job.resumed and os.path.islink(job.target) and os.readlink(job.target) == to):
                raise
        job.file_done()

    def _attrs(self, job):
        rec = bool(job.opts.get("recursive"))
        for idx, src in enumerate(job.sources):
            try:
                st = os.lstat(src)
            except OSError as exc:
                job.file_error(idx, b"", exc)
                continue
            if rec and stat.S_ISDIR(st.st_mode):
                pfd = os.open(os.path.dirname(src) or b"/", os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
                try:
                    w = Walk(pfd, os.path.basename(src), st, one_fs=True)
                    n = 0
                    try:
                        while True:
                            ev = w.next()
                            if ev is None:
                                break
                            if ev[0] == ENTRY:
                                _, lv, nm, rel, est = ev
                                self._attr_one(job, idx, rel, lv.ref.fd, nm, est)
                            elif ev[0] == LEAVE:
                                _, lv, rel, est = ev
                                self._attr_fd(job, idx, rel, lv.ref.fd, est)
                            elif ev[0] == ERROR:
                                job.file_error(idx, ev[3], ev[4])
                            n += 1
                            if n % WALK_STEP == 0:
                                yield
                    finally:
                        w.close()
                finally:
                    os.close(pfd)
            else:
                self._attr_one(job, idx, b"", None, src, st)

    def _new_mode(self, job, st):
        o = job.opts
        if "mode" in o:
            return o["mode"]
        m = stat.S_IMODE(st.st_mode)
        return (m | o.get("set", 0)) & ~o.get("clear", 0)

    def _attr_fd(self, job, idx, rel, fd, st):
        try:
            if job.op == "chmod":
                os.fchmod(fd, self._new_mode(job, st))
            else:
                os.fchown(fd, job.opts.get("uid", -1), job.opts.get("gid", -1))
            job.file_done()
        except OSError as exc:
            job.file_error(idx, rel, exc)

    def _attr_one(self, job, idx, rel, dfd, name, st):
        """chmod/chown of one entry; symbolic links: chown of the link
        itself, chmod skips them (Linux has no mode on links)."""
        try:
            if job.op == "chmod":
                if stat.S_ISLNK(st.st_mode):
                    job.skipped += 1
                    return
                os.chmod(name, self._new_mode(job, st), dir_fd=dfd)
            else:
                os.chown(name, job.opts.get("uid", -1), job.opts.get("gid", -1), dir_fd=dfd,
                         follow_symlinks=False)
            job.file_done()
        except OSError as exc:
            job.file_error(idx, rel, exc)

    # ---- checksums ----
    def _checksum(self, job):
        import hashlib
        algo = job.opts.get("algo", "sha256")
        if job.target is not None:
            self._begin_checksums(job)
        job.state = "scanning"
        sts = []
        for idx, src in enumerate(job.sources):
            try:
                st = os.lstat(src)
            except OSError as exc:
                job.file_error(idx, b"", exc)
                sts.append(None)
                continue
            sts.append(st)
            yield from self._scan(job, idx, src, st)
        job.state = "running"
        self._state(job)
        for idx, src in enumerate(job.sources):
            st = sts[idx]
            if st is None:
                continue
            pfd = os.open(os.path.dirname(src) or b"/", os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC)
            pref = Ref(pfd)
            try:
                if stat.S_ISDIR(st.st_mode):
                    w = Walk(pfd, os.path.basename(src), st)
                    try:
                        while True:
                            ev = w.next()
                            if ev is None:
                                break
                            if ev[0] == ENTRY and stat.S_ISREG(ev[4].st_mode):
                                _, lv, nm, rel, est = ev
                                yield from self._hash_one(job, idx, rel, lv.ref, nm, est, hashlib,
                                                          algo)
                            elif ev[0] == ERROR:
                                job.file_error(idx, ev[3], ev[4])
                    finally:
                        w.close()
                elif stat.S_ISREG(st.st_mode):
                    yield from self._hash_one(job, idx, b"", pref, os.path.basename(src), st,
                                              hashlib, algo)
            finally:
                pref.put()

    def _hash_one(self, job, idx, rel, sref, name, st, hashlib, algo):
        job.current = rel or self.sources_name(job, idx)
        if job.resume is not None and job.resume.has(idx, rel):
            job.file_done()
            job.bytes += st.st_size
            return
        try:
            sfd, fst = self._open_src(sref, name, st)
        except (OSError, JobError) as exc:
            job.file_error(idx, rel, exc)
            return
        try:
            h = hashlib.new(algo)
            off = 0
            mv = self._hbuf()
            while True:
                k = os.preadv(sfd, [mv], off)
                if not k:
                    break
                h.update(mv[:k])
                off += k
                job.account(k)
                if k == BUF:
                    yield
            digest = h.hexdigest()
        except OSError as exc:
            job.file_error(idx, rel, exc)
            return
        finally:
            os.close(sfd)
        self.hashed(job, idx, rel, digest, st.st_size)

    @staticmethod
    def sources_name(job, idx):
        return os.path.basename(job.sources[idx])

    def hashed(self, job, idx, rel, digest, size=0):
        if job.journal is not None:
            job.journal.done(idx, rel, journal.K_HASHED, size, digest.encode("ascii"))
        path = job.src_path(idx, rel)
        if len(job.results) < 1000:
            job.results.append([_fs(path), digest])
        job.add_row([_fs(path), digest, size])
        if job.out_fd is not None:
            os.write(job.out_fd, checksum_line(digest, self._line_path(job, path)))
        job.file_done()

    @staticmethod
    def _line_path(job, path):
        """The name a checksum line carries: the path as it is, or with
        ``relative`` the path below the output file's directory (when the
        file is below it)."""
        if job.opts.get("relative") and job.target is not None:
            base = os.path.dirname(job.target).rstrip(b"/") + b"/"
            if path.startswith(base):
                return path[len(base):]
        return path

    @staticmethod
    def _out_part(job):
        return _join(os.path.dirname(job.target), part_name(os.path.basename(job.target)))

    def _begin_checksums(self, job):
        """The output file (``sha256sum`` format) is written as a part file
        line by line and renamed when the job is done."""
        job.out_fd = os.open(self._out_part(job), _PART_FLAGS, 0o666)
        if job.resume is not None:              # the lines of the earlier runs
            for idx, kind, _size, digest, rel in journal.records(job.jpath, journal.R_DONE):
                if kind == journal.K_HASHED:
                    os.write(job.out_fd, checksum_line(digest.decode("ascii"),
                                                       self._line_path(job, job.src_path(idx, rel))))

    def _end_checksums(self, job):
        fd, job.out_fd = job.out_fd, None
        part = self._out_part(job)
        try:
            if job.state == "done":
                os.fsync(fd)
                os.close(fd)
                fd = -1
                os.rename(part, job.target)
                return
        except OSError as exc:
            job.message = "output: %s: %s" % error_code(exc)
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(part)
        except OSError:
            pass


# ---- trash (freedesktop.org trash specification 1.0) -----------------------------

_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~/")


def _url_quote(p):
    return "".join(chr(c) if c in _SAFE else "%%%02X" % c for c in p)


def _mount_top(path, dev):
    """The top directory of the mount ``path`` is on."""
    cur = path
    while True:
        parent = os.path.dirname(cur) or b"/"
        if parent == cur:
            return cur
        try:
            if os.lstat(parent).st_dev != dev:
                return cur
        except OSError:
            return cur
        cur = parent


def _trash_dirs(path, st):
    """Candidate trash directories for ``path`` (its own volume only)."""
    uid = os.getuid()
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"),
                                                           ".local", "share")
    home_trash = os.path.join(os.fsencode(data), b"Trash")
    out = []
    try:
        hst = os.stat(os.path.dirname(home_trash))
        if hst.st_dev == st.st_dev:
            out.append((home_trash, False))
    except OSError:
        pass
    top = _mount_top(os.path.dirname(path) or b"/", st.st_dev)
    shared = os.path.join(top, b".Trash")
    try:
        sst = os.lstat(shared)
        if stat.S_ISDIR(sst.st_mode) and sst.st_mode & stat.S_ISVTX:
            out.append((os.path.join(shared, b"%d" % uid), top))
    except OSError:
        pass
    out.append((os.path.join(top, b".Trash-%d" % uid), top))
    return out


def move_to_trash(path, st):
    """Move ``path`` into the trash of its volume: a ``.trashinfo`` file
    first (created exclusively), then one rename; nothing is copied."""
    last = None
    for tdir, top in _trash_dirs(path, st):
        try:
            for sub in (tdir, os.path.join(tdir, b"files"), os.path.join(tdir, b"info")):
                try:
                    os.mkdir(sub, 0o700)
                except FileExistsError:
                    pass
                s = os.lstat(sub)
                if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid():
                    raise JobError("no-trash", "%s is not a trash directory of yours" % _fs(sub))
            if os.stat(tdir).st_dev != st.st_dev:
                continue
            base = os.path.basename(path)
            name = base
            n = 1
            while True:
                info = os.path.join(tdir, b"info", name + b".trashinfo")
                try:
                    fd = os.open(info, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
                                 | _O_CLOEXEC, 0o600)
                    break
                except FileExistsError:
                    n += 1
                    name = b"%s.%d" % (base, n)
            shown = path if not top else os.path.relpath(path, top)
            text = "[Trash Info]\nPath=%s\nDeletionDate=%s\n" % (
                _url_quote(shown), time.strftime("%Y-%m-%dT%H:%M:%S"))
            try:
                os.write(fd, text.encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.rename(path, os.path.join(tdir, b"files", name))
            except OSError:
                os.unlink(info)
                raise
            return
        except (OSError, JobError) as exc:
            last = exc
            continue
    if isinstance(last, OSError) and last.errno not in (errno.EXDEV,):
        raise last
    raise JobError("no-trash", "no trash on the volume of %s" % _fs(path))


# ---- I/O priority (optional) ------------------------------------------------------

_IOPRIO_SYSCALL = {"x86_64": 251, "aarch64": 30, "i686": 289, "i386": 289, "armv7l": 314,
                   "ppc64le": 273, "s390x": 282, "riscv64": 30}
_IOPRIO = {None: (0, 0), "normal": (2, 4), "low": (2, 7), "idle": (3, 0)}


def set_ioprio(nice):
    """``ioprio_set(IOPRIO_WHO_PROCESS, 0, class << 13 | level)`` through
    ctypes; False where it is not available (any failure is ignored)."""
    cls, level = _IOPRIO.get(nice, (0, 0))
    try:
        nr = _IOPRIO_SYSCALL.get(os.uname().machine)
        lib = _libc()
        if not nr or not lib:
            return False
        return lib.syscall(nr, 1, 0, (cls << 13) | level) == 0
    except Exception:  # noqa: BLE001 - optional
        return False


def rss_kb():
    try:
        with open("/proc/self/status", "rb") as f:
            for line in f:
                if line.startswith(b"VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


# ---- entry point ------------------------------------------------------------------

def _usage():
    sys.stderr.write("usage: python3 -m conmux.jobhost --name NAME [--fd FD] [--no-listen]\n")
    return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    name = paths.DEFAULT_NAME
    fd = None
    listen = True
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--name":
                i += 1
                name = paths.valid_name(argv[i])
            elif a == "--fd":
                i += 1
                fd = int(argv[i])
            elif a == "--no-listen":
                listen = False
            else:
                return _usage()
            i += 1
    except (IndexError, ValueError, paths.PathError):
        return _usage()
    if os.geteuid() != os.getuid() or os.getegid() != os.getgid():
        sys.stderr.write("conmux job host: refusing to run with raised privileges\n")
        return 1
    try:
        os.chdir("/")
    except OSError:
        pass
    sock = None
    if fd is not None:
        os.set_inheritable(fd, False)
        sock = socket.socket(fileno=fd)
    return serve(name, sock, listen)


def serve(name, sock, listen=True):
    """Run a host on controller socket ``sock`` (None: wait on the
    listening socket only) until it exits."""
    host = Host(name, sock, listen=listen)
    try:
        host.setup()
    except (JobError, OSError, paths.PathError) as e:
        code, msg = error_code(e) if not isinstance(e, paths.PathError) else ("failed", str(e))
        if sock is not None:
            try:
                sock.setblocking(True)
                sock.sendall(proto.pack(H_HELLO, hdump({"version": HOST_VERSION, "error": code,
                                                        "message": msg, "pid": os.getpid()})))
            except OSError:
                pass
        sys.stderr.write("conmux job host: %s\n" % msg)
        return 3
    if sock is None and not listen:
        return 2
    return host.run()


# ---- jobs added by the file manager extras (F7). They get this module (which is
# ``__main__`` when the host runs as ``python -m conmux.jobhost``), so that the
# classes they raise and catch are the ones the host uses.
from conmux import jobops_query  # noqa: E402
from conmux import jobops_write  # noqa: E402
jobops_query.register(sys.modules[__name__])
jobops_write.register(sys.modules[__name__])
from conmux import jobops_archive  # noqa: E402  (F5.2; the archive code loads on first use)
jobops_archive.register(sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main())
