"""Tests for console_ui.widgets_tree.TreeTable."""
import os
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui.testing import Harness, assert_frame
from console_ui.transport import PipeTransport
from console_ui.widgets import REGISTRY
from console_ui.widgets_tree import TreeTable

SNAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshots")

COLS = [{"title": "Name", "w": 22}, {"title": "Size", "w": 8, "align": "right"},
        {"title": "Kind", "w": 10}]


class N:
    def __init__(self, name, size, kind, kids=()):
        self.name, self.size, self.kind = name, size, kind
        self.children = list(kids)


def sample():
    return [
        N("src", 40, "dir", [N("main.py", 12, "file"), N("util.py", 3, "file"),
                              N("lib", 25, "dir", [N("a.py", 20, "file"), N("b.py", 5, "file")])]),
        N("docs", 7, "dir", [N("readme", 7, "file")]),
        N("setup.py", 1, "file"),
    ]


def cells(n):
    return (n.name, n.size, n.kind)


def make(w=50, h=10, **kw):
    t = TreeTable(0, 1, w, h, COLS, sample(), cells=cells, **kw)
    return t


def names(t):
    return [(r[0].name, r[1]) for r in t.rows()]


class App_:
    """Smallest app stand-in for direct key / mouse calls."""
    def __init__(self):
        self.cols, self.rows = 80, 24


class ModelTests(unittest.TestCase):
    def test_registered(self):
        self.assertIs(REGISTRY["treetable"], TreeTable)
        import console_ui
        self.assertIs(console_ui.widgets_tree.TreeTable, TreeTable)

    def test_collapsed_by_default(self):
        t = make()
        self.assertEqual(names(t), [("src", 0), ("docs", 0), ("setup.py", 0)])
        self.assertEqual([r[2] for r in t.rows()], ["▸", "▸", "▸"])   # lazy: unvisited counts as expandable

    def test_expand_collapse(self):
        t = make()
        src = t.roots[0]
        t.expand(src)
        self.assertEqual([n for n, _ in names(t)],
                         ["src", "main.py", "util.py", "lib", "docs", "setup.py"])
        self.assertEqual(names(t)[1][1], 1)
        t.expand(src.children[2])
        self.assertEqual(len(t.rows()), 8)
        t.collapse(src)
        self.assertEqual(len(t.rows()), 3)
        t.expand(src)                           # the inner expansion is remembered
        self.assertEqual(len(t.rows()), 8)

    def test_expand_all_and_markers(self):
        t = make()
        t.expand_all(t.roots[0])
        marks = {r[0].name: r[2] for r in t.rows()}
        self.assertEqual(marks["src"], "▾")
        self.assertEqual(marks["lib"], "▾")
        self.assertEqual(marks["main.py"], " ")      # a leaf, once visited

    def test_children_provider(self):
        kids = {"r": ["x", "y"]}
        t = TreeTable(0, 0, 30, 6, [{"title": "n", "w": 10}], ["r", "s"],
                      children=lambda n: kids.get(n, []))
        t.expand("r")
        self.assertEqual([r[0] for r in t.rows()], ["r", "x", "y", "s"])


class SortTests(unittest.TestCase):
    def test_sort_inside_each_level(self):
        t = make()
        t.expand_all(t.roots[0])
        t.sort_by(1)                            # Size ascending
        got = [r[0].name for r in t.rows()]
        self.assertEqual([r[0].name for r in t.rows() if r[1] == 0],
                         ["setup.py", "docs", "src"])
        # children of src stay under src, ordered by size
        i = got.index("src")
        self.assertEqual(got[i + 1:i + 4], ["util.py", "main.py", "lib"])
        j = got.index("lib")
        self.assertEqual(got[j + 1:j + 3], ["b.py", "a.py"])
        t.sort_by(1)                            # again: descending
        got = [r[0].name for r in t.rows()]
        self.assertEqual([n for n, d in names(t) if d == 0], ["src", "docs", "setup.py"])
        i = got.index("src")
        self.assertEqual(got[i + 1:i + 6], ["lib", "a.py", "b.py", "main.py", "util.py"])

    def test_natural_text_sort_and_none_last(self):
        rows = [("f10", 1), ("f2", 2), ("f1", None), ("f3", 3)]
        t = TreeTable(0, 0, 30, 8, [{"title": "n", "w": 8}, {"title": "v", "w": 4}],
                      rows, children=lambda n: [])
        t.sort_by(0)
        self.assertEqual([r[0][0] for r in t.rows()], ["f1", "f2", "f3", "f10"])
        t.sort_by(1)
        self.assertEqual([r[0][0] for r in t.rows()], ["f10", "f2", "f3", "f1"])

    def test_selection_follows_node(self):
        t = make()
        t.sel = 2                                # setup.py
        node = t.selected()
        t.sort_by(1)
        self.assertIs(t.selected(), node)
        self.assertEqual(t.sel, 0)

    def test_header_mark(self):
        t = make()
        t.sort_by(2)
        app = App(transport=PipeTransport(60, 14), cols=60, rows=14)
        app.add(t)
        app._compose(app.screen)
        self.assertIn("Kind ▲", Harness(app, (60, 14)).frame().row(1))


