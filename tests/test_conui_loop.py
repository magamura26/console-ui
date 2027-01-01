"""
Tests for App's event loop after the pump_input / _present_if_needed split.

Headless: keyboard.RawMode is a no-op, keyboard.pump_input replays scripted
batches, termsize.get_terminal_size is pinned to the App's own size (so the
idle-tick fallback poll is a no-op), and App.repaint is wrapped or replaced by
a counter. Nothing touches stdout, termios or a real console.

What is pinned:
  * one batch of N events -> exactly one repaint (plus the initial one);
  * an empty batch (idle tick) -> still exactly one repaint, never skipped;
  * on_tick() runs once per loop iteration, idle or not;
  * a ("RESIZE", cols, rows, None) tuple through _dispatch resizes the Screen,
    marks every cell dirty and calls on_resize (unless a modal is up);
  * the SIGWINCH flag is consumed by _present_if_needed;
  * the 30 Hz cap only ever waits after input, never on an idle tick;
  * invalidate() / _needs_paint gating;
  * _modal_loop: type-ahead in the opening batch reaches the popup and its
    leftovers flow back to the main loop; RESIZE inside a modal is applied.
"""
import contextlib
import datetime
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
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard
from console_ui import termsize
from console_ui import app as app_mod
from console_ui import dialogs
from console_ui.app import App
from console_ui.widgets import Widget

COLS, ROWS = 80, 24


class _NoOpRawMode:
    def __init__(self, fd=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _ScriptedPump:
    """keyboard.pump_input stand-in: returns the scripted batches in order,
    then empty (idle) batches forever. Records every call's first_timeout."""

    def __init__(self, batches):
        self.batches = [list(b) for b in batches]
        self.calls = []

    def __call__(self, fd=None, first_timeout=None):
        self.calls.append(first_timeout)
        return self.batches.pop(0) if self.batches else []


class _LoopApp(App):
    """App with counters; quits from on_tick after ``max_ticks`` iterations
    unless something quit it earlier."""

    def __init__(self, max_ticks=None, **kw):
        super().__init__(cols=COLS, rows=ROWS, **kw)
        self.ticks = 0
        self.dispatched = []
        self.max_ticks = max_ticks

    def on_tick(self):
        self.ticks += 1
        if self.max_ticks is not None and self.ticks >= self.max_ticks:
            self.quit()

    def _dispatch(self, key):
        self.dispatched.append(key)
        super()._dispatch(key)


def _fixed_size(fallback=(COLS, ROWS)):
    return os.terminal_size((COLS, ROWS))


class _LoopCase(unittest.TestCase):
    """Common patching: no raw mode, scripted pump, pinned terminal size."""

    def run_app(self, app, batches):
        pump = _ScriptedPump(batches)
        repaints = []
        real_repaint = app.repaint
        app.repaint = lambda: (repaints.append(1), real_repaint())[1]
        with mock.patch.object(keyboard, "RawMode", _NoOpRawMode), \
                mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size), \
                contextlib.redirect_stdout(io.StringIO()):
            app.run()
        return pump, len(repaints)


