"""
bench_files.py: draw cost of a FileList against the number of rows.

Standalone tool (not a unittest):  python tests/bench/bench_files.py [reps]

A 200x60 panel in full view, cursor in the middle of the listing, drawn
``reps`` times per round (best of 7 rounds), over a fake source of 1 000,
100 000 and 1 000 000 virtual rows (``tests/files_fakes.py``). Prints the
microseconds per draw, the difference to the 1 000-row panel in percent and
the number of ``row(i)`` calls one draw makes (the rows it shows). The same
for ``FilePanels``: two 100-column panels and the info line over 200x60.
"""
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

from console_ui import core_backend  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.widgets_files import FileList, FilePanels  # noqa: E402
from files_fakes import BigSource  # noqa: E402


def measure(n, reps, rounds=7):
    src = BigSource(n)
    app = App(cols=200, rows=62)
    app.intro = None
    lst = FileList(0, 0, 200, 60, source=src)
    app.add(lst)
    app._focus_widget(lst)
    scr = app.screen
    lst.move(n // 2)
    lst.draw(scr, 0.0, app, True)
    best = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(reps):
            lst.draw(scr, 0.0, app, True)
        dt = (time.perf_counter() - t0) / reps
        best = dt if best is None else min(best, dt)
    del src.reads[:]
    lst.draw(scr, 0.0, app, True)
    return best * 1e6, len(src.reads)


def measure_panels(n, reps, rounds=7):
    a, b = BigSource(n), BigSource(n)
    app = App(cols=200, rows=62)
    app.intro = None
    panels = FilePanels(0, 0, 200, 60, left=a, right=b)
    app.add(panels)
    app._focus_widget(panels)
    scr = app.screen
    panels.left.move(n // 2)
    panels.right.move(n // 3)
    panels.draw(scr, 0.0, app, True)
    best = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(reps):
            panels.draw(scr, 0.0, app, True)
        dt = (time.perf_counter() - t0) / reps
        best = dt if best is None else min(best, dt)
    del a.reads[:], b.reads[:]
    panels.draw(scr, 0.0, app, True)
    return best * 1e6, len(a.reads) + len(b.reads)


def main():
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    print("FileList draw, 200x60, full view, core: %s, Python %s"
          % (core_backend(), sys.version.split()[0]))
    base = None
    for n in (1000, 100000, 1000000):
        us, reads = measure(n, reps)
        base = us if base is None else base
        print("%9d rows  %8.0f us per draw  %+6.1f %%  %d row() calls per draw"
              % (n, us, (us - base) / base * 100.0, reads))
    print("FilePanels draw, 200x60, two panels")
    base = None
    for n in (1000, 100000, 1000000):
        us, reads = measure_panels(n, reps)
        base = us if base is None else base
        print("%9d rows  %8.0f us per draw  %+6.1f %%  %d row() calls per draw"
              % (n, us, (us - base) / base * 100.0, reads))


if __name__ == "__main__":
    main()
