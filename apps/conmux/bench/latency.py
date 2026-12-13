"""X5.2 metric (1): key echo latency, p50 / p99 over N keys (default 1000).

    python3 apps/conmux/bench/latency.py [--n 1000] [--reps 1] [--only NAMES]

Layout of every run: a 200x60 pane area split left/right; the left pane runs
ECHO (below: a raw-mode program that writes every key it reads back over
the first cell of its line, so the screen never scrolls and each key changes
one cell), the right pane /bin/sh ("idle") or `yes` ("yes"). The keys are
56 Greek and Cyrillic letters in turn: no escape sequence, box drawing,
`yes` output or status line of tmux or conmux holds them, so an echo is
found in a client's output by its UTF-8 bytes, and a missed or reordered
echo cannot be taken for the next one (the same letter comes back only 56
keys later); echoes are matched by their bytes, not in order, and before
the clock runs a probe key (Omega) is typed until it echoes, so the client
is attached and the ECHO pane is active. An earlier version used `cat` with ASCII letters and an ENTER
every 40 keys; after a scroll a client redraws old lines full of letters,
in-order matching slipped by a whole cycle after one missed echo, and
conmux-tty with `yes` showed 373 ms: an artefact of the method, discarded.
Two key rhythms:

  gap     the next key 10-30 ms (random) after the previous echo was seen
  30hz    a key every 33.3 ms whatever happens (a held key)

Variants (they do NOT all measure the same span; read the names):

  conmux        headless client (tests/mvp_client.py: the real ClientApp, its
                own App loop on a PipeTransport). Per key: perf_counter
                just before the key enters ClientApp.handle_key (encode,
                INPUT on the socket) -> the PANE_ROWS frame whose ack covers
                the key decoded ("recv") -> the App's repaint after it
                finished (Screen.render to the transport: "paint"). Also
                the server's own INPUT-to-frame time (INPUT read -> frame
                carrying the ack queued: stats "key_us", last 1024 keys).
  conmux-tty    a real `conmux attach` (TtyTransport, console_ui renderer)
                on a PTY drained here: write the key byte to the client's
                PTY -> its letter appears in the client's output. Same
                method as tmux, so these two compare directly.
  tmux          tmux 3.2a client attached through a PTY drained here, same
                method as conmux-tty.
  pty           ECHO on a bare PTY: write the key -> its echo
                (the floor: no multiplexer).

The headless conmux numbers start later (inside the client, after the
terminal read and key decode) and end at the paint into memory, not at a
terminal; the PTY-method numbers include two extra PTY hops and the
client's terminal input decoding. Rust: the conmux clients run once with
CONUI_CORE=py and once with CONUI_CORE=rust when the core loads (the server
is pure Python either way).
"""
import argparse
import collections
import json
import os
import random
import select
import sys
import time

import common
import throughput
from common import PtyProc

COLS, ROWS = 200, 60
KEYS = (u"\u03b1\u03b2\u03b3\u03b4\u03b5\u03b6\u03b7\u03b8\u03b9\u03ba\u03bb\u03bc"
        u"\u03bd\u03be\u03bf\u03c0\u03c1\u03c3\u03c4\u03c5\u03c6\u03c7\u03c8\u03c9"
        + "".join(chr(c) for c in range(0x430, 0x450)))
ECHO = (r"import os, tty" "\n"
        r"tty.setraw(0)" "\n"
        r"os.write(1, b'\x1b[2J\x1b[H')" "\n"
        r"while True:" "\n"
        r"    b = os.read(0, 64)" "\n"
        r"    if not b or b'\x03' in b: break" "\n"
        r"    os.write(1, b'\r' + b + b'\x1b[K')" "\n")


def echo_argv():
    return [sys.executable, "-c", ECHO]


def key_plan(n):
    """(key, timed) in order: n timed letters."""
    return [(KEYS[i % len(KEYS)], True) for i in range(n)]


