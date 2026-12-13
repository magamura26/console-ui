"""F7.5 in the client against a fake job host (runs on Windows too): the
checksum dialog and job (rows as a list of results, the digest on the status
line, an optional checksum file, asked about before it is replaced), and the
verify job with ok / mismatch / missing / error in front of the names."""
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, ROOT, settle, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump, form_answers
from tests.fake_server import compose, row_text

from conmux import client_check as K  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import proto as P  # noqa: E402


class Checksums(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active
        self.fake.stat_exists = set()

        orig = self.fake.answer

        def answer(name, d):
            if name == "FS_STAT" and d[1] == P.ST_LSTAT:
                path = d[2]
                if path in self.fake.stat_exists:
                    self.fake.fs.send(P.FS_RESULT, P.encode_fs_result(d[0], True, {"type": "file"}))
                else:
                    self.fake.fs.send(P.FS_RESULT, P.encode_fs_result(
                        d[0], False, {"error": "not-found", "message": "No such file"}))
                return
            orig(name, d)
        self.fake.answer = answer

    def start(self, answers, names=("file0001.txt", "file0002.txt"), confirm=True):
        self.lst.mark_names(list(names), True, self.app)
        run, seen = form_answers(answers)
        with mock.patch.object(CJ, "run_form", run), \
                mock.patch.object(self.app, "confirm", lambda *a, **k: confirm):
            self.app.fm.cmd("checksums")
            pump(self.app, self.fake)
        return seen

    def test_job_options_and_the_results_list(self):
        seen = self.start({"algo": "md5"})
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual((body["op"], body["sources"], body["options"]),
                         ("checksum", ["/data/file0001.txt", "/data/file0002.txt"],
                          {"algo": "md5", "relative": True}))
        self.assertNotIn("target", body)
        self.assertIn("2 items", seen[0][2][0])
        self.fake.found("job-1", [["/data/file0001.txt", "d41d8cd98f00b204e9800998ecf8427e", 10],
                                  ["/data/file0002.txt", "0cc175b9c0f1b6a831c399e269772661", 20]])
        pump(self.app, self.fake)
        lst = self.ctl.panels.active
        src = lst.source
        self.assertTrue(src.is_results)
        self.assertEqual([src.row(i)[0] for i in range(src.count())],
                         ["file0001.txt", "file0002.txt"])
        self.assertEqual(src.row(1)[1], 20)
        self.assertEqual(src.snippet("file0001.txt"), "md5  d41d8cd98f00b204e9800998ecf8427e")
        self.assertEqual(lst.title, "Checksums: md5")

    def test_writing_a_checksum_file_next_to_them(self):
        self.start({"write": True, "name": "SUMS.txt"})
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual(body["target"], "/data/SUMS.txt")
        self.assertEqual(body["options"]["algo"], "sha256")

    def test_one_file_gets_its_own_checksum_file_name(self):
        seen = self.start({"write": True}, names=("file0003.txt",))
        names = {f["id"]: f.get("value") for f in seen[0][1]}
        self.assertEqual(names["name"], "file0003.txt.sha256")
        self.assertEqual(self.fake.reqs(P.JR_START)[0]["target"], "/data/file0003.txt.sha256")

    def test_an_existing_checksum_file_is_asked_about(self):
        self.fake.stat_exists.add(b"/data/SUMS.txt")
        self.start({"write": True, "name": "SUMS.txt"}, confirm=False)
        self.assertEqual(self.fake.reqs(P.JR_START), [])
        self.start({"write": True, "name": "SUMS.txt"}, confirm=True)
        self.assertEqual(len(self.fake.reqs(P.JR_START)), 1)

    def test_a_file_name_is_needed_when_writing(self):
        errors = []

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None):
            base = {f["id"]: f.get("value") for f in fields}
            errors.append(validate(dict(base, write=True, name=" ")))
            errors.append(validate(dict(base, write=True, name="a/")))
            errors.append(validate(dict(base, write=False, name="")))
            return None
        self.lst.mark_names(["file0001.txt"], True, self.app)
        with mock.patch.object(CJ, "run_form", run):
            self.app.fm.cmd("checksums")
        self.assertTrue(errors[0] and errors[1])
        self.assertIsNone(errors[2])

    def test_read_only_and_nothing_selected(self):
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            self.app.fm.cmd("checksums")                 # the cursor is on ".."
        self.assertEqual(seen, [])
        self.assertIn("nothing selected", toasts(self.app))
        app, fake = jobs_client(self, readonly=True)
        with mock.patch.object(CJ, "run_form", run):
            app.fm.cmd("checksums")
        self.assertEqual(fake.job_reqs, [])


class Verify(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active
        self.lst.set_cursor_name("file0001.txt")
        settle(self.app, self.fake)

    def test_rows_show_their_status_before_the_name(self):
        self.app.fm.cmd("verify")
        pump(self.app, self.fake)
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual((body["op"], body["sources"]), ("verify", ["/data/file0001.txt"]))
        self.fake.found("job-1", [["/data/a.txt", "ok", ""], ["/data/b.txt", "mismatch", "ab12"],
                                  ["/data/sub/c.txt", "missing", "no such file"],
                                  ["/data/d", "error", "not a regular file"]], state="done")
        pump(self.app, self.fake)
        lst = self.ctl.panels.active
        src = lst.source
        shown = [lst.shown_name(src.row(i)[0]) for i in range(src.count())]
        self.assertEqual(sorted(shown), sorted(["[ ok ] a.txt", "[MISMATCH] b.txt",
                                                "[missing] sub/c.txt", "[error] d"]))
        self.assertEqual(src.snippet("b.txt"), "mismatch: ab12")
        scr = compose(self.app)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("[MISMATCH", text)

    def test_the_cursor_must_be_on_a_file(self):
        self.lst.set_cursor_name("sub")
        settle(self.app, self.fake)
        self.app.fm.cmd("verify")
        pump(self.app, self.fake)
        self.assertEqual(self.fake.reqs(P.JR_START), [])
        self.assertIn("put the cursor on a checksum file", toasts(self.app))


if __name__ == "__main__":
    unittest.main()
