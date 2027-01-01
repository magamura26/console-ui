"""
Headless tests for the console_ui DataTable and ListBox selection callbacks.

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, drive widgets directly (on_key/on_click/draw) against a
FakeApp, never call app.run() / RawMode. Imports ONLY console_ui.
"""
import datetime
import os
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui import keyboard
from console_ui.screen import BOX, Screen
from console_ui.themes import THEMES
from console_ui.widgets import DataTable, DatePicker, ListBox, Table
from console_ui.calendar_model import cal_grid, cal_move

PAL = THEMES["syard"]


def _row_text(scr, x0, y, w):
    """Concatenate w cells starting at (x0, y) into a plain string."""
    return "".join(scr.ch[scr._i(x0 + k, y)] for k in range(w))


class FakeApp:
    """Mirrors the parts of App that widgets touch."""

    def __init__(self, cols=100, rows=34):
        self.cols = cols
        self.rows = rows
        self.widgets = []
        self.focus_list = []
        self.focus_idx = 0
        self.zebra = True

    def add(self, w):
        self.widgets.append(w)
        if getattr(w, "focusable", True) and not getattr(w, "disabled", False):
            self.focus_list.append(w)
        return w

    def focused(self):
        return self.focus_list[self.focus_idx] if self.focus_list else None


def wide_cols(n=12, w=5):
    return [{"title": f"C{i}", "w": w} for i in range(n)]


def wide_rows(n=50, ncols=12):
    return [[r * 100 + c for c in range(ncols)] for r in range(n)]


def make_table(**kw):
    kw.setdefault("cols", wide_cols())
    kw.setdefault("rows", wide_rows())
    return DataTable(2, 3, kw.pop("cols"), kw.pop("rows"), **kw)


class TestDataTablePaging(unittest.TestCase):
    def test_paging_keys_move_selection(self):
        dt = make_table(w=44, h=8)      # _vis() == 4 (h-4), 50 rows
        app = FakeApp()
        self.assertTrue(dt.on_key("PGDN", app))
        self.assertEqual(dt.sel, 4)
        dt.on_key("PGDN", app)
        self.assertEqual(dt.sel, 8)
        self.assertTrue(dt.on_key("PGUP", app))
        self.assertEqual(dt.sel, 4)
        self.assertTrue(dt.on_key("END", app))
        self.assertEqual(dt.sel, 49)
        dt.on_key("PGDN", app)          # clamp at last row
        self.assertEqual(dt.sel, 49)
        self.assertTrue(dt.on_key("HOME", app))
        self.assertEqual(dt.sel, 0)
        dt.on_key("PGUP", app)          # clamp at first row
        self.assertEqual(dt.sel, 0)

    def test_up_down_still_work(self):
        dt = make_table()
        app = FakeApp()
        dt.on_key("DOWN", app)
        self.assertEqual(dt.sel, 1)
        dt.on_key("UP", app)
        self.assertEqual(dt.sel, 0)
        dt.on_key("UP", app)            # clamp
        self.assertEqual(dt.sel, 0)


class TestDataTableCallbacks(unittest.TestCase):
    def test_on_select_fires_once_per_actual_change(self):
        calls = []
        dt = make_table(on_select=lambda s, a: calls.append(s))
        app = FakeApp()
        dt.on_key("DOWN", app)
        self.assertEqual(calls, [1])
        dt.on_key("UP", app)
        self.assertEqual(calls, [1, 0])
        dt.on_key("UP", app)            # already at top: no change, no fire
        dt.on_key("PGUP", app)
        dt.on_key("HOME", app)
        self.assertEqual(calls, [1, 0])
        dt.on_key("PGDN", app)
        self.assertEqual(calls, [1, 0, 4])      # _vis() == h-4 == 4

    def test_enter_and_space_fire_on_activate(self):
        fired = []
        dt = make_table(on_activate=lambda s, a: fired.append(s))
        app = FakeApp()
        dt.sel = 3
        self.assertTrue(dt.on_key("ENTER", app))
        self.assertTrue(dt.on_key(" ", app))
        self.assertEqual(fired, [3, 3])

    def test_activate_without_callback_or_rows(self):
        app = FakeApp()
        dt = make_table()               # on_activate=None
        self.assertFalse(dt.on_key("ENTER", app))   # falls through, no crash
        fired = []
        empty = DataTable(2, 3, wide_cols(), [], on_activate=lambda s, a: fired.append(s))
        self.assertTrue(empty.on_key("ENTER", app))
        self.assertTrue(empty.on_key(" ", app))
        self.assertEqual(fired, [])

    def test_on_select_fires_on_body_click(self):
        calls = []
        dt = make_table(on_select=lambda s, a: calls.append(s))
        app = FakeApp()
        dt.on_click(app, 1, 4)          # row index top + (4-3) = 1
        self.assertEqual(calls, [1])
        dt.on_click(app, 1, 4)          # same row: no fire
        self.assertEqual(calls, [1])

    def test_divider_click_ignored_when_scrolled(self):
        calls = []
        dt = make_table(on_select=lambda s, a: calls.append(s))
        app = FakeApp()
        dt.sel = dt.top = 10            # scrolled: top > 0
        dt.on_click(app, 5, 2)          # divider row: no select, no fire
        self.assertEqual(dt.sel, 10)
        self.assertEqual(calls, [])


