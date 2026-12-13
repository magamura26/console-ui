"""
The data grid page: the million-row source sorts and filters without
building the rows, the table follows, the selected row drives the chart, the
selection mode switch, and the live market: a tick moves it and the chart,
the switch pauses it, checked rows become the chart's lines.

Headless: nothing reaches a terminal.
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

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.features import datagrid  # noqa: E402

SIZE = (100, 30)


def _build(static=True):
    app = demo.build(*SIZE, static=static, page="datagrid")
    return app, app.pm.current


def _frame(app):
    return Harness(app, size=SIZE).frame()


class Clock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class SourceTests(unittest.TestCase):
    def test_every_column_sorts_both_ways_without_losing_a_row(self):
        src = datagrid.MillionRows(count=1200)
        for col in range(7):
            for desc in (False, True):
                with self.subTest(col=col, desc=desc):
                    src.sort(col, desc)
                    ids = [src.row(k)[0] for k in range(len(src))]
                    self.assertEqual(sorted(ids), list(range(1200)))
                    keys = [src.key(col)(i) for i in ids]
                    self.assertEqual(keys, sorted(keys, reverse=desc))

    def test_a_filter_finds_kinds_sites_and_digits(self):
        src = datagrid.MillionRows(count=3000)
        for query in ("pump", "SGP", "042", "fan-0001"):
            with self.subTest(query=query):
                want = [i for i in range(3000)
                        if query.lower() in src.name(i) or query.lower() in src.site(i)]
                self.assertEqual(list(src.compute(query)), want)
                src.filter(query)
                self.assertEqual(len(src), len(want))
                src.filter(None)
                self.assertEqual(len(src), 3000)

    def test_a_million_rows_sort_and_filter_and_only_what_is_shown_is_built(self):
        src = datagrid.MillionRows()
        self.assertEqual(len(src), 1000000)
        src.sort(3, True)                           # LOAD, highest first
        self.assertGreater(src.row(0)[3], 99.99)
        src.filter("valve")
        self.assertEqual(len(src), 200000)
        self.assertTrue(src.row(0)[1].startswith("valve"))
        self.assertLess(src.asked, 10)

    def test_sparkline_cells(self):
        self.assertEqual(datagrid.spark([0, 1, 2, 3, 4, 5, 6, 7], 8), "▁▂▃▄▅▆▇█")
        self.assertEqual(datagrid.spark([5, 5, 5], 3), "▄▄▄")
        self.assertEqual(len(datagrid.spark(list(range(48)), 12)), 12)

    def test_sparklines_are_kept_and_the_same(self):
        vals = [3.5, 9.0, 1.25, 7.0, 7.0, 2.0]
        got = datagrid.spark(vals, 6)
        self.assertEqual(got, datagrid._spark(vals, 6))
        self.assertIs(datagrid.spark(tuple(vals), 6), got)           # kept, list or tuple
        self.assertNotEqual(datagrid.spark(vals, 3), got)            # width is part of the key
        for i in range(5000):                                        # the store stays bounded
            datagrid.spark((i, i + 1), 2)
        self.assertLessEqual(len(datagrid._SPARKS), 4096)

    def test_history_is_what_a_fresh_generator_per_row_gives(self):
        import math
        from demo.kit import sim
        src = datagrid.MillionRows()
        for i in (0, 1, 7, 4242, 999999):
            rng = sim.Sim(src.seed).rng("datagrid", i)                # the original recipe
            end = src.load(i)
            start = max(0.0, min(100.0, end - src.change(i)))
            n = src.HISTORY
            want, wobble = [], 0.0
            for k in range(n):
                f = k / (n - 1)
                wobble = wobble * 0.6 + rng.uniform(-6.0, 6.0)
                v = start + (end - start) * f + wobble * math.sin(math.pi * f)
                want.append(round(max(0.0, min(100.0, v)), 2))
            want[-1] = round(end, 2)
            self.assertEqual(src.history(i), tuple(want), i)
            self.assertEqual(src.history(i), src.history(i))           # every call the same


class MillionTabTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app, self.page = _build()

    def test_the_first_frame_shows_the_table_and_the_footer(self):
        frame = _frame(self.app)
        self.assertIsNotNone(frame.find("pump-000000"))
        self.assertIsNotNone(frame.find("of 1,000,000"))

    def test_sorting_and_filtering_change_the_first_visible_row(self):
        table = self.page.table
        first = table.selected_row()[0]
        table.sort_by(0)                            # ID ascending (already)
        table.sort_by(0)                            # ID descending
        self.assertEqual(table.selected_row()[0], 999999)
        self.assertNotEqual(table.selected_row()[0], first)
        self.page.search.value = "sgp"
        self.page._typed("sgp", self.app)           # static app: applied at once
        row = table.selected_row()
        self.assertEqual(row[2], "sgp")
        self.assertIn("matches", _frame(self.app).text())

    def test_the_selected_row_drives_the_chart(self):
        before = list(self.page.chart.series)
        self.page.table.sel = 5
        self.page.tick(self.app, self.app.clock())
        self.assertNotEqual(self.page.chart.series, before)
        self.assertEqual(self.page.chart.series[-1], round(self.page.table.selected_row()[3], 2))

    def test_the_segmented_control_picks_what_the_selection_marks(self):
        self.page._select(1, self.app)
        self.assertEqual(self.page.table.select, "cell")
        self.page._select(2, self.app)
        self.assertEqual(self.page.table.select, "column")


class MarketTabTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app, self.page = _build(static=False)
        self.clock = Clock()
        self.app.clock = self.clock
        self.page.state["pulse"] = datagrid._sim.Pulse(self.clock, datagrid.MARKET_STEP)
        self.page.tabs.select(1, self.app)

    def test_a_tick_moves_the_market_and_the_chart_until_paused(self):
        before = list(self.page.market_chart.series)
        self.clock.now += 2.0
        self.page.tick(self.app, self.clock.now)
        self.assertNotEqual(self.page.market_chart.series, before)
        self.assertGreater(self.page.state["ticks"], 0)
        self.page.live.on = False
        ticks = self.page.state["ticks"]
        self.clock.now += 2.0
        self.page.tick(self.app, self.clock.now)
        self.assertEqual(self.page.state["ticks"], ticks)

    def test_the_selection_follows_its_symbol_through_a_sorted_update(self):
        table = self.page.market_table
        table.sort_by(2)                            # by percent
        table.sel = 3
        symbol = table.selected_row()[0]
        self.clock.now += 3.0
        self.page.tick(self.app, self.clock.now)
        self.assertEqual(table.selected_row()[0], symbol)
        pcts = [row[2] for row in table.rows]
        self.assertEqual(pcts, sorted(pcts))

    def test_checked_rows_become_the_charts_lines(self):
        self.page.compare.toggle(0, self.app)
        self.page.compare.toggle(2, self.app)
        self.assertEqual(len(self.page.market_chart.series), 2)
        self.assertEqual(len(self.page.market_chart.labels), 2)
        self.clock.now += 1.0
        self.page.tick(self.app, self.clock.now)    # the checks survive an update
        self.assertEqual(len(self.page.compare.values()), 2)
        self.page.compare.check_none(self.app)
        self.assertIsNone(self.page.market_chart.labels)


if __name__ == "__main__":
    unittest.main()
