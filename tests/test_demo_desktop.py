"""
The lab page ``desktop``: floating windows drawn by one container widget.

A click raises, a title drag moves, a corner drag resizes, keys reach the
child of the top window, an upper window covers a lower one, and nothing
leaves the desk when the terminal shrinks.

The registry here holds this page alone, so the test does not depend on
which other pages exist. Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest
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
from console_ui import i18n  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.screen import SHADE_MARK  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.kit import assets, sim  # noqa: E402
from demo.kit.page import SizeCard  # noqa: E402
from demo.kit.shader import Shader  # noqa: E402
from demo.lab import desktop  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402


def _registry():
    return Registry([PageInfo("desktop", section="lab", order=10,
                              title="@demo.desktop.title", blurb="@demo.desktop.blurb",
                              factory=desktop.DesktopPage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


class _Base(unittest.TestCase):
    SIZE = (100, 30)

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(self.SIZE[0], self.SIZE[1], static=True, page="desktop",
                              registry=_registry())
        self.page = self.app.current_page()
        self.desk = self.page.desk
        self.frame = _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def win(self, key):
        return self.desk.find(key)

    def rect(self, key):
        return self.desk.rect(self.win(key))


# --------------------------------------------------------------------------- #
class WindowTests(_Base):
    def test_five_windows_with_live_children_inside_the_desk(self):
        desk = self.desk
        self.assertEqual([w.key for w in desk.order],
                         ["chart", "table", "plasma", "clock", "picture"])
        self.assertEqual(len(desk.children()), 5)
        self.assertIs(self.app.focused(), desk)             # the one focus stop
        wx, wy, ww, wh = desk.work()
        for win in desk.wins:
            x, y, w, h = desk.rect(win)
            self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww and y + h <= wy + wh, win)
            self.assertEqual((win.child.x, win.child.y, win.child.w, win.child.h),
                             (x + 1, y + 1, w - 2, h - 2))
        self.assertEqual(check.bounds_problems(self.app), [])
        self.assertIsNotNone(self.frame.find("F4"))

    def test_cycle_frame_of_active_window_only(self):
        win = self.desk.active()
        outer = self.desk.rect(win)
        for mode in ("edge", "none", "rule", "box", "classic"):
            _send(self.app, "F4")
            self.assertEqual(win.frame, mode)
            self.assertEqual(self.desk.rect(win), outer)
            self.assertEqual(self.win("chart").frame, "classic")
            self.assertEqual((win.child.x, win.child.y, win.child.w, win.child.h),
                             win.content_rect(*outer))

    def test_a_click_on_a_lower_window_raises_it(self):
        self.assertEqual(self.desk.active().key, "picture")
        x, y, w, h = self.rect("chart")
        self.assertEqual(self.frame.cell(x + 3, y)[2], "winBg2")        # a quiet title bar
        frame = _send(self.app, ("MOUSE_DOWN", x + 2, y + 2, 0), ("MOUSE_UP", x + 2, y + 2, 0))
        self.assertEqual(self.desk.active().key, "chart")
        self.assertEqual(self.desk.wins[-1].key, "chart")
        self.assertEqual(frame.cell(x + 3, y)[2], "accent")             # the active one
        self.assertEqual(self.rect("chart"), (x, y, w, h))              # and it did not move

    def test_a_title_drag_moves_the_window(self):
        x, y, w, h = self.rect("plasma")
        _send(self.app, ("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", x + 10, y - 3, 0),
              ("MOUSE_UP", x + 10, y - 3, 0))
        self.assertEqual(self.rect("plasma"), (x + 6, y - 3, w, h))
        self.assertEqual(self.desk.active().key, "plasma")
        # dragged far off the desk it stops at the edge
        x, y, w, h = self.rect("plasma")
        _send(self.app, ("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", -40, -40, 0),
              ("MOUSE_UP", -40, -40, 0))
        wx, wy, _ww, _wh = self.desk.work()
        self.assertEqual(self.rect("plasma"), (wx, wy, w, h))

    def test_a_corner_drag_resizes_down_to_the_minimum(self):
        self.desk.lift(self.win("chart"))       # its corner lies under the picture
        x, y, w, h = self.rect("chart")
        cx, cy = x + w - 1, y + h - 1
        _send(self.app, ("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", cx + 5, cy + 2, 0),
              ("MOUSE_UP", cx + 5, cy + 2, 0))
        self.assertEqual(self.rect("chart"), (x, y, w + 5, h + 2))
        chart = self.win("chart")
        self.assertEqual((chart.child.w, chart.child.h), (w + 3, h))
        cx, cy = cx + 5, cy + 2
        _send(self.app, ("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", x, y, 0),
              ("MOUSE_UP", x, y, 0))
        self.assertEqual(self.rect("chart"), (x, y, chart.min_w, chart.min_h))

    def test_a_click_goes_on_to_the_child_with_its_own_coordinates(self):
        table = self.page.table
        self.desk.lift(self.win("table"))
        _frame(self.app)
        self.assertEqual(table.sel, 0)
        # third data row: the header and its rule take the first two rows
        _send(self.app, ("MOUSE_DOWN", table.x + 3, table.y + 4, 0),
              ("MOUSE_UP", table.x + 3, table.y + 4, 0))
        self.assertEqual(table.sel, 2)

    def test_keys_reach_the_child_of_the_top_window(self):
        table = self.page.table
        self.desk.lift(self.win("table"))
        before = self.rect("table")
        _send(self.app, "DOWN", "DOWN")
        self.assertEqual(table.sel, 2)
        self.assertEqual(self.rect("table"), before)
        # a child with no use for the arrows: they move its window
        self.desk.lift(self.win("clock"))
        x, y, w, h = self.rect("clock")
        _send(self.app, "LEFT")
        self.assertEqual(self.rect("clock"), (x - self.desk.STEP[0], y, w, h))
        self.assertIs(self.app.focused(), self.desk)        # the focus stayed

    def test_keys_move_resize_cycle_and_hide(self):
        desk = self.desk
        _send(self.app, "F6")
        self.assertEqual(desk.active().key, "chart")        # the bottom one came up
        _send(self.app, "SHIFT_F6")
        self.assertEqual(desk.active().key, "picture")
        x, y, w, h = self.rect("picture")
        _send(self.app, "CTRL_LEFT", "CTRL_UP", "SHIFT_RIGHT", "SHIFT_DOWN")
        self.assertEqual(self.rect("picture"), (x - 2, y - 1, w + 2, h + 1))
        _send(self.app, "F9")
        self.assertEqual(self.rect("picture"), desk.work())
        _send(self.app, "F9")
        self.assertEqual(self.rect("picture"), (x - 2, y - 1, w + 2, h + 1))
        _send(self.app, "F8")
        self.assertFalse(self.win("picture").open)
        self.assertEqual(desk.active().key, "clock")

    def test_close_glyph_hides_and_the_window_list_reopens(self):
        desk = self.desk
        x, y, w, h = self.rect("picture")
        frame = _send(self.app, ("MOUSE_DOWN", x + w - 3, y, 0), ("MOUSE_UP", x + w - 3, y, 0))
        picture = self.win("picture")
        self.assertFalse(picture.open)
        self.assertNotIn(picture.child, desk.children())
        self.assertIsNone(frame.find("■ Picture"))
        bar = desk.y + desk.h - 1
        at = frame.row(bar).find("Picture")
        self.assertGreater(at, 0)
        frame = _send(self.app, ("MOUSE_DOWN", at, bar, 0), ("MOUSE_UP", at, bar, 0))
        self.assertTrue(picture.open)
        self.assertIs(desk.active(), picture)
        self.assertIsNotNone(frame.find("■ Picture"))
        _send(self.app, "5")                    # the active one: the list hides it
        self.assertFalse(picture.open)
        _send(self.app, "5")
        self.assertIs(desk.active(), picture)
        _send(self.app, "1")                    # another one: raised
        self.assertEqual(desk.active().key, "chart")

    def test_maximise_glyph(self):
        x, y, w, h = self.rect("picture")
        _send(self.app, ("MOUSE_DOWN", x + w - 6, y, 0), ("MOUSE_UP", x + w - 6, y, 0))
        self.assertEqual(self.rect("picture"), self.desk.work())
        self.assertEqual(check.bounds_problems(self.app), [])


# --------------------------------------------------------------------------- #
class OverlapTests(_Base):
    def test_an_upper_window_hides_what_is_under_it(self):
        desk = self.desk
        clock, chart = self.win("clock"), self.win("chart")
        desk.lift(clock)
        clock.x, clock.y = chart.x + 2, chart.y + 1         # onto the chart
        frame = _frame(self.app)
        x, y, w, h = desk.rect(clock)
        for yy in range(y + 1, y + h - 1):
            for xx in range(x + 1, x + w - 1):
                ch, _fg, bg, _at = frame.cell(xx, yy)
                self.assertFalse(ch and 0x2800 <= ord(ch[0]) <= 0x28FF, (xx, yy, ch))
                self.assertEqual(bg, "winBg", (xx, yy))
        # the chart still shows beside it
        cx, cy, cw, chh = desk.rect(chart)
        self.assertEqual(frame.cell(cx + 1, cy + 1)[0], "1")            # the axis text "100"
        # and the shadow of the upper window darkens the lower one
        fg, bg = frame.cell(x + w, y + 2)[1:3]
        self.assertTrue(fg.startswith(SHADE_MARK) and bg.startswith(SHADE_MARK), (fg, bg))

    def test_a_child_never_paints_outside_its_window(self):
        desk = self.desk
        plasma = self.win("plasma")
        desk.lift(plasma)
        frame = _frame(self.app)
        x, y, w, h = desk.rect(plasma)
        half = [(xx, yy) for yy in range(desk.y, desk.y + desk.h)
                for xx in range(desk.x, desk.x + desk.w)
                if frame.cell(xx, yy)[0] == "▀" and frame.cell(xx, yy)[1].startswith("#")
                and frame.cell(xx, yy)[2].startswith("#")       # a pixel pair, not a letter
                and not (x < xx < x + w - 1 and y < yy < y + h - 1)]
        px, py, pw, ph = desk.rect(self.win("picture"))
        outside = [c for c in half
                   if not (px < c[0] < px + pw - 1 and py < c[1] < py + ph - 1)]
        self.assertEqual(outside, [])

    def test_windows_stay_inside_when_the_terminal_shrinks(self):
        desk = self.desk
        before = {w.key: desk.rect(w) for w in desk.wins}
        for size in ((70, 22), (64, 20)):
            _send(self.app, ("RESIZE", size[0], size[1], None))
            self.assertIs(self.page.desk, desk)             # no remount: it still fits
            wx, wy, ww, wh = desk.work()
            for win in desk.wins:
                x, y, w, h = desk.rect(win)
                self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww
                                and y + h <= wy + wh, (size, win, (x, y, w, h)))
            self.assertEqual(check.bounds_problems(self.app), [])
        _send(self.app, ("RESIZE", 100, 30, None))
        self.assertEqual({w.key: desk.rect(w) for w in desk.wins}, before)

    def test_below_the_minimum_the_size_card_stands_in(self):
        _send(self.app, ("RESIZE", 40, 12, None))
        self.assertIsInstance(self.app.widgets[0], SizeCard)
        _send(self.app, ("RESIZE", 1, 1, None))
        _send(self.app, ("RESIZE", 100, 30, None))
        self.assertIsNot(self.page.desk, self.desk)
        self.assertEqual(check.bounds_problems(self.app), [])


# --------------------------------------------------------------------------- #
class LiveTests(_Base):
    def test_geometry_survives_a_remount(self):
        desk = self.desk
        x, y, w, h = self.rect("chart")
        desk.lift(self.win("chart"))
        desk.move(self.win("chart"), 4, 2)
        desk.close(self.win("clock"))
        self.app.pm.refresh()
        again = self.page.desk
        self.assertIsNot(again, desk)
        _frame(self.app)
        self.assertEqual(again.rect(again.find("chart")), (x + 4, y + 2, w, h))
        self.assertEqual(again.active().key, "chart")
        self.assertFalse(again.find("clock").open)

    def test_the_clock_shows_the_fixed_time_and_ticks_change_nothing_static(self):
        self.assertEqual(sim.clock_hms(self.app), sim.STATIC_TIME)
        self.assertEqual(self.page.clock.text(), "10:08")
        text = self.frame.text()
        for _ in range(20):
            self.app.on_tick()
        self.assertEqual(_frame(self.app).text(), text)

    def test_the_animation_walk_reaches_the_children(self):
        shader = self.page.shader
        self.assertIsInstance(shader, Shader)
        self.assertIn(shader, self.desk.children())
        self.assertFalse(shader.animating)                  # a static app holds still
        self.app.static = False
        _frame(self.app)
        self.assertTrue(shader.animating)
        self.app._tick_animating()
        self.assertTrue(self.app._animating)
        self.desk.close(self.win("plasma"))                 # a hidden window is not walked
        self.app._tick_animating()
        self.assertFalse(self.app._animating)

    def test_live_data_moves_the_chart_and_the_table(self):
        clock = [0.0]
        self.app.static = False
        self.app.clock = lambda: clock[0]
        self.app.pm.refresh()
        page = self.page
        series = [list(s) for s in page.chart.series]
        rows = [list(r) for r in page.table.rows]
        with mock.patch.dict(assets._gif, {"worker": object()}):       # no decode thread
            clock[0] = 1.5
            self.app.on_tick()
        self.assertNotEqual(page.chart.series, series)
        self.assertEqual([len(s) for s in page.chart.series], [48, 48])
        self.assertNotEqual(page.table.rows, rows)
        cpu = [r[2] for r in page.table.rows]
        self.assertEqual(cpu, sorted(cpu, reverse=True))    # busiest first


class GifTests(unittest.TestCase):
    def test_shrink_takes_every_nth_pixel(self):
        w = h = 8
        data = bytearray()
        for y in range(h):
            for x in range(w):
                data += bytes((x * 10, y * 10, 7, 255))
        small = assets.thin(Bitmap(w, h, bytes(data)), side=4)
        self.assertEqual((small.w, small.h), (4, 4))
        self.assertEqual(small.pixel(0, 0), (10, 10, 7, 255))
        self.assertEqual(small.pixel(3, 2), (70, 50, 7, 255))
        same = Bitmap(3, 3, bytes(36))
        self.assertIs(assets.thin(same, side=4), same)

    def test_a_static_app_gets_the_first_frame_and_starts_no_worker(self):
        app = types.SimpleNamespace(static=True, clock=lambda: 0.0)
        with mock.patch.dict(assets._gif, {"first": None, "frames": None, "worker": None}):
            frames = assets.gif_frames(app)
            self.assertEqual(len(frames), 1)
            self.assertLessEqual(max(frames[0][0].w, frames[0][0].h), 2 * assets.GIF_SIDE)
            self.assertIsNone(assets._gif["worker"])
            image = assets.gif_image(app)
            self.assertEqual(len(image.frames), 1)
            ready = [(frames[0][0], 0.07), (frames[0][0], 0.07), (frames[0][0], 0.07)]
            assets._gif["frames"] = ready
            self.assertTrue(assets.adopt_gif(image, app))
            self.assertEqual(len(image.frames), 3)
            self.assertFalse(assets.adopt_gif(image, app))


if __name__ == "__main__":
    unittest.main()
