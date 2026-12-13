"""
The Home page: first-frame snapshot, the three lists, the search, opening a
page with Enter or a double click, Esc, the live preview and its recursion
guard, the layout at each size.

The registry here is made in the test (three throwaway pages), so nothing
depends on which real pages exist. Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest
from unittest import mock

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
from console_ui.testing import Harness, assert_frame  # noqa: E402
from console_ui.widgets import Label  # noqa: E402
from demo import home as home_mod  # noqa: E402
from demo.kit.appview import AppView  # noqa: E402
from demo.kit.page import DemoPage, SizeCard  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402

SIZE = (100, 30)
SNAPSHOT = os.path.join(REPO, "tests", "snapshots", "demo_home_first_frame.txt")


def _page(text):
    class Throwaway(DemoPage):
        help = ["help for " + text]

        def content(self, app):
            x, y, _, _ = app.page_rect()
            return [Label(x + 2, y + 1, text + " content")]

    return Throwaway


def _registry():
    return Registry([
        PageInfo("alpha", section="features", order=1, title="Alpha page",
                 blurb="The first throwaway", factory=_page("alpha"), tags=("zebra",)),
        PageInfo("beta", section="features", order=2, title="Beta page",
                 blurb="The second one", factory=_page("beta")),
        PageInfo("gamma", section="lab", order=1, title="Gamma trick",
                 blurb="A lab thing", factory=_page("gamma"), tags=("shader",)),
    ])


def _build(cols=SIZE[0], rows=SIZE[1], static=True, reg=None):
    return demo.build(cols, rows, static=static, registry=_registry() if reg is None else reg)


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _keys(app, *keys):
    for key in keys:
        app._dispatch(key)
    return _frame(app)


def _at(app, column, row):
    """Screen position of the title in ``row`` of list ``column`` (the
    caption under the preview repeats the highlighted title, so a search
    of the frame would find that one first)."""
    plist = app.home.lists[column]
    return plist.x + 2, plist.y + 1 + row


def _rows(app):
    return {plist.section: [p.id for p in plist.rows] for plist in app.home.lists}


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


# --------------------------------------------------------------------------- #
class FirstFrameTests(_Base):
    def test_first_frame_snapshot(self):
        # The subtitle carries the library version: pin it, so a release
        # does not change the picture.
        with mock.patch.object(home_mod, "__version__", "0.0.0"):
            app = _build()
            assert_frame(_frame(app), SNAPSHOT)

    def test_what_the_first_frame_holds(self):
        app = _build()
        frame = _frame(app)
        self.assertEqual(frame.cell(4, 3)[0], "▄")           # the banner, in blocks
        for text in (i18n.t("demo.home.search"), "Alpha page", "The first throwaway",
                     "Beta page", "Gamma trick", i18n.t("demo.home.count.all", n=3),
                     i18n.t("demo.home.empty")):                   # Use cases has no page
            self.assertIsNotNone(frame.find(text), text)
        version = i18n.t("demo.home.subtitle", version=home_mod.__version__)
        self.assertIsNotNone(frame.find(version))
        # the keys line is the last row of the page, the status row names the nav keys
        self.assertIn("Enter", frame.row(app.rows - 2))
        self.assertIn("F2", frame.row(app.rows - 1))
        self.assertEqual(_frame(app).dump(colors=True), frame.dump(colors=True))   # static

    def test_the_lists_come_from_the_registry(self):
        app = _build()
        self.assertEqual(_rows(app), {"features": ["alpha", "beta"], "usecases": [],
                                      "lab": ["gamma"]})
        self.assertEqual([plist.total for plist in app.home.lists], [2, 0, 1])
        self.assertIs(app.focused(), app.home.lists[0])           # ready for Enter
        self.assertEqual(app.home.highlight().id, "alpha")

    def test_an_empty_registry_is_a_quiet_page(self):
        app = _build(reg=Registry([]))
        frame = _keys(app, "ENTER", "DOWN", "x", "BACKSPACE", "ESCAPE")
        self.assertIs(app.pm.current, app.home)
        self.assertEqual(sum(row.count(i18n.t("demo.home.empty"))
                             for row in frame.text().split("\n")), 3)
        self.assertIsNotNone(frame.find(i18n.t("demo.home.preview.none")))
        self.assertIsNone(app.home.highlight())
        self.assertIsNone(app.home.preview.view.inner)
        self.assertEqual(check.bounds_problems(app), [])

    def test_home_has_help(self):
        app = _build()
        lines = app._help_lines(app.page_help, None)
        self.assertGreater(len(lines), 5)
        text = "\n".join(lines)
        for key in ("Esc", "F2", "Ctrl+P", "F10", "F1", "Ctrl+Q", "Alt+←"):
            self.assertIn(key, text)
        # the tour and the screensaver are named with their keys
        for words in ("tour", "Space", "+ -", "--tour", "screensaver", "--no-saver"):
            self.assertIn(words, text)


# --------------------------------------------------------------------------- #
class SearchTests(_Base):
    def test_typing_on_a_list_filters_all_three(self):
        app = _build()
        frame = _keys(app, "g", "a", "m")
        self.assertIs(app.focused(), app.home.search)             # the key took the focus along
        self.assertEqual(app.home.search.value, "gam")
        self.assertEqual(_rows(app), {"features": [], "usecases": [], "lab": ["gamma"]})
        self.assertEqual(app.home.highlight().id, "gamma")        # moved to the list with a match
        self.assertIsNone(frame.find("Alpha page"))
        self.assertIsNotNone(frame.find("Gamma trick"))
        self.assertIsNotNone(frame.find(i18n.t("demo.home.nomatch")))
        self.assertIsNotNone(frame.find(i18n.t("demo.home.count.some", n=1, total=3)))

    def test_search_reads_title_blurb_tag_and_id(self):
        for text, want in (("page", ["alpha", "beta"]), ("second", ["beta"]),
                           ("zebra", ["alpha"]), ("SHADER", ["gamma"]), ("bet", ["beta"]),
                           ("the one", ["beta"]), ("nothing here", [])):
            with self.subTest(text=text):
                app = _build()
                _keys(app, *text)
                self.assertEqual(sorted(sum(_rows(app).values(), [])), want)

    def test_matches_are_marked(self):
        app = _build()
        frame = _keys(app, *"trick")
        x, y = _at(app, 2, 0)
        self.assertEqual(frame.row(y)[x:x + 11], "Gamma trick")
        self.assertEqual(frame.cell(x + 6, y)[1], "hotkey")
        self.assertNotEqual(frame.cell(x, y)[1], "hotkey")

    def test_enter_in_the_search_box_opens_the_match(self):
        app = _build()
        frame = _keys(app, "g", "a", "ENTER")
        self.assertEqual(app.pm.current.info.id, "gamma")
        self.assertIsNotNone(frame.find("gamma content"))

    def test_esc_clears_the_search_before_anything_else(self):
        app = _build()
        _keys(app, "b", "e")
        self.assertEqual(_rows(app)["features"], ["beta"])
        _keys(app, "ESCAPE")
        self.assertEqual(app.home.query, "")
        self.assertEqual(app.home.search.value, "")
        self.assertEqual(_rows(app)["features"], ["alpha", "beta"])
        _keys(app, "ESCAPE")                                      # nothing left to do
        self.assertIs(app.pm.current, app.home)

    def test_down_from_the_search_box_reaches_the_list(self):
        app = _build()
        _keys(app, "UP")                                          # top row: up to the box
        self.assertIs(app.focused(), app.home.search)
        _keys(app, "DOWN")
        self.assertIs(app.focused(), app.home.lists[0])

    def test_search_text_and_highlight_survive_a_remount(self):
        app = _build()
        _keys(app, "RIGHT", *"gam")
        app.pm.refresh()                                          # what a language switch does
        _frame(app)
        self.assertEqual(app.home.search.value, "gam")
        self.assertEqual(_rows(app)["lab"], ["gamma"])
        self.assertEqual(app.home.section, "lab")
        self.assertEqual(app.home.state["query"], "gam")


# --------------------------------------------------------------------------- #
class OpenTests(_Base):
    def test_enter_opens_the_highlighted_page_and_esc_returns(self):
        app = _build()
        frame = _keys(app, "DOWN", "ENTER")
        self.assertEqual(app.pm.current.info.id, "beta")
        self.assertIsNotNone(frame.find("beta content"))
        frame = _keys(app, "ESCAPE")
        self.assertIs(app.pm.current, app.home)
        self.assertIsNotNone(frame.find("Alpha page"))
        self.assertEqual(app.home.highlight().id, "beta")         # where it was
        self.assertIs(app.focused(), app.home.lists[0])
        _keys(app, "ESCAPE")                                      # Home is the root
        self.assertIs(app.pm.current, app.home)

    def test_arrows_move_inside_and_between_the_lists(self):
        app = _build()
        home = app.home
        _keys(app, "DOWN", "DOWN", "DOWN")                        # stops on the last row
        self.assertEqual(home.highlight().id, "beta")
        _keys(app, "RIGHT")                                       # over the empty list
        self.assertEqual((home.section, home.highlight().id), ("lab", "gamma"))
        self.assertIs(app.focused(), home.lists[2])
        _keys(app, "RIGHT")                                       # nothing further right
        self.assertEqual(home.section, "lab")
        _keys(app, "LEFT")                                        # straight across: same row
        self.assertEqual((home.section, home.highlight().id), ("features", "alpha"))
        _keys(app, "END")
        self.assertEqual(home.highlight().id, "beta")
        _keys(app, "HOME")
        self.assertEqual(home.highlight().id, "alpha")
        _keys(app, "END", "ENTER")
        self.assertEqual(app.pm.current.info.id, "beta")

    def test_tab_into_a_list_moves_the_highlight_there(self):
        app = _build()
        _keys(app, "TAB")
        self.assertIs(app.focused(), app.home.lists[2])           # the empty list is no stop
        self.assertEqual(app.home.section, "lab")
        self.assertEqual(app.home.highlight().id, "gamma")

    def test_click_highlights_and_double_click_opens(self):
        app = _build()
        frame = _frame(app)
        x, y = frame.find("Beta page")
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y, 0))
        self.assertIs(app.pm.current, app.home)
        self.assertEqual(app.home.highlight().id, "beta")
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        self.assertEqual(app.pm.current.info.id, "beta")

    def test_two_clicks_on_different_rows_open_nothing(self):
        app = _build()
        _frame(app)
        x, y = _at(app, 0, 0)
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_DOWN", x, y + 1, 0))
        self.assertIs(app.pm.current, app.home)
        self.assertEqual(app.home.highlight().id, "beta")

    def test_wheel_moves_the_highlight(self):
        app = _build()
        _frame(app)
        x, y = _at(app, 0, 0)
        app._dispatch(("MOUSE_WHEEL_DOWN", x, y, None))
        self.assertEqual(app.home.highlight().id, "beta")

    def test_a_click_on_the_preview_opens_the_page(self):
        app = _build()
        _frame(app)
        view = app.home.preview
        app._dispatch(("MOUSE_DOWN", view.x + 5, view.y + 5, 0))
        self.assertEqual(app.pm.current.info.id, "alpha")


# --------------------------------------------------------------------------- #
class PreviewTests(_Base):
    def _shown(self, app):
        _frame(app)
        inner = app.home.preview.view.inner
        return inner, inner.current_page()

    def test_the_preview_is_the_page_not_home(self):
        app = _build()
        inner, page = self._shown(app)
        self.assertEqual(app.home.preview.page_id, "alpha")
        self.assertEqual(page.info.id, "alpha")
        self.assertIsNot(page, inner.home)
        self.assertEqual((inner.cols, inner.rows), (80, 24))      # a 40x12 thumbnail
        self.assertTrue(inner.static)
        self.assertIs(inner.registry, app.registry)
        self.assertIsNotNone(Harness(inner, size=(80, 24)).frame().find("alpha content"))

    def test_the_preview_switches_with_the_highlight(self):
        app = _build()
        first, _ = self._shown(app)
        _keys(app, "DOWN")
        inner, page = self._shown(app)
        self.assertIsNot(inner, first)
        self.assertEqual(page.info.id, "beta")
        _keys(app, "RIGHT")
        self.assertEqual(self._shown(app)[1].info.id, "gamma")
        frame = _keys(app, *"zzz")                                # no match: nothing to show
        self.assertIsNone(app.home.preview.view.inner)
        self.assertIsNotNone(frame.find(i18n.t("demo.home.preview.none")))

    def test_the_caption_names_the_highlighted_page(self):
        app = _build()
        frame = _keys(app, "DOWN")
        x, y = frame.find("The second one")
        self.assertGreater(x, 55)                                 # under the preview
        self.assertIn("Beta page", frame.row(y)[55:])

    def test_a_live_preview_waits_for_the_highlight_to_settle(self):
        app = _build(static=False)
        now = [10.0]
        app.clock = lambda: now[0]
        preview = app.home.preview
        _frame(app)
        self.assertEqual(preview.page_id, "alpha")                # the first one: at once
        _keys(app, "DOWN")
        self.assertEqual((preview.page_id, preview.wanted), ("alpha", "beta"))
        now[0] += home_mod.PREVIEW_DELAY / 2
        app.on_tick()
        self.assertEqual(preview.page_id, "alpha")
        now[0] += home_mod.PREVIEW_DELAY
        app.on_tick()
        self.assertEqual(preview.page_id, "beta")
        _frame(app)
        self.assertEqual(preview.view.inner.current_page().info.id, "beta")
        self.assertFalse(preview.view.inner.static)

    def _settle(self, app, now, *keys):
        _keys(app, *keys)
        now[0] += home_mod.PREVIEW_DELAY * 2
        app.on_tick()
        _frame(app)
        return app.home.preview.view.inner

    def test_a_live_preview_keeps_the_pages_it_showed(self):
        app = _build(static=False)
        now = [10.0]
        app.clock = lambda: now[0]
        _frame(app)
        alpha = app.home.preview.view.inner
        beta = self._settle(app, now, "DOWN")
        self.assertIsNot(beta, alpha)
        self.assertIs(self._settle(app, now, "UP"), alpha)       # the same app, not rebuilt
        self.assertIs(self._settle(app, now, "DOWN"), beta)
        self.assertEqual(set(app.home.state["preview_apps"]), {("alpha", i18n.lang)})
        with mock.patch.object(home_mod, "KEEP_APPS", 0):        # off: built every time
            self.assertIsNot(self._settle(app, now, "UP"), alpha)

    def test_a_static_preview_keeps_nothing(self):
        app = _build()
        first, _ = self._shown(app)
        _keys(app, "DOWN")
        _keys(app, "UP")
        self.assertIsNot(self._shown(app)[0], first)
        self.assertNotIn("preview_apps", app.home.state)

    def test_warm_up_runs_once_in_a_live_app_only(self):
        warmed = []
        mod = types.ModuleType("demo_test_warm")
        mod.warm = warmed.append
        reg = _registry()
        reg.find("beta").module = mod.__name__
        sys.modules[mod.__name__] = mod
        try:
            with mock.patch.object(home_mod, "WARM_UP", ("beta",)), \
                    mock.patch.object(home_mod, "_warmed", False):
                self.assertFalse(home_mod.warm_up(_build(reg=reg)))          # static
                rec = demo.build(*SIZE, registry=reg, recording=True)
                self.assertFalse(home_mod.warm_up(rec))                      # recording
                app = _build(static=False, reg=reg)
                ran = []
                app.run_worker = lambda fn, *a, **kw: ran.append(fn)
                app.on_tick()                                                # Home's tick starts it
                self.assertEqual(len(ran), 1)
                self.assertFalse(home_mod.warm_up(app))                      # once per process

                class Worker:
                    cancelled = False

                ran[0](Worker())
                self.assertEqual(warmed, [app])
            with mock.patch.object(home_mod, "WARM_UP", ()), \
                    mock.patch.object(home_mod, "_warmed", False):
                self.assertFalse(home_mod.warm_up(_build(static=False, reg=reg)))   # off
        finally:
            del sys.modules[mod.__name__]

    def test_the_preview_follows_the_theme(self):
        app = _build()
        inner, _ = self._shown(app)
        self.assertEqual(inner.theme_key, app.theme_key)
        app.set_theme("dracula")
        inner, _ = self._shown(app)
        self.assertEqual(inner.theme_key, "dracula")

    def test_home_ticks_the_preview(self):
        ticks = []

        class Ticker(DemoPage):
            def content(self, app):
                return [Label(2, 2, "ticker")]

            def tick(self, app, now):
                ticks.append(now)

        reg = Registry([PageInfo("ticker", section="lab", title="Ticker", blurb="Counts",
                                 factory=Ticker)])
        app = _build(reg=reg)
        app.on_tick()                                             # nothing drawn yet: no app built
        self.assertIsNone(app.home.preview.view.inner)
        self.assertEqual(ticks, [])
        _frame(app)
        app.on_tick()
        app.on_tick()
        self.assertEqual(len(ticks), 2)
        self.assertEqual(app.tick_interval, home_mod.HomePage.tick_interval)

    def test_a_page_that_shows_the_demo_does_not_nest_without_end(self):
        built = []
        real = demo.build

        def counting(*args, **kw):
            app = real(*args, **kw)
            built.append(app)
            return app

        class Inside(DemoPage):
            """The demo inside itself, as the lab's inception page does it."""

            def content(self, app):
                x, y, w, h = app.page_rect()
                self.view = AppView(x, y, w, h, mode="thumb", make=lambda c, r: demo.build(
                    c, r, static=True, registry=app.registry))
                return [self.view]

            def tick(self, app, now):
                self.view.tick()

        reg = Registry([PageInfo("inside", section="lab", title="Inside", blurb="Itself",
                                 factory=Inside)])
        with mock.patch.object(demo, "build", counting):
            app = demo.build(140, 40, static=True, registry=reg)
            _frame(app)
            deepest = AppView(0, 0, 1, 1).max_depth
            self.assertLessEqual(len(built), deepest + 1)         # the outer app and its nest
            for _ in range(5):
                app.on_tick()
                _frame(app)
            self.assertLessEqual(len(built), deepest + 1)         # ticks do not dig deeper
        self.assertEqual(AppView.nesting_depth(), 0)


