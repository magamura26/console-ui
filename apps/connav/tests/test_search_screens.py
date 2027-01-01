"""Tests of the search and what is near it: the form of Find files and what is
wrong with a pattern, the window of the results, the filter of a panel, the
colour groups, the sizes of folders and how sizes are written. Every test runs at 80x24 and again at
160x50."""
import datetime
import os
import threading
import time
from unittest import mock

from console_ui import i18n

from screen_support import core, unittest
from test_fileops import FileCase

from apps.connav import text
from apps.connav.core import state
from apps.connav.features.find import Searches
from apps.connav.ui import facts, sizes
from apps.connav.ui.results import ResultsWindow
from apps.connav.ui.viewer import DocumentWindow

DAY = 86400 * 10 ** 9


class SearchCase(FileCase):
    def setUp(self):
        super().setUp()
        self.data(b"nothing\nhere is a needle in it\nand a Needle\n", "a", "sub", "hay.txt")
        self.data(b"needle", "a", "sub", "deep", "low.txt")

    def form(self, s, *more, **fields):
        """Fill in the form with ``fields`` and press Enter; the frame of the
        form goes to ``s.shots``. ``more``: keys instead of the Enter."""
        s.app.searches._last = dict({"mask": "*", "contains": "", "search": "plain", "case": False,
                                     "words": False, "every_line": True, "encoding": "auto",
                                     "scope": "here", "depth": "", "folders": True,
                                     "follow_links": False}, **fields)
        s.play("ALT_F7", s.shot, *(more or ("ENTER",)))

    def window(self, s):
        self.assertIsInstance(s.app.front, ResultsWindow)
        return s.app.front

    def found(self, s):
        return sorted(os.path.relpath(core.loc_path(row.location), self.path("a"))
                      for row in self.window(s).rows)


