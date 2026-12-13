"""X7.7: global search, rate and loop stall on 10 panes x 100 000 lines.

    python3 apps/conmux/bench/gsearch.py [--panes 10] [--lines 100000] [--runs 3]

Method. A fresh server (foreground, private dirs under /tmp). ``--panes``
panes in one session (a window each), each running a program that prints
``--lines`` lines of 60 random hex characters (incompressible: the history
goes to the spill file, so every tier is read) with a few planted needles.
Once every pane reports ready:

* ``search-all`` with a pattern that matches nothing (the whole history is
  read), plain text and regex, ``--runs`` times: wall time, lines read, lines
  per second, MB per second of text (lines x 61 bytes), the server's own
  count of slices and its longest slice (``max_slice_ms``).
* ``search-all`` with a pattern that has hits (``max`` 200).
* The loop stall: a second control connection sends ``list-sessions`` back to
  back for the whole of a search and records every round trip (the request
  waits for the loop, so a stall of the server's loop shows up as a long round
  trip). The same pings with no search running are the baseline.
* The old per-pane search (SCROLLBACK_REQ, copy mode) over the same panes, for
  comparison (it runs in one piece on the loop).
* RSS of the server before and after, idle passes and timers after the search
  (nothing may remain armed).

Raw numbers are printed; nothing is averaged away: every run is listed.
"""
import argparse
import os
import sys
import time

import common

from conmux import proto  # noqa: E402


def program(n, seed, needles):
    return ("import random, sys\nr = random.Random(%d)\nneedles = %r\nout = []\n"
            "for i in range(%d):\n"
            "    out.append(needles.get(i) or '%%060x' %% r.getrandbits(240))\n"
            "    if len(out) == 2000:\n        sys.stdout.write('\\n'.join(out) + '\\n'); out = []\n"
            "sys.stdout.write('\\n'.join(out) + '\\nready-%d\\n'); sys.stdout.flush()\n"
            "sys.stdin.read()\n" % (seed, needles, n, seed))


def ready(ctl, pane, seed, timeout=300):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        cap = ctl.command("capture-pane", {"pane": pane})
        if any(("ready-%d" % seed) in line for line in cap["lines"]):
            return
        common.pause(0.3)
    raise RuntimeError("pane %d not ready" % pane)


