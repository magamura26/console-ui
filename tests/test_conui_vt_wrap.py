"""
Soft wraps of the terminal emulator (console_ui/vt.py, conmux plan U3.9):
the mark a row gets when autowrap continues its line on the next row, what
takes the mark away, how it travels with the line through the scrollback
tiers, cold blocks, snapshots, resizes and the alternate screen, and
``text_range`` / ``logical_lines`` / ``row_wrapped`` that read with it.

A row keeps the shape ``[glyphs, styles, gen]``; the marks live beside the
rows (``Vt._wm``, ``Vt._wa``, the wraps section of a cold block).
"""
import base64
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

from console_ui import vt as vtmod  # noqa: E402
from console_ui import vt_history as vh  # noqa: E402
from console_ui.vt import Vt, MAX_COLS  # noqa: E402
from console_ui.vt import PyVt  # noqa: E402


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

FULL = os.environ.get("CONUI_FUZZ", "") == "full"

#: 500 characters: three rows of a pane 200 columns wide
LINE = "".join(chr(97 + i % 26) for i in range(500))

#: a block and a snapshot written before the marks existed (U3.8, pane 8x3:
#: a red "abcdefghijklmnopqrst", "line 0" .. "line 29", then a long line)
OLD_BLOCK = (
    "Q1ZaMXgBcw5zMmSAAnEgzQTELEC8BohLgBgbYGRgACJUEK2kFJuYlJySmpaewZWZlZ2Tm5df"
    "wFVYVFzClZOZl6pgAKEMIZQRhDKGUCYQyhRCmUEocwhlAaEsIZQhzBioOYZQgwyhJhlCjTKE"
    "mmUINcwQapoh1DhDS5AHOIAYRKOzQf7H8CBQjFIAAEa8NjQ=")
OLD_SNAPSHOT = (
    "Q1ZTMXgBjVJBjqMwEMxob3wC5LMPwGR2Er6CImTAIRaOjWwTJhrNO+a+9/3Bfmf3HVsGh2Sk"
    "PSwJtLvcrupud/Zts3knF1JklDRaWlLsKDF6wuKZko4rUuSUOD3Af6GED7o5kSJF8GisNqQo"
    "M5rTI5OWH3CQd0LjSJnSHO5ZtxxE76TlTdOfSTHHUdLz68Da1a0Na3rueFsNzDq+4mc9Wl55"
    "kllxcW0H0cBz1M1oK37hykHmRi6cu1ZHyTpgSHQ5Nrrjbg0JkHm7uBVj0lW2MVrKFbJX1ayO"
    "gYxBOojhvitBjY1OT4ahPc6MnBKhLDd3Vm1EJ+7Rik9SqHuFQfSRcOlrdRFW1BKRC21A7YkN"
    "SzMCUIOuD8l8UCLVvcmd5cijXPJcvinuxLILR+tLNUpJ/QeYYzV6VfpdgT00rfdNBASsPAB/"
    "c/7cEuOE84kRgiGYEO4XZ2b6QFFz6ccIJKPqlZ5QvR8XLbXxEWWe72l4QZ5S/GAfUej5snw0"
    "IbNzFv6Cy62P9oN1OgpjUV2OGZ2YQdEZphQavjLsK8OmWRYDvIhiSHEw1CsxZsg7mUTLE6ba"
    "RGrVJVzpsTslTifzhVJSSz33BbLZnkIhS1/pdnf42Pzjedps8P/63EijG2s0PAb4UUjyNFps"
    "Fmwe7HOw22Bfgv0e7Guwu2D3Ufzn1484/v3zM46TeIpF3Ea38h5l/2f9Fzb5MDk=")


def make(cols=10, rows=4, data=None, **kw):
    v = Vt(cols, rows, **kw)
    if data is not None:
        v.feed(data)
    return v


def settle(v):
    while v.housekeep():
        pass
    return v


def whole(v, screen=False):
    """Every line in memory as one text."""
    if screen:
        return v.text_range(0, 0, v.rows - 1, MAX_COLS, screen=True)
    return v.text_range(v.history_first, 0, v.top + v.rows - 1, MAX_COLS)


def pieces(line, cols):
    """A fed line as ``logical_lines`` gives it back: the rows that were
    wrapped whole, the last one without the blanks at its end."""
    k = (len(line) - 1) // cols * cols if line else 0
    return line[:k] + line[k:].rstrip(" ")


