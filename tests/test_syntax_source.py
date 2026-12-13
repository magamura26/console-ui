"""
LineSourceHighlighter of console_ui.syntax: a 100 000-line
synthetic Python source behind get_line/line_count (calls counted): warm
screen time and reads, cold jump to the end (approximate) and the exact
result after refine, memory with the default window, follow-mode appends,
a shrinking source and editor-style inserts. Timings are printed (run with
-s) and asserted with generous bounds.
"""
import os
import sys
import time
import tracemalloc
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import syntax  # noqa: E402
from console_ui.syntax import engine  # noqa: E402
from console_ui.syntax.source import LineSourceHighlighter  # noqa: E402

N = 100000
SCREEN = 60
# a block of 10 lines; lines 1-3 of each block are inside a docstring
BLOCK = [
    "def func_%d(alpha, beta=None):",
    '    """Docstring of function %d, which spans',
    "    several lines; 'quotes' and # hashes are text here %d",
    '    """',
    "    total = alpha + %d  # a trailing comment",
    "    label = 'value %d' if beta else \"other\"",
    "    return total * 2.5",
    "",
    "class Holder%d(object):",
    "    items = [1, 2, 3]  # %d",
]


def make_lines(n):
    out = []
    for i in range(n):
        tpl = BLOCK[i % 10]
        out.append(tpl % ((i,) * tpl.count("%d")))
    return out


class Source(object):
    """A line-indexed source that is not a list; counts reads."""

    def __init__(self, lines):
        self.lines = lines
        self.reads = 0

    def get_line(self, i):
        self.reads += 1
        return self.lines[i]

    def line_count(self):
        return len(self.lines)


_LINES = None


def big_lines():
    global _LINES
    if _LINES is None:
        _LINES = make_lines(N)
    return _LINES


def reference(lines, first, n):
    """Exact spans of lines[first:first+n] from a full top-down pass."""
    lang = syntax.get_language("python")
    state = engine.root_state(lang)
    for i in range(first):
        _, state = engine.tokenize_line(lang, lines[i], state)
    out = []
    for i in range(first, min(len(lines), first + n)):
        spans, state = engine.tokenize_line(lang, lines[i], state)
        out.append(spans)
    return out


def ms(t0):
    return (time.perf_counter() - t0) * 1000.0


def report(name, value, unit="ms"):
    sys.stdout.write("\n[E3] %s: %.3f %s" % (name, value, unit))
    sys.stdout.flush()


class BigSourceTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.lines = big_lines()
        cls.lang = syntax.get_language("python")
        # the end screen starts inside a docstring (block line 2)
        cls.first = N - SCREEN - 8
        assert cls.first % 10 == 2
        cls.ref_end = reference(cls.lines, cls.first, SCREEN)

    def test_lazy_export(self):
        self.assertIs(syntax.LineSourceHighlighter, LineSourceHighlighter)

    def test_cold_jump_then_refine_to_exact(self):
        src = Source(self.lines)
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
        t0 = time.perf_counter()
        approx = hl.visible(self.first, SCREEN)
        cold = ms(t0)
        report("cold jump to the end (approximate screen)", cold)
        report("cold jump get_line calls", src.reads, "calls")
        self.assertTrue(hl.approximate)
        self.assertEqual(len(approx), SCREEN)
        # the guessed root state is wrong inside the docstring
        self.assertNotEqual(approx, self.ref_end)
        self.assertLessEqual(src.reads, SCREEN + hl.resync_scan)
        self.assertLess(cold, 50.0)

        refined = []
        hl.on_refined = lambda: refined.append(1)
        src.reads = 0
        t0 = time.perf_counter()
        done = hl.refine(ms=60000)
        total = ms(t0)
        report("refine to exact (walk of %d lines)" % self.first, total)
        report("refine get_line calls", src.reads, "calls")
        self.assertTrue(done)
        self.assertEqual(refined, [1])
        self.assertFalse(hl.approximate)
        # the walk reads each line before the end of the screen once
        self.assertLessEqual(src.reads, self.first + SCREEN)

        src.reads = 0
        t0 = time.perf_counter()
        exact = hl.visible(self.first, SCREEN)
        report("first exact screen after refine", ms(t0))
        self.assertEqual(exact, self.ref_end)
        self.assertEqual(src.reads, SCREEN)

    def test_refine_in_slices_without_app(self):
        src = Source(self.lines)
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count,
                                   budget_ms=2.0)
        hl.visible(self.first, SCREEN)
        self.assertTrue(hl.approximate)
        calls = 0
        t0 = time.perf_counter()
        while hl.approximate and calls < 100000:
            hl._last_slice = 0.0          # skip the rate limit between screens
            hl.visible(self.first, SCREEN)
            calls += 1
        report("refine through visible() slices: screens", calls, "calls")
        report("refine through visible() slices: total", ms(t0))
        self.assertFalse(hl.approximate)
        self.assertEqual(hl.visible(self.first, SCREEN), self.ref_end)

    def test_idle_refine_through_app(self):
        timers = []

        class Timer(object):
            def cancel(self):
                pass

        class App(object):
            invalidated = 0

            def call_later(self, delay, fn):
                timers.append(fn)
                return Timer()

            def invalidate(self):
                App.invalidated += 1

        src = Source(self.lines)
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count,
                                   app=App())
        hl.visible(self.first, SCREEN)
        self.assertTrue(hl.approximate)
        self.assertTrue(timers)
        while timers:
            timers.pop(0)()
        self.assertFalse(hl.approximate)
        self.assertEqual(App.invalidated, 1)
        self.assertEqual(hl.visible(self.first, SCREEN), self.ref_end)

    def test_warm_screen_and_memory(self):
        src = Source(self.lines)
        tracemalloc.start()
        try:
            base = tracemalloc.get_traced_memory()[0]
            hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
            hl.visible(self.first, SCREEN)
            hl.refine(ms=60000)
            hl.visible(self.first, SCREEN)
            mem = tracemalloc.get_traced_memory()[0] - base
        finally:
            tracemalloc.stop()
        report("highlighter memory, %d lines, window %d (states for all lines)"
               % (N, hl.window), mem / 1e6, "MB")
        self.assertLess(mem, 3e6)

        # warm cache: the same screen again
        times = []
        for _ in range(30):
            src.reads = 0
            t0 = time.perf_counter()
            rows = hl.visible(self.first, SCREEN)
            times.append(ms(t0))
            self.assertEqual(src.reads, SCREEN)
        self.assertEqual(rows, self.ref_end)
        times.sort()
        report("warm screen, cached spans (60 lines) min/median",
               times[0], "ms / %.3f ms" % times[len(times) // 2])
        self.assertLess(times[len(times) // 2], 10.0)

        # warm checkpoints: states known, spans of this screen never made
        times = []
        for k in range(30):
            first = 1000 + k * 3001
            src.reads = 0
            t0 = time.perf_counter()
            rows = hl.visible(first, SCREEN)
            times.append(ms(t0))
            self.assertEqual(src.reads, SCREEN)
            self.assertFalse(hl.approximate)
        self.assertEqual(rows, reference(self.lines, first, SCREEN))
        times.sort()
        report("warm screen, known states, new spans (60 lines) min/median",
               times[0], "ms / %.3f ms" % times[len(times) // 2])
        self.assertLess(times[len(times) // 2], 20.0)
        # the span cache stays bounded by the window
        self.assertLessEqual(len(hl._cache), hl.window + (hl.window >> 2))

    def test_screen_near_the_top_reads_only_up_to_it(self):
        src = Source(self.lines)
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
        hl.visible(500, SCREEN)
        hl.refine(ms=60000)     # the walk may outlast budget_ms on a slow box
        rows = hl.visible(500, SCREEN)
        self.assertFalse(hl.approximate)
        self.assertEqual(rows, reference(self.lines, 500, SCREEN))
        # walk once to the screen (+ an approximate screen if over budget)
        self.assertLessEqual(src.reads, 500 + 3 * SCREEN)

    def test_clipping(self):
        src = Source(self.lines)
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
        self.assertEqual(len(hl.visible(N - 10, SCREEN)), 10)
        self.assertEqual(hl.visible(N + 5, SCREEN), [])
        self.assertEqual(len(hl.visible(-3, 5)), 5)
        self.assertEqual(hl.visible(0, 0), [])


class FollowTest(unittest.TestCase):

    def setUp(self):
        self.lang = syntax.get_language("python")

    def test_follow_append(self):
        src = Source(make_lines(1000))
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count,
                                   follow=True)
        top = len(src.lines) - SCREEN
        hl.visible(top, SCREEN)
        hl.refine(ms=60000)     # the first walk may outlast budget_ms
        self.assertFalse(hl.approximate)
        self.assertEqual(hl.visible(top, SCREEN),
                         reference(src.lines, top, SCREEN))
        # the last line grows (it had no newline yet) and lines are appended,
        # one of which opens a string that runs to the end
        src.lines[-1] += "  # grown"
        src.lines.extend(["x = 1", '"""open', "still string 'q'", "y = 2"])
        before = hl.tokenized
        src.reads = 0
        top = len(src.lines) - SCREEN
        rows = hl.visible(top, SCREEN)
        self.assertEqual(rows, reference(src.lines, top, SCREEN))
        # only the grown last line and the new ones are tokenized
        self.assertLessEqual(hl.tokenized - before, 5)
        self.assertEqual(src.reads, SCREEN)
        self.assertFalse(hl.appended())

    def test_explicit_appended_without_follow(self):
        src = Source(make_lines(100))
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
        hl.visible(40, SCREEN)
        src.lines.extend(['s = """', "text", '"""', "z = 3"])
        self.assertTrue(hl.appended())
        self.assertEqual(hl.visible(44, SCREEN),
                         reference(src.lines, 44, SCREEN))

    def test_append_to_empty_source(self):
        src = Source([])
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count,
                                   follow=True)
        self.assertEqual(hl.visible(0, SCREEN), [])
        src.lines.extend(make_lines(25))
        self.assertEqual(hl.visible(0, SCREEN), reference(src.lines, 0, SCREEN))

    def test_shrunk_source_resets(self):
        src = Source(make_lines(300))
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count,
                                   follow=True)
        hl.visible(240, SCREEN)
        src.lines[:] = make_lines(50)[::-1]       # rotated: new content
        self.assertEqual(hl.visible(0, SCREEN), reference(src.lines, 0, SCREEN))

    def test_editor_style_insert_and_delete(self):
        src = Source(make_lines(2000))
        hl = LineSourceHighlighter(self.lang, src.get_line, src.line_count)
        hl.visible(1900, SCREEN)
        # insert an opening triple quote at line 1500, then delete it
        # (a walk over budget_ms may give an approximate screen first)
        src.lines.insert(1500, '"""')
        hl.invalidate(1500)
        hl.visible(1900, SCREEN)
        hl.refine(ms=60000)
        self.assertEqual(hl.visible(1900, SCREEN),
                         reference(src.lines, 1900, SCREEN))
        del src.lines[1500]
        hl.invalidate(1500)
        hl.visible(1900, SCREEN)
        hl.refine(ms=60000)
        self.assertEqual(hl.visible(1900, SCREEN),
                         reference(src.lines, 1900, SCREEN))


if __name__ == "__main__":
    unittest.main()
