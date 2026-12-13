"""The benchmark table: collect every row, print it next to the plan's
baseline, write it as JSON, compare it with an earlier JSON.

    python -m tests.bench.perf [--quick] [--json [PATH]] [--compare PATH]

``--json`` without a path writes ``bench-results/perf/<date>-<commit>.json``
(``-quick`` before ``.json`` for a quick run). ``--compare`` exits 1 when a
row got worse than its kind's tolerance allows (see ``TOLERANCE``)."""
import argparse
import datetime
import json
import os
import subprocess
import sys

from . import hiqos
from . import kit as pk
from . import measures as M

RESULTS = os.path.join(pk.REPO, "bench-results", "perf")

# Rows of the original baseline table, then rows added later.
# plan: the baseline's "Now" column (None when it has no figure).
ROWS = [
    dict(id="idle_writes", label="Idle app, writes per second", unit="/s", kind="rate",
         plan=5, target="0"),
    dict(id="idle_write_bytes", label="  bytes per idle write", unit="B", kind="bytes",
         plan=3, target="-"),
    dict(id="idle_cpu_fixture", label="Idle CPU, fixture app", unit="%", kind="cpu",
         plan=0.3, target="under 0.1 %"),
    dict(id="idle_cpu_home", label="Idle CPU, demo home (live)", unit="%", kind="cpu",
         plan=25.9, target="under 10 %"),
    dict(id="ring_inputs", label="focused() ring builds per frame, inputs page", unit="",
         kind="count", plan=35, target="1"),
    dict(id="tab_inputs_200", label="Frame for one Tab, inputs page 200x60", unit="ms",
         kind="time", plan=2.45, target="under 1.3 ms"),
    dict(id="tab_fixture_200", label="Frame for one Tab, fixture 200x60", unit="ms",
         kind="time", plan=1.22, target="under 0.7 ms"),
    dict(id="anim_scene_200", label="Animation frame, scene 200x60", unit="ms", kind="time",
         plan=10.5, target="under 5 ms"),
    # Definition 2 (see DEFS): steady state, frames that wrote. The plan's
    # 18.6 ms is a figure of definition 1, which lives on in the next row.
    dict(id="anim_glass_200", label="Animation frame, glass 200x60 (steady)", unit="ms",
         kind="time", plan=None, target="under 9 ms"),
    dict(id="anim_glass_first40", label="  first 40 passes (this row before 2026-12-07)",
         unit="ms", kind="time", plan=18.6, target="-", was="anim_glass_200"),
    dict(id="cell1_bytes", label="One changed cell", unit="B", kind="bytes", plan=49,
         target="under 20 B"),
    dict(id="cell70_bytes", label="One changed cell on each of 70 rows", unit="B",
         kind="bytes", plan=2945, target="under 1 800 B"),
    dict(id="list_move_bytes", label="List highlight moves one row (max of 3 sizes)",
         unit="B", kind="bytes", plan=177, target="under 110 B"),
    dict(id="datagrid_down_bytes", label="Datagrid Down, 200x60", unit="B", kind="bytes",
         plan=10939, target="under 3 000 B"),
    dict(id="settle_dirty", label="_settle_dirty, 200x60, one cell per row", unit="ms",
         kind="time", plan=1.27, target="under 0.3 ms"),
    dict(id="post_paint", label="post() to paint, Windows wake path (median)", unit="ms",
         kind="latency", plan=None, target="under 5 ms"),
    dict(id="post_paint_max", label="  post() to paint, worst", unit="ms", kind="latency",
         plan=200, target="under 5 ms"),
    dict(id="import", label="import console_ui", unit="ms", kind="proc", plan=153,
         target="under 75 ms"),
    dict(id="first_frame", label="First frame, demo home 100x30", unit="ms", kind="proc",
         plan=247, target="under 150 ms"),
    dict(id="key_home", label="Key to bytes, demo home (median)", unit="ms", kind="latency",
         plan=9.5, target="under 4 ms"),
    dict(id="slow_link", label="Key during scene animation 200x60, 1 Mbit/s link *",
         unit="ms", kind="latency", plan=None, target="next frame"),
    # rows the first measurement did not have (gaps), used by later phases
    dict(id="datagrid_down_200", label="Datagrid Down 200x60, frame", unit="ms", kind="time",
         plan=5.5, target="under 3 ms", extra=True),
    dict(id="logs_down_200", label="Logs Down, list focused and scrolling, 200x60", unit="ms",
         kind="time", plan=None, target="-", extra=True),
    dict(id="logs_down_bytes", label="  bytes", unit="B", kind="bytes", plan=None, target="-",
         extra=True),
    dict(id="type_80", label="Type one character, TextInput on screen at 80x24", unit="B",
         kind="bytes", plan=None, target="-", extra=True),
    dict(id="idle_bytes_home", label="Idle bytes per second, demo home (live)", unit="B/s",
         kind="stream", plan=121000, target="under 40 KB/s", extra=True),
    dict(id="idle_cpu_fixture_auto", label="Idle CPU, fixture app, idle_repaint=\"auto\"",
         unit="%", kind="cpu", plan=None, target="under 0.1 %", extra=True),
]
ROW = {r["id"]: r for r in ROWS}

