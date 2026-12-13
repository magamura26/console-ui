"""
``forms._wrap`` breaks a word longer than the width in one pass. The rows
are the ones the old loop (measure the rest, cut a head, repeat) gave.
"""
import os
import random
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.forms import _wrap  # noqa: E402
from console_ui.screen import Screen, display_width  # noqa: E402


def _old_break(lines, width):
    out = []
    for ln in lines:
        while display_width(ln) > width:
            head = Screen.fit(ln, width, ellipsis=False)
            if not head:
                break
            out.append(head)
            ln = ln[len(head):]
        out.append(ln)
    return out


ALPHABET = ["a", "b", "Z", "é", "é", "日", "本", "ｆ", "👍", "👍\U0001F3FD",
            "👨‍👩‍👧", "🇩🇪", "🇭", "❤️", "❤", "́", "-"]


class TestHardBreak(unittest.TestCase):
    def test_the_rows_are_the_ones_the_old_loop_gave(self):
        rng = random.Random(7)
        for _ in range(400):
            word = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 40)))
            for width in (1, 2, 3, 5, 8, 13):
                self.assertEqual(_wrap(word, width), _old_break([word], width),
                                 (word, width))

    def test_ascii_words(self):
        self.assertEqual(_wrap("abcdefghij", 4), ["abcd", "efgh", "ij"])
        self.assertEqual(_wrap("ab abcdefghij c", 4), ["ab", "abcd", "efgh", "ij", "c"])
        self.assertEqual(_wrap("abcd", 4), ["abcd"])

    def test_a_glyph_wider_than_the_width_stops_the_breaking(self):
        self.assertEqual(_wrap("a日本b", 1), ["a", "日本b"])

    def test_a_very_long_word_takes_linear_time(self):
        for word in ("x" * 400000, "日本語" * 60000, "é" * 100000):
            started = time.time()
            rows = _wrap(word, 40)
            self.assertLess(time.time() - started, 5.0)
            self.assertEqual("".join(rows), word)
            self.assertTrue(all(display_width(r) <= 40 for r in rows[:50]))


if __name__ == "__main__":
    unittest.main()
