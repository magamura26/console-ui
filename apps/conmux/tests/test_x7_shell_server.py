"""X7.4 against real servers: OSC 133 marks (a real bash with the snippet), the prompt
and output queries, the border badge data in LAYOUT, panes without marks."""
import json
import os
import select
import shutil
import stat
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto
    from conmux.client_layout import Layout


def wait_for(pred, timeout=20.0, what="condition"):
    end = time.monotonic() + timeout
    while True:
        v = pred()
        if v:
            return v
        left = end - time.monotonic()
        if left <= 0:
            raise AssertionError("timed out waiting for %s" % what)
        select.select([], [], [], min(0.05, left))


class Base(unittest.TestCase):
    NAME = "t"
    EXTRA = {}

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.extra = {"SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "",
                      "CONUI_NO_BELL": "1"}
        self.extra.update(self.EXTRA)
        self.addCleanup(support.kill_conmux, self.env.runtime)

    def start(self):
        srv = support.ServerProc(self.env, self.NAME, extra_env=self.extra)
        self.addCleanup(srv.stop)
        return srv

    def client(self, srv, **hello):
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        return support.spawn(self.env, cwd=self.home, **extra)

    def flags(self, c, pane):
        return [p["flags"] for p in c.layout["panes"] if p["id"] == pane][0]


BASH = ["bash", "--norc", "--noprofile", "-i"]


@unittest.skipUnless(LINUX and shutil.which("bash"), "needs bash")
class ShellMarks(Base):
    EXTRA = {"PS1": "\\$ ", "PROMPT_COMMAND": ""}

    def setUp(self):
        Base.setUp(self)
        self.srv = self.start()
        self.c = self.client(self.srv, size=(100, 31), new=True)
        self.pane = self.c.ok("new", self.spawn(command=BASH))["pane"]
        self.c.wait(lambda: self.c.layout is not None)
        self.c.wait_text(self.pane, "$")
        self.c.type(self.pane, 'eval "$(%s -m conmux shell-init bash)"\r' % sys.executable)
        self.c.drain(0.5)

    def run_cmd(self, text, finished):
        self.c.type(self.pane, text + "\r")
        wait_for(lambda: self.c.ok("shell-state", {"pane": self.pane})["finished"] >= finished,
                 what="command to finish")

    def test_state_badge_and_queries(self):
        st = self.c.ok("shell-state", {"pane": self.pane})
        self.assertTrue(st["marks"])
        self.run_cmd("true", 1)
        self.assertEqual(self.c.ok("shell-state", {"pane": self.pane})["last"]["status"], 0)
        self.run_cmd("sleep 0.3; printf 'l1\\nl2\\nl3\\n'; (exit 7)", 2)
        last = self.c.ok("shell-state", {"pane": self.pane})["last"]
        self.assertEqual(last["status"], 7)
        self.assertGreaterEqual(last["secs"], 0.3)
        self.assertLess(last["secs"], 10)
        # the badge data in LAYOUT
        self.c.wait(lambda: [p for p in self.c.layout["panes"]
                             if p["id"] == self.pane and p.get("cmd", {}).get("status") == 7])
        cmd = [p for p in self.c.layout["panes"] if p["id"] == self.pane][0]["cmd"]
        self.assertGreaterEqual(cmd["secs"], 0.3)
        # the output of the last command, exactly
        out = self.c.ok("command-output", {"pane": self.pane})
        self.assertEqual((out["status"], out["running"]), (7, False))
        text = self.c.ok("copy-range", {"pane": self.pane, "line0": out["line0"],
                                        "line1": out["line1"], "lines": True})["text"]
        self.assertEqual(text, "l1\nl2\nl3")
        # one definition of "the output of the last command": capture-pane --last-output
        cap = self.c.ok("capture-pane", {"pane": self.pane, "last_output": True})
        self.assertEqual((cap["first"], cap["last"], cap["exit_status"]),
                         (out["line0"], out["line1"], 7))
        self.assertEqual(cap["text"], "l1\nl2\nl3")
        # asking from a line inside it gives the same range
        mid = self.c.ok("command-output", {"pane": self.pane, "line": out["line0"] + 1})
        self.assertEqual((mid["line0"], mid["line1"]), (out["line0"], out["line1"]))
        # prompt jumps
        here = out["line1"] + 10
        prev = self.c.ok("prompt-mark", {"pane": self.pane, "line": here, "dir": "prev"})["line"]
        self.assertIsNotNone(prev)
        before = self.c.ok("prompt-mark", {"pane": self.pane, "line": prev, "dir": "prev"})["line"]
        self.assertLess(before, prev)
        after = self.c.ok("prompt-mark", {"pane": self.pane, "line": before, "dir": "next"})["line"]
        self.assertEqual(after, prev)
        self.assertIsNone(self.c.ok("prompt-mark", {"pane": self.pane, "line": 0, "dir": "prev"})["line"])
        for args in ({"dir": "sideways", "line": 1}, {"dir": "prev", "line": -1}, {"dir": "prev"}):
            ok, res = self.c.command("prompt-mark", dict(args, pane=self.pane))
            self.assertFalse(ok, args)

    def test_a_running_command_has_no_end_yet(self):
        self.c.type(self.pane, "echo started-run; sleep 3\r")
        self.c.wait_text(self.pane, "started-run")
        wait_for(lambda: self.c.ok("shell-state", {"pane": self.pane})["running"])
        out = self.c.ok("command-output", {"pane": self.pane})
        self.assertTrue(out["running"])
        self.assertIsNone(out["status"])


@unittest.skipUnless(LINUX, "Linux only")
class NoMarks(Base):
    def test_a_pane_without_marks_says_so(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["cat"]))["pane"]
        st = c.ok("shell-state", {"pane": pane})
        self.assertEqual((st["marks"], st["last"]), (False, None))
        ok, res = c.command("command-output", {"pane": pane})
        self.assertFalse(ok)
        self.assertIn("no marks in this pane", res["message"])
        self.assertIsNone(c.ok("prompt-mark", {"pane": pane, "line": 5, "dir": "prev"})["line"])
        self.assertNotIn("cmd", [p for p in c.layout["panes"] if p["id"] == pane][0])

    def test_read_only_clients_may_ask_about_marks_and_nothing_else_of_x7(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["cat"]))["pane"]
        ro = self.client(srv, readonly=True)
        self.assertTrue(ro.command("prompt-mark", {"pane": pane, "line": 3, "dir": "prev"})[0])
        self.assertTrue(ro.command("shell-state", {"pane": pane})[0])
        ok, res = ro.command("command-output", {"pane": pane})
        self.assertEqual(res["error"], "failed")            # no marks: an answer, not "read-only"
        for name in ("dump-layout", "list-saved", "trigger-list", "set-monitor"):
            ok, res = ro.command(name, {"pane": pane})
            self.assertEqual((ok, res["error"]), (False, "read-only"), name)

    def test_marks_in_the_alternate_screen_are_not_taken_and_never_crash(self):
        srv = self.start()
        c = self.client(srv, size=(100, 31), new=True)
        pane = c.ok("new", self.spawn(command=["sh", "-c",
            "printf '\\033[?1049h\\033]133;A\\007\\033]133;C\\007\\033]133;D;1\\007'; exec cat"]))["pane"]
        c.drain(0.5)
        st = c.ok("shell-state", {"pane": pane})
        self.assertEqual(st["marks"], False)


if __name__ == "__main__":
    unittest.main()
