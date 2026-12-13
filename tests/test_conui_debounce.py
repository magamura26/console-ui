"""
T2: ``set_timeout`` / ``set_interval`` aliases, ``debounce``, ``throttle``
(leading / trailing), cancel handles, thread-safe entry through ``post``.

* Fake clock (``time.monotonic`` patched, timers driven by
  ``App._run_timers``): exact firing times and arguments;
* a debounced call keeps one live timer however often it is called;
* real loop (``tick_interval = None``): a debounced search box fires once,
  after typing stops; calls from another thread run on the loop thread;
  ``call_later`` from another thread wakes a blocked loop on time.
"""
import os
import queue  # noqa: F401 - imported before time.monotonic is patched (queue keeps it)
import sys
import threading
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import app as app_mod  # noqa: E402
from console_ui.app import App, Debounced, Throttled, TimerHandle  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeClockBase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        p = mock.patch.object(app_mod.time, "monotonic", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.app = App(transport=PipeTransport(40, 10), cols=40, rows=10)
        self.calls = []

    def fn(self, *args, **kwargs):
        self.calls.append((round(self.clock.now - 1000.0, 3), args, kwargs))

    def at(self, t):
        """Advance the clock to ``t`` (seconds after the start) and run what
        is due, as loop passes would (a timer added by a timer runs in a
        later pass: run until nothing more is due)."""
        self.clock.now = 1000.0 + t
        while self.app._run_timers():
            pass

    def live(self):
        return sum(1 for _d, _s, h in self.app._timers if not h.cancelled)


class Aliases(FakeClockBase):
    def test_set_timeout_is_call_later(self):
        h = self.app.set_timeout(0.5, self.fn, 1)
        self.assertIsInstance(h, TimerHandle)
        self.assertIsNone(h.interval)
        self.at(0.49)
        self.assertEqual(self.calls, [])
        self.at(0.5)
        self.assertEqual(self.calls, [(0.5, (1,), {})])

    def test_set_interval_is_call_every(self):
        h = self.app.set_interval(0.25, self.fn)
        self.assertEqual(h.interval, 0.25)
        for t in (0.25, 0.5, 0.75):
            self.at(t)
        h.cancel()
        self.at(1.5)
        self.assertEqual([c[0] for c in self.calls], [0.25, 0.5, 0.75])
        with self.assertRaises(ValueError):
            self.app.set_interval(0, self.fn)


class DebounceTests(FakeClockBase):
    def test_fires_once_after_the_last_call(self):
        d = self.app.debounce(0.3, self.fn)
        self.assertIsInstance(d, Debounced)
        for t, v in ((0.0, "h"), (0.1, "he"), (0.2, "hel")):
            self.at(t)
            d(v, k=1)
            self.assertLessEqual(self.live(), 1)
        self.assertTrue(d.pending)
        self.at(0.3)                      # the first due time: re-armed
        self.assertEqual(self.calls, [])
        self.at(0.49)
        self.assertEqual(self.calls, [])
        self.at(0.5)
        self.assertEqual(self.calls, [(0.5, ("hel",), {"k": 1})])
        self.assertFalse(d.pending)
        self.at(2.0)
        self.assertEqual(len(self.calls), 1)

    def test_many_calls_keep_one_timer(self):
        d = self.app.debounce(0.3, self.fn)
        for i in range(500):
            self.at(i * 0.001)
            d(i)
        self.assertEqual(len(self.app._timers), 1)
        self.at(0.799)
        self.assertEqual(self.calls, [(0.799, (499,), {})])

    def test_cancel_and_flush(self):
        d = self.app.debounce(0.3, self.fn)
        d("a")
        d.cancel()
        self.assertFalse(d.pending)
        self.at(1.0)
        self.assertEqual(self.calls, [])
        d("b")
        self.at(1.1)
        d.flush()
        self.assertEqual(self.calls, [(1.1, ("b",), {})])
        self.at(2.0)
        self.assertEqual(len(self.calls), 1)
        d.flush()                          # nothing pending: no call
        self.assertEqual(len(self.calls), 1)

    def test_zero_delay_runs_on_the_next_pass(self):
        d = self.app.debounce(0, self.fn)
        d(1)
        d(2)
        self.at(0.0)
        self.assertEqual(self.calls, [(0.0, (2,), {})])
        with self.assertRaises(ValueError):
            self.app.debounce(-1, self.fn)


class ThrottleTests(FakeClockBase):
    def test_leading_and_trailing(self):
        th = self.app.throttle(0.3, self.fn)
        self.assertIsInstance(th, Throttled)
        th(1)                                   # leading: at once
        self.assertEqual(self.calls, [(0.0, (1,), {})])
        self.assertEqual(self.live(), 0)        # no timer for a lone call
        self.at(0.1)
        th(2)
        self.at(0.2)
        th(3)
        self.assertTrue(th.pending)
        self.at(0.29)
        self.assertEqual(len(self.calls), 1)
        self.at(0.3)                            # trailing, with the last args
        self.assertEqual(self.calls[-1], (0.3, (3,), {}))
        self.at(0.35)
        th(4)                                   # inside the trailing call's window
        self.assertEqual(len(self.calls), 2)
        self.at(0.6)
        self.assertEqual(self.calls[-1], (0.6, (4,), {}))
        self.at(1.5)
        th(5)                                   # window long over: leading
        self.assertEqual(self.calls[-1], (1.5, (5,), {}))
        self.assertEqual(len(self.calls), 4)

    def test_leading_only_drops_calls_inside_the_window(self):
        th = self.app.throttle(0.3, self.fn, trailing=False)
        th(1)
        self.at(0.1)
        th(2)
        self.assertFalse(th.pending)
        self.at(0.31)
        th(3)
        self.at(1.0)
        self.assertEqual(self.calls, [(0.0, (1,), {}), (0.31, (3,), {})])

    def test_trailing_only_runs_at_the_window_end(self):
        th = self.app.throttle(0.3, self.fn, leading=False)
        th(1)
        self.assertEqual(self.calls, [])
        self.at(0.1)
        th(2)
        self.at(0.3)
        self.assertEqual(self.calls, [(0.3, (2,), {})])
        self.at(0.4)
        th(3)                                    # inside the new window
        self.at(0.6)
        self.assertEqual(self.calls[-1], (0.6, (3,), {}))

    def test_cancel(self):
        th = self.app.throttle(0.3, self.fn)
        th(1)
        th(2)
        th.cancel()
        self.assertFalse(th.pending)
        self.at(1.0)
        self.assertEqual(len(self.calls), 1)
        th(3)                                    # window closed by cancel
        self.assertEqual(self.calls[-1], (1.0, (3,), {}))

    def test_needs_one_edge(self):
        with self.assertRaises(ValueError):
            self.app.throttle(0.3, self.fn, leading=False, trailing=False)


class RealLoop(unittest.TestCase):
    def _app(self):
        app = App(transport=PipeTransport(40, 10), cols=40, rows=10)
        app.tick_interval = None
        app.intro_fade = False
        return app

    def _guard(self, app, secs=5.0):
        t = threading.Timer(secs, lambda: app.post(app.quit))
        t.daemon = True
        t.start()
        return t

    def test_debounced_search_box_fires_once_after_typing_stops(self):
        app = self._app()
        queries = []
        search = app.debounce(0.25, lambda text: queries.append((text, time.monotonic())))

        class Box(TextInput):
            def on_key(self, key, a):
                r = TextInput.on_key(self, key, a)
                search(self.value)
                return r
        box = Box(2, 2, w=20)
        app.add(box)
        typed = {}

        def type_word():
            for ch in "hello":
                app.transport.feed(ch)
                time.sleep(0.05)
            typed["t"] = time.monotonic()
        t = threading.Thread(target=type_word, daemon=True)
        threading.Timer(0.2, t.start).start()
        threading.Timer(1.2, lambda: app.post(app.quit)).start()
        guard = self._guard(app)
        app.run()
        guard.cancel()
        self.assertEqual([q[0] for q in queries], ["hello"])
        late = queries[0][1] - typed["t"]
        self.assertGreater(late, 0.15)
        self.assertLess(late, 0.4)

    def test_calls_from_another_thread_run_on_the_loop_thread(self):
        app = self._app()
        seen = []
        d = app.debounce(0.05, lambda v: seen.append((v, threading.current_thread())))
        th = app.throttle(10.0, lambda v: seen.append(("t%d" % v, threading.current_thread())))

        def worker():
            for i in range(20):
                d(i)
                th(i)
            app.call_later(0.3, app.quit)       # from this thread too
        threading.Timer(0.2, worker).start()
        guard = self._guard(app)
        app.run()
        guard.cancel()
        self.assertEqual([s[0] for s in seen], ["t0", 19])
        self.assertTrue(all(s[1] is threading.main_thread() for s in seen))

    def test_call_later_from_a_thread_wakes_the_blocked_loop_on_time(self):
        app = self._app()
        got = {}

        def worker():
            got["due"] = time.monotonic() + 0.2
            app.set_timeout(0.2, lambda: (got.setdefault("ran", time.monotonic()),
                                         app.quit()))
        threading.Timer(0.2, worker).start()
        guard = self._guard(app)
        app.run()
        guard.cancel()
        late = got["ran"] - got["due"]
        self.assertGreaterEqual(late, -0.001)
        self.assertLess(late, 0.05 if sys.platform == "win32" else 0.01)

    def test_handle_cancelled_before_the_post_ran_never_fires(self):
        app = self._app()
        fired = []

        def worker():
            h = app.call_later(0.05, lambda: fired.append(1))
            h.cancel()
            app.call_later(0.3, app.quit)
        threading.Timer(0.1, worker).start()
        guard = self._guard(app)
        app.run()
        guard.cancel()
        self.assertEqual(fired, [])


if __name__ == "__main__":
    unittest.main()