class TestDataTableColumnScroll(unittest.TestCase):
    # 12 cols x 5 wide (+11 separators) = 71 chars > 42 interior at w=44;
    # max useful col_off m solves (12-m)*5 + (11-m) <= 42 -> m == 5.
    def test_left_right_shift_and_clamp(self):
        dt = make_table(w=44, h=8)
        app = FakeApp()
        self.assertEqual(dt.col_off, 0)
        self.assertTrue(dt.on_key("LEFT", app))     # consumed, clamped at 0
        self.assertEqual(dt.col_off, 0)
        for i in range(1, 6):
            self.assertTrue(dt.on_key("RIGHT", app))
            self.assertEqual(dt.col_off, i)
        self.assertTrue(dt.on_key("RIGHT", app))    # clamped at max
        self.assertEqual(dt.col_off, 5)
        for i in range(4, -1, -1):
            self.assertTrue(dt.on_key("LEFT", app))
            self.assertEqual(dt.col_off, i)

    def test_left_right_fall_through_when_columns_fit(self):
        cols = wide_cols(3, 5)          # 3*5 + 2 = 17 <= 42 interior
        dt = DataTable(2, 3, cols, [[r, r, r] for r in range(5)], w=44, h=8)
        app = FakeApp()
        self.assertFalse(dt.on_key("RIGHT", app))
        self.assertFalse(dt.on_key("LEFT", app))
        self.assertEqual(dt.col_off, 0)


class TestDataTableDraw(unittest.TestCase):
    def _assert_no_bleed(self, dt, cols, rows):
        # One implementation only: delegates to the module-level helper (a
        # plain widget draws no shadow, hence pad_w/pad_h default to 0).
        _assert_no_bleed(self, dt, cols, rows, what=f"datatable col_off {dt.col_off}")

    def test_draw_wide_table_all_offsets_no_bleed(self):
        for cols, rows in [(100, 34), (160, 50)]:
            for off in (0, 3, 5):       # start, mid, max
                dt = make_table(w=44, h=8)
                dt.col_off = off
                self._assert_no_bleed(dt, cols, rows)

    def test_clip_indicators(self):
        dt = make_table(w=44, h=8)
        scr = Screen(100, 34)
        dt.draw(scr, PAL, FakeApp(), focused=False)
        hy = dt.y + 1
        self.assertEqual(scr.ch[scr._i(dt.x + dt.w - 1, hy)], "›")  # right clip
        self.assertNotEqual(scr.ch[scr._i(dt.x, hy)], "‹")          # no left clip yet
        dt.col_off = 3
        dt.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(scr.ch[scr._i(dt.x, hy)], "‹")

    def test_draw_empty_rows_no_exception(self):
        dt = DataTable(2, 3, wide_cols(), [], w=44, h=8)
        dt.draw(Screen(100, 34), PAL, FakeApp(), focused=True)

    def test_datatable_fmt_truncates_to_col_width(self):
        cols = [{"title": "X", "w": 4, "fmt": lambda v: f"{v:,}"}]
        rows = [[1234567890]]
        dt = DataTable(2, 3, cols, rows, w=44, h=8)
        self._assert_no_bleed(dt, 100, 34)


class TestDataTableSortAndData(unittest.TestCase):
    def test_header_click_sorts_visible_column_with_offset(self):
        rows = [[r, r, 50 - r] + [r] * 9 for r in range(50)]
        dt = DataTable(2, 3, wide_cols(), rows, w=44, h=8)
        dt.col_off = 2                  # first visible column is abs index 2
        dt.on_click(FakeApp(), 1, 1)    # click header of first visible column
        self.assertEqual(dt.sort_col, 2)
        self.assertEqual(dt.sort_dir, 1)
        self.assertEqual(dt.rows[0][2], 1)          # ascending by column 2
        dt.on_click(FakeApp(), 1, 1)    # second click flips direction
        self.assertEqual(dt.sort_dir, -1)
        self.assertEqual(dt.rows[0][2], 50)

    def test_set_data_resets_state(self):
        dt = make_table(w=44, h=8)
        app = FakeApp()
        dt.on_key("END", app)
        dt.on_key("RIGHT", app)
        dt.sort_by(1)
        dt.draw(Screen(100, 34), PAL, app, focused=False)   # settles top
        self.assertNotEqual((dt.sel, dt.top, dt.col_off, dt.sort_col), (0, 0, 0, -1))
        new_cols = wide_cols(3, 5)
        new_rows = [[r, r, r] for r in range(4)]
        dt.set_data(new_cols, new_rows)
        self.assertIs(dt.cols, new_cols)
        self.assertIs(dt.rows, new_rows)
        self.assertEqual((dt.sel, dt.top, dt.col_off), (0, 0, 0))
        self.assertEqual((dt.sort_col, dt.sort_dir), (-1, 1))


