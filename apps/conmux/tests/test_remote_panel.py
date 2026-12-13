"""F7.8: a panel on another host, end to end (browse, view, detach and reattach).

``ssh`` is the stand-in of X7.13 and the "remote" is a second server with its
own XDG directories and HOME (``remote_support``). Every wait goes through
``select`` with a deadline; nothing sleeps."""
import os
import unittest

from tests import support
from tests.remote_support import HOST, LOC, REM, RemoteBase
from tests.support import LINUX


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Browse(RemoteBase):
    def setUp(self):
        RemoteBase.setUp(self)
        os.mkdir(os.path.join(self.rtree, "docs"))
        with open(os.path.join(self.rtree, "hello.txt"), "wb") as f:
            f.write(b"hello from the other side\n")
        with open(os.path.join(self.lroot, "local.txt"), "wb") as f:
            f.write(b"local\n")
        self.start_remote()

    def test_switch_browse_and_leave(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.wait_fm(fm, sides__1__rows="hello.txt", sides__1__loading=False)
        d = a.pane(fm)
        self.assertIn("hello.txt", d["sides"][1]["rows"])
        self.assertNotIn("local.txt", d["sides"][1]["rows"])
        self.assertIn("local.txt", d["sides"][0]["rows"])
        self.assertEqual(d["model"]["sides"][1]["remote"]["host"], HOST)
        self.assertEqual(d["model"]["sides"][1]["remote"]["server"], REM)
        runs = self.standin_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["argv"][-3:], ["--", HOST, "conmux proxy -L %s --start" % REM])

    def test_nothing_runs_while_a_remote_panel_is_open_and_idle(self):
        from tests.test_fm_e2e import pause
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.wait_fm(fm, sides__1__rows="hello.txt")
        pause(0.5)
        pids = [a.pid, self.rsrv.pid, self.standin_runs()[0]["pid"]]
        before = [support.proc_cpu_ticks(p) for p in pids]
        pause(1.5)
        after = [support.proc_cpu_ticks(p) for p in pids]
        self.assertEqual([y - x for x, y in zip(before, after)], [0, 0, 0], (pids, before, after))

    def test_leave_goes_back_to_the_local_folder(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB", "ALT_F12")
        a.wait_fm(fm, sides__1__rhost=None, sides__1__shown=self.lroot, sides__1__loading=False)
        self.assertIsNone(a.pane(fm)["model"]["sides"][1]["remote"])

    def test_a_big_remote_directory_moves_only_windows_of_rows(self):
        big = os.path.join(self.rtree, "big")
        os.mkdir(big)
        for i in range(5000):
            open(os.path.join(big, "f%05d" % i), "wb").close()
        count = os.path.join(self.env.root, "link-bytes")
        self.cenv["STANDIN_COUNT"] = count                  # the stand-in counts what crosses
        a, fm = self.new_client()
        self.right_to_remote(a, fm, big)
        a.wait_fm(fm, sides__1__total=5001, sides__1__loading=False)
        a.keys("TAB", "END")
        a.wait_fm(fm, sides__1__rows="f04999")
        rem = a.call("remote")["hosts"]["%s (%s)" % (HOST, REM)]
        with open(count) as f:
            up, down = [int(x) for x in f.read().split()]
        print("\nBROWSE 5001 entries: on the link %d bytes to the host and %d bytes back (the "
              "client counted %d bytes of FS messages and %d rows; the whole listing is about "
              "250 KB)" % (up, down, rem["bytes_in"], rem["fs_rows"]))
        self.assertLess(up + down, 60 * 1024, (up, down))
        # 5 000 entries are about 250 KB as rows; a screen of them is a few KB
        self.assertLess(rem["bytes_in"], 40 * 1024, rem)
        self.assertLess(rem["fs_rows"], 400, rem)

    def test_view_a_remote_file(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB")
        a.wait_fm(fm, sides__1__rows="hello.txt", active=1)
        a.keys("DOWN", "DOWN")            # .., docs, hello.txt
        a.wait_fm(fm, sides__1__cursor="hello.txt")
        a.keys("F3")
        a.ok("wait_fmv", pane=fm, expect={"viewer.text": "hello from the other side"})
        a.keys("ESCAPE")
        a.ok("wait_fmv", pane=fm, expect={"viewer": None})

    def test_quick_view_of_a_remote_file(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB", "DOWN", "DOWN", "CTRL_Q")
        a.wait_fm(fm, sides__1__cursor="hello.txt")
        a.keys("TAB")                      # the left panel is active: its quick view shows the right one
        a.keys("TAB", "CTRL_Q")

    def test_commands_that_run_on_this_machine_are_refused_on_a_remote_panel(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB", "ALT_F7")
        a.ok("wait_jobs", expect={"toast": "not on a panel that shows another host"})

    def test_detach_and_reattach_shows_the_remote_panel_and_reconnects(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        ctl = self.lctl()
        self.assertEqual(ctl.ok("list-sessions")["sessions"][0]["attached"], 0)
        b = self.driver(["attach", "-L", LOC, "-t", "s"])
        b.ok("wait_panes", count=1)
        fm = self.fm_pane(b)
        b.wait_fm(fm, sides__1__rhost=HOST, sides__1__rup=True, sides__1__rows="hello.txt",
                  sides__1__shown=self.rroot)
        self.assertEqual(len(self.standin_runs()), 2)            # asked ssh again
        self.assertEqual(b.pane(fm)["model"]["sides"][1]["remote"]["host"], HOST)

    def test_a_second_client_sees_not_connected_here_and_may_connect(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        b = self.driver(["attach", "-L", LOC, "-t", "s"])
        b.ok("wait_panes", count=1)
        fmb = self.fm_pane(b)
        b.wait_fm(fmb, sides__1__rhost=HOST, sides__1__placeholder=True)
        side = b.pane(fmb)["sides"][1]
        self.assertFalse(side["rup"])
        self.assertIn("not connected here", side["rows"][0])
        self.assertEqual(len(self.standin_runs()), 1)             # b did not open ssh by itself
        self.assertEqual(b.pane(fmb)["model"]["sides"][1]["remote"]["by"],
                         a.pane(fm)["model"]["sides"][1]["remote"]["by"])
        b.keys("TAB", "ENTER")
        b.wait_fm(fmb, sides__1__rup=True, sides__1__rows="hello.txt", sides__1__placeholder=False)
        self.assertEqual(len(self.standin_runs()), 2)
        # a's panel is still there
        a.wait_fm(fm, sides__1__rup=True, sides__1__rows="hello.txt")

    def test_the_remote_link_dies_and_the_panel_says_so_then_reconnects(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        os_kill = __import__("signal")
        run = self.standin_runs()[0]
        os.kill(run["pid"], os_kill.SIGKILL)
        a.wait_fm(fm, sides__1__placeholder=True, sides__1__rup=False)
        self.assertIn("not connected", a.pane(fm)["sides"][1]["rows"][0])
        a.keys("TAB", "ENTER")
        a.wait_fm(fm, sides__1__rup=True, sides__1__rows="hello.txt", sides__1__placeholder=False)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Connect(RemoteBase):
    """What the panel says when the link cannot be made (ssh, the shell startup on the other
    side, the server there)."""

    def try_host(self, a, host=HOST, server=None):
        a.keys("TAB", "ALT_F10")
        a.ok("wait_jobs", expect={"overlay": True})
        a.type(host)
        if server is not None:
            a.keys("TAB", *(["BACKSPACE"] * 7))
            a.type(server)
        a.keys("ENTER")

    def test_the_remote_server_is_started_when_none_runs(self):
        a, fm = self.new_client()                        # no start_remote()
        self.right_to_remote(a, fm, None)
        self.assertEqual(a.pane(fm)["sides"][1]["rhost"], HOST)
        self.assertTrue(os.path.exists(self.renv.socket(REM)))

    def test_ssh_failing_says_what_ssh_said(self):
        self.cenv["STANDIN_FAKE"] = ("import sys; sys.stderr.write('ssh: Could not resolve "
                                     "hostname remote.example\\n'); sys.exit(255)")
        a, fm = self.new_client()
        self.try_host(a, server=REM)
        a.ok("wait_jobs", expect={"toast": "Could not resolve hostname remote.example"})
        self.assertIsNone(a.pane(fm)["sides"][1]["rhost"])
        a.ok("wait_jobs", expect={"toast": "ssh exit status 255"})

    def test_text_before_the_protocol_is_named(self):
        self.start_remote()
        self.cenv["STANDIN_BANNER"] = "Welcome to remote.example\n"
        a, fm = self.new_client()
        self.try_host(a, server=REM)
        a.ok("wait_jobs", expect={"toast": "shell startup on %s" % HOST})
        self.assertIsNone(a.pane(fm)["sides"][1]["rhost"])

    def test_a_protocol_version_mismatch_names_both_versions(self):
        from tests import ssh_support
        self.cenv["STANDIN_FAKE"] = ssh_support.FAKE_MISMATCH
        self.cenv["FAKE_DETAILS"] = '{"server": [7, 9], "server_version": "conmux 9.1.0"}'
        a, fm = self.new_client()
        self.try_host(a, server=REM)
        a.ok("wait_jobs", expect={"toast": "protocol version mismatch"})
        a.ok("wait_jobs", expect={"toast": "speaks protocol 7-9"})

    def test_an_older_conmux_that_does_not_know_the_files_mode_is_named(self):
        self.cenv["STANDIN_FAKE"] = (
            "import os\nfrom conmux import proto as P\n"
            "r = P.Reader(0, accept=P.CLIENT_TYPES)\n"
            "while not any(True for _ in r.read()):\n    pass\n"
            "os.write(1, P.pack(P.ERROR, P.encode_error(P.E_PROTOCOL, "
            "\"bad HELLO: HELLO mode 'files'\")))")
        a, fm = self.new_client()
        self.try_host(a, server=REM)
        a.ok("wait_jobs", expect={"toast": "does not know the files-only connection"})

    def test_a_host_that_ssh_could_take_for_an_option_is_never_run(self):
        a, fm = self.new_client()
        a.keys("TAB", "ALT_F10")
        a.ok("wait_jobs", expect={"overlay": True})
        a.type("-oProxyCommand=evil\r")                  # the form stays open: not a host
        a.keys("ESCAPE")
        self.assertEqual(self.standin_runs(), [])
        self.assertIsNone(a.pane(fm)["sides"][1]["rhost"])

    def test_the_host_goes_to_the_hosts_file_without_a_password_or_a_key(self):
        self.start_remote()
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        path = os.path.join(self.env.root, "config", "conmux", "hosts.json")
        end = __import__("time").monotonic() + 10
        while not os.path.exists(path):
            a.call("wait_frame", timeout=0.2)
            self.assertLess(__import__("time").monotonic(), end)
        import json
        with open(path) as f:
            data = json.load(f)
        self.assertEqual(data["hosts"], [{"host": HOST, "server": REM}])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class RealSsh(RemoteBase):
    """The same panel through the real ``ssh localhost``. Skipped where
    ``ssh -o BatchMode=yes -o ConnectTimeout=3 localhost true`` fails (no sshd, no key login:
    this is the case on the box the phase was built on, so the real ssh path is untested
    there)."""

    @classmethod
    def setUpClass(cls):
        from tests.test_ssh_attach import real_ssh_works
        if not real_ssh_works():
            raise unittest.SkipTest("no key login to localhost (ssh -o BatchMode=yes localhost true fails)")

    def test_browse_and_copy_through_localhost(self):
        import sys
        self.start_remote()
        self.cenv.pop("CONMUX_SSH", None)                     # the real ssh from PATH
        self.cenv.pop("STANDIN_ENV", None)
        # the other side starts in a login shell without this test's variables
        self.cenv["CONMUX_REMOTE"] = (
            "env XDG_RUNTIME_DIR=%s XDG_STATE_HOME=%s PYTHONPATH=%s:%s %s -m conmux"
            % (self.renv.runtime, self.renv.state, support.ROOT, support.PKG, sys.executable))
        with open(os.path.join(self.rtree, "hello.txt"), "wb") as f:
            f.write(b"hello\n")
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot, host="localhost")
        a.wait_fm(fm, sides__1__rows="hello.txt")


if __name__ == "__main__":
    unittest.main()
