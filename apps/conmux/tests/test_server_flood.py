"""X5.3: flood mode, a reader thread for a pane that floods (conmux.host).

Output order across switches between the selector and the thread (forced
back and forth during a flood), the switch in and out on its own, EOF and
exit while the thread reads, kill and resize while it reads, an idle host
with no thread, and typing into another pane while one floods.

U5.5: ``TestFlood`` runs on the pure-Python read loops, ``TestFloodNative``
runs the same tests on the Rust core's ``pty_drain`` / ``pty_drain_wait``
(skipped when the core lacks them), and ``TestNativeDrain`` checks those
two against the Python loop: bytes and order, EOF, EIO after the child
exits, the budget and EAGAIN stops, the wait's timeout and wake."""
import os
import random
import select
import sys
import tempfile
import threading
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import host as _host
    from tests.test_server_panes import Harness

BIG = {"history_limit": 1 << 40, "history_bytes": 256 << 20, "warm_rows": 2000}


def readers():
    return [t for t in threading.enumerate() if t.name.startswith("conmux-reader-")]


def native():
    """The core's ``(pty_drain, pty_drain_wait)``, or None."""
    if not LINUX:
        return None
    from console_ui import _accel
    core = _accel.core
    d, w = getattr(core, "pty_drain", None), getattr(core, "pty_drain_wait", None)
    return (d, w) if d is not None and w is not None else None


NATIVE = native()


