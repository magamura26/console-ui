"""
``widgets_image.Image``: a picture drawn with half-block cells, and the
renderer's colour-cache cap that goes with it.

One cell is one pixel wide and two high: ``▀`` with the top pixel as the
foreground and the bottom one as the background.
"""
import os
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.imagefmt import Bitmap, encode_png  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Widget, place  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
PAL = {"winBg": "#000000", "text": "#cccccc", "border": "#444444",
       "title": "#ffffff", "textDim": "#888888"}


def _bmp(rows):
    """A Bitmap from rows of (r, g, b) or (r, g, b, a) tuples."""
    data = b"".join(bytes(p) if len(p) == 4 else bytes(p) + b"\xff"
                    for row in rows for p in row)
    return Bitmap(len(rows[0]), len(rows), data)


def _hex(c):
    return "#%02x%02x%02x" % tuple(c[:3])


def _draw(img, cols=None, rows=None, pal=PAL, plain=False):
    scr = Screen(cols or img.x + img.w + 1, rows or img.y + img.h + 1)
    scr.fill(0, 0, scr.cols, scr.rows, "~", "text", "desktopBg")
    scr.plain = plain
    img.draw(scr, pal, None, False)
    return scr


def _cell(scr, x, y):
    i = y * scr.cols + x
    return scr.ch[i], scr.fg[i], scr.bg[i]


