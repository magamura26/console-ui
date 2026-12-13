"""The conmux server with per-stage timers, for the benchmarks (X5.2).

    python3 timed_server.py OUT --foreground --name NAME [--ready-fd FD]

Runs ``conmux.server.main`` unchanged after wrapping, in this process only:

    select    the loop's selector wait (idle time; everything else is busy)
    read      os.read on the PTY masters (conmux.host), or with the native
              drain (U5.5) its calls (one per drain, bytes = what it read)
    feed      console_ui.vt.Vt.feed (the emulator)
    rows      console_ui.vt.Vt.rows_since (the rows a client lacks)
    encode    cellcodec.encode_frame as the server's fan-out calls it
    write     proto.Writer.send / flush (socket writes to clients)
    recorder  RecorderService.after_pass and .output (flight recorder ring)
    housekeep PaneSet._housekeep (history compression while quiet)
    deliver   PaneSet._compressed (a block back from the compression thread, X5.6)
    trim      memtrim.trim (malloc_trim after the housekeeping that follows a
              flood; on its own thread, so this time is not the loop's)

Each stage keeps seconds, calls and bytes. SIGUSR1 appends a snapshot (one
JSON line, with the process's utime+stime) to OUT; the benchmark sends one
before and one after a run and takes the difference. A final snapshot is
appended at exit. Overhead: two perf_counter calls per wrapped call (about
0.2 us; a 100 MB flood makes a few thousand reads and feeds).
"""
import json
import os
import selectors
import signal
import sys
import time

OUT = sys.argv[1]
T = {}
_pc = time.perf_counter


def _slot(name):
    s = T.get(name)
    if s is None:
        s = T[name] = [0.0, 0, 0]
    return s


def timed(name, fn, size=None):
    s = _slot(name)

    def wrapper(*a, **kw):
        t = _pc()
        try:
            r = fn(*a, **kw)
        finally:
            s[0] += _pc() - t
            s[1] += 1
        if size is not None:
            s[2] += size(a, r)
        return r
    wrapper.__wrapped__ = fn
    return wrapper


_BaseSelector = selectors.DefaultSelector


class _TimedSelector(_BaseSelector):
    def select(self, timeout=None):
        s = _slot("select")
        t = _pc()
        try:
            return _BaseSelector.select(self, timeout)
        finally:
            s[0] += _pc() - t
            s[1] += 1


selectors.DefaultSelector = _TimedSelector


class _Proxy(object):
    """A module with some functions replaced (only for the module that
    holds this proxy in place of the real one)."""

    def __init__(self, mod, **repl):
        self._mod = mod
        self.__dict__.update(repl)

    def __getattr__(self, name):
        return getattr(self._mod, name)


class _OsProxy(object):
    """``os`` for conmux.host, with ``read`` timed."""

    def __init__(self):
        self.read = timed("read", os.read, size=lambda a, r: len(r))

    def __getattr__(self, name):
        return getattr(os, name)


def snapshot(*_args):
    t = os.times()
    rec = {"t": time.monotonic(), "cpu": t.user + t.system,
           "stages": dict((k, list(v)) for k, v in T.items())}
    with open(OUT, "a") as f:
        f.write(json.dumps(rec) + "\n")


def install():
    from console_ui import vt
    from conmux import core, host, panes, proto, recorder
    host.os = _OsProxy()
    for name in ("NATIVE_DRAIN", "NATIVE_DRAIN_WAIT"):
        fn = getattr(host, name, None)
        if fn is not None:
            setattr(host, name, timed("read", fn, size=lambda a, r: len(r[0])))
    vt.Vt.feed = timed("feed", vt.Vt.feed,
                       size=lambda a, r: len(a[1]) if len(a) > 1 else 0)
    from console_ui import cellcodec
    core.cellcodec = _Proxy(cellcodec, encode_frame=timed(
        "encode", cellcodec.encode_frame, size=lambda a, r: len(r)))
    vt.Vt.rows_since = timed("rows", vt.Vt.rows_since)
    proto.Writer.send = timed("write", proto.Writer.send)
    proto.Writer.flush = timed("write", proto.Writer.flush)
    recorder.RecorderService.after_pass = timed("recorder", recorder.RecorderService.after_pass)
    recorder.RecorderService.output = timed("recorder", recorder.RecorderService.output)
    if hasattr(panes.PaneSet, "_compressed"):
        from conmux import memtrim
        memtrim.trim = timed("trim", memtrim.trim)
        panes.PaneSet._compressed = timed("deliver", panes.PaneSet._compressed)
    panes.PaneSet._housekeep = timed("housekeep", panes.PaneSet._housekeep)
    signal.signal(signal.SIGUSR1, snapshot)


def main():
    install()
    from conmux import server
    try:
        return server.main(sys.argv[2:])
    finally:
        snapshot()


if __name__ == "__main__":
    sys.exit(main())
