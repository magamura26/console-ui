"""
Table/DataTable incremental filter and header-edge column resize;
ListBox/Tree/Select typeahead.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui import widgets_data as WD  # noqa: E402
from console_ui.widgets import TYPEAHEAD_RESET, typeahead  # noqa: E402


class FakeApp:
    zebra = True

    def focused(self):
        return None


def row_text(scr, x, y, w):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(w))


COLS = [{"title": "Name", "w": 8}, {"title": "N", "w": 4, "align": "right",
                                    "fmt": lambda v: "%03d" % v}]
ROWS = [["alpha", 1], ["beta", 2], ["gamma", 3], ["delta", 4], ["epsilon", 5]]


class TestTableFilter(unittest.TestCase):
    def test_string_filter_matches_formatted_cells(self):
        t = W.Table(0, 0, COLS, [list(r) for r in ROWS], w=20, h=8)
        t.sel = 3
        t.set_filter("a")                      # alpha, beta, gamma, delta
        self.assertEqual([r[0] for r in t._visible_rows()],
                         ["alpha", "beta", "gamma", "delta"])
        self.assertEqual((t.sel, t.top), (0, 0))
        t.set_filter("00")                     # the fmt output "001".."005"
        self.assertEqual(len(t._visible_rows()), 5)
        t.set_filter("005")
        self.assertEqual([r[0] for r in t._visible_rows()], ["epsilon"])
        t.set_filter("")
        self.assertIs(t._visible_rows(), t.rows)
        self.assertIsNone(t.filter)

    def test_callable_filter_and_selection_indexes_the_view(self):
        seen = []
        dt = W.DataTable(0, 0, COLS, [list(r) for r in ROWS], w=20, h=8,
                         on_select=lambda i, a: seen.append(i),
                         on_activate=lambda i, a: seen.append(("act", i)))
        dt.set_filter(lambda r: r[1] % 2 == 1)   # alpha, gamma, epsilon
        app = FakeApp()
        dt.on_key("END", app)
        self.assertEqual(dt.sel, 2)
        self.assertEqual(dt.selected_row(), ["epsilon", 5])
        dt.on_key("ENTER", app)
        self.assertEqual(seen, [2, ("act", 2)])
        scr = Screen(30, 10)
        dt.draw(scr, None, app, True)
        self.assertEqual(row_text(scr, 1, 3, 5), "alpha")
        self.assertEqual(row_text(scr, 1, 4, 5), "gamma")
        self.assertEqual(row_text(scr, 1, 5, 7), "epsilon")
        self.assertEqual(row_text(scr, 1, 6, 7), "       ")
        # a click on the second visible row selects gamma
        dt.on_click(app, 2, 4)
        self.assertEqual(dt.selected_row(), ["gamma", 3])

    def test_sort_applies_to_the_filtered_view(self):
        t = W.Table(0, 0, COLS, [list(r) for r in ROWS], w=20, h=8)
        t.set_filter("a")
        t.sort_by(0)
        t.sort_by(0)                           # descending
        self.assertEqual([r[0] for r in t._visible_rows()],
                         ["gamma", "delta", "beta", "alpha"])
        self.assertEqual(t.rows[0][0], "gamma")   # the model was sorted too

    def test_empty_view_is_safe(self):
        t = W.Table(0, 0, COLS, [list(r) for r in ROWS], w=20, h=8)
        t.set_filter("zzz")
        self.assertIsNone(t.selected_row())
        self.assertTrue(t.on_key("DOWN", FakeApp()))
        self.assertTrue(t.on_wheel(1, FakeApp()))
        scr = Screen(30, 10)
        t.draw(scr, None, FakeApp(), True)
        self.assertIsNone(t._row_at(3))

    def test_set_data_clears_the_filter(self):
        dt = W.DataTable(0, 0, COLS, [list(r) for r in ROWS], w=20, h=8)
        dt.set_filter("a")
        dt.set_data(COLS, [["x", 1]])
        self.assertIsNone(dt.filter)
        self.assertEqual(len(dt._visible_rows()), 1)


class TestColumnResize(unittest.TestCase):
    def _resize(self, cls):
        cols = [{"title": "Name", "w": 8}, {"title": "N", "w": 4}]
        t = cls(0, 0, cols, [list(r) for r in ROWS], w=24, h=8)
        app = FakeApp()
        hy = t._header_y() - t.y
        edge = 1 + 8                           # the separator cell after Name
        t.on_click(app, edge, hy)
        self.assertEqual(t.sort_col, -1)       # an edge press does not sort
        self.assertIsNotNone(t._resize_col)
        t.on_drag(app, edge + 3, hy)
        self.assertEqual(cols[0]["w"], 11)
        t.on_drag(app, edge - 20, hy)
        self.assertEqual(cols[0]["w"], 1)      # never below 1
        t.on_release(app, edge - 20, hy)
        self.assertIsNone(t._resize_col)
        # the cell just before the edge also grabs it; a title cell sorts
        cols[0]["w"] = 8
        t.on_click(app, edge - 1, hy)
        self.assertIsNotNone(t._resize_col)
        t.on_release(app, edge - 1, hy)
        t.on_click(app, 3, hy)
        self.assertEqual(t.sort_col, 0)
        self.assertIsNone(t._resize_col)
        # a drag below the header still selects rows
        t.on_click(app, 3, hy + 2)
        t.on_drag(app, 3, hy + 3)
        self.assertEqual(t.sel, 1)

    def test_table(self):
        self._resize(W.Table)

    def test_datatable(self):
        self._resize(W.DataTable)


class TestTypeahead(unittest.TestCase):
    LABELS = ["apple", "avocado", "banana", "blueberry", "cherry"]

    def test_helper(self):
        st, i = typeahead(("", 0.0), "b", self.LABELS, 0, 10.0)
        self.assertEqual(i, 2)
        st, i = typeahead(st, "l", self.LABELS, i, 10.5)      # "bl" within 1 s
        self.assertEqual((st[0], i), ("bl", 3))
        st, i = typeahead(st, "a", self.LABELS, i, 10.5 + TYPEAHEAD_RESET + 0.1)
        self.assertEqual((st[0], i), ("a", 0))               # reset, wraps
        st, i = typeahead(st, "a", self.LABELS, 0, 11.7)
        self.assertEqual((st[0], i), ("aa", None))
        st, i = typeahead(st, "a", self.LABELS, 0, 20.0)     # one letter: next match
        self.assertEqual(i, 1)
        self.assertEqual(typeahead(("", 0.0), "x", [], 0, 1.0)[1], None)

    def test_listbox(self):
        seen = []
        lb = W.ListBox(0, 0, list(self.LABELS), w=20, h=6,
                       on_select=lambda i, a: seen.append(i))
        app = FakeApp()
        self.assertTrue(lb.on_key("c", app))
        self.assertEqual((lb.sel, seen), (4, [4]))
        lb.on_key("b", app)                        # "cb": no such item
        self.assertEqual(lb.sel, 4)
        lb._ta = (lb._ta[0], lb._ta[1] - 2 * TYPEAHEAD_RESET)   # the prefix expires
        lb.on_key("b", app)
        self.assertEqual(lb.sel, 2)
        lb._ta = (lb._ta[0], lb._ta[1] - 2 * TYPEAHEAD_RESET)
        lb.on_key("b", app)                        # one letter again: next b
        self.assertEqual(lb.sel, 3)
        self.assertFalse(lb.on_key(" ", app))      # space is not typeahead
        self.assertTrue(lb.on_key("z", app))       # consumed even without a hit
        self.assertEqual(lb.sel, 3)

    def test_select(self):
        se = W.Select(0, 0, list(self.LABELS), 0, w=12)
        self.assertTrue(se.on_key("b", FakeApp()))
        self.assertEqual(se.sel, 2)
        se.on_key("l", FakeApp())
        self.assertEqual(se.sel, 3)

    def test_tree(self):
        seen = []
        tr = WD.Tree(0, 0, 20, 6, roots=list(self.LABELS),
                     on_select=lambda n, a: seen.append(n))
        self.assertTrue(tr.on_key("c", FakeApp()))
        self.assertEqual((tr.sel, seen), (4, ["cherry"]))
        self.assertTrue(tr.on_key("*", FakeApp()))   # expand-all still wins
        self.assertEqual(tr.sel, 4)


if __name__ == "__main__":
    unittest.main()