class Finding(SearchCase):
    def test_a_mask(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play("ALT_F7", s.shot, *["BACKSPACE"], *"*.txt", "ENTER", s.shot)
        self.assertTrue(s.shots[0].find(text.t("find.files.title")))
        self.assertEqual(self.found(s), sorted(
            ["one.txt", "two.txt", os.path.join("sub", "hay.txt"),
             os.path.join("sub", "deep", "low.txt")]))
        self.assertEqual(sent[0][:3], ("find", [self.loc("a")], None))
        self.assertTrue(s.shots[1].find(text.t("found.count", count=4)))
        self.assertEqual(s.app.board.entries, [])       # it is no job of the jobs window
        self.assertEqual(s.app.searches.masks, ["*.txt"])

    def test_every_line_with_a_text(self):
        s = self.screen()
        self.form(s, contains="needle")
        rows = self.window(s).rows
        self.assertEqual(sorted((core.loc_name(r.location), r.line) for r in rows),
                         [("hay.txt", 2), ("hay.txt", 3), ("low.txt", 1)])
        self.assertTrue(s.play().find("hay.txt:2"))
        self.assertTrue(s.play().find("here is a needle in it"))
        s.play("ESCAPE")
        self.form(s, contains="needle", every_line=False, case=True)
        self.assertEqual(len(self.window(s).rows), 2)

    def test_bytes_and_a_pattern(self):
        s = self.screen()
        self.form(s, contains="6e 65 65 64", search="hex")
        self.assertEqual({r.offset for r in self.window(s).rows}, {0, 18})
        self.assertTrue(s.play().find("hay.txt:0x12"))
        s.play("ESCAPE")
        self.form(s, contains=r"^and \w+ N", search="regex", case=True)
        self.assertEqual([r.line for r in self.window(s).rows], [3])

    def test_the_marked_entries_and_both_panels(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("sub"), "INSERT")
        self.form(s)                    # what is marked is what is meant
        self.assertEqual(sent[-1][1], [self.loc("a", "sub")])
        s.play("ESCAPE", "CTRL_M")
        s.left.list.clear_selection()
        self.form(s, scope="both")
        self.assertEqual(sent[-1][1], [self.loc("a"), self.loc("b")])

    def test_everywhere(self):
        """The drives are the business of the engine: no source is named, and
        this test does not search them."""
        s = self.screen()
        seen = []
        with mock.patch.object(s.app.board, "submit",
                               side_effect=lambda *a, **kw: seen.append((a, kw))):
            self.form(s, scope="all")
        (kind, sources), options = seen[0]
        self.assertEqual((kind, sources, options["more"]["roots"], options["away"]),
                         ("find", [], True, ()))
        self.assertIs(s.app.front, s.app.panels)        # no job, no window

    def test_the_levels(self):
        s = self.screen()
        self.form(s, depth="0")
        self.assertEqual(self.found(s), ["one.txt", "sub", "three.py", "two.txt"])
        s.play("ESCAPE")
        self.form(s, "ENTER", s.shot, "ESCAPE", depth="x")
        self.assertTrue(s.shots[-1].find(text.t("find.bad_depth")))

    def test_the_pattern_is_checked_on_a_worker(self):
        """And the form comes back with the reason, and with what it had."""
        s = self.screen()
        threads, real = [], s.app.searches.finder.check

        def check(**options):
            threads.append(threading.current_thread())
            return real(**options)
        s.app.searches.finder.check = check
        self.form(s, "ENTER", s.shot, "ESCAPE", contains="a(b", search="regex")
        self.assertNotIn(threading.main_thread(), threads)
        self.assertEqual(len(threads), 1)
        self.assertTrue(s.shots[-1].find(text.t("find.files.title")))
        self.assertTrue(s.shots[-1].find(text.t("error.invalid-pattern")))
        self.assertTrue(s.shots[-1].find("a(b"))
        self.assertIs(s.app.front, s.app.panels)

    def test_a_pattern_that_is_too_large_names_a_number_that_is_not(self):
        s = self.screen()
        self.form(s, "ENTER", s.shot, "ESCAPE", contains="x.{0,3000}y", search="regex")
        try:
            s.app.searches.finder.check(contains="x.{0,3000}y", search="regex")
        except core.EngineError as e:
            said = Searches.why(e)
        self.assertIn(".{0,N}", said)
        number = int(said.split("may be ")[1].split(",")[0])
        shot = " ".join(s.shots[-1].text().split())
        self.assertIn(str(number), shot)
        s.app.searches.finder.check(contains="x.{0,%d}y" % number, search="regex")

    def test_a_link_is_not_followed_unless_the_form_says_so(self):
        if not self.link(self.path("a", "sub"), os.path.join("b", "ln"), True):
            self.skipTest("no symbolic links here")
        s = self.screen(self.loc("b"), self.loc("a"))
        self.form(s, mask="hay.txt")
        self.assertEqual(self.window(s).rows, [])
        self.assertTrue(s.play().find(text.t("found.none")))
        s.play("ESCAPE")
        self.form(s, mask="hay.txt", follow_links=True)
        self.assertEqual(len(self.window(s).rows), 1)

    def test_the_filter_of_a_search(self):
        s = self.screen()
        self.form(s, "TAB", "ENTER", "ESCAPE", "ESCAPE")
        got = Searches.options(dict(s.app.searches._last, facts={"size_min": 25}))
        self.assertEqual(got["size_min"], 25)
        s.app.searches._last["facts"] = {"size_min": 25}
        s.play("ALT_F7", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("find.facts", facts=text.t("facts.size"))))
        self.assertEqual(self.found(s), ["one.txt", os.path.join("sub", "hay.txt")])

    def test_what_was_looked_for_is_kept(self):
        s = self.screen()
        self.form(s, mask="*.txt", contains="needle")
        s.play("ESCAPE")
        s.app.leave()
        s.app.save_state()
        self.assertEqual(state.load("find"), {"version": 1, "masks": ["*.txt"],
                                              "texts": ["needle"]})
        self.assertEqual(self.again().app.searches.texts, ["needle"])


