"""
Headless tests for console_ui.widgets_input (Group E2 — the input family).

Same strategy as the other TUI tests: stub termios/tty before any console_ui
import, drive the widgets directly (draw / on_key / on_click / on_wheel)
against the FakeApp from test_conui_widgets, never call app.run() / RawMode.
Imports ONLY console_ui plus that shared fixture.
"""
import datetime
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import HINTS
from console_ui.screen import Screen
from console_ui.widgets import Widget
from console_ui.widgets_input import (CheckList, ComboBox, MaskedInput,
                                      NumberInput, PasswordInput, SpinBox,
                                      TextArea, TimePicker)

from test_conui_widgets import FakeApp, _row_text  # shared fixture


class PopupApp(FakeApp):
    """FakeApp with a scripted popup_list (the only App method ComboBox uses)."""

    def __init__(self, choice=0, **kw):
        super().__init__(**kw)
        self.choice = choice
        self.calls = []

    def popup_list(self, x, y, w, items, sel=0):
        self.calls.append((x, y, w, list(items), sel))
        return self.choice


def blank(cols=60, rows=20):
    return Screen(cols, rows)


# ---------------------------------------------------------------------------
class TestTextArea(unittest.TestCase):
    def test_wrap_splits_into_display_rows(self):
        ta = TextArea(1, 1, w=12, h=6, text="hello world foo")
        scr, app = blank(), FakeApp()
        ta.draw(scr, 0.0, app, False)
        # inner width 10: "hello" / "world foo"
        self.assertEqual(_row_text(scr, 2, 2, 5), "hello")
        self.assertEqual(_row_text(scr, 2, 3, 9), "world foo")
        self.assertEqual(len(ta._rows()), 2)

    def test_no_wrap_scrolls_horizontally(self):
        ta = TextArea(0, 0, w=10, h=5, text="abcdefghijklmno", wrap=False)
        scr, app = blank(), FakeApp()
        ta.draw(scr, 0.0, app, False)
        # one display row, clipped with an ellipsis, no second row
        self.assertEqual(len(ta._rows()), 1)
        self.assertEqual(_row_text(scr, 1, 1, 8), "abcdefg…")
        ta.on_key("END", app)
        ta.draw(scr, 0.0, app, False)
        self.assertEqual(ta.hscroll, 8)
        self.assertEqual(_row_text(scr, 1, 1, 7), "ijklmno")

    def test_typing_inserting_and_on_change(self):
        seen = []
        ta = TextArea(0, 0, w=20, h=5, on_change=lambda text, a: seen.append(text))
        app = FakeApp()
        for ch in "ab":
            self.assertTrue(ta.on_key(ch, app))
        self.assertEqual(ta.text, "ab")
        self.assertEqual((ta.row, ta.col), (0, 2))
        self.assertEqual(seen, ["a", "ab"])
        ta.on_key("LEFT", app)
        ta.on_key("X", app)
        self.assertEqual(ta.text, "aXb")
        self.assertEqual(ta.col, 2)

    def test_enter_splits_and_backspace_joins(self):
        ta = TextArea(0, 0, w=20, h=5, text="ab")
        app = FakeApp()
        ta.on_key("END", app)
        ta.on_key("ENTER", app)
        self.assertEqual(ta.lines, ["ab", ""])
        self.assertEqual((ta.row, ta.col), (1, 0))
        ta.on_key("BACKSPACE", app)
        self.assertEqual(ta.lines, ["ab"])
        self.assertEqual((ta.row, ta.col), (0, 2))

    def test_delete_and_home_end(self):
        ta = TextArea(0, 0, w=20, h=5, text="abc")
        app = FakeApp()
        ta.on_key("HOME", app)
        ta.on_key("DELETE", app)
        self.assertEqual(ta.text, "bc")
        ta.on_key("END", app)
        self.assertEqual(ta.col, 2)
        ta.on_key("BACKSPACE", app)
        self.assertEqual(ta.text, "b")

    def test_vertical_movement_keeps_goal_column(self):
        ta = TextArea(0, 0, w=20, h=6, text="abcdef\nxy\nlonger line")
        app = FakeApp()
        ta.on_key("END", app)          # row 0, col 6
        self.assertEqual(ta._goal, 6)
        ta.on_key("DOWN", app)         # row 1 only has 2 chars
        self.assertEqual((ta.row, ta.col), (1, 2))
        ta.on_key("DOWN", app)         # goal column restored on the longer row
        self.assertEqual((ta.row, ta.col), (2, 6))

    def test_pgdn_and_scroll_follow_caret(self):
        ta = TextArea(0, 0, w=20, h=5, text="\n".join("line%d" % i for i in range(20)))
        scr, app = blank(), FakeApp()
        self.assertEqual(ta._vis(), 3)
        ta.on_key("PGDN", app)
        self.assertEqual(ta.row, 3)
        ta.draw(scr, 0.0, app, True)
        self.assertEqual(ta.top, 1)

    def test_read_only_refuses_edits_but_navigates(self):
        ta = TextArea(0, 0, w=20, h=5, text="abc", read_only=True)
        app = FakeApp()
        self.assertFalse(ta.on_key("z", app))
        self.assertFalse(ta.on_key("BACKSPACE", app))
        self.assertEqual(ta.text, "abc")
        self.assertTrue(ta.on_key("END", app))
        self.assertEqual(ta.col, 3)

    def test_click_places_caret_and_wheel_scrolls(self):
        ta = TextArea(0, 0, w=20, h=5, text="abcdef\nghijkl\nmnopqr\nstuvwx")
        app = FakeApp()
        ta.on_click(app, 3, 2)         # display row 1, column 2
        self.assertEqual((ta.row, ta.col), (1, 2))
        ta.on_wheel(1, app)
        self.assertEqual(ta.top, 1)

    def test_caret_cell_drawn_when_focused(self):
        ta = TextArea(0, 0, w=12, h=4, text="hi")
        scr, app = blank(), FakeApp()
        ta.on_key("HOME", app)
        ta.draw(scr, 0.0, app, True)
        i = scr._i(1, 1)
        self.assertEqual(scr.ch[i], "h")
        self.assertEqual(scr.bg[i], "accent")


