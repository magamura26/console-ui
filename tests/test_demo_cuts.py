"""
Page cuts (demo/kit/cuts.py, demo/lab/cuts.py): one page moves out while
another moves in. Every cut starts on the old page and ends on the new one,
cell for cell; mid-way every row is whole, wide glyphs stay in one piece and
the menu row and the status row are the new page's; the watcher plays one
cut per page change; the page gives back everything it took.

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
from console_ui.widgets import Button, Label  # noqa: E402
from demo import nav  # noqa: E402
from demo.kit import cuts, fx  # noqa: E402
from demo.kit.page import DemoPage  # noqa: E402
from demo.lab import cuts as page_module  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402
from test_conui_wire_fuzz import wide_pairs_intact  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402

SIZES = ((100, 30), (80, 24))


class First(DemoPage):
    tick_interval = 0.5

    def content(self, app):
        x, y, _, _ = app.page_rect()
        return [Button(x + 2, y + 1, "First page"), Label(x + 4, y + 3, "漢字 first 字 x"),
                Label(x + 1, y + 6, "wide 漢漢漢漢漢漢漢漢漢漢漢漢漢漢漢漢 row")]


class Second(DemoPage):
    tick_interval = 0.5

    def content(self, app):
        x, y, w, h = app.page_rect()
        return [Label(x + 7, y + 2, "Second page 字字字 here"),
                Label(x + 3, y + h - 2, "bottom 漢 字 漢")]


def _registry():
    return Registry([PageInfo("first", section="features", order=1, title="First",
                              blurb="One", factory=First),
                     PageInfo("second", section="features", order=2, title="Second",
                              blurb="Two", factory=Second)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _scr(frame):
    """A ``Screen`` holding a testing frame's cells (for wide_pairs_intact)."""
    scr = Screen(frame.cols, frame.rows)
    scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:] = frame.ch, frame.fg, frame.bg, frame.at
    return scr


def _area(frame, rect):
    x, y, w, h = rect
    cols = frame.cols
    out = []
    for yy in range(y, y + h):
        a = yy * cols + x
        out.append((frame.ch[a:a + w], frame.fg[a:a + w], frame.bg[a:a + w], frame.at[a:a + w]))
    return out


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=(100, 30), page="first", reg=None):
        """The demo in front of a person, on a clock the test moves."""
        app = demo.build(size[0], size[1], static=True, page=page,
                         registry=_registry() if reg is None else reg)
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        return app

    def wait(self, app, seconds, step=0.04):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got


