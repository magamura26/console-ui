"""
``imagefmt.decode_jpeg``: baseline JPEG.

Checked three ways:

* four files written by the Windows (GDI+) JPEG encoder, each compared with
  GDI+'s own decode of the same file (``tests/fixtures/gdi_*.jpg`` and
  ``*.ref.png``); those are 4:2:0 colour files, one with odd dimensions;
* files written here by a small baseline encoder (quantisation 1, so close
  to lossless) for what GDI+ does not write: greyscale, 4:4:4, 4:2:2,
  4:1:1, restart intervals, one scan per component, 16-bit quantisation
  tables. Its Huffman tables are lifted from a GDI+ file;
* damaged and unsupported input, which must end in ``ImageError``.
"""
import math
import os
import random
import struct
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import imagefmt  # noqa: E402
from console_ui.imagefmt import ImageError, decode, decode_jpeg, decode_png, load  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
ZIGZAG = (0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33,
          40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43,
          36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53,
          60, 61, 54, 47, 55, 62, 63)


def _fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def _errors(a, b):
    """(mean, largest) absolute difference of two bitmaps' colour bytes."""
    diffs = [abs(x - y) for i, (x, y) in enumerate(zip(a.data, b.data)) if i % 4 != 3]
    return sum(diffs) / float(len(diffs)), max(diffs)


def _luma_errors(a, b):
    """(mean, largest) difference in brightness, pixel by pixel. Chroma
    upsampling does not touch brightness, so this compares the decoding
    itself: entropy coding, dequantisation, inverse DCT."""
    def luma(d, i):
        return (299 * d[i] + 587 * d[i + 1] + 114 * d[i + 2]) / 1000.0
    diffs = [abs(luma(a.data, i) - luma(b.data, i)) for i in range(0, len(a.data), 4)]
    return sum(diffs) / len(diffs), max(diffs)


class TestFilesFromGdiPlus(unittest.TestCase):
    """GDI+ smooths chroma when it upsamples; this decoder repeats samples.
    Brightness is untouched by that and must agree to about one level in
    every file. Colour agrees closely on gradients and differs where chroma
    changes sharply, so there only brightness is compared."""

    def test_brightness_matches_the_reference_decoder_in_every_file(self):
        for name in ("gdi_grad_64x48_q90", "gdi_grad_64x48_q100",
                     "gdi_odd_33x17_q85", "gdi_checks_40x40_q75"):
            with self.subTest(file=name):
                got, ref = self._pair(name)
                mean, worst = _luma_errors(got, ref)
                self.assertLess(mean, 0.6)
                self.assertLess(worst, 3.0)

    def _pair(self, name):
        got = decode_jpeg(_fixture(name + ".jpg"))
        ref = decode_png(_fixture(name + ".ref.png"))
        self.assertEqual((got.w, got.h), (ref.w, ref.h))
        self.assertTrue(got.opaque())
        return got, ref

    def test_gradient_quality_90(self):
        got, ref = self._pair("gdi_grad_64x48_q90")
        self.assertEqual((got.w, got.h), (64, 48))
        mean, worst = _errors(got, ref)
        self.assertLess(mean, 2.0)
        self.assertLess(worst, 12)

    def test_gradient_quality_100(self):
        got, ref = self._pair("gdi_grad_64x48_q100")
        mean, worst = _errors(got, ref)
        self.assertLess(mean, 2.0)
        self.assertLess(worst, 12)

    def test_the_gradient_is_the_picture_that_was_encoded(self):
        got = decode_jpeg(_fixture("gdi_grad_64x48_q100.jpg"))
        diffs = []
        for y in range(48):
            for x in range(64):
                want = (x * 4, y * 5, 255 - x * 2 - y)
                diffs += [abs(a - b) for a, b in zip(got.pixel(x, y)[:3], want)]
        self.assertLess(sum(diffs) / float(len(diffs)), 3.0)

    def test_odd_dimensions(self):
        got, _ref = self._pair("gdi_odd_33x17_q85")
        self.assertEqual((got.w, got.h), (33, 17))

    def test_decode_and_load_know_jpeg(self):
        data = _fixture("gdi_grad_64x48_q90.jpg")
        self.assertEqual(decode(data).w, 64)
        self.assertEqual(load(os.path.join(FIXTURES, "gdi_grad_64x48_q90.jpg")).h, 48)


