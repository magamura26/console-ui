"""
The charts page: a tick moves every chart, the live switch stops them, the
data source switch changes the lines, and the canvas takes a drawing from
the mouse (left draws, right erases) that survives a remount.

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

SIZE = (100, 30)


class Clock:
    def __init__(self):
        self.now = 50.0

    def __call__(self):
        return self.now


class ChartsTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(*SIZE, static=False, page="charts")
        self.clock = Clock()
        self.app.clock = self.clock
        self.page = self.app.pm.current
        Harness(self.app, size=SIZE).frame()

    def _tick(self, dt=0.3):
        self.clock.now += dt
        self.page.tick(self.app, self.clock.now)

    def test_a_tick_changes_the_charts_and_pausing_stops_them(self):
        self._tick()
        before = [list(s) for s in self.page.line.series]
        bars = [list(g) for g in self.page.bars.series]
        self._tick()
        self.assertNotEqual(self.page.line.series, before)
        self.assertNotEqual(self.page.bars.series, bars)
        self.page.live.on = False
        self._tick()
        held = [list(s) for s in self.page.line.series]
        self._tick()
        self.assertEqual(self.page.line.series, held)

    def test_each_source_gives_other_lines(self):
        seen = []
        for idx in range(3):
            self.page.source.select(idx, self.app)
            seen.append([list(s) for s in self.page.line.series])
            self.assertEqual(len(seen[-1]), 3)
        self.assertNotEqual(seen[0], seen[1])
        self.assertNotEqual(seen[1], seen[2])

    def test_the_mouse_draws_and_erases_on_the_canvas(self):
        canvas = self.page.draw
        x, y = canvas.x + 2, canvas.y + 1
        self.app._dispatch(("MOUSE_DOWN", x, y, 0))
        self.app._dispatch(("MOUSE_DRAG", x + 8, y + 2, 0))
        self.app._dispatch(("MOUSE_UP", x + 8, y + 2, 0))
        self.assertGreater(len(canvas.cells), 5)
        drawn = len(canvas.cells)
        self.app._dispatch(("MOUSE_DOWN", x + 4, y + 1, 2))
        self.app._dispatch(("MOUSE_UP", x + 4, y + 1, 2))
        self.assertLess(len(canvas.cells), drawn)
        # the drawing lives in the page state: a remount keeps it
        kept = dict(canvas.cells)
        self.app.pm.refresh()
        self.assertEqual(self.app.pm.current.draw.cells, kept)
        self.app.pm.current._clear(self.app)
        self.assertEqual(self.app.pm.current.draw.cells, {})

    def test_the_static_first_frame_is_stable(self):
        a = demo.build(*SIZE, static=True, page="charts")
        b = demo.build(*SIZE, static=True, page="charts")
        self.assertEqual(Harness(a, size=SIZE).frame().text(),
                         Harness(b, size=SIZE).frame().text())


if __name__ == "__main__":
    unittest.main()
