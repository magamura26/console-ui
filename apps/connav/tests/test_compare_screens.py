"""Tests of the compare on the screen: its form and its window, the plan box and the
run of a plan, the difference of two files, the duplicates and the quick compare.
Every test runs at 80x24 and again at 160x50. (What the engine finds and does is
tested in ``test_compare.py`` and in the engine.)"""
import os
import threading
from unittest import mock

from connav_support import WINDOWS
from screen_support import core, unittest
from test_fileops import FileCase

from apps.connav import text
from apps.connav.core import jobs
from apps.connav.features import compare as feature
from apps.connav.features import duplicates as twice
from apps.connav.ui import compare_view, jobs_view
from apps.connav.ui.compare_view import CompareWindow
from apps.connav.ui.duplicates_view import DuplicatesWindow
from apps.connav.ui.pair_view import PairWindow
from apps.connav.ui.results import ResultsWindow
from apps.connav.ui.viewer import DocumentWindow

THEN = 1600000000 * 10 ** 9
SECOND = 10 ** 9


class CompareCase(FileCase):
    def setUp(self):
        super().setUp()
        real = core.sync_run

        def run(eng, plan, options):
            # what a test deletes never goes into the trash of the user
            if core.sync_info(eng, plan)[8] and options.get("trash", True):
                self.addCleanup(self.fail, "a test puts nothing in the trash of the user")
                raise AssertionError("trash")
            return real(eng, plan, options)
        patch = mock.patch.object(core, "sync_run", run)
        patch.start()
        self.addCleanup(patch.stop)
        for side in ("l", "r"):
            os.makedirs(self.path(side, "sub"))

    def put(self, rel, data=b"x", seconds=0):
        name = os.path.join(*rel.split("/"))
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        self.file(name, data=data, mtime=THEN + seconds * SECOND)

    def every_state(self):
        self.put("l/same"), self.put("r/same")
        self.put("l/new", b"new", 10), self.put("r/new", b"old", 0)
        self.put("l/old", b"old", 0), self.put("r/old", b"new", 10)
        self.put("l/size", b"1"), self.put("r/size", b"22")
        self.put("l/left"), self.put("r/right")
        self.put("l/sub/deep", b"1234"), self.put("r/sub/deep", b"1234")
        self.put("l/sub/more"), self.put("l/gone/x")

    def panels(self):
        return self.screen(self.loc("l"), self.loc("r"))

    def compared(self, s=None, **last):
        """A screen with the window of a compare of the two panels."""
        s = s or self.panels()
        s.app.compares._last = last
        s.play("SHIFT_F3", s.shot, "ENTER")
        return s, self.window(s)

    def window(self, s, kind=CompareWindow):
        self.assertIsInstance(s.app.front, kind, self.said(s))
        return s.app.front

    def rows(self, win):
        return {row.path: row for row in win.cmp.rows(win.id, 0, win.count)}

    def on(self, path):
        """A step of ``play``: the cursor on the row ``path``."""
        def step(s):
            win = self.window(s)
            rows = win.cmp.rows(win.id, 0, win.count)
            win.move([row.path for row in rows].index(path))
        return step

    def tree(self, side):
        """``{path: bytes}`` of every file below a side."""
        out = {}
        for folder, _folders, files in os.walk(self.path(side)):
            for name in files:
                with open(os.path.join(folder, name), "rb") as f:
                    out[os.path.relpath(os.path.join(folder, name), self.path(side))] = f.read()
        return out

    def twice(self, s, **last):
        """The window of a search for duplicates in the two panels."""
        s.app.duplicates._last = last
        s.play(lambda s: s.app.post(s.app.duplicates.ask, s.app, s.app.pane),
               s.when(lambda: s.app.overlay is not None), s.shot, "ENTER")
        return self.window(s, DuplicatesWindow)

    def run_plan(self, s, *keys):
        """The keys that say yes in the plan box."""
        s.play(*keys, "LEFT", s.shot, "ENTER")


