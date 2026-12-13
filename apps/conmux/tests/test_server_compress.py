"""X5.6: history compression off the loop thread (conmux.compress), and the
allocator trim after a flood (conmux.memtrim).

The thread exists only while there are blocks: it starts with one and ends
after a quiet interval. Results come back on the loop thread, to the pane
they belong to if it still lives. A pane killed, a server shut down or
killed (``kill-server``) with blocks on the way ends cleanly. The history a
flood leaves is the same lines, in order, with nothing lost. An idle server
has no thread and no timer and uses no CPU."""
import os
import sys
import tempfile
import threading
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from console_ui import vt as _vt
    from console_ui import vt_history
    from conmux import compress, memtrim, panes, spill
    from conmux.loop import Loop
    from tests.test_server_panes import Harness

SMALL = {"history_limit": 1 << 40, "history_bytes": 256 << 10, "warm_rows": 2000}


def workers():
    return [t for t in threading.enumerate() if t.name == "conmux-compress"]


def raw_block(first, n=200, width=60):
    texts = ["%d %s" % (first + i, "x" * (width - 8)) for i in range(n)]
    return vt_history.pack_block(first, texts, [b""] * n, [(0, 0, 0, 0, 0)], [""])


class Gate(object):
    """Stands in for ``vt_history.compress_block``: holds every block for
    up to ``hold`` seconds, or until ``open`` is called."""

    def __init__(self, test, hold=0.4):
        self.event = threading.Event()
        self.hold = hold
        self.calls = 0
        self.real = vt_history.compress_block
        vt_history.compress_block = self
        test.addCleanup(self.close)

    def __call__(self, data):
        if data[:4] != vt_history.ZIP and threading.current_thread().name == "conmux-compress":
            self.calls += 1
            self.event.wait(self.hold)
        return self.real(data)

    def open(self):
        self.event.set()

    def close(self):
        self.event.set()
        vt_history.compress_block = self.real


@unittest.skipUnless(LINUX, "Linux only")
class TestCompressor(unittest.TestCase):
    def setUp(self):
        self.loop = Loop()
        self.addCleanup(self.loop.close)
        self.got = []
        self.comp = compress.Compressor(self.loop, self.deliver)
        self.addCleanup(self.comp.close)
        self.main = threading.current_thread()

    def deliver(self, pane_id, token, data):
        self.assertIs(threading.current_thread(), self.main)
        self.got.append((pane_id, token, data))

    def run_until(self, pred, timeout=20.0):
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            self.assertGreater(left, 0, "timed out")
            self.loop.run_once(min(left, 0.5))

    def test_nothing_exists_before_the_first_block(self):
        self.assertEqual((workers(), self.comp._r, self.loop.timers()), ([], -1, 0))
        self.assertFalse(self.comp.busy)

    def test_blocks_come_back_compressed_on_the_loop_thread(self):
        blocks = [raw_block(1000 * i) for i in range(40)]
        for i, b in enumerate(blocks):
            self.comp.submit(7, i, b)
        self.assertEqual(len(workers()), 1)
        self.run_until(lambda: len(self.got) == 40)
        self.assertEqual(self.got, [(7, i, vt_history.compress_block(b))
                                    for i, b in enumerate(blocks)])
        st = self.comp.stats()
        self.assertEqual((st["blocks"], st["delivered"], st["threads"], st["queued"]),
                         (40, 40, 1, 0))
        self.assertEqual(st["bytes_in"], sum(map(len, blocks)))
        self.assertLess(st["bytes_out"], st["bytes_in"])

    def test_the_thread_ends_when_quiet_and_starts_again(self):
        self.comp.submit(1, 1, raw_block(0))
        self.run_until(lambda: len(self.got) == 1)
        t = workers()
        self.assertEqual(len(t), 1)
        t[0].join(compress.QUIET + 5)
        self.assertEqual(workers(), [])
        self.assertFalse(self.comp.busy)
        self.assertEqual(self.comp.stats()["alive"], 0)
        # idle: no timer, and nothing wakes the loop
        self.assertEqual(self.loop.timers(), 0)
        t0 = time.monotonic()
        self.loop.run_once(0.4)
        self.assertGreaterEqual(time.monotonic() - t0, 0.35)
        self.comp.submit(1, 2, raw_block(500))
        self.run_until(lambda: len(self.got) == 2)
        self.assertEqual(self.comp.stats()["threads"], 2)
        self.assertEqual([g[1] for g in self.got], [1, 2])

    def test_forget_drops_the_blocks_of_a_pane(self):
        gate = Gate(self, hold=30)
        for i in range(6):
            self.comp.submit(1 + i % 2, i, raw_block(1000 * i))
        end = time.monotonic() + 10
        while not gate.calls and time.monotonic() < end:
            support.wait_fd(self.comp._r, 0.01)     # the thread has the first block
        self.assertEqual(gate.calls, 1)
        self.comp.forget(1)                         # panes 1: tokens 0 (in hand), 2, 4
        self.assertEqual(self.comp.stats()["queued"], 3)
        gate.open()
        self.run_until(lambda: len(self.got) == 4)
        self.assertEqual(sorted((p, t) for p, t, _d in self.got),
                         [(1, 0), (2, 1), (2, 3), (2, 5)])
        self.comp.forget(99)                        # nothing of it: no error

    def test_a_block_that_cannot_be_compressed_comes_back_as_none(self):
        real = vt_history.compress_block

        def bad(data):
            raise MemoryError("no")
        vt_history.compress_block = bad
        self.addCleanup(setattr, vt_history, "compress_block", real)
        self.comp.submit(3, 9, raw_block(0))
        self.run_until(lambda: self.got)
        self.assertEqual(self.got, [(3, 9, None)])

    def test_close_with_blocks_on_the_way(self):
        gate = Gate(self, hold=0.3)
        for i in range(20):
            self.comp.submit(1, i, raw_block(1000 * i))
        r = self.comp._r
        self.assertGreater(r, 0)
        t0 = time.monotonic()
        self.comp.close()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(workers(), [])
        self.assertLessEqual(gate.calls, 1)         # the rest of the queue was dropped
        self.assertEqual((self.comp._r, self.comp._w, self.loop.watching(r)), (-1, -1, 0))
        self.loop.run_once(0.05)
        self.assertEqual(self.got, [])              # no result after close
        with self.assertRaises(RuntimeError):
            self.comp.submit(1, 99, raw_block(0))
        self.comp.close()                           # twice is fine

    def test_close_before_any_block(self):
        self.comp.close()
        self.assertEqual(workers(), [])