# --------------------------------------------------------------------------- #
class TestRunLoopBatching(_LoopCase):
    def test_one_batch_of_five_keys_is_one_repaint(self):
        app = _LoopApp()
        # CTRL_Q as the fifth event quits from inside the batch, so the loop
        # runs exactly one iteration: initial repaint + one per batch = 2.
        _, repaints = self.run_app(app, [["a", "b", "c", "d", "CTRL_Q"]])
        self.assertEqual(app.dispatched, ["a", "b", "c", "d", "CTRL_Q"])
        self.assertEqual(repaints, 2)
        self.assertEqual(app.ticks, 1)

    def test_empty_batch_still_repaints_once(self):
        # Idle tick: no events, on_tick quits, but the frame is still
        # presented — worker threads in consumers rely on this.
        app = _LoopApp(max_ticks=1)
        _, repaints = self.run_app(app, [[]])
        self.assertEqual(app.dispatched, [])
        self.assertEqual(repaints, 2)          # initial + the idle tick

    def test_on_tick_runs_every_iteration_idle_or_not(self):
        app = _LoopApp(max_ticks=3)
        pump, repaints = self.run_app(app, [[], ["a"], []])
        self.assertEqual(app.ticks, 3)
        self.assertEqual(app.dispatched, ["a"])
        self.assertEqual(repaints, 4)          # initial + one per iteration
        # Every pump blocked for at most one tick interval.
        self.assertEqual(pump.calls, [app.tick_interval] * 3)

    def test_quit_mid_batch_drops_the_rest_of_that_batch(self):
        app = _LoopApp()
        self.run_app(app, [["a", "CTRL_Q", "z"]])
        self.assertEqual(app.dispatched, ["a", "CTRL_Q"])

    def test_idle_tick_polls_terminal_size_as_fallback(self):
        # No SIGWINCH / RESIZE record ever arrives (msvcrt fallback, odd
        # terminals): the idle tick still notices the terminal changed.
        app = _LoopApp(max_ticks=1)
        calls = []

        def grown(fallback=(COLS, ROWS)):
            calls.append(1)
            return os.terminal_size((COLS + 10, ROWS + 2))

        pump = _ScriptedPump([[]])
        app.repaint = lambda: None
        with mock.patch.object(keyboard, "RawMode", _NoOpRawMode), \
                mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size", grown):
            app.run()
        self.assertEqual((app.screen.cols, app.screen.rows), (COLS + 10, ROWS + 2))
        self.assertGreaterEqual(len(calls), 1)


# --------------------------------------------------------------------------- #
class TestLostStdin(_LoopCase):
    """pump_input returning [] instantly forever (EOF stdin) must end run()
    rather than busy-loop; a real idle tick (which takes tick_interval) is
    never mistaken for it."""

    def test_instant_empty_batches_quit_the_loop(self):
        app = _LoopApp()                             # no max_ticks: only EOF can stop it
        _, repaints = self.run_app(app, [])          # scripted pump: [] forever, instantly
        self.assertTrue(app._stdin_gone)
        self.assertEqual(app.ticks, App.EOF_EMPTY_BATCHES)
        self.assertFalse(app._running)

    def test_slow_idle_ticks_do_not_count(self):
        app = _LoopApp(max_ticks=App.EOF_EMPTY_BATCHES + 5)
        app.tick_interval = 0.004                    # keep the test quick

        def slow_pump(fd=None, first_timeout=None):
            time.sleep(first_timeout)                # a real pump blocks for the timeout
            return []
        with mock.patch.object(keyboard, "RawMode", _NoOpRawMode), \
                mock.patch.object(keyboard, "pump_input", slow_pump), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size), \
                contextlib.redirect_stdout(io.StringIO()):
            app.run()
        self.assertFalse(app._stdin_gone)
        self.assertEqual(app.ticks, App.EOF_EMPTY_BATCHES + 5)

    def test_a_wait_under_a_millisecond_does_not_count(self):
        # Something is due in a quarter of a millisecond for many passes: the
        # Windows console waits in whole milliseconds, so each read is a poll
        # that returns empty at once. The keyboard is not gone.
        app = _LoopApp(max_ticks=App.EOF_EMPTY_BATCHES * 3)
        app.tick_interval = 0.00025
        self.run_app(app, [])                        # [] forever, instantly
        self.assertFalse(app._stdin_gone)
        self.assertEqual(app.ticks, App.EOF_EMPTY_BATCHES * 3)

    def test_short_waits_between_instant_reads_do_not_clear_the_count(self):
        # A stdin that is gone is still found when short waits are mixed in.
        app = _LoopApp()
        waits = iter([0.2, 0.00025] * (App.EOF_EMPTY_BATCHES * 2))
        app._read_timeout = lambda: next(waits)
        self.run_app(app, [])
        self.assertTrue(app._stdin_gone)
        self.assertEqual(app.ticks, App.EOF_EMPTY_BATCHES * 2 - 1)

    def test_an_event_resets_the_count(self):
        app = _LoopApp(max_ticks=App.EOF_EMPTY_BATCHES + 10)
        batches = [[]] * (App.EOF_EMPTY_BATCHES - 1) + [["a"]] + [[]] * 20
        self.run_app(app, batches)
        self.assertFalse(app._stdin_gone)
        self.assertEqual(app.dispatched, ["a"])

    def test_modal_returns_none_when_stdin_is_gone(self):
        app = App(cols=COLS, rows=ROWS)
        app.repaint = lambda: None
        with mock.patch.object(keyboard, "pump_input", _ScriptedPump([])), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size):
            res = app.popup_list(2, 3, 10, ["a", "b"])
        self.assertIsNone(res)
        self.assertTrue(app._stdin_gone)
        self.assertIsNone(app.overlay)


