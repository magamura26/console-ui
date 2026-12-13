"""
CheckTable: per-row check marks on a DataTable.

Drives the widget headlessly (on_key / on_click / draw) against the shared
FakeApp; imports only console_ui.
"""
import collections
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
from test_conui_widgets import FakeApp, _row_text  # noqa: E402  shared fixture


def _cols():
    return [{"title": "ID", "w": 4}, {"title": "Name", "w": 8}]


def _rows(n=5):
    return [[i, "name%d" % i] for i in range(n)]


def _table(rows=None, **kw):
    """A 5-row CheckTable at (0, 0) and the list its on_change fills."""
    ev = []
    kw.setdefault("on_change", lambda checked, a: ev.append(list(checked)))
    t = W.CheckTable(0, 0, _cols(), _rows() if rows is None else rows, w=30, h=9, **kw)
    return t, ev


def _check_cells(t, scr=None):
    """The check column as drawn, one 3-char string per visible data row."""
    scr = scr or Screen(40, 10)
    t.draw(scr, 0, FakeApp(), True)
    y0 = t._data_y()
    shown = min(t._vis(), len(t._visible_rows()) - t.top)
    return [_row_text(scr, 1, y0 + r, 3) for r in range(shown)]


def _fg(scr, x, y):
    return scr.fg[scr._i(x, y)]


def _ids(rows):
    return [r[0] for r in rows]


class TestChecks(unittest.TestCase):
    def test_space_toggles_and_moves_down(self):
        t, ev = _table()
        app = FakeApp()
        self.assertTrue(t.on_key(" ", app))
        self.assertEqual((t.values(), t.sel), ([[0, "name0"]], 1))
        t.on_key(" ", app)
        self.assertEqual(t.values(), [[0, "name0"], [1, "name1"]])
        t.on_key("HOME", app)
        t.on_key(" ", app)                      # row 0 off again
        self.assertEqual(t.values(), [[1, "name1"]])
        self.assertEqual(len(ev), 3)
        self.assertEqual(_check_cells(t), ["[ ]", "[✗]", "[ ]", "[ ]", "[ ]"])

    def test_space_on_the_last_row_stays_there(self):
        t, _ = _table(rows=_rows(2))
        app = FakeApp()
        t.on_key("END", app)
        t.on_key(" ", app)
        self.assertEqual((t.sel, t.values()), (1, [[1, "name1"]]))
        self.assertTrue(_table(rows=[])[0].on_key(" ", app))

    def test_a_and_n_check_every_checkable_row(self):
        t, ev = _table(checkable=lambda r: r[0] != 2)
        app = FakeApp()
        self.assertTrue(t.on_key("a", app))
        self.assertEqual(_ids(t.values()), [0, 1, 3, 4])
        t.on_key("A", app)                      # nothing changes: no event
        self.assertTrue(t.on_key("n", app))
        self.assertEqual(t.values(), [])
        t.on_key("N", app)
        self.assertEqual(len(ev), 2)

    def test_uncheckable_rows_show_a_dash_and_refuse_checks(self):
        t, ev = _table(checkable=lambda r: r[0] % 2 == 0)
        app = FakeApp()
        scr = Screen(40, 10)
        self.assertEqual(_check_cells(t, scr), ["[ ]", "[-]", "[ ]", "[-]", "[ ]"])
        y = t._data_y()
        self.assertEqual(_fg(scr, 1, y + 1), "textDim")      # [-] dimmed
        self.assertEqual(_fg(scr, 1, y + 2), "textDim")      # [ ] dimmed too
        t.toggle(2, app)
        t.draw(scr, 0, FakeApp(), True)
        self.assertEqual(_fg(scr, 1, y + 2), "accent")       # [✗] accent
        t.toggle(2, app)
        del ev[:]
        t.on_key("DOWN", app)
        t.on_key(" ", app)                      # row 1: no check, still moves on
        self.assertEqual((t.sel, t.values(), ev), (2, [], []))
        t.toggle(1, app)
        self.assertEqual(ev, [])

    def test_checkable_is_consulted_live(self):
        locked = set()
        t, ev = _table(checkable=lambda r: r[0] not in locked)
        app = FakeApp()
        t.on_key("DOWN", app)
        t.on_key(" ", app)                      # check row 1 while it is free
        self.assertEqual(_ids(t.values()), [1])
        locked.add(1)
        self.assertEqual(_check_cells(t)[1], "[-]")
        self.assertEqual(t.values(), [])   # suspended while locked
        t.on_key("UP", app)
        n = len(ev)
        t.on_key(" ", app)                      # inert: no change, cursor moves
        self.assertEqual((t.sel, t.values(), len(ev)), (2, [], n))
        t.on_key("a", app)
        self.assertEqual(_ids(t.values()), [0, 2, 3, 4])
        locked.clear()
        self.assertEqual(_ids(t.values()), [0, 1, 2, 3, 4])
        locked.add(1)
        t.set_data(_cols(), _rows())            # a refresh keeps the suspended check
        locked.clear()
        self.assertEqual(_ids(t.values()), [0, 1, 2, 3, 4])
        locked.add(1)
        t.on_key("n", app)                      # n clears a suspended check too
        locked.clear()
        self.assertEqual(t.values(), [])

    def test_enter_reaches_the_base_activation(self):
        seen = []
        t, _ = _table(on_activate=lambda i, a: seen.append(i))
        self.assertTrue(t.on_key("ENTER", FakeApp()))
        self.assertEqual(seen, [0])
        self.assertFalse(_table()[0].on_key("ENTER", FakeApp()))

    def test_check_changes_dirty_the_draw_cache(self):
        t, _ = _table()
        app = FakeApp()
        t.cache_draw = True
        t.draw(Screen(40, 10), 0, app, True)
        object.__setattr__(t, "_inv", False)    # as App does after caching a draw
        t.on_key("a", app)
        self.assertTrue(t._inv)
        object.__setattr__(t, "_inv", False)
        t.on_key("END", app)
        object.__setattr__(t, "_inv", False)
        t.on_key(" ", app)                      # last row: sel does not move
        self.assertTrue(t._inv)


