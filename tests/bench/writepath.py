"""Emulator write path and row-diff micro-benchmarks.
Run: python3 tests/bench/writepath.py

Simplified ground-state write path of a terminal emulator: printable ASCII
text plus CR LF on a 200x60 grid, lines that scroll off go to a compact
"warm" row (trimmed str + one style run). Four storage / algorithm
variants, plus the cost of two ways to find the rows a client is missing.
Python 3.9 compatible.
"""
import random
import re
import sys
import time
from array import array

COLS, ROWS = 200, 60
random.seed(7)
ALPHA = "abcdefghijklmnopqrstuvwxyz0123456789 /._-"
LINES = ["".join(random.choice(ALPHA) for _ in range(random.randint(20, 120)))
         for _ in range(4700)]
TEXT = "\r\n".join(LINES) + "\r\n"
MB = len(TEXT) / 1e6
CHUNK = 65536
CHUNKS = [TEXT[i:i + CHUNK] for i in range(0, len(TEXT), CHUNK)]


def best(fn, reps=5):
    t = []
    out = None
    for _ in range(reps):
        a = time.perf_counter()
        out = fn()
        t.append(time.perf_counter() - a)
    return min(t), out


# -- variant 1: four lists per row, one char at a time ---------------------
def v1():
    blank = lambda: [[" "] * COLS, [None] * COLS, [None] * COLS, [0] * COLS]
    grid = [blank() for _ in range(ROWS)]
    warm = []
    cx, cy = 0, 0
    fg = bg = None
    at = 0
    for chunk in CHUNKS:
        for c in chunk:
            if c == "\r":
                cx = 0
            elif c == "\n":
                if cy == ROWS - 1:
                    r = grid.pop(0)
                    warm.append(("".join(r[0]).rstrip(), b"\0"))
                    grid.append(blank())
                else:
                    cy += 1
            else:
                if cx >= COLS:
                    cx = 0
                    if cy == ROWS - 1:
                        r = grid.pop(0)
                        warm.append(("".join(r[0]).rstrip(), b"\0"))
                        grid.append(blank())
                    else:
                        cy += 1
                r = grid[cy]
                r[0][cx] = c
                r[1][cx] = fg
                r[2][cx] = bg
                r[3][cx] = at
                cx += 1
    return len(warm)


PIECES = re.compile(r"[\x20-\x7e]+|[\x00-\x1f\x7f]")


# -- variant 2: four lists per row, printable runs as slice writes ---------
def v2():
    blank = lambda: [[" "] * COLS, [None] * COLS, [None] * COLS, [0] * COLS]
    grid = [blank() for _ in range(ROWS)]
    warm = []
    cx, cy = 0, 0
    fg = bg = None
    at = 0

    def down():
        nonlocal cy
        if cy == ROWS - 1:
            r = grid.pop(0)
            warm.append(("".join(r[0]).rstrip(), b"\0"))
            grid.append(blank())
        else:
            cy += 1

    for chunk in CHUNKS:
        for m in PIECES.finditer(chunk):
            s = m.group()
            c = s[0]
            if c == "\r":
                cx = 0
            elif c == "\n":
                down()
            else:
                while s:
                    if cx >= COLS:
                        cx = 0
                        down()
                    n = min(len(s), COLS - cx)
                    r = grid[cy]
                    e = cx + n
                    r[0][cx:e] = s[:n]
                    r[1][cx:e] = [fg] * n
                    r[2][cx:e] = [bg] * n
                    r[3][cx:e] = [at] * n
                    cx = e
                    s = s[n:]
    return len(warm)


# -- variant 3: glyph list + array('H') of interned style ids --------------
BLANK_ST = array("H", [0]) * COLS


def v3():
    blank = lambda: [[" "] * COLS, array("H", BLANK_ST), 0]   # ch, style, gen
    grid = [blank() for _ in range(ROWS)]
    warm = []
    cx, cy = 0, 0
    sid = 0
    gen = 0
    fills = {}

    def down():
        nonlocal cy
        if cy == ROWS - 1:
            r = grid.pop(0)
            warm.append(("".join(r[0]).rstrip(), b"\0"))
            grid.append(blank())
        else:
            cy += 1

    for chunk in CHUNKS:
        gen += 1
        for m in PIECES.finditer(chunk):
            s = m.group()
            c = s[0]
            if c == "\r":
                cx = 0
            elif c == "\n":
                down()
            else:
                while s:
                    if cx >= COLS:
                        cx = 0
                        down()
                    n = min(len(s), COLS - cx)
                    r = grid[cy]
                    e = cx + n
                    r[0][cx:e] = s[:n]
                    f = fills.get(n)
                    if f is None:
                        f = fills[n] = array("H", [sid]) * n
                    r[1][cx:e] = f
                    r[2] = gen
                    cx = e
                    s = s[n:]
    return len(warm)


# -- variant 4: v3 plus the bulk scroll path -------------------------------
# A chunk that is only printable ASCII and CR LF, on the main screen with a
# full-height scroll region and autowrap on, is split into lines. Lines that
# would scroll off before the chunk ends never touch the grid: they go to
# the warm tier directly. Only the last ROWS lines are written to cells.
PLAIN = re.compile(r"[\x20-\x7e\r\n]*\Z")


