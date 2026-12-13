"""
Tests for the Transport seam (console_ui/transport.py) and the loop features
built on it: App(transport=PipeTransport) runs with no monkeypatching at all;
App.post() wakes a blocked loop from another thread; idle_repaint opt-out;
the new key events (EOF, PASTE, SHIFT_TAB, FOCUS_IN/OUT); right-click
context menus and the btn argument to on_click; the built-in overlays going
through modal(); CONUI_RECORD through a RecordingTransport.
"""
import json
import os
import sys
import tempfile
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

from console_ui import app as app_mod  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui import termsize  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import (PipeTransport, RecordingTransport,  # noqa: E402
                                  Transport, TtyTransport)
from console_ui.widgets import Button, Label, TextInput, Widget  # noqa: E402


def _pipe_app(cols=60, rows=16, **kw):
    tp = PipeTransport(cols, rows)
    app = App(transport=tp, **kw)
    app.tick_interval = 0.02
    return app, tp


class _Recording(App):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.dispatched = []

    def _dispatch(self, key):
        self.dispatched.append(key)
        super()._dispatch(key)


# --------------------------------------------------------------------------- #
class TestPipeTransport(unittest.TestCase):
    def test_app_runs_on_pipe_transport_without_patching(self):
        tp = PipeTransport(60, 16)
        app = _Recording(transport=tp)
        app.tick_interval = 0.02
        app.add(Button(2, 2, "&Go"))
        tp.feed("TAB", "a")
        tp.feed("CTRL_Q")
        self.assertEqual(app.cols, 60)          # size came from the transport
        app.run()
        self.assertEqual(app.dispatched, ["TAB", "a", "CTRL_Q"])
        self.assertIn("\x1b[0m", tp.text())     # a frame was written
        self.assertIn("Go", "".join(app.screen.ch))
        self.assertFalse(tp.entered)            # exit() ran

    def test_resize_through_the_transport(self):
        app, tp = _pipe_app()
        app.add(Label(1, 1, "x"))
        tp.resize(90, 30)
        tp.feed("CTRL_Q")
        app.run()
        self.assertEqual((app.cols, app.rows), (90, 30))
        self.assertEqual(app.screen.cols, 90)

    def test_close_sends_eof_which_quits(self):
        app, tp = _pipe_app()
        tp.close()
        t0 = time.monotonic()
        app.run()
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_no_sigwinch_for_pipe(self):
        app, _ = _pipe_app()
        self.assertFalse(app.transport.wants_sigwinch)
        self.assertIsNone(app._install_resize_signal())

    def test_bg_color_and_title_and_bell(self):
        app, tp = _pipe_app()
        app.intro_fade = True
        self.assertEqual(app._fade_start_color(), "#000000")
        app.set_title("Hello")
        self.assertEqual(tp.titles, ["Hello"])
        app.bell()
        self.assertEqual(tp.bells, 1)
        with mock.patch.dict(os.environ, {"CONUI_NO_BELL": "1"}):
            app.bell()
        self.assertEqual(tp.bells, 1)

    def test_base_transport_defaults(self):
        t = Transport()
        self.assertEqual(t.read_events(0.0), [])
        self.assertEqual(t.size((10, 5)), (10, 5))
        self.assertIsNone(t.bg_color())
        t.enter(); t.exit(); t.wake()        # all no-ops


class TestTtyTransportLookups(unittest.TestCase):
    """TtyTransport resolves keyboard.* and sys.stdout at call time."""

    def test_pump_and_size_and_bg_are_late_bound(self):
        tp = TtyTransport()
        with mock.patch.object(keyboard, "pump_input", lambda fd=None, first_timeout=None: ["k", first_timeout]), \
                mock.patch.object(termsize, "get_terminal_size", lambda fb=None: os.terminal_size((33, 11))), \
                mock.patch.object(keyboard, "query_bg_color", lambda *a, **k: "#123456"):
            self.assertEqual(tp.read_events(0.5), ["k", 0.5])
            self.assertEqual(tp.size((1, 1)), (33, 11))
            self.assertEqual(tp.bg_color(), "#123456")

    def test_enter_passes_only_opted_in_kwargs(self):
        calls = []

        class RM:
            def __init__(self, **kw):
                calls.append(kw)

            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False

        tp = TtyTransport()
        with mock.patch.object(keyboard, "RawMode", RM), \
                mock.patch.object(keyboard, "set_wake_fd", lambda fd: None, create=True):
            tp.enter(); tp.exit()
            tp.enter(hover=True, paste=True, focus=True); tp.exit()
        self.assertEqual(calls, [{}, {"hover": True, "paste": True, "focus": True}])

    def test_default_app_uses_tty_transport(self):
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fb=None: os.terminal_size((80, 24))):
            app = App()
        self.assertIsInstance(app.transport, TtyTransport)
        self.assertTrue(app.transport.wants_sigwinch or sys.platform == "win32")


