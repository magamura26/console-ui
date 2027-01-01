"""
``console_ui.imagefmt``: PNG / BMP / PNM decoding with the standard library,
the PNG encoder, and ``Bitmap`` scaling.

The PNG fixtures are built here by an encoder of the test's own (every
colour type, bit depth and filter), so the decoder is never checked against
itself. Hostile input must end in ``ImageError``, nothing else.
"""
import os
import random
import struct
import sys
import tempfile
import time
import unittest
import zlib
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import imagefmt  # noqa: E402
from console_ui.imagefmt import (Bitmap, ImageError, decode, decode_bmp,  # noqa: E402
                                 decode_png, decode_pnm, encode_png, load)

SIG = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _chunk(kind, body):
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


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
        pred = (0, a, b, (a + b) >> 1, _paeth(a, b, c))[ft]
        out[i] = (x - pred) & 255
    return bytes(out)


def _png(w, h, ct, depth, rows, filters=(0,), plte=None, trns=None,
         interlace=0, idat_parts=1):
    """A PNG from raw (unfiltered) scanlines ``rows``."""
    bpp = max(1, CHANNELS.get(ct, 3) * depth // 8)
    prev = bytes(len(rows[0])) if rows else b""
    raw = b""
    for y, line in enumerate(rows):
        ft = filters[y % len(filters)]
        raw += bytes([ft]) + _filter(ft, line, prev, bpp)
        prev = line
    z = zlib.compress(raw)
    out = SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ct, 0, 0, interlace))
    if plte is not None:
        out += _chunk(b"PLTE", plte)
    if trns is not None:
        out += _chunk(b"tRNS", trns)
    step = max(1, len(z) // idat_parts)
    for i in range(0, len(z), step):
        out += _chunk(b"IDAT", z[i:i + step])
    return out + _chunk(b"IEND", b"")


def _pack(samples, depth):
    """Pack ``samples`` (ints) into bytes, ``depth`` bits each, MSB first."""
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


def _rgba(pixels):
    return b"".join(bytes(p) for p in pixels)


class TestPngColourTypes(unittest.TestCase):
    W, H = 5, 3

    def _samples(self, n, depth, seed):
        rnd = random.Random(seed)
        return [rnd.randrange(1 << depth) for _ in range(n)]

    def _to8(self, v, depth):
        return v >> 8 if depth == 16 else v * 255 // ((1 << depth) - 1)

    def test_grey(self):
        for depth in (1, 2, 4, 8, 16):
            with self.subTest(depth=depth):
                s = self._samples(self.W * self.H, depth, depth)
                rows = [_pack(s[y * self.W:(y + 1) * self.W], depth) for y in range(self.H)]
                bmp = decode_png(_png(self.W, self.H, 0, depth, rows))
                want = _rgba((self._to8(v, depth),) * 3 + (255,) for v in s)
                self.assertEqual((bmp.w, bmp.h, bmp.data), (self.W, self.H, want))

    def test_rgb(self):
        for depth in (8, 16):
            with self.subTest(depth=depth):
                s = self._samples(self.W * self.H * 3, depth, 20 + depth)
                rows = [_pack(s[y * self.W * 3:(y + 1) * self.W * 3], depth)
                        for y in range(self.H)]
                bmp = decode_png(_png(self.W, self.H, 2, depth, rows))
                v = [self._to8(x, depth) for x in s]
                want = _rgba((v[i], v[i + 1], v[i + 2], 255) for i in range(0, len(v), 3))
                self.assertEqual(bmp.data, want)

    def test_palette(self):
        plte = bytes(range(10, 10 + 16 * 3))
        for depth in (1, 2, 4, 8):
            with self.subTest(depth=depth):
                top = min(16, 1 << depth)
                rnd = random.Random(40 + depth)
                s = [rnd.randrange(top) for _ in range(self.W * self.H)]
                rows = [_pack(s[y * self.W:(y + 1) * self.W], depth) for y in range(self.H)]
                bmp = decode_png(_png(self.W, self.H, 3, depth, rows, plte=plte))
                want = _rgba((plte[i * 3], plte[i * 3 + 1], plte[i * 3 + 2], 255) for i in s)
                self.assertEqual(bmp.data, want)

    def test_palette_with_transparency(self):
        plte = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255])
        rows = [bytes([0, 1, 2])]
        bmp = decode_png(_png(3, 1, 3, 8, rows, plte=plte, trns=bytes([0, 128])))
        self.assertEqual(bmp.data, _rgba([(255, 0, 0, 0), (0, 255, 0, 128), (0, 0, 255, 255)]))

    def test_grey_alpha(self):
        for depth in (8, 16):
            with self.subTest(depth=depth):
                s = self._samples(self.W * self.H * 2, depth, 60 + depth)
                rows = [_pack(s[y * self.W * 2:(y + 1) * self.W * 2], depth)
                        for y in range(self.H)]
                bmp = decode_png(_png(self.W, self.H, 4, depth, rows))
                v = [self._to8(x, depth) for x in s]
                want = _rgba((v[i], v[i], v[i], v[i + 1]) for i in range(0, len(v), 2))
                self.assertEqual(bmp.data, want)

    def test_rgba(self):
        for depth in (8, 16):
            with self.subTest(depth=depth):
                s = self._samples(self.W * self.H * 4, depth, 80 + depth)
                rows = [_pack(s[y * self.W * 4:(y + 1) * self.W * 4], depth)
                        for y in range(self.H)]
                bmp = decode_png(_png(self.W, self.H, 6, depth, rows))
                self.assertEqual(bmp.data, bytes(self._to8(x, depth) for x in s))

    def test_colour_key_transparency(self):
        grey = decode_png(_png(3, 1, 0, 8, [bytes([5, 9, 5])], trns=struct.pack(">H", 5)))
        self.assertEqual([grey.pixel(x, 0)[3] for x in range(3)], [0, 255, 0])
        rgb = decode_png(_png(2, 1, 2, 8, [bytes([1, 2, 3, 1, 2, 4])],
                              trns=struct.pack(">HHH", 1, 2, 3)))
        self.assertEqual([rgb.pixel(x, 0) for x in range(2)], [(1, 2, 3, 0), (1, 2, 4, 255)])


