"""
U1.1 / U1.2: ``App.add_reader`` / ``remove_reader``.

* POSIX ``TtyTransport``: the keyboard module selects on the registered
  descriptors next to stdin and the wake pipe; a readable one ends the read
  and its callback runs on the loop thread, in the pass that saw it, before
  ``post()``ed work.
* No extra wake-up while a registered descriptor is quiet.
* A frame a callback invalidates goes out at once after a quiet interval
  and is spaced by ``fps`` after that (like a frame that follows input).
* A lone ESC still becomes ESCAPE while a reader keeps waking the read.
* Nested transports: the newest entered one's descriptors are watched.
* U1.2: the same loop tests over ``PipeTransport`` (reader threads that
  ``post`` nothing but a wake; callbacks still on the loop thread), on every
  platform; Windows refuses a descriptor that is not a socket.

The loop runs on a ``TtyTransport`` whose "stdin" is a pipe and whose raw
mode is a stand-in, so nothing touches the real terminal.
"""
import os
import socket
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
from console_ui.transport import PipeTransport, RecordingTransport, TtyTransport  # noqa: E402
from console_ui.widgets import Label  # noqa: E402

POSIX = sys.platform != "win32"
NATIVE = POSIX and hasattr(keyboard, "set_reader_fds")


class _RawStub:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False


class PipeTty(TtyTransport):
    """``TtyTransport`` reading "stdin" from a pipe that nobody writes to
    (unless a test does) and writing frames to a list with timestamps."""

    def __init__(self, cols=40, rows=10):
        TtyTransport.__init__(self)
        self.cols, self.rows = cols, rows
        self.in_r, self.in_w = os.pipe()
        self.frames = []                  # (time.perf_counter(), text)

    def read_events(self, first_timeout):
        return keyboard.pump_input(fd=self.in_r, first_timeout=first_timeout)

    def write(self, s):
        if s:
            self.frames.append((time.perf_counter(), s))

    def flush(self):
        pass

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"

    def close(self):
        for fd in (self.in_r, self.in_w):
            try:
                os.close(fd)
            except OSError:
                pass


def _channel():
    """(read end object, write(bytes), drain(), close()) for a descriptor
    the reader watches: a pipe on POSIX, a socket pair elsewhere."""
    if POSIX:
        r, w = os.pipe()
        os.set_blocking(r, False)

        def drain():
            try:
                return os.read(r, 65536)
            except BlockingIOError:
                return b""

        def close():
            for fd in (r, w):
                try:
                    os.close(fd)
                except OSError:
                    pass
        return r, (lambda b: os.write(w, b)), drain, close
    a, b = socket.socketpair()
    a.setblocking(False)

    def drain():
        try:
            return a.recv(65536)
        except BlockingIOError:
            return b""

    def close():
        a.close()
        b.close()
    return a, b.send, drain, close


