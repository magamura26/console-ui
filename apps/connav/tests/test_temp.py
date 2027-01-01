"""Tests of the temp panels through the binding. (What is looked up and what
is not is tested in the engine.)"""
import os
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core, idle, names, settle

from console_ui.widgets_files import BROKEN, DIR  # noqa: E402

from apps.connav.core import engine, find, jobs, temp  # noqa: E402


class TempTree(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.temp = temp.TempPanels(self.engine)
        self.addCleanup(self._empty)
        for d in ("a", "b"):
            self.folder(d)
            self.file(os.path.join(d, "same.txt"), data=("from " + d).encode())
        self.both = [self.loc("a", "same.txt"), self.loc("b", "same.txt")]

    def _empty(self):
        for n in range(temp.PANELS):
            self.temp.set(n, [])
        self.assertTrue(idle(), "an engine thread stays")

    def shown(self, panel, **kw):
        src = engine.ListingSource(self.temp.location(panel), engine=self.engine, check_every=None, **kw)
        self.addCleanup(src.close)
        settle(src)
        return src

    def done(self, id):
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.question), ("done", None), job)
        return job


class Panels(TempTree):
    def test_a_panel_is_a_listing(self):
        self.assertEqual(self.temp.add(1, self.both + [self.loc("a"), self.both[0], "no location"]), (3, 1, 1, []))
        src = self.shown(1)
        self.assertIsNone(src.error)
        rows = [r for r in (src.row(i) for i in range(src.count())) if r[0] != ".."]
        self.assertEqual([(r[0], r[1], r[4] & (DIR | BROKEN | temp.HELD)) for r in rows],
                         [("a", None, DIR), ("same <2>.txt", 6, 0), ("same.txt", 6, 0)])
        at = src.index_of("same <2>.txt")
        self.assertEqual((src.cell(at, "origin"), src.columns()[0][0]), (self.path("b"), "origin"))
        self.assertEqual(self.temp.rows(1)[1], ("same <2>.txt", self.both[1], False))
        panel = self.temp.location(1)
        self.assertEqual(self.temp.real(core.loc_join(panel, "same <2>.txt")), self.both[1])
        self.assertEqual(self.temp.real(core.loc_join(core.loc_join(panel, "a"), "same.txt")), self.both[0])
        self.assertEqual([n for n in names(self.shown(2)) if n != ".."], [])
        self.assertEqual(core.TEMP_PANELS, temp.PANELS)
        for call in (lambda: self.temp.rows(10), lambda: self.temp.add(10, []), lambda: self.temp.real("tmp:1")):
            with self.assertRaises(core.EngineError) as e:
                call()
            self.assertEqual(e.exception.code, "invalid-argument")

    def test_what_is_kept_in_a_file_comes_back(self):
        self.temp.add(3, self.both, confirmed=True)
        self.assertEqual([r.confirmed for r in self.temp.rows(3)], [True, True])
        saved = self.temp.saved(3)
        self.assertEqual(saved, self.both)
        self.assertEqual(self.temp.set(3, saved + ["", "no location"]), (2, 0, 2, []))
        self.assertEqual([r.confirmed for r in self.temp.rows(3)], [False, False])
        # to pick such a row is no yes to it, and the caller is told
        rows = [core.loc_join(self.temp.location(3), n) for n in ("same.txt", "same <2>.txt")]
        did = self.temp.add(8, rows, confirmed=True)
        self.assertEqual(did, (2, 0, 0, ["same.txt", "same <2>.txt"]))
        self.assertEqual([r.confirmed for r in self.temp.rows(8)], [False, False])
        self.assertEqual(self.temp.add(8, self.both, confirmed=True), (0, 2, 0, []))
        self.assertEqual([r.confirmed for r in self.temp.rows(8)], [True, True])
        self.assertEqual(self.temp.confirm(3, ["same.txt", "none"]), 1)
        self.assertEqual([r.confirmed for r in self.temp.rows(3)], [True, False])

    def test_rows_go_and_files_stay(self):
        self.temp.add(0, self.both)
        self.assertEqual(self.temp.remove(0, ["same.txt", "none"]), 1)
        self.assertTrue(os.path.exists(self.path("a", "same.txt")))
        self.assertEqual([r.name for r in self.temp.rows(0)], ["same <2>.txt"])
        os.remove(self.path("b", "same.txt"))
        src = self.shown(0)
        self.assertTrue(src.row(src.index_of("same <2>.txt"))[4] & BROKEN)
        self.assertEqual(self.temp.refresh(0), (0, 1, 0, 0, 0))
        self.assertEqual(self.temp.rows(0), [])
        self.assertEqual(self.temp.refresh(0, timeout=5.0).left, 0)

    def test_jobs_work_on_the_real_entries(self):
        self.folder("out")
        self.temp.add(0, self.both)
        self.shown(0)
        row = core.loc_join(self.temp.location(0), "same <2>.txt")
        self.done(self.jobs.submit("copy", [row], self.loc("out")))
        with open(self.path("out", "same.txt"), "rb") as f:
            self.assertEqual(f.read(), b"from b")
        self.done(self.jobs.submit("delete", [row], trash=False))
        self.assertEqual((os.path.exists(self.path("a", "same.txt")), os.path.exists(self.path("b", "same.txt"))),
                         (True, False))
        reader = self.engine.reader(core.loc_join(self.temp.location(0), "same.txt"))
        self.assertEqual(reader.read(0, 99), b"from a")
        reader.close()
        # the rows follow: the one that was deleted has gone, and one that is
        # renamed has the new name
        self.assertEqual(self.temp.rows(0), [("same.txt", self.both[0], False)])
        self.done(self.jobs.submit("rename", [core.loc_join(self.temp.location(0), "same.txt")], new_names=["other"]))
        self.assertEqual(self.temp.rows(0), [("other", self.loc("a", "other"), False)])

    def test_a_refresh_that_is_out_of_time(self):
        self.temp.add(0, [self.loc("gone%d" % i) for i in range(50000)])
        first = did = self.temp.refresh(0, timeout=0.05)
        self.assertFalse(first.done)
        self.assertEqual((first.left, first.dropped, first.rest), (50000 - first.dropped,) + (first.dropped, first.left))
        # each call goes on where the last one stopped
        while not did.done:
            before, did = did, self.temp.refresh(0, timeout=0.5)
            self.assertLess(did.rest, before.rest)
        self.assertEqual(did, (0, 50000, 0, 0, 0))

    def test_a_round_that_begins_anew(self):
        self.temp.add(0, self.both + [self.loc("gone%d" % i) for i in range(20)])
        # (a call without time looks at one row)
        did = self.temp.refresh(0, timeout=0)
        self.assertEqual((did.left, did.rest, did.done), (22, 21, False))
        self.assertEqual(self.temp.refresh(0), (2, 20, 0, 0, 0))
        # (a round of its own)
        self.assertEqual(self.temp.refresh(0), (2, 0, 0, 0, 0))
        self.assertEqual(self.temp.refresh(0, timeout=0, restart=True).rest, 1)
        with self.assertRaises(TypeError):
            core.temp_refresh(self.engine, 0, None, True)

    def test_calls_without_time_come_to_an_end(self):
        self.temp.add(0, self.both + [self.loc("gone%d" % i) for i in range(20)])
        for dropped, rows in ((20, 22), (0, 2)):
            for calls in range(1, 100):
                did = self.temp.refresh(0, timeout=0)
                if did.done:
                    break
                self.assertEqual(did.rest, rows - calls)
            self.assertEqual((calls, did), (rows, (2, dropped, 0, 0, 0)))

    def test_numbers_that_are_none(self):
        for panel in (1 << 70, -1, 10, 1.5, None, "1", True):
            for call in (lambda: core.temp_add(self.engine, panel, []), lambda: core.temp_set(self.engine, panel, []),
                         lambda: core.temp_remove(self.engine, panel, []), lambda: core.temp_rows(self.engine, panel),
                         lambda: core.temp_confirm(self.engine, panel, []),
                         lambda: core.temp_refresh(self.engine, panel)):
                with self.assertRaises(core.EngineError, msg=panel) as e:
                    call()
                self.assertEqual(e.exception.code, "invalid-argument", panel)

    def test_from_a_search_into_a_panel_and_a_search_in_it(self):
        finder = find.Finder(self.jobs)
        job = self.done(finder.start([self.loc()], mask="*.txt"))
        self.temp.add(4, [r.location for r in finder.results(job.id)], confirmed=True)
        self.assertEqual(sorted(self.temp.saved(4)), sorted(self.both))
        job = self.done(finder.start([self.temp.location(4)], contains="from b"))
        self.assertEqual([r.location for r in finder.results(job.id)], [self.both[1]])

    def test_the_flag_is_one_the_file_list_has_no_name_for(self):
        self.assertEqual(temp.HELD & 0xFF, 0)

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_row_that_leads_away_is_held(self):
        try:
            os.symlink("\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex(), self.path("link"), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not permitted here")
        self.temp.set(5, [self.loc("link", "below"), self.loc("a")])
        src = self.shown(5)
        row = src.row(src.index_of("below"))
        self.assertEqual((row[4] & temp.HELD, row[1], row[2]), (temp.HELD, None, None))
        below = core.loc_join(self.temp.location(5), "below")
        pair = self.loc("link"), self.engine.link_text(self.loc("link"))
        for call in (lambda: self.engine.stat(below), lambda: self.engine.reader(below)):
            with self.assertRaises(core.EngineError) as e:
                call()
            self.assertEqual((e.exception.code, e.exception.path, e.exception.link), ("network-link",) + pair)
        # (the location is on this machine; the job comes to the link)
        job = self.jobs.wait(self.jobs.submit("size", [below]), support.LIMIT)
        self.assertEqual([(x.code, x.link, x.reason) for x in self.jobs.log(job.id)],
                         [("network-link", pair, "unknown")])
        self.assertEqual(self.temp.refresh(5), (2, 0, 1, 0, 0))
        # a yes to the row and not to the link
        self.temp.confirm(5, ["below"])
        self.assertEqual(self.temp.refresh(5), (2, 0, 1, 0, 0))
        # a row made from it in another panel has no yes, one in this has
        self.temp.add(5, [core.loc_join(below, "x")])
        self.temp.add(6, [core.loc_join(below, "x")])
        self.assertEqual([r.confirmed for r in self.temp.rows(5) + self.temp.rows(6)], [True, False, True, False])
        self.temp.remove(5, ["x"])
        # with the pair of the error: the system is asked, and finds nothing
        # there
        self.temp.confirm(5, ["below"], away=[pair])
        with self.assertRaises(core.EngineError) as e:
            self.engine.stat(below)
        self.assertNotEqual(e.exception.code, "network-link")


if __name__ == "__main__":
    unittest.main()
