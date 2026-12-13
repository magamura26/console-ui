"""
U8.2 (conmux plan): ``FilePanels`` (``console_ui/widgets_files.py``).

Two ``FileList`` panels with an info line under them, driven through a real
``App`` dispatch. Checked: the layout, every key of ``FILEPANELS_KEYS`` (the
data table the app can replace) by what it reaches and by its effect, that
every action is also a method reachable by name, hiding the panels (Ctrl+O)
and one side (Ctrl+F1 / Ctrl+F2), swapping them (Ctrl+U), the capture hook
that keeps Tab for the panels, the mouse in each panel, and the info line.
"""
import os
import sys
import time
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

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402
from console_ui.widgets_files import (FILELIST_KEYS, FILEPANELS_KEYS, ROLES,  # noqa: E402
                                      FileList, FilePanels)

from files_fakes import (MT, BigSource, ListSource, cell, draw, files,  # noqa: E402
                         key, row_text)

COLS, ROWS = 100, 30
PW, PH = 100, 28                        # panels; the info line is the last row (y 27)


def src(n=30):
    s = ListSource(files(n))
    s.sort("name", False, True)
    return s


def make(left=None, right=None, w=PW, h=PH, **kw):
    app = App(cols=max(COLS, w), rows=max(ROWS, h + 2))
    app.intro = None
    left = src(30) if left is None else left
    right = src(12) if right is None else right
    panels = FilePanels(0, 0, w, h, left=left, right=right, **kw)
    app.add(panels)
    other = app.add(TextInput(0, app.screen.rows - 2, w=10))
    app._focus_widget(panels)
    return app, panels, other


class Layout(unittest.TestCase):
    def test_two_panels_side_by_side_and_the_info_line(self):
        app, p, _o = make()
        scr = draw(app)
        self.assertEqual((p.left.x, p.left.w, p.right.x, p.right.w), (0, 50, 50, 50))
        self.assertEqual((p.left.h, p.right.h), (27, 27))
        self.assertEqual(cell(scr, 0, 0)[0], "╔")
        self.assertEqual(cell(scr, 49, 0)[0], "╗")
        self.assertEqual(cell(scr, 50, 0)[0], "╔")
        self.assertEqual(cell(scr, 99, 26)[0], "╝")
        self.assertEqual(cell(scr, 0, 0)[1], ROLES["frame_focus"])      # the left one is active
        self.assertEqual(cell(scr, 50, 0)[1], ROLES["frame"])
        self.assertIn("..", row_text(scr, 27))                             # the info line

    def test_an_odd_width_gives_the_extra_column_to_the_right_panel(self):
        app, p, _o = make(w=81)
        draw(app)
        self.assertEqual((p.left.w, p.right.x, p.right.w), (40, 40, 41))

    def test_a_resize_places_the_panels_again(self):
        app, p, _o = make()
        draw(app)
        p.w, p.h = 60, 15
        draw(app)
        self.assertEqual((p.left.w, p.right.x, p.right.w, p.left.h), (30, 30, 30, 14))
        p.x, p.y = 4, 3
        draw(app)
        self.assertEqual((p.left.x, p.left.y, p.right.x), (4, 3, 34))

    def test_without_an_info_line_the_panels_get_the_height(self):
        app, p, _o = make(info=False)
        draw(app)
        self.assertEqual(p.left.h, 28)

    def test_sources_are_wrapped_and_lists_taken_as_they_are(self):
        mine = FileList(0, 0, 10, 5, source=src(3), view="wide")
        app, p, _o = make(left=mine, right=src(5), view="brief")
        self.assertIs(p.left, mine)
        self.assertEqual(p.left.view, "wide")
        self.assertIsInstance(p.right, FileList)
        self.assertEqual(p.right.view, "brief")
        self.assertIs(p.active, p.left)
        self.assertIs(p.other, p.right)
        draw(app)

    def test_the_panels_are_what_the_widget_says_they_are(self):
        p = FilePanels(0, 0, 40, 10)
        self.assertEqual(p.kind, "filepanels")
        self.assertEqual(p.hint, "hint.filepanels")
        self.assertTrue(i18n.has("hint.filepanels", "en"))
        self.assertIsNone(p.left.source)
        text, _role = App._status_hint(p)
        self.assertEqual(text, i18n.t("hint.filepanels"))

    def test_the_panels_draw_in_their_rectangle_only(self):
        base = App(cols=COLS, rows=ROWS)
        base.intro = None
        ref = draw(base)
        blank = (list(ref.ch), list(ref.fg), list(ref.bg), list(ref.at))
        for w, h in ((24, 8), (31, 9), (50, 20), (3, 3), (0, 0), (1, 1), (7, 5)):
            app, p, _o = make(w=w, h=h)
            p.x, p.y = 5, 4
            scr = draw(app)
            for yy in range(ROWS - 2):
                for xx in range(COLS):
                    if 5 <= xx < 5 + w and 4 <= yy < 4 + h:
                        continue
                    i = yy * COLS + xx
                    self.assertEqual((scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]),
                                     (blank[0][i], blank[1][i], blank[2][i], blank[3][i]),
                                     (w, h, xx, yy))


