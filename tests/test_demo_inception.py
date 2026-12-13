"""
The lab page ``inception``: the demo in a view of itself, and the theme wall.

Inside: the view holds a second demo, keys go to it while it has the focus,
Ctrl+G and F2 come back out, and the key capture is gone after the page.
Wall: 21 pictures of one app, one per theme, each what that theme renders,
with different background colours; a frame replays them.

The registry here holds this page and ``glass`` (both lab pages of the same
group). Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest
from collections import Counter
from unittest import mock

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
from console_ui import i18n, themes  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.app import DemoApp  # noqa: E402
from demo.kit import assets, color  # noqa: E402
from demo.kit.appview import AppView  # noqa: E402
from demo.lab import desktop, glass, inception  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402


def _registry():
    return Registry([
        PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                 blurb="@demo.glass.blurb", factory=glass.GlassPage),
        PageInfo("inception", section="lab", order=30, title="@demo.inception.title",
                 blurb="@demo.inception.blurb", factory=inception.InceptionPage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.reg = _registry()
        self.app = demo.build(100, 30, static=True, page="inception", registry=self.reg)
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    def go_live(self):
        """The same app with a clock the test moves."""
        self.clock = [0.0]
        self.app.static = False
        self.app.clock = lambda: self.clock[0]
        self.app.pm.refresh()
        _frame(self.app)


# --------------------------------------------------------------------------- #
class InsideTests(_Case):
    def test_the_view_holds_a_second_demo(self):
        view = self.page.view
        inner = view.inner
        self.assertIsInstance(inner, DemoApp)
        self.assertIsNot(inner, self.app)
        self.assertIs(inner.registry, self.app.registry)
        self.assertEqual((inner.cols, inner.rows), (view.w, view.h))
        self.assertEqual(inner.nav.current_id(), "home")
        frame = _frame(self.app)
        # the inner demo's menu bar, one row under the hint line of the tab
        self.assertIn("Features", frame.row(view.y))
        self.assertEqual(check.bounds_problems(self.app), [])

    def test_keys_go_to_the_demo_inside_while_the_view_has_the_focus(self):
        app, page = self.app, self.page
        inner = page.view.inner
        self.assertIsNot(app.focused(), page.view)      # the tab strip first
        _send(app, "TAB")
        self.assertIs(app.focused(), page.view)
        self.assertEqual(inner.home.highlight().id, "glass")
        _send(app, "DOWN")
        self.assertEqual(inner.home.highlight().id, "inception")
        _send(app, "ENTER")
        self.assertEqual(inner.nav.current_id(), "inception")
        self.assertIsNot(inner.current_page(), page)
        self.assertEqual(app.nav.current_id(), "inception")
        self.assertEqual(check.bounds_problems(app), [])
        # Esc and Tab belong to the demo inside too
        _send(app, "ESCAPE")
        self.assertEqual(inner.nav.current_id(), "home")
        self.assertIs(app.current_page(), page)
        was = inner.focused()
        _send(app, "TAB")
        self.assertIs(app.focused(), page.view)
        self.assertIsNot(inner.focused(), was)

    def test_ctrl_g_comes_back_out(self):
        app, page = self.app, self.page
        _send(app, "TAB")
        frame = _send(app, "CTRL_G")
        self.assertIsNot(app.focused(), page.view)
        self.assertIn("Ctrl+G", frame.row(page.view.y - 1))
        _send(app, "ESCAPE")                            # now the outer demo's
        self.assertEqual(app.nav.current_id(), "home")

    def test_the_line_above_says_who_has_the_keys(self):
        app, page = self.app, self.page
        y = page.view.y - 1
        self.assertNotIn("INSIDE", _frame(app).row(y))
        frame = _send(app, "TAB")
        self.assertIn("INSIDE", frame.row(y))
        self.assertEqual(frame.cell(page.view.x, y)[2], "accent")

    def test_f2_is_always_the_outer_home(self):
        app, page = self.app, self.page
        _send(app, "TAB")
        self.assertIs(app.focused(), page.view)
        _send(app, "F2")
        self.assertEqual(app.nav.current_id(), "home")
        self.assertEqual(page.view.inner.nav.current_id(), "home")

    def test_the_capture_is_gone_after_the_page(self):
        app = self.app
        self.assertEqual(len(app.nav.captures()), 1)
        app.open("glass")
        self.assertEqual(app.nav.captures(), [])
        app.open("inception")
        self.assertEqual(len(app.nav.captures()), 1)
        app.pm.refresh()                                # a remount does not stack them
        self.assertEqual(len(app.nav.captures()), 1)

    def test_a_click_goes_inside(self):
        app, page = self.app, self.page
        view = page.view
        frame = _frame(app)
        spot = None
        for y in range(view.y, view.y + view.h):
            x = frame.row(y).find("Inception", view.x)
            if x >= 0:
                spot = (x + 1, y)
                break
        self.assertIsNotNone(spot)
        _send(app, ("MOUSE_DOWN", spot[0], spot[1], 0), ("MOUSE_UP", spot[0], spot[1], 0))
        self.assertIs(app.focused(), view)
        self.assertEqual(view.inner.home.highlight().id, "inception")

    def test_the_demo_inside_itself_ends(self):
        # large enough that no level falls back to the size card
        app = demo.build(170, 64, static=True, page="inception", registry=self.reg)
        _frame(app)
        level = app
        views = []
        for depth in range(3):
            view = level.current_page().view
            self.assertIsInstance(view.inner, DemoApp, depth)
            views.append(view)
            level = view.inner
            level.open("inception")
            for v in views:             # changed from outside: the kept frames are stale
                v.refresh()
            _frame(app)
            self.assertFalse(level.current_page().guarded, depth)
        last = level.current_page().view
        self.assertIsNone(last.inner)                   # max_depth: nothing built
        for _ in range(3):
            app.on_tick()
        _frame(app)
        self.assertIsNone(last.inner)
        self.assertEqual(check.bounds_problems(app), [])

    def test_a_resize_keeps_the_demo_inside_where_it_was(self):
        app, page = self.app, self.page
        inner = page.view.inner
        inner.open("glass")
        _send(app, ("RESIZE", 120, 34, None))
        view = self.page.view
        self.assertIs(view.inner, inner)
        self.assertEqual((inner.cols, inner.rows), (view.w, view.h))
        self.assertEqual(inner.nav.current_id(), "glass")
        _send(app, ("RESIZE", 60, 16, None))            # the size card
        self.assertTrue(self.page.guarded)
        _send(app, ("RESIZE", 100, 30, None))           # mounted again
        self.assertFalse(self.page.guarded)
        view = self.page.view
        self.assertIs(view.inner, inner)
        self.assertEqual(inner.nav.current_id(), "glass")
        self.assertEqual((inner.cols, inner.rows), (view.w, view.h))
        self.assertEqual(check.bounds_problems(app), [])

    def test_the_demo_inside_follows_the_theme(self):
        app, page = self.app, self.page
        self.assertEqual(page.view.inner.theme_key, app.theme_key)
        app.set_theme("github-light")
        frame = _frame(app)
        self.assertEqual(page.view.inner.theme_key, "github-light")
        page.view.inner.set_theme("dracula")            # its own choice stands...
        _frame(app)
        self.assertEqual(page.view.inner.theme_key, "dracula")
        app.set_theme("github-light")                   # ...until the outer one changes
        app.set_theme("monokai")
        _frame(app)
        self.assertEqual(page.view.inner.theme_key, "monokai")
        app.set_theme("github-light")
        frame = _frame(app)
        want = "#%02x%02x%02x" % tuple(
            int(themes.THEMES["github-light"]["winBg"][i:i + 2], 16) for i in (1, 3, 5))
        found = Counter(frame.cell(x, y)[2]
                        for y in range(page.view.y, page.view.y + page.view.h)
                        for x in range(page.view.x, page.view.x + page.view.w))
        self.assertEqual(found.most_common(1)[0][0], want)

    def test_live_ticks_reach_the_demo_inside(self):
        with mock.patch.dict(assets._gif, {"worker": object()}):       # no decode thread
            self.go_live()
            inner = self.page.view.inner
            calls = []
            inner.on_tick = lambda: calls.append(1)
            self.clock[0] = 1.0
            self.app.on_tick()
            self.assertTrue(calls)
            _frame(self.app)


# --------------------------------------------------------------------------- #
class WallTests(_Case):
    def setUp(self):
        super().setUp()
        self.page.tabs.select(1, self.app)
        self.frame = _frame(self.app)
        self.wall = self.page.wall

    def picture(self, frame, i):
        """The cells of tile ``i``'s picture in ``frame``."""
        x, y, w, h = self.wall.rect(i)
        return [frame.cell(xx, yy) for yy in range(y + 1, y + h) for xx in range(x, x + w)]

    def test_the_wall_has_21_views_with_different_background_colours(self):
        wall = self.wall
        self.assertEqual(wall.keys, themes.ordered())
        self.assertEqual(len(wall.keys), 21)
        self.assertEqual(len(wall.keys), len(themes.THEMES))
        grounds, pictures = {}, set()
        for i, key in enumerate(wall.keys):
            self.assertTrue(wall.fresh(key), key)
            cells = self.picture(self.frame, i)
            self.assertGreater(len(cells), 40)
            pictures.add(tuple(c[2] for c in cells))
            # most of a picture is the window background of its theme
            grounds[key] = Counter(c[2] for c in cells).most_common(1)[0][0]
            self.assertEqual(grounds[key], color.to_hex(themes.THEMES[key], "winBg"), key)
        self.assertEqual(len(pictures), 21)
        # two pairs of bundled themes share a window background
        self.assertEqual(len(set(grounds.values())),
                         len({themes.THEMES[k]["winBg"].lower() for k in wall.keys}))
        self.assertGreaterEqual(len(set(grounds.values())), 19)
        # every tile carries its theme's name
        for i, key in enumerate(wall.keys):
            x, y, w, _h = wall.rect(i)
            label = self.frame.row(y)[x:x + w]
            self.assertIn(themes.THEMES[key]["name"][:8], label)

    def test_a_picture_is_the_app_in_that_theme(self):
        wall = self.wall
        w, h = wall.picture_size()
        for key in ("dracula", "solarized-light"):
            ref = demo.build(inception.SHOT[0], inception.SHOT[1], static=True, registry=self.reg)
            ref.set_theme(key)
            cols, rows = inception.SHOT[0] // 2, inception.SHOT[1] // 2
            view = AppView(0, 0, cols, rows, app=ref, mode="thumb", ink=0.45)
            film = Screen(cols, rows)
            view.draw(film, self.app.palette, self.app, False)
            want = inception.shrink(film, w, h)
            self.assertEqual(wall.shots[key][2], want, key)
            i = wall.keys.index(key)
            got = [(c[0], c[1], c[2]) for c in self.picture(self.frame, i)]
            self.assertEqual(got, [cell for row in want for cell in row], key)

    def test_shrink_averages(self):
        film = Screen(4, 2)
        for x in range(4):
            film.put(x, 0, "▀", "#ff0000" if x < 2 else "#0000ff", "#000000", 0)
            film.put(x, 1, " ", "#ffffff", "#00ff00", 0)
        # 4x4 pixels: red red blue blue / black x4 / green x4 / green x4
        self.assertEqual(inception.shrink(film, 2, 1),
                         [[("▀", "#7f0000", "#00ff00"), ("▀", "#00007f", "#00ff00")]])
        self.assertEqual(inception.shrink(film, 1, 1), [[("▀", "#3f003f", "#00ff00")]])
        self.assertEqual(inception.shrink(film, 4, 2)[1], [(" ", "#00ff00", "#00ff00")] * 4)
        self.assertEqual(inception.shrink(film, 0, 3), [])

    def test_a_frame_replays_the_pictures(self):
        wall = self.wall
        shots = dict(wall.shots)
        with mock.patch.object(wall, "shoot", side_effect=AssertionError("shot again")):
            again = _frame(self.app)
        self.assertEqual(again.text(), self.frame.text())
        self.assertEqual({k: id(v) for k, v in wall.shots.items()},
                         {k: id(v) for k, v in shots.items()})

    def test_one_inner_app_serves_all_tiles(self):
        made = []
        make = self.wall.camera.make
        self.wall.reset(lambda c, r: made.append((c, r)) or make(c, r))
        _frame(self.app)
        self.assertEqual(made, [inception.SHOT])
        self.assertEqual(len(self.wall.shots), 21)

    def test_arrows_move_the_highlight_in_two_directions(self):
        app, wall = self.app, self.wall
        _send(app, "TAB", "TAB")                        # strip, picker, wall
        self.assertIs(app.focused(), wall)
        wall.select(0)
        _send(app, "RIGHT", "RIGHT", "DOWN")
        self.assertEqual(wall.sel, 2 + inception.GRID[0])
        _send(app, "UP", "LEFT")
        self.assertEqual(wall.sel, 1)
        _send(app, "UP", "LEFT", "LEFT")                # stops at the edges
        self.assertEqual(wall.sel, 0)
        self.assertIs(app.focused(), wall)
        _send(app, "END", "DOWN")
        self.assertEqual(wall.sel, 20)
        _send(app, "HOME")
        self.assertEqual(wall.sel, 0)

    def test_enter_uses_the_theme(self):
        app, wall = self.app, self.wall
        _send(app, "TAB", "TAB")
        start = app.theme_key
        target = wall.keys.index("dracula")
        self.assertNotEqual(start, "dracula")
        wall.select(target)
        frame = _send(app, "ENTER")
        self.assertEqual(app.theme_key, "dracula")
        x, y, w, _h = wall.rect(target)
        self.assertEqual(frame.cell(x + w - 1, y)[0], "●")
        old = wall.rect(wall.keys.index(start))
        self.assertNotEqual(frame.cell(old[0] + old[2] - 1, old[1])[0], "●")
        # the choice is the person's: it stays after the page
        app.open("glass")
        self.assertEqual(app.theme_key, "dracula")

    def test_a_click_highlights_and_a_second_click_uses(self):
        app, wall = self.app, self.wall
        target = wall.keys.index("github-light")
        x, y, _w, _h = wall.rect(target)
        _send(app, ("MOUSE_DOWN", x + 2, y + 2, 0), ("MOUSE_UP", x + 2, y + 2, 0))
        self.assertEqual(wall.sel, target)
        self.assertIs(app.focused(), wall)
        self.assertNotEqual(app.theme_key, "github-light")
        _send(app, ("MOUSE_DOWN", x + 2, y + 2, 0), ("MOUSE_UP", x + 2, y + 2, 0))
        self.assertEqual(app.theme_key, "github-light")
        self.assertIsNone(wall.tile_at(wall.w - 1, wall.h - 1))     # the card is no tile

    def test_the_card_names_the_highlighted_theme(self):
        wall = self.wall
        wall.select(wall.keys.index("solarized-light"))
        frame = _frame(self.app)
        x, y, w, h = wall.card_rect()
        self.assertGreater(w, 20)
        text = "\n".join(frame.row(yy)[x:x + w] for yy in range(y, y + h))
        self.assertIn("Solarized Light", text)
        self.assertIn("solarized-light · light", text)
        self.assertIn("Home", text)

    def test_the_page_picker_points_the_camera_elsewhere(self):
        app, page, wall = self.app, self.page, self.wall
        self.assertEqual([pid for pid, _ in page.choices(app)], ["home", "glass"])
        self.assertEqual(page.page_id(app), "home")     # none of the preferred pages here
        self.assertEqual(wall.camera.inner.nav.current_id(), "home")
        before = wall.shots["dracula"][2]
        page.picker.sel = 1
        app.on_tick()
        self.assertEqual(page.state["page"], "glass")
        self.assertEqual(wall.shots, {})
        frame = _frame(app)
        self.assertEqual(wall.camera.inner.nav.current_id(), "glass")
        self.assertEqual(len(wall.shots), 21)
        self.assertNotEqual(wall.shots["dracula"][2], before)
        x, y, w, h = wall.card_rect()
        self.assertIn("Glass", "\n".join(frame.row(yy)[x:x + w] for yy in range(y, y + h)))
        app.pm.refresh()                                # kept for a remount
        self.assertEqual(self.page.picker.sel, 1)
        self.assertEqual(self.page.page_id(app), "glass")

    def test_the_wall_prefers_a_page_over_home(self):
        reg = Registry(_registry().pages() + [
            PageInfo("charts", section="features", order=1, title="@demo.glass.title",
                     blurb="@demo.glass.blurb", factory=glass.GlassPage)])
        app = demo.build(100, 30, static=True, page="inception", registry=reg)
        self.assertEqual(app.current_page().page_id(app), "charts")

    def test_tab_highlight_and_page_outlive_a_remount(self):
        app, wall = self.app, self.wall
        wall.select(7)
        app.on_tick()
        app.pm.refresh()
        self.assertEqual(self.page.tabs.sel, 1)
        self.assertEqual(self.page.wall.sel, 7)
        _frame(app)
        self.assertEqual(check.bounds_problems(app), [])

    def test_every_size_keeps_the_tiles_inside(self):
        for size in ((140, 40), (80, 24), (74, 22)):
            _send(self.app, ("RESIZE", size[0], size[1], None))
            wall = self.page.wall
            self.assertFalse(self.page.guarded, size)
            pw, ph = wall.picture_size()
            self.assertGreaterEqual(ph, 2, size)
            for i, key in enumerate(wall.keys):
                x, y, w, h = wall.rect(i)
                self.assertTrue(wall.x <= x and wall.y <= y and x + w <= wall.x + wall.w
                                and y + h <= wall.y + wall.h, (size, i))
                self.assertEqual(wall.shots[key][:2], (pw, ph), (size, key))
            cx, cy, cw, ch = wall.card_rect()
            self.assertLessEqual(cx + cw, wall.x + wall.w)
            self.assertLessEqual(cy + ch, wall.y + wall.h)
            self.assertEqual(check.bounds_problems(self.app), [])

    def test_live_the_tiles_are_shot_in_turn(self):
        with mock.patch.dict(assets._gif, {"worker": object()}):
            self.go_live()
            wall = self.page.wall
            self.assertIs(self.page.wall, wall)
            self.assertEqual(self.page.tabs.sel, 1)
            sel = wall.keys[wall.sel]
            self.assertEqual(list(wall.shots), [sel])   # the first draw took one
            ticked = []
            inner = wall.camera.inner
            inner.on_tick = lambda: ticked.append(1)
            shot = []
            real = wall.shoot
            with mock.patch.object(wall, "shoot", side_effect=lambda a, k: shot.append(k) or real(a, k)):
                self.clock[0] = inception.WALL_TICK
                self.app.on_tick()
                self.assertEqual(len(shot), 1 + inception.PER_TICK)
                self.assertEqual(shot[0], sel)
                self.assertEqual(len(ticked), 1)        # one turn for the one inner app
                turns = 1 + (len(wall.keys) - 1 + inception.PER_TICK - 1) // inception.PER_TICK
                for n in range(turns - 1):
                    self.clock[0] += inception.WALL_TICK
                    self.app.on_tick()
                self.app.on_tick()                      # no turn before WALL_TICK has passed
                self.assertEqual(set(wall.shots), set(wall.keys))
                self.assertEqual(shot.count(sel), turns)    # the highlighted one every turn
                del shot[:]
                for n in range(20):                     # all there: round and round
                    self.clock[0] += inception.WALL_TICK
                    self.app.on_tick()
                others = [k for k in shot if k != sel]
                self.assertEqual(len(others), 20 * inception.PER_TICK)
                self.assertEqual(len(set(others)), min(20 * inception.PER_TICK, 20))
            self.assertIs(wall.camera.inner, inner)
            _frame(self.app)


if __name__ == "__main__":
    unittest.main()
