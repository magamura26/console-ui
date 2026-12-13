"""
T1: ``App.tick_interval = None`` (opt in): no idle tick, zero wake-ups when
nothing is due.

* An idle App with nothing scheduled makes no loop pass (PipeTransport on
  every platform, a pipe-backed TtyTransport on POSIX, which also proves
  that ``keyboard.pump_input(first_timeout=None)`` still wakes for post());
* everything the tick did gets a due time instead: the tooltip delay, a
  toast's expiry, the caret flip, the FPS indicator refresh, a reveal
  effect started by a handler, the size poll where no resize is reported;
  and each of them stops waking the loop once it has nothing left to do;
* EOF ends the app (the "EOF" event, and a read without a timeout that
  keeps coming back empty); a single leftover wake-up does not;
* quit() from another thread and SIGWINCH wake the blocked read;
* modal loops honour it; ``idle_repaint = True`` acts as "auto";
* the default App is unchanged (tick 0.2, five passes a second).
"""
import os
import signal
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
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.transport import PipeTransport, Transport  # noqa: E402
from console_ui.widgets import Button, Label, ListBox, TextInput  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_conui_readers import NATIVE, PipeTty, _RawStub  # noqa: E402


def _app(tp, tick=None):
    app = App(transport=tp, cols=40, rows=12)
    app.tick_interval = tick
    app.intro_fade = False
    app.caret_blink = 0
    return app


class Counter:
    """Counts loop passes (``_ingest`` calls) and keeps their times."""

    def __init__(self, app):
        self.times = []
        orig = app._ingest

        def counting(events, t0):
            self.times.append(time.monotonic())
            return orig(events, t0)
        app._ingest = counting

    def between(self, t0, t1):
        return sum(1 for t in self.times if t0 < t < t1)


