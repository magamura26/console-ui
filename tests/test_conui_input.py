"""
Headless tests for the console_ui App input layer: mouse decoding, double-click
activation, menu-bar / dropdown mouse hit-testing, and keyboard accelerators.

Windows strategy (same as the other conui tests): stub termios/tty BEFORE any
console_ui import so console_ui.app and console_ui.keyboard import on a box with
no real TTY. We never call App.run() / RawMode — the raw-mode/event-loop code
only touches termios inside methods we don't invoke. Blocking-loop logic is
exercised via the pure helpers it was factored into.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui import keyboard
from console_ui.widgets import Button, Widget


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #
def _feed_mouse(payload):
    """Run keyboard._read_sgr_mouse against an os.pipe primed with `payload`
    (the bytes AFTER the '\\x1b[<' prefix, e.g. '0;5;3M'). Returns the tuple."""
    r, w = os.pipe()
    try:
        os.write(w, payload.encode("ascii"))
        return keyboard._read_sgr_mouse(r)
    finally:
        os.close(r)
        os.close(w)


class RecordButton(Button):
    """Button that counts activations and click coordinates."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.activations = 0
        self.clicks = []
        self.releases = []

    def activate(self, app):
        self.activations += 1
        super().activate(app)

    def on_click(self, app, lx, ly):
        self.clicks.append((lx, ly))
        super().on_click(app, lx, ly)

    def on_release(self, app, lx, ly):
        self.releases.append((lx, ly))


def _make_app():
    # Fixed geometry so no terminal query is needed.
    return App(cols=100, rows=34)


# --------------------------------------------------------------------------- #
# Phase 1 — mouse decoding                                                     #
# --------------------------------------------------------------------------- #
class TestMouseDecode(unittest.TestCase):
    def test_left_press_returns_4tuple_btn0(self):
        # SGR: button 0, col 5, row 3, 'M' = press. x/y are 0-based (col-1).
        self.assertEqual(_feed_mouse("0;5;3M"), ("MOUSE_DOWN", 4, 2, 0))

    def test_right_press_btn2(self):
        self.assertEqual(_feed_mouse("2;5;3M"), ("MOUSE_DOWN", 4, 2, 2))

    def test_middle_press_btn1(self):
        self.assertEqual(_feed_mouse("1;5;3M"), ("MOUSE_DOWN", 4, 2, 1))

    def test_release_lowercase_m_btn(self):
        self.assertEqual(_feed_mouse("0;5;3m"), ("MOUSE_UP", 4, 2, 0))

    def test_drag_bit32_keeps_button(self):
        # 32 (motion) | 0 (left) -> DRAG, btn 0
        self.assertEqual(_feed_mouse("32;5;3M"), ("MOUSE_DRAG", 4, 2, 0))

    def test_wheel_up_btn_none(self):
        # 64 = wheel; low bit 0 -> up
        self.assertEqual(_feed_mouse("64;5;3M"), ("MOUSE_WHEEL_UP", 4, 2, None))

    def test_wheel_down_btn_none(self):
        self.assertEqual(_feed_mouse("65;5;3M"), ("MOUSE_WHEEL_DOWN", 4, 2, None))

    def test_all_mouse_tuples_have_arity_4(self):
        for payload in ("0;5;3M", "0;5;3m", "32;5;3M", "64;5;3M", "65;5;3M"):
            self.assertEqual(len(_feed_mouse(payload)), 4, payload)