@unittest.skipUnless(LINUX, "Linux only")
class TestPanes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self.stores = {}
        self.h = Harness(self, history=SMALL, spill_factory=self.store)

    def store(self, pane_id):
        st = self.stores[pane_id] = spill.SpillStore(self.tmp, "t", pane_id)
        return st

    def spawn(self, argv, cols=40, rows=10):
        return self.h.ps.spawn(argv, cols, rows, [], self.tmp)

    @property
    def comp(self):
        return self.h.ps.compressor

    def numbers(self, pane):
        """Every line the pane ever printed, spilled or in memory or on
        the screen, as integers."""
        lines = []
        st = pane.spill
        if st is not None and st.oldest() is not None:
            for _first, rows, _s, _l in st.decoded(0, pane.vt.history_first):
                lines.extend(t for t, _r in rows)
        lines += pane.vt.history_text() + [l.rstrip() for l in pane.vt.text()]
        while lines and not lines[-1]:
            lines.pop()
        return [int(l) for l in lines]

    def test_a_flood_is_compressed_on_the_thread_and_loses_nothing(self):
        n = 600000
        p = self.spawn(["sh", "-c", "seq 1 %d; exec sleep 30" % n])
        seen = []
        self.h.run_until(lambda: (seen.append(len(workers())), p.vt.top + 10 >= n)[1],
                         timeout=120)
        self.assertEqual(max(seen), 1)              # one thread, while there were blocks
        st = self.comp.stats()
        self.assertGreater(st["blocks"], 10)
        # every answer is in, each block once: spilled, or in memory
        self.h.run_until(lambda: not p.vt.history_stats()["pending_blocks"])
        self.assertEqual(self.comp.stats()["delivered"], st["blocks"])
        sp = p.spill.stats()
        self.assertGreater(sp["blocks"], 5)
        self.assertEqual(p.spill.end(), p.vt.history_first)     # no gap, no overlap
        self.assertEqual(self.numbers(p), list(range(1, n + 1)))
        self.assertLessEqual(p.vt.history_stats()["cold_bytes"], SMALL["history_bytes"])
        self.assertEqual(p.vt.compress_errors, 0)
        self.assertEqual(self.h.loop.errors, 0)
        sys.stderr.write("\n[flood of %d lines: %d blocks to the thread, %d spilled, "
                         "%d thread start(s)] " % (n, st["blocks"], sp["blocks"], st["threads"]))
        # quiet: the thread ends, housekeeping ends, nothing is left to wake the loop
        self.h.run_until(lambda: not workers() and p.hk_timer is None
                         and self.h.loop.timers() == 0, timeout=30)
        self.assertFalse(self.comp.busy)
        t0 = time.monotonic()
        self.h.loop.run_once(0.5)
        self.assertGreaterEqual(time.monotonic() - t0, 0.45)
        self.assertEqual(p.vt.history_stats()["raw_blocks"], 0)
        self.assertEqual(self.numbers(p), list(range(1, n + 1)))

    def test_small_blocks_stay_in_the_feed(self):
        p = self.spawn(["yes"])                 # 4 096 lines of "y": a block of 25 kB
        zipped = lambda: sum(1 for b in p.vt._cold if b[2][:4] == vt_history.ZIP)
        self.h.run_until(lambda: zipped() > 20, timeout=60)
        self.assertLess(max(len(b[2]) for b in p.vt._cold if b[2][:4] != vt_history.ZIP),
                        panes.COMPRESS_MIN)
        self.assertEqual((self.comp.blocks, self.comp.starts, workers()), (0, 0, []))
        self.assertEqual((p.vt.compress_errors, len(p.vt._hpend)), (0, 0))
        self.assertEqual(self.h.loop.errors, 0)
        self.h.ps.kill(p)

    def test_results_go_to_the_pane_they_came_from(self):
        a = self.spawn(["sh", "-c", "seq 1 250000; exec sleep 30"])
        b = self.spawn(["sh", "-c", "seq 1000001 1250000; exec sleep 30"])
        self.h.run_until(lambda: a.vt.top + 10 >= 250000 and b.vt.top + 10 >= 250000,
                         timeout=120)
        self.h.run_until(lambda: not a.vt.history_stats()["pending_blocks"]
                         and not b.vt.history_stats()["pending_blocks"])
        self.assertEqual(self.numbers(a), list(range(1, 250001)))
        self.assertEqual(self.numbers(b), list(range(1000001, 1250001)))
        self.assertGreater(self.comp.stats()["blocks"], 4)
        self.assertEqual((a.vt.compress_errors, b.vt.compress_errors, self.h.loop.errors),
                         (0, 0, 0))

    def test_kill_a_pane_with_blocks_on_the_way(self):
        gate = Gate(self, hold=30)
        p = self.spawn(["yes", "y" * 30])
        other = self.spawn(["sh", "-c", "seq 1 150000; exec sleep 30"])
        self.h.run_until(lambda: len(p.vt._hpend) == _vt.PENDING_MAX, timeout=60)
        self.assertEqual(len(workers()), 1)
        queued = self.comp.stats()["queued"]
        self.assertGreater(queued, 0)
        pid, vt = p.pid, p.vt
        self.h.ps.kill(p)
        self.assertNotIn(p.id, self.h.ps.panes)
        self.assertTrue(all(j[0] != p.id for j in self.comp._jobs))    # its queue is dropped
        self.assertTrue(support.wait_exit(pid, 10))
        delivered = self.comp.delivered
        gate.open()
        # the block that was in hand comes back and finds no pane
        self.h.run_until(lambda: self.comp.delivered > delivered
                         and other.vt.top + 10 >= 150000, timeout=60)
        self.h.run_until(lambda: not other.vt.history_stats()["pending_blocks"])
        self.assertEqual(self.h.loop.errors, 0)
        self.assertEqual(len(vt._hpend), _vt.PENDING_MAX)       # nobody touched the dead pane
        self.assertEqual(self.numbers(other), list(range(1, 150001)))
        self.h.run_until(lambda: not workers(), timeout=10)
        self.assertEqual(self.h.exits, {})

    def test_a_pane_that_exits_with_blocks_on_the_way(self):
        gate = Gate(self, hold=30)
        p = self.spawn(["seq", "1", "300000"])
        self.h.run_until(lambda: p.id in self.h.exits, timeout=60)     # forgotten by the harness
        self.assertEqual(self.h.exits[p.id], 0)
        self.assertGreater(self.comp.blocks, 0)
        self.assertEqual(self.comp.delivered, 0)        # the thread still holds the first
        self.assertEqual(self.comp.stats()["queued"], 0)        # the rest went with the pane
        gate.open()
        self.h.run_until(lambda: not self.comp.busy, timeout=10)
        self.assertEqual(self.comp.delivered, 1)        # and found no pane
        self.assertEqual(self.h.loop.errors, 0)

    def test_shutdown_with_blocks_on_the_way(self):
        Gate(self, hold=0.3)
        p = self.spawn(["yes", "y" * 30])
        self.h.run_until(lambda: len(p.vt._hpend) == _vt.PENDING_MAX, timeout=60)
        r = self.comp._r
        pid = p.pid
        t0 = time.monotonic()
        self.h.ps.shutdown()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(workers(), [])
        self.assertEqual((self.comp._r, self.h.loop.watching(r)), (-1, 0))
        self.assertEqual(self.h.ps.panes, {})
        self.assertTrue(support.wait_exit(pid, 10))
        self.assertEqual([f for f in os.listdir(self.tmp) if f.endswith(".spill")], [])
        self.h.loop.run_once(0.05)
        self.assertEqual(self.h.loop.errors, 0)

    def test_without_the_thread_the_feed_compresses(self):
        old = panes.COMPRESS_THREAD
        panes.COMPRESS_THREAD = False
        self.addCleanup(setattr, panes, "COMPRESS_THREAD", old)
        h = Harness(self, history=SMALL)
        self.assertIsNone(h.ps.compressor)
        p = h.ps.spawn(["sh", "-c", "seq 1 200000; exec sleep 30"], 40, 10, [], self.tmp)
        h.run_until(lambda: p.vt.top + 10 >= 200000, timeout=60)
        self.assertIsNone(p.vt.on_compress)
        self.assertEqual(workers(), [])
        self.assertGreater(p.vt.history_stats()["blocks"], 0)