class TestMarks(unittest.TestCase):
    def test_autowrap_marks_the_row_it_left(self):
        v = make(10, 4, b"0123456789abc")
        self.assertEqual(v._wrap_dump(), ({0: 10}, None))
        self.assertTrue(v.row_wrapped(0))
        self.assertFalse(v.row_wrapped(1))
        self.assertEqual(len(v._rows[0]), 3)        # the row keeps its shape
        v.feed(b"defghijKLMNOPQRSTUVWXYZ")
        self.assertEqual(v._wrap_dump()[0], {0: 10, 1: 10, 2: 10})
        self.assertEqual([v.row_wrapped(n) for n in range(-1, 6)],
                         [False, True, True, True, False, False, False])

    def test_cr_lf_never_marks(self):
        v = make(10, 4, b"0123456789\r\nabc\r\n\r\nxyz\n\r")
        self.assertEqual(v._wrap_dump()[0], {})
        self.assertEqual(whole(v), "0123456789\nabc\n\nxyz\n")
        self.assertEqual(v.history_text(), ["0123456789"])

    def test_a_pending_wrap_is_not_a_wrap(self):
        v = make(10, 4, b"0123456789")
        self.assertEqual(v._wrap_dump()[0], {})
        v.feed(b"\x1b[2;1Hx")
        self.assertEqual(v._wrap_dump()[0], {})
        self.assertEqual(whole(v), "0123456789\nx\n\n")

    def test_no_autowrap_no_mark(self):
        v = make(10, 4, b"\x1b[?7l0123456789abc")
        self.assertEqual(v._wrap_dump()[0], {})

    def test_a_wide_glyph_that_does_not_fit_leaves_a_shorter_row(self):
        v = make(5, 3, "abcd漢x".encode())
        self.assertEqual(v._wrap_dump()[0], {0: 4})
        self.assertEqual(whole(v), "abcd漢x\n")
        v.feed(b"\r\n" * 4)
        self.assertEqual(v.text_range(0, 0, 1, MAX_COLS), "abcd漢x")

    def test_erasing_the_row_or_its_last_column_takes_the_mark(self):
        for seq, kept in ((b"\x1b[1;5H\x1b[K", False), (b"\x1b[1;5H\x1b[2K", False),
                          (b"\x1b[1;5H\x1b[1K", True), (b"\x1b[1;10H\x1b[1K", False),
                          (b"\x1b[1;5H\x1b[6X", False), (b"\x1b[1;5H\x1b[5X", True),
                          (b"\x1b[1;5H\x1b[J", False), (b"\x1b[2J", False),
                          (b"\x1b[2;1H\x1b[1J", False), (b"\x1b[2;1H\x1b[J", True),
                          (b"\x1b[2;3H\x1b[1J", False), (b"\x1b[?1K", True),
                          (b"\x1b[1;5H\x1b[P", True), (b"\x1b[1;5H\x1b[@", True),
                          (b"\x1b[1;5H\x1b[?K", False), (b"\x1b[H\x1b[?J", False)):
            v = make(10, 4, b"0123456789abc" + seq)
            self.assertEqual(v._wrap_dump()[0], {0: 10} if kept else {}, seq)

    def test_writing_the_last_column_ends_the_line_unless_it_wraps_again(self):
        v = make(10, 4, b"0123456789abc")
        v.feed(b"\x1b[1;1HABC")
        self.assertEqual(v._wrap_dump()[0], {0: 10})
        v.feed(b"DEFGHIJ")                  # the last column, a pending wrap
        self.assertEqual(v._wrap_dump()[0], {})
        v.feed(b"K")                        # a shell redraws its long line
        self.assertEqual(v._wrap_dump()[0], {0: 10})
        self.assertEqual(whole(v), "ABCDEFGHIJKbc\n\n")
        v.feed(b"\x1b[1;1HABCDEFGHIJ\r\nx")     # a full row and a real line end
        self.assertEqual(v._wrap_dump()[0], {})
        self.assertEqual(whole(v), "ABCDEFGHIJ\nxbc\n\n")
        v = make(10, 4, b"0123456789abc\x1b[?7l\x1b[1;8Hxyz!")
        self.assertEqual(v._wrap_dump()[0], {})
        v = make(10, 4, "0123456789abc\x1b[1;9H漢".encode())
        self.assertEqual(v._wrap_dump()[0], {})

    def test_wrap_on_the_last_row_below_a_region_marks_nothing(self):
        # the cursor does not leave the row: the line continues nowhere
        v = make(10, 4, b"\x1b[1;2r\x1b[4;1H0123456789abc")
        self.assertEqual(v._wrap_dump()[0], {})
        self.assertEqual(v.text()[3], "abc3456789")

    def test_marks_follow_the_rows_of_a_scroll_region(self):
        v = make(10, 6, b"\r\n\r\n0123456789abc\x1b[2;5r")
        self.assertEqual(v._wrap_dump()[0], {2: 10})
        for seq, want in ((b"\x1b[S", {1: 10}), (b"\x1b[T", {2: 10}),
                          (b"\x1b[2;1H\x1b[L", {3: 10}), (b"\x1b[M", {2: 10}),
                          (b"\x1b[5;1H\n", {1: 10}), (b"\x1b[2;1H\x1bM", {2: 10}),
                          (b"\x1b[1;1H\x1b[L", {2: 10}),      # outside the region
                          (b"\x1b[3;1H\x1b[M", {})):
            v.feed(seq)
            self.assertEqual(v._wrap_dump()[0], want, seq)
        v = make(10, 6, b"\r\n\r\n0123456789abc\x1b[2;5r\x1b[3T")
        self.assertEqual(v._wrap_dump()[0], {})         # it left the region
        v = make(10, 6, b"0123456789abc\x1b[2;5r\x1b[9S\x1b[9T")
        self.assertEqual(v._wrap_dump()[0], {0: 10})    # above the region

    def test_a_region_at_the_top_renumbers_the_rows_below_it(self):
        v = make(10, 6, b"\x1b[5;1H0123456789abc")
        self.assertEqual((v.top, v._wrap_dump()[0]), (0, {4: 10}))
        v.feed(b"\x1b[1;3r\x1b[S")
        self.assertEqual((v.top, v._wrap_dump()[0]), (1, {5: 10}))
        self.assertEqual(v.text_range(v.top + 4, 0, v.top + 5, MAX_COLS), "0123456789abc")
        v.feed(b"\x1b[2S")
        self.assertEqual((v.top, v._wrap_dump()[0]), (3, {7: 10}))
        # a wrapped line inside the region goes to the history whole
        v = make(10, 6, b"\x1b[1;3r\x1b[2;1H0123456789abc\x1b[5;1HBOTTOM789Zz\x1b[3S")
        self.assertEqual((v.top, v._wrap_dump()[0]), (3, {1: 10, 7: 10}))
        self.assertEqual(v.logical_lines(0, 3), [(0, 1, ""), (1, 2, "0123456789abc")])
        self.assertEqual(v.text_range(7, 0, 8, MAX_COLS), "BOTTOM789Zz")

    def test_the_alternate_screen_has_its_own_marks(self):
        v = make(10, 4, b"0123456789abc\x1b[?1049h")
        self.assertEqual(v._wrap_dump(), ({0: 10}, {}))
        v.feed(b"\x1b[2;1Halt screen text")
        self.assertEqual(v._wrap_dump(), ({0: 10}, {1: 10}))
        self.assertTrue(v.row_wrapped(1, screen=True))
        self.assertFalse(v.row_wrapped(0, screen=True))
        self.assertFalse(v.row_wrapped(4, screen=True))
        self.assertEqual(v.text_range(1, 0, 2, MAX_COLS, screen=True), "alt screen text")
        self.assertEqual(v.text_range(1, 4, 2, 2, screen=True), "screen t")
        self.assertEqual(whole(v, True), "\nalt screen text\n")
        # the lines of the main screen are read behind it
        self.assertTrue(v.row_wrapped(0))
        self.assertEqual(v.text_range(0, 0, 1, MAX_COLS), "0123456789abc")
        v.feed(b"\x1b[4;1H\n\n")            # the alternate screen scrolls
        self.assertEqual(v._wrap_dump(), ({0: 10}, {}))
        v.feed(b"\x1b[4;1Hmore than a row")
        self.assertEqual(v._wrap_dump(), ({0: 10}, {2: 10}))
        v.feed(b"\x1b[2J")
        self.assertEqual(v._wrap_dump(), ({0: 10}, {}))
        v.feed(b"wrapping again!\x1b[?1049l")
        self.assertEqual(v._wrap_dump(), ({0: 10}, None))
        self.assertEqual(whole(v, True), whole(v))
        self.assertEqual(whole(v), "0123456789abc\n\n")

    def test_resets(self):
        v = make(10, 3, b"0123456789abc\r\n\r\n\r\nABCDEFGHIJklm")
        self.assertEqual(v._wrap_dump()[0], {0: 10, 4: 10})
        v.feed(b"\x1b#8")
        self.assertEqual(v._wrap_dump()[0], {0: 10})
        v = make(10, 3, b"0123456789abc\r\n\r\n\r\nABCDEFGHIJklm\x1b[?1049hfull row and more\x1bc")
        self.assertEqual(v._wrap_dump(), ({0: 10}, None))
        self.assertEqual(v.history_text(), ["0123456789", "abc", ""])
        v.feed(b"ABCDEFGHIJklm\x1b[3J")
        self.assertEqual(v._wrap_dump()[0], {3: 10})
        self.assertEqual(whole(v), "ABCDEFGHIJklm\n")

    def test_rows_that_a_resize_moves_keep_their_marks(self):
        v = make(10, 5, b"0123456789abc\r\nx\r\ny\r\nz")
        v.resize(10, 3)
        self.assertEqual((v.top, v._wrap_dump()[0]), (2, {0: 10}))
        self.assertEqual(v.text_range(0, 0, 1, MAX_COLS), "0123456789abc")
        v.resize(10, 5)
        self.assertEqual((v.top, v._wrap_dump()[0]), (0, {0: 10}))
        self.assertEqual(whole(v), "0123456789abc\nx\ny\nz")
        # rows cut below the cursor are gone, and their marks
        v = make(10, 5, b"\x1b[4;1H0123456789abc\x1b[H")
        self.assertEqual(v._wrap_dump()[0], {3: 10})
        v.resize(10, 2)
        self.assertEqual(v._wrap_dump()[0], {})
        v.resize(10, 5)
        v.feed(b"\x1b[4;1Hx")
        self.assertEqual(v._wrap_dump()[0], {})
        # the alternate screen loses rows at the top
        v = make(10, 5, b"\x1b[?1049h\x1b[4;1H0123456789abc")
        self.assertEqual(v._wrap_dump()[1], {3: 10})
        v.resize(10, 3)
        self.assertEqual(v._wrap_dump()[1], {1: 10})
        self.assertEqual(whole(v, True), "\n0123456789abc")
        v.resize(10, 1)
        self.assertEqual(v._wrap_dump()[1], {})

    def test_a_wrapped_row_is_read_at_the_width_it_wrapped_at(self):
        v = make(10, 4, b"01234 6   abc\r\nnext")
        self.assertEqual(whole(v), "01234 6   abc\nnext\n")
        v.resize(6, 4)                      # the cells beyond the width stay
        self.assertEqual(v.text()[0], "01234 ")
        self.assertEqual(whole(v), "01234 6   abc\nnext\n")
        v.resize(20, 4)
        self.assertEqual(whole(v), "01234 6   abc\nnext\n")
        v.feed(b"\r\n" * 6)
        self.assertEqual(v.history_text(0, 2), ["01234 6", "abc"])
        self.assertEqual(v.text_range(0, 0, 2, MAX_COLS), "01234 6   abc\nnext")
        # an unwrapped row of the screen is read up to the pane width
        v = make(10, 3, b"0123456789\r\nab")
        v.resize(4, 3)
        self.assertEqual(whole(v), "0123\nab\n")