class TestPngFilters(unittest.TestCase):
    def _random_rows(self, w, h, channels, seed):
        rnd = random.Random(seed)
        return [bytes(rnd.randrange(256) for _ in range(w * channels)) for _ in range(h)]

    def test_every_filter_type(self):
        for ct, channels in ((2, 3), (6, 4), (0, 1)):
            rows = self._random_rows(9, 7, channels, ct)
            plain = decode_png(_png(9, 7, ct, 8, rows)).data
            for ft in range(5):
                with self.subTest(colour_type=ct, filter=ft):
                    self.assertEqual(decode_png(_png(9, 7, ct, 8, rows, filters=(ft,))).data,
                                     plain)

    def test_a_different_filter_on_every_row(self):
        rows = self._random_rows(11, 10, 4, 99)
        got = decode_png(_png(11, 10, 6, 8, rows, filters=(4, 2, 1, 3, 0)))
        self.assertEqual(got.data, b"".join(rows))

    def test_sixteen_bit_filters_step_by_whole_pixels(self):
        rows = self._random_rows(6, 4, 8, 5)             # RGBA16: 8 bytes a pixel
        got = decode_png(_png(6, 4, 6, 16, rows, filters=(1, 4, 3, 2)))
        self.assertEqual(got.data, b"".join(r[0::2] for r in rows))

    def test_image_data_split_over_chunks(self):
        rows = self._random_rows(20, 20, 3, 3)
        one = decode_png(_png(20, 20, 2, 8, rows))
        many = decode_png(_png(20, 20, 2, 8, rows, idat_parts=7))
        self.assertEqual(one.data, many.data)


class TestPngEncoder(unittest.TestCase):
    def test_round_trip(self):
        rnd = random.Random(1)
        bmp = Bitmap(13, 9, bytes(rnd.randrange(256) for _ in range(13 * 9 * 4)))
        again = decode_png(encode_png(bmp))
        self.assertEqual((again.w, again.h, again.data), (13, 9, bmp.data))

    def test_output_is_a_png(self):
        data = encode_png(Bitmap(1, 1, bytes([1, 2, 3, 4])))
        self.assertTrue(data.startswith(SIG))
        self.assertEqual(data[12:16], b"IHDR")
        self.assertEqual(data[-8:-4], b"IEND")

    def test_an_empty_bitmap_is_refused(self):
        with self.assertRaises(ImageError):
            encode_png(Bitmap(0, 0, b""))


