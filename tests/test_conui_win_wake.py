"""
Phase E1: the Windows wake-up for App.post(), and one resize per batch.

What runs where:
  * The wake event tests need kernel32 (Windows only; skipped elsewhere).
    The real console wait cannot run headless, so a second, never-signalled
    event stands in for the console input handle: ``keyboard_win.wait_input``
    is the same function ``console_read_key`` calls, and ``console_read_key``
    itself is driven with a stub binding whose ``GetStdHandle`` returns that
    stand-in. What is NOT exercised here: a real console handle, real
    INPUT_RECORDs arriving while woken, and the msvcrt backend's ``kbhit``
    on a real console (it is stubbed).
  * The resize coalescing tests run on every platform.
"""
import ctypes
import os
import sys
import threading
import time
import types
import unittest
from collections import deque
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard  # noqa: E402  (the platform dispatcher first)
from console_ui import keyboard_win as kw  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport, Transport, TtyTransport  # noqa: E402

WIN = sys.platform == "win32"


def _later(delay, fn):
    th = threading.Thread(target=lambda: (time.sleep(delay), fn()), daemon=True)
    th.start()
    return th


@unittest.skipUnless(WIN, "kernel32 event objects: Windows only")
class TestWaitInput(unittest.TestCase):
    def setUp(self):
        self.console = kw.new_event()          # never signalled: a quiet console
        self.assertTrue(self.console)
        self.assertTrue(kw.arm_wake())

    def tearDown(self):
        kw.disarm_wake()
        kw.close_event(self.console)

    def test_wake_from_another_thread_returns_the_wait_at_once(self):
        woke = []
        th = _later(0.05, lambda: (woke.append(time.perf_counter()), kw.wake()))
        t0 = time.perf_counter()
        r = kw.wait_input(self.console, 5000)
        t1 = time.perf_counter()
        th.join()
        self.assertEqual(r, kw.WAIT_WOKEN)
        self.assertLess(t1 - t0, 1.0)
        self.assertLess(t1 - woke[0], 0.02)       # a few ms after the wake

    def test_without_wake_the_timeout_is_honoured(self):
        t0 = time.perf_counter()
        r = kw.wait_input(self.console, 120)
        dt = time.perf_counter() - t0
        self.assertEqual(r, kw.WAIT_TIMEOUT)
        self.assertGreater(dt, 0.09)
        self.assertLess(dt, 1.0)

    def test_input_on_the_console_handle_is_input(self):
        kw._wake_k32()[0].SetEvent(self.console)
        self.assertEqual(kw.wait_input(self.console, 1000), kw.WAIT_INPUT)

    def test_many_wakes_are_one_signal(self):
        for _ in range(1000):
            kw.wake()
        self.assertEqual(kw.wait_input(self.console, 1000), kw.WAIT_WOKEN)
        # auto-reset and coalesced: nothing left over
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)
        # and the next wake signals again
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 1000), kw.WAIT_WOKEN)

    def test_wake_before_the_wait_is_not_lost(self):
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 1000), kw.WAIT_WOKEN)

    def test_disarmed_wake_does_nothing(self):
        kw.disarm_wake()
        self.assertFalse(kw.wake_armed())
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)

    def test_arm_clears_an_old_signal_and_keeps_the_handle(self):
        h = kw._wake_state["handle"]
        kw.wake()
        kw.disarm_wake()
        self.assertTrue(kw.arm_wake())
        self.assertEqual(kw._wake_state["handle"], h)
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)


