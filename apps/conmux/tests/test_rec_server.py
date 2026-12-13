"""X6.1 through the server: record-start / record-stop, activity only, the
crash bound, the rate cap, no INPUT while ECHO is off, PF_RECORDING."""
import os
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import cmrec, proto
    from conmux.player import ReplaySource

TICKER = r"""
import os, select, sys, time
i = 0
while True:
    os.write(1, b'tick %d %.3f\r\n' % (i, time.time()))
    i += 1
    select.select([], [], [], 0.05)
"""

REDRAW = r"""
import os, select, sys
sys.stdin.readline()
for i in range(180):
    os.write(1, b'\x1b[H frame %d \x1b[5;5H%d' % (i, i * 7))
    select.select([], [], [], 1 / 60.0)
os.write(1, b'\r\ndone\r\n')
sys.stdin.readline()
"""


class RecBase(unittest.TestCase):
    server_env = None

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "r", extra_env=self.server_env)
        self.addCleanup(self.srv.stop)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=(80, 25))

    def new(self, command):
        return self.c.ok("new", spawn(self.env, command=command))["pane"]

    def stats(self):
        return self.c.ok("stats")

    def quiet(self, what="recorder idle"):
        """Wait until nothing is pending: no unflushed record, the worker
        idle, no timer left."""
        def idle():
            st = self.stats()
            r = st["recorder"]
            return (not r["pending"] and not r["flush_timer"] and r["worker_idle"]
                    and st["timers"] == 0)
        deadline = time.monotonic() + 15
        while not idle():
            if time.monotonic() > deadline:
                raise AssertionError("timed out waiting for " + what)
            self.c.drain(0.2, limit=1.0)

    def records(self, path):
        with cmrec.Reader(path) as r:
            return [rec[:2] + (bytes(rec[2]),) for i in range(r.count) for rec in r.records(i)]


