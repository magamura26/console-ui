"""
bench_viewer.py: FileViewer open, jump and search costs (conmux plan U9).

Standalone tool (not a unittest):
    python tests/bench/bench_viewer.py [--dir DIR] [--reps N] [--keep]

Files are made in DIR (default: the system temp dir; on WSL use /tmp, ext4)
and removed afterwards unless --keep:

  viewer_10g.bin  10 GiB sparse file (truncate), with 1 MiB of log lines
                  written at 0, at 50 % and at the end: the rest is a hole
  viewer_10g_hole.bin  10 GiB sparse file, nothing written: all NUL bytes,
                  no newline (lines are cut every 8 KiB)
  viewer_1g.txt   1 GiB of log lines; what is searched for is only in the
                  last line (forwards) or the first (backwards)

Measured, best and median of N fresh opens (a new LocalSource each time):

  open + first screen of each 10 GiB file (120x40 viewer, wrap and
      unwrapped): wall time and bytes the source returned
  END, 50 % and the start of the hole (25 %) from the open file: time, bytes
  search through 1 GiB: Searcher alone (MB/s) for a literal, a regex with a
      literal prefix and a regex led by a character class, forwards; the
      literal backwards from the end to the start
  search through 1 GiB inside a running App (the Harness drives App.run):
      MB/s end to end and the gaps between two loop passes (what a key
      pressed during the search would wait for): longest, 99th percentile,
      median, and how many were longer than a 30 fps frame (33 ms)

The load average is printed with the numbers (other work on the machine
shows up in them).
"""
import argparse
import os
import re
import statistics
import sys
import tempfile
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App  # noqa: E402
from console_ui.bytesource import LocalSource, Searcher  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_view import FileViewer  # noqa: E402

GIB = 1024 ** 3
W, H = 120, 40


def load():
    try:
        return "load average %.2f %.2f %.2f" % os.getloadavg()
    except (AttributeError, OSError):
        return "load average n/a"


def log_lines(n_bytes, seed=1):
    import random
    rng = random.Random(seed)
    words = ("GET", "POST", "/api/v1/items", "/login", "200", "404", "500", "user=alice",
             "user=bob", "ms=12", "ms=340", "cache=hit", "cache=miss", "INFO", "WARN",
             "worker-3", "worker-7", "retry", "ok")
    out = []
    size = 0
    i = 0
    while size < n_bytes:
        ln = "2026-12-11T10:%02d:%02d.%03d %s\n" % (
            i // 3600 % 60, i // 60 % 60, i % 1000,
            " ".join(rng.choice(words) for _ in range(rng.randint(4, 12))))
        b = ln.encode()
        out.append(b)
        size += len(b)
        i += 1
    return b"".join(out)[:n_bytes]


def make_sparse(path, text=True):
    block = log_lines(1 << 20)
    with open(path, "wb") as f:
        f.truncate(10 * GIB)
        if not text:
            return
        for off in (0, 5 * GIB, 10 * GIB - len(block)):
            f.seek(off)
            f.write(block)


def make_text(path):
    block = log_lines(1 << 20, seed=2)
    first = b"FIRST_LINE_MARK\n"
    with open(path, "wb") as f:
        f.write(first)
        f.write(block[len(first):])
        for _ in range(1022):
            f.write(block)
        tail = block[:(1 << 20) - 64]
        f.write(tail)
        last = b"\n123-4567 fatal: code=99 NEEDLE_AT_END\n"
        f.write(b"x" * (64 - len(last)) + last)


def stats(values):
    return min(values), statistics.median(values)


def draw(view):
    scr = Screen(W, H)
    view.draw(scr, 0, None, True)
    return scr


def bench_open(path, reps, wrap):
    times, reads = [], []
    for _ in range(reps):
        t0 = time.perf_counter()
        src = LocalSource(path)
        v = FileViewer(0, 0, W, H, source=src, wrap=wrap)
        draw(v)
        times.append(time.perf_counter() - t0)
        reads.append(src.bytes_read)
        src.close()
    return times, reads


def bench_jump(path, reps, wrap, how):
    times, reads = [], []
    for _ in range(reps):
        src = LocalSource(path)
        v = FileViewer(0, 0, W, H, source=src, wrap=wrap)
        draw(v)
        before = src.bytes_read
        t0 = time.perf_counter()
        how(v)
        draw(v)
        times.append(time.perf_counter() - t0)
        reads.append(src.bytes_read - before)
        src.close()
    return times, reads


def bench_searcher(path, reps, **kw):
    rates = []
    found = None
    for _ in range(reps):
        src = LocalSource(path)
        job = Searcher(src, **kw)
        t0 = time.perf_counter()
        while not job.step(0.008):
            pass
        dt = time.perf_counter() - t0
        rates.append(job.scanned / dt / 1e6)
        found = job.found
        src.close()
    return rates, found