class Comparing(CompareCase):
    def test_what_is_wrong_in_the_form(self):
        s = self.panels()
        for last, field, why in (
                ({"tolerance": "x"}, "cmp.tolerance", "cmp.bad_tolerance"),
                ({"offset": "99999999"}, "cmp.offset", "cmp.bad_offset"),
                ({"ignore": "x" * 5000}, "cmp.ignore", "mask.long"),
                ({"include": "[z-a]"}, "cmp.include", "error.invalid-mask")):
            with self.subTest(field):
                s.app.compares._last = last
                got = []
                real = feature.form_dialog

                def form(app, title, fields, validate=None, _got=got, _real=real, **kw):
                    values = {f["id"]: f["value"] for f in fields}
                    _got.append(validate(values))
                    return None
                with mock.patch.object(feature, "form_dialog", form):
                    s.play("SHIFT_F3")
                self.assertEqual(got, [feature.at_field(text.t(field), text.t(why, most=1000))])
        self.assertIs(s.app.front, s.app.panels)
        # and it is on the screen, and the form stays
        s.app.compares._last = {"tolerance": "x"}
        s.play("SHIFT_F3", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("cmp.bad_tolerance")[:11]))

    def test_seconds(self):
        for said, meant in (("2", 2), ("-3600", -3600), ("+1:30", 5400), ("-0:00:05", -5),
                            ("", None), ("1:99", None), ("--1", None), ("1.5", None)):
            self.assertEqual(feature.seconds(said), meant, said)

    def test_each_state(self):
        self.every_state()
        s, win = self.compared()
        self.assertTrue(s.shots[0].find(text.t("cmp.title")))
        s.play("*")
        states = {path: row.state for path, row in self.rows(win).items()}
        self.assertEqual({path: states[path] for path in (
            "same", "new", "old", "size", "left", "right", "sub/deep", "sub/more")}, {
            "same": "equal", "new": "left-newer", "old": "right-newer", "size": "different",
            "left": "left-only", "right": "right-only", "sub/deep": "equal",
            "sub/more": "left-only"})
        frame = s.play("END", "HOME")
        for state in ("equal", "left-newer", "right-newer", "different", "left-only",
                      "right-only"):
            sign = compare_view.SIGNS[state][0]
            self.assertTrue(frame.find("%s%s " % (
                sign, " " + text.t("cmp.count." + state) if self.SIZE[0] > 120 else "")), state)
        s.play(self.on("size"))
        self.assertTrue(s.frames[-1].find(text.t("cmp.state.different")))
        self.assertEqual(s.app.board.entries, [])       # no job of the jobs window

    def test_a_filter_and_a_fold_keep_the_cursor(self):
        self.every_state()
        s, win = self.compared()
        s.play("*", self.on("sub/more"), "1")           # the equal ones go
        self.assertNotIn("same", self.rows(win))
        self.assertEqual(win.current.path, "sub/more")
        s.play("CTRL_F10")
        self.assertEqual(win.current.path, "sub/more")
        s.play("/")
        self.assertEqual(win.current.path, "sub")       # the folder that hides it
        s.play("0", "RIGHT", "DOWN", "LEFT")
        self.assertEqual(win.current.path, "sub")
        s.play("t")
        self.assertIn("gone/x", self.rows(win))
        self.assertTrue(all(row.open is None for row in self.rows(win).values()))

    def test_the_difference_of_two_files(self):
        self.put("l/a", b"one\ntwo\n"), self.put("r/a", b"one\n2\n")
        s, win = self.compared()
        frame = s.play(self.on("a"), "ENTER")
        pair = self.window(s, PairWindow)
        self.assertEqual(pair.view.change_count(), 1)
        self.assertTrue(frame.find("two"))
        s.play("ESCAPE")
        self.assertIs(s.app.front, win)
        s.play("ESCAPE")
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(s.app.compares.windows, [])

    def test_f10_quits_from_every_window(self):
        """Escape is the key that closes them, F10 the way out of ConNAV."""
        self.put("l/a", b"one\ntwo\n"), self.put("r/a", b"one\n2\n")
        s, win = self.compared()
        gone = []
        s.app.quit_hooks.append(lambda app: gone.append(app.front) or False)

        def quits(front):
            self.assertEqual(s.app.hotkeys.action_of("F10").id, "connav.quit")
            s.play("F10")
            self.assertIs(s.app.front, front)
            self.assertIs(gone[-1], front)

        quits(win)
        s.play(self.on("a"), "ENTER")
        quits(self.window(s, PairWindow))
        self.assertEqual(s.app.hotkeys.action_of("F3").id, "pair.close")
        s.play("ESCAPE", "ESCAPE")
        self.put("r/again", b"one\n2\n")
        quits(self.twice(s))
        s.play("ESCAPE")
        s.play("ALT_F7", "ENTER")
        quits(self.window(s, ResultsWindow))
        s.play("ESCAPE")
        s.play(s.to("a"), "F3")
        quits(self.window(s, DocumentWindow))
        self.assertIn("3" + text.t("bar.doc.close"), s.app.hotkeys.text(s.app.cols))
        s.play("ESCAPE")
        self.assertIs(s.app.front, s.app.panels)
        self.assertEqual(len(gone), 5)

    def test_a_file_one_side_has_is_viewed(self):
        self.put("l/a", b"only here")
        s, _win = self.compared()
        self.assertTrue(s.play(self.on("a"), "F3").find("only here"))
        self.assertEqual(len(s.app.documents.windows), 1)

    def test_one_side_in_the_other(self):
        self.put("l/a"), self.put("l/sub/a")
        s, win = self.compared(self.screen(self.loc("l"), self.loc("l", "sub")))
        self.assertTrue(win.info.overlap)
        s.play("F2", "F5", "F8")
        self.assertIsNone(s.app.overlay)
        self.assertTrue(s.frames[-1].find(text.t("cmp.overlap.short")[:30]))

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_link_that_leads_away_is_asked_about(self):
        os.mkdir(self.path("l", "far"))
        self.device_link("l", "far", "link")
        s, win = self.compared(links="follow")
        started = []
        with mock.patch.object(win.cmp, "start", lambda *a, **kw: started.append(kw) or win.id):
            s.play("*", self.on("far/link"), "ENTER", s.shot, "ESCAPE")
            self.assertEqual(started, [])               # No is what Escape and Enter say
            with mock.patch.object(s.app, "ask_yes", lambda *a, **kw: True), \
                    mock.patch.object(s.app.board, "submit",
                                      lambda *a, start, **kw: start() and None):
                s.play("ENTER")
        ((at, _said),) = started[0]["away_left"]
        self.assertEqual((at, started[0]["away_right"]), (self.loc("l", "far", "link"), ()))

    @unittest.skipIf(WINDOWS, "Windows has no such names")
    def test_a_name_with_control_characters(self):
        bad = "a\x1b[2J\n\u202eb"
        self.put("l/" + bad), self.put("l/sub/copy"), self.put("r/" + bad, b"yy")
        s, win = self.compared()
        s.play(self.on(bad), "F5", s.shot, "ESCAPE", "ENTER", s.shot)
        self.window(s, PairWindow)
        s.play("ESCAPE", "ESCAPE")
        self.put("r/again", b"yy")
        self.twice(s)
        s.shot()
        self.assertTrue(s.shots[-1].find("\\x1b[2J\\x0a\\u202eb"))
        for frame in s.shots:
            self.assertFalse(frame.find("\u202e"))
            self.assertFalse(frame.find("\x1b"))
        self.assertTrue(s.shots[1].find("\\x1b[2J\\x0a\\u202eb"))

    def test_a_name_with_a_direction_mark(self):
        bad = "a\u202eb"
        self.put("l/" + bad), self.put("r/" + bad, b"yy")
        s, _win = self.compared()
        s.play(self.on(bad), s.shot, "F5", s.shot, "ESCAPE")
        for frame in s.shots[1:]:
            self.assertTrue(frame.find("a\\u202eb"))
            self.assertFalse(frame.find("\u202e"))


