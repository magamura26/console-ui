"""How fast a large folder comes to the screen. Not a test module.

    python apps/connav/tests/bench_listing.py FOLDER [--make N] [--runs K] [--reference]

``--make N`` fills FOLDER (made when missing) with N entries first: files of
a few extensions and, every 100th, a folder. The numbers, per run:

``first rows``
    from the call that asks for the listing until the loop thread holds the
    first screenful (60 rows) in its hands. Measured twice: with a loop that
    polls as the pump does (every ``Pump.FAST`` seconds), and with one that
    polls without a pause (what the engine can do).
``scan and sort``
    until the listing is complete, in the order asked for.
``stall``
    the longest time the loop thread spent inside one look at the engine
    while the folder loaded: ``poll()`` plus reading a screenful, the count
    and the totals. And the longest gap between two turns of a loop that
    does nothing but look at the clock meanwhile: it would show an engine
    thread that held the interpreter up.
``sort``
    for every key: how long the call ``sort()`` took (the loop thread's
    stall), how long until the new order was there, and the longest look
    meanwhile.

A last line gives the longest gap of the same clock loop while the engine
is idle: what the machine itself takes away from the process. A stall that
is no longer than that says nothing about the engine.

``--reference`` measures ``console_ui.filesource.LocalDirSource`` too, for
comparison, with a loop that sleeps between two looks and without the gap:
its scan is a Python thread, which a loop that spins would starve.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(HERE))))

from apps.connav.core import engine  # noqa: E402

SCREEN = 60
EXTS = ("txt", "log", "py", "rs", "json", "md", "bin", "")


def make(folder, n):
    os.makedirs(folder, exist_ok=True)
    have = len(os.listdir(folder))
    if have >= n:
        return have
    began = time.perf_counter()
    for i in range(have, n):
        # names that do not come in order, as in a real folder
        name = "%06d-%05x" % ((i * 7919) % 1000003, i)
        if i % 100 == 0:
            os.mkdir(os.path.join(folder, name + ".d"))
        else:
            ext = EXTS[i % len(EXTS)]
            with open(os.path.join(folder, name + ("." + ext if ext else "")), "wb") as f:
                if i % 5 == 0:
                    f.write(b"x" * (i % 4096))
    print("made %d entries in %.1f s" % (n - have, time.perf_counter() - began))
    return n


def look(src):
    """What a draw does after a poll that had news."""
    src.rows(0, SCREEN)
    src.count()
    src.totals()


def load(new, cadence, spin=True):
    """One listing from nothing: (first rows, complete, longest look,
    longest gap, count, the source). ``spin`` false: sleep between two
    looks, and measure no gap."""
    clock = time.perf_counter
    t0 = clock()
    src = new()
    made = clock() - t0
    first = None
    worst = made                    # making the source is a call of the loop thread too
    gap = 0.0
    due = t0 + cadence
    last = clock()
    while True:
        now = clock()
        gap = max(gap, now - last)
        last = now
        if now < due:
            if not spin:
                time.sleep(max(0.0005, due - now))
            continue
        due = now + cadence
        a = clock()
        news = src.poll()
        if news:
            look(src)
        b = clock()
        worst = max(worst, b - a)
        last = b
        if first is None and src.count() >= min(SCREEN, 2) and len(src.rows(0, SCREEN)) >= 2:
            first = b - t0
        if not src.loading:
            done = b - t0
            break
    return first if first is not None else done, done, worst, gap, src.count(), src


def resort(src, key, desc, cadence, spin=True):
    """(the call, until the order is there, longest look)."""
    clock = time.perf_counter
    epoch = src.epoch
    t0 = clock()
    src.sort(key, desc, True)
    call = clock() - t0
    worst = 0.0
    due = clock()
    while src.epoch == epoch:
        now = clock()
        if now < due:
            if not spin:
                time.sleep(max(0.0005, due - now))
            continue
        due = now + cadence
        a = clock()
        if src.poll():
            look(src)
        worst = max(worst, clock() - a)
        if clock() - t0 > 60:
            raise SystemExit("the sort never came")
    return call, clock() - t0, worst


def idle_gap(seconds):
    """The longest gap of the clock loop while nothing works: what the
    machine itself takes away from this process."""
    clock = time.perf_counter
    end = clock() + seconds
    last, gap = clock(), 0.0
    while last < end:
        now = clock()
        gap = max(gap, now - last)
        last = now
    return gap


def ms(seconds):
    return "%7.1f ms" % (seconds * 1000.0)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder")
    ap.add_argument("--make", type=int, default=0, metavar="N")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--reference", action="store_true")
    args = ap.parse_args()
    folder = os.path.abspath(args.folder)
    if args.make:
        make(folder, args.make)
    core = engine.load()
    eng = engine.get()
    loc = core.loc_local(folder)
    kinds = [("engine", lambda: engine.ListingSource(loc, engine=eng, check_every=None), True)]
    if args.reference:
        from console_ui.filesource import LocalDirSource

        def reference():
            src = LocalDirSource(folder)
            src.check_every = None
            return src
        # its scan is a Python thread: a loop that spins would starve it
        kinds.append(("LocalDirSource", reference, False))
    print("%s, Python %s, %s" % (sys.platform, sys.version.split()[0], folder))
    for kind, new, spin in kinds:
        for label, cadence in (("pump cadence %.0f ms" % (engine.Pump.FAST * 1000), engine.Pump.FAST),
                               ("no pause", 0.0)):
            if not spin and not cadence:
                continue
            rows = []
            for _ in range(args.runs):
                first, done, worst, gap, n, src = load(new, cadence, spin)
                rows.append((first, done, worst, gap))
                src.close()
                del src
                time.sleep(0.2)
            print("%s, %d entries, %s, %d runs" % (kind, n, label, args.runs))
            for title, k in (("first rows", 0), ("scan and sort", 1), ("longest look", 2),
                             ("longest gap", 3))[:4 if spin else 3]:
                vals = sorted(r[k] for r in rows)
                print("  %-14s best %s  median %s  worst %s" % (
                    title, ms(vals[0]), ms(vals[len(vals) // 2]), ms(vals[-1])))
        first, done, worst, gap, n, src = load(new, engine.Pump.FAST, spin)
        print("%s, sort of %d entries (the call | until shown | longest look)" % (kind, n))
        now = ("name", False)
        for key in src.sort_keys():
            for desc in (True, False):
                got = []
                for _ in range(args.runs):
                    # away and back, so that every run really sorts
                    away = [o for o in (("unsorted", False), ("name", True), ("size", True))
                            if o != now and o != (key, desc)][0]
                    resort(src, away[0], away[1], engine.Pump.FAST, spin)
                    got.append(resort(src, key, desc, engine.Pump.FAST, spin))
                    now = (key, desc)
                mid = [sorted(g[k] for g in got)[len(got) // 2] for k in range(3)]
                top = [max(g[k] for g in got) for k in range(3)]
                print("  %-9s %-4s median %s | %s | %s   worst %s | %s | %s" % (
                    (key, "down" if desc else "up") + tuple(ms(v) for v in mid + top)))
        src.close()
        print("  the clock loop alone, engine idle, 1 s: longest gap %s" % ms(idle_gap(1.0)))
    print("engine threads left: %d" % core.Engine.threads())


if __name__ == "__main__":
    main()