class TestPngHostileInput(unittest.TestCase):
    def setUp(self):
        self.rows = [bytes(range(12)), bytes(range(12, 24))]
        self.good = _png(4, 2, 2, 8, self.rows)

    def _bad(self, data):
        with self.assertRaises(ImageError):
            decode_png(data)

    def test_the_good_one_decodes(self):
        self.assertEqual(decode_png(self.good).w, 4)

    def test_bad_signature(self):
        self._bad(b"NOPE" + self.good[4:])
        self._bad(b"")

    def test_truncated_anywhere(self):
        for cut in range(len(self.good) - 13):           # keeps IEND out of reach
            with self.subTest(cut=cut):
                self._bad(self.good[:cut])

    def test_bad_crc(self):
        data = bytearray(self.good)
        data[20] ^= 0xFF                                 # inside IHDR
        self._bad(bytes(data))

    def test_a_hostile_chunk_name_cannot_carry_control_bytes(self):
        # ESC [ 2 J as a chunk type, with a wrong checksum: the name ends up
        # in the message, and messages get drawn on a terminal.
        evil = struct.pack(">I", 0) + bytes([27]) + b"[2J" + struct.pack(">I", 0)
        data = self.good[:33] + evil + self.good[33:]
        with self.assertRaises(ImageError) as cm:
            decode_png(data)
        msg = str(cm.exception)
        self.assertIn("checksum", msg)
        self.assertTrue(all(32 <= ord(c) < 127 for c in msg), repr(msg))

    def test_interlace_flag_with_plain_scanlines_is_damaged_data(self):
        # the header says Adam7 but the data is laid out row by row
        self._bad(_png(4, 2, 2, 8, self.rows, interlace=1))

    def test_zero_size(self):
        self._bad(_png(0, 2, 2, 8, self.rows))
        self._bad(_png(4, 0, 2, 8, []))

    def test_too_many_pixels(self):
        self._bad(_png(5000, 5000, 2, 8, [b""]))

    def test_the_pixel_limit_is_configurable(self):
        saved = imagefmt.MAX_PIXELS
        imagefmt.MAX_PIXELS = 7
        try:
            self._bad(self.good)
        finally:
            imagefmt.MAX_PIXELS = saved

    def test_bad_filter_byte(self):
        raw = b"\x07" + self.rows[0] + b"\x00" + self.rows[1]
        self._bad(SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 2, 8, 2, 0, 0, 0))
                  + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))

    def test_too_little_image_data(self):
        self._bad(_png(4, 5, 2, 8, self.rows))          # header says 5 rows, data has 2

    def test_corrupt_image_data(self):
        self._bad(SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 2, 8, 2, 0, 0, 0))
                  + _chunk(b"IDAT", b"this is not zlib") + _chunk(b"IEND", b""))

    def test_no_image_data(self):
        self._bad(SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 2, 8, 2, 0, 0, 0))
                  + _chunk(b"IEND", b""))

    def test_no_header(self):
        self._bad(SIG + _chunk(b"IDAT", zlib.compress(b"\x00" * 26)) + _chunk(b"IEND", b""))

    def test_a_second_header_is_refused(self):
        # A caller that checks the size first reads the first header. The
        # decoder must not go on with another one, larger or the same.
        good = _png(2, 2, 6, 8, [bytes(8)] * 2)
        first = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        end = good.index(b"IDAT") - 4
        again = good[8:end]
        for data in (good[:8] + first + good[8:], good[:end] + again + good[end:],
                     good[:-12] + first + good[-12:]):
            with self.assertRaisesRegex(imagefmt.ImageError, "^PNG file has two headers$"):
                imagefmt.decode_png(data)

    def test_the_header_comes_first(self):
        good = _png(2, 2, 6, 8, [bytes(8)] * 2)
        with self.assertRaisesRegex(imagefmt.ImageError, "does not start with a header"):
            imagefmt.decode_png(good[:8] + _chunk(b"tEXt", b"a") + good[8:])

    def test_bad_depth_for_the_colour_type(self):
        self._bad(_png(4, 2, 2, 4, self.rows))          # RGB is 8 or 16 bit
        self._bad(_png(4, 2, 5, 8, self.rows))          # no colour type 5

    def test_palette_image_without_a_palette(self):
        self._bad(_png(3, 1, 3, 8, [bytes([0, 1, 2])]))

    def test_random_garbage_never_escapes_as_another_error(self):
        rnd = random.Random(7)
        for n in range(300):
            data = bytearray(self.good)
            for _ in range(rnd.randrange(1, 6)):
                data[rnd.randrange(8, len(data))] = rnd.randrange(256)
            try:
                decode_png(bytes(data))
            except ImageError as e:
                self.assertTrue(all(32 <= ord(c) < 127 for c in str(e)), repr(str(e)))


