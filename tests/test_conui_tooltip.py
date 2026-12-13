"""
Tests for Group D: hover tooltips, the global rest delay, and the F1 keyboard
fallback.

Headless, same strategy as the other conui tests (termios/tty stubbed before
any console_ui import; nothing touches a real console). Two extra fixtures:

  * ``_Clock`` replaces ``time.monotonic`` for the duration of a test, so the
    rest delay is exercised exactly rather than by sleeping. It is installed
    on the ``time`` module object that ``console_ui.app`` holds, which is the
    stdlib module — mock.patch.object restores it either way.
  * ``_paint`` runs the real ``App.repaint`` with stdout redirected, so the
    tooltip box can be asserted cell by cell in ``app.screen`` while still
    going through the actual draw ordering (desktop → widgets → status →
    tooltip → overlay).

Pinned behaviour:
  * no tip before ``tooltip_delay``, a tip at/after it;
  * every MOUSE_MOVE / click / wheel / key hides the tip and restarts the rest
    timer, and each of those also calls invalidate();
  * box geometry: line + 2 padding + 2 border, anchored at (x+1, y+1);
  * clamping at the right/bottom edges and the never-cover-the-cursor shift;
  * str tooltips wrap to ``tooltip_max_w``, list tooltips stay as given,
    callables are invoked as ``tooltip(widget, app)``;
  * with ``hover=False`` (the default) no MOUSE_MOVE is even requested from
    the terminal and the tick never produces a tip;
  * ``FieldRow.set_error`` text surfaces as that row's tooltip;
  * ``tooltip_key`` (F1) shows the focused widget's tooltip with no mouse at
    all, and is not shadowed by anything conui binds today.
"""
import contextlib
import io
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard
from console_ui import termsize
from console_ui import app as app_mod
from console_ui import i18n
from console_ui.app import App, HINTS
from console_ui.forms import FieldRow
from console_ui.screen import display_width
from console_ui.widgets import Widget

COLS, ROWS = 80, 24

# What RawMode.__enter__ writes with hover off (the A5 regression constant);
# ?1003h must not be in it, which is what keeps tooltips mouse-free by default.
NO_HOVER_ENTER = "\x1b[?1049h\x1b[?25l\x1b[2J\x1b[?1002h\x1b[?1006h"


class _Clock:
    """Controllable time.monotonic stand-in."""

    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt
        return self.t


@contextlib.contextmanager
def _frozen(clock):
    with mock.patch.object(app_mod.time, "monotonic", clock):
        yield clock


class _ScriptedPump:
    """keyboard.pump_input stand-in: scripted batches, then idle forever."""

    def __init__(self, batches):
        self.batches = [list(b) for b in batches]
        self.calls = 0

    def __call__(self, fd=None, first_timeout=None):
        self.calls += 1
        return self.batches.pop(0) if self.batches else []


class Tipped(Widget):
    """Plain focusable widget that paints nothing and eats no keys."""

    kind = "tipped"

    def __init__(self, x, y, w=10, h=3, tooltip=None, name=None):
        super().__init__(x, y, w, h, tooltip=tooltip, name=name)

    def draw(self, scr, t, app, focused):
        pass


def _app(hover=True, **kw):
    a = App(cols=COLS, rows=ROWS, **kw)
    a.hover = hover
    a.repaint = lambda: None            # most tests never need real pixels
    return a