class KeyTests(unittest.TestCase):
    def setUp(self):
        self.t = make(h=5)                       # 4 data rows
        self.app = App_()
        self.picked, self.acted = [], []
        self.t.on_select = lambda n, a: self.picked.append(n.name)
        self.t.on_activate = lambda n, a: self.acted.append(n.name)

    def k(self, *keys):
        for key in keys:
            self.t.on_key(key, self.app)

    def test_right_left(self):
        self.k("RIGHT")
        self.assertEqual(len(self.t.rows()), 6)
        self.k("RIGHT")                          # expanded: step to first child
        self.assertEqual(self.picked, ["main.py"])
        self.k("LEFT")                           # leaf: up to the parent
        self.assertEqual(self.t.selected().name, "src")
        self.k("LEFT")                           # collapse
        self.assertEqual(len(self.t.rows()), 3)

    def test_space_toggles_and_enter_activates(self):
        self.k(" ")
        self.assertEqual(len(self.t.rows()), 6)
        self.k(" ")
        self.assertEqual(len(self.t.rows()), 3)
        self.k("ENTER")
        self.assertEqual(self.acted, ["src"])

    def test_star_expands_subtree(self):
        self.k("*")
        self.assertEqual(len(self.t.rows()), 8)

    def test_navigation_and_scrolling(self):
        self.k("*", "END")
        self.assertEqual(self.t.sel, 7)
        self.assertEqual(self.t.top, 4)          # 8 rows, 4 visible
        self.k("HOME")
        self.assertEqual((self.t.sel, self.t.top), (0, 0))
        self.k("PGDN")
        self.assertEqual(self.t.sel, 4)
        self.k("PGUP", "DOWN", "DOWN", "UP")
        self.assertEqual(self.t.sel, 1)
        self.assertEqual(self.picked[-1], "main.py")

    def test_sort_keys(self):
        self.k("s")
        self.assertEqual((self.t.sort_col, self.t.sort_dir), (0, 1))
        self.k("s")
        self.assertEqual(self.t.sort_dir, -1)
        self.k("S")
        self.assertEqual((self.t.sort_col, self.t.sort_dir), (1, 1))

    def test_typeahead_and_unknown(self):
        self.k("d")
        self.assertEqual(self.t.selected().name, "docs")
        self.assertFalse(self.t.on_key("F7", self.app))

    def test_empty(self):
        t = TreeTable(0, 0, 20, 5, COLS, [])
        self.assertTrue(t.on_key("DOWN", self.app))
        self.assertIsNone(t.selected())


