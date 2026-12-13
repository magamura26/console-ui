"""
Tests for demo/kit/assets.py (the sample pictures, decoded once) and for a
demo whose sample animation is missing or is not a picture: the pages that
show it say why in the picture's place and everything else goes on.

Nothing here knows what the sample animation looks like (its size, how many
frames it has): the file may be replaced.
"""
import os
import shutil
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

import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402
from demo import registry, tour  # noqa: E402
from demo.features import pictures  # noqa: E402
from demo.kit import assets  # noqa: E402
from demo.registry import Registry  # noqa: E402

#: The pages that show the sample animation.
GIF_PAGES = ("pictures", "desktop", "glass")
#: What an ``Image`` writes where its picture would be.
NO_PICTURE = "[image:"


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self._gif = assets.GIF_PATH
        self.forget()

    def tearDown(self):
        assets.GIF_PATH = self._gif
        self.forget()
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @staticmethod
    def forget():
        assets.forget()
        pictures.ASSETS.clear()

    def path(self, name):
        return os.path.join(self.dir, name)

    def broken(self, kind):
        """Point the demo at a sample animation that is ``"missing"`` or
        ``"garbage"`` (a file that is no picture)."""
        target = self.path(kind + ".gif")
        if kind == "garbage":
            with open(target, "wb") as f:
                f.write(b"GIF89a" + b"\x07" * 64)
        assets.GIF_PATH = target
        self.forget()
        return target


def _counted(test, name):
    """Count the calls of ``assets.<name>`` for the length of ``test``."""
    real, calls = getattr(assets, name), []

    def counting(*a, **kw):
        calls.append(a)
        return real(*a, **kw)

    setattr(assets, name, counting)
    test.addCleanup(setattr, assets, name, real)
    return calls


def _ppm(path, w, h, colour=(200, 40, 40)):
    """Write a ``w`` x ``h`` picture of one colour (binary PPM)."""
    with open(path, "wb") as f:
        f.write(b"P6\n%d %d\n255\n" % (w, h) + bytes(colour) * (w * h))
    return path


def _recording(page, size=check.DESIGN):
    """The demo on a made-up clock, as the tour recorder runs it: not
    static, not live. Returns ``(app, clock)``; ``clock[0]`` is the time."""
    app = check.build(registry.discover(), page, *size)
    clock = [0.0]
    app.static, app.recording, app.clock = False, True, lambda: clock[0]
    app.idle_seconds = None
    return app, clock


# --------------------------------------------------------------------------- #
class FramesTests(_Base):
    def test_a_file_is_decoded_once(self):
        target = _ppm(self.path("one.ppm"), 6, 4)
        calls = _counted(self, "load_frames")
        first, error = assets.frames(target)
        self.assertEqual(error, "")
        self.assertEqual(len(first), 1)
        for bmp, delay in first:
            self.assertIsInstance(bmp, Bitmap)
            self.assertEqual((bmp.w, bmp.h), (6, 4))
            self.assertGreaterEqual(delay, 0.0)
        again, _ = assets.frames(target)
        self.assertIs(again, first)
        self.assertEqual(len(calls), 1)
        # the first frame comes out of what is decoded already
        one, error = assets.first_frame(target)
        self.assertEqual((len(one), error), (1, ""))
        self.assertIs(one[0][0], first[0][0])
        self.assertEqual(len(calls), 1)

    def test_the_first_frame_alone_does_not_decode_the_rest(self):
        calls = _counted(self, "load_frames")
        one, error = assets.first_frame(assets.GIF_PATH)
        self.assertEqual((len(one), error), (1, ""))
        self.assertIs(assets.first_frame(assets.GIF_PATH)[0], one)
        self.assertEqual(calls, [])

    def test_a_replaced_file_is_read_again(self):
        target = _ppm(self.path("sample.ppm"), 6, 4)
        calls = _counted(self, "load_frames")
        first, _ = assets.frames(target)
        _ppm(target, 9, 5)                                   # another picture, another size
        second, error = assets.frames(target)
        self.assertEqual(error, "")
        self.assertEqual(len(calls), 2)
        self.assertIsNot(second, first)
        self.assertEqual((second[0][0].w, second[0][0].h), (9, 5))
        self.assertIs(assets.frames(target)[0], second)
        self.assertEqual(len(calls), 2)
        assets.forget()
        assets.frames(target)
        self.assertEqual(len(calls), 3)

    def test_what_cannot_be_read_gives_a_reason_and_never_raises(self):
        garbage = self.broken("garbage")
        text = self.path("words.gif")
        with open(text, "wb") as f:
            f.write(b"not a picture at all")
        for target in (self.path("missing.gif"), garbage, text, self.dir):
            with self.subTest(path=os.path.basename(target)):
                for read in (assets.frames, assets.first_frame):
                    found, error = read(target)
                    self.assertEqual(found, [])
                    self.assertTrue(error.strip())
        # a file that turns up later is read
        missing = _ppm(self.path("missing.gif"), 3, 3)
        found, error = assets.frames(missing)
        self.assertEqual((len(found), error), (1, ""))

    def test_thin_takes_every_nth_pixel(self):
        w, h = 48, 36
        data = bytearray()
        for y in range(h):
            for x in range(w):
                data += bytes((x * 5, y * 7, (x + y) % 256, 255))
        bmp = Bitmap(w, h, bytes(data))
        small = assets.thin(bmp, 12)                         # 36 // 12: every third
        self.assertEqual((small.w, small.h), (16, 12))
        for sx, sy in ((0, 0), (5, 3), (15, 11)):
            at, src = (sy * small.w + sx) * 4, ((sy * 3 + 1) * w + sx * 3 + 1) * 4
            self.assertEqual(small.data[at:at + 4], bmp.data[src:src + 4])
        self.assertIs(assets.thin(bmp, 30), bmp)             # less than half: left alone
        one = Bitmap(1, 1, b"\x01\x02\x03\xff")
        self.assertIs(assets.thin(one), one)


