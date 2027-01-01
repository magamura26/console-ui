"""
Regression tests for the 2026-10 review fixes:
  * parse_hotkey / draw_hot with a trailing '&' (IndexError before);
  * ListBox / Table with an empty model, and a model that shrank under the
    selection (IndexError / blank list before);
  * Slider with lo == hi (ZeroDivisionError before);
  * _menu_x reset when the menu bar is emptied (IndexError on a row-0 click);
  * a terminal reply string (late OSC 11 answer) is swallowed by read_key
    instead of being decoded as ALT_] + typed characters;
  * RawMode.__enter__ clears the key pushback buffer.
"""
import contextlib
import io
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

from console_ui import keyboard
from console_ui.app import App
from console_ui.screen import Screen
from console_ui.themes import THEMES
from console_ui.widgets import parse_hotkey, draw_hot, Button, ListBox, Table, Slider

PAL = THEMES[next(iter(THEMES))]


def _scr(cols=60, rows=12):
    s = Screen(cols, rows)
    s.clear()
    return s


class TestHotkey(unittest.TestCase):
    def test_trailing_ampersand_has_no_hotkey_and_draws(self):
        self.assertEqual(parse_hotkey("Save&"), ("Save", -1, None))
        self.assertEqual(parse_hotkey("&Save"), ("Save", 0, "s"))
        scr = _scr()
        draw_hot(scr, 0, 0, "Save", 4, "text", "winBg")      # out-of-range hi
        Button(0, 1, "Quit&").draw(scr, PAL, App(cols=60, rows=12), False)
        self.assertEqual("".join(scr.ch[0:4]), "Save")


class TestEmptyAndShrunkModels(unittest.TestCase):
    def test_listbox_empty_model_keys_and_draw(self):
        lb = ListBox(0, 0, [], w=20, h=5)
        app = App(cols=60, rows=12)
        for k in ("END", "DOWN", "PGDN", "UP", "HOME"):
            lb.on_key(k, app)
            self.assertEqual(lb.sel, 0)
        lb.draw(_scr(), PAL, app, True)

    def test_listbox_model_shrinks_under_selection(self):
        items = [str(i) for i in range(30)]
        lb = ListBox(0, 0, items, w=20, h=5)
        app = App(cols=60, rows=12)
        lb.on_key("END", app)
        self.assertEqual(lb.sel, 29)
        del items[5:]
        scr = _scr()
        lb.draw(scr, PAL, app, True)
        self.assertEqual(lb.sel, 4)
        self.assertLessEqual(lb.top, 4 - lb._vis() + 1 if lb._vis() <= 4 else 0)
        # the rows are painted, not blank
        self.assertTrue(any(c.isdigit() for c in scr.ch))

    def test_table_empty_model(self):
        t = Table(0, 0, [{"title": "a", "w": 5}], [], w=20, h=5)
        app = App(cols=60, rows=12)
        for k in ("DOWN", "UP"):
            t.on_key(k, app)
            self.assertEqual(t.sel, 0)
        t.draw(_scr(), PAL, app, True)


class TestSlider(unittest.TestCase):
    def test_degenerate_range_and_out_of_range_value(self):
        app = App(cols=60, rows=12)
        Slider(0, 0, value=1, lo=1, hi=1).draw(_scr(), PAL, app, True)
        Slider(0, 0, value=500, lo=0, hi=100).draw(_scr(), PAL, app, False)
        Slider(0, 0, value=-5, lo=0, hi=100).draw(_scr(), PAL, app, False)


class TestMenuBarEmptied(unittest.TestCase):
    def test_click_on_row_zero_after_menus_removed(self):
        app = App(cols=60, rows=12)
        app.menubar = [("&File", [{"label": "Quit", "action": lambda a: a.quit()}])]
        app.system_menu = False
        app.screen.clear()
        app._draw_menubar(app.screen)
        self.assertTrue(app._menu_x)
        app.menubar = []
        app._draw_menubar(app.screen)
        self.assertEqual(app._menu_x, [])
        app._dispatch(("MOUSE_DOWN", 3, 0, 0))     # must not raise


@unittest.skipIf(sys.platform == "win32", "POSIX decoder")
class TestReplyStringSink(unittest.TestCase):
    def _keys(self, data, n):
        r, w = os.pipe()
        try:
            os.write(w, data)
            os.close(w)
            keyboard._PUSHBACK.clear()
            return [keyboard.read_key(r, 0.2) for _ in range(n)]
        finally:
            os.close(r)
            keyboard._PUSHBACK.clear()

    def test_late_osc11_reply_is_not_typed(self):
        # The writer is closed, so the read after the last key sees EOF.
        data = b"a\x1b]11;rgb:1010/2020/3030\x1b\\b"
        self.assertEqual(self._keys(data, 4), ["a", "b", "EOF", None])
        data = b"\x1b]11;rgb:10/20/30\x07x"
        self.assertEqual(self._keys(data, 2), ["x", "EOF"])

    def test_dcs_and_truncated_reply_do_not_stall(self):
        self.assertEqual(self._keys(b"\x1bP1$r0q\x1b\\y", 2), ["y", "EOF"])
        with mock.patch.object(keyboard, "STRING_TIMEOUT", 0.01):
            self.assertEqual(self._keys(b"\x1b]11;rgb:10", 2), ["EOF", None])

    def test_alt_keys_still_decode(self):
        self.assertEqual(self._keys(b"\x1bx", 1), ["ALT_x"])

    def test_pushback_partial_reply_is_swallowed_by_sink(self):
        r, w = os.pipe()
        try:
            keyboard._reset()
            keyboard._PUSHBACK.extend(b"\x1b]11;rg")       # what a timed-out query leaves
            os.write(w, b"b:1010/2020/3030\x1b\\q")        # ...and the tail arriving later
            os.close(w)
            self.assertEqual(keyboard.read_key(r, 0.2), "q")
        finally:
            os.close(r)
            keyboard._PUSHBACK.clear()

    def test_rawmode_enter_clears_pushback(self):
        keyboard._PUSHBACK.extend(b"junk")
        rm = keyboard._PosixRawMode(fd=0)
        # _raw_on: entered and never left, which the tests after this one must not see
        with mock.patch.object(keyboard, "_raw_on", [None]), \
                mock.patch("termios.tcgetattr", return_value=None), \
                mock.patch("tty.setraw"), \
                contextlib.redirect_stdout(io.StringIO()):
            rm.__enter__()
        self.assertEqual(bytes(keyboard._PUSHBACK), b"")


if __name__ == "__main__":
    unittest.main()
