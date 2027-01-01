"""The compiled kernels for pictures against the Python code, whatever
``CONUI_CORE`` says: ``Image._cell_rows`` (pixels to cells, run with
``widgets_image._core`` set to None for the Python side) and
``termgfx.sixel`` (``termgfx._core`` set to None). The two must agree cell
for cell and character for character. Skipped when the extension is not
built or has no such kernel (an older wheel with the same ``CORE_ABI``).
"""
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from console_ui import termgfx  # noqa: E402
from console_ui import widgets_image as W  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402

try:
    import console_ui_core as core
except ImportError:
    core = None
if core is not None and not hasattr(core, "image_cells"):
    core = None

MODES = ("half", "quad", "braille")
THEME = {"winBg": "#102030", "light": "#f0f0f0", "black": "#000000"}


def random_bitmap(rng, w, h, alpha="mixed", colours=None):
    """A bitmap of random pixels. ``alpha``: "solid", "mixed" (opaque,
    transparent and partly transparent) or "none" (all transparent).
    ``colours`` limits the palette, so equal neighbours occur."""
    out = bytearray()
    for _ in range(w * h):
        if colours:
            out += bytes(rng.choice(colours))
        else:
            out += bytes(rng.randrange(256) for _c in range(3))
        if alpha == "solid":
            out.append(255)
        elif alpha == "none":
            out.append(0)
        else:
            out.append(rng.choice((255, 255, 255, 0, 0, 1, 127, 128, 254, rng.randrange(256))))
    return Bitmap(w, h, bytes(out))


class Counting(object):
    """The kernel ``image_cells``, counting its calls and the ones it left
    to Python (the widget then runs its own code, so equal cells alone would
    not show that the kernel made them)."""

    def __init__(self):
        self.calls = self.refused = 0

    def image_cells(self, *args):
        rows = core.image_cells(*args)
        self.calls += 1
        self.refused += rows is None
        return rows


def cell_rows(kernel, bmp, cw, ch, mode, plain=False, fit="contain", align="center",
              bg="winBg", threshold=None):
    """``Image._cell_rows`` of a fresh widget with ``kernel`` as the core."""
    saved = W._core
    W._core = kernel
    try:
        im = W.Image(0, 0, cw, ch, source=bmp, mode=mode, fit=fit, align=align, bg=bg)
        if threshold is not None:
            im.threshold = threshold
        return im._cell_rows(cw, ch, THEME, plain)
    finally:
        W._core = saved


def sixel(kernel, bmp, colours=256, grain=1):
    saved = termgfx._core
    termgfx._core = kernel
    try:
        return termgfx.sixel(bmp, colours, grain)
    finally:
        termgfx._core = saved


class TestOlderWheel(unittest.TestCase):
    """An accelerator without the two kernels: the Python code does the
    work. Runs without the extension too."""

    def test_cells_without_the_kernel(self):
        bmp = random_bitmap(random.Random(20), 8, 8)
        for mode in MODES:
            self.assertEqual(cell_rows(object(), bmp, 4, 4, mode, fit="stretch"),
                             cell_rows(None, bmp, 4, 4, mode, fit="stretch"))

    def test_sixel_without_the_kernel(self):
        bmp = random_bitmap(random.Random(21), 9, 13)
        self.assertEqual(sixel(object(), bmp), sixel(None, bmp))


