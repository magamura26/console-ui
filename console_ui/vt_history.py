"""
vt_history.py: the cold tier of the emulator's scrollback (console_ui.vt).

A warm row is ``(text, runs)``: the glyphs of a line joined (see
``console_ui.vt.compact_row``) and its style runs as u32 pairs ``(cells,
style id)`` over the pane's style table. A cold block holds consecutive
warm rows in one ``bytes`` object, with the styles and links those rows
use, so it can be read with nothing else at hand: not the pane, not its
style table. That is what lets a block outlive a style-table compaction and
be spilled to a file.

Raw block (little-endian):

    "CVB1"
    u64 first line   u32 rows   u32 styles   u32 link bytes
    u32 text bytes   u32 run bytes
    styles     5 x u32 each: fg, bg, attrs, underline colour, link (local id)
    links      UTF-8 JSON list of URLs; index = local link id, entry 0 is ""
    text       UTF-8, the rows joined with "\\n"
    runs       per row: u32 pair count, then the pairs (cells, local style id)

Local style 0 is always the default style. A compressed block is ``"CVZ1"``
followed by the zlib stream of a raw block. ``decode_block`` takes either.

Soft wraps. A block with rows that autowrap continued on the next row
starts with ``"CVB2"`` and has one more section after the runs:

    wraps      u32 count, then per wrapped row a u32 pair: its index in the
               block (ascending) and the number of its cells that belong to
               the line (the pane width when it wrapped, so the blanks cut
               from the end of its text can be put back)

A block with no such row is a ``"CVB1"`` block, byte for byte what it was
before the section existed; both decode. ``decode_block`` leaves the
wraps out, ``decode_block_wraps`` gives them as well.

What ``decode_block`` refuses (ValueError), besides lengths that do not add
up: a row of more than ``MAX_ROW_CELLS`` cells (in its text or in the cell
counts of its style runs), a wrap mark larger than that, and a control
character in the text of a row. No pane writes such a block; a damaged or
hostile one must not become a row of 2**32 cells when it is read.

Standard library only; imports nothing from console_ui.
"""
import json
import re
import struct
import sys
import zlib
from array import array
from bisect import bisect_right
from itertools import accumulate

TC = "I" if array("I").itemsize == 4 else "L"
_SWAP = sys.byteorder != "little"
_HEAD = struct.Struct("<4sQIIIII")
RAW = b"CVB1"
#: a raw block with a wraps section
RAW2 = b"CVB2"
ZIP = b"CVZ1"
#: a block is closed when its rows pass this many bytes of text
BLOCK_BYTES = 60000
#: and never holds more rows than this
BLOCK_ROWS = 4096
#: zlib level: 1 is three times as fast as 6 and 10 % larger on terminal text.
#: zlib-ng (the zlib of some Python builds, Windows 3.14 among them) has another
#: level 1: quicker, but a third larger, and on text with little repetition
#: hardly smaller than the raw block. Its level 2 is the like of zlib's 1.
LEVEL = 2 if "zlib-ng" in getattr(zlib, "ZLIB_RUNTIME_VERSION", "") else 1
#: a block that claims to unpack to more than this is refused
MAX_RAW = 16 << 20
#: a row of a block has at most this many cells: the widest pane there is
#: (``console_ui.vt.MAX_COLS``). A block that says otherwise is refused, so
#: that a damaged run count is not expanded into a row of 2**32 cells.
MAX_ROW_CELLS = 4096
#: a control character in the text of rows (not the "\n" between two rows,
#: not the "\x1f" between two cells): no cell ever holds one, so text that
#: has one is not the text of rows
has_control = re.compile("[\x00-\x09\x0b-\x1e\x7f-\x9f]").search
DEFAULT_STYLE = (0, 0, 0, 0, 0)


def _le(arr):
    if _SWAP:
        arr = array(TC, arr)
        arr.byteswap()
    return arr.tobytes()


def _from_le(data):
    arr = array(TC)
    arr.frombytes(data)
    if _SWAP:
        arr.byteswap()
    return arr


