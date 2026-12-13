"""Process panel (X7.8): the process tree of a pane, with CPU and RSS, from
``/proc``.

The tree is found from the pane's shell pid (the pid ``host.spawn`` returned;
under the PTY host it is the host's child): every descendant through the
parent pid, plus every process of the shell's session that was re-parented
(a background job whose parent exited). The shell is depth 0.

Read on request and nowhere else: ``pane-procs`` asks a background thread
(``worker.Worker``: it starts with the first request, waits on a condition,
makes no wake-up while idle) to scan ``/proc`` once for all the panes asked
for; the server arms no timer. CPU and RSS are what the kernel says now: the
CPU time in clock ticks (a consumer that polls divides the difference of two
samples by the time between them, ``t`` is the server's monotonic time of
the scan) and the average since the process started.

Processes are data. A command line is the arguments joined by blanks with
every control character made visible (``safe.visible``); a name likewise; a
process that cannot be read any more (it ended during the scan, or it is not
ours) is left out. Nothing here sends a signal.

Imports no UI module and nothing of the server's loop: the command class is
mixed into ``conmux.core.Server``; ``read_panes`` is plain functions.
"""
import os
import time

from conmux.safe import visible
from conmux.worker import Worker

__all__ = ["ProcCommands", "scan", "tree_of", "read_panes", "background"]

CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_KB = (os.sysconf("SC_PAGE_SIZE") // 1024) if hasattr(os, "sysconf") else 4
#: bytes of a command line read, characters of it kept
CMDLINE_READ = 4096
CMDLINE_KEEP = 512
#: processes one tree lists at most
TREE_MAX = 512


def _stat(pid):
    """``(name, state, ppid, session, cpu ticks, threads, start ticks, rss
    pages)`` from ``/proc/<pid>/stat``, or None."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            data = f.read()
    except OSError:
        return None
    lo = data.find(b"(")
    hi = data.rfind(b")")
    if lo < 0 or hi < lo:
        return None
    rest = data[hi + 2:].split()
    if len(rest) < 22:
        return None
    try:
        return (data[lo + 1:hi].decode("utf-8", "replace"), rest[0].decode("ascii", "replace"),
                int(rest[1]), int(rest[3]), int(rest[11]) + int(rest[12]), int(rest[17]),
                int(rest[19]), int(rest[21]))
    except ValueError:
        return None


def _cmdline(pid, name):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            raw = f.read(CMDLINE_READ)
    except OSError:
        raw = b""
    raw = raw.rstrip(b"\0")
    if not raw:
        return "[%s]" % visible(name)            # a kernel thread or a zombie, as ps shows it
    args = raw.split(b"\0")
    return visible(" ".join(a.decode("utf-8", "replace") for a in args))[:CMDLINE_KEEP]


def scan():
    """``{pid: (name, state, ppid, session, cpu ticks, threads, start, rss)}``
    of every process ``/proc`` lists that can be read."""
    out = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for n in names:
        if n.isdigit():
            st = _stat(int(n))
            if st is not None:
                out[int(n)] = st
    return out


def _uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def tree_of(root, procs):
    """The pids of the tree under ``root`` in display order with their depth:
    ``[(pid, depth), ...]``, the root first; ``[]`` when ``root`` is not
    in ``procs``. Descendants by parent pid (depth-first, children by pid);
    then, as depth 1, processes of ``root``'s session whose parent is outside
    the tree."""
    if root not in procs:
        return []
    kids = {}
    for pid, st in procs.items():
        kids.setdefault(st[2], []).append(pid)
    out = []
    seen = set()
    stack = [(root, 0)]
    while stack and len(out) < TREE_MAX:
        pid, depth = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        out.append((pid, depth))
        for k in sorted(kids.get(pid, ()), reverse=True):
            stack.append((k, depth + 1))
    if len(out) < TREE_MAX:
        for pid in sorted(procs):
            if pid not in seen and procs[pid][3] == root and pid != 1 and len(out) < TREE_MAX:
                # re-parented: its own descendants follow it
                sub = [(pid, 1)]
                while sub and len(out) < TREE_MAX:
                    q, d = sub.pop()
                    if q in seen:
                        continue
                    seen.add(q)
                    out.append((q, d))
                    for k in sorted(kids.get(q, ()), reverse=True):
                        sub.append((k, d + 1))
    return out


def read_panes(roots):
    """What ``pane-procs`` answers: ``roots`` is ``[(pane id, shell pid)]``.
    Runs on a background thread; touches nothing of the server."""
    t = time.monotonic()
    procs = scan()
    up = _uptime()
    panes = []
    for pane, root in roots:
        items = []
        for pid, depth in tree_of(root, procs):
            name, state, ppid, _sid, ticks, threads, start, rss = procs[pid]
            age = max(up - start / float(CLK_TCK), 0.0) if up else 0.0
            cpu_s = ticks / float(CLK_TCK)
            items.append({
                "pid": pid, "ppid": ppid, "depth": depth, "name": visible(name),
                "cmdline": _cmdline(pid, name), "state": state, "threads": threads,
                "cpu_ticks": ticks, "cpu_s": round(cpu_s, 3),
                "cpu_pct_avg": round(100.0 * cpu_s / age, 2) if age > 0.01 else 0.0,
                "rss_kb": rss * PAGE_KB, "age_s": round(age, 2)})
        panes.append({"pane": pane, "pid": root, "alive": bool(items), "procs": items})
    return {"t": round(t, 6), "clk_tck": CLK_TCK, "page_kb": PAGE_KB, "panes": panes}


def background(srv):
    """The server's one background worker for slow reads (processes, the
    search of recordings); its thread starts with the first job."""
    w = getattr(srv, "_bg_worker", None)
    if w is None:
        w = srv._bg_worker = Worker(srv.loop)
    return w


class ProcCommands(object):
    """The ``pane-procs`` command (mixed into the server)."""

    def cmd_pane_procs(self, c, args):
        """``pane-procs {pane?, session?, all?}`` -> ``{t, clk_tck, page_kb,
        panes: [{pane, pid, alive, procs: [{pid, ppid, depth, name, cmdline,
        state, threads, cpu_ticks, cpu_s, cpu_pct_avg, rss_kb, age_s}]}]}``:
        the process tree of the pane (default the active pane; ``session``
        or ``all``: every pane of it), the shell first. Answered once the
        background thread has read ``/proc``."""
        from conmux.commands import CmdError, Deferred, _bool
        if _bool(args, "all"):
            sessions = list(self.sessions)
        elif "pane" in args:
            sessions = None
        elif "session" in args:
            sessions = [self._session(c, args, "session")]
        else:
            sessions = None
        if sessions is None:
            p = self._pane(c, args)
            panes = [p]
        else:
            panes = [p for s in sessions for p in sorted(s.panes(), key=lambda x: x.id)]
        if c.readonly and c.session is not None:
            panes = [p for p in panes if p.window is not None and p.window.session is c.session]
            if not panes:
                raise CmdError("no-such-pane", "no such pane")
        roots = [(p.id, p.pid) for p in panes if p.pid and not p.dead]
        dead = [p.id for p in panes if not (p.pid and not p.dead)]
        d = Deferred()

        def done(res, exc):
            if exc is not None:
                d.fail("failed", "cannot read /proc: %s" % exc)
                return
            for pid in dead:
                res["panes"].append({"pane": pid, "pid": 0, "alive": False, "procs": []})
            res["panes"].sort(key=lambda x: x["pane"])
            d.done(res)
        if not background(self).submit(read_panes, (roots,), on_done=done):
            raise CmdError("failed", "the server is shutting down")
        return d
