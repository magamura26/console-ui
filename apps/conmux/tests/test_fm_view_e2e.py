"""F4.1 end to end on Linux: the real command line entry points, the real
daemon, headless client processes (``tests/mvp_client.py``).

A 10 GB sparse file (under /tmp) opens in the viewer by F3 with one or two
64 KiB blocks on the socket and shows its end after End with a few more
(the FS byte count and the time to the first screen are printed raw and
the bytes asserted); a growing file is followed (``f``); the quick view
(Ctrl+Q) follows the cursor; after scrolling, a detach and an attach from a
new client process show the same file at the same offset; client and
daemon stay idle (no CPU) with the viewer open.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started."""
import os
import signal
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import FmDriver, pause
from tests.test_mvp import TIMEOUT, alive

if LINUX:
    from conmux import client_view as CV

NAME = "fmv"
SIZE = (120, 40)
HUGE = 10 * (1 << 30)


class VDriver(FmDriver):
    def fmv(self):
        return self.call("fmv")

    def pane_fmv(self, pane):
        return self.fmv()["panes"][str(pane)]


class FmE2E(unittest.TestCase):
    """A temp env, a tree under it and helpers to drive clients (no tests
    of its own)."""

    name = NAME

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
        os.mkdir(self.tree)
        os.mkdir(os.path.join(self.tree, "d1"))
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

    def write(self, name, data):
        path = os.path.join(self.tree, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def driver(self, args, size=SIZE):
        d = VDriver(self.env, args, size, self.cenv, self.tree)
        self.addCleanup(d.close)
        return d

    def control(self):
        c = support.RawClient(self.env.socket(self.name))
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
        a.wait_fm(fm, sides__0__shown=self.tree, sides__0__rows="d1", inflight=0)
        return fm

    def cursor_to(self, a, fm, name):
        """Quick search to ``name`` in the left panel."""
        a.keys("ALT_" + name[0])
        for ch in name[1:]:
            a.keys(ch)
        a.wait_fm(fm, sides__0__cursor=name)
        a.keys("ESCAPE")
        a.wait_fm(fm, sides__0__cursor=name, sides__0__resolving=False)

    def wait_model(self, ctl, fm, pred, what):
        end = time.monotonic() + TIMEOUT
        while True:
            m = ctl.ok("fm-state", {"pane": fm})["model"]
            if pred(m):
                return m
            if time.monotonic() > end:
                self.fail("model never had %s: %r" % (what, m))
            pause(0.05)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class ViewerEndToEnd(FmE2E):
    def test_huge_sparse_file_follow_quick_view_reattach(self):
        huge = os.path.join(self.tree, "huge.bin")
        with open(huge, "wb") as f:
            f.write(b"HEAD of the huge file\n")
            f.seek(HUGE - 64)
            f.write(b"\nTAIL of the huge file\n".rjust(64, b"\n"))
        self.write("a.txt", b"alpha content\n" * 3)
        self.write("b.txt", b"bravo content\n" * 3)
        notes = "".join("note line %05d\n" % i for i in range(3000)).encode()
        self.write("notes.txt", notes)
        grow = self.write("growing.log", b"".join(b"log line %d\n" % i for i in range(10)))
        a = self.driver(["new", "-L", NAME, "-s", "work"])
        fm = self.open_fm(a)
        ctl = self.control()

        # ---- 10 GB sparse: one or two blocks for the first screen
        self.cursor_to(a, fm, "huge.bin")
        b0 = a.fmv()["fs_bytes"]
        t0 = time.monotonic()
        a.keys("F3")
        a.ok("wait_fmv", pane=fm, expect={"viewer.text": "HEAD of the huge file",
                                         "viewer.pending": False, "viewer.size": HUGE})
        t_first = time.monotonic() - t0
        d = a.fmv()["panes"][str(fm)]["viewer"]
        first_bytes = a.fmv()["fs_bytes"] - b0
        a.keys("END")
        a.ok("wait_fmv", pane=fm, expect={"viewer.text": "TAIL of the huge file",
                                         "viewer.pending": False})
        d2 = a.fmv()["panes"][str(fm)]["viewer"]
        end_bytes = a.fmv()["fs_bytes"] - b0
        sys.stderr.write("[10 GB sparse: first screen %.1f ms, %d FS bytes on the socket "
                         "(%d of file data, %d FS_READs); after End %d FS bytes "
                         "(%d of data, %d FS_READs); block %d] "
                         % (t_first * 1000, first_bytes, d["data_bytes"], d["requests"],
                            end_bytes, d2["data_bytes"], d2["requests"], CV.BLOCK))
        self.assertLessEqual(d["data_bytes"], 2 * CV.BLOCK)
        self.assertLessEqual(first_bytes, 2 * CV.BLOCK + 4096)
        self.assertLessEqual(d2["data_bytes"], 5 * CV.BLOCK)
        self.assertLessEqual(end_bytes, 5 * CV.BLOCK + 8192)
        m = self.wait_model(ctl, fm, lambda m: m.get("viewer") is not None, "a viewer")
        self.assertEqual(m["viewer"]["path"], huge)
        a.keys("F10")
        a.ok("wait_fmv", pane=fm, expect={"viewer": None})

        # ---- follow a growing file
        self.cursor_to(a, fm, "growing.log")
        a.keys("F3")
        a.ok("wait_fmv", pane=fm, expect={"viewer.text": "log line 9"})
        a.keys("f")
        a.ok("wait_fmv", pane=fm, expect={"viewer.follow": True})
        for k in range(3):
            with open(grow, "ab") as f:
                f.write(b"".join(b"appended %d.%d\n" % (k, i) for i in range(100)))
            a.ok("wait_fmv", pane=fm, expect={"viewer.text": "appended %d.99" % k})
        a.keys("ESCAPE")
        a.ok("wait_fmv", pane=fm, expect={"viewer": None})

        # ---- the quick view follows the cursor
        self.cursor_to(a, fm, "a.txt")
        a.keys("CTRL_Q")
        a.ok("wait_fmv", pane=fm, expect={"quick.path": os.path.join(self.tree, "a.txt"),
                                         "quick.text": "alpha content"})
        a.keys("DOWN")
        a.ok("wait_fmv", pane=fm, expect={"quick.path": os.path.join(self.tree, "b.txt"),
                                         "quick.text": "bravo content"})
        self.wait_model(ctl, fm, lambda m: m.get("quick") is True, "the quick view on")
        a.keys("CTRL_Q")
        a.ok("wait_fmv", pane=fm, expect={"quick": None})

        # ---- scroll, detach, attach elsewhere: the same file at the same place
        self.cursor_to(a, fm, "notes.txt")
        a.keys("F3")
        a.ok("wait_fmv", pane=fm, expect={"viewer.text": "note line 00000"})
        a.keys("PGDN", "PGDN", "PGDN", "DOWN", "DOWN", "F2")
        a.ok("wait_fmv", pane=fm, expect={"viewer.wrap": False})
        top = a.fmv()["panes"][str(fm)]["viewer"]["top"]
        self.assertGreater(top, 0)
        line = notes[top:notes.index(b"\n", top)].decode()
        m = self.wait_model(ctl, fm, lambda m: (m.get("viewer") or {}).get("offset") == top,
                            "the viewer's offset")
        self.assertFalse(m["viewer"]["wrap"])

        # idle: no CPU with the viewer open
        daemon = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)[0]
        pause(0.5)
        c0 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        pause(2.0)
        c1 = (support.proc_cpu_ticks(a.pid), support.proc_cpu_ticks(daemon))
        sys.stderr.write("[idle 2 s with the viewer open: client %d ticks, daemon %d] "
                         % (c1[0] - c0[0], c1[1] - c0[1]))
        self.assertLessEqual(c1[0] - c0[0], 2)
        self.assertLessEqual(c1[1] - c0[1], 2)

        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        b = self.driver(["attach", "-L", NAME, "-t", "work"])
        b.ok("wait_fmv", pane=fm, expect={"viewer.path": os.path.join(self.tree, "notes.txt"),
                                         "viewer.top": top, "viewer.wrap": False,
                                         "viewer.text": line, "viewer.pending": False})
        rows = b.fmv()["panes"][str(fm)]["viewer"]["text"]
        self.assertTrue(rows[0].startswith(line), rows[:2])


if __name__ == "__main__":
    unittest.main()