class InfoLine(unittest.TestCase):
    def test_it_describes_the_row_under_the_active_cursor(self):
        app, p, _o = make()
        app.key_capture = p.capture
        draw(app)
        key(app, "DOWN", "DOWN", "DOWN", "DOWN")
        scr = draw(app)
        line = row_text(scr, 27)
        name, size = p.left.source.rows[4][0], p.left.source.rows[4][1]
        self.assertTrue(line.strip().startswith(name))
        self.assertIn(i18n.fmt_number(size), line)
        self.assertIn(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(MT)), line)
        self.assertIn("-rw-r--r--", line)
        key(app, "TAB", "DOWN")
        self.assertTrue(row_text(draw(app), 27).strip().startswith(p.right.source.rows[1][0]))

    def test_unknown_values_and_an_empty_panel(self):
        part = ListSource([("a", None, None, None, 0)])
        app, p, _o = make(left=part, right=ListSource([]))
        app.key_capture = p.capture
        draw(app)
        self.assertEqual(p.info_text(), "a")
        key(app, "TAB")
        self.assertEqual(p.info_text(), "")
        draw(app)

    def test_the_app_can_replace_it(self):
        app, p, _o = make()
        p.info_fn = lambda panels: "free: 12 GB, %d selected" % panels.active.selected_count()
        scr = draw(app)
        self.assertIn("free: 12 GB, 0 selected", row_text(scr, 27))


class Switching(unittest.TestCase):
    def test_tab_gives_the_keys_to_the_other_panel(self):
        app, p, _o = make()
        seen = []
        p.on_switch = lambda i, a: seen.append(i)
        draw(app)
        key(app, "DOWN", "DOWN")
        self.assertEqual((p.left.sel, p.right.sel), (2, 0))
        app.key_capture = p.capture
        key(app, "TAB")
        self.assertEqual((p.active_index, seen), (1, [1]))
        key(app, "DOWN")
        self.assertEqual((p.left.sel, p.right.sel), (2, 1))
        key(app, "BACKTAB")
        self.assertEqual((p.active_index, seen), (0, [1, 0]))
        scr = draw(app)
        self.assertEqual(cell(scr, 0, 0)[1], ROLES["frame_focus"])
        key(app, "TAB")
        scr = draw(app)
        self.assertEqual(cell(scr, 0, 0)[1], ROLES["frame"])
        self.assertEqual(cell(scr, 50, 0)[1], ROLES["frame_focus"])
        self.assertEqual(cell(scr, 1, 4)[1:3], ROLES["cursor_idle"])        # the idle cursor

    def test_the_other_panel_keeps_its_state_while_inactive(self):
        app, p, _o = make()
        app.key_capture = p.capture
        draw(app)
        key(app, "DOWN", "INSERT", "INSERT", "TAB", "END", "CTRL_F6", "TAB")
        self.assertEqual(p.left.selected_count(), 2)
        self.assertEqual(p.right.sort_key, "size")
        self.assertEqual(p.right.sel, 15)

    def test_without_the_capture_the_app_keeps_tab(self):
        app, p, other = make()
        draw(app)
        key(app, "TAB")                     # the app moves the focus: the panels never see it
        self.assertIs(app.focused(), other)
        self.assertEqual(p.active_index, 0)

    def test_the_capture_passes_everything_it_does_not_claim(self):
        app, p, other = make()
        app.key_capture = p.capture
        self.assertEqual(p.capture(app, "F10"), "F10")
        self.assertEqual(p.capture(app, "CTRL_Q"), "CTRL_Q")
        self.assertEqual(p.capture(app, "x"), "x")
        self.assertIsNone(p.capture(app, "TAB"))
        self.assertIsNone(p.capture(app, "ALT_f"))              # a quick search, not the app's hotkey
        self.assertEqual(p.active.search_text, "f")
        app._focus_widget(other)
        self.assertEqual(p.capture(app, "TAB"), "TAB")          # not focused: not ours
        app._focus_widget(p)
        key(app, "TAB")
        self.assertIs(app.focused(), p)


