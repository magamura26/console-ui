"""
``DataTable`` over a row source (rows read on demand, sorted and filtered by
the source) and its selection modes: row, cell, column.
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

from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import DataTable, Table, Widget  # noqa: E402


def _cols():
    return [{"title": "ID", "w": 4}, {"title": "NAME", "w": 10},
            {"title": "SQ", "w": 6, "align": "right"}]


class Source:
    """A million rows that exist only when asked for."""

    def __init__(self, n=1000000):
        self.n = n
        self.read = []
        self.sorted = []
        self.queries = []

    def __len__(self):
        return self.n

    def row(self, i):
        self.read.append(i)
        return (i, "name %d" % i, i * i)


class SortingSource(Source):
    def sort(self, col, descending):
        self.sorted.append((col, descending))


class FilteringSource(Source):
    def filter(self, query):
        self.queries.append(query)
        self.n = 1000000 if query is None else 3


class Lazy:
    """A sequence without ``row()``: ``len()`` and ``[i]`` only."""

    def __init__(self, n):
        self.n = n

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        if not 0 <= i < self.n:
            raise IndexError(i)
        return (i, "lazy %d" % i, -i)


def _table(rows, w=40, h=10, **kw):
    return DataTable(0, 0, _cols(), rows, w=w, h=h, **kw)


def _draw(table):
    scr = Screen(table.w + 2, table.h + 2)
    table.draw(scr, {}, None, True)
    return scr


def _line(scr, y):
    return "".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])


DATA_Y = 3                              # box top, title row, divider
COL_X = (1, 6, 17)                      # where the three columns start


def _cell_bg(scr, r, c, width):
    at = (DATA_Y + r) * scr.cols + COL_X[c]
    return set(scr.bg[at:at + width])


class TestRowSource(unittest.TestCase):
    def test_only_the_rows_on_screen_are_read(self):
        src = Source()
        table = _table(src)
        scr = _draw(table)
        vis = table._vis()
        self.assertEqual(vis, 6)
        self.assertEqual(sorted(set(src.read)), list(range(vis)))
        self.assertLessEqual(len(src.read), 2 * vis)
        self.assertIn("name 0", _line(scr, DATA_Y))
        self.assertIn("name 5", _line(scr, DATA_Y + 5))

    def test_the_far_end_is_one_key_away(self):
        src = Source()
        table = _table(src)
        table.on_key("END", None)
        self.assertEqual(table.sel, 999999)
        del src.read[:]
        scr = _draw(table)
        self.assertEqual(sorted(set(src.read)), list(range(999994, 1000000)))
        self.assertIn("name 9999…", _line(scr, DATA_Y + 5))     # cut to the column
        self.assertEqual(table.selected_row(), (999999, "name 999999", 999999 ** 2))

    def test_paging_and_the_wheel_and_a_click(self):
        src = Source()
        table = _table(src)
        table.on_key("PGDN", None)
        self.assertEqual(table.sel, 6)
        table.on_wheel(1, None)
        self.assertEqual(table.sel, 7)
        _draw(table)
        table.on_click(None, 3, DATA_Y + 2)
        self.assertEqual(table.sel, table.top + 2)

    def test_a_source_that_sorts_is_asked_to(self):
        src = SortingSource()
        table = _table(src)
        table.sort_by(2)
        table.sort_by(2)
        table.on_key("s", None)
        self.assertEqual(src.sorted, [(2, False), (2, True), (0, False)])
        self.assertEqual((table.sort_col, table.sort_dir), (0, 1))
        self.assertIn("ID ▲", _line(_draw(table), 1))

    def test_a_source_that_cannot_sort_keeps_its_order(self):
        table = _table(Source())
        table.sort_by(1)
        self.assertEqual(table.sort_col, -1)
        fixed = _table(((2, "b", 4), (1, "a", 1)))
        fixed.sort_by(0)                             # a tuple: no error either
        self.assertEqual(fixed.selected_row(), (2, "b", 4))

    def test_a_source_that_filters_is_asked_to(self):
        src = FilteringSource()
        table = _table(src)
        table.on_key("END", None)
        table.set_filter("abc")
        self.assertEqual(src.queries, ["abc"])
        self.assertEqual((table.sel, table.top), (0, 0))
        self.assertEqual(len(table._visible_rows()), 3)
        del src.read[:]
        _draw(table)
        self.assertEqual(sorted(set(src.read)), [0, 1, 2])      # not a million
        table.set_filter("")
        self.assertEqual(src.queries, ["abc", None])
        self.assertEqual(table.filter, None)

    def test_a_source_that_cannot_filter_is_read_through(self):
        table = _table(Source(50))
        table.set_filter("name 4")
        shown = [row[0] for row in table._visible_rows()]
        self.assertEqual(shown, [4] + list(range(40, 50)))
        table.set_filter(lambda row: row[0] < 2)
        self.assertEqual(len(table._visible_rows()), 2)

    def test_any_sequence_will_do(self):
        table = _table(Lazy(500))
        table.on_key("END", None)
        self.assertIn("lazy 499", _line(_draw(table), DATA_Y + 5))
        plain = Table(0, 0, _cols(), Lazy(3), w=40, h=10)
        self.assertIn("lazy 2", _line(_draw(plain), DATA_Y + 2))

    def test_an_empty_source(self):
        table = _table(Source(0))
        _draw(table)
        self.assertEqual(table.selected_row(), None)
        self.assertTrue(table.on_key("DOWN", None))
        self.assertEqual(table.sel, 0)

    def test_a_source_is_not_written_into_a_spec(self):
        d = _table(Source()).to_spec()
        self.assertEqual(d["rows"], [])
        self.assertEqual(_table([[1, "a", 1]]).to_spec()["rows"], [[1, "a", 1]])

    def test_set_data_takes_a_source_too(self):
        table = _table([[1, "a", 1]])
        table.set_data(_cols(), Source(9))
        self.assertEqual(len(table._visible_rows()), 9)


ROWS = [[i, "name %d" % i, i * i] for i in range(20)]


class TestSelectionModes(unittest.TestCase):
    def test_the_default_is_the_whole_row(self):
        table = _table(list(ROWS))
        self.assertEqual(table.select, "row")
        scr = _draw(table)
        for c, width in enumerate((4, 10, 6)):
            self.assertEqual(_cell_bg(scr, 0, c, width), {"selBg"})
        self.assertEqual(_table(list(ROWS), select="nonsense").select, "row")

    def test_cell_mode_marks_one_cell(self):
        table = _table(list(ROWS), select="cell")
        table.sel, table.sel_col = 1, 1
        scr = _draw(table)
        self.assertEqual(_cell_bg(scr, 1, 1, 10), {"selBg"})
        self.assertNotIn("selBg", _cell_bg(scr, 1, 0, 4))
        self.assertNotIn("selBg", _cell_bg(scr, 1, 2, 6))
        self.assertNotIn("selBg", _cell_bg(scr, 0, 1, 10))
        self.assertIn("name 1", _line(scr, DATA_Y + 1))
        self.assertEqual(table.selected_cell(), (1, 1))
        self.assertEqual(table.selected_value(), "name 1")

    def test_a_right_aligned_cell_keeps_its_place(self):
        table = _table(list(ROWS), select="cell")
        table.sel, table.sel_col = 3, 2
        before = _line(_draw(_table(list(ROWS))), DATA_Y + 2)
        scr = _draw(table)
        self.assertEqual(_line(scr, DATA_Y + 2), before)
        self.assertEqual(_line(scr, DATA_Y + 3)[COL_X[2]:COL_X[2] + 6], "     9")
        self.assertEqual(_cell_bg(scr, 3, 2, 6), {"selBg"})

    def test_left_and_right_move_the_cell(self):
        seen = []
        table = _table(list(ROWS), select="cell")
        table.on_cell = lambda row, col, app: seen.append((row, col, app))
        self.assertTrue(table.on_key("RIGHT", "app"))
        self.assertTrue(table.on_key("RIGHT", "app"))
        self.assertTrue(table.on_key("RIGHT", "app"))         # already at the last
        self.assertEqual(table.sel_col, 2)
        self.assertTrue(table.on_key("LEFT", "app"))
        self.assertEqual(table.sel_col, 1)
        self.assertEqual(seen, [(0, 1, "app"), (0, 2, "app"), (0, 1, "app")])

    def test_moving_the_row_reports_the_row_and_the_cell(self):
        rows_seen, cells_seen = [], []
        table = _table(list(ROWS), select="cell",
                       on_select=lambda i, app: rows_seen.append(i))
        table.on_cell = lambda row, col, app: cells_seen.append((row, col))
        table.on_key("DOWN", None)
        table.on_key("RIGHT", None)
        self.assertEqual(rows_seen, [1])
        self.assertEqual(cells_seen, [(1, 0), (1, 1)])

    def test_the_marked_cell_is_scrolled_into_view(self):
        table = _table(list(ROWS), w=14, select="cell")         # room for ID and a bit
        self.assertEqual(table.col_off, 0)
        table.on_key("RIGHT", None)
        table.on_key("RIGHT", None)
        self.assertEqual(table.sel_col, 2)
        shown = {c: cw for c, _col, _off, cw in table._layout()}
        self.assertEqual(shown.get(2), 6)                       # whole, not clipped
        table.on_key("LEFT", None)
        table.on_key("LEFT", None)
        self.assertEqual((table.sel_col, table.col_off), (0, 0))

    def test_a_click_picks_the_cell(self):
        seen = []
        table = _table(list(ROWS), select="cell")
        table.on_cell = lambda row, col, app: seen.append((row, col))
        _draw(table)
        table.on_click(None, COL_X[2] + 1, DATA_Y + 4)
        self.assertEqual(table.selected_cell(), (4, 2))
        self.assertEqual(seen[-1], (4, 2))
        table.on_click(None, COL_X[2] - 1, DATA_Y + 4)          # the separator
        self.assertEqual(table.selected_cell(), (4, 2))

    def test_column_mode_marks_the_column_on_every_row(self):
        table = _table(list(ROWS), select="column")
        table.sel_col = 1
        scr = _draw(table)
        for r in range(table._vis()):
            self.assertEqual(_cell_bg(scr, r, 1, 10), {"selBg"}, r)
            self.assertNotIn("selBg", _cell_bg(scr, r, 0, 4))
            self.assertNotIn("selBg", _cell_bg(scr, r, 2, 6))
        self.assertTrue(table.on_key("RIGHT", None))
        self.assertEqual(table.sel_col, 2)
        table.on_key("DOWN", None)                              # still scrolls
        self.assertEqual(table.sel, 1)

    def test_s_sorts_by_the_marked_column(self):
        table = _table([[1, "b", 9], [2, "a", 4]], select="cell")
        table.on_key("RIGHT", None)
        table.on_key("s", None)
        self.assertEqual(table.sort_col, 1)
        self.assertEqual(table.rows[0][1], "a")
        row_mode = _table([[2, "a", 4], [1, "b", 9]])
        row_mode.on_key("s", None)
        self.assertEqual(row_mode.sort_col, 0)

    def test_copy_gives_the_cell_as_shown(self):
        cols = _cols()
        cols[2]["fmt"] = lambda v: "%d sq" % v
        table = DataTable(0, 0, cols, list(ROWS), w=40, h=10, select="cell")
        table.sel, table.sel_col = 3, 2
        self.assertEqual(table.copy_text(), "9 sq")
        self.assertEqual(_table(list(ROWS)).copy_text(), "")

    def test_row_mode_still_scrolls_the_columns(self):
        table = _table(list(ROWS), w=14)
        self.assertTrue(table.on_key("RIGHT", None))
        self.assertEqual(table.col_off, 1)
        wide = _table(list(ROWS), w=40)
        self.assertFalse(wide.on_key("RIGHT", None))            # all fit: not taken

    def test_an_empty_table_in_cell_mode(self):
        table = _table([], select="cell")
        _draw(table)
        self.assertEqual(table.selected_cell(), None)
        self.assertEqual(table.selected_value(), None)
        self.assertEqual(table.copy_text(), "")
        self.assertTrue(table.on_key("RIGHT", None))

    def test_spec_round_trip(self):
        table = _table(list(ROWS[:2]), select="column")
        d = table.to_spec()
        self.assertEqual(d["select"], "column")
        again = Widget.from_spec(d)
        self.assertEqual(again.select, "column")
        self.assertEqual(again.to_spec(), d)


if __name__ == "__main__":
    unittest.main()
