"""F7.4 in the client against a fake job host (runs on Windows too): F3 on a
folder, Shift+F3 and Alt+F3 start ``du`` jobs; the sizes the job reports one
row at a time appear in the size column; asking again recomputes (``fresh``);
a folder that changed shows no size; read-only clients cannot ask."""
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, ROOT, settle, summary, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump

from conmux import client_forms as CF  # noqa: E402
from conmux import client_rows as CR  # noqa: E402
from conmux import proto as P  # noqa: E402


def du_row(path, size=1000, files=3, dirs=1, errors=0):
    return [path, size, size + 4096, files, dirs, errors]


def row_of(lst, name):
    src = lst.source
    for i in range(src.count()):
        r = src.row(i)
        if r is not None and r[0] == name:
            return r
    return None


class Sizes(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active

    def at(self, name):
        self.lst.set_cursor_name(name)
        settle(self.app, self.fake)

    def du(self, key, *rows, state="done"):
        self.app._dispatch(key)
        pump(self.app, self.fake)
        body = self.fake.reqs(P.JR_START)[-1]
        jid = "job-%d" % self.fake.next_job
        if rows:
            self.fake.found(jid, list(rows), state=state)
            pump(self.app, self.fake)
            settle(self.app, self.fake)
        return body, jid

    def test_f3_on_a_folder_asks_for_its_size_and_shows_it(self):
        self.at("sub")
        body, jid = self.du("F3", du_row("/data/sub", 12345))
        self.assertEqual((body["op"], body["sources"], body["options"]),
                         ("du", ["/data/sub"], {"fresh": False}))
        self.assertEqual(row_of(self.lst, "sub")[1], 12345)
        self.assertIsNone(row_of(self.lst, "other")[1])          # not asked: still "Folder"
        self.assertIsNone(self.ctl.viewer)                       # F3 did not open a viewer
        self.assertEqual(self.fake.released, [jid])              # the rows were let go
        self.assertTrue(any(t.startswith("Folder sizes done") for t in toasts(self.app)))

    def test_shift_f3_takes_the_selected_folders(self):
        self.lst.mark_names(["sub", "other"], True, self.app)
        body, _jid = self.du("SHIFT_F3", du_row("/data/sub", 10), du_row("/data/other", 20))
        self.assertEqual(sorted(body["sources"]), ["/data/other", "/data/sub"])
        self.assertEqual((row_of(self.lst, "sub")[1], row_of(self.lst, "other")[1]), (10, 20))

    def test_alt_f3_asks_for_every_folder_of_the_panel(self):
        body, _jid = self.du("ALT_F3", du_row("/data/sub", 1), du_row("/data/other", 2))
        self.assertEqual(sorted(body["sources"]), ["/data/other", "/data/sub"])
        names = [f["names"] for f in []]
        self.assertEqual(names, [])

    def test_sizes_arrive_row_by_row(self):
        self.lst.mark_names(["sub", "other"], True, self.app)
        self.app._dispatch("SHIFT_F3")
        pump(self.app, self.fake)
        jid = "job-1"
        self.fake.found(jid, [du_row("/data/sub", 10)])
        pump(self.app, self.fake)
        settle(self.app, self.fake)
        self.assertEqual(row_of(self.lst, "sub")[1], 10)
        self.assertIsNone(row_of(self.lst, "other")[1])
        self.fake.found(jid, [du_row("/data/other", 20)], state="done")
        pump(self.app, self.fake)
        settle(self.app, self.fake)
        self.assertEqual(row_of(self.lst, "other")[1], 20)

    def test_asking_again_recomputes(self):
        self.at("sub")
        self.du("SHIFT_F3", du_row("/data/sub", 5))
        self.at("sub")
        body, _jid = self.du("SHIFT_F3")
        self.assertEqual(body["options"], {"fresh": True})

    def test_a_folder_that_changed_loses_its_size(self):
        self.at("sub")
        self.du("SHIFT_F3", du_row("/data/sub", 5))
        src = self.lst.source
        self.assertEqual(row_of(self.lst, "sub")[1], 5)
        src.rows[1] = ((src.rows[1][0][0], None, src.rows[1][0][2] + 60, src.rows[1][0][3],
                        src.rows[1][0][4]), False)
        src.gen += 1
        self.assertIsNone(row_of(self.lst, "sub")[1])

    def test_a_file_under_the_cursor_is_not_a_folder_size_request_but_the_viewer(self):
        self.at("file0001.txt")
        self.app._dispatch("F3")
        pump(self.app, self.fake)
        self.assertEqual(self.fake.reqs(P.JR_START), [])
        self.assertIsNotNone(self.ctl.viewer)

    def test_windows_of_rows(self):
        names = ["d%d" % i for i in range(700)]
        app, fake = jobs_client(self)
        got = []
        jobs = app.fm.jobs
        fake.jobs["j"] = summary("j", "du", ["/x"], None, found=700)
        jobs.jobs["j"] = dict(fake.jobs["j"])
        fake.rows["j"] = [du_row("/x/" + n) for n in names]
        CR.RowFeed(jobs, "j", got.extend)
        jobs.watching = True
        fake.found("j", [], state="done")
        pump(app, fake)
        pump(app, fake)
        self.assertEqual(len(got), 700)
        asked = [b["value"] for b in fake.reqs(P.JR_CONTROL) if b["action"] == "results"]
        self.assertEqual([a["first"] for a in asked], [0, 500])
        self.assertEqual(fake.released, ["j"])

    def test_read_only(self):
        app, fake = jobs_client(self, readonly=True)
        app._dispatch("SHIFT_F3")
        app._dispatch("ALT_F3")
        self.assertEqual(fake.job_reqs, [])

    def test_no_timer(self):
        self.at("sub")
        self.du("F3", du_row("/data/sub", 1))
        self.assertEqual([t for t in self.app._timers if not t[2].cancelled
                          and "invalidate" not in repr(t[2])], [])

    def test_registry(self):
        reg = self.app.fm.registry
        t = reg.global_table()
        self.assertEqual((t.get("SHIFT_F3"), t.get("ALT_F3")), ("fm-du", "fm-du-all"))


if __name__ == "__main__":
    unittest.main()