# --------------------------------------------------------------------------- #
class LayoutTests(_Base):
    def _shown(self, app):
        _frame(app)
        return [type(w).__name__ for w in app.home.root.children()]

    def test_the_preview_comes_with_room(self):
        self.assertNotIn("Preview", self._shown(_build(80, 24)))
        self.assertNotIn("Preview", self._shown(_build(99, 30)))
        self.assertNotIn("Preview", self._shown(_build(120, 26)))
        for size, thumb in (((100, 30), (40, 12)), ((140, 40), (50, 15)), ((180, 50), (60, 18))):
            with self.subTest(size=size):
                app = _build(*size)
                self.assertIn("Preview", self._shown(app))
                view = app.home.preview
                self.assertEqual((view.w, view.h), thumb)
                self.assertEqual(view.x + view.w, size[0] - 1)    # one column of margin
                self.assertEqual(app.home.hero.h, thumb[1])       # the band is as tall

    def test_the_hero_is_a_band_on_a_small_screen(self):
        app = _build(80, 24)
        frame = _frame(app)
        hero = app.home.hero
        self.assertEqual((hero.x, hero.y, hero.w, hero.h), (1, 1, 78, home_mod.HERO_ROWS))
        self.assertIsNotNone(frame.find(home_mod.__version__))    # beside the name
        self.assertEqual(len(app.home.root.children()), 4)        # hero, search, lists, keys

    def test_below_min_size_the_size_card_shows(self):
        cols, rows = home_mod.HomePage.min_size
        fits = _build(cols, rows + 2)
        self.assertFalse(fits.home.guarded)
        for size in ((cols - 1, rows + 2), (cols, rows + 1), (40, 12), (1, 1)):
            with self.subTest(size=size):
                app = _build(*size)
                self.assertTrue(app.home.guarded)
                self.assertIsInstance(app.widgets[0], SizeCard)
                _frame(app)

    def test_nothing_leaves_its_container_at_any_size(self):
        reg = _registry()
        sizes = check.SIZES + ((60, 16), (61, 17), (99, 29), (100, 29), (130, 38), (200, 60))
        self.assertEqual(check.compose_problems(reg, None, sizes), [])

    def test_resizes_through_the_real_loop(self):
        app = _build()
        frames = Harness(app, size=SIZE).run([
            ["DOWN"], [("RESIZE", 80, 24, None)], ["g"], [("RESIZE", 30, 8, None)],
            [("RESIZE", 140, 40, None)], ["BACKSPACE"], ["ENTER"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (140, 40))
        self.assertIsNotNone(frames[3].find(i18n.t("demo.shell.size.title")))
        self.assertEqual(app.pm.current.info.id, "beta")          # the highlight held

    def test_long_titles_and_blurbs_are_cut_not_spilled(self):
        reg = Registry([PageInfo("wide", section="usecases", title="A title " * 12,
                                 blurb="blurb " * 40, factory=_page("wide"),
                                 tags=("[accent]not markup[-]",))])
        for size in ((60, 16), (100, 30)):
            with self.subTest(size=size):
                app = demo.build(*size, static=True, registry=reg)
                frame = _frame(app)
                self.assertEqual(check.bounds_problems(app), [])
                plist = app.home.lists[1]
                row = frame.row(plist.y + 1)
                self.assertIn("…", row[plist.x:plist.x + plist.w])
                self.assertEqual(row[plist.x + plist.w:].strip("· ▀"),
                                 row[plist.x + plist.w:].strip("· ▀").replace("title", ""))


if __name__ == "__main__":
    unittest.main()