class Swapping(unittest.TestCase):
    def test_ctrl_u_swaps_the_panels_and_the_active_side_stays(self):
        a, b = src(30), src(12)
        app, p, _o = make(left=a, right=b)
        app.key_capture = p.capture
        draw(app)
        key(app, "DOWN", "DOWN", "INSERT")
        left_list, right_list = p.left, p.right
        key(app, "CTRL_U")
        self.assertIs(p.left, right_list)
        self.assertIs(p.right, left_list)
        self.assertIs(p.left.source, b)
        self.assertEqual(p.active_index, 0)
        self.assertIs(p.active, right_list)
        self.assertEqual((left_list.x, left_list.w, right_list.x), (50, 50, 0))
        self.assertEqual(left_list.selected_count(), 1)      # state travels with the list
        self.assertEqual(left_list.sel, 3)
        draw(app)
        key(app, "DOWN")
        self.assertEqual(right_list.sel, 1)
        key(app, "CTRL_U")
        self.assertIs(p.left, left_list)

    def test_visibility_travels_with_the_panel(self):
        app, p, _o = make()
        key(app, "CTRL_F1")
        lst = p.left
        self.assertFalse(p.left_on)
        key(app, "CTRL_U")
        self.assertTrue(p.left_on)
        self.assertFalse(p.right_on)
        self.assertIs(p.right, lst)


