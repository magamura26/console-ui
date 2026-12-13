"""
Tests for A4: the cached desktop template + per-frame dirty settling in App.

Headless: App.repaint() writes to a redirected stdout; nothing touches a real
console. Every widget layer is still redrawn from the desktop up each frame,
but the frame is diffed against a snapshot taken at repaint start, so:

  * two consecutive repaints with no state change -> the second one renders
    nothing but a cursor-home (3 bytes);
  * a resize, a theme switch or a dotted-toggle -> every cell is repainted;
  * a single changed cell -> only that cell (plus positioning) hits the wire;
  * the desktop template is built once per (cols, rows, dotted) and reused;
  * the "clear" contract still holds: what a widget stops painting (Spinner
    gone idle, Label shortened, widgets swapped out, popup closed) reverts
    to desktop. These are the cases that rule out skipping the desktop draw
    when only (cols, rows, theme, dotted) is unchanged.
"""
import contextlib
import io
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui.widgets import Label, Panel, Button
from console_ui.widgets_ext import Spinner
from console_ui.screen import Screen
sys.path.insert(0, os.path.join(REPO, "tests"))
from wire_interp import painted  # noqa: E402
Screen.color_mode = "truecolor"   # pin: wire-byte assertions below are truecolor

COLS, ROWS = 60, 20
_ESC = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _paint(app):
    """repaint() with stdout captured; returns the ANSI string written."""
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        app.repaint()
    return sink.getvalue()


def _glyphs(out, cols=COLS, rows=ROWS):
    """Number of cells the render touched: written or erased, counted by
    the model terminal of tests/wire_interp.py."""
    return painted(out, cols, rows)


def _cell(app, x, y):
    scr = app.screen
    i = scr._i(x, y)
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def _desktop_cell(x, y):
    if (x + y) % 2 == 0:
        return "·", "desktopFg", "desktopBg", 0
    return " ", "text", "desktopBg", 0


def _app(**kw):
    a = App(cols=COLS, rows=ROWS, **kw)
    a.menubar = [("&File", [{"label": "&Quit"}])]
    a.add(Panel(4, 3, 30, 8, "P"))
    a.add(Button(6, 5, "&Go"))
    return a


# --------------------------------------------------------------------------- #
class TestUnchangedFrameIsNoOp(unittest.TestCase):
    def test_second_repaint_sends_nothing(self):
        a = _app()
        first = _paint(a)
        self.assertEqual(_glyphs(first), COLS * ROWS)      # keyframe
        second = _paint(a)
        self.assertEqual(second, "")
        self.assertEqual(len(second.encode("utf-8")), 0)
        self.assertFalse(any(a.screen._dirty))

    def test_many_idle_frames_stay_no_op(self):
        a = _app()
        _paint(a)
        for _ in range(5):
            self.assertEqual(_paint(a), "")

    def test_idle_frame_with_overlay_up_is_no_op(self):
        a = _app()
        a.overlay = lambda scr: scr.box(10, 10, 20, 5, "accent", "winBg2", "single")
        _paint(a)
        self.assertEqual(_paint(a), "")

    def test_single_changed_cell_renders_little(self):
        a = _app()
        lbl = a.add(Label(40, 15, "abc"))
        _paint(a)
        lbl.text_ = "abd"
        out = _paint(a)
        self.assertEqual(_glyphs(out), 1)
        self.assertIn("d", out)
        self.assertLess(len(out), 80)


