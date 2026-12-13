"""
Tests for console_ui.testing: the headless Harness, Frame, golden snapshots
(assert_frame), asciicast v2 output (Harness.run(record=) / Recorder).

Pinned:
  * Harness.run drives fixture_app.build() through its real run() loop, one Frame
    per pass, the user's on_tick keeps running, the App quits by itself;
  * a MOUSE_DOWN tuple fires a Button's on_activate;
  * a RESIZE tuple resizes the captured frames;
  * Frame.text/row/cell/find/dump(colors=True);
  * assert_frame writes, compares, updates, and raises with a unified diff;
  * the asciicast file has a v2 header and [t, "o", data] events;
  * Recorder tees sys.stdout and restores it.
"""
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import fixture_app
from console_ui.app import App
from console_ui.testing import Frame, Harness, Recorder, assert_frame
from console_ui.widgets import Button, Label, Panel

SNAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshots")


def _small_app(**kw):
    app = App(cols=40, rows=12, title="T", **kw)
    app.hits = []
    app.add(Panel(1, 1, 30, 6, "Box", "accent"))
    app.add(Label(3, 2, "hello world"))
    app.add(Button(3, 4, "&Go", "primary", lambda a: a.hits.append("go")))
    return app


class TestHarnessDemo(unittest.TestCase):
    def test_keys_through_the_demo_loop(self):
        h = Harness(fixture_app.build(), size=(100, 38))
        frames = h.run([["TAB", "ENTER"], ["TAB"]])
        self.assertEqual(len(frames), 3)              # 2 batches + 1 idle tick
        self.assertIsNotNone(h.initial)
        self.assertTrue(h.initial.ansi)               # the first paint was written
        # TAB moved focus from Deploy to Validate; ENTER flashed its message.
        self.assertIsNotNone(frames[0].find("Validating"))
        self.assertIsNotNone(frames[0].find("Buttons"))
        self.assertEqual((frames[0].cols, frames[0].rows), (100, 38))
        self.assertFalse(h.app._running)

    def test_user_on_tick_is_chained_and_restored(self):
        app = fixture_app.build()
        ticks = []
        user_tick = lambda: ticks.append(1)           # noqa: E731
        app.on_tick = user_tick
        h = Harness(app, size=(100, 38))
        h.run([["TAB"]], max_ticks=2)
        self.assertEqual(len(ticks), 3)               # one per pass
        self.assertIs(app.on_tick, user_tick)

    def test_app_may_quit_early(self):
        h = Harness(fixture_app.build(), size=(100, 38))
        frames = h.run([["CTRL_Q"], ["TAB"], ["TAB"]])
        self.assertEqual(len(frames), 1)

    def test_modal_opened_by_a_batch_is_closed_on_quit(self):
        h = Harness(fixture_app.build(), size=(100, 38))
        frames = h.run([["TAB", "TAB", "ENTER"]], max_ticks=2)  # Destroy -> confirm box
        self.assertIsNotNone(frames[0].find("Confirm Destroy"))
        self.assertIsNone(frames[-1].find("Confirm Destroy"))
        self.assertFalse(h.app._running)

    def test_harness_can_run_twice(self):
        h = Harness(fixture_app.build(), size=(100, 38))
        h.run([["TAB"]])                              # focus moves to Validate...
        frames = h.run([["TAB", "ENTER"]], max_ticks=1)   # ...and persists: Destroy
        self.assertIsNotNone(frames[0].find("Confirm Destroy"))


class TestHarnessEvents(unittest.TestCase):
    def test_mouse_down_fires_button(self):
        app = _small_app()
        h = Harness(app, size=(40, 12))
        frame = h.key(("MOUSE_DOWN", 4, 4, 0))
        self.assertEqual(app.hits, ["go"])
        self.assertIs(app.focused(), app.widgets[2])
        self.assertIsNotNone(frame.find("Go"))

    def test_resize_through_the_harness(self):
        app = _small_app()
        h = Harness(app, size=(40, 12))
        frames = h.run([["TAB"], [("RESIZE", 60, 20, None)]])
        self.assertEqual((frames[0].cols, frames[0].rows), (40, 12))
        self.assertEqual((frames[1].cols, frames[1].rows), (60, 20))
        self.assertEqual((app.cols, app.rows), (60, 20))
        self.assertEqual(len(frames[1].ch), 60 * 20)
        self.assertEqual(frames[2].cols, 60)          # the idle poll keeps the new size

    def test_frame_without_running(self):
        app = _small_app()
        f = Harness(app, size=(40, 12)).frame()
        self.assertEqual(f.find("hello world"), (3, 2))
        self.assertFalse(app._running)

    def test_harness_size_is_applied_at_start(self):
        app = _small_app()
        frames = Harness(app, size=(50, 15)).run([[]])
        self.assertEqual((frames[0].cols, frames[0].rows), (50, 15))


