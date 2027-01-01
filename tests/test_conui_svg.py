"""SVG pictures (``imagefmt.is_svg``, ``Drawing``) and the ``Image`` widget with
them: known by content, drawn by the optional module ``console_ui_svg`` at every
size, a plain reason without it, and nothing opened that a file names. The
process it runs in has tests of its own, ``test_conui_svg_process.py``.

What needs the module is skipped where it is not built (``tools/build-svg.ps1``
or ``.sh``)."""
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from console_ui import _svg, imagefmt  # noqa: E402
from console_ui import widgets_image as W  # noqa: E402
from console_ui.imagefmt import (Drawing, ImageError, decode, decode_png,  # noqa: E402
                                 encode_png, is_svg, load, load_frames)
from test_conui_graphics import _sixel_decode  # noqa: E402

try:
    import console_ui_svg as module
    WHY = "" if getattr(module, "SVG_ABI", None) == imagefmt.SVG_ABI else \
        "console_ui_svg has another interface number"
except ImportError:
    module, WHY = None, "console_ui_svg is not built (tools/build-svg.ps1 or .sh)"

needs_module = unittest.skipIf(WHY, WHY)
THEME = {"winBg": "#102030"}


def svg(inner, attrs='width="80" height="40"', before=""):
    return ('%s<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            "%s>%s</svg>" % (before, attrs, inner)).encode()


#: The left half red, the right half blue.
HALVES = svg('<rect width="40" height="40" fill="red"/>'
             '<rect x="40" width="40" height="40" fill="blue"/>')
RED, BLUE = (255, 0, 0, 255), (0, 0, 255, 255)


class KnownByContent(unittest.TestCase):
    def test_what_is_one(self):
        for data in (b"<svg/>", b"<svg>", b"\xef\xbb\xbf\r\n <svg\n width='1'>", b"<s:svg />",
                     b'<?xml version="1.0"?><!-- <html> > --><svg>',
                     b"<!DOCTYPE svg PUBLIC \"-//W3C//DTD SVG 1.1//EN\" 'a>b'><svg>",
                     b'<!DOCTYPE svg [<!-- ]> --><!ENTITY a "]>"><?x ]> ?>]><svg>', HALVES):
            self.assertTrue(is_svg(data), data)

    def test_what_is_none(self):
        for data in (b"", b"<", b"svg", b"<svgs>", b"<SVG>", b"<html><svg/></html>", b"text <svg>",
                     b"<!-- <svg> ", b"<?xml <svg>", b"<!DOCTYPE svg [ <svg>", b"<!DOCTYPE 'svg><svg>",
                     b"\x1f\x8b\x08<svg>", "<svg>".encode("utf-16"),
                     b" " * imagefmt.SVG_HEAD + b"<svg>"):
            self.assertFalse(is_svg(data), data[:40])

    def test_the_name_of_a_file_says_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.svg")
            with open(path, "wb") as f:
                f.write(b"no picture")
            with self.assertRaisesRegex(ImageError, "unknown image format"):
                load(path)


class WithoutTheModule(unittest.TestCase):
    def test_a_plain_reason(self):
        _svg.close()                    # one that runs has the module
        with mock.patch.dict(sys.modules, console_ui_svg=None):
            for read in (load, decode, load_frames):
                with self.assertRaises(ImageError) as got:
                    read(HALVES)
                self.assertEqual(str(got.exception), "SVG needs the module console-ui-svg")
            self.assertEqual(W.Image(0, 0, source=HALVES).error,
                             "SVG needs the module console-ui-svg")
            decode(encode_png(imagefmt.Bitmap(1, 1, b"abcd")))      # the others are as they were

    def test_a_widget_does_not_wait_for_ever(self):
        with mock.patch.object(_svg, "draw", return_value="SVG takes too long to draw") as draw:
            self.assertEqual(W.Image(0, 0, source=HALVES).error, "SVG takes too long to draw")
        self.assertEqual(draw.call_args[0][3], imagefmt.SVG_SECONDS)
        self.assertLessEqual(imagefmt.SVG_SECONDS, 5)

    def test_what_the_helper_says_comes_out(self):
        """The calls, with answers of the test."""
        calls = []

        def draw(data, size, part, seconds, abi):
            calls.append((size, part, seconds))
            w, h = size or (8, 4)
            return w, h, bytes(w * h * 4), 8.0, 4.0, True, True

        with mock.patch.object(_svg, "draw", draw):
            d = decode(b"<svg/>")
            self.assertEqual((d.w, d.h, d.own, d.slow), (8, 4, (8.0, 4.0), False))
            self.assertEqual(d.note, "text of this picture is not drawn, "
                                     "pictures inside it are not drawn")
            self.assertIs(d.at(8, 4), d)
            big = d.at(16, 8)
            self.assertEqual((big.w, big.h), (16, 8))
            self.assertIs(d.at(16, 8), big)             # the last one is kept
            self.assertEqual([c[:2] for c in calls],
                             [(None, None), ((16, 8), (0.0, 0.0, 8.0, 4.0))])
            huge = d.at(10 ** 6, 5 * 10 ** 5)
            self.assertLessEqual(huge.w * huge.h, imagefmt.MAX_PIXELS)
        with mock.patch.object(_svg, "draw", return_value="SVG takes too long to draw") as late:
            for _ in range(3):                          # not tried again
                self.assertIs(d.at(20, 10, deadline=time.monotonic() + 9), d)
            self.assertEqual((d.slow, late.call_count), (True, 1))
            self.assertLessEqual(late.call_args[0][3], 9)
            with self.assertRaisesRegex(ImageError, "^SVG takes too long to draw$"):
                decode(b"<svg/>")


@needs_module
class Drawn(unittest.TestCase):
    def test_at_its_own_size_and_in_a_box(self):
        for d, size in ((decode(HALVES), (80, 40)), (load(HALVES, size=(300, 300)), (300, 150)),
                        (load_frames(HALVES, size=(9, 5))[0][0], (9, 5))):
            self.assertIsInstance(d, Drawing)
            self.assertEqual((d.w, d.h, d.own, d.note), size + ((80.0, 40.0), ""))
            self.assertEqual((d.pixel(0, d.h - 1), d.pixel(d.w - 1, 0)), (RED, BLUE))

    def test_every_size_is_sharp(self):
        d = decode(HALVES)
        for w, h in ((2, 1), (2000, 1000), (30, 90)):
            big = d.at(w, h)
            self.assertEqual((big.w, big.h), (w, h))
            self.assertEqual((big.pixel(w // 2 - 1, 0), big.pixel(w // 2, h - 1)), (RED, BLUE))

    def test_the_bounds(self):
        for data, said in (
                (svg("", 'width="2" height="2"') + b" " * module.MAX_BYTES, "more than 8 MiB"),
                (svg("<g>" * 5000 + "</g>" * 5000), "deep"),
                (svg("<g/>" * 300000), "elements"),
                (HALVES[:-9], "SVG"), (b"<svg>" + b"\0" * 1000, "SVG")):
            with self.assertRaisesRegex(ImageError, said):
                decode(data)
        # a size past the pixels the other formats may have is drawn smaller
        d = decode(svg("", 'width="100000" height="50000"'))
        self.assertLessEqual(d.w * d.h, imagefmt.MAX_PIXELS)

    def test_a_time_that_is_over(self):
        with self.assertRaisesRegex(ImageError, "too long"):
            decode(HALVES, deadline=time.monotonic() - 1)

    def test_text_is_drawn_or_said(self):
        d = decode(svg('<text x="5" y="30" font-size="30">Wim</text>'))
        self.assertEqual(any(d.data), not d.note)
        self.assertIn(d.note, ("", "text of this picture is not drawn"))


class Pipe:
    """A named pipe of this test: a file system name that is no file, and that
    tells whether somebody opened it."""

    def __init__(self):
        import ctypes
        self.ctypes, self.api = ctypes, ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateNamedPipeW.restype = ctypes.c_void_p
        self.short = "conui-svg-%s" % os.urandom(8).hex()
        self.pipe = ctypes.c_void_p(self.api.CreateNamedPipeW(
            "\\\\.\\pipe\\" + self.short, 3, 1, 1, 512, 512, 0, None))
        self.api.ConnectNamedPipe(self.pipe, None)

    def opens(self):
        """1 when it was opened since the last call, else 0."""
        # "still listening" (536) until somebody opened it
        if (not self.api.ConnectNamedPipe(self.pipe, None)
                and self.ctypes.get_last_error() == 536):
            return 0
        self.api.DisconnectNamedPipe(self.pipe)
        self.api.ConnectNamedPipe(self.pipe, None)
        return 1

    def close(self):
        self.api.CloseHandle(self.pipe)


@needs_module
class NothingIsOpened(unittest.TestCase):
    """No reference out of the file is followed."""

    #: Every way of an SVG to name a file, with ``%s`` for the name.
    WAYS = (
        '<image href="%s" width="80" height="40"/>',
        '<image xlink:href="%s" width="80" height="40"/>',
        '<filter id="f"><feImage href="%s"/></filter><rect width="80" height="40" filter="url(#f)"/>',
        '<use href="%s"/><use xlink:href="%s#a"/>',
        '<rect width="80" height="40" fill="url(%s#a)" mask="url(%s#m)" filter="url(%s#f)"/>',
        '<linearGradient id="g" href="%s#a"/><rect width="9" height="9" fill="url(#g)"/>',
        "<style>@import url('%s'); @import '%s'; rect { fill: url('%s') }</style>"
        '<rect width="80" height="40"/>',
        "<style>@font-face { font-family: x; src: url('%s') }</style>"
        '<text y="30" font-family="x" font-size="30">a</text>',
        '<text y="30" font-family="%s" font-size="30">a</text>',
        '<g xml:base="%s"><image href="a.png" width="80" height="40"/></g>',
        '<script href="%s"/><a href="%s"><rect width="9" height="9"/></a>',
        '<foreignObject width="80" height="40"><img src="%s"/></foreignObject>',
    )
    BEFORE = (
        '<?xml-stylesheet type="text/css" href="%s"?>',
        '<!DOCTYPE svg SYSTEM "%s">',
        '<!DOCTYPE svg [<!ENTITY a SYSTEM "%s">]>',
        '<!DOCTYPE svg [<!ENTITY %% a SYSTEM "%s"> %%a;]>',
    )

    def files(self, name):
        for way in self.WAYS:
            yield svg(way.replace("%s", name))
        for way in self.BEFORE:
            yield svg("<text>&a;</text>", before=way.replace("%s", name).replace("%%", "%"))
        inner = svg(self.WAYS[0].replace("%s", name)).decode()
        inner = inner.replace("<", "%3C").replace(">", "%3E").replace('"', "%22").replace("#", "%23")
        yield svg('<image href="data:image/svg+xml,%s" width="80" height="40"/>' % inner)

    def drawn(self, data):
        try:
            return decode(data)
        except ImageError:
            return None                 # refused is as good

    @unittest.skipUnless(sys.platform == "win32", "a named pipe that counts its opens")
    def test_no_name_of_a_pipe_is_opened(self):
        pipe = Pipe()
        self.addCleanup(pipe.close)
        names = ["\\\\.\\pipe\\", "\\\\?\\pipe\\", "//./pipe/", "\\\\?\\GLOBALROOT\\??\\pipe\\"]
        for name in names:
            # the pipe counts, and the name leads to it
            os.close(os.open(name + pipe.short, os.O_RDWR))
            self.assertEqual(pipe.opens(), 1, name)
        opened = 0
        for name in names + ["file:" + n for n in names]:
            for data in self.files(name + pipe.short):
                self.drawn(data)
                opened += pipe.opens()
        self.assertEqual(opened, 0)

    def test_no_picture_of_the_disk_is_shown(self):
        with tempfile.TemporaryDirectory() as folder:
            red = os.path.join(folder, "red.png")
            with open(red, "wb") as f:
                f.write(encode_png(imagefmt.Bitmap(1, 1, bytes(RED))))
            shape = os.path.join(folder, "red.svg")
            with open(shape, "wb") as f:
                f.write(svg('<rect id="a" width="80" height="40" fill="red"/>'))
            names = [p.replace("\\", s) for p in (red, shape) for s in ("\\", "/")]
            names += ["file:///" + n.lstrip("/") for n in names[1::2]] + ["red.png", "red.svg"]
            if sys.platform == "win32":
                names += ["\\\\?\\GLOBALROOT\\??\\" + p for p in (red, shape)]
            before = os.getcwd()
            os.chdir(folder)            # a name without a folder would lead there
            try:
                for name in names:
                    for data in self.files(name):
                        d = self.drawn(data)
                        reds = set() if d is None else \
                            {p for p in zip(*[iter(d.data)] * 4) if p[0] > 200 and p[1] < 50}
                        self.assertEqual(reds, set(), data)
            finally:
                os.chdir(before)

    def test_it_is_said(self):
        self.assertEqual(decode(svg(self.WAYS[0].replace("%s", "a.png"))).note,
                         "pictures inside it are not drawn")


@needs_module
class Widget(unittest.TestCase):
    def setUp(self):
        # what is drawn here does not depend on how busy the machine is
        busy = mock.patch.object(W.Image, "draw_seconds", 30)
        busy.start()
        self.addCleanup(busy.stop)

    def test_cells_are_drawn_at_their_size(self):
        im = W.Image(0, 0, 40, 10, source=svg('<rect width="1" height="1" fill="red"/>'
                                              '<rect x="1" width="1" height="1" fill="blue"/>',
                                              'width="2" height="1"'))
        for mode, w in (("half", 40), ("quad", 80), ("braille", 80)):
            im.mode = mode
            for fit in ("contain", "cover", "stretch"):
                im.fit = fit
                img = im._fitted(40, 10)[0]
                self.assertEqual((img.w, {img.pixel(x, 0) for x in range(img.w)}), (w, {RED, BLUE}),
                                 (mode, fit))
        im.mode, im.fit = "half", "contain"
        im.w = 10                       # the window changes its size
        self.assertEqual(im._fitted(10, 10)[0].w, 10)
        im.zoom_to(400)
        img = im._fitted(10, 10)[0]
        self.assertEqual({img.pixel(x, 5) for x in range(img.w)}, {RED, BLUE})

    def sent(self, im, protocol):
        """The picture sent for a frame, decoded."""
        got = []
        im.protocol, im.cell_px = protocol, (10, 20)
        scr = mock.Mock(plain=False, graphics_enabled=True, cells=None)
        scr.graphic = lambda key, x, y, w, h, draw, **kw: got.append((key, draw))
        im.draw(scr, THEME, None, False)
        (key, draw), = got
        out = draw(True)
        if protocol == "sixel":
            return key, _sixel_decode(out)
        import base64
        return key, decode_png(base64.b64decode("".join(
            re.findall("\x1b_G[^;\x1b]*;([^\x1b]*)\x1b", out))))

    def test_kitty_gets_the_pixels_of_the_cells(self):
        im = W.Image(0, 0, 60, 15, source=svg("<rect width='2' height='1' fill='red'/>",
                                              "width='2' height='1'"))
        key, img = self.sent(im, "kitty")
        self.assertEqual((img.w, img.h), (600, 300))
        self.assertEqual(self.sent(im, "kitty")[0], key)    # stays on the screen
        im.w, im.h = 160, 40
        other, img = self.sent(im, "kitty")
        self.assertEqual((img.w, img.h), (1600, 800))
        self.assertNotEqual(other, key)                     # and is sent for another size
        for fit in ("stretch", "cover"):
            im.fit, im.w, im.h = fit, 30, 30
            img = self.sent(im, "kitty")[1]
            self.assertEqual((img.w, img.h), (300, 600), fit)
        im.w, im.h, im.fit = 400, 100, "contain"
        self.assertEqual(self.sent(im, "kitty")[1].w, 2 * im.max_upload)

    def test_it_is_sharp_at_every_zoom(self):
        """A line of the picture is one pixel at 400 %, in a window of 1900 x
        1000 pixels: the whole would have more pixels than a picture may."""
        lines = "".join('<rect x="%s" width="0.25" height="1000" fill="red"/>' % (n / 2)
                        for n in range(3800))
        im = W.Image(0, 0, 190, 50, source=svg('<rect width="1900" height="1000" fill="blue"/>'
                                               + lines, 'width="1900" height="1000"'))
        im.zoom_to(400)
        img = self.sent(im, "kitty")[1]
        self.assertEqual((img.w, img.h), (1900, 1000))
        row = [img.pixel(x, 500) for x in range(1900)]
        self.assertEqual({RED, BLUE}, set(row))
        self.assertTrue(all(a != b for a, b in zip(row, row[1:])))
        calls = []
        real = imagefmt._draw_svg
        with mock.patch.object(imagefmt, "_draw_svg",
                               lambda *a: calls.append(a) or real(*a)):
            for percent in (300, 200, 150, 125):
                im.zoom_to(percent)
                self.sent(im, "kitty")
        self.assertEqual(len(calls), 4)             # at each step, and only what shows
        self.assertEqual({size for _data, size, _part, _end in calls}, {(1900, 1000)})
        self.assertFalse(im.bitmap.slow)

    def test_one_that_is_slow_is_scaled(self):
        im = W.Image(0, 0, 40, 10, source=HALVES)
        im.draw_seconds = -1
        self.assertEqual(im._fitted(40, 10)[0].w, 40)
        self.assertTrue(im.bitmap.slow)


if __name__ == "__main__":
    unittest.main()