class Hiding(unittest.TestCase):
    def test_ctrl_o_hides_both_and_shows_them_again_as_they_were(self):
        app, p, _o = make()
        draw(app)
        key(app, "DOWN", "INSERT", "END")
        before = (p.left.sel, p.left.top, p.left.selected_names())
        shown = draw(app)
        self.assertIn("╔", row_text(shown, 0))
        key(app, "CTRL_O")
        self.assertFalse(p.visible)
        scr = draw(app)
        blank = App(cols=COLS, rows=ROWS)
        blank.intro = None
        ref = draw(blank)
        for y in range(PH):
            self.assertEqual(row_text(scr, y), row_text(ref, y), y)
        key(app, "CTRL_O")
        self.assertTrue(p.visible)
        draw(app)
        self.assertEqual((p.left.sel, p.left.top, p.left.selected_names()), before)

    def test_while_hidden_only_ctrl_o_is_taken(self):
        app, p, _o = make()
        app.key_capture = p.capture
        p.toggle_panels()
        for k in ("DOWN", "TAB", "ENTER", "INSERT", "CTRL_U", "CTRL_F1", "CTRL_F2", "ALT_a", "x"):
            self.assertFalse(p.on_key(k, app), k)
            self.assertFalse(p.claims(k), k)
        self.assertEqual((p.left.sel, p.active_index, p.left_on, p.right_on), (0, 0, True, True))
        self.assertTrue(p.claims("CTRL_O"))
        self.assertIsNone(p.capture(app, "CTRL_O"))
        self.assertTrue(p.visible)
        # a key that is not ours goes on to the app
        p.toggle_panels()
        self.assertEqual(p.capture(app, "DOWN"), "DOWN")
        key(app, "TAB")
        self.assertIs(app.focused(), _o)

    def test_the_mouse_does_nothing_while_hidden(self):
        app, p, _o = make()
        draw(app)
        p.toggle_panels()
        draw(app)
        key(app, ("MOUSE_DOWN", 60, 5, 0), ("MOUSE_UP", 60, 5, 0))
        self.assertEqual((p.active_index, p.right.sel), (0, 0))

    def test_ctrl_f1_and_f2_hide_one_side(self):
        app, p, _o = make()
        app.key_capture = p.capture
        seen = []
        p.on_switch = lambda i, a: seen.append(i)
        draw(app)
        key(app, "CTRL_F1")
        self.assertEqual((p.left_on, p.active_index, seen), (False, 1, [1]))
        scr = draw(app)
        self.assertNotEqual(cell(scr, 1, 0)[0], "═")
        self.assertEqual(cell(scr, 50, 0)[0], "╔")
        self.assertFalse(p.on_key("TAB", app))               # nowhere to go
        self.assertEqual(p.active_index, 1)
        key(app, "CTRL_F1")
        self.assertTrue(p.left_on)
        self.assertEqual(cell(draw(app), 0, 0)[0], "╔")
        key(app, "CTRL_F2")
        self.assertEqual((p.right_on, p.active_index), (False, 0))
        self.assertNotEqual(cell(draw(app), 50, 0)[0], "╔")
        key(app, "CTRL_F2")
        self.assertTrue(p.right_on)
        # hiding the one that is not active leaves the active one alone
        key(app, "TAB", "CTRL_F1")
        self.assertEqual(p.active_index, 1)
        self.assertEqual(seen[-1], 1)

    def test_both_sides_off_by_hand_hides_everything(self):
        app, p, _o = make()
        key(app, "CTRL_F1", "CTRL_F2")
        self.assertEqual((p.left_on, p.right_on), (False, False))
        scr = draw(app)
        self.assertNotIn("╔", row_text(scr, 0))
        self.assertFalse(p.focus_left())
        self.assertFalse(p.focus_right())

    def test_a_hidden_panel_is_not_hit(self):
        app, p, _o = make()
        key(app, "CTRL_F2")
        draw(app)
        key(app, ("MOUSE_DOWN", 70, 5, 0), ("MOUSE_UP", 70, 5, 0))
        self.assertEqual(p.active_index, 0)


