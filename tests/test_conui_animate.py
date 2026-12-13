"""
T3: ``console_ui.easing`` and ``App.animate``.

* easing table values, ``steps(n)``, ``get``; ``interpolate`` for numbers,
  colours (RGB) and tuples; the module imports nothing of console_ui;
* animate: attr / value / colour / tuple animations, ``fmt``, ``on_done``,
  ``cancel``, ``finish``, replacement of the same ``(target, attr)``;
* real loop: a 0.3 s animation gets ANIM_INTERVAL frames (+-1) and the loop
  makes no pass after it with ``tick_interval = None`` (and is back to the
  tick with the default); ``uncapped`` means no wait; animate from another
  thread; modal loops animate too.
"""
import json
import os
import queue  # noqa: F401 - imported before time.monotonic is patched (queue keeps it)
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import app as app_mod  # noqa: E402
from console_ui import easing  # noqa: E402
from console_ui.app import Animation, App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Label  # noqa: E402


class EasingTable(unittest.TestCase):
    # t -> value at 0, 0.25, 0.5, 0.75, 1 (4 decimals)
    TABLE = {
        "linear": (0.0, 0.25, 0.5, 0.75, 1.0),
        "in_quad": (0.0, 0.0625, 0.25, 0.5625, 1.0),
        "out_quad": (0.0, 0.4375, 0.75, 0.9375, 1.0),
        "in_out_quad": (0.0, 0.125, 0.5, 0.875, 1.0),
        "in_cubic": (0.0, 0.0156, 0.125, 0.4219, 1.0),
        "out_cubic": (0.0, 0.5781, 0.875, 0.9844, 1.0),
        "in_out_cubic": (0.0, 0.0625, 0.5, 0.9375, 1.0),
        "out_back": (0.0, 0.8174, 1.0877, 1.0641, 1.0),
        "out_elastic": (0.0, 0.9116, 1.0156, 1.0055, 1.0),
        "out_bounce": (0.0, 0.4727, 0.7656, 0.9727, 1.0),
    }

    def test_values(self):
        self.assertEqual(set(self.TABLE), set(easing.NAMES))
        for name, want in self.TABLE.items():
            fn = easing.get(name)
            got = tuple(round(fn(t), 4) for t in (0.0, 0.25, 0.5, 0.75, 1.0))
            self.assertEqual(got, want, name)

    def test_clamped_outside_the_range(self):
        for name in easing.NAMES:
            fn = easing.get(name)
            self.assertEqual(fn(-1.0), 0.0, name)
            self.assertEqual(fn(2.0), 1.0, name)

    def test_steps(self):
        s = easing.steps(4)
        self.assertEqual([s(t) for t in (0, 0.2, 0.25, 0.3, 0.74, 0.99, 1.0)],
                         [0.0, 0.0, 0.25, 0.25, 0.5, 0.75, 1.0])
        self.assertEqual(easing.get("steps(2)")(0.6), 0.5)
        with self.assertRaises(ValueError):
            easing.steps(0)

    def test_get(self):
        self.assertIs(easing.get("out_cubic"), easing.out_cubic)
        f = lambda t: t  # noqa: E731
        self.assertIs(easing.get(f), f)
        for bad in ("nope", "steps(x)", 3):
            with self.assertRaises(ValueError):
                easing.get(bad)

    def test_interpolate(self):
        ip = easing.interpolate
        self.assertEqual(ip(0, 10, 0.26), 3)
        self.assertIsInstance(ip(0, 10, 0.26), int)
        self.assertAlmostEqual(ip(0.0, 10, 0.26), 2.6)
        self.assertEqual(ip("#000000", "#ff8800", 0.5), "#804400")
        self.assertEqual(ip("#000", "#FFF", 1.0), "#ffffff")
        self.assertEqual(ip("#000000", "#ffffff", 1.2), "#ffffff")   # clamped
        self.assertEqual(ip((0, 10), (10, 20), 0.25), (3, 13))
        self.assertEqual(ip([0.0, 1.0], [1.0, 3.0], 0.5), [0.5, 2.0])
        for a, b in (("red", "#000000"), ((1, 2), (1, 2, 3)), (True, 1), ("#00", 2)):
            with self.assertRaises(TypeError):
                ip(a, b, 0.5)

    def test_headless_import(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
        code = ("import sys, json\nimport console_ui.easing\n"
                "print(json.dumps(sorted(m for m in sys.modules "
                "if m.startswith('console_ui'))))")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), ["console_ui", "console_ui._lazy",
                                                  "console_ui.easing"])


class Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now


class Box:
    """A plain target (not a widget)."""
    x = 0
    pos = (0, 0)
    color = "#000000"