# --------------------------------------------------------------------------- #
class TestPasteWhileModal(_LoopCase):
    """A ("PASTE", text) event is a 2-tuple: a popup or dialog that only
    knows mouse tuples must ignore it, not crash. Some terminals paste on
    right click, right into the menu that same click opened."""

    DIALOGS = {
        "popup_list": lambda a: a.popup_list(1, 1, None, ["one", "two"]),
        "popup_calendar": lambda a: a.popup_calendar(
            1, 1, datetime.date(2026, 1, 5)),
        "menu": lambda a: a._menu_loop(
            1, 1, [{"label": "one"}, {"label": "two"}], 0),
        "choose": lambda a: a.choose("t", ["one", "two"]),
        "confirm": lambda a: a.confirm("t", "x"),
        "input_box": lambda a: a.input_box("t", "p", "v"),
        "file_dialog": lambda a: a.file_dialog("t"),
        "keys_dialog": lambda a: a.keys_dialog(save=False),
        "palette": lambda a: dialogs.command_palette(a, [("one", None)]),
    }

    def test_paste_is_ignored_or_typed_never_a_crash(self):
        for name, open_dialog in self.DIALOGS.items():
            with self.subTest(dialog=name):
                app = _LoopApp()
                closed = []

                def capture(a, key, open_dialog=open_dialog):
                    if key != "o":
                        return key
                    open_dialog(a)
                    closed.append(True)
                    a.quit()
                    return None
                app.key_capture = capture
                self.run_app(app, [["o"], [("PASTE", "zz")], ["ESCAPE"], ["ESCAPE"]])
                self.assertEqual(closed, [True])


class TestQuitWhileModal(_LoopCase):
    """``quit()`` while a dialog of the running loop is open (a signal
    handler's ``post``, a timer) closes the dialog: it returns None and
    ``run()`` ends, without waiting for input that never comes."""

    def _run_with_dialog(self, how):
        app = _LoopApp()
        got = []

        def capture(a, key):
            if key != "o":
                return key
            if how == "post":
                a.post(a.quit)
            else:
                a.call_later(0, a.quit)
            got.append(a.confirm("t", "x"))
            got.append(a.input_box("t", "p", "v"))      # opened after the quit
            return None
        app.key_capture = capture
        self.run_app(app, [["o"]])
        return app, got

    def test_posted_quit_closes_the_dialog(self):
        app, got = self._run_with_dialog("post")
        self.assertEqual(got, [False, None])
        self.assertFalse(app._stdin_gone)       # not the lost-stdin guard
        self.assertFalse(app._running)
        self.assertIsNone(app.overlay)
        self.assertLess(app.ticks, 10)

    def test_timer_quit_closes_the_dialog(self):
        app, got = self._run_with_dialog("timer")
        self.assertEqual(got, [False, None])
        self.assertFalse(app._stdin_gone)
        self.assertLess(app.ticks, 10)

    def test_a_dialog_outside_run_is_not_affected(self):
        app = App(cols=COLS, rows=ROWS)
        app.repaint = lambda: None
        with mock.patch.object(keyboard, "pump_input", _ScriptedPump([["ENTER"]])), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size):
            self.assertEqual(app.popup_list(2, 3, 10, ["a", "b"]), 0)


