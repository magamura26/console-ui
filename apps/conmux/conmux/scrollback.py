"""The scrollback service: pages and searches over a pane's whole history.

Lines are addressed by absolute number everywhere. A pane's lines are, from
oldest to newest: the blocks spilled to disk (``conmux.spill``), the
history the emulator holds (warm rows and cold blocks), the main screen.

``page(pane, first, count)`` returns ``(oldest, frame)``: a self-contained
cellcodec keyframe (``top`` = first line returned, its own style and link
tables) as SCROLLBACK_PAGE carries it. ``search(...)`` returns the REPLY
result ``{"hits": [[pane, line, x, cells], ...], "next": line or None}``.
"""
import collections
import re
from array import array
from bisect import bisect_right

from console_ui import cellcodec
from console_ui import screen as _screen
from console_ui import vt as _vt

from conmux import proto

__all__ = ["page", "search", "marks", "text_range", "OutOfRange", "BadPattern", "TooLarge",
           "oldest", "lines_end", "COPY_MAX"]

TC = _vt.TC
#: the most UTF-8 bytes copy-range returns
COPY_MAX = 1 << 20
#: lines one piece of a copy reads at a time (the size check runs per piece)
_COPY_CHUNK = 2048
#: rows a whole-line copy follows a wrapped line at most, each way
_EXTEND = 4096


class OutOfRange(ValueError):
    pass


class BadPattern(ValueError):
    pass


class TooLarge(ValueError):
    pass


def oldest(pane):
    """The oldest line the pane holds (disk or memory)."""
    vt = pane.vt
    if pane.spill is not None:
        o = pane.spill.oldest()
        if o is not None and o < vt.history_first:
            return o
    return vt.history_first


def lines_end(pane):
    vt = pane.vt
    return vt.top + vt.rows


class _Tables(object):
    """The page's own style and link tables, filled as rows use styles."""

    def __init__(self):
        self.styles = [cellcodec.DEFAULT_STYLE]
        self.links = [""]
        self._sid = {cellcodec.DEFAULT_STYLE: 0}
        self._lid = {"": 0}

    def mapper(self, styles, links):
        """A function from a source table's style id to a page style id."""
        cache = {0: 0}

        def m(sid):
            got = cache.get(sid)
            if got is None:
                st = styles[sid] if sid < len(styles) else cellcodec.DEFAULT_STYLE
                link = st[4]
                if link:
                    url = links[link] if link < len(links) else ""
                    lid = self._lid.get(url)
                    if lid is None:
                        lid = self._lid[url] = len(self.links)
                        self.links.append(url)
                    st = st[:4] + (lid,)
                got = self._sid.get(st)
                if got is None:
                    got = self._sid[st] = len(self.styles)
                    self.styles.append(st)
                cache[sid] = got
            return got
        return m


def _collect(pane, a, b):
    """``[(line, glyphs, style ids, mapper key)]`` for lines ``a .. b-1``
    that exist, and the per-source tables."""
    vt = pane.vt
    out = []
    sources = []
    hf = vt.history_first
    if pane.spill is not None and a < hf:
        for first, rows, styles, links in pane.spill.decoded(a, min(b, hf)):
            k = len(sources)
            sources.append((styles, links))
            lo = max(a, first)
            hi = min(b, hf, first + len(rows))
            for line in range(lo, hi):
                r = rows[line - first]
                row = _vt.expand_row(r[0], r[1], 0)
                out.append((line, row[0], row[1], k))
    lo = max(a, hf)
    if lo < b:
        k = len(sources)
        sources.append((vt.styles, vt.links))     # read after history_rows interned
        first, rows = vt.lines(lo, b - lo)
        for i, row in enumerate(rows):
            out.append((first + i, row[0], row[1], k))
        sources[k] = (vt.styles, vt.links)
    return out, sources