@unittest.skipUnless(LINUX, "Linux only")
class TestTrim(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self.calls = []
        self.real = real = memtrim.trim
        memtrim.trim = lambda: (self.calls.append(threading.current_thread().name), real())[1]
        self.addCleanup(setattr, memtrim, "trim", real)
        self.addCleanup(setattr, memtrim, "_fn", memtrim._fn)

    def trimmers(self):
        return [t for t in threading.enumerate() if t.name == "conmux-trim"]

    def test_trim_is_there_on_glibc_and_a_no_op_elsewhere(self):
        import ctypes
        glibc = hasattr(ctypes.CDLL(None), "gnu_get_libc_version")
        self.assertEqual(memtrim.available(), glibc)
        self.assertEqual(self.real(), glibc)
        # a C library without the symbol
        self.addCleanup(setattr, ctypes, "CDLL", ctypes.CDLL)

        class NoTrim(object):
            def __init__(self, name):
                pass
        memtrim._fn = None
        ctypes.CDLL = NoTrim
        self.assertFalse(memtrim.available())
        self.assertFalse(self.real())
        self.assertIs(memtrim._fn, False)                       # looked up once
        t = memtrim.Trimmer()
        t.request()
        self.assertEqual((t.requests, t.runs, t._last, self.trimmers()), (0, 0, None, []))

        def broken(name):
            raise OSError("no dlopen")
        memtrim._fn = None
        ctypes.CDLL = broken
        self.assertFalse(self.real())

    def test_a_trimmer_runs_off_the_calling_thread_and_ends(self):
        gate = threading.Event()
        memtrim.trim = lambda: (self.calls.append(threading.current_thread().name),
                                gate.wait(10), self.real())[2]
        t = memtrim.Trimmer()
        self.assertEqual(self.trimmers(), [])
        t.request()
        self.assertEqual(len(self.trimmers()), 1)
        t.request()                                             # while it runs: once more,
        t.request()                                             # however often it is asked
        self.assertEqual(len(self.trimmers()), 1)
        gate.set()
        t.join(10)
        self.assertEqual(self.trimmers(), [])
        self.assertEqual(self.calls, ["conmux-trim"] * 2)
        self.assertEqual((t.requests, t.runs), (3, 2 if memtrim.available() else 0))
        t.request()                                             # and a new thread later
        t.join(10)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.trimmers(), [])
        t.join()                                                # nothing to wait for

    def test_one_trim_after_the_housekeeping_that_follows_a_flood(self):
        """Housekeeping ends with one trim after a flood, and with none
        after a little output."""
        h = Harness(self, history=SMALL)
        p = h.ps.spawn(["sh", "-c", "seq 1 300000; read x; echo done $x; exec sleep 30"],
                       40, 10, [], self.tmp)
        h.run_until(lambda: p.vt.top + 10 >= 300000, timeout=60)
        self.assertGreaterEqual(p.hk_fed, panes.TRIM_BYTES)
        self.assertEqual(self.calls, [])                        # not while it floods
        h.run_until(lambda: p.hk_timer is None, timeout=30)
        h.ps.trimmer.join(10)
        self.assertEqual(self.calls, ["conmux-trim"])           # off the loop thread
        self.assertEqual((h.ps.trimmer.requests, h.ps.trimmer.runs), (1, 1))
        self.assertEqual(self.trimmers(), [])
        self.assertEqual(p.hk_fed, 0)
        self.assertEqual(h.loop.timers(), 0)
        # a little output: housekeeping runs again and ends without a trim
        h.ps.write(p, b"again\r")
        h.run_until(lambda: "done again" in h.text(p))
        h.run_until(lambda: p.hk_timer is None, timeout=30)
        self.assertEqual((h.ps.trimmer.requests, self.calls), (1, ["conmux-trim"]))
        self.assertEqual(h.loop.timers(), 0)

    def test_no_thread_where_the_c_library_cannot_trim(self):
        memtrim._fn = False
        h = Harness(self, history=SMALL)
        p = h.ps.spawn(["sh", "-c", "seq 1 300000; exec sleep 30"], 40, 10, [], self.tmp)
        h.run_until(lambda: p.vt.top + 10 >= 300000, timeout=60)
        h.run_until(lambda: p.hk_timer is None, timeout=30)
        self.assertEqual((h.ps.trimmer.requests, h.ps.trimmer._last, self.calls), (0, None, []))

    def test_trim_can_be_switched_off(self):
        old = panes.TRIM_BYTES
        panes.TRIM_BYTES = 0
        self.addCleanup(setattr, panes, "TRIM_BYTES", old)
        h = Harness(self, history=SMALL)
        p = h.ps.spawn(["sh", "-c", "seq 1 300000; exec sleep 30"], 40, 10, [], self.tmp)
        h.run_until(lambda: p.vt.top + 10 >= 300000, timeout=60)
        h.run_until(lambda: p.hk_timer is None, timeout=30)
        self.assertEqual((h.ps.trimmer.requests, h.ps.trimmer._last, self.calls), (0, None, []))