class TheKeyTable(unittest.TestCase):
    def test_the_default_table(self):
        self.assertEqual(FILEPANELS_KEYS, {
            "TAB": "switch_panel", "BACKTAB": "switch_panel", "CTRL_U": "swap_panels",
            "CTRL_O": "toggle_panels", "CTRL_F1": "toggle_left", "CTRL_F2": "toggle_right"})

    def test_every_key_reaches_its_action(self):
        app, p, _o = make()
        draw(app)
        calls = []
        p.perform = lambda name, *args, **kw: calls.append((name,) + args)
        for k, act in sorted(FILEPANELS_KEYS.items()):
            del calls[:]
            self.assertTrue(p.on_key(k, app), k)
            self.assertEqual(calls, [(act,)], k)

    def test_every_action_name_is_a_method_and_performs(self):
        for k, act in FILEPANELS_KEYS.items():
            self.assertIn(act, FilePanels.ACTIONS, k)
        for name in FilePanels.ACTIONS:
            self.assertTrue(callable(getattr(FilePanels, name)), name)
        self.assertEqual(FilePanels.action_names(), FilePanels.ACTIONS + FileList.ACTIONS)
        app, p, _o = make()
        draw(app)
        p.perform("toggle_panels")
        self.assertFalse(p.visible)
        p.perform("toggle_panels")
        p.perform("switch_panel")
        self.assertEqual(p.active_index, 1)
        p.perform("focus_left")
        self.assertEqual(p.active_index, 0)
        p.perform("focus_right")
        self.assertEqual(p.active_index, 1)
        p.perform("swap_panels")
        p.perform("toggle_left")
        self.assertEqual((p.left_on, p.right_on), (False, True))
        p.perform("toggle_right")
        self.assertEqual((p.left_on, p.right_on), (False, False))

    def test_a_list_action_by_name_goes_to_the_active_panel(self):
        app, p, _o = make()
        draw(app)
        p.perform("down")
        p.perform("down")
        self.assertEqual((p.left.sel, p.right.sel), (2, 0))
        p.perform("switch_panel")
        p.perform("end")
        self.assertEqual(p.right.sel, p.right._n() - 1)
        p.perform("sort", "size")
        self.assertEqual(p.right.sort_key, "size")
        self.assertEqual(p.left.sort_key, "name")
        p.perform("set_view", "brief")
        self.assertEqual((p.left.view, p.right.view), ("full", "brief"))
        with self.assertRaises(KeyError):
            p.perform("nope")

    def test_keys_not_in_the_table_go_to_the_active_list(self):
        app, p, _o = make()
        app.key_capture = p.capture
        got = []
        p.left.on_activate = lambda name, row, a: got.append(("L", name))
        p.right.on_activate = lambda name, row, a: got.append(("R", name))
        draw(app)
        key(app, "DOWN", "ENTER", "TAB", "DOWN", "DOWN", "ENTER")
        self.assertEqual(got, [("L", p.left.source.rows[1][0]), ("R", p.right.source.rows[2][0])])
        key(app, "INSERT")
        self.assertEqual((p.left.selected_count(), p.right.selected_count()), (0, 1))
        self.assertFalse(p.on_key("F1", app))

    def test_the_table_is_data_the_app_replaces(self):
        app, p, _o = make(keymap={"CTRL_X": "swap_panels", "F9": ("focus_right",),
                                  "q": lambda w, a: seen.append(w)})
        seen = []
        draw(app)
        a = p.left
        key(app, "CTRL_X")
        self.assertIs(p.right, a)
        key(app, "F9")
        self.assertEqual(p.active_index, 1)
        key(app, "q")
        self.assertEqual(seen, [p])
        self.assertFalse(p.on_key("CTRL_U", app))              # no longer bound
        # TAB is no longer ours: it reaches the list, which does not take it
        self.assertFalse(p.on_key("TAB", app))
        self.assertEqual(FILEPANELS_KEYS["CTRL_U"], "swap_panels")
        q = FilePanels(0, 0, 40, 10)
        self.assertEqual(q.keymap, FILEPANELS_KEYS)
        self.assertIsNot(q.keymap, FILEPANELS_KEYS)
        p.keymap["F2"] = "toggle_panels"
        key(app, "F2")
        self.assertFalse(p.visible)

    def test_the_lists_keep_their_own_tables(self):
        app, p, _o = make()
        app.key_capture = p.capture
        p.left.keymap = {"j": "down"}
        p.right.keymap = dict(FILELIST_KEYS)
        draw(app)
        key(app, "j", "j", "TAB", "DOWN")
        self.assertEqual((p.left.sel, p.right.sel), (2, 1))

    def test_far_chords_do_not_clash_between_the_tables(self):
        self.assertFalse(set(FILEPANELS_KEYS) & set(FILELIST_KEYS))