@unittest.skipUnless(WIN, "kernel32 event objects: Windows only")
class TestConsoleReadWakes(unittest.TestCase):
    """console_read_key / console_pump_input with a stub binding whose
    console handle is the never-signalled stand-in event."""

    def setUp(self):
        from ctypes import wintypes
        self.console = kw.new_event()
        self._saved = dict(kw._console)
        self._saved_msvcrt = kw._use_msvcrt[0]
        kw._use_msvcrt[0] = False
        types_ = kw._define_types(ctypes, wintypes)
        console = self.console
        reads = self.reads = []

        class K32:
            def GetStdHandle(self, which):
                return console

            def WaitForSingleObject(self, h, ms):
                return 0x102

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                reads.append(1)
                n_ptr._obj.value = 0
                return 1

        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes, **types_)
        kw._pending.clear()
        kw.arm_wake()

    def tearDown(self):
        kw.disarm_wake()
        kw._console.clear()
        kw._console.update(self._saved)
        kw._use_msvcrt[0] = self._saved_msvcrt
        kw._pending.clear()
        kw.close_event(self.console)

    def test_read_key_returns_none_when_woken(self):
        _later(0.05, kw.wake)
        t0 = time.perf_counter()
        self.assertIsNone(kw.console_read_key(timeout=5.0))
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual(self.reads, [])          # nothing was read

    def test_pump_returns_empty_when_woken(self):
        _later(0.05, kw.wake)
        t0 = time.perf_counter()
        self.assertEqual(kw.console_pump_input(first_timeout=5.0), [])
        self.assertLess(time.perf_counter() - t0, 1.0)

    def test_read_key_without_timeout_is_woken_too(self):
        _later(0.05, kw.wake)
        self.assertIsNone(kw.console_read_key(timeout=None))

    def test_read_key_times_out(self):
        t0 = time.perf_counter()
        self.assertIsNone(kw.console_read_key(timeout=0.08))
        self.assertGreater(time.perf_counter() - t0, 0.06)


@unittest.skipUnless(WIN, "msvcrt fallback: Windows only")
class TestMsvcrtPollWakes(unittest.TestCase):
    def setUp(self):
        kw.arm_wake()

    def tearDown(self):
        kw.disarm_wake()

    def test_poll_returns_none_when_woken(self):
        import msvcrt
        with mock.patch.object(msvcrt, "kbhit", lambda: False):
            _later(0.05, kw.wake)
            t0 = time.perf_counter()
            self.assertIsNone(kw.msvcrt_read_key(timeout=5.0))
            self.assertLess(time.perf_counter() - t0, 1.0)

    def test_zero_timeout_never_waits(self):
        import msvcrt
        with mock.patch.object(msvcrt, "kbhit", lambda: False):
            t0 = time.perf_counter()
            self.assertIsNone(kw.msvcrt_read_key(timeout=0))
            self.assertLess(time.perf_counter() - t0, 0.05)


class _NoRaw:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@unittest.skipUnless(WIN, "kernel32 event objects: Windows only")
class TestTtyTransportWake(unittest.TestCase):
    def test_enter_arms_exit_disarms_and_a_second_enter_rearms(self):
        tp = TtyTransport()
        with mock.patch.object(keyboard, "RawMode", _NoRaw):
            tp.enter()
            self.assertTrue(kw.wake_armed())
            h = kw._wake_state["handle"]
            tp.exit()
            self.assertFalse(kw.wake_armed())
            tp.wake()                              # after exit: harmless no-op
            tp.enter()                             # suspend / resume, second run()
            self.assertTrue(kw.wake_armed())
            self.assertEqual(kw._wake_state["handle"], h)
            tp.exit()

    def test_post_wakes_a_running_app_at_once(self):
        # App.run() on a TtyTransport whose read is console_pump_input with
        # the stand-in console handle: post() from another thread must run
        # long before the 2 s tick.
        console = kw.new_event()
        from ctypes import wintypes
        saved = dict(kw._console)
        types_ = kw._define_types(ctypes, wintypes)

        class K32:
            def GetStdHandle(self, which):
                return console

            def WaitForSingleObject(self, h, ms):
                return 0x102

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                n_ptr._obj.value = 0
                return 1

        class T(TtyTransport):
            wants_sigwinch = False

            def write(self, s):
                pass

            def flush(self):
                pass

            def size(self, fallback=None):
                return 40, 10

            def read_events(self, first_timeout):
                return kw.console_pump_input(first_timeout=first_timeout)

        saved_msvcrt = kw._use_msvcrt[0]
        kw._use_msvcrt[0] = False
        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes, **types_)
        app = App(cols=40, rows=10, transport=T())
        app.tick_interval = 2.0
        lats = []
        err = []

        def run():
            try:
                app.run()
            except BaseException as e:            # noqa: BLE001
                err.append(e)

        try:
            with mock.patch.object(keyboard, "RawMode", _NoRaw):
                th = threading.Thread(target=run, daemon=True)
                th.start()
                time.sleep(0.3)
                for _ in range(5):
                    done = threading.Event()
                    t0 = time.perf_counter()
                    app.post(lambda: (lats.append(time.perf_counter() - t0), done.set()))
                    self.assertTrue(done.wait(1.5))
                    time.sleep(0.05)
                app.post(app.quit)
                th.join(3)
        finally:
            kw._console.clear()
            kw._console.update(saved)
            kw._use_msvcrt[0] = saved_msvcrt
            kw.close_event(console)
        self.assertEqual(err, [])
        self.assertFalse(th.is_alive())
        self.assertEqual(len(lats), 5)
        self.assertLess(max(lats), 0.1)


