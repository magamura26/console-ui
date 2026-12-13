"""The 100x30 test page of the Go / Python CPU comparison (plan, "Why the
Go version feels faster"): a boxed 25-row table whose highlight moves one
row per frame. The Go conui draws the same page for the comparison.

    python -m tests.bench.perf gopage [--frames N]"""
import argparse
import time

from . import kit as pk


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tests.bench.perf gopage")
    ap.add_argument("--frames", type=int, default=200)
    args = ap.parse_args(argv)
    from console_ui.screen import Screen
    from console_ui.themes import THEMES
    pal = THEMES[next(iter(THEMES))]
    s = Screen(100, 30)
    s.color_mode = "truecolor"

    def page(sel):
        s.clear("text", "desktopBg")
        s.box(2, 1, 96, 27, "border", "winBg")
        for r in range(25):
            bg = "selBg" if r == sel else "winBg"
            s.text(4, 2 + r, ("row %02d some table text here | col b | col c" % r).ljust(90),
                   "text", bg)

    print(pk.env_line())
    page(0)
    t = time.perf_counter()
    full = s.render(pal, full=True)
    tf = time.perf_counter() - t
    page(1)
    t = time.perf_counter()
    out = s.render(pal)
    t1 = time.perf_counter() - t
    n = args.frames
    t = time.perf_counter()
    for i in range(n):
        page(i % 25)
        s.render(pal)
    tc = (time.perf_counter() - t) / n
    print("full bytes %d, %.2f ms" % (len(full.encode()), tf * 1000))
    print("move bytes %d, %.2f ms" % (len(out.encode()), t1 * 1000))
    print("compose+render per frame %.3f ms" % (tc * 1000))
    return 0
