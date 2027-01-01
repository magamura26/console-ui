"""Zoom and pan of the ``Image`` widget: the steps and their ends, the point that
stays, the edges, a widget that changes its size, and that every engine shows
the same part of the picture."""
import os
import random
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from console_ui import termgfx  # noqa: E402
from console_ui import widgets_image as W  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.imagefmt import Bitmap, decode_png  # noqa: E402
from test_conui_graphics import _sixel_decode  # noqa: E402

THEME = {"winBg": "#102030"}


def noise(w, h, seed=1):
    rnd = random.Random(seed)
    return Bitmap(w, h, b"".join(bytes((rnd.randrange(256), rnd.randrange(256),
                                        rnd.randrange(256), 255)) for _ in range(w * h)))


def places(w, h):
    """A picture whose pixels say where they are: red the column, green the row."""
    return Bitmap(w, h, b"".join(bytes((x * 255 // max(1, w - 1), y * 255 // max(1, h - 1), 0, 255))
                                 for y in range(h) for x in range(w)))


class Part(unittest.TestCase):
    def test_a_part_is_cut_out_of_the_scaled_picture(self):
        rnd = random.Random(4)
        for _ in range(200):
            src = noise(rnd.randint(1, 9), rnd.randint(1, 9), rnd.random())
            # longer in both ways, or left as it is: exact
            fw, fh = src.w * rnd.randint(1, 5) + rnd.randint(0, 3), src.h * rnd.randint(1, 5)
            w, h = rnd.randint(1, fw), rnd.randint(1, fh)
            x, y = rnd.randint(0, fw - w), rnd.randint(0, fh - h)
            self.assertEqual(W._part(src, fw, fh, x, y, w, h).data,
                             src.scaled(fw, fh).crop(x, y, w, h).data, (src.w, src.h, fw, fh))

    def test_the_size_is_the_one_that_was_asked_for(self):
        src = places(40, 30)
        for fw, fh in ((20, 15), (39, 31), (41, 7), (80, 200), (1, 1)):
            for w, h in ((fw, fh), (max(1, fw // 2), max(1, fh // 3)), (1, 1)):
                got = W._part(src, fw, fh, fw - w, fh - h, w, h)
                self.assertEqual((got.w, got.h), (w, h))
                # the lower right end of the picture
                self.assertGreater(got.pixel(w - 1, h - 1)[0], 250 - 256 // fw)

    def test_the_work_goes_by_what_shows(self):
        """One pixel of a huge size is as cheap as one of a small one."""
        got = W._part(noise(3, 3), 3 * 10 ** 6, 3 * 10 ** 6, 10 ** 6, 10 ** 6, 5, 4)
        self.assertEqual((got.w, got.h, len(set(got.data[0::4]))), (5, 4, 1))


class Zoom(unittest.TestCase):
    def image(self, w=40, h=10, source=None, **kw):
        return W.Image(0, 0, w, h, source=source or places(160, 80), **kw)

    def seen(self, im):
        """``(first column, last column, first row, last row)`` of the picture
        in the cells, as shares of 255."""
        _dx, _dy, cw, ch = im.frame_inset()
        img, _ox, _oy = im._fitted(cw, ch)
        a, b = img.pixel(0, 0), img.pixel(img.w - 1, img.h - 1)
        return a[0], b[0], a[1], b[1]

    def test_the_steps_and_their_ends(self):
        im = self.image()
        seen = []
        while im.zoom_step(1):
            seen.append(im.zoom)
        self.assertEqual(seen, [125, 150, 200, 300, 400])
        self.assertFalse(im.zoom_step(1))
        while im.zoom_step(-1):
            seen.append(im.zoom)
        self.assertEqual(seen[5:], [300, 200, 150, 125, 100, 75, 67, 50, 33, 25, 10])
        self.assertFalse(im.zoom_step(-1))
        self.assertTrue(im.zoom_to(100))
        self.assertFalse(im.zoom_to(100))
        for asked, got in ((1000, 400), (1, 10), (110, 110)):
            im.zoom_to(asked)
            self.assertEqual(im.zoom, got)
        im.zoom_step(1)
        self.assertEqual(im.zoom, 125)

    def test_a_hundred_percent_is_the_picture_as_it_was(self):
        im, plain = self.image(), self.image()
        im.zoom_to(300)
        im.pan(5, 5)
        im.zoom_to(100)
        for mode in ("half", "quad", "braille"):
            im.mode = plain.mode = mode
            self.assertEqual(im._cell_rows(40, 10, THEME, False),
                             plain._cell_rows(40, 10, THEME, False))

    def test_a_small_zoom_is_whole_and_in_the_middle(self):
        im = self.image()
        im.zoom_to(50)
        img, ox, oy = im._fitted(40, 10)
        self.assertEqual((img.w, img.h, ox, oy), (20, 10, 10, 5))
        self.assertFalse(im.can_pan())
        self.assertFalse(im.pan(1, 1))

    def test_pan_stops_at_the_edges(self):
        im = self.image()
        self.assertFalse(im.pan(1, 0))          # 100 %: nothing is hidden
        im.zoom_to(200)
        left, right, top, bottom = self.seen(im)
        self.assertTrue(60 < left < 68 and 187 < right < 195 and 60 < top < 72
                        and 183 < bottom < 195, self.seen(im))
        self.assertTrue(im.pan(-1000, 0))
        self.assertLessEqual(self.seen(im)[0], 1)
        self.assertFalse(im.pan(-1, 0))
        self.assertTrue(im.pan(1000, 1000))
        self.assertTrue(self.seen(im)[1] >= 253 and self.seen(im)[3] >= 251, self.seen(im))
        self.assertFalse(im.pan(1, 1))
        # one step back moves at once: nothing was counted past the edge
        before = self.seen(im)
        self.assertTrue(im.pan(-4, 0))
        self.assertLess(self.seen(im)[0], before[0])

    def test_only_the_side_that_is_larger_moves(self):
        im = self.image(source=places(160, 20))     # 40 x 2.5 cells
        im.zoom_to(200)
        self.assertTrue(im.can_pan())
        self.assertFalse(im.pan(0, 3))
        self.assertTrue(im.pan(3, 0))

    def test_the_middle_stays_the_middle(self):
        im = self.image()
        im.zoom_to(400)
        im.pan(-20, 8)
        look = im.look
        for percent in (300, 400, 200, 400):
            im.zoom_to(percent)
            for a, b in zip(im.look, look):
                self.assertAlmostEqual(a, b)

    def test_a_point_under_the_pointer_stays(self):
        im = self.image()
        im.zoom_to(200)

        def under(x, y):
            img, ox, oy = im._fitted(40, 10)
            return img.pixel(x - ox, 2 * y - oy)[:2]

        for at in ((30, 7), (5, 2), (20, 5)):
            im.zoom_to(200)
            im.look = (0.5, 0.5)
            before = under(*at)
            for percent in (300, 400, 200):
                im.zoom_to(percent, at)
                for a, b in zip(before, under(*at)):
                    self.assertLessEqual(abs(a - b), 10, (at, percent))

    def test_another_size_of_the_widget_keeps_zoom_and_place(self):
        im = self.image()
        im.zoom_to(300)
        im.pan(1000, 0)
        im.w, im.h = 80, 40
        self.assertEqual(im.zoom, 300)
        self.assertGreaterEqual(self.seen(im)[1], 253)
        look = im.look
        im.w, im.h = 1, 1
        im._cell_rows(1, 1, THEME, False)
        im.w, im.h = 40, 10
        self.assertEqual(im.look, look)
        self.assertGreaterEqual(self.seen(im)[1], 253)

    def test_nothing_to_zoom(self):
        for im in (W.Image(0, 0, 10, 5), self.image(w=0), self.image(fit="cover"),
                   self.image(fit="stretch"), self.image(fit="none")):
            self.assertFalse(im.zoom_step(1))
            self.assertFalse(im.pan(1, 1))
            self.assertEqual(im.zoom, 100)

    def test_a_tiny_picture(self):
        for size in ((1, 1), (1, 300), (300, 1), (16, 16)):
            for mode in ("half", "quad", "braille"):
                im = self.image(source=noise(*size), mode=mode)
                for percent in im.ZOOMS:
                    im.zoom_to(percent)
                    im.pan(3, 3)
                    rows = im._cell_rows(40, 10, THEME, False)
                    self.assertEqual({len(row) for row in rows}, {40}, (size, percent))

    def test_a_subclass_gives_finer_pixels(self):
        class Fine(W.Image):
            asked = ()

            def picture_at(self, w, h):
                object.__setattr__(self, "asked", (w, h))
                return places(640, 320)

        im = Fine(0, 0, 40, 10, source=Bitmap.solid(16, 8, (9, 9, 9)))
        im.zoom_to(400)
        im.pan(-1000, -1000)
        self.assertEqual(self.seen(im)[0], 0)
        self.assertEqual(im.asked, (160, 80))


class Engines(unittest.TestCase):
    """What is sent to the terminal: the part that shows, and only that."""

    def setUp(self):
        self.addCleanup(termgfx.tell, termgfx.found())
        termgfx.tell(termgfx.Found(("kitty", "sixel", "cells"), 256, (4, 8)))

    def sent(self, im):
        app = App(cols=60, rows=20)
        app.screen.graphics_enabled = True
        im.draw(app.screen, app.palette, app, False)
        (key, (rect, draw, _erase, _forget, _volatile)), = app.screen._gfx_now.items()
        return key, rect, draw(True)

    def picture(self, protocol, text):
        if protocol == "sixel":
            pixels = _sixel_decode(text)
            w, h = (1 + max(p[k] for p in pixels) for k in (0, 1))
            return w, h, pixels[(0, 0)][:2], pixels[(w - 1, h - 1)][:2]
        import base64
        chunks = re.findall(r"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\", text)
        bmp = decode_png(base64.b64decode("".join(data for _c, data in chunks)))
        return bmp.w, bmp.h, bmp.pixel(0, 0)[:2], bmp.pixel(bmp.w - 1, bmp.h - 1)[:2]

    def test_the_part_in_view(self):
        for protocol in ("sixel", "kitty"):
            im = W.Image(0, 0, 40, 10, source=places(160, 80), protocol=protocol)
            keys = {self.sent(im)[0]}
            im.zoom_to(200)
            key, rect, text = self.sent(im)
            keys.add(key)
            self.assertEqual(rect, (0, 0, 40, 10))
            w, h, first, last = self.picture(protocol, text)
            self.assertEqual((w, h), (160, 80))
            for got, want in zip(first + last, (64, 64, 191, 191)):
                self.assertLess(abs(got - want), 12, (protocol, first, last))
            im.pan(1000, -1000)
            key, rect, text = self.sent(im)
            keys.add(key)
            _w, _h, first, last = self.picture(protocol, text)
            self.assertTrue(first[1] < 12 and last[0] > 240, (protocol, first, last))
            self.assertEqual(len(keys), 3)          # each is a picture of its own
            im.zoom_to(50)
            self.assertEqual(self.sent(im)[1], (10, 2, 20, 5))

    def test_an_upload_has_its_limit(self):
        im = W.Image(0, 0, 40, 10, source=places(160, 80), protocol="kitty")
        im.max_upload = 50
        im.zoom_to(400)
        w, h = self.picture("kitty", self.sent(im)[2])[:2]
        self.assertEqual((w, h), (50, 25))


if __name__ == "__main__":
    unittest.main()
