"""The conmux server with experiment switches, for X5.3 (flood throughput).

    CONMUX_EXP=name[,name...] python3 exp_server.py OUT --foreground --name NAME [--ready-fd FD]

Runs timed_server.py (stage timers, snapshots to OUT on SIGUSR1) after
applying the named changes in this process only:

    chunk256     host.READ_CHUNK 64 KiB -> 256 KiB (larger single reads)
    budget1m     model.BUDGET_MAX 256 KiB -> 1 MiB (several drained chunks fed at once)
    fps30        frames at most 30 a second instead of 60 (fewer frame cuts in a flood)
    nozlib       history blocks are not compressed (diagnostic: what zlib costs)
    nothread     the flood reader thread off (selector only, the X2 behaviour)
    shortstop    a drain stops at the first short read (< 4 KiB) instead of EAGAIN
    switch05     sys.setswitchinterval(0.0005) (GIL hand-off every 0.5 ms, default 5 ms)
    pydrain      U5.5: the native PTY drain off (the pure-Python read loops)
    polldrain    U5.5: the reader thread polls in Python and drains natively
                 (two GIL round trips per chunk instead of pty_drain_wait's one)

X5.6 (history compression off the loop thread, malloc_trim):

    nocompress   history blocks compressed inside the feed (the X5.3 behaviour)
    notrim       no malloc_trim after housekeeping
    pend2, pend4, pend16, pend32
                 console_ui.vt.PENDING_MAX (blocks out at a time; default 8)
    warm1000, warm2000
                 core.HISTORY["warm_rows"] (lines kept uncompressed; 500 since
                 X5.6, 2000 before)
    stages56     more stage timers inside the feed: pack (vt_history.make_block),
                 zsync / zthread (compress_block on the loop thread / on another),
                 spill (SpillStore.add)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def apply(names):
    from conmux import core, host, model
    for name in names:
        if name == "chunk256":
            host.READ_CHUNK = 256 << 10
        elif name == "budget1m":
            model.BUDGET_MAX = 1 << 20
        elif name == "fps30":
            init = core.Server.__init__

            def __init__(self, *a, **kw):
                kw["fps"] = 30
                init(self, *a, **kw)
            core.Server.__init__ = __init__
        elif name == "nozlib":
            from console_ui import vt_history
            vt_history.compress_block = lambda data: data
        elif name == "nothread":
            if hasattr(host, "FLOOD_THREAD"):
                host.FLOOD_THREAD = False
        elif name == "shortstop":
            if hasattr(host, "SHORT_READ"):
                host.SHORT_READ = 4096
            else:
                raise SystemExit("shortstop needs host.SHORT_READ")
        elif name == "switch05":
            sys.setswitchinterval(0.0005)
        elif name == "pydrain":
            host.NATIVE_DRAIN = host.NATIVE_DRAIN_WAIT = None
        elif name == "polldrain":
            if host.NATIVE_DRAIN is None:
                raise SystemExit("polldrain needs the native drain")
            host.NATIVE_DRAIN_WAIT = _poll_then_drain(host.NATIVE_DRAIN)
        elif name == "nocompress":
            from conmux import panes
            panes.COMPRESS_THREAD = False
        elif name == "stages56":
            import threading
            import timed_server
            from console_ui import vt_history
            from conmux import spill
            main_thread = threading.main_thread()
            zs = timed_server.timed("zsync", vt_history.compress_block,
                                    size=lambda a, r: len(a[0]))
            zt = timed_server.timed("zthread", vt_history.compress_block,
                                    size=lambda a, r: len(a[0]))
            vt_history.compress_block = lambda data: (
                zs(data) if threading.current_thread() is main_thread else zt(data))
            vt_history.make_block = timed_server.timed(
                "pack", vt_history.make_block, size=lambda a, r: len(r[1]))
            spill.SpillStore.add = timed_server.timed("spill", spill.SpillStore.add)
        elif name == "notrim":
            from conmux import panes
            panes.TRIM_BYTES = 0
        elif name.startswith("warm") and name[4:].isdigit():
            core.HISTORY = dict(core.HISTORY, warm_rows=int(name[4:]))
        elif name.startswith("pend") and name[4:].isdigit():
            from console_ui import vt
            vt.PENDING_MAX = int(name[4:])
        elif name:
            raise SystemExit("unknown experiment %r" % name)


def _poll_then_drain(drain):
    """``pty_drain_wait`` as a poll in Python followed by ``pty_drain``."""
    import select
    import threading
    local = threading.local()

    def wait(fd, wake_fd, timeout_ms, budget, chunk=65536):
        p = getattr(local, "p", None)
        if p is None or local.fds != (fd, wake_fd):
            p = local.p = select.poll()
            local.fds = (fd, wake_fd)
            p.register(fd, select.POLLIN)
            p.register(wake_fd, select.POLLIN)
        try:
            r = p.poll(timeout_ms)
        except InterruptedError:
            return b"", 4, 0
        if not r:
            return b"", 3, 0
        if any(f == wake_fd for f, _e in r):
            return b"", 4, 0
        return drain(fd, budget, chunk)
    return wait


def main():
    import timed_server
    timed_server.install()
    apply([n for n in os.environ.get("CONMUX_EXP", "").split(",") if n])
    from conmux import server
    try:
        return server.main(sys.argv[2:])
    finally:
        timed_server.snapshot()


if __name__ == "__main__":
    sys.exit(main())
