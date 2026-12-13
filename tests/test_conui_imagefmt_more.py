"""
``console_ui.imagefmt``, second batch: interlaced (Adam7) PNG and GIF.

The interlaced PNGs are built by this file's own Adam7 encoder. The GIF
decoder is checked two ways: against three files written by Tk's GIF
encoder (``tests/fixtures/tk_*.gif``; the pixel formulas that produced them
are repeated here), and against this file's own LZW encoder for the things
Tk does not write (several frames, disposal, transparency, interlace).
"""
import os
import random
import struct
import sys
import unittest
import zlib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import imagefmt  # noqa: E402
from console_ui.imagefmt import (ImageError, decode, decode_gif,  # noqa: E402
                                 decode_gif_frames, decode_png, load, load_frames)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
SIG = bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10])
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
         (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _chunk(kind, body):
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def _pack(samples, depth):
    if depth == 8:
        return bytes(samples)
    if depth == 16:
        return b"".join(struct.pack(">H", s) for s in samples)
    out, acc, n = bytearray(), 0, 0
    for s in samples:
        acc = (acc << depth) | s
        n += depth
        if n == 8:
            out.append(acc)
            acc = n = 0
    if n:
        out.append(acc << (8 - n))
    return bytes(out)


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _filter(ft, line, prev, bpp):
    out = bytearray(len(line))
    for i, x in enumerate(line):
        a = line[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        out[i] = (x - (0, a, b, (a + b) >> 1, _paeth(a, b, c))[ft]) & 255
    return bytes(out)


def _png(w, h, ct, depth, pixels, interlace, plte=None, trns=None):
    """A PNG from ``pixels[y][x]`` (a tuple of samples per pixel)."""
    bpp = max(1, CHANNELS[ct] * depth // 8)
    passes = ADAM7 if interlace else ((0, 0, 1, 1),)
    raw, ft = b"", 0
    for x0, y0, dx, dy in passes:
        rows = [[pixels[y][x] for x in range(x0, w, dx)] for y in range(y0, h, dy)]
        rows = [r for r in rows if r]
        prev = None
        for row in rows:
            line = _pack([s for px in row for s in px], depth)
            if prev is None:
                prev = bytes(len(line))
            raw += bytes([ft]) + _filter(ft, line, prev, bpp)
            prev = line
            ft = (ft + 1) % 5                      # every filter, in every pass
    out = SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ct, 0, 0, interlace))
    if plte is not None:
        out += _chunk(b"PLTE", plte)
    if trns is not None:
        out += _chunk(b"tRNS", trns)
    return out + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def _random_pixels(w, h, channels, top, seed):
    rnd = random.Random(seed)
    return [[tuple(rnd.randrange(top) for _ in range(channels)) for _ in range(w)]
            for _ in range(h)]


class TestInterlacedPng(unittest.TestCase):
    SIZES = ((1, 1), (2, 3), (5, 5), (8, 8), (9, 7), (3, 17), (17, 33))

    def _same(self, ct, depth, top, **kw):
        for w, h in self.SIZES:
            with self.subTest(colour_type=ct, depth=depth, size=(w, h)):
                px = _random_pixels(w, h, CHANNELS[ct], top, w * 100 + h)
                plain = decode_png(_png(w, h, ct, depth, px, 0, **kw))
                laced = decode_png(_png(w, h, ct, depth, px, 1, **kw))
                self.assertEqual((laced.w, laced.h), (w, h))
                self.assertEqual(laced.data, plain.data)

    def test_rgb_and_rgba(self):
        self._same(2, 8, 256)
        self._same(6, 8, 256)
        self._same(2, 16, 65536)

    def test_grey_at_every_depth(self):
        for depth in (1, 2, 4, 8, 16):
            self._same(0, depth, 1 << depth)

    def test_grey_alpha(self):
        self._same(4, 8, 256)

    def test_palette_with_transparency(self):
        plte = bytes(range(30, 30 + 4 * 3))
        self._same(3, 2, 4, plte=plte, trns=bytes([0, 99]))
        self._same(3, 8, 4, plte=plte)

    def test_against_pixels_worked_out_here(self):
        px = _random_pixels(9, 7, 3, 256, 5)
        got = decode_png(_png(9, 7, 2, 8, px, 1))
        want = b"".join(bytes(p) + bytes([255]) for row in px for p in row)
        self.assertEqual(got.data, want)

    def test_truncated_interlaced_data(self):
        px = _random_pixels(9, 7, 3, 256, 5)
        good = _png(9, 7, 2, 8, px, 1)
        # the header promises 9x7; give it the passes of a 9x3 picture
        small = _png(9, 3, 2, 8, px[:3], 1)
        idat_at = small.index(b"IDAT") - 4
        head = good[:good.index(b"IDAT") - 4]
        with self.assertRaises(ImageError):
            decode_png(head + small[idat_at:])

    def test_an_unknown_interlace_method_is_refused(self):
        px = _random_pixels(2, 2, 3, 256, 1)
        with self.assertRaises(ImageError):
            decode_png(_png(2, 2, 2, 8, px, 2))


# --------------------------------------------------------------------------- #
# GIF
# --------------------------------------------------------------------------- #
ONE_PIXEL_GIF = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c"
    "00000000010001000002024401003b")


