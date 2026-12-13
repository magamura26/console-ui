"""A solid badge keeps its caption readable on every theme's status colors."""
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

from console_ui import themes  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Badge  # noqa: E402

ROLES = ("success", "warning", "danger", "info")


def _caption_color(palette, role):
    scr = Screen(20, 1)
    scr.clear()
    Badge(0, 0, "OK", role, solid=True).draw(scr, palette, None, False)
    return scr.fg[scr._i(1, 0)]


class BadgeContrastTests(unittest.TestCase):
    def test_caption_is_readable_on_every_theme(self):
        for key, palette in themes.THEMES.items():
            for role in ROLES:
                with self.subTest(theme=key, role=role):
                    color = _caption_color(palette, role)
                    self.assertGreaterEqual(
                        themes.contrast(color, palette[role]), 3.0)

    def test_bright_fills_keep_the_dark_caption(self):
        self.assertEqual(
            _caption_color(themes.THEMES["dracula"], "success"), "#0a0a0c")

    def test_dark_fills_get_a_white_caption(self):
        self.assertEqual(
            _caption_color(themes.THEMES["github-light"], "success"), "#ffffff")

    def test_unknown_role_keeps_the_dark_caption(self):
        self.assertEqual(
            _caption_color(themes.THEMES["dracula"], "#33ff66"), "#0a0a0c")


if __name__ == "__main__":
    unittest.main()