class Plans(CompareCase):
    def test_one_row_through_the_plan_box(self):
        self.every_state()
        s, win = self.compared()
        self.run_plan(s, self.on("new"), "F5", s.shot)
        self.assertTrue(s.shots[1].find(text.t("plan.replaces", count=1)[:40]))
        self.assertEqual(self.read("r", "new"), b"new")
        self.assertEqual(self.read("r", "size"), b"22")
        self.assertEqual(self.rows(win)["new"].state, "equal")
        self.assertEqual([e.job.kind for e in s.app.board.entries], ["sync"])

    def test_cancel_is_the_default(self):
        self.every_state()
        s, win = self.compared()
        before = self.tree("l"), self.tree("r")
        s.play("F2", "ENTER", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("cmp.rule.mirror-right")))
        s.play(self.on("left"), "F8", "ENTER")
        s.play(self.on("right"), "F6", "ESCAPE")
        self.assertEqual((self.tree("l"), self.tree("r")), before)
        self.assertEqual(s.app.board.entries, [])
        self.assertIs(s.app.front, win)

    def test_a_mirror_and_then_all_is_equal(self):
        self.every_state()
        s, win = self.compared()

        # Cancel, then round to the first field, the trash
        s.play("F2", "ENTER", s.shot, "RIGHT", " ", s.shot, "LEFT", "LEFT", "ENTER")
        self.assertTrue(s.shots[1].find("[x] " + text.t("plan.option.trash")))
        self.assertTrue(s.shots[2].find("[ ] " + text.t("plan.option.trash")))
        self.assertTrue(s.shots[2].find("Deleted for good"))
        self.assertEqual(self.tree("l"), self.tree("r"))
        self.assertEqual({row.state for row in self.rows(win).values()}, {"equal"})
        s.play("CTRL_R", "*")
        self.assertEqual({row.state for row in self.rows(win).values()}, {"equal"})

    def test_a_plan_that_is_out_of_date_is_not_run(self):
        self.every_state()
        s, win = self.compared()

        def change(_s):
            win.cmp.exclude(win.id, [win.current.id])
        s.play(self.on("new"), "F5", change, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("cmp.void.title")))
        self.assertEqual(self.read("r", "new"), b"old")
        self.assertEqual(s.app.board.entries, [])

    def test_a_name_that_is_taken_since(self):
        self.put("l/a", b"mine")
        s, _win = self.compared()

        def taken(_s):
            self.put("r/a", b"theirs")
        s.play(self.on("a"), "F5", taken, "LEFT", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("error.taken-since")))
        self.assertEqual(self.read("r", "a"), b"theirs")

    def test_no_key_counts_while_a_plan_is_made(self):
        self.every_state()
        s, win = self.compared()
        s.play(self.on("new"))
        sel, token = win.sel, win.wait()
        s.play("DOWN", "F8", "x")
        self.assertEqual((win.sel, win.waiting is token), (sel, True))
        s.play("ESCAPE")
        self.assertIsNone(win.waiting)
        self.assertFalse(win.arrived(token))

    def test_a_plan_that_takes_long(self):
        """It is made on a worker, with a box that gives it up."""
        self.every_state()
        s, win = self.compared()
        gate, real, dropped = threading.Event(), win.cmp.plan, []
        self.addCleanup(gate.set)
        drop = win.cmp.drop

        def slow(*args):
            gate.wait(20)
            return real(*args)

        def let_go(_s):
            self.assertIsNone(win.waiting)
            gate.set()
        s.patient = False
        with mock.patch.object(win.cmp, "plan", slow), \
                mock.patch.object(win.cmp, "drop", lambda plan: dropped.append(plan) or drop(plan)):
            s.play(self.on("new"), "F5", s.when(lambda: s.app._blockers), s.shot, "ESCAPE",
                   let_go, s.when(lambda: dropped))
        s.patient = True
        s.play()
        self.assertTrue(s.shots[-1].find(text.t("cmp.planning")[:20]))
        self.assertIs(s.app.front, win)
        self.assertIsNone(s.app.overlay)
        self.assertEqual(self.read("r", "new"), b"old")

    def test_what_a_sync_says_of_a_change(self):
        def line(detail):
            return jobs.LogLine("changed", "a", 0, detail, "note", 0, None, None)
        job = mock.Mock(kind="sync")
        self.assertEqual(jobs_view._details(job, line("deleted before that: 2\na/x\na/y")), [
            ("  " + text.t("job.sync.deleted", count=2), ""), ("    ", "a/x"), ("    ", "a/y")])
        self.assertEqual(jobs_view._details(job, line("what went is not it\nin the trash: C:/t")),
                         [("  " + text.t("job.sync.trash") + " ", "C:/t")])
        self.assertEqual(jobs_view._details(job, line("the entry is not what it was")), [])
        job = mock.Mock(kind="copy")
        self.assertEqual(jobs_view._details(job, line("deleted before that: 1")), [])


