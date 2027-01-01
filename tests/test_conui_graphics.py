"""
Pixel graphics: ``Screen.graphic`` (pictures the terminal draws itself, laid
over cells), the kitty and sixel encoders in ``console_ui.termgfx``, and
``Image(protocol=...)``.

No terminal is involved: the tests read the bytes ``Screen.render`` returns.
The sixel output is decoded again by a small decoder written here.
"""
import base64
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import termgfx  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.imagefmt import Bitmap, decode_png  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Label  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402

ESC = chr(27)
PAL = {"winBg": "#000000", "text": "#cccccc", "border": "#444444",
       "title": "#ffffff", "textDim": "#888888", "desktopBg": "#101010"}
RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)


def _bmp(rows):
    data = b"".join(bytes(p) if len(p) == 4 else bytes(p) + bytes([255])
                    for row in rows for p in row)
    return Bitmap(len(rows[0]), len(rows), data)


def _scr(cols=20, rows=6):
    scr = Screen(cols, rows)
    scr.fill(0, 0, cols, rows, " ", "text", "winBg")
    scr.render(PAL)                         # the first full frame is out of the way
    return scr


class TestScreenGraphics(unittest.TestCase):
    def _reg(self, scr, key="pic", x=3, y=1, cols=4, rows=2, **kw):
        log = kw.pop("log", None)

        def draw(first):
            if log is not None:
                log.append(first)
            return "<DRAW %s%s>" % (key, " first" if first else "")

        return scr.graphic(key, x, y, cols, rows, draw, **kw)

    def test_a_graphic_is_drawn_at_its_cell_after_the_cells(self):
        scr = _scr()
        scr.put(0, 0, "x", "text", "winBg")
        self.assertTrue(self._reg(scr))
        out = scr.render(PAL)
        self.assertIn(ESC + "[2;4H<DRAW pic first>", out)
        self.assertLess(out.index("x"), out.index("<DRAW"))

    def test_an_unchanged_graphic_is_not_sent_again(self):
        scr = _scr()
        self._reg(scr)
        scr.render(PAL)
        self._reg(scr)
        self.assertNotIn("<DRAW", scr.render(PAL))

    def test_a_graphic_that_is_not_registered_again_is_erased(self):
        scr = _scr()
        self._reg(scr, erase="<ERASE>")
        scr.render(PAL)
        out = scr.render(PAL)
        self.assertIn("<ERASE>", out)
        self.assertNotIn("<DRAW", out)
        self.assertNotIn("<ERASE>", scr.render(PAL))        # once

    def test_a_moved_graphic_is_erased_and_drawn_again_without_first(self):
        scr = _scr()
        self._reg(scr, erase="<ERASE>")
        scr.render(PAL)
        self._reg(scr, x=8, erase="<ERASE>")
        out = scr.render(PAL)
        self.assertLess(out.index("<ERASE>"), out.index("<DRAW pic>"))
        self.assertIn(ESC + "[2;9H<DRAW pic>", out)

    def test_without_an_erase_string_the_cells_under_it_are_repainted(self):
        scr = _scr()
        self._reg(scr)                              # sixel style: no erase
        scr.render(PAL)
        out = scr.render(PAL)                       # gone: its 4 x 2 cells come again
        self.assertIn(ESC + "[2;4H", out)
        self.assertIn(ESC + "[3;4H", out)
        self.assertEqual(scr.render(PAL), "")       # and then nothing

    def test_a_volatile_graphic_is_redrawn_when_cells_under_it_are_repainted(self):
        scr = _scr()
        self._reg(scr, volatile=True)
        scr.render(PAL)
        scr.put(4, 1, "z", "text", "winBg")         # inside its rect
        self._reg(scr, volatile=True)
        self.assertIn("<DRAW pic>", scr.render(PAL))
        scr.put(15, 4, "q", "text", "winBg")        # outside
        self._reg(scr, volatile=True)
        self.assertNotIn("<DRAW", scr.render(PAL))

    def test_a_durable_graphic_survives_cells_being_repainted(self):
        scr = _scr()
        self._reg(scr, erase="<ERASE>")
        scr.render(PAL)
        scr.put(4, 1, "z", "text", "winBg")
        self._reg(scr, erase="<ERASE>")
        out = scr.render(PAL)
        self.assertNotIn("<DRAW", out)
        self.assertNotIn("<ERASE>", out)

    def test_a_full_repaint_starts_every_graphic_over(self):
        scr = _scr()
        self._reg(scr, erase="<ERASE>")
        scr.render(PAL)
        self._reg(scr, erase="<ERASE>")
        out = scr.render(PAL, full=True)
        self.assertIn("<ERASE>", out)
        self.assertIn("<DRAW pic first>", out)

    def test_after_a_resize_every_graphic_is_first_again(self):
        scr = _scr()
        self._reg(scr, erase="<ERASE>")
        scr.render(PAL)
        scr.resize(30, 8)
        self._reg(scr, erase="<ERASE>")
        out = scr.render(PAL)
        self.assertIn("<ERASE>", out)
        self.assertIn("<DRAW pic first>", out)

    def test_graphics_can_be_switched_off_for_a_frame(self):
        scr = _scr()
        scr.graphics_enabled = False
        self.assertFalse(self._reg(scr))
        self.assertNotIn("<DRAW", scr.render(PAL))

    def test_a_mask_render_leaves_graphics_alone(self):
        scr = _scr()
        self._reg(scr)
        out = scr.render(PAL, mask=bytearray(b"\x01") * (20 * 6))
        self.assertNotIn("<DRAW", out)
        self.assertIn("<DRAW pic first>", scr.render(PAL))

    def test_drop_graphics_erases_everything_shown(self):
        scr = _scr()
        self._reg(scr, key="a", erase="<ERASE a>")
        self._reg(scr, key="b", x=10, erase="<ERASE b>")
        scr.render(PAL)
        out = scr.drop_graphics()
        self.assertIn("<ERASE a>", out)
        self.assertIn("<ERASE b>", out)
        self.assertEqual(scr.drop_graphics(), "")

    def test_two_graphics_keep_their_own_state(self):
        scr = _scr()
        self._reg(scr, key="a")
        self._reg(scr, key="b", x=10)
        out = scr.render(PAL)
        self.assertIn("<DRAW a first>", out)
        self.assertIn("<DRAW b first>", out)
        self._reg(scr, key="a")
        self._reg(scr, key="b", x=12)
        out = scr.render(PAL)
        self.assertNotIn("<DRAW a", out)
        self.assertIn("<DRAW b>", out)


