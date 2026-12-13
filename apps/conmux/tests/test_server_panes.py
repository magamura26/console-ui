"""X2.2: panes behind the PtyHost interface, driven in-process by a Loop."""
import os
import signal
import sys
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import model, panes
    from conmux.loop import Loop


class Harness(object):
    """What the server does with panes, without sockets: a loop, a PaneSet,
    SIGCHLD through set_wakeup_fd."""

    def __init__(self, test, **kw):
        self.loop = Loop()
        self.changes = []
        self.exits = {}
        self.ps = panes.PaneSet(self.loop, "/tmp/conmux-test.sock", self._changed,
                                self._exited, **kw)
        r, w = os.pipe()
        os.set_blocking(r, False)
        os.set_blocking(w, False)
        self._r, self._w = r, w
        signal.signal(signal.SIGCHLD, lambda s, f: None)
        signal.set_wakeup_fd(w, warn_on_full_buffer=False)
        self.loop.add_reader(r, self._sig)
        test.addCleanup(self.close)

    def _sig(self):
        try:
            os.read(self._r, 512)
        except BlockingIOError:
            return
        self.ps.host.child_signal()

    def _changed(self, pane):
        self.changes.append((pane.id, time.perf_counter()))

    def _exited(self, pane, status):
        self.exits[pane.id] = status
        pane.exited(status, False)
        self.ps.forget(pane)

    def run_until(self, pred, timeout=20.0):
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out")
            self.loop.run_once(min(left, 0.5))

    def text(self, pane):
        return "\n".join(line.rstrip() for line in pane.vt.text())

    def close(self):
        self.ps.shutdown()
        signal.set_wakeup_fd(-1)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        self.loop.close()
        os.close(self._r)
        os.close(self._w)


@unittest.skipUnless(LINUX, "Linux only")
class TestPureParts(unittest.TestCase):
    def test_budget(self):
        self.assertEqual(model.budget_for(0), 16 << 10)
        self.assertEqual(model.budget_for(8e6), 32000)          # 8 MB/s x 4 ms
        self.assertEqual(model.budget_for(500e6), 256 << 10)

    def test_pane_env(self):
        base = {"PATH": "/bin", "HOME": "/h", "TERM": "dumb", "TMUX": "x", "DISPLAY": ":0",
                "LANG": "C", "LC_ALL": "C", "COLUMNS": "80"}
        env = model.pane_env(base, ["LANG=en_US.UTF-8", "DISPLAY=:9", "BAD=1"],
                             "/run/s.sock", 7, "/w")
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertEqual(env["COLORTERM"], "truecolor")
        self.assertEqual(env["TERM_PROGRAM"], "conmux")
        self.assertEqual((env["CONMUX"], env["CONMUX_PANE"], env["PWD"]), ("/run/s.sock", "7", "/w"))
        self.assertEqual((env["DISPLAY"], env["LANG"]), (":9", "en_US.UTF-8"))
        for k in ("TMUX", "BAD", "LC_ALL", "COLUMNS"):
            self.assertNotIn(k, env)
        self.assertEqual(env["PATH"], "/bin")

    def test_default_shell(self):
        self.assertEqual(model.default_shell({"SHELL": "/bin/sh"}), "/bin/sh")
        self.assertTrue(os.path.isabs(model.default_shell({"SHELL": "relative"})))


