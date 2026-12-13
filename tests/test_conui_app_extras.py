"""
App-level additions of 2.10: ``App.suspend`` / ``run_external``, captures
inside modal dialogs (``capture_modals``), ``App.run_worker``, and the
joined ``SplitPane`` keeping its left pane's scrollbar.
"""
import os
import sys
import threading
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import ListBox, Panel, TextInput  # noqa: E402
from console_ui.widgets_layout import SplitPane  # noqa: E402


class Recorder(Transport):
    """A transport that records what the app does to the terminal and
    feeds it scripted input batches."""

    def __init__(self, cols=40, rows=10, batches=()):
        self.cols, self.rows = cols, rows
        self.log = []
        self.batches = list(batches)
        self.out = []

    def write(self, s):
        self.out.append(s)

    def size(self, fallback=None):
        return self.cols, self.rows

    def enter(self, **kw):
        self.log.append(("enter", tuple(sorted(k for k, v in kw.items() if v))))

    def exit(self):
        self.log.append(("exit",))

    def read_events(self, first_timeout):
        return self.batches.pop(0) if self.batches else ["CTRL_Q"]


def _app(**kw):
    tr = Recorder(**kw)
    app = App(cols=tr.cols, rows=tr.rows, transport=tr)
    app.intro = None
    return app, tr


class TestSuspend(unittest.TestCase):
    def test_the_terminal_is_handed_back_and_taken_again(self):
        app, tr = _app()
        app.hover = app.paste = True
        seen = []

        def press(a):
            with a.suspend():
                seen.append(list(tr.log))
            seen.append(list(tr.log))

        app.key_capture = lambda a, key: (press(a), None)[1] if key == "F2" else key
        tr.batches = [["F2"], ["CTRL_Q"]]
        app.run()
        self.assertEqual(seen[0][-1], ("exit",))                      # inside: released
        self.assertEqual(seen[1][-1], ("enter", ("hover", "paste")))  # after: same modes
        self.assertEqual([e[0] for e in tr.log], ["enter", "exit", "enter", "exit"])

    def test_everything_is_repainted_afterwards(self):
        app, tr = _app()
        marks = []

        def press(a):
            with a.suspend():
                tr.out.clear()
            marks.append(a.screen._prev)

        app.key_capture = lambda a, key: (press(a), None)[1] if key == "F2" else key
        tr.batches = [["F2"], ["CTRL_Q"]]
        app.run()
        self.assertEqual(marks, [None])                # a full keyframe is owed
        painted = "".join(tr.out)
        self.assertGreater(len(painted), tr.cols * tr.rows)   # and it was sent

    def test_a_resize_while_suspended_is_picked_up(self):
        app, tr = _app()

        def press(a):
            with a.suspend():
                tr.cols, tr.rows = 60, 20

        app.key_capture = lambda a, key: (press(a), None)[1] if key == "F2" else key
        tr.batches = [["F2"], ["CTRL_Q"]]
        app.run()
        self.assertEqual((app.cols, app.rows), (60, 20))

    def test_the_terminal_comes_back_when_the_body_raises(self):
        app, tr = _app()
        caught = []

        def press(a):
            try:
                with a.suspend():
                    raise RuntimeError("editor crashed")
            except RuntimeError as e:
                caught.append(str(e))

        app.key_capture = lambda a, key: (press(a), None)[1] if key == "F2" else key
        tr.batches = [["F2"], ["CTRL_Q"]]
        app.run()
        self.assertEqual(caught, ["editor crashed"])
        self.assertEqual([e[0] for e in tr.log], ["enter", "exit", "enter", "exit"])

    def test_outside_the_loop_it_just_runs_the_body(self):
        app, tr = _app()
        ran = []
        with app.suspend():
            ran.append(1)
        self.assertEqual((ran, tr.log), ([1], []))

    def test_run_external_runs_a_command_and_returns_its_exit_code(self):
        app, tr = _app()
        codes = []

        def press(a):
            codes.append(a.run_external([sys.executable, "-c", "import sys; sys.exit(3)"]))

        app.key_capture = lambda a, key: (press(a), None)[1] if key == "F2" else key
        tr.batches = [["F2"], ["CTRL_Q"]]
        app.run()
        self.assertEqual(codes, [3])
        self.assertEqual([e[0] for e in tr.log], ["enter", "exit", "enter", "exit"])


class TestCapturesInModals(unittest.TestCase):
    def _modal(self, app, events):
        """Run a modal that collects what its handler sees until ESCAPE."""
        seen = []
        app._pending.extend(events)

        def handle(ev):
            seen.append(ev)
            return None if ev == "ESCAPE" else App._CONTINUE

        app.modal(handle, lambda scr: None)
        return seen

    def test_off_by_default(self):
        app, _tr = _app()
        hits = []
        app.key_capture = lambda a, key: hits.append(key) or key
        self.assertEqual(self._modal(app, ["F5", "x", "ESCAPE"]), ["F5", "x", "ESCAPE"])
        self.assertEqual(hits, [])

    def test_on_the_capture_sees_and_can_swallow_modal_keys(self):
        app, _tr = _app()
        app.capture_modals = True
        hits = []

        def capture(a, key):
            hits.append(key)
            return None if key == "F5" else ("y" if key == "x" else key)

        app.key_capture = capture
        self.assertEqual(self._modal(app, ["F5", "x", "ESCAPE"]), ["y", "ESCAPE"])
        self.assertEqual(hits, ["F5", "x", "ESCAPE"])

    def test_mouse_capture_too(self):
        app, _tr = _app()
        app.capture_modals = True
        app.mouse_capture = lambda a, ev: None if ev[0] == "MOUSE_DOWN" else ev
        seen = self._modal(app, [("MOUSE_DOWN", 1, 1, 0), ("MOUSE_UP", 1, 1, 0), "ESCAPE"])
        self.assertEqual(seen, [("MOUSE_UP", 1, 1, 0), "ESCAPE"])

    def test_the_main_loop_is_unchanged_by_the_flag(self):
        for flag in (False, True):
            app, _tr = _app()
            app.capture_modals = flag
            ti = app.add(TextInput(1, 1, w=10))
            app.key_capture = lambda a, key: None if key == "x" else key
            app._dispatch("x")
            app._dispatch("y")
            self.assertEqual(ti.value, "y")