class LinksAndContent(CompareCase):
    def links(self):
        """A new link, one with another text and one that goes; what they hold."""
        self.put("far/f", b"far")
        for at, to in (("l/new", "far"), ("l/other", "far"), ("r/other", "sub"), ("r/link", "far")):
            if not self.link(os.path.join("..", to), at, True):
                self.skipTest("no symbolic links here")
        return os.path.join("..", "far")

    def test_the_choice_and_the_option_of_the_form(self):
        self.put("l/a")
        s = self.panels()
        seen = []
        real = feature.form_dialog

        def form(app, title, fields, **kw):
            seen.append({field["id"]: field for field in fields})
            return real(app, title, fields, **kw)
        with mock.patch.object(feature, "form_dialog", form):
            s.play("SHIFT_F3", s.shot, "ENTER")
        links, verify = seen[0]["links"], seen[0]["verify"]
        self.assertEqual((links["kind"], links["value"], verify["kind"], verify["value"]),
                         ("radio", "leave", "check", False))
        self.assertEqual(links["choices"], [(name, text.t("cmp.links." + name))
                                            for name in ("leave", "follow", "copy")])
        options = self.window(s).options
        self.assertEqual((options["links"], options["verify"]), ("leave", False))
        s, win = self.compared(links="copy", verify=True)
        self.assertEqual((win.options["links"], win.options["verify"]), ("copy", True))

    def test_links_through_the_plan_box(self):
        held = self.links()
        s, win = self.compared(links="copy")
        s.play(self.on("other"), "ENTER")
        self.assertIn(text.t("cmp.link_texts", left=held, right=os.path.join("..", "sub")), self.said(s))
        s.play(self.on("new"), "F3")
        self.assertIn(text.t("cmp.link_text", target=held), self.said(s))
        self.assertIs(s.app.front, win)
        # (the trash off; then the last of the three steps)
        s.play("F2", "ENTER", "RIGHT", " ", s.shot, "END", s.shot, "LEFT", "LEFT", "ENTER")
        first, last = s.shots[-2:]
        self.assertTrue(first.find(text.t("plan.links", count=1)))
        self.assertTrue(first.find(text.t("plan.relinks", count=1)[:40]))
        self.assertTrue(first.find(text.t("plan.step.delete-link.right")))
        self.assertTrue(last.find(text.t("plan.step.replace-link.right") + "  other  -> " + held))
        self.assertEqual([os.readlink(self.path("r", name)) for name in ("new", "other")], [held] * 2)
        self.assertFalse(os.path.lexists(self.path("r", "link")))
        self.assertEqual((self.read("far", "f"), os.listdir(self.path("far"))), (b"far", ["f"]))
        self.assertEqual({row.state for row in self.rows(win).values()}, {"equal"})

    def test_a_link_is_left_out_unless_the_form_says_so(self):
        self.links()
        self.put("l/a", b"a")
        s, _win = self.compared()
        s.play("F2", "ENTER", "RIGHT", "RIGHT", "RIGHT", " ", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(compare_view.reason("not-compared")[:20]))
        self.assertTrue(os.path.lexists(self.path("r", "link")))

    def test_what_the_plan_box_says_of_the_files(self):
        self.put("l/a", b"new", 10), self.put("r/a", b"old")
        s, win = self.compared(verify=True)
        s.play(self.on("a"), "F5", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("plan.verify")[:40]))
        s, win = self.compared()
        real, rows = win.cmp.plan_info, win.cmp.left_out

        def bare(plan):
            return real(plan)._replace(unnumbered=(False, True), left_out=1)

        def left(plan, lo, hi):
            return rows(plan, lo, hi) + [core_step("no-links", "junction")]

        def core_step(what, path):
            return feature._compare.Step(what, None, 0, path, None, None, 0, 0, None)
        with mock.patch.object(win.cmp, "plan_info", bare), mock.patch.object(win.cmp, "left_out", left):
            s.play(self.on("a"), "F5", s.shot, "LEFT", "LEFT", " ", s.shot, "ESCAPE")
        said, listed = s.shots[-2:]
        self.assertFalse(said.find(text.t("plan.verify")[:40]))
        self.assertFalse(said.find(text.t("plan.unnumbered.left")[:40]))
        self.assertTrue(said.find(text.t("plan.unnumbered.right")[:40]))
        self.assertTrue(listed.find("junction"))
        self.assertTrue(listed.find(text.t("error.no-links")[:20]))


