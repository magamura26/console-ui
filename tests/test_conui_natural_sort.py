"""
Table.sort_by orders digit strings by value ("2" before "10"), for whole
numbers in text and for numbers inside names. ``"natural": False`` on a column
keeps plain text order.
"""
import datetime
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

from console_ui.widgets import Table  # noqa: E402


def _sorted(values, descending=False, **column):
    col = dict({"title": "A", "w": 8}, **column)
    table = Table(0, 0, [col], [[v] for v in values], h=8)
    table.sort_by(0)
    if descending:
        table.sort_by(0)
    return [row[0] for row in table.rows]


class NaturalSortTests(unittest.TestCase):
    def test_digit_strings_sort_by_value(self):
        values = [str(n) for n in range(1, 26)]
        self.assertEqual(_sorted(sorted(values)), values)
        self.assertEqual(_sorted(values, descending=True), values[::-1])

    def test_signed_and_decimal_strings(self):
        self.assertEqual(_sorted(["10", "-5", "1.25", "-10", "1.5", " 2 "]),
                         ["-10", "-5", "1.25", "1.5", " 2 ", "10"])

    def test_numbers_inside_names(self):
        self.assertEqual(_sorted(["idx-10", "idx-2", "cm-01", "idx-1"]),
                         ["cm-01", "idx-1", "idx-2", "idx-10"])

    def test_versions_and_addresses(self):
        self.assertEqual(_sorted(["1.10.0", "1.9.2", "1.9.10"]),
                         ["1.9.2", "1.9.10", "1.10.0"])
        self.assertEqual(_sorted(["10.0.0.10", "10.0.0.9", "9.1.1.1"]),
                         ["9.1.1.1", "10.0.0.9", "10.0.0.10"])

    def test_ints_mixed_with_digit_strings(self):
        self.assertEqual(_sorted([10, "9", 2, "11"]), [2, "9", 10, "11"])

    def test_placeholders_follow_the_numbers(self):
        self.assertEqual(_sorted(["10", "-", "2", ""]), ["2", "10", "", "-"])

    def test_none_stays_last(self):
        self.assertEqual(_sorted(["10", None, "2"]), ["2", "10", None])
        self.assertEqual(_sorted([10, None, 2]), [2, 10, None])

    def test_leading_zeros_are_stable_and_huge_numbers_work(self):
        self.assertEqual(_sorted(["a2", "a02", "a1"]), ["a1", "a02", "a2"])
        huge = "9" * 5000
        self.assertEqual(_sorted(["x" + huge, "x1"]), ["x1", "x" + huge])

    def test_case_order_is_unchanged(self):
        self.assertEqual(_sorted(["b", "a", "B"]), ["B", "a", "b"])

    def test_other_types_keep_their_own_order(self):
        days = [datetime.date(2026, 2, 1), datetime.date(2025, 12, 31)]
        self.assertEqual(_sorted(days), days[::-1])
        self.assertEqual(_sorted([(2, "a"), (1, "b")]), [(1, "b"), (2, "a")])
        self.assertEqual(_sorted([1.5, -2.0, 10.0]), [-2.0, 1.5, 10.0])

    def test_natural_false_keeps_text_order(self):
        self.assertEqual(_sorted(["2", "10", "1"], natural=False),
                         ["1", "10", "2"])


if __name__ == "__main__":
    unittest.main()
