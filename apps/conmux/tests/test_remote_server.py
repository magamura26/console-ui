"""F7.8 in the server: the files-only HELLO mode (no session, no pane: the
file-system and job services and nothing else), the ``remote`` field of a
panel's model (validated, broadcast, ``by`` cleared when the connection that
holds the link goes), and the companion shell that never follows a path of
another host."""
import os
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_server import FmTest, Shell, pause

if LINUX:
    from conmux import fm_model as M
    from conmux import proto
    from tests import jobs_support
    from tests.fs_support import FsClient


def spec(host="user@remote.example", server="default", by=0):
    return {"host": host, "server": server, "by": by}


@unittest.skipUnless(LINUX, "Linux only")
class FilesMode(FmTest):
    def files(self, readonly=False, cls=None):
        c = (cls or FsClient)(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(mode="files", readonly=readonly)
        return c

    def test_welcome_has_no_session_and_names_the_home(self):
        c = self.files()
        self.assertIsNone(c.welcome["session"])
        self.assertEqual(c.welcome["home"], self.home)
        self.assertTrue(c.welcome_caps & proto.CAP_FS)

    def test_the_file_system_service_works_and_writes_are_atomic(self):
        c = self.files()
        ok, st = c.stat(self.tree.root)
        self.assertTrue(ok)
        path = os.path.join(self.tree.broot, b"written")
        req = c.next_req()
        kind, (ok, res) = c.ask(proto.FS_WRITE, proto.encode_fs_write_begin(
            req, path, b"hello", proto.WF_COMMIT | proto.WF_EXCL, 0o640), req)
        self.assertTrue(ok, res)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"hello")
        self.assertEqual(os.stat(path).st_mode & 0o7777, 0o640)
        self.assertEqual([n for n in os.listdir(self.tree.broot) if n.startswith(b".conmux-")], [])
        res = c.open(self.tree.root)
        self.assertGreaterEqual(res["total"], 1)

    def test_it_attaches_to_nothing_and_stats_say_what_it_is(self):
        main, fm = self.session()
        c = self.files()
        main.pump(0.2)
        modes = sorted((x["mode"], x["session"]) for x in main.ok("stats")["client_stats"])
        self.assertEqual(modes, [("attach", "w"), ("files", None)])
        self.assertEqual(main.ok("list-sessions")["sessions"][0]["attached"], 1)

    def test_anything_beyond_files_and_jobs_closes_the_connection(self):
        main, fm = self.session()
        for mtype, payload in ((proto.COMMAND, proto.encode_command(1, "list-sessions", {})),
                               (proto.INPUT, proto.encode_input(1, 1, "a")),
                               (proto.FM, proto.encode_fm(1, fm, proto.FM_GET)),
                               (proto.SCROLLBACK_REQ, proto.encode_page_req(1, fm, 0, 10))):
            c = self.files()
            c.send(mtype, payload)
            c.wait(lambda: c.error is not None, what="refused: %s" % proto.NAMES[mtype])
            self.assertEqual(c.error[0], proto.E_DENIED, proto.NAMES[mtype])
            c.wait(lambda: not c.pump(0.1), what="closed after %s" % proto.NAMES[mtype])

    def test_a_read_only_files_connection_cannot_write(self):
        c = self.files(readonly=True)
        req = c.next_req()
        kind, (ok, res) = c.ask(proto.FS_WRITE, proto.encode_fs_mkdir(
            req, os.path.join(self.tree.broot, b"newdir")), req)
        self.assertFalse(ok)
        self.assertEqual(res["error"], "read-only")
        self.assertFalse(os.path.exists(os.path.join(self.tree.broot, b"newdir")))

    def test_jobs_work_over_a_files_connection(self):
        c = jobs_support.JobClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(mode="files")
        ok, res = c.job(proto.JR_WATCH, {"on": True})
        self.assertTrue(ok)
        self.assertEqual(res["jobs"], [])
        ok, res = c.job(proto.JR_START, {"op": "mkdir", "target": os.path.join(self.tree.root, "jobdir")})
        self.assertTrue(ok, res)
        c.wait_job(res["job"], "done")
        self.assertTrue(os.path.isdir(os.path.join(self.tree.root, "jobdir")))

    def test_the_other_modes_still_say_what_they_are(self):
        # an attach client cannot be mistaken for a files client and vice versa
        with self.assertRaises(proto.ProtocolError):
            proto.accept_hello(proto.encode_hello({"mode": "nonsense"}))
        self.assertEqual(proto.accept_hello(proto.encode_hello({"mode": "files"}))[3]["mode"], "files")