# --------------------------------------------------------------------------- #
class TestPost(unittest.TestCase):
    def test_post_runs_on_loop_thread_before_dispatch_and_wakes(self):
        app, tp = _pipe_app()
        app.tick_interval = 1.0
        seen = []
        loop_thread = []

        def work(tag):
            seen.append((tag, time.monotonic()))
            loop_thread.append(threading.current_thread())
            app.quit()

        def worker():
            time.sleep(0.1)
            seen.append(("posted", time.monotonic()))
            app.post(work, "ran")

        threading.Thread(target=worker, daemon=True).start()
        app.run()
        tags = [t for t, _ in seen]
        self.assertEqual(tags, ["posted", "ran"])
        self.assertLess(seen[1][1] - seen[0][1], 0.05)        # woke within 50 ms
        self.assertIs(loop_thread[0], threading.main_thread())

    def test_posted_work_runs_before_the_batch_is_dispatched(self):
        app, tp = _pipe_app()
        order = []
        app._dispatch = lambda k: order.append(("key", k)) or (k == "CTRL_Q" and app.quit())
        app.post(lambda: order.append("posted"))
        tp.feed("CTRL_Q")
        app.run()
        self.assertEqual(order[0], "posted")

    def test_idle_repaint_false_skips_idle_paints(self):
        app, tp = _pipe_app()
        app.idle_repaint = False
        app.add(Label(1, 1, "x"))
        ticks = []

        def on_tick():
            ticks.append(len(tp.out))
            if len(ticks) == 4:
                app.quit()
        app.on_tick = on_tick
        app.run()
        # first frame only; three idle ticks after it wrote nothing
        first = ticks[1]
        self.assertEqual(ticks[1:], [first] * 3)

    def test_idle_repaint_false_still_paints_after_post(self):
        app, tp = _pipe_app()
        app.idle_repaint = False
        lab = Label(1, 1, "x")
        app.add(lab)
        n = {"tick": 0}

        def on_tick():
            n["tick"] += 1
            if n["tick"] == 2:
                tp.clear()
                lab.text_ = "changed"
                app.post(lambda: None)
            elif n["tick"] == 4:
                app.quit()
        app.on_tick = on_tick
        app.run()
        self.assertIn("changed", "".join(app.screen.ch))
        self.assertIn("changed", tp.text())     # a real frame after post

    def test_default_idle_repaint_is_on(self):
        self.assertTrue(App.idle_repaint)

    @unittest.skipIf(sys.platform == "win32" or not hasattr(keyboard, "set_wake_fd"),
                     "POSIX wake pipe")
    def test_keyboard_wake_fd_interrupts_pump_input(self):
        r, w = os.pipe()            # stands in for stdin: never readable
        wr, ww = os.pipe()
        os.set_blocking(wr, False)
        keyboard.set_wake_fd(wr)
        try:
            def poke():
                time.sleep(0.05)
                os.write(ww, b"\x00")
            threading.Thread(target=poke, daemon=True).start()
            t0 = time.monotonic()
            got = keyboard.pump_input(fd=r, first_timeout=1.0)
            dt = time.monotonic() - t0
        finally:
            keyboard.set_wake_fd(None)
            for fd in (r, w, wr, ww):
                os.close(fd)
        self.assertEqual(got, [])
        self.assertLess(dt, 0.5)

    @unittest.skipIf(sys.platform == "win32", "POSIX wake pipe")
    def test_tty_transport_wake_writes_to_the_pipe(self):
        class RM:
            def __init__(self, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False

        tp = TtyTransport()
        with mock.patch.object(keyboard, "RawMode", RM):
            tp.enter()
            try:
                self.assertIsNotNone(tp._wake)
                self.assertEqual(keyboard._wake_fd[0], tp._wake[0])
                tp.wake()
                self.assertEqual(os.read(tp._wake[0], 8), b"\x00")
            finally:
                tp.exit()
        self.assertIsNone(tp._wake)
        self.assertIsNone(keyboard._wake_fd[0])


# --------------------------------------------------------------------------- #
class TestKeyRouting(unittest.TestCase):
    def test_eof_quits(self):
        app, _ = _pipe_app()
        app._running = True
        app._dispatch("EOF")
        self.assertFalse(app._running)

    def test_shift_tab_moves_focus_back(self):
        app, _ = _pipe_app()
        a, b = Button(1, 1, "A"), Button(1, 3, "B")
        app.add_all(a, b)
        self.assertIs(app.focused(), a)
        app._dispatch("SHIFT_TAB")
        self.assertIs(app.focused(), b)
        app._dispatch("BACKTAB")
        self.assertIs(app.focused(), a)

    def test_paste_feeds_chars_to_on_key(self):
        app, _ = _pipe_app()
        ti = TextInput(1, 1, 20)
        app.add(ti)
        app._dispatch(("PASTE", "ab\x01c\x7f"))
        self.assertEqual(ti.value, "abc")

    def test_paste_prefers_on_paste_hook(self):
        app, _ = _pipe_app()
        got = []

        class W(Widget):
            def on_paste(self, text, app):
                got.append(text)
                return True

            def on_key(self, key, app):
                got.append(("key", key))
                return True

        app.add(W(1, 1))
        app._dispatch(("PASTE", "hello\nworld"))
        self.assertEqual(got, ["hello\nworld"])

    def test_paste_falls_through_when_hook_returns_false(self):
        app, _ = _pipe_app()
        got = []

        class W(Widget):
            def on_paste(self, text, app):
                return False

            def on_key(self, key, app):
                got.append(key)
                return True

        app.add(W(1, 1))
        app._dispatch(("PASTE", "a\nb\tc"))
        self.assertEqual(got, ["a", "ENTER", "b", "TAB", "c"])

    def test_focus_events(self):
        app, _ = _pipe_app()
        calls = []
        app.on_focus = lambda a, has: calls.append(has)
        self.assertTrue(app.has_focus)
        app._dispatch("FOCUS_OUT")
        self.assertFalse(app.has_focus)
        app._dispatch("FOCUS_OUT")              # no change, no second call
        app._dispatch("FOCUS_IN")
        self.assertTrue(app.has_focus)
        self.assertEqual(calls, [False, True])

    def test_unknown_ctrl_and_alt_keys_reach_the_widget(self):
        app, _ = _pipe_app()
        got = []

        class W(Widget):
            def on_key(self, key, app):
                got.append(key)
                return True

        app.add(W(1, 1))
        app._dispatch("CTRL_SHIFT_RIGHT")
        app._dispatch("ALT_z")
        self.assertEqual(got, ["CTRL_SHIFT_RIGHT", "ALT_z"])

    def test_keyboard_decodes_focus_reports(self):
        self.assertEqual(keyboard.decode_bytes(bytearray(b"\x1b[I\x1b[O")),
                         ["FOCUS_IN", "FOCUS_OUT"])

    def test_rawmode_focus_kwarg(self):
        RM = keyboard._PosixRawMode
        self.assertNotIn("?1004h", RM(fd=0).enter_sequence())
        self.assertTrue(RM(fd=0, focus=True).enter_sequence().endswith("\x1b[?1004h"))
        self.assertIn("\x1b[?1004l", RM(fd=0).exit_sequence())

    def test_decode_bytes_keeps_partial_tail_unless_flushed(self):
        buf = bytearray(b"a\x1b[")
        self.assertEqual(keyboard.decode_bytes(buf), ["a"])
        self.assertEqual(bytes(buf), b"\x1b[")
        buf.extend(b"A")
        self.assertEqual(keyboard.decode_bytes(buf), ["UP"])
        lone = bytearray(b"\x1b")
        self.assertEqual(keyboard.decode_bytes(lone), [])
        self.assertEqual(keyboard.decode_bytes(lone, flush=True), ["ESCAPE"])
        self.assertEqual(len(lone), 0)
        self.assertEqual(keyboard.decode_bytes(bytearray(b"\x1b[<0;5;7M")),
                         [("MOUSE_DOWN", 4, 6, 0)])


# --------------------------------------------------------------------------- #
class TestRightClick(unittest.TestCase):
    def test_btn_forwarded_when_on_click_accepts_it(self):
        app, _ = _pipe_app()
        got = []

        class W4(Widget):
            def on_click(self, app, lx, ly, btn):
                got.append(("4", lx, ly, btn))

        class W3(Widget):
            def on_click(self, app, lx, ly):
                got.append(("3", lx, ly))

        class WV(Widget):
            def on_click(self, app, *rest):
                got.append(("v",) + rest)

        app.add_all(W4(0, 0, 5, 5), W3(10, 0, 5, 5), WV(20, 0, 5, 5))
        app._dispatch(("MOUSE_DOWN", 1, 1, 1))
        app._dispatch(("MOUSE_DOWN", 11, 1, 1))
        app._dispatch(("MOUSE_DOWN", 21, 1, 0))
        self.assertEqual(got, [("4", 1, 1, 1), ("3", 1, 1), ("v", 1, 1, 0)])
        self.assertTrue(App._click_takes_btn(W4(0, 0)))
        self.assertFalse(App._click_takes_btn(W3(0, 0)))
        self.assertIn(W4, App._CLICK_SIG)          # cached per class

    def test_right_click_opens_context_menu_and_runs_pick(self):
        app, tp = _pipe_app()
        ran = []

        class W(Widget):
            def on_click(self, app, lx, ly, btn=0):
                ran.append(("click", btn))

            def context_menu(self, app, lx, ly):
                return [{"label": "&Copy", "action": lambda a: ran.append("copy")},
                        ("Delete", lambda a: ran.append("delete")),
                        "Plain"]

        app.add(W(0, 0, 10, 5))
        with mock.patch.object(app, "popup_list", return_value=1) as pl:
            app._dispatch(("MOUSE_DOWN", 3, 2, 2))
        self.assertEqual(ran, ["delete"])          # no on_click for the consumed click
        self.assertEqual(pl.call_args[0][:3], (3, 2, None))
        self.assertEqual(pl.call_args[0][3], ["Copy", "Delete", "Plain"])
        self.assertIsNone(app._drag)

    def test_right_click_without_menu_reaches_on_click(self):
        app, _ = _pipe_app()
        ran = []

        class W(Widget):
            def on_click(self, app, lx, ly, btn=0):
                ran.append(btn)

            def context_menu(self, app, lx, ly):
                return []

        app.add(W(0, 0, 10, 5))
        app._dispatch(("MOUSE_DOWN", 3, 2, 2))
        self.assertEqual(ran, [2])

    def test_context_menu_cancel_runs_nothing(self):
        app, _ = _pipe_app()
        ran = []

        class W(Widget):
            def context_menu(self, app, lx, ly):
                return [("A", lambda a: ran.append("a"))]

        app.add(W(0, 0, 10, 5))
        with mock.patch.object(app, "popup_list", return_value=None):
            app._dispatch(("MOUSE_DOWN", 3, 2, 2))
        self.assertEqual(ran, [])


# --------------------------------------------------------------------------- #
class TestModalWrappers(unittest.TestCase):
    """The built-in overlays go through modal(): the previous overlay is
    restored, not None."""

    def _run_popup(self, app, fn, keys):
        tp = app.transport
        tp.feed(*keys)
        return fn()

    def test_popup_list_restores_previous_overlay(self):
        app, tp = _pipe_app()
        app._running = True
        sentinel = lambda scr: None  # noqa: E731
        app.overlay = sentinel
        tp.feed("DOWN", "ENTER")
        self.assertEqual(app.popup_list(2, 2, 10, ["a", "b"]), 1)
        self.assertIs(app.overlay, sentinel)

    def test_message_box_restores_previous_overlay(self):
        app, tp = _pipe_app()
        app._running = True
        sentinel = lambda scr: None  # noqa: E731
        app.overlay = sentinel
        tp.feed("ENTER")
        self.assertEqual(app.message_box("info", "T", ["l"], buttons=("OK",)), "OK")
        self.assertIs(app.overlay, sentinel)

    def test_popup_list_leaves_none_at_top_level(self):
        app, tp = _pipe_app()
        app._running = True
        tp.feed("ESCAPE")
        self.assertIsNone(app.popup_list(2, 2, 10, ["a", "b"]))
        self.assertIsNone(app.overlay)

    def test_popup_calendar_and_menu_use_modal(self):
        with open(os.path.join(REPO, "console_ui", "app.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("self.overlay = None\n        try:"), 0)
        self.assertEqual(src.count("return self.modal(handle, draw)"), 3)


# --------------------------------------------------------------------------- #
class TestRecording(unittest.TestCase):
    def test_conui_record_writes_asciicast_through_pipe_transport(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.cast")
            app, tp = _pipe_app(40, 10)
            app.add(Label(1, 1, "rec"))
            tp.feed("CTRL_Q")
            with mock.patch.dict(os.environ, {"CONUI_RECORD": path}):
                app.run()
            self.assertIs(app.transport, tp)            # unwrapped afterwards
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
            head = json.loads(lines[0])
            self.assertEqual((head["version"], head["width"], head["height"]), (2, 40, 10))
            events = [json.loads(ln) for ln in lines[1:]]
            self.assertTrue(events)
            self.assertEqual("".join(e[2] for e in events), tp.text())
            self.assertTrue(all(e[1] == "o" for e in events))

    def test_recording_transport_delegates(self):
        inner = PipeTransport(20, 5)
        with tempfile.TemporaryDirectory() as d:
            rt = RecordingTransport(inner, os.path.join(d, "x.cast"))
            rt.enter()
            rt.write("abc"); rt.flush()
            inner.feed("k")
            self.assertEqual(rt.read_events(0.01), ["k"])
            self.assertEqual(rt.size(), (20, 5))
            rt.set_title("t"); rt.bell()
            rt.exit()
            self.assertEqual(inner.text(), "abc")
            self.assertEqual(inner.titles, ["t"])
            self.assertEqual(inner.bells, 1)
            self.assertTrue(os.path.exists(rt.path))


if __name__ == "__main__":
    unittest.main()
