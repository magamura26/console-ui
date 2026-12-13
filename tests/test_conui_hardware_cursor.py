"""
Screen.hardware_cursor / App.hardware_cursor: with the flag off the terminal
cursor is never shown, even when a widget parks it; the drawn caret stays.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import App                      # noqa: E402
from console_ui.screen import Screen            # noqa: E402
from console_ui.widgets import TextInput        # noqa: E402

SHOW, HIDE = "\x1b[?25h", "\x1b[?25l"
PALETTE = {"bg": "#000000", "fg": "#ffffff"}


def _frame(scr):
    return scr.render(PALETTE)


class ScreenFlagTests(unittest.TestCase):
    def test_default_shows_the_parked_cursor(self):
        scr = Screen(10, 3)
        self.assertTrue(scr.hardware_cursor)
        scr.cursor = (2, 1)
        out = _frame(scr)
        self.assertIn(SHOW, out)
        self.assertIn("\x1b[2;3H", out)

    def test_off_never_shows_it(self):
        scr = Screen(10, 3)
        scr.hardware_cursor = False
        scr.cursor = (2, 1)
        self.assertNotIn(SHOW, _frame(scr))
        scr.cursor = (4, 1)
        self.assertNotIn(SHOW, _frame(scr))

    def test_turning_it_off_hides_a_shown_cursor_once(self):
        scr = Screen(10, 3)
        scr.cursor = (2, 1)
        _frame(scr)
        scr.hardware_cursor = False
        self.assertIn(HIDE, _frame(scr))
        self.assertNotIn(HIDE, _frame(scr))

    def test_turning_it_back_on_shows_it_again(self):
        scr = Screen(10, 3)
        scr.hardware_cursor = False
        scr.cursor = (2, 1)
        _frame(scr)
        scr.hardware_cursor = True
        self.assertIn(SHOW, _frame(scr))


class AppFlagTests(unittest.TestCase):
    def _app(self):
        app = App(cols=40, rows=10)
        field = app.add(TextInput(2, 2, w=20, value="abc"))
        app._focus_widget(field)
        return app, field

    def test_the_property_follows_the_screen(self):
        app, _ = self._app()
        self.assertTrue(app.hardware_cursor)
        app.hardware_cursor = False
        self.assertFalse(app.screen.hardware_cursor)

    def test_the_drawn_caret_stays_when_the_cursor_is_off(self):
        app, _ = self._app()
        app.hardware_cursor = False
        app._compose(app.screen)
        scr = app.screen
        self.assertIsNotNone(scr.cursor)            # the widget still parks it
        x, y = scr.cursor
        self.assertEqual(scr.bg[scr._i(x, y)], "accent")   # the caret block
        self.assertNotIn(SHOW, scr.render(app.palette))


if __name__ == "__main__":
    unittest.main()
