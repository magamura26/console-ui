"""
The spreadsheet page: the formula tokenizer and parser (never eval), the
recalculation of dependents, #CYCLE / #ERR and the other error values, the
in-place editor over the cell inside app.modal, undo, and the chart that
follows the marked column.

Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import sheet as sh  # noqa: E402

SIZE = (100, 30)
R = sh.parse_ref


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _build(cols=SIZE[0], rows=SIZE[1]):
    i18n.reset()
    app = demo.build(cols, rows, static=True, page="sheet")
    _frame(app)
    return app, app.pm.current


def _mark(page, name):
    c, r = R(name)
    page.table.sel, page.table.sel_col = r, c + 1
    page._moved(r, c + 1, page.app)


# --------------------------------------------------------------------------- #
class FormulaTests(unittest.TestCase):
    def calc(self, formula, cells=None):
        s = sh.Sheet(cells=dict(cells or {}))
        s.set((7, 19), formula)                             # H20
        return s.value((7, 19))

    def test_references(self):
        self.assertEqual(R("A1"), (0, 0))
        self.assertEqual(R("h20"), (7, 19))
        self.assertEqual(sh.ref_name((1, 3)), "B4")
        self.assertIsNone(R("1A"))

    def test_tokens(self):
        self.assertEqual(sh.tokenize("SUM(B2:B4) * -1.5"),
                         [("name", "SUM"), ("op", "("), ("ref", (1, 1)), ("op", ":"),
                          ("ref", (1, 3)), ("op", ")"), ("op", "*"), ("op", "-"),
                          ("num", 1.5)])
        with self.assertRaises(sh.FormulaError):
            sh.tokenize("1 $ 2")

    def test_arithmetic_and_precedence(self):
        for formula, want in (("=1+2*3", 7.0), ("=(1+2)*3", 9.0), ("=-2*-3", 6.0),
                              ("=10/4", 2.5), ("=2-3-4", -5.0), ("=8/2/2", 2.0),
                              ("=+5", 5.0), ("=.5*4", 2.0)):
            with self.subTest(formula=formula):
                self.assertEqual(self.calc(formula), want)

    def test_functions_over_ranges(self):
        cells = {(0, 0): "1", (0, 1): "2", (0, 2): "3", (0, 3): "text", (1, 0): "10"}
        for formula, want in (("=SUM(A1:A4)", 6.0), ("=AVG(A1:A3)", 2.0),
                              ("=AVERAGE(A1:A3)", 2.0), ("=MIN(A1:B1)", 1.0),
                              ("=MAX(A1:A3, B1)", 10.0), ("=COUNT(A1:A4)", 3.0),
                              ("=sum(A1:A2)*2", 6.0), ("=SUM()", 0.0),
                              ("=SUM(A1, 2, 3)", 6.0)):
            with self.subTest(formula=formula):
                self.assertEqual(self.calc(formula, cells), want)

    def test_error_values(self):
        cells = {(0, 0): "word", (0, 1): "0"}
        for formula, want in (("=1+", sh.ERR), ("=FOO(1)", sh.ERR), ("=A1:A2", sh.ERR),
                              ("=(1", sh.ERR), ("=", sh.ERR), ("=1/A2", sh.DIV0),
                              ("=AVG(C1:C3)", sh.DIV0), ("=A1*2", sh.VALUE),
                              ("=SUM(A1:Z1)", sh.REF), ("=Z1", sh.REF)):
            with self.subTest(formula=formula):
                self.assertEqual(self.calc(formula, cells), want)

    def test_nothing_is_evaluated_as_python(self):
        for formula in ("=__import__('os')", "=1 if 1 else 2", "=open", "=[1]",
                        "=lambda: 1", "=2**10"):
            with self.subTest(formula=formula):
                self.assertEqual(self.calc(formula), sh.ERR)

    def test_editing_a_cell_changes_a_dependent_sum(self):
        s = sh.Sheet(cells={(0, 0): "1", (0, 1): "2", (0, 2): "=SUM(A1:A2)",
                            (1, 2): "=A3*10"})
        self.assertEqual(s.value((0, 2)), 3.0)
        s.set((0, 0), "40")
        self.assertEqual(s.value((0, 2)), 42.0)
        self.assertEqual(s.value((1, 2)), 420.0)          # and what depends on that
        self.assertEqual(s.users((0, 2)), [(1, 2)])
        self.assertEqual(s.deps[(0, 2)], {(0, 0), (0, 1)})

    def test_circular_references_show_cycle(self):
        s = sh.Sheet(cells={(0, 0): "=B1+1", (1, 0): "=A1", (2, 0): "=A1*2",
                            (3, 0): "=D1", (4, 0): "5"})
        for ref in ((0, 0), (1, 0), (2, 0), (3, 0)):
            self.assertEqual(s.display(ref), "#CYCLE", ref)
        self.assertEqual(s.value((4, 0)), 5.0)
        s.set((1, 0), "7")                                  # break the loop
        self.assertEqual(s.value((0, 0)), 8.0)
        self.assertEqual(s.value((2, 0)), 16.0)

    def test_the_budget_adds_up(self):
        s = sh.Sheet(cells=sh.BUDGET)
        self.assertEqual(s.display(R("F2")), "4,850")
        spent = sum(s.value((1, r)) for r in range(1, 9))
        self.assertAlmostEqual(s.value(R("B11")), spent)
        self.assertAlmostEqual(s.value(R("B13")), 2600 - spent)
        self.assertFalse([r for r, v in s.values.items() if isinstance(v, sh.Err)])


# --------------------------------------------------------------------------- #
class PageTests(unittest.TestCase):
    def tearDown(self):
        i18n.reset()

    def test_first_frame(self):
        app, page = _build()
        frame = _frame(app)
        self.assertEqual(page.ref(), R("F2"))
        for text in ("=SUM(B2:E2)", "= 4,850", "Household budget", "Groceries", "1,667.55",
                     i18n.t("demo.sheet.chart", head="Total", col="F")):
            self.assertIsNotNone(frame.find(text), text)
        self.assertIs(app.focused(), page.table)
        self.assertEqual(_frame(app).dump(colors=True), frame.dump(colors=True))

    def test_the_status_row_names_the_sheet(self):
        app, page = _build()
        self.assertIs(app.focused(), page.table)
        status = _frame(app).dump().splitlines()[-1]
        self.assertIn("SHEET " + i18n.t("demo.sheet.hint.table"), status)
        self.assertNotIn("SHEETTABLE", status)

    def test_the_cell_rectangle_is_where_the_table_draws_the_cell(self):
        app, page = _build()
        for name in ("A1", "B2", "F2", "H5"):
            with self.subTest(cell=name):
                _mark(page, name)
                frame = _frame(app)
                x, y, w = sh.cell_rect(page.table, page.table.sel, page.table.sel_col)
                self.assertEqual(frame.cell(x, y)[2], "selBg")
                self.assertEqual(frame.cell(x + w - 1, y)[2], "selBg")
                self.assertNotEqual(frame.cell(x - 1, y)[2], "selBg")

    def test_editing_in_place_changes_the_dependent_sum(self):
        app, page = _build()
        _mark(page, "B2")
        h = Harness(app, size=SIZE)
        frames = h.run([["ENTER"], ["BACKSPACE"] * 8, list("1300"), ["ENTER"]], max_ticks=1)
        # while editing, the field sits on the cell and the formula bar shows the text
        x, y, w = sh.cell_rect(page.table, 1, 2)
        typing = frames[2]
        self.assertEqual(typing.cell(x - 1, y)[0], "▏")
        self.assertIn("1300", typing.row(y))
        self.assertIn("1300", typing.row(1))
        self.assertEqual(page.sheet.raw[R("B2")], "1300")
        self.assertEqual(page.sheet.display(R("F2")), "4,950")            # =SUM(B2:E2)
        self.assertAlmostEqual(page.sheet.value(R("B11")), 2453.8 + 100)   # =SUM(B2:B9)
        self.assertEqual(page.ref(), R("B3"))                              # Enter moved down
        self.assertIsNotNone(frames[-1].find("4,950"))

    def test_typing_replaces_and_esc_drops_the_edit(self):
        app, page = _build()
        _mark(page, "C3")
        before = page.sheet.raw[R("C3")]
        Harness(app, size=SIZE).run([["9"], ["9"], ["ESCAPE"]], max_ticks=1)
        self.assertEqual(page.sheet.raw[R("C3")], before)
        self.assertEqual(page.ref(), R("C3"))
        Harness(app, size=SIZE).run([["7"], ["TAB"]], max_ticks=1)
        self.assertEqual(page.sheet.raw[R("C3")], "7")
        self.assertEqual(page.ref(), R("D3"))                              # Tab moved right

    def test_a_circular_formula_shows_cycle_on_the_sheet(self):
        app, page = _build()
        page.put(R("H2"), "=H3")
        page.put(R("H3"), "=H2+1")
        frame = _frame(app)
        self.assertEqual(page.sheet.display(R("H2")), "#CYCLE")
        self.assertIsNotNone(frame.find("#CYCLE"))
        x, y = frame.find("#CYCLE")
        self.assertEqual(frame.cell(x, y)[1], "danger")
        page.put(R("H4"), "=SUM(")
        self.assertEqual(page.sheet.display(R("H4")), "#ERR")

    def test_delete_clears_and_undo_redo(self):
        app, page = _build()
        _mark(page, "B2")
        app._dispatch("DELETE")
        self.assertNotIn(R("B2"), page.sheet.raw)
        self.assertEqual(page.sheet.display(R("F2")), "3,650")
        app._dispatch("CTRL_Z")
        self.assertEqual(page.sheet.raw[R("B2")], "1200")
        self.assertEqual(page.sheet.display(R("F2")), "4,850")
        app._dispatch("CTRL_Y")
        self.assertNotIn(R("B2"), page.sheet.raw)

    def test_the_chart_follows_the_marked_column(self):
        app, page = _build()
        _mark(page, "C4")
        feb = [page.sheet.value((2, r)) for r in range(1, 9)]
        self.assertEqual(page.chart.series, feb)
        self.assertEqual(page.chart.labels[:2], ["Ren", "Gro"])
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.sheet.chart", head="Feb", col="C")))
        app._dispatch("RIGHT")
        self.assertEqual(page.ref(), R("D4"))
        self.assertEqual(page.chart.series, [page.sheet.value((3, r)) for r in range(1, 9)])
        # the line follows the row across the months
        self.assertEqual(page.trend.series, [page.sheet.value((c, 3)) for c in range(1, 5)])
        # and an edit moves the chart with it
        page.put(R("D2"), "2000")
        self.assertEqual(page.chart.series[0], 2000.0)

    def test_the_row_number_column_is_not_a_cell(self):
        app, page = _build()
        _mark(page, "A3")
        app._dispatch("LEFT")
        self.assertEqual(page.table.sel_col, 1)
        self.assertEqual(page.ref(), R("A3"))

    def test_s_does_not_sort_the_sheet(self):
        app, page = _build()
        _mark(page, "B2")
        rows = [r[1].text for r in page.table.rows]
        page.table.sort_by(1)
        self.assertEqual([r[1].text for r in page.table.rows], rows)

    def test_cells_survive_a_remount(self):
        app, page = _build()
        page.put(R("H2"), "kept")
        _mark(page, "H2")
        page.leave(app)
        app.pm.refresh()
        _frame(app)
        self.assertEqual(page.sheet.raw[R("H2")], "kept")
        self.assertEqual(page.ref(), R("H2"))


if __name__ == "__main__":
    unittest.main()
