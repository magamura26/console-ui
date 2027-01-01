"""Tests of the compare, the plans and the search for duplicates through the
binding. (What the states are, what is never entered, and what a run does about
a change is tested in the engine.)"""
import os
import shutil
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core, idle

from console_ui.widgets_files import DIR  # noqa: E402

from apps.connav import text  # noqa: E402
from apps.connav.core import compare, engine, jobs, temp  # noqa: E402

THEN = 1600000000 * 10**9
SECOND = 10**9


class CompareTree(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.cmp = compare.Comparer(self.jobs)
        self.kept = []
        self.addCleanup(self._quiet)
        for side in ("l", "r"):
            os.makedirs(self.path(side, "sub"))

    def _quiet(self):
        for id in self.kept:
            self.cmp.forget(id)
        for job in self.jobs.all():
            if not job.ended:
                self.jobs.cancel(job.id)
        self.assertTrue(idle(), "an engine thread stays")

    def put(self, rel, data, seconds=0):
        name = os.path.join(*rel.split("/"))
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        self.file(name, data=data, mtime=THEN + seconds * SECOND)

    def read(self, rel):
        with open(self.path(*rel.split("/")), "rb") as f:
            return f.read()

    def done(self, id, state="done"):
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.question), (state, None), job)
        return job

    def compared(self, **options):
        id = self.cmp.start(self.loc("l"), self.loc("r"), **options)
        self.kept.append(id)
        self.assertEqual(self.done(id).kind, "compare")
        return id

    def shown(self, id, **view):
        """``path: state`` of every row, all folders unfolded."""
        self.cmp.view(id, **view)
        self.cmp.fold(id, None, True)
        count, _changed = self.cmp.poll(id)
        rows = self.cmp.rows(id, 0, count)
        self.assertEqual(len(rows), count)
        return ["%s: %s" % (r.path, r.state) for r in rows]

    def row(self, id, path):
        self.cmp.view(id, excluded=True)
        self.cmp.fold(id, None, True)
        self.cmp.poll(id)
        return next(r for r in self.cmp.rows(id, 0, 10**6) if r.path == path)

    def fails(self, code, call, *args, **kw):
        with self.assertRaises(core.EngineError) as e:
            call(*args, **kw)
        self.assertEqual(e.exception.code, code, e.exception)
        # there is a sentence for it
        self.assertNotIn(code, text.error(code))


