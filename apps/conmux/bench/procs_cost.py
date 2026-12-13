"""X7.8: what the process panel costs.

    python3 apps/conmux/bench/procs_cost.py [--panes 10] [--runs 200] [--idle 20]

Method. A fresh server with ``--panes`` panes (one window each), every one
running a shell with two sleeping children. Reported:

* the round trip of ``pane-procs`` for all panes (``--runs`` requests: best,
  median, p99) and how many processes /proc listed on the box and in the
  trees;
* the loop's answer time while ``pane-procs`` is asked back to back: a second
  connection sends ``list-sessions`` between the requests and the round trips
  are listed (the scan runs on a background thread, so they should stay as
  they are with nothing asked);
* the server's CPU over ``--idle`` seconds with nothing asking (0 ticks),
  its passes and timers.
"""
import argparse
import os
import time

import common


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panes", type=int, default=10)
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--idle", type=float, default=20.0)
    a = ap.parse_args()
    print(common.header("conmux X7.8: cost of the process panel", __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    env = common.Env("pr")
    try:
        srv = common.Server(env, "p")
        ctl = srv.ctl()
        cmd = ["sh", "-c", "sleep 600 & sleep 601; echo"]
        ctl.command("new", common.spawn_args(env, name="s", size=[200, 60], command=cmd))
        for _ in range(a.panes - 1):
            ctl.command("new-window", common.spawn_args(env, command=cmd))
        deadline = time.monotonic() + 30
        while True:
            res = ctl.command("pane-procs", {"all": True})
            n = sum(len(p["procs"]) for p in res["panes"])
            if n >= 3 * a.panes:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("the children did not start: %d processes" % n)
            common.pause(0.2)
        total = len([d for d in os.listdir("/proc") if d.isdigit()])
        trips = []
        for _ in range(a.runs):
            t = time.perf_counter()
            res = ctl.command("pane-procs", {"all": True})
            trips.append(time.perf_counter() - t)
        print("pane-procs, all %d panes (%d runs): best %.3f ms, median %.3f ms, p99 %.3f ms; "
              "%d processes in the trees, %d in /proc, reply %d bytes of JSON" % (
                  a.panes, a.runs, min(trips) * 1e3, common.median(trips) * 1e3,
                  common.pct(trips, 99) * 1e3, n, total, len(__import__("json").dumps(res))))
        ping = srv.ctl()
        base = []
        for _ in range(300):
            t = time.perf_counter()
            ping.command("list-sessions")
            base.append(time.perf_counter() - t)
        print("list-sessions round trip, nothing else asked (300): p50 %.3f ms, p99 %.3f ms, max %.3f ms" % (
            common.pct(base, 50) * 1e3, common.pct(base, 99) * 1e3, max(base) * 1e3))
        # requests in flight while pinging: send pane-procs without waiting for the answer
        import select
        from conmux import proto
        busy = []
        left = [0]

        def drain(block):
            while left[0] and select.select([ctl.sock], [], [], None if block else 0)[0]:
                for mtype, _p in ctl.reader.read():
                    if mtype == proto.REPLY:
                        left[0] -= 1
        for i in range(a.runs):
            ctl._req += 1
            ctl._send(proto.COMMAND, proto.encode_command(ctl._req, "pane-procs", {"all": True}))
            left[0] += 1
            t = time.perf_counter()
            ping.command("list-sessions")
            busy.append(time.perf_counter() - t)
            drain(False)
        drain(True)                         # every answer read before the idle part
        print("list-sessions round trip while pane-procs is in flight (%d): p50 %.3f ms, p99 %.3f ms, "
              "max %.3f ms" % (len(busy), common.pct(busy, 50) * 1e3, common.pct(busy, 99) * 1e3,
                               max(busy) * 1e3))
        common.pause(5.0)                   # the panes' own start-up work (housekeeping) is done
        st = ctl.command("stats")
        t0, p0 = common.cpu_ticks(srv.pid), st["passes"]
        common.pause(a.idle)
        st = ctl.command("stats")
        print("idle %.0f s, nobody asking: %d CPU ticks, %d passes besides the request, timers %d" % (
            a.idle, common.cpu_ticks(srv.pid) - t0, st["passes"] - p0 - 1, st["timers"]))
        print("[%s]" % common.uptime())
    finally:
        env.close()


if __name__ == "__main__":
    main()
