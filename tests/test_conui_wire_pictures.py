"""
Terminal-drawn pictures (``Screen.graphic``) and the lean wire: the bytes
that reach the cells around and under a picture must leave it whole, or
draw it again.

A sixel picture lies in the cells: a glyph or an erase in one of its cells
takes the picture off that cell. ``render`` may therefore write there only
what changed (which makes a ``volatile`` picture come again), and must not
write through an unchanged gap under it. ``tests/wire_interp.Terminal``
models both kinds of picture; the seeded fuzz (``test_conui_wire_fuzz``)
runs them at random, the cases here are the named ones.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import PICTURE, Terminal, WireError, mismatches  # noqa: E402

PAL = THEMES["syard"]


def sixel(c, r, name="pic"):
    """(what stands between DCS and ST, the whole escape) of a picture of
    ``c`` x ``r`` cells for the model terminal (10 x 20 pixels a cell)."""
    data = 'q"1;1;%d;%d#%s' % (c * 10, r * 20, name)
    return data, "\x1bP%s\x1b\\" % data


def screen(cols, rows, **switches):
    scr = Screen(cols, rows)
    scr.color_mode = "truecolor"
    scr.wire = None
    scr.lean = True
    scr.plain = False
    scr.use_rep = False
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    for k, v in switches.items():
        setattr(scr, k, v)
    return scr


class TestGapUnderAPicture(unittest.TestCase):
    def frames(self, scr, term, draw_picture):
        scr.fill(0, 0, scr.cols, scr.rows, " ", "text", "winBg")
        scr.text(0, 1, "abcdefghij", "text", "winBg")
        draw_picture()
        term.feed(scr.render(PAL))
        draw_picture()
        scr.put(9, 1, "X", "text", "winBg")
        scr.put(12, 1, "Y", "text", "winBg")
        out = scr.render(PAL)
        term.feed(out)
        return out

    def test_a_gap_under_a_sixel_picture_is_not_written_through(self):
        # Up to this fix the two blanks under a 2-cell sixel picture, clean
        # cells between two changed ones, were written again ("X  Y") and
        # the picture, which had not changed, was not sent again: it was
        # gone from the terminal.
        data, esc = sixel(2, 1)
        scr, term = screen(40, 3), Terminal(40, 3)
        out = self.frames(scr, term, lambda: scr.graphic(
            "pic", 10, 1, 2, 1, lambda first: esc, volatile=True))
        self.assertNotIn("X  Y", out)
        self.assertNotIn(esc, out)                  # untouched: not drawn again
        self.assertEqual(out, "\x1b[2;10H\x1b[0;38;2;240;240;240;48;2;22;22;26m"
                              "X\x1b[2CY\x1b[0m")
        self.assertEqual(mismatches(term, scr, PAL, sixels=[(10, 1, 2, 1, data)]), [])

    def test_the_same_gap_without_a_picture_is_written_through(self):
        scr, term = screen(40, 3), Terminal(40, 3)
        out = self.frames(scr, term, lambda: None)
        self.assertIn("X  Y", out)
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_a_gap_under_a_kitty_placement_is_not_written_through(self):
        up = "\x1b_Ga=t,f=100,i=7,q=2,m=0;AAAA\x1b\\"
        put = "\x1b_Ga=p,i=7,c=2,r=1,C=1,q=2\x1b\\"
        scr, term = screen(40, 3), Terminal(40, 3)
        out = self.frames(scr, term, lambda: scr.graphic(
            "pic", 10, 1, 2, 1, lambda first: (up if first else "") + put,
            erase="\x1b_Ga=d,d=i,i=7,q=2\x1b\\", forget="\x1b_Ga=d,d=I,i=7,q=2\x1b\\"))
        self.assertNotIn("X  Y", out)
        self.assertEqual(term.placements, {7: (10, 1, 2, 1)})
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_a_gap_beside_the_picture_is_still_written_through(self):
        # only the cells of the picture are kept out: a gap one cell away
        # is written through as before
        data, esc = sixel(2, 1)
        scr, term = screen(40, 3), Terminal(40, 3)
        scr.fill(0, 0, 40, 3, " ", "text", "winBg")
        scr.graphic("pic", 10, 1, 2, 1, lambda first: esc, volatile=True)
        term.feed(scr.render(PAL))
        scr.graphic("pic", 10, 1, 2, 1, lambda first: esc, volatile=True)
        scr.put(13, 1, "X", "text", "winBg")
        scr.put(16, 1, "Y", "text", "winBg")
        out = scr.render(PAL)
        term.feed(out)
        self.assertIn("X  Y", out)
        self.assertEqual(mismatches(term, scr, PAL, sixels=[(10, 1, 2, 1, data)]), [])

    def test_a_picture_that_is_drawn_this_frame_keeps_its_gap_too(self):
        # the first frame of a picture: its cells are written (they are
        # dirty) and it is drawn after them; a later one that moves it
        data, esc = sixel(3, 1)
        scr, term = screen(30, 2), Terminal(30, 2)
        scr.fill(0, 0, 30, 2, " ", "text", "winBg")
        term.feed(scr.render(PAL))
        scr.put(4, 0, "X", "text", "winBg")
        scr.put(8, 0, "Y", "text", "winBg")
        scr.graphic("pic", 5, 0, 3, 1, lambda first: esc, volatile=True)
        out = scr.render(PAL)
        term.feed(out)
        self.assertNotIn("X   Y", out)
        self.assertTrue(out.index(esc) > out.index("Y"))
        self.assertEqual(mismatches(term, scr, PAL, sixels=[(5, 0, 3, 1, data)]), [])


class TestOtherWirePathsAndPictures(unittest.TestCase):
    def test_an_erase_over_picture_cells_brings_the_picture_again(self):
        # ECH and EL only ever cover cells that changed; changed cells
        # under a volatile picture make it be drawn again, after the cells
        data, esc = sixel(4, 1)
        for x, edge in ((6, False), (36, True)):
            scr, term = screen(40, 2), Terminal(40, 2)
            scr.fill(0, 0, 40, 2, "x", "text", "winBg")
            scr.fill(x, 0, 4, 1, " ", "text", "winBg")
            scr.graphic("pic", x, 0, 4, 1, lambda first: esc, volatile=True)
            term.feed(scr.render(PAL))
            scr.fill(0, 0, 40, 1, " ", "text", "winBg2")    # a row of blanks, new colour
            scr.graphic("pic", x, 0, 4, 1, lambda first: esc, volatile=True)
            out = scr.render(PAL)
            term.feed(out)
            self.assertIn("\x1b[K", out)
            self.assertTrue(out.index(esc) > out.index("\x1b[K"))
            self.assertEqual(mismatches(term, scr, PAL, sixels=[(x, 0, 4, 1, data)]), [], edge)

    def test_only_an_absolute_move_follows_a_picture(self):
        # where a sixel picture leaves the cursor differs between
        # terminals: the hardware cursor is placed with a CUP after it
        # (the model terminal raises for anything else)
        data, esc = sixel(2, 1)
        scr, term = screen(20, 3), Terminal(20, 3)
        scr.fill(0, 0, 20, 3, " ", "text", "winBg")
        scr.text(0, 1, "ab", "text", "winBg")
        scr.cursor = (2, 1)                 # where the run "ab" leaves the cursor
        scr.graphic("pic", 8, 1, 2, 1, lambda first: esc, volatile=True)
        out = scr.render(PAL)
        term.feed(out)
        self.assertTrue(out.endswith(esc + "\x1b[?25h\x1b[2;3H"))
        self.assertEqual((term.x, term.y), (2, 1))
        # the frame after it starts with an absolute move as well
        scr.graphic("pic", 8, 1, 2, 1, lambda first: esc, volatile=True)
        scr.put(3, 1, "c", "text", "winBg")
        out = scr.render(PAL)
        self.assertTrue(out.startswith("\x1b[2;4H"))
        term.feed(out)
        self.assertEqual(mismatches(term, scr, PAL, sixels=[(8, 1, 2, 1, data)]), [])

    def test_a_synchronized_frame_holds_its_picture(self):
        data, esc = sixel(3, 2)
        scr, term = screen(60, 6, sync_min=200), Terminal(60, 6)
        for y in range(6):
            scr.text(0, y, "row %d of a frame that is long enough to be wrapped" % y,
                     "text", "winBg")
        scr.graphic("pic", 50, 2, 3, 2, lambda first: esc, volatile=True)
        out = scr.render(PAL)
        self.assertTrue(out.startswith("\x1b[?2026h") and out.endswith("\x1b[?2026l"))
        self.assertIn(esc, out)
        term.feed(out)
        self.assertFalse(term.sync)
        self.assertEqual(mismatches(term, scr, PAL, sixels=[(50, 2, 3, 2, data)]), [])


class TestModelTerminalPictures(unittest.TestCase):
    """The model itself: it must notice what the cases above rely on."""

    def test_a_glyph_or_an_erase_takes_the_picture_off_the_cell(self):
        data, esc = sixel(3, 1)
        scr = screen(10, 1)
        scr.fill(0, 0, 10, 1, " ", "text", "winBg")
        for damage in ("\x1b[1;5Hx", "\x1b[1;5H\x1b[X", "\x1b[1;2H\x1b[K"):
            term = Terminal(10, 1)
            scr.graphic("pic", 3, 0, 3, 1, lambda first: esc, volatile=True)
            term.feed(scr.render(PAL, full=True))
            self.assertEqual(term.cell(4, 0)[0], PICTURE)
            self.assertEqual(mismatches(term, scr, PAL, sixels=[(3, 0, 3, 1, data)]), [])
            term.feed(damage)
            bad = mismatches(term, scr, PAL, sixels=[(3, 0, 3, 1, data)])
            self.assertTrue(any("is gone" in b[2] for b in bad), damage)

    def test_a_picture_left_behind_is_a_mismatch(self):
        _data, esc = sixel(2, 1)
        scr, term = screen(10, 1), Terminal(10, 1)
        scr.fill(0, 0, 10, 1, " ", "text", "winBg")
        term.feed(scr.render(PAL))
        term.feed("\x1b[1;3H" + esc)
        self.assertEqual([b[:2] for b in mismatches(term, scr, PAL)], [(2, 0), (3, 0)])

    def test_only_a_cup_may_follow_a_sixel_picture(self):
        _data, esc = sixel(2, 1)
        for after in ("x", "\x1b[2C", "\x1b[G", "\x1b[d", "\x1b[X", "\x1b[K"):
            term = Terminal(10, 2)
            term.feed("\x1b[1;3H" + esc)
            with self.assertRaises(WireError):
                term.feed(after)
        term = Terminal(10, 2)
        term.feed("\x1b[1;3H" + esc + "\x1b[0m\x1b[?25h\x1b[2;1Hx")

    def test_kitty_commands(self):
        term = Terminal(10, 2)
        with self.assertRaises(WireError):
            term.feed("\x1b_Ga=p,i=3,c=2,r=1,C=1,q=2\x1b\\")        # never sent
        term.feed("\x1b_Ga=t,f=100,i=3,q=2,m=1;AAAA\x1b\\\x1b_Gm=0;AAAA\x1b\\")
        term.feed("\x1b[2;4H\x1b_Ga=p,i=3,c=2,r=1,C=1,q=2\x1b\\x")
        self.assertEqual(term.placements, {3: (3, 1, 2, 1)})
        self.assertEqual(term.cell(3, 1)[0], "x")           # the cursor stayed
        with self.assertRaises(WireError):
            term.feed("\x1b_Ga=p,i=3,c=2,r=1,C=1,q=2\x1b\\")        # placed twice
        term.feed("\x1b_Ga=d,d=i,i=3,q=2\x1b\\")
        self.assertEqual((term.placements, term.images), ({}, {3}))
        term.feed("\x1b_Ga=d,d=I,i=3,q=2\x1b\\")
        self.assertEqual(term.images, set())


if __name__ == "__main__":
    unittest.main()
