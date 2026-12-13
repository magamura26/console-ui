"""
Relative cursor moves and the widths terminals disagree on.

The lean wire reaches a run with a relative move (CUF, VPA, CHA, CUB) and
writes through a short gap only where the column is certain. Up to this fix
"certain" was decided by counting code points, which says nothing about how
many columns a terminal gives an emoji with a selector, a flag, a skin
tone, an East Asian ambiguous character or a wide glyph. The rule now: the
column is certain only after a run whose text was ASCII, one character a
cell; after anything else the next run and the hardware cursor get an
absolute CUP. The seeded fuzz (``test_conui_wire_fuzz``) checks the same
rule with a model terminal that raises for a relative move after text that
is not ASCII; the cases here are the named ones.

Also here: ``vline`` and ``fill`` with a glyph that is not one cell wide.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from console_ui.screen import Screen, _run_end_x  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import Terminal, WireError, mismatches  # noqa: E402

PAL = THEMES["syard"]
SGR = "\x1b[0;38;2;240;240;240;48;2;22;22;26m"      # text on winBg, the first run

HEART = "❤️"                  # a symbol with the emoji selector
FLAG = "\U0001f1fa\U0001f1f8"           # two regional indicators
THUMB = "\U0001f44d\U0001f3fd"          # an emoji with a skin tone
E_ACUTE = "é"                      # East Asian ambiguous
E_MARK = "é"                      # a letter and a combining mark


def blank(cols=30, rows=3, **switches):
    """A screen of blanks the terminal already shows, and that terminal."""
    scr = Screen(cols, rows)
    scr.color_mode = "truecolor"
    scr.wire = None
    scr.lean = True
    scr.plain = False
    scr.use_rep = False
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    for k, v in switches.items():
        setattr(scr, k, v)
    scr.fill(0, 0, cols, rows, " ", "text", "winBg")
    term = Terminal(cols, rows)
    term.feed(scr.render(PAL))
    return scr, term


class TestRelativeMoveNeedsAscii(unittest.TestCase):
    def test_after_text_that_is_not_ascii_the_next_run_gets_an_absolute_move(self):
        # (the text, the code points it has, the cells it takes): the two
        # were equal for every one of these, so the old rule called the
        # column certain and sent CUF
        for text in ("a" + HEART + "b",         # 4 code points, 4 cells
                     "a" + FLAG + "b",          # 4, 4
                     "a" + THUMB + "b",         # 4, 4
                     "中" + E_MARK,         # a wide glyph and a mark: 3, 3
                     "caf" + E_ACUTE,           # East Asian ambiguous
                     "──"):           # box drawing: ambiguous too
            scr, term = blank()
            scr.text(2, 0, text, "text", "winBg")
            scr.text(12, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + SGR + text + "\x1b[1;13HZ\x1b[0m", ascii(text))
            term.feed(out)                      # raises for a relative move
            self.assertEqual(mismatches(term, scr, PAL), [])

    def test_the_reproduction(self):
        scr, term = blank(30, 2)
        scr.text(2, 0, "a" + HEART + "b", "text", "winBg")      # cells 2..5
        scr.text(12, 0, "Z", "accent", "winBg")
        out = scr.render(PAL)
        after = out.split("b", 1)[1]
        self.assertTrue(after.startswith("\x1b[1;13H"), ascii(out))
        self.assertNotIn("\x1b[6C", out)

    def test_after_ascii_the_relative_move_stays(self):
        scr, term = blank()
        scr.text(2, 0, "abcd", "text", "winBg")
        scr.text(12, 0, "Z", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + SGR + "abcd\x1b[6CZ\x1b[0m")
        term.feed(out)
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_a_wide_glyph_stored_without_its_placeholder(self):
        # a buffer rule broken by the caller (cells written by hand): the
        # old rule counted one code point for one cell and wrote through
        scr, term = blank(6, 1)
        scr.ch[2] = "中"
        scr._dirty[2] = 1
        scr.put(5, 0, "Z", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[1;3H" + SGR + "中\x1b[1;6HZ\x1b[0m")

    def test_the_next_row_is_reached_with_a_cup_not_a_vpa(self):
        for text, move in ((E_ACUTE, "\x1b[2;7H"), ("e", "\x1b[2d")):
            scr, term = blank()
            scr.text(5, 0, text, "text", "winBg")
            scr.text(6, 1, "x", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;6H" + SGR + text + move + "x\x1b[0m")
            term.feed(out)
            self.assertEqual(mismatches(term, scr, PAL), [])

    def test_the_hardware_cursor_is_placed_absolutely_after_such_a_run(self):
        # the cells leave the cursor where it belongs: no bytes after
        # ASCII, a CUP after anything else
        for text, tail in ((E_ACUTE, "\x1b[1;7H"), ("e", "")):
            scr, term = blank()
            scr.text(5, 0, text, "text", "winBg")
            scr.cursor = (6, 0)
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;6H" + SGR + text + "\x1b[0m\x1b[?25h" + tail)
            term.feed(out)
            self.assertEqual((term.x, term.y), (6, 0))
            self.assertTrue(term.column_sure)

    def test_no_gap_is_written_through_after_such_a_run(self):
        for text, tail in (("a" + HEART + "b", "\x1b[1;9HZ"), ("abcd", "  Z")):
            scr, term = blank()
            scr.text(2, 0, text, "text", "winBg")
            scr.text(8, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + SGR + text + tail + "\x1b[0m")
            term.feed(out)
            self.assertEqual(mismatches(term, scr, PAL), [])

    def test_after_blanks_erased_at_the_end_of_such_a_run(self):
        # the erase leaves the cursor at the first erased cell, a column
        # counted from the text before it
        for text, move in ((E_ACUTE, "\x1b[1;31H"), ("e", "\x1b[27C")):
            scr, term = blank(40, 2)
            scr.fill(0, 0, 40, 2, "x", "text", "winBg")
            term.feed(scr.render(PAL))
            scr.text(2, 0, text + " " * 12, "text", "winBg")
            scr.text(30, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + SGR + text + "\x1b[12X" + move + "Z\x1b[0m")
            term.feed(out)
            self.assertEqual(mismatches(term, scr, PAL), [])

    def test_blanks_erased_inside_such_a_run_are_stepped_over(self):
        # ECH n and CUF n right after it cover the cells that n blanks
        # would, wherever the terminal has the cursor: the pair stays
        scr, term = blank(40, 2)
        scr.fill(0, 0, 40, 1, "x", "text", "winBg")
        term.feed(scr.render(PAL))
        scr.text(0, 0, E_ACUTE + " " * 12 + "tail" + " " * 23, "text", "winBg")
        out = scr.render(PAL)
        self.assertIn(E_ACUTE + "\x1b[12X\x1b[12Ctail", out)
        term.feed(out)
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_run_end_x(self):
        ch = list("abcdef")
        self.assertEqual(_run_end_x(ch, 6, 3, 0, True), 3)
        self.assertIsNone(_run_end_x(ch, 6, 3, 0, False))       # not ASCII
        self.assertIsNone(_run_end_x(ch, 6, 6, 0, True))        # the right edge
        ch[3] = ""
        self.assertIsNone(_run_end_x(ch, 6, 3, 0, True))        # a placeholder next


class TestModelTerminalWidths(unittest.TestCase):
    """The model must notice what the cases above rely on."""

    def test_a_relative_move_after_text_that_is_not_ascii_raises(self):
        for move in ("\x1b[3C", "\x1b[D", "\x1b[2d"):
            for text in (E_ACUTE, "a" + HEART, "中", FLAG, THUMB, "─"):
                term = Terminal(20, 3)
                term.feed("\x1b[1;3H" + text)
                with self.assertRaises(WireError):
                    term.feed(move)
            term = Terminal(20, 3)
            term.feed("\x1b[1;3Habc" + move)                    # ASCII: fine

    def test_what_names_the_column_again(self):
        for fix in ("\x1b[2;5H", "\x1b[7G", "\r"):
            term = Terminal(20, 3)
            term.feed("\x1b[1;3H" + E_ACUTE + fix + "\x1b[2C")
            self.assertTrue(term.column_sure)

    def test_erase_and_step_over_is_allowed(self):
        term = Terminal(40, 2)
        term.feed("\x1b[1;3H" + E_ACUTE + "\x1b[12X\x1b[12Cx")
        self.assertEqual(term.cell(15, 0)[0], "x")
        for bad in ("\x1b[12X\x1b[11C", "\x1b[12X\x1b[0m\x1b[12C", "\x1b[12C"):
            term = Terminal(40, 2)
            with self.assertRaises(WireError):
                term.feed("\x1b[1;3H" + E_ACUTE + bad)

    def test_the_measure_of_emoji_is_the_one_console_ui_has(self):
        term = Terminal(20, 1)
        term.feed("\x1b[1;1H" + HEART + FLAG + THUMB + "❤x")
        self.assertEqual([term.cell(x, 0)[0] for x in range(8)],
                         [HEART, "", FLAG, "", THUMB, "", "❤", "x"])

    def test_a_terminal_that_agrees_on_every_width(self):
        term = Terminal(20, 2, trust_widths=True)
        term.feed("\x1b[1;3H中\x1b[3C\x1b[2d")              # relative moves pass
        self.assertEqual((term.x, term.y), (7, 1))
        with self.assertRaises(WireError):
            term.feed(HEART)                                    # width not modelled


class TestLinesOfGlyphsThatAreNotOneCell(unittest.TestCase):
    def test_vline_of_a_wide_glyph_stores_pairs(self):
        # Up to this fix vline stored the glyph alone, one cell: the
        # terminal advanced two columns for it and drew the rest of the
        # row one column to the right.
        scr = Screen(6, 3)
        scr.color_mode = "truecolor"
        term = Terminal(6, 3)
        scr.fill(0, 0, 6, 3, ".", "text", "winBg")
        scr.vline(1, 0, 3, "中", "text", "winBg")
        for y in range(3):
            self.assertEqual(scr.ch[y * 6:y * 6 + 6], [".", "中", "", ".", ".", "."])
        term.feed(scr.render(PAL))
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_vline_of_a_wide_glyph_where_it_does_not_fit_is_blank(self):
        scr = Screen(6, 2)
        scr.fill(0, 0, 6, 2, ".", "text", "winBg")
        scr.vline(5, 0, 2, "中", "text", "winBg")            # the last column
        self.assertEqual(scr.ch[:6], [".", ".", ".", ".", ".", " "])
        with scr.clip(0, 0, 3, 2):
            scr.vline(2, 0, 2, "中", "text", "winBg")        # the clip cuts it
        self.assertEqual(scr.ch[:6], [".", ".", " ", ".", ".", " "])

    def test_vline_of_a_wide_glyph_mends_what_it_cuts(self):
        scr = Screen(6, 1)
        scr.color_mode = "truecolor"
        term = Terminal(6, 1)
        scr.text(0, 0, "漢漢ab", "text", "winBg")       # two wide glyphs
        term.feed(scr.render(PAL))
        scr.vline(1, 0, 1, "中", "text", "winBg")            # over two halves
        self.assertEqual(scr.ch, [" ", "中", "", " ", "a", "b"])
        term.feed(scr.render(PAL))
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_vline_in_frame_mode(self):
        scr = Screen(4, 2)
        scr.render(PAL)
        scr.begin_frame()
        scr.vline(1, 0, 2, "中", "text", "winBg")
        scr.end_frame()
        self.assertEqual(scr.ch, [" ", "中", "", " "] * 2)
        self.assertEqual(bytes(scr._dirty), bytes(8))

    def test_a_mark_with_no_width_makes_a_blank_line(self):
        scr = Screen(4, 2)
        scr.fill(0, 0, 4, 2, ".", "text", "winBg")
        scr.vline(1, 0, 2, "́", "text", "winBg")
        self.assertEqual(scr.ch, [".", " ", ".", "."] * 2)
        scr.hline(0, 1, 4, "́", "text", "winBg")
        self.assertEqual(scr.ch[4:], [" ", " ", " ", " "])
        scr.fill(0, 0, 4, 1, "́", "text", "winBg")
        self.assertEqual(scr.ch[:4], [" ", " ", " ", " "])

    def test_hline_and_box_helpers_with_a_wide_glyph(self):
        scr = Screen(7, 2)
        scr.color_mode = "truecolor"
        term = Terminal(7, 2)
        scr.hline(0, 0, 5, "中", "text", "winBg")            # odd width
        self.assertEqual(scr.ch[:7], ["中", "", "中", "", " ", " ", " "])
        scr.put_border(0, 1, "中", "text", "winBg")          # a literal glyph
        scr.put_border(6, 1, "中", "text", "winBg")          # at the edge
        self.assertEqual(scr.ch[7:], ["中", "", " ", " ", " ", " ", " "])
        term.feed(scr.render(PAL))
        self.assertEqual(mismatches(term, scr, PAL), [])


if __name__ == "__main__":
    unittest.main()
