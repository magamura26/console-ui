"""Tests of the file operations of the screen: the dialogs of F5 to F8 and
their relatives, the questions of a job, the progress box, the jobs window,
archives, and what is asked before a place on a server is touched. Every test
runs at 80x24 and again at 160x50."""
import json
import os
import threading
import time
import zipfile
from unittest import mock

from connav_support import LIMIT, WINDOWS, idle
from console_ui.testing import Frame
from screen_support import Screen, ScreenCase, core, unittest

from apps.connav import text
from apps.connav.core import engine, jobs, places, state
from apps.connav.features import archive, fileops, options
from apps.connav.features import jobs as jobs_feature
from apps.connav.ui import jobs_view, masks
from apps.connav.ui.fit import cut_middle, quoted, wrapped

BIG = 32 << 20


class FileCase(ScreenCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self._no_jobs)

    def _no_jobs(self):
        known = jobs.Jobs(engine.get())
        for job in known.all():
            if not job.ended:
                known.cancel(job.id)
        self.assertTrue(idle(), "an engine thread stays")

    def read(self, *parts):
        with open(self.path(*parts), "rb") as f:
            return f.read()

    def there(self, *parts):
        return os.path.lexists(self.path(*parts))

    def data(self, data, *parts):
        """A file with ``data``."""
        with open(self.path(*parts), "wb") as f:
            f.write(data)

    def options(self, **values):
        state.save(options.STATE, dict({"version": 1}, **values))

    def submitted(self, s):
        """``[(kind, sources, destination, options)]`` of every job ``s``
        starts from now on; ``away`` is left out when it is ()."""
        out, real = [], s.app.board.jobs.submit

        def submit(kind, sources, destination=None, **options):
            out.append((kind, list(sources), destination,
                        {k: v for k, v in options.items() if (k, v) != ("away", ())}))
            return real(kind, sources, destination, **options)
        s.app.board.jobs.submit = submit
        return out

    def slow(self, s):
        """Jobs of ``s`` stop before their first chunk and go on when they
        are let go; the ids."""
        known, ids = s.app.board.jobs, []
        real = known.submit

        def submit(kind, sources, destination=None, **options):
            ids.append(real(kind, sources, destination, chunk=4096, **options))
            known.pause(ids[-1])
            return ids[-1]
        known.submit = submit
        s.app.board.BOX_AFTER = 0
        return ids

    def big(self, *parts):
        with open(self.path(*parts), "wb") as f:
            f.truncate(BIG)
        with open(self.path(*parts), "rb") as f:
            f.read(1)                   # the scanner of the system looks at it now
        return parts[-1]

    def said(self, s):
        """The messages in the corner."""
        return [t[0] if isinstance(t, tuple) else t["text"] if isinstance(t, dict) else t.text
                for t in s.app._toasts]

    def paused(self, s, id):  # noqa: A002
        """Run until the job is paused with a part of the file written."""
        known = s.app.board.jobs
        end = time.monotonic() + LIMIT
        while True:
            job = known.get(id)
            self.assertLess(time.monotonic(), end, job)
            self.assertFalse(job.ended, job)
            if job.state == "paused":
                if job.bytes_done:
                    s.play()
                    return job
                known.resume(id)
                known.pause(id)


