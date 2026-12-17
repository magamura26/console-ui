"""F3.1 / F3.2 end to end on Linux: the real command line entry points, the
real daemon, headless client processes (``tests/mvp_client.py``).

F3.1: a file-manager pane opened by its prefix key browses a temp tree; a
directory of 20 000 entries crosses the socket only as windows of rows
(the FS byte count is asserted); select by mask, sort, view modes, the
other panel; detach and reattach from a new client process: both panels,
cursor names, selection, sort and view equal; a second client sees the
first one's changes; a file another process creates appears (FS_WATCH);
client and server stay idle (no CPU) while nothing happens.

F3.2: ``cd`` typed on the command line moves the panel and a panel move
changes the shell's directory, with a directory whose name has a space, a
quote and a byte that is not UTF-8; Ctrl+O shows the shell and back.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started (its clients, its daemon, the pane processes
that daemon spawned)."""
import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_mvp import DRIVER, TIMEOUT, Driver, alive

NAME = "fme2e"
SIZE = (120, 40)
#: a directory name with a space, a single quote and a byte that is not UTF-8
WEIRD = b"sp ace'q\xffx"
BIG = 20000


def pause(secs):
    r, w = os.pipe()
    try:
        select.select([r], [], [], secs)
    finally:
        os.close(r)
        os.close(w)


def s(b):
    return b.decode("utf-8", "surrogateescape")