# ---------------------------------------------------------------------------
class TestMaskedInput(unittest.TestCase):
    def test_default_mask_shows_placeholders(self):
        mi = MaskedInput(2, 3)
        scr, app = blank(), FakeApp()
        self.assertEqual(mi.w, len("999.999.999.999") + 2)
        self.assertEqual(mi.value, "___.___.___.___")
        mi.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 3, 3, 15), "___.___.___.___")
        self.assertEqual(scr.ch[scr._i(2, 3)], "▏")
        self.assertEqual(scr.ch[scr._i(2 + mi.w - 1, 3)], "▕")

    def test_typing_skips_literals(self):
        seen = []
        mi = MaskedInput(0, 0, on_change=lambda v, a: seen.append(v))
        app = FakeApp()
        for ch in "192":
            self.assertTrue(mi.on_key(ch, app))
        self.assertEqual(mi.value, "192.___.___.___")
        self.assertEqual(mi.caret, 4)          # literal '.' at index 3 skipped
        self.assertEqual(seen[-1], "192.___.___.___")
        mi.on_key("1", app)
        self.assertEqual(mi.caret, 5)

    def test_caret_never_lands_on_a_literal(self):
        mi = MaskedInput(0, 0, mask="99:AA")
        app = FakeApp()
        self.assertEqual(mi.caret, 0)
        mi.on_key("RIGHT", app)
        self.assertEqual(mi.caret, 1)
        mi.on_key("RIGHT", app)
        self.assertEqual(mi.caret, 3)          # ':' at index 2 jumped
        mi.on_key("LEFT", app)
        self.assertEqual(mi.caret, 1)
        mi.on_key("END", app)
        self.assertEqual(mi.caret, 4)
        mi.on_key("HOME", app)
        self.assertEqual(mi.caret, 0)

    def test_class_validation(self):
        mi = MaskedInput(0, 0, mask="9A X")
        app = FakeApp()
        mi.on_key("a", app)                    # not a digit
        self.assertEqual(mi.value, "__ _")
        mi.on_key("7", app)
        mi.on_key("5", app)                    # not a letter
        self.assertEqual(mi.value, "7_ _")
        mi.on_key("q", app)
        self.assertEqual(mi.value, "7q _")
        mi.on_key("!", app)                    # X takes anything
        self.assertEqual(mi.value, "7q !")
        self.assertTrue(mi.is_complete())
        self.assertEqual(mi.raw, "7q!")

    def test_backspace_and_delete(self):
        mi = MaskedInput(0, 0, mask="999", value="123")
        app = FakeApp()
        mi.on_key("END", app)
        mi.on_key("BACKSPACE", app)
        self.assertEqual(mi.value, "12_")
        mi.on_key("BACKSPACE", app)            # slot already blank -> clear left
        self.assertEqual(mi.value, "1__")
        self.assertEqual(mi.caret, 1)
        mi.on_key("HOME", app)
        mi.on_key("DELETE", app)
        self.assertEqual(mi.value, "___")
        self.assertFalse(mi.is_complete())

    def test_set_value_accepts_both_forms(self):
        a = MaskedInput(0, 0, value="192.168.0.1")
        b = MaskedInput(0, 0, value="19216801")
        self.assertEqual(a.value, "192.168.0__.1__")
        self.assertEqual(b.value, "192.168.01_.___")

    def test_click_snaps_to_editable_slot(self):
        mi = MaskedInput(0, 0)
        app = FakeApp()
        mi.on_click(app, 4, 0)                 # local x 4 -> mask index 3 = '.'
        self.assertEqual(mi.caret, 4)
        mi.on_click(app, 7, 0)
        self.assertEqual(mi.caret, 6)