# --------------------------------------------------------------------------- #
class MixTests(unittest.TestCase):
    def frames(self, w=23, h=7):
        a, b = Screen(w, h), Screen(w, h)
        a.fill(0, 0, w, h, ".", "text", "winBg")
        b.fill(0, 0, w, h, "#", "accentFg", "accent")
        for y in range(h):
            a.text(y % 3, y, "old 漢字 row %d" % y, "text", "winBg2")
            b.text(w - 12 - y % 2, y, "字new漢 %d" % y, "accent", "winBg")
        return fx.Frame.grab(a), fx.Frame.grab(b)

    def test_every_cut_starts_old_and_ends_new(self):
        old, new = self.frames()
        self.assertEqual(cuts.KINDS, ("slide", "push", "lift", "doors", "zip", "melt", "cube",
                                      "zoom"))
        for kind in cuts.KINDS:
            with self.subTest(kind=kind):
                self.assertEqual(cuts.mix(kind, old, new, 0.0),
                                 [old.row(y) for y in range(old.rows)])
                self.assertEqual(cuts.mix(kind, old, new, 1.0),
                                 [new.row(y) for y in range(new.rows)])

    def test_mid_way_every_row_is_whole_and_wide_glyphs_stay_whole(self):
        for w, h in ((23, 7), (24, 8), (1, 1), (2, 3), (80, 22)):
            old, new = self.frames(max(w, 13), h) if w < 13 else self.frames(w, h)
            for kind in cuts.KINDS:
                for p in (0.01, 0.13, 0.37, 0.5, 0.71, 0.99):
                    with self.subTest(kind=kind, size=(old.cols, h), p=p):
                        rows = cuts.mix(kind, old, new, p)
                        self.assertEqual(len(rows), h)
                        scr = Screen(old.cols, h)
                        for y, (ch, fg, bg, at) in enumerate(rows):
                            self.assertEqual([len(ch), len(fg), len(bg), len(at)], [old.cols] * 4)
                            scr.cells(0, y, ch, fg, bg, at)
                            self.assertEqual(scr.ch[y * old.cols:(y + 1) * old.cols], ch)
                        self.assertTrue(wide_pairs_intact(scr))

    def test_a_cut_moves(self):
        old, new = self.frames()
        for kind in cuts.KINDS:
            with self.subTest(kind=kind):
                mid = cuts.mix(kind, old, new, 0.5)
                self.assertNotEqual(mid, cuts.mix(kind, old, new, 0.0))
                self.assertNotEqual(mid, cuts.mix(kind, old, new, 1.0))

    def test_the_same_cut_twice_is_the_same_picture(self):
        old, new = self.frames()
        self.assertEqual(cuts.mix("melt", old, new, 0.4), cuts.mix("melt", old, new, 0.4))
        self.assertNotEqual(cuts.mix("melt", old, new, 0.4, seed=1),
                            cuts.mix("melt", old, new, 0.4, seed=2))

    def test_errors(self):
        old, new = self.frames()
        self.assertRaises(ValueError, cuts.mix, "spin", old, new, 0.5)
        self.assertRaises(ValueError, cuts.mix, "slide", old, fx.Frame(3, 3), 0.5)
        self.assertRaises(ValueError, cuts.Cut, old, "spin")
        self.assertEqual(cuts.mix("slide", fx.Frame(0, 0), fx.Frame(0, 0), 0.5), [])

    def test_ease(self):
        self.assertEqual((cuts.ease(-1), cuts.ease(0), cuts.ease(1), cuts.ease(2)), (0, 0, 1, 1))
        self.assertAlmostEqual(cuts.ease(0.5), 0.5)
        steps = [cuts.ease(n / 50.0) for n in range(51)]
        self.assertEqual(steps, sorted(steps))

    def test_crop(self):
        old, _ = self.frames()
        got = cuts.crop(old, -2, 5, 6, 4)
        self.assertEqual((got.cols, got.rows), (6, 4))
        self.assertEqual(got.ch[:2], [" ", " "])                  # left of the frame
        self.assertEqual(got.ch[12:], [" "] * 12)                 # below it
        self.assertEqual(got.row(0)[0][2:], old.row(5, 0, 4)[0])
        # a wide glyph cut by either edge becomes a blank
        i = old.ch.index("漢")
        x, y = i % old.cols, i // old.cols
        self.assertEqual(cuts.crop(old, x + 1, y, 3, 1).ch[0], " ")
        self.assertEqual(cuts.crop(old, x - 2, y, 3, 1).ch[2], " ")


# --------------------------------------------------------------------------- #
class CutTests(_Case):
    def pair(self, size):
        """An app on page "second" and a still of page "first" before it."""
        app = self.build(size)
        old = fx.Frame.grab(_frame(app))
        app.open("second")
        clean = _frame(app)
        return app, old, clean

    def test_from_the_old_page_to_the_new_one_cell_for_cell(self):
        for size in SIZES:
            for kind in cuts.KINDS:
                with self.subTest(size=size, kind=kind):
                    app, old, clean = self.pair(size)
                    rect = app.page_rect()
                    x, y, w, h = rect
                    cut = app.fx.play(cuts.Cut(old, kind, 0.4, rect))
                    start = _frame(app)
                    self.assertEqual(_area(start, rect), _area(old, rect))
                    for p in (0.0, 0.25, 0.5, 0.75, 1.0):
                        cut.progress = p
                        got = _frame(app)
                        self.assertEqual(got.row(0), clean.row(0))                   # menu row
                        self.assertEqual(got.row(size[1] - 1), clean.row(size[1] - 1))
                        self.assertTrue(wide_pairs_intact(_scr(got)), p)
                        if 0.0 < p < 1.0:
                            self.assertNotEqual(_area(got, rect), _area(clean, rect))
                    self.assertEqual(_area(got, rect), _area(clean, rect))
                    self.assertEqual(got.ch, clean.ch)
                    self.assertEqual(got.at, clean.at)

    def test_a_cut_ends_by_itself_and_gives_everything_back(self):
        app, old, clean = self.pair((100, 30))
        before = (app.after_draw, app.mouse_capture, app.key_capture, app.hover,
                  app.tick_interval)
        cut = app.fx.play(cuts.Cut(old, "melt", 0.4, app.page_rect()))
        self.assertEqual(app.tick_interval, fx.FX_TICK)
        self.assertIsNotNone(app.after_draw)
        got = self.wait(app, 0.6)
        self.assertFalse(app.fx.playing(cut))
        self.assertEqual(cut.progress, 1.0)
        self.assertEqual(got[-1], False)                         # at rest: nothing moves
        self.assertEqual((app.after_draw, app.mouse_capture, app.key_capture, app.hover,
                          app.tick_interval), before)
        self.assertEqual(_frame(app).ch, clean.ch)

    def test_time_starts_at_the_first_tick(self):
        app, old, _ = self.pair((100, 30))
        self.now[0] = 5.0
        cut = app.fx.play(cuts.Cut(old, "slide", 0.4, app.page_rect()))
        self.now[0] = 9.0                       # a held frame (App.reveal) before the first tick
        app.on_tick()
        self.assertEqual(cut.progress, 0.0)
        self.wait(app, 0.2)
        self.assertAlmostEqual(cut.progress, 0.5, places=6)


