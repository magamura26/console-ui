"""Pure text effect functions: wipe, scramble, converge and sand."""
import os
import random
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.textfx import (  # noqa: E402
    GLYPHS, Reveal, converge, sand, scramble, wipe)


class TextFxTests(unittest.TestCase):
    def test_wipe_reveals_prefix_by_progress(self):
        self.assertEqual(wipe("abcd", 0.0), "    ")
        self.assertEqual(wipe("abcd", 0.5), "ab  ")
        self.assertEqual(wipe("abcd", 1.0), "abcd")

    def test_wipe_keeps_width(self):
        self.assertEqual(len(wipe("hello", 0.3)), 5)

    def test_scramble_resolves_left_to_right(self):
        rng = random.Random(1)
        out = scramble("abcd", 0.5, rng)
        self.assertEqual(out[:2], "ab")
        self.assertIn(out[2], GLYPHS)
        self.assertIn(out[3], GLYPHS)

    def test_scramble_keeps_spaces_and_finishes_exact(self):
        self.assertEqual(scramble("a b", 0.0, random.Random(2))[1], " ")
        self.assertEqual(scramble("a b", 1.0, random.Random(2)), "a b")

    def test_scramble_is_seeded(self):
        self.assertEqual(scramble("hello", 0.4, random.Random(7)),
                         scramble("hello", 0.4, random.Random(7)))

    def test_progress_is_clamped(self):
        self.assertEqual(wipe("abcd", -1.0), "    ")
        self.assertEqual(wipe("abcd", 2.0), "abcd")
        self.assertEqual(scramble("ab", 5.0, random.Random(1)), "ab")

    def test_converge_empty_at_end(self):
        self.assertEqual(converge("abc", 1.0, random.Random(3), 40, 20, 5), [])

    def test_converge_positions_inside_box(self):
        cells = converge("abc", 0.2, random.Random(3), 40, 20, 5)
        self.assertTrue(cells)
        self.assertTrue(all(0 <= x < 40 and 0 <= y < 20 for x, y, _ in cells))
        self.assertTrue(all(ch in GLYPHS for _, _, ch in cells))

    def test_sand_lands_on_target_row(self):
        self.assertEqual(sand("abc", 1.0, random.Random(4), 40, 20, 5), [])

    def test_sand_falls_from_above_target(self):
        cells = sand("abc", 0.1, random.Random(4), 40, 20, 5)
        self.assertTrue(cells)
        self.assertTrue(all(y <= 5 for _, y, _ in cells))

    def test_both_are_seeded(self):
        a = sand("hello", 0.5, random.Random(9), 40, 20, 3)
        self.assertEqual(a, sand("hello", 0.5, random.Random(9), 40, 20, 3))
        b = converge("hello", 0.5, random.Random(9), 40, 20, 3)
        self.assertEqual(b, converge("hello", 0.5, random.Random(9), 40, 20, 3))

    def test_spaces_emit_no_particles(self):
        self.assertEqual(converge("   ", 0.2, random.Random(1), 40, 20, 5), [])
        self.assertEqual(sand("   ", 0.2, random.Random(1), 40, 20, 5), [])


    def test_reveal_progress_follows_clock(self):
        now = [0.0]
        r = Reveal(clock=lambda: now[0])
        r.start("row1", "wipe", 1.0)
        now[0] = 0.5
        self.assertAlmostEqual(r.progress("row1"), 0.5)
        now[0] = 1.0
        self.assertIsNone(r.progress("row1"))
        self.assertFalse(r.active())

    def test_reveal_finish_all_ends_everything(self):
        r = Reveal(clock=lambda: 0.0)
        r.start("a", "scramble", 2.0)
        r.finish_all()
        self.assertFalse(r.active())
        self.assertIsNone(r.progress("a"))

    def test_reveal_clear_forgets_rows(self):
        r = Reveal(clock=lambda: 0.0)
        r.start("a", "sand", 1.0)
        r.clear()
        self.assertFalse(r.active())

    def test_reveal_unknown_effect_raises(self):
        with self.assertRaises(ValueError):
            Reveal(clock=lambda: 0.0).start("a", "dissolve", 1.0)

    def test_reveal_unknown_key_has_no_progress(self):
        self.assertIsNone(Reveal(clock=lambda: 0.0).progress("nope"))

    def test_reveal_seed_is_kept_per_key(self):
        r = Reveal(clock=lambda: 0.0)
        r.start("a", "wipe", 1.0, seed=42)
        r.start("b", "wipe", 1.0)
        self.assertEqual(r.seed("a"), 42)
        self.assertIsInstance(r.seed("b"), int)
        self.assertEqual(r.seed("b"), r.seed("b"))
        self.assertIsNone(r.seed("missing"))

    def test_reveal_seed_dropped_when_done(self):
        now = [0.0]
        r = Reveal(clock=lambda: now[0])
        r.start("a", "wipe", 1.0, seed=5)
        now[0] = 2.0
        self.assertIsNone(r.progress("a"))
        self.assertIsNone(r.seed("a"))


if __name__ == "__main__":
    unittest.main()
