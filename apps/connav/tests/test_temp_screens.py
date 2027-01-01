"""Tests of the temp panels on the screen: what goes into one and by which way,
what its rows do, the rows nobody said yes to, and the list as a file. Then the
links a copy left out. Every test runs at 80x24 and again at 160x50."""
import json
import os
import sys
import threading
import time
from unittest import mock

from connav_support import WINDOWS, Pipe, own_home
from screen_support import Screen, core, inside, unittest
from test_fileops import FileCase
from test_view_edit import YES

from apps.connav import text
from apps.connav.core import places, programs, rename, shells, state
from apps.connav.core.temp import HELD, TempPanels
from apps.connav.features import temp
from apps.connav.ui.viewer import DocumentWindow


class TempCase(FileCase):
    def run_(self, name, pane="left"):
        """A step that runs a command."""
        return lambda s: s.app.commands[name].run(s.app, getattr(s, pane))

    def listed(self, s, panel=1):
        return [row.location for row in s.app.temp.panels.rows(panel)]

    def panel(self, *names):
        """A screen whose left panel is temp panel 1 with ``names`` of ``a``."""
        s = self.screen()
        s.app.temp.add(1, [self.loc("a", name) for name in names], True)
        s.play(lambda s: s.left.go("tmp:1"))
        self.assertEqual(s.left.location, "tmp:1")
        s.app._toasts.clear()
        return s

    def away(self, eng, *parts):
        """The folder ``parts`` is a link to a server for the engine; the text
        of that link."""
        at = self.loc(*parts)
        eng.away.add(at)
        eng.texts[at] = eng.HELD
        return at, eng.HELD


class In(TempCase):
    def test_marked_entries_are_added_and_not_copied(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "INSERT", s.to("sub"), "INSERT", "CTRL_S", s.shot, "4")
        self.assertTrue(s.shots[-1].find(text.t("temp.panel", number=4, count=0)))
        self.assertEqual(self.listed(s, 4), [self.loc("a", "one.txt"), self.loc("a", "sub")])
        self.assertEqual(sent, [])
        self.assertIn(text.t("temp.added", count=2, number=4), self.said(s))
        s.play("CTRL_S", "ENTER")       # the last one that was chosen
        self.assertIn(text.t("temp.known", count=2), " ".join(self.said(s)))

    def test_f5_and_a_drop_into_one_add(self):
        s = self.screen(self.loc("a"), "tmp:2")
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F5", "ENTER")
        self.assertEqual(self.listed(s, 2), [self.loc("a", "one.txt")])
        self.assertEqual(s.names(s.right), ["one.txt"])
        self.assertEqual(sent, [])
        s.play(s.to("two.txt"), "F6", "ENTER")
        self.assertIn(text.t("temp.no_files"), self.said(s))
        self.assertTrue(self.there("a", "two.txt"))
        self.assertEqual(sent, [])

    def test_nothing_is_made_in_one(self):
        s = self.panel("one.txt")
        for key in ("F7", "SHIFT_F4"):
            with self.subTest(key=key):
                s.app._toasts.clear()
                s.play(key)
                self.assertIn(text.t("temp.no_files"), self.said(s))
        self.assertEqual(self.listed(s), [self.loc("a", "one.txt")])

    def test_the_menu_of_places_has_them(self):
        s = self.panel("one.txt")
        self.assertEqual(s.app.temp.places(s.app), [
            (text.t("temp.panel", number=0, count=0), "tmp:0"),
            (text.t("temp.panel", number=1, count=1), "tmp:1")])
        s.play(self.run_("temp.go"), "0")
        self.assertEqual(s.left.location, "tmp:0")

    def test_the_prefix_shows_one(self):
        s = self.screen()
        s.play(*"tmp:7", "ENTER")
        self.assertEqual(s.left.location, "tmp:7")
        s.play("TAB", *"tmp:x", "ENTER")
        self.assertIn(text.t("temp.usage"), self.said(s))

    def test_the_output_of_a_command(self):
        """It runs in the folder of the panel, off the loop; relative paths
        count from there; nobody saw them, so none is confirmed."""
        own_home(self, self.folder("home"))
        script = self.path("list.py")
        self.file("list.py", data=b"import os, sys\nprint('one.txt')\n"
                                  b"print(os.path.join(os.getcwd(), 'sub'))\nprint('')\n"
                                  b"print('two.txt')\nprint(input('x') if 0 else 'no\\0name')\n")
        s = self.screen()
        threads, real = [], programs.output

        def output(*args):
            threads.append(threading.current_thread())
            return real(*args)
        with mock.patch.object(programs, "output", output):
            s.play(lambda s: s.app.temp.prefix(s.app, s.left, '5<"%s" "%s"' % (sys.executable, script)))
        self.assertNotIn(threading.main_thread(), threads)
        self.assertEqual(self.listed(s, 5), [self.loc("a", "one.txt"), self.loc("a", "sub"),
                                             self.loc("a", "two.txt")])
        self.assertFalse(any(row.confirmed for row in s.app.temp.panels.rows(5)))
        self.assertEqual(s.left.location, "tmp:5")
        self.assertIn(text.t("temp.refused", count=1), " ".join(self.said(s)))

    def test_a_command_that_did_not_end_well(self):
        s = self.screen()
        for got, said, rows in (((b"one.txt\n", False, None), text.t("temp.cut"), 1),
                                ((b" \n", True, 3), text.t("temp.failed", status=3), 0),
                                ((b"one.txt\n", True, 3), text.t("temp.added", count=1, number=5), 1)):
            with self.subTest(got=got), mock.patch.object(programs, "output", return_value=got):
                s.app.temp.panels.set(5, [])
                s.app._toasts.clear()
                s.play(lambda s: s.left.go(self.loc("a")))
                s.play(lambda s: s.app.temp.prefix(s.app, s.left, "5<anything"))
                self.assertIn(said, self.said(s))
                self.assertEqual(len(self.listed(s, 5)), rows)

    def test_a_command_that_writes_too_much_or_too_long(self):
        own_home(self, self.folder("home"))
        shell, here = shells.here(), places.start_in(self.engine, core, self.loc("a"))[0]
        self.assertRaises(TypeError, programs.output, shell, "exit 3", self.path("a"), 1, 1, bool)
        many = '"%s" -c "print(5 * chr(120) * 100000)"' % sys.executable
        long = '"%s" -c "import time; print(1, flush=True); time.sleep(60)"' % sys.executable
        got = programs.output(shell, many, here, 1000, 30, lambda: False)
        self.assertEqual((got[0], got[1]), (b"x" * 1000, False))
        ever, since = '"%s" -c "while 1: print(1)"' % sys.executable, time.monotonic()
        got = programs.output(shell, ever, here, 1000, 30, lambda: False)
        self.assertEqual((len(got[0]), got[1]), (1000, False))
        self.assertLess(time.monotonic() - since, 25)           # it was ended at once
        got = programs.output(shell, long, here, 1000, 1.5, lambda: False)
        self.assertEqual((got[0].strip(), got[1]), (b"1", False))
        with mock.patch.object(programs, "_end", side_effect=programs._end) as ended:
            got = programs.output(shell, long, here, 1000, 30, lambda: True)
        self.assertFalse(got[1])
        self.assertEqual(ended.call_count, 1)
        self.assertIsNotNone(got[2])                            # at once, not after a wait
        got = programs.output(shell, "exit 3", here, 1000, 30, lambda: False)
        self.assertEqual(got, (b"", True, 3))

    def test_a_list_file(self):
        self.data(("\ufeffone.txt\r\n%s\r\n\r\nsub\n" % self.path("b", "other.txt")).encode("utf-8"),
                  "a", "mine.temp")
        s = self.screen()
        s.play(s.to("mine.temp"), "ENTER", s.shot, "2")
        self.assertEqual(self.listed(s, 2), [self.loc("a", "one.txt"), self.loc("b", "other.txt"),
                                             self.loc("a", "sub")])
        self.assertEqual(s.left.location, "tmp:2")
        self.assertEqual(s.names(s.left), ["sub", "one.txt", "other.txt"])

    def test_a_list_that_is_too_large_or_empty(self):
        from apps.connav.features import temp
        self.data(b"\n\n", "a", "none.temp")
        self.data(b"one.txt\n" * 100, "a", "much.temp")
        s = self.screen()
        s.play(s.to("none.temp"), "ENTER")
        self.assertIn(text.t("temp.no_paths"), self.said(s))
        with mock.patch.object(temp, "MOST", 100):
            s.play(s.to("much.temp"), "ENTER")
        self.assertIn(text.t("temp.large", name="much.temp", most=0), self.said(s))
        self.assertEqual(s.left.location, self.loc("a"))


