"""
Phase E2: input never waits for output.

* ``pace_interval``: the pure decision, history of (size, seconds) to the
  seconds between two animation frames.
* The loop on a made-up clock with a transport that models a slow link
  (``FakeLink``: writes block once the send buffer is full, ``last_write_s``
  reports it): a key's frame is the next frame written, with at most one
  animation frame in front of it; the animation slows down on the slow link
  and keeps ``ANIM_INTERVAL`` on an unlimited one; ``App.pace = False``
  restores the old timing; the last frame of an animation is painted.
* The fps cap waits in the read: input during the wait joins the frame,
  nothing sleeps, a frame after quit() goes out at once.
* ``Transport.input_pending``; ``App.hover = "auto"``.
"""
import os
import sys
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

from console_ui import app as app_mod  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui.app import App, pace_interval  # noqa: E402
from console_ui.transport import (PipeTransport, RecordingTransport,  # noqa: E402
                                  Transport, TtyTransport)
from console_ui.widgets import Label, Widget  # noqa: E402


# --------------------------------------------------------------------------- #
class TestPaceInterval(unittest.TestCase):
    def test_no_history_or_only_fast_writes_is_the_base(self):
        self.assertEqual(pace_interval([], 0.03), 0.03)
        self.assertEqual(pace_interval([(100000, 0.0)] * 8, 0.03), 0.03)
        self.assertEqual(pace_interval([(100000, 0.003)] * 8, 0.03), 0.03)

    def test_fast_link_is_the_base(self):
        # 10 000 chars in 5 ms = 2 MB/s: half of it takes a frame in 10 ms
        self.assertEqual(pace_interval([(10000, 0.005)], 0.03), 0.03)

    def test_half_the_measured_rate(self):
        # 10 000 chars in 50 ms = 200 000/s; half: 100 000/s -> 0.1 s a frame
        self.assertAlmostEqual(pace_interval([(10000, 0.05)], 0.03), 0.1)

    def test_bounded_at_slowest_while_the_link_is_at_most_full(self):
        # want 0.4 s (< far * slowest = 0.5): held at 4 frames a second
        self.assertAlmostEqual(pace_interval([(10000, 0.2)], 0.03, 0.25), 0.25)

    def test_far_over_budget_is_fewer_frames(self):
        # want 4 s: the full interval, not the bound
        self.assertAlmostEqual(pace_interval([(100000, 2.0)], 0.03, 0.25), 4.0)

    def test_fast_writes_recover_step_by_step(self):
        slow = [(10000, 0.05)]
        a = pace_interval(slow, 0.03)
        b = pace_interval(slow + [(10000, 0.0)], 0.03)
        c = pace_interval(slow + [(10000, 0.0)] * 3, 0.03)
        self.assertGreater(a, b)
        self.assertGreater(b, c)
        self.assertAlmostEqual(b, a / 1.2)

    def test_newer_samples_weigh_more(self):
        old_slow = [(10000, 0.2)] + [(10000, 0.05)] * 4
        self.assertLess(pace_interval(old_slow, 0.03), 0.11)

    def test_pure(self):
        h = [(10000, 0.05), (9000, 0.0)]
        self.assertEqual(pace_interval(h, 0.03), pace_interval(list(h), 0.03))
        self.assertEqual(h, [(10000, 0.05), (9000, 0.0)])


# --------------------------------------------------------------------------- #
class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeLink(Transport):
    """A link on the made-up ``clock``: ``rate`` characters a second behind
    a send buffer of ``cap`` characters (None: unlimited, writes take no
    time). ``script`` is a list of (time, event): an event is delivered by
    the first read that runs at or after its time; a read waits (moves the
    clock) at most its timeout. ``frames`` holds (start, end, text)."""
    wants_sigwinch = False

    def __init__(self, clock, rate=None, cap=0, script=(), end=None, app=None):
        self.clock, self.rate, self.cap = clock, rate, cap
        self.script = sorted(script, key=lambda e: e[0])
        self.end, self.app = end, app
        self.busy_until = 0.0
        self.frames = []
        self.timeouts = []
        self.last_write_s = 0.0

    def write(self, s):
        if not s:
            return
        c = self.clock
        t0 = c.t
        if self.rate:
            n = len(s)
            backlog = max(0.0, self.busy_until - t0) * self.rate
            over = backlog + n - self.cap
            if over > 0:
                c.t += over / self.rate
            self.busy_until = max(self.busy_until, t0) + n / self.rate
        self.last_write_s = c.t - t0
        self.frames.append((t0, c.t, s))

    def _due(self):
        return [e for e in self.script if e[0] <= self.clock.t]

    def input_pending(self):
        return bool(self._due())

    def read_events(self, first_timeout):
        c = self.clock
        self.timeouts.append(first_timeout)
        if self.end is not None and c.t >= self.end:
            self.app.quit()
            return []
        due = self._due()
        if not due and self.script and self.script[0][0] <= c.t + first_timeout:
            c.t = self.script[0][0]
            due = self._due()
        if due:
            for e in due:
                self.script.remove(e)
            return [ev for _t, ev in due]
        c.t += max(first_timeout, 1e-4)
        return []

    def size(self, fallback=None):
        return 40, 10


