"""X5.2 metrics (3) idle CPU and (4) RSS, conmux against tmux 3.2a.

    python3 apps/conmux/bench/resources.py [--idle 60] [--only conmux,tmux] [--core py]
                                           [--skip-idle] [--exp SETS] [--reps N]

Method.
  Set-up: one session of 200x60 (client terminal 200x61) with 3 panes. For
  the idle measurement the panes share one window (split left/right, then
  the right one top/bottom), each running /bin/sh at its prompt. For the
  history measurement each of the 3 panes is the only pane of its own
  window, so every pane is 200 columns wide, and each runs `cat` of a file
  of 10 000 lines of exactly 200 characters (written before any clock).
  One client is attached through a PTY drained by this process: for conmux
  a real `conmux attach` (TtyTransport; CONUI_CORE as given, default py),
  for tmux `tmux attach`. tmux runs with `-f /dev/null` (its defaults: a
  status line with a clock redrawn every 15 s) and history-limit 10000 for
  the history run (its default, 2000, would keep a fifth).

  (3) idle CPU: after the set-up and 3 s of quiet, utime+stime of the
      server and of the client from /proc/<pid>/stat over the next N
      seconds (default 60). For conmux also the server's loop passes
      (wake-ups) over the same span, from its stats command.
  (4) RSS: VmRSS from /proc/<pid>/status of the server and the client with
      3 empty panes (3 s after the set-up), then of the server after each
      pane printed its 10 000 lines and 5 s passed (conmux compresses
      history once a pane has been quiet for 1 s).

  --exp (X5.6): ';'-separated experiment sets for exp_server.py (each a
  ','-separated list, '' = none); the history measurement is repeated with
  the server under each set (stage timers on: the time malloc_trim took is
  printed). --reps repeats every history measurement.
"""
import argparse
import os
import sys
import time

import common
from common import pause

COLS, ROWS = 200, 60
SETTLE = 3.0


def hist_file():
    path = "/tmp/cmbench-hist-200x10000.txt"
    if not os.path.exists(path):
        common.text_file(path, 10000 * 201, width=(200, 200), seed=11, mark=False)
    with open(path) as f:
        n = sum(1 for _ in f)
    assert n == 10000, n
    return path


def ticks(pids):
    return [common.cpu_ticks(p) for p in pids]


def conmux_idle(secs, core):
    env = common.Env("idle")
    try:
        srv = common.Server(env, "b")
        r = srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS]))
        p1 = r["pane"]
        p2 = srv.command("split", common.spawn_args(env, pane=p1, dir="h"))["pane"]
        srv.command("split", common.spawn_args(env, pane=p2, dir="v"))
        c = common.conmux_attach(env, "b", COLS, ROWS + 1, session="w", core=core)
        c.drain(SETTLE, 30)
        rss = {"server": common.rss_kb(srv.pid), "client": common.rss_kb(c.pid)}
        passes0 = srv.stats()["passes"]
        t0 = ticks([srv.pid, c.pid])
        w0 = time.monotonic()
        end = w0 + secs
        while time.monotonic() < end:            # drain what the client paints
            c.drain(end - time.monotonic(), end - time.monotonic())
            pause(max(0.0, end - time.monotonic()))
        t1 = ticks([srv.pid, c.pid])
        wall = time.monotonic() - w0
        passes1 = srv.stats()["passes"]
        return {"wall": wall, "server_ticks": t1[0] - t0[0], "client_ticks": t1[1] - t0[1],
                "server_passes": passes1 - passes0 - 1, "client_bytes": c.total, "rss": rss}
    finally:
        env.close()


def tmux_idle(secs):
    env = common.Env("idlet")
    try:
        common.tmux(env, "new-session", "-d", "-s", "b", "-x", str(COLS), "-y", str(ROWS), "/bin/sh")
        common.tmux(env, "split-window", "-h", "-t", "b", "/bin/sh")
        common.tmux(env, "split-window", "-v", "-t", "b", "/bin/sh")
        c = common.tmux_attach(env, COLS, ROWS + 1)
        c.drain(SETTLE, 30)
        spid = common.tmux_server_pid(env)
        rss = {"server": common.rss_kb(spid), "client": common.rss_kb(c.pid)}
        t0 = ticks([spid, c.pid])
        w0 = time.monotonic()
        end = w0 + secs
        while time.monotonic() < end:
            c.drain(end - time.monotonic(), end - time.monotonic())
            pause(max(0.0, end - time.monotonic()))
        t1 = ticks([spid, c.pid])
        return {"wall": time.monotonic() - w0, "server_ticks": t1[0] - t0[0],
                "client_ticks": t1[1] - t0[1], "client_bytes": c.total, "rss": rss}
    finally:
        env.close()