class TestKittyEncoding(unittest.TestCase):
    def test_upload_is_base64_png_in_chunks(self):
        bmp = _bmp([[RED, GREEN], [BLUE, (9, 8, 7, 128)]])
        out = termgfx.kitty_upload(7, bmp)
        parts = re.findall(ESC + r"_G([^;]*);([^" + ESC + r"]*)" + ESC + r"\\", out)
        self.assertTrue(parts)
        head = dict(kv.split("=") for kv in parts[0][0].split(","))
        self.assertEqual((head["a"], head["f"], head["i"], head["q"]), ("t", "100", "7", "2"))
        back = decode_png(base64.b64decode("".join(p[1] for p in parts)))
        self.assertEqual((back.w, back.h, back.data), (2, 2, bmp.data))
        self.assertEqual(parts[-1][0].split(",")[-1], "m=0")

    def test_a_large_upload_is_split_and_flagged(self):
        import random
        rnd = random.Random(1)
        noisy = Bitmap(80, 80, bytes(rnd.randrange(256) for _ in range(80 * 80 * 4)))
        out = termgfx.kitty_upload(3, noisy)
        parts = re.findall(ESC + r"_G([^;]*);([^" + ESC + r"]*)" + ESC + r"\\", out)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p[1]) <= 4096 for p in parts))
        self.assertTrue(all("m=1" in p[0] for p in parts[:-1]))
        self.assertIn("m=0", parts[-1][0])
        self.assertNotIn("a=t", parts[1][0])                # only the first names the action

    def test_place_and_delete(self):
        self.assertEqual(termgfx.kitty_place(7, 12, 5),
                         ESC + "_Ga=p,i=7,c=12,r=5,C=1,q=2" + ESC + "\\")
        self.assertEqual(termgfx.kitty_delete(7), ESC + "_Ga=d,d=I,i=7,q=2" + ESC + "\\")


