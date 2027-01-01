"""Drag and drop between the windows, and files a terminal pastes."""
import ast
import io
import os
import tarfile
import unittest
import zipfile
from unittest import mock

import connav_support as support
from screen_support import core
from test_desk import DeskCase
from test_fileops import typed

from apps.connav import text
from apps.connav.core import places
from apps.connav.features import dnd
from apps.connav.ui.shellview import SessionWindow
from apps.connav.ui.viewer import DocumentWindow
from console_ui import keyboard
from console_ui.keyboard import MOD_ALT, MOD_CTRL, MOD_SHIFT

WINDOWS = support.WINDOWS


class DragCase(DeskCase):
    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)
        s.app.DOUBLE_CLICK_SECS = -1            # one drag right after another is no double click
        return s

    def cell(self, pane, name=None):
        """The screen cell of the row ``name`` in the last frame, or one of
        the panel below its rows."""
        lst = pane.list
        first, rows = lst._st.drawn[1], lst._st.drawn[2]
        geo = lst._st.geo
        if name is None:
            return lst.x + 3, lst.y + lst.h - 3
        at = next(i for i, row in enumerate(rows) if row is not None and row[0] == name)
        self.assertGreaterEqual(first, 0)
        for y in range(lst.h):
            hit = lst._hit_drawn(3, y)
            if hit is not None and hit[0] == "item" and hit[1] == first + at:
                return lst.x + 3, lst.y + y
        self.fail("%s is not at a cell of %s" % (name, geo))

    def drag(self, s, pane, name, to, *then, mods=0, up=True):
        """Press on the row ``name`` of ``pane``, move to the cell ``to``
        (or what ``to()`` gives then), let go, and play ``then``."""
        if name != pane.list.current_name():
            s.play(lambda s: pane.set_cursor(name) if hasattr(pane, "set_cursor")
                   else pane.list.set_cursor_name(name))
            s.play()
        x, y = self.cell(pane, name)
        events = [("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 3, y, 0)]
        to = to() if callable(to) else to
        events += [keyboard._with_mods((kind,) + to + (0,), mods)
                   for kind in ("MOUSE_DRAG", "MOUSE_DRAG") + ("MOUSE_UP",) * up]
        return s.play(*events + list(then))

    def jobs(self, s):
        """What the board is asked for from now on."""
        sent, real = [], s.app.board.submit

        def submit(kind, sources, folder=None, **options):
            sent.append((kind, sources, folder, options))
            return real(kind, sources, folder, **options)
        s.app.board.submit = submit
        return sent


class Panels(DragCase):
    def test_nothing_starts_before_the_menu_is_answered(self):
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", self.cell(s.right), s.shot, "ESCAPE")
        frame = s.shots[0]
        self.assertIsNotNone(frame.find("one.txt to") or frame.find("1 file to"), frame.text())
        for word in ("Copy", "Move", "Link", "Cancel"):
            self.assertIsNotNone(frame.find(word), frame.text())
        self.assertEqual(sent, [])
        self.drag(s, s.left, "one.txt", self.cell(s.right), "UP", "ENTER")      # Cancel
        self.assertEqual((sent, s.app.overlay), ([], None))
        self.assertFalse(os.path.exists(self.path("b", "one.txt")))

    def test_copy_to_the_other_panel(self):
        s = self.screen()
        self.drag(s, s.left, "one.txt", self.cell(s.right), "ENTER")
        s.until(lambda: "one.txt" in s.names(s.right))
        self.assertTrue(os.path.exists(self.path("a", "one.txt")))

    def test_move_and_link(self):
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", self.cell(s.right), "m")
        s.until(lambda: "one.txt" in s.names(s.right) and "one.txt" not in s.names(s.left))
        with mock.patch.object(s.app.engine, "submit", return_value=0) as made:
            with mock.patch.object(s.app.board, "submit") as asked:
                self.drag(s, s.left, "two.txt", self.cell(s.right), "l")
                s.until(lambda: asked.called)
            self.assertFalse(made.called)
        self.assertEqual(asked.call_args[0], ("link", [self.loc("a", "two.txt")], self.loc("b")))
        self.assertEqual({k: asked.call_args[1][k] for k in ("link", "link_folder")},
                         {"link": "symbolic", "link_folder": False})
        self.assertEqual([x[0] for x in sent], ["move"])

    def test_a_modifier_puts_its_entry_first(self):
        s = self.screen()
        for mods, first in ((0, "copy"), (MOD_CTRL, "copy"), (MOD_SHIFT, "move"),
                            (MOD_ALT, "link"), (MOD_CTRL | MOD_SHIFT, "link")):
            sent = []
            with self.subTest(mods=mods), mock.patch.object(
                    s.app.dnd, "_start", lambda kind, *a: sent.append(kind)):
                self.drag(s, s.left, "one.txt", self.cell(s.right), "ENTER", mods=mods)
                self.assertEqual(sent, [first])

    def test_the_marked_files_go_together(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT")
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", self.cell(s.right), "ENTER")
        s.until(lambda: sent and not s.left.list.selected_count())
        self.assertEqual(sorted(sent[0][1]), [self.loc("a", "one.txt"), self.loc("a", "three.py")])
        s.until(lambda: {"one.txt", "three.py"} <= set(s.names(s.right)))

    def test_what_is_taken_is_what_was_dragged(self):
        """The panel shows another folder by the time the menu is answered."""
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", self.cell(s.right),
                  lambda s: s.left.go(self.loc("a", "sub")), "ENTER")
        s.until(lambda: sent)
        self.assertEqual(sent[0][1:3], ([self.loc("a", "one.txt")], self.loc("b")))

    def test_a_folder_row_and_the_folder_above(self):
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.left, "sub"), "ENTER")
        s.until(lambda: os.path.exists(self.path("a", "sub", "one.txt")))
        self.assertEqual(sent[0][2], self.loc("a", "sub"))
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, ".."), "ENTER")
        s.until(lambda: len(sent) == 2)
        self.assertEqual(sent[1][2], core.loc_parent(self.loc("b")))

    def test_an_archive_row(self):
        with zipfile.ZipFile(self.path("b", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        with open(self.path("b", "t.tar"), "wb") as f:
            f.write(b"\0" * 10240)
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "z.zip"), s.shot, "ENTER")
        s.until(lambda: sent and not s.app.board.running() if hasattr(s.app.board, "running")
                else bool(sent))
        self.assertEqual(sent[0][2], core.loc_archive(self.loc("b", "z.zip"), "zip"))

        def there():
            with zipfile.ZipFile(self.path("b", "z.zip")) as z:
                return "one.txt" in z.namelist()
        s.until(there)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "t.tar"))
        self.assertEqual((len(sent), s.app.overlay), (1, None))
        self.said(s, text.error("archive-fixed")[:30])
        # a file whose name says nothing is no target: the drop is for the panel
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "other.txt"), "ENTER")
        s.until(lambda: len(sent) == 2)
        self.assertEqual(sent[1][2], self.loc("b"))

    def test_a_drop_where_it_is_already(self):
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", self.cell(s.left))
        self.assertEqual((sent, s.app.overlay), ([], None))
        self.said(s, text.t("drop.same"))
        s.right.go(self.loc("a"))
        s.play()
        s.app._toasts.clear()
        self.drag(s, s.left, "sub", lambda: self.cell(s.right, "sub"))
        self.assertEqual((sent, s.app.overlay), ([], None))
        self.said(s, text.t("drop.same"))

    def test_escape_ends_the_drag(self):
        s = self.screen()
        sent = self.jobs(s)
        to = self.cell(s.right)
        self.drag(s, s.left, "one.txt", to, lambda s: self.assertIsNotNone(s.app.drag), "ESCAPE",
                  lambda s: self.assertIsNone(s.app.drag), ("MOUSE_UP",) + to + (0,), up=False)
        self.assertEqual((sent, s.app.overlay), ([], None))

    def test_the_window_it_came_from_is_closed(self):
        """The drag ends with the panel it began in."""
        s = self.desk()
        self.run_(s, "desk.pane")
        self.run_(s, "desk.tile")
        pane = s.app.pane
        self.assertEqual(len(s.app.panes), 3)
        sent = self.jobs(s)
        win, seen = s.app.desk.active(), []
        self.assertIs(win.child.pane, pane)
        x, y = self.cell(s.right, None)

        def look(s):
            seen.append(s.app.drag is not None)
        self.drag(s, pane, "one.txt", (x, y), look, lambda s: win.child.close(), "F24", look,
                  ("MOUSE_UP", x, y, 0), up=False)
        self.assertEqual((seen, len(s.app.panes)), ([True, False], 2))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(sent, [])

    def test_a_key_typed_before_the_menu_does_not_answer_it(self):
        s = self.screen()
        s.app.SETTLE = 0.3
        sent = self.jobs(s)
        x, y = self.cell(s.left, "one.txt")
        s.play(lambda s: s.left.list.set_cursor_name("one.txt"))
        to = self.cell(s.right)
        s.run([[("MOUSE_DOWN", x, y, 0)], [("MOUSE_DRAG", x + 3, y, 0)], [("MOUSE_DRAG",) + to + (0,)],
               [("MOUSE_UP",) + to + (0,), "ENTER", "m"], ["ESCAPE"]], max_ticks=2)
        self.assertEqual(sent, [])

    def test_a_held_folder_takes_nothing(self):
        """Nobody said yes to it, and a drop is no yes."""
        self.screen()
        eng = self.counting(self.loc("b"))
        s = self.again()
        self.assertTrue(s.right.held)
        sent = self.jobs(s)
        to = (s.right.list.x + 3, s.right.list.y + 5)
        self.drag(s, s.left, "one.txt", to)
        self.assertEqual((sent, s.app.overlay, s.right.held), ([], None, True))
        self.assertEqual([x for x in eng.listed + [x for x, _f in eng.looked]
                          if x.startswith(self.loc("b"))], [])

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_a_folder_that_leads_away_is_asked_about(self):
        self.device_link("b", "away")
        eng = self.counting()
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "away"), "ENTER",
                  lambda s: s.when(lambda: s.app.overlay is not None)(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("is a link that leads"),
                             s.shots[0].text())
        self.assertEqual(sent, [])
        self.assertEqual([x for x in eng.reached if x.startswith(self.loc("b", "away"))], [])

    def test_a_link_behind_the_row_is_asked_about(self):
        """The row is a link of this machine to a link that leads away: the
        question is about that one, for a drop as for a path that is pasted
        and one that is typed."""
        self.folder("L")
        self.file(os.path.join("L", "far.txt"), 1)
        if not self.link(self.path("L"), os.path.join("b", "Y"), True):
            self.skipTest("no symbolic links here")
        eng = self.counting()
        eng.away.add(self.loc("L"))
        eng.texts[self.loc("L")] = "the other place"
        s = self.screen()
        sent, over = self.jobs(s), s.when(lambda: s.app.overlay is not None)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "Y"), "ENTER",
                  over, s.shot, "ESCAPE")
        s.play(s.to("one.txt"), "F5", typed(self.path("b", "Y")), "ENTER", over, s.shot, "ESCAPE")
        for frame in s.shots:
            self.assertIsNotNone(frame.find("is a link that leads"), frame.text())
            self.assertIsNotNone(frame.find("the other place"), frame.text())
        self.assertEqual(len(s.shots), 2)
        # what is pasted into the command line is no list of files then: a
        # question that nobody asked for does not come
        s.play("ESCAPE", ("PASTE", self.path("b", "Y", "far.txt")))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(sent, [])
        behind = self.loc("L"), self.loc("b", "Y") + os.sep
        self.assertEqual([x for x in eng.reached if x.startswith(behind)], [])

    def test_a_link_is_not_made_in_an_archive(self):
        with zipfile.ZipFile(self.path("b", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        s = self.screen()
        s.play("TAB", s.to("z.zip"), "ENTER")
        got = []
        with mock.patch.object(dnd, "popup_menu", lambda app, x, y, items: got.append(items)):
            self.drag(s, s.left, "one.txt", self.cell(s.right))
            self.drag(s, s.right, "old.txt", self.cell(s.left))
        for items in got:
            off = {i["kind"]: i["disabled"] for i in items if i and "kind" in i}
            self.assertEqual(off, {"copy": False, "move": False, "link": True})
        self.assertEqual(len(got), 2)

    def test_names_are_safe_to_draw(self):
        if WINDOWS:
            self.skipTest("no such names here")
        self.file(os.path.join("a", "x\x1b[31m&y"), 1)
        s = self.screen()
        self.drag(s, s.left, "x\x1b[31m&y", self.cell(s.right), s.shot, "ESCAPE")
        self.assertNotIn("\x1b", s.shots[0].text())


class Rules(DragCase):
    """Each check by itself: what stands behind it would hide that it is
    gone."""

    def drop(self, s, pane, names, to, name=None, kind="copy", mods=0):
        """Drop ``names`` of ``pane`` on ``to``. ``(rows of the menu, calls
        of settle)``; the menu is answered with ``kind``."""
        menus, settled = [], []

        def menu(_app, _x, _y, items):
            menus.append(items)
            return next(i for i in items if i and i.get("kind") == kind)
        with mock.patch.object(dnd, "popup_menu", menu), \
                mock.patch.object(dnd.fileops, "settle", lambda *a: settled.append(a)):
            s.play(lambda s: s.app.dnd.on_pane(s.app.dnd.begin(pane, names), to, name, 5, 5, mods))
        return menus, settled

    def off(self, items):
        return {i["kind"] for i in items if i and "kind" in i and i["disabled"]}

    def test_nobody_typed_the_folder(self):
        """The open folder was chosen; one below or above it was not. None of
        them counts as typed."""
        self.folder(os.path.join("b", "in"))
        s = self.screen()
        for name, at, trust in ((None, self.loc("b"), places.PICKED),
                                ("in", self.loc("b", "in"), None),
                                ("..", core.loc_parent(self.loc("b")), None)):
            with self.subTest(name=name):
                _menus, settled = self.drop(s, s.left, ["one.txt"], s.right, name)
                self.assertEqual(settled[0][1:3], (at, trust))

    def test_a_folder_with_the_name_of_an_archive(self):
        self.folder(os.path.join("b", "d.zip"))
        s = self.screen()
        _menus, settled = self.drop(s, s.left, ["one.txt"], s.right, "d.zip")
        self.assertEqual(settled[0][1], self.loc("b", "d.zip"))

    def test_a_held_panel(self):
        self.screen()
        self.counting(self.loc("b"))
        s = self.again()
        self.assertTrue(s.right.held)
        load = s.app.dnd.begin(s.left, ["one.txt"])
        self.assertIsNone(s.app.dnd.begin(s.right, ["other.txt"]))
        self.assertIsNone(s.right.list.drop_accepts(load, 3, 5, 0))
        self.assertEqual(self.drop(s, s.left, ["one.txt"], s.right), ([], []))

    def test_something_else_is_dragged(self):
        s = self.screen()
        self.assertIsNotNone(s.right.list.drop_accepts(s.app.dnd.begin(s.left, ["one.txt"]), 3, 5, 0))
        for other in ({"label": "x"}, None, "x", {"load": "x"}):
            with self.subTest(other=other):
                self.assertIsNone(s.right.list.drop_accepts(other, 3, 5, 0))

    def test_no_move_out_of_an_archive_that_is_fixed(self):
        with tarfile.open(self.path("b", "t.tar"), "w") as t:
            member = tarfile.TarInfo("old.txt")
            member.size = 1
            t.addfile(member, io.BytesIO(b"x"))
        s = self.screen()
        s.play("TAB", s.to("t.tar"), "ENTER")
        menus, _settled = self.drop(s, s.right, ["old.txt"], s.left)
        self.assertEqual(self.off(menus[0]), {"move", "link"})

    def test_what_the_menu_and_the_label_show(self):
        name = "x&\u202ey"
        self.folder(os.path.join("b", name))
        self.file(os.path.join("a", name), 1)
        s = self.screen()
        menus, _settled = self.drop(s, s.left, [name], s.right, name)
        head = menus[0][0]["label"]
        self.assertNotIn("&", head)
        self.assertNotIn("\u202e", head)
        self.assertIn(text.shown("\u202e"), head)
        self.assertEqual(s.app.dnd.begin(s.left, [name])["label"], text.shown(name))

    def test_the_rules_of_the_options_menu(self):
        """And what the board has to read again: the source of a move, too."""
        s = self.screen()
        both = {self.loc("a"), self.loc("b")}
        for kind, asks, folders in (("copy", True, {self.loc("b")}), ("copy", False, {self.loc("b")}),
                                    ("move", True, both), ("move", False, both)):
            with self.subTest(kind=kind, asks=asks), \
                    mock.patch.object(s.app, "options", {"confirm_overwrite": asks}), \
                    mock.patch.object(s.app.board, "submit") as asked:
                self.drag(s, s.left, "one.txt", self.cell(s.right), kind[0])
                s.until(lambda: asked.called)
                got = asked.call_args[1]
                self.assertEqual((got["exists"], got["keep_times"], set(got["folders"])),
                                 ("ask" if asks else "overwrite", True, folders))

    def test_the_shell_makes_way_for_a_move(self):
        s = self.screen()
        at = [self.loc("a", "sub")]
        with mock.patch.object(s.app.board, "submit") as asked:
            for kind, sources in (("copy", ()), ("move", at)):
                with self.subTest(kind=kind), \
                        mock.patch.object(s.app.console, "make_way") as way:
                    self.drag(s, s.left, "sub", self.cell(s.right), kind[0])
                    s.until(lambda: way.called)
                    self.assertEqual(way.call_args[0][0], sources)
                    self.assertFalse(asked.called)      # not before the shell is away
                    way.call_args[0][1]()
                    self.assertTrue(asked.called)
                    asked.reset_mock()

    def test_an_archive_on_itself(self):
        with zipfile.ZipFile(self.path("b", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        s = self.screen()
        sent = self.jobs(s)
        self.drag(s, s.right, "z.zip", lambda: self.cell(s.right, "z.zip"))
        self.assertEqual((sent, s.app.overlay), ([], None))
        self.said(s, text.t("drop.same"))

    def test_a_link_to_an_archive_is_no_target(self):
        """What it leads to was not looked at."""
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        if not self.link(self.path("a", "z.zip"), os.path.join("b", "l.zip")):
            self.skipTest("no symbolic links here")
        s = self.screen()
        got = []
        s.app.dnd._ask = lambda x, y, what, at, *a: got.append(at)
        self.drag(s, s.left, "one.txt", lambda: self.cell(s.right, "l.zip"))
        self.assertEqual(got, [self.loc("b")])

    def test_too_many_names(self):
        s = self.screen()
        line = s.app.command_line
        load = s.app.dnd.begin(s.left, ["one.txt", "two.txt"])
        for most, there in ((1, False), (2, True)):
            with self.subTest(most=most), mock.patch.object(dnd, "WORDS", most):
                line.set("")
                s.play(lambda s: s.app.dnd.on_line(load))
                self.assertEqual("one.txt" in line.value, there)
                if not there:
                    self.said(s, text.t("drop.many", count=1))

    def test_what_is_in_an_archive_has_no_path(self):
        with zipfile.ZipFile(self.path("b", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        s = self.screen()
        s.play("TAB", s.to("z.zip"), "ENTER")
        line, inside = s.app.command_line, s.app.dnd.begin(s.right, ["old.txt"])
        outside = s.app.dnd.begin(s.left, ["one.txt"])
        s.play("TAB")
        self.assertTrue(line.drop_accepts(outside, 1, 0, 0))
        self.assertIsNone(line.drop_accepts(inside, 1, 0, 0))
        s.app._toasts.clear()
        s.play(lambda s: s.app.dnd.on_line(inside))
        self.assertEqual((line.value, len(s.app._toasts)), ("", 0))
        with mock.patch.object(line, "why", lambda: "x"):       # it takes no key now
            self.assertIsNone(line.drop_accepts(outside, 1, 0, 0))

    def test_what_a_file_window_takes(self):
        s = self.desk()
        pane = next(p for p in s.app.panes if p.location == self.loc("a"))
        win = self.file_in_window(s, "one.txt")
        begin, asked = s.app.dnd.begin, []
        s.app.documents.use = lambda how, _pane, at, *a, **kw: asked.append((how, at))
        one = begin(pane, ["two.txt"])
        self.assertTrue(win.drop_accepts(one, 1, 1, 0))
        for load in (begin(pane, ["sub"]), begin(pane, ["one.txt", "two.txt"]), {"label": "x"}):
            self.assertIsNone(win.drop_accepts(load, 1, 1, 0))
            s.app.dnd.on_file(load, win)
        self.assertEqual(asked, [])
        s.app.dnd.on_file(one, win)
        s.app.dnd.on_file(one, mock.Mock(editing=True))
        self.assertEqual(asked, [("viewer", self.loc("a", "two.txt")),
                                 ("editor", self.loc("a", "two.txt"))])


class Others(DragCase):
    def test_the_command_line(self):
        self.file(os.path.join("a", "two words"), 1)
        s = self.screen()
        line, word = s.app.command_line, s.app.console.shell.word
        path = lambda name: core.loc_path(self.loc("a", name))  # noqa: E731
        s.play(lambda s: line.set("prog "))
        self.drag(s, s.left, "two words", lambda: (line.x + 30, line.y))
        self.assertEqual(line.value, "prog " + word(path("two words")) + " ")
        line.set('say "')
        s.app._toasts.clear()
        self.drag(s, s.left, "one.txt", lambda: (line.x + 30, line.y))
        self.assertEqual(line.value, 'say "')
        self.said(s, "A name here is not safe")

    def test_all_paths_or_none(self):
        s = self.screen()
        line = s.app.command_line
        s.play(s.to("one.txt"), "INSERT", "INSERT")
        real, seen = dnd.insert_word, []

        def insert(app, path):
            seen.append(path)
            return len(seen) < 2 and real(app, path)
        with mock.patch.object(dnd, "insert_word", insert):
            line.set("prog ")
            self.drag(s, s.left, "one.txt", lambda: (line.x + 30, line.y))
        self.assertEqual((len(seen), line.value), (2, "prog "))
        with mock.patch.object(dnd, "insert_word", side_effect=IndexError("told")):
            self.drag(s, s.left, "one.txt", lambda: (line.x + 30, line.y))
        self.assertEqual(line.value, "prog ")
        self.said(s, "Something in ConNAV failed: IndexError: told")

    def test_a_file_window(self):
        s = self.desk()
        win = self.file_in_window(s, "one.txt")
        s.app.desk_mode.show(s.app.panes[0])
        s.play(lambda s: s.app.desk.tile() if hasattr(s.app.desk, "tile") else None)
        self.run_(s, "desk.tile")
        pane = next(p for p in s.app.panes if p.location == self.loc("a"))
        to = lambda: (win.x + win.w // 2, win.y + win.h // 2)       # noqa: E731
        self.drag(s, pane, "sub", to)                               # a folder is no file
        self.assertEqual(len(self.kinds(s, DocumentWindow)), 1)
        self.drag(s, pane, "two.txt", to)
        s.until(lambda: len(self.kinds(s, DocumentWindow)) == 2)
        self.assertEqual(self.kinds(s, DocumentWindow)[0].location, self.loc("a", "two.txt"))

    def session(self):
        s = self.desk()
        self.run_(s, "desk.session")
        win = self.kinds(s, SessionWindow)[0]
        s.until(lambda: win.runner.state == "idle")
        self.run_(s, "desk.tile")
        pane = next(p for p in s.app.panes if p.location == self.loc("a"))
        sent, sink = [], win.runner.term.view.sink
        win.runner.term.view.sink = lambda event: sent.append(event) or sink(event)
        return s, win, pane, sent

    def test_a_window_with_a_shell(self):
        self.file(os.path.join("a", "two words"), 1)
        s, win, pane, sent = self.session()
        to = lambda: (win.x + win.w // 2, win.y + win.h // 2)       # noqa: E731
        self.drag(s, pane, "two words", to)
        word = win.runner.shell.word(core.loc_path(self.loc("a", "two words")))
        self.assertEqual(sent, [("PASTE", word + " ")])
        self.assertIs(s.app.front, win)
        # now something stands on its line: every name is asked about
        for name in ("two words", "one.txt"):
            with self.subTest(name=name):
                word = win.runner.shell.word(core.loc_path(self.loc("a", name)))
                s.app.desk_mode.show(pane)
                del sent[:]
                self.drag(s, pane, name, to, s.shot, "ESCAPE")
                frame = s.shots[-1]
                for said in (text.t("drop.session.title"), "The line is not empty"):
                    self.assertIsNotNone(frame.find(said), frame.text())
                self.assertEqual(sent, [])
                self.drag(s, pane, name, to, "LEFT", "ENTER")
                self.assertEqual(sent, [("PASTE", word + " ")])

    def test_a_plain_name_for_a_window_that_is_at_work(self):
        """A program that reads single keys takes them as commands."""
        s, win, pane, sent = self.session()
        load, kind = s.app.dnd.begin(pane, ["one.txt"]), type(win.runner)
        word = win.runner.shell.word(core.loc_path(self.loc("a", "one.txt")))
        for state, said in (("busy", "program"), ("unknown", "unknown"), ("soon", "unknown"),
                            ("mute", "unknown")):
            for yes in (False, True):
                with self.subTest(state=state, yes=yes), mock.patch.object(kind, "state", state), \
                        mock.patch.object(s.app, "ask_yes", return_value=yes) as ask:
                    del sent[:]
                    win.runner._typed = False
                    s.play(lambda s: s.app.dnd.on_session(load, win))
                    (_title, asked, rows), = [c[0] for c in ask.call_args_list]
                    self.assertIn(text.t("drop.session." + said), asked)
                    self.assertEqual(rows, [("", text.shown(word))])
                    self.assertEqual(sent, [("PASTE", word + " ")] if yes else [])

    def test_a_program_gets_no_name_unasked(self):
        """With one that runs, and waits for a key."""
        s, win, pane, sent = self.session()
        s.play(lambda s: win.on_paste(("pause" if WINDOWS else "sleep 60") + "\r", s.app))
        s.until(lambda: win.runner.state != "idle")
        del sent[:]
        load = s.app.dnd.begin(pane, ["one.txt"])
        with mock.patch.object(s.app, "ask_yes", return_value=False) as ask:
            s.play(lambda s: s.app.dnd.on_session(load, win))
        self.assertEqual((ask.call_count, sent), (1, []))

    @unittest.skipUnless(WINDOWS, "the batch files of cmd")
    def test_a_batch_file_gets_no_name_unasked_after_another_size(self):
        """It runs inside of cmd, which has no other program beside it then."""
        with open(self.path("a", "ask.bat"), "w", encoding="ascii", newline="") as f:
            f.write("set /p x=%CD%^>\r\n")
        s, win, pane, sent = self.session()
        runner = win.runner
        s.play(lambda s: win.on_paste(".\\ask.bat\r", s.app))
        s.until(lambda: runner.state == "unknown")
        self.assertTrue(runner.term.alone())
        for size in ((60, 9), (77, 13), (50, 12)):
            pieces = runner.prompt._pieces
            runner.term.resize(*size)
            s.until(lambda: runner.prompt._pieces > pieces)
        s.until(lambda: runner.state != "busy")
        self.assertEqual((runner.state, runner.doing), ("unknown", "unknown"))
        del sent[:]
        with mock.patch.object(s.app, "ask_yes", return_value=False) as ask:
            s.play(lambda s: s.app.dnd.on_session(s.app.dnd.begin(pane, ["one.txt"]), win))
        self.assertEqual((ask.call_count, sent), (1, []))

    def test_a_window_that_ended_takes_nothing(self):
        s, win, pane, sent = self.session()
        load = s.app.dnd.begin(pane, ["one.txt"])
        self.assertTrue(win.drop_accepts(load, 1, 1, 0))
        self.assertIsNone(win.drop_accepts({"label": "x"}, 1, 1, 0))
        with mock.patch.object(type(win.runner), "running", False):
            self.assertIsNone(win.drop_accepts(load, 1, 1, 0))
            with mock.patch.object(type(win.runner), "doing", "line"), \
                    mock.patch.object(s.app, "ask_yes", side_effect=AssertionError("asked")):
                s.app.dnd.on_session(s.app.dnd.begin(pane, ["a b"]), win)
        self.assertEqual(sent, [])

    def test_when_a_shell_takes_nothing(self):
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("old.txt", "x")
        s, win, pane, sent = self.session()
        load = s.app.dnd.begin(pane, ["one.txt"])
        with mock.patch.object(win.view, "copy_mode", True):    # it shows what was written before
            self.assertIsNone(win.drop_accepts(load, 1, 1, 0))
        with mock.patch.object(win.runner.shell, "sendable", lambda line: False):
            s.play(lambda s: s.app.dnd.on_session(load, win))
        self.said(s, text.t("line.long")[:40])
        self.assertEqual(sent, [])
        s.app.desk_mode.show(pane)
        s.play(s.to("z.zip"), "ENTER")
        inside = s.app.dnd.begin(pane, ["old.txt"])
        self.assertIsNone(win.drop_accepts(inside, 1, 1, 0))

    def test_when_the_line_of_a_shell_is_empty(self):
        _s, win, _pane, _sent = self.session()
        runner = win.runner
        self.assertIsNone(runner.doing)
        for state, doing in (("soon", "unknown"), ("busy", "program"), ("unknown", "unknown"),
                             ("mute", "unknown")):
            with self.subTest(state=state), mock.patch.object(type(runner), "state", state):
                self.assertEqual(runner.doing, doing)
        with mock.patch.object(runner, "argv", ["prog"]):       # what a program reads is not known
            self.assertEqual(runner.doing, "program")
        for name, value in (("_typed", True), ("_line", object())):
            with self.subTest(name=name), mock.patch.object(runner, name, value):
                self.assertEqual(runner.doing, "line")

    def test_two_windows_and_the_taskbar(self):
        """A drag that rests on the entry of a window raises it, and goes on
        into it."""
        s = self.three()
        self.run_(s, "desk.maximize") if "desk.maximize" in s.app.actions else None
        desk, clock = s.app.desk, [100.0]
        desk.clock = lambda: clock[0]
        src = next(p for p in s.app.panes if p.location == self.loc("a"))
        dst = next(p for p in s.app.panes if p.location == self.loc("b"))
        s.app.desk_mode.show(src)
        s.play()
        sent = self.jobs(s)
        win = next(w for w in desk.wins if getattr(w.child, "pane", None) is dst)
        bar = next(((a + b) // 2, desk.y + desk.h - 1) for a, b, w in desk._tasks if w is win)

        def later(_s):
            clock[0] += 5
        x, y = self.cell(src, "one.txt")
        s.play(lambda s: src.list.set_cursor_name("one.txt"))
        s.play(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 3, y, 0), ("MOUSE_DRAG",) + bar + (0,), later,
               ("MOUSE_DRAG", bar[0] + 1, bar[1], 0),
               lambda s: self.assertIs(desk.active(), win), "ESCAPE", ("MOUSE_UP",) + bar + (0,))
        self.assertIs(desk.active(), win)
        self.run_(s, "desk.tile")
        self.drag(s, src, "one.txt", lambda: self.cell(dst), "ENTER")
        s.until(lambda: sent)
        self.assertEqual(sent[0][:3], ("copy", [self.loc("a", "one.txt")], self.loc("b")))


class Pasted(DragCase):
    def paste(self, s, said, *then):
        return s.play(("PASTE", said), *then)

    def offered(self, s):
        """Wait for the menu of a paste."""
        return s.when(lambda: s.app.overlay is not None)

    def test_two_files(self):
        s = self.screen()
        sent = self.jobs(s)
        s.play("TAB")
        said = "\n".join(self.path("a", n) for n in ("one.txt", "two.txt"))
        self.paste(s, said, self.offered(s), s.shot, "DOWN", "ENTER")
        frame = s.shots[0]
        for part in ("Copy here", "Move here", "Leave the text"):
            self.assertIsNotNone(frame.find(part), frame.text())
        self.assertIsNone(frame.find("Go to it"))
        s.until(lambda: "one.txt" in s.names(s.right) and "two.txt" in s.names(s.right))
        self.assertEqual(sent[0][:3], ("copy", [self.loc("a", "one.txt"), self.loc("a", "two.txt")],
                                       self.loc("b")))
        self.assertEqual(s.app.command_line.value, "")

    def test_the_first_entry_changes_nothing(self):
        s = self.screen()
        sent = self.jobs(s)
        s.play("TAB")
        for keys in (("ENTER",), ("ESCAPE",), ("c", "m", "g", "ESCAPE")):
            with self.subTest(keys=keys):
                s.app.command_line.set("")
                self.paste(s, self.path("a", "one.txt"), self.offered(s), *keys)
                self.assertEqual((sent, s.app.command_line.value), ([], self.path("a", "one.txt")))

    def test_move_and_go_to(self):
        s = self.screen()
        s.play("TAB")
        self.paste(s, self.path("a", "one.txt"), self.offered(s), "DOWN", "DOWN", "ENTER")
        s.until(lambda: "one.txt" in s.names(s.right) and "one.txt" not in s.names(s.left))
        self.paste(s, self.path("a", "two.txt"), self.offered(s), "UP", "ENTER")
        s.until(lambda: s.right.location == self.loc("a") and s.cursor(s.right) == "two.txt")
        self.paste(s, self.path("a", "sub"), self.offered(s), "UP", "ENTER")
        s.until(lambda: s.right.location == self.loc("a", "sub"))

    def test_what_is_no_list_of_files_is_a_text(self):
        s = self.screen()
        asked = []
        s.app.dnd._offer = lambda *a: asked.append(a)
        one = self.path("a", "one.txt")
        for said in ("one.txt", "echo x", one + "\nx", one + "\n" + self.path("a", "none.txt"),
                     self.path("a", "none.txt"), "", "\n", '"' + one):
            with self.subTest(said=said):
                s.app.command_line.set("")
                self.paste(s, said)
                self.assertEqual((asked, s.app.overlay), ([], None))
        s.app.command_line.set("prog ")
        self.paste(s, one)
        self.assertEqual((asked, s.app.command_line.value), ([], "prog " + one))

    def test_the_user_went_on(self):
        """The menu waits for a dialog; what the user did meanwhile counts."""
        s = self.screen()
        gate, offered = [], []
        s.app.when_free = lambda fn, *a: gate.append((fn, a))
        s.app.dnd._offer = lambda *a: offered.append(a)
        for step, count in ((None, 1), ("x", 0), ("TAB", 0),
                            (lambda s: s.app.pane.go(self.loc("a", "sub")), 0)):
            with self.subTest(step=step):
                s.app.command_line.set("")
                self.paste(s, self.path("b", "other.txt"))
                s.until(lambda: gate)
                if step is not None:
                    s.play(step)
                s.play()
                fn, args = gate.pop()
                fn(*args)
                self.assertEqual(len(offered), count)
                del offered[:]

    def test_a_held_panel_gets_no_menu(self):
        self.screen()
        self.counting(self.loc("a"))
        s = self.again()
        self.assertTrue(s.left.held)
        with mock.patch.object(s.app, "work", side_effect=AssertionError("looked")):
            s.app.dnd.pasted(s.left, "", self.path("b", "other.txt"))
            with self.assertRaises(AssertionError):
                s.app.dnd.pasted(s.right, "", self.path("b", "other.txt"))

    def test_how_much_is_looked_at(self):
        s = self.screen()
        said = "\n".join(self.path("a", n) for n in ("one.txt", "two.txt"))
        for name, most, count in (("LINES", 1, 0), ("LINES", 2, 1), ("PASTED", len(said) - 1, 0),
                                  ("PASTED", len(said), 1)):
            with self.subTest(name=name, most=most), mock.patch.object(dnd, name, most), \
                    mock.patch.object(s.app, "work") as work:
                s.app.dnd.pasted(s.left, "", said)
                self.assertEqual(work.call_count, count)

    def test_a_way_that_cannot_be_looked_at(self):
        """Nothing behind it is asked for, and it is a text like any other."""
        s = self.screen()
        done = []
        with mock.patch.object(s.app, "work", lambda look, done, failed: done(look())), \
                mock.patch.object(s.app, "when_free", lambda *a: done.append(a)):
            for way, count in ((places.Way(), 1), (places.Way(error="permission"), 0)):
                with mock.patch.object(places, "way", lambda *a, **kw: way):
                    s.app.dnd.pasted(s.left, "", self.path("b", "other.txt"))
                self.assertEqual(len(done), count)
                del done[:]

    @unittest.skipUnless(WINDOWS, "the engine follows links by itself elsewhere")
    def test_the_folder_is_looked_at_when_the_choice_is_made(self):
        """The folder of the panel is a link to another machine by now: made
        before the paste, or while the menu is open."""
        for kind, keys in (("copy", ("DOWN", "ENTER")), ("move", ("DOWN", "DOWN", "ENTER"))):
            for late in (False, True):
                with self.subTest(kind=kind, late=late):
                    name = "y%s%d" % (kind, late)
                    at = self.loc("b", name)
                    self.folder(os.path.join("b", name))
                    eng = self.counting()
                    s = self.screen(self.loc("a"), at)
                    sent = self.jobs(s)
                    if s.app.pane is not s.right:       # the panel that was used last is active
                        s.play("TAB")
                    self.assertEqual(s.app.pane.location, at)

                    def change(_s=None, name=name):
                        os.rmdir(self.path("b", name))
                        self.device_link("b", name)
                        del eng.reached[:]
                    if not late:
                        change()
                    self.paste(s, self.path("a", "one.txt"), self.offered(s),
                               *([change] if late else []) + list(keys)
                               + [s.when(lambda: s.app.overlay is not None), s.shot, "ESCAPE"])
                    frame = s.shots[-1]
                    self.assertIsNotNone(frame.find("is a link that leads"),
                                         frame.text())
                    self.assertEqual((sent, [x for x in eng.reached if x.startswith(at)]), ([], []))
                    self.assertTrue(os.path.exists(self.path("a", "one.txt")))

    def test_every_job_from_here_goes_through_settle(self):
        """The module submits in one place, and that is in what
        ``fileops.settle`` calls when the folder is there."""
        with open(dnd.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())

        def submits(node):
            return sorted(n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
                          and n.attr in ("submit", "board", "submit_to"))
        ways = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and ast.unparse(n.func) == "fileops.settle"]
        self.assertEqual(len(ways), 1)
        then = ast.unparse(ways[0].args[-1])
        inside, = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == then]
        self.assertEqual(submits(inside), ["board", "submit"])
        self.assertEqual(submits(tree), ["board", "submit"])

    def test_files_that_are_here_already(self):
        """And a folder that is pasted into itself."""
        s = self.screen()
        got = []
        for here, said, off in (("a", self.path("a", "one.txt"), True), ("a", self.path("a"), True),
                                ("a", self.path("b", "other.txt"), False)):
            with self.subTest(said=said), \
                    mock.patch.object(dnd, "popup_menu", lambda app, x, y, items: got.append(items)):
                s.app.dnd._offer(s.left, [core.loc_local(said)], [0], ())
                self.assertEqual([i["disabled"] for i in got.pop()
                                  if i and i.get("kind") in ("copy", "move")], [off, off])

    def test_a_path_that_leads_away_is_not_looked_up(self):
        """A paste names no server."""
        linked = self.link("\\\\.\\connav-none\\x", os.path.join("a", "away"), True)
        self.folder(os.path.join("b", "far"))
        self.file(os.path.join("b", "far", "x"), 1)
        eng = self.counting(self.loc("b", "far"))
        s = self.screen()
        s.app.dnd._offer = lambda *a: self.fail("offered")
        del eng.looked[:], eng.listed[:], eng.reached[:]
        said = [self.path("b", "far", "x"), "\\\\.\\connav-none\\x" if WINDOWS else "//connav-none/x"]
        if linked:
            said.append(self.path("a", "away", "x"))
        for one in said:
            with self.subTest(said=one):
                s.app.command_line.set("")
                self.paste(s, one)
                self.assertEqual(s.app.command_line.value, one)
        self.assertEqual([x for x, _f in eng.looked if x.startswith(self.loc("b", "far"))], [])
        self.assertEqual([x for x in eng.reached if x.startswith(self.loc("a", "away"))], [])

    def test_the_words_of_a_terminal(self):
        full = ("C:\\a b\\x", "C:\\y") if WINDOWS else ("/a b/x", "/y")
        texts = ['"%s" "%s"' % full, "%s\n%s\n" % full, '"%s" %s' % full, '"%s"\r\n%s' % full]
        if not WINDOWS:
            texts += ["'/a b/x' '/y'", "/a\\ b/x /y", "/a\\ b/x '/y' "]
        for said in texts:
            with self.subTest(said=said):
                self.assertEqual(dnd.pasted_paths(said), list(full))
        # a sh joins what stands next to a quote
        self.assertEqual(dnd.pasted_paths('"%s"x' % full[0]), None if WINDOWS else [full[0] + "x"])
        for said in ("", "x", "%s\nx" % full[0], '"%s' % full[0], "\\\\x\\y" if WINDOWS
                     else "//x/y", "\\\\?\\C:\\x" if WINDOWS else "~/x", "C:x" if WINDOWS else "x/y"):
            with self.subTest(said=said):
                self.assertIsNone(dnd.pasted_paths(said))


if __name__ == "__main__":
    unittest.main()
