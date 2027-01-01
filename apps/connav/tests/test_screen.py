"""The commander screen: every key of the panels, the menus, the key bar, the
state, and what is looked up and what is not. A real ``ConnavApp`` over a
real folder, without a terminal (``screen_support``)."""
import io
import json
import os
import shutil
import sys
import threading
import unittest
from unittest import mock

import connav_support as support
from connav_support import WINDOWS, core
from screen_support import Counting, Screen, ScreenCase

from console_ui.widgets_files import PENDING

from apps.connav import text
from apps.connav.app import ConnavApp
from apps.connav.core import engine, places, state
from apps.connav.features import select
from apps.connav.ui import masks
from apps.connav.ui.keybar import LAYERS
from apps.connav.ui.pane import SORTS, VIEWS, Held, Tab
from apps.connav.ui.screen import CommanderPanels


class Panels(ScreenCase):
    """The keys of the panels, at 80 x 24; ``PanelsLarge`` runs the same at
    160 x 50."""

    def test_the_first_frame_has_both_folders_the_menu_and_the_key_bar(self):
        s = self.screen()
        frame = s.frames[-1]
        self.assertEqual((frame.cols, frame.rows), self.SIZE)
        for word in ("Left", "Files", "Commands", "Options", "Right", "Window"):
            self.assertIn(word, frame.row(0))
        self.assertIn("Help", frame.row(frame.rows - 1))
        self.assertIn("Quit", frame.row(frame.rows - 1))
        self.assertIsNotNone(frame.find("three.py"))
        self.assertIsNotNone(frame.find("other.txt"))
        self.assertEqual(s.names(s.left), ["..", "sub", "one.txt", "three.py", "two.txt"])
        self.assertEqual(s.names(s.right), ["..", "other.txt"])
        self.assertIs(s.pane, s.left)

    def test_enter_and_the_ways_up(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        s.play("DOWN", "ENTER")
        self.assertEqual(s.pane.location, self.loc("a", "sub", "deep"))
        # up: the cursor is on the folder that was left
        s.play("CTRL_PGUP")
        self.assertEqual((s.pane.location, s.cursor()), (self.loc("a", "sub"), "deep"))
        # ".." does the same
        s.play("HOME", "ENTER")
        self.assertEqual((s.pane.location, s.cursor()), (self.loc("a"), "sub"))
        s.play("CTRL_PGDN")
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        s.play("CTRL_BACKSLASH")
        self.assertEqual(s.pane.location, core.loc_root(self.loc("a")))
        # at the root there is nothing above
        s.play("CTRL_PGUP")
        self.assertEqual(s.pane.location, core.loc_root(self.loc("a")))
        self.assertEqual(s.right.location, self.loc("b"))

    def test_enter_on_a_file_asks_the_openers(self):
        s = self.screen()
        got = []
        s.app.openers.append(lambda app, pane, at, row: got.append((at, row[0])) or True)
        s.play(s.to("one.txt"), "ENTER")
        self.assertEqual(got, [(self.loc("a", "one.txt"), "one.txt")])
        del s.app.openers[:]
        frame = s.play("ENTER")
        self.assertIsNotNone(frame.find("Nothing here opens"))

    def test_back_and_forward(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER", "ALT_LEFT")
        self.assertEqual((s.pane.location, s.cursor()), (self.loc("a", "sub"), "deep"))
        s.play("ALT_LEFT")
        self.assertEqual((s.pane.location, s.cursor()), (self.loc("a"), "sub"))
        s.play("ALT_LEFT")                      # nothing before that
        self.assertEqual(s.pane.location, self.loc("a"))
        s.play("ALT_RIGHT", "ALT_RIGHT")
        self.assertEqual(s.pane.location, self.loc("a", "sub", "deep"))
        # a new way forgets the old one forward
        s.play("ALT_LEFT", "CTRL_PGUP", "ALT_RIGHT")
        self.assertEqual(s.pane.location, self.loc("a"))

    def test_read_again_and_a_change_on_disk(self):
        s = self.screen()
        self.file(os.path.join("a", "new.txt"), 1)
        s.play("CTRL_R")
        self.assertIn("new.txt", s.names())
        # without a key: the engine looks at the folder by itself
        self.file(os.path.join("a", "later.txt"), 1)
        s.until(lambda: "later.txt" in s.names())
        self.assertIsNotNone(s.frames[-1].find("later.txt"))

    def test_a_folder_that_goes_away_is_left_for_the_one_above(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER")
        shutil.rmtree(self.path("a", "sub"))
        s.play("CTRL_R")
        self.assertEqual(s.pane.location, self.loc("a"))

    def test_tab_swap_and_hidden_panels(self):
        s = self.screen()
        s.play("TAB")
        self.assertIs(s.pane, s.right)
        s.play("BACKTAB")
        self.assertIs(s.pane, s.left)
        left, right = s.left, s.right
        s.play("CTRL_U")
        self.assertEqual((s.left, s.right), (right, left))
        self.assertIs(s.pane, right)            # the active side stays
        s.play("CTRL_U", "CTRL_F2")
        frame = s.frames[-1]
        self.assertIsNone(frame.find("other.txt"))
        self.assertIsNotNone(frame.find("three.py"))
        s.play("TAB")
        self.assertIs(s.pane, s.left)           # a hidden panel gets no keys
        frame = s.play("CTRL_F1")
        self.assertIsNone(frame.find("three.py"))
        self.assertIsNone(s.pane)
        s.play("INSERT", "ENTER", "F9", "ESCAPE", "CTRL_F1", "CTRL_F2")
        self.assertIsNotNone(s.frames[-1].find("other.txt"))
        self.assertIsNotNone(s.frames[-1].find("three.py"))

    def test_the_location_menu(self):
        s = self.screen()
        s.play("ALT_F1", s.shot, "ESCAPE")
        first = text.shown(s.app.engine.roots(False)[0][0])
        self.assertIsNotNone(s.shots[0].find(first[:2] if WINDOWS else first))
        s.app.location_providers.append(lambda app: [("a provider", self.loc("a", "sub"))])
        s.play("ALT_F2", s.shot, "END", "ENTER")
        self.assertIsNotNone(s.shots[1].find("a provider"))
        self.assertEqual(s.right.location, self.loc("a", "sub"))
        self.assertIs(s.pane, s.left)
        # the first drive
        s.play("ALT_F1", "HOME", "ENTER")
        self.assertEqual(s.left.location, s.app.engine.roots(False)[0][0])

    def test_the_folder_history(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER", "ALT_F12", s.shot, "DOWN", "ENTER")
        self.assertIsNotNone(s.shots[0].find("Folder history"))
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        kept = state.load("history")
        self.assertEqual(kept["version"], 1)
        self.assertEqual(kept["folders"][:2], [self.loc("a", "sub"), self.loc("a", "sub", "deep")])
        # Del takes one out, also out of the file
        s.play("ALT_F12", "DOWN", "DELETE", "ESCAPE")
        self.assertNotIn(self.loc("a", "sub", "deep"), state.load("history")["folders"])

    def test_the_segments_of_the_path_are_clickable(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER")
        lst = s.pane.list
        for x0, _x1, place in lst._st.crumbs:
            if place == self.loc("a"):
                break
        else:
            self.fail("no segment for the folder")
        s.play(("MOUSE_DOWN", lst.x + x0, lst.y, 0), ("MOUSE_UP", lst.x + x0, lst.y, 0))
        self.assertEqual((s.pane.location, s.cursor()), (self.loc("a"), "sub"))

    def test_the_info_panel(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "CTRL_L")
        frame = s.frames[-1]
        self.assertIsNotNone(frame.find(" Info "))
        self.assertIsNone(frame.find("other.txt"))
        rows = dict(r for r in s.app.panels.covering.rows() if r)
        self.assertEqual((rows["Files"], rows["Folders"], rows["Selected"]), ("3", "1", "1"))
        self.assertIn("Free", rows)
        # it is about the active panel, and Tab changes the sides
        s.play("TAB")
        self.assertIs(s.pane, s.right)
        rows = dict(r for r in s.app.panels.covering.rows() if r)
        self.assertEqual(rows["Files"], "1")
        self.assertIsNone(s.frames[-1].find("three.py"))
        s.play("CTRL_L")
        self.assertIsNone(s.app.panels.covering)
        self.assertIsNotNone(s.frames[-1].find("three.py"))

    def test_the_view_modes(self):
        s = self.screen()
        for i, view in enumerate(VIEWS):
            s.play("CTRL_%d" % (i + 1))
            self.assertEqual(s.pane.list.view, view)
        self.assertEqual(s.right.list.view, "full")

    def test_the_orders(self):
        s = self.screen()
        want = {"name": ["one.txt", "three.py", "two.txt"], "ext": ["three.py", "one.txt", "two.txt"],
                "mtime": ["one.txt", "three.py", "two.txt"], "size": ["one.txt", "three.py", "two.txt"]}
        s.play("CTRL_F4")
        for i, key in enumerate(SORTS):
            s.play("CTRL_F%d" % (i + 3))
            self.assertEqual(s.pane.list.sort_key, key)
            self.assertEqual(s.pane.source.order[0], key)
            if key in want:
                self.assertEqual(s.names()[2:], want[key], key)
        # the same key again, and the two switches
        s.play("CTRL_F3", "CTRL_F3")
        self.assertEqual(s.names(), ["..", "sub", "two.txt", "three.py", "one.txt"])
        s.play("CTRL_F10")
        self.assertEqual(s.names(), ["..", "sub", "one.txt", "three.py", "two.txt"])
        s.play("CTRL_F11")
        self.assertEqual(s.names(), ["..", "one.txt", "sub", "three.py", "two.txt"])
        # the menu of the orders
        s.play("CTRL_F12", s.shot, "HOME", "DOWN", "DOWN", "DOWN", "ENTER")
        self.assertIsNotNone(s.shots[0].find("By size"))
        self.assertEqual(s.pane.list.sort_key, "size")

    def test_hidden_files_and_the_filter(self):
        self.file(os.path.join("a", ".secret"), 1)
        if WINDOWS:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(self.path("a", ".secret"), 2)
        s = self.screen()
        self.assertIn(".secret", s.names())
        s.play("CTRL_H")
        self.assertNotIn(".secret", s.names())
        s.play("CTRL_H")
        self.assertIn(".secret", s.names())
        s.play(lambda s: s.app.post(s.app.run_action, "view.filter"), "*", ".", "p", "y", "ENTER")
        self.assertEqual(s.names(), ["..", "sub", "three.py"])
        self.assertIsNotNone(s.frames[-1].find("{*.py}"))

    def test_selecting(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT")
        self.assertEqual((s.marked(), s.cursor()), (["one.txt"], "three.py"))
        # by mask, the plain keys and those of the numeric pad
        self.type_mask(s, "+", "*.py")
        self.assertEqual(s.marked(), ["one.txt", "three.py"])
        self.type_mask(s, "KP_MINUS", "o*")
        self.assertEqual(s.marked(), ["three.py"])
        self.type_mask(s, "KP_PLUS", "t*")
        self.assertEqual(s.marked(), ["three.py", "two.txt"])
        self.type_mask(s, "-", "*.py")
        self.assertEqual(s.marked(), ["two.txt"])
        for key in ("*", "KP_STAR"):
            before = s.marked()
            s.play(key)
            self.assertEqual(s.marked(), sorted({"sub", "one.txt", "three.py", "two.txt"} - set(before)))
        s.play("SHIFT_KP_PLUS")
        self.assertEqual(len(s.marked()), 4)
        s.play("SHIFT_KP_MINUS")
        self.assertEqual(s.marked(), [])
        s.play("CTRL_M")                        # the last selection again
        self.assertEqual(len(s.marked()), 4)
        # another folder has its own selection
        s.play(s.to("sub"), "ENTER", "CTRL_M")
        self.assertEqual(s.marked(), [])
        self.assertIsNotNone(s.frames[-1].find("No selection"))

    def type_mask(self, s, key, mask):
        s.play(key, "CTRL_A", "END", *(["BACKSPACE"] * 12 + list(mask) + ["ENTER"]))

    def test_what_a_command_acts_on(self):
        s = self.screen()
        self.assertEqual(s.pane.selected(), [])                 # ".."
        s.play(s.to("two.txt"))
        self.assertEqual(s.pane.selected(), ["two.txt"])
        s.play(s.to("one.txt"), "INSERT", "INSERT", "HOME")
        self.assertEqual(sorted(s.pane.selected()), ["one.txt", "three.py"])

    def test_a_text_that_is_no_mask_stays_in_the_dialog(self):
        s = self.screen()
        s.play("+", "[", "z", "-", "a", "]", "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("Not a valid mask"))
        self.assertEqual(s.marked(), [])

    def test_a_mask_has_a_bound(self):
        """Every field for one refuses a longer text, and the engine never gets
        it; one out of a state file is none."""
        fits, long = "*" * (masks.LONGEST - 1) + "y", "*" * masks.LONGEST + "y"
        s, asked, real = self.screen(), [], core.mask_match
        said = text.t("mask.long", most=masks.LONGEST)

        def match(mask, name):
            asked.append(len(mask))
            return real(mask, name)
        with mock.patch.object(core, "mask_match", match):
            s.play("+", "END", "BACKSPACE", ("PASTE", long), "ENTER", s.shot, "ESCAPE")
            self.assertIsNotNone(s.shots[-1].find(said))
            s.play(lambda s: s.app.post(s.app.run_action, "view.filter"), ("PASTE", long), "ENTER", s.shot,
                   "ESCAPE")
            self.assertIsNotNone(s.shots[-1].find(said))
            self.assertEqual(masks.wrong(core, long), said)
            self.assertLessEqual(max(asked, default=0), masks.LONGEST)
            tab = Tab(self.loc("a")).state()
            self.assertIsNone(Tab.from_state(core, dict(tab, mask=long)).mask)
            self.assertEqual(Tab.from_state(core, dict(tab, mask=fits)).mask, fits)
            s.play("+", "END", "BACKSPACE", ("PASTE", fits), "ENTER")
        self.assertEqual(s.marked(), ["three.py"])

    def test_a_mask_nobody_goes_on_with(self):
        """After Escape the worker stops at the next piece."""
        s = self.screen()
        gate, asked, real = threading.Event(), [], core.mask_match

        def match(mask, name):
            asked.append(name)
            gate.wait(30)
            return real(mask, name)
        self.addCleanup(gate.set)
        s.patient = False
        with mock.patch.object(masks, "AT_ONCE", 3), mock.patch.object(masks, "PIECE", 1), \
                mock.patch.object(core, "mask_match", match):
            s.play(lambda s: select.select(s.app, s.left, "*", True))
            s.until(lambda: asked)
            s.play("ESCAPE")
            gate.set()
            s.until(lambda: not s.app.working)
            self.assertEqual(len(asked), 1)
            # and what it has when Escape comes too late for that is dropped
            del asked[:]
            gate.clear()
            last = select.names_of(s.left.list.source)[-1]
            stop = gate.wait
            with mock.patch.object(gate, "wait", lambda _s: asked[-1] != last or stop(30)):
                s.play(lambda s: select.select(s.app, s.left, "*", True))
                s.until(lambda: asked[-1:] == [last])
                s.play("ESCAPE")
                gate.set()
                s.until(lambda: not s.app.working)
        self.assertEqual(s.marked(), [])

    def test_a_mask_with_much_to_do(self):
        """A worker matches the names, and the user can end it."""
        s, threads, gate = self.screen(), set(), threading.Event()
        real = core.mask_match

        def match(mask, name):
            threads.add(threading.current_thread())
            gate.wait(30)
            return real(mask, name)
        self.addCleanup(gate.set)
        s.play(s.to("one.txt"), "INSERT")
        s.patient = False
        with mock.patch.object(masks, "AT_ONCE", 3), mock.patch.object(masks, "PIECE", 1), \
                mock.patch.object(core, "mask_match", match):
            begin = lambda s: select.select(s.app, s.left, "*.py", True)      # noqa: E731
            s.play(begin, s.shot, "ESCAPE", s.shot)
            self.assertIsNotNone(s.shots[0].find(text.t("mask.works")))
            self.assertIsNone(s.shots[1].find(text.t("mask.works")))
            gate.set()
            s.until(lambda: not s.app.working)
            self.assertEqual(s.marked(), ["one.txt"])       # nothing of it came
            s.patient = True
            s.play(begin)
            s.until(lambda: not s.app.working)
            s.play()
            self.assertIsNone(s.frames[-1].find(text.t("mask.works")))
            self.assertEqual(s.marked(), ["one.txt", "three.py"])
            # the panel went on to another folder meanwhile, with such a name in it
            self.file(os.path.join("a", "sub", "three.py"), 1)
            gate.clear()
            s.patient = False
            s.play(begin, lambda s: s.left.go(self.loc("a", "sub")))
            s.until(lambda: "three.py" in select.names_of(s.left.list.source)
                    and s.left.location == self.loc("a", "sub"))
            gate.set()
            s.until(lambda: not s.app.working)
            s.play()
            self.assertEqual(s.marked(), [])
        self.assertNotIn(threading.main_thread(), threads)

    def test_a_mask_for_a_folder_that_is_being_read(self):
        """The rows that are there."""
        class Some:
            def names_matching(self, mask):
                return PENDING

            def count(self):
                return 4

            def rows(self, lo, hi):
                return [("..",), ("a",), (None,), PENDING][lo:hi]
        self.assertEqual(select.names_of(Some()), ["a"])
        self.assertEqual(select.names_of(Held()), [])

    def test_plain_characters_select_only_while_the_command_line_is_empty(self):
        s = self.screen()
        s.app.command_empty = lambda: False
        s.play("*")
        self.assertEqual(s.marked(), [])
        s.play("KP_STAR")
        self.assertEqual(len(s.marked()), 4)

    def test_the_quick_search_has_its_keys_first(self):
        s = self.screen()
        s.play("ALT_t", "w")
        self.assertEqual(s.cursor(), "two.txt")
        s.play("ESCAPE", "ALT_o", "ENTER")      # Enter ends it and opens
        self.assertIsNone(s.pane.list.search_text)
        self.assertIsNotNone(s.frames[-1].find("Nothing here opens"))

    def test_tabs(self):
        s = self.screen()
        s.play("CTRL_N")
        self.assertEqual((len(s.pane.tabs), s.pane.tab_index), (2, 1))
        s.play("CTRL_2", s.to("sub"), "ENTER")
        self.assertEqual([t.location for t in s.pane.tabs], [self.loc("a"), self.loc("a", "sub")])
        s.play("ALT_PGUP")
        self.assertEqual((s.pane.tab_index, s.pane.location, s.pane.list.view), (0, self.loc("a"), "full"))
        s.play("INSERT", "DOWN", "INSERT", "ALT_PGDN")
        self.assertEqual((s.pane.location, s.pane.list.view), (self.loc("a", "sub"), "medium"))
        s.play("ALT_PGDN")                      # round to the first; its selection is back
        self.assertEqual((s.pane.tab_index, len(s.marked())), (0, 1))
        # a click on the strip
        lst = s.pane.list
        x = lst.x + lst._st.geo.bx + lst._st.tabs[1][1]
        s.play(("MOUSE_DOWN", x, lst.y + lst._st.geo.ty, 0), ("MOUSE_UP", x, lst.y + lst._st.geo.ty, 0))
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        s.play("CTRL_W")
        self.assertEqual((len(s.pane.tabs), s.pane.location), (1, self.loc("a")))
        s.play("CTRL_W")                        # the last one stays
        self.assertEqual(len(s.pane.tabs), 1)

    def test_the_hotlist_and_the_bookmarks(self):
        s = self.screen()
        s.play("CTRL_D", "INSERT", "ENTER", "ESCAPE")
        kept = state.load("hotlist")
        self.assertEqual(kept, {"version": 1, "entries": [{"name": "a", "path": self.loc("a")}],
                                "bookmarks": {}})
        s.play("CTRL_D", "b", "7", "ENTER", "ESCAPE")
        self.assertEqual(state.load("hotlist")["bookmarks"], {"7": self.loc("a")})
        s.play("TAB", "CTRL_7")
        self.assertEqual(s.right.location, self.loc("a"))
        s.play("CTRL_6")
        self.assertIsNotNone(s.frames[-1].find("no bookmark 6"))
        # the location menu has both
        s.play("ALT_F1", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("7  "))
        # Enter goes, F4 renames, Del removes
        s.play(s.to("sub"), "ENTER", "CTRL_D", "ENTER")
        self.assertEqual(s.pane.location, self.loc("a"))
        s.play("CTRL_D", "F4", "END", "x", "ENTER", "ESCAPE")
        self.assertEqual(state.load("hotlist")["entries"][0]["name"], "ax")
        s.play("CTRL_D", "DELETE", "ESCAPE")
        self.assertEqual(state.load("hotlist")["entries"], [])

    def test_a_typed_folder(self):
        s = self.screen()
        s.play(lambda s: s.app.post(s.app.run_action, "pane.go_to"), "s", "u", "b", "ENTER")
        self.assertEqual(s.pane.location, self.loc("a", "sub"))
        s.play(lambda s: s.app.post(s.app.run_action, "pane.go_to"), "n", "o", "ENTER")
        self.assertEqual(s.pane.location, self.loc("a", "sub"))         # it stays where it was
        self.assertIsNotNone(s.frames[-1].find("Not found"))

    def test_a_drag_of_the_divider(self):
        s = self.screen()
        x = s.app.panels.right.x
        s.play(("MOUSE_DOWN", x, 5, 0), ("MOUSE_DRAG", x + 12, 5, 0), ("MOUSE_UP", x + 12, 5, 0))
        self.assertGreater(s.app.panels.ratio, 0.55)
        s.play(lambda s: s.app.run_action("panel.halves"))
        self.assertEqual(s.app.panels.ratio, 0.5)

    def test_a_smaller_terminal(self):
        s = self.screen()
        frame = s.play(("RESIZE", 60, 16))
        self.assertEqual((frame.cols, frame.rows), (60, 16))
        self.assertIn("Help", frame.row(15))
        self.assertEqual((s.app.desk.y, s.app.desk.w, s.app.desk.h), (1, 60, 13))
        self.assertEqual((s.app.command_line.y, s.app.command_line.w), (14, 60))


class PanelsLarge(Panels):
    SIZE = (160, 50)


class Keys(ScreenCase):
    """What the keys are bound to, and who gets them."""

    def test_control_c_and_control_q_do_not_quit_and_f10_does(self):
        s = self.screen()
        s.run([["CTRL_C"], ["CTRL_Q"], ["DOWN"], []])
        self.assertEqual(len(s.frames), 5)          # every pass was made
        s.run([["F10"], ["DOWN"], ["DOWN"], ["DOWN"]])
        self.assertLess(len(s.frames), 4)

    def test_left_and_right_in_the_views(self):
        """The first and the last file where a row is one file, a column
        further in the views with columns."""
        for n in range(60):
            self.file("a/f%02d" % n)
        s = self.screen()
        s.play("CTRL_R", s.to("f30"))
        for view in ("full", "wide", "detailed"):
            s.left.list.set_view(view)
            s.play(s.to("f30"), "RIGHT")
            self.assertEqual(s.left.list.sel, s.left.list.source.count() - 1, view)
            s.play("LEFT")
            self.assertEqual(s.left.list.sel, 0, view)
        for view in ("brief", "medium"):
            s.left.list.set_view(view)
            s.play(s.to("f30"))
            at = s.left.list.sel
            s.play("RIGHT")
            step = s.left.list.sel - at
            self.assertTrue(1 < step < 30, view)
            s.play("LEFT")
            self.assertEqual(s.left.list.sel, at, view)
        # with a text in the command line the arrows are its own
        s.left.list.set_view("full")
        s.play(s.to("f30"), "x", "y", "LEFT")
        self.assertEqual(s.cursor(), "f30")
        self.assertEqual(s.app.command_line.caret, 1)

    def test_f9_opens_the_menu_of_the_active_panel(self):
        s = self.screen()
        s.play("F9", s.shot, "ESCAPE", "TAB", "F9", s.shot, "ESCAPE")
        for shot in s.shots:
            self.assertIsNotNone(shot.find("Brief"))
        self.assertLess(s.shots[0].find("Brief")[0], 10)
        self.assertGreater(s.shots[1].find("Brief")[0], 25)

    def test_the_system_menu_is_first(self):
        s = self.screen()
        label, items = s.app.menus()[0]
        self.assertEqual(label, s.app.SYSTEM_MENU_LABEL)
        items = [it for it in items() if not it.get("sep")]
        self.assertEqual([it["action_id"] for it in items], [
            "app.help", "app.theme", "app.language", "app.fps", "app.uncapped", "app.about",
            "connav.quit"])
        self.assertTrue(items[-1]["label"].endswith("  F10"))
        s.play(lambda s: s.app.post(s.app.open_menubar, 0), "f", s.shot)
        self.assertTrue(s.app.show_fps)
        self.assertIsNotNone(s.shots[-1].find(" fps "))

    def test_the_about_box(self):
        import apps.connav
        import console_ui
        from console_ui import _accel
        s = self.screen()
        rows = s.app.about_lines()
        self.assertEqual(rows[:5], [
            "The Console UI Navigator", "ConNAV:       v" + apps.connav.__version__,
            "File engine:  v" + core.__version__, "Interface:    v%d" % core.ENGINE_ABI,
            "Console UI:   v" + console_ui.__version__])
        self.assertEqual(" ".join(row[14:] for row in rows[5:-1]), s.app.core_text())
        self.assertEqual(rows[-1], "(c) 2026 by dprezzz of DEF IT")
        with mock.patch.object(_accel, "core", None):
            self.assertEqual(s.app.about_lines()[5:-1],
                             ["Core:         pure Python v" + console_ui.__version__])
        s.play(lambda s: s.app.post(s.app.about), s.shot, "ENTER")
        at = [s.shots[-1].find(row.strip()) for row in rows]
        self.assertNotIn(None, at)
        self.assertGreater(at[0][0], 20)                # the logo is left of the rows
        self.assertIsNone(s.app.overlay)

    def test_a_side_menu_is_about_its_panel(self):
        s = self.screen()
        s.play("TAB", lambda s: s.app.post(s.app.open_menubar, 1), "ENTER")     # Left, Brief
        self.assertEqual((s.left.list.view, s.right.list.view), ("brief", "full"))
        s.play(lambda s: s.app.post(s.app.open_menubar, 1 + s.app.MENUS.index("right")),
               "DOWN", "ENTER")
        self.assertEqual((s.left.list.view, s.right.list.view), ("brief", "medium"))

    def test_no_panel_command_is_global(self):
        s = self.screen()
        own = {"connav.menu", "connav.quit", "connav.key_layer", "desk.mode", "desk.list",
               "desk.session", "layout.load"}
        # these need desk mode, and have no key
        desk = {"desk.pane", "desk.conmux", "desk.jobs", "desk.tile", "desk.cascade", "desk.maximise",
                "desk.minimise", "desk.move", "desk.next", "desk.close", "layout.save",
                "desk.tile_documents", "desk.cascade_documents"}
        for cmd in s.app.commands.values():
            action = s.app.find_action(cmd.id)[0]
            self.assertEqual(action.scope, "global" if cmd.id in own | desk else "widget", cmd.id)
            self.assertIsNone(action.enabled) if cmd.id in own else self.assertIsNotNone(action.enabled)
            if cmd.id in desk:
                self.assertEqual(list(s.app.action_keys(cmd.id)), [], cmd.id)
                if WINDOWS or cmd.id != "desk.conmux":
                    self.assertFalse(s.app.run_action(cmd.id), cmd.id)

    def test_the_keys_are_those_of_a_program_in_front(self):
        from console_ui.widgets import Widget
        from console_ui.widgets_window import Window
        s = self.screen()
        got = []

        class Program(Widget):
            kind = "program"

            def on_key(self, key, app):
                got.append(key)
                return key != "F10"

        window = Window("program", "p", Program(0, 0, 10, 5), raw=True, frame="none")
        window.maxed = True
        s.app.desk.add(window)
        s.app.desk.lift(window)
        keys = ["CTRL_PGUP", "INSERT", "+", "CTRL_U", "TAB", "CTRL_L", "CTRL_D", "ALT_F1", "CTRL_1", "F9"]
        s.play(*keys)
        self.assertEqual(got, keys)
        self.assertEqual((s.left.location, s.marked(s.left)), (self.loc("a"), []))
        self.assertIsNone(s.app.pane)
        # by id neither: the menu has them greyed out
        for aid in ("pane.up", "select.all", "panel.swap"):
            self.assertFalse(s.app.run_action(aid), aid)
        self.assertEqual([it["action_id"] for it in s.app.items_of("window")
                          if not it.get("sep") and not it.get("disabled")],
                         ["desk.mode", "desk.list", "desk.session"]
                         + ([] if WINDOWS else ["desk.conmux"]) + ["layout.load"])
        s.app.desk.remove(window)
        s.play("INSERT", "DOWN", "INSERT")
        self.assertTrue(s.marked(s.left))

    def test_every_key_no_terminal_sends_has_a_menu_entry(self):
        s = self.screen()
        in_menus = {it.get("action_id") for name in ConnavApp.MENUS for it in s.app.items_of(name)}
        for platform in ("win32", "linux"):
            for kitty in (False, True):
                for key, ids in s.app.unreachable_keys(platform, kitty):
                    for aid in ids:
                        self.assertTrue(aid in in_menus or self.reachable(s, aid, platform, kitty),
                                        (platform, key, aid))

    def reachable(self, s, aid, platform, kitty):
        dead = {k for k, _ids in s.app.unreachable_keys(platform, kitty)}
        return any(k not in dead for k in s.app.action_keys(aid))

    def test_no_key_is_bound_twice(self):
        s = self.screen()
        self.assertEqual(s.app.keymap.conflicts([CommanderPanels]), [])

    def test_every_command_has_its_texts(self):
        s = self.screen()
        for aid in s.app.commands:
            self.assertTrue(text.has("act." + aid), aid)
        for name in ConnavApp.MENUS:
            self.assertTrue(text.has("menu." + name))
            for it in s.app.items_of(name):
                self.assertTrue(it.get("sep") or it["label"].strip())
        for key in text.TEXT:
            if key.startswith("act."):
                self.assertIn(key[4:], s.app.commands)

    def test_the_help_names_the_keys(self):
        """The help without pages; ``test_help_window`` has the one with them."""
        self.no_help_pages()
        s = self.screen()
        said = "\n".join(s.app._help_text(None, s.app))
        for word in ("Ctrl+L", "Alt+F12", "Swap panels", "F10"):
            self.assertIn(word, said)
        s.play("F1", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("Folder history"))

    def test_the_features_register_themselves(self):
        from apps.connav import features
        for name in ("history", "hotlist", "nav", "select", "view"):
            self.assertIn(name, features.names())


class Bar(ScreenCase):
    """The key bar."""

    def row(self, s):
        return s.frame().row(s.app.rows - 1)

    def test_the_four_layers(self):
        s = self.screen()
        self.assertIn("10Quit", self.row(s))
        self.assertIn("9Menu", self.row(s))
        # no modifier is reported: a press on the first cell
        at = ("MOUSE_DOWN", 0, s.app.rows - 1, 0)
        want = ("shift", "alt", "ctrl", "plain")
        for name in want:
            s.play(at)
            self.assertEqual(LAYERS[s.app.hotkeys.layer][0], name)
            if name == "ctrl":
                self.assertIn("3Name", self.row(s))
            if name == "alt":
                self.assertIn("12Hist", self.row(s))
        self.assertEqual(s.app.hotkeys.sticky, 0)

    def test_it_follows_the_modifiers(self):
        s = self.screen()
        for bits, name in ((4, "shift"), (8, "alt"), (16, "ctrl"), (20, "ctrl"), (0, "plain")):
            s.play(("MODS", bits))
            self.assertEqual(LAYERS[s.app.hotkeys.layer][0], name)

    def test_a_press_runs_what_the_cell_says(self):
        s = self.screen()
        s.app.hotkeys.sticky = 3
        spans = s.app.hotkeys.spans(80)
        self.assertEqual(len(spans), 13)
        x = spans[2][0]                         # Ctrl+F2
        s.play(("MOUSE_DOWN", x, s.app.rows - 1, 0))
        self.assertFalse(s.app.panels.right_on)

    def test_a_status_takes_room_at_the_right_end(self):
        s = self.screen()
        s.app.status_sources.append(lambda app: "3 jobs")
        self.assertTrue(self.row(s).rstrip().endswith("3 jobs"))
        self.assertIn("1Help", self.row(s))

    def test_the_texts_fit_their_cells(self):
        for key, said in text.TEXT.items():
            if key.startswith("bar."):
                self.assertLessEqual(len(said), 6, key)


class Kept(ScreenCase):
    """What the state file brings back."""

    def test_both_panels_tabs_modes_and_the_divider(self):
        s = self.screen()
        s.play("CTRL_N", s.to("sub"), "ENTER", "CTRL_2", "CTRL_F6", "ALT_PGUP", s.to("two.txt"),
               "TAB", "CTRL_1", "CTRL_H")
        s.app.panels.set_ratio(0.4)
        s.play()
        kept = state.load("panels")
        self.assertEqual((kept["version"], kept["active"]), (1, 1))
        json.dumps(kept)
        again = Screen(self.SIZE)
        self.addCleanup(again.app.close)
        again.play()
        left, right = again.left, again.right
        self.assertEqual([t.location for t in left.tabs], [self.loc("a"), self.loc("a", "sub")])
        self.assertEqual((left.location, left.tab_index, again.cursor(left)), (self.loc("a"), 0, "two.txt"))
        self.assertEqual((right.location, right.list.view, right.tab.hidden), (self.loc("b"), "brief", False))
        self.assertIs(again.pane, right)
        self.assertAlmostEqual(again.app.panels.ratio, s.app.panels.ratio)
        again.play("TAB", "ALT_PGDN")
        self.assertEqual((left.location, left.list.view, left.source.order[:2]),
                         (self.loc("a", "sub"), "medium", ("size", True)))

    def test_what_was_named_goes_before_what_was_kept(self):
        self.screen()
        again = Screen(self.SIZE, self.loc("a", "sub"))
        self.addCleanup(again.app.close)
        again.play()
        self.assertEqual((again.left.location, again.right.location), (self.loc("a", "sub"), self.loc("b")))

    def test_a_kept_folder_that_is_gone_is_the_one_above(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER")
        shutil.rmtree(self.path("a", "sub"))
        again = Screen(self.SIZE)
        self.addCleanup(again.app.close)
        again.play()
        self.assertEqual(again.left.location, self.loc("a"))

    def test_a_state_file_with_anything_in_it(self):
        here = self.loc("b")
        tab = {"location": here, "cursor": 5, "view": "none", "sort": [], "mask": "[z-a]", "hidden": "x"}
        for data in ([], 5, {"version": 9}, {"version": 1, "panes": 3, "ratio": "x", "active": []},
                     {"version": 1, "panes": [{"tabs": [3, {}, {"location": ""}, {"location": 5}], "tab": 9}, 7]},
                     {"version": 1, "ratio": float("inf"), "left_on": False, "right_on": False,
                      "panes": [{"tabs": [tab], "tab": True}, {"tabs": [tab, tab], "tab": -4}]}):
            state.save("panels", data)
            state.save("history", data)
            state.save("hotlist", data)
            s = Screen(self.SIZE, here=here)
            self.addCleanup(s.app.close)
            s.play("ALT_F12", "ESCAPE", "CTRL_D", "ESCAPE")
            self.assertEqual((s.left.location, s.right.location), (here, here), data)
            self.assertIsNotNone(s.pane)

    def test_a_tab_as_json(self):
        tab = Tab(self.loc("a"), "brief", "size", True, False, False, "*.py", "one.txt")
        again = Tab.from_state(core, json.loads(json.dumps(tab.state())))
        self.assertEqual(again.state(), tab.state())
        self.assertTrue(again.stored)

    def test_the_leftovers_of_jobs_are_looked_for_in_the_folders_of_the_start(self):
        asked = []

        def look(folders):
            asked.extend(folders)
            return ["one line"]
        s = self.screen(self.loc("a"), self.loc("a"), look=look)
        self.assertEqual(asked, [self.loc("a")] * 2)
        self.assertEqual(s.app.leftover_lines, ["one line"])
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(len(asked), 2)


class Start(ScreenCase):
    """``python -m apps.connav`` on a terminal, up to the loop."""

    def test_the_command_line(self):
        from apps.connav import __main__ as main
        made = []

        class Fake:
            leftover_lines, save_errors = ["left \x1b here"], ["why"]
            ended_by = None

            def __init__(self, left, right, here, look, desk, layout):
                made.append((left, right, here, look))

            def run(self):
                made.append("run")

            def close(self):
                made.append("close")

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(main, "_terminal", lambda: True), \
                mock.patch("apps.connav.app.ConnavApp", Fake), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            self.assertEqual(main.main([self.path("a")]), 0)
        self.assertEqual(made[0], (self.loc("a"), None, core.loc_local(os.getcwd()), main.leftovers))
        self.assertEqual(made[1:], ["run", "close"])
        self.assertEqual(out.getvalue(), "left \\x1b here\n")
        self.assertEqual(err.getvalue(), text.t("cli.not_saved", why="why") + "\n")
        # ended by a signal: the terminal may be gone, so nothing is printed
        Fake.ended_by = 15
        with mock.patch.object(main, "_terminal", lambda: True), \
                mock.patch("apps.connav.app.ConnavApp", Fake), \
                mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            self.assertEqual(main.main([]), 143)


class NotLookedUp(ScreenCase):
    """A place on a server that nobody typed or picked is not looked up. No
    test names a server: a folder of the tree plays the network drive, and a
    link to a device plays the link to a server."""

    def below(self, eng, at):
        return [x for x in eng.listed + [x for x, _f in eng.looked] if x == at or x.startswith(at + os.sep)]

    def test_a_kept_panel_folder(self):
        self.screen()
        eng = self.counting(self.loc("a"))
        s = Screen(self.SIZE, look=lambda folders: self.assertNotIn(self.loc("a"), folders) or [])
        self.addCleanup(s.app.close)
        frame = s.play("DOWN", "TAB", "TAB", "INSERT")
        self.assertEqual(self.below(eng, self.loc("a")), [])
        self.assertTrue(s.left.held)
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertIsNotNone(frame.find("On a server"))
        self.assertEqual(s.names(s.right), ["..", "other.txt"])
        # it is kept as it was, and Enter goes there
        self.assertEqual(state.load("panels")["panes"][0]["tabs"][0]["location"], self.loc("a"))
        s.play("ENTER")
        self.assertIn("one.txt", s.names(s.left))
        self.assertIn(self.loc("a"), eng.listed)

    def test_a_kept_tab_and_the_histories(self):
        first = self.screen()
        first.play("CTRL_N", first.to("sub"), "ENTER", "ALT_PGUP", "CTRL_PGUP", "CTRL_D", "INSERT", "ENTER",
                   "ESCAPE")
        eng = self.counting(self.loc("a"))
        s = Screen(self.SIZE)
        self.addCleanup(s.app.close)
        s.play("ALT_F12", "DOWN", "ESCAPE", "CTRL_D", "ESCAPE", "ALT_F1", "ESCAPE", "ALT_PGDN")
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        self.assertTrue(s.left.held)
        self.assertEqual(self.below(eng, self.loc("a")), [])

    def test_a_drive_of_a_server_is_asked_only_when_it_is_open(self):
        # as short as a drive is: its kind stands behind it in the menu. It is
        # not looked at, so it need not be there
        drive = core.loc_local("Q:\\" if WINDOWS else "/q")
        for network in ((), (drive,)):
            with self.subTest(network=network):
                eng = Counting(network)
                with mock.patch.object(engine, "get", lambda: eng):
                    s = self.screen()
                    s.play("ALT_F1", s.shot, "ESCAPE", "CTRL_L", "TAB")
                self.assertEqual((eng.asked, eng.also), (2, []))
                self.assertNotIn(drive, eng.listed + [at for at, _follow in eng.looked])
                # the network drive is in the menu, to be picked
                self.assertEqual(s.shots[0].find(text.t("root.network")) is not None, bool(network))
        eng = self.counting(self.loc("b"), drive)
        s = self.screen()
        s.play("ALT_F1", "ESCAPE")
        self.assertEqual(eng.also, [self.loc("b")])
        # a panel that waits for a yes has nothing of it open
        eng = self.counting(self.loc("b"), drive)
        s = self.again()
        self.assertTrue(s.right.held)
        s.play("ALT_F1", "ESCAPE")
        self.assertEqual(eng.also, [])

    def test_a_screen_test_leaves_the_machine_alone(self):
        """No real drive is asked for, and nothing gets to the trash."""
        s = self.screen()
        self.assertEqual([r[0] for r in s.app.engine.roots()], [core.loc_root(self.loc())])
        with self.assertRaises(AssertionError):
            s.app.board.jobs.submit("delete", [self.loc("a", "one.txt")])
        self.assertTrue(os.path.exists(self.path("a", "one.txt")))
        self.assertEqual(self.engine.trashed, [self.loc("a", "one.txt")])
        del self.engine.trashed[:]

    def test_the_places_that_count_as_a_server(self):
        eng = self.counting(self.loc("a"))
        there = [self.loc("a"), self.loc("a", "sub"), core.loc_archive(self.loc("a", "z.zip"), "zip")]
        here = [self.loc("b"), self.loc("ab"), core.loc_archive(self.loc("b", "z.zip"), "zip")]
        for at in there:
            self.assertTrue(places.on_server(eng, core, at), at)
            self.assertEqual(places.server_of(eng, core, at), self.loc("a"))
        for at in here:
            self.assertFalse(places.on_server(eng, core, at), at)

    def test_the_outermost_folder_that_counts(self):
        """The one a yes is for: also where the system mounts something when
        it is entered, which is no drive the engine lists."""
        eng = self.counting()
        there, real = self.loc("a"), eng.away_reason
        for reason in ("on-demand", "windows-drive", "unknown"):
            eng.away_reason = lambda at, reason=reason: reason if (at + os.sep).startswith(there + os.sep) else real(at)
            for at in (there, self.loc("a", "sub"), core.loc_archive(self.loc("a", "z.zip"), "zip")):
                self.assertEqual(places.server_of(eng, core, at), there)
            self.assertIsNone(places.server_of(eng, core, self.loc("b")))
            found = places.way(eng, core, self.loc("a", "sub"))
            self.assertEqual(found.block, (there, "server", None))

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_a_link_that_leads_away(self):
        if not self.link("\\\\.\\connav-none\\x", os.path.join("a", "away"), True):
            self.skipTest("no symbolic links here")
        eng = self.counting()
        at = self.loc("a", "away")
        s = self.screen()
        # the question, answered with no: nothing was opened
        s.play(s.to("away"), "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("is a link that leads to a device"))
        self.assertEqual((s.pane.location, eng.listed.count(at)), (self.loc("a"), 0))
        self.assertNotIn(at, eng.reached)
        # yes: the engine goes there once more, and nothing is there to open
        s.app._toasts.clear()
        del eng.looked[:]
        s.play("ENTER", "LEFT", "ENTER")
        self.assertIsNone(s.app.overlay)
        self.assertEqual((s.pane.location, eng.listed.count(at)), (self.loc("a"), 0))
        self.assertIn((at, True), eng.looked)
        self.assertEqual([t[0] for t in s.app._toasts if "network" in t[0]], [])
        self.assertTrue(s.app._toasts)
        self.assertIn((at, "network-link", eng.link_text(at)), s.app.allowed)
        # a kept folder below such a link is held
        kept = state.load("panels")
        for tail in (at, core.loc_join(at, "below")):
            kept["panes"][0]["tabs"][0]["location"] = tail
            state.save("panels", kept)
            del eng.listed[:], eng.reached[:]
            again = Screen(self.SIZE)
            self.addCleanup(again.app.close)
            again.play()
            self.assertTrue(again.left.held)
            self.assertIsNotNone(again.frames[-1].find("Behind a link"))
            self.assertEqual([x for x in eng.listed if x.startswith(at)], [])
            self.assertEqual([x for x in eng.reached if x.startswith(at)], [])

    def test_a_link_to_a_folder_here(self):
        if not self.link(self.path("b"), os.path.join("a", "near"), True):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play(s.to("near"), "ENTER")
        self.assertEqual((s.pane.location, s.names()), (self.loc("a", "near"), ["..", "other.txt"]))


class Drawn(ScreenCase):
    """Names are data."""

    @unittest.skipIf(WINDOWS, "Windows has no such names")
    def test_a_name_with_control_characters(self):
        self.folder(os.path.join("a", "x\x1b[2Jy"))
        s = self.screen()
        self.assertIsNotNone(s.frames[-1].find("x\\x1b[2Jy"))
        s.play(s.to("x\x1b[2Jy"), "ENTER", "CTRL_N", "CTRL_L", "ALT_F12", s.shot, "ESCAPE")
        for frame in s.frames + s.shots:
            self.assertNotIn("\x1b", frame.text())

    def test_a_name_that_turns_the_reading_direction(self):
        self.folder(os.path.join("a", "x\u202ey"))
        s = self.screen()
        s.play(s.to("x\u202ey"), "ENTER", "CTRL_N", "CTRL_L", "CTRL_D", "INSERT", s.shot, "ENTER", s.shot, "ESCAPE",
               "ALT_F1", s.shot, "ESCAPE")
        self.assertEqual(s.pane.location, self.loc("a", "x\u202ey"))
        for frame in s.frames[-1:] + s.shots[1:]:
            self.assertNotIn("\u202e", frame.text())
        self.assertIsNotNone(s.frames[-1].find("x\\u202ey"))


class NoFiles(unittest.TestCase):
    def test_only_the_state_module_touches_files(self):
        """No file call in the Python code of ConNAV but in core/state.py."""
        import ast
        top = os.path.join(support.REPO, "apps", "connav")
        allowed = {os.path.join("core", "state.py")}
        bad = {"listdir", "scandir", "stat", "lstat", "walk", "exists", "isfile", "isdir", "lexists", "islink",
               "getsize", "getmtime", "remove_dirs", "makedirs", "mkdir", "unlink", "rename", "replace",
               "realpath", "readlink", "read_text", "read_bytes", "iterdir", "glob"}
        for folder, _dirs, names in os.walk(top):
            rel = os.path.relpath(folder, top)
            if rel.split(os.sep)[0] in ("tests", "__pycache__", "build"):
                continue
            for name in names:
                at = os.path.normpath(os.path.join(rel, name))
                if not name.endswith(".py") or at in allowed:
                    continue
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    fn = node.func
                    self.assertFalse(isinstance(fn, ast.Name) and fn.id == "open", (at, node.lineno))
                    if isinstance(fn, ast.Attribute) and fn.attr in bad:
                        self.assertNotIn(ast.unparse(fn.value), ("os", "os.path", "shutil", "Path"),
                                         (at, node.lineno, fn.attr))


class SavingAtTheEnd(ScreenCase):
    def test_a_save_that_takes_long_is_said(self):
        s = self.screen()
        said = threading.Event()
        s.app.saving, s.app.SLOW_SAVE = said.set, 0.01
        with mock.patch.object(s.app, "save_state", lambda: self.assertTrue(said.wait(support.LIMIT))):
            s.play()

    def test_a_quick_one_is_not(self):
        s = self.screen()
        said = []
        s.app.saving = lambda: said.append(1)
        with mock.patch.object(threading.Timer, "start", lambda timer: timer.function()), \
                mock.patch.object(s.app, "SLOW_SAVE", 9):
            s.play()                                    # the timer is what says it
        self.assertEqual(said, [1])
        s.app.SLOW_SAVE = 3600
        s.play()
        self.assertEqual(said, [1])
        self.assertFalse([t for t in threading.enumerate() if isinstance(t, threading.Timer)
                          and t.is_alive() and not t.finished.is_set()])


if __name__ == "__main__":
    sys.exit(unittest.main())
