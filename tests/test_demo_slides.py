"""
The slide deck page (demo/usecases/slides.py): nine slides in three
languages, a cut over the slide area on every change, a program on one
slide that takes keys, keys and buttons for the deck, and silence on the
first slide.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import json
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
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.designer import kinds  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from demo.kit import cuts  # noqa: E402
from demo.usecases import slides as page_module  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


def _text(frame):
    return "\n".join(frame.row(y) for y in range(frame.rows))


def _cells(frame):
    return (list(frame.ch), list(frame.fg), list(frame.bg), list(frame.at))


def _rows(frame, y0, y1):
    cols = frame.cols
    return (frame.ch[y0 * cols:y1 * cols], frame.fg[y0 * cols:y1 * cols],
            frame.bg[y0 * cols:y1 * cols], frame.at[y0 * cols:y1 * cols])


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="slides")
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    @property
    def page(self):
        return self.app.page("slides")

    def go_live(self):
        """The same app on a clock the test moves, as a person sees it; the
        page mounted again (its first live entry)."""
        self.clock = [0.0]
        app = self.app
        app.static = False
        app.recording = False
        app.idle_seconds = None
        app.clock = lambda: self.clock[0]
        app.pm.refresh()
        _frame(app)

    def wait(self, seconds, step=0.04):
        end = self.clock[0] + seconds
        got = []
        while self.clock[0] < end - 1e-9:
            self.clock[0] = min(end, self.clock[0] + step)
            got.append(self.app.on_tick())
            _frame(self.app)
        return got

    def fresh(self, index, size=(100, 30)):
        """The frame of a new static app with slide ``index`` (0 based) and
        the cut the live page has now."""
        app = demo.build(size[0], size[1], static=True, page="slides")
        _frame(app)
        app.page("slides").state["kind"] = cuts.KINDS.index(self.page.kind())
        app.pm.refresh()
        if index:
            _send(app, str(index + 1))
        return _frame(app)


# --------------------------------------------------------------------------- #
class DeckTests(_Case):
    def test_the_deck_has_nine_slides_and_starts_on_the_title(self):
        page = self.page
        self.assertEqual(len(page.slides), 9)
        self.assertEqual(len(page_module.SLIDES), 9)
        self.assertEqual([s.hidden for s in page.slides], [False] + [True] * 8)
        text = _text(_frame(self.app))
        self.assertIn("1 / 9", text)
        self.assertIn("▄████▄", text)                       # block letters
        self.assertIn(i18n.t("demo.slides.title.line1"), text)
        self.assertEqual(check.bounds_problems(self.app), [])

    def test_each_slide_shows_its_own_text(self):
        want = {1: "What it is", 2: "What this demo shows", 3: "How to start", 4: "A live chart",
                5: "A program on a slide", 6: "third-party packages", 7: "The keys of this talk",
                8: "Questions?"}
        for index, word in want.items():
            with self.subTest(slide=index + 1):
                text = _text(_send(self.app, str(index + 1)))
                self.assertIn(word, text)
                self.assertIn("%d / 9" % (index + 1), text)
                self.assertEqual(check.bounds_problems(self.app), [])

    def test_the_big_number_is_counted_from_the_library(self):
        text = _text(_send(self.app, "7"))
        self.assertIn("▄████▄", text)
        self.assertIn("%d themes" % len(THEMES), text)
        self.assertIn("%d kinds of widget" % len(kinds()), text)

    def test_the_right_keys_move_on_and_the_left_keys_move_back(self):
        app, page = self.app, self.page
        for key in ("PGDN", " ", "RIGHT"):
            _send(app, key)
        self.assertEqual(page.index(), 3)
        for key in ("PGUP", "LEFT"):
            _send(app, key)
        self.assertEqual(page.index(), 1)
        _send(app, "END")
        self.assertEqual(page.index(), 8)
        _send(app, "PGDN")
        self.assertEqual(page.index(), 8)                   # the end stays the end
        _send(app, "HOME")
        self.assertEqual(page.index(), 0)
        _send(app, "PGUP")
        self.assertEqual(page.index(), 0)

    def test_digits_jump(self):
        for n in range(1, 10):
            _send(self.app, str(n))
            self.assertEqual(self.page.index(), n - 1)

    def test_c_takes_the_next_cut_and_the_footer_names_it(self):
        app, page = self.app, self.page
        seen = [page.kind()]
        for _ in range(len(cuts.KINDS)):
            frame = _send(app, "c")
            seen.append(page.kind())
            self.assertIn(i18n.t("demo.slides.kind." + page.kind()), frame.row(app.rows - 2))
        self.assertEqual(seen[0], seen[-1])
        self.assertEqual(set(seen), set(cuts.KINDS))

    def test_b_blanks_the_slide_and_brings_it_back(self):
        app, page = self.app, self.page
        _send(app, "3")
        frame = _send(app, "b")
        self.assertTrue(page.blank())
        text = _text(frame)
        self.assertNotIn("What this demo shows", text)
        self.assertIn("3 / 9", text)                        # the footer stays
        frame = _send(app, "B")
        self.assertFalse(page.blank())
        self.assertIn("What this demo shows", _text(frame))
        _send(app, "b", "PGDN")                             # a move ends the blank too
        self.assertFalse(page.blank())
        self.assertEqual(page.index(), 3)

    def test_the_buttons_do_what_the_keys_do_and_enter_goes_on_at_first(self):
        app, page = self.app, self.page
        self.assertIs(app.focused(), page.next_btn)
        _send(app, "ENTER")
        self.assertEqual(page.index(), 1)
        page.next_btn.on_activate(app)
        self.assertEqual(page.index(), 2)
        page.prev_btn.on_activate(app)
        self.assertEqual(page.index(), 1)

    def test_the_slide_survives_a_remount(self):
        app = self.app
        _send(app, "4")
        _send(app, ("RESIZE", 90, 28, None))
        self.assertEqual(self.page.index(), 3)
        self.assertIn("How to start", _text(_frame(app)))

    def test_f2_and_escape_are_the_demos(self):
        _send(self.app, "F2")
        self.assertEqual(self.app.nav.current_id(), "home")


# --------------------------------------------------------------------------- #
class CutTests(_Case):
    def test_a_static_run_changes_slides_without_a_cut_or_a_hook(self):
        app = self.app
        before = app.after_draw
        _send(app, "PGDN")
        self.assertEqual(app.fx.effects, ())
        self.assertIs(app.after_draw, before)

    def test_next_plays_a_cut_that_ends_on_a_fresh_compose_of_the_new_slide(self):
        self.go_live()
        self.wait(1.0)
        app, page = self.app, self.page
        self.assertEqual(self.page.cut, None)
        old = _frame(app)
        _send(app, "PGDN")
        cut = page.cut
        self.assertIsNotNone(cut)
        self.assertTrue(app.fx.playing(cut))
        self.assertEqual(cut.kind, page.kind())
        # the first frame is still the old slide, in the slide area
        x, y, w, h = cut.rect
        self.assertEqual(_rows(_frame(app), y, y + h), _rows(old, y, y + h))
        self.wait(0.2)
        mid = _frame(app)
        new = self.fresh(1)
        self.assertNotEqual(_rows(mid, y, y + h), _rows(old, y, y + h))
        self.assertNotEqual(_cells(mid), _cells(new))
        x, y, w, h = cut.rect
        # the footer, the status row and the menu row are the new slide's at once
        self.assertEqual(_rows(mid, y + h, app.rows), _rows(new, y + h, app.rows))
        self.assertEqual(_rows(mid, 0, y), _rows(new, 0, y))
        self.wait(0.6)
        self.assertFalse(app.fx.playing(cut))
        self.assertEqual(_cells(_frame(app)), _cells(new))
        # the same going back
        _send(app, "PGUP")
        self.wait(1.0)
        self.assertEqual(_cells(_frame(app)), _cells(self.fresh(0)))

    def test_every_kind_ends_on_the_new_slide(self):
        self.go_live()
        self.wait(1.0)
        for _ in cuts.KINDS:
            with self.subTest(kind=self.page.kind()):
                index = self.page.index()
                _send(self.app, "PGDN" if index < 8 else "HOME")
                self.wait(0.7)
                self.assertEqual([e for e in self.app.fx.effects
                                  if isinstance(e, cuts.Cut)], [])
                if self.page.index() == 4:                  # the chart has moved on meanwhile
                    continue
                want = self.fresh(self.page.index())
                self.assertEqual(_cells(_frame(self.app)), _cells(want))
            _send(self.app, "c")

    def test_the_cut_covers_the_slide_area_only(self):
        self.go_live()
        self.wait(1.0)
        _send(self.app, "PGDN")
        x, y, w, h = self.page.cut.rect
        px, py, pw, ph = self.app.page_rect()
        self.assertEqual((x, y, w), (px, py, pw))
        self.assertEqual(h, ph - 1)                         # the footer row stays out

    def test_a_cut_ends_within_half_a_second_and_leaves_the_hooks_as_they_were(self):
        self.go_live()
        self.wait(1.0)
        app = self.app
        keeper = self.page.keeper
        self.assertTrue(app.fx.playing(keeper))
        effects = app.fx.effects
        _send(app, "PGDN")
        self.wait(0.5)
        self.assertEqual(app.fx.effects, effects)           # only the watcher is left
        self.assertEqual(app.tick_interval, self.page.tick_interval)

    def test_quick_keys_start_a_cut_each_and_the_last_one_wins(self):
        self.go_live()
        self.wait(1.0)
        app = self.app
        for key in ("PGDN", "PGDN", "PGDN"):
            _send(app, key)
            self.wait(0.1)
        self.assertEqual(self.page.index(), 3)
        self.assertEqual(len([e for e in app.fx.effects if isinstance(e, cuts.Cut)]), 1)
        self.wait(1.0)
        self.assertEqual(_cells(_frame(app)), _cells(self.fresh(3)))

    def test_the_title_arrives_with_a_cut_on_the_first_live_entry_only(self):
        self.go_live()
        page = self.page
        self.assertIsNotNone(page.cut)
        self.assertTrue(self.app.fx.playing(page.cut))
        self.wait(0.6)
        self.assertFalse(self.app.fx.playing(page.cut))
        self.assertEqual(_cells(_frame(self.app)), _cells(self.fresh(0)))
        self.app.open("guide")
        _frame(self.app)
        self.app.open("slides")
        _frame(self.app)
        self.assertIsNone(self.app.page("slides").cut)

    def test_leaving_takes_the_watcher_the_cut_and_the_keys_back(self):
        self.go_live()
        app, page = self.app, self.page
        hook = app.after_draw
        self.assertIn(page._keys, app.nav.captures())
        _send(app, "PGDN")
        app.open("guide")
        _frame(app)
        self.assertEqual([e for e in app.fx.effects], [])
        self.assertNotIn(page._keys, app.nav.captures())
        self.assertIsNone(page.keeper)
        self.assertIsNone(page.cut)
        self.assertIsNot(app.after_draw, hook)              # the host's link is out again
        self.assertEqual(app.tick_interval, app.base_tick_interval)


# --------------------------------------------------------------------------- #
class ProgramTests(_Case):
    def test_the_program_takes_the_focus_and_its_keys(self):
        app, page = self.app, self.page
        _send(app, "6")
        self.assertIs(app.focused(), page.program)
        inner = page.program.inner
        slider = [w for w in inner.widgets[0].children() if w.kind == "slider"][0]
        bar = [w for w in inner.widgets[0].children() if w.kind == "progress"][0]
        self.assertEqual((slider.value, bar.value), (40, 40))
        _send(app, "RIGHT", "RIGHT", "RIGHT")
        self.assertEqual((slider.value, bar.value), (43, 43))
        self.assertEqual(page.index(), 5)                   # Right did not turn the slide
        _send(app, "LEFT")
        self.assertEqual((slider.value, bar.value), (42, 42))
        _send(app, "END")
        self.assertEqual(slider.value, 100)
        self.assertEqual(page.index(), 5)
        self.assertIn("100%", _text(_frame(app)))
        # its status row is narrow: the slider's hint, not the keys cut at the left
        self.assertEqual(inner.STATUS_KEYS, "")
        self.assertNotIn("Ctrl+Q", _text(_frame(app)).split("\n")[page.program.y
                                                                 + page.program.h - 1])

    def test_tab_moves_inside_the_program_and_enter_presses_its_button(self):
        app, page = self.app, self.page
        _send(app, "6")
        inner = page.program.inner
        slider = [w for w in inner.widgets[0].children() if w.kind == "slider"][0]
        _send(app, "RIGHT", "RIGHT")
        self.assertEqual(slider.value, 42)
        for _ in range(3):
            if inner.focused().kind == "button":
                break
            _send(app, "TAB")
        self.assertEqual(inner.focused().kind, "button")
        self.assertIs(app.focused(), page.program)
        _send(app, "ENTER")
        self.assertEqual(slider.value, 40)
        self.assertEqual(page.index(), 5)

    def test_the_deck_keys_still_work_while_the_program_has_the_focus(self):
        app, page = self.app, self.page
        _send(app, "6", "PGDN")
        self.assertEqual(page.index(), 6)
        _send(app, "6", "PGUP")
        self.assertEqual(page.index(), 4)
        _send(app, "6", "9")
        self.assertEqual(page.index(), 8)
        _send(app, "6", "c")
        self.assertEqual(page.index(), 5)
        self.assertIs(app.focused(), page.program)

    def test_ctrl_g_gives_the_keys_back_to_the_buttons(self):
        app, page = self.app, self.page
        _send(app, "6")
        _send(app, "CTRL_G")
        self.assertIsNot(app.focused(), page.program)
        _send(app, "RIGHT")
        self.assertEqual(page.index(), 6)

    def test_the_focus_leaves_the_program_with_its_slide(self):
        app, page = self.app, self.page
        _send(app, "6", "7")
        self.assertIs(app.focused(), page.next_btn)

    def test_f1_f2_and_escape_are_the_demos_on_the_program_slide(self):
        app = self.app
        _send(app, "6")
        frames = Harness(app, size=(100, 30)).run([["F1"], []])
        self.assertIn("a talk given from the terminal", _text(frames[0]))
        _send(app, "F2")
        self.assertEqual(app.nav.current_id(), "home")


# --------------------------------------------------------------------------- #
class ChartTests(_Case):
    def test_the_chart_moves_only_while_its_slide_is_shown(self):
        self.go_live()
        self.wait(1.0)
        page = self.page
        walks = page.state["walks"]
        before = [list(w.values) for w in walks]
        self.wait(2.0)
        self.assertEqual([list(w.values) for w in walks], before)       # not on slide 1
        _send(self.app, "5")
        self.wait(1.0)
        self.wait(2.0)
        after = [list(w.values) for w in walks]
        self.assertNotEqual(after, before)
        self.assertEqual(page.chart.series, after)
        _send(self.app, "6")
        self.wait(1.0)
        held = [list(w.values) for w in walks]
        self.wait(2.0)
        self.assertEqual([list(w.values) for w in walks], held)

    def test_a_static_run_draws_the_chart_once(self):
        _send(self.app, "5")
        walks = self.page.state["walks"]
        before = [list(w.values) for w in walks]
        for _ in range(20):
            self.app.on_tick()
        self.assertEqual([list(w.values) for w in walks], before)

    def test_the_chart_slide_is_the_same_twice_in_static_runs(self):
        a = _cells(self.fresh(4))
        b = _cells(self.fresh(4))
        self.assertEqual(a, b)


# --------------------------------------------------------------------------- #
class LanguageAndSizeTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def test_every_slide_fits_at_two_sizes_in_every_language(self):
        for lang in ("en", "hu", "de", "es", "fr"):
            for size in ((100, 30), (80, 24)):
                i18n.reset()
                os.environ["CONUI_LANG"] = lang
                app = demo.build(size[0], size[1], static=True, page="slides")
                _frame(app)
                for n in range(1, 10):
                    with self.subTest(lang=lang, size=size, slide=n):
                        frame = _send(app, str(n))
                        for y in range(2, frame.rows - 2):
                            self.assertNotIn("…", frame.row(y))
                        self.assertIn("%d / 9" % n, _text(frame))
                        self.assertEqual(check.bounds_problems(app), [])
        os.environ.pop("CONUI_LANG", None)

    def test_the_texts_are_written_in_each_language(self):
        def table(lang):
            path = os.path.join(REPO, "demo", "i18n", "slides", lang + ".json")
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)

        en = table("en")
        for lang, word in (("hu", "Mi ez"), ("de", "Was es ist"),
                           ("es", "Qué es"), ("fr", "Ce que c'est")):
            other = table(lang)
            self.assertEqual(set(other), set(en))
            for key in ("title", "blurb", "title.line1", "what.body", "demo.body", "start.body",
                        "keys.body", "chart.caption", "end.big", "end.line1", "help"):
                self.assertNotEqual(other["demo.slides." + key], en["demo.slides." + key], key)
            i18n.reset()
            os.environ["CONUI_LANG"] = lang
            app = demo.build(100, 30, static=True, page="slides")
            _frame(app)
            self.assertIn(word, _text(_send(app, "2")))
        os.environ.pop("CONUI_LANG", None)

    def test_the_smallest_size_shows_every_slide_and_one_less_shows_the_size_card(self):
        cols, rows = page_module.SlidesPage.min_size
        self.assertLessEqual(cols, 100)
        self.assertLessEqual(rows, 28)
        app = demo.build(cols, rows + 2, static=True, page="slides")
        _frame(app)
        for n in range(1, 10):
            frame = _send(app, str(n))
            self.assertFalse(app.current_page().guarded)
            self.assertEqual(check.bounds_problems(app), [])
            self.assertIn("%d / 9" % n, _text(frame))
        for size in ((cols - 1, rows + 2), (cols, rows + 1)):
            app = demo.build(size[0], size[1], static=True, page="slides")
            _frame(app)
            self.assertTrue(app.current_page().guarded, size)


class IdleTests(unittest.TestCase):
    def test_the_first_slide_writes_nothing_in_a_recorded_and_in_a_live_run(self):
        for live in (False, True):
            with self.subTest(live=live):
                _app, nbytes, composed = idle_run("slides", live_app=live)
                self.assertEqual(nbytes, 0)
                self.assertEqual(composed, 0)


if __name__ == "__main__":
    unittest.main()
