"""
Tests for the demo kit (demo/kit): simulated data, colour helpers, AppView
(a live App inside a widget), Shader, BigText and the small shared widgets
and helpers (focus, the wheel roots, Line). The sample pictures
(demo/kit/assets.py) have tests/test_demo_assets.py.

Headless: frames come from console_ui.testing.Harness, nothing reaches a
terminal. The last class pins the private library names the demo leans on.
"""
import contextlib
import io
import os
import re
import sys
import threading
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
from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import SHADE_MARK, SHADOW_KEEP, Screen, hex_to_rgb, resolve_color  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui import markup  # noqa: E402
from console_ui.themes import THEMES, contrast  # noqa: E402
from console_ui.transport import PipeTransport, TtyTransport  # noqa: E402
from console_ui.widgets import Button, Label, Panel, Select, TextInput, Widget  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402
from demo import kit  # noqa: E402
from demo.kit import bigtext, color, sim  # noqa: E402
from demo.kit.appview import AppView, ViewTransport  # noqa: E402
from demo.kit.bigtext import FONT, ROWS, BigText, measure, render  # noqa: E402
from demo.kit.shader import EFFECTS, Effect, Plasma, Shader, make_effect  # noqa: E402
from demo.kit.widgets import Line, WheelFlex, WheelGrid, fitted, focus, wheel_to  # noqa: E402

INNER_THEME = "dracula"
OUTER_THEME = "syard"


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _bare(cols, rows, theme=OUTER_THEME):
    """An App without chrome rows: the whole screen is the page."""
    app = App(cols=cols, rows=rows, theme=theme)
    app.chrome = "none"
    return app


def _inner(cols, rows, theme=INNER_THEME):
    """The inner app of most tests: a label, two buttons, a dropdown."""
    app = App(cols=cols, rows=rows, theme=theme)
    app.pressed = []
    app.add(Label(2, 2, "inner label"))
    app.add(Button(2, 4, "One", on_activate=lambda a: a.pressed.append("one")))
    app.add(Button(12, 4, "Two", on_activate=lambda a: a.pressed.append("two")))
    app.add(Select(2, 6, ["alpha", "beta", "gamma"], w=16))
    return app


class Fill(Widget):
    """Paints its rect with one glyph and two colours."""

    def __init__(self, x, y, w, h, ch, fg, bg):
        super().__init__(x, y, w, h, focusable=False)
        self.ch, self.fg, self.bg = ch, fg, bg

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, self.ch, self.fg, self.bg, 0)


# --------------------------------------------------------------------------- #
class ColorTests(_Base):
    def test_mix_endpoints_and_midpoint(self):
        self.assertEqual(color.mix("#000000", "#646464", 0.0), "#000000")
        self.assertEqual(color.mix("#000000", "#646464", 1.0), "#646464")
        self.assertEqual(color.mix("#000000", "#646464", 0.5), "#323232")
        self.assertEqual(color.mix("#102030", "#304050", 0.5), "#203040")
        self.assertEqual(color.mix("#ff0000", "#0000ff", 0.25), "#bf0040")

    def test_mix_clamps_and_keeps_the_kind(self):
        self.assertEqual(color.mix("#000000", "#ffffff", -3), "#000000")
        self.assertEqual(color.mix("#000000", "#ffffff", 7), "#ffffff")
        self.assertEqual(color.mix((0, 0, 0), (100, 200, 50), 0.5), (50, 100, 25))
        self.assertEqual(color.mix((0, 0, 0), "#646464", 1.0), (100, 100, 100))
        self.assertEqual(color.mix("#000", "#fff", 1), "#ffffff")       # shorthand

    def test_rgb_and_hex_of(self):
        self.assertEqual(color.rgb("#0a141e"), (10, 20, 30))
        self.assertEqual(color.rgb((10, 20, 30)), (10, 20, 30))
        self.assertEqual(color.hex_of((10, 20, 30)), "#0a141e")
        self.assertEqual(color.hex_of("#ABCDEF"), "#abcdef")
        self.assertEqual(color.hex_of((300, -4, 12.6)), "#ff000d")      # clamped, rounded
        for bad in ("accent", "#12", None, (1, 2)):
            with self.assertRaises(ValueError):
                color.rgb(bad)

    def test_gradient(self):
        g = color.gradient(["#000000", "#646464"], 5)
        self.assertEqual(g, ["#000000", "#191919", "#323232", "#4b4b4b", "#646464"])
        three = color.gradient(["#ff0000", "#00ff00", "#0000ff"], 5)
        self.assertEqual((three[0], three[2], three[4]), ("#ff0000", "#00ff00", "#0000ff"))
        self.assertEqual(color.gradient([(0, 0, 0), (10, 10, 10)], 2), [(0, 0, 0), (10, 10, 10)])
        self.assertEqual(color.gradient(["#123456"], 3), ["#123456"] * 3)
        self.assertEqual(color.gradient(["#000000", "#ffffff"], 1), ["#000000"])
        self.assertEqual(color.gradient(["#000000", "#ffffff"], 0), [])
        self.assertEqual(color.gradient([], 4), [])

    def test_gradient_through_roles(self):
        pal = THEMES[INNER_THEME]
        g = color.gradient(["accent", "#000000", "info"], 9, pal)
        self.assertEqual(len(g), 9)
        self.assertEqual(g[0], color.hex_of(pal["accent"]))
        self.assertEqual(g[4], "#000000")
        self.assertEqual(g[8], color.hex_of(pal["info"]))

    def test_to_hex_of_a_role_is_the_palette_value(self):
        for key in (INNER_THEME, OUTER_THEME):
            pal = THEMES[key]
            for role in ("accent", "winBg", "text", "desktopBg", "danger"):
                self.assertEqual(color.to_hex(pal, role), color.hex_of(pal[role]), (key, role))
                self.assertEqual(color.to_rgb(pal, role), hex_to_rgb(pal[role]))

    def test_readable_leaves_what_reads_and_moves_what_does_not(self):
        pal = THEMES[OUTER_THEME]
        text = color.to_hex(pal, "text")
        self.assertEqual(color.readable(pal, "text"), text)             # reads: as it is
        ground = color.to_hex(pal, "winBg")
        self.assertLess(contrast(ground, ground), 1.01)
        moved = color.readable(pal, "winBg")                            # the ground on itself
        self.assertNotEqual(moved, ground)
        self.assertGreaterEqual(contrast(moved, ground), 3.0)
        # a string is one ground; a higher bar moves it further
        self.assertEqual(color.readable(pal, "winBg", "winBg"), moved)
        more = color.readable(pal, "winBg", least=6.0)
        self.assertGreaterEqual(contrast(more, ground), min(6.0, contrast(text, ground)))
        self.assertGreaterEqual(contrast(more, ground), contrast(moved, ground))

    def test_readable_holds_on_every_ground_in_every_theme(self):
        grounds = ("winBg", "winBg2")
        for name, theme in THEMES.items():
            pal = theme
            reach = min(contrast(color.to_hex(pal, "text"), color.to_hex(pal, g))
                        for g in grounds)
            for role in ("accent", "success", "warning", "danger", "winBg", "winBg2"):
                with self.subTest(theme=name, role=role):
                    got = color.readable(pal, role, grounds)
                    self.assertRegex(got, r"^#[0-9a-f]{6}$")
                    for g in grounds:
                        # as far as the theme's own text colour gets, at least
                        self.assertGreaterEqual(contrast(got, color.to_hex(pal, g)) + 0.01,
                                                min(3.0, reach))

    def test_to_hex_follows_the_library_for_the_odd_cases(self):
        pal = THEMES[INNER_THEME]
        self.assertEqual(color.to_hex(pal, "#0A141E"), "#0a141e")       # a literal
        shaded = color.to_rgb(pal, SHADE_MARK + "accent")               # under a shadow
        self.assertEqual(shaded, tuple(int(c * SHADOW_KEEP) for c in hex_to_rgb(pal["accent"])))
        self.assertEqual(shaded, resolve_color(pal, SHADE_MARK + "accent"))
        self.assertEqual(color.to_hex(pal, SHADE_MARK + "#646464"),
                         color.hex_of(tuple(int(100 * SHADOW_KEEP) for _ in range(3))))
        for nothing in (None, "noSuchRole", "bg", 7):                   # black, never an error
            self.assertEqual(color.to_hex(pal, nothing), "#000000")
            self.assertEqual(color.to_rgb(pal, nothing), resolve_color(pal, nothing))
        self.assertEqual(color.to_rgb(pal, (1, 2, 3)), (1, 2, 3))       # RGB passes through


