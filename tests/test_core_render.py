"""Rust port phases B and G: the compiled cluster functions and lean
emitter against the Python reference, whatever ``CONUI_CORE`` says.

Width: ``segments``/``cells``/``_str_info`` of random strings drawn from
the code points that take every branch of the cluster rules (ASCII, CJK,
marks, ZWJ, selectors, skin tones, flags, emoji bases), plus every code
point below U+30000 on its own.

Render: two identical screens, one painted by ``Screen._render_lean`` and
one by ``console_ui_core.render_lean_py``, over random buffers, random
dirty masks, both wires' feature switches, REP, a mask, pictures in the
way and repeated frames. The bytes and the cursor must be the same.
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

ALPHABET = (
    list("abcxyz ABC  ..--||#") + [" "] * 12
    + ["漢", "字", "가", "Ａ"]                  # wide
    + ["́", "̈", "⃝"]                            # marks
    + ["‍", "️", "︎"]                            # ZWJ, VS16, VS15
    + ["\U0001f3fb", "\U0001f3fd"]                              # skin tones
    + ["\U0001f1ed", "\U0001f1fa", "\U0001f1e9"]                # regional
    + ["❤", "☀", "\U0001f600", "\U0001f468", "\U0001f469", "⭐"]
    + ["é", "─", "█", " ", "ก"]
)

PAL = {"winBg": "#000000", "text": "#cccccc", "accent": "#ff8800",
       "border": "#444444", "sel": "#224488", "same": "#cccccc"}
ROLES = list(PAL) + ["#123456", "#ffffff", "nosuchrole", "~winBg", "~accent",
                     "#abc", "#12", "# 1 2 3", "~#808080", "~nosuch"]


def rand_str(rng, n):
    return "".join(rng.choice(ALPHABET) for _ in range(n))


@unittest.skipIf(core is None, "console_ui_core is not built")
class TestWidth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.set_char_props(S._char_props)

    def test_every_code_point_alone(self):
        for o in range(0x30000):
            if 0xD800 <= o <= 0xDFFF:
                continue
            c = chr(o)
            self.assertEqual(core.segments(c), S.segments_py(c), hex(o))

    def test_random_strings(self):
        rng = random.Random(7)
        for _ in range(20000):
            s = rand_str(rng, rng.randint(0, 14))
            self.assertEqual(core.segments(s), S.segments_py(s), ascii(s))
            self.assertEqual(core.cells(s), S.cells_py(s), ascii(s))
            w = n = 0
            narrow = True
            for t, cw in S.segments_py(s):
                w += cw
                narrow = narrow and cw == 1 and len(t) == 1
            if s.isascii():
                self.assertEqual(core.str_info(s), (len(s), True))
            else:
                self.assertEqual(core.str_info(s), (w, narrow), ascii(s))


def _fill(rng, scr):
    n = scr.cols * scr.rows
    kind = rng.random()
    for i in range(n):
        if kind < 0.3:
            g = rng.choice("ab  ")
        elif kind < 0.6:
            g = rng.choice(ALPHABET[:31])
        else:
            g = rng.choice(ALPHABET)
        scr.ch[i] = g
        scr.fg[i] = rng.choice(ROLES[:3]) if rng.random() < 0.8 else rng.choice(ROLES)
        scr.bg[i] = "winBg" if rng.random() < 0.7 else rng.choice(ROLES)
        scr.at[i] = 0 if rng.random() < 0.7 else rng.choice((
            1, 2, 8, 16, 17, 64, 74, 3, 4, 32, S.EDGE_TOP, S.EDGE_BOTTOM,
            S.EDGE_LEFT | 1, S.EDGE_RIGHT, S.EDGE_TOP | S.EDGE_BOTTOM | 2))
    # some wide glyph placeholders, as the primitives leave them
    for i in range(0, n - 1, rng.randint(3, 9)):
        if rng.random() < 0.3:
            scr.ch[i] = "漢"
            scr.ch[i + 1] = ""
    # long blank runs for erase / REP
    if rng.random() < 0.5:
        y = rng.randrange(scr.rows)
        a = rng.randrange(scr.cols)
        for x in range(a, scr.cols):
            scr.ch[y * scr.cols + x] = " " if rng.random() < 0.9 else "="


def _dirty(rng, scr):
    n = scr.cols * scr.rows
    d = bytearray(n)
    p = rng.random()
    for i in range(n):
        if rng.random() < p:
            d[i] = 1
    return d


@unittest.skipIf(core is None, "console_ui_core is not built")
class TestRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core.set_char_props(S._char_props)
        cls._saved = S._core
        S._core = core

    @classmethod
    def tearDownClass(cls):
        S._core = cls._saved

    def _pair(self, rng, cols, rows):
        a, b = Screen(cols, rows), Screen(cols, rows)
        # Compare ANSI streams without allocating terminal-specific image IDs.
        a.edge_protocol = b.edge_protocol = "ansi"
        a.use_core = False
        b.use_core = True
        flags = {k: rng.random() < 0.75 for k in
                 ("use_erase", "short_moves", "carry_sgr", "sync_output")}
        flags["use_rep"] = rng.random() < 0.3
        flags["color_mode"] = rng.choice(("truecolor", "truecolor", "256", "16"))
        for scr in (a, b):
            for k, v in flags.items():
                setattr(scr, k, v)
        return a, b, flags

    def test_random_frames(self):
        rng = random.Random(11)
        for case in range(1500):
            cols, rows = rng.randint(1, 30), rng.randint(1, 6)
            a, b, flags = self._pair(rng, cols, rows)
            for frame in range(3):
                state = rng.getstate()
                _fill(rng, a)
                rng.setstate(state)
                _fill(rng, b)
                d = _dirty(rng, a)
                a._dirty = bytearray(d)
                b._dirty = bytearray(d)
                if frame == 0 or rng.random() < 0.2:
                    full = rng.random() < 0.5
                else:
                    full = False
                if rng.random() < 0.3:
                    cur = (rng.randrange(cols), rng.randrange(rows))
                    a.cursor = b.cursor = cur
                ra = a.render(PAL, full=full)
                rb = b.render(PAL, full=full)
                self.assertEqual(a.edge_cells(), b.edge_cells())
                self.assertEqual(ra, rb, (case, frame, flags))
                self.assertEqual(a._cursor_at, b._cursor_at)

    def test_masks(self):
        rng = random.Random(5)
        for case in range(400):
            cols, rows = rng.randint(1, 24), rng.randint(1, 5)
            a, b, flags = self._pair(rng, cols, rows)
            state = rng.getstate()
            _fill(rng, a)
            rng.setstate(state)
            _fill(rng, b)
            m = _dirty(rng, a)
            self.assertEqual(a.render(PAL, mask=bytearray(m)),
                             b.render(PAL, mask=bytearray(m)), (case, flags))

    def test_palettes_change_between_frames(self):
        class Fade:
            def __init__(self, base, k):
                self.base, self.k = base, k

            def get(self, role, default=None):
                v = self.base.get(role, default)
                return v

        rng = random.Random(3)
        for case in range(200):
            a, b, flags = self._pair(rng, rng.randint(1, 20), rng.randint(1, 4))
            pal = dict(PAL)
            for frame in range(4):
                state = rng.getstate()
                _fill(rng, a)
                rng.setstate(state)
                _fill(rng, b)
                choice = rng.random()
                if choice < 0.3:
                    pal["accent"] = "#%06x" % rng.randrange(1 << 24)   # same dict, new content
                    p = pal
                elif choice < 0.5:
                    p = Fade(pal, frame)
                elif choice < 0.6:
                    m = rng.choice(("truecolor", "256", "16"))
                    a.color_mode = b.color_mode = m
                    p = pal
                else:
                    p = pal
                self.assertEqual(a.render(p, full=True), b.render(p, full=True),
                                 (case, frame, flags))

    def test_declines_odd_values(self):
        a, b = Screen(8, 2), Screen(8, 2)
        a.use_core = False
        for scr in (a, b):
            scr.at[3] = True                # a bool is not an exact int
            scr.ch[5] = "x"
        self.assertEqual(a.render(PAL, full=True), b.render(PAL, full=True))

    def test_nothing_dirty(self):
        a, b = Screen(8, 2), Screen(8, 2)
        a.use_core = False
        a.render(PAL)
        b.render(PAL)
        self.assertEqual(a.render(PAL), b.render(PAL))
        self.assertEqual(b.render(PAL), "")


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(core is None, "console_ui_core is not built")
class TestRenderLeanDirect(unittest.TestCase):
    """G4: ``_render_lean`` and the kernel called directly, with the
    arguments render() cannot reach on its own in a unit test: a mask of
    cells under pictures (``pics``), ``through`` off, larger screens and
    long runs."""

    @classmethod
    def setUpClass(cls):
        core.set_char_props(S._char_props)

    def test_pics_and_through(self):
        rng = random.Random(17)
        for case in range(800):
            cols, rows = rng.randint(1, 120), rng.randint(1, 8)
            scr = Screen(cols, rows)
            for k in ("use_erase", "short_moves", "carry_sgr", "use_rep"):
                setattr(scr, k, rng.random() < 0.7)
            _fill(rng, scr)
            dirty = _dirty(rng, scr)
            pics = None
            if rng.random() < 0.6:
                pics = bytearray(cols * rows)
                a = rng.randrange(cols * rows)
                for i in range(a, min(cols * rows, a + rng.randint(1, 40))):
                    pics[i] = 1
            through = rng.random() < 0.7
            every = rng.random() < 0.2
            # the closures render() would pass
            def fgp(role, back=False):
                rgb = S.resolve_color(PAL, role)
                return ("48;2;%d;%d;%d" if back else "38;2;%d;%d;%d") % rgb
            fc, bc = {}, {}
            def sgr(fg, bg, at):
                s = "\x1b[0;" + fgp(fg) + ";" + fgp(bg, True) + "m"
                for flag, code in S._ATTR_SGR:
                    if at & flag:
                        s += code
                return s

            def sgr_fg(fg):
                return "\x1b[" + fgp(fg) + "m"

            def sgr_bg(bg):
                return "\x1b[" + fgp(bg, True) + "m"

            def sgr_fgbg(fg, bg):
                return "\x1b[" + fgp(fg) + ";" + fgp(bg, True) + "m"
            out = []
            last = scr._render_lean(out, every, dirty, sgr, sgr_fg, sgr_bg, sgr_fgbg,
                                    through, pics)
            cc = core.Colours("truecolor", S.SHADOW_KEEP, 16384)
            r = core.render_lean_py(scr.ch, scr.fg, scr.bg, scr.at, dirty, cols, rows,
                                    every, through, pics, scr.use_rep, scr.carry_sgr,
                                    scr.short_moves, scr.use_erase, fc, bc,
                                    fgp, lambda role: fgp(role, True), cc, PAL)
            self.assertIsNotNone(r, case)
            self.assertEqual(r[0], "".join(out), case)
            self.assertEqual(r[1], last, case)
