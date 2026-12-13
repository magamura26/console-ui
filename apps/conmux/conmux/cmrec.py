"""The ``.cmrec`` recording format: records, zlib blocks, the footer index,
and a reader that seeks without loading the file.

``apps/conmux/docs/cmrec.md`` is the byte-level specification; this module
is the reference implementation. It imports only the standard library: the
server (``conmux.recorder``, ``conmux.ring``), the player and the CLI all
use it, and none of them needs the UI for it.

    w = FileWriter(path, {"mode": "diff", "cols": 80, "rows": 24})
    w.write_block([(KEYFRAME, 0, body), (DIFF, 31000, body2)], digest=b"")
    w.finish()                          # footer index + trailer, close

    r = Reader(path)                    # mmap; index from the footer or a scan
    for rtype, t_us, body in r.records(i): ...

Times are microseconds since the recording's origin (``header["start"]``
is the wall-clock time of that origin). A block's records carry deltas;
the block header carries the absolute time of its first and last record,
so every block decodes alone.
"""
import json
import mmap
import os
import struct
import zlib
from array import array
from bisect import bisect_right

__all__ = [
    "MAGIC", "VERSION", "OUT", "DIFF", "RESIZE", "KEYFRAME", "MARK", "INPUT", "EXIT",
    "TYPE_NAMES", "F_KEY", "F_MARK", "BLOCK", "FormatError", "FileWriter", "Reader",
    "pack_records", "make_block", "iter_records", "parse_block_header",
    "encode_varint", "decode_varint", "diff_payload", "keyframe_payload",
    "parse_diff", "parse_keyframe", "parse_mark", "mark_payload", "resize_payload",
    "parse_resize", "exit_payload", "parse_exit", "bloom", "bloom_has", "trigrams",
    "open_new",
]

MAGIC = b"CMREC\x00\r\n"
VERSION = 1

# record types
OUT = 1          # stream mode: exact PTY output
DIFF = 2         # cellcodec frame of the rows changed since the last record
RESIZE = 3       # the pane's new size
KEYFRAME = 4     # self-contained screen: cellcodec keyframe + modes
MARK = 5         # OSC 133 prompt / command / output / exit, user bookmark
INPUT = 6        # input written to the PTY (opt-in)
EXIT = 7         # the pane's process ended
TYPE_NAMES = {OUT: "OUT", DIFF: "DIFF", RESIZE: "RESIZE", KEYFRAME: "KEYFRAME",
              MARK: "MARK", INPUT: "INPUT", EXIT: "EXIT"}

# block flags
F_KEY = 0x01     # the block's first record is a KEYFRAME
F_MARK = 0x02    # the block holds at least one MARK

BLOCK_MAGIC = b"CMB1"
WRAP_MAGIC = b"WRAP"
#: magic, compressed length, raw length, t0, t1, records, flags, crc32 of the
#: compressed bytes
BLOCK = struct.Struct("<4sIIQQIII")
_REC = struct.Struct("<IB")
_CRC = struct.Struct("<I")
_U32 = struct.Struct("<I")
INDEX_MAGIC = b"CMIX"
_IXENT = struct.Struct("<QQQIIH")
#: index offset, crc32 of the index, end magic
TRAILER = struct.Struct("<QI8s")
END_MAGIC = b"CMRECEND"

#: limits a reader enforces
MAX_HEADER = 1 << 20
MAX_BLOCK_RAW = 64 << 20
MAX_RECORD = 64 << 20


class FormatError(ValueError):
    """Not a recording, or a damaged part of one."""


# ---- varints ---------------------------------------------------------------------
def encode_varint(n):
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def decode_varint(buf, p=0):
    """``(value, next p)``; FormatError when cut or longer than 10 bytes."""
    v = 0
    shift = 0
    n = len(buf)
    while True:
        if p >= n:
            raise FormatError("truncated varint")
        b = buf[p]
        p += 1
        v |= (b & 0x7F) << shift
        if b < 0x80:
            return v, p
        shift += 7
        if shift > 63:
            raise FormatError("varint too long")


def _zz(n):
    return (n << 1) if n >= 0 else ((-n << 1) - 1)


def _unzz(n):
    return (n >> 1) if not n & 1 else -((n + 1) >> 1)