def _lzw(indices, min_code):
    """A plain GIF LZW encoder: codes start at ``min_code + 1`` bits, grow
    when the table needs it, and the table is cleared when it is full."""
    clear, eoi = 1 << min_code, (1 << min_code) + 1
    out, acc, bits = bytearray(), 0, 0

    def emit(code, size):
        nonlocal acc, bits
        acc |= code << bits
        bits += size
        while bits >= 8:
            out.append(acc & 255)
            acc >>= 8
            bits -= 8

    def fresh():
        return {bytes([i]): i for i in range(clear)}, eoi + 1, min_code + 1

    table, nxt, size = fresh()
    emit(clear, size)
    w = b""
    for k in indices:
        wk = w + bytes([k])
        if wk in table:
            w = wk
            continue
        emit(table[w], size)
        if nxt < 4096:
            table[wk] = nxt
            nxt += 1
            if nxt > (1 << size) and size < 12:
                size += 1
        else:
            emit(clear, size)
            table, nxt, size = fresh()
        w = bytes([k])
    if w:
        emit(table[w], size)
    emit(eoi, size)
    if bits:
        out.append(acc & 255)
    return bytes(out)


def _blocks(data):
    out = b""
    for i in range(0, len(data), 255):
        part = data[i:i + 255]
        out += bytes([len(part)]) + part
    return out + bytes([0])


def _gif(w, h, palette, frames, loop=False):
    """A GIF from ``frames``: dicts with ``rows`` (index rows), and optional
    ``at`` (left, top), ``delay`` (1/100 s), ``transparent``, ``disposal``,
    ``interlace``, ``palette`` (a local one)."""
    bits = max(1, (len(palette) - 1).bit_length())
    table = b"".join(bytes(c) for c in palette) + bytes(3 * ((1 << bits) - len(palette)))
    out = b"GIF89a" + struct.pack("<HHBBB", w, h, 0x80 | (bits - 1), 0, 0) + table
    if loop:
        out += bytes([0x21, 0xFF, 11]) + b"NETSCAPE2.0" + bytes([3, 1, 0, 0, 0])
    for f in frames:
        rows = f["rows"]
        fw, fh = len(rows[0]), len(rows)
        left, top = f.get("at", (0, 0))
        tr = f.get("transparent")
        out += bytes([0x21, 0xF9, 4, (f.get("disposal", 0) << 2) | (1 if tr is not None else 0)])
        out += struct.pack("<HB", f.get("delay", 0), tr or 0) + bytes([0])
        flags, local = 0, b""
        if f.get("palette"):
            lp = f["palette"]
            lbits = max(1, (len(lp) - 1).bit_length())
            flags |= 0x80 | (lbits - 1)
            local = b"".join(bytes(c) for c in lp) + bytes(3 * ((1 << lbits) - len(lp)))
            code_bits = lbits
        else:
            code_bits = bits
        order = list(range(fh))
        if f.get("interlace"):
            flags |= 0x40
            order = ([y for y in range(0, fh, 8)] + [y for y in range(4, fh, 8)]
                     + [y for y in range(2, fh, 4)] + [y for y in range(1, fh, 2)])
        indices = [i for y in order for i in rows[y]]
        min_code = max(2, code_bits)
        out += bytes([0x2C]) + struct.pack("<HHHHB", left, top, fw, fh, flags) + local
        out += bytes([min_code]) + _blocks(_lzw(indices, min_code))
    return out + bytes([0x3B])


PAL = [(0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255)]


def _px(bmp, x, y):
    return bmp.pixel(x, y)


