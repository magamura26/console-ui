"""X7.1 with X9: floating panes (their rectangles, the hidden layer, a popup's
rule) survive ``conmux upgrade`` and a server crash, because ``handover``
carries them in the session model."""
import os
import signal
import subprocess
import sys
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import proto
    from tests.multi_support import MultiTest
    from tests.test_x7c_floats_server import floating
else:
    MultiTest = unittest.TestCase

SH = ["sh", "-c", "exec cat -v"]


@unittest.skipUnless(LINUX, "Linux only")
class Handover(MultiTest):
    name = "fh"

    def setUp(self):
        MultiTest.setUp(self)
        self.a = self.raw((100, 31), new=True)
        self.tiled = self.a.ok("new", spawn(self.env, command=SH))["pane"]
        self.f1 = self.a.ok("float", spawn(self.env, command=SH, w=30, h=6, x=5, y=3))["pane"]
        # a popup that is kept after an error: it must still follow that rule afterwards
        self.pop = self.a.ok("popup", spawn(self.env, command=["sh", "-c", "read x; exit 4"],
                                            keep=True, w=20, h=4, x=40, y=10))["pane"]
        self.a.ok("select-pane", {"pane": self.f1})
        self.a.wait(lambda: self.a.layout["windows"][0]["active_pane"] == self.f1)
        self.rects = floating(self.a.layout)
        self.assertEqual(self.rects[self.f1], [5, 3, 32, 8])
        self.assertEqual(sorted(self.rects), sorted([self.f1, self.pop]))
        self.a.type(self.f1, "alive-before\r")
        self.a.wait_text(self.f1, "alive-before")
        self.z = self.zorder(self.a)

    @staticmethod
    def zorder(c):
        return [f["pane"] for f in sorted(c.layout["windows"][0]["floating"],
                                          key=lambda f: f["z"])]

    def check_after(self, c):
        c.wait(lambda: c.layout is not None and len(floating(c.layout)) == 2, what="the floats")
        self.assertEqual(floating(c.layout), self.rects)
        self.assertEqual(self.zorder(c), self.z)
        self.assertEqual(c.layout["windows"][0]["active_pane"], self.f1)
        flags = dict((p["id"], p["flags"]) for p in c.layout["panes"])
        self.assertTrue(flags[self.f1] & proto.PF_FLOATING and flags[self.pop] & proto.PF_FLOATING)
        self.assertFalse(flags[self.tiled] & proto.PF_FLOATING)
        # the program of a floating pane is the same process and still reads its input
        c.wait(lambda: self.f1 in c.mirrors, what="a frame of the float")
        c.type(self.f1, "alive-after\r")
        c.wait_text(self.f1, "alive-after")
        # the popup still follows its rule: an error end keeps it, dead
        c.type(self.pop, "\r")
        c.wait(lambda: [p for p in c.layout["panes"] if p["id"] == self.pop][0]["flags"]
               & proto.PF_DEAD, what="the popup to end")
        self.assertIn(self.pop, floating(c.layout))
        c.ok("kill-pane", {"pane": self.pop})
        c.wait(lambda: self.pop not in floating(c.layout))

    def test_upgrade_keeps_the_floating_layer(self):
        self.a.ok("float-toggle", {})
        self.a.ok("float-toggle", {})                       # hidden and shown again
        self.a.ok("select-pane", {"pane": self.f1})
        self.a.wait(lambda: self.a.layout["windows"][0]["active_pane"] == self.f1
                    and not self.a.layout["windows"][0]["floats_hidden"])
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", self.name],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        self.a.wait(lambda: self.a.layouts > 1)
        self.check_after(self.a)

    def test_upgrade_keeps_a_hidden_layer_hidden(self):
        self.a.ok("float-toggle", {})
        self.a.wait(lambda: self.a.layout["windows"][0]["floats_hidden"])
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", self.name],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        d = self.raw((100, 31))
        self.assertTrue(d.layout["windows"][0]["floats_hidden"])
        self.assertEqual(len(d.layout["windows"][0]["floating"]), 2)

    def test_crash_restart_keeps_the_floating_layer(self):
        old = self.srv.pid
        ctl = self.raw(None, mode="control")
        pids = dict((p["id"], p["pid"]) for p in ctl.ok("list-panes", {"all": True})["panes"])
        os.kill(old, signal.SIGKILL)
        self.assertTrue(support.wait_exit(old, 10))
        d = self.raw((100, 31))                              # the host's new server answers
        self.assertEqual(dict((p["id"], p["pid"]) for p in
                              d.ok("list-panes", {"all": True})["panes"]), pids)
        self.check_after(d)


if __name__ == "__main__":
    unittest.main()
