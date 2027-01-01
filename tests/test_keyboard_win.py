"""Pure-function tests for conui.console_ui.keyboard_win.decode().

decode() does no I/O (no msvcrt/ctypes calls), so these tests run on any
platform. The module is only skipped if it fails to import at all.
"""
import contextlib
import io
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from console_ui import keyboard  # noqa: F401  (the platform dispatcher first)
    from console_ui.keyboard_win import decode
    _IMPORT_ERROR = None
except Exception as e:  # pragma: no cover
    decode = None
    _IMPORT_ERROR = e


@unittest.skipIf(decode is None, "console_ui.keyboard_win failed to import: %r" % (_IMPORT_ERROR,))
class DecodeTests(unittest.TestCase):
    def test_extended_keys(self):
        cases = {
            72: "UP", 80: "DOWN", 75: "LEFT", 77: "RIGHT",
            71: "HOME", 79: "END", 73: "PGUP", 81: "PGDN",
            82: "INSERT", 83: "DELETE",
            59: "F1", 134: "F12",
            15: "BACKTAB",
        }
        for prefix in ("\x00", "\xe0"):
            for code, name in cases.items():
                with self.subTest(prefix=repr(prefix), code=code):
                    self.assertEqual(decode(prefix, chr(code)), name)

    def test_extended_unknown_scan_code(self):
        self.assertEqual(decode("\x00", chr(250)), "UNKNOWN")
        self.assertEqual(decode("\xe0", chr(250)), "UNKNOWN")

    def test_extended_missing_second_char(self):
        self.assertEqual(decode("\x00"), "UNKNOWN")

    def test_enter(self):
        self.assertEqual(decode("\r"), "ENTER")

    def test_backspace(self):
        self.assertEqual(decode("\x08"), "BACKSPACE")
        self.assertEqual(decode("\x7f"), "BACKSPACE")

    def test_tab(self):
        self.assertEqual(decode("\t"), "TAB")

    def test_escape(self):
        self.assertEqual(decode("\x1b"), "ESCAPE")

    def test_ctrl_a(self):
        self.assertEqual(decode(chr(1)), "CTRL_A")

    def test_ctrl_z(self):
        self.assertEqual(decode(chr(26)), "CTRL_Z")

    def test_printable_char(self):
        self.assertEqual(decode("q"), "q")

    def test_surrogate_pair_join(self):
        # U+1F600 GRINNING FACE -> surrogate pair D83D DE00
        hi, lo = "\ud83d", "\ude00"
        self.assertEqual(decode(hi, lo), "\U0001F600")

    def test_surrogate_missing_low(self):
        self.assertEqual(decode("\ud83d"), "UNKNOWN")

    def test_surrogate_invalid_low(self):
        self.assertEqual(decode("\ud83d", "x"), "UNKNOWN")


@unittest.skipUnless(sys.platform == "win32", "RawMode uses ctypes.windll, Windows only")
class RawModeTests(unittest.TestCase):
    """Tests for RawMode's console-mode contract.

    RawMode.__enter__ resolves kernel32 fresh via ``ctypes.windll.kernel32``
    each time. ``ctypes.windll`` is a LibraryLoader that caches the loaded
    DLL object as an attribute on itself, so ``ctypes.windll.kernel32``
    returns the *same* object on every access within a process. That makes
    it a stable seam: patching GetStdHandle/GetConsoleMode/SetConsoleMode on
    that cached object is visible to RawMode without touching keyboard_win.py
    or requiring a real console.
    """

    def setUp(self):
        import ctypes

        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from console_ui import keyboard_win

        self.keyboard_win = keyboard_win
        self.ctypes = ctypes
        self.k32 = ctypes.windll.kernel32

        self._orig_get_std_handle = self.k32.GetStdHandle
        self._orig_get_console_mode = self.k32.GetConsoleMode
        self._orig_set_console_mode = self.k32.SetConsoleMode

    def tearDown(self):
        self.k32.GetStdHandle = self._orig_get_std_handle
        self.k32.GetConsoleMode = self._orig_get_console_mode
        self.k32.SetConsoleMode = self._orig_set_console_mode

    def _install_handles(self, in_handle=111, out_handle=222):
        def fake_get_std_handle(which):
            return in_handle if which == self.keyboard_win.STD_IN else out_handle

        self.k32.GetStdHandle = fake_get_std_handle

    def _install_get_console_mode(self, in_mode=0xFFFF, out_mode=0x00F0, fail=False):
        def fake_get_console_mode(handle, mode_ptr):
            if fail:
                return 0
            mode_ptr._obj.value = in_mode if handle == 111 else out_mode
            return 1

        self.k32.GetConsoleMode = fake_get_console_mode

    def test_restores_saved_modes_when_body_raises(self):
        self._install_handles()
        self._install_get_console_mode(in_mode=0xAAAA, out_mode=0xBBBB)

        set_calls = []

        def fake_set_console_mode(handle, mode):
            set_calls.append((handle, mode))
            return 1

        self.k32.SetConsoleMode = fake_set_console_mode

        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                with self.keyboard_win.RawMode():
                    raise ValueError("boom inside raw mode")

        # First two SetConsoleMode calls are the mode changes on entry; the
        # last two (on exit, via __exit__) must restore the saved values.
        self.assertEqual(set_calls[-2], (111, 0xAAAA))
        self.assertEqual(set_calls[-1], (222, 0xBBBB))

    def test_get_console_mode_failure_raises_oserror(self):
        self._install_handles()
        self._install_get_console_mode(fail=True)

        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(OSError) as ctx:
                with self.keyboard_win.RawMode():
                    pass  # pragma: no cover - should not be reached

        self.assertIn("not a console", str(ctx.exception))

    def test_stdout_set_console_mode_steps_down_on_failure(self):
        self._install_handles()
        self._install_get_console_mode(in_mode=0x0000, out_mode=0x00F0)

        set_calls = []

        def fake_set_console_mode(handle, mode):
            set_calls.append((handle, mode))
            # Fail only the first SetConsoleMode call for the stdout handle
            # (the one that adds DISABLE_NEWLINE_AUTO_RETURN), simulating an
            # older conhost that rejects that flag.
            if handle == 222 and mode & self.keyboard_win.DISABLE_NEWLINE_AUTO_RETURN:
                return 0
            return 1

        self.k32.SetConsoleMode = fake_set_console_mode

        # Should not raise: __enter__ must catch the stdout failure and
        # retry with VT-processing only.
        with contextlib.redirect_stdout(io.StringIO()):
            with self.keyboard_win.RawMode():
                pass

        # __enter__ makes two SetConsoleMode(222, ...) calls (the failed
        # DISABLE_NEWLINE_AUTO_RETURN attempt, then the VT-only retry); a
        # third one happens later in __exit__ to restore the saved mode, so
        # only look at the first two calls made against the stdout handle.
        stdout_calls = [mode for handle, mode in set_calls if handle == 222]
        self.assertGreaterEqual(len(stdout_calls), 2, "expected an initial attempt plus a step-down retry")
        first, retry = stdout_calls[0], stdout_calls[1]
        self.assertTrue(first & self.keyboard_win.DISABLE_NEWLINE_AUTO_RETURN)
        self.assertFalse(retry & self.keyboard_win.DISABLE_NEWLINE_AUTO_RETURN)
        self.assertTrue(retry & self.keyboard_win.ENABLE_VT_PROCESSING)


if __name__ == "__main__":
    unittest.main()