# --------------------------------------------------------------------------- #
class TestMouseMoveOnlyBatch(_LoopCase):
    """A batch of nothing but MOUSE_MOVE that changes nothing is not painted;
    the idle tick and every other batch still are."""

    MOVE = ("MOUSE_MOVE", 5, 5, None)

    def test_move_only_batch_skips_the_paint(self):
        app = _LoopApp()
        _, repaints = self.run_app(app, [[self.MOVE, self.MOVE], [self.MOVE], ["CTRL_Q"]])
        self.assertEqual(len(app.dispatched), 4)
        self.assertEqual(repaints, 2)          # initial + the CTRL_Q batch

    def test_idle_tick_still_paints(self):
        app = _LoopApp(max_ticks=2)
        _, repaints = self.run_app(app, [[self.MOVE], []])
        self.assertEqual(repaints, 2)          # initial + idle tick, not the move

    def test_move_that_hides_a_tooltip_paints(self):
        app = _LoopApp()
        app._tip = (["tip"], 1, 1)
        _, repaints = self.run_app(app, [[self.MOVE], ["CTRL_Q"]])
        self.assertIsNone(app._tip)
        self.assertEqual(repaints, 3)

    def test_mixed_batch_paints(self):
        app = _LoopApp()
        _, repaints = self.run_app(app, [[self.MOVE, ("MOUSE_DOWN", 5, 5, 0)], ["CTRL_Q"]])
        self.assertEqual(repaints, 3)

    def test_invalidate_during_move_batch_paints(self):
        app = _LoopApp()
        app.on_tick = lambda: app.invalidate()
        _, repaints = self.run_app(app, [[self.MOVE], ["CTRL_Q"]])
        self.assertEqual(repaints, 3)