# --------------------------------------------------------------------------- #
class SimTests(_Base):
    @staticmethod
    def _snapshot(s):
        """Something from every generator, as plain data."""
        walk = s.walk("cpu", n=30)
        walk.step(5)
        wave = s.wave("load", noise=0.05)
        logs = s.logs("tail")
        procs = s.processes("top", n=12)
        procs.step()
        procs.step()
        jobs = s.jobs("backup", n=6)
        jobs.step()
        market = s.market("ticker", n=5, history=20)
        market.step()
        return {
            "walk": list(walk.values),
            "wave": wave.series(8, 0.5) + [wave.at()],
            "logs": [tuple(line) for line in logs.take(40)],
            "procs": [tuple(p) for p in procs.rows],
            "jobs": [tuple(j) for j in jobs.rows],
            "market": [tuple(q) for q in market.rows],
        }

    def test_same_seed_and_clock_give_equal_output(self):
        a = self._snapshot(sim.Sim(seed=7, clock=lambda: 12.5))
        b = self._snapshot(sim.Sim(seed=7, clock=lambda: 12.5))
        self.assertEqual(a, b)

    def test_a_log_feed_goes_on_from_a_snapshot(self):
        feed = sim.Sim(seed=7, clock=lambda: 0.0).logs("x")
        feed.take(40)
        mark = feed.snapshot()
        want = [tuple(line) for line in feed.take(25)]
        other = sim.Sim(seed=7, clock=lambda: 0.0).logs("x")       # same seed, same name
        other.restore(mark)
        self.assertEqual([tuple(line) for line in other.take(25)], want)
        self.assertEqual(other.snapshot(), feed.snapshot())
        self.assertEqual(mark[0], 40)                               # plain data: lines so far

    def test_another_seed_differs(self):
        a = self._snapshot(sim.Sim(seed=7, clock=lambda: 12.5))
        b = self._snapshot(sim.Sim(seed=8, clock=lambda: 12.5))
        for part in a:
            self.assertNotEqual(a[part], b[part], part)

    def test_another_time_moves_the_wave_only(self):
        a = sim.Sim(seed=7, clock=lambda: 0.0)
        b = sim.Sim(seed=7, clock=lambda: 3.0)
        self.assertNotEqual(a.wave("w").at(), b.wave("w").at())
        self.assertEqual(a.walk("w").values, b.walk("w").values)
        self.assertEqual(a.wave("w").at(3.0), b.wave("w").at())

    def test_generators_do_not_depend_on_each_other(self):
        one = sim.Sim(seed=3, clock=lambda: 0.0)
        logs_first = [tuple(x) for x in one.logs("a").take(5)]
        two = sim.Sim(seed=3, clock=lambda: 0.0)
        two.walk("x").step(100)
        two.market("m").step()
        self.assertEqual([tuple(x) for x in two.logs("a").take(5)], logs_first)
        self.assertNotEqual([tuple(x) for x in two.logs("b").take(5)], logs_first)

    def test_for_app_uses_the_app_clock(self):
        app = demo.build(100, 30, static=True)
        s = sim.for_app(app)
        self.assertIs(sim.for_app(app), s)                  # one Sim per app
        self.assertIs(kit.for_app(app), s)
        self.assertIs(s.clock, app.clock)
        self.assertEqual(s.now(), 0.0)
        self.assertEqual(s.seed, sim.SEED)
        other = demo.build(100, 30, static=True)
        self.assertIsNot(sim.for_app(other), s)
        self.assertEqual(self._snapshot(sim.for_app(other)), self._snapshot(s))
        live = demo.build(100, 30)
        self.assertGreater(sim.for_app(live).now(), 0.0)
        self.assertEqual(sim.for_app(app, seed=99).seed, 99)
        self.assertIsNot(sim.for_app(app, seed=99), s)
        plain = App(cols=20, rows=5)                        # an app without a clock
        self.assertGreater(sim.for_app(plain).now(), 0.0)

    def test_walk_stays_in_range_and_keeps_its_length(self):
        walk = sim.Sim(seed=1).walk("w", n=20, start=5.0, step=40.0, lo=0.0, hi=10.0)
        self.assertEqual(len(walk.values), 20)
        last = walk.step(500)
        self.assertEqual(len(walk.values), 20)
        self.assertEqual(last, walk.value)
        self.assertTrue(all(0.0 <= v <= 10.0 for v in walk.values))
        self.assertGreater(len(set(walk.values)), 5)

    def test_wave_is_a_function_of_time(self):
        wave = sim.Sim(seed=1, clock=lambda: 4.0).wave("w", lo=-1.0, hi=1.0)
        self.assertEqual(wave.at(), wave.at(4.0))
        self.assertEqual(wave.at(1.25), wave.at(1.25))
        series = wave.series(50, 0.3)
        self.assertEqual(len(series), 50)
        self.assertEqual(series[-1], wave.at())
        self.assertTrue(all(-1.0 <= v <= 1.0 for v in series))
        self.assertGreater(max(series) - min(series), 0.2)

    def test_log_lines_look_like_logs(self):
        lines = sim.Sim(seed=5).logs("tail").take(300)
        self.assertEqual([x.seq for x in lines], list(range(1, 301)))
        self.assertEqual({x.level for x in lines}, set(sim.LEVELS))
        self.assertEqual(set(sim.LEVEL_ROLES), set(sim.LEVELS))
        times = [x.time for x in lines]
        self.assertEqual(times, sorted(times))
        for x in lines:
            self.assertRegex(x.stamp, r"\A\d\d:\d\d:\d\d\.\d\d\d\Z")
            self.assertTrue(x.source and x.text)
            self.assertNotIn("{", x.text)                   # every field filled in
        self.assertGreater(sum(x.level == "INFO" for x in lines),
                           sum(x.level == "ERROR" for x in lines))
        fixed = sim.Sim(seed=5).logs("tail")
        self.assertEqual([fixed.next(dt=2.0).stamp for _ in range(3)],
                         ["09:00:02.000", "09:00:04.000", "09:00:06.000"])

    def test_processes_jobs_and_market_rows(self):
        s = sim.Sim(seed=2)
        procs = s.processes("p", n=40)
        rows = procs.rows
        self.assertEqual(len(rows), 40)
        self.assertEqual(len({p.pid for p in rows}), 40)
        self.assertEqual(len({p.name for p in rows}), 40)
        self.assertTrue(all(0.0 <= p.cpu <= 100.0 and p.mem > 0 for p in rows))
        self.assertNotEqual([p.cpu for p in procs.step()], [p.cpu for p in rows])
        self.assertTrue(procs.kill(rows[3].pid))
        self.assertFalse(procs.kill(rows[3].pid))
        self.assertEqual(len(procs.rows), 39)
        self.assertGreater(procs.cpu_total(), 0)
        self.assertGreater(procs.mem_total(), 0)

        jobs = s.jobs("j", n=8)
        self.assertEqual(len(jobs.rows), 8)
        self.assertTrue(all(j.status in sim.JOB_ROLES for j in jobs.rows))
        self.assertTrue(any(j.status == "running" for j in jobs.rows))
        for _ in range(400):
            jobs.step()
        self.assertTrue(all(0.0 <= j.progress <= 100.0 for j in jobs.rows))
        self.assertFalse(any(j.status == "queued" for j in jobs.rows))
        self.assertTrue(jobs.start(jobs.rows[0].id))
        self.assertEqual((jobs.rows[0].status, jobs.rows[0].progress), ("running", 0.0))
        self.assertFalse(jobs.start("JOB-999"))

        market = s.market("m", n=20, history=15)
        quotes = market.rows
        self.assertEqual(len(quotes), 20)
        self.assertEqual(len({q.symbol for q in quotes}), 20)
        for q in quotes:
            self.assertEqual(len(q.history), 15)
            self.assertEqual(q.price, q.history[-1])
            self.assertEqual(q.change, round(q.history[-1] - q.history[0], 2))
            self.assertGreater(q.price, 0)
        self.assertNotEqual([q.price for q in market.step()], [q.price for q in quotes])
        self.assertEqual(len(market.rows[0].history), 15)

    def test_pulse_counts_whole_periods(self):
        now = [10.0]
        pulse = sim.Sim(clock=lambda: now[0]).pulse(0.5)
        self.assertEqual(pulse.due(), 0)
        now[0] = 10.4
        self.assertEqual(pulse.due(), 0)
        now[0] = 11.6
        self.assertEqual(pulse.due(), 3)                    # 10.5, 11.0, 11.5
        self.assertEqual(pulse.due(), 0)
        now[0] = 1000.0
        self.assertEqual(pulse.due(), pulse.limit)          # no hour of catching up
        frozen = sim.Sim(clock=lambda: 0.0).pulse(0.1)
        self.assertEqual([frozen.due() for _ in range(5)], [0] * 5)


