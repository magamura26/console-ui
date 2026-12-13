"""
Rewind (demo/lab/rewind.py) and the replay of the tape (demo/kit/tape.py):
the replay covers the screen with the bar on the last row, every key works,
nothing is recorded while it shows, Esc gives the live screen and every
hook back; the page runs the screen back on its first entry and is still
after it; still pages stay silent with a tape installed; Save writes a cast
only when asked, never in a static or recording run.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import json
import os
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
import test_demo_idle  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import tour  # noqa: E402
from demo.kit import fx, tape  # noqa: E402
from demo.lab import rewind  # noqa: E402

SIZE = (100, 30)


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _hooks(app):
    return (app.after_draw, app.mouse_capture, app.key_capture, app.hover, app.tick_interval,
            tuple(app.nav.captures()), app.fx.effects)


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def app(self, size=SIZE, recording=False):
        """The demo in front of a person (or recording), a tape from the
        start, and a few seconds of history: Home, Charts, Layout (still)."""
        app = demo.build(size[0], size[1], static=True, page="home")
        app.static = False
        app.recording = recording
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        app.transport = tour.CastTransport(size[0], size[1], tour._Clock())
        tape.install(app)
        _frame(app)
        self.wait(app, 1.0)
        for page in ("charts", "layout"):
            app.open(page)
            _frame(app)
            self.wait(app, 2.0)
        return app

    def wait(self, app, seconds, step=0.04):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
            _frame(app)
        return got


# --------------------------------------------------------------------------- #
class ReplayTests(_Case):
    def open(self, app, **kw):
        replay = app.fx.play(tape.Replay(app.tape, **kw))
        self.wait(app, tape.SWEEP + 0.1)
        return replay

    def test_it_covers_the_screen_and_the_bar_is_on_the_last_row(self):
        app = self.app()
        rec = app.tape
        replay = self.open(app, index=0)
        self.assertEqual(replay.index, 0)
        got = _frame(app)
        old, palette = rec.frame_at(0)
        toned = old.toned(fx.Tones(palette))
        cols = SIZE[0]
        for y in range(SIZE[1] - 1):
            self.assertEqual(got.ch[y * cols:(y + 1) * cols], toned.row(y)[0], y)   # as it was
        bar = got.row(SIZE[1] - 1)
        self.assertIn("REWIND", bar)
        self.assertIn("Esc back", bar)
        self.assertIn("●", bar)

    def test_the_sweep_runs_back_and_holds(self):
        app = self.app()
        replay = app.fx.play(tape.Replay(app.tape, back=3.0))
        newest = app.tape.count - 1
        self.assertEqual(replay.index, newest)
        seen = []
        for _ in range(20):
            self.wait(app, 0.04)
            seen.append(replay.index)
        self.assertEqual(seen, sorted(seen, reverse=True))           # backwards only
        self.assertEqual(replay.index, replay.target)
        times = app.tape.times()
        self.assertGreaterEqual(replay.seconds_back(), 3.0)          # the step 3 s ago
        self.assertLess(times[-1] - times[replay.index + 1], 3.0)
        self.assertEqual(replay.phase, "hold")
        self.assertFalse(replay.animating)
        self.assertEqual(self.wait(app, 1.0)[-3:], [False] * 3)        # holding is still

    def test_every_key(self):
        app = self.app()
        rec = app.tape
        n = rec.count
        times = rec.times()
        replay = self.open(app, index=n // 2)
        i = replay.index
        app._dispatch("LEFT")
        self.assertEqual(replay.index, i - 1)
        app._dispatch("RIGHT")
        app._dispatch("RIGHT")
        self.assertEqual(replay.index, i + 1)
        app._dispatch("HOME")
        self.assertEqual(replay.index, 0)
        app._dispatch("END")
        self.assertEqual(replay.index, n - 1)
        app._dispatch("PGUP")
        self.assertLessEqual(times[replay.index], times[-1] - tape.JUMP + 1e-9) \
            if times[-1] - times[0] >= tape.JUMP else self.assertEqual(replay.index, 0)
        app._dispatch("HOME")
        app._dispatch("PGDN")
        self.assertEqual(replay.index, rec.index_at(times[0] + tape.JUMP))
        app._dispatch("HOME")
        app._dispatch(" ")
        self.assertTrue(replay.playing)
        self.wait(app, 1.0)
        self.assertGreater(replay.index, 0)
        self.assertLessEqual(times[replay.index] - times[0], 1.1)    # at the recorded speed
        app._dispatch(" ")
        self.assertFalse(replay.playing)
        app._dispatch("x")                                          # spent, not typed
        self.assertTrue(app.fx.playing(replay))
        app._dispatch("ESCAPE")
        self.assertFalse(app.fx.playing(replay))

    def test_a_click_on_the_bar_scrubs_and_the_wheel_steps(self):
        app = self.app()
        replay = self.open(app, index=0)
        x0, x1, y = replay.bar_track(app.screen)
        app.mouse_capture(app, ("MOUSE_DOWN", x1 - 2, y, 0))
        self.assertEqual(replay.index, app.tape.count - 1)
        app.mouse_capture(app, ("MOUSE_DRAG", x0 + 1, y, 0))
        self.assertEqual(replay.index, 0)
        app.mouse_capture(app, ("MOUSE_WHEEL_DOWN", 5, 5))
        self.assertEqual(replay.index, 1)
        self.assertIsNone(app.mouse_capture(app, ("MOUSE_DOWN", 5, 5, 0)))     # spent

    def test_nothing_is_recorded_and_esc_gives_everything_back(self):
        app = self.app()
        before = _hooks(app)
        clean = _frame(app)
        count = app.tape.count
        replay = self.open(app, index=0)
        self.assertTrue(app.tape.paused)
        app._dispatch("RIGHT")
        self.wait(app, 1.0)
        self.assertEqual(app.tape.count, count)
        app._dispatch("ESCAPE")
        self.assertFalse(app.fx.playing(replay))
        self.assertFalse(app.tape.paused)
        self.assertEqual(_frame(app).ch, clean.ch)                   # the live screen
        self.assertEqual(_hooks(app), before)

    def test_a_closing_replay_plays_back_to_now_and_closes(self):
        app = self.app()
        newest = app.tape.count - 1
        replay = app.fx.play(tape.Replay(app.tape, back=5.0, close=True))
        got = self.wait(app, tape.SWEEP + tape.RETURN + 0.12)
        self.assertFalse(app.fx.playing(replay))
        self.assertEqual(replay.index, newest)
        self.assertFalse(app.tape.paused)
        self.assertEqual(got[-1], False)                              # and still after it


# --------------------------------------------------------------------------- #
class PageTests(_Case):
    def test_the_first_entry_runs_the_screen_back_and_comes_to_rest(self):
        app = self.app()
        before = _hooks(app)
        app.open("rewind")
        page = app.current_page()
        replay = page.replay
        self.assertIsInstance(replay, tape.Replay)
        self.assertIsNone(replay.rect)                                # a live run: the screen
        self.assertTrue(replay.close)
        self.assertIs(app.focused(), page.rewind_btn)
        self.assertIn("REWIND", _frame(app).row(SIZE[1] - 1))
        got = self.wait(app, 2.0)
        self.assertFalse(app.fx.playing(replay))
        self.assertIsNone(page.replay)
        self.assertEqual(got[-10:], [False] * 10)                     # at rest within 1.5 s
        self.assertIn("steps", _frame(app).text())
        app.open("home")
        self.assertEqual(_hooks(app)[:-1], before[:-1])
        self.assertEqual(app.fx.effects, (app.tape,))                 # the tape stays
        app.open("rewind")
        self.assertIsNone(app.current_page().replay)                  # first entry only

    def test_a_recording_leaves_the_chrome_rows_alone(self):
        app = self.app(recording=True)
        clean = None
        app.open("rewind")
        page = app.current_page()
        self.assertEqual(page.replay.rect, app.page_rect())
        self.wait(app, 0.3)
        got = _frame(app)
        page.replay.tape.resume()                                     # look at the page itself
        app.fx.drop(page.replay)
        clean = _frame(app)
        self.assertEqual(got.row(0), clean.row(0))
        self.assertEqual(got.row(SIZE[1] - 1), clean.row(SIZE[1] - 1))
        self.assertIn("REWIND", got.row(SIZE[1] - 2))

    def test_under_a_playing_tour_the_bar_sits_above_its_caption_bar(self):
        app = self.app(recording=True)
        playing = tour.Tour(app, steps=[tour.wait(60.0)], clock=lambda: self.now[0]).start()
        try:
            app.open("rewind")
            page = app.current_page()
            x, y, w, h = app.page_rect()
            self.assertEqual(page.replay.rect, (x, y, w, h - 1))
            self.wait(app, 0.3)
            got = _frame(app)
            self.assertIn("REWIND", got.row(y + h - 2))               # the scrub bar shows
            self.assertNotIn("REWIND", got.row(y + h - 1))            # the tour's bar is there
        finally:
            playing.stop()

    def test_enter_on_rewind_goes_back_as_far_as_the_slider(self):
        app = self.app()
        app.open("rewind")
        page = app.current_page()
        self.wait(app, 2.0)
        page.slider.value = 3
        app._dispatch("ENTER")
        replay = page.replay
        self.assertIsNotNone(replay)
        self.assertFalse(replay.close)
        self.wait(app, 1.0)
        self.assertEqual(replay.index, app.tape.index_at(app.tape.times()[-1] - 3.0))
        self.assertTrue(app.fx.playing(replay))                       # it holds
        app._dispatch("ESCAPE")
        page.from_start(app)
        self.wait(app, 1.0)
        self.assertEqual(page.replay.index, 0)
        app.open("home")
        self.assertEqual(app.fx.effects, (app.tape,))

    def test_the_page_installs_a_tape_when_there_is_none(self):
        app = demo.build(80, 24, static=True, page="rewind")
        _frame(app)
        self.assertIsInstance(app.tape, tape.Tape)
        page = app.current_page()
        self.assertIsNone(page.replay)                                # static: nothing plays
        self.assertTrue(page.save_btn.disabled)
        self.assertIsNone(page.save(app))
        self.assertIsNone(page.rewind(app))

    def test_opened_first_on_an_empty_tape_it_plays_on_the_next_visit(self):
        # ``--page rewind``: the page is up before the tape holds a frame
        app = demo.build(SIZE[0], SIZE[1], static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        app.transport = tour.CastTransport(SIZE[0], SIZE[1], tour._Clock())
        app.open("rewind")
        page = app.current_page()
        self.assertEqual(app.tape.count, 0)
        self.assertIsNone(page.replay)                                # nothing to run back
        _frame(app)
        self.wait(app, 1.0)
        app.open("charts")
        _frame(app)
        self.wait(app, 2.0)
        app.open("rewind")
        self.assertIsInstance(page.replay, tape.Replay)               # the entry plays now
        self.assertTrue(page.replay.close)
        self.wait(app, 2.0)
        app.open("home")
        app.open("rewind")
        self.assertIsNone(page.replay)                                # and once only

    def test_save_writes_a_cast_only_when_asked(self):
        app = self.app()
        app.open("rewind")
        page = app.current_page()
        self.wait(app, 2.0)
        self.assertFalse(page.save_btn.disabled)
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "session")
            app.file_dialog = lambda *a, **kw: None
            self.assertIsNone(page.save(app))
            self.assertEqual(os.listdir(d), [])
            app.file_dialog = lambda *a, **kw: target
            path = page.save(app)
            self.assertEqual(path, target + ".cast")
            with open(path, encoding="utf-8") as f:
                head = json.loads(f.readline())
            self.assertEqual((head["version"], head["width"], head["height"]), (2, 100, 30))
            app.confirm = lambda *a, **kw: False
            self.assertIsNone(page.save(app))                         # exists: asked, said no
        app.recording = True
        self.assertIsNone(page.save(app))

    def test_still_means_silent(self):
        _app, nbytes, composed = test_demo_idle.idle_run("rewind")
        self.assertEqual((nbytes, composed), (0, 0))

    def test_still_pages_stay_silent_with_a_tape(self):
        build = demo.build

        def with_tape(*a, **kw):
            app = build(*a, **kw)
            tape.install(app)
            return app

        demo.build = with_tape
        try:
            for page in ("layout", "forms", "rewind"):
                with self.subTest(page=page):
                    app, nbytes, composed = test_demo_idle.idle_run(page)
                    self.assertIsInstance(app.tape, tape.Tape)
                    self.assertGreater(app.tape.count, 0)
                    self.assertEqual((nbytes, composed), (0, 0))
        finally:
            demo.build = build

    def test_the_module_names(self):
        self.assertEqual((rewind.PAGE.id, rewind.PAGE.order), ("rewind", 80))
        self.assertEqual(demo.registry.discover().find("rewind").section, "lab")
        self.assertEqual(rewind.clock_text(75), "1:15")
        self.assertEqual(rewind.clock_text(3725), "1:02:05")


if __name__ == "__main__":
    unittest.main()
