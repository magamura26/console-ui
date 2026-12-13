"""
cellcodec: one compact encoding for cell rows (conmux plan, group U4).

The same bytes serve the protocol's pane diffs (PANE_ROWS), keyframes, the
DIFF and KEYFRAME records of a recording and the flight-recorder ring. The
format is specified byte for byte in ``docs/cellcodec.md``; this module is
the reference implementation. Standard library only: the server imports it
without loading the UI, and the codec never measures text (glyph lists are
taken as given; a wide glyph is "a glyph followed by ``""``").

Shapes (the plan's data contract)::

    colour  int: 0 default, COLOR_INDEX | n (0-255), COLOR_RGB | 0xRRGGBB
    style   (fg, bg, attrs, ul, link); id 0 is DEFAULT_STYLE
    row     [glyphs, styles, gen]: list of str per column, array('I') of
            style ids of the same length, int generation

Encoding::

    data = encode_frame([(y, row), (y, row, x0, x1), ...], epoch=e, gen=g,
                        top=t, ack=seq, cursor=(x, y, visible, shape),
                        styles=table[mark:], style_base=mark,
                        links=urls[lmark:], link_base=lmark)
    key = encode_frame(all_rows, full=True, size=(cols, height), ...,
                       styles=table[1:], links=urls[1:])

Decoding::

    m = Mirror()
    ys = m.apply(data)          # rows written; m.rows, m.styles, m.links,
                                # m.cursor, m.top, m.shift ... updated
    table = screen_table(m.styles, palette)       # once per new style
    ch, fg, bg, at = expand_row(glyphs, ids, table)

Every malformed input raises ``CodecError`` (a ``ValueError``); the mirror
is then void (``valid`` False) until the next keyframe.
"""
import itertools
import operator
import re
import sys
from array import array

__all__ = [
    "CODEC_VERSION", "CodecError", "Mirror", "decode", "encode_frame",
    "encode_varint", "decode_varint",
    "COLOR_DEFAULT", "COLOR_INDEX", "COLOR_RGB", "COLOR_TAG", "COLOR_MAX",
    "color_index", "color_rgb",
    "BOLD", "UNDERLINE", "ITALIC", "REVERSE", "DIM", "BLINK", "STRIKE",
    "HIDDEN", "UNDERLINE2", "UNDERCURL", "OVERLINE", "SCREEN_ATTRS", "ATTRS_MAX",
    "DEFAULT_STYLE", "FLAG_FULL", "FLAG_CURSOR", "SHAPE_MAX",
    "MAX_COLS", "MAX_HEIGHT", "MAX_CELLS", "MAX_STYLES", "MAX_LINKS", "MAX_URL",
    "blank_row", "xterm_palette", "color_hex", "screen_attrs", "screen_table",
    "expand_row",
]

#: Format version; negotiated outside the frame (HELLO, the .cmrec header).
CODEC_VERSION = 1

# ---- colours (data contract) -------------------------------------------------
COLOR_DEFAULT = 0
COLOR_INDEX = 0x01000000
COLOR_RGB = 0x02000000
COLOR_TAG = 0xFF000000
#: Largest valid colour value.
COLOR_MAX = 0x02FFFFFF

# ---- attributes (data contract); bits 0-6 are console_ui's -------------------
BOLD = 1
UNDERLINE = 2
ITALIC = 4
REVERSE = 8
DIM = 16
BLINK = 32
STRIKE = 64
HIDDEN = 0x80
UNDERLINE2 = 0x100
UNDERCURL = 0x200
OVERLINE = 0x400
#: The bits console_ui's Screen knows.
SCREEN_ATTRS = 0x7F
ATTRS_MAX = 0xFFFF

DEFAULT_STYLE = (0, 0, 0, 0, 0)

# ---- frame flags -----------------------------------------------------------------
FLAG_FULL = 0x01
FLAG_CURSOR = 0x02
_FLAGS_KNOWN = FLAG_FULL | FLAG_CURSOR
#: Largest DECSCUSR shape.
SHAPE_MAX = 6

