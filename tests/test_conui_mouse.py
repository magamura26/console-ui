"""
Headless tests for the mouse layer.

An earlier version shipped click + wheel + double click but had dropped
drag entirely: it requested ?1000h (no motion reports),
emitted MOUSE_DRAG from the parser that nothing dispatched, and had no
on_drag / on_wheel on Widget, no wheel on ListBox / Table, and no mouse in
popup_list / message_box. These tests pin all of that so it cannot
silently drop out again.

Same headless strategy as the other conui tests: stub termios/tty before any
console_ui import, drive dispatch directly, never call app.run() / RawMode.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App
from console_ui import app as app_mod
from console_ui import keyboard
from console_ui.widgets import Widget, Button, ListBox, Slider, Table, DataTable


def _app(*widgets):
    a = App(cols=100, rows=34, theme="syard")
    a.repaint = lambda: None          # never touch stdout in tests
    for w in widgets:
        a.add(w)
    return a


class Recorder(Widget):
    """Widget that records every mouse callback it receives."""
    kind = "recorder"

    def __init__(self, x, y, w=10, h=3):
        super().__init__(x, y, w, h)
        self.events = []

    def on_click(self, app, lx, ly):
        self.events.append(("click", lx, ly))

    def on_drag(self, app, lx, ly):
        self.events.append(("drag", lx, ly))

    def on_release(self, app, lx, ly):
        self.events.append(("release", lx, ly))

    def on_wheel(self, d, app):
        self.events.append(("wheel", d))
        return True


# ---------------------------------------------------------------------------
class TestWidgetBaseHooks(unittest.TestCase):
    def test_base_widget_has_the_four_mouse_hooks(self):
        for name in ("on_click", "on_drag", "on_release", "on_wheel"):
            self.assertTrue(callable(getattr(Widget, name, None)), name)

    def test_on_drag_default_is_a_no_op_not_a_click(self):
        seen = []

        class W(Widget):
            def on_click(self, app, lx, ly):
                seen.append((lx, ly))

        W(0, 0).on_drag(None, 4, 2)
        self.assertEqual(seen, [])

    def test_dragging_across_toggles_and_buttons_changes_nothing(self):
        from console_ui.widgets import Checkbox, Toggle, Button, Select
        fired = []
        cb, tg = Checkbox(0, 0, "&A"), Toggle(0, 0)
        bt = Button(0, 0, "&Go", on_activate=lambda a: fired.append("go"))

        class App:
            def popup_list(self, *a):
                fired.append("popup")
                return None
        se = Select(0, 0, ["x", "y"])
        for lx in range(6):
            cb.on_drag(None, lx, 0)
            tg.on_drag(None, lx, 0)
            bt.on_drag(None, lx, 0)
            se.on_drag(App(), lx, 0)
        self.assertFalse(cb.checked)
        self.assertFalse(tg.on)
        self.assertEqual(fired, [])

    def test_listbox_and_textinput_keep_drag_semantics(self):
        from console_ui.widgets import TextInput
        lb = ListBox(0, 0, [f"i{n}" for n in range(5)], h=7)
        lb.on_drag(None, 2, 3)          # ly 3 -> row 2 inside the box
        self.assertEqual(lb.sel, 2)
        ti = TextInput(0, 0, w=20, value="hello")
        ti.on_drag(None, 3, 0)
        self.assertEqual(ti.caret, 2)

    def test_fieldrow_forwards_drag_to_its_control(self):
        from console_ui.forms import FieldRow
        row = FieldRow(0, 0, "f", "Label", {"kind": "bool"}, "true")
        row.on_drag(None, row.label_w + 1, 0)
        self.assertTrue(row.control.checked)   # starts checked: a drag never toggles
        row2 = FieldRow(0, 0, "g", "Label", {"kind": "text"}, "abcdef")
        row2.on_drag(None, row2.label_w + 4, 0)
        self.assertEqual(row2.control.caret, 3)

    def test_on_wheel_default_is_ignore(self):
        self.assertFalse(Widget(0, 0).on_wheel(1, None))

    def test_slider_drag_tracks_the_pointer(self):
        s = Slider(0, 0, value=0, lo=0, hi=100, w=28)
        s.on_drag(None, (s.w - 6) - 1, 0)     # far right of the trough
        self.assertEqual(s.value, 100)
        s.on_drag(None, 0, 0)
        self.assertEqual(s.value, 0)


# ---------------------------------------------------------------------------
class TestWheelOnScrollables(unittest.TestCase):
    def test_listbox_wheel_moves_selection_and_clamps(self):
        lb = ListBox(0, 0, [f"i{n}" for n in range(5)], h=4)
        self.assertTrue(lb.on_wheel(1, None))
        self.assertEqual(lb.sel, 1)
        for _ in range(10):
            lb.on_wheel(1, None)
        self.assertEqual(lb.sel, 4)
        for _ in range(10):
            lb.on_wheel(-1, None)
        self.assertEqual(lb.sel, 0)

    def test_listbox_wheel_fires_on_select_only_on_change(self):
        calls = []
        lb = ListBox(0, 0, ["a", "b"], on_select=lambda i, app: calls.append(i))
        lb.on_wheel(1, None)
        lb.on_wheel(1, None)          # already at the end -> no change
        self.assertEqual(calls, [1])

    def test_listbox_wheel_on_empty_list_does_not_raise(self):
        lb = ListBox(0, 0, [])
        self.assertTrue(lb.on_wheel(1, None))

    def _table(self):
        cols = [{"title": "A", "w": 6}, {"title": "B", "w": 6}]
        rows = [[str(n), "x"] for n in range(6)]
        return Table(0, 0, cols, rows, w=20, h=8)

    def test_table_wheel_moves_selection(self):
        t = self._table()
        t.on_wheel(1, None)
        self.assertEqual(t.sel, 1)

    def test_table_drag_selects_rows_but_never_sorts(self):
        t = self._table()
        before = [r[0] for r in t.rows]
        t.on_drag(None, 2, 1)          # ly == 1 is the header row
        self.assertEqual([r[0] for r in t.rows], before,
                         "dragging across the header must not re-sort")
        t.on_drag(None, 2, 5)          # ly 5 -> row index 2
        self.assertEqual(t.sel, 2)

    def test_table_click_on_header_still_sorts(self):
        t = self._table()
        t.rows.reverse()
        t.on_click(None, 2, 1)
        self.assertEqual([r[0] for r in t.rows], ["0", "1", "2", "3", "4", "5"])

    def test_datatable_wheel_and_drag_fire_on_select(self):
        calls = []
        cols = [{"title": "A", "w": 6}]
        rows = [[str(n)] for n in range(6)]
        dt = DataTable(0, 0, cols, rows, w=20, h=8,
                       on_select=lambda i, app: calls.append(i))
        dt.on_wheel(1, None)
        dt.on_drag(None, 1, 6)         # ly 6 -> row index 3
        self.assertEqual(calls, [1, 3])
        self.assertEqual(dt.sel, 3)

    def test_datatable_drag_ignores_header(self):
        cols = [{"title": "A", "w": 6}]
        dt = DataTable(0, 0, cols, [["0"], ["1"]], w=20, h=8)
        dt.sel = 1
        dt.on_drag(None, 1, 1)
        self.assertEqual(dt.sel, 1)


# ---------------------------------------------------------------------------
class TestAppMouseDispatch(unittest.TestCase):
    def test_press_focuses_and_clicks_with_widget_local_coords(self):
        r = Recorder(10, 5)
        a = _app(r)
        a._dispatch(("MOUSE_DOWN", 13, 6, 0))
        self.assertEqual(r.events, [("click", 3, 1)])
        self.assertIs(a.focused(), r)

    def test_press_takes_the_drag_capture_and_release_frees_it(self):
        r = Recorder(10, 5)
        a = _app(r)
        a._dispatch(("MOUSE_DOWN", 11, 5, 0))
        self.assertIs(a._drag, r)
        a._dispatch(("MOUSE_UP", 11, 5, 0))
        self.assertIsNone(a._drag)
        self.assertIn(("release", 1, 0), r.events)

    def test_drag_follows_the_capture_holder_off_the_widget(self):
        r = Recorder(10, 5, w=4, h=2)
        a = _app(r)
        a._dispatch(("MOUSE_DOWN", 11, 5, 0))
        a._dispatch(("MOUSE_DRAG", 40, 20, 0))     # far outside r
        self.assertIn(("drag", 30, 15), r.events)

    def test_drag_without_a_prior_press_is_dropped(self):
        r = Recorder(10, 5)
        a = _app(r)
        a._dispatch(("MOUSE_DRAG", 11, 5, 0))
        self.assertEqual(r.events, [])

    def test_release_reaches_the_capture_holder_not_whats_under_the_cursor(self):
        r = Recorder(10, 5, w=4, h=2)
        other = Recorder(40, 20, w=4, h=2)
        a = _app(r, other)
        a._dispatch(("MOUSE_DOWN", 11, 5, 0))
        a._dispatch(("MOUSE_UP", 41, 20, 0))
        self.assertEqual(other.events, [])
        self.assertTrue(any(e[0] == "release" for e in r.events))

    def test_wheel_goes_to_the_widget_under_the_cursor(self):
        r = Recorder(10, 5)
        a = _app(r)
        a._dispatch(("MOUSE_WHEEL_UP", 11, 5, None))
        a._dispatch(("MOUSE_WHEEL_DOWN", 11, 5, None))
        self.assertEqual(r.events, [("wheel", -1), ("wheel", 1)])

    def test_disabled_widgets_take_no_capture_and_no_wheel(self):
        r = Recorder(10, 5)
        r.disabled = True
        a = _app(r)
        a._dispatch(("MOUSE_DOWN", 11, 5, 0))
        self.assertIsNone(a._drag)
        a._dispatch(("MOUSE_WHEEL_UP", 11, 5, None))
        self.assertNotIn(("wheel", -1), r.events)

    def test_double_click_layers_an_enter_on_top_of_the_click(self):
        """Unchanged fork behaviour, re-pinned here because the merge touched
        the surrounding dispatch: each MOUSE_DOWN fires on_click immediately,
        and a qualifying second one additionally sends ENTER."""
        seen = []

        class W(Widget):
            def on_click(self, app, lx, ly):
                seen.append("click")

            def on_key(self, key, app):
                seen.append(key)
                return True

        a = _app(W(2, 2, 6, 1))
        a._dispatch(("MOUSE_DOWN", 3, 2, 0))
        a._dispatch(("MOUSE_DOWN", 3, 2, 0))
        self.assertEqual(seen, ["click", "click", "ENTER"])

    def test_double_click_does_not_chain_into_a_triple(self):
        seen = []

        class W(Widget):
            def on_key(self, key, app):
                seen.append(key)
                return True

        a = _app(W(2, 2, 6, 1))
        for _ in range(3):
            a._dispatch(("MOUSE_DOWN", 3, 2, 0))
        self.assertEqual(seen, ["ENTER"])


# ---------------------------------------------------------------------------
class _Keys:
    """Stand-in for keyboard.read_key that replays a scripted sequence."""

    def __init__(self, seq):
        self.seq = list(seq)

    def __call__(self, fd=None, timeout=None):
        return self.seq.pop(0) if self.seq else "ESCAPE"


class _StubKeyboard:
    """Stand-in for the keyboard module as App sees it: read_key replays the
    script one key at a time and pump_input hands out one-key batches."""

    def __init__(self, seq):
        self.read_key = _Keys(seq)
        self.pump_input = lambda fd=None, first_timeout=None: [self.read_key()]


class TestOverlayMouse(unittest.TestCase):
    """popup_list / message_box once had their own nested key loops and lost
    their mouse handling there (they now share App._modal_loop, but the
    per-key behaviour pinned here is unchanged)."""

    def _run(self, seq, fn):
        real = app_mod.keyboard
        app_mod.keyboard = _StubKeyboard(seq)
        try:
            return fn()
        finally:
            app_mod.keyboard = real

    def test_popup_list_click_selects_the_row_under_the_cursor(self):
        a = _app()
        # popup at (5, 5), 1-cell border -> row 0 is y == 6
        got = self._run([("MOUSE_DOWN", 7, 8, 0)],
                        lambda: a.popup_list(5, 5, 20, ["a", "b", "c", "d"]))
        self.assertEqual(got, 2)

    def test_popup_list_click_outside_dismisses(self):
        a = _app()
        got = self._run([("MOUSE_DOWN", 80, 30, 0)],
                        lambda: a.popup_list(5, 5, 20, ["a", "b"]))
        self.assertIsNone(got)

    def test_popup_list_wheel_moves_the_selection(self):
        a = _app()
        got = self._run([("MOUSE_WHEEL_DOWN", 7, 7, None), "ENTER"],
                        lambda: a.popup_list(5, 5, 20, ["a", "b", "c"]))
        self.assertEqual(got, 1)

    def test_popup_list_ignores_drag_and_release(self):
        a = _app()
        got = self._run([("MOUSE_DRAG", 7, 7, 0), ("MOUSE_UP", 7, 7, 0), "ENTER"],
                        lambda: a.popup_list(5, 5, 20, ["a", "b"]))
        self.assertEqual(got, 0)

    def test_message_box_click_returns_the_clicked_button(self):
        a = _app()
        from console_ui.screen import Screen
        scr = Screen(a.cols, a.rows)
        a.repaint = lambda: (a.overlay(scr) if a.overlay else None)

        buttons = ("Yes", "No")
        w = max(len("T") + 8, len("line") + 6, 24)
        h = 1 + 5
        x = (a.cols - w) // 2
        y = (a.rows - h) // 2
        bx = x + (w - sum(len(b) + 4 for b in buttons) - 2 * (len(buttons) - 1)) // 2
        by = y + h - 2

        real = app_mod.keyboard
        app_mod.keyboard = _StubKeyboard([("MOUSE_DOWN", bx + 1, by, 0)])
        try:
            self.assertEqual(a.message_box("info", "T", ["line"], buttons=buttons),
                             "Yes")
        finally:
            app_mod.keyboard = real


# ---------------------------------------------------------------------------
class TestTerminalMouseMode(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "Unix RawMode only")
    def test_rawmode_requests_button_event_tracking(self):
        import inspect
        src = inspect.getsource(keyboard.RawMode)
        self.assertIn("?1002h", src,
                      "?1002h (button-event tracking) is what makes drag work; "
                      "?1000h alone never reports motion")
        self.assertIn("?1006h", src)      # SGR extended coordinates
        self.assertIn("?1002l", src)      # and it must be turned back off


class TestWindowsMouseDecode(unittest.TestCase):
    """keyboard_win.decode_mouse is pure, so it runs on any platform."""

    def setUp(self):
        from console_ui import keyboard_win
        self.kw = keyboard_win
        self.kw._prev_buttons[0] = 0

    def _rec(self, x=3, y=4, state=0, flags=0):
        return types.SimpleNamespace(
            dwMousePosition=types.SimpleNamespace(X=x, Y=y),
            dwButtonState=state, dwEventFlags=flags)

    def test_press_then_release_left(self):
        self.assertEqual(self.kw.decode_mouse(self._rec(state=0x1)),
                         ("MOUSE_DOWN", 3, 4, 0))
        self.assertEqual(self.kw.decode_mouse(self._rec(state=0x0)),
                         ("MOUSE_UP", 3, 4, 0))

    def test_move_while_held_is_a_drag_and_move_alone_is_dropped(self):
        self.kw.decode_mouse(self._rec(state=0x1))
        self.assertEqual(
            self.kw.decode_mouse(self._rec(x=9, y=9, state=0x1, flags=0x1)),
            ("MOUSE_DRAG", 9, 9, 0))
        self.assertIsNone(self.kw.decode_mouse(self._rec(state=0x0, flags=0x1)))

    def test_wheel_direction(self):
        up = self._rec(state=(120 << 16), flags=0x4)
        dn = self._rec(state=((-120 & 0xFFFF) << 16), flags=0x4)
        self.assertEqual(self.kw.decode_mouse(up)[0], "MOUSE_WHEEL_UP")
        self.assertEqual(self.kw.decode_mouse(dn)[0], "MOUSE_WHEEL_DOWN")

    def test_button_numbers_follow_the_sgr_convention(self):
        self.assertEqual(self.kw._sgr_button(0x1), 0)   # left
        self.assertEqual(self.kw._sgr_button(0x4), 1)   # middle
        self.assertEqual(self.kw._sgr_button(0x2), 2)   # right
        self.assertIsNone(self.kw._sgr_button(0))

    def test_horizontal_wheel_is_ignored(self):
        self.assertIsNone(self.kw.decode_mouse(self._rec(flags=0x8)))


if __name__ == "__main__":
    unittest.main()