# ---------------------------------------------------------------------------
class TestSpinBox(unittest.TestCase):
    def test_alias_and_draw(self):
        self.assertIs(NumberInput, SpinBox)
        sb = SpinBox(2, 3, w=12, value=7, fmt="{}%")
        scr, app = blank(), FakeApp()
        sb.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 3, 3, 2), "7%")
        self.assertEqual(scr.ch[scr._i(2 + 12 - 3, 3)], "▴")
        self.assertEqual(scr.ch[scr._i(2 + 12 - 2, 3)], "▾")
        self.assertEqual(scr.ch[scr._i(2 + 12 - 1, 3)], "▕")

    def test_arrow_keys_step_and_clamp(self):
        seen = []
        sb = SpinBox(0, 0, value=5, lo=0, hi=10, step=3,
                     on_change=lambda v, a: seen.append(v))
        app = FakeApp()
        sb.on_key("UP", app)
        self.assertEqual(sb.value, 8)
        sb.on_key("UP", app)
        self.assertEqual(sb.value, 10)         # clamped at hi
        sb.on_key("UP", app)
        self.assertEqual(sb.value, 10)
        self.assertEqual(seen, [8, 10])        # no callback when nothing changes
        for _ in range(5):
            sb.on_key("DOWN", app)
        self.assertEqual(sb.value, 0)          # clamped at lo

    def test_page_home_end(self):
        sb = SpinBox(0, 0, value=0, lo=-50, hi=50, step=2)
        app = FakeApp()
        sb.on_key("PGUP", app)
        self.assertEqual(sb.value, 20)
        sb.on_key("PGDN", app)
        self.assertEqual(sb.value, 0)
        sb.on_key("END", app)
        self.assertEqual(sb.value, 50)
        sb.on_key("HOME", app)
        self.assertEqual(sb.value, -50)

    def test_typed_digits(self):
        seen = []
        sb = SpinBox(0, 0, value=0, lo=0, hi=999,
                     on_change=lambda v, a: seen.append(v))
        app = FakeApp()
        for ch in "42":
            self.assertTrue(sb.on_key(ch, app))
        self.assertEqual(sb.value, 42)
        self.assertEqual(seen, [4, 42])
        sb.on_key("BACKSPACE", app)
        self.assertEqual(sb.value, 4)
        sb.on_key("ENTER", app)
        self.assertIsNone(sb._text)

    def test_typing_display_then_commit(self):
        sb = SpinBox(0, 0, w=14, value=1, fmt="{} ms")
        scr, app = blank(), FakeApp()
        sb.on_key("9", app)
        sb.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 2), "9 ")
        sb.on_key("ENTER", app)
        sb.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 4), "9 ms")

    def test_click_on_arrow_cells(self):
        sb = SpinBox(0, 0, w=12, value=4, step=2)
        app = FakeApp()
        sb.on_click(app, 12 - 3, 0)
        self.assertEqual(sb.value, 6)
        sb.on_click(app, 12 - 2, 0)
        self.assertEqual(sb.value, 4)
        sb.on_click(app, 2, 0)                 # value area: no change
        self.assertEqual(sb.value, 4)

    def test_wheel(self):
        sb = SpinBox(0, 0, value=0, step=5)
        app = FakeApp()
        self.assertTrue(sb.on_wheel(-1, app))  # wheel up increments
        self.assertEqual(sb.value, 5)
        sb.on_wheel(1, app)
        self.assertEqual(sb.value, 0)

    def test_float_when_a_dot_is_typed(self):
        sb = SpinBox(0, 0, value=0)
        app = FakeApp()
        for ch in "1.5":
            sb.on_key(ch, app)
        self.assertEqual(sb.value, 1.5)