class Rows(TempCase):
    def test_enter_goes_to_the_folder(self):
        s = self.panel("two.txt", "sub")
        s.play(s.to("two.txt"), "ENTER")
        self.assertEqual((s.left.location, s.cursor(s.left)), (self.loc("a"), "two.txt"))
        s.play(lambda s: s.left.go("tmp:1"), s.to("sub"), "CTRL_PGUP")
        self.assertEqual((s.left.location, s.cursor(s.left)), (self.loc("a"), "sub"))

    def test_the_folder_of_a_row_is_seen(self):
        s = self.panel("two.txt")
        frame = s.play()                # its end, in the column and in the status row
        self.assertGreaterEqual(frame.text().count(self.path("a")[-10:]), 2, frame.text())
        self.assertIn("origin", s.left.list.views["full"]["fields"])
        s.play("ENTER")
        self.assertNotIn("origin", s.left.list.views["full"]["fields"])

    def test_a_copy_and_a_move_out(self):
        s = self.panel("one.txt", "two.txt")
        s.play(s.to("one.txt"), "F5", "ENTER")
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)
        self.assertEqual(self.listed(s), [self.loc("a", "one.txt"), self.loc("a", "two.txt")])
        s.play(s.to("two.txt"), "F6", "ENTER")
        self.assertTrue(self.there("b", "two.txt"))
        self.assertFalse(self.there("a", "two.txt"))
        self.assertEqual(self.listed(s), [self.loc("a", "one.txt")])

    def test_f8_asks_what_goes(self):
        s = self.panel("one.txt", "two.txt", "three.py")
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F8", s.shot, "ENTER")          # the row
        self.assertTrue(s.shots[-1].find(text.t("temp.delete.row")))
        self.assertTrue(self.there("a", "one.txt"))
        self.assertEqual(self.listed(s), [self.loc("a", "two.txt"), self.loc("a", "three.py")])
        s.play(s.to("two.txt"), "F8", "ESCAPE", "F8", "RIGHT", "RIGHT", "ENTER")
        self.assertEqual(len(self.listed(s)), 2)                # nothing
        self.assertEqual(sent, [])
        s.play(s.to("two.txt"), "SHIFT_DELETE", "LEFT", "ENTER")
        self.assertFalse(self.there("a", "two.txt"))
        self.assertEqual(self.listed(s), [self.loc("a", "three.py")])

    def test_f8_can_delete_the_entry(self):
        s = self.panel("one.txt")
        seen = []
        with mock.patch.object(s.app.board, "submit",
                               side_effect=lambda *a, **kw: seen.append((a, kw))):
            s.play("F8", "RIGHT", "ENTER", s.shot, "ENTER")
        self.assertEqual(seen[0][0][:2], ("delete", ["tmp:1/one.txt"]))
        self.assertTrue(seen[0][1]["trash"])

    def test_a_new_name(self):
        s = self.panel("one.txt")
        s.play("SHIFT_F6", s.shot, *["BACKSPACE"] * 7, *"new.txt", "ENTER")
        self.assertIn("one.txt", s.shots[-1].text())
        self.assertTrue(self.there("a", "new.txt"))
        self.assertEqual(self.listed(s), [self.loc("a", "new.txt")])
        s.play("SHIFT_F5", *["BACKSPACE"] * 7, *"two.dat", "ENTER")
        self.assertTrue(self.there("a", "new.txt") and self.there("a", "two.dat"))

    def test_a_job_touches_the_entries(self):
        """What has one of them open hears of the job."""
        s = self.panel("one.txt")
        for kind, options, more in (("delete", {}, ()), ("rename", {"new_names": ["n"]}, ("n",))):
            self.assertEqual(
                set(s.app.board._touches(kind, ["tmp:1/one.txt"], None, options)),
                {self.loc("a", name) for name in ("one.txt",) + more})

    def test_a_new_name_for_a_row_that_has_gone(self):
        s = self.panel("one.txt")

        def step(s):
            s.app.temp.panels.set(1, [])
            s.app.commands["file.rename"].run(s.app, s.left)
        s.play(step, s.shot, "ESCAPE")
        self.assertIn(text.error("not-found"), " ".join(self.said(s)))
        self.assertTrue(self.there("a", "one.txt"))

    def test_the_viewer_and_the_editor_have_the_real_file(self):
        s = self.panel("one.txt")
        s.play("F3")
        self.assertIsInstance(s.app.front, DocumentWindow)
        self.assertEqual(s.app.front.location, self.loc("a", "one.txt"))
        s.play("ESCAPE", "F4", "y", "F2", "ESCAPE")
        self.assertEqual(self.read("a", "one.txt"), b"y" + b"x" * 30)

    def test_the_paths_are_copied(self):
        s = self.panel("one.txt")
        got = []
        s.app.copy = got.append
        s.play(self.run_("file.copy_paths"))
        self.assertEqual(got, [self.path("a", "one.txt")])

    def test_what_is_gone_stays_until_the_user_says_so(self):
        """Its disk may be back later. A start, a look at the panel and new rows
        take none off; Ctrl+R does, and that is said."""
        s = self.panel("one.txt", "two.txt")
        os.remove(self.path("a", "one.txt"))
        for again in (lambda: s, lambda: (s.app.save_state(), self.again())[1]):
            s = again()
            both = [self.loc("a", "one.txt"), self.loc("a", "two.txt")]
            s.play(lambda s: s.left.go(self.loc("b")), lambda s: s.left.go("tmp:1"),
                   lambda s: s.app.temp.add(1, [both[1]]))
            s.until(lambda: s.left.note)
            s.play(s.to("one.txt"))
            self.assertEqual(self.listed(s), both)
            self.assertEqual(s.left.note, text.t("temp.note.gone", count=1))
            # beside the row, and in the line below the list
            self.assertEqual(s.frames[-1].text().count(text.t("temp.gone")), 2)
            self.assertNotIn(text.t("temp.dropped", count=1, number=1), self.said(s))
        s.play("CTRL_R")
        s.until(lambda: self.listed(s) == [self.loc("a", "two.txt")])
        s.play()
        self.assertIn(text.t("temp.dropped", count=1, number=1), self.said(s))
        self.assertEqual(s.left.note, text.t("temp.note.dropped", count=1))
        self.assertTrue(s.play().find(text.t("temp.note.dropped", count=1)))
        self.assertEqual(s.names(s.left), ["two.txt"])

    def test_two_entries_of_one_name_go_to_their_own_folders(self):
        self.data(b"other", "b", "one.txt")
        s = self.screen()
        s.app.temp.add(1, [self.loc("a", "one.txt"), self.loc("b", "one.txt")], True)
        s.play(lambda s: s.left.go("tmp:1"))
        self.assertEqual(sorted(s.names(s.left)), ["one <2>.txt", "one.txt"])
        s.play(s.to("one <2>.txt"), "ENTER")
        self.assertEqual((s.left.location, s.cursor(s.left)), (self.loc("b"), "one.txt"))

    def test_the_panels_are_read_again_where_the_entries_are(self):
        s = self.panel("one.txt")
        s.play(lambda s: s.right.go(self.loc("a")), "SHIFT_DELETE", "LEFT", "ENTER")
        self.assertNotIn("one.txt", s.names(s.right))

    def test_the_list_is_kept_and_a_yes_is_not(self):
        s = self.panel("one.txt")
        s.app.save_state()
        self.assertEqual(state.load("temp-1"), {"version": 2, "rows": [self.loc("a", "one.txt")]})
        self.assertIsNone(state.load("temp-0"))
        s2 = self.again()
        self.assertEqual(self.listed(s2), [self.loc("a", "one.txt")])
        self.assertFalse(s2.app.temp.panels.rows(1)[0].confirmed)

    def test_a_file_with_anything_in_it(self):
        for data in (5, [], {"panels": 5}, {"panels": {"1": 5, "x": ["y"]}},
                     {"panels": {"1": [5, None, "tmp:2/x", "", self.loc("a", "one.txt")]}}):
            with self.subTest(data=data):
                for n in range(10):             # (a screen that is closed saves)
                    state.remove("temp-%d" % n)
                state.save("temp", data)
                s = self.screen()
                self.assertEqual(self.listed(s), [self.loc("a", "one.txt")]
                                 if isinstance(data, dict) and isinstance(data["panels"], dict)
                                 and data["panels"]["1"] != 5 else [])
        self.assertIn(text.t("temp.left.bad", count=4, number=1), self.said(s))
        for data in (5, {}, {"rows": 5, "left": "x"}, {"rows": {}, "left": -1}, {"left": True}):
            with self.subTest(data=data):
                state.save("temp", {"panels": {"1": [self.loc("a", "one.txt")]}})
                state.save("temp-1", data)
                s = self.screen()               # (what is no such file is as if there were none)
                self.assertEqual(self.listed(s), [] if isinstance(data, dict)
                                 else [self.loc("a", "one.txt")])
                self.assertEqual([one for one in self.said(s) if "state file" in one], [])

    # ---- the state files -------------------------------------------------------------------
    def test_the_one_file_of_before(self):
        """It is read, and goes when the new ones are there; a panel that has its
        own file takes nothing from it."""
        one, two = self.loc("a", "one.txt"), self.loc("a", "two.txt")
        state.save("temp", {"version": 1, "panels": {"1": [one], "2": [one, two]}})
        state.save("temp-2", {"version": 2, "rows": [two]})
        s = self.screen()
        self.assertEqual((self.listed(s, 1), self.listed(s, 2)), ([one], [two]))
        s.app.save_state()
        self.assertIsNone(state.load("temp"))
        self.assertEqual([state.load("temp-%d" % n)["rows"] for n in (0, 1, 2)], [[], [one], [two]])
        s = self.again()
        self.assertEqual((self.listed(s, 1), self.listed(s, 2)), ([one], [two]))

    def test_the_file_of_before_stays_when_a_save_fails(self):
        state.save("temp", {"version": 1, "panels": {"1": [self.loc("a", "one.txt")]}})
        real = state.save
        with mock.patch.object(state, "save", lambda name, data:
                               "full" if name == "temp-1" else real(name, data)):
            s = self.screen()               # (the end of a run of the loop saves)
            s.app.save_state()
        self.assertIn("full", s.app.save_errors)
        self.assertEqual(state.load("temp-2")["rows"], [])
        self.assertEqual(self.listed(self.again()), [self.loc("a", "one.txt")])

    def test_too_much_for_one_file_costs_the_others_nothing(self):
        """The rows that fit are kept, and it is said at the end of the run and
        at the next start."""
        rows = [self.loc("a", "n%02d.txt" % n) for n in range(40)]
        s = self.screen()
        s.app.temp.add(1, rows)
        s.app.temp.add(2, rows[:2])
        with mock.patch.object(temp, "FILE", sum(len(json.dumps(row)) + 4 for row in rows[:25])):
            s.app.save_state()
        said = text.t("temp.left.full", count=15, number=1)
        self.assertEqual(s.app.save_errors, [said])
        s = self.again()
        self.assertEqual((self.listed(s, 1), self.listed(s, 2)), (rows[:25], rows[:2]))
        self.assertIn(said, self.said(s))
        s.app.save_state()
        self.assertNotIn(said, self.said(self.again()))         # once

    def test_what_fits(self):
        """The bound is that of the file as it is written."""
        for row in ("x" * 90, "\u65e5" * 30, "\\\"" * 40, "\udc80" * 20):
            with self.subTest(row[0]), mock.patch.object(temp, "FILE", 5000):
                fits = temp.fitting([row] * 200)
                self.assertLess(fits, 200)
                size = len(json.dumps({"rows": [row] * fits}, indent=1))
                self.assertLess(abs(size - 5000), 500)
                self.assertEqual(temp.fitting([row]), 1)
        self.assertLess(temp.FILE, state.MAX_BYTES)

    def slow(self, module, name, when=lambda *args: True):
        """``module.name`` waits for the event that comes back, on a worker."""
        gate, real = threading.Event(), getattr(module, name)

        def wait(*args, **kw):
            if threading.current_thread() is not threading.main_thread() and when(*args):
                gate.wait(30)
            return real(*args, **kw)
        patch = mock.patch.object(module, name, wait)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(gate.set)
        return gate

    def test_a_list_that_is_being_read(self):
        """The screen is there meanwhile, and says it. What the user adds comes to
        the rest, and a run that ends then loses nothing."""
        one, two, three = (self.loc("a", name) for name in ("one.txt", "two.txt", "three.py"))
        state.save("temp-1", {"version": 2, "rows": [one, two]})
        state.save("temp-2", {"version": 2, "rows": [two]})
        gate = self.slow(state, "load", lambda name, *_: name == "temp-1")
        s = Screen(self.SIZE, "tmp:1", self.loc("b"))
        self.addCleanup(s.app.close)
        s.patient = False
        self.assertTrue(s.until(lambda: s.play().find(text.t("temp.note.reads"))))
        self.assertEqual(s.names(s.left), [])
        self.assertIn((text.t("temp.panel.reads", number=1), "tmp:1"), s.app.temp.places(s.app))
        for name in ("temp.clear", "temp.write", "temp.confirm"):
            self.assertFalse(s.app.commands[name].when(s.app, s.left), name)
        s.app.temp.add(1, [three, one])
        s.app.save_state()
        self.assertEqual(state.load("temp-1")["rows"], [three, one, two])
        self.assertEqual(state.load("temp-2"), {"version": 2, "rows": [two]})
        gate.set()
        s.until(lambda: not s.app.temp.reading)
        s.patient = True
        s.play()
        self.assertEqual((self.listed(s, 1), self.listed(s, 2)), ([three, one, two], [two]))
        self.assertEqual(sorted(s.names(s.left)), ["one.txt", "three.py", "two.txt"])
        self.assertFalse(s.frames[-1].find(text.t("temp.note.reads")))
        self.assertTrue(s.app.commands["temp.clear"].when(s.app, s.left))

    def test_the_cursor_comes_back_to_its_row(self):
        s = self.panel("one.txt", "two.txt", "three.py")
        s.play(s.to("two.txt"))
        s.app.save_state()
        gate = self.slow(state, "load", lambda name, *_: name == "temp-1")
        s = Screen(self.SIZE)
        self.addCleanup(s.app.close)
        s.patient = False
        s.until(lambda: s.play().find(text.t("temp.note.reads")))
        with mock.patch.object(temp, "PIECE", 1):
            gate.set()
            s.until(lambda: not s.app.temp.reading)
        s.patient = True
        s.play()
        self.assertEqual((s.left.location, s.cursor(s.left)), ("tmp:1", "two.txt"))

    def test_a_panel_that_cannot_be_read_costs_the_others_nothing(self):
        one, two = self.loc("a", "one.txt"), self.loc("a", "two.txt")
        for panel in (1, 2):
            state.save("temp-%d" % panel, {"version": 2, "rows": [one, two]})
        real = TempPanels.add

        def add(panels, panel, *args, **kw):
            if panel == 1:
                raise RuntimeError("no")
            return real(panels, panel, *args, **kw)
        with mock.patch.object(TempPanels, "add", add):
            s = self.screen()
            s.until(lambda: not s.app.temp.reading)
        self.assertEqual((self.listed(s, 1), self.listed(s, 2)), ([], [one, two]))
        s.app.save_state()
        self.assertEqual(state.load("temp-1")["rows"], [one, two])

    def test_a_run_that_ends_while_a_list_comes_in(self):
        """All of it is in the file, not what the worker had come to."""
        s = self.screen()
        names = ["one.txt", "two.txt", "three.py", "sub"]
        gate = self.slow(TempPanels, "add", lambda _self, _panel, some, *_: some[0].endswith("two.txt"))
        s.patient = False
        with mock.patch.object(temp, "PIECE", 1):
            s.play(lambda s: s.app.temp._fill(s.left, "\n".join(names).encode(), self.loc("a"), 1))
            s.until(lambda: self.listed(s))
            s.app.save_state()
            self.assertEqual(self.listed(s), [self.loc("a", "one.txt")])
            self.assertEqual(state.load("temp-1")["rows"], [self.loc("a", name) for name in names])
            gate.set()
            s.until(lambda: not s.app.working)
        s.patient = True
        s.play()
        self.assertEqual(len(self.listed(s)), 4)
        self.assertEqual(s.app.temp._coming[1], [])

    def test_the_list_goes_to_a_file(self):
        s = self.panel("one.txt", "sub")
        s.play(self.run_("temp.write"), s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("temp.write.title")))
        self.assertEqual(self.read("b", "list1.temp").decode().splitlines(),
                         [self.path("a", "one.txt"), self.path("a", "sub")])
        self.assertIn("list1.temp", s.names(s.right))

    def test_a_path_with_the_end_of_a_line_in_it_is_left_out(self):
        s = self.panel("one.txt", "two.txt")
        real = s.app.temp.path
        s.app.temp.path = lambda at: real(at).replace("two", "t\nwo")
        s.play(self.run_("temp.write"), "ENTER")
        self.assertEqual(self.read("b", "list1.temp").decode().splitlines(),
                         [self.path("a", "one.txt")])
        self.assertIn(text.t("temp.write.left", count=1), self.said(s))

    def test_empty_it(self):
        s = self.panel("one.txt")
        s.play(self.run_("temp.clear"), s.shot, "ENTER")
        self.assertEqual(len(self.listed(s)), 1)                # No is the default
        s.play(self.run_("temp.clear"), *YES)
        self.assertEqual(self.listed(s), [])
        self.assertTrue(self.there("a", "one.txt"))