class Twice(CompareCase):
    def test_duplicates_to_a_temp_panel(self):
        self.put("l/one", b"twice"), self.put("l/sub/two", b"twice"), self.put("r/three", b"twice")
        self.put("r/other", b"other")
        s = self.panels()
        win = self.twice(s)
        self.assertEqual((win.count, win.groups), (4, [(5, 3, 3)]))
        self.assertIsNone(win.current)                  # the header of the group
        s.play("F5", "DOWN", "ENTER", "1")              # all but the first
        self.assertEqual(sorted(row.location for row in s.app.temp.panels.rows(1)),
                         sorted([self.loc("l", "sub", "two"), self.loc("r", "three")]))
        self.assertEqual(s.pane.temp, 1)

    def test_mounts_are_a_choice_where_the_system_tells_them(self):
        self.put("l/one", b"twice"), self.put("l/sub/two", b"twice")
        real, form = twice.form_dialog, []

        def shown(app, title, fields, **kw):
            form.append({field["id"]: field for field in fields})
            return real(app, title, fields, **kw)
        for known in (None, False, True):
            s = self.panels()
            started = []
            find = s.app.compares.cmp.find_duplicates
            with mock.patch.object(twice, "_MOUNTS", known), \
                    mock.patch.object(twice, "form_dialog", shown), \
                    mock.patch.object(s.app.compares.cmp, "find_duplicates",
                                      lambda at, **kw: started.append(kw) or find(at, **kw)):
                win = self.twice(s, enter_mounts=True)
            field = form[-1].get("enter_mounts")
            said = s.shots[0].find(text.t("dup.enter_mounts")[:30])
            if known is None:           # Windows: a mounted volume is a link
                self.assertEqual((field, bool(said)), (None, False))
            else:
                self.assertEqual((field["value"], field.get("enabled", True), bool(said)),
                                 (known, known, True))
            self.assertEqual(started[0].get("enter_mounts"), True if known else None)
            self.assertEqual(win.groups, [(5, 2, 2)])
        self.assertEqual(twice._MOUNTS, None if WINDOWS else twice.sys.platform.startswith("linux"))

    def test_the_way_to_a_duplicate(self):
        self.put("l/one", b"twice"), self.put("l/sub/two", b"twice")
        s = self.panels()
        win = self.twice(s, proof="hash")
        self.assertTrue(s.frames[-1].find(text.t("dup.only_sums")[:50]))
        s.play("DOWN", "DOWN")
        name = core.loc_name(win.current.location)
        s.play("ENTER")
        self.assertEqual(s.cursor(), name)

    def test_the_file_that_stays_is_in_no_list(self):
        """One place is in the other: the same file comes by two ways."""
        self.put("l/sub/one", b"twice"), self.put("l/two", b"twice")
        s = self.panels()
        cmp = s.app.compares.cmp
        id = cmp.find_duplicates([self.loc("l"), self.loc("l", "sub")])  # noqa: A001
        cmp.jobs.wait(id, 10)
        rows = cmp.duplicates(id, 0, 10)
        left = s.app.duplicates.locations(id, True)
        self.assertNotIn(rows[0].location, left)
        self.assertEqual(len(left), 1)
        cmp.forget(id)


