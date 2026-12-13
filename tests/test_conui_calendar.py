"""
Headless tests for console_ui.calendar_model at the edges of the date range.
Pure stdlib module: nothing to stub.
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui.calendar_model import cal_move  # noqa: E402


class TestCalMoveEdges(unittest.TestCase):
    def test_clamps_at_the_date_range_edges(self):
        lo, hi = datetime.date.min, datetime.date.max
        self.assertEqual(cal_move(lo, "LEFT"), lo)
        self.assertEqual(cal_move(lo, "UP"), lo)
        self.assertEqual(cal_move(lo, "PGUP"), lo)
        self.assertEqual(cal_move(hi, "RIGHT"), hi)
        self.assertEqual(cal_move(hi, "DOWN"), hi)
        self.assertEqual(cal_move(hi, "PGDN"), hi)
        self.assertEqual(cal_move(lo + datetime.timedelta(days=3), "UP"), lo)
        self.assertEqual(cal_move(hi - datetime.timedelta(days=3), "DOWN"), hi)
        self.assertEqual(cal_move(datetime.date(9999, 12, 15), "PGDN"), hi)
        self.assertEqual(cal_move(datetime.date(1, 1, 15), "PGUP"), lo)
        self.assertEqual(cal_move(datetime.date(9999, 11, 30), "PGDN"),
                         datetime.date(9999, 12, 30))


if __name__ == "__main__":
    unittest.main()
