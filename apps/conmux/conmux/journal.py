"""Job journals (F2.2): one append-only file per job in ``<state dir>/jobs``
(0600 in the 0700 state dir), so that a job interrupted by a kill of the job
host, a server crash or a reboot resumes where it stopped. Format:
``apps/conmux/docs/journal.md``.

    j = Journal.create(dir, job_id, header)     # magic + HEADER, fsynced
    j.part(idx, rel)                            # a part file is about to be made
    j.progress(idx, rel, offset, st)            # after fdatasync of the data below offset
    j.done(idx, rel, K_COPIED, size)            # after the target is renamed and synced
    j.sync()                                    # fsync of the journal (per batch)
    j.finish(summary)                           # STATE, fsync, renamed to <id>.done

    state = load(path)                          # header, done set, partial files
    state.has(idx, rel)                         # in the done set?

The done set is an ``array('Q')`` of 64-bit hashes (blake2b) of ``idx/rel``,
sorted, searched with ``bisect``: 8 bytes per finished file, not a set of
strings. Records are written with one ``os.write`` each (``O_APPEND``), so a
``kill -9`` loses none that was written; a crash of the machine can lose the
last ones, and a torn last record is cut off when the journal is read.
Standard library only.
"""
import binascii
import bisect
import heapq
import json
import os
import struct
import time
from array import array

from conmux import paths

__all__ = ["Journal", "load", "read_records", "key_hash", "list_journals", "remove_old",
           "VERSION", "MAGIC", "KEEP_DAYS"]

VERSION = 1
MAGIC = b"conmux-journal 1\n"
#: finished journals are kept this long (the jobs panel's history), then removed
KEEP_DAYS = 7
SUFFIX = ".journal"
DONE_SUFFIX = ".done"

# record types
R_HEADER = 1
R_DONE = 2
R_PART = 3
R_PROGRESS = 4
R_VERIFIED = 5
R_REMOVED = 6
R_STATE = 7
R_ANSWER = 8
R_RESUMED = 9
_LAST = R_RESUMED
# kinds of a DONE record
K_COPIED = 0                # copied: target renamed, synced, verified (size)
K_MOVED = 1                 # moved by one rename (same file system)
K_SKIPPED = 2               # skipped (an answer or the overwrite option)
K_DELETED = 3
K_HASHED = 4                # checksum job: the digest follows
K_LINKED = 5                # a hard link to an earlier copy
K_SAME = 6                  # resume found the target equal to the source

_HEAD = struct.Struct("<IB")            # payload length, type
_CRC = struct.Struct("<I")
_FOOT = struct.Struct("<I")             # after STATE: its record's length
MAX_RECORD = 16 << 20


_BLAKE = None


def key_hash(idx, rel):
    """The done-set key of entry ``rel`` (bytes) below source ``idx``.
    (hashlib is imported on first use: an idle host does not need it.)"""
    global _BLAKE
    if _BLAKE is None:
        import hashlib
        _BLAKE = hashlib.blake2b
    return int.from_bytes(_BLAKE(b"%d/" % idx + rel, digest_size=8).digest(), "little")


def _vb(n):
    out = bytearray()
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _uv(b, p):
    v = 0
    shift = 0
    while True:
        c = b[p]
        p += 1
        v |= (c & 0x7F) << shift
        if c < 0x80:
            return v, p
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _record(rtype, payload):
    body = bytes((rtype,)) + payload
    return _HEAD.pack(len(payload), rtype) + payload + _CRC.pack(binascii.crc32(body))