# ---------------------------------------------------------------------------
class TestCheckList(unittest.TestCase):
    ITEMS = ["alpha", "beta", "gamma"]

    def test_rows_render_markers(self):
        cl = CheckList(0, 0, self.ITEMS, checked={1})
        scr, app = blank(), FakeApp()
        cl.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 1, 9), "[ ] alpha")
        self.assertEqual(_row_text(scr, 1, 2, 8), "[✗] beta")
        self.assertEqual(_row_text(scr, 1, 3, 9), "[ ] gamma")

    def test_default_checked_is_not_shared(self):
        a = CheckList(0, 0, self.ITEMS)
        b = CheckList(0, 0, self.ITEMS)
        a.toggle(0)
        self.assertEqual(a.checked, {0})
        self.assertEqual(b.checked, set())
        src = {2}
        c = CheckList(0, 0, self.ITEMS, checked=src)
        c.toggle(0)
        self.assertEqual(src, {2})             # caller's set untouched

    def test_space_toggles_focused_row(self):
        seen = []
        cl = CheckList(0, 0, self.ITEMS, on_change=lambda s, a: seen.append(set(s)))
        app = FakeApp()
        self.assertTrue(cl.on_key("DOWN", app))
        self.assertEqual(cl.sel, 1)
        self.assertTrue(cl.on_key(" ", app))
        self.assertEqual(cl.checked, {1})
        self.assertEqual(seen[-1], {1})
        cl.on_key(" ", app)
        self.assertEqual(cl.checked, set())

    def test_toggle_all_and_none(self):
        seen = []
        cl = CheckList(0, 0, self.ITEMS, on_change=lambda s, a: seen.append(set(s)))
        app = FakeApp()
        cl.on_key("a", app)
        self.assertEqual(cl.checked, {0, 1, 2})
        self.assertEqual(cl.values(), self.ITEMS)
        cl.on_key("n", app)
        self.assertEqual(cl.checked, set())
        self.assertEqual(seen, [{0, 1, 2}, set()])

    def test_click_toggles_only_on_the_marker(self):
        cl = CheckList(0, 0, self.ITEMS)
        app = FakeApp()
        cl.on_click(app, 2, 2)                 # marker cell of row 1
        self.assertEqual(cl.sel, 1)
        self.assertEqual(cl.checked, {1})
        cl.on_click(app, 7, 3)                 # label cell of row 2
        self.assertEqual(cl.sel, 2)
        self.assertEqual(cl.checked, {1})
        cl.on_drag(app, 2, 1)                  # drag never toggles
        self.assertEqual(cl.sel, 0)
        self.assertEqual(cl.checked, {1})

    def test_scrolls_when_more_items_than_rows(self):
        items = ["item%02d" % i for i in range(20)]
        cl = CheckList(0, 0, items, h=5)
        scr, app = blank(), FakeApp()
        self.assertEqual(cl._vis(), 3)
        cl.on_key("END", app)
        cl.draw(scr, 0.0, app, True)
        self.assertEqual(cl.sel, 19)
        self.assertEqual(cl.top, 17)
        self.assertEqual(_row_text(scr, 5, 3, 6), "item19")

    def test_long_label_is_ellipsised(self):
        cl = CheckList(0, 0, ["a very long label indeed"], w=14, h=3)
        scr, app = blank(), FakeApp()
        cl.draw(scr, 0.0, app, False)
        # inner 11 cells, 4 spent on "[ ] " -> 7 for the label incl. the mark
        self.assertEqual(_row_text(scr, 5, 1, 7), "a very…")

    def test_wheel_moves_cursor(self):
        cl = CheckList(0, 0, self.ITEMS)
        app = FakeApp()
        cl.on_wheel(1, app)
        self.assertEqual(cl.sel, 1)
        cl.on_wheel(-1, app)
        self.assertEqual(cl.sel, 0)