# ---- decoder limits ----------------------------------------------------------------
MAX_COLS = 4096
MAX_HEIGHT = 4096
MAX_CELLS = 1 << 20
MAX_STYLES = 1 << 20
MAX_LINKS = 1 << 16
MAX_URL = 8192
_U64_MAX = (1 << 64) - 1
_U32_MAX = 0xFFFFFFFF


class CodecError(ValueError):
    """Malformed, truncated or out-of-limit input (or unencodable rows)."""


def color_index(n):
    """Palette colour ``n`` (0-255)."""
    return COLOR_INDEX | (n & 0xFF)


def color_rgb(r, g, b):
    """Truecolour ``(r, g, b)``."""
    return COLOR_RGB | ((r & 0xFF) << 16) | ((g & 0xFF) << 8) | (b & 0xFF)


# ---- columns ---------------------------------------------------------------------
_U32 = "I" if array("I").itemsize == 4 else "L"
if array(_U32).itemsize != 4 or array("H").itemsize != 2:  # pragma: no cover
    raise ImportError("cellcodec needs 2- and 4-byte array types")
_SWAP = sys.byteorder == "big"
#: width code -> bytes per value, array typecode
_CODE_W = (0, 1, 2, 4)
_CODE_TC = (None, "B", "H", _U32)


def _code(m):
    """The width code of a column whose largest value is ``m``."""
    if m == 0:
        return 0
    if m < 0x100:
        return 1
    if m < 0x10000:
        return 2
    if m <= _U32_MAX:
        return 3
    raise CodecError("value %d does not fit 32 bits" % m)


def _put_col(out, code, values):
    if code:
        a = array(_CODE_TC[code], values)
        if _SWAP:  # pragma: no cover
            a.byteswap()
        out += a


def _put_uv(out, n):
    if n < 0x80:
        out.append(n)               # ValueError on a negative number
        return
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def encode_varint(n):
    """``n`` (0 to 2**64-1) as an unsigned LEB128 varint."""
    if not 0 <= n <= _U64_MAX:
        raise CodecError("varint out of range: %r" % (n,))
    out = bytearray()
    _put_uv(out, n)
    return bytes(out)


def _uv(mv, p):
    """Read a varint at ``p``; ``(value, next p)``. Ten bytes at most,
    minimal form, value below 2**64."""
    b = mv[p]
    if b < 0x80:
        return b, p + 1
    v = b & 0x7F
    shift = 7
    p += 1
    while True:
        b = mv[p]
        p += 1
        v |= (b & 0x7F) << shift
        if b < 0x80:
            break
        shift += 7
        if shift > 63:
            raise CodecError("varint longer than 10 bytes")
    if b == 0:
        raise CodecError("varint not in minimal form")
    if v > _U64_MAX:
        raise CodecError("varint past 2**64")
    return v, p


def decode_varint(data, pos=0):
    """``(value, next pos)`` of the varint at ``pos`` of ``data``."""
    try:
        return _uv(memoryview(data), pos)
    except IndexError:
        raise CodecError("truncated varint") from None


# ---- encoding --------------------------------------------------------------------
_NOT1 = re.compile(b"[^\x01]")
_ne = operator.ne
_sub = operator.sub
_compress = itertools.compress
_repeat = itertools.repeat
_chain = itertools.chain.from_iterable


def _exceptions(g, out):
    """Write ``e`` and the ``(gap, value)`` pairs of glyph list ``g`` (every
    cell that is not one code point; a glyph followed by ``""`` is one wide
    exception that covers both cells)."""
    lens = list(map(len, g))
    try:
        lb = bytes(lens)
    except ValueError:
        lb = bytes(map(min, lens, _repeat(255)))
    ents = []                       # [cell index, value]
    for mt in _NOT1.finditer(lb):
        i = mt.start()
        n = lb[i]
        if n == 255:
            n = lens[i]
        if n == 0 and i > 0:
            if ents and ents[-1][0] == i - 1:
                pv = ents[-1][1]
                if pv >= 4 and not pv & 1:      # a cluster before: now wide
                    ents[-1][1] = pv | 1
                    continue
            elif lens[i - 1] == 1:              # one code point before: wide
                ents.append([i - 1, 3])
                continue
        ents.append([i, n << 1])                # lone "" or a cluster
    _put_uv(out, len(ents))
    nxt = 0
    for i, v in ents:
        _put_uv(out, i - nxt)
        _put_uv(out, v)
        nxt = i + 1 + (v & 1)


