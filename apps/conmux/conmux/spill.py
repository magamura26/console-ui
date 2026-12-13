"""History that left a pane's memory, on disk in the state dir.

The emulator hands every scrollback block it evicts to ``on_spill(first,
rows, block)`` (a self-contained compressed block, ``console_ui.vt_history``).
A ``SpillStore`` appends the blocks to per-pane segment files

    <state dir>/<server>-<pid>-p<pane>-<n>.spill      0600, O_EXCL | O_NOFOLLOW

keeps a small index per block (first line, rows, offset, length: 24 bytes)
and reads blocks back through ``mmap``. A segment is closed after
``SEG_LINES`` lines or ``SEG_BYTES`` bytes; beyond ``MAX_SEGMENTS`` the oldest
segment is deleted, so disk and index stay bounded however long a pane
floods. The files go when the pane goes (``close``).
"""
import mmap
import os
from array import array

from console_ui import vt_history

from conmux import paths

__all__ = ["SpillStore", "SEG_LINES", "SEG_BYTES", "MAX_SEGMENTS", "remove_stale"]

SEG_LINES = 500000
SEG_BYTES = 64 << 20
MAX_SEGMENTS = 8


class _Segment(object):
    __slots__ = ("path", "fd", "size", "lines", "first", "rows", "off", "len", "map")

    def __init__(self, path, fd):
        self.path = path
        self.fd = fd
        self.size = 0
        self.lines = 0
        self.first = array("Q")
        self.rows = array("I")
        self.off = array("Q")
        self.len = array("I")
        self.map = None

    def close(self, unlink=True):
        if self.map is not None:
            self.map.close()
            self.map = None
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
        if unlink:
            try:
                os.unlink(self.path)
            except OSError:
                pass

    def read(self, i):
        off = self.off[i]
        end = off + self.len[i]
        m = self.map
        if m is None or len(m) < end:
            if m is not None:
                m.close()
            m = self.map = mmap.mmap(self.fd, self.size, access=mmap.ACCESS_READ)
        return m[off:end]


def remove_stale(state_dir, server):
    """Delete spill files a previous server of this name left (the caller
    holds the server's lock, so no living server owns them)."""
    prefix = server + "-"
    try:
        names = os.listdir(state_dir)
    except OSError:
        return 0
    n = 0
    for name in names:
        if name.startswith(prefix) and name.endswith(".spill"):
            try:
                os.unlink(os.path.join(state_dir, name))
                n += 1
            except OSError:
                pass
    return n


class SpillStore(object):
    def __init__(self, state_dir, server, pane_id):
        self.dir = state_dir
        self.stem = "%s-%d-p%d" % (server, os.getpid(), pane_id)
        self.segments = []
        self._n = 0
        self.blocks = 0
        self.dropped_lines = 0          # lines lost with deleted segments

    def _new_segment(self):
        while True:
            path = os.path.join(self.dir, "%s-%d.spill" % (self.stem, self._n))
            self._n += 1
            try:
                fd = paths.open_private(path, os.O_RDWR)
            except FileExistsError:             # planted or left over: never reused
                continue
            seg = _Segment(path, fd)
            self.segments.append(seg)
            while len(self.segments) > MAX_SEGMENTS:
                old = self.segments.pop(0)
                self.dropped_lines += old.lines
                old.close()
            return seg

    def add(self, first, rows, block):
        """``on_spill``: append one compressed block."""
        seg = self.segments[-1] if self.segments else None
        if seg is None or seg.lines >= SEG_LINES or seg.size >= SEG_BYTES:
            seg = self._new_segment()
        mv = memoryview(block)
        off = seg.size
        while mv:
            k = os.pwrite(seg.fd, mv, off + (len(block) - len(mv)))
            mv = mv[k:]
        seg.size += len(block)
        seg.lines += rows
        seg.first.append(first)
        seg.rows.append(rows)
        seg.off.append(off)
        seg.len.append(len(block))
        self.blocks += 1

    def oldest(self):
        """First line on disk, or None."""
        for seg in self.segments:
            if len(seg.first):
                return seg.first[0]
        return None

    def end(self):
        """Line after the last one on disk, or None."""
        for seg in reversed(self.segments):
            if len(seg.first):
                return seg.first[-1] + seg.rows[-1]
        return None

    def decoded(self, a, b, wraps=False):
        """``(first, rows, styles, links)`` of each block holding a line in
        ``a .. b - 1``, oldest first, one block decoded at a time; with
        ``wraps`` a fifth item, the block's soft wraps ``{row index:
        cells}`` (copy-range joins wrapped rows with them)."""
        decode = vt_history.decode_block_wraps if wraps else vt_history.decode_block
        for seg in list(self.segments):
            n = len(seg.first)
            if not n or seg.first[0] >= b or seg.first[n - 1] + seg.rows[n - 1] <= a:
                continue
            for i in range(n):
                f = seg.first[i]
                if f + seg.rows[i] <= a:
                    continue
                if f >= b:
                    break
                yield decode(seg.read(i))

    def stats(self):
        return {"segments": len(self.segments), "blocks": self.blocks,
                "bytes": sum(s.size for s in self.segments),
                "lines": sum(s.lines for s in self.segments),
                "dropped_lines": self.dropped_lines}

    def state(self):
        """The index as plain data (a server upgrade hands it to the new
        process, which keeps the same pid and so the same file names)."""
        return {"stem": self.stem, "n": self._n, "blocks": self.blocks,
                "dropped": self.dropped_lines,
                "segments": [(s.path, s.size, s.lines, s.first.tobytes(), s.rows.tobytes(),
                              s.off.tobytes(), s.len.tobytes()) for s in self.segments]}

    @classmethod
    def from_state(cls, state_dir, d):
        """The store ``state()`` describes, its segment files opened again
        (owner and type checked, no symbolic link followed)."""
        import stat
        st = cls.__new__(cls)
        st.dir = state_dir
        st.stem = d["stem"]
        st._n = d["n"]
        st.blocks = d["blocks"]
        st.dropped_lines = d["dropped"]
        st.segments = []
        for path, size, lines, first, rows, off, ln in d["segments"]:
            if os.path.dirname(path) != state_dir:
                continue
            try:
                fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
            except OSError:
                continue
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                os.close(fd)
                continue
            seg = _Segment(path, fd)
            seg.size, seg.lines = size, lines
            seg.first.frombytes(first)
            seg.rows.frombytes(rows)
            seg.off.frombytes(off)
            seg.len.frombytes(ln)
            st.segments.append(seg)
        return st

    def close(self):
        for seg in self.segments:
            seg.close()
        self.segments = []
