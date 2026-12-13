"""
Wire race (demo/lab/race.py): two model terminals get the bytes of the
same 24 frames, through the 2.14 wire and the current one, at a baud rate.
At the end of the lap each terminal shows the specimen's last frame; the
new wire sends fewer bytes; the totals do not depend on the class defaults
of ``Screen``; Step, Pause and a baud change do what they say.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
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
from console_ui import i18n  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.kit.vt import Vt  # noqa: E402
from demo.lab import race  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402
from wire_interp import Terminal, mismatches  # noqa: E402

SIZES = ((100, 30), (80, 24))


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def live(self, size=(100, 30)):
        """The demo on Home in front of a person, on a clock the test moves,
        then the race page."""
        app = demo.build(size[0], size[1], static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        app.open("race")
        _frame(app)
        return app, app.current_page()

    def wait(self, app, seconds, step=0.04):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got


# --------------------------------------------------------------------------- #
class LapTests(unittest.TestCase):
    def test_the_streams_paint_the_specimen(self):
        for cols, rows in ((49, 19), (39, 13)):
            with self.subTest(size=(cols, rows)):
                lap = race.Lap(cols, rows, "syard")
                self.assertEqual(lap.steps, 24)
                for wire in lap.wires:
                    self.assertEqual(len(wire.ends), 24)
                    self.assertEqual(len(wire.cum), len(wire.ops))
                    self.assertEqual(wire.total, sum(wire.frames))
                    vt = Vt(cols, rows)
                    strict = Terminal(cols, rows)
                    for op in wire.ops:
                        vt.feed(op)
                    strict.feed("".join(wire.ops))
                    self.assertEqual(vt.mismatches(lap.last, lap.palette), [])
                    held = Screen(cols, rows)
                    held.color_mode = "truecolor"
                    held.ch[:], held.fg[:] = lap.last.ch, lap.last.fg
                    held.bg[:], held.at[:] = lap.last.bg, lap.last.at
                    self.assertEqual(mismatches(strict, held, lap.palette), [])
                old, new = (w.total for w in lap.wires)
                self.assertLess(new, old)

    def test_the_race_is_fair_whatever_the_class_defaults(self):
        base = [w.total for w in race.Lap(49, 19, "dracula").wires]
        saved = {name: getattr(Screen, name) for name in
                 ("color_mode", "carry_sgr", "short_moves", "use_erase", "sync_output",
                  "use_rep", "plain", "wire", "sync_min")}
        try:
            Screen.color_mode = "16"
            Screen.carry_sgr = Screen.short_moves = Screen.use_erase = False
            Screen.sync_output = False
            Screen.use_rep = True
            Screen.plain = True
            Screen.wire = "2.14"
            Screen.sync_min = 10
            got = [w.total for w in race.Lap(49, 19, "dracula").wires]
        finally:
            for name, value in saved.items():
                setattr(Screen, name, value)
        self.assertEqual(got, base)

    def test_the_first_frame_and_the_theme_changes_are_sent_whole(self):
        lap = race.Lap(39, 13, "syard")
        for wire in lap.wires:
            big = sorted(range(24), key=lambda n: -wire.frames[n])[:3]
            self.assertEqual(sorted(big), [0, 8, 16])
        self.assertIsNot(lap.first_palette, None)

    def test_entry_baud(self):
        self.assertEqual(race.entry_baud(100), 300)
        self.assertEqual(race.entry_baud(1000), 1200)        # 8.3 s at 1200
        self.assertEqual(race.entry_baud(15000), 9600)        # 15.6 s at 9600
        self.assertEqual(race.entry_baud(30000), 38400)
        self.assertEqual(race.entry_baud(10 ** 9), race.BAUDS[-1])

    def test_whole_operations_for_the_money(self):
        lap = race.Lap(39, 13, "syard")
        wire = lap.wires[0]
        first = len(wire.ops[0].encode("utf-8"))
        self.assertEqual(wire.reach(0, first - 1), 0)
        self.assertEqual(wire.reach(0, first), 1)
        self.assertEqual(wire.reach(0, wire.total), len(wire.ops))
        self.assertEqual(wire.steps_done(wire.ends[2]), 3)


class RaceTests(unittest.TestCase):
    def setUp(self):
        self.lap = race.Lap(39, 13, "syard")

    def test_the_clock_pays_by_the_baud(self):
        r = race.Race(self.lap, 9600)
        self.assertFalse(r.tick(1.0))                         # not running
        r.again()
        self.assertFalse(r.tick(1.0))                         # the first tick only starts
        self.assertTrue(r.tick(1.1))                          # 96 bytes a side
        for k, wire in enumerate(self.lap.wires):
            self.assertLessEqual(wire.sent(r.pos[k]), 96)
            self.assertGreater(wire.sent(r.pos[k]) + len(wire.ops[r.pos[k]].encode()), 96)

    def test_a_late_tick_does_not_jump(self):
        r = race.Race(self.lap, 300)
        r.again()
        r.tick(0.0)
        r.tick(100.0)
        self.assertLessEqual(self.lap.wires[1].sent(r.pos[1]), race.LONGEST_TICK * 30 + 1)

    def test_step_feeds_one_operation_a_side_and_pauses(self):
        r = race.Race(self.lap, 9600)
        r.again()
        self.assertTrue(r.step())
        self.assertEqual(r.pos, [1, 1])
        self.assertFalse(r.running)
        r.step()
        self.assertEqual(r.pos, [2, 2])
        self.assertFalse(r.tick(5.0))

    def test_the_end(self):
        r = race.Race(self.lap, race.BAUDS[-1])
        r.again()
        t = 0.0
        r.tick(t)
        while r.running:
            t += 0.04
            r.tick(t)
        self.assertTrue(r.finished)
        for vt in r.vts:
            self.assertEqual(vt.mismatches(self.lap.last, self.lap.palette), [])
        self.assertFalse(r.tick(t + 1.0))                    # still once finished
        r.go()                                               # Go after the end: again
        self.assertTrue(r.running)
        self.assertEqual(r.pos, [0, 0])
        self.assertEqual(r.vts[0].ch, [" "] * (39 * 13))


# --------------------------------------------------------------------------- #
class PageTests(_Case):
    def run_out(self, app, page, limit=60.0):
        race_ = page.race()
        spent = 0.0
        while not race_.finished and spent < limit:
            self.wait(app, 0.5)
            spent += 0.5
        return race_

    def test_the_lap_starts_by_itself_at_the_entry_baud(self):
        for size in SIZES:
            with self.subTest(size=size):
                app, page = self.live(size)
                r = page.race()
                new = r.lap.wires[1].total
                self.assertEqual(r.baud, race.entry_baud(new))
                self.assertLessEqual(new * 10.0 / r.baud, race.TARGET)
                self.assertTrue(r.running)
                self.assertIs(app.focused(), page.again_btn)
                self.wait(app, 1.0)
                self.assertTrue(all(r.pos))
                text = _frame(app).text()
                self.assertIn("frame", text)
                self.assertIn("2.14 wire", text)

    def test_at_the_end_each_terminal_shows_the_last_frame(self):
        for size in SIZES:
            with self.subTest(size=size):
                app, page = self.live(size)
                page.bauds.select(len(race.BAUDS) - 1, app)       # max
                r = self.run_out(app, page)
                self.assertTrue(r.finished)
                for vt in r.vts:
                    self.assertEqual(vt.mismatches(r.lap.last, r.lap.palette), [])
                old, new = (w.total for w in r.lap.wires)
                self.assertLess(new, old)
                text = _frame(app).text()
                self.assertIn("finished", text)
                self.assertIn("% fewer", text)
                self.assertEqual(self.wait(app, 1.0)[-3:], [False] * 3)    # still

    def test_pause_holds_and_go_runs_on(self):
        app, page = self.live()
        self.wait(app, 1.0)
        r = page.race()
        page.pause_btn.activate(app)
        held = list(r.pos)
        self.assertIn("Go", page.pause_btn.text_)
        self.assertEqual(self.wait(app, 2.0)[-1], False)
        self.assertEqual(r.pos, held)
        page.pause_btn.activate(app)
        self.assertIn("Pause", page.pause_btn.text_)
        self.wait(app, 0.5)
        self.assertGreater(r.pos[0], held[0])

    def test_step_applies_one_operation_a_side(self):
        app, page = self.live()
        self.wait(app, 0.5)
        r = page.race()
        before = list(r.pos)
        page.step_btn.activate(app)
        self.assertEqual(r.pos, [before[0] + 1, before[1] + 1])
        self.assertFalse(r.running)

    def test_a_baud_change_keeps_what_is_painted(self):
        app, page = self.live()
        self.wait(app, 1.0)
        r = page.race()
        painted = [list(vt.ch) for vt in r.vts]
        pos = list(r.pos)
        page.bauds.select(0, app)
        self.assertEqual(r.baud, 300)
        self.assertIs(page.race(), r)
        self.assertEqual([vt.ch for vt in r.vts], painted)
        self.assertEqual(r.pos, pos)
        self.wait(app, 1.0)
        for k, wire in enumerate(r.lap.wires):
            self.assertLessEqual(wire.sent(r.pos[k]) - wire.sent(pos[k]), 30)    # 1 s at 300

    def test_enter_on_again_starts_from_a_blank_screen(self):
        app, page = self.live()
        self.wait(app, 1.0)
        r = page.race()
        app._dispatch("ENTER")
        self.assertEqual(r.pos, [0, 0])
        self.assertTrue(r.running)
        self.assertEqual(set(r.vts[0].ch), {" "})

    def test_a_theme_change_makes_the_lap_again(self):
        app, page = self.live()
        self.wait(app, 0.5)
        old = page.race()
        app.set_theme("github-light")
        self.wait(app, 0.1)
        new = page.race()
        self.assertIsNot(new, old)
        self.assertEqual(new.lap.theme, "github-light")
        self.assertTrue(new.running)
        self.assertIs(page.views[0].vt, new.vts[0])

    def test_coming_back_does_not_jump(self):
        app, page = self.live()
        self.wait(app, 0.5)
        r = page.race()
        app.open("home")
        self.now[0] += 100.0
        app.open("race")
        self.assertIs(page.race(), r)
        pos = list(r.pos)
        self.wait(app, 0.2)
        self.assertLess(r.lap.wires[0].sent(r.pos[0]) - r.lap.wires[0].sent(pos[0]), 400)

    def test_a_static_app_shows_the_first_frame_and_the_totals(self):
        app = demo.build(100, 30, static=True, page="race")
        frame = _frame(app)
        page = app.current_page()
        r = page.race()
        self.assertFalse(r.running)
        for vt in r.vts:
            self.assertEqual(vt.mismatches(r.lap.first, r.lap.first_palette), [])
        old, new = (w.total for w in r.lap.wires)
        text = frame.text()
        self.assertIn("{:,}".format(old), text)
        self.assertIn("{:,}".format(new), text)
        self.assertIn("% fewer", text)

    def test_composes_at_80x24_and_40x12(self):
        for size in ((80, 24), (40, 12), (1, 1)):
            with self.subTest(size=size):
                app = demo.build(size[0], size[1], static=True, page="race")
                got = _frame(app)
                self.assertEqual((got.cols, got.rows), size)
        app = demo.build(80, 24, static=True, page="race")
        self.assertFalse(app.current_page().guarded)

    def test_live_in_a_still_run(self):
        _app, nbytes, composed = idle_run("race")
        self.assertGreater(nbytes, 0)
        self.assertGreater(composed, 0)

    def test_the_module_names(self):
        self.assertEqual((race.PAGE.id, race.PAGE.order), ("race", 70))
        self.assertEqual(demo.registry.discover().find("race").section, "lab")
        self.assertEqual(race.BAUDS[:4], (300, 1200, 9600, 38400))
        self.assertEqual(race.WIRES, ("2.14", "new"))


if __name__ == "__main__":
    unittest.main()
