"""Tests of what works on many files at once: multi-rename, checksums and their
check, and the entries a job that did not finish left behind and that get their
name back. Every test runs at 80x24 and again at 160x50."""
import hashlib
import os
import subprocess
import sys
import threading
import time
from unittest import mock

from screen_support import core, inside, unittest
from test_fileops import FileCase
from test_view_edit import YES

from apps.connav import text
from apps.connav.core import places, rename
from apps.connav.core.jobs import LogLine


class ManyCase(FileCase):
    def run_(self, name):
        return lambda s: s.app.commands[name].run(s.app, s.left)

    def mark(self, s, *names):
        s.left.list.set_selection(list(names))


class Renaming(ManyCase):
    def form(self, s, *more, **fields):
        """Open the form with ``fields``; ``more``: the keys after that."""
        real = __import__("apps.connav.features.rename", fromlist=["x"])._Form
        first = real.__init__

        def init(form, *args):
            first(form, *args)
            form.got.update(fields)
        with mock.patch.object(real, "__init__", init):
            s.play("ALT_F5", s.shot, *more)

    def files(self, *parts):
        return sorted(n for n in os.listdir(self.path(*parts)))

    def test_a_counter(self):
        s = self.screen()
        self.mark(s, "two.txt", "one.txt", "three.py")
        sent = self.submitted(s)
        self.form(s, "ENTER", name="file[C]", width="2", start="5")
        self.assertTrue(s.shots[0].find("file05"))
        self.assertTrue(s.shots[0].find(text.t("multi.counts", new=3, same=0, bad=0)))
        self.assertEqual(self.files("a"), ["file05.txt", "file06.py", "file07.txt", "sub"])
        self.assertEqual(sent[0][0], "rename")
        self.assertEqual(s.marked(), [])

    def test_the_preview_follows_what_is_typed(self):
        s = self.screen()
        self.mark(s, "one.txt")
        self.form(s, *["END"], *"-x", s.shot, "ESCAPE")
        self.assertFalse(s.shots[0].find("one-x.txt"))
        self.assertTrue(s.shots[1].find("one-x.txt"), s.shots[1].text())
        self.assertEqual(self.files("a"), ["one.txt", "sub", "three.py", "two.txt"])

    def test_a_plan_that_cannot_be_done_brings_the_form_back(self):
        s = self.screen()
        self.mark(s, "one.txt", "two.txt")
        sent = self.submitted(s)
        self.form(s, "ENTER", s.shot, "ESCAPE", name="same")
        self.assertTrue(s.shots[0].find(text.t("multi.status.dup")))
        self.assertTrue(s.shots[1].find(text.t("multi.counts", new=0, same=0, bad=2)))
        self.assertTrue(s.shots[1].find("same"))
        self.assertEqual(sent, [])
        # what was typed is still there
        s3 = self.screen()
        self.mark(s3, "one.txt", "two.txt")
        self.form(s3, "END", *["BACKSPACE"] * 3, *"typed", "ENTER", s3.shot, "ESCAPE")
        self.assertTrue(s3.shots[-1].find("typed.txt"), s3.shots[-1].text())
        self.assertTrue(s3.shots[-1].find(text.t("multi.counts", new=0, same=0, bad=2)))
        # a name of an entry that is not marked
        s2 = self.screen()
        self.mark(s2, "one.txt")
        self.form(s2, "ESCAPE", name="two")
        self.assertTrue(s2.shots[0].find(text.t("multi.status.exists")))

    def test_nothing_to_rename(self):
        s = self.screen()
        self.mark(s, "one.txt")
        self.form(s, "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[1].find(text.t("multi.nothing")))

    def test_a_pattern_and_what_is_none(self):
        s = self.screen()
        self.mark(s, "one.txt", "two.txt")
        self.form(s, "ENTER", search=r"^(\w)(\w+)", replace=r"\2\1", regex=True)
        self.assertEqual(self.files("a"), ["neo.txt", "sub", "three.py", "wot.txt"])
        self.mark(s, "neo.txt")
        self.form(s, s.shot, "ENTER", s.shot, "ESCAPE", search="(", regex=True)
        for shot in s.shots[-2:]:
            self.assertTrue(shot.find(text.t("error.invalid-pattern")))
        self.form(s, "ENTER", s.shot, "ESCAPE", start="one")
        self.assertTrue(s.shots[-1].find(text.t("multi.bad_number", field=text.t("multi.start"))))

    def test_a_pattern_that_takes_too_long(self):
        """With these names, and one that no name would help: two sentences."""
        with self.assertRaises(core.EngineError) as caught:
            rename.plan(["a"], "", [], {"search": "a"}, budget=0)
        self.assertEqual(caught.exception.code, "pattern-too-large")
        said = caught.exception.detail
        self.assertEqual(said, "the pattern takes too long for these names")
        s = self.screen()
        for detail, want in ((said, text.t("multi.no_preview")), ("too large", text.t("error.pattern-too-large"))):
            self.mark(s, "one.txt")
            with mock.patch.object(rename, "plan", side_effect=core.EngineError(
                    "pattern-too-large", 0, "", detail, "pattern-too-large")):
                self.form(s, "ESCAPE")
            self.assertTrue(s.shots[-1].find(want), s.shots[-1].text())

    def test_the_case_of_a_name(self):
        s = self.screen()
        self.mark(s, "one.txt")
        self.form(s, "ENTER", s.shot, "ESCAPE", case="wide")
        self.assertTrue(s.shots[0].find(text.t("multi.bad_case", cases="")[:20]))
        self.form(s, "ENTER", case=text.t("multi.case.upper"), ext_case=text.t("multi.case.title"))
        self.assertIn("ONE.Txt", self.files("a"))

    def test_an_exchange(self):
        """Names that are given away in the same list are free."""
        self.data(b"A", "a", "x1")
        self.data(b"B", "a", "x2")
        s = self.screen()
        self.mark(s, "x1", "x2")
        self.form(s, "ENTER", name="x[C]", start="2", step="-1")
        self.assertEqual((self.read("a", "x1"), self.read("a", "x2")), (b"B", b"A"))

    def test_the_whole_plan_is_made_on_a_worker(self):
        s = self.screen()
        self.mark(s, "one.txt")
        threads, real = [], rename.plan

        def plan(names, *args, **kw):
            threads.append(threading.current_thread() is threading.main_thread())
            return real(names, *args, **kw)
        with mock.patch.object(rename, "plan", plan):
            self.form(s, "ENTER", name="new")
        self.assertEqual(threads[:2], [True, False])
        self.assertTrue(self.there("a", "new.txt"))

    def slow(self, wait=None):
        """A pattern that takes too long until it has more than the time of the
        engine; ``wait(stop)`` is called for the whole plan. The budgets."""
        real, asked = rename.plan, []

        def plan(*args, budget=None, stop=None):
            asked.append(budget)
            if wait is not None and stop is not None:
                wait(stop)
            if budget is None or budget < 10:
                raise core.EngineError("pattern-too-large", 0, "", "the pattern takes too long for "
                                       "these names", "pattern-too-large")
            return real(*args, budget=budget, stop=stop)
        return mock.patch.object(rename, "plan", plan), asked

    def test_a_slow_pattern_can_go_on(self):
        """The preview has a small part of a second, the whole plan the time of
        the engine; then the user is asked, and Cancel is the default."""
        s = self.screen()
        self.mark(s, "one.txt")
        patch, asked = self.slow()
        with patch:
            self.form(s, "ENTER", s.shot, "ENTER", s.shot, "ESCAPE", name="new")
            self.assertTrue(s.shots[0].find(text.t("multi.no_preview")), s.shots[0].text())
            self.assertTrue(s.shots[1].find(text.t("multi.slow.title")), s.shots[1].text())
            self.assertTrue(s.shots[2].find(text.t("multi.no_preview")), s.shots[2].text())
            self.assertTrue(self.there("a", "one.txt"))
            self.assertEqual([one is None for one in asked], [False, True, False])
            self.assertLessEqual(asked[0], 0.3)
            del asked[:]
            self.form(s, "ENTER", "LEFT", "ENTER", name="new")
            self.assertGreater(asked[-1], 10)
        self.assertTrue(self.there("a", "new.txt"))

    def test_escape_ends_the_whole_plan(self):
        """The box takes the key, the engine is told, and the form comes back."""
        s = self.screen()
        self.mark(s, "one.txt")
        stops = []

        def wait(stop):
            stops.append(stop)
            end = time.monotonic() + 30
            while not stop.cancelled and time.monotonic() < end:
                time.sleep(0.01)
        patch, _asked = self.slow(wait)
        with patch:
            s.patient = False
            form = s.when(lambda: s.app.overlay is not None)
            again = s.when(lambda: s.app.overlay is not None)
            self.form(s, form, "ENTER", s.when(lambda: stops), s.shot, "ESCAPE", again, s.shot,
                      "ESCAPE", name="new")
            s.until(lambda: not s.app.working)
        self.assertTrue(stops[0].cancelled)
        self.assertTrue(s.shots[1].find(text.t("multi.works")), s.shots[1].text())
        self.assertTrue(s.shots[2].find(text.t("multi.do")), s.shots[2].text())
        self.assertTrue(self.there("a", "one.txt"))

    def test_the_first_ones_are_shown_and_all_are_done(self):
        multi = __import__("apps.connav.features.rename", fromlist=["x"])
        s = self.screen()
        self.mark(s, "two.txt", "one.txt", "three.py")
        with mock.patch.object(multi, "SEEN", 2):
            self.form(s, "ENTER", name="[N]-[C]")
        self.assertTrue(s.shots[0].find(text.t("multi.first", count=2)))
        self.assertEqual(self.files("a"), ["one-1.txt", "sub", "three-2.py", "two-3.txt"])

    def test_the_list_of_all_names(self):
        s = self.screen()
        self.mark(s, "one.txt", "two.txt")
        self.form(s, *["TAB"] * 12, "ENTER", s.shot, "ESCAPE", s.shot, "ESCAPE", name="n[C]")
        self.assertTrue(s.shots[1].find("one.txt \u2192 n1.txt"), s.shots[1].text())
        self.assertTrue(s.shots[2].find(text.t("multi.do")))
        self.assertTrue(self.there("a", "one.txt"))

    def test_rows_of_a_temp_panel(self):
        """Each in its folder, with one counter for all, and the rows go along."""
        s = self.screen()
        s.app.temp.add(1, [self.loc("a", "one.txt"), self.loc("b", "other.txt")], True)
        s.play(lambda s: s.left.go("tmp:1"))
        self.mark(s, "one.txt", "other.txt")
        self.form(s, "ENTER", name="[P][C]")
        self.assertTrue(self.there("a", "a1.txt") and self.there("b", "b2.txt"))
        self.assertEqual([r.location for r in s.app.temp.panels.rows(1)],
                         [self.loc("a", "a1.txt"), self.loc("b", "b2.txt")])
        self.assertEqual(sorted(s.names(s.left)), ["a1.txt", "b2.txt"])


class Sums(ManyCase):
    def sum(self, *parts):
        return hashlib.sha256(self.read(*parts)).hexdigest()

    def test_a_file_with_sums_and_its_check(self):
        s = self.screen()
        self.mark(s, "one.txt", "two.txt")
        s.play(self.run_("file.checksum"), s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find("a.sha256"))
        self.assertEqual(self.read("a", "a.sha256").decode().split(),
                         [self.sum("a", "one.txt"), "*one.txt", self.sum("a", "two.txt"), "*two.txt"])
        self.assertIn("a.sha256", s.names(s.left))
        self.assertIn(text.t("sum.written", count=2, name='"a.sha256"'), self.said(s))
        s.left.list.clear_selection()
        s.play(s.to("a.sha256"), self.run_("file.verify"))
        self.assertIn(text.t("sum.good", count=2), self.said(s))
        self.data(b"other", "a", "one.txt")
        os.remove(self.path("a", "two.txt"))
        s.play(self.run_("file.verify"), s.shot, "ENTER")
        for status in ("mismatch", "missing"):
            self.assertTrue(s.shots[-1].find(text.t("sum.status." + status)), s.shots[-1].text())
        self.assertEqual(s.cursor(s.left), "one.txt")

    def test_a_sums_file_that_is_there_is_not_written_over_unasked(self):
        self.data(b"mine", "a", "one.txt.sha256")
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), self.run_("file.checksum"), "ENTER", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find("one.txt.sha256"))
        self.assertEqual((sent, self.read("a", "one.txt.sha256")), ([], b"mine"))
        s.play(self.run_("file.checksum"), "ENTER", *YES)
        self.assertEqual(self.read("a", "one.txt.sha256").split()[0].decode(),
                         self.sum("a", "one.txt"))

    def test_a_place_that_cannot_be_looked_at_gets_no_file(self):
        eng = self.counting()
        s = self.screen()
        sent = self.submitted(s)
        eng.denied.add(self.loc("a", "one.txt.sha256"))
        s.play(s.to("one.txt"), self.run_("file.checksum"), "ENTER")
        self.assertEqual(sent, [])
        self.assertTrue(self.said(s))

    def test_the_sums_in_a_list(self):
        s = self.screen()
        got = []
        s.app.copy = got.append
        s.play(s.to("one.txt"), self.run_("file.checksum"), "TAB", " ", "ENTER", s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(self.sum("a", "one.txt")[:40]), s.shots[-1].text())
        self.assertEqual(got, [self.sum("a", "one.txt")])
        self.assertEqual(sorted(os.listdir(self.path("a"))),
                         ["one.txt", "sub", "three.py", "two.txt"])

    def test_a_temp_panel_has_no_folder_for_a_file(self):
        s = self.screen()
        s.app.temp.add(1, [self.loc("a", "one.txt")], True)
        s.play(lambda s: s.left.go("tmp:1"), self.run_("file.checksum"), s.shot, "ENTER", s.shot,
               "ESCAPE")
        self.assertFalse(s.shots[0].find(text.t("sum.write")))
        self.assertTrue(s.shots[1].find(self.sum("a", "one.txt")[:40]))

    def test_nothing_was_summed(self):
        """The only source was left out, or has no file in it."""
        s = self.screen()
        s.play(s.to("sub"), self.run_("file.checksum"), "ENTER")
        self.assertIn(text.t("sum.nothing"), self.said(s))
        self.assertNotIn(text.t("sum.written", count=0, name='"sub.sha256"'), self.said(s))
        eng = self.counting()
        s = self.screen()
        s.play(s.to("one.txt"))
        real = s.app.board.jobs.submit
        s.app.board.jobs.submit = lambda kind, sources, *a, **kw: real(
            kind, [self.loc("not", "there")], *a, **dict(kw, errors="skip"))
        s.play(self.run_("file.checksum"), "ENTER")
        self.assertIn(text.t("sum.nothing.left_out"), self.said(s))
        self.assertIsNotNone(eng)

    def test_a_file_that_is_no_list_of_sums(self):
        s = self.screen()
        s.play(s.to("one.txt"), self.run_("file.verify"))
        self.assertIn(text.t("sum.no_sums"), self.said(s))
        s.play(s.to("sub"), self.run_("file.verify"))
        self.assertIn(text.t("sum.no_file"), self.said(s))


