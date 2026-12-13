"""
Runtime follow-ups from the 2026-10 review: ``App.inject``,
macro record / replay, ``App.run_async`` and the order of one loop pass.
Everything runs a real ``App.run`` over a ``PipeTransport``: no terminal, no
monkeypatching.
"""
import asyncio
import os
import sys
import tempfile
import threading
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Checkbox  # noqa: E402


def _app(**kw):
    tp = PipeTransport(80, 24)
    app = App(cols=80, rows=24, transport=tp, **kw)
    app.intro = None
    app.tick_interval = 0.02
    return app, tp


class Keys(App):
    """Records every key it is dispatched."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seen = []
        self.intro = None
        self.tick_interval = 0.02

    def _dispatch(self, key):
        self.seen.append(key)
        super()._dispatch(key)


def _keys():
    tp = PipeTransport(80, 24)
    return Keys(cols=80, rows=24, transport=tp), tp


class TestInject(unittest.TestCase):
    def test_injected_events_are_dispatched_in_order_before_terminal_input(self):
        app, tp = _keys()
        app.inject("a", "b")
        app.inject(["c", ("MOUSE_DOWN", 1, 1, 0)])
        tp.feed("CTRL_Q")
        app.run()
        self.assertEqual(app.seen, ["a", "b", "c", ("MOUSE_DOWN", 1, 1, 0), "CTRL_Q"])

    def test_inject_from_a_thread_wakes_a_blocked_loop(self):
        app, tp = _keys()
        app.tick_interval = 5.0              # only a wake can end the read
        t0 = time.monotonic()

        def work():
            time.sleep(0.05)
            app.inject("x", "CTRL_Q")
        threading.Thread(target=work, daemon=True).start()
        app.run()
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(app.seen, ["x", "CTRL_Q"])

    def test_a_burst_of_injects_is_not_mistaken_for_a_dead_stdin(self):
        app, tp = _keys()
        n = app.EOF_EMPTY_BATCHES * 3

        def work():
            for i in range(n):
                app.inject("k")
                time.sleep(0.001)
            app.inject("CTRL_Q")
        threading.Thread(target=work, daemon=True).start()
        app.run()
        self.assertFalse(app._stdin_gone)
        self.assertEqual(app.seen.count("k"), n)

    def test_inject_reaches_an_open_modal(self):
        app, tp = _keys()
        out = []

        def opener(a):
            out.append(a.message_box("info", "T", ["x"], ("One", "Two")))
            a.quit()
        app.on_tick = lambda: None
        app.add(Checkbox(1, 3, "go"))
        app.post(lambda: opener(app))        # opens the modal from posted work
        app.inject("LEFT", "ENTER")          # queued behind it, for the modal
        app.run()
        self.assertEqual(out, ["One"])


class TestLoopOrder(unittest.TestCase):
    def test_one_pass_runs_posted_then_on_tick_then_dispatch_then_present(self):
        app, tp = _keys()
        trace = []
        app.on_tick = lambda: trace.append("tick")
        orig_dispatch = app._dispatch

        def dispatch(key):
            trace.append("key:%s" % (key,))
            orig_dispatch(key)
        app._dispatch = dispatch
        orig_present = app._present_if_needed

        def present(force=False):
            trace.append("present")
            return orig_present(force)
        app._present_if_needed = present
        app.post(lambda: trace.append("post"))
        tp.feed("z", "CTRL_Q")
        app.run()
        first = trace[:trace.index("key:z")]
        self.assertEqual([t for t in first if t in ("post", "tick")], ["post", "tick"])
        # the pass that dispatched the batch presented after it, not before
        self.assertLess(trace.index("key:CTRL_Q"), len(trace) - 1)
        self.assertEqual(trace[-1], "present")

    def test_idle_pass_still_ticks_and_presents(self):
        app, tp = _app()
        ticks = []

        def on_tick():
            ticks.append(1)
            if len(ticks) == 3:
                app.quit()
        app.on_tick = on_tick
        paints = []
        orig = app.repaint
        app.repaint = lambda: (paints.append(1), orig())[1]
        app.run()
        self.assertEqual(len(ticks), 3)
        self.assertGreaterEqual(len(paints), 3)


class TestMacros(unittest.TestCase):
    def test_record_and_replay_through_the_real_loop(self):
        app, tp = _keys()
        app.macro_record_key = "F8"
        app.macro_play_key = "F9"
        tp.feed("F8", "a", ("MOUSE_DOWN", 3, 4, 0), ("MOUSE_MOVE", 5, 5, None),
                "PGDN", "F8", "F9")

        def quit_later():
            time.sleep(0.3)
            tp.feed("CTRL_Q")
        threading.Thread(target=quit_later, daemon=True).start()
        app.run()
        self.assertEqual(app.macro, ["a", ("MOUSE_DOWN", 3, 4, 0), "PGDN"])
        # F9 replayed it: the keys were dispatched a second time, after F9
        tail = app.seen[app.seen.index("F9") + 1:]
        self.assertEqual(tail[:3], ["a", ("MOUSE_DOWN", 3, 4, 0), "PGDN"])

    def test_modal_input_is_recorded_too(self):
        import test_conui_dialogs as td
        from console_ui import dialogs
        app = td._app()
        app.start_macro()
        res, _ = td._drive(app, ["RIGHT", "ENTER"],
                           lambda: dialogs.buttons_box(app, "T", ["l"], ("A", "B", "C"), 0))
        self.assertEqual(res, 1)
        self.assertEqual(app.stop_macro(), ["RIGHT", "ENTER"])

    def test_stop_without_start_and_not_recording_by_default(self):
        app, _tp = _app()
        self.assertFalse(app.recording_macro)
        self.assertEqual(app.stop_macro(), [])
        app._dispatch("x")
        self.assertEqual(app.macro, [])

    def test_save_and_load_round_trip(self):
        ev = ["a", ("MOUSE_DOWN", 3, 4, 0), ("PASTE", "hi there"), "ENTER"]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.json")
            App.save_macro(p, ev)
            self.assertEqual(App.load_macro(p), ev)

    def test_play_with_interval_paces_the_events(self):
        app, tp = _keys()
        stamps = []
        orig = app._dispatch

        def dispatch(key):
            stamps.append((key, time.monotonic()))
            orig(key)
        app._dispatch = dispatch
        app.play_macro(["a", "b", "c"], interval=0.05)

        def quit_later():
            time.sleep(0.4)
            app.inject("CTRL_Q")
        threading.Thread(target=quit_later, daemon=True).start()
        app.run()
        t = {k: v for k, v in stamps if k in ("a", "b", "c")}
        self.assertGreaterEqual(t["c"] - t["a"], 0.08)


class TestRunAsync(unittest.TestCase):
    def test_runs_on_the_loop_thread_and_lets_other_tasks_run(self):
        app, tp = _app()
        main = threading.get_ident()
        where = []
        app.on_tick = lambda: where.append(threading.get_ident())
        progress = []

        async def other():
            for i in range(5):
                progress.append(i)
                await asyncio.sleep(0.01)
            app.post(lambda: where.append(threading.get_ident()))
            tp.feed("CTRL_Q")

        async def main_():
            task = asyncio.ensure_future(other())
            await app.run_async()
            await task

        asyncio.run(main_())
        self.assertEqual(progress, [0, 1, 2, 3, 4])
        self.assertTrue(where)
        self.assertEqual(set(where), {main})
        self.assertTrue(tp.entered is False)          # raw mode was left

    def test_events_and_quit_work_and_it_returns(self):
        app, tp = _keys()
        tp.feed("a", "CTRL_Q")
        asyncio.run(app.run_async())
        self.assertEqual(app.seen, ["a", "CTRL_Q"])

    def test_cancel_quits_the_app_and_restores_the_terminal(self):
        app, tp = _app()
        app.tick_interval = 5.0

        async def go():
            task = asyncio.ensure_future(app.run_async())
            await asyncio.sleep(0.1)
            self.assertTrue(tp.entered)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        t0 = time.monotonic()
        asyncio.run(go())
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertFalse(tp.entered)
        self.assertFalse(app._running)


if __name__ == "__main__":
    unittest.main()
