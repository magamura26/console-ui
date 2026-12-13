"""
The system monitor page: steps of the clock change the figures, the
process table keeps the chosen order (and its selection) across steps,
the sort follows the segmented control, the keys and a click on a title,
and kill removes a process only after ``confirm`` says yes.

Headless: nothing reaches a terminal. ``app.clock`` is a fake clock and
``app.confirm`` is replaced, so no modal loop runs.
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
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import monitor  # noqa: E402

SIZE = (100, 30)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _build(cols=SIZE[0], rows=SIZE[1]):
    app = demo.build(cols, rows, static=True, page="monitor")
    clock = Clock()
    app.clock = clock
    return app, app.pm.current, clock


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _steps(app, clock, n=1):
    for _ in range(n):
        clock.now += monitor.STEP
        app.on_tick()


def _column(page, col):
    return [row[col] for row in page.table.rows]


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


class MonitorTests(_Base):
    def test_ticks_change_the_values(self):
        app, page, clock = _build()
        before = (_frame(app).text(), [list(s.values) for s in page.sparks],
                  page.g_mem.value, list(page.net.series[0]), _column(page, 3))
        for _ in range(10):
            app.on_tick()                                 # no time: nothing moves
        self.assertEqual(_frame(app).text(), before[0])
        _steps(app, clock, 3)
        self.assertEqual(page.state["steps"], 3)
        self.assertNotEqual([list(s.values) for s in page.sparks], before[1])
        self.assertNotEqual(page.g_mem.value, before[2])
        self.assertNotEqual(list(page.net.series[0]), before[3])
        self.assertNotEqual(_column(page, 3), before[4])
        self.assertNotEqual(_frame(app).text(), before[0])

    def test_the_sort_order_holds_across_ticks(self):
        app, page, clock = _build()
        for i, (key, col) in enumerate(monitor.SORTS):
            page.sort_seg.select(i, app)
            for _ in range(4):
                _steps(app, clock)
                values = _column(page, col)
                if key == "name":
                    values = [v.lower() for v in values]
                want = sorted(values, reverse=page.state["desc"])
                self.assertEqual(values, want, key)
                self.assertEqual(page.table.sort_col, col)

    def test_the_selection_stays_on_its_process(self):
        app, page, clock = _build()
        monitor.focus(app, page.table)
        app._dispatch("DOWN")
        app._dispatch("DOWN")
        pid = page.table.selected_row()[0]
        _steps(app, clock, 6)
        self.assertEqual(page.table.selected_row()[0], pid)

    def test_keys_change_the_sort(self):
        app, page, clock = _build()
        monitor.focus(app, page.table)
        self.assertEqual(page.sort_key(), (3, True))      # CPU, busiest first
        app._dispatch(">")
        self.assertEqual(page.sort_key(), (4, True))      # memory
        self.assertEqual(page.sort_seg.sel, 1)
        app._dispatch("s")
        self.assertEqual(page.sort_key(), (4, False))
        mem = _column(page, 4)
        self.assertEqual(mem, sorted(mem))
        app._dispatch("<")
        self.assertEqual(page.sort_key()[0], 3)

    def test_a_click_on_a_title_sorts_and_holds(self):
        app, page, clock = _build()
        page.table.sort_by(0)                             # what a title click does
        app.on_tick()
        self.assertEqual(page.sort_key(), (0, False))
        self.assertEqual(page.sort_seg.sel, 2)
        _steps(app, clock, 2)
        pids = _column(page, 0)
        self.assertEqual(pids, sorted(pids))

    def test_kill_asks_first_and_removes_the_process(self):
        app, page, clock = _build()
        asked = []
        app.confirm = lambda title, text, **kw: asked.append(text) or False
        row = page.table.selected_row()
        n = len(page.table.rows)
        monitor.focus(app, page.table)
        app._dispatch("k")
        self.assertEqual(len(asked), 1)
        self.assertIn(str(row[0]), asked[0])
        self.assertEqual(len(page.table.rows), n)         # said no
        app.confirm = lambda title, text, **kw: True
        app._dispatch("DELETE")
        self.assertEqual(len(page.table.rows), n - 1)
        self.assertNotIn(row[0], _column(page, 0))
        _steps(app, clock, 3)                             # and it stays gone
        self.assertNotIn(row[0], _column(page, 0))
        self.assertTrue(any(tt[1] == "warning" for tt in app._toasts))

    def test_it_fits_at_every_size(self):
        for size in ((140, 40), (100, 30), (80, 24)):
            with self.subTest(size=size):
                app, page, clock = _build(*size)
                _steps(app, clock, 2)
                _frame(app)
                self.assertEqual(check.bounds_problems(app), [])

    def test_state_survives_a_remount(self):
        app, page, clock = _build()
        page.sort_seg.select(3, app)
        _steps(app, clock, 2)
        app.pm.refresh()
        _frame(app)
        self.assertEqual(page.sort_seg.sel, 3)
        self.assertEqual(page.state["steps"], 2)
        self.assertEqual(page.table.sort_col, 1)


if __name__ == "__main__":
    unittest.main()