class Waiting(TempCase):
    """Rows whose place leads away: the engine looks at none of them, and the
    screen asks for each."""

    def held(self, *names):
        """Temp panel 1 with ``names`` of ``a``, which the engine holds: they
        are behind a link that the stand-in says leads away."""
        eng = self.counting()
        s = self.screen()
        s.app.temp.add(1, [self.loc("a", name) for name in names], True)
        real = {}

        class List(list):
            pass
        s.app.temp.held_of = lambda pane, asked: [n for n in asked if n in real]
        real.update(dict.fromkeys(names))
        s.play(lambda s: s.left.go("tmp:1"))
        return eng, s, real

    def test_a_job_asks_first(self):
        eng, s, held = self.held("one.txt")
        at, said = self.away(eng, "a")
        sent, confirmed = self.submitted(s), []
        s.app.temp.panels.confirm = lambda panel, names, away=(): confirmed.append(
            (panel, names, tuple(away)))
        s.play("F5", s.shot, "ENTER")                           # No
        self.assertTrue(s.shots[-1].find(text.t("temp.ask.title")))
        self.assertEqual((confirmed, sent), ([], []))
        s.play("F5", s.shot, *YES)
        self.assertIn("connav-none", s.shots[-1].text())        # the text of the link
        self.assertEqual(confirmed, [(1, ["one.txt"], ((at, said),))])
        # the yes counts for the row: it is nothing for the panels
        self.assertEqual(s.app.allowed, set())
        self.assertEqual(sent, [])

    def test_each_row_is_asked_about_and_a_no_ends_it(self):
        eng, s, held = self.held("one.txt", "two.txt", "three.py")
        self.away(eng, "a")
        confirmed = []
        s.app.temp.panels.confirm = lambda panel, names, away=(): confirmed.append(names)
        s.play(lambda s: s.app.temp.confirm(s.left, ["one.txt", "two.txt", "three.py"]),
               *YES, s.shot, "ENTER", s.shot)
        self.assertEqual(confirmed, [["one.txt"]])
        self.assertTrue(s.shots[0].find(text.t("temp.ask.title")))
        self.assertFalse(s.shots[1].find(text.t("temp.ask.title")))

    def test_a_row_can_be_taken_off_and_added_elsewhere_without_a_question(self):
        eng, s, held = self.held("one.txt")
        self.away(eng, "a")
        sent = self.submitted(s)        # the entry itself is asked about first
        s.play("F8", "RIGHT", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("temp.ask.title")), s.shots[-1].text())
        self.assertEqual((sent, len(self.listed(s))), ([], 1))
        s.play("F8", "ENTER")
        self.assertEqual(self.listed(s), [])

    def test_a_drop_on_a_folder_asks_first(self):
        """As F5 does, before the menu and before any job."""
        eng, s, held = self.held("one.txt", "two.txt")
        at, said = self.away(eng, "a")
        held.pop("two.txt")
        sent, confirmed = self.submitted(s), []
        s.app.temp.panels.confirm = lambda panel, names, away=(): confirmed.append(
            (panel, names, tuple(away)))

        def drop(s):
            s.app.dnd.on_pane(s.app.dnd.begin(s.left, ["one.txt", "two.txt"]), s.right, None,
                              5, 5, 0)
        s.play(drop, s.shot, "ENTER", s.shot, "ESCAPE")          # No
        self.assertTrue(s.shots[-2].find(text.t("temp.ask.title")), s.shots[-2].text())
        self.assertFalse(s.shots[-1].find(text.t("drop.copy")))
        self.assertEqual((confirmed, sent), ([], []))
        s.play(drop, *YES)
        self.assertEqual((confirmed, sent), ([(1, ["one.txt"], ((at, said),))], []))
        held.clear()                                            # now the menu
        s.play(drop, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("drop.copy").replace("&", "")), s.shots[-1].text())

    @unittest.skipUnless(WINDOWS, "the pipes of Windows")
    def test_the_engine_holds_a_place_nobody_named(self):
        """An entry behind a link to a pipe, out of a list: the row waits, and
        nobody opens the pipe before a yes."""
        pipe = Pipe()
        self.addCleanup(pipe.close)
        if not self.link(pipe.name, os.path.join("a", "ln"), True):
            self.skipTest("no symbolic links here")
        pipe.make()
        s = self.screen()
        s.play(lambda s: s.app.temp._fill(s.left, b"ln\\below\n", s.left.location, 1))
        self.assertEqual(s.left.location, "tmp:1")
        name = s.names(s.left)[0]
        self.assertTrue(s.left.source.row(0)[4] & HELD)
        self.assertTrue(s.play().find(text.t("temp.held")))
        sent = self.submitted(s)
        s.play("F5", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("temp.ask.title")), s.shots[-1].text())
        self.assertEqual(sent, [])
        self.assertIn(pipe.name[3:], "".join(s.shots[-1].text().split()))
        self.assertEqual(s.app.temp.held_of(s.left, [name]), [name])
        self.assertFalse(pipe.opened())