class Spinner(Widget):
    """Animates while ``on``; every draw shows a new number, so every
    animation frame has bytes. "x" writes KEY."""

    def __init__(self):
        super().__init__(0, 0, 40, 3)
        self.n = 0
        self.on = True
        self.key = ""

    @property
    def animating(self):
        return self.on

    def draw(self, scr, t, app, focused=False):
        self.n += 1
        scr.text(0, 0, "frame %06d %s" % (self.n, self.key), "text", "winBg")

    def on_key(self, key, app):
        if key == "x":
            self.key = "KEY"
            return True
        return False


def _app(link, **kw):
    app = App(cols=40, rows=10, transport=link)
    app.intro, app.intro_fade = None, False
    app.EOF_EMPTY_BATCHES = float("inf")
    app.screen.color_mode = "truecolor"
    for k, v in kw.items():
        setattr(app, k, v)
    sp = Spinner()
    app.add(sp)
    app.focus_i = 0
    link.app = app
    return app, sp


def _run(app, clock):
    with mock.patch.object(app_mod.time, "monotonic", clock), \
            mock.patch.object(app_mod.time, "sleep",
                              lambda s: setattr(clock, "t", clock.t + max(0.0, s))):
        app.run()


class TestSlowLink(unittest.TestCase):
    # chars/s and send buffer: a frame of ~47 chars takes ~47 ms on the
    # link, more than ANIM_INTERVAL, and every write waits for it
    RATE, CAP = 1000.0, 0

    def _key_case(self, pace, slow_tick=0.0):
        clock = Clock()
        key_at = 103.0
        link = FakeLink(clock, self.RATE, self.CAP, script=[(key_at, "x")], end=106.0)
        app, sp = _app(link, pace=pace)
        if slow_tick:
            # on_tick takes time, and the key arrives while it runs: after
            # the read of that pass, before its animation frame is composed
            def tick():
                if clock.t < key_at <= clock.t + slow_tick:
                    clock.t = key_at + slow_tick / 2
            app.on_tick = tick
        _run(app, clock)
        return link, key_at

    def _check_key_wins(self, link, key_at):
        frames = link.frames
        key_i = next(i for i, f in enumerate(frames) if "KEY" in f[2])
        in_front = [f for f in frames[:key_i] if f[1] > key_at]
        self.assertLessEqual(len(in_front), 1)        # at most the one being sent
        later = [i for i, f in enumerate(frames) if f[0] >= key_at]
        self.assertEqual(later[0], key_i)              # the next frame written

    def test_key_frame_is_next(self):
        link, key_at = self._key_case(True)
        self._check_key_wins(link, key_at)

    def test_key_frame_is_next_when_input_arrives_before_the_tick_frame(self):
        # The key arrives during on_tick, before the animation frame is
        # composed: that frame waits, the key is read first.
        link, key_at = self._key_case(True, slow_tick=0.05)
        self._check_key_wins(link, key_at)
        # without pace the animation frame of that pass goes first
        link, key_at = self._key_case(False, slow_tick=0.05)
        frames = link.frames
        key_i = next(i for i, f in enumerate(frames) if "KEY" in f[2])
        later = [i for i, f in enumerate(frames) if f[0] >= key_at]
        self.assertLess(later[0], key_i)

    def test_animation_slows_on_the_slow_link(self):
        clock = Clock()
        link = FakeLink(clock, self.RATE, self.CAP, end=105.0)
        app, sp = _app(link)
        _run(app, clock)
        starts = [f[0] for f in link.frames[:-1] if f[0] > 101.0]   # not the quit frame
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertTrue(gaps)
        # every frame takes ~47 ms on the link: paced at half the rate, a
        # frame every ~94 ms, not every ANIM_INTERVAL
        self.assertGreater(min(gaps), 1.8 * app.ANIM_INTERVAL)
        # link busy at most about half of the time
        busy = sum(len(f[2]) for f in link.frames[:-1] if f[0] > 101.0) / self.RATE
        self.assertLess(busy / (starts[-1] - starts[0]), 0.7)

    def test_unlimited_link_keeps_anim_interval(self):
        for pace in (True, False):
            clock = Clock()
            link = FakeLink(clock, None, end=102.0)
            app, sp = _app(link, pace=pace)
            _run(app, clock)
            anim = [t for t in link.timeouts[3:-1]]
            self.assertTrue(anim)
            self.assertTrue(all(abs(t - app.ANIM_INTERVAL) < 1e-9 for t in anim), anim[:5])

    def test_pace_off_is_the_old_timing(self):
        clock = Clock()
        link = FakeLink(clock, self.RATE, self.CAP, end=102.0)
        app, sp = _app(link, pace=False)
        _run(app, clock)
        self.assertTrue(all(abs(t - app.ANIM_INTERVAL) < 1e-9 for t in link.timeouts[3:-1]))
        self.assertIsNone(app._pace_log)

    def test_last_frame_of_an_animation_is_painted(self):
        clock = Clock()
        link = FakeLink(clock, self.RATE, self.CAP, end=104.0)
        app, sp = _app(link)

        def tick():
            if clock.t >= 102.0 and sp.on:
                sp.on = False             # stops; this pass's frame is the last
                sp.key = "DONE"
        app.on_tick = tick
        _run(app, clock)
        last = [f for f in link.frames if "DONE" in f[2]]
        self.assertTrue(last, "the final state was never written")

    def test_recording_link_is_inert(self):
        # A transport that reports no write time never slows anything.
        clock = Clock()
        link = FakeLink(clock, None, end=101.0)
        rec = RecordingTransport(link, os.devnull)
        app, sp = _app(link)
        app.transport = rec
        _run(app, clock)
        self.assertEqual(app._anim_interval(), app.ANIM_INTERVAL)


