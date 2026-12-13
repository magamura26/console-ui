"""
The demo at rest (``DemoApp.idle_repaint = "auto"``): every page and Home
run the real loop (``App.run``) on the tour recorder's transport and made-up
clock. A live page keeps writing frames; a still page writes nothing and
composes nothing while nobody touches it. The caret still blinks and the
screensaver still starts on a still page.

Nothing sleeps and nothing reaches a terminal.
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
from demo import tour  # noqa: E402
from demo.app import DemoApp  # noqa: E402

SIZE = (100, 30)
#: Seconds of the made-up clock before the count starts (entrance effects end).
WARM = 2.0
#: Seconds counted.
SECS = 3.0
#: The pages that move by themselves. Every other page stands still.
LIVE = frozenset(("home", "charts", "pictures", "backup", "logs", "monitor", "desktop",
                  "glass", "inception", "morph", "scene", "bigtype", "race", "walk"))
#: Still pages that compose now and then while nothing on screen moves:
#: page id -> most frames composed per second. The data grid's market steps
#: twice a second on its own tab (its tables are written, so a frame is
#: composed, and nothing visible changes).
BUSY = {"datagrid": 2.0}


def idle_run(page_id, live_app=False, idle_seconds=None, caret_blink=0.0, secs=SECS):
    """Run ``page_id`` untouched for ``WARM + secs`` seconds of a made-up
    clock. Returns ``(app, bytes written, frames composed)`` after ``WARM``.
    ``live_app``: neither static nor recording (the screensaver may show)."""
    clock = tour._Clock()
    cols, rows = SIZE
    app = demo.build(cols, rows, static=True, page=page_id)
    tp = tour.CastTransport(cols, rows, clock)
    app.transport = tp
    app.static = False
    app.recording = not live_app
    app.idle_seconds = idle_seconds
    app.caret_blink = caret_blink
    app.clock = clock
    app.EOF_EMPTY_BATCHES = float("inf")
    app.pm.refresh()
    seen = {"mark": None, "composed": 0}
    compose = app._compose

    def counted(*args, **kw):
        if seen["mark"] is not None and not tp.closing:     # not the Esc that ends the run
            seen["composed"] += 1
        return compose(*args, **kw)

    app._compose = counted

    def each_pass(t):
        if seen["mark"] is None and clock.t >= WARM:
            seen["mark"] = len(t.frames)
        if clock.t >= WARM + secs and not t.closing:
            t.closing = True
            app.quit()

    tp.each_pass = each_pass
    with tour._made_up_time(clock):
        app.run()
    after = [s for t, s in tp.frames[seen["mark"]:] if t <= WARM + secs]
    return app, sum(len(s.encode("utf-8")) for s in after), seen["composed"]


class IdleTests(unittest.TestCase):
    def test_the_demo_paints_only_what_changed(self):
        self.assertEqual(DemoApp.idle_repaint, "auto")

    def test_live_pages_change_and_still_pages_write_nothing(self):
        ids = ["home"] + list(demo.registry.discover().ids())
        for page_id in ids:
            with self.subTest(page=page_id):
                _app, nbytes, composed = idle_run(page_id)
                if page_id in LIVE:
                    self.assertGreater(nbytes, 0)
                else:
                    self.assertEqual(nbytes, 0)
                    self.assertLessEqual(composed, BUSY.get(page_id, 0.0) * SECS + 1e-9)

    def test_the_caret_still_blinks_on_a_still_page(self):
        _app, nbytes, composed = idle_run("inputs", caret_blink=0.5)
        self.assertGreater(nbytes, 0)
        # about one frame per flip, not one per tick
        self.assertLessEqual(composed, int(SECS / 0.5) + 2)
        _app, nbytes, _composed = idle_run("inputs")
        self.assertEqual(nbytes, 0)

    def test_the_screensaver_starts_on_a_still_page(self):
        app, nbytes, composed = idle_run("layout", live_app=True, idle_seconds=1.0)
        self.assertIsNotNone(app.saver)
        self.assertTrue(app.saver.showing)
        self.assertGreater(nbytes, 0)
        self.assertGreater(composed, 0)

    def test_idle_repaint_true_restores_a_frame_per_tick(self):
        class Always(DemoApp):
            idle_repaint = True

        old = demo.DemoApp
        try:
            demo.DemoApp = Always
            _app, nbytes, composed = idle_run("layout")
        finally:
            demo.DemoApp = old
        self.assertEqual(nbytes, 0)         # nothing changed: nothing written
        self.assertGreater(composed, 0)     # but every tick composes


if __name__ == "__main__":
    unittest.main()