# ---- record bodies ---------------------------------------------------------------
def diff_payload(frame, title=None):
    """DIFF body: flags byte (bit 0: a title follows), the title, the frame."""
    if title is None:
        return b"\x00" + frame
    t = title.encode("utf-8", "replace")
    return b"\x01" + encode_varint(len(t)) + t + frame


def parse_diff(body):
    """``(title or None, frame)``."""
    flags = body[0]
    if flags & ~1:
        raise FormatError("unknown DIFF flags")
    if flags & 1:
        n, p = decode_varint(body, 1)
        title = bytes(body[p:p + n]).decode("utf-8", "replace")
        return title, body[p + n:]
    return None, body[1:]


def keyframe_payload(meta, frame):
    """KEYFRAME body: varint length of the JSON meta, the meta, the frame."""
    m = json.dumps(meta, separators=(",", ":")).encode("utf-8", "surrogatepass")
    return encode_varint(len(m)) + m + frame


def parse_keyframe(body):
    """``(meta dict, cellcodec keyframe)``."""
    n, p = decode_varint(body, 0)
    if n > len(body) - p:
        raise FormatError("KEYFRAME meta past the end")
    try:
        meta = json.loads(bytes(body[p:p + n]).decode("utf-8", "surrogatepass"))
    except ValueError as e:
        raise FormatError("KEYFRAME meta: %s" % e)
    if not isinstance(meta, dict):
        raise FormatError("KEYFRAME meta is not an object")
    return meta, body[p + n:]


def mark_payload(kind, line, text=""):
    """MARK body: kind byte (``A B C D`` OSC 133, ``U`` user bookmark),
    varint absolute line, UTF-8 text (exit status, label)."""
    return bytes((ord(kind[:1] or "U"),)) + encode_varint(max(0, line)) + text.encode("utf-8", "replace")


def parse_mark(body):
    kind = chr(body[0])
    line, p = decode_varint(body, 1)
    return kind, line, bytes(body[p:]).decode("utf-8", "replace")


def resize_payload(cols, rows):
    return encode_varint(cols) + encode_varint(rows)


def parse_resize(body):
    cols, p = decode_varint(body, 0)
    rows, p = decode_varint(body, p)
    return cols, rows


def exit_payload(status):
    return encode_varint(_zz(int(status)))


def parse_exit(body):
    return _unzz(decode_varint(body, 0)[0])


# ---- text digests ------------------------------------------------------------------
def trigrams(text):
    """The set of lowercase character trigrams of ``text`` (trailing blanks
    cut); empty for text shorter than 3."""
    s = text.rstrip().lower()
    n = len(s) - 2
    if n < 1:
        return set()
    return {s[i:i + 3] for i in range(n)}


def bloom(grams):
    """A Bloom filter of the trigrams ``grams``: 8 bits per entry rounded up
    to a power of two (64 to 32768 bits), 3 probes from two crc32s. Empty
    bytes for no entries."""
    n = len(grams)
    if not n:
        return b""
    m = 64
    while m < 8 * n and m < 32768:
        m <<= 1
    bits = bytearray(m >> 3)
    mask = m - 1
    crc = zlib.crc32
    for g in grams:
        b = g.encode("utf-8", "replace")
        h1 = crc(b)
        h2 = crc(b, 0x5bd1e995) | 1
        for i in range(3):
            k = (h1 + i * h2) & mask
            bits[k >> 3] |= 1 << (k & 7)
    return bytes(bits)


def bloom_has(digest, grams):
    """False only when one of ``grams`` is certainly not in ``digest``."""
    if not digest:
        return True
    m = len(digest) << 3
    mask = m - 1
    crc = zlib.crc32
    for g in grams:
        b = g.encode("utf-8", "replace")
        h1 = crc(b)
        h2 = crc(b, 0x5bd1e995) | 1
        for i in range(3):
            k = (h1 + i * h2) & mask
            if not digest[k >> 3] & (1 << (k & 7)):
                return False
    return True


# ---- records and blocks ----------------------------------------------------------------
def pack_records(items):
    """Raw block bytes of ``items`` = ``[(type, t_us, body), ...]`` (times
    not decreasing). Returns ``(raw, t0, t1, flags)``."""
    out = bytearray()
    crc = zlib.crc32
    t0 = prev = items[0][1]
    flags = F_KEY if items[0][0] == KEYFRAME else 0
    for rtype, t, body in items:
        if t < prev:
            t = prev
        dt = encode_varint(t - prev)
        prev = t
        tb = bytes((rtype,))
        out += _REC.pack(len(dt) + len(body), rtype)
        out += dt
        out += body
        out += _CRC.pack(crc(body, crc(dt, crc(tb))))
        if rtype == MARK:
            flags |= F_MARK
    return bytes(out), t0, prev, flags