def _bmp(w, h, bpp, rows, top_down=False, compression=0, masks=None):
    """A BMP from ``rows`` of (r, g, b[, a]) tuples, top row first."""
    step = bpp // 8
    pad = (-(w * step)) % 4
    body = b""
    for row in (rows if top_down else rows[::-1]):
        for p in row:
            body += bytes([p[2], p[1], p[0]]) + (bytes([p[3]]) if step == 4 else b"")
        body += bytes(pad)
    extra = struct.pack("<III", *masks) if masks else b""
    off = 14 + 40 + len(extra)
    head = b"BM" + struct.pack("<IHHI", off + len(body), 0, 0, off)
    dib = struct.pack("<IiiHHIIiiII", 40, w, -h if top_down else h, 1, bpp,
                      compression, len(body), 2835, 2835, 0, 0)
    return head + dib + extra + body


class TestBmp(unittest.TestCase):
    ROWS = [[(255, 0, 0), (0, 255, 0), (0, 0, 255)],
            [(1, 2, 3), (4, 5, 6), (7, 8, 9)]]

    def _want(self, alpha=255):
        return _rgba(p[:3] + (alpha,) for row in self.ROWS for p in row)

    def test_24_bit_bottom_up_with_row_padding(self):
        bmp = decode_bmp(_bmp(3, 2, 24, self.ROWS))
        self.assertEqual((bmp.w, bmp.h, bmp.data), (3, 2, self._want()))

    def test_24_bit_top_down(self):
        self.assertEqual(decode_bmp(_bmp(3, 2, 24, self.ROWS, top_down=True)).data,
                         self._want())

    def test_32_bit_keeps_alpha(self):
        rows = [[p + (40 + i,) for i, p in enumerate(row)] for row in self.ROWS]
        got = decode_bmp(_bmp(3, 2, 32, rows))
        self.assertEqual(got.data, _rgba(p for row in rows for p in row))

    def test_32_bit_with_an_unused_alpha_byte_is_opaque(self):
        rows = [[p + (0,) for p in row] for row in self.ROWS]
        self.assertEqual(decode_bmp(_bmp(3, 2, 32, rows)).data, self._want())

    def test_32_bit_bitfields_with_the_usual_masks(self):
        rows = [[p + (200,) for p in row] for row in self.ROWS]
        got = decode_bmp(_bmp(3, 2, 32, rows, compression=3,
                              masks=(0xFF0000, 0xFF00, 0xFF)))
        self.assertEqual(got.data, _rgba(p for row in rows for p in row))

    def test_unsupported_variants_are_refused(self):
        good = _bmp(3, 2, 24, self.ROWS)
        for bad in (_bmp(3, 2, 24, self.ROWS, compression=1),          # RLE
                    _bmp(3, 2, 32, [[p + (1,) for p in r] for r in self.ROWS],
                         compression=3, masks=(0xFF, 0xFF00, 0xFF0000)),
                    good[:14] + struct.pack("<I", 12) + good[18:],      # OS/2 header
                    good[:28] + struct.pack("<H", 8) + good[30:],       # 8 bit
                    good[:40], good[:-4], b"BM"):
            with self.assertRaises(ImageError):
                decode_bmp(bad)

    def test_missing_padding_after_the_last_row_is_tolerated(self):
        good = _bmp(3, 2, 24, self.ROWS)                 # 3 padding bytes a row
        self.assertEqual(decode_bmp(good[:-3]).data, self._want())

    def test_zero_and_huge_sizes_are_refused(self):
        good = _bmp(3, 2, 24, self.ROWS)
        for w, h in ((0, 2), (3, 0), (60000, 60000)):
            with self.assertRaises(ImageError):
                decode_bmp(good[:18] + struct.pack("<ii", w, h) + good[26:])


