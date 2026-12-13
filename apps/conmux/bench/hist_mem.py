"""X5.6: where the memory of a pane with history is (offline, no server).

    python3 apps/conmux/bench/hist_mem.py [--warm 2000,1000,500] [--panes 3]

Method. One process per value of ``warm_rows``. It makes ``--panes``
emulators of 200x60 with the server's history limits (``conmux.core.HISTORY``,
``warm_rows`` replaced), feeds each the file of resources.py (10 000 lines
of 200 characters) in pieces of 200 000 bytes, runs ``housekeep`` to the
end, and reads

    VmRSS                 from /proc/self/status, before the first pane,
                          after housekeeping, and after malloc_trim(0)
    the stored history    history_stats(): warm rows, cold bytes
    pymalloc              sys._debugmallocstats(): arenas in use, bytes in
                          blocks in use, bytes in pools no block uses

and then the time of malloc_trim(0) after one more flood of the same size.
A pool that no block uses is free memory inside an arena (256 KiB) that
Python cannot give back while any other pool of that arena is in use;
malloc_trim does not reach it (pymalloc takes its arenas from mmap).
"""
import argparse
import ctypes
import gc
import os
import subprocess
import sys
import time

import common
import resources


def rss():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1])
    return 0


def pymalloc():
    """``(arenas, bytes in blocks in use, bytes in unused pools)``."""
    r, w = os.pipe()
    old = os.dup(2)
    os.dup2(w, 2)
    try:
        sys._debugmallocstats()
    finally:
        os.dup2(old, 2)
        os.close(old)
        os.close(w)
    data = b""
    while True:
        b = os.read(r, 65536)
        if not b:
            break
        data += b
    os.close(r)
    out = [0, 0, 0]
    keys = ("# arenas allocated current", "# bytes in allocated blocks", "unused pools")
    for line in data.decode("ascii", "replace").splitlines():
        for i, key in enumerate(keys):
            if key in line:
                out[i] = int(line.split("=")[-1].replace(",", ""))
    return out


def one(warm, panes):
    from console_ui.vt import Vt
    from conmux import core
    with open(resources.hist_file(), "rb") as f:
        data = f.read().replace(b"\n", b"\r\n")
    hist = dict(core.HISTORY, warm_rows=warm)
    trim = ctypes.CDLL(None).malloc_trim
    vts = []
    base = rss()
    for _ in range(panes):
        v = Vt(200, 60, **hist)
        for i in range(0, len(data), 200000):
            v.feed(data[i:i + 200000])
        vts.append(v)
    fed = rss()
    for v in vts:
        while v.housekeep():
            pass
    gc.collect()
    kept = rss()
    arenas, used, unused = pymalloc()
    trim(0)
    trimmed = rss()
    st = vts[0].history_stats()
    times = []
    for _ in range(3):
        v = Vt(200, 60, **hist)
        for i in range(0, len(data), 200000):
            v.feed(data[i:i + 200000])
        while v.housekeep():
            pass
        del v
        t = time.perf_counter()
        trim(0)
        times.append((time.perf_counter() - t) * 1e3)
    print("warm_rows %5d: RSS per pane +%d kB fed, +%d kB after housekeeping, +%d kB after "
          "malloc_trim (%+d kB, %+.1f %%)" % (
              warm, (fed - base) / panes, (kept - base) / panes, (trimmed - base) / panes,
              (trimmed - kept) / panes, (trimmed - kept) * 100.0 / (kept - base)))
    print("                 stored per pane %d kB (warm %d rows %d kB, cold %d kB in %d blocks)" % (
        (st["warm_bytes"] + st["cold_bytes"]) / 1024, st["warm_rows"], st["warm_bytes"] / 1024,
        st["cold_bytes"] / 1024, st["blocks"]))
    print("                 pymalloc, whole process: %d arenas (%d kB), %d kB in blocks in use, "
          "%d kB in pools no block uses (%d kB per pane)" % (
              arenas, arenas * 256, used / 1024, unused / 1024, unused / 1024 / panes))
    print("                 malloc_trim(0) after one more flood: %s ms  [%s]" % (
        " ".join("%.2f" % t for t in times), common.uptime()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--warm", default="2000,1000,500")
    ap.add_argument("--panes", type=int, default=3)
    ap.add_argument("--one", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.one is not None:
        one(a.one, a.panes)
        return
    print(common.header("conmux X5.6: memory of %d panes with 10 000 x 200 history, offline"
                        % a.panes, __doc__.split("Method.", 1)[1]))
    resources.hist_file()
    for warm in a.warm.split(","):
        sys.stdout.flush()
        subprocess.run([sys.executable, os.path.abspath(__file__), "--one", warm,
                        "--panes", str(a.panes)], check=True)


if __name__ == "__main__":
    main()