class Results(SearchCase):
    def at(self, s, name):
        """The cursor on the first result with this name."""
        win = self.window(s)
        win.sel = next(i for i, r in enumerate(win.rows) if core.loc_name(r.location) == name)
        return win

    def test_enter_goes_to_the_entry_and_the_results_stay(self):
        s = self.screen()
        self.form(s, mask="low.txt")
        win = self.at(s, "low.txt")
        s.play("ENTER")
        self.assertEqual((s.left.location, s.cursor(s.left)),
                         (self.loc("a", "sub", "deep"), "low.txt"))
        self.assertIs(s.app.front, s.app.panels)
        s.play(lambda s: s.app.commands["find.windows"].run(s.app, s.app.pane))
        self.assertIs(s.app.front, win)

    def test_f3_shows_the_line(self):
        self.data(b"line\n" * 400 + b"the needle\n" + b"line\n" * 400, "a", "long.txt")
        s = self.screen()
        self.form(s, contains="needle", mask="long.txt")
        s.play("F3")
        self.assertIsInstance(s.app.front, DocumentWindow)
        self.assertTrue(s.play().find("the needle"))
        s.play("ESCAPE")
        s.play("F4")
        self.assertTrue(s.app.front.editing)
        self.assertTrue(s.play().find("the needle"))

    def test_f3_on_bytes(self):
        self.data(b"\0" * 100_000 + b"needle" + b"\0" * 100_000, "a", "long.bin")
        s = self.screen()
        self.form(s, contains="6e6565646c65", search="hex", mask="long.bin")
        s.play("F3")
        self.assertTrue(s.play().find("needle"), s.frames[-1].text())

    def test_all_into_a_temp_panel(self):
        """Each entry once, whatever number of its lines was found."""
        s = self.screen()
        got = []
        s.app.copy = got.append
        self.form(s, contains="needle")
        s.play("CTRL_C")
        self.assertEqual(len(got[0].splitlines()), 2)
        s.play("F5", "3")
        self.assertEqual(s.left.location, "tmp:3")
        self.assertEqual(s.names(s.left), ["hay.txt", "low.txt"])
        self.assertTrue(all(row.confirmed for row in s.app.temp.panels.rows(3)))

    def ten(self):
        """A screen with ten results, the names f0.txt to f9.txt; the window."""
        self.folder("ten")
        for n in range(10):
            self.data(b"needle", "ten", "f%d.txt" % n)
        s = self.screen(self.loc("ten"), self.loc("b"))
        self.form(s)
        win = self.window(s)
        self.assertEqual(len(win.rows), 10)
        return s, win

    def test_rows_are_selected_as_in_a_panel(self):
        s, win = self.ten()
        s.play("INSERT", "DOWN", "INSERT")
        self.assertEqual((win.marks, win.sel), ({0, 2}, 3))
        said = i18n.t("files.selected", n="2")
        self.assertIn(said, win.title_text())
        self.assertTrue(s.app.desk_mode.window_of(win).title.endswith("[%s]" % said))
        s.play("KP_STAR")
        self.assertEqual(win.marks, set(range(10)) - {0, 2})
        s.play("SHIFT_KP_MINUS", "SHIFT_DOWN", "SHIFT_DOWN", "SHIFT_UP")
        self.assertEqual((win.marks, win.sel), ({3, 4, 5}, 4))
        s.play("HOME", "SHIFT_END")
        self.assertEqual((len(win.marks), win.sel), (10, 9))
        s.play("-", "BACKSPACE", *"f[0-3].txt", "ENTER")
        self.assertEqual(sorted(win._name(win.rows[n]) for n in win.marks),
                         ["f%d.txt" % n for n in range(4, 10)])
        s.play("SHIFT_KP_MINUS", "+", *["BACKSPACE"] * 10, *"f7.*", "ENTER")
        self.assertEqual([win._name(win.rows[n]) for n in win.marks], ["f7.txt"])
        s.play("SHIFT_KP_MINUS")
        self.assertNotIn("[", win.title_text())
        # the right button selects, and draws over rows
        x, y = win.x + 3, win.y
        s.play(("MOUSE_DOWN", x, y + 1, 2), ("MOUSE_DRAG", x, y + 4, 2), ("MOUSE_UP", x, y + 4, 2))
        self.assertEqual(win.marks, {1, 2, 3, 4})
        s.play(("MOUSE_DOWN", x, y + 2, 2), ("MOUSE_UP", x, y + 2, 2))
        self.assertEqual(win.marks, {1, 3, 4})
        s.play(("MOUSE_DOWN", x, y + 6, 0), ("MOUSE_UP", x, y + 6, 0))
        self.assertEqual((win.marks, win.sel), ({1, 3, 4}, 6))
        frame = s.play("HOME")
        self.assertNotEqual(frame.cell(x, y + 1)[1:], frame.cell(x, y + 2)[1:])     # it shows
        self.assertEqual(frame.cell(x, y + 1)[1:], frame.cell(x, y + 3)[1:])

    def test_the_selected_ones_into_a_temp_panel(self):
        s, win = self.ten()
        s.play("KP_PLUS", "BACKSPACE", *"f[135].txt", "ENTER", "F5", "3")
        self.assertEqual(s.left.location, "tmp:3")
        self.assertEqual(s.names(s.left), ["f1.txt", "f3.txt", "f5.txt"])
        self.assertEqual(self.said(s)[-1], text.t("temp.added", count=3, number=3))
        s.play(lambda s: s.app.desk.lift(s.app.desk_mode.window_of(win)), "SHIFT_KP_MINUS",
               "F5", "4")
        self.assertEqual(len(s.names(s.left)), 10)      # none is selected: all of them
        self.assertEqual(self.said(s)[-1], text.t("temp.added", count=10, number=4))

    def test_two_lines_of_a_file_are_one_row(self):
        s = self.screen()
        self.form(s, contains="needle")
        win = self.window(s)
        both = [n for n, row in enumerate(win.rows) if win._name(row) == "hay.txt"]
        self.assertEqual(len(both), 2)
        for n in both:
            win.mark(n, n)
        s.play("F5", "3")
        self.assertEqual(s.names(s.left), ["hay.txt"])
        self.assertEqual(self.said(s)[-1], text.t("temp.added", count=1, number=3))

    def test_a_search_that_works_can_be_stopped(self):
        s = self.screen()
        s.busy = True
        ids = []
        real = s.app.board.jobs.submit

        def submit(*args, **kw):
            ids.append(real(*args, **kw))
            s.app.board.jobs.pause(ids[-1])
            return ids[-1]
        s.app.board.jobs.submit = submit
        self.form(s)
        win = self.window(s)
        self.assertTrue(s.app.commands["found.stop"].enabled(s.app, win))
        s.play("DELETE")
        s.until(lambda: win.over)
        self.assertEqual(win.job.state, "cancelled")
        self.assertTrue(s.play().find(text.t("job.state.cancelled")))
        self.assertFalse(s.app.commands["found.stop"].enabled(s.app, win))
        s.play("ESCAPE")
        self.assertEqual(s.app.searches.windows, [])
        self.assertIsNone(s.app.board.jobs.get(ids[0]))

    def test_closing_the_window_ends_the_search(self):
        s = self.screen()
        s.busy = True
        real = s.app.board.jobs.submit

        def submit(*args, **kw):
            id = real(*args, **kw)  # noqa: A001
            s.app.board.jobs.pause(id)
            return id
        s.app.board.jobs.submit = submit
        self.form(s)
        entry = self.window(s).entry
        s.play("ESCAPE")
        s.until(lambda: entry.over)
        self.assertEqual(s.app.board.quiet, [])

    def test_a_search_does_not_keep_connav_open(self):
        s = self.screen()
        s.busy = True
        real = s.app.board.jobs.submit

        def submit(*args, **kw):
            id = real(*args, **kw)  # noqa: A001
            s.app.board.jobs.pause(id)
            return id
        s.app.board.jobs.submit = submit
        self.form(s)
        entry = self.window(s).entry
        self.assertTrue(s.app.board.may_leave(s.app))
        ended, cancel = [], s.app.board.jobs.cancel
        s.app.board.jobs.cancel = lambda id: ended.append(id) or cancel(id)
        s.app.board.close()
        self.assertEqual(ended, [entry.id])     # and the end of ConNAV ends it

    def test_what_could_not_be_searched_is_in_the_log(self):
        eng = self.counting()
        s = self.screen()
        self.form(s)
        win = self.window(s)
        self.assertIsNotNone(eng)
        s.play("l", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("jobs.log", title="")))
        self.assertTrue(s.shots[-1].find(win.entry.title[-12:] + " "))     # it is cut at the left