class TestPnm(unittest.TestCase):
    def test_p6(self):
        raster = bytes(range(18))
        bmp = decode_pnm(b"P6\n3 2\n255\n" + raster)
        want = _rgba((raster[i], raster[i + 1], raster[i + 2], 255) for i in range(0, 18, 3))
        self.assertEqual((bmp.w, bmp.h, bmp.data), (3, 2, want))

    def test_p5(self):
        bmp = decode_pnm(b"P5 2 2 255\n" + bytes([0, 64, 128, 255]))
        self.assertEqual(bmp.data, _rgba((v, v, v, 255) for v in (0, 64, 128, 255)))

    def test_comments_and_odd_whitespace_in_the_header(self):
        bmp = decode_pnm(b"P5\n# made by hand\n2\t1\n# another\n255\n" + bytes([7, 9]))
        self.assertEqual((bmp.w, bmp.h), (2, 1))
        self.assertEqual(bmp.pixel(1, 0), (9, 9, 9, 255))

    def test_a_smaller_maxval_is_scaled_up(self):
        bmp = decode_pnm(b"P5 3 1 15\n" + bytes([0, 5, 15]))
        self.assertEqual([bmp.pixel(x, 0)[0] for x in range(3)], [0, 85, 255])

    def test_two_byte_samples(self):
        bmp = decode_pnm(b"P5 2 1 65535\n" + struct.pack(">HH", 0, 65535))
        self.assertEqual([bmp.pixel(x, 0)[0] for x in range(2)], [0, 255])

    def test_bad_files_are_refused(self):
        for bad in (b"P6\n3 2\n255\n" + bytes(17), b"P6\n3 2\n", b"P6\n0 2\n255\n",
                    b"P6\n3 x\n255\n" + bytes(18), b"P6 3 2 0\n" + bytes(18),
                    b"P6 3 2 70000\n" + bytes(18), b"P3\n1 1\n255\n0 0 0\n",
                    b"P6 60000 60000 255\n"):
            with self.assertRaises(ImageError, msg=repr(bad[:16])):
                decode_pnm(bad)


class TestLoadAndSniff(unittest.TestCase):
    def setUp(self):
        self.bmp = Bitmap(2, 1, bytes([1, 2, 3, 255, 4, 5, 6, 255]))

    def test_decode_picks_the_format(self):
        self.assertEqual(decode(encode_png(self.bmp)).data, self.bmp.data)
        self.assertEqual(decode(_bmp(2, 1, 24, [[(1, 2, 3), (4, 5, 6)]])).data, self.bmp.data)
        self.assertEqual(decode(b"P6 2 1 255\n" + bytes([1, 2, 3, 4, 5, 6])).data,
                         self.bmp.data)

    def test_unknown_and_unsupported_formats(self):
        for data, word in ((b"\xff\xd8\xff\xe0 JFIF", "JPEG"), (b"GIF89a....", "GIF"),
                           (b"whatever this is", "unknown"), (b"", "unknown")):
            with self.assertRaises(ImageError) as cm:
                decode(data)
            self.assertIn(word, str(cm.exception))

    def test_load_takes_bytes_a_path_or_a_bitmap(self):
        png = encode_png(self.bmp)
        self.assertEqual(load(png).data, self.bmp.data)
        self.assertEqual(load(bytearray(png)).data, self.bmp.data)
        self.assertIs(load(self.bmp), self.bmp)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pic.png")
            with open(path, "wb") as f:
                f.write(png)
            self.assertEqual(load(path).data, self.bmp.data)

    def test_a_missing_file_is_an_image_error(self):
        with self.assertRaises(ImageError):
            load(os.path.join(REPO, "no", "such", "file.png"))
        with self.assertRaises(ImageError):
            load(12345)


