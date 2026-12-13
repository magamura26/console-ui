"""X5.1, the MVP end to end on Linux: the real command line entry points,
the real daemon, a headless client process.

``conmux new`` (``tests/mvp_client.py``: ``conmux.cli.main`` with the client
app on a PipeTransport) starts the daemon through ``server.start``; the
client splits the window into 3 panes by its prefix keys and runs a shell
loop printing numbered lines, ``vim`` on a file with typed text and
``less`` on a generated file. Then: detach; the daemon and the three
programs are still alive; a NEW client process attaches and every pane's
grid equals, cell for cell and cursor included, the grid the first client
had before the detach; keys typed into each pane after the reattach echo; a
second client of another size attaches while the first is attached (the
panes follow the newest client, the first is letterboxed and keeps getting
frames); ``conmux kill-server`` ends the daemon, every pane process and both
clients, and leaves no socket.

Every wait goes through ``select`` with a deadline; nothing sleeps. Cleanup
stops only what this test started: its client processes, the daemon it
started (found by its private XDG_RUNTIME_DIR) and the pane processes that
daemon spawned (recorded from list-panes).
"""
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

HERE = os.path.dirname(os.path.abspath(__file__))
DRIVER = os.path.join(HERE, "mvp_client.py")
TIMEOUT = 20.0
NAME = "mvp"
SIZE = (120, 40)
OTHER = (90, 28)