class TestDataAndSorting(unittest.TestCase):
    def test_sorting_the_check_column_groups_the_rows(self):
        t, _ = _table(checkable=lambda r: r[0] != 4)
        app = FakeApp()
        t.on_key("DOWN", app)
        t.on_key(" ", app)                      # check row 1
        t.on_key("s", app)                      # ascending: [-] [ ] [✗]
        self.assertEqual(_ids(t.rows), [4, 0, 2, 3, 1])
        self.assertEqual(_check_cells(t), ["[-]", "[ ]", "[ ]", "[ ]", "[✗]"])
        t.on_key("s", app)                      # descending: checked first
        self.assertEqual(_ids(t.rows), [1, 0, 2, 3, 4])
        self.assertEqual(t.values(), [[1, "name1"]])

    def test_checks_survive_a_sort_on_a_user_column(self):
        t, _ = _table()
        t.on_key(" ", FakeApp())
        t.sort_by(1)
        t.sort_by(1)                            # ID descending
        self.assertEqual(_ids(t.rows), [4, 3, 2, 1, 0])
        self.assertEqual(t.values(), [[0, "name0"]])

    def test_set_data_keeps_the_checks_of_surviving_rows(self):
        t, _ = _table()
        app = FakeApp()
        t.on_key(" ", app)
        t.on_key(" ", app)                      # rows 0 and 1
        t.set_data(_cols(), [[1, "name1"], [7, "name7"], [0, "name0"]])
        self.assertEqual(t.values(), [[1, "name1"], [0, "name0"]])
        t.set_data(_cols(), [[1, "name1"]], keep_checks=False)
        self.assertEqual((t.values(), t.sel, t.top), ([], 0, 0))

    def test_key_identifies_a_row_across_refreshes(self):
        t, _ = _table(key=lambda r: r[0])
        t.on_key(" ", FakeApp())
        t.set_data(_cols(), [[5, "other"], [0, "renamed"]])
        self.assertEqual(t.values(), [[0, "renamed"]])

    def test_n_clears_checks_of_rows_taken_out_of_the_list(self):
        t, _ = _table()
        app = FakeApp()
        t.on_key(" ", app)
        r0 = t.rows.pop(0)                      # the shared list, edited in place
        t.on_key("n", app)
        t.rows.insert(0, r0)
        self.assertEqual((t.values(), _check_cells(t)[0]), ([], "[ ]"))

    def test_rows_may_be_any_iterable(self):
        t = W.CheckTable(0, 0, _cols(), (r for r in _rows(3)), w=30, h=9)
        self.assertEqual(_check_cells(t), ["[ ]"] * 3)
        t.toggle(1)
        t.set_data(_cols(), {i: r for i, r in enumerate(_rows(3))}.values())
        self.assertEqual(t.values(), [[1, "name1"]])

    def test_rows_with_unhashable_cells_keep_checks(self):
        cols = [{"title": "ID", "w": 4}, {"title": "Tags", "w": 10, "fmt": ", ".join}]
        t = W.CheckTable(0, 0, cols, [[1, ["a", "b"]], [2, ["c"]]], w=30, h=9)
        t.toggle(0)
        t.set_data(cols, [[2, ["c"]], [1, ["a", "b"]], [3, {"k": 1}]])
        self.assertEqual(t.values(), [[1, ["a", "b"]]])
        t.toggle(2)
        self.assertEqual(_ids(t.values()), [1, 3])

    def test_rows_and_cols_are_the_callers_own(self):
        Row = collections.namedtuple("Row", "id name")
        rows = [Row(1, "a"), Row(2, "b"), Row(3, "c")]
        cols = [{"title": "ID", "w": 4, "role": lambda v, r: "accent" if r.id == 2 else "text"},
                {"title": "Name", "w": 8}]
        t = W.CheckTable(0, 0, cols, rows, w=30, h=9, key=lambda r: r.id,
                         checkable=lambda r: r.name != "c")
        app = FakeApp()
        scr = Screen(40, 10)
        self.assertEqual(_check_cells(t, scr), ["[ ]", "[ ]", "[-]"])
        self.assertEqual(_fg(scr, 5, t._data_y() + 1), "accent")   # role saw r.id
        self.assertIs(t.rows, rows)
        self.assertIs(t.selected_row(), rows[0])
        t.on_key(" ", app)
        self.assertIs(t.values()[0], rows[0])
        self.assertIs(t.user_row(1), rows[1])
        self.assertEqual(t.to_spec()["rows"], rows)
        self.assertIs(t.to_spec()["cols"][0], cols[0])
        t.set_data(cols, [Row(2, "b"), Row(1, "a2")])             # same id, new object
        self.assertEqual(t.values(), [Row(1, "a2")])
        rows2 = t.rows
        rows2.append(Row(9, "late"))            # shared list, as with DataTable
        self.assertEqual(_check_cells(t)[2], "[ ]")

    def test_header_resize_shows_in_the_spec(self):
        cols = _cols()
        t = W.CheckTable(0, 0, cols, _rows(2), w=30, h=9)
        app = FakeApp()
        hy = t._header_y() - t.y
        edge = 1 + 3 + 1 + cols[0]["w"]         # frame, checks, separator, ID
        t.on_click(app, edge, hy)
        t.on_drag(app, edge + 3, hy)
        self.assertEqual((cols[0]["w"], t.to_spec()["cols"][0]["w"]), (7, 7))

    def test_spec_reports_the_callers_columns_only(self):
        t = W.CheckTable(0, 0, _cols(), _rows(2), w=30, h=9)
        spec = t.to_spec()
        self.assertEqual((spec["kind"], spec["rows"]), ("checktable", _rows(2)))
        self.assertEqual([c["title"] for c in spec["cols"]], ["ID", "Name"])
        self.assertEqual(t.cols[0]["w"], 3)     # the check column stays internal


