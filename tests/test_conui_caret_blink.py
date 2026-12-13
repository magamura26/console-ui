"""
App.caret_blink: the drawn caret of a text field goes on and off with time,
restarts "on" at every input, and is steady when the setting is 0.
"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import App                          # noqa: E402
from console_ui import app as app_mod               # noqa: E402
from console_ui.widgets import Button, TextInput    # noqa: E402
from console_ui.widgets_layout import Flex          # noqa: E402


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class CaretBlinkTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patcher = mock.patch.object(app_mod.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _app(self, nested=False):
        app = App(cols=40, rows=10)
        field = TextInput(2, 2, w=20, value="abc")
        if nested:
            app.add(Flex(0, 1, 40, 8, orientation="v",
                         children=[Button(0, 0, "Go"), field]))
        else:
            app.add(field)
        app._compose(app.screen)
        app._focus_widget(field)
        return app, field

    def _caret_bg(self, app):
        scr = app.screen
        app._compose(scr)
        x, y = scr.cursor
        return scr.bg[scr._i(x, y)]

    def _tick(self, app, dt, had_input=False):
        self.clock.now += dt
        app._tick_caret(had_input)

    def test_off_by_default_the_caret_is_steady(self):
        app, _ = self._app()
        self.assertEqual(App.caret_blink, 0.0)
        for _ in range(6):
            self._tick(app, 0.4)
            self.assertEqual(self._caret_bg(app), "accent")

    def test_it_goes_off_and_on_again(self):
        app, _ = self._app()
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        self.assertEqual(self._caret_bg(app), "accent")
        self._tick(app, 0.6)
        self.assertNotEqual(self._caret_bg(app), "accent")
        self.assertFalse(app.screen.caret_on)
        self._tick(app, 0.5)
        self.assertEqual(self._caret_bg(app), "accent")

    def test_the_text_under_the_caret_shows_while_it_is_off(self):
        app, field = self._app()
        field.caret = 1
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        self._tick(app, 0.6)
        scr = app.screen
        app._compose(scr)
        x, y = scr.cursor
        self.assertEqual(scr.ch[scr._i(x, y)], "b")
        self.assertEqual(scr.bg[scr._i(x, y)], "inputBg")

    def test_input_restarts_it_in_the_on_half(self):
        app, _ = self._app()
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        self._tick(app, 0.6)
        self.assertFalse(app.screen.caret_on)
        self._tick(app, 0.1, had_input=True)
        self.assertEqual(self._caret_bg(app), "accent")
        self._tick(app, 0.4)                     # 0.4 s after the key: still on
        self.assertEqual(self._caret_bg(app), "accent")

    def test_switching_it_off_brings_the_caret_back(self):
        app, _ = self._app()
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        self._tick(app, 0.6)
        app.caret_blink = 0
        self._tick(app, 0.01)
        self.assertEqual(self._caret_bg(app), "accent")

    def test_a_field_inside_a_layout_blinks_too(self):
        app, _ = self._app(nested=True)
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        self.assertEqual(self._caret_bg(app), "accent")
        self._tick(app, 0.6)
        self.assertNotEqual(self._caret_bg(app), "accent")

    def test_the_parked_cursor_does_not_move_with_the_phase(self):
        app, _ = self._app()
        app.caret_blink = 0.5
        self._tick(app, 0.0)
        app._compose(app.screen)
        on_at = app.screen.cursor
        self._tick(app, 0.6)
        app._compose(app.screen)
        self.assertEqual(app.screen.cursor, on_at)


class ReadTimeoutTests(unittest.TestCase):
    """The loop's read ends at the next flip, and is never made longer."""

    def setUp(self):
        self.clock = Clock()
        patcher = mock.patch.object(app_mod.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = App(cols=40, rows=10)

    def test_without_blinking_the_timeout_is_the_tick(self):
        self.assertEqual(self.app._read_timeout(), self.app.tick_interval)

    def test_the_read_ends_when_the_flip_is_due(self):
        app = self.app
        app.caret_blink = 0.5
        app._tick_caret()                        # phase starts at 100.0
        self.clock.now = 100.35
        self.assertAlmostEqual(app._read_timeout(), 0.15)
        self.clock.now = 100.9                   # second phase, 0.1 s left
        self.assertAlmostEqual(app._read_timeout(), 0.1)

    def test_a_far_flip_leaves_the_tick_alone(self):
        app = self.app
        app.caret_blink = 0.5
        app._tick_caret()
        self.clock.now = 100.05
        self.assertEqual(app._read_timeout(), app.tick_interval)

    def test_it_never_asks_for_a_zero_wait(self):
        app = self.app
        app.caret_blink = 0.5
        app._tick_caret()
        self.clock.now = 100.4999
        self.assertEqual(app._read_timeout(), app.CARET_MIN_WAIT)

    def test_an_animation_still_gets_its_shorter_interval(self):
        app = self.app
        app.caret_blink = 0.5
        app._tick_caret()
        app._animating = True
        self.clock.now = 100.1
        self.assertEqual(app._read_timeout(), app.ANIM_INTERVAL)

    def test_flips_land_on_the_half_second(self):
        app = self.app
        app.caret_blink = 0.5
        app._tick_caret()
        flips, was = [], app.screen.caret_on
        while self.clock.now < 103.0:
            self.clock.now += app._read_timeout()     # an idle read
            app._tick_caret()
            if app.screen.caret_on != was:
                was = app.screen.caret_on
                flips.append(round(self.clock.now - 100.0, 3))
        self.assertEqual(flips, [0.5, 1.0, 1.5, 2.0, 2.5, 3.0])


class RealLoopTests(unittest.TestCase):
    """Both loops wake for the flip: with a 5 s tick the caret still blinks."""

    PERIOD = 0.1

    def _app(self):
        from console_ui.transport import PipeTransport
        tp = PipeTransport(40, 10)
        app = App(cols=40, rows=10, transport=tp)
        app.intro = None
        app.tick_interval = 5.0
        app.caret_blink = self.PERIOD
        field = app.add(TextInput(2, 2, w=20, value="abc"))
        app._focus_widget(field)
        flips, state = [], {"on": True, "t0": None}

        def tick():
            now = time.monotonic()
            if state["t0"] is None:
                state["t0"] = now
            if app.screen.caret_on != state["on"]:
                state["on"] = app.screen.caret_on
                flips.append(now - state["t0"])
            if len(flips) >= 4 or now - state["t0"] > 3.0:
                app.quit()
        app.on_tick = tick
        return app, flips

    def _check(self, flips):
        self.assertGreaterEqual(len(flips), 4)       # a 5 s tick alone gives none
        gaps = [b - a for a, b in zip(flips, flips[1:])]
        for gap in gaps:
            self.assertAlmostEqual(gap, self.PERIOD, delta=0.06)

    def test_run_blinks_on_time(self):
        app, flips = self._app()
        app.run()
        self._check(flips)

    def test_run_async_blinks_on_time(self):
        import asyncio
        app, flips = self._app()
        asyncio.run(app.run_async())
        self._check(flips)


if __name__ == "__main__":
    unittest.main()
