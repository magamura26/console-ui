"""Exercise the actual PTY or Windows pseudoconsole through the App loop."""
import os
import sys
import unittest
from unittest import mock

from console_ui import App
from console_ui.transport import PipeTransport


class ShellWindowTests(unittest.TestCase):
    def setUp(self):
        self.app = App(cols=96, rows=30, transport=PipeTransport(96, 30))
        self.app.intro = None
        self.app.tick_interval = 0.02

    def test_paste_resize_and_async_exit_restore_the_caller(self):
        app = self.app
        frames = []
        app.overlay = previous = lambda scr: None
        app.capture_modals = True
        app._macro_rec = recording = []

        def tick():
            screen = "".join(app.screen.ch)
            if "ready-shell" in screen and not frames:
                frames.append("ready")
                app.inject("F11", ("PASTE", "test-input"), "ENTER")
            elif "got-test-input" in screen and frames == ["ready"]:
                frames.append("echo")
                app.inject("F11", "ENTER")

        app.on_tick = tick
        app.call_later(8, lambda: app.inject("F12"))
        child = "print('ready-shell');print('got-'+input());input();raise SystemExit(17)"
        status = app.shell_window([sys.executable, "-u", "-c", child])
        self.assertEqual(frames, ["ready", "echo"])
        self.assertEqual(status, 17)
        self.assertIs(app.overlay, previous)
        self.assertTrue(app.capture_modals)
        self.assertIs(app._macro_rec, recording)
        self.assertEqual(recording, [])

    def test_mouse_move_resize_maximise_and_close(self):
        app = self.app
        factory = ("console_ui._conpty.WindowsShell" if os.name == "nt"
                   else "console_ui.widgets_shell.LocalTerminal")
        from console_ui.widgets_localterm import _FitView, VtSource
        from console_ui.vt import Vt
        with mock.patch(factory) as start:
            term = start.return_value
            term.error = term.status = None
            sink = mock.Mock()
            view = term.view = _FitView(0, 0, 75, 22, VtSource(Vt(75, 22)), sink)
            object.__setattr__(view, "_lt", term)

            def exercise(handle, draw, **kwargs):
                def drag(x, y, dx, dy):
                    handle(("MOUSE_DOWN", x, y, 0))
                    handle(("MOUSE_DRAG", x + dx, y + dy, 0))
                    handle(("MOUSE_UP", x + dx, y + dy, 0))
                    draw(app.screen)

                draw(app.screen)
                x, y, w, h = view.x, view.y, view.w, view.h
                drag(x + 2, y - 1, -3, -1)
                self.assertEqual((view.x, view.y), (x - 3, y - 1))
                drag(view.x + w, view.y + h, -4, -2)
                self.assertEqual((view.w, view.h), (w - 4, h - 2))
                for _ in range(2):
                    handle(("MOUSE_DOWN", view.x + 2, view.y - 1, 0))
                    handle(("MOUSE_UP", view.x + 2, view.y - 1, 0))
                draw(app.screen)
                self.assertEqual((view.w, view.h), (94, 28))
                for _ in range(2):
                    handle(("MOUSE_DOWN", 4, 3, 0))
                    handle(("MOUSE_UP", 4, 3, 0))
                self.assertNotIn(mock.call("ENTER"), sink.call_args_list)
                for key in ("ESCAPE", "CTRL_C", "TAB"):
                    self.assertIs(handle(key), app._CONTINUE)
                    sink.assert_called_with(key)
                self.assertIsNone(handle(("MOUSE_DOWN", 93, 0, 0)))

            with mock.patch.object(app, "modal", exercise):
                self.assertIsNone(app.shell_window())
            term.close.assert_called_once_with()

    def test_missing_program_leaves_the_app_usable(self):
        with self.assertRaises(OSError):
            self.app.shell_window([os.path.join(sys.executable, "no-such-child")])
        self.assertIsNone(self.app.overlay)