# --------------------------------------------------------------------------- #
class TestFullRedrawTriggers(unittest.TestCase):
    def test_resize_repaints_every_cell(self):
        a = _app()
        _paint(a)
        a._dispatch(("RESIZE", COLS + 10, ROWS + 4, None))
        out = _paint(a)
        self.assertEqual(_glyphs(out, COLS + 10, ROWS + 4), (COLS + 10) * (ROWS + 4))
        # Desktop dots are laid down at the new size, right up to the new
        # right edge and the row above the status bar.
        self.assertEqual(_cell(a, COLS + 9, ROWS + 2),
                         _desktop_cell(COLS + 9, ROWS + 2))
        self.assertEqual(_paint(a), "")               # and settles again

    def test_theme_switch_repaints_every_cell(self):
        a = _app(theme="syard")
        _paint(a)
        self.assertEqual(_paint(a), "")               # idle: nothing
        a.set_theme("dracula")
        out = _paint(a)
        self.assertEqual(_glyphs(out), COLS * ROWS)
        # ...with the new palette's desktop colour actually on the wire.
        from console_ui.screen import hex_to_rgb
        from console_ui.themes import THEMES
        r, g, b = hex_to_rgb(THEMES["dracula"]["desktopBg"])
        self.assertIn("48;2;%d;%d;%dm" % (r, g, b), out)
        self.assertEqual(_paint(a), "")               # idle again

    def test_dotted_toggle_rewrites_desktop(self):
        a = _app()
        _paint(a)
        a.dotted = False
        out = _paint(a)
        self.assertNotIn("·", a.screen.ch)
        # About half the exposed desktop changed (every dot cell); nothing else.
        self.assertGreater(_glyphs(out), COLS * ROWS // 4)
        self.assertLess(_glyphs(out), COLS * ROWS)
        self.assertEqual(_paint(a), "")
        a.dotted = True
        _paint(a)
        self.assertEqual(_cell(a, COLS - 1, ROWS - 2), _desktop_cell(COLS - 1, ROWS - 2))

    def test_mark_all_dirty_survives_settle(self):
        a = _app()
        _paint(a)
        a.screen.mark_all_dirty()                            # e.g. Ctrl+L style refresh
        self.assertEqual(_glyphs(_paint(a)), COLS * ROWS)


# --------------------------------------------------------------------------- #
class TestTemplateCache(unittest.TestCase):
    def test_template_built_once_and_reused(self):
        a = _app()
        _paint(a)
        tpl = a._desktop_tpl
        self.assertEqual(a._desktop_key, (COLS, ROWS, True))
        for _ in range(3):
            _paint(a)
        self.assertIs(a._desktop_tpl, tpl)

    def test_template_rebuilt_on_resize_and_dotted(self):
        a = _app()
        _paint(a)
        tpl = a._desktop_tpl
        a._dispatch(("RESIZE", COLS + 1, ROWS, None))
        _paint(a)
        self.assertIsNot(a._desktop_tpl, tpl)
        self.assertEqual(a._desktop_key, (COLS + 1, ROWS, True))
        tpl = a._desktop_tpl
        a.dotted = False
        _paint(a)
        self.assertIsNot(a._desktop_tpl, tpl)
        self.assertEqual(a._desktop_key, (COLS + 1, ROWS, False))

    def test_template_not_keyed_on_theme(self):
        # Cells hold role names; a theme swap changes no buffer content, so
        # the template is kept and set_theme's _prev reset does the repaint.
        a = _app()
        _paint(a)
        tpl = a._desktop_tpl
        a.set_theme("mono")
        _paint(a)
        self.assertIs(a._desktop_tpl, tpl)

    def test_template_matches_old_clear_plus_dots(self):
        a = App(cols=7, rows=5)
        from console_ui.screen import Screen
        ref = Screen(7, 5)
        ref.clear("text", "desktopBg")
        for y in range(5):
            for x in range(7):
                if (x + y) % 2 == 0:
                    ref.put(x, y, "·", "desktopFg", "desktopBg")
        a._draw_desktop(a.screen)
        self.assertEqual(a.screen.ch, ref.ch)
        self.assertEqual(a.screen.fg, ref.fg)
        self.assertEqual(a.screen.bg, ref.bg)
        self.assertEqual(a.screen.at, ref.at)

    def test_draw_desktop_standalone_marks_dirty(self):
        # Outside repaint (no settle) _draw_desktop must still honour the
        # Screen contract: changed cells are dirty.
        a = App(cols=10, rows=4)
        a.screen.clear("text", "desktopBg")     # fresh Screen's 'bg' role is unpainted
        a.screen.put(3, 2, "X", "accent", "winBg")
        a.screen.render(a.palette)              # presented: nothing dirty
        a._draw_desktop(a.screen)
        self.assertEqual(a.screen._dirty[a.screen._i(3, 2)], 1)
        self.assertEqual(_cell(a, 3, 2), _desktop_cell(3, 2))


# --------------------------------------------------------------------------- #
class TestClearContractStillHolds(unittest.TestCase):
    """What a layer stops painting reverts to desktop — the behaviour that
    forbids skipping the desktop draw on an 'unchanged' cache key."""

    def test_spinner_gone_idle_is_erased(self):
        a = _app()
        sp = a.add(Spinner(40, 12, "busy"))
        sp.active = True
        _paint(a)
        self.assertEqual(a.screen.ch[a.screen._i(42, 12)], "b")
        sp.active = False
        out = _paint(a)
        for x in range(40, 46):
            self.assertEqual(_cell(a, x, 12), _desktop_cell(x, 12))
        self.assertGreater(_glyphs(out), 0)                  # erasure hit the wire

    def test_shortened_label_leaves_no_tail(self):
        a = _app()
        lbl = a.add(Label(40, 14, "long text"))
        _paint(a)
        lbl.text_ = "sh"
        _paint(a)
        self.assertEqual(a.screen.ch[a.screen._i(41, 14)], "h")
        for x in range(42, 49):
            self.assertEqual(_cell(a, x, 14), _desktop_cell(x, 14))

    def test_swapping_widgets_out_clears_them(self):
        a = _app()
        _paint(a)
        self.assertEqual(a.screen.ch[a.screen._i(4, 3)], "┌")   # panel corner
        a.widgets = []                                           # pages.py style swap
        a.focus_list = []
        a.focus_idx = 0
        _paint(a)
        self.assertEqual(_cell(a, 4, 3), _desktop_cell(4, 3))
        self.assertEqual(_cell(a, 20, 6), _desktop_cell(20, 6))

    def test_closed_overlay_is_erased(self):
        a = _app()
        a.overlay = lambda scr: scr.box(40, 10, 15, 6, "accent", "winBg2", "single")
        _paint(a)
        self.assertEqual(a.screen.ch[a.screen._i(40, 10)], "┌")
        a.overlay = None
        _paint(a)
        for x in range(40, 55):
            self.assertEqual(_cell(a, x, 10), _desktop_cell(x, 10))
        self.assertEqual(_paint(a), "")


if __name__ == "__main__":
    unittest.main()