class TestBitmap(unittest.TestCase):
    def test_data_must_match_the_size(self):
        with self.assertRaises(ImageError):
            Bitmap(2, 2, bytes(15))
        with self.assertRaises(ImageError):
            Bitmap(-1, 2, b"")

    def test_pixel_and_opaque(self):
        bmp = Bitmap(2, 1, bytes([1, 2, 3, 255, 4, 5, 6, 7]))
        self.assertEqual(bmp.pixel(1, 0), (4, 5, 6, 7))
        self.assertFalse(bmp.opaque())
        self.assertTrue(Bitmap(1, 1, bytes([0, 0, 0, 255])).opaque())

    def test_solid(self):
        bmp = Bitmap.solid(3, 2, (9, 8, 7))
        self.assertEqual(bmp.data, bytes([9, 8, 7, 255]) * 6)
        self.assertEqual(Bitmap.solid(1, 1, (1, 2, 3, 4)).data, bytes([1, 2, 3, 4]))

    def test_crop(self):
        bmp = Bitmap(3, 3, bytes(v for i in range(9) for v in (i, i, i, 255)))
        cut = bmp.crop(1, 1, 2, 2)
        self.assertEqual((cut.w, cut.h), (2, 2))
        self.assertEqual([cut.pixel(x, y)[0] for y in range(2) for x in range(2)], [4, 5, 7, 8])
        clipped = bmp.crop(2, 2, 5, 5)
        self.assertEqual((clipped.w, clipped.h, clipped.pixel(0, 0)[0]), (1, 1, 8))

    def test_scaling_down_averages(self):
        bmp = Bitmap(2, 2, _rgba([(0, 0, 0, 255), (100, 40, 0, 255),
                                  (200, 0, 80, 255), (100, 0, 0, 255)]))
        self.assertEqual(bmp.scaled(1, 1).data, bytes([100, 10, 20, 255]))

    def test_scaling_up_repeats(self):
        one = Bitmap(1, 1, bytes([9, 8, 7, 255]))
        self.assertEqual(one.scaled(4, 4).data, bytes([9, 8, 7, 255]) * 16)
        two = Bitmap(2, 1, bytes([1, 1, 1, 255, 2, 2, 2, 255]))
        self.assertEqual([two.scaled(4, 1).pixel(x, 0)[0] for x in range(4)], [1, 1, 2, 2])

    def test_the_same_size_is_the_same_bitmap(self):
        bmp = Bitmap(2, 2, bytes(16))
        self.assertIs(bmp.scaled(2, 2), bmp)

    def test_each_axis_scales_on_its_own(self):
        bmp = Bitmap(4, 2, _rgba([(0, 0, 0, 255), (10, 0, 0, 255), (20, 0, 0, 255), (30, 0, 0, 255),
                                  (40, 0, 0, 255), (50, 0, 0, 255), (60, 0, 0, 255), (70, 0, 0, 255)]))
        self.assertEqual([p for p in bmp.scaled(2, 1).data[0::4]], [25, 45])
        self.assertEqual([p for p in bmp.scaled(2, 2).data[0::4]], [5, 25, 45, 65])
        self.assertEqual([p for p in bmp.scaled(4, 1).data[0::4]], [20, 30, 40, 50])
        self.assertEqual([p for p in bmp.scaled(8, 1).data[0::4]],
                         [20, 20, 30, 30, 40, 40, 50, 50])

    def test_both_pass_orders_agree(self):
        rnd = random.Random(3)
        wide = Bitmap(40, 6, bytes(rnd.randrange(256) if i % 4 != 3 else 255
                                   for i in range(40 * 6 * 4)))
        tall = Bitmap(6, 40, b"".join(wide.data[(y * 40 + x) * 4:(y * 40 + x) * 4 + 4]
                                      for x in range(40) for y in range(6)))
        a, b = wide.scaled(5, 3), tall.scaled(3, 5)
        self.assertEqual([a.pixel(x, y) for x in range(5) for y in range(3)],
                         [b.pixel(y, x) for x in range(5) for y in range(3)])

    def test_transparent_pixels_do_not_darken_the_average(self):
        bmp = Bitmap(2, 1, _rgba([(255, 0, 0, 255), (0, 0, 0, 0)]))
        self.assertEqual(bmp.scaled(1, 1).pixel(0, 0), (255, 0, 0, 128))

    def test_scaling_to_nothing(self):
        bmp = Bitmap(2, 2, bytes(16))
        self.assertEqual((bmp.scaled(0, 5).w, bmp.scaled(0, 5).h), (0, 5))
        self.assertEqual(bmp.scaled(3, 0).data, b"")


def _fixture(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", name)
    with open(path, "rb") as f:
        return f.read()


def _gif(frame, extra=b"", w=1, h=1, code_size=2):
    """A GIF of one frame with ``frame`` as its LZW data."""
    blocks = b"".join(bytes([len(frame[i:i + 255])]) + frame[i:i + 255]
                      for i in range(0, len(frame), 255))
    return (b"GIF89a" + struct.pack("<HHBBB", w, h, 0x80, 0, 0) + b"\0\0\0\xff\xff\xff" + extra
            + b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0) + bytes([code_size])
            + blocks + b"\0\x3b")


