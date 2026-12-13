"""
Headless tests for console_ui.gutter.LineGutter.

Same strategy as the other TUI tests: stub termios/tty before any console_ui
import and draw against a plain Screen.
"""
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.gutter import LineGutter
from console_ui.screen import BOLD, Screen

from test_conui_widgets import _row_text  # shared fixture


def cell(scr, x, y):
    i = scr._i(x, y)
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


class WidthTests(unittest.TestCase):
    def test_widths_first_one(self):
        g = LineGutter()
        # min_digits 3 + separator
        for n, w in ((0, 4), (1, 4), (9, 4), (10, 4), (999, 4),
                     (1000, 5), (9999, 5), (99999, 6), (100000, 7)):
            self.assertEqual(g.width(n), w, n)

    def test_widths_first_zero(self):
        g = LineGutter(first=0)
        self.assertEqual(g.width(1000), 4)      # numbers 0..999
        self.assertEqual(g.width(1001), 5)      # numbers 0..1000
        self.assertEqual(LineGutter(first=1).width(1000), 5)

    def test_min_digits(self):
        self.assertEqual(LineGutter(min_digits=1).width(9), 2)
        self.assertEqual(LineGutter(min_digits=1).width(10), 3)
        self.assertEqual(LineGutter(min_digits=5).width(1), 6)

    def test_marker_column_adds_one(self):
        self.assertEqual(LineGutter(markers={}).width(1), 5)
        self.assertEqual(LineGutter(markers=lambda i: None).width(99999), 7)
        self.assertEqual(LineGutter(markers={1: "+"}).width(1000), 6)


class DrawTests(unittest.TestCase):
    def test_numbers_right_aligned(self):
        scr = Screen(20, 5)
        g = LineGutter()
        w = g.draw(scr, 2, 1, [0, 8, 9, 99], width=g.width(100))
        self.assertEqual(w, 4)
        self.assertEqual([_row_text(scr, 2, 1 + k, 4) for k in range(4)],
                         ["  1 ", "  9 ", " 10 ", "100 "])
        # untouched outside the gutter
        self.assertEqual(_row_text(scr, 0, 1, 2), "  ")
        self.assertEqual(_row_text(scr, 6, 1, 2), "  ")

    def test_first_zero_and_one(self):
        scr = Screen(10, 3)
        LineGutter(first=0).draw(scr, 0, 0, [0, 1])
        self.assertEqual(_row_text(scr, 0, 0, 4), "  0 ")
        self.assertEqual(_row_text(scr, 0, 1, 4), "  1 ")
        scr = Screen(10, 3)
        LineGutter(first=1).draw(scr, 0, 0, [0, 1])
        self.assertEqual(_row_text(scr, 0, 0, 4), "  1 ")
        self.assertEqual(_row_text(scr, 0, 1, 4), "  2 ")

    def test_width_derived_from_rows(self):
        scr = Screen(12, 3)
        w = LineGutter().draw(scr, 0, 0, [None, 998, 999])     # numbers 999, 1000
        self.assertEqual(w, 5)
        self.assertEqual(_row_text(scr, 0, 2, 5), "1000 ")
        self.assertEqual(LineGutter().draw(Screen(5, 2), 0, 0, []), 4)

    def test_roles_and_plain_style(self):
        scr = Screen(10, 3)
        LineGutter().draw(scr, 0, 0, [0])
        for x in range(4):
            c, fg, bg, at = cell(scr, x, 0)
            self.assertEqual((fg, bg, at), ("textMuted", "winBg2", 0), x)

    def test_custom_roles(self):
        scr = Screen(10, 3)
        LineGutter(fg="a", bg="b", current_fg="c").draw(scr, 0, 0, [0, 1], current=1)
        self.assertEqual(cell(scr, 2, 0)[1:], ("a", "b", 0))
        self.assertEqual(cell(scr, 2, 1)[1:], ("c", "b", BOLD))

    def test_current_line_style(self):
        scr = Screen(10, 4)
        LineGutter().draw(scr, 0, 0, [0, 1, 2], current=1)
        for x in range(4):
            self.assertEqual(cell(scr, x, 1)[1:], ("text", "winBg2", BOLD), x)
            self.assertEqual(cell(scr, x, 0)[1:], ("textMuted", "winBg2", 0), x)
            self.assertEqual(cell(scr, x, 2)[1:], ("textMuted", "winBg2", 0), x)
        self.assertEqual(_row_text(scr, 0, 1, 4), "  2 ")

    def test_current_is_a_line_index_not_a_row(self):
        # row 1 is a continuation of line 0: only the row that carries the
        # current line's number is highlighted, the blank row stays plain
        scr = Screen(10, 4)
        LineGutter().draw(scr, 0, 0, [0, None, 1], current=0)
        self.assertEqual(cell(scr, 2, 0)[3], BOLD)
        self.assertEqual(cell(scr, 2, 1)[3], 0)
        self.assertEqual(cell(scr, 2, 2)[3], 0)

    def test_continuation_rows_blank(self):
        scr = Screen(10, 5)
        scr.text(0, 1, "XXXXXXXX")
        scr.text(0, 3, "XXXXXXXX")
        g = LineGutter()
        g.draw(scr, 0, 0, [0, None, None, 1, None], current=0, width=4)
        self.assertEqual(_row_text(scr, 0, 0, 4), "  1 ")
        self.assertEqual(_row_text(scr, 0, 1, 4), "    ")
        self.assertEqual(_row_text(scr, 0, 2, 4), "    ")
        self.assertEqual(_row_text(scr, 0, 3, 4), "  2 ")
        self.assertEqual(_row_text(scr, 0, 4, 4), "    ")
        # the text right of the gutter survives
        self.assertEqual(_row_text(scr, 4, 1, 4), "XXXX")
        for y in (1, 2, 4):
            for x in range(4):
                self.assertEqual(cell(scr, x, y)[1:], ("textMuted", "winBg2", 0))

    def test_no_numbers_when_no_rows(self):
        scr = Screen(10, 3)
        LineGutter().draw(scr, 0, 0, [None, None], width=4)
        self.assertEqual(_row_text(scr, 0, 0, 10), " " * 10)