def pack_block(first, texts, runs, styles, links, wraps=None):
    """A raw block of the warm rows ``zip(texts, runs)`` whose first line
    has the absolute number ``first``. ``styles`` and ``links`` are the
    pane's tables; the block gets its own, with only what it uses.
    ``wraps`` maps absolute line numbers to wrap marks (cells); those of
    the block's lines go into it."""
    n = len(texts)
    magic = RAW
    wrap_bytes = b""
    if wraps:
        if len(wraps) < n:
            hit = sorted([k for k in wraps if first <= k < first + n])
        else:
            hit = [k for k in range(first, first + n) if k in wraps]
        if hit:
            marks = array(TC, (len(hit),))
            for k in hit:
                marks.append(k - first)
                marks.append(wraps[k])
            wrap_bytes = _le(marks)
            magic = RAW2
    local = [DEFAULT_STYLE]
    if not any(runs):
        run_bytes = bytes(4 * n)
        link_bytes = b'[""]'
    else:
        ids = {0: 0}
        lids = {0: 0}
        llist = [""]
        out = array(TC)
        add = out.append
        ext = out.extend
        for r in runs:
            if not r:
                add(0)
                continue
            pairs = array(TC)
            pairs.frombytes(r)
            add(len(pairs) >> 1)
            for k in range(1, len(pairs), 2):
                sid = pairs[k]
                lid = ids.get(sid)
                if lid is None:
                    st = styles[sid] if sid < len(styles) else DEFAULT_STYLE
                    if st[4]:
                        link = lids.get(st[4])
                        if link is None:
                            link = lids[st[4]] = len(llist)
                            llist.append(links[st[4]] if st[4] < len(links) else "")
                        st = st[:4] + (link,)
                    lid = ids[sid] = len(local)
                    local.append(st)
                pairs[k] = lid
            ext(pairs)
        run_bytes = _le(out)
        link_bytes = json.dumps(llist).encode("utf-8", "surrogatepass")
    text = "\n".join(texts).encode("utf-8", "surrogatepass")
    flat = array(TC)
    for st in local:
        flat.extend(array(TC, st))
    return b"".join((
        _HEAD.pack(magic, first, n, len(local), len(link_bytes), len(text), len(run_bytes)),
        _le(flat), link_bytes, text, run_bytes, wrap_bytes))


def compress_block(data):
    """The compressed form of a raw block (a compressed one is returned
    as it is)."""
    if data[:4] == ZIP:
        return data
    return ZIP + zlib.compress(data, LEVEL)


def block_info(data):
    """``(first line, rows)`` of a block, without unpacking a raw one."""
    if data[:4] == ZIP:
        d = zlib.decompressobj()
        head = d.decompress(data[4:], _HEAD.size)
    else:
        head = data[:_HEAD.size]
    if len(head) < _HEAD.size or head[:4] not in (RAW, RAW2):
        raise ValueError("not a scrollback block")
    _magic, first, n, _ns, _nl, _nt, _nr = _HEAD.unpack(head)
    return first, n


def decode_block(data):
    """``(first, rows, styles, links)`` of a block, raw or compressed.

    ``rows`` is a list of warm rows ``(text, runs)`` whose run ids index
    ``styles`` (a list of style tuples, entry 0 the default style); the
    link field of a style indexes ``links``. Raises ``ValueError`` on
    anything that is not a whole block."""
    return decode_block_wraps(data)[:4]