class LoopBase:
    """Real-loop tests, over the transport ``make_transport`` builds."""

    def make_transport(self):
        raise NotImplementedError

    def setUp(self):
        self.tp = self.make_transport()
        self.patch = mock.patch.object(keyboard, "RawMode", _RawStub)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        close = getattr(self.tp, "close", None)
        if close is not None and not isinstance(self.tp, PipeTransport):
            close()

    def _run(self, app, secs=6.0):
        """``app.run()`` with a guard that quits it after ``secs``."""
        t = threading.Timer(secs, lambda: app.post(app.quit))
        t.daemon = True
        t.start()
        try:
            app.run()
        finally:
            t.cancel()

    def _later(self, secs, fn):
        """``fn`` posted to the loop from another thread ``secs`` from now."""
        t = threading.Timer(secs, lambda: self.app.post(fn))
        t.daemon = True
        t.start()
        return t

    def test_idle_app_makes_no_pass(self):
        app = self.app = _app(self.tp)
        app.add(ListBox(2, 2, ["item %d" % i for i in range(20)], w=20, h=6))
        c = Counter(app)
        marks = {}

        def start():
            marks["n0"] = len(c.times)           # this pass included
            marks["t0"] = time.monotonic()
            marks["cpu0"] = time.process_time()

        def stop():
            marks["n1"] = len(c.times)           # this pass included
            marks["t1"] = time.monotonic()
            marks["cpu1"] = time.process_time()
            app.quit()
        self._later(0.3, start)
        self._later(1.8, stop)
        self._run(app)
        idle = marks["n1"] - marks["n0"] - 1
        sys.stderr.write("\n[tickless] %s: %d passes in %.2f s idle, %.4f CPU s\n"
                         % (type(self).__name__, idle, marks["t1"] - marks["t0"],
                            marks["cpu1"] - marks["cpu0"]))
        self.assertEqual(idle, 0)
        self.assertIsNone(app._read_timeout())

    def test_default_app_still_ticks(self):
        app = self.app = _app(self.tp, tick=0.2)
        self.assertEqual(app._read_timeout(), 0.2)
        c = Counter(app)
        marks = {}
        self._later(0.2, lambda: marks.setdefault("t0", time.monotonic()))
        self._later(1.21, lambda: (marks.setdefault("t1", time.monotonic()), app.quit()))
        self._run(app)
        n = c.between(marks["t0"], marks["t1"])
        self.assertTrue(4 <= n <= 7, n)

    def test_timer_wakes_and_then_nothing(self):
        app = self.app = _app(self.tp)
        c = Counter(app)
        fired = []
        app.call_later(0.2, lambda: fired.append(time.monotonic()))
        marks = {}
        self._later(0.6, lambda: marks.setdefault("n0", len(c.times)))
        self._later(1.2, lambda: (marks.setdefault("n1", len(c.times)), app.quit()))
        self._run(app)
        self.assertEqual(len(fired), 1)
        self.assertEqual(marks["n1"] - marks["n0"] - 1, 0)

    def test_quit_from_another_thread(self):
        app = self.app = _app(self.tp)
        t = threading.Timer(0.3, app.quit)       # not through post()
        t.daemon = True
        t0 = time.monotonic()
        t.start()
        self._run(app, secs=5.0)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_toast_expires_on_time_then_no_pass(self):
        app = self.app = _app(self.tp)
        c = Counter(app)
        seen = {}

        def show():
            app.toast("hello", secs=0.25)
            seen["shown"] = time.monotonic()

        def watch(a, scr):                   # on every frame
            if "shown" in seen and not app._toasts and "gone" not in seen:
                seen["gone"] = time.monotonic()
        app.after_draw = watch
        self._later(0.2, show)
        self._later(1.4, app.quit)
        self._run(app)
        self.assertIn("gone", seen)
        late = seen["gone"] - seen["shown"] - 0.25
        self.assertGreaterEqual(late, -0.001)
        self.assertLess(late, 0.1)
        self.assertEqual(c.between(seen["gone"] + 0.05, seen["gone"] + 0.9), 0)

    def test_caret_blinks_without_a_tick(self):
        app = self.app = _app(self.tp)
        field = TextInput(2, 2, w=20, value="abc")
        app.add(field)
        app.caret_blink = 0.1
        flips = []
        last = [None]

        def watch():
            on = app.screen.caret_on
            if on != last[0]:
                flips.append(time.monotonic())
                last[0] = on
        app.on_tick = watch
        self._later(0.75, app.quit)
        self._run(app)
        # about 7 flips in 0.75 s (one every 0.1 s)
        self.assertTrue(5 <= len(flips) <= 9, len(flips))

    def test_reveal_started_by_a_handler_animates_then_stops(self):
        app = self.app = _app(self.tp)
        lab = Label(2, 2, "Hello world, revealed", reveal="wipe", reveal_duration=0.3)
        app.add(lab)
        c = Counter(app)
        marks = {}

        def go():
            lab.start_reveal()
            marks["t0"] = time.monotonic()
        self._later(0.3, go)
        self._later(1.5, app.quit)
        self._run(app)
        during = c.between(marks["t0"], marks["t0"] + 0.3)
        after = c.between(marks["t0"] + 0.45, marks["t0"] + 1.1)
        self.assertGreaterEqual(during, 6)       # ANIM_INTERVAL frames
        self.assertEqual(after, 0)
        self.assertFalse(lab.animating)

    def test_modal_loop_makes_no_idle_pass(self):
        app = self.app = _app(self.tp)
        c = Counter(app)
        marks = {}
        result = []

        def open_modal():
            def handle(ev):
                return "closed" if ev == "ESCAPE" else App._CONTINUE
            marks["t0"] = time.monotonic()
            result.append(app.modal(handle, lambda scr: scr.text(1, 1, "modal")))
            marks["t1"] = time.monotonic()
            app.quit()
        self._later(0.2, open_modal)
        t = threading.Timer(1.2, lambda: app.inject("ESCAPE"))
        t.daemon = True
        t.start()
        self._run(app)
        self.assertEqual(result, ["closed"])
        # the passes inside: the inject() one only
        self.assertLessEqual(c.between(marks["t0"] + 0.1, marks["t1"]), 1)

    def test_one_leftover_wake_is_not_eof(self):
        app = self.app = _app(self.tp)
        c = Counter(app)
        t = threading.Timer(0.3, self.tp.wake)
        t.daemon = True
        t.start()
        self._later(0.8, app.quit)
        self._run(app)
        self.assertFalse(app._stdin_gone)
        self.assertLessEqual(len(c.times), 4)


