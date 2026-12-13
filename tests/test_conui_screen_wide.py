"""
Wide-glyph cell occupancy (review §3, "Wide/combining/control glyphs").

A width-2 glyph must take two cells — the glyph, then the zero-width
placeholder "" — so the wire stream stays aligned with the buffer; render
emits nothing for the placeholder; no primitive may leave half a wide glyph
behind; a combining mark attaches to the cell before it.
"""
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen, cells, display_width  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402

PAL = THEMES["syard"]
Screen.color_mode = "truecolor"
_ESC = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _plain(out):
    return _ESC.sub("", out)


def _row(scr, y=0):
    return scr.ch[y * scr.cols:(y + 1) * scr.cols]


def _columns(out, cols):
    """Replay the glyph advance of one rendered row: list of (col, glyph)
    as a terminal would place them, using display_width for the advance."""
    placed = []
    x = 0
    i = 0
    while i < len(out):
        m = _ESC.match(out, i)
        if m:
            if m.group(0).endswith("H"):
                parts = m.group(0)[2:-1].split(";")
                x = int(parts[1]) - 1 if len(parts) > 1 else 0
            i = m.end()
            continue
        c = out[i]
        w = display_width(c)
        if w == 0 and placed:
            placed[-1] = (placed[-1][0], placed[-1][1] + c)
        else:
            placed.append((x, c))
            x += w
        i += 1
    return placed


class TestCells(unittest.TestCase):
    def test_cells(self):
        self.assertEqual(cells("ab"), ["a", "b"])
        self.assertEqual(cells("日本語"), ["日", "", "本", "", "語", ""])
        self.assertEqual(cells("a日b"), ["a", "日", "", "b"])
        self.assertEqual(cells("é"), ["é"])
        self.assertEqual(cells("日́"), ["日́", ""])
        # a mark with no glyph before it takes no column: dropped
        self.assertEqual(cells("́"), [])
        self.assertEqual(cells("́́ab"), ["a", "b"])
        self.assertEqual(len(cells("x\U0001F468‍\U0001F469‍\U0001F467")), 3)


