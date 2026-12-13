"""
Demolition (demo/lab/demolish.py): the screen breaks into particles and
puts itself back. Every effect starts, differs from the real frame on the
way, ends by itself in time, and leaves the real frame behind; a key or a
click ends it at once and goes no further; nothing is drawn off the screen
and wide glyphs stay whole in every frame.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import os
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
from console_ui import i18n  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Button, Label  # noqa: E402
from demo.kit import fx  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.lab import demolish  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402
from test_conui_wire_fuzz import wide_pairs_intact  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402

SIZE = (100, 30)
KINDS = [key for key, _cls in demolish.EFFECTS]


class Wide(DemoPage):
    """A page with wide glyphs everywhere, the last column included."""

    tick_interval = 0.5

    def content(self, app):
        x, y, w, h = app.page_rect()
        out = [Button(x + 2, y + 1, "Press 漢字"), Label(x + 4, y + 3, "漢字 wide 字 x 漢")]
        for n in range(4, max(4, h - 1), 3):
            out.append(Label(x + n % 7, y + n, "字漢" * (w // 4)))
        out.append(Label(x + w - 2, y + 2, "漢"))
        return out


def _registry():
    return Registry([PageInfo("wide", section="features", order=1, title="Wide", blurb="Wide",
                              factory=Wide)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _cells(f):
    return f.ch, f.fg, f.bg, f.at


def _scr(frame):
    scr = Screen(frame.cols, frame.rows)
    scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:] = frame.ch, frame.fg, frame.bg, frame.at
    return scr


def _hooks(app):
    return (app.after_draw, app.mouse_capture, app.key_capture, app.hover, app.tick_interval,
            app.page_transition, tuple(app.nav.captures()))


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=SIZE, page="demolish", reg=None):
        """The demo in front of a person, on a clock the test moves; the
        entry effect has played."""
        app = demo.build(size[0], size[1], static=True, page=page, registry=reg)
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        if page == "demolish":
            app.current_page().state["arrived"] = True
        _frame(app)
        return app

    def wait(self, app, seconds, step=0.04, each=None):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
            if each is not None:
                each()
        return got


# --------------------------------------------------------------------------- #
class EffectTests(_Case):
    def test_every_effect_breaks_the_screen_and_puts_it_back(self):
        for n, kind in enumerate(KINDS):
            with self.subTest(kind=kind):
                app = self.build()
                page = app.current_page()
                before = _frame(app)
                effect = page.play(app, n)
                self.assertTrue(app.fx.playing(effect))
                self.assertLessEqual(effect.total, demolish.LONGEST)
                self.wait(app, effect.total / 2.0)
                mid = _frame(app)
                self.assertNotEqual(_cells(mid), _cells(before))
                if kind != "quake":                      # the menu row breaks too
                    self.assertNotEqual(mid.row(0), before.row(0))
                self.wait(app, demolish.LONGEST - effect.total / 2.0)
                self.assertFalse(app.fx.playing(effect))
                self.assertEqual(_cells(_frame(app)), _cells(before))
                self.assertEqual(app.on_tick(), False)
                self.assertIsNone(app.after_draw)

    def test_the_last_frames_are_the_page_itself(self):
        """Every cell has flown home before the effect lets the screen go."""
        app = self.build()
        page = app.current_page()
        before = _frame(app)
        for n in range(len(KINDS)):
            effect = page.play(app, n)
            app.on_tick()
            effect.t = effect.total - 1e-6
            effect._at = None
            self.assertEqual(_cells(_frame(app)), _cells(before), KINDS[n])
            page.stop(app)

    def test_wide_glyphs_stay_whole_and_nothing_leaves_the_screen(self):
        for kind, cls in demolish.EFFECTS + (("build", demolish.Build),):
            with self.subTest(kind=kind):
                app = self.build(page="wide", reg=_registry())
                before = _frame(app)
                self.assertIn("漢", before.ch)
                effect = app.fx.play(cls(origin=(5, 3)))
                writes = []
                scr = app.screen
                real = scr.put

                def put(x, y, ch, fg=None, bg=None, at=0):
                    writes.append((x, y, ch))
                    return real(x, y, ch, fg, bg, at)

                scr.put = put
                frames = []
                try:
                    self.wait(app, effect.total + 0.2,
                              each=lambda: frames.append(_frame(app)))
                finally:
                    del scr.put
                if kind != "quake":                      # the quake writes rows only
                    self.assertGreater(len(writes), 1000)
                for x, y, ch in writes:
                    width = 2 if ch in ("漢", "字") else 1
                    self.assertTrue(0 <= x <= app.cols - width and 0 <= y < app.rows,
                                    (x, y, ch))
                for f in frames:
                    self.assertTrue(wide_pairs_intact(_scr(f)))
                self.assertEqual(_cells(frames[-1]), _cells(before))

    def test_one_particle_per_cell_that_is_not_desktop(self):
        app = self.build(page="wide", reg=_registry())
        frame = fx.Frame.grab(_frame(app))
        cells, ground = demolish.particles(frame)
        ground_cells = sum(1 for c, b in zip(frame.ch, frame.bg)
                           if c in (" ", "·") and b in ("desktopBg", "~desktopBg"))
        wide = sum(1 for c in cells if c[6] == 2)
        self.assertGreater(wide, 10)
        self.assertEqual(len(cells) + wide + ground_cells, frame.cols * frame.rows)
        for x, y, glyph, fg, bg, at, w in cells:
            self.assertEqual(frame.cell(x, y), (glyph, fg, bg, at))
            for k in range(w):
                self.assertEqual(ground.cell(x + k, y), (" ", "text", "desktopBg", 0))

    def test_the_same_seed_the_same_frames(self):
        shots = []
        for _ in range(2):
            self.now[0] = 0.0
            app = self.build()
            page = app.current_page()
            page.play(app, KINDS.index("burst"))
            self.wait(app, 0.8)
            shots.append(_cells(_frame(app)))
        self.assertEqual(shots[0], shots[1])

    def test_slow_motion_takes_four_times_as_long(self):
        app = self.build()
        page = app.current_page()
        page.slow.on = True
        effect = page.play(app, KINDS.index("vortex"))
        self.assertEqual(effect.speed, demolish.SLOW)
        self.wait(app, effect.total * 2)
        self.assertTrue(app.fx.playing(effect))
        self.wait(app, effect.total * 2 + 0.2)
        self.assertFalse(app.fx.playing(effect))
        self.assertTrue(page.state["slow"])

    def test_small_screens(self):
        for size in ((40, 12), (1, 1), (2, 2)):
            for kind, cls in demolish.EFFECTS + (("build", demolish.Build),):
                with self.subTest(size=size, kind=kind):
                    app = self.build(size)
                    before = _frame(app)
                    effect = app.fx.play(cls())
                    self.wait(app, 0.3)
                    _frame(app)
                    self.wait(app, effect.total)
                    self.assertFalse(app.fx.playing(effect))
                    self.assertEqual(_cells(_frame(app)), _cells(before))


# --------------------------------------------------------------------------- #
class InputTests(_Case):
    def test_a_key_ends_it_and_goes_no_further(self):
        for key in ("ENTER", "x", "ESC", "F2"):
            with self.subTest(key=key):
                app = self.build()
                page = app.current_page()
                before = _frame(app)
                self.assertIs(app.focused(), page.buttons[0])
                effect = page.play(app, 0)
                self.wait(app, 0.5)
                app._dispatch(key)
                self.assertFalse(app.fx.playing(effect))
                self.assertEqual(app.fx.effects, ())             # Enter did not start another
                self.assertIs(app.current_page(), page)          # Esc and F2 did not leave
                self.assertEqual(_cells(_frame(app)), _cells(before))
                app._dispatch("ENTER")                           # and now keys work again
                self.assertTrue(page.playing(app))

    def test_a_click_ends_it_and_its_release_is_spent(self):
        app = self.build()
        page = app.current_page()
        effect = page.play(app, KINDS.index("melt"))
        self.wait(app, 0.4)
        b = page.buttons[1]
        app._dispatch(("MOUSE_DOWN", b.x + 2, b.y, 0))
        self.assertFalse(app.fx.playing(effect))
        self.assertEqual(app.fx.effects, ())
        app._dispatch(("MOUSE_UP", b.x + 2, b.y, 0))
        self.assertEqual(app.fx.effects, ())
        app._dispatch(("MOUSE_DOWN", b.x + 2, b.y, 0))           # a click with nothing playing
        app._dispatch(("MOUSE_UP", b.x + 2, b.y, 0))
        self.assertIsInstance(page.effect, demolish.Burst)

    def test_a_burst_comes_from_the_focused_button(self):
        app = self.build()
        page = app.current_page()
        app.move_focus(1)
        b = page.buttons[1]
        self.assertIs(app.focused(), b)
        app._dispatch("ENTER")
        self.assertEqual(page.effect.origin, (b.x + b.w // 2, b.y))


class PageTests(_Case):
    def test_the_page_builds_itself_from_falling_cells(self):
        app = demo.build(SIZE[0], SIZE[1], static=True, page="demolish")
        page = app.current_page()
        self.assertIsNone(page.effect)                          # static: nothing plays
        self.assertEqual(app.fx.effects, ())
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        app.pm.refresh()
        effect = page.effect
        self.assertIsInstance(effect, demolish.Build)
        app.on_tick()
        start = _frame(app)
        self.assertEqual(effect.rect, app.page_rect())
        self.assertEqual(start.row(1).strip(), "")               # every cell still above
        self.assertEqual(start.row(5).strip(" \u00b7"), "")
        self.assertIn("Features", start.row(0))                  # the menu row stands
        self.assertIn("Esc", start.row(SIZE[1] - 1))             # and the status row
        got = self.wait(app, 1.5)
        self.assertFalse(app.fx.playing(effect))
        self.assertEqual(got[-5:], [False] * 5)
        self.assertLessEqual(effect.total, 1.2 + 1e-9)
        app.pm.refresh()
        self.assertIsNone(page.effect)                          # only the first time

    def test_leave_gives_back_what_the_page_took(self):
        for when in (0.3, 5.0):
            with self.subTest(left_after=when):
                app = demo.build(SIZE[0], SIZE[1], static=True, page="home")
                app.static = False
                app.idle_seconds = None
                app.clock = lambda: self.now[0]
                app.hover = "auto"
                _frame(app)
                before = _hooks(app)
                app.open("demolish")
                self.assertNotEqual(_hooks(app), before)
                self.wait(app, when)
                app.open("home")
                self.assertEqual(_hooks(app), before)
                self.assertEqual(app.fx.effects, ())

    def test_still_means_silent(self):
        _app, nbytes, composed = idle_run("demolish")
        self.assertEqual(nbytes, 0)
        self.assertEqual(composed, 0)

    def test_the_page(self):
        self.assertEqual((demolish.PAGE.id, demolish.PAGE.order), ("demolish", 100))
        self.assertEqual(demo.registry.discover().find("demolish").section, "lab")
        self.assertEqual(KINDS, ["collapse", "burst", "vortex", "melt", "quake"])
        app = demo.build(*SIZE, static=True, page="demolish")
        text = _frame(app).text()
        for word in ("Collapse", "Burst", "Vortex", "Melt", "Quake", "Slow motion"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
