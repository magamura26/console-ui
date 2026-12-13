"""X5.2 metric (5): diff traffic.

    python3 apps/conmux/bench/traffic.py [--secs 30]

Method.
  (5a) A 1 Hz full-screen updater (TOPISH below: like a naive `top`, it
       homes the cursor once a second and rewrites all 60 rows of a 200x60
       table: a header with the time and counters, 59 process rows of which
       about a third change their numbers each second) runs alone in a
       200x60 pane for N seconds (default 30) after a 3 s warm-up.
       conmux: PANE_ROWS bytes per second from the server's frame_bytes
       counter (frame payloads; message headers add 5 bytes and the pane
       id about 2 per frame), with a headless client attached. Also the
       bytes per second a real `conmux attach` writes to its terminal.
       tmux: the bytes per second its attached client writes to its
       terminal (tmux's server-to-client socket carries that output, so
       this is tmux's equivalent of conmux's socket traffic; conmux's own
       client-to-terminal output is given next to it).
  (5b) Rows per frame while text scrolls: a producer prints 600 lines a
       second (10 per 60 Hz frame) for 10 s in a 200x60 pane; a raw
       protocol client (tests/support.RawClient) records every PANE_ROWS
       frame: rows carried, lines scrolled since the previous frame
       (shift), bytes. Then the same for `cat` of a 20 MB file (a flood).
"""
import argparse
import os
import statistics
import sys
import time

import common
from common import pause

COLS, ROWS = 200, 60

TOPISH = r'''
import random, select, sys, time
rng = random.Random(3)
rows = [[1000 + i, "user%02d" % (i % 7), 0.0, rng.uniform(0, 5), "command-%03d --flag value" % i]
        for i in range(59)]
out = sys.stdout
n = 0
while True:
    n += 1
    for r in rng.sample(rows, 20):
        r[2] = round(rng.uniform(0, 99.9), 1)
        r[3] = round(rng.uniform(0, 9.9), 1)
    lines = ["top-ish - %s up %d s, tasks: 59, load average: %.2f" % (
        time.strftime("%H:%M:%S"), n, rng.uniform(0, 4))]
    for r in sorted(rows, key=lambda r: -r[2]):
        lines.append("%7d %-8s %5.1f %5.1f %s" % tuple(r))
    out.write("\x1b[H" + "\r\n".join(l.ljust(199)[:199] for l in lines))
    out.flush()
    select.select([], [], [], 1.0 - (time.time() % 1.0))
'''

SCROLLER = r'''
import select, sys, time
rate, secs = float(sys.argv[1]), float(sys.argv[2])
t0 = time.monotonic()
i = 0
while True:
    now = time.monotonic() - t0
    if now >= secs:
        break
    due = int(now * rate)
    while i < due:
        i += 1
        sys.stdout.write("scrolling line %d %s\n" % (i, "x" * (i % 150)))
    sys.stdout.flush()
    select.select([], [], [], 1.0 / rate)
sys.stdout.write("SCROLL-DONE\n")
sys.stdout.flush()
select.select([], [], [], 3600)
'''


def topish_path(env):
    p = os.path.join(env.root, "topish.py")
    with open(p, "w") as f:
        f.write(TOPISH)
    return p


def conmux_topish(secs):
    env = common.Env("tr")
    try:
        srv = common.Server(env, "b")
        prog = topish_path(env)
        srv.command("new", common.spawn_args(env, name="w", size=[COLS, ROWS],
                                             command=[sys.executable, prog]))
        d = common.Driver(env, ["attach", "-L", "b", "-t", "w"], (COLS, ROWS + 1))
        d.ok("wait_panes", count=1)
        c = common.conmux_attach(env, "b", COLS, ROWS + 1, session="w", core="py")
        c.drain(3.0, 10)
        pause(0.0)
        b0 = srv.stats()
        tb0 = c.total
        t0 = time.monotonic()
        end = t0 + secs
        while time.monotonic() < end:
            c.drain(end - time.monotonic(), end - time.monotonic())
        b1 = srv.stats()
        wall = time.monotonic() - t0
        # two clients are attached: the frame counters count both
        return {"wall": wall, "frame_bytes": (b1["frame_bytes"] - b0["frame_bytes"]) / 2.0,
                "frames": (b1["frames"] - b0["frames"]) / 2.0, "tty_bytes": c.total - tb0}
    finally:
        env.close()


