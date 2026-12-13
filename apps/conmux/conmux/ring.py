"""The flight recorder: a bounded ring of ``.cmrec`` blocks per pane in a
``memfd`` mapped with ``mmap``.

The pane's record encoder (``conmux.recorder.Tap``) feeds the ring the same
DIFF, KEYFRAME and MARK records a diff-mode recording gets; the worker
thread packs and compresses them into blocks (``conmux.cmrec``) and
``put``s them here. The oldest blocks are overwritten; the ring always
starts with a block whose first record is a KEYFRAME, so every retained
point can be rebuilt (the encoder starts a new key group whenever the
current one passes an eighth of the capacity). Pages of the memfd are
allocated only as they are written: a pane that prints nothing costs
nothing, and the ring is not even created before its first block.

Layout of the memfd (``apps/conmux/docs/cmrec.md``, "Flight recorder"):

    0     header page (4096 bytes): RING_HEAD fields, then at 128 a u32
          length and a JSON object (pane, command, origin, cols, rows)
    4096  data area of ``cap`` bytes: blocks as in a .cmrec file, one after
          the other; a block that does not fit before the end goes to 0,
          and "WRAP" marks the abandoned tail when 4 bytes are left

    r = Ring(2 << 20, name="conmux-ring-p3", meta={...})
    r.put(block_bytes, flags)               # worker thread
    keyframe, diffs = restore_state(r.fd)   # any process holding the fd
    write_cmrec(path, r.blocks(minutes=5), header)

The fd is ``MFD_CLOEXEC`` (never inherited by a pane's program). Group X9
hands it to the PTY host, and a restarted server rebuilds the pane's screen
with ``restore_state``. Standard library only.
"""
import collections
import json
import mmap
import os
import struct
import threading
import zlib

from conmux import cmrec

__all__ = ["Ring", "restore_state", "restore_records", "read_ring", "write_cmrec",
           "HEADER_SIZE", "RING_MAGIC", "DEFAULT_CAP", "MIN_CAP"]

HEADER_SIZE = 4096
RING_MAGIC = b"CMRING\x00\x01"
#: magic, version, header size, cap, tail, head, used, blocks, origin (wall us)
RING_HEAD = struct.Struct("<8sIIQQQQQQ")
_META_AT = 128
DEFAULT_CAP = 2 << 20
MIN_CAP = 64 << 10


class _Entry(object):
    __slots__ = ("off", "size", "flags", "t0", "t1")

    def __init__(self, off, size, flags, t0, t1):
        self.off = off
        self.size = size
        self.flags = flags
        self.t0 = t0
        self.t1 = t1


