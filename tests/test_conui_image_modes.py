"""
``Image`` beyond half blocks: ``mode="quad"`` (2x2 pixels a cell, two
colours) and ``mode="braille"`` (2x4 dots, one colour), and animated GIFs
stepping with the clock.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from test_conui_imagefmt_more import _gif  # noqa: E402  (this suite's GIF encoder)

from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402

RED, GREEN, BLUE, WHITE, BLACK = ((255, 0, 0), (0, 255, 0), (0, 0, 255),
                                  (255, 255, 255), (0, 0, 0))
PAL = {"winBg": "#000000", "text": "#cccccc", "border": "#444444",
       "title": "#ffffff", "textDim": "#888888"}


def _bmp(rows):
    data = b"".join(bytes(p) if len(p) == 4 else bytes(p) + bytes([255])
                    for row in rows for p in row)
    return Bitmap(len(rows[0]), len(rows), data)


def _hex(c):
    return "#%02x%02x%02x" % tuple(c[:3])


def _draw(img, pal=PAL, plain=False):
    scr = Screen(img.x + img.w + 1, img.y + img.h + 1)
    scr.fill(0, 0, scr.cols, scr.rows, "~", "text", "desktopBg")
    scr.plain = plain
    img.draw(scr, pal, None, False)
    return scr


def _cell(scr, x, y):
    i = y * scr.cols + x
    return scr.ch[i], scr.fg[i], scr.bg[i]


class TestQuadMode(unittest.TestCase):
    def _one(self, rows, **kw):
        img = Image(0, 0, 1, 1, source=_bmp(rows), fit="stretch", mode="quad", **kw)
        return _cell(_draw(img), 0, 0)

    def test_a_cell_is_two_by_two_pixels(self):
        img = Image(0, 0, 3, 2, mode="quad")
        self.assertEqual(img.pixel_size(), (6, 4))
        self.assertEqual(Image(0, 0, 3, 2).pixel_size(), (3, 4))

    def test_left_and_right_halves(self):
        self.assertEqual(self._one([[RED, GREEN], [RED, GREEN]]), ("▌", _hex(RED), _hex(GREEN)))

    def test_top_and_bottom_halves(self):
        self.assertEqual(self._one([[RED, RED], [BLUE, BLUE]]), ("▀", _hex(RED), _hex(BLUE)))

    def test_a_single_corner(self):
        self.assertEqual(self._one([[RED, BLUE], [BLUE, BLUE]]), ("▘", _hex(RED), _hex(BLUE)))
        self.assertEqual(self._one([[BLUE, BLUE], [BLUE, RED]]), ("▛", _hex(BLUE), _hex(RED)))

    def test_the_diagonals(self):
        self.assertEqual(self._one([[RED, BLUE], [BLUE, RED]]), ("▚", _hex(RED), _hex(BLUE)))

    def test_one_colour_is_a_space(self):
        ch, _fg, bg = self._one([[RED, RED], [RED, RED]])
        self.assertEqual((ch, bg), (" ", _hex(RED)))

    def test_four_colours_become_the_two_nearest_groups(self):
        got = self._one([[(0, 0, 0), (10, 10, 10)], [(250, 250, 250), WHITE]])
        self.assertEqual(got, ("▀", "#050505", "#fcfcfc"))

    def test_transparent_pixels_group_as_the_background_role(self):
        got = self._one([[RED, (0, 0, 0, 0)], [RED, (0, 0, 0, 0)]])
        self.assertEqual(got, ("▌", _hex(RED), "winBg"))
        got = self._one([[(0, 0, 0, 0), RED], [(0, 0, 0, 0), RED]])
        self.assertEqual(got, ("▌", "winBg", _hex(RED)))

    def test_contain_knows_quad_pixels_are_tall(self):
        # 4 x 2 cells are 8 x 4 pixels, each twice as high as wide: a square
        # picture fills all of them
        img = Image(0, 0, 4, 2, source=Bitmap.solid(4, 4, RED), mode="quad")
        scr = _draw(img)
        self.assertEqual({scr.bg[y * scr.cols + x] for x in range(4) for y in range(2)},
                         {_hex(RED)})

    def test_cover_crops_by_the_real_shape(self):
        # 2 x 2 cells, quad: 4 x 4 pixels that are twice as high as wide, so
        # the area is 1 wide to 2 high. A square picture keeps its middle half.
        cols = [RED, GREEN, BLUE, WHITE]
        img = Image(0, 0, 2, 2, source=_bmp([cols] * 4), mode="quad", fit="cover")
        scr = _draw(img)
        self.assertEqual(_cell(scr, 0, 0)[2], _hex(GREEN))
        self.assertEqual(_cell(scr, 1, 0)[2], _hex(BLUE))

    def test_plain_mode_is_ascii(self):
        img = Image(0, 0, 2, 1, mode="quad", fit="stretch",
                    source=_bmp([[BLACK, BLACK, WHITE, WHITE]] * 2))
        scr = _draw(img, plain=True)
        self.assertEqual("".join(scr.ch[0:2]), " @")


class TestBrailleMode(unittest.TestCase):
    def _one(self, rows, **kw):
        img = Image(0, 0, 1, 1, source=_bmp(rows), fit="stretch", mode="braille", **kw)
        return _cell(_draw(img), 0, 0)

    def test_a_cell_is_two_by_four_dots(self):
        self.assertEqual(Image(0, 0, 3, 2, mode="braille").pixel_size(), (6, 8))

    def test_bright_pixels_are_dots_in_their_colour(self):
        self.assertEqual(self._one([[WHITE, WHITE]] * 4), (chr(0x28FF), _hex(WHITE), "winBg"))
        self.assertEqual(self._one([[RED, BLACK]] * 4)[0], " ")       # red is under the bar
        got = self._one([[(255, 200, 0), BLACK]] * 4)
        self.assertEqual(got, (chr(0x2847), "#ffc800", "winBg"))      # the left column

    def test_dark_and_transparent_pixels_are_no_dots(self):
        self.assertEqual(self._one([[BLACK, BLACK]] * 4), (" ", "text", "winBg"))
        self.assertEqual(self._one([[(255, 255, 255, 0)] * 2] * 4), (" ", "text", "winBg"))

    def test_each_dot_position(self):
        bits = [(0, 0, 0x01), (1, 0, 0x08), (0, 1, 0x02), (1, 1, 0x10),
                (0, 2, 0x04), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80)]
        for x, y, bit in bits:
            rows = [[BLACK, BLACK] for _ in range(4)]
            rows[y][x] = WHITE
            with self.subTest(dot=(x, y)):
                self.assertEqual(self._one(rows)[0], chr(0x2800 + bit))

    def test_the_threshold_can_be_moved(self):
        grey = (100, 100, 100)
        self.assertEqual(self._one([[grey, grey]] * 4)[0], " ")
        img = Image(0, 0, 1, 1, source=_bmp([[grey, grey]] * 4), fit="stretch", mode="braille")
        img.threshold = 80
        self.assertEqual(_cell(_draw(img), 0, 0)[0], chr(0x28FF))


class TestModeProp(unittest.TestCase):
    def test_default_and_unknown_modes(self):
        self.assertEqual(Image(0, 0, 2, 1).mode, "half")
        self.assertEqual(Image(0, 0, 2, 1, mode="nonsense").mode, "half")

    def test_changing_the_mode_redraws_from_the_source(self):
        img = Image(0, 0, 1, 1, source=_bmp([[RED, GREEN], [RED, GREEN]]), fit="stretch")
        self.assertEqual(_cell(_draw(img), 0, 0)[0], " ")     # both halves the same mix
        img.mode = "quad"
        self.assertEqual(_cell(_draw(img), 0, 0), ("▌", _hex(RED), _hex(GREEN)))
        img.mode = "half"
        self.assertEqual(_cell(_draw(img), 0, 0)[0], " ")

    def test_spec_round_trip(self):
        img = Image(1, 2, 8, 4, mode="braille", animate=False)
        d = img.to_spec()
        self.assertEqual((d["mode"], d["animate"]), ("braille", False))
        again = Widget.from_spec(d)
        self.assertEqual((again.mode, again.animate), ("braille", False))
        self.assertEqual(again.to_spec(), d)


GIF_PAL = [BLACK, RED, BLUE, GREEN]


def _anim(delays=(30, 20)):
    frames = [{"rows": [[1], [1]], "delay": delays[0]},
              {"rows": [[2], [2]], "delay": delays[1]}]
    return _gif(1, 2, GIF_PAL, frames, loop=True)


class TestAnimation(unittest.TestCase):
    def _img(self, data, **kw):
        img = Image(0, 0, 1, 1, source=data, fit="stretch", **kw)
        self.now = [0.0]
        img.clock = lambda: self.now[0]
        return img

    def _colour(self, img):
        return _cell(_draw(img), 0, 0)[2]

    def test_frames_are_loaded(self):
        img = self._img(_anim())
        self.assertEqual(len(img.frames), 2)
        self.assertEqual([round(d, 2) for _b, d in img.frames], [0.3, 0.2])
        self.assertIs(img.bitmap, img.frames[0][0])

    def test_the_frame_follows_the_clock_and_loops(self):
        img = self._img(_anim())
        self.assertEqual(self._colour(img), _hex(RED))
        self.now[0] = 0.29
        self.assertEqual(self._colour(img), _hex(RED))
        self.now[0] = 0.35
        self.assertEqual(self._colour(img), _hex(BLUE))
        self.assertEqual(img.frame_index, 1)
        self.now[0] = 0.55                              # 0.5 s a loop: back to the first
        self.assertEqual(self._colour(img), _hex(RED))
        self.now[0] = 100.85                            # 201 loops and 0.35 s
        self.assertEqual(self._colour(img), _hex(BLUE))

    def test_animate_false_stays_on_the_first_frame(self):
        img = self._img(_anim(), animate=False)
        self.now[0] = 0.35
        self.assertEqual(self._colour(img), _hex(RED))
        self.assertEqual(img.frame_index, 0)

    def test_a_missing_delay_counts_as_a_tenth_of_a_second(self):
        img = self._img(_anim(delays=(0, 0)))
        self.assertEqual(self._colour(img), _hex(RED))       # playback starts here
        self.now[0] = 0.05
        self.assertEqual(self._colour(img), _hex(RED))
        self.now[0] = 0.15
        self.assertEqual(self._colour(img), _hex(BLUE))

    def test_an_animated_image_is_drawn_every_frame_a_still_one_is_cached(self):
        self.assertFalse(self._img(_anim()).cache_draw)
        self.assertTrue(self._img(_anim(), animate=False).cache_draw)
        self.assertTrue(Image(0, 0, 1, 1, source=Bitmap.solid(1, 2, RED)).cache_draw)

    def test_a_new_source_restarts(self):
        img = self._img(_anim())
        self.now[0] = 0.35
        self._colour(img)
        img.set_source(Bitmap.solid(1, 2, GREEN))
        self.assertEqual(len(img.frames), 1)
        self.assertTrue(img.cache_draw)
        self.assertEqual(self._colour(img), _hex(GREEN))
        img.set_source(_anim())
        self.assertEqual(self._colour(img), _hex(RED))  # the clock starts again
        self.assertFalse(img.cache_draw)

    def test_the_scaled_frames_kept_are_bounded(self):
        # 12 frames shown in a 10 x 4 widget (10 x 8 pixels = 80 a frame),
        # with room for three frames' worth of scaled pixels
        frames = [{"rows": [[1 + i % 3], [1 + i % 3]], "delay": 10} for i in range(12)]
        img = self._img(_gif(1, 2, GIF_PAL, frames, loop=True))
        img.w, img.h = 10, 4
        img.fit_cache_pixels = 240
        most = 0
        _draw(img)                                  # playback starts at 0
        for step in range(40):
            self.now[0] = step * 0.1 + 0.05         # the middle of a frame
            _draw(img)
            most = max(most, len(img._fits[1]))
            want = _hex(GIF_PAL[1 + (step % 12) % 3])
            self.assertEqual(self._colour(img), want, step)
        self.assertLessEqual(most, 3)
        self.assertGreaterEqual(most, 1)

    def test_each_frame_is_scaled_once(self):
        calls = []
        img = self._img(_anim())
        for bmp, _d in img.frames:
            pass
        real = Bitmap.scaled

        def counting(self_, tw, th):
            calls.append(id(self_))
            return real(self_, tw, th)

        Bitmap.scaled = counting
        try:
            img.w = 2                                    # force a scale (1x2 -> 2x2)
            for t in (0.0, 0.35, 0.55, 0.9, 1.05, 1.4):
                self.now[0] = t
                _draw(img)
        finally:
            Bitmap.scaled = real
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
