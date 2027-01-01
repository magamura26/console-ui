"""
``Widget.stretch``: which axes a layout container may resize.

The table below is the decision for every widget the package registers. The
paint test holds it to the code: along an axis a class declares, the cells
``draw()`` paints must follow the rect when a layout makes it larger.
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
from console_ui import (pathfield, forms, widgets, widgets_data, widgets_ext,  # noqa: E402,F401
                        widgets_diff, widgets_image, widgets_input, widgets_layout,
                        widgets_tree, widgets_window, widgets_wizard, widgets_overlay)
from console_ui.widgets import REGISTRY, Widget, place  # noqa: E402
from console_ui.widgets_layout import Rule  # noqa: E402

STRETCH = {
    # sized by their content: a layout moves them, never resizes them
    "label": "none", "button": "none", "checkbox": "none", "radio": "none",
    "toggle": "none", "badge": "none", "spinner": "none", "segmented": "none",
    "timepicker": "none",
    # one row high, as wide as they are given
    "input": "w", "passwordinput": "w", "searchinput": "w", "combobox": "w",
    "pathfield": "w",
    "maskedinput": "w", "spinbox": "w", "select": "w", "datepicker": "w",
    "slider": "w", "progress": "w", "sparkline": "w", "gauge": "w",
    "keyvalue": "w", "collapsible": "w", "rule": "w",
    "field": "w",                       # the control takes the extra width
    # fill whatever rect they get
    "listbox": "both", "hlistbox": "both", "checklist": "both", "table": "both",
    "datatable": "both", "checktable": "both", "tree": "both", "treetable": "both",
    "propgrid": "both", "textarea": "both", "textview": "both",
    "hexview": "both", "barchart": "both", "canvas": "both", "panel": "both",
    "linechart": "both", "markdown": "both",
    "help": "both", "statuslog": "both", "logpanel": "both", "tabs": "both",
    "splitpane": "both", "scrollview": "both", "flex": "both",
    "grid": "both", "image": "both", "diffview": "both",
    "stepper": "w", "wizard": "both", "desk": "both", "loading": "both",
}

_PANEL = {"kind": "panel", "x": 0, "y": 0, "w": 4, "h": 4, "title": "P"}

# Constructor arguments for the kinds whose declared defaults build nothing
# worth measuring (no text, no size).
RECIPES = {
    "label": {"text": "Label"}, "button": {"label": "Button"},
    "checkbox": {"label": "Check"}, "radio": {"options": ["a", "b", "c"]},
    "badge": {"text": "NEW"}, "select": {"options": ["one", "two"]},
    "listbox": {"items": ["a", "b", "c"]}, "segmented": {"options": ["a", "b"]},
    "panel": {"title": "Panel", "w": 20, "h": 6},
    "field": {"field_id": "f", "label": "Field", "spec": {"kind": "text"}},
    "spinner": {"label": "Working"},
    "help": {"w": 30, "h": 6}, "logpanel": {"w": 30, "h": 6},
    "statuslog": {"w": 30, "h": 6}, "textview": {"w": 30, "h": 6},
    "markdown": {"w": 30, "h": 6},
    "tabs": {"w": 30, "h": 8, "pages": [{"title": "A", "widgets": []}]},
    "scrollview": {"w": 30, "h": 8},
    "splitpane": {"w": 30, "h": 8, "first": _PANEL, "second": _PANEL},
    "flex": {"w": 30, "h": 8, "children": [_PANEL, _PANEL]},
    "grid": {"w": 30, "h": 8, "columns": 2, "children": [_PANEL, _PANEL]},
    "image": {"w": 12, "h": 5},
    "stepper": {"w": 24, "steps": ["One", "Two", "Three"]},
    "wizard": {"w": 40, "h": 12, "steps": [{"title": "One", "widget": None}]},
    "rule": {"w": 20}, "collapsible": {"w": 20, "title": "Section"},
}

# The smallest (w, h) a layout may give a widget; everything not listed is
# (1, 1). Below it the widget would paint outside its rect, so a layout
# leaves it out instead.
MIN_SIZE = {
    "listbox": (3, 3), "hlistbox": (3, 3), "checklist": (6, 3),
    "table": (3, 3), "datatable": (3, 3), "checktable": (3, 3),
    "textarea": (3, 3), "textview": (3, 3), "panel": (3, 3), "help": (3, 3),
    "markdown": (3, 3),
    "statuslog": (3, 3), "logpanel": (3, 3), "tabs": (3, 3),
    "scrollview": (3, 3), "splitpane": (7, 3),
    "input": (2, 1), "passwordinput": (2, 1), "searchinput": (2, 1),
    "combobox": (2, 1), "pathfield": (2, 1), "select": (2, 1), "datepicker": (2, 1),
    "spinbox": (3, 1), "progress": (5, 1), "slider": (5, 1),
    "keyvalue": (2, 1), "wizard": (24, 7),
    "field": (28, 1),                   # label_w (26 by default) + 2
}

# Drawn bare, a plain Table paints every column at its declared width and
# runs past its right edge (documented; DataTable clips). The layouts clip
# their children, which tests/test_conui_screen_clip.py checks for a Table.
SPILLS_BARE = {"table"}

# Something to paint, for the kinds that are empty by default.
CONTENT = {
    "textview": {"lines": ["a first line of text", "second", "third", "fourth"],
                 "title": "Title"},
    "table": {"cols": [{"title": "Name", "w": 8}, {"title": "Size", "w": 6}],
              "rows": [["alpha", "1"], ["beta", "2"], ["gamma", "3"]]},
    "checklist": {"items": ["one", "two", "three", "four"]},
    "listbox": {"items": ["one", "two", "three", "four", "five"]},
    "textarea": {"text": "some text\nover a few\nlines"},
    "keyvalue": {"pairs": [["key", "value"], ["other", "thing"]]},
    "panel": {"title": "A rather long panel title"},
    "help": {"title": "Help"}, "statuslog": {"title": "Log"},
    "logpanel": {"title": "Log"},
    "tabs": {"pages": [{"title": "First", "widgets": []},
                       {"title": "Second", "widgets": []}]},
}

X, Y, COLS, ROWS = 10, 5, 120, 50


def _own_kinds():
    """Kinds registered by the package itself (a test elsewhere in the run
    may have registered its own)."""
    return sorted(k for k, c in REGISTRY.items()
                  if c.__module__.startswith("console_ui."))


def _build(kind):
    d = {"kind": kind, "x": X, "y": Y}
    d.update(RECIPES.get(kind, {}))
    w = Widget.from_spec(d)
    w.x, w.y = X, Y
    return w


def _spill(app, w):
    """Cells ``draw()`` paints outside the widget's own rect."""
    scr = Screen(COLS, ROWS)
    scr.fill(0, 0, COLS, ROWS, "~", "text", "desktopBg")
    w.draw(scr, app.palette, app, False)
    out = []
    for i, (ch, bg) in enumerate(zip(scr.ch, scr.bg)):
        if ch != "~" or bg != "desktopBg":
            x, y = i % COLS, i // COLS
            if not (w.x <= x < w.x + w.w and w.y <= y < w.y + w.h):
                out.append((x - w.x, y - w.y))
    return out