def v4():
    blank = lambda: [[" "] * COLS, array("H", BLANK_ST), 0]
    grid = [blank() for _ in range(ROWS)]
    warm = []
    cx, cy = 0, 0
    sid = 0
    gen = 0
    fills = {}
    one = b"\0"

    def down():
        nonlocal cy
        if cy == ROWS - 1:
            r = grid.pop(0)
            warm.append(("".join(r[0]).rstrip(), one))
            grid.append(blank())
        else:
            cy += 1

    def put(s):
        nonlocal cx
        while s:
            if cx >= COLS:
                cx = 0
                down()
            n = min(len(s), COLS - cx)
            r = grid[cy]
            e = cx + n
            r[0][cx:e] = s[:n]
            f = fills.get(n)
            if f is None:
                f = fills[n] = array("H", [sid]) * n
            r[1][cx:e] = f
            r[2] = gen
            cx = e
            s = s[n:]

    for chunk in CHUNKS:
        gen += 1
        if not PLAIN.match(chunk):
            raise AssertionError("slow path not part of this benchmark")
        lines = chunk.split("\n")
        last = len(lines) - 1
        # lines[i] for i < last end with LF; a line may hold CRs
        skip = last - ROWS            # lines before this index scroll off
        i = 0
        if skip > 0:
            # finish the row the cursor is on, then flush the grid to warm
            head = lines[0]
            if head.endswith("\r"):
                head = head[:-1]
            if "\r" in head:
                skip = 0              # rare: overwrite inside a line
            else:
                put(head)
                cx = 0
                for r in grid[:cy + 1]:
                    warm.append(("".join(r[0]).rstrip(), one))
                app = warm.append
                for k in range(1, skip):
                    s = lines[k]
                    if s.endswith("\r"):
                        s = s[:-1]
                    if "\r" in s or len(s) > COLS:
                        # wrap or overwrite: split to rows of COLS
                        s = s.rsplit("\r", 1)[-1]
                        for a in range(0, len(s), COLS):
                            app((s[a:a + COLS].rstrip(), one))
                    else:
                        app((s.rstrip(), one))
                grid = [blank() for _ in range(ROWS)]
                cy = 0
                i = skip
        for k in range(i, last + 1):
            s = lines[k]
            cr = s.endswith("\r")
            if cr:
                s = s[:-1]
            for part in s.split("\r"):
                put(part)
                if part is not s:
                    cx = 0
            if cr:
                cx = 0
            if k < last:
                down()
    return len(warm)


def report(name, fn):
    t, n = best(fn)
    print("%-52s %8.1f ms %7.1f MB/s  (warm rows %d)" % (name, t * 1e3, MB / t, n))
    return t


print("python %s, text %.2f MB, %d lines, grid %dx%d, chunk %d" % (
    sys.version.split()[0], MB, len(LINES), COLS, ROWS, CHUNK))
t1 = report("1 four lists per row, per char", v1)
t2 = report("2 four lists per row, run slices", v2)
t3 = report("3 glyph list + array('H') style ids, run slices", v3)
t4 = report("4 as 3 + bulk scroll path", v4)
for n, t in (("2", t2), ("3", t3), ("4", t4)):
    print("  variant %s vs 1: %+.1f %% time" % (n, (t - t1) / t1 * 100))

# -- finding the rows a client is missing ----------------------------------
rows4 = [[[random.choice(ALPHA) for _ in range(COLS)], [None] * COLS,
          [None] * COLS, [0] * COLS] for _ in range(ROWS)]
rows2 = [[r[0], array("H", BLANK_ST), i] for i, r in enumerate(rows4)]
have = [0] * ROWS
N = 2000


def by_hash4():
    out = 0
    for _ in range(N):
        for y in range(ROWS):
            r = rows4[y]
            h = hash((tuple(r[0]), tuple(r[1]), tuple(r[2]), tuple(r[3])))
            if h != have[y]:
                out += 1
    return out


def by_hash2():
    out = 0
    for _ in range(N):
        for y in range(ROWS):
            r = rows2[y]
            h = hash(("".join(r[0]), r[1].tobytes()))
            if h != have[y]:
                out += 1
    return out


def by_gen():
    out = 0
    seen = 30
    for _ in range(N):
        for r in rows2:
            if r[2] > seen:
                out += 1
    return out


for name, fn in (("row hash, four lists per row", by_hash4),
                 ("row hash, str + style bytes", by_hash2),
                 ("row generation compare", by_gen)):
    t, _ = best(fn, 3)
    print("%-52s %8.2f us per 60-row pane scan" % (name, t / N * 1e6))

# -- memory of per-client state and of hot rows ----------------------------
import tracemalloc


def mem(fn):
    tracemalloc.start()
    keep = fn()
    cur, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del keep
    return cur


big = 1 << 62
print("per-client row hashes, list of ints, 60 rows   %7d bytes" % mem(
    lambda: [big + i for i in range(ROWS)]))
print("per-client row hashes, array('Q'), 60 rows     %7d bytes" % mem(
    lambda: array("Q", [big + i for i in range(ROWS)])))
print("per-client generation, one int                 %7d bytes" % mem(
    lambda: big))
print("hot grid 200x60, four lists per row            %7d bytes" % mem(
    lambda: [[[" "] * COLS, [None] * COLS, [None] * COLS, [0] * COLS] for _ in range(ROWS)]))
print("hot grid 200x60, glyph list + array('H')       %7d bytes" % mem(
    lambda: [[[" "] * COLS, array("H", BLANK_ST), 0] for _ in range(ROWS)]))
