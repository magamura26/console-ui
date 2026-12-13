"""X5.2 metric (6): `conmux ls` wall time against `tmux ls`.

    python3 apps/conmux/bench/ls_time.py [--runs 20]

Method. apps/conmux/conmux and console_ui are copied to a fresh directory
under /tmp (ext4; the work tree on /mnt/d is a 9p mount where every import
stat costs far more), byte-compiled once there, and `python3 -m conmux ls`
is run from that copy with PYTHONPATH pointing at it only (and
PYTHONUSERBASE unset, so the user site with the Rust core is not on the
path: `ls` loads no console_ui anyway). A conmux server with one session
of 3 panes is running. Wall time from subprocess start to exit
(perf_counter around subprocess.run, output captured), N runs after 3
warm-up runs; best and median. The same for `tmux ls` against a tmux
server with one session of 3 panes. The same conmux command is also timed
from the /mnt/d tree for reference.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time

import common


def timed(argv, env, runs):
    for _ in range(3):
        subprocess.run(argv, env=env, capture_output=True)
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        r = subprocess.run(argv, env=env, capture_output=True, text=True)
        out.append(time.perf_counter() - t)
        if r.returncode != 0:
            raise RuntimeError("%s: %s" % (argv, r.stderr))
    return out, r.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20)
    a = ap.parse_args()
    print(common.header("conmux X5.2 (6): conmux ls vs tmux ls", __doc__.split("Method.", 1)[1].split("\n\n")[0]))
    env = common.Env("ls")
    try:
        tree = os.path.join(env.root, "tree")
        os.mkdir(tree)
        shutil.copytree(os.path.join(common.PKG, "conmux"), os.path.join(tree, "conmux"))
        shutil.copytree(os.path.join(common.ROOT, "console_ui"), os.path.join(tree, "console_ui"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        subprocess.run([sys.executable, "-m", "compileall", "-q", tree], check=True)
        srv = common.Server(env, "b")
        r = srv.command("new", common.spawn_args(env, name="w", size=[200, 60]))
        p2 = srv.command("split", common.spawn_args(env, pane=r["pane"], dir="h"))["pane"]
        srv.command("split", common.spawn_args(env, pane=p2, dir="v"))
        e = env.env()
        e["PYTHONPATH"] = tree
        e.pop("PYTHONUSERBASE", None)
        argv = [sys.executable, "-m", "conmux", "ls", "-L", "b"]
        print("tree copy on %s: %s" % (common.fs_type(tree), tree))
        ext4, out = timed(argv, e, a.runs)
        print("conmux ls output: %r" % out.strip())
        e2 = env.env()
        mnt, _o = timed(argv, e2, a.runs)
        rows = [("conmux ls (ext4 copy)", ext4), ("conmux ls (/mnt/d 9p tree)", mnt)]
        if common.TMUX:
            common.tmux(env, "new-session", "-d", "-s", "w", "-x", "200", "-y", "60", "/bin/sh")
            common.tmux(env, "split-window", "-h", "-t", "w", "/bin/sh")
            common.tmux(env, "split-window", "-v", "-t", "w", "/bin/sh")
            tm, out = timed([common.TMUX, "-L", "bench", "ls"], env.env(), a.runs)
            print("tmux ls output: %r" % out.strip())
            rows.insert(0, ("tmux ls", tm))
        print("\n%-28s %9s %9s  (ms, %d runs)" % ("command", "best", "median", a.runs))
        for name, v in rows:
            print("%-28s %9.1f %9.1f" % (name, min(v) * 1000, common.median(v) * 1000))
        print("[%s]" % common.uptime())
    finally:
        env.close()


if __name__ == "__main__":
    main()
