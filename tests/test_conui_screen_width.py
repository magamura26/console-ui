"""
``display_width`` / ``segments`` for emoji sequences (review §4 "Unicode
width"): ZWJ sequences, VS15/VS16, regional-indicator pairs and skin-tone
modifiers, on top of the East-Asian wide / combining rules.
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

from console_ui.screen import Screen, display_width, segments  # noqa: E402

FAMILY = "\U0001F468‍\U0001F469‍\U0001F467"     # 👨‍👩‍👧
FLAG_HU = "\U0001F1ED\U0001F1FA"                            # 🇭🇺
HEART_VS16 = "❤️"                                 # ❤️
HEART = "❤"                                            # ❤
THUMBS_TONE = "\U0001F44D\U0001F3FD"                        # 👍🏽
E_ACUTE = "é"                                         # é (decomposed)


class TestDisplayWidth(unittest.TestCase):
    def test_required_cases(self):
        self.assertEqual(display_width(FAMILY), 2)
        self.assertEqual(display_width(FLAG_HU), 2)
        self.assertEqual(display_width(HEART_VS16), 2)
        self.assertEqual(display_width(HEART), 1)
        self.assertEqual(display_width(THUMBS_TONE), 2)
        self.assertEqual(display_width(E_ACUTE), 1)
        self.assertEqual(display_width("é"), 1)
        self.assertEqual(display_width("日本"), 4)

    def test_ascii_fast_path_and_basics(self):
        self.assertEqual(display_width(""), 0)
        self.assertEqual(display_width("hello"), 5)
        self.assertEqual(display_width(1234), 4)
        self.assertEqual(display_width("Ａ"), 2)
        self.assertEqual(display_width("·│┼"), 3)
        self.assertEqual(Screen.display_width("日本"), 4)

    def test_mixed_strings(self):
        self.assertEqual(display_width("a" + FAMILY + "b"), 4)
        self.assertEqual(display_width(FLAG_HU + FLAG_HU), 4)
        self.assertEqual(display_width(FLAG_HU + "x"), 3)
        self.assertEqual(display_width(HEART_VS16 + HEART), 3)
        self.assertEqual(display_width("日" + E_ACUTE + "本"), 5)
        # a lone regional indicator is still one width-2 glyph
        self.assertEqual(display_width("\U0001F1ED"), 2)
        # three RIs: one pair + one single
        self.assertEqual(display_width("\U0001F1ED\U0001F1FA\U0001F1ED"), 4)

    def test_selectors(self):
        # VS16 widens only text-presentation bases in the emoji ranges
        self.assertEqual(display_width("☀️"), 2)      # ☀️
        self.assertEqual(display_width("⭐️"), 2)      # ⭐️ (already W)
        self.assertEqual(display_width("a️"), 1)           # not an emoji base
        # VS15 forces text presentation: width 1
        self.assertEqual(display_width("\U0001F600︎"), 1)
        self.assertEqual(display_width("❤︎"), 1)
        # selectors and modifiers with nothing before them are zero width
        self.assertEqual(display_width("️"), 0)
        self.assertEqual(display_width("\U0001F3FD"), 0)
        self.assertEqual(display_width("́"), 0)

    def test_zwj_sequences(self):
        # flag: waving white flag + VS16 + ZWJ + rainbow
        self.assertEqual(display_width("\U0001F3F3️‍\U0001F308"), 2)
        # runner + ZWJ + female sign + VS16
        self.assertEqual(display_width("\U0001F3C3‍♀️"), 2)
        # ZWJ with a skin tone on the first element
        self.assertEqual(display_width("\U0001F468\U0001F3FD‍\U0001F4BB"), 2)
        # a trailing ZWJ joins nothing
        self.assertEqual(display_width("\U0001F468‍"), 2)

    def test_segments(self):
        self.assertEqual(segments("ab"), [("a", 1), ("b", 1)])
        self.assertEqual(segments("日本"), [("日", 2), ("本", 2)])
        self.assertEqual(segments(E_ACUTE), [(E_ACUTE, 1)])
        self.assertEqual(segments(FAMILY), [(FAMILY, 2)])
        self.assertEqual(segments(FLAG_HU + "x"), [(FLAG_HU, 2), ("x", 1)])
        self.assertEqual(segments(HEART_VS16), [(HEART_VS16, 2)])
        self.assertEqual(segments(THUMBS_TONE), [(THUMBS_TONE, 2)])
        self.assertEqual(segments("́a"), [("́", 0), ("a", 1)])
        self.assertEqual("".join(t for t, _ in segments("x" + FAMILY + HEART_VS16 + FLAG_HU)),
                         "x" + FAMILY + HEART_VS16 + FLAG_HU)


if __name__ == "__main__":
    unittest.main()
