"""X5.2 metric (2): ``cat`` of a 100 MB text file in a 200x60 pane.

    python3 apps/conmux/bench/throughput.py [--mb 100] [--reps 3] [--only NAMES] [--timers]

Method. The file (lines of 20-120 printable ASCII characters, last line a
marker made of characters the body never holds) is written to /tmp (ext4)
BEFORE any clock starts, and read once so it is in the page cache. Every
variant runs `cat FILE` and stops its clock when the end is seen:

  pty      the ceiling: `cat FILE` spawned on a bare 200x60 PTY whose master
           this process drains (os.read of 128 KiB until EAGAIN, discarded);
           clock from just before the spawn to EIO (end of output).
  tmux     tmux 3.2a, private socket, `-f /dev/null`, status off, one
           200x60 window running /bin/sh; a tmux client attached through a
           200x60 PTY drained here. Clock from writing "cat FILE\\r" to the
           client's PTY to the marker appearing in the client's output.
  conmux   the conmux server (foreground, pure Python), one 200x60 pane
           running /bin/sh, and a headless client process
           (tests/mvp_client.py: the real ClientApp on a PipeTransport, its
           own App loop, decode and paint included). Clock from sending the
           keys "cat FILE" ENTER to the client to its answer that the
           marker is on its mirror of the pane.
  conmux-tty  the same server, a real `conmux attach` client (TtyTransport,
           console_ui's renderer) on a 200x61 PTY drained here (61: the
           status line). Clock as for tmux. Run with CONUI_CORE=py and, if
           the Rust core loads, CONUI_CORE=rust (client side only: the
           server has no Rust kernel).

MB/s is file bytes / wall seconds (1 MB = 10^6 bytes). % is against the
pty ceiling of the same run set. With --timers the conmux server runs
under timed_server.py and the per-stage seconds of the run (read, feed,
rows, encode, write, recorder, select = idle) are printed; those runs are
reported separately (the timers cost a little).
"""
import argparse
import json
import os
import signal
import sys
import time

import common
from common import MARK, PtyProc, pause

COLS, ROWS = 200, 60


def make_file(mb):
    path = "/tmp/cmbench-%dmb.txt" % mb
    common.text_file(path, mb * 1000 * 1000)
    with open(path, "rb") as f:          # into the page cache
        while f.read(1 << 22):
            pass
    return path


def run_pty(path, size):
    env = common.Env("pty")
    try:
        t0 = time.perf_counter()
        p = PtyProc(["cat", path], COLS, ROWS, env.env(), answer_queries=False)
        p.drain_until_eof()
        t1 = time.perf_counter()
        p.close()
        assert p.total >= size, (p.total, size)
        return {"s": t1 - t0}
    finally:
        env.close()


def run_tmux(path, size):
    env = common.Env("tmux")
    try:
        common.tmux(env, "new-session", "-d", "-s", "b", "-x", str(COLS), "-y", str(ROWS), "/bin/sh")
        common.tmux(env, "set", "-g", "status", "off")
        c = common.tmux_attach(env, COLS, ROWS)
        if c.wait_for(b"$", 20) is None:
            raise RuntimeError("no tmux prompt")
        c.drain()
        spid = common.tmux_server_pid(env)
        cpu0 = (common.cpu_ticks(spid), common.cpu_ticks(c.pid))
        t0 = time.perf_counter()
        c.write(("cat %s\r" % path).encode())
        t1 = c.wait_for(MARK.encode(), 600)
        if t1 is None:
            raise RuntimeError("marker never seen (tmux)")
        cpu1 = (common.cpu_ticks(spid), common.cpu_ticks(c.pid))
        return {"s": t1 - t0, "server_cpu": (cpu1[0] - cpu0[0]) / common.CLK,
                "client_cpu": (cpu1[1] - cpu0[1]) / common.CLK, "client_bytes": c.total}
    finally:
        env.close()


