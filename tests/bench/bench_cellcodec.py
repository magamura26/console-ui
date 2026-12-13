"""
bench_cellcodec.py: bytes per frame and ns per cell of console_ui.cellcodec.

Standalone tool (not a unittest):  python tests/bench/bench_cellcodec.py [reps]

Scenarios on a 200x60 pane (the conmux plan's U4.2 list):
  a  full frame (keyframe) of shell-like text with a few styles
  b  the same text with a distinct truecolour style per cell (12 000 style
     definitions ride in the frame)
  c  a diff of one changed row (the whole row, 200 cells)
  d  a 3-line scroll: top advances by 3 and the 3 new rows are sent

For each: frame bytes, encode and decode time (best of ``reps`` runs of a
batch), ns per cell (time / cells carried by the frame). Decoding (c) and
(d) runs on a mirror that holds the keyframe; (d) applies frames whose top
grows, so every one shifts the mirror.
"""
import os
import random
import sys
import time
from array import array

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

from console_ui import cellcodec as cc  # noqa: E402

COLS, ROWS = 200, 60
WORDS = ("drwxr-xr-x", "-rw-r--r--", "user", "staff", "4096", "Dec", "11", "12:00",
         "src", "README.md", "build.log", "make", "[100%]", "Linking", "CXX",
         "error:", "warning:", "ok", "|", "->", "$", "git", "status")


def shell_rows(rng):
    """60 rows of shell-like lines (20 to 120 columns of text, the rest blank),
    styles: 0 plain, 1 bold blue (names), 2 green (prompt), 3 red (errors)."""
    rows = []
    for _ in range(ROWS):
        width = rng.randint(20, 120)
        text, ids = [], []
        while len(text) < width:
            w = rng.choice(WORDS)
            sid = 2 if w == "$" else 3 if w == "error:" else 1 if "." in w else 0
            for ch in w + " ":
                text.append(ch)
                ids.append(sid)
        text, ids = text[:width], ids[:width]
        text += [" "] * (COLS - width)
        ids += [0] * (COLS - width)
        rows.append([text, array("I", ids), 1])
    return rows


STYLES4 = [(cc.color_index(4), 0, cc.BOLD, 0, 0), (cc.color_index(2), 0, 0, 0, 0),
           (cc.color_index(1), 0, cc.BOLD, 0, 0)]


def best(fn, reps, batch):
    t = []
    for _ in range(reps):
        t0 = time.perf_counter()
        for _ in range(batch):
            fn()
        t.append((time.perf_counter() - t0) / batch)
    return min(t)


def report(name, data, enc, dec, cells):
    print("%-34s %9d B  %8.1f B/cell  enc %8.3f ms %7.1f ns/cell  dec %8.3f ms %7.1f ns/cell"
          % (name, len(data), len(data) / float(cells), enc * 1e3, enc * 1e9 / cells,
             dec * 1e3, dec * 1e9 / cells))


def main(reps=5):
    rng = random.Random(4)
    rows = shell_rows(rng)
    print("Python %s, %s" % (sys.version.split()[0], sys.platform))

    # a: keyframe, few styles
    items = list(enumerate(rows))

    def enc_a():
        return cc.encode_frame(items, epoch=1, gen=1, full=True, size=(COLS, ROWS),
                               cursor=(5, 59, True, 0), styles=STYLES4)
    data_a = enc_a()
    mirror = cc.Mirror()
    t_enc = best(enc_a, reps, 20)
    t_dec = best(lambda: mirror.apply(data_a), reps, 20)
    report("a full frame, 4 styles", data_a, t_enc, t_dec, COLS * ROWS)

    # b: keyframe, a distinct truecolour style per cell
    styles_b = []
    rows_b = []
    sid = 1
    for y, row in enumerate(rows):
        ids = array("I", range(sid, sid + COLS))
        sid += COLS
        rows_b.append([row[0], ids, 1])
        for x in range(COLS):
            styles_b.append((cc.color_rgb(x, y * 4, (x * y) & 255), 0, 0, 0, 0))
    items_b = list(enumerate(rows_b))

    def enc_b():
        return cc.encode_frame(items_b, epoch=1, gen=1, full=True, size=(COLS, ROWS),
                               styles=styles_b)
    data_b = enc_b()
    mirror_b = cc.Mirror()
    t_enc = best(enc_b, reps, 3)
    t_dec = best(lambda: mirror_b.apply(data_b), reps, 3)
    report("b full frame, style per cell", data_b, t_enc, t_dec, COLS * ROWS)

    # c: one row changed
    mirror.apply(data_a)
    row = rows[30]
    one = [(30, row)]

    def enc_c():
        return cc.encode_frame(one, epoch=1, gen=2, top=0, ack=17, cursor=(41, 30, True, 0))
    data_c = enc_c()
    t_enc = best(enc_c, reps, 2000)
    t_dec = best(lambda: mirror.apply(data_c), reps, 2000)
    report("c 1-row diff (200 cells)", data_c, t_enc, t_dec, COLS)

    # d: 3-line scroll
    new3 = [(57, rows[1]), (58, rows[2]), (59, rows[3])]

    def enc_d(top=3, gen=3):
        return cc.encode_frame(new3, epoch=1, gen=gen, top=top, cursor=(0, 59, True, 0))
    data_d = enc_d()
    t_enc = best(enc_d, reps, 2000)
    n = 2000
    frames = [enc_d(3 * (i + 1), 3 + i) for i in range(n)]
    times = []
    for _ in range(reps):
        mirror.apply(data_a)            # back to top 0, then n growing tops
        t0 = time.perf_counter()
        for f in frames:
            mirror.apply(f)
        times.append((time.perf_counter() - t0) / n)
    report("d 3-line scroll (top+3, 3 rows)", data_d, t_enc, min(times), 3 * COLS)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 5)