def tasks(pid):
    return len(os.listdir("/proc/%d/task" % pid))


@unittest.skipUnless(LINUX, "Linux only")
class TestServer(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        # no flight recorder: its worker thread stays once it has started
        self.srv = support.ServerProc(self.env, "z", extra_env={"CONMUX_FLIGHT_RECORDER": "off"})
        self.addCleanup(self.srv.stop)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=(80, 25))

    def until(self, pred, timeout=60, what="condition"):
        """Ask again every 0.1 s (``RawClient.wait`` asks only when a
        message arrives, and a quiet server sends none)."""
        end = time.monotonic() + timeout
        while not pred():
            self.assertLess(time.monotonic(), end, "timed out waiting for " + what)
            self.c.pump(0.1)

    def test_idle_after_a_flood_no_thread_no_timer_no_cpu(self):
        c = self.c
        self.assertEqual(tasks(self.srv.pid), 1)
        n = 600000
        cmd = ["sh", "-c", "seq 1 %d; exec cat" % n]
        p = c.ok("new", support.spawn(self.env, command=cmd))["pane"]
        peak = [1]

        def done():
            peak[0] = max(peak[0], tasks(self.srv.pid))
            return str(n) in c.ok("capture-pane", {"pane": p})["lines"]
        self.until(done, timeout=120, what="seq")
        st = c.ok("stats")
        # (The Rust emulator is through these 4 MB before the thread has
        # answered: it takes the 8 blocks that may be out, and the feed
        # compresses the others, as the contract of on_compress has it.)
        self.assertGreater(st["compress"]["blocks"], 20 if _vt.Vt is _vt.PyVt else 0)
        self.assertGreater(peak[0], 1)                          # threads while it flooded
        # quiet: reader and compressor end, housekeeping packs and trims, then nothing
        self.until(lambda: (lambda s: s["timers"] == 0 and s["compress"]["alive"] == 0
                            and s["panes"][0]["history"]["raw_blocks"] == 0
                            and tasks(self.srv.pid) == 1)(c.ok("stats")), timeout=30, what="quiet")
        st = c.ok("stats")
        self.assertEqual(st["compress"]["delivered"], st["compress"]["blocks"])
        self.assertEqual(st["trims"], 1)
        c.drain(0.3)
        p1 = c.ok("stats")["passes"]
        ticks = []
        for _ in range(3):
            # the clock is read while nothing is asked of the server; the
            # first window may still be charged the tick of the command before
            t1 = support.proc_cpu_ticks(self.srv.pid)
            self.assertFalse(c.sel.select(3.0))                 # nothing arrives
            ticks.append(support.proc_cpu_ticks(self.srv.pid) - t1)
            if not ticks[-1]:
                break
        self.assertEqual(ticks[-1], 0, ticks)
        st = c.ok("stats")
        self.assertLessEqual(st["passes"] - p1, 2)              # the stats command itself
        self.assertEqual(st["timers"], 0)
        self.assertEqual(tasks(self.srv.pid), 1)
        sys.stderr.write("\n[idle after a flood of %d lines: 1 task, 0 ticks in 3 s, "
                         "%d blocks compressed on the thread, %d trim] "
                         % (n, st["compress"]["blocks"], st["trims"]))
        # the history is whole, from disk and from memory
        (old, m), err = c.page(p, 0, 3)
        self.assertIsNone(err)
        self.assertEqual(["".join(r[0]).rstrip() for r in m.rows], ["1", "2", "3"])
        (old, m), err = c.page(p, n - 2, 2)
        self.assertEqual(["".join(r[0]).rstrip() for r in m.rows], [str(n - 1), str(n)])
        from conmux import proto
        ok, res = c.search(p, "^234567$", flags=proto.SB_REGEX)
        self.assertEqual(res["hits"], [[p, 234566, 0, 6]])

    def test_kill_server_while_blocks_are_compressed(self):
        c = self.c
        p = c.ok("new", support.spawn(self.env, command=["yes", "y" * 60]))["pane"]
        self.until(lambda: c.ok("stats")["compress"]["blocks"] > 20, what="blocks")
        self.assertGreater(tasks(self.srv.pid), 1)
        ok, _res = c.command("kill-server")
        self.assertTrue(ok)
        self.assertEqual(self.srv.wait(20), 0)
        log = self.srv.log()
        self.assertIn("stopped", log)
        self.assertNotIn("Traceback", log)
        self.assertFalse(os.path.exists(self.srv.socket))
        self.assertEqual([f for f in os.listdir(self.env.statedir()) if f.endswith(".spill")], [])

    def test_sigterm_while_blocks_are_compressed(self):
        c = self.c
        c.ok("new", support.spawn(self.env, command=["yes", "y" * 60]))
        self.until(lambda: c.ok("stats")["compress"]["blocks"] > 20, what="blocks")
        self.assertEqual(self.srv.stop(20), 0)
        log = self.srv.log()
        self.assertIn("stopped", log)
        self.assertNotIn("Traceback", log)

    def test_kill_pane_while_its_blocks_are_compressed(self):
        c = self.c
        p = c.ok("new", support.spawn(self.env, command=["yes", "y" * 60]))["pane"]
        c.ok("new-window", support.spawn(self.env, command=["cat"]))
        self.until(lambda: c.ok("stats")["compress"]["blocks"] > 20, what="blocks")
        c.ok("kill-pane", {"pane": p})
        self.until(lambda: (lambda s: s["compress"]["alive"] == 0 and s["timers"] == 0
                            and tasks(self.srv.pid) == 1)(c.ok("stats")), timeout=30, what="quiet")
        st = c.ok("stats")
        self.assertEqual([x["id"] for x in st["panes"] if x["id"] == p], [])
        self.assertTrue(self.srv.alive())
        self.assertNotIn("Traceback", self.srv.log())


if __name__ == "__main__":
    unittest.main()
