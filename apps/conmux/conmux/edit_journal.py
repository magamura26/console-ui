"""Swap journals and operation-log records of editor sessions (F4.2).

The server keeps a replica of every open editor (``conmux.edit_server``):
an ``editbuf.EditBuffer`` over the file, fed the operation-log records the
client streams (EDIT_OPS). Every batch it applies is appended to a swap
journal in the state dir, so a killed client, a server crash, an upgrade
or a reboot lose no edit the server had received.

Journal file (``<state dir>/swap/<16 hex>.cmswap``, 0600 in a 0700
directory, opened through ``paths.open_private``)::

    file    = header frame*
    header  = "CMSWAP1\\n" len:u32 meta:JSON[len] crc32(meta):u32
    frame   = len:u32 crc32(payload):u32 payload[len]
    payload = record+          (``editbuf.OpLog`` records, as one EDIT_OPS
                                carried them: ``length:uv body``)
    meta    = {"v": 1, "path", "key", "size", "mtime_ns", "dev", "ino",
               "gen", "created", "server", "pid"}

Integers are little-endian. ``path`` is the file as opened, ``key`` its
``realpath`` (``fm_model.b2s`` strings); ``size`` / ``mtime_ns`` / ``dev``
/ ``ino`` are what the original was when the journal (re)started: a
journal is applied only to a file that still has that size and mtime.
After a save the journal starts again (header only) for the saved file.

A journal is read up to its last whole frame: a short frame, a frame
whose CRC does not match, one longer than ``MAX_FRAME`` or one whose
records do not parse is where it is cut (``read_journal`` reports where
and how many bytes it dropped); nothing in a damaged journal raises past
``JournalError``.

Records are validated before they touch a replica (``split_records``
structurally, ``check_record`` against the buffer as it is now): known op,
varints in minimal form, every length inside the record, nothing after the
cursor, edit positions and spans inside the text, the cursor inside the
text after the edit, inserts capped. A record that fails is ``ValueError``.

Standard library and ``console_ui.editbuf`` only (headless); ``fcntl`` is
imported where a lock is taken, so the module loads on Windows (tests of
the record checks run there).
"""
import json
import os
import struct
import zlib

__all__ = ["MAGIC", "MAX_FRAME", "MAX_INSERT", "JournalError", "Journal", "encode_header",
           "parse_header", "read_journal", "split_records", "record_info", "check_record",
           "cursor_record", "frame"]

MAGIC = b"CMSWAP1\n"
VERSION = 1
#: bytes of one frame's payload at most (one EDIT_OPS carries at most 15 MiB)
MAX_FRAME = 16 << 20
#: bytes of the meta JSON at most
MAX_META = 1 << 20
#: bytes one record may insert at most (the per-file cap is the server's)
MAX_INSERT = 256 << 20
#: spans of one MULTI record at most
MAX_SPANS = 1 << 24
#: largest offset or group id a record may name
_MAX_INT = 1 << 62
_U32 = struct.Struct("<I")
_FRAME = struct.Struct("<II")
OP_EDIT, OP_MULTI, OP_UNDO, OP_REDO, OP_CURSOR, OP_SAVED = 1, 2, 3, 4, 5, 6


class JournalError(Exception):
    """A journal that cannot be used at all (no header, not ours)."""


# ---- varints (strict: minimal form, at most 10 bytes) ------------------------------

def _rv(mv, i, end):
    if i >= end:
        raise ValueError("truncated varint")
    b = mv[i]
    if b < 0x80:
        return b, i + 1
    n = b & 0x7F
    shift = 7
    i += 1
    while True:
        if i >= end:
            raise ValueError("truncated varint")
        b = mv[i]
        i += 1
        n |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
        if shift > 63:
            raise ValueError("varint longer than 10 bytes")
    if b == 0:
        raise ValueError("varint not in minimal form")
    return n, i


def _uv(out, n):
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


# ---- records -------------------------------------------------------------------------

def split_records(data):
    """``[(start, body, end)]`` of the framed records in ``data`` (bytes):
    the record is ``data[start:end]``, its body ``data[body:end]``.
    ``ValueError`` when a length runs past the end, a body is empty or
    nothing is there."""
    mv = memoryview(data)
    n = len(mv)
    out = []
    i = 0
    while i < n:
        L, j = _rv(mv, i, n)
        if L == 0 or j + L > n:
            raise ValueError("record length %d at %d runs past the end" % (L, i))
        out.append((i, j, j + L))
        i = j + L
    if not out:
        raise ValueError("no records")
    return out


def _cur(mv, i, end):
    c, i = _rv(mv, i, end)
    a, i = _rv(mv, i, end)
    if i >= end:
        raise ValueError("truncated cursor")
    m = mv[i]
    if m > 1:
        raise ValueError("bad selection mode %d" % m)
    return c, a, m, i + 1