def make_block(raw, t0, t1, nrec, flags, level=1):
    """Header + zlib stream of ``raw``."""
    comp = zlib.compress(raw, level)
    return BLOCK.pack(BLOCK_MAGIC, len(comp), len(raw), t0, t1, nrec, flags,
                      zlib.crc32(comp)) + comp


def parse_block_header(buf, off):
    """``(comp_len, raw_len, t0, t1, nrec, flags, crc)`` of the block at
    ``off``; FormatError when there is none."""
    if off + BLOCK.size > len(buf):
        raise FormatError("block header past the end")
    magic, comp, raw, t0, t1, nrec, flags, crc = BLOCK.unpack_from(buf, off)
    if magic != BLOCK_MAGIC:
        raise FormatError("no block at %d" % off)
    if raw > MAX_BLOCK_RAW or t1 < t0:
        raise FormatError("bad block header at %d" % off)
    return comp, raw, t0, t1, nrec, flags, crc


def unpack_block(buf, off):
    """``(raw bytes, t0, header tuple)`` of the block at ``off`` (crc and
    lengths checked)."""
    h = parse_block_header(buf, off)
    comp, raw_len, t0 = h[0], h[1], h[2]
    a = off + BLOCK.size
    if a + comp > len(buf):
        raise FormatError("block at %d cut" % off)
    data = buf[a:a + comp]
    if zlib.crc32(data) != h[6]:
        raise FormatError("block at %d: crc mismatch" % off)
    d = zlib.decompressobj()
    raw = d.decompress(data, raw_len + 1)
    if len(raw) != raw_len or not d.eof:
        raise FormatError("block at %d: wrong length" % off)
    return raw, t0, h


def iter_records(raw, t0):
    """``(type, t_us, body)`` of each record of a raw block; stops with
    FormatError at the first damaged record."""
    mv = memoryview(raw)
    n = len(raw)
    p = 0
    t = t0
    crc = zlib.crc32
    while p < n:
        if p + 9 > n:
            raise FormatError("record header cut")
        ln, rtype = _REC.unpack_from(raw, p)
        a = p + 5
        b = a + ln
        if ln > MAX_RECORD or b + 4 > n:
            raise FormatError("record past the block")
        payload = mv[a:b]
        if crc(payload, crc(bytes((rtype,)))) != _CRC.unpack_from(raw, b)[0]:
            raise FormatError("record crc mismatch")
        dt, q = decode_varint(payload, 0)
        t += dt
        yield rtype, t, payload[q:]
        p = b + 4


# ---- files -----------------------------------------------------------------------
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_BINARY = getattr(os, "O_BINARY", 0)     # Windows (tests of the format only)


def open_new(path, mode=0o600):
    """``os.open`` of a new file: O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600."""
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
                   | _CLOEXEC | _BINARY, mode)


def _write_all(fd, data):
    mv = memoryview(data)
    while mv:
        k = os.write(fd, mv)
        mv = mv[k:]


def header_bytes(header):
    h = dict(header)
    h.setdefault("version", VERSION)
    h.setdefault("codec", 1)
    b = json.dumps(h, separators=(",", ":")).encode("utf-8", "surrogatepass")
    return MAGIC + _U32.pack(len(b)) + b


def marks_of(raw, t0):
    """``[[t_us, kind, line, text], ...]`` of the MARK records in a raw block."""
    out = []
    try:
        for rtype, t, body in iter_records(raw, t0):
            if rtype == MARK:
                k, line, text = parse_mark(body)
                out.append([t, k, line, text])
    except FormatError:
        pass
    return out


def index_bytes(entries, marks):
    """The footer: index entries ``(offset, t0, t1, flags, nrec, digest)``
    and the marks, then the trailer is written by the caller."""
    out = bytearray(INDEX_MAGIC)
    out += _U32.pack(len(entries))
    for off, t0, t1, flags, nrec, dg in entries:
        out += _IXENT.pack(off, t0, t1, flags, nrec, len(dg))
        out += dg
    m = json.dumps(marks, separators=(",", ":")).encode("utf-8", "surrogatepass")
    out += _U32.pack(len(m))
    out += m
    return bytes(out)


