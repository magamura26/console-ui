"""
The demo's screensaver (demo/saver.py): when it starts and when it may not,
what wakes it and what becomes of that event, what it draws, and that every
hook it takes is given back.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import contextlib
import io
import os
import sys
import time
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Button, Label  # noqa: E402
from demo import saver, tour  # noqa: E402
from demo.app import DemoApp  # noqa: E402
from demo.kit import bigtext  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.kit.shader import EFFECTS  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (100, 30)
NOON = time.struct_time((2026, 1, 2, 12, 34, 56, 4, 2, 0))


class Clicky(DemoPage):
    """A page with one button that counts its presses."""

    tick_interval = 0.5

    def content(self, app):
        x, y, _, _ = app.page_rect()
        self.pressed = getattr(self, "pressed", 0)
        self.button = Button(x + 2, y + 1, "Press me", on_activate=self.press)
        return [self.button, Label(x + 2, y + 3, "clicky content")]

    def press(self, app):
        self.pressed += 1


def _registry():
    return Registry([
        PageInfo("clicky", section="features", order=1, title="Clicky page",
                 blurb="One button", factory=Clicky),
        PageInfo("other", section="features", order=2, title="Other page",
                 blurb="Another", factory=Clicky),
    ])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


class _Case(unittest.TestCase):
    PAGE = None

    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]
        self.app = self.build()
        self.saver = self.app.saver

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, page=None, reg=None, size=SIZE):
        """The demo in front of a person, on a clock the test moves."""
        app = demo.build(size[0], size[1], static=True, page=page or self.PAGE,
                         registry=_registry() if reg is None else reg)
        app.static = False
        app.clock = lambda: self.now[0]
        _frame(app)
        app.saver.touch()                   # it was built on another clock
        app.saver.tick()
        return app

    def wait(self, seconds, app=None, step=1.0):
        """Let ``seconds`` pass, one tick per ``step``."""
        app = self.app if app is None else app
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            app.on_tick()

    def sleep(self):
        """Wait until the saver shows."""
        self.wait(self.app.idle_seconds)
        self.assertTrue(self.saver.showing)


# --------------------------------------------------------------------------- #
class WhenTests(_Case):
    def test_build_installs_one_saver(self):
        self.assertIsInstance(self.saver, saver.Saver)
        self.assertIs(saver.of(self.app), self.saver)
        self.assertIs(saver.install(self.app), self.saver)        # again: the same one
        self.assertEqual(DemoApp.idle_seconds, saver.IDLE_SECONDS)
        self.assertEqual(DemoApp.idle_seconds, 60.0)

    def test_it_starts_after_the_idle_time_and_not_before(self):
        self.wait(59.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_a_key_or_a_mouse_event_starts_the_time_again(self):
        self.wait(50.0)
        self.app._dispatch("DOWN")
        self.wait(50.0)
        self.assertFalse(self.saver.showing)
        self.app._dispatch(("MOUSE_WHEEL_DOWN", 5, 5, 0))
        self.wait(59.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_idle_seconds_sets_the_time(self):
        self.app.idle_seconds = 5
        self.wait(4.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_none_disables_it(self):
        for off in (None, 0):
            self.app.idle_seconds = off
            self.wait(300.0)
            self.assertFalse(self.saver.showing)
            self.assertFalse(self.saver.allowed())

    def test_a_static_app_never_shows_it(self):
        app = demo.build(*SIZE, static=True, registry=_registry())
        self.assertFalse(app.saver.allowed())
        for _ in range(500):
            app.on_tick()
        self.assertFalse(app.saver.showing)
        # and one that turns static while it shows stops showing it
        self.sleep()
        self.app.static = True
        self.app.on_tick()
        self.assertFalse(self.saver.showing)

    def test_not_while_the_tour_plays(self):
        steps = [tour.Step("wait", 500.0)]
        playing = tour.Tour(self.app, steps).start()
        self.wait(120.0, step=0.5)
        self.assertFalse(self.saver.showing)
        playing.stop()
        self.wait(59.0)
        self.assertFalse(self.saver.showing)                      # the time starts at the stop
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_not_while_a_dialog_is_open(self):
        self.app.overlay = lambda scr: None
        self.wait(120.0)
        self.assertFalse(self.saver.showing)
        self.app.overlay = None
        self.wait(59.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)
        # a dialog that opens under it (a worker's message box) ends it
        self.app.overlay = lambda scr: None
        self.app.on_tick()
        self.assertFalse(self.saver.showing)
        self.app.overlay = None

    def test_not_in_a_recording(self):
        self.app.recording = True
        self.wait(120.0)
        self.assertFalse(self.saver.showing)

    def test_a_loop_that_stood_still_is_not_an_idle_viewer(self):
        self.wait(10.0)
        self.now[0] += 3600.0                                     # suspended for an hour
        self.app.on_tick()
        self.assertFalse(self.saver.showing)
        self.wait(59.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_the_recorder_turns_it_off(self):
        seen = []

        def steps(app):
            seen.append(app)
            return [tour.Step("wait", 1.0)]

        path = os.path.join(REPO, "tests", "_saver_cast.tmp")
        try:
            tour.record_cast(path, size=(80, 24), steps=steps, registry=_registry())
        finally:
            if os.path.exists(path):
                os.remove(path)
        self.assertIsNone(seen[0].idle_seconds)
        self.assertFalse(seen[0].saver.showing)

    def test_no_saver_on_the_command_line(self):
        made = []

        def run(app):
            made.append(app)

        for argv, want in ((["--no-saver"], None), ([], 60.0)):
            with mock.patch.object(DemoApp, "run", run), \
                    contextlib.redirect_stdout(io.StringIO()):
                demo.main(argv)
            self.assertEqual(made[-1].idle_seconds, want, argv)
            self.assertIsNotNone(made[-1].saver)


# --------------------------------------------------------------------------- #
class WakeTests(_Case):
    PAGE = "clicky"

    def test_a_key_wakes_it_and_is_spent(self):
        app, page = self.app, self.app.current_page()
        self.assertIs(app.focused(), page.button)
        self.sleep()
        app._dispatch("ENTER")
        self.assertFalse(self.saver.showing)
        self.assertEqual(page.pressed, 0)                         # the key pressed nothing
        self.assertIs(app.current_page(), page)
        self.assertIs(app.focused(), page.button)
        app._dispatch("ENTER")
        self.assertEqual(page.pressed, 1)                         # the next one does

    def test_the_demo_keys_are_spent_too(self):
        app, page = self.app, self.app.current_page()
        for key in ("ESCAPE", "F2", "ALT_RIGHT", "CTRL_P", "F10", "TAB"):
            with self.subTest(key=key):
                self.sleep()
                app._dispatch(key)
                self.assertFalse(self.saver.showing)
                self.assertIs(app.current_page(), page)
                self.assertIsNone(app.overlay)
                self.assertIs(app.focused(), page.button)

    def test_ctrl_q_wakes_it_and_still_quits(self):
        self.sleep()
        with mock.patch.object(self.app, "quit") as quit_:
            self.app._dispatch("CTRL_Q")
        self.assertFalse(self.saver.showing)
        quit_.assert_called_once_with()

    def test_a_click_wakes_it_and_reaches_no_widget(self):
        app, page = self.app, self.app.current_page()
        x, y = page.button.x + 1, page.button.y
        self.sleep()
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        self.assertFalse(self.saver.showing)
        app._dispatch(("MOUSE_DRAG", x + 1, y, 0))
        app._dispatch(("MOUSE_UP", x + 1, y, 0))
        self.assertEqual(page.pressed, 0)
        self.assertIs(app.mouse_capture, self.saver.watch)       # the release link is gone
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y, 0))
        self.assertEqual(page.pressed, 1)

    def test_a_press_without_a_release_swallows_nothing_else(self):
        app, page = self.app, self.app.current_page()
        x, y = page.button.x + 1, page.button.y
        self.sleep()
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_DOWN", x, y, 0))                    # no release in between
        app._dispatch(("MOUSE_UP", x, y, 0))
        self.assertEqual(page.pressed, 1)
        self.assertIs(app.mouse_capture, self.saver.watch)

    def test_wheel_and_motion_wake_it(self):
        for ev in (("MOUSE_WHEEL_UP", 3, 3, 0), ("MOUSE_MOVE", 3, 3, 0), ("MOUSE_UP", 3, 3, 0)):
            with self.subTest(ev=ev[0]):
                self.sleep()
                self.app._dispatch(ev)
                self.assertFalse(self.saver.showing)
                self.assertIs(self.app.mouse_capture, self.saver.watch)

    def test_it_comes_back_after_another_idle_time(self):
        self.sleep()
        self.app._dispatch("x")
        self.wait(59.0)
        self.assertFalse(self.saver.showing)
        self.wait(1.0)
        self.assertTrue(self.saver.showing)

    def test_through_the_real_loop(self):
        app, page = self.app, self.app.current_page()
        self.sleep()
        harness = Harness(app, size=SIZE)
        frames = harness.run([[], ["ENTER"], ["ENTER"]])
        self.assertIsNone(frames[0].find("clicky content"))       # the scene covers the page
        self.assertIsNotNone(frames[-1].find("clicky content"))
        self.assertEqual(page.pressed, 1)


# --------------------------------------------------------------------------- #
class HookTests(_Case):
    PAGE = "clicky"

    def hooks(self):
        app = self.app
        return (app.mouse_capture, app.before_draw, app.after_draw, app.key_capture,
                app.on_escape, app.overlay, app.capture_modals, app.tick_interval)

    def test_stop_gives_back_every_hook(self):
        before = self.hooks()
        self.assertIs(before[0], self.saver.watch)
        self.assertEqual(before[7], 0.5)                          # the page's own rate
        self.sleep()
        during = self.hooks()
        self.assertIsNot(during[0], before[0])
        self.assertIsNotNone(during[1])
        self.assertIsNotNone(during[2])
        self.assertEqual(during[7], saver.TICK)
        self.app._dispatch("x")
        self.assertEqual(self.hooks(), before)
        for _ in range(3):                                        # and again and again
            self.sleep()
            self.saver.stop()
            self.saver.stop()
            self.assertEqual(self.hooks(), before)

    def test_uninstall_leaves_the_app_as_it_was_built(self):
        plain = DemoApp(*SIZE, static=True)
        self.sleep()
        saver.uninstall(self.app)
        self.assertIsNone(self.app.saver)
        self.assertIs(self.app.mouse_capture, plain.mouse_capture)
        self.assertIs(self.app.before_draw, plain.before_draw)
        self.assertIs(self.app.after_draw, plain.after_draw)
        self.wait(300.0)                                          # ticks without one: fine
        self.app._dispatch("x")

    def test_what_was_in_the_chains_is_still_called(self):
        app, calls = self.app, []
        saver.uninstall(app)
        app.before_draw = lambda a, scr: calls.append("before")
        app.after_draw = lambda a, scr: calls.append("after")
        app.mouse_capture = lambda a, ev: calls.append(ev[0]) or ev
        mine = (app.before_draw, app.after_draw, app.mouse_capture)
        self.saver = saver.install(app)
        self.sleep()
        _frame(app)
        self.assertEqual(calls, ["before", "after"])
        app._dispatch(("MOUSE_WHEEL_UP", 1, 1, 0))                # wakes: goes no further
        self.assertEqual(calls, ["before", "after"])
        app._dispatch(("MOUSE_WHEEL_UP", 1, 1, 0))
        self.assertEqual(calls, ["before", "after", "MOUSE_WHEEL_UP"])
        self.assertEqual((app.before_draw, app.after_draw), mine[:2])
        saver.uninstall(app)
        self.assertEqual((app.before_draw, app.after_draw, app.mouse_capture), mine)

    def test_a_link_put_in_front_keeps_the_chain_whole(self):
        """Something chains its own hooks while the saver shows: the saver's
        links cannot leave from the middle, so they pass everything on and
        leave when they are the head again."""
        app, seen = self.app, []
        self.sleep()
        held = (app.after_draw, app.mouse_capture)

        def front_draw(a, scr):
            held[0](a, scr)

        def front_mouse(a, ev):
            seen.append(ev[0])
            return held[1](a, ev)

        app.after_draw, app.mouse_capture = front_draw, front_mouse
        app._dispatch("x")
        self.assertFalse(self.saver.showing)
        frame = _frame(app)
        self.assertIsNotNone(frame.find("clicky content"))        # nothing is drawn over it
        page = app.current_page()
        x, y = page.button.x + 1, page.button.y
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y, 0))
        self.assertEqual(page.pressed, 1)                         # and the mouse still arrives
        self.assertEqual(seen, ["MOUSE_DOWN", "MOUSE_UP"])
        app.after_draw, app.mouse_capture = held                  # the front leaves
        _frame(app)
        app._dispatch(("MOUSE_MOVE", 1, 1, 0))
        self.assertIsNone(app.after_draw)
        self.assertIs(app.mouse_capture, self.saver.watch)

    def test_navigation_is_where_it_was(self):
        app = self.app
        app._dispatch("ALT_RIGHT")
        self.assertEqual(app.nav.current_id(), "other")
        self.sleep()
        app._dispatch("x")
        self.assertEqual(app.nav.current_id(), "other")
        app._dispatch("ESCAPE")
        self.assertEqual(app.nav.current_id(), "clicky")


# --------------------------------------------------------------------------- #
class DrawTests(_Case):
    PAGE = "clicky"

    def shown(self, app=None):
        with mock.patch("demo.kit.sim.time.localtime", return_value=NOON):
            return _frame(self.app if app is None else app)

    def test_the_scene_covers_the_whole_screen(self):
        self.sleep()
        frame = self.shown()
        for text in ("clicky content", "Press me", "Clicky page", "Ctrl+Q"):
            self.assertIsNone(frame.find(text), text)
        blocks = sum(row.count("▀") for row in (frame.row(y) for y in range(SIZE[1])))
        self.assertGreater(blocks, SIZE[0] * SIZE[1] * 0.75)
        for y in (0, SIZE[1] - 1):                                # menu bar and status row too
            self.assertGreater(frame.row(y).count("▀"), SIZE[0] // 2, y)
        self.assertIsNotNone(frame.find(i18n.t("demo.shell.saver.hint")))

    def test_the_time_stands_in_block_letters(self):
        self.sleep()
        self.assertEqual(self.saver.text(), "%02d:%02d" % time.localtime()[3:5])
        with mock.patch("demo.kit.sim.time.localtime", return_value=NOON):
            self.assertEqual(self.saver.text(), "12:34")
        frame = self.shown()
        want = bigtext.render("12:34")
        _hx, hy = frame.find(i18n.t("demo.shell.saver.hint"))
        top = hy - bigtext.ROWS                                   # the letters end above the hint
        col = min(frame.row(top + r).index("█") - want[r].index("█")
                  for r in range(bigtext.ROWS) if "█" in want[r])
        inked = 0
        for r in range(bigtext.ROWS):
            for k, ch in enumerate(want[r]):
                if ch != " ":
                    self.assertEqual(frame.row(top + r)[col + k], ch, (r, k))
                    self.assertEqual(frame.cell(col + k, top + r)[1], "#ffffff")
                    inked += 1
        self.assertGreater(inked, 40)

    def test_the_banner_drifts(self):
        self.sleep()
        spots = set()
        for _ in range(8):
            spots.add(self.shown().find(i18n.t("demo.shell.saver.hint")))
            self.wait(4.0)
        self.assertTrue(self.saver.showing)
        self.assertGreater(len(spots), 4)
        for x, y in spots:
            self.assertTrue(0 <= x < SIZE[0] and 0 <= y < SIZE[1])

    def test_the_letters_read_on_the_scene(self):
        from console_ui.themes import contrast
        self.sleep()
        frame = self.shown()
        x, y = frame.find(i18n.t("demo.shell.saver.hint"))
        _ch, fg, bg, _at = frame.cell(x, y)
        self.assertGreater(contrast(fg, bg), 3.0)

    def test_the_scenes_take_turns(self):
        names = self.saver.effect_names()
        self.assertEqual(names, sorted(EFFECTS))
        self.assertGreaterEqual(len(names), 2)
        got = [self.saver.effect_name(n * saver.EFFECT_SECONDS + 1.0) for n in range(len(names) + 1)]
        self.assertEqual(got, names + names[:1])
        self.sleep()
        first = self.shown()
        self.wait(saver.EFFECT_SECONDS)
        second = self.shown()
        self.assertNotEqual(first.fg, second.fg)
        self.assertEqual(self.saver._name, names[1])

    def test_every_tick_asks_for_a_frame(self):
        self.sleep()
        one = self.shown()
        with mock.patch.object(self.app, "invalidate") as again:
            self.wait(0.3, step=0.1)
        self.assertEqual(again.call_count, 3)
        self.assertNotEqual(one.fg, self.shown().fg)

    def test_pictures_of_the_terminal_are_off_under_it(self):
        self.sleep()
        self.shown()
        self.assertFalse(self.app.screen.graphics_enabled)
        self.app._dispatch("x")
        self.shown()
        self.assertTrue(self.app.screen.graphics_enabled)

    def test_small_screens(self):
        for size in ((40, 12), (24, 6), (8, 3), (1, 1)):
            with self.subTest(size=size):
                app = self.build(size=size)
                self.wait(app.idle_seconds, app)
                self.assertTrue(app.saver.showing)
                frame = self.shown(app)
                self.assertEqual((frame.cols, frame.rows), size)
                if size == (40, 12):                              # room for block letters
                    self.assertIsNotNone(frame.find(i18n.t("demo.shell.saver.hint")))
                    self.assertIsNone(frame.find("12:34"))
                elif size[0] >= 8:
                    self.assertIsNotNone(frame.find("12:34"))     # the time as plain text
                app._dispatch("x")
                self.assertFalse(app.saver.showing)

    def test_every_theme(self):
        from console_ui.themes import THEMES
        self.sleep()
        for key in sorted(THEMES):
            with self.subTest(theme=key):
                self.app.set_theme(key)
                self.wait(0.1, step=0.1)
                frame = self.shown()
                self.assertIsNotNone(frame.find(i18n.t("demo.shell.saver.hint")))
        self.assertTrue(self.saver.showing)


# --------------------------------------------------------------------------- #
class NestedTests(_Case):
    def test_the_demo_inside_the_demo_never_starts_its_own(self):
        from demo import registry
        app = self.build(page="inception", reg=registry.discover())
        inner = app.current_page().view.inner
        self.assertIsInstance(inner, DemoApp)
        self.assertIsNotNone(inner.saver)
        self.assertFalse(inner.saver.allowed())
        self.wait(59.0, app)
        _frame(app)
        self.assertFalse(app.saver.showing)
        self.assertFalse(inner.saver.showing)
        self.wait(1.0, app)
        self.assertTrue(app.saver.showing)                        # the outer one does
        for _ in range(5):
            self.wait(1.0, app)
            _frame(app)
            inner.on_tick()
        self.assertFalse(inner.saver.showing)
        self.assertIsNone(inner.after_draw)
        app._dispatch("x")
        self.assertFalse(app.saver.showing)
        self.assertIs(app.current_page().view.inner, inner)       # the same inner demo

    def test_the_preview_on_home_never_starts_one(self):
        from demo import registry
        app = self.build(reg=registry.discover())
        self.wait(30.0, app)
        _frame(app)
        inner = app.home.preview.view.inner
        self.assertIsInstance(inner, DemoApp)
        self.assertFalse(inner.saver.allowed())
        self.wait(40.0, app)
        self.assertTrue(app.saver.showing)
        self.assertFalse(inner.saver.showing)


if __name__ == "__main__":
    unittest.main()