class NobodyChose(TempCase):
    """A row out of a list is a text nobody typed or picked. Whichever way
    takes it, a place that leads away is asked about before anything looks at
    it, and a row that is sent on waits where it arrives."""

    eng = None

    def out_of_a_list(self, *more, link=False):
        """``(engine, screen, location)``: temp panel 1 has the file ``f.txt``
        of ``a/away``, which counts as the root of a network drive (``link``:
        as a link that leads away), and the files ``more`` of ``a``; nobody
        said yes to any."""
        os.makedirs(self.path("a", "away"), exist_ok=True)
        self.file(os.path.join("a", "away", "f.txt"), 5)
        eng = self.eng = self.eng or self.counting()
        at = self.loc("a", "away")
        del eng.network[:]
        eng.away.clear()
        if link:
            self.away(eng, "a", "away")
        else:
            eng.network.append(at)
        s = self.screen()
        for panel in (1, 4):                    # what the last screen left there
            s.app.temp.panels.set(panel, [])
        s.app.temp.panels.add(1, [self.loc("a", "away", "f.txt")]
                              + [self.loc("a", name) for name in more])
        s.play(lambda s: s.left.go("tmp:1"))
        self.assertEqual(s.left.location, "tmp:1")
        self.assertIn("f.txt", s.names(s.left))
        del eng.reached[:], eng.listed[:]
        return eng, s, at

    def ways(self):
        """Every way that opens a row: ``(name, step, what is true after a
        yes)``."""
        def window(s):
            return bool(s.app.documents.windows)

        def drop(s):
            load = s.app.dnd.begin(s.left, ["f.txt"])
            s.app.dnd.on_file(load, mock.Mock(editing=False))

        def there(s):
            return s.left.location == self.loc("a", "away")
        return (("F3", "F3", window), ("F4", "F4", window), ("drop", drop, window),
                ("system", lambda s: s.app.documents.system(s.left), lambda s: self.ran),
                ("enter", "ENTER", there), ("up", lambda s: s.left.up(), there),
                ("many", "ALT_F5", lambda s: self.read_names),
                ("name", ("SHIFT_F6", "CTRL_A", "g", "ENTER"), lambda s: self.sent))

    def test_each_way_asks_first(self):
        patch = mock.patch.object(          # it takes no stand-in for the engine
            rename, "place", lambda *a, **kw: self.read_names.append(a[1]) or ([], False))
        patch.start()
        self.addCleanup(patch.stop)
        for name, step, there in self.ways():
            for yes, link in ((False, False), (True, False), (False, True)):
                with self.subTest(way=name, yes=yes, link=link):
                    eng, s, at = self.out_of_a_list(link=link)
                    self.ran, self.sent, self.read_names = [], self.submitted(s), []
                    s.app.outside.run = lambda *a, **kw: self.ran.append(a)
                    before = []

                    def look(s):
                        before.append(([x for x in eng.reached + eng.listed if x.startswith(at)],
                                       bool(there(s))))
                    s.play(s.to("f.txt"), *step if isinstance(step, tuple) else (step,),
                           *(s.when(lambda: s.app.overlay is not None), s.shot, look),
                           *YES if yes else ("ENTER",), *(look, "ESCAPE"))
                    # the question, with the place or the text of the link
                    self.assertIn("connav-none" if link else at,
                                  "".join("".join(inside(s.shots[-1])).split()))
                    self.assertEqual(before[0], ([], False))
                    if yes:
                        self.assertTrue(before[1][1])
                    else:
                        self.assertEqual(before[1], ([], False))

    def test_a_row_that_is_sent_on_waits_there(self):
        def drop(s):
            s.app.dnd.on_pane(s.app.dnd.begin(s.left, ["f.txt", "one.txt"]), s.right, None, 1, 1, 0)

        for name, marked, steps in (("Ctrl+S", True, ("CTRL_S", "4")), ("drop", False, (drop,)),
                                    ("F5", True, ("F5", "ENTER"))):
            with self.subTest(way=name):
                eng, s, at = self.out_of_a_list("one.txt")
                s.play(lambda s: s.right.go("tmp:4"))
                s.app.temp.panels.confirm(1, ["one.txt"])
                if marked:
                    s.play(s.to("f.txt"), "INSERT", s.to("one.txt"), "INSERT")
                panels, said = s.app.temp.panels, []
                add = panels.add

                def added(panel, locations, confirmed=False, away=()):
                    said.append((list(locations), confirmed))
                    return add(panel, locations, confirmed, away)
                panels.add = added
                s.play(*steps)
                self.assertEqual({row.name: row.confirmed for row in s.app.temp.panels.rows(4)},
                                 {"f.txt": False, "one.txt": True})
                # the engine would refuse to confirm the waiting one; nobody asks it to
                self.assertEqual([yes for rows, yes in said if "tmp:1/f.txt" in rows], [False])
                # nor by the place it stands for, which the engine would confirm
                self.assertEqual([rows for rows, yes in said if yes], [["tmp:1/one.txt"]])
                self.assertEqual([x for x in eng.reached + eng.listed if x.startswith(at)], [])
                self.assertIn(text.t("temp.added", count=2, number=4), " ".join(self.said(s)))

    def test_trust(self):
        _eng, s, _at = self.out_of_a_list("one.txt")
        s.app.temp.panels.confirm(1, ["one.txt"])
        trust = s.app.temp.trust
        self.assertEqual((trust("tmp:1/one.txt"), trust("tmp:1/f.txt"), trust("tmp:1/gone")),
                         (places.PICKED, None, None))
        self.assertEqual((trust(self.loc("a")), trust(self.loc("a"), places.PICKED)),
                         (None, places.PICKED))


