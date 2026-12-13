"""
The Layout page (demo/features/layout.py): each control of the Flex
inspector changes the sample's rectangles, the printed call builds the same
layout, the Toggles are polled in tick, the state survives a remount, and
the Grid tab names the variant in force at 130, 90 and 60 columns.

(tests/test_demo_layout.py is the old demo_layout.py's test, so this page's
file has another name.) Headless: nothing reaches a terminal.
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
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402
from demo.features import layout  # noqa: E402


def _rects(widgets):
    return [(w.x, w.y, w.w, w.h) for w in widgets]


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="layout")
        self.page = self.app.pm.current
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def frame(self):
        return check.frame(self.app)

    def cards(self):
        """The sample's shown cards after a fresh frame."""
        self.frame()
        return list(self.page.sample.children())

    def change(self, key, value):
        """Set one control as a person would leave it, then let tick read it."""
        c = self.page.ctl[key]
        if key in ("orientation", "justify", "align", "g_align"):
            options = {"orientation": layout.ORIENTS, "g_align": layout.ALIGN,
                       "justify": layout.JUSTIFY, "align": layout.ALIGN}[key]
            c.select(options.index(value), self.app)
        elif key in ("wrap", "join", "fill", "g_join"):
            c.on = value
        else:
            c.set_value(value, self.app)
        self.app.on_tick()


class FlexControlTests(_Base):
    def test_the_page_opens_on_the_flex_tab_with_four_cards(self):
        self.assertIsInstance(self.page, layout.LayoutPage)
        self.assertEqual(len(self.cards()), 4)
        self.assertIsNotNone(self.frame().find("Flex arguments"))

    def test_orientation_stacks_the_cards(self):
        before = self.cards()
        self.assertEqual(len({c.y for c in before}), 1)          # a row
        self.change("orientation", "v")
        after = self.cards()
        self.assertEqual(len({c.x for c in after}), 1)           # a column
        ys = [c.y for c in after]
        self.assertEqual(ys, sorted(ys))

    def test_gap_and_pad_move_the_cards(self):
        a, b = self.cards()[:2]
        self.assertEqual(b.x - (a.x + a.w), 1)
        self.change("gap", 3)
        a, b = self.cards()[:2]
        self.assertEqual(b.x - (a.x + a.w), 3)
        sample = self.page.sample
        self.assertEqual(a.x, sample.x)
        self.change("pad", 2)
        a = self.cards()[0]
        self.assertEqual((a.x, a.y), (self.page.sample.x + 2, self.page.sample.y + 2))

    def test_justify_places_tracks_that_do_not_grow(self):
        strip = self.page.ctl["sizes"]
        for i in range(len(strip.tokens)):
            strip.tokens[i] = "auto"
        self.app.on_tick()
        start = _rects(self.cards())
        self.change("justify", "end")
        cards = self.cards()
        ix, _iy, iw, _ih = self.page.sample.inner_rect()
        self.assertEqual(cards[-1].x + cards[-1].w, ix + iw)
        self.assertNotEqual(_rects(cards), start)

    def test_align_keeps_the_natural_height(self):
        self.assertEqual({c.h for c in self.cards()}, {self.page.sample.inner_rect()[3]})
        self.change("align", "start")
        cards = self.cards()
        self.assertEqual([c.h for c in cards],
                         [h for _w, h in layout.CARD_SIZES[:len(cards)]])

    def test_cards_count(self):
        self.change("cards", 6)
        self.assertEqual(len(self.cards()), 6)
        self.assertEqual(self.page.ctl["sizes"].count, 6)

    def test_toggles_are_polled_in_tick(self):
        self.page.ctl["join"].on = True              # a Toggle has no callback
        self.assertFalse(self.page.state["join"])
        self.app.on_tick()
        self.assertTrue(self.page.state["join"])
        a, b = self.cards()[:2]
        self.assertEqual(b.x, a.x + a.w - 1)          # one shared border column

    def test_wrap_breaks_the_row(self):
        strip = self.page.ctl["sizes"]
        for i in range(len(strip.tokens)):
            strip.tokens[i] = 20
        self.change("cards", 6)
        self.change("wrap", True)
        cards = self.cards()
        self.assertGreater(len({c.y for c in cards}), 1)

    def test_fill_off_keeps_the_natural_size(self):
        self.change("fill", False)
        self.frame()
        sample = self.page.sample
        nw, nh = sample.natural()
        self.assertEqual((sample.w, sample.h), (nw, nh))
        self.change("fill", True)
        self.frame()
        self.assertEqual(sample is self.page.sample, False)
        self.assertEqual(tuple(self.page.sample.inner_rect()[2:]),
                         tuple(self.page.stage.inner_rect()[2:]))

    def test_the_size_strip_steps_a_cards_track(self):
        strip = self.page.ctl["sizes"]
        strip.pick(3)
        self.assertEqual(strip.tokens[3], 12)
        self.assertEqual(self.cards()[3].w, 12)
        strip.on_key("UP", self.app)                 # 12 -> 20, called back at once
        self.assertEqual(self.page.state["sizes"][3], 20)
        self.assertEqual(self.cards()[3].w, 20)
        strip.on_key("DOWN", self.app)
        self.assertEqual(self.cards()[3].w, 12)

    def test_the_printed_call_builds_the_same_layout(self):
        self.change("orientation", "v")
        self.change("gap", 2)
        self.change("justify", "center")
        self.page.ctl["wrap"].on = True
        self.app.on_tick()
        code = self.page.flex_code(plain=True)
        self.assertIn('justify="center"', code)
        cards = [layout.Card(i + 1, w, h) for i, (w, h) in enumerate(layout.CARD_SIZES)]
        made = eval(code, {"Flex": Flex, "cards": cards})   # noqa: S307 (our own text)
        sample = self.page.sample
        for name in ("orientation", "gap", "pad", "justify", "align", "wrap", "join",
                     "fill", "sizes"):
            self.assertEqual(getattr(made, name), getattr(sample, name), name)
        self.assertEqual(len(made.body), len(sample.body))
        # and the code view shows it
        self.assertIsNotNone(self.frame().find('justify="center"'))

    def test_state_survives_a_remount(self):
        self.change("gap", 4)
        self.page.ctl["join"].on = True
        self.app.on_tick()
        self.app.pm.refresh()
        page = self.app.pm.current
        self.assertIs(page, self.page)
        self.assertEqual(page.ctl["gap"].value, 4)
        self.assertTrue(page.ctl["join"].on)
        self.assertEqual(page.sample.gap, 4)


class GridTabTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()

    def _open(self, cols, rows=30):
        app = demo.build(cols, rows, static=True, page="layout")
        page = app.pm.current
        page.tabs.select(1, app)
        return app, page

    def test_the_breakpoint_bar_names_the_variant_in_force(self):
        want = {130: "four", 90: "three", 60: "two"}
        for cols, name in want.items():
            with self.subTest(cols=cols):
                app, page = self._open(cols)
                frame = check.frame(app)
                self.assertFalse(page.guarded)
                self.assertEqual(page.active_variant(), name)
                label = i18n.t("demo.layout.var." + name)
                self.assertIsNotNone(frame.find(label), frame.text())
                marked = [s for s in page.breakpoints.spans(2) if s[0].startswith("▸")]
                self.assertEqual(len(marked), 1)
                self.assertIn(label, page.breakpoints.spans()[2 + 2 * [
                    "base", "two", "three", "four"].index(name) - 1][0])
                app.on_tick()
                self.assertIn(label, "\n".join(page.gcode.lines[page.gcode.top:]))

    def test_a_resize_changes_the_variant_live(self):
        app, page = self._open(130)
        check.frame(app)
        self.assertEqual(page.active_variant(), "four")
        frame = Harness(app, size=(130, 30)).run([[("RESIZE", 90, 30)]])[-1]
        self.assertEqual((app.cols, app.rows), (90, 30))
        self.assertIs(app.pm.current, page)
        self.assertEqual(page.active_variant(), "three")
        self.assertIsNotNone(frame.find(i18n.t("demo.layout.var.three")))

    def test_grid_controls_reach_the_sample(self):
        app, page = self._open(100)
        check.frame(app)
        page.ctl["g_join"].on = False
        page.ctl["g_gap"].set_value(2, app)
        app.on_tick()
        check.frame(app)
        grid = page.sample_grid
        self.assertFalse(grid.join)
        self.assertEqual(grid.gap, 2)
        a = [c for c in grid.children() if c.name == "C"][0]
        b = [c for c in grid.children() if c.name == "D"][0]
        self.assertEqual(b.x - (a.x + a.w), 2)


if __name__ == "__main__":
    unittest.main()
