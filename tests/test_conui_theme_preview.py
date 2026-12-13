"""
Live theme preview: moving the highlight through a theme menu or the Theme
picker applies that theme at once; ESC (or leaving the menu) puts the old one
back; ENTER or a click keeps the highlighted one.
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
from console_ui.themes import THEMES  # noqa: E402

KEYS = themes.ordered()
START = KEYS[2]


def _app():
    app = App(cols=100, rows=34, theme=START, system_menu=True)
    app.menubar = [("&Theme", theme_menu()),
                   ("&File", [{"label": "&Open", "action": lambda a: None}])]
    scr = Screen(app.cols, app.rows)
    scr.clear()
    app._draw_menubar(scr)              # populates the menu label spans
    return app


def _drive(app, keys, fn):
    """Run ``fn()`` with a scripted keyboard. Returns the theme on screen at
    every paint: once on open, then once after each key."""
    seen, pending = [], list(keys)
    orig_repaint, orig_pump = app.repaint, keyboard.pump_input

    def paint():
        assert app.palette is THEMES[app.theme_key]
        seen.append(app.theme_key)

    app.repaint = paint
    keyboard.pump_input = lambda *a, **k: [pending.pop(0) if pending else "ESCAPE"]
    try:
        fn()
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    return seen


class MenuPreviewTests(unittest.TestCase):
    def _run(self, keys):
        app = _app()
        seen = _drive(app, keys, lambda: app._run_menubar(0))
        return app, seen

    def test_menu_opens_on_the_current_theme(self):
        app, seen = self._run(["ENTER"])
        self.assertEqual(seen[0], START)
        self.assertEqual(app.theme_key, START)

    def test_moving_previews_each_theme(self):
        _, seen = self._run(["DOWN", "DOWN", "UP", "ESCAPE"])
        self.assertEqual(seen[:4], [START, KEYS[3], KEYS[4], KEYS[3]])

    def test_escape_restores_the_theme(self):
        app, _ = self._run(["DOWN", "ESCAPE"])
        self.assertEqual(app.theme_key, START)
        self.assertIs(app.palette, THEMES[START])

    def test_enter_keeps_the_previewed_theme(self):
        app, _ = self._run(["DOWN", "ENTER"])
        self.assertEqual(app.theme_key, KEYS[3])
        self.assertIs(app.palette, THEMES[KEYS[3]])

    def test_restore_forces_a_full_repaint(self):
        app = _app()

        def run():
            app._run_menubar(0)

        orig = app._modal_loop

        def loop(handle):
            res = orig(handle)
            app.screen._prev = "stale"
            return res

        app._modal_loop = loop
        _drive(app, ["DOWN", "ESCAPE"], run)
        self.assertIsNone(app.screen._prev)

    def test_switching_to_another_menu_restores_the_theme(self):
        _, seen = self._run(["DOWN", "RIGHT", "ESCAPE"])
        self.assertEqual(seen[2], START)

    def test_custom_palette_survives_a_cancelled_preview(self):
        app = _app()
        custom = dict(THEMES[START], accent="#123456")
        app.palette = custom
        orig_repaint, orig_pump = app.repaint, keyboard.pump_input
        pending = ["DOWN", "UP", "DOWN", "ESCAPE"]
        app.repaint = lambda: None
        keyboard.pump_input = lambda *a, **k: [pending.pop(0)]
        try:
            app._run_menubar(0)
        finally:
            app.repaint, keyboard.pump_input = orig_repaint, orig_pump
        self.assertIs(app.palette, custom)


class PickerPreviewTests(unittest.TestCase):
    def _run(self, keys):
        app = _app()
        seen = _drive(app, keys, app.pick_theme)
        return app, seen

    def test_picker_opens_on_the_current_theme(self):
        app, seen = self._run(["ENTER"])
        self.assertEqual(seen[0], START)
        self.assertEqual(app.theme_key, START)

    def test_moving_previews_each_theme(self):
        _, seen = self._run(["DOWN", "END", "HOME", "ESCAPE"])
        self.assertEqual(seen[:4], [START, KEYS[3], KEYS[-1], KEYS[0]])

    def test_wheel_previews_too(self):
        _, seen = self._run([("MOUSE_WHEEL_DOWN", 1, 1), "ESCAPE"])
        self.assertEqual(seen[1], KEYS[3])

    def test_escape_restores_the_theme(self):
        app, _ = self._run(["DOWN", "ESCAPE"])
        self.assertEqual(app.theme_key, START)

    def test_enter_keeps_the_previewed_theme(self):
        app, _ = self._run(["DOWN", "ENTER"])
        self.assertEqual(app.theme_key, KEYS[3])


class ChooseOptionsTests(unittest.TestCase):
    def test_sel_and_on_highlight(self):
        app = _app()
        moved, result = [], []
        _drive(app, ["DOWN", "DOWN", "DOWN", "ENTER"], lambda: result.append(
            app.choose("Pick", ["a", "b", "c"], sel=1, on_highlight=moved.append)))
        self.assertEqual(result, [2])
        self.assertEqual(moved, [2])        # only real moves are reported


if __name__ == "__main__":
    unittest.main()