@unittest.skipUnless(WIN, "kernel32 event objects: Windows only")
class TestPollLeavesTheWake(unittest.TestCase):
    """A read that only polls (``input_pending``, the drain of a batch) must
    not take the wake event: the read that blocks next has to return for it.

    The console stand-in is a manual-reset event, signalled while records
    are queued, as the real console input handle is."""

    def setUp(self):
        from ctypes import wintypes
        k = kw._wake_k32()[0]
        self.console = console = k.CreateEventW(None, True, False, None)
        self.assertTrue(console)
        self._saved = dict(kw._console)
        self._saved_msvcrt = kw._use_msvcrt[0]
        self._saved_raw = kw._raw_on[0]
        kw._use_msvcrt[0] = False
        types_ = kw._define_types(ctypes, wintypes)
        batches = self.batches = deque()       # one record per read

        class K32:
            def GetStdHandle(self, which):
                return console

            def WaitForSingleObject(self, h, ms):
                return k.WaitForSingleObject(h, ms)

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                if not batches:
                    n_ptr._obj.value = 0
                    return 1
                rec = rec_ptr._obj
                rec.EventType = 1                              # KEY_EVENT
                ke = rec.Event.KeyEvent
                ke.bKeyDown = 1 if batches.popleft() == "down" else 0
                ke.wRepeatCount = 1
                ke.wVirtualKeyCode = 0x41
                ke.UnicodeChar = "a"
                ke.dwControlKeyState = 0
                n_ptr._obj.value = 1
                if not batches:
                    k.ResetEvent(console)
                return 1

        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes, **types_)
        kw._pending.clear()
        kw._raw_on[0] = True
        self.assertTrue(kw.arm_wake())

    def tearDown(self):
        kw.disarm_wake()
        kw._raw_on[0] = self._saved_raw
        kw._console.clear()
        kw._console.update(self._saved)
        kw._use_msvcrt[0] = self._saved_msvcrt
        kw._pending.clear()
        kw.close_event(self.console)

    def _queue(self, *kinds):
        self.batches.extend(kinds)
        kw._wake_k32()[0].SetEvent(self.console)

    def test_input_pending_does_not_swallow_a_wake(self):
        # the console holds only a key-up (nothing to report) and a wake is
        # pending: input_pending() says no, and the wake is still there
        self._queue("up")
        kw.wake()
        self.assertFalse(kw.input_pending())
        self.assertEqual(list(self.batches), [])              # it was consumed
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)

    def test_input_pending_with_a_key_keeps_key_and_wake(self):
        self._queue("down")
        kw.wake()
        self.assertTrue(kw.input_pending())
        self.assertEqual(kw.console_read_key(timeout=0), "a")
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)

    def test_the_drain_of_a_batch_does_not_swallow_a_wake(self):
        self._queue("down", "up")
        kw.wake()
        self.assertEqual(kw.console_pump_input(first_timeout=1.0), ["a"])
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)

    def test_a_poll_read_returns_at_once_with_a_wake_pending(self):
        kw.wake()
        t0 = time.perf_counter()
        self.assertIsNone(kw.console_read_key(timeout=0))
        self.assertLess(time.perf_counter() - t0, 0.05)
        # the read that waits returns for it, once
        self.assertIsNone(kw.console_read_key(timeout=1.0))
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)

    def test_post_between_the_posted_work_and_the_paint_is_not_late(self):
        # The loop order that lost a wake: a pass ran its posted work, then
        # another thread posts, then the pass asks input_pending() (a tick
        # frame is held for waiting input) and goes back to the read.
        self._queue("up")
        kw.wake()                                 # the post()
        kw.input_pending()                        # App._hold_tick_frame
        t0 = time.perf_counter()
        self.assertIsNone(kw.console_read_key(timeout=2.0))    # the next read
        self.assertLess(time.perf_counter() - t0, 0.5)