# --------------------------------------------------------------------------- #
class AppViewTests(_Base):
    def _outer(self, mode="cells", **kw):
        outer = App(cols=80, rows=24, theme=OUTER_THEME)
        view = outer.add(AppView(10, 2, 50, 16, make=_inner, mode=mode, **kw))
        return outer, view

    # ---- cells ---------------------------------------------------------------
    def test_cells_mode_shows_the_inner_label(self):
        outer, view = self._outer()
        self.assertIsNone(view.inner)                       # built on the first draw
        frame = _frame(outer)
        self.assertEqual(frame.find("inner label"), (10 + 2, 2 + 2))
        self.assertEqual((view.inner.cols, view.inner.rows), (50, 16))
        self.assertTrue(view.focusable)
        self.assertIs(outer.focused(), view)

    def test_cells_are_the_inner_cells_in_the_inner_theme(self):
        outer, view = self._outer()
        view.set_app(_inner(50, 16))
        view.inner.add(Panel(26, 8, 14, 5, "Box"))          # casts an alpha shadow
        frame = _frame(outer)
        inner_frame = _frame(view.inner)
        pal = THEMES[INNER_THEME]
        self.assertIs(view.inner.palette, pal)
        self.assertTrue(any(str(r).startswith(SHADE_MARK) for r in inner_frame.bg))
        for y in range(16):
            for x in range(50):
                ch, fg, bg, at = inner_frame.cell(x, y)
                want = (ch, color.to_hex(pal, fg), color.to_hex(pal, bg), at)
                self.assertEqual(frame.cell(10 + x, 2 + y), want, (x, y))
        # the label: the inner theme's colour, not the outer theme's
        x, y = frame.find("inner label")
        self.assertEqual(frame.cell(x, y)[1], color.to_hex(pal, "label"))
        self.assertNotEqual(color.to_hex(pal, "label"), color.to_hex(outer.palette, "label"))
        # and outside the view the outer app is untouched
        plain = _frame(App(cols=80, rows=24, theme=OUTER_THEME))
        for x, y in ((9, 2), (60, 2), (10, 1), (10, 18), (0, 0), (79, 23)):
            self.assertEqual(frame.cell(x, y)[:3], plain.cell(x, y)[:3], (x, y))

    def test_theme_argument_and_set_theme(self):
        outer, view = self._outer(theme="monokai")
        frame = _frame(outer)
        self.assertEqual(view.inner.theme_key, "monokai")
        x, y = frame.find("inner label")
        self.assertEqual(frame.cell(x, y)[1], color.to_hex(THEMES["monokai"], "label"))
        view.set_theme("cobalt")
        frame = _frame(outer)
        self.assertEqual(frame.cell(x, y)[1], color.to_hex(THEMES["cobalt"], "label"))

    def test_a_palette_changed_in_place_is_noticed(self):
        outer, view = self._outer()
        _frame(outer)
        view.inner.palette = dict(view.inner.palette)       # the inner app's own copy
        frame = _frame(outer)
        x, y = frame.find("inner label")
        view.inner.palette["label"] = "#010203"
        self.assertEqual(_frame(outer).cell(x, y)[1], "#010203")

    def test_wide_glyphs_survive_the_copy(self):
        def make(cols, rows):
            app = App(cols=cols, rows=rows)
            app.add(Label(1, 1, "a\u4e2d\u6587b"))
            return app

        outer = _bare(30, 6)
        outer.add(AppView(3, 0, 20, 4, make=make))
        frame = _frame(outer)
        self.assertEqual([frame.cell(3 + 1 + i, 1)[0] for i in range(6)],
                         ["a", "\u4e2d", "", "\u6587", "", "b"])
        cut = _bare(30, 6)
        cut.add(AppView(3, 0, 3, 4, make=make))             # ends in the middle of a glyph
        self.assertEqual([_frame(cut).cell(3 + i, 1)[0] for i in range(4)], [" ", "a", " ", " "])

    # ---- keys ----------------------------------------------------------------
    def test_a_key_moves_the_inner_focus(self):
        outer, view = self._outer()
        Harness(outer, size=(80, 24)).run([["DOWN"]])
        self.assertEqual(view.inner.focus_idx, 1)
        self.assertIs(outer.focused(), view)                # the outer focus stayed
        self.assertTrue(view.on_key("DOWN", outer))         # and called directly
        self.assertEqual(view.inner.focus_idx, 2)
        self.assertTrue(view.on_key("UP", outer))
        self.assertEqual(view.inner.focus_idx, 1)

    def test_a_key_activates_the_inner_widget(self):
        outer, view = self._outer()
        Harness(outer, size=(80, 24)).run([["DOWN"], ["ENTER"]])
        self.assertEqual(view.inner.pressed, ["two"])

    def test_tab_and_the_leave_key_leave_the_view(self):
        outer, view = self._outer()
        button = outer.add(Button(2, 20, "Outer"))
        self.assertIs(outer.focused(), view)
        Harness(outer, size=(80, 24)).run([["TAB"]])
        self.assertIs(outer.focused(), button)
        self.assertEqual(view.inner.focus_idx, 0)           # Tab never reached the inner app
        Harness(outer, size=(80, 24)).run([["TAB"]])
        self.assertIs(outer.focused(), view)
        self.assertEqual(view.leave_key, "CTRL_G")
        Harness(outer, size=(80, 24)).run([["CTRL_G"]])
        self.assertIs(outer.focused(), button)
        self.assertEqual(view.inner.focus_idx, 0)

    def test_capture_key_takes_every_key_inside(self):
        outer, view = self._outer()
        button = outer.add(Button(2, 20, "Outer"))
        outer.key_capture = lambda app, key: view.capture_key(app, key)
        Harness(outer, size=(80, 24)).run([["TAB"], ["TAB"]])
        self.assertIs(outer.focused(), view)                # Tab went inside
        self.assertEqual(view.inner.focus_idx, 2)
        self.assertEqual(view.capture_key(outer, "CTRL_Q"), "CTRL_Q")   # still quits the outer app
        Harness(outer, size=(80, 24)).run([["CTRL_G"]])
        self.assertIs(outer.focused(), button)
        self.assertEqual(view.capture_key(outer, "TAB"), "TAB")         # not focused: not taken
        self.assertEqual(view.inner.focus_idx, 2)

    def test_thumb_mode_takes_no_input(self):
        outer, view = self._outer(mode="thumb")
        _frame(outer)
        self.assertFalse(view.focusable)
        self.assertFalse(view.on_key("DOWN", outer))
        view.on_click(outer, 3, 2, 0)
        self.assertFalse(view.on_wheel(1, outer))
        self.assertEqual(view.capture_key(outer, "DOWN"), "DOWN")
        self.assertEqual(view.inner.focus_idx, 0)
        self.assertEqual(view.inner.pressed, [])

    # ---- mouse ---------------------------------------------------------------
    def test_a_click_reaches_the_inner_widget_under_it(self):
        outer, view = self._outer()
        Harness(outer, size=(80, 24)).run([
            [("MOUSE_DOWN", 10 + 13, 2 + 4, 0)], [("MOUSE_UP", 10 + 13, 2 + 4, 0)]])
        self.assertEqual(view.inner.pressed, ["two"])
        self.assertIs(view.inner.focused(), view.inner.focus_list[1])
        self.assertEqual(view.to_inner(10 + 13, 2 + 4), (13, 4))

    def test_a_double_click_is_what_it_is_without_the_view(self):
        script = [("MOUSE_DOWN", 13, 4, 0), ("MOUSE_UP", 13, 4, 0),
                  ("MOUSE_DOWN", 13, 4, 0), ("MOUSE_UP", 13, 4, 0)]
        alone = _inner(50, 16)
        Harness(alone, size=(50, 16)).run([script])
        outer, view = self._outer()
        Harness(outer, size=(80, 24)).run([[(k, 10 + x, 2 + y, b) for k, x, y, b in script]])
        self.assertEqual(view.inner.pressed, alone.pressed)
        self.assertGreaterEqual(len(alone.pressed), 2)
        # a real Enter afterwards is not swallowed
        before = len(view.inner.pressed)
        Harness(outer, size=(80, 24)).run([["ENTER"]])
        self.assertEqual(len(view.inner.pressed), before + 1)

    def test_wheel_drag_and_paste_are_forwarded(self):
        seen = []

        class Probe(Widget):
            def on_click(self, app, lx, ly, btn=0):
                seen.append(("click", lx, ly, btn))

            def on_drag(self, app, lx, ly):
                seen.append(("drag", lx, ly))

            def on_release(self, app, lx, ly):
                seen.append(("release", lx, ly))

            def on_wheel(self, d, app):
                seen.append(("wheel", d))
                return True

            def on_paste(self, text, app):
                seen.append(("paste", text))
                return True

        def make(cols, rows):
            app = App(cols=cols, rows=rows)
            app.add(Probe(4, 3, 20, 6))
            return app

        outer = App(cols=80, rows=24)
        outer.add(AppView(10, 2, 50, 16, make=make))
        ox, oy = 10 + 4, 2 + 3
        Harness(outer, size=(80, 24)).run([
            [("MOUSE_WHEEL_DOWN", ox + 1, oy + 1, None)],   # before any click: the focused widget
            [("MOUSE_DOWN", ox + 2, oy + 1, 0)],
            [("MOUSE_DRAG", ox + 30, oy + 5, 0)],
            [("MOUSE_UP", ox + 30, oy + 5, 0)],
            [("MOUSE_DOWN", ox + 5, oy + 2, 2)],
            [("MOUSE_UP", ox + 5, oy + 2, 2)],
            [("MOUSE_WHEEL_UP", ox + 5, oy + 2, None)],
            [("PASTE", "pasted")]])
        self.assertEqual(seen, [
            ("wheel", 1), ("click", 2, 1, 0), ("drag", 30, 5), ("release", 30, 5),
            ("click", 5, 2, 2), ("release", 5, 2), ("wheel", -1), ("paste", "pasted")])

    # ---- thumbnails ----------------------------------------------------------
    def test_thumb_is_half_the_columns_and_half_the_rows(self):
        outer = App(cols=80, rows=24, theme=OUTER_THEME)
        view = outer.add(AppView(10, 2, 30, 8, make=_inner, mode="thumb"))
        frame = _frame(outer)
        self.assertEqual((view.inner.cols, view.inner.rows), (60, 16))
        self.assertEqual(view.inner_size(), (60, 16))
        plain = _frame(App(cols=80, rows=24, theme=OUTER_THEME))
        hexes = re.compile(r"#[0-9a-f]{6}\Z")
        for y in range(24):
            for x in range(80):
                ch, fg, bg, _at = frame.cell(x, y)
                if 10 <= x < 40 and 2 <= y < 10:
                    self.assertIn(ch, (" ", "\u2580"), (x, y))
                    self.assertRegex(bg, hexes)
                    self.assertRegex(fg, hexes)
                else:
                    self.assertEqual((ch, fg, bg), plain.cell(x, y)[:3], (x, y))
        self.assertIsNone(frame.find("inner label"))        # no text in a thumbnail
        self.assertEqual(view.to_inner(10 + 3, 2 + 1), (6, 2))

    def test_thumb_colours_come_from_the_inner_cells(self):
        def make(cols, rows):
            app = _bare(cols, rows, INNER_THEME)
            app.add(Fill(0, 0, cols, 1, "\u2588", "#ff0000", "#00ff00"))    # full block: fg
            app.add(Fill(0, 1, cols, 1, " ", "#ff0000", "#0000ff"))         # blank: bg
            app.add(Fill(0, 2, cols, 2, "\u2580", "#c80000", "#000064"))    # half block: both
            app.add(Fill(0, 4, 1, 2, " ", "text", "accent"))                # a role ...
            app.add(Fill(1, 4, 1, 2, " ", "text", "#000000"))               # ... beside black
            app.add(Fill(0, 6, cols, 2, "x", "#646464", "#000000"))         # text
            return app

        outer = _bare(20, 6)
        outer.add(AppView(0, 0, 8, 4, make=make, mode="thumb"))
        outer.add(AppView(10, 0, 8, 4, make=make, mode="thumb", ink=0.0))
        frame = _frame(outer)
        self.assertEqual(frame.cell(3, 0)[:3], ("\u2580", "#ff0000", "#0000ff"))
        self.assertEqual(frame.cell(3, 1)[:3], (" ", "#640032", "#640032"))
        accent = hex_to_rgb(THEMES[INNER_THEME]["accent"])
        self.assertEqual(frame.cell(0, 2)[2], color.hex_of(tuple(c // 2 for c in accent)))
        self.assertEqual(frame.cell(3, 3)[2], "#1e1e1e")    # ink 0.3 of #646464 on black
        self.assertEqual(frame.cell(13, 3)[2], "#000000")   # ink 0: backgrounds only
        self.assertEqual(frame.cell(13, 0)[:3], ("\u2580", "#ff0000", "#0000ff"))

    def test_live_false_composes_once_until_refresh(self):
        outer = App(cols=80, rows=24)
        view = outer.add(AppView(10, 2, 50, 16, make=_inner, live=False))
        self.assertIsNotNone(_frame(outer).find("inner label"))
        view.inner.widgets[0].text_ = "other label"
        self.assertIsNotNone(_frame(outer).find("inner label"))
        self.assertIsNone(_frame(outer).find("other label"))
        view.refresh()
        self.assertEqual(_frame(outer).find("other label"), (12, 4))
        view.x, view.y = 20, 4                              # moving it replays the same cells
        self.assertEqual(_frame(outer).find("other label"), (22, 6))
        self.assertFalse(view.animating)

    # ---- sizes ---------------------------------------------------------------
    def test_composes_at_any_size_down_to_1x1(self):
        made = []

        def make(cols, rows):
            made.append((cols, rows))
            self.assertGreaterEqual(min(cols, rows), 1)
            return _inner(cols, rows)

        for size in ((1, 1), (2, 1), (1, 2), (3, 2), (9, 4), (40, 12), (140, 40)):
            for mode in ("cells", "thumb"):
                with self.subTest(size=size, mode=mode):
                    outer = _bare(*size)
                    outer.add(AppView(0, 0, size[0], size[1], make=make, mode=mode))
                    frame = _frame(outer)
                    self.assertEqual((frame.cols, frame.rows), size)
        self.assertIn((1, 1), made)
        self.assertIn((2, 2), made)                         # the 1x1 thumbnail
        self.assertIn((280, 80), made)

    def test_degenerate_rects_draw_nothing(self):
        for rect in ((0, 0, 0, 0), (2, 2, 0, 5), (2, 2, 5, 0), (2, 2, -3, -3),
                     (-40, -40, 10, 10), (500, 500, 10, 10)):
            with self.subTest(rect=rect):
                made = []
                outer = _bare(20, 8)
                view = outer.add(AppView(*rect, make=lambda c, r: made.append((c, r)) or _inner(c, r)))
                frame = _frame(outer)
                self.assertEqual(frame.text(), _frame(_bare(20, 8)).text())
                self.assertEqual(made, [])                  # nothing to show: nothing built
                self.assertFalse(view.animating)
                if rect[2] < 1 or rect[3] < 1:              # no area: no inner app at all
                    self.assertFalse(view.tick())
                    self.assertFalse(view.send("DOWN"))
                    self.assertEqual(made, [])

    def test_a_view_partly_off_screen(self):
        outer = _bare(30, 10)
        outer.add(AppView(-10, -1, 50, 16, make=_inner))
        outer.add(AppView(20, 6, 30, 10, make=_inner, mode="thumb"))
        frame = _frame(outer)
        self.assertEqual(frame.row(1)[:4], "bel ")          # "inner label" cut on the left

    def test_a_view_without_an_app_is_blank(self):
        outer = _bare(30, 10)
        view = outer.add(AppView(2, 2, 10, 4))
        frame = _frame(outer)
        self.assertEqual({frame.cell(x, y)[0] for x in range(2, 12) for y in range(2, 6)}, {" "})
        self.assertFalse(view.on_key("DOWN", outer))        # nobody inside to take the key
        self.assertEqual(view.capture_key(outer, "DOWN"), "DOWN")
        self.assertFalse(view.tick())
        view.set_app(_inner(10, 4))
        self.assertIsNotNone(view.inner)
        self.assertTrue(view.on_key("DOWN", outer))
        view.set_app(None)
        self.assertIsNone(view.inner)

    def _counted(self, inner):
        """Count the inner app's composes (what a view's draw costs)."""
        inner.composed = 0
        compose = inner._compose

        def counted(*args, **kw):
            inner.composed += 1
            return compose(*args, **kw)

        inner._compose = counted
        return inner

    def test_keep_frames_composes_the_inner_app_when_it_changed(self):
        # A thumbnail (a focused view in cells mode composes on every frame:
        # the inner caret may move).
        outer = _bare(80, 24)
        view = outer.add(AppView(10, 2, 50, 16, mode="thumb"))
        view.keep_frames = True
        inner = self._counted(_inner(100, 32))
        view.set_app(inner)
        first = _frame(outer)
        self.assertEqual(inner.composed, 1)
        again = _frame(outer)
        self.assertEqual(inner.composed, 1)                  # replayed, not composed
        self.assertTrue(again.ch == first.ch and again.fg == first.fg and again.bg == first.bg)
        before = view.changes
        inner.widgets[0].text_ = "x"
        view.tick()                                          # the inner app sends a frame
        self.assertNotEqual(view.changes, before)
        later = _frame(outer)
        self.assertTrue(later.fg != first.fg or later.bg != first.bg or later.ch != first.ch)
        n = inner.composed
        _frame(outer)
        self.assertEqual(inner.composed, n)
        view.refresh()                                       # an outside change
        _frame(outer)
        self.assertEqual(inner.composed, n + 1)

    def test_without_keep_frames_every_draw_composes(self):
        outer = _bare(80, 24)
        view = outer.add(AppView(10, 2, 50, 16, mode="thumb"))
        self.assertFalse(view.keep_frames)
        inner = self._counted(_inner(50, 16))
        view.set_app(inner)
        _frame(outer)
        _frame(outer)
        self.assertEqual(inner.composed, 2)

    def test_a_kept_frame_moves_to_another_view_with_its_app(self):
        outer = _bare(80, 24)
        one = outer.add(AppView(0, 0, 40, 12, mode="thumb"))
        one.keep_frames = True
        inner = self._counted(_inner(80, 24))
        one.set_app(inner)
        shown = _frame(outer)
        kept = one.kept_frame()
        self.assertIsNotNone(kept)
        self.assertIs(kept[0], inner)
        again = _bare(80, 24)
        two = again.add(AppView(0, 0, 40, 12, mode="thumb"))
        two.keep_frames = True
        two.set_app(inner, kept)
        frame = _frame(again)
        self.assertEqual(inner.composed, 1)                  # not composed again
        for y in range(12):
            self.assertEqual(frame.row(y)[:40], shown.row(y)[:40])
        two.set_app(_inner(80, 24), kept)                    # another app: the frame is not its
        self.assertIsNone(two.kept_frame())

    def test_a_tick_that_changed_nothing_is_no_change(self):
        outer = _bare(80, 24)
        view = outer.add(AppView(10, 2, 50, 16))
        view.set_app(_inner(50, 16))
        _frame(outer)
        view.tick()                         # the first pass may send the first frame
        before = view.changes
        view.tick()
        self.assertEqual(view.changes, before)

    def test_a_factory_may_decline_a_size(self):
        asked = []

        def make(cols, rows):
            asked.append((cols, rows))
            return _inner(cols, rows) if cols >= 30 else None

        outer = _bare(60, 12)
        view = outer.add(AppView(0, 0, 20, 8, make=make))
        frame = _frame(outer)
        _frame(outer)
        self.assertEqual(asked, [(20, 8)])                  # asked once per size
        self.assertIsNone(view.inner)
        self.assertIsNone(frame.find("inner label"))
        view.w = 40
        self.assertIsNotNone(_frame(outer).find("inner label"))
        self.assertEqual(asked, [(20, 8), (40, 8)])

    def test_reset_builds_again_and_takes_another_factory(self):
        def other(cols, rows):
            app = App(cols=cols, rows=rows)
            app.add(Label(1, 1, "another app"))
            return app

        outer, view = self._outer()
        _frame(outer)
        first = view.inner
        view.reset()
        self.assertIsNone(view.inner)
        self.assertIsNotNone(_frame(outer).find("inner label"))
        self.assertIsNot(view.inner, first)
        view.reset(other)
        frame = _frame(outer)
        self.assertEqual(frame.find("another app"), (11, 3))
        self.assertIsNone(frame.find("inner label"))

    def test_resize_rebuilds_or_resizes(self):
        made = []

        def make(cols, rows):
            made.append((cols, rows))
            return _inner(cols, rows)

        outer = App(cols=80, rows=24)
        view = outer.add(AppView(10, 2, 50, 16, make=make))
        _frame(outer)
        first = view.inner
        first.focus_idx = 2
        view.w, view.h = 40, 12
        _frame(outer)
        self.assertEqual(made, [(50, 16), (40, 12)])
        self.assertIsNot(view.inner, first)                 # rebuilt: a new app, state gone
        self.assertEqual((view.inner.cols, view.inner.rows), (40, 12))
        self.assertEqual(view.inner.focus_idx, 0)

        del made[:]
        resized = []
        outer = App(cols=80, rows=24)
        view = outer.add(AppView(10, 2, 50, 16, make=make, rebuild=False))
        _frame(outer)
        first = view.inner
        first.on_resize = lambda app: resized.append((app.cols, app.rows))
        first.focus_idx = 2
        view.w, view.h = 40, 12
        _frame(outer)
        self.assertEqual(made, [(50, 16)])
        self.assertIs(view.inner, first)                    # the same app, told to resize
        self.assertEqual((first.cols, first.rows, first.screen.cols, first.screen.rows),
                         (40, 12, 40, 12))
        self.assertEqual(resized, [(40, 12)])
        self.assertEqual(first.focus_idx, 2)

        given = _inner(20, 5)                               # an app handed in: always resized
        outer = App(cols=80, rows=24)
        view = outer.add(AppView(10, 2, 50, 16, app=given))
        _frame(outer)
        self.assertIs(view.inner, given)
        self.assertEqual((given.cols, given.rows), (50, 16))

    def test_fixed_inner_size(self):
        outer = _bare(40, 12)
        view = outer.add(AppView(0, 0, 40, 12, make=_inner, size=(20, 5)))
        frame = _frame(outer)
        self.assertEqual((view.inner.cols, view.inner.rows), (20, 5))
        self.assertEqual(frame.find("inner label"), (2, 2))
        self.assertEqual(frame.cell(30, 8)[0], " ")

    def test_a_view_inside_itself_stops(self):
        made = []

        def make(cols, rows):
            made.append((cols, rows))
            app = _bare(cols, rows)
            app.add(Label(0, 0, "level %d" % len(made)))
            app.add(AppView(1, 1, max(0, cols - 2), max(0, rows - 2), make=make))
            return app

        outer = _bare(60, 20)
        outer.add(AppView(0, 0, 60, 20, make=make))
        frame = _frame(outer)
        self.assertEqual(len(made), 3)                      # max_depth
        self.assertEqual(frame.find("level 3"), (2, 2))
        _frame(outer)
        self.assertEqual(len(made), 3)
        self.assertEqual(AppView.nesting_depth(), 0)

    def test_each_thread_counts_its_own_nesting(self):
        # Two apps drawn at once on two threads, as web_share_inproc.py does:
        # each inner widget waits until both threads are inside their view,
        # then reads the depth. A shared counter would read 2 on both.
        both_inside = threading.Barrier(2, timeout=10)
        seen = {}

        class Probe(Widget):
            def __init__(self):
                super().__init__(0, 0, 1, 1, focusable=False)

            def draw(self, scr, t, app, focused):
                both_inside.wait()
                seen[threading.current_thread().name] = AppView.nesting_depth()
                both_inside.wait()

        def make(cols, rows):
            app = _bare(cols, rows)
            app.add(Probe())
            return app

        def run():
            outer = _bare(20, 6)
            outer.add(AppView(0, 0, 20, 6, make=make))
            _frame(outer)
            seen[threading.current_thread().name + " after"] = AppView.nesting_depth()

        threads = [threading.Thread(target=run, name="t%d" % i) for i in (1, 2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(20)
        self.assertEqual(seen, {"t1": 1, "t2": 1, "t1 after": 0, "t2 after": 0})
        self.assertEqual(AppView.nesting_depth(), 0)                  # this thread: untouched

    # ---- the terminal --------------------------------------------------------
    def test_the_inner_app_never_writes_to_the_terminal(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            given = App(cols=30, rows=8)
            self.assertIsInstance(given.transport, TtyTransport)
            outer = _bare(40, 12)
            view = outer.add(AppView(0, 0, 30, 8, app=given))
            self.assertIsInstance(given.transport, ViewTransport)   # replaced on adoption
            built = outer.add(AppView(0, 8, 30, 4, make=_inner))
            outer._compose(outer.screen)
            self.assertIsInstance(built.inner.transport, ViewTransport)
            for inner in (view.inner, built.inner):
                inner.bell()
                inner.set_title("a title")
                inner.copy("copied text")
                inner.toast("an error", role="error")       # rings the bell
                inner.repaint()
            outer._compose(outer.screen)
            view.tick()
        self.assertEqual(out.getvalue(), "")

    def test_an_inner_dialog_runs_on_the_outer_input(self):
        outer, view = self._outer()
        _frame(outer)
        view.inner.focus_idx = 2                            # the dropdown
        select = view.inner.focused()
        self.assertIsInstance(select, Select)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            frames = Harness(outer, size=(80, 24)).run([["ENTER"], ["DOWN"], ["ENTER"]])
        self.assertEqual(out.getvalue(), "")
        self.assertIsNotNone(frames[0].find("gamma"))       # the list is open, in the view
        self.assertIsNotNone(frames[1].find("gamma"))
        self.assertIsNone(frames[-1].find("gamma"))         # and closed again
        self.assertEqual(select.sel, 1)                     # DOWN and ENTER went to it
        self.assertIsNone(view.inner.overlay)
        self.assertIsNone(outer.overlay)
        self.assertFalse(outer._running)

    def test_an_inner_dialog_takes_translated_clicks(self):
        outer, view = self._outer()
        _frame(outer)
        view.inner.focus_idx = 2
        frames = Harness(outer, size=(80, 24)).run([["ENTER"]], max_ticks=1)
        x, y = frames[0].find("gamma")                      # where the open list shows it

        outer, view = self._outer()
        _frame(outer)
        view.inner.focus_idx = 2
        select = view.inner.focused()
        Harness(outer, size=(80, 24)).run([["ENTER"], [("MOUSE_DOWN", x + 1, y, 0)],
                                           [("MOUSE_UP", x + 1, y, 0)]])
        self.assertEqual(select.sel, 2)

    def test_a_dialog_left_open_ends_with_the_outer_input(self):
        outer, view = self._outer()
        _frame(outer)
        view.inner.focus_idx = 2
        frames = Harness(outer, size=(80, 24)).run([["ENTER"]], max_ticks=2)
        self.assertIsNotNone(frames[0].find("gamma"))
        self.assertFalse(outer._running)                    # run() came back
        self.assertIsNone(view.inner.overlay)
        self.assertIsNone(outer.overlay)

    def test_the_real_loop_on_a_pipe(self):
        # No Harness, nothing patched: the outer app runs on a PipeTransport.
        pipe = PipeTransport(80, 24)
        outer = App(cols=80, rows=24, transport=pipe)
        view = outer.add(AppView(10, 2, 50, 16, make=_inner))
        pipe.feed("DOWN", "DOWN", "ENTER", "DOWN", "DOWN", "ENTER",    # pick "gamma"
                  "ENTER")                                              # open the list again
        pipe.close()                                                    # EOF with it open
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            outer.run()
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(view.inner.focused().sel, 2)
        self.assertIsNone(view.inner.overlay)
        self.assertIsNone(outer.overlay)
        self.assertFalse(outer._running)
        self.assertIn("gamma", pipe.text())                 # the outer frames carried the list

    # ---- time ----------------------------------------------------------------
    def test_tick_runs_one_pass_of_the_inner_loop(self):
        outer, view = self._outer()
        _frame(outer)
        inner = view.inner
        log = []
        inner.on_tick = lambda: log.append("tick")
        inner.post(log.append, "posted")
        inner.toast("short lived", secs=0)
        self.assertIsNotNone(_frame(outer).find("short lived"))
        self.assertTrue(view.tick())
        self.assertEqual(log, ["posted", "tick"])           # the loop's order
        self.assertIsNone(_frame(outer).find("short lived"))    # the toast timer ran
        inner.inject("DOWN")                                # input queued by the app itself
        view.tick()
        self.assertEqual(inner.focus_idx, 1)
        view.tick(full=False)
        self.assertEqual(log, ["posted", "tick", "tick", "tick"])
        self.assertIsNone(inner.overlay)
        for _ in range(120):                                # never mistaken for a dead input
            view.tick()
        inner.focus_idx = 2
        frames = Harness(outer, size=(80, 24)).run([["ENTER"]], max_ticks=1)
        self.assertIsNotNone(frames[0].find("gamma"))       # dialogs still open

    def test_animating_follows_the_inner_widgets(self):
        def make(cols, rows):
            app = App(cols=cols, rows=rows)
            app.shader = app.add(Shader(0, 1, 10, 3, "plasma", clock=lambda: 1.0))
            return app

        outer = App(cols=40, rows=12)
        view = outer.add(AppView(2, 2, 30, 8, make=make))
        self.assertFalse(view.animating)                    # nothing built yet
        _frame(outer)
        self.assertTrue(view.animating)
        outer._tick_animating()
        self.assertTrue(outer._animating)                   # the outer app repaints fast
        view.inner.shader.paused = True
        self.assertFalse(view.animating)
        view.inner.shader.paused = False
        view.inner.shader.hidden = True
        self.assertFalse(view.animating)
        still = App(cols=40, rows=12)
        frozen = still.add(AppView(2, 2, 30, 8, make=make, live=False))
        _frame(still)
        self.assertFalse(frozen.animating)

    def test_mode_is_checked(self):
        with self.assertRaises(ValueError):
            AppView(0, 0, 4, 4, mode="zoom")


# --------------------------------------------------------------------------- #
class ShaderTests(_Base):
    @staticmethod
    def _cells(app, w):
        frame = _frame(app)
        return [frame.cell(x, y) for y in range(w.y, w.y + w.h) for x in range(w.x, w.x + w.w)]

    def test_fixed_clock_same_frame_other_time_other_frame(self):
        now = [2.0]
        app = _bare(40, 12)
        shader = app.add(Shader(0, 0, 40, 12, "plasma", clock=lambda: now[0]))
        first = self._cells(app, shader)
        self.assertEqual(self._cells(app, shader), first)
        self.assertEqual(shader.t, 2.0)
        now[0] = 5.0
        later = self._cells(app, shader)
        self.assertNotEqual(later, first)
        now[0] = 2.0
        self.assertEqual(self._cells(app, shader), first)
        again = _bare(40, 12)                               # and across objects
        other = again.add(Shader(0, 0, 40, 12, "plasma", clock=lambda: 2.0))
        self.assertEqual(self._cells(again, other), first)

    def test_step_cuts_the_clock_to_whole_steps(self):
        now = [2.01]
        app = _bare(40, 12)
        shader = app.add(Shader(0, 0, 40, 12, "plasma", clock=lambda: now[0]))
        shader.step = 0.1
        first = self._cells(app, shader)
        now[0] = 2.09                                       # the same step
        self.assertEqual(self._cells(app, shader), first)
        now[0] = 2.1                                        # the next one
        self.assertNotEqual(self._cells(app, shader), first)
        plain = _bare(40, 12)                               # the step's start, unstepped
        other = plain.add(Shader(0, 0, 40, 12, "plasma", clock=lambda: 2.0))
        self.assertEqual(self._cells(plain, other), first)
        shader.step = None                                  # off: every time is its own
        now[0] = 2.09
        self.assertNotEqual(self._cells(app, shader), first)

    def test_cells_are_half_blocks_in_hex(self):
        app = _bare(40, 12)
        shader = app.add(Shader(3, 2, 20, 6, "plasma", clock=lambda: 1.0))
        frame = _frame(app)
        hexes = re.compile(r"#[0-9a-f]{6}\Z")
        seen = set()
        for y in range(2, 8):
            for x in range(3, 23):
                ch, fg, bg, at = frame.cell(x, y)
                self.assertEqual((ch, at), ("\u2580", 0))
                self.assertRegex(fg, hexes)
                self.assertRegex(bg, hexes)
                seen.update((fg, bg))
        self.assertGreater(len(seen), 8)                    # a picture, not one colour
        plain = _frame(_bare(40, 12))
        for x, y in ((2, 2), (23, 2), (3, 1), (3, 8)):
            self.assertEqual(frame.cell(x, y), plain.cell(x, y))
        self.assertFalse(shader.focusable)

    def test_a_pixel_function_gives_upper_and_lower_pixels(self):
        app = _bare(12, 6)
        app.add(Shader(1, 1, 8, 4, lambda x, y, t: (x * 10, y * 10, int(t)), clock=lambda: 0.0))
        frame = _frame(app)
        for cx in range(8):
            for cy in range(4):
                want = ("\u2580", "#%02x%02x00" % (cx * 10, cy * 20),
                        "#%02x%02x00" % (cx * 10, cy * 20 + 10), 0)
                self.assertEqual(frame.cell(1 + cx, 1 + cy), want, (cx, cy))
        named = _bare(12, 6)
        named.add(Shader(1, 1, 8, 4, lambda x, y, t: "#102030", clock=lambda: 0.0))
        self.assertEqual(_frame(named).cell(4, 2), ("\u2580", "#102030", "#102030", 0))

    def test_not_animating_when_static_or_paused(self):
        self.assertTrue(Shader(0, 0, 4, 2).animating)
        self.assertFalse(Shader(0, 0, 4, 2, static=True).animating)
        static_app = demo.build(60, 20, static=True)
        shader = static_app.add(Shader(0, 1, 20, 4))
        _frame(static_app)                                  # learns app.static on a draw
        self.assertFalse(shader.animating)
        self.assertEqual(shader.t, 0.0)                     # the frozen kit clock
        static_app._tick_animating()
        self.assertFalse(static_app._animating)

        live_app = demo.build(60, 20)
        live_app.pm.goto(kit.DemoPage())                    # blank: Home animates by itself
        moving = live_app.add(Shader(0, 1, 20, 4))
        _frame(live_app)
        self.assertTrue(moving.animating)
        self.assertGreater(moving.t, 0.0)                   # app.clock, a real one
        live_app._tick_animating()
        self.assertTrue(live_app._animating)
        moving.paused = True
        self.assertFalse(moving.animating)
        live_app._tick_animating()
        self.assertFalse(live_app._animating)

    def test_a_paused_shader_holds_its_frame(self):
        now = [1.0]
        app = _bare(30, 8)
        shader = app.add(Shader(0, 0, 30, 8, "plasma", clock=lambda: now[0]))
        first = self._cells(app, shader)
        shader.paused = True
        now[0] = 9.0
        self.assertEqual(self._cells(app, shader), first)
        self.assertEqual(shader.t, 1.0)
        shader.paused = False
        self.assertNotEqual(self._cells(app, shader), first)

    def test_plasma_follows_the_theme(self):
        frames = []
        for theme in (INNER_THEME, OUTER_THEME):
            app = _bare(20, 6, theme)
            shader = app.add(Shader(0, 0, 20, 6, Plasma(stops=("winBg", "accent")),
                                    clock=lambda: 1.0))
            frames.append(self._cells(app, shader))
            table = Effect.table(("winBg", "accent"), THEMES[theme], 256, levels=64)
            self.assertEqual(len(table), 256)
            self.assertLessEqual(len(set(table)), 64)       # 64 steps, there and back
            self.assertGreater(len(set(table)), 16)
            self.assertEqual(table[0], color.to_hex(THEMES[theme], "winBg"))
            self.assertTrue({c[1] for c in frames[-1]} <= set(table))
        self.assertNotEqual(frames[0], frames[1])
        app = _bare(20, 6)
        shader = app.add(Shader(0, 0, 20, 6, Plasma(stops=("winBg", "accent")), clock=lambda: 1.0))
        before = self._cells(app, shader)
        app.set_theme(INNER_THEME)                          # the same shader, another theme
        self.assertEqual(self._cells(app, shader), frames[0])
        self.assertNotEqual(before, frames[0])

    def test_effects_by_name_object_and_function(self):
        self.assertIn("plasma", EFFECTS)
        self.assertIsInstance(make_effect("plasma"), Plasma)
        effect = Plasma()
        self.assertIs(make_effect(effect), effect)
        rows = make_effect(lambda x, y, t: (x, y, 0)).frame(3, 2, 0.0)
        self.assertEqual(rows, [[(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 0), (1, 1, 0), (2, 1, 0)]])
        self.assertEqual(Effect().frame(2, 1, 0.0), [["#000000", "#000000"]])
        with self.assertRaises(ValueError):
            Shader(0, 0, 4, 2, "no such effect")
        with self.assertRaises(TypeError):
            Shader(0, 0, 4, 2, 42)
        rows = Plasma(stops=("#000000", "#ffffff")).frame(7, 4, 1.5)    # no palette needed
        self.assertEqual((len(rows), {len(r) for r in rows}), (4, {7}))
        shader = Shader(0, 0, 4, 2, "plasma")
        shader.set_effect(lambda x, y, t: (1, 2, 3))
        self.assertEqual(shader.pixels(2, 2, 0.0), [["#010203"] * 2] * 2)

    def test_composes_at_any_size_and_clipped(self):
        for size in ((1, 1), (2, 1), (1, 2), (3, 2), (40, 12), (140, 40)):
            with self.subTest(size=size):
                app = _bare(*size)
                app.add(Shader(0, 0, size[0], size[1], clock=lambda: 1.0))
                self.assertEqual(_frame(app).cell(0, 0)[0], "\u2580")
        for rect in ((0, 0, 0, 0), (2, 2, 0, 5), (2, 2, 5, 0), (2, 2, -3, -3),
                     (-40, -40, 10, 10), (500, 500, 10, 10)):
            with self.subTest(rect=rect):
                app = _bare(20, 8)
                app.add(Shader(*rect, clock=lambda: 1.0))
                self.assertEqual(_frame(app).text(), _frame(_bare(20, 8)).text())
        app = _bare(20, 8)
        shader = app.add(Shader(-5, -2, 40, 12, clock=lambda: 1.0))     # larger than the screen
        frame = _frame(app)
        self.assertEqual(frame.cell(0, 0)[0], "\u2580")
        self.assertEqual(frame.cell(19, 7)[0], "\u2580")
        scr = Screen(20, 8)                                 # and under a clip
        with scr.clip(4, 2, 3, 2):
            shader.draw(scr, app.palette, app, False)
        drawn = {(x, y) for y in range(8) for x in range(20) if scr.ch[scr._i(x, y)] == "\u2580"}
        self.assertEqual(drawn, {(x, y) for x in (4, 5, 6) for y in (2, 3)})
        self.assertEqual(scr.fg[scr._i(4, 2)], frame.cell(4, 2)[1])     # the same pixels

    def test_plasma_fast_path_is_the_per_pixel_loop(self):
        for kw in ({}, {"speed": -2.5, "scale": 1.6}, {"speed": 0.8, "levels": 48}):
            slow = Plasma(stops=("#06060c", "#ff2050", "#20ff80", "#2a2a66"), **kw)
            slow.fast = False
            fast = Plasma(stops=slow.stops, **kw)
            for w, h in ((1, 1), (7, 3), (200, 112), (37, 2)):
                for t in (0.0, 1.5, 2.0 / 3.0, -17.3, 98765.4):
                    with self.subTest(kw=kw, size=(w, h), t=t):
                        self.assertEqual(fast.frame(w, h, t), slow.frame(w, h, t))
        self.assertEqual(Plasma().frame(0, 3, 1.0), [[], [], []])

    def test_rows_of_another_length_draw_what_both_rows_have(self):
        class Short(Effect):
            def frame(self, w, h, t):
                return [["#102030"] * (w - 3) if y % 2 else ["#405060"] * (w + 2)
                        for y in range(h)]

        app = _bare(12, 4)
        app.add(Shader(0, 0, 10, 2, Short(), clock=lambda: 0.0))
        frame = _frame(app)
        plain = _frame(_bare(12, 4))
        for y in (0, 1):
            for x in range(12):
                want = ("▀", "#405060", "#102030", 0) if x < 7 else plain.cell(x, y)
                self.assertEqual(frame.cell(x, y), want, (x, y))


# --------------------------------------------------------------------------- #
class BigTextTests(_Base):
    def test_measure_and_widget_size(self):
        self.assertEqual(measure(""), 0)
        self.assertEqual(measure("A"), 6)
        self.assertEqual(measure("AB"), 6 + 1 + 6)
        self.assertEqual(measure("I.I"), 2 + 1 + 2 + 1 + 2)
        self.assertEqual(measure("A B"), 6 + 1 + 3 + 1 + 6)
        self.assertEqual(measure(1234), measure("1234"))
        banner = BigText(2, 1, "HELLO")
        self.assertEqual((banner.w, banner.h), (measure("HELLO"), ROWS))
        self.assertEqual(ROWS, 5)
        self.assertEqual(banner.text_width(), banner.w)
        self.assertFalse(banner.focusable)
        self.assertEqual({len(row) for row in render("HELLO")}, {measure("HELLO")})

    def test_draws_the_expected_cells(self):
        app = _bare(60, 9)
        banner = app.add(BigText(3, 2, "AB 12"))
        frame = _frame(app)
        plain = _frame(_bare(60, 9))
        rows = render("AB 12")
        inked = 0
        for y in range(9):
            for x in range(60):
                inside = 3 <= x < 3 + banner.w and 2 <= y < 2 + ROWS
                glyph = rows[y - 2][x - 3] if inside else " "
                if glyph == " ":
                    self.assertEqual(frame.cell(x, y), plain.cell(x, y), (x, y))
                else:
                    inked += 1
                    self.assertEqual(frame.cell(x, y)[0], glyph, (x, y))
                    self.assertRegex(frame.cell(x, y)[1], r"#[0-9a-f]{6}\Z")
        self.assertGreater(inked, 60)
        self.assertEqual(frame.row(2)[3:9], "\u2584\u2588\u2588\u2588\u2588\u2584")     # the top of the A

    def test_lower_case_is_drawn_as_upper_case(self):
        self.assertEqual(render("console ui"), render("CONSOLE UI"))
        self.assertEqual(measure("abc"), measure("ABC"))

    def test_unknown_characters_are_blanks(self):
        text = "A~@#\u00e9\u4e2d\tB"
        self.assertEqual(measure(text), 6 + 6 * (1 + 3) + 1 + 6)
        self.assertEqual(render("~"), ["   "] * ROWS)
        app = _bare(80, 7)
        app.add(BigText(0, 0, text))
        frame = _frame(app)
        self.assertEqual(frame.cell(0, 1)[0], "\u2588")
        self.assertEqual({frame.cell(x, y)[0] for x in range(7, 7 + 23) for y in range(5)} - {" ", "\u00b7"},
                         set())

    def test_the_font_covers_what_it_says(self):
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .:-!/":
            self.assertIn(ch, FONT, ch)
        for ch, rows in FONT.items():
            self.assertEqual(len(rows), ROWS, ch)
            self.assertEqual(len({len(r) for r in rows}), 1, ch)
            self.assertTrue(set("".join(rows)) <= set(" \u2588\u2580\u2584"), ch)
            self.assertEqual(ch, ch.upper())
            if ch != " ":
                self.assertTrue("".join(rows).strip(), ch)
        shapes = [rows for ch, rows in FONT.items()]
        self.assertEqual(len(set(shapes)), len(shapes))     # no two glyphs alike

    def test_gradient_across_and_down(self):
        pal = THEMES[OUTER_THEME]
        app = _bare(40, 7)
        across = app.add(BigText(0, 0, "HH", colors=("#ff0000", "#0000ff")))
        frame = _frame(app)
        self.assertEqual(frame.cell(0, 0)[1], "#ff0000")
        self.assertEqual(frame.cell(across.w - 1, 0)[1], "#0000ff")
        self.assertEqual(frame.cell(0, 4)[1], "#ff0000")    # the same down a column
        want = color.gradient(["#ff0000", "#0000ff"], across.w)
        for x in range(across.w):                           # row 2 of an H is its bar
            if x != 6:                                      # the gap between the two
                self.assertEqual(frame.cell(x, 2)[1], want[x], x)

        app = _bare(40, 7)
        app.add(BigText(0, 0, "HH", colors=("accent", "danger"), axis="y"))
        frame = _frame(app)
        self.assertEqual([frame.cell(0, y)[1] for y in range(ROWS)],
                         color.gradient(["accent", "danger"], ROWS, pal))
        self.assertEqual(frame.cell(0, 0)[1], color.to_hex(pal, "accent"))
        self.assertEqual(frame.cell(12, 4)[1], color.to_hex(pal, "danger"))

        app = _bare(40, 7)
        app.add(BigText(0, 0, "H", colors="warning"))       # one colour
        self.assertEqual(_frame(app).cell(0, 0)[1], color.to_hex(pal, "warning"))

    def test_set_text_and_fixed_width(self):
        app = _bare(60, 7)
        banner = app.add(BigText(0, 0, "A"))
        _frame(app)
        banner.set_text("AB")
        self.assertEqual(banner.w, measure("AB"))
        self.assertEqual(_frame(app).cell(7, 0)[0], "\u2588")           # the B is there
        fixed = BigText(0, 0, "I", w=20, align="center")
        fixed.set_text("II")
        self.assertEqual(fixed.w, 20)
        app = _bare(60, 7)
        app.add(fixed)
        frame = _frame(app)
        left = (20 - measure("II")) // 2
        self.assertEqual(frame.cell(left, 0)[0], "\u2588")
        self.assertNotEqual(frame.cell(left - 1, 0)[0], "\u2588")
        right = BigText(0, 0, "II", w=20, align="right")
        app = _bare(60, 7)
        app.add(right)
        self.assertEqual(_frame(app).cell(19, 0)[0], "\u2588")
        cut = BigText(0, 0, "HHHH", w=8)                    # too long: cut at the width
        app = _bare(60, 7)
        app.add(cut)
        frame = _frame(app)
        self.assertEqual({frame.cell(x, y)[0] for x in range(8, 60) for y in range(5)} & {"\u2588"},
                         set())

    def test_background_or_see_through(self):
        app = _bare(30, 7)
        app.add(BigText(0, 0, "A", bg="winBg"))
        frame = _frame(app)
        self.assertEqual(frame.cell(2, 1)[:3], (" ", "text", "winBg"))  # the hole in the A
        self.assertEqual(frame.cell(0, 0)[0], "\u2584")
        self.assertEqual(frame.cell(0, 0)[2], "winBg")

        app = _bare(30, 7)
        app.add(Fill(0, 0, 30, 7, "\u2580", "#111111", "#222222"))      # as a Shader paints
        app.add(BigText(0, 0, "AC", colors="#ffffff"))
        frame = _frame(app)
        self.assertEqual(frame.cell(2, 1), ("\u2580", "#111111", "#222222", 0))     # untouched
        # a lower-half glyph keeps the upper pixel of what is under it ...
        self.assertEqual(frame.cell(0, 0)[:3], ("\u2584", "#ffffff", "#111111"))
        # ... and an upper-half glyph the lower pixel
        self.assertEqual(frame.cell(7 + 4, 1)[:3], ("\u2580", "#ffffff", "#222222"))
        self.assertEqual(frame.cell(1, 0)[:2], ("\u2588", "#ffffff"))

    def test_composes_at_any_size_and_clipped(self):
        for size in ((1, 1), (2, 1), (1, 2), (3, 2), (9, 4)):
            with self.subTest(size=size):
                app = _bare(*size)
                app.add(BigText(0, 0, "A1!"))
                app.add(BigText(-3, -2, "A1!", bg="winBg"))
                app.add(BigText(0, 0, ""))
                self.assertEqual(_frame(app).cols, size[0])
        app = _bare(20, 8)
        app.add(BigText(500, 500, "A"))
        app.add(BigText(2, 2, "A", w=0))
        self.assertEqual(_frame(app).text(), _frame(_bare(20, 8)).text())

    def test_replays_from_the_draw_cache(self):
        calls = []

        class Counted(BigText):
            def draw(self, scr, t, app, focused):
                calls.append(1)
                super().draw(scr, t, app, focused)

        app = App(cols=60, rows=12)
        banner = app.add(Counted(2, 3, "AB"))
        first = _frame(app)
        second = _frame(app)
        self.assertEqual(len(calls), 1)                     # the second frame was a replay
        self.assertEqual(second.text(), first.text())
        banner.set_text("BA")
        third = _frame(app)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(third.text(), first.text())


# --------------------------------------------------------------------------- #
class Wheeled(Widget):
    """A focus stop that counts the wheel turns it gets."""

    def __init__(self, takes=True):
        super().__init__(0, 0, 6, 1)
        self.takes, self.turns = takes, []

    def on_wheel(self, d, app):
        self.turns.append(d)
        return self.takes

    def draw(self, scr, t, app, focused):
        scr.text(self.x, self.y, "wheel", "text", "winBg", 0, clip=self.w)


class FocusTests(_Base):
    """``kit.widgets.focus``: the one way the demo puts the focus on a
    widget. It stands on three public names of ``App``; the first test pins
    them."""

    def _app(self):
        app = _bare(40, 10)
        self.one, self.two, self.three = (Button(0, 0, "One"), Button(0, 0, "Two"),
                                          Button(0, 0, "Three"))
        self.off = Button(0, 0, "Off", disabled=True)
        self.deep = Button(0, 0, "Deep")
        row = Flex(orientation="h", children=[self.three, Flex(orientation="h",
                                                               children=[self.off, self.deep])])
        root = Flex(orientation="v", children=[self.one, self.two, row])
        root.x, root.y, root.w, root.h = 0, 0, 40, 10
        root.layout()
        app.add(root)
        _frame(app)
        return app

    def test_the_public_names_it_stands_on(self):
        app = self._app()
        self.assertTrue(callable(App.focused))
        self.assertTrue(callable(App.move_focus))
        self.assertIsInstance(app.focus_idx, int)
        before = app.focused()
        app.move_focus(1)
        self.assertIsNot(app.focused(), before)
        app.move_focus(-1)
        self.assertIs(app.focused(), before)

    def test_it_reaches_any_widget_of_the_ring(self):
        app = self._app()
        for w in (self.two, self.deep, self.one, self.three, self.three):
            self.assertTrue(focus(app, w))
            self.assertIs(app.focused(), w)
        self.assertIs(kit.focus, focus)

    def test_it_leaves_the_focus_where_it_was_when_it_cannot(self):
        app = self._app()
        self.assertTrue(focus(app, self.two))
        at = app.focus_idx
        for w in (None, self.off, Button(0, 0, "Nowhere"), Label(0, 0, "text")):
            self.assertFalse(focus(app, w))
            self.assertIs(app.focused(), self.two)
            self.assertEqual(app.focus_idx, at)

    def test_an_app_without_a_focus_stop(self):
        app = _bare(20, 4)
        app.add(Label(0, 0, "nothing to focus"))
        _frame(app)
        self.assertFalse(focus(app, Button(0, 0, "x")))


class WheelTests(_Base):
    """A wheel turn has no position and a layout hands it to a direct child
    only: the two root classes send it to the focused widget wherever it
    is, else to ``wheel_fallback``."""

    def _app(self, root_class=WheelFlex, **kw):
        app = _bare(40, 10)
        self.deep, self.dull, self.field = Wheeled(), Wheeled(takes=False), TextInput(0, 0, w=10)
        self.rest = Wheeled()
        inner = Flex(orientation="h", children=[Flex(orientation="h", children=[self.deep]),
                                                self.dull, self.field])
        if root_class is WheelGrid:
            kw.update(columns=["1fr"], rows=[1, 1])
        else:
            kw.update(orientation="v")
        self.root = root_class(children=[inner, self.rest], **kw)
        self.root.x, self.root.y, self.root.w, self.root.h = 0, 0, 40, 10
        self.root.layout()
        app.add(self.root)
        _frame(app)
        return app

    def test_the_focused_widget_gets_it_however_deep(self):
        for root_class in (WheelFlex, WheelGrid):
            with self.subTest(root=root_class.__name__):
                app = self._app(root_class)
                self.assertTrue(focus(app, self.deep))
                self.assertTrue(self.root.on_wheel(1, app))
                self.assertTrue(self.root.on_wheel(-1, app))
                self.assertEqual(self.deep.turns, [1, -1])
                self.assertEqual(self.rest.turns, [])

    def test_else_the_fallback_gets_it(self):
        for root_class in (WheelFlex, WheelGrid):
            with self.subTest(root=root_class.__name__):
                app = self._app(root_class)
                self.root.wheel_fallback = self.rest
                self.assertTrue(focus(app, self.dull))          # does not take the wheel
                self.assertTrue(self.root.on_wheel(1, app))
                self.assertEqual((self.dull.turns, self.rest.turns), ([1], [1]))
                self.assertTrue(focus(app, self.field))         # a text field is never asked
                self.assertTrue(self.root.on_wheel(-1, app))
                self.assertEqual(self.rest.turns, [1, -1])
                # a function names the widget of the moment
                self.root.wheel_fallback = lambda: self.deep
                self.assertTrue(self.root.on_wheel(1, app))
                self.assertEqual(self.deep.turns, [1])
                self.root.wheel_fallback = lambda: None
                self.assertFalse(wheel_to(self.root, app, self.root.wheel_fallback, 1))

    def test_a_widget_outside_the_root_is_not_asked(self):
        app = self._app()
        outside = Wheeled()
        outside.x, outside.y = 0, 8
        app.add(outside)
        _frame(app)
        self.assertTrue(focus(app, outside))
        self.assertFalse(wheel_to(self.root, app, None, 1))
        self.assertEqual(outside.turns, [])

    def test_the_app_sends_its_wheel_event_through_the_root(self):
        app = self._app()
        self.assertTrue(focus(app, self.deep))
        Harness(app, size=(40, 10)).run([[("MOUSE_WHEEL_DOWN", 1, 0, None)], [("MOUSE_WHEEL_UP", 1, 0, None)]])
        self.assertEqual(self.deep.turns, [1, -1])


class LineTests(_Base):
    def _row(self, line, width):
        app = _bare(max(1, width), 1)
        line.x, line.y, line.w, line.h = 0, 0, width, 1
        app.add(line)
        return _frame(app).row(0)

    @staticmethod
    def _cut(text, width):
        spans, more = fitted(markup.parse(text), width)
        return markup.plain(spans), more

    def test_fitted_keeps_whole_items_of_a_key_hint(self):
        hint = "[hotkey]Enter[-] open  [hotkey]Esc[-] back  [hotkey]Tab[-] next"
        self.assertEqual(self._cut(hint, 40), ("Enter open  Esc back  Tab next", False))
        self.assertEqual(self._cut(hint, 29), ("Enter open  Esc back", False))
        self.assertEqual(self._cut(hint, 20), ("Enter open  Esc back", False))
        self.assertEqual(self._cut(hint, 19), ("Enter open", False))
        self.assertEqual(self._cut("card 3 · ←→ card · ↑↓ track", 20), ("card 3 · ←→ card", False))
        # the colours of what is kept stay
        spans, _ = fitted(markup.parse(hint), 12)
        self.assertEqual(spans, markup.parse("[hotkey]Enter[-] open"))

    def test_fitted_cuts_prose_between_words(self):
        prose = "The quick brown fox jumps over the lazy dog"
        self.assertEqual(self._cut(prose, 43), (prose, False))
        self.assertEqual(self._cut(prose, 20), ("The quick brown fox", True))
        self.assertEqual(self._cut(prose, 19), ("The quick brown", True))
        self.assertEqual(self._cut(prose, 5), ("The", True))
        # one word wider than the row: inside it, with room for the ellipsis
        self.assertEqual(self._cut("Supercalifragilistic", 8), ("Superca", True))
        self.assertEqual(self._cut("x", 0), ("", True))

    def test_a_line_follows_its_width(self):
        hint = "[hotkey]Enter[-] open  [hotkey]Esc[-] back"
        self.assertEqual(self._row(Line(hint), 30).rstrip(), "Enter open  Esc back")
        self.assertEqual(self._row(Line(hint), 14).rstrip(), "Enter open")
        self.assertEqual(self._row(Line("The quick brown fox"), 12).rstrip(), "The quick…")
        self.assertEqual(self._row(Line("abc", align="right"), 6), "   abc")
        self.assertEqual(self._row(Line("abc", align="center"), 7), "  abc  ")

    def test_a_whole_line_shows_all_of_its_text_or_none(self):
        self.assertEqual(self._row(Line("12 of 40 rows", whole=True), 13), "12 of 40 rows")
        self.assertEqual(self._row(Line("12 of 40 rows", whole=True), 12).strip(), "")
        line = Line("first", whole=True)
        line.set_text("second text")
        self.assertEqual(self._row(line, 11), "second text")


# --------------------------------------------------------------------------- #
class KitTests(_Base):
    def test_public_names(self):
        for name in kit.__all__:
            self.assertTrue(hasattr(kit, name), name)
        for name in ("DemoPage", "Sim", "for_app", "mix", "gradient", "to_hex", "to_rgb",
                     "AppView", "Shader", "Plasma", "BigText", "measure", "color", "sim",
                     "assets", "widgets", "focus", "wheel_to", "WheelGrid", "WheelFlex", "Line",
                     "readable", "standout", "luma", "clock_hms", "Starfield"):
            self.assertIn(name, kit.__all__)
        self.assertIs(kit.AppView, AppView)
        self.assertIs(kit.BigText, bigtext.BigText)
        self.assertIs(kit.mix, color.mix)

    def test_kit_widgets_live_together_on_a_demo_page(self):
        app = demo.build(100, 30, static=True)
        x, y, w, h = app.page_rect()
        app.add(Shader(x, y, w, 7))
        app.add(BigText(x + 2, y + 1, "consoleUI", colors=("#ffffff", "accent")))
        app.add(AppView(x + 2, y + 9, 40, 12, mode="thumb",
                        make=lambda c, r: demo.build(c, r, static=True)))
        first = _frame(app)
        self.assertEqual(_frame(app).dump(colors=True), first.dump(colors=True))    # static: stable
        self.assertEqual(first.cell(x + 3, y + 1)[0], "\u2588")
        frames = Harness(app, size=(100, 30)).run([["TAB"], [("RESIZE", 30, 8, None)], ["TAB"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (30, 8))


class PrivateNameTests(_Base):
    """The demo leans on three private library names. A rename shows up
    here, not as a broken demo."""

    def test_app_compose_and_dispatch(self):
        self.assertTrue(callable(getattr(App, "_compose", None)))
        self.assertTrue(callable(getattr(App, "_dispatch", None)))
        app = App(cols=10, rows=4)
        app._compose(app.screen)                            # (screen)
        app._dispatch("TAB")                                # (event)
        app._dispatch(("RESIZE", 12, 5, None))
        self.assertEqual((app.cols, app.rows, app.screen.cols), (12, 5, 12))

    def test_screen_prev(self):
        self.assertTrue(hasattr(Screen(1, 1), "_prev"))

    def test_what_appview_builds_on(self):
        self.assertTrue(callable(App.modal))
        self.assertTrue(hasattr(App, "_CONTINUE"))
        app = App(cols=10, rows=4)
        for name in ("transport", "fps", "palette", "widgets", "screen", "overlay"):
            self.assertTrue(hasattr(app, name), name)
        for name in ("ch", "fg", "bg", "at", "cols", "rows", "clip_rect"):
            self.assertTrue(hasattr(app.screen, name), name)

    def test_the_privates_stay_in_their_two_files(self):
        allowed = {"_compose": {os.path.join("kit", "appview.py")},
                   "_dispatch": {os.path.join("kit", "appview.py")},
                   "_prev": {os.path.join("lab", "morph.py")}}
        root = os.path.dirname(demo.__file__)
        found = []
        for base, _dirs, files in os.walk(root):
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(base, name)
                rel = os.path.relpath(path, root)
                with open(path, encoding="utf-8") as fh:
                    src = fh.read()
                for private, where in allowed.items():
                    if re.search(r"\.%s\b" % private, src) and rel not in where:
                        found.append((rel, private))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
