"""
Headless tests for console_ui.menus._accel_items: unique '&' accelerators,
no duplicates once the letters run out, and display names that already hold
an '&' (parse_hotkey has no escape) or are empty.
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

from console_ui.menus import _accel_items, theme_menu, lang_menu  # noqa: E402
from console_ui.widgets import parse_hotkey  # noqa: E402


def _keys(items):
    return [parse_hotkey(it["label"])[2] for it in items]


class TestAccelItems(unittest.TestCase):
    def test_unique_letters_first_free_letter_wins(self):
        items = _accel_items([("Alpha", 1), ("Amber", 2), ("Beta", 3)], lambda k: k)
        self.assertEqual([it["label"] for it in items], ["&Alpha", "A&mber", "&Beta"])
        self.assertEqual(_keys(items), ["a", "m", "b"])

    def test_no_duplicate_once_letters_are_exhausted(self):
        items = _accel_items([("ab", 1), ("ba", 2), ("ab", 3), ("b", 4)], lambda k: k)
        keys = [k for k in _keys(items) if k is not None]
        self.assertEqual(len(keys), len(set(keys)), items)
        self.assertEqual(items[2]["label"], "ab")        # no letter left: no '&'
        self.assertEqual(items[3]["label"], "b")
        for it in items:
            self.assertEqual(parse_hotkey(it["label"])[0], it["label"].replace("&", ""))

    def test_empty_and_blank_names_do_not_raise(self):
        items = _accel_items([("", 1), ("   ", 2), ("x", 3)], lambda k: k)
        self.assertEqual([it["label"] for it in items], ["", "   ", "&x"])
        self.assertEqual(items[0]["action"], 1)

    def test_ampersand_in_a_display_name_is_stripped_not_misparsed(self):
        items = _accel_items([("Rock & Roll", 1), ("R&B", 2)], lambda k: k)
        for it in items:
            text, hi, key = parse_hotkey(it["label"])
            self.assertNotIn("&", text)
            self.assertTrue(0 <= hi < len(text), it)
        self.assertEqual(parse_hotkey(items[0]["label"])[0], "Rock  Roll")
        self.assertEqual(_keys(items), ["r", "b"])

    def test_builtin_menus_are_unique(self):
        for items in (theme_menu(), lang_menu()):
            items = [it for it in items if not it.get("sep")]
            keys = [k for k in _keys(items) if k is not None]
            self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