class Compares(CompareTree):
    def setUp(self):
        CompareTree.setUp(self)
        for side in ("l", "r"):
            self.put(side + "/same", b"same")
            self.put(side + "/sub/same", b"same")
        self.put("l/sub/new", b"new", 10)
        self.put("r/sub/new", b"old", 0)
        self.put("l/size", b"1")
        self.put("r/size", b"12")
        self.put("r/own/f", b"f")

    def test_rows_and_info(self):
        id = self.compared()
        self.assertEqual(self.shown(id), ["own: right-only", "own/f: right-only", "sub: different", "sub/new: left-newer",
                                          "sub/same: equal", "same: equal", "size: different"])
        self.assertEqual(self.cmp.poll(id), (7, False))
        info = self.cmp.info(id)
        self.assertEqual(info, (self.loc("l"), self.loc("r"), True, False, 7, (2, 1, 0, 1, 0, 2, 0, 0), 0, 0, False, 7))
        self.assertEqual((info.count("equal"), info.count("right-only")), (2, 2))
        rows = self.cmp.rows(id, 2, 4)
        self.assertEqual([(r.depth, r.name, r.right_name, r.why, r.detail, r.open, r.excluded) for r in rows],
                         [(0, "sub", None, None, None, True, False), (1, "new", None, None, None, None, False)])
        self.assertEqual((rows[0].left.flags & DIR, rows[0].left.size), (DIR, None))
        self.assertEqual((rows[1].left, rows[1].right), ((0, 3, THEN + 10 * SECOND, None), (0, 3, THEN, None)))
        self.assertIsNone(self.cmp.rows(id, 0, 1)[0].left)
        self.assertEqual(self.cmp.index(id, rows[1].id), 3)
        # windows that are none, or go beyond the rows
        self.assertEqual((self.cmp.rows(id, 7, 9), self.cmp.rows(id, 5, 2), len(self.cmp.rows(id, -5, 2**62))), ([], [], 7))
        self.assertEqual(jobs.kind_text("compare"), "Compare folders")

    def test_the_view(self):
        id = self.compared()
        self.assertEqual(self.shown(id, states=["left-newer"]), ["sub: different", "sub/new: left-newer"])
        self.assertEqual(self.shown(id, states=[]), [])
        self.assertEqual(self.shown(id, flat=True, sort="size", reverse=True)[:2], ["same: equal", "sub/same: equal"])
        sub = self.row(id, "sub").id
        self.cmp.fold(id, sub, False)
        self.assertEqual(self.cmp.poll(id), (5, True))
        self.assertIsNone(self.cmp.index(id, sub + 10**6))
        self.assertEqual(self.cmp.exclude(id, [sub]), 1)
        self.assertEqual(self.shown(id), ["own: right-only", "own/f: right-only", "same: equal", "size: different"])
        self.assertEqual(self.cmp.info(id).excluded, 3)
        self.assertTrue(self.row(id, "sub/new").excluded)
        self.assertEqual(self.cmp.exclude(id, [sub], out=False), 1)
        for call, args, kw in ((self.cmp.view, (id,), {"sort": "colour"}), (self.cmp.view, (id,), {"states": ["same"]}),
                               (self.cmp.plan, (id, "mirror"), {}), (self.cmp.plan, (id, "delete-left"), {})):
            self.fails("invalid-argument", call, *args, **kw)
        self.fails("not-found", self.cmp.fold, id, 10**6, True)
        self.fails("not-found", self.cmp.exclude, id, [10**6])
        with self.assertRaises(TypeError):
            self.cmp.view(id, states="equal")

    def test_the_options_reach_the_engine(self):
        def differing(**options):
            id = self.compared(**options)
            return [r.split(":")[0] for r in self.shown(id, flat=True, states=compare.STATES[1:4])]

        self.assertEqual(differing(), ["sub/new", "size"])
        self.assertEqual(differing(tolerance_ns=10 * SECOND), ["size"])
        self.assertEqual(differing(offset=10, tolerance_ns=0, size=False), ["sub/same", "same", "size"])
        self.assertEqual(differing(time=False, content="bytes"), ["sub/new", "size"])
        self.assertEqual(differing(time=False, content="hash", exclude="s*"), ["sub/new"])
        self.assertEqual(differing(include="size", ignore="sub"), ["size"])
        self.assertEqual(differing(size=False, time=False, content="text", white_space=False), ["sub/new", "size"])
        self.assertEqual(differing(size_min=2), ["sub/new", "size"])
        self.assertEqual(differing(recursive=False), ["size"])
        for wrong in ({"content": "some"}, {"tolerance_ns": -1}, {"offset": 10**6}, {"proof": "hash"}, {"nosuch": 1}, {"time": 1}):
            self.fails("invalid-argument", self.cmp.check, **wrong)
            self.fails("invalid-argument", self.cmp.start, self.loc("l"), self.loc("r"), **wrong)
        self.fails("invalid-mask", self.cmp.check, include="[z-a]")
        self.fails("limit", self.cmp.check, ignore="a" * 4097)
        self.cmp.check_duplicates(proof="hash", empty=True, size_min=1)
        self.fails("invalid-argument", self.cmp.check_duplicates, content="bytes")

    def test_marks_for_two_panels(self):
        id = self.compared(recursive=False)
        self.assertEqual(self.cmp.marks(id), (["size"], ["own", "size"]))
        id = self.cmp.start(self.loc("l", "sub"), self.loc("r", "sub"), recursive=False)
        self.kept.append(id)
        self.done(id)
        self.assertEqual((self.cmp.marks(id), self.cmp.marks(id, older=True)), ((["new"], []), (["new"], ["new"])))

    def test_places_for_a_temp_panel(self):
        id = self.compared()
        self.cmp.view(id, flat=True, states=["left-newer", "right-only"])
        count, _changed = self.cmp.poll(id)
        both = self.cmp.places(id, 0, count)
        self.assertEqual(both, [self.loc("r", "own"), self.loc("r", "own", "f"), self.loc("l", "sub", "new"),
                                self.loc("r", "sub", "new")])
        self.assertEqual(self.cmp.places(id, 0, count, right=False), [self.loc("l", "sub", "new")])
        panels = temp.TempPanels(self.engine)
        self.addCleanup(panels.set, 5, [])
        self.assertEqual(panels.add(5, both), (4, 0, 0, []))

    def test_pairs_for_a_copy(self):
        id = self.compared()
        new, own = self.row(id, "sub/new").id, self.row(id, "own/f").id
        pair, alone = self.cmp.pairs(id, [new, own])
        self.assertEqual((pair.row, pair.left, pair.right), (new, self.loc("l", "sub", "new"), self.loc("r", "sub", "new")))
        self.assertEqual((alone.left, alone.left_facts, alone.right_facts[2]), (self.loc("l", "own", "f"), None, 1))
        # what a copy takes as `replaces`
        copy = lambda: self.jobs.submit("copy", [pair.left], self.loc("r", "sub"), replaces=pair.right_facts, errors="cancel")
        self.done(copy())
        self.assertEqual(self.read("r/sub/new"), b"new")
        self.assertEqual(self.jobs.get(self.jobs.wait(copy(), support.LIMIT).id).error.code, "changed")

    def test_events_and_ids(self):
        self.engine.poll()
        id = self.compared()
        events = [e for e in self.engine.poll() if e[0] == "job" and e[1] == id]
        self.assertIn(("job", id, "state", "done"), [tuple(e[:4]) for e in events])
        self.assertTrue(self.cmp.forget(id))
        self.assertFalse(self.cmp.forget(id))
        for call in (self.cmp.info, self.cmp.poll, self.cmp.marks, self.cmp.duplicates_info):
            self.fails("not-found", call, id)
        self.fails("plan-void", self.cmp.plan_info, 10**9)
        self.fails("invalid-argument", self.jobs.submit, "compare", [self.loc("l"), self.loc("r")])
        self.fails("invalid-argument", self.cmp.info, True)
        self.fails("invalid-argument", self.cmp.info, -1)
        bad = self.cmp.start(self.loc("l"), self.loc("nothing"))
        self.kept.append(bad)
        self.assertEqual(self.done(bad, "failed").error.code, "not-found")
        self.assertFalse(self.cmp.info(bad).done)
        self.fails("unfinished", self.cmp.plan, bad, "both")

    def test_the_words_are_those_of_the_engine(self):
        self.assertEqual((core.COMPARE_STATES, core.SYNC_RULES, core.SYNC_OPTIONS),
                         (compare.STATES, compare.RULES, compare.SYNC_OPTIONS))
        self.assertEqual((core.COMPARE_MAX_ROWS, core.COMPARE_MAX_RESULTS, core.SYNC_MAX_PLANS),
                         (compare.MAX_ROWS, compare.MAX_RESULTS, compare.MAX_PLANS))
        self.assertEqual(core.ENGINE_ABI, engine.ENGINE_ABI)

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_link_that_leads_away_needs_its_pair(self):
        os.mkdir(self.path("l", "far"))
        # (the system may give the device form in its other spelling)
        named = self.device_link("l", "far", "link")
        id = self.compared(links="follow")
        row = self.row(id, "far/link")
        self.assertEqual((row.state, row.why), ("not-compared", "network-link"))
        line = self.jobs.log(id)[0]
        self.assertEqual((line.code, line.kind, line.link[0], line.link[1][4:]),
                         ("network-link", "left-out", self.loc("l", "far", "link"), named[4:]))
        # a list of pairs is taken, for each side its own; True is none
        id = self.compared(away_left=[line.link], away_right=())
        self.assertEqual(self.row(id, "far/link").why, "link")
        with self.assertRaises(core.EngineError):
            self.cmp.start(self.loc("l"), self.loc("r"), away_left=True)