# --------------------------------------------------------------------------- #
# Phase 1 — double-click decision (pure helper)                               #
# --------------------------------------------------------------------------- #
class TestDoubleClickDecision(unittest.TestCase):
    TH = App.DOUBLE_CLICK_SECS

    def test_no_prior_click_is_not_double(self):
        self.assertFalse(App._is_double_click(None, 1.0, 4, 2, 0, None, self.TH))

    def test_same_widget_within_threshold_is_double(self):
        w = object()
        last = (1.0, 4, 2, 0, w)
        self.assertTrue(App._is_double_click(last, 1.2, 4, 2, 0, w, self.TH))

    def test_slow_second_click_is_not_double(self):
        w = object()
        last = (1.0, 4, 2, 0, w)
        self.assertFalse(App._is_double_click(last, 1.5, 4, 2, 0, w, self.TH))

    def test_right_button_second_is_not_double(self):
        w = object()
        last = (1.0, 4, 2, 0, w)
        self.assertFalse(App._is_double_click(last, 1.2, 4, 2, 2, w, self.TH))

    def test_right_button_first_is_not_double(self):
        w = object()
        last = (1.0, 4, 2, 2, w)
        self.assertFalse(App._is_double_click(last, 1.2, 4, 2, 0, w, self.TH))

    def test_different_widget_is_not_double(self):
        w1, w2 = object(), object()
        last = (1.0, 4, 2, 0, w1)
        self.assertFalse(App._is_double_click(last, 1.2, 4, 2, 0, w2, self.TH))

    def test_empty_space_same_cell_is_double(self):
        last = (1.0, 4, 2, 0, None)
        self.assertTrue(App._is_double_click(last, 1.2, 4, 2, 0, None, self.TH))

    def test_empty_space_different_cell_is_not_double(self):
        last = (1.0, 4, 2, 0, None)
        self.assertFalse(App._is_double_click(last, 1.2, 9, 9, 0, None, self.TH))


# --------------------------------------------------------------------------- #
# Phase 1 — _dispatch_mouse integration                                       #
# --------------------------------------------------------------------------- #
class TestDispatchMouse(unittest.TestCase):
    def test_single_click_focuses_and_calls_on_click_not_activate(self):
        app = _make_app()
        b = RecordButton(4, 4, "&Go")
        app.add(b)
        app._dispatch(("MOUSE_DOWN", 4, 4, 0))
        self.assertEqual(app.focus_idx, app.focus_list.index(b))
        self.assertEqual(len(b.clicks), 1)
        # single click activates via on_click's own activate() (Button behavior),
        # but must NOT be double-activated
        self.assertEqual(b.activations, 1)

    def test_double_click_on_button_adds_activation(self):
        app = _make_app()
        b = RecordButton(4, 4, "&Go")
        app.add(b)
        app._dispatch(("MOUSE_DOWN", 4, 4, 0))
        first = b.activations
        app._dispatch(("MOUSE_DOWN", 4, 4, 0))   # immediate second -> double
        # second click: on_click activate (+1) then ENTER activate (+1)
        self.assertEqual(b.activations, first + 2)
        # _last_click reset -> a third immediate click is a fresh single
        self.assertIsNone(app._last_click)

    def test_slow_second_click_no_extra_activation(self):
        app = _make_app()
        b = RecordButton(4, 4, "&Go")
        app.add(b)
        app._dispatch(("MOUSE_DOWN", 4, 4, 0))
        # Force the stored timestamp far into the past so the next click is slow.
        t, x, y, btn, w = app._last_click
        app._last_click = (t - 10.0, x, y, btn, w)
        app._dispatch(("MOUSE_DOWN", 4, 4, 0))
        # only per-click on_click activations, no synthesized ENTER
        self.assertEqual(b.activations, 2)

    def test_right_double_click_does_not_activate_via_enter(self):
        app = _make_app()
        b = RecordButton(4, 4, "&Go")
        app.add(b)
        app._dispatch(("MOUSE_DOWN", 4, 4, 2))
        app._dispatch(("MOUSE_DOWN", 4, 4, 2))
        # Button.on_click activates regardless of button, but no double ENTER.
        # Two right clicks -> two on_click activations, no third from ENTER.
        self.assertEqual(b.activations, 2)

    def test_mouse_up_calls_on_release(self):
        app = _make_app()
        b = RecordButton(4, 4, "&Go")
        app.add(b)
        app._dispatch(("MOUSE_UP", 4, 4, 0))
        self.assertEqual(b.releases, [(0, 0)])

    def test_wheel_still_dispatches(self):
        seen = []

        class WheelWidget(Widget):
            def on_wheel(self, d, app):
                seen.append(d)

        app = _make_app()
        w = WheelWidget(4, 4, 10, 3)
        app.add(w)
        app._dispatch(("MOUSE_WHEEL_UP", 5, 5, None))
        app._dispatch(("MOUSE_WHEEL_DOWN", 5, 5, None))
        self.assertEqual(seen, [-1, 1])