def _jdump(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _fsync_dir(d):
    fd = os.open(d, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Journal(object):
    """The writing side of one job's journal."""

    def __init__(self, path, fd):
        self.path = path
        self.fd = fd
        self.records = 0
        self.dirty = False

    @classmethod
    def create(cls, directory, job_id, header):
        path = os.path.join(directory, job_id + SUFFIX)
        fd = paths.open_private(path, os.O_WRONLY | os.O_APPEND)
        j = cls(path, fd)
        h = dict(header)
        h["version"] = VERSION
        os.write(fd, MAGIC + _record(R_HEADER, _jdump(h)))
        os.fsync(fd)
        _fsync_dir(directory)
        return j

    @classmethod
    def reopen(cls, path, valid):
        """Append to an existing journal, cutting a torn tail at ``valid``
        bytes first."""
        fd = paths.open_private(path, os.O_WRONLY | os.O_APPEND, exist_ok=True)
        if os.fstat(fd).st_size != valid:
            os.ftruncate(fd, valid)
        j = cls(path, fd)
        j._write(R_RESUMED, _jdump({"time": time.time(), "pid": os.getpid()}))
        j.sync()
        return j

    def _write(self, rtype, payload):
        os.write(self.fd, _record(rtype, payload))
        self.records += 1
        self.dirty = True

    def part(self, idx, rel):
        """A part file for ``rel`` is about to be created (lets a cancel
        or the end of a resumed job remove what a killed run left)."""
        self._write(R_PART, _vb(idx) + rel)

    def progress(self, idx, rel, offset, st):
        """The first ``offset`` bytes of ``rel``'s part file are on disk
        (the caller ran ``fdatasync`` first); ``st`` is the source's stat
        when the copy began, so a resume can tell it did not change."""
        self._write(R_PROGRESS, b"".join((_vb(idx), _vb(offset), _vb(st.st_size),
                                          _vb(st.st_mtime_ns & ((1 << 64) - 1)),
                                          _vb(st.st_ino), rel)))

    def done(self, idx, rel, kind, size=0, digest=b""):
        """``rel`` is finished (the caller made its target durable)."""
        self._write(R_DONE, b"".join((_vb(idx), bytes((kind, len(digest))), _vb(size),
                                      digest, rel)))

    def verified(self, idx, rel, size):
        """Move: the target of ``rel`` is renamed, synced and verified; its
        source is removed next."""
        self._write(R_VERIFIED, _vb(idx) + _vb(size) + rel)

    def removed(self, idx, rel):
        """Move: the source of ``rel`` is gone."""
        self._write(R_REMOVED, _vb(idx) + rel)

    def answer(self, obj):
        """An answer that applies to all (F2.3), kept for a resume."""
        self._write(R_ANSWER, _jdump(obj))

    def sync(self):
        if self.dirty:
            os.fsync(self.fd)
            self.dirty = False

    def finish(self, summary):
        """The job ended: STATE (with a footer, so the history reads it from
        the end), fsync, renamed to ``<id>.done``, the directory synced."""
        rec = _record(R_STATE, _jdump(summary))
        os.write(self.fd, rec + _FOOT.pack(len(rec)))
        os.fsync(self.fd)
        os.close(self.fd)
        self.fd = -1
        d = os.path.dirname(self.path)
        new = self.path[:-len(SUFFIX)] + DONE_SUFFIX
        os.rename(self.path, new)
        _fsync_dir(d)
        self.path = new

    def close(self):
        if self.fd >= 0:
            try:
                self.sync()
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1


# ---- reading -------------------------------------------------------------------

def read_records(path, limit=None):
    """Yield ``(type, payload bytes, end offset)`` for every intact record;
    stops at the first torn or damaged one (or after ``limit`` records).
    Raises ``ValueError`` when the file is not a journal."""
    with open(path, "rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise ValueError("%s is not a conmux journal" % path)
        pos = len(MAGIC)
        n = 0
        while limit is None or n < limit:
            head = f.read(_HEAD.size)
            if len(head) < _HEAD.size:
                return
            length, rtype = _HEAD.unpack(head)
            if length > MAX_RECORD or not 1 <= rtype <= _LAST:
                return
            payload = f.read(length)
            crc = f.read(_CRC.size)
            if len(payload) < length or len(crc) < _CRC.size:
                return
            if _CRC.unpack(crc)[0] != binascii.crc32(bytes((rtype,)) + payload):
                return
            pos += _HEAD.size + length + _CRC.size
            n += 1
            yield rtype, payload, pos
            if rtype == R_STATE:
                f.read(_FOOT.size)
                pos += _FOOT.size


def parse_done(p):
    idx, q = _uv(p, 0)
    kind, dlen = p[q], p[q + 1]
    size, q = _uv(p, q + 2)
    digest = p[q:q + dlen]
    return idx, kind, size, digest, p[q + dlen:]


def parse_idx_rel(p):
    idx, q = _uv(p, 0)
    return idx, p[q:]


def parse_verified(p):
    idx, q = _uv(p, 0)
    size, q = _uv(p, q)
    return idx, size, p[q:]


def parse_progress(p):
    idx, q = _uv(p, 0)
    vals = []
    for _ in range(4):
        v, q = _uv(p, q)
        vals.append(v)
    return idx, vals[0], vals[1], vals[2], vals[3], p[q:]


def scan_end(path):
    """Where the intact records of a journal end (bytes)."""
    end = len(MAGIC)
    for rtype, _p, e in read_records(path):
        end = e + (_FOOT.size if rtype == R_STATE else 0)
    return end


def read_header(path):
    """The header (dict) of a journal, or None."""
    try:
        for rtype, payload, _end in read_records(path, limit=1):
            if rtype == R_HEADER:
                return json.loads(payload.decode("ascii"))
    except (OSError, ValueError):
        pass
    return None


def read_final(path):
    """The STATE summary at the end of a finished journal (through its
    footer), or None."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size < _FOOT.size + _HEAD.size:
                return None
            f.seek(size - _FOOT.size)
            (n,) = _FOOT.unpack(f.read(_FOOT.size))
            if n > MAX_RECORD or n > size - _FOOT.size:
                return None
            f.seek(size - _FOOT.size - n)
            rec = f.read(n)
        length, rtype = _HEAD.unpack_from(rec, 0)
        payload = rec[_HEAD.size:_HEAD.size + length]
        (crc,) = _CRC.unpack_from(rec, _HEAD.size + length)
        if rtype != R_STATE or crc != binascii.crc32(bytes((rtype,)) + payload):
            return None
        return json.loads(payload.decode("ascii"))
    except (OSError, ValueError, struct.error):
        return None


class State(object):
    """What a journal says about an interrupted job."""

    def __init__(self):
        self.header = None
        self.valid = 0              # bytes of intact records
        self.done = array("Q")      # sorted hashes of finished entries
        self.progress = {}          # hash -> (offset, size, mtime_ns, ino) of partial files
        self.answers = []
        self.final = None
        self.ndone = 0
        self.nparts = 0
        self.runs = 1

    def has(self, idx, rel):
        d = self.done
        h = key_hash(idx, rel)
        i = bisect.bisect_left(d, h)
        return i < len(d) and d[i] == h

    def partial(self, idx, rel):
        return self.progress.get(key_hash(idx, rel))


SORT_CHUNK = 1 << 18


def _sorted_array(a):
    """``a`` sorted, without a list of all of it for large ones: chunks of
    ``SORT_CHUNK`` sorted and merged."""
    if len(a) <= SORT_CHUNK:
        return array("Q", sorted(a))
    runs = [array("Q", sorted(a[i:i + SORT_CHUNK])) for i in range(0, len(a), SORT_CHUNK)]
    out = array("Q")
    out.extend(heapq.merge(*runs))
    return out


def load(path):
    """Read a journal: header, the done set, the partial files, the
    answers that apply to all, and where its intact records end."""
    st = State()
    hashes = array("Q")
    for rtype, p, end in read_records(path):
        st.valid = end
        if rtype == R_HEADER:
            st.header = json.loads(p.decode("ascii"))
        elif rtype == R_DONE:
            idx, kind, size, digest, rel = parse_done(p)
            h = key_hash(idx, rel)
            hashes.append(h)
            st.progress.pop(h, None)
            st.ndone += 1
        elif rtype == R_VERIFIED:
            idx, size, rel = parse_verified(p)
            h = key_hash(idx, rel)
            hashes.append(h)
            st.progress.pop(h, None)
        elif rtype == R_REMOVED:
            st.ndone += 1
        elif rtype == R_PROGRESS:
            idx, off, size, mtime, ino, rel = parse_progress(p)
            st.progress[key_hash(idx, rel)] = (off, size, mtime, ino)
        elif rtype == R_PART:
            st.nparts += 1
        elif rtype == R_ANSWER:
            st.answers.append(json.loads(p.decode("ascii")))
        elif rtype == R_STATE:
            st.final = json.loads(p.decode("ascii"))
            st.valid = end + _FOOT.size
        elif rtype == R_RESUMED:
            st.runs += 1
    if st.header is None:
        raise ValueError("%s has no header" % path)
    st.done = _sorted_array(hashes)
    return st


def records(path, want):
    """Yield the parsed records of type ``want`` (R_PART: ``(idx, rel)``,
    R_DONE: ``(idx, kind, size, digest, rel)``)."""
    for rtype, p, _end in read_records(path):
        if rtype != want:
            continue
        if rtype == R_DONE:
            yield parse_done(p)
        elif rtype in (R_PART, R_REMOVED):
            yield parse_idx_rel(p)
        elif rtype == R_VERIFIED:
            yield parse_verified(p)


def list_journals(directory):
    """``(unfinished, finished)`` journal paths of a jobs directory."""
    unfinished, finished = [], []
    try:
        names = os.listdir(directory)
    except OSError:
        return unfinished, finished
    for n in sorted(names):
        if n.endswith(SUFFIX):
            unfinished.append(os.path.join(directory, n))
        elif n.endswith(DONE_SUFFIX):
            finished.append(os.path.join(directory, n))
    return unfinished, finished


def remove_old(directory, days=KEEP_DAYS, now=None):
    """Remove finished journals older than ``days`` (by mtime); returns how
    many went. Called at host start and when a job ends: no timer."""
    now = time.time() if now is None else now
    n = 0
    for p in list_journals(directory)[1]:
        try:
            if now - os.lstat(p).st_mtime > days * 86400:
                os.unlink(p)
                n += 1
        except OSError:
            pass
    return n