class TestTextRange(unittest.TestCase):
    def check(self, v):
        self.assertEqual(v.text_range(0, 0, 4, MAX_COLS), "before\n" + LINE + "\nafter")
        self.assertEqual(v.text_range(1, 0, 3, MAX_COLS), LINE)
        self.assertEqual(v.text_range(1, 150, 3, 50), LINE[150:450])
        self.assertEqual(v.text_range(0, 3, 1, 3), "ore\n" + LINE[:3])
        self.assertEqual(v.logical_lines(0, 5),
                         [(0, 1, "before"), (1, 3, LINE), (4, 1, "after")])
        self.assertEqual(v.logical_lines(2, 2), [(2, 2, LINE[200:])])
        self.assertEqual([v.row_wrapped(n) for n in range(5)],
                         [False, True, True, False, False])
        # the rows one by one are what they were
        got = v.lines(0, 5)
        self.assertEqual(got[0], 0)
        self.assertEqual(["".join(r[0][:200]).rstrip(" ") for r in got[1]],
                         ["before", LINE[:200], LINE[200:400], LINE[400:], "after"])

    def test_a_500_character_line_comes_back_as_one_line_from_every_tier(self):
        for bulk in (True, False):
            v = Vt(200, 60, warm_rows=100)
            v.bulk = bulk
            v.feed(("before\r\n" + LINE + "\r\nafter").encode())
            self.assertEqual((v.top, v._wrap_dump()), (0, ({1: 200, 2: 200}, None)))
            with self.subTest("hot grid", bulk=bulk):
                self.check(v)
                self.check(Vt.from_snapshot(v.snapshot()))
            v.feed(b"\r\n" + b"filler\r\n" * 200)
            st = v.history_stats()
            self.assertEqual((st["cold_rows"], v.top), (0, 146))
            self.assertEqual(v._wm, {1: 200, 2: 200})
            with self.subTest("warm tier", bulk=bulk):
                self.check(v)
                self.assertEqual(v.history_text(0, 5), ["before", LINE[:200], LINE[200:400],
                                                        LINE[400:], "after"])
                self.check(Vt.from_snapshot(v.snapshot()))
            v.set_history(warm_rows=10)
            settle(v)
            st = v.history_stats()
            self.assertEqual((st["raw_blocks"], st["warm_rows"] <= 26, v._hfirst > 4),
                             (0, True, True))
            self.assertEqual((v._wm, v._cold[0][2][:4]), ({}, vh.ZIP))
            with self.subTest("cold block", bulk=bulk):
                self.check(v)
                self.assertEqual(v.history_text(1, 3), [LINE[:200], LINE[200:400], LINE[400:]])
                w = Vt.from_snapshot(v.snapshot())
                self.check(w)
                self.assertEqual(w._wrap_dump(), v._wrap_dump())
                w.restore(w.snapshot())
                self.check(w)

    @python_paths
    def test_a_long_line_in_a_flood_takes_the_bulk_path_and_is_marked(self):
        stream = ("".join("line %d\r\n" % i for i in range(100)) + LINE + "\r\n"
                  + LINE[:400] + "\r\n" + "".join("more %d\r\n" % i for i in range(100)))
        got = []
        for bulk in (True, False):
            v = Vt(200, 60)
            v.bulk = bulk
            calls = []
            orig = v._bulk
            v._bulk = lambda ls: (calls.append(len(ls)), orig(ls))[1]
            v.feed(stream.encode())
            self.assertEqual(calls, [202] if bulk else [])
            self.assertEqual(v._wrap_dump()[0], {100: 200, 101: 200, 103: 200})
            self.assertEqual(v.logical_lines(99, 6),
                             [(99, 1, "line 99"), (100, 3, LINE), (103, 2, LINE[:400])])
            got.append((v._wrap_dump(), whole(v)))
        self.assertEqual(got[0], got[1])

    def test_a_spilled_block_carries_its_marks(self):
        spill = []
        v = Vt(200, 20, history_limit=50, warm_rows=5,
               on_spill=lambda first, n, blk: spill.append((first, n, blk)))
        v.feed(("before\r\n" + LINE + "\r\nafter\r\n").encode())
        for _ in range(4):
            v.feed(b"filler\r\n" * 300)
        self.assertTrue(spill)
        first, n, blk = spill[0]
        self.assertEqual((first, blk[:4]), (0, vh.ZIP))
        got_first, rows, _styles, _links, wraps = vh.decode_block_wraps(blk)
        self.assertEqual((got_first, wraps), (0, {1: 200, 2: 200}))
        self.assertEqual(vh.decode_block(blk), (got_first, rows, _styles, _links))
        self.assertEqual(vh.block_info(blk), (0, n))
        # read with the block alone: no pane
        text = "".join(vtmod.row_text(t, wraps.get(i, 0)) + ("" if i in wraps else "\n")
                       for i, (t, _r) in enumerate(rows[:5]))
        self.assertEqual(text, "before\n" + LINE + "\nafter\n")
        self.assertFalse(v.row_wrapped(1))          # the line left the memory
        self.assertEqual(v._wm, {})

    def test_columns(self):
        v = make(10, 4, b"0123456789abcde\r\nxy  \r\n  z")
        for top in (0, 6):
            self.assertEqual(v.top, top)
            self.assertEqual(v.text_range(0, 0, 3, 99), "0123456789abcde\nxy\n  z")
            self.assertEqual(v.text_range(0, 8, 1, 2), "89ab")
            self.assertEqual(v.text_range(0, 3, 0, 6), "345")
            self.assertEqual(v.text_range(0, 3, 0, 99), "3456789")
            self.assertEqual(v.text_range(1, 3, 2, 1), "de\nx")
            self.assertEqual(v.text_range(1, 3, 1, 99), "de")
            self.assertEqual(v.text_range(1, 5, 1, 99), "")
            self.assertEqual(v.text_range(2, 0, 2, 4), "xy")    # blanks after the text
            self.assertEqual(v.text_range(3, 0, 3, 2), "  ")    # blanks before it
            self.assertEqual(v.text_range(2, 5, 3, 1), "\n ")
            self.assertEqual(v.text_range(1, 0, 0, 5), "")
            self.assertEqual(v.text_range(1, 4, 1, 4), "")
            self.assertEqual(v.text_range(1, 4, 1, 3), "")
            self.assertEqual(v.text_range(0, -3, 0, 2), "01")
            self.assertEqual(v.text_range(0, 0, 1, -1), "0123456789")
            self.assertEqual(v.text_range(0, 0, 1, 0), "0123456789")
            self.assertEqual(v.text_range(-5, 3, 3, 99), "0123456789abcde\nxy\n  z")
            if not top:
                v.feed(b"\r\n" * 6)         # the same from the history
        self.assertEqual(v.text_range(0, 0, 99, 0), "0123456789abcde\nxy\n  z" + "\n" * 6)
        self.assertEqual(v.text_range(99, 0, 100, 5), "")
        self.assertEqual(v.text_range(-9, 0, -1, 5), "")
        v = make(10, 4, b"0123456789abcde\r\nxy", history_limit=0)
        v.feed(b"\r\n" * 6)
        self.assertEqual((v.history_first, whole(v), v._wrap_dump()[0]), (5, "\n\n\n", {}))
        self.assertFalse(v.row_wrapped(0))          # not a line of the history

    def test_blanks_at_a_wrap_are_part_of_the_line(self):
        v = make(10, 4, b"0123456   abc  \r\nnext", warm_rows=0)
        self.assertEqual(whole(v), "0123456   abc\nnext\n")
        v.feed(b"\r\n" * 30)
        settle(v)
        self.assertEqual(v.history_stats()["warm_rows"], 0)
        self.assertEqual(v.text_range(0, 0, 2, MAX_COLS), "0123456   abc\nnext")
        self.assertEqual(v.text_range(0, 8, 1, 1), "  a")
        self.assertEqual(v.history_text(0, 3), ["0123456", "abc", "next"])
        self.assertEqual(v.logical_lines(0, 3), [(0, 2, "0123456   abc"), (2, 1, "next")])

    def test_wide_glyphs_and_clusters(self):
        v = make(10, 4, "ab漢字cd漢字漢字x\r\n\u00e9e\u0301 \U0001F1E9\U0001F1EA!".encode())
        for _ in range(2):
            self.assertEqual(v._wrap_dump()[0], {0: 10})
            self.assertEqual(v.text_range(0, 0, 2, 99),
                             "ab漢字cd漢字漢字x\n\u00e9e\u0301 \U0001F1E9\U0001F1EA!")
            self.assertEqual(v.text_range(0, 2, 0, 3), "漢")    # its first cell
            self.assertEqual(v.text_range(0, 3, 0, 4), "漢")    # its second cell
            self.assertEqual(v.text_range(0, 3, 0, 5), "漢字")
            self.assertEqual(v.text_range(0, 4, 0, 6), "字")
            self.assertEqual(v.text_range(0, 9, 1, 2), "漢字")
            self.assertEqual(v.text_range(0, 9, 1, 3), "漢字漢")
            self.assertEqual(v.text_range(2, 1, 2, 2), "e\u0301")
            self.assertEqual(v.text_range(2, 3, 2, 99), "\U0001F1E9\U0001F1EA!")
            self.assertEqual(v.text_range(2, 4, 2, 5), "\U0001F1E9\U0001F1EA")
            v.feed(b"\r\n" * 6)
        v = make(6, 3, "ab漢字\r\ncd".encode())
        v.resize(3, 3)                      # the wide glyph is cut: a blank
        self.assertEqual(v.text_range(0, 0, 1, 99), "ab\ncd")
        self.assertEqual(v.text_range(0, 2, 0, 3), "")
        v = make(6, 3, "ab漢字cd".encode())   # a wrapped row: as it wrapped
        v.resize(3, 3)
        self.assertEqual(v.text_range(0, 0, 1, 99), "ab漢字cd")

    def test_logical_lines(self):
        v = make(10, 3, b"one\r\n0123456789abcdefghijKLM\r\n\r\ntwo")
        self.assertEqual(v.top, 3)
        want = [(0, 1, "one"), (1, 3, "0123456789abcdefghijKLM"), (4, 1, ""), (5, 1, "two")]
        self.assertEqual(v.logical_lines(), want)
        self.assertEqual(v.logical_lines(0, 99), want)
        self.assertEqual(v.logical_lines(count=4), want[:2])
        self.assertEqual(v.logical_lines(4), want[2:])
        self.assertEqual(v.logical_lines(-9, 10), want[:1])
        self.assertEqual(v.logical_lines(2, 1), [(2, 1, "abcdefghij")])
        self.assertEqual(v.logical_lines(2, 3), [(2, 2, "abcdefghijKLM"), (4, 1, "")])
        self.assertEqual(v.logical_lines(5, 0), [])
        self.assertEqual(v.logical_lines(9, 5), [])
        self.assertEqual("\n".join(t for _n, _k, t in want), whole(v))

    def test_history_text_and_rows_are_what_they_were(self):
        v = make(10, 3, b"0123456   abc\r\n" * 5)
        self.assertEqual(v.history_text(), ["0123456", "abc"] * 4)
        self.assertEqual(["".join(r[0]) for r in v.history_rows(0, 2)],
                         ["0123456   ", "abc       "])
        self.assertEqual([t for _n, texts in v.history_chunks() for t in texts],
                         ["0123456", "abc"] * 4)