def _put_row(out, y, glyphs, styles, x0, x1):
    n = x1 - x0
    if y < 0x80 and x0 < 0x80 and n < 0x80:
        out += bytes((y, x0, n))
    else:
        _put_uv(out, y)
        _put_uv(out, x0)
        _put_uv(out, n)
    # runs: (style id, cells) columns
    s = styles[x0:x1]
    first = s[0]
    if s.count(first) == n:
        if first == 0:
            out += b"\x01\x00"
        else:
            c = _code(first)
            out.append(1)
            out.append(c)
            _put_col(out, c, (first,))
    else:
        starts = [0]
        starts += _compress(range(1, n), map(_ne, s[1:], s[:-1]))
        if len(starts) == n:            # a style per cell: no length column
            sids = s
            lens = ()
            lc = 0
        else:
            sids = list(map(s.__getitem__, starts))
            starts.append(n)
            lens = list(map(_sub, starts[1:], starts))
            lc = _code(max(lens))
        sc = _code(max(sids))
        _put_uv(out, len(sids))
        out.append(sc | lc << 2)
        _put_col(out, sc, sids)
        _put_col(out, lc, lens)
    # text: trailing blanks, exceptions, UTF-8
    g = glyphs[x0:x1]
    full = "".join(g)
    text = full.rstrip(" ")
    t = len(full) - len(text)
    if t and (t > n or g[n - t:].count(" ") != t):
        i = n
        while i and g[i - 1] == " ":
            i -= 1
        t = n - i
        text = "".join(g[:i])
    m = n - t
    _put_uv(out, t)
    if len(text) == m and "" not in g:
        out.append(0)
    else:
        _exceptions(g[:m] if t else g, out)
    try:
        b = text.encode("utf-8")
    except UnicodeEncodeError as e:
        raise CodecError("glyph not encodable as UTF-8: %s" % e) from None
    _put_uv(out, len(b))
    out += b


