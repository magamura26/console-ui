"""
App.set_hover: pointer-motion reports can be switched while the program runs.

Headless: nothing reaches a terminal.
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

from console_ui.app import App  # noqa: E402  (first: it settles the keyboard modules' import order)
from console_ui import keyboard_win, transport  # noqa: E402
from console_ui.transport import PipeTransport, RecordingTransport, TtyTransport  # noqa: E402


class Raw:
    hover = False


class SetHoverTests(unittest.TestCase):
    def setUp(self):
        self.saved = keyboard_win.get_hover()
        self.addCleanup(keyboard_win.set_hover, self.saved)
        self.app = App(transport=PipeTransport(80, 24))
        self.told = []
        self.app.transport.set_hover = self.told.append

    def test_before_run_it_only_stores_the_value(self):
        keyboard_win.set_hover(False)
        self.app.set_hover(True)
        self.assertIs(self.app.hover, True)
        self.assertEqual(self.told, [])
        self.assertFalse(keyboard_win.get_hover())

    def test_while_running_the_terminal_is_told(self):
        self.app._in_run = True
        self.app.set_hover(True)
        self.assertEqual(self.told, [True])
        self.assertTrue(keyboard_win.get_hover())
        self.app.set_hover(False)
        self.assertEqual(self.told, [True, False])
        self.assertFalse(keyboard_win.get_hover())

    def test_auto_is_resolved_before_the_terminal_is_told(self):
        self.app._in_run = True
        with mock.patch.dict(os.environ, {"SSH_CONNECTION": "1 2 3 4"}):
            self.app.set_hover("auto")
        self.assertEqual(self.app.hover, "auto")
        self.assertEqual(self.told, [False])

    def test_switching_off_drops_a_shown_tooltip(self):
        self.app._in_run = True
        self.app._tip = (["x"], 1, 1)
        self.app.set_hover(False)
        self.assertIsNone(self.app._tip)


class TransportTests(unittest.TestCase):
    def tty(self):
        t = TtyTransport()
        t._raw = Raw()
        out = []
        t.write = out.append
        t.flush = lambda: None
        return t, out

    def test_a_posix_terminal_gets_the_tracking_mode(self):
        t, out = self.tty()
        with mock.patch.object(transport.os, "name", "posix"):
            t.set_hover(True)
            t.set_hover(False)
        self.assertEqual(out, ["\x1b[?1003h", "\x1b[?1003l\x1b[?1002h"])
        self.assertFalse(t._raw.hover)

    def test_the_windows_console_gets_no_escape_sequence(self):
        t, out = self.tty()
        with mock.patch.object(transport.os, "name", "nt"):
            t.set_hover(True)
        self.assertEqual(out, [])
        self.assertTrue(t._raw.hover)

    def test_nothing_is_written_before_enter(self):
        t = TtyTransport()
        out = []
        t.write = out.append
        t.set_hover(True)
        self.assertEqual(out, [])

    def test_a_pipe_has_nothing_to_tell(self):
        self.assertIsNone(PipeTransport(80, 24).set_hover(True))

    def test_a_recording_passes_it_on(self):
        inner = PipeTransport(80, 24)
        told = []
        inner.set_hover = told.append
        rec = RecordingTransport.__new__(RecordingTransport)
        rec.inner = inner
        rec.set_hover(True)
        self.assertEqual(told, [True])


if __name__ == "__main__":
    unittest.main()
