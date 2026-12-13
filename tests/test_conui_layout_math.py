"""
Track sizing for the layout containers (``console_ui.layout``): pure
arithmetic, no widgets, no screen.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui.layout import distribute, offsets, pad4, parse_token  # noqa: E402


class TestParseToken(unittest.TestCase):
    def test_int_is_fixed_cells(self):
        self.assertEqual(parse_token(12), ("fixed", 12))
        self.assertEqual(parse_token(0), ("fixed", 0))

    def test_auto_and_none_are_natural_size(self):
        self.assertEqual(parse_token("auto"), ("auto", None))
        self.assertEqual(parse_token(None), ("auto", None))

    def test_fr_is_a_weight(self):
        self.assertEqual(parse_token("fr"), ("fr", 1))
        self.assertEqual(parse_token("1fr"), ("fr", 1))
        self.assertEqual(parse_token("3fr"), ("fr", 3))
        self.assertEqual(parse_token(" 2fr "), ("fr", 2))

    def test_bad_tokens_raise(self):
        for bad in (-1, "0fr", "-2fr", "abc", "12", "1.5", 1.5, True, [], "frfr"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_token(bad)


class TestDistribute(unittest.TestCase):
    def test_no_tracks(self):
        self.assertEqual(distribute(40, []), [])

    def test_fixed_tracks_keep_their_size_and_leave_the_rest(self):
        self.assertEqual(distribute(30, [5, 5]), [5, 5])

    def test_auto_takes_the_natural_size(self):
        self.assertEqual(distribute(30, [5, "auto", "1fr"], naturals=[0, 7, 0]),
                         [5, 7, 18])

    def test_fr_tracks_share_by_weight(self):
        self.assertEqual(distribute(40, ["1fr", "3fr"]), [10, 30])

    def test_fr_sizes_always_sum_exactly(self):
        for total in range(0, 201):
            for tokens in (["1fr"], ["1fr", "1fr", "1fr"], ["1fr", "2fr"],
                           ["3fr", "1fr", "2fr", "1fr"], [7, "1fr", "5fr"]):
                sizes = distribute(total, tokens)
                self.assertEqual(sum(sizes), total, (total, tokens, sizes))
                self.assertTrue(all(s >= 0 for s in sizes), (total, tokens, sizes))

    def test_leftover_cells_go_to_the_largest_remainder(self):
        # 10 over 1:1:1 is 3.33 each: one spare cell, all remainders equal
        self.assertEqual(distribute(10, ["1fr", "1fr", "1fr"]), [4, 3, 3])
        # 11 over 1:1:1 is 3.67 each: two spare cells
        self.assertEqual(distribute(11, ["1fr", "1fr", "1fr"]), [4, 4, 3])
        # 10 over 1:2 is 3.33 / 6.67: the spare cell goes to the larger remainder
        self.assertEqual(distribute(10, ["1fr", "2fr"]), [3, 7])
        # 10 over 1:3 is 2.5 / 7.5: a tie goes to the lower index
        self.assertEqual(distribute(10, ["1fr", "3fr"]), [3, 7])

    def test_gap_is_taken_off_before_sharing(self):
        self.assertEqual(distribute(30, ["1fr", "1fr"], gap=2), [14, 14])
        self.assertEqual(distribute(30, [4, "1fr", 4], gap=1), [4, 20, 4])

    def test_minimum_freezes_a_track_and_the_rest_is_reshared(self):
        self.assertEqual(distribute(20, ["1fr", "3fr"], mins=[8, 0]), [8, 12])
        self.assertEqual(distribute(30, ["1fr", "1fr", "4fr"], mins=[8, 0, 0]),
                         [8, 4, 18])

    def test_one_minimum_applies_to_every_fr_track(self):
        self.assertEqual(distribute(20, ["1fr", "3fr", 2], mins=6), [6, 12, 2])

    def test_minimum_does_not_touch_fixed_or_auto_tracks(self):
        self.assertEqual(distribute(30, [3, "auto", "1fr"], naturals=[0, 2, 0], mins=5),
                         [3, 2, 25])

    def test_overflow_empties_fr_then_cuts_from_the_last_track(self):
        self.assertEqual(distribute(10, [6, 6, "1fr"]), [6, 4, 0])
        self.assertEqual(distribute(10, [6, "1fr", 6]), [6, 0, 4])
        self.assertEqual(distribute(5, [6, 6]), [5, 0])

    def test_overflow_keeps_fr_minimums_until_the_cut_reaches_them(self):
        self.assertEqual(distribute(10, [8, "1fr"], mins=3), [8, 2])
        self.assertEqual(distribute(10, ["1fr", 8], mins=3), [3, 7])

    def test_nothing_fits_in_no_space(self):
        self.assertEqual(distribute(0, [4, "1fr", "auto"], naturals=[0, 0, 3]), [0, 0, 0])
        self.assertEqual(distribute(-5, [4, "1fr"]), [0, 0])

    def test_gap_larger_than_the_space(self):
        self.assertEqual(distribute(3, ["1fr", "1fr", "1fr"], gap=2), [0, 0, 0])

    def test_bad_token_raises(self):
        with self.assertRaises(ValueError):
            distribute(10, ["1fr", "wide"])


class TestOffsets(unittest.TestCase):
    def test_positions_accumulate_sizes_and_gaps(self):
        self.assertEqual(offsets([4, 20, 4], gap=1, start=10), [10, 15, 36])
        self.assertEqual(offsets([], gap=3), [])
        self.assertEqual(offsets([5, 5]), [0, 5])


class TestPad4(unittest.TestCase):
    def test_one_number_is_every_side(self):
        self.assertEqual(pad4(2), (2, 2, 2, 2))
        self.assertEqual(pad4(0), (0, 0, 0, 0))
        self.assertEqual(pad4(None), (0, 0, 0, 0))

    def test_pair_is_vertical_then_horizontal(self):
        self.assertEqual(pad4((1, 3)), (1, 3, 1, 3))

    def test_four_is_top_right_bottom_left(self):
        self.assertEqual(pad4([1, 2, 3, 4]), (1, 2, 3, 4))

    def test_anything_else_raises(self):
        for bad in ((1, 2, 3), "2", -1, (1, -1)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                pad4(bad)


if __name__ == "__main__":
    unittest.main()