def decode_block_wraps(data):
    """``(first, rows, styles, links, wraps)``: as ``decode_block``, and
    the soft wraps of the block as a dict ``{row index: cells}`` (empty
    for a block without the section)."""
    if data[:4] == ZIP:
        d = zlib.decompressobj()
        try:
            data = d.decompress(data[4:], MAX_RAW)
        except zlib.error as exc:
            raise ValueError("damaged scrollback block: %s" % exc)
        if d.unconsumed_tail or not d.eof:
            raise ValueError("scrollback block too large or cut")
    if len(data) < _HEAD.size or data[:4] not in (RAW, RAW2):
        raise ValueError("not a scrollback block")
    magic, first, n, ns, nl, nt, nr = _HEAD.unpack_from(data)
    p = _HEAD.size
    end = p + 20 * ns + nl + nt + nr
    wraps = {}
    if magic == RAW2:
        if (len(data) - end) % 8 != 4 or len(data) < end:
            raise ValueError("scrollback block with wrong lengths")
        arr = _from_le(data[end:])
        if len(arr) != 1 + 2 * arr[0]:
            raise ValueError("scrollback block with wrong wraps")
        last = -1
        for i in range(1, len(arr), 2):
            if not last < arr[i] < n or not 0 < arr[i + 1] <= MAX_ROW_CELLS:
                raise ValueError("scrollback block with wrong wraps")
            last = arr[i]
            wraps[last] = arr[i + 1]
        data = data[:end]
    if end != len(data) or ns < 1 or nr % 4:
        raise ValueError("scrollback block with wrong lengths")
    flat = _from_le(data[p:p + 20 * ns])
    p += 20 * ns
    styles = [tuple(flat[i:i + 5]) for i in range(0, len(flat), 5)]
    try:
        links = json.loads(data[p:p + nl].decode("utf-8", "surrogatepass"))
        p += nl
        text = data[p:p + nt].decode("utf-8", "surrogatepass")
    except ValueError as exc:
        raise ValueError("damaged scrollback block: %s" % exc)
    if has_control(text):
        raise ValueError("scrollback block with a control character in a row")
    texts = text.split("\n")
    p += nt
    if type(links) is not list or not links or len(texts) != n:
        raise ValueError("scrollback block with wrong tables")
    if nt > MAX_ROW_CELLS:              # (else no row can be too wide)
        for t in texts:
            if len(t) > MAX_ROW_CELLS and (t.count("\x1f") if t[:1] == "\x1f" else len(t)) > MAX_ROW_CELLS:
                raise ValueError("scrollback block with a row wider than a pane")
    nlinks = len(links)
    for st in styles:
        if st[4] >= nlinks:
            raise ValueError("scrollback block with a link out of range")
    rb = data[p:p + nr]
    if rb == bytes(4 * n):
        return first, [(t, b"") for t in texts], styles, links, wraps
    arr = _from_le(rb)
    rows = []
    add = rows.append
    i = 0
    end = len(arr)
    for t in texts:
        if i >= end:
            raise ValueError("scrollback block with short runs")
        c = arr[i] * 2
        i += 1
        if c:
            pairs = arr[i:i + c]
            if len(pairs) != c or max(pairs[1::2]) >= ns:
                raise ValueError("scrollback block with a style out of range")
            if sum(pairs[0::2]) > MAX_ROW_CELLS:
                raise ValueError("scrollback block with a row wider than a pane")
            add((t, pairs.tobytes()))
            i += c
        else:
            add((t, b""))
    if i != end:
        raise ValueError("scrollback block with extra runs")
    return first, rows, styles, links, wraps


def block_rows(texts, runs, limit):
    """How many of the first ``limit`` warm rows make one block."""
    n = min(len(texts), limit, BLOCK_ROWS)
    acc = list(accumulate([len(t) + len(r) + 5 for t, r in zip(texts[:n], runs[:n])]))
    return max(1, bisect_right(acc, BLOCK_BYTES))


def make_block(first, texts, runs, styles, links, limit, wraps=None):
    """``(rows taken, raw block)`` from the head of the warm tier: at most
    ``limit`` rows and at most 64 KiB (one row may be longer than that).
    ``wraps``: the pane's wrap marks by absolute line, see ``pack_block``."""
    k = block_rows(texts, runs, limit)
    while True:
        data = pack_block(first, texts[:k], runs[:k], styles, links, wraps)
        if len(data) <= 65536 or k == 1:
            return k, data
        k = max(1, k // 2)          # text that is three bytes a character