class TestOldData(unittest.TestCase):
    def test_a_block_from_before_the_marks_decodes(self):
        blk = base64.b64decode(OLD_BLOCK)
        first, rows, styles, links, wraps = vh.decode_block_wraps(blk)
        self.assertEqual((first, len(rows), wraps), (0, 23, {}))
        self.assertEqual([t for t, _r in rows[:4]], ["abcdefgh", "ijklmnop", "qrst", "line 0"])
        self.assertEqual(styles[1], (vtmod.COLOR_INDEX | 1, 0, 0, 0, 0))
        self.assertEqual(vh.decode_block(blk), (first, rows, styles, links))
        self.assertEqual(vh.block_info(blk), (0, 23))

    def test_a_snapshot_from_before_the_marks_restores(self):
        v = Vt.from_snapshot(base64.b64decode(OLD_SNAPSHOT))
        self.assertEqual((v.cols, v.rows, v.top, v.history_first), (8, 3, 35, 23))
        self.assertEqual(v.text(), ["ng enoug", "h to wra", "p       "])
        self.assertEqual(v.history_text(), ["line %d" % i for i in range(20, 30)]
                         + ["漢字 wid", "e and lo"])
        self.assertEqual(v._wrap_dump(), ({}, None))
        self.assertEqual(v.text_range(33, 0, 37, MAX_COLS),
                         "漢字 wid\ne and lo\nng enoug\nh to wra\np")
        v.feed(b" and it goes on")
        self.assertEqual(v.logical_lines(37, 2), [(37, 2, "p and it goes on")])
        w = Vt.from_snapshot(v.snapshot())
        self.assertEqual(w._wrap_dump(), v._wrap_dump())
        self.assertTrue(w._wrap_dump()[0])

    def test_marks_of_a_snapshot_that_cannot_be_are_dropped(self):
        import json
        import struct
        import zlib
        v = make(10, 3, b"0123456789abc\r\n" * 4 + b"\x1b[?1049hfull row and more")
        self.assertEqual(v._wrap_dump(), ({0: 10, 2: 10, 4: 10, 6: 10}, {1: 10}))
        body = zlib.decompress(v.snapshot()[4:])
        n = struct.unpack_from("<I", body)[0]
        meta = json.loads(body[4:4 + n].decode("utf-8"))
        self.assertEqual(meta["wrap"], [[0, 10], [2, 10], [4, 10], [6, 10]])
        self.assertEqual(meta["awrap"], [[1, 10]])

        def snap(**change):
            m = dict(meta, **change)
            head = json.dumps(m).encode("utf-8")
            return b"CVS1" + zlib.compress(struct.pack("<I", len(head)) + head + body[4 + n:])
        w = Vt.from_snapshot(snap(wrap=[[-1, 10], [2, 0], [4, 99999], [6, 10], [99, 10]],
                                  awrap=[[0, 10], [3, 10], [1, -1]]))
        self.assertEqual(w._wrap_dump(), ({6: 10}, {0: 10}))
        for bad in ({"wrap": 5}, {"wrap": [[1]]}, {"awrap": [["x", 2]]}, {"wrap": [3]}):
            with self.assertRaises(ValueError):
                Vt.from_snapshot(snap(**bad))
        del meta["wrap"], meta["awrap"]
        self.assertEqual(Vt.from_snapshot(snap())._wrap_dump(), ({}, {}))


