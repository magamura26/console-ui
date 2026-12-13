"""
The terminal cursor a text field parks on its caret (``Screen.cursor``, for
IMEs and screen readers) goes away when no widget parks it any more: focus
left the field, the field was hidden or removed, or its caret is outside
the screen after a shrink. ``App.cursor_unpark = False`` keeps it where it
was last parked, as before.
"""
import os
import re
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App, i18n  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Button, TextInput, draw_caret  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402

SHOW, HIDE = "\x1b[?25h", "\x1b[?25l"


class QuietT(Transport):
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.out = []

    def write(self, s):
        if s:
            self.out.append(s)

    def flush(self):
        pass

    def read_events(self, first_timeout):
        return []

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


def build(nested=False, cols=40, rows=10, x=2):
    app = App(cols=cols, rows=rows, transport=QuietT(cols, rows))
    app.intro, app.intro_fade = None, False
    app.fps = 0
    app.EOF_EMPTY_BATCHES = float("inf")
    app.screen.color_mode = "truecolor"
    app.screen.wire = None
    app.field = TextInput(x, 2, w=8, value="abc")
    app.button = Button(2, 6, "Go")
    if nested:
        app.add(Flex(0, 1, cols, 4, orientation="v", children=[app.field]))
    else:
        app.add(app.field)
    app.add(app.button)
    app._running = True
    app._poll_resize()
    assert app._focus_widget(app.field)
    frame(app)
    return app


def frame(app, events=()):
    """One loop pass; the bytes it wrote."""
    del app.transport.out[:]
    if events:
        app._pending.extend(events)
        app._had_input = True
    else:
        app._pump()
    app._dispatch_pending()
    return "".join(app.transport.out)


class CursorPark(unittest.TestCase):
    def setUp(self):
        self._lang = i18n.lang
        i18n.set("en")
        self.addCleanup(i18n.set, self._lang)

    def test_parked_on_the_caret_of_the_focused_field(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                app = build(nested)
                x, y = app.screen.cursor
                self.assertEqual((y, x), (app.field.y, app.field.x + 1 + 3))
                self.assertTrue(app.screen._cursor_shown)
                for _ in range(3):              # and it stays while nothing changes
                    self.assertNotIn(HIDE, frame(app))
                self.assertEqual(app.screen.cursor, (x, y))

    def test_gone_when_focus_leaves_the_field(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                app = build(nested)
                out = frame(app, ["TAB"])
                self.assertIs(app.focused(), app.button)
                self.assertIsNone(app.screen.cursor)
                self.assertIn(HIDE, out)
                self.assertFalse(app.screen._cursor_shown)
                self.assertNotIn(SHOW, frame(app))
                out = frame(app, ["SHIFT_TAB"])     # and back again
                self.assertIs(app.focused(), app.field)
                self.assertIn(SHOW, out)
                self.assertIsNotNone(app.screen.cursor)

    def test_gone_when_the_field_is_hidden_or_removed(self):
        app = build()
        app.field.hidden = True
        self.assertIn(HIDE, frame(app))
        self.assertIsNone(app.screen.cursor)
        app.field.hidden = False
        self.assertIn(SHOW, frame(app))
        app.widgets.remove(app.field)
        app.focus_list.remove(app.field)
        app.invalidate()
        self.assertIn(HIDE, frame(app))
        self.assertIsNone(app.screen.cursor)

    def test_gone_when_a_modal_with_a_caret_closes(self):
        app = build()
        frame(app, ["TAB"])
        self.assertIsNone(app.screen.cursor)
        seen = []

        def draw(scr):
            draw_caret(scr, 20, 8)

        def handle(ev):
            seen.append(app.screen.cursor)
            return None

        app._pending.append("x")
        app.modal(handle, draw)
        self.assertEqual(seen, [(20, 8)])           # parked while the dialog was up
        self.assertIn(HIDE, frame(app))
        self.assertIsNone(app.screen.cursor)

    def test_gone_when_the_caret_is_outside_the_screen_after_a_shrink(self):
        app = build(x=28)
        self.assertEqual(app.screen.cursor, (32, 2))
        app.transport.cols = 20                     # the field is off the screen now
        out = frame(app)
        self.assertEqual(app.cols, 20)
        self.assertIsNone(app.screen.cursor)
        self.assertFalse(app.screen._cursor_shown)
        # no cursor move addresses a column outside the screen
        for row, col in re.findall(r"\x1b\[(\d+);(\d+)H", out):
            self.assertLessEqual(int(col), 20, out)
            self.assertLessEqual(int(row), 10, out)
        app.transport.cols = 40
        self.assertIn(SHOW, frame(app))
        self.assertEqual(app.screen.cursor, (32, 2))

    def test_gone_when_the_caret_row_is_cut_off(self):
        app = build()
        app.field.y = 8
        frame(app)
        self.assertEqual(app.screen.cursor[1], 8)
        app.transport.rows = 6
        frame(app)
        self.assertIsNone(app.screen.cursor)

    def test_the_last_column_and_row_are_inside(self):
        app = build(x=28)                           # the caret is in column 32
        app.transport.cols = 33
        frame(app)
        self.assertEqual(app.screen.cursor, (32, 2))
        app.transport.cols = 32                     # one past the last column
        frame(app)
        self.assertIsNone(app.screen.cursor)
        app = build()
        app.field.y = 8
        app.transport.rows = 9
        frame(app)
        self.assertEqual(app.screen.cursor[1], 8)
        app.transport.rows = 8                      # one past the last row
        frame(app)
        self.assertIsNone(app.screen.cursor)

    def test_a_cursor_the_application_set_stays(self):
        app = build()
        frame(app, ["TAB"])
        self.assertIsNone(app.screen.cursor)
        app.screen.cursor = (1, 1)                  # outside a frame: not a widget's
        app.invalidate()
        self.assertIn(SHOW, frame(app))
        for _ in range(3):
            frame(app)
            self.assertEqual(app.screen.cursor, (1, 1))
        frame(app, ["SHIFT_TAB"])                   # a field takes it...
        self.assertEqual(app.screen.cursor[1], app.field.y)
        frame(app, ["TAB"])                         # ...and gives it up
        self.assertIsNone(app.screen.cursor)

    def test_the_switch_keeps_it_where_it_was_parked(self):
        app = build()
        app.cursor_unpark = False
        parked = app.screen.cursor
        out = frame(app, ["TAB"])
        self.assertIs(app.focused(), app.button)
        self.assertEqual(app.screen.cursor, parked)
        self.assertNotIn(HIDE, out)

    def test_no_bytes_while_the_cursor_rests(self):
        app = build()
        self.assertEqual(frame(app), "")
        self.assertEqual(frame(app), "")


if __name__ == "__main__":
    unittest.main()