class Ring(object):
    """One pane's ring. ``put`` runs on the worker thread, the readers on
    the loop thread; ``lock`` serialises them."""

    def __init__(self, cap=DEFAULT_CAP, name="conmux-ring", meta=None, origin_wall=0.0, fd=-1):
        self.cap = max(MIN_CAP, int(cap))
        self.name = name
        self.meta = dict(meta or {})
        self.origin_us = int(origin_wall * 1e6)
        #: a memfd made elsewhere (the PTY host's, X9), used instead of a new one
        self.fd = fd
        self.shared = fd >= 0
        self.mm = None
        self.lock = threading.Lock()
        self.entries = collections.deque()
        self.head = 0
        self.used = 0
        self.touched = 0                # bytes of the memfd ever written
        self.group_bytes = 0            # bytes since the newest key block began
        self.need_key = False
        self.dropped = 0                # blocks refused (larger than the ring)
        self.evicted = 0
        self.written = 0
        self.closed = False

    @classmethod
    def adopt(cls, fd, cap=DEFAULT_CAP, name="conmux-ring"):
        """The ring a previous server wrote into memfd ``fd`` (X9: an
        upgrade or a restart after a crash): the blocks it holds are kept
        and new ones follow them. A block that does not check out (a crash
        in the middle of a ``put``) ends what is kept; an empty or unknown
        memfd gives a new ring of ``cap`` bytes in it."""
        r = cls(cap, name, fd=fd)
        try:
            size = os.fstat(fd).st_size
            if size < HEADER_SIZE + MIN_CAP:
                return r
            mm = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        except (OSError, ValueError):
            return r
        try:
            magic, ver, hsize, rcap, tail, head, _used, nblocks, origin = RING_HEAD.unpack_from(mm, 0)
            if magic != RING_MAGIC or ver != 1 or hsize != HEADER_SIZE or HEADER_SIZE + rcap > size:
                raise cmrec.FormatError("not a conmux ring")
            n = struct.unpack_from("<I", mm, _META_AT)[0]
            try:
                meta = json.loads(bytes(mm[_META_AT + 4:_META_AT + 4 + min(n, HEADER_SIZE)]).decode("utf-8", "replace"))
            except ValueError:
                meta = {}
            ents = []
            off = tail
            for _ in range(nblocks):
                if off + cmrec.BLOCK.size > rcap or bytes(mm[HEADER_SIZE + off:HEADER_SIZE + off + 4]) == cmrec.WRAP_MAGIC:
                    off = 0
                try:
                    _m, _c, _r, t0, t1, _n, flags, _crc = cmrec.BLOCK.unpack_from(mm, HEADER_SIZE + off)
                    comp = cmrec.parse_block_header(mm, HEADER_SIZE + off)[0]
                    end = off + cmrec.BLOCK.size + comp
                    if end > rcap:
                        break
                    cmrec.unpack_block(mm, HEADER_SIZE + off)        # checksum and inflate
                except (cmrec.FormatError, struct.error, zlib.error, ValueError):
                    break
                ents.append(_Entry(off, end - off, flags, t0, t1))
                off = end
        except (cmrec.FormatError, struct.error, ValueError):
            mm.close()
            return r
        while ents and not ents[0].flags & cmrec.F_KEY:
            ents.pop(0)
        r.cap = rcap
        r.mm = mm
        r.meta = meta if isinstance(meta, dict) else {}
        r.origin_us = origin
        r.entries.extend(ents)
        r.head = off if ents else 0
        r.used = sum(e.size for e in ents)
        r.touched = HEADER_SIZE + max([e.off + e.size for e in ents] or [0])
        r.group_bytes = 0
        for e in ents:
            r.group_bytes = e.size if e.flags & cmrec.F_KEY else r.group_bytes + e.size
        r.need_key = not ents
        r._sync_head()
        return r

    def last_t(self):
        """Time (us) of the newest record kept, 0 when empty."""
        return self.entries[-1].t1 if self.entries else 0

    # ---- set-up ----
    def _open(self):
        fd = self.fd if self.fd >= 0 else os.memfd_create(self.name, os.MFD_CLOEXEC)
        try:
            os.ftruncate(fd, HEADER_SIZE + self.cap)
            mm = mmap.mmap(fd, HEADER_SIZE + self.cap, mmap.MAP_SHARED,
                           mmap.PROT_READ | mmap.PROT_WRITE)
        except BaseException:
            if fd != self.fd:
                os.close(fd)
            raise
        self.fd, self.mm = fd, mm
        m = json.dumps(self.meta, separators=(",", ":")).encode("utf-8", "replace")[:HEADER_SIZE - _META_AT - 4]
        mm[_META_AT:_META_AT + 4 + len(m)] = struct.pack("<I", len(m)) + m
        self._sync_head()
        self.touched = HEADER_SIZE

    def _sync_head(self):
        tail = self.entries[0].off if self.entries else self.head
        self.mm[0:RING_HEAD.size] = RING_HEAD.pack(
            RING_MAGIC, 1, HEADER_SIZE, self.cap, tail, self.head, self.used,
            len(self.entries), self.origin_us)

    # ---- writing (worker thread) ----
    def put(self, blk, flags):
        """Store one block; False when it was refused (larger than the ring
        or the ring is closed). Evicts the oldest blocks it overlaps, then
        any block left at the front that does not start a key group."""
        n = len(blk)
        with self.lock:
            if self.closed:
                return False
            if n > self.cap:
                self.dropped += 1
                self.need_key = True
                return False
            if self.mm is None:
                self._open()
            _m, _c, _r, t0, t1, _n, _f, _crc = cmrec.BLOCK.unpack_from(blk, 0)
            ents = self.entries
            pos = self.head
            if pos + n > self.cap:
                while ents and ents[0].off >= pos:
                    self._evict()
                if pos + 4 <= self.cap:
                    a = HEADER_SIZE + pos
                    self.mm[a:a + 4] = cmrec.WRAP_MAGIC
                pos = 0
            end = pos + n
            while ents and ents[0].off < end and ents[0].off + ents[0].size > pos:
                self._evict()
            a = HEADER_SIZE + pos
            self.mm[a:a + n] = blk
            ents.append(_Entry(pos, n, flags, t0, t1))
            self.head = end
            self.used += n
            self.written += n
            if HEADER_SIZE + end > self.touched:
                self.touched = HEADER_SIZE + end
            if flags & cmrec.F_KEY:
                self.group_bytes = n
                self.need_key = False
            else:
                self.group_bytes += n
            while ents and not ents[0].flags & cmrec.F_KEY:
                self._evict()
            if not ents:
                self.need_key = True
            self._sync_head()
            return True

    def _evict(self):
        e = self.entries.popleft()
        self.used -= e.size
        self.evicted += 1

    # ---- reading (loop or worker thread) ----
    def blocks(self, minutes=None):
        """Copies of the retained blocks, oldest first; with ``minutes`` only
        the newest key groups covering that span (starting at a key block)."""
        with self.lock:
            ents = list(self.entries)
            if not ents:
                return []
            start = 0
            if minutes is not None:
                t_from = ents[-1].t1 - int(minutes * 60e6)
                for i, e in enumerate(ents):
                    if e.flags & cmrec.F_KEY and e.t0 <= t_from:
                        start = i
            mm = self.mm
            return [bytes(mm[HEADER_SIZE + e.off:HEADER_SIZE + e.off + e.size])
                    for e in ents[start:]]

    def stats(self):
        return {"cap": self.cap, "used": self.used, "blocks": len(self.entries),
                "touched": self.touched, "written": self.written,
                "evicted": self.evicted, "dropped": self.dropped,
                "span_us": (self.entries[-1].t1 - self.entries[0].t0) if self.entries else 0}

    def close(self):
        with self.lock:
            self.closed = True
            if self.mm is not None:
                self.mm.close()
                self.mm = None
            if self.fd >= 0:
                if self.shared:             # the host's copy must not show it any more
                    try:
                        os.ftruncate(self.fd, 0)
                    except OSError:
                        pass
                os.close(self.fd)
                self.fd = -1
            self.entries.clear()
            self.used = 0


