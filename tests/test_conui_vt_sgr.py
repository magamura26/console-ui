"""
SGR, the style table, the modes and ``Vt.row`` (console_ui/vt.py, conmux
plan U3.3).

A style is ``(fg, bg, attrs, underline colour, link)`` with the colours as
the program gave them (default, palette index, RGB), interned once per pane
as a 32-bit id. SGR torture streams are checked against a second, plain
interpreter of the parameters written here; the table is compacted when
styles are no longer in use (200 000 truecolour styles and back under
16 384).
"""
import os
import random
import sys
import tracemalloc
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

from console_ui import screen as scr  # noqa: E402
from console_ui import vt as vtmod  # noqa: E402
from console_ui.vt import (Vt, COLOR_INDEX as IDX, COLOR_RGB as RGB, BOLD,  # noqa: E402
                           UNDERLINE, ITALIC, REVERSE, DIM, BLINK, STRIKE,
                           HIDDEN, UNDERLINE2, UNDERCURL, OVERLINE)


def python_paths(fn):
    """The test watches the Python emulator's own methods, caches or object
    identities (which path took a run, that glyph strings are shared, the
    size of its lists): it runs on ``console_ui.vt.PyVt`` whatever backend
    ``Vt`` is. What the Rust emulator does with the same input is compared
    with the Python one in tests/test_core_vt_parity.py."""
    def run(self):
        from console_ui.vt import PyVt
        g = fn.__globals__
        old = g["Vt"]
        g["Vt"] = PyVt
        try:
            return fn(self)
        finally:
            g["Vt"] = old
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def pen(v):
    return v.styles[v._sid]


def pen_after(seq, start=b""):
    v = Vt(20, 3)
    v.feed(start)
    v.feed(seq)
    return pen(v)


def cell_styles(v):
    return [[v.styles[i] for i in r[1][:v.cols]] for r in v._rows]


class TestConstants(unittest.TestCase):
    def test_attribute_bits_are_those_of_screen(self):
        self.assertEqual((BOLD, UNDERLINE, ITALIC, REVERSE, DIM, BLINK, STRIKE),
                         (scr.BOLD, scr.UNDERLINE, scr.ITALIC, scr.REVERSE,
                          scr.DIM, scr.BLINK, scr.STRIKE))
        self.assertEqual((HIDDEN, UNDERLINE2, UNDERCURL, OVERLINE),
                         (0x80, 0x100, 0x200, 0x400))

    def test_colour_tags_and_default_style(self):
        self.assertEqual((vtmod.COLOR_DEFAULT, IDX, RGB), (0, 0x01000000, 0x02000000))
        self.assertEqual((vtmod.COLOR_TAG, vtmod.SCREEN_ATTRS), (0xFF000000, 0x7F))
        self.assertEqual((vtmod.MAX_COLS, vtmod.MAX_ROWS, vtmod.MAX_CELLS, vtmod.MAX_STYLES,
                          vtmod.MAX_LINKS, vtmod.MAX_URL, vtmod.MAX_CLUSTER),
                         (4096, 4096, 1 << 20, 1 << 20, 1 << 16, 8192, 32))
        self.assertEqual(vtmod.DEFAULT_STYLE, (0, 0, 0, 0, 0))
        v = Vt(4, 2)
        self.assertEqual(v.styles, [(0, 0, 0, 0, 0)])
        self.assertEqual(vtmod.array(vtmod.TC).itemsize, 4)