class MouseTests(unittest.TestCase):
    def test_a_click_picks_the_panel_and_the_row(self):
        app, p, _o = make()
        got = []
        p.on_switch = lambda i, a: got.append(i)
        draw(app)
        key(app, ("MOUSE_DOWN", 60, 6, 0), ("MOUSE_UP", 60, 6, 0))
        self.assertEqual((p.active_index, p.right.sel, p.left.sel, got), (1, 4, 0, [1]))
        key(app, ("MOUSE_DOWN", 10, 8, 0), ("MOUSE_UP", 10, 8, 0))
        self.assertEqual((p.active_index, p.left.sel, p.right.sel, got), (0, 6, 4, [1, 0]))

    def test_a_double_click_opens_in_that_panel(self):
        app, p, _o = make()
        got = []
        p.right.on_activate = lambda name, row, a: got.append(name)
        draw(app)
        key(app, ("MOUSE_DOWN", 60, 6, 0), ("MOUSE_UP", 60, 6, 0),
            ("MOUSE_DOWN", 60, 6, 0), ("MOUSE_UP", 60, 6, 0))
        self.assertEqual(got, [p.right.source.rows[4][0]])

    def test_the_right_button_selects_and_drags_in_one_panel(self):
        app, p, _o = make()
        draw(app)
        key(app, ("MOUSE_DOWN", 60, 4, 2), ("MOUSE_DRAG", 60, 5, 2), ("MOUSE_DRAG", 60, 6, 2),
            ("MOUSE_DRAG", 5, 7, 2),            # the pointer left the panel: still that panel
            ("MOUSE_UP", 5, 7, 2))
        self.assertEqual(p.right.selected_count(), 3)
        self.assertEqual(p.left.selected_count(), 0)
        self.assertEqual(p.active_index, 1)

    def test_a_header_click_sorts_that_panel(self):
        app, p, _o = make()
        draw(app)
        key(app, ("MOUSE_DOWN", 60 + 10, 1, 0), ("MOUSE_UP", 60 + 10, 1, 0))
        self.assertEqual(p.right.source.key, "name")
        self.assertEqual(p.right.sort_key, "name")
        self.assertEqual(p.right.sort_desc, True)
        self.assertEqual(p.left.sort_desc, False)

    def test_the_wheel_moves_the_panel_under_the_pointer(self):
        app, p, _o = make()
        draw(app)
        key(app, ("MOUSE_WHEEL_DOWN", 70, 8, None))
        self.assertEqual((p.left.sel, p.right.sel), (0, 3))
        self.assertEqual(p.active_index, 0)
        key(app, ("MOUSE_WHEEL_DOWN", 10, 8, None))
        self.assertEqual((p.left.sel, p.right.sel), (3, 3))

    def test_the_info_line_and_the_frame_are_inert(self):
        app, p, _o = make()
        draw(app)
        key(app, ("MOUSE_DOWN", 10, 27, 0), ("MOUSE_UP", 10, 27, 0),
            ("MOUSE_DOWN", 60, 0, 0), ("MOUSE_UP", 60, 0, 0))
        self.assertEqual((p.left.sel, p.right.sel), (0, 0))

    def test_a_context_menu_comes_from_the_panel_under_the_pointer(self):
        app, p, _o = make()
        draw(app)
        p.right.right_click = "menu"
        p.right.context_items = [("Open", lambda a: None)]
        self.assertIsNone(p.context_menu(app, 10, 5))
        self.assertEqual(p.context_menu(app, 60, 5), p.right.context_items)
        self.assertEqual(p.active_index, 1)


class Cost(unittest.TestCase):
    def test_two_panels_over_a_million_rows_each_read_only_what_they_show(self):
        a, b = BigSource(), BigSource()
        app, p, _o = make(left=a, right=b, w=200, h=60)
        scr = draw(app)
        self.assertEqual(sorted(a.reads), list(range(54)))
        self.assertEqual(sorted(b.reads), list(range(54)))
        self.assertEqual(a.wants[-1], (0, 54))
        self.assertEqual(b.wants[-1], (0, 54))
        self.assertIn("item0000000", row_text(scr, 2))


class Loop(unittest.TestCase):
    def test_a_session_through_the_real_loop(self):
        app, p, _o = make()
        app.key_capture = p.capture
        frames = Harness(app, size=(COLS, ROWS)).run([
            ["DOWN", "INSERT", "TAB"], ["END", "CTRL_F6", "CTRL_U"], ["CTRL_O"], ["CTRL_O"]])
        self.assertEqual(p.right.selected_count(), 1)
        self.assertEqual(p.left.sort_key, "size")
        self.assertNotIn("╔", frames[2].row(0))
        self.assertIn("╔", frames[3].row(0))
        self.assertIn("Size▲", frames[3].row(1))


if __name__ == "__main__":
    unittest.main()