def pty_latency(p, n, rhythm, seed=1):
    """Latency samples (s) of the PTY method on ``p`` (a PtyProc). First a
    probe key (not in KEYS) is typed until its echo comes back, so the
    client is attached and the right pane active before the clock runs.
    Each echo is matched by its own bytes (the letters are unique within
    56 keys), not in order: one echo a client never shows cannot hold up
    the others."""
    rng = random.Random(seed)
    p.drain(0.2)
    probe = u"\u03a9".encode("utf-8")
    end = time.monotonic() + 20
    while True:
        if time.monotonic() > end:
            raise RuntimeError("the probe key never echoed")
        p.write(probe)
        if p.wait_for(probe, 0.5) is not None:
            break
    p.drain(0.1, 0.5)
    plan = key_plan(n)
    samples = []
    lost = 0
    pending = collections.OrderedDict()     # letter bytes -> t sent
    i = 0
    next_send = time.perf_counter()
    end = time.monotonic() + 30 + n * 0.2
    while (i < len(plan) or pending) and time.monotonic() < end:
        now = time.perf_counter()
        if i < len(plan) and now >= next_send and (rhythm == "30hz" or not pending):
            key = plan[i][0].encode("utf-8")
            i += 1
            t = time.perf_counter()
            p.write(key)
            pending[key] = t
            next_send = (next_send + 1 / 30.0) if rhythm == "30hz" else float("inf")
            continue
        for k in [k for k, t in pending.items() if now - t > 2.0]:
            del pending[k]                  # an echo not seen in 2 s: lost
            lost += 1
            if rhythm != "30hz" and not pending:
                next_send = now
        timeout = max(0.0, min(next_send - now, 0.5)) if i < len(plan) else 0.5
        if pending and rhythm != "30hz":
            timeout = 0.5
        if select.select([p.fd], [], [], timeout)[0]:
            data = p._read()
            t = time.perf_counter()
            hit = [k for k in pending if k in data]
            for k in hit:
                samples.append(t - pending.pop(k))
            if hit and rhythm != "30hz" and not pending:
                next_send = t + rng.uniform(0.010, 0.030)
    if lost:
        sys.stdout.write("    (%d echoes not seen within 2 s, left out)\n" % lost)
    return samples


def summary(samples):
    ms = [s * 1000 for s in samples]
    return {"n": len(ms), "p50": common.pct(ms, 50), "p99": common.pct(ms, 99),
            "max": max(ms) if ms else float("nan")}


# ---- set-ups ---------------------------------------------------------------------
def conmux_setup(env, right, timers=None):
    srv = common.Server(env, "b", timers=timers)
    r = srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS], command=echo_argv()))
    p1 = r["pane"]
    cmd = ["yes"] if right == "yes" else None
    srv.command("split", common.spawn_args(env, pane=p1, dir="h", command=cmd))
    srv.command("select-pane", {"pane": p1})
    return srv, p1


def run_conmux(n, right, rhythm, core, timers=False):
    env = common.Env("lat")
    try:
        tpath = os.path.join(env.root, "timers.jsonl") if timers else None
        srv, p1 = conmux_setup(env, right, tpath)
        extra = {"CONUI_CORE": core}
        if timers:
            extra["MVP_TIMERS"] = "1"
        d = common.Driver(env, ["attach", "-L", "b", "-t", "w"], (COLS, ROWS + 1), extra_env=extra)
        d.ok("wait_panes", count=2)
        d.ok("select", pane=p1)
        s0 = throughput._snap(srv, tpath) if timers else None
        if timers:
            d.call("timers", reset=True)
        w0 = time.monotonic()
        r = d.call("latency", pane=p1, n=n, interval=(1 / 30.0 if rhythm == "30hz" else 0),
                   timeout=60 + n * 0.2)
        wall = time.monotonic() - w0
        if not r.get("ok"):
            raise RuntimeError("latency run failed: %s" % json.dumps(r)[:500])
        out = {"paint": summary(r["paint"]), "recv": summary(r["recv"])}
        key = srv.stats()["key_us"]
        out["server"] = {"n": key["n"], "p50": key["p50"] / 1000.0, "p99": key["p99"] / 1000.0}
        if timers:
            s1 = throughput._snap(srv, tpath)
            out["stages"] = throughput.stage_diff(s0, s1)
            out["client_timers"] = d.call("timers")["timers"]
            out["wall"] = wall
        return out
    finally:
        env.close()


def run_conmux_tty(n, right, rhythm, core, uncapped=False):
    env = common.Env("latt")
    try:
        srv, p1 = conmux_setup(env, right)
        c = common.conmux_attach(env, "b", COLS, ROWS + 1, session="w", core=core,
                                 uncapped=uncapped)
        c.drain(0.5, 10)
        srv.command("select-pane", {"pane": p1})
        out = {"echo": summary(pty_latency(c, n, rhythm))}
        st = srv.stats()
        key = st["key_us"]
        out["server"] = {"n": key["n"], "p50": key["p50"] / 1000.0, "p99": key["p99"] / 1000.0}
        return out
    finally:
        env.close()


