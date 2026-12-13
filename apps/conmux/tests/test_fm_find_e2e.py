"""F7.1 end to end on Linux: a real server and job host, a headless client.
Alt+F7 asks for masks and text, the ``find`` job walks the tree in the job
host, the results are a panel (rows fetched as the job reports them), F5 on
a selected result copies it to the other panel, Enter goes to the file's
folder with the cursor on it; a find in a tree with an odd file name works;
with the list open and nothing running neither the client nor the daemon
nor the job host uses CPU."""
import os
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import FmDriver, pause
from tests.test_mvp import TIMEOUT

NAME = "fmfind"
SIZE = (120, 40)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class FindEndToEnd(unittest.TestCase):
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
        for d in ("src/a", "src/b/deep", "dst"):
            os.makedirs(os.path.join(self.tree, d))
        for rel, data in (("src/a/one.txt", b"first\nthe needle here\n"),
                          ("src/a/two.log", b"needle in a log\n"),
                          ("src/b/three.txt", b"nothing\n"),
                          ("src/b/deep/four.txt", b"NEEDLE deep\n"),
                          ("src/top.txt", b"needle top\n")):
            with open(os.path.join(self.tree, rel), "wb") as f:
                f.write(data)
        with open(os.path.join(self.btree, b"src", b"od\xffd name.txt"), "wb") as f:
            f.write(b"needle odd\n")
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)     # the hosts first, then the servers, the panes

    def driver(self):
        d = FmDriver(self.env, ["new", "-L", NAME, "-s", "find"], SIZE, self.cenv, self.tree)
        self.addCleanup(d.close)
        return d

    def test_find_results_panel(self):
        a = self.driver()
        a.ok("wait_panes", count=1)
        a.keys("CTRL_B", "f")
        end = time.monotonic() + TIMEOUT
        while not a.fm()["panes"]:
            self.assertLess(time.monotonic(), end)
            a.call("wait_frame", timeout=0.5)
        fm = int(list(a.fm()["panes"])[0])
        a.wait_fm(fm, sides__0__path=self.tree, sides__0__rows="src", inflight=0)
        a.keys("ALT_s")
        a.wait_fm(fm, sides__0__cursor="src", sides__0__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__0__shown=self.tree + "/src", sides__0__rows="top.txt")
        a.keys("TAB", "ALT_d")
        a.wait_fm(fm, sides__1__cursor="dst", sides__1__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__1__shown=self.tree + "/dst")
        a.keys("TAB")
        a.wait_fm(fm, active=0)

        # ---- Alt+F7: *.txt containing "needle"
        a.keys("ALT_F7")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("BACKSPACE", *list("*.txt"), "TAB", *list("needle"), "ENTER")
        a.wait_fm(fm, sides__0__results=True, sides__0__total=4,
                  sides__0__rows="b/deep/four.txt")
        d = a.fm()["panes"][str(fm)]["sides"][0]
        rows = [r for r in d["rows"] if r]
        self.assertEqual(len(rows), 4)
        self.assertNotIn("a/two.log", rows)             # not *.txt
        self.assertNotIn("b/three.txt", rows)           # no needle
        self.assertTrue(any("od\udcffd name.txt" == r for r in rows), rows)
        self.assertIn("Find: *.txt", d["title"])
        # the list is not the model's business
        model = a.fm()["panes"][str(fm)]["model"]
        self.assertEqual(model["sides"][0]["path"], self.tree + "/src")

        # ---- select one, F5: it goes to the other panel
        a.keys("ALT_t")
        a.wait_fm(fm, sides__0__cursor="top.txt", sides__0__resolving=False)
        a.keys("ESCAPE", "INSERT")
        a.wait_fm(fm, sides__0__sel=["top.txt"])
        a.keys("F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")
        a.ok("wait_jobs", expect={"states": ["done", "done"], "toast": "Copy done"})
        with open(os.path.join(self.tree, "dst", "top.txt"), "rb") as f:
            self.assertEqual(f.read(), b"needle top\n")

        # ---- Enter on a result goes to its folder with the cursor on it
        a.keys("HOME")
        a.wait_fm(fm, sides__0__cursor="a/one.txt", sides__0__resolving=False)
        a.keys("ENTER")
        a.wait_fm(fm, sides__0__results=False, sides__0__shown=self.tree + "/src/a",
                  sides__0__cursor="one.txt")

        # ---- idle with the (finished) job and no list: no CPU
        ctl = support.RawClient(self.env.socket(NAME))
        self.addCleanup(ctl.close)
        ctl.hello(mode="control")
        host = ctl.ok("job-status")
        daemon = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)[0]
        pids = (a.pid, daemon, host["pid"])
        pause(0.5)
        t0 = [support.proc_cpu_ticks(p) for p in pids]
        pause(2.0)
        t1 = [support.proc_cpu_ticks(p) for p in pids]
        sys.stderr.write("[idle 2 s after a find: client, daemon, job host ticks %s] "
                         % [y - x for x, y in zip(t0, t1)])
        for x, y in zip(t0, t1):
            self.assertLessEqual(y - x, 2)


if __name__ == "__main__":
    unittest.main()
