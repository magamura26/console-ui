"""U5.5: the reader thread's drain on its own, pure Python against the
Rust core's ``pty_drain_wait``.

    python3 apps/conmux/bench/drain.py [--mb 100] [--reps 3] [--yes 5]

Method. A program on a bare 200x60 PTY whose master a thread drains the
way ``conmux.host._Reader.run`` does: wait for input with a 250 ms limit,
then read until EAGAIN, end of file or 256 KiB, hand the chunk over (here:
counted and dropped). Two loops: ``py`` (``select.poll``, then ``os.read``
per read, each releasing and retaking the GIL) and ``native``
(``console_ui_core.pty_drain_wait``: one GIL release per chunk). The main
thread meanwhile is one of: ``idle`` (blocked in ``join``); ``feed``, a
stand-in for the server's loop thread under a flood: pure-Python work
(holds the GIL) alternating with ``zlib.compress`` of 64 KiB at level 1
(releases it), about half and half as `Vt.feed` with history compression
measured at X5.3; ``busy``, pure-Python work only (the GIL is free only at
the interpreter's 5 ms switch points; ``yes`` rows only, a 100 MB `cat`
takes minutes there with the Python loop). Rows: ``cat FILE`` of the
throughput.py file (written and cached before any clock; clock from spawn
to end of file; MB/s = file bytes / s), and ``yes`` for N seconds (bytes,
reads and chunks per second, process CPU per second, both threads).
"""
import argparse
import os
import select
import signal
import sys
import threading
import time
import zlib

import common
import throughput
from common import PtyProc

COLS, ROWS = 200, 60
CHUNK = 256 << 10
READ = 65536
BLOCK = b""                         # 64 KiB of the test file, set in main


def reader_py(fd, stats, stop):
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    while not stop:
        r = poller.poll(250)
        if not r:
            continue
        n = 0
        while n < CHUNK:
            try:
                b = os.read(fd, READ)
            except BlockingIOError:
                break
            except InterruptedError:
                continue
            except OSError:
                stats[0] += n
                return
            if not b:
                stats[0] += n
                return
            n += len(b)
            stats[1] += 1
        stats[0] += n
        stats[2] += 1


def reader_native(fd, stats, stop):
    from console_ui import _accel
    wait = _accel.core.pty_drain_wait
    while not stop:
        data, state, reads = wait(fd, -1, 250, CHUNK, READ)
        stats[0] += len(data)
        stats[1] += reads
        stats[2] += 1
        if state == 2:
            return


def work(mode, until):
    """The main thread's load until ``until()``; returns (python s, zlib s)."""
    tp = tz = 0.0
    pc = time.perf_counter
    x = 0
    while not until():
        t = pc()
        for i in range(40000):
            x += i
        t2 = pc()
        tp += t2 - t
        if mode == "feed":
            zlib.compress(BLOCK, 1)
            tz += pc() - t2
    return tp, tz


def run(argv, loop, mode, secs=None):
    p = PtyProc(argv, COLS, ROWS, None, answer_queries=False)
    stats = [0, 0, 0]               # bytes, reads, chunks
    stop = []
    done = threading.Event()
    fn = reader_native if loop == "native" else reader_py
    t0 = time.perf_counter()
    c0 = os.times()
    th = threading.Thread(target=lambda: (fn(p.fd, stats, stop), done.set()))
    th.start()
    split = (0.0, 0.0)
    if secs is not None:
        end = t0 + secs
        if mode == "idle":
            common.pause(secs)
        else:
            split = work(mode, lambda: time.perf_counter() >= end)
        t1 = time.perf_counter()
        c1 = os.times()
        stop.append(1)
        os.kill(p.pid, signal.SIGKILL)
        th.join()
    else:
        if mode != "idle":
            split = work(mode, done.is_set)
        th.join()
        t1 = time.perf_counter()
        c1 = os.times()
    p.close()
    cpu = (c1.user - c0.user) + (c1.system - c0.system)
    return {"s": t1 - t0, "bytes": stats[0], "reads": stats[1], "chunks": stats[2], "cpu": cpu,
            "py_s": split[0], "zlib_s": split[1]}


def main():
    global BLOCK
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=int, default=100)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--yes", type=float, default=5.0)
    a = ap.parse_args()
    print(common.header("conmux U5.5: reader-thread drain, %d MB cat and yes" % a.mb,
                        __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    from console_ui import _accel
    if getattr(_accel.core, "pty_drain_wait", None) is None:
        raise SystemExit("the Rust core with pty_drain_wait does not load")
    print("core: %s" % _accel.core.__file__)
    path = throughput.make_file(a.mb)
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        BLOCK = f.read(64 << 10)
    res = {}

    def show(rep, key, r, rate):
        res.setdefault(key, []).append(r)
        split = ""
        if r["py_s"]:
            split = "  main py/zlib %.0f/%.0f %%" % (r["py_s"] * 100 / r["s"], r["zlib_s"] * 100 / r["s"])
        print("  rep %d %-22s %6.3f s %6.1f MB/s  reads/s %7.0f  chunks/s %6.0f  cpu %.2f s/s%s  %s" % (
            rep + 1, key, r["s"], r["bytes"] / 1e6 / r["s"] if rate else size / 1e6 / r["s"],
            r["reads"] / r["s"], r["chunks"] / r["s"], r["cpu"] / r["s"], split, common.uptime()))
        sys.stdout.flush()

    for rep in range(a.reps):
        for mode in ("idle", "feed"):
            for loop in ("py", "native"):
                r = run(["cat", path], loop, mode)
                assert r["bytes"] >= size, (r, size)
                show(rep, "cat %s %s" % (loop, mode), r, False)
        for mode in ("feed", "busy"):
            for loop in ("py", "native"):
                show(rep, "yes %s %s" % (loop, mode), run(["yes"], loop, mode, secs=a.yes), True)
    print()
    print("%-22s %10s %10s %12s %12s %10s" % ("variant", "best MB/s", "med MB/s", "reads/s med",
                                              "chunks/s med", "cpu s/s med"))
    for key, rs in res.items():
        mbs = [r["bytes"] / 1e6 / r["s"] for r in rs]
        print("%-22s %10.1f %10.1f %12.0f %12.0f %10.2f" % (
            key, max(mbs), common.median(mbs), common.median([r["reads"] / r["s"] for r in rs]),
            common.median([r["chunks"] / r["s"] for r in rs]), common.median([r["cpu"] / r["s"] for r in rs])))


if __name__ == "__main__":
    main()
