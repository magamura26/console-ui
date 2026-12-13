"""
Theme order (dark before light, each group around the color wheel by accent)
and the scrolling dropdown that a long theme list needs.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard, themes  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.menus import theme_menu  # noqa: E402
from console_ui.screen import Screen  # noqa: E402

DARK = ["ayu-dark", "amber", "monokai", "cobalt", "cobalt-classic",
        "syard", "green", "elflord", "solarized-dark", "github-dark",
        "tokyo-night", "moonfly", "dracula", "mono"]
LIGHT = ["gruvbox-light", "ayu-light", "solarized-light", "github-light",
         "tokyo-night-day", "turbovision", "catppuccin-latte"]


def _theme(name, bg, accent):
    return {"name": name, "winBg": bg, "accent": accent}


class OrderTests(unittest.TestCase):
    def test_bundled_order(self):
        bundled = {k: themes.THEMES[k] for k in DARK + LIGHT}
        self.assertEqual(themes.ordered(bundled), DARK + LIGHT)

    def test_light_is_decided_by_the_window_background(self):
        for key in DARK:
            self.assertFalse(themes.is_light(themes.THEMES[key]), key)
        for key in LIGHT:
            self.assertTrue(themes.is_light(themes.THEMES[key]), key)

    def test_dark_first_then_hue_then_greys(self):
        palette = {
            "pale": _theme("A", "#ffffff", "#ff0000"),
            "grey": _theme("B", "#000000", "#cccccc"),
            "blue": _theme("C", "#000000", "#0000ff"),
            "red": _theme("D", "#000000", "#f00"),
        }
        self.assertEqual(themes.ordered(palette),
                         ["red", "blue", "grey", "pale"])

    def test_same_hue_goes_darker_background_first(self):
        palette = {
            "b": _theme("A", "#303030", "#ffaa00"),
            "a": _theme("B", "#000000", "#ffaa00"),
        }
        self.assertEqual(themes.ordered(palette), ["a", "b"])


class MenuOrderTests(unittest.TestCase):
    def test_menu_follows_the_order_with_one_divider(self):
        items = theme_menu()
        keys = [it.get("theme") for it in items]
        order = themes.ordered()
        split = sum(not themes.is_light(themes.THEMES[k]) for k in order)
        self.assertEqual(keys, order[:split] + [None] + order[split:])
        self.assertTrue(items[split].get("sep"))


class ScrollingDropdownTests(unittest.TestCase):
    ROWS = 14

    def _items(self):
        return [{"label": "item%02d" % i} for i in range(30)]

    def _drive(self, keys, sel=0):
        """Open a 30-item dropdown on a short screen. Returns (result, text of
        each painted frame)."""
        app = App(cols=40, rows=self.ROWS)
        frames, pending = [], list(keys)
        orig_repaint, orig_pump = app.repaint, keyboard.pump_input

        def paint():
            scr = Screen(app.cols, app.rows)
            scr.clear()
            app.overlay(scr)
            frames.append(["".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                           for y in range(scr.rows)])

        app.repaint = paint
        keyboard.pump_input = lambda *a, **k: [pending.pop(0)]
        try:
            res = app._menu_loop(1, 1, self._items(), sel)
        finally:
            app.repaint, keyboard.pump_input = orig_repaint, orig_pump
        return res, frames

    def test_box_stays_on_screen_and_marks_more_below(self):
        _, frames = self._drive(["ESCAPE"])
        first = frames[0]
        self.assertIn("└", first[-1])
        self.assertIn("▼", "".join(first))
        self.assertNotIn("▲", "".join(first))

    def test_selection_stays_visible(self):
        res, frames = self._drive(["UP", "ENTER"])
        self.assertEqual(res, 29)
        last = "".join(frames[-1])
        self.assertIn("item29", last)
        self.assertIn("▲", last)
        self.assertNotIn("▼", last)

    def test_opening_on_a_far_item_shows_it(self):
        _, frames = self._drive(["ESCAPE"], sel=20)
        self.assertIn("item20", "".join(frames[0]))

    def test_click_picks_the_row_shown_after_scrolling(self):
        # rows 2..12 are inside the box; after UP the last row is item29
        res, _ = self._drive(["UP", ("MOUSE_DOWN", 4, self.ROWS - 2, 0)])
        self.assertEqual(res, 29)

    def test_a_menu_that_fits_has_no_markers(self):
        app = App(cols=40, rows=40)
        frames = []
        app.repaint = lambda: frames.append(app.overlay)
        orig_pump = keyboard.pump_input
        keyboard.pump_input = lambda *a, **k: ["ESCAPE"]
        try:
            app._menu_loop(1, 1, self._items(), 0)
        finally:
            keyboard.pump_input = orig_pump
        scr = Screen(40, 40)
        scr.clear()
        frames[0](scr)
        self.assertFalse({"▲", "▼"} & set(scr.ch))


if __name__ == "__main__":
    unittest.main()