def bench_in_app(path, query, mode):
    src = LocalSource(path)
    v = FileViewer(0, 0, W, H, source=src)
    app = App(cols=W, rows=H)
    app.intro = None
    app.add(v)
    app._focus_widget(v)
    ticks = []
    state = {"started": False, "t0": None, "t1": None}

    def tick():
        now = time.perf_counter()
        ticks.append(now)
        if not state["started"]:
            state["started"] = True
            state["t0"] = time.perf_counter()
            v.search(query, mode=mode)
        elif v.busy is None and state["t1"] is None:
            state["t1"] = now
            app.quit()

    app.on_tick = tick
    h = Harness(app, size=(W, H))
    # The Harness keeps a copy of every frame (four lists of W*H cells): over
    # thousands of passes the young-generation GC then spends tens of ms
    # walking them, which a real App does not. Keep none.
    from unittest import mock
    from console_ui import testing
    with mock.patch.object(testing.Frame, "from_screen",
                           classmethod(lambda cls, scr, ansi="": None)):
        h.run([[]], max_ticks=10 ** 7)
    src.close()
    t0, t1 = state["t0"], state["t1"]
    gaps = [b - a for a, b in zip(ticks, ticks[1:]) if a >= t0 and b <= t1]
    mb = (v.match[0] if v.match else os.path.getsize(path)) / 1e6
    gaps.sort()
    p99 = gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))]
    over = sum(1 for g in gaps if g > 1.0 / 30)
    return mb / (t1 - t0), gaps[-1], statistics.median(gaps), p99, over, len(gaps), v.match


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=tempfile.gettempdir())
    ap.add_argument("--reps", type=int, default=7)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    big = os.path.join(a.dir, "viewer_10g.bin")
    hole = os.path.join(a.dir, "viewer_10g_hole.bin")
    txt = os.path.join(a.dir, "viewer_1g.txt")
    core = os.environ.get("CONUI_CORE", "(default)")
    print("python %s, CONUI_CORE=%s, %s" % (sys.version.split()[0], core, sys.platform))
    print(load())
    try:
        if not os.path.exists(big):
            make_sparse(big)
        if not os.path.exists(hole):
            make_sparse(hole, text=False)
        if not os.path.exists(txt):
            t0 = time.perf_counter()
            make_text(txt)
            print("made 1 GiB text in %.1f s" % (time.perf_counter() - t0))
        print("\n10 GiB sparse file, %dx%d viewer, best / median of %d" % (W, H, a.reps))
        for path in (big, hole):
            for wrap in (True, False):
                t, r = bench_open(path, a.reps, wrap)
                print("  %s open + first screen (wrap=%s): %.2f / %.2f ms, read %d / %d bytes"
                      % (os.path.basename(path), wrap, 1e3 * min(t), 1e3 * statistics.median(t),
                         min(r), max(r)))
        for name, how in (("END", lambda v: v.end()),
                          ("50 %", lambda v: v.goto_percent(50)),
                          ("25 % (in the hole)", lambda v: v.goto_percent(25))):
            for wrap in (True, False):
                t, r = bench_jump(big, a.reps, wrap, how)
                print("  %s (wrap=%s): %.2f / %.2f ms, read %d / %d bytes"
                      % (name, wrap, 1e3 * min(t), 1e3 * statistics.median(t), min(r), max(r)))
        print(load())
        size = os.path.getsize(txt)
        print("\nsearch through %d bytes (1 GiB), Searcher alone, MB/s best / median of %d"
              % (size, max(1, a.reps // 2)))
        n = max(1, a.reps // 2)
        cases = (("text 'NEEDLE_AT_END'", dict(needle=b"NEEDLE_AT_END", start=0)),
                 ("regex 'fatal: code=\\d+ NEEDLE'",
                  dict(regex=re.compile(rb"fatal: code=\d+ NEEDLE", re.M), start=0)),
                 ("regex '[0-9]{3}-[0-9]{4} fatal'",
                  dict(regex=re.compile(rb"[0-9]{3}-[0-9]{4} fatal", re.M), start=0)),
                 ("text 'FIRST_LINE_MARK' backwards from the end",
                  dict(needle=b"FIRST_LINE_MARK", start=size, backwards=True)))
        for name, kw in cases:
            rates, found = bench_searcher(txt, n, **kw)
            print("  %s: %.0f / %.0f MB/s, found at %s" % (name, max(rates),
                                                          statistics.median(rates), found))
        print(load())
        print("\nsearch through 1 GiB inside App.run (Harness), slice budget %.0f ms"
              % (1e3 * FileViewer.slice_budget))
        for query, mode in (("NEEDLE_AT_END", "text"), (r"fatal: code=\d+ NEEDLE", "regex"),
                            (r"[0-9]{3}-[0-9]{4} fatal", "regex")):
            rate, worst, med, p99, over, passes, match = bench_in_app(txt, query, mode)
            print("  %s %r: %.0f MB/s, loop gap longest %.1f ms, p99 %.1f ms, median %.1f ms,"
                  " %d of %d passes over 33 ms, match %s"
                  % (mode, query, rate, 1e3 * worst, 1e3 * p99, 1e3 * med, over, passes, match))
        print(load())
    finally:
        if not a.keep:
            for p in (big, hole, txt):
                if os.path.exists(p):
                    os.remove(p)


if __name__ == "__main__":
    main()