class PipeLoop(LoopBase, unittest.TestCase):
    def make_transport(self):
        return PipeTransport(40, 12)

    def test_eof_event_quits(self):
        app = self.app = _app(self.tp)
        t = threading.Timer(0.2, self.tp.close)
        t.daemon = True
        t.start()
        t0 = time.monotonic()
        self._run(app, secs=5.0)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_tooltip_after_the_delay_without_a_tick(self):
        app = self.app = _app(self.tp)
        app.hover = True
        app.tooltip_delay = 0.2
        b = Button(2, 3, "Go")
        b.tooltip = "Runs it"
        plain = Button(20, 3, "Plain")
        app.add(b)
        app.add(plain)
        c = Counter(app)
        seen = {}

        def watch(a, scr):                   # on every frame
            if app._tip is not None and "tip" not in seen:
                seen["tip"] = time.monotonic()
        app.after_draw = watch
        t = threading.Timer(0.2, lambda: (seen.setdefault("moved", time.monotonic()),
                                          self.tp.feed(("MOUSE_MOVE", 3, 3, None))))
        t.daemon = True
        t.start()
        self._later(1.0, app.quit)
        self._run(app)
        self.assertIn("tip", seen)
        late = seen["tip"] - seen["moved"] - 0.2
        self.assertGreaterEqual(late, -0.001)
        self.assertLess(late, 0.1)
        self.assertEqual(c.between(seen["tip"] + 0.05, seen["tip"] + 0.45), 0)

    def test_resting_where_there_is_no_tooltip_does_not_spin(self):
        app = self.app = _app(self.tp)
        app.hover = True
        app.tooltip_delay = 0.1
        app.add(Button(20, 3, "Plain"))
        c = Counter(app)
        t = threading.Timer(0.2, lambda: self.tp.feed(("MOUSE_MOVE", 21, 3, None)))
        t.daemon = True
        t.start()
        self._later(1.0, app.quit)
        self._run(app)
        self.assertIsNone(app._tip)
        self.assertLessEqual(len(c.times), 6)

    def test_fps_indicator_refreshes_then_settles(self):
        app = self.app = _app(self.tp)
        app.menubar = [("File", [{"label": "Quit", "action": lambda a: a.quit()}])]
        app.show_fps = True
        c = Counter(app)
        texts = []

        def watch():
            if app._fps_text != (texts[-1] if texts else None):
                texts.append(app._fps_text)
        app.on_tick = watch
        for k in range(3):
            t = threading.Timer(0.2 + 0.05 * k, lambda: self.tp.feed("x"))
            t.daemon = True
            t.start()
        self._later(2.6, app.quit)
        self._run(app)
        self.assertTrue(texts and texts[-1].startswith("0 fps"), texts)
        # the indicator settled about FPS_WINDOW after the last frame
        last = c.times[-2] if len(c.times) > 1 else 0
        self.assertEqual(c.between(last + 0.01, c.times[-1] - 0.01), 0)
        self.assertLess(len(c.times), 25)


@unittest.skipUnless(NATIVE, "POSIX TtyTransport over a pipe")
class TtyLoop(LoopBase, unittest.TestCase):
    def make_transport(self):
        return PipeTty(40, 12)

    def test_eof_on_stdin_quits(self):
        app = self.app = _app(self.tp)
        keyboard._reset()
        t = threading.Timer(0.2, lambda: os.close(self.tp.in_w))
        t.daemon = True
        t.start()
        t0 = time.monotonic()
        self._run(app, secs=5.0)
        self.assertLess(time.monotonic() - t0, 2.0)
        keyboard._reset()

    def test_sigwinch_wakes_the_read(self):
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("signals need the main thread")
        app = self.app = _app(self.tp)
        seen = {}

        def resized(a):
            seen["t"] = time.monotonic()
        app.on_resize = resized

        def winch():
            seen["sent"] = time.monotonic()
            self.tp.cols = 50
            os.kill(os.getpid(), signal.SIGWINCH)
        t = threading.Timer(0.3, winch)
        t.daemon = True
        t.start()
        self._later(1.0, app.quit)
        self._run(app)
        self.assertEqual(app.cols, 50)
        self.assertLess(seen["t"] - seen["sent"], 0.1)
        self.assertFalse(app._stdin_gone)


@unittest.skipUnless(NATIVE and sys.platform.startswith("linux"),
                     "a real PTY and /proc (Linux, WSL)")