def encode_frame(rows=(), epoch=0, gen=0, top=0, ack=0, full=False, size=None,
                 cursor=None, styles=(), style_base=1, links=(), link_base=1):
    """One frame as ``bytes`` (``docs/cellcodec.md``).

    ``rows``     ``(y, row)`` or ``(y, row, x0, x1)`` items; ``row`` is
                 ``[glyphs, styles, gen]``; ``y`` counts from the frame's
                 ``top``; ``x0``/``x1`` the changed span (x1 exclusive)
    ``full``     a keyframe: needs ``size = (cols, height)``, sends every row
                 given whole (``x0 = 0``, ``n = cols``); the caller passes all
                 rows and the whole tables (``styles = table[1:]``,
                 ``links = urls[1:]``, bases 1)
    ``size``     ``(cols, height)``; in a diff it only clamps the spans
    ``cursor``   ``(x, y, visible, shape)`` or None (not sent: unchanged)
    ``styles``   style tuples for ids ``style_base`` upward (the receiver's
                 mark); ``links`` URLs for ids ``link_base`` upward
    """
    out = bytearray()
    try:
        out.append((FLAG_FULL if full else 0) | (FLAG_CURSOR if cursor is not None else 0))
        for v in (epoch, gen, top, ack):
            if not 0 <= v <= _U64_MAX:
                raise CodecError("header field out of range: %r" % (v,))
            _put_uv(out, v)
        cols = height = None
        if size is not None:
            cols, height = size
        if full:
            if size is None:
                raise CodecError("a keyframe needs size=(cols, height)")
            if not (0 < cols <= MAX_COLS and 0 < height <= MAX_HEIGHT
                    and cols * height <= MAX_CELLS):
                raise CodecError("size out of limits: %r" % (size,))
            _put_uv(out, cols)
            _put_uv(out, height)
            if style_base != 1 or link_base != 1:
                raise CodecError("a keyframe sends the tables from id 1")
        if cursor is not None:
            cx, cy, vis, shape = cursor
            if not 0 <= shape <= SHAPE_MAX:
                raise CodecError("cursor shape %r" % (shape,))
            _put_uv(out, cx)
            _put_uv(out, cy)
            out.append((1 if vis else 0) | shape << 1)
        # links
        _put_uv(out, len(links))
        if links:
            _put_uv(out, link_base)
            for url in links:
                b = url.encode("utf-8")
                _put_uv(out, len(b))
                out += b
        # styles
        k = len(styles)
        _put_uv(out, k)
        if k:
            _put_uv(out, style_base)
            colv = list(zip(*styles))
            if len(colv) != 5:
                raise CodecError("a style is (fg, bg, attrs, ul, link)")
            codes = [_code(max(c)) for c in colv]
            w = codes[0] | codes[1] << 2 | codes[2] << 4 | codes[3] << 6 | codes[4] << 8
            out.append(w & 0xFF)
            out.append(w >> 8)
            for c, values in zip(codes, colv):
                _put_col(out, c, values)
        # rows
        items = []
        for item in rows:
            if len(item) == 2:
                y, row = item
                x0, x1 = 0, len(row[0])
            else:
                y, row, x0, x1 = item
            if full:
                if len(row[0]) < cols or len(row[1]) < cols:
                    raise CodecError("row %d shorter than the pane" % y)
                x0, x1 = 0, cols
            else:
                x1 = min(x1, len(row[0]), len(row[1]))
                if cols is not None and x1 > cols:
                    x1 = cols
                if x0 < 0:
                    x0 = 0
                if x0 >= x1:
                    continue
            items.append((y, row, x0, x1))
        _put_uv(out, len(items))
        for y, row, x0, x1 in items:
            _put_row(out, y, row[0], row[1], x0, x1)
    except CodecError:
        raise
    except (ValueError, OverflowError, TypeError) as e:
        raise CodecError("cannot encode: %s" % e) from None
    return bytes(out)


# ---- decoding --------------------------------------------------------------------
def blank_row(cols, gen=0):
    """A new blank row: ``[[" "] * cols, array('I') of zeros, gen]``."""
    return [[" "] * cols, array(_U32, bytes(4 * cols)), gen]


def _col(mv, p, code, k):
    """Column of ``k`` values with width ``code`` at ``p``; ``(array, p)``."""
    nb = k * _CODE_W[code]
    if p + nb > len(mv):
        raise CodecError("column past the end")
    a = array(_CODE_TC[code])
    a.frombytes(mv[p:p + nb])
    if _SWAP:  # pragma: no cover
        a.byteswap()
    return a, p + nb


def _check_colours(c):
    if c and max(c) > COLOR_MAX:
        raise CodecError("colour past 0x02FFFFFF")
    if c and min(filter(None, c), default=COLOR_INDEX) < COLOR_INDEX:
        raise CodecError("colour without a tag")


