"""
editbuf.py -- the text editor's buffer: a piece table over a ``ByteSource``
with cached line counts, grouped undo / redo and an operation log that a
replica replays (conmux plan U10.1). Headless: it imports only
``console_ui.bytesource``, so the conmux server keeps a replica of an open
editor without loading the UI. ``console_ui.widgets_edit.EditorView`` draws
and edits one.

Why its own module: the server replica (plan F4.2) must import the buffer
and the log codec, and the server never imports ``console_ui.widgets``,
``app``, ``themes`` or ``i18n`` (a test checks ``sys.modules``).

Text model
----------
The buffer works in bytes. The text is the ``original`` (a ``ByteSource``,
never copied: a 1 GB file stays mapped, or remote behind a block cache) with
edits, kept as a piece table: an append-only ``add`` buffer of every byte
ever inserted and a list of pieces, each ``(start, length, newlines)``. A
piece with ``start >= 0`` is ``original[start:start + length]``; one with
``start < 0`` is ``add[-start - 1:][:length]``. ``newlines`` is how many
``\\n`` the piece holds, or -1 while unknown (a piece of the original that
was not counted yet). Nothing is per character, and no ``str`` or ``bytes``
of the whole text is ever built: ``read(off, n)`` assembles a window,
``save_job`` streams the pieces.

Pieces are stored in blocks of at most ``2 * BLOCK`` (``array('q')`` per
block for starts, lengths and counts, plus each block's byte and newline
totals), so an edit touches one or two blocks whatever the number of
pieces. Typing at the end of an insert extends its piece instead of adding
one.

Line counts. The newline count of a piece is computed when it is made (an
insert counts its bytes; a split counts the smaller half when it is short)
and kept, so the line index is rebuilt only for touched pieces. The
original is counted lazily, per ``COUNT_CHUNK`` (1 MiB) chunk, by a
``LineCountJob`` run in slices (``count_job()``); the chunk counts never go
stale because the original never changes. ``newlines_before(off)``,
``line_of(off)`` and ``line_start(n)`` answer from the counts, or return
``UNCOUNTED`` when a count is still missing (run the job), or ``PENDING``.

Pending reads. Edits never wait for a read: inserting, deleting, undo and
redo only move pieces (a split may read the smaller half of a piece of the
original, up to 64 KiB, to keep its newline count; when that read is
pending the count is just left unknown). Whatever reads (``read``, counts, saving, searching) returns
``PENDING`` (or a job stops with ``waiting``) when the original says the
bytes are not at hand, and goes on after the source's "data" notice. No
exception.

Undo. Each edit (``edit``, ``replace_many``) records which pieces it
removed and which it put in, as compact arrays (never the bytes). Records
are grouped: an edit with ``new_group=False`` joins the open group, which
undo and redo close. ``undo()`` / ``redo()`` move a whole group and restore
the cursor and anchor the group started (ended) with. ``modified`` compares
the top group with the one marked by ``mark_saved``.

Cursor. ``cursor``, ``anchor`` (``== cursor``: no selection) and ``mode``
(0 stream, 1 column selection) are plain byte offsets kept with the text so
a replica shows the same; ``set_cursor`` logs a move.

Operation log
-------------
Every change is appended to ``log`` (an ``OpLog``) as a self-contained
record, so a fresh buffer over the same original that replays the log
reaches the same bytes, cursor, undo and redo stacks and modified flag.
The encoding, version ``LOG_VERSION`` (1)::

    log     = header record*
    header  = "CUEL" version:u8 original_size:uv
    record  = length:uv body            (length of body in bytes)
    body    = op:u8 payload
    uv      = unsigned LEB128 varint
    cur     = cursor:uv anchor:uv mode:u8

    op 1 EDIT    flags:u8 pos:uv del:uv n:uv bytes[n] cur
                 flags bit 0: starts a new undo group
    op 2 MULTI   flags:u8 count:uv [n:uv bytes[n]]  then count times
                 gap:uv del:uv [n:uv bytes[n]]  then cur
                 flags bit 0: new group; bit 1: one insert for all (the
                 bracketed part after count), else one per span. ``gap`` is
                 the distance from the end of the previous span (from 0 for
                 the first); positions are before the edit; spans ascend and
                 do not overlap. One undo record.
    op 3 UNDO
    op 4 REDO
    op 5 CURSOR  cur                    (consecutive moves not yet taken
                                         are merged into one record)
    op 6 SAVED   group:uv               (the group id ``mark_saved`` named)

``OpLog.export()`` is the header and every record; ``take()`` returns the
records added since the last ``take`` (what conmux streams as EDIT_OPS);
``EditBuffer.replay(log_bytes)`` and ``apply_records(records)`` apply them.
A version other than 1 or an unknown op is a ``ValueError``.

Saving
------
``save_job(sink)`` streams the text to ``sink`` in order, in writes of
about ``chunk`` bytes (1 MiB), from a snapshot of the piece list taken when
it starts (editing may go on meanwhile). ``sink`` is a callable
``sink(data)`` or an object with ``write(data)``; when it has ``close()``
that is called once after the last write, and ``abort()`` (when present)
after a failure or ``cancel()``. A sink must not overwrite the original in
place while the job reads it (write elsewhere and rename, as ``FileSink``
and conmux's FS_WRITE do). The job is a ``bytesource`` job: ``step(budget)``,
``waiting`` at a pending read, ``progress``, ``error`` (the exception a
write raised). ``FileSink(path)`` writes a private temp file (random name, mode 0600,
the old file's mode applied before the first byte) next to the real file
``path`` resolves to, fsyncs and renames it over that file on ``close()``.

Search and replace
------------------
``BufferSource(buf)`` is the text as a ``ByteSource``, so the viewer's
``Searcher`` and ``LineIndex`` work on it. ``ReplaceAllJob`` finds every
match (literal bytes, or a bytes regex with an ``\\1`` template) in slices
and builds the new piece list in slices too; nothing changes until the last
slice, which applies everything as one MULTI record (one undo group).
``cancel()`` before that leaves the text as it was.

Encodings. ``sniff(head)`` guesses ``encoding`` ("utf-8" or "latin-1"), a
UTF-8 ``bom`` (3 bytes kept as they are), the line ending (``newline``
"\\n" or "\\r\\n", the more common one; ``mixed`` when both occur) and
whether lines are indented with tabs. The buffer keeps every byte it did
not edit, so line endings and encoding survive a save.
"""
import os
import re
import tempfile
import time
from array import array
from bisect import bisect_left, bisect_right
from itertools import accumulate

from . import _timelimit, bytesource
from .bytesource import PENDING, REGEX_SPAN, ByteSource, _Job

__all__ = ["PENDING", "UNCOUNTED", "EditBuffer", "OpLog", "BufferSource", "SaveJob", "FileSink",
           "LineCountJob", "ReplaceAllJob", "sniff", "LOG_MAGIC", "LOG_VERSION",
           "OP_EDIT", "OP_MULTI", "OP_UNDO", "OP_REDO", "OP_CURSOR", "OP_SAVED",
           "BLOCK", "COUNT_CHUNK"]