class ReaderLoopBase:
    """The loop-level contract; subclasses pick the transport."""

    #: The descriptor is selected in the same read as the post wake-up, so
    #: its callback runs in the pass the write ended, before posted work.
    SAME_PASS = True

    def make_transport(self):
        raise NotImplementedError

    def setUp(self):
        self.tp = self.make_transport()
        self.patch = mock.patch.object(keyboard, "RawMode", _RawStub)
        self.patch.start()
        self.chan = _channel()
        self.app = App(transport=self.tp, cols=40, rows=10)
        self.app.caret_blink = 0
        self.app.intro_fade = False
        self.app.add(Label(1, 1, "idle"))

    def tearDown(self):
        self.patch.stop()
        self.app.remove_reader(self.chan[0])
        self.chan[3]()
        close = getattr(self.tp, "close", None)
        if close is not None:
            close()

    def _guard(self, secs=5.0):
        """Quit the app after ``secs`` whatever happens."""
        t = threading.Timer(secs, lambda: self.app.post(self.app.quit))
        t.daemon = True
        t.start()
        return t

    def test_callback_runs_on_loop_thread_within_one_pass(self):
        app = self.app
        app.tick_interval = 1.0
        rfd, write, drain, _close = self.chan
        passes = [0]
        seen = {}
        order = []

        def on_tick():
            passes[0] += 1
        app.on_tick = on_tick

        def ready():
            data = drain()
            seen.setdefault("t", time.monotonic())
            seen.setdefault("pass", passes[0])
            seen.setdefault("thread", threading.current_thread())
            order.append(("reader", data))
            app.quit()
        app.add_reader(rfd, ready)

        def writer():
            time.sleep(0.15)
            seen["written_pass"] = passes[0]
            seen["w"] = time.monotonic()
            app.post(lambda: order.append(("posted", None)))
            write(b"hello")
        threading.Thread(target=writer, daemon=True).start()
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertIn("t", seen)
        self.assertIs(seen["thread"], threading.main_thread())
        self.assertLess(seen["t"] - seen["w"], 0.1)
        if self.SAME_PASS:
            self.assertEqual(seen["pass"], seen["written_pass"])  # same pass
            self.assertEqual(order[0], ("reader", b"hello"))      # before posted
        else:
            # the thread's wake may land one pass after the post's
            self.assertLessEqual(seen["pass"], seen["written_pass"] + 1)
            self.assertIn(("reader", b"hello"), order)

    def test_no_extra_wakeups_while_quiet(self):
        def count(with_reader):
            app = self.app
            app.tick_interval = 0.05
            passes = [0]

            def on_tick():
                passes[0] += 1
                if passes[0] >= 200:
                    app.quit()
            app.on_tick = on_tick
            if with_reader:
                app.add_reader(self.chan[0], lambda: None)
            else:
                app.remove_reader(self.chan[0])
            t = threading.Timer(0.4, lambda: app.post(app.quit))
            t.daemon = True
            t.start()
            app.run()
            t.cancel()
            return passes[0]
        without = count(False)
        with_ = count(True)
        # 0.4 s at 50 ms a tick: about 8 passes either way, never a spin
        self.assertLess(with_, 20)
        self.assertLessEqual(abs(with_ - without), 3)

    def test_reader_frame_goes_out_at_once_when_idle(self):
        app = self.app
        app.tick_interval = 1.0
        app.idle_repaint = "auto"
        rfd, write, drain, _close = self.chan
        lab = Label(1, 3, "")
        app.add(lab)
        stamps = []
        samples = []

        def ready():
            data = drain()
            stamps.append((time.perf_counter(), len(self.tp_frames())))
            lab.text_ = "got %d" % len(stamps)
            app.invalidate()
            if data.endswith(b"q"):
                app.quit()
        app.add_reader(rfd, ready)

        def writer():
            for i in range(6):
                time.sleep(0.12)                  # quiet interval each time
                write(b"q" if i == 5 else b"x")
        threading.Thread(target=writer, daemon=True).start()
        guard = self._guard()
        app.run()
        guard.cancel()
        frames = self.tp_frames()
        for t_cb, n_before in stamps:
            later = [t for t, _ in frames[n_before:]]
            self.assertTrue(later, "no frame after the callback")
            samples.append(later[0] - t_cb)
        samples.sort()
        med = samples[len(samples) // 2]
        sys.stderr.write("\n[readers] callback -> frame: median %.3f ms, max %.3f ms (%s)\n"
                         % (med * 1000, samples[-1] * 1000, type(self).__name__))
        self.assertLess(med, 0.02)

    def test_busy_reader_frames_are_capped_by_fps(self):
        app = self.app
        app.tick_interval = 1.0
        app.fps = 20
        app.idle_repaint = False
        rfd, write, drain, _close = self.chan
        lab = Label(1, 3, "")
        app.add(lab)
        n = [0]

        def ready():
            drain()
            n[0] += 1
            lab.text_ = "n=%d" % n[0]
            app.invalidate()
        app.add_reader(rfd, ready)
        stop = threading.Event()

        def writer():
            while not stop.is_set():
                write(b"x")
                time.sleep(0.002)
        frames0 = len(self.tp_frames())
        threading.Thread(target=writer, daemon=True).start()
        t = threading.Timer(0.5, lambda: app.post(app.quit))
        t.daemon = True
        t.start()
        t0 = time.monotonic()
        app.run()
        dt = time.monotonic() - t0
        stop.set()
        frames = len(self.tp_frames()) - frames0
        self.assertGreater(n[0], 20)                 # many callbacks...
        self.assertLessEqual(frames, dt * 20 + 4)    # ...few frames

    def test_remove_reader(self):
        app = self.app
        rfd, write, drain, _close = self.chan
        calls = []
        app.add_reader(rfd, calls.append, "a")
        self.assertTrue(app.remove_reader(rfd))
        self.assertFalse(app.remove_reader(rfd))
        write(b"x")
        app.tick_interval = 0.05
        t = threading.Timer(0.25, lambda: app.post(app.quit))
        t.daemon = True
        t.start()
        app.run()
        self.assertEqual(calls, [])

    def test_callback_args_and_replacement(self):
        app = self.app
        app.tick_interval = 1.0
        rfd, write, drain, _close = self.chan
        calls = []
        app.add_reader(rfd, calls.append, "old")

        def new(tag):
            drain()
            calls.append(tag)
            app.quit()
        app.add_reader(rfd, new, "new")
        write(b"x")
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual(calls, ["new"])

    def tp_frames(self):
        return self.tp.frames


@unittest.skipUnless(NATIVE, "POSIX: the keyboard module selects on reader fds")
class NativeReaders(ReaderLoopBase, unittest.TestCase):
    def make_transport(self):
        return PipeTty()

    def test_transport_watches_natively(self):
        self.app.add_reader(self.chan[0], lambda: None)
        self.app._sync_readers()
        self.assertEqual(self.tp._readers, (self.chan[0],))


class StampedPipe(PipeTransport):
    """``PipeTransport`` that also keeps (time, text) per write."""

    def __init__(self, cols=40, rows=10):
        PipeTransport.__init__(self, cols, rows)
        self.frames = []

    def write(self, s):
        if s:
            self.frames.append((time.perf_counter(), s))
        PipeTransport.write(self, s)


class ThreadReaders(ReaderLoopBase, unittest.TestCase):
    """U1.2: the same contract where the transport cannot wait on
    descriptors (PipeTransport here; Windows TtyTransport alike): a reader
    thread per descriptor wakes the loop, the callback runs on the loop."""

    SAME_PASS = False

    def make_transport(self):
        return StampedPipe()

    def test_falls_back_to_one_thread_per_fd(self):
        app = self.app
        app.add_reader(self.chan[0], lambda: None)
        app._sync_readers()
        th = app._reader_threads.get(_fileno_of(self.chan[0]))
        self.assertIsNotNone(th)
        self.assertTrue(th.thread.is_alive())
        app.remove_reader(self.chan[0])
        th.thread.join(2.0)
        self.assertFalse(th.thread.is_alive())        # stopped without data
        self.assertEqual(app._reader_threads, {})

    def test_thread_waits_for_the_callback(self):
        # level-triggered descriptor never drained: one report per pass,
        # not a flood of queued reports
        app = self.app
        app.tick_interval = 0.05
        rfd, write, drain, _close = self.chan
        calls = [0]
        sizes = []

        def ready():
            calls[0] += 1
            sizes.append(len(app._thread_ready))
            if calls[0] >= 5:
                drain()
                app.quit()
        app.add_reader(rfd, ready)
        write(b"x")
        guard = self._guard()
        app.run()
        guard.cancel()
        self.assertEqual(calls[0], 5)
        self.assertEqual(max(sizes), 0)

    def test_recording_transport_forwards_the_fallback(self):
        rec = RecordingTransport(self.tp, os.devnull)
        self.assertFalse(rec.set_readers((3,)))
        self.assertEqual(tuple(rec.ready_readers()), ())


@unittest.skipUnless(sys.platform == "win32", "Windows: select takes sockets only")
class WindowsSocketsOnly(unittest.TestCase):
    def test_a_pipe_is_refused_at_once(self):
        app = App(transport=PipeTransport(20, 5), cols=20, rows=5)
        r, w = os.pipe()
        try:
            with self.assertRaises(ValueError):
                app.add_reader(r, lambda: None)
        finally:
            os.close(r)
            os.close(w)


def _fileno_of(obj):
    return obj if isinstance(obj, int) else obj.fileno()


@unittest.skipUnless(NATIVE, "POSIX keyboard module")
class KeyboardLevel(unittest.TestCase):
    def setUp(self):
        self.r, self.w = os.pipe()          # stands in for stdin
        self.xr, self.xw = os.pipe()        # a watched descriptor
        keyboard._reset()

    def tearDown(self):
        keyboard.set_reader_fds(())
        keyboard.take_ready_fds()
        keyboard._reset()
        for fd in (self.r, self.w, self.xr, self.xw):
            os.close(fd)

    def test_ready_reader_ends_the_read(self):
        keyboard.set_reader_fds([self.xr])
        os.write(self.xw, b"!")
        t0 = time.monotonic()
        got = keyboard.pump_input(fd=self.r, first_timeout=1.0)
        self.assertEqual(got, [])
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(keyboard.take_ready_fds(), [self.xr])
        self.assertEqual(keyboard.take_ready_fds(), [])

    def test_input_and_reader_ready_together(self):
        keyboard.set_reader_fds([self.xr])
        os.write(self.xw, b"!")
        os.write(self.w, b"a")
        got = keyboard.pump_input(fd=self.r, first_timeout=1.0)
        self.assertEqual(got, ["a"])
        self.assertEqual(keyboard.take_ready_fds(), [self.xr])

    def test_unwatched_fd_forgets_its_readiness(self):
        keyboard.set_reader_fds([self.xr])
        os.write(self.xw, b"!")
        keyboard.pump_input(fd=self.r, first_timeout=1.0)
        keyboard.set_reader_fds(())
        self.assertEqual(keyboard.take_ready_fds(), [])

    def test_lone_esc_resolves_while_a_reader_stays_busy(self):
        # The watched fd is never drained: every read ends at once. The
        # ESC grace period must still run out instead of starting over.
        keyboard.set_reader_fds([self.xr])
        os.write(self.xw, b"!")
        os.write(self.w, b"\x1b")
        t0 = time.monotonic()
        got = []
        while time.monotonic() - t0 < 2.0 and "ESCAPE" not in got:
            got += keyboard.pump_input(fd=self.r, first_timeout=0.2)
        self.assertIn("ESCAPE", got)
        self.assertLess(time.monotonic() - t0, keyboard.ESC_TIMEOUT + 0.5)


@unittest.skipUnless(NATIVE, "POSIX TtyTransport")
class NestedTransports(unittest.TestCase):
    def test_newest_entered_transport_is_watched(self):
        a, b = PipeTty(), PipeTty()
        with mock.patch.object(keyboard, "RawMode", _RawStub):
            self.assertTrue(a.set_readers((101,)))
            a.enter()
            try:
                self.assertEqual(keyboard._reader_fds[0], (101,))
                b.set_readers((202,))
                self.assertEqual(keyboard._reader_fds[0], (101,))   # not entered
                b.enter()
                self.assertEqual(keyboard._reader_fds[0], (202,))
                b.exit()
                self.assertEqual(keyboard._reader_fds[0], (101,))
            finally:
                a.exit()
                a.close()
                b.close()
        self.assertEqual(keyboard._reader_fds[0], ())


if __name__ == "__main__":
    unittest.main()