class Syncs(CompareTree):
    def setUp(self):
        CompareTree.setUp(self)
        self.put("l/a", b"new", 10)
        self.put("r/a", b"old", 0)
        self.put("l/sub/b", b"12345")
        self.put("r/gone/c", b"c")
        self.put("r/gone/d", b"dd")

    def test_a_plan_is_shown_and_run(self):
        id = self.compared()
        plan = self.cmp.plan(id, "mirror-right")
        info = self.cmp.plan_info(plan)
        self.assertEqual(info, (plan, id, "mirror-right", 3, 0, 1, 1, 8, 1, 2, 3, 0, True,
                                0, 0, False, (False, False)))
        steps = self.cmp.steps(plan, 0, 10)
        self.assertEqual([(s.what, s.side, s.path, s.files, s.bytes) for s in steps],
                         [("delete", 1, "gone", 2, 3), ("copy", 1, "sub/b", 1, 5), ("replace", 1, "a", 1, 3)])
        self.assertEqual((steps[2].left, steps[2].right), (self.loc("l", "a"), self.loc("r", "a")))
        self.assertEqual((self.cmp.steps(plan, 1, 2), self.cmp.steps(plan, 5, 1), self.cmp.left_out(plan, 0, 9)), ([steps[1]], [], []))
        # nothing was done yet
        self.assertEqual((self.read("r/a"), os.path.exists(self.path("r", "gone"))), (b"old", True))
        for wrong in ({"exists": "overwrite"}, {"away": []}, {"follow_links": True}, {"replaces": None}, {"errors": "maybe"}):
            self.fails("invalid-argument", self.cmp.run, plan, **wrong)
        job = self.done(self.cmp.run(plan, trash=False, errors="skip"))
        self.assertEqual((job.kind, job.errors, job.skipped, jobs.kind_text(job.kind)), ("sync", 0, 0, "Synchronise"))
        self.assertEqual((self.read("r/a"), self.read("r/sub/b"), os.path.exists(self.path("r", "gone"))), (b"new", b"12345", False))
        self.fails("plan-void", self.cmp.run, plan)
        self.assertFalse(self.cmp.plan_info(plan).good)
        # the result knows what was done
        info = self.cmp.info(id)
        self.assertEqual((info.stale, info.count("equal"), sum(info.counts)), (False, 2, 2))
        self.assertEqual(self.cmp.plan_info(self.cmp.plan(id, "mirror-right")).steps, 0)

    def test_links_as_links(self):
        self.put("far/f", b"far")
        for at, to in (("l/new", "far"), ("l/other", "far"), ("r/other", "sub"), ("r/link", "far")):
            if not self.link(os.path.join("..", to), at, True):
                self.skipTest("no symbolic links here")
        held = os.path.join("..", "far")
        id = self.compared(links="copy")
        row = self.row(id, "other")
        self.assertEqual((row.state, row.why, row.left.link, row.right.link),
                         ("different", "target", held, os.path.join("..", "sub")))
        self.assertIsNone(self.row(id, "a").left.link)
        plan = self.cmp.plan(id, "mirror-right")
        info = self.cmp.plan_info(plan)
        self.assertEqual((info.links, info.relinks, info.deletes, info.left_out), (1, 1, 2, 0))
        steps = {(s.what, s.path): s.link for s in self.cmp.steps(plan, 0, 20)}
        self.assertEqual({key: steps[key] for key in steps if key[0].endswith("-link")}, {
            ("make-link", "new"): held, ("replace-link", "other"): held, ("delete-link", "link"): held})
        self.done(self.cmp.run(plan, trash=False))
        self.assertEqual([os.readlink(self.path("r", name)) for name in ("new", "other")], [held] * 2)
        self.assertFalse(os.path.lexists(self.path("r", "link")))
        self.assertEqual((self.read("far/f"), os.listdir(self.path("far"))), (b"far", ["f"]))
        self.assertEqual(self.cmp.plan_info(self.cmp.plan(id, "mirror-right")).steps, 0)

    def test_what_is_in_a_file_is_looked_at_again(self):
        id = self.compared(verify=True)
        plan = self.cmp.plan(id, "mirror-right")
        self.assertTrue(self.cmp.plan_info(plan).verify)
        self.done(self.cmp.run(plan, trash=False))
        self.assertEqual((self.read("r/a"), os.path.exists(self.path("r", "gone"))), (b"new", False))
        for wrong in ({"links": "both"}, {"links": True}, {"verify": 1}, {"follow_links": True}):
            self.fails("invalid-argument", self.cmp.check, **wrong)

    def test_rows_and_what_is_left_out(self):
        id = self.compared()
        self.cmp.exclude(id, [self.row(id, "gone/c").id])
        plan = self.cmp.plan(id, "mirror-right", rows=[self.row(id, "gone").id])
        self.assertEqual([(s.what, s.path) for s in self.cmp.steps(plan, 0, 9)], [("delete", "gone/d")])
        self.assertEqual([(s.what, s.side, s.path) for s in self.cmp.left_out(plan, 0, 9)], [("partial", None, "gone")])
        self.assertTrue(self.cmp.drop(plan))
        self.fails("plan-void", self.cmp.steps, plan, 0, 9)

    def test_a_job_in_a_side_makes_the_plan_void(self):
        id = self.compared()
        plan = self.cmp.plan(id, "both")
        self.done(self.jobs.submit("mkdir", [self.loc("r", "made")]))
        self.assertEqual((self.cmp.info(id).stale, self.cmp.plan_info(plan).good), (True, False))
        self.fails("plan-void", self.cmp.run, plan)
        self.fails("plan-void", self.cmp.plan, id, "both")

    def test_what_another_program_changed_is_not_replaced(self):
        id = self.compared()
        plan = self.cmp.plan(id, "update-right")
        self.put("r/a", b"theirs", 0)
        job = self.done(self.cmp.run(plan, errors="skip"))
        self.assertEqual((job.errors, [line.code for line in self.jobs.log(job.id)]), (1, ["changed"]))
        self.assertEqual((self.read("r/a"), self.read("r/sub/b")), (b"theirs", b"12345"))

    def test_an_error_asks_as_in_every_job(self):
        id = self.compared()
        plan = self.cmp.plan(id, "copy-right")
        self.put("r/a", b"theirs", 0)
        job = self.jobs.wait(self.cmp.run(plan), support.LIMIT)
        self.assertEqual((job.state, job.question.kind, job.question.code), ("waiting", "error", "changed"))
        self.assertTrue(self.jobs.answer(job.id, job.question.id, "skip"))
        self.done(job.id)


