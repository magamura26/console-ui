"""
Text that is not ASCII in the terminal emulator (console_ui/vt.py, conmux
plan U3.9): runs of narrow characters take the slice path of ASCII, wide
glyphs and marks on a narrow character have short ways of their own, and a
flood of such lines takes a bulk path (``Vt._nbulk``).

The character classes are made once from ``console_ui.screen``; they must
say what ``screen`` says for every code point. Every short way must end on
the grid, history, cursor and soft wraps of the cluster path
(``Vt.narrow = False``: the code as it was), for random mixed text fed in
the same random chunks (fixed seeds).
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

from console_ui import screen as scr  # noqa: E402
from console_ui import vt as vtmod  # noqa: E402
from console_ui.vt import Vt, COLOR_INDEX  # noqa: E402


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
from test_conui_vt_screen import dump  # noqa: E402

FULL = os.environ.get("CONUI_FUZZ", "") == "full"

ZWJ = "\u200d"
VS15 = "\ufe0e"
VS16 = "\ufe0f"
MAN = "\U0001F468"
WOMAN = "\U0001F469"
GRIN = "\U0001F600"
THUMB = "\U0001F44D"
TONE = "\U0001F3FD"
FLAG_D = "\U0001F1E9"
FLAG_E = "\U0001F1EA"
HEART = "\u2764"
ACUTE = "\u0301"
MATH_A = "\U0001D400"       # narrow, plane 1


def make(cols=10, rows=4, data=None, **kw):
    v = Vt(cols, rows, **kw)
    if data is not None:
        v.feed(data)
    return v


def spy(v, name):
    calls = []
    orig = getattr(v, name)

    def wrapper(*args):
        calls.append(args)
        return orig(*args)
    setattr(v, name, wrapper)
    return calls


def rep_glyph(v):
    """What REP repeats. The paths may keep the last run in other forms:
    a string or a list of cells. A string that ends in ASCII is not a
    cell: REP sends it through the character set of that moment."""
    last = v._last
    if not last:
        return None
    if type(last) is str:
        return ("text" if last[-1] <= "~" else "cells", last[-1])
    return ("cells",) + tuple(last[-1:] if last[-1] else last[-2:])


def in_ranges(ranges, o):
    for a, b in ranges:
        if a <= o <= b:
            return True
    return False


class TestClasses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pt = vtmod._patterns()
        cls.narrow, cls.wide, cls.marks = vtmod.width_classes()

    def test_made_once(self):
        self.assertIs(vtmod._patterns(), self.pt)
        self.assertIs(vtmod._NFAST, self.pt.run)

    def test_the_whole_bmp_agrees_with_screen(self):
        pt = self.pt
        special = (ZWJ, VS15, VS16)
        count = [0, 0, 0]
        for o in range(0xA0, 0x10000):
            if 0xD800 <= o <= 0xDFFF:
                continue
            c = chr(o)
            w = scr._char_width(c)
            n = pt.char(c) is not None
            wd = pt.wchar(c) is not None
            mk = pt.mchar(c) is not None
            self.assertEqual(n, scr._narrow_str(c), hex(o))
            self.assertEqual(n, w == 1, hex(o))
            self.assertEqual(wd, vtmod._wide1(c), hex(o))
            self.assertEqual(wd, w == 2, hex(o))
            self.assertEqual(mk, w == 0 and c not in special, hex(o))
            self.assertEqual(n, scr.segments(c) == [(c, 1)], hex(o))
            self.assertLessEqual(n + wd + mk, 1, hex(o))
            self.assertEqual((n, wd, mk), (in_ranges(self.narrow, o), in_ranges(self.wide, o),
                                           in_ranges(self.marks, o)), hex(o))
            count[0] += n
            count[1] += wd
            count[2] += mk
        self.assertGreater(count[0], 15000)     # 18 939 with Unicode 13
        self.assertGreater(count[1], 15000)
        self.assertGreater(count[2], 500)

    def test_a_sample_of_the_other_planes_agrees_with_screen(self):
        pt = self.pt
        rng = random.Random(39)
        points = set(range(0x10000, 0x20000, 7))
        points.update(range(0x1F000, 0x1FB00))          # emoji, flags, skin tones
        points.update(range(0x1D400, 0x1D800, 3))       # mathematical letters
        points.update(range(0x1D160, 0x1D1B0))          # musical marks
        points.update(rng.randrange(0x20000, 0x110000) for _ in range(20000))
        points.update((0x20000, 0x2A6DF, 0x30000, 0xE0001, 0xE0100, 0xE01EF, 0xF0000, 0x10FFFF))
        seen = [0, 0, 0]
        for o in sorted(points):
            c = chr(o)
            w = scr._char_width(c)
            ri = 0x1F1E6 <= o <= 0x1F1FF
            tone = 0x1F3FB <= o <= 0x1F3FF
            self.assertIsNone(pt.char(c), hex(o))       # a run is of the BMP
            wd = pt.wchar(c) is not None
            mk = pt.mchar(c) is not None
            n = in_ranges(self.narrow, o)
            if o < 0x20000:
                self.assertEqual(n, scr._narrow_str(c), hex(o))
                self.assertEqual(n, w == 1 and not ri, hex(o))
                self.assertEqual(wd, vtmod._wide1(c), hex(o))
                self.assertEqual(wd, w == 2 and not ri, hex(o))
                self.assertEqual(mk, w == 0 and not tone, hex(o))
            else:
                self.assertEqual((n, wd, mk), (False, False, False), hex(o))
            self.assertEqual((wd, mk), (in_ranges(self.wide, o), in_ranges(self.marks, o)),
                             hex(o))
            seen[0] += n
            seen[1] += wd
            seen[2] += mk
        self.assertGreater(min(seen), 50)

    def test_what_joins_is_in_no_class(self):
        pt = self.pt
        for c in (ZWJ, VS15, VS16, TONE, FLAG_D, FLAG_E, "\ud800", "\udfff", "\x9f", "\x85"):
            self.assertIsNone(pt.char(c), ascii(c))
            self.assertIsNone(pt.wchar(c), ascii(c))
            self.assertIsNone(pt.mchar(c), ascii(c))
            self.assertIsNone(pt.kind(c), ascii(c))
        for c in "\xa0\xe9\xff\u0416\u2500\u2502\u20ac\ufffd":
            self.assertIsNotNone(pt.char(c), ascii(c))
            self.assertTrue(vtmod._narrow1(c))
        for c in "\u6f22\u304b\uac00\uff21":
            self.assertIsNotNone(pt.wchar(c), ascii(c))
            self.assertFalse(vtmod._narrow1(c))
        self.assertIsNotNone(pt.wchar(GRIN))
        self.assertIsNotNone(pt.mchar(ACUTE))

    def test_a_run_does_not_end_before_what_could_join_it(self):
        run = self.pt.run
        for text, want in (
                ("ab\xe9\u0416 x", "ab\xe9\u0416 x"),           # to the end
                ("ab\xe9\u6f22", "ab\xe9"),                     # a wide glyph joins nothing
                ("ab\xe9" + GRIN, "ab\xe9"),
                ("ab\xe9" + ACUTE, "ab"),                       # a mark joins the e acute
                ("ab\xe9" + ZWJ + "x", "ab"),
                ("ab" + HEART + VS16, "ab"),
                ("ab" + HEART + VS15, "ab"),
                ("ab\xe9" + TONE, "ab"),
                ("ab\xe9" + FLAG_D, "ab"),                      # not known to join nothing
                ("ab\xe9\U00020000", "ab"),                     # plane 2: not asked
                ("ab\xe9" + MATH_A, "ab\xe9"),                  # narrow, plane 1: not in the run
                ("ab\xe9\x1b[1mx", "ab\xe9"), ("ab\xe9\r\nx", "ab\xe9"),
                ("ab\xe9\x07", "ab\xe9"), ("\xe9\x9b", "\xe9")):
            m = run(text, 0)
            self.assertEqual(m.group(1), want, ascii(text))
        self.assertEqual(run("ab\xe9\x1b[1;31mx", 0).group(1, 2), ("ab\xe9", "1;31"))
        self.assertEqual(run("ab\xe9\r\nx", 0).lastindex, 3)
        self.assertIsNone(run(ACUTE, 0))                # nothing, and a mark after it
        self.assertEqual(run("a" + ACUTE, 0).group(1), "a")     # ASCII is its own cell
        self.assertEqual(run("\xe9a." + VS16, 0).group(1), "\xe9a.")
        self.assertEqual(run("x\xe9" + ACUTE, 1).group(1), "")
        self.assertEqual(run("\u6f22\xe9" + ACUTE, 1).group(1), "")


class TestNarrowRuns(unittest.TestCase):
    @python_paths
    def test_a_mixed_run_is_one_write(self):
        v = make(40, 3)
        ntext = spy(v, "_ntext")
        utext = spy(v, "_utext")
        text = spy(v, "_text")
        line = "abc gr\xf6\xdfe \u2500\u2500\u2502 \u043f\u0440\u0438\u0432\u0435\u0442!"
        v.feed(line.encode())
        self.assertEqual(ntext, [(line,)])
        self.assertEqual((utext, text), ([], []))
        self.assertEqual(v.text()[0].rstrip(), line)
        self.assertEqual(v.cursor()[:2], (21, 0))
        self.assertEqual(len(v._rows[0][0]), 40)

    @python_paths
    def test_a_run_that_starts_with_the_character(self):
        v = make(40, 3)
        ntext = spy(v, "_ntext")
        utext = spy(v, "_utext")
        v.feed("\xe9t\xe9 \x1b[31m\u0416\x1b[0m\r\n\u0416".encode())
        self.assertEqual(ntext, [("\xe9t\xe9 ",), ("\u0416",), ("\u0416",)])
        self.assertEqual(utext, [])
        self.assertEqual([t.rstrip() for t in v.text()], ["\xe9t\xe9 \u0416", "\u0416", ""])
        self.assertEqual(v.styles[v._rows[0][1][4]][0], COLOR_INDEX | 1)

    @python_paths
    def test_wide_glyphs_and_marks_take_the_cluster_path(self):
        v = make(40, 3)
        ntext = spy(v, "_ntext")
        utext = spy(v, "_utext")
        v.feed(("na\xefve \u6f22\u5b57 x" + GRIN + " e" + ACUTE + " \xe9" + ACUTE + "!").encode())
        self.assertEqual(ntext, [("na\xefve ",)])
        self.assertEqual(utext, [("\u6f22\u5b57",), (GRIN,), (ACUTE,), ("\xe9" + ACUTE,)])
        self.assertEqual(v._rows[0][0][:19],
                         list("na\xefve ") + ["\u6f22", "", "\u5b57", "", " ", "x", GRIN, "", " ",
                                              "e" + ACUTE, " ", "\xe9" + ACUTE, "!"])

    @python_paths
    def test_glyph_strings_are_shared(self):
        v = make(40, 3, ("\u0416" * 10 + "a\xe9" * 5 + "\u2500" * 20).encode())
        v.feed(b"\r\n" + "\u2502".encode() + b"\x1b[30b")
        g = v._rows[0][0]
        self.assertIs(g[0], g[9])
        self.assertIs(g[11], g[13])
        self.assertIs(g[20], g[39])
        g = v._rows[1][0]
        self.assertEqual(g[:31], ["\u2502"] * 31)
        self.assertIs(g[0], g[30])
        v = make(6, 4, ("\u0416" * 20).encode())         # the wrapping path
        self.assertIs(v._rows[0][0][0], v._rows[2][0][5])
        self.assertEqual(v._wrap_dump()[0], {0: 6, 1: 6, 2: 6})

    def test_after_a_joiner_the_run_joins(self):
        for narrow in (True, False):
            v = make(20, 2)
            v.narrow = narrow
            v.feed((MAN + ZWJ).encode())
            v.feed("\xe9t\xe9".encode())
            self.assertEqual(v._rows[0][0][:4], [MAN + ZWJ + "\xe9", "", "t", "\xe9"], narrow)
            v = make(20, 2)
            v.narrow = narrow
            v.feed(("a" + ZWJ + "\x1b[5G" + "\xe9\xe8\x1b[2G\xe9").encode())
            self.assertEqual(v._rows[0][0][:6], ["a" + ZWJ + "\xe9", " ", " ", " ", "\xe9", "\xe8"],
                             narrow)

    def test_a_selector_at_the_margin_is_what_it_was(self):
        # the heart and its selector in one piece: wide, so it wraps whole
        for narrow in (True, False):
            v = make(4, 3)
            v.narrow = narrow
            v.feed(("abc" + HEART + VS16 + "x").encode())
            self.assertEqual([r[0][:4] for r in v._rows[:2]],
                             [["a", "b", "c", " "], [HEART + VS16, "", "x", " "]], narrow)
            v = make(4, 3)
            v.narrow = narrow
            v.feed(("ab\xe9" + ACUTE + "\xe9" + ZWJ + "\xe9").encode())
            self.assertEqual(v._rows[0][0][:4], ["a", "b", "\xe9" + ACUTE, "\xe9" + ZWJ + "\xe9"],
                             narrow)

    def test_modes_take_the_general_path(self):
        v = make(5, 2, ("\x1b[?7lb  x" + ZWJ + "Y\xdf").encode())      # no autowrap: the
        self.assertEqual(v._rows[0][0], ["b", " ", " ", "x" + ZWJ + "\xdf", "Y"])   # cursor stays
        for setup, want in ((b"\x1b[4h", ["\xe9", "\u0416", "x", "a", "b", "c"]),
                            (b"\x1b(0", ["\xe9", "\u0416", "\u2502", "d", "e", "f"]),
                            (b"\x1b[?7l\x1b[1;5H", ["a", "b", "c", "d", "\xe9", "x"])):
            got = []
            for narrow in (True, False):
                v = make(6, 2, b"abcdef\x1b[H")
                v.narrow = narrow
                v.feed(setup + "\xe9\u0416x".encode())
                got.append(dump(v))
            self.assertEqual(got[0], got[1], setup)
            self.assertEqual(got[0]["grids"][0][0][0], want, setup)
        v = make(6, 2, "\x1b(0\xe9qq\u0416".encode())
        self.assertEqual(v._rows[0][0][:4], ["\xe9", "\u2500", "\u2500", "\u0416"])

    @python_paths
    def test_rep_repeats_the_last_narrow_character(self):
        for narrow in (True, False):
            v = make(10, 2)
            v.narrow = narrow
            v.feed("ab\u2500\x1b[3b|".encode())
            self.assertEqual(v._rows[0][0][:7], ["a", "b"] + ["\u2500"] * 4 + ["|"])
            self.assertIs(v._rows[0][0][2], v._rows[0][0][5])

    @python_paths
    def test_the_text_before_a_line_end_goes_on_into_the_next_run(self):
        v = make(40, 3)
        ntext = spy(v, "_ntext")
        v.feed("one\r\ntwo \xe9t\xe9\r\nthree \u0416".encode())
        self.assertEqual(ntext, [("two \xe9t\xe9",), ("three \u0416",)])
        self.assertEqual([t.rstrip() for t in v.text()], ["one", "two \xe9t\xe9", "three \u0416"])


class TestClusterShortcuts(unittest.TestCase):
    @python_paths
    def test_a_mark_on_a_narrow_character(self):
        for narrow in (True, False):
            v = make(10, 2)
            v.narrow = narrow
            join = spy(v, "_join")
            v.feed(("e" + ACUTE + " \u0416" + ACUTE + "\u0308 " + ACUTE + "x\xe9").encode())
            v.feed(ACUTE.encode())
            self.assertEqual(v._rows[0][0][:7],
                             ["e" + ACUTE, " ", "\u0416" + ACUTE + "\u0308", " " + ACUTE, "x",
                              "\xe9" + ACUTE, " "], narrow)
            self.assertEqual(v.cursor()[:2], (6, 0))
            self.assertEqual(len(join), 0 if narrow else 3)
            self.assertIsInstance(v._rows[0][0][0], str)

    def test_a_mark_in_other_places_takes_the_long_way(self):
        cases = (("\u6f22" + ACUTE, 1),                 # on a wide glyph
                 ("e" + ACUTE + ACUTE, 1),              # on a cluster (fed apart below)
                 (MAN + ZWJ + ACUTE, 1), (HEART + VS16 + ACUTE, 1))
        for text, _ in cases:
            got = []
            for narrow in (True, False):
                v = make(10, 2)
                v.narrow = narrow
                for c in text:
                    v.feed(c.encode())
                got.append(dump(v))
            self.assertEqual(got[0], got[1], ascii(text))
        v = make(10, 2, ACUTE.encode())                 # nothing before it: dropped
        self.assertEqual((v._rows[0][0][0], v.cursor()[:2]), (" ", (0, 0)))
        v = make(4, 2, b"abcd")                         # at the margin, wrap pending
        v.feed(ACUTE.encode())
        self.assertEqual((v._rows[0][0][3], v._wrap), ("d" + ACUTE, True))

    def test_a_mark_on_cells_no_program_leaves(self):
        # a restored pane may hold them: the long way decides
        for cells in (["a", "", "x"], ["\xe9" + ACUTE, " ", "x"], [HEART + VS16, " ", "x"]):
            got = []
            for narrow in (True, False):
                v = make(6, 2, b"abc\x1b[1;2H" if cells[1] else b"abc\x1b[1;3H")
                v.narrow = narrow
                v._rows[0][0][:3] = cells
                v.feed(ACUTE.encode())
                got.append(dump(v))
            self.assertEqual(got[0], got[1], ascii(cells))

    @python_paths
    def test_a_run_of_wide_glyphs(self):
        for narrow in (True, False):
            v = make(7, 3)
            v.narrow = narrow
            v.feed(("\u6f22\u5b57" + GRIN + "\u304b\u306a").encode())
            self.assertEqual([r[0][:7] for r in v._rows[:2]],
                             [["\u6f22", "", "\u5b57", "", GRIN, "", " "],
                              ["\u304b", "", "\u306a", "", " ", " ", " "]], narrow)
            self.assertEqual(v._wrap_dump()[0], {0: 6})
            self.assertIs(v._rows[0][0][0], make(4, 1, "\u6f22".encode())._rows[0][0][0])


class TestCompact(unittest.TestCase):
    def test_the_blanks_at_the_end_are_cut_as_a_loop_would(self):
        def reference(g):
            t = "".join(g)
            if len(t) == len(g) and (t.isascii() or "" not in g):
                return t.rstrip(" ")
            n = len(g)
            while n and g[n - 1] == " ":
                n -= 1
            return vtmod.SEP + vtmod.SEP.join(g[:n])
        rng = random.Random(3)
        glyphs = ["a", " ", " ", " ", "\xe9", "\u6f22", "", "e" + ACUTE, "x ", " " + ACUTE,
                  "\u6f22 ", "  ", MAN + ZWJ + " "]
        for _ in range(20000):
            g = [rng.choice(glyphs) for _ in range(rng.randrange(0, 9))]
            g += [" "] * rng.randrange(0, 4)
            self.assertEqual(vtmod._cells_compact(list(g)), reference(g), ascii(g))
            self.assertEqual(vtmod._cells_compact(list(g), "".join(g)), reference(g), ascii(g))
            self.assertEqual(vtmod.compact_row([g, vtmod.array(vtmod.TC, [0] * len(g)), 0])[0],
                             reference(g))


class TestBulk(unittest.TestCase):
    LINES = ["%d \u043f\u0440\u0438\u0432\u0435\u0442 gr\xf6\xdfe \u2500\u2502" % i
             for i in range(40)]

    def pair(self, stream, cols=40, rows=4, pen=None, **kw):
        out = []
        for bulk in (True, False):
            v = make(cols, rows, **kw)
            v.bulk = bulk
            if pen:
                v.feed(pen)
            calls = spy(v, "_nbulk")
            pushed = spy(v, "_hpush")
            v.feed(stream.encode())
            out.append((v, calls, pushed))
        a, b = out
        self.assertEqual(dump(a[0]), dump(b[0]))
        self.assertEqual(rep_glyph(a[0]), rep_glyph(b[0]))
        self.assertEqual(b[2], [])                      # the run path scrolls row by row
        return a[0], a[1], len(a[2])

    @python_paths
    def test_a_flood_of_narrow_lines_skips_the_grid(self):
        stream = "".join(t + "\r\n" for t in self.LINES)
        v, calls, pushed = self.pair(stream)
        self.assertEqual(len(calls), 1)
        self.assertEqual(pushed, 3)                     # the rows that were on the screen
        self.assertEqual(v.top, 37)
        self.assertEqual(v.history_text(), self.LINES[:37])
        self.assertEqual([t.rstrip() for t in v.text()], self.LINES[37:] + [""])
        self.assertEqual(v.cursor()[:2], (0, 3))

    @python_paths
    def test_wide_glyphs_and_marks_in_the_flood(self):
        lines = ["%d \u6f22\u5b57 e%s x%s \u304b  " % (i, ACUTE, GRIN) for i in range(30)]
        lines[7] = "plain ascii  "
        lines[9] = ""
        lines[11] = "\u6f22" * 20                       # as wide as the pane
        lines[12] = "\xe9" * 40
        lines[13] = " " + ACUTE + "\u0416" + ACUTE + "\u0308"
        stream = "tail of a line\r\n" + "".join(t + "\r\n" for t in lines)
        for pen in (None, b"\x1b[32m", b"\x1b[44;1m"):
            v, calls, pushed = self.pair(stream, pen=pen)
            self.assertEqual((len(calls), pushed), (1, 3), pen)
            self.assertEqual(v.history_text()[1:], [t.rstrip(" ") for t in lines[:27]])
            row = v.history_rows(12, 1)[0]
            self.assertEqual(row[0], ["\u6f22", ""] * 20)
            self.assertEqual(v.history_rows(1, 1)[0][0][:12],
                             ["0", " ", "\u6f22", "", "\u5b57", "", " ", "e" + ACUTE, " ", "x",
                              GRIN, ""])
        self.assertEqual(v.styles[v.history_rows(1, 1)[0][1][0]][:3],
                         (0, COLOR_INDEX | 4, vtmod.BOLD))

    @python_paths
    def test_many_different_glyphs_in_a_line(self):
        lines = ["".join(chr(0x4E00 + (i * 7 + k) % 300) for k in range(15)) + " e" + ACUTE
                 for i in range(30)]
        v, calls, pushed = self.pair("".join(t + "\r\n" for t in lines))
        self.assertEqual((len(calls), pushed), (1, 3))
        self.assertEqual(v.history_text(), lines[:27])

    @python_paths
    def test_not_taken_outside_its_conditions(self):
        flood = "".join(t + "\r\n" for t in self.LINES)

        def taken(stream, setup=b"", cols=40):
            v = make(cols, 4, setup)
            pushed = spy(v, "_hpush")       # only a bulk path moves rows with it
            w = make(cols, 4, setup)
            w.bulk = False
            v.feed(stream.encode())
            w.feed(stream.encode())
            self.assertEqual(dump(v), dump(w), ascii(stream[:60]))
            return bool(pushed)
        self.assertTrue(taken(flood))
        for setup in (b"\x1b[?1049h", b"\x1b[2;4r", b"\x1b[?7l", b"\x1b[4h", b"\x1b(0",
                      b"\x1b[20h"):
            self.assertFalse(taken(flood, setup), setup)
        self.assertFalse(taken(flood, cols=12))                         # lines wider than the pane
        self.assertFalse(taken(flood.replace("\r\n", "\n")))
        self.assertFalse(taken("".join(t + "\r\n" for t in self.LINES[:4])))    # too few
        self.assertFalse(taken(flood.replace("7 ", ACUTE + "7 ", 1)))   # a mark starts a line
        self.assertFalse(taken(flood.replace("7 ", "\u6f22" + ACUTE, 1)))   # a mark on a wide glyph
        self.assertTrue(taken(flood.replace("7 ", "7" + ACUTE, 1)))
        # what joins ends the stretch: the lines before it are taken, if enough
        self.assertTrue(taken(flood + "x" + ZWJ + "y\r\n" + flood))
        self.assertFalse(taken("".join((t + ZWJ + "\r\n") for t in self.LINES)))
        v = make(40, 4)
        v.narrow = False
        v._nbulk = None                                 # a call would raise
        v.feed(flood.encode())

    @python_paths
    def test_what_rep_repeats_after_a_flood(self):
        for tail in ("x\u0416", "x" + GRIN, "xe" + ACUTE, "x\xe9" + ACUTE, "x\u0416 ", "abc"):
            stream = ("".join(t + "\r\n" for t in self.LINES) + tail + "\r\n" + "\r\n" * 5
                      + "\x1b[3b")
            v, calls, _pushed = self.pair(stream)
            self.assertEqual(len(calls), 1, ascii(tail))

    @python_paths
    def test_the_stretch_is_looked_at_once(self):
        v = make(40, 8)
        scans = []
        pt = vtmod._patterns()
        orig = pt.stretch
        pt.stretch = lambda s, pos: (scans.append(pos), orig(s, pos))[1]
        try:
            v.feed("".join(t + "\r\n" for t in self.LINES[:6]).encode())    # too few lines
        finally:
            pt.stretch = orig
        self.assertEqual(scans, [0])


ASCII = "abcXYZ 019.-"
NARROW = "\xe9\xf6\xdf\xef\xa0\u0416\u043f\u0440\u03b1\u2500\u2502\u20ac" + HEART
WIDE = "\u6f22\u5b57\u304b\u306a\uac00\uff21" + GRIN + THUMB
MARKS = ACUTE + "\u0308\u0327"
ODD = (ZWJ, VS15, VS16, TONE, FLAG_D, FLAG_E, MATH_A, "\U00020000", "\u200b", "\xad")


def random_text(rng, cols):
    out = []
    for _ in range(rng.randrange(1, 12)):
        kind = rng.random()
        n = rng.choice((1, 1, 2, 3, cols - 1, cols, cols + 1))
        if kind < 0.35:
            out.append("".join(rng.choice(ASCII) for _ in range(n)))
        elif kind < 0.60:
            out.append("".join(rng.choice(ASCII + NARROW + NARROW) for _ in range(n)))
        elif kind < 0.72:
            out.append("".join(rng.choice(WIDE) for _ in range(rng.randrange(1, 4))))
        elif kind < 0.82:
            out.append(rng.choice(ASCII + NARROW) + "".join(
                rng.choice(MARKS) for _ in range(rng.randrange(1, 3))))
        elif kind < 0.86:
            out.append(rng.choice(MARKS))
        elif kind < 0.92:
            out.append(rng.choice((MAN + ZWJ + WOMAN, MAN + ZWJ + WOMAN + ZWJ + "\U0001F467",
                                   HEART + VS16, HEART + VS15, THUMB + TONE, FLAG_D + FLAG_E,
                                   FLAG_D, "x" + ZWJ, "\xe9" + ZWJ + "\xe9", "\u6f22" + ACUTE)))
        else:
            out.append(rng.choice(ODD))
    return "".join(out)


def random_stream(rng, cols, rows, flood):
    out = []
    for _ in range(rng.randrange(1, (rows * 5 + 8) if flood else 12)):
        kind = rng.random()
        if flood:
            # mostly lines a bulk path could take
            if kind < 0.75:
                n = rng.randrange(0, cols + 1)
                t = "".join(rng.choice(ASCII + ASCII + NARROW) for _ in range(n))
                if kind < 0.30:
                    k = rng.randrange(len(t) + 1)
                    t = t[:k] + rng.choice((rng.choice(WIDE), "e" + rng.choice(MARKS),
                                            "\xe9" + ACUTE, rng.choice(WIDE) * 2)) + t[k:]
                out.append(t + "\r\n")
            elif kind < 0.93:
                out.append(random_text(rng, cols) + "\r\n")
            elif kind < 0.97:
                out.append(random_text(rng, cols) + rng.choice(("\n", "\r", "\r\r\n")))
            else:
                out.append("\x1b[%dm" % rng.choice((0, 1, 31, 44)))
            continue
        if kind < 0.55:
            out.append(random_text(rng, cols))
        elif kind < 0.72:
            out.append(rng.choice(("\r\n", "\r\n", "\n", "\r")))
        elif kind < 0.84:
            out.append("\x1b[%sm" % rng.choice(("0", "1", "31", "44", "38;5;200", "")))
        elif kind < 0.92:
            out.append("\x1b[%d;%dH" % (rng.randrange(1, rows + 2), rng.randrange(1, cols + 2)))
        else:
            out.append(rng.choice((
                "\x1b[K", "\x1b[2J", "\x1b[%db" % rng.randrange(1, cols + 3), "\x1b[2@",
                "\x1b[P", "\x08", "\t", "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l",
                "\x1b(0", "\x1b(B", "\x1b[?1049h", "\x1b[?1049l", "\x1b[2;3r", "\x1b[r",
                "\x1bM", "\x1b[20h", "\x1b[20l", "\x1b7", "\x1b8")))
    return "".join(out)


class TestEqualResults(unittest.TestCase):
    """The short ways against the cluster path, the same chunks to both."""

    def run_cases(self, seed, count, flood):
        rng = random.Random(seed)
        for case in range(count):
            cols = rng.choice((1, 2, 3, 5, 8, 13, 40))
            rows = rng.choice((1, 2, 3, 5, 8))
            limits = dict(history_limit=rng.choice((0, 3, 1000)),
                          warm_rows=rng.choice((0, 2, 2000)))
            panes = []
            for narrow, bulk in ((True, True), (True, False), (False, True), (False, False)):
                v = Vt(cols, rows, **limits)
                v.narrow = narrow
                v.bulk = bulk
                panes.append(v)
            streams = [random_stream(rng, cols, rows, flood) for _ in range(rng.randrange(1, 4))]
            data = "".join(streams).encode("utf-8", "surrogatepass")
            i = 0
            while i < len(data):
                k = rng.choice((1, 2, 3, 5, 17, 64, 200, 4000, 100000))
                for v in panes:
                    v.feed(data[i:i + k])
                i += k
            want = dump(panes[3])
            for v in panes[:3]:
                if dump(v) != want or rep_glyph(v) != rep_glyph(panes[3]):
                    self.fail("case %d: %dx%d %r narrow=%r bulk=%r: %r" % (
                        case, cols, rows, limits, v.narrow, v.bulk, data))
            more = rng.choice((b"\x1b[3b", b"\x1b(0\x1b[3b", b"\x1b[4h\x1b[2b"))
            for v in panes:
                v.feed(more)
            want = dump(panes[3])
            for v in panes[:3]:
                self.assertEqual(dump(v), want, "REP after case %d: %r" % (case, data))

    def test_mixed_text_and_sequences(self):
        self.run_cases(20261213, 30000 if FULL else 3000, False)

    def test_floods_of_lines(self):
        self.run_cases(20261214, 20000 if FULL else 2000, True)

    def test_the_corpus_of_width_cases_in_every_chunking(self):
        text = ("a\u6f22\u5b57b \xe9" + ACUTE + " " + MAN + ZWJ + WOMAN + " " + FLAG_D + FLAG_E
                + FLAG_D + " " + HEART + VS16 + " " + HEART + VS15 + " \uff46\uff55 \xd7\xf7 "
                + THUMB + TONE + " end \u2500\u2500 wrap\u6f22\u5b57\u6f22\u5b57 " + ACUTE + " "
                + ZWJ + "\u0416\u0416" + ACUTE + "x").encode()
        for cut in range(1, len(text)):
            got = []
            for narrow in (True, False):
                v = make(11, 6)
                v.narrow = narrow
                v.feed(text[:cut])
                v.feed(text[cut:])
                got.append(dump(v))
            self.assertEqual(got[0], got[1], cut)


CAP = 32        # vt.MAX_CLUSTER
GIRL = "\U0001F467"
BOY = "\U0001F466"
KISS = "\U0001F48B"
#: a ZWJ sequence of 19 code points (people with skin tones, a heart, a kiss)
LONG_EMOJI = (MAN + TONE + ZWJ + WOMAN + TONE + ZWJ + GIRL + TONE + ZWJ + BOY + TONE
              + ZWJ + HEART + VS16 + ZWJ + KISS + ZWJ + MAN + TONE)


def longest_cell(v):
    """The most code points one cell holds, on the grids and in the history."""
    rows = list(v._main) + list(v._alt or []) + v.history_rows()
    return max(len(c) for r in rows for c in r[0])


class TestClusterCap(unittest.TestCase):
    """A cell holds at most ``MAX_CLUSTER`` code points (security review H1:
    every mark fed to a cell made a longer copy of it, 18 kB of output for
    148 MB in the Rust emulator and seconds in the Python one). A zero-width
    code point that does not fit is dropped; a character that would have
    joined after a ZWJ, or as the second half of a flag, is a cell of its
    own."""

    def flood(self, first, unit, count=6000, cols=80, narrow=True):
        """``first``, then ``unit`` ``count`` times, in feeds of 100: the pane
        and the seconds it took. Stops at 1 s (the old code needs many)."""
        import time
        v = make(cols, 24)
        v.narrow = narrow
        v.feed(first.encode())
        piece = (unit * 100).encode()
        t0 = time.perf_counter()
        for k in range(count // 100):
            v.feed(piece)
            took = time.perf_counter() - t0
            if took > 1.0:
                self.fail("%d of %d units took %.2f s" % (100 * (k + 1), count, took))
        return v, took

    def test_the_limit_is_32(self):
        self.assertEqual(vtmod.MAX_CLUSTER, CAP)

    def test_marks_fed_one_by_one(self):
        for unit in (ACUTE + "\x07", ACUTE + "\x1b[m", ACUTE + "\x00", ACUTE):
            for narrow in (True, False):
                v, _took = self.flood("a", unit, narrow=narrow)
                self.assertEqual(longest_cell(v), CAP, ascii(unit))
                self.assertEqual(v._rows[0][0][:2], ["a" + ACUTE * (CAP - 1), " "], ascii(unit))
                self.assertEqual(v.cursor()[:2], (1, 0))

    def test_joiners_fed_one_by_one(self):
        for narrow in (True, False):
            v, _took = self.flood("a", ZWJ + "\x07", narrow=narrow)
            self.assertEqual(longest_cell(v), CAP)
            self.assertEqual(v._rows[0][0][:2], ["a" + ZWJ * (CAP - 1), " "])
            # a chain of people: nothing that is seen is dropped, and the
            # one that does not fit after the joiner starts a cell
            v, _took = self.flood(MAN, ZWJ + "\x07" + WOMAN + "\x07", count=3000, narrow=narrow)
            self.assertEqual(longest_cell(v), CAP)
            g = v._rows[0][0]
            self.assertEqual(g[0], MAN + (ZWJ + WOMAN) * 15 + ZWJ)
            self.assertEqual(len(g[0]), CAP)
            self.assertEqual(g[1:4], ["", WOMAN + (ZWJ + WOMAN) * 15 + ZWJ, ""])
            text = "".join(v.history_text()) + "".join(v.text())
            self.assertEqual(text.count(WOMAN), 3000)

    def test_the_memory_stays_flat(self):
        if Vt is not vtmod.PyVt:
            v, _took = self.flood("a", ACUTE + "\x07")
            self.assertLess(v._clusters, 64)            # the table of the native emulator
            return
        import time
        import tracemalloc
        v = make(80, 24, b"a")
        v.feed((ACUTE + "\x07").encode() * 200)
        t0 = time.perf_counter()
        tracemalloc.start()
        try:
            for _ in range(58):
                v.feed((ACUTE + "\x07").encode() * 100)
                if time.perf_counter() - t0 > 5.0:
                    break
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 64 << 10)
        self.assertEqual(len(v._rows[0][0][0]), CAP)

    def test_one_long_run(self):
        # the whole run in one piece, on every kind of cell before it
        for first, width in (("a", 1), ("\xe9", 1), ("\u6f22", 2), (HEART + VS16, 2), (MAN + ZWJ + WOMAN, 2)):
            for unit in (ACUTE, ZWJ, VS16, TONE, ACUTE + ZWJ + VS15):
                got = []
                for narrow in (True, False):
                    for pieces in (1, 7):
                        v = make(20, 3)
                        v.narrow = narrow
                        text = first + unit * 300 + "z"
                        k = len(text) // pieces + 1
                        for i in range(0, len(text), k):
                            v.feed(text[i:i + k].encode())
                        got.append(dump(v))
                        self.assertLessEqual(longest_cell(v), CAP, ascii((first, unit)))
                for other in got[1:]:
                    self.assertEqual(other, got[0], ascii((first, unit)))
                g = got[0]["grids"][0][0][0]
                self.assertEqual(g[0][:len(first)], first)
                self.assertEqual(len(g[0]), CAP, ascii((first, unit)))
                self.assertIn("z", g[1:3], ascii((first, unit)))
        v = make(20, 3, ("x" + ACUTE * 1000000).encode())      # a megabyte and more of marks
        self.assertEqual(len(v._rows[0][0][0]), CAP)
        self.assertEqual(v._rows[0][0][0], "x" + ACUTE * (CAP - 1))

    def test_under_the_limit_nothing_changes(self):
        self.assertEqual(len(LONG_EMOJI), 19)
        for narrow in (True, False):
            v = make(10, 2)
            v.narrow = narrow
            v.feed(LONG_EMOJI.encode())
            self.assertEqual(v._rows[0][0][:3], [LONG_EMOJI, "", " "])
            w = make(10, 2)
            w.narrow = narrow
            for c in LONG_EMOJI:
                w.feed(c.encode())
            self.assertEqual(dump(w), dump(v))
            # exactly the limit is kept, one more mark is dropped
            v = make(10, 2, ("a" + ACUTE * (CAP - 1)).encode())
            self.assertEqual(len(v._rows[0][0][0]), CAP)
            v.feed((ACUTE + "\u0308b").encode())
            self.assertEqual(v._rows[0][0][:3], ["a" + ACUTE * (CAP - 1), "b", " "])

    def test_the_segments_are_those_of_screen(self):
        # the emulator cuts clusters itself: where none is longer than the
        # limit it must say what console_ui.screen says
        rng = random.Random(32)
        parts = (ASCII, NARROW, WIDE, MARKS, ZWJ, VS15, VS16, TONE, FLAG_D, FLAG_E, MATH_A, "\u200b")
        for _ in range(20000):
            s = "".join(rng.choice(rng.choice(parts)) for _ in range(rng.randrange(0, 40)))
            want = scr.segments(s)
            if all(len(t) <= CAP for t, _w in want):
                self.assertEqual(vtmod._segments(s), want, ascii(s))
                self.assertEqual(scr.segments_py(s), want, ascii(s))
        for s, want in (("a" + ACUTE * 40, [("a" + ACUTE * 31, 1)]),
                        (HEART + ACUTE * 31 + VS16, [(HEART + ACUTE * 31, 1)]),
                        ("\u6f22" + ACUTE * 31 + VS15, [("\u6f22" + ACUTE * 31, 2)]),
                        ("a" + ACUTE * 30 + ZWJ + "b", [("a" + ACUTE * 30 + ZWJ, 1), ("b", 1)]),
                        ("a" + ACUTE * 31 + ZWJ + "b" + ACUTE, [("a" + ACUTE * 31, 1), ("b" + ACUTE, 1)]),
                        (FLAG_D + TONE * 31 + FLAG_E + FLAG_D, [(FLAG_D + TONE * 31, 2), (FLAG_E + FLAG_D, 2)]),
                        (ACUTE * 40 + "a", [(ACUTE * 32, 0), ("a", 1)])):
            self.assertEqual(vtmod._segments(s), want, ascii(s))

    def test_long_clusters_in_a_flood_of_lines(self):
        # the bulk path writes lines to the history without the grid: a
        # line with a cell over the limit takes the normal way
        def flood(most):
            return "".join("%02d \u043f\u0440 e%s x\r\n" % (i, ACUTE * (i % most))
                           for i in range(100)).encode()
        got = []
        for narrow, bulk in ((True, True), (True, False), (False, False)):
            v = make(40, 4)
            v.narrow, v.bulk = narrow, bulk
            native = narrow and bulk and Vt is not vtmod.PyVt
            v.feed(flood(32))                   # every cell fits: the bulk path
            if native:
                self.assertEqual(v._bulk_calls, 1)
            v.feed(flood(40))                   # some do not: the normal way
            if native:
                self.assertEqual(v._bulk_calls, 1)
            self.assertEqual(longest_cell(v), CAP)
            got.append(dump(v))
            for line, marks in ((31, 31), (63, 31), (131, 31), (135, 31), (139, 31), (170, 30)):
                self.assertEqual(v.history_rows(line, 1)[0][0][6:8], ["e" + ACUTE * marks, " "], line)
        self.assertEqual(got[1], got[0])
        self.assertEqual(got[2], got[0])

    def test_random_long_clusters_on_every_path(self):
        rng = random.Random(3200)
        units = (ACUTE, "\u0308", ZWJ, VS15, VS16, TONE, FLAG_D, ZWJ + WOMAN, ZWJ + "b", ACUTE + ZWJ)
        seps = ("", "", "\x07", "\x1b[m", "\x00", "\x1b[1m")
        for case in range(300 if FULL else 60):
            cols = rng.choice((1, 2, 5, 13, 40))
            out = []
            for _ in range(rng.randrange(1, 30)):
                kind = rng.random()
                if kind < 0.5:
                    unit, sep = rng.choice(units), rng.choice(seps)
                    out.append(rng.choice(("a", "\xe9", "\u6f22", MAN, HEART, FLAG_D, ""))
                               + (unit + sep) * rng.choice((1, 5, 30, 31, 32, 33, 70)))
                elif kind < 0.8:
                    out.append(random_text(rng, cols))
                else:
                    out.append(rng.choice(("\r\n", "\r\n", "\x1b[H", "\x1b[K", "\x1b[3b", "\x1b[?7l", "\x1b[?7h",
                                           "\x1b[4h", "\x1b[4l", "\x08", "\x1b[2;2H")))
            if rng.random() < 0.3:
                out = [t + "\r\n" for t in out] * 3         # a flood: the bulk paths
            data = "".join(out).encode("utf-8", "surrogatepass")
            panes = []
            for narrow, bulk in ((True, True), (True, False), (False, True), (False, False)):
                v = Vt(cols, 4, history_limit=50)
                v.narrow, v.bulk = narrow, bulk
                panes.append(v)
            i = 0
            while i < len(data):
                k = rng.choice((1, 2, 3, 5, 17, 64, 200, 4000))
                for v in panes:
                    v.feed(data[i:i + k])
                i += k
            want = dump(panes[3])
            for v in panes:
                self.assertLessEqual(longest_cell(v), CAP, "case %d: %r" % (case, data))
                if dump(v) != want or rep_glyph(v) != rep_glyph(panes[3]):
                    self.fail("case %d: cols %d narrow=%r bulk=%r: %r" % (case, cols, v.narrow, v.bulk, data))

    def test_a_snapshot_with_longer_cells_is_cut(self):
        # an older pane, or a file from somewhere: the cells come back cut,
        # in the grid, from the history and in what REP repeats
        from console_ui.vt import PyVt
        src = PyVt(10, 3, history_limit=100)
        src.feed(b"one\r\ntwo\r\nthree\r\nfour\r\nfive")
        long = "e" + ACUTE * 50
        src._rows[1][0][2] = long
        src._ht[0] = vtmod.SEP + vtmod.SEP.join(["o", "n", long])
        src._last = [long]
        snap = src.snapshot()
        cut = long[:CAP]
        got = []
        for cls in (PyVt, Vt):
            v = cls.from_snapshot(snap)
            self.assertEqual(v._rows[1][0][2], cut, cls.__name__)
            self.assertEqual(v.history_rows(0, 1)[0][0][:3], ["o", "n", cut], cls.__name__)
            v.resize(10, 5)                                 # the history rows come back to the grid
            self.assertEqual(v._rows[0][0][:3], ["o", "n", cut], cls.__name__)
            v.feed(b"\x1b[3;1H\x1b[2b" + ACUTE.encode())    # REP, and a mark on its last cell
            self.assertEqual(v._rows[2][0][:3], [cut, cut, "r"], cls.__name__)
            self.assertEqual(longest_cell(v), CAP, cls.__name__)
            got.append(dump(v))
        self.assertEqual(got[0], got[1])


if __name__ == "__main__":
    unittest.main()
