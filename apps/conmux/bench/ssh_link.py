"""X7.13 measurements: what ``attach --ssh`` puts on the link, and what it costs
in key-echo latency.

    python3 apps/conmux/bench/ssh_link.py [--scrolls 20] [--n 300] [--reps 3] [--only bytes,latency]

bytes   The pane runs a program that filled the screen (and 200 lines of
        history) and, on each key, prints 3 lines (the screen scrolls by
        3). Two ways to watch it, 120x40 terminal, the same server:
          protocol   ``conmux attach --ssh`` (headless client, ``ssh`` is a
                     stand-in that relays and counts): the bytes the proxy
                     carries, up (client to server) and down.
          terminal   a normal ``conmux attach`` on a PTY: the bytes the client
                     writes to its terminal, which is what ssh would carry
                     when the client runs on the remote side (plus one byte
                     per key up).
        Each scroll is one key, a wait for the 3 lines on the pane, then 0.3 s
        of quiet. The report is bytes per scroll, mean of ``--scrolls``, and
        the idle bytes of 3 s without a key. SSH's own framing (about 40
        bytes a packet and its encryption) is on top of both and the same.
latency Key echo latency of the headless client (``tests/mvp_client.py``, the
        method of ``latency.py``): ``attach`` on the local socket against
        ``attach --ssh`` through the stand-in (``exec``: the proxy is the only
        extra hop; no ssh, no network). ``--reps`` runs of ``--n`` keys,
        interleaved, with the load average printed beside each.
"""
import argparse
import os
import sys

import common
import latency

from tests import ssh_support

COLS, ROWS = 120, 40
FILL = 200

SCROLLER = (
    "import os, tty\n"
    "tty.setraw(0)\n"
    "for i in range(1, %d + 1):\n"
    "    os.write(1, b'fill line %%d of the scroll test, padding padding padding\\r\\n' %% i)\n"
    "n = 0\n"
    "while True:\n"
    "    b = os.read(0, 16)\n"
    "    if not b or b'q' in b:\n"
    "        break\n"
    "    n += 1\n"
    "    os.write(1, b'scroll %%d first line of three\\r\\nscroll %%d second line\\r\\nscroll %%d THIRD line\\r\\n' %% (n, n, n))\n"
) % FILL


def read_counts(path):
    with open(path) as f:
        a, b = f.read().split()[:2]
    return int(a), int(b)


def measure_protocol(scrolls):
    env = common.Env("sshb")
    try:
        srv = common.Server(env, "b")
        r = srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS - 1],
                                                command=[sys.executable, "-c", SCROLLER]))
        pane = r["pane"]
        standin = ssh_support.write_standin(env.root)
        counts = os.path.join(env.root, "counts")
        d = common.Driver(env, ["attach", "--ssh", "remote", "-L", "b", "-t", "w"], (COLS, ROWS),
                          extra_env={"CONMUX_SSH": standin, "STANDIN_COUNT": counts})
        d.ok("wait_panes", count=1)
        d.ok("wait_text", pane=pane, needle="fill line %d of" % FILL)
        common.pause(0.5)
        base = read_counts(counts)
        common.pause(3.0)
        idle = tuple(b - a for a, b in zip(base, read_counts(counts)))
        per = []
        for i in range(1, scrolls + 1):
            before = read_counts(counts)
            d.ok("keys", keys=["x"])
            d.ok("wait_text", pane=pane, needle="scroll %d THIRD line" % i)
            common.pause(0.3)
            after = read_counts(counts)
            per.append(tuple(b - a for a, b in zip(before, after)))
        return {"idle": idle, "per": per}
    finally:
        env.close()


def measure_terminal(scrolls):
    env = common.Env("sshb")
    try:
        srv = common.Server(env, "b")
        srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS - 1],
                                             command=[sys.executable, "-c", SCROLLER]))
        c = common.conmux_attach(env, "b", COLS, ROWS, session="w")
        c.drain(0.5, 10)
        c.drain(0.5, 10)
        t0 = c.total
        c.drain(3.0, 4.0)                    # nothing may come in 3 s
        idle = c.total - t0
        per = []
        for i in range(1, scrolls + 1):
            before = c.total
            c.write(b"x")
            c.drain(0.3, 10)
            per.append((1, c.total - before))
        return {"idle": (0, idle), "per": per}
    finally:
        env.close()