class Driver(object):
    """One ``mvp_client.py`` process: ``conmux new`` or ``conmux attach``."""

    def __init__(self, env, args, size, extra_env):
        self.proc = subprocess.Popen(
            [sys.executable, DRIVER, str(size[0]), str(size[1])] + list(args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=extra_env, cwd=env.root)
        self.pid = self.proc.pid
        self._buf = b""
        self.exit = None
        first = self.read()
        if "started" not in first:
            raise AssertionError("client did not start: %r" % first)

    def read(self, timeout=TIMEOUT):
        end = time.monotonic() + timeout
        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise AssertionError("client process did not answer")
            d = os.read(fd, 1 << 20)
            if not d:
                raise AssertionError("client process ended: %s" % self.stderr())
            self._buf += d
        line, self._buf = self._buf.split(b"\n", 1)
        obj = json.loads(line)
        if "exit" in obj:
            self.exit = obj
        return obj

    def stderr(self):
        try:
            self.proc.wait(TIMEOUT)
            return self.proc.stderr.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            return "(%s)" % e

    def call(self, op, timeout=TIMEOUT, **args):
        args["op"] = op
        args.setdefault("timeout", timeout)
        self.proc.stdin.write((json.dumps(args) + "\n").encode())
        self.proc.stdin.flush()
        return self.read(timeout + 5)

    def ok(self, op, **args):
        r = self.call(op, **args)
        if not r.get("ok"):
            raise AssertionError("%s %r failed: %s" % (op, args, json.dumps(r)[:4000]))
        return r

    def keys(self, *keys):
        self.ok("keys", keys=list(keys))

    def type(self, text):
        self.keys(*["ENTER" if ch == "\r" else ch for ch in text])

    def wait_exit(self, timeout=TIMEOUT):
        """The last line (``{"exit": ...}``) and the process gone."""
        while self.exit is None:
            self.read(timeout)
        self.proc.wait(timeout)
        return self.exit

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(TIMEOUT)
        for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except OSError:
                pass


def children(pid):
    """(pid, comm) of the processes whose parent is ``pid``."""
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                st = f.read()
        except OSError:
            continue
        comm = st[st.index("(") + 1:st.rindex(")")]
        ppid = int(st[st.rindex(")") + 2:].split()[1])
        if ppid == pid:
            out.append((int(d), comm))
    return out


def ppid(pid):
    with open("/proc/%d/stat" % pid) as f:
        st = f.read()
    return int(st[st.rindex(")") + 2:].split()[1])


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            st = f.read()
    except OSError:
        return False
    return st[st.rindex(")") + 2] != "Z"


@unittest.skipUnless(LINUX, "conmux is Linux only")
class MvpEndToEnd(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        os.mkdir(os.path.join(self.env.root, "config"), 0o700)
        # a plain POSIX shell with a known prompt and no profile of the user
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=os.path.join(self.env.root, "config"),
                                      PS1="$ ", ENV="", CONUI_NO_BELL="1", LANG="C.UTF-8")
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV"):
            self.cenv.pop(k, None)
        self.pane_pids = []
        self.addCleanup(self._stop_everything)

    def _stop_everything(self):
        """Only what this test started: the daemon and its PTY host on its
        private runtime dir, then the pane processes recorded from
        list-panes."""
        support.kill_conmux(self.env.runtime)
        for pid in self.pane_pids:
            if alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def driver(self, args, size):
        d = Driver(self.env, args, size, self.cenv)
        self.addCleanup(d.close)
        return d

    def control(self):
        c = support.RawClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def settled(self, drv, ctl, panes):
        """Wait until the client's mirror of every pane equals the server's
        screen (capture-pane), then return the client's dump."""
        end = time.monotonic() + TIMEOUT
        while True:
            dump = drv.call("dump")
            same = True
            for p in panes:
                cap = ctl.ok("capture-pane", {"pane": p})
                m = dump["panes"].get(str(p))
                if (m is None or not m["valid"]
                        or ["".join(g).rstrip() for g, _s in m["rows"]] != cap["lines"]
                        or m["cursor"][:2] != cap["cursor"]):
                    same = False
                    break
            if same:
                return dump
            if time.monotonic() > end:
                self.fail("client and server never agreed on pane %d" % p)
            drv.call("wait_frame", timeout=0.5)     # the next frame, or half a second

    def test_mvp(self):
        root = self.env.root
        with open(os.path.join(root, "nums.txt"), "w") as f:
            for i in range(1, 501):
                f.write("number %d of the generated file\n" % i)

        # ---- conmux new: the daemon starts, one pane with a shell
        a = self.driver(["new", "-L", NAME, "-s", "work"], SIZE)
        a.ok("wait_panes", count=1)
        dump = a.call("dump")
        self.assertEqual(dump["layout"]["session"], "work")
        self.assertEqual(dump["layout"]["size"], [SIZE[0], SIZE[1] - 1])
        p_shell = dump["layout"]["active"]
        daemons = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)
        self.assertEqual(len(daemons), 1, daemons)
        daemon = daemons[0]
        self.assertNotEqual(os.getsid(daemon), os.getsid(0))      # a daemon: its own session
        hosts = support.host_pids(self.env.runtime)               # X9: the panes' PTY host
        self.assertEqual(len(hosts), 1, hosts)
        a.ok("wait_text", pane=p_shell, needle="$")

        # ---- split into 3 panes by the prefix keys: A | (B over C)
        a.keys("CTRL_B", "%")
        a.ok("wait_panes", count=2)
        p_vim = a.call("dump")["layout"]["active"]
        a.keys("CTRL_B", '"')
        a.ok("wait_panes", count=3)
        dump = a.call("dump")
        p_less = dump["layout"]["active"]
        panes = [p_shell, p_vim, p_less]
        self.assertEqual(len(set(panes)), 3)
        rects = dump["layout"]["rects"]
        self.assertLess(rects[str(p_shell)][0], rects[str(p_vim)][0])     # side by side
        self.assertLess(rects[str(p_vim)][1], rects[str(p_less)][1])      # one over the other

        # ---- a different program in each pane
        a.ok("select", pane=p_shell)
        a.type('i=0; while [ $i -lt 60 ]; do i=$((i+1)); echo "line $i of the loop"; done\r')
        a.ok("wait_text", pane=p_shell, needle="line 60 of the loop")
        a.ok("select", pane=p_vim)
        a.ok("wait_text", pane=p_vim, needle="$")
        a.type("vim -u NONE -N -n notes.txt\r")
        a.ok("wait_text", pane=p_vim, needle="notes.txt")
        a.type("ihello from vim")
        a.keys("ENTER")
        a.type("second line")
        a.keys("ESCAPE")
        a.ok("wait_text", pane=p_vim, needle="second line")
        # vim leaves insert mode only once its escape timeout has passed (up
        # to a second): the cursor then steps back onto the last letter.
        # Without this wait the "before" snapshot can be taken too early.
        a.ok("wait_cursor", pane=p_vim, x=len("second line") - 1, y=1)
        a.ok("select", pane=p_less)
        a.ok("wait_text", pane=p_less, needle="$")
        a.type("less nums.txt\r")
        a.ok("wait_text", pane=p_less, needle="number 1 of the generated file")
        a.ok("wait_text", pane=p_less, needle="nums.txt")

        ctl = self.control()
        before = self.settled(a, ctl, panes)
        info = dict((p["id"], p) for p in ctl.ok("list-panes", {"all": True})["panes"])
        shells = dict((p, info[p]["pid"]) for p in panes)
        self.pane_pids.extend(shells.values())
        for pid in shells.values():                                # forked by the host
            self.assertEqual(ppid(pid), hosts[0], pid)
        progs = {}
        for p, want in ((p_vim, "vim"), (p_less, "less")):
            kids = [pid for pid, comm in children(shells[p]) if comm == want]
            self.assertEqual(len(kids), 1, (want, children(shells[p])))
            progs[p] = kids[0]
            self.pane_pids.append(kids[0])

        # ---- detach: the client ends, everything else stays
        a.keys("CTRL_B", "d")
        ex = a.wait_exit()
        self.assertEqual(ex["exit"], 0)
        self.assertEqual(ex["message"], "[detached (from session work)]")
        self.assertTrue(alive(daemon))
        for pid in list(shells.values()) + list(progs.values()):
            self.assertTrue(alive(pid), pid)
        sess = ctl.ok("list-sessions")["sessions"]
        self.assertEqual([(s["name"], s["attached"]) for s in sess], [("work", 0)])

        # ---- reattach from a new client process: every grid as it was
        b = self.driver(["attach", "-L", NAME, "-t", "work"], SIZE)
        b.ok("wait_panes", count=3)
        after = self.settled(b, ctl, panes)
        self.assertEqual(after["layout"]["rects"], before["layout"]["rects"])
        for p in panes:
            m0, m1 = before["panes"][str(p)], after["panes"][str(p)]
            self.assertEqual((m1["cols"], m1["height"]), (m0["cols"], m0["height"]), p)
            self.assertEqual(m1["cursor"], m0["cursor"], "cursor of pane %d" % p)
            self.assertEqual(len(m1["rows"]), len(m0["rows"]))
            for y, (r0, r1) in enumerate(zip(m0["rows"], m1["rows"])):
                self.assertEqual(r1, r0, "pane %d row %d" % (p, y))
        self.assertIn("hello from vim", "\n".join("".join(g) for g, _s in after["panes"][str(p_vim)]["rows"]))

        # ---- keys after the reattach reach each program and echo
        b.ok("select", pane=p_shell)
        b.type("echo typed-$((6*7))\r")
        b.ok("wait_text", pane=p_shell, needle="typed-42")
        b.ok("select", pane=p_vim)
        b.type("oafter the reattach")
        b.keys("ESCAPE")
        b.ok("wait_text", pane=p_vim, needle="after the reattach")
        b.ok("select", pane=p_less)
        b.keys("G")
        b.ok("wait_text", pane=p_less, needle="number 500 of the generated file")

        # ---- a second client of another size while the first is attached
        c = self.driver(["attach", "-L", NAME, "-t", "work"], OTHER)
        area = [OTHER[0], OTHER[1] - 1]
        c.ok("wait_size", size=area)
        b.ok("wait_size", size=area)            # the first follows (letterboxed)
        sess = ctl.ok("list-sessions")["sessions"]
        self.assertEqual(sess[0]["attached"], 2)
        c.ok("select", pane=p_shell)
        c.type("echo from-the-second-$((50+5))\r")
        c.ok("wait_text", pane=p_shell, needle="from-the-second-55")
        b.ok("wait_text", pane=p_shell, needle="from-the-second-55")
        c.ok("wait_text", pane=p_vim, needle="after the reattach")   # vim redrew at the new size
        for pid in list(shells.values()) + list(progs.values()):
            self.assertTrue(alive(pid), pid)

        # ---- kill-server: no daemon, no pane process, no socket, clients end
        ctl.close()
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-server", "-L", NAME],
                           env=self.cenv, capture_output=True, text=True, timeout=30, cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(support.wait_exit(daemon, TIMEOUT), "the daemon is still running")
        for pid in list(shells.values()) + list(progs.values()):
            self.assertTrue(support.wait_exit(pid, TIMEOUT), "pane process %d still running" % pid)
        for drv in (b, c):
            ex = drv.wait_exit()
            self.assertEqual(ex["exit"], 1)
            self.assertTrue(ex["message"].startswith("conmux: the server exited"), ex["message"])
        self.assertFalse(os.path.exists(self.env.socket(NAME)))
        self.assertEqual(support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime), [])
        self.assertTrue(support.wait_exit(hosts[0], TIMEOUT), "the PTY host is still running")
        r = subprocess.run([sys.executable, "-m", "conmux", "ls", "-L", NAME],
                           env=self.cenv, capture_output=True, text=True, timeout=30, cwd=root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no server running", r.stderr)


if __name__ == "__main__":
    unittest.main()
