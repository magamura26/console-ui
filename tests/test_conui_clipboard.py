"""
Tests for console_ui/clipboard.py (OSC 52), App.copy / the copy_key binding,
App.set_title / bell, toast(role="error") and keyboard_win.set_console_title.
"""
import base64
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

from console_ui import keyboard  # noqa: E402,F401  (the platform dispatcher first)
from console_ui import clipboard, i18n, keyboard_win  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport, TtyTransport  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402


def _app():
    tp = PipeTransport(60, 16)
    return App(transport=tp), tp


class TestClipboardModule(unittest.TestCase):
    def test_sequence_is_osc52_base64(self):
        seq = clipboard.sequence("héllo")
        b64 = base64.b64encode("héllo".encode("utf-8")).decode("ascii")
        self.assertEqual(seq, "\x1b]52;c;%s\x1b\\" % b64)

    def test_copy_writes_through_callable(self):
        out = []
        self.assertTrue(clipboard.copy("abc", write=out.append))
        self.assertEqual(out, ["\x1b]52;c;YWJj\x1b\\"])

    def test_copy_defaults_to_stdout(self):
        fake = mock.Mock()
        with mock.patch.object(sys, "stdout", fake):
            clipboard.copy("x")
        fake.write.assert_called_once_with(clipboard.sequence("x"))

    def test_oversize_is_a_noop(self):
        out = []
        big = "a" * (clipboard.MAX_BYTES + 1)
        self.assertFalse(clipboard.copy(big, write=out.append))
        self.assertEqual(out, [])
        self.assertIsNone(clipboard.sequence(big))
        # a file name that is not Unicode
        self.assertEqual(clipboard.sequence("a\udc80b"), clipboard.sequence("a?b"))
        self.assertIsNotNone(clipboard.sequence("a" * clipboard.MAX_BYTES))


class TestAppCopy(unittest.TestCase):
    def test_app_copy_writes_osc52_and_toasts(self):
        app, tp = _app()
        i18n.set("en")
        app.copy("hello")
        self.assertIn(clipboard.sequence("hello"), tp.text())
        self.assertEqual(app._toasts[-1][0], "Copied 5 chars")
        self.assertEqual(app._toasts[-1][1], "success")

    def test_copied_key_in_every_table(self):
        for code in ("en", "de", "es", "fr", "hu"):
            self.assertTrue(i18n.has("clipboard.copied", code), code)
            i18n.set(code)
            self.assertIn("7", i18n.t("clipboard.copied", n=7))
        i18n.set("en")

    def test_copy_key_calls_focused_copy_text(self):
        app, tp = _app()
        i18n.set("en")

        class W(Widget):
            def copy_text(self):
                return "from widget"

            def on_key(self, key, app):
                raise AssertionError("copy key must not reach on_key")

        app.add(W(1, 1))
        self.assertEqual(App.copy_key, "CTRL_INSERT")
        app._dispatch("CTRL_INSERT")
        self.assertIn(clipboard.sequence("from widget"), tp.text())

    def test_copy_key_without_copy_text_falls_through(self):
        app, tp = _app()
        got = []

        class W(Widget):
            def on_key(self, key, app):
                got.append(key)
                return True

        app.add(W(1, 1))
        app._dispatch("CTRL_INSERT")
        self.assertEqual(got, ["CTRL_INSERT"])
        self.assertEqual(tp.text(), "")

    def test_copy_key_can_be_disabled(self):
        app, tp = _app()

        class W(Widget):
            def copy_text(self):
                return "x"

        app.add(W(1, 1))
        app.copy_key = None
        app._dispatch("CTRL_INSERT")
        self.assertEqual(tp.text(), "")

    def test_empty_copy_text_copies_nothing(self):
        app, tp = _app()

        class W(Widget):
            def copy_text(self):
                return ""

        app.add(W(1, 1))
        app._dispatch("CTRL_INSERT")
        self.assertEqual(tp.text(), "")


class TestTitleBell(unittest.TestCase):
    def test_tty_set_title_writes_osc2(self):
        tp = TtyTransport()
        out = []
        with mock.patch.object(sys, "stdout", mock.Mock(write=out.append)):
            if sys.platform == "win32":
                with mock.patch.object(keyboard_win, "set_console_title", lambda s: False):
                    tp.set_title("My App")
            else:
                tp.set_title("My App")
        self.assertEqual(out, ["\x1b]2;My App\x1b\\"])

    def test_set_title_strips_escape_bytes(self):
        tp = PipeTransport()
        from console_ui.transport import Transport
        Transport.set_title(tp, "a\x1bb\x07c")
        self.assertEqual(tp.text(), "\x1b]2;abc\x1b\\")

    def test_tty_bell_writes_bel(self):
        tp = TtyTransport()
        out = []
        with mock.patch.object(sys, "stdout", mock.Mock(write=out.append)):
            tp.bell()
        self.assertEqual(out, ["\x07"])

    def test_toast_error_rings_once_and_maps_to_danger(self):
        app, tp = _app()
        app.toast("boom", role="error")
        app.toast("info", role="info")
        self.assertEqual(tp.bells, 1)
        self.assertEqual(app._toasts[0][1], "danger")

    def test_set_console_title_off_windows_returns_false(self):
        if sys.platform == "win32":
            self.skipTest("Windows: real kernel32")
        self.assertFalse(keyboard_win.set_console_title("x"))

    def test_set_console_title_uses_kernel32(self):
        k32 = mock.Mock()
        k32.SetConsoleTitleW.return_value = 1
        fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=k32))
        with mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertTrue(keyboard_win.set_console_title("T"))
        k32.SetConsoleTitleW.assert_called_once_with("T")


if __name__ == "__main__":
    unittest.main()
