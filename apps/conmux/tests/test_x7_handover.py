"""What the X7 features keep through the X9 hand-overs: a declared pane
command (X7.3) and a synchronized-input group (X7.6) survive ``conmux
upgrade`` and a crash restart of the server."""
import os
import select
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import layouts, proto
    from conmux.client_layout import Layout

SPEC = {"version": 1, "windows": [{"name": "w", "panes": [
    {"command": ["cat", "-v"]}, {"command": ["cat", "-v"]}, {"command": ["sh", "-c", "exec cat -v"]}]}]}


@unittest.skipUnless(LINUX, "Linux only")
class Handover(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "ho", extra_env={
            "SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "", "CONUI_NO_BELL": "1"})
        self.addCleanup(self.srv.stop)
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.c = self.client(size=(120, 40), new=True)
        self.c.ok("new", support.spawn(self.env, cwd=self.home, layout=SPEC, name="s"))
        self.c.wait(lambda: self.c.layout is not None and len(Layout(self.c.layout).rects) == 3)
        self.panes = Layout(self.c.layout).order
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: self.synced() == sorted(self.panes))
        self.ctl = self.client(mode="control")
        self.ctl.ok("set-pane-command", {"pane": self.panes[2], "command": ["sh", "-c", "exec cat -n"]})

    def client(self, **hello):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def synced(self, c=None):
        c = c or self.c
        return sorted(p["id"] for p in c.layout["panes"] if p["flags"] & proto.PF_SYNC)

    def declared(self, ctl):
        ws = layouts.parse(ctl.ok("dump-layout", {"all": True, "session": "s"})["layout"])
        return [p["command"] for p in ws[0].panes]

    def check(self, c, ctl):
        self.assertEqual(self.declared(ctl), [["cat", "-v"], ["cat", "-v"], ["sh", "-c", "exec cat -n"]])
        c.wait(lambda: self.synced(c) == sorted(self.panes), what="the group")
        first = Layout(c.layout).order[0]
        c.type(first, "after-%s\r" % "handover")
        for p in Layout(c.layout).order:
            c.wait_text(p, "after-handover")

    def test_upgrade(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", "ho"],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        ctl = self.client(mode="control")
        self.check(self.c, ctl)

    def test_crash_restart(self):
        old = self.srv.pid
        os.kill(old, signal.SIGKILL)
        end = time.monotonic() + 30
        c = None
        while c is None:
            try:
                c = support.RawClient(self.srv.socket)
                self.addCleanup(c.close)
                c.hello(size=(120, 40))
                if c.welcome.get("session") != "s":
                    raise AssertionError("not the session yet")
            except (OSError, AssertionError, support.Refused):
                if c is not None:
                    c.close()
                c = None
                if time.monotonic() > end:
                    self.fail("the server did not come back: " + self.srv.log())
                select.select([], [], [], 0.1)
        ctl = self.client(mode="control")
        self.check(c, ctl)


if __name__ == "__main__":
    unittest.main()
