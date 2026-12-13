"""Rust port phase R2b: ``console_ui_core.settle_rows`` against the Python
``App._settle_dirty_py``.

``test_conui_settle.py`` checks ``App._settle_dirty`` against the original
implementation on whichever backend is active; this file pins the kernel to
the Python reference directly, whatever ``CONUI_CORE`` says, and checks the
cases where the kernel must decline (returns ``None``) or must not be fooled
(values that are equal but not identical, non-str/int cell values).
Skipped when the extension is not built.
"""
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from console_ui.app import App  # noqa: E402
from test_conui_settle import Cells, random_case  # noqa: E402

try:
    import console_ui_core as core
except ImportError:
    core = None


def _py(cols, rows, old, new, dirty0, before):
    s = Cells(cols, rows, *[list(x) for x in new], bytearray(before))
    snap = [list(x) for x in old]
    got = App._settle_dirty_py(s, *snap, bytearray(dirty0))
    return got, bytes(s._dirty)


def _rust(cols, rows, old, new, dirty0, before):
    s = Cells(cols, rows, *[list(x) for x in new], bytearray(before))
    snap = [list(x) for x in old]
    d0 = bytearray(dirty0)
    s._dirty[:] = d0                        # the caller's part (see App._settle_dirty)
    if all(a == b for a, b in zip([s.ch, s.fg, s.bg, s.at], snap)):
        return [], bytes(s._dirty)
    got = core.settle_rows(s.ch, s.fg, s.bg, s.at, *snap, s._dirty, d0, cols, rows)
    return got, bytes(s._dirty)


@unittest.skipIf(core is None, "console_ui_core is not built")
class SettleKernel(unittest.TestCase):
    N = int(os.environ.get("CONUI_SETTLE_N", "6000"))

    def test_random_cases_match_python(self):
        rng = random.Random(20261210)
        for i in range(self.N):
            case = random_case(rng)
            self.assertEqual(_rust(*case), _py(*case), "case %d" % i)

    def test_equal_but_not_identical_values_are_equal(self):
        n = 8
        old = [["a"] * n, ["text"] * n, ["winBg"] * n, [0] * n]
        new = [list(x) for x in old]
        new[0][3] = "".join(["a"])          # equal, distinct object (maybe)
        new[1][4] = "te" + "xt".lower()
        new[3][5] = int("0")
        self.assertEqual(_rust(4, 2, old, new, bytearray(n), bytearray(n))[1], bytes(n))

    def test_other_value_types_compare_with_eq(self):
        n = 6
        old = [["a"] * n, [(1, 2)] * n, ["b"] * n, [0] * n]
        new = [list(x) for x in old]
        new[1][2] = (1, 2)
        new[1][4] = (9, 9)
        got = _rust(3, 2, old, new, bytearray(n), bytearray(n))
        self.assertEqual(got, ([3], b"\x00\x00\x00\x00\x01\x00"))

    def test_declines_what_it_cannot_take(self):
        n = 4
        lists = [["a"] * n, ["t"] * n, ["b"] * n, [0] * n]
        snap = [list(x) for x in lists]
        d, d0 = bytearray(n), bytearray(n)
        self.assertIsNone(core.settle_rows(*[tuple(x) for x in lists], *snap, d, d0, 2, 2))
        self.assertIsNone(core.settle_rows(*lists, *snap, d, bytes(d0), 2, 2))
        self.assertIsNone(core.settle_rows(*lists, *snap, d, d, 2, 2))
        self.assertIsNone(core.settle_rows(*lists, *snap, d, d0, 3, 2))

    def test_app_uses_the_kernel_when_active(self):
        from console_ui import _accel
        if _accel.core is None:
            self.skipTest("CONUI_CORE=py")
        calls = []
        real = _accel.core

        class Spy:
            CORE_ABI = real.CORE_ABI

            @staticmethod
            def settle_rows(*a):
                calls.append(1)
                return real.settle_rows(*a)

        _accel.core = Spy
        try:
            n = 12
            old = [["a"] * n, ["t"] * n, ["b"] * n, [0] * n]
            new = [list(x) for x in old]
            new[0][7] = "z"
            s = Cells(4, 3, *new, bytearray(n))
            self.assertEqual(App._settle_dirty(s, *old, bytearray(n)), [4])
        finally:
            _accel.core = real
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
