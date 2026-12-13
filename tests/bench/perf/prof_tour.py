"""cProfile of the demo tour (``run_demo.py --record``), un-throttled.

    python -m tests.bench.perf prof-tour [--noprof] [--out DIR]

Writes ``tour.cast`` (the recording), ``prof_tour.prof`` and
``prof_tour.txt`` into DIR (default ``bench-results/perf/prof``).
``--noprof`` only times the tour."""
import argparse
import cProfile
import io
import os
import pstats
import runpy
import sys
import time

from . import kit as pk
from .prof import DEFAULT_OUT


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf prof-tour")
    ap.add_argument("--noprof", action="store_true")
    ap.add_argument("--out", default=DEFAULT_OUT, metavar="DIR")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    cast = os.path.join(args.out, "tour.cast")
    script = os.path.join(pk.REPO, "run_demo.py")
    c0 = pk.calib()
    saved = sys.argv
    sys.argv = [script, "--record", cast]
    t = time.perf_counter()
    cpu = time.process_time()
    pr = None if args.noprof else cProfile.Profile()
    try:
        if pr is not None:
            pr.enable()
        try:
            runpy.run_path(script, run_name="__main__")
        except SystemExit:
            pass
        finally:
            if pr is not None:
                pr.disable()
    finally:
        sys.argv = saved
    wall = time.perf_counter() - t
    if pr is None:
        print("tour unprofiled wall %.2f s cpu %.2f s calibration %.2f ms" % (
            wall, time.process_time() - cpu, c0))
        return 0
    base = os.path.join(args.out, "prof_tour")
    pr.dump_stats(base + ".prof")
    buf = io.StringIO()
    buf.write("%s\ntour profiled wall %.2f s, cast %d bytes\n"
              % (pk.env_line(c0), wall, os.path.getsize(cast)))
    st = pstats.Stats(pr, stream=buf)
    st.sort_stats("cumulative").print_stats(25)
    st.sort_stats("tottime").print_stats(25)
    with open(base + ".txt", "w", encoding="utf-8") as fh:
        fh.write(buf.getvalue())
    print("tour profiled wall %.2f s; wrote %s.prof, .txt and %s" % (wall, base, cast))
    return 0