def page(pane, first, count):
    """``(oldest, keyframe bytes)`` for lines ``first .. first+count-1``
    (what of them exists). Raises OutOfRange when none does."""
    old = oldest(pane)
    end = lines_end(pane)
    a = max(first, old)
    b = min(first + count, end)
    if a >= b:
        raise OutOfRange("lines %d-%d are not held (%d-%d are)" % (first, first + count - 1, old, end - 1))
    got, sources = _collect(pane, a, b)
    if not got:
        raise OutOfRange("lines %d-%d are not held" % (first, first + count - 1))
    cols = min(cellcodec.MAX_COLS, max(len(g) for _l, g, _s, _k in got) or 1)
    top = got[0][0]
    height = got[-1][0] - top + 1
    if cols * height > cellcodec.MAX_CELLS:
        height = cellcodec.MAX_CELLS // cols
        got = [x for x in got if x[0] - top < height]
    t = _Tables()
    maps = [t.mapper(st, ln) for st, ln in sources]
    rows = []
    for line, glyphs, sids, k in got:
        n = len(glyphs)
        if n > cols:
            glyphs = glyphs[:cols]
            sids = sids[:cols]
        ids = array(TC, map(maps[k], sids)) if any(sids) else array(TC, bytes(4 * len(sids)))
        if n < cols:
            glyphs = glyphs + [" "] * (cols - n)
            ids.extend(array(TC, bytes(4 * (cols - n))))
        rows.append((line - top, [glyphs, ids, 0]))
    frame = cellcodec.encode_frame(rows, top=top, full=True, size=(cols, height),
                                   styles=t.styles[1:], links=t.links[1:])
    return old, frame


def _texts(pane, a, b):
    """``(first line, [plain text, ...])`` pieces covering lines ``a .. b-1``
    in order: disk blocks, the emulator's history, the main screen."""
    vt = pane.vt
    hf = vt.history_first
    if pane.spill is not None and a < hf:
        for first, rows, _st, _ln in pane.spill.decoded(a, min(b, hf)):
            yield first, [_vt.plain_text(r[0]) for r in rows]
    if a < vt.top and b > hf:
        for first, texts in vt.history_chunks():
            if first >= b:
                break
            if first + len(texts) <= a:
                continue
            yield first, texts
    if b > vt.top:
        first, rows = vt.lines(vt.top, vt.rows)
        yield first, ["".join(r[0][:vt.cols]).rstrip(" ") for r in rows]


def _cells(text):
    return len(text) if text.isascii() else _screen.display_width(text)


def compile_pattern(pattern, flags):
    rf = re.M
    if flags & proto.SB_ICASE:
        rf |= re.I
    try:
        return re.compile(pattern if flags & proto.SB_REGEX else re.escape(pattern), rf)
    except (re.error, OverflowError, RecursionError) as e:
        raise BadPattern("bad pattern: %s" % e)


def search(panes, rx, start, flags, max_hits):
    """Hits of ``rx`` in the panes' lines from ``start`` forward (or back
    with SB_BACKWARD), at most ``max_hits``; ``next`` is where a further
    search continues (None: nothing is left)."""
    backward = bool(flags & proto.SB_BACKWARD)
    hits = []
    nxt = None
    for pane in panes:
        old = oldest(pane)
        end = lines_end(pane)
        if backward:
            a, b = old, min(start + 1, end)
        else:
            a, b = max(start, old), end
        if a >= b:
            continue
        room = max_hits - len(hits)
        # backward: only the newest room + 1 hits up to start are kept
        found = collections.deque(maxlen=room + 1) if backward else []
        for first, texts in _texts(pane, a, b):
            if not texts:
                continue
            blob = "\n".join(texts)
            starts = None
            for m in rx.finditer(blob):
                if starts is None:
                    starts = [0]
                    pos = 0
                    for t in texts[:-1]:
                        pos += len(t) + 1
                        starts.append(pos)
                i = bisect_right(starts, m.start()) - 1
                line = first + i
                if line < a or line >= b:
                    continue
                ls = starts[i]
                text = texts[i]
                x = _cells(text[:m.start() - ls])
                w = _cells(text[m.start() - ls:m.end() - ls])
                found.append([pane.id, line, x, w])
                if not backward and len(hits) + len(found) >= max_hits:
                    break
            if not backward and len(hits) + len(found) >= max_hits:
                break
        if backward:
            found = list(found)
            found.reverse()                         # newest first
        if len(found) > room:
            found = found[:room]
            last = found[-1][1]
            nxt = last - 1 if backward else last + 1
        elif not backward and len(hits) + len(found) >= max_hits and found:
            nxt = found[-1][1] + 1
        hits.extend(found)
        if len(hits) >= max_hits:
            break
    if len(panes) > 1:
        nxt = None
    if nxt is not None and backward and nxt < 0:
        nxt = None
    return {"hits": hits, "next": nxt}


def marks(pane, first, count):
    """OSC 133 marks with a line in ``first .. first+count-1``:
    ``[[line, kind, exit status or None], ...]``."""
    out = []
    for m in pane.vt.marks:
        line, kind = m[0], m[1]
        if first <= line < first + count:
            arg = m[2] if len(m) > 2 else None
            status = None
            if kind == "D" and arg not in (None, ""):
                try:
                    status = int(str(arg).split(";")[0])
                except ValueError:
                    status = None
            out.append([line, kind, status])
    return out