def record_info(body):
    """Parse one record body (bytes-like, without its length) completely:
    ``(op, fields)`` where fields are, by op, EDIT ``(flags, pos, del,
    data_len, cursor, anchor, mode)``, MULTI ``(flags, spans, deleted,
    inserted_text, added, cursor, anchor, mode)`` (``spans`` the
    ``(pos, del)`` pairs), CURSOR ``(cursor, anchor, mode)``, SAVED
    ``(gid,)``, UNDO / REDO ``()``. ``ValueError`` for anything malformed
    (independent of any buffer)."""
    mv = memoryview(body)
    end = len(mv)
    if end < 1:
        raise ValueError("empty record")
    op = mv[0]
    if op in (OP_UNDO, OP_REDO):
        if end != 1:
            raise ValueError("trailing bytes after undo/redo")
        return op, ()
    if op == OP_CURSOR:
        c, a, m, i = _cur(mv, 1, end)
        if i != end:
            raise ValueError("trailing bytes after a cursor record")
        return op, (c, a, m)
    if op == OP_SAVED:
        gid, i = _rv(mv, 1, end)
        if i != end or gid > _MAX_INT:
            raise ValueError("bad saved record")
        return op, (gid,)
    if op == OP_EDIT:
        if end < 2 or mv[1] > 1:
            raise ValueError("bad edit flags")
        pos, i = _rv(mv, 2, end)
        dl, i = _rv(mv, i, end)
        n, i = _rv(mv, i, end)
        if n > MAX_INSERT or i + n > end:
            raise ValueError("edit insert of %d bytes does not fit" % n)
        c, a, m, i = _cur(mv, i + n, end)
        if i != end:
            raise ValueError("trailing bytes after an edit record")
        if pos > _MAX_INT or dl > _MAX_INT:
            raise ValueError("edit span out of range")
        return op, (mv[1], pos, dl, n, c, a, m)
    if op == OP_MULTI:
        if end < 2 or mv[1] > 3:
            raise ValueError("bad multi flags")
        flags = mv[1]
        count, i = _rv(mv, 2, end)
        if not 1 <= count <= MAX_SPANS:
            raise ValueError("bad span count %d" % count)
        const = bool(flags & 2)
        clen = 0
        added = 0
        if const:
            clen, i = _rv(mv, i, end)
            if clen > MAX_INSERT or i + clen > end:
                raise ValueError("multi insert does not fit")
            i += clen
            added = clen
        spans = []
        prev = 0
        deleted = 0
        text = 0
        for _ in range(count):
            gap, i = _rv(mv, i, end)
            d, i = _rv(mv, i, end)
            p = prev + gap
            if p > _MAX_INT or d > _MAX_INT:
                raise ValueError("multi span out of range")
            spans.append((p, d))
            prev = p + d
            deleted += d
            if const:
                text += clen
            else:
                n, i = _rv(mv, i, end)
                if n > MAX_INSERT or i + n > end:
                    raise ValueError("multi span insert does not fit")
                i += n
                added += n
                text += n
                if added > MAX_INSERT:
                    raise ValueError("multi record inserts too much")
        c, a, m, i = _cur(mv, i, end)
        if i != end:
            raise ValueError("trailing bytes after a multi record")
        return op, (flags, spans, deleted, text, added, c, a, m)
    raise ValueError("unknown edit op %d" % op)


def check_record(buf, body):
    """Validate one record body against ``buf`` (an ``EditBuffer``) as it
    is now: the positions and spans inside its text, the cursor inside the
    text after the change. Returns the bytes it adds to the buffer's add
    buffer. ``ValueError`` when it does not apply."""
    op, f = record_info(body)
    size = buf.size
    if op == OP_EDIT:
        _flags, pos, dl, n, c, a, _m = f
        if pos > size or dl > size - pos:
            raise ValueError("edit %d+%d outside the text (%d bytes)" % (pos, dl, size))
        new = size - dl + n
        if c > new or a > new:
            raise ValueError("cursor %d/%d outside the text (%d bytes)" % (c, a, new))
        return n
    if op == OP_MULTI:
        _flags, spans, deleted, text, added, c, a, _m = f
        last = spans[-1]
        if last[0] + last[1] > size:
            raise ValueError("span %d+%d outside the text (%d bytes)" % (last[0], last[1], size))
        new = size - deleted + text
        if c > new or a > new:
            raise ValueError("cursor %d/%d outside the text (%d bytes)" % (c, a, new))
        return added
    if op == OP_CURSOR:
        c, a, _m = f
        if c > size or a > size:
            raise ValueError("cursor %d/%d outside the text (%d bytes)" % (c, a, size))
    return 0


def cursor_record(cursor, anchor, mode):
    """A framed CURSOR record."""
    body = bytearray((OP_CURSOR,))
    _uv(body, cursor)
    _uv(body, anchor)
    body.append(mode & 0xFF)
    out = bytearray()
    _uv(out, len(body))
    return bytes(out + body)


# ---- the file ----------------------------------------------------------------------

