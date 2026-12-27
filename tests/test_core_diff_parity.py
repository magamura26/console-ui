"""The Rust line diff (``console_ui_core.line_opcodes``) against the Python
one (``widgets_diff._line_opcodes_py``, the reference).

Two diffs of the same texts can both be right and match different lines, so
the opcodes are not compared one by one. For every input:

* both results cover ``a`` and ``b`` in order, their ``equal`` parts are
  equal and applying them to ``a`` gives ``b``;
* the Rust result changes no more lines than the Python one, and on inputs
  small enough for the plain table it changes exactly the fewest possible.

Input: random lines from few and many kinds, edited copies, repeated blocks
and other worst cases, on both sides of the size from which the Python code
uses anchors. Whatever ``CONUI_CORE`` says, both sides run here; skipped when
the extension is not built or has no diff kernel (an older wheel with the
same CORE_ABI).

``CONUI_DIFF_FUZZ`` is the number of random pairs (default 400).
"""
import os
import random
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

from console_ui import _accel  # noqa: E402
from console_ui import widgets_diff as W  # noqa: E402

try:
    import console_ui_core as kernel
except ImportError:
    kernel = None
if kernel is not None and (getattr(kernel, "line_opcodes", None) is None
                           or getattr(kernel, "CORE_ABI", None) != _accel.CORE_ABI):
    kernel = None

PAIRS = int(os.environ.get("CONUI_DIFF_FUZZ", "400"))


def fewest(a, b):
    """Lines of a shortest edit script, by the plain quadratic table."""
    row = [0] * (len(b) + 1)
    for x in a:
        diag = 0
        for j, y in enumerate(b):
            up = row[j + 1]
            row[j + 1] = diag + 1 if x == y else max(up, row[j])
            diag = up
    return len(a) + len(b) - 2 * row[-1]


def edited(rnd, a, count, new):
    """A copy of ``a`` with ``count`` random edits; ``new(k)`` makes a line."""
    b = list(a)
    for k in range(count):
        op = rnd.choice("rdim")
        p = rnd.randrange(len(b) + 1)
        n = rnd.randint(1, 5)
        if op == "r":
            b[p:p + n] = [new(k)] * n
        elif op == "d":
            del b[p:p + n]
        elif op == "i":
            b[p:p] = [new(k) for _ in range(n)]
        else:                                   # a block moves
            block = b[p:p + n]
            del b[p:p + n]
            q = rnd.randrange(len(b) + 1)
            b[q:q] = block
    return b


class Base(unittest.TestCase):
    def changed(self, a, b, ops):
        """Check ``ops`` against the texts; the number of changed lines."""
        self.assertIs(type(ops), list)
        i = j = count = 0
        out = []
        last = None
        for op in ops:
            self.assertIs(type(op), tuple)
            tag, i1, i2, j1, j2 = op
            self.assertEqual((i1, j1), (i, j))
            di, dj = i2 - i1, j2 - j1
            if tag == "equal":
                self.assertTrue(di > 0)
                self.assertEqual(a[i1:i2], b[j1:j2])
                out.extend(a[i1:i2])
            else:
                self.assertEqual(tag, {(True, True): "replace", (True, False): "delete",
                                       (False, True): "insert"}[(di > 0, dj > 0)])
                out.extend(b[j1:j2])
                count += di + dj
            self.assertNotEqual(last, tag == "equal")       # neighbours are merged
            last = tag == "equal"
            i, j = i2, j2
        self.assertEqual((i, j), (len(a), len(b)))
        self.assertEqual(out, b)
        return count

    def compare(self, a, b, exact=False):
        rust = self.changed(a, b, kernel.line_opcodes(a, b))
        py = self.changed(a, b, W._line_opcodes_py(a, b))
        self.assertLessEqual(rust, py)
        if exact:
            self.assertEqual(rust, fewest(a, b))


