"""cProfile of 300 loop passes of one job.

    python -m tests.bench.perf prof NAME [COLSxROWS] [--out DIR]

NAME is one of JOBS. Writes ``prof_<NAME>.prof`` and ``prof_<NAME>.txt``
(top 25 cumulative and top 25 tottime) into DIR (default
``bench-results/perf/prof``)."""
import argparse
import cProfile
import io
import os
import pstats
import time

from . import kit as pk
from . import measures as M

JOBS = {
    "scene_anim": ("scene", None, 1 / 30),
    "home_anim": ("home", None, 1 / 30),
    "glass_anim": ("glass", None, 1 / 30),
    "inputs_tab": ("inputs", "TAB", 0.0),
    "fixture_tab": ("fixture", "TAB", 0.0),
    "logs_down": ("logs", "DOWN", 0.0),
    "datagrid_down": ("datagrid", "DOWN", 0.0),
    "datagrid_pgdn": ("datagrid", "PGDN", 0.0),
}
DEFAULT_OUT = os.path.join(pk.REPO, "bench-results", "perf", "prof")


def _app(scene, cols, rows):
    app = pk.build(scene, cols, rows)
    app.invalidate()
    pk.step(app)
    if scene == "logs":
        M.logs_prepare(app)
    return app


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf prof")
    ap.add_argument("name", choices=sorted(JOBS))
    ap.add_argument("size", nargs="?", default="200x60")
    ap.add_argument("--out", default=DEFAULT_OUT, metavar="DIR")
    args = ap.parse_args(argv)
    scene, key, dt = JOBS[args.name]
    cols, rows = (int(v) for v in args.size.split("x"))
    os.makedirs(args.out, exist_ok=True)
    app = _app(scene, cols, rows)
    c0 = pk.calib()
    ev = [key] if key else []
    t = time.perf_counter()
    pr = cProfile.Profile()
    pr.enable()
    for _ in range(300):
        pk.step(app, ev, dt)
    pr.disable()
    wall = time.perf_counter() - t
    app2 = _app(scene, cols, rows)          # the same passes unprofiled
    t = time.perf_counter()
    for _ in range(300):
        pk.step(app2, ev, dt)
    plain = time.perf_counter() - t
    base = os.path.join(args.out, "prof_%s" % args.name)
    pr.dump_stats(base + ".prof")
    buf = io.StringIO()
    buf.write("%s\n%s at %dx%d, 300 passes, key=%s dt=%.4f\n" % (
        pk.env_line(c0), scene, cols, rows, key, dt))
    buf.write("profiled wall %.3f s; unprofiled %.3f s (%.2f ms/pass)\n"
              % (wall, plain, plain / 300 * 1e3))
    st = pstats.Stats(pr, stream=buf)
    st.sort_stats("cumulative").print_stats(25)
    st.sort_stats("tottime").print_stats(25)
    with open(base + ".txt", "w", encoding="utf-8") as fh:
        fh.write(buf.getvalue())
    print("%s: %.2f ms/pass unprofiled; wrote %s.prof and .txt" % (
        args.name, plain / 300 * 1e3, base))
    return 0