class FileWriter(object):
    """Writes a ``.cmrec``: header, blocks, footer. Not thread-safe: one
    thread calls it (the recorder's worker, or an offline converter)."""

    def __init__(self, path, header, fd=None, level=1):
        self.path = path
        self.fd = open_new(path) if fd is None else fd
        self.level = level
        self.offset = 0
        self.entries = []
        self.marks = []
        self.records = 0
        self.closed = False
        self._write(header_bytes(header))

    def _write(self, data):
        _write_all(self.fd, data)
        self.offset += len(data)

    def write_block(self, items, digest=b""):
        """One block of ``items`` ``[(type, t_us, body), ...]``."""
        if not items:
            return 0
        raw, t0, t1, flags = pack_records(items)
        blk = make_block(raw, t0, t1, len(items), flags, self.level)
        self.write_raw_block(blk, digest, raw if flags & F_MARK else None)
        return len(blk)

    def write_raw_block(self, blk, digest=b"", raw=None):
        """A block that is packed already (copied from a ring)."""
        _magic, _c, _r, t0, t1, nrec, flags, _crc = BLOCK.unpack_from(blk, 0)
        self.entries.append((self.offset, t0, t1, flags, nrec, digest))
        if flags & F_MARK:
            if raw is None:
                raw = unpack_block(blk, 0)[0]
            self.marks.extend(marks_of(raw, t0))
        self.records += nrec
        self._write(blk)

    def finish(self, close=True):
        """Footer index and trailer; closes the file."""
        if self.closed:
            return
        ix = index_bytes(self.entries, self.marks)
        off = self.offset
        self._write(ix + TRAILER.pack(off, zlib.crc32(ix), END_MAGIC))
        self.closed = True
        if close:
            os.close(self.fd)
            self.fd = -1

    def abort(self):
        if not self.closed:
            self.closed = True
            os.close(self.fd)
            self.fd = -1