class PutBack(ManyCase):
    """An entry that stepped aside for one that replaced it."""

    def setUp(self):
        super().setUp()
        self.aside = "keep.txt~0123456789abcdef.connav-old"
        self.data(b"the only copy", "a", self.aside)

    def offer(self, s, *keys):
        s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.left), s.shot, *keys)
        self.assertTrue(s.shots[0].find("connav-old"), s.shots[0].text())

    def test_it_gets_its_name(self):
        s = self.screen()
        sent = self.submitted(s)
        self.offer(s, "F6", s.shot, "ENTER")
        self.assertTrue(s.shots[1].find(text.t("leftover.back.title")))
        self.assertTrue(s.shots[1].find("keep.txt"))
        self.assertEqual(self.read("a", "keep.txt"), b"the only copy")
        self.assertFalse(self.there("a", self.aside))
        self.assertEqual([one[0] for one in sent], ["rename"])

    def test_a_name_that_is_taken_is_not_written_over(self):
        self.data(b"new", "a", "keep.txt")
        s = self.screen()
        self.offer(s, "F6", "ENTER")
        self.assertEqual((self.read("a", "keep.txt"), self.read("a", self.aside)),
                         (b"new", b"the only copy"))
        self.assertTrue([said for said in self.said(s) if text.error("exists") in said])

    def test_a_name_that_is_taken_while_the_form_is_open(self):
        s = self.screen()
        self.offer(s, "F6", lambda s: self.data(b"new", "a", "keep.txt"), "ENTER")
        self.assertEqual((self.read("a", "keep.txt"), self.read("a", self.aside)),
                         (b"new", b"the only copy"))
        self.assertTrue([said for said in self.said(s) if text.error("exists") in said])

    def test_killed_in_the_middle_of_a_ring(self):
        """Many entries that exchange their names in one ring: whenever the
        process ends, every content is there once, and the one that stepped
        aside gets a name from the list of what is left over."""
        os.remove(self.path("a", self.aside))
        ring = self.folder("ring")
        names = ["n%04d.txt" % n for n in range(1500)]
        for name in names:
            self.data(name.encode(), "ring", name)
        code = "\n".join([
            "import sys, time", "from apps.connav.core import engine, jobs",
            "core = engine.load()", "at = core.loc_local(sys.argv[1])",
            "names = ['n%04d.txt' % n for n in range(1500)]",
            "jobs.Jobs().submit('rename', [core.loc_join(at, n) for n in names],",
            "                   new_names=names[1:] + names[:1])", "print('go', flush=True)",
            "time.sleep(60)"])
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        p = subprocess.Popen([sys.executable, "-c", code, ring], env=env,
                             stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        try:
            self.assertEqual(p.stdout.readline().strip(), b"go")
            end, aside = time.monotonic() + 30, []
            while not aside and time.monotonic() < end:
                aside = [n for n in os.listdir(ring) if n.endswith(".connav-old")]
        finally:
            p.kill()
            p.wait()
        there = os.listdir(ring)
        self.assertEqual(sorted(self.read("ring", n).decode() for n in there), names)
        aside = [n for n in there if n.endswith(".connav-old")]
        if not aside:
            self.skipTest("the ring was done before the process ended")
        free = set(names).difference(there).pop()
        s = self.screen()
        s.play(lambda s: s.left.go(self.loc("ring")))
        self.offer(s, "F6", s.shot, *["BACKSPACE"] * 20, *free, "ENTER")
        self.assertTrue(s.shots[1].find(aside[0].split("~")[0]))
        self.assertEqual(sorted(os.listdir(ring)), names)
        self.assertEqual(sorted(self.read("ring", n).decode() for n in names), names)

    def test_the_name_can_be_completed(self):
        s = self.screen()
        self.offer(s, "F6", *["BACKSPACE"] * 4, *"-long.txt", "ENTER")
        self.assertEqual(self.read("a", "keep-long.txt"), b"the only copy")

    def test_only_what_stepped_aside(self):
        os.remove(self.path("a", self.aside))
        self.data(b"half", "a", "big.connav-part")
        s = self.screen()
        s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.left), "F6", "ESCAPE")
        self.assertIn(text.t("leftover.back.only"), self.said(s))
        self.assertTrue(self.there("a", "big.connav-part"))


