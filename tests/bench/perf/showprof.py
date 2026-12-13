"""Compact view of a .prof: top N by cumulative and by tottime, short names.

    python -m tests.bench.perf showprof PATH [N]"""
import argparse
import pstats

_SHORT = ("console_ui", "demo", "lab", "features", "usecases", "kit")


def name(k):
    f, line, fn = k
    if f == "~":
        return fn
    parts = f.replace("\\", "/").split("/")
    short = "/".join(parts[-2:]) if len(parts) > 1 and parts[-2] in _SHORT else parts[-1]
    return "%s:%d %s" % (short, line, fn)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf showprof")
    ap.add_argument("path")
    ap.add_argument("n", nargs="?", type=int, default=25)
    args = ap.parse_args(argv)
    st = pstats.Stats(args.path)
    tot = st.total_tt
    rows = list(st.stats.items())
    print("total profiled time %.3f s" % tot)
    for title, key in (("cumulative", 3), ("self (tottime)", 2)):
        print("-- top %d by %s:  ncalls  tottime  cumtime  %%self  name" % (args.n, title))
        for k, v in sorted(rows, key=lambda kv: -kv[1][key])[:args.n]:
            _cc, nc, tt, ct, _ = v
            print("  %10d %8.3f %8.3f %5.1f%%  %s" % (nc, tt, ct, 100 * tt / tot, name(k)[:110]))
    return 0