class TestSgr(unittest.TestCase):
    def test_attributes_on_and_off(self):
        for on, off, bit in ((1, 22, BOLD), (2, 22, DIM), (3, 23, ITALIC),
                             (4, 24, UNDERLINE), (5, 25, BLINK), (6, 25, BLINK),
                             (7, 27, REVERSE), (8, 28, HIDDEN), (9, 29, STRIKE),
                             (53, 55, OVERLINE)):
            self.assertEqual(pen_after(b"\x1b[%dm" % on), (0, 0, bit, 0, 0), on)
            self.assertEqual(pen_after(b"\x1b[%d;%dm" % (on, off)), (0, 0, 0, 0, 0), on)
            self.assertEqual(pen_after(b"\x1b[1;2;3;4;5;7;8;9;53m\x1b[%dm" % off)[2]
                             & bit, 0, off)

    def test_22_clears_bold_and_dim(self):
        self.assertEqual(pen_after(b"\x1b[1;2;3;22m"), (0, 0, ITALIC, 0, 0))

    def test_underline_styles(self):
        self.assertEqual(pen_after(b"\x1b[21m")[2], UNDERLINE | UNDERLINE2)
        self.assertEqual(pen_after(b"\x1b[4:2m")[2], UNDERLINE | UNDERLINE2)
        self.assertEqual(pen_after(b"\x1b[4:3m")[2], UNDERLINE | UNDERCURL)
        self.assertEqual(pen_after(b"\x1b[4:1m")[2], UNDERLINE)
        self.assertEqual(pen_after(b"\x1b[4:4m")[2], UNDERLINE)
        self.assertEqual(pen_after(b"\x1b[4:5m")[2], UNDERLINE)
        self.assertEqual(pen_after(b"\x1b[4:3m\x1b[4:0m")[2], 0)
        self.assertEqual(pen_after(b"\x1b[4:3m\x1b[4m")[2], UNDERLINE)
        self.assertEqual(pen_after(b"\x1b[21m\x1b[24m")[2], 0)
        self.assertEqual(pen_after(b"\x1b[4:3m\x1b[21m")[2], UNDERLINE | UNDERLINE2)

    def test_the_16_colours_stay_indices(self):
        for i in range(8):
            self.assertEqual(pen_after(b"\x1b[%dm" % (30 + i)), (IDX | i, 0, 0, 0, 0))
            self.assertEqual(pen_after(b"\x1b[%dm" % (40 + i)), (0, IDX | i, 0, 0, 0))
            self.assertEqual(pen_after(b"\x1b[%dm" % (90 + i)), (IDX | 8 + i, 0, 0, 0, 0))
            self.assertEqual(pen_after(b"\x1b[%dm" % (100 + i)), (0, IDX | 8 + i, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[31;42m\x1b[39m"), (0, IDX | 2, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[31;42m\x1b[49m"), (IDX | 1, 0, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[30m")[0], IDX)        # black is not default
        self.assertNotEqual(pen_after(b"\x1b[30m")[0], 0)

    def test_256_and_truecolour(self):
        self.assertEqual(pen_after(b"\x1b[38;5;200m"), (IDX | 200, 0, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[48;5;17m"), (0, IDX | 17, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[38;2;1;2;3m"), (RGB | 0x010203, 0, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[48;2;255;128;0m"), (0, RGB | 0xff8000, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[38;2;0;0;0m")[0], RGB)    # black, not default
        self.assertEqual(pen_after(b"\x1b[38;5;999m")[0], IDX | 255)
        self.assertEqual(pen_after(b"\x1b[38;2;999;0;300m")[0], RGB | 0xff00ff)

    def test_colon_forms(self):
        self.assertEqual(pen_after(b"\x1b[38:5:200m")[0], IDX | 200)
        self.assertEqual(pen_after(b"\x1b[38:2::1:2:3m")[0], RGB | 0x010203)
        self.assertEqual(pen_after(b"\x1b[38:2:1:2:3m")[0], RGB | 0x010203)
        self.assertEqual(pen_after(b"\x1b[48:2:7:1:2:3m")[1], RGB | 0x010203)
        self.assertEqual(pen_after(b"\x1b[1;38:5:9;4m"), (IDX | 9, 0, BOLD | UNDERLINE, 0, 0))

    def test_underline_colour(self):
        self.assertEqual(pen_after(b"\x1b[58;5;9m"), (0, 0, 0, IDX | 9, 0))
        self.assertEqual(pen_after(b"\x1b[58:2::1:2:3m"), (0, 0, 0, RGB | 0x010203, 0))
        self.assertEqual(pen_after(b"\x1b[58;2;1;2;3m\x1b[59m"), (0, 0, 0, 0, 0))

    def test_parameters_after_an_extended_colour_still_count(self):
        self.assertEqual(pen_after(b"\x1b[38;5;1;1m"), (IDX | 1, 0, BOLD, 0, 0))
        self.assertEqual(pen_after(b"\x1b[38;2;1;2;3;48;5;4;3m"),
                         (RGB | 0x010203, IDX | 4, ITALIC, 0, 0))

    def test_incomplete_extended_colour_changes_nothing(self):
        for seq in (b"\x1b[38m", b"\x1b[38;5m", b"\x1b[38;2;1;2m", b"\x1b[38;9;1m",
                    b"\x1b[38:5m", b"\x1b[38:2:1m", b"\x1b[48;2m"):
            self.assertEqual(pen_after(seq, b"\x1b[31m")[:2], (IDX | 1, 0), seq)

    def test_reset(self):
        for seq in (b"\x1b[m", b"\x1b[0m", b"\x1b[;m", b"\x1b[1;0m"):
            self.assertEqual(pen_after(seq, b"\x1b[1;31;42;58;5;3m"), (0, 0, 0, 0, 0))
        self.assertEqual(pen_after(b"\x1b[0;1m", b"\x1b[31m"), (0, 0, BOLD, 0, 0))

    def test_unknown_parameters_are_skipped(self):
        self.assertEqual(pen_after(b"\x1b[10;11;26;50;73;99;1m"), (0, 0, BOLD, 0, 0))

    def test_xtmodkeys_is_not_sgr(self):
        v = Vt(20, 3)
        v.feed(b"\x1b[31m\x1b[>4;2m\x1b[>4m\x1b[?4m")
        self.assertEqual(pen(v), (IDX | 1, 0, 0, 0, 0))
        self.assertEqual(v.unknown, 0)

    def test_the_same_parameters_from_different_pens(self):
        v = Vt(20, 3)
        v.feed(b"\x1b[31m\x1b[1mA\x1b[0m\x1b[32m\x1b[1mB\x1b[0m\x1b[1mC")
        got = cell_styles(v)[0][:3]
        self.assertEqual(got, [(IDX | 1, 0, BOLD, 0, 0), (IDX | 2, 0, BOLD, 0, 0),
                               (0, 0, BOLD, 0, 0)])

    def test_text_takes_the_pen(self):
        v = Vt(8, 2)
        v.feed(b"a\x1b[1;31mbc\x1b[0;44md\x1b[me")
        st = v._rows[0][1]
        self.assertEqual([v.styles[i] for i in st[:6]],
                         [(0, 0, 0, 0, 0), (IDX | 1, 0, BOLD, 0, 0), (IDX | 1, 0, BOLD, 0, 0),
                          (0, IDX | 4, 0, 0, 0), (0, 0, 0, 0, 0), (0, 0, 0, 0, 0)])
        self.assertEqual(st[1], st[2])
        self.assertEqual(len(set(v.styles)), len(v.styles))

    def test_wide_and_combined_cells_take_the_pen(self):
        v = Vt(8, 2)
        v.feed("\x1b[35m漢é".encode())
        self.assertEqual(cell_styles(v)[0][:4], [(IDX | 5, 0, 0, 0, 0)] * 3 + [(0, 0, 0, 0, 0)])

    def test_sgr_split_across_chunks(self):
        seq = b"\x1b[1;38;2;10;20;30;48:5:99;4:3m"
        want = pen_after(seq)
        self.assertEqual(want, (RGB | 0x0a141e, IDX | 99, BOLD | UNDERLINE | UNDERCURL, 0, 0))
        for cut in range(1, len(seq)):
            v = Vt(20, 3)
            v.feed(seq[:cut])
            v.feed(seq[cut:])
            self.assertEqual(pen(v), want, cut)


# ---- a second interpreter of SGR, as plain as possible -------------------------
def ref_sgr(style, text):
    fg, bg, at, ul, link = style
    groups = [[int(x) if x else 0 for x in part.split(":")] for part in text.split(";")]
    i = 0
    while i < len(groups):
        g = groups[i]
        c = g[0]
        i += 1
        simple = {1: BOLD, 2: DIM, 3: ITALIC, 5: BLINK, 6: BLINK, 7: REVERSE,
                  8: HIDDEN, 9: STRIKE, 53: OVERLINE}
        clear = {22: BOLD | DIM, 23: ITALIC, 24: UNDERLINE | UNDERLINE2 | UNDERCURL,
                 25: BLINK, 27: REVERSE, 28: HIDDEN, 29: STRIKE, 55: OVERLINE}
        if c == 0:
            fg = bg = at = ul = 0
        elif c in simple:
            at |= simple[c]
        elif c in clear:
            at &= ~clear[c]
        elif c == 4 or c == 21:
            at &= ~(UNDERLINE | UNDERLINE2 | UNDERCURL)
            kind = 2 if c == 21 else (g[1] if len(g) > 1 else 1)
            if kind:
                at |= UNDERLINE | {2: UNDERLINE2, 3: UNDERCURL}.get(kind, 0)
        elif c in (38, 48, 58):
            col = None
            if len(g) > 1:
                if g[1] == 5 and len(g) > 2:
                    col = IDX | min(g[2], 255)
                elif g[1] == 2 and len(g) >= 5:
                    rgb = g[-3:] if len(g) <= 6 else g[3:6]
                    col = RGB | min(rgb[0], 255) << 16 | min(rgb[1], 255) << 8 | min(rgb[2], 255)
            elif i < len(groups):
                if groups[i][0] == 5:
                    if i + 1 < len(groups):
                        col = IDX | min(groups[i + 1][0], 255)
                    i += 2
                elif groups[i][0] == 2:
                    if i + 3 < len(groups):
                        r, gg, b = (min(groups[i + k][0], 255) for k in (1, 2, 3))
                        col = RGB | r << 16 | gg << 8 | b
                    i += 4
                else:
                    i += 1
            if col is not None:
                if c == 38:
                    fg = col
                elif c == 48:
                    bg = col
                else:
                    ul = col
        elif 30 <= c <= 37:
            fg = IDX | c - 30
        elif 40 <= c <= 47:
            bg = IDX | c - 40
        elif 90 <= c <= 97:
            fg = IDX | c - 82
        elif 100 <= c <= 107:
            bg = IDX | c - 92
        elif c == 39:
            fg = 0
        elif c == 49:
            bg = 0
        elif c == 59:
            ul = 0
    return (fg, bg, at, ul, link)


CODES = ([0, 0, 1, 2, 3, 4, 5, 7, 8, 9, 21, 22, 23, 24, 25, 27, 28, 29, 39, 49, 53, 55, 59]
         + list(range(30, 38)) + list(range(40, 48)) + list(range(90, 98))
         + list(range(100, 108)) + [10, 26, 51, 99])


def random_sgr(rng):
    parts = []
    for _ in range(rng.randrange(0, 5)):
        k = rng.random()
        if k < 0.55:
            parts.append(str(rng.choice(CODES)))
        elif k < 0.60:
            parts.append("")
        elif k < 0.70:
            parts.append("%d;5;%d" % (rng.choice((38, 48, 58)), rng.randrange(300)))
        elif k < 0.80:
            parts.append("%d;2;%d;%d;%d" % (rng.choice((38, 48, 58)), rng.randrange(256),
                                           rng.randrange(256), rng.randrange(256)))
        elif k < 0.86:
            parts.append("%d:5:%d" % (rng.choice((38, 48, 58)), rng.randrange(256)))
        elif k < 0.92:
            parts.append("%d:2::%d:%d:%d" % (rng.choice((38, 48, 58)), rng.randrange(256),
                                             rng.randrange(256), rng.randrange(256)))
        elif k < 0.96:
            parts.append("4:%d" % rng.randrange(6))
        else:
            parts.append(rng.choice(("38", "38;5", "48;2;1", "38:2:1", "38;7;1")))
    return ";".join(parts)


class TestSgrTorture(unittest.TestCase):
    def torture(self, seed, cols=24, rows=6, steps=400):
        """A stream of random SGR and text; the cells the reference expects."""
        rng = random.Random(seed)
        style = (0, 0, 0, 0, 0)
        out = []
        want = {}
        x = y = 0
        for _ in range(steps):
            p = random_sgr(rng)
            out.append("\x1b[%sm" % p)
            style = ref_sgr(style, p)
            if rng.random() < 0.15:
                x, y = rng.randrange(cols), rng.randrange(rows)
                out.append("\x1b[%d;%dH" % (y + 1, x + 1))
            text = "".join(rng.choice("abcdefgh ") for _ in range(rng.randrange(0, 4)))
            text = text[:cols - x]
            out.append(text)
            for c in text:
                want[(x, y)] = (c, style)
                x += 1
            if x >= cols:
                x = cols - 1
                out.append("\r")
                x = 0
        return "".join(out).encode(), want

    def check(self, v, want):
        for (x, y), (c, style) in want.items():
            row = v._rows[y]
            self.assertEqual((row[0][x], v.styles[row[1][x]]), (c, style), (x, y))
        for y, row in enumerate(v._rows):
            for x in range(v.cols):
                if (x, y) not in want:
                    self.assertEqual((row[0][x], row[1][x]), (" ", 0))

    def test_against_the_reference(self):
        for seed in range(40):
            stream, want = self.torture(seed)
            v = Vt(24, 6)
            v.feed(stream)
            self.check(v, want)
            self.assertEqual(v.unknown, 0)

    def test_in_chunks(self):
        rng = random.Random(1)
        for seed in range(40, 60):
            stream, want = self.torture(seed)
            v = Vt(24, 6)
            i = 0
            while i < len(stream):
                k = rng.choice((1, 2, 3, 7, 30, 200))
                v.feed(stream[i:i + k])
                i += k
            self.check(v, want)

    def test_byte_by_byte(self):
        stream, want = self.torture(77, steps=150)
        v = Vt(24, 6)
        for i in range(len(stream)):
            v.feed(stream[i:i + 1])
        self.check(v, want)


class TestStyleTable(unittest.TestCase):
    def test_ids_are_dense_and_append_only(self):
        v = Vt(20, 3)
        v.feed(b"\x1b[31ma\x1b[32mb\x1b[31mc\x1b[0md")
        self.assertEqual(v.styles, [(0, 0, 0, 0, 0), (IDX | 1, 0, 0, 0, 0), (IDX | 2, 0, 0, 0, 0)])
        self.assertEqual(v._rows[0][1][:4].tolist(), [1, 2, 1, 0])
        self.assertEqual(v.styles_since(1), v.styles[1:])
        self.assertEqual(v.styles_since(3), [])

    def test_200000_truecolour_styles_and_back(self):
        v = Vt(100, 10, history_limit=300)
        epoch = v.epoch
        n = 0
        peak = 0
        for block in range(200):
            out = []
            for _ in range(1000):
                out.append("\x1b[38;2;%d;%d;%dmX" % (n >> 16 & 255, n >> 8 & 255, n & 255))
                n += 1
            v.feed("".join(out).encode())
            peak = max(peak, len(v.styles))
        self.assertEqual(n, 200000)
        self.assertGreater(peak, vtmod.STYLE_LIMIT)
        # the styles still in the warm tier and on the screen are in use
        self.assertLess(len(v.styles), 2 * 100 * (300 + 10) + 2 * vtmod.STYLE_LIMIT)
        shown = cell_styles(v)
        last = v.styles[v._sid]
        self.assertEqual(last, (RGB | 199999, 0, 0, 0, 0))
        v.feed(b"\x1b[0m" + b"plain\r\n" * 2000)
        self.assertLess(len(v.styles), vtmod.STYLE_LIMIT)
        self.assertGreater(v.epoch, epoch)
        self.assertEqual(v.styles[0], (0, 0, 0, 0, 0))
        self.assertEqual(len(set(v.styles)), len(v.styles))
        del shown
        v.feed(b"\x1b[38;2;1;2;3mZ")
        self.assertEqual(v.styles[v._rows[v.cy][1][0]], (RGB | 0x010203, 0, 0, 0, 0))

    def test_compaction_keeps_what_is_shown(self):
        v = Vt(30, 4, history_limit=50)
        v.feed(b"\x1b[4;35mhist\x1b[0m\r\n\r\n\r\n\r\n\x1b[H\x1b[41mkeep\x1b7\x1b[0m\r\n")

        def shown():
            return cell_styles(v), [[v.styles[i] for i in r[1]] for r in v.history_rows()]

        before = shown()
        self.assertEqual(before[1][0][:5], [(IDX | 5, 0, UNDERLINE, 0, 0)] * 4 + [(0, 0, 0, 0, 0)])
        epoch = v.epoch
        peak = 0
        for n in range(vtmod.STYLE_LIMIT + 500):
            v.feed(b"\x1b[38;5;%d;48;2;%d;%d;7m" % (n % 256, n >> 8, n & 255))
            peak = max(peak, len(v.styles))
        self.assertGreaterEqual(peak, vtmod.STYLE_LIMIT)
        self.assertLess(len(v.styles), 600)         # compacted on the way
        self.assertEqual(v.epoch, epoch + 1)
        self.assertEqual(shown(), before)
        v.feed(b"\x1b[0;1;32m")
        self.assertEqual(pen(v), (IDX | 2, 0, BOLD, 0, 0))
        v.feed(b"\x1b8Q")                            # the saved pen was renumbered
        self.assertEqual(v.styles[v._rows[0][1][4]], (0, IDX | 1, 0, 0, 0))
        v.feed(b"\x1b[0;1;32mx\x1b[0m\x1b[41my")      # the SGR cache was dropped
        self.assertEqual(pen(v), (0, IDX | 1, 0, 0, 0))
        self.assertEqual(len(set(v.styles)), len(v.styles))

    def test_no_compaction_while_the_styles_are_in_use(self):
        v = Vt(200, 100, history_limit=0)
        out = []
        for n in range(200 * 100):
            out.append("\x1b[38;2;0;%d;%dmX" % (n >> 8, n & 255))
        v.feed("".join(out).encode())
        epoch = v.epoch
        v.feed(b"\x1b[H")
        self.assertGreaterEqual(len(v.styles), 200 * 100)
        self.assertEqual(v.epoch, epoch)

    @python_paths
    def test_the_table_never_passes_the_codec_limit(self):
        v = Vt(20, 3)
        v.feed(b"\x1b[31mA")
        v.styles.extend([(0, 0, 0, 0, 0)] * (vtmod.MAX_STYLES - len(v.styles)))
        v._compact_at = 1 << 30
        v.feed(b"\x1b[38;2;9;9;9mB\x1b[31mC")
        # B kept its text and lost its colour; the feed ended with a compaction
        self.assertEqual(v._rows[0][0][:3], ["A", "B", "C"])
        self.assertEqual(v._rows[0][1][:3].tolist(), [1, 0, 1])
        self.assertEqual(v.styles, [(0, 0, 0, 0, 0), (IDX | 1, 0, 0, 0, 0)])
        v.feed(b"\x1b[38;2;9;9;9mD")
        self.assertEqual(v.styles[v._rows[0][1][3]], (RGB | 0x090909, 0, 0, 0, 0))

    @python_paths
    def test_a_gradient_does_not_build_fill_arrays(self):
        v = Vt(80, 4)
        v.feed("".join("\x1b[48;2;%d;%d;0m " % (i % 256, i >> 8) for i in range(2000)).encode())
        self.assertLess(len(v._fills), 8)


class TestModes(unittest.TestCase):
    def test_names_the_key_encoder_reads(self):
        m = Vt(10, 3).modes
        self.assertEqual((m.decckm, m.keypad, m.bracketed_paste, m.mouse_mode,
                          m.mouse_sgr, m.focus_events, m.kitty_flags),
                         (False, False, False, 0, False, False, 0))

    def test_dec_private_modes(self):
        table = ((1, "decckm"), (5, "reverse_screen"), (6, "origin"), (12, "cursor_blink"),
                 (66, "keypad"), (1004, "focus_events"), (1005, "mouse_utf8"),
                 (1006, "mouse_sgr"), (1007, "alt_scroll"), (1015, "mouse_urxvt"),
                 (2004, "bracketed_paste"), (2026, "sync"))
        for n, name in table:
            v = Vt(10, 3)
            gen = v.gen
            v.feed(b"\x1b[?%dh" % n)
            self.assertIs(getattr(v.modes, name), True, name)
            self.assertEqual(v.gen, gen + 1)
            v.feed(b"\x1b[?%dl" % n)
            self.assertIs(getattr(v.modes, name), False, name)
            self.assertEqual(v.unknown, 0)

    def test_modes_on_by_default(self):
        v = Vt(10, 3)
        self.assertTrue(v.modes.autowrap and v.modes.cursor_visible)
        v.feed(b"\x1b[?7;25l")
        self.assertFalse(v.modes.autowrap or v.modes.cursor_visible)
        self.assertEqual(v.cursor(), (0, 0, False, 0))
        v.feed(b"\x1b[?7h\x1b[?25h")
        self.assertTrue(v.modes.autowrap and v.modes.cursor_visible)

    def test_several_modes_in_one_sequence(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[?1;1000;1006;2004h")
        m = v.modes
        self.assertEqual((m.decckm, m.mouse_mode, m.mouse_sgr, m.bracketed_paste),
                         (True, 1000, True, True))

    def test_mouse_modes(self):
        v = Vt(10, 3)
        for n in (9, 1000, 1002, 1003):
            v.feed(b"\x1b[?%dh" % n)
            self.assertEqual(v.modes.mouse_mode, n)
        v.feed(b"\x1b[?1000l")              # not the one that is on
        self.assertEqual(v.modes.mouse_mode, 1003)
        v.feed(b"\x1b[?1003l")
        self.assertEqual(v.modes.mouse_mode, 0)

    def test_keypad_and_ansi_modes(self):
        v = Vt(10, 3)
        v.feed(b"\x1b=")
        self.assertTrue(v.modes.keypad)
        v.feed(b"\x1b>")
        self.assertFalse(v.modes.keypad)
        v.feed(b"\x1b[4;20h")
        self.assertTrue(v.modes.insert and v.modes.newline)
        v.feed(b"a\nb")
        self.assertEqual(v.text()[1][:1], "b")      # LNM: LF returns the carriage
        v.feed(b"\x1b[4;20l")
        self.assertFalse(v.modes.insert or v.modes.newline)

    def test_cursor_shape(self):
        v = Vt(10, 3)
        for n in (1, 2, 3, 4, 5, 6, 0):
            v.feed(b"\x1b[%d q" % n)
            self.assertEqual(v.cursor()[3], n)
        v.feed(b"\x1b[4 q\x1b[ q")
        self.assertEqual(v.cursor()[3], 0)
        v.feed(b"\x1b[99 q")
        self.assertEqual(v.cursor()[3], 0)
        self.assertEqual(v.unknown, 0)

    def test_kitty_keyboard_flags(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[>1u")
        self.assertEqual(v.modes.kitty_flags, 1)
        v.feed(b"\x1b[>8u")
        self.assertEqual(v.modes.kitty_flags, 8)
        v.feed(b"\x1b[=5u")
        self.assertEqual(v.modes.kitty_flags, 5)
        v.feed(b"\x1b[=2;2u")
        self.assertEqual(v.modes.kitty_flags, 7)
        v.feed(b"\x1b[=1;3u")
        self.assertEqual(v.modes.kitty_flags, 6)
        v.feed(b"\x1b[<u")
        self.assertEqual(v.modes.kitty_flags, 1)
        v.feed(b"\x1b[<9u")
        self.assertEqual(v.modes.kitty_flags, 0)
        v.feed(b"\x1b[=3u")
        self.assertEqual(v.modes.kitty_flags, 3)

    def test_kitty_flags_are_per_screen(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[>1u\x1b[?1049h")
        self.assertEqual(v.modes.kitty_flags, 0)
        v.feed(b"\x1b[>8u")
        self.assertEqual(v.modes.kitty_flags, 8)
        v.feed(b"\x1b[?1049l")
        self.assertEqual(v.modes.kitty_flags, 1)

    def test_kitty_stack_is_bounded(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[>3u" * 500)
        self.assertLessEqual(len(v._kitty[0]), 16)

    def test_xtsave_and_xtrestore(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[?1h\x1b[?1;2004s\x1b[?1l\x1b[?2004h\x1b[?1;2004r")
        self.assertEqual((v.modes.decckm, v.modes.bracketed_paste), (True, False))
        self.assertEqual(v.unknown, 0)

    def test_ris_resets_the_modes(self):
        v = Vt(10, 3)
        v.feed(b"\x1b[?1;1000;1006;2004;1004;2026h\x1b=\x1b[>5u\x1b[3 q\x1bc")
        self.assertEqual(v.modes, vtmod.Modes())

    def test_as_dict_has_every_mode(self):
        d = Vt(10, 3).modes.as_dict()
        self.assertEqual(sorted(d), sorted(vtmod.Modes.__slots__))


class TestRow(unittest.TestCase):
    def test_colours_and_attributes(self):
        v = Vt(6, 2)
        v.feed(b"a\x1b[1;4;31;44mb\x1b[0;38;2;1;2;3mc\x1b[0;38;5;196;7md\x1b[0;92me")
        ch, fg, bg, at = v.row(0)
        self.assertEqual(ch, ["a", "b", "c", "d", "e", " "])
        self.assertEqual(fg, [None, "#cd0000", "#010203", "#ff0000", "#00ff00", None])
        self.assertEqual(bg, [None, "#0000ee", None, None, None, None])
        self.assertEqual(at, [0, scr.BOLD | scr.UNDERLINE, 0, scr.REVERSE, 0, 0])

    def test_palette_argument(self):
        pal = ["#%02x0000" % i for i in range(256)]
        v = Vt(4, 2)
        v.feed(b"\x1b[31;42ma\x1b[38;2;9;9;9mb")
        ch, fg, bg, at = v.row(0, pal)
        self.assertEqual(fg[:2], ["#010000", "#090909"])
        self.assertEqual(bg[:2], ["#020000", "#020000"])
        self.assertEqual(v.row(0)[1][:1], ["#cd0000"])
        self.assertEqual(v.row(0, pal)[1][:1], ["#010000"])

    def test_extended_attributes_map_to_the_seven_bits(self):
        v = Vt(6, 2)
        v.feed(b"\x1b[4:3ma\x1b[0;21mb\x1b[0;53mc\x1b[0;2;3;5;9md")
        at = v.row(0)[3]
        self.assertEqual(at[:4], [scr.UNDERLINE, scr.UNDERLINE, 0,
                                  scr.DIM | scr.ITALIC | scr.BLINK | scr.STRIKE])

    def test_hidden(self):
        v = Vt(6, 2)
        v.feed(b"\x1b[8;31;44ma\x1b[0;8mbc\x1b[0md")
        ch, fg, bg, at = v.row(0)
        self.assertEqual((ch[0], fg[0], bg[0]), ("a", "#0000ee", "#0000ee"))
        self.assertEqual(ch[1:4], [" ", " ", "d"])
        ch, fg, bg, at = v.row(0, None, "#101010")
        self.assertEqual((ch[1], fg[1], bg[1]), ("b", "#101010", None))

    def test_wide_and_cut_glyphs(self):
        v = Vt(6, 2)
        v.feed("a漢b漢".encode())
        self.assertEqual(v.row(0)[0], ["a", "漢", "", "b", "漢", ""])
        v.resize(5, 2)
        ch, fg, bg, at = v.row(0)
        self.assertEqual(ch, ["a", "漢", "", "b", " "])
        self.assertEqual([len(x) for x in (ch, fg, bg, at)], [5, 5, 5, 5])

    def test_cached_per_generation(self):
        v = Vt(6, 3)
        v.feed(b"\x1b[31mab\r\ncd")
        r0 = v.row(0)
        self.assertIs(v.row(0), r0)
        v.feed(b"\x1b[2;1Hx")               # another row
        self.assertIs(v.row(0), r0)
        v.feed(b"\x1b[1;1Hy")
        self.assertIsNot(v.row(0), r0)
        self.assertEqual(v.row(0)[0][0], "y")
        self.assertEqual(r0[0][0], "a")     # the old result is not written to

    def test_cache_follows_a_scroll(self):
        v = Vt(6, 3)
        v.feed(b"1\r\n2\r\n3")
        r1 = v.row(1)
        v.feed(b"\r\n4")
        self.assertIs(v.row(0), r1)
        self.assertEqual([v.row(y)[0][0] for y in range(3)], ["2", "3", "4"])

    def test_cache_is_void_after_a_resize_or_a_screen_switch(self):
        v = Vt(6, 3)
        v.feed(b"main")
        r0 = v.row(0)
        v.feed(b"\x1b[?1049h")
        self.assertEqual(v.row(0)[0], [" "] * 6)
        v.feed(b"\x1b[?1049l")
        self.assertEqual(v.row(0)[0][:4], list("main"))
        self.assertIsNot(v.row(0), r0)
        v.resize(4, 3)
        self.assertEqual(len(v.row(0)[0]), 4)

    def test_row_matches_the_cells(self):
        rng = random.Random(3)
        t = TestSgrTorture()
        stream, _ = t.torture(5)
        v = Vt(24, 6)
        v.feed(stream)
        for y in range(6):
            ch, fg, bg, at = v.row(y)
            for x in range(24):
                style = v.styles[v._rows[y][1][x]]
                if style[2] & HIDDEN and not style[1]:
                    self.assertEqual(ch[x], " ")
                else:
                    self.assertEqual(ch[x], v._rows[y][0][x])
                self.assertEqual(bg[x], vtmod._hex(style[1], None))
                self.assertEqual(at[x], style[2] & 0x7f)
        del rng


class TestMemory(unittest.TestCase):
    @python_paths
    def test_hot_grid_200x60(self):
        tracemalloc.start()
        try:
            a = tracemalloc.get_traced_memory()[0]
            v = Vt(200, 60, history_limit=0)
            v.feed((("abcdefghij" * 20) + "\r\n").encode() * 59 + b"last")
            v.feed(b"\x1b[H")
            b = tracemalloc.get_traced_memory()[0]
            grid = sum(sys.getsizeof(r) + sys.getsizeof(r[0]) + sys.getsizeof(r[1])
                       for r in v._rows) + sys.getsizeof(v._rows)
        finally:
            tracemalloc.stop()
        self.assertEqual(v.history_text(), [])
        self.assertLessEqual(grid, 160000)
        self.assertLess(b - a, 260000)      # the grid and the rest of the object


if __name__ == "__main__":
    unittest.main()