class TestTableFmt(unittest.TestCase):
    def test_table_fmt_renders_formatted_cell(self):
        cols = [{"title": "BYTES", "w": 12, "fmt": lambda v: f"{v:,}"}]
        rows = [[1234567]]
        tbl = Table(2, 3, cols, rows, w=16, h=6)
        scr = Screen(40, 20)
        tbl.draw(scr, PAL, FakeApp(cols=40, rows=20), focused=True)
        yy = tbl.y + 1 + 2          # header row + divider + first data row
        cell = _row_text(scr, tbl.x + 1, yy, cols[0]["w"])
        self.assertIn("1,234,567", cell)
        self.assertNotIn("1234567", cell)   # raw digit run must not appear

    def test_table_without_fmt_unchanged(self):
        cols = [{"title": "N", "w": 6}]
        rows = [[42]]
        tbl = Table(2, 3, cols, rows, w=10, h=6)
        scr = Screen(40, 20)
        tbl.draw(scr, PAL, FakeApp(cols=40, rows=20), focused=True)
        yy = tbl.y + 1 + 2
        cell = _row_text(scr, tbl.x + 1, yy, cols[0]["w"])
        self.assertTrue(cell.startswith("42"))

    def test_table_none_cell_without_fmt_renders_dash(self):
        """A column with neither "fmt" nor "views" must render a None cell
        as "—", not the literal text "None" (regression: Table._col_fmt's
        bare fallback used to be plain str(), and str(None) == "None")."""
        cols = [{"title": "N", "w": 6}]
        rows = [[None]]
        tbl = Table(2, 3, cols, rows, w=10, h=6)
        scr = Screen(40, 20)
        tbl.draw(scr, PAL, FakeApp(cols=40, rows=20), focused=True)
        yy = tbl.y + 1 + 2
        cell = _row_text(scr, tbl.x + 1, yy, cols[0]["w"])
        self.assertTrue(cell.startswith("—"))
        self.assertNotIn("None", cell)

    def test_sort_by_numeric_with_fmt(self):
        cols = [{"title": "N", "w": 5, "fmt": lambda v: f"{v:,}"}]
        rows = [[900], [85]]
        dt = DataTable(2, 3, cols, rows, w=20, h=8)
        dt.sort_by(0)
        self.assertEqual([r[0] for r in dt.rows], [85, 900])   # numeric, not lexical

    def test_sort_by_none_safe(self):
        cols = [{"title": "N", "w": 5}]
        rows = [[10], [None], [5], [None]]
        dt = DataTable(2, 3, cols, rows, w=20, h=8)
        dt.sort_by(0)   # must not raise despite duplicate None values
        vals = [r[0] for r in dt.rows]
        none_idx = [i for i, v in enumerate(vals) if v is None]
        self.assertEqual(len(none_idx), 2)
        # Nones must be grouped contiguously, at one end of the result.
        self.assertEqual(none_idx, list(range(none_idx[0], none_idx[0] + len(none_idx))))
        self.assertTrue(none_idx[0] == 0 or none_idx[-1] == len(vals) - 1)


class TestTableBottomBorder(unittest.TestCase):
    """Regression: overflow data rows used to paint over the widget's own
    bottom frame line (off-by-one in _vis()). h-4 reserves header, divider,
    and the bottom border row so the last visible data row lands just above
    the border, never on it."""

    def _bottom_border_intact(self, w_widget, scr):
        """Bottom frame row must still be border chars, not row text.
        The rightmost column doubles as the scrollbar track (draw_scrollbar
        spans y+2..y+h-1, so the bottom-right cell is legitimately the
        scrollbar's down arrow, not the box corner) — exclude it and check
        the left corner plus the horizontal run instead."""
        by = w_widget.y + w_widget.h - 1
        b = BOX["single"]
        row = _row_text(scr, w_widget.x, by, w_widget.w)
        self.assertEqual(row[0], b["bl"])
        self.assertTrue(all(c == b["h"] for c in row[1:-1]),
                         f"bottom border corrupted: {row!r}")

    def test_vis_is_h_minus_4(self):
        cols = [{"title": "N", "w": 6}]
        rows = [[r] for r in range(50)]
        tbl = Table(2, 3, cols, rows, w=10, h=6)
        self.assertEqual(tbl._vis(), 2)          # h-4
        dt = DataTable(2, 3, cols, rows, w=10, h=6)
        self.assertEqual(dt._vis(), 2)           # inherited, same math

    def test_overflowing_table_preserves_bottom_border(self):
        cols = [{"title": "N", "w": 6}]
        rows = [[r] for r in range(50)]     # far more than _vis()
        tbl = Table(2, 3, cols, rows, w=10, h=6)
        scr = Screen(40, 20)
        tbl.draw(scr, PAL, FakeApp(cols=40, rows=20), focused=True)
        self._bottom_border_intact(tbl, scr)

    def test_overflowing_datatable_preserves_bottom_border(self):
        cols = wide_cols()
        rows = wide_rows(50)
        dt = DataTable(2, 3, cols, rows, w=44, h=8)
        scr = Screen(100, 34)
        dt.draw(scr, PAL, FakeApp(cols=100, rows=34), focused=True)
        self._bottom_border_intact(dt, scr)


class PopupFakeApp(FakeApp):
    """FakeApp variant that records popup_list calls and returns a fixed
    selection (or None to simulate cancel)."""

    def __init__(self, choice=0, **kw):
        super().__init__(**kw)
        self.choice = choice
        self.popup_calls = []

    def popup_list(self, x, y, w, items, sel=0):
        self.popup_calls.append((x, y, w, list(items), sel))
        return self.choice


