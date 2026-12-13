"""F1.1 file-system service: listing speed, packed memory, and key latency
of a pane while a huge directory is listed.

    python3 apps/conmux/bench/fs_list.py [--entries 20000] [--big 200000]
                                         [--keys 500] [--reps 2]

1. Listing, warm cache: a directory of ``--entries`` empty files under
   /tmp (ext4 on WSL). Through a real server and a raw protocol client:
   "first rows" = LS_OPEN sent -> FS_ROWS of the first 50 rows received
   (names, types, sorted); "all stats" = LS_OPEN sent -> FS_EVENT with
   LS_DONE received. One cold-ish run first (discarded), then 7 runs;
   median and max. Targets: <= 30 ms / <= 100 ms.
2. Packed listing memory: the server's own count (``fs-status`` ->
   ``bytes``: ``sys.getsizeof`` of the names, offsets, types, flags,
   sizes, mtimes, modes and order arrays) / entries. Target <= 60 B.
3. Key latency of a pane while ``--big`` entries are listed again and
   again by another client (open, wait for LS_DONE, close, repeat): the
   X5.2 set-up (``latency.py``: headless conmux client, ECHO pane beside
   an idle shell, keys 10-30 ms after the previous echo), the server's
   INPUT-to-frame time (stats ``key_us``) and the client's key-to-frame
   ("recv"), before (nothing listing) and during, ``--reps`` times each
   in turn on fresh servers. Target: unchanged.
"""
import argparse
import os
import shutil
import sys
import tempfile
import threading
import time

import common
import latency

from tests import support                       # noqa: E402  (common set the path)
from tests.fs_support import FsClient           # noqa: E402
from conmux import proto                        # noqa: E402


def make_dir(n, root):
    d = os.path.join(root, "d%d" % n)
    os.mkdir(d)
    for i in range(n):
        os.close(os.open(os.path.join(d, "file-%07d.txt" % i), os.O_WRONLY | os.O_CREAT, 0o644))
    return d


def listing_times(sock, d, runs=7):
    c = FsClient(sock, timeout=120)
    c.hello()
    first, done = [], []
    nbytes = None
    try:
        for k in range(runs + 1):
            t0 = time.perf_counter()
            res = c.open(d)
            lid = res["listing"]
            rows = c.window(lid, 0, 50)
            t1 = time.perf_counter()
            c.wait_done(lid, timeout=120)
            t2 = time.perf_counter()
            if nbytes is None:
                mine = [m for m in c.ok("fs-status")["mine"] if m["listing"] == lid][0]
                nbytes = (mine["bytes"], mine["entries"])
            c.close_listing(lid)
            assert len(rows[6]) == 50
            if k:                                   # the first run warms the cache
                first.append((t1 - t0) * 1000)
                done.append((t2 - t0) * 1000)
    finally:
        c.close()
    return first, done, nbytes


class Lister(threading.Thread):
    def __init__(self, sock, d):
        threading.Thread.__init__(self, daemon=True)
        self.sock, self.d = sock, d
        self.stop = False
        self.rounds = 0
        self.error = None

    def run(self):
        try:
            c = FsClient(self.sock, timeout=300)
            c.hello()
            while not self.stop:
                lid = c.open(self.d)["listing"]
                c.wait_done(lid, timeout=300)
                c.close_listing(lid)
                self.rounds += 1
            c.close()
        except Exception as e:  # noqa: BLE001
            self.error = e


def latency_run(n, big_dir):
    env = common.Env("fsl")
    try:
        srv, p1 = latency.conmux_setup(env, "idle")
        d = common.Driver(env, ["attach", "-L", "b", "-t", "w"],
                          (latency.COLS, latency.ROWS + 1), extra_env={"CONUI_CORE": "py"})
        d.ok("wait_panes", count=2)
        d.ok("select", pane=p1)
        lister = None
        if big_dir:
            lister = Lister(srv.socket, big_dir)
            lister.start()
            common.pause(0.5)                       # the first listing is under way
        r = d.call("latency", pane=p1, n=n, interval=0, timeout=60 + n * 0.2)
        if lister is not None:
            lister.stop = True
            lister.join(300)
            if lister.error:
                raise lister.error
        if not r.get("ok"):
            raise RuntimeError("latency run failed: %r" % (r,))
        key = srv.stats()["key_us"]
        out = {"server": (key["p50"] / 1000.0, key["p99"] / 1000.0, key["n"]),
               "recv": latency.summary(r["recv"]), "rounds": lister.rounds if lister else 0}
        d.close()
        return out
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entries", type=int, default=20000)
    ap.add_argument("--big", type=int, default=200000)
    ap.add_argument("--keys", type=int, default=500)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--skip-latency", action="store_true")
    a = ap.parse_args()
    print(common.header("conmux F1.1: listing speed, packed memory, key latency while listing",
                        "see the module text"))
    root = tempfile.mkdtemp(prefix="conmux-fsbench-", dir="/tmp")
    try:
        print("tree: %s (%s)" % (root, common.fs_type(root)))
        t = time.monotonic()
        small = make_dir(a.entries, root)
        print("made %d files in %.1f s" % (a.entries, time.monotonic() - t))
        env = support.TempEnv()
        srv = support.ServerProc(env, "fsb")
        try:
            first, done, (nb, ne) = listing_times(srv.socket, small)
        finally:
            srv.stop()
            env.close()
        print("listing %d entries, warm: first rows median %.1f ms (max %.1f), all stats median %.1f ms"
              " (max %.1f)  [targets 30 / 100 ms]  [%s]"
              % (a.entries, common.median(first), max(first), common.median(done), max(done),
                 common.uptime()))
        print("packed listing: %d bytes for %d entries = %.1f B/entry (names 20 B each)  [target 60]"
              % (nb, ne, nb / float(ne)))
        sys.stdout.flush()
        if a.skip_latency:
            return
        t = time.monotonic()
        big = make_dir(a.big, root)
        print("made %d files in %.1f s" % (a.big, time.monotonic() - t))
        res = {"before": [], "during": []}
        for rep in range(a.reps):
            for what in ("before", "during"):
                r = latency_run(a.keys, big if what == "during" else None)
                res[what].append(r)
                print("  rep %d %-6s server key_us p50 %.2f p99 %.2f ms (n %d); client recv p50 %.2f"
                      " p99 %.2f ms; %d listings of %d entries meanwhile  [%s]"
                      % (rep + 1, what, r["server"][0], r["server"][1], r["server"][2],
                         r["recv"]["p50"], r["recv"]["p99"], r["rounds"], a.big, common.uptime()))
                sys.stdout.flush()
        for k, i in (("p50", 0), ("p99", 1)):
            b = common.median([r["server"][i] for r in res["before"]])
            d = common.median([r["server"][i] for r in res["during"]])
            print("server key_us %s: before %.2f ms, during %.2f ms: %s" % (
                k, b, d, common.fmt_change(b, d, " ms", 2)))
        for k in ("p50", "p99"):
            b = common.median([r["recv"][k] for r in res["before"]])
            d = common.median([r["recv"][k] for r in res["during"]])
            print("client recv %s: before %.2f ms, during %.2f ms: %s" % (
                k, b, d, common.fmt_change(b, d, " ms", 2)))
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