#: clear, 0, end of information (three bits each)
ONE_PIXEL = (4 | 0 << 3 | 5 << 6).to_bytes(2, "little")


def _slow_files():
    """name -> a file whose size says little about the work in it."""
    photo = _fixture("gdi_odd_33x17_q85.jpg")
    tables = (b"\3" + b"\0" * 16) * 3854
    huffman = b"\xff\xc4" + struct.pack(">H", 2 + len(tables)) + tables
    tables = (b"\3" + b"\1" * 64) * 1008
    quant = b"\xff\xdb" + struct.pack(">H", 2 + len(tables)) + tables
    side = 3000
    plain = zlib.compress(bytes(side * (side * 3 + 1)))
    clear = sum(4 << 3 * i for i in range(8)).to_bytes(3, "little")
    return {
        "png colour key": SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
        + _chunk(b"tRNS", bytes(6)) + _chunk(b"IDAT", plain) + _chunk(b"IEND", b""),
        "png empty chunks": encode_png(Bitmap(1, 1, b"abcd"))[:33]
        + _chunk(b"IDAT", b"") * 1500000,
        "gif clear codes": _gif(clear * (3 << 20)),
        "gif extensions": _gif(ONE_PIXEL, b"\x21\xfe\0" * (4 << 20)),
        "gif blocks": _gif(ONE_PIXEL, b"\x21\xfe" + b"\1x" * (6 << 20) + b"\0"),
        "jpeg huffman tables": photo[:2] + huffman * 400 + photo[2:],
        "jpeg quantisation tables": photo[:2] + quant * 600 + photo[2:],
        "jpeg stuffing": photo[:-2] + b"\xff\0" * (8 << 20) + photo[-2:],
        "jpeg lone markers": photo[:2] + b"\xff\1" * (4 << 20) + photo[2:],
        "pnm wide samples": b"P6 2500 2500 65535\n" + bytes(2500 * 2500 * 6),
    }