class WatchTests(_Case):
    def test_one_cut_per_page_change(self):
        app = self.build()
        watch = app.fx.play(cuts.CutWatch("push", 0.25))
        _frame(app)
        self.assertEqual(watch.cuts, 0)
        app.open("second")
        _frame(app)
        self.assertEqual(watch.cuts, 1)
        cut = watch.cut
        self.assertTrue(app.fx.playing(cut))
        self.assertEqual((cut.kind, cut.seconds, cut.rect), ("push", 0.25, app.page_rect()))
        _frame(app)
        _frame(app)
        self.assertEqual(watch.cuts, 1)                          # frames alone change nothing
        app.pm.refresh()                                         # a remount is not a change
        _frame(app)
        self.assertEqual(watch.cuts, 1)
        self.wait(app, 0.5)
        self.assertFalse(app.fx.playing(cut))
        self.assertIsNone(watch.cut)
        app.pm.back()
        _frame(app)
        self.assertEqual(watch.cuts, 2)
        app.fx.drop(watch)
        self.assertEqual(app.fx.effects, ())
        self.assertIsNone(app.after_draw)

    def test_none_while_a_page_transition_is_set(self):
        app = self.build()
        watch = app.fx.play(cuts.CutWatch())
        _frame(app)
        app.page_transition = "wipe"
        app.open("second")
        _frame(app)
        self.assertEqual(watch.cuts, 0)
        self.assertEqual(len(app.fx.effects), 1)
        app.page_transition = None
        app.open("first")
        _frame(app)
        self.assertEqual(watch.cuts, 1)
        app.fx.drop(watch)
        self.assertEqual(app.fx.effects, ())                    # the cut goes with it

    def test_none_in_a_static_app(self):
        app = demo.build(100, 30, static=True, page="first", registry=_registry())
        watch = app.fx.play(cuts.CutWatch())
        _frame(app)
        app.open("second")
        _frame(app)
        self.assertEqual(watch.cuts, 0)


# --------------------------------------------------------------------------- #
def _hooks(app):
    return (app.after_draw, app.mouse_capture, app.key_capture, app.hover, app.tick_interval,
            app.page_transition, tuple(app.nav.captures()))