class Copying(FileCase):
    def test_copy_to_the_other_panel(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F5", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(text.t("copy.what", what="one.txt")))
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)
        self.assertEqual(int(os.path.getmtime(self.path("b", "one.txt"))),
                         int(os.path.getmtime(self.path("a", "one.txt"))))
        self.assertIn("one.txt", s.names(s.right))
        self.assertEqual(sent, [("copy", [self.loc("a", "one.txt")], self.loc("b"),
                                 {"exists": "ask", "keep_times": True})])
        self.assertEqual(s.app.targets.folders[0], self.loc("b"))

    def test_the_names_are_those_the_dialog_showed(self):
        s = self.screen()
        sent = self.submitted(s)

        def another(s):
            s.left.list.set_selection(["three.py"])
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", s.shot, another, "ENTER")
        self.assertTrue(s.shots[0].find(text.t("files.count", count=2)))
        self.assertEqual(sent[0][1], [self.loc("a", "one.txt"), self.loc("a", "three.py")])
        self.assertEqual(len(sent), 1)

    def test_a_folder_with_its_files_and_the_selection_goes(self):
        self.data(b"deep", "a", "sub", "deep", "x")
        s = self.screen()
        s.play(s.to("sub"), "INSERT", "F5", "ENTER")
        self.assertEqual(self.read("b", "sub", "deep", "x"), b"deep")
        self.assertEqual(s.marked(), [])
        s.play("CTRL_M")
        self.assertEqual(s.marked(), ["sub"])

    def test_a_new_name_and_a_new_folder(self):
        s = self.screen()
        s.play(s.to("one.txt"), "F5", typed("new.txt"), "ENTER")
        self.assertEqual(self.read("a", "new.txt"), b"x" * 30)
        self.assertEqual(s.cursor(), "new.txt")
        # a folder that is not there is made after a question, and not without it
        s.play(s.to("one.txt"), "F5", typed("made/"), "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find("made"))
        self.assertFalse(self.there("a", "made"))
        s.play(s.to("one.txt"), "F5", typed("made/"), "ENTER", "LEFT", "ENTER")
        self.assertEqual(self.read("a", "made", "one.txt"), b"x" * 30)

    def test_a_destination_behind_a_link_that_leads_away(self):
        """What is there is looked at by the way the user said yes to: a file
        there is no folder, and the names below complete."""
        os.makedirs(self.path("b", "far", "inner"))
        self.file(os.path.join("b", "far", "x.txt"), 1)
        eng = self.counting()
        sub, s = self.loc("b", "far"), self.screen()
        eng.away.add(sub)
        got = []

        def settle(at, trust=None):
            s.app.post(fileops.settle, s.app, at, trust, True, lambda *a: got.append(a))
        # the text of the link cannot be read: an error, and no question
        eng.texts[sub] = None
        file, inner = core.loc_join(sub, "x.txt"), core.loc_join(sub, "inner")
        s.play(lambda s: settle(file))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(got, [])
        self.assertIn(text.error("unreadable-link", sub), [t[0] for t in s.app._toasts])
        # a yes to one that can be read is kept
        del eng.texts[sub]
        complete = fileops.completer(s.app, self.loc("b"), True)
        self.assertEqual(complete("far" + os.sep), [])
        s.play(lambda s: settle(file), s.shot, "LEFT", "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("dest.ask.title")))
        pairs = (sub, eng.HELD),
        self.assertEqual(got, [(sub, "x.txt", pairs)])
        s.play(lambda s: settle(inner))
        self.assertIsNone(s.app.overlay)
        self.assertEqual(got[1:], [(inner, None, pairs)])
        self.assertEqual(sorted(complete("far" + os.sep)), [
            "far" + os.sep + "inner", "far" + os.sep + "x.txt"])
        # nothing is listed where the way ends in an error
        with mock.patch.object(eng, "denied", {inner}):
            del eng.listed[:]
            self.assertEqual(complete(os.path.join("far", "inner", "")), [])
            self.assertEqual(eng.listed, [])
        self.file(os.path.join("b", "near"), 1)
        with mock.patch.object(eng, "denied", {self.loc("b")}):
            self.assertEqual(complete(""), [])
            self.assertEqual(eng.listed, [])
        self.assertIn("near", complete(""))
        # and so are the attributes of what a panel shows there
        s.play("TAB", s.to("far"), "ENTER", s.to("x.txt"), "CTRL_A", s.shot, "ESCAPE")
        self.assertEqual(s.right.away, pairs)
        with mock.patch.object(fileops, "has_trash", return_value=True) as trash:
            s.play("F8", "ESCAPE")
        trash.assert_called_once_with(s.app, sub, pairs)
        self.assertTrue(s.shots[-1].find(text.t("attr.ownership")), s.shots[-1].text())

    def test_several_entries_want_a_folder(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", typed("two.txt"), "ENTER")
        self.assertEqual(self.read("a", "two.txt"), b"x" * 10)
        self.assertIn(text.error("not-a-directory", self.loc("a", "two.txt")), self.said(s)[-1])

    def test_a_mask_that_leaves_one_name_makes_no_new_name_of_the_folder(self):
        """The dialog said "2 entries", so what was typed is a folder."""
        for key in ("F5", "F6"):
            with self.subTest(key):
                self.file(os.path.join("a", "three.py"), 20)
                s = self.screen()
                sent = self.submitted(s)
                s.shots[:] = []
                form = [key, typed("out" + key), "TAB", "TAB"] + list("*.py") + ["ENTER"]
                s.play(s.to("one.txt"), "INSERT", "INSERT", *form + [s.shot, "ESCAPE"])
                self.assertTrue(s.shots[0].find(text.t("dest.make", path="")[-20:]))
                self.assertEqual((sent, self.there("a", "out" + key)), ([], False))
                s.play(*form + ["LEFT", "ENTER"])
                self.assertEqual([x[1:3] for x in sent if x[0] != "mkdir"],
                                 [([self.loc("a", "three.py")], self.loc("a", "out" + key))])
                self.assertNotIn("name", sent[-1][3])
                self.assertEqual(self.read("a", "out" + key, "three.py"), b"x" * 20)

    def test_a_marked_folder_goes_although_the_panel_shows_another_one_now(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play("*", s.to("one.txt"), "F5", typed(self.path("b") + os.sep), "TAB", "TAB",
               *list("*.py") + [lambda s: s.left.go(self.loc("b")), "ENTER"])
        self.assertEqual(sorted(core.loc_name(at) for at in sent[0][1]), ["sub", "three.py"])

    def test_what_was_skipped_stays_marked(self):
        self.file(os.path.join("b", "three.py"), 1)
        self.file(os.path.join("b", "sub"), 1)
        for key in ("F5", "F6"):
            with self.subTest(key):
                self.file(os.path.join("a", "one.txt"), 3)
                self.file(os.path.join("a", "two.txt"), 3)
                s = self.screen()
                s.play("*", key, "ENTER", "ENTER", "ENTER")     # skip, twice
                job = s.app.board.entries[-1].job
                self.assertEqual((job.state, job.skipped + job.errors), ("done", 2))
                self.assertEqual(s.marked(s.left), ["sub", "three.py"])
                os.remove(self.path("b", "one.txt"))
                os.remove(self.path("b", "two.txt"))

    def test_what_a_rule_skipped_keeps_its_mark(self):
        self.file(os.path.join("b", "three.py"), 1)
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", "TAB",
               *[" "] * fileops.RULES.index("skip") + ["ENTER"])
        self.assertEqual(s.app.board.entries[-1].job.skipped, 1)
        self.assertEqual(s.marked(s.left), ["three.py"])

    def test_marks_stay_when_the_log_does_not_hold_all(self):
        s = self.screen()
        job = mock.Mock(errors=0, skipped=2, id=5, log_written=(0, 2, 0), log_kept=(0, 1, 0))
        line = jobs.LogLine("skipped", self.path("a", "one.txt"), 0, "", "left-out", 1)
        note = jobs.LogLine("attrs", self.path("a", "two.txt"), 0, "", "note", 2)
        with mock.patch.object(s.app.board.jobs, "log", lambda id, start=0: [line, note][start and 2:]):
            self.assertIsNone(s.app.board.left_out(job, [(self.loc("a"), None)]))
            job.log_kept, job.skipped = (0, 1, 0), 1
            job.log_written = (0, 1, 3)
            self.assertEqual(s.app.board.left_out(job, [(self.loc("a"), None)]), {"one.txt"})

    def test_a_mask_is_for_the_files(self):
        s = self.screen()
        s.play("*", "F5", *["TAB"] * 2 + list("*.py") + ["ENTER"])
        self.assertEqual(sorted(os.listdir(self.path("b"))), ["other.txt", "sub", "three.py"])
        s.shots[:] = []
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", *["TAB"] * 2 + list("*.zzz") +
               ["ENTER", s.shot, "ESCAPE"])
        self.assertTrue(s.shots[0].find(text.t("copy.mask.none")))
        s.play("F5", "TAB", "TAB", ("PASTE", "*" * masks.LONGEST + "y"), "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[1].find(text.t("mask.long", most=masks.LONGEST)))

    def test_a_mask_with_much_to_do(self):
        """The names are matched on a worker, with a box that ends it; what the
        mask leaves is what is copied, and folders are taken whole."""
        threads, gate, real = [], threading.Event(), core.mask_match

        def match(mask, name):
            if name != "x":                             # that is the look at the mask itself
                threads.append(threading.current_thread())
                gate.wait(30)
            return real(mask, name)
        self.addCleanup(gate.set)
        s = self.screen()
        keys = ["F5", "TAB", "TAB"]
        with mock.patch.object(masks, "AT_ONCE", 3), mock.patch.object(masks, "PIECE", 1), \
                mock.patch.object(core, "mask_match", match):
            s.patient = False
            s.play("*", *keys + list("*.py"), "ENTER", s.shot, "ESCAPE", s.shot)
            self.assertIsNotNone(s.shots[0].find(text.t("mask.works")))
            self.assertIsNone(s.shots[1].find(text.t("mask.works")))
            gate.set()
            s.until(lambda: not s.app.working)
            s.patient = True
            s.play()
            self.assertEqual(sorted(os.listdir(self.path("b"))), ["other.txt"])
            s.play(*keys + list("*.py"), "ENTER")
            self.assertEqual(sorted(os.listdir(self.path("b"))), ["other.txt", "sub", "three.py"])
            s.play(lambda s: s.left.list.set_selection(["one.txt", "two.txt"]),
                   *keys + list("*.zzz"), "ENTER")
            self.assertIn(text.t("copy.mask.none"), [t[0] for t in s.app._toasts])
        self.assertEqual(sorted(os.listdir(self.path("b"))), ["other.txt", "sub", "three.py"])
        self.assertNotIn(threading.main_thread(), threads)

    def test_the_rules(self):
        """The radio group, one rule after the other."""
        old, new = 10 ** 18, 11 * 10 ** 17
        for n, rule in enumerate(fileops.RULES):
            if rule == "ask":
                continue
            with self.subTest(rule):
                self.file(os.path.join("b", "one.txt"), 5, new)
                s = self.screen()
                sent = self.submitted(s)
                s.play(s.to("one.txt"), "F5", "TAB", *[" "] * n + ["ENTER"])
                self.assertEqual(sent[0][3]["exists"], rule)
                # the file there is the newer one, so "newer" leaves it
                self.assertEqual(len(self.read("b", "one.txt")), 30 if rule == "overwrite" else 5)
                self.assertEqual(self.there("b", "one (2).txt"), rule == "rename")
        self.file(os.path.join("b", "one.txt"), 5, old - 10 ** 18)
        s = self.screen()
        s.play(s.to("one.txt"), "F5", "TAB", " ", " ", "ENTER")
        self.assertEqual(len(self.read("b", "one.txt")), 30)

    def test_links_are_followed_in_a_copy_only(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F5", "TAB", "TAB", "TAB", " ", "ENTER")
        self.assertIs(sent[0][3]["follow_links"], True)
        s.play(s.to("two.txt"), "F6", s.shot, "ESCAPE")
        self.assertFalse(s.shots[0].find(text.t("copy.follow")))

    def test_the_same_place(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F5", typed("one.txt"), "ENTER")
        self.assertEqual(sent, [])
        self.assertIn(text.error("same-file"), self.said(s)[-1])


class Moving(FileCase):
    def test_move(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F6", "ENTER")
        self.assertEqual(sorted(os.listdir(self.path("a"))), ["sub", "two.txt"])
        self.assertEqual(sorted(os.listdir(self.path("b"))), ["one.txt", "other.txt", "three.py"])
        self.assertNotIn("one.txt", s.names(s.left))
        self.assertIn("one.txt", s.names(s.right))

    def test_rename(self):
        s = self.screen()
        s.play(s.to("one.txt"), "SHIFT_F6", *["BACKSPACE"] * 7 + list("zz") + ["ENTER"])
        self.assertEqual(self.read("a", "zz"), b"x" * 30)
        self.assertFalse(self.there("a", "one.txt"))
        self.assertEqual(s.cursor(), "zz")
        s.play("SHIFT_F6", "ENTER")                      # the same name: nothing to do
        self.assertEqual(len(s.app.board.entries), 1)
        s.play("SHIFT_F6", "/", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.error("invalid-name")))

    def test_a_job_that_ends_at_once(self):
        """The engine is done before ``submit`` is back."""
        real = jobs.Jobs.submit

        def submit(self, *args, **kw):
            id = real(self, *args, **kw)  # noqa: A001
            self.wait(id, LIMIT)
            return id
        s = self.screen()
        with mock.patch.object(jobs.Jobs, "submit", submit):
            s.play(s.to("one.txt"), "SHIFT_F6", *["BACKSPACE"] * 7 + list("zz") + ["ENTER"])
        self.assertEqual(s.cursor(), "zz")

    def test_a_folder_in_other_letters(self):
        s = self.screen()
        s.play(s.to("sub"), "F6", typed("SUB"), "ENTER")
        self.assertIn("SUB", os.listdir(self.path("a")))
        self.assertNotIn("sub", os.listdir(self.path("a")))
        self.assertEqual(s.cursor(), "SUB")

    def test_a_copy_beside_itself(self):
        s = self.screen()
        s.play(s.to("one.txt"), "SHIFT_F5", "ENTER", s.shot, "END", "2", "ENTER")
        self.assertTrue(s.shots[0].find(text.error("same-file")))
        self.assertEqual(self.read("a", "one.txt2"), b"x" * 30)
        self.assertTrue(self.there("a", "one.txt"))
        self.assertEqual(s.cursor(), "one.txt2")

    def test_the_rename_field_shows_an_odd_name_and_keeps_it(self):
        odd = "a\u202eb.txt"
        self.data(b"odd", "a", odd)
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to(odd), "SHIFT_F6", s.shot, "ENTER", s.shot)      # as it was: no job
        self.assertFalse(s.shots[1].find(text.t("rename.to")))
        self.assertTrue(s.shots[0].find("a\\u202eb.txt"))
        self.assertEqual(sent, [])
        s.play(s.to(odd), "SHIFT_F6", *["BACKSPACE"] * 12 + ["n", "ENTER"])
        self.assertEqual(self.read("a", "n"), b"odd")

    def test_the_cursor_stays_where_the_user_went(self):
        s = self.screen()
        ids = self.slow(s)
        s.busy = True
        s.play(s.to("one.txt"), "SHIFT_F6", *["BACKSPACE"] * 7 + list("zz") + ["ENTER"])
        s.app.board.background()
        s.play(s.to("two.txt"))
        s.app.board.jobs.resume(ids[0])
        s.busy = False
        s.play()
        self.assertTrue(self.there("a", "zz"))
        self.assertEqual(s.cursor(), "two.txt")


class Menus(FileCase):
    def test_the_end_of_the_files_menu_can_be_reached(self):
        s = self.screen()
        s.play(s.to("one.txt"), "F9", "RIGHT", "UP", s.shot, *["UP"] * 7, "ENTER", s.shot,
               "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("act.archive.extract").replace("&", "")))
        self.assertTrue(s.shots[0].find(text.t("act.connav.quit").replace("&", "")))
        self.assertTrue(s.shots[1].find(text.t("job.kind.pack")))


class Making(FileCase):
    def test_a_folder(self):
        s = self.screen()
        s.play("F7", *list("new") + ["ENTER"])
        self.assertTrue(os.path.isdir(self.path("a", "new")))
        self.assertEqual(s.cursor(), "new")
        s.play("F7", *list("x/y") + ["ENTER"])
        self.assertTrue(os.path.isdir(self.path("a", "x", "y")))
        self.assertEqual(s.cursor(), "x")
        s.play("F7", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.error("invalid-name")))
        s.play("F7", *list("sub") + ["ENTER", s.shot, "TAB", "RIGHT", "ENTER"])     # skip
        self.assertTrue(s.shots[-1].find(text.error("exists")))

    def test_a_new_file_needs_somebody_who_makes_it(self):
        s = self.screen()
        del s.app.makers[:]
        s.play("SHIFT_F4", s.shot)
        self.assertFalse(s.shots[0].find(text.t("new.title")))
        made = []
        s.app.makers.append(lambda app, pane, at: made.append(at) or True)
        s.play("SHIFT_F4", *list("n.txt") + ["ENTER"])
        self.assertEqual(made, [self.loc("a", "n.txt")])

    def test_a_link(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "ALT_F6", "TAB", "RIGHT", "ENTER")
        self.assertTrue(os.path.samefile(self.path("a", "one.txt"), self.path("b", "one.txt")))
        self.assertEqual(sent[0][3], {"link": "hard"})
        with mock.patch.object(s.app.board.jobs, "submit", side_effect=core.EngineError("io")):
            s.play(s.to("sub"), "ALT_F6", "ENTER")
        s = self.screen()
        sent = self.submitted(s)
        s.app.board.jobs.submit = lambda *a, **kw: sent.append((a, kw)) or 10 ** 9
        s.app.board.jobs.get = lambda id: jobs.Job(
            id, "link", "paused", 0, 0, 0, 0, None, 0.0, 0, 0, None, None, 0, 0)
        s.play(s.to("sub"), "ALT_F6", "ENTER")
        self.assertEqual(sent[0][1], {"away": (), "link": "symbolic", "link_folder": True})


class Deleting(FileCase):
    def test_for_good(self):
        s = self.screen()
        s.play(s.to("one.txt"), "SHIFT_DELETE", s.shot, "ENTER")    # the default is Cancel
        self.assertTrue(self.there("a", "one.txt"))
        self.assertTrue(s.shots[0].find(text.t("delete.wipe", what='"one.txt"')))
        self.assertTrue(s.shots[0].find(text.t("delete.wipe.good")))
        s.play(s.to("one.txt"), "SHIFT_DELETE", "LEFT", "ENTER")
        self.assertFalse(self.there("a", "one.txt"))
        self.assertNotIn("one.txt", s.names())
        self.assertEqual(s.cursor(), "three.py")

    def ahead(self, s, *keys):
        """Type ``keys`` at once, before anything they open was drawn."""
        s.app.SETTLE = 3600
        s.run([list(keys)], max_ticks=2)
        s.app.SETTLE = 0

    def test_enter_typed_ahead_confirms_the_trash_only(self):
        with zipfile.ZipFile(self.path("a", "z.zip"), "w") as z:
            z.writestr("m1", b"1")
            z.writestr("m2", b"2")
        s = self.screen()
        sent = []
        with mock.patch.object(s.app.board, "submit", lambda *a, **kw: sent.append(kw["trash"])):
            # on a disk of this machine F8 and Enter are the trash
            s.play(s.to("one.txt"))
            self.ahead(s, "F8", "ENTER")
            self.assertEqual(sent, [True])
            # Shift+Del is for good
            self.ahead(s, "SHIFT_DELETE", "LEFT", "ENTER")
            s.play("SHIFT_DELETE", "ENTER")
            self.assertEqual(sent, [True])
            # so is F8 on a member of an archive, asked also when F8 does not ask
            s.play(s.to("z.zip"), "ENTER", s.to("m1"))
            for confirm in (True, False):
                s.app.options.change({"confirm_delete": confirm})
                s.play()
                self.ahead(s, "F8", "LEFT", "ENTER")
                s.shots[:] = []
                s.play("F8", s.shot, "ENTER")
                self.assertEqual(sent, [True])
                self.assertTrue(s.shots[0].find(text.t("delete.wipe.good")))
            s.play("F8", "LEFT", "ENTER")
            self.assertEqual(sent, [True, False])

    def test_a_place_that_may_have_no_trash(self):
        self.counting(self.loc("b"))
        s = self.screen(self.loc("b"), self.loc("a"))
        sent = []
        with mock.patch.object(s.app.board, "submit", lambda *a, **kw: sent.append(kw["trash"])):
            s.play(s.to("other.txt"))
            self.ahead(s, "F8", "LEFT", "ENTER")
            s.play("F8", s.shot, "ENTER")
            self.assertEqual(sent, [])
            self.assertTrue(s.shots[0].find(text.t("delete.maybe")[:40]))
            s.play("F8", "LEFT", "ENTER")
            self.assertEqual(sent, [True])
        # behind a link the user followed to a server, and on a stick
        self.assertTrue(fileops.has_trash(s.app, self.loc("a", "sub")))
        kinds = [tuple(r[:2]) + ("removable",) + tuple(r[3:]) for r in s.app.drives()]
        with mock.patch.object(s.app, "drives", lambda: kinds):
            self.assertFalse(fileops.has_trash(s.app, self.loc("a", "sub")))
        self.assertFalse(fileops.has_trash(s.app, self.loc("a", "sub"), True))

    def test_a_long_name_leaves_the_warning_whole(self):
        name = "begin" + "x" * 130 + "end"
        self.file(os.path.join("a", name), 1)
        s = self.screen()
        s.play(s.to(name), "SHIFT_DELETE", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("delete.wipe.good")))
        self.assertTrue(s.shots[0].find('"beginx'))
        self.assertTrue(s.shots[0].find('xend"'))

    def test_the_trash(self):
        """The job is not run: a test puts nothing in the trash of the user."""
        s = self.screen()
        sent = []
        with mock.patch.object(s.app.board, "submit", lambda *a, **kw: sent.append((a, kw))):
            s.play(s.to("one.txt"), "INSERT", "INSERT", "F8", s.shot, "ESCAPE")
            self.assertEqual(sent, [])
            self.assertTrue(s.shots[0].find("three.py"))
            s.play("F8", "ENTER")
            s.play("SHIFT_DELETE", "LEFT", "ENTER")
        self.assertEqual([a[:2] for a, _kw in sent],
                         [("delete", [self.loc("a", "one.txt"), self.loc("a", "three.py")])] * 2)
        self.assertEqual([kw["trash"] for _a, kw in sent], [True, False])

    def test_the_confirmations_can_be_switched_off(self):
        s = self.screen()
        s.play("F9", *["RIGHT"] * 4 + [s.shot, "ESCAPE", "ESCAPE"])
        self.assertTrue(s.shots[0].find("Confirmations"))
        s.play(lambda s: s.app.commands["options.confirm"].run(s.app, s.pane),
               " ", "TAB", " ", "ENTER")
        with open(state.path(options.STATE), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"version": 1, "confirm_delete": False,
                                            "confirm_overwrite": False, "confirm_commands": True})
        s = self.again(self.loc("a"), self.loc("b"))
        sent = []
        with mock.patch.object(s.app.board, "submit", lambda *a, **kw: sent.append(kw)):
            s.play(s.to("one.txt"), "F8")                       # at once
            self.assertEqual([kw["trash"] for kw in sent], [True])
            s.play(s.to("one.txt"), "SHIFT_DELETE", "ENTER")    # still asks
            self.assertEqual(len(sent), 1)
        self.file(os.path.join("b", "one.txt"), 5)
        s.play(s.to("one.txt"), "F5", "ENTER")
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)

    def test_an_option_file_with_anything_in_it(self):
        for data in ([], {"confirm_delete": "no"}, {"confirm_delete": 0}):
            state.save(options.STATE, data)
            s = self.screen()
            self.assertIs(s.app.options["confirm_delete"], True)

    def test_an_option_that_could_not_be_written_is_written_at_the_end(self):
        s = self.screen()
        with mock.patch.object(state, "save", lambda name, data: "why"):
            s.app.options.change({"confirm_delete": False})
            s.play()
            self.assertIn("why", self.said(s)[-1])
        s.play()
        self.assertIs(state.load(options.STATE)["confirm_delete"], False)


class Questions(FileCase):
    def setUp(self):
        super().setUp()
        for name in ("one.txt", "three.py", "two.txt"):
            self.file(os.path.join("b", name), 1)

    def test_overwrite_all(self):
        s = self.screen()
        s.play("*", "F5", "ENTER", s.shot, "LEFT", "TAB", "TAB", " ", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(text.t("job.ask.exists", path="")[:14]))
        self.assertTrue(s.shots[0].find(text.t("job.choice.newer")))
        self.assertEqual([len(self.read("b", n)) for n in ("one.txt", "three.py", "two.txt")],
                         [30, 20, 10])
        self.assertEqual(len([x for x in s.shots if x.find(text.t("ask.choice"))]), 2)

    def test_one_after_the_other(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "INSERT", "F5", "ENTER",
               "ENTER",                                         # skip is the default
               "RIGHT", "ENTER",                                # rename, a free name
               "RIGHT", "TAB", *list("own") + ["ENTER"])        # rename, this name
        self.assertEqual(len(self.read("b", "one.txt")), 1)
        self.assertEqual(len(self.read("b", "three (2).py")), 20)
        self.assertEqual(len(self.read("b", "own")), 10)
        self.assertEqual(self.said(s)[-1],
                         text.t("jobs.skipped", title="Copy 3 entries", skipped=1))

    def test_escape_ends_the_job(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", "ENTER", "ESCAPE")
        self.assertEqual(s.app.board.entries[0].job.state, "cancelled")
        self.assertEqual(len(self.read("b", "three.py")), 1)

    def test_a_folder_in_the_way(self):
        os.remove(self.path("b", "one.txt"))
        self.folder(os.path.join("b", "one.txt"))
        s = self.screen()
        s.play(s.to("one.txt"), "F5", "ENTER", s.shot, "RIGHT", "ENTER")
        self.assertFalse(s.shots[0].find(text.t("job.choice.overwrite")))
        self.assertTrue(s.shots[0].find(text.t("job.choice.rename")))
        self.assertEqual(len(self.read("b", "one (2).txt")), 30)

    def test_an_error(self):
        s = self.screen()

        def gone(_s):
            os.remove(self.path("a", "one.txt"))
            os.remove(self.path("a", "three.py"))

        def back(_s):
            self.data(b"again", "a", "one.txt")
        about = []                      # a long path is broken into lines, the name too

        def shot(s):
            s.shot()
            about.append(core.loc_name(s.app.board.entries[0].job.question.path))
        s.play(s.to("one.txt"), "INSERT", "INSERT", "INSERT", "F5", *["TAB"] + [" "] +
               [gone, "ENTER", shot, back, "ENTER",                 # retry
                shot, " ", "TAB", "TAB", "ENTER"])                  # for all, skip
        self.assertTrue(s.shots[0].find(text.t("error.not-found")))
        self.assertEqual(about, ["one.txt", "three.py"])
        self.assertEqual(self.read("b", "one.txt"), b"again")
        self.assertEqual(len(self.read("b", "two.txt")), 10)
        job = s.app.board.entries[0].job
        self.assertEqual((job.state, job.errors), ("done", 1))
        self.assertIn(text.t("jobs.left", title="Copy 3 entries", errors=1, skipped=0),
                      self.said(s)[-1])
        # the jobs window has the line of the log
        s.shots[:] = []
        s.play("SHIFT_F12", s.shot, "l", s.shot, "ESCAPE", "ESCAPE")
        self.assertTrue(s.shots[0].find("(1 failed, 0 left out)"))
        # a long line is cut at its beginning
        self.assertTrue(s.shots[1].find("three.py"))
        self.assertEqual([(line.code, core.loc_name(line.path)) for line in
                          s.app.board.jobs.log(job.id)], [("not-found", "three.py")])

    @unittest.skipUnless(WINDOWS, "a folder that is blind to case")
    def test_a_twin(self):
        with zipfile.ZipFile(self.path("a", "t.zip"), "w") as z:
            z.writestr("A.TXT", b"1")
            z.writestr("a.txt", b"22")
        s = self.screen()
        s.play(s.to("t.zip"), "ENTER")
        s.play("*", "F5", "ENTER", s.shot, "RIGHT", "ENTER")
        self.assertFalse(s.shots[0].find(text.t("ask.all")))
        self.assertTrue(s.shots[0].find("This job wrote"))
        self.assertEqual(sorted(len(self.read("b", n)) for n in ("a.txt", "a (2).txt")), [1, 2])

    @unittest.skipUnless(WINDOWS, "a name Windows does not take")
    def test_a_name(self):
        with zipfile.ZipFile(self.path("a", "n.zip"), "w") as z:
            z.writestr("aux.c", b"1")
            z.writestr("con", b"22")
            z.writestr("nul", b"333")
        s = self.screen()
        s.play(s.to("n.zip"), "ENTER")
        self.assertEqual(s.names(), ["..", "aux.c", "con", "nul"])
        s.play("*", "F5", "ENTER", s.shot, "ENTER", s.shot, *["BACKSPACE"] * 5 + ["n", "ENTER"] + [
               s.shot, "TAB", " ", "TAB", "TAB", "ENTER"])          # for all, skip
        self.assertTrue(s.shots[0].find("aux.c"))
        self.assertTrue(s.shots[1].find(text.t("ask.other_name")))
        self.assertEqual(self.read("b", "n"), b"1")
        self.assertEqual(s.app.board.entries[0].job.skipped, 2)

    def test_the_trash_question(self):
        """An archive has no trash."""
        with zipfile.ZipFile(self.path("a", "t.zip"), "w") as z:
            for name in ("m1", "m2", "m3"):
                z.writestr(name, b"1")
        s = self.screen()
        s.play(s.to("t.zip"), "ENTER")
        root = s.left.location
        s.play(lambda s: s.app.board.submit(
            "delete", [core.loc_join(root, n) for n in ("m1", "m2")], folders=(root,),
            trash=True, away=()), wait_dialog, s.shot, "ENTER",              # skip
            " ", "TAB", "TAB", "ENTER")                             # for all, delete
        self.assertTrue(s.shots[0].find(text.t("error.no-trash")))
        self.assertTrue(s.shots[0].find(text.t("job.choice.delete")))
        self.assertEqual(s.names(), ["..", "m1", "m3"])
        with zipfile.ZipFile(self.path("a", "t.zip")) as z:
            self.assertEqual(z.namelist(), ["m1", "m3"])

    def test_the_question_before_a_bomb_is_unpacked(self):
        with zipfile.ZipFile(self.path("a", "r.zip"), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("zeros", bytes(70 << 20))
        s = self.screen()
        s.play(s.to("r.zip"), "SHIFT_F2", "ENTER", s.shot, "ENTER")     # Cancel is first
        self.assertTrue(s.shots[0].find(format(70 << 20, ",")))
        self.assertFalse(self.there("b", "zeros"))
        s.play(s.to("r.zip"), "SHIFT_F2", "ENTER", "RIGHT", "ENTER")
        self.assertEqual(os.path.getsize(self.path("b", "zeros")), 70 << 20)

    def test_a_question_waits_for_another_dialog(self):
        s = self.screen()
        s.busy = True
        s.app.board.AGAIN = 0.01
        ids = self.slow(s)

        def start(s):
            s.app.board.submit("copy", [self.loc("a", "one.txt")], self.loc("b"), what="one.txt", away=())

        def on(s):
            s.app.board.jobs.resume(ids[0])

        s.play("F7", start, on, *self.held_back(s) + [s.shot, "ESCAPE", self.question(s), "LEFT",
                                                      "ENTER"])
        self.assertTrue(s.shots[0].find(text.t("folder.title")))
        self.assertFalse(s.shots[0].find(text.t("ask.choice")))
        s.until(lambda: not s.app.board.running())
        self.assertEqual(len(self.read("b", "one.txt")), 30)

    def held_back(self, s):
        """Steps: wait until the board wanted to ask, twice, and did not
        because a dialog is open."""
        tries, real = [], s.app.board._ask_next

        def count():
            tries.append(s.app.board.entries[0].asks)
            real()
        s.app.board._ask_next = count
        return [s.when(lambda: tries.count(True) > 1)]

    def question(self, s):
        """A step: wait until a question of a job is on the screen."""
        return s.when(lambda: Frame.from_screen(s.app.screen).find(text.t("ask.choice")))


    def test_a_question_waits_for_a_menu(self):
        s = self.screen()
        s.busy = True
        s.app.board.AGAIN = 0.01
        s.play("F9",
               lambda s: s.app.board.submit("copy", [self.loc("a", "one.txt")], self.loc("b"), away=()),
               *self.held_back(s) + ["DOWN", s.shot, "ESCAPE", self.question(s), "ENTER"])
        self.assertFalse(s.shots[0].find(text.t("ask.choice")))
        s.until(lambda: not s.app.board.running())
        self.assertEqual(s.app.board.entries[0].job.skipped, 1)

    def test_a_question_goes_when_its_job_ends(self):
        s = self.screen()
        s.busy = True
        given = []

        def cancel(s):
            entry = s.app.board.entries[0]
            s.app.board.jobs.answer = lambda *a: given.append(a)
            s.app.board.jobs.cancel(entry.id)
        s.play(s.to("one.txt"), "F5", "ENTER", self.question(s), cancel,
               s.when(lambda: s.app.overlay is None))
        self.assertTrue(s.app.board.entries[0].over)
        self.assertEqual(given, [])
        self.assertIn(text.t("jobs.gone", title="Copy one.txt"), self.said(s))

    def test_the_answer_goes_to_the_job_that_asked(self):
        """Two jobs ask at once; the one that is not in front is answered."""
        s = self.screen()
        s.busy = True
        board = s.app.board
        board._pops = lambda entry: False
        for name in ("one.txt", "two.txt"):
            board.submit("copy", [self.loc("a", name)], self.loc("b"), what=name, away=())
        first, second = board.entries
        s.until(lambda: first.asks and second.asks)
        self.assertIs(board.front, second)
        s.play("SHIFT_F12", "UP", "UP", "ENTER", self.question(s), s.shot, "LEFT", "ENTER",
               s.when(lambda: first.over), "ESCAPE")
        self.assertTrue(s.shots[0].find("one.txt"))
        self.assertEqual([len(self.read("b", n)) for n in ("one.txt", "two.txt")], [30, 1])
        self.assertTrue(second.asks)

    def test_a_name_that_is_none_is_not_tried_again(self):
        """An error with that code can not go away by itself."""
        s = self.screen()
        got = []
        for code in ("invalid-name", "permission"):
            question = jobs.Question(1, "error", code, self.loc("a", "one.txt"), None,
                                     None, None, None, None)
            s.play(lambda s, q=question: got.append(jobs_view.ask(
                s.app, "Copy", q, s.app.board.jobs.choices("error"))), "ENTER")
        self.assertEqual([choice for choice, _all, _name in got], ["skip", "retry"])

    def test_an_answer_that_is_on_its_way_is_not_asked_for_again(self):
        s = self.screen()
        given = []
        real = s.app.board.jobs.answer
        s.app.board.jobs.answer = lambda *a: given.append(a)
        s.play(s.to("one.txt"), "F5", "ENTER", "ENTER", s.shot)
        self.assertEqual(len(given), 1)
        self.assertFalse(s.shots[0].find(text.t("ask.choice")))
        real(*given[0])
        s.until(lambda: not s.app.board.running())

    def test_a_panel_below_a_folder_that_changed_is_read_again(self):
        eng = self.counting()
        s = self.screen(self.loc("a", "sub"), self.loc("b"))
        del eng.listed[:]
        s.app.board.submit("mkdir", [self.loc("a", "made")], folders=(self.loc("a"),), away=())
        s.until(lambda: not s.app.board.running())
        self.assertEqual(eng.listed, [self.loc("a", "sub")])

    def test_a_key_typed_before_the_question_does_not_answer_it(self):
        """Each kind, with keys that would overwrite, delete or go on."""
        s = self.screen()
        board = s.app.board
        # shown and not looked at; the real path can be too long for a line
        short = core.loc_local("C:\\t\\one.txt" if WINDOWS else "/t/one.txt")
        for kind, code, keys in (("exists", "exists", ["LEFT", "ENTER"]),
                                 ("error", "permission", ["ENTER"]),
                                 ("trash", "no-trash", ["TAB", "TAB", "ENTER"]),
                                 ("unpack", "ratio", ["RIGHT", "ENTER"]),
                                 ("name", "invalid-name", ["x", "ENTER"])):
            with self.subTest(kind=kind):
                question = jobs.Question(1, kind, code, short, core.loc_parent(short),
                                         5, 10 ** 18, 6, 10 ** 18)
                got = []

                def ask(s, question=question, got=got):
                    s.app._pending.extend(keys)         # read, and not used yet
                    got.append(jobs_view.ask(s.app, "Copy", question,
                                             board.jobs.choices(question.kind)))
                s.app.SETTLE = 3600                     # typed right after it was drawn
                s.shots[:] = []
                s.play(ask, *keys + [s.shot, lambda s: setattr(s.app, "SETTLE", 0), "ESCAPE"])
                self.assertEqual(got, [("cancel", False, None)])
                self.assertTrue(s.shots[0].find("one.txt"))

    def test_a_panel_that_became_a_link_is_not_asked_about_by_a_job(self):
        """The end of a job reads the panels again; no key wanted that."""
        eng = self.counting()
        s = self.screen(self.loc("a", "sub"), self.loc("b"))
        eng.away.add(self.loc("a", "sub"))
        del eng.listed[:]
        with mock.patch.object(s.app, "ask_yes") as ask:
            s.app.board.submit("mkdir", [self.loc("a", "sub", "made")],
                               folders=(self.loc("a", "sub"),), away=())
            s.until(lambda: s.left.held)
        ask.assert_not_called()
        self.assertNotIn(self.loc("a", "sub"), eng.listed)


class Logs(FileCase):
    def test_a_late_error_is_read_first(self):
        """1100 entries that were left out, and one error after them."""
        for n in range(1100):
            for side in "ab":
                open(self.path(side, "f%04d" % n), "wb").close()
        s = self.screen()
        sources = [self.loc("a", "f%04d" % n) for n in range(1100)] + [self.loc("a", "gone")]
        s.app.board.submit("copy", sources, self.loc("b"), what="many", exists="skip", errors="skip", away=())
        s.play()
        entry = s.app.board.entries[-1]
        self.assertEqual((entry.job.errors, entry.job.skipped), (1, 1100))
        self.assertEqual(self.said(s)[-1],
                         text.t("jobs.left", title=entry.title, errors=1, skipped=1100))
        lines = s.app.board.jobs.whole_log(entry.id)
        self.assertEqual([line.kind for line in lines], ["error"] + ["left-out"] * 500)
        for old in (entry.job, entry.job._replace(log_written=(0, 0, 0), log_kept=(0, 0, 0))):
            entry.job = old                     # what the last turn of the loop knew of it
            s.play(lambda s: s.app.post(s.app.board.show_log, entry), wait_dialog, s.shot, "ESCAPE")
            rows = [r for r in s.shots[-1].text().split("\n") if "Not found" in r or "not kept" in r]
            self.assertEqual(len(rows), 2, s.shots[-1].text())
            self.assertIn("Not found", rows[0])
            self.assertIn(text.t("jobs.log.more.left-out", count=600), rows[1])

    def test_a_log_without_a_line_says_so(self):
        s = self.screen()
        s.app.board.submit("copy", [self.loc("a", "one.txt")], self.loc("b"), what="one", away=())
        s.play()
        entry = s.app.board.entries[-1]
        self.assertEqual(entry.job.state, "done")
        job, told = entry.job, s.app.board.jobs.told
        clean, far = text.t("jobs.log.clean"), text.t("jobs.log.clean.far")
        for state, said, other in (("done", clean, far), ("running", far, clean)):
            now = job._replace(state=state)
            with mock.patch.object(s.app.board.jobs, "told", lambda id, now=now: (now, told(id)[1])):
                s.play(lambda s: s.app.post(s.app.board.show_log, entry), wait_dialog, s.shot,
                       "ESCAPE")
            self.assertTrue(s.shots[-1].find(said), s.shots[-1].text())
            self.assertFalse(s.shots[-1].find(other))
            self.assertTrue(s.shots[-1].find(text.t("jobs.log.holds")))
        s.app.board.submit("copy", [self.loc("a", "gone")], self.loc("b"), what="gone",
                           errors="skip", away=())
        s.play()
        entry = s.app.board.entries[-1]
        s.play(lambda s: s.app.post(s.app.board.show_log, entry), wait_dialog, s.shot, "ESCAPE")
        self.assertTrue(s.shots[-1].find(text.t("jobs.log.holds")))
        self.assertTrue(s.shots[-1].find("Not found"))
        self.assertFalse(s.shots[-1].find(clean))

    def test_a_long_path_leaves_the_reason_whole(self):
        s = self.screen()
        deep = [self.loc("a", *["folder%02d" % n for n in range(12)] + ["gone%d.txt" % n])
                for n in range(2)]
        s.app.board.submit("copy", deep, self.loc("b"), what="many", errors="skip", away=())
        s.play()
        entry = s.app.board.entries[-1]
        s.play(lambda s: s.app.post(s.app.board.show_log, entry), wait_dialog, s.shot, "ESCAPE")
        for n in range(2):              # a row for each, with its end
            row = [r for r in s.shots[-1].text().split("\n") if "folder11" in r]
            self.assertEqual(len(row), 2, s.shots[-1].text())
            self.assertIn(text.error("not-found") + ": ", row[n])

    def test_a_remark_is_no_failure(self):
        """The kind of a line counts, not what its code is called."""
        s = self.screen()
        job = jobs.Job(3, "copy", "done", 2, 2, 5, 5, None, 0.0, 0, 0, None, None, 1, 0,
                       (0, 0, 1), (0, 0, 1))
        entry = mock.Mock(job=job, title="T")
        s.app.board._say_end(entry, True)
        self.assertEqual(self.said(s)[-1], text.t("jobs.notes", title="T"))
        s.app.board._say_end(mock.Mock(job=job._replace(skipped=2), title="T"), True)
        self.assertEqual(self.said(s)[-1], text.t("jobs.skipped", title="T", skipped=2))


class Working(FileCase):
    """A job that takes a while."""

    def start(self, s, name="big"):
        self.big("a", name)
        s.left.refresh()
        s.play()
        ids = self.slow(s)
        s.play(s.to(name), "F5", "ENTER")
        s.until(lambda: s.app.board.box is not None)
        return ids

    def test_the_box_and_cancel(self):
        s = self.screen()
        ids = self.start(s)
        self.paused(s, ids[0])
        self.assertTrue(s.play().find("Copy big"))
        self.assertTrue(s.frames[-1].find(text.t("job.state.paused")))
        self.assertTrue(any(n.endswith(".connav-part") for n in os.listdir(self.path("b"))))
        cursor = s.cursor()
        s.play("DOWN")                              # the box has the keys
        self.assertEqual(s.cursor(), cursor)
        s.play("ESCAPE", s.shot, "ENTER")           # No is the default, and no letter is a yes
        s.play("ESCAPE", "y", "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("jobs.cancel.title")))
        self.assertEqual(s.app.board.jobs.get(ids[0]).state, "paused")
        self.assertIsNotNone(s.app.board.box)
        s.play("ESCAPE", "LEFT", "ENTER")
        s.until(lambda: not s.app.board.running())
        self.assertIsNone(s.app.board.box)
        self.assertEqual(os.listdir(self.path("b")), ["other.txt"])
        self.assertTrue(self.there("a", "big"))
        self.assertIn(text.t("jobs.cancelled", title="Copy big"), self.said(s)[-1])

    def test_a_box_that_opens_by_itself_takes_no_key_meant_for_the_panel(self):
        s = self.screen()
        s.app.SETTLE = 3600
        ids = self.start(s)
        box, before = s.app.board.box, s.app.board.jobs.get(ids[0]).state
        x, y, w, h = box._rect(s.app.screen)
        with mock.patch.object(box, "press") as press:
            s.play("ENTER", " ", "ESCAPE", s.shot)
            for bx in range(x, x + w, 3):
                box.on_click(s.app, bx, y + h - 2)
        press.assert_not_called()
        self.assertFalse(s.shots[0].find(text.t("jobs.cancel.title")))
        self.assertEqual((before, s.app.board.jobs.get(ids[0]).state), ("paused", "paused"))
        # the one the user opens in the jobs window takes them at once
        s.app.board.background()
        s.play("SHIFT_F12", "ENTER", "RIGHT", "ENTER")
        self.assertIsNone(s.app.board.box)
        self.assertFalse(s.app.board.entries[0].over)

    def test_the_question_to_cancel_goes_when_the_job_ends(self):
        s = self.screen()
        ids = self.start(s)
        s.busy = True
        s.play("ESCAPE", s.shot, lambda s: s.app.board.jobs.resume(ids[0]),
               s.when(lambda: s.app.overlay is None))
        self.assertTrue(s.shots[0].find(text.t("jobs.cancel.title")))
        self.assertEqual(s.app.board.entries[0].job.state, "done")

    def test_pause_in_the_box(self):
        s = self.screen()
        self.start(s)
        box = s.app.board.box
        self.assertTrue(box.paused)
        s.play("ENTER")                             # Resume
        s.until(lambda: not s.app.board.running())
        self.assertEqual(os.path.getsize(self.path("b", "big")), BIG)
        self.assertEqual(self.said(s), [])          # the job in front ends without a word

    def test_in_the_background_while_the_user_walks(self):
        s = self.screen()
        ids = self.start(s)
        s.play("RIGHT", "ENTER")
        self.assertIsNone(s.app.board.box)
        self.assertIn(text.t("jobs.status", count=1), s.play().row(s.size[1] - 1))
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        s.app.board.jobs.resume(ids[0])
        s.play(s.to("deep"), "ENTER")               # waits for the job too
        s.until(lambda: not s.app.board.running())
        s.play()
        self.assertEqual(s.left.location, self.loc("a", "sub", "deep"))
        self.assertIn("big", s.names(s.right))
        self.assertIn(text.t("jobs.done", title="Copy big"), self.said(s)[-1])
        self.assertNotIn("Jobs", s.frames[-1].row(s.size[1] - 1))

    def test_a_panel_on_its_way_is_left_alone(self):
        eng = self.counting()
        s = self.screen()
        s.busy = True
        ids = self.start(s)
        s.app.board.background()
        eng.gate.clear()
        s.patient = False
        s.play(s.to("sub"), "ENTER")
        s.patient = True
        move = s.left.move
        self.assertIsNotNone(move)
        s.app.board.submit("mkdir", [self.loc("a", "made")], folders=(self.loc("a"),), away=())
        s.app.board.jobs.resume(ids[1])
        s.patient = False
        s.until(lambda: self.there("a", "made") and len(s.app.board.running()) == 1)
        self.assertIs(s.left.move, move)
        eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual(s.left.location, self.loc("a", "sub"))

    def test_the_jobs_window(self):
        s = self.screen()
        ids = self.start(s)
        s.app.board.background()
        s.play("SHIFT_F12", s.shot, "ENTER")        # its box again
        self.assertTrue(s.shots[0].find(text.t("job.state.paused")))
        self.assertTrue(s.shots[0].find("Copy big"))
        self.assertIsNotNone(s.app.board.box)
        s.app.board.background()
        s.play("SHIFT_F12", "DELETE", s.shot, "ESCAPE")
        s.until(lambda: not s.app.board.running())
        self.assertEqual(s.app.board.entries[0].job.state, "cancelled")
        s.play("SHIFT_F12", "DELETE", s.shot, "ESCAPE")     # off the list
        self.assertEqual(s.app.board.entries, [])
        self.assertIsNone(s.app.board.jobs.get(ids[0]))
        self.assertTrue(s.shots[-1].find(text.t("pick.empty")))

    def test_pause_in_the_window(self):
        s = self.screen()
        self.start(s)
        s.app.board.background()
        s.play("SHIFT_F12", "p", s.shot, "ESCAPE")
        s.until(lambda: not s.app.board.running())
        self.assertEqual(os.path.getsize(self.path("b", "big")), BIG)

    def test_a_click_on_the_counter(self):
        s = self.screen()
        self.start(s)
        s.app.board.background()
        s.play(("MOUSE_DOWN", s.size[0] - 4, s.size[1] - 1, 0), s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("jobs.hint")[:20]))

    def test_a_job_in_the_background_opens_no_dialog(self):
        self.file(os.path.join("b", "big"), 1)
        s = self.screen()
        ids = self.start(s)
        s.app.board.background()
        s.app.board.jobs.resume(ids[0])
        s.until(lambda: s.app.board.entries[0].asks)
        s.play(s.shot, "DOWN")
        self.assertFalse(s.shots[0].find(text.t("ask.choice")))
        self.assertIn(text.t("jobs.status.asks", count=1), s.frames[-1].row(s.size[1] - 1))
        self.assertIn(text.t("jobs.asks", title="Copy big"), self.said(s)[-1])
        s.play("SHIFT_F12", "ENTER", s.shot, "LEFT", "ENTER", "ESCAPE")
        self.assertTrue(s.shots[1].find(text.t("ask.choice")))
        s.until(lambda: not s.app.board.running())
        self.assertEqual(os.path.getsize(self.path("b", "big")), BIG)

    # ---- the way out ------------------------------------------------------------
    def test_quit_asks(self):
        s = self.screen()
        ids = self.start(s)
        s.app.board.background()
        s.play("F10", s.shot, "ENTER", s.shot)              # Stay
        self.assertTrue(s.shots[0].find(text.t("jobs.leave", count=1)))
        self.assertTrue(s.shots[0].find("Copy big"))
        self.assertEqual(s.app.board.jobs.get(ids[0]).state, "paused")
        self.assertIsNone(s.app.board._leaving)

    def test_quit_waits(self):
        s = self.screen()
        ids = self.start(s)
        s.app.board.background()
        left = []
        s.app.leave = lambda: left.append(1)
        s.play(lambda s: s.app.board.may_leave(s.app), "LEFT", "LEFT", "ENTER")
        self.assertIsNotNone(s.app.board._leaving)
        self.assertEqual(left, [])
        self.assertTrue(s.play().find(text.t("jobs.leaving", count=1)))
        s.app.board.jobs.resume(ids[0])
        s.until(lambda: left)
        self.assertEqual(os.path.getsize(self.path("b", "big")), BIG)
        self.assertTrue(s.app.board.may_leave(s.app))

    def test_quit_waits_and_the_user_stays(self):
        s = self.screen()
        self.start(s)
        s.app.board.background()
        left = []
        s.app.leave = lambda: left.append(1)
        s.play(lambda s: s.app.board.may_leave(s.app), "LEFT", "LEFT", "ENTER")
        s.play("ESCAPE")
        self.assertIsNone(s.app.board._leaving)
        s.play("SHIFT_F12", "DELETE", "ESCAPE")
        s.until(lambda: not s.app.board.running())
        self.assertEqual(left, [])

    def test_quit_cancels(self):
        s = self.screen()
        self.start(s)
        s.app.board.background()
        left = []
        s.app.leave = lambda: left.append(1)
        s.play(lambda s: s.app.board.may_leave(s.app), "LEFT", "ENTER")
        s.until(lambda: left)
        self.assertEqual(os.listdir(self.path("b")), ["other.txt"])

    def test_quit_when_a_cancelled_job_does_not_end(self):
        s = self.screen()
        self.start(s)
        board = s.app.board
        board.background()
        board.entries[0].stopping = True            # as if it had not listened
        answers = []
        s.play(lambda s: answers.append(board.may_leave(s.app)), s.shot, "LEFT", "ENTER")
        self.assertTrue(s.shots[0].find(text.t("jobs.leave.stuck", count=1)))
        self.assertEqual(answers, [True])

    def test_the_end_of_connav_cancels_what_is_left(self):
        s = self.screen()
        ids = self.start(s)
        self.paused(s, ids[0])
        s.app.close()
        self.assertEqual(os.listdir(self.path("b")), ["other.txt"])
        self.assertEqual(state.load(jobs_feature.STATE)["folders"], [])


class Archives(FileCase):
    def pack(self, name, *members):
        with zipfile.ZipFile(self.path("a", name), "w") as z:
            for member in members:
                z.writestr(member, member.encode())

    def test_an_archive_is_a_folder(self):
        self.pack("z.zip", "m.txt", "in/n.txt")
        s = self.screen()
        s.play(s.to("z.zip"), "ENTER")
        root = core.loc_archive(self.loc("a", "z.zip"), "zip")
        self.assertEqual(s.left.location, root)
        self.assertEqual(s.app.archives, {root: True})
        # out of it, into it, and a folder in it
        s.play(s.to("m.txt"), "F5", "ENTER")
        self.assertEqual(self.read("b", "m.txt"), b"m.txt")
        s.play("F7", *list("new") + ["ENTER"])
        self.assertIn("new", s.names())
        self.assertEqual(s.cursor(), "new")
        s.play("TAB", s.to("other.txt"), "F5", "ENTER")
        with zipfile.ZipFile(self.path("a", "z.zip")) as z:
            self.assertEqual(z.read("other.txt"), b"x" * 5)
        self.assertIn("other.txt", s.names(s.left))
        s.play("TAB", s.to("other.txt"), "SHIFT_F6", *["BACKSPACE"] * 9 + ["o", "ENTER"])
        self.assertEqual(s.cursor(), "o")
        s.play("CTRL_PGUP")
        self.assertEqual((s.left.location, s.cursor()), (self.loc("a"), "z.zip"))

    def test_all_changes_of_one_action_are_one_job(self):
        self.pack("z.zip", "m.txt")
        s = self.screen(self.loc("a"), core.loc_archive(self.loc("a", "z.zip"), "zip"))
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "INSERT", "INSERT", "INSERT", "F5", "ENTER")
        self.assertEqual(len(sent), 1)
        with zipfile.ZipFile(self.path("a", "z.zip")) as z:
            self.assertEqual(sorted(z.namelist()), ["m.txt", "one.txt", "three.py", "two.txt"])

    def test_no_folder_is_made_in_an_archive_for_a_copy(self):
        self.pack("z.zip", "m.txt")
        s = self.screen(self.loc("a"), core.loc_archive(self.loc("a", "z.zip"), "zip"))
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "INSERT", "INSERT", "F5", "END", *list("no/") + ["ENTER"])
        self.assertEqual(sent, [])
        self.assertIn(text.t("error.not-found"), self.said(s)[-1])

    def test_a_tar_gives_and_does_not_take(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "INSERT", "SHIFT_F1", *["BACKSPACE"] * 3 + list("tar") +
               ["ENTER"])
        s.play("TAB", s.to("a.tar"), "ENTER")
        self.assertEqual(s.names(), ["..", "one.txt", "three.py"])
        sent = self.submitted(s)
        for key in ("F6", "F7", "F8", "SHIFT_DELETE", "SHIFT_F6", "SHIFT_F5", "CTRL_A"):
            s.app._toasts[:] = []
            s.play(s.to("one.txt"), key)
            self.assertIn(text.t("error.archive-fixed"), self.said(s)[-1], key)
        s.app._toasts[:] = []
        s.play("TAB", s.to("two.txt"), "F5", "ENTER")       # into it
        self.assertIn(text.t("error.archive-fixed"), self.said(s)[-1])
        self.assertEqual(sent, [])
        # a path from the root is one on the disk, not one in the archive
        drive = len(os.path.splitdrive(self.path("b"))[0])
        s.play("TAB", s.to("one.txt"), "F5", typed(self.path("b")[drive:]), "ENTER")
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)

    def test_a_zip_the_engine_does_not_change(self):
        self.pack("z.zip", "m.txt")
        info = ("zip", 1, 0, 5, 5, False, 2, [("a\x1bb", "unsafe-name"), ("c", "unsafe-name")])
        with mock.patch.object(engine.load(), "archive_info", lambda *a, **kw: info):
            s = self.screen()
            s.play(s.to("z.zip"), "ENTER")
            self.assertTrue(fileops.fixed(s.app, s.left.location))
            self.assertIn("a\\x1bb", self.said(s)[-1])
        s.play("F7")
        self.assertIn(text.t("error.archive-fixed"), self.said(s)[-1])
        # an archive in an archive
        inner = core.loc_archive(core.loc_join(s.left.location, "i.zip"), "zip")
        self.assertTrue(fileops.fixed(s.app, inner))
        self.assertFalse(fileops.fixed(s.app, self.loc("a")))

    def test_what_is_an_archive(self):
        self.pack("doc.odt", "m.txt")
        self.data(b"no", "a", "bad.zip")
        s = self.screen()
        s.play(s.to("doc.odt"), "ENTER")
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertIn("doc.odt", self.said(s)[-1])
        s.play("CTRL_PGDN")                                 # by its content
        self.assertEqual(s.names(), ["..", "m.txt"])
        s.play("CTRL_PGUP", s.to("sub"), "CTRL_PGDN")
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        s.play("CTRL_PGUP", s.to("bad.zip"), "ENTER")
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertIn(text.t("error.not-an-archive"), self.said(s)[-1])

    def test_pack_and_extract(self):
        self.data(b"deep", "a", "sub", "deep", "x")
        s = self.screen()
        s.play(s.to("sub"), "INSERT", "INSERT", "SHIFT_F1", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find("a.zip"))
        with zipfile.ZipFile(self.path("b", "a.zip")) as z:
            self.assertEqual(z.read("sub/deep/x"), b"deep")
            self.assertEqual(z.read("one.txt"), b"x" * 30)
        self.assertEqual(s.cursor(s.right), "a.zip")
        self.assertEqual(s.marked(s.left), [])
        self.folder("out")
        s.play("TAB", "SHIFT_F2", s.shot, typed(self.path("out")), "ENTER")
        self.assertTrue(s.shots[1].find("zip, 2 files"))
        self.assertEqual(self.read("out", "sub", "deep", "x"), b"deep")
        self.assertEqual(self.read("out", "one.txt"), b"x" * 30)

    def test_the_formats(self):
        """The ending and the format always say the same."""
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "SHIFT_F1", typed("p"), "TAB", *[" "] * 2 + ["ENTER"])
        s.play(s.to("one.txt"), "SHIFT_F1", typed("q"), "ENTER")
        s.play(s.to("one.txt"), "SHIFT_F1", typed("r.tgz"), "TAB", "TAB", "BACKSPACE", "9", "ENTER")
        s.play(s.to("one.txt"), "SHIFT_F1", typed("doc.txt"), s.shot, "ENTER")
        self.assertEqual(s.cursor(), "doc.txt.zip")
        s.play(s.to("one.txt"), "SHIFT_F1", typed("sub/"), s.shot, "ENTER")
        self.assertEqual([(core.loc_name(x[2]), x[3]["format"], x[3]["level"]) for x in sent],
                         [("p.tar", "tar", 6), ("q.zip", "zip", 6), ("r.tgz", "tar.gz", 9),
                          ("doc.txt.zip", "zip", 6), ("one.zip", "zip", 6)])
        self.assertEqual(sent[-1][2], self.loc("a", "sub", "one.zip"))
        self.assertTrue(all(self.there("a", n) for n in ("p.tar", "q.zip", "r.tgz", "doc.txt.zip")))
        for shot, name in zip(s.shots, ("doc.txt.zip", "one.zip")):
            self.assertTrue(shot.find(text.t("pack.final", name='"%s"' % name)), name)

    def test_another_format_swaps_the_ending(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "SHIFT_F1", "TAB", " ", s.shot, "ENTER")
        self.assertTrue(s.shots[0].find(text.t("pack.final", name='"one.tar.gz"')))
        self.assertEqual((core.loc_name(sent[0][2]), sent[0][3]["format"]),
                         ("one.tar.gz", "tar.gz"))
        self.assertEqual(self.read("b", "one.tar.gz")[:2], b"\x1f\x8b")
        self.assertFalse(self.there("b", "one.zip"))
        # and back
        s.play(s.to("one.txt"), "SHIFT_F1", "TAB", " ", "LEFT", "ENTER")
        self.assertEqual(self.read("b", "one.zip")[:2], b"PK")

    def test_an_archive_the_engine_does_not_make(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "SHIFT_F1", typed("f.tar.xz"), "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("pack.not_made", end=".tar.xz")))
        with mock.patch.object(archive.Endings, "change", lambda *a: {}):
            s.play(s.to("one.txt"), "SHIFT_F1", typed("f.tgz"), "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[1].find(text.t("pack.disagree", end=".tgz", format="zip")))
        self.assertEqual(sent, [])

    def test_an_earlier_destination_is_the_folder_of_the_archive(self):
        state.save("targets", {"version": 1, "folders": [self.loc("a", "sub")]})
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "SHIFT_F1", *["BACKTAB"] * 2 + ["ENTER", "ENTER", "ENTER"])
        self.assertEqual([x[2] for x in sent], [self.loc("a", "sub", "one.zip")])

    def test_the_hint_about_the_disk(self):
        self.pack("z.zip", "m.txt")
        s = self.screen()
        s.play(s.to("one.txt"), "F5", s.shot, "ESCAPE", s.to("z.zip"), "ENTER", s.to("m.txt"),
               "F5", s.shot, "ESCAPE")
        self.assertEqual([bool(x.find(text.t("dest.disk")[:40])) for x in s.shots], [False, True])

    def test_an_archive_opens_only_where_it_was_asked_for(self):
        self.pack("z.zip", "m.txt")
        s = self.screen()
        calls, real = [], s.app.work

        def work(fn, *a, **kw):
            if getattr(fn, "func", None) is not core.archive_probe:
                return real(fn, *a, **kw)       # the look at the way
            calls.append((fn.keywords, a, kw))
        with mock.patch.object(s.app, "work", work):
            s.play(s.to("z.zip"), "ENTER")
        (more, (_engine, at, seconds), kw), = calls
        self.assertEqual((more, at, seconds), ({"away": ()}, self.loc("a", "z.zip"), archive.TIMEOUT))
        s.play(s.to("sub"), "ENTER")
        kw["done"]("zip")                           # the answer comes too late
        s.play()
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        # and while the panel is on its way
        s.play("CTRL_PGUP")
        with mock.patch.object(s.left, "move", object()), \
                mock.patch.object(s.left, "go") as go:
            kw["done"]("zip")
        go.assert_not_called()
        s.shots[:] = []
        s.play("SHIFT_F1", "TAB", "TAB", "BACKSPACE", "x", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("pack.level.wrong")))

    def test_extract_what_is_none(self):
        s = self.screen()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "SHIFT_F2")
        self.assertEqual(sent, [])
        self.assertIn(text.t("error.not-an-archive"), self.said(s)[-1])