# --------------------------------------------------------------------------- #
class TestFpsCapRead(unittest.TestCase):
    def test_input_during_the_cap_joins_the_frame_and_nothing_sleeps(self):
        clock = Clock()
        # "x" right after the start; "y" 10 ms later, inside the 1/30 s cap
        link = FakeLink(clock, None, script=[(100.5, "a"), (100.51, "b")], end=101.0)
        app, sp = _app(link, fps=30)
        sp.on = False
        app.tick_interval = 0.2
        seen = []
        orig = app._dispatch
        app._dispatch = lambda ev: (seen.append((clock.t, ev)), orig(ev))[1]
        slept = []
        with mock.patch.object(app_mod.time, "monotonic", clock), \
                mock.patch.object(app_mod.time, "sleep", lambda s: slept.append(s)):
            # a first input frame so that the cap is armed for "a"
            app._last_input_paint = 100.49
            app.run()
        self.assertEqual(slept, [])
        self.assertEqual([e for _t, e in seen if e in ("a", "b")], ["a", "b"])
        # one frame after both keys, at the cap's due time
        after = [f for f in link.frames if f[0] >= 100.5]
        self.assertGreaterEqual(after[0][0], 100.49 + 1 / 30.0 - 1e-9)
        self.assertGreaterEqual(after[0][0], 100.51)
        # the read after "a" waited only the rest of the cap
        rest = 100.49 + 1 / 30.0 - 100.5
        self.assertTrue(any(abs(t - rest) < 1e-6 for t in link.timeouts), link.timeouts)

    def test_pace_off_sleeps_as_before(self):
        clock = Clock()
        link = FakeLink(clock, None, script=[(100.5, "a")], end=101.0)
        app, sp = _app(link, pace=False)
        sp.on = False
        slept = []
        with mock.patch.object(app_mod.time, "monotonic", clock), \
                mock.patch.object(app_mod.time, "sleep", lambda s: slept.append(s)):
            app._last_input_paint = 100.49
            app.run()
        self.assertEqual(len(slept), 1)

    def test_frame_after_quit_is_not_held(self):
        app = App(cols=40, rows=10, transport=PipeTransport(40, 10))
        app._running = False
        app._had_input = True
        app._last_input_paint = app_mod.time.monotonic()
        paints = []
        app.repaint = lambda: paints.append(1)
        with mock.patch.object(app_mod.time, "sleep", lambda s: None):
            app._present_if_needed(force=True)
        self.assertEqual(paints, [1])

    def test_run_async_does_not_sleep_in_the_cap(self):
        import asyncio
        tp = PipeTransport(40, 10)
        app = App(transport=tp)
        app.tick_interval = 0.02
        app.intro, app.intro_fade = None, False
        seen = []

        class W(Widget):
            def draw(self, scr, t, a, focused=False):
                pass

            def on_key(self, key, a):
                seen.append(key)
                if key == "q":
                    a.quit()
                return True
        app.add(W(0, 0, 5, 1))
        app.focus_i = 0
        tp.feed("a")

        def no_sleep(s):
            raise AssertionError("time.sleep(%r) in the loop" % s)

        async def main():
            async def keys():
                await asyncio.sleep(0.05)
                tp.feed("b")
                await asyncio.sleep(0.005)
                tp.feed("c")
                await asyncio.sleep(0.1)
                tp.feed("q")
            k = asyncio.ensure_future(keys())
            await asyncio.wait_for(app.run_async(), 5)
            await k
        with mock.patch.object(app_mod.time, "sleep", no_sleep):
            asyncio.run(main())
        self.assertEqual(seen, ["a", "b", "c", "q"])


