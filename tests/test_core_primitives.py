"""Rust port group F: the compiled cell writers (``write_cells``,
``text_row``, ``fill_rows``, ``cells_row``) against the Python primitives.

Two screens get the same random sequence of drawing calls, one with
``use_core`` off; after every call the four buffer lists and the dirty mask
must be equal (``==``, cell by cell). Covers wide glyphs cut by edges and by
later writes, marks, control characters, clip rects, frame mode, value
sequences (lists and tuples) and odd values the kernels decline.
Skipped when the extension is not built.
"""
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from console_ui import screen as S  # noqa: E402
from console_ui.screen import Screen  # noqa: E402

try:
    import console_ui_core as core
except ImportError:
    core = None

GLYPHS = (list("ab xyz.-") + ["漢", "가", "é", "́", "❤️",
          "\U0001f1ed\U0001f1fa", "\t", "\x1b", "\x85", "─", "é", ""])
COLOURS = ["text", "accent", "winBg", "#123456", None]


def rand_text(rng):
    return "".join(rng.choice(GLYPHS) for _ in range(rng.randint(0, 12)))


def rand_val(rng, n, colour=True):
    r = rng.random()
    if r < 0.6:
        return rng.choice(COLOURS) if colour else rng.choice((0, 1, 2, 8, 17))
    seq = [rng.choice(COLOURS[:-1]) if colour else rng.choice((0, 1, 4)) for _ in range(n)]
    return tuple(seq) if r < 0.8 else seq


def op(rng, scr_list, cols, rows):
    k = rng.random()
    x, y = rng.randint(-3, cols + 1), rng.randint(-1, rows)
    if k < 0.3:
        s = rand_text(rng)
        clip = rng.choice((None, None, rng.randint(0, 8)))
        args = (x, y, s, rng.choice(COLOURS), rng.choice(COLOURS), rng.choice((0, 1, 2)))
        return lambda scr: scr.text(*args, clip=clip, ellipsis=rng.random() < 0.5)
    if k < 0.5:
        args = (x, y, rng.randint(-1, cols), rng.randint(-1, 4), rng.choice(GLYPHS[:-1] or [" "]),
                rng.choice(COLOURS), rng.choice(COLOURS), rng.choice((0, 2)))
        return lambda scr: scr.fill(*args)
    if k < 0.75:
        if rng.random() < 0.5:
            chars = rand_text(rng)
            n = len(S.cells_py(S.clean(chars)))
        else:
            chars = [rng.choice(GLYPHS) for _ in range(rng.randint(0, 10))]
            if rng.random() < 0.3:
                chars = tuple(chars)
            n = len(chars)
        args = (x, y, chars, rand_val(rng, n), rand_val(rng, n), rand_val(rng, n, False))

        def f(scr):
            try:
                scr.cells(*args)
            except ValueError:
                pass
        return f
    if k < 0.85:
        args = (x, y, rng.randint(0, rows + 1), rng.choice(GLYPHS[:-1]), rng.choice(COLOURS))
        return lambda scr: scr.vline(*args)
    if k < 0.95:
        args = (x, y, rng.choice(GLYPHS[:-1]), rng.choice(COLOURS), rng.choice(COLOURS))
        return lambda scr: scr.put(*args) if hasattr(scr, "put") else None
    args = (x, y, rng.randint(2, 10), rng.randint(2, 5))
    return lambda scr: scr.box(*args, join=rng.random() < 0.5)


@unittest.skipIf(core is None, "console_ui_core is not built")
class TestPrimitives(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.set_char_props(S._char_props)
        cls._saved = S._core
        S._core = core

    @classmethod
    def tearDownClass(cls):
        S._core = cls._saved

    def same(self, a, b, msg):
        self.assertEqual(a.ch, b.ch, msg)
        self.assertEqual(a.fg, b.fg, msg)
        self.assertEqual(a.bg, b.bg, msg)
        self.assertEqual(a.at, b.at, msg)
        self.assertEqual(bytes(a._dirty), bytes(b._dirty), msg)

    def test_random_ops(self):
        rng = random.Random(21)
        for case in range(600):
            cols, rows = rng.randint(1, 16), rng.randint(1, 5)
            a, b = Screen(cols, rows), Screen(cols, rows)
            a.use_core = False
            blind = rng.random() < 0.15
            for scr in (a, b):
                scr._blind = blind
            clip = None
            if rng.random() < 0.3:
                clip = (rng.randint(0, cols - 1), rng.randint(0, rows - 1),
                        rng.randint(1, cols), rng.randint(1, rows))
            for step in range(20):
                state = rng.getstate()
                fa = op(rng, None, cols, rows)
                rng.setstate(state)
                fb = op(rng, None, cols, rows)
                sa, sb = random.Random(step), random.Random(step)
                rng_a = rng.getstate()
                if clip:
                    with a.clip(*clip):
                        rng.seed(case * 100 + step)
                        fa(a)
                    with b.clip(*clip):
                        rng.seed(case * 100 + step)
                        fb(b)
                else:
                    rng.seed(case * 100 + step)
                    fa(a)
                    rng.seed(case * 100 + step)
                    fb(b)
                rng.setstate(rng_a)
                rng.random()
                del sa, sb
                self.same(a, b, (case, step, blind, clip))
                if rng.random() < 0.2:
                    a._dirty = bytearray(cols * rows)
                    b._dirty = bytearray(cols * rows)


if __name__ == "__main__":
    unittest.main()
