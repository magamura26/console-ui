"""
The frame-effects host (demo/kit/fx.py) and the hook link (demo/kit/hooks.py):
an effect rewrites the finished frame and the screen comes back exactly as it
was, the host takes its hook and the tick rate only while something plays,
and it shares both with the screensaver in any order.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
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
from console_ui import BOLD, i18n  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets import Button, Label  # noqa: E402
from demo import saver, tour  # noqa: E402
from demo.app import DemoApp  # noqa: E402
from demo.kit import fx, hooks  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (100, 30)
SIZES = ((100, 30), (80, 24))
PAL = THEMES["syard"]


class Still(DemoPage):
    """A page that does nothing by itself, at its own tick rate."""

    tick_interval = 0.5

    def content(self, app):
        x, y, _, _ = app.page_rect()
        return [Button(x + 2, y + 1, "Press me"), Label(x + 2, y + 3, "still content 漢字")]


def _registry():
    return Registry([PageInfo("still", section="features", order=1, title="Still page",
                              blurb="Nothing moves", factory=Still)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _cells(frame):
    return (frame.cols, frame.rows, frame.ch, frame.fg, frame.bg, frame.at)


class Stamp(fx.Effect):
    """Writes ``mark`` along the top row and logs what the host calls."""

    def __init__(self, mark="#", layer=fx.EFFECT, animating=True, seconds=None, log=None):
        self.mark, self.layer, self.animating = mark, layer, animating
        self.seconds = seconds
        self.log = [] if log is None else log
        self.steps = 0
        self.t0 = None

    def start(self, app, now):
        self.t0 = now
        self.log.append(("start", self.mark))

    def step(self, app, now):
        self.steps += 1
        return self.seconds is None or now - self.t0 < self.seconds

    def paint(self, app, scr):
        self.log.append(("paint", self.mark))
        scr.cells(0, 0, self.mark * scr.cols, "#ffffff", "#000000", BOLD)

    def stop(self, app):
        self.log.append(("stop", self.mark))


def _backwards(ch):
    """A row of cells backwards, each wide glyph still before its placeholder."""
    out = ch[::-1]
    i = 0
    while i < len(out) - 1:
        if out[i] == "":
            out[i], out[i + 1] = out[i + 1], ""
            i += 1
        i += 1
    return out


class Mirror(fx.Effect):
    """Every row backwards, the menu row and the status row included: reads
    the whole frame and writes the whole frame."""

    def paint(self, app, scr):
        was = fx.Frame.grab(scr)
        tones = app.fx.tones()
        for y in range(scr.rows):
            ch, fg, bg, at = was.row(y)
            scr.cells(0, y, _backwards(ch), tones.hexes(reversed(fg)),
                      tones.hexes(reversed(bg)), at[::-1])


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]
        self.app = self.build()

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=SIZE, page="still", reg=None):
        """The demo in front of a person, on a clock the test moves."""
        app = demo.build(size[0], size[1], static=True, page=page,
                         registry=_registry() if reg is None else reg)
        app.static = False
        app.clock = lambda: self.now[0]
        _frame(app)
        app.saver.touch()
        app.saver.tick()
        return app

    def wait(self, seconds, app=None, step=0.1):
        """Let ``seconds`` pass, one tick per ``step``. Returns what each
        ``on_tick`` returned."""
        app = self.app if app is None else app
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got


# --------------------------------------------------------------------------- #
class LinkTests(unittest.TestCase):
    class Host:
        hook = None

    def test_the_saver_uses_the_kit_link(self):
        self.assertIs(saver.Link, hooks.Link)
        self.assertFalse(hasattr(saver, "_Link"))

    def test_links_call_the_older_hook_and_leave_in_any_order(self):
        for order in ((0, 1, 2), (2, 1, 0), (1, 0, 2), (1, 2, 0), (0, 2, 1), (2, 0, 1)):
            with self.subTest(order=order):
                host, calls = self.Host(), []
                host.hook = first = lambda a, arg: calls.append("first")

                def make(name):
                    def fn(a, arg, prev):
                        if prev is not None:
                            prev(a, arg)
                        calls.append(name)
                    return fn

                links = [hooks.Link(host, "hook", make(n), False) for n in "abc"]
                host.hook(host, None)
                self.assertEqual(calls, ["first", "a", "b", "c"])
                alive = list("abc")
                for k in order:
                    links[k].cut()
                    alive.remove("abc"[k])
                    del calls[:]
                    host.hook(host, None)
                    self.assertEqual(calls, ["first"] + alive)
                host.hook(host, None)       # a link cut out of order leaves when called
                self.assertIs(host.hook, first)

    def test_a_capture_link_passes_the_event_on(self):
        host = self.Host()
        spend = hooks.Link(host, "hook", lambda a, ev, prev: None if ev == "x" else ev, True)
        self.assertIsNone(host.hook(host, "x"))
        self.assertEqual(host.hook(host, "y"), "y")
        front = hooks.Link(host, "hook", lambda a, ev, prev: prev(a, ev), True)
        spend.cut()                          # not the head: stays, passes on
        self.assertEqual(host.hook(host, "x"), "x")
        front.cut()
        self.assertEqual(host.hook(host, "x"), "x")
        self.assertIsNone(host.hook)


# --------------------------------------------------------------------------- #
class FrameTests(unittest.TestCase):
    def screen(self):
        scr = Screen(8, 3)
        scr.fill(0, 0, 8, 3, " ", "text", "winBg")
        scr.text(0, 0, "a漢b字", "accent", "winBg2", BOLD)
        scr.text(1, 2, "xyz", "#102030", "~winBg")
        return scr

    def test_grab_copies_and_put_writes_back(self):
        scr = self.screen()
        frame = fx.Frame.grab(scr)
        self.assertEqual((frame.cols, frame.rows), (8, 3))
        self.assertTrue(frame.fits(scr))
        self.assertTrue(frame.same(scr))
        self.assertEqual(frame.ch[:6], ["a", "漢", "", "b", "字", ""])
        self.assertIsNot(frame.ch, scr.ch)
        scr.fill(0, 0, 8, 3, "#", "text", "winBg")           # the screen moves on
        self.assertEqual(frame.ch[:6], ["a", "漢", "", "b", "字", ""])
        self.assertFalse(frame.same(scr))
        frame.put(scr)
        self.assertTrue(frame.same(scr))
        self.assertEqual(frame, fx.Frame.grab(scr))
        self.assertEqual(frame.cell(1, 0), ("漢", "accent", "winBg2", BOLD))
        self.assertEqual(frame.cell(2, 0)[0], "")
        self.assertRaises(IndexError, frame.cell, 8, 0)

    def test_put_keeps_a_wide_glyph_and_its_placeholder(self):
        frame = fx.Frame.grab(self.screen())
        for x, y in ((0, 0), (3, 1), (-1, 0), (-2, 0), (4, 0), (5, 0), (0, -1), (9, 9)):
            with self.subTest(at=(x, y)):
                big = Screen(12, 5)
                big.fill(0, 0, 12, 5, ".", "text", "winBg")
                frame.put(big, x, y)
                for yy in range(5):
                    for xx in range(12):
                        got = big.ch[yy * 12 + xx]
                        fx_, fy = xx - x, yy - y
                        if not (0 <= fx_ < 8 and 0 <= fy < 3):
                            self.assertEqual(got, ".", (xx, yy))
                            continue
                        want = frame.ch[fy * 8 + fx_]
                        if want == "" and xx == 0:
                            want = " "              # the glyph is off the screen
                        elif want in ("漢", "字") and xx == 11:
                            want = " "              # its placeholder is
                        self.assertEqual(got, want, (xx, yy))
                # every placeholder on the screen follows its glyph
                for i, c in enumerate(big.ch):
                    if c == "":
                        self.assertIn(big.ch[i - 1], ("漢", "字"))

    def test_row_gives_what_cells_takes(self):
        scr = self.screen()
        frame = fx.Frame.grab(scr)
        ch, fg, bg, at = frame.row(0)
        self.assertEqual(len(ch), 8)
        self.assertEqual((ch[1], fg[1], bg[1], at[1]), ("漢", "accent", "winBg2", BOLD))
        self.assertEqual(frame.row(2, 1, 4)[0], ["x", "y", "z"])
        self.assertEqual(frame.row(2, 6, 99)[0], [" ", " "])
        self.assertEqual(frame.row(2, -5, 2)[0], [" ", "x"])
        self.assertEqual(frame.row(2, 5, 3), ([], [], [], []))
        self.assertEqual(frame.row(3), ([], [], [], []))
        self.assertEqual(frame.row(-1), ([], [], [], []))
        other = Screen(8, 3)
        for y in range(3):
            other.cells(0, y, *frame.row(y))
        self.assertTrue(frame.same(other))
        # a slice through a wide glyph: the screen writes a blank for the half
        other.cells(0, 1, *frame.row(0, 2, 6))
        self.assertEqual(other.ch[8:12], [" ", "b", "字", ""])

    def test_sizes_and_blank_frames(self):
        frame = fx.Frame(4, 2)
        self.assertEqual(frame.ch, [" "] * 8)
        self.assertEqual((frame.fg[0], frame.bg[0], frame.at[0]), ("text", "winBg", 0))
        self.assertFalse(frame.fits(Screen(4, 3)))
        self.assertFalse(frame.same(Screen(4, 3)))
        self.assertTrue(frame.fits(fx.Frame(4, 2)))
        self.assertNotEqual(frame, fx.Frame(2, 4))
        self.assertEqual(fx.Frame.grab(frame), frame)
        self.assertIsNot(fx.Frame.grab(frame).ch, frame.ch)
        empty = fx.Frame(0, 0)
        empty.put(Screen(3, 3))
        self.assertEqual(empty.row(0), ([], [], [], []))

    def test_toned_is_the_same_picture_in_any_theme(self):
        frame = fx.Frame.grab(self.screen())
        toned = frame.toned(fx.Tones(PAL))
        self.assertEqual(toned.ch, frame.ch)
        self.assertEqual(toned.at, frame.at)
        other = fx.Tones(THEMES["dracula"])
        for i in range(len(frame.ch)):
            self.assertEqual(other.rgb(toned.fg[i]), fx.Tones(PAL).rgb(frame.fg[i]))
            self.assertEqual(other.rgb(toned.bg[i]), fx.Tones(PAL).rgb(frame.bg[i]))


class TonesTests(unittest.TestCase):
    def test_roles_literals_and_shades(self):
        from console_ui.screen import resolve_color
        tones = fx.Tones(PAL)
        for color in ("text", "winBg", "accent", "#102030", "~winBg", "~#808080", "no such role",
                      None):
            with self.subTest(color=color):
                want = resolve_color(PAL, color)
                self.assertEqual(tones.rgb(color), want)
                self.assertEqual(tones.rgb[color], want)
                self.assertEqual(tones.hex(color), "#%02x%02x%02x" % want)
                self.assertEqual(tones.hex[color], "#%02x%02x%02x" % want)
        row = ["text", "#102030", "~winBg", "text"]
        self.assertEqual(tones.hexes(row), [tones.hex(c) for c in row])
        self.assertEqual(tones.rgbs(row), [tones.rgb(c) for c in row])
        self.assertEqual(tones.hexes(reversed(row)), [tones.hex(c) for c in row][::-1])

    def test_fits_one_palette_as_it_was(self):
        palette = dict(PAL)
        tones = fx.Tones(palette)
        self.assertTrue(tones.fits(palette))
        self.assertFalse(tones.fits(dict(palette)))          # another palette object
        self.assertFalse(tones.fits(THEMES["dracula"]))
        palette["text"] = "#123456"                          # edited in place
        self.assertFalse(tones.fits(palette))

    def test_the_memo_starts_again_at_the_limit(self):
        tones = fx.Tones(PAL)
        for n in range(fx.Tones.LIMIT + 50):
            tones.hex("#%06x" % n)
        self.assertLessEqual(len(tones.hex), fx.Tones.LIMIT + 1)
        self.assertLessEqual(len(tones.rgb), fx.Tones.LIMIT + 1)
        self.assertEqual(tones.hex("#00ff01"), "#00ff01")


# --------------------------------------------------------------------------- #
class PlayTests(_Case):
    def test_build_installs_a_host_and_no_hook(self):
        app = self.app
        self.assertIsInstance(app.fx, fx.FxHost)
        self.assertIs(fx.of(app), app.fx)
        self.assertIs(fx.install(app), app.fx)               # again: the same one
        self.assertIsNone(DemoApp.fx)
        self.assertEqual(app.fx.effects, ())
        self.assertFalse(app.fx.animating)
        self.assertIsNone(app.after_draw)
        self.assertIs(app.fx.tick(1.0), False)
        self.assertIs(app.on_tick(), False)                  # a still page: nothing moved

    def test_an_effect_shows_and_the_screen_comes_back_cell_for_cell(self):
        for size in SIZES:
            with self.subTest(size=size):
                app = self.build(size)
                before = _frame(app)
                self.assertEqual(_cells(_frame(app)), _cells(before))        # a still page
                effect = app.fx.play(Mirror())
                during = _frame(app)
                cols, rows = size
                self.assertNotEqual(during.ch, before.ch)
                tones = app.fx.tones()
                for y in range(rows):
                    a, e = y * cols, (y + 1) * cols
                    self.assertEqual(during.ch[a:e], _backwards(before.ch[a:e]), y)
                    self.assertEqual(during.bg[a:e], tones.hexes(reversed(before.bg[a:e])), y)
                    self.assertEqual(during.at[a:e], before.at[a:e][::-1], y)
                self.assertIn("字", during.ch)                # wide glyphs live through it
                self.assertEqual(during.ch[during.ch.index("字") + 1], "")
                # the menu row and the status row are the effect's too
                self.assertEqual(during.row(0), before.row(0)[::-1])
                self.assertNotEqual(before.row(0), before.row(0)[::-1])
                self.assertEqual(during.row(rows - 1), before.row(rows - 1)[::-1])
                self.assertEqual(_cells(_frame(app)), _cells(during))        # and it holds
                self.assertTrue(app.fx.drop(effect))
                self.assertEqual(_cells(_frame(app)), _cells(before))
                self.assertIsNone(app.after_draw)

    def test_the_frame_before_and_after_through_the_real_loop(self):
        app = self.app
        harness = Harness(app, size=SIZE)
        before = harness.run([[]])[-1]
        effect = app.fx.play(Stamp("#"))
        during = harness.run([[]])[-1]
        self.assertEqual(during.row(0), "#" * SIZE[0])
        self.assertEqual(during.cell(5, 0), ("#", "#ffffff", "#000000", BOLD))
        self.assertEqual(during.ch[SIZE[0]:], before.ch[SIZE[0]:])
        app.fx.drop(effect)
        after = harness.run([[]])[-1]
        self.assertEqual(_cells(after), _cells(before))

    def test_play_and_drop(self):
        host, log = self.app.fx, []
        one = Stamp("1", log=log)
        self.assertIs(host.play(one), one)
        self.assertEqual(log, [("start", "1")])
        self.assertEqual(one.t0, self.now[0])
        self.assertTrue(host.playing(one))
        self.assertIs(host.play(one), one)                   # again: nothing
        self.assertEqual(host.effects, (one,))
        self.assertEqual(log, [("start", "1")])
        self.assertFalse(host.drop(Stamp("2")))              # not playing
        self.assertTrue(host.drop(one))
        self.assertEqual(log, [("start", "1"), ("stop", "1")])
        self.assertFalse(host.drop(one))
        self.assertEqual(log, [("start", "1"), ("stop", "1")])
        self.assertEqual(host.effects, ())

    def test_play_and_drop_ask_for_a_frame(self):
        app = self.app
        Harness(app, size=SIZE).run([[]])
        self.assertFalse(app._needs_paint)
        effect = app.fx.play(Stamp(animating=False))
        self.assertTrue(app._needs_paint)
        Harness(app, size=SIZE).run([[]])
        self.assertFalse(app._needs_paint)
        app.fx.drop(effect)
        self.assertTrue(app._needs_paint)

    def test_layers_paint_in_order(self):
        host, log = self.app.fx, []
        marks = (("o", fx.OVERLAY), ("e", fx.EFFECT), ("w", fx.WATCH), ("r", fx.RECORD),
                 ("f", fx.EFFECT), ("x", 5))
        for mark, layer in marks:
            host.play(Stamp(mark, layer=layer, log=log))
        self.assertEqual([e.mark for e in host.effects], ["w", "x", "e", "f", "r", "o"])
        del log[:]
        frame = _frame(self.app)
        self.assertEqual(log, [("paint", m) for m in "wxefro"])
        self.assertEqual(frame.row(0), "o" * SIZE[0])        # the top layer wins
        host.drop(host.effects[-1])
        self.assertEqual(_frame(self.app).row(0), "r" * SIZE[0])
        self.assertEqual((fx.WATCH, fx.EFFECT, fx.RECORD, fx.OVERLAY), (0, 10, 90, 100))
        self.assertEqual(fx.Effect.layer, 10)
        self.assertTrue(fx.Effect.animating)

    def test_a_finished_effect_is_removed(self):
        app, host, log = self.app, self.app.fx, []
        short = host.play(Stamp("s", seconds=0.3, log=log))
        keeps = host.play(Stamp("k", animating=False, log=log))
        self.assertEqual(self.wait(0.2), [None, None])       # animating: a frame per tick
        self.assertTrue(host.playing(short))
        got = self.wait(0.3)
        self.assertEqual(got, [None, False, False])          # the tick that ended it, then rest
        self.assertFalse(host.playing(short))
        self.assertEqual(host.effects, (keeps,))
        self.assertEqual(log.count(("stop", "s")), 1)
        self.assertEqual(short.steps, 3)
        self.assertEqual(keeps.steps, 5)                     # stepped though it does not animate
        self.assertIsNotNone(app.after_draw)                 # one effect is left
        host.clear()
        self.assertIsNone(app.after_draw)
        self.assertEqual(log.count(("stop", "k")), 1)

    def test_step_returning_none_keeps_the_effect(self):
        class Quiet(fx.Effect):
            def step(self, app, now):
                return None

        effect = self.app.fx.play(Quiet())
        self.wait(1.0)
        self.assertTrue(self.app.fx.playing(effect))

    def test_an_effect_played_from_a_paint_paints_in_the_same_frame(self):
        host, log = self.app.fx, []
        child = Stamp("c", log=log)

        class Watch(fx.Effect):
            layer, animating = fx.WATCH, False

            def paint(self, app, scr):
                log.append(("paint", "w"))
                app.fx.play(child)

        host.play(Watch())
        frame = _frame(self.app)
        self.assertEqual(log, [("paint", "w"), ("start", "c"), ("paint", "c")])
        self.assertEqual(frame.row(0), "c" * SIZE[0])
        del log[:]
        _frame(self.app)
        self.assertEqual(log, [("paint", "w"), ("paint", "c")])

    def test_an_effect_that_drops_itself_or_another_in_a_paint(self):
        host, log = self.app.fx, []
        victim = Stamp("v", log=log)

        class Once(fx.Effect):
            layer = 5

            def paint(self, app, scr):
                log.append(("paint", "once"))
                app.fx.drop(victim)
                app.fx.drop(self)

        host.play(victim)
        host.play(Once())
        frame = _frame(self.app)
        self.assertEqual(log, [("start", "v"), ("paint", "once"), ("stop", "v")])
        self.assertEqual(host.effects, ())
        self.assertIsNone(self.app.after_draw)
        self.assertNotIn("v", frame.row(0)[:3])

    def test_a_paint_that_raises_drops_the_effect(self):
        app, log = self.app, []
        before = _frame(app)

        class Broken(Stamp):
            def paint(self, app, scr):
                raise RuntimeError("broken effect")

        app.fx.strict = True                    # a test wants to see the exception
        app.fx.play(Broken("b", log=log))
        with self.assertRaises(RuntimeError):
            _frame(app)
        self.assertEqual(app.fx.effects, ())
        self.assertEqual(log, [("start", "b"), ("stop", "b")])
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)
        self.assertEqual(_cells(_frame(app)), _cells(before))

    def test_a_faulty_effect_does_not_end_the_demo_and_the_fault_is_kept(self):
        app, log = self.app, []
        before = _frame(app)
        self.assertFalse(app.fx.strict)
        self.assertIsNone(app.fx.error)

        class BadPaint(Stamp):
            def paint(self, app, scr):
                raise RuntimeError("broken paint")

        class BadStep(Stamp):
            def step(self, app, now):
                raise ValueError("broken step")

        good = app.fx.play(Stamp("g", layer=fx.WATCH, animating=False, log=log))
        bad = app.fx.play(BadPaint("p", log=log))
        _frame(app)                             # no exception: the frame is composed
        self.assertIs(app.fx.error[0], bad)
        self.assertIsInstance(app.fx.error[1], RuntimeError)
        self.assertEqual(app.fx.effects, (good,))   # the other effect plays on
        self.assertIn(("stop", "p"), log)
        worse = app.fx.play(BadStep("s", log=log))
        self.assertTrue(app.fx.tick(self.now[0]))   # a frame: the effect went
        self.assertIs(app.fx.error[0], worse)
        self.assertIsInstance(app.fx.error[1], ValueError)
        self.assertEqual(app.fx.effects, (good,))
        app.fx.drop(good)
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)
        self.assertEqual(_cells(_frame(app)), _cells(before))

    def test_a_start_that_raises_leaves_nothing_behind(self):
        app = self.app

        class Broken(fx.Effect):
            def start(self, app, now):
                raise RuntimeError("no start")

        with self.assertRaises(RuntimeError):
            app.fx.play(Broken())
        self.assertEqual(app.fx.effects, ())
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)

    def test_tones_follow_the_palette(self):
        app = self.app
        tones = app.fx.tones()
        self.assertIs(app.fx.tones(), tones)
        self.assertEqual(tones.hex("accent"), "#%02x%02x%02x" % tones.rgb("accent"))
        app.set_theme("dracula")
        other = app.fx.tones()
        self.assertIsNot(other, tones)
        self.assertIs(other.palette, app.palette)
        app.palette = dict(app.palette)
        mine = app.fx.tones()
        app.palette["accent"] = "#010203"                    # Theme morph edits it in place
        self.assertEqual(app.fx.tones().hex("accent"), "#010203")
        self.assertIsNot(app.fx.tones(), mine)

    def test_an_effect_paints_over_an_open_dialog(self):
        app = self.app

        def dialog(scr):
            scr.fill(0, 0, scr.cols, 3, "D", "text", "winBg2")

        app.overlay = dialog
        self.assertEqual(_frame(app).row(0), "D" * SIZE[0])
        app.fx.play(Stamp("#"))
        frame = _frame(app)
        self.assertEqual(frame.row(0), "#" * SIZE[0])
        self.assertEqual(frame.row(1), "D" * SIZE[0])
        app.overlay = None

    def test_a_playing_tour_keeps_its_caption_bar_on_top(self):
        app = self.app

        class Tour:
            alive = True

            def draw(self, app, scr):
                scr.cells(0, scr.rows - 2, "T" * scr.cols, "#ffffff", "#000000")

        app.tour = Tour()
        try:
            app.fx.play(Stamp("#", layer=fx.OVERLAY))

            class Cover(fx.Effect):
                def paint(self, app, scr):
                    scr.fill(0, 0, scr.cols, scr.rows, "x", "text", "winBg")

            app.fx.play(Cover())
            frame = _frame(app)
            self.assertEqual(frame.row(0), "#" * SIZE[0])
            self.assertEqual(frame.row(SIZE[1] - 2), "T" * SIZE[0])
            app.tour.alive = False
            self.assertEqual(_frame(app).row(SIZE[1] - 2), "x" * SIZE[0])
        finally:
            app.tour = None
            app.fx.clear()

    def test_uninstall(self):
        app, log = self.app, []
        app.fx.play(Stamp("a", log=log))
        app.fx.play(Stamp("b", layer=fx.OVERLAY, log=log))
        fx.uninstall(app)
        self.assertIsNone(app.fx)
        self.assertEqual(log[-2:], [("stop", "b"), ("stop", "a")])
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)
        self.assertIs(app.on_tick(), False)                  # ticks without a host: fine
        fx.uninstall(app)


# --------------------------------------------------------------------------- #
class HookAndRateTests(_Case):
    def state(self, app=None):
        app = self.app if app is None else app
        return (app.after_draw, app.before_draw, app.mouse_capture, app.key_capture,
                app.tick_interval)

    def test_the_hook_and_the_rate_are_the_hosts_only_while_it_plays(self):
        app, host = self.app, self.app.fx
        before = self.state()
        self.assertEqual(before[4], 0.5)                     # the page's own rate
        self.assertIsNone(before[0])
        effect = host.play(Stamp())
        self.assertIsNotNone(app.after_draw)
        self.assertEqual(app.tick_interval, fx.FX_TICK)
        self.assertEqual(fx.FX_TICK, 0.04)
        self.assertEqual(self.state()[1:4], before[1:4])     # nothing else is touched
        host.drop(effect)
        self.assertEqual(self.state(), before)
        for _ in range(3):                                   # and again and again
            host.drop(host.play(Stamp()))
            self.assertEqual(self.state(), before)

    def test_an_effect_that_does_not_animate_leaves_the_rate(self):
        app, host = self.app, self.app.fx
        effect = host.play(Stamp(animating=False))
        self.assertIsNotNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)
        self.assertFalse(host.animating)
        self.assertEqual(self.wait(1.0, step=0.5), [False, False])
        effect.animating = True                              # it finds something to fade
        self.assertEqual(self.wait(0.5, step=0.5), [None])
        self.assertEqual(app.tick_interval, fx.FX_TICK)
        effect.animating = False
        self.assertEqual(self.wait(0.04, step=0.04), [False])
        self.assertEqual(app.tick_interval, 0.5)

    def test_an_effect_that_turns_animating_in_a_paint_is_paced_at_once(self):
        app = self.app

        class Flash(fx.Effect):
            animating = False

            def paint(self, app, scr):
                self.animating = True

        app.fx.play(Flash())
        self.assertEqual(app.tick_interval, 0.5)
        _frame(app)
        self.assertEqual(app.tick_interval, fx.FX_TICK)

    def test_the_rate_of_the_page_that_is_mounted_comes_back(self):
        app, host = self.app, self.app.fx
        effect = host.play(Stamp())
        page = app.current_page()
        page.tick_interval = 0.25                            # the page asks for another rate
        app.pm.refresh()                                     # a remount sets it
        self.assertEqual(app.tick_interval, 0.25)
        self.wait(0.1)
        self.assertEqual(app.tick_interval, fx.FX_TICK)      # the host has it again
        host.drop(effect)
        self.assertEqual(app.tick_interval, 0.25)
        page.tick_interval = None                            # no rate of its own: the app's
        host.drop(host.play(Stamp()))
        self.assertEqual(app.tick_interval, app.base_tick_interval)

    def sleep(self):
        self.wait(self.app.idle_seconds, step=1.0)
        self.assertTrue(self.app.saver.showing)

    def test_with_the_screensaver_in_every_order(self):
        """The saver and an effect start and stop in the four possible
        orders: both paint while both are up, the tick rate is the faster
        one that is still wanted, and at the end the app is as it was."""
        for order in ("fx saver /saver /fx", "fx saver /fx /saver",
                      "saver fx /fx /saver", "saver fx /saver /fx"):
            with self.subTest(order=order):
                app = self.app = self.build()
                host, sv = app.fx, app.saver
                before = self.state()
                clean = _frame(app)
                effect = Stamp("#")
                log = effect.log
                for what in order.split():
                    if what == "fx":
                        host.play(effect)
                    elif what == "saver":
                        self.wait(app.idle_seconds + 1.0, step=1.0)
                        self.assertTrue(sv.showing)
                    elif what == "/fx":
                        host.drop(effect)
                    else:
                        sv.stop()
                    playing, showing = host.playing(effect), sv.showing
                    want = (fx.FX_TICK if playing else saver.TICK if showing else 0.5)
                    del log[:]
                    frame = _frame(app)          # the loop composes after each of these
                    self.assertEqual(app.tick_interval, want, what)
                    self.assertEqual(("paint", "#") in log, playing, what)
                    if showing:
                        self.assertGreater(frame.text().count("▀"), SIZE[0] * SIZE[1] // 2)
                    self.wait(0.2)                           # ticks change nothing of this
                    self.assertEqual(app.tick_interval, want, what)
                    self.assertEqual((host.playing(effect), sv.showing), (playing, showing))
                self.assertEqual(_cells(_frame(app)), _cells(clean))
                self.assertEqual(self.state(), before)

    def test_a_key_wakes_the_saver_and_the_effect_plays_on(self):
        app, host = self.app, self.app.fx
        effect = host.play(Stamp(animating=False))
        self.sleep()
        app._dispatch("x")
        self.assertFalse(app.saver.showing)
        self.assertTrue(host.playing(effect))
        self.assertEqual(_frame(app).row(0), "#" * SIZE[0])
        host.drop(effect)
        _frame(app)
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, 0.5)


# --------------------------------------------------------------------------- #
def loop_run(app, secs, clock, each=None, step=0.01):
    """Run the real loop for ``secs`` of a made-up clock. Returns the
    transport (``frames``: what was written, with its time) and the number
    of frames composed."""
    tp = tour.CastTransport(app.cols, app.rows, clock, step=step)
    app.transport = tp
    app.clock = clock
    app.EOF_EMPTY_BATCHES = float("inf")
    app.caret_blink = 0.0
    app.idle_seconds = None
    end = clock.t + secs
    seen = {"composed": 0}
    compose = app._compose

    def counted(*args, **kw):
        if not tp.closing:
            seen["composed"] += 1
        return compose(*args, **kw)

    app._compose = counted

    def each_pass(t):
        if each is not None and not t.closing:
            each(t)
        if clock.t >= end and not t.closing:
            t.closing = True
            app.quit()

    tp.each_pass = each_pass
    try:
        with tour._made_up_time(clock):
            app.run()
    finally:
        del app._compose
    return tp, seen["composed"]


class LoopTests(unittest.TestCase):
    """Through ``App.run``: who composes frames, and when nothing does."""

    def setUp(self):
        i18n.reset()
        self.clock = tour._Clock()
        app = self.app = demo.build(*SIZE, static=True, page="still", registry=_registry())
        app.static = False
        app.recording = True
        app.clock = self.clock
        app.pm.refresh()

    def tearDown(self):
        i18n.reset()

    def written(self, tp, since=0.0):
        return sum(len(s) for t, s in tp.frames if t > since)

    def test_no_effect_no_frames(self):
        tp, composed = loop_run(self.app, 3.0, self.clock)
        self.assertEqual(self.written(tp, 0.6), 0)
        self.assertLessEqual(composed, 2)                    # the first frame

    def test_an_effect_that_does_not_animate_keeps_a_still_page_silent(self):
        app = self.app
        effect = app.fx.play(Stamp(animating=False))
        tp, composed = loop_run(app, 3.0, self.clock)
        self.assertEqual(self.written(tp, 0.6), 0)
        self.assertLessEqual(composed, 2)
        self.assertGreaterEqual(effect.steps, 5)             # at the page's rate, 0.5 s
        self.assertLessEqual(effect.steps, 7)
        self.assertEqual(app.screen.ch[:SIZE[0]], ["#"] * SIZE[0])

    def test_an_animating_effect_gets_a_frame_per_tick_and_then_silence(self):
        app = self.app

        seen = {}

        class Count(Stamp):
            def paint(self, app, scr):
                scr.cells(0, 0, ("%04d" % self.steps).ljust(scr.cols), "#ffffff", "#000000")

            def stop(self, app):
                seen["ended"] = app.clock()

        effect = app.fx.play(Count(seconds=1.0))

        def each(tp):
            if "ended" in seen and "rate" not in seen:
                seen["rate"] = app.tick_interval

        tp, composed = loop_run(app, 3.0, self.clock, each=each)
        # 1 s at 0.04 s a tick: about 25 steps, each one a frame that differs
        self.assertGreaterEqual(effect.steps, 22)
        self.assertLessEqual(effect.steps, 27)
        self.assertGreaterEqual(composed, effect.steps - 1)
        self.assertLessEqual(composed, effect.steps + 3)
        self.assertAlmostEqual(seen["ended"], 1.0, delta=0.1)
        self.assertEqual(seen["rate"], 0.5)                  # the page's rate is back
        self.assertGreater(self.written(tp, 0.0), 0)
        # the frame that takes the effect off the screen, then nothing
        self.assertEqual(self.written(tp, seen["ended"] + 0.6), 0)
        self.assertNotEqual(app.screen.ch[:4], list("%04d" % effect.steps))
        self.assertIsNone(app.after_draw)

    def test_effects_step_and_paint_while_a_message_box_is_open(self):
        app = self.app
        effect = app.fx.play(Stamp("#"))
        seen = {"steps": 0, "rows": []}

        def each(tp):
            if app.overlay is not None:
                seen.setdefault("from", effect.steps)
                seen["steps"] = effect.steps - seen["from"]
                seen["rows"].append("".join(app.screen.ch[:SIZE[0]]))

        app.post(app.message_box, "info", "Title", ["a line of the box"])
        loop_run(app, 1.0, self.clock, each=each)
        self.assertGreater(seen["steps"], 10)                # the modal loop ticks the host
        self.assertEqual(set(seen["rows"][1:]), {"#" * SIZE[0]})


if __name__ == "__main__":
    unittest.main()
