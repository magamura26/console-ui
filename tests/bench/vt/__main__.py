"""
Throughput and memory of the terminal emulator (console_ui.vt), conmux plan
U3.7.

    python3 tests/bench/vt [--reps N] [--json] [--compare]

The emulator measured is ``console_ui.vt.Vt``: the Python one, or the Rust
one when the accelerator is active (``CONUI_CORE``; the first line of the
output says which). ``--compare`` (conmux plan U5.4) feeds both in one
process and prints, per workload, the Python figure, the Rust figure, the
difference and the change in per cent.

Offline feed (bytes -> grid + history) on a 200x60 pane, best of N runs
(default 5), in chunks of 64 KiB (a drained PTY read) and of 1 230 bytes
(the median of one read per wake-up):

    plain text      the text of tests/bench/writepath.py (4 700 lines
                    of 20-120 characters) twelve times: the bulk scroll path
    plain, no bulk  the same with the bulk path off: the run path
    coloured log    a log with SGR around the time, the level and the tail
                    of every line
    vim scroll      tests/vt_corpus/vim.raw (a recorded vim session: scroll,
                    search, split, syntax colours) forty times
    full screen     tests/vt_corpus/htoplike.raw forty times (cursor
                    addressing and repaints, no scrolling)
    ls --color      tests/vt_corpus/ls_color.raw forty times
    unicode text    lines of accented Latin, CJK, an emoji and a combining
                    mark: narrow runs, the cluster path, and in large
                    chunks the bulk path for such lines

and: the time to find the rows a client lacks (``rows_since``), the hot
grid in bytes, the history of 10 000 lines in bytes, a snapshot.

The plan's targets (pure Python, WSL 3.9.21, 200x60): plain text
>= 60 MB/s, coloured log >= 8 MB/s, hot grid <= 160 KB, changed rows
<= 5 us. The write-path baseline is tests/bench/writepath.py
(152.2 MB/s for the bare bulk path, no parser, no history limits).
"""
import json
import os
import random
import sys
import time
import tracemalloc
import types

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import vt as _vt  # noqa: E402
from console_ui.vt import Vt  # noqa: E402

NATIVE = Vt is not _vt.PyVt

COLS, ROWS = 200, 60
ALPHA = "abcdefghijklmnopqrstuvwxyz0123456789 /._-"


def text_lines():
    rng = random.Random(7)
    return ["".join(rng.choice(ALPHA) for _ in range(rng.randint(20, 120)))
            for _ in range(4700)]


def corpus(name, times=40):
    with open(os.path.join(REPO, "tests", "vt_corpus", name + ".raw"), "rb") as f:
        return f.read() * times