@unittest.skipUnless(LINUX, "Linux only")
class TestFlood(unittest.TestCase):
    #: the host's drain functions for this class's tests (None: pure Python)
    drains = (None, None)

    def setUp(self):
        old = (_host.NATIVE_DRAIN, _host.NATIVE_DRAIN_WAIT)
        _host.NATIVE_DRAIN, _host.NATIVE_DRAIN_WAIT = self.drains
        self.addCleanup(lambda: setattr(_host, "NATIVE_DRAIN", old[0]))
        self.addCleanup(lambda: setattr(_host, "NATIVE_DRAIN_WAIT", old[1]))
        self.h = Harness(self, history=BIG)
        self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

    def spawn(self, argv, cols=80, rows=24):
        return self.h.ps.spawn(argv, cols, rows, [], self.tmp)

    @property
    def host(self):
        return self.h.ps.host

    def numbers(self, pane):
        """Every line of the pane, history then screen, as integers (the
        blank tail of the screen left out)."""
        lines = pane.vt.history_text() + [l.rstrip() for l in pane.vt.text()]
        while lines and not lines[-1]:
            lines.pop()
        return [int(l) for l in lines]

    def test_order_kept_across_forced_switches(self):
        n = 300000
        p = self.spawn(["seq", "1", str(n)], cols=40, rows=10)
        old = _host.FLOOD_THREAD
        _host.FLOOD_THREAD = False              # only the forced switches below
        self.addCleanup(setattr, _host, "FLOOD_THREAD", old)
        ins = outs = 0
        end = time.monotonic() + 60
        while p.id not in self.h.exits:
            self.assertLess(time.monotonic(), end, "timed out")
            self.h.loop.run_once(0.5)
            if p.id in self.h.exits:
                break
            if self.host.flooding(p.id):
                self.host.set_flood(p.id, False)
                outs += 1
            else:
                self.host.set_flood(p.id, True)
                ins += 1
        self.assertGreaterEqual(ins, 5)
        self.assertGreaterEqual(outs, 5)
        self.assertEqual(self.numbers(p), list(range(1, n + 1)))
        self.assertEqual(self.h.exits[p.id], 0)
        self.assertEqual(readers(), [])

    def test_switches_in_on_its_own_and_back_when_quiet(self):
        path = os.path.join(self.tmp, "nums.txt")
        with open(path, "w") as f:
            f.write("".join("%d\n" % i for i in range(1, 400001)))
        # cat, then quiet with the process alive: the thread must hand back
        p = self.spawn(["sh", "-c", "cat %s; exec sleep 30" % path], cols=40, rows=10)
        self.h.run_until(lambda: p.vt.top + 10 >= 400000 and self.host.switches >= 1
                         and not self.host.flooding(p.id), timeout=60)
        self.assertEqual(self.numbers(p), list(range(1, 400001)))
        self.h.run_until(lambda: not readers())
        # back on the selector, which reads what comes next
        import selectors
        fd = self.host._panes[p.id].fd
        self.assertTrue(self.h.loop.watching(fd) & selectors.EVENT_READ)
        self.assertEqual(readers(), [])

    def test_exit_while_the_thread_reads(self):
        n = 200000
        p = self.spawn(["seq", "1", str(n)], cols=40, rows=10)
        self.h.run_until(lambda: p.feeds >= 1)
        self.host.set_flood(p.id, True)
        self.h.run_until(lambda: p.id in self.h.exits, timeout=60)
        self.assertEqual(self.h.exits[p.id], 0)
        self.assertEqual(self.numbers(p), list(range(1, n + 1)))
        self.assertEqual(readers(), [])

    def test_kill_and_resize_while_the_thread_reads(self):
        p = self.spawn(["yes"], cols=40, rows=10)
        self.h.run_until(lambda: p.feeds >= 1)
        self.host.set_flood(p.id, True)
        self.assertTrue(self.host.flooding(p.id))
        self.h.run_until(lambda: p.feeds >= 10)
        self.h.ps.resize(p, 60, 12)
        from console_ui import ptyproc
        self.assertEqual(ptyproc.get_size(self.host._panes[p.id].fd), (60, 12))
        self.h.run_until(lambda: p.feeds >= 20)
        self.assertEqual(len(readers()), 1)
        pid = p.pid
        self.h.ps.kill(p)
        self.assertEqual(readers(), [])          # halted and joined by kill
        self.assertTrue(support.wait_exit(pid, 10))
        self.h.run_until(lambda: not self.host._killed)
        self.assertEqual(self.h.exits, {})

    def test_backpressure_bounds_the_queue(self):
        old = _host.FLOOD_QUEUE
        _host.FLOOD_QUEUE = 64 << 10
        self.addCleanup(setattr, _host, "FLOOD_QUEUE", old)
        p = self.spawn(["yes"], cols=40, rows=10)
        self.h.run_until(lambda: p.feeds >= 1)
        self.host.set_flood(p.id, True)
        rd = self.host._panes[p.id].reader
        # the loop does not take anything: the thread must stop reading
        end = time.monotonic() + 5
        while time.monotonic() < end and rd.queued < _host.FLOOD_QUEUE:
            support.wait_fd(self.host._wake_r, 0.05)
        reads = rd.reads
        support.wait_fd(rd._r, 0.3)             # a pause: no reads while full
        self.assertEqual(rd.reads, reads)
        self.assertLess(rd.queued, _host.FLOOD_QUEUE + _host.FLOOD_CHUNK + 1)
        self.h.run_until(lambda: p.feeds >= 20)  # taking resumes the thread
        self.assertGreater(rd.reads, reads)
        self.h.ps.kill(p)

    def test_idle_host_runs_no_thread(self):
        p = self.spawn(["sh", "-c", "seq 1 100000; exec sleep 30"], cols=40, rows=10)
        self.h.run_until(lambda: p.vt.top + 10 >= 100000)
        self.h.run_until(lambda: not readers() and not self.host.flooding(p.id))
        # quiet, housekeeping done: the loop waits with no timer, no thread
        self.h.run_until(lambda: p.hk_timer is None and self.h.loop.timers() == 0, timeout=30)
        t0 = time.monotonic()
        self.h.loop.run_once(0.5)               # nothing wakes it before the limit
        self.assertGreaterEqual(time.monotonic() - t0, 0.45)
        self.assertEqual(readers(), [])

    def test_typing_while_another_pane_floods_in_thread_mode(self):
        flood = self.spawn(["yes"], cols=200, rows=60)
        typing = self.spawn(["cat"])
        self.h.run_until(lambda: flood.feeds > 5)
        self.host.set_flood(flood.id, True)
        lat = []
        for i in range(200):
            want = typing.vt.gen
            t0 = time.perf_counter()
            self.h.ps.write(typing, b"x" if i % 50 else b"\r")
            self.h.run_until(lambda: typing.vt.gen > want, timeout=5)
            lat.append(time.perf_counter() - t0)
        self.assertTrue(self.host.flooding(flood.id))
        lat.sort()
        p50, p99 = lat[len(lat) // 2] * 1e3, lat[int(len(lat) * 0.99)] * 1e3
        sys.stderr.write("\n[echo while yes floods in thread mode: p50 %.2f ms, p99 %.2f ms] "
                         % (p50, p99))
        self.assertLess(p50, 20)
        self.assertLess(p99, 60)


@unittest.skipUnless(NATIVE, "the Rust core has no pty_drain")
class TestFloodNative(TestFlood):
    drains = NATIVE or (None, None)


def py_drain(fd, budget, chunk=65536):
    """The pure-Python loop of ``LocalPtyHost._drain``, as
    ``(data, state, reads)`` like ``pty_drain``."""
    parts = []
    n = 0
    state = _host.DRAIN_BUDGET
    while n < budget:
        try:
            b = os.read(fd, chunk if budget - n > chunk else budget - n)
        except BlockingIOError:
            state = _host.DRAIN_AGAIN
            break
        except InterruptedError:
            continue
        except OSError:
            state = _host.DRAIN_EOF
            break
        if not b:
            state = _host.DRAIN_EOF
            break
        parts.append(b)
        n += len(b)
    return b"".join(parts), state, len(parts)


def seq_bytes(n):
    return b"".join(b"%d\r\n" % i for i in range(1, n + 1))


@unittest.skipUnless(NATIVE, "the Rust core has no pty_drain")
class TestNativeDrain(unittest.TestCase):
    def setUp(self):
        from console_ui import ptyproc
        self.ptyproc = ptyproc
        self.drain, self.drain_wait = NATIVE

    def raw_pty(self):
        """A master (non-blocking) and its slave in raw mode, no child."""
        import tty
        m, s = os.openpty()
        tty.setraw(s)
        os.set_blocking(m, False)
        self.addCleanup(self._close, m)
        self.addCleanup(self._close, s)
        return m, s

    @staticmethod
    def _close(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def spawn(self, argv):
        pid, fd = self.ptyproc.spawn(argv, 80, 24, cwd="/tmp")
        os.set_blocking(fd, False)
        self.addCleanup(self._close, fd)
        self.addCleanup(self._reap, pid)
        return pid, fd

    @staticmethod
    def _reap(pid):
        try:
            os.kill(pid, 9)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass

    def read_all(self, fd, pick, timeout=60):
        """Drain ``fd`` to end of file, ``pick()`` choosing the drain and
        its budget for each readable pass; returns (data, passes)."""
        out = []
        passes = []
        end = time.monotonic() + timeout
        while True:
            self.assertLess(time.monotonic(), end, "timed out")
            r, _w, _x = select.select([fd], [], [], 1.0)
            if not r:
                continue
            fn, budget = pick()
            data, state, reads = fn(fd, budget)
            self.assertLessEqual(len(data), budget)
            if data:
                self.assertGreaterEqual(reads, 1)
            out.append(data)
            passes.append((fn, state))
            if state == _host.DRAIN_EOF:
                return b"".join(out), passes

    def test_seq_equal_to_the_python_drain(self):
        n = 300000
        want = seq_bytes(n)
        got = {}
        for name, fn in (("py", py_drain), ("native", self.drain)):
            _pid, fd = self.spawn(["seq", "1", str(n)])
            got[name], _p = self.read_all(fd, lambda fn=fn: (fn, 65536))
        self.assertEqual(len(got["py"]), len(want))
        self.assertEqual(got["py"], want)
        self.assertEqual(got["native"], want)

    def test_seq_with_the_two_drains_mixed(self):
        # each pass picks the Python loop or the native one and a random
        # budget: the bytes still come out whole and in order
        n = 300000
        rnd = random.Random(55)
        fns = (py_drain, self.drain)
        _pid, fd = self.spawn(["seq", "1", str(n)])
        data, passes = self.read_all(fd, lambda: (rnd.choice(fns), rnd.choice((1, 51, 1500, 4096, 65536, 1 << 20))))
        self.assertEqual(data, seq_bytes(n))
        used = set(fn for fn, _s in passes)
        self.assertEqual(used, set(fns))
        states = set(s for _f, s in passes)
        self.assertIn(_host.DRAIN_BUDGET, states)

    def test_eagain_on_an_empty_pty(self):
        m, _s = self.raw_pty()
        self.assertEqual(self.drain(m, 65536), (b"", _host.DRAIN_AGAIN, 0))
        self.assertEqual(py_drain(m, 65536), (b"", _host.DRAIN_AGAIN, 0))

    def test_eagain_after_the_data(self):
        m, s = self.raw_pty()
        msg = bytes(range(256)) * 40
        os.write(s, msg)
        self.assertTrue(support.wait_fd(m, 5))
        got = b""
        end = time.monotonic() + 5
        while len(got) < len(msg) and time.monotonic() < end:
            data, state, reads = self.drain(m, 1 << 20)
            self.assertEqual(state, _host.DRAIN_AGAIN)
            got += data
            support.wait_fd(m, 0.2)
        self.assertEqual(got, msg)

    def test_budget_stop(self):
        m, s = self.raw_pty()
        os.write(s, b"x" * 3000)
        self.assertTrue(support.wait_fd(m, 5))
        data, state, reads = self.drain(m, 1000)
        self.assertEqual((data, state), (b"x" * 1000, _host.DRAIN_BUDGET))
        data, state, reads = self.drain(m, 1000, 300)        # chunk 300: 4 reads
        self.assertEqual((data, state, reads), (b"x" * 1000, _host.DRAIN_BUDGET, 4))
        self.assertEqual(self.drain(m, 0), (b"", _host.DRAIN_BUDGET, 0))

    def test_eio_when_the_slave_closes(self):
        m, s = self.raw_pty()
        os.write(s, b"last words")
        os.close(s)
        data, state, _r = self.drain(m, 65536)
        self.assertEqual((data, state), (b"last words", _host.DRAIN_EOF))
        self.assertEqual(self.drain(m, 65536), (b"", _host.DRAIN_EOF, 0))

    def test_eio_after_the_child_exits(self):
        pid, fd = self.spawn(["printf", "a%sb", "0123456789" * 500])
        _p, st = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(st), 0)
        data, passes = self.read_all(fd, lambda: (self.drain, 1 << 20), timeout=10)
        self.assertEqual(data, b"a" + b"0123456789" * 500 + b"b")
        self.assertEqual(passes[-1][1], _host.DRAIN_EOF)
        with self.assertRaises(OSError):         # what the Python loop sees: EIO
            os.read(fd, 10)

    def test_eof_on_a_zero_read(self):
        import socket
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        a.setblocking(False)
        b.sendall(b"bye")
        b.close()
        self.assertEqual(self.drain(a.fileno(), 100), (b"bye", _host.DRAIN_EOF, 1))
        self.assertEqual(py_drain(a.fileno(), 100), (b"", _host.DRAIN_EOF, 0))

    def test_wait_timeout_woken_ready(self):
        m, s = self.raw_pty()
        r, w = os.pipe()
        self.addCleanup(self._close, r)
        self.addCleanup(self._close, w)
        t0 = time.monotonic()
        self.assertEqual(self.drain_wait(m, r, 50, 65536), (b"", _host.DRAIN_TIMEOUT, 0))
        self.assertGreaterEqual(time.monotonic() - t0, 0.045)
        os.write(s, b"hello")
        data, state, reads = self.drain_wait(m, r, 5000, 65536)
        self.assertEqual((data, state, reads), (b"hello", _host.DRAIN_AGAIN, 1))
        os.write(s, b"more")
        os.write(w, b"x")                        # the wake fd wins; nothing read
        self.assertEqual(self.drain_wait(m, r, 5000, 65536), (b"", _host.DRAIN_WOKEN, 0))
        self.assertEqual(self.drain_wait(m, -1, 5000, 65536)[:2], (b"more", _host.DRAIN_AGAIN))
        os.close(s)
        self.assertEqual(self.drain_wait(m, -1, 5000, 65536), (b"", _host.DRAIN_EOF, 0))

    def test_wait_releases_the_gil(self):
        # a thread blocked in pty_drain_wait does not stop this one
        m, s = self.raw_pty()
        r, w = os.pipe()
        self.addCleanup(self._close, r)
        self.addCleanup(self._close, w)
        res = []
        t = threading.Thread(target=lambda: res.append(self.drain_wait(m, r, 10000, 65536)))
        t.start()
        n = 0
        t0 = time.monotonic()
        while time.monotonic() - t0 < 0.2:
            n += 1
        os.write(w, b"x")
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(res, [(b"", _host.DRAIN_WOKEN, 0)])
        self.assertGreater(n, 1000)

    def test_closed_fd_is_end_of_file(self):
        # as the Python loop: any read error but EAGAIN / EINTR ends the
        # output (EBADF here); poll reports a closed fd (POLLNVAL), so the
        # wait drains it too
        r, w = os.pipe()
        os.close(r)
        os.close(w)
        self.assertEqual(self.drain(r, 10), (b"", _host.DRAIN_EOF, 0))
        self.assertEqual(py_drain(r, 10), (b"", _host.DRAIN_EOF, 0))
        self.assertEqual(self.drain_wait(r, -1, 1000, 10), (b"", _host.DRAIN_EOF, 0))

if __name__ == "__main__":
    unittest.main()
