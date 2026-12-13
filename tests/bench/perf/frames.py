"""Detailed frame table: compose / render / emit time, bytes, write and
flush calls per pass, for the first full paint, a warm full repaint, an idle
pass, one key and one animation frame, for every scene and size.

    python -m tests.bench.perf frames [--n N] [--scenes a,b,...] [--json PATH]

The logs page is measured with its list focused and scrolling (Home, then
far enough down that every Down scrolls)."""
import argparse
import json
import os

from . import kit as pk
from . import measures as M

KEY = {"datagrid": "DOWN", "logs": "DOWN", "form": "a"}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf frames")
    ap.add_argument("--n", type=int, default=40, help="passes per case")
    ap.add_argument("--scenes", default=",".join(pk.SCENES))
    ap.add_argument("--json", default=None, metavar="PATH", help="also write the rows as JSON")
    args = ap.parse_args(argv)
    n = args.n
    print(pk.env_line())
    print("N=%d per case (first paint: min(5, N) cold builds)" % n)
    hdr = "%-10s %-7s %-6s %8s %8s %8s %8s %8s %8s %8s %6s %6s  %8s" % (
        "scene", "size", "case", "tot_med", "tot_p95", "cmp_med", "cmp_p95", "rnd_med",
        "rnd_p95", "bytes_md", "wr", "fl", "other_md")
    print(hdr)
    rows = []
    for scene in args.scenes.split(","):
        for cols, rows_ in pk.SIZES:
            res = {}
            cold = []
            for _ in range(min(5, n)):
                app = pk.build(scene, cols, rows_)
                app.invalidate()
                cold.append(pk.step(app))
            res["first"] = cold
            app = pk.build(scene, cols, rows_)
            app.invalidate()
            pk.step(app)
            for _ in range(3):
                pk.step(app)
            res["full"] = [pk.full_paint(app) for _ in range(n)]
            for _ in range(3):
                pk.step(app)
            res["idle"] = [pk.step(app) for _ in range(n)]
            k = KEY.get(scene, "TAB")
            if scene == "logs":
                M.logs_prepare(app)
            res["key:" + k] = [pk.step(app, [k]) for _ in range(n)]
            for _ in range(3):
                pk.step(app, dt=1 / 30)
            res["anim"] = [pk.step(app, dt=1 / 30) for _ in range(n)]
            for case, xs in res.items():
                def f(key, xs=xs):
                    return [x[key] for x in xs]
                other = [x["total"] - x["compose"] - x["render"] - x["emit"] for x in xs]
                print("%-10s %-7s %-6s %8.3f %8.3f %8.3f %8.3f %8.3f %8.3f %8d %6.1f %6.1f  %8.3f"
                      % (scene, "%dx%d" % (cols, rows_), case[:6], pk.med(f("total")),
                         pk.p95(f("total")), pk.med(f("compose")), pk.p95(f("compose")),
                         pk.med(f("render")), pk.p95(f("render")), pk.med(f("bytes")),
                         pk.med(f("writes")), pk.med(f("flushes")), pk.med(other)), flush=True)
                rows.append(dict(scene=scene, size="%dx%d" % (cols, rows_), case=case,
                                 total_med=pk.med(f("total")), total_p95=pk.p95(f("total")),
                                 compose_med=pk.med(f("compose")),
                                 render_med=pk.med(f("render")), emit_med=pk.med(f("emit")),
                                 other_med=pk.med(other), bytes_med=pk.med(f("bytes")),
                                 writes=pk.med(f("writes")), flushes=pk.med(f("flushes"))))
        print("# calibration after %s: %.2f ms" % (scene, pk.calib()), flush=True)
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, indent=0)
        print("wrote %s" % args.json)
    return 0