class RealPty(unittest.TestCase):
    def test_idle_child_on_a_pty_makes_no_pass(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench"))
        import idle_pty
        res = idle_pty.measure(2.0)
        sys.stderr.write("\n[tickless] real PTY: %r\n" % (res,))
        self.assertEqual(res["passes"], 0)
        self.assertLessEqual(res["cpu_ticks"], 1)


class Units(unittest.TestCase):
    def _app(self):
        return _app(PipeTransport(40, 12))

    def test_nothing_due_blocks(self):
        app = self.app = self._app()
        self.assertIsNone(app._read_timeout())

    def test_due_items_bound_the_read(self):
        app = self._app()
        now = time.monotonic()
        app._toasts = [("a", "info", now + 0.5), ("b", "info", now + 0.3)]
        self.assertAlmostEqual(app._read_timeout(), 0.3, delta=0.02)
        app._toasts = []
        app.hover = True
        app._mouse = (1, 1, now)
        app.tooltip_delay = 0.4
        self.assertAlmostEqual(app._read_timeout(), 0.4, delta=0.02)
        app._tip_checked = app._mouse            # looked: nothing there
        self.assertIsNone(app._read_timeout())
        app._mouse = None
        app.call_later(0.7, lambda: None)
        self.assertAlmostEqual(app._read_timeout(), 0.7, delta=0.02)

    def test_caret_and_owed_frame(self):
        app = self._app()
        app.caret_blink = 0.5
        self.assertAlmostEqual(app._read_timeout(), 0.5, delta=0.02)
        app.caret_blink = 0
        app._needs_paint = True
        app._paint_due = time.monotonic() + 0.02
        self.assertLessEqual(app._read_timeout(), 0.021)

    def test_resize_poll_only_where_nothing_reports_it(self):
        app = self._app()
        app._running = True
        self.assertIsNone(app._read_timeout())   # PipeTransport reports RESIZE
        app.transport = Transport()                  # reports nothing
        app._size_polled = time.monotonic()
        self.assertAlmostEqual(app._read_timeout(), app.RESIZE_POLL, delta=0.02)
        app._winch_armed = True                      # SIGWINCH does it
        self.assertIsNone(app._read_timeout())

    def test_blocking_empty_batches_are_eof(self):
        app = self._app()
        app._running = True
        app._last_timeout = None
        for _ in range(app.EOF_BLOCKING_BATCHES - 1):
            app._ingest([], time.monotonic())
            self.assertFalse(app._stdin_gone)
        app._ingest([], time.monotonic())
        self.assertTrue(app._stdin_gone)

    def test_explained_empty_batches_are_not_eof(self):
        app = self._app()
        app._running = True
        app._last_timeout = None
        for _ in range(10):
            app._resize_pending = True               # a SIGWINCH woke it
            app._ingest([], time.monotonic())
            app.post(lambda: None)                   # posted work woke it
            app._ingest([], time.monotonic())
        self.assertFalse(app._stdin_gone)
        self.assertTrue(app._running)

    def test_idle_repaint_true_acts_as_auto(self):
        app = self._app()
        self.assertEqual(app._idle_mode(), "auto")
        app.idle_repaint = False
        self.assertIs(app._idle_mode(), False)
        app.tick_interval = 0.2
        app.idle_repaint = True
        self.assertIs(app._idle_mode(), True)

    def test_fps_due(self):
        from collections import deque
        app = self._app()
        app.show_fps = True
        now = time.monotonic()
        app._fps_log = deque([(now - 0.4, 1.0)])
        app._fps_text = app.fps_text()
        # the frame leaves the window 0.6 s from now
        self.assertAlmostEqual(app._read_timeout(), 0.6, delta=0.03)
        app._fps_log = deque()
        app._fps_text = app.fps_text()
        self.assertIsNone(app._read_timeout())      # nothing left to change
        app._fps_text = "stale"
        app._last_paint = time.monotonic()
        self.assertAlmostEqual(app._read_timeout(), app.FPS_REFRESH, delta=0.03)
        app._fps_asked = app.fps_text()           # asked once: not again
        self.assertIsNone(app._read_timeout())

    def test_harness_runs_a_tickless_app(self):
        app = App(cols=30, rows=8)
        app.tick_interval = None
        app.add(Label(1, 2, "hi"))
        frames = Harness(app, size=(30, 8)).run([["a"], ["b"]], max_ticks=3)
        self.assertGreaterEqual(len(frames), 3)
        self.assertIn("hi", frames[-1].text())


if __name__ == "__main__":
    unittest.main()