class TestBlockWraps(unittest.TestCase):
    TEXTS = ["a" * 80, "b" * 80, "c", "", "d" * 80, "e"]

    def pack(self, wraps=None, first=1000):
        return vh.pack_block(first, self.TEXTS, [b""] * 6, [(0, 0, 0, 0, 0)], [""], wraps)

    def test_a_block_without_wrapped_rows_is_the_old_block(self):
        old = self.pack()
        self.assertEqual(old[:4], vh.RAW)
        self.assertEqual(self.pack({}), old)
        self.assertEqual(self.pack({999: 80, 1006: 80, 5: 80}), old)    # other lines
        self.assertEqual(vh.decode_block_wraps(old)[4], {})
        k, data = vh.make_block(1000, self.TEXTS, [b""] * 6, [(0, 0, 0, 0, 0)], [""], 6)
        self.assertEqual((k, data), (6, old))

    def test_round_trip(self):
        marks = {1000: 80, 1001: 80, 1004: 79, 7: 1, 2000: 5}
        for wraps in (marks, dict((n, 80) for n in range(0, 5000))):
            raw = self.pack(wraps)
            self.assertEqual(raw[:4], vh.RAW2)
            want = dict((n - 1000, w) for n, w in wraps.items() if 1000 <= n < 1006)
            for data in (raw, vh.compress_block(raw)):
                first, rows, styles, links, got = vh.decode_block_wraps(data)
                self.assertEqual((first, got), (1000, want))
                self.assertEqual([t for t, _r in rows], self.TEXTS)
                self.assertEqual(vh.decode_block(data), (first, rows, styles, links))
                self.assertEqual(vh.decode_block(data), vh.decode_block(self.pack()))
                self.assertEqual(vh.block_info(data), (1000, 6))
        k, data = vh.make_block(1000, self.TEXTS, [b""] * 6, [(0, 0, 0, 0, 0)], [""], 4, marks)
        self.assertEqual((k, vh.decode_block_wraps(data)[4]), (4, {0: 80, 1: 80}))

    def test_damaged_wraps_raise_value_error_only(self):
        raw = self.pack({1000: 80, 1001: 80, 1004: 79})
        plain = self.pack()
        tail = raw[len(plain):]
        self.assertEqual(len(tail), 4 + 3 * 8)
        for data in (raw, vh.compress_block(raw)):
            for cut in range(len(data)):
                with self.assertRaises(ValueError):
                    vh.decode_block_wraps(data[:cut])
        head = vh.RAW2 + plain[4:]

        def u32(*values):
            return b"".join(v.to_bytes(4, "little") for v in values)
        for bad in (b"", u32(0, 0), u32(1), u32(2, 0, 80), u32(1, 6, 80), u32(1, 0, 0),
                    u32(2, 1, 80, 1, 80), u32(2, 3, 80, 2, 80), u32(1, 0, 80) + b"\0",
                    u32(1, 0, 80, 0, 0)):
            with self.assertRaises(ValueError):
                vh.decode_block_wraps(head + bad)
        self.assertEqual(vh.decode_block_wraps(head + u32(0))[4], {})
        with self.assertRaises(ValueError):
            vh.decode_block_wraps(plain + tail)         # "CVB1" has no section
        rng = random.Random(39)
        for _ in range(500):
            bad = bytearray(raw)
            for _ in range(rng.randrange(1, 4)):
                bad[rng.randrange(len(bad))] = rng.randrange(256)
            try:
                vh.decode_block_wraps(bytes(bad))
            except ValueError:
                pass


