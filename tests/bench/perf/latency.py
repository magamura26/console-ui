"""Detailed real-loop table: ``App.run()`` on a thread over a blocking
``PipeTransport``. Per scene: idle wake-ups, frames and bytes per second,
loop busy share and process CPU, then key-to-first-write latency.

    python -m tests.bench.perf latency [--secs S] [--keys N] [--scenes a,b,...]"""
import argparse
import time

from . import kit as pk
from . import measures as M


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf latency")
    ap.add_argument("--secs", type=float, default=10.0, help="idle window per scene")
    ap.add_argument("--keys", type=int, default=40, help="key presses per scene")
    ap.add_argument("--scenes", default="fixture,home,inputs,scene,logs,datagrid")
    args = ap.parse_args(argv)
    print(pk.env_line())
    print("%-9s %8s %8s %8s %4s | %7s %8s %8s %7s %7s %s" % (
        "scene", "lat_med", "lat_p95", "lat_min", "N", "wakes/s", "frames/s", "B/s", "busy%",
        "cpu%", "calib"))
    for scene in args.scenes.split(","):
        t = M.LoopT(100, 30)
        app = M.live_app(scene, 100, 30, t)
        key = "DOWN" if scene in ("logs", "datagrid") else "TAB"
        with M.Running(app) as r:
            time.sleep(1.0)
            reads0 = t.reads
            w0 = time.perf_counter()
            idle = M._window(t, args.secs)
            wakes = (t.reads - reads0) / (time.perf_counter() - w0)
            if scene == "logs":
                t.feed("HOME")
                time.sleep(0.3)
            lats = M._key_latencies(r, t, args.keys, key)
        print("%-9s %8.2f %8.2f %8.2f %4d | %7.2f %8.2f %8.0f %7.2f %7.2f %.2f" % (
            scene, pk.med(lats), pk.p95(lats), min(lats) if lats else -1, len(lats), wakes,
            idle["writes_per_s"], idle["bytes_per_s"], idle["busy_pct"], idle["cpu_pct"],
            pk.calib()), flush=True)
    return 0
