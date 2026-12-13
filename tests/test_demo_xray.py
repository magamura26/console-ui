"""
X-ray (demo/lab/xray.py): developer tools over the live app. Off changes
nothing; Boxes changes the edges of the widgets and nothing inside; Contrast
judges every glyph and counts right; Colours keeps greys grey; Repaints
flashes exactly what a keystroke changed and then rests; Find marks text
anywhere on the screen; the lens keeps everything outside it as it was; the
page gives back what it took.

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
from console_ui import BOLD, i18n  # noqa: E402
from console_ui.screen import resolve_color  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES, contrast  # noqa: E402
from demo.kit import fx  # noqa: E402
from demo.kit.color import to_hex  # noqa: E402
from demo.lab import xray  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402

SIZE = (100, 30)


class Grab(fx.Effect):
    """Keeps the frame as it is when its layer paints."""

    animating = False

    def __init__(self, layer=fx.WATCH):
        self.layer = layer
        self.frame = None

    def paint(self, app, scr):
        self.frame = fx.Frame.grab(scr)


class Plant(fx.Effect):
    """Writes ``cells`` (``[(x, y, glyph, fg, bg)]``) before the X-ray sees
    the frame."""

    layer, animating = 3, False

    def __init__(self, cells):
        self.cells = cells

    def paint(self, app, scr):
        for x, y, c, f, b in self.cells:
            scr.put(x, y, c, f, b)


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _cells(f):
    return f.ch, f.fg, f.bg, f.at


def _hooks(app):
    return (app.after_draw, app.mouse_capture, app.key_capture, app.hover, app.tick_interval,
            tuple(app.nav.captures()))


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=SIZE, mode="boxes"):
        """The page in a static app (no scan) with a clean-frame watcher."""
        app = demo.build(size[0], size[1], static=True, page="xray")
        page = app.current_page()
        page.strip.select(xray.MODES.index(mode), app)
        self.grab = app.fx.play(Grab())
        _frame(app)
        app.on_tick()
        return app, page

    def live(self, app):
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]

    def wait(self, app, seconds, step=0.04):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got


# --------------------------------------------------------------------------- #
class ModeTests(_Case):
    def test_off_changes_no_cell(self):
        app, page = self.build(mode="off")
        got = _frame(app)
        self.assertEqual(_cells(got), _cells(self.grab.frame))
        page.lens_switch.on = True
        page._lensed(True, app)
        self.assertEqual(_cells(_frame(app)), _cells(self.grab.frame))

    def perimeters(self, app, page):
        """``{index}`` of the edge cells of every outlined widget, and the
        widgets."""
        cols = app.cols
        edge, shown = set(), []
        page_rect = tuple(app.page_rect())
        for w, _d in page.widgets(app):
            if w.w < 1 or w.h < 1 or (w.x, w.y, w.w, w.h) == page_rect:
                continue
            if not (xray.outlined(w) or w is page.selected()):
                continue
            shown.append(w)
            for y in range(w.y, w.y + w.h):
                for x in range(w.x, w.x + w.w):
                    if y in (w.y, w.y + w.h - 1) or x in (w.x, w.x + w.w - 1):
                        if 0 <= x < cols and 0 <= y < app.rows:
                            edge.add(y * cols + x)
        return edge, shown

    def test_boxes_changes_the_edges_and_nothing_inside(self):
        for size in (SIZE, (80, 24)):
            with self.subTest(size=size):
                app, page = self.build(size)
                got, clean = _frame(app), self.grab.frame
                edge, shown = self.perimeters(app, page)
                self.assertGreater(len(shown), 10)
                kinds = {w.kind for w in shown}
                for kind in ("button", "checkbox", "input", "slider", "progress", "table",
                             "badge", "label", "listbox", "panel"):
                    self.assertIn(kind, kinds)
                for i in range(len(clean.ch)):
                    same = (got.ch[i], got.fg[i], got.bg[i], got.at[i]) == \
                        (clean.ch[i], clean.fg[i], clean.bg[i], clean.at[i])
                    if i in edge:
                        if clean.ch[i] != "":
                            self.assertFalse(same, divmod(i, app.cols))
                    else:
                        self.assertTrue(same, divmod(i, app.cols))
                # a label where it fits
                table = [w for w in shown if w.kind == "table"][0]
                self.assertIn("table %d×%d" % (table.w, table.h), got.row(table.y))

    def test_the_widget_picked_in_the_tree_is_outlined_in_bold(self):
        app, page = self.build()
        items = page.tree.items
        index = [n for n, (w, _d) in enumerate(page.nodes) if w.kind == "table"][0]
        self.assertIn("table", items[index])
        page.tree.sel = index
        page._picked(index, app)
        table = page.selected()
        got = _frame(app)
        cols = app.cols
        self.assertEqual(got.ch[table.y * cols + table.x], "┏")
        self.assertTrue(got.at[(table.y + 1) * cols + table.x] & BOLD)
        # a layout is outlined only when it is picked
        index = [n for n, (w, _d) in enumerate(page.nodes) if not xray.outlined(w)][0]
        page.tree.sel = index
        page._picked(index, app)
        w = page.selected()
        got = _frame(app)
        self.assertTrue(got.at[w.y * cols + w.x] & BOLD)

    def test_contrast_judges_every_glyph_and_counts_right(self):
        app, page = self.build(mode="contrast")
        plant = app.fx.play(Plant([(60, 26, "Q", "#555555", "#5a5a5a"),
                                   (61, 26, "R", "#000000", "#ffffff")]))
        after = app.fx.play(Grab(layer=5))
        got = _frame(app)
        clean = after.frame
        self.assertEqual(clean.cell(60, 26)[0], "Q")
        fail, weak, good = (c for _below, c in xray.VERDICTS)
        self.assertEqual(got.bg[26 * app.cols + 60], fail)
        self.assertEqual(got.bg[26 * app.cols + 61], good)
        counts = [0, 0, 0]
        pal = app.palette
        for i, c in enumerate(clean.ch):
            if c in ("", " "):
                continue
            r = contrast(to_hex(pal, clean.fg[i]), to_hex(pal, clean.bg[i]))
            counts[0 if r < 3 else 1 if r < 4.5 else 2] += 1
            self.assertEqual(got.bg[i], (fail, weak, good)[0 if r < 3 else 1 if r < 4.5 else 2])
        self.assertEqual(page.effect.counts, counts)
        x, y, w = page._tally_rect()
        row = got.row(y)[x:x + w]
        for n in counts:
            self.assertIn(str(n), row)
        app.fx.drop(plant)
        app.fx.drop(after)

    def test_grey_and_colour_vision(self):
        app, page = self.build(mode="colours")
        plant = app.fx.play(Plant([(60, 26, "G", "#808080", "#202020")]))
        for vision in xray.VISIONS:
            with self.subTest(vision=vision):
                page.visions.select(xray.VISIONS.index(vision), app)
                got = _frame(app)
                self.assertEqual(page.effect.vision, vision)
                pal = app.palette
                if vision == "grey":
                    for f, b in zip(got.fg, got.bg):
                        for color in (f, b):
                            r, g, bl = resolve_color(pal, color)
                            self.assertTrue(r == g == bl, color)
                self.assertEqual(got.fg[26 * app.cols + 60], "#808080")
                self.assertEqual(got.bg[26 * app.cols + 60], "#202020")
        for v in range(256):
            for vision in ("protan", "deutan", "tritan"):
                self.assertEqual(xray.simulate((v, v, v), vision), (v, v, v))
        # a red is not seen as red without long-wave cones
        self.assertNotEqual(xray.simulate((255, 0, 0), "protan"), (255, 0, 0))
        app.fx.drop(plant)

    def test_repaints_flash_what_a_keystroke_changed_and_then_rest(self):
        app, page = self.build(mode="repaints")
        self.live(app)
        field = [w for w, _d in page.widgets(app) if w.kind == "input" and w is not page.find][0]
        from demo.kit.widgets import focus
        self.assertTrue(focus(app, field))
        _frame(app)                                     # the focus moved: that flashes
        self.wait(app, 0.7)
        _frame(app)
        before = self.grab.frame
        self.assertEqual(page.effect.flash, {})
        app._dispatch("k")
        got = _frame(app)
        after = self.grab.frame
        changed = {i for i in range(len(before.ch))
                   if (before.ch[i], before.fg[i], before.bg[i], before.at[i])
                   != (after.ch[i], after.fg[i], after.bg[i], after.at[i])}
        self.assertTrue(changed)
        self.assertEqual(set(page.effect.flash), changed)
        rows = {i // app.cols for i in changed}
        self.assertEqual(rows, {field.y})
        for i in changed:
            self.assertEqual(got.bg[i], xray.FLASH)
        self.assertTrue(page.effect.animating)
        got = self.wait(app, 0.7)
        self.assertEqual(page.effect.flash, {})
        self.assertFalse(page.effect.animating)
        self.assertEqual(got[-3:], [False] * 3)
        self.assertEqual(_cells(_frame(app)), _cells(self.grab.frame))

    def test_find_marks_text_anywhere_on_the_screen(self):
        app, page = self.build(mode="find")
        page.find.value = "lab"
        page._typed("lab", app)
        got = _frame(app)
        menu = got.row(0)
        at = menu.index("Lab")
        for x in range(at, at + 3):
            self.assertEqual(got.bg[x], xray.FOUND)
        self.assertNotEqual(got.bg[at + 4], xray.FOUND)
        self.assertGreaterEqual(page.effect.found, 3)        # the menu, the banner, the field
        x, y, w = page._tally_rect()
        self.assertIn(str(page.effect.found), got.row(y)[x:x + w])
        page._typed("", app)
        _frame(app)
        self.assertEqual(page.effect.found, 0)

    def test_typing_in_the_find_field_changes_what_is_found(self):
        from demo.kit.widgets import focus
        app, page = self.build(mode="find")
        focus(app, page.find)
        for key in "lab":
            app._dispatch(key)
        _frame(app)
        self.assertEqual((page.find.value, page.effect.query, page.state["query"]),
                         ("lab", "lab", "lab"))
        self.assertGreaterEqual(page.effect.found, 3)
        app._dispatch("BACKSPACE")
        self.assertEqual(page.effect.query, "la")

    def test_the_lens_keeps_everything_outside_it(self):
        app, page = self.build()
        before = _hooks(app)
        page.lens_switch.on = True
        page._lensed(True, app)
        self.assertTrue(app.hover)
        rect = page.lens_rect(app)
        self.assertEqual(rect[2:], xray.LENS)
        got, clean = _frame(app), self.grab.frame
        x0, y0, w, h = rect
        inside = 0
        for i in range(len(clean.ch)):
            y, x = divmod(i, app.cols)
            if x0 <= x < x0 + w and y0 <= y < y0 + h:
                inside += got.ch[i] != clean.ch[i] or got.bg[i] != clean.bg[i] \
                    or got.fg[i] != clean.fg[i]
                continue
            self.assertEqual((got.ch[i], got.fg[i], got.bg[i], got.at[i]),
                             (clean.ch[i], clean.fg[i], clean.bg[i], clean.at[i]), (x, y))
        self.assertGreater(inside, 0)
        # the pointer moves it, and so do Ctrl+arrows
        app._dispatch(("MOUSE_MOVE", 20, 10, None))
        self.assertEqual(page.lens_rect(app)[:2], (20 - xray.LENS[0] // 2, 10 - xray.LENS[1] // 2))
        app._dispatch("CTRL_RIGHT")
        app._dispatch("CTRL_DOWN")
        self.assertEqual(page.lens_rect(app)[:2], (22 - xray.LENS[0] // 2, 11 - xray.LENS[1] // 2))
        self.assertEqual(page.effect.lens, page.lens_rect(app))
        app._dispatch(("MOUSE_MOVE", 0, 0, None))             # kept on the screen
        self.assertEqual(page.lens_rect(app)[:2], (0, 0))
        page.lens_switch.on = False
        page._lensed(False, app)
        self.assertEqual(_hooks(app), before)
        self.assertIsNone(page.effect.lens)


class PageTests(_Case):
    def test_the_page_arrives_with_a_scan(self):
        app = demo.build(SIZE[0], SIZE[1], static=True, page="xray")
        page = app.current_page()
        self.assertFalse(page.effect.scanning())                # static: the overlay at once
        self.live(app)
        app.pm.refresh()
        page = app.current_page()
        self.assertTrue(page.effect.scanning())
        self.assertTrue(page.effect.animating)
        self.wait(app, 0.5)
        mid = _frame(app)
        line = page.effect.scan_row(app.screen)
        self.assertTrue(10 <= line <= 20, line)
        got = self.wait(app, 1.0)
        self.assertFalse(page.effect.scanning())
        self.assertEqual(got[-5:], [False] * 5)
        self.assertNotEqual(_cells(mid), _cells(_frame(app)))
        app._dispatch("ENTER")                                  # Enter on the strip: again
        self.assertIs(app.focused(), page.strip)
        self.assertTrue(page.effect.scanning())

    def test_leave_gives_back_what_the_page_took(self):
        app = demo.build(SIZE[0], SIZE[1], static=True, page="home")
        self.live(app)
        app.hover = "auto"
        _frame(app)
        before = _hooks(app)
        app.open("xray")
        page = app.current_page()
        page.lens_switch.on = True
        page._lensed(True, app)
        self.assertNotEqual(_hooks(app), before)
        self.wait(app, 0.3)
        app.open("home")
        self.assertEqual(_hooks(app), before)
        self.assertEqual(app.fx.effects, ())
        self.assertIsNone(app.after_draw)
        app.open("xray")                                       # the lens is remembered
        self.assertTrue(app.hover)
        app.open("home")
        self.assertEqual(app.hover, "auto")

    def test_every_mode_in_every_theme(self):
        app, page = self.build()
        for key in sorted(THEMES):
            app.set_theme(key)
            for mode in xray.MODES:
                with self.subTest(theme=key, mode=mode):
                    page.strip.select(xray.MODES.index(mode), app)
                    got = _frame(app)
                    self.assertEqual((got.cols, got.rows), SIZE)
        self.assertGreaterEqual(len(THEMES), 21)

    def test_small_sizes(self):
        for size in ((40, 12), (1, 1)):
            for mode in xray.MODES:
                with self.subTest(size=size, mode=mode):
                    app = demo.build(size[0], size[1], static=True, page="xray")
                    effect = app.fx.play(xray.XRay(mode))
                    effect.query = "a"
                    effect.lens = (0, 0, 30, 9)
                    _frame(app)

    def test_still_means_silent(self):
        _app, nbytes, composed = idle_run("xray")
        self.assertEqual(nbytes, 0)
        self.assertEqual(composed, 0)

    def test_the_page(self):
        self.assertEqual((xray.PAGE.id, xray.PAGE.order), ("xray", 110))
        self.assertEqual(demo.registry.discover().find("xray").section, "lab")
        self.assertEqual(xray.MODES, ("boxes", "contrast", "colours", "repaints", "find", "off"))


if __name__ == "__main__":
    unittest.main()