# --------------------------------------------------------------------------- #
# Phase 2 — menu-bar / dropdown mouse hit-math (pure helpers)                  #
# --------------------------------------------------------------------------- #
class TestMenubarHit(unittest.TestCase):
    def _app_with_menubar(self):
        app = _make_app()
        app.menubar = [
            ("&File", [{"label": "&Open", "action": lambda a: None}]),
            ("&Theme", [{"label": "&Dark", "action": lambda a: None}]),
        ]
        # Populate _menu_x the same way _draw_menubar does.
        app._draw_menubar(app.screen)
        return app

    def test_hit_first_label(self):
        app = self._app_with_menubar()
        x0, x1 = app._menu_x[0]
        self.assertEqual(app._menubar_hit(x0, 0), 0)
        self.assertEqual(app._menubar_hit(x1 - 1, 0), 0)

    def test_hit_second_label(self):
        app = self._app_with_menubar()
        x0, x1 = app._menu_x[1]
        self.assertEqual(app._menubar_hit(x0, 0), 1)

    def test_gap_between_labels_is_none(self):
        app = self._app_with_menubar()
        gap = app._menu_x[0][1]  # exclusive end of first label -> in the gap
        self.assertIsNone(app._menubar_hit(gap, 0))

    def test_non_row_zero_is_none(self):
        app = self._app_with_menubar()
        x0, _ = app._menu_x[0]
        self.assertIsNone(app._menubar_hit(x0, 1))

    def test_far_right_indicator_area_is_inert(self):
        app = self._app_with_menubar()
        self.assertIsNone(app._menubar_hit(app.cols - 3, 0))


class TestMenuItemAt(unittest.TestCase):
    def setUp(self):
        # box at (2, 1) 20 wide, 5 tall: items occupy rows 2,3,4 (by+1+i)
        self.box = (2, 1, 20, 5)
        self.items = [
            {"label": "&Open"},
            {"sep": True},
            {"label": "&Save", "disabled": True},
            {"label": "E&xit"},
        ]

    def test_first_item(self):
        self.assertEqual(App._menu_item_at(self.items, 5, 2, self.box), 0)

    def test_separator_row_is_none(self):
        self.assertIsNone(App._menu_item_at(self.items, 5, 3, self.box))

    def test_disabled_row_is_none(self):
        self.assertIsNone(App._menu_item_at(self.items, 5, 4, self.box))

    def test_enabled_row_after_disabled(self):
        self.assertEqual(App._menu_item_at(self.items, 5, 5, self.box), 3)

    def test_column_left_of_box_is_none(self):
        self.assertIsNone(App._menu_item_at(self.items, 2, 2, self.box))

    def test_column_right_of_box_is_none(self):
        self.assertIsNone(App._menu_item_at(self.items, 21, 2, self.box))

    def test_row_below_items_is_none(self):
        self.assertIsNone(App._menu_item_at(self.items, 5, 9, self.box))

    def test_title_row_is_none(self):
        # row == by (the top border) -> row math gives -1 -> None
        self.assertIsNone(App._menu_item_at(self.items, 5, 1, self.box))


class TestMenubarClickRouting(unittest.TestCase):
    def test_click_menubar_label_opens_menu(self):
        opened = []
        app = _make_app()
        app.menubar = [
            ("&File", [{"label": "&Open", "action": lambda a: None}]),
        ]
        app._draw_menubar(app.screen)
        # Stub _run_menubar so we don't enter the blocking loop.
        app._run_menubar = lambda i: opened.append(i)
        x0, _ = app._menu_x[0]
        app._dispatch(("MOUSE_DOWN", x0, 0, 0))
        self.assertEqual(opened, [0])

    def test_click_indicator_area_does_not_open_menu(self):
        opened = []
        app = _make_app()
        app.menubar = [("&File", [{"label": "&Open", "action": lambda a: None}])]
        app._draw_menubar(app.screen)
        app._run_menubar = lambda i: opened.append(i)
        app._dispatch(("MOUSE_DOWN", app.cols - 3, 0, 0))
        self.assertEqual(opened, [])


