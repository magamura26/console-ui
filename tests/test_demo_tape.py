"""
The tape (demo/kit/tape.py): the demo records its frames as cells and
gives any of them back. frame_at returns every recorded frame and its
palette, forwards and backwards; eviction keeps what is left right; a theme
change and a resize are recorded; a failure turns the tape off and never
reaches the frame loop; a saved cast ends on the last frame.

The clock is made up; nothing sleeps and nothing reaches a terminal.
"""
import json
import os
import random
import sys
import tempfile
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
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from demo import tour  # noqa: E402
from demo.kit import fx, tape  # noqa: E402
from demo.kit.vt import Vt  # noqa: E402

GLYPHS = "abcdefghij ─│█漢字é"


def _script(n=200, seed=5, cols=40, rows=12):
    """``n`` frames as ``(screen state, palette, time)``: rows change a
    few at a time, wide glyphs included; the theme changes at 80 and the
    size at 140."""
    rnd = random.Random(seed)
    scr = Screen(cols, rows)
    palette = THEMES["syard"]
    out = []
    t = 0.0
    for i in range(n):
        if i == 80:
            palette = THEMES["dracula"]
        if i == 140:
            scr = Screen(cols + 6, rows - 2)
            scr.fill(0, 0, scr.cols, scr.rows, "x", "text", "winBg")
        for _ in range(rnd.randint(1, 3)):
            y = rnd.randrange(scr.rows)
            x = rnd.randrange(scr.cols)
            text = "".join(rnd.choice(GLYPHS) for _ in range(rnd.randint(1, 12)))
            scr.text(x, y, text, rnd.choice(("text", "accent", "#123456", "~textDim")),
                     rnd.choice(("winBg", "selBg", "#fedcba")), rnd.choice((0, 1, 4)))
        t += 0.15
        out.append((fx.Frame.grab(scr), palette, t))
    return out


def _record(frames, **kw):
    rec = tape.Tape(**kw)
    kept = []
    for frame, palette, t in frames:
        if rec.record(frame, palette, t):
            kept.append((frame, palette))
    return rec, kept