def encode_header(meta):
    blob = json.dumps(meta, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return MAGIC + _U32.pack(len(blob)) + blob + _U32.pack(zlib.crc32(blob) & 0xFFFFFFFF)


def parse_header(data):
    """``(meta, header length)`` of journal bytes ``data``;
    ``JournalError`` when there is no valid header."""
    mv = memoryview(data)
    if bytes(mv[:len(MAGIC)]) != MAGIC or len(mv) < len(MAGIC) + 4:
        raise JournalError("not a swap journal")
    n = _U32.unpack_from(mv, len(MAGIC))[0]
    p = len(MAGIC) + 4
    if n > MAX_META or p + n + 4 > len(mv):
        raise JournalError("swap journal header cut short")
    blob = bytes(mv[p:p + n])
    crc = _U32.unpack_from(mv, p + n)[0]
    if zlib.crc32(blob) & 0xFFFFFFFF != crc:
        raise JournalError("swap journal header damaged")
    try:
        meta = json.loads(blob.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise JournalError("swap journal header is not JSON") from None
    if (not isinstance(meta, dict) or meta.get("v") != VERSION
            or not isinstance(meta.get("path"), str) or not isinstance(meta.get("key"), str)
            or type(meta.get("size")) is not int or type(meta.get("mtime_ns")) is not int):
        raise JournalError("swap journal header of another kind")
    return meta, p + n + 4


def frame(payload):
    return _FRAME.pack(len(payload), zlib.crc32(payload) & 0xFFFFFFFF) + payload


def read_journal(data):
    """Parse journal bytes: ``(meta, frames, info)`` with ``frames`` a list
    of ``(offset, payload bytes)`` of every whole frame and ``info``
    ``{"end": offset after the last whole frame, "cut": bool, "dropped":
    bytes after it, "why": text}``. ``JournalError`` without a header."""
    meta, p = parse_header(data)
    mv = memoryview(data)
    n = len(mv)
    frames = []
    why = ""
    while p < n:
        if p + 8 > n:
            why = "a frame header is cut short"
            break
        L, crc = _FRAME.unpack_from(mv, p)
        if L == 0 or L > MAX_FRAME:
            why = "a frame of %d bytes" % L
            break
        if p + 8 + L > n:
            why = "the last frame is cut short"
            break
        payload = bytes(mv[p + 8:p + 8 + L])
        if zlib.crc32(payload) & 0xFFFFFFFF != crc:
            why = "a frame's checksum does not match"
            break
        try:
            for _s, b, e in split_records(payload):
                record_info(payload[b:e])
        except ValueError as e:
            why = "a frame holds a malformed record (%s)" % e
            break
        frames.append((p, payload))
        p += 8 + L
    return meta, frames, {"end": p, "cut": p < n, "dropped": n - p, "why": why}


def read_all(fd):
    """Every byte of the file ``fd`` (pread, from 0)."""
    size = os.fstat(fd).st_size
    parts = []
    got = 0
    while got < size:
        b = os.pread(fd, min(size - got, 8 << 20), got)
        if not b:
            break
        parts.append(b)
        got += len(b)
    return b"".join(parts)


class Journal(object):
    """An open swap journal: ``fd`` (``O_RDWR | O_APPEND``, ``flock``-ed
    by this process while it is open), the file ``path``, ``end`` (bytes
    written), ``dirty`` (written since the last fsync). The server does
    the fsyncs (on a worker, at most every ``SYNC_DELAY`` seconds)."""

    __slots__ = ("fd", "path", "end", "dirty", "syncing", "closing", "remove", "frames")

    def __init__(self, fd, path, end):
        self.fd = fd
        self.path = path
        self.end = end
        self.dirty = False
        self.syncing = False
        self.closing = False
        self.remove = False
        self.frames = 0

    @staticmethod
    def lock(fd):
        """``flock(LOCK_EX | LOCK_NB)``: False when another holds it."""
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    @classmethod
    def create(cls, path, meta, open_private):
        """A new journal at ``path`` (``open_private``: ``paths.open_private``)."""
        fd = open_private(path, os.O_RDWR | os.O_APPEND)
        try:
            if not cls.lock(fd):
                raise OSError("swap journal %s is locked" % path)
            _write_all(fd, encode_header(meta))
        except BaseException:
            os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return cls(fd, path, os.fstat(fd).st_size)

    def append(self, payload):
        data = frame(payload)
        _write_all(self.fd, data)
        self.end += len(data)
        self.frames += 1
        self.dirty = True

    def restart(self, meta):
        """Back to a header only (after a save or a reload)."""
        os.ftruncate(self.fd, 0)
        hdr = encode_header(meta)
        _write_all(self.fd, hdr)
        self.end = len(hdr)
        self.frames = 0
        self.dirty = True

    def truncate(self, end):
        os.ftruncate(self.fd, end)
        self.end = end
        self.dirty = True

    def close(self, remove=False):
        """Close (and with ``remove`` unlink) the journal; while an fsync
        runs on a worker the descriptor is closed by ``synced``."""
        if remove:
            try:
                os.unlink(self.path)
            except OSError:
                pass
        if self.syncing:
            self.closing = True
            return
        self._close()

    def _close(self):
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def synced(self):
        self.syncing = False
        if self.closing:
            self._close()


def _write_all(fd, data):
    mv = memoryview(data)
    while mv:
        k = os.write(fd, mv)
        mv = mv[k:]