class MouseTests(unittest.TestCase):
    def setUp(self):
        self.t = make(h=6)
        self.app = App(transport=PipeTransport(60, 14), cols=60, rows=14)
        self.app.add(self.t)
        self.app._compose(self.app.screen)
        self.picked = []
        self.t.on_select = lambda n, a: self.picked.append(n.name)

    def click(self, x, y):
        self.app._dispatch(("MOUSE_DOWN", x, y, 0))
        self.app._dispatch(("MOUSE_UP", x, y, 0))

    def test_click_row_selects(self):
        self.click(10, 1 + 1 + 1)               # header at y=1, rows from y=2
        self.assertEqual(self.t.selected().name, "docs")
        self.assertEqual(self.picked, ["docs"])

    def test_click_expander(self):
        self.click(0, 2)
        self.assertEqual(len(self.t.rows()), 6)
        self.click(0, 2)
        self.assertEqual(len(self.t.rows()), 3)
        self.click(5, 2)                         # not the glyph: no toggle
        self.assertEqual(len(self.t.rows()), 3)

    def test_nested_expander(self):
        self.click(0, 2)
        self.click(2, 5)                         # "lib" at depth 1: glyph at x=2
        self.assertEqual(len(self.t.rows()), 8)

    def test_click_header_sorts(self):
        self.click(25, 1)                        # the Size title
        self.assertEqual(self.t.sort_col, 1)
        self.click(25, 1)
        self.assertEqual(self.t.sort_dir, -1)

    def test_wheel(self):
        self.app._dispatch(("MOUSE_WHEEL_DOWN", 10, 3))
        self.assertEqual(self.t.sel, 1)
        self.app._dispatch(("MOUSE_WHEEL_UP", 10, 3))
        self.assertEqual(self.t.sel, 0)

    def test_double_click_activates(self):
        acted = []
        self.t.on_activate = lambda n, a: acted.append(n.name)
        self.click(10, 2)
        self.click(10, 2)
        self.assertEqual(acted, ["src"])

    def test_scrollbar_click(self):
        self.t.expand_all(self.t.roots[0])
        self.assertEqual(len(self.t.rows()), 8)
        self.app._compose(self.app.screen)
        self.click(49, 1 + 6 - 1)               # down arrow at the bottom of the bar
        self.assertEqual(self.t.top, 1)


class VirtualTests(unittest.TestCase):
    N = 100000

    def test_100k_rows(self):
        calls = [0]
        rows = [("row %d" % i, i, "x") for i in range(self.N)]

        def cells(n):
            calls[0] += 1
            return n

        t = TreeTable(0, 1, 80, 30, COLS, rows, children=lambda n: [], cells=cells)
        app = App(transport=PipeTransport(80, 40), cols=80, rows=40)
        app.add(t)
        t.on_key("END", app)
        self.assertEqual(t.sel, self.N - 1)
        calls[0] = 0
        t0 = time.perf_counter()
        for _ in range(5):
            t.invalidate()
            app._compose(app.screen)
        per_frame = (time.perf_counter() - t0) / 5
        self.assertLessEqual(calls[0], 5 * 30)       # visible rows only
        self.assertLess(per_frame, 0.05)
        self.assertIn("row 99999", "".join(app.screen.ch[(1 + 29) * 80:(1 + 30) * 80]))

    def test_100k_nested_and_sort(self):
        roots = [(i, "g%d" % (i % 10)) for i in range(1000)]
        kids = {}
        for r in roots:
            kids[id(r)] = [("%d.%d" % (r[0], j), "k") for j in range(100)]
        t = TreeTable(0, 1, 80, 30, [{"title": "n", "w": 20}, {"title": "g", "w": 20}],
                      roots, children=lambda n: kids.get(id(n), []),
                      cells=lambda n: (str(n[0]), n[1]))
        for r in roots:
            t.expand(r)
        self.assertEqual(len(t.rows()), 101000)
        t0 = time.perf_counter()
        t.sort_by(0)
        t.sort_by(0)                                   # descending
        self.assertLess(time.perf_counter() - t0, 5.0)
        rows = t.rows()
        self.assertEqual(rows[0][0][0], 999)
        self.assertEqual(rows[1][0][0], "999.99")


class FrameTests(unittest.TestCase):
    def test_golden(self):
        t = make(w=44, h=10)
        t.expand_all(t.roots[0])
        t.expand(t.roots[1])
        t.sel = 3
        app = App(transport=PipeTransport(48, 12), cols=48, rows=12)
        app.add(t)
        frame = Harness(app, (48, 12)).frame()
        assert_frame(frame, os.path.join(SNAP, "treetable_basic.txt"))

    def test_draw_cache_follows_state(self):
        t = make(w=44, h=10)
        app = App(transport=PipeTransport(48, 12), cols=48, rows=12)
        app.add(t)
        h = Harness(app, (48, 12))
        before = h.frame().text()
        t.expand(t.roots[0])
        self.assertNotEqual(before, h.frame().text())
        t.collapse(t.roots[0])
        self.assertEqual(before, h.frame().text())
        t.sort_by(1)
        self.assertIn("Size ▲", h.frame().text())


if __name__ == "__main__":
    unittest.main()