class Filters(FileCase):
    def test_a_mask_and_a_size(self):
        s = self.screen()
        s.play(lambda s: s.app.commands["view.filter"].run(s.app, s.left),
               *"*.txt", "TAB", *"15", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("filter.title")))
        self.assertEqual(s.names(s.left), ["..", "sub", "one.txt"])
        self.assertEqual((s.left.tab.mask, s.left.tab.facts), ("*.txt", {"size_min": 15}))
        self.assertTrue(s.play().find("{*.txt; %s}" % text.t("facts.size")))
        self.assertTrue(s.app.commands["view.filter"].checked(s.app, s.left))
        s.play("CTRL_R")
        self.assertEqual(s.names(s.left), ["..", "sub", "one.txt"])

    def test_a_heavy_mask_is_not_the_work_of_the_loop_thread(self):
        """The engine matches the names on a thread of its own; only whether
        it is a mask is asked here."""
        s = self.screen()
        asked, match = [], core.mask_match

        def counted(mask, name, *args):
            asked.append(name)
            return match(mask, name, *args)
        with mock.patch.object(core, "mask_match", counted):
            s.play("CTRL_I", lambda s: s.app.overlay is not None, "ESCAPE",
                   lambda s: s.left.set_filter("*a" * 2000 + "b", None))
        self.assertEqual(s.names(s.left), ["..", "sub"])
        self.assertLessEqual(set(asked), {"x"})
        self.assertTrue(s.play().find("*a*ab}"))

    def test_a_size_alone_stands_in_the_title(self):
        s = self.screen()
        s.left.set_filter(None, {"size_min": 15})
        self.assertTrue(s.play().find("{%s}" % text.t("facts.size")))

    def test_the_key_and_an_empty_form(self):
        s = self.screen()
        s.left.set_filter("*.txt", {"size_min": 15})
        s.play("CTRL_I", s.shot, *["BACKSPACE"] * 5, "TAB", *["BACKSPACE"] * 2, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("filter.title")))
        self.assertEqual((s.left.tab.mask, s.left.tab.facts), (None, None))
        self.assertEqual(len(s.names(s.left)), 5)

    def test_what_is_no_size_is_said_in_the_form(self):
        s = self.screen()
        s.play("CTRL_I", "TAB", *"ten", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("facts.bad_size", text="ten")))
        self.assertIsNone(s.left.tab.facts)

    def test_a_picked_date_and_an_age(self):
        """The date fields open the calendar and still take "7d"."""
        old = datetime.datetime(2020, 2, 28, 12).timestamp()
        for name, at in (("one.txt", old), ("two.txt", time.time()), ("three.py", time.time())):
            os.utime(self.path("a", name), (at, at))
        end = int(datetime.datetime(2020, 3, 1).timestamp()) * 10 ** 9 - 1
        s = self.screen()
        s.play("CTRL_I", *["TAB"] * 4, *"2020-03-01", "F4", s.shot, "LEFT", "ENTER", s.shot, "ENTER")
        self.assertTrue(s.shots[-2].find("March 2020"))
        self.assertTrue(s.shots[-1].find("2020-02-29"))
        self.assertEqual(s.left.tab.facts, {"mtime_max_ns": end})
        self.assertEqual(s.names(s.left), ["..", "sub", "one.txt"])
        s.left.set_filter(None, None)
        s.play("CTRL_I", *["TAB"] * 3, *"7d", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find("7d"))
        ago = s.left.tab.facts["mtime_min_ns"]
        self.assertLess(abs(time.time() - 7 * 86400 - ago / 1e9), 60)
        self.assertEqual(s.names(s.left), ["..", "sub", "three.py", "two.txt"])
        s.left.set_filter(None, None)
        s.play("CTRL_I", *["TAB"] * 3, *"7x", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(i18n.t("date.wrong", form="YYYY-MM-DD hh:mm", text="7x")))
        self.assertIsNone(s.left.tab.facts)

    def test_it_belongs_to_the_tab_and_is_kept(self):
        s = self.screen()
        s.left.set_filter(None, {"size_min": 15})
        s.app.save_state()
        s2 = self.again()
        self.assertEqual(s2.left.tab.facts, {"size_min": 15})
        self.assertEqual(s2.names(s2.left), ["..", "sub", "one.txt", "three.py"])

    def test_a_filter_that_is_set_while_a_folder_opens(self):
        self.data(b"x" * 5000, "b", "large.bin")
        s = self.screen()
        real = s.left._listing

        def listing(*args, **kw):       # the user is faster than the folder
            source = real(*args, **kw)
            s.left.set_filter(None, {"size_min": 4096})
            return source
        s.left._listing = listing
        s.play(lambda s: s.left.go(self.loc("b")))
        self.assertEqual((s.left.location, s.names(s.left)), (self.loc("b"), ["..", "large.bin"]))

    def test_facts_out_of_a_file(self):
        for data, want in (
                (None, None), ([], None), ({"size_min": "x"}, None), ({"size_min": -1}, None),
                ({"size_min": True}, None), ({"size_min": 2 ** 70}, None), ({"other": 1}, None),
                ({"size_min": 5, "attrs_set": 1 << 40}, {"size_min": 5}),
                ({"mtime_min_ns": -5}, {"mtime_min_ns": -5})):
            with self.subTest(data=data):
                self.assertEqual(facts.valid(data), want)

    def test_what_is_typed(self):
        empty = {f["id"]: f["value"] for f in facts.fields(None) if "id" in f}

        def of(**kw):
            return facts.of(dict(empty, **kw))
        self.assertIsNone(of())
        for said, want in (("100", 100), ("20k", 20480), ("1.5M", 3 << 19), ("2 GiB", 2 << 30),
                           ("0", 0)):
            self.assertEqual(of(size_min=said), {"size_min": want}, said)
        for said in ("x", "-1", "1.5.5", "9" * 30, "1kk"):
            with self.subTest(said=said), self.assertRaises(ValueError):
                of(size_max=said)
        day = datetime.datetime(2020, 2, 28)
        first = int(day.timestamp()) * 10 ** 9
        end = int(datetime.datetime(2020, 2, 29).timestamp()) * 10 ** 9 - 1
        self.assertEqual(of(date_min="2020-02-28", date_max="2020-02-28"),
                         {"mtime_min_ns": first, "mtime_max_ns": end})
        for said in ("2020-02-30", "yesterday", "28.2.2020", "9999999h x"):
            with self.subTest(said=said), self.assertRaises(ValueError):
                of(date_min=said)
        ago = of(date_min="7d")["mtime_min_ns"]
        self.assertLess(abs(time.time() - 7 * 86400 - ago / 1e9), 60)
        with self.assertRaises(ValueError):
            of(size_min="2k", size_max="1k")

    def test_the_form_shows_what_it_got(self):
        """What comes out of the form goes in again and comes out the same."""
        end = int(datetime.datetime(2020, 2, 29).timestamp()) * 10 ** 9 - 1
        minute = int(datetime.datetime(2020, 2, 29, 13, 5).timestamp()) * 10 ** 9 - 1
        for given in ({"size_min": 1536, "size_max": 3 << 30}, {"mtime_max_ns": end},
                      {"mtime_max_ns": minute}, {"mtime_min_ns": end + 1},
                      {"mtime_min_ns": minute + 1}, {"flags_set": 0x1}):
            fields = facts.fields(given)
            if "flags_set" in given:
                given = {"flags_set": next(b for n, o, b, _m in facts._BITS if n == "hidden")}
                fields = facts.fields(given)
            with self.subTest(given=given):
                self.assertEqual(facts.of({f["id"]: f["value"] for f in fields if "id" in f}),
                                 given)

    def test_the_attributes(self):
        os.chmod(self.path("a", "one.txt"), 0o400)
        self.addCleanup(os.chmod, self.path("a", "one.txt"), 0o600)
        empty = {f["id"]: f["value"] for f in facts.fields(None) if "id" in f}
        s = self.screen()
        s.left.set_filter(None, facts.of(dict(empty, readonly="yes")))
        s.play()
        self.assertEqual(s.names(s.left), ["..", "sub", "one.txt"])
        s.left.set_filter(None, facts.of(dict(empty, readonly="no")))
        s.play()
        self.assertEqual(s.names(s.left), ["..", "sub", "three.py", "two.txt"])