# --------------------------------------------------------------------------- #
# a small baseline encoder
# --------------------------------------------------------------------------- #
def _dht_segments(jpeg):
    """The DHT segments of a JPEG file, verbatim, and their tables as
    ``{(class, id): {symbol: (code, length)}}``."""
    raw, tables = b"", {}
    pos = 2
    while pos < len(jpeg):
        marker = jpeg[pos + 1]
        if marker == 0xDA:
            break
        length = struct.unpack_from(">H", jpeg, pos + 2)[0]
        seg = jpeg[pos + 4:pos + 2 + length]
        if marker == 0xC4:
            raw += jpeg[pos:pos + 2 + length]
            while seg:
                tc, th = seg[0] >> 4, seg[0] & 15
                counts = seg[1:17]
                symbols = seg[17:17 + sum(counts)]
                codes, code, k = {}, 0, 0
                for bits in range(1, 17):
                    for _ in range(counts[bits - 1]):
                        codes[symbols[k]] = (code, bits)
                        code += 1
                        k += 1
                    code <<= 1
                tables[(tc, th)] = codes
                seg = seg[17 + sum(counts):]
        pos += 2 + length
    return raw, tables


DHT_RAW, HUFF = _dht_segments(_fixture("gdi_grad_64x48_q90.jpg"))
COS = [[math.cos((2 * x + 1) * u * math.pi / 16) for x in range(8)] for u in range(8)]


def _fdct(block):
    """Forward DCT of ``block[y][x]`` (level-shifted), as 64 coefficients
    ``[v * 8 + u]``, straight from the definition."""
    out = []
    for v in range(8):
        for u in range(8):
            s = sum(block[y][x] * COS[u][x] * COS[v][y] for y in range(8) for x in range(8))
            cu = 1 / math.sqrt(2) if u == 0 else 1.0
            cv = 1 / math.sqrt(2) if v == 0 else 1.0
            out.append(int(round(0.25 * cu * cv * s)))
    return out


class _Bits:
    def __init__(self):
        self.out, self.acc, self.n = bytearray(), 0, 0

    def put(self, code, length):
        self.acc = (self.acc << length) | code
        self.n += length
        while self.n >= 8:
            byte = (self.acc >> (self.n - 8)) & 255
            self.out.append(byte)
            if byte == 255:
                self.out.append(0)
            self.n -= 8
        self.acc &= (1 << self.n) - 1

    def flush(self):
        if self.n:
            self.put((1 << (8 - self.n)) - 1, 8 - self.n)


def _encode_block(bits, coefs, pred, dc, ac):
    zz = [coefs[ZIGZAG[k]] for k in range(64)]
    diff = zz[0] - pred
    size = abs(diff).bit_length()
    bits.put(*dc[size])
    if size:
        bits.put(diff if diff >= 0 else diff + (1 << size) - 1, size)
    run = 0
    last = max([k for k in range(1, 64) if zz[k]] or [0])
    for k in range(1, last + 1):
        if zz[k] == 0:
            run += 1
            continue
        while run > 15:
            bits.put(*ac[0xF0])
            run -= 16
        size = abs(zz[k]).bit_length()
        bits.put(*ac[(run << 4) | size])
        bits.put(zz[k] if zz[k] >= 0 else zz[k] + (1 << size) - 1, size)
        run = 0
    if last < 63:
        bits.put(*ac[0x00])
    return zz[0]