# --------------------------------------------------------------------------- #
class TestForwardedInput(unittest.TestCase):
    """X5.5: an input pass that writes nothing (the key is only forwarded,
    as a multiplexer client forwards it to its server) does not start the
    ``1/fps`` interval; the frame that shows the key's effect, which comes
    a moment later through a reader (a timer here: it is paced the same
    way), is painted in the pass it arrives. Frames after a frame that did
    write stay capped."""

    FPS = 20                                  # a 50 ms cap: easy to tell apart

    def _app(self, script, end, forward=True, echo_delay=0.001, now=False):
        clock = Clock()
        link = FakeLink(clock, None, script=script, end=end)
        app = App(cols=40, rows=10, transport=link)
        app.intro, app.intro_fade = None, False
        app.EOF_EMPTY_BATCHES = float("inf")
        app.caret_blink = 0
        app.idle_repaint = "auto"
        app.fps = self.FPS
        lab = Label(1, 1, "start")
        app.add(lab)
        link.app = app
        echoes = []                           # (key, time the echo arrived)

        def echo(key):
            echoes.append((key, clock.t))
            lab.text_ = "echo %s %d" % (key, len(echoes))
            app.invalidate(now=now)

        def capture(a, key):
            if not isinstance(key, str):
                return key
            if forward:                       # nothing changes on screen now
                a.call_later(echo_delay, echo, key)
            else:                             # the key itself changes the screen
                lab.text_ = "key %s %d" % (key, clock.t * 1000)
            return None
        app.key_capture = capture
        return app, link, clock, echoes

    @staticmethod
    def _frame_at(link, t):
        """Start time of the first frame written at or after ``t``."""
        return next(f[0] for f in link.frames if f[0] >= t - 1e-9)

    def test_echo_after_a_quiet_interval_is_painted_when_it_arrives(self):
        keys = [(100.5 + i * 0.2, "k%d" % i) for i in range(5)]   # 200 ms apart
        app, link, clock, echoes = self._app(keys, end=101.6)
        _run(app, clock)
        self.assertEqual(len(echoes), 5)
        for key, t in echoes:
            # the key's own pass wrote nothing ...
            self.assertFalse([f for f in link.frames if t - 0.001 - 1e-9 <= f[0] < t - 1e-9])
            # ... and the echo frame went out in the pass that ran the echo,
            # not 1/fps after the key's pass
            self.assertAlmostEqual(self._frame_at(link, t), t, places=9)

    def test_echo_shortly_after_a_painted_frame_still_waits(self):
        # Two echoes 20 ms apart: the second follows a frame that wrote, so
        # it is held until 1/fps after it.
        keys = [(100.5, "a"), (100.52, "b")]
        app, link, clock, echoes = self._app(keys, end=101.0)
        _run(app, clock)
        (_ka, ta), (_kb, tb) = echoes
        self.assertAlmostEqual(self._frame_at(link, ta), ta, places=9)
        self.assertAlmostEqual(self._frame_at(link, tb), ta + 1.0 / self.FPS, places=6)

    def test_echo_marked_now_is_not_held(self):
        # invalidate(now=True): the second echo, 20 ms after a painted
        # frame, goes out when it arrives; a later plain frame is capped
        # from it again
        keys = [(100.5, "a"), (100.52, "b")]
        app, link, clock, echoes = self._app(keys, end=101.0, now=True)
        _run(app, clock)
        (_ka, ta), (_kb, tb) = echoes
        self.assertAlmostEqual(self._frame_at(link, ta), ta, places=9)
        self.assertAlmostEqual(self._frame_at(link, tb), tb, places=9)
        self.assertFalse(app._paint_now)
        self.assertAlmostEqual(app._last_input_paint, tb, places=9)

    def test_held_forwarded_key_paints_at_most_fps_frames_a_second(self):
        # auto-repeat at 100 Hz, every echo 1 ms after its key
        keys = [(100.5 + i * 0.01, "r") for i in range(100)]
        app, link, clock, echoes = self._app(keys, end=101.7)
        _run(app, clock)
        self.assertEqual(len(echoes), 100)
        n = len([f for f in link.frames if 100.5 <= f[0] < 101.5])
        self.assertLessEqual(n, self.FPS + 1)
        self.assertGreaterEqual(n, self.FPS - 2)          # and not starved
        row = "".join(app.screen.ch[40:80])
        self.assertIn("echo r 100", row)                  # the last state shown

    def test_held_key_that_changes_the_screen_is_still_capped(self):
        keys = [(100.5 + i * 0.01, "r") for i in range(100)]
        app, link, clock, echoes = self._app(keys, end=101.7, forward=False)
        _run(app, clock)
        n = len([f for f in link.frames if 100.5 <= f[0] < 101.5])
        self.assertLessEqual(n, self.FPS + 1)
        self.assertGreaterEqual(n, self.FPS - 2)

    def test_idle_app_wakes_no_more_than_before(self):
        # no input: the reads wait tick_interval each, also after a
        # forwarded key whose echo has been painted
        app, link, clock, echoes = self._app([(100.5, "a")], end=103.0)
        app.tick_interval = 0.2
        _run(app, clock)
        later = [t for t in link.timeouts[-8:-1]]
        self.assertTrue(later)
        self.assertTrue(all(abs(t - 0.2) < 1e-9 for t in later), link.timeouts)
        # about 2.5 s / 0.2 s reads, plus the key's and the echo's passes
        self.assertLessEqual(len(link.timeouts), 2.5 / 0.2 + 6)

    def test_unknown_repaint_counts_as_written(self):
        # a repaint() replaced by the application says nothing about bytes:
        # the interval starts as before
        app = App(cols=40, rows=10, transport=PipeTransport(40, 10))
        app.repaint = lambda: setattr(app, "_last_paint", app_mod.time.monotonic())
        app._had_input = True
        app._present_if_needed(force=True)
        self.assertGreater(app._last_input_paint, 0.0)

    def test_frame_that_wrote_nothing_keeps_the_interval_start(self):
        app = App(cols=40, rows=10, transport=PipeTransport(40, 10))
        app.intro, app.intro_fade = None, False
        app.repaint()                         # first frame: everything
        app._last_input_paint = 5.0
        app._had_input = True
        app._present_if_needed(force=True)    # nothing changed: nothing sent
        self.assertFalse(app._frame_sent)
        self.assertEqual(app._last_input_paint, 5.0)
        app.add(Label(1, 1, "x"))
        app._had_input = True
        app._present_if_needed(force=True)
        self.assertTrue(app._frame_sent)
        self.assertGreater(app._last_input_paint, 5.0)


