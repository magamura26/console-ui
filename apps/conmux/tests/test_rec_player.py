"""X6.2: the standalone player app (headless: the app is composed into its
Screen, keys go through its key capture, timers are called by hand)."""
import os
import shutil
import tempfile
import unittest

from tests import support  # noqa: F401  (sys.path)
from tests.test_rec_format import Rec

try:
    from conmux import player_app
except Exception as e:  # noqa: BLE001 - no UI on this platform
    player_app = None
    WHY = str(e)
else:
    WHY = ""


def screen_rows(app):
    scr = app.screen
    app._compose(scr)
    return ["".join(scr.ch[y * scr.cols:(y + 1) * scr.cols]) for y in range(scr.rows)]


@unittest.skipIf(player_app is None, "no UI: %s" % WHY)
class PlayerAppTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="conmux-play-")
        self.addCleanup(shutil.rmtree, d, True)
        self.path = os.path.join(d, "p.cmrec")
        r = Rec(self.path, "diff")
        t = 0.0
        for i in range(120):
            t += 0.5
            r.feed(t, "output line %d\r\n" % i)
            if i == 60:
                r.tap.mark("U", r.vt.top + r.vt.cy, "half", t)
        r.close()
        from conmux.player import ReplaySource
        self.src = ReplaySource(self.path)
        self.addCleanup(self.src.close)
        self.app = player_app.PlayerApp(self.src, cols=80, rows=25)
        self.app.intro = None

    def key(self, k):
        self.assertIsNone(self.app.key_capture(self.app, k))

    def test_bar_and_screen(self):
        app = self.app
        rows = screen_rows(app)
        self.assertIn("00:00 / 01:00", rows[-1])
        self.assertIn("1x", rows[-1])
        self.key("END")
        rows = screen_rows(app)
        self.assertIn("output line 119", "\n".join(rows[:-1]))
        self.assertIn("01:00 / 01:00", rows[-1])

    def test_play_pause_speed_and_steps(self):
        app = self.app
        self.assertTrue(app.playing)            # it starts playing
        self.assertIsNotNone(app._timer)
        app._timer.cancel()
        app._tick()                             # what the timer does
        self.assertGreater(self.src.time, 0)
        self.key(" ")
        self.assertFalse(app.playing)
        self.assertIsNone(app._timer)
        self.key("+")
        self.key("+")
        self.assertEqual(app.speed, 4.0)
        for _ in range(10):
            self.key("+")
        self.assertEqual(app.speed, 16.0)
        for _ in range(10):
            self.key("-")
        self.assertEqual(app.speed, 0.25)
        self.key("HOME")
        self.key("RIGHT")
        self.assertAlmostEqual(self.src.time, 5.0, delta=0.01)
        self.key("PGDN")
        self.assertAlmostEqual(self.src.time, 60.0, delta=0.01)
        self.key("HOME")
        t = self.src.time
        self.key(".")
        self.assertGreater(self.src.time, t)

    def test_marks_and_scrub(self):
        app = self.app
        self.key(" ")
        self.key("HOME")
        self.key("n")
        self.assertAlmostEqual(self.src.time, 30.5, delta=0.01)
        self.assertEqual(app.message, "mark")
        self.key("n")
        self.assertEqual(app.message, "no more marks")
        x0, x1, y = app.track()
        self.assertIsNone(app.mouse_capture(app, ("MOUSE_DOWN", x1 - 2, y, 0)))
        self.assertGreater(self.src.time, 55)

    def test_quit(self):
        app = self.app
        quit_called = []
        app.quit = lambda: quit_called.append(1)
        self.key("q")
        self.assertEqual(quit_called, [1])
        self.assertFalse(app.playing)


if __name__ == "__main__":
    unittest.main()
