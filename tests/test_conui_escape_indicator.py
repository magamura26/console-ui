"""
Headless tests for Phase 4 (global ESC=back + top-right cols x rows
indicator) of the conui input/themes overhaul:

  - App.on_escape callback attr + the App._dispatch ESCAPE branch.
  - App._draw_menubar top-right indicator: "{cols}x{rows}" replacing the old
    "[?] " + palette["name"] text.

Same Windows strategy as the other conui/tui tests: stub termios/tty before
any console_ui import (console_ui.app pulls in console_ui.keyboard, which
imports termios at module scope), drive things headlessly, never call
app.run() / RawMode.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App
from console_ui.screen import Screen
from console_ui.themes import THEMES


PAL = THEMES["syard"]


def _row_text(scr, x, y, length):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(length))


# ---------------------------------------------------------------------------
# App-level: on_escape attr, _dispatch ESCAPE branch, top-right indicator.
# ---------------------------------------------------------------------------
class TestAppEscapeDispatch(unittest.TestCase):
    def test_on_escape_defaults_to_none(self):
        app = App(cols=100, rows=34)
        self.assertIsNone(app.on_escape)

    def test_escape_calls_on_escape_and_stops_when_consumed(self):
        app = App(cols=100, rows=34)
        calls = []

        def handler(a):
            calls.append(a)
            return True

        app.on_escape = handler
        app._dispatch("ESCAPE")
        self.assertEqual(calls, [app])

    def test_escape_falls_through_when_handler_returns_false(self):
        app = App(cols=100, rows=34)
        calls = []

        def handler(a):
            calls.append(a)
            return False

        app.on_escape = handler
        # Must not raise even though no widget consumes ESCAPE.
        app._dispatch("ESCAPE")
        self.assertEqual(calls, [app])

    def test_escape_is_noop_when_handler_unset(self):
        app = App(cols=100, rows=34)
        self.assertIsNone(app.on_escape)
        app._dispatch("ESCAPE")  # must not raise, must not quit
        self.assertTrue(app._running is False)  # run() never started; unaffected

    def test_escape_never_quits(self):
        app = App(cols=100, rows=34)
        app._running = True
        app.on_escape = lambda a: False
        app._dispatch("ESCAPE")
        self.assertTrue(app._running)


class TestTopRightIndicator(unittest.TestCase):
    def test_cols_by_rows_present_top_right_no_theme_name(self):
        app = App(cols=120, rows=40, theme="syard")
        app.menubar = [("&File", [{"label": "E&xit", "action": lambda a: a.quit()}])]
        scr = Screen(app.cols, app.rows)
        app._draw_menubar(scr)
        expect = "120×40"
        text = _row_text(scr, scr.cols - len(expect) - 2, 0, len(expect))
        self.assertEqual(text, expect)
        # theme name must be gone from row 0
        row0 = "".join(scr.ch[scr._i(x, 0)] for x in range(scr.cols))
        self.assertNotIn(app.palette["name"], row0)

    def test_indicator_updates_after_resize_dimensions_change(self):
        app = App(cols=100, rows=34, theme="syard")
        app.menubar = [("&File", [{"label": "E&xit", "action": lambda a: a.quit()}])]
        app.cols, app.rows = 160, 50
        app.screen.resize(app.cols, app.rows)
        scr = app.screen
        app._draw_menubar(scr)
        expect = "160×50"
        text = _row_text(scr, scr.cols - len(expect) - 2, 0, len(expect))
        self.assertEqual(text, expect)


# ---------------------------------------------------------------------------
# Wizard controller escape() dispatch.
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    unittest.main()