@unittest.skipUnless(LINUX, "Linux only")
class TestPanes(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self)
        self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

    def spawn(self, argv, cols=80, rows=24, **kw):
        return self.h.ps.spawn(argv, cols, rows, kw.pop("env", []), kw.pop("cwd", self.tmp))

    def test_environment_and_cwd(self):
        p = self.spawn(["sh", "-c", 'echo "$TERM:$COLORTERM:$TERM_PROGRAM:$CONMUX_PANE:$DISPLAY"; pwd'],
                       env=["DISPLAY=:5"])
        self.h.run_until(lambda: p.id in self.h.exits)
        text = self.h.text(p)
        self.assertIn("xterm-256color:truecolor:conmux:%d::5" % p.id, text)
        self.assertIn(os.path.realpath(self.tmp), text)

    def test_default_shell_is_login(self):
        p = self.h.ps.spawn(None, 80, 24, [], self.tmp)
        self.assertEqual(p.argv[1:], ["-l"])
        self.h.ps.write(p, b"echo READY$((6*7))\rexit 4\r")
        self.h.run_until(lambda: p.id in self.h.exits)
        self.assertIn("READY42", self.h.text(p))
        self.assertEqual(self.h.exits[p.id], 4)

    def test_exit_status_and_last_output(self):
        a = self.spawn(["sh", "-c", "printf bye; exit 3"])
        b = self.spawn(["sh", "-c", "kill -9 $$"])
        self.h.run_until(lambda: a.id in self.h.exits and b.id in self.h.exits)
        self.assertEqual(self.h.exits, {a.id: 3, b.id: -9})
        self.assertIn("bye", self.h.text(a))
        self.assertEqual(self.h.ps.panes, {})

    def test_remain_on_exit_text(self):
        p = model.Pane(1, 60, 5, ["sh"])
        p.exited(-15, True)
        self.assertIn("[process killed by signal 15]", "\n".join(p.vt.text()))
        q = model.Pane(2, 60, 5, ["sh"])
        q.exited(0, True)
        self.assertTrue(q.dead)
        self.assertIn("[process exited with status 0]", "\n".join(q.vt.text()))

    def test_replies_go_back_to_the_pty(self):
        code = ("import os, sys, termios, tty\n"
                "tty.setraw(0)\n"
                "os.write(1, b'\\x1b[5n')\n"
                "r = b''\n"
                "while not r.endswith(b'n'):\n"
                "    r += os.read(0, 1)\n"
                "os.write(1, ('\\r\\nGOT %r\\r\\n' % r).encode())\n")
        p = self.spawn([sys.executable, "-c", code])
        self.h.run_until(lambda: p.id in self.h.exits)
        self.assertIn("GOT b'\\x1b[0n'", self.h.text(p))

    def test_input_backpressure(self):
        p = self.spawn(["sleep", "30"])
        chunk = b"x" * (1 << 20)
        results = []
        t0 = time.perf_counter()
        for _ in range(8):
            results.append(self.h.ps.write(p, chunk))
        dt = time.perf_counter() - t0
        self.assertLess(dt, 1.0)                       # nothing blocked
        self.assertIn(-1, results)                     # dropped past the cap
        self.assertLessEqual(self.h.ps.host.queued(p.id), 4 << 20)
        self.assertGreater(self.h.ps.host.queued(p.id), 0)
        self.h.loop.run_once(0.05)                     # the loop still turns
        pid = p.pid
        self.h.ps.kill(p)
        self.assertTrue(support.wait_exit(pid, 10))
        self.h.run_until(lambda: not self.h.ps.host._killed)
        self.assertEqual(self.h.exits, {})             # a killed pane gets no on_exit

    def test_drained_reads(self):
        path = os.path.join(self.tmp, "big.txt")
        line = ("x" * 79 + "\n").encode()
        with open(path, "wb") as f:
            f.write(line * ((8 << 20) // 80))
        size = os.path.getsize(path)
        p = self.spawn(["cat", path], cols=200, rows=60)
        t0 = time.perf_counter()
        self.h.run_until(lambda: p.id in self.h.exits, timeout=60)
        dt = time.perf_counter() - t0
        self.assertGreaterEqual(p.bytes_in, size)       # LF -> CRLF adds a byte a line
        med = p.median_feed()
        sys.stderr.write("\n[cat %d bytes: %.3f s, %.1f MB/s, %d feeds, median %d bytes, budget %d] "
                         % (size, dt, size / dt / 1e6, p.feeds, med, p.budget))
        self.assertGreater(med, 16 << 10)
        self.assertEqual(self.h.exits[p.id], 0)

    def test_typing_is_not_delayed_by_a_flood(self):
        flood = self.spawn(["yes"], cols=200, rows=60)
        typing = self.spawn(["cat"])
        self.h.run_until(lambda: flood.feeds > 20)
        lat = []
        for i in range(200):
            want = typing.vt.gen
            t0 = time.perf_counter()
            self.h.ps.write(typing, b"x" if i % 50 else b"\r")
            self.h.run_until(lambda: typing.vt.gen > want, timeout=5)
            lat.append(time.perf_counter() - t0)
        lat.sort()
        p50, p99 = lat[len(lat) // 2] * 1e3, lat[int(len(lat) * 0.99)] * 1e3
        sys.stderr.write("\n[echo while yes floods: p50 %.2f ms, p99 %.2f ms; flood budget %d, median feed %d] "
                         % (p50, p99, flood.budget, flood.median_feed()))
        self.assertLess(p50, 20)
        self.assertLess(p99, 60)

    def test_housekeeping_runs_when_quiet_then_stops(self):
        old = panes.QUIET
        panes.QUIET = 0.1
        self.addCleanup(setattr, panes, "QUIET", old)
        p = self.spawn(["sh", "-c", "seq 1 30000; exec sleep 30"])
        self.h.run_until(lambda: p.vt.top >= 30000 - 24)
        self.h.run_until(lambda: p.hk_timer is None and p.vt.history_stats()["raw_blocks"] == 0)
        st = p.vt.history_stats()
        self.assertGreater(st["blocks"], 0)
        self.assertLessEqual(st["warm_rows"], p.vt.warm_rows + 1024)
        self.assertEqual(self.h.loop.timers(), 0)

    def test_resize_debounced(self):
        p = self.spawn(["sleep", "30"])
        ps = self.h.ps
        ps.resize(p, 100, 30)
        self.assertEqual((p.vt.cols, p.vt.rows), (100, 30))  # leading edge: at once
        ps.resize(p, 90, 20)
        ps.resize(p, 70, 10)
        self.assertEqual((p.vt.cols, p.vt.rows), (100, 30))
        self.assertIsNotNone(p.resize_timer)
        t0 = time.monotonic()
        self.h.run_until(lambda: p.vt.cols == 70)
        self.assertGreaterEqual(time.monotonic() - t0, 0.03)
        self.assertEqual(p.vt.rows, 10)
        from console_ui import ptyproc
        self.assertEqual(ptyproc.get_size(ps.host._panes[p.id].fd), (70, 10))


if __name__ == "__main__":
    unittest.main()