class TestGifFromTk(unittest.TestCase):
    def _load(self, name):
        with open(os.path.join(FIXTURES, name), "rb") as f:
            return decode_gif(f.read())

    def test_sixteen_colour_bars(self):
        bmp = self._load("tk_bars_16x4.gif")
        self.assertEqual((bmp.w, bmp.h), (16, 4))
        for y in range(4):
            for x in range(16):
                v = (x * 17) % 256
                self.assertEqual(_px(bmp, x, y), (v, v, 255 - x * 17, 255), (x, y))

    def test_gradient_whose_codes_grow(self):
        bmp = self._load("tk_grad_32x16.gif")
        self.assertEqual((bmp.w, bmp.h), (32, 16))
        for y in range(16):
            for x in range(32):
                self.assertEqual(_px(bmp, x, y),
                                 ((x // 4) * 36, (y // 2) * 36, 128, 255), (x, y))

    def test_noise_that_fills_and_resets_the_code_table(self):
        bmp = self._load("tk_noise_96x80.gif")
        self.assertEqual((bmp.w, bmp.h), (96, 80))
        for y in range(80):
            for x in range(96):
                v = (x * 73856093 ^ y * 19349663) & 0xFFFFFF
                want = ((v % 6) * 51, (v // 6 % 6) * 51, (v // 36 % 6) * 51, 255)
                if _px(bmp, x, y) != want:
                    self.fail("pixel %r is %r, want %r" % ((x, y), _px(bmp, x, y), want))

    def test_the_classic_one_pixel_file(self):
        bmp = decode_gif(ONE_PIXEL_GIF)
        self.assertEqual((bmp.w, bmp.h), (1, 1))
        self.assertEqual(_px(bmp, 0, 0)[3], 0)              # index 0 is transparent


class TestGifFrames(unittest.TestCase):
    def test_a_still_picture(self):
        data = _gif(3, 2, PAL, [{"rows": [[0, 1, 2], [3, 2, 1]]}])
        bmp = decode_gif(data)
        self.assertEqual([_px(bmp, x, y)[:3] for y in range(2) for x in range(3)],
                         [PAL[i] for i in (0, 1, 2, 3, 2, 1)])
        self.assertEqual(len(decode_gif_frames(data)), 1)

    def test_this_files_encoder_agrees_with_tk(self):
        rnd = random.Random(4)
        pal = [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(256)]
        rows = [[rnd.randrange(256) for _ in range(70)] for _ in range(70)]
        bmp = decode_gif(_gif(70, 70, pal, [{"rows": rows}]))
        self.assertEqual(bmp.data, b"".join(bytes(pal[i]) + bytes([255])
                                            for row in rows for i in row))

    def test_frames_delays_and_transparency(self):
        red = [[1, 1], [1, 1]]
        data = _gif(2, 2, PAL, [
            {"rows": red, "delay": 10},
            {"rows": [[2]], "at": (1, 1), "delay": 25},
            {"rows": [[0, 3], [3, 0]], "transparent": 0, "delay": 5}], loop=True)
        frames = decode_gif_frames(data)
        self.assertEqual([round(d, 2) for _b, d in frames], [0.1, 0.25, 0.05])
        f0, f1, f2 = (b for b, _d in frames)
        self.assertEqual(_px(f0, 1, 1)[:3], PAL[1])
        self.assertEqual(_px(f1, 1, 1)[:3], PAL[2])          # the patch
        self.assertEqual(_px(f1, 0, 0)[:3], PAL[1])          # the rest kept
        self.assertEqual(_px(f2, 0, 0)[:3], PAL[1])          # transparent: shows through
        self.assertEqual(_px(f2, 1, 0)[:3], PAL[3])
        self.assertEqual(_px(f2, 1, 1)[:3], PAL[2])

    def test_disposal_to_background_and_to_previous(self):
        base = [[1, 1], [1, 1]]
        data = _gif(2, 2, PAL, [
            {"rows": base},
            {"rows": [[2]], "at": (0, 0), "disposal": 2},      # cleared afterwards
            {"rows": [[3]], "at": (1, 1), "disposal": 3},      # undone afterwards
            {"rows": [[0]], "at": (1, 0)}])
        f0, f1, f2, f3 = (b for b, _d in decode_gif_frames(data))
        self.assertEqual(_px(f1, 0, 0)[:3], PAL[2])
        self.assertEqual(_px(f2, 0, 0)[3], 0)                 # frame 1's area cleared
        self.assertEqual(_px(f2, 1, 1)[:3], PAL[3])
        self.assertEqual(_px(f3, 1, 1)[:3], PAL[1])           # frame 2 undone
        self.assertEqual(_px(f3, 1, 0)[:3], PAL[0])

    def test_interlaced_rows(self):
        rows = [[y % 4] * 3 for y in range(11)]
        bmp = decode_gif(_gif(3, 11, PAL, [{"rows": rows, "interlace": True}]))
        self.assertEqual([_px(bmp, 0, y)[:3] for y in range(11)],
                         [PAL[y % 4] for y in range(11)])

    def test_a_local_colour_table(self):
        local = [(9, 9, 9), (7, 7, 7)]
        bmp = decode_gif(_gif(2, 1, PAL, [{"rows": [[0, 1]], "palette": local}]))
        self.assertEqual([_px(bmp, x, 0)[:3] for x in range(2)], local)

    def test_a_frame_reaching_past_the_canvas_is_clipped(self):
        data = _gif(2, 2, PAL, [{"rows": [[1, 2, 3], [3, 2, 1], [1, 1, 1]], "at": (1, 1)}])
        bmp = decode_gif(data)
        self.assertEqual(_px(bmp, 1, 1)[:3], PAL[1])
        self.assertEqual(_px(bmp, 0, 0)[3], 0)

    def test_load_and_decode_know_gif(self):
        data = _gif(2, 1, PAL, [{"rows": [[1, 2]]}, {"rows": [[3, 3]], "delay": 7}])
        self.assertEqual(_px(decode(data), 0, 0)[:3], PAL[1])
        self.assertEqual(_px(load(data), 1, 0)[:3], PAL[2])
        frames = load_frames(data)
        self.assertEqual(len(frames), 2)
        self.assertEqual(round(frames[1][1], 2), 0.07)

    def test_load_frames_of_a_still_format_is_one_frame(self):
        png = imagefmt.encode_png(imagefmt.Bitmap.solid(2, 2, (1, 2, 3)))
        frames = load_frames(png)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][1], 0)
        self.assertEqual(frames[0][0].pixel(0, 0), (1, 2, 3, 255))


class TestGifHostileInput(unittest.TestCase):
    def setUp(self):
        self.good = _gif(3, 2, PAL, [{"rows": [[0, 1, 2], [3, 2, 1]]}])

    def test_truncated_anywhere(self):
        for cut in range(len(self.good) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(ImageError):
                    decode_gif(self.good[:cut])

    def test_bad_signature_and_sizes(self):
        for bad in (b"GIF90a" + self.good[6:], b"",
                    self.good[:6] + struct.pack("<HH", 0, 2) + self.good[10:],
                    self.good[:6] + struct.pack("<HH", 60000, 60000) + self.good[10:]):
            with self.assertRaises(ImageError):
                decode_gif(bad)

    def test_no_image_at_all(self):
        with self.assertRaises(ImageError):
            decode_gif(b"GIF89a" + struct.pack("<HHBBB", 2, 2, 0, 0, 0) + bytes([0x3B]))

    def test_random_damage_never_escapes_as_another_error(self):
        rnd = random.Random(11)
        rows = [[rnd.randrange(4) for _ in range(20)] for _ in range(20)]
        good = _gif(20, 20, PAL, [{"rows": rows}, {"rows": rows, "transparent": 1}])
        for _ in range(400):
            data = bytearray(good)
            for _ in range(rnd.randrange(1, 6)):
                data[rnd.randrange(6, len(data))] = rnd.randrange(256)
            try:
                decode_gif_frames(bytes(data))
            except ImageError as e:
                self.assertTrue(all(32 <= ord(c) < 127 for c in str(e)), repr(str(e)))

    def test_frames_larger_than_the_canvas_count_by_what_is_decoded(self):
        # a 1 x 1 canvas with frames of 30 x 30: almost nothing is kept, but
        # every frame costs 900 decoded pixels
        saved = imagefmt.MAX_PIXELS
        imagefmt.MAX_PIXELS = 1000
        try:
            big = [[1] * 30 for _ in range(30)]
            ok = _gif(1, 1, PAL, [{"rows": big}] * 4)           # 3600 <= 4000
            self.assertEqual(len(decode_gif_frames(ok)), 4)
            with self.assertRaises(ImageError):
                decode_gif_frames(_gif(1, 1, PAL, [{"rows": big}] * 5))
        finally:
            imagefmt.MAX_PIXELS = saved

    def test_the_number_of_frames_is_capped(self):
        saved = imagefmt.MAX_FRAMES
        imagefmt.MAX_FRAMES = 6
        try:
            one = {"rows": [[1]]}
            self.assertEqual(len(decode_gif_frames(_gif(1, 1, PAL, [one] * 6))), 6)
            with self.assertRaises(ImageError):
                decode_gif_frames(_gif(1, 1, PAL, [one] * 7))
        finally:
            imagefmt.MAX_FRAMES = saved
        self.assertGreaterEqual(imagefmt.MAX_FRAMES, 1000)

    def test_an_animation_cannot_ask_for_unbounded_memory(self):
        saved = imagefmt.MAX_PIXELS
        imagefmt.MAX_PIXELS = 20
        try:
            data = _gif(3, 2, PAL, [{"rows": [[0, 1, 2], [3, 2, 1]]}] * 20)
            with self.assertRaises(ImageError):
                decode_gif_frames(data)
            self.assertEqual(decode_gif(data).w, 3)          # the first frame alone is fine
        finally:
            imagefmt.MAX_PIXELS = saved


if __name__ == "__main__":
    unittest.main()