@unittest.skipUnless(WIN, "kernel32 event objects: Windows only")
class TestWakeArmingIsCounted(unittest.TestCase):
    def setUp(self):
        self.console = kw.new_event()
        self.assertEqual(kw._wake_state["users"], 0)

    def tearDown(self):
        while kw.wake_armed():
            kw.disarm_wake()
        kw.close_event(self.console)

    def test_armed_until_the_last_disarm(self):
        self.assertTrue(kw.arm_wake())
        self.assertTrue(kw.arm_wake())
        kw.disarm_wake()
        self.assertTrue(kw.wake_armed())
        kw.wait_input(self.console, 0)            # take the hand-over signal
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)
        kw.disarm_wake()
        self.assertFalse(kw.wake_armed())
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)

    def test_a_second_arm_keeps_a_pending_wake(self):
        kw.arm_wake()
        kw.wake()
        kw.arm_wake()
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)

    def test_a_disarm_with_a_user_left_wakes_that_user_once(self):
        kw.arm_wake()
        kw.arm_wake()
        kw.wake()
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)  # the inner loop took it
        kw.disarm_wake()
        self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)
        self.assertEqual(kw.wait_input(self.console, 30), kw.WAIT_TIMEOUT)

    def test_a_disarm_without_an_arm_does_nothing(self):
        kw.disarm_wake()
        kw.disarm_wake()
        kw.arm_wake()
        self.assertEqual(kw._wake_state["users"], 1)
        kw.disarm_wake()
        self.assertFalse(kw.wake_armed())
        self.assertEqual(kw._wake_state["users"], 0)

    def test_an_inner_transport_leaves_the_outer_wake_armed(self):
        outer, inner = TtyTransport(), TtyTransport()
        with mock.patch.object(keyboard, "RawMode", _NoRaw):
            outer.enter()
            inner.enter()
            inner.exit()
            self.assertTrue(kw.wake_armed())
            kw.wait_input(self.console, 0)
            outer.wake()
            self.assertEqual(kw.wait_input(self.console, 300), kw.WAIT_WOKEN)
            outer.exit()
            self.assertFalse(kw.wake_armed())
            self.assertEqual(kw._wake_state["users"], 0)


@unittest.skipUnless(hasattr(os, "pipe") and hasattr(os, "set_blocking"),
                     "needs os.pipe and os.set_blocking")