class AnimateUnits(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        p = mock.patch.object(app_mod.time, "monotonic", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.app = App(transport=PipeTransport(40, 10), cols=40, rows=10)

    def at(self, t):
        self.clock.now = 500.0 + t
        if self.app._anims:
            self.app._tick_anims()

    def test_attr_number(self):
        b = Box()
        done = []
        a = self.app.animate(b, "x", 100, duration=1.0, easing="linear",
                             on_done=lambda: done.append(1))
        self.assertIsInstance(a, Animation)
        self.at(0.25)
        self.assertEqual(b.x, 25)
        self.at(0.5)
        self.assertEqual(b.x, 50)
        self.assertFalse(a.done)
        self.at(1.0)
        self.assertEqual(b.x, 100)
        self.assertTrue(a.done)
        self.assertEqual(done, [1])
        self.assertEqual(self.app.animations, [])

    def test_colour_and_tuple_and_fmt(self):
        b = Box()
        self.app.animate(b, "color", "#ff8800", duration=1.0, easing="linear")
        self.app.animate(b, "pos", (10, 20), duration=1.0, easing="linear")
        lab = Label(0, 0, "")
        self.app.animate(lab, "text", 100, duration=1.0, easing="linear", start=0,
                         fmt=lambda v: "%d%%" % v)
        self.at(0.5)
        self.assertEqual(b.color, "#804400")
        self.assertEqual(b.pos, (5, 10))
        self.assertEqual(lab.text, "50%")
        self.at(1.0)
        self.assertEqual((b.color, b.pos, lab.text), ("#ff8800", (10, 20), "100%"))

    def test_value_animation(self):
        seen = []
        self.app.animate(None, to=10, duration=1.0, easing="linear", on_step=seen.append)
        for t in (0.1, 0.5, 1.0):
            self.at(t)
        self.assertEqual(seen, [1, 5, 10])
        with self.assertRaises(ValueError):
            self.app.animate(None, to="#ffffff", on_step=seen.append)   # no start
        with self.assertRaises(ValueError):
            self.app.animate(Box(), to=1)                                # no attr, no on_step
        with self.assertRaises(TypeError):
            self.app.animate(Box(), "color", 3)

    def test_easing_is_applied(self):
        b = Box()
        self.app.animate(b, "x", 1000, duration=1.0, easing="out_cubic")
        self.at(0.5)
        self.assertEqual(b.x, 875)

    def test_cancel_stops_where_it_is(self):
        b = Box()
        done = []
        a = self.app.animate(b, "x", 100, duration=1.0, easing="linear",
                             on_done=lambda: done.append(1))
        self.at(0.3)
        a.cancel()
        self.at(1.0)
        self.assertEqual(b.x, 30)
        self.assertTrue(a.done)
        self.assertEqual(done, [])
        self.assertEqual(self.app._anims, [])
        a.cancel()                       # harmless twice

    def test_finish_jumps_to_the_end(self):
        b = Box()
        done = []
        a = self.app.animate(b, "x", 100, duration=1.0, on_done=lambda: done.append(1))
        self.at(0.1)
        a.finish()
        self.assertEqual(b.x, 100)
        self.assertEqual(done, [1])
        a.finish()
        self.assertEqual(done, [1])

    def test_same_target_and_attr_replaces(self):
        b = Box()
        done = []
        first = self.app.animate(b, "x", 100, duration=1.0, easing="linear",
                                 on_done=lambda: done.append("first"))
        self.at(0.5)
        second = self.app.animate(b, "x", 0, duration=1.0, easing="linear",
                                  on_done=lambda: done.append("second"))
        self.assertTrue(first.done)
        self.assertEqual(second.start, 50)           # from where the first stood
        other = self.app.animate(b, "pos", (1, 1), duration=1.0)
        self.assertFalse(second.done or other.done)  # other attr: both run
        self.at(1.0)
        self.assertEqual(b.x, 25)
        self.at(1.5)
        self.assertEqual(b.x, 0)
        self.assertEqual(done, ["second"])

    def test_zero_duration_lands_on_the_next_pass(self):
        b = Box()
        self.app.animate(b, "x", 7, duration=0)
        self.assertEqual(b.x, 0)
        self.at(0.0)
        self.assertEqual(b.x, 7)

    def test_on_done_may_chain(self):
        b = Box()
        self.app.animate(b, "x", 10, duration=0.5, easing="linear",
                         on_done=lambda: self.app.animate(b, "x", 0, duration=0.5,
                                                          easing="linear"))
        self.at(0.5)
        self.assertEqual(b.x, 10)
        self.assertEqual(len(self.app._anims), 1)
        self.at(0.75)
        self.assertEqual(b.x, 5)

    def test_read_timeout_follows_the_frame_grid(self):
        app = self.app
        app.tick_interval = None
        self.assertIsNone(app._read_timeout())
        app.animate(Box(), "x", 10, duration=0.3)
        self.assertAlmostEqual(app._read_timeout(), app.ANIM_INTERVAL, places=6)
        self.at(0.03)
        self.assertAlmostEqual(app._read_timeout(), app.ANIM_INTERVAL, places=6)
        self.at(0.065)                    # 5 ms late: the next frame stays on the grid
        self.assertAlmostEqual(app._read_timeout(), 0.025, places=6)
        app.uncapped = True
        self.assertEqual(app._read_timeout(), 0.0)
        app.uncapped = False
        self.at(0.3)
        self.assertIsNone(app._read_timeout())


class AnimateLoop(unittest.TestCase):
    def _app(self, tick=None):
        app = App(transport=PipeTransport(40, 10), cols=40, rows=10)
        app.tick_interval = tick
        app.intro_fade = False
        return app

    def _run(self, app, secs=6.0):
        t = threading.Timer(secs, lambda: app.post(app.quit))
        t.daemon = True
        t.start()
        app.run()
        t.cancel()

    def _count(self, app):
        times = []
        orig = app._ingest

        def counting(events, t0):
            times.append(time.monotonic())
            return orig(events, t0)
        app._ingest = counting
        return times

    def test_frames_at_anim_interval_then_no_pass(self):
        app = self._app()
        lab = Label(2, 2, "x")
        app.add(lab)
        passes = self._count(app)
        frames = []
        orig_repaint = app.repaint

        def repaint():
            frames.append(time.monotonic())
            orig_repaint()
        app.repaint = repaint
        m = {}

        def go():
            m["t0"] = time.monotonic()
            m["n0"] = len(frames)
            app.animate(lab, "x", 30, duration=0.3, easing="linear",
                        on_done=lambda: m.update(t1=time.monotonic(), n1=len(frames)))
        threading.Timer(0.2, lambda: app.post(go)).start()
        threading.Timer(1.3, lambda: app.post(lambda: (m.update(p_end=len(passes)),
                                                      app.quit()))).start()
        self._run(app)
        # frames painted for the animation: the one after on_done included
        n = len([f for f in frames if m["t0"] + 0.005 < f <= m["t1"] + 0.02])
        want = int(round(0.3 / app.ANIM_INTERVAL))
        sys.stderr.write("\n[animate] %d frames for 0.3 s (want %d +-1), ended after %.3f s\n"
                         % (n, want, m["t1"] - m["t0"]))
        self.assertTrue(want - 1 <= n <= want + 1, n)
        self.assertEqual(lab.x, 30)
        after = [p for p in passes if m["t1"] + 0.05 < p]
        self.assertEqual(len(after), 1)              # the quit post only

    def test_default_app_back_to_the_tick(self):
        app = self._app(tick=0.2)
        lab = Label(2, 2, "x")
        app.add(lab)
        passes = self._count(app)
        m = {}
        threading.Timer(0.1, lambda: app.post(
            lambda: app.animate(lab, "x", 10, duration=0.2,
                                on_done=lambda: m.update(t1=time.monotonic())))).start()
        threading.Timer(1.5, lambda: app.post(app.quit)).start()
        self._run(app)
        after = [p for p in passes if m["t1"] + 0.05 < p < m["t1"] + 1.05]
        self.assertTrue(4 <= len(after) <= 6, len(after))

    def test_uncapped_does_not_wait(self):
        app = self._app()
        lab = Label(2, 2, "x")
        app.add(lab)
        app.uncapped = True
        passes = self._count(app)
        m = {}

        def go():
            m["n0"] = len(passes)
            app.animate(lab, "x", 30, duration=0.2,
                        on_done=lambda: m.update(n1=len(passes)))
        threading.Timer(0.2, lambda: app.post(go)).start()
        threading.Timer(1.0, lambda: app.post(app.quit)).start()
        self._run(app)
        self.assertGreater(m["n1"] - m["n0"], 3 * int(0.2 / app.ANIM_INTERVAL))

    def test_animate_from_another_thread(self):
        app = self._app()
        lab = Label(2, 2, "x")
        app.add(lab)
        m = {}

        def worker():
            app.animate(lab, "x", 12, duration=0.1,
                        on_done=lambda: m.update(thread=threading.current_thread()))
        threading.Timer(0.2, worker).start()
        threading.Timer(0.8, lambda: app.post(app.quit)).start()
        self._run(app)
        self.assertEqual(lab.x, 12)
        self.assertIs(m["thread"], threading.main_thread())

    def test_modal_loop_animates(self):
        app = self._app()
        lab = Label(2, 2, "x")
        app.add(lab)
        res = []

        def open_modal():
            app.animate(lab, "x", 20, duration=0.15,
                        on_done=lambda: app.inject("ESCAPE"))
            res.append(app.modal(lambda ev: "done" if ev == "ESCAPE" else App._CONTINUE,
                                 lambda scr: None))
            app.quit()
        threading.Timer(0.2, lambda: app.post(open_modal)).start()
        self._run(app, secs=4.0)
        self.assertEqual(res, ["done"])
        self.assertEqual(lab.x, 20)


if __name__ == "__main__":
    unittest.main()