class FmDriver(Driver):
    """A Driver whose client process runs in ``cwd`` (the panels start
    there)."""

    def __init__(self, env, args, size, extra_env, cwd):
        self.proc = subprocess.Popen(
            [sys.executable, DRIVER, str(size[0]), str(size[1])] + list(args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=extra_env, cwd=cwd)
        self.pid = self.proc.pid
        self._buf = b""
        self.exit = None
        first = self.read()
        if "started" not in first:
            raise AssertionError("client did not start: %r" % first)

    def fm(self):
        return self.call("fm")

    def pane(self, pane):
        return self.fm()["panes"][str(pane)]

    def wait_fm(self, pane, **expect):
        return self.ok("wait_fm", pane=pane, expect=dict((k.replace("__", "."), v)
                                                         for k, v in expect.items()))


@unittest.skipUnless(LINUX, "conmux is Linux only")
class FileManagerEndToEnd(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        root = self.env.root
        self.home = os.path.join(root, "home")
        os.mkdir(self.home, 0o700)
        os.mkdir(os.path.join(root, "config"), 0o700)
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=os.path.join(root, "config"),
                                      PS1="$ ", ENV="", CONUI_NO_BELL="1", LANG="C.UTF-8")
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV"):
            self.cenv.pop(k, None)
        self.tree = os.path.join(root, "tree")
        self.btree = os.fsencode(self.tree)
        os.mkdir(self.tree)
        for d in ("alpha", "big"):
            os.mkdir(os.path.join(self.tree, d))
        os.mkdir(os.path.join(self.btree, WEIRD))
        for n, data in (("a.txt", b"aaaa"), ("b.log", b"b" * 100), ("c.txt", b"c" * 10),
                        ("zz.bin", b"z" * 1000)):
            with open(os.path.join(self.tree, n), "wb") as f:
                f.write(data)
        with open(os.path.join(self.btree, WEIRD, b"inside.txt"), "wb") as f:
            f.write(b"x")
        big = os.path.join(self.tree, "big")
        for i in range(BIG):
            open(os.path.join(big, "f%05d" % i), "wb").close()
        self.pane_pids = []
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)     # the hosts first, then the servers, the panes
        for pid in self.pane_pids:
            if alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def driver(self, args, size=SIZE):
        d = FmDriver(self.env, args, size, self.cenv, self.tree)
        self.addCleanup(d.close)
        return d

    def control(self):
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def open_fm(self, a):
        a.ok("wait_panes", count=1)
        a.keys("CTRL_B", "f")
        end = time.monotonic() + TIMEOUT
        while True:
            panes = a.fm()["panes"]
            if panes:
                fm = int(list(panes)[0])
                break
            if time.monotonic() > end:
                self.fail("no file-manager pane")
            a.call("wait_frame", timeout=0.5)
        a.wait_fm(fm, sides__0__path=self.tree, sides__1__path=self.tree,
                  sides__0__shown=self.tree, sides__0__rows="alpha", inflight=0)
        return fm

    def synced(self, drv, ctl, fm):
        """Wait until the client has no patch in flight and the server's
        model equals the client's."""
        end = time.monotonic() + TIMEOUT
        while True:
            d = drv.pane(fm)
            srv = ctl.ok("fm-state", {"pane": fm})["model"]
            if d["inflight"] == 0 and d["model"] == srv and not any(
                    x["pending"] or x["resolving"] for x in d["sides"]):
                return d
            if time.monotonic() > end:
                self.fail("client and server models differ: %s\n%s" % (
                    json.dumps(d["model"])[:2000], json.dumps(srv)[:2000]))
            drv.call("wait_frame", timeout=0.3)

    def test_panels_browse_select_detach_reattach(self):
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()
        lp = {p["id"]: p for p in ctl.ok("list-panes")["panes"]}
        self.assertEqual(lp[fm]["kind"], "fm")
        self.assertEqual(lp[fm]["pid"], 0)

        # ---- a directory of 20 000 entries: only windows of rows travel
        bytes0 = a.fm()["fs_bytes"]
        a.keys("ALT_b")                             # quick search: "big" (directories first)
        a.wait_fm(fm, sides__0__cursor="big")
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__0__shown=self.tree + "/big", sides__0__total=BIG + 1,
                  sides__0__loading=False, sides__0__rows="f00010")
        a.keys("PGDN", "PGDN", "PGDN")
        a.wait_fm(fm, sides__0__rows="f00090")
        d = a.fm()
        got = d["fs_bytes"] - bytes0
        whole = BIG * (24 + 6)                      # one FS_ROW per entry, if it all came
        sys.stderr.write("[20 000 entries: %d FS bytes, %d rows received, whole listing "
                         "would be %d bytes] " % (got, d["fs_rows"], whole))
        self.assertLess(got, whole // 4)
        self.assertLess(d["fs_rows"], 3000)
        a.keys("CTRL_PGUP")                         # up: the cursor on the directory left
        a.wait_fm(fm, sides__0__shown=self.tree, sides__0__cursor="big")

        # ---- select by mask, sort, view, the other panel
        a.keys("+")
        a.keys("BACKSPACE", *list("*.txt"), "ENTER")
        a.wait_fm(fm, sides__0__sel=["a.txt", "c.txt"])
        a.keys("CTRL_F6", "CTRL_2")                 # by size, medium view
        a.wait_fm(fm, sides__0__sort="size", sides__0__view="medium")
        a.keys("TAB", "CTRL_1", "ALT_a")
        a.wait_fm(fm, active=1, sides__1__view="brief", sides__1__cursor="alpha")
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__1__shown=self.tree + "/alpha")
        a.keys("TAB", "INSERT")                     # left again: select what is under the cursor
        # the keys are handled in a later pass of the client's loop than the
        # question below may be answered in: wait for their effect first
        a.wait_fm(fm, active=0)
        end = time.monotonic() + TIMEOUT
        while "big" not in a.pane(fm)["sides"][0]["sel"]:
            self.assertLess(time.monotonic(), end, "INSERT did not select")
            a.call("wait_frame", timeout=0.3)
        before = self.synced(a, ctl, fm)
        left, right = before["sides"]
        self.assertEqual(before["active"], 0)
        self.assertIn("big", left["sel"])
        self.assertEqual(right["path"], self.tree + "/alpha")

        # ---- idle: neither the client nor the daemon uses CPU
        daemon = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)[0]
        pause(0.5)
        t0 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        pause(2.0)
        t1 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        sys.stderr.write("[idle 2 s with a file manager open: client %d ticks, daemon %d] "
                         % (t1[0] - t0[0], t1[1] - t0[1]))
        self.assertLessEqual(t1[0] - t0[0], 2)
        self.assertLessEqual(t1[1] - t0[1], 2)

        # ---- detach, reattach from a new client process: the same panels
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        b = self.driver(["attach", "-L", NAME, "-t", "work"])
        b.wait_fm(fm, sides__0__shown=left["path"], sides__1__shown=right["path"],
                  sides__0__cursor=left["cursor"], sides__1__cursor=right["cursor"])
        after = self.synced(b, ctl, fm)
        for i in (0, 1):
            for k in ("path", "cursor", "sel", "sel_all", "sort", "desc", "view"):
                self.assertEqual(after["sides"][i][k], before["sides"][i][k], (i, k))
        self.assertEqual((after["active"], after["panels"]), (before["active"], before["panels"]))
        self.assertEqual(after["model"], before["model"])

        # ---- a second client sees the first one's changes
        c = self.driver(["attach", "-L", NAME, "-t", "work"], (100, 30))
        c.wait_fm(fm, sides__0__cursor=left["cursor"])
        b.keys("ALT_z")                             # quick search: "zz.bin"
        b.wait_fm(fm, sides__0__cursor="zz.bin")
        b.keys("ESCAPE")
        c.wait_fm(fm, sides__0__cursor="zz.bin", sides__0__resolving=False)
        b.keys("CTRL_U")                            # swap the panels
        c.wait_fm(fm, sides__0__shown=self.tree + "/alpha", sides__1__shown=self.tree)

        # ---- a file made by another process appears (FS_WATCH)
        with open(os.path.join(self.tree, "made-elsewhere.txt"), "wb") as f:
            f.write(b"hello")
        b.wait_fm(fm, sides__1__rows="made-elsewhere.txt")
        c.wait_fm(fm, sides__1__rows="made-elsewhere.txt")

    def test_windowed_shell_starts_in_selected_folder_and_preserves_panels(self):
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        a.keys("ALT_a")
        a.wait_fm(fm, sides__0__cursor="alpha")
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__0__shown=self.tree + "/alpha")
        a.keys("F9")
        a.call("wait_frame", timeout=0.5)
        a.keys("RIGHT", "RIGHT", "s")             # Commands > Shell in a window
        # wait_panes counts tiled rectangles only. Wait for the float
        # to take focus and then for the panels to get it back.
        def wait_switch(previous):
            end = time.monotonic() + TIMEOUT
            while time.monotonic() < end:
                active = a.call("dump")["layout"]["active"]
                if active != previous:
                    return active
                a.call("wait_frame", timeout=0.3)
            self.fail("focus stayed on pane %d" % previous)

        shell = wait_switch(fm)
        a.type("echo dir-${PWD##*/}\r")
        a.ok("wait_text", pane=shell, needle="dir-alpha")
        a.type("exit\r")
        self.assertEqual(wait_switch(shell), fm)
        a.wait_fm(fm, panels=True, sides__0__shown=self.tree + "/alpha")

    def test_command_line_and_shell_follow_each_other(self):
        a = self.driver(["new", "-L", NAME, "-s", "sh"])
        fm = self.open_fm(a)
        ctl = self.control()
        weird = os.path.join(self.btree, WEIRD)
        # cd typed on the command line (the shell starts on first use)
        a.type("cd sp*\r")
        a.wait_fm(fm, sides__0__shown=s(weird), sides__0__rows="inside.txt")
        st = ctl.ok("fm-state", {"pane": fm})
        pid = st["shell"]["pid"]
        self.pane_pids.append(pid)
        self.assertEqual(os.readlink(b"/proc/%d/cwd" % pid), weird)
        # a panel move: the shell follows (quoted cd typed into an empty line)
        a.keys("CTRL_PGUP")
        a.wait_fm(fm, sides__0__shown=self.tree, sides__0__cursor=s(WEIRD))
        self.wait_cwd(a, pid, self.btree)
        a.keys("ENTER")                             # back into the weird one from the panel
        a.wait_fm(fm, sides__0__shown=s(weird))
        self.wait_cwd(a, pid, weird)
        # Ctrl+O: the shell full size, and back
        a.keys("CTRL_O")
        a.wait_fm(fm, panels=False)
        a.type("echo shell-$((20+22))\r")
        a.ok("wait_text", pane=fm, needle="shell-42")
        a.keys("CTRL_O")
        a.wait_fm(fm, panels=True)
        self.assertTrue(ctl.ok("fm-state", {"pane": fm})["model"]["panels"])
        # Ctrl+F puts the quoted path on the command line
        a.keys("HOME", "CTRL_PGUP")
        a.wait_fm(fm, sides__0__shown=self.tree)
        self.wait_cwd(a, pid, self.btree)
        a.type("cd ")
        a.keys("ALT_s")
        a.wait_fm(fm, sides__0__cursor=s(WEIRD))
        a.keys("ESCAPE", "CTRL_F", "ENTER")
        a.wait_fm(fm, sides__0__shown=s(weird))
        self.assertEqual(os.readlink(b"/proc/%d/cwd" % pid), weird)

    def wait_cwd(self, drv, pid, want):
        end = time.monotonic() + TIMEOUT
        while os.readlink(b"/proc/%d/cwd" % pid) != want:
            if time.monotonic() > end:
                self.fail("shell cwd %r, not %r" % (os.readlink(b"/proc/%d/cwd" % pid), want))
            drv.call("wait_frame", timeout=0.2)


if __name__ == "__main__":
    unittest.main()