class MarkerTests(unittest.TestCase):
    def test_marker_column_and_roles(self):
        scr = Screen(12, 8)
        g = LineGutter(markers={0: "+", 1: "-", 2: "~", 3: "*", 4: "★"})
        w = g.draw(scr, 1, 0, [0, 1, 2, 3, 4, 5], width=g.width(10))
        self.assertEqual(w, 5)
        want = ["success", "danger", "warning", "hotkey", "hotkey"]
        for y, (ch, role) in enumerate(zip("+-~*★", want)):
            c, fg, bg, at = cell(scr, 1, y)
            self.assertEqual((c, fg, bg, at), (ch, role, "winBg2", 0), y)
        self.assertEqual(_row_text(scr, 1, 0, 5), "+  1 ")
        self.assertEqual(_row_text(scr, 1, 5, 5), "   6 ")    # no marker: blank slot
        self.assertEqual(cell(scr, 1, 5)[1:], ("textMuted", "winBg2", 0))

    def test_marker_on_current_line_keeps_its_role(self):
        scr = Screen(12, 3)
        LineGutter(markers={1: "-"}).draw(scr, 0, 0, [0, 1], current=1)
        self.assertEqual(cell(scr, 0, 1), ("-", "danger", "winBg2", 0))
        self.assertEqual(cell(scr, 4, 1)[1:], ("text", "winBg2", BOLD))   # the number

    def test_callable_markers(self):
        seen = []

        def mk(i):
            seen.append(i)
            return "+" if i % 2 else None

        scr = Screen(12, 4)
        LineGutter(markers=mk).draw(scr, 0, 0, [0, 1, None, 2, 3])
        self.assertEqual(seen, [0, 1, 2, 3])        # continuation rows are not asked
        self.assertEqual(scr.ch[scr._i(0, 0)], " ")
        self.assertEqual(scr.ch[scr._i(0, 1)], "+")
        self.assertEqual(scr.ch[scr._i(0, 2)], " ")

    def test_marker_first_char_only_and_empty(self):
        scr = Screen(12, 3)
        LineGutter(markers={0: "+x", 1: ""}).draw(scr, 0, 0, [0, 1])
        self.assertEqual(_row_text(scr, 0, 0, 6), "+  1  ")
        self.assertEqual(_row_text(scr, 0, 1, 6), "   2  ")

    def test_marker_not_on_continuation_row(self):
        scr = Screen(12, 3)
        LineGutter(markers={0: "+"}).draw(scr, 0, 0, [0, None])
        self.assertEqual(scr.ch[scr._i(0, 1)], " ")


class ClipTests(unittest.TestCase):
    def test_stays_inside_width(self):
        scr = Screen(20, 6)
        for y in range(6):
            scr.text(0, y, "." * 20)
        g = LineGutter(markers={0: "+"})
        g.draw(scr, 3, 1, [0, 1, None, 2], current=1, width=6)
        for y in range(6):
            row = _row_text(scr, 0, y, 20)
            self.assertEqual(row[:3], "...", y)
            self.assertEqual(row[9:], "." * 11, y)
        for y in (0, 5):
            self.assertEqual(_row_text(scr, 0, y, 20), "." * 20)

    def test_narrow_width_clips(self):
        scr = Screen(20, 3)
        scr.text(0, 0, "." * 20)
        scr.text(0, 1, "." * 20)
        LineGutter().draw(scr, 0, 0, [0, 1233], width=2)
        self.assertEqual(_row_text(scr, 0, 0, 20), "1 " + "." * 18)
        self.assertEqual(_row_text(scr, 0, 1, 20), "4 " + "." * 18)   # low digits kept
        self.assertEqual(LineGutter().draw(scr, 0, 2, [0], width=0), 0)
        self.assertEqual(_row_text(scr, 0, 2, 3), "   ")

    def test_narrow_width_with_marker_column(self):
        scr = Screen(20, 2)
        scr.text(0, 0, "." * 20)
        LineGutter(markers={0: "+"}).draw(scr, 0, 0, [0], width=2)
        self.assertEqual(_row_text(scr, 0, 0, 5), "+ ...")

    def test_respects_screen_clip_rect(self):
        scr = Screen(20, 6)
        with scr.clip(5, 1, 4, 2):
            LineGutter(markers={0: "+", 1: "+"}).draw(scr, 3, 0, [0, 1, 2, 3, 4], width=5)
        # gutter cols 3..7, clip cols 5..8 rows 1..2: only digits' tail + separator
        self.assertEqual(_row_text(scr, 0, 1, 20), " " * 5 + " 2 " + " " * 12)
        self.assertEqual(_row_text(scr, 0, 2, 20), " " * 5 + " 3 " + " " * 12)
        for y in (0, 3, 4, 5):
            self.assertEqual(_row_text(scr, 0, y, 20), " " * 20, y)

    def test_rows_below_screen_are_ignored(self):
        scr = Screen(10, 3)
        LineGutter().draw(scr, 0, 1, [0, 1, 2, 3, 4])
        self.assertEqual(_row_text(scr, 0, 1, 4), "  1 ")
        self.assertEqual(_row_text(scr, 0, 2, 4), "  2 ")


if __name__ == "__main__":
    unittest.main()