class Colours(FileCase):
    def test_a_group_of_the_user(self):
        s = self.screen()
        self.assertEqual(s.left.list.classify("three.py"), s.right.list.classify("three.py"))
        s.play(lambda s: s.app.commands["options.colours"].run(s.app, s.left),
               "INSERT", *"*.py", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find("*.py"))
        self.assertEqual(s.left.list.classify("three.py"), "own-accent")
        self.assertNotEqual(s.left.list.classify("one.txt"), "own-accent")
        self.assertNotEqual(s.left.list.classify("x.py", None, 1 << 0), None)
        self.assertEqual(state.load("colours"), {"version": 1, "groups": [["*.py", "accent"]]})
        pane = s.app.new_pane(s.left.tab.copy() if hasattr(s.left.tab, "copy") else s.left.tab)
        self.assertEqual(pane.list.classify("three.py"), "own-accent")
        s.app.drop_pane(pane)
        s2 = self.again()
        self.assertEqual(s2.left.list.classify("three.py"), "own-accent")

    def test_the_first_that_fits_counts_and_what_is_none_is_left_out(self):
        state.save("colours", {"version": 1, "groups": [
            ["*.py", "danger"], ["*", "info"], ["", "info"], ["*.c", "no colour"], 5, ["x"]]})
        s = self.screen()
        self.assertEqual(s.app.colours.groups, [("*.py", "danger"), ("*", "info")])
        self.assertEqual(s.left.list.classify("three.py"), "own-danger")
        self.assertEqual(s.left.list.classify("one.txt"), "own-info")
        s.play(lambda s: s.app.commands["options.colours"].run(s.app, s.left),
               "DOWN", "u", "ESCAPE")
        self.assertEqual(s.left.list.classify("three.py"), "own-info")


