"""Tests of multi-rename and of the check of a checksum file through the
binding. (The pattern language, the order of the renames and what a failure
leaves are tested in the engine.)"""
import os
import subprocess
import sys
import threading
import time
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core, idle

from apps.connav.core import jobs, rename  # noqa: E402


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class RenameTree(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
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

    def holds(self):
        out = {}
        for name in os.listdir(self.dir):
            if os.path.isfile(self.path(name)):
                with open(self.path(name), "rb") as f:
                    out[name] = f.read().decode()
        return out


class Plan(unittest.TestCase):
    def new(self, names_, rules, existing=(), **kw):
        return [(r.new, r.status) for r in rename.plan(names_, "dir", existing, rules, **kw)]

    def test_the_rules_reach_the_engine(self):
        new = self.new
        self.assertEqual(new(["ab.txt"], {}), [("ab.txt", "same")])
        self.assertEqual(new(["a.x", "b.x"], {"name": "[P]-[N]-[C]", "start": 8, "step": 2, "width": 3}),
                         [("dir-a-008.x", "ok"), ("dir-b-010.x", "ok")])
        self.assertEqual(new(["ab.x"], {"ext": "", "case": "upper"}), [("AB", "ok")])
        self.assertEqual(new(["ab.x"], {"ext_case": "upper"}), [("ab.X", "ok")])
        rules = {"search": "(A)(b)", "replace": r"\2\1", "regex": True, "ignore_case": True}
        self.assertEqual(new(["ab.x"], rules), [("ba.x", "ok")])
        # as pairs too, and a name that is no text
        self.assertEqual(new(["ab"], [("search", "b"), ("replace", "c")]), [("ac", "ok")])
        odd = "a\ud800" if WINDOWS else "a\udcff"
        self.assertEqual(new([odd], {"name": "x[N]"}), [("x" + odd, "ok")])

    def test_what_is_in_the_way(self):
        rules = {"name": "[N1]"}
        self.assertEqual(self.new(["a1", "a2"], rules), [("a", "dup"), ("a", "dup")])
        self.assertEqual(self.new(["a1"], rules, ["a1", "a"]), [("a", "exists")])
        self.assertEqual(self.new(["a1"], rules, ["a1", "A"], case_blind=True), [("a", "exists")])
        self.assertEqual(self.new(["a1"], rules, ["a1", "A"], case_blind=False), [("a", "ok")])
        self.assertEqual(self.new(["a1"], rules, ["a1", "A"]), [("a", "exists" if WINDOWS else "ok")])
        row = rename.plan(["a"], "", [], {"name": "x/y"})[0]
        self.assertEqual(row, ("a", "x/y", "invalid", "invalid-name"))
        row = rename.plan(["a"], "", [], {"name": "x" * 300})[0]
        self.assertEqual((row.status, row.why), ("invalid", "name-too-long"))
        # half a character is no name
        row = rename.plan(["\u00e9"], "", [], {"search": r"(?-u:\xc3)", "regex": True})[0]
        self.assertEqual(row, ("\u00e9", "\u00e9", "invalid", "not-text"))
        for rows, clean in (([], False), ([("a", "a", "same", None)], False), ([("a", "b", "ok", None)], True),
                            ([("a", "b", "ok", None), ("c", "b", "dup", None)], False)):
            self.assertEqual(rename.clean([rename.Planned(*r) for r in rows]), clean)

    def test_errors_of_the_rules(self):
        for rules, code, where in (({"search": "a(", "regex": True}, "invalid-pattern", 1),
                                   ({"search": "a", "replace": "x\\1", "regex": True}, "invalid-replacement", 1),
                                   ({"search": "(\\w{1000}){1000}", "regex": True}, "pattern-too-large", None),
                                   ({"case": "camel"}, "invalid-argument", None),
                                   ({"start": 1 << 200}, "invalid-argument", None),
                                   ({"step": -1 << 200}, "invalid-argument", None),
                                   ({"width": 1 << 70}, "invalid-argument", None),
                                   ({"nosuch": 1}, "invalid-argument", None)):
            with self.assertRaises(core.EngineError, msg=rules) as e:
                rename.plan(["a"], "", [], rules)
            self.assertEqual((e.exception.code, rename.position(e.exception)), (code, where), rules)
        for case in rename.CASES:
            rename.plan(["a"], "", [], {"case": case, "ext_case": case})


class Costs(unittest.TestCase):
    """What a pattern may cost is measured: usual ones do any number of names,
    and one that takes minutes ends when its time is over or on a cancel."""
    #: Three thousand names of this kind take it more than ten seconds.
    SLOW = "(\u00e4*)\\bx|(\u00e4*)\\by|(\u00e4*)\\bz|(\u00e4*)\\bq|(\u00e4*)\\bw|\u00e4"
    CHILD = """
import sys, threading
sys.path.insert(0, sys.argv[1])
from apps.connav.core import engine, rename
count, how = int(sys.argv[2]), sys.argv[3]
names = ["\\u00e4" * 125 + "%06d" % n for n in range(count)]
rules = {"search": sys.stdin.buffer.read().decode("utf-8"), "replace": "x", "regex": True, "ignore_case": True}
stop = rename.stopper()
if how == "cancel":
    threading.Timer(0.3, stop.cancel).start()
try:
    rename.plan(names, "f", [], rules, budget=0.3 if how == "budget" else 1e9, stop=stop)
except engine.load().EngineError as e:
    print(e.code, stop.cancelled)
else:
    print("done", stop.cancelled)
"""

    def test_a_slow_pattern_ends(self):
        for how, want in (("budget", "pattern-too-large False"), ("cancel", "cancelled True")):
            for count in (3000, 100000, 300000):
                with self.subTest(how=how, count=count):
                    # (much longer than it takes, and much less than the whole plan)
                    got = subprocess.run([sys.executable, "-c", self.CHILD, ROOT, str(count), how],
                                         input=self.SLOW.encode("utf-8"), stdout=subprocess.PIPE, timeout=60)
                    self.assertEqual(got.stdout.decode().strip(), want)

    def test_usual_patterns_and_many_names(self):
        names = ["".join("%08x" % (n * k & 0xffffffff) for k in (2654435761, 40503, 7)) + "-ab_%06d.txt" % n
                 for n in range(100000)]
        for search in ("[^-]{1,60}-", "(.{1,100})-(.{1,100})", "[0-9a-f]{32}", ".{0,40}x", ".{0,250}x", "a.*b|a"):
            rows = rename.plan(names, "f", [], {"search": search, "replace": "x", "regex": True, "ignore_case": True})
            self.assertEqual(len(rows), len(names), search)

    def test_what_is_no_time(self):
        rules = {"search": "a", "replace": "b"}
        for wrong in (-1, float("nan")):
            with self.assertRaises(core.EngineError) as e:
                rename.plan(["a"], "", [], rules, budget=wrong)
            self.assertEqual(e.exception.code, "invalid-argument")
        with self.assertRaises(core.EngineError) as e:
            rename.plan(["a"], "", [], rules, budget=0)
        self.assertEqual(e.exception.code, "pattern-too-large")
        self.assertIn("too long for these names", str(e.exception))
        self.assertEqual(rename.plan(["a"], "", [], {"name": "b"}, budget=0)[0].new, "b")


class Turns(RenameTree):
    def turns(self, call):
        """How often another thread got its turn while ``call`` ran, but for
        the first and the last time."""
        count, stop, ready = [0], threading.Event(), threading.Event()

        def other():
            while not stop.is_set():
                count[0] += 1
                ready.set()
                time.sleep(0.001)
        thread = threading.Thread(target=other)
        thread.start()
        try:
            self.assertTrue(ready.wait(support.LIMIT))
            before = count[0]
            call()
            return count[0] - before - 2
        finally:
            stop.set()
            thread.join()

    def test_a_long_list_holds_up_no_other_thread(self):
        many = ["name%06d.txt" % i for i in range(100000)]
        places = [self.loc(n) for n in many]
        self.addCleanup(core.temp_set, self.engine, 9, [])
        for what, call in (
                ("plan", lambda: rename.plan(many, "", many, {"name": "x[N]"})),
                ("temp_add", lambda: core.temp_add(self.engine, 9, places)),
                ("temp_rows", lambda: core.temp_rows(self.engine, 9)),
                ("temp_remove", lambda: core.temp_remove(self.engine, 9, many[:50000]))):
            self.assertGreater(self.turns(call), 3, what)

    def test_what_is_no_list(self):
        for call in (lambda: core.rename_plan("ab", "", [], {}), lambda: core.rename_plan([], "", "ab", {}),
                     lambda: core.rename_plan([1], "", [], {}), lambda: core.rename_plan(None, "", [], {}),
                     lambda: core.temp_add(self.engine, 9, "ab"), lambda: core.temp_remove(self.engine, 9, [None]),
                     lambda: self.engine.submit("copy", "ab", self.loc())):
            with self.assertRaises(TypeError):
                call()

    def test_no_time_at_all(self):
        with self.assertRaises(core.EngineError) as e:
            rename.place(self.engine, self.loc(), timeout=0)
        self.assertEqual(e.exception.code, "timed-out")


class Renames(RenameTree):
    def test_from_the_preview_to_the_job(self):
        for name in ("a", "b", "c", "keep"):
            self.file(name, data=name.encode())
        names_, blind = rename.place(self.engine, self.loc())
        self.assertEqual((sorted(names_), blind), (["a", "b", "c", "keep"], WINDOWS))
        # the three go round
        marked = ["a", "b", "c"]
        rows = [rename.Planned(o, n, "ok", None) for o, n in zip(marked, ["b", "c", "a"])]
        job = self.done(rename.start(self.jobs, self.loc(), rows))
        self.assertEqual((job.kind, job.files_done, job.found), ("rename", 3, 3))
        self.assertEqual(self.holds(), {"a": "c", "b": "a", "c": "b", "keep": "keep"})
        self.assertIn((self.loc("a"), self.loc("b")), self.jobs.results(job.id))
        rows = rename.plan(marked, "", names_, {"name": "[C]", "start": 0}, blind)
        self.assertTrue(rename.clean(rows))
        self.done(rename.start(self.jobs, self.loc(), rows))
        self.assertEqual(self.holds(), {"0": "c", "1": "a", "2": "b", "keep": "keep"})

    def test_a_job_that_cannot_be(self):
        self.file("a", data=b"a")
        self.file("b", data=b"b")
        rows = [rename.Planned("a", "b", "ok", None)]
        job = self.done(rename.start(self.jobs, self.loc(), rows), "failed")
        self.assertEqual((job.error.code, job.error.path), ("exists", self.loc("b")))
        self.assertEqual(self.holds(), {"a": "a", "b": "b"})
        for names_ in ([], ["x", "y"], "x", [1]):
            with self.assertRaises((core.EngineError, TypeError), msg=names_):
                self.jobs.submit("rename", [self.loc("a")], new_names=names_)
        with self.assertRaises(core.EngineError) as e:
            rename.place(self.engine, self.loc("none"))
        self.assertEqual(e.exception.code, "not-found")


class Verify(RenameTree):
    def test_a_checksum_file_is_checked(self):
        self.folder("d")
        self.file(os.path.join("d", "a"), 10)
        self.file(os.path.join("d", "b"), 20)
        self.file(os.path.join("d", "c"), 30)
        self.done(self.jobs.submit("checksum", [self.loc("d")], self.loc("sums"), algo="md5"))
        job = self.done(self.jobs.submit("verify", [self.loc("sums")]))
        self.assertEqual((job.files_done, job.found, job.errors), (3, 0, 0))
        self.file(os.path.join("d", "a"), 11)
        os.remove(self.path("d", "b"))
        job = self.done(self.jobs.submit("verify", [self.loc("sums")], errors="skip"))
        rows = {r[0]: r for r in self.jobs.results(job.id)}
        self.assertEqual({k: r[1] for k, r in rows.items()}, {self.loc("d", "a"): "mismatch", self.loc("d", "b"): "missing"})
        _, _, expected, actual, size = rows[self.loc("d", "a")]
        self.assertEqual((len(expected), len(actual), size, expected == actual), (32, 32, 11, False))


if __name__ == "__main__":
    unittest.main()
