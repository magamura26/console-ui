"""
bench_editor.py: EditorView / EditBuffer costs on huge files (conmux plan U10).

Standalone tool (not a unittest):
    python tests/bench/bench_editor.py [--dir DIR] [--reps N] [--keep]

Files are made in DIR (default: the system temp dir; on WSL use /tmp, ext4)
and removed afterwards unless --keep:

  editor_1g.log    1 GiB of log lines
  editor_100k.py   100 000 lines of Python-like code (strings, comments,
                   triple-quoted blocks every few hundred lines)
  editor_64m.txt   64 MiB of lines with "foo" in each (for replace-all)

Measured, best and median of N runs (the load average is printed with every
line: other work on the machine shows up in the numbers):

  open of the 1 GiB file: ``EditorView(path=...)`` plus its first frame
      (120x40), and ``EditBuffer(LocalSource(path))`` alone
  RSS (VmRSS / RssAnon from /proc/self/status, Linux): before the open,
      after the open and first frame, after 10 000 random inserts of 8 to
      24 bytes and 1 000 deletes, after a jump to the end; the growth is
      compared with the bytes inserted
  insert at the end of the 1 GiB file: ``EditBuffer.edit`` alone and a typed
      key through ``EditorView.on_key`` (cursor kept visible), per insert
  colouring a screen of the 100 000-line file:
      the colouring of the visible lines alone with warm states (spans
      cached, and every line tokenized again: the row the conmux colourer
      measured), the first screen after a jump to line 90 000 (cold: a
      guess from 200 lines above) and the time until it is exact, and a
      whole screen build (layout + colours) after an edit
  replace-all of "foo" on 64 MiB (about 1.46 million matches), in 8 ms slices
      of 64 KiB chunks (what EditorView uses):
      total time and the longest slice
"""
import argparse
import os
import random
import statistics
import sys
import tempfile
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402
from console_ui.bytesource import LocalSource  # noqa: E402
from console_ui.editbuf import EditBuffer, ReplaceAllJob  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets_edit import EditorView  # noqa: E402

GIB = 1024 ** 3
W, H = 120, 40


def load():
    try:
        return "load %.2f %.2f %.2f" % os.getloadavg()
    except (AttributeError, OSError):
        return "load n/a"


def rss():
    """``(VmRSS, RssAnon)`` in KiB, or (None, None)."""
    try:
        out = {}
        with open("/proc/self/status") as fh:
            for ln in fh:
                k, _, v = ln.partition(":")
                if k in ("VmRSS", "RssAnon"):
                    out[k] = int(v.split()[0])
        return out.get("VmRSS"), out.get("RssAnon")
    except OSError:
        return None, None


def stats(xs, unit="ms", scale=1000.0):
    xs = sorted(xs)
    return "best %.3f %s, median %.3f %s, worst %.3f %s (n=%d)" % (
        xs[0] * scale, unit, statistics.median(xs) * scale, unit, xs[-1] * scale, unit, len(xs))


def make_log(path, n_bytes):
    rng = random.Random(1)
    words = ("GET", "POST", "/api/v1/items", "/login", "200", "404", "500", "user=alice",
             "user=bob", "ms=12", "ms=340", "cache=hit", "cache=miss", "INFO", "WARN",
             "worker-3", "worker-7", "retry", "ok")
    block = []
    for i in range(20000):
        block.append("2026-12-11T10:%02d:%02d.%03d %s\n" % (
            i // 3600 % 60, i // 60 % 60, i % 1000,
            " ".join(rng.choice(words) for _ in range(rng.randint(4, 12)))))
    chunk = "".join(block).encode()
    with open(path, "wb") as fh:
        left = n_bytes
        while left > 0:
            d = chunk[:left]
            fh.write(d)
            left -= len(d)


def make_py(path, n_lines):
    rng = random.Random(2)
    out = []
    i = 0
    while len(out) < n_lines:
        r = rng.random()
        if i % 300 == 0:
            out.append('    doc = """block %d' % i)
            out.extend("    text line %d of the block" % k for k in range(5))
            out.append('    """')
        elif r < 0.2:
            out.append("def func_%d(a, b=%d):  # comment %d" % (i, i, i))
        elif r < 0.5:
            out.append("    value_%d = compute(a, 'str %d', \"x\") + %d.5" % (i, i, i))
        elif r < 0.7:
            out.append("    if value_%d is not None and b > 0x%X:" % (i, i))
        else:
            out.append("        return [x for x in range(%d) if x %% 3]" % i)
        i += 1
    with open(path, "w") as fh:
        fh.write("\n".join(out[:n_lines]) + "\n")