# --------------------------------------------------------------------------- #
# Phase 3 — accelerators                                                       #
# --------------------------------------------------------------------------- #
class TestMenuAccelMatch(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"label": "&Open"},
            {"sep": True},
            {"label": "&Save", "disabled": True},
            {"label": "E&xit"},
        ]

    def test_match_first(self):
        self.assertEqual(App._menu_accel_match(self.items, "o"), 0)

    def test_match_case_insensitive(self):
        self.assertEqual(App._menu_accel_match(self.items, "O"), 0)

    def test_match_mid_label(self):
        self.assertEqual(App._menu_accel_match(self.items, "x"), 3)

    def test_disabled_item_not_matched(self):
        self.assertIsNone(App._menu_accel_match(self.items, "s"))

    def test_unknown_letter_is_none(self):
        self.assertIsNone(App._menu_accel_match(self.items, "z"))

    def test_multichar_is_none(self):
        self.assertIsNone(App._menu_accel_match(self.items, "ox"))


class TestWidgetHotkeyMatch(unittest.TestCase):
    def test_button_hotkey_matches(self):
        app = _make_app()
        b = Button(4, 4, "&Save")
        app.add(b)
        self.assertIs(app._widget_hotkey_match("s"), b)

    def test_case_insensitive(self):
        app = _make_app()
        b = Button(4, 4, "&Save")
        app.add(b)
        self.assertIs(app._widget_hotkey_match("S"), b)

    def test_disabled_widget_not_matched(self):
        app = _make_app()
        b = Button(4, 4, "&Save", disabled=True)
        app.add(b)
        self.assertIsNone(app._widget_hotkey_match("s"))

    def test_hidden_widget_not_matched(self):
        app = _make_app()
        b = Button(4, 4, "&Save")
        b.hidden = True
        app.add(b)
        self.assertIsNone(app._widget_hotkey_match("s"))

    def test_no_match_is_none(self):
        app = _make_app()
        app.add(Button(4, 4, "&Save"))
        self.assertIsNone(app._widget_hotkey_match("q"))


class TestAltHotkeyDispatch(unittest.TestCase):
    def test_alt_activates_button_and_focuses(self):
        fired = []
        app = _make_app()
        b = Button(4, 4, "&Save", on_activate=lambda a: fired.append(1))
        app.add(b)
        # move focus elsewhere first
        other = Button(20, 4, "&Quit")
        app.add(other)
        app.focus_idx = app.focus_list.index(other)
        app._dispatch("ALT_s")
        self.assertEqual(fired, [1])
        self.assertEqual(app.focus_idx, app.focus_list.index(b))

    def test_menubar_takes_precedence_over_widget(self):
        opened = []
        fired = []
        app = _make_app()
        app.menubar = [("&Save all", [{"label": "&X", "action": lambda a: None}])]
        app._draw_menubar(app.screen)
        app._run_menubar = lambda i: opened.append(i)
        b = Button(4, 4, "&Save", on_activate=lambda a: fired.append(1))
        app.add(b)
        app._dispatch("ALT_s")
        self.assertEqual(opened, [0])
        self.assertEqual(fired, [])   # widget not activated when menubar matched

    def test_bare_letter_does_not_trigger_widget_hotkey(self):
        fired = []
        app = _make_app()
        b = Button(4, 4, "&Save", on_activate=lambda a: fired.append(1))
        app.add(b)
        app.focus_idx = 0   # Button focused; bare 's' -> Button.on_key returns False
        app._dispatch("s")
        # Button.on_key only reacts to ENTER/Space, so bare 's' does nothing here.
        self.assertEqual(fired, [])

    def test_disabled_button_alt_does_not_fire(self):
        fired = []
        app = _make_app()
        b = Button(4, 4, "&Save", on_activate=lambda a: fired.append(1),
                   disabled=True)
        app.add(b)
        app._dispatch("ALT_s")
        self.assertEqual(fired, [])


if __name__ == "__main__":
    unittest.main()
