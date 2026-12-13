"""
Screen.cells and Screen.blit (phase D1 of the render-performance plan) and
the slice paths that replaced per-cell loops (alpha / solid shadows).

Every check compares against a path that existed before: ``text`` (for
``cells`` with one colour), ``put`` cell by cell (``Screen.bulk = False``)
and the per-cell shadow loops. Buffer and dirty mask must be the same, in
compare mode and in frame mode, clipped or not.
"""
import os
import random
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen, cells as cell_list  # noqa: E402
from test_conui_wire_fuzz import wide_pairs_intact  # noqa: E402

NARROW = "  abcXYZ09.·─│█▀▄é"
WIDE = "漢字\U0001f600Ａ"
MARK = "́"
ROLES = ["text", "accent", "winBg", "#102030", "~text"]


def state(scr):
    return (scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:], bytes(scr._dirty))


def base_screen(rng, cols=16, rows=4, blind=False):
    """A screen with mixed content (wide glyphs included), rendered once
    so that the dirty mask starts clear."""
    scr = Screen(cols, rows)
    scr.color_mode = "truecolor"
    for y in range(rows):
        s = "".join(rng.choice(NARROW + WIDE) for _ in range(cols))
        scr.text(0, y, s, rng.choice(ROLES), rng.choice(ROLES), rng.choice((0, 1)))
    scr._dirty = bytearray(cols * rows)
    if blind:
        scr.begin_frame()
    return scr


def twins(seed, blind):
    a = base_screen(random.Random(seed), blind=blind)
    b = base_screen(random.Random(seed), blind=blind)
    return a, b


def rand_clip(rng, scr):
    if rng.random() < 0.4:
        scr.push_clip(rng.randint(-2, scr.cols), rng.randint(-1, scr.rows),
                      rng.randint(0, scr.cols), rng.randint(0, scr.rows))


def rand_text(rng, n, wide=True):
    out = []
    for _ in range(n):
        r = rng.random()
        if wide and r < 0.15:
            out.append(rng.choice(WIDE))
        elif wide and r < 0.2:
            out.append(MARK)
        elif r < 0.23:
            out.append("\x1b")
        else:
            out.append(rng.choice(NARROW))
    return "".join(out)


class TestCellsIsText(unittest.TestCase):
    """``cells`` with one value per colour draws exactly what ``text``
    draws, wide glyphs, marks, control characters and clips included."""

    def test_random(self):
        for seed in range(400):
            blind = seed % 2 == 1
            a, b = twins(seed, blind)
            rng = random.Random(seed)
            for scr in (a, b):
                rand_clip(random.Random(seed + 7), scr)
            for _ in range(6):
                s = rand_text(rng, rng.randint(0, 14))
                x, y = rng.randint(-4, 17), rng.randint(-1, 4)
                fg, bg, at = rng.choice(ROLES + [None]), rng.choice(ROLES + [None]), rng.choice((0, 2))
                a.cells(x, y, s, fg, bg, at)
                b.text(x, y, s, fg, bg, at)
                self.assertEqual(state(a), state(b), (seed, s, x, y))
                self.assertTrue(wide_pairs_intact(a), (seed, s, x, y))

    def test_list_form_is_the_str_form(self):
        rng = random.Random(5)
        for seed in range(200):
            a, b = twins(seed, seed % 2 == 0)
            s = rand_text(rng, rng.randint(1, 12)).replace("\x1b", " ")
            n = len(cell_list(s))
            fg = [rng.choice(ROLES) for _ in range(n)]
            x = rng.randint(-3, 14)
            a.cells(x, 1, s, fg, "winBg", 0)
            b.cells(x, 1, cell_list(s), fg, "winBg", 0)
            self.assertEqual(state(a), state(b), (seed, s))


class TestCellsIsPut(unittest.TestCase):
    """Narrow glyphs with a colour, background and attribute per cell:
    the slice path (``bulk``) and ``put`` cell by cell agree."""

    def test_random(self):
        for seed in range(400):
            blind = seed % 3 == 0
            a, b = twins(seed, blind)
            b.bulk = False
            rng = random.Random(seed)
            for scr in (a, b):
                rand_clip(random.Random(seed + 3), scr)
            for _ in range(5):
                n = rng.randint(0, 20)
                glyphs = [rng.choice(NARROW) for _ in range(n)]
                chars = "".join(glyphs) if rng.random() < 0.5 else glyphs
                fg = [rng.choice(ROLES) for _ in range(n)] if rng.random() < 0.7 else rng.choice(ROLES)
                bg = [rng.choice(ROLES) for _ in range(n)] if rng.random() < 0.7 else rng.choice(ROLES)
                at = [rng.choice((0, 1, 8)) for _ in range(n)] if rng.random() < 0.5 else 4
                x, y = rng.randint(-6, 18), rng.randint(-1, 4)
                a.cells(x, y, chars, fg, bg, at)
                b.cells(x, y, chars, fg, bg, at)
                self.assertEqual(state(a), state(b), (seed, chars, x, y))

    def test_unchanged_row_marks_nothing(self):
        scr = Screen(10, 2)
        fg = ["#%06x" % i for i in range(10)]
        scr.cells(0, 0, "abcdefghij", fg, "winBg", 0)
        scr._dirty = bytearray(20)
        scr.cells(0, 0, list("abcdefghij"), tuple(fg), "winBg", [0] * 10)
        self.assertEqual(bytes(scr._dirty), bytes(20))
        fg[3] = "#ffffff"
        scr.cells(0, 0, "abcdefghij", fg, "winBg", 0)
        self.assertEqual(bytes(scr._dirty), bytes(3) + b"\x01" + bytes(16))

    def test_frame_mode_marks_nothing(self):
        scr = Screen(10, 1)
        scr._dirty = bytearray(10)
        scr.begin_frame()
        scr.cells(2, 0, "xyz", ["a", "b", "c"], ["d", "e", "f"], [1, 2, 3])
        scr.end_frame()
        self.assertEqual(bytes(scr._dirty), bytes(10))
        self.assertEqual(scr.ch[2:5], ["x", "y", "z"])
        self.assertEqual(scr.fg[2:5], ["a", "b", "c"])
        self.assertEqual(scr.at[2:5], [1, 2, 3])