class Duplicates(CompareTree):
    def test_groups(self):
        self.put("l/a", b"twice")
        self.put("r/sub/b", b"twice")
        self.put("r/c", b"tw1ce")
        self.put("l/x", b"xx")
        self.put("l/sub/y", b"xx")
        id = self.cmp.find_duplicates([self.loc("l"), self.loc("r")])
        self.kept.append(id)
        job = self.done(id)
        self.assertEqual((job.kind, jobs.kind_text(job.kind)), ("duplicates", "Find duplicates"))
        self.assertEqual(self.cmp.duplicates_info(id), (True, 2, 4, 7, 5))
        rows = self.cmp.duplicates(id, 0, 10)
        self.assertEqual(rows[0], (0, 0, 0, self.loc("l", "a"), 5, THEN, "bytes"))
        self.assertEqual([(r.group, r.file, r.place) for r in rows], [(0, 0, 0), (0, 1, 1), (1, 0, 0), (1, 1, 0)])
        self.assertEqual((self.cmp.duplicates(id, 1, 2), self.cmp.duplicates(id, 9, 1)), ([rows[1]], []))
        id = self.cmp.find_duplicates([self.loc("l")], away=[None], proof="hash", ignore="sub")
        self.kept.append(id)
        self.done(id)
        self.assertEqual(self.cmp.duplicates_info(id).groups, 0)
        self.fails("invalid-argument", self.cmp.find_duplicates, [])
        self.fails("invalid-argument", self.cmp.find_duplicates, [self.loc("l")], away=[])
        with self.assertRaises(TypeError):
            self.core_start("l")

    def core_start(self, places):
        return core.duplicates_start(self.engine, places)

    def test_two_names_of_one_file(self):
        self.put("l/a", b"twice")
        try:
            os.link(self.path("l", "a"), self.path("r", "a"))
        except OSError:
            self.skipTest("no hard links here")
        shutil.copyfile(self.path("l", "a"), self.path("r", "b"))
        id = self.cmp.find_duplicates([self.loc("l"), self.loc("r")])
        self.kept.append(id)
        self.done(id)
        self.assertEqual([r.file for r in self.cmp.duplicates(id, 0, 9)], [0, 0, 1])
        self.assertEqual(self.cmp.duplicates_info(id).spare, 5)


if __name__ == "__main__":
    unittest.main()