def _sixel_decode(text):
    """Pixels of a sixel string as ``{(x, y): (r, g, b)}``."""
    assert text.startswith(ESC + "P") and text.endswith(ESC + "\\"), text[:20]
    body = text[text.index("q") + 1:-2]
    palette, pixels = {}, {}
    x = y = 0
    colour = None
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '"':
            m = re.match(r'"[0-9;]*', body[i:])
            i += m.end()
        elif ch == "#":
            m = re.match(r"#(\d+)(?:;(\d+);(\d+);(\d+);(\d+))?", body[i:])
            n = int(m.group(1))
            if m.group(2):
                palette[n] = tuple(int(round(int(v) * 255 / 100.0)) for v in m.group(3, 4, 5))
            colour = n
            i += m.end()
        elif ch == "!":
            m = re.match(r"!(\d+)(.)", body[i:])
            bits = ord(m.group(2)) - 63
            for _ in range(int(m.group(1))):
                for k in range(6):
                    if bits >> k & 1:
                        pixels[(x, y + k)] = palette[colour]
                x += 1
            i += m.end()
        elif ch == "$":
            x = 0
            i += 1
        elif ch == "-":
            x = 0
            y += 6
            i += 1
        else:
            bits = ord(ch) - 63
            for k in range(6):
                if bits >> k & 1:
                    pixels[(x, y + k)] = palette[colour]
            x += 1
            i += 1
    return pixels