class TestDeadline(unittest.TestCase):
    SLOW = "^picture takes too long to decode$"

    #: with the compiled kernels, if there are any, and without
    CORES = [None] if imagefmt._core is None else [imagefmt._core, None]

    def _good_files(self):
        rnd = random.Random(5)
        for ct, depth in ((0, 1), (0, 8), (2, 8), (2, 16), (3, 4), (4, 8), (6, 8), (6, 16)):
            wide = (37 * CHANNELS[ct] * depth + 7) // 8
            rows = [bytes(rnd.randrange(256) for _ in range(wide)) for _ in range(23)]
            yield "png %d/%d" % (ct, depth), _png(
                37, 23, ct, depth, rows, filters=(0, 1, 2, 3, 4),
                plte=bytes(range(48)) if ct == 3 else None,
                trns=rows[0][:6] if ct == 2 else None)
        yield "gif", _gif(ONE_PIXEL)
        yield "jpeg", _fixture("gdi_odd_33x17_q85.jpg")
        for magic, top, size in ((b"P5", 255, 1), (b"P6", 9, 3), (b"P6", 40000, 6)):
            yield "pnm", magic + b" 11 9 %d\n" % top + bytes(
                rnd.randrange(10) for _ in range(99 * size))
        yield "bmp", _bmp(3, 2, 24, [[(1, 2, 3)] * 3] * 2)

    def test_the_deadline_stops_every_slow_file(self):
        for name, data in _slow_files().items():
            for core in self.CORES:
                if core is not None and name == "gif clear codes":
                    continue                # one kernel call, 0.05 s in all
                with self.subTest(file=name, core=core), \
                        mock.patch.object(imagefmt, "_core", core):
                    started = time.monotonic()
                    with self.assertRaisesRegex(ImageError, self.SLOW):
                        imagefmt.load_frames(data, deadline=started + 0.1)
                    # far less than the seconds they take, a busy machine allowed for
                    self.assertLess(time.monotonic() - started, 1.5)

    def test_a_far_deadline_changes_nothing(self):
        for name, data in self._good_files():
            for core in self.CORES:
                with self.subTest(file=name, core=core), \
                        mock.patch.object(imagefmt, "_core", core):
                    want = imagefmt.load_frames(data)
                    for band in (imagefmt._BAND, 200):
                        with mock.patch.object(imagefmt, "_BAND", band):
                            got = imagefmt.load_frames(data, deadline=time.monotonic() + 999)
                        self.assertEqual([(b.w, b.h, b.data, d) for b, d in got],
                                         [(b.w, b.h, b.data, d) for b, d in want])
                    bitmap = want[0][0]
                    self.assertEqual(
                        bitmap.scaled(5, 4, deadline=time.monotonic() + 999).data,
                        bitmap.scaled(5, 4).data)

    def test_a_deadline_in_the_past(self):
        past = time.monotonic() - 1
        for name, data in self._good_files():
            for fn in (load, decode, imagefmt.load_frames):
                with self.subTest(file=name, fn=fn.__name__), \
                        self.assertRaisesRegex(ImageError, self.SLOW):
                    fn(data, deadline=past)
        for fn in (decode_png, decode_bmp, decode_pnm, imagefmt.decode_gif,
                   imagefmt.decode_gif_frames, imagefmt.decode_jpeg):
            with self.assertRaisesRegex(ImageError, self.SLOW):
                fn(b"", deadline=past)
        bitmap = Bitmap.solid(9, 9, (1, 2, 3))
        with self.assertRaisesRegex(ImageError, self.SLOW):
            bitmap.scaled(3, 3, deadline=past)
        self.assertIs(load(bitmap, deadline=past), bitmap)      # nothing to decode

    def test_the_clock_is_read_inside_every_long_loop(self):
        # A clock that moves by one at every look: the deadline is the number
        # of looks, so this does not depend on the speed of the machine.
        rnd = random.Random(3)
        size = 400
        rows = [bytes(rnd.randrange(256) for _ in range(size * 4)) for _ in range(size)]
        pictures = {
            "sub": _png(size, size, 6, 8, rows, filters=(1,)),
            "paeth": _png(size, size, 6, 8, rows, filters=(4,)),
            "one long row": _png(200000, 1, 6, 8, [bytes(800000)], filters=(3,)),
            "bits": _png(8, 6000, 0, 1, [b"a"] * 6000),
        }
        for name, data in pictures.items():
            with self.subTest(file=name), mock.patch.object(imagefmt, "_core", None), \
                    mock.patch.object(imagefmt, "time") as clock:
                ticks = iter(range(10 ** 6))
                clock.monotonic.side_effect = lambda: next(ticks)
                decode(data, deadline=10 ** 6)
                looks = next(ticks)
                self.assertGreater(looks, 9)
                for stop in (looks // 3, looks - 1):
                    ticks = iter(range(10 ** 6))
                    with self.assertRaisesRegex(ImageError, self.SLOW):
                        decode(data, deadline=stop)

    def test_bands_report_the_row_of_a_bad_filter(self):
        rows = [bytes(40)] * 30
        data = _png(10, 30, 6, 8, rows)
        raw = bytearray(zlib.decompress(data[data.index(b"IDAT") + 4:-16]))
        raw[17 * 41] = 9
        bad = data[:33] + _chunk(b"IDAT", zlib.compress(bytes(raw))) + data[-12:]
        for core in self.CORES:
            for deadline in (None, time.monotonic() + 999):
                with mock.patch.object(imagefmt, "_BAND", 100), \
                        mock.patch.object(imagefmt, "_core", core), \
                        self.assertRaisesRegex(ImageError, "^PNG row 17 has filter type 9$"):
                    decode_png(bad, deadline=deadline)

    def test_marker_zero_outside_a_scan_is_refused(self):
        photo = _fixture("gdi_odd_33x17_q85.jpg")
        for at in (2, photo.index(b"\xff\xda")):
            for marker in (b"\xff\0\0\2", b"\xff\xff\0\0\2"):
                with self.assertRaisesRegex(ImageError, "marker 0 outside a scan"):
                    imagefmt.decode_jpeg(photo[:at] + marker + photo[at:])
        # Inside a scan it is a stuffed byte, as ever.
        self.assertEqual(imagefmt.decode_jpeg(photo[:-2] + b"\xff\0" + photo[-2:]).data,
                         imagefmt.decode_jpeg(photo).data)

    def test_a_pnm_header_of_endless_digits(self):
        for data in (b"P6 " + b"0" * 5000 + b"1 1 255\nabc", b"P6 " + b"9" * 10 ** 6 + b" 1 255\n"):
            with self.assertRaisesRegex(ImageError, "bad PNM header"):
                decode_pnm(data)


if __name__ == "__main__":
    unittest.main()