def _conmux_server(env, timers, exp=None):
    tpath = os.path.join(env.root, "timers.jsonl") if (timers or exp is not None) else None
    srv = common.Server(env, "b", timers=tpath, exp=exp)
    return srv, tpath


def _snap(srv, tpath):
    if not tpath:
        return None
    n = _lines(tpath)
    os.kill(srv.pid, signal.SIGUSR1)
    end = time.monotonic() + 10
    while _lines(tpath) <= n and time.monotonic() < end:
        pause(0.01)
    with open(tpath) as f:
        return json.loads(f.read().splitlines()[-1])


def _lines(path):
    try:
        with open(path) as f:
            return len(f.read().splitlines())
    except OSError:
        return 0


def stage_diff(a, b):
    if a is None or b is None:
        return None
    out = {"cpu": b["cpu"] - a["cpu"], "wall": b["t"] - a["t"]}
    for k, v in b["stages"].items():
        w = a["stages"].get(k, [0.0, 0, 0])
        out[k] = [v[0] - w[0], v[1] - w[1], v[2] - w[2]]
    return out


def run_conmux(path, size, timers=False, exp=None):
    env = common.Env("cx")
    try:
        srv, tpath = _conmux_server(env, timers, exp)
        d = common.Driver(env, ["new", "-L", "b", "-s", "w"], (COLS, ROWS + 1))
        d.ok("wait_panes", count=1)
        pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        s0 = _snap(srv, tpath)
        cpu0 = (common.cpu_ticks(srv.pid), common.cpu_ticks(d.pid))
        t0 = time.perf_counter()
        d.ok("keys", keys=list("cat %s" % path) + ["ENTER"])
        d.ok("wait_text", pane=pane, needle=MARK, timeout=600)
        t1 = time.perf_counter()
        cpu1 = (common.cpu_ticks(srv.pid), common.cpu_ticks(d.pid))
        s1 = _snap(srv, tpath)
        st = srv.stats()
        p = [x for x in st["panes"] if x["id"] == pane][0]
        made = p["history"]["blocks"] + (p["spill"]["blocks"] if p.get("spill") else 0)
        return {"s": t1 - t0, "server_cpu": (cpu1[0] - cpu0[0]) / common.CLK,
                "client_cpu": (cpu1[1] - cpu0[1]) / common.CLK,
                "feeds": p["feeds"], "median_feed": p["median_feed"], "budget": p["budget"],
                "frames": st["frames"], "frame_bytes": st["frame_bytes"],
                "blocks": made, "compress": st.get("compress"),
                "stages": stage_diff(s0, s1)}
    finally:
        env.close()


