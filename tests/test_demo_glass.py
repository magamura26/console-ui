"""
The lab page ``glass``: panes that tint what is under them.

With a fixed frame, a cell under a pane has the colours of the cell below
mixed toward the pane's tint by the slider's value, and the glyph of the
cell below. Panes move by mouse and keys and stay inside the stage.

The registry here holds this page alone. Headless: nothing reaches a
terminal.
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
from demo.kit import assets, color  # noqa: E402
from demo.lab import glass  # noqa: E402
from demo.registry import PageInfo, Registry  # noqa: E402


def _registry():
    return Registry([PageInfo("glass", section="lab", order=20, title="@demo.glass.title",
                              blurb="@demo.glass.blurb", factory=glass.GlassPage)])


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _send(app, *events):
    for ev in events:
        app._dispatch(ev)
    return _frame(app)


class GlassTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.app = demo.build(100, 30, static=True, page="glass", registry=_registry())
        self.page = self.app.current_page()
        self.stage = self.page.stage
        _frame(self.app)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def below(self):
        """The frame without the glass."""
        self.stage.show_glass = False
        try:
            return _frame(self.app)
        finally:
            self.stage.show_glass = True

    def only(self, key):
        """Cells of pane ``key`` no other pane and no shadow touches, away
        from its edge and its caption row."""
        stage = self.stage
        x, y, w, h = stage.rect(stage.find(key))
        others = [stage.rect(p) for p in stage.panes if p.key != key]
        cells = []
        for yy in range(y + 2, y + h - 1):
            for xx in range(x + 1, x + w - 1):
                # a pane's shadow reaches two columns right and one row down
                if not any(ox <= xx < ox + ow + 2 and oy <= yy < oy + oh + 1
                           for ox, oy, ow, oh in others):
                    cells.append((xx, yy))
        return cells

    # ---- the mix ------------------------------------------------------------
    def test_a_glass_cell_is_the_cell_below_mixed_toward_the_tint(self):
        pal = self.app.palette
        self.page.slider.value = 40
        under, over = self.below(), _frame(self.app)
        for key in ("a", "b", "c"):
            pane = self.stage.find(key)
            tint = self.stage.tint_rgb(pane, pal)
            self.assertEqual(tint, color.mix(color.to_rgb(pal, pane.tint), (0, 0, 0), glass.DIM))
            cells = self.only(key)
            self.assertGreater(len(cells), 20, key)
            for x, y in cells:
                ch0, fg0, bg0, at0 = under.cell(x, y)
                ch1, fg1, bg1, at1 = over.cell(x, y)
                self.assertEqual((ch1, at1), (ch0, at0), (key, x, y))       # the glyph stays
                want_bg = color.hex_of(color.mix(color.to_rgb(pal, bg0), tint, 0.4))
                want_fg = color.hex_of(color.mix(color.to_rgb(pal, fg0), tint, 0.4))
                self.assertEqual(bg1, want_bg, (key, x, y, bg0))
                self.assertEqual(fg1, want_fg, (key, x, y, fg0))

    def test_text_a_chart_and_a_picture_all_show_through(self):
        under, over = self.below(), _frame(self.app)
        seen = set()
        for key in ("a", "b", "c"):
            for x, y in self.only(key):
                ch = under.cell(x, y)[0]
                self.assertEqual(over.cell(x, y)[0], ch)
                if ch == "▀":
                    seen.add("picture")
                elif ch and 0x2800 < ord(ch[0]) <= 0x28FF:
                    seen.add("chart")
                elif ch.isalnum():
                    seen.add("text")
        self.assertEqual(seen, {"picture", "chart", "text"})

    def test_the_slider_sets_the_opacity(self):
        pal = self.app.palette
        under = self.below()
        x, y = self.only("b")[0]
        bg0 = color.to_rgb(pal, under.cell(x, y)[2])
        tint = self.stage.tint_rgb(self.stage.find("b"), pal)
        got = {}
        for value in (0, 55, 100):
            self.page.slider.value = value
            self.assertEqual(self.stage.level(), value / 100.0)
            got[value] = _frame(self.app).cell(x, y)[2]
        self.assertEqual(got[0], color.hex_of(bg0))             # clear glass
        self.assertEqual(got[100], color.hex_of(tint))          # a solid sheet
        self.assertEqual(got[55], color.hex_of(color.mix(bg0, tint, 0.55)))
        self.page.tick(self.app, 0.0)
        self.assertEqual(self.page.state["opacity"], 100)       # kept for a remount

    def test_glass_over_glass_adds_up(self):
        stage, pal = self.stage, self.app.palette
        a, b = stage.find("a"), stage.find("b")
        stage.lift(b)
        b.x, b.y = a.x + 4, a.y + 3                             # b over a
        self.page.slider.value = 50
        under, over = self.below(), _frame(self.app)
        ax, ay, aw, ah = stage.rect(a)
        bx, by, bw, bh = stage.rect(b)
        x, y = bx + 2, by + 3
        self.assertTrue(ax < x < ax + aw - 1 and ay < y < ay + ah - 1)
        once = color.mix(color.to_rgb(pal, under.cell(x, y)[2]), stage.tint_rgb(a, pal), 0.5)
        twice = color.mix(once, stage.tint_rgb(b, pal), 0.5)
        self.assertEqual(over.cell(x, y)[2], color.hex_of(twice))

    def test_the_caption_reads_on_its_strip(self):
        frame = _frame(self.app)
        pal = self.app.palette
        for pane in self.stage.panes:
            x, y, _w, _h = self.stage.rect(pane)
            at = frame.row(y + 1).find(pane.title, x)
            self.assertGreaterEqual(at, x, pane)
            for n in range(len(pane.title)):
                _ch, fg, bg, _at = frame.cell(at + n, y + 1)
                ink, back = color.to_rgb(pal, fg), color.to_rgb(pal, bg)
                self.assertGreater(abs(glass.luma(ink) - glass.luma(back)), 110, (pane, n))

    def test_the_tint_switch_changes_the_colours(self):
        x, y = self.only("a")[0]
        before = _frame(self.app).cell(x, y)[2]
        self.page.tints.select(1, self.app)                     # neon
        self.assertEqual(self.stage.find("a").tint, glass.TINTS[1][1][0])
        self.assertNotEqual(_frame(self.app).cell(x, y)[2], before)
        self.assertEqual(self.page.state["tints"], 1)
        self.app.pm.refresh()                                   # a remount keeps it
        self.assertEqual(self.page.tints.sel, 1)
        self.assertEqual(self.page.stage.find("a").tint, glass.TINTS[1][1][0])

    def test_a_theme_change_reaches_the_glass(self):
        x, y = self.only("a")[0]
        before = _frame(self.app).cell(x, y)[2]
        self.app.set_theme("github-light")
        after = _frame(self.app).cell(x, y)[2]
        self.assertNotEqual(after, before)
        pal = self.app.palette
        below = color.to_rgb(pal, self.below().cell(x, y)[2])
        tint = self.stage.tint_rgb(self.stage.find("a"), pal)
        self.assertEqual(after, color.hex_of(color.mix(below, tint, 0.55)))

    # ---- moving -------------------------------------------------------------
    def test_a_drag_moves_a_pane_and_raises_it(self):
        stage = self.stage
        pane = stage.find("b")
        x, y, w, h = stage.rect(pane)
        _send(self.app, ("MOUSE_DOWN", x + 3, y + 2, 0), ("MOUSE_DRAG", x - 5, y + 4, 0),
              ("MOUSE_UP", x - 5, y + 4, 0))
        self.assertEqual(stage.rect(pane), (x - 8, y + 2, w, h))
        self.assertIs(stage.selected(), pane)
        # far outside: it stops at the edge of the stage
        _send(self.app, ("MOUSE_DOWN", x - 5, y + 4, 0), ("MOUSE_DRAG", 500, 500, 0),
              ("MOUSE_UP", 500, 500, 0))
        self.assertEqual(stage.rect(pane),
                         (stage.x + stage.w - w, stage.y + stage.h - h, w, h))
        self.assertEqual(check.bounds_problems(self.app), [])
        self.app.pm.refresh()                                   # and stays there
        again = self.page.stage
        self.assertEqual(again.rect(again.find("b"))[2:], (w, h))
        self.assertEqual(again.selected().key, "b")

    def test_keys_move_resize_and_select(self):
        stage = self.stage
        self.assertIs(self.app.focused(), stage)
        top = stage.selected()
        x, y, w, h = stage.rect(top)
        _send(self.app, "LEFT", "UP", "SHIFT_LEFT", "SHIFT_UP")
        self.assertEqual(stage.rect(top), (x - 2, y - 1, w - 2, h - 1))
        first = stage.panes[0]
        _send(self.app, "F6")
        self.assertIs(stage.selected(), first)
        _send(self.app, "SHIFT_F6")
        self.assertIs(stage.selected(), top)

    def test_every_size_keeps_the_panes_inside(self):
        for size in ((140, 40), (80, 24), (66, 20)):
            _send(self.app, ("RESIZE", size[0], size[1], None))
            stage = self.page.stage
            for pane in stage.panes:
                x, y, w, h = stage.rect(pane)
                self.assertTrue(stage.x <= x and stage.y <= y and x + w <= stage.x + stage.w
                                and y + h <= stage.y + stage.h, (size, pane))
            self.assertEqual(check.bounds_problems(self.app), [])

    def test_live_content_moves_under_the_glass(self):
        clock = [0.0]
        self.app.static = False
        self.app.clock = lambda: clock[0]
        self.app.pm.refresh()
        page = self.page
        series = [list(s) for s in page.chart.series]
        last = page.feed.lines[-1]
        from unittest import mock

        from demo.lab import desktop
        with mock.patch.dict(assets._gif, {"worker": object()}):       # no decode thread
            clock[0] = 2.0
            self.app.on_tick()
        self.assertNotEqual(page.chart.series, series)
        self.assertIsNot(page.feed.lines[-1], last)
        _frame(self.app)


if __name__ == "__main__":
    unittest.main()