class TestHalfBlockCells(unittest.TestCase):
    def test_one_cell_is_two_pixels(self):
        img = Image(0, 0, 2, 1, source=_bmp([[RED, GREEN], [BLUE, WHITE]]), fit="stretch")
        scr = _draw(img)
        self.assertEqual(_cell(scr, 0, 0), ("▀", _hex(RED), _hex(BLUE)))
        self.assertEqual(_cell(scr, 1, 0), ("▀", _hex(GREEN), _hex(WHITE)))

    def test_equal_halves_are_a_space_on_that_colour(self):
        img = Image(0, 0, 3, 2, source=Bitmap.solid(3, 4, RED), fit="stretch")
        scr = _draw(img)
        for y in range(2):
            for x in range(3):
                ch, _fg, bg = _cell(scr, x, y)
                self.assertEqual((ch, bg), (" ", _hex(RED)))

    def test_nothing_is_painted_outside_the_rect(self):
        img = Image(2, 1, 3, 2, source=Bitmap.solid(3, 4, RED), fit="stretch")
        scr = _draw(img, 8, 5)
        painted = {(i % 8, i // 8) for i, ch in enumerate(scr.ch) if ch != "~"}
        self.assertEqual(painted, {(x, y) for x in (2, 3, 4) for y in (1, 2)})

    def test_no_source_fills_the_rect_with_the_background(self):
        scr = _draw(Image(0, 0, 3, 2))
        self.assertEqual({_cell(scr, x, y) for x in range(3) for y in range(2)},
                         {(" ", "text", "winBg")})


class TestFit(unittest.TestCase):
    def _colours(self, img):
        scr = _draw(img)
        return [[scr.bg[y * scr.cols + x] for x in range(img.w)] for y in range(img.h)]

    def test_contain_letterboxes_and_centres(self):
        img = Image(0, 0, 8, 2, source=Bitmap.solid(4, 4, RED))     # 8 x 4 pixels of room
        self.assertEqual(self._colours(img),
                         [["winBg"] * 2 + [_hex(RED)] * 4 + ["winBg"] * 2] * 2)

    def test_contain_scales_up_to_the_room(self):
        img = Image(0, 0, 8, 4, source=Bitmap.solid(2, 2, RED))     # 8 x 8 pixels of room
        self.assertEqual(self._colours(img), [[_hex(RED)] * 8] * 4)

    def test_contain_respects_alignment(self):
        src = Bitmap.solid(4, 4, RED)
        start = Image(0, 0, 8, 2, source=src, align="start")
        end = Image(0, 0, 8, 2, source=src, align="end")
        self.assertEqual(self._colours(start)[0], [_hex(RED)] * 4 + ["winBg"] * 4)
        self.assertEqual(self._colours(end)[0], ["winBg"] * 4 + [_hex(RED)] * 4)

    def test_cover_crops_to_fill(self):
        wide = _bmp([[RED] * 4 + [BLUE] * 4] * 2)                   # 8 x 2 pixels
        img = Image(0, 0, 2, 1, source=wide, fit="cover")           # 2 x 2 of room
        self.assertEqual(self._colours(img), [[_hex(RED), _hex(BLUE)]])

    def test_stretch_ignores_the_aspect(self):
        img = Image(0, 0, 6, 1, source=_bmp([[RED, BLUE]]), fit="stretch")
        self.assertEqual(self._colours(img), [[_hex(RED)] * 3 + [_hex(BLUE)] * 3])

    def test_none_shows_pixels_one_to_one(self):
        small = Image(0, 0, 6, 2, source=Bitmap.solid(2, 2, RED), fit="none")
        scr = _draw(small)
        # 2 x 2 pixels centred in 6 x 4: columns 2..3, pixel rows 1..2
        self.assertEqual(_cell(scr, 2, 0), ("▀", "winBg", _hex(RED)))
        self.assertEqual(_cell(scr, 2, 1), ("▀", _hex(RED), "winBg"))
        self.assertEqual(_cell(scr, 0, 0)[0], " ")
        big = Image(0, 0, 2, 1, source=_bmp([[RED, GREEN, BLUE, WHITE]] * 2), fit="none")
        self.assertEqual(self._colours(big), [[_hex(GREEN), _hex(BLUE)]])

    def test_a_tall_picture_is_letterboxed_left_and_right(self):
        img = Image(0, 0, 6, 2, source=Bitmap.solid(1, 4, RED))     # 6 x 4 of room
        self.assertEqual(self._colours(img)[0],
                         ["winBg"] * 2 + [_hex(RED)] + ["winBg"] * 3)


class TestAlpha(unittest.TestCase):
    def test_partial_alpha_is_blended_over_the_background_role(self):
        img = Image(0, 0, 1, 1, source=Bitmap.solid(1, 2, (255, 0, 0, 128)), fit="stretch")
        self.assertEqual(_cell(_draw(img), 0, 0)[2], "#800000")
        white = dict(PAL, winBg="#ffffff")
        self.assertEqual(_cell(_draw(img, pal=white), 0, 0)[2], "#ff7f7f")

    def test_fully_transparent_pixels_show_the_role_itself(self):
        img = Image(0, 0, 1, 1, fit="stretch",
                    source=_bmp([[(9, 9, 9, 0)], [RED]]))
        self.assertEqual(_cell(_draw(img), 0, 0), ("▀", "winBg", _hex(RED)))

    def test_another_background_role(self):
        img = Image(0, 0, 2, 1, bg="winBg2")
        self.assertEqual(_cell(_draw(img), 0, 0)[2], "winBg2")


class TestCaching(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        outer = self

        class Counting(Bitmap):
            __slots__ = ()

            def scaled(self, tw, th):
                outer.calls += 1
                return Bitmap.scaled(self, tw, th)

        self.src = Counting(4, 4, Bitmap.solid(4, 4, RED).data)

    def test_the_scaled_cells_are_kept_between_draws(self):
        img = Image(0, 0, 8, 4, source=self.src)
        _draw(img)
        _draw(img)
        self.assertEqual(self.calls, 1)

    def test_a_new_size_fit_or_source_scales_again(self):
        img = Image(0, 0, 8, 4, source=self.src)
        _draw(img)
        img.w = 10
        _draw(img)
        self.assertEqual(self.calls, 2)
        img.fit = "stretch"
        _draw(img)
        self.assertEqual(self.calls, 3)
        img.set_source(self.src)
        _draw(img)
        self.assertEqual(self.calls, 4)

    def test_a_new_palette_recolours_without_scaling_again(self):
        img = Image(0, 0, 8, 4, source=self.src)
        _draw(img)
        _draw(img, pal=dict(PAL, winBg="#ffffff"))
        self.assertEqual(self.calls, 1)

    def test_the_app_cache_and_an_uncached_twin_agree(self):
        def frame(app):
            scr = app.screen
            app._compose(scr)
            return list(scr.ch), list(scr.fg), list(scr.bg), scr.render(app.palette)

        apps = []
        for cache in (True, False):
            app = App(cols=30, rows=10)
            app.intro = None
            app.widget_cache = cache
            app.img = app.add(Image(2, 2, 10, 4, source=_bmp([[RED, GREEN], [BLUE, WHITE]])))
            apps.append(app)
        for step in range(3):
            self.assertEqual(frame(apps[0]), frame(apps[1]), "frame %d" % step)
        for app in apps:
            app.img.set_source(Bitmap.solid(3, 3, BLUE))
        self.assertEqual(frame(apps[0]), frame(apps[1]), "new source")
        for app in apps:
            app.img.x = 5
        self.assertEqual(frame(apps[0]), frame(apps[1]), "moved")


class TestErrors(unittest.TestCase):
    def test_a_bad_source_is_shown_not_raised(self):
        img = Image(0, 0, 30, 2, source=b"this is no picture")
        self.assertIsNone(img.bitmap)
        self.assertIn("unknown image format", img.error)
        scr = _draw(img)
        row = "".join(scr.ch[0:30])
        self.assertTrue(row.startswith("[image: unknown image format"), row)

    def test_a_missing_file_is_shown_not_raised(self):
        img = Image(0, 0, 20, 2, source=os.path.join(REPO, "no", "such.png"))
        self.assertTrue(img.error)
        _draw(img)

    def test_the_error_text_stays_inside_the_rect(self):
        img = Image(1, 1, 6, 1, source=b"junk")
        scr = _draw(img, 12, 3)
        painted = {(i % 12, i // 12) for i, ch in enumerate(scr.ch) if ch != "~"}
        self.assertEqual(painted, {(x, 1) for x in range(1, 7)})

    def test_control_characters_in_an_error_never_reach_the_screen(self):
        img = Image(0, 0, 40, 1, source=b"junk")
        img.error = ("bad " + chr(27) + "[2J" + chr(7) + chr(155) + "31m name"
                     + chr(13) + chr(10))
        scr = _draw(img)
        row = "".join(scr.ch[0:40])
        self.assertTrue(all(32 <= ord(c) < 127 or ord(c) >= 160 for c in row), repr(row))
        self.assertIn("bad ?[2J??31m name", row)

    def test_a_good_source_clears_the_error(self):
        img = Image(0, 0, 4, 2, source=b"junk")
        img.set_source(Bitmap.solid(2, 2, RED))
        self.assertEqual(img.error, "")
        self.assertIsNotNone(img.bitmap)

    def test_sources_load_from_bytes_and_paths(self):
        png = encode_png(Bitmap.solid(2, 2, GREEN))
        self.assertEqual(Image(0, 0, 2, 1, source=png).bitmap.pixel(0, 0), GREEN + (255,))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pic.png")
            with open(path, "wb") as f:
                f.write(png)
            img = Image(0, 0, 2, 1, source=path)
            self.assertEqual(img.bitmap.pixel(1, 1), GREEN + (255,))
            self.assertEqual(img.source, path)


class TestChrome(unittest.TestCase):
    def test_a_frame_takes_its_inset(self):
        img = Image(0, 0, 6, 4, source=Bitmap.solid(4, 4, RED), fit="stretch",
                    frame="box", title="Pic")
        scr = _draw(img)
        self.assertEqual((scr.ch[0], scr.ch[5]), ("┌", "┐"))
        self.assertEqual(_cell(scr, 1, 1)[2], _hex(RED))
        self.assertEqual(_cell(scr, 4, 2)[2], _hex(RED))
        self.assertEqual(_cell(scr, 0, 1)[0], "│")

    def test_plain_mode_draws_an_ascii_ramp(self):
        img = Image(0, 0, 3, 1, fit="stretch",
                    source=_bmp([[(0, 0, 0), (128, 128, 128), WHITE]] * 2))
        scr = _draw(img, plain=True)
        chars = "".join(scr.ch[0:3])
        self.assertTrue(chars.isascii(), chars)
        self.assertEqual(chars[0], " ")
        self.assertEqual(chars[2], "@")
        self.assertNotIn(chars[1], " @")

    def test_too_small_for_anything_draws_nothing(self):
        img = Image(0, 0, 2, 2, source=Bitmap.solid(2, 2, RED), frame="box")
        _draw(img)                                           # must not raise


class TestInLayouts(unittest.TestCase):
    def test_declared_resizable_both_ways(self):
        self.assertEqual(Image.stretch, "both")
        self.assertFalse(Image(0, 0, 4, 2).focusable)

    def test_a_flex_resizes_the_picture(self):
        img = Image(0, 0, 4, 2, source=Bitmap.solid(4, 4, RED), fit="stretch")
        flex = Flex(0, 0, 10, 3, children=[img])
        self.assertEqual((img.x, img.y, img.w, img.h), (0, 0, 10, 3))
        scr = Screen(12, 6)
        scr.fill(0, 0, 12, 6, "~", "text", "desktopBg")
        flex.draw(scr, PAL, None, False)
        self.assertEqual(sum(1 for b in scr.bg if b == _hex(RED)), 30)
        place(flex, 0, 0, 4, 2)
        scr.fill(0, 0, 12, 6, "~", "text", "desktopBg")
        flex.draw(scr, PAL, None, False)
        self.assertEqual(sum(1 for b in scr.bg if b == _hex(RED)), 8)


class TestSpec(unittest.TestCase):
    def test_a_path_source_round_trips(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pic.png")
            with open(path, "wb") as f:
                f.write(encode_png(Bitmap.solid(2, 2, BLUE)))
            img = Image(3, 4, 12, 5, source=path, fit="cover", align="end",
                        bg="winBg2", title="T", frame="box")
            d2 = img.to_spec()
            self.assertEqual((d2["kind"], d2["source"], d2["fit"]), ("image", path, "cover"))
            again = Widget.from_spec(d2)
            self.assertEqual(again.to_spec(), d2)
            self.assertEqual(again.bitmap.pixel(0, 0), BLUE + (255,))

    def test_bytes_and_bitmap_sources_are_left_out(self):
        for source in (encode_png(Bitmap.solid(1, 1, RED)), Bitmap.solid(1, 1, RED)):
            self.assertNotIn("source", Image(0, 0, 2, 1, source=source).to_spec())
        self.assertIsNone(Widget.from_spec(Image(0, 0, 2, 1).to_spec()).bitmap)


class TestRendererColourCache(unittest.TestCase):
    def _paint(self, scr, frame):
        for i in range(scr.cols * scr.rows):
            fg = "#%02x%02x%02x" % (i % 256, frame * 7 % 256, (i * 3 + frame) % 256)
            bg = "#%02x%02x%02x" % (frame * 11 % 256, i % 256, (i + frame * 5) % 256)
            scr.put(i % scr.cols, i // scr.cols, "▀", fg, bg)

    def test_a_small_cap_gives_the_same_bytes(self):
        capped, free = Screen(20, 6), Screen(20, 6)
        capped.SGR_CACHE_MAX = 16
        for frame in range(8):
            self._paint(capped, frame)
            self._paint(free, frame)
            self.assertEqual(capped.render(PAL), free.render(PAL), "frame %d" % frame)

    def test_the_caches_stop_growing(self):
        scr = Screen(20, 6)
        scr.use_core = False        # the caches of the Python emitter
        scr.SGR_CACHE_MAX = 64
        sizes = []
        for frame in range(12):
            self._paint(scr, frame)
            scr.render(PAL)
            sizes.append(max(len(scr._sgr_cache), len(scr._fg_cache),
                             len(scr._bg_cache), len(scr._fgbg_cache)))
        self.assertLessEqual(max(sizes), 64 + 2 * 20 * 6)
        free = Screen(20, 6)
        free.use_core = False
        for frame in range(12):
            self._paint(free, frame)
            free.render(PAL)
        self.assertGreater(len(free._sgr_cache) + len(free._fgbg_cache), max(sizes))

    def test_the_default_cap(self):
        self.assertEqual(Screen.SGR_CACHE_MAX, 16384)


if __name__ == "__main__":
    unittest.main()
