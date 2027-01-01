"""Tests of the search and of the facts of a listing through the binding. (What
a search finds, and what it never enters, is tested in the engine.)"""
import os
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core, idle, names, settle

from console_ui.widgets_files import DIR  # noqa: E402

from apps.connav.core import engine, find, jobs  # noqa: E402


class FindTree(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.finder = find.Finder(self.jobs)
        self.addCleanup(self._quiet)

    def _quiet(self):
        for job in self.jobs.all():
            if not job.ended:
                self.jobs.cancel(job.id)
        self.assertTrue(idle(), "an engine thread stays")

    def done(self, id, state="done"):
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.question), (state, None), job)
        return job

    def found(self, sources, **options):
        job = self.done(self.finder.start(sources, **options))
        self.assertEqual(job.kind, "find")
        return sorted(self.finder.results(job.id))

    def shown(self, *args, **options):
        return [os.path.relpath(core.loc_path(r.location), self.dir).replace(os.sep, "/")
                for r in self.found(*args, **options)]


class Search(FindTree):
    def setUp(self):
        FindTree.setUp(self)
        os.makedirs(self.path("top", "sub"))
        self.file(os.path.join("top", "a.txt"), data=b"one\ntwo Needles\n", mtime=10**18)
        self.file(os.path.join("top", "b.txt"), data=b"\0needle")
        self.file(os.path.join("top", "sub", "c.py"), data="n\u011bco".encode("cp1250"))
        self.top = [self.loc("top")]

    def test_the_options_reach_the_engine(self):
        s = self.shown
        self.assertEqual(s(self.top), ["top/a.txt", "top/b.txt", "top/sub", "top/sub/c.py"])
        self.assertEqual(s(self.top, mask="*.txt|b*"), ["top/a.txt"])
        self.assertEqual(s(self.top, mask="*", folders=False, depth=0), ["top/a.txt", "top/b.txt"])
        self.assertEqual(s(self.top, contains="needle"), ["top/a.txt", "top/b.txt"])
        self.assertEqual(s(self.top, contains="needle", case=True), ["top/b.txt"])
        self.assertEqual(s(self.top, contains="needle", words=True), ["top/b.txt"])
        self.assertEqual(s(self.top, contains="needle", skip_binary=True), ["top/a.txt"])
        self.assertEqual(s(self.top, contains=r"^two\s", search="regex"), ["top/a.txt"])
        self.assertEqual(s(self.top, contains="00 6E", search="hex"), ["top/b.txt"])
        self.assertEqual(s(self.top, contains="N\u011aCO", encoding="cp1250"), ["top/sub/c.py"])
        self.assertEqual(s(self.top, contains="n\u011bco"), [])
        self.assertEqual(s(self.top, size_min=16, size_max=16), ["top/a.txt"])
        self.assertEqual(s(self.top, mtime_min_ns=10**18, mtime_max_ns=10**18), ["top/a.txt"])
        self.assertEqual(s([self.loc("top", "a.txt"), self.loc("top", "sub")]), ["top/a.txt", "top/sub/c.py"])

    def test_a_result_has_the_place_of_the_match(self):
        r = self.found(self.top, contains="needle", mask="a*")[0]
        self.assertEqual(r, (self.loc("top", "a.txt"), 0, 16, 10**18, 2, 8, "two Needles", 4, 6))
        self.assertEqual(r.text[r.at:r.at + r.length], "Needle")
        r = self.found(self.top, contains="0a", search="hex", mask="a*")[0]
        self.assertEqual(r[4:], (None, 3, None, None, None))
        self.assertEqual(self.found(self.top, mask="sub")[0][1:3], (DIR, None))
        # only the names were looked at
        self.assertEqual(self.found(self.top, mask="b*")[0][4:], (None,) * 5)

    def test_more_than_is_kept(self):
        self.file(os.path.join("top", "many"), data=b"needle\n" * 500)
        id = self.finder.start(self.top, mask="many", contains="needle", every_line=True, max_results=20)
        job = self.done(id)
        self.assertEqual((job.results, job.found), (20, 500))
        rows = self.finder.results(id, 15)
        self.assertEqual([r.line for r in rows], [16, 17, 18, 19, 20])
        self.assertIsNone(self.finder.results(10**12))

    def test_what_is_too_large(self):
        def said(**options):
            with self.assertRaises(core.EngineError, msg=options) as e:
                self.finder.check(**options)
            self.assertEqual(e.exception.code, "pattern-too-large")
            return find.limit(e.exception)

        for text, shape in (("a{2}x%sy", ".{0,N}"), ("%s,", "[^,]{N}"), ("%s", "(\\d-?){N,}")):
            limit = said(contains=text % shape.replace("N", "3000"), search="regex", words=True)
            self.assertEqual(limit.shape, shape)
            self.finder.check(contains=text % shape.replace("N", str(limit.number)), search="regex", words=True)
        limit = said(contains="ab" * 5000)
        self.assertIsNone(limit.shape)
        self.finder.check(contains="ab" * (limit.number // 2))
        self.assertIsNone(said(contains="\\w" * 3000, search="regex"))
        self.assertIsNone(find.limit(ValueError("x")))
        # a text that is searched as it is has room
        self.finder.check(contains="ab" * 30000, case=True)
        self.finder.check(contains="-" * 60000)
        self.assertEqual(said(contains="-" * 70000), (None, 65536))

    def test_errors_of_the_options(self):
        long = "(\\w{1000}){1000}"
        for options, code, where in (
                ({"contains": "ab(", "search": "regex"}, "invalid-pattern", 2),
                ({"contains": "\u4e2d\u4e2d(", "search": "regex"}, "invalid-pattern", 2),
                ({"contains": "0", "search": "hex"}, "invalid-pattern", 0),
                ({"contains": "\ud800"}, "invalid-pattern", None),
                ({"contains": long, "search": "regex"}, "pattern-too-large", None),
                ({"mask": "[z-a]"}, "invalid-mask", None),
                ({"search": "glob"}, "invalid-argument", None),
                ({"nosuch": 1}, "invalid-argument", None),
                ({"contains": "x.{0,3000}y", "search": "regex"}, "pattern-too-large", 1),
                ({"size_min": 1 << 70}, "invalid-argument", None),
                ({"size_min": 1 << 200}, "invalid-argument", None),
                ({"size_max": -1 << 200}, "invalid-argument", None),
                ({"mtime_min_ns": 1 << 200}, "invalid-argument", None),
                ({"mtime_max_ns": -1 << 200}, "invalid-argument", None),
                ({"depth": 1 << 200}, "invalid-argument", None),
                ({"max_results": 1 << 200}, "invalid-argument", None),
                ({"flags_set": 1 << 200}, "invalid-argument", None),
                ({"chunk": 1 << 200}, "invalid-argument", None),
                ({"size_min": 1.5}, "invalid-argument", None),
                ({"contains": None}, "invalid-argument", None),
                ({"away": True}, "invalid-argument", None),
                ({"depth": [1]}, "invalid-argument", None)):
            for call in (lambda: self.finder.check(**options), lambda: self.finder.start(self.top, **options)):
                with self.assertRaises(core.EngineError, msg=options) as e:
                    call()
                self.assertEqual((e.exception.code, find.position(e.exception)), (code, where), options)
        self.assertIsNone(self.finder.check(contains="a", mask="*"))
        with self.assertRaises(core.EngineError):
            self.finder.start([])

    def test_the_words_of_the_module(self):
        self.assertEqual(find.encodings(), ("auto", "utf-8", "latin-1", "cp1250", "cp437", "utf-16-le", "utf-16-be"))
        for value in find.encodings():
            self.finder.check(contains="a", encoding=value)
        for value in find.SEARCHES:
            self.finder.check(contains="aa", search=value)

    def test_all_drives(self):
        # (names of the roots only: nothing is searched below them)
        job = self.done(self.finder.start_everywhere(depth=0))
        self.assertGreater(job.found, 0)

    def test_results_while_it_runs_and_a_cancel(self):
        for i in range(300):
            self.file(os.path.join("top", "sub", "f%03d" % i), 1)
        id = self.finder.start(self.top)
        self.jobs.pause(id)
        self.assertIsNotNone(self.finder.results(id))
        self.jobs.cancel(id)
        job = self.jobs.wait(id, support.LIMIT)
        self.assertIn(job.state, ("cancelled", "done"))
        self.assertEqual(len(self.finder.results(id)), job.results)

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_link_to_a_device_is_not_entered(self):
        link = os.path.join("top", "sub", "link")
        try:
            os.symlink("\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex(), self.path(link), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not permitted here")
        pair = self.loc(link), self.engine.link_text(self.loc(link))
        for options, links in (({}, []), ({"away": [pair]}, []), ({"follow_links": True}, [pair]),
                               ({"follow_links": True, "away": [(pair[0], "x")]}, [pair])):
            job = self.done(self.finder.start(self.top, mask="link", **options))
            self.assertEqual([(line.code, line.link) for line in self.jobs.log(job.id)],
                             [("network-link", at) for at in links])
            self.assertEqual(job.found, 1)


class Facts(FindTree):
    def setUp(self):
        FindTree.setUp(self)
        self.folder("dir")
        self.file("small", 1, mtime=10**18)
        self.file("large", 100, mtime=2 * 10**18)

    def test_a_listing_with_facts(self):
        src = self.source(facts={"size_min": 50})
        self.assertEqual((names(src), src.facts), (["..", "dir", "large"], {"size_min": 50}))
        src.facts = {"mtime_max_ns": 10**18, "flags_clear": 1 << 6}
        self.assertEqual(names(src), ["..", "dir", "large"])    # until it is read again
        src.refresh()
        settle(src)
        self.assertEqual(names(src), ["..", "dir", "small"])
        # the other two parts of the filter leave it as it is, and it them
        src.mask, src.hidden = "*", False
        self.assertEqual(src._l.facts(), src.facts)
        src.facts = None
        self.assertEqual((src._l.facts(), src._l.filter()), ({}, (False, "*")))
        src.refresh()
        settle(src)
        self.assertEqual(names(src), ["..", "dir", "large", "small"])

    def test_facts_that_are_none(self):
        src = self.source()
        for facts in ({"nosuch": 1}, {"size_min": -1}, {"size_min": "1"}, {"size_min": True}, {"size_min": 1 << 200},
                      {"size_min": 1 << 70}, {"mtime_min_ns": 1 << 200}, {"mtime_max_ns": -1 << 200},
                      {"flags_set": 1 << 200}, {"flags_set": 1 << 32}):
            with self.assertRaises(core.EngineError, msg=facts) as e:
                src.facts = facts
            self.assertEqual(e.exception.code, "invalid-argument")
            with self.assertRaises(core.EngineError):
                engine.ListingSource(self.loc(), engine=self.engine, facts=facts)
        self.assertEqual((src.facts, src._l.facts()), (None, {}))
        # by name only
        with self.assertRaises(TypeError):
            src._l.set_filter(True, None, {})


if __name__ == "__main__":
    unittest.main()
