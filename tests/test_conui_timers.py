"""
U1.3: ``App.call_later`` / ``call_every`` and their cancel handle.

* A timer fires close to its due time on an idle loop (measured), without a
  tick: the read waits exactly until the earliest timer;
* with no timers ``_read_timeout`` and the number of loop passes are what
  they were;
* call_every repeats without drift, skips (does not burst) when the loop
  falls behind, and cancel() works from outside and from the callback;
* a timer added by a timer's callback runs in a later pass;
* callbacks run on the loop thread.
"""
import os
import sys
import threading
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

from console_ui import keyboard  # noqa: E402
from console_ui.app import App, TimerHandle  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_conui_readers import NATIVE, PipeTty, _RawStub  # noqa: E402


def _app(tp):
    app = App(transport=tp, cols=40, rows=10)
    app.caret_blink = 0
    app.intro_fade = False
    return app


class TimerLoopBase:
    def make_transport(self):
        raise NotImplementedError

    #: Allowed lateness of a timer on an idle loop. POSIX select wakes
    #: within about a millisecond; a Windows lock wait is as coarse as the
    #: system timer (15.6 ms by default).
    LATE = 0.005 if sys.platform != "win32" else 0.05

    def setUp(self):
        self.tp = self.make_transport()
        self.patch = mock.patch.object(keyboard, "RawMode", _RawStub)
        self.patch.start()
        self.app = _app(self.tp)

    def tearDown(self):
        self.patch.stop()
        close = getattr(self.tp, "close", None)
        if close is not None:
            close()

    def _guard(self, secs=5.0):
        t = threading.Timer(secs, lambda: self.app.post(self.app.quit))
        t.daemon = True
        t.start()
        return t

    def test_fires_on_time_on_an_idle_loop(self):
        app = self.app
        app.tick_interval = 10.0          # no tick to lean on
        late = []
        threads = []
        delays = [0.05, 0.08, 0.11, 0.13, 0.17, 0.2, 0.23]
        t0 = time.monotonic()

        def fire(due):
            late.append(time.monotonic() - due)
            threads.append(threading.current_thread())
            if len(late) == len(delays):
                app.quit()
        for d in delays:
            app.call_later(d, fire, t0 + d)
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual(len(late), len(delays))
        self.assertTrue(all(t is threading.main_thread() for t in threads))
        late.sort()
        med = late[len(late) // 2]
        sys.stderr.write("\n[timers] lateness: median %.3f ms, max %.3f ms (%s)\n"
                         % (med * 1000, late[-1] * 1000, type(self).__name__))
        self.assertGreaterEqual(late[0], -0.0005)     # never early
        self.assertLess(med, self.LATE)

    def test_idle_app_wakes_only_when_a_timer_is_due(self):
        app = self.app
        app.tick_interval = 10.0
        passes = [0]

        def on_tick():
            passes[0] += 1
        app.on_tick = on_tick
        app.call_later(0.3, app.quit)
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertLessEqual(passes[0], 4)

    def test_call_every_repeats_and_cancels_itself(self):
        app = self.app
        app.tick_interval = 10.0
        times = []
        handle = []

        def beat():
            times.append(time.monotonic())
            if len(times) == 5:
                handle[0].cancel()
                app.call_later(0.1, app.quit)
        handle.append(app.call_every(0.03, beat))
        guard = self._guard()
        t0 = time.monotonic()
        app.run()
        guard.cancel()
        self.assertEqual(len(times), 5)
        self.assertTrue(handle[0].cancelled)
        # no drift: the 5th beat is due at 0.15 s
        self.assertLess(times[-1] - t0, 0.15 + 0.05)

    def test_cancel_before_due(self):
        app = self.app
        app.tick_interval = 0.02
        ran = []
        h = app.call_later(0.05, ran.append, 1)
        h.cancel()
        app.call_later(0.15, app.quit)
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual(ran, [])

    def test_falling_behind_skips_instead_of_bursting(self):
        app = self.app
        app.tick_interval = 10.0
        beats = []

        def beat():
            beats.append(time.monotonic())
            if len(beats) == 1:
                time.sleep(0.25)         # the loop is stuck for 5 intervals
            if len(beats) == 3:
                app.quit()
        app.call_every(0.05, beat)
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual(len(beats), 3)
        # after the stall: one interval apart again, not back to back
        self.assertGreater(beats[2] - beats[1], 0.03)

    def test_timer_added_by_a_timer_runs_in_a_later_pass(self):
        app = self.app
        app.tick_interval = 10.0
        passes = [0]
        seen = []

        def on_tick():
            passes[0] += 1
        app.on_tick = on_tick

        def second():
            seen.append(("second", passes[0]))
            app.quit()

        def first():
            seen.append(("first", passes[0]))
            app.call_later(0, second)
        app.call_later(0.02, first)
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual([s[0] for s in seen], ["first", "second"])
        self.assertGreater(seen[1][1], seen[0][1])


class PipeTimers(TimerLoopBase, unittest.TestCase):
    def make_transport(self):
        return PipeTransport(40, 10)


@unittest.skipUnless(NATIVE, "POSIX TtyTransport")
class TtyTimers(TimerLoopBase, unittest.TestCase):
    def make_transport(self):
        return PipeTty()


class Units(unittest.TestCase):
    def test_read_timeout_without_timers_is_unchanged(self):
        app = _app(PipeTransport(40, 10))
        app.tick_interval = 0.2
        self.assertEqual(app._read_timeout(), 0.2)

    def test_read_timeout_ends_at_the_earliest_timer(self):
        app = _app(PipeTransport(40, 10))
        app.tick_interval = 5.0
        app.call_later(3.0, lambda: None)
        h = app.call_later(0.5, lambda: None)
        self.assertLessEqual(app._read_timeout(), 0.5)
        self.assertGreater(app._read_timeout(), 0.4)
        h.cancel()
        self.assertGreater(app._read_timeout(), 2.9)

    def test_handle(self):
        app = _app(PipeTransport(40, 10))
        h = app.call_later(1, print)
        self.assertIsInstance(h, TimerHandle)
        self.assertFalse(h.cancelled)
        self.assertIn("due", repr(h))
        h.cancel()
        h.cancel()
        self.assertTrue(h.cancelled)

    def test_one_shot_is_cancelled_after_it_ran(self):
        app = _app(PipeTransport(40, 10))
        h = app.call_later(0, lambda: None)
        app._run_timers()
        self.assertTrue(h.cancelled)
        self.assertEqual(app._timers, [])

    def test_call_every_needs_a_positive_interval(self):
        app = _app(PipeTransport(40, 10))
        for bad in (0, -1):
            with self.assertRaises(ValueError):
                app.call_every(bad, print)


if __name__ == "__main__":
    unittest.main()