# ---- reading -----------------------------------------------------------------------
class Reader(object):
    """A ``.cmrec`` opened through ``mmap``: header, block index (from the
    footer, or rebuilt by a scan of the block headers when the footer is
    missing or damaged, as after a crash), records of one block at a
    time. Nothing but the index and the last decoded blocks is held.

    ``header``      the JSON header (``mode``, ``cols``, ``rows``, ``start``...)
    ``offs t0s t1s flags nrecs``   per block, in file order
    ``digests``     per block trigram Bloom filter (b"" = unknown)
    ``marks``       ``[[t_us, kind, line, text], ...]``
    ``indexed``     True when the footer index was read, False after a scan
    ``damaged``     True when the scan stopped at a bad block
    """

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        try:
            size = os.fstat(self.f.fileno()).st_size
            self.mm = mmap.mmap(self.f.fileno(), size, access=mmap.ACCESS_READ) if size else b""
            self._open()
        except BaseException:
            self.close()
            raise
        self._cache = {}

    def close(self):
        mm = getattr(self, "mm", None)
        if mm is not None and not isinstance(mm, bytes):
            try:
                mm.close()
            except (BufferError, ValueError):
                pass
        self.mm = b""
        if self.f is not None:
            self.f.close()
            self.f = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _open(self):
        mm = self.mm
        if len(mm) < 12 or mm[:8] != MAGIC:
            raise FormatError("%s: not a conmux recording" % self.path)
        n = _U32.unpack_from(mm, 8)[0]
        if n > MAX_HEADER or 12 + n > len(mm):
            raise FormatError("%s: header cut" % self.path)
        try:
            self.header = json.loads(bytes(mm[12:12 + n]).decode("utf-8", "surrogatepass"))
        except ValueError as e:
            raise FormatError("%s: bad header: %s" % (self.path, e))
        if not isinstance(self.header, dict) or self.header.get("version") != VERSION:
            raise FormatError("%s: unsupported recording version" % self.path)
        self.data_start = 12 + n
        self.offs = array("Q")
        self.t0s = array("Q")
        self.t1s = array("Q")
        self.flags = array("I")
        self.nrecs = array("I")
        self.digests = []
        self.marks = []
        self.indexed = False
        self.damaged = False
        if not self._load_index():
            self._scan()
        self.keys = array("I", [i for i, f in enumerate(self.flags) if f & F_KEY])
        self.key_t0 = array("Q", [self.t0s[i] for i in self.keys])

    def _load_index(self):
        mm = self.mm
        end = len(mm)
        if end < self.data_start + TRAILER.size:
            return False
        off, crc, magic = TRAILER.unpack_from(mm, end - TRAILER.size)
        if magic != END_MAGIC or not self.data_start <= off < end - TRAILER.size:
            return False
        ix = mm[off:end - TRAILER.size]
        if zlib.crc32(ix) != crc or ix[:4] != INDEX_MAGIC:
            return False
        try:
            count = _U32.unpack_from(ix, 4)[0]
            p = 8
            for _ in range(count):
                o, t0, t1, fl, nr, dl = _IXENT.unpack_from(ix, p)
                p += _IXENT.size
                self.offs.append(o)
                self.t0s.append(t0)
                self.t1s.append(t1)
                self.flags.append(fl)
                self.nrecs.append(nr)
                self.digests.append(bytes(ix[p:p + dl]))
                p += dl
            n = _U32.unpack_from(ix, p)[0]
            self.marks = json.loads(bytes(ix[p + 4:p + 4 + n]).decode("utf-8", "surrogatepass"))
        except (struct.error, ValueError):
            for a in (self.offs, self.t0s, self.t1s, self.flags, self.nrecs):
                del a[:]
            self.digests = []
            self.marks = []
            return False
        self.indexed = True
        self.index_offset = off
        return True

    def _scan(self):
        """Rebuild the index from the block headers (one header read per
        block; blocks with a MARK are decoded for the marks)."""
        mm = self.mm
        off = self.data_start
        end = len(mm)
        while off + BLOCK.size <= end:
            if mm[off:off + 4] == INDEX_MAGIC:
                break
            try:
                comp, raw, t0, t1, nrec, flags, crc = parse_block_header(mm, off)
            except FormatError:
                self.damaged = True
                break
            if off + BLOCK.size + comp > end or zlib.crc32(mm[off + BLOCK.size:off + BLOCK.size + comp]) != crc:
                self.damaged = True
                break
            self.offs.append(off)
            self.t0s.append(t0)
            self.t1s.append(t1)
            self.flags.append(flags)
            self.nrecs.append(nrec)
            self.digests.append(b"")
            if flags & F_MARK:
                try:
                    self.marks.extend(marks_of(unpack_block(mm, off)[0], t0))
                except FormatError:
                    pass
            off += BLOCK.size + comp

    # ---- times ----
    @property
    def count(self):
        return len(self.offs)

    @property
    def first_t(self):
        return self.t0s[0] if len(self.t0s) else 0

    @property
    def last_t(self):
        return self.t1s[-1] if len(self.t1s) else 0

    def key_block(self, t):
        """Index of the last block starting with a KEYFRAME at or before
        ``t`` (the first key block when ``t`` is earlier), or None."""
        if not len(self.keys):
            return None
        i = bisect_right(self.key_t0, t) - 1
        return self.keys[max(0, i)]

    def block_at(self, t):
        """Index of the last block whose first record is at or before ``t``."""
        return max(0, bisect_right(self.t0s, t) - 1)

    # ---- records ----
    def raw(self, i):
        got = self._cache.get(i)
        if got is not None:
            return got
        raw, t0, _h = unpack_block(self.mm, self.offs[i])
        if len(self._cache) >= 4:
            self._cache.pop(next(iter(self._cache)))
        self._cache[i] = (raw, t0)
        return raw, t0

    def records(self, i):
        """``[(type, t_us, body), ...]`` of block ``i``; a damaged tail is
        cut off (``damaged`` is set)."""
        raw, t0 = self.raw(i)
        out = []
        try:
            for rec in iter_records(raw, t0):
                out.append(rec)
        except FormatError:
            self.damaged = True
        return out

    def block_bytes(self, i):
        """The stored bytes (header + compressed) of block ``i``."""
        off = self.offs[i]
        comp = BLOCK.unpack_from(self.mm, off)[1]
        return bytes(self.mm[off:off + BLOCK.size + comp])

    def candidates(self, grams, first=0):
        """Block indexes from ``first`` on whose digest may hold all of
        ``grams`` (every block when ``grams`` is empty)."""
        out = []
        for i in range(first, len(self.offs)):
            if not grams or bloom_has(self.digests[i], grams):
                out.append(i)
        return out