class RecordTests(unittest.TestCase):
    def test_every_step_comes_back_forwards_and_backwards(self):
        frames = _script()
        rec, kept = _record(frames)
        self.assertEqual(rec.count, len(kept))
        self.assertGreater(rec.count, 190)              # a change every 0.15 s: nearly all
        for order in (range(rec.count), reversed(range(rec.count))):
            for i in order:
                got, palette = rec.frame_at(i)
                self.assertEqual(got, kept[i][0], i)
                self.assertEqual(palette, dict(kept[i][1]), i)
        got, _ = rec.frame_at(-1)
        self.assertEqual(got, kept[-1][0])
        self.assertRaises(IndexError, rec.frame_at, rec.count)

    def test_a_theme_change_replays_in_the_old_colours(self):
        frames = _script()
        rec, kept = _record(frames)
        before = [i for i, (_f, p) in enumerate(kept) if p is THEMES["syard"]][-1]
        self.assertEqual(rec.frame_at(before)[1], THEMES["syard"])
        self.assertEqual(rec.frame_at(before + 1)[1], THEMES["dracula"])
        frame, palette = rec.frame_at(before)
        toned = frame.toned(fx.Tones(palette))
        self.assertIn(THEMES["syard"]["winBg"].lower(), [c.lower() for c in toned.bg])

    def test_a_palette_change_alone_is_a_step(self):
        rec = tape.Tape()
        frame = fx.Frame(10, 2)
        self.assertTrue(rec.record(frame, THEMES["syard"], 0.0))
        self.assertFalse(rec.record(frame, THEMES["syard"], 1.0))
        self.assertTrue(rec.record(frame, THEMES["dracula"], 2.0))
        self.assertEqual(rec.frame_at(1)[1], THEMES["dracula"])

    def test_a_resize_starts_a_new_segment(self):
        frames = _script()
        rec, kept = _record(frames)
        first = [i for i, (f, _p) in enumerate(kept) if f.cols == 46][0]
        self.assertIn(first, rec.keyframes())
        self.assertEqual((rec.frame_at(first)[0].cols, rec.frame_at(first)[0].rows), (46, 10))
        self.assertEqual(rec.frame_at(first - 1)[0].cols, 40)

    def test_a_keyframe_every_64_steps(self):
        rec, _ = _record(_script())
        keys = rec.keyframes()
        self.assertEqual(keys[0], 0)
        for a, b in zip(keys, keys[1:]):
            self.assertLessEqual(b - a, tape.KEYFRAME)

    def test_at_most_ten_steps_a_second_and_the_last_one_owed(self):
        rec = tape.Tape()
        frame = fx.Frame(10, 2)
        pal = THEMES["syard"]
        rec.record(frame, pal, 0.0)
        frame.ch[0] = "a"
        self.assertFalse(rec.record(frame, pal, 0.05))      # too soon: owed

        class App:
            asked = 0

            def invalidate(self):
                self.asked += 1

        app = App()
        rec.step(app, 0.07)
        self.assertEqual(app.asked, 0)
        rec.step(app, 0.12)
        self.assertEqual(app.asked, 1)                      # one more frame, please
        self.assertTrue(rec.record(frame, pal, 0.13))
        rec.step(app, 1.0)
        self.assertEqual(app.asked, 1)

    def test_eviction_keeps_what_is_left_right(self):
        frames = _script(300)
        rec, kept = _record(frames, limit=30000, keyframe=8)
        st = rec.stats()
        self.assertGreater(st["dropped"], 0)
        self.assertEqual(st["dropped"] + rec.count, len(kept))
        self.assertLessEqual(st["bytes"], 30000 + 8 * 4000)
        self.assertEqual(rec.keyframes()[0], 0)
        for i in range(rec.count):
            got, palette = rec.frame_at(i)
            self.assertEqual(got, kept[st["dropped"] + i][0])
            self.assertEqual(palette, dict(kept[st["dropped"] + i][1]))

    def test_a_thousand_typical_steps_take_under_2_mib(self):
        # Real frames of the demo, changed as typing and focus moves change
        # them (one to three rows a step), a page change every 50 steps.
        app = demo.build(100, 30, static=True, page="home")
        shots = []
        for page in ("inputs", "forms", "layout", "selectors", "charts", "home"):
            app.open(page)
            shots.append(fx.Frame.grab(Harness(app, size=(100, 30)).frame()))
        rnd = random.Random(1)
        rec = tape.Tape()
        frame = fx.Frame.grab(shots[0])
        t = 0.0
        while rec.count < 1000:
            if rec.count % 50 == 49:
                frame = fx.Frame.grab(shots[(rec.count // 50) % len(shots)])
            else:
                for _ in range(rnd.randint(1, 3)):
                    i = rnd.randrange(30 * 100)
                    frame.ch[i] = rnd.choice("abcdefgh")
                    frame.bg[i] = rnd.choice(("selBg", "winBg", "inputBg"))
            t += 0.15
            rec.record(frame, app.palette, t)
        self.assertLess(rec.stats()["bytes"], 2 << 20)

    def test_a_failure_turns_the_tape_off_and_the_app_goes_on(self):
        app = demo.build(40, 12, static=True, page="home")
        rec = tape.install(app)
        self.assertIs(tape.install(app), rec)               # once
        self.assertIs(tape.of(app), rec)

        def broken(*_a):
            raise RuntimeError("disk on fire")

        rec.record = broken
        Harness(app, size=(40, 12)).frame()                 # does not raise
        self.assertFalse(rec.on)
        self.assertIsInstance(rec.error, RuntimeError)
        self.assertTrue(app.fx.playing(rec))
        Harness(app, size=(40, 12)).frame()

    def test_nothing_is_recorded_while_paused(self):
        rec = tape.Tape()
        frame = fx.Frame(10, 2)
        pal = THEMES["syard"]

        class App:
            palette = pal

            @staticmethod
            def clock():
                return 5.0

        rec.paint(App, frame)
        self.assertEqual(rec.count, 1)
        rec.pause()
        frame.ch[3] = "z"
        App.clock = staticmethod(lambda: 9.0)
        rec.paint(App, frame)
        self.assertEqual(rec.count, 1)
        rec.resume()
        rec.paint(App, frame)
        self.assertEqual(rec.count, 2)

    def test_the_app_installs_it_from_main_and_the_recorder(self):
        self.assertIsNone(demo.DemoApp.tape)
        self.assertIsNone(demo.build(40, 12, static=True).tape)     # build does not
        got = {}
        tour.record_cast(None, size=(40, 12), steps=[tour.wait(0.3)],
                         watch=lambda app, _t: got.setdefault("tape", app.tape))
        self.assertIsInstance(got["tape"], tape.Tape)
        self.assertGreater(got["tape"].count, 0)


class CastTests(unittest.TestCase):
    def test_a_saved_cast_ends_on_the_last_frame(self):
        frames = _script(160)
        rec, kept = _record(frames)
        events, size = rec.to_cast()
        self.assertEqual(size, (46, 10))
        self.assertEqual(events[0][0], 0.0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.cast")
            tour.write_cast(path, events, size)
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        head = json.loads(lines[0])
        self.assertEqual((head["version"], head["width"], head["height"]), (2, 46, 10))
        vt = Vt(46, 10)
        for line in lines[1:]:
            t, kind, text = json.loads(line)
            self.assertEqual(kind, "o")
            vt.feed(text)
        last, palette = rec.frame_at(-1)
        self.assertEqual(vt.mismatches(last, palette), [])

    def test_an_empty_tape(self):
        self.assertEqual(tape.Tape().to_cast(), ([], (0, 0)))


if __name__ == "__main__":
    unittest.main()