class PageTests(_Case):
    def page_app(self, size=(100, 30), transition="dissolve"):
        """The real demo on Home, live, with the page transition a live run
        has."""
        app = demo.build(size[0], size[1], static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        app.page_transition = transition
        _frame(app)
        return app

    def test_the_page_arrives_with_a_cut_from_the_frame_before(self):
        app = self.page_app()
        home = _frame(app)
        app.open("cuts")
        page = app.current_page()
        cut = page.cut
        self.assertIsInstance(cut, cuts.Cut)
        self.assertTrue(app.fx.playing(cut))
        self.assertEqual(cut.kind, "slide")
        self.assertEqual(cut.old.ch, home.ch)
        self.assertIsNone(app.page_transition)                   # held while it arrives
        rect = app.page_rect()
        self.assertEqual(_area(_frame(app), rect), _area(home, rect))
        got = self.wait(app, 1.5)
        self.assertEqual(app.page_transition, "dissolve")        # given back on the next tick
        self.assertFalse(app.fx.playing(cut))
        self.assertEqual(got[-5:], [False] * 5)                   # at rest within 1.5 s
        self.assertIsNone(app.after_draw)
        self.assertEqual(app.tick_interval, app.base_tick_interval)
        # and only on the first entry
        app.open("home")
        app.open("cuts")
        self.assertIsNone(app.current_page().cut)

    def test_a_static_app_plays_nothing(self):
        app = demo.build(100, 30, static=True, page="cuts")
        _frame(app)
        page = app.current_page()
        self.assertIsNone(page.cut)
        self.assertEqual(app.fx.effects, ())
        page.try_cut(app)
        self.assertEqual(app.fx.effects, ())

    def test_enter_on_the_list_and_the_digits_play_a_cut(self):
        app = self.page_app()
        app.open("cuts")
        page = app.current_page()
        self.wait(app, 1.0)
        self.assertIs(app.focused(), page.listing)               # the focus on entry
        app._dispatch("ENTER")
        first = page.cut
        self.assertTrue(app.fx.playing(first))
        self.assertEqual(first.kind, "slide")
        self.assertEqual(first.old.ch, page.home_still(app).ch)  # from Home's still
        app._dispatch("3")
        self.assertFalse(app.fx.playing(first))                  # the new one replaces it
        self.assertEqual(page.cut.kind, "lift")
        self.assertEqual(page.listing.sel, 2)
        self.assertEqual(page.strip.cut, "lift")
        page.speeds.select(2, app)
        app._dispatch("8")
        self.assertEqual((page.cut.kind, page.cut.seconds), ("zoom", 0.8))
        self.wait(app, 1.0)
        self.assertEqual(app.fx.effects, ())

    def test_the_home_still(self):
        app = self.page_app((80, 24))
        app.open("cuts")
        page = app.current_page()
        still = page.home_still(app)
        self.assertEqual((still.cols, still.rows), (80, 24))
        self.assertIs(page.home_still(app), still)
        self.assertIn("Page cuts", "".join(still.ch))            # Home lists this page
        app.set_theme("dracula")
        other = page.home_still(app)
        self.assertIsNot(other, still)
        self.assertNotEqual(other.bg, still.bg)

    def test_the_switch_plays_a_cut_on_every_page_change(self):
        app = self.page_app()
        app.open("cuts")
        page = app.current_page()
        self.wait(app, 1.0)
        page.switch.on = True
        page._flipped(True, app)
        self.assertIsNone(app.page_transition)
        watch = page.state["watch"]
        self.assertTrue(app.fx.playing(watch))
        self.assertIn("open any page", "".join(_frame(app).ch))
        app.open("layout")
        _frame(app)
        self.assertEqual(watch.cuts, 1)
        self.assertTrue(app.fx.playing(watch))                   # it outlives the page
        self.wait(app, 1.0)
        app.open("cuts")
        _frame(app)
        page = app.current_page()
        self.assertTrue(page.switch.on)
        page.switch.on = False
        page._flipped(False, app)
        self.assertFalse(app.fx.playing(watch))
        self.assertEqual(app.page_transition, "dissolve")        # given back

    def test_a_transition_set_later_wins(self):
        app = self.page_app()
        app.open("cuts")
        page = app.current_page()
        self.wait(app, 1.0)
        page.switch.on = True
        page._flipped(True, app)
        watch = page.state["watch"]
        app.open("layout")
        app.page_transition = "wipe"                             # as Effects and bars would
        app.open("charts")
        _frame(app)
        self.assertEqual(watch.cuts, 0)
        app.open("cuts")
        page = app.current_page()
        self.assertFalse(page.switch.on)
        self.assertFalse(app.fx.playing(watch))
        self.assertEqual(app.page_transition, "wipe")

    def test_leave_gives_back_what_the_page_took(self):
        for when in (0.1, 1.0):
            with self.subTest(left_after=when):
                app = self.page_app()
                app.hover = "auto"
                _frame(app)
                before = _hooks(app)
                app.open("cuts")
                self.assertNotEqual(_hooks(app), before)
                self.wait(app, when)
                app.open("home")
                self.assertEqual(_hooks(app), before)
                self.assertEqual(app.fx.effects, ())

    def test_the_film_strip_shows_the_cut_at_four_points(self):
        app = demo.build(100, 30, static=True, page="cuts")
        frame = _frame(app)
        page = app.current_page()
        panes = page.strip.panes()
        self.assertEqual([p[4] for p in panes], [0.2, 0.4, 0.6, 0.8])
        text = frame.text()
        for n in (20, 40, 60, 80):
            self.assertIn("%d %% of the cut" % n, text)
        page.listing.sel = 3
        page._picked(3, app)
        self.assertNotEqual(_frame(app).ch, frame.ch)

    def test_still_means_silent(self):
        _app, nbytes, composed = idle_run("cuts")
        self.assertEqual(nbytes, 0)
        self.assertEqual(composed, 0)

    def test_the_module_names(self):
        self.assertEqual(page_module.PAGE.id, "cuts")
        self.assertEqual(page_module.PAGE.order, 90)
        self.assertEqual(cuts.SPEEDS, (0.25, 0.4, 0.8))
        self.assertIn("cuts", demo.registry.discover().ids())
        self.assertEqual(demo.registry.discover().find("cuts").section, "lab")
        self.assertIs(nav.of(demo.build(40, 12, static=True, page="cuts")).app.current_page()
                      .guarded, True)


if __name__ == "__main__":
    unittest.main()
