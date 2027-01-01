"""Desk mode: windows with one pane, shells, files and jobs, and the layouts."""
import json
import os
import re
import sys
import time
import unittest
import zipfile
from unittest import mock

import connav_support as support
from screen_support import Screen, core
from test_shell import ShellCase

from apps.connav import __main__ as main
from apps.connav.app import ConnavApp
from apps.connav.core import layouts, programs, shells, state
from apps.connav.features import _console, deskmode, nav
from apps.connav.ui.desk import TARGET, JobsWindow, PaneWindow
from apps.connav.ui.quickview import QuickWindow
from apps.connav.ui.screen import CommanderPanels
from apps.connav.ui.shellview import SessionWindow
from apps.connav.ui.viewer import DocumentWindow

WINDOWS = support.WINDOWS


class DeskCase(ShellCase):
    """A screen with the calls of desk mode."""

    def run_(self, s, name):
        """The command ``name``, as the menu runs it."""
        return s.play(lambda s: self.assertTrue(s.app.run_action(name), name))

    def desk(self, *args, **kw):
        s = self.screen(*args, **kw)
        s.play("ALT_F9")
        self.assertTrue(s.app.desk_mode.on)
        return s

    def kinds(self, s, cls):
        """The widgets of a class, the one in front first."""
        return [w.child for w in reversed(s.app.desk.wins) if isinstance(w.child, cls)]

    def at(self, s):
        """(active folder, folder of the target)."""
        mode = s.app.desk_mode
        return s.app.pane and s.app.pane.location, mode.target and mode.target.location

    def three(self):
        """Windows on "a", "b" and "a/sub"; the last one is active, and "b"
        was before it."""
        s = self.desk()
        s.play("TAB")
        self.run_(s, "desk.pane")
        s.play(lambda s: s.pane.go(self.loc("a", "sub")))
        self.assertEqual(self.at(s), (self.loc("a", "sub"), self.loc("b")))
        return s

    def keep(self, s):
        """End ``s`` as a run ends."""
        s.app.save_state()
        self.assertEqual(s.app.save_errors, [])
        s.app.close()

    def file_in_window(self, s, name, key="F3"):
        s.play(s.to(name), key)
        self.assertIsInstance(s.app.front, DocumentWindow)
        return s.app.front


class DocumentPlaces(DeskCase):
    """Where the windows with a file open."""

    #: Of the help window at 100x30: 60 of 100 columns and 21 of 30 rows, in the
    #: middle; the desk begins in the second row.
    FIRST = (20, 3, 60, 21)

    def on_desk(self, *args, **kw):
        s = self.screen(*args, size=(100, 30), **kw)
        if not s.app.desk_mode.on:
            s.play("ALT_F9")
        return s

    def opened(self, s, name="one.txt", key="F3"):
        """Open a file of the folder window; the window of it."""
        mode = s.app.desk_mode
        s.play(lambda s: mode.show(mode.active))
        return mode.window_of(self.file_in_window(s, name, key))

    def spot(self, win):
        return win.x, win.y, win.w, win.h

    def close(self, s):
        self.run_(s, "desk.close")

    def by_hand(self, s, *keys):
        """Place the window in front with the keys."""
        self.run_(s, "desk.move")
        s.play(*keys, "ENTER")

    def test_the_first_one_and_where_it_was_left(self):
        s = self.on_desk()
        win = self.opened(s)
        self.assertEqual(self.spot(win), self.FIRST)
        self.close(s)
        self.assertIsNone(s.app.desk_mode.wish)         # nobody moved it
        win = self.opened(s, key="F4")
        self.assertEqual(self.spot(win), self.FIRST)
        self.by_hand(s, "LEFT", "LEFT", "UP", "SHIFT_LEFT", "SHIFT_UP")
        left = self.spot(win)
        self.assertEqual(left, (16, 2, 58, 20))
        self.close(s)
        self.assertEqual(self.spot(self.opened(s, "two.txt")), left)
        # with the mouse, and left open at the end of the run
        win = s.app.desk.active()
        x, y, _w, _h = s.app.desk.rect(win)
        s.play(("MOUSE_DOWN", x + 5, y, 0), ("MOUSE_DRAG", x + 8, y + 2, 0),
               ("MOUSE_UP", x + 8, y + 2, 0))
        self.assertEqual(self.spot(win), (19, 4, 58, 20))
        self.keep(s)
        s = Screen((100, 30), desk=True)
        self.addCleanup(s.app.close)
        s.play()
        self.assertEqual(s.app.desk_mode.wish, (19, 4, 58, 20))
        for win in s.app.desk_mode.documents():
            win.child.close()
        self.assertEqual(self.spot(self.opened(s)), (19, 4, 58, 20))

    def test_the_next_ones_step_on(self):
        s = self.on_desk()
        x, y, w, h = self.FIRST
        for n, name in enumerate(("one.txt", "two.txt", "three.py")):
            self.assertEqual(self.spot(self.opened(s, name)), (x + 4 * n, y + n, w, h))
        self.by_hand(s, *["DOWN"] * 9)                  # below it there is no room
        self.assertEqual(self.spot(self.opened(s)), self.FIRST)
        # the size is that of the one that was opened last
        self.by_hand(s, "SHIFT_LEFT", "SHIFT_LEFT", "SHIFT_UP")
        self.assertEqual(self.spot(self.opened(s, "two.txt")), (x + 4, y + 1, w - 4, h - 1))

    def test_a_layout_is_not_the_hand_of_the_user(self):
        s = self.on_desk()
        for name in ("desk.tile", "desk.cascade", "desk.tile_documents", "desk.cascade_documents"):
            win = self.opened(s)
            self.run_(s, name)
            self.assertNotEqual(self.spot(win), self.FIRST)
            self.close(s)
            self.assertIsNone(s.app.desk_mode.wish, name)

    def test_the_two_that_arrange_files_alone(self):
        s = self.on_desk()
        mode, desk = s.app.desk_mode, s.app.desk
        self.assertFalse(s.app.commands["desk.tile_documents"].enabled(s.app, s.pane))
        wins = [self.opened(s, name) for name in ("one.txt", "two.txt")]
        panes = {w: self.spot(w) for w in mode.windows if isinstance(w.child, PaneWindow)}
        s.play(lambda s: mode.show(mode.active))        # a folder is in front, over them
        self.run_(s, "desk.tile_documents")
        self.assertEqual([self.spot(w) for w in wins], [(0, 0, 50, 26), (50, 0, 50, 26)])
        self.assertEqual({w: self.spot(w) for w in panes}, panes)
        self.assertEqual(desk.wins[-2:], wins)
        self.assertEqual([(w.child.w, w.child.h) for w in wins], [(48, 24)] * 2)
        self.run_(s, "desk.cascade_documents")
        self.assertEqual([self.spot(w)[:2] for w in wins], [(0, 0), (4, 1)])
        self.assertEqual({w: self.spot(w) for w in panes}, panes)

    def test_a_smaller_terminal_cuts_the_window_and_keeps_the_place(self):
        s = self.on_desk()
        win = self.opened(s)
        self.by_hand(s, "RIGHT", "SHIFT_RIGHT")
        wish = self.spot(win)
        self.close(s)
        s.play(("RESIZE", 60, 18))
        win = self.opened(s)
        desk = s.app.desk
        x, y, w, h = desk.rect(win)
        self.assertEqual((x, w, h), (0, 60, 14))
        self.assertTrue(desk.y <= y and y + h <= desk.y + desk.h)
        # a click on the title takes the place as it is shown; nobody moved it
        s.play(("MOUSE_DOWN", x + 5, y, 0), ("MOUSE_UP", x + 5, y, 0))
        self.close(s)
        self.assertEqual(s.app.desk_mode.wish, wish)
        s.play(("RESIZE", 100, 30))
        self.assertEqual(self.spot(self.opened(s)), wish)

    def test_room_for_a_quick_view_is_not_the_hand_of_the_user(self):
        s = self.on_desk()
        mode = s.app.desk_mode
        for back in (True, False):
            win = self.opened(s)
            s.app.desk.toggle_max(win)                  # it leaves no room beside it
            quick = mode.add_beside(QuickWindow(s.app), "quick")
            self.assertEqual(self.spot(win), (0, 0, 50, 26))
            if back:
                mode.remove(quick.child)
                self.assertEqual((win.maxed, self.spot(win)), (True, self.FIRST))
            win.child.close()
            self.assertIsNone(mode.wish)
            if not back:
                mode.remove(quick.child)
        # the place the user gave it counts, also while it is half as wide
        win = self.opened(s)
        self.by_hand(s, "RIGHT", "SHIFT_RIGHT")
        left = self.spot(win)
        s.app.desk.toggle_max(win)
        mode.add_beside(QuickWindow(s.app), "quick")
        win.child.close()
        self.assertEqual(mode.wish, left)

    def test_a_place_out_of_a_file(self):
        for said, place in (([1, 2, 30, 10], (1, 2, 30, 10)), ([1, 2, 0, 10], None),
                            ([1, 2, 3], None), ([True, 2, 30, 10], None), ("x", None),
                            ([-1, 2, 30, 10], None), ([1, 2, 30.5, 10], None), (None, None)):
            self.assertEqual(layouts.place({"document": said}), place)