class TestTextOccupancy(unittest.TestCase):
    def test_wide_glyphs_take_two_cells(self):
        scr = Screen(8, 1)
        scr.clear()
        scr.text(0, 0, "日本語x", "text", "winBg")
        self.assertEqual(_row(scr), ["日", "", "本", "", "語", "", "x", " "])
        out = scr.render(PAL)
        self.assertEqual(_plain(out), "日本語x ")
        self.assertEqual(_columns(out, 8), [(0, "日"), (2, "本"), (4, "語"), (6, "x"), (7, " ")])

    def test_right_edge_never_splits_a_glyph(self):
        scr = Screen(5, 1)
        scr.clear()
        scr.text(0, 0, "日本語", "text", "winBg")
        self.assertEqual(_row(scr), ["日", "", "本", "", " "])
        self.assertEqual(_plain(scr.render(PAL)), "日本 ")
        # clip (through fit) stops before the straddling glyph as well
        scr.text(0, 0, "日本語", "text", "winBg", clip=5)
        self.assertEqual(_row(scr), ["日", "", "本", "", " "])
        scr.text(0, 0, "日本語", "text", "winBg", clip=5, ellipsis=True)
        self.assertEqual(_row(scr), ["日", "", "本", "", "…"])

    def test_left_edge_and_offscreen(self):
        scr = Screen(6, 1)
        scr.clear()
        scr.text(-1, 0, "日本", "text", "winBg")      # first glyph half off-screen
        self.assertEqual(_row(scr), [" ", "本", "", " ", " ", " "])
        scr.clear()
        scr.text(-2, 0, "日本", "text", "winBg")
        self.assertEqual(_row(scr), ["本", "", " ", " ", " ", " "])
        scr.text(0, 5, "日本", "text", "winBg")       # off-screen row: no-op
        self.assertEqual(_row(scr), ["本", "", " ", " ", " ", " "])

    def test_one_cell_gap(self):
        scr = Screen(5, 1)
        scr.clear()
        scr.text(0, 0, "a", "text", "winBg")
        scr.text(2, 0, "b", "text", "winBg")
        # a wide glyph clipped to the 1-cell gap draws nothing (or the ellipsis)
        scr.text(1, 0, "日", "text", "winBg", clip=1)
        self.assertEqual(_row(scr), ["a", " ", "b", " ", " "])
        scr.text(1, 0, "日", "text", "winBg", clip=1, ellipsis=True)
        self.assertEqual(_row(scr), ["a", "…", "b", " ", " "])
        # unclipped it takes the gap and the neighbour, which is what it covers
        scr.text(1, 0, "日", "text", "winBg")
        self.assertEqual(_row(scr), ["a", "日", "", " ", " "])
        self.assertEqual(_plain(scr.render(PAL)), "a日  ")

    def test_overwriting_half_a_glyph_blanks_the_other_half(self):
        scr = Screen(6, 1)
        scr.clear()
        scr.render(PAL)
        scr.text(1, 0, "日本", "text", "winBg")
        scr.render(PAL)
        scr.put(2, 0, "x", "text", "winBg")           # over the placeholder
        self.assertEqual(_row(scr), [" ", " ", "x", "本", "", " "])
        self.assertEqual(scr._dirty[1], 1)
        scr.put(3, 0, "y", "text", "winBg")           # over a first half
        self.assertEqual(_row(scr), [" ", " ", "x", "y", " ", " "])
        self.assertEqual(scr._dirty[4], 1)
        scr.text(0, 0, "日本", "text", "winBg")
        scr.text(1, 0, "ab", "text", "winBg")         # run over a placeholder
        self.assertEqual(_row(scr), [" ", "a", "b", " ", " ", " "])
        scr.text(2, 0, "日本", "text", "winBg")
        scr.text(0, 0, "abc", "text", "winBg")        # run ends on a first half
        self.assertEqual(_row(scr), ["a", "b", "c", " ", "本", ""])
        scr.text(4, 0, "日", "text", "winBg")
        scr.fill(0, 0, 5, 1, "-", "text", "winBg")    # fill ending on a placeholder
        self.assertEqual(_row(scr), ["-", "-", "-", "-", "-", " "])

    def test_put_wide_and_at_edge(self):
        scr = Screen(4, 1)
        scr.clear()
        scr.put(0, 0, "日", "accent", "winBg")
        self.assertEqual(_row(scr), ["日", "", " ", " "])
        self.assertEqual(scr.fg[1], "accent")
        scr.put(3, 0, "本", "accent", "winBg")        # last column: can't fit
        self.assertEqual(_row(scr), ["日", "", " ", " "])

    def test_fill_with_wide_glyph(self):
        scr = Screen(5, 1)
        scr.clear()
        scr.fill(0, 0, 5, 1, "█", "text", "winBg")   # narrow block: unchanged
        self.assertEqual(_row(scr), ["█"] * 5)
        scr.fill(0, 0, 5, 1, "日", "text", "winBg")
        self.assertEqual(_row(scr), ["日", "", "日", "", " "])
        self.assertEqual(_plain(scr.render(PAL)), "日日 ")

    def test_combining_marks_attach(self):
        scr = Screen(4, 1)
        scr.clear()
        scr.text(0, 0, "éa", "text", "winBg")
        self.assertEqual(_row(scr), ["é", "a", " ", " "])
        scr.put(1, 0, "̈")                       # attaches to the cell before x=1
        self.assertEqual(_row(scr), ["é̈", "a", " ", " "])
        scr.put(1, 0, "̈")                       # the same mark again: no-op
        self.assertEqual(_row(scr), ["é̈", "a", " ", " "])
        before = _row(scr)
        scr.put(0, 0, "́")                       # nothing before x=0: dropped
        self.assertEqual(_row(scr), before)
        scr.clear()
        scr.text(0, 0, "日", "text", "winBg")
        scr.put(2, 0, "́")                       # after a placeholder: onto the wide glyph
        self.assertEqual(_row(scr), ["日́", "", " ", " "])
        scr.put(2, 0, "́")                       # idempotent across redraws
        self.assertEqual(_row(scr), ["日́", "", " ", " "])
        self.assertEqual(_plain(scr.render(PAL)), "日́  ")

    def test_frame_mode_and_shadow(self):
        scr = Screen(6, 2)
        scr.shadow_style = "solid"
        scr.clear()
        scr.render(PAL)
        scr.begin_frame()
        scr.text(0, 0, "日本", "text", "winBg")
        scr.put(4, 0, "語", "text", "winBg")
        scr.end_frame()
        self.assertEqual(_row(scr), ["日", "", "本", "", "語", ""])
        self.assertEqual(sum(scr._dirty), 0)          # blind: dirty untouched
        scr.mark_all_dirty()
        self.assertEqual(_plain(scr.render(PAL)), "日本語" + " " * 6)
        scr.shadow(-2, -1, 2, 1)                      # shadow cells (0,0),(1,0): both halves of 日
        self.assertEqual(_row(scr), [" ", " ", "本", "", "語", ""])
        scr.shadow(-1, -1, 2, 1)                      # (1,0) and (2,0): half of 日, half of 本
        self.assertEqual(_row(scr), [" ", " ", " ", " ", "語", ""])

    def test_render_lean_and_verbose_skip_placeholders(self):
        scr = Screen(6, 1)
        scr.clear()
        scr.text(0, 0, "日x本", "accent", "winBg")
        scr.fg[1], scr.bg[1] = "text", "winBg2"      # odd-styled placeholder
        for lean in (True, False):
            scr.lean = lean
            out = scr.render(PAL, full=True)
            self.assertEqual(_plain(out), "日x本 ")
            self.assertEqual(_columns(out, 6), [(0, "日"), (2, "x"), (3, "本"), (5, " ")])
        Screen.use_rep = True
        try:
            scr.text(0, 0, "日日日日日日", "accent", "winBg")
            out = scr.render(PAL, full=True)
            self.assertNotIn("b", _plain(out).replace("日", ""))  # wide glyphs never REP-folded
            self.assertEqual(_plain(out), "日日日")
        finally:
            Screen.use_rep = False

    def test_ascii_paths_unchanged(self):
        scr = Screen(5, 1)
        scr.clear()
        scr.text(0, 0, "abcdefg", "text", "winBg")
        self.assertEqual(_row(scr), list("abcde"))
        scr.text(-2, 0, "abcdefg", "text", "winBg")
        self.assertEqual(_row(scr), list("cdefg"))


if __name__ == "__main__":
    unittest.main()
