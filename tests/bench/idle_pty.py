"""idle_pty.py: idle wake-ups and CPU of an App on a real PTY (POSIX).

    python3 tests/bench/idle_pty.py [SECONDS] [--tick T] [--json OUT]

Spawns this file with ``--child`` on a pseudo-terminal
(``console_ui.ptyproc``). The child runs an ``App`` (default
``TtyTransport``, raw mode, alternate screen, SIGWINCH) holding a ListBox,
with ``tick_interval = None`` (or ``--tick T``), and counts its loop passes
(``App._ingest`` calls). The parent waits for the first frame, sends "m"
(mark), waits SECONDS, reads the child's CPU ticks from ``/proc/<pid>/stat``
at both ends, then sends "q". The child reports the passes between the two
keys (neither key's own pass counted) and its own ``process_time``.

Prints one JSON object; ``measure(secs, tick)`` returns it.
"""
import json
import os
import select
import sys
import time

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, REPO)


def _child(tick):
    from console_ui import App
    from console_ui.widgets import ListBox

    app = App()
    app.tick_interval = tick
    app.add(ListBox(2, 2, ["item %d" % i for i in range(50)], w=30, h=10))
    passes = [0]
    orig = app._ingest

    def counting(events, t0):
        passes[0] += 1
        return orig(events, t0)
    app._ingest = counting
    marks = {}

    def capture(a, key):
        if key == "m":
            marks["p0"] = passes[0]
            marks["cpu0"] = time.process_time()
            marks["t0"] = time.monotonic()
            return None
        if key == "q":
            marks["p1"] = passes[0]
            marks["cpu1"] = time.process_time()
            marks["t1"] = time.monotonic()
            a.quit()
            return None
        return key
    app.key_capture = capture
    app.run()
    out = {"passes": marks["p1"] - marks["p0"] - 1,
           "secs": round(marks["t1"] - marks["t0"], 3),
           "child_cpu_s": round(marks["cpu1"] - marks["cpu0"], 4)}
    sys.stdout.write("\r\nIDLE_RESULT %s\r\n" % json.dumps(out))
    sys.stdout.flush()


def _cpu_ticks(pid):
    with open("/proc/%d/stat" % pid) as f:
        rest = f.read().rsplit(")", 1)[1].split()
    return int(rest[11]) + int(rest[12])        # utime + stime (fields 14, 15)


def _read_for(fd, secs, until=None):
    buf = b""
    end = time.monotonic() + secs
    while True:
        left = end - time.monotonic()
        if left <= 0 or (until is not None and until in buf):
            return buf
        r = select.select([fd], [], [], left)[0]
        if not r:
            return buf
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            return buf
        if not chunk:
            return buf
        buf += chunk


def measure(secs=60.0, tick=None):
    from console_ui import ptyproc
    argv = [sys.executable, os.path.abspath(__file__), "--child"]
    if tick is not None:
        argv += ["--tick", repr(tick)]
    env = dict(os.environ, TERM="xterm-256color")
    pid, fd = ptyproc.spawn(argv, 100, 30, env=env)
    try:
        _read_for(fd, 5.0, until=b"item 9")      # the first frame is out
        _read_for(fd, 0.5)                        # settle
        os.write(fd, b"m")
        _read_for(fd, 0.2)
        c0 = _cpu_ticks(pid)
        t0 = time.monotonic()
        _read_for(fd, secs)                        # drains output, if any
        c1 = _cpu_ticks(pid)
        t1 = time.monotonic()
        os.write(fd, b"q")
        tail = _read_for(fd, 10.0, until=b"}")
    finally:
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        os.close(fd)
    line = tail.split(b"IDLE_RESULT ", 1)[1].split(b"}", 1)[0] + b"}"
    res = json.loads(line.decode())
    res.update({"tick_interval": tick, "cpu_ticks": c1 - c0,
                "clk_tck": os.sysconf("SC_CLK_TCK"),
                "measured_s": round(t1 - t0, 3),
                "passes_per_s": round(res["passes"] / max(res["secs"], 1e-9), 3),
                "python": sys.version.split()[0]})
    return res


def main():
    args = sys.argv[1:]
    tick = None
    if "--tick" in args:
        tick = float(args[args.index("--tick") + 1])
    if "--child" in args:
        _child(tick)
        return
    skip = set()
    for opt in ("--tick", "--json"):
        if opt in args:
            skip.add(args.index(opt) + 1)
    nums = [a for i, a in enumerate(args)
            if i not in skip and a.replace(".", "", 1).isdigit()]
    secs = float(nums[0]) if nums else 60.0
    res = measure(secs, tick)
    text = json.dumps(res, indent=1)
    print(text)
    if "--json" in args:
        with open(args[args.index("--json") + 1], "w") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