def _jpeg(w, h, planes, sampling, restart=0, interleaved=True, wide_dqt=False,
          sof=0xC0, precision=8):
    """A baseline JPEG from component ``planes`` (``plane[y][x]``, each at
    its own resolution) with ``sampling`` ``[(H, V), ...]``; quantisation 1."""
    n = len(planes)
    hmax = max(s[0] for s in sampling)
    vmax = max(s[1] for s in sampling)
    mcux = -(-w // (8 * hmax))
    mcuy = -(-h // (8 * vmax))

    def sample(plane, x, y):
        return plane[min(y, len(plane) - 1)][min(x, len(plane[0]) - 1)]

    def block(ci, bx, by):
        return _fdct([[sample(planes[ci], bx * 8 + x, by * 8 + y) - 128 for x in range(8)]
                      for y in range(8)])

    out = bytes([0xFF, 0xD8])
    if wide_dqt:
        out += bytes([0xFF, 0xDB]) + struct.pack(">HB", 2 + 1 + 128, 0x10) + struct.pack(">64H", *[1] * 64)
    else:
        out += bytes([0xFF, 0xDB]) + struct.pack(">HB", 2 + 1 + 64, 0x00) + bytes([1] * 64)
    out += bytes([0xFF, sof]) + struct.pack(">HBHHB", 8 + 3 * n, precision, h, w, n)
    for i in range(n):
        out += bytes([i + 1, (sampling[i][0] << 4) | sampling[i][1], 0])
    out += DHT_RAW
    if restart:
        out += bytes([0xFF, 0xDD]) + struct.pack(">HH", 4, restart)

    def scan(comps, units):
        """One scan: ``units`` is the list of MCUs, each a list of
        (component, block x, block y)."""
        head = bytes([0xFF, 0xDA]) + struct.pack(">HB", 6 + 2 * len(comps), len(comps))
        for ci in comps:
            tid = 0 if ci == 0 else 1
            head += bytes([ci + 1, (tid << 4) | tid])
        head += bytes([0, 63, 0])
        body, bits, pred, rst = b"", _Bits(), [0] * n, 0
        for m, mcu in enumerate(units):
            if restart and m and m % restart == 0:
                bits.flush()
                body += bytes(bits.out) + bytes([0xFF, 0xD0 + rst])
                bits, pred, rst = _Bits(), [0] * n, (rst + 1) % 8
            for ci, bx, by in mcu:
                tid = 0 if ci == 0 else 1
                pred[ci] = _encode_block(bits, block(ci, bx, by), pred[ci],
                                         HUFF[(0, tid)], HUFF[(1, tid)])
        bits.flush()
        return head + body + bytes(bits.out)

    if interleaved or n == 1:
        units = [[(ci, mx * sampling[ci][0] + hx, my * sampling[ci][1] + vy)
                  for ci in range(n) for vy in range(sampling[ci][1])
                  for hx in range(sampling[ci][0])]
                 for my in range(mcuy) for mx in range(mcux)]
        out += scan(list(range(n)), units)
    else:
        for ci in range(n):
            bw = -(-(-(-w * sampling[ci][0] // hmax)) // 8)
            bh = -(-(-(-h * sampling[ci][1] // vmax)) // 8)
            out += scan([ci], [[(ci, bx, by)] for by in range(bh) for bx in range(bw)])
    return out + bytes([0xFF, 0xD9])


def _plane(w, h, f):
    return [[max(0, min(255, int(f(x, y)))) for x in range(w)] for y in range(h)]


def _ycc(w, h, sampling):
    """Smooth Y, Cb, Cr planes at their own resolutions for ``sampling``."""
    hmax = max(s[0] for s in sampling)
    vmax = max(s[1] for s in sampling)
    sizes = [(-(-w * s[0] // hmax), -(-h * s[1] // vmax)) for s in sampling]
    return [_plane(sizes[0][0], sizes[0][1], lambda x, y: 40 + 3 * x + 2 * y),
            _plane(sizes[1][0], sizes[1][1], lambda x, y: 90 + 4 * x),
            _plane(sizes[2][0], sizes[2][1], lambda x, y: 200 - 5 * y)]


def _expected_rgb(w, h, planes, sampling):
    hmax = max(s[0] for s in sampling)
    vmax = max(s[1] for s in sampling)
    out = []
    for y in range(h):
        for x in range(w):
            c = [planes[i][y * sampling[i][1] // vmax][x * sampling[i][0] // hmax]
                 for i in range(3)]
            yy, cb, cr = c[0], c[1] - 128, c[2] - 128
            out.append(tuple(max(0, min(255, int(round(v)))) for v in (
                yy + 1.402 * cr, yy - 0.344136 * cb - 0.714136 * cr, yy + 1.772 * cb)))
    return out


class TestFilesWrittenHere(unittest.TestCase):
    def _close(self, bmp, want, slack=5):
        worst = 0
        for i, px in enumerate(want):
            got = bmp.data[i * 4:i * 4 + 3]
            worst = max(worst, max(abs(a - b) for a, b in zip(got, px)))
        self.assertLessEqual(worst, slack)

    def test_greyscale(self):
        plane = _plane(20, 13, lambda x, y: 10 + 9 * x + 5 * y)
        bmp = decode_jpeg(_jpeg(20, 13, [plane], [(1, 1)]))
        self.assertEqual((bmp.w, bmp.h), (20, 13))
        self._close(bmp, [(plane[y][x],) * 3 for y in range(13) for x in range(20)], slack=3)
        self.assertEqual(bmp.pixel(3, 3)[0], bmp.pixel(3, 3)[1])

    def test_each_sampling_layout(self):
        for name, sampling in (("4:4:4", [(1, 1), (1, 1), (1, 1)]),
                               ("4:2:2", [(2, 1), (1, 1), (1, 1)]),
                               ("4:2:0", [(2, 2), (1, 1), (1, 1)]),
                               ("4:4:0", [(1, 2), (1, 1), (1, 1)]),
                               ("4:1:1", [(4, 1), (1, 1), (1, 1)])):
            with self.subTest(sampling=name):
                w, h = 37, 21
                planes = _ycc(w, h, sampling)
                bmp = decode_jpeg(_jpeg(w, h, planes, sampling))
                self.assertEqual((bmp.w, bmp.h), (w, h))
                self._close(bmp, _expected_rgb(w, h, planes, sampling))

    def test_restart_intervals(self):
        sampling = [(2, 2), (1, 1), (1, 1)]
        planes = _ycc(40, 40, sampling)
        plain = decode_jpeg(_jpeg(40, 40, planes, sampling))
        for interval in (1, 2, 5):
            with self.subTest(interval=interval):
                data = _jpeg(40, 40, planes, sampling, restart=interval)
                self.assertIn(bytes([0xFF, 0xD0]), data)
                self.assertEqual(decode_jpeg(data).data, plain.data)

    def test_one_scan_per_component(self):
        for sampling in ([(1, 1), (1, 1), (1, 1)], [(2, 2), (1, 1), (1, 1)]):
            with self.subTest(sampling=sampling):
                planes = _ycc(29, 19, sampling)
                together = decode_jpeg(_jpeg(29, 19, planes, sampling))
                apart = decode_jpeg(_jpeg(29, 19, planes, sampling, interleaved=False))
                self.assertEqual(apart.data, together.data)

    def test_sixteen_bit_quantisation_tables(self):
        plane = _plane(16, 16, lambda x, y: 8 * x + 7 * y)
        self.assertEqual(decode_jpeg(_jpeg(16, 16, [plane], [(1, 1)], wide_dqt=True)).data,
                         decode_jpeg(_jpeg(16, 16, [plane], [(1, 1)])).data)

    def test_extended_sequential_frames_are_read_too(self):
        plane = _plane(16, 16, lambda x, y: 8 * x + 7 * y)
        self.assertEqual(decode_jpeg(_jpeg(16, 16, [plane], [(1, 1)], sof=0xC1)).data,
                         decode_jpeg(_jpeg(16, 16, [plane], [(1, 1)])).data)

    def test_sizes_that_are_not_whole_blocks(self):
        for w, h in ((1, 1), (7, 9), (8, 8), (9, 7), (17, 33)):
            with self.subTest(size=(w, h)):
                plane = _plane(w, h, lambda x, y: (x * 13 + y * 7) % 200 + 20)
                bmp = decode_jpeg(_jpeg(w, h, [plane], [(1, 1)]))
                self.assertEqual((bmp.w, bmp.h), (w, h))
                self._close(bmp, [(plane[y][x],) * 3 for y in range(h) for x in range(w)],
                            slack=3)


class TestUnsupportedAndDamaged(unittest.TestCase):
    def setUp(self):
        self.plane = _plane(16, 16, lambda x, y: 8 * x + 7 * y)
        self.good = _jpeg(16, 16, [self.plane], [(1, 1)])

    def test_the_good_one_decodes(self):
        self.assertEqual(decode_jpeg(self.good).w, 16)

    def test_progressive_is_refused_by_name(self):
        with self.assertRaises(ImageError) as cm:
            decode_jpeg(_jpeg(16, 16, [self.plane], [(1, 1)], sof=0xC2))
        self.assertIn("progressive", str(cm.exception))

    def test_other_codings_are_refused(self):
        for sof in (0xC3, 0xC9, 0xCA, 0xCB):
            with self.subTest(sof=hex(sof)):
                with self.assertRaises(ImageError):
                    decode_jpeg(_jpeg(16, 16, [self.plane], [(1, 1)], sof=sof))

    def test_twelve_bit_and_four_component_files_are_refused(self):
        with self.assertRaises(ImageError):
            decode_jpeg(_jpeg(16, 16, [self.plane], [(1, 1)], precision=12))
        with self.assertRaises(ImageError):
            decode_jpeg(_jpeg(16, 16, [self.plane] * 4, [(1, 1)] * 4))

    def test_truncated_anywhere(self):
        for cut in range(len(self.good) - 2):
            with self.subTest(cut=cut):
                try:
                    decode_jpeg(self.good[:cut])
                except ImageError:
                    continue
                # only a cut inside the last padding bits may still decode
                self.assertGreater(cut, len(self.good) - 6)

    def test_bad_signature_and_sizes(self):
        sof = self.good.index(bytes([0xFF, 0xC0]))
        for bad in (b"", b"JFIF", bytes([0xFF, 0xD8]),
                    self.good[:sof + 5] + struct.pack(">HH", 0, 16) + self.good[sof + 9:],
                    self.good[:sof + 5] + struct.pack(">HH", 60000, 60000) + self.good[sof + 9:]):
            with self.assertRaises(ImageError):
                decode_jpeg(bad)

    def test_missing_tables(self):
        dqt = self.good.index(bytes([0xFF, 0xDB]))
        no_dqt = self.good[:dqt] + self.good[dqt + 2 + 67:]
        with self.assertRaises(ImageError):
            decode_jpeg(no_dqt)
        dht = self.good.index(bytes([0xFF, 0xC4]))
        end = self.good.index(bytes([0xFF, 0xDA]))
        with self.assertRaises(ImageError):
            decode_jpeg(self.good[:dht] + self.good[end:])

    def test_a_component_coded_twice_is_refused(self):
        sos = self.good.index(bytes([0xFF, 0xDA]))
        scan = self.good[sos:-2]
        with self.assertRaises(ImageError):
            decode_jpeg(self.good[:sos] + scan + scan + bytes([0xFF, 0xD9]))

    def test_random_damage_never_escapes_as_another_error(self):
        rnd = random.Random(21)
        sampling = [(2, 2), (1, 1), (1, 1)]
        good = _jpeg(24, 24, _ycc(24, 24, sampling), sampling, restart=2)
        for _ in range(300):
            data = bytearray(good)
            for _ in range(rnd.randrange(1, 5)):
                data[rnd.randrange(2, len(data))] = rnd.randrange(256)
            try:
                decode_jpeg(bytes(data))
            except ImageError as e:
                self.assertTrue(all(32 <= ord(c) < 127 for c in str(e)), repr(str(e)))

    def test_huffman_tables_no_scan_uses_cost_nothing(self):
        # 3000 table definitions ahead of the scan: only the two the scan
        # names may be expanded
        sos = self.good.index(bytes([0xFF, 0xDA]))
        dht = self.good.index(bytes([0xFF, 0xC4]))
        one = self.good[dht:dht + 2 + struct.unpack_from(">H", self.good, dht + 2)[0]]
        stuffed = self.good[:sos] + one * 3000 + self.good[sos:]
        built = []
        real = imagefmt._jpeg_huffman

        def counting(counts, symbols):
            built.append(1)
            return real(counts, symbols)

        imagefmt._jpeg_huffman = counting
        try:
            self.assertEqual(decode_jpeg(stuffed).data, decode_jpeg(self.good).data)
        finally:
            imagefmt._jpeg_huffman = real
        self.assertLessEqual(len(built), 4)

    def test_the_limit_counts_the_padded_planes(self):
        # 1 x 4000 pixels pass a 5000-pixel limit, but with 4x4 sampling the
        # planes are padded to 32 columns: 128 000 samples each
        saved = imagefmt.MAX_PIXELS
        imagefmt.MAX_PIXELS = 5000
        try:
            sampling = [(4, 4), (1, 1), (1, 1)]
            tall = _jpeg(1, 4000, [[[100]], [[128]], [[128]]], sampling)
            with self.assertRaises(ImageError):
                decode_jpeg(tall)
            small = _jpeg(1, 40, [[[100]], [[128]], [[128]]], sampling)
            self.assertEqual((decode_jpeg(small).w, decode_jpeg(small).h), (1, 40))
        finally:
            imagefmt.MAX_PIXELS = saved

    def test_the_pixel_limit_applies(self):
        saved = imagefmt.MAX_PIXELS
        imagefmt.MAX_PIXELS = 100
        try:
            with self.assertRaises(ImageError):
                decode_jpeg(self.good)
        finally:
            imagefmt.MAX_PIXELS = saved


if __name__ == "__main__":
    unittest.main()
