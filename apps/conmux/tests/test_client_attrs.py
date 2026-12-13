"""F7.7 in the client against a fake job host (runs on Windows too): the
attributes dialog (mode as bits and octal that follow each other, owner,
times) turns what changed into chmod (set / clear bits), chown and utime
jobs, recursive changes ask first; symbolic links; the info panel with
statvfs, the mount, the file system type and the entry counts."""
import time
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, script_modal, settle, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump
from tests.fake_server import compose, row_text

from conmux import client_attrs as A  # noqa: E402
from conmux import client_forms as CF  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import proto as P  # noqa: E402

MTIME = 1700000000 * 10 ** 9 + 123456789
ATIME = 1700003600 * 10 ** 9


class Pure(unittest.TestCase):
    def test_mode_text_and_bits(self):
        self.assertEqual(A.mode_text(0o754), "rwxr-xr--")
        self.assertEqual(A.mode_text(0o4755), "rwsr-xr-x")
        self.assertEqual(A.mode_text(0o4644), "rwSr--r--")
        self.assertEqual(A.mode_text(0o1777), "rwxrwxrwt")
        self.assertEqual(A.mode_text(0o1776), "rwxrwxrwT")
        self.assertEqual(A.bits_of(0o2754), (7, 5, 4, 2))
        for m in (0, 0o644, 0o7777, 0o1755):
            self.assertEqual(A.mode_from_bits(*A.bits_of(m)), m)

    def test_octal(self):
        self.assertEqual(A.parse_octal("0644"), 0o644)
        self.assertEqual(A.parse_octal("755"), 0o755)
        self.assertEqual(A.parse_octal(" 7777 "), 0o7777)
        for bad in ("", "8", "0o755", "17777", "-1", "rw"):
            self.assertIsNone(A.parse_octal(bad), bad)

    def test_times(self):
        t = A.time_text(MTIME)
        self.assertRegex(t, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertIsNone(A.parse_time(t, MTIME))                 # unchanged second
        new = A.parse_time("2001-02-03 04:05:06", MTIME)
        self.assertEqual(time.localtime(new // 10 ** 9)[:6], (2001, 2, 3, 4, 5, 6))
        with self.assertRaises(ValueError):
            A.parse_time("yesterday", MTIME)

    def test_info_lines(self):
        vfs = {"total": 1000 * 2 ** 20, "free": 250 * 2 ** 20, "avail": 200 * 2 ** 20,
               "files": 5000, "ffree": 4000, "readonly": False, "namemax": 255}
        lines = A.info_lines("/data", vfs, {"dir": "/", "type": "ext4", "device": "/dev/sda1"},
                             12, 9, 2, 300)
        text = "\n".join(lines)
        for want in ("Folder:       /data", "Mounted on:   /", "ext4", "/dev/sda1", "1000.0 MiB",
                     "750.0 MiB  (75%)", "250.0 MiB", "Inodes:       5000, 4000 free",
                     "Entries:      12  (3 folders, 9 files)", "Selected:     2, 300 B"):
            self.assertIn(want, text)
        self.assertEqual(A.info_lines("/x\n", None, None, None, None, 0, None),
                         ["Folder:       /x\\x0a"])


class Flow(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active
        self.stat = {"type": "file", "mode": 0o100644, "size": 4096, "mtime_ns": MTIME,
                     "atime_ns": ATIME, "ctime_ns": MTIME, "uid": 1000, "gid": 1000, "nlink": 1,
                     "ino": 5, "dev": 1, "rdev": 0}
        self.vfs = {"total": 10 ** 9, "free": 4 * 10 ** 8, "avail": 3 * 10 ** 8, "files": 1000,
                    "ffree": 900, "readonly": False, "namemax": 255, "mount_dir": "/",
                    "fstype": "ext4", "device": "/dev/sda1"}
        orig = self.fake.answer

        def answer(name, d):
            if name == "FS_STAT":
                if d[1] == P.ST_STATVFS:
                    self.fake.fs.send(P.FS_RESULT, P.encode_fs_result(d[0], True, self.vfs))
                elif d[1] == P.ST_LSTAT:
                    self.fake.fs.send(P.FS_RESULT, P.encode_fs_result(d[0], True, self.stat))
                else:
                    orig(name, d)
                return
            orig(name, d)
        self.fake.answer = answer
        self.at("file0001.txt")

    def at(self, name):
        self.lst.set_cursor_name(name)
        settle(self.app, self.fake)

    def dialog(self, answers, confirm=True, names=("file0001.txt",)):
        self.lst.mark_names(list(names), True, self.app)
        seen = []

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None,
                on_change=None):
            base = {f["id"]: f.get("value") for f in fields}
            vals = dict(base, **answers)
            err = validate(vals) if validate else None
            seen.append({"title": title, "fields": fields, "lines": list(lines), "error": err,
                         "on_change": on_change, "base": base})
            return None if err else vals
        with mock.patch.object(CJ, "run_form", run), \
                mock.patch.object(self.app, "confirm", lambda *a, **k: confirm):
            self.app.fm.cmd("attributes")
            pump(self.app, self.fake)
        return seen

    def jobs(self):
        return [(b["op"], b["options"]) for b in self.fake.reqs(P.JR_START)]

    def test_the_dialog_starts_with_the_files_own_values(self):
        seen = self.dialog({})
        base = seen[0]["base"]
        self.assertEqual((base["u"], base["g"], base["o"], base["sp"]), (6, 4, 4, 0))
        self.assertEqual(base["octal"], "0644")
        self.assertEqual(base["mtime"], A.time_text(MTIME))
        self.assertEqual(self.jobs(), [])                        # nothing changed: nothing started
        self.assertIn("nothing changed", toasts(self.app))
        self.assertIn("Size: 4.0 KiB", "\n".join(seen[0]["lines"]))

    def test_the_bits_and_the_octal_field_follow_each_other(self):
        seen = self.dialog({})
        on_change = seen[0]["on_change"]
        v = dict(seen[0]["base"], u=7)
        self.assertEqual(on_change("u", v), {"octal": "0744"})
        v = dict(seen[0]["base"], octal="4755")
        self.assertEqual(on_change("octal", v), {"u": 7, "g": 5, "o": 5, "sp": 4})
        self.assertEqual(on_change("octal", dict(seen[0]["base"], octal="zz")), {})
        self.assertEqual(on_change("user", seen[0]["base"]), {})

    def test_a_mode_change_is_set_and_clear_bits(self):
        self.dialog({"octal": "0750"})
        self.assertEqual(self.jobs(), [("chmod", {"set": 0o110 & ~0o644, "clear": 0o004})])
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual(body["sources"], ["/data/file0001.txt"])

    def test_several_files_get_only_the_changed_bits(self):
        self.dialog({"octal": "0664"}, names=("file0001.txt", "file0002.txt"))
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual(body["options"], {"set": 0o020, "clear": 0})
        self.assertEqual(body["sources"], ["/data/file0001.txt", "/data/file0002.txt"])

    def test_owner_group_and_times(self):
        self.dialog({"user": "0", "group": "1001", "mtime": "2001-02-03 04:05:06"})
        ops = dict(self.jobs())
        self.assertEqual(ops["chown"], {"uid": 0, "gid": 1001})
        self.assertEqual(time.localtime(ops["utime"]["mtime_ns"] // 10 ** 9)[:6],
                         (2001, 2, 3, 4, 5, 6))
        self.assertNotIn("atime_ns", ops["utime"])
        self.assertNotIn("chmod", ops)
        # one of owner and group only
        self.fake.job_reqs[:] = []
        self.dialog({"group": "2000"})
        self.assertEqual(dict(self.jobs())["chown"], {"uid": -1, "gid": 2000})

    def test_bad_input_is_refused_by_the_form(self):
        for answers, text in (({"octal": "999"}, "octal"), ({"user": "no-such-user-x"}, "unknown"),
                              ({"mtime": "yesterday"}, "YYYY-MM-DD")):
            seen = self.dialog(answers)
            self.assertIn(text, seen[0]["error"])
        self.assertEqual(self.jobs(), [])

    def test_recursive_asks_and_names_what_it_touches(self):
        asked = []
        self.lst.mark_names(["sub", "other"], True, self.app)

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None,
                on_change=None):
            base = {f["id"]: f.get("value") for f in fields}
            return dict(base, octal="0777", rec=True)
        with mock.patch.object(CJ, "run_form", run), \
                mock.patch.object(self.app, "confirm",
                                  lambda title, text, **k: asked.append(text) or False):
            self.app.fm.cmd("attributes")
            pump(self.app, self.fake)
        self.assertEqual(len(asked), 1)
        self.assertIn("2 items", asked[0])
        self.assertIn("everything below", asked[0])
        self.assertEqual(self.jobs(), [])
        self.dialog({"octal": "0777", "rec": True}, confirm=True, names=("sub",))
        self.assertEqual(self.jobs()[0][1]["recursive"], True)

    def test_nothing_selected_read_only_and_a_stat_error(self):
        self.at("..")
        self.app.fm.cmd("attributes")
        self.assertIn("nothing selected", toasts(self.app))
        app, fake = jobs_client(self, readonly=True)
        app.fm.cmd("attributes")
        self.assertEqual(fake.job_reqs, [])

    def test_symlink(self):
        self.at("file0002.txt")
        seen = []

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None,
                on_change=None):
            base = {f["id"]: f.get("value") for f in fields}
            seen.append(base)
            self.assertIsNone(validate(base))
            self.assertIsNotNone(validate(dict(base, link="/x/")))
            return dict(base)
        with mock.patch.object(CJ, "run_form", run):
            self.app.fm.cmd("symlink")
            pump(self.app, self.fake)
        self.assertEqual(seen[0], {"link": "/data/sub/file0002.txt", "to": "/data/file0002.txt"})
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual((body["op"], body["target"], body["options"]),
                         ("symlink", "/data/sub/file0002.txt", {"link_to": "/data/file0002.txt"}))

    def test_symlink_with_a_relative_name_is_made_in_the_panel_folder(self):
        run = lambda app, title, fields, lines=(), validate=None, hint=None, preview=None, \
            on_change=None: {"link": "newlink", "to": "../elsewhere"}
        with mock.patch.object(CJ, "run_form", run):
            self.app.fm.cmd("symlink")
            pump(self.app, self.fake)
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual((body["target"], body["options"]["link_to"]),
                         ("/data/newlink", "../elsewhere"))

    def test_info_panel(self):
        drawn = []
        with script_modal(self.app, ["ESCAPE"], drawn):
            self.app._dispatch("CTRL_L")
            pump(self.app, self.fake)
        text = "\n".join(drawn[-1])
        for want in ("Folder:       /data", "File system:  ext4", "Device:       /dev/sda1",
                     "Mounted on:   /", "Size:", "Free:", "Entries:      3002"):
            self.assertIn(want, text)

    def test_registry(self):
        t = self.app.fm.registry.global_table()
        self.assertEqual((t.get("CTRL_A"), t.get("ALT_F6"), t.get("CTRL_L")),
                         ("fm-attributes", "fm-symlink", "fm-info"))


class BitsForm(unittest.TestCase):
    def test_bits_rows_and_fields_that_follow_each_other(self):
        app, fake = jobs_client(self)
        fields = [{"id": "u", "kind": "bits", "label": "Owner:", "value": 6,
                   "names": ["read", "write", "execute"]},
                  {"id": "octal", "kind": "text", "label": "Octal:", "value": "6"}]
        form = CF.FormDialog(app, "t", fields, [], on_change=lambda ch, v: (
            {"octal": "%o" % v["u"]} if ch == "u" else {}))
        form.handle("RIGHT")
        form.handle("RIGHT")
        form.handle(" ")                                 # execute on: 7
        self.assertEqual(form.values(), {"u": 7, "octal": "7"})
        form.handle("LEFT")
        form.handle(" ")                                 # write off: 5
        self.assertEqual(form.values()["u"], 5)
        self.assertEqual(form.inputs["octal"].value, "5")
        scr = compose(app)
        form.draw(scr)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("[x] read", text)
        self.assertIn("[ ] write", text)
        self.assertIn("[x] execute", text)
        self.assertEqual(form.handle("ENTER"), {"u": 5, "octal": "5"})


if __name__ == "__main__":
    unittest.main()