@unittest.skipIf(core is None, "console_ui_core is not built or has no picture kernels")
class TestImageCells(unittest.TestCase):
    def same(self, bmp, cw, ch, mode, refused=0, **kw):
        """The cells are the same both ways, and the kernel made its side
        (``refused=1``: this call it leaves to Python)."""
        kernel = Counting()
        k = cell_rows(kernel, bmp, cw, ch, mode, **kw)
        p = cell_rows(None, bmp, cw, ch, mode, **kw)
        self.assertEqual(k, p, (bmp.w, bmp.h, cw, ch, mode, kw))
        self.assertEqual((kernel.calls, kernel.refused), (1, refused),
                         (bmp.w, bmp.h, cw, ch, mode, kw))
        return k

    def test_rows_of_tuples(self):
        # 3 x 2 cells; the picture fills the pixels of each mode
        for mode, (w, h) in zip(MODES, ((3, 4), (6, 4), (6, 8))):
            bmp = random_bitmap(random.Random(1), w, h, alpha="solid")
            for plain in (False, True):
                rows = core.image_cells(bmp.data, w, h, 0, 0, 3, 2, mode, plain, (16, 32, 48), 128)
                self.assertEqual([len(row) for row in rows], [3, 3], (mode, plain))
                for glyph, fg, bg in rows[0]:
                    self.assertEqual(len(glyph), 1)
                    for colour in (fg, bg):
                        self.assertTrue(colour is None or (len(colour) == 7 and colour[0] == "#"))

    def test_random_pictures_in_every_mode(self):
        rng = random.Random(2)
        for n in range(400):
            w, h = rng.randint(1, 24), rng.randint(1, 24)
            bmp = random_bitmap(rng, w, h, alpha=rng.choice(("solid", "mixed", "mixed")))
            self.same(bmp, rng.randint(1, 14), rng.randint(1, 8), MODES[n % 3],
                      fit=rng.choice(("contain", "cover", "stretch", "none")),
                      align=rng.choice(("center", "start", "end")),
                      bg=rng.choice(("winBg", "light", "black")))

    def test_few_colours_give_equal_neighbours(self):
        # two or three colours: the cells of one colour, the ties between
        # pairs of the quad split and the transparent groups all occur
        rng = random.Random(3)
        palettes = (((0, 0, 0), (255, 255, 255)),
                    ((16, 32, 48), (200, 10, 10)),          # winBg itself
                    ((10, 10, 10), (10, 10, 11), (11, 10, 10)),
                    ((255, 0, 0), (0, 255, 0), (0, 0, 255)))
        for n in range(400):
            bmp = random_bitmap(rng, rng.randint(2, 16), rng.randint(2, 16),
                                colours=rng.choice(palettes))
            self.same(bmp, rng.randint(1, 8), rng.randint(1, 6), MODES[n % 3], fit="stretch")

    def test_plain_ramp(self):
        rng = random.Random(4)
        for n in range(150):
            bmp = random_bitmap(rng, rng.randint(1, 20), rng.randint(1, 20))
            self.same(bmp, rng.randint(1, 10), rng.randint(1, 6), MODES[n % 3], plain=True)

    def test_braille_thresholds(self):
        rng = random.Random(5)
        bmp = random_bitmap(rng, 16, 16)
        for threshold in (-5, 0, 1, 127, 128, 200, 255, 256, 10 ** 12):
            self.same(bmp, 8, 4, "braille", fit="stretch", threshold=threshold)

    def test_a_threshold_that_is_no_int_gives_the_same_cells(self):
        bmp = random_bitmap(random.Random(6), 16, 16, alpha="solid")
        for threshold in (127.5, 99.0):
            self.same(bmp, 8, 4, "braille", fit="stretch", threshold=threshold, refused=1)
        self.same(bmp, 8, 4, "braille", fit="stretch", threshold=True)
        self.same(bmp, 8, 4, "braille", fit="stretch", threshold=10 ** 30, refused=1)

    def test_a_picture_smaller_than_the_area(self):
        bmp = random_bitmap(random.Random(7), 3, 5)
        for mode in MODES:
            for align in ("start", "center", "end"):
                self.same(bmp, 9, 7, mode, fit="none", align=align)

    def test_transparent_and_solid_pictures(self):
        rng = random.Random(8)
        for mode in MODES:
            for alpha in ("none", "solid"):
                self.same(random_bitmap(rng, 8, 8, alpha=alpha), 4, 4, mode, fit="stretch")
                self.same(random_bitmap(rng, 8, 8, alpha=alpha), 4, 4, mode, fit="stretch",
                          plain=True)

    def test_one_cell(self):
        rng = random.Random(9)
        for mode in MODES:
            for _ in range(60):
                self.same(random_bitmap(rng, rng.randint(1, 4), rng.randint(1, 6)), 1, 1, mode,
                          fit=rng.choice(("stretch", "none", "contain")))

    def test_an_offset_outside_the_area_is_left_to_python(self):
        bmp = random_bitmap(random.Random(10), 4, 4, alpha="solid")
        for ox, oy in ((-1, 0), (0, -1), (1, 0), (0, 1)):
            self.assertIsNone(core.image_cells(bmp.data, 4, 4, ox, oy, 4, 2, "half", False,
                                               (0, 0, 0), 128))

    def test_arguments_of_another_kind_are_left_to_python(self):
        data = bytes(4 * 4 * 4)
        ok = (data, 4, 4, 0, 0, 4, 2, "half", False, (0, 0, 0), 128)
        self.assertIsNotNone(core.image_cells(*ok))
        for at, bad in ((0, bytearray(data)), (0, data[:-4]), (7, "octant"),
                        (9, (0, 0)), (9, (0, 0, 256)), (10, 127.5)):
            args = list(ok)
            args[at] = bad
            self.assertIsNone(core.image_cells(*args), (at, bad))


@unittest.skipIf(not hasattr(core, "sixel_palette"),
                 "console_ui_core is not built or has no kernel for sixel palettes")