@unittest.skipIf(kernel is None, "console_ui_core with line_opcodes is not built")
class Differential(Base):
    def test_random_small(self):
        rnd = random.Random(11)
        for k in range(PAIRS):
            kinds = rnd.choice((1, 2, 3, 10, 60))

            def line(_k=0):
                return "l%d" % rnd.randrange(kinds)
            a = [line() for _ in range(rnd.randint(0, 60))]
            if k % 2:
                b = [line() for _ in range(rnd.randint(0, 60))]
            else:
                b = edited(rnd, a, rnd.randint(0, 8), line)
            with self.subTest(a=a, b=b):
                self.compare(a, b, exact=True)

    def test_random_with_anchors(self):
        # past widgets_diff._ANCHOR_MIN lines, some of them unique
        rnd = random.Random(12)
        for _ in range(max(1, PAIRS // 20)):
            n = rnd.randint(800, 2500)
            share = rnd.choice((0.02, 0.3, 0.8))
            a = ["r%d" % rnd.randrange(30) if rnd.random() < share else "u%d" % i
                 for i in range(n)]
            b = edited(rnd, a, rnd.randint(0, 120), lambda k: rnd.choice(("", "new %d" % k, "r1")))
            self.compare(a, b)

    def test_no_unique_line(self):
        rnd = random.Random(13)
        for kinds, n in ((2, 900), (20, 1600), (300, 1600)):
            a = ["l%d" % rnd.randrange(kinds) for _ in range(n)]
            b = ["l%d" % rnd.randrange(kinds) for _ in range(n)]
            self.compare(a, b)

    def test_worst_cases(self):
        two = ["x", "y"] * 400
        many = ["n%d" % i for i in range(800)]
        for a, b in (([], []), (two, []), ([], two), (two, two), (two, two[::-1]),
                     (["x"] * 800, two), (two, ["y", "y"]), (["y", "x", "y"], two),
                     (many, many[::-1]), (many, many[400:] + many[:400]),
                     (many, ["z%d" % i for i in range(800)]),
                     (["x"] * 700, ["x"] * 801), (two + many, many + two)):
            self.compare(a, b, exact=len(a) * len(b) <= 640000)

    def test_changes_on_one_side_only(self):
        for n, every in ((6000, 1), (6000, 10)):
            a = ["line %d" % i for i in range(n)]
            for new in ("", "new %d"):
                b = []
                for i, line in enumerate(a):
                    b.append(line)
                    if i % every == every - 1:
                        b.append(new % i if new else new)
                for x, y in ((a, b), (b, a), (a + [""], b + [""])):
                    self.compare(x, y)
                    self.assertEqual(self.changed(x, y, kernel.line_opcodes(x, y)), n // every)

    def test_long_input_without_unique_lines(self):
        # 3.6e9 pairs of lines: past the exact cuts, and hours for difflib
        rnd = random.Random(14)
        a = ["l%d" % rnd.randrange(20) for _ in range(60000)]
        b = ["l%d" % rnd.randrange(20) for _ in range(60000)]
        self.assertLess(self.changed(a, b, kernel.line_opcodes(a, b)), 84000)

    def test_clean_edits_give_the_same_opcodes(self):
        a = ["line %d" % i for i in range(3000)]
        b = list(a)
        for i in range(10, 3000, 150):
            b[i] = "changed"
        del b[500:510]
        b[1000:1000] = ["new %d" % i for i in range(7)]
        self.assertEqual(kernel.line_opcodes(a, b), W._line_opcodes_py(a, b))


@unittest.skipIf(kernel is None, "console_ui_core with line_opcodes is not built")
class Lines(Base):
    def test_equality_is_that_of_str(self):
        # one, two and four bytes a character, NULs, lone surrogates; equal
        # lines are different objects
        pool = ["", "a", "\x00", "a\x00", "\xe9", "e\u0301", "\u4e2d", "a\u4e2d", "\U0001F600",
                "\ud83d\ude00", "\ud83d", "\u6161", "aa", "\uffff", "\U0010FFFF"]
        for x in pool:
            for y in pool:
                ops = kernel.line_opcodes([x + "-"], ["%s-" % y])
                self.assertEqual(ops[0][0], "equal" if x == y else "replace", (x, y))
        rnd = random.Random(15)
        for _ in range(50):
            a = [rnd.choice(pool) for _ in range(40)]
            b = [rnd.choice(pool) for _ in range(40)]
            self.compare(a, b, exact=True)

    def test_other_arguments_go_to_python(self):
        class Str(str):
            def __eq__(self, other):
                return True
            __hash__ = str.__hash__

        class List(list):
            pass

        for a, b in ((("a",), ["a"]), (["a"], ("a",)), ([1], ["a"]), (["a"], [b"a"]),
                     ([Str("a")], ["a"]), (List(["a"]), ["a"]), ("ab", "ab"), (None, None)):
            self.assertIsNone(kernel.line_opcodes(a, b), (a, b))
        saved, W._core = W._core, kernel
        try:
            for a, b in ((("a", "b"), ("a", "c")), ([1, 2], [1, 3])):
                self.assertEqual(W.line_opcodes(a, b), [("equal", 0, 1, 0, 1), ("replace", 1, 2, 1, 2)])
        finally:
            W._core = saved


class Fake(object):
    """An accelerator with, or without, the kernel."""


class Choice(unittest.TestCase):
    def setUp(self):
        self.saved = W._core

    def tearDown(self):
        W._core = self.saved

    def test_backend(self):
        self.assertIs(W._core, _accel.core)

    def test_kernel_is_used_when_there(self):
        W._core = Fake()
        W._core.line_opcodes = lambda a, b: [("kernel", a, b)]
        self.assertEqual(W.line_opcodes(["a"], ["b"]), [("kernel", ["a"], ["b"])])

    def test_python_without_it(self):
        want = [("replace", 0, 1, 0, 1)]
        for core in (None, Fake()):                 # none, or an older wheel
            W._core = core
            self.assertEqual(W.line_opcodes(["a"], ["b"]), want)
        W._core = Fake()
        W._core.line_opcodes = lambda a, b: None    # the kernel hands it back
        self.assertEqual(W.line_opcodes(["a"], ["b"]), want)

    def test_python_when_the_kernel_raises(self):
        def fail(exc):
            def line_opcodes(a, b):
                raise exc
            return line_opcodes
        W._core = Fake()
        for exc in (MemoryError(), RuntimeError("x")):
            W._core.line_opcodes = fail(exc)
            self.assertEqual(W.line_opcodes(["a"], ["b"]), [("replace", 0, 1, 0, 1)])
        W._core.line_opcodes = fail(KeyboardInterrupt())        # not an Exception
        self.assertRaises(KeyboardInterrupt, W.line_opcodes, ["a"], ["b"])


if __name__ == "__main__":
    unittest.main()
