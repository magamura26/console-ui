"""Detailed import table: import times, time to the first frame of the
demo home, and the ``-X importtime`` top lists (child interpreters).

    python -m tests.bench.perf imports [--n N]"""
import argparse
import re
import subprocess

from . import kit as pk
from . import measures as M


def series(label, code, n):
    xs = []
    for _ in range(n):
        vals, _wall = M._child(code)
        xs.append(vals)
    cols = list(zip(*xs))
    print("%-36s " % label + "  ".join("med %.1f p95 %.1f" % (pk.med(c), pk.p95(c))
                                       for c in cols) + "  (ms, N=%d)" % n)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf imports")
    ap.add_argument("--n", type=int, default=9)
    args = ap.parse_args(argv)
    n = args.n
    print(pk.env_line())
    series("in-process start (~0)", "print((time.perf_counter() - t0) * 1e3)", n)
    series("import console_ui", "import console_ui; print((time.perf_counter() - t0) * 1e3)", n)
    series("from console_ui import App",
           "from console_ui import App; print((time.perf_counter() - t0) * 1e3)", n)
    series("import demo", "import demo; print((time.perf_counter() - t0) * 1e3)", n)
    for cols, rows in ((100, 30), (200, 60)):
        ins, walls = M.first_frame_ms(n, cols, rows)
        print("%-36s med %.1f p95 %.1f  process wall med %.1f  (ms, N=%d)" % (
            "first frame demo home %dx%d" % (cols, rows), pk.med(ins), pk.p95(ins),
            pk.med(walls), n))
    for mod in ("console_ui", "demo"):
        runs = []
        for _ in range(5):
            p = subprocess.run([M.PY, "-X", "importtime", "-c", "import %s" % mod],
                               capture_output=True, text=True, cwd=pk.REPO)
            d = {}
            for line in p.stderr.splitlines():
                m = re.match(r"import time:\s+(\d+) \|\s+(\d+) \|(\s*)(\S+)", line)
                if m:
                    d[m.group(4)] = (int(m.group(1)), int(m.group(2)))
            runs.append(d)
        rows = []
        for k in set(runs[0]):
            rows.append((pk.med([r[k][1] for r in runs if k in r]),
                         pk.med([r[k][0] for r in runs if k in r]), k))
        rows.sort(reverse=True)
        print("\n-X importtime 'import %s': top 25 by cumulative (median of 5, us)" % mod)
        for cum, self_, k in rows[:25]:
            print("  %8d cum %8d self  %s" % (cum, self_, k))
        rows.sort(key=lambda r: -r[1])
        print("top 15 by self:")
        for cum, self_, k in rows[:15]:
            print("  %8d self %8d cum  %s" % (self_, cum, k))
    return 0