class TestTableViews(unittest.TestCase):
    def _views_cols(self, w=12):
        return [{"title": "BYTES", "w": w,
                 "views": [("raw", str), ("commas", lambda v: f"{v:,}")]}]

    def test_views_cycle_changes_render(self):
        cols = self._views_cols()
        rows = [[1234567]]
        tbl = Table(2, 3, cols, rows, w=16, h=6)
        tbl.sort_col = 0
        scr = Screen(40, 20)
        app = FakeApp(cols=40, rows=20)
        tbl.draw(scr, PAL, app, focused=True)
        yy = tbl.y + 1 + 2
        cell = _row_text(scr, tbl.x + 1, yy, cols[0]["w"])
        self.assertIn("1234567", cell)
        self.assertNotIn(",", cell)

        self.assertTrue(tbl.on_key("v", app))
        tbl.draw(scr, PAL, app, focused=True)
        cell = _row_text(scr, tbl.x + 1, yy, cols[0]["w"])
        self.assertIn("1,234,567", cell)

    def test_views_header_shows_active_label(self):
        cols = self._views_cols()
        rows = [[1234567]]
        tbl = Table(2, 3, cols, rows, w=16, h=6)
        tbl.sort_col = 0
        scr = Screen(40, 20)
        app = FakeApp(cols=40, rows=20)
        tbl.draw(scr, PAL, app, focused=True)
        header = _row_text(scr, tbl.x + 1, tbl.y + 1, cols[0]["w"])
        self.assertNotIn("·", header)

        tbl.on_key("v", app)
        tbl.draw(scr, PAL, app, focused=True)
        header = _row_text(scr, tbl.x + 1, tbl.y + 1, cols[0]["w"])
        self.assertIn("·commas", header)

    def test_v_opens_popup_when_unsorted(self):
        cols = self._views_cols()
        rows = [[1234567]]
        tbl = Table(2, 3, cols, rows, w=16, h=6)
        self.assertEqual(tbl.sort_col, -1)   # unsorted
        app = PopupFakeApp(choice=0)
        self.assertTrue(tbl.on_key("v", app))
        self.assertEqual(len(app.popup_calls), 1)
        self.assertEqual(tbl.view_idx.get(0, 0), 1)   # advanced via popup pick

    def test_v_ignored_without_views(self):
        cols = [{"title": "N", "w": 6}]
        rows = [[42]]
        tbl = Table(2, 3, cols, rows, w=10, h=6)
        app = FakeApp()
        self.assertFalse(tbl.on_key("v", app))

    def test_sort_still_works_with_views(self):
        cols = self._views_cols() + [{"title": "OTHER", "w": 6}]
        rows = [[300, 1], [100, 2], [200, 3]]
        tbl = Table(2, 3, cols, rows, w=20, h=8)
        app = FakeApp()
        tbl.on_click(app, 1, 1)     # click header of first (views) column
        self.assertEqual(tbl.sort_col, 0)
        self.assertEqual(tbl.sort_dir, 1)
        self.assertEqual([r[0] for r in tbl.rows], [100, 200, 300])
        tbl.on_click(app, 1, 1)    # second click flips direction
        self.assertEqual(tbl.sort_dir, -1)
        self.assertEqual([r[0] for r in tbl.rows], [300, 200, 100])

    def test_set_data_resets_view_idx(self):
        cols = self._views_cols()
        rows = [[1234567]]
        dt = DataTable(2, 3, cols, rows, w=16, h=6)
        dt.sort_col = 0
        dt.cycle_view(0)
        self.assertEqual(dt.view_idx.get(0, 0), 1)
        dt.set_data(wide_cols(3, 5), [[r, r, r] for r in range(4)])
        self.assertEqual(dt.view_idx, {})


class TestListBoxOnSelect(unittest.TestCase):
    def test_fires_on_key_and_click_changes(self):
        calls = []
        lb = ListBox(0, 0, [f"item {i}" for i in range(20)], w=26, h=6,
                     on_select=lambda s, a: calls.append(s))
        app = FakeApp()
        lb.on_key("DOWN", app)
        self.assertEqual(calls, [1])
        lb.on_key("UP", app)
        lb.on_key("UP", app)            # clamped at 0: no second fire
        self.assertEqual(calls, [1, 0])
        lb.on_key("PGDN", app)
        self.assertEqual(calls, [1, 0, 4])
        lb.on_click(app, 1, 2)          # idx = top + 1
        self.assertEqual(calls[-1], lb.sel)
        n = len(calls)
        lb.on_click(app, 1, 1 + lb.sel - lb.top)    # same row: silent
        self.assertEqual(len(calls), n)

    def test_silent_without_kwarg(self):
        lb = ListBox(0, 0, ["a", "b", "c"], w=26, h=6)
        app = FakeApp()
        self.assertTrue(lb.on_key("DOWN", app))     # no crash, behaves as before
        self.assertEqual(lb.sel, 1)
        lb.on_click(app, 1, 3)
        self.assertEqual(lb.sel, 2)


