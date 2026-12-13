"""
Layout groundwork: ``widgets_layout.place()`` and the ``placed()`` hook that
lets a container follow a move, ``App.page_rect()``, and the border line two
boxed ``SplitPane`` children share.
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
from console_ui.widgets import Label, ListBox, Panel  # noqa: E402
from console_ui.widgets_layout import (Collapsible, ScrollView, SplitPane,  # noqa: E402
                                       Tabs, place)


def _rect(w):
    return w.x, w.y, w.w, w.h


def _app(cols=60, rows=20):
    app = App(cols=cols, rows=rows)
    app.intro = None
    return app


def _rows(scr):
    return ["".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])
            for y in range(scr.rows)]


class TestPlace(unittest.TestCase):
    def test_assigns_the_rect(self):
        lb = ListBox(1, 1, ["a"], w=10, h=4)
        place(lb, 7, 3, 20, 9)
        self.assertEqual(_rect(lb), (7, 3, 20, 9))

    def test_tabs_carries_the_children_of_every_page(self):
        shown, other = Label(4, 4, "shown"), Label(6, 5, "other")
        tabs = Tabs(2, 2, 30, 10, pages=[("A", [shown]), ("B", [other])])
        place(tabs, 12, 5, 40, 12)
        self.assertEqual(_rect(tabs), (12, 5, 40, 12))
        self.assertEqual((shown.x, shown.y), (14, 7))
        self.assertEqual((other.x, other.y), (16, 8))

    def test_collapsible_carries_its_body_open_or_closed(self):
        for is_open in (True, False):
            with self.subTest(open=is_open):
                body = ListBox(6, 7, ["a", "b"], w=12, h=3)
                fold = Collapsible(4, 6, 30, "Section", children=[body], open=is_open)
                place(fold, 10, 2, 40, 1)
                self.assertEqual((body.x, body.y), (12, 3))
                self.assertEqual((fold.x, fold.y, fold.w), (10, 2, 40))
                # the height stays the section's own: header plus open body
                self.assertEqual(fold.h, 4 if is_open else 1)

    def test_fieldrow_carries_its_control(self):
        row = FieldRow(2, 5, "name", "Name", {"kind": "text"}, "v",
                       label_w=10, control_w=12)
        place(row, 20, 9, row.w, row.h)
        self.assertEqual((row.control.x, row.control.y), (30, 9))

    def test_splitpane_lays_its_children_out_again(self):
        a, b = ListBox(0, 0, [], w=5, h=5), ListBox(0, 0, [], w=5, h=5)
        sp = SplitPane(0, 0, 21, 6, first=a, second=b)
        place(sp, 10, 4, 41, 8)
        self.assertEqual(_rect(a), (10, 4, 21, 8))
        self.assertEqual(_rect(b), (30, 4, 21, 8))

    def test_a_container_inside_a_container_follows(self):
        inner = Label(8, 8, "deep")
        tabs = Tabs(6, 6, 20, 6, pages=[("A", [inner])])
        outer = Tabs(2, 2, 40, 14, pages=[("Outer", [tabs])])
        place(outer, 5, 3, 40, 14)
        self.assertEqual((tabs.x, tabs.y), (9, 7))
        self.assertEqual((inner.x, inner.y), (11, 9))

    def test_scrollview_children_stay_in_content_coordinates(self):
        child = Label(1, 2, "row")
        view = ScrollView(2, 2, 20, 6, children=[child])
        place(view, 9, 9, 20, 6)
        self.assertEqual((child.x, child.y), (1, 2))


class TestSplitPaneCarriesContainers(unittest.TestCase):
    def test_tabs_in_the_second_pane_moves_with_the_divider(self):
        left = ListBox(0, 0, [], w=5, h=5)
        inside = Label(0, 0, "in tabs")
        tabs = Tabs(0, 0, 10, 5, pages=[("A", [inside])])
        inside.x, inside.y = tabs.x + 2, tabs.y + 1
        sp = SplitPane(0, 0, 41, 8, first=left, second=tabs)
        self.assertEqual((inside.x - tabs.x, inside.y - tabs.y), (2, 1))
        sp.set_ratio(0.25)
        self.assertEqual(tabs.x, 10)
        self.assertEqual((inside.x, inside.y), (12, 1))


class TestPageRect(unittest.TestCase):
    def test_per_chrome_mode(self):
        app = _app(60, 20)
        for chrome, want in (("two-row", (0, 1, 60, 18)), ("hotkeys", (0, 1, 60, 18)),
                             ("one-row", (0, 1, 60, 19)), ("none", (0, 0, 60, 20))):
            with self.subTest(chrome=chrome):
                app.chrome = chrome
                self.assertEqual(app.page_rect(), want)

    def test_follows_a_resize(self):
        app = _app(60, 20)
        app._dispatch(("RESIZE", 90, 30))
        self.assertEqual(app.page_rect(), (0, 1, 90, 28))

    def test_never_negative(self):
        app = _app(60, 20)
        app._dispatch(("RESIZE", 10, 1))
        self.assertEqual(app.page_rect(), (0, 1, 10, 0))


class TestSplitPaneSharedBorder(unittest.TestCase):
    def _draw(self, sp, cols, rows):
        app = _app(cols, rows)
        scr = Screen(cols, rows)
        sp.draw(scr, app.palette, app, False)
        return _rows(scr)

    def test_stacked_panes_keep_the_lower_title(self):
        sp = SplitPane(0, 0, 24, 9, orientation="v",
                       first=Panel(0, 0, 10, 4, "Top"),
                       second=Panel(0, 0, 10, 4, "Bottom"))
        rows = self._draw(sp, 24, 9)
        self.assertEqual(rows[0], "┌─┤ Top ├──────────────┐")
        self.assertEqual(rows[4], "├─┤ Bottom ├───────────┤")
        self.assertEqual(rows[8], "└──────────────────────┘")

    def test_side_by_side_panes_share_one_column(self):
        sp = SplitPane(0, 0, 25, 5, orientation="h",
                       first=Panel(0, 0, 5, 5, "L"),
                       second=Panel(0, 0, 5, 5, "R"))
        rows = self._draw(sp, 25, 5)
        self.assertEqual(rows[0], "┌─┤ L ├─────┬─┤ R ├─────┐")
        self.assertEqual(rows[2], "│           │           │")
        self.assertEqual(rows[4], "└───────────┴───────────┘")

    def test_dragging_colours_the_whole_shared_line(self):
        sp = SplitPane(0, 0, 24, 9, orientation="v",
                       first=Panel(0, 0, 10, 4, "Top"),
                       second=Panel(0, 0, 10, 4, "Bottom"))
        app = _app(24, 9)
        scr = Screen(24, 9)
        sp._resizing = True
        sp.draw(scr, app.palette, app, False)
        line = [(scr.ch[4 * 24 + x], scr.fg[4 * 24 + x]) for x in range(24)]
        for ch, fg in line:
            if Screen.border_dirs(ch) is not None:
                self.assertEqual(fg, "borderFocus", ch)
        self.assertEqual("".join(ch for ch, _ in line), "├─┤ Bottom ├───────────┤")


if __name__ == "__main__":
    unittest.main()