LOG_MAGIC = b"CUEL"
LOG_VERSION = 1
OP_EDIT, OP_MULTI, OP_UNDO, OP_REDO, OP_CURSOR, OP_SAVED = 1, 2, 3, 4, 5, 6

#: Pieces per block after a split (a block holds at most twice as many).
BLOCK = 128
#: The original is counted in chunks of this many bytes.
COUNT_CHUNK = 1 << 20
#: A split piece of the original shorter than this has its half counted.
_SPLIT_COUNT = 1 << 16
#: Bytes of the original a line-count query may read at most; beyond that
#: it answers UNCOUNTED and a ``LineCountJob`` does the rest in slices.
COUNT_BUDGET = 4 << 20

_NL = b"\n"
_EMPTY = array("q")


class _Uncounted(object):
    """What a line-count query returns while a count of the original it
    needs is missing (``PENDING`` is None, so this is another value)."""

    __slots__ = ()

    def __repr__(self):
        return "UNCOUNTED"

    def __bool__(self):
        return False


#: Returned by ``newlines_before``, ``line_of``, ``line_count`` and
#: ``line_start`` while the original is not counted far enough.
UNCOUNTED = _Uncounted()


def _bad(v):
    return v is None or v is UNCOUNTED


# ---------------------------------------------------------------------------
# varints
# ---------------------------------------------------------------------------
def _uv(out, n):
    """Append ``n`` (>= 0) to the bytearray ``out`` as a LEB128 varint."""
    if n < 0:
        raise ValueError("negative varint")
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def _rv(data, i):
    """``(value, next index)`` of the varint at ``data[i]``."""
    n = shift = 0
    while True:
        if i >= len(data):
            raise ValueError("truncated varint")
        b = data[i]
        i += 1
        n |= (b & 0x7F) << shift
        if b < 0x80:
            return n, i
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def _adv(s, k):
    """The start of a piece ``k`` bytes into the piece starting at ``s``."""
    return s + k if s >= 0 else s - k


def sniff(head):
    """Guess what the bytes ``head`` (the start of a file) are: a dict with
    ``encoding`` ("utf-8" or "latin-1"), ``bom`` (3 for a UTF-8 BOM, else 0),
    ``utf16`` (a UTF-16 BOM: not editable as text here), ``newline``
    ("\\n" or "\\r\\n"), ``mixed`` (both line endings occur) and ``tabs``
    (more lines start with a tab than with spaces)."""
    head = bytes(head)
    out = {"encoding": "utf-8", "bom": 0, "utf16": False, "newline": "\n",
           "mixed": False, "tabs": False}
    if head.startswith(b"\xef\xbb\xbf"):
        out["bom"] = 3
    elif head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
        out["utf16"] = True
        out["encoding"] = "latin-1"
    else:
        body = head
        # a sequence cut by the end of the sample is not an error
        j = len(body)
        i = j - 1
        while i >= 0 and j - i < 4 and 0x80 <= body[i] < 0xC0:
            i -= 1
        if i >= 0 and body[i] >= 0xC0:
            need = 2 if body[i] < 0xE0 else 3 if body[i] < 0xF0 else 4
            if j - i < need:
                body = body[:i]
        try:
            body.decode("utf-8")
        except UnicodeDecodeError:
            out["encoding"] = "latin-1"
    crlf = head.count(b"\r\n")
    lf = head.count(_NL) - crlf
    if crlf > lf:
        out["newline"] = "\r\n"
    out["mixed"] = bool(crlf and lf)
    tabs = len(re.findall(rb"(?m)^\t", head))
    spaces = len(re.findall(rb"(?m)^  ", head))
    out["tabs"] = tabs > spaces
    return out


# ---------------------------------------------------------------------------
# the log
# ---------------------------------------------------------------------------
class OpLog(object):
    """The operation log of an ``EditBuffer`` (see the module text)."""

    def __init__(self, orig_size):
        self.orig_size = int(orig_size)
        self._recs = []
        self._taken = 0
        self._last_cursor = False
        self.nbytes = 0

    def header(self):
        out = bytearray(LOG_MAGIC)
        out.append(LOG_VERSION)
        _uv(out, self.orig_size)
        return bytes(out)

    def add(self, body, cursor=False):
        rec = bytearray()
        _uv(rec, len(body))
        rec += body
        rec = bytes(rec)
        if cursor and self._last_cursor and len(self._recs) > self._taken:
            self.nbytes -= len(self._recs[-1])
            self._recs[-1] = rec
        else:
            self._recs.append(rec)
        self.nbytes += len(rec)
        self._last_cursor = cursor

    def __len__(self):
        return len(self._recs)

    def records(self):
        """Every record (bytes each)."""
        return list(self._recs)

    def take(self):
        """The records added since the last ``take``, concatenated."""
        data = b"".join(self._recs[self._taken:])
        self._taken = len(self._recs)
        return data

    def export(self):
        """The whole log: header and every record."""
        return self.header() + b"".join(self._recs)


def _cur(out, cursor, anchor, mode):
    _uv(out, cursor)
    _uv(out, anchor)
    out.append(mode & 0xFF)


class _Group(object):
    __slots__ = ("gid", "recs", "cb", "ab", "mb", "ca", "aa", "ma")

    def __init__(self, gid, cb, ab, mb):
        self.gid = gid
        self.recs = []
        self.cb, self.ab, self.mb = cb, ab, mb
        self.ca, self.aa, self.ma = cb, ab, mb


def _flat_len(flat):
    return sum(flat[1::3])