def _paint(app):
    """Run the real repaint with stdout swallowed; returns app.screen."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        App.repaint(app)
    return app.screen


def _row(scr, y, x0, x1):
    return "".join(scr.ch[scr._i(x, y)] for x in range(x0, x1))


# --------------------------------------------------------------------------- #
# 1. Configuration surface                                                     #
# --------------------------------------------------------------------------- #
class TestTooltipDefaults(unittest.TestCase):
    def test_class_attributes(self):
        self.assertIs(App.hover, False)          # A5 default, unchanged
        self.assertEqual(App.tooltip_delay, 0.5)
        self.assertEqual(App.tooltip_max_w, 40)
        self.assertEqual(App.tooltip_key, "F1")

    def test_instance_starts_with_no_tip(self):
        a = _app(hover=False)
        self.assertIsNone(a._tip)
        self.assertIsNone(a._mouse)

    def test_no_hover_means_no_motion_tracking_requested(self):
        # A5's contract, re-asserted here: tooltips must not have widened the
        # default terminal setup.
        self.assertEqual(keyboard._PosixRawMode(fd=0, hover=False).enter_sequence(),
                         NO_HOVER_ENTER)
        self.assertNotIn("?1003h", NO_HOVER_ENTER)
        self.assertIn("?1003h", keyboard._PosixRawMode(fd=0, hover=True).enter_sequence())


# --------------------------------------------------------------------------- #
# 2. The rest timer                                                            #
# --------------------------------------------------------------------------- #
class TestTooltipTimer(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock(100.0)
        self.app = _app()
        self.w = Tipped(5, 4, 10, 3, tooltip="hello")
        self.app.add(self.w)

    def test_no_tip_before_the_delay(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.49)
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)

    def test_tip_at_the_delay(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.5)
            self.app._tick_tooltip()
            self.assertEqual(self.app._tip, (["hello"], 6, 5))

    def test_tip_after_the_delay(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._tick_tooltip()
            self.assertEqual(self.app._tip, (["hello"], 6, 5))

    def test_tick_invalidates_so_the_tip_is_actually_painted(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._needs_paint = False
            self.app._tick_tooltip()
            self.assertTrue(self.app._needs_paint)

    def test_second_move_hides_and_restarts_the_timer(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._tick_tooltip()
            self.assertIsNotNone(self.app._tip)
            self.app._needs_paint = False
            self.app._dispatch(("MOUSE_MOVE", 7, 5, None))
            self.assertIsNone(self.app._tip)          # hidden
            self.assertTrue(self.app._needs_paint)    # and repainted
            self.clock.advance(0.49)                  # timer restarted from now
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)
            self.clock.advance(0.02)
            self.app._tick_tooltip()
            self.assertEqual(self.app._tip, (["hello"], 7, 5))

    def test_key_hides_the_tip(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._tick_tooltip()
            self.app._needs_paint = False
            self.app._dispatch("TAB")
            self.assertIsNone(self.app._tip)
            self.assertTrue(self.app._needs_paint)

    def test_tip_hidden_by_a_key_stays_hidden_until_the_pointer_moves(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._tick_tooltip()
            self.assertIsNotNone(self.app._tip)
            self.app._dispatch("TAB")
            self.clock.advance(1.0)
            self.app._tick_tooltip()                  # the old rest position is gone
            self.assertIsNone(self.app._tip)
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.5)
            self.app._tick_tooltip()                  # motion re-arms it
            self.assertEqual(self.app._tip, (["hello"], 6, 5))

    def test_click_and_wheel_hide_the_tip(self):
        for ev in (("MOUSE_DOWN", 6, 5, 0), ("MOUSE_WHEEL_DOWN", 6, 5, None)):
            with self.subTest(ev=ev[0]):
                self.app._tip = (["hello"], 6, 5)
                self.app._dispatch(ev)
                self.assertIsNone(self.app._tip)

    def test_no_tip_over_empty_desktop(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 60, 20, None))
            self.clock.advance(1.0)
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)

    def test_no_tip_for_a_widget_without_one(self):
        self.app.add(Tipped(30, 4, 10, 3))
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 32, 5, None))
            self.clock.advance(1.0)
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)

    def test_hidden_widget_never_tips(self):
        self.w.hidden = True
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(1.0)
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)

    def test_suppressed_while_an_overlay_or_drag_is_up(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(1.0)
            self.app.overlay = lambda scr: None
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)
            self.app.overlay = None
            self.app._drag = self.w
            self.app._tick_tooltip()
            self.assertIsNone(self.app._tip)
            self.app._drag = None
            self.app._tick_tooltip()
            self.assertIsNotNone(self.app._tip)

    def test_timer_runs_from_the_pump_tick(self):
        # The wiring the plan asks for: the check lives in the existing tick
        # path, and never delays it.
        pump = _ScriptedPump([[]])
        with _frozen(self.clock), \
                mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size",
                                  lambda d=None: os.terminal_size((COLS, ROWS))):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            self.clock.advance(0.7)
            self.app._pump()
            self.assertEqual(self.app._tip, (["hello"], 6, 5))
            self.assertEqual(pump.calls, 1)


# --------------------------------------------------------------------------- #
# 3. hover=False: nothing ever fires                                           #
# --------------------------------------------------------------------------- #
class TestHoverOff(unittest.TestCase):
    def test_tick_never_tips_without_hover(self):
        clock = _Clock(5.0)
        a = _app(hover=False)
        a.add(Tipped(5, 4, 10, 3, tooltip="hello"))
        with _frozen(clock):
            # Even if a MOUSE_MOVE somehow arrived (it cannot: ?1003h is off
            # and the Windows switch drops motion), the tick refuses to tip.
            a._dispatch(("MOUSE_MOVE", 6, 5, None))
            clock.advance(10.0)
            a._tick_tooltip()
            self.assertIsNone(a._tip)


# --------------------------------------------------------------------------- #
# 4. Resolving the tooltip value                                               #
# --------------------------------------------------------------------------- #
class TestTooltipResolution(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_str_wraps_to_tooltip_max_w(self):
        w = Tipped(1, 1, tooltip="word " * 20)
        lines = self.app._tooltip_lines(w)
        self.assertGreater(len(lines), 1)
        for ln in lines:
            self.assertLessEqual(display_width(ln), self.app.tooltip_max_w)

    def test_tooltip_max_w_is_honoured_per_app(self):
        w = Tipped(1, 1, tooltip="word " * 20)
        self.app.tooltip_max_w = 12
        for ln in self.app._tooltip_lines(w):
            self.assertLessEqual(display_width(ln), 12)

    def test_embedded_newlines_split(self):
        w = Tipped(1, 1, tooltip="one\ntwo")
        self.assertEqual(self.app._tooltip_lines(w), ["one", "two"])

    def test_list_is_kept_as_lines(self):
        w = Tipped(1, 1, tooltip=["alpha", "beta"])
        self.assertEqual(self.app._tooltip_lines(w), ["alpha", "beta"])

    def test_list_entries_are_capped_at_tooltip_max_w(self):
        self.app.tooltip_max_w = 6
        w = Tipped(1, 1, tooltip=["abcdefghij"])
        self.assertEqual(len(self.app._tooltip_lines(w)), 1)
        self.assertLessEqual(display_width(self.app._tooltip_lines(w)[0]), 6)

    def test_callable_receives_widget_and_app(self):
        seen = []

        def tip(widget, app):
            seen.append((widget, app))
            return "computed"

        w = Tipped(1, 1, tooltip=tip)
        self.assertEqual(self.app._tooltip_lines(w), ["computed"])
        self.assertEqual(seen, [(w, self.app)])

    def test_callable_result_is_used_by_the_hover_path(self):
        clock = _Clock(0.0)
        w = Tipped(5, 4, 10, 3, tooltip=lambda widget, app: ["a", "b"])
        self.app.add(w)
        with _frozen(clock):
            self.app._dispatch(("MOUSE_MOVE", 6, 5, None))
            clock.advance(0.7)
            self.app._tick_tooltip()
        self.assertEqual(self.app._tip, (["a", "b"], 6, 5))

    def test_empty_and_none_resolve_to_nothing(self):
        for value in (None, "", "   ", [], ["", "  "], lambda w, a: None):
            with self.subTest(value=value):
                self.assertEqual(self.app._tooltip_lines(Tipped(1, 1, tooltip=value)), [])

    def test_none_widget_resolves_to_nothing(self):
        self.assertEqual(self.app._tooltip_lines(None), [])


# --------------------------------------------------------------------------- #
# 5. Drawing: geometry and clamping                                            #
# --------------------------------------------------------------------------- #
class TestTooltipDraw(unittest.TestCase):
    def setUp(self):
        self.app = App(cols=COLS, rows=ROWS)
        self.app.hover = True
        self.app.dotted = False

    def test_box_is_below_right_of_the_anchor(self):
        self.app._tip = (["hello"], 6, 5)
        scr = _paint(self.app)
        # width = 5 + 2 padding + 2 border = 9; height = 1 + 2 border = 3;
        # top-left at (anchor + 1, anchor + 1) = (7, 6).
        self.assertEqual(scr.ch[scr._i(7, 6)], "┌")
        self.assertEqual(scr.ch[scr._i(15, 6)], "┐")
        self.assertEqual(scr.ch[scr._i(7, 8)], "└")
        self.assertEqual(scr.ch[scr._i(15, 8)], "┘")
        self.assertEqual(_row(scr, 7, 7, 16), "│ hello │")
        self.assertEqual(scr.bg[scr._i(9, 7)], "winBg2")

    def test_box_never_covers_the_anchor_cell(self):
        self.app._tip = (["hello"], 6, 5)
        scr = _paint(self.app)
        self.assertNotEqual(scr.ch[scr._i(6, 5)], "│")
        self.assertFalse(self.app._in_box(6, 5, 7, 6, 9, 3))

    def test_one_row_per_line(self):
        self.app._tip = (["a", "b", "c"], 2, 2)
        scr = _paint(self.app)
        self.assertEqual(_row(scr, 4, 5, 6), "a")
        self.assertEqual(_row(scr, 5, 5, 6), "b")
        self.assertEqual(_row(scr, 6, 5, 6), "c")
        self.assertEqual(scr.ch[scr._i(3, 7)], "└")

    def test_clamped_at_the_right_edge(self):
        self.app._tip = (["hello"], COLS - 1, 5)
        scr = _paint(self.app)
        # bw = 9, so the box slides back to x = COLS - 9 = 71.
        self.assertEqual(scr.ch[scr._i(71, 6)], "┌")
        self.assertEqual(scr.ch[scr._i(COLS - 1, 6)], "┐")
        self.assertEqual(_row(scr, 7, 71, COLS), "│ hello │")

    def test_clamped_at_the_bottom_edge(self):
        self.app._tip = (["hello"], 10, ROWS - 1)
        scr = _paint(self.app)
        # bh = 3, so the box slides up to y = ROWS - 3 = 21, still on screen.
        self.assertEqual(scr.ch[scr._i(11, 21)], "┌")
        self.assertEqual(scr.ch[scr._i(11, 23)], "└")
        self.assertEqual(_row(scr, 22, 11, 20), "│ hello │")

    def test_bottom_right_corner_shifts_above_the_anchor(self):
        self.app._tip = (["hello"], COLS - 1, ROWS - 1)
        scr = _paint(self.app)
        # Both clamps would drag the box over the pointer cell, so it moves
        # wholly above it: rows 20..22, columns 71..79.
        self.assertEqual(scr.ch[scr._i(71, 20)], "┌")
        self.assertEqual(scr.ch[scr._i(COLS - 1, 22)], "┘")
        self.assertNotEqual(scr.ch[scr._i(COLS - 1, ROWS - 1)], "┘")

    def test_oversized_tip_is_clipped_to_the_screen(self):
        small = App(cols=12, rows=5)
        small.dotted = False
        small._tip = (["x" * 40, "y" * 40, "z" * 40, "w" * 40], 1, 1)
        scr = _paint(small)          # must not raise, must stay in bounds
        self.assertEqual(len(scr.ch), 12 * 5)
        self.assertIn("…", "".join(scr.ch))

    def test_tip_draws_under_the_overlay(self):
        self.app._tip = (["hello"], 6, 5)
        self.app.overlay = lambda scr: scr.fill(0, 0, scr.cols, scr.rows, "#", "text", "winBg")
        scr = _paint(self.app)
        self.assertEqual(scr.ch[scr._i(7, 6)], "#")

    def test_no_tip_no_box(self):
        self.app._tip = None
        scr = _paint(self.app)
        self.assertNotIn("┌", "".join(scr.ch))


# --------------------------------------------------------------------------- #
# 6. The F1 keyboard fallback                                                  #
# --------------------------------------------------------------------------- #
class TestTooltipKey(unittest.TestCase):
    def _run_key(self, app, key="F1", batch=("x",)):
        """Dispatch ``key`` with a scripted pump so show_tooltip's one-shot
        modal loop is dismissed by ``batch``'s first event. Returns the list of
        ``_tip`` values seen by repaint while the popup was up."""
        seen = []
        app.repaint = lambda: seen.append(app._tip)
        pump = _ScriptedPump([list(batch)])
        with mock.patch.object(keyboard, "pump_input", pump), \
                mock.patch.object(termsize, "get_terminal_size",
                                  lambda d=None: os.terminal_size((COLS, ROWS))):
            app._dispatch(key)
        return seen

    def test_f1_shows_the_focused_widgets_tooltip(self):
        app = _app(hover=False)
        a = app.add(Tipped(5, 4, 10, 3, tooltip="focus tip"))
        app.add(Tipped(30, 4, 10, 3, tooltip="other"))
        seen = self._run_key(app)
        self.assertIn((["focus tip"], a.x, a.y), seen)

    def test_f1_works_with_no_mouse_position_at_all(self):
        app = _app(hover=False)
        app.add(Tipped(5, 4, 10, 3, tooltip="focus tip"))
        self.assertIsNone(app._mouse)
        self.assertTrue(any(s for s in self._run_key(app)))

    def test_f1_follows_focus_not_the_pointer(self):
        app = _app(hover=True)
        app.add(Tipped(5, 4, 10, 3, tooltip="first"))
        b = app.add(Tipped(30, 4, 10, 3, tooltip="second"))
        app.focus_idx = 1
        app._mouse = (6, 5, 0.0)          # pointer parked over the *first*
        seen = self._run_key(app)
        self.assertIn((["second"], b.x, b.y), seen)

    def test_tip_is_gone_after_the_dismissing_event(self):
        app = _app(hover=False)
        app.add(Tipped(5, 4, 10, 3, tooltip="focus tip"))
        self._run_key(app)
        self.assertIsNone(app._tip)

    def test_f1_with_no_tooltip_shows_the_key_legend_instead(self):
        # 2.2.0: F1 is App.show_help; with no tooltip and no help text the
        # generated key legend pops up (help_popup), dismissed by the next key.
        app = _app(hover=False)
        app.add(Tipped(5, 4, 10, 3))
        seen = self._run_key(app, batch=("x",))
        self.assertTrue(seen)                   # the popup repainted
        self.assertTrue(all(t is None for t in seen))   # no tooltip involved
        self.assertIsNone(app._tip)
        self.assertIsNone(app.overlay)          # popup gone after dismissal

    def test_show_tooltip_returns_whether_it_showed(self):
        app = _app(hover=False)
        app.add(Tipped(5, 4, 10, 3))
        self.assertFalse(app.show_tooltip())

    def test_a_widget_that_wants_f1_still_wins(self):
        class Greedy(Tipped):
            kind = "greedy"

            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.keys = []

            def on_key(self, key, app):
                self.keys.append(key)
                return True

        app = _app(hover=False)
        w = app.add(Greedy(5, 4, 10, 3, tooltip="never shown"))
        seen = self._run_key(app)
        self.assertEqual(w.keys, ["F1"])
        self.assertEqual(seen, [])

    def test_f1_is_not_bound_anywhere_else_in_conui(self):
        # Guards the choice of default: nothing in the runtime consumes F1
        # before the fallback gets it (F10 opens the menu, ALT_x runs
        # accelerators, CTRL_Q/CTRL_C quit).
        app = _app(hover=False)
        app.menubar = [("&File", [{"label": "&Open", "action": lambda a: None}])]
        opened = []
        app._run_menubar = lambda i: opened.append(i)
        app.add(Tipped(5, 4, 10, 3, tooltip="tip"))
        self._run_key(app)
        self.assertEqual(opened, [])

    def test_tooltip_key_is_configurable_and_disablable(self):
        app = _app(hover=False)
        app.tooltip_key = "F2"
        app.add(Tipped(5, 4, 10, 3, tooltip="tip"))
        self.assertEqual(self._run_key(app, key="F1"), [])
        self.assertTrue(self._run_key(app, key="F2"))

        off = _app(hover=False)
        off.tooltip_key = None
        off.add(Tipped(5, 4, 10, 3, tooltip="tip"))
        self.assertEqual(self._run_key(off, key="F1"), [])


# --------------------------------------------------------------------------- #
# 7. Passive status-bar hint (item 5, second half)                             #
# --------------------------------------------------------------------------- #
class TestStatusHintFallback(unittest.TestCase):
    def test_hints_entry_still_wins_over_the_tooltip(self):
        w = Tipped(1, 1, tooltip="instance tip")
        w.kind = "button"
        self.assertEqual(App._status_hint(w), (i18n.t(HINTS["button"]), "textDim"))

    def test_tooltip_first_line_is_the_status_hint_without_a_hints_entry(self):
        w = Tipped(1, 1, tooltip="line one\nline two")
        self.assertEqual(App._status_hint(w), ("line one", "textDim"))

    def test_list_tooltip_first_line(self):
        self.assertEqual(App._status_hint(Tipped(1, 1, tooltip=["a", "b"])),
                         ("a", "textDim"))

    def test_callable_tooltip_is_not_invoked_for_the_status_bar(self):
        calls = []
        w = Tipped(1, 1, tooltip=lambda widget, app: calls.append(1) or "x")
        self.assertEqual(App._status_hint(w), ("", "textDim"))
        self.assertEqual(calls, [])

    def test_explicit_status_hint_still_wins(self):
        w = Tipped(1, 1, tooltip="tip")
        w.status_hint = "boom"
        w.status_role = "danger"
        self.assertEqual(App._status_hint(w), ("boom", "danger"))

    def test_status_bar_shows_the_tooltip_line(self):
        app = App(cols=COLS, rows=ROWS)
        app.dotted = False
        app.add(Tipped(5, 4, 10, 3, tooltip="press me twice"))
        scr = _paint(app)
        self.assertIn("press me twice", _row(scr, ROWS - 1, 0, COLS))


# --------------------------------------------------------------------------- #
# 8. FieldRow error -> tooltip (item 6: C2 wiring, verified end to end)         #
# --------------------------------------------------------------------------- #
class TestFieldRowErrorTooltip(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock(0.0)
        self.app = _app()
        self.row = FieldRow(2, 3, "port", "Port", {"kind": "text"}, value="x")
        self.app.add(self.row)

    def _hover_tip(self):
        with _frozen(self.clock):
            self.app._dispatch(("MOUSE_MOVE", 4, 3, None))
            self.clock.advance(0.7)
            self.app._tick_tooltip()
        return self.app._tip

    def test_error_text_becomes_the_hovered_tooltip(self):
        self.assertIsNone(self._hover_tip())          # no error, no tooltip
        self.row.set_error("must be an integer")
        self.assertEqual(self._hover_tip(), (["must be an integer"], 4, 3))

    def test_clearing_the_error_restores_the_prior_tooltip(self):
        self.row.tooltip = "the management port"
        self.row.set_error("must be an integer")
        self.assertEqual(self._hover_tip(), (["must be an integer"], 4, 3))
        self.row.set_error("")
        self.assertEqual(self._hover_tip(), (["the management port"], 4, 3))

    def test_long_error_wraps_to_tooltip_max_w(self):
        self.row.set_error("port must be an integer between 1 and 65535, "
                           "and not already bound by another service")
        lines, _, _ = self._hover_tip()
        self.assertGreater(len(lines), 1)
        for ln in lines:
            self.assertLessEqual(display_width(ln), self.app.tooltip_max_w)


if __name__ == "__main__":
    unittest.main()