# --------------------------------------------------------------------------- #
class TestInputPending(unittest.TestCase):
    def test_defaults(self):
        self.assertFalse(Transport().input_pending())
        tp = PipeTransport(10, 5)
        self.assertFalse(tp.input_pending())
        tp.feed("a")
        self.assertTrue(tp.input_pending())
        self.assertTrue(RecordingTransport(tp, os.devnull).input_pending())

    def test_tty_transport_without_raw_mode_knows_nothing(self):
        self.assertFalse(TtyTransport().input_pending())
        self.assertFalse(keyboard.input_pending())

    def test_tty_transport_with_a_stub_keyboard(self):
        with mock.patch.object(keyboard, "input_pending", lambda fd=None: True):
            self.assertTrue(TtyTransport().input_pending())

    @unittest.skipIf(sys.platform == "win32", "POSIX select() path")
    def test_posix_select_and_buffer(self):
        r, w = os.pipe()
        try:
            saved = keyboard._raw_on[0]
            keyboard._raw_on[0] = r
            keyboard._BUF.clear()
            self.assertFalse(keyboard.input_pending())
            os.write(w, b"a")
            self.assertTrue(keyboard.input_pending())
            os.read(r, 1)
            keyboard._BUF.extend(b"\x1b[")          # a sequence half read
            self.assertTrue(keyboard.input_pending())
            keyboard._BUF.clear()
            keyboard._raw_on[0] = None
            os.write(w, b"a")
            self.assertFalse(keyboard.input_pending())   # no RawMode entered
        finally:
            keyboard._raw_on[0] = saved
            keyboard._BUF.clear()
            os.close(r)
            os.close(w)

    def test_tick_frame_held_once_when_input_waits(self):
        tp = PipeTransport(40, 10)
        app = App(transport=tp)
        app._running = True
        app._had_input = False
        tp.feed("a")
        self.assertTrue(app._hold_tick_frame())
        self.assertFalse(app._hold_tick_frame())      # at most once in a row
        app.pace = False
        app._input_skip = False
        self.assertFalse(app._hold_tick_frame())

    def test_a_transport_of_ones_own_without_input_pending(self):
        """A transport that is not a ``Transport`` subclass and was written
        before ``input_pending()`` existed has none. No frame is held for
        input then, and the loop runs as it did."""
        class Own:
            wants_sigwinch = False

            def __init__(self):
                self.out = []
                self.batches = [[], [], ["a"], [], ["EOF"]]

            def write(self, s):
                self.out.append(s)

            def flush(self):
                pass

            def read_events(self, first_timeout):
                return self.batches.pop(0) if self.batches else ["EOF"]

            def size(self, fallback=None):
                return 40, 10

            def enter(self, **kw):
                pass

            def exit(self):
                pass

            def wake(self):
                pass

            def bg_color(self):
                return None

            def set_title(self, s):
                pass

        self.assertFalse(hasattr(Own, "input_pending"))
        app = App(transport=Own())
        app._running = True
        app._had_input = False
        self.assertFalse(app._hold_tick_frame())
        app = App(transport=Own())
        app.intro = None
        app.run()                               # idle ticks, a key, the end: no error
        self.assertTrue(app.transport.out)

    def test_input_frames_are_never_held(self):
        tp = PipeTransport(40, 10)
        app = App(transport=tp)
        app._running = True
        app._had_input = True
        tp.feed("a")
        self.assertFalse(app._hold_tick_frame())
        app._had_input = False
        app._ran_posted = True
        self.assertFalse(app._hold_tick_frame())


