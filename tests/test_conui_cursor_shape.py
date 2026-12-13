"""
U6.2 (conmux plan): ``Screen.cursor_shape``, DECSCUSR (``CSI Ps SP q``).

None (the default) sends nothing new: the wire is byte-identical to a
screen that never heard of the attribute. A shape 0-6 goes out with the
hardware cursor, once per change; back to None sends ``CSI 0 SP q`` once.
``App`` resets a shape it sent when it quits or suspends, and takes back a
shape a widget set when no widget sets it again (as it does for
``Screen.cursor``). The bytes are the same from the Python and the Rust
renderer (the cursor block is shared, after the cell kernel), and the strict
model terminal ``wire_interp.Terminal`` follows them.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import _accel  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput, Widget  # noqa: E402
from wire_interp import Terminal, WireError  # noqa: E402

PALETTE = {"bg": "#000000", "text": "#ffffff", "fg": "#ffffff"}
SHOW = "\x1b[?25h"


def _shape(n):
    return "\x1b[%d q" % n


def _script(scr):
    """Frames of a fixed script over cursor moves and shapes."""
    out = []
    steps = [((2, 1), None), ((2, 1), 5), ((2, 1), 5), ((4, 1), 5), ((4, 1), 2),
             (None, 2), ((4, 2), 2), ((4, 2), None), ((4, 2), None), ((1, 1), 0)]
    for k, (cur, shape) in enumerate(steps):
        scr.text(0, 0, "frame %d" % k, "text", "bg")
        scr.cursor = cur
        scr.cursor_shape = shape
        out.append(scr.render(PALETTE))
    return out


class ScreenTests(unittest.TestCase):
    def test_none_sends_what_it_always_sent(self):
        a, b = Screen(20, 4), Screen(20, 4)
        for scr in (a, b):
            scr.text(0, 0, "hello", "text", "bg")
            scr.cursor = (3, 2)
        b.cursor_shape = None
        fa, fb = a.render(PALETTE), b.render(PALETTE)
        self.assertEqual(fa, fb)
        self.assertNotIn(" q", fa)
        self.assertIsNone(Screen.cursor_shape)

    def test_a_shape_goes_out_with_the_cursor_once_per_change(self):
        scr = Screen(20, 4)
        scr.cursor = (2, 1)
        scr.cursor_shape = 5
        first = scr.render(PALETTE)
        self.assertIn(SHOW + _shape(5), first)
        self.assertEqual(scr.render(PALETTE), "")           # unchanged: nothing
        scr.cursor_shape = 2
        self.assertEqual(scr.render(PALETTE), _shape(2))    # no move needed
        scr.cursor_shape = None
        self.assertEqual(scr.render(PALETTE), _shape(0))    # back to the default
        self.assertEqual(scr.render(PALETTE), "")

    def test_no_shape_while_the_cursor_is_hidden(self):
        scr = Screen(20, 4)
        scr.cursor_shape = 3
        self.assertNotIn(_shape(3), scr.render(PALETTE))
        scr.hardware_cursor = False
        scr.cursor = (1, 1)
        self.assertNotIn(_shape(3), scr.render(PALETTE))
        scr.hardware_cursor = True
        self.assertIn(_shape(3), scr.render(PALETTE))

    def test_values_outside_0_to_6_send_nothing(self):
        scr = Screen(20, 4)
        scr.cursor = (1, 1)
        scr.render(PALETTE)
        for bad in (7, -1, "bar", 2.0):
            scr.cursor_shape = bad
            self.assertNotIn(" q", scr.render(PALETTE), bad)

    def test_reset_after_a_shape_was_sent(self):
        scr = Screen(20, 4)
        self.assertEqual(scr.reset_cursor_shape(), "")
        scr.cursor = (1, 1)
        scr.cursor_shape = 6
        scr.render(PALETTE)
        self.assertEqual(scr.reset_cursor_shape(), _shape(0))
        self.assertEqual(scr.reset_cursor_shape(), "")
        # the terminal is at its default again: the next frame sends 6 again
        self.assertIn(_shape(6), scr.render(PALETTE))

    def test_python_and_rust_renderers_send_the_same_bytes(self):
        a, b = Screen(20, 4), Screen(20, 4)
        b.use_core = False
        self.assertEqual(_script(a), _script(b))

    @unittest.skipIf(_accel.core is None, "console_ui_core not loaded")
    def test_the_rust_renderer_is_the_one_in_use(self):
        scr = Screen(20, 4)
        self.assertTrue(scr.use_core)
        self.assertIn(_shape(5), "".join(_script(scr)))

    def test_the_model_terminal_follows_the_stream(self):
        scr = Screen(20, 4)
        term = Terminal(20, 4)
        seen = []
        for frame in _script(scr):
            term.feed(frame)
            seen.append(term.cursor_shape)
        self.assertEqual(seen, [None, 5, 5, 5, 2, 2, 2, 0, 0, 0])
        self.assertEqual(term.cursor_visible, True)


class ModelTerminalTests(unittest.TestCase):
    def test_decscusr_is_parsed(self):
        term = Terminal(10, 2)
        self.assertIsNone(term.cursor_shape)
        term.feed("\x1b[4 q")
        self.assertEqual(term.cursor_shape, 4)
        term.feed("\x1b[ q")
        self.assertEqual(term.cursor_shape, 0)

    def test_out_of_range_and_other_intermediates_raise(self):
        term = Terminal(10, 2)
        with self.assertRaises(WireError):
            term.feed("\x1b[7 q")
        with self.assertRaises(WireError):
            term.feed("\x1b[1 p")
        with self.assertRaises(WireError):
            term.feed("\x1b[1;2 q")


class _Shaper(Widget):
    """Parks the cursor with a shape while focused, like TerminalView."""

    def __init__(self, x, y, shape):
        super().__init__(x, y, 6, 1)
        self.shape = shape

    def draw(self, scr, t, app, focused):
        scr.text(self.x, self.y, "shaper", "text", "winBg")
        if focused:
            scr.cursor = (self.x, self.y)
            scr.cursor_shape = self.shape


class AppTests(unittest.TestCase):
    def _app(self):
        app = App(cols=40, rows=10)
        app.intro = None
        shaper = app.add(_Shaper(2, 2, 6))
        field = app.add(TextInput(2, 5, w=20))
        app._focus_widget(shaper)
        return app, shaper, field

    def test_a_widget_shape_is_taken_back_when_focus_leaves(self):
        app, _shaper, field = self._app()
        app._compose(app.screen)
        self.assertEqual(app.screen.cursor_shape, 6)
        self.assertIn(_shape(6), app.screen.render(app.palette))
        app._focus_widget(field)
        app._compose(app.screen)
        self.assertIsNone(app.screen.cursor_shape)
        self.assertIn(_shape(0), app.screen.render(app.palette))

    def test_a_shape_the_application_set_stays(self):
        app, _shaper, field = self._app()
        app._focus_widget(field)
        app.screen.cursor_shape = 4
        app._compose(app.screen)
        app._compose(app.screen)
        self.assertEqual(app.screen.cursor_shape, 4)

    def test_quitting_resets_the_shape(self):
        app, _shaper, _field = self._app()
        h = Harness(app, size=(40, 10))
        frames = h.run([[]])
        sent = h.initial.ansi + "".join(f.ansi for f in frames)
        self.assertIn(_shape(6), sent)
        self.assertEqual(sent.count(_shape(6)), 1)
        self.assertTrue(frames[-1].ansi.endswith(_shape(0)), repr(frames[-1].ansi[-20:]))

    def test_no_shape_no_reset(self):
        app = App(cols=40, rows=10)
        app.intro = None
        app.add(TextInput(2, 5, w=20))
        frames = Harness(app, size=(40, 10)).run([["a"]])
        self.assertNotIn(" q", "".join(f.ansi for f in frames))

    def test_suspend_resets_and_the_next_frame_sends_it_again(self):
        app, _shaper, _field = self._app()
        out = []
        app._emit = out.append
        app.transport.exit = lambda: None
        app.transport.enter = lambda **kw: None
        app._poll_resize = lambda: None
        app._compose(app.screen)
        app._emit(app.screen.render(app.palette))
        app._running = True
        try:
            with app.suspend():
                pass
        finally:
            app._running = False
        self.assertEqual(out[-1], _shape(0))
        app._compose(app.screen)
        self.assertIn(_shape(6), app.screen.render(app.palette))


if __name__ == "__main__":
    unittest.main()