def run_conmux_tty(path, size, core):
    env = common.Env("cxt")
    try:
        srv, _t = _conmux_server(env, False)
        srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS]))
        c = common.conmux_attach(env, "b", COLS, ROWS + 1, session="w", core=core)
        if c.wait_for(b"$", 30) is None:
            raise RuntimeError("no prompt in the conmux client")
        c.drain()
        cpu0 = (common.cpu_ticks(srv.pid), common.cpu_ticks(c.pid))
        t0 = time.perf_counter()
        c.write(("cat %s\r" % path).encode())
        t1 = c.wait_for(MARK.encode(), 600)
        if t1 is None:
            raise RuntimeError("marker never seen (conmux tty)")
        cpu1 = (common.cpu_ticks(srv.pid), common.cpu_ticks(c.pid))
        return {"s": t1 - t0, "server_cpu": (cpu1[0] - cpu0[0]) / common.CLK,
                "client_cpu": (cpu1[1] - cpu0[1]) / common.CLK, "client_bytes": c.total}
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=int, default=100)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--only", default="pty,tmux,conmux,conmux-tty-py,conmux-tty-rust")
    ap.add_argument("--timers", action="store_true", help="also run conmux under timed_server.py")
    ap.add_argument("--json", help="write the raw results here")
    ap.add_argument("--exp", help="X5.3: ';'-separated experiment sets for exp_server.py "
                    "(each a ','-separated list; '' = none), run as conmux variants with timers")
    a = ap.parse_args()
    print(common.header("conmux X5.2 (2): cat of %d MB in a %dx%d pane" % (a.mb, COLS, ROWS),
                        __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    path = make_file(a.mb)
    size = os.path.getsize(path)
    print("file: %s, %d bytes, on %s (written before the clocks)" % (path, size, common.fs_type(path)))
    rust = common.core_backend({"CONUI_CORE": "auto"}) == "rust"
    variants = []
    for name in a.only.split(","):
        if name == "pty":
            variants.append((name, lambda: run_pty(path, size)))
        elif name == "tmux" and common.TMUX:
            variants.append((name, lambda: run_tmux(path, size)))
        elif name == "conmux":
            variants.append((name, lambda: run_conmux(path, size)))
        elif name == "conmux-tty-py":
            variants.append((name, lambda: run_conmux_tty(path, size, "py")))
        elif name == "conmux-tty-rust":
            if rust:
                variants.append((name, lambda: run_conmux_tty(path, size, "rust")))
            else:
                print("conmux-tty-rust: skipped, the Rust core does not load")
    if a.timers:
        variants.append(("conmux+timers", lambda: run_conmux(path, size, timers=True)))
    if a.exp is not None:
        for e in a.exp.split(";"):
            variants.append(("exp[%s]" % (e or "none"),
                             lambda e=e: run_conmux(path, size, exp=e)))
    results = {}
    for rep in range(a.reps):
        for name, fn in variants:
            r = fn()
            r["mbs"] = size / 1e6 / r["s"]
            results.setdefault(name, []).append(r)
            print("  rep %d %-16s %7.3f s %7.1f MB/s  %s" % (
                rep + 1, name, r["s"], r["mbs"], common.uptime()))
            sys.stdout.flush()
    print()
    ceil = None
    if "pty" in results:
        ceil = max(r["mbs"] for r in results["pty"])
    print("%-16s %9s %9s %9s %9s  %s" % ("variant", "best s", "best MB/s", "med MB/s", "% ceiling",
                                          "cpu server/client (s, best run)"))
    for name, rs in results.items():
        best = min(rs, key=lambda r: r["s"])
        med = common.median([r["mbs"] for r in rs])
        pc = "%.1f" % (best["mbs"] * 100 / ceil) if ceil else "-"
        cpu = ""
        if "server_cpu" in best:
            cpu = "%.2f / %.2f" % (best["server_cpu"], best["client_cpu"])
        print("%-16s %9.3f %9.1f %9.1f %9s  %s" % (name, best["s"], best["mbs"], med, pc, cpu))
    for name, rs in results.items():
        for r in rs:
            if r.get("stages"):
                st = r["stages"]
                print("\n%s stages (server, one run, %.3f s wall, %.3f s cpu):" % (name, st["wall"], st["cpu"]))
                for k in ("read", "feed", "pack", "zsync", "zthread", "spill", "rows", "encode",
                          "write", "recorder", "housekeep", "deliver", "trim", "select"):
                    if k in st:
                        s, n, b = st[k]
                        print("  %-9s %8.3f s %5.1f %% of wall  calls %7d  bytes %d" % (
                            k, s, s * 100 / st["wall"] if st["wall"] else 0, n, b))
        if name.startswith("conmux") and "feeds" in rs[0]:
            r = rs[0]
            print("\n%s: feeds %d, median feed %d bytes, budget %d, frames %d, frame bytes %d" % (
                name, r["feeds"], r["median_feed"], r["budget"], r["frames"], r["frame_bytes"]))
            for r in rs:
                c = r.get("compress")
                if c:
                    print("  history blocks made %d, compressed on the thread %d (%.0f %%), "
                          "%d -> %d bytes, thread starts %d" % (
                              r["blocks"], c["delivered"],
                              c["delivered"] * 100.0 / r["blocks"] if r["blocks"] else 0,
                              c["bytes_in"], c["bytes_out"], c["threads"]))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(results, f, indent=1)


if __name__ == "__main__":
    main()