class TestPosixWakePipeIsGivenBack(unittest.TestCase):
    """The POSIX half of ``TtyTransport._open_wake`` / ``_close_wake`` with
    the keyboard module's registry stood in (so it runs on Windows too):
    an inner transport gives the outer one's pipe back when it exits."""

    def _patched(self):
        from console_ui import transport as tmod
        cell = [None]
        return cell, (
            mock.patch.object(tmod, "sys", types.SimpleNamespace(platform="linux")),
            mock.patch.object(keyboard, "_wake_fd", cell, create=True),
            mock.patch.object(keyboard, "set_wake_fd",
                              lambda fd: cell.__setitem__(0, fd), create=True))

    def test_nested_open_close_restores_the_outer_pipe(self):
        cell, patches = self._patched()
        outer, inner = TtyTransport(), TtyTransport()
        for p in patches:
            p.start()
        try:
            outer._open_wake()
            r_outer = outer._wake[0]
            self.assertEqual(cell[0], r_outer)
            inner._open_wake()
            self.assertEqual(cell[0], inner._wake[0])
            inner._close_wake()
            self.assertEqual(cell[0], r_outer)     # was None: the outer loop lost its wake
            outer._close_wake()
            self.assertIsNone(cell[0])
        finally:
            for t in (inner, outer):
                if isinstance(t._wake, tuple):
                    t._close_wake()
            for p in patches:
                p.stop()

    def test_outer_closed_first_does_not_take_the_inner_pipe_away(self):
        cell, patches = self._patched()
        outer, inner = TtyTransport(), TtyTransport()
        for p in patches:
            p.start()
        try:
            outer._open_wake()
            inner._open_wake()
            r_inner = inner._wake[0]
            outer._close_wake()
            self.assertEqual(cell[0], r_inner)
            inner._close_wake()
            self.assertIsNone(cell[0])             # not the closed outer pipe
        finally:
            for t in (inner, outer):
                if isinstance(t._wake, tuple):
                    t._close_wake()
            for p in patches:
                p.stop()


# --------------------------------------------------------------------------- #
class _Batch(Transport):
    wants_sigwinch = False

    def __init__(self, batches):
        self.batches = deque(batches)

    def read_events(self, first_timeout):
        return list(self.batches.popleft()) if self.batches else []

    def size(self, fallback=None):
        return 40, 12


class TestResizeCoalescing(unittest.TestCase):
    BATCH = [("RESIZE", 50, 14, None), "a", ("MOUSE_DOWN", 1, 1, 0),
             ("RESIZE", 60, 16, None), "b", ("RESIZE", 70, 20, None), "c"]

    def _run(self, coalesce):
        app = App(cols=40, rows=12, transport=_Batch([self.BATCH]))
        app.coalesce_resize = coalesce
        sizes = []
        real = app.screen.resize
        app.screen.resize = lambda c, r: (sizes.append((c, r)), real(c, r))[1]
        seen = []
        orig = app._dispatch
        app._dispatch = lambda ev: (seen.append(ev), orig(ev))[1]
        app._running = True
        app._pump()
        app._dispatch_pending()
        return app, sizes, seen

    def test_one_resize_per_batch_order_of_the_rest_kept(self):
        app, sizes, seen = self._run(True)
        self.assertEqual(sizes, [(70, 20)])
        self.assertEqual((app.screen.cols, app.screen.rows), (70, 20))
        self.assertEqual(seen, ["a", ("MOUSE_DOWN", 1, 1, 0), "b",
                                ("RESIZE", 70, 20, None), "c"])

    def test_switch_off_applies_every_resize(self):
        app, sizes, seen = self._run(False)
        self.assertEqual(sizes, [(50, 14), (60, 16), (70, 20)])
        self.assertEqual(seen, self.BATCH)

    def test_batch_with_one_resize_is_the_same_list(self):
        from console_ui.app import _last_resize_only
        evs = ["a", ("RESIZE", 5, 5, None), "b"]
        self.assertIs(_last_resize_only(evs), evs)

    def test_pipe_transport_resizes_in_one_batch(self):
        tp = PipeTransport(40, 12)
        app = App(transport=tp)
        sizes = []
        real = app.screen.resize
        app.screen.resize = lambda c, r: (sizes.append((c, r)), real(c, r))[1]
        tp.resize(50, 14)
        tp.resize(60, 16)
        tp.feed("x")
        tp.resize(80, 24)
        app._running = True
        app._pump()
        app._dispatch_pending()
        self.assertEqual(sizes, [(80, 24)])


if __name__ == "__main__":
    unittest.main()