class TestCalendarModel(unittest.TestCase):
    def test_cal_move_day_and_week(self):
        # LEFT/RIGHT ±1 day, crossing a month boundary backward.
        self.assertEqual(cal_move(datetime.date(2026, 3, 1), "LEFT"),
                         datetime.date(2026, 2, 28))
        self.assertEqual(cal_move(datetime.date(2026, 2, 28), "RIGHT"),
                         datetime.date(2026, 3, 1))
        # UP/DOWN ±7 days, crossing a month boundary forward.
        self.assertEqual(cal_move(datetime.date(2026, 2, 28), "DOWN"),
                         datetime.date(2026, 3, 7))
        self.assertEqual(cal_move(datetime.date(2026, 3, 7), "UP"),
                         datetime.date(2026, 2, 28))
        # An unrelated key leaves the date untouched.
        self.assertEqual(cal_move(datetime.date(2026, 3, 7), "F2"),
                         datetime.date(2026, 3, 7))

    def test_cal_move_home(self):
        today = datetime.date(2026, 7, 22)
        self.assertEqual(cal_move(datetime.date(2020, 1, 1), "HOME", today=today), today)
        # HOME with no today falls back to the date itself (stays pure).
        self.assertEqual(cal_move(datetime.date(2020, 1, 1), "HOME"),
                         datetime.date(2020, 1, 1))

    def test_cal_move_month_clamps_day(self):
        # Jan 31 into a shorter month clamps to Feb 28 in a common year.
        self.assertEqual(cal_move(datetime.date(2026, 1, 31), "PGDN"),
                         datetime.date(2026, 2, 28))
        # ... and to Feb 29 in a leap year.
        self.assertEqual(cal_move(datetime.date(2024, 1, 31), "PGDN"),
                         datetime.date(2024, 2, 29))
        # PGUP clamps the same way (Mar 31 back into Feb).
        self.assertEqual(cal_move(datetime.date(2026, 3, 31), "PGUP"),
                         datetime.date(2026, 2, 28))
        # PGUP across a year boundary.
        self.assertEqual(cal_move(datetime.date(2026, 1, 15), "PGUP"),
                         datetime.date(2025, 12, 15))

    def test_cal_grid_shape(self):
        weeks = cal_grid(2026, 7)
        for wk in weeks:
            self.assertEqual(len(wk), 7)
        # July 2026 starts on a Wednesday (Monday-first grid): row0 == [0,0,1,2,3,4,5].
        self.assertEqual(weeks[0], [0, 0, 1, 2, 3, 4, 5])
        # Every day 1..31 appears exactly once across the flattened grid.
        flat = [d for wk in weeks for d in wk if d]
        self.assertEqual(sorted(flat), list(range(1, 32)))
        self.assertEqual(len(flat), len(set(flat)))


class CalPopupFakeApp(FakeApp):
    """FakeApp whose popup_calendar is a stub: it records the call and returns
    a fixed date (or None to simulate cancel) — the real overlay read_key loop
    is never entered."""

    def __init__(self, result=None, **kw):
        super().__init__(**kw)
        self.result = result
        self.calls = []

    def popup_calendar(self, x, y, date):
        self.calls.append((x, y, date))
        return self.result


def _assert_no_bleed(test, obj, cols, rows, pad_w=0, pad_h=0, what="widget"):
    """Draw `obj` onto a screen pre-filled with '#' and assert no cell outside
    its box (grown by pad_w/pad_h — overlays also paint a drop shadow one row
    below and two columns right) was touched. Returns the screen so callers can
    inspect what WAS drawn inside the box."""
    scr = Screen(cols, rows)
    for i in range(len(scr.ch)):
        scr.ch[i] = "#"
    obj.draw(scr, PAL, FakeApp(cols=cols, rows=rows), focused=True)
    for y in range(rows):
        for x in range(cols):
            inside = (obj.x <= x < obj.x + obj.w + pad_w and
                      obj.y <= y < obj.y + obj.h + pad_h)
            if not inside:
                test.assertEqual(scr.ch[scr._i(x, y)], "#",
                                 f"{what} bled outside box at ({x},{y})")
    return scr


