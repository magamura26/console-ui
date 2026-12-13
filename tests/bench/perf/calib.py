"""Calibration loop, and a pytest plugin built on it.

``loop_seconds()`` times a fixed pure-Python loop. The benchmark prints the
best of three (in ms) as the calibration figure next to every result: on a
quiet machine with throttling off it is the lowest value seen, and a
timing taken while it was 20 % higher is about 20 % too slow.

As a pytest plugin (``-p calib`` with this directory on ``sys.path``): wall
time of the run, and the same with every test's time scaled by how slow the
machine was just then. A loop is timed before every test that follows
0.25 s or more of testing; the fastest loop of the run is taken as the quiet
machine."""
import os
import sys
import time

_loops = []         # (when, seconds of the loop)
_tests = []         # (when, seconds)
_since = [1e9]
_t0 = [0.0]


def loop_seconds():
    """Seconds one run of the fixed calibration loop takes."""
    t = time.perf_counter()
    n = 0
    for i in range(120000):
        n += i * i % 7
    return time.perf_counter() - t


_loop = loop_seconds


def pytest_sessionstart(session):
    _t0[0] = time.perf_counter()


def pytest_runtest_protocol(item, nextitem):
    if _since[0] >= 0.25:
        _loops.append((time.perf_counter(), min(_loop(), _loop())))
        _since[0] = 0.0
        if os.environ.get("CALIB_TRACE"):
            import threading
            print()
            print("CALIB %.1f ms  threads %d %s  trace=%r  before %s" % (
                _loops[-1][1] * 1000, threading.active_count(),
                sorted({t.name.split(" ")[0].split("-")[0] for t in threading.enumerate()}),
                sys.gettrace(), item.nodeid))
    return None


def pytest_runtest_logreport(report):
    _tests.append((time.perf_counter(), report.duration))
    _since[0] += report.duration


def pytest_terminal_summary(terminalreporter):
    if not _loops:
        return
    best = min(s for _w, s in _loops)
    raw = sum(d for _w, d in _tests)
    scaled = 0.0
    for when, d in _tests:
        near = min(_loops, key=lambda ws: abs(ws[0] - (when - d / 2)))
        scaled += d * best / near[1]
    wall = time.perf_counter() - _t0[0]
    loops = sorted(s for _w, s in _loops)
    terminalreporter.write_line(
        "calib: wall %.1fs  tests %.1fs  quiet-machine estimate %.1fs  "
        "(loop best %.1f ms, median %.1f ms, worst %.1f ms, %d loops)"
        % (wall, raw, scaled + (wall - raw) * best / loops[len(loops) // 2],
           best * 1000, loops[len(loops) // 2] * 1000, loops[-1] * 1000, len(loops)))
