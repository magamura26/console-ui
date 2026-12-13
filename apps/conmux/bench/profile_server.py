"""cProfile of the conmux server during a workload (X5.2 gate analysis).

    python3 apps/conmux/bench/profile_server.py cat [--mb 20]
    python3 apps/conmux/bench/profile_server.py yes [--secs 5]
    python3 apps/conmux/bench/profile_server.py sgr [--mb 10]

Method. The foreground server runs under `python3 -m cProfile`; a headless
client process is attached (200x61); the workload is `cat` of a plain text
file (cat), `yes` for N seconds (yes), or `cat` of a coloured log with SGR
around three fields of every line (sgr). The server is stopped with
SIGTERM afterwards (cProfile writes its file then) and the functions with
the most own time are printed, followed by the cumulative time of the
stages that matter (os.read, Vt.feed and its parts, encode_frame, sendmsg,
zlib). cProfile slows Python code down (roughly 1.5-2x), so the shares are
what to read, not the absolute seconds.
"""
import argparse
import os
import pstats
import sys
import time

import common
from common import MARK, pause

COLS, ROWS = 200, 60


def sgr_file(mb):
    path = "/tmp/cmbench-sgr-%dmb.txt" % mb
    if os.path.exists(path):
        return path
    import random
    rng = random.Random(5)
    lines = []
    for i in range(4000):
        lines.append("\x1b[2m2026-12-11 08:%02d:%02d\x1b[0m \x1b[1;3%dm%-5s\x1b[0m %s \x1b[36m(%d ms)\x1b[0m\n" % (
            i % 60, (i * 7) % 60, rng.choice([1, 2, 3, 4]), rng.choice(["INFO", "WARN", "ERROR", "DEBUG"]),
            "".join(rng.choice(common.ALPHA) for _ in range(rng.randint(20, 100))), rng.randint(1, 999)))
    block = "".join(lines).encode()
    with open(path + ".part", "wb") as f:
        n = 0
        while n < mb * 1000 * 1000:
            f.write(block)
            n += len(block)
        f.write((MARK + "\n").encode())
    os.rename(path + ".part", path)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("workload", choices=("cat", "yes", "sgr"))
    ap.add_argument("--mb", type=int, default=20)
    ap.add_argument("--secs", type=float, default=5.0)
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--exp", default=None, help="X5.3: experiment set for exp_server.py")
    a = ap.parse_args()
    print(common.header("conmux X5.2: cProfile of the server, workload %s" % a.workload,
                        __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    env = common.Env("prof")
    out = os.path.join(env.root, "server.prof")
    try:
        srv = common.Server(env, "b", profile=out, exp=a.exp)
        d = common.Driver(env, ["new", "-L", "b", "-s", "w"], (COLS, ROWS + 1))
        d.ok("wait_panes", count=1)
        pane = d.call("dump")["layout"]["active"]
        d.ok("wait_text", pane=pane, needle="$")
        t0 = time.perf_counter()
        if a.workload in ("cat", "sgr"):
            path = (common.text_file("/tmp/cmbench-%dmb.txt" % a.mb, a.mb * 1000 * 1000)
                    if a.workload == "cat" else sgr_file(a.mb))
            d.ok("keys", keys=list("cat %s" % path) + ["ENTER"])
            d.ok("wait_text", pane=pane, needle=MARK, timeout=600)
            size = os.path.getsize(path)
            dt = time.perf_counter() - t0
            print("workload: %d bytes in %.3f s = %.1f MB/s under cProfile" % (size, dt, size / 1e6 / dt))
        else:
            d.ok("keys", keys=list("yes") + ["ENTER"])
            pause(a.secs)
            d.ok("keys", keys=["CTRL_C"])
            print("workload: yes for %.1f s" % a.secs)
        d.close()
        srv.close()
        st = pstats.Stats(out)
        st.sort_stats("tottime").print_stats(a.top)
        st.sort_stats("cumulative").print_stats("feed|_drain|encode_frame|sendmsg|compress|_bulk|"
                                                "run_once|_send_frame|housekeep|read", 30)
        st.sort_stats("tottime").print_callers("posix.stat|open_code|zlib.compress", 12)
    finally:
        env.close()


if __name__ == "__main__":
    main()