# ---------------------------------------------------------------------------
class TestTimePicker(unittest.TestCase):
    def test_defaults_to_midnight(self):
        tp = TimePicker(1, 1)
        self.assertEqual(tp.value, datetime.time(0, 0))
        self.assertEqual(tp.text, "00:00")
        self.assertEqual(tp.w, 7)
        scr, app = blank(), FakeApp()
        tp.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 2, 1, 5), "00:00")

    def test_seconds_variant(self):
        tp = TimePicker(0, 0, value=datetime.time(12, 34, 56), seconds=True)
        self.assertEqual(tp.text, "12:34:56")
        self.assertEqual(tp.w, 10)
        scr, app = blank(), FakeApp()
        tp.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 8), "12:34:56")

    def test_segment_navigation(self):
        tp = TimePicker(0, 0, seconds=True)
        app = FakeApp()
        self.assertEqual(tp.seg, 0)
        tp.on_key("RIGHT", app)
        tp.on_key("RIGHT", app)
        self.assertEqual(tp.seg, 2)
        tp.on_key("RIGHT", app)
        self.assertEqual(tp.seg, 2)            # clamped, not wrapped
        tp.on_key("HOME", app)
        self.assertEqual(tp.seg, 0)
        tp.on_key("END", app)
        self.assertEqual(tp.seg, 2)
        tp.on_key("LEFT", app)
        self.assertEqual(tp.seg, 1)

    def test_hour_wraparound(self):
        tp = TimePicker(0, 0, value=datetime.time(23, 0))
        app = FakeApp()
        tp.on_key("UP", app)
        self.assertEqual(tp.text, "00:00")
        tp.on_key("DOWN", app)
        self.assertEqual(tp.text, "23:00")

    def test_minute_and_second_wraparound(self):
        tp = TimePicker(0, 0, value=datetime.time(1, 59, 59), seconds=True)
        app = FakeApp()
        tp.on_key("RIGHT", app)
        tp.on_key("UP", app)
        self.assertEqual(tp.text, "01:00:59")  # minutes wrap, hours untouched
        tp.on_key("RIGHT", app)
        tp.on_key("UP", app)
        self.assertEqual(tp.text, "01:00:00")
        tp.on_key("DOWN", app)
        self.assertEqual(tp.text, "01:00:59")

    def test_wheel_and_click(self):
        tp = TimePicker(0, 0, value=datetime.time(5, 30), seconds=True)
        app = FakeApp()
        self.assertTrue(tp.on_wheel(-1, app))  # wheel up increments
        self.assertEqual(tp.text, "06:30:00")
        tp.on_click(app, 5, 0)                 # local x 5 -> minutes
        self.assertEqual(tp.seg, 1)
        tp.on_wheel(1, app)
        self.assertEqual(tp.text, "06:29:00")
        tp.on_click(app, 8, 0)
        self.assertEqual(tp.seg, 2)

    def test_focused_segment_uses_selection_roles(self):
        tp = TimePicker(0, 0)
        scr, app = blank(), FakeApp()
        tp.draw(scr, 0.0, app, True)
        self.assertEqual(scr.bg[scr._i(1, 0)], "selBg")
        self.assertEqual(scr.bg[scr._i(2, 0)], "selBg")
        self.assertEqual(scr.bg[scr._i(4, 0)], "inputBg")