def _painted(app, w):
    """``(right, bottom)`` edge of what ``draw()`` paints, relative to the
    widget's origin and end-exclusive; None when it paints nothing."""
    scr = Screen(COLS, ROWS)
    scr.fill(0, 0, COLS, ROWS, "~", "text", "desktopBg")
    w.draw(scr, app.palette, app, False)
    xs, ys = [], []
    for i, (ch, bg) in enumerate(zip(scr.ch, scr.bg)):
        if ch != "~" or bg != "desktopBg":
            xs.append(i % COLS)
            ys.append(i // COLS)
    if not xs:
        return None
    return max(xs) - X + 1, max(ys) - Y + 1


class TestStretchTable(unittest.TestCase):
    def test_base_default_is_none(self):
        self.assertEqual(Widget.stretch, "none")

    def test_every_package_widget_is_classified(self):
        self.assertEqual(_own_kinds(), sorted(STRETCH))

    def test_declared_values_match_the_table(self):
        for kind in _own_kinds():
            with self.subTest(kind=kind):
                self.assertEqual(_build(kind).stretch, STRETCH[kind])

    def test_vertical_rule_stretches_along_its_height(self):
        self.assertEqual(Rule(0, 0, 8).stretch, "w")
        self.assertEqual(Rule(0, 0, 8, orientation="v").stretch, "h")

    def test_base_minimum_size_is_one_cell(self):
        self.assertEqual(Widget.min_wh, (1, 1))

    def test_declared_minimum_sizes_match_the_table(self):
        for kind in _own_kinds():
            with self.subTest(kind=kind):
                self.assertEqual(tuple(_build(kind).min_wh),
                                 MIN_SIZE.get(kind, (1, 1)))

    def test_a_stacked_splitpane_needs_height_not_width(self):
        from console_ui.widgets_layout import SplitPane
        self.assertEqual(SplitPane(0, 0, 9, 9, orientation="v").min_wh, (3, 7))
        self.assertEqual(SplitPane(0, 0, 9, 9, min_size=(10, 4)).min_wh, (15, 3))

    def test_tables_need_only_their_box(self):
        # a plain Table can run past its right edge; the layouts clip it
        cols = [{"title": "Name", "w": 8}, {"title": "Size", "w": 6}]
        self.assertEqual(widgets.Table(0, 0, cols, []).min_wh, (3, 3))
        self.assertEqual(widgets.DataTable(0, 0, cols, []).min_wh, (3, 3))


class TestPaintFollowsTheRect(unittest.TestCase):
    def setUp(self):
        self.app = App(cols=COLS, rows=ROWS)
        self.app.intro = None

    def test_declared_axes_follow_a_larger_rect(self):
        for kind in _own_kinds():
            declared = STRETCH[kind]
            if declared == "none":
                continue
            with self.subTest(kind=kind):
                w = _build(kind)
                w0, h0 = w.w, w.h
                before = _painted(self.app, w)
                self.assertIsNotNone(before, "paints nothing at its built size")
                if declared in ("w", "both"):
                    w.w = w0 + 6
                    after = _painted(self.app, w)
                    self.assertEqual(after[0] - before[0], 6, "width")
                    w.w = w0
                if declared in ("h", "both"):
                    w.h = h0 + 3
                    after = _painted(self.app, w)
                    self.assertEqual(after[1] - before[1], 3, "height")

    def test_nothing_paints_outside_from_the_minimum_size_up(self):
        for kind in _own_kinds():
            declared = STRETCH[kind]
            if declared == "none" or kind in SPILLS_BARE:
                continue
            d = {"kind": kind, "x": X, "y": Y}
            d.update(RECIPES.get(kind, {}))
            d.update(CONTENT.get(kind, {}))
            for dw in range(4):
                for dh in range(4):
                    w = Widget.from_spec(dict(d))
                    mw, mh = w.min_wh
                    ww = mw + dw if declared in ("w", "both") else w.w
                    hh = mh + dh if declared in ("h", "both") else w.h
                    place(w, X, Y, ww, hh)
                    with self.subTest(kind=kind, size=(ww, hh)):
                        self.assertEqual(_spill(self.app, w), [])

    def test_vertical_rule_paint_follows_its_height(self):
        w = Rule(X, Y, 8, orientation="v")
        before = _painted(self.app, w)
        w.h += 3
        self.assertEqual(_painted(self.app, w)[1] - before[1], 3)


if __name__ == "__main__":
    unittest.main()
