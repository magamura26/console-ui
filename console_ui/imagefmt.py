"""
imagefmt.py — reading pictures with the standard library only.

``load()`` turns a file, a ``bytes`` object or a ``Bitmap`` into a
``Bitmap``: ``w`` x ``h`` pixels of 8-bit RGBA. Decoders:

==========  ==========================================================
PNG         colour types 0, 2, 3, 4, 6; bit depths 1 to 16 (16-bit
            samples keep their high byte); palette, ``tRNS``; all five
            filters; interlaced (Adam7) or not.
GIF         87a and 89a, every frame (``load_frames``): local colour
            tables, transparency, disposal, interlace.
JPEG        baseline (and extended sequential) Huffman, 8 bit, greyscale
            or YCbCr, any whole-number sampling, restart markers. Not
            progressive, not CMYK, not arithmetic-coded: those are
            refused with a message that says so.
BMP         uncompressed 24- and 32-bit, either row order.
PNM         binary PGM (``P5``) and PPM (``P6``).
SVG         only with the optional compiled module ``console_ui_svg``
            (distribution ``console-ui-svg``), else ``ImageError("SVG
            needs the module console-ui-svg")``. Not ``.svgz``.
==========  ==========================================================

An SVG has no pixels of its own. It is drawn at the size it names, or with
``size=(w, h)`` as large as goes into that box, and comes as a ``Drawing``: a
``Bitmap`` that ``at(w, h)`` draws anew at another size. Nothing the file
names is opened: no other file, no address, no font. The drawing runs in a
helper process, which starts with the first SVG and ends after five minutes
without one, or with the app (see ``_svg``). A file that breaks it is refused.

``load()`` gives the first frame of a GIF; ``load_frames()`` gives every
frame as ``(Bitmap, delay_seconds)``, each already composed on the canvas.

``encode_png()`` writes a ``Bitmap`` back out (RGBA, 8 bit). Every decoder
raises ``ImageError`` for a file it cannot use, whatever is wrong with it,
and refuses a picture of more than ``MAX_PIXELS`` pixels before it
allocates anything for it.

A file can still be slow to read, on purpose or not. ``deadline=``, a
``time.monotonic()`` value, bounds that: once it is past, the decoder
raises ``ImageError("picture takes too long to decode")``. It looks at the
clock between steps, so it may run over by one step, the longest being one
call of the compiled JPEG scan (about half a second at ``MAX_PIXELS``).

Everything here but the SVG is plain Python. Decoding a megapixel PNG takes
from a few hundredths of a second (rows filtered "none" or "up") to about
0.7 s (every row "Paeth"), a megapixel JPEG one to two seconds; scaling one to a
screenful takes about 0.05 s and is done once per target size (see
``Bitmap.scaled``). For a large picture, load it off the UI thread
(``App.run_worker``) and hand the ``Bitmap`` over.
"""
import os
import re
import struct
import time
import zlib

from . import _accel

#: The compiled accelerator or None (see _accel); its codec kernels return
#: the result, the message of an ImageError, or None/False for "do it in
#: Python".
_core = _accel.core

__all__ = ["Bitmap", "Drawing", "ImageError", "MAX_PIXELS", "MAX_FRAMES", "load", "load_frames",
           "decode", "decode_svg", "is_svg",
           "decode_png", "decode_gif", "decode_gif_frames", "decode_jpeg",
           "decode_bmp", "decode_pnm", "encode_png"]

#: Largest picture, in pixels, a decoder will accept.
MAX_PIXELS = 16_000_000
#: Most frames an animation may have. Together with the pixel budgets in
#: the GIF decoder (four times MAX_PIXELS, both for what is decoded and
#: for what is kept) this bounds the work and memory a file can ask for.
MAX_FRAMES = 4096

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


class ImageError(ValueError):
    """The data is not a picture this module can read.

    The message is printable ASCII, always: it is built partly from the
    file's own bytes (a chunk name, a path) and it gets drawn on a
    terminal, where a stray escape sequence would be executed."""

    #: Is it only that the helper process for SVG has not come up yet? Then
    #: nothing is wrong with the file, and the same call can be made again.
    starting = False

    def __init__(self, message=""):
        super().__init__("".join(c if 32 <= ord(c) < 127 else "?"
                                 for c in str(message)))


def _check_time(deadline):
    """Raise when ``deadline`` (``time.monotonic()``, or None) is past."""
    if deadline is not None and time.monotonic() >= deadline:
        raise ImageError("picture takes too long to decode")


def _bands(n, deadline, step=65536):
    """``(lo, hi)`` pieces of ``range(n)``, the clock checked before each."""
    for lo in range(0, n, step):
        _check_time(deadline)
        yield lo, min(n, lo + step)


def _check_size(w, h):
    if w <= 0 or h <= 0:
        raise ImageError("image has no pixels (%d x %d)" % (w, h))
    if w * h > MAX_PIXELS:
        raise ImageError("image too large: %d x %d is over %d pixels"
                         % (w, h, MAX_PIXELS))


