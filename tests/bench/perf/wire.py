"""Detailed wire table: bytes of a list highlight move and of one typed
character (real loop path) at 80x24, 100x30 and 200x60, with a sample of
the stream; optionally the byte statistics of an asciicast (the tour).

    python -m tests.bench.perf wire [--cast PATH]

The typed character uses the ``form`` scene, whose text field is on screen
at 80x24 (the fixture's fields start at row 24)."""
import argparse
import json

from . import kit as pk
from . import measures as M


def _row(label, size, xs):
    b = sorted(x["bytes"] for x in xs)
    print("%-28s %-7s %8d %8d %r" % (label, size, b[len(b) // 2], xs[0]["writes"],
                                     xs[0]["ansi"][:160]))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf wire")
    ap.add_argument("--cast", default=None, metavar="PATH",
                    help="asciicast to summarise (e.g. from prof-tour or demo --record)")
    args = ap.parse_args(argv)
    from console_ui.widgets import ListBox, TextInput
    print(pk.env_line())
    print("%-28s %-7s %8s %8s %s" % ("action", "size", "bytes", "writes",
                                     "sample (repr, 160 chars)"))
    for cols, rows in pk.SIZES:
        size = "%dx%d" % (cols, rows)
        app = pk.build("fixture", cols, rows)
        app.invalidate()
        pk.step(app)
        lb = next(w for w in app.widgets if isinstance(w, ListBox))
        app._focus_widget(lb)
        pk.step(app)
        _row("fixture ListBox DOWN/UP", size, [pk.step(app, [k]) for k in ("DOWN", "UP") * 10])
        app = pk.build("form", cols, rows)
        app.caret_blink = 0.0
        app.invalidate()
        pk.step(app)
        ti = next(w for w in app.widgets if isinstance(w, TextInput))
        app._focus_widget(ti)
        pk.step(app)
        pk.step(app, ["END"])
        _row("form TextInput type 1 char", size, [pk.step(app, [c]) for c in "abcdefghij"])
        _row("form TextInput BACKSPACE", size, [pk.step(app, ["BACKSPACE"]) for _ in range(5)])
        app = pk.build("inputs", cols, rows)
        app.invalidate()
        pk.step(app)
        if pk.focus_on(app, TextInput):
            _row("demo inputs: type 1 char", size, [pk.step(app, [c]) for c in "abcdefghij"])
        xs = M.logs_scroll(cols, rows, 10)
        _row("logs Down (scrolling)", size, xs)
    if args.cast:
        with open(args.cast, encoding="utf-8") as fh:
            head = json.loads(fh.readline())
            ev = [json.loads(line) for line in fh]
        nbytes = sum(len(e[2].encode("utf-8")) for e in ev)
        dur = ev[-1][0] if ev else 0
        sizes = sorted(len(e[2].encode("utf-8")) for e in ev)
        print("cast %dx%d: %d events, %.1f s, %d bytes, %.0f B/s avg, event bytes med %d "
              "p95 %d max %d" % (head["width"], head["height"], len(ev), dur, nbytes,
                                 nbytes / dur if dur else 0, sizes[len(sizes) // 2],
                                 sizes[int(0.95 * (len(sizes) - 1))], sizes[-1]))
        buckets = {}
        for t, _o, s in ev:
            buckets[int(t)] = buckets.get(int(t), 0) + len(s.encode("utf-8"))
        per = sorted(buckets.values())
        print("cast per-second bytes: median %d p95 %d max %d" % (
            per[len(per) // 2], per[int(0.95 * (len(per) - 1))], per[-1]))
    return 0
