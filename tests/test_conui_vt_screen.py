"""
Screen operations of the terminal emulator (console_ui/vt.py, conmux plan
U3.2): cursor moves, erase, insert and delete, scroll regions, autowrap with
the pending wrap, tabs, character sets, the alternate screen, resize without
reflow. The cases are those of xterm's ctlseqs and of vttest menus 1
(cursor movements), 2 (screen features) and 8 (insert / delete), which
needs a person at a terminal and is covered here instead.

The bulk scroll path and the run path must end on the same grid, history
and cursor for any chunking of plain text (fuzzed, fixed seed).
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
from test_conui_vt_parser import SEQUENCES  # noqa: E402

FULL = os.environ.get("CONUI_FUZZ", "") == "full"


def lines(v):
    return [t.rstrip(" ") for t in v.text()]


def make(cols=10, rows=4, data=None, **kw):
    v = Vt(cols, rows, **kw)
    if data is not None:
        v.feed(data)
    return v


def dump(v):
    """Everything a client or a later feed can see."""
    grids = []
    for grid in (v._main, v._alt):
        if grid is None:
            grids.append(None)
        else:
            grids.append([(list(r[0]), r[1].tolist()) for r in grid])
    return {
        "size": (v.cols, v.rows), "grids": grids,
        "cursor": (v.cx, v.cy, v._wrap), "top": v.top,
        "history": v._hist_dump(), "first": v.history_first,
        "region": (v._top, v._bot), "tabs": list(v._tabs),
        "modes": v.modes.as_dict(), "pen": v.styles[v._sid],
        "charsets": (v._gset[0] is None, v._gset[1] is None, v._gl),
        "styles": [[v.styles[i] for i in r[1]] for r in v._rows],
        "wraps": v._wrap_dump(),
    }


def bg_pen(v, index=4):
    v._set_pen(v._intern_style((0, COLOR_INDEX | index, 0, 0, 0)))
    return v._sid


class TestCursor(unittest.TestCase):
    def test_relative_moves_clamp_at_the_edges(self):
        v = make(10, 4)
        v.feed(b"\x1b[3;5H")
        self.assertEqual(v.cursor()[:2], (4, 2))
        v.feed(b"\x1b[A")
        self.assertEqual(v.cursor()[:2], (4, 1))
        v.feed(b"\x1b[99A")
        self.assertEqual(v.cursor()[:2], (4, 0))
        v.feed(b"\x1b[2B")
        self.assertEqual(v.cursor()[:2], (4, 2))
        v.feed(b"\x1b[99B")
        self.assertEqual(v.cursor()[:2], (4, 3))
        v.feed(b"\x1b[3C")
        self.assertEqual(v.cursor()[:2], (7, 3))
        v.feed(b"\x1b[99C")
        self.assertEqual(v.cursor()[:2], (9, 3))
        v.feed(b"\x1b[4D")
        self.assertEqual(v.cursor()[:2], (5, 3))
        v.feed(b"\x1b[99D")
        self.assertEqual(v.cursor()[:2], (0, 3))
        v.feed(b"\x1b[0C\x1b[0A")       # 0 counts as 1
        self.assertEqual(v.cursor()[:2], (1, 2))

    def test_absolute_moves(self):
        v = make(10, 4)
        for seq, want in ((b"\x1b[2;3H", (2, 1)), (b"\x1b[H", (0, 0)),
                          (b"\x1b[4;10f", (9, 3)), (b"\x1b[99;99H", (9, 3)),
                          (b"\x1b[;5H", (4, 0)), (b"\x1b[3H", (0, 2)),
                          (b"\x1b[7G", (6, 2)), (b"\x1b[99G", (9, 2)),
                          (b"\x1b[2`", (1, 2)), (b"\x1b[4d", (1, 3)),
                          (b"\x1b[1d", (1, 0)), (b"\x1b[2a", (3, 0)),
                          (b"\x1b[2e", (3, 2))):
            v.feed(seq)
            self.assertEqual(v.cursor()[:2], want, seq)

    def test_next_and_previous_line(self):
        v = make(10, 5, b"\x1b[3;6H\x1b[E")
        self.assertEqual(v.cursor()[:2], (0, 3))
        v.feed(b"\x1b[5C\x1b[2F")
        self.assertEqual(v.cursor()[:2], (0, 1))

    def test_c0_controls(self):
        v = make(10, 4, b"abc\x08\x08X\rY\n\x0bZ\x0c")
        self.assertEqual(lines(v), ["YXc", "", " Z", ""])
        self.assertEqual(v.cursor()[:2], (2, 3))
        v.feed(b"\x08\x08\x08\x08")
        self.assertEqual(v.cursor()[:2], (0, 3))

    def test_index_reverse_index_next_line(self):
        v = make(10, 3, b"a\x1bDb\x1bEc\x1bMd")
        self.assertEqual(lines(v), ["a", " d", "c"])
        v = make(10, 3, b"1\r\n2\r\n3\x1b[H\x1bM")        # RI at the top scrolls down
        self.assertEqual(lines(v), ["", "1", "2"])
        self.assertEqual(v.history_text(), [])
        v = make(10, 3, b"1\r\n2\r\n3\x1bD")                # IND at the bottom scrolls up
        self.assertEqual(lines(v), ["2", "3", ""])
        self.assertEqual(v.history_text(), ["1"])

    def test_tabs(self):
        v = make(30, 2, b"\tA\tB\x1b[2IC")
        self.assertEqual(v.text()[0].rstrip(), " " * 8 + "A" + " " * 7 + "B" + " " * 12 + "C")
        v.feed(b"\x1b[Z")
        self.assertEqual(v.cx, 24)
        v.feed(b"\x1b[2Z")
        self.assertEqual(v.cx, 8)
        v.feed(b"\x1b[9Z")
        self.assertEqual(v.cx, 0)
        v.feed(b"\t\t\t\t\t\t")
        self.assertEqual(v.cx, 29)

    def test_tab_stops_set_and_cleared(self):
        v = make(30, 2, b"\x1b[3g\x1b[1;4H\x1bH\x1b[1;11H\x1bH\r\tA\tB\tC")
        self.assertEqual(v.text()[0].rstrip(), "   A      B" + " " * 18 + "C")
        v.feed(b"\x1b[1;4H\x1b[g\r\tD")
        self.assertEqual(v.text()[0][10], "D")
        v.feed(b"\x1b[1;4H\x1b[0g\x1bH\x1bH")       # twice: still one stop
        self.assertEqual(v._tabs, [3, 10])


class TestWrap(unittest.TestCase):
    def test_pending_wrap(self):
        v = make(5, 3, b"abcde")
        self.assertEqual(v.cursor()[:2], (4, 0))
        self.assertTrue(v._wrap)
        v.feed(b"f")
        self.assertEqual(lines(v), ["abcde", "f", ""])
        self.assertEqual(v.cursor()[:2], (1, 1))

    def test_cr_and_moves_cancel_the_pending_wrap(self):
        v = make(5, 3, b"abcde\rX")
        self.assertEqual(lines(v), ["Xbcde", "", ""])
        v = make(5, 3, b"abcde\x1b[DX")
        self.assertEqual(lines(v), ["abcXe", "", ""])
        v = make(5, 3, b"abcde\x08X")
        self.assertEqual(lines(v), ["abcXe", "", ""])
        v = make(5, 3, b"abcde\x1b[1;5HX")
        self.assertEqual(lines(v), ["abcdX", "", ""])
        self.assertTrue(v._wrap)

    def test_long_run_wraps_and_scrolls(self):
        v = make(4, 2, b"abcdefghijkl")
        self.assertEqual(lines(v), ["efgh", "ijkl"])
        self.assertEqual(v.history_text(), ["abcd"])
        self.assertEqual(v.top, 1)
        v.feed(b"m")
        self.assertEqual(lines(v), ["ijkl", "m"])

    def test_no_autowrap_overwrites_the_last_column(self):
        v = make(5, 2, b"\x1b[?7labcdefgh")
        self.assertEqual(lines(v), ["abcdh", ""])
        self.assertEqual(v.cursor()[:2], (4, 0))
        self.assertFalse(v._wrap)
        v.feed(b"\x1b[?7hXY")
        self.assertEqual(lines(v), ["abcdX", "Y"])

    def test_wrap_inside_a_scroll_region(self):
        v = make(4, 4, b"T\r\n\x1b[2;3r\x1b[2;1Habcdefghijkl")
        self.assertEqual(lines(v), ["T", "efgh", "ijkl", ""])
        self.assertEqual(v.history_text(), [])


class TestErase(unittest.TestCase):
    def setUp(self):
        self.v = make(6, 3, b"111111\r\n222222\r\n333333\x1b[2;3H")

    def test_el(self):
        v = self.v
        v.feed(b"\x1b[K")
        self.assertEqual(lines(v), ["111111", "22", "333333"])
        v.feed(b"\x1b[3;3H\x1b[1K")
        self.assertEqual(v.text()[2], "   333")
        v.feed(b"\x1b[1;4H\x1b[2K")
        self.assertEqual(lines(v), ["", "22", "   333"])
        self.assertEqual(v.cursor()[:2], (3, 0))

    def test_ed_below_above_all(self):
        v = self.v
        v.feed(b"\x1b[J")
        self.assertEqual(lines(v), ["111111", "22", ""])
        v = make(6, 3, b"111111\r\n222222\r\n333333\x1b[2;3H\x1b[1J")
        self.assertEqual(v.text(), ["      ", "   222", "333333"])
        v.feed(b"\x1b[2J")
        self.assertEqual(lines(v), ["", "", ""])
        self.assertEqual(v.cursor()[:2], (2, 1))

    def test_ed_3_clears_the_history(self):
        v = make(6, 2, b"a\r\nb\r\nc\r\nd")
        self.assertEqual(v.history_text(), ["a", "b"])
        epoch = v.epoch
        v.feed(b"\x1b[3J")
        self.assertEqual(v.history_text(), [])
        self.assertEqual(v.history_first, v.top)
        self.assertEqual(v.top, 2)
        self.assertEqual(lines(v), ["c", "d"])
        self.assertEqual(v.epoch, epoch + 1)

    def test_ech(self):
        v = self.v
        v.feed(b"\x1b[2X")
        self.assertEqual(v.text()[1], "22  22")
        v.feed(b"\x1b[99X")
        self.assertEqual(v.text()[1], "22    ")
        self.assertEqual(v.cursor()[:2], (2, 1))

    def test_erase_uses_the_background_of_the_pen(self):
        v = self.v
        sid = bg_pen(v)
        v.feed(b"\x1b[K")
        self.assertEqual(v._rows[1][1].tolist(), [0, 0, sid, sid, sid, sid])
        v.feed(b"\x1b[3;1H\x1b[2X")
        self.assertEqual(v._rows[2][1].tolist(), [sid, sid, 0, 0, 0, 0])
        v.feed(b"\x1b[1;1H\x1b[2K")
        self.assertEqual(v._rows[0][1].tolist(), [sid] * 6)
        v.feed(b"\x1b[2J")
        self.assertEqual([r[1].tolist() for r in v._rows], [[sid] * 6] * 3)

    def test_erased_cells_of_a_bold_pen_are_plain(self):
        v = make(6, 2)
        v._set_pen(v._intern_style((vtmod.COLOR_RGB | 0x102030, 0, vtmod.BOLD, 0, 0)))
        v.feed(b"ab\x1b[K")
        self.assertEqual(v._rows[0][1].tolist(), [v._sid, v._sid, 0, 0, 0, 0])


class TestInsertDelete(unittest.TestCase):
    def test_ich(self):
        v = make(8, 2, b"abcdefgh\x1b[1;3H\x1b[2@")
        self.assertEqual(v.text()[0], "ab  cdef")
        v.feed(b"\x1b[99@")
        self.assertEqual(v.text()[0], "ab      ")
        self.assertEqual(v.cursor()[:2], (2, 0))

    def test_dch(self):
        v = make(8, 2, b"abcdefgh\x1b[1;3H\x1b[2P")
        self.assertEqual(v.text()[0], "abefgh  ")
        v.feed(b"\x1b[99P")
        self.assertEqual(v.text()[0], "ab      ")

    def test_il_dl(self):
        v = make(4, 4, b"1\r\n2\r\n3\r\n4\x1b[2;3H\x1b[L")
        self.assertEqual(lines(v), ["1", "", "2", "3"])
        self.assertEqual(v.cursor()[:2], (0, 1))
        v.feed(b"\x1b[2M")
        self.assertEqual(lines(v), ["1", "3", "", ""])
        v.feed(b"\x1b[99L")
        self.assertEqual(lines(v), ["1", "", "", ""])
        self.assertEqual(v.history_text(), [])

    def test_dl_on_the_first_row_does_not_reach_the_history(self):
        v = make(4, 3, b"1\r\n2\r\n3\x1b[H\x1b[M")
        self.assertEqual(lines(v), ["2", "3", ""])
        self.assertEqual(v.history_text(), [])
        self.assertEqual(v.top, 0)

    def test_il_dl_stay_inside_the_region(self):
        v = make(4, 5, b"1\r\n2\r\n3\r\n4\r\n5\x1b[2;4r\x1b[3;1H\x1b[L")
        self.assertEqual(lines(v), ["1", "2", "", "3", "5"])
        v.feed(b"\x1b[2;1H\x1b[M")
        self.assertEqual(lines(v), ["1", "", "3", "", "5"])
        v.feed(b"\x1b[5;1H\x1b[M\x1b[L")            # outside the region: nothing
        self.assertEqual(lines(v), ["1", "", "3", "", "5"])

    def test_su_sd(self):
        v = make(4, 4, b"1\r\n2\r\n3\r\n4\x1b[S")
        self.assertEqual(lines(v), ["2", "3", "4", ""])
        self.assertEqual(v.history_text(), ["1"])
        v.feed(b"\x1b[2T")
        self.assertEqual(lines(v), ["", "", "2", "3"])
        v.feed(b"\x1b[2;3r\x1b[S")
        self.assertEqual(lines(v), ["", "2", "", "3"])
        self.assertEqual(v.history_text(), ["1"])

    def test_rep(self):
        v = make(10, 2, b"ab\x1b[3b")
        self.assertEqual(lines(v)[0], "abbbb")
        v.feed(b"\x1b[b")
        self.assertEqual(lines(v)[0], "abbbbb")
        v = make(4, 2, "é\x1b[5b".encode())
        self.assertEqual(lines(v), ["éééé", "éé"])
        v = make(6, 2, "漢\x1b[2b".encode())
        self.assertEqual(v._rows[0][0], ["漢", "", "漢", "", "漢", ""])
        v = make(6, 2, b"\x1b[3b")
        self.assertEqual(lines(v), ["", ""])

    def test_insert_mode(self):
        v = make(8, 2, b"abcdef\x1b[1;3H\x1b[4hXY")
        self.assertEqual(v.text()[0], "abXYcdef")
        self.assertTrue(v.modes.insert)
        v.feed(b"Z")
        self.assertEqual(v.text()[0], "abXYZcde")
        v.feed(b"\x1b[4l12")
        self.assertEqual(v.text()[0], "abXYZ12e")
        self.assertFalse(v.modes.insert)


class TestRegion(unittest.TestCase):
    def test_lf_scrolls_the_region_only(self):
        v = make(4, 5, b"1\r\n2\r\n3\r\n4\r\n5\x1b[2;4r")
        self.assertEqual(v.cursor()[:2], (0, 0))
        v.feed(b"\x1b[4;1H\nX")
        self.assertEqual(lines(v), ["1", "3", "4", "X", "5"])
        self.assertEqual(v.history_text(), [])
        v.feed(b"\x1b[2;1H\x1bMY")
        self.assertEqual(lines(v), ["1", "Y", "3", "4", "5"])

    def test_region_at_the_top_feeds_the_history(self):
        v = make(4, 4, b"1\r\n2\r\n3\r\nS\x1b[1;3r\x1b[3;1H\n4\n")
        self.assertEqual(lines(v), ["3", "4", "", "S"])
        self.assertEqual(v.history_text(), ["1", "2"])
        self.assertEqual(v.top, 2)

    def test_cursor_outside_the_region(self):
        v = make(4, 5, b"\x1b[2;3r\x1b[5;1HA\n\nB")
        self.assertEqual(lines(v), ["", "", "", "", "AB"])
        v.feed(b"\x1b[1;1H\x1b[9BC")                 # stops at the bottom margin
        self.assertEqual(v.cy, 2)
        v.feed(b"\x1b[5;1H\x1b[9AD")                 # from below: at the top margin
        self.assertEqual(v.cy, 1)
        v.feed(b"\x1b[1;1H\x1b[9AE\x1b[5;1H\x1b[9BF")  # outside: to the screen edge
        self.assertEqual(lines(v)[0], "E")
        self.assertEqual(lines(v)[4], "FB")

    def test_origin_mode(self):
        v = make(6, 5, b"\x1b[2;4r\x1b[?6h")
        self.assertTrue(v.modes.origin)
        self.assertEqual(v.cursor()[:2], (0, 1))
        v.feed(b"\x1b[2;3HX\x1b[9;1HY\x1b[1dZ")
        self.assertEqual(lines(v), ["", " Z", "  X", "Y", ""])
        v.feed(b"\x1b[?6l\x1b[1;1HT")
        self.assertEqual(lines(v)[0], "T")

    def test_invalid_region_is_ignored_and_reset_works(self):
        v = make(4, 5, b"\x1b[2;4r\x1b[3;3r\x1b[4;2r")
        self.assertEqual((v._top, v._bot), (1, 3))
        v.feed(b"\x1b[r")
        self.assertEqual((v._top, v._bot), (0, 4))
        v.feed(b"\x1b[2;99r")
        self.assertEqual((v._top, v._bot), (1, 4))


class TestCharsets(unittest.TestCase):
    def test_dec_special_graphics(self):
        v = make(10, 2, b"\x1b(0lqk\x1b(Blqk")
        self.assertEqual(lines(v)[0], "┌─┐lqk")

    def test_shift_out_and_in(self):
        v = make(10, 2, b"\x1b)0a\x0eaxj\x0fa")
        self.assertEqual(lines(v)[0], "a▒│┘a")

    def test_graphics_runs_wrap_like_text(self):
        v = make(3, 3, b"\x1b(0qqqqxA1\x1b(B")
        self.assertEqual(lines(v), ["───", "─│A", "1"])


class TestSaveRestore(unittest.TestCase):
    def test_decsc_decrc(self):
        v = make(10, 4, b"\x1b[2;3H\x1b(0")
        sid = bg_pen(v)
        v.feed(b"\x1b7\x1b[4;9H\x1b(B")
        v._set_pen(0)
        v.feed(b"\x1b8q")
        self.assertEqual(lines(v), ["", "  ─", "", ""])
        self.assertEqual(v._rows[1][1][2], sid)

    def test_restore_without_save_homes(self):
        v = make(10, 4, b"\x1b[3;3H\x1b8X")
        self.assertEqual(lines(v)[0], "X")

    def test_csi_s_and_u(self):
        v = make(10, 4, b"\x1b[2;3H\x1b[s\x1b[4;9H\x1b[uX")
        self.assertEqual(lines(v)[1], "  X")

    def test_restore_keeps_the_pending_wrap(self):
        v = make(4, 3, b"abcd\x1b7\x1b[2;1H\x1b8e")
        self.assertEqual(lines(v), ["abcd", "e", ""])


class TestAlternateScreen(unittest.TestCase):
    def test_1049_keeps_the_main_screen_and_the_cursor(self):
        v = make(6, 3, b"main\r\nrow2")
        self.assertIsNone(v._alt)
        epoch = v.epoch
        v.feed(b"\x1b[?1049h")
        self.assertTrue(v.modes.alt_screen)
        self.assertIsNotNone(v._alt)
        self.assertEqual(lines(v), ["", "", ""])
        self.assertEqual(v.epoch, epoch + 1)
        v.feed(b"\x1b[Halt\r\n1\r\n2\r\n3\r\n4")
        self.assertEqual(lines(v), ["2", "3", "4"])
        self.assertEqual(v.history_text(), [])
        self.assertEqual(v.top, 0)
        v.feed(b"\x1b[?1049l")
        self.assertIsNone(v._alt)
        self.assertFalse(v.modes.alt_screen)
        self.assertEqual(lines(v), ["main", "row2", ""])
        self.assertEqual(v.cursor()[:2], (4, 1))
        self.assertEqual(v.epoch, epoch + 2)

    def test_47_and_1047(self):
        for mode in (b"47", b"1047"):
            v = make(6, 3, b"main\x1b[?" + mode + b"h")
            self.assertEqual(lines(v), ["", "", ""])
            v.feed(b"X\x1b[?" + mode + b"l")
            self.assertEqual(lines(v), ["main", "", ""])
            self.assertIsNone(v._alt)
            v.feed(b"\x1b[?" + mode + b"h")
            self.assertEqual(lines(v), ["", "", ""])     # a fresh grid each time

    def test_1048_saves_the_cursor(self):
        v = make(6, 3, b"\x1b[2;3H\x1b[?1048h\x1b[H\x1b[?1048lX")
        self.assertEqual(lines(v)[1], "  X")

    def test_entering_twice_is_one_switch(self):
        v = make(6, 3, b"\x1b[?1049hA\x1b[?1049hB")
        self.assertEqual(lines(v)[0], "AB")
        v.feed(b"\x1b[?1049l\x1b[?1049l")
        self.assertFalse(v.modes.alt_screen)

    def test_region_scroll_on_the_alternate_screen_has_no_history(self):
        v = make(6, 3, b"m\x1b[?1049h\x1b[1;2r1\r\n2\r\n3\r\n4")
        self.assertEqual(lines(v), ["3", "4", ""])
        v.feed(b"\x1b[?1049l")
        self.assertEqual(v.history_text(), [])


class TestResets(unittest.TestCase):
    def test_decaln(self):
        v = make(4, 3, b"\x1b[2;3r\x1b[2;2H\x1b#8")
        self.assertEqual(v.text(), ["EEEE"] * 3)
        self.assertEqual(v.cursor()[:2], (0, 0))
        self.assertEqual((v._top, v._bot), (0, 2))

    def test_ris(self):
        v = make(6, 3, b"1\r\n2\r\n3\r\n4\x1b[2;3r\x1b[?6h\x1b[4h\x1b[?7l\x1b(0\x1b[?1049hX")
        bg_pen(v)
        epoch = v.epoch
        v.feed(b"\x1bcq")
        self.assertEqual(lines(v), ["q", "", ""])
        self.assertIsNone(v._alt)
        self.assertEqual(v.modes, vtmod.Modes())
        self.assertEqual((v._top, v._bot, v._sid), (0, 2, 0))
        self.assertEqual(v.history_text(), ["1"])     # the history stays
        self.assertGreater(v.epoch, epoch)
        self.assertEqual(v._tabs, [])

    def test_decstr(self):
        v = make(6, 3, b"abc\x1b[2;3r\x1b[?6h\x1b[4h\x1b[?25l\x1b[?1h\x1b=\x1b[!p")
        m = v.modes
        self.assertEqual((m.origin, m.insert, m.cursor_visible, m.decckm, m.keypad),
                         (False, False, True, False, False))
        self.assertEqual((v._top, v._bot), (0, 2))
        self.assertEqual(lines(v)[0], "abc")

    def test_reverse_screen_is_a_mode(self):
        v = make(6, 3, b"\x1b[?5h")
        self.assertTrue(v.modes.reverse_screen)
        v.feed(b"\x1b[?5l")
        self.assertFalse(v.modes.reverse_screen)

    def test_accepted_and_ignored(self):
        v = make(6, 3, b"\x1b[22;0;0t\x1b[23;0;0t\x1b[8;24;80t\x1b[?12h\x1b[?12l"
                       b"\x1b[?1034h\x1b[?3l\x1b[i\x1b[4i\x1b[2h\x1b[12l\x1b#3\x1b%G\x1b F")
        self.assertEqual(v.unknown, 0, v.unknown_log)

    def test_unknown_sequences_are_counted(self):
        v = make(6, 3, b"\x1b[5y\x1b[?9999h\x1b[1;2 z\x1b6ok")
        self.assertEqual(v.unknown, 4)
        self.assertEqual(lines(v)[0], "ok")
        self.assertEqual(len(v.unknown_log), 4)


class TestWideGlyphs(unittest.TestCase):
    def test_wide_glyph_takes_two_cells(self):
        v = make(6, 2, "a漢b".encode())
        self.assertEqual(v._rows[0][0], ["a", "漢", "", "b", " ", " "])
        self.assertEqual(v.cx, 4)

    def test_wide_glyph_wraps_whole(self):
        v = make(4, 2, "abc漢".encode())
        self.assertEqual(v._rows[0][0], ["a", "b", "c", " "])
        self.assertEqual(v._rows[1][0], ["漢", "", " ", " "])

    def test_wide_glyph_without_autowrap_stays_on_the_row(self):
        v = make(4, 2, "\x1b[?7labc漢".encode())
        self.assertEqual(v._rows[0][0], ["a", "b", "漢", ""])

    def test_overwriting_a_half_blanks_the_other(self):
        v = make(6, 2, "漢字\x1b[1;2HX".encode())
        self.assertEqual(v._rows[0][0], [" ", "X", "字", "", " ", " "])
        v = make(6, 2, "漢字\x1b[1;3HX".encode())
        self.assertEqual(v._rows[0][0], ["漢", "", "X", " ", " ", " "])
        v = make(6, 2, "漢字\x1b[1;2H\x1b[K".encode())
        self.assertEqual(v._rows[0][0], [" "] * 6)
        v = make(6, 2, "a漢字\x1b[1;3H\x1b[P".encode())
        self.assertEqual(v._rows[0][0], ["a", " ", "字", "", " ", " "])
        v = make(6, 2, "a漢字\x1b[1;3H\x1b[@".encode())
        self.assertEqual(v._rows[0][0], ["a", " ", " ", " ", "字", ""])
        v = make(6, 2, "ab漢字\x1b[1;1H\x1b[@".encode())    # the last glyph loses a half
        self.assertEqual(v._rows[0][0], [" ", "a", "b", "漢", "", " "])

    def test_combining_mark_joins_the_cell_before(self):
        v = make(6, 2, "éx".encode())
        self.assertEqual(v._rows[0][0][:3], ["é", "x", " "])
        v = make(3, 2, "abćd".encode())        # at the pending wrap
        self.assertEqual(v._rows[0][0], ["a", "b", "ć"])
        self.assertEqual(v._rows[1][0][0], "d")
        v = make(6, 2, "́x".encode())           # nothing before it: dropped
        self.assertEqual(v._rows[0][0][:2], ["x", " "])

    def test_zwj_sequences_and_flags(self):
        man, woman = "\U0001F468", "\U0001F469"
        v = make(8, 2, (man + "‍" + woman + "x").encode())
        self.assertEqual(v._rows[0][0][:3], [man + "‍" + woman, "", "x"])
        de = "\U0001F1E9\U0001F1EA"
        v = make(8, 2, (de + de[0]).encode())
        self.assertEqual(v._rows[0][0][:4], [de, "", de[0], ""])

    def test_selector_widens_and_narrows(self):
        v = make(8, 2, "❤️x".encode())
        self.assertEqual(v._rows[0][0][:3], ["❤️", "", "x"])
        v = make(8, 2, "❤".encode())
        v.feed("️".encode())
        v.feed(b"x")
        self.assertEqual(v._rows[0][0][:3], ["❤️", "", "x"])

    def test_any_chunking_gives_the_same_cells(self):
        text = ("a漢字b é \U0001F468‍\U0001F469 \U0001F1E9\U0001F1EA"
                "\U0001F1EB ❤️ ❤︎ ｆｕｌｌ ×÷ \U0001F44D\U0001F3FD end "
                "wrap漢字漢字漢字漢字漢字 ́ ‍").encode()
        whole = dump(make(11, 6, text))
        for cut in range(1, len(text)):
            v = make(11, 6)
            v.feed(text[:cut])
            v.feed(text[cut:])
            self.assertEqual(dump(v), whole, cut)
        v = make(11, 6)
        for i in range(len(text)):
            v.feed(text[i:i + 1])
        self.assertEqual(dump(v), whole)

    def test_glyph_strings_are_shared(self):
        v = make(40, 3, ("漢" * 15 + "é" * 8).encode())
        g = v._rows[0][0]
        self.assertIs(g[0], g[2])
        self.assertIs(g[30], g[31])


class TestHistory(unittest.TestCase):
    def test_lines_that_scroll_off_are_kept_in_order(self):
        v = make(10, 3, b"".join(b"line %d\r\n" % i for i in range(10)))
        self.assertEqual(v.top, 8)
        self.assertEqual(v.history_text(), ["line %d" % i for i in range(8)])
        self.assertEqual(v.history_text(3, 2), ["line 3", "line 4"])
        self.assertEqual(v.history_text(7, 99), ["line 7"])
        self.assertEqual(v.history_text(8, 5), [])
        self.assertEqual(lines(v), ["line 8", "line 9", ""])

    def test_history_limit(self):
        v = make(10, 3, b"".join(b"line %d\r\n" % i for i in range(50)), history_limit=5)
        self.assertEqual(v.top, 48)
        self.assertEqual(v.history_first, 43)
        self.assertEqual(v.history_text(), ["line %d" % i for i in range(43, 48)])
        self.assertEqual(v.history_text(40, 5), ["line 43", "line 44"])

    def test_no_history(self):
        v = make(10, 3, b"".join(b"line %d\r\n" % i for i in range(50)), history_limit=0)
        self.assertEqual(v.history_text(), [])
        self.assertEqual((v.top, v.history_first), (48, 48))

    def test_styles_and_wide_cells_survive(self):
        v = make(8, 2)
        sid = bg_pen(v)
        v.feed("ab漢 x".encode())
        v._set_pen(0)
        v.feed(b" y\r\n\r\n\r\n")
        row, = v.history_rows(0, 1)
        self.assertEqual(row[0], ["a", "b", "漢", "", " ", "x", " ", "y"])
        self.assertEqual(row[1].tolist(), [sid] * 6 + [0, 0])
        self.assertEqual(v.history_text(0, 1), ["ab漢 x y"])

    def test_compact_row_round_trip(self):
        rng = random.Random(5)
        glyphs = ["a", "b", " ", "é", "漢", "é", "\U0001F1E9\U0001F1EA", "x‍"]
        for _ in range(300):
            cols = rng.randrange(1, 12)
            pick = rng.choice(((0, 0, 1, 70000), (0, 0xD800, 0xDFFF, 5),
                               (0, 0x110000, 0xFFFFFFFF, 7)))
            g = []
            while len(g) < cols:
                c = rng.choice(glyphs)
                if c in ("漢", "\U0001F1E9\U0001F1EA"):
                    if len(g) + 2 > cols:
                        continue
                    g += [c, ""]
                else:
                    g.append(c)
            st = vtmod.array(vtmod.TC, [rng.choice(pick) for _ in range(cols)])
            text, runs = vtmod.compact_row([g, st, 0])
            back = vtmod.expand_row(text, runs, cols)
            self.assertEqual(back[0], g)
            self.assertEqual(back[1], st)
            self.assertNotIn("\n", text)


def random_plain(rng, rows):
    """Printable ASCII with CR and LF in the shapes programs produce, and a
    few they should not."""
    out = []
    for _ in range(rng.randrange(1, rows * 4 + 6)):
        kind = rng.random()
        n = rng.choice((0, 0, 1, 3, 7, 12, 30, 80))
        t = "".join(rng.choice("abcXYZ 019.-") for _ in range(rng.randrange(n + 1)))
        if kind < 0.80:
            out.append(t + "\r\n")
        elif kind < 0.88:
            out.append(t + "\n")
        elif kind < 0.94:
            out.append(t + "\r" + t[:2] + "\r\n")
        elif kind < 0.97:
            out.append(t + "\r\r\n")
        else:
            out.append(t + "\n\r")
    if rng.random() < 0.5:
        out.append("tail")
    return "".join(out)


def prepared(rng, bulk):
    cols = rng.choice((1, 2, 5, 8, 13, 40))
    rows = rng.choice((1, 2, 3, 5, 8))
    v = Vt(cols, rows, history_limit=rng.choice((0, 3, 1000)),
           warm_rows=rng.choice((0, 2, 2000)))
    v.bulk = bulk
    return v


class TestBulkPath(unittest.TestCase):
    @python_paths
    def test_the_bulk_path_is_taken(self):
        v = make(10, 4)
        calls = []
        orig = v._bulk
        v._bulk = lambda ls: (calls.append(len(ls)), orig(ls))[1]
        v.feed(b"".join(b"line %d\r\n" % i for i in range(40)))
        self.assertEqual(calls, [40])
        self.assertEqual(lines(v), ["line 37", "line 38", "line 39", ""])
        self.assertEqual(v.history_text(), ["line %d" % i for i in range(37)])
        self.assertEqual(v.top, 37)

    def test_not_taken_outside_its_conditions(self):
        text = b"".join(b"line %d\r\n" % i for i in range(40))
        for setup in (b"\x1b[?1049h", b"\x1b[1;3r", b"\x1b[2;4r", b"\x1b[?7l",
                      b"\x1b[4h", b"\x1b(0", b"\x1b[20h", b"\x1b)0\x0e"):
            v = make(10, 4, setup)
            v._bulk = None              # a call would raise
            v.feed(text)
        v = make(10, 4)
        v._bulk = None
        v.feed(text.replace(b"\r\n", b"\n"))
        v.feed("".join("é%d\r\n" % i for i in range(40)).encode())

    def test_equal_results_on_random_chunkings(self):
        n = 100000 if FULL else 10000
        rng = random.Random(20261211)
        for case in range(n):
            seed = rng.randrange(1 << 30)
            a = prepared(random.Random(seed), True)
            b = prepared(random.Random(seed), False)
            if rng.random() < 0.3:
                pre = rng.choice((b"\x1b[2;1Hxy", b"0123456789" * 3, b"\x1b[99;99H",
                                  b"a\r\nb\r\nc\r\nd\r\ne\r\nf\x1b[H", b"\x1b[99;1Hzz\x1b[A"))
                a.feed(pre)
                b.feed(pre)
            if rng.random() < 0.2:
                style = ((0, COLOR_INDEX | 2, 0, 0, 0) if rng.random() < 0.5
                         else (COLOR_INDEX | 1, 0, vtmod.BOLD, 0, 0))
                for v in (a, b):
                    v._set_pen(v._intern_style(style))
            stream = random_plain(rng, a.rows)
            i = 0
            while i < len(stream):
                k = rng.choice((1, 2, 5, 17, 64, 200, 4000))
                a.feed(stream[i:i + k].encode())
                b.feed(stream[i:i + k].encode())
                i += k
            da, db = dump(a), dump(b)
            if da != db:
                self.fail("case %d (seed %d): %r" % (case, seed, stream))
            a.feed(b"\x1b[3b")
            b.feed(b"\x1b[3b")
            self.assertEqual(dump(a), dump(b), "REP after case %d" % case)


class TestResize(unittest.TestCase):
    def test_shrink_then_grow_restores_the_cut_columns(self):
        v = make(10, 3, b"0123456789\r\nabcdefghij\r\nXY")
        before = dump(v)
        epoch = v.epoch
        v.resize(4, 3)
        self.assertEqual(v.text(), ["0123", "abcd", "XY  "])
        self.assertEqual(v.epoch, epoch + 1)
        self.assertEqual(len(v._rows[0][0]), 10)
        v.resize(10, 3)
        after = dump(v)
        self.assertEqual(after["grids"], before["grids"])
        self.assertEqual(v.text(), ["0123456789", "abcdefghij", "XY        "])

    def test_writes_inside_the_new_width_keep_the_rest(self):
        v = make(10, 2, b"0123456789")
        v.resize(4, 2)
        v.feed(b"\x1b[1;1Hab")
        v.resize(10, 2)
        self.assertEqual(v.text()[0], "ab23456789")

    def test_erase_to_the_end_drops_the_hidden_cells(self):
        v = make(10, 2, b"0123456789\r\nabcdefghij")
        v.resize(4, 2)
        v.feed(b"\x1b[1;3H\x1b[K\x1b[2;1H\x1b[2K")
        v.resize(10, 2)
        self.assertEqual(lines(v), ["01", ""])

    def test_rows_scrolled_while_narrow_keep_their_width_in_history(self):
        v = make(10, 2, b"0123456789")
        v.resize(4, 2)
        v.feed(b"\r\n\r\n\r\n")
        self.assertEqual(v.history_text(0, 1), ["0123456789"])

    def test_cut_wide_glyph(self):
        v = make(6, 2, "ab漢cd".encode())
        v.resize(3, 2)
        self.assertEqual(v._rows[0][0][:4], ["a", "b", "漢", ""])
        v.feed(b"\x1b[1;3HX")           # over the visible half
        v.resize(6, 2)
        self.assertEqual(v._rows[0][0], ["a", "b", "X", " ", "c", "d"])

    def test_height_shrink_keeps_the_cursor_row_and_fills_history(self):
        v = make(6, 5, b"1\r\n2\r\n3\r\n4\r\n5")
        v.resize(6, 2)
        self.assertEqual(lines(v), ["4", "5"])
        self.assertEqual(v.history_text(), ["1", "2", "3"])
        self.assertEqual((v.top, v.cy), (3, 1))
        v.resize(6, 5)
        self.assertEqual(lines(v), ["1", "2", "3", "4", "5"])
        self.assertEqual((v.top, v.cy), (0, 4))
        self.assertEqual(v.history_text(), [])

    def test_height_shrink_drops_rows_below_the_cursor_first(self):
        v = make(6, 5, b"1\r\n2\x1b[H")
        v.resize(6, 2)
        self.assertEqual(lines(v), ["1", "2"])
        self.assertEqual((v.top, v.cy), (0, 0))
        v.resize(6, 4)
        self.assertEqual(lines(v), ["1", "2", "", ""])

    def test_resize_on_the_alternate_screen(self):
        v = make(6, 4, b"1\r\n2\r\n3\r\n4\x1b[?1049h\x1b[Ha\r\nb\r\nc\r\nd")
        v.resize(8, 2)
        self.assertEqual(lines(v), ["c", "d"])
        self.assertEqual(v.cy, 1)
        self.assertEqual(v.history_text(), ["1", "2"])
        v.feed(b"\x1b[?1049l")
        self.assertEqual(lines(v), ["3", "4"])
        self.assertEqual(v.cursor()[:2], (1, 1))

    def test_resize_resets_the_region_and_extends_tabs(self):
        v = make(10, 5, b"\x1b[2;4r\x1b[1;9Hx")
        v.resize(30, 6)
        self.assertEqual((v._top, v._bot), (0, 5))
        self.assertEqual(v._tabs, [8, 16, 24])
        v.resize(3, 2)
        self.assertEqual(v._tabs, [])
        self.assertEqual(v.cx, 2)
        v.feed(b"abcdef")
        self.assertEqual(v.text(), ["bcd", "ef "])

    def test_size_limits(self):
        v = make(0, 0)
        self.assertEqual((v.cols, v.rows), (1, 1))
        v.feed(b"abc\r\nd")
        self.assertEqual(v.text(), ["d"])
        v.resize(10 ** 9, 10 ** 9)
        self.assertEqual((v.cols, v.rows), (vtmod.MAX_COLS, vtmod.MAX_CELLS // vtmod.MAX_COLS))
        v.resize(100, 10 ** 9)
        self.assertEqual((v.cols, v.rows), (100, vtmod.MAX_ROWS))

    def test_random_resizes_never_raise(self):
        rng = random.Random(77)
        v = make(20, 6)
        for _ in range(400):
            v.feed(rng.choice(SEQUENCES))
            v.feed(("%d 漢字 text\r\n" % rng.randrange(1000)).encode() * rng.randrange(4))
            if rng.random() < 0.5:
                v.resize(rng.randrange(1, 40), rng.randrange(1, 12))
            for r in v._rows:
                self.assertGreaterEqual(len(r[0]), v.cols)
                self.assertEqual(len(r[0]), len(r[1]))
            self.assertEqual(len(v._rows), v.rows)
            self.assertTrue(0 <= v.cx < v.cols and 0 <= v.cy < v.rows)


class TestChunking(unittest.TestCase):
    STREAMS = SEQUENCES + [
        b"\x1b[2;4r\x1b[?6h\x1b[3;2Hab\r\ncd\r\nef\r\ngh\x1b[?6l\x1b[r",
        b"\x1b[?1049h\x1b[2J\x1b[H\x1b(0lqqk\x1b(B\r\n\x1b[4hins\x1b[4l\x1b[?1049l",
        b"0123456789ABCDEFGHIJ\r\n\x1b[1;5H\x1b[3@\x1b[2P\x1b[4X\x1b[L\x1b[M\x1b[2S\x1b[T",
        "wide 漢字 é \U0001F468‍\U0001F469 wrap漢字漢字漢字漢字\r\n".encode(),
        b"\x1b7\x1b[5;5Hx\x1b8y\x1b[s\x1b[u\tT\x1b[2Z\x1bH\x1b[3g\x1bM\x1bD\x1bE",
    ]

    def test_streams_split_at_every_byte(self):
        for seq in self.STREAMS:
            whole = dump(make(12, 5, seq))
            for cut in range(1, len(seq), 1 if len(seq) < 400 else 37):
                v = make(12, 5)
                v.feed(seq[:cut])
                v.feed(seq[cut:])
                self.assertEqual(dump(v), whole, "%r at %d" % (seq[:60], cut))

    def test_one_stream_byte_by_byte(self):
        stream = b"".join(s for s in self.STREAMS if len(s) < 500)
        whole = make(12, 5, stream)
        v = make(12, 5)
        for i in range(len(stream)):
            v.feed(stream[i:i + 1])
        self.assertEqual(dump(v), dump(whole))
        self.assertEqual(v.unknown, whole.unknown)

    def test_random_bytes_never_raise(self):
        from test_conui_vt_parser import random_chunk
        rng = random.Random(99)
        v = make(17, 6)
        for i in range(200000 if FULL else 20000):
            v.feed(random_chunk(rng))
            if i % 500 == 0:
                self.assertEqual(len(v._rows), v.rows)
                for r in v._rows:
                    self.assertEqual(len(r[0]), len(r[1]))
                    self.assertGreaterEqual(len(r[0]), v.cols)
                self.assertTrue(0 <= v.cx < v.cols and 0 <= v.cy < v.rows)


class TestGenerations(unittest.TestCase):
    def test_gen_grows_once_per_feed_that_changes_something(self):
        v = make(10, 3)
        self.assertEqual(v.gen, 0)
        v.feed(b"abc")
        self.assertEqual(v.gen, 1)
        v.feed(b"")
        v.feed(b"\x1b")                 # nothing yet
        v.feed(b"[")
        self.assertEqual(v.gen, 1)
        v.feed(b"C")                    # the cursor moved
        self.assertEqual(v.gen, 2)
        v.feed(b"\x1b[?25l")            # a mode
        self.assertEqual(v.gen, 3)
        v.feed(b"\x00\x1b\\")
        self.assertEqual(v.gen, 3)

    def test_rows_since(self):
        v = make(10, 3, b"a\r\nb\r\nc")
        g = v.gen
        self.assertEqual(v.rows_since(g), [])
        v.feed(b"\x1b[2;1HX")
        self.assertEqual([y for y, _ in v.rows_since(g)], [1])
        self.assertEqual([y for y, _ in v.rows_since(-1)], [0, 1, 2])
        g = v.gen
        v.feed(b"\x1b[3;1H\r\nnew")     # a scroll: only the new row
        self.assertEqual([y for y, _ in v.rows_since(g)], [2])
        self.assertEqual(v.top, 1)

    def test_region_scroll_stamps_the_region(self):
        v = make(10, 5, b"1\r\n2\r\n3\r\n4\r\n5\x1b[2;4r")
        g = v.gen
        v.feed(b"\x1b[4;1H\n")
        self.assertEqual([y for y, _ in v.rows_since(g)], [1, 2, 3])
        g = v.gen
        v.feed(b"\x1b[2;1H\x1b[L")
        self.assertEqual([y for y, _ in v.rows_since(g)], [1, 2, 3])

    def test_top_region_scroll_stamps_the_rows_below(self):
        v = make(10, 5, b"1\r\n2\r\n3\r\n4\r\n5\x1b[1;3r")
        g = v.gen
        v.feed(b"\x1b[3;1H\n")
        self.assertEqual(v.top, 1)
        self.assertEqual([y for y, _ in v.rows_since(g)], [2, 3, 4])


if __name__ == "__main__":
    unittest.main()
