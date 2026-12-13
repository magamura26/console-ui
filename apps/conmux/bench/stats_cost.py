"""X7.12: what the statistics cost.

    python3 apps/conmux/bench/stats_cost.py [--panes 10] [--idle 20]

Method. A fresh server with ``--panes`` panes (one window each) running
``cat`` and one client attached with an INPUT stream, so the per-client
sample ring is in use. Reported:

* the round trip of ``stats`` on a control connection (``--runs`` requests,
  best, median, p99) and the size of its reply;
* the server's CPU (utime+stime ticks from /proc/<pid>/stat) over ``--idle``
  seconds with nothing asking (must be 0), and over the same time with a
  client asking once a second, the way the overlay does (what an open overlay
  costs), in ticks and in microseconds per request;
* passes and timers of the server after both (nothing may remain armed).
"""
import argparse
import os
import time

import common

from conmux import control  # noqa: E402


def cpu(pid):
    return common.cpu_ticks(pid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panes", type=int, default=10)
    ap.add_argument("--idle", type=float, default=20.0)
    ap.add_argument("--runs", type=int, default=500)
    a = ap.parse_args()
    print(common.header("conmux X7.12: cost of the statistics", __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    env = common.Env("st")
    try:
        srv = common.Server(env, "s")
        ctl = srv.ctl()
        r = ctl.command("new", common.spawn_args(env, name="s", size=[200, 60], command=["cat"]))
        last = r["pane"]
        for _ in range(a.panes - 1):
            last = ctl.command("new-window", common.spawn_args(env, command=["cat"]))["pane"]
        common.pause(1.0)
        from tests import support
        att = support.RawClient(srv.socket)
        att.hello(size=(200, 61), session="s")
        att.wait(lambda: last in att.mirrors, what="frame")
        for ch in "abcdefghij":
            att.key(last, ch)
        att.drain(0.3)
        trips = []
        size = 0
        for _ in range(a.runs):
            t = time.perf_counter()
            res = ctl.command("stats")
            trips.append(time.perf_counter() - t)
        import json
        size = len(json.dumps(res))
        print("stats round trip (%d requests, %d panes, %d clients): best %.3f ms, median %.3f ms, "
              "p99 %.3f ms; reply %d bytes of JSON" % (
                  a.runs, a.panes, len(res["client_stats"]), min(trips) * 1e3,
                  common.median(trips) * 1e3, common.pct(trips, 99) * 1e3, size))
        common.pause(2.0)
        st = ctl.command("stats")
        t0, p0 = cpu(srv.pid), st["passes"]
        common.pause(a.idle)
        st = ctl.command("stats")
        t1, p1 = cpu(srv.pid), st["passes"]
        print("idle %.0f s, nobody asking: %d CPU ticks (%.2f ms), %d passes besides the request, "
              "timers %d" % (a.idle, t1 - t0, (t1 - t0) * 1000.0 / common.CLK, p1 - p0 - 1, st["timers"]))
        n = int(a.idle)
        t0, p0 = cpu(srv.pid), st["passes"]
        for _ in range(n):
            ctl.command("stats")
            common.pause(1.0)
        st = ctl.command("stats")
        t1, p1 = cpu(srv.pid), st["passes"]
        ms = (t1 - t0) * 1000.0 / common.CLK
        print("%d requests at 1 Hz (an open overlay): %d CPU ticks (%.2f ms), %.0f us per request; "
              "passes %d, timers %d" % (n, t1 - t0, ms, ms * 1000.0 / n, p1 - p0 - 1, st["timers"]))
        common.pause(2.0)
        st = ctl.command("stats")
        t0, p0 = cpu(srv.pid), st["passes"]
        common.pause(5.0)
        st = ctl.command("stats")
        print("after closing, 5 s: %d CPU ticks, %d passes besides the request, timers %d" % (
            cpu(srv.pid) - t0, st["passes"] - p0 - 1, st["timers"]))
        print("[%s]" % common.uptime())
    finally:
        env.close()


if __name__ == "__main__":
    main()