def random_stream(rng, cols, rows):
    """Text that wraps, line ends, and the operations that move, erase or
    renumber rows."""
    out = []
    for _ in range(rng.randrange(5, 60)):
        kind = rng.random()
        if kind < 0.45:
            n = rng.choice((1, 3, cols - 1, cols, cols + 1, 2 * cols + 3, 3 * cols))
            out.append("".join(rng.choice("abcXYZ 019.-") for _ in range(max(1, n))))
        elif kind < 0.50:
            out.append(rng.choice(("漢字", "é", "é", "\U0001F600", "──│"))
                       * rng.randrange(1, cols + 2))
        elif kind < 0.70:
            out.append(rng.choice(("\r\n", "\r\n", "\n", "\r", "\r\n\r\n")))
        elif kind < 0.80:
            out.append("\x1b[%d;%dH" % (rng.randrange(1, rows + 2), rng.randrange(1, cols + 2)))
        elif kind < 0.90:
            out.append(rng.choice((
                "\x1b[K", "\x1b[1K", "\x1b[2K", "\x1b[J", "\x1b[1J", "\x1b[2J", "\x1b[3J",
                "\x1b[%dX" % rng.randrange(1, cols + 2), "\x1b[%dP" % rng.randrange(1, 4),
                "\x1b[%d@" % rng.randrange(1, 4), "\x1b[%db" % rng.randrange(1, 2 * cols))))
        elif kind < 0.97:
            out.append(rng.choice((
                "\x1b[%dS" % rng.randrange(1, 4), "\x1b[%dT" % rng.randrange(1, 4),
                "\x1b[%dL" % rng.randrange(1, 4), "\x1b[%dM" % rng.randrange(1, 4),
                "\x1bM", "\x1bD", "\x1bE",
                "\x1b[%d;%dr" % (rng.randrange(1, rows + 1), rng.randrange(1, rows + 2)),
                "\x1b[r", "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l", "\x1b[?6h", "\x1b[?6l")))
        else:
            out.append(rng.choice(("\x1b[?1049h", "\x1b[?1049l", "\x1b[?47h", "\x1b[?47l",
                                   "\x1b#8", "\x1bc", "\x1b7", "\x1b8")))
    return "".join(out)