class TestMouseAndFilter(unittest.TestCase):
    def test_click_on_the_check_cell_toggles(self):
        sel = []
        t, _ = _table(on_select=lambda i, a: sel.append(i))
        app = FakeApp()
        y = t._data_y() - t.y + 1               # widget-local y of row 1
        t.on_click(app, 2, y)                   # inside "[ ]"
        self.assertEqual((t.sel, t.values()), (1, [[1, "name1"]]))
        t.on_click(app, 8, y)                   # a data cell: select only
        self.assertEqual(t.values(), [[1, "name1"]])
        t.on_click(app, 8, y + 1, 2)            # the button argument is accepted
        self.assertEqual((t.sel, sel), (2, [1, 2]))

    def test_click_toggles_the_row_hit_even_if_on_select_refilters(self):
        t, _ = _table()
        t.on_select = lambda i, a: t.set_filter("name4")
        app = FakeApp()
        t.on_click(app, 2, t._data_y() - t.y + 1)
        self.assertEqual(t.values(), [[1, "name1"]])

    def test_click_does_not_check_a_row_on_select_replaced(self):
        t, ev = _table()
        t.on_select = lambda i, a: t.set_data(_cols(), _rows())   # fresh objects
        app = FakeApp()
        t.on_click(app, 2, t._data_y() - t.y + 1)
        self.assertEqual((t.values(), ev, t._checked), ([], [], {}))

    def test_space_and_click_toggle_the_row_shown_under_a_filter(self):
        t, _ = _table()
        app = FakeApp()
        t.set_filter("name3")                   # one visible row: id 3
        self.assertEqual(_check_cells(t), ["[ ]"])
        t.on_key(" ", app)
        self.assertEqual((t.values(), t.user_row(0)), ([[3, "name3"]], [3, "name3"]))
        self.assertEqual(_check_cells(t), ["[✗]"])
        t.on_click(app, 2, t._data_y() - t.y)   # that row's check cell
        self.assertEqual(t.values(), [])
        t.set_filter(None)
        self.assertEqual(_check_cells(t), ["[ ]"] * 5)

    def test_a_checks_the_rows_the_filter_shows_and_n_clears_all(self):
        t, _ = _table()
        app = FakeApp()
        t.set_filter("name3")
        t.on_key("a", app)
        self.assertEqual(t.values(), [[3, "name3"]])
        t.set_filter("name1")
        t.on_key("a", app)
        self.assertEqual(_ids(t.values()), [1, 3])
        t.on_key("n", app)
        self.assertEqual(t.values(), [])

    def test_string_filter_ignores_the_check_column(self):
        t, _ = _table()
        app = FakeApp()
        t.on_key(" ", app)
        t.on_key(" ", app)
        for q in ("x", "[", "]", " ", "-"):
            t.set_filter(q)
            self.assertEqual(t._visible_rows(), [], q)
        t.set_filter("name1")
        self.assertEqual(_ids(t._visible_rows()), [1])

    def test_callable_filter_and_selected_row_see_the_callers_row(self):
        t, _ = _table()
        t.set_filter(lambda r: r[0] >= 3)
        self.assertEqual(_ids(t._visible_rows()), [3, 4])
        self.assertIs(t.selected_row(), t.rows[3])
        self.assertEqual(t.selected_row(), [3, "name3"])

    def test_check_column_scrolls_away_with_the_columns(self):
        cols = [{"title": "A", "w": 10}, {"title": "B", "w": 10}]
        t = W.CheckTable(0, 0, cols, _rows(3), w=14, h=6)
        app = FakeApp()
        y = t._data_y() - t.y
        self.assertTrue(t.on_key("RIGHT", app))
        self.assertEqual(t.col_off, 1)
        t.on_click(app, 2, y)                   # now a cell of column A
        self.assertEqual(t.values(), [])
        t.on_key("LEFT", app)
        t.on_click(app, 2, y)
        self.assertEqual(t.values(), [[0, "name0"]])


if __name__ == "__main__":
    unittest.main()