class Sizes(FileCase):
    def test_f3_on_a_folder(self):
        self.data(b"x" * 1000, "a", "sub", "x")
        self.data(b"x" * 24, "a", "sub", "deep", "y")
        s = self.screen()
        s.play(s.to("sub"), "F3", s.shot)
        self.assertEqual(s.left.size_text("sub"), text.t("size.known", size="1.00 KiB (1,024 B)"))
        self.assertTrue(s.shots[-1].find("1.00 KiB (1,024 B)"))         # the status row
        self.assertEqual(self.column(s, "sub"), "1.00 KiB")
        self.assertEqual(s.app.board.entries, [])
        self.assertIs(s.app.front, s.app.panels)
        s.play("ENTER", "BACKSPACE", "CTRL_PGUP")
        self.assertIsNone(s.left.size_text("sub"))      # another folder was there
        self.assertEqual(self.column(s, "sub"), "Folder")

    def column(self, s, name, pane=None):
        """What the size column of a panel has in the row ``name``."""
        lst = (pane or s.left).list
        row = s.play().row(lst.y + lst._geo().by + lst.source.index_of(name) - lst.top)
        _kind, at, wide = next(f for f in lst._geo().spans[0] if f[0] == "size")
        said = row[lst.x + 1 + at:][:wide]
        self.assertEqual(said, said.strip().rjust(wide))
        return said.strip()

    def test_a_counted_size_stays_until_a_quick_view_covers_the_panel(self):
        self.data(b"x" * 2048, "a", "sub", "x")
        s = self.screen()
        s.play(s.to("sub"), "F3", "CTRL_R")
        self.assertEqual(self.column(s, "sub"), "2.00 KiB")
        s.play("TAB", "CTRL_L", "CTRL_L")               # the info panel is no quick view
        self.assertEqual(self.column(s, "sub"), "2.00 KiB")
        s.play("CTRL_Q", "CTRL_Q")
        self.assertEqual(self.column(s, "sub"), "Folder")
        self.assertIsNone(s.left.size_text("sub"))

    def test_the_order_by_size_goes_by_what_was_counted(self):
        self.data(b"x" * 5000, "a", "sub", "x")
        self.folder(os.path.join("a", "tub"))
        self.folder(os.path.join("a", "zub"))
        self.data(b"x" * 9000, "a", "zub", "x")
        self.file("a/big.bin", 7000)
        s = self.screen()
        said = []
        real = s.app.say
        s.app.say = lambda line, *a, **kw: (said.append(line), real(line, *a, **kw))[1]
        apart = text.t("size.apart", name="Folders first", key=s.app.key_hint("sort.dirs_first"))
        s.play("CTRL_R", "CTRL_F6", s.to("sub"), s.shot)
        self.assertEqual(s.names(s.left)[1:5], ["zub", "tub", "sub", "big.bin"])
        self.assertEqual(said, [])                      # nothing is counted, nobody counts
        self.assertEqual(s.left.sizes, {})
        s.play("INSERT", s.to("zub"), "INSERT", s.to("sub"),
               lambda s: s.app.commands["folder.size"].run(s.app, s.left))
        self.assertTrue(s.play().find(apart))
        self.assertEqual(s.names(s.left)[1:5], ["zub", "sub", "tub", "big.bin"])
        self.assertEqual(s.left.list.current_name(), "sub")
        self.assertEqual(sorted(s.left.list.selected_names()), ["sub", "zub"])
        self.assertEqual((self.column(s, "zub"), self.column(s, "sub")), ("8.79 KiB", "4.88 KiB"))
        self.assertEqual(said, [apart])
        s.play("CTRL_F10")                              # ascending; it is not said again
        self.assertEqual(s.names(s.left)[1:4], ["tub", "sub", "zub"])
        s.play("CTRL_F10", "CTRL_F11")
        self.assertEqual(s.names(s.left)[1:4], ["zub", "big.bin", "sub"])
        self.assertEqual((s.names(s.left)[-1], said), ("tub", [apart]))
        # a count that runs, or that left something out, has no place
        s.left.set_size("zub", None)
        s.left.set_size("sub", 5000, 1)
        s.play()
        self.assertEqual(s.names(s.left)[-3:], ["zub", "tub", "sub"])
        s.left.set_size("sub", 5000)
        s.play()
        self.assertEqual(s.names(s.left)[1:3], ["big.bin", "sub"])
        s.play("TAB", "CTRL_Q", "CTRL_Q")               # the quick view ends the sizes
        self.assertEqual(s.names(s.left)[-3:], ["zub", "tub", "sub"])

    def test_marked_folders_count_in_the_total(self):
        self.data(b"x" * 2018, "a", "sub", "x")
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", s.to("sub"), "INSERT")
        self.assertTrue(s.play().find(i18n.t("files.over", size="30 B")))
        s.play(lambda s: s.app.commands["folder.size"].run(s.app, s.left))
        shot = s.play()
        self.assertTrue(shot.find("2.00 KiB (2,048 B)"))
        self.assertFalse(shot.find(i18n.t("files.over", size="")))

    def test_the_modes_by_the_key_and_the_mouse(self):
        self.file("a/one.txt", 1234567)
        want = {"auto_binary": "1.18 MiB", "auto_decimal": "1.23 MB",
                "exact_bytes": "1,234,567", "dynamic": "1,234,567"}
        s = self.screen()
        s.play("CTRL_R")
        lst = s.left.list
        _kind, at, _wide = next(f for f in lst._geo().spans[0] if f[0] == "size")

        def right_click(_s):
            s.app.panels.on_click(s.app, lst.x + 3 + at - s.app.panels.x,
                                  lst.y + lst._geo().hy - s.app.panels.y, 2)
        for n, mode in enumerate(sizes.MODES[1:] + sizes.MODES[:1]):
            s.play(right_click if n % 2 else "SHIFT_F8", s.shot)
            self.assertEqual((sizes.mode, s.right.list.size_mode), (mode, mode))
            self.assertEqual(self.column(s, "one.txt"), want[mode])
            self.assertEqual(state.settings()["size_display_mode"], mode)
            self.assertTrue(s.shots[-1].find(text.t("size.mode." + mode)[:20]))
        self.assertEqual(lst.sort_key, "name")
        s.play("SHIFT_F8")
        self.assertEqual(self.again().left.list.size_mode, "auto_decimal")
        self.assertIsNone(state.change_settings({"size_display_mode": ["x"]}))
        self.assertEqual(self.again().left.list.size_mode, "auto_binary")

    def test_the_marked_folders(self):
        self.folder(os.path.join("a", "zz"))
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", s.to("sub"), "INSERT", s.to("zz"), "INSERT",
               lambda s: s.app.commands["folder.size"].run(s.app, s.left))
        self.assertEqual((s.left.size_text("sub"), s.left.size_text("zz")),
                         (text.t("size.known", size="0 B"),) * 2)
        self.assertIsNone(s.left.size_text("one.txt"))

    def test_a_link_among_the_marked_is_not_counted(self):
        if not self.link(self.path("b"), os.path.join("a", "ln"), True):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play(s.to("ln"), "INSERT", s.to("sub"), "INSERT",
               lambda s: s.app.commands["folder.size"].run(s.app, s.left))
        self.assertIsNotNone(s.left.size_text("sub"))
        self.assertIsNone(s.left.size_text("ln"))

    def test_what_could_not_be_counted_is_said(self):
        s = self.screen()
        job = mock.Mock(id=1, errors=1, skipped=1)
        s.app.board.jobs.results = lambda _id, *a: [("x", 1, 1, 2048)]

        def submit(*args, **kw):
            kw["done"](job)
            return mock.Mock()
        with mock.patch.object(s.app.board, "submit", submit), \
                mock.patch.object(s.left, "set_size") as said:
            s.app.sizes.count(s.left, "sub", self.loc("a", "sub"))
        self.assertEqual(said.call_args_list[0], mock.call("sub", 2048, 2))


def large(case):
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__module__": __name__})


for _case in (Finding, Results, Filters, Colours, Sizes):
    globals()[_case.__name__ + "Large"] = large(_case)
del _case

if __name__ == "__main__":
    unittest.main()