# --------------------------------------------------------------------------- #
class GifFramesTests(_Base):
    def test_a_static_app_keeps_to_the_first_frame(self):
        calls = _counted(self, "load_frames")
        app = check.build(registry.discover(), "home", 80, 24)
        self.assertEqual(len(assets.gif_frames(app)), 1)
        self.assertEqual(len(assets.gif_frames()), 1)
        self.assertEqual(calls, [])
        self.assertEqual(assets.gif_error(), "")

    def test_a_recording_app_has_every_frame_at_once(self):
        app, _clock = _recording("home", (80, 24))
        whole, _ = assets.frames(assets.GIF_PATH)
        got = assets.gif_frames(app)
        self.assertEqual(len(got), len(whole))
        self.assertIs(assets.gif_frames(app), got)
        for (bmp, delay), (full, full_delay) in zip(got, whole):
            self.assertLessEqual(max(bmp.w, bmp.h), max(full.w, full.h))
            self.assertEqual(delay, full_delay)
        image = assets.gif_image(app)
        self.assertEqual(len(image.frames), len(whole))
        self.assertIsNotNone(image.bitmap)
        self.assertFalse(assets.adopt_gif(image, app))       # nothing new

    def test_without_the_file_the_image_says_why(self):
        for kind in ("missing", "garbage"):
            with self.subTest(kind=kind):
                self.broken(kind)
                app, _clock = _recording("home", (80, 24))
                self.assertEqual(assets.gif_frames(app), [])
                self.assertTrue(assets.gif_error())
                image = assets.gif_image(app)
                self.assertIsInstance(image, Image)
                self.assertIsNone(image.bitmap)
                self.assertEqual(image.error, assets.gif_error())
                self.assertFalse(assets.adopt_gif(image, app))
                self.assertEqual(image.error, assets.gif_error())

    def test_kept_frames_are_the_cells_image_draws(self):
        from console_ui.screen import Screen
        app, clock = _recording("home", (80, 24))
        frames = assets.gif_frames(app)
        self.assertGreater(len(frames), 1)
        loop = sum(d if d >= 0.02 else 0.1 for _b, d in frames)
        for bg, size in (("winBg", (30, 9)), ("desktopBg", (17, 12))):
            kept = assets.gif_image(app, bg=bg)
            plain = Image(0, 0, 20, 10, fit="cover", bg=bg)
            plain.clock = kept.clock
            plain.frames, plain.bitmap = list(frames), frames[0][0]
            for img in (kept, plain):
                img.x, img.y, img.w, img.h = 3, 2, size[0], size[1]
            seen = set()
            for step in range(int(2.5 * loop / 0.037)):     # two loops and more
                clock[0] = step * 0.037
                got = []
                for img in (kept, plain):
                    scr = Screen(40, 16)
                    img.draw(scr, app.palette, app, False)
                    got.append((scr.ch, scr.fg, scr.bg, scr.at))
                with self.subTest(bg=bg, t=clock[0]):
                    self.assertEqual(got[0], got[1])
                    self.assertEqual(kept.frame_index, plain.frame_index)
                seen.add(kept.frame_index)
            self.assertEqual(len(seen), len(frames))
        off = assets.gif_image(app)                         # the switch: Image.draw itself
        off.keep_frames = False
        plain = Image(0, 0, 20, 10, fit="cover", bg="winBg")
        plain.clock = off.clock
        plain.frames, plain.bitmap = list(frames), frames[0][0]
        for step in range(12):
            clock[0] = 50.0 + step * 0.05
            got = []
            for img in (off, plain):
                img.x, img.y, img.w, img.h = 1, 1, 20, 8
                scr = Screen(30, 12)
                img.draw(scr, app.palette, app, False)
                got.append((img.frame_index, scr.ch, scr.fg, scr.bg))
            self.assertEqual(got[0], got[1])
        self.assertEqual(off._kept[1], {})

    def test_a_file_that_comes_back_is_shown(self):
        target = self.broken("missing")
        app = check.build(registry.discover(), "home", 80, 24)
        image = assets.gif_image(app)
        self.assertIsNone(image.bitmap)
        shutil.copyfile(self._gif, target)
        self.assertTrue(assets.adopt_gif(image, app))
        self.assertIsNotNone(image.bitmap)
        self.assertEqual(assets.gif_error(), "")


