"""F7.2 in the client against a fake job host (runs on Windows too): the
compare dialog and job, the differences selected in each panel the way
Far does, recursive differences selecting the folder, the old selections
replaced."""
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, ROOT, settle, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump, form_answers

from conmux import client_compare as K  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402


class Select(unittest.TestCase):
    def test_what_goes_to_which_panel(self):
        rows = [["a", "only-left", 1, None], ["b", "only-right", None, 1],
                ["c", "newer-left", 1, 1], ["d", "newer-right", 1, 1], ["e", "size", 1, 2],
                ["f", "content", 1, 1], ["g", "type", 1, 1], ["sub/x", "only-left", 1, None],
                ["sub/y", "size", 1, 2]]
        self.assertEqual(K.select_for(rows, 0), ["a", "c", "e", "f", "g", "sub"])
        self.assertEqual(K.select_for(rows, 1), ["b", "d", "e", "f", "g", "sub"])
        self.assertEqual(K.select_for([], 0), [])


class Flow(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)

    def start(self, answers=None):
        run, seen = form_answers(answers or {})
        with mock.patch.object(CJ, "run_form", run):
            self.app.fm.cmd("compare")
            pump(self.app, self.fake)
        return seen

    def test_options_and_the_selections(self):
        left, right = self.ctl.panels.left, self.ctl.panels.right
        left.mark_names(["old-selection"], True, self.app)
        seen = self.start({"content": True, "recursive": True, "time": False})
        self.assertEqual(seen[0][0], "Compare folders")
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual(body["op"], "compare")
        self.assertEqual(body["sources"], ["/data", "/data/sub"])
        self.assertEqual(body["options"], {"by": ["size"], "content": True, "recursive": True,
                                           "max_results": K.MAX_ROWS})
        self.fake.found("job-1", [["file0001.txt", "only-left", 5, None],
                                  ["inner.txt", "only-right", None, 5],
                                  ["file0002.txt", "size", 5, 9],
                                  ["sub/deeper.txt", "content", 1, 1]], state="done")
        pump(self.app, self.fake)
        self.assertEqual(sorted(left.selection_state()[1]), ["file0001.txt", "file0002.txt", "sub"])
        self.assertEqual(sorted(right.selection_state()[1]), ["file0002.txt", "inner.txt", "sub"])
        self.assertTrue(any(t.startswith("Compare: 4 different (3 selected left, 3 right)")
                            for t in toasts(self.app)))
        self.assertIn("job-1", self.fake.released)

    def test_identical_folders_clear_the_selections(self):
        left = self.ctl.panels.left
        left.mark_names(["x"], True, self.app)
        self.start()
        self.fake.found("job-1", [], state="done")
        pump(self.app, self.fake)
        self.assertEqual(left.selection_state()[1], {})

    def test_a_cancelled_compare_leaves_the_selection(self):
        left = self.ctl.panels.left
        left.mark_names(["x"], True, self.app)
        self.start()
        self.fake.found("job-1", [["a", "only-left", 1, None]], state="cancelled")
        pump(self.app, self.fake)
        self.assertEqual(list(left.selection_state()[1]), ["x"])

    def test_needs_two_different_folders(self):
        app, fake = jobs_client(self)
        app.fm.ctls[2].panels.right_on = False
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            app.fm.cmd("compare")
        self.assertEqual((seen, fake.job_reqs), ([], []))
        model = M.new_model("/data")                        # both panels on the same folder
        from tests.test_client_fm import fm_client
        app2, fake2 = fm_client(self, caps=P.CAP_FS | P.CAP_JOBS, fake_cls=FakeJobHost, model=model)
        with mock.patch.object(CJ, "run_form", run):
            app2.fm.cmd("compare")
        self.assertEqual(seen, [])
        self.assertTrue(any("same folder" in t for t in toasts(app2)))

    def test_read_only_and_keys(self):
        app, fake = jobs_client(self, readonly=True)
        app.fm.cmd("compare")
        self.assertEqual(fake.job_reqs, [])
        reg = self.app.fm.registry
        self.assertIsNotNone(reg.get("fm-compare"))
        self.assertEqual(reg.get("fm-compare").menu, "Commands")


if __name__ == "__main__":
    unittest.main()