class TestSixel(unittest.TestCase):
    def same(self, bmp, colours=256, grain=1):
        k, p = sixel(core, bmp, colours, grain), sixel(None, bmp, colours, grain)
        self.assertEqual(k, p, (bmp.w, bmp.h, colours, grain))
        # the kernel itself, which termgfx.sixel would replace when it
        # answered None
        self.assertEqual(core.sixel_palette(bmp.data, bmp.w, bmp.h, colours, grain), p,
                         (bmp.w, bmp.h, colours, grain))
        return k

    def test_the_kernel_takes_the_usual_call(self):
        bmp = Bitmap.solid(3, 7, (255, 0, 0))
        self.assertEqual(core.sixel_palette(bmp.data, 3, 7, 256, 1), sixel(None, bmp))

    def test_palettes_and_dithering(self):
        rng = random.Random(13)
        for colours in (16, 17, 64, 256, 1024):
            for alpha in ("solid", "mixed"):
                self.same(random_bitmap(rng, 60, 45, alpha=alpha), colours)
        few = [tuple(rng.randrange(256) for _c in range(3)) for _ in range(40)]
        for colours in (16, 39, 40, 41):
            self.same(random_bitmap(rng, 50, 30, alpha="mixed", colours=few), colours)

    def test_soft_pictures(self):
        # what a photo has: neighbours that are nearly equal
        rng = random.Random(14)
        for w, h in ((97, 61), (1, 400), (400, 1)):
            px = bytearray()
            for y in range(h):
                for x in range(w):
                    n = rng.randrange(4)
                    px += bytes((x * 250 // w + n, y * 250 // h + n, (x * y + n) % 90 + 60, 255))
            for colours in (16, 256, 1024):
                self.same(Bitmap(w, h, bytes(px)), colours)

    def test_more_colours_than_are_counted_one_by_one(self):
        # 50,000 and 230,400 colours: cubes of 2 and of 4 or more
        for w, h in ((250, 200), (480, 480)):
            px = bytearray()
            for v in range(w * h):
                v = v * 7919 & 0xFFFFFF
                px += bytes((v >> 16, v >> 8 & 255, v & 255, 255))
            self.same(Bitmap(w, h, bytes(px)))

    def test_squares(self):
        rng = random.Random(15)
        for grain in (1, 2, 3, 5, 6, 7, 13):
            self.same(random_bitmap(rng, 20, 11), 64, grain)

    def test_random_pictures(self):
        rng = random.Random(11)
        for _ in range(300):
            self.same(random_bitmap(rng, rng.randint(1, 40), rng.randint(1, 30),
                                    alpha=rng.choice(("solid", "mixed"))))

    def test_every_channel_value(self):
        # all 256 values of each channel, so both colour tables are compared
        for ch in range(3):
            px = bytearray()
            for v in range(256):
                rgb = [0, 0, 0]
                rgb[ch] = v
                px += bytes(rgb) + b"\xff"
            self.same(Bitmap(16, 16, bytes(px)))
        self.same(Bitmap(16, 16, b"".join(bytes((v, v, v, 255)) for v in range(256))))

    def test_every_alpha_value(self):
        self.same(Bitmap(16, 16, b"".join(bytes((200, 100, 50, a)) for a in range(256))))

    def test_runs(self):
        # runs of one to seven equal columns: three stay literal, four and
        # more are written as a repeat
        rng = random.Random(12)
        for _ in range(100):
            cols = []
            while len(cols) < 60:
                colour = rng.choice(((255, 0, 0, 255), (0, 0, 255, 255), (0, 0, 0, 0)))
                cols.extend([colour] * rng.randint(1, 7))
            row = b"".join(bytes(c) for c in cols)
            h = rng.randint(1, 13)
            self.same(Bitmap(len(cols), h, row * h))

    def test_solid_transparent_and_tiny(self):
        self.same(Bitmap.solid(200, 37, (10, 200, 30)))
        self.same(Bitmap.solid(9, 9, (1, 2, 3, 0)))
        self.same(Bitmap.solid(1, 1, (255, 255, 255)))
        self.same(Bitmap.solid(1, 6, (0, 0, 0)))
        self.same(Bitmap.solid(1, 7, (0, 0, 0)))

    def test_no_pixels(self):
        self.assertEqual(sixel(core, Bitmap(0, 0, b"")), "")

    def test_arguments_of_another_kind_are_left_to_python(self):
        data = bytes(4 * 3 * 4)
        self.assertIsNotNone(core.sixel_palette(data, 4, 3, 256, 1))
        self.assertIsNone(core.sixel_palette(bytearray(data), 4, 3, 256, 1))
        self.assertIsNone(core.sixel_palette(data, 4, 4, 256, 1))
        self.assertIsNone(core.sixel_palette(data, 0, 3, 256, 1))
        self.assertIsNone(core.sixel_palette(data, 4, 3, 0, 1))
        self.assertIsNone(core.sixel_palette(data, 4, 3, 256, 0))


if __name__ == "__main__":
    unittest.main()
