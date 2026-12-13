"""F3.3 end to end on Linux: the real daemon, the real job host, headless
client processes (``tests/mvp_client.py``). Files are selected in the left
panel, F5 starts a copy, a conflict question pops up and is answered, the
right panel shows the copies and the selection is gone; a larger copy under
a bandwidth limit goes on while the client is detached, a new client shows
it running and then finished (jobs panel, toast); F8 moves a file to the
trash. With the jobs panel open and no job running neither the client nor
the daemon nor the job host uses CPU.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started."""
import hashlib
import os
import select
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import FmDriver, pause
from tests.test_mvp import TIMEOUT, alive

NAME = "fmjobs"
SIZE = (120, 40)
BIG = 6 << 20


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


@unittest.skipUnless(LINUX, "conmux is Linux only")
class JobsEndToEnd(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        root = self.env.root
        self.home = os.path.join(root, "home")
        os.mkdir(self.home, 0o700)
        os.mkdir(os.path.join(root, "config"), 0o700)
        os.mkdir(os.path.join(root, "data"), 0o700)
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=os.path.join(root, "config"),
                                      XDG_DATA_HOME=os.path.join(root, "data"),
                                      PS1="$ ", ENV="", CONUI_NO_BELL="1", LANG="C.UTF-8")
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV"):
            self.cenv.pop(k, None)
        self.tree = os.path.join(root, "tree")
        self.src = os.path.join(self.tree, "src")
        self.dst = os.path.join(self.tree, "dst")
        for d in (self.tree, self.src, self.dst):
            os.mkdir(d)
        self.write(self.src, "a.txt", b"A" * 10)
        self.write(self.src, "b.txt", b"new content\n")
        self.write(self.src, "big.bin", os.urandom(BIG))
        self.write(self.dst, "b.txt", b"old\n")
        self.addCleanup(self._stop_everything)

    @staticmethod
    def write(d, name, data):
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)

    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)     # the hosts first, then the servers, the panes

    def driver(self, args, size=SIZE):
        d = FmDriver(self.env, args, size, self.cenv, self.tree)
        self.addCleanup(d.close)
        return d

    def control(self):
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def fm_pane(self, a):
        end = time.monotonic() + TIMEOUT
        while True:
            panes = a.fm()["panes"]
            if panes:
                return int(list(panes)[0])
            if time.monotonic() > end:
                self.fail("no file-manager pane")
            a.call("wait_frame", timeout=0.5)

    def test_copy_question_detach_reattach_and_delete(self):
        a = self.driver(["new", "-L", NAME, "-s", "jobs"])
        a.ok("wait_panes", count=1)
        a.keys("CTRL_B", "f")
        fm = self.fm_pane(a)
        a.wait_fm(fm, sides__0__path=self.tree, sides__0__rows="src", inflight=0)
        # left: src, right: dst
        a.keys("ALT_s")
        a.wait_fm(fm, sides__0__cursor="src", sides__0__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__0__shown=self.src, sides__0__rows="big.bin")
        a.keys("TAB", "ALT_d")
        a.wait_fm(fm, sides__1__cursor="dst", sides__1__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__1__shown=self.dst, sides__1__rows="b.txt")
        a.keys("TAB")
        a.wait_fm(fm, active=0)

        # ---- select a.txt and b.txt, F5: the target is the other panel
        a.keys("DOWN", "INSERT", "INSERT")
        a.wait_fm(fm, sides__0__sel=["a.txt", "b.txt"])
        a.keys("F5")
        a.ok("wait_jobs", expect={"overlay": True})         # the copy dialog
        a.keys("ENTER")
        # b.txt exists in dst: the job asks; the dialog pops up for the client that started it
        a.ok("wait_jobs", expect={"state": "waiting", "overlay": True})
        a.keys("ENTER")                                     # the first answer: overwrite
        a.ok("wait_jobs", expect={"states": ["done"], "toast": "Copy done"})
        a.wait_fm(fm, sides__1__rows="a.txt", sides__0__sel=[])
        self.assertEqual(sha(os.path.join(self.dst, "b.txt")), sha(os.path.join(self.src, "b.txt")))
        with open(os.path.join(self.dst, "a.txt"), "rb") as f:
            self.assertEqual(f.read(), b"A" * 10)
        a.ok("wait_jobs", expect={"watching": False})

        # ---- a larger copy under a bandwidth limit, the client detaches meanwhile
        a.keys("ALT_b")
        a.wait_fm(fm, sides__0__cursor="big.bin", sides__0__resolving=False)
        a.keys("ESCAPE")
        a.keys("F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("TAB", "TAB", "TAB", "TAB", "BACKSPACE", "1", "M", "ENTER")
        a.ok("wait_jobs", expect={"states": ["done", "running"]})
        self.assertFalse(os.path.exists(os.path.join(self.dst, "big.bin")))
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)

        b = self.driver(["attach", "-L", NAME, "-t", "jobs"])
        b.wait_fm(fm, sides__0__shown=self.src)
        # the new client finds the running job by itself (and will toast when it ends) ...
        b.ok("wait_jobs", expect={"state": "running"})
        b.keys("ALT_F11")                                   # ... and the panel shows it
        b.ok("wait_jobs", expect={"panel": True, "line": "big.bin"})
        d = b.call("jobs")
        running = [j for j in d["jobs"].values() if j["state"] == "running"]
        self.assertEqual(len(running), 1)
        self.assertEqual(running[0]["op"], "copy")
        b.ok("wait_jobs", expect={"states": ["done", "done"], "toast": "Copy done"})
        b.ok("wait_jobs", expect={"line": "done"})
        self.assertEqual(sha(os.path.join(self.dst, "big.bin")), sha(os.path.join(self.src, "big.bin")))

        # ---- idle with the panel open and nothing running: 0 CPU everywhere
        ctl = self.control()
        host = ctl.ok("job-status")
        daemon = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)[0]
        pids = (b.pid, daemon, host["pid"])
        pause(0.5)
        t0 = [support.proc_cpu_ticks(p) for p in pids]
        pause(2.0)
        t1 = [support.proc_cpu_ticks(p) for p in pids]
        sys.stderr.write("[idle 2 s with the jobs panel open: client, daemon, job host ticks %s] "
                         % [y - x for x, y in zip(t0, t1)])
        for x, y in zip(t0, t1):
            self.assertLessEqual(y - x, 2)
        b.keys("ESCAPE")
        b.ok("wait_jobs", expect={"panel": False, "watching": False})

        # ---- F8: to the trash
        b.keys("HOME", "DOWN")
        b.wait_fm(fm, sides__0__cursor="a.txt", sides__0__resolving=False)
        b.keys("F8")
        b.ok("wait_jobs", expect={"overlay": True})
        b.keys("ENTER")
        b.ok("wait_jobs", expect={"toast": "Delete done"})
        self.assertFalse(os.path.exists(os.path.join(self.src, "a.txt")))
        trash = os.path.join(self.env.root, "data", "Trash", "files", "a.txt")
        self.assertTrue(os.path.exists(trash), "a.txt is not in the trash")
        self.assertTrue(alive(b.pid))


if __name__ == "__main__":
    unittest.main()
