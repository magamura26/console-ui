"""Cost of output triggers on a flood (X7.5). Linux only.

A pane runs ``yes | head -c N`` (every line is ``y``); the server has either
no trigger or three (every one matches every line: a toast, a bell, a
bookmark in the recording and a command). The pane is recorded in both runs,
so the difference is the triggers. What is measured: wall seconds
from the start of the pane to the last line on its screen, the server's CPU
seconds (utime + stime of ``/proc/<pid>/stat``) for the same stretch, the
MB/s that makes, and what the server counted (lines matched, lines skipped,
actions, suppressed matches, commands started, microseconds in the scan).

    python3 apps/conmux/bench/x7_triggers.py [MB] [rounds]

Prints one JSON object with the raw numbers of every round and the
difference in percent (median of the rounds). Nothing sleeps: waits are
``select`` on the client socket with a deadline.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(PKG))
for _p in (ROOT, PKG):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests import support  # noqa: E402

TRIGGERS = {"version": 1, "triggers": [
    {"name": "t1", "match": "y", "min_interval": 1.0,
     "actions": [{"toast": "flood {line}"}, {"bell": True}, {"bookmark": "y"},
                 {"command": ["/bin/true"]}]},
    {"name": "t2", "match": "^y$", "min_interval": 1.0, "actions": [{"toast": "two"}]},
    {"name": "t3", "match": "(?i)y+", "min_interval": 1.0, "actions": [{"command": ["/bin/true"]}]},
]}


def cpu_seconds(pid):
    return support.proc_cpu_ticks(pid) / float(os.sysconf("SC_CLK_TCK"))


def one(mb, triggers):
    env = support.TempEnv()
    try:
        if triggers:
            d = env.configdir()
            os.makedirs(d, mode=0o700)
            path = os.path.join(d, "triggers.json")
            with open(path, "w") as f:
                json.dump(TRIGGERS, f)
            os.chmod(path, 0o600)
        srv = support.ServerProc(env, "bench", extra_env={"SHELL": "/bin/sh", "HOME": env.root})
        try:
            c = support.RawClient(srv.socket)
            c.hello(size=(200, 60), new=True)
            nbytes = mb << 20
            cmd = "yes | head -c %d; echo FLOOD-DONE" % nbytes
            cpu0 = cpu_seconds(srv.pid)
            t0 = time.perf_counter()
            pane = c.ok("new", support.spawn(env, command=["sh", "-c", cmd + "; sleep 60"]))["pane"]
            c.ok("record-start", {"pane": pane})        # in both runs: the bookmark action needs one
            c.wait_text(pane, "FLOOD-DONE", timeout=300)
            wall = time.perf_counter() - t0
            cpu = cpu_seconds(srv.pid) - cpu0
            st = c.ok("stats", {})
            out = {"triggers": triggers, "bytes": nbytes, "wall_s": round(wall, 3),
                   "mb_per_s": round(mb / wall, 1), "server_cpu_s": round(cpu, 3),
                   "feeds": st["panes"][0]["feeds"], "monitors": st.get("monitors", {})}
            c.close()
            return out
        finally:
            srv.stop()
    finally:
        env.close()


def median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2]


def main():
    mb = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    runs = {"none": [], "three": []}
    for _ in range(rounds):
        for label, tr in (("none", False), ("three", True)):
            r = one(mb, tr)
            mon = r["monitors"]
            r["monitors"] = {k: mon.get(k) for k in ("lines", "skipped", "matches", "actions",
                                                    "suppressed", "commands", "scan_us")}
            runs[label].append(r)
    base = median([r["server_cpu_s"] for r in runs["none"]])
    with3 = median([r["server_cpu_s"] for r in runs["three"]])
    wall0 = median([r["wall_s"] for r in runs["none"]])
    wall3 = median([r["wall_s"] for r in runs["three"]])
    print(json.dumps({"mb": mb, "rounds": rounds, "runs": runs,
                      "median_server_cpu_s": {"none": base, "three": with3,
                                              "percent": round(100.0 * (with3 - base) / base, 1)},
                      "median_wall_s": {"none": wall0, "three": wall3,
                                        "percent": round(100.0 * (wall3 - wall0) / wall0, 1)}},
                     indent=1))


if __name__ == "__main__":
    main()