# Rows whose definition changed, with the number of the definition in force.
# A result file says which definitions it holds (``defs``; a row it does not
# name has definition 1), and ``compare`` never sets two definitions side by
# side. A row with ``was`` holds what an earlier definition of the row it
# names measured: against a file from before, it is compared with that row.
#
# anim_glass_200
#   1  the 40 passes after a first paint and 5 warm-up passes, every pass
#      counted. On the glass page that is the first loop of the picture's
#      animation (each of its 23 frames is scaled once then) and about half
#      of the passes change nothing, because the picture's next frame is not
#      due; the median mixed frames of 25 ms with passes of 3 ms.
#   2  ``measures.steady_series``: 200 warm-up passes, then the first 40
#      passes that wrote bytes.
DEFS = {"anim_glass_200": 2}

# kind: (relative tolerance, absolute tolerance in the row's unit,
#        normalise by the calibration figure)
# Scripted frame times and child-process times are CPU-bound: they are
# scaled by the calibration ratio, and 20 % is twice the run-to-run spread
# of their medians (two runs on one commit agree within 10 %). Real-time
# latencies include thread wake-ups and timer granularity; idle CPU of the
# fixture is a fraction of a percent; the bytes an animated page streams in
# real time depend on how many frames fall into the window (two runs on one
# commit differed by 25 %). Bytes and counts of scripted passes are exact:
# any increase is a regression.
TOLERANCE = {
    "time": (0.20, 0.05, True),
    "proc": (0.20, 10.0, True),
    "latency": (0.35, 2.0, False),
    "cpu": (0.50, 1.0, False),
    "rate": (0.25, 0.5, False),
    "stream": (0.50, 0.0, False),
    "bytes": (0.0, 0.0, False),
    "count": (0.0, 0.0, False),
}


def git(*args):
    try:
        return subprocess.run(["git"] + list(args), cwd=pk.REPO, capture_output=True,
                              text=True).stdout.strip()
    except OSError:
        return ""


def _med(xs):
    return pk.med(xs)