class Mounts(ManyCase):
    """A folder with a mount of another machine in it: the engine leaves it
    alone (a stand-in here), and one question is about all of them."""

    def left_alone(self, s, *folders, unknown=()):
        """The next job leaves ``folders`` as they are; what is submitted."""
        sent, board = [], s.app.board
        submit, log = board.jobs.submit, board.jobs.whole_log

        def submitted(kind, sources, destination=None, **options):
            sent.append((kind, list(sources), destination, options))
            now = [at for at in sources if at not in folders or options.get("mounts")]
            # never the trash of the machine the test runs on
            return submit(kind, now, destination, **dict(
                {k: v for k, v in options.items() if k != "mounts"},
                **({"trash": False} if kind == "delete" else {})))

        def logged(id, *args, **kw):    # noqa: A002
            lines = log(id, *args, **kw)
            if len(sent) == 1:
                for at in folders:
                    values = dict.fromkeys(LogLine._fields)
                    paths = [at + os.sep + "m%d" % n for n in range(9)]
                    values.update(kind="error", code="mount-inside", path=at, errno=0, number=0,
                                  detail="\n".join(["9 mounts"] + paths[:8]))
                    if at in unknown:
                        values.update(detail="it is too deep\n" + at + os.sep + "deep", reason="unknown")
                    lines.append(LogLine(**values))
            return lines
        board.jobs.submit, board.jobs.whole_log = submitted, logged
        return sent

    def test_one_question_for_all(self):
        self.folder(os.path.join("a", "zz"))
        s = self.screen()
        sub, zz = self.loc("a", "sub"), self.loc("a", "zz")
        sent = self.left_alone(s, sub, zz, unknown=(zz,))
        self.mark(s, "sub", "zz", "one.txt")
        s.play("SHIFT_DELETE", "LEFT", "ENTER", s.pages(), "ENTER")     # No is the default
        shot = "\n".join(row for page in s.shots for row in inside(page))
        self.assertIn("m0", shot)
        self.assertIn(text.t("mounts.more", count=1), shot)
        self.assertIn(text.t("mounts.unknown"), shot)
        self.assertIn(text.t("mounts.ask.delete", count=2)[:40], shot)
        self.assertEqual(len(sent), 1)
        self.assertTrue(self.there("a", "sub") and self.there("a", "zz"))
        self.assertFalse(self.there("a", "one.txt"))

    def test_nobody_knows_whether_there_is_a_mount(self):
        """A whole folder that goes to the trash or is moved: the question says
        that, and not that there is one."""
        for keys, kind, other in ((("SHIFT_DELETE", "LEFT", "ENTER"), "delete", "one.txt"),
                                  (("F6", "ENTER"), "move", "two.txt")):
            with self.subTest(kind):
                s = self.screen()
                sub = self.loc("a", "sub")
                sent = self.left_alone(s, sub, unknown=(sub,))
                self.mark(s, "sub", other)
                s.play(*keys, s.shot, "ENTER")
                shot = " ".join(" ".join(inside(s.shots[-1])).split())
                self.assertIn(text.t("mounts.ask.unknown." + kind, count=1), shot)
                self.assertIn(text.t("mounts.unknown"), shot)
                self.assertIn("it is too deep", shot)
                self.assertIn(os.sep + "deep", shot)
                self.assertNotIn(text.t("mounts.ask." + kind, count=1), shot)
                self.assertEqual(len(sent), 1)

    def test_a_yes_does_it_for_those(self):
        s = self.screen()
        sub = self.loc("a", "sub")
        sent = self.left_alone(s, sub)
        self.mark(s, "sub", "one.txt")
        s.play("SHIFT_DELETE", "LEFT", "ENTER", s.pages(), *YES)
        self.assertEqual([(one[0], one[1]) for one in sent[1:]], [("delete", [sub])])
        self.assertIs(sent[1][3]["mounts"], True)
        self.assertIs(sent[1][3]["trash"], False)
        self.assertNotIn("mounts", sent[0][3])
        self.assertFalse(self.there("a", "sub"))

    def test_a_move_too_and_a_copy_not(self):
        s = self.screen()
        sub = self.loc("a", "sub")
        sent = self.left_alone(s, sub)
        self.mark(s, "sub", "one.txt")
        s.play("F6", "ENTER", s.pages(), *YES)
        self.assertEqual([one[0] for one in sent], ["move"] * 2)
        self.assertEqual(sent[1][1:3], ([sub], self.loc("b")))
        self.assertTrue(self.there("b", "sub"))
        s = self.screen()
        self.folder(os.path.join("a", "sub"))
        sent = self.left_alone(s, sub)
        self.mark(s, "sub", "two.txt")
        s.play("F5", "ENTER", s.shot)
        # the name of a mount as the question lists it; the bare "m0" can also
        # stand in the random name of the test's folder, which the title shows
        self.assertFalse(s.shots[-1].find(os.sep + "m0"))
        self.assertEqual(len(sent), 1)

    def test_the_wait_for_a_disk_has_an_end(self):
        """A disk that does not answer counts as another machine, and one walk
        is enough for all that ask."""
        go, calls = threading.Event(), []

        class Slow:
            def away_reason(self, location, links=False):
                calls.append(location)
                go.wait(30)
                return None
        engine, at = Slow(), self.loc("a")
        try:
            for _again in range(3):
                self.assertTrue(places.on_server(engine, core, at, 0.05))
            self.assertEqual(calls, [at])
        finally:
            go.set()
        end = time.monotonic() + 30
        while places._ASKED and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(places._ASKED, {})             # the next one asks anew
        self.assertFalse(places.on_server(engine, core, at, 5))
        self.assertEqual(calls, [at, at])


class Packed(ManyCase):
    def test_a_pack_notes_the_folder_it_writes_in(self):
        """What a pack that did not finish leaves is beside the archive, and
        not in it."""
        s = self.screen()
        entry = s.app.board.submit("pack", [self.loc("a", "one.txt")], self.loc("b", "new.zip"),
                                   what="one.txt", away=(), folders=(self.loc("b"),))
        self.assertEqual(entry.kept, self.loc("b"))
        s.play()
        self.assertTrue(self.there("b", "new.zip"))


def large(case):
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__module__": __name__})


for _case in (Renaming, Sums, PutBack, Mounts):
    globals()[_case.__name__ + "Large"] = large(_case)
del _case

if __name__ == "__main__":
    unittest.main()
