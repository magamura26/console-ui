"""
bench_render.py — micro-benchmark for console_ui.screen.Screen.render().

Standalone tool (not a unittest):  python tests/bench/bench_render.py [reps]

Builds a 140x70 Screen and, for each scenario below, measures how long the
buffer mutation ("draw") and the ANSI diff ("render") take and how many
UTF-8 bytes the renderer would push down the wire. Each scenario starts from
the same primed base frame so the numbers are comparable run to run; each is
repeated ``reps`` times (default 5) and the median is reported.

Scenarios
  a  full keyframe          fresh Screen, base frame painted, _prev is None
  b  no-change frame        render again with nothing touched
  c  one changed cell       a single put() then render
  d  one cell per row       70 changed cells (one per row) then render
  e  clear + full retext    what App.repaint does every frame: clear(),
                            repaint identical content, render
  f  DataTable 60 rows      draw a DataTable with 60 visible rows, render

Same Windows strategy as the test suite: stub termios/tty before importing
console_ui so the module tree imports on a box without a POSIX tty layer.
"""
import os
import sys
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen, BOLD  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets import DataTable  # noqa: E402

COLS, ROWS = 140, 70
PAL = THEMES["syard"]


class _FakeApp:
    """The only App attribute Table.draw reads."""
    zebra = True


def paint_base(scr):
    """A desktop-like base frame: dotted background, a menubar, a status bar.
    Mirrors what App._draw_desktop/_draw_menubar/_draw_status put down so the
    diff baseline resembles a real idle frame."""
    scr.clear("text", "desktopBg")
    for y in range(scr.rows):
        for x in range(scr.cols):
            if (x + y) % 2 == 0:
                scr.put(x, y, "·", "desktopFg", "desktopBg")
    scr.fill(0, 0, scr.cols, 1, " ", "text", "winBg2")
    scr.text(2, 0, "File   Edit   View   Help", "text", "winBg2")
    scr.fill(0, scr.rows - 1, scr.cols, 1, " ", "label", "winBg2")
    scr.text(1, scr.rows - 1, "TABLE", "accent", "winBg2", BOLD)
    scr.text(8, scr.rows - 1, "↑↓ rows · S: sort · click header", "textDim", "winBg2")


def primed_screen():
    """Base frame painted and rendered once, so _prev holds it."""
    scr = Screen(COLS, ROWS)
    paint_base(scr)
    scr.render(PAL)
    return scr


def make_table():
    ncols, cw = 8, 15
    cols = [{"title": "Column %d" % i, "w": cw, "align": "right" if i % 3 == 0 else None}
            for i in range(ncols)]
    rows = [[("row%03d-c%d" % (r, c)) if c % 2 else r * 100 + c
             for c in range(ncols)] for r in range(200)]
    # h=64 -> 60 visible data rows (Table._vis() == h - 4).
    return DataTable(2, 2, cols, rows, w=COLS - 4, h=64)


# ---- scenarios -------------------------------------------------------------
# Each returns (draw_fn, render_target): draw_fn mutates the screen and is
# timed as "draw"; render_target is the Screen whose render() is timed.

def sc_full_keyframe():
    scr = Screen(COLS, ROWS)
    return lambda: paint_base(scr), scr


def sc_no_change():
    scr = primed_screen()
    return lambda: None, scr


def sc_one_cell():
    scr = primed_screen()
    return lambda: scr.put(70, 35, "X", "accent", "winBg"), scr


def sc_one_cell_per_row():
    scr = primed_screen()

    def draw():
        for y in range(scr.rows):
            scr.put((y * 7) % scr.cols, y, "X", "accent", "winBg")
    return draw, scr


def sc_clear_retext():
    scr = primed_screen()
    return lambda: paint_base(scr), scr


def sc_datatable():
    scr = primed_screen()
    dt = make_table()
    app = _FakeApp()
    return lambda: dt.draw(scr, PAL, app, True), scr


SCENARIOS = [
    ("a  full keyframe", sc_full_keyframe),
    ("b  no-change frame", sc_no_change),
    ("c  one changed cell", sc_one_cell),
    ("d  one cell per row (70)", sc_one_cell_per_row),
    ("e  clear + full retext", sc_clear_retext),
    ("f  DataTable 60 rows", sc_datatable),
]


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def run_scenario(factory, reps):
    draws, renders, nbytes = [], [], None
    for _ in range(reps):
        draw, scr = factory()
        t0 = time.perf_counter()
        draw()
        t1 = time.perf_counter()
        out = scr.render(PAL)
        t2 = time.perf_counter()
        draws.append((t1 - t0) * 1000.0)
        renders.append((t2 - t1) * 1000.0)
        nbytes = len(out.encode("utf-8"))
    return _median(draws), _median(renders), nbytes


def main(argv):
    reps = int(argv[1]) if len(argv) > 1 else 5
    print("console_ui render benchmark - Screen %dx%d, palette 'syard', "
          "median of %d reps, Python %s" % (COLS, ROWS, reps, sys.version.split()[0]))
    print()
    hdr = "%-28s %10s %10s %10s" % ("scenario", "draw ms", "render ms", "bytes")
    print(hdr)
    print("-" * len(hdr))
    for name, factory in SCENARIOS:
        d, r, b = run_scenario(factory, reps)
        print("%-28s %10.3f %10.3f %10d" % (name, d, r, b))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
