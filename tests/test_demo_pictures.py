"""
The pictures page: every gallery picture loads with no error, the alpha
pictures show the theme through their transparent cells and follow a theme
change, ``animate = False`` holds the GIF's frame, frames made in memory play
through ``Image.frames``, a picture opened from a file is decoded and
described, a file the library refuses shows its reason, and the made PNGs
can be written and read back.

Headless: nothing reaches a terminal.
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

import demo  # noqa: E402
from console_ui import i18n, imagefmt  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.features import pictures  # noqa: E402

SIZE = (100, 30)


class Clock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now


def _cells(frame, w):
    """The (fg, bg) of every cell inside ``w``'s rect."""
    return [frame.cell(x, y)[1:3] for y in range(w.y, w.y + w.h) for x in range(w.x, w.x + w.w)]


class PicturesTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(*SIZE, static=True, page="pictures")
        self.page = self.app.pm.current
        self.page.load(self.app, wait=True)

    def test_every_gallery_picture_loads(self):
        for img in self.page.gallery:
            with self.subTest(picture=img.name_):
                self.assertEqual(img.error, "")
                self.assertIsNotNone(img.bitmap)
        self.assertGreater(len(self.page.gif.frames), 1)     # any animated GIF
        self.assertEqual(self.page.gallery[3].name_, "jpeg")
        self.assertTrue(self.page.gallery[3].bitmap.opaque())

    def test_transparent_cells_show_the_theme_and_follow_it(self):
        orb = self.page.gallery[0]
        before = Harness(self.app, size=SIZE).frame()
        cells = _cells(before, orb)
        self.assertIn("winBg", [bg for _fg, bg in cells])         # fully transparent
        self.app.set_theme("catppuccin-latte")
        after = Harness(self.app, size=SIZE).frame()
        self.assertNotEqual(cells, _cells(after, orb))            # the halo blends anew
        self.page._behind(2, self.app)                            # accent behind it
        self.assertIn("accent", [bg for _fg, bg in _cells(Harness(self.app, size=SIZE).frame(), orb)])

    def test_pausing_holds_the_gif_frame(self):
        gif = self.page.gif
        clock = Clock()
        gif.clock = clock
        frame = Harness(self.app, size=SIZE).frame
        frame()
        clock.now += 0.25
        frame()
        moving = gif.frame_index
        self.assertNotEqual(moving, 0)
        self.page.play.on = False
        self.page.tick(self.app, 0)
        self.assertFalse(gif.animate)
        clock.now += 0.5
        frame()
        self.assertEqual(gif.frame_index, moving)

    def test_frames_made_in_memory_play_through_image_frames(self):
        sprite = self.page.gallery[2]
        self.assertEqual(len(sprite.frames), 12)
        self.assertFalse(sprite.bitmap.opaque())
        clock = Clock()
        sprite.clock = clock
        seen = set()
        for _ in range(6):
            Harness(self.app, size=SIZE).frame()
            seen.add(sprite.frame_index)
            clock.now += 0.09
        self.assertGreater(len(seen), 3)

    def test_open_decodes_and_describes_a_file(self):
        self.page.tabs.select(2, self.app)
        self.page.open_path(self.app, str(pictures.PICTURE_DIR / "sunset.jpg"), wait=True)
        self.assertEqual(self.page.opened.error, "")
        self.assertEqual(self.page.opened.bitmap.w, 320)
        labels = dict(self.page.facts.pairs)
        self.assertIn("320 x 200", labels.values())
        self.assertFalse(self.page.spinner.active)

    def test_a_refused_file_shows_its_reason(self):
        self.page.tabs.select(2, self.app)
        self.page.open_path(self.app, os.path.abspath(__file__), wait=True)
        self.assertNotEqual(self.page.opened.error, "")
        self.assertIsNone(self.page.opened.bitmap)
        self.assertIn("image:", Harness(self.app, size=SIZE).frame().text())

    def test_the_made_pngs_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in pictures.write_assets(tmp):
                bmp = imagefmt.load(str(path))
                self.assertFalse(bmp.opaque(), path)
        for name in ("orb.png", "glass.png", "sunset.jpg"):
            self.assertTrue((pictures.PICTURE_DIR / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