class TestWorker(unittest.TestCase):
    def _settle(self, app, worker):
        worker.thread.join(5)
        self.assertFalse(worker.thread.is_alive())
        app._run_posted()

    def test_the_result_arrives_on_the_loop_thread(self):
        app, _tr = _app()
        got = []
        main = threading.get_ident()

        def job(worker, a, b):
            got.append(("job thread", threading.get_ident() != main))
            return a + b

        w = app.run_worker(job, 2, 3, on_done=lambda result, a: got.append(
            ("done", result, a is app, threading.get_ident() == main)))
        self._settle(app, w)
        self.assertEqual(got, [("job thread", True), ("done", 5, True, True)])
        self.assertTrue(w.done)
        self.assertEqual(w.result, 5)

    def test_progress_reports_are_posted_in_order(self):
        app, _tr = _app()
        seen = []

        def job(worker):
            for i in range(3):
                worker.progress(i)
            return "ok"

        w = app.run_worker(job, on_progress=lambda value, a: seen.append(value),
                           on_done=lambda result, a: seen.append(result))
        self._settle(app, w)
        self.assertEqual(seen, [0, 1, 2, "ok"])

    def test_an_error_goes_to_on_error(self):
        app, _tr = _app()
        seen = []

        def job(worker):
            raise ValueError("nope")

        w = app.run_worker(job, on_done=lambda r, a: seen.append("done"),
                           on_error=lambda exc, a: seen.append(type(exc).__name__))
        self._settle(app, w)
        self.assertEqual(seen, ["ValueError"])
        self.assertIsInstance(w.error, ValueError)

    def test_an_error_without_a_handler_is_kept_and_flashed(self):
        app, _tr = _app()
        w = app.run_worker(lambda worker: 1 / 0)
        self._settle(app, w)
        self.assertIsInstance(w.error, ZeroDivisionError)
        self.assertIn("ZeroDivisionError", app._flash)

    def test_a_cancelled_worker_reports_nothing(self):
        app, _tr = _app()
        seen = []
        gate = threading.Event()

        def job(worker):
            gate.wait(5)
            return "late" if not worker.cancelled else "stopped"

        w = app.run_worker(job, on_done=lambda r, a: seen.append(r),
                           on_progress=lambda v, a: seen.append(v))
        w.cancel()
        gate.set()
        self._settle(app, w)
        self.assertEqual(seen, [])
        self.assertTrue(w.cancelled)
        self.assertTrue(w.done)

    def test_keyword_arguments_reach_the_job(self):
        app, _tr = _app()
        got = []
        w = app.run_worker(lambda worker, x, y=0: x * y, 4, y=5,
                           on_done=lambda r, a: got.append(r))
        self._settle(app, w)
        self.assertEqual(got, [20])


class TestSplitPaneKeepsTheLeftScrollbar(unittest.TestCase):
    def _draw(self, sp, cols, rows):
        app = App(cols=cols, rows=rows)
        app.intro = None
        scr = Screen(cols, rows)
        sp.draw(scr, app.palette, app, False)
        return scr

    def test_the_shared_column_shows_the_left_scrollbar(self):
        items = ["item %d" % i for i in range(40)]
        alone = ListBox(0, 0, items, w=14, h=7)
        want = "".join(self._draw(alone, 30, 7).ch[y * 30 + 13] for y in range(7))
        self.assertIn("█", want)
        sp = SplitPane(0, 0, 27, 7, first=ListBox(0, 0, items, w=5, h=5),
                       second=ListBox(0, 0, [], w=5, h=5))
        self.assertEqual((sp.first.w, sp.second.x), (14, 13))
        scr = self._draw(sp, 30, 7)
        self.assertEqual("".join(scr.ch[y * 30 + 13] for y in range(7)), want)

    def test_plain_borders_still_merge_into_tees(self):
        sp = SplitPane(0, 0, 25, 5, first=Panel(0, 0, 5, 5, "L"), second=Panel(0, 0, 5, 5, "R"))
        scr = self._draw(sp, 25, 5)
        rows = ["".join(scr.ch[y * 25:(y + 1) * 25]) for y in range(5)]
        self.assertEqual(rows[0], "┌─┤ L ├─────┬─┤ R ├─────┐")
        self.assertEqual(rows[2], "│           │           │")
        self.assertEqual(rows[4], "└───────────┴───────────┘")

    def test_the_shared_column_is_still_the_drag_handle(self):
        sp = SplitPane(0, 0, 27, 7, first=ListBox(0, 0, ["a"] * 40, w=5, h=5),
                       second=ListBox(0, 0, [], w=5, h=5))
        sp.on_click(None, 13, 3)
        self.assertTrue(sp._resizing)


if __name__ == "__main__":
    unittest.main()
