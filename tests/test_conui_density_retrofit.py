"""
Headless tests for the C2 density retrofit of the existing widget set:

  - Table/DataTable ``header="border"`` (titles on the top frame line, data on
    the next row) and ``footer=``; ``separators=False``.
  - ``frame="box" | "rule" | "none"`` honoured by the boxed widgets, with the
    scrollbar staying inside the widget's own last column in every mode.
  - ``FieldRow`` h=1 + ✗ marker + status-bar/tooltip error surfacing.
  - ``App.chrome = "two-row" | "one-row" | "none"`` and ``App.show_size``.
  - ``Button(style=)``, ``ProgressBar(label=, style=)``, ``TextInput(label=)``.

Every option above defaults to today's rendering; the cases that pin the
defaults down live beside the opt-in ones. Same Windows strategy as the other
conui tests: stub termios/tty before importing console_ui, drive widgets
directly, never call app.run() / RawMode.
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui.forms import FieldRow, HelpPane, StatusLog
from console_ui.screen import BOLD, BOX, REVERSE, Screen
from console_ui.themes import THEMES
from console_ui.widgets import (
    Button, DataTable, ListBox, Panel, ProgressBar, Table, TextInput)
from console_ui.widgets_ext import TextView

PAL = THEMES["syard"]
BORDER_GLYPHS = set("".join(BOX["single"].values())) | set("▲▼░▓█")
FRAME_GLYPHS = set("".join(BOX["single"].values()))


def _row_text(scr, x, y, w):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(w))


class FakeApp:
    def __init__(self, cols=100, rows=34):
        self.cols, self.rows = cols, rows
        self.widgets, self.focus_list, self.focus_idx = [], [], 0
        self.zebra = True

    def add(self, w):
        self.widgets.append(w)
        if w.focusable and not w.disabled:
            self.focus_list.append(w)
        return w

    def focused(self):
        return self.focus_list[self.focus_idx] if self.focus_list else None


def simple_cols():
    return [{"title": "NODE", "w": 8}, {"title": "ROLE", "w": 6},
            {"title": "CPU", "w": 5}]


def simple_rows(n=12):
    return [["n%d" % r, "idx", r] for r in range(n)]


# ---------------------------------------------------------------------------
# 1. Table / DataTable header="border" + footer
# ---------------------------------------------------------------------------
class TestHeaderOnBorder(unittest.TestCase):
    def test_default_header_is_row_and_unchanged(self):
        t = Table(2, 3, simple_cols(), simple_rows(), w=30, h=8)
        self.assertEqual(t.header, "row")
        self.assertEqual(t._vis(), 4)                 # h - 4, as before
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(scr.ch[scr._i(2, 3)], BOX["single"]["tl"])
        self.assertEqual(_row_text(scr, 3, 4, 4), "NODE")   # title row at y+1

    def test_titles_drawn_on_top_border_row(self):
        t = DataTable(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                      header="border")
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        top = _row_text(scr, 2, 3, 30)
        self.assertTrue(top.startswith("┌ NODE"), top)
        self.assertIn("ROLE", top)
        self.assertIn("┬", top)                        # column junction
        self.assertEqual(scr.ch[scr._i(2, 3)], BOX["single"]["tl"])

    def test_data_starts_on_the_row_after_the_border(self):
        t = DataTable(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                      header="border")
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 3, 4, 2), "n0")       # y + 1
        self.assertEqual(_row_text(scr, 3, 5, 2), "n1")

    def test_border_header_saves_two_rows(self):
        rows = simple_rows(40)
        a = DataTable(2, 3, simple_cols(), rows, w=30, h=8)
        b = DataTable(2, 3, simple_cols(), rows, w=30, h=8, header="border")
        self.assertEqual(b._vis(), a._vis() + 2)

    def test_sort_marker_inline_on_border_title(self):
        t = DataTable(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                      header="border")
        t.sort_by(0)
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("NODE ▲", _row_text(scr, 2, 3, 30))
        t.sort_by(0)                                   # flip direction
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("NODE ▼", _row_text(scr, 2, 3, 30))

    def test_header_click_sorts_from_the_border_row(self):
        t = DataTable(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                      header="border")
        t.on_click(FakeApp(), 10, 0)                   # local row 0 = frame line
        self.assertEqual(t.sort_col, 1)
        t.on_click(FakeApp(), 2, 1)                    # first data row
        self.assertEqual(t.sel, 0)

    def test_footer_text_on_bottom_border(self):
        t = DataTable(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                      header="border", footer="12 rows")
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        bottom = _row_text(scr, 2, 3 + 8 - 1, 30)
        self.assertIn("12 rows", bottom)
        self.assertEqual(bottom[0], BOX["single"]["bl"])

    def test_footer_callable(self):
        t = Table(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                  footer=lambda tbl: "%d rows" % len(tbl.rows))
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("12 rows", _row_text(scr, 2, 10, 30))

    def test_no_footer_by_default(self):
        t = Table(2, 3, simple_cols(), simple_rows(), w=30, h=8)
        self.assertIsNone(t.footer)
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        bottom = _row_text(scr, 2, 10, 29)             # skip scrollbar column
        self.assertEqual(bottom, BOX["single"]["bl"] + BOX["single"]["h"] * 28)


class TestSeparators(unittest.TestCase):
    def test_default_draws_pipes(self):
        t = Table(2, 3, simple_cols(), simple_rows(), w=30, h=8)
        self.assertTrue(t.separators)
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 4)], "│")   # header boundary
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 5)], "┼")   # divider junction
        # row 6 is the selected row (no separators by design); row 7 is plain
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 7)], "│")   # data boundary

    def test_separators_false_leaves_blanks(self):
        t = Table(2, 3, simple_cols(), simple_rows(), w=30, h=8,
                  separators=False)
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 4)], " ")
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 5)], "─")   # plain divider
        self.assertEqual(scr.ch[scr._i(2 + 1 + 8, 7)], " ")
        # columns keep their positions, so the cells themselves are unmoved
        self.assertEqual(_row_text(scr, 3, 4, 4), "NODE")
        self.assertEqual(_row_text(scr, 3, 7, 2), "n1")

    def test_separators_false_keeps_right_alignment(self):
        cols = [{"title": "A", "w": 6}, {"title": "N", "w": 6, "align": "right"}]
        t = Table(2, 3, cols, [["x", 42]], w=20, h=6, separators=False)
        scr = Screen(40, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 3 + 7, 6, 6), "    42")


# ---------------------------------------------------------------------------
# 2. frame modes
# ---------------------------------------------------------------------------
class TestFrameModes(unittest.TestCase):
    def _rect_glyphs(self, scr, w):
        return {scr.ch[scr._i(w.x + i, w.y + j)]
                for j in range(w.h) for i in range(w.w)}

    def test_default_frame_is_box(self):
        lb = ListBox(2, 2, ["a", "b"], w=20, h=6)
        self.assertEqual(lb.frame, "box")
        scr = Screen(40, 20)
        lb.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(scr.ch[scr._i(2, 2)], BOX["single"]["tl"])
        self.assertEqual(scr.ch[scr._i(2, 2 + 5)], BOX["single"]["bl"])

    def test_rule_frame_has_content_at_y_plus_1_and_no_bottom_border(self):
        lb = ListBox(2, 2, ["alpha", "beta", "gamma", "delta", "eps"],
                     w=20, h=6)
        lb.frame = "rule"
        scr = Screen(40, 20)
        lb.draw(scr, PAL, FakeApp(), focused=False)
        # rule row on top
        self.assertEqual(scr.ch[scr._i(2, 2)], BOX["single"]["h"])
        # real content immediately below it
        self.assertIn("alpha", _row_text(scr, 2, 3, 18))
        # last row is content, not frame: no box glyph anywhere but the
        # scrollbar column
        last = _row_text(scr, 2, 2 + 6 - 1, 20 - 1)
        self.assertNotIn(BOX["single"]["bl"], last)
        self.assertNotIn(BOX["single"]["v"], last)
        self.assertIn("eps", last)

    def test_rule_frame_gains_a_content_row(self):
        items = ["i%d" % i for i in range(20)]
        box = ListBox(2, 2, items, w=20, h=6)
        rule = ListBox(2, 2, items, w=20, h=6)
        rule.frame = "rule"
        none = ListBox(2, 2, items, w=20, h=6)
        none.frame = "none"
        self.assertEqual((box._vis(), rule._vis(), none._vis()), (4, 5, 6))

    def test_none_frame_fills_the_rect_with_no_border_glyphs(self):
        items = ["item%d" % i for i in range(20)]
        lb = ListBox(2, 2, items, w=20, h=6)
        lb.frame = "none"
        scr = Screen(40, 20)
        lb.draw(scr, PAL, FakeApp(), focused=False)
        for j in range(6):
            # content starts in the widget's own first column and first row
            self.assertIn("item%d" % j, _row_text(scr, 2, 2 + j, 19))
        # nothing but content in the rect, scrollbar column excepted
        for j in range(6):
            for i in range(19):
                self.assertNotIn(scr.ch[scr._i(2 + i, 2 + j)], FRAME_GLYPHS)

    def test_scrollbar_stays_in_the_last_column_in_every_mode(self):
        items = ["i%d" % i for i in range(50)]
        for mode in ("box", "rule", "none"):
            lb = ListBox(2, 2, items, w=20, h=6)
            lb.frame = mode
            scr = Screen(40, 20)
            for i in range(len(scr.ch)):
                scr.ch[i] = "#"
            lb.draw(scr, PAL, FakeApp(), focused=True)
            col = [scr.ch[scr._i(2 + 20 - 1, 2 + j)] for j in range(6)]
            self.assertIn("▲", col, mode)
            self.assertIn("▼", col, mode)
            # never outside the widget's rect
            for y in range(20):
                for x in range(40):
                    inside = (2 <= x < 22) and (2 <= y < 8)
                    if not inside:
                        self.assertEqual(scr.ch[scr._i(x, y)], "#",
                                         f"{mode} bled at {x},{y}")

    def test_textview_frame_modes(self):
        lines = ["line %d" % i for i in range(20)]
        tv = TextView(2, 2, 20, 6, lines, title="Log")
        self.assertEqual(tv._vis(), 4)
        tv.frame = "rule"
        self.assertEqual(tv._vis(), 5)
        scr = Screen(40, 20)
        tv.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("Log", _row_text(scr, 2, 2, 20))       # title on the rule
        self.assertIn("line 0", _row_text(scr, 2, 3, 19))
        tv.frame = "none"
        self.assertEqual(tv._vis(), 6)
        scr = Screen(40, 20)
        tv.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("line 0", _row_text(scr, 2, 2, 19))

    def test_statuslog_frame_modes(self):
        log = StatusLog(2, 2, 20, 6, title="Activity")
        for i in range(10):
            log.append("info", "msg %d" % i)
        self.assertEqual(log._vis(), 4)
        log.frame = "rule"
        self.assertEqual(log._vis(), 5)
        scr = Screen(40, 20)
        log.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("Activity", _row_text(scr, 2, 2, 20))
        self.assertNotEqual(_row_text(scr, 2, 3, 20).strip(), "")
        log.frame = "none"
        scr = Screen(40, 20)
        log.draw(scr, PAL, FakeApp(), focused=False)
        for j in range(6):
            for i in range(20):
                self.assertNotIn(scr.ch[scr._i(2 + i, 2 + j)], FRAME_GLYPHS)

    def test_helppane_frame_modes(self):
        pane = HelpPane(2, 2, 20, 6, lambda foc: ["help a", "help b"],
                        title="Help")
        pane.frame = "rule"
        scr = Screen(40, 20)
        pane.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("Help", _row_text(scr, 2, 2, 20))
        self.assertIn("help a", _row_text(scr, 2, 3, 20))
        pane.frame = "none"
        scr = Screen(40, 20)
        pane.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("help a", _row_text(scr, 2, 2, 20))
        for j in range(6):
            for i in range(20):
                self.assertNotIn(scr.ch[scr._i(2 + i, 2 + j)], FRAME_GLYPHS)

    def test_table_frame_modes(self):
        t = Table(2, 2, simple_cols(), simple_rows(20), w=30, h=8,
                  separators=False)
        self.assertEqual(t._vis(), 4)
        t.frame = "rule"
        self.assertEqual(t._vis(), 5)                 # bottom border returned
        t.frame = "none"
        self.assertEqual(t._vis(), 6)                 # top line too
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 2, 2, 4), "NODE")     # header on row 0

    def test_table_rule_frame_with_border_header(self):
        """frame="rule" + header="border": the titles ride the rule, the first
        one flush with its own data column (no left border to clear)."""
        t = Table(2, 2, simple_cols(), simple_rows(20), w=30, h=8,
                  header="border")
        t.frame = "rule"
        self.assertEqual(t._vis(), 7)          # only the rule row costs
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        rule = _row_text(scr, 2, 2, 29)
        self.assertTrue(rule.startswith("NODE "), rule)
        self.assertIn("┬", rule)
        self.assertIn(BOX["single"]["h"], rule)
        self.assertEqual(_row_text(scr, 2, 3, 2), "n0")     # data right below
        # no bottom border: the last row is data
        self.assertEqual(_row_text(scr, 2, 2 + 8 - 1, 2), "n6")

    def test_table_frame_none_header_border_has_no_frame_glyphs(self):
        t = Table(2, 2, simple_cols(), simple_rows(20), w=30, h=8,
                  header="border", separators=False)
        t.frame = "none"
        self.assertEqual(t._vis(), 7)                 # only the title row costs
        scr = Screen(60, 20)
        t.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 2, 2, 4), "NODE")     # titles on row 0
        self.assertEqual(_row_text(scr, 2, 3, 2), "n0")       # data from row 1
        for j in range(8):
            for i in range(29):
                self.assertNotIn(scr.ch[scr._i(2 + i, 2 + j)], FRAME_GLYPHS)

    def test_panel_frame_modes(self):
        p = Panel(2, 2, 20, 6, "Cluster")
        p.frame = "rule"
        scr = Screen(40, 20)
        p.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("Cluster", _row_text(scr, 2, 2, 20))
        self.assertEqual(_row_text(scr, 2, 3, 20).strip(), "")   # nothing below
        p.frame = "none"
        scr = Screen(40, 20)
        p.draw(scr, PAL, FakeApp(), focused=False)
        for j in range(6):
            for i in range(20):
                self.assertEqual(scr.ch[scr._i(2 + i, 2 + j)], " ")

    def test_listbox_click_maps_rows_per_frame_mode(self):
        items = ["a", "b", "c", "d", "e"]
        box = ListBox(2, 2, items, w=20, h=6)
        box.on_click(FakeApp(), 3, 1)
        self.assertEqual(box.sel, 0)
        none = ListBox(2, 2, items, w=20, h=6)
        none.frame = "none"
        none.on_click(FakeApp(), 3, 1)
        self.assertEqual(none.sel, 1)


# ---------------------------------------------------------------------------
# 3. FieldRow h = 1
# ---------------------------------------------------------------------------
class TestFieldRowDensity(unittest.TestCase):
    def test_height_is_one(self):
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "8089")
        self.assertEqual(row.h, 1)

    def test_error_marker_at_controls_right_edge(self):
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "abc")
        row.set_error("must be an integer")
        scr = Screen(80, 20)
        row.draw(scr, PAL, FakeApp(), focused=True)
        edge = row.control.x + row.control.w - 1
        self.assertEqual(scr.ch[scr._i(edge, 3)], "✗")
        # and nothing at all on the row below
        self.assertEqual(_row_text(scr, 2, 4, 60).strip(), "")

    def test_error_reaches_the_status_bar_while_focused(self):
        app = App(cols=120, rows=24)
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "abc")
        app.add(row)
        row.set_error("must be an integer")
        scr = Screen(120, 24)
        app._draw_status(scr)
        self.assertIn("✗ must be an integer", _row_text(scr, 0, 23, 120))
        # and it goes away again when the row validates
        row.clear_error()
        scr = Screen(120, 24)
        app._draw_status(scr)
        self.assertNotIn("must be an integer", _row_text(scr, 0, 23, 120))

    def test_error_stored_and_restored_on_tooltip(self):
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "abc")
        row.tooltip = "the management port"
        row.set_error("must be an integer")
        self.assertEqual(row.tooltip, "must be an integer")
        row.clear_error()
        self.assertEqual(row.tooltip, "the management port")
        self.assertIsNone(row.status_hint)

    def test_tooltip_restores_to_none(self):
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "abc")
        row.set_error("bad")
        row.set_error("still bad")
        self.assertEqual(row.tooltip, "still bad")
        row.clear_error()
        self.assertIsNone(row.tooltip)


# ---------------------------------------------------------------------------
# 4. App.chrome / App.show_size
# ---------------------------------------------------------------------------
class TestChrome(unittest.TestCase):
    def _app(self, chrome="two-row", **kw):
        app = App(cols=80, rows=24, **kw)
        app.chrome = chrome
        app.menubar = [("&File", [{"label": "E&xit"}]),
                       ("&Theme", [{"label": "&Dark"}])]
        return app

    def test_default_chrome_is_two_row(self):
        self.assertEqual(App.chrome, "two-row")
        self.assertTrue(App.show_size)

    def test_two_row_unchanged(self):
        app = self._app()
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        app._draw_status(scr)
        self.assertIn("File", _row_text(scr, 0, 0, 40))
        self.assertIn("80×24", _row_text(scr, 0, 0, 80))
        self.assertIn("Ctrl+Q:quit", _row_text(scr, 0, 23, 80))

    def test_two_row_show_size_false_hides_indicator(self):
        app = self._app()
        app.show_size = False
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        self.assertNotIn("80×24", _row_text(scr, 0, 0, 80))
        self.assertIn("File", _row_text(scr, 0, 0, 40))

    def test_one_row_puts_menu_and_keys_on_row_zero(self):
        app = self._app("one-row")
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        app._draw_status(scr)
        row0 = _row_text(scr, 0, 0, 80)
        self.assertIn("File", row0)
        self.assertIn("Theme", row0)
        for token in App.ONE_ROW_KEYS.split():
            self.assertIn(token, row0)

    def test_one_row_leaves_the_last_row_to_widgets(self):
        app = self._app("one-row")
        scr = Screen(80, 24)
        for i in range(len(scr.ch)):
            scr.ch[i] = "#"
        app._draw_menubar(scr)
        app._draw_status(scr)
        self.assertEqual(_row_text(scr, 0, 23, 80), "#" * 80)

    def test_one_row_shows_size_by_default_and_hides_on_request(self):
        app = self._app("one-row")
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        self.assertIn("80×24", _row_text(scr, 0, 0, 80))
        app.show_size = False
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        self.assertNotIn("80×24", _row_text(scr, 0, 0, 80))

    def test_one_row_shows_the_focused_widget_hint(self):
        app = self._app("one-row")
        app.add(Button(2, 2, "&Go"))
        scr = Screen(80, 24)
        app._draw_menubar(scr)
        self.assertIn("activate", _row_text(scr, 0, 0, 80))

    def test_one_row_menu_hit_spans_are_recorded(self):
        app = self._app("one-row")
        app._draw_menubar(Screen(80, 24))
        self.assertEqual(app._menubar_hit(2, 0), 0)

    def test_chrome_none_draws_nothing(self):
        app = self._app("none")
        scr = Screen(80, 24)
        for i in range(len(scr.ch)):
            scr.ch[i] = "#"
        app._draw_menubar(scr)
        app._draw_status(scr)
        self.assertEqual(_row_text(scr, 0, 0, 80), "#" * 80)
        self.assertEqual(_row_text(scr, 0, 23, 80), "#" * 80)
        self.assertEqual(app._menu_x, [])

    def test_chrome_none_menu_key_opens_the_bar_on_demand(self):
        # conmux plan U6.3: with no menu row F10 draws the bar over row 0
        # while the menu is open (it used to do nothing).
        app = self._app("none")
        app._draw_menubar(Screen(80, 24))
        with mock.patch.object(app, "_menu_loop", return_value=None) as loop:
            app._dispatch("F10")
        loop.assert_called_once()
        self.assertEqual(app._menu_x, [])           # row 0 is the page's again
        self.assertIsNone(app._bar_open)


# ---------------------------------------------------------------------------
# 5. Button / ProgressBar / TextInput options
# ---------------------------------------------------------------------------
class TestButtonStyles(unittest.TestCase):
    def test_default_style_is_arrows_and_unchanged(self):
        b = Button(2, 2, "&Go")
        self.assertEqual(b.style, "arrows")
        self.assertEqual(b.w, len("Go") + 4)
        scr = Screen(20, 6)
        b.draw(scr, PAL, FakeApp(), focused=True)
        self.assertEqual(_row_text(scr, 2, 2, 6), "► Go ◄")
        b.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 2, 2, 6), "  Go  ")

    def test_brackets_style(self):
        b = Button(2, 2, "&Go", style="brackets")
        self.assertEqual(b.w, len("Go") + 4)
        scr = Screen(20, 6)
        b.draw(scr, PAL, FakeApp(), focused=True)
        self.assertEqual(_row_text(scr, 2, 2, 6), "[ Go ]")

    def test_flat_style_has_no_decoration_and_reverses_on_focus(self):
        b = Button(2, 2, "&Go", style="flat")
        self.assertEqual(b.w, 2)
        scr = Screen(20, 6)
        b.draw(scr, PAL, FakeApp(), focused=True)
        self.assertEqual(_row_text(scr, 2, 2, 2), "Go")
        for ch in "►◄[]":
            self.assertNotIn(ch, _row_text(scr, 0, 2, 20))
        self.assertTrue(scr.at[scr._i(2, 2)] & REVERSE)
        scr = Screen(20, 6)
        b.draw(scr, PAL, FakeApp(), focused=False)
        self.assertFalse(scr.at[scr._i(2, 2)] & REVERSE)

    def test_flat_button_still_activates(self):
        fired = []
        b = Button(2, 2, "&Go", on_activate=lambda a: fired.append(1),
                   style="flat")
        b.on_key("ENTER", FakeApp())
        self.assertEqual(fired, [1])


class TestProgressBar(unittest.TestCase):
    def test_default_is_block_glyphs_with_the_label_after_the_bar(self):
        p = ProgressBar(2, 2, value=50, w=26)
        self.assertEqual((p.label, p.style), ("after", "block"))
        scr = Screen(40, 6)
        p.draw(scr, PAL, FakeApp(), focused=False)
        bar = _row_text(scr, 2, 2, 20)
        self.assertEqual(bar, "█" * 10 + "░" * 10)
        self.assertIn("50%", _row_text(scr, 2, 2, 26))

    def test_label_inside_uses_the_whole_width_and_reverses(self):
        p = ProgressBar(2, 2, value=50, w=26, label="inside")
        scr = Screen(40, 6)
        p.draw(scr, PAL, FakeApp(), focused=False)
        row = _row_text(scr, 2, 2, 26)
        self.assertIn(" 50%", row)
        # the bar spans all 26 cells: nothing but bar glyphs and the label
        self.assertEqual([c for c in row if c not in "█░ 50%"], [])
        self.assertEqual(row.count("█") + row.count("░"), 26 - len(" 50%"))
        tx = row.index("5")
        self.assertTrue(scr.at[scr._i(2 + tx, 2)] & REVERSE)

    def test_eighth_style_draws_partial_blocks(self):
        # 10 cells, 51% -> 5 full cells + a 1/8..8/8 remainder glyph
        p = ProgressBar(2, 2, value=51, w=10, show_pct=False, style="eighth")
        scr = Screen(20, 6)
        p.draw(scr, PAL, FakeApp(), focused=False)
        row = _row_text(scr, 2, 2, 10)
        self.assertEqual(row[:5], "█████")
        self.assertIn(row[5], ProgressBar._EIGHTHS)

    def test_eighth_with_inside_label(self):
        p = ProgressBar(2, 2, value=37, w=20, label="inside", style="eighth")
        scr = Screen(40, 6)
        p.draw(scr, PAL, FakeApp(), focused=False)
        row = _row_text(scr, 2, 2, 20)
        self.assertIn("37%", row)
        self.assertTrue(any(c in ProgressBar._EIGHTHS for c in row) or "█" in row)

    def test_custom_inside_text(self):
        p = ProgressBar(2, 2, value=40, w=20, label="inside", text="3 of 8")
        scr = Screen(40, 6)
        p.draw(scr, PAL, FakeApp(), focused=False)
        self.assertIn("3 of 8", _row_text(scr, 2, 2, 20))


class TestTextInputLabel(unittest.TestCase):
    def test_default_has_no_label(self):
        ti = TextInput(2, 2, w=10, value="abc")
        self.assertIsNone(ti.label)
        scr = Screen(20, 6)
        ti.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 2, 2, 10), "▏abc     ▕")

    def test_inline_label_shrinks_the_field(self):
        ti = TextInput(2, 2, w=15, value="abc", label="Host")
        scr = Screen(30, 6)
        ti.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 2, 2, 15), "Host ▏abc     ▕")

    def test_click_accounts_for_the_label_offset(self):
        ti = TextInput(2, 2, w=15, value="abcdef", label="Host")
        ti.on_click(FakeApp(), 5 + 1 + 2, 0)     # 3rd cell of the field
        self.assertEqual(ti.caret, 2)


if __name__ == "__main__":
    unittest.main()