class Mode(DeskCase):
    def test_there_and_back(self):
        """The places, the marks, the cursor, the tabs and the way back are
        kept, nothing is listed again, and the screen is the same."""
        eng = self.counting()
        s = self.screen()
        s.play(s.to("sub"), "ENTER", "CTRL_PGUP", "CTRL_N", "CTRL_SHIFT_TAB", s.to("one.txt"),
               "INSERT", "INSERT", s.to("two.txt"))
        s.app._toasts.clear()
        left, right, before = s.left, s.right, text_of(s.play())
        tabs, back = len(left.tabs), list(left.tab.back)
        self.assertEqual(tabs, 2)
        del eng.listed[:]
        s.play("ALT_F9")
        self.assertEqual([w.pane for w in self.kinds(s, PaneWindow)], [left, right])
        self.assertIs(s.app.pane, left)
        self.assertIs(s.app.other_pane, right)
        self.assertEqual((s.marked(left), s.cursor(left)), (["one.txt", "three.py"], "two.txt"))
        self.assertEqual((len(left.tabs), left.tab.back), (tabs, back))
        s.play("ALT_F9")
        self.assertIs(s.app.host, s.app.panels)
        self.assertEqual((s.left, s.right), (left, right))
        self.assertEqual((s.marked(left), s.cursor(left)), (["one.txt", "three.py"], "two.txt"))
        self.assertEqual(eng.listed, [])
        s.app._toasts.clear()
        self.assertEqual(text_of(s.play()), before)

    def test_a_held_folder_stays_held(self):
        self.screen()
        eng = self.counting(self.loc("a"))
        s = self.again()
        self.assertTrue(s.left.held)
        s.play("ALT_F9", "DOWN", "TAB", "TAB", "INSERT")
        self.assertTrue(s.app.pane.held)
        self.run_(s, "desk.pane")               # one more window on the same folder
        self.assertEqual([p.tab.stored for p in s.app.panes if p.held], [True, True])
        s.play("F12", "ESCAPE", "ALT_F9", "ALT_F9", "ALT_F9")
        self.assertTrue(s.app.pane.held)
        self.assertEqual([x for x in eng.listed + [x for x, _f in eng.looked]
                          if x.startswith(self.loc("a"))], [])
        s.play("ENTER")                         # the user says it himself
        self.assertIn("one.txt", s.names(s.app.pane))

    def test_the_windows_are_where_they_were(self):
        """The right panel may be the active one; a window keeps its place
        and its size, and one that filled the desk does it again."""
        s = self.desk()
        left, right = s.left, s.right
        s.play("TAB")
        mode, desk = s.app.desk_mode, s.app.desk
        self.run_(s, "desk.move")
        s.play("DOWN", "DOWN", "ENTER")
        at = desk.rect(mode.window_of(self.kinds(s, PaneWindow)[0]))
        s.play("ALT_F9")
        self.assertEqual((s.left, s.right), (left, right))
        self.assertIs(s.app.pane, right)
        s.play("ALT_F9")
        self.assertIs(s.app.pane, right)
        self.assertEqual(desk.rect(desk.active()), at)
        self.run_(s, "desk.jobs")
        self.run_(s, "desk.maximise")
        mode.show(right)
        self.run_(s, "desk.maximise")
        s.play("ALT_F9", "ALT_F9")
        self.assertTrue(desk.active().maxed)
        self.assertTrue(desk.find("jobs").maxed)
        self.assertFalse(mode.window_of(self.kinds(s, PaneWindow)[1]).maxed)

    def test_a_file_in_front_stays_in_front(self):
        s = self.screen()
        doc = self.file_in_window(s, "one.txt")
        self.run_(s, "desk.mode")
        self.assertIs(s.app.front, doc)
        self.assertEqual(len(self.kinds(s, PaneWindow)), 2)

    def test_the_other_windows_stay_behind(self):
        s = self.three()
        self.file_in_window_of(s)
        first, target = s.app.desk_mode.active, s.app.desk_mode.target
        s.play("ALT_F9")
        self.assertEqual({s.left, s.right}, {first, target})
        self.assertIs(s.app.pane, first)
        self.assertEqual(len(self.kinds(s, PaneWindow)), 1)
        self.assertEqual(len(self.kinds(s, DocumentWindow)), 1)
        self.assertIs(s.app.front, s.app.panels)
        # no other window is on the screen, and nothing is drawn of them
        self.assertIsNone(s.frames[-1].find(TARGET))
        s.play("ALT_F9")
        self.assertEqual(len(self.kinds(s, PaneWindow)), 3)
        self.assertIs(s.app.pane, first)

    def file_in_window_of(self, s):
        s.play("TAB", "TAB", "CTRL_PGUP", s.to("one.txt"), "F3")
        self.assertIsInstance(s.app.front, DocumentWindow)
        s.play("TAB") if s.app.host else s.app.desk_mode.show(s.app.desk_mode.active)
        s.play()

    def test_one_window_gives_two_panels(self):
        s = self.desk()
        self.run_(s, "desk.close")
        self.assertEqual(len(s.app.panes), 1)
        self.assertEqual(self.at(s), (self.loc("b"), None))
        self.run_(s, "desk.close")
        self.said(s, "last folder window")
        self.assertEqual(len(s.app.panes), 1)
        s.play("ALT_F9")
        self.assertEqual((s.left.location, s.right.location), (self.loc("b"), self.loc("b")))
        self.assertIsNot(s.left, s.right)
        self.assertEqual(s.names(s.right), ["..", "other.txt"])

    def test_the_panels_alone_have_their_commands(self):
        s = self.desk()
        for name in ("panel.swap", "panel.left", "panel.right", "panel.halves"):
            self.assertFalse(s.app.run_action(name), name)
        labels = [it.get("action_id") for it in s.app.items_of("window")]
        self.assertNotIn("panel.swap", labels)
        self.assertIn("desk.tile", labels)
        s.play("ALT_F9")
        labels = [it.get("action_id") for it in s.app.items_of("window")]
        self.assertIn("panel.swap", labels)
        self.assertNotIn("desk.tile", labels)


class ModeLarge(Mode):
    SIZE = (160, 50)