def collect(quick=False, log=None):
    """Measure every row. Returns {row id: {"value": ..., "detail": ...}}."""
    # Scripted passes are cheap and their median depends on which widgets a
    # Tab series visits, so quick and full runs use the same count; --quick
    # shortens only the real-time windows and the child-process series.
    n = 40
    res = {}

    def put(rid, value, detail="", **extra):
        res[rid] = dict(value=value, detail=detail, **extra)
        if log:
            log("  %-22s %s" % (rid, _fmt(rid, value)))

    def frames(rid, xs):
        put(rid, _med([x["total"] for x in xs]),
            "compose %.3f render %.3f ms, %d B, %d writes, n=%d" % (
                _med([x["compose"] for x in xs]), _med([x["render"] for x in xs]),
                _med([x["bytes"] for x in xs]), _med([x["writes"] for x in xs]), len(xs)))

    # -- scripted frames (no real time). One discarded series first: the
    # first passes after start-up run on cold caches and a clock that is
    # still ramping up.
    M.frame_series("fixture", 200, 60, ["TAB"], 0.0, n)
    frames("tab_fixture_200", M.frame_series("fixture", 200, 60, ["TAB"], 0.0, n)[0])
    frames("tab_inputs_200", M.frame_series("inputs", 200, 60, ["TAB"], 0.0, n)[0])
    # The scene page changes every cell in every pass and keeps no cache
    # that fills over time: its first 40 passes are its steady state.
    frames("anim_scene_200", M.frame_series("scene", 200, 60, (), 1 / 30, n)[0])
    xs, ran, _app = M.steady_series("glass", 200, 60, 1 / 30, n)
    frames("anim_glass_200", xs)
    res["anim_glass_200"]["detail"] += (
        "; the %d passes that wrote of %d run after %d warm-up passes" % (
            len(xs), ran, M.STEADY_WARM))
    frames("anim_glass_first40", M.frame_series("glass", 200, 60, (), 1 / 30, n)[0])
    xs = M.frame_series("datagrid", 200, 60, ["DOWN"], 0.0, n)[0]
    frames("datagrid_down_200", xs)
    put("datagrid_down_bytes", _med([x["bytes"] for x in xs]))
    xs = M.logs_scroll(200, 60, n)
    frames("logs_down_200", xs)
    put("logs_down_bytes", _med([x["bytes"] for x in xs]))
    put("ring_inputs", M.ring_builds("inputs", 200, 60), "App._focus_ring calls in one Tab pass")
    put("cell1_bytes", M.one_cell_bytes(200, 60), "Screen 200x60, cell (100, 30)")
    put("cell70_bytes", M.cell_per_row_bytes(200, 70), "Screen 200x70, column 100")
    lm = M.list_move_bytes()
    put("list_move_bytes", max(lm.values()),
        "fixture ListBox Down/Up, median per size: %s" % ", ".join(
            "%s %d" % kv for kv in sorted(lm.items())), lo=min(lm.values()), sizes=lm)
    put("type_80", M.type_bytes(80, 24), "form scene, TextInput at (4, 4), median of 10 keys")
    put("settle_dirty", M.settle_dirty_ms(), "median of 7 timeit repeats")
    # -- the real loop (real time)
    secs = 2.0 if quick else 5.0
    w = M.idle_fixture(secs)
    put("idle_writes", w["writes_per_s"], "%.1f s window, 100x30" % secs)
    put("idle_write_bytes", w["bytes_per_write"])
    put("idle_cpu_fixture", w["busy_pct"],
        "loop thread busy share; process_time says %.2f %%" % w["cpu_pct"])
    w = M.idle_fixture(secs, "auto")
    put("idle_cpu_fixture_auto", w["busy_pct"],
        "loop thread busy share; process_time says %.2f %%" % w["cpu_pct"])
    h = M.home_idle_and_keys(secs, 12 if quick else 30)
    put("idle_cpu_home", h["busy_pct"],
        "loop thread busy share; process_time says %.1f %%" % h["cpu_pct"])
    put("idle_bytes_home", h["bytes_per_s"], "%.1f writes/s" % h["writes_per_s"])
    put("key_home", _med(h["key_ms"]), "TAB, 100x30, p95 %.1f ms, n=%d" % (
        pk.p95(h["key_ms"]), len(h["key_ms"])))
    lats = M.post_latency(8 if quick else 16)
    put("post_paint", _med(lats), "%s, n=%d" % (
        "keyboard_win wake event + wait_input on a stand-in console handle"
        if sys.platform == "win32"
        else "POSIX self-pipe wake", len(lats)))
    put("post_paint_max", max(lats) if lats else float("nan"))
    s = M.slow_link(2 if quick else 3)
    put("slow_link", _med(s["key_ms"]),
        "computed from a rate-limited transport (125 000 B/s, 64 KiB send buffer): "
        "frame %d B = %.0f ms on the link; keys %s ms" % (
            s["frame_bytes"], s["frame_ms"], ", ".join("%.0f" % v for v in s["key_ms"])),
        frame_bytes=s["frame_bytes"], frame_ms=s["frame_ms"])
    # -- child interpreters
    imp = M.import_ms(5 if quick else 11)
    put("import", _med(imp), "fresh interpreter, p95 %.1f ms, n=%d" % (pk.p95(imp), len(imp)))
    ff, walls = M.first_frame_ms(4 if quick else 9)
    put("first_frame", _med(ff),
        "import demo + build + run() to the first byte; process wall incl. "
        "interpreter start %.0f ms; n=%d" % (_med(walls), len(ff)))
    return res


def _fmt(rid, v):
    if v is None:
        return "-"
    unit = ROW[rid]["unit"] if rid in ROW else ""
    if isinstance(v, float) and v != v:
        return "n/a"
    if unit in ("B", "", "B/s"):
        return "%d%s" % (round(v), (" " + unit) if unit else "")
    if unit == "%":
        return "%.2f %%" % v
    if unit == "/s":
        return "%.2f /s" % v
    return "%.2f %s" % (v, unit)


def print_table(doc, out=print):
    rows = doc["rows"]
    out("consoleUI render benchmark  commit %s%s  %s  %s run" % (
        doc["commit"], " (+ local changes)" if doc.get("dirty") else "", doc["time"],
        "quick" if doc["quick"] else "full"))
    out("Python %s on %s; throttling opt-out=%s" % (doc["python"], doc["platform"],
                                                     doc["throttling_opt_out"]))
    out("calibration %.2f ms at start, %.2f ms at end (fixed loop, lower = faster machine)"
        % (doc["calib_ms"]["start"], doc["calib_ms"]["end"]))
    out("")
    head = "%-50s %13s %12s %7s  %s" % ("Measure", "This run", "Plan 'Now'", "Diff", "Target")
    out(head)
    out("-" * len(head))
    extra_started = False
    for r in ROWS:
        got = rows.get(r["id"])
        if got is None:
            continue
        if r.get("extra") and not extra_started:
            extra_started = True
            out("")
            out("Added rows (gaps of the first measurement, later phases)")
        v = got["value"]
        shown = _fmt(r["id"], v)
        if "lo" in got:
            shown = "%d to %d B" % (got["lo"], v)
        plan = r["plan"]
        if r["id"] == "list_move_bytes":
            plan_s = "157 to 177 B"
        elif r["id"] == "slow_link":
            plan_s = "queued"
        else:
            plan_s = _fmt(r["id"], plan) if plan is not None else "-"
        diff = ""
        if plan and isinstance(v, (int, float)) and v == v:
            diff = "%+.0f%%" % (100.0 * (v - plan) / plan)
        out("%-50s %13s %12s %7s  %s" % (r["label"], shown, plan_s, diff, r["target"]))
    out("")
    out("* computed from a rate-limited transport (no real SSH link): see slow_link below.")
    out("")
    out("Details")
    for r in ROWS:
        got = rows.get(r["id"])
        if got and got.get("detail"):
            out("  %-20s %s" % (r["id"], got["detail"]))