class Quick(CompareCase):
    def test_the_panels_are_marked(self):
        self.every_state()
        s = self.panels()
        before = {job.id for job in s.app.board.jobs.all()}

        def quick(s):
            s.app.post(s.app.compares.quick, s.app, s.app.pane)
        s.play(quick)
        self.assertEqual(s.marked(s.left), ["gone", "left", "new", "size"])
        self.assertEqual(s.marked(s.right), ["old", "right", "size"])
        self.assertTrue(any(text.t("cmp.quick.marked", left=4, right=3) in said
                            for said in self.said(s)))
        self.assertEqual([job for job in s.app.board.jobs.all() if job.id not in before], [])

    def test_a_key_stops_it(self):
        self.every_state()
        s = self.panels()
        cmp = s.app.compares.cmp
        real = cmp.start

        def start(*args, **kw):
            id = real(*args, **kw)      # noqa: A001
            cmp.jobs.pause(id)
            return id
        cmp.start = start
        s.busy = True

        def quick(s):
            s.app.post(s.app.compares.quick, s.app, s.app.pane)
        # nothing is waited for: the key comes while it is under way
        s.play(quick, s.when(lambda: s.app.overlay is not None or not s.app.board.quiet), "x")
        if s.marked(s.left):
            self.skipTest("the compare was over before it could be paused")
        self.assertEqual((s.marked(s.left), s.marked(s.right)), ([], []))
        self.assertTrue(s.app.command_empty())          # the key went nowhere else


def large(case):
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__module__": __name__})


for _case in (Comparing, Plans, LinksAndContent, Twice, Quick):
    globals()[_case.__name__ + "Large"] = large(_case)
del _case

if __name__ == "__main__":
    unittest.main()