# ---------------------------------------------------------------------------
class TestPasswordInput(unittest.TestCase):
    def test_masked_by_default(self):
        pw = PasswordInput(0, 0, w=12, value="secret")
        scr, app = blank(), FakeApp()
        self.assertTrue(pw.masked)
        self.assertFalse(pw.revealed)
        pw.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 6), "•" * 6)

    def test_ctrl_r_reveals_and_hides(self):
        pw = PasswordInput(0, 0, w=12, value="secret")
        scr, app = blank(), FakeApp()
        self.assertTrue(pw.on_key("CTRL_R", app))
        self.assertTrue(pw.revealed)
        pw.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 6), "secret")
        pw.on_key("CTRL_R", app)
        self.assertFalse(pw.revealed)
        pw.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 1, 0, 6), "•" * 6)

    def test_editing_fires_on_change(self):
        seen = []
        pw = PasswordInput(0, 0, on_change=lambda v, a: seen.append(v))
        app = FakeApp()
        pw.on_key("h", app)
        pw.on_key("i", app)
        self.assertEqual(pw.value, "hi")
        self.assertEqual(seen, ["h", "hi"])
        pw.on_key("LEFT", app)                 # caret move: no callback
        self.assertEqual(seen, ["h", "hi"])
        pw.on_key("BACKSPACE", app)
        self.assertEqual(pw.value, "i")
        self.assertEqual(seen[-1], "i")

    def test_reveal_helper(self):
        pw = PasswordInput(0, 0, value="x")
        pw.reveal(True)
        self.assertFalse(pw.masked)
        pw.reveal(False)
        self.assertTrue(pw.masked)


# ---------------------------------------------------------------------------
class TestComboBox(unittest.TestCase):
    OPTS = ["Search Head", "Indexer", "Heavy Forwarder", "Universal Forwarder"]

    def test_draw_shows_arrow_and_value(self):
        cb = ComboBox(2, 2, w=14, options=self.OPTS, value="Indexer")
        scr, app = blank(), PopupApp()
        cb.draw(scr, 0.0, app, False)
        self.assertEqual(_row_text(scr, 3, 2, 7), "Indexer")
        self.assertEqual(scr.ch[scr._i(2 + 14 - 2, 2)], "▾")
        self.assertEqual(scr.ch[scr._i(2 + 14 - 1, 2)], "▕")

    def test_filtering_is_case_insensitive_substring(self):
        cb = ComboBox(0, 0, options=self.OPTS)
        self.assertEqual(cb.matches(), self.OPTS)
        cb.value = "forward"
        self.assertEqual(cb.matches(), ["Heavy Forwarder", "Universal Forwarder"])
        cb.value = "HEAVY"
        self.assertEqual(cb.matches(), ["Heavy Forwarder"])
        cb.value = "zzz"
        self.assertEqual(cb.matches(), [])

    def test_typing_filters_and_fires_on_change(self):
        seen = []
        cb = ComboBox(0, 0, options=self.OPTS,
                      on_change=lambda v, a: seen.append(v))
        app = PopupApp()
        for ch in "Ind":
            self.assertTrue(cb.on_key(ch, app))
        self.assertEqual(cb.value, "Ind")
        self.assertEqual(seen, ["I", "In", "Ind"])
        self.assertEqual(cb.matches(), ["Indexer"])
        self.assertEqual(app.calls, [])        # typing never opens the modal

    def test_down_opens_popup_with_filtered_items(self):
        seen = []
        cb = ComboBox(3, 4, w=20, options=self.OPTS, value="forward",
                      on_change=lambda v, a: seen.append(v))
        app = PopupApp(choice=1)
        self.assertTrue(cb.on_key("DOWN", app))
        self.assertEqual(len(app.calls), 1)
        x, y, w, items, sel = app.calls[0]
        self.assertEqual((x, y, w, sel), (3, 5, 20, 0))
        self.assertEqual(items, ["Heavy Forwarder", "Universal Forwarder"])
        self.assertEqual(cb.value, "Universal Forwarder")
        self.assertEqual(cb.caret, len("Universal Forwarder"))
        self.assertEqual(seen, ["Universal Forwarder"])

    def test_cancelled_popup_leaves_value(self):
        cb = ComboBox(0, 0, options=self.OPTS, value="Indexer")
        app = PopupApp(choice=None)
        cb.on_key("ENTER", app)
        self.assertEqual(cb.value, "Indexer")

    def test_click_opens_popup(self):
        cb = ComboBox(0, 0, options=self.OPTS)
        app = PopupApp(choice=0)
        cb.on_click(app, 3, 0)
        self.assertEqual(len(app.calls), 1)
        self.assertEqual(cb.value, "Search Head")

    def test_no_matches_does_not_open(self):
        cb = ComboBox(0, 0, options=self.OPTS, value="zzz")
        app = PopupApp(choice=0)
        cb.on_key("DOWN", app)
        self.assertEqual(app.calls, [])
        self.assertEqual(cb.value, "zzz")

    def test_no_popup_list_is_tolerated(self):
        cb = ComboBox(0, 0, options=self.OPTS)
        cb.on_key("ENTER", FakeApp())          # plain FakeApp has no popup_list
        self.assertEqual(cb.value, "")


