"""
Gallery walk (demo/lab/walk.py): a first-person gallery cast in half-block
pixels, the demo's own pages on its walls. A frame is rows of hex strings
of the asked size; walls stop the camera; Enter in front of a picture opens
its page and nowhere else does anything; the same pose gives the same
picture; a theme change takes the pictures again; the camera walks its loop
until a key and again after a pause.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import math
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from demo import nav  # noqa: E402
from demo.kit.color import luma  # noqa: E402
from demo.lab import walk  # noqa: E402
from test_demo_idle import LIVE, idle_run  # noqa: E402

HEX = re.compile(r"^#[0-9a-f]{6}$")


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=(100, 30)):
        """The page in a static app (one frame from the door), then made
        live on a clock the test moves."""
        app = demo.build(size[0], size[1], static=True, page="walk")
        _frame(app)
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        return app

    def arrive(self, size=(100, 30)):
        """The page opened from Home in a live app."""
        app = demo.build(size[0], size[1], static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        app.open("walk")
        return app

    def wait(self, app, seconds, step=walk.TICK):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got

    def gallery(self, app):
        return app.current_page().gallery


def _ready_gallery():
    """A gallery in a theme, without a page."""
    g = walk.Gallery()
    g.prepare(THEMES["syard"])
    return g


# --------------------------------------------------------------------------- #
class GalleryTests(unittest.TestCase):
    def test_a_frame_is_h_rows_of_w_hex_strings(self):
        g = _ready_gallery()
        for w, h in ((98, 48), (40, 20), (7, 3), (160, 76), (1, 1)):
            with self.subTest(size=(w, h)):
                rows = g.frame(w, h, 0.0)
                self.assertEqual(len(rows), h)
                for row in rows:
                    self.assertEqual(len(row), w)
                    for c in row:
                        self.assertRegex(c, HEX)
        self.assertEqual(g.frame(0, 4, 0.0), [[], [], [], []])

    def test_the_same_pose_gives_the_same_frame(self):
        a, b = _ready_gallery(), _ready_gallery()
        for pose in (walk.START, (3.6, 9.0, 0.0), (8.2, 3.1, 2.0), (6.0, 7.5, 3.3)):
            with self.subTest(pose=pose):
                a.set_pose(*pose)
                b.set_pose(*pose)
                self.assertEqual(a.frame(98, 48, 0.0), b.frame(98, 48, 5.0))
        a.set_pose(3.6, 9.0, 0.1)
        self.assertNotEqual(a.frame(98, 48, 0.0), b.frame(98, 48, 0.0))

    def test_ceiling_walls_and_floor_differ_in_every_theme(self):
        for key in sorted(THEMES):
            with self.subTest(theme=key):
                g = walk.Gallery()
                g.prepare(THEMES[key])
                rows = g.frame(98, 48, 0.0)            # from the door: Home ahead
                top, mid, low = rows[0][0], rows[24][0], rows[47][0]
                self.assertEqual(len({top, mid, low}), 3)
                tn = g.tones(THEMES[key])
                lum = {k: luma(tn[k]) for k in ("ceiling", "wall", "floor")}
                self.assertGreaterEqual(min(abs(lum["ceiling"] - lum["wall"]),
                                            abs(lum["wall"] - lum["floor"]),
                                            abs(lum["ceiling"] - lum["floor"])), 25, lum)

    def test_the_door_faces_a_picture(self):
        g = _ready_gallery()
        got = g.facing()
        self.assertIsNotNone(got)
        self.assertEqual(walk.PICTURES[got[0]][0], nav.HOME)
        self.assertGreater(got[1], walk.REACH)            # seen, not in reach

    def test_every_hold_of_the_loop_faces_a_picture_in_reach(self):
        g = _ready_gallery()
        seen = set()
        for x, y, deg, hold in walk.TOUR:
            if hold and (x, y) != walk.START[:2]:
                g.set_pose(x, y, math.radians(deg))
                got = g.facing()
                self.assertIsNotNone(got, (x, y, deg))
                self.assertLessEqual(got[1], walk.REACH)
                seen.add(got[0])
        self.assertEqual(seen, set(range(len(walk.PICTURES))))

    def test_the_loop_never_enters_a_wall(self):
        tour = walk.Tour()
        self.assertGreater(tour.length, 20.0)
        n = 2000
        for i in range(n):
            x, y, _a = tour.pose(i * tour.length / n)
            self.assertTrue(walk.Walker._clear(x, y), (i, x, y))
        self.assertEqual(tour.pose(0.0), walk.START)
        self.assertEqual(tour.pose(tour.length), walk.START)

    def test_the_map(self):
        self.assertEqual(len(walk.MAP), 12)
        self.assertEqual({len(row) for row in walk.MAP}, {12})
        walls = [(cells, side) for _pid, cells, side in walk.PICTURES] + [walk.DOOR]
        for cells, side in walls:
            nx, ny = walk._NORMALS[side]
            for cx, cy in cells:
                self.assertEqual(walk.MAP[cy][cx], "#")
                self.assertTrue(walk.free(cx + 0.5 + nx, cy + 0.5 + ny), (cx, cy, side))

    def test_a_shot_becomes_a_picture(self):
        g = _ready_gallery()
        g.set_pose(3.6, 9.0, 0.0)
        blank = g.frame(98, 48, 0.0)
        before = g.version
        g.set_shot(0, [["#ff0000"] * 50 for _ in range(30)])
        self.assertGreater(g.version, before)
        red = g.frame(98, 48, 0.0)
        self.assertNotEqual(red, blank)
        self.assertIn("#ff0000", red[24])


class WalkerTests(_Case):
    def test_walking_into_a_wall_does_not_pass_it(self):
        app = self.build()
        page = app.current_page()
        g = page.gallery
        g.set_pose(1.5, 9.0, math.pi)                     # toward the door
        for _ in range(40):
            app._dispatch("UP")
        x, y, _a = g.pose
        self.assertAlmostEqual(x, 1.0 + walk.RADIUS, delta=walk.STEP)
        self.assertGreaterEqual(x, 1.0 + walk.RADIUS - 1e-9)
        self.assertTrue(walk.Walker._clear(x, y))
        g.set_pose(2.0, 9.0, math.radians(200))           # at a slant: slides along
        for _ in range(40):
            app._dispatch("UP")
        x2, y2, _a = g.pose
        self.assertTrue(walk.Walker._clear(x2, y2))
        self.assertLess(y2, 9.0)
        for key in ("a", "d", "DOWN", "A", "D"):
            for _ in range(60):
                app._dispatch(key)
                self.assertTrue(walk.Walker._clear(*g.pose[:2]), key)

    def test_keys_move_and_turn(self):
        app = self.build()
        g = self.gallery(app)
        self.assertIs(app.focused(), app.current_page().walker)    # the focus on entry
        x, y, a = g.pose
        app._dispatch("UP")
        self.assertAlmostEqual(g.pose[0], x + walk.STEP)
        app._dispatch("RIGHT")
        self.assertAlmostEqual(g.pose[2], (a + walk.TURN) % (2 * math.pi))
        app._dispatch("LEFT")
        app._dispatch("d")
        self.assertAlmostEqual(g.pose[1], y + walk.STEP)
        app._dispatch(("MOUSE_WHEEL_UP", 50, 10))
        self.assertAlmostEqual(g.pose[0], x + 2 * walk.STEP)
        app._dispatch("HOME")
        self.assertEqual(g.pose, walk.START)

    def test_enter_in_front_of_a_picture_opens_its_page(self):
        for n, (pid, _cells, _side) in enumerate(walk.PICTURES):
            with self.subTest(page=pid):
                app = self.build()
                hold = [p for p in walk.TOUR if p[3] and (p[0], p[1]) != walk.START[:2]]
                g = self.gallery(app)
                for x, y, deg, _h in hold:
                    g.set_pose(x, y, math.radians(deg))
                    if g.facing()[0] == n:
                        break
                _frame(app)
                name = app.current_page().page_name(app, pid)
                self.assertIn(name, _frame(app).text())     # the line says what Enter opens
                app._dispatch("ENTER")
                self.assertEqual(app.nav.current_id(), pid)

    def test_enter_anywhere_else_does_nothing(self):
        app = self.build()
        g = self.gallery(app)
        for pose in (walk.START,                          # Home seen, out of reach
                     (1.5, 9.0, math.pi),                 # the door
                     (2.5, 2.5, math.pi),                 # a plain wall
                     (4.6, 7.4, math.radians(10)),        # Home from the side, too slanted
                     (6.5, 7.5, 0.0)):                    # down a long room
            with self.subTest(pose=pose):
                g.set_pose(*pose)
                app._dispatch("ENTER")
                self.assertEqual(app.nav.current_id(), "walk")

    def test_the_map_key(self):
        app = self.build()
        page = app.current_page()
        plain = _frame(app)
        app._dispatch("m")
        self.assertTrue(page.walker.show_map)
        shown = _frame(app).text()
        self.assertIn("██", shown)
        self.assertNotEqual(shown, plain.text())
        app._dispatch("M")
        self.assertFalse(page.walker.show_map)


class PageTests(_Case):
    def test_a_static_app_shows_the_door_view_with_its_pictures(self):
        app = demo.build(100, 30, static=True, page="walk")
        frame = _frame(app)
        page = app.current_page()
        self.assertEqual(page.gallery.pose, walk.START)
        self.assertTrue(all(s is not None for s in page.gallery.shots))
        self.assertEqual(page.due(app), [])
        for _ in range(5):
            app.on_tick()
        self.assertEqual(_frame(app).ch, frame.ch)
        self.assertEqual(_frame(app).fg, frame.fg)

    def test_the_camera_walks_until_a_key_and_again_after_a_pause(self):
        app = self.arrive()
        page = app.current_page()
        g = page.gallery
        self.assertTrue(page.autopilot())
        poses = []
        for _ in range(60):
            self.wait(app, walk.TICK)
            poses.append(g.pose)
        self.assertGreater(len(set(poses)), 20)
        self.assertNotEqual(g.pose, walk.START)
        app._dispatch("UP")
        self.assertFalse(page.autopilot())
        held = g.pose
        got = self.wait(app, walk.IDLE - 1.0)
        self.assertEqual(g.pose, held)
        self.assertEqual(got[-5:], [False] * 5)
        self.wait(app, 1.5)
        self.assertTrue(page.autopilot())                     # from the door again
        self.assertLess(math.hypot(g.pose[0] - walk.START[0], g.pose[1] - walk.START[1]), 1.0)

    def test_the_shots_are_taken_one_a_tick_and_again_for_a_theme(self):
        app = self.arrive()
        page = app.current_page()
        g = page.gallery
        _frame(app)
        self.assertEqual(g.shots, [None] * len(walk.PICTURES))   # the first frame waits for none
        for k in range(1, len(walk.PICTURES) + 1):
            self.wait(app, walk.TICK)
            self.assertEqual(sum(s is not None for s in g.shots), k)
        self.assertEqual(page.due(app), [])
        old = list(g.shots)
        app.set_theme("github-light")
        self.assertEqual(len(page.due(app)), len(walk.PICTURES))
        self.wait(app, walk.TICK * (len(walk.PICTURES) + 1))
        self.assertEqual(page.due(app), [])
        for a, b in zip(old, g.shots):
            self.assertNotEqual(a, b)

    def test_composes_at_small_sizes(self):
        for size in ((40, 12), (1, 1), (50, 16)):
            with self.subTest(size=size):
                app = demo.build(size[0], size[1], static=True, page="walk")
                frame = _frame(app)
                self.assertEqual((frame.cols, frame.rows), size)
                for _ in range(5):
                    app.on_tick()
                self.assertEqual(check.bounds_problems(app), [])

    def test_leave_gives_back_what_the_page_took(self):
        app = demo.build(100, 30, static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        before = (app.after_draw, app.mouse_capture, app.key_capture, app.hover,
                  app.tick_interval, tuple(app.nav.captures()))
        app.open("walk")
        self.assertEqual(app.tick_interval, walk.TICK)
        self.wait(app, 0.5)
        app.open("home")
        self.assertEqual((app.after_draw, app.mouse_capture, app.key_capture, app.hover,
                          app.tick_interval, tuple(app.nav.captures())), before)

    def test_it_is_live(self):
        self.assertIn("walk", LIVE)
        _app, nbytes, _composed = idle_run("walk")
        self.assertGreater(nbytes, 0)

    def test_the_module_names(self):
        self.assertEqual(walk.PAGE.id, "walk")
        self.assertEqual(walk.PAGE.order, 130)
        self.assertEqual(demo.registry.discover().find("walk").section, "lab")
        self.assertEqual(walk.LEVELS, 6)
        self.assertEqual(len(walk.PICTURES), 6)
        ids = demo.registry.discover().ids()
        for pid, _cells, _side in walk.PICTURES:
            self.assertTrue(pid == nav.HOME or pid in ids, pid)


if __name__ == "__main__":
    unittest.main()