def workloads():
    lines = text_lines()
    plain = ("\r\n".join(lines) + "\r\n").encode() * 12
    log = "".join(
        "\x1b[90m2026-12-11 10:%02d:%02d\x1b[0m \x1b[%dm%s\x1b[0m worker[%d]: %s\x1b[0m\r\n"
        % (i // 60 % 60, i % 60, (32, 32, 32, 33, 31)[i % 5],
           ("INFO ", "INFO ", "DEBUG", "WARN ", "ERROR")[i % 5], i % 17,
           lines[i % 4700][:70].replace("/", "\x1b[36m/\x1b[39m", 1))
        for i in range(30000)).encode()
    uni = ("".join("%d größe naïve 漢字かな ──│ "
                   "\U0001f600 é %s\r\n" % (i, lines[i % 4700][:30])
                   for i in range(8000))).encode()
    return [
        ("plain text", plain, True),
        ("plain, no bulk", plain[:len(plain) // 4], False),
        ("coloured log", log, True),
        ("vim scroll", corpus("vim"), True),
        ("full screen", corpus("htoplike"), True),
        ("ls --color", corpus("ls_color"), True),
        ("unicode text", uni, True),
    ]


def best(fn, reps):
    t = []
    for _ in range(reps):
        a = time.perf_counter()
        fn()
        t.append(time.perf_counter() - a)
    return min(t)


def feed_time(data, size, bulk, reps, cls=None):
    chunks = [data[i:i + size] for i in range(0, len(data), size)]
    cls = cls or Vt

    def run():
        v = cls(COLS, ROWS)
        v.bulk = bulk
        feed = v.feed
        for c in chunks:
            feed(c)
    return best(run, reps)


def changed_rows(reps):
    v = Vt(COLS, ROWS)
    v.feed(("\r\n".join(text_lines()[:ROWS - 1])).encode())
    gen = v.gen
    n = 20000
    out = {}

    def scan():
        since = v.rows_since
        for _ in range(n):
            since(gen)
    out["nothing changed"] = best(scan, reps) / n * 1e6
    v.feed(b"\x1b[10;5Hx")
    out["one row changed"] = best(scan, reps) / n * 1e6
    gen = -1
    out["every row changed"] = best(scan, reps) / n * 1e6
    return out


def memory():
    out = {}
    tracemalloc.start()
    a = tracemalloc.get_traced_memory()[0]
    v = Vt(COLS, ROWS, history_limit=0)
    b = tracemalloc.get_traced_memory()[0]
    out["new pane, traced"] = b - a
    v.feed((("abcdefghij" * 20) + "\r\n").encode() * 59 + b"last")
    v.feed(b"\x1b[H")
    c = tracemalloc.get_traced_memory()[0]
    out["pane with a full screen, traced"] = c - a
    tracemalloc.stop()
    if NATIVE:
        # (the rows Python sees are copies; the grid itself is two u32 per cell)
        out["hot grid (native: 8 bytes per cell)"] = 8 * sum(len(r[0]) for r in v._rows)
    else:
        out["hot grid (rows, glyph lists, style arrays)"] = sum(
            sys.getsizeof(r) + sys.getsizeof(r[0]) + sys.getsizeof(r[1])
            for r in v._rows) + sys.getsizeof(v._rows)
    v = Vt(COLS, ROWS)
    lines = text_lines() * 3
    data = ("\r\n".join(lines[:10059]) + "\r\n").encode()
    for i in range(0, len(data), 65536):
        v.feed(data[i:i + 65536])
    st = v.history_stats()
    out["history 10 000 lines after the feed"] = st["warm_bytes"] + st["cold_bytes"]
    t = time.perf_counter()
    while v.housekeep():
        pass
    out["housekeep, ms"] = round((time.perf_counter() - t) * 1e3, 2)
    st = v.history_stats()
    out["history 10 000 lines settled"] = st["warm_bytes"] + st["cold_bytes"]
    out["  of that warm (%d rows)" % st["warm_rows"]] = st["warm_bytes"]
    out["  of that cold (%d rows, zlib)" % st["cold_rows"]] = st["cold_bytes"]
    t = time.perf_counter()
    snap = v.snapshot()
    out["snapshot, bytes"] = len(snap)
    out["snapshot, ms"] = round((time.perf_counter() - t) * 1e3, 2)
    t = time.perf_counter()
    Vt.from_snapshot(snap)
    out["restore, ms"] = round((time.perf_counter() - t) * 1e3, 2)
    return out


def load():
    try:
        with open("/proc/loadavg") as f:
            return f.read().strip()
    except OSError:
        return "n/a"


def compare(reps):
    """Python against Rust, the same chunks, one process."""
    if not NATIVE:
        sys.exit("--compare needs the accelerator with the emulator (CORE_ABI 5, CONUI_CORE not py)")
    print("python %s on %s, pane %dx%d, best of %d, load average %s" % (
        sys.version.split()[0], sys.platform, COLS, ROWS, reps, load()))
    print("%-16s %7s  %10s %10s %10s %9s" % ("workload", "chunk", "py MB/s", "rust MB/s", "diff MB/s", "change"))
    out = []
    for name, data, bulk in workloads():
        for size in (65536, 1230):
            mb = len(data) / 1e6
            a = mb / feed_time(data, size, bulk, reps, _vt.PyVt)
            b = mb / feed_time(data, size, bulk, reps, Vt)
            out.append({"name": name, "chunk": size, "py_mb_s": round(a, 2), "rust_mb_s": round(b, 2)})
            print("%-16s %7d  %10.1f %10.1f %+10.1f %+8.0f%%" % (name, size, a, b, b - a, (b - a) / a * 100))
    print("load average after: %s" % load())
    return out


def main(argv):
    reps = 5
    if "--reps" in argv:
        reps = int(argv[argv.index("--reps") + 1])
    if "--compare" in argv:
        out = compare(reps)
        if "--json" in argv:
            print(json.dumps(out))
        return
    result = {"python": sys.version.split()[0], "platform": sys.platform,
              "size": [COLS, ROWS], "reps": reps, "feed": [], }
    result["emulator"] = "rust" if NATIVE else "python"
    print("python %s on %s, pane %dx%d, best of %d, emulator: %s, load average %s" % (
        result["python"], sys.platform, COLS, ROWS, reps, result["emulator"], load()))
    print("%-16s %9s  %18s  %18s" % ("workload", "bytes", "64 KiB chunks", "1 230 byte chunks"))
    for name, data, bulk in workloads():
        row = {"name": name, "bytes": len(data)}
        cells = []
        for size in (65536, 1230):
            t = feed_time(data, size, bulk, reps)
            row[str(size)] = {"ms": round(t * 1e3, 2), "mb_s": round(len(data) / 1e6 / t, 2)}
            cells.append("%8.1f ms %6.1f MB/s" % (t * 1e3, len(data) / 1e6 / t))
        result["feed"].append(row)
        print("%-16s %9d  %s  %s" % (name, len(data), cells[0], cells[1]))
    result["rows_since_us"] = changed_rows(reps)
    for k, us in result["rows_since_us"].items():
        print("rows_since, %-22s %6.2f us per pane" % (k, us))
    result["memory"] = memory()
    for k, n in result["memory"].items():
        print("%-46s %10s" % (k, n))
    if "--json" in argv:
        print(json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1:])
