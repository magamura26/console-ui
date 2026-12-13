"""X9.2: ``conmux upgrade``, the server execs itself and keeps everything.

vim, top and a shell with 5 000 lines of history in three panes; after
``conmux upgrade`` the server has the same pid (exec), every pane process
has its pid, the attached client was not disconnected and got one full
frame per pane, the grids (cells, styles, cursor) and the history are
equal, typing works; no fd of the server or the host stays inheritable and
a pane started after the upgrade holds nothing but its terminal; output of
a pane that floods during the upgrade is all there, in order."""
import hashlib
import os
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from tests.test_ptyhost import LIST_FDS, leaky, pane_fds

SIZE = (160, 50)
#: lines "i md5(i)" for i in 1..n, in bursts of 5000 lines 20 ms apart (a
#: flood that lasts through the upgrade, and history that does not compress
#: much: a part of it goes to the spill files on disk)
BURSTS = ("import hashlib, sys, time\n"
          "n = %d\n"
          "def line(i): return '%%d %%s\\n' %% (i, hashlib.md5(b'%%d' %% i).hexdigest())\n"
          "for a in range(1, n + 1, 5000):\n"
          "    sys.stdout.write(''.join(line(i) for i in range(a, min(n, a + 4999) + 1)))\n"
          "    sys.stdout.flush()\n"
          "    time.sleep(0.02)\n"
          "print('bursts-done')\n"
          "time.sleep(300)\n")


def cells(m):
    """A mirror's grid with styles resolved: comparable across tables."""
    return [[(g, m.styles[s]) for g, s in zip(r[0][:m.cols], r[1][:m.cols])] for r in m.rows]