# ---- copy-range -------------------------------------------------------------------

def _spill_wrapped(pane, line):
    for first, rows, _st, _ln, wraps in pane.spill.decoded(line, line + 1, wraps=True):
        if first <= line < first + len(rows):
            return bool(wraps.get(line - first, 0))
    return False


def _wrapped(pane, line):
    """True when ``line`` continues on the next row (soft wrap)."""
    vt = pane.vt
    if line >= vt.top and vt.modes.alt_screen:
        return vt.row_wrapped(line - vt.top, screen=True)
    if line >= vt.history_first:
        return vt.row_wrapped(line)
    if pane.spill is not None:
        return _spill_wrapped(pane, line)
    return False


def _spill_text(pane, a, c0, b, c1):
    """``vt.text_range`` over lines ``a .. b`` on disk: ``(text, last row
    wrapped)``."""
    row_text, sep = _vt.row_text, _vt.SEP
    out = []
    last = 0
    for first, rows, _st, _ln, wraps in pane.spill.decoded(a, b + 1, wraps=True):
        for line in range(max(a, first), min(b + 1, first + len(rows))):
            t = rows[line - first][0]
            w = wraps.get(line - first, 0)
            if line == a or line == b:
                t = row_text(t, w, c0 if line == a else 0, c1 if line == b else None)
            elif w or t[:1] == sep:
                t = row_text(t, w)
            out.append(t)
            if not w and line < b:
                out.append("\n")
            last = w
    return "".join(out), bool(last)


def text_range(pane, line0, col0, line1, col1=None, lines=False, cap=COPY_MAX):
    """The text from column ``col0`` of line ``line0`` up to, not including,
    column ``col1`` of line ``line1`` (None: the end of that row), over the
    whole history (disk, memory) and the screen, as ``Vt.text_range`` gives
    it: rows of one soft-wrapped line joined, a wide glyph taken whole,
    trailing blanks of every line dropped. With ``lines`` the range grows
    to whole logical lines (the first row of ``line0``'s line to the last
    row of ``line1``'s). Raises ``TooLarge`` past ``cap`` UTF-8 bytes.
    On the alternate screen the lines from ``top`` on are its rows."""
    vt = pane.vt
    old, end = oldest(pane), lines_end(pane)
    if lines:
        k = 0
        while line0 > old and k < _EXTEND and _wrapped(pane, line0 - 1):
            line0 -= 1
            k += 1
        k = 0
        while line1 < end - 1 and k < _EXTEND and _wrapped(pane, line1):
            line1 += 1
            k += 1
        col0, col1 = 0, None
    if line0 < old:
        line0, col0 = old, 0
    if line1 >= end:
        line1, col1 = end - 1, None
    col0 = max(0, col0)
    if col1 is not None and col1 < 0:
        col1 = 0
    if line1 < line0 or (line1 == line0 and col1 is not None and col1 <= col0):
        return ""
    hf, top = vt.history_first, vt.top
    alt = bool(vt.modes.alt_screen)
    full = _vt.MAX_COLS
    parts = []
    size = 0
    a = line0
    while a <= line1:
        if a < hf:
            lim = hf - 1
        elif alt:
            lim = top - 1 if a < top else end - 1
        else:
            lim = line1
        b = min(line1, a + _COPY_CHUNK - 1, lim)
        c0 = col0 if a == line0 else 0
        c1 = col1 if b == line1 else None
        if a < hf:
            text, wrapped = _spill_text(pane, a, c0, b, c1)
        elif alt and a >= top:
            text = vt.text_range(a - top, c0, b - top, full if c1 is None else c1, screen=True)
            wrapped = vt.row_wrapped(b - top, screen=True)
        else:
            text = vt.text_range(a, c0, b, full if c1 is None else c1)
            wrapped = vt.row_wrapped(b)
        parts.append(text)
        size += len(text)
        if b < line1 and not wrapped:
            parts.append("\n")
            size += 1
        if size > cap:
            raise TooLarge("the range is larger than %d KiB" % (cap >> 10))
        a = b + 1
    text = "\n".join([s.rstrip(" ") for s in "".join(parts).split("\n")])
    n = len(text.encode("utf-8", "surrogatepass"))
    if n > cap:
        raise TooLarge("the range is %d KiB, more than %d KiB" % (n >> 10, cap >> 10))
    return text