@unittest.skipUnless(LINUX, "Linux only")
class RecordTests(RecBase):
    def test_idle_pane_writes_nothing(self):
        """Done-when: an idle pane writes 0 bytes (file and ring) and the
        server makes no wake-up."""
        c = self.c
        pane = self.new(["sh", "-c", "echo ready; exec cat"])
        res = c.ok("record-start", {"pane": pane})
        path = res["recordings"][0]["path"]
        c.wait_text(pane, "ready")
        self.quiet()
        st1 = self.stats()
        size1 = os.path.getsize(path)
        ring1 = st1["recorder"]["rings"][str(pane)]
        self.assertGreater(size1, 0)
        self.assertGreater(ring1["used"], 0)
        self.assertFalse(c.sel.select(2.0))          # the window: nothing happens
        st2 = self.stats()
        self.assertLessEqual(st2["passes"] - st1["passes"], 2)   # the stats command
        self.assertEqual(st2["timers"], 0)
        self.assertEqual(os.path.getsize(path), size1)
        self.assertEqual(st2["recorder"]["rings"][str(pane)], ring1)
        mode = os.stat(path).st_mode & 0o777
        self.assertEqual(mode, 0o600)
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)

    def test_both_modes_play_back_what_the_pane_showed(self):
        c = self.c
        pane = self.new(["sh"])
        a = c.ok("record-start", {"pane": pane, "mode": "diff"})["recordings"][0]
        b = c.ok("record-start", {"pane": pane, "mode": "stream"})["recordings"][0]
        c.wait(lambda: c.layout["panes"][0]["flags"] & proto.PF_RECORDING, what="PF_RECORDING")
        c.type(pane, "printf '\\033[31mred\\033[0m %s\\n' \"$((6*7))\"\r")
        c.wait_text(pane, "red 42")
        c.type(pane, "echo second line\r")
        c.wait_text(pane, "second line\n")
        self.quiet()
        lines = c.ok("capture-pane", {"pane": pane})["lines"]
        res = c.ok("record-stop", {"pane": pane})
        self.assertEqual(sorted(s["path"] for s in res["stopped"]), sorted([a["path"], b["path"]]))
        c.wait(lambda: not c.layout["panes"][0]["flags"] & proto.PF_RECORDING, what="flag cleared")
        for info in (a, b):
            src = ReplaySource(info["path"])
            self.addCleanup(src.close)
            self.assertTrue(src.reader.indexed)
            self.assertEqual(src.mode, info["mode"])
            self.assertEqual(src.header["pane"], pane)
            src.seek(src.duration)
            self.assertEqual(src.text(), [s.rstrip(" ") for s in lines])

    def test_session_recording_covers_new_panes(self):
        c = self.c
        p1 = self.new(["sh"])
        res = c.ok("record-start", {"session": c.layout["session"]["name"]})
        self.assertEqual([r["pane"] for r in res["recordings"]], [p1])
        p2 = c.ok("split", spawn(self.env, command=["sh"]))["pane"]
        st = c.ok("record-status", {"pane": p2})
        self.assertEqual(len(st["recordings"]), 1)
        res = c.ok("record-stop", {"session": c.layout["session"]["name"]})
        self.assertEqual([r["pane"] for r in res["stopped"]], [p1, p2])
        for r in res["stopped"]:
            with cmrec.Reader(r["path"]) as rd:
                self.assertTrue(rd.indexed)

    def test_bad_requests(self):
        c = self.c
        pane = self.new(["sh"])
        ok, res = c.command("record-start", {"pane": pane, "mode": "fancy"})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))
        ok, res = c.command("record-start", {"pane": pane, "path": "relative.cmrec"})
        self.assertEqual((ok, res["error"]), (False, "bad-args"))
        existing = os.path.join(self.env.root, "exists.cmrec")
        open(existing, "w").close()
        ok, res = c.command("record-start", {"pane": pane, "path": existing})
        self.assertEqual((ok, res["error"]), (False, "failed"))
        self.assertEqual(c.ok("record-stop", {"pane": pane}), {"stopped": []})

    def test_crash_loses_at_most_one_second(self):
        """Done-when: kill -9 mid-recording; the file reads (index rebuilt by
        a scan) up to at most about 1 s before the kill."""
        c = self.c
        pane = self.new([sys.executable, "-c", TICKER])
        path = c.ok("record-start", {"pane": pane})["recordings"][0]["path"]
        c.wait_text(pane, "tick 50 ", timeout=20)
        os.kill(self.srv.pid, signal.SIGKILL)
        killed = time.time()
        self.srv.wait()
        r = cmrec.Reader(path)
        self.addCleanup(r.close)
        self.assertFalse(r.indexed)
        src = ReplaySource(path)
        self.addCleanup(src.close)
        src.seek(src.duration)
        ticks = [line.split() for line in src.text() if line.startswith("tick ")]
        last = float(ticks[-1][2])
        lost = killed - last
        sys.stderr.write("\n[crash: last recorded tick %.3f s before the kill] " % lost)
        self.assertLess(lost, 1.0 + 0.25)

    def test_60fps_redraw_is_recorded_at_most_30_times_a_second(self):
        c = self.c
        pane = self.new([sys.executable, "-c", REDRAW])
        path = c.ok("record-start", {"pane": pane})["recordings"][0]["path"]
        c.type(pane, "\r")
        c.wait_text(pane, "done", timeout=20)
        c.ok("record-stop", {"pane": pane})
        times = [t for rtype, t, _b in self.records(path) if rtype in (cmrec.DIFF, cmrec.KEYFRAME)]
        # record-stop writes what is pending at once: that last record is
        # not paced (it comes 1 to 2 ms after the one before it) and is
        # left out of the rate
        if len(times) > 2 and times[-1] - times[-2] < 1000000 // 30:
            times = times[:-1]
        buckets = {}
        t0 = times[1] if len(times) > 1 else 0
        for t in times[1:]:
            k = (t - t0) // 1000000
            buckets[k] = buckets.get(k, 0) + 1
        sys.stderr.write("\n[60 fps redraw: records per second %s] " % sorted(buckets.values()))
        self.assertLessEqual(max(buckets.values()), 30)
        self.assertGreaterEqual(len(times), 50)

    def test_read_s_leaves_no_input_record(self):
        """Done-when: what is typed while ECHO is off is not recorded."""
        c = self.c
        pane = self.new(["bash", "--norc", "--noprofile", "--noediting", "-i"])
        path = c.ok("record-start", {"pane": pane, "input": True})["recordings"][0]["path"]
        c.type(pane, "echo vis$((1+1))\r")
        c.wait_text(pane, "vis2")
        c.type(pane, "read -s x; echo done-$((3+4))\r")
        c.wait(lambda: c.ok("record-status", {"pane": pane})["echo_off"], what="echo off")
        c.type(pane, "secret99\r")
        c.wait_text(pane, "done-7")
        c.wait(lambda: not c.ok("record-status", {"pane": pane})["echo_off"], what="echo on")
        c.type(pane, "echo after\r")
        c.wait_text(pane, "after\n")
        c.ok("record-stop", {"pane": pane})
        typed = b"".join(b for rtype, _t, b in self.records(path) if rtype == cmrec.INPUT)
        self.assertIn(b"echo vis$((1+1))", typed)
        self.assertIn(b"read -s x", typed)
        self.assertIn(b"echo after", typed)
        self.assertNotIn(b"secret", typed)

    def test_no_input_record_unless_asked(self):
        c = self.c
        pane = self.new(["sh"])
        path = c.ok("record-start", {"pane": pane})["recordings"][0]["path"]
        c.type(pane, "echo x$((1+2))\r")
        c.wait_text(pane, "x3")
        c.ok("record-stop", {"pane": pane})
        self.assertFalse([1 for rtype, _t, _b in self.records(path) if rtype == cmrec.INPUT])


@unittest.skipUnless(LINUX, "Linux only")
class AlwaysRecordTests(RecBase):
    server_env = {"CONMUX_ALWAYS_RECORD": "stream", "CONMUX_FLIGHT_RECORDER": "off"}

    def test_every_new_pane_is_recorded_and_closed_with_it(self):
        c = self.c
        pane = self.new(["sh", "-c", "echo hi; exec cat"])
        st = c.ok("record-status", {"pane": pane})
        self.assertEqual([r["mode"] for r in st["recordings"]], ["stream"])
        self.assertIsNone(st["ring"])
        path = st["recordings"][0]["path"]
        c.wait_text(pane, "hi")
        self.assertEqual(c.ok("stats")["recorder"]["rings"], {})
        p2 = c.ok("split", spawn(self.env, command=["sh", "-c", "echo two; exec cat"]))["pane"]
        path2 = c.ok("record-status", {"pane": p2})["recordings"][0]["path"]
        c.wait_text(p2, "two")
        c.ok("kill-pane", {"pane": pane})           # its file is finished
        self.quiet()
        with cmrec.Reader(path) as r:
            self.assertTrue(r.indexed)
        self.srv.stop()                             # and the rest at shutdown
        for p, text in ((path, "hi"), (path2, "two")):
            with cmrec.Reader(p) as r:
                self.assertTrue(r.indexed)
            src = ReplaySource(p)
            self.addCleanup(src.close)
            src.seek(src.duration)
            self.assertIn(text, src.text())


if __name__ == "__main__":
    unittest.main()
