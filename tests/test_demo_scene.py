"""
The lab page ``scene``: shader effects, falling glyphs, the Mandelbrot
explorer.

Effects are pure functions of the time and follow the theme; a static app
shows still frames. In the explorer a wheel event changes the view
rectangle around the pointer, a drag pans, rows come from a worker in
batches, a new view cancels the render before it, and leaving the page (or
the scene) leaves no worker running.

The registry here holds this page and ``glass``. Headless: nothing reaches
a terminal.
"""
import os
import sys
import threading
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
from console_ui import i18n, themes  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.kit import color  # noqa: E402
from demo.kit.shader import EFFECTS, make_effect  # noqa: E402
from demo.lab import glass, scene  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

DARK, LIGHT = themes.THEMES["syard"], themes.THEMES["github-light"]


def _registry():
    return Registry([
        PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                 blurb="@demo.glass.blurb", factory=glass.GlassPage),
        PageInfo("scene", section="lab", order=50, title="@demo.scene.title",
                 blurb="@demo.scene.blurb", factory=scene.ScenePage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _luma(hex_color):
    r, g, b = color.rgb(hex_color)
    return r * 299 + g * 587 + b * 114


# --------------------------------------------------------------------------- #
class EffectTests(unittest.TestCase):
    def test_fire_and_starfield_are_kit_effects(self):
        self.assertIs(EFFECTS["fire"], scene.Fire)
        self.assertIs(EFFECTS["starfield"], scene.Starfield)
        self.assertIsInstance(make_effect("fire"), scene.Fire)
        self.assertIsInstance(make_effect("starfield"), scene.Starfield)

    def test_fire_is_a_function_of_the_time_and_the_theme(self):
        a, b = scene.Fire(), scene.Fire()
        a.prepare(DARK)
        b.prepare(DARK)
        one = a.frame(60, 40, 1.5)
        self.assertEqual((len(one), len(one[0])), (40, 60))
        self.assertEqual(one, b.frame(60, 40, 1.5))             # same time, same picture
        self.assertEqual(one, a.frame(60, 40, 1.5))
        self.assertNotEqual(one, a.frame(60, 40, 2.5))
        version = a.version
        a.prepare(LIGHT)
        self.assertGreater(a.version, version)                  # the shader must redraw
        self.assertNotEqual(a.frame(60, 40, 1.5), one)
        a.prepare(LIGHT)
        self.assertEqual(a.version, version + 1)                # the same theme: no change

    def test_fire_is_cold_at_the_top_and_hot_at_the_bottom(self):
        fire = scene.Fire()
        fire.prepare(DARK)
        ground = color.to_hex(DARK, "desktopBg")
        for t in (0.0, 0.7, 3.1):
            rows = fire.frame(80, 50, t)
            self.assertEqual(set(rows[0]), {ground})
            top = sum(_luma(c) for c in rows[5]) / 80.0
            mid = sum(_luma(c) for c in rows[30]) / 80.0
            low = sum(_luma(c) for c in rows[49]) / 80.0
            self.assertLess(top, mid)
            self.assertLess(mid, low)
            for row in rows:
                for c in row:
                    self.assertRegex(c, "^#[0-9a-f]{6}$")

    def test_the_starfield_is_a_function_of_the_time_and_the_theme(self):
        a, b = scene.Starfield(), scene.Starfield()
        a.prepare(DARK)
        b.prepare(DARK)
        one = a.frame(80, 50, 2.0)
        self.assertEqual(one, b.frame(80, 50, 2.0))
        self.assertNotEqual(one, a.frame(80, 50, 2.4))
        ground = color.to_hex(DARK, "desktopBg")
        flat = [c for row in one for c in row]
        stars = [c for c in flat if c != ground]
        self.assertGreater(len(stars), 40)
        self.assertGreater(flat.count(ground), len(flat) * 0.9)
        self.assertGreater(max(_luma(c) for c in stars), _luma(ground) + 100000)
        a.prepare(LIGHT)
        self.assertEqual(a.frame(80, 50, 2.0)[0][0], color.to_hex(LIGHT, "desktopBg"))

    def test_standout_keeps_a_colour_that_shows_and_moves_one_that_does_not(self):
        self.assertEqual(color.standout(DARK, "title"), color.to_hex(DARK, "title"))
        tv = themes.THEMES["turbovision"]               # black titles, a dark blue desktop
        self.assertLess(abs(_luma(color.to_hex(tv, "title")) - _luma(color.to_hex(tv, "desktopBg"))),
                        96000)
        self.assertGreater(_luma(color.standout(tv, "title")),
                           _luma(color.to_hex(tv, "desktopBg")) + 96000)
        self.assertLess(_luma(color.standout(DARK, "#f0f0f0", "#ffffff")), 100000)  # toward black
        self.assertEqual(color.standout(DARK, "#808080", "#000000", least=10), "#808080")

    def test_stars_and_glyphs_show_on_every_theme(self):
        for key in themes.ordered():
            pal = themes.THEMES[key]
            ground = _luma(color.to_hex(pal, "desktopBg"))
            field = scene.Starfield()
            field.prepare(pal)
            rows = field.frame(80, 50, 2.0)
            self.assertEqual(rows[0][0], color.to_hex(pal, "desktopBg"), key)
            self.assertGreater(max(abs(_luma(c) - ground) for row in rows for c in row), 80000, key)
            head, tail, bg = scene.Rain().shades(pal)
            self.assertEqual(bg, color.to_hex(pal, "desktopBg"))
            self.assertGreater(abs(_luma(head) - ground), 80000, key)
            self.assertGreater(abs(_luma(tail[0]) - ground), 50000, key)

    def test_a_star_comes_closer(self):
        field = scene.Starfield(count=1)
        field.stars = [(0.5, 0.25, 0.9)]
        field.prepare(DARK)
        ground = color.to_hex(DARK, "desktopBg")

        def where(t):
            rows = field.frame(200, 200, t)
            spots = [(x, y, c) for y, row in enumerate(rows) for x, c in enumerate(row)
                     if c != ground]
            return max(spots, key=lambda s: _luma(s[2]))

        far, near = where(0.0), where(5.0)
        self.assertGreater(near[0], far[0])                     # outward from the centre
        self.assertGreater(near[1], far[1])
        self.assertGreater(_luma(near[2]), _luma(far[2]))       # and brighter

    def test_fire_fast_path_is_the_per_pixel_loop(self):
        for pal, speed in ((DARK, 1.0), (LIGHT, -1.7)):
            slow, fast = scene.Fire(speed=speed), scene.Fire(speed=speed)
            slow.fast = False
            slow.prepare(pal)
            fast.prepare(pal)
            for w, h in ((1, 1), (9, 4), (200, 112), (80, 2)):
                for t in (0.0, 1.5, 2.0 / 3.0, -11.2, 54321.9):
                    with self.subTest(size=(w, h), t=t, speed=speed):
                        self.assertEqual(fast.frame(w, h, t), slow.frame(w, h, t))
        self.assertEqual(scene.Fire().frame(0, 2, 1.0), [[], []])

    def test_two_seeds_give_two_pictures(self):
        import random
        a = scene.Fire(rng=random.Random(1))
        b = scene.Fire(rng=random.Random(2))
        a.prepare(DARK)
        b.prepare(DARK)
        self.assertNotEqual(a.frame(40, 30, 1.0), b.frame(40, 30, 1.0))

    def test_mandel_row(self):
        depth = 50
        self.assertEqual(scene.mandel_row(0.0, 1.0, 0.0, 1, depth), [depth])        # the origin
        self.assertEqual(scene.mandel_row(-1.0, 1.0, 0.0, 1, depth), [depth])       # the bulb
        self.assertEqual(scene.mandel_row(-0.1, 1.0, 0.65, 1, depth), [depth])      # in the set
        self.assertEqual(scene.mandel_row(-1.75, 1.0, 0.0, 1, 500), [500])          # on the needle
        out = scene.mandel_row(1.0, 1.0, 1.0, 1, depth)[0]
        self.assertLess(out, 4)
        row = scene.mandel_row(-2.0, 0.05, 0.3, 60, depth)
        self.assertEqual(len(row), 60)
        self.assertEqual(row, scene.mandel_row(-2.0, 0.05, -0.3, 60, depth))        # symmetric
        self.assertTrue(all(0 <= v <= depth for v in row))
        self.assertIn(depth, row)
        self.assertLess(min(row), 5)

    def test_row_order_is_coarse_first(self):
        for n in (1, 7, 8, 52, 80):
            order = scene.row_order(n)
            self.assertEqual(sorted(order), list(range(n)), n)
        self.assertEqual(scene.row_order(52)[:7], [0, 8, 16, 24, 32, 40, 48])


# --------------------------------------------------------------------------- #
class _Case(unittest.TestCase):
    SCENE = 0

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="scene", registry=_registry())
        if self.SCENE:
            self.page.deck.select(self.SCENE, self.app)
        _frame(self.app)

    def tearDown(self):
        mandel = getattr(self.app.current_page(), "mandel", None)
        if mandel is not None:
            mandel.stop()
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.current_page()

    def go_live(self):
        self.clock = [10.0]
        self.app.static = False
        self.app.clock = lambda: self.clock[0]
        self.app.pm.refresh()


class DeckTests(_Case):
    def test_five_scenes_and_the_switch_follow_each_other(self):
        app, page = self.app, self.page
        self.assertEqual([key for key, _ in page.deck.cards], list(scene.SCENES))
        self.assertIs(app.focused(), page.deck)
        self.assertEqual(page.deck.key(), "plasma")
        _send(app, "3")
        self.assertEqual(page.deck.key(), "stars")
        self.assertEqual(page.switch.sel, 2)
        _send(app, "RIGHT")
        self.assertEqual(page.deck.key(), "rain")
        _send(app, "LEFT", "LEFT")
        self.assertEqual(page.deck.key(), "fire")
        page.switch.select(4, app)                              # the switch drives the deck
        self.assertEqual(page.deck.key(), "mandel")
        self.assertEqual(page.state["scene"], 4)
        frame = _frame(app)
        self.assertIn("depth", frame.row(page.switch.y))        # the fractal's keys
        _send(app, "1")
        self.assertNotIn("depth", _frame(app).row(page.switch.y))
        app.pm.refresh()
        self.assertEqual(self.page.deck.key(), "plasma")

    def test_the_scene_outlives_a_remount(self):
        app = self.app
        _send(app, "4")
        app.pm.refresh()
        self.assertEqual(self.page.deck.key(), "rain")
        self.assertEqual(self.page.switch.sel, 3)

    def test_every_scene_fills_the_deck_at_every_size(self):
        for size in ((140, 40), (80, 24), (62, 18)):
            _send(self.app, ("RESIZE", size[0], size[1], None))
            page = self.page
            self.assertFalse(page.guarded, size)
            for n in range(len(scene.SCENES)):
                page.deck.select(n, self.app)
                frame = _frame(self.app)
                deck, card = page.deck, page.deck.card()
                self.assertEqual((card.x, card.y, card.w, card.h),
                                 (deck.x, deck.y, deck.w, deck.h), (size, n))
                self.assertEqual(check.bounds_problems(self.app), [])
                if scene.SCENES[n] != "rain":
                    for x in (deck.x, deck.x + deck.w - 1):
                        for y in (deck.y, deck.y + deck.h - 2):
                            self.assertEqual(frame.cell(x, y)[0], "▀", (size, n, x, y))

    def test_a_static_app_shows_still_frames(self):
        app, page = self.app, self.page
        for n in range(len(scene.SCENES)):
            page.deck.select(n, app)
            one = _frame(app)
            app._tick_animating()
            self.assertFalse(app._animating, n)
            two = _frame(app)
            self.assertEqual([one.cell(x, y) for y in range(app.rows) for x in range(app.cols)],
                             [two.cell(x, y) for y in range(app.rows) for x in range(app.cols)], n)

    def test_a_live_app_animates_and_the_picture_moves(self):
        self.go_live()
        app, page = self.app, self.page
        deck = page.deck
        for n in range(4):
            deck.select(n, app)
            one = _frame(app)
            app._tick_animating()
            self.assertTrue(app._animating, n)
            self.clock[0] += 0.5
            two = _frame(app)
            a = [one.cell(x, y) for y in range(deck.y, deck.y + deck.h)
                 for x in range(deck.x, deck.x + deck.w)]
            b = [two.cell(x, y) for y in range(deck.y, deck.y + deck.h)
                 for x in range(deck.x, deck.x + deck.w)]
            self.assertNotEqual(a, b, n)

    def test_every_scene_follows_the_theme(self):
        app, page = self.app, self.page
        deck = page.deck
        for n in range(len(scene.SCENES)):
            deck.select(n, app)
            app.set_theme("syard")
            one = _frame(app)
            app.set_theme("github-light")
            two = _frame(app)
            x, y = deck.x + 1, deck.y
            pair = (color.to_rgb(DARK, one.cell(x, y)[2]), color.to_rgb(LIGHT, two.cell(x, y)[2]))
            self.assertNotEqual(pair[0], pair[1], n)


class RainTests(_Case):
    SCENE = 3

    def test_glyphs_heads_and_tails(self):
        app, page = self.app, self.page
        rain = page.deck.card()
        self.assertIsInstance(rain, scene.Rain)
        frame = _frame(app)
        pal = app.palette
        head, ground = color.to_hex(pal, "title"), color.to_hex(pal, "desktopBg")
        heads = tails = 0
        for y in range(rain.y, rain.y + rain.h):
            for x in range(rain.x, rain.x + rain.w):
                ch, fg, bg, _at = frame.cell(x, y)
                self.assertEqual(bg, ground)
                if ch != " ":
                    self.assertIn(ch, scene.Rain.GLYPHS)
                    if fg == head:
                        heads += 1
                    else:
                        tails += 1
        self.assertGreater(heads, 10)
        self.assertGreater(tails, heads * 3)

    def test_a_column_is_the_same_at_every_width(self):
        import random
        a = scene.Rain(rng=random.Random(4))
        b = scene.Rain(rng=random.Random(4))
        wide = [a.column(x) for x in range(40)]
        b.column(3)
        self.assertEqual([b.column(x) for x in range(40)], wide)
        self.assertEqual(len(wide[0]), 2)

    def test_the_glyphs_are_one_cell_wide(self):
        from console_ui.screen import display_width
        for ch in scene.Rain.GLYPHS:
            self.assertEqual(display_width(ch), 1, ch)


# --------------------------------------------------------------------------- #
class MandelTests(_Case):
    SCENE = 4

    @property
    def mandel(self):
        return self.page.mandel

    def reference(self, m):
        pw, ph, cx, cy, span, depth = m.key()
        x0, y0 = cx - pw / 2.0 * span + span / 2.0, cy - ph / 2.0 * span + span / 2.0
        return [scene.mandel_row(x0, span, y0 + y * span, pw, depth) for y in range(ph)]

    def test_a_static_app_computes_in_the_draw(self):
        m = self.mandel
        self.assertIsNone(m.worker)
        self.assertEqual(m.pending(), 0)
        self.assertEqual(m.pixels(), (m.w, m.h * 2))
        self.assertEqual(m.rows, self.reference(m))
        x0, y0, x1, y1 = m.view()
        self.assertLessEqual(x0, -2.0)                  # the whole set is in view
        self.assertGreaterEqual(x1, 0.5)
        self.assertLessEqual(y0, -1.15)
        self.assertGreaterEqual(y1, 1.15)
        self.assertAlmostEqual((x1 - x0) / m.w, (y1 - y0) / (m.h * 2))     # square pixels
        frame = _frame(self.app)
        pal = self.app.palette
        # the middle of the widget is the point -0.6 + 0i: in the set
        cx, cy = m.x + m.w // 2, m.y + m.h // 2
        self.assertEqual(frame.cell(cx, cy)[0], "▀")
        self.assertEqual(frame.cell(cx, cy - 1)[2], color.to_hex(pal, "desktopBg"))
        self.assertEqual(frame.cell(cx, cy - 1)[1], color.to_hex(pal, "desktopBg"))
        self.assertNotEqual(frame.cell(m.x, m.y)[2], color.to_hex(pal, "desktopBg"))
        self.assertIn("depth 64", frame.row(m.y + m.h - 1))
        self.assertIn("×1 ", frame.row(m.y + m.h - 1))

    def test_a_wheel_event_changes_the_view_rectangle_around_the_pointer(self):
        app, m = self.app, self.mandel
        before = m.view()
        span = m.span
        px, py = m.x + 20, m.y + 6                      # a cell left of and above the middle
        at = m.pixel_at(px, py)
        point = (before[0] + at[0] * span, before[1] + at[1] * span)
        _send(app, ("MOUSE_WHEEL_UP", px, py, None))
        after = m.view()
        self.assertNotEqual(after, before)
        self.assertAlmostEqual(m.span, span * 0.8)
        self.assertAlmostEqual((after[2] - after[0]) / (before[2] - before[0]), 0.8)
        self.assertAlmostEqual(after[0] + at[0] * m.span, point[0], places=12)
        self.assertAlmostEqual(after[1] + at[1] * m.span, point[1], places=12)
        self.assertNotAlmostEqual(m.cx, -0.6)           # not a zoom at the centre
        self.assertEqual(m.pending(), 0)                # and the new view is rendered
        self.assertEqual(m.rows, self.reference(m))
        _send(app, ("MOUSE_WHEEL_DOWN", px, py, None))
        back = m.view()
        for a, b in zip(back, before):
            self.assertAlmostEqual(a, b, places=12)
        self.assertEqual(self.page.state["view"]["span"], m.span)

    def test_the_wheel_works_without_the_focus_on_the_picture(self):
        app, m = self.app, self.mandel
        _send(app, "TAB")
        self.assertIs(app.focused(), self.page.switch)
        span = m.span
        _send(app, ("MOUSE_WHEEL_UP", m.x + 3, m.y + 3, None))
        self.assertAlmostEqual(m.span, span * 0.8)
        self.assertEqual(self.page.switch.sel, 4)

    def test_a_drag_pans(self):
        app, m = self.app, self.mandel
        x0, y0, x1, y1 = m.view()
        span = m.span
        px, py = m.x + 30, m.y + 10
        _send(app, ("MOUSE_DOWN", px, py, 0), ("MOUSE_DRAG", px + 5, py + 2, 0),
              ("MOUSE_DRAG", px + 7, py + 3, 0), ("MOUSE_UP", px + 7, py + 3, 0))
        after = m.view()
        self.assertAlmostEqual(after[0], x0 - 7 * span)
        self.assertAlmostEqual(after[1], y0 - 6 * span)     # three cells are six pixels
        self.assertAlmostEqual(after[2] - after[0], x1 - x0)
        self.assertEqual(m.span, span)
        _send(app, ("MOUSE_DRAG", px + 20, py, 0))          # no button down: nothing
        self.assertEqual(m.view(), after)

    def test_keys_zoom_pan_deepen_and_reset(self):
        app, m = self.app, self.mandel
        self.assertIs(app.focused(), self.page.deck)
        span, cx, cy = m.span, m.cx, m.cy
        pw, ph = m.pixels()
        _send(app, "+")
        self.assertAlmostEqual(m.span, span * 0.8)
        self.assertEqual((m.cx, m.cy), (cx, cy))
        _send(app, "-")
        self.assertAlmostEqual(m.span, span)
        _send(app, "RIGHT")
        self.assertAlmostEqual(m.cx, cx + (pw // 10) * m.span)
        _send(app, "LEFT", "DOWN")
        self.assertAlmostEqual(m.cx, cx)
        self.assertAlmostEqual(m.cy, cy + (ph // 10) * m.span)
        _send(app, "UP")
        self.assertEqual(self.page.deck.key(), "mandel")    # the arrows stayed here
        frame = _send(app, "]", "]")
        self.assertEqual(m.depth, 256)
        self.assertIn("depth 256", frame.row(m.y + m.h - 1))
        for _ in range(9):
            _send(app, "[")
        self.assertEqual(m.depth, 32)
        _send(app, "+", "+", "+", "HOME")
        self.assertEqual((m.cx, m.cy, m.depth), (-0.6, 0.0, 64))
        self.assertAlmostEqual(m.span, m.fit_span())
        self.assertAlmostEqual(m.magnification(), 1.0)
        _send(app, "2")                                     # a digit still changes scene
        self.assertEqual(self.page.deck.key(), "fire")

    def test_zoom_has_limits(self):
        m = self.mandel
        for _ in range(200):
            m.zoom(0.5)
        self.assertGreaterEqual(m.span, 1e-14)
        for _ in range(200):
            m.zoom(2.0)
        self.assertLessEqual(m.span, m.fit_span() * 4.0 + 1e-12)

    def test_a_shallower_depth_draws_the_old_picture_meanwhile(self):
        app, m = self.app, self.mandel
        _send(app, "]", "]")                                # 256
        with mock.patch.object(scene, "mandel_row", return_value=[-1] * m.w):
            _send(app, "[", "[")                            # 64: counts up to 256 on screen
        self.assertEqual(m.depth, 64)

    def test_a_theme_change_recolours_without_computing(self):
        app, m = self.app, self.mandel
        one = _frame(app)
        with mock.patch.object(scene, "mandel_row", side_effect=AssertionError("computed")):
            app.set_theme("github-light")
            two = _frame(app)
        x, y = m.x + 2, m.y + 2
        count = m.rows[5][2]                                # the lower pixel of that cell
        self.assertEqual(two.cell(x, y)[2], m.table(app.palette)[count])
        self.assertEqual(m.table(app.palette)[0], color.to_hex(LIGHT, scene.Mandel.STOPS[0]))
        self.assertNotEqual(one.cell(x, y)[2], two.cell(x, y)[2])

    def test_the_view_outlives_a_remount(self):
        app, m = self.app, self.mandel
        _send(app, ("MOUSE_WHEEL_UP", m.x + 10, m.y + 4, None), "]")
        want = (m.cx, m.cy, m.span, m.depth)
        app.pm.refresh()
        again = self.mandel
        self.assertIsNot(again, m)
        self.assertEqual((again.cx, again.cy, again.span, again.depth), want)

    def test_the_mouse_capture_is_put_back(self):
        app = demo.build(100, 30, static=True, registry=_registry())
        seen = []

        def earlier(a, ev):
            seen.append(ev)
            return ev

        app.mouse_capture = earlier
        app.open("scene")
        page = app.current_page()
        self.assertIsNot(app.mouse_capture, earlier)
        _frame(app)
        ev = ("MOUSE_WHEEL_UP", 5, 5, None)
        app._dispatch(ev)
        self.assertEqual(seen, [ev])                        # the one before still sees it
        self.assertEqual(page.pointer, (5, 5))
        app.pm.refresh()                                    # a remount does not stack
        app.open("glass")
        self.assertIs(app.mouse_capture, earlier)


class WorkerTests(MandelTests):
    """The explorer in a live app: rows come from a worker thread."""

    def setUp(self):
        _Case.setUp(self)
        self.gate = None
        self.go_live()

    def pump(self, worker=None):
        """Let ``worker`` (the current one) finish and hand its rows over."""
        worker = worker or self.mandel.worker
        if worker is not None:
            worker.thread.join(10)
            self.assertFalse(worker.thread.is_alive())
        self.app._run_posted()

    def slow(self):
        """Patch ``mandel_row`` so that a render waits for ``self.gate``
        after its first row."""
        real = scene.mandel_row
        gate = self.gate = threading.Event()
        calls = []

        def row(*args):
            calls.append(args)
            if len(calls) > 1:
                gate.wait(10)
            return real(*args)

        return mock.patch.object(scene, "mandel_row", side_effect=row)

    def test_rows_come_from_a_worker_and_fill_the_picture(self):
        app, m = self.app, self.mandel
        self.assertIsNone(m.worker)                         # nothing before a draw
        _frame(app)
        worker = m.worker
        self.assertIsNotNone(worker)
        self.assertEqual(worker.thread.name, "conui-worker")
        self.pump()
        self.assertEqual(m.pending(), 0)
        self.assertIsNone(m.worker)
        self.assertTrue(worker.done)
        self.assertEqual(m.rows, self.reference(m))
        frame = _frame(app)
        self.assertIsNone(m.worker)                         # a finished view starts nothing
        self.assertNotIn("%", frame.row(m.y + m.h - 1))

    def test_rows_arrive_in_batches_coarse_first(self):
        m = self.mandel
        m.w, m.h = 30, 10
        got = []
        worker = types.SimpleNamespace(cancelled=False, progress=got.append)
        self.assertTrue(m._render(worker, (-2.0, -1.0, 0.1, 30, 20), scene.row_order(20)))
        self.assertEqual([len(b) for b in got], [4, 4, 4, 4, 4])
        self.assertEqual([y for b in got for y, _row in b], scene.row_order(20))
        self.assertEqual(got[0][0][1], scene.mandel_row(-2.0, 0.1, -1.0, 30, 20))

    def test_a_rough_picture_is_there_after_the_first_pass(self):
        app, m = self.app, self.mandel
        with self.slow():
            _frame(app)
            worker = m.worker
            self.app._run_posted()
            self.assertEqual(m.pending(), len(m.fresh))     # nothing handed over yet
            frame = _frame(app)
            self.assertIn(" 0 %", frame.row(m.y + m.h - 1))
            self.gate.set()
            self.pump(worker)
        self.assertEqual(m.pending(), 0)

    def test_a_row_shows_the_one_above_until_its_turn(self):
        m = self.mandel
        m.w, m.h = 8, 8
        m.gen, m.rows, m.fresh = 3, [None] * 16, [False] * 16
        m._take(3, [(0, [1] * 8), (8, [2] * 8)])
        self.assertEqual([r[0] for r in m.rows], [1] * 8 + [2] * 8)
        self.assertEqual(m.pending(), 14)
        m._take(3, [(4, [5] * 8)])
        self.assertEqual([r[0] for r in m.rows], [1] * 4 + [5] * 4 + [2] * 8)
        m._take(2, [(1, [9] * 8)])                          # a late batch of an old render
        self.assertEqual(m.rows[1][0], 1)

    def test_a_new_view_cancels_the_render_before_it(self):
        app, m = self.app, self.mandel
        with self.slow():
            _frame(app)
            first = m.worker
            m.zoom(0.5, (10.0, 10.0))
            _frame(app)
            second = m.worker
            self.assertIsNot(second, first)
            self.assertTrue(first.cancelled)
            self.assertFalse(second.cancelled)
            self.gate.set()
            self.pump(first)
            self.pump(second)
        self.assertEqual(m.pending(), 0)
        self.assertEqual(m.rows, self.reference(m))         # nothing of the old view is left
        self.assertIsNone(m.worker)

    def test_the_old_picture_is_stretched_to_the_new_view(self):
        app, m = self.app, self.mandel
        _frame(app)
        self.pump()
        old = [list(r) for r in m.rows]
        pw, ph = m.pixels()
        with self.slow():
            m.zoom(0.5)                                     # in, at the centre
            _frame(app)
            worker = m.worker
            # pixel (x, y) now shows what was half way between it and the middle
            for x, y in ((0, 0), (pw - 1, ph - 1), (pw // 2 + 6, ph // 2 - 4)):
                ox = int((pw / 2.0 + (x + 0.5 - pw / 2.0) * 0.5) // 1)
                oy = int((ph / 2.0 + (y + 0.5 - ph / 2.0) * 0.5) // 1)
                self.assertEqual(m.rows[y][x], old[oy][ox], (x, y))
            m.zoom(8.0)                                     # far out: the rim is unknown
            _frame(app)
            self.assertEqual(m.rows[0][0], -1)
            self.assertNotEqual(m.rows[ph // 2][pw // 2], -1)
            frame = _frame(app)
            self.assertEqual(frame.cell(m.x, m.y)[2], color.to_hex(app.palette, "winBg"))
            self.gate.set()
            self.pump(worker)
            self.pump()

    def test_leaving_the_page_leaves_no_worker_running(self):
        app, m = self.app, self.mandel
        before = set(threading.enumerate())
        # the page opened next would start a worker of its own, for its GIF
        with self.slow(), mock.patch.dict("demo.kit.assets._gif", {"worker": object()}):
            _frame(app)
            worker = m.worker
            self.assertTrue(worker.thread.is_alive())
            app.open("glass")
            self.assertTrue(worker.cancelled)
            self.assertIsNone(m.worker)
            self.gate.set()
            worker.thread.join(10)
            self.assertFalse(worker.thread.is_alive())
            app._run_posted()                               # the rows it had ready
            _frame(app)
            self.assertEqual(set(threading.enumerate()) - before, set())
        self.assertIsNone(m.worker)
        self.assertGreater(m.pending(), 0)                  # the render did not finish

    def test_another_scene_stops_the_worker_and_coming_back_goes_on(self):
        app, m = self.app, self.mandel
        with self.slow():
            _frame(app)
            worker = m.worker
            _send(app, "1")
            self.assertTrue(worker.cancelled)
            self.assertIsNone(m.worker)
            self.gate.set()
            worker.thread.join(10)
        self.assertFalse(worker.thread.is_alive())
        app._run_posted()
        self.assertGreater(m.pending(), 0)
        _send(app, "5")                                     # back: the rest is computed
        self.assertIsNotNone(m.worker)
        self.pump()
        self.assertEqual(m.pending(), 0)
        self.assertEqual(m.rows, self.reference(m))

    # In a live app these wait for the worker where the static ones do not.
    def test_a_static_app_computes_in_the_draw(self):
        app, m = self.app, self.mandel
        self.app.static = True
        app.pm.refresh()
        _frame(app)
        self.assertIsNone(self.mandel.worker)
        self.assertEqual(self.mandel.pending(), 0)

    def test_a_wheel_event_changes_the_view_rectangle_around_the_pointer(self):
        app, m = self.app, self.mandel
        _frame(app)
        before = m.view()
        first = m.worker
        _send(app, ("MOUSE_WHEEL_UP", m.x + 20, m.y + 6, None))
        self.assertNotEqual(m.view(), before)
        self.assertAlmostEqual((m.view()[2] - m.view()[0]) / (before[2] - before[0]), 0.8)
        self.assertTrue(first.cancelled)
        self.pump(first)
        self.pump()
        self.assertEqual(m.rows, self.reference(m))

    test_a_shallower_depth_draws_the_old_picture_meanwhile = None
    test_a_theme_change_recolours_without_computing = None
    test_the_mouse_capture_is_put_back = None
    test_keys_zoom_pan_deepen_and_reset = None
    test_a_drag_pans = None
    test_the_wheel_works_without_the_focus_on_the_picture = None
    test_the_view_outlives_a_remount = None
    test_zoom_has_limits = None


if __name__ == "__main__":
    unittest.main()