# ---------------------------------------------------------------------------
# EditBuffer
# ---------------------------------------------------------------------------
class EditBuffer(object):
    """A piece table over ``original`` (a ``ByteSource``); see the module
    text. ``size`` defaults to the original's size now; the buffer never
    reads past it."""

    def __init__(self, original, size=None):
        self.original = original
        n = original.size if size is None else int(size)
        self.orig_size = n
        self.add = bytearray()
        self._st = [array("q", [0] if n else [])]
        self._ln = [array("q", [n] if n else [])]
        self._nl = [array("q", [-1] if n else [])]
        self._blen = [n]
        self._bnl = [-1 if n else 0]
        self._ends = []
        self._dirty = 0
        self._size = n
        self._undo = []
        self._redo = []
        self._open = False
        self._gid = 0
        self.saved_gid = 0
        self.cursor = 0
        self.anchor = 0
        self.mode = 0
        self.log = OpLog(n)
        self.version = 0
        self.error = None
        self._ochunks = {}
        self._qbudget = COUNT_BUDGET
        self._listeners = []

    # ---- basics -------------------------------------------------------------
    @property
    def size(self):
        return self._size

    @property
    def pieces(self):
        return sum(len(b) for b in self._ln)

    @property
    def undo_depth(self):
        return len(self._undo)

    @property
    def redo_depth(self):
        return len(self._redo)

    @property
    def top_gid(self):
        return self._undo[-1].gid if self._undo else 0

    @property
    def modified(self):
        return self.top_gid != self.saved_gid

    def listen(self, fn):
        """``fn(pos, removed, inserted)`` after every change of the text
        (an edit, each record of an undo or redo, a MULTI as one span)."""
        if fn not in self._listeners:
            self._listeners.append(fn)

    def unlisten(self, fn):
        if fn in self._listeners:
            self._listeners.remove(fn)

    def iter_pieces(self):
        """``(start, length, newlines)`` of every piece, in order."""
        for st, ln, nl in zip(self._st, self._ln, self._nl):
            for k in range(len(st)):
                yield st[k], ln[k], nl[k]

    # ---- block bookkeeping --------------------------------------------------
    def _ends_get(self):
        ends = self._ends
        d = self._dirty
        nb = len(self._blen)
        if d < nb or len(ends) != nb:
            d = min(d, len(ends), nb)
            base = ends[d - 1] if d else 0
            ends[d:] = accumulate(self._blen[d:], initial=base)
            del ends[d]
            self._dirty = nb
        return ends

    def _locate(self, off):
        """``(block, index, offset in piece)`` of the piece holding byte
        ``off`` (``off < size``)."""
        ends = self._ends_get()
        b = bisect_right(ends, off)
        base = ends[b] - self._blen[b]
        ln = self._ln[b]
        rel = off - base
        k = 0
        n = len(ln)
        while k < n and rel >= ln[k]:
            rel -= ln[k]
            k += 1
        return b, k, rel

    def _split_nl(self, s, n, k, c):
        """Newline counts of the two halves of a piece split ``k`` bytes in."""
        if c < 0:
            return -1, -1
        if c == 0:
            return 0, 0
        small_left = k <= n - k
        if s < 0:
            a = -s - 1
            if small_left:
                cl = self.add.count(_NL, a, a + k)
                return cl, c - cl
            cr = self.add.count(_NL, a + k, a + n)
            return c - cr, cr
        m = k if small_left else n - k
        if m > _SPLIT_COUNT:
            return -1, -1
        d = self.original.read(s if small_left else s + k, m)
        if d is PENDING or len(d) != m:
            return -1, -1
        x = d.count(_NL)
        return (x, c - x) if small_left else (c - x, x)

    def _cut(self, st, ln, nl, off, marks=None):
        """Make a piece boundary at ``off`` in the flat arrays; the index of
        the piece starting there (``len`` at the end). ``marks`` (from
        ``_span``: ``(piece index, offset)`` where each block starts) lets
        the walk start at the right block."""
        k = 0
        if marks is not None and len(marks[0]) > 1:
            m = bisect_right(marks[1], off) - 1
            if m > 0:
                k = marks[0][m]
                off -= marks[1][m]
        n = len(ln)
        while k < n:
            L = ln[k]
            if off < L:
                break
            off -= L
            k += 1
        if k == n or off == 0:
            return k
        s, L, c = st[k], ln[k], nl[k]
        cl, cr = self._split_nl(s, L, off, c)
        st[k:k + 1] = array("q", (s, _adv(s, off)))
        ln[k:k + 1] = array("q", (off, L - off))
        nl[k:k + 1] = array("q", (cl, cr))
        return k + 1

    def _span(self, pos, end):
        """Blocks ``b0..b1`` that hold the bytes of [pos, end) and the
        pieces around its edges, flattened: ``(b0, b1, base, st, ln, nl,
        marks)``; ``marks`` says where each block starts in them."""
        ends = self._ends_get()
        nb = len(ends)
        b0 = min(bisect_left(ends, pos), nb - 1)
        b1 = min(bisect_left(ends, end), nb - 1)
        base = ends[b0] - self._blen[b0]
        if b0 == b1:
            st, ln, nl = array("q", self._st[b0]), array("q", self._ln[b0]), array("q", self._nl[b0])
            return b0, b1, base, st, ln, nl, None
        st, ln, nl = array("q"), array("q"), array("q")
        idx, offs = [], []
        for b in range(b0, b1 + 1):
            idx.append(len(st))
            offs.append(ends[b] - self._blen[b] - base)
            st += self._st[b]
            ln += self._ln[b]
            nl += self._nl[b]
        return b0, b1, base, st, ln, nl, (idx, offs)

    @staticmethod
    def _chunks(st, ln, nl):
        """The blocks the flat arrays are cut into: ``(st, ln, nl, bytes,
        newlines)`` each (newlines -1 when one is unknown)."""
        n = len(st)
        if n <= 2 * BLOCK:
            cuts = [0, n]
        else:
            k = (n + BLOCK - 1) // BLOCK
            cuts = [n * i // k for i in range(k + 1)]
        for i in range(len(cuts) - 1):
            a, e = cuts[i], cuts[i + 1]
            if a == e:
                continue
            s_, l_, c_ = st[a:e], ln[a:e], nl[a:e]
            yield s_, l_, c_, sum(l_), (-1 if -1 in c_ else sum(c_))

    def _store(self, b0, b1, st, ln, nl, blocks=None):
        """Put the flat arrays (or the ``blocks`` made of them already) in
        place of blocks ``b0..b1``."""
        if blocks is None:
            blocks = list(self._chunks(st, ln, nl))
        if not blocks and len(self._blen) == b1 - b0 + 1:
            blocks = [(array("q"), array("q"), array("q"), 0, 0)]
        self._st[b0:b1 + 1] = [b[0] for b in blocks]
        self._ln[b0:b1 + 1] = [b[1] for b in blocks]
        self._nl[b0:b1 + 1] = [b[2] for b in blocks]
        self._blen[b0:b1 + 1] = [b[3] for b in blocks]
        self._bnl[b0:b1 + 1] = [b[4] for b in blocks]
        self._dirty = min(self._dirty, b0)

    def _replace(self, pos, dellen, new):
        """Replace bytes [pos, pos + dellen) with the pieces of the flat
        array ``new`` (start, length, newlines, ...). Returns the removed
        pieces as a flat array."""
        b0, b1, base, st, ln, nl, marks = self._span(pos, pos + dellen)
        j = self._cut(st, ln, nl, pos + dellen - base, marks)
        n0 = len(st)
        i = self._cut(st, ln, nl, pos - base, marks)
        j += len(st) - n0
        if not dellen:
            j = i
        removed = array("q", [0]) * (3 * (j - i))
        removed[0::3] = st[i:j]
        removed[1::3] = ln[i:j]
        removed[2::3] = nl[i:j]
        ns, nn, nc = new[0::3], new[1::3], new[2::3]
        inslen = sum(nn)
        if (dellen == 0 and len(ns) == 1 and i > 0 and ns[0] < 0 and st[i - 1] < 0
                and st[i - 1] - ln[i - 1] == ns[0]):
            # typing on at the end of an insert: grow its piece
            ln[i - 1] += nn[0]
            nl[i - 1] = nl[i - 1] + nc[0] if nl[i - 1] >= 0 and nc[0] >= 0 else -1
        else:
            st[i:j] = ns
            ln[i:j] = nn
            nl[i:j] = nc
        self._store(b0, b1, st, ln, nl)
        self._size += inslen - dellen
        self.version += 1
        for fn in list(self._listeners):
            fn(pos, dellen, inslen)
        return removed

    # ---- reading ------------------------------------------------------------
    def read(self, off, n):
        """Bytes [off, off + n) of the text (clipped to ``size``), or
        ``PENDING`` while a read of the original is pending (every missing
        part has been asked for)."""
        size = self._size
        if off < 0 or n <= 0 or off >= size:
            return b""
        end = min(size, off + n)
        b, k, rel = self._locate(off)
        parts = []
        pending = False
        left = end - off
        add = self.add
        src = self.original
        nb = len(self._st)
        while left > 0 and b < nb:
            st, ln = self._st[b], self._ln[b]
            while k < len(st) and left > 0:
                s, L = st[k], ln[k]
                take = min(L - rel, left)
                if s < 0:
                    a = -s - 1 + rel
                    parts.append(add[a:a + take])
                else:
                    d = src.read(s + rel, take)
                    if d is PENDING:
                        pending = True
                    else:
                        if len(d) < take:
                            # the original shrank under us: keep offsets
                            self.error = ("shrank", src.size)
                            d = bytes(d) + b"\0" * (take - len(d))
                        parts.append(d)
                left -= take
                rel = 0
                k += 1
            b += 1
            k = 0
        if pending:
            return PENDING
        return b"".join(parts)

    def byte(self, off):
        """The byte at ``off`` (int), -1 outside, or ``PENDING``."""
        d = self.read(off, 1)
        if d is PENDING:
            return PENDING
        return d[0] if d else -1

    # ---- line counts --------------------------------------------------------
    def _direct_count(self, a, b):
        if b - a > self._qbudget:
            return UNCOUNTED
        self._qbudget -= b - a
        src = self.original
        n = 0
        while a < b:
            m = min(COUNT_CHUNK, b - a)
            d = src.read(a, m)
            if d is PENDING:
                return PENDING
            if not d:
                break
            n += d.count(_NL)
            a += len(d)
        return n

    def _orig_nl(self, a, b):
        """``\\n`` in original[a:b]: an int, UNCOUNTED (a chunk count is
        missing) or PENDING."""
        if b - a <= 2 * COUNT_CHUNK:
            return self._direct_count(a, b)
        C = COUNT_CHUNK
        ca = -(-a // C)
        cb = b // C
        ch = self._ochunks
        total = 0
        for c in range(ca, cb):
            v = ch.get(c)
            if v is None:
                return UNCOUNTED
            total += v
        x = self._direct_count(a, ca * C)
        if _bad(x):
            return x
        y = self._direct_count(cb * C, b)
        if _bad(y):
            return y
        return total + x + y

    def _range_nl(self, s, n):
        if s < 0:
            a = -s - 1
            return self.add.count(_NL, a, a + n)
        return self._orig_nl(s, s + n)

    def _block_nl(self, b):
        v = self._bnl[b]
        if v >= 0:
            return v
        st, ln, nl = self._st[b], self._ln[b], self._nl[b]
        total = 0
        pending = unknown = False
        for k in range(len(st)):
            c = nl[k]
            if c < 0:
                c = self._range_nl(st[k], ln[k])
                if c is PENDING:
                    pending = True
                    continue
                if c is UNCOUNTED:
                    unknown = True
                    continue
                nl[k] = c
            total += c
        if pending:
            return PENDING
        if unknown:
            return UNCOUNTED
        self._bnl[b] = total
        return total

    def newlines_before(self, off):
        """``\\n`` in [0, off): an int, UNCOUNTED while the original is not
        counted far enough (see ``count_job``), or ``PENDING``."""
        off = max(0, min(off, self._size))
        if off == 0:
            return 0
        self._qbudget = COUNT_BUDGET
        ends = self._ends_get()
        if off >= self._size:
            b = len(ends) - 1
            rel = self._blen[b]
        else:
            b = bisect_right(ends, off)
            rel = off - (ends[b] - self._blen[b])
        total = 0
        for k in range(b):
            c = self._block_nl(k)
            if _bad(c):
                return c
            total += c
        st, ln, nl = self._st[b], self._ln[b], self._nl[b]
        for k in range(len(st)):
            if rel <= 0:
                break
            L = ln[k]
            if rel >= L:
                c = nl[k]
                if c < 0:
                    c = self._range_nl(st[k], L)
                    if _bad(c):
                        return c
                    nl[k] = c
                total += c
                rel -= L
            else:
                c = self._range_nl(st[k], rel)
                if _bad(c):
                    return c
                total += c
                rel = 0
        return total

    def line_of(self, off):
        """1-based line number of the line holding ``off`` (UNCOUNTED / PENDING
        as for ``newlines_before``)."""
        n = self.newlines_before(off)
        if _bad(n):
            return n
        return n + 1

    def line_count(self):
        """Lines in the text (a final line without ``\\n`` counts, an empty
        last line after a final ``\\n`` too), or UNCOUNTED / PENDING."""
        return self.line_of(self._size)

    def counted(self):
        """True when ``line_of`` answers anywhere without a count job."""
        return not _bad(self.line_count())

    def _nth_nl(self, s, n, k):
        """Offset just past the ``k``-th (1-based) ``\\n`` inside the piece
        ``(s, n)``: an int, UNCOUNTED or PENDING."""
        if s < 0:
            a = -s - 1
            i = a - 1
            for _ in range(k):
                i = self.add.find(_NL, i + 1, a + n)
            return i + 1 - a
        a, b = s, s + n
        C = COUNT_CHUNK
        pos = a
        while pos < b:
            e = min(b, (pos // C + 1) * C)
            if pos % C == 0 and e - pos == C and e <= b:
                c = self._ochunks.get(pos // C)
                if c is not None and c < k:
                    k -= c
                    pos = e
                    continue
            d = self.original.read(pos, e - pos)
            if d is PENDING:
                return PENDING
            c = d.count(_NL)
            if pos % C == 0 and len(d) == C:
                self._ochunks[pos // C] = c
            if c >= k:
                i = -1
                for _ in range(k):
                    i = d.find(_NL, i + 1)
                return pos + i + 1 - a
            k -= c
            pos = e
        return UNCOUNTED

    def line_start(self, n):
        """Offset where line ``n`` (1-based) starts; past the last line the
        start of the last line. UNCOUNTED while counts are missing (see
        ``count_job``), or PENDING."""
        want = max(0, int(n) - 1)
        if want == 0:
            return 0
        self._qbudget = COUNT_BUDGET
        ends = self._ends_get()
        seen = 0
        for b in range(len(ends)):
            c = self._block_nl(b)
            if _bad(c):
                return c
            if seen + c < want:
                seen += c
                continue
            base = ends[b] - self._blen[b]
            st, ln, nl = self._st[b], self._ln[b], self._nl[b]
            for k in range(len(st)):
                c = nl[k]
                if seen + c < want:
                    seen += c
                    base += ln[k]
                    continue
                r = self._nth_nl(st[k], ln[k], want - seen)
                if _bad(r):
                    return r
                return base + r
        # fewer lines than asked for: the start of the last one
        last = self.line_count()
        if _bad(last):
            return last
        return self.line_start(last) if last < n else 0

    def count_job(self):
        """A ``LineCountJob`` that counts what ``line_of`` still misses."""
        return LineCountJob(self)

    # ---- editing ------------------------------------------------------------
    def _group(self, new_group):
        if new_group or not self._open or not self._undo:
            self._gid += 1
            g = _Group(self._gid, self.cursor, self.anchor, self.mode)
            self._undo.append(g)
            self._open = True
        return self._undo[-1]

    def _check_span(self, pos, dellen):
        if not (0 <= pos <= self._size) or dellen < 0 or pos + dellen > self._size:
            raise ValueError("span %d+%d outside 0..%d" % (pos, dellen, self._size))

    def edit(self, pos, dellen, data=b"", cursor=None, anchor=None, mode=0,
             new_group=True):
        """Replace bytes [pos, pos + dellen) with ``data``. The cursor goes
        to ``cursor`` (default: after the insert) and the anchor to
        ``anchor`` (default: the cursor). ``new_group=False`` joins the open
        undo group. False when nothing changed. Never reads."""
        data = bytes(data)
        self._check_span(pos, dellen)
        if dellen == 0 and not data:
            return False
        if cursor is None:
            cursor = pos + len(data)
        if anchor is None:
            anchor = cursor
        # the flag logged is what happens: a closed group makes a new one
        new_group = bool(new_group or not self._open or not self._undo)
        body = bytearray((OP_EDIT, 1 if new_group else 0))
        _uv(body, pos)
        _uv(body, dellen)
        _uv(body, len(data))
        body += data
        _cur(body, cursor, anchor, mode)
        self._apply_edit(pos, dellen, data, cursor, anchor, mode, new_group)
        self.log.add(body)
        return True

    def _apply_edit(self, pos, dellen, data, cursor, anchor, mode, new_group):
        if data:
            a = len(self.add)
            self.add += data
            ins = array("q", (-a - 1, len(data), data.count(_NL)))
        else:
            ins = _EMPTY
        g = self._group(new_group)
        rem = self._replace(pos, dellen, ins)
        g.recs.append((pos, rem, ins))
        self._redo = []
        self._set_cur(cursor, anchor, mode)
        g.ca, g.aa, g.ma = self.cursor, self.anchor, self.mode

    def insert(self, pos, data, **kw):
        return self.edit(pos, 0, data, **kw)

    def delete(self, pos, n, **kw):
        return self.edit(pos, n, b"", **kw)

    def _set_cur(self, cursor, anchor, mode):
        size = self._size
        self.cursor = max(0, min(int(cursor), size))
        self.anchor = max(0, min(int(anchor), size))
        self.mode = int(mode) & 0xFF

    def set_cursor(self, cursor, anchor=None, mode=0):
        """Move the cursor (and the anchor: default the cursor) and log it."""
        if anchor is None:
            anchor = cursor
        self._set_cur(cursor, anchor, mode)
        body = bytearray((OP_CURSOR,))
        _cur(body, self.cursor, self.anchor, self.mode)
        self.log.add(body, cursor=True)

    def close_group(self):
        """The next edit starts a new undo group whatever its flag says."""
        self._open = False

    def undo(self):
        """Undo the top group. False when there is none."""
        if not self._undo:
            return False
        g = self._undo.pop()
        for pos, rem, ins in reversed(g.recs):
            self._replace(pos, _flat_len(ins), rem)
        self._set_cur(g.cb, g.ab, g.mb)
        self._redo.append(g)
        self._open = False
        self.log.add(bytes((OP_UNDO,)))
        return True

    def redo(self):
        """Redo the group undone last. False when there is none."""
        if not self._redo:
            return False
        g = self._redo.pop()
        for pos, rem, ins in g.recs:
            self._replace(pos, _flat_len(rem), ins)
        self._set_cur(g.ca, g.aa, g.ma)
        self._undo.append(g)
        self._open = False
        self.log.add(bytes((OP_REDO,)))
        return True

    def mark_saved(self, gid=None):
        """The text as of group ``gid`` (default: now) is what is saved."""
        self.saved_gid = self.top_gid if gid is None else int(gid)
        body = bytearray((OP_SAVED,))
        _uv(body, self.saved_gid)
        self.log.add(body)

    # ---- many spans at once -------------------------------------------------
    def replace_many(self, spans, data, cursor=None, anchor=None, mode=0, new_group=True):
        """Replace each span ``(pos, length)`` of ``spans`` (a flat sequence
        ``pos, length, pos, length, ...``, ascending, not overlapping,
        positions before the change) with ``data`` (bytes: the same for
        every span) or ``data[i]`` (a list: one per span), as one undo
        record. The cursor defaults to the end of the last insert. False
        when there are no spans."""
        gen = self._multi_gen(spans, data, cursor, anchor, mode, new_group)
        for _ in gen:
            pass
        return self._multi_result

    def _multi_gen(self, spans, data, cursor, anchor, mode, new_group, every=2048):
        """Builds the MULTI change; yields every ``every`` spans (so a job
        can slice it); applies it at the end. Sets ``_multi_result``."""
        self._multi_result = False
        spans = array("q", spans)
        count = len(spans) // 2
        if count == 0:
            return
        const = isinstance(data, (bytes, bytearray, memoryview))
        if const:
            data = bytes(data)
        elif len(data) != count:
            raise ValueError("one insert per span")
        if spans[0] < 0 or spans[2 * count - 2] + spans[2 * count - 1] > self._size:
            raise ValueError("span outside the text")
        version = self.version
        new_group = bool(new_group or not self._open or not self._undo)
        # the log record
        body = bytearray((OP_MULTI, (1 if new_group else 0) | (2 if const else 0)))
        _uv(body, count)
        if const:
            _uv(body, len(data))
            body += data
        # inserts go to the add buffer once
        a0 = len(self.add)
        if const:
            ins_c = data.count(_NL)
        P0 = spans[0]
        Pend = spans[2 * count - 2] + spans[2 * count - 1]
        b0, b1, base, st, ln, nl, marks = self._span(P0, Pend)
        j = self._cut(st, ln, nl, Pend - base, marks)
        n0 = len(st)
        i = self._cut(st, ln, nl, P0 - base, marks)
        j = j + len(st) - n0 if Pend > P0 else i
        out = array("q")
        k, koff = i, 0
        cur = P0
        newlen = 0
        add_parts = []
        a = a0 + (len(data) if const else 0)
        prev_end = 0
        for m in range(count):
            p, d = spans[2 * m], spans[2 * m + 1]
            if p < prev_end or d < 0:
                # nothing has changed yet: the text is as it was
                raise ValueError("spans must ascend and not overlap")
            _uv(body, p - prev_end)
            _uv(body, d)
            prev_end = p + d
            # keep [cur, p)
            L = p - cur
            while L > 0:
                s, pl = st[k], ln[k]
                take = min(pl - koff, L)
                out.append(_adv(s, koff))
                out.append(take)
                out.append(nl[k] if take == pl else -1)
                newlen += take
                koff += take
                L -= take
                if koff == pl:
                    k += 1
                    koff = 0
            # drop [p, p + d)
            L = d
            while L > 0:
                pl = ln[k]
                take = min(pl - koff, L)
                koff += take
                L -= take
                if koff == pl:
                    k += 1
                    koff = 0
            cur = p + d
            if const:
                if data:
                    out.append(-a0 - 1)
                    out.append(len(data))
                    out.append(ins_c)
                    newlen += len(data)
            else:
                piece = bytes(data[m])
                _uv(body, len(piece))
                body += piece
                if piece:
                    add_parts.append(piece)
                    out.append(-a - 1)
                    out.append(len(piece))
                    out.append(piece.count(_NL))
                    a += len(piece)
                    newlen += len(piece)
            if m % every == every - 1:
                yield m / float(count)
                if self.version != version:
                    raise RuntimeError("the buffer changed during replace_many")
        # the new blocks, in slices too
        removed = array("q", [0]) * (3 * (j - i))
        removed[0::3] = st[i:j]
        removed[1::3] = ln[i:j]
        removed[2::3] = nl[i:j]
        st[i:j] = out[0::3]
        ln[i:j] = out[1::3]
        nl[i:j] = out[2::3]
        blocks = []
        for blk in self._chunks(st, ln, nl):
            blocks.append(blk)
            if len(blocks) % 1024 == 0:
                yield 1.0
                if self.version != version:
                    raise RuntimeError("the buffer changed during replace_many")
        # apply
        if const:
            self.add += data
        else:
            self.add += b"".join(add_parts)
        if cursor is None:
            cursor = P0 + newlen
        if anchor is None:
            anchor = cursor
        _cur(body, cursor, anchor, mode)
        g = self._group(new_group)
        self._store(b0, b1, st, ln, nl, blocks)
        self._size += newlen - (Pend - P0)
        self.version += 1
        g.recs.append((P0, removed, out))
        self._redo = []
        self._set_cur(cursor, anchor, mode)
        g.ca, g.aa, g.ma = self.cursor, self.anchor, self.mode
        self.log.add(body)
        for fn in list(self._listeners):
            fn(P0, Pend - P0, newlen)
        self._multi_result = True

    # ---- replay -------------------------------------------------------------
    def replay(self, log):
        """Apply an exported log (header and records). ``ValueError`` when
        the header names another version or original size."""
        log = bytes(log)
        if log[:4] != LOG_MAGIC or len(log) < 5:
            raise ValueError("not an edit log")
        if log[4] != LOG_VERSION:
            raise ValueError("edit log version %d (want %d)" % (log[4], LOG_VERSION))
        n, i = _rv(log, 5)
        if n != self.orig_size:
            raise ValueError("edit log for an original of %d bytes, not %d"
                             % (n, self.orig_size))
        return self.apply_records(log[i:])

    def apply_records(self, data):
        """Apply records (as ``OpLog.take`` returns them). Returns how many."""
        data = bytes(data)
        i = 0
        n = 0
        while i < len(data):
            L, i = _rv(data, i)
            if i + L > len(data):
                raise ValueError("truncated record")
            self._apply_record(data[i:i + L])
            i += L
            n += 1
        return n

    @classmethod
    def from_log(cls, original, log):
        """A new buffer over ``original`` with ``log`` replayed."""
        buf = cls(original)
        buf.replay(log)
        return buf

    def _apply_record(self, body):
        if not body:
            raise ValueError("empty record")
        op = body[0]
        if op == OP_EDIT:
            flags = body[1]
            pos, i = _rv(body, 2)
            dl, i = _rv(body, i)
            n, i = _rv(body, i)
            data = body[i:i + n]
            i += n
            c, a, m = self._read_cur(body, i)
            self.edit(pos, dl, data, cursor=c, anchor=a, mode=m, new_group=bool(flags & 1))
        elif op == OP_MULTI:
            flags = body[1]
            count, i = _rv(body, 2)
            const = bool(flags & 2)
            if const:
                n, i = _rv(body, i)
                data = body[i:i + n]
                i += n
            else:
                data = []
            spans = array("q")
            prev = 0
            for _ in range(count):
                gap, i = _rv(body, i)
                d, i = _rv(body, i)
                p = prev + gap
                spans.append(p)
                spans.append(d)
                prev = p + d
                if not const:
                    n, i = _rv(body, i)
                    data.append(body[i:i + n])
                    i += n
            c, a, m = self._read_cur(body, i)
            self.replace_many(spans, data, cursor=c, anchor=a, mode=m,
                              new_group=bool(flags & 1))
        elif op == OP_UNDO:
            self.undo()
        elif op == OP_REDO:
            self.redo()
        elif op == OP_CURSOR:
            c, a, m = self._read_cur(body, 1)
            self.set_cursor(c, a, m)
        elif op == OP_SAVED:
            gid, _i = _rv(body, 1)
            self.mark_saved(gid)
        else:
            raise ValueError("unknown edit op %d" % op)

    @staticmethod
    def _read_cur(body, i):
        c, i = _rv(body, i)
        a, i = _rv(body, i)
        if i >= len(body):
            raise ValueError("truncated cursor")
        return c, a, body[i]

    # ---- saving -------------------------------------------------------------
    def save_job(self, sink, chunk=1 << 20):
        """A ``SaveJob`` streaming the text as it is now to ``sink``."""
        return SaveJob(self, sink, chunk)

    def save(self, sink, chunk=1 << 20):
        """Run a ``SaveJob`` as far as it goes now and return it: ``done``
        when everything was written, else ``waiting`` (step it again after
        the original's notice) or ``error``."""
        job = SaveJob(self, sink, chunk)
        while not job.step(1e9):
            if job.waiting:
                break
        return job


# ---------------------------------------------------------------------------
# BufferSource
# ---------------------------------------------------------------------------
class BufferSource(ByteSource):
    """The text of an ``EditBuffer`` as a ``ByteSource`` (for ``Searcher``,
    ``LineIndex``, ``PageCache``). Notices of the original are passed on."""

    pushes = True

    def __init__(self, buf):
        self.buf = buf
        self.max_read = max(65536, min(getattr(buf.original, "max_read", 1 << 30), 1 << 30))
        self._fwd = self._forward
        buf.original.subscribe(self._fwd)

    @property
    def size(self):
        return self.buf.size

    @property
    def error(self):
        return self.buf.original.error

    def read(self, off, n):
        return self.buf.read(off, n)

    def _forward(self, src, what):
        self._notify(what)

    def close(self):
        self.buf.original.unsubscribe(self._fwd)


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
class SaveJob(_Job):
    """Streams a snapshot of the text to a sink (see "Saving")."""

    def __init__(self, buf, sink, chunk=1 << 20):
        self.buf = buf
        self.sink = sink
        self._write = sink.write if hasattr(sink, "write") else sink
        self.chunk = max(1, int(chunk))
        self._blocks = list(zip(list(buf._st), list(buf._ln)))
        self.total = buf.size
        self.gid = buf.top_gid
        self.version = buf.version
        self.written = 0
        self.error = None
        self._b = 0
        self._k = 0
        self._off = 0
        self._out = bytearray()

    def _flush(self):
        if self._out:
            data = bytes(self._out)
            self._out = bytearray()
            self._write(data)
            self.written += len(data)

    def _fail(self, e):
        self.error = e
        self.done = True
        ab = getattr(self.sink, "abort", None)
        if ab is not None:
            try:
                ab()
            except Exception:  # noqa: BLE001
                pass

    def cancel(self):
        if not self.done:
            ab = getattr(self.sink, "abort", None)
            if ab is not None:
                try:
                    ab()
                except Exception:  # noqa: BLE001
                    pass
        _Job.cancel(self)

    def step(self, budget=0.008):
        if self.done:
            return True
        self.waiting = False
        deadline = time.monotonic() + budget
        add = self.buf.add
        src = self.buf.original
        blocks = self._blocks
        chunk = self.chunk
        try:
            while self._b < len(blocks):
                st, ln = blocks[self._b]
                if self._k >= len(st):
                    self._b += 1
                    self._k = 0
                    continue
                s, n = st[self._k], ln[self._k]
                take = min(n - self._off, max(1, chunk - len(self._out)))
                if s < 0:
                    a = -s - 1 + self._off
                    self._out += add[a:a + take]
                else:
                    d = src.read(s + self._off, take)
                    if d is PENDING:
                        self.waiting = True
                        return False
                    if len(d) < take:
                        raise IOError("the original file shrank while saving")
                    self._out += d
                self._off += take
                if self._off >= n:
                    self._k += 1
                    self._off = 0
                if len(self._out) >= chunk:
                    self._flush()
                    self.progress = self.written / float(max(1, self.total))
                    if time.monotonic() >= deadline:
                        return False
            self._flush()
            cl = getattr(self.sink, "close", None)
            if cl is not None:
                cl()
        except Exception as e:  # noqa: BLE001
            self._fail(e)
            return True
        self.progress = 1.0
        self.done = True
        return True


def _read_umask():
    # read once at import: os.umask() can only be read by setting it, and a
    # window with umask 0 while other threads create files must not recur
    if os.name == "nt":
        return 0
    old = os.umask(0o077)
    os.umask(old)
    return old


_UMASK = _read_umask()


class FileSink(object):
    """A save target. It resolves ``path`` (a symlink is followed, so the
    link stays a link and its target is replaced), creates a private
    temp file ``.<name>.<random>.tmp`` beside the real file with
    ``tempfile.mkstemp`` (exclusive, mode 0600, a name nobody can guess),
    and on ``close()`` fsyncs it and renames it over the file.

    The old file's mode is applied to the open descriptor before the first
    content byte (POSIX; a failure aborts the save with the ``OSError``), so
    a private file is never readable half-written. A new file ends with
    ``0o666 & ~umask``. On Windows, where an open file cannot be renamed
    over, the old file is moved aside (to a random name) and removed
    first, which works because ``LocalSource`` opens with
    ``FILE_SHARE_DELETE``: the editor keeps reading the old bytes. Another
    program (a virus scanner, a backup) may have the file for a moment in a
    way that allows neither: ``close()`` tries again for ``PATIENCE``
    seconds before the save fails.
    ``abort()`` removes the temp file."""

    PATIENCE = 1.0

    def __init__(self, path):
        self.path = os.path.realpath(os.fspath(path))
        folder, base = os.path.split(self.path)
        self._new = False
        mode = None
        try:
            mode = os.stat(self.path).st_mode & 0o7777
        except OSError:
            self._new = True
        fd, self.tmp = tempfile.mkstemp(dir=folder or ".", prefix="." + base + ".",
                                        suffix=".tmp")
        try:
            if mode is not None and os.name != "nt":
                os.fchmod(fd, mode)
            self._f = os.fdopen(fd, "wb")
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.remove(self.tmp)
            except OSError:
                pass
            raise
        self._mode = mode
        self.closed = False

    def write(self, data):
        self._f.write(data)

    def close(self):
        if self.closed:
            return
        self._f.flush()
        os.fsync(self._f.fileno())
        self._f.close()
        if os.name == "nt":
            # only the read-only bit exists here: set it after the last write
            if self._mode is not None:
                try:
                    os.chmod(self.tmp, self._mode)
                except OSError:
                    pass
        elif self._new:
            os.chmod(self.tmp, 0o666 & ~_UMASK)
        due = time.monotonic() + (self.PATIENCE if os.name == "nt" else 0)
        while True:
            try:
                self._put()
                break
            except PermissionError:
                if time.monotonic() >= due:
                    raise
                time.sleep(0.02)
        self.closed = True

    def _put(self):
        """The temp file takes the place of the file."""
        try:
            os.replace(self.tmp, self.path)
        except PermissionError:
            # Windows will not rename over a file that is open (the editor
            # still reads its original): move that one aside first (it was
            # opened with FILE_SHARE_DELETE), then drop it; the open handle
            # keeps reading the old bytes
            folder, base = os.path.split(self.path)
            fd, aside = tempfile.mkstemp(dir=folder or ".", prefix="." + base + ".",
                                         suffix=".old")
            os.close(fd)
            try:
                os.replace(self.path, aside)
            except OSError:
                os.remove(aside)            # the empty one made just now
                raise
            try:
                os.replace(self.tmp, self.path)
            except OSError:
                os.replace(aside, self.path)
                raise
            try:
                os.chmod(aside, 0o666)      # a read-only file cannot be removed
                os.remove(aside)
            except OSError:
                pass

    def abort(self):
        if self.closed:
            return
        self.closed = True
        try:
            self._f.close()
        finally:
            try:
                if os.name == "nt":
                    os.chmod(self.tmp, 0o666)   # a read-only file cannot be removed
                os.remove(self.tmp)
            except OSError:
                pass


class LineCountJob(_Job):
    """Counts the newlines of every piece whose count is unknown, a
    ``COUNT_CHUNK`` at a time (and remembers the counts of whole chunks of
    the original, so later splits of a piece are counted from them). Edits
    between slices are fine: each slice looks for the first piece still
    unknown and goes on with it."""

    def __init__(self, buf):
        self.buf = buf
        self.total = max(1, sum(n for s, n, c in buf.iter_pieces() if c < 0))
        self.counted = 0
        self._cur = None            # (start, length, bytes counted, newlines)
        if self.total == 1 and not any(c < 0 for _s, _n, c in buf.iter_pieces()):
            self.done = True
            self.progress = 1.0

    def _first_unknown(self):
        buf = self.buf
        for b in range(len(buf._st)):
            if buf._bnl[b] >= 0:
                continue
            nl = buf._nl[b]
            try:
                return b, nl.index(-1)
            except ValueError:
                buf._bnl[b] = sum(nl)
        return None

    def step(self, budget=0.008):
        if self.done:
            return True
        self.waiting = False
        deadline = time.monotonic() + budget
        buf = self.buf
        C = COUNT_CHUNK
        while True:
            hit = self._first_unknown()
            if hit is None:
                self.done = True
                self.progress = 1.0
                return True
            b, k = hit
            s, n = buf._st[b][k], buf._ln[b][k]
            if s < 0:
                a = -s - 1
                c = buf.add.count(_NL, a, a + n)
            else:
                cur = self._cur
                if cur is None or cur[0] != s or cur[1] != n:
                    cur = [s, n, 0, 0]
                    self._cur = cur
                while cur[2] < n:
                    pos = s + cur[2]
                    m = min(n - cur[2], C - pos % C)
                    known = buf._ochunks.get(pos // C) if pos % C == 0 and m == C else None
                    if known is None:
                        d = buf.original.read(pos, m)
                        if d is PENDING:
                            self.waiting = True
                            return False
                        known = d.count(_NL)
                        if pos % C == 0 and m == C and len(d) == C:
                            buf._ochunks[pos // C] = known
                    cur[2] += m
                    cur[3] += known
                    self.counted += m
                    self.progress = min(0.99, self.counted / float(self.total))
                    if time.monotonic() >= deadline and cur[2] < n:
                        return False
                c = cur[3]
                self._cur = None
            buf._nl[b][k] = c
            if -1 not in buf._nl[b]:
                buf._bnl[b] = sum(buf._nl[b])
            if time.monotonic() >= deadline:
                return False


_WAIT = "wait"          # what the replace-all generator yields at a pending read


class ReplaceAllJob(_Job):
    """Replace every match of ``needle`` (bytes) or ``regex`` (a compiled
    bytes pattern) in [start, end) with ``repl`` (bytes; for a regex with
    ``template=True`` expanded per match: ``\\1``, ``\\g<name>``). Runs in
    slices: first the search, then the new piece list; the text changes
    only in the last slice, as one MULTI record (one undo group). After it
    finished ``count`` is the number of matches replaced; ``cancel()``
    before the end changes nothing; if the buffer was edited meanwhile it
    stops with ``error`` set and nothing replaced, and with ``error``
    "slow" when the regex took too long for the text (as ``Searcher``).
    Any other exception ends it with ``error`` "failed", its text in
    ``reason`` and nothing replaced."""

    SMALL = 16384           # a chunk that took too long is tried again in this size

    def __init__(self, buf, needle=None, regex=None, repl=b"", template=False, start=0,
                 end=None, chunk=1 << 20, cursor=None, new_group=True):
        if (needle is None) == (regex is None):
            raise ValueError("give needle or regex")
        if needle is not None and not needle:
            raise ValueError("empty needle")
        self.buf = buf
        self.src = BufferSource(buf)
        self.needle = needle
        self.regex = regex
        self.repl = bytes(repl)
        self.template = bool(template and regex is not None)
        self.start = max(0, start)
        self.end = buf.size if end is None else min(end, buf.size)
        self.chunk = max(4096, int(chunk))
        self.cursor = cursor
        self.new_group = new_group
        self.version = buf.version
        self.spans = array("q")
        self.inserts = [] if self.template else None
        self.count = 0
        self.error = self.reason = None
        self.phase = "search"
        self._gen = self._run()

    def cancel(self):
        self.src.close()
        _Job.cancel(self)

    def _scan(self):
        pos, hi = self.start, self.end
        last_end = pos
        total = max(1, hi - pos)
        first = pos
        while pos < hi:
            wend = min(hi, pos + self.chunk)
            if self.needle is not None:
                nd = self.needle
                d = self.src.read(pos, wend - pos + len(nd) - 1)
                while d is PENDING:
                    yield _WAIT
                    d = self.src.read(pos, wend - pos + len(nd) - 1)
                i = d.find(nd, max(0, last_end - pos))
                while i >= 0 and pos + i < wend and pos + i + len(nd) <= hi:
                    self.spans.append(pos + i)
                    self.spans.append(len(nd))
                    last_end = pos + i + len(nd)
                    i = d.find(nd, i + len(nd))
            else:
                ctx = min(pos, 256)
                want = ctx + wend - pos + REGEX_SPAN
                d = self.src.read(pos - ctx, want)
                while d is PENDING:
                    yield _WAIT
                    d = self.src.read(pos - ctx, want)
                limit = wend - pos + ctx
                lim_hi = hi - (pos - ctx)

                def look():             # left at any point: it fills lists of its own
                    spans, inserts = [], []
                    for m in self.regex.finditer(d, max(ctx, last_end - (pos - ctx)), lim_hi):
                        if m.start() >= limit:
                            break
                        if m.end() == m.start():
                            continue
                        spans += (pos - ctx + m.start(), m.end() - m.start())
                        if self.template:
                            inserts.append(m.expand(self.repl))
                    return spans, inserts

                try:
                    spans, inserts = _timelimit.run(look, bytesource.REGEX_SECONDS)
                except _timelimit.TooSlow:
                    if wend - pos <= self.SMALL:
                        raise RuntimeError("slow")
                    self.chunk = self.SMALL
                    yield None
                    continue
                if spans:
                    self.spans.extend(spans)
                    last_end = spans[-2] + spans[-1]
                if self.template:
                    self.inserts.extend(inserts)
            pos = max(wend, last_end)
            self.progress = 0.5 * min(1.0, (pos - first) / float(total))
            yield None

    def _run(self):
        for x in self._scan():
            yield x
        self.phase = "build"
        n = len(self.spans) // 2
        if n == 0:
            return
        data = self.inserts if self.template else self.repl
        cur = self.cursor
        gen = self.buf._multi_gen(self.spans, data, cur, None, 0, self.new_group)
        for frac in gen:
            self.progress = 0.5 + 0.5 * frac
            yield None
        self.count = n

    def step(self, budget=0.008):
        if self.done:
            return True
        self.waiting = False
        deadline = time.monotonic() + budget
        while True:
            if self.buf.version != self.version and self.phase != "done":
                self.error = "changed"
                self.cancel()
                return True
            try:
                x = next(self._gen)
            except StopIteration:
                self.phase = "done"
                self.done = True
                self.progress = 1.0
                self.src.close()
                return True
            except RuntimeError as e:
                self.error = str(e)
                self.cancel()
                return True
            except Exception as e:
                if self.buf.version != self.version:
                    raise               # the text is replaced: a listener's own fault
                self.error, self.reason = "failed", str(e) or type(e).__name__
                self.cancel()
                return True
            if x is _WAIT:
                self.waiting = True
                return False
            if time.monotonic() >= deadline:
                return False
