"""F7.4 to F7.7 end to end on Linux: a real server and job host, a headless
client. Folder sizes appear in the size column, checksums are written next to
the files and verified (and a changed file shows as a mismatch), compare
folders selects the differences in both panels, multi-rename renames through
the dialog, the hotlist and the user menu (its command line is typed into
the companion shell, not run), attributes change a mode, a symbolic link is
made, the info panel opens; at the end neither the client nor the daemon nor
the job host uses CPU."""
import hashlib
import json
import os
import stat
import sys
import time
import unittest

from tests import support
from tests.support import LINUX
from tests.test_fm_e2e import FmDriver, pause
from tests.test_mvp import TIMEOUT

NAME = "fmextras"
SIZE = (120, 40)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class ExtrasEndToEnd(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        root = self.env.root
        self.home = os.path.join(root, "home")
        os.mkdir(self.home, 0o700)
        self.config = os.path.join(root, "config")
        os.mkdir(self.config, 0o700)
        os.mkdir(os.path.join(self.config, "conmux"), 0o700)
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=self.config, PS1="$ ", ENV="",
                                      CONUI_NO_BELL="1", LANG="C.UTF-8")
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV"):
            self.cenv.pop(k, None)
        self.tree = os.path.join(root, "tree")
        self.src = os.path.join(self.tree, "src")
        self.dst = os.path.join(self.tree, "dst")
        for d in (self.src, self.dst, os.path.join(self.src, "sub")):
            os.makedirs(d)
        self.put(self.src, "a.txt", b"alpha\n")
        self.put(self.src, "b.txt", b"beta\n")
        self.put(self.src, "sub/big.bin", b"x" * 5000)
        self.put(self.src, "sub/small.bin", b"y" * 123)
        self.put(self.dst, "a.txt", b"alpha\n")
        os.utime(os.path.join(self.dst, "a.txt"), (1, 1))        # the same bytes, another time
        os.utime(os.path.join(self.src, "a.txt"), (1, 1))
        self.put(self.dst, "c.txt", b"only on the right\n")
        with open(os.path.join(self.config, "conmux", "usermenu.json"), "w") as f:
            json.dump({"version": 1, "items": [{"title": "Say", "hotkey": "s",
                                                "command": "echo hi !.! !/"}]}, f)
        os.chmod(os.path.join(self.config, "conmux", "usermenu.json"), 0o600)
        self.addCleanup(self._stop_everything)

    @staticmethod
    def put(d, rel, data):
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def _stop_everything(self):
        support.kill_conmux(self.env.runtime)     # the hosts first, then the servers, the panes

    def test_extras(self):
        a = FmDriver(self.env, ["new", "-L", NAME, "-s", "extras"], SIZE, self.cenv, self.tree)
        self.addCleanup(a.close)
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
        a.wait_fm(fm, sides__0__shown=self.src, sides__0__rows="b.txt")
        a.keys("TAB", "ALT_d")
        a.wait_fm(fm, sides__1__cursor="dst", sides__1__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__1__shown=self.dst, sides__1__rows="c.txt")
        a.keys("TAB")
        a.wait_fm(fm, active=0)

        # ---- F7.4: F3 on a folder shows its size in the size column
        a.keys("ALT_s")
        a.wait_fm(fm, sides__0__cursor="sub", sides__0__resolving=False)
        a.keys("ESCAPE", "F3")
        a.wait_fm(fm, sides__0__sizes__sub=5123)
        a.ok("wait_jobs", expect={"toast": "Folder sizes done"})

        # ---- F7.5: checksums of a.txt and b.txt written next to them, then verified
        a.keys("HOME", "DOWN", "DOWN", "INSERT", "INSERT")  # ".." -> sub -> a.txt, b.txt selected
        a.wait_fm(fm, sides__0__sel=["a.txt", "b.txt"])
        a.keys("CTRL_F9")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("TAB", " ", "ENTER")                               # write a file, default name
        a.wait_fm(fm, sides__0__results=True, sides__0__total=2)
        a.ok("wait_jobs", expect={"toast": "Checksum done"})
        sums = os.path.join(self.src, "SHA256SUMS")
        with open(sums) as f:
            lines = sorted(f.read().splitlines())
        want = sorted("%s  %s" % (hashlib.sha256(d).hexdigest(), n)
                      for n, d in (("a.txt", b"alpha\n"), ("b.txt", b"beta\n")))
        self.assertEqual(lines, want)
        a.keys("ESCAPE")                                          # back to the folder
        a.wait_fm(fm, sides__0__results=False, sides__0__shown=self.src, sides__0__rows="SHA256SUMS")
        a.keys("ALT_s", "ALT_h")                                  # quick search: SHA256SUMS
        a.wait_fm(fm, sides__0__cursor="SHA256SUMS", sides__0__resolving=False)
        a.keys("ESCAPE", "CTRL_F10")
        a.wait_fm(fm, sides__0__results=True, sides__0__total=2)
        a.ok("wait_jobs", expect={"toast": "Verify done"})
        jobs = a.call("jobs")["jobs"]
        self.assertEqual([j["errors"] for j in jobs.values() if j["op"] == "verify"], [0])
        a.keys("ESCAPE")
        a.wait_fm(fm, sides__0__results=False)
        self.put(self.src, "b.txt", b"BETA\n")                    # changes under the checksum
        a.keys("ALT_s", "ALT_h")
        a.wait_fm(fm, sides__0__cursor="SHA256SUMS", sides__0__resolving=False)
        a.keys("ESCAPE", "CTRL_F10")
        a.wait_fm(fm, sides__0__results=True, sides__0__total=2)
        a.ok("wait_jobs", expect={"toast": "Verify done"})
        msgs = [j["message"] for j in a.call("jobs")["jobs"].values() if j["op"] == "verify"]
        self.assertIn("1 mismatch", msgs)
        a.keys("ESCAPE")
        a.wait_fm(fm, sides__0__results=False)

        # ---- F7.2: compare the panels: SHA256SUMS, sub, b.txt differ from the right
        a.keys("ALT_F9")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")
        a.wait_fm(fm, sides__0__sel=["SHA256SUMS", "b.txt", "sub"], sides__1__sel=["c.txt"])

        # ---- F7.3: multi-rename the compare's selection (SHA256SUMS, b.txt, sub) by a mask
        a.keys("CTRL_F8")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")                                           # nothing would change: stays open
        a.keys("-", "x", "ENTER")                                 # mask "[N]-x"
        a.ok("wait_jobs", expect={"state": "done", "overlay": False})
        a.wait_fm(fm, sides__0__rows="sub-x", sides__0__sel=[])
        self.assertEqual(sorted(os.listdir(self.src)), ["SHA256SUMS-x", "a.txt", "b-x.txt", "sub-x"])
        with open(os.path.join(self.src, "b-x.txt"), "rb") as f:
            self.assertEqual(f.read(), b"BETA\n")

        # ---- F7.6: the hotlist (Ins adds the folder) and the user menu (typed, not run)
        a.keys("CTRL_D")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("INSERT", "ESCAPE")
        a.ok("wait_jobs", expect={"overlay": False})
        with open(os.path.join(self.config, "conmux", "hotlist.json")) as f:
            self.assertEqual(json.load(f)["entries"], [{"name": "src", "path": self.src}])
        a.keys("ALT_a")
        a.wait_fm(fm, sides__0__cursor="a.txt", sides__0__resolving=False)
        a.keys("ESCAPE", "F2")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("s")
        a.ok("wait_jobs", expect={"overlay": False})
        a.keys("CTRL_O")                                          # the shell full size
        a.wait_fm(fm, panels=False)
        a.ok("wait_text", pane=fm, needle="echo hi a.txt %s" % self.src)
        a.keys("CTRL_U")                                          # clear the line, never run
        a.keys("CTRL_O")
        a.wait_fm(fm, panels=True)

        # ---- F7.7: attributes (octal field), a symbolic link, the info panel
        a.keys("CTRL_A")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("TAB", "TAB", "TAB", "TAB", "BACKSPACE", "BACKSPACE", "BACKSPACE", "BACKSPACE",
               "0", "6", "0", "0", "ENTER")
        end = time.monotonic() + TIMEOUT
        while stat.S_IMODE(os.stat(os.path.join(self.src, "a.txt")).st_mode) != 0o600:
            self.assertLess(time.monotonic(), end, "a.txt did not become 0600")
            a.call("wait_frame", timeout=0.3)
        a.keys("ALT_F6")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys(".", "l", "n", "k", "ENTER")                       # link: dst/a.txt.lnk -> src/a.txt
        a.ok("wait_jobs", expect={"overlay": False})
        link = os.path.join(self.dst, "a.txt.lnk")
        end = time.monotonic() + TIMEOUT
        while not os.path.islink(link):
            self.assertLess(time.monotonic(), end, "no link made")
            a.call("wait_frame", timeout=0.3)
        self.assertEqual(os.readlink(link), os.path.join(self.src, "a.txt"))
        a.keys("CTRL_L")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ESCAPE")
        a.ok("wait_jobs", expect={"overlay": False})

        # ---- idle: no CPU anywhere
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
        sys.stderr.write("[idle 2 s after the extras: client, daemon, job host ticks %s] "
                         % [y - x for x, y in zip(t0, t1)])
        for x, y in zip(t0, t1):
            self.assertLessEqual(y - x, 2)


if __name__ == "__main__":
    unittest.main()