def tmux_topish(secs):
    env = common.Env("trt")
    try:
        prog = topish_path(env)
        common.tmux(env, "new-session", "-d", "-s", "b", "-x", str(COLS), "-y", str(ROWS),
                    "%s %s" % (sys.executable, prog))
        common.tmux(env, "set", "-g", "status", "off")
        c = common.tmux_attach(env, COLS, ROWS)
        c.drain(3.0, 10)
        tb0 = c.total
        t0 = time.monotonic()
        end = t0 + secs
        while time.monotonic() < end:
            c.drain(end - time.monotonic(), end - time.monotonic())
        return {"wall": time.monotonic() - t0, "tty_bytes": c.total - tb0}
    finally:
        env.close()


def rows_per_frame(command, done_text, rows=ROWS):
    env = common.Env("rpf")
    try:
        srv = common.Server(env, "b")
        r = srv.command("new", common.spawn_args(env, name="w", size=[COLS, rows]))
        pane = r["pane"]
        c = common.support.RawClient(srv.socket, timeout=600)
        c.hello(size=(COLS, rows + 1), session="w")
        c.wait(lambda: pane in c.mirrors and "$" in c.screen(pane), what="prompt")
        c.drain(0.3)
        n0 = len(c.frames)
        srv.command("send-keys", {"pane": pane, "text": command + "\r"})
        c.wait_text(pane, done_text, timeout=600)
        c.drain(0.3)
        fr = [f for f in c.frames[n0:] if f[0] == pane and not f[4]]
        c.close()
        if len(fr) < 2:
            return None
        span = fr[-1][1] - fr[0][1]
        nrows = [f[3] for f in fr]
        shift = [f[6] for f in fr]
        within = sum(1 for f in fr if f[3] <= min(f[6], rows) + 1)
        return {"frames": len(fr), "fps": (len(fr) - 1) / span if span > 0 else 0,
                "rows_mean": statistics.mean(nrows), "rows_max": max(nrows),
                "shift_mean": statistics.mean(shift), "within": within * 100.0 / len(fr),
                "bytes_mean": statistics.mean(f[5] for f in fr)}
    finally:
        env.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=30.0)
    a = ap.parse_args()
    print(common.header("conmux X5.2 (5): diff traffic",
                        "see the module text (python3 traffic.py --help shows it)"))
    print("\n(5a) 1 Hz full-screen updater, 200x60, %.0f s" % a.secs)
    r = conmux_topish(a.secs)
    print("  conmux  socket (PANE_ROWS payload) %.0f B/s, %.2f frames/s; "
          "its tty client writes %.0f B/s to the terminal [%s]" % (
              r["frame_bytes"] / r["wall"], r["frames"] / r["wall"], r["tty_bytes"] / r["wall"],
              common.uptime()))
    if common.TMUX:
        t = tmux_topish(a.secs)
        print("  tmux    client writes %.0f B/s to the terminal (= its socket traffic) [%s]" % (
            t["tty_bytes"] / t["wall"], common.uptime()))
    sys.stdout.flush()
    print("\n(5b) rows per frame, 200x60 pane (within = frames carrying at most the "
          "scrolled-in lines + 1)")
    env = common.Env("scr")
    prog = os.path.join("/tmp", "cmbench-scroller.py")
    with open(prog, "w") as f:
        f.write(SCROLLER)
    env.close()
    r = rows_per_frame("%s %s 600 10" % (sys.executable, prog), "SCROLL-DONE")
    print("  600 lines/s: %(frames)d frames, %(fps).1f frames/s, rows/frame mean %(rows_mean).1f "
          "max %(rows_max)d, scrolled/frame mean %(shift_mean).1f, within %(within).1f %%, "
          "%(bytes_mean).0f B/frame" % r)
    path = "/tmp/cmbench-20mb.txt"
    common.text_file(path, 20 * 1000 * 1000)
    r = rows_per_frame("cat %s" % path, common.MARK)
    print("  cat 20 MB:   %(frames)d frames, %(fps).1f frames/s, rows/frame mean %(rows_mean).1f "
          "max %(rows_max)d, scrolled/frame mean %(shift_mean).1f, within %(within).1f %%, "
          "%(bytes_mean).0f B/frame" % r)


if __name__ == "__main__":
    main()