# ---------------------------------------------------------------------------
class TestFamilyProtocol(unittest.TestCase):
    CLASSES = (TextArea, MaskedInput, SpinBox, CheckList, TimePicker,
               PasswordInput, ComboBox)

    def test_every_kind_has_a_hint(self):
        for cls in self.CLASSES:
            with self.subTest(cls=cls.__name__):
                self.assertNotEqual(cls.kind, Widget.kind)
                self.assertTrue(cls.hint)
                self.assertTrue(cls.hint.startswith("hint."))

    def test_kinds_are_unique(self):
        kinds = [c.kind for c in self.CLASSES]
        self.assertEqual(len(kinds), len(set(kinds)))

    def test_props_extend_the_base_tuple(self):
        for cls in self.CLASSES:
            with self.subTest(cls=cls.__name__):
                self.assertTrue(cls.PROPS[:len(Widget.PROPS)] == Widget.PROPS)
                self.assertGreater(len(cls.PROPS), len(Widget.PROPS))
                for p in cls.PROPS:
                    self.assertEqual(len(p), 4)
                    self.assertIsInstance(p[0], str)
                    self.assertIsInstance(p[1], str)
                    self.assertIsInstance(p[3], str)

    def test_widgets_are_widgets(self):
        for cls in self.CLASSES:
            with self.subTest(cls=cls.__name__):
                self.assertTrue(issubclass(cls, Widget))

    def test_each_widget_draws_without_a_real_app(self):
        scr, app = blank(), FakeApp()
        for w in (TextArea(0, 0, w=12, h=4, text="hi"),
                  MaskedInput(0, 5),
                  SpinBox(0, 7),
                  CheckList(0, 9, ["a", "b"]),
                  TimePicker(0, 13),
                  PasswordInput(0, 14),
                  ComboBox(0, 15, options=["x"])):
            with self.subTest(kind=w.kind):
                w.draw(scr, 0.0, app, True)
                w.draw(scr, 0.0, app, False)


if __name__ == "__main__":
    unittest.main()


class TestCheckListShrinkingModel(unittest.TestCase):
    def test_selection_and_scroll_clamp_when_items_shrink(self):
        from console_ui.themes import THEMES
        cl = CheckList(0, 0, ["item %d" % i for i in range(30)], w=20, h=8)
        app = FakeApp()
        for _ in range(25):
            cl.on_key("DOWN", app)
        cl.draw(Screen(40, 20), THEMES["syard"], app, True)
        self.assertEqual((cl.sel, cl.top), (25, 20))
        del cl.items[3:]
        scr = Screen(40, 20)
        cl.draw(scr, THEMES["syard"], app, True)
        self.assertEqual((cl.sel, cl.top), (2, 0))
        self.assertEqual("".join(scr.ch[scr._i(5 + k, 1)] for k in range(6)), "item 0")
        cl.on_key(" ", app)
        self.assertEqual(cl.checked, {2})
        cl.items = []
        cl.draw(Screen(40, 20), THEMES["syard"], app, True)
        self.assertEqual((cl.sel, cl.top), (0, 0))
        cl.on_key(" ", app)                     # nothing to toggle, no raise