def compare(doc, old, out=print):
    """Rows that got worse than TOLERANCE allows. Returns the list of
    regressed row ids (empty: none)."""
    ca, cb = old["calib_ms"]["best"], doc["calib_ms"]["best"]
    out("")
    out("Compared with commit %s (%s), calibration %.2f ms then, %.2f ms now"
        % (old.get("commit"), old.get("time"), ca, cb))
    out("%-22s %12s %12s %12s %8s %10s  %s" % ("row", "old", "new", "new scaled", "change",
                                              "allowed", "verdict"))
    bad = []
    old_defs, new_defs = old.get("defs") or {}, doc.get("defs") or {}
    for r in ROWS:
        rid = r["id"]
        src = rid
        if rid not in old["rows"] and r.get("was"):
            # the old file holds this measurement under the row it was then
            src = r["was"]
            if old_defs.get(src, 1) != 1:
                continue
        elif old_defs.get(rid, 1) != new_defs.get(rid, 1):
            out("%-22s definition %d then, %d now: not compared" % (
                rid, old_defs.get(rid, 1), new_defs.get(rid, 1)))
            continue
        a = old["rows"].get(src, {}).get("value")
        b = doc["rows"].get(rid, {}).get("value")
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or a != a or b != b:
            continue
        rel, ab, norm = TOLERANCE[r["kind"]]
        scaled = b * (ca / cb) if norm and cb else b
        limit = a * (1.0 + rel) + ab
        change = (100.0 * (scaled - a) / a) if a else 0.0
        if scaled > limit + 1e-9:
            verdict = "REGRESSION"
            bad.append(rid)
        elif scaled < a * (1.0 - rel) - ab - 1e-9:
            verdict = "better"
        else:
            verdict = "ok"
        out("%-22s %12.3f %12.3f %12.3f %+7.1f%% %10.3f  %s" % (
            rid, a, b, scaled, change, limit, verdict))
    out("")
    out("%d regression(s)%s" % (len(bad), (": " + ", ".join(bad)) if bad else ""))
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf",
                                 description="consoleUI render and input benchmark.")
    ap.add_argument("--quick", action="store_true",
                    help="fewer samples and shorter real-time windows (about 25 s)")
    ap.add_argument("--json", nargs="?", const="auto", default=None, metavar="PATH",
                    help="write the results as JSON (no PATH: bench-results/perf/"
                         "<date>-<commit>.json)")
    ap.add_argument("--compare", default=None, metavar="PATH",
                    help="compare with an earlier JSON; exit 1 on a regression")
    ap.add_argument("--progress", action="store_true", help="print each row as it is measured")
    args = ap.parse_args(argv)
    old = None
    if args.compare:
        with open(args.compare, encoding="utf-8") as f:
            old = json.load(f)
    import platform
    c0 = pk.calib()
    now = datetime.datetime.now()
    rows = collect(args.quick, log=print if args.progress else None)
    c1 = pk.calib()
    doc = dict(schema=1, commit=git("rev-parse", "--short", "HEAD") or "unknown",
               # local edits to what is measured (tests and docs do not count)
               dirty=bool(git("status", "--porcelain", "--untracked-files=no", "--",
                              "console_ui", "demo")),
               time=now.strftime("%Y-%m-%d %H:%M"), date=now.strftime("%Y-%m-%d"),
               quick=args.quick, python=platform.python_version(),
               platform=platform.platform(), throttling_opt_out=hiqos.OK,
               calib_ms=dict(start=round(c0, 3), end=round(c1, 3), best=round(min(c0, c1), 3)),
               defs=dict(DEFS), rows=rows)
    print_table(doc)
    if args.json:
        path = args.json
        if path == "auto":
            path = os.path.join(RESULTS, "%s-%s%s.json" % (
                doc["date"], doc["commit"], "-quick" if args.quick else ""))
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
            f.write("\n")
        print("")
        print("wrote %s" % path)
    if old is not None and compare(doc, old):
        return 1
    return 0