class TestDatePicker(unittest.TestCase):
    def _assert_no_bleed(self, dp, cols, rows):
        _assert_no_bleed(self, dp, cols, rows, what="datepicker")

    def test_datepicker_value_formats(self):
        d = datetime.date(2026, 7, 22)
        self.assertEqual(DatePicker(2, 3, date=d, out_fmt="%Y-%m-%d").value, "2026-07-22")
        self.assertEqual(DatePicker(2, 3, date=d, out_fmt="%m/%d/%Y").value, "07/22/2026")
        ep = DatePicker(2, 3, date=d, out_fmt="epoch")
        # epoch value is the int local-midnight epoch, matching epoch(False).
        expected = int(time.mktime(time.struct_time((2026, 7, 22, 0, 0, 0, 0, 0, -1))))
        self.assertEqual(ep.value, expected)
        self.assertEqual(ep.value, ep.epoch(False))
        self.assertIsInstance(ep.value, int)

    def test_datepicker_value_empty_when_no_date(self):
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "epoch"):
            self.assertEqual(DatePicker(2, 3, out_fmt=fmt).value, "")
        self.assertIsNone(DatePicker(2, 3, out_fmt="epoch").epoch())

    def test_datepicker_epoch_end_of_day(self):
        dp = DatePicker(2, 3, date=datetime.date(2026, 7, 22))
        self.assertEqual(dp.epoch(end_of_day=True), dp.epoch(end_of_day=False) + 86399)

    def test_datepicker_draw_no_bleed(self):
        # Both a set date and the placeholder (no date) path.
        self._assert_no_bleed(DatePicker(2, 3, date=datetime.date(2026, 12, 31)), 40, 20)
        self._assert_no_bleed(DatePicker(2, 3), 40, 20)
        # Narrow field: value must be truncated, still no bleed.
        self._assert_no_bleed(DatePicker(2, 3, w=8, date=datetime.date(2026, 12, 31)), 40, 20)

    def test_datepicker_open_uses_popup_calendar(self):
        fired = []
        dp = DatePicker(5, 6, on_change=lambda a: fired.append(True))
        app = CalPopupFakeApp(result=datetime.date(2026, 7, 1))
        self.assertTrue(dp.on_key("F4", app))
        self.assertEqual(len(app.calls), 1)
        # Anchored just below the field.
        self.assertEqual(app.calls[0][0], dp.x)
        self.assertEqual(app.calls[0][1], dp.y + 1)
        self.assertEqual(dp.date, datetime.date(2026, 7, 1))
        self.assertEqual(dp.value, "2026-07-01")
        self.assertEqual(fired, [True])

    def test_datepicker_open_cancel_keeps_date(self):
        dp = DatePicker(5, 6, date=datetime.date(2026, 1, 2))
        app = CalPopupFakeApp(result=None)   # cancel
        self.assertTrue(dp.on_key("ALT_DOWN", app))
        self.assertEqual(len(app.calls), 1)
        self.assertEqual(dp.date, datetime.date(2026, 1, 2))   # unchanged

    def test_datepicker_open_guarded_without_popup(self):
        # A plain FakeApp has no popup_calendar; opening must be a safe no-op.
        dp = DatePicker(5, 6)
        self.assertTrue(dp.on_key("F4", FakeApp()))
        self.assertIsNone(dp.date)


class _OverlayShim:
    """Adapts a popup's overlay draw callable to the widget shape
    _assert_no_bleed expects (x/y/w/h + draw(scr, palette, app, focused))."""

    def __init__(self, fn, x, y, w, h):
        self.fn, self.x, self.y, self.w, self.h = fn, x, y, w, h

    def draw(self, scr, t, app, focused):
        self.fn(scr)


def _run_popup_list(app, x, y, w, items, sel=0, keys=("ENTER",)):
    """Drive the REAL App.popup_list headlessly and return
    (result, overlay_draw_callable).

    The nested modal loop is normally why popup_list is untestable (see
    CalPopupFakeApp above): it blocks on the terminal. Here keyboard.pump_input
    is swapped for a canned-key feeder (one key per batch) and App.repaint for
    a recorder, so no code path touches stdout, termios or RawMode — the loop
    runs exactly one iteration and returns. The captured overlay callable is
    then drawn onto a scratch Screen by the caller, which is where geometry is
    asserted.
    """
    captured = []
    orig_repaint, orig_pump = app.repaint, keyboard.pump_input
    pending = list(keys)
    app.repaint = lambda: captured.append(app.overlay)
    # Run out of canned keys -> cancel, instead of a bare IndexError from an
    # empty pop(0) that says nothing about which loop over-read.
    keyboard.pump_input = lambda *a, **k: [pending.pop(0) if pending else "ESCAPE"]
    try:
        res = app.popup_list(x, y, w, items, sel)
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    assert captured, "popup_list never called repaint — check the loop didn't exit early"
    return res, captured[0]