def make_foo(path, n_bytes):
    line = b"some text with foo inside and more words here\n"
    with open(path, "wb") as fh:
        fh.write(line * (n_bytes // len(line)))


def frame(view):
    scr = Screen(W, H)
    view.draw(scr, 0, None, True)
    return scr


def bench_open(path, reps):
    times, btimes = [], []
    for _ in range(reps):
        t0 = time.perf_counter()
        v = EditorView(0, 0, W, H, path=path)
        frame(v)
        times.append(time.perf_counter() - t0)
        v.close()
        t0 = time.perf_counter()
        src = LocalSource(path)
        EditBuffer(src)
        btimes.append(time.perf_counter() - t0)
        src.close()
    print("open 1 GiB + first frame (EditorView): %s  [%s]" % (stats(times), load()))
    print("open 1 GiB (EditBuffer + LocalSource): %s  [%s]" % (stats(btimes), load()))


def bench_rss(path):
    r0 = rss()
    v = EditorView(0, 0, W, H, path=path)
    frame(v)
    r1 = rss()
    buf = v.buffer
    rng = random.Random(3)
    ins = 0
    for i in range(10000):
        d = b"x" * rng.randint(8, 24)
        buf.edit(rng.randint(0, buf.size), 0, d)
        ins += len(d)
    for i in range(1000):
        p = rng.randint(0, buf.size - 100)
        buf.edit(p, rng.randint(1, 50), b"")
    frame(v)
    r2 = rss()
    v.on_key("CTRL_END", None)
    frame(v)
    r3 = rss()
    print("RSS KiB (VmRSS / RssAnon): before %s / %s, open+frame %s / %s, after 10 000 "
          "inserts (%d bytes) + 1 000 deletes %s / %s, after jump to end %s / %s; "
          "pieces %d, log %d bytes  [%s]"
          % (r0[0], r0[1], r1[0], r1[1], ins, r2[0], r2[1], r3[0], r3[1],
             buf.pieces, buf.log.nbytes, load()))
    if r0[0] is not None:
        print("  open grew VmRSS by %d KiB (RssAnon %d KiB); the edits grew RssAnon by %d KiB "
              "for %d KiB inserted" % (r1[0] - r0[0], r1[1] - r0[1], r2[1] - r1[1], ins // 1024))
    v.close()


def bench_insert(path, reps):
    src = LocalSource(path)
    buf = EditBuffer(src)
    times = []
    for i in range(reps):
        t0 = time.perf_counter()
        buf.edit(buf.size, 0, b"x", new_group=(i % 50 == 0))
        times.append(time.perf_counter() - t0)
    print("insert at the end of 1 GiB, EditBuffer.edit: %s  [%s]"
          % (stats(times, "us", 1e6), load()))
    times = []
    for i in range(reps):
        buf.edit(buf.size - 1 - (i * 7919) % (buf.size // 2), 0, b"y")
    t_mid = []
    for i in range(min(reps, 300)):
        t0 = time.perf_counter()
        buf.edit(buf.size // 2 + i, 0, b"z")
        t_mid.append(time.perf_counter() - t0)
    print("insert in the middle after %d scattered inserts (%d pieces): %s  [%s]"
          % (reps, buf.pieces, stats(t_mid, "us", 1e6), load()))
    src.close()
    v = EditorView(0, 0, W, H, path=path)
    frame(v)
    v.on_key("CTRL_END", None)
    frame(v)
    times = []
    for i in range(reps):
        t0 = time.perf_counter()
        v.on_key("x", None)
        times.append(time.perf_counter() - t0)
    print("typed key at the end of 1 GiB, EditorView.on_key: %s  [%s]"
          % (stats(times, "us", 1e6), load()))
    times = []
    for i in range(min(reps, 200)):
        v.on_key("y", None)
        t0 = time.perf_counter()
        frame(v)
        times.append(time.perf_counter() - t0)
    print("  frame after it (120x40): %s  [%s]" % (stats(times), load()))
    v.close()


def _visible(v):
    rows = v._screen()
    return [(s, v._lay(s, ce).text) for s, ce, ns in rows.lines]


def _colour(syn, lines):
    for s, text in lines:
        syn.spans(s, text)


def bench_colour(path, reps):
    """Syntax (console_ui.syntax) colouring of the 100 000-line file; the
    rows the conmux colourer had (U10.3) plus the syntax-specific ones."""
    v = EditorView(0, 0, W, H, path=path, syntax="python")
    frame(v)
    v.goto_line(50000)
    frame(v)
    syn = v._st.syn
    while not syn.refine(1000):
        pass
    frame(v)                    # exact states down to line 50 000
    assert not syn.approximate
    lines = _visible(v)
    cached = []
    for _ in range(reps):
        t0 = time.perf_counter()
        _colour(syn, lines)
        cached.append(time.perf_counter() - t0)
    print("colour a screen (%d lines) of 100 000 lines, warm states and spans (a redraw): "
          "%s  [%s]" % (len(lines), stats(cached), load()))
    warm = []
    for _ in range(reps):
        syn.hl._cache.clear()   # states kept, every visible line tokenized again
        t0 = time.perf_counter()
        _colour(syn, lines)
        warm.append(time.perf_counter() - t0)
    print("colour a screen (%d lines) of 100 000 lines, warm states, lines tokenized "
          "(the conmux row): %s  [%s]" % (len(lines), stats(warm), load()))
    cold = []
    exact = []
    for k in range(reps):
        v.set_syntax("python")
        v.goto_line(90000 + k * 100)
        v._clear_caches()
        frame(v)
        lines = _visible(v)
        v.set_syntax("python")  # fresh: nothing known
        syn = v._st.syn
        t0 = time.perf_counter()
        _colour(syn, lines)
        cold.append(time.perf_counter() - t0)
        assert syn.approximate
        t0 = time.perf_counter()
        while not syn.refine(1000):
            pass
        exact.append(time.perf_counter() - t0)
    print("colour the first screen after a jump to line ~90 000 (cold, guessed from %d lines "
          "above): %s  [%s]" % (syn.FAR_LINES, stats(cold), load()))
    print("  then exact after refine (scan + walk of ~90 000 lines, in idle slices in an app): "
          "%s  [%s]" % (stats(exact, "s", 1.0), load()))
    full = []
    for _ in range(reps):
        v.on_key("a", None)
        v._st.gen += 1
        t0 = time.perf_counter()
        v._screen()
        full.append(time.perf_counter() - t0)
    print("whole screen build (layout + colours) after an edit: %s  [%s]"
          % (stats(full), load()))
    v.set_syntax("python")
    v.goto_line(90000)
    frame(v)
    assert v._st.syn.approximate
    far = []
    for _ in range(reps):
        v.on_key("a", None)
        v._st.gen += 1
        t0 = time.perf_counter()
        v._screen()
        far.append(time.perf_counter() - t0)
    print("  same while the far screen is still a guess (its far part follows the edit): "
          "%s  [%s]"
          % (stats(far), load()))
    v.close()


def bench_replace(path):
    src = LocalSource(path)
    buf = EditBuffer(src)
    job = ReplaceAllJob(buf, needle=b"foo", repl=b"quux", chunk=65536)   # as EditorView
    slices = []
    t0 = time.perf_counter()
    while True:
        s0 = time.perf_counter()
        done = job.step(0.008)
        slices.append(time.perf_counter() - s0)
        if done:
            break
    total = time.perf_counter() - t0
    t1 = time.perf_counter()
    buf.undo()
    t_undo = time.perf_counter() - t1
    print("replace-all foo -> quux on 64 MiB: %d matches, %.2f s total in %d slices, "
          "longest slice %.1f ms, median %.2f ms; undo %.1f ms; %d pieces  [%s]"
          % (job.count, total, len(slices), max(slices) * 1000,
             statistics.median(slices) * 1000, t_undo * 1000, buf.pieces, load()))
    src.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=tempfile.gettempdir())
    ap.add_argument("--reps", type=int, default=7)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    i18n.set("en")
    big = os.path.join(a.dir, "editor_1g.log")
    py = os.path.join(a.dir, "editor_100k.py")
    foo = os.path.join(a.dir, "editor_64m.txt")
    print("Python %s, %s, dir %s" % (sys.version.split()[0], sys.platform, a.dir))
    try:
        t0 = time.time()
        if not os.path.exists(big) or os.path.getsize(big) != GIB:
            make_log(big, GIB)
        make_py(py, 100000)
        make_foo(foo, 64 << 20)
        print("files ready in %.1f s" % (time.time() - t0))
        bench_rss(big)
        bench_open(big, a.reps)
        bench_insert(big, 1000)
        bench_colour(py, a.reps)
        bench_replace(foo)
    finally:
        if not a.keep:
            for p in (big, py, foo):
                try:
                    os.remove(p)
                except OSError:
                    pass


if __name__ == "__main__":
    main()
