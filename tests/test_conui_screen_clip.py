"""
Clipping: ``Screen.push_clip`` / ``pop_clip`` / ``clip`` restrict every write
to a rect, and the layout containers draw each child clipped to its own
box, so no child can paint over a neighbour.
"""
import os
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

from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import ListBox, Table, Widget  # noqa: E402
from console_ui.widgets_layout import Flex, Grid, SplitPane  # noqa: E402


def _scr(cols=12, rows=6):
    scr = Screen(cols, rows)
    scr.fill(0, 0, cols, rows, "~", "text", "desktopBg")
    return scr


def _rows(scr):
    return ["".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])
            for y in range(scr.rows)]


def _painted(scr):
    return {(i % scr.cols, i // scr.cols) for i, ch in enumerate(scr.ch) if ch != "~"}


class TestClipPrimitives(unittest.TestCase):
    def test_put_outside_the_clip_is_ignored(self):
        scr = _scr()
        scr.push_clip(2, 1, 3, 2)
        for x in range(12):
            for y in range(6):
                scr.put(x, y, "X", "text", "winBg")
        self.assertEqual(_painted(scr), {(x, y) for x in (2, 3, 4) for y in (1, 2)})

    def test_text_is_cut_at_both_edges(self):
        scr = _scr()
        scr.push_clip(3, 0, 4, 6)
        scr.text(0, 2, "abcdefghijkl", "text", "winBg")
        self.assertEqual(_rows(scr)[2], "~~~defg~~~~~")

    def test_fill_hline_vline_and_box(self):
        scr = _scr()
        scr.push_clip(1, 1, 5, 3)
        scr.fill(0, 0, 12, 6, "#", "text", "winBg")
        self.assertEqual(_painted(scr), {(x, y) for x in range(1, 6) for y in range(1, 4)})
        scr = _scr()
        scr.push_clip(1, 1, 5, 3)
        scr.vline(2, 0, 6, "|", "text", "winBg")
        scr.hline(0, 2, 12, "-", "text", "winBg")
        self.assertEqual(_rows(scr)[1:4], ["~~|~~~~~~~~~", "~-----~~~~~~", "~~|~~~~~~~~~"])
        scr = _scr()
        scr.push_clip(0, 0, 4, 3)
        scr.box(0, 0, 8, 5)
        self.assertEqual(_rows(scr)[:4], ["┌───~~~~~~~~", "│   ~~~~~~~~", "│   ~~~~~~~~",
                                          "~~~~~~~~~~~~"])

    def test_a_wide_glyph_cut_by_the_clip_becomes_a_space(self):
        scr = _scr()
        scr.push_clip(0, 0, 3, 6)
        scr.text(0, 0, "a世界", "text", "winBg")       # 世 would need cells 1-2, 界 3-4
        self.assertEqual(scr.ch[0:4], ["a", "世", "", "~"])
        scr = _scr()
        scr.push_clip(0, 0, 2, 6)
        scr.text(0, 0, "a世", "text", "winBg")          # 世 straddles the edge
        self.assertEqual(scr.ch[0:3], ["a", " ", "~"])
        scr = _scr()
        scr.push_clip(0, 0, 2, 6)
        scr.put(1, 0, "世", "text", "winBg")
        self.assertEqual(scr.ch[0:3], ["~", " ", "~"])

    def test_shadow_and_put_border_respect_the_clip(self):
        scr = _scr()
        scr.shadow_style = "solid"      # alpha leaves the glyphs _painted reads
        scr.push_clip(0, 0, 4, 6)
        scr.shadow(0, 0, 3, 2)                          # falls at x 3..4, y 1..2
        self.assertEqual({p for p in _painted(scr)}, {(3, 1), (3, 2), (2, 2)})
        scr = _scr()
        scr.push_clip(0, 0, 1, 1)
        scr.put_border(5, 5, "tl", "border", "winBg", join=True)
        self.assertEqual(_painted(scr), set())


class TestClipStack(unittest.TestCase):
    def test_a_clip_narrows_the_one_around_it(self):
        scr = _scr()
        scr.push_clip(2, 0, 6, 6)
        scr.push_clip(0, 1, 5, 2)                       # overlap: x 2..4, y 1..2
        scr.fill(0, 0, 12, 6, "#")
        self.assertEqual(_painted(scr), {(x, y) for x in (2, 3, 4) for y in (1, 2)})
        self.assertEqual(scr.clip_rect, (2, 1, 5, 3))

    def test_pop_restores_the_outer_clip(self):
        scr = _scr()
        scr.push_clip(2, 0, 6, 6)
        scr.push_clip(0, 1, 5, 2)
        scr.pop_clip()
        self.assertEqual(scr.clip_rect, (2, 0, 8, 6))
        scr.pop_clip()
        self.assertEqual(scr.clip_rect, (0, 0, 12, 6))
        scr.fill(0, 0, 12, 6, "#")
        self.assertEqual(len(_painted(scr)), 72)

    def test_an_empty_intersection_writes_nothing(self):
        scr = _scr()
        scr.push_clip(0, 0, 2, 2)
        scr.push_clip(5, 5, 3, 3)
        scr.fill(0, 0, 12, 6, "#")
        scr.text(0, 0, "hello")
        scr.put(5, 5, "x")
        self.assertEqual(_painted(scr), set())

    def test_a_clip_never_reaches_past_the_screen(self):
        scr = _scr()
        scr.push_clip(-5, -5, 100, 100)
        self.assertEqual(scr.clip_rect, (0, 0, 12, 6))

    def test_the_context_manager_pops_even_on_an_error(self):
        scr = _scr()
        with scr.clip(1, 1, 2, 2):
            self.assertEqual(scr.clip_rect, (1, 1, 3, 3))
        self.assertEqual(scr.clip_rect, (0, 0, 12, 6))
        with self.assertRaises(RuntimeError):
            with scr.clip(1, 1, 2, 2):
                raise RuntimeError("boom")
        self.assertEqual(scr.clip_rect, (0, 0, 12, 6))

    def test_pop_without_a_push_is_harmless(self):
        scr = _scr()
        scr.pop_clip()
        self.assertEqual(scr.clip_rect, (0, 0, 12, 6))

    def test_resize_and_a_new_frame_drop_every_clip(self):
        scr = _scr()
        scr.push_clip(1, 1, 2, 2)
        scr.resize(20, 8)
        self.assertEqual(scr.clip_rect, (0, 0, 20, 8))
        scr.push_clip(1, 1, 2, 2)
        scr.begin_frame()
        self.assertEqual(scr.clip_rect, (0, 0, 20, 8))
        scr.end_frame()

    def test_a_full_screen_clip_changes_nothing(self):
        def paint(scr):
            scr.fill(0, 0, 12, 6, " ", "text", "winBg")
            scr.box(1, 0, 10, 5)
            scr.text(2, 1, "héllo 世界 ok", "text", "winBg")
            scr.shadow(1, 0, 8, 4)
            return list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)

        plain, clipped = Screen(12, 6), Screen(12, 6)
        clipped.push_clip(0, 0, 12, 6)
        self.assertEqual(paint(plain), paint(clipped))


class _Spiller(Widget):
    """Paints a row twice as long as it is wide."""

    kind = "spiller-test"
    stretch = "both"

    def __init__(self, ch):
        super().__init__(0, 0, 4, 1, focusable=False)
        self.ch = ch

    def draw(self, scr, t, app, focused):
        for yy in range(self.y - 1, self.y + self.h + 1):
            scr.text(self.x - 2, yy, self.ch * (self.w * 2 + 4), "text", "winBg")


def _app(cols, rows):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


class TestLayoutsClipTheirChildren(unittest.TestCase):
    def _draw(self, w, cols, rows):
        scr = _scr(cols, rows)
        w.draw(scr, {}, _app(cols, rows), False)
        return _rows(scr)

    def test_flex_children_cannot_paint_over_each_other(self):
        flex = Flex(1, 1, 10, 2, children=[_Spiller("a"), _Spiller("b")])
        self.assertEqual(self._draw(flex, 12, 4),
                         ["~~~~~~~~~~~~", "~aaaaabbbbb~", "~aaaaabbbbb~", "~~~~~~~~~~~~"])

    def test_grid_children_cannot_paint_over_each_other(self):
        grid = Grid(0, 0, 8, 2, rows=2, columns=2,
                    children=[_Spiller(c) for c in "abcd"])
        self.assertEqual(self._draw(grid, 10, 3),
                         ["aaaabbbb~~", "ccccdddd~~", "~~~~~~~~~~"])

    def test_splitpane_panes_cannot_paint_over_each_other(self):
        sp = SplitPane(0, 0, 9, 3, first=_Spiller("a"), second=_Spiller("b"))
        for child in (sp.first, sp.second):
            child.frame = "none"
        sp.layout()
        rows = self._draw(sp, 11, 4)
        self.assertEqual(rows[:3], ["aaaa│bbbb~~"] * 3)
        self.assertEqual(rows[3], "~~~~~~~~~~~")

    def test_a_child_is_clipped_to_the_layout_too(self):
        tall = _Spiller("z")
        flex = Flex(2, 1, 6, 1, children=[tall], pad=0)
        self.assertEqual(self._draw(flex, 10, 3),
                         ["~~~~~~~~~~", "~~zzzzzz~~", "~~~~~~~~~~"])

    def test_the_clip_is_gone_after_the_layout_drew(self):
        scr = _scr(12, 4)
        Flex(1, 1, 10, 2, children=[_Spiller("a")]).draw(scr, {}, _app(12, 4), False)
        self.assertEqual(scr.clip_rect, (0, 0, 12, 4))

    def test_a_child_that_raises_does_not_leave_a_clip_behind(self):
        class Boom(Widget):
            stretch = "both"

            def draw(self, scr, t, app, focused):
                raise RuntimeError("boom")

        scr = _scr(12, 4)
        flex = Flex(1, 1, 10, 2, children=[Boom(0, 0, 3, 1)])
        with self.assertRaises(RuntimeError):
            flex.draw(scr, {}, _app(12, 4), False)
        self.assertEqual(scr.clip_rect, (0, 0, 12, 4))

    def test_a_plain_table_wider_than_its_track_is_shown_clipped(self):
        cols = [{"title": "Name", "w": 12}, {"title": "Size", "w": 10}]
        table = Table(0, 0, cols, [["alpha", "1"], ["beta", "2"]], h=5)
        other = ListBox(0, 0, ["x"], w=4, h=3)
        flex = Flex(0, 0, 24, 5, children=[table, other], sizes=[12, "1fr"])
        self.assertEqual(table.min_wh, (3, 3))
        self.assertEqual(flex.children(), (table, other))
        rows = self._draw(flex, 26, 6)
        for row in rows[:5]:
            self.assertEqual(row[24:], "~~", row)        # nothing past the flex
        self.assertEqual(rows[0][12], "┌")              # the list's corner is intact
        self.assertEqual(rows[1][12], "│")


if __name__ == "__main__":
    unittest.main()