# --------------------------------------------------------------------------- #
class TestResize(unittest.TestCase):
    def _app(self):
        a = App(cols=COLS, rows=ROWS)
        a.repaint = lambda: None
        return a

    def test_resize_tuple_resizes_screen_and_calls_on_resize(self):
        a = self._app()
        seen = []
        a.on_resize = lambda app: seen.append(app)
        a._dispatch(("RESIZE", 120, 40, None))
        self.assertEqual((a.cols, a.rows), (120, 40))
        self.assertEqual((a.screen.cols, a.screen.rows), (120, 40))
        self.assertEqual(seen, [a])
        # Every cell is scheduled for repaint.
        self.assertTrue(all(a.screen._dirty))
        self.assertEqual(len(a.screen._dirty), 120 * 40)

    def test_resize_tuple_without_on_resize_is_fine(self):
        a = self._app()
        a._dispatch(("RESIZE", 90, 30, None))       # must not raise
        self.assertEqual((a.screen.cols, a.screen.rows), (90, 30))

    def test_same_size_resize_is_a_noop(self):
        a = self._app()
        seen = []
        a.on_resize = lambda app: seen.append(app)
        a.screen.clear("text", "desktopBg")
        a.screen.render(a.palette)                  # clean slate: nothing dirty
        a._dispatch(("RESIZE", COLS, ROWS, None))
        self.assertEqual(seen, [])
        self.assertFalse(any(a.screen._dirty))

    def test_on_resize_suppressed_while_overlay_is_up(self):
        a = self._app()
        seen = []
        a.on_resize = lambda app: seen.append(app)
        a.overlay = lambda scr: None
        a._dispatch(("RESIZE", 100, 30, None))
        self.assertEqual((a.screen.cols, a.screen.rows), (100, 30))
        self.assertEqual(seen, [])

    def test_on_resize_suppressed_under_overlay_is_replayed_after(self):
        a = self._app()
        seen = []
        a.on_resize = lambda app: seen.append((app.cols, app.rows))
        a.overlay = lambda scr: None
        a._dispatch(("RESIZE", 100, 30, None))
        a._present_if_needed(force=True)             # still modal: nothing
        self.assertEqual(seen, [])
        self.assertTrue(a._resize_deferred)
        a.overlay = None
        a.screen._dirty = bytearray(len(a.screen.ch))
        a._needs_paint = False
        a._present_if_needed()                       # not forced: replay paints
        self.assertEqual(seen, [(100, 30)])
        self.assertFalse(a._resize_deferred)
        self.assertTrue(all(a.screen._dirty))
        a._present_if_needed()                       # once only
        self.assertEqual(seen, [(100, 30)])

    def test_sigwinch_flag_is_consumed_by_present(self):
        a = self._app()
        seen = []
        a.on_resize = lambda app: seen.append(app)
        a._resize_pending = True
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fallback=None: os.terminal_size((100, 50))):
            a._present_if_needed(force=True)
        self.assertFalse(a._resize_pending)
        self.assertEqual((a.screen.cols, a.screen.rows), (100, 50))
        self.assertEqual(seen, [a])

    def test_resize_signal_handler_only_sets_the_flag(self):
        a = self._app()
        token = a._install_resize_signal()
        try:
            if token is None:                       # Windows: no SIGWINCH
                self.assertFalse(hasattr(app_mod.signal, "SIGWINCH"))
                return
            sig, _prev = token
            handler = app_mod.signal.getsignal(sig)
            handler(sig, None)
            self.assertTrue(a._resize_pending)
            self.assertEqual((a.screen.cols, a.screen.rows), (COLS, ROWS))  # deferred
        finally:
            a._restore_resize_signal(token)


# --------------------------------------------------------------------------- #
class TestPresentIfNeeded(unittest.TestCase):
    def _app(self):
        a = App(cols=COLS, rows=ROWS)
        a.paints = 0

        def paint():
            a.paints += 1
            a._last_paint = time.monotonic()
            a._needs_paint = False
        a.repaint = paint
        return a

    def test_not_forced_and_not_invalidated_does_not_paint(self):
        a = self._app()
        a._needs_paint = False
        a._present_if_needed()
        self.assertEqual(a.paints, 0)

    def test_invalidate_causes_exactly_one_paint(self):
        a = self._app()
        a._needs_paint = False
        a.invalidate()
        a._present_if_needed()
        a._present_if_needed()
        self.assertEqual(a.paints, 1)

    def test_force_paints_even_when_clean(self):
        a = self._app()
        a._needs_paint = False
        a._present_if_needed(force=True)
        self.assertEqual(a.paints, 1)

    def test_cap_waits_only_after_input(self):
        a = self._app()
        a.repaint()                                  # _last_paint = now
        sleeps = []
        with mock.patch.object(app_mod.time, "sleep", lambda s: sleeps.append(s)):
            a._had_input = False
            a._present_if_needed(force=True)         # idle tick: never delayed
            self.assertEqual(sleeps, [])
            a._had_input = True
            a._present_if_needed(force=True)         # lone key after idle: at once
            self.assertEqual(sleeps, [])
            a._had_input = True
            a._present_if_needed(force=True)         # second input frame: paced
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 0)
        # The wait is 'next due time minus now'; with a coarse clock (Windows,
        # Python 3.9) that comes out one float step over the period.
        self.assertLessEqual(sleeps[0], 1.0 / a.fps + 1e-9)
        self.assertFalse(a._had_input)               # consumed
        self.assertEqual(a.paints, 4)

    def test_cap_measured_from_last_input_paint_not_idle_paint(self):
        # Input frame, then an idle paint right away, then a key: the idle
        # paint must not push the key's frame back by 1/fps.
        a = self._app()
        a._had_input = True
        a._present_if_needed(force=True)
        a._last_input_paint -= 1.0                   # pretend that was a while ago
        a._had_input = False
        a._present_if_needed(force=True)             # idle paint just now
        with mock.patch.object(app_mod.time, "sleep") as sl:
            a._had_input = True
            a._present_if_needed(force=True)
        sl.assert_not_called()
        self.assertEqual(a.paints, 3)

    def test_cap_skipped_after_full_pump_batch(self):
        # A batch that filled PUMP_MAX means more input is queued: paint at
        # once instead of pacing the backlog to PUMP_MAX events per frame.
        a = self._app()
        a.repaint()
        with mock.patch.object(keyboard, "pump_input",
                               _ScriptedPump([["x"] * keyboard.PUMP_MAX, ["y"]])), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size), \
                mock.patch.object(app_mod.time, "sleep") as sl:
            a._pump()
            self.assertTrue(a._backlog)
            a._present_if_needed(force=True)
            sl.assert_not_called()
            a._pump()                                # short batch: paced again
            self.assertFalse(a._backlog)
            a._present_if_needed(force=True)
            self.assertEqual(sl.call_count, 1)

    def test_cap_does_not_wait_when_enough_time_passed(self):
        a = self._app()
        a._last_paint = time.monotonic() - 1.0
        a._had_input = True
        with mock.patch.object(app_mod.time, "sleep") as sl:
            a._present_if_needed(force=True)
        sl.assert_not_called()

    def test_real_repaint_clears_needs_paint(self):
        a = App(cols=40, rows=10)
        a.invalidate()
        with contextlib.redirect_stdout(io.StringIO()):
            a.repaint()
        self.assertFalse(a._needs_paint)
        self.assertGreater(a._last_paint, 0.0)

    def test_fps_class_attr(self):
        self.assertEqual(App.fps, 30)