class Mirror(object):
    """The receiver's copy of a pane, built from frames.

    ``rows``    list of ``[glyphs, styles, gen]`` (``height`` rows of ``cols``)
    ``styles``  style table (id -> tuple), ``links`` link table (id -> URL)
    ``epoch``, ``gen``, ``top``, ``ack``  from the last frame's header
    ``cursor``  ``(x, y, visible, shape)``
    ``shift``   lines the last frame moved the rows up (``top`` advance)
    ``full``    the last frame was a keyframe
    ``valid``   False until a keyframe and after any rejected frame
    """

    def __init__(self):
        self.rows = []
        self.cols = 0
        self.height = 0
        self.epoch = self.gen = self.top = self.ack = 0
        self.styles = [DEFAULT_STYLE]
        self.links = [""]
        self.cursor = (0, 0, True, 0)
        self.shift = 0
        self.full = False
        self.valid = False

    def apply(self, data):
        """Decode one frame into the mirror; the list of the ``y`` written
        (every row for a keyframe). CodecError on anything malformed (the
        mirror is then void)."""
        mv = memoryview(data)
        if mv.ndim != 1 or mv.format != "B":
            mv = mv.cast("B")
        try:
            return self._apply(mv)
        except CodecError:
            self.valid = False
            raise
        except IndexError:
            self.valid = False
            raise CodecError("truncated frame") from None
        except (ValueError, OverflowError, MemoryError) as e:
            self.valid = False
            raise CodecError("malformed frame: %s" % e) from None

    def _apply(self, mv):
        end = len(mv)
        uv = _uv
        flags = mv[0]
        p = 1
        if flags & ~_FLAGS_KNOWN:
            raise CodecError("unknown flags 0x%02x" % flags)
        full = flags & FLAG_FULL
        epoch, p = uv(mv, p)
        gen, p = uv(mv, p)
        top, p = uv(mv, p)
        ack, p = uv(mv, p)
        if full:
            cols, p = uv(mv, p)
            height, p = uv(mv, p)
            if not (0 < cols <= MAX_COLS and 0 < height <= MAX_HEIGHT
                    and cols * height <= MAX_CELLS):
                raise CodecError("size %dx%d out of limits" % (cols, height))
        else:
            if not self.valid:
                raise CodecError("a diff needs a keyframe first")
            if epoch != self.epoch:
                raise CodecError("diff of epoch %d on a mirror of epoch %d" % (epoch, self.epoch))
            if gen < self.gen or top < self.top:
                raise CodecError("generation or top went back")
            cols, height = self.cols, self.height
        cursor = self.cursor
        if flags & FLAG_CURSOR:
            cx, p = uv(mv, p)
            cy, p = uv(mv, p)
            st = mv[p]
            p += 1
            if cx > cols or cy >= height or st >> 4 or (st >> 1) > SHAPE_MAX:
                raise CodecError("cursor out of range")
            cursor = (cx, cy, bool(st & 1), st >> 1)
        # links
        links = [""] if full else self.links
        k, p = uv(mv, p)
        if k:
            base, p = uv(mv, p)
            if base != len(links):
                raise CodecError("link base %d, receiver has %d" % (base, len(links)))
            if len(links) + k > MAX_LINKS or k > end - p:
                raise CodecError("too many links")
            for _ in range(k):
                n, p = uv(mv, p)
                if n > MAX_URL or p + n > end:
                    raise CodecError("link URL too long or truncated")
                links.append(str(mv[p:p + n], "utf-8"))
                p += n
        # styles
        styles = [DEFAULT_STYLE] if full else self.styles
        k, p = uv(mv, p)
        if k:
            base, p = uv(mv, p)
            if base != len(styles):
                raise CodecError("style base %d, receiver has %d" % (base, len(styles)))
            if len(styles) + k > MAX_STYLES:
                raise CodecError("style table past %d" % MAX_STYLES)
            w = mv[p] | mv[p + 1] << 8
            p += 2
            if w >> 10:
                raise CodecError("bad style column widths")
            colv = []
            for f in range(5):
                code = (w >> (2 * f)) & 3
                if code:
                    a, p = _col(mv, p, code, k)
                    colv.append(a)
                else:
                    colv.append(None)
            fg, bg, at, ul, ln = colv
            _check_colours(fg)
            _check_colours(bg)
            _check_colours(ul)
            if at is not None and max(at) > ATTRS_MAX:
                raise CodecError("attributes past 16 bits")
            if ln is not None and max(ln) >= len(links):
                raise CodecError("style names an undefined link")
            # each missing column gets its own repeat (zip pulls once per column)
            styles.extend(zip(*[_repeat(0, k) if c is None else c for c in colv]))
        nst = len(styles)
        # rows
        if full:
            reuse = cols == self.cols and height == self.height and len(self.rows) == height
            if reuse:
                rows = self.rows
            else:
                rows = [blank_row(cols, gen) for _ in range(height)]
            seen = bytearray(height)
            shift = 0
        else:
            rows = self.rows
            shift = top - self.top
            if shift:
                if shift >= height:
                    rows[:] = [blank_row(cols, gen) for _ in range(height)]
                else:
                    del rows[:shift]
                    rows.extend([blank_row(cols, gen) for _ in range(shift)])
        nrows, p = uv(mv, p)
        if nrows * 7 > end - p:
            raise CodecError("row count past the end")
        written = []
        U32 = _U32
        zeros = array(U32, bytes(4 * cols))
        for _ in range(nrows):
            y = mv[p]
            if y < 0x80:
                p += 1
            else:
                y, p = uv(mv, p)
            x0 = mv[p]
            if x0 < 0x80:
                p += 1
            else:
                x0, p = uv(mv, p)
            n = mv[p]
            if n < 0x80:
                p += 1
            else:
                n, p = uv(mv, p)
            if y >= height or n == 0 or x0 + n > cols:
                raise CodecError("row outside the mirror")
            if full:
                if x0 or n != cols or seen[y]:
                    raise CodecError("keyframe row not whole or repeated")
                seen[y] = 1
            # runs
            k = mv[p]
            if k < 0x80:
                p += 1
            else:
                k, p = uv(mv, p)
            wb = mv[p]
            p += 1
            sc = wb & 3
            lc = (wb >> 2) & 3
            if (k == 0 or k > n or wb >> 4 or (k == 1 and lc)
                    or (lc == 0 and k != 1 and k != n)):
                raise CodecError("bad run header")
            if k == 1:
                if sc:
                    sids, p = _col(mv, p, sc, 1)
                    sid = sids[0]
                    if sid >= nst:
                        raise CodecError("undefined style id %d" % sid)
                    sarr = array(U32, sids) * n
                else:
                    sarr = zeros[:n]
            else:
                if sc:
                    sids, p = _col(mv, p, sc, k)
                    if max(sids) >= nst:
                        raise CodecError("undefined style id %d" % max(sids))
                else:
                    sids = _repeat(0, k)
                if lc == 0:                     # a style per cell (k == n)
                    sarr = array(U32, sids)
                else:
                    lens, p = _col(mv, p, lc, k)
                    if sum(lens) != n or not all(lens):
                        raise CodecError("run lengths do not add up")
                    sarr = array(U32, _chain(map(_repeat, sids, lens)))
            # text
            t = mv[p]
            if t < 0x80:
                p += 1
            else:
                t, p = uv(mv, p)
            e = mv[p]
            if e < 0x80:
                p += 1
            else:
                e, p = uv(mv, p)
            if t > n or e > n - t:
                raise CodecError("bad text header")
            m = n - t
            if e:
                exc = []
                nxt = 0
                for _ in range(e):
                    gap, p = uv(mv, p)
                    v, p = uv(mv, p)
                    if v == 1 or v == 2:
                        raise CodecError("exception value %d not canonical" % v)
                    i = nxt + gap
                    nxt = i + 1 + (v & 1)
                    if nxt > m:
                        raise CodecError("exception past the row")
                    exc.append((gap, v))
            ln = mv[p]
            if ln < 0x80:
                p += 1
            else:
                ln, p = uv(mv, p)
            if p + ln > end:
                raise CodecError("text past the end")
            s = str(mv[p:p + ln], "utf-8")
            p += ln
            if e:
                out = []
                pos = 0
                cell = 0
                for gap, v in exc:
                    out.extend(s[pos:pos + gap])
                    pos += gap
                    c = v >> 1
                    out.append(s[pos:pos + c])
                    pos += c
                    if v & 1:
                        out.append("")
                        cell += gap + 2
                    else:
                        cell += gap + 1
                if pos > len(s) or len(s) - pos != m - cell:
                    raise CodecError("text does not fill the cells")
                out.extend(s[pos:])
                s = out
            elif len(s) != m:
                raise CodecError("text does not fill the cells")
            row = rows[y]
            g = row[0]
            if t:
                g[x0:x0 + m] = s
                g[x0 + m:x0 + n] = [" "] * t
            else:
                g[x0:x0 + n] = s
            row[1][x0:x0 + n] = sarr
            row[2] = gen
            written.append(y)
        if p != end:
            raise CodecError("%d bytes after the last row" % (end - p))
        if full:
            for y in range(height):
                if reuse and not seen[y]:
                    row = rows[y]
                    row[0][:] = [" "] * cols
                    row[1][:] = array(U32, bytes(4 * cols))
                    row[2] = gen
            written = list(range(height))
            self.rows = rows
            self.cols, self.height = cols, height
            self.styles = styles
            self.links = links
        self.epoch, self.gen, self.top, self.ack = epoch, gen, top, ack
        self.cursor = cursor
        self.shift = shift
        self.full = bool(full)
        self.valid = True
        return written


