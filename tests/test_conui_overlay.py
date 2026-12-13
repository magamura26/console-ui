"""LoadingOverlay and App.loading."""
import os
import sys
import threading
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Button, ListBox  # noqa: E402
from console_ui.widgets_overlay import LoadingOverlay  # noqa: E402


def make(tick=None):
    app = App(transport=PipeTransport(80, 24), cols=80, rows=24)
    app.tick_interval = tick
    return app


def counting(app):
    n = [0]
    orig = app._ingest

    def ingest(events, t0):
        n[0] += 1
        return orig(events, t0)
    app._ingest = ingest
    return n


class OverlayTests(unittest.TestCase):
    def test_blocks_keys_and_mouse_of_the_covered_widget(self):
        app = make()
        lb = app.add(ListBox(2, 2, ["a", "b", "c"], w=20, h=6))
        picked = []
        lb.on_select = lambda i, a: picked.append(i)
        h = app.loading(lb, "Busy")
        app._dispatch("DOWN")
        self.assertEqual(lb.sel, 0)
        app._dispatch(("MOUSE_DOWN", 5, 4, 0))
        app._dispatch(("MOUSE_UP", 5, 4, 0))
        self.assertEqual(lb.sel, 0)
        self.assertIs(app._hit_test(5, 4), h.overlay)
        h.close()
        app._dispatch("DOWN")
        self.assertEqual(lb.sel, 1)

    def test_target_covers_only_its_rect(self):
        app = make()
        lb = app.add(ListBox(2, 2, ["a", "b"], w=10, h=4))
        other = app.add(Button(40, 10, "Go"))
        h = app.loading(lb)
        app.repaint()
        ov = h.overlay
        self.assertEqual((ov.x, ov.y, ov.w, ov.h), (2, 2, 10, 4))
        self.assertIs(app._hit_test(41, 10), other)
        h.close()

    def test_page_overlay_covers_page_rect(self):
        app = make()
        app.add(Button(3, 3, "Go"))
        h = app.loading(text="Wait")
        app.repaint()
        self.assertEqual((h.overlay.x, h.overlay.y, h.overlay.w, h.overlay.h),
                         app.page_rect())
        h.close()
        self.assertNotIn(h.overlay, app.widgets)
        self.assertEqual(app._blockers, [])

    def test_esc_cancels_only_with_on_cancel(self):
        app = make()
        app.add(Button(3, 3, "Go"))
        got = []
        h = app.loading(on_cancel=lambda a: got.append("x"))
        app._dispatch("ESCAPE")
        app._dispatch("a")
        self.assertEqual(got, ["x"])
        h.close()
        h2 = app.loading()
        app._dispatch("ESCAPE")
        self.assertEqual(got, ["x"])
        self.assertIn(h2.overlay, app.widgets)
        h2.close()

    def test_quit_key_goes_through(self):
        app = make()
        app.loading()
        app._dispatch(app.quit_key)
        self.assertFalse(app._running)

    def test_draws_dimmed_layer_message_and_progress(self):
        app = make()
        app.add(ListBox(2, 2, ["alpha", "beta"], w=20, h=6))
        h = app.loading(text="Fetching", progress=0.5, on_cancel=lambda a: None)
        app.repaint()
        rows = ["".join(app.screen.ch[app.screen._i(0, y):app.screen._i(79, y) + 1])
                for y in range(24)]
        text = "\n".join(rows)
        self.assertIn("Fetching", text)
        self.assertIn("50%", text)
        h.update(progress=1.0, text="Done")
        app.repaint()
        rows = ["".join(app.screen.ch[app.screen._i(0, y):app.screen._i(79, y) + 1])
                for y in range(24)]
        self.assertIn("100%", "\n".join(rows))
        h.close()

    def test_spinner_frames_only_while_shown_and_no_passes_after_close(self):
        app = make(tick=None)
        app.add(ListBox(2, 2, ["a"], w=10, h=3))
        n = counting(app)
        m = {}
        h = [None]

        def show():
            h[0] = app.loading(text="x")

        def close():
            m["frames"] = h[0].overlay.steps
            m["shown_passes"] = n[0] - m["p0"]
            h[0].close()

        def mark0():
            m["p0"] = n[0]

        def mark1():
            m["p1"] = n[0]

        def after():
            m["p2"] = n[0]
            app.quit()
        # idle first: no passes at all
        T = threading.Timer
        ts = [T(0.4, lambda: app.post(mark0)),
              T(0.8, lambda: app.post(show)),
              T(1.0, lambda: app.post(mark0)),
              T(1.6, lambda: app.post(close)),
              T(1.7, lambda: app.post(mark1)),
              T(2.7, lambda: app.post(after))]
        # the clock starts when the loop runs its first pass (start-up time
        # differs by backend and machine)
        app.post(lambda: [t.start() for t in ts])
        app.run()
        self.assertGreaterEqual(m["frames"], 5)           # 0.6 s at 80 ms
        self.assertGreaterEqual(m["shown_passes"], 5)
        self.assertLessEqual(m["shown_passes"], 14)       # not the 5/s tick, not a busy loop
        # after close (and the pass that removed it) nothing wakes the loop
        self.assertLessEqual(m["p2"] - m["p1"], 1)       # only the post(after) pass

    def test_update_and_close_from_a_thread(self):
        app = make(tick=None)
        app.add(ListBox(2, 2, ["a"], w=10, h=3))
        res = {}

        def worker():
            time.sleep(0.2)
            h = app.loading(text="start", progress=0.0)
            time.sleep(0.2)
            h.update(text="half", progress=0.5)
            time.sleep(0.2)
            res["seen"] = (h.overlay.text, h.overlay.progress)
            h.close()
            time.sleep(0.2)
            res["gone"] = h.overlay not in app.widgets
            app.post(app.quit)
        th = threading.Thread(target=worker)
        th.start()
        app.run()
        th.join()
        self.assertEqual(res["seen"], ("half", 0.5))
        self.assertTrue(res["gone"])

    def test_context_manager_closes(self):
        app = make()
        with app.loading(text="x") as h:
            self.assertIn(h.overlay, app.widgets)
        self.assertNotIn(h.overlay, app.widgets)
        h.close()                                          # idempotent

    def test_spec_round_trip(self):
        ov = LoadingOverlay(1, 1, 30, 8, text="a", progress=0.25)
        spec = ov.to_spec()
        self.assertEqual(spec["kind"], "loading")


if __name__ == "__main__":
    unittest.main()