class Bitmap:
    """``w`` x ``h`` pixels, four bytes each (R, G, B, A), row by row from
    the top left, in ``data``. Not premultiplied. Immutable in practice:
    every operation returns a new one."""

    __slots__ = ("w", "h", "data", "_pm")

    def __init__(self, w, h, data):
        w, h = int(w), int(h)
        if w < 0 or h < 0 or len(data) != w * h * 4:
            raise ImageError("bitmap data is %d bytes, %d x %d needs %d"
                             % (len(data), w, h, max(0, w) * max(0, h) * 4))
        self.w, self.h, self.data = w, h, bytes(data)
        self._pm = None

    @classmethod
    def solid(cls, w, h, colour):
        """A bitmap of one colour, ``(r, g, b)`` or ``(r, g, b, a)``."""
        px = bytes(colour) if len(colour) == 4 else bytes(colour) + b"\xff"
        return cls(w, h, px * (w * h))

    def pixel(self, x, y):
        """``(r, g, b, a)`` at ``(x, y)``."""
        i = (y * self.w + x) * 4
        return tuple(self.data[i:i + 4])

    def opaque(self):
        """True when no pixel is transparent at all."""
        return not self.data or min(self.data[3::4]) == 255

    def crop(self, x, y, w, h):
        """The part inside ``(x, y, w, h)``, clipped to the bitmap."""
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.w, x + w), min(self.h, y + h)
        if x1 <= x0 or y1 <= y0:
            return Bitmap(0, 0, b"")
        if (x0, y0, x1, y1) == (0, 0, self.w, self.h):
            return self
        d, sw = self.data, self.w
        return Bitmap(x1 - x0, y1 - y0,
                      b"".join(d[(yy * sw + x0) * 4:(yy * sw + x1) * 4]
                               for yy in range(y0, y1)))

    #: What of the file is not in the picture, and whether drawing it anew takes
    #: too long; only a ``Drawing`` says more than this. What keeps something it
    #: made of ``at()`` makes it anew when ``turn`` is another number.
    note, slow, turn = "", False, 0

    def at(self, w, h, *, deadline=None):
        """The bitmap to make a picture of ``w`` x ``h`` pixels from: this
        one. A ``Drawing`` has more to give."""
        return self

    def _premultiplied(self, deadline=None):
        """``data`` with colour multiplied by alpha, computed once."""
        if self._pm is None:
            d = self.data
            a = d[3::4]
            pm = bytearray(d)
            for lo, hi in _bands(len(a), deadline):
                part = d[lo * 4:hi * 4]
                for c in (0, 1, 2):
                    pm[lo * 4 + c:hi * 4:4] = bytes(
                        (v * al + 127) // 255 for v, al in zip(part[c::4], a[lo:hi]))
            self._pm = bytes(pm)
        return self._pm

    def scaled(self, tw, th, *, deadline=None):
        """This picture at ``tw`` x ``th`` pixels.

        Shrinking averages: target pixel ``i`` covers source pixels
        ``i * src // dst`` up to (not including) ``(i + 1) * src // dst``,
        at least one. Enlarging repeats pixels. The average is weighted by
        alpha, so a transparent neighbour does not darken an edge.

        Cost is about ``4 * min(tw * h, w * th)`` slice sums, not one step
        per source pixel, but it is still Python: keep the result (the
        ``Image`` widget does) rather than scaling every frame.
        ``deadline`` as for ``load``."""
        tw, th = max(0, int(tw)), max(0, int(th))
        sw, sh = self.w, self.h
        if (tw, th) == (sw, sh):
            return self
        if not tw or not th or not sw or not sh:
            return Bitmap(tw, th, bytes(tw * th * 4))
        _check_time(deadline)
        solid = self.opaque()
        if _core is not None:
            return Bitmap(tw, th, _core.scale_rgba(self.data, sw, sh, tw, th, solid))
        src = self.data if solid else self._premultiplied(deadline)
        if tw * sh <= sw * th:
            mid, nx = _squeeze_x(src, sw, sh, tw, deadline)
            sums, ny = _squeeze_y(mid, tw, sh, th, deadline)
        else:
            mid, ny = _squeeze_y(src, sw, sh, th, deadline)
            sums, nx = _squeeze_x(mid, sw, th, tw, deadline)
        out = bytearray(tw * th * 4)
        i = 0
        for y in range(th):
            if deadline is not None:
                _check_time(deadline)
            rows = ny[y]
            for x in range(tw):
                n = nx[x] * rows
                r, g, b, a = sums[i:i + 4]
                if solid:
                    half = n >> 1
                    out[i:i + 4] = ((r + half) // n, (g + half) // n,
                                    (b + half) // n, 255)
                elif a:
                    half = a >> 1
                    out[i:i + 4] = (min(255, (r * 255 + half) // a),
                                    min(255, (g * 255 + half) // a),
                                    min(255, (b * 255 + half) // a),
                                    (a + (n >> 1)) // n)
                i += 4
        return Bitmap(tw, th, out)


def _spans(src, dst):
    """Source range ``[lo, hi)`` for each of ``dst`` target cells."""
    return [(i * src // dst, max(i * src // dst + 1, (i + 1) * src // dst))
            for i in range(dst)]


def _squeeze_x(buf, w, h, tw, deadline=None):
    """Sum ``buf`` (``w`` x ``h`` pixels of 4 values) across each target
    column's span. Returns the ``tw`` x ``h`` sums and the span widths."""
    spans = _spans(w, tw)
    out = []
    add, extend = out.append, out.extend
    row = w * 4
    for y in range(h):
        if deadline is not None:
            _check_time(deadline)
        base = y * row
        for lo, hi in spans:
            a, b = base + lo * 4, base + hi * 4
            if hi - lo == 1:
                extend(buf[a:b])
            else:
                add(sum(buf[a:b:4]))
                add(sum(buf[a + 1:b:4]))
                add(sum(buf[a + 2:b:4]))
                add(sum(buf[a + 3:b:4]))
    return out, [hi - lo for lo, hi in spans]


def _squeeze_y(buf, w, h, th, deadline=None):
    """Sum ``buf`` down each target row's span. Returns the ``w`` x ``th``
    sums and the span heights."""
    spans = _spans(h, th)
    out = []
    add, extend = out.append, out.extend
    row = w * 4
    for lo, hi in spans:
        a, b = lo * row, hi * row
        if hi - lo == 1:
            extend(buf[a:b])
        else:
            for start, stop in _bands(row, deadline, 1024):
                for k in range(start, stop):
                    add(sum(buf[a + k:b:row]))
    return out, [hi - lo for lo, hi in spans]


# --------------------------------------------------------------------------- #
# PNG
# --------------------------------------------------------------------------- #
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8),
               4: (8, 16), 6: (8, 16)}


def _unpack_table(depth, scale):
    """256 entries: the samples packed in one byte, ``depth`` bits each,
    most significant first; scaled to 0..255 when ``scale``."""
    top = (1 << depth) - 1
    table = []
    for byte in range(256):
        vals = [(byte >> shift) & top for shift in range(8 - depth, -1, -depth)]
        table.append(bytes(v * 255 // top for v in vals) if scale else bytes(vals))
    return table


#: With a deadline the compiled kernel gets the rows in bands of this many
#: bytes. One call for a whole picture can take more than a second.
_BAND = 16 << 20


def _unfilter_bands(raw, h, rowbytes, bpp, deadline):
    """``_unfilter`` by the compiled kernel, band after band, or None. The
    last row of a band goes in front of the next one as an unfiltered row."""
    step = rowbytes + 1
    count = max(1, _BAND // step)
    out = bytearray()
    for y, end in _bands(h, deadline, count):
        above = b"\0" + bytes(out[-rowbytes:]) if y else b""
        r = _core.png_unfilter(above + raw[y * step:end * step], end - y + bool(y),
                               rowbytes, bpp)
        if type(r) is not bytearray:
            return None                     # Python says what is wrong, and where
        out += r[rowbytes:] if y else r
    return out


def _unfilter(raw, h, rowbytes, bpp, deadline=None):
    """Undo the per-row PNG filters. ``raw`` is ``h`` rows of one filter
    byte plus ``rowbytes``; returns the rows joined, filter bytes gone."""
    if _core is not None and deadline is not None and h * rowbytes > _BAND:
        r = _unfilter_bands(raw, h, rowbytes, bpp, deadline)
        if r is not None:
            return r
        for y, ft in enumerate(raw[:h * (rowbytes + 1):rowbytes + 1]):
            if ft > 4:
                raise ImageError("PNG row %d has filter type %d" % (y, ft))
    elif _core is not None:
        r = _core.png_unfilter(raw, h, rowbytes, bpp)
        if type(r) is bytearray:
            return r
        if r is not None:
            raise ImageError(r)
    out = bytearray(h * rowbytes)
    prev = bytes(rowbytes)
    # Masks for the "Up" filter done as one big-number addition: adding the
    # even and the odd bytes separately keeps a carry out of its neighbour.
    even = int.from_bytes(bytes([0, 255] * ((rowbytes + 1) // 2))[-rowbytes:], "big")
    odd = int.from_bytes(bytes([255, 0] * ((rowbytes + 1) // 2))[-rowbytes:], "big")
    # A row is one range, unless it is so long that the clock would wait.
    parts = [range(lo, min(rowbytes, lo + 65536)) for lo in range(bpp, rowbytes, 65536)]
    pos = 0
    for y in range(h):
        if deadline is not None and not y & 63:
            _check_time(deadline)
        ft = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + rowbytes])
        pos += 1 + rowbytes
        if ft == 0:
            pass
        elif ft == 1:
            for part in parts:
                if deadline is not None:
                    _check_time(deadline)
                for i in part:
                    line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            a, b = int.from_bytes(line, "big"), int.from_bytes(prev, "big")
            line = bytearray(((((a & even) + (b & even)) & even)
                              | (((a & odd) + (b & odd)) & odd))
                             .to_bytes(rowbytes, "big"))
        elif ft == 3:
            for i in range(min(bpp, rowbytes)):
                line[i] = (line[i] + (prev[i] >> 1)) & 255
            for part in parts:
                if deadline is not None:
                    _check_time(deadline)
                for i in part:
                    line[i] = (line[i] + ((line[i - bpp] + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(min(bpp, rowbytes)):
                line[i] = (line[i] + prev[i]) & 255
            for part in parts:
                if deadline is not None:
                    _check_time(deadline)
                for i in part:
                    a, b, c = line[i - bpp], prev[i], prev[i - bpp]
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    if pa <= pb and pa <= pc:
                        pred = a
                    elif pb <= pc:
                        pred = b
                    else:
                        pred = c
                    line[i] = (line[i] + pred) & 255
        else:
            raise ImageError("PNG row %d has filter type %d" % (y, ft))
        out[y * rowbytes:(y + 1) * rowbytes] = line
        prev = line
    return out


def _guarded(fn):
    """Decoders walk untrusted bytes: whatever goes wrong inside one comes
    out as ``ImageError``."""
    def decoder(data, *, deadline=None):
        try:
            _check_time(deadline)
            return fn(data, deadline)
        except ImageError:
            raise
        except (struct.error, IndexError, ValueError, KeyError, zlib.error,
                OverflowError, MemoryError) as e:
            raise ImageError("damaged %s data (%s: %s)"
                             % (fn.__name__[7:].upper(), type(e).__name__, e))
    decoder.__name__, decoder.__doc__ = fn.__name__, fn.__doc__
    return decoder


@_guarded
def decode_png(data, deadline):
    """A ``Bitmap`` from the bytes of a PNG file."""
    if data[:8] != _PNG_SIG:
        raise ImageError("not a PNG file")
    head = palette = trns = None
    idat = []
    pos, size = 8, len(data)
    while pos < size:
        if deadline is not None:
            _check_time(deadline)
        if pos + 12 > size:
            raise ImageError("truncated PNG file")
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + length
        if end + 4 > size:
            raise ImageError("truncated PNG file")
        body = data[pos + 8:end]
        if zlib.crc32(body, zlib.crc32(kind)) & 0xFFFFFFFF != struct.unpack_from(">I", data, end)[0]:
            raise ImageError("bad checksum in PNG %s chunk" % kind.decode("latin-1"))
        pos = end + 4
        if head is None and kind != b"IHDR":
            raise ImageError("PNG file does not start with a header")
        if kind == b"IHDR":
            # Whoever looks at a file before decoding it reads the first one.
            if head is not None:
                raise ImageError("PNG file has two headers")
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if head is None:
        raise ImageError("PNG file has no header")
    w, h, depth, ct, compression, filtering, interlace = head
    _check_size(w, h)
    if depth not in _PNG_DEPTHS.get(ct, ()):
        raise ImageError("PNG colour type %d with %d-bit samples" % (ct, depth))
    if compression or filtering:
        raise ImageError("PNG uses an unknown compression or filter method")
    if interlace not in (0, 1):
        raise ImageError("PNG uses an unknown interlace method")
    if not idat:
        raise ImageError("PNG file has no image data")
    channels = _PNG_CHANNELS[ct]
    bpp = max(1, channels * depth // 8)
    if interlace:
        # Adam7: seven reduced pictures, each with its own scanlines
        passes = [(x0, y0, dx, dy, -(-(w - x0) // dx), -(-(h - y0) // dy))
                  for x0, y0, dx, dy in _ADAM7]
        passes = [p for p in passes if p[4] > 0 and p[5] > 0]
    else:
        passes = [(0, 0, 1, 1, w, h)]
    sizes = [ph * ((pw * channels * depth + 7) // 8 + 1)
             for _x0, _y0, _dx, _dy, pw, ph in passes]
    need = sum(sizes)
    raw = zlib.decompressobj().decompress(b"".join(idat), need)
    if len(raw) < need:
        raise ImageError("PNG image data is truncated")
    _check_time(deadline)
    if not interlace:
        buf = _unfilter(raw, h, (w * channels * depth + 7) // 8, bpp, deadline)
        return Bitmap(w, h, _png_rgba(buf, w, h, depth, ct, palette, trns, deadline))
    out = bytearray(w * h * 4)
    pos = 0
    for (x0, y0, dx, dy, pw, ph), size in zip(passes, sizes):
        buf = _unfilter(raw[pos:pos + size], ph, (pw * channels * depth + 7) // 8, bpp,
                        deadline)
        pos += size
        part = _png_rgba(buf, pw, ph, depth, ct, palette, trns, deadline)
        step, last = dx * 4, (pw - 1) * dx * 4 + 1
        for r in range(ph):
            if deadline is not None and not r & 63:
                _check_time(deadline)
            src = part[r * pw * 4:(r + 1) * pw * 4]
            base = ((y0 + r * dy) * w + x0) * 4
            for k in (0, 1, 2, 3):
                out[base + k:base + k + last:step] = src[k::4]
    return Bitmap(w, h, out)


_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
          (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _png_rgba(buf, w, h, depth, ct, palette, trns, deadline=None):
    """Unfiltered PNG scanlines (``w`` x ``h``) as RGBA bytes."""
    _check_time(deadline)
    if depth == 16:
        buf, depth = buf[0::2], 8                # keep the high byte
        if trns and ct in (0, 2):
            trns = trns[0::2]                    # ... of the colour key too
    elif trns and ct in (0, 2):
        trns = trns[1::2]                        # the key is stored 16-bit
    n = w * h
    out = bytearray(b"\xff") * (n * 4)
    if ct == 6:
        out = buf
    elif ct == 2:
        out[0::4], out[1::4], out[2::4] = buf[0::3], buf[1::3], buf[2::3]
        if trns and len(trns) >= 3:
            key = bytes(trns[:3])
            for lo, hi in _bands(n * 3, deadline, 3 * 32768):
                at = buf.find(key, lo, hi)
                while at >= 0:
                    if at % 3 == 0:
                        out[at // 3 * 4 + 3] = 0
                    at = buf.find(key, at + 1, hi)
    elif ct == 4:
        g = buf[0::2]
        out[0::4] = out[1::4] = out[2::4] = g
        out[3::4] = buf[1::2]
    else:                                        # 0 grey, 3 palette
        if depth < 8:
            table = _unpack_table(depth, scale=(ct == 0))
            per_row = (w * depth + 7) // 8
            buf = b"".join(b"".join(map(table.__getitem__,
                                        buf[y * per_row:(y + 1) * per_row]))[:w]
                           for lo, hi in _bands(h, deadline, 256)
                           for y in range(lo, hi))
        if ct == 0:
            out[0::4] = out[1::4] = out[2::4] = buf
            if trns:
                top = 255 if depth == 8 else (1 << depth) - 1
                key = trns[0] * 255 // top if depth < 8 else trns[0]
                alpha = bytearray(b"\xff" * 256)
                alpha[key] = 0
                out[3::4] = bytes(buf).translate(bytes(alpha))
        else:
            if palette is None or len(palette) < 3:
                raise ImageError("PNG palette image has no palette")
            entries = len(palette) // 3
            idx = bytes(buf)
            if max(idx) >= entries:
                raise ImageError("PNG pixel refers to a missing palette entry")
            for c in (0, 1, 2):
                out[c::4] = idx.translate(palette[c:entries * 3:3].ljust(256, b"\0"))
            if trns:
                out[3::4] = idx.translate(bytes(trns[:256]).ljust(256, b"\xff"))
    return out


# --------------------------------------------------------------------------- #
# GIF
# --------------------------------------------------------------------------- #
def _gif_lzw(data, min_code, count, deadline=None):
    """``count`` colour indices from GIF LZW ``data``."""
    if _core is not None:
        r = _core.gif_lzw(data, min_code, count)
        if type(r) is bytes:
            return r
        if r is not None:
            raise ImageError(r)
    if not 2 <= min_code <= 11:
        raise ImageError("bad GIF code size %d" % min_code)
    clear, eoi = 1 << min_code, (1 << min_code) + 1
    table = [bytes([i]) for i in range(clear)] + [b"", b""]
    size = min_code + 1
    mask = (1 << size) - 1
    out = bytearray()
    acc = bits = 0
    prev = None
    for lo, hi in _bands(len(data), deadline, 1024):
        for byte in data[lo:hi]:
            acc |= byte << bits
            bits += 8
            while bits >= size:
                code = acc & mask
                acc >>= size
                bits -= size
                if code == clear:
                    del table[clear + 2:]
                    size = min_code + 1
                    mask = (1 << size) - 1
                    prev = None
                    continue
                if code == eoi:
                    bits = -1               # stop both loops
                    break
                n = len(table)
                if prev is None:
                    if code >= clear:
                        raise ImageError("corrupt GIF image data")
                    entry = table[code]
                elif code < n:
                    entry = table[code]
                    if n < 4096:
                        table.append(prev + entry[:1])
                elif code == n and n < 4096:
                    entry = prev + prev[:1]
                    table.append(entry)
                else:
                    raise ImageError("corrupt GIF image data")
                out += entry
                prev = entry
                if len(table) == mask + 1 and size < 12:
                    size += 1
                    mask = (1 << size) - 1
                if len(out) >= count:
                    bits = -1
                    break
            if bits < 0:
                break
        if bits < 0:
            break
    if len(out) < count:
        raise ImageError("GIF image data is truncated")
    return bytes(out[:count])


def _gif_table(data, pos, flags):
    """``(table_bytes, next_pos)`` of the colour table ``flags`` announces."""
    size = 3 << ((flags & 7) + 1)
    table = data[pos:pos + size]
    if len(table) < size:
        raise ImageError("truncated GIF file")
    return table, pos + size


def _gif_blocks(data, pos, chunks, deadline):
    """The position behind the sub-blocks that start at ``pos``. Their
    contents go to ``chunks`` unless that is None."""
    size = len(data)
    while True:
        _check_time(deadline)
        for _ in range(4096):
            if pos >= size:
                raise ImageError("truncated GIF file")
            n = data[pos]
            pos += 1
            if n == 0:
                return pos
            if chunks is not None:
                chunks.append(data[pos:pos + n])
            pos += n


def _gif_frames(data, limit=None, deadline=None):
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ImageError("not a GIF file")
    if len(data) < 13:
        raise ImageError("truncated GIF file")
    w, h, flags = struct.unpack_from("<HHB", data, 6)
    _check_size(w, h)
    pos, global_table = 13, None
    if flags & 0x80:
        global_table, pos = _gif_table(data, pos, flags)
    canvas = bytearray(w * h * 4)           # transparent until painted
    frames = []
    decoded = 0                             # pixels run through LZW so far
    delay, transparent, disposal = 0.0, None, 0
    size = len(data)

    while True:
        if deadline is not None:
            _check_time(deadline)
        if pos >= size:
            raise ImageError("truncated GIF file")
        block = data[pos]
        pos += 1
        if block == 0x3B:                   # trailer
            break
        if block == 0x21:                   # extension
            if pos + 1 >= size:
                raise ImageError("truncated GIF file")
            label = data[pos]
            pos += 1
            if label == 0xF9 and data[pos] == 4:
                packed, hundredths, index = struct.unpack_from("<BHB", data, pos + 1)
                disposal = (packed >> 2) & 7
                delay = hundredths / 100.0
                transparent = index if packed & 1 else None
            pos = _gif_blocks(data, pos, None, deadline)
            continue
        if block != 0x2C:
            raise ImageError("bad GIF block 0x%02x" % block)
        left, top, fw, fh, fflags = struct.unpack_from("<HHHHB", data, pos)
        pos += 9
        table = global_table
        if fflags & 0x80:
            table, pos = _gif_table(data, pos, fflags)
        if table is None:
            raise ImageError("GIF image has no colour table")
        if pos >= size:
            raise ImageError("truncated GIF file")
        min_code = data[pos]
        pos += 1
        chunks = []
        pos = _gif_blocks(data, pos, chunks, deadline)
        if fw == 0 or fh == 0:
            raise ImageError("GIF image has no pixels")
        if fw * fh > MAX_PIXELS:
            raise ImageError("GIF image too large")
        # A frame may be far larger than the canvas it is clipped to, so the
        # canvas size says nothing about the work: count what is decoded.
        decoded += fw * fh
        if decoded > 4 * MAX_PIXELS:
            raise ImageError("GIF animation too large: over %d pixels to decode"
                             % (4 * MAX_PIXELS))
        if len(frames) >= MAX_FRAMES:
            raise ImageError("GIF animation has more than %d frames" % MAX_FRAMES)
        indices = _gif_lzw(b"".join(chunks), min_code, fw * fh, deadline)
        if fflags & 0x40:                   # interlaced rows: 8/0, 8/4, 4/2, 2/1
            order = (list(range(0, fh, 8)) + list(range(4, fh, 8))
                     + list(range(2, fh, 4)) + list(range(1, fh, 2)))
            rows = [None] * fh
            for k, y in enumerate(order):
                rows[y] = indices[k * fw:(k + 1) * fw]
        else:
            rows = [indices[y * fw:(y + 1) * fw] for y in range(fh)]
        before = bytes(canvas) if disposal == 3 else None
        entries = len(table) // 3
        maps = [bytes(table[c:entries * 3:3]).ljust(256, b"\0") for c in (0, 1, 2)]
        vis_w = min(fw, w - left)           # the part that lands on the canvas
        rest = 0 if vis_w > 4096 else 15    # rows between two looks at the clock
        for y in range(min(fh, h - top)):
            if vis_w <= 0:
                break
            if deadline is not None and not y & rest:
                _check_time(deadline)
            row = rows[y][:vis_w]
            base = ((top + y) * w + left) * 4
            end = base + vis_w * 4
            if transparent is None or transparent not in row:
                canvas[base:end:4] = row.translate(maps[0])
                canvas[base + 1:end:4] = row.translate(maps[1])
                canvas[base + 2:end:4] = row.translate(maps[2])
                canvas[base + 3:end:4] = b"\xff" * vis_w
            else:
                for x, idx in enumerate(row):
                    if idx != transparent:
                        at = base + x * 4
                        canvas[at:at + 4] = (maps[0][idx], maps[1][idx], maps[2][idx], 255)
        frames.append((Bitmap(w, h, canvas), delay))
        if limit is not None and len(frames) >= limit:
            break
        if len(frames) * w * h > 4 * MAX_PIXELS:
            raise ImageError("GIF animation too large: %d frames of %d x %d"
                             % (len(frames), w, h))
        if disposal == 2:                   # clear this frame's area
            for y in range(max(0, top), min(h, top + fh)):
                a = (y * w + min(w, left)) * 4
                b = (y * w + min(w, left + fw)) * 4
                canvas[a:b] = bytes(b - a)
        elif disposal == 3:
            canvas[:] = before
        delay, transparent, disposal = 0.0, None, 0
    if not frames:
        raise ImageError("GIF file has no image")
    return frames


@_guarded
def decode_gif_frames(data, deadline):
    """Every frame of a GIF as ``[(Bitmap, delay_seconds), ...]``. Each
    bitmap is the whole canvas as it looks while that frame shows (earlier
    frames, transparency and disposal applied)."""
    return _gif_frames(data, deadline=deadline)


@_guarded
def decode_gif(data, deadline):
    """A ``Bitmap`` of the first frame of a GIF file."""
    return _gif_frames(data, limit=1, deadline=deadline)[0][0]


def encode_png(bitmap, level=6):
    """The bytes of a PNG file holding ``bitmap`` (RGBA, 8 bit, no filter)."""
    w, h = bitmap.w, bitmap.h
    if w <= 0 or h <= 0:
        raise ImageError("cannot encode an empty bitmap")
    d, row = bitmap.data, w * 4
    raw = b"".join(b"\0" + d[y * row:(y + 1) * row] for y in range(h))

    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(body, zlib.crc32(kind)) & 0xFFFFFFFF))

    return (_PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b""))


# --------------------------------------------------------------------------- #
# BMP
# --------------------------------------------------------------------------- #
@_guarded
def decode_bmp(data, deadline):
    """A ``Bitmap`` from the bytes of a BMP file (uncompressed 24 / 32 bit)."""
    if data[:2] != b"BM" or len(data) < 54:
        raise ImageError("not a BMP file")
    offset = struct.unpack_from("<I", data, 10)[0]
    hsize = struct.unpack_from("<I", data, 14)[0]
    if hsize < 40:
        raise ImageError("BMP with an old-style header is not supported")
    w, h, _planes, bpp, compression = struct.unpack_from("<iiHHI", data, 18)
    top_down, h = h < 0, abs(h)
    _check_size(w, h)
    if bpp not in (24, 32):
        raise ImageError("only 24- and 32-bit BMP is supported, not %d-bit" % bpp)
    if compression == 3 and bpp == 32:
        if struct.unpack_from("<III", data, 54) != (0xFF0000, 0xFF00, 0xFF):
            raise ImageError("BMP with unusual colour masks is not supported")
    elif compression:
        raise ImageError("compressed BMP is not supported")
    step = bpp // 8
    used = w * step
    stride = (used + 3) & ~3
    if offset < 14 + hsize or offset + stride * (h - 1) + used > len(data):
        raise ImageError("truncated BMP file")
    order = range(h) if top_down else range(h - 1, -1, -1)
    buf = b"".join(data[offset + y * stride:offset + y * stride + used]
                   for lo, hi in _bands(h, deadline) for y in order[lo:hi])
    _check_time(deadline)
    out = bytearray(b"\xff") * (w * h * 4)
    out[0::4], out[1::4], out[2::4] = buf[2::step], buf[1::step], buf[0::step]
    if step == 4 and max(buf[3::4]):             # all zero: the byte is unused
        out[3::4] = buf[3::4]
    return Bitmap(w, h, out)


# --------------------------------------------------------------------------- #
# PNM
# --------------------------------------------------------------------------- #
_PNM_SPACE = re.compile(rb"\s*")
_PNM_COMMENT = re.compile(rb"[^\r\n]*")
_PNM_DIGITS = re.compile(rb"[0-9]*")


@_guarded
def decode_pnm(data, deadline):
    """A ``Bitmap`` from a binary PGM (``P5``) or PPM (``P6``) file."""
    magic = data[:2]
    if magic not in (b"P5", b"P6"):
        raise ImageError("not a binary PGM/PPM file")
    pos, fields = 2, []
    while len(fields) < 3:
        if deadline is not None:
            _check_time(deadline)
        pos = _PNM_SPACE.match(data, pos).end()
        if data[pos:pos + 1] == b"#":
            pos = _PNM_COMMENT.match(data, pos).end()
            continue
        start = pos
        pos = _PNM_DIGITS.match(data, pos).end()
        if not 0 < pos - start <= 4300:         # Python's own limit for int()
            raise ImageError("bad PNM header")
        fields.append(int(data[start:pos]))
    w, h, maxval = fields
    _check_size(w, h)
    if not 0 < maxval < 65536:
        raise ImageError("bad PNM maximum value %d" % maxval)
    pos += 1                                     # the one whitespace byte
    channels = 3 if magic == b"P6" else 1
    wide = maxval > 255
    count = w * h * channels
    raster = data[pos:pos + count * (2 if wide else 1)]
    if len(raster) < count * (2 if wide else 1):
        raise ImageError("truncated PNM file")
    if wide:
        raster = b"".join(bytes((raster[i] << 8 | raster[i + 1]) * 255 // maxval
                                for i in range(lo * 2, hi * 2, 2))
                          for lo, hi in _bands(count, deadline))
    elif maxval != 255:
        raster = raster.translate(bytes(min(255, v * 255 // maxval) for v in range(256)))
    out = bytearray(b"\xff") * (w * h * 4)
    if channels == 3:
        out[0::4], out[1::4], out[2::4] = raster[0::3], raster[1::3], raster[2::3]
    else:
        out[0::4] = out[1::4] = out[2::4] = raster
    _check_time(deadline)
    return Bitmap(w, h, out)


# --------------------------------------------------------------------------- #
# JPEG (baseline)
# --------------------------------------------------------------------------- #
_ZIGZAG = (0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33,
           40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43,
           36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53,
           60, 61, 54, 47, 55, 62, 63)


def _jpeg_huffman(counts, symbols):
    """A lookup over the next 16 bits of the stream: ``(length << 8) |
    symbol`` for every prefix that starts with a code, 0 for none."""
    look = [0] * 65536
    code, k = 0, 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            if k >= len(symbols) or code >= (1 << length):
                raise ImageError("bad JPEG Huffman table")
            span = 1 << (16 - length)
            start = code << (16 - length)
            look[start:start + span] = [(length << 8) | symbols[k]] * span
            code += 1
            k += 1
        code <<= 1
    return look


def _idct(c):
    """Inverse DCT of 64 dequantised coefficients, level shift and clamp:
    64 samples 0..255. The integer algorithm of the IJG library's slow
    (accurate) path, so results match common decoders to within a step."""
    ws = [0] * 64
    for i in range(8):
        d0, d1, d2, d3 = c[i], c[8 + i], c[16 + i], c[24 + i]
        d4, d5, d6, d7 = c[32 + i], c[40 + i], c[48 + i], c[56 + i]
        if not (d1 or d2 or d3 or d4 or d5 or d6 or d7):
            v = d0 << 2
            ws[i] = ws[8 + i] = ws[16 + i] = ws[24 + i] = v
            ws[32 + i] = ws[40 + i] = ws[48 + i] = ws[56 + i] = v
            continue
        z1 = (d2 + d6) * 4433
        t2 = z1 - d6 * 15137
        t3 = z1 + d2 * 6270
        t0 = (d0 + d4) << 13
        t1 = (d0 - d4) << 13
        a0, a3, a1, a2 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        z1, z2, z3, z4 = d7 + d1, d5 + d3, d7 + d3, d5 + d1
        z5 = (z3 + z4) * 9633
        z3 = z3 * -16069 + z5
        z4 = z4 * -3196 + z5
        z1 *= -7373
        z2 *= -20995
        b0 = d7 * 2446 + z1 + z3
        b1 = d5 * 16819 + z2 + z4
        b2 = d3 * 25172 + z2 + z3
        b3 = d1 * 12299 + z1 + z4
        ws[i] = (a0 + b3 + 1024) >> 11
        ws[56 + i] = (a0 - b3 + 1024) >> 11
        ws[8 + i] = (a1 + b2 + 1024) >> 11
        ws[48 + i] = (a1 - b2 + 1024) >> 11
        ws[16 + i] = (a2 + b1 + 1024) >> 11
        ws[40 + i] = (a2 - b1 + 1024) >> 11
        ws[24 + i] = (a3 + b0 + 1024) >> 11
        ws[32 + i] = (a3 - b0 + 1024) >> 11
    out = [0] * 64
    for r in range(0, 64, 8):
        d0, d1, d2, d3, d4, d5, d6, d7 = ws[r:r + 8]
        if not (d1 or d2 or d3 or d4 or d5 or d6 or d7):
            v = ((d0 + 16) >> 5) + 128
            out[r:r + 8] = [0 if v < 0 else 255 if v > 255 else v] * 8
            continue
        z1 = (d2 + d6) * 4433
        t2 = z1 - d6 * 15137
        t3 = z1 + d2 * 6270
        t0 = (d0 + d4) << 13
        t1 = (d0 - d4) << 13
        a0, a3, a1, a2 = t0 + t3, t0 - t3, t1 + t2, t1 - t2
        z1, z2, z3, z4 = d7 + d1, d5 + d3, d7 + d3, d5 + d1
        z5 = (z3 + z4) * 9633
        z3 = z3 * -16069 + z5
        z4 = z4 * -3196 + z5
        z1 *= -7373
        z2 *= -20995
        b0 = d7 * 2446 + z1 + z3
        b1 = d5 * 16819 + z2 + z4
        b2 = d3 * 25172 + z2 + z3
        b3 = d1 * 12299 + z1 + z4
        row = (a0 + b3, a1 + b2, a2 + b1, a3 + b0, a3 - b0, a2 - b1, a1 - b2, a0 - b3)
        for k in range(8):
            v = ((row[k] + 131072) >> 18) + 128
            out[r + k] = 0 if v < 0 else 255 if v > 255 else v
    return out


_JPEG_FILL = re.compile(rb"\xff*")


def _jpeg_segments(data, pos, deadline=None):
    """The entropy-coded data of a scan starting at ``pos``: the pieces
    between restart markers, byte stuffing removed, and where the scan
    ends (at the next real marker, or the end of the file)."""
    pieces, start, at, size = [], pos, pos, len(data)
    turns = 0
    while True:
        if deadline is not None:
            turns += 1
            if not turns & 4095:
                _check_time(deadline)
        at = data.find(b"\xff", at)
        if at < 0 or at + 1 >= size:
            end = size
            break
        nxt = data[at + 1]
        if nxt == 0 or nxt == 0xFF:
            at += 1                         # a stuffed byte, or a fill byte
            if nxt == 0:
                at += 1
            continue
        if 0xD0 <= nxt <= 0xD7:             # restart marker: a piece ends
            pieces.append(data[start:at].replace(b"\xff\x00", b"\xff"))
            start = at = at + 2
            continue
        end = at
        break
    pieces.append(data[start:end].replace(b"\xff\x00", b"\xff"))
    return pieces, end


def _jpeg_scan(pieces, shape, across, total, restart, comps, zz=_ZIGZAG, idct=_idct,
               deadline=None):
    """Decode the scan's ``total`` MCUs, ``across`` to a row. ``shape`` lists
    the data units of one MCU as ``(component, h, v, hx, vy)``: the unit sits
    at block ``(mx * h + hx, my * v + vy)`` of its component. ``comps`` is
    the per-component state ``[dc lookup, ac lookup, quantisation table,
    plane, stride]``. Nothing is laid out ahead: the MCUs are walked."""
    if _core is not None and zz is _ZIGZAG and idct is _idct:
        r = _core.jpeg_scan(pieces, shape, across, total, restart, comps)
        if r is True:
            return
        if r is not False:
            raise ImageError(r)
    per_piece = restart if restart else total
    done = 0
    for data in pieces:
        if done >= total:
            break
        end, pos = len(data), 0
        acc = nbits = starved = 0
        pred = [0] * len(comps)
        for m in range(done, min(total, done + per_piece)):
            if deadline is not None and not m & 15:
                _check_time(deadline)
            my, mx = divmod(m, across)
            for ci, uh, uv, hx, vy in shape:
                bx, by = mx * uh + hx, my * uv + vy
                dc_look, ac_look, q, plane, stride = comps[ci]
                # -- DC: a size category, then that many bits
                while nbits < 16:
                    if pos < end:
                        acc = (acc << 8) | data[pos]
                        pos += 1
                    else:
                        acc <<= 8
                        starved += 1
                    nbits += 8
                v = dc_look[(acc >> (nbits - 16)) & 0xFFFF]
                if not v or starved > 4:
                    raise ImageError("JPEG image data is damaged or truncated")
                nbits -= v >> 8
                s = v & 255
                if s:
                    if s > 15:
                        raise ImageError("JPEG image data is damaged")
                    while nbits < s:
                        if pos < end:
                            acc = (acc << 8) | data[pos]
                            pos += 1
                        else:
                            acc <<= 8
                            starved += 1
                        nbits += 8
                    nbits -= s
                    bits = (acc >> nbits) & ((1 << s) - 1)
                    pred[ci] += bits if bits >> (s - 1) else bits - (1 << s) + 1
                acc &= (1 << nbits) - 1
                coef = [0] * 64
                coef[0] = pred[ci] * q[0]
                # -- AC: (run, size) pairs until end of block
                k, flat = 1, True
                while k < 64:
                    while nbits < 16:
                        if pos < end:
                            acc = (acc << 8) | data[pos]
                            pos += 1
                        else:
                            acc <<= 8
                            starved += 1
                        nbits += 8
                    v = ac_look[(acc >> (nbits - 16)) & 0xFFFF]
                    if not v or starved > 4:
                        raise ImageError("JPEG image data is damaged or truncated")
                    nbits -= v >> 8
                    rs = v & 255
                    s = rs & 15
                    if not s:
                        acc &= (1 << nbits) - 1
                        if rs == 0xF0:
                            k += 16
                            continue
                        break               # end of block
                    k += rs >> 4
                    if k > 63:
                        raise ImageError("JPEG image data is damaged")
                    while nbits < s:
                        if pos < end:
                            acc = (acc << 8) | data[pos]
                            pos += 1
                        else:
                            acc <<= 8
                            starved += 1
                        nbits += 8
                    nbits -= s
                    bits = (acc >> nbits) & ((1 << s) - 1)
                    acc &= (1 << nbits) - 1
                    coef[zz[k]] = (bits if bits >> (s - 1) else bits - (1 << s) + 1) * q[k]
                    flat = False
                    k += 1
                at = by * 8 * stride + bx * 8
                if flat:
                    v = ((coef[0] + 4) >> 3) + 128
                    row = bytes([0 if v < 0 else 255 if v > 255 else v]) * 8
                    for r in range(8):
                        plane[at + r * stride:at + r * stride + 8] = row
                else:
                    block = idct(coef)
                    for r in range(8):
                        plane[at + r * stride:at + r * stride + 8] = bytes(block[r * 8:r * 8 + 8])
        done += per_piece
    if done < total:
        raise ImageError("JPEG image data is truncated")


# YCbCr to RGB as table lookups; the tables carry a +256 offset so the sum
# indexes _CLAMP directly.
_CLAMP = [0] * 256 + list(range(256)) + [255] * 512
_CR_R = [int(round(1.402 * (i - 128))) + 256 for i in range(256)]
_CB_B = [int(round(1.772 * (i - 128))) + 256 for i in range(256)]
_CB_G = [int(round(-0.344136 * (i - 128))) + 256 for i in range(256)]
_CR_G = [int(round(-0.714136 * (i - 128))) for i in range(256)]


@_guarded
def decode_jpeg(data, deadline):
    """A ``Bitmap`` from the bytes of a baseline JPEG file: 8-bit, greyscale
    or YCbCr, any sampling with whole-number ratios, restart markers,
    interleaved or one scan per component. Progressive, lossless,
    arithmetic-coded, 12-bit and CMYK files are refused."""
    from operator import add
    if data[:2] != b"\xff\xd8":
        raise ImageError("not a JPEG file")
    size, pos = len(data), 2
    quant, dc_tabs, ac_tabs = {}, {}, {}
    built = {}                  # (counts, symbols) -> lookup, made on demand
    frame = None                # (w, h, [component dicts])

    def lookup(raw):
        # Expanding a table costs 64K entries. A file can define thousands
        # of tables, so only the ones a scan names are expanded, once each.
        if raw not in built:
            built[raw] = _jpeg_huffman(*raw)
        return built[raw]
    restart, adobe, scanned = 0, None, set()
    while pos < size:
        if deadline is not None:
            _check_time(deadline)
        if data[pos] != 0xFF:
            raise ImageError("JPEG file is damaged (no marker where one is due)")
        pos = _JPEG_FILL.match(data, pos).end()
        if pos >= size:
            break
        marker = data[pos]
        pos += 1
        if marker == 0:
            raise ImageError("JPEG file is damaged (marker 0 outside a scan)")
        if marker == 0xD9:
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > size:
            raise ImageError("truncated JPEG file")
        length = struct.unpack_from(">H", data, pos)[0]
        seg = data[pos + 2:pos + length]
        if length < 2 or len(seg) < length - 2:
            raise ImageError("truncated JPEG file")
        pos += length
        if marker == 0xDB:
            while seg:
                if deadline is not None:
                    _check_time(deadline)
                wide, tq = seg[0] >> 4, seg[0] & 15
                need = 129 if wide else 65
                if len(seg) < need:
                    raise ImageError("truncated JPEG quantisation table")
                quant[tq] = (list(struct.unpack(">64H", seg[1:129])) if wide
                             else list(seg[1:65]))
                seg = seg[need:]
        elif marker in (0xC0, 0xC1):
            if frame is not None:
                raise ImageError("JPEG file has two frame headers")
            precision, h, w, n = struct.unpack_from(">BHHB", seg)
            if precision != 8:
                raise ImageError("%d-bit JPEG is not supported" % precision)
            if n not in (1, 3):
                raise ImageError("JPEG with %d components (CMYK?) is not supported" % n)
            _check_size(w, h)
            comps = []
            for i in range(n):
                cid, hv, tq = seg[6 + 3 * i:9 + 3 * i]
                ch, cv = hv >> 4, hv & 15
                if not (1 <= ch <= 4 and 1 <= cv <= 4):
                    raise ImageError("bad JPEG sampling factors")
                comps.append({"id": cid, "h": ch, "v": cv, "tq": tq})
            hmax = max(c["h"] for c in comps)
            vmax = max(c["v"] for c in comps)
            if any(hmax % c["h"] or vmax % c["v"] for c in comps):
                raise ImageError("JPEG sampling ratio that is not a whole number")
            mcux = -(-w // (8 * hmax))
            mcuy = -(-h // (8 * vmax))
            # The planes are padded to whole MCUs, up to 32 samples each
            # way: the limit has to hold for what is allocated, not only
            # for the picture.
            if mcux * 8 * hmax * mcuy * 8 * vmax > max(4096, 2 * MAX_PIXELS):
                raise ImageError("JPEG image too large once padded to whole blocks")
            for c in comps:
                c["bw"], c["bh"] = mcux * c["h"], mcuy * c["v"]
                c["stride"] = c["bw"] * 8
                c["plane"] = None           # allocated when a scan needs it
            frame = (w, h, comps, hmax, vmax, mcux, mcuy)
        elif marker == 0xC2:
            raise ImageError("progressive JPEG is not supported; save it as a "
                             "baseline JPEG or as PNG")
        elif 0xC3 <= marker <= 0xCF and marker not in (0xC4, 0xC8):
            raise ImageError("this kind of JPEG (lossless, arithmetic or "
                             "hierarchical coding) is not supported")
        elif marker == 0xC4:
            while seg:
                if deadline is not None:
                    _check_time(deadline)
                if len(seg) < 17:
                    raise ImageError("truncated JPEG Huffman table")
                kind, tid = seg[0] >> 4, seg[0] & 15
                counts = seg[1:17]
                total = sum(counts)
                if len(seg) < 17 + total:
                    raise ImageError("truncated JPEG Huffman table")
                (ac_tabs if kind else dc_tabs)[tid] = (bytes(counts),
                                                       bytes(seg[17:17 + total]))
                seg = seg[17 + total:]
        elif marker == 0xDD:
            restart = struct.unpack_from(">H", seg)[0]
        elif marker == 0xEE and seg[:5] == b"Adobe" and len(seg) >= 12:
            adobe = seg[11]
        elif marker == 0xDA:
            if frame is None:
                raise ImageError("JPEG scan before the frame header")
            w, h, comps, hmax, vmax, mcux, mcuy = frame
            ns = seg[0]
            if not 1 <= ns <= len(comps) or len(seg) < 4 + 2 * ns:
                raise ImageError("bad JPEG scan header")
            if tuple(seg[1 + 2 * ns:4 + 2 * ns]) != (0, 63, 0):
                raise ImageError("JPEG scan is not a baseline scan")
            chosen, state = [], []
            for i in range(ns):
                cid, tabs = seg[1 + 2 * i], seg[2 + 2 * i]
                index = next((k for k, c in enumerate(comps) if c["id"] == cid), None)
                if index is None or index in scanned or index in chosen:
                    raise ImageError("JPEG scan names a component it should not")
                c = comps[index]
                if (tabs >> 4) not in dc_tabs or (tabs & 15) not in ac_tabs \
                        or c["tq"] not in quant:
                    raise ImageError("JPEG scan uses a table the file does not define")
                chosen.append(index)
                if c["plane"] is None:
                    c["plane"] = bytearray(c["stride"] * c["bh"] * 8)
                state.append([lookup(dc_tabs[tabs >> 4]), lookup(ac_tabs[tabs & 15]),
                              quant[c["tq"]], c["plane"], c["stride"]])
            scanned.update(chosen)
            if ns == 1:                     # one component: its own block grid
                c = comps[chosen[0]]
                across = -(-(-(-w * c["h"] // hmax)) // 8)
                total = across * -(-(-(-h * c["v"] // vmax)) // 8)
                shape = [(0, 1, 1, 0, 0)]
            else:
                across, total = mcux, mcux * mcuy
                shape = [(k, comps[index]["h"], comps[index]["v"], hx, vy)
                         for k, index in enumerate(chosen)
                         for vy in range(comps[index]["v"])
                         for hx in range(comps[index]["h"])]
            pieces, pos = _jpeg_segments(data, pos, deadline)
            _check_time(deadline)
            _jpeg_scan(pieces, shape, across, total, restart, state, deadline=deadline)
    if frame is None:
        raise ImageError("JPEG file has no image")
    w, h, comps, hmax, vmax, _mcux, _mcuy = frame
    if len(scanned) != len(comps):
        raise ImageError("JPEG file is missing image data")
    _check_time(deadline)
    if _core is not None:
        rgba = _core.jpeg_rgba(
            [(c["plane"], c["stride"], hmax // c["h"], vmax // c["v"]) for c in comps],
            w, h, adobe == 0, [_CR_R, _CB_G, _CR_G, _CB_B])
        if rgba is not None:
            return Bitmap(w, h, rgba)
    full = []
    for c in comps:
        hf, vf = hmax // c["h"], vmax // c["v"]
        plane, stride = c["plane"], c["stride"]
        need = -(-w // hf)
        rows, last, line = [], -1, b""
        for y in range(h):
            if deadline is not None and not y & 63:
                _check_time(deadline)
            sy = y // vf
            if sy != last:
                src = plane[sy * stride:sy * stride + need]
                if hf == 1:
                    line = bytes(src)
                else:
                    wide = bytearray(len(src) * hf)
                    for k in range(hf):
                        wide[k::hf] = src
                    line = bytes(wide[:w])
                last = sy
            rows.append(line)
        full.append(b"".join(rows))
    out = bytearray(b"\xff") * (w * h * 4)
    if len(full) == 1:
        out[0::4] = out[1::4] = out[2::4] = full[0]
    elif adobe == 0:                        # Adobe marker: plain RGB, no transform
        out[0::4], out[1::4], out[2::4] = full
    else:
        y, cb, cr = full
        clamp = _CLAMP.__getitem__
        for lo, hi in _bands(w * h, deadline):
            y1, b1, r1 = y[lo:hi], cb[lo:hi], cr[lo:hi]
            at, end = lo * 4, hi * 4
            out[at:end:4] = bytes(map(clamp, map(add, y1, map(_CR_R.__getitem__, r1))))
            out[at + 1:end:4] = bytes(map(clamp, map(
                add, map(add, y1, map(_CB_G.__getitem__, b1)), map(_CR_G.__getitem__, r1))))
            out[at + 2:end:4] = bytes(map(clamp, map(add, y1, map(_CB_B.__getitem__, b1))))
    return Bitmap(w, h, out)


# --------------------------------------------------------------------------- #
# SVG, by the optional module console_ui_svg (rust/conui-svg) in a process of
# its own (_svg.py)
# --------------------------------------------------------------------------- #
#: Interface of the module this console_ui expects; keep in step with
#: ``SVG_ABI`` in ``rust/conui-svg/src/lib.rs``.
SVG_ABI = 1
#: The time one drawing has when the caller names no deadline: a widget that is
#: given an SVG draws it on the thread of the user interface.
SVG_SECONDS = 3.0
#: How far into a file its root element is looked for.
SVG_HEAD = 65536
_SVG_ROOT = re.compile(rb"<(?:[A-Za-z_][\w.-]{0,63}:)?svg[\s/>]")
_SVG_SPACE = re.compile(rb"\s*")
_SVG_DTD = re.compile(rb"[\"'\[\]>]|<!--|<\?")


def _after_doctype(head, at):
    """Where the DOCTYPE that begins at ``at`` ends, or -1."""
    inside = False
    while True:
        found = _SVG_DTD.search(head, at)
        if not found:
            return -1
        token, at = found.group(), found.end()
        if token == b">" and not inside:
            return at
        if token in (b"[", b"]"):
            inside = token == b"["
        elif token != b">":
            end = {b"<!--": b"-->", b"<?": b"?>"}.get(token, token)
            at = head.find(end, at) + len(end)
            if at < len(end):
                return -1


def is_svg(data):
    """Is this the beginning of an SVG file? It is by its content: UTF-8 text
    whose first element is ``svg``. Looks at ``SVG_HEAD`` bytes at most."""
    head = bytes(data[:SVG_HEAD])
    at = 3 if head[:3] == b"\xef\xbb\xbf" else 0
    while True:
        at = _SVG_SPACE.match(head, at).end()
        if head.startswith(b"<!DOCTYPE", at):
            at = _after_doctype(head, at + 9)
        elif head.startswith((b"<?", b"<!--"), at):
            end = b"?>" if head[at + 1:at + 2] == b"?" else b"-->"
            at = head.find(end, at + 2)
            at = at + len(end) if at >= 0 else -1
        else:
            return _SVG_ROOT.match(head, at) is not None
        if at < 0:
            return False


def svg_missing():
    """Why no SVG can be drawn here, ``""`` when one can: is the module there,
    and can a process be started? Loads nothing and starts nothing, so whether
    the module works and has this interface is only known by the first SVG."""
    from . import _svg
    return _svg.missing()


class Drawing(Bitmap):
    """The ``Bitmap`` of a file that is drawn, an SVG: at the size it was
    asked for, ``at()`` any other, and ``part()`` a part of it.

    ``own`` is the size the file names, ``(w, h)`` as floats. ``note`` says
    what of the file is not drawn, ``""`` when that is nothing. ``slow`` is
    true once one of the two was not done in time."""

    __slots__ = ("source", "own", "note", "_slow", "_last", "_starting", "_turn")

    def __init__(self, w, h, data, source, own, note=""):
        super().__init__(w, h, data)
        self.source, self.own, self.note = source, own, note
        self._last = None, None             # what was asked last, and the answer
        self._turn = 0
        self.slow = False

    @property
    def slow(self):
        if self._starting:
            # Only the helper process was not there. It takes no longer now.
            from . import _svg
            if _svg.ready():
                self.slow = False
                self._turn += 1
        return self._slow

    @slow.setter
    def slow(self, value):
        self._slow, self._starting = value, False

    @property
    def turn(self):
        """Another number once a start of the helper is over that a drawing did
        not wait for."""
        self.slow                           # this finds out about it
        return self._turn

    def tell(self, app):
        """Have ``app`` draw another frame when the helper is ready, if this
        waits for it."""
        if self.slow and self._starting:
            from . import _svg
            _svg.tell(app)

    def at(self, w, h, *, deadline=None):
        """The whole picture drawn on ``w`` x ``h`` pixels, with the same
        proportions but smaller past ``MAX_PIXELS``. This one when it cannot
        be drawn by ``deadline``."""
        w, h = max(1, int(w)), max(1, int(h))
        if w * h > MAX_PIXELS:
            over = (w * h / MAX_PIXELS) ** 0.5
            w, h = max(1, int(w / over)), max(1, int(h / over))
        if (w, h) == (self.w, self.h):
            return self
        return self.part(w, h, 0, 0, w, h, deadline=deadline) or self

    def part(self, fw, fh, x, y, w, h, *, deadline=None):
        """``w`` x ``h`` pixels from ``x``, ``y`` on of the whole picture as it
        is on ``fw`` x ``fh`` pixels, however many those are. The last one is
        kept. None when it cannot be drawn by ``deadline``; then neither this
        nor ``at()`` tries again. (They do when the helper process had to be
        started first, which a deadline of less than a second does not allow.)
        """
        asked = fw, fh, x, y, w, h
        if not self.slow and self._last[0] != asked:
            sx, sy = self.own[0] / fw, self.own[1] / fh
            try:
                self._last = asked, _draw_svg(self.source, (w, h),
                                              (x * sx, y * sy, w * sx, h * sy), deadline)
            except ImageError as error:
                self.slow, self._last = True, (None, None)
                self._starting = getattr(error, "starting", False)
        return None if self.slow else self._last[1]


def _draw_svg(data, size, part, deadline):
    """A ``Drawing``, or ``ImageError`` whatever becomes of the helper."""
    from . import _svg
    seconds = SVG_SECONDS if deadline is None else deadline - time.monotonic()
    try:
        got = _svg.draw(data, size, part, seconds, SVG_ABI)
    except Exception:
        raise ImageError("SVG cannot be drawn") from None
    if isinstance(got, str):
        error = ImageError(got)
        error.starting = got == _svg.STARTING
        raise error
    w, h, pixels, own_w, own_h, no_text, no_pictures = got
    notes = ["text of this picture is not drawn"] if no_text else []
    if no_pictures:
        notes.append("pictures inside it are not drawn")
    return Drawing(w, h, pixels, data, (own_w, own_h), ", ".join(notes))


def decode_svg(data, *, deadline=None, size=None):
    """A ``Drawing`` from the bytes of an SVG file, at its own size or as large
    as goes into ``size``, ``(w, h)`` in pixels. Without a ``deadline`` it has
    ``SVG_SECONDS``."""
    return _draw_svg(bytes(data), size, None, deadline)


# --------------------------------------------------------------------------- #
def decode(data, *, deadline=None, size=None):
    """A ``Bitmap`` from the bytes of a picture file, by its signature.
    ``size`` as for ``load``."""
    data = bytes(data)
    if data[:8] == _PNG_SIG:
        return decode_png(data, deadline=deadline)
    if data[:2] == b"BM":
        return decode_bmp(data, deadline=deadline)
    if data[:2] in (b"P5", b"P6"):
        return decode_pnm(data, deadline=deadline)
    if data[:2] == b"\xff\xd8":
        return decode_jpeg(data, deadline=deadline)
    if data[:4] == b"GIF8":
        return decode_gif(data, deadline=deadline)
    if is_svg(data):
        return decode_svg(data, deadline=deadline, size=size)
    raise ImageError("unknown image format")


def _read(source):
    """The bytes behind ``source`` (file bytes, or a path to read)."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source)
    try:
        with open(os.fspath(source), "rb") as f:
            return f.read()
    except (OSError, TypeError, ValueError) as e:
        raise ImageError("cannot read %s: %s" % (ascii(source), e))


def load(source, *, deadline=None, size=None):
    """A ``Bitmap`` from ``source``: a ``Bitmap`` (returned as is), the
    bytes of a picture file, or a path to one. The first frame of a GIF.

    ``deadline`` is a ``time.monotonic()`` value. Decoding that is not done
    by then raises ``ImageError("picture takes too long to decode")``.
    Reading the file from its path does not count. Without one an SVG has
    ``SVG_SECONDS``, the other formats have no end.

    ``size``, ``(w, h)`` in pixels, is for a file that is drawn (SVG): as
    large as goes into that box. The other formats have the size they have."""
    if isinstance(source, Bitmap):
        return source
    return decode(_read(source), deadline=deadline, size=size)


def load_frames(source, *, deadline=None, size=None):
    """Every frame of ``source`` as ``[(Bitmap, delay_seconds), ...]``: all
    the frames of a GIF, one frame with delay 0 for anything else.
    ``deadline`` and ``size`` as for ``load``."""
    if isinstance(source, Bitmap):
        return [(source, 0.0)]
    data = _read(source)
    if data[:4] == b"GIF8":
        return decode_gif_frames(data, deadline=deadline)
    return [(decode(data, deadline=deadline, size=size), 0.0)]