# --------------------------------------------------------------------------- #
class TestHoverAuto(unittest.TestCase):
    def _env(self, **kw):
        env = {k: v for k, v in os.environ.items()
               if k not in ("SSH_CONNECTION", "SSH_CLIENT")}
        env.update(kw)
        return mock.patch.dict(os.environ, env, clear=True)

    def test_auto_is_on_locally_and_off_over_ssh(self):
        app = App(cols=20, rows=5)
        app.hover = "auto"
        with self._env():
            self.assertTrue(app._hover_on())
        with self._env(SSH_CONNECTION="10.0.0.1 5000 10.0.0.2 22"):
            self.assertFalse(app._hover_on())
        with self._env(SSH_CLIENT="10.0.0.1 5000 22"):
            self.assertFalse(app._hover_on())

    def test_true_and_false_keep_their_meaning(self):
        app = App(cols=20, rows=5)
        with self._env(SSH_CONNECTION="x"):
            app.hover = True
            self.assertTrue(app._hover_on())
            app.hover = False
            self.assertFalse(app._hover_on())
        self.assertIs(App.hover, False)

    def test_run_asks_for_no_motion_tracking_over_ssh(self):
        calls = []

        class T(PipeTransport):
            def enter(self, **kw):
                calls.append(kw.get("hover"))
                PipeTransport.enter(self, **kw)

        for env, want in (({}, True), ({"SSH_CONNECTION": "x"}, False)):
            tp = T(20, 5)
            app = App(transport=tp)
            app.hover = "auto"
            app.intro, app.intro_fade = None, False
            tp.close()
            with self._env(**env):
                app.run()
            self.assertIs(calls[-1], want)


if __name__ == "__main__":
    unittest.main()