class TestPopupListWidth(unittest.TestCase):
    """Real App.popup_list: auto-size, screen clamp, item truncation."""

    COLS, ROWS = 100, 34
    LONG = "sp-idx01.usecase.local  (10.20.30.41)  indexer/searchhead/deployer"

    def _app(self):
        return App(cols=self.COLS, rows=self.ROWS)     # never .run()

    def _rows_of(self, items):
        return min(len(items), 8) + 2

    def test_autosize_fits_long_item_without_bleeding(self):
        items = [self.LONG, "short"]
        app = self._app()
        res, draw = _run_popup_list(app, 4, 4, None, items, sel=1)
        self.assertEqual(res, 1)                       # ENTER returns the sel
        exp_w = max(14, max(len(i) for i in items) + 4)
        h = self._rows_of(items)
        scr = _assert_no_bleed(self, _OverlayShim(draw, 4, 4, exp_w, h),
                               self.COLS, self.ROWS, pad_w=2, pad_h=1,
                               what="popup_list")
        # Box drawn at the auto-computed width, whole label visible inside it.
        self.assertEqual(scr.ch[scr._i(4, 4)], "┌")
        self.assertEqual(scr.ch[scr._i(4 + exp_w - 1, 4)], "┐")
        self.assertIn(self.LONG, _row_text(scr, 5, 5, exp_w - 2))

    def test_explicit_width_truncates_and_keeps_border(self):
        items = [self.LONG, "short"]
        w = 20
        app = self._app()
        res, draw = _run_popup_list(app, 4, 4, w, items)
        self.assertEqual(res, 0)
        h = self._rows_of(items)
        scr = _assert_no_bleed(self, _OverlayShim(draw, 4, 4, w, h),
                               self.COLS, self.ROWS, pad_w=2, pad_h=1,
                               what="popup_list")
        # Truncated to the interior, with the cut marked (finding: silent clip).
        self.assertEqual(_row_text(scr, 5, 5, w - 2),
                         (" " + self.LONG)[:w - 3] + "…")
        # The right border glyph survived the over-long item.
        self.assertEqual(scr.ch[scr._i(4 + w - 1, 5)], "│")
        self.assertEqual(scr.ch[scr._i(4 + w - 1, 4)], "┐")

    def test_autosize_wider_than_screen_is_clamped_and_shifted(self):
        items = ["X" * 300]
        app = self._app()
        res, draw = _run_popup_list(app, 30, 4, None, items)
        self.assertEqual(res, 0)
        exp_w = self.COLS - 2                          # clamped
        exp_x = max(0, self.COLS - exp_w)              # shifted left
        self.assertEqual(exp_x, 2)
        h = self._rows_of(items)
        scr = _assert_no_bleed(self, _OverlayShim(draw, exp_x, 4, exp_w, h),
                               self.COLS, self.ROWS, pad_w=2, pad_h=1,
                               what="popup_list")
        self.assertEqual(scr.ch[scr._i(exp_x, 4)], "┌")
        self.assertEqual(scr.ch[scr._i(exp_x + exp_w - 1, 4)], "┐")
        self.assertEqual(_row_text(scr, exp_x + 1, 5, exp_w - 2),
                         (" " + items[0])[:exp_w - 3] + "…")

    def test_narrow_explicit_width_does_not_clip_fitting_items(self):
        # The Select.open / Table view-picker path: options already fit, so the
        # truncation must not eat anything.
        items = ["raw", "commas"]
        w = 14
        app = self._app()
        res, draw = _run_popup_list(app, 2, 3, w, items)
        self.assertEqual(res, 0)
        h = self._rows_of(items)
        scr = _assert_no_bleed(self, _OverlayShim(draw, 2, 3, w, h),
                               self.COLS, self.ROWS, pad_w=2, pad_h=1,
                               what="popup_list")
        for r, item in enumerate(items):
            row = _row_text(scr, 3, 4 + r, w - 2)
            self.assertEqual(row.rstrip(), " " + item)
            self.assertNotIn("…", row)      # nothing was cut -> no marker
        self.assertEqual(scr.ch[scr._i(2 + w - 1, 4)], "│")

    # ---- regression: geometry is per-repaint, not per-open ------------------
    def test_resize_between_repaints_reclamps_geometry(self):
        """The popup is opened on a 100x34 terminal and then the terminal
        shrinks. App.repaint follows the resize but on_resize is suppressed
        while an overlay is up, so a box whose x/y/w/h were frozen at open time
        re-bleeds over a page that was never re-laid-out. Drawing the SAME
        captured overlay against two screen sizes proves it re-clamps."""
        items = [self.LONG, "short"]
        app = self._app()
        res, draw = _run_popup_list(app, 4, 4, None, items)
        self.assertEqual(res, 0)
        h = self._rows_of(items)
        big_w = max(14, max(len(i) for i in items) + 4)

        # 100 wide: fits at x=4, untouched.
        scr = _assert_no_bleed(self, _OverlayShim(draw, 4, 4, big_w, h),
                               100, 34, pad_w=2, pad_h=1, what="popup_list@100")
        self.assertEqual(scr.ch[scr._i(4, 4)], "┌")
        self.assertEqual(scr.ch[scr._i(4 + big_w - 1, 4)], "┐")

        # 50 wide: same overlay must shrink to cols-2 and shift left.
        exp_w, exp_x = 48, 2
        scr = _assert_no_bleed(self, _OverlayShim(draw, exp_x, 4, exp_w, h),
                               50, 20, pad_w=2, pad_h=1, what="popup_list@50")
        self.assertEqual(scr.ch[scr._i(exp_x, 4)], "┌")
        self.assertEqual(scr.ch[scr._i(exp_x + exp_w - 1, 4)], "┐")
        # ...and the item text re-truncates to the NEW interior.
        self.assertEqual(_row_text(scr, exp_x + 1, 5, exp_w - 2),
                         (" " + self.LONG)[:exp_w - 3] + "…")

        # Short terminal: the same overlay must ride up instead of painting
        # over the status row / off the bottom.
        scr = _assert_no_bleed(self, _OverlayShim(draw, exp_x, 2, exp_w, h),
                               50, 6, pad_w=2, pad_h=1, what="popup_list@50x6")
        self.assertEqual(scr.ch[scr._i(exp_x, 2)], "┌")

    def test_truncated_item_is_marked_with_ellipsis(self):
        """Explicit-width callers (Select.open, the 30-wide Table view picker)
        used to lose a label's tail with no indication at all."""
        w = 30
        fits = "Config set: last 30 days"      # 24 <= 28 interior
        exact = "x" * (w - 3)                  # " " + item == interior exactly
        cut = "Config set: everything since forever"
        app = self._app()
        res, draw = _run_popup_list(app, 4, 4, w, [fits, exact, cut])
        self.assertEqual(res, 0)
        scr = _assert_no_bleed(self, _OverlayShim(draw, 4, 4, w, self._rows_of([1, 2, 3])),
                               self.COLS, self.ROWS, pad_w=2, pad_h=1,
                               what="popup_list")
        r0 = _row_text(scr, 5, 5, w - 2)
        r1 = _row_text(scr, 5, 6, w - 2)
        r2 = _row_text(scr, 5, 7, w - 2)
        self.assertNotIn("…", r0)
        self.assertEqual(r0.rstrip(), " " + fits)
        self.assertNotIn("…", r1)              # exact fit: NOT marked
        self.assertEqual(r1, " " + exact)
        self.assertTrue(r2.endswith("…"), r2)
        self.assertEqual(r2, (" " + cut)[:w - 3] + "…")

    def test_explicit_width_that_already_fits_is_not_shrunk(self):
        """cols-2 is a clamp, not a cap: w=19 at x=0 on a 20-col screen fits,
        so it must survive verbatim (docstring's 'honoured' promise)."""
        app = App(cols=20, rows=20)
        w = 19
        res, draw = _run_popup_list(app, 0, 4, w, ["abc", "def"])
        self.assertEqual(res, 0)
        scr = _assert_no_bleed(self, _OverlayShim(draw, 0, 4, w, self._rows_of(["a", "b"])),
                               20, 20, pad_w=2, pad_h=1, what="popup_list")
        self.assertEqual(scr.ch[scr._i(0, 4)], "┌")
        self.assertEqual(scr.ch[scr._i(w - 1, 4)], "┐")     # still 19 wide

    def test_tiny_screen_does_not_produce_a_negative_slice(self):
        """cols=2 made w go to 0 and turned [:w-2] into a negative-index slice
        that silently dropped characters. Width floors at 2 (both borders)."""
        app = App(cols=2, rows=12)
        res, draw = _run_popup_list(app, 0, 3, None, ["hello", "world"])
        self.assertEqual(res, 0)
        scr = Screen(2, 12)
        for i in range(len(scr.ch)):
            scr.ch[i] = "#"
        draw(scr)                                            # must not raise
        self.assertEqual(_row_text(scr, 0, 3, 2), "┌┐")      # width == 2
        self.assertEqual(_row_text(scr, 0, 4, 2), "││")      # no clipped text


