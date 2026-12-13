"""
Layout follow-ups (2.11): the content size of a layout (``natural()``),
``Flex(wrap=True)``, a ``fill`` layout inside ``ScrollView`` and
``Collapsible``, and ``FieldRow`` taking the width a layout gives it.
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
from console_ui.forms import FieldRow  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import (Button, Label, ListBox, TextInput, Widget,  # noqa: E402
                                place)
from console_ui.widgets_layout import (Collapsible, Flex, Grid,  # noqa: E402
                                       ScrollView)


def _rect(w):
    return w.x, w.y, w.w, w.h


def _box(w=10, h=3):
    return ListBox(0, 0, [], w=w, h=h)


def _app(cols=80, rows=30):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


def _draw(w, cols=80, rows=30):
    app = _app(cols, rows)
    scr = Screen(cols, rows)
    w.draw(scr, app.palette, app, False)
    return scr


def _buttons(*labels):
    return [Button(0, 0, t) for t in labels]


class TestNaturalSize(unittest.TestCase):
    def test_a_row_is_the_sum_along_and_the_largest_across(self):
        ok = Button(0, 0, "OK")
        flex = Flex(children=[Label(0, 0, "Name"), ok], gap=1)
        self.assertEqual(flex.natural(), (4 + 1 + ok.w, 1))

    def test_a_column(self):
        ok = Button(0, 0, "OK")
        flex = Flex(orientation="v", children=[Label(0, 0, "Name"), ok], gap=1)
        self.assertEqual(flex.natural(), (ok.w, 3))

    def test_pad_and_frame_are_included(self):
        ok = Button(0, 0, "OK")
        flex = Flex(children=[Label(0, 0, "Name"), ok], gap=1, pad=(1, 2), frame="box")
        self.assertEqual(flex.natural(), (4 + 1 + ok.w + 4 + 2, 1 + 2 + 2))

    def test_a_fixed_track_counts_as_its_size(self):
        flex = Flex(children=[_box(), _box()], sizes=[30, None])
        self.assertEqual(flex.natural(), (40, 3))

    def test_hidden_children_do_not_count(self):
        a, b = _box(), _box()
        b.hidden = True
        self.assertEqual(Flex(children=[a, b], gap=2).natural(), (10, 3))

    def test_it_does_not_depend_on_the_rect_the_layout_has(self):
        flex = Flex(children=[_box(), _box()])
        before = flex.natural()
        place(flex, 3, 3, 200, 50)
        self.assertEqual(flex.natural(), before)
        self.assertEqual(before, (20, 3))

    def test_a_nested_layout_reports_its_own_content(self):
        ok = Button(0, 0, "OK")
        inner = Flex(children=[Label(0, 0, "Name"), ok], gap=1)
        outer = Flex(orientation="v", children=[inner, Label(0, 0, "x")])
        self.assertEqual(outer.natural(), (4 + 1 + ok.w, 2))

    def test_a_grid_adds_up_its_tracks(self):
        grid = Grid(columns=2, gap=(0, 1),
                    children=[Label(0, 0, "Name"), TextInput(0, 0, w=22),
                              Label(0, 0, "Email"), TextInput(0, 0, w=22)])
        self.assertEqual(grid.natural(), (5 + 1 + 22, 2))

    def test_a_grid_with_fixed_tracks_and_explicit_cells(self):
        grid = Grid(columns=[10, None], rows=[2, None], children=[_box(), _box()],
                    cells=[[0, 0], [1, 1]])
        self.assertEqual(grid.natural(), (20, 5))

    def test_an_empty_layout_needs_nothing(self):
        self.assertEqual(Flex().natural(), (0, 0))
        self.assertEqual(Grid().natural(), (0, 0))
        self.assertEqual(Flex(frame="box", pad=1).natural(), (4, 4))


class TestNestedLayoutsInAutoTracks(unittest.TestCase):
    def _bar(self):
        self.ok = Button(0, 0, "OK")
        self.name = Label(0, 0, "Name")
        return Flex(children=[self.name, self.ok], gap=1)

    def test_an_auto_track_gives_a_nested_flex_its_content_width(self):
        bar, body = self._bar(), _box()
        Flex(0, 0, 60, 5, children=[bar, body], sizes=["auto", "1fr"])
        width = 4 + 1 + self.ok.w
        self.assertEqual(_rect(bar), (0, 0, width, 5))
        self.assertEqual(_rect(self.ok), (5, 0, self.ok.w, 1))
        self.assertEqual(_rect(body), (width, 0, 60 - width, 5))

    def test_without_stretch_a_nested_flex_keeps_its_content_size(self):
        bar = self._bar()
        Flex(0, 0, 60, 5, children=[bar], sizes=["auto"], align="end")
        self.assertEqual(_rect(bar), (0, 4, 4 + 1 + self.ok.w, 1))

    def test_a_grid_auto_column_fits_a_nested_flex(self):
        bar, body = self._bar(), _box()
        Grid(0, 0, 60, 6, columns=["auto", "1fr"], children=[bar, body])
        self.assertEqual(bar.w, 4 + 1 + self.ok.w)
        self.assertEqual(body.x, bar.w)

    def test_the_default_track_for_a_nested_layout_is_still_a_share(self):
        bar, body = self._bar(), _box()
        Flex(0, 0, 60, 5, children=[bar, body])
        self.assertEqual((bar.w, body.w), (30, 30))


class TestWrap(unittest.TestCase):
    def test_children_flow_onto_the_next_line(self):
        one, two, three, four = _buttons("One", "Two", "Three", "Four")
        flex = Flex(0, 0, 20, 5, wrap=True, gap=1, children=[one, two, three, four])
        self.assertEqual((one.w, two.w, three.w, four.w), (7, 7, 9, 8))
        self.assertEqual([_rect(b) for b in (one, two, three, four)],
                         [(0, 0, 7, 1), (8, 0, 7, 1), (0, 2, 9, 1), (10, 2, 8, 1)])
        self.assertEqual(flex.children(), (one, two, three, four))

    def test_a_wider_container_takes_them_on_one_line(self):
        kids = _buttons("One", "Two", "Three", "Four")
        Flex(0, 0, 60, 5, wrap=True, gap=1, children=kids)
        self.assertEqual([k.y for k in kids], [0, 0, 0, 0])
        self.assertEqual([k.x for k in kids], [0, 8, 16, 26])

    def test_a_growing_child_takes_what_its_line_has_left(self):
        name, field, ok = Label(0, 0, "Name"), TextInput(0, 0, w=10), Button(0, 0, "OK")
        Flex(0, 0, 30, 3, wrap=True, gap=1, children=[name, field, ok])
        self.assertEqual(_rect(field), (5, 0, 18, 1))
        self.assertEqual(_rect(ok), (24, 0, 6, 1))

    def test_the_same_children_reflow_when_narrower(self):
        name, field, ok = Label(0, 0, "Name"), TextInput(0, 0, w=10), Button(0, 0, "OK")
        flex = Flex(0, 0, 30, 3, wrap=True, gap=1, children=[name, field, ok])
        place(flex, 0, 0, 16, 3)
        self.assertEqual(_rect(field), (5, 0, 11, 1))
        self.assertEqual(_rect(ok), (0, 2, 6, 1))

    def test_lines_that_do_not_fit_are_left_out(self):
        kids = _buttons("One", "Two", "Three", "Four")
        flex = Flex(0, 0, 20, 1, wrap=True, gap=1, children=kids)
        self.assertEqual(flex.children(), tuple(kids[:2]))
        place(flex, 0, 0, 20, 3)
        self.assertEqual(flex.children(), tuple(kids))

    def test_a_resizable_child_shrinks_to_the_line_a_fixed_one_is_left_out(self):
        field = TextInput(0, 0, w=22)
        wide = Button(0, 0, "A rather long caption")
        flex = Flex(0, 0, 8, 5, wrap=True, children=[field, wide])
        self.assertEqual(_rect(field), (0, 0, 8, 1))
        self.assertEqual(flex.children(), (field,))

    def test_each_line_is_as_high_as_its_tallest_child(self):
        tall, ok, more = _box(10, 3), Button(0, 0, "OK"), Button(0, 0, "More")
        Flex(0, 0, 18, 8, wrap=True, gap=0, align="center", children=[tall, ok, more],
             sizes=["auto", None, None])
        self.assertEqual(_rect(tall), (0, 0, 10, 3))
        self.assertEqual(_rect(ok), (10, 1, 6, 1))          # centred in the 3-high line
        self.assertEqual(_rect(more), (0, 3, 8, 1))          # next line, below the list

    def test_justify_places_a_line_with_nothing_growing(self):
        a, b, c = _buttons("One", "Two", "Three")
        Flex(0, 0, 20, 3, wrap=True, gap=1, justify="end", children=[a, b, c])
        self.assertEqual((a.x, b.x), (5, 13))                 # 15 used, 5 spare
        self.assertEqual(c.x, 11)                             # a line of its own

    def test_a_column_wraps_into_further_columns(self):
        kids = _buttons("A", "B", "C", "D", "E")
        Flex(0, 0, 30, 4, orientation="v", wrap=True, gap=0, children=kids)
        self.assertEqual([(k.x, k.y) for k in kids],
                         [(0, 0), (0, 1), (0, 2), (0, 3), (5, 0)])

    def test_the_height_a_width_needs(self):
        flex = Flex(wrap=True, gap=1, children=_buttons("One", "Two", "Three", "Four"))
        self.assertEqual(flex.height_for(20), 3)
        self.assertEqual(flex.height_for(100), 1)
        self.assertEqual(flex.height_for(9), 7)
        self.assertEqual(flex.natural(), (7 + 7 + 9 + 8 + 3, 1))
        plain = Flex(orientation="v", children=_buttons("One", "Two"))
        self.assertEqual(plain.height_for(5), 2)

    def test_wrap_survives_a_spec_round_trip(self):
        flex = Flex(0, 0, 20, 5, wrap=True, gap=1, children=_buttons("One", "Two"))
        again = Widget.from_spec(flex.to_spec())
        self.assertTrue(again.wrap)
        self.assertEqual(again.to_spec(), flex.to_spec())
        self.assertFalse(Widget.from_spec(Flex().to_spec()).wrap)

    def test_join_is_ignored_when_wrapping(self):
        a, b = _box(), _box()
        flex = Flex(0, 0, 40, 5, wrap=True, join=True, gap=1, children=[a, b])
        self.assertFalse(flex.joined())
        self.assertEqual(b.x, a.x + a.w + 1)


class TestFillInsideScrollView(unittest.TestCase):
    def test_a_fill_layout_takes_the_viewport_width_and_its_own_height(self):
        fields = [TextInput(0, 0) for _ in range(10)]
        form = Flex(orientation="v", fill=True, children=fields)
        view = ScrollView(0, 0, 30, 6, children=[form])
        self.assertEqual(view.viewport(), (28, 4))
        self.assertEqual(_rect(form), (0, 0, 28, 10))
        self.assertEqual(view.content_height(), 10)
        self.assertEqual(_rect(fields[9]), (0, 9, 28, 1))

    def test_a_short_layout_fills_the_viewport(self):
        body = _box()
        view = ScrollView(0, 0, 30, 8, children=[Flex(orientation="v", fill=True, children=[body])])
        self.assertEqual(_rect(body), (0, 0, 28, 6))
        self.assertEqual(view.max_scroll(), 0)

    def test_it_follows_the_view_when_resized(self):
        form = Flex(orientation="v", fill=True, children=[TextInput(0, 0) for _ in range(3)])
        view = ScrollView(0, 0, 30, 6, children=[form])
        place(view, 0, 0, 50, 6)
        self.assertEqual(form.w, 48)
        view.w = 40
        _draw(view)
        self.assertEqual(form.w, 38)

    def test_a_wrapping_layout_reflows_and_scrolls(self):
        chips = _buttons(*["Tag %02d" % i for i in range(12)])          # 10 wide each
        flow = Flex(wrap=True, fill=True, gap=1, children=chips)
        view = ScrollView(0, 0, 36, 5, children=[flow])                   # 34 x 3 inside
        self.assertEqual(flow.w, 34)
        self.assertEqual(flow.h, flow.height_for(34))
        self.assertEqual(flow.height_for(34), 7)                          # 3 a line, 4 lines
        self.assertEqual(view.max_scroll(), 4)
        place(view, 0, 0, 70, 5)                                          # 68 inside: 6 a line
        self.assertEqual(flow.height_for(68), 3)
        self.assertEqual(view.max_scroll(), 0)

    def test_other_children_keep_their_content_coordinates(self):
        note = Label(2, 20, "far down")
        view = ScrollView(0, 0, 30, 6, children=[Flex(fill=True, children=[_box()]), note])
        _draw(view)
        self.assertEqual((note.x, note.y), (2, 20))
        self.assertEqual(view.content_height(), 21)

    def test_it_draws_and_scrolls_to_the_focused_child(self):
        app = _app(40, 12)
        fields = [TextInput(0, 0) for _ in range(10)]
        view = app.add(ScrollView(0, 1, 30, 6, children=[
            Flex(orientation="v", fill=True, children=fields)]))
        app._compose(app.screen)
        app._focus_widget(fields[8])
        app._compose(app.screen)
        self.assertGreaterEqual(view.scroll_y, 5)


class TestFieldRowInLayouts(unittest.TestCase):
    def _row(self, kind="text", value="v"):
        return FieldRow(0, 0, "name", "Name", {"kind": kind}, value,
                        label_w=10, control_w=12)

    def test_it_declares_the_width_as_resizable(self):
        row = self._row()
        self.assertEqual(row.stretch, "w")
        self.assertEqual(row.min_wh, (12, 1))

    def test_the_control_takes_the_extra_width(self):
        row = self._row()
        Flex(4, 2, 60, 1, children=[row])
        self.assertEqual(_rect(row), (4, 2, 60, 1))
        self.assertEqual(_rect(row.control), (14, 2, 50, 1))
        self.assertEqual(row.control_w, 50)
        self.assertEqual(row.value, "v")

    def test_a_checkbox_control_is_moved_not_widened(self):
        row = self._row("bool", "true")
        w0 = row.control.w
        Flex(4, 2, 60, 1, children=[row])
        self.assertEqual((row.control.x, row.control.y, row.control.w), (14, 2, w0))

    def test_moving_or_widening_the_row_by_hand_is_followed_at_draw(self):
        row = self._row()
        row.x, row.y, row.w = 7, 3, 40
        _draw(row)
        self.assertEqual(_rect(row.control), (17, 3, 30, 1))

    def test_the_error_mark_sits_at_the_new_right_edge(self):
        row = self._row()
        Flex(0, 0, 40, 1, children=[row])
        row.set_error("bad")
        scr = _draw(row)
        self.assertEqual(scr.ch[39], FieldRow.ERROR_MARK)

    def test_a_grid_column_of_rows_shares_one_width(self):
        rows = [self._row(), self._row()]
        Grid(0, 0, 50, 4, children=rows)
        self.assertEqual([r.w for r in rows], [50, 50])
        self.assertEqual([r.control.w for r in rows], [40, 40])

    def test_spec_round_trip_after_a_resize(self):
        row = self._row()
        Flex(0, 0, 60, 1, children=[row])
        again = Widget.from_spec(row.to_spec())
        self.assertEqual((again.w, again.label_w, again.control_w), (60, 10, 50))
        self.assertEqual(again.value, "v")


class TestCollapsibleWithALayoutBody(unittest.TestCase):
    def _section(self, is_open=True):
        self.fields = [TextInput(0, 0), TextInput(0, 0)]
        self.body = Flex(orientation="v", fill=True, children=self.fields)
        return Collapsible(2, 3, 30, "Section", children=[self.body], open=is_open)

    def test_the_body_sits_under_the_header_at_the_sections_width(self):
        fold = self._section()
        self.assertEqual(_rect(self.body), (2, 4, 30, 2))
        self.assertEqual(fold.h, 3)
        self.assertEqual(_rect(self.fields[1]), (2, 5, 30, 1))

    def test_it_follows_the_section_when_placed(self):
        fold = self._section()
        place(fold, 10, 6, 50, 1)
        self.assertEqual(_rect(self.body), (10, 7, 50, 2))
        self.assertEqual(fold.h, 3)

    def test_closed_it_is_just_the_header(self):
        fold = self._section(is_open=False)
        self.assertEqual(fold.h, 1)
        self.assertEqual(fold.children(), ())
        fold.set_open(True)
        self.assertEqual(fold.h, 3)
        self.assertEqual(_rect(self.body), (2, 4, 30, 2))

    def test_a_wrapping_body_changes_the_height_with_the_width(self):
        chips = _buttons(*["Tag %02d" % i for i in range(6)])
        fold = Collapsible(0, 0, 34, "Tags",
                           children=[Flex(wrap=True, fill=True, gap=1, children=chips)],
                           open=True)
        self.assertEqual(fold.h, 1 + 3)                 # 3 a line: 2 lines and a gap
        place(fold, 0, 0, 70, 1)
        self.assertEqual(fold.h, 1 + 1)

    def test_in_a_column_the_sections_stack_by_their_own_height(self):
        first, second = self._section(), None
        a_body = self.body
        second = self._section()
        column = Flex(0, 0, 40, 20, orientation="v", children=[first, second])
        self.assertEqual((first.y, first.h, second.y), (0, 3, 3))
        self.assertEqual(a_body.w, 40)
        first.set_open(False)
        column.layout()
        self.assertEqual(second.y, 1)


if __name__ == "__main__":
    unittest.main()
