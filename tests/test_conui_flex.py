"""
``widgets_layout.Flex``: children laid out in a row or a column.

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
from console_ui.testing import Harness, assert_frame  # noqa: E402
from console_ui.widgets import (Button, Checkbox, Label, ListBox, Panel,  # noqa: E402
                                TextInput, Widget)
from console_ui.widgets_layout import Flex, place  # noqa: E402

SNAPSHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "snapshots", "flex_basic.txt")


def _rect(w):
    return w.x, w.y, w.w, w.h


def _app(cols=60, rows=20):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


def _box(items=()):
    """A widget that fills any rect it is given (stretch "both")."""
    return ListBox(0, 0, list(items), w=10, h=3)


def _rows(scr):
    return ["".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])
            for y in range(scr.rows)]


def _draw(w, cols, rows, app=None):
    app = app or _app(cols, rows)
    scr = Screen(cols, rows)
    w.draw(scr, app.palette, app, False)
    return scr


class FakeApp:
    """A host with no ``_focus_ring`` and no ``page_rect``."""

    def __init__(self):
        self.widgets, self.focus_list, self.focus_idx = [], [], 0
        self.palette = {}

    def focused(self):
        return self.focus_list[self.focus_idx] if self.focus_list else None


class TestFlexSizes(unittest.TestCase):
    def test_default_sizes_label_input_button(self):
        label, field, ok = Label(0, 0, "Name"), TextInput(0, 0, w=10), Button(0, 0, "OK")
        bw = ok.w
        Flex(0, 0, 40, 1, children=[label, field, ok], gap=1)
        self.assertEqual(_rect(label), (0, 0, 4, 1))
        self.assertEqual(_rect(field), (5, 0, 40 - 4 - bw - 2, 1))
        self.assertEqual(_rect(ok), (40 - bw, 0, bw, 1))

    def test_fixed_and_fr_sizes_in_a_column(self):
        a, b, c = _box(), _box(), _box()
        Flex(2, 3, 30, 20, orientation="v", children=[a, b, c],
             sizes=[3, "1fr", "2fr"])
        self.assertEqual(_rect(a), (2, 3, 30, 3))
        self.assertEqual(_rect(b), (2, 6, 30, 6))
        self.assertEqual(_rect(c), (2, 12, 30, 11))

    def test_auto_is_the_size_the_child_was_built_with(self):
        a, b = ListBox(0, 0, [], w=12, h=3), _box()
        Flex(0, 0, 40, 5, children=[a, b], sizes=["auto", "1fr"])
        self.assertEqual(_rect(a), (0, 0, 12, 5))
        self.assertEqual(_rect(b), (12, 0, 28, 5))

    def test_auto_stays_the_built_size_after_a_resize(self):
        a, b = ListBox(0, 0, [], w=12, h=3), _box()
        flex = Flex(0, 0, 40, 5, children=[a, b], sizes=["auto", "1fr"])
        place(flex, 0, 0, 20, 5)
        place(flex, 0, 0, 60, 5)
        self.assertEqual(_rect(a), (0, 0, 12, 5))
        self.assertEqual(_rect(b), (12, 0, 48, 5))

    def test_row_and_col_are_aliases(self):
        a, b = _box(), _box()
        Flex(0, 0, 20, 10, orientation="col", children=[a, b])
        self.assertEqual(_rect(a), (0, 0, 20, 5))
        self.assertEqual(_rect(b), (0, 5, 20, 5))
        Flex(0, 0, 20, 10, orientation="row", children=[a, b])
        self.assertEqual(_rect(a), (0, 0, 10, 10))

    def test_gap_and_pad(self):
        a, b = _box(), _box()
        Flex(0, 0, 20, 10, children=[a, b], gap=2, pad=(1, 3))
        self.assertEqual(_rect(a), (3, 1, 6, 8))
        self.assertEqual(_rect(b), (11, 1, 6, 8))

    def test_a_frame_takes_its_inset_before_the_pad(self):
        a = _box()
        flex = Flex(0, 0, 20, 10, children=[a], frame="box", pad=1, title="Box")
        self.assertEqual(_rect(a), (2, 2, 16, 6))
        self.assertEqual(flex.inner_rect(), (2, 2, 16, 6))

    def test_minimums_hold_an_fr_child(self):
        a, b = _box(), _box()
        Flex(0, 0, 20, 4, children=[a, b], sizes=["1fr", "3fr"], mins=[8, 0])
        self.assertEqual((a.w, b.w), (8, 12))

    def test_a_bad_size_is_refused_when_given(self):
        with self.assertRaises(ValueError):
            Flex(0, 0, 20, 4, children=[_box()], sizes=["wide"])
        flex = Flex(0, 0, 20, 4)
        with self.assertRaises(ValueError):
            flex.add(_box(), "0fr")


class TestFlexAlignment(unittest.TestCase):
    def _row(self, align):
        child = ListBox(0, 0, [], w=10, h=3)
        Flex(0, 0, 30, 9, children=[child], sizes=[10], align=align)
        return _rect(child)

    def test_cross_axis_alignment(self):
        self.assertEqual(self._row("stretch"), (0, 0, 10, 9))
        self.assertEqual(self._row("start"), (0, 0, 10, 3))
        self.assertEqual(self._row("center"), (0, 3, 10, 3))
        self.assertEqual(self._row("end"), (0, 6, 10, 3))

    def test_main_axis_justify_when_nothing_grows(self):
        def xs(justify):
            a, b = Button(0, 0, "One"), Button(0, 0, "Two")
            Flex(0, 0, 40, 1, children=[a, b], gap=1, justify=justify)
            return a.x, b.x, a.w, b.w

        ax, bx, aw, bw = xs("start")
        self.assertEqual((ax, bx), (0, aw + 1))
        extra = 40 - aw - bw - 1
        self.assertEqual(xs("end")[:2], (extra, extra + aw + 1))
        self.assertEqual(xs("center")[:2], (extra // 2, extra // 2 + aw + 1))
        self.assertEqual(xs("between")[:2], (0, 40 - bw))

    def test_justify_does_nothing_when_a_child_grows(self):
        a, b = Button(0, 0, "One"), TextInput(0, 0, w=5)
        Flex(0, 0, 40, 1, children=[a, b], justify="end")
        self.assertEqual(a.x, 0)
        self.assertEqual(b.x + b.w, 40)


class TestFlexAndContentSizedWidgets(unittest.TestCase):
    def test_a_content_sized_child_is_moved_not_resized(self):
        ok = Button(0, 0, "OK")
        w0 = ok.w
        Flex(4, 2, 40, 5, children=[_box(), ok], sizes=["1fr", "1fr"])
        self.assertEqual(_rect(ok), (24, 2, w0, 1))

    def test_a_one_row_input_keeps_its_height_in_a_row(self):
        field = TextInput(0, 0, w=5)
        Flex(0, 0, 30, 5, children=[field])
        self.assertEqual(_rect(field), (0, 0, 30, 1))

    def test_a_content_sized_child_that_does_not_fit_is_left_out(self):
        long = Button(0, 0, "A rather long caption")
        short = Button(0, 0, "OK")
        flex = Flex(0, 0, 8, 1, children=[short, long])
        self.assertEqual(flex.children(), (short,))


class TestFlexChildren(unittest.TestCase):
    def test_a_hidden_child_takes_no_slot_and_no_gap(self):
        a, b, c = _box(), _box(), _box()
        flex = Flex(0, 0, 32, 4, children=[a, b, c], gap=1)
        self.assertEqual((a.w, b.w, c.w), (10, 10, 10))
        b.hidden = True
        flex.layout()
        self.assertEqual(_rect(a), (0, 0, 16, 4))
        self.assertEqual(_rect(c), (17, 0, 15, 4))
        self.assertEqual(flex.children(), (a, c))

    def test_add_remove_and_clear(self):
        a, b = _box(), _box()
        flex = Flex(0, 0, 30, 4)
        self.assertIs(flex.add(a), a)
        flex.add(b, 10)
        self.assertEqual((a.w, b.w), (20, 10))
        flex.remove(b)
        self.assertEqual(a.w, 30)
        self.assertEqual(flex.children(), (a,))
        flex.clear()
        self.assertEqual(flex.children(), ())

    def test_overflowing_children_leave_the_ring_and_the_hit_test(self):
        a, b, c = TextInput(0, 0), TextInput(0, 0), TextInput(0, 0)
        flex = Flex(0, 1, 10, 1, children=[a, b, c], sizes=[6, 6, 6])
        self.assertEqual((a.w, b.w, c.w), (6, 4, 0))
        self.assertEqual(flex.children(), (a, b))
        app = _app()
        app.add(flex)
        self.assertEqual(app._focus_ring(), [a, b])
        self.assertEqual([flex.child_at(lx, 0) for lx in range(10)],
                         [a] * 6 + [b] * 4)

    def test_focus_does_not_stay_on_a_child_that_dropped_out(self):
        a, b, c = TextInput(0, 0), TextInput(0, 0), TextInput(0, 0)
        flex = Flex(0, 1, 30, 1, children=[a, b, c], sizes=[6, 6, 6])
        app = _app()
        app.add(flex)
        app._focus_widget(c)
        self.assertIs(app.focused(), c)
        place(flex, 0, 1, 10, 1)
        self.assertIn(app.focused(), (a, b))

    def test_a_nested_flex_follows_its_parent(self):
        head, a, b = Label(0, 0, "Title"), _box(), _box()
        inner = Flex(children=[a, b])
        outer = Flex(0, 0, 40, 20, orientation="v", children=[head, inner])
        self.assertEqual(_rect(head), (0, 0, 5, 1))
        self.assertEqual(_rect(inner), (0, 1, 40, 19))
        self.assertEqual(_rect(a), (0, 1, 20, 19))
        self.assertEqual(_rect(b), (20, 1, 20, 19))
        place(outer, 5, 5, 20, 10)
        self.assertEqual(_rect(inner), (5, 6, 20, 9))
        self.assertEqual(_rect(b), (15, 6, 10, 9))

    def test_stretch_is_both(self):
        self.assertEqual(Flex().stretch, "both")

    def test_a_child_below_its_minimum_size_is_left_out(self):
        box = _box()                                    # a boxed list: 3x3
        flex = Flex(0, 0, 30, 2, children=[box])
        self.assertEqual(flex.children(), ())
        place(flex, 0, 0, 30, 3)
        self.assertEqual(flex.children(), (box,))
        self.assertEqual(_rect(box), (0, 0, 30, 3))

    def test_fr_tracks_keep_the_childs_minimum_so_the_first_survive(self):
        a, b, c = _box(), _box(), _box()
        flex = Flex(0, 0, 7, 5, children=[a, b, c])
        self.assertEqual((a.w, b.w), (3, 3))
        self.assertEqual(flex.children(), (a, b))
        place(flex, 0, 0, 9, 5)
        self.assertEqual(flex.children(), (a, b, c))


class TestFlexFill(unittest.TestCase):
    def test_fill_takes_the_page_and_follows_a_resize(self):
        app = _app(60, 20)
        a, b = _box(), _box()
        flex = app.add(Flex(children=[a, b], fill=True))
        app._compose(app.screen)
        self.assertEqual(_rect(flex), (0, 1, 60, 18))
        self.assertEqual(_rect(b), (30, 1, 30, 18))
        app._dispatch(("RESIZE", 90, 30))
        app._compose(app.screen)
        self.assertEqual(_rect(flex), (0, 1, 90, 28))
        self.assertEqual(_rect(b), (45, 1, 45, 28))

    def test_fill_is_ignored_once_a_parent_placed_it(self):
        app = _app(60, 20)
        inner = Flex(children=[_box()], fill=True)
        app.add(Flex(4, 4, 20, 6, children=[inner]))
        app._compose(app.screen)
        self.assertEqual(_rect(inner), (4, 4, 20, 6))

    def test_fill_survives_resizes_in_the_real_loop(self):
        app = _app(60, 20)
        field = TextInput(0, 0)
        bar = Flex(children=[Label(0, 0, "Search"), field, Button(0, 0, "&Go")], gap=1)
        main = Flex(children=[_box(["a", "b"]), Panel(0, 0, 4, 4, "Body")],
                    sizes=[16, "1fr"], join=True)
        root = app.add(Flex(orientation="v", children=[bar, main],
                            sizes=[1, "1fr"], fill=True))
        frames = Harness(app, size=(60, 20)).run([
            ["x"], [("RESIZE", 30, 8)], ["TAB"], [("RESIZE", 6, 3)], ["TAB", "y"],
            [("RESIZE", 1, 1)], [("RESIZE", 100, 30)], ["TAB"], ["CTRL_Q"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (100, 30))
        self.assertEqual(_rect(root), (0, 1, 100, 28))
        self.assertEqual(_rect(main), (0, 2, 100, 27))
        self.assertEqual(field.value[:1], "x")
        self.assertEqual(len(root.children()), 2)

    def test_fill_uses_the_screen_on_a_host_without_page_rect(self):
        flex = Flex(children=[_box()], fill=True)
        scr = Screen(33, 11)
        flex.draw(scr, {}, FakeApp(), False)
        self.assertEqual(_rect(flex), (0, 0, 33, 11))


class TestFlexInput(unittest.TestCase):
    def test_children_are_in_the_tab_ring_in_order(self):
        app = _app()
        a, b = TextInput(0, 0), TextInput(0, 0)
        flex = app.add(Flex(0, 2, 40, 2, orientation="v", children=[a, b]))
        self.assertEqual(app._focus_ring(), [a, b])
        self.assertNotIn(flex, app._focus_ring())
        self.assertIs(app.focused(), a)
        app._dispatch("TAB")
        self.assertIs(app.focused(), b)
        app._dispatch("x")
        self.assertEqual((a.value, b.value), ("", "x"))

    def test_a_click_reaches_the_child_under_the_pointer(self):
        app = _app()
        one, two = Checkbox(0, 0, "One"), Checkbox(0, 0, "Two")
        app.add(Flex(3, 4, 30, 2, orientation="v", children=[one, two]))
        app._dispatch(("MOUSE_DOWN", 4, 5, 0))
        self.assertEqual((one.checked, two.checked), (False, True))
        self.assertIs(app.focused(), two)

    def test_fallback_ring_on_a_host_without_one(self):
        host = FakeApp()
        a, b = TextInput(0, 0), TextInput(0, 0)
        flex = Flex(0, 0, 40, 2, orientation="v", children=[a, b])
        host.focus_list.append(flex)
        self.assertTrue(flex.on_key("x", host))
        self.assertTrue(flex.on_key("TAB", host))
        self.assertTrue(flex.on_key("y", host))
        self.assertEqual((a.value, b.value), ("x", "y"))


class TestFlexDrawing(unittest.TestCase):
    def test_a_frameless_flex_paints_only_its_children(self):
        flex = Flex(0, 0, 20, 3, children=[Label(0, 0, "ab")], pad=1)
        scr = Screen(20, 3)
        scr.fill(0, 0, 20, 3, "~", "text", "desktopBg")
        flex.draw(scr, {}, _app(20, 3), False)
        self.assertEqual(_rows(scr), ["~" * 20, "~ab" + "~" * 17, "~" * 20])

    def test_a_boxed_flex_draws_its_frame_and_title(self):
        flex = Flex(0, 0, 20, 4, children=[Label(0, 0, "ab")], frame="box", title="Box")
        rows = _rows(_draw(flex, 20, 4))
        self.assertEqual(rows[0], "┌─ Box ────────────┐")
        self.assertEqual(rows[1], "│ab                │")
        self.assertEqual(rows[3], "└──────────────────┘")

    def test_basic_page_snapshot(self):
        app = _app(60, 16)
        app.chrome = "none"
        side = ListBox(0, 0, ["Inbox", "Sent", "Drafts"], w=16, h=3)
        body = Panel(0, 0, 4, 4, "Message")
        bar = Flex(children=[Label(0, 0, "Search"), TextInput(0, 0, w=4),
                             Button(0, 0, "&Go")], gap=1)
        main = Flex(children=[side, body], sizes=["auto", "1fr"], gap=1)
        app.add(Flex(orientation="v", children=[bar, main], sizes=[1, "1fr"],
                     fill=True, pad=1, gap=1))
        assert_frame(Harness(app, size=(60, 16)).frame(), SNAPSHOT)


class TestFlexJoin(unittest.TestCase):
    def test_a_joined_row_shares_one_column(self):
        flex = Flex(0, 0, 25, 5, join=True,
                    children=[Panel(0, 0, 4, 4, "L"), Panel(0, 0, 4, 4, "R")])
        rows = _rows(_draw(flex, 25, 5))
        self.assertEqual(rows[0], "┌─┤ L ├─────┬─┤ R ├─────┐")
        self.assertEqual(rows[2], "│           │           │")
        self.assertEqual(rows[4], "└───────────┴───────────┘")

    def test_a_joined_column_keeps_the_lower_title(self):
        flex = Flex(0, 0, 24, 9, orientation="v", join=True,
                    children=[Panel(0, 0, 4, 4, "Top"), Panel(0, 0, 4, 4, "Bottom")])
        rows = _rows(_draw(flex, 24, 9))
        self.assertEqual(rows[0], "┌─┤ Top ├──────────────┐")
        self.assertEqual(rows[4], "├─┤ Bottom ├───────────┤")
        self.assertEqual(rows[8], "└──────────────────────┘")

    def test_three_joined_panes_tile_exactly(self):
        kids = [Panel(0, 0, 4, 4, t) for t in "ABC"]
        flex = Flex(0, 0, 31, 4, join=True, children=kids)
        self.assertEqual([(k.x, k.w) for k in kids], [(0, 11), (10, 11), (20, 11)])
        rows = _rows(_draw(flex, 31, 4))
        self.assertEqual(rows[0].count("┬"), 2)
        self.assertEqual(rows[3], "└─────────┴─────────┴─────────┘")

    def test_a_joined_row_keeps_the_left_scrollbar(self):
        items = ["item %d" % i for i in range(40)]
        alone = ListBox(0, 0, items, w=14, h=7)
        want = "".join(_draw(alone, 40, 7).ch[y * 40 + 13] for y in range(7))
        self.assertIn("█", want)                    # there is a thumb to lose
        left, right = ListBox(0, 0, items, w=5, h=5), ListBox(0, 0, [], w=5, h=5)
        flex = Flex(0, 0, 27, 7, join=True, children=[left, right])
        self.assertEqual((left.w, right.x), (14, 13))
        scr = _draw(flex, 40, 7)
        self.assertEqual("".join(scr.ch[y * 40 + 13] for y in range(7)), want)

    def test_the_shared_column_belongs_to_the_left_child(self):
        left, right = _box(), _box()
        flex = Flex(0, 0, 27, 7, join=True, children=[left, right])
        self.assertIs(flex.child_at(13, 3), left)
        self.assertIs(flex.child_at(14, 3), right)

    def test_the_shared_row_belongs_to_the_lower_child(self):
        top, low = _box(), _box()
        flex = Flex(0, 0, 20, 9, orientation="v", join=True, children=[top, low])
        self.assertEqual((top.h, low.y), (5, 4))
        self.assertIs(flex.child_at(3, 4), low)
        self.assertIs(flex.child_at(3, 3), top)

    def test_joined_children_that_do_not_fit_stay_inside(self):
        kids = [_box() for _ in range(6)]
        flex = Flex(0, 0, 20, 4, orientation="v", join=True, children=kids)
        self.assertEqual(flex.children(), (kids[0],))
        self.assertEqual(_rect(kids[0]), (0, 0, 20, 3))
        place(flex, 0, 0, 20, 7)
        self.assertEqual(flex.children(), tuple(kids[:3]))
        self.assertEqual([(k.y, k.h) for k in kids[:3]], [(0, 3), (2, 3), (4, 3)])

    def test_a_fixed_size_counts_the_shared_border(self):
        a, b = _box(), _box()
        Flex(0, 0, 30, 5, join=True, children=[a, b], sizes=[10, "1fr"])
        self.assertEqual((a.x, a.w, b.x, b.w), (0, 10, 9, 21))

    def test_join_needs_every_child_boxed(self):
        a, b = _box(), _box()
        b.frame = "none"
        flex = Flex(0, 0, 21, 5, join=True, gap=1, children=[a, b])
        self.assertFalse(flex.joined())
        self.assertEqual((a.x, a.w, b.x, b.w), (0, 10, 11, 10))


class TestFlexSpec(unittest.TestCase):
    def _flex(self):
        return Flex(2, 3, 40, 10, orientation="v", gap=1, pad=[1, 2], align="start",
                    justify="center", join=False, title="Form", frame="box",
                    sizes=[1, "1fr", None], mins=[0, 4, 0],
                    children=[Label(0, 0, "Name"), ListBox(0, 0, ["a"], w=8, h=3),
                              Button(0, 0, "OK")])

    def test_round_trip_through_a_spec(self):
        flex = self._flex()
        d = flex.to_spec()
        self.assertEqual(d["kind"], "flex")
        self.assertEqual(d["sizes"], [1, "1fr", None])
        again = Widget.from_spec(d)
        self.assertIsInstance(again, Flex)
        self.assertEqual(again.to_spec(), d)
        self.assertEqual([_rect(c) for c in again.children()],
                         [_rect(c) for c in flex.children()])

    def test_a_spec_loads_through_the_page_loader(self):
        entry = self._flex().to_spec()
        built = spec.load_widget(entry)
        self.assertEqual(_rect(built), (2, 3, 40, 10))
        self.assertEqual(built.orientation, "v")

    def test_fill_and_join_survive_a_round_trip(self):
        flex = Flex(children=[_box(), _box()], fill=True, join=True)
        again = Widget.from_spec(flex.to_spec())
        self.assertTrue(again.fill)
        self.assertTrue(again.join)


if __name__ == "__main__":
    unittest.main()