def check_marks(test, v, note):
    """Marks only on lines that exist."""
    lo, hi = v._hfirst, v.top + v.rows
    for n, w in v._wm.items():
        test.assertTrue(lo <= n < hi and 0 < w <= MAX_COLS, note)
    if v._alt is None:
        test.assertIsNone(v._wa, note)
        test.assertEqual(v._wr, v._wm, note)
        if type(v) is PyVt:             # (the Rust emulator gives copies)
            test.assertIs(v._wr, v._wm, note)
    else:
        test.assertEqual(v._wr, v._wa, note)
        if type(v) is PyVt:
            test.assertIs(v._wr, v._wa, note)
        for y, w in v._wa.items():
            test.assertTrue(0 <= y < v.rows and 0 < w <= MAX_COLS, note)
    for r in v._rows:
        test.assertEqual(len(r), 3, note)


def reading(v):
    """What the marks give a reader, whatever tier a line is in."""
    return (v._wrap_dump(), whole(v), whole(v, True), v.logical_lines(),
            [v.row_wrapped(n) for n in range(v.history_first, v.top + v.rows)])


class TestFuzz(unittest.TestCase):
    def test_plain_lines_come_back_as_they_were_fed(self):
        rng = random.Random(3909)
        for case in range(4000 if FULL else 400):
            cols = rng.choice((1, 2, 5, 8, 13, 40))
            rows = rng.choice((1, 2, 3, 5, 8))
            fed = []
            for _ in range(rng.randrange(1, 40)):
                n = rng.choice((0, 1, cols - 1, cols, cols + 1, 2 * cols, 3 * cols + 2,
                                rng.randrange(0, 5 * cols + 1)))
                fed.append("".join(rng.choice("abcXYZ 019.-") for _ in range(n)))
            v = Vt(cols, rows, history_limit=100000, warm_rows=rng.choice((0, 2, 2000)))
            v.bulk = rng.random() < 0.6
            stream = "".join(t + "\r\n" for t in fed).encode()
            i = 0
            while i < len(stream):
                k = rng.choice((1, 2, 5, 17, 64, 200, 4000))
                v.feed(stream[i:i + k])
                i += k
            if rng.random() < 0.5:
                settle(v)
            if rng.random() < 0.3:
                v = Vt.from_snapshot(v.snapshot())
            want = [pieces(t, cols) for t in fed]
            got = v.logical_lines()
            note = "case %d: %dx%d %r" % (case, cols, rows, fed)
            self.assertEqual([t for _n, _k, t in got[:len(fed)]], want, note)
            self.assertEqual([k for _n, k, _t in got[:len(fed)]],
                             [max(1, -(-len(t) // cols)) for t in fed], note)
            self.assertEqual(set(t for _n, _k, t in got[len(fed):]), set([""]), note)
            self.assertEqual(got[0][0], 0, note)
            self.assertEqual(sum(k for _n, k, _t in got), v.top + v.rows, note)
            self.assertEqual(whole(v), "\n".join(t for _n, _k, t in got), note)
            check_marks(self, v, note)

    def test_marks_do_not_depend_on_tier_chunking_or_snapshots(self):
        rng = random.Random(20261212)
        for case in range(3000 if FULL else 300):
            cols = rng.choice((2, 5, 8, 13))
            rows = rng.choice((2, 3, 5, 8))
            limit = rng.choice((0, 7, 100000))
            a = Vt(cols, rows, history_limit=limit, warm_rows=2000)
            b = Vt(cols, rows, history_limit=limit, warm_rows=0)
            b.bulk = False
            for step in range(rng.randrange(1, 6)):
                stream = random_stream(rng, a.cols, a.rows).encode()
                note = "case %d step %d: %dx%d %r" % (case, step, a.cols, a.rows, stream)
                a.feed(stream)
                i = 0
                while i < len(stream):
                    k = rng.choice((1, 2, 5, 17, 64))
                    b.feed(stream[i:i + k])
                    i += k
                    if rng.random() < 0.2:
                        b.housekeep()
                if rng.random() < 0.3:      # between whole sequences
                    b = Vt.from_snapshot(b.snapshot())
                check_marks(self, a, note)
                check_marks(self, b, note)
                self.assertEqual(reading(a), reading(b), note)
                if rng.random() < 0.3:
                    # not taller: only warm rows come back to a taller pane
                    size = (rng.choice((2, 5, 8, 13)),
                            rng.choice([n for n in (2, 3, 5, 8) if n <= a.rows]))
                    a.resize(*size)
                    b.resize(*size)
                    note += " resized to %r" % (size,)
                    check_marks(self, a, note)
                    check_marks(self, b, note)
                    self.assertEqual(a._wrap_dump(), b._wrap_dump(), note)


if __name__ == "__main__":
    unittest.main()
