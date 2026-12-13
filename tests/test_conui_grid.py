"""
``widgets_layout.Grid``: children placed in the cells of a row/column grid.

Headless, like the rest of the suite: build the container, call ``layout()``
(or compose a frame through a real ``App``) and assert on child rects, the
focus ring, mouse routing and cells.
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

from console_ui import spec  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import (Button, Label, ListBox, Panel, TextInput,  # noqa: E402
                                Widget)
from console_ui.widgets_layout import Flex, Grid, place  # noqa: E402


def _rect(w):
    return w.x, w.y, w.w, w.h


def _app(cols=60, rows=20):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


def _box(items=()):
    """A widget that fills any rect it is given (stretch "both")."""
    return ListBox(0, 0, list(items), w=10, h=3)


def _boxes(n):
    return [_box() for _ in range(n)]


def _rows(scr):
    return ["".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])
            for y in range(scr.rows)]


def _draw(w, cols, rows):
    app = _app(cols, rows)
    scr = Screen(cols, rows)
    w.draw(scr, app.palette, app, False)
    return scr


class TestGridCells(unittest.TestCase):
    def test_explicit_cells(self):
        a, b, c = _boxes(3)
        Grid(0, 0, 40, 20, rows=[5, "1fr"], columns=[10, "1fr"],
             children=[a, b, c], cells=[[0, 0], [0, 1], [1, 1]])
        self.assertEqual(_rect(a), (0, 0, 10, 5))
        self.assertEqual(_rect(b), (10, 0, 30, 5))
        self.assertEqual(_rect(c), (10, 5, 30, 15))

    def test_children_without_a_cell_flow_row_by_row(self):
        a, b, c, d, e = _boxes(5)
        Grid(0, 0, 30, 20, columns=["1fr", "1fr", "1fr"], children=[a, b, c, d, e])
        self.assertEqual(_rect(a), (0, 0, 10, 10))
        self.assertEqual(_rect(c), (20, 0, 10, 10))
        self.assertEqual(_rect(d), (0, 10, 10, 10))
        self.assertEqual(_rect(e), (10, 10, 10, 10))

    def test_flow_skips_cells_taken_explicitly(self):
        a, b, c = _boxes(3)
        Grid(0, 0, 30, 20, columns=["1fr", "1fr"], children=[a, b, c],
             cells=[None, [0, 0], None])
        self.assertEqual(_rect(b), (0, 0, 15, 10))
        self.assertEqual(_rect(a), (15, 0, 15, 10))
        self.assertEqual(_rect(c), (0, 10, 15, 10))

    def test_flow_skips_cells_under_a_span(self):
        wide, a, b = _boxes(3)
        Grid(0, 0, 30, 20, columns=2, children=[wide, a, b], cells=[[0, 0, 1, 2]])
        self.assertEqual(_rect(wide), (0, 0, 30, 10))
        self.assertEqual(_rect(a), (0, 10, 15, 10))
        self.assertEqual(_rect(b), (15, 10, 15, 10))

    def test_an_int_is_that_many_default_tracks(self):
        a, b, c, d = _boxes(4)
        Grid(0, 0, 20, 10, rows=2, columns=2, children=[a, b, c, d])
        self.assertEqual(_rect(d), (10, 5, 10, 5))

    def test_no_columns_is_one_column(self):
        a, b = _boxes(2)
        Grid(0, 0, 20, 10, children=[a, b])
        self.assertEqual(_rect(a), (0, 0, 20, 5))
        self.assertEqual(_rect(b), (0, 5, 20, 5))

    def test_spans(self):
        top, left, right = _boxes(3)
        Grid(0, 0, 30, 20, rows=["1fr", "1fr"], columns=["1fr", "1fr", "1fr"],
             children=[top, left, right],
             cells=[[0, 0, 1, 3], [1, 0], [1, 1, 1, 2]])
        self.assertEqual(_rect(top), (0, 0, 30, 10))
        self.assertEqual(_rect(left), (0, 10, 10, 10))
        self.assertEqual(_rect(right), (10, 10, 20, 10))

    def test_a_row_span(self):
        side, a, b = _boxes(3)
        Grid(0, 0, 30, 20, rows=2, columns=2, children=[side, a, b],
             cells=[[0, 0, 2, 1], [0, 1], [1, 1]])
        self.assertEqual(_rect(side), (0, 0, 15, 20))
        self.assertEqual(_rect(b), (15, 10, 15, 10))

    def test_a_span_covers_the_gaps_inside_it(self):
        a, wide = _boxes(2)
        Grid(0, 0, 31, 4, columns=["1fr", "1fr", "1fr"], gap=1,
             children=[a, wide], cells=[[0, 0], [0, 1, 1, 2]])
        self.assertEqual(_rect(a), (0, 0, 10, 4))
        self.assertEqual(_rect(wide), (11, 0, 20, 4))

    def test_a_hidden_child_takes_no_cell(self):
        a, b, c = _boxes(3)
        b.hidden = True
        grid = Grid(0, 0, 20, 10, columns=2, children=[a, b, c])
        self.assertEqual(_rect(a), (0, 0, 10, 10))
        self.assertEqual(_rect(c), (10, 0, 10, 10))
        self.assertEqual(grid.children(), (a, c))

    def test_false_as_a_cell_leaves_the_child_out(self):
        a, b = _boxes(2)
        grid = Grid(0, 0, 20, 10, columns=2, children=[a, b], cells=[False, None])
        self.assertEqual(grid.children(), (b,))
        self.assertEqual(_rect(b), (0, 0, 20, 10))


class TestGridTracks(unittest.TestCase):
    def test_default_tracks_fit_a_form(self):
        name, email = Label(0, 0, "Name"), Label(0, 0, "Email")
        f1, f2 = TextInput(0, 0), TextInput(0, 0)
        Grid(0, 0, 40, 10, columns=2, children=[name, f1, email, f2])
        self.assertEqual(_rect(name), (0, 0, 4, 1))
        self.assertEqual(_rect(f1), (5, 0, 35, 1))
        self.assertEqual(_rect(email), (0, 1, 5, 1))
        self.assertEqual(_rect(f2), (5, 1, 35, 1))

    def test_an_auto_track_is_its_largest_child(self):
        short, long_, body = ListBox(0, 0, [], w=6, h=3), ListBox(0, 0, [], w=14, h=3), _box()
        Grid(0, 0, 40, 10, rows=2, columns=["auto", "1fr"],
             children=[short, body, long_], cells=[[0, 0], [0, 1, 2, 1], [1, 0]])
        self.assertEqual((short.w, long_.w), (14, 14))
        self.assertEqual(_rect(body), (14, 0, 26, 10))

    def test_an_auto_track_ignores_children_that_span(self):
        a, f1 = Label(0, 0, "A"), TextInput(0, 0)
        note = Label(0, 0, "A caption across both columns")
        Grid(0, 0, 40, 5, columns=["auto", "1fr"], children=[a, f1, note],
             cells=[None, None, [1, 0, 1, 2]])
        self.assertEqual(_rect(a), (0, 0, 1, 1))
        self.assertEqual(_rect(f1), (1, 0, 39, 1))
        self.assertEqual(_rect(note), (0, 1, note.w, 1))

    def test_gap_is_one_number_or_a_row_and_a_column_gap(self):
        a, b, c, d = _boxes(4)
        Grid(0, 0, 21, 11, rows=2, columns=2, gap=(1, 3), children=[a, b, c, d])
        self.assertEqual(_rect(a), (0, 0, 9, 5))
        self.assertEqual(_rect(d), (12, 6, 9, 5))
        Grid(0, 0, 21, 11, rows=2, columns=2, gap=1, children=[a, b, c, d])
        self.assertEqual(_rect(d), (11, 6, 10, 5))

    def test_pad_and_frame_come_off_first(self):
        a = _box()
        grid = Grid(0, 0, 20, 10, children=[a], frame="box", pad=1, title="Box")
        self.assertEqual(grid.inner_rect(), (2, 2, 16, 6))
        self.assertEqual(_rect(a), (2, 2, 16, 6))

    def test_minimums_hold_fr_tracks(self):
        a, b = _boxes(2)
        Grid(0, 0, 20, 10, columns=["1fr", "3fr"], min_col=8, children=[a, b])
        self.assertEqual((a.w, b.w), (8, 12))
        Grid(0, 0, 10, 20, rows=["1fr", "3fr"], min_row=8, children=[a, b])
        self.assertEqual((a.h, b.h), (8, 12))

    def test_bad_tracks_and_cells_are_refused_when_given(self):
        for kw in ({"rows": ["wide"]}, {"columns": ["0fr"]},
                   {"columns": 2, "cells": [[0, 5]]},
                   {"columns": 2, "cells": [[0, 1, 1, 2]]},
                   {"cells": [[0, 0, 0, 1]]}, {"cells": [[0]]},
                   {"cells": [[-1, 0]]}, {"cells": ["a"]}):
            with self.assertRaises(ValueError, msg=repr(kw)):
                Grid(0, 0, 20, 10, children=[_box()], **kw)


class TestGridAlignment(unittest.TestCase):
    def _one(self, child, align):
        Grid(0, 0, 20, 10, children=[child], rows=["1fr"], columns=["1fr"], align=align)
        return _rect(child)

    def test_a_resizable_child(self):
        self.assertEqual(self._one(ListBox(0, 0, [], w=10, h=4), "stretch"), (0, 0, 20, 10))
        self.assertEqual(self._one(ListBox(0, 0, [], w=10, h=4), "start"), (0, 0, 10, 4))
        self.assertEqual(self._one(ListBox(0, 0, [], w=10, h=4), "center"), (5, 3, 10, 4))
        self.assertEqual(self._one(ListBox(0, 0, [], w=10, h=4), "end"), (10, 6, 10, 4))

    def test_a_content_sized_child_is_moved_not_resized(self):
        ok = Button(0, 0, "OK")
        bw = ok.w
        self.assertEqual(self._one(ok, "stretch"), (0, 0, bw, 1))
        self.assertEqual(self._one(ok, "center"), ((20 - bw) // 2, 4, bw, 1))
        self.assertEqual(self._one(ok, "end"), (20 - bw, 9, bw, 1))

    def test_a_one_row_input_takes_the_width_only(self):
        self.assertEqual(self._one(TextInput(0, 0), "stretch"), (0, 0, 20, 1))

    def test_a_content_sized_child_that_does_not_fit_is_left_out(self):
        long, body = Button(0, 0, "A rather long caption"), _box()
        grid = Grid(0, 0, 14, 3, columns=[4, "1fr"], children=[long, body])
        self.assertEqual(grid.children(), (body,))


class TestGridChildren(unittest.TestCase):
    def test_add_remove_and_clear(self):
        a, b = _boxes(2)
        grid = Grid(0, 0, 30, 10, columns=["1fr", "1fr"])
        self.assertIs(grid.add(a), a)
        grid.add(b, row=1, col=1)
        self.assertEqual(_rect(a), (0, 0, 15, 5))
        self.assertEqual(_rect(b), (15, 5, 15, 5))
        grid.add(_box(), 0, 1, colspan=1)
        self.assertEqual(len(grid.children()), 3)
        grid.remove(b)
        self.assertEqual(_rect(a), (0, 0, 15, 10))
        grid.clear()
        self.assertEqual(grid.children(), ())

    def test_add_refuses_a_cell_outside_the_columns(self):
        grid = Grid(0, 0, 30, 10, columns=2)
        with self.assertRaises(ValueError):
            grid.add(_box(), 0, 2)

    def test_children_are_listed_row_by_row(self):
        a, b, c = _boxes(3)
        grid = Grid(0, 0, 30, 10, rows=2, columns=2, children=[a, b, c],
                    cells=[[1, 0], [0, 1], [0, 0]])
        self.assertEqual(grid.children(), (c, b, a))

    def test_layouts_nest_both_ways(self):
        side, x, y = _boxes(3)
        inner = Flex(children=[x, y])
        grid = Grid(0, 0, 40, 10, columns=[10, "1fr"], children=[side, inner])
        self.assertEqual(_rect(inner), (10, 0, 30, 10))
        self.assertEqual(_rect(y), (25, 0, 15, 10))
        p, q = _boxes(2)
        outer = Flex(0, 0, 40, 10, children=[Grid(columns=2, children=[p, q])])
        self.assertEqual(_rect(q), (20, 0, 20, 10))
        place(outer, 0, 0, 20, 10)
        self.assertEqual(_rect(q), (10, 0, 10, 10))
        self.assertEqual(_rect(grid), (0, 0, 40, 10))

    def test_stretch_is_both(self):
        self.assertEqual(Grid().stretch, "both")

    def test_a_child_below_its_minimum_size_is_left_out(self):
        box = _box()                                    # a boxed list: 3x3
        grid = Grid(0, 0, 30, 2, children=[box])
        self.assertEqual(grid.children(), ())
        place(grid, 0, 0, 30, 3)
        self.assertEqual(grid.children(), (box,))

    def test_fr_tracks_keep_their_childrens_minimum_so_the_first_survive(self):
        kids = _boxes(4)
        grid = Grid(0, 0, 20, 7, children=kids)          # one column, four rows
        self.assertEqual([k.h for k in kids[:2]], [3, 3])
        self.assertEqual(grid.children(), tuple(kids[:2]))
        place(grid, 0, 0, 20, 12)
        self.assertEqual(grid.children(), tuple(kids))


class TestGridVariants(unittest.TestCase):
    def test_a_variant_takes_over_when_there_is_room(self):
        a, b, c = _boxes(3)
        grid = Grid(0, 0, 80, 20, children=[a, b, c],
                    variants=[(60, 0, {"columns": 3})])
        self.assertEqual(_rect(a), (0, 0, 27, 20))
        self.assertEqual(_rect(b), (27, 0, 27, 20))
        self.assertEqual(_rect(c), (54, 0, 26, 20))
        place(grid, 0, 0, 40, 21)
        self.assertEqual(_rect(a), (0, 0, 40, 7))
        self.assertEqual(_rect(b), (0, 7, 40, 7))
        self.assertEqual(_rect(c), (0, 14, 40, 7))

    def test_the_largest_variant_that_fits_wins(self):
        a, b, c = _boxes(3)
        grid = Grid(0, 0, 120, 20, children=[a, b, c],
                    variants=[(100, 0, {"columns": 3}), (60, 0, {"columns": 2})])
        self.assertEqual((a.y, b.y, c.y), (0, 0, 0))
        place(grid, 0, 0, 80, 20)
        self.assertEqual((a.y, b.y, c.y), (0, 0, 10))
        place(grid, 0, 0, 40, 21)
        self.assertEqual((a.y, b.y, c.y), (0, 7, 14))

    def test_a_variant_can_ask_for_height(self):
        a, b = _boxes(2)
        grid = Grid(0, 0, 40, 20, columns=2, children=[a, b],
                    variants=[(0, 15, {"columns": 1})])
        self.assertEqual((a.h, b.y), (10, 10))
        place(grid, 0, 0, 40, 10)
        self.assertEqual((a.h, b.x), (10, 20))

    def test_room_is_measured_inside_frame_and_pad(self):
        a, b = _boxes(2)
        grid = Grid(0, 0, 62, 10, children=[a, b], frame="box",
                    variants=[(61, 0, {"columns": 2})])
        self.assertEqual(b.y, 5)                 # 60 inside the box: no variant
        place(grid, 0, 0, 63, 10)
        self.assertEqual(b.y, 1)

    def test_a_variant_can_move_and_hide_children(self):
        a, b, c = _boxes(3)
        grid = Grid(0, 0, 80, 20, children=[a, b, c],
                    variants=[(60, 0, {"columns": 2, "cells": [[0, 1], [0, 0], False]})])
        self.assertEqual(grid.children(), (b, a))
        self.assertEqual(_rect(a), (40, 0, 40, 20))
        place(grid, 0, 0, 40, 21)
        self.assertEqual(grid.children(), (a, b, c))

    def test_the_focus_ring_follows_the_variant(self):
        a, b, c = TextInput(0, 0), TextInput(0, 0), TextInput(0, 0)
        app = _app()
        grid = app.add(Grid(0, 1, 30, 6, children=[a, b, c],
                            variants=[(60, 0, {"columns": 3,
                                               "cells": [[0, 1], [0, 2], [0, 0]]})]))
        self.assertEqual(app._focus_ring(), [a, b, c])
        place(grid, 0, 1, 60, 6)
        self.assertEqual(app._focus_ring(), [c, a, b])

    def test_a_variant_is_checked_when_given(self):
        with self.assertRaises(ValueError):
            Grid(children=[_box()], variants=[(10, 0, {"columns": ["zz"]})])
        with self.assertRaises(ValueError):
            Grid(columns=3, children=[_box()], cells=[[0, 2]],
                 variants=[(50, 0, {"columns": 1})])
        with self.assertRaises(ValueError):
            Grid(children=[_box()], variants=[(10, 0, {"colums": 2})])
        with self.assertRaises(ValueError):
            Grid(children=[_box()], variants=[(10, {"columns": 2})])


class TestGridFill(unittest.TestCase):
    def test_fill_takes_the_page_and_follows_a_resize(self):
        app = _app(60, 20)
        a, b = _boxes(2)
        grid = app.add(Grid(columns=2, children=[a, b], fill=True))
        app._compose(app.screen)
        self.assertEqual(_rect(grid), (0, 1, 60, 18))
        self.assertEqual(_rect(b), (30, 1, 30, 18))
        app._dispatch(("RESIZE", 90, 30))
        app._compose(app.screen)
        self.assertEqual(_rect(b), (45, 1, 45, 28))

    def test_fill_is_ignored_once_a_parent_placed_it(self):
        app = _app(60, 20)
        inner = Grid(children=[_box()], fill=True)
        app.add(Flex(4, 4, 20, 6, children=[inner]))
        app._compose(app.screen)
        self.assertEqual(_rect(inner), (4, 4, 20, 6))

    def test_variants_and_resizes_in_the_real_loop(self):
        app = _app(100, 30)
        a, b, c = TextInput(0, 0), _box(["x"]), Panel(0, 0, 4, 4, "Body")
        grid = app.add(Grid(children=[a, b, c], rows=[1, "1fr", "1fr"], fill=True,
                            variants=[(80, 0, {"rows": [1, "1fr"], "columns": [20, "1fr"],
                                               "cells": [[0, 0, 1, 2], [1, 0], [1, 1]]})]))
        frames = Harness(app, size=(100, 30)).run([
            ["x"], [("RESIZE", 40, 12)], ["TAB", "y"], [("RESIZE", 3, 2)],
            [("RESIZE", 1, 1)], ["TAB"], [("RESIZE", 90, 24)], ["CTRL_Q"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (90, 24))
        self.assertEqual(_rect(grid), (0, 1, 90, 22))
        self.assertEqual(_rect(a), (0, 1, 90, 1))
        self.assertEqual(_rect(b), (0, 2, 20, 21))
        self.assertEqual(_rect(c), (20, 2, 70, 21))
        self.assertEqual(a.value[:1], "x")


class TestGridInput(unittest.TestCase):
    def test_a_click_reaches_the_child_in_the_cell(self):
        app = _app()
        a, b, c, d = _boxes(4)
        for w, items in ((a, "a"), (b, "b"), (c, "c"), (d, "d")):
            w.items = [items + str(i) for i in range(3)]
        app.add(Grid(0, 1, 40, 10, rows=2, columns=2, children=[a, b, c, d]))
        app._dispatch(("MOUSE_DOWN", 22, 8, 0))
        self.assertIs(app.focused(), d)
        self.assertEqual(d.sel, 1)

    def test_tab_walks_the_cells_row_by_row(self):
        app = _app()
        kids = [TextInput(0, 0) for _ in range(4)]
        app.add(Grid(0, 1, 40, 4, columns=2, children=kids))
        seen = []
        for _ in range(4):
            seen.append(app.focused())
            app._dispatch("TAB")
        self.assertEqual(seen, kids)


class TestGridJoin(unittest.TestCase):
    def _four(self):
        return [Panel(0, 0, 4, 4, t) for t in "ABCD"]

    def test_four_joined_panes_meet_in_a_cross(self):
        grid = Grid(0, 0, 25, 9, rows=2, columns=2, join=True, children=self._four())
        rows = _rows(_draw(grid, 25, 9))
        self.assertEqual(rows[0], "┌─┤ A ├─────┬─┤ B ├─────┐")
        self.assertEqual(rows[2], "│           │           │")
        self.assertEqual(rows[4], "├─┤ C ├─────┼─┤ D ├─────┤")
        self.assertEqual(rows[8], "└───────────┴───────────┘")

    def test_joined_cells_overlap_by_one(self):
        kids = self._four()
        Grid(0, 0, 25, 9, rows=2, columns=2, join=True, children=kids)
        self.assertEqual([_rect(k) for k in kids],
                         [(0, 0, 13, 5), (12, 0, 13, 5), (0, 4, 13, 5), (12, 4, 13, 5)])

    def test_a_span_joins_its_neighbours_with_tees(self):
        side, top, low = Panel(0, 0, 4, 4, "S"), Panel(0, 0, 4, 4, "T"), Panel(0, 0, 4, 4, "L")
        grid = Grid(0, 0, 25, 9, rows=2, columns=2, join=True,
                    children=[side, top, low], cells=[[0, 0, 2, 1], [0, 1], [1, 1]])
        rows = _rows(_draw(grid, 25, 9))
        self.assertEqual(rows[0], "┌─┤ S ├─────┬─┤ T ├─────┐")
        self.assertEqual(rows[4], "│           ├─┤ L ├─────┤")
        self.assertEqual(rows[8], "└───────────┴───────────┘")

    def test_the_left_pane_keeps_its_scrollbar_beside_a_tall_neighbour(self):
        items = ["item %d" % i for i in range(40)]
        alone = ListBox(0, 0, items, w=13, h=5)
        want = "".join(_draw(alone, 30, 5).ch[y * 30 + 12] for y in range(5))
        self.assertIn("█", want)
        left = ListBox(0, 0, items, w=4, h=4)
        low, tall = Panel(0, 0, 4, 4, "Low"), Panel(0, 0, 4, 4, "Tall")
        grid = Grid(0, 0, 25, 9, rows=2, columns=2, join=True,
                    children=[left, tall, low], cells=[[0, 0], [0, 1, 2, 1], [1, 0]])
        self.assertEqual(_rect(left), (0, 0, 13, 5))
        scr = _draw(grid, 30, 9)
        got = "".join(scr.ch[y * 30 + 12] for y in range(5))
        self.assertEqual(got[:4], want[:4])
        self.assertEqual(got[4], "┤")
        self.assertIs(grid.child_at(12, 2), left)
        self.assertIs(grid.child_at(12, 4), low)
        self.assertIs(grid.child_at(12, 6), low)
        self.assertIs(grid.child_at(13, 2), tall)

    def test_joined_cells_that_do_not_fit_stay_inside(self):
        kids = [Panel(0, 0, 4, 4, t) for t in "ABCDEF"]
        grid = Grid(0, 0, 20, 4, join=True, children=kids)   # one column
        self.assertEqual(grid.children(), (kids[0],))
        self.assertEqual(_rect(kids[0]), (0, 0, 20, 3))
        place(grid, 0, 0, 20, 7)
        self.assertEqual(grid.children(), tuple(kids[:3]))
        self.assertEqual([(k.y, k.h) for k in kids[:3]], [(0, 3), (2, 3), (4, 3)])
        for k in grid.children():
            self.assertLessEqual(k.y + k.h, 7)

    def test_join_needs_every_child_boxed(self):
        kids = self._four()
        kids[2].frame = "none"
        grid = Grid(0, 0, 25, 9, rows=2, columns=2, join=True, gap=1, children=kids)
        self.assertFalse(grid.joined())
        self.assertEqual(_rect(kids[3]), (13, 5, 12, 4))


class TestGridDrawing(unittest.TestCase):
    def test_a_frameless_grid_paints_only_its_children(self):
        grid = Grid(0, 0, 20, 3, children=[Label(0, 0, "ab")], pad=1)
        scr = Screen(20, 3)
        scr.fill(0, 0, 20, 3, "~", "text", "desktopBg")
        grid.draw(scr, {}, _app(20, 3), False)
        self.assertEqual(_rows(scr), ["~" * 20, "~ab" + "~" * 17, "~" * 20])

    def test_a_boxed_grid_draws_its_frame_and_title(self):
        grid = Grid(0, 0, 20, 4, children=[Label(0, 0, "ab")], frame="box", title="Box")
        rows = _rows(_draw(grid, 20, 4))
        self.assertEqual(rows[0], "┌─ Box ────────────┐")
        self.assertEqual(rows[1], "│ab                │")


class TestGridSpec(unittest.TestCase):
    def _grid(self):
        return Grid(2, 3, 60, 12, rows=[1, "1fr"], columns=["auto", "1fr", 10],
                    gap=[0, 1], pad=[1, 2], align="start", title="Form", frame="box",
                    min_row=2, min_col=4,
                    children=[Label(0, 0, "Name"), ListBox(0, 0, ["a"], w=8, h=3),
                              Button(0, 0, "Go")],
                    cells=[[0, 0], [1, 0, 1, 2], None],
                    variants=[[80, 0, {"columns": 2, "cells": [None, None, False]}]])

    def test_round_trip_through_a_spec(self):
        grid = self._grid()
        d = grid.to_spec()
        self.assertEqual(d["kind"], "grid")
        self.assertEqual(d["cells"], [[0, 0], [1, 0, 1, 2], None])
        again = Widget.from_spec(d)
        self.assertIsInstance(again, Grid)
        self.assertEqual(again.to_spec(), d)
        self.assertEqual([_rect(c) for c in again.children()],
                         [_rect(c) for c in grid.children()])

    def test_tuples_are_stored_as_lists(self):
        grid = Grid(rows=("1fr",), columns=("1fr", 4), gap=(1, 2), children=[_box()],
                    cells=[(0, 1)], variants=[(50, 0, {"cells": [(0, 0)]})])
        d = grid.to_spec()
        self.assertEqual(d["rows"], ["1fr"])
        self.assertEqual(d["columns"], ["1fr", 4])
        self.assertEqual(d["gap"], [1, 2])
        self.assertEqual(d["cells"], [[0, 1]])
        self.assertEqual(d["variants"], [[50, 0, {"cells": [[0, 0]]}]])

    def test_a_spec_loads_through_the_page_loader(self):
        built = spec.load_widget(self._grid().to_spec())
        self.assertEqual(_rect(built), (2, 3, 60, 12))
        self.assertEqual(built.columns, ["auto", "1fr", 10])


if __name__ == "__main__":
    unittest.main()