class TestFrame(unittest.TestCase):
    def setUp(self):
        self.f = Harness(_small_app(), size=(40, 12)).frame()

    def test_text_row_cell(self):
        self.assertEqual(len(self.f.text().split("\n")), 12)
        self.assertEqual(len(self.f.row(2)), 40)
        ch, fg, bg, at = self.f.cell(3, 2)
        self.assertEqual(ch, "h")
        self.assertIsInstance(fg, str)
        self.assertIsInstance(at, int)
        with self.assertRaises(IndexError):
            self.f.cell(40, 0)

    def test_find(self):
        self.assertEqual(self.f.find("hello world"), (3, 2))
        self.assertIsNone(self.f.find("nope"))

    def test_dump_colors(self):
        d = self.f.dump(colors=True)
        text, rest = d.split("\n--- fg\n", 1)
        self.assertEqual(text, self.f.text())
        fg_block, rest = rest.split("\n--- bg\n", 1)
        bg_block, legend = rest.split("\n--- legend\n", 1)
        self.assertEqual(len(fg_block.split("\n")), 12)
        self.assertEqual(len(bg_block.split("\n")), 12)
        roles = {line.split(" ", 1)[1] for line in legend.split("\n")}
        self.assertIn("text", roles)
        self.assertEqual(self.f.dump(), self.f.text())


class TestSnapshots(unittest.TestCase):
    def test_golden_round_trip_and_mismatch_diff(self):
        f = Harness(_small_app(), size=(40, 12)).frame()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "small.txt")
            assert_frame(f, path, update=True)
            self.assertTrue(os.path.exists(path))
            assert_frame(f, path)                     # compare: identical
            g = Frame(list(f.ch), list(f.fg), list(f.bg), list(f.at), f.cols, f.rows)
            g.ch[2 * 40 + 3] = "J"
            with self.assertRaises(AssertionError) as cm:
                assert_frame(g, path)
            msg = str(cm.exception)
            self.assertIn("--- " + path, msg)
            self.assertIn("+++ frame", msg)
            self.assertIn("hello world", msg)
            self.assertIn("Jello world", msg)
            assert_frame(g, path, update=True)        # rewrite, now matches
            assert_frame(g, path)

    def test_env_var_updates(self):
        f = Harness(_small_app(), size=(40, 12)).frame()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.txt")
            with open(path, "w") as fh:
                fh.write("stale\n")
            with mock.patch.dict(os.environ, {"CONUI_UPDATE_SNAPSHOTS": "1"}):
                assert_frame(f, path)
            with mock.patch.dict(os.environ, {"CONUI_UPDATE_SNAPSHOTS": ""}):
                assert_frame(f, path)

    def test_checked_in_snapshot(self):
        h = Harness(_small_app(), size=(40, 12))
        assert_frame(h.key("TAB"), os.path.join(SNAP, "small_app.txt"))


class TestAsciicast(unittest.TestCase):
    def test_run_record_writes_v2(self):
        app = _small_app()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.cast")
            frames = Harness(app, size=(40, 12)).run([["TAB"], [("RESIZE", 50, 14, None)]],
                                                     record=path)
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        head = json.loads(lines[0])
        self.assertEqual(head["version"], 2)
        self.assertEqual((head["width"], head["height"]), (40, 12))
        self.assertIn("timestamp", head)
        self.assertEqual(head["env"]["TERM"], "xterm-256color")
        events = [json.loads(l) for l in lines[1:]]
        self.assertTrue(events)
        last = -1.0
        for t, kind, data in events:
            self.assertEqual(kind, "o")
            self.assertIsInstance(data, str)
            self.assertGreaterEqual(t, last)
            last = t
        self.assertEqual(events[0][0], 0.0)           # the first paint
        # the TAB pass changed nothing (one focusable widget), so it wrote
        # nothing and has no event; the next event is the resize pass
        self.assertAlmostEqual(events[1][0], 2 * app.tick_interval)
        self.assertEqual(len(events), 2)
        self.assertEqual("".join(e[2] for e in events[1:]),
                         "".join(f.ansi for f in frames if f.ansi))

    def test_recorder_tees_and_restores_stdout(self):
        real = sys.stdout
        sink = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "live.cast")
            with mock.patch.object(sys, "stdout", sink):
                with Recorder(path, size=(80, 24)) as rec:
                    self.assertIs(sys.stdout, rec)
                    sys.stdout.write("abc")
                    sys.stdout.flush()
                    sys.stdout.write("def")
                self.assertIs(sys.stdout, sink)
            self.assertEqual(sink.getvalue(), "abcdef")
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        self.assertIs(sys.stdout, real)
        head = json.loads(lines[0])
        self.assertEqual((head["version"], head["width"], head["height"]), (2, 80, 24))
        evs = [json.loads(l) for l in lines[1:]]
        self.assertEqual([e[2] for e in evs], ["abc", "def"])
        self.assertTrue(all(e[1] == "o" and e[0] >= 0 for e in evs))
        self.assertLessEqual(evs[0][0], evs[1][0])

    def test_recorder_wraps_an_app_run(self):
        app = _small_app()
        h = Harness(app, size=(40, 12))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app.cast")
            real_run = app.run

            def run_recorded():            # the documented pattern, headless
                with Recorder(path, size=(40, 12)):
                    real_run()
            app.run = run_recorded
            h.run([["TAB"]])
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        self.assertGreaterEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["width"], 40)
        self.assertIn("\x1b[", json.loads(lines[1])[2])


if __name__ == "__main__":
    unittest.main()
