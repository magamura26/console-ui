"""Frame-bench factories for the newer widgets, used through

    PILLARS_BENCH_EXTRA=tests.bench.pillars_bench_widgets:bench_diffview \
        python tests/bench/pillars_bench.py

(comma-separated for several: ...:bench_diffview,tests.bench.pillars_bench_widgets:bench_treetable).
Each factory returns ``(name, widget)``; ``pillars_bench`` times a 200x60
compose + full render of the widget and reports ``<name>_best_med_ms``.
Keep every function here self-contained.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))


def bench_diffview():
    """DiffView over a 10 000-line file with 200 changed lines, 200x58."""
    from console_ui.widgets_diff import DiffView
    a = ["    value_%d = compute(%d) + offset  # row %d" % (i, i * 7, i)
         for i in range(10000)]
    b = list(a)
    for k in range(200):
        i = 25 + k * 49
        b[i] = a[i].replace("compute", "recompute").replace("offset", "shift")
    w = DiffView(0, 1, 200, 58, a, b, mode="unified", context=3,
                 a_title="before.py", b_title="after.py")
    return "diffview_10k", w


def diffview_diff_ms():
    """Time of the one-off diff computation (SequenceMatcher opcodes + rows)."""
    import time
    _name, w = bench_diffview()
    t0 = time.perf_counter()
    w.rows()
    return (time.perf_counter() - t0) * 1000.0


def bench_treetable():
    from console_ui.widgets_tree import TreeTable
    roots = [("root %d" % i, i * 7, "dir", "state") for i in range(40)]
    kids = {id(r): [("%s / child %d" % (r[0], j), (i * 50 + j) * 3, "file", "ok")
                    for j in range(50)] for i, r in enumerate(roots)}
    cols = [{"title": "Name", "w": 100}, {"title": "Size", "w": 12, "align": "right"},
            {"title": "Kind", "w": 20}, {"title": "State", "w": 20}]
    t = TreeTable(0, 1, 200, 58, cols, roots, children=lambda n: kids.get(id(n), []))
    for r in roots:
        t.expand(r)
    return "treetable_2000", t


if __name__ == "__main__":
    print("diffview diff ms: %.1f" % diffview_diff_ms())