@unittest.skipUnless(LINUX, "Linux only")
class RemoteField(FmTest):
    def test_a_remote_side_is_stored_and_broadcast_and_bad_hosts_are_refused(self):
        c, fm = self.session()
        d = self.client(session="w")
        d.get(fm)
        c.get(fm)
        c.set(fm, {"sides": {"1": {"remote": spec(by=7), "path": "/srv/x"}}})
        d.wait(lambda: d.models[fm]["sides"][1]["remote"] == spec(by=7), what="broadcast")
        self.assertEqual(d.models[fm]["sides"][1]["path"], "/srv/x")
        full = c.get(fm)
        self.assertEqual(full["sides"][1]["remote"], spec(by=7))
        self.assertIsNone(full["sides"][0]["remote"])
        for bad in ({"host": "-oProxyCommand=evil", "server": "default", "by": 0},
                    {"host": "a b", "server": "default", "by": 0},
                    {"host": "h;rm -rf", "server": "default", "by": 0},
                    {"host": "host", "server": "../x", "by": 0},
                    {"host": "host", "server": "default", "by": -1},
                    {"host": "host"}, {"host": "host", "server": "d", "by": 0, "x": 1}, "host"):
            n = len(c.states)
            c.set(fm, {"sides": {"1": {"remote": bad}}})
            self.assertEqual(c.get(fm)["sides"][1]["remote"], spec(by=7), bad)
        # and back to this machine
        c.set(fm, {"sides": {"1": {"remote": None}}})
        self.assertIsNone(c.get(fm)["sides"][1]["remote"])

    def test_by_is_cleared_when_the_client_that_holds_the_link_goes(self):
        a, fm = self.session()
        b = self.client(session="w")
        b.get(fm)
        a.get(fm)
        a_id = a.welcome["client_id"]
        a.set(fm, {"sides": {"1": {"remote": spec(by=a_id)}}})
        def by():
            r = b.models[fm]["sides"][1]["remote"]
            return r["by"] if r else None
        b.wait(lambda: by() == a_id, what="by set")
        a.close()
        b.wait(lambda: by() == 0, what="by cleared")
        self.assertEqual(b.get(fm)["sides"][1]["remote"], spec(by=0))

    def test_copy_model_does_not_share_the_remote_dict(self):
        m = M.new_model("/a", "/b")
        m["sides"][1]["remote"] = spec()
        m2 = M.copy_model(m)
        m2["sides"][1]["remote"]["by"] = 9
        self.assertEqual(m["sides"][1]["remote"]["by"], 0)

    def test_a_snapshot_keeps_the_host_and_path_and_no_credentials(self):
        c, fm = self.session()
        c.get(fm)
        c.set(fm, {"sides": {"1": {"remote": spec(host="me@host.example", by=3), "path": "/srv/x"}}})
        self.wait_snapshot(c)
        raw = self.snapshot_text()
        self.assertIn("me@host.example", raw)
        self.assertIn("/srv/x", raw)
        for word in ("password", "passphrase", "identity", "key"):
            self.assertNotIn(word, raw.lower())

    def snapshot_text(self):
        for d, dirs, files in os.walk(self.env.state):
            for n in files:
                if n.endswith(".json") and os.path.basename(d) == "fm" or "fm" in d.split(os.sep):
                    with open(os.path.join(d, n)) as f:
                        return f.read()
        return ""

    def wait_snapshot(self, c):
        import time
        end = time.monotonic() + support.TIMEOUT
        while "me@host.example" not in self.snapshot_text():
            c.pump(0.1)
            self.assertLess(time.monotonic(), end, "no snapshot")


@unittest.skipUnless(LINUX, "Linux only")
class ShellStaysHome(FmTest):
    started = Shell.started
    cwd = Shell.cwd
    wait_cwd = Shell.wait_cwd

    def test_the_companion_shell_never_follows_a_path_of_another_host(self):
        c, fm, pid = self.started()
        here = self.cwd(pid)
        c.set(fm, {"sides": {"0": {"remote": spec(), "path": "/etc", "cursor": None, "sel": {}}}})
        pause(0.5)
        self.assertEqual(self.cwd(pid), here)                   # no ``cd /etc`` was typed
        self.assertFalse(c.ok("fm-state", {"pane": fm})["shell"]["line_empty"] is False)
        # a cd in the shell does not move the remote panel either
        os.mkdir(self.tree.bpath("sub"))
        c.type(fm, "cd sub\r")
        pause(0.5)
        self.assertEqual(c.get(fm)["sides"][0]["path"], "/etc")
        # back to this machine: the shell is followed again
        c.set(fm, {"sides": {"0": {"remote": None, "path": self.tree.root, "cursor": None,
                                   "sel": {}}}})
        c.set(fm, {"sides": {"0": {"path": M.b2s(self.tree.bpath("sub"))}}})
        self.wait_cwd(c, pid, self.tree.bpath("sub"))

    def test_a_shell_started_while_the_active_panel_is_remote_starts_at_home(self):
        c, fm = self.session()
        c.get(fm)
        c.set(fm, {"sides": {"0": {"remote": spec(), "path": "/etc"}}})
        c.fm(fm, proto.FM_SHELL)
        c.wait(lambda: c.models[fm]["shell"], what="shell started")
        pid = c.ok("fm-state", {"pane": fm})["shell"]["pid"]
        self.assertEqual(self.cwd(pid), os.fsencode(self.home))


if __name__ == "__main__":
    unittest.main()