def pings_during(srv, ctl_search, args, ctl_ping):
    """Run the search on ``ctl_search``; ping on ``ctl_ping`` until it is
    done. ``(result, [round trip seconds])``."""
    ctl_search._req += 1
    req = ctl_search._req
    ctl_search._send(proto.COMMAND, proto.encode_command(req, "search-all", args))
    trips = []
    result = None
    while result is None:
        t0 = time.perf_counter()
        ctl_ping.command("list-sessions")
        trips.append(time.perf_counter() - t0)
        # the search's answer, if it is there (the socket is readable)
        import select
        if select.select([ctl_search.sock], [], [], 0)[0]:
            for mtype, payload in ctl_search.reader.read():
                if mtype == proto.REPLY:
                    r, ok, res = proto.decode_reply(bytes(payload))
                    if r == req:
                        if not ok:
                            raise RuntimeError("search-all: %r" % (res,))
                        result = res
    return result, trips


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panes", type=int, default=10)
    ap.add_argument("--lines", type=int, default=100000)
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    print(common.header("conmux X7.7: global search, %d panes x %d lines" % (a.panes, a.lines),
                        __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    env = common.Env("gs")
    try:
        srv = common.Server(env, "g")
        ctl = srv.ctl()
        r = ctl.command("new", common.spawn_args(env, name="s", size=[200, 60],
                                                 command=["python3", "-c", program(
                                                     a.lines, 1, {a.lines // 2: "NEEDLE-mid-1"})]))
        panes = [r["pane"]]
        for i in range(1, a.panes):
            w = ctl.command("new-window", common.spawn_args(
                env, command=["python3", "-c", program(a.lines, i + 1, {a.lines // 3: "NEEDLE-mid-%d" % (i + 1)})]))
            panes.append(w["pane"])
        t0 = time.monotonic()
        for i, p in enumerate(panes):
            ready(ctl, p, i + 1)
        print("filled %d panes in %.1f s" % (len(panes), time.monotonic() - t0))
        common.pause(2.0)                      # housekeeping settles
        st = ctl.command("stats")
        spilled = sum((p.get("spill") or {}).get("lines", 0) for p in st["panes"])
        mem = sum(p["history"]["warm_rows"] + p["history"]["cold_rows"] for p in st["panes"])
        print("history: %d lines on disk, %d in memory; server RSS %d kB; timers %d" % (
            spilled, mem, st["rss_kb"], st["timers"]))
        rss0 = st["rss_kb"]
        ping = srv.ctl()
        base = []
        for _ in range(400):
            t = time.perf_counter()
            ping.command("list-sessions")
            base.append(time.perf_counter() - t)
        print("\nping round trip, no search (400): p50 %.3f ms, p99 %.3f ms, max %.3f ms" % (
            common.pct(base, 50) * 1e3, common.pct(base, 99) * 1e3, max(base) * 1e3))

        rows = []
        for label, args in (("literal, no match", {"pattern": "zzzz-no-such-text", "regex": False}),
                            ("regex, no match", {"pattern": "z{4}-no-[a-z]+-text"}),
                            ("regex, 10 hits", {"pattern": "NEEDLE-mid-[0-9]+"}),
                            ("regex, icase, every line", {"pattern": "^[0-9a-f]+$", "icase": True,
                                                          "max": 200})):
            for run in range(a.runs):
                s = srv.ctl()
                p = srv.ctl()
                try:
                    args2 = dict(args, budget=30)
                    res, trips = pings_during(srv, s, args2, p)
                finally:
                    s.close()
                    p.close()
                rows.append((label, run, res, trips))
        print("\n%-26s %3s %9s %11s %9s %8s %8s %11s %11s %11s" % (
            "search", "run", "wall s", "lines read", "Mlines/s", "MB/s", "slices", "max slice", "ping p99", "ping max"))
        for label, run, res, trips in rows:
            wall = res["elapsed"]
            lines = res["scanned_lines"]
            print("%-26s %3d %9.3f %11d %9.3f %8.1f %8d %8.2f ms %8.2f ms %8.2f ms  (%d pings, %d results%s)" % (
                label, run, wall, lines, lines / wall / 1e6, lines * 61 / wall / 1e6, res["slices"],
                res["max_slice_ms"], common.pct(trips, 99) * 1e3, max(trips) * 1e3, len(trips),
                len(res["results"]), ", truncated" if res["truncated"] else ""))

        # the old search, per pane, in one piece
        sc = srv.ctl()
        t = time.perf_counter()
        total_hits = 0
        for p in panes:
            sc._req += 1
            sc._send(proto.SCROLLBACK_REQ, proto.encode_search_req(
                sc._req, p, "zzzz-no-such-text", 0, 0, 100))
            while True:
                mtype, payload = sc._next()
                if mtype == proto.REPLY:
                    break
        old = time.perf_counter() - t
        print("\nSCROLLBACK_REQ search, same panes one after the other (copy-mode search, in one "
              "piece on the loop): %.3f s" % old)
        sc.close()

        common.pause(1.0)
        st = ctl.command("stats")
        p1 = st["passes"]
        common.pause(2.0)
        st2 = ctl.command("stats")
        print("\nafter: server RSS %d kB (before %d kB), timers %d, passes in 2 s idle: %d" % (
            st2["rss_kb"], rss0, st2["timers"], st2["passes"] - p1 - 1))
        print("[%s]" % common.uptime())
    finally:
        env.close()


if __name__ == "__main__":
    main()