def run_tmux(n, right, rhythm):
    env = common.Env("latm")
    try:
        common.tmux(env, "new-session", "-d", "-s", "b", "-x", str(COLS), "-y", str(ROWS),
                    *echo_argv())                # argv form: no shell quoting
        common.tmux(env, "set", "-g", "status", "off")
        common.tmux(env, "split-window", "-h", "-t", "b", "yes" if right == "yes" else "/bin/sh")
        common.tmux(env, "select-pane", "-t", "b:0.0")
        c = common.tmux_attach(env, COLS, ROWS)
        c.drain(0.5, 10)
        return {"echo": summary(pty_latency(c, n, rhythm))}
    finally:
        env.close()


def run_pty(n, right, rhythm):
    env = common.Env("latp")
    try:
        p = PtyProc(echo_argv(), COLS // 2, ROWS, env.env(), answer_queries=False)
        env.procs.append(p)
        return {"echo": summary(pty_latency(p, n, rhythm))}
    finally:
        env.close()


def key_name(name, right, rhythm):
    return "%s %s-%s" % (name, right, rhythm)


def print_stages(key, r):
    st = r["stages"]
    print("  %s server stages over %.2f s wall (cpu %.2f s):" % (key, st["wall"], st["cpu"]))
    for k in ("read", "feed", "rows", "encode", "write", "recorder", "housekeep", "select"):
        if k in st:
            s, n, b = st[k]
            print("    %-9s %8.3f s %5.1f %%  calls %7d  bytes %d" % (
                k, s, s * 100 / st["wall"], n, b))
    print("  %s client stages over %.2f s:" % (key, r["wall"]))
    for k, (s, n) in sorted(r["client_timers"].items()):
        print("    %-9s %8.3f s %5.1f %%  calls %7d" % (k, s, s * 100 / r["wall"], n))


SCENARIOS = (("idle", "gap"), ("yes", "gap"), ("idle", "30hz"), ("yes", "30hz"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--only", default="pty,tmux,conmux-py,conmux-rust,conmux-tty-py,conmux-tty-rust")
    ap.add_argument("--scenarios", default=",".join("%s-%s" % s for s in SCENARIOS))
    ap.add_argument("--json")
    a = ap.parse_args()
    print(common.header("conmux X5.2 (1): key echo latency, %d keys" % a.n,
                        "see the module text (python3 latency.py --help shows it)"))
    rust = common.core_backend({"CONUI_CORE": "auto"}) == "rust"
    scen = [tuple(s.split("-")) for s in a.scenarios.split(",")]
    results = {}
    for rep in range(a.reps):
        for name in a.only.split(","):
            if name.endswith("-rust") and not rust:
                print("%s: skipped, the Rust core does not load" % name)
                continue
            for right, rhythm in scen:
                if name == "pty" and right == "yes":
                    continue
                if name == "pty":
                    r = run_pty(a.n, right, rhythm)
                elif name == "tmux":
                    if not common.TMUX:
                        continue
                    r = run_tmux(a.n, right, rhythm)
                elif name == "conmux-tty-py-uncapped":
                    r = run_conmux_tty(a.n, right, rhythm, "py", uncapped=True)
                elif name.startswith("conmux-tty-"):
                    r = run_conmux_tty(a.n, right, rhythm, name.rsplit("-", 1)[1])
                elif name.startswith("conmux-") and name.endswith("-timers"):
                    r = run_conmux(a.n, right, rhythm, name.split("-")[1], timers=True)
                    print_stages(key_name(name, right, rhythm), r)
                elif name.startswith("conmux-"):
                    r = run_conmux(a.n, right, rhythm, name.rsplit("-", 1)[1])
                else:
                    continue
                key = key_name(name, right, rhythm)
                results.setdefault(key, []).append(r)
                parts = []
                for k, v in sorted(r.items()):
                    if k in ("stages", "client_timers", "wall"):
                        continue
                    parts.append("%s p50 %.2f p99 %.2f ms (n %d)" % (k, v["p50"], v["p99"], v["n"]))
                print("  rep %d %-30s %s  [%s]" % (rep + 1, key, "; ".join(parts), common.uptime()))
                sys.stdout.flush()
    if a.json:
        with open(a.json, "w") as f:
            json.dump(results, f, indent=1)


if __name__ == "__main__":
    main()