# ---- reading a ring from its fd (X9: a restarted server) ----------------------------
def read_ring(fd):
    """``(meta dict, origin wall us, [block bytes, ...])`` of the ring behind
    ``fd``, oldest first. The fd is not closed."""
    size = os.fstat(fd).st_size
    if size < HEADER_SIZE + MIN_CAP:
        raise cmrec.FormatError("not a conmux ring (too small)")
    mm = mmap.mmap(fd, size, mmap.MAP_SHARED, mmap.PROT_READ)
    try:
        magic, ver, hsize, cap, tail, head, used, nblocks, origin = RING_HEAD.unpack_from(mm, 0)
        if magic != RING_MAGIC or ver != 1 or hsize != HEADER_SIZE or HEADER_SIZE + cap > size:
            raise cmrec.FormatError("not a conmux ring")
        n = struct.unpack_from("<I", mm, _META_AT)[0]
        try:
            meta = json.loads(bytes(mm[_META_AT + 4:_META_AT + 4 + n]).decode("utf-8", "replace"))
        except ValueError:
            meta = {}
        data = memoryview(mm)[HEADER_SIZE:HEADER_SIZE + cap]
        out = []
        off = tail
        try:
            for _ in range(nblocks):
                if off + cmrec.BLOCK.size > cap or bytes(data[off:off + 4]) == cmrec.WRAP_MAGIC:
                    off = 0
                comp = cmrec.parse_block_header(data, off)[0]
                end = off + cmrec.BLOCK.size + comp
                if end > cap:
                    raise cmrec.FormatError("ring block past the end")
                out.append(bytes(data[off:end]))
                off = end
        finally:
            data.release()
        return meta, origin, out
    finally:
        mm.close()


def restore_records(fd):
    """``(meta, [(type, t_us, body), ...])``: the records of the ring's last
    key group (its KEYFRAME first)."""
    meta, _origin, blocks = read_ring(fd)
    start = None
    for i, blk in enumerate(blocks):
        if cmrec.BLOCK.unpack_from(blk, 0)[6] & cmrec.F_KEY:
            start = i
    if start is None:
        return meta, []
    recs = []
    for blk in blocks[start:]:
        raw, t0, _h = cmrec.unpack_block(blk, 0)
        try:
            for rtype, t, body in cmrec.iter_records(raw, t0):
                recs.append((rtype, t, bytes(body)))
        except cmrec.FormatError:
            break
    return meta, recs


def restore_state(fd):
    """``(keyframe bytes, [diff bytes, ...])``: the cellcodec keyframe of
    the ring's last KEYFRAME and the frames of the DIFF records after it.
    ``cellcodec.Mirror`` applied to them in order is the pane's screen as of
    the last block written. ``(None, [])`` for an empty ring."""
    _meta, recs = restore_records(fd)
    key = None
    diffs = []
    for rtype, _t, body in recs:
        if rtype == cmrec.KEYFRAME:
            key = bytes(cmrec.parse_keyframe(body)[1])
            diffs = []
        elif rtype == cmrec.DIFF and key is not None:
            diffs.append(bytes(cmrec.parse_diff(body)[1]))
    return key, diffs


def write_cmrec(path, blocks, header, fd=None):
    """A ``.cmrec`` file of ring ``blocks`` (header, blocks, footer index);
    returns its size. Runs on the worker thread."""
    w = cmrec.FileWriter(path, header, fd=fd)
    ok = False
    try:
        for blk in blocks:
            w.write_raw_block(blk)
        w.finish()
        ok = True
        return w.offset
    finally:
        if not ok:
            w.abort()