if __name__ == "__main__":
    unittest.main()


class TestScrollbarNeverLeavesTheTrack(unittest.TestCase):
    def _paint(self, total, visible, top, h=8):
        from console_ui.widgets import draw_scrollbar
        scr = Screen(20, 40)
        draw_scrollbar(scr, 5, 10, h, total, visible, top, focused=True)
        touched = [(x, y) for y in range(40) for x in range(20)
                   if scr.ch[scr._i(x, y)] != " "]
        return scr, touched

    def test_extreme_top_values_stay_inside_the_span(self):
        for top in (-5, 0, 3, 50, 89, 90, 1000):
            with self.subTest(top=top):
                scr, touched = self._paint(100, 10, top)
                self.assertTrue(touched)
                for x, y in touched:
                    self.assertEqual(x, 5)
                    self.assertTrue(10 <= y <= 17, (top, y))
                self.assertEqual(scr.ch[scr._i(5, 10)], "▲")
                self.assertEqual(scr.ch[scr._i(5, 17)], "▼")
                thumb = [y for y in range(11, 17) if scr.ch[scr._i(5, y)] == "█"]
                self.assertTrue(thumb, top)
                self.assertEqual(thumb, list(range(thumb[0], thumb[0] + len(thumb))))

    def test_tiny_track_and_short_model(self):
        _, touched = self._paint(100, 10, 5, h=2)      # no track rows at all
        self.assertEqual(sorted(touched), [(5, 10), (5, 11)])
        scr, _ = self._paint(3, 10, 0)                  # everything visible
        self.assertEqual(scr.ch[scr._i(5, 11)], "▓")


class TestEmptyOptionLists(unittest.TestCase):
    def test_radiogroup_with_no_options(self):
        from console_ui.widgets import RadioGroup
        rg = RadioGroup(0, 0, [])
        self.assertEqual((rg.w, rg.h, rg.sel), (4, 0, 0))
        scr = Screen(20, 5)
        rg.draw(scr, PAL, FakeApp(), True)
        self.assertEqual("".join(scr.ch), " " * 100)
        for key in ("DOWN", "UP", "LEFT", "RIGHT"):
            self.assertTrue(rg.on_key(key, FakeApp()))
        self.assertEqual(rg.sel, 0)
        rg.on_click(FakeApp(), 1, 0)
        self.assertEqual(rg.sel, 0)
        rg.options = ["a", "b"]
        rg.on_key("DOWN", FakeApp())
        self.assertEqual(rg.sel, 1)

    def test_select_with_no_options_and_runtime_replacement(self):
        from console_ui.widgets import Select
        opened = []

        class App(FakeApp):
            def popup_list(self, x, y, w, items, sel):
                opened.append((list(items), sel))
                return None
        app = App()
        se = Select(0, 0, [], w=12)
        scr = Screen(20, 3)
        se.draw(scr, PAL, app, True)
        self.assertEqual(_row_text(scr, 0, 0, 12), "▏         ▾ ")
        se.on_key("ENTER", app)
        se.on_click(app, 1, 0)
        self.assertEqual(opened, [])          # nothing to choose from
        se.options = ["only"]
        se.sel = 5                            # stale index from a longer list
        se.draw(scr, PAL, app, True)
        self.assertIn("only", _row_text(scr, 0, 0, 12))
        se.on_key("ENTER", app)
        self.assertEqual(opened, [(["only"], 0)])