@unittest.skipUnless(LINUX, "Linux only")
class Upgrade(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "up", extra_env={
            "SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "", "LANG": "C.UTF-8"})
        self.addCleanup(self.srv.stop)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=SIZE)
        self.ctl = support.RawClient(self.srv.socket)
        self.addCleanup(self.ctl.close)
        self.ctl.hello(mode="control")

    def upgrade(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", "up"],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        self.assertTrue(r.stdout.startswith("upgraded: server pid %d," % self.srv.pid), r.stdout)
        return float(r.stdout.rsplit(",", 1)[1].split()[0])

    def settle(self, panes):
        """Every mirror equals the server's screen."""
        c = self.c

        def same():
            for p in panes:
                if p not in c.mirrors or not c.mirrors[p].valid:
                    return False
                cap = self.ctl.ok("capture-pane", {"pane": p})
                if c.text(p) != cap["lines"] or list(c.mirrors[p].cursor[:2]) != cap["cursor"]:
                    return False
            return True
        c.wait(same, what="settled mirrors")

    def hstats(self):
        """History tiers per pane (lines and blocks; ``warm_bytes`` is a
        size estimate of Python objects, not content)."""
        out = {}
        for x in self.ctl.ok("stats")["panes"]:
            h = dict(x["history"])
            h.pop("warm_bytes", None)
            out[x["id"]] = h
        return out

    def history(self, p):
        cap = self.ctl.ok("capture-pane", {"pane": p})
        return self.ctl.ok("copy-range", {"pane": p, "line0": 0, "line1": cap["top"] + 49,
                                          "lines": True})["text"]

    def test_upgrade_keeps_panes_clients_screens_and_history(self):
        c = self.c
        root = self.env.root
        with open(os.path.join(root, "notes.txt"), "w") as f:
            f.write("".join("note %d\n" % i for i in range(1, 30)))
        shell = c.ok("new", spawn(self.env, command=["sh"]))["pane"]
        vim = c.ok("split", spawn(self.env, dir="h", command=[
            "vim", "-u", "NONE", "-N", "-n", os.path.join(root, "notes.txt")]))["pane"]
        top = c.ok("split", spawn(self.env, dir="v", command=["top", "-d", "60"]))["pane"]
        panes = [shell, vim, top]
        c.type(shell, 'i=0; while [ $i -lt 5000 ]; do i=$((i+1)); '
                      'printf "history line %d \\033[1;3%dmcolour\\033[0m\\n" $i $((i%7+1)); done\r')
        c.wait_text(shell, "history line 5000", timeout=60)
        c.wait_text(vim, "note 1")
        c.type(vim, "Ggg")              # to the end and back: vim has drawn and is idle
        c.wait_text(top, "PID")
        c.drain(quiet=1.0, limit=10)
        self.settle(panes)
        before = dict((p, (cells(c.mirrors[p]), c.mirrors[p].cursor)) for p in panes)
        caps = dict((p, self.ctl.ok("capture-pane", {"pane": p})) for p in panes)
        hist = self.history(shell)
        self.assertIn("history line 1 colour", hist)
        self.assertIn("history line 5000 colour", hist)
        pids = dict((x["id"], x["pid"]) for x in self.ctl.ok("list-panes", {"all": True})["panes"])
        stats = self.hstats()
        host = self.ctl.ok("pty-host")["pid"]
        mark = len(c.frames)

        secs = self.upgrade()
        sys.stderr.write("\n[upgrade with 3 panes (5000 history lines): %.3f s from the "
                         "request to the new server's reply] " % secs)
        # the attached client: never disconnected, one full frame per pane
        c.wait(lambda: set(f[0] for f in c.frames[mark:] if f[4]) >= set(panes),
               what="full frames after the upgrade")
        self.assertFalse(c.closed)
        self.assertIsNone(c.error)
        self.settle(panes)
        for p in panes:
            self.assertEqual(cells(c.mirrors[p]), before[p][0], "grid of pane %d" % p)
            self.assertEqual(c.mirrors[p].cursor, before[p][1], "cursor of pane %d" % p)
            self.assertEqual(self.ctl.ok("capture-pane", {"pane": p}), caps[p])
        self.assertEqual(self.history(shell), hist)
        self.assertEqual(self.hstats(), stats)
        self.assertEqual(dict((x["id"], x["pid"]) for x in
                              self.ctl.ok("list-panes", {"all": True})["panes"]), pids)
        for pid in pids.values():
            self.assertEqual(support.wait_exit(pid, 0), False, pid)    # alive
        self.assertEqual(self.ctl.ok("stats")["pid"], self.srv.pid)
        self.assertEqual(self.ctl.ok("pty-host")["pid"], host)
        self.assertTrue(self.srv.alive())
        # still a working session
        c.type(shell, "echo after-$((6*7))\r")
        c.wait_text(shell, "after-42")
        c.type(vim, "ithe new server")
        c.key(vim, "ESCAPE")
        c.wait_text(vim, "the new server")
        # fds: nothing inheritable is left, a new pane holds only its terminal
        self.assertEqual(leaky(self.srv.pid), {})
        self.assertEqual(leaky(host), {})
        new = c.ok("split", spawn(self.env, command=[sys.executable, "-c", LIST_FDS],
                                  pane=shell))["pane"]
        fds = pane_fds(c, new)
        for fd, target in fds.items():
            self.assertNotIn("memfd:", target, fds)
            self.assertNotIn("socket:", target, fds)
        self.assertLessEqual(max(fds), 3, fds)

    def test_upgrade_during_a_flood_loses_nothing(self):
        c = self.c
        n = 400000
        p = c.ok("new", spawn(self.env, command=[sys.executable, "-c", BURSTS % n]))["pane"]
        c.wait(lambda: self.ctl.ok("stats")["flood_switches"] >= 1, what="flood mode")

        def spilled():
            sp = [x["spill"] for x in self.ctl.ok("stats")["panes"] if x["id"] == p][0]
            return sp["lines"] if sp else 0
        c.wait(lambda: spilled() > 0, what="history on disk")   # the upgrade reopens the files
        res = self.ctl.ok("upgrade")            # the REPLY comes from the new server
        self.assertEqual(res["pid"], self.srv.pid)
        cap = self.ctl.ok("capture-pane", {"pane": p})
        self.assertNotIn("bursts-done", "\n".join(cap["lines"]))   # it ran through the upgrade
        c.wait_text(p, "bursts-done", timeout=120)
        self.assertFalse(c.closed)
        cap = self.ctl.ok("capture-pane", {"pane": p})
        lines = []
        end = cap["top"] + 50
        for a in range(0, end, 20000):
            text = self.ctl.ok("copy-range", {"pane": p, "line0": a,
                                              "line1": min(end, a + 20000) - 1,
                                              "lines": True})["text"]
            lines.extend(x for x in text.split("\n") if x[:1].isdigit())
        want = ["%d %s" % (i, hashlib.md5(b"%d" % i).hexdigest()) for i in range(1, n + 1)]
        self.assertEqual(len(lines), n)
        self.assertTrue(lines == want, "history differs")
        sys.stderr.write("\n[flood through an upgrade: %d lines, %d of them in spill files] "
                         % (n, spilled()))

    def test_upgrade_twice_and_a_new_client(self):
        c = self.c
        p = c.ok("new", spawn(self.env, command=["cat"]))["pane"]
        c.type(p, "one\r")
        c.wait_text(p, "one\none")
        self.upgrade()
        self.upgrade()
        c.type(p, "two\r")
        c.wait_text(p, "two\ntwo")
        d = support.RawClient(self.srv.socket)
        self.addCleanup(d.close)
        d.hello(size=(80, 25))
        d.wait_text(p, "two\ntwo")
        self.assertIn("one", d.screen(p))


@unittest.skipUnless(LINUX, "Linux only")
class UpgradeWithoutHost(unittest.TestCase):
    def test_refused_without_the_host(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        srv = support.ServerProc(env, "nh", extra_env={"CONMUX_PTY_HOST": "off"})
        self.addCleanup(srv.stop)
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(mode="control")
        ok, res = c.command("upgrade")
        self.assertFalse(ok)
        self.assertIn("PTY host", res["message"])
        self.assertTrue(srv.alive())


if __name__ == "__main__":
    unittest.main()
