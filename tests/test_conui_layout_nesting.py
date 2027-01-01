"""
Layout containers inside the other containers: a ``fill`` Flex / Grid as a
``Tabs`` page, layouts as ``SplitPane`` panes, and the whole stack under a
real ``App`` (focus ring, clicks, resizes through the loop).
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
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Label, ListBox, TextInput, Widget  # noqa: E402
from console_ui.widgets_layout import (Flex, Grid, SplitPane, Tabs,  # noqa: E402
                                       place)


def _rect(w):
    return w.x, w.y, w.w, w.h


def _app(cols=60, rows=20):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


def _box():
    return ListBox(0, 0, [], w=10, h=3)


def _draw(w, cols=80, rows=30):
    app = _app(cols, rows)
    w.draw(Screen(cols, rows), app.palette, app, False)


class TestFillInsideTabs(unittest.TestCase):
    def test_a_fill_child_takes_the_content_rect(self):
        a, b = _box(), _box()
        flex = Flex(children=[a, b], fill=True)
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [flex])])
        self.assertEqual(tabs.content_rect(), (3, 3, 40, 10))
        self.assertEqual(_rect(flex), (3, 3, 40, 10))
        self.assertEqual(_rect(b), (23, 3, 20, 10))

    def test_it_follows_the_tabs_when_a_layout_places_them(self):
        flex = Flex(children=[_box()], fill=True)
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [flex])])
        place(tabs, 0, 0, 22, 8)
        self.assertEqual(_rect(flex), (1, 1, 20, 6))

    def test_it_follows_a_plain_resize_at_the_next_draw(self):
        flex = Flex(children=[_box()], fill=True)
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [flex])])
        tabs.w, tabs.h = 62, 22
        _draw(tabs)
        self.assertEqual(_rect(flex), (3, 3, 60, 20))

    def test_a_page_is_sized_when_it_becomes_the_active_one(self):
        first = Flex(children=[_box()], fill=True)
        second = Grid(columns=2, children=[_box(), _box()], fill=True)
        tabs = Tabs(2, 2, 42, 12, pages=[("A", [first]), ("B", [second])])
        self.assertEqual(_rect(second), (3, 3, 40, 10))     # sized up front too
        tabs.w = 62
        _draw(tabs)
        self.assertEqual(_rect(first), (3, 3, 60, 10))
        tabs.select(1)
        _draw(tabs)
        self.assertEqual(_rect(second), (3, 3, 60, 10))

    def test_other_children_stay_where_they_were_built(self):
        note = Label(5, 6, "note")
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [note, Flex(children=[_box()], fill=True)])])
        _draw(tabs)
        self.assertEqual((note.x, note.y), (5, 6))

    def test_a_widget_that_is_not_a_layout_is_not_touched_by_fill(self):
        class Odd(Widget):
            kind = "odd-test"
            fill = "solid"                      # an unrelated attribute

            def draw(self, scr, t, app, focused):
                pass

        odd = Odd(4, 4, 3, 1)
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [odd])])
        _draw(tabs)
        self.assertEqual(_rect(odd), (4, 4, 3, 1))

    def test_inside_tabs_fill_never_takes_the_page(self):
        app = _app(80, 30)
        flex = Flex(children=[_box()], fill=True)
        app.add(Tabs(10, 5, 30, 10, pages=[("One", [flex])]))
        app._compose(app.screen)
        self.assertEqual(_rect(flex), (11, 6, 28, 8))

    def test_tabs_round_trip_keeps_the_fill_page(self):
        tabs = Tabs(2, 2, 42, 12, pages=[("One", [Flex(children=[_box()], fill=True)])])
        again = Widget.from_spec(tabs.to_spec())
        self.assertEqual(_rect(again.pages[0][1][0]), (3, 3, 40, 10))


class TestLayoutsInsideSplitPane(unittest.TestCase):
    def test_a_flex_pane_follows_the_divider(self):
        x, y = _box(), _box()
        pane = Flex(orientation="v", children=[x, y])
        sp = SplitPane(0, 0, 41, 10, first=_box(), second=pane)
        self.assertEqual(_rect(pane), (21, 0, 20, 10))
        self.assertEqual(_rect(y), (21, 5, 20, 5))
        sp.set_ratio(0.25)
        self.assertEqual(_rect(pane), (11, 0, 30, 10))
        self.assertEqual(_rect(x), (11, 0, 30, 5))

    def test_a_grid_pane_follows_the_divider(self):
        kids = [_box() for _ in range(4)]
        pane = Grid(rows=2, columns=2, children=kids)
        sp = SplitPane(0, 0, 41, 21, orientation="v", first=pane, second=_box())
        self.assertEqual(_rect(pane), (0, 0, 41, 10))       # divider on row 10
        self.assertEqual(_rect(kids[3]), (21, 5, 20, 5))
        sp.set_ratio(0.75)
        self.assertEqual(_rect(pane), (0, 0, 41, 15))
        self.assertEqual(_rect(kids[3]), (21, 8, 20, 7))

    def test_a_split_pane_inside_a_flex_is_laid_out(self):
        a, b = _box(), _box()
        sp = SplitPane(0, 0, 3, 3, first=a, second=b)
        Flex(0, 0, 61, 10, children=[sp])
        self.assertEqual(_rect(sp), (0, 0, 61, 10))
        self.assertEqual((a.w, b.x), (31, 30))


class TestTheWholeStackInAnApp(unittest.TestCase):
    def _page(self, app):
        self.a, self.b = TextInput(0, 0), TextInput(0, 0)
        self.side = ListBox(0, 0, ["one", "two"], w=10, h=3)
        form = Flex(orientation="v", children=[self.a, self.b], fill=True)
        self.tabs = Tabs(0, 0, 10, 5, pages=[("Form", [form]),
                                             ("Notes", [Label(0, 0, "notes")])])
        self.root = app.add(Flex(children=[self.side, self.tabs],
                                 sizes=[16, "1fr"], fill=True))
        return form

    def test_ring_and_rects(self):
        app = _app(60, 20)
        form = self._page(app)
        app._compose(app.screen)
        self.assertEqual(_rect(self.tabs), (16, 1, 44, 18))
        self.assertEqual(_rect(form), (17, 2, 42, 16))
        self.assertEqual(_rect(self.b), (17, 3, 42, 1))
        self.assertEqual(app._focus_ring(), [self.side, self.tabs, self.a, self.b])

    def test_a_click_reaches_the_innermost_child(self):
        app = _app(60, 20)
        self._page(app)
        app._compose(app.screen)
        app._dispatch(("MOUSE_DOWN", 20, 3, 0))
        self.assertIs(app.focused(), self.b)
        app._dispatch("x")
        self.assertEqual((self.a.value, self.b.value), ("", "x"))

    def test_switching_the_page_changes_the_ring(self):
        app = _app(60, 20)
        self._page(app)
        app._compose(app.screen)
        self.tabs.select(1)
        app._compose(app.screen)
        self.assertEqual(app._focus_ring(), [self.side, self.tabs])

    def test_the_real_loop_with_resizes(self):
        app = _app(60, 20)
        form = self._page(app)
        frames = Harness(app, size=(60, 20)).run([
            ["TAB", "TAB", "x"], [("RESIZE", 30, 8)], ["TAB", "y"],
            [("RESIZE", 4, 3)], [("RESIZE", 1, 1)], [("RESIZE", 100, 30)],
            ["CTRL_Q"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (100, 30))
        self.assertEqual(_rect(self.tabs), (16, 1, 84, 28))
        self.assertEqual(_rect(form), (17, 2, 82, 26))
        self.assertEqual((self.a.value, self.b.value), ("x", "y"))


class TestTheWheelInNestedContainers(unittest.TestCase):
    """The wheel goes to the list under the pointer, however deep it is."""

    def setUp(self):
        self.app = _app()
        self.left = ListBox(0, 0, ["a%d" % i for i in range(30)], w=10, h=5)
        self.right = ListBox(0, 0, ["b%d" % i for i in range(30)], w=10, h=5)
        self.label = Label(0, 0, "no wheel here")
        inner = Flex(orientation="v", children=[self.label, self.left], sizes=[1, "1fr"])
        row = Flex(orientation="h", children=[inner, self.right], sizes=["1fr", "1fr"])
        self.app.add(Flex(orientation="v", fill=True, children=[row], sizes=["1fr"]))
        self.h = Harness(self.app, size=(60, 20))
        self.h.frame()

    def wheel(self, w, kind="MOUSE_WHEEL_DOWN", dx=2, dy=2):
        self.h.run([[(kind, w.x + dx, w.y + dy)]])

    def test_the_focused_list_two_containers_deep(self):
        self.assertIs(self.app.focused(), self.left)
        self.wheel(self.left)
        self.wheel(self.left)
        self.assertEqual((self.left.sel, self.right.sel), (2, 0))
        self.wheel(self.left, "MOUSE_WHEEL_UP")
        self.assertEqual(self.left.sel, 1)

    def test_the_list_under_the_pointer_not_the_focused_one(self):
        self.wheel(self.right)
        self.assertEqual((self.left.sel, self.right.sel), (0, 1))
        self.assertIs(self.app.focused(), self.left)      # the wheel moves no focus

    def test_over_a_child_without_a_wheel_the_focused_sibling_takes_it(self):
        self.wheel(self.label, dx=1, dy=0)
        self.assertEqual((self.left.sel, self.right.sel), (1, 0))


if __name__ == "__main__":
    unittest.main()
