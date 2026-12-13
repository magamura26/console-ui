"""
Headless unittest coverage for console_ui.widgets_ext (TextView,
HighlightListBox, SearchInput) — the pytest-style files next to this one are
not collected by ``unittest discover``.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen
from console_ui.themes import THEMES
from console_ui.widgets_ext import TextView

PAL = THEMES["syard"]


class TestTextViewStaleTop(unittest.TestCase):
    def test_top_is_clamped_when_lines_are_replaced_directly(self):
        tv = TextView(0, 0, 30, 8, lines=["line %d" % i for i in range(100)])
        tv.on_key("END", None)
        self.assertEqual(tv.top, 94)
        tv.lines = ["only", "two"]
        scr = Screen(40, 20)
        tv.draw(scr, PAL, None, True)
        self.assertEqual(tv.top, 0)
        self.assertEqual("".join(scr.ch[scr._i(1 + k, 1)] for k in range(4)), "only")
        for y in range(8, 20):
            for x in range(40):
                self.assertEqual(scr.ch[scr._i(x, y)], " ", (x, y))


if __name__ == "__main__":
    unittest.main()