class Destinations(FileCase):
    """What was not typed and not picked is not looked up. No test names a
    server: a folder of the tree plays the network drive."""

    def below(self, eng, at):
        return [x for x in eng.listed + [x for x, _f in eng.looked]
                if x == at or x.startswith(at + os.sep)]

    def held(self):
        """A screen whose right panel only names ``b``, which is on a
        server."""
        eng = self.counting(self.loc("b"))
        state.save("panels", {"version": 1, "panes": [
            {"tabs": [{"location": self.loc("a")}]}, {"tabs": [{"location": self.loc("b")}]}]})
        s = self.again()
        self.assertTrue(s.right.held)
        return eng, s

    def test_the_folder_of_a_held_panel(self):
        eng, s = self.held()
        sent = self.submitted(s)
        s.play(s.to("one.txt"), "F5", "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("pane.ask.server", path="")[-20:]))
        self.assertEqual((sent, self.below(eng, self.loc("b"))), ([], []))
        s.play(s.to("one.txt"), "F5", "ENTER", "LEFT", "ENTER")
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)
        # the other panel is not opened by that
        self.assertTrue(s.right.held)

    def test_a_destination_that_was_typed(self):
        eng, s = self.held()
        s.play(s.to("one.txt"), "F5", typed(self.path("b") + os.sep), "ENTER")
        self.assertEqual(self.read("b", "one.txt"), b"x" * 30)

    def test_nothing_is_made_in_a_panel_that_is_not_open(self):
        eng, s = self.held()
        sent = self.submitted(s)
        for key in ("F7", "F5", "F6", "F8", "SHIFT_F6", "CTRL_A", "SHIFT_F1", "SHIFT_F2"):
            s.app._toasts[:] = []
            s.play(lambda s: s.app.panels.switch_panel(s.app), key,
                   lambda s: s.app.panels.switch_panel(s.app))
            self.assertEqual(len(self.said(s)), 1, key)
        self.assertEqual((sent, self.below(eng, self.loc("b"))), ([], []))

    def test_a_destination_out_of_the_history(self):
        """Its text was picked; a link in it that leads away was not."""
        state.save("targets", {"version": 1, "folders": [self.loc("b"), self.loc("a", "sub")]})
        eng = self.counting()
        eng.away.add(self.loc("b"))
        s = self.screen(self.loc("a"), self.loc("a"))
        sent = self.submitted(s)
        pick = ["TAB"] * 5 + ["ENTER", s.shot, "ENTER"]
        s.play(s.to("one.txt"), "F5", *pick + ["ENTER", s.shot, "ESCAPE"])
        self.assertTrue(s.shots[0].find(text.t("dest.history.title")))
        self.assertTrue(s.shots[1].find("This is the text of the link"))
        self.assertEqual(sent, [])
        self.assertEqual(self.below(eng, self.loc("b", "x")), [])
        pick[-1:] = ["DOWN", "ENTER"]
        s.play(s.to("one.txt"), "F5", *pick + ["ENTER"])
        self.assertEqual(self.read("a", "sub", "one.txt"), b"x" * 30)
        self.assertEqual(state.load("targets")["folders"][0], self.loc("a", "sub"))

    def test_completion(self):
        self.folder(os.path.join("a", "sub", "also"))
        self.file(os.path.join("a", "sub", "alfile"))
        eng = self.counting(self.loc("b"))
        s = self.screen(self.loc("a"), self.loc("a"))
        find = fileops.completer(s.app, self.loc("a"))
        self.assertEqual(find("su"), ["sub"])
        self.assertEqual(find(os.path.join("sub", "al")), [os.path.join("sub", "also")])
        self.assertEqual(find(self.path("a", "sub") + os.sep),
                         [self.path("a", "sub", "also"), self.path("a", "sub", "deep")])
        self.assertEqual(find(os.path.join("none", "x")), [])
        self.folder(os.path.join("b", "secret"))
        eng.listed[:], eng.looked[:] = [], []
        self.assertEqual(find(self.path("b") + os.sep), [])
        self.assertEqual(self.below(eng, self.loc("b")), [])
        s.play(s.to("one.txt"), "F5", typed(os.path.join("sub", "al")), until_ghost, "TAB",
               "ENTER")
        self.assertEqual(self.read("a", "sub", "also", "one.txt"), b"x" * 30)