class TestCellsEdges(unittest.TestCase):
    def test_bad_cells_of_a_sequence_become_blanks(self):
        scr = Screen(8, 1)
        scr.cells(0, 0, ["a", "漢", "", MARK, "", "\x07", "字", "b"], "text", "winBg")
        # the wide glyph at the end has no placeholder in the row: a blank
        self.assertEqual(scr.ch, ["a", "漢", "", " ", " ", "�", " ", "b"])
        self.assertTrue(wide_pairs_intact(scr))

    def test_wide_glyph_cut_by_the_clip(self):
        scr = Screen(8, 1)
        scr.push_clip(2, 0, 3, 1)
        scr.cells(1, 0, "漢字ab", ["r1", "r1", "r2", "r2", "r3", "r4"], "winBg")
        self.assertEqual(scr.ch, [" ", " ", " ", "字", "", " ", " ", " "])
        self.assertEqual(scr.fg[2:5], ["r1", "r2", "r2"])

    def test_row_cuts_a_wide_glyph_on_screen(self):
        scr = Screen(6, 1)
        scr.text(0, 0, "漢ab字", "text", "winBg")
        scr.cells(1, 0, "xyz", ["a", "b", "c"], "winBg")
        self.assertEqual(scr.ch, [" ", "x", "y", "z", "字", ""])
        scr.cells(4, 0, "q", "a", "winBg")       # over 字: its placeholder goes
        self.assertEqual(scr.ch, [" ", "x", "y", "z", "q", " "])
        self.assertTrue(wide_pairs_intact(scr))

    def test_length_mismatch_raises(self):
        scr = Screen(8, 1)
        with self.assertRaises(ValueError):
            scr.cells(0, 0, "abc", ["a", "b"], "winBg")
        with self.assertRaises(ValueError):
            scr.cells(0, 0, "a漢", "text", ["a", "b"])     # 3 columns
        with self.assertRaises(ValueError):
            scr.cells(0, 0, "abc", "text", "winBg", [0, 1])

    def test_outside_does_nothing(self):
        scr = Screen(4, 2)
        before = state(scr)
        scr.cells(0, 2, "abcd", "x", "y")
        scr.cells(4, 0, "abcd", "x", "y")
        scr.cells(-4, 0, "abcd", "x", "y")
        self.assertEqual(state(scr), before)


class TestBlit(unittest.TestCase):
    def test_copies_an_off_screen_screen(self):
        src = Screen(5, 2)
        src.text(0, 0, "a漢bc", "accent", "winBg", 1)
        src.text(0, 1, "defgh", "text", "#102030", 0)
        dst = Screen(8, 4)
        dst.blit(2, 1, 5, 2, src.ch, src.fg, src.bg, src.at)
        for r in range(2):
            a = (r + 1) * 8 + 2
            self.assertEqual(dst.ch[a:a + 5], src.ch[r * 5:r * 5 + 5])
            self.assertEqual(dst.fg[a:a + 5], src.fg[r * 5:r * 5 + 5])
            self.assertEqual(dst.bg[a:a + 5], src.bg[r * 5:r * 5 + 5])
            self.assertEqual(dst.at[a:a + 5], src.at[r * 5:r * 5 + 5])

    def test_is_cells_per_row_and_keeps_pairs(self):
        for seed in range(300):
            rng = random.Random(seed)
            w, h = rng.randint(1, 9), rng.randint(1, 4)
            src = base_screen(random.Random(seed + 1), w, h)
            a, b = twins(seed, seed % 2 == 0)
            for scr in (a, b):
                rand_clip(random.Random(seed + 2), scr)
            x, y = rng.randint(-w, 17), rng.randint(-h, 4)
            a.blit(x, y, w, h, src.ch, src.fg, src.bg, src.at)
            for r in range(h):
                s = slice(r * w, r * w + w)
                b.cells(x, y + r, src.ch[s], src.fg[s], src.bg[s], src.at[s])
            self.assertEqual(state(a), state(b), seed)
            self.assertTrue(wide_pairs_intact(a), seed)

    def test_short_lists_raise(self):
        with self.assertRaises(ValueError):
            Screen(4, 4).blit(0, 0, 2, 2, ["a"] * 3, ["x"] * 4, ["y"] * 4, [0] * 4)


class TestShadowRows(unittest.TestCase):
    """The alpha and solid shadows written as rows leave the cells and the
    dirty mask of the per-cell loops (``Screen.bulk = False``)."""

    def test_random(self):
        for seed in range(400):
            blind = seed % 2 == 0
            a, b = twins(seed, blind)
            b.bulk = False
            style = "alpha" if seed % 4 < 2 else "solid"
            rng = random.Random(seed)
            for scr in (a, b):
                scr.shadow_style = style
                rand_clip(random.Random(seed + 5), scr)
            for _ in range(3):
                x, y = rng.randint(-3, 15), rng.randint(-2, 4)
                w, h = rng.randint(1, 10), rng.randint(0, 4)
                a.shadow(x, y, w, h)
                b.shadow(x, y, w, h)
                self.assertEqual(state(a), state(b), (seed, style, x, y, w, h))
                self.assertTrue(wide_pairs_intact(a))


if __name__ == "__main__":
    unittest.main()