def decode(data, mirror=None):
    """Apply frame ``data`` to ``mirror`` (a new ``Mirror`` when None);
    returns the mirror."""
    if mirror is None:
        mirror = Mirror()
    mirror.apply(data)
    return mirror


# ---- Screen vocabulary -----------------------------------------------------------
_CUBE = (0, 95, 135, 175, 215, 255)
_ANSI16 = (
    (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
    (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
)


def xterm_palette():
    """A new list of the 256 xterm default colours as ``"#rrggbb"`` (the
    client replaces the first 16 with its theme's)."""
    out = []
    for n in range(256):
        if n < 16:
            r, g, b = _ANSI16[n]
        elif n < 232:
            i = n - 16
            r, g, b = _CUBE[i // 36], _CUBE[(i // 6) % 6], _CUBE[i % 6]
        else:
            r = g = b = 8 + 10 * (n - 232)
        out.append("#%02x%02x%02x" % (r, g, b))
    return out


_XTERM = tuple(xterm_palette())


def color_hex(c, palette=None, default=None):
    """Colour int ``c`` in Screen vocabulary: ``"#rrggbb"`` for RGB, the
    palette's entry for an index (low 8 bits), ``default`` for the default."""
    tag = c >> 24
    if tag == 2:
        return "#%06x" % (c & 0xFFFFFF)
    if tag == 1:
        return (_XTERM if palette is None else palette)[c & 0xFF]
    return default


def screen_attrs(a):
    """Attribute int onto console_ui's 7 bits (double and curly underline
    become UNDERLINE; hidden, overline and the rest are dropped)."""
    return (a & SCREEN_ATTRS) | (UNDERLINE if a & (UNDERLINE2 | UNDERCURL) else 0)


def screen_table(styles, palette=None, default_fg=None, default_bg=None, table=None):
    """Extend ``table`` (``(fgs, bgs, ats)``: three lists indexed by style
    id; a new one when None) to cover every style of ``styles`` and return
    it. Colours through ``color_hex`` with ``palette`` (256 entries, xterm
    defaults when None); a hidden style gets ``fg = bg``. Rebuild it (pass
    None) on a keyframe or a palette change."""
    if table is None:
        table = ([], [], [])
    fgs, bgs, ats = table
    pal = _XTERM if palette is None else palette
    for st in styles[len(fgs):]:
        fg, bg, a = st[0], st[1], st[2]
        b = color_hex(bg, pal, default_bg)
        fgs.append(b if a & HIDDEN else color_hex(fg, pal, default_fg))
        bgs.append(b)
        ats.append((a & SCREEN_ATTRS) | (UNDERLINE if a & (UNDERLINE2 | UNDERCURL) else 0))
    return table


def expand_row(glyphs, ids, table):
    """``(ch, fg, bg, at)`` lists of a row (``glyphs``, style ``ids``)
    through ``table`` from ``screen_table``; new lists, mapped in C. The
    caller caches them per row generation."""
    fgs, bgs, ats = table
    return (list(glyphs), list(map(fgs.__getitem__, ids)),
            list(map(bgs.__getitem__, ids)), list(map(ats.__getitem__, ids)))