# --------------------------------------------------------------------------- #
class _Opener(Widget):
    """ENTER opens popup_list over three items; any other key is recorded and
    quits the app."""
    kind = "opener"

    def __init__(self):
        super().__init__(2, 2, 10, 1)
        self.results = []
        self.other = []

    def on_key(self, key, app):
        if key == "ENTER":
            self.results.append(app.popup_list(2, 3, 10, ["a", "b", "c"]))
            return True
        self.other.append(key)
        app.quit()
        return True


class TestModalLoop(_LoopCase):
    def test_typeahead_in_opening_batch_reaches_popup_and_leftover_flows_back(self):
        # One burst: ENTER (opens popup), DOWN + ENTER (consumed by the popup,
        # picks index 1), "x" (left over -> back to the main loop -> widget).
        app = _LoopApp()
        w = _Opener()
        app.add(w)
        self.run_app(app, [["ENTER", "DOWN", "ENTER", "x"]])
        self.assertEqual(w.results, [1])
        self.assertEqual(w.other, ["x"])
        self.assertIsNone(app.overlay)
        self.assertEqual(len(app._pending), 0)

    def test_modal_pumps_and_ticks_when_batch_is_exhausted(self):
        app = _LoopApp()
        w = _Opener()
        app.add(w)
        # ENTER opens; the popup then pumps twice: an idle batch (tick +
        # repaint, nothing else) and then ESCAPE; "q" afterwards quits.
        self.run_app(app, [["ENTER"], [], ["ESCAPE"], ["q"]])
        self.assertEqual(w.results, [None])
        self.assertEqual(w.other, ["q"])
        self.assertEqual(app.ticks, 4)          # every pump ticked, modal or not

    def test_resize_inside_modal_is_applied_without_on_resize(self):
        app = App(cols=COLS, rows=ROWS)
        app.repaint = lambda: None
        seen = []
        app.on_resize = lambda a: seen.append(a)
        pump = _ScriptedPump([[("RESIZE", 60, 20, None), "ESCAPE"]])
        with mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size):
            res = app.popup_list(2, 3, 10, ["a", "b"])
        self.assertIsNone(res)
        self.assertEqual((app.screen.cols, app.screen.rows), (60, 20))
        self.assertEqual(seen, [])              # overlay was up
        self.assertIsNone(app.overlay)

    def test_resize_inside_modal_replays_on_resize_when_it_closes(self):
        app = _LoopApp()
        w = _Opener()
        app.add(w)
        seen = []
        app.on_resize = lambda a: seen.append((a.cols, a.rows))
        # ENTER opens the popup; the resize arrives inside it; ESCAPE closes
        # it; the main loop's present then replays on_resize; "q" quits.
        self.run_app(app, [["ENTER"], [("RESIZE", 60, 20, None)], ["ESCAPE"], ["q"]])
        self.assertEqual(seen, [(60, 20)])
        self.assertIsNone(app.overlay)
        self.assertFalse(app._resize_deferred)

    def test_modal_repaints_once_per_batch(self):
        app = App(cols=COLS, rows=ROWS)
        paints = []
        app.repaint = lambda: paints.append(1)
        pump = _ScriptedPump([["DOWN", "DOWN", "UP"], ["ENTER"]])
        with mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size", _fixed_size):
            res = app.popup_list(2, 3, 10, ["a", "b", "c"])
        self.assertEqual(res, 1)
        # initial paint, then one after the 3-key batch; the ENTER batch
        # returns before its end-of-batch paint.
        self.assertEqual(len(paints), 2)

    def test_modal_paints_through_present_if_needed(self):
        # The modal's per-batch paint consumes a pending SIGWINCH and is
        # paced by the fps cap like the main loop's.
        app = App(cols=COLS, rows=ROWS)
        paints = []

        def paint():
            paints.append(1)
            app._last_paint = time.monotonic()
        app.repaint = paint
        app._resize_pending = True
        pump = _ScriptedPump([["DOWN"], ["DOWN"], ["UP"], ["ENTER"]])
        with mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size",
                                  lambda fallback=None: os.terminal_size((100, 50))), \
                mock.patch.object(app_mod.time, "sleep", lambda s: paints.append("sleep")):
            res = app.popup_list(2, 3, 10, ["a", "b", "c"])
        self.assertEqual(res, 1)
        self.assertEqual((app.screen.cols, app.screen.rows), (100, 50))
        self.assertFalse(app._resize_pending)
        self.assertEqual(paints.count(1), 4)
        self.assertIn("sleep", paints)             # later input frames are paced

    def test_message_box_and_menu_loop_still_return_their_values(self):
        app = App(cols=COLS, rows=ROWS)
        app.repaint = lambda: None
        with mock.patch.object(termsize, "get_terminal_size", _fixed_size):
            with mock.patch.object(keyboard, "pump_input", _ScriptedPump([["LEFT", "ENTER"]])):
                self.assertEqual(app.message_box("info", "T", ["l"], buttons=("Yes", "No")), "Yes")
            with mock.patch.object(keyboard, "pump_input", _ScriptedPump([["ESCAPE"]])):
                self.assertEqual(app.message_box("info", "T", ["l"], buttons=("OK", "Cancel")), "OK")
            items = [{"label": "&Open"}, {"label": "E&xit"}]
            with mock.patch.object(keyboard, "pump_input", _ScriptedPump([["x"]])):
                self.assertEqual(app._menu_loop(1, 1, items, 0), 1)
            with mock.patch.object(keyboard, "pump_input", _ScriptedPump([["RIGHT"]])):
                self.assertEqual(app._menu_loop(1, 1, items, 0), "RIGHT")
        self.assertIsNone(app.overlay)

    def test_no_read_key_left_in_app(self):
        import inspect
        src = inspect.getsource(app_mod)
        self.assertNotIn("read_key(", src)


if __name__ == "__main__":
    unittest.main()