# --------------------------------------------------------------------------- #
class BrokenGifTests(_Base):
    """The pages that show the sample animation, without it."""

    def test_the_pages_say_why_and_go_on(self):
        reg = registry.discover()
        for kind in ("missing", "garbage"):
            self.broken(kind)
            for page_id in GIF_PAGES:
                with self.subTest(kind=kind, page=page_id):
                    if kind == "garbage":
                        self.assertEqual(check.compose_problems(reg, page_id, ((80, 24),)), [])
                    app = check.tick(reg, page_id)
                    frame = check.frame(app)
                    self.assertIsNotNone(frame.find(NO_PICTURE), frame.text())
                    self.assertFalse(getattr(app.pm.current, "guarded", False))

    def test_the_pages_run_on_a_moving_clock(self):
        for kind in ("missing",):
            self.broken(kind)
            for page_id in GIF_PAGES:
                with self.subTest(kind=kind, page=page_id):
                    app, clock = _recording(page_id)
                    check.frame(app)
                    for _ in range(check.TICKS):
                        clock[0] += 0.2
                        app.on_tick()
                    frame = check.frame(app)
                    self.assertIsNotNone(frame.find(NO_PICTURE))

    def test_the_other_pictures_of_the_gallery_are_there(self):
        self.broken("missing")
        app = check.tick(registry.discover(), "pictures")
        page = app.pm.current
        shown = [img for img in page.gallery if img.bitmap is not None]
        self.assertEqual(len(shown), len(page.gallery) - 1)
        self.assertIsNone(page.gif.bitmap)
        self.assertTrue(page.gif.error)
        # the caption promises neither frames nor an animation
        self.assertEqual(page.gif.title, i18n.t("demo.pictures.pic.gif.none"))
        # the switch and the speed control work on a picture that is not there
        page._play(False)
        page._speed(2, app)
        page._play(True)
        check.frame(app)

    def test_the_tour_plays_through_them(self):
        real = registry.discover()
        reg = Registry([real.find(page_id) for page_id in GIF_PAGES])
        seen = []

        def look(app, page):
            seen.append(check.frame(app).find(NO_PICTURE) is not None)

        def steps(app):
            script = []
            for page_id in GIF_PAGES:
                script += [tour.open_page(page_id), tour.wait(0.6), tour.call(look)]
            return script

        for kind in ("garbage",):
            with self.subTest(kind=kind):
                self.broken(kind)
                del seen[:]
                info = tour.record_cast(None, size=check.DESIGN, steps=steps, registry=reg,
                                        strict=True)
                self.assertTrue(info["ended"])
                self.assertEqual(info["errors"], [])
                self.assertEqual(info["pages"], list(GIF_PAGES))
                self.assertEqual(seen, [True] * len(GIF_PAGES))

    def test_the_whole_tour_script_runs_without_the_animation(self):
        """The tour's own steps for these pages (they press the pages'
        controls) with the picture missing."""
        self.broken("missing")
        real = registry.discover()
        reg = Registry([real.find(page_id) for page_id in GIF_PAGES])
        info = tour.record_cast(None, size=check.DESIGN, registry=reg, strict=True, step=0.5)
        self.assertTrue(info["ended"])
        self.assertEqual(info["errors"], [])
        for page_id in GIF_PAGES:
            self.assertIn(page_id, info["pages"])


if __name__ == "__main__":
    unittest.main()