class LeftBehind(FileCase):
    OLD = 86400 * 365 * 40 * 10 ** 9

    def setUp(self):
        super().setUp()
        self.file(os.path.join("b", "x.connav-part"), 7, self.OLD)
        self.file(os.path.join("b", "y~0123456789abcdef.connav-old"), 8, self.OLD)

    def test_the_folder_of_a_job_is_written_down_and_taken_out(self):
        s = self.screen()
        self.big("a", "big")
        ids = self.slow(s)
        s.busy = True
        s.app.board.submit("copy", [self.loc("a", "big")], self.loc("b"), folders=(), away=())
        s.until(lambda: state.load(jobs_feature.STATE) is not None)
        data = state.load(jobs_feature.STATE)
        since, _size = data.pop("noted")[self.loc("b")]
        self.assertEqual(data, {"version": 1, "folders": [self.loc("b")]})
        self.assertLess(abs(time.time() - since / 1e9), 600)
        # how much it copies is noted when the engine has counted
        self.paused(s, ids[0])
        s.until(lambda: state.load(jobs_feature.STATE)["noted"][self.loc("b")] == [since, BIG])
        s.app.board.jobs.cancel(ids[0])
        s.until(lambda: not state.load(jobs_feature.STATE)["folders"])
        self.assertEqual(state.load(jobs_feature.STATE)["noted"], {})

    def test_the_folder_of_another_connav_stays(self):
        """It may be needed after this job has ended."""
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("b")],
                                        "noted": {self.loc("b"): [self.OLD, 9]}})
        s = self.screen()
        left = next(h.__self__ for h in s.app.board.started_hooks)
        entry = mock.Mock(id=77, kept=self.loc("b"), since=self.OLD + 5)
        entry.job.kind, entry.job.bytes_total = "copy", 4
        left.started(entry)
        s.play()
        self.assertEqual(state.load(jobs_feature.STATE)["noted"], {self.loc("b"): [self.OLD, 9]})
        left.ended(entry)
        s.play()
        self.assertEqual(state.load(jobs_feature.STATE)["folders"], [self.loc("b")])

    def test_the_folder_for_a_file_in_an_archive(self):
        s = self.screen()
        left = next(h.__self__ for h in s.app.board.started_hooks)
        self.assertEqual(left._place(core.loc_archive(self.loc("b", "z.zip"), "zip") + "in"),
                         self.loc("b"))
        self.assertEqual(left._place(self.loc("b")), self.loc("b"))

    def offered(self, *events, noted=(OLD, 100)):
        """A start after a crash, and the command; ``events`` go to the
        dialog."""
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("b")],
                                        "noted": {self.loc("b"): list(noted)}})
        s = Screen(self.SIZE, self.loc("a"), self.loc("a"))
        self.addCleanup(s.app.close)
        # a delete goes to the trash; a test puts nothing there
        real = s.app.board.jobs.submit
        s.trash = []

        def submit(kind, sources, destination=None, **kw):
            if kind == "delete":
                s.trash.append(kw.get("trash"))
                kw["trash"] = False
            return real(kind, sources, destination, **kw)
        s.app.board.jobs.submit = submit
        s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.pane), wait_dialog, *events)
        return s

    def test_nothing_opens_at_the_start(self):
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("b")]})
        s = Screen(self.SIZE, self.loc("a"), self.loc("a"))
        self.addCleanup(s.app.close)
        with mock.patch.object(s.app, "modal") as modal:
            s.until(lambda: self.said(s))
            s.play()
        modal.assert_not_called()
        self.assertIn(text.t("start.leftover.count", count=2), self.said(s))
        self.assertEqual(len(os.listdir(self.path("b"))), 3)

    def test_no_letter_removes_anything(self):
        for word in ("stay", "happy", "ay", "ya"):
            s = self.offered(*list(word) + [Screen.shot, "DELETE"] + list(word) + ["ESCAPE", "F8"] + list(word))
            self.assertEqual((s.trash, len(os.listdir(self.path("b")))), ([], 3), word)
            self.assertTrue(s.shots[0].find(text.t("leftover.title")))      # still the list
            self.assertFalse(s.shots[0].find(text.t("leftover.trash")))

    def test_what_does_not_fit_may_be_the_users_own(self):
        """Written before the job was started, or larger than all it copied."""
        for noted in ((self.OLD + 3600 * 10 ** 9, 100), (self.OLD, 6)):
            with self.subTest(noted=noted):
                s = self.offered(Screen.shot, "F8", "DELETE", Screen.shot, "ESCAPE", noted=noted)
                self.assertTrue(s.shots[0].find("? part"))
                self.assertTrue(s.shots[0].find(text.t("leftover.own").strip()))
                self.assertIn(text.t("leftover.none_sure"), self.said(s))
                self.assertTrue(s.shots[1].find(text.t("leftover.own").strip()))
        # what stepped aside is older than the job, and this one is not
        s = self.offered(Screen.shot, "ESCAPE", noted=(self.OLD - 3600 * 10 ** 9, 100))
        self.assertTrue(s.shots[0].find("? old"))
        self.assertFalse(s.shots[0].find("? part"))
        # nothing that surely is left over: nothing to ask about
        os.remove(self.path("b", "y~0123456789abcdef.connav-old"))
        s = self.offered("F8", Screen.shot, "ESCAPE", noted=(self.OLD, 6))
        self.assertFalse(s.shots[0].find("(1)"))
        self.assertIn(text.t("leftover.none_sure"), self.said(s))

    def test_a_long_list_in_the_question_scrolls(self):
        for n in range(40):
            self.file(os.path.join("b", "f%02d.connav-part" % n), 7, self.OLD)
        s = self.offered("F8", Screen.shot, "END", Screen.shot, "ENTER")
        self.assertTrue(s.shots[0].find("f00.connav-part"))
        self.assertFalse(s.shots[0].find("x.connav-part"))
        self.assertTrue(s.shots[1].find("x.connav-part"))
        self.assertTrue(s.shots[1].find(text.t("leftover.trash")))
        self.assertEqual(s.trash, [])

    def test_nothing_goes_without_a_yes(self):
        s = self.offered(Screen.shot, "DELETE", Screen.shot, "ESCAPE", "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("leftover.title")))
        self.assertTrue(s.shots[0].find("7 B 20"))
        self.assertTrue(s.shots[0].find("x.connav-part"))
        self.assertTrue(s.shots[0].find("old"))
        self.assertTrue(s.shots[1].find(text.t("leftover.form.part")))
        self.assertEqual(len(os.listdir(self.path("b"))), 3)
        self.assertEqual(s.app.board.entries, [])

    def test_one(self):
        s = self.offered("DELETE", "LEFT", "ENTER", Screen.shot, "ESCAPE")
        self.assertFalse(s.shots[0].find("x.connav-part"))
        self.assertEqual(sorted(os.listdir(self.path("b"))),
                         ["other.txt", "y~0123456789abcdef.connav-old"])

    def test_all(self):
        """All but what stepped aside: that can be the only copy of a file."""
        s = self.offered("F8", Screen.shot, "LEFT", "ENTER", Screen.shot, "DELETE", Screen.shot,
                         "ESCAPE", "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("leftover.ask.all", count=1)))
        self.assertTrue(s.shots[0].find("x.connav-part"))
        self.assertTrue(s.shots[1].find("y~0123456789abcdef.connav-old"))
        self.assertTrue(s.shots[2].find("It can be the only"), s.shots[2].text())
        self.assertEqual(sorted(os.listdir(self.path("b"))),
                         ["other.txt", "y~0123456789abcdef.connav-old"])
        self.assertEqual(len(s.app.board.entries), 1)
        self.assertEqual(s.trash, [True])

    def test_enter_goes_there(self):
        s = self.offered("ENTER")
        self.assertEqual((s.left.location, s.cursor()), (self.loc("b"), "x.connav-part"))

    def test_a_new_one_is_not_offered_at_the_start(self):
        """It may be in work, by another ConNAV."""
        for name in os.listdir(self.path("b")):
            os.utime(self.path("b", name))
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("b")]})
        s = self.again(self.loc("a"), self.loc("b"))
        self.assertEqual(self.said(s), [])
        self.assertEqual(state.load(jobs_feature.STATE)["folders"], [self.loc("b")])
        s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.pane), wait_dialog,
               s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find("?*part"))

    def test_a_folder_with_nothing_left_is_forgotten(self):
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("a"), 5, ""]})
        s = self.again(self.loc("a"), self.loc("a"))
        s.until(lambda: not state.load(jobs_feature.STATE)["folders"])

    def test_a_folder_on_a_server_is_not_searched(self):
        eng = self.counting(self.loc("b"))
        self.not_searched(eng)
        self.assertEqual([x for x, _f in eng.looked if x.startswith(self.loc("b"))], [])

    def test_a_folder_that_cannot_be_looked_at_is_not_searched(self):
        """Nobody knows what the way there goes through."""
        eng = self.counting()
        eng.denied.add(self.loc("b"))
        self.not_searched(eng)

    def not_searched(self, eng):
        """``b`` cannot be searched: the engine is not asked to."""
        state.save(jobs_feature.STATE, {"version": 1, "folders": [self.loc("a"), self.loc("b")]})
        searched, real = [], jobs.Jobs.leftover_search

        def search(known, folders, *args, **kw):
            searched.extend(folders)
            return real(known, folders, *args, **kw)
        # the results of a job are read from the engine itself, not from its double
        with mock.patch.object(jobs.Jobs, "leftover_search", search), \
                mock.patch.object(jobs_feature, "Jobs", lambda _eng: jobs.Jobs(eng._engine)):
            s = self.again(self.loc("a"), self.loc("a"))
        self.assertEqual(set(searched), {self.loc("a")})
        self.assertEqual([x for x in eng.reached if x.startswith(self.loc("b"))], [])
        # the other one has nothing left behind and is forgotten, this one stays
        s.until(lambda: state.load(jobs_feature.STATE)["folders"] == [self.loc("b")])

    def test_the_files_of_a_job_that_works_are_no_leftovers(self):
        s = self.screen()
        self.big("a", "big")
        ids = self.slow(s)
        s.busy = True
        s.app.board.submit("copy", [self.loc("a", "big")], self.loc("b"), folders=(), away=())
        self.paused(s, ids[0])
        s.app.board.background()
        s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.pane), s.shot, "ESCAPE")
        self.assertFalse(s.shots[0].find(text.t("leftover.title")))