def conmux_history(core, exp=None):
    path = hist_file()
    env = common.Env("hist")
    try:
        tpath = os.path.join(env.root, "timers.jsonl") if exp is not None else None
        srv = common.Server(env, "b", timers=tpath, exp=exp)
        r = srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS]))
        panes = [r["pane"]]
        for _ in range(2):
            panes.append(srv.command("new-window", common.spawn_args(env, session="w"))["pane"])
        c = common.conmux_attach(env, "b", COLS, ROWS + 1, session="w", core=core)
        c.drain(SETTLE, 30)
        empty = common.rss_kb(srv.pid)
        client_empty = common.rss_kb(c.pid)
        for p in panes:
            srv.command("send-keys", {"pane": p, "text": "cat %s\r" % path})
        end = time.monotonic() + 120
        while time.monotonic() < end:
            st = srv.stats()
            done = [x for x in st["panes"] if x["id"] in panes
                    and x["bytes"] >= 10000 * 201]
            if len(done) == len(panes):
                break
            c.drain(0.2, 1)
        c.drain(5.0, 30)                          # quiet: housekeeping compresses
        pause(1.0)
        st = srv.stats()
        full = common.rss_kb(srv.pid)
        hist = [x["history"] for x in st["panes"] if x["id"] in panes]
        trim = None
        if tpath:
            import throughput
            snap = throughput._snap(srv, tpath)
            trim = snap["stages"].get("trim") if snap else None
        return {"server_empty": empty, "server_hist": full, "client_empty": client_empty,
                "client_after": common.rss_kb(c.pid), "history": hist,
                "trims": st.get("trims"), "compress": st.get("compress"), "trim_stage": trim}
    finally:
        env.close()


def tmux_history():
    path = hist_file()
    env = common.Env("histt")
    try:
        common.tmux(env, "new-session", "-d", "-s", "b", "-x", str(COLS), "-y", str(ROWS), "/bin/sh")
        common.tmux(env, "set", "-g", "history-limit", "10000")
        for _ in range(3):
            common.tmux(env, "new-window", "-t", "b", "/bin/sh")
        common.tmux(env, "kill-window", "-t", "b:0")       # its pane had the 2000 limit
        c = common.tmux_attach(env, COLS, ROWS + 1)
        c.drain(SETTLE, 30)
        spid = common.tmux_server_pid(env)
        empty = common.rss_kb(spid)
        client_empty = common.rss_kb(c.pid)
        wins = common.tmux(env, "list-windows", "-t", "b", "-F", "#{window_index}").split()
        for w in wins:
            common.tmux(env, "send-keys", "-t", "b:%s" % w, "cat %s" % path, "Enter")
        end = time.monotonic() + 120
        hs = []
        while time.monotonic() < end:
            hs = [int(common.tmux(env, "display-message", "-p", "-t", "b:%s" % w,
                                  "#{history_size}").strip()) for w in wins]
            if all(h >= 9900 for h in hs):
                break
            c.drain(0.2, 1)
        c.drain(5.0, 30)
        pause(1.0)
        return {"server_empty": empty, "server_hist": common.rss_kb(spid),
                "client_empty": client_empty, "client_after": common.rss_kb(c.pid),
                "history": hs}
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle", type=float, default=60.0)
    ap.add_argument("--only", default="conmux,tmux")
    ap.add_argument("--core", default="py")
    ap.add_argument("--skip-idle", action="store_true")
    ap.add_argument("--exp", help="X5.6: ';'-separated experiment sets for exp_server.py")
    ap.add_argument("--reps", type=int, default=1)
    a = ap.parse_args()
    print(common.header("conmux X5.2 (3) idle CPU and (4) RSS",
                        "see the module text (python3 resources.py --help shows it)"))
    hz = common.CLK
    names = a.only.split(",")
    if not a.skip_idle:
        print("\n(3) idle CPU over %.0f s, 3 panes at a shell prompt, 1 client" % a.idle)
        for name in names:
            if name == "conmux":
                r = conmux_idle(a.idle, a.core)
                extra = ", server loop passes %d" % r["server_passes"]
            elif name == "tmux" and common.TMUX:
                r = tmux_idle(a.idle)
                extra = ""
            else:
                continue
            print("  %-7s server %d ticks = %.3f %% CPU; client %d ticks = %.3f %% CPU "
                  "(tick 1/%d s, wall %.1f s%s, client wrote %d bytes) [%s]" % (
                      name, r["server_ticks"], r["server_ticks"] * 100.0 / hz / r["wall"],
                      r["client_ticks"], r["client_ticks"] * 100.0 / hz / r["wall"], hz, r["wall"],
                      extra, r["client_bytes"], common.uptime()))
            print("          RSS with 3 panes in one window: server %d kB, client %d kB" % (
                r["rss"]["server"], r["rss"]["client"]))
            sys.stdout.flush()
    print("\n(4) RSS, 3 panes of 200x60 (one per window), 1 client")
    runs = []
    for name in names:
        if name == "conmux":
            runs.append((name, lambda: conmux_history(a.core)))
        elif name == "tmux" and common.TMUX:
            runs.append((name, tmux_history))
    if a.exp is not None:
        for e in a.exp.split(";"):
            runs.append(("exp[%s]" % (e or "none"), lambda e=e: conmux_history(a.core, exp=e)))
    for rep in range(a.reps):
        for name, fn in runs:
            r = fn()
            per = (r["server_hist"] - r["server_empty"]) / 3.0
            print("  %-7s server empty %d kB, with 10 000 x 200 lines per pane %d kB "
                  "(+%d kB, %.0f kB per pane); client %d kB empty, %d kB after [%s]" % (
                      name, r["server_empty"], r["server_hist"],
                      r["server_hist"] - r["server_empty"],
                      per, r["client_empty"], r["client_after"], common.uptime()))
            if rep == 0:
                print("          history: %s" % (r["history"],))
            if r.get("compress") is not None or r.get("trims") is not None:
                ts = r.get("trim_stage")
                print("          trims %s%s; compression thread: %s" % (
                    r.get("trims"),
                    " (%.2f ms in %d calls)" % (ts[0] * 1e3, ts[1]) if ts else "",
                    r.get("compress")))
            sys.stdout.flush()


if __name__ == "__main__":
    main()