class Windows(DeskCase):
    def test_copy_goes_to_the_target(self):
        s = self.three()
        self.run_(s, "desk.pane")
        s.play(lambda s: s.pane.go(self.loc("a")))
        # the pane that was active before is the target
        self.assertEqual(self.at(s), (self.loc("a"), self.loc("a", "sub")))
        s.play(s.to("one.txt"), "F5", "ENTER")
        self.assertTrue(os.path.exists(self.path("a", "sub", "one.txt")))
        self.assertFalse(os.path.exists(self.path("b", "one.txt")))
        # another one by the key
        seen = set()
        while s.app.desk_mode.target.location != self.loc("b"):
            s.play("SHIFT_F9")
            self.assertNotIn(s.app.desk_mode.target, seen)
            seen.add(s.app.desk_mode.target)
        self.assertEqual(s.app.pane.location, self.loc("a"))
        s.play(s.to("two.txt"), "F6", "ENTER")
        self.assertTrue(os.path.exists(self.path("b", "two.txt")))
        self.assertFalse(os.path.exists(self.path("a", "two.txt")))

    def test_the_target_has_the_mark(self):
        s = self.three()
        self.run_(s, "desk.tile")
        marks = [w.child.pane.location for w in s.app.desk.wins if w.badge_text() == TARGET]
        self.assertEqual(marks, [self.loc("b")])
        self.assertIsNotNone(s.frames[-1].find(TARGET + " b"))
        s.play("TAB")
        self.assertEqual(self.at(s), (self.loc("b"), self.loc("a", "sub")))
        self.assertIsNotNone(s.frames[-1].find(TARGET + " sub"))
        # a window that is hidden is no target
        target = s.app.desk_mode.window_of(self.kinds(s, PaneWindow)[1])
        self.assertIs(target.child.pane, s.app.desk_mode.target)
        s.app.desk.close(target)
        s.play()
        self.assertEqual(s.app.desk_mode.target.location, self.loc("a"))

    def test_the_keys_of_the_locations_are_for_the_window_in_front(self):
        """Alt+F1 and Alt+F2 name no side here, wherever the window is and
        whichever is the target."""
        s = self.three()
        self.run_(s, "desk.tile")
        asked = []

        def menu(app, x, y, items):
            asked.append((x, y, any(it.get("location") for it in items)))
            return {"location": self.loc("b", "deep")}
        os.mkdir(self.path("b", "deep"))
        for name in (("a",), ("b",), ("a", "sub")):
            for key in ("ALT_F1", "ALT_F2"):
                with self.subTest(name=name, key=key):
                    pane = next(p for p in s.app.panes if p.location == self.loc(*name))
                    s.app.desk_mode.show(pane)
                    s.play()
                    win = s.app.desk.active()
                    self.assertIs(win.child.pane, pane)
                    was = [(p, p.location) for p in s.app.panes if p is not pane]
                    target, (x, y, w, h) = s.app.desk_mode.target, s.app.desk.rect(win)
                    del asked[:]
                    with mock.patch.object(nav, "popup_menu", menu):
                        s.play(key)
                    (mx, my, some), = asked
                    self.assertTrue(some and x <= mx < x + w and y <= my < y + h, (asked, x, y, w, h))
                    self.assertEqual(pane.location, self.loc("b", "deep"))
                    self.assertEqual([(p, p.location) for p in s.app.panes if p is not pane], was)
                    self.assertIs(s.app.pane, pane)
                    self.assertIs(s.app.desk_mode.target, target)
                    s.play(lambda s: s.pane.go(self.loc(*name)))

    def test_the_list_of_locations_as_it_is_drawn(self):
        """The keys and the entry of the Pane menu open the same list at the
        same place."""
        s = self.three()
        self.run_(s, "desk.tile")
        for key in ("ALT_F1", "ALT_F2"):
            s.play(key, s.shot, "ESCAPE")
        s.play(lambda s: s.app.post(s.app.run_action, "pane.places_here"), s.shot, "ESCAPE")
        one, two, three = [shot.text() for shot in s.shots[-3:]]
        self.assertNotEqual(one, s.frames[-1].text())
        self.assertEqual((one, one), (two, three))

    def test_what_names_the_keys_of_the_locations(self):
        s = self.screen()

        def said():
            rows = [(it["label"].strip(), it["hint"]) for name in s.app.menu_names()
                    for it in s.app.items_of(name) if str(it.get("action_id")).startswith("pane.places")]
            lines = [x for x in s.app._help_text(None, s.app) if "Location" in x and "Alt" in x]
            bar = [s.app.hotkeys.label_of(a) if a else "" for a in map(s.app.hotkeys.action_of, ("ALT_F1", "ALT_F2"))]
            return len(rows), [" ".join(x.split()) for x in lines], bar
        panels = said()
        self.assertEqual(panels, (4, ["Alt+F1 Location, left panel", "Alt+F2 Location, right panel"],
                                  ["Left", "Right"]))
        s.play("ALT_F9")
        self.assertEqual(said(), (1, ["Alt+F1, Alt+F2 Location"], ["Place", "Place"]))
        pane, = [it for it in s.app.items_of("pane") if it.get("action_id") == "pane.places_here"]
        self.assertEqual((pane["hint"], bool(pane.get("disabled"))), ("Alt+F1", False))
        s.play("ALT_F9")
        self.assertEqual(said(), panels)
        self.assertEqual(s.app.keymap.conflicts([PaneWindow, CommanderPanels]), [])

    def test_no_locations_in_front_of_another_window(self):
        """There is no Pane menu there, and the keys change no folder that is
        behind it."""
        s = self.desk()
        was = [p.location for p in s.app.panes]
        self.file_in_window(s, "one.txt")
        for front in (DocumentWindow, JobsWindow):
            if front is JobsWindow:
                self.run_(s, "desk.jobs")
            self.assertIsInstance(s.app.front, front)
            self.assertNotIn("pane", s.app.menu_names())
            with mock.patch.object(nav, "popup_menu") as menu:
                s.play("ALT_F1", "ALT_F2")
            menu.assert_not_called()
            self.assertFalse(s.app.run_action("pane.places_here"))
            self.assertEqual([p.location for p in s.app.panes], was)

    def test_a_target_that_is_covered_has_its_name_in_the_key_bar(self):
        s = self.three()
        self.run_(s, "desk.tile")
        self.assertEqual(s.app.desk_mode.aimed(), "")
        self.run_(s, "desk.maximise")
        self.assertEqual(s.app.desk_mode.target.location, self.loc("b"))
        self.assertIn(TARGET + " b", s.frames[-1].row(s.frames[-1].rows - 1))
        s.play("SHIFT_F9")
        self.assertIn(TARGET + " a", s.frames[-1].row(s.frames[-1].rows - 1))
        s.play(s.to(".."), "F5", "ESCAPE")
        self.run_(s, "desk.maximise")
        self.assertNotIn(TARGET, s.frames[-1].row(s.frames[-1].rows - 1))
        # a window that is hidden covers nothing
        desk = s.app.desk
        self.run_(s, "desk.maximise")
        self.assertIn(TARGET + " a", s.frames[-1].row(s.frames[-1].rows - 1))
        hidden = desk.wins[-1]
        self.assertTrue(hidden.maxed)
        desk.close(hidden)
        s.play()
        desk.wins.remove(hidden)
        desk.wins.append(hidden)
        s.play()
        self.assertNotIn(TARGET, s.frames[-1].row(s.frames[-1].rows - 1))
        s.play("ALT_F9")
        self.assertNotIn(TARGET, s.frames[-1].row(s.frames[-1].rows - 1))

    def test_delete_and_extract_on_the_desk(self):
        """They are for the active pane, and what is extracted goes to the
        target."""
        with zipfile.ZipFile(self.path("a", "sub", "z.zip"), "w") as z:
            z.writestr("in.txt", "x")
        self.file(os.path.join("a", "sub", "gone.txt"), 1)
        s = self.three()
        s.play("CTRL_R", s.to("z.zip"), "SHIFT_F2", "ENTER")
        s.until(lambda: os.path.exists(self.path("b", "in.txt")) or
                os.path.exists(self.path("b", "z", "in.txt")))
        s.play(s.to("gone.txt"), "SHIFT_DELETE", "LEFT", "ENTER")
        s.until(lambda: not os.path.exists(self.path("a", "sub", "gone.txt")))
        self.assertEqual(sorted(os.listdir(self.path("a"))), ["one.txt", "sub", "three.py", "two.txt"])
        self.assertTrue(os.path.exists(self.path("b", "other.txt")))

    def test_the_terminal_gets_smaller(self):
        """Windows that are off the new screen are moved into it, and all of
        them can be used."""
        s = self.three()
        self.run_(s, "desk.cascade")
        for w, h in ((40, 12), (20, 8), (100, 30)):
            with self.subTest(w=w, h=h):
                s.play(("RESIZE", w, h))
                s.play()
                desk = s.app.desk
                for win in desk.wins:
                    x, y, ww, wh = desk.rect(win)
                    self.assertTrue(0 <= x and x + ww <= max(w, 1) and desk.y <= y
                                    and y + wh <= desk.y + desk.h, (x, y, ww, wh))
                s.play("TAB", "TAB")
                self.assertEqual(self.at(s), (self.loc("a", "sub"), self.loc("b")))

    def test_without_a_target_the_folder_is_typed(self):
        s = self.desk()
        s.play("TAB")
        self.run_(s, "desk.close")
        self.assertEqual(self.at(s), (self.loc("a"), None))
        s.play(s.to("one.txt"), "F5", s.shot, "ENTER", "ESCAPE")
        self.assertIsNone(s.shots[-1].find(self.path("a") + os.sep + "one"))
        self.assertEqual(sorted(os.listdir(self.path("a"))), ["one.txt", "sub", "three.py", "two.txt"])
        s.play("F5", *self.path("b"), "ENTER")
        self.assertTrue(os.path.exists(self.path("b", "one.txt")))

    def test_the_command_line_follows_the_active_pane(self):
        s = self.three()
        s.play()
        self.assertIsNotNone(s.frames[-1].find("sub>") or s.frames[-1].find("sub$"))
        s.play("TAB")
        self.assertIsNotNone(s.frames[-1].find("b>") or s.frames[-1].find("b$"))
        self.type(s, self.logger() + " x", "ENTER")
        self.assertEqual(self.logged(s, 1)[0], [os.path.realpath(self.path("b")), "x"])

    def test_the_list_of_windows(self):
        s = self.three()
        self.file(os.path.join("a", "sub", "text.txt"), 5)
        s.play("CTRL_R", s.to("text.txt"), "F3")
        self.assertIsInstance(s.app.front, DocumentWindow)
        s.play("F12", s.shot, *"text.t", s.shot, "BACKSPACE", "ESCAPE")
        for name in ("text.txt", "File", "Folder"):
            self.assertIsNotNone(s.shots[0].find(name), name)
        self.assertIsNotNone(s.shots[1].find("Find: text.t"))
        self.assertIsNone(s.shots[1].find("Folder "))
        # what is typed finds the row, Enter shows the window
        s.play("F12", *(os.sep + "b"), "ENTER")
        self.assertEqual(s.app.pane.location, self.loc("b"))
        # Ins: the target; Del: close
        s.play("F12", *(os.sep + "a"), "END", "INSERT", "ESCAPE")
        self.assertEqual(s.app.desk_mode.target.location, self.loc("a"))
        s.play("F12", *"text.t", "DELETE", "ESCAPE")
        self.assertEqual(self.kinds(s, DocumentWindow), [])
        # nothing has the text: Enter does nothing
        s.play("F12", *"no such window", "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("no row"))

    def test_the_list_beside_the_panels(self):
        s = self.screen()
        s.play(s.to("one.txt"), "F3", "F12", s.shot, "DOWN", "ENTER")
        self.assertIsNotNone(s.shots[0].find("Panels"))
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(len(self.kinds(s, DocumentWindow)), 1)
        s.play("F12", *"one", "ENTER")
        self.assertIsInstance(s.app.front, DocumentWindow)

    def test_the_help(self):
        s = self.desk()
        said = "\n".join(s.app._help_text(None, s.app))
        for part in ("Shift+F9", "Alt+F9", "F12", "before its title"):
            self.assertIn(part, said)
        s.play("ALT_F9")
        said = "\n".join(s.app._help_text(None, s.app))
        self.assertNotIn("Shift+F9", said)
        self.assertNotIn("before its title", said)

    def test_places(self):
        s = self.three()
        desk = s.app.desk
        self.run_(s, "desk.tile")
        rects = [desk.rect(w) for w in desk.wins]
        self.assertEqual(sum(w * h for _x, _y, w, h in rects), desk.work()[2] * desk.work()[3])
        self.run_(s, "desk.cascade")
        self.assertEqual(len({(w.x, w.y) for w in desk.wins}), 3)
        self.run_(s, "desk.maximise")
        self.assertTrue(desk.active().maxed)
        self.assertFalse(s.app.run_action("desk.move"))
        self.run_(s, "desk.maximise")
        win, x = desk.active(), desk.active().x
        self.run_(s, "desk.move")
        cursor = s.cursor()
        s.play("RIGHT", "RIGHT", "ENTER")
        self.assertGreater(win.x, x)
        self.assertEqual(s.cursor(), cursor)            # the keys were for the window
        self.run_(s, "desk.minimise")
        self.assertFalse(win.open)
        order = desk.active()
        self.run_(s, "desk.next")
        self.assertIsNot(desk.active(), order)

    def test_rows_nobody_saw(self):
        """A key that comes before a covered window was drawn does nothing in
        it."""
        s = self.desk()
        self.run_(s, "desk.maximise")
        s.play(lambda s: s.app.desk_mode.target.list.set_cursor_name("other.txt"))
        s.run([["TAB", "F3"]], max_ticks=2)
        s.play()
        self.assertEqual(self.at(s)[0], self.loc("b"))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(self.kinds(s, DocumentWindow), [])
        s.play("INSERT")
        self.assertEqual(len(s.marked()), 1)
        # one that is covered in part was drawn, but not seen
        s.play("TAB")
        win = s.app.desk.active()
        self.assertEqual(self.at(s)[0], self.loc("a"))
        win.maxed, win.x, win.w = False, 0, s.app.desk.work()[2] - 2
        s.play()
        s.run([["TAB", "F3"]], max_ticks=2)
        s.play()
        self.assertEqual(self.at(s)[0], self.loc("b"))
        self.assertEqual(self.kinds(s, DocumentWindow), [])

    def test_the_jobs_window(self):
        s = self.desk()
        self.run_(s, "desk.jobs")
        jobs = s.app.front
        self.assertIsInstance(jobs, JobsWindow)
        self.assertIsNotNone(s.frames[-1].find("(empty)"))
        self.assertIn("window", s.app.menu_names())
        s.play("ENTER", "p", "DELETE", "l")
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play(s.to("one.txt"), "F5", "ENTER")
        self.run_(s, "desk.jobs")
        self.assertIs(s.app.front, jobs)                # there is one
        self.assertEqual(len(s.app.board.entries), 1)
        s.play("l", s.shot, "ESCAPE", "DELETE")
        self.assertIsNotNone(s.shots[-1].find("Log"))
        self.assertEqual(s.app.board.entries, [])
        self.run_(s, "desk.close")
        self.assertEqual(self.kinds(s, JobsWindow), [])

    def test_a_window_that_goes_before_its_job_ends(self):
        s = self.three()
        s.play("TAB", "CTRL_PGUP", s.to("a"), "ENTER", s.to("one.txt"), "INSERT")
        pane, given = s.app.pane, {}
        with mock.patch.object(s.app.board, "submit", lambda *a, **kw: given.update(kw, args=a)):
            s.play("F5", "ENTER")
        self.run_(s, "desk.close")
        self.assertNotIn(pane, s.app.panes)
        self.assertNotIn(pane, s.app.pump._sources)
        args = given.pop("args")
        s.play(lambda s: s.app.board.submit(*args, **given))
        self.assertTrue(os.path.exists(self.path("a", "sub", "one.txt")))
        self.assertEqual(s.app.board.entries[-1].job.state, "done")
        self.assertIsNone(s.app.last_error if hasattr(s.app, "last_error") else None)

    def test_a_name_in_a_title(self):
        """Titles, the taskbar and the list of windows are safe to draw."""
        name = "x\u202ey&z" if WINDOWS else "x\u202e\x1b[31my&z"
        self.folder(os.path.join("a", name))
        self.file(os.path.join("a", name + ".txt"), 3)
        s = self.desk()
        s.play("CTRL_R", s.to(name), "ENTER", "F12", s.shot, "ESCAPE")
        s.play("CTRL_PGUP", s.to(name + ".txt"), "F3", "F12", s.shot, "ESCAPE", s.shot)
        for frame in s.shots + s.frames[-2:]:
            said = text_of(frame)
            self.assertNotIn("\u202e", said)
            self.assertNotIn("\x1b", said)
            self.assertIsNotNone(frame.find("\\u202e"))
            self.assertIn("y&z", said)


class WindowsLarge(Windows):
    SIZE = (160, 50)


def text_of(frame):
    return "\n".join(frame.row(y) for y in range(frame.rows))


#: A program that has read what is in ``PROMPT``: it writes a prompt with the
#: folder of its first argument, says that by a file and waits for an Enter.
FAKE = """import os, sys
mark = os.environ["PROMPT"].replace("$e", chr(27)).replace("$p", sys.argv[1])
sys.stdout.write(chr(13) + chr(10) + mark)
sys.stdout.flush()
open(sys.argv[2], "w").close()
input()
"""


class Sessions(DeskCase):
    def session(self, s):
        self.run_(s, "desk.session")
        win = s.app.front
        self.assertIsInstance(win, SessionWindow)
        return win

    def idle(self, s, win):
        s.until(lambda: win.runner.state == "idle")

    def test_a_shell_in_the_folder(self):
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        self.type(s, self.logger() + " x", "ENTER")
        self.assertEqual(self.logged(s, 1)[0], [os.path.realpath(self.path("a")), "x"])
        self.idle(s, win)
        self.type(s, "exit", "ENTER")
        s.until(lambda: not win.runner.running)
        s.play()
        self.assertIsNotNone(s.frames[-1].find("(ended)"))
        s.play("ENTER")
        self.assertEqual(self.kinds(s, SessionWindow), [])
        self.assertIsNone(s.app.console.term)           # the shell behind the panels is another

    @unittest.skipUnless(WINDOWS, "the word of the prompt is in no environment there")
    def test_a_program_that_writes_a_prompt_is_not_the_shell(self):
        with open(self.path("fake.py"), "w") as f:
            f.write(FAKE)
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        here = win.at()
        self.assertEqual(here, self.loc("a"))
        self.type(s, '"%s" "%s" "%s" "%s"' % (sys.executable, self.path("fake.py"), self.path("b"),
                                              self.path("ready")), "ENTER")
        s.until(lambda: os.path.exists(self.path("ready")))
        end = time.monotonic() + 1.5            # more than any prompt has to wait
        while time.monotonic() < end:
            s.play()
            self.assertEqual((win.runner.state, win.runner.doing, win.at()), ("busy", "program", here))
            time.sleep(0.02)
        self.assertEqual(win.runner.prompt.said, self.path("b"))     # it did come
        s.play("ENTER")
        s.until(lambda: win.runner.term.alone())
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            s.play()
            self.assertEqual(win.at(), here)
            time.sleep(0.02)

    @unittest.skipUnless(WINDOWS, "the word of the prompt is in no environment there")
    def test_a_program_that_writes_the_first_prompt(self):
        """Something the start of cmd runs writes the mark before cmd does,
        and the terminal got another size before that: the screen Windows
        writes for it does not make a prompt out of it."""
        with open(self.path("fake.py"), "w") as f:
            f.write(FAKE)
        s = self.desk()
        real = shells.CmdShell.argv
        with mock.patch.object(shells.CmdShell, "argv", lambda shell, start=None: real(shell, start) + [
                "/k", sys.executable, self.path("fake.py"), self.path("b"), self.path("ready")]):
            win = self.session(s)
        run, here = win.runner, self.loc("a")
        sizes = []
        for size in ((70, 9), (60, 12), (run.term.view.w, run.term.view.h)):
            run.term.resize(*size)
            sizes.append(run.prompt.count)
        self.assertEqual(sizes, [0, 0, 0])      # none of them came after a mark
        s.until(lambda: os.path.exists(self.path("ready")) and run.prompt.count)
        self.assertEqual(run.prompt.said, self.path("b"))
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            s.play()
            self.assertEqual((run.state, run.doing, win.at()), ("busy", "program", here))
            time.sleep(0.02)
        s.play("ENTER")                         # it ends, and cmd writes its own
        s.until(lambda: run.prompt.count > 1 and run.term.alone())
        self.assertEqual(win.at(), here)

    @unittest.skipUnless(WINDOWS, "a job object")
    def test_a_window_with_a_program_in_the_background(self):
        """It is at work until that one ends, and then as before."""
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        code = "import os,time\nwhile not os.path.exists(%r): time.sleep(0.02)" % self.path("end")
        with open(self.path("wait.py"), "w") as f:
            f.write(code)
        self.type(s, 'start "" /b "%s" "%s"' % (sys.executable, self.path("wait.py")), "ENTER")
        s.until(lambda: win.runner.prompt.count > 1)
        time.sleep(0.6)                         # more than a prompt has to wait
        self.assertEqual((win.runner.state, win.at()), ("busy", self.loc("a")))
        self.file("end")
        self.idle(s, win)
        self.type(s, "cd sub", "ENTER")
        s.until(lambda: win.runner.prompt.count > 2)
        self.idle(s, win)
        self.assertEqual(win.at(), self.loc("a", "sub"))

    @unittest.skipUnless(WINDOWS, "a job object")
    def test_a_mark_that_comes_while_the_shell_is_not_alone(self):
        """Given to the terminal as if a program had written it."""
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        run, here, there = win.runner, win.at(), self.path("b")
        token = re.search("B\\];([0-9a-f]+)", run.prompt._mark).group(1)
        self.assertEqual(here, self.loc("a"))
        with mock.patch.object(type(run.term), "alone", lambda term: False):
            for _n in range(2):
                run.term.view.source.vt.feed(("\r\n>\x1b]133;B;%s;%s\x07" % (token, there)).encode())
                run.prompt.last -= 1000.0       # and that is long ago
                self.assertEqual((run.prompt.said, run.state, run.doing, win.at()),
                                 (there, "busy", "program", here))

    @unittest.skipUnless(WINDOWS, "a job object")
    def test_who_is_asked_whether_the_shell_is_alone(self):
        s = self.screen()
        s.play(lambda s: s.app.console.start(s.left))
        s.until(lambda: s.app.console.state == "idle")
        s.play("ALT_F9")
        win = self.session(s)
        self.idle(s, win)
        for said in (False, None):
            with self.subTest(said=said), \
                    mock.patch.object(type(win.runner.term), "alone", lambda term, said=said: said):
                self.assertEqual((win.runner.state, win.runner.prompt.look()), ("busy", None))
                # a window program that was started there holds no command back
                self.assertEqual(s.app.console.state, "idle")

    def test_the_keys_are_those_of_the_program(self):
        s = self.desk()
        win = self.session(s)
        got = []
        win.view.on_key = lambda key, app: got.append(key) or True
        keys = ["F1", "F5", "F6", "F8", "F9", "F10", "F11", "TAB", "ALT_F9", "SHIFT_F9",
                "SHIFT_F12", "CTRL_O", "CTRL_C", "CTRL_Q", "1", "2", "LEFT", "SHIFT_LEFT", "ESCAPE",
                "ENTER", "CTRL_W", "CTRL_SHIFT_P", "ALT_w"]
        s.play(*keys)
        self.assertEqual(got, keys)
        self.assertIs(s.app.front, win)
        s.play("F12", "ESCAPE")                         # the one way out
        self.assertEqual(got, keys)
        s.play("F12", *(os.sep + "b"), "ENTER")
        self.assertEqual(s.app.pane.location, self.loc("b"))

    def test_no_desk_key_in_a_pane(self):
        """The keys console_ui has for windows are those of the panel here."""
        s = self.desk()
        window, at = s.app.desk.active(), None
        at = (window.x, window.y, window.w, window.h)
        s.play("RIGHT", "SHIFT_RIGHT", "LEFT", "2", "BACKSPACE", "F6", "ESCAPE", "F8", "ESCAPE")
        self.assertIs(s.app.desk.active(), window)
        self.assertEqual((window.x, window.y, window.w, window.h, window.open), at + (True,))

    def test_a_program_at_work_asks(self):
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        self.type(s, self.waiting(), "ENTER")
        s.until(lambda: s.frames[-1].find("waiting") is not None)
        self.assertTrue(win.runner.busy)
        s.play(lambda s: s.app.post(s.app.run_action, "desk.close"), s.shot, "ENTER")      # No
        self.assertIsNotNone(s.shots[-1].find("this shell"))
        self.assertIs(s.app.front, win)
        # so does the end of ConNAV, once for all of them
        other = self.session_beside(s, win)
        self.assertIn(_console.may_leave, s.app.quit_hooks)
        said = []

        def leave(s):
            s.app.post(lambda: said.append(_console.may_leave(s.app)))
        s.play(leave, s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("2 shells"))
        s.play(leave, "LEFT", "ENTER")
        self.assertEqual(said, [False, True])           # one question each time
        # and with a yes the window goes
        s.play(lambda s: s.app.post(s.app.run_action, "desk.close"), "LEFT", "ENTER")
        self.assertNotIn(other, self.kinds(s, SessionWindow))
        self.assertFalse(other.runner.running)

    def session_beside(self, s, win):
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play()
        other = self.session(s)
        self.assertIsNot(other, win)
        self.idle(s, other)
        self.type(s, self.waiting(), "ENTER")
        s.until(lambda: other.runner.busy)
        return other

    def test_one_that_does_nothing_goes_at_once(self):
        s = self.desk()
        win = self.session(s)
        self.idle(s, win)
        self.run_(s, "desk.close")
        self.assertIsNone(s.app.overlay)
        self.assertEqual(self.kinds(s, SessionWindow), [])
        self.assertFalse(win.runner.running)

    @unittest.skipUnless(WINDOWS, "a folder a shell is in can be removed elsewhere")
    def test_the_folder_of_a_shell_window(self):
        """The question of a job names the window that is in the way."""
        s = self.desk()
        s.play(s.to("sub"), "ENTER")
        win = self.session(s)
        self.idle(s, win)
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play("CTRL_PGUP", s.to("sub"))
        s.app.board.BOX_AFTER = 0
        s.play("SHIFT_F6", *["BACKSPACE"] * 3, *"new", "ENTER",
               s.when(lambda: s.app.board.entries and s.app.overlay is not None
                      and s.app.board.entries[-1].job.question is not None), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("The shell in a window"))

    def test_more_shells_than_a_layout_opens(self):
        """The user may open as many as he likes; a layout opens some of them,
        and says that others are left out."""
        s = self.desk()
        with mock.patch.object(s.app.window_kinds["session"], "most", 2):
            for _ in range(3):
                self.session(s)
            self.assertEqual(len(self.kinds(s, SessionWindow)), 3)
            kept = s.app.desk_mode.layout()
        self.assertEqual(sum(w["kind"] == "session" for w in kept["windows"].values()), 3)
        for win in self.kinds(s, SessionWindow):
            s.until(lambda: win.runner.state == "idle")
        with mock.patch.object(s.app.window_kinds["session"], "most", 2):
            s.app.layouts.open(layouts.read(kept))
            s.until(lambda: len(self.kinds(s, SessionWindow)) == 2)
        self.said(s, "Not opened again: Shell")

    def test_a_held_folder_gives_a_shell_at_home(self):
        self.screen()
        self.counting(self.loc("a"))
        s = self.again()
        s.play("ALT_F9")
        self.assertTrue(s.app.pane.held)
        win = self.session(s)
        self.assertEqual(win.folder, core.loc_local(self.path("home")))
        self.idle(s, win)
        self.type(s, self.logger() + " x", "ENTER")
        self.assertEqual(self.logged(s, 1)[0][0], os.path.realpath(self.path("home")))

    @unittest.skipIf(WINDOWS, "conmux runs elsewhere")
    def test_a_conmux_session(self):
        """The program is found in PATH and gets the names as arguments."""
        os.mkdir(self.path("bin"))
        prog = self.path("bin", "conmux")
        with open(prog, "w") as f:
            f.write("#!/bin/sh\necho got \"$*\"\nread x\n")
        os.chmod(prog, 0o755)
        s = self.desk()
        with mock.patch.dict(os.environ, PATH=self.path("bin") + ":" + os.environ["PATH"]):
            self.ask(s, "work/main")
            s.until(lambda: s.frames[-1].find("got attach -L work -t main --no-status") is not None)
            self.assertFalse(s.app.front.runner.busy)
            self.run_(s, "desk.close")
            for bad in ("../x", "x/..", "./x", "x/.", "a\\b", "/", "-x", "-a/x", "a b", "$(x)", "a/b/c;d", "x" * 65):
                self.ask(s, bad)
                self.said(s, "No name of a conmux session")
                self.assertEqual(self.kinds(s, SessionWindow), [])
            # a server alone: it is asked for its sessions, and names none
            s.app._toasts.clear()
            s.play(lambda s: s.app.post(s.app.run_action, "desk.conmux"), *"x/", "ENTER", s.shot,
                   "y", "ENTER")
            self.assertIsNotNone(s.shots[-1].find("No session runs on the conmux server x"))
            s.until(lambda: s.frames[-1].find("got attach -L x -t y --no-status") is not None)
            self.run_(s, "desk.close")
        with mock.patch.dict(os.environ, PATH=self.path("b")):
            s.app._toasts.clear()
            s.play(lambda s: s.app.post(s.app.run_action, "desk.conmux"))   # before any name
        self.said(s, "no program conmux")
        self.assertEqual((self.kinds(s, SessionWindow), s.app.overlay), ([], None))

    def ask(self, s, name):
        s.app._toasts.clear()
        s.play(lambda s: s.app.post(s.app.run_action, "desk.conmux"), *name, "ENTER")

    @unittest.skipIf(WINDOWS, "conmux runs elsewhere")
    def test_the_conmux_sessions_that_run(self):
        """The sessions the program names are there to pick from."""
        os.mkdir(self.path("bin"))
        prog = self.path("bin", "conmux")
        with open(prog, "w") as f:
            f.write("#!/bin/sh\n"
                    'if [ "$1" = ls ]; then\n'
                    '  [ "$*" = "ls -L default --json" ] || exit 1\n'
                    "  echo '[{\"name\": \"main\", \"windows\": 2, \"attached\": true},"
                    " {\"name\": \"side\", \"windows\": 1, \"attached\": false}, {\"name\": \"-x\"}]'\n"
                    "  exit 0\n"
                    "fi\n"
                    'echo got "$*"\nread x\n')
        os.chmod(prog, 0o755)
        s = self.desk()

        def ask(*keys):
            s.play(lambda s: s.app.post(s.app.run_action, "desk.conmux"), s.shot, *keys)
            return s.shots[-1]

        with mock.patch.dict(os.environ, PATH=self.path("bin") + ":" + os.environ["PATH"]):
            shot = ask("DOWN", "ENTER")
            for row in ("main  windows: 2, attached", "side  windows: 1", "Another name"):
                self.assertIsNotNone(shot.find(row), shot.text())
            self.assertIsNone(shot.find("-x"), shot.text())
            self.assertIsNone(shot.find("side  windows: 1,"), shot.text())
            s.until(lambda: s.frames[-1].find("got attach -L default -t side --no-status") is not None)
            self.run_(s, "desk.close")
            # the last row: the box for a name, also of another server
            ask("END", "ENTER", *"work/x", "ENTER")
            s.until(lambda: s.frames[-1].find("got attach -L work -t x --no-status") is not None)
            self.run_(s, "desk.close")
            # Escape: nothing was opened
            ask("ESCAPE")
            self.assertEqual((self.kinds(s, SessionWindow), s.app.overlay), ([], None))
            ask("END", "ENTER", "ESCAPE")
            self.assertEqual((self.kinds(s, SessionWindow), s.app.overlay), ([], None))


class ConmuxAnswer(unittest.TestCase):
    """What ``conmux ls --json`` wrote, as ConNAV reads it."""

    def test_sessions(self):
        said = json.dumps([{"id": 1, "name": "main", "windows": 2, "attached": True, "created": 5},
                           {"name": "w.2-x", "windows": 1, "attached": False}]).encode()
        self.assertEqual(deskmode.sessions_of(said), [("main", 2, True), ("w.2-x", 1, False)])

    def test_junk(self):
        for said in (b"", b"no sessions\n", b"\xff\xfe", b"{}", b'"main"', b"[" * 5000,
                     b'[1, null, [], "main"]', b'{"name": "main"}', None):
            self.assertEqual(deskmode.sessions_of(said), [], said)
        mixed = [{"name": name} for name in ("ok", "-x", "..", "a b", "a/b", "$(x)", "x" * 65, 7,
                                             None, "\u00e9", "")]
        mixed += [{"windows": 3}, {"name": "two", "windows": True, "attached": 1},
                  {"name": "three", "windows": "4"}, {"name": "four", "windows": -1}]
        self.assertEqual(deskmode.sessions_of(json.dumps(mixed).encode()),
                         [("ok", 0, False), ("two", 0, True), ("three", 0, False),
                          ("four", 0, False)])
        many = json.dumps([{"name": "s%d" % n} for n in range(deskmode.LISTED + 300)]).encode()
        self.assertEqual(len(deskmode.sessions_of(many)), deskmode.LISTED)

    def test_how_the_program_is_asked(self):
        """By its arguments, with no shell between; its answer and its time
        have an end."""
        show = [sys.executable, "-c", "import sys; sys.stdout.write(repr(sys.argv[1:]))"]
        self.assertEqual(programs.answer(show + ["a b", "$X;", "-L"], 1000, 30),
                         (b"['a b', '$X;', '-L']", True, 0))
        fails = [sys.executable, "-c", "import sys; sys.stderr.write('no'); sys.exit(1)"]
        self.assertEqual(programs.answer(fails, 1000, 30), (b"", True, 1))
        got = programs.answer([sys.executable, "-c", "print(5 * chr(120) * 100000)"], 1000, 30)
        self.assertEqual(got[:2], (b"x" * 1000, False))
        slow = [sys.executable, "-c", "import time; print(1, flush=True); time.sleep(60)"]
        got = programs.answer(slow, 1000, 1.5)
        self.assertEqual((got[0].strip(), got[1]), (b"1", False))
        self.assertRaises(OSError, programs.answer, [os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "no-such-program")], 1000, 30)