class Texts(unittest.TestCase):
    def test_every_code_of_a_log_has_a_sentence(self):
        for code in ("no-mark", "network-link", "changed", "attrs", "file-link", "twin"):
            self.assertTrue(text.has("error." + code), code)

    def test_a_long_path_keeps_its_end(self):
        q = jobs.Question(1, "error", "not-found", "D:\\" + "x" * 900 + "\\end", None,
                          None, None, None, None)
        lines = wrapped(jobs_view._sentence(q))
        self.assertLess(len(lines), 5)
        self.assertTrue("".join(lines).endswith('end"'))

    def test_a_name_in_a_question(self):
        self.assertEqual(quoted("   "), '"   "')
        self.assertEqual(quoted("a\x1bb"), '"%s"' % text.shown("a\x1bb"))
        self.assertEqual(quoted("abcdefgh.txt", 7), '"abc\u2026txt"')
        self.assertEqual(cut_middle("\u4e2d" * 6, 7), "\u4e2d\u2026\u4e2d")
        for width in range(1, 14):
            said = cut_middle("abcdefgh.txt", width)
            self.assertLessEqual(len(said), width)
            self.assertEqual(said == "abcdefgh.txt", width >= 12)

    def test_lines_break_at_a_blank_or_anywhere(self):
        self.assertEqual(wrapped("aaaa bbbb cc", 10), ["aaaa bbbb", "cc"])
        self.assertEqual(wrapped("a" * 12 + "\nb", 5), ["aaaaa", "aaaaa", "aa", "b"])
        self.assertEqual(wrapped("\u4e2d" * 3, 5), ["\u4e2d" * 2, "\u4e2d"])
        self.assertEqual(wrapped(""), [""])

    def test_a_time_that_is_none(self):
        self.assertEqual(jobs_view.entry_time(None), "?")
        self.assertEqual(jobs_view.entry_time(10 ** 40), "?")

    def test_two_spellings(self):
        self.assertEqual(places.folded("a/B/") == places.folded("a\\b"), WINDOWS)


# ---- steps of ``Screen.play`` -----------------------------------------------------

def typed(said):
    """The text of the destination field is ``said``."""
    def step(s):
        s._batches[:0] = [["END"], ["SHIFT_HOME"], [("PASTE", said)]]
    return step


def until_ghost(s):
    """Wait for the completion behind the caret."""
    def there():
        form = getattr(s.app.overlay, "__self__", None)
        return form is None or form.fields[1]["input"].ghost
    s._batches.insert(0, [s.when(there)])


def wait_dialog(s):
    s._batches.insert(0, [s.when(lambda: s.app.overlay is not None)])


def _large(case):
    """``case`` again on a large screen."""
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__doc__": case.__doc__})


for _case in (Copying, Moving, Menus, Making, Deleting, Questions, Logs, Working, Archives, Destinations,
              LeftBehind):
    globals()[_case.__name__ + "Large"] = _large(_case)
del _case


if __name__ == "__main__":
    unittest.main()
