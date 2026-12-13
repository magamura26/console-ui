"""
``widgets_data.LineChart``: one or more series as lines on braille dots
(2 x 4 dots a cell), with an optional value axis and legend.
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
from console_ui.widgets import Widget  # noqa: E402
from console_ui.widgets_data import LineChart  # noqa: E402

BITS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))


def _draw(chart, cols=None, rows=None):
    scr = Screen(cols or chart.x + chart.w + 1, rows or chart.y + chart.h + 1)
    scr.fill(0, 0, scr.cols, scr.rows, "~", "text", "desktopBg")
    chart.draw(scr, {}, None, False)
    return scr


def _dots(scr, x0, y0, w, h):
    """The set dots of a ``w`` x ``h`` cell area as ``{(px, py)}``."""
    out = set()
    for cy in range(h):
        for cx in range(w):
            ch = scr.ch[(y0 + cy) * scr.cols + x0 + cx]
            if ch and 0x2800 <= ord(ch[0]) <= 0x28FF:
                bits = ord(ch[0]) - 0x2800
                for r in range(4):
                    for c in range(2):
                        if bits & BITS[r][c]:
                            out.add((cx * 2 + c, cy * 4 + r))
    return out


class TestLine(unittest.TestCase):
    def test_a_rising_line_runs_from_bottom_left_to_top_right(self):
        chart = LineChart(0, 0, 10, 4, series=[0, 1, 2, 3], axis=False)
        dots = _dots(_draw(chart), 0, 0, 10, 4)
        self.assertIn((0, 15), dots)                    # first value, lowest dot
        self.assertIn((19, 0), dots)                    # last value, highest dot
        # one dot at least in every pixel column: the line is unbroken
        self.assertEqual({x for x, _y in dots}, set(range(20)))
        # and it only ever climbs
        tops = [min(y for x, y in dots if x == px) for px in range(20)]
        self.assertEqual(tops, sorted(tops, reverse=True))

    def test_a_flat_series_is_a_line_through_the_middle(self):
        chart = LineChart(0, 0, 6, 2, series=[5, 5, 5], axis=False)
        dots = _dots(_draw(chart), 0, 0, 6, 2)
        self.assertEqual({y for _x, y in dots}, {4})     # 8 dots high: the middle
        self.assertEqual({x for x, _y in dots}, set(range(12)))

    def test_one_value_is_one_dot(self):
        dots = _dots(_draw(LineChart(0, 0, 6, 2, series=[7], axis=False)), 0, 0, 6, 2)
        self.assertEqual(len(dots), 1)

    def test_nothing_to_plot_paints_the_background_only(self):
        for series in ([], None, [[]], [None, None]):
            scr = _draw(LineChart(1, 1, 6, 2, series=series, axis=False))
            cells = {scr.ch[y * scr.cols + x] for x in range(1, 7) for y in (1, 2)}
            self.assertEqual(cells, {" "}, series)

    def test_a_missing_value_breaks_the_line(self):
        chart = LineChart(0, 0, 10, 2, series=[1, 1, None, 1, 1], axis=False)
        dots = _dots(_draw(chart), 0, 0, 10, 2)
        columns = {x for x, _y in dots}
        self.assertTrue(columns)
        self.assertNotEqual(columns, set(range(20)))     # a gap in the middle
        self.assertIn(0, columns)
        self.assertIn(19, columns)

    def test_a_fixed_range_scales_and_clips(self):
        chart = LineChart(0, 0, 6, 2, series=[0, 100], y_range=(0, 200), axis=False)
        dots = _dots(_draw(chart), 0, 0, 6, 2)
        self.assertEqual(min(y for _x, y in dots), 4)    # 100 of 200: half way up
        over = LineChart(0, 0, 6, 2, series=[0, 500], y_range=(0, 100), axis=False)
        self.assertEqual(min(y for _x, y in _dots(_draw(over), 0, 0, 6, 2)), 0)

    def test_nothing_is_painted_outside_the_rect(self):
        chart = LineChart(2, 1, 8, 3, series=[3, -9, 40, 2], labels=["a"])
        scr = _draw(chart, 14, 6)
        painted = {(i % 14, i // 14) for i, ch in enumerate(scr.ch) if ch != "~"}
        self.assertEqual(painted, {(x, y) for x in range(2, 10) for y in range(1, 4)})


class TestSeveralSeries(unittest.TestCase):
    def test_each_series_has_its_own_colour(self):
        chart = LineChart(0, 0, 10, 4, series=[[0, 0, 0], [9, 9, 9]], axis=False)
        scr = _draw(chart)
        top = {scr.fg[x] for x in range(10)}
        bottom = {scr.fg[3 * scr.cols + x] for x in range(10)}
        self.assertEqual(len(top), 1)
        self.assertEqual(len(bottom), 1)
        self.assertNotEqual(top, bottom)
        self.assertEqual(bottom, {LineChart.ROLES[0]})
        self.assertEqual(top, {LineChart.ROLES[1]})

    def test_all_series_share_one_scale(self):
        chart = LineChart(0, 0, 10, 4, series=[[0, 0], [10, 10], [5, 5]], axis=False)
        dots = _dots(_draw(chart), 0, 0, 10, 4)
        self.assertEqual({y for _x, y in dots}, {0, 8, 15})

    def test_is_grouped(self):
        self.assertTrue(LineChart(0, 0, 4, 2, series=[[1], [2]]).grouped())
        self.assertFalse(LineChart(0, 0, 4, 2, series=[1, 2]).grouped())


class TestAxisAndLegend(unittest.TestCase):
    def test_the_axis_shows_the_top_and_bottom_values(self):
        chart = LineChart(0, 0, 14, 4, series=[0, 250])
        scr = _draw(chart)
        self.assertEqual("".join(scr.ch[0:4]), "250 ")
        self.assertEqual("".join(scr.ch[3 * scr.cols:3 * scr.cols + 4]), "  0 ")
        self.assertEqual(chart.plot_rect(), (4, 0, 10, 4))
        self.assertEqual(_dots(scr, 0, 0, 4, 4), set())  # the gutter holds no line

    def test_fractions_keep_one_decimal(self):
        chart = LineChart(0, 0, 14, 3, series=[0.5, 2.25])
        scr = _draw(chart)
        self.assertEqual("".join(scr.ch[0:4]).strip(), "2.2")
        self.assertEqual("".join(scr.ch[2 * scr.cols:2 * scr.cols + 4]).strip(), "0.5")

    def test_without_an_axis_the_plot_takes_the_whole_width(self):
        chart = LineChart(0, 0, 14, 4, series=[0, 250], axis=False)
        self.assertEqual(chart.plot_rect(), (0, 0, 14, 4))

    def test_labels_make_a_legend_on_the_last_row(self):
        chart = LineChart(0, 0, 24, 5, series=[[1, 2], [2, 1]], labels=["cpu", "mem"],
                          axis=False)
        scr = _draw(chart)
        row = "".join(c or " " for c in scr.ch[4 * scr.cols:4 * scr.cols + 24])
        self.assertTrue(row.startswith("● cpu  ● mem"), row)
        self.assertEqual(scr.fg[4 * scr.cols], LineChart.ROLES[0])
        self.assertEqual(scr.fg[4 * scr.cols + 7], LineChart.ROLES[1])
        self.assertEqual(chart.plot_rect(), (0, 0, 24, 4))

    def test_a_chart_too_small_for_its_axis_drops_it(self):
        chart = LineChart(0, 0, 4, 2, series=[0, 123456])
        self.assertEqual(chart.plot_rect(), (0, 0, 4, 2))
        _draw(chart)


class TestAsAWidget(unittest.TestCase):
    def test_it_is_resizable_and_not_focusable(self):
        chart = LineChart(0, 0, 10, 4)
        self.assertEqual(chart.stretch, "both")
        self.assertFalse(chart.focusable)

    def test_a_larger_rect_gives_a_larger_plot(self):
        chart = LineChart(0, 0, 10, 4, series=[0, 1], axis=False)
        chart.w, chart.h = 20, 6
        dots = _dots(_draw(chart), 0, 0, 20, 6)
        self.assertIn((39, 0), dots)
        self.assertIn((0, 23), dots)

    def test_spec_round_trip(self):
        chart = LineChart(1, 2, 30, 8, series=[[1, 2, 3], [3, 2, 1]], labels=["a", "b"],
                          y_range=[0, 5], axis=False)
        d = chart.to_spec()
        self.assertEqual(d["kind"], "linechart")
        again = Widget.from_spec(d)
        self.assertEqual(again.to_spec(), d)
        self.assertEqual(again.y_range, [0, 5])


if __name__ == "__main__":
    unittest.main()