def mean(values):
    return sum(values) / float(len(values)) if values else float("nan")


def report_bytes(scrolls):
    print("\n-- bytes for a 3-line scroll (%dx%d, %d scrolls each, the screen full) --" % (COLS, ROWS, scrolls))
    p = measure_protocol(scrolls)
    t = measure_terminal(scrolls)
    pu, pd = mean([a for a, _b in p["per"]]), mean([b for _a, b in p["per"]])
    tu, td = mean([a for a, _b in t["per"]]), mean([b for _a, b in t["per"]])
    print("  protocol (attach --ssh): up %.1f B, down %.1f B per scroll; total %.1f B; idle 3 s: up %d, down %d"
          % (pu, pd, pu + pd, p["idle"][0], p["idle"][1]))
    print("    first scroll: up %d, down %d;  min/max down %d / %d"
          % (p["per"][0][0], p["per"][0][1], min(b for _a, b in p["per"]), max(b for _a, b in p["per"])))
    print("  terminal (remote-side client): up %.1f B (the key), down %.1f B per scroll; total %.1f B; idle 3 s: %d"
          % (tu, td, tu + td, t["idle"][1]))
    print("    first scroll: down %d;  min/max down %d / %d"
          % (t["per"][0][1], min(b for _a, b in t["per"]), max(b for _a, b in t["per"])))
    print("  down:  protocol %.1f B against terminal %.1f B: %s" % (pd, td, common.fmt_change(td, pd, " B")))
    print("  total: protocol %.1f B against terminal %.1f B: %s" % (pu + pd, tu + td, common.fmt_change(tu + td, pu + pd, " B")))
    sys.stdout.flush()


def run_latency(n, ssh):
    env = common.Env("sshl")
    try:
        srv, p1 = latency.conmux_setup(env, "idle")
        extra = {}
        args = ["attach", "-L", "b", "-t", "w"]
        if ssh:
            extra["CONMUX_SSH"] = ssh_support.write_standin(env.root)
            args = ["attach", "--ssh", "remote", "-L", "b", "-t", "w"]
        d = common.Driver(env, args, (latency.COLS, latency.ROWS + 1), extra_env=extra)
        d.ok("wait_panes", count=2)
        d.ok("select", pane=p1)
        r = d.call("latency", pane=p1, n=n, interval=0, timeout=60 + n * 0.2)
        if not r.get("ok"):
            raise RuntimeError("latency run failed")
        return latency.summary(r["paint"]), latency.summary(r["recv"])
    finally:
        env.close()


def report_latency(n, reps):
    print("\n-- key echo latency, headless client, %d keys, %d reps (interleaved) --" % (n, reps))
    rows = {"direct": [], "ssh": []}
    for rep in range(reps):
        for name in ("direct", "ssh"):
            paint, recv = run_latency(n, name == "ssh")
            rows[name].append((paint, recv))
            print("  rep %d %-7s recv p50 %.2f p99 %.2f ms; paint p50 %.2f p99 %.2f ms  [%s]"
                  % (rep + 1, name, recv["p50"], recv["p99"], paint["p50"], paint["p99"], common.uptime()))
            sys.stdout.flush()
    for key, label in (("p50", "p50"), ("p99", "p99")):
        for idx, what in ((1, "recv"), (0, "paint")):
            d = common.median([r[idx][key] for r in rows["direct"]])
            s = common.median([r[idx][key] for r in rows["ssh"]])
            print("  median %-5s %s: direct %.2f ms, ssh stand-in %.2f ms: %s"
                  % (what, label, d, s, common.fmt_change(d, s, " ms", 2)))
    print("  load after: %s" % common.uptime())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scrolls", type=int, default=20)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--only", default="bytes,latency")
    a = ap.parse_args()
    print(common.header("conmux X7.13: attach --ssh, bytes on the link and key echo latency",
                        "see the module text"))
    only = a.only.split(",")
    if "bytes" in only:
        report_bytes(a.scrolls)
    if "latency" in only:
        report_latency(a.n, a.reps)


if __name__ == "__main__":
    main()