class SessionsLarge(Sessions):
    SIZE = (160, 50)


class Kept(DeskCase):
    def last(self):
        return state.load("layouts")["last"]

    def test_the_desk_of_the_last_time(self):
        s = self.three()
        self.run_(s, "desk.tile")
        s.play("TAB", "SHIFT_F9")
        self.assertEqual(self.at(s), (self.loc("b"), self.loc("a")))
        active = s.app.desk.active()
        self.run_(s, "desk.jobs")
        s.app.desk.lift(active)
        places = {(w.child.title_text(), s.app.desk.rect(w)) for w in s.app.desk.wins}
        self.keep(s)
        again = self.again()
        self.assertTrue(again.app.desk_mode.on)
        self.assertEqual(self.at(again), (self.loc("b"), self.loc("a")))
        self.assertEqual({(w.child.title_text(), again.app.desk.rect(w))
                          for w in again.app.desk.wins}, places)
        self.assertEqual(len(again.app.panes), 3)
        self.assertEqual(again.names(), ["..", "other.txt"])
        # and with the panels at the end it begins with them
        again.play("ALT_F9")
        self.keep(again)
        self.assertIsNone(self.last())
        self.assertFalse(self.again().app.desk_mode.on)

    def test_a_folder_of_the_command_line(self):
        self.keep(self.three())
        s = self.again(self.loc("a"))
        self.assertEqual(self.at(s), (self.loc("a"), self.loc("b")))
        self.assertEqual(len(s.app.panes), 3)

    def test_a_folder_of_the_command_line_with_a_link_behind_it(self):
        """The text named ``b/Y``, and not the link ``a/sub`` it leads to."""
        self.keep(self.three())
        if not self.link(self.path("a", "sub"), os.path.join("b", "Y"), True):
            self.skipTest("no symbolic links here")
        eng = self.counting()
        eng.away.add(self.loc("a", "sub"))
        s = Screen(self.SIZE, self.loc("b", "Y"))
        self.addCleanup(s.app.close)
        s.play(s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("is a link that leads to a"), s.shots[-1].text())
        self.assertIsNotNone(s.shots[-1].find(eng.HELD))
        self.assertEqual([p.held for p in s.app.panes if p.location == self.loc("b", "Y")], [True])
        self.assertEqual((self.at(s)[0], s.app.allowed), (self.loc("b", "Y"), set()))
        self.assertNotIn(self.loc("b", "Y"), eng.listed)

    def test_begin_with_a_desk(self):
        s = self.screen(self.loc("a"), self.loc("b"), desk=True)
        self.assertTrue(s.app.desk_mode.on)
        self.assertEqual(self.at(s), (self.loc("a"), self.loc("b")))

    def test_what_is_away_is_not_looked_up(self):
        s = self.three()
        s.play(s.to(".."))
        self.keep(s)
        eng = self.counting(self.loc("a"))
        again = self.again()
        held = [p.location for p in again.app.panes if p.held]
        self.assertEqual(sorted(held), [self.loc("a"), self.loc("a", "sub")])
        self.assertEqual([x for x in eng.listed + [x for x, _f in eng.looked]
                          if x.startswith(self.loc("a"))], [])
        self.assertIn("other.txt", again.names(again.app.desk_mode.target))

    def test_files(self):
        """A plain file comes back; one that is gone, a folder and a file on a
        server do not, and a message names them."""
        self.file(os.path.join("b", "gone.txt"), 3)
        s = self.desk()
        for side, name in (("a", "one.txt"), ("a", "two.txt"), ("b", "gone.txt")):
            s.app.desk_mode.show(next(p for p in s.app.panes if p.location == self.loc(side)))
            s.play("CTRL_R")
            self.file_in_window(s, name)
        s.app.desk_mode.show(s.app.desk_mode.active)
        self.keep(s)
        os.remove(self.path("b", "gone.txt"))
        os.remove(self.path("a", "two.txt"))
        os.mkdir(self.path("a", "two.txt"))
        again = self.again()
        self.assertEqual([w.location for w in self.kinds(again, DocumentWindow)],
                         [self.loc("a", "one.txt")])
        self.said(again, "Not opened again:")
        self.said(again, "gone.txt")
        self.said(again, "two.txt")
        self.assertIsNotNone(again.app.pane)
        # nothing of a folder on a server is touched
        eng = self.counting(self.loc("a"))
        third = self.again()
        self.assertEqual(self.kinds(third, DocumentWindow), [])
        self.assertEqual([x for x in eng.listed + [x for x, _f in eng.looked]
                          if x.startswith(self.loc("a"))], [])

    def test_a_shell_comes_back_without_a_command(self):
        s = self.desk()
        self.run_(s, "desk.session")
        win = s.app.front
        s.until(lambda: win.runner.state == "idle")
        self.assertEqual(win.at(), self.loc("a"))
        self.keep(s)
        self.assertNotIn("argv", json.dumps(self.last()))
        for network, at in (((), "a"), ((self.loc("a"),), "home")):
            with self.subTest(at=at):
                eng = self.counting(*network)
                again = self.again()
                win, = self.kinds(again, SessionWindow)
                # it does not come before the pane: a key typed now is not for it
                self.assertIsNotNone(again.app.pane)
                sent = []
                write = win.runner.term.write
                win.runner.term.write = lambda data: sent.append(data) or write(data)
                again.until(lambda: win.runner.state == "idle")
                self.assertEqual(sent, [])
                self.assertEqual(win.folder, core.loc_local(self.path(at)))
                self.assertEqual(os.path.realpath(core.loc_path(win.at())),
                                 os.path.realpath(self.path(at)))
                if network:
                    self.assertEqual([x for x, _f in eng.looked if x.startswith(self.loc("a"))], [])
                again.app.close()

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_a_link_that_leads_away(self):
        if not self.link("\\\\.\\connav-none\\x", os.path.join("a", "away"), True):
            self.skipTest("no symbolic links here")
        at = self.loc("a", "away")
        self.store([("p", "pane", {"tabs": [{"location": at}], "tab": 0}),
                    ("s", "session", {"folder": at}),
                    ("f", "file", {"location": core.loc_join(at, "x.txt")})])
        eng = self.counting()
        s = self.again()
        self.assertTrue(s.app.pane.held)
        win, = self.kinds(s, SessionWindow)
        self.assertEqual(win.folder, core.loc_local(self.path("home")))
        self.assertEqual(self.kinds(s, DocumentWindow), [])
        self.said(s, "x.txt")
        self.assertEqual([x for x in eng.listed if x.startswith(at)], [])
        self.assertEqual([x for x in eng.reached if x.startswith(at)], [])

    def test_a_layout_does_not_say_yes_to_a_link_behind_a_folder(self):
        """``b/Y`` leads to ``a/L``, and that one away. Nobody is asked at the
        start; the panel waits, and its question names ``a/L``."""
        self.folder(os.path.join("a", "L"))
        self.file(os.path.join("a", "L", "x.txt"), 1)
        if not self.link(self.path("a", "L"), os.path.join("b", "Y"), True):
            self.skipTest("no symbolic links here")
        at, met = self.loc("b", "Y"), self.loc("a", "L")
        self.store([("p", "pane", {"tabs": [{"location": at}], "tab": 0}),
                    ("s", "session", {"folder": at}),
                    ("f", "file", {"location": core.loc_join(at, "x.txt")})])
        eng = self.counting()
        eng.away.add(met)
        s = self.again()
        self.assertIsNone(s.app.overlay)
        self.assertEqual((s.app.pane.held, s.app.allowed), (True, set()))
        win, = self.kinds(s, SessionWindow)
        self.assertEqual(win.folder, core.loc_local(self.path("home")))
        self.assertEqual(self.kinds(s, DocumentWindow), [])
        self.said(s, "x.txt")
        self.assertEqual([x for x in eng.listed + eng.reached
                          if x.startswith((at, met + os.sep))], [])
        s.app.desk_mode.show(s.app.pane)
        s.play("ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("is a link that leads to a"), s.shots[-1].text())
        self.assertIsNotNone(s.shots[-1].find(eng.HELD), s.shots[-1].text())
        self.assertEqual((s.app.pane.held, s.app.allowed), (True, set()))

    def test_an_end_before_all_windows_are_there(self):
        """The layout in the file has more windows than the screen."""
        self.keep(self.three())
        was = self.last()
        s = self.again()
        s.app.layouts.pending = object()
        self.run_(s, "desk.close")
        self.assertFalse(s.app.run_action("layout.save"))
        self.keep(s)
        self.assertEqual(self.last(), was)

    def test_limits_of_a_layout(self):
        pane = {"tabs": [{"location": self.loc("b")}] * 1000, "tab": 0}
        self.store([("p", "pane", pane)])
        s = self.again()
        self.assertEqual(len(s.app.pane.tabs), s.app.MOST_TABS)
        many = self.store([("w%d" % i, "jobs", {}) for i in range(1000)])
        got = layouts.read(many)
        self.assertEqual((len(got.windows), got.more), (layouts.MOST, 1000 - layouts.MOST))
        self.assertEqual(len(got.desk["windows"]), layouts.MOST)

    def test_a_hidden_window_stays_hidden(self):
        """Also when the window in front was none with a pane."""
        s = self.three()
        shown = s.app.pane.location
        s.app.desk.close(s.app.desk_mode.window_of(self.kinds(s, PaneWindow)[-1]))
        self.run_(s, "desk.jobs")
        self.keep(s)
        again = self.again()
        self.assertEqual(sorted(w.child.pane.location for w in again.app.desk.wins
                                if isinstance(w.child, PaneWindow) and not w.open), [self.loc("a")])
        self.assertEqual(again.app.pane.location, shown)
        self.assertEqual(len(self.kinds(again, JobsWindow)), 1)

    # ---- layouts with a name -----------------------------------------------------------
    def store(self, windows, name=None, **more):
        """A layout of ``(key, kind, state)``, as the last one or as ``name``."""
        desk = {"version": 1, "windows": [
            {"key": key, "x": 2 * i, "y": i, "w": 40, "h": 12, "open": True, "maxed": False}
            for i, (key, _kind, _state) in enumerate(windows)]}
        layout = {"version": 1, "desk": desk, "target": None,
                  "windows": {key: {"kind": kind, "state": kept} for key, kind, kept in windows}}
        layout.update(more)
        data = {"version": 1, "last": None if name else layout,
                "named": {name: layout} if name else {}}
        self.assertIsNone(state.save("layouts", data))
        return layout

    def named(self, s, action, *keys):
        s.app._toasts.clear()
        s.play(lambda s: s.app.post(s.app.run_action, action), *keys)

    def test_save_and_open(self):
        s = self.three()
        self.named(s, "layout.save", *"work", "ENTER")
        self.said(s, "work saved")
        self.assertEqual(list(layouts.named(layouts.load())), ["work"])
        self.run_(s, "desk.close")
        s.play("ALT_F9")
        self.named(s, "layout.load", "ENTER")
        self.assertTrue(s.app.desk_mode.on)
        self.assertEqual(self.at(s), (self.loc("a", "sub"), self.loc("b")))
        self.assertEqual(len(s.app.panes), 3)
        self.assertEqual(len(self.kinds(s, PaneWindow)), 3)
        # the name again: No keeps the old one
        before = layouts.named(layouts.load())
        s.play("ALT_F9")
        self.named(s, "layout.load", "ENTER")
        self.run_(s, "desk.close")
        self.named(s, "layout.save", *"work", "ENTER", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("Replace it?"))
        self.assertEqual(layouts.named(layouts.load()), before)
        self.named(s, "layout.save", *"work", "ENTER", "LEFT", "ENTER")
        self.assertEqual(len(layouts.named(layouts.load())["work"]["windows"]), 2)
        self.named(s, "layout.save", *"  ", "ENTER")
        self.assertEqual(list(layouts.named(layouts.load())), ["work"])
        # a start with it, whatever the last run ended with
        s.play("ALT_F9")
        self.keep(s)
        again = self.again(layout="work")
        self.assertTrue(again.app.desk_mode.on)
        self.named(again, "layout.load", "DELETE", "LEFT", "ENTER")
        self.assertEqual(layouts.named(layouts.load()), {})

    def test_a_layout_without_a_folder_window(self):
        """The window that stays is the one there was: its folder is not
        listed again, and one that became a link that leads away meanwhile is
        not entered as if somebody had typed it."""
        self.store([("j", "jobs", {})], "none")
        self.folder(os.path.join("a", "x"))
        eng = self.counting()
        s = self.desk()
        s.play(lambda s: s.app.pane.go(self.loc("a", "x")))
        self.assertEqual(s.app.pane.location, self.loc("a", "x"))
        pane = s.app.pane
        self.run_(s, "desk.close") if s.app.panes[0] is not pane else None
        os.rmdir(self.path("a", "x"))
        self.device_link("a", "x")
        for held in (False, True):
            with self.subTest(held=held):
                if held:
                    # as after a folder of the command line that could not be read
                    pane._hold(mock.Mock(tab=pane.tab_index, step=None,
                                         location=pane.location), "x")
                    self.assertEqual((pane.held, pane.tab.stored), (True, False))
                del eng.listed[:], eng.reached[:], eng.looked[:]
                before = pane.source
                self.named(s, "layout.load", "ENTER")
                self.assertEqual(s.app.panes, [pane])
                self.assertIs(pane.source, before)
                self.assertEqual((eng.listed, eng.reached, eng.looked), ([], [], []))

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_a_held_folder_behind_a_link_stays_held(self):
        """The folder became a link that leads away; no layout says yes to it."""
        self.store([("j", "jobs", {})], "none")
        self.folder(os.path.join("b", "x"))
        s = self.screen(self.loc("a"), self.loc("b", "x"))
        os.rmdir(self.path("b", "x"))
        self.device_link("b", "x")
        s.play("TAB", "CTRL_R", "ESCAPE")
        s.play("ALT_F9")
        pane = s.app.pane
        self.assertEqual(pane.location, self.loc("b", "x"))
        with mock.patch.object(pane, "go", side_effect=AssertionError("went")):
            self.named(s, "layout.load", "ENTER")
        self.assertEqual(s.app.allowed, set())
        self.assertIsNone(s.app.overlay)

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_the_folder_connav_is_started_in(self):
        """Nobody typed it for ConNAV: it is no yes to a link on its way."""
        self.device_link("a", "away")
        eng = self.counting()
        with mock.patch.object(os, "getcwd", lambda: self.path("a", "away")), \
                mock.patch.object(ConnavApp, "ask_yes") as ask:
            s = self.again()
        self.assertTrue(s.left.held and s.right.held)
        ask.assert_not_called()         # it waits for Enter
        self.assertEqual((s.app.allowed, [x for x in eng.reached if "away" in x]), (set(), []))

    def test_a_start_with_a_layout_without_a_folder(self):
        self.store([("j", "jobs", {})])
        with mock.patch.object(os, "getcwd", lambda: self.path("a")):
            s = self.again()
        self.assertTrue(s.app.desk_mode.on)
        self.assertEqual([p.location for p in s.app.panes], [self.loc("a")])
        self.assertIn("one.txt", s.names(s.app.pane))

    def test_a_stored_folder_that_is_a_file_now(self):
        self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0}),
                    ("s", "session", {"folder": self.loc("a", "one.txt")})])
        win, = self.kinds(self.again(), SessionWindow)
        self.assertEqual(win.folder, core.loc_local(self.path("home")))

    def test_the_window_in_front_while_the_shells_are_looked_at(self):
        """A shell that starts is not in front, also until the next one does."""
        self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0}),
                    ("s", "session", {"folder": self.loc("a")}),
                    ("t", "session", {"folder": self.loc("b")})])
        fronts, look = [], deskmode.look_session

        def looked(app, kept):
            fronts.append(app.desk.active().child)
            return look(app, kept)
        with mock.patch.object(deskmode, "look_session", looked):
            s = self.again()
        self.assertEqual(len(self.kinds(s, SessionWindow)), 2)
        self.assertEqual([type(one) for one in fronts], [PaneWindow, PaneWindow])

    def test_a_stored_file_that_is_a_link(self):
        if not self.link(self.path("a", "one.txt"), os.path.join("a", "l.txt")):
            self.skipTest("no symbolic links here")
        self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0}),
                    ("f", "file", {"location": self.loc("a", "l.txt")})])
        s = self.again()
        self.assertEqual(self.kinds(s, DocumentWindow), [])
        self.said(s, "l.txt")

    @unittest.skipUnless(WINDOWS, "a name is one name elsewhere")
    def test_a_stored_file_beside_a_link_that_leads_away(self):
        pipe = support.Pipe()
        self.addCleanup(pipe.close)
        if not self.link(pipe.name, os.path.join("a", "P")):
            self.skipTest("no symbolic links here")
        pipe.make()
        for name in ("P.", "P ", "P. "):
            at = "\\\\?\\" + self.path("a", name)
            with open(at, "w") as f:
                f.write("mine")
            self.addCleanup(os.remove, at)
            self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0}),
                        ("f", "file", {"location": self.loc("a") + "\\" + name})])
            s = self.again()
            with self.subTest(name=name):
                self.assertEqual(self.kinds(s, DocumentWindow), [])
                self.assertFalse(pipe.opened())
            s.app.close()

    def test_what_stays_lies_behind(self):
        """Text that is not saved is under the windows of the layout, and in
        the list of windows."""
        self.store([(name, "pane", {"tabs": [{"location": self.loc(*at)}], "tab": 0})
                    for name, at in (("p", ("a",)), ("q", ("b",)), ("r", ("a", "sub")))] +
                   [("f", "file", {"location": self.loc("a", "two.txt")})], "one")
        s = self.desk()
        doc = self.file_in_window(s, "one.txt", "F4")
        s.play("x")
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play()
        self.named(s, "layout.load", "ENTER")
        s.until(lambda: len(self.kinds(s, DocumentWindow)) == 2)
        s.play()
        self.assertEqual(len(s.app.desk.wins), 5)
        self.assertIs(s.app.desk.wins[0].child, doc)
        self.assertTrue(doc.dirty)
        s.play("F12", "END", "ENTER")
        self.assertIs(s.app.front, doc)
        # a layout that has all its windows at once
        self.store([(name, "pane", {"tabs": [{"location": self.loc(name)}], "tab": 0}) for name in "ab"],
                   "one")
        self.named(s, "layout.load", "ENTER")
        self.assertEqual(len(s.app.desk.wins), 3)
        self.assertIs(s.app.desk.wins[0].child, doc)

    def test_a_forged_folder_of_a_shell(self):
        """Any program can print where the shell is. What a layout keeps, and
        what the title says, is what came with the mark of the prompt."""
        script = self.path("forge.py")
        there = os.path.realpath(self.path("b"))
        with open(script, "w", encoding="ascii") as f:
            f.write("import os, sys, time\nsys.stdout.buffer.write(b'\\x1b]7;' + %a + b'\\x1b\\\\'"
                    " + b'\\x1b]133;A\\x1b\\\\' + b'done\\n')\nsys.stdout.flush()\nend = time.time() + 20\n"
                    "while not os.path.exists(%a) and time.time() < end:\n    time.sleep(0.01)\n"
                    % (there.encode("utf-8"), self.path("flag")))
        s = self.desk()
        self.run_(s, "desk.session")
        win = s.app.front
        s.until(lambda: win.runner.state == "idle")
        self.type(s, "cd sub", "ENTER")
        s.until(lambda: win.at() == self.loc("a", "sub") and win.runner.state == "idle")
        self.type(s, "%s %s" % (self.python, shells.here().word(script)), "ENTER")
        s.until(lambda: s.app.front.runner.term.view.source.vt.cwd == there)
        s.play()
        self.assertEqual(win.at(), self.loc("a", "sub"))
        self.assertIn("sub", win.title_text())
        s.play("F12", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("sub"))
        kept = [w["state"]["folder"] for w in s.app.desk_mode.layout()["windows"].values()
                if w["kind"] == "session"]
        self.assertEqual(kept, [self.loc("a", "sub")])
        open(self.path("flag"), "w").close()
        s.until(lambda: win.runner.state == "idle")
        self.assertEqual(win.at(), self.loc("a", "sub"))

    @unittest.skipUnless(WINDOWS, "a name is one name elsewhere")
    def test_a_file_with_a_name_windows_takes_for_another(self):
        """Not opened from a layout: the check saw another file."""
        folder = self.path("a")
        with open("\\\\?\\" + os.path.join(folder, "one.txt."), "w") as f:
            f.write("dot")
        self.addCleanup(os.remove, "\\\\?\\" + os.path.join(folder, "one.txt."))
        for edit_ in (False, True):
            with self.subTest(edit=edit_):
                self.store([("p", "pane", {"tabs": [{"location": self.loc("a")}], "tab": 0}),
                            ("f", "file", {"location": self.loc("a") + "\\one.txt.", "edit": edit_})])
                s = self.again()
                self.assertEqual(self.kinds(s, DocumentWindow), [])
                self.said(s, "one.txt.")
                s.app.close()

    def test_what_is_at_work_stays(self):
        """Another layout ends no program and loses no text."""
        self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0})], "one")
        s = self.desk()
        doc = self.file_in_window(s, "one.txt", "F4")
        s.play("x")
        self.assertTrue(doc.dirty)
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play()
        clean = self.file_in_window(s, "two.txt")
        s.app.desk_mode.show(s.app.desk_mode.active)
        s.play()
        self.run_(s, "desk.session")
        busy = s.app.front
        s.until(lambda: busy.runner.state == "idle")
        self.type(s, self.waiting(), "ENTER")
        s.until(lambda: busy.runner.busy)
        self.run_(s, "desk.session")
        rest = s.app.front
        s.until(lambda: rest.runner.state == "idle")
        asked = []
        doc.close = lambda: asked.append(1)
        self.named(s, "layout.load", "ENTER")
        del doc.close
        self.assertEqual((asked, s.app.overlay), ([], None))
        self.assertEqual([p.location for p in s.app.panes], [self.loc("b")])
        self.assertEqual(self.kinds(s, DocumentWindow), [doc])
        self.assertEqual(self.kinds(s, SessionWindow), [busy])
        self.assertTrue(doc.dirty and busy.runner.running)
        self.assertFalse(rest.runner.running)
        self.assertNotIn(clean, self.kinds(s, DocumentWindow))
        self.assertEqual(s.app.pane.location, self.loc("b"))
        # it lies below all windows of a layout
        self.store([(name, "pane", {"tabs": [{"location": self.loc(name)}], "tab": 0}) for name in "ab"],
                   "one")
        self.named(s, "layout.load", "ENTER")
        self.assertEqual({w.child for w in s.app.desk.wins[:2]}, {busy, doc})
        self.assertEqual(len(s.app.desk.wins), 4)

    def test_names_that_are_not_shown_stay_in_the_file(self):
        """A hundred bad names before a good one, and more than are shown."""
        layout = self.store([("j", "jobs", {})], "x")
        named = {"\x01%03d" % i: layout for i in range(layouts.NAMES)}
        named["work"] = layout
        self.assertIsNone(state.save("layouts", {"version": 1, "last": None, "named": named}))
        self.assertEqual(list(layouts.named(layouts.load())), ["work"])
        self.assertIsNone(layouts.change("more", layout))
        self.assertIsNone(layouts.change("work", None))
        there = state.load("layouts")["named"]
        self.assertEqual(set(there), (set(named) | {"more"}) - {"work"})
        good = {"n%03d" % i: layout for i in range(layouts.NAMES + 5)}
        self.assertIsNone(state.save("layouts", {"version": 1, "last": None, "named": good}))
        self.assertEqual(len(layouts.named(layouts.load())), layouts.NAMES)
        self.assertIsNone(layouts.change("n000", None))
        self.assertEqual(len(state.load("layouts")["named"]), layouts.NAMES + 4)

    def test_a_layout_file_with_anything_in_it(self):
        pane = {"tabs": [{"location": self.loc("b")}], "tab": 0}
        odd = [("k%d" % i, kind, kept) for i, (kind, kept) in enumerate((
            ("pane", {}), ("pane", {"tabs": 3}), ("pane", {"tabs": [None, {"location": 5}], "tab": "x"}),
            ("pane", {"tabs": [{"location": "\x00"}]}), ("file", {}), ("file", {"location": 7}),
            ("file", {"location": self.loc("a")}), ("file", {"location": "x:y:z", "edit": 9}),
            ("session", {"folder": ["x"]}), ("jobs", {"x": 1}), ("jobs", {}), ("nothing", {}),
            ("pane", 5), ("session", None), ("file", ["x"])))]
        good = self.store([("p", "pane", pane)])
        many = [("w%d" % i, "pane", pane) for i in range(1000)]
        cases = [
            ("none", []), ("text", "x"), ("version", {"version": 2, "last": good}),
            ("true", {"version": True, "last": good}), ("last", {"version": 1, "last": 7}),
            ("no windows", {"version": 1, "last": dict(good, windows=[])}),
            ("no desk", {"version": 1, "last": dict(good, desk={"windows": 4})}),
            ("empty", {"version": 1, "last": dict(good, windows={}, desk={"windows": []})}),
            ("odd", {"version": 1, "last": self.store(odd)}),
            ("many", {"version": 1, "last": self.store(many)}),
            ("target", {"version": 1, "last": dict(good, target=[1])}),
        ]
        for box in ((-50, -50, 10, 10), (10 ** 9, 10 ** 9, 10 ** 9, 10 ** 9), (0, 0, 0, 0),
                    ("a", None, 2.5, True), (5, 5, 1, 1)):
            entry = dict(zip("xywh", box), key="p", open=False, maxed="x")
            cases.append(("box %s" % (box,), {"version": 1, "last": dict(good, desk={
                "windows": [entry, entry, None, {"key": 5}, {"key": "x" * 100}]})}))
        for name, data in cases:
            with self.subTest(name):
                self.assertIsNone(state.save("layouts", data))
                s = self.again(self.loc("a"))
                self.assertIsNotNone(s.app.pane)
                if name in ("none", "text", "version", "true", "last", "no desk"):
                    self.assertFalse(s.app.desk_mode.on)
                self.assertEqual(s.app.pane.location, self.loc("a"))
                self.assertLessEqual(len(s.app.panes), deskmode.PANES)
                self.assertLessEqual(len(self.kinds(s, JobsWindow)), 1)
                self.assertLessEqual(len(self.kinds(s, SessionWindow)), 2)
                self.assertEqual(self.kinds(s, DocumentWindow), [])
                desk = s.app.desk
                wx, wy, ww, wh = desk.work()
                for win in desk.wins:
                    x, y, w, h = desk.rect(win)
                    self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww and y + h <= wy + wh)
                    self.assertTrue(w > 0 and h > 0)
                s.play("DOWN", "F12", "ESCAPE", "ALT_F9", "ALT_F9")
                s.app.save_state()
                s.app.close()
        with open(state.path("layouts"), "w") as f:
            f.write("[" * 100000)
        self.assertFalse(self.again().app.desk_mode.on)

    def test_the_command_line_of_connav(self):
        self.store([("p", "pane", {"tabs": [{"location": self.loc("b")}], "tab": 0})], "one")
        made = []

        class App:
            ended_by, leftover_lines, save_errors = None, (), ()

            def __init__(self, *args, **kw):
                made.append(kw)

            def run(self):
                pass

            close = run

        said = []
        with mock.patch.object(main, "_terminal", lambda: True), \
                mock.patch("apps.connav.app.ConnavApp", App), \
                mock.patch.object(main, "_say", lambda _stream, line: said.append(line)):
            self.assertEqual(main.main(["--layout", "one"]), 0)
            self.assertEqual(main.main(["--desk"]), 0)
            self.assertEqual(main.main(["--layout", "two\x1b"]), 2)
        self.assertEqual([(kw["desk"], kw["layout"]) for kw in made], [(False, "one"), (True, None)])
        self.assertEqual(len(said), 1)
        self.assertIn("two", said[0])


class KeptLarge(Kept):
    SIZE = (160, 50)


__all__ = ["Screen"]

if __name__ == "__main__":
    unittest.main()