class LinksLeftOut(TempCase):
    """A copy that follows links leaves one that leads away as it is."""

    LOG = "network-link"

    def ended(self, s, *links, **kw):
        """The end of a copy of ``a/sub`` to ``b`` whose log names ``links``."""
        from apps.connav.core.jobs import LogLine
        from apps.connav.features import _links
        lines = []
        for at in links:
            values = dict.fromkeys(LogLine._fields)
            values.update(number=len(lines), kind="skipped", code="network-link", path=at,
                          detail="copied as a link", link=(at, "\\\\.\\connav-none\\x"),
                          reason="server")
            lines.append(LogLine(**{k: values[k] for k in LogLine._fields}))
        job = mock.Mock(state="done", id=0)
        s.app.board.jobs.whole_log = lambda _id: lines
        s.play(lambda s: _links.offer(s.app, job, [self.loc("a", "sub")], self.loc("b"), None, ()),
               *kw.get("keys", (s.shot, "ESCAPE")))

    def test_the_user_hears_which_and_may_leave_it(self):
        s = self.screen()
        sent = self.submitted(s)
        at = self.loc("a", "sub", "ln")
        self.ended(s, at, keys=(s.shot, "ENTER"))
        self.assertIn("connav-none", s.shots[-1].text())
        self.assertTrue(s.shots[-1].find(text.t("links.title")))
        self.assertEqual((sent, s.app.allowed), ([], set()))

    def test_each_link_has_its_own_question(self):
        """The first box only says which they are."""
        s = self.screen()
        sent = self.submitted(s)
        self.ended(s, self.loc("a", "sub", "ln"), keys=YES + (s.shot, "ENTER"))
        self.assertTrue(s.shots[-1].find(text.t("links.title")))
        self.assertEqual((sent, s.app.allowed), ([], set()))

    def test_a_yes_copies_what_the_link_leads_to(self):
        """The link itself is copied by then; it is written over only when it
        is still that link."""
        eng = self.counting()
        s = self.screen()
        sent = self.submitted(s)
        at, to = self.loc("a", "sub", "ln"), self.loc("b", "sub", "ln")
        held = "\\\\.\\connav-none\\x"
        os.makedirs(self.path("b", "sub"))
        self.folder(os.path.join("a", "sub", "ln"))
        self.folder(os.path.join("b", "sub", "ln"))
        eng.away.add(to)
        eng.texts[to] = held
        self.ended(s, at, keys=YES + (s.shot,) + YES)
        self.assertIn("connav-none", s.shots[-1].text())
        self.assertEqual(sent[0][:3], ("copy", [at], self.loc("b", "sub")))
        self.assertEqual(sent[0][3], {"away": ((at, held),), "name": "ln", "follow_links": True,
                                      "exists": "overwrite"})
        self.assertIn((at, "network-link", held), {tuple(b) for b in s.app.allowed})

    def test_a_copy_that_is_something_else_by_now_stays(self):
        self.counting()
        s = self.screen()
        sent = self.submitted(s)
        os.makedirs(self.path("b", "sub", "ln"))
        at = self.loc("a", "sub", "ln")
        self.ended(s, at, keys=YES + YES)
        self.assertEqual(sent, [])
        self.assertIn(text.t("links.elsewhere", path=at), self.said(s))

    @unittest.skipUnless(WINDOWS, "the pipes of Windows")
    def test_the_copy_itself(self):
        """F5 with "follow links" on a folder with a link to a pipe: the pipe
        is not opened, and the user hears of the link."""
        pipe = Pipe()
        self.addCleanup(pipe.close)
        if not self.link(pipe.name, os.path.join("a", "sub", "ln"), True):
            self.skipTest("no symbolic links here")
        pipe.make()
        s = self.screen()
        s.play(s.to("sub"), "F5", *["TAB"] * 4, " ", "ENTER", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("links.title")), s.shots[-1].text())
        self.assertIn(pipe.name[3:], "".join(s.shots[-1].text().split()))
        self.assertTrue(self.there("b", "sub", "deep"))
        self.assertFalse(pipe.opened())

    def test_a_copy_without_such_a_link_says_nothing(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("sub"), "F5", *["TAB"] * 4, " ", "ENTER", s.shot)
        self.assertIs(sent[0][3]["follow_links"], True)
        self.assertFalse(s.shots[-1].find(text.t("links.title")))
        self.assertTrue(self.there("b", "sub", "deep"))


def large(case):
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__module__": __name__})


for _case in (In, Rows, Waiting, LinksLeftOut):
    globals()[_case.__name__ + "Large"] = large(_case)
del _case

if __name__ == "__main__":
    unittest.main()