class TestSixelEncoding(unittest.TestCase):
    def test_the_stream_decodes_back_to_the_picture(self):
        import random
        rnd = random.Random(2)
        w, h = 17, 15                                   # not a multiple of 6
        bmp = Bitmap(w, h, b"".join(bytes([rnd.randrange(256), rnd.randrange(256),
                                           rnd.randrange(256), 255]) for _ in range(w * h)))
        pixels = _sixel_decode(termgfx.sixel(bmp))
        self.assertEqual(len(pixels), w * h)
        for y in range(h):
            for x in range(w):
                got, want = pixels[(x, y)], bmp.pixel(x, y)[:3]
                # 255 colours fit: each as near as a percent of sixel is
                self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(got, want)), (x, y, got, want))

    def test_flat_colours_are_exact_enough_and_runs_are_compressed(self):
        bmp = Bitmap.solid(60, 12, RED)
        out = termgfx.sixel(bmp)
        pixels = _sixel_decode(out)
        self.assertEqual(set(pixels.values()), {(255, 0, 0)})
        self.assertEqual(len(pixels), 60 * 12)
        self.assertIn("!60", out)                       # one run a band, not 60 characters
        self.assertLess(len(out), 120)

    def test_transparent_pixels_are_left_unset(self):
        bmp = _bmp([[RED, (0, 0, 0, 0)], [(0, 0, 0, 0), BLUE]] * 3)
        pixels = _sixel_decode(termgfx.sixel(bmp))
        self.assertEqual(sorted(pixels), [(0, 0), (0, 2), (0, 4), (1, 1), (1, 3), (1, 5)])

    def test_the_header_says_transparent_background_and_the_size(self):
        out = termgfx.sixel(Bitmap.solid(7, 9, GREEN))
        self.assertTrue(out.startswith(ESC + "P0;1;0q"))
        self.assertIn('"1;1;7;9', out)

    def test_sixteen_colours_come_out_exact(self):
        """No dithering where the palette has room, also not with 16."""
        import random
        rnd = random.Random(3)
        steps = (0, 51, 102, 153, 204, 255)             # whole percents
        colours = [(r, g, b, 255) for r in steps for g in steps for b in steps]
        colours = rnd.sample(colours, 16)
        bmp = _bmp([[rnd.choice(colours) for _x in range(40)] for _y in range(30)])
        for count in (16, 256):
            pixels = _sixel_decode(termgfx.sixel(bmp, count))
            self.assertEqual(pixels, {(x, y): bmp.pixel(x, y)[:3]
                                      for x in range(40) for y in range(30)})

    def test_a_gradient_uses_the_whole_palette(self):
        w, h = 160, 120
        bmp = Bitmap(w, h, b"".join(bytes((x * 255 // w, y * 255 // h, (x + y) * 255 // (w + h), 255))
                                    for y in range(h) for x in range(w)))
        for count in (16, 256, 1024):
            text = termgfx.sixel(bmp, count)
            told = [int(n) for n in re.findall(r"#(\d+);2;", text)]
            self.assertLessEqual(len(told), count)
            self.assertGreaterEqual(len(told), count * 95 // 100)
            self.assertEqual(told, list(range(len(told))))
            self.assertEqual(set(told), {int(n) for n in re.findall(r"#(\d+)(?![\d;])", text)})
            # the error of a pixel goes to its neighbours: the mean colour stays
            # (not at the edges: a palette of means does not reach the outermost
            # colours)
            pixels = _sixel_decode(text)
            self.assertEqual(len(pixels), w * h)
            for y0 in (40,):
                for x0 in (40, 80):
                    at = [(x, y) for y in range(y0, y0 + 40) for x in range(x0, x0 + 40)]
                    for k in range(3):
                        got = sum(pixels[p][k] for p in at) / 1600.0
                        want = sum(bmp.pixel(*p)[k] for p in at) / 1600.0
                        self.assertLess(abs(got - want), 2, (count, x0, y0, k))

    def test_the_number_of_colours_is_the_one_of_the_terminal(self):
        import random
        rnd = random.Random(5)
        bmp = Bitmap(64, 64, bytes(rnd.randrange(256) if i % 4 != 3 else 255
                                   for i in range(64 * 64 * 4)))

        def used():
            return len(re.findall(r"#\d+;2;", termgfx.sixel(bmp)))

        saved = termgfx.found()
        self.addCleanup(termgfx.tell, saved)
        for told, low, high in ((None, 240, 256), (2, 16, 16), (16, 16, 16), (64, 60, 64),
                                (1024, 900, 1024), (65536, 900, 1024)):
            termgfx.tell(told and termgfx.Found(("sixel", "cells"), told, None))
            self.assertTrue(low <= used() <= high, (told, used()))

    def test_squares_of_pixels(self):
        bmp = _bmp([[RED, BLUE, (0, 0, 0, 0)], [GREEN, RED, BLUE]])
        for grain in (1, 2, 4, 7):
            text = termgfx.sixel(bmp, grain=grain)
            self.assertIn('"1;1;%d;%d' % (3 * grain, 2 * grain), text)
            pixels = _sixel_decode(text)
            self.assertEqual(pixels, {(x, y): bmp.pixel(x // grain, y // grain)[:3]
                                      for x in range(3 * grain) for y in range(2 * grain)
                                      if bmp.pixel(x // grain, y // grain)[3]})

    def test_the_work_for_a_large_picture_is_bounded(self):
        """Counted, not timed: the pixels that are dithered, and the colours
        the cut begins with."""
        class Kernel(object):
            sixel_palette = None

        saved = termgfx._core
        self.addCleanup(setattr, termgfx, "_core", saved)
        for core, limit in ((None, termgfx.SIXEL_WORK[1]), (Kernel, termgfx.SIXEL_WORK[0])):
            Kernel.sixel_palette = staticmethod(lambda *args: None)
            termgfx._core = core
            self.assertEqual(termgfx.sixel_grain(300, 200), 1)
            for w, h in ((4000, 4000), (16000000, 1), (1, 16000000), (1920, 1080)):
                grain = termgfx.sixel_grain(w, h)
                self.assertLessEqual((w // grain) * (h // grain), limit)
                self.assertTrue(grain == 1 or (w // (grain - 1)) * (h // (grain - 1)) > limit)
                grain = termgfx.sixel_grain(w, h, moving=True)
                self.assertLessEqual((w // grain) * (h // grain), limit // 8)
        many = [(r, g, b) for r in range(0, 256, 4) for g in range(0, 256, 4)
                for b in range(0, 256, 8)]
        self.assertGreater(len(many), termgfx._BUCKETS)
        seen, measure = [], termgfx._measure
        termgfx._measure = lambda box: seen.append(len(box)) or measure(box)
        self.addCleanup(setattr, termgfx, "_measure", measure)
        termgfx._palette(many, 256)
        self.assertLessEqual(max(seen), termgfx._BUCKETS)
        self.assertLessEqual(len(seen), 2 * 256)


class TestAutoProtocol(unittest.TestCase):
    def test_terminals_known_for_the_kitty_protocol(self):
        for env in ({"KITTY_WINDOW_ID": "1"}, {"TERM": "xterm-kitty"},
                    {"TERM_PROGRAM": "WezTerm"}, {"TERM_PROGRAM": "ghostty"},
                    {"TERM": "xterm-ghostty"}):
            self.assertEqual(termgfx.auto_protocol(env), "kitty", env)

    def test_everything_else_stays_on_cells(self):
        for env in ({}, {"TERM": "xterm-256color"}, {"TERM_PROGRAM": "Apple_Terminal"},
                    {"WT_SESSION": "abc"}):
            self.assertEqual(termgfx.auto_protocol(env), "cells", env)


class TestImageProtocols(unittest.TestCase):
    def _draw(self, img, scr=None):
        scr = scr or _scr(30, 10)
        img.draw(scr, PAL, None, False)
        return scr, scr.render(PAL)

    def test_cells_is_the_default_and_registers_nothing(self):
        img = Image(1, 1, 8, 4, source=Bitmap.solid(4, 4, RED))
        self.assertEqual(img.protocol, "cells")
        _scr_, out = self._draw(img)
        self.assertNotIn(ESC + "_G", out)
        self.assertNotIn(ESC + "P", out)

    def test_kitty_uploads_the_picture_and_places_it_in_the_box(self):
        src = _bmp([[RED, GREEN], [BLUE, RED]])
        img = Image(2, 1, 8, 4, source=src, protocol="kitty", fit="stretch")
        scr, out = self._draw(img)
        parts = re.findall(ESC + r"_G([^;" + ESC + r"]*)(?:;([^" + ESC + r"]*))?" + ESC + r"\\", out)
        upload = [p for p in parts if "f=100" in p[0]]
        self.assertEqual(len(upload), 1)
        self.assertEqual(decode_png(base64.b64decode(upload[0][1])).data, src.data)
        place = [p[0] for p in parts if p[0].startswith("a=p")]
        self.assertEqual(len(place), 1)
        self.assertIn("c=8,r=4", place[0])
        self.assertIn(ESC + "[2;3H" + ESC + "_G", out)          # at the widget's cell
        # the cells under it are blank in the background role
        self.assertEqual({(scr.ch[y * 30 + x], scr.bg[y * 30 + x])
                          for x in range(2, 10) for y in range(1, 5)}, {(" ", "winBg")})

    def test_contain_places_a_box_of_the_pictures_shape(self):
        img = Image(0, 0, 20, 4, source=Bitmap.solid(10, 10, RED), protocol="kitty")
        _scr_, out = self._draw(img)
        # a square picture in cells twice as high as wide: 8 columns by 4 rows
        self.assertIn("c=8,r=4", out)
        self.assertIn(ESC + "[1;7H" + ESC + "_G", out)          # centred: column 6

    def test_a_steady_picture_is_sent_once(self):
        img = Image(0, 0, 8, 4, source=Bitmap.solid(4, 4, RED), protocol="kitty")
        scr, _out = self._draw(img)
        img.draw(scr, PAL, None, False)
        self.assertNotIn(ESC + "_G", scr.render(PAL))

    def test_moving_it_places_again_without_uploading_again(self):
        img = Image(0, 0, 8, 4, source=Bitmap.solid(4, 4, RED), protocol="kitty", fit="stretch")
        scr, _out = self._draw(img)
        img.x = 5
        img.draw(scr, PAL, None, False)
        out = scr.render(PAL)
        self.assertIn("a=d", out)
        self.assertIn("a=p", out)
        self.assertNotIn("f=100", out)

    def test_a_new_source_uploads_again(self):
        img = Image(0, 0, 8, 4, source=Bitmap.solid(4, 4, RED), protocol="kitty")
        scr, _out = self._draw(img)
        img.set_source(Bitmap.solid(4, 4, BLUE))
        img.draw(scr, PAL, None, False)
        out = scr.render(PAL)
        self.assertIn("f=100", out)
        self.assertIn("a=d", out)

    def test_sixel_sends_a_picture_scaled_to_the_cell_size(self):
        img = Image(1, 1, 4, 2, source=Bitmap.solid(2, 2, GREEN), protocol="sixel", fit="stretch")
        img.cell_px = (5, 10)
        _scr_, out = self._draw(img)
        start = out.index(ESC + "P")
        pixels = _sixel_decode(out[start:out.index(ESC + "\\", start) + 2])
        self.assertEqual(len(pixels), 20 * 20)                 # 4 x 5 by 2 x 10 pixels
        self.assertEqual(set(pixels.values()), {(0, 255, 0)})

    def test_graphics_off_falls_back_to_cells(self):
        img = Image(0, 0, 4, 2, source=Bitmap.solid(4, 4, RED), protocol="kitty", fit="stretch")
        scr = _scr(30, 10)
        scr.graphics_enabled = False
        img.draw(scr, PAL, None, False)
        self.assertEqual(scr.bg[0], "#ff0000")
        self.assertNotIn(ESC + "_G", scr.render(PAL))

    def test_plain_mode_falls_back_to_the_ascii_ramp(self):
        img = Image(0, 0, 4, 2, source=Bitmap.solid(4, 4, (255, 255, 255)), protocol="kitty")
        scr = _scr(30, 10)
        scr.plain = True
        img.draw(scr, PAL, None, False)
        self.assertEqual(scr.ch[0], "@")

    def test_an_image_with_a_pixel_protocol_is_never_replayed_from_the_draw_cache(self):
        self.assertTrue(Image(0, 0, 4, 2).cache_draw)
        self.assertFalse(Image(0, 0, 4, 2, protocol="kitty").cache_draw)
        self.assertFalse(Image(0, 0, 4, 2, protocol="sixel").cache_draw)
        img = Image(0, 0, 4, 2)
        img.protocol = "kitty"
        self.assertFalse(img.cache_draw)

    def test_auto_follows_the_environment(self):
        img = Image(0, 0, 4, 2, source=Bitmap.solid(2, 2, RED), protocol="auto")
        saved = termgfx.auto_protocol
        try:
            termgfx.auto_protocol = lambda env=None: "kitty"
            _scr_, out = self._draw(img)
            self.assertIn(ESC + "_G", out)
            termgfx.auto_protocol = lambda env=None: "cells"
            _scr_, out = self._draw(img)
            self.assertNotIn(ESC + "_G", out)
        finally:
            termgfx.auto_protocol = saved

    def test_spec_round_trip(self):
        from console_ui.widgets import Widget
        img = Image(0, 0, 4, 2, protocol="sixel")
        again = Widget.from_spec(img.to_spec())
        self.assertEqual(again.protocol, "sixel")
        self.assertEqual(Image(0, 0, 4, 2, protocol="bogus").protocol, "cells")


class TestGraphicsInTheApp(unittest.TestCase):
    def _app(self):
        app = App(cols=40, rows=12)
        app.intro = None
        app.img = app.add(Image(2, 2, 8, 4, source=Bitmap.solid(4, 4, RED), protocol="kitty"))
        app.add(Label(20, 2, "text"))
        return app

    def _frame(self, app):
        app._compose(app.screen)
        return app.screen.render(app.palette)

    def test_the_picture_is_sent_with_the_first_frame_only(self):
        app = self._app()
        self.assertIn("f=100", self._frame(app))
        self.assertNotIn(ESC + "_G", self._frame(app))

    def test_an_overlay_takes_the_picture_down_and_cells_stand_in(self):
        app = self._app()
        self._frame(app)
        app.overlay = lambda scr: scr.box(5, 3, 20, 5)
        out = self._frame(app)
        self.assertIn("a=d", out)                      # the placement is deleted
        self.assertNotIn("a=p", out)
        self.assertEqual(app.screen.bg[2 * 40 + 2], "#ff0000")  # half blocks instead
        app.overlay = None
        out = self._frame(app)
        self.assertIn("a=p", out)                      # and it comes back

    def test_quitting_erases_the_picture(self):
        app = self._app()
        self._frame(app)
        sent = []
        app._emit = sent.append
        app._drop_graphics()
        self.assertIn("a=d", "".join(sent))


if __name__ == "__main__":
    unittest.main()
