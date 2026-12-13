"""The PTY host: the processes of the panes, their PTY masters, reaping.

``PtyHost`` is the interface the server talks to; only plain data crosses
it (pane ids, argv, sizes, bytes, exit statuses), never a file descriptor
or a pid to wait for. ``LocalPtyHost`` implements it in the server process
over ``console_ui.ptyproc``; group X9 puts an out-of-process host behind the
same interface (the masters then live in that process and survive a server
restart).

    host = LocalPtyHost(loop, on_output, on_exit)
    pid = host.spawn(7, ["bash", "-l"], 80, 24, env, cwd)
    host.write(7, b"ls\\r")             # -> end offset of the data, or -1 (dropped)
    host.written(7)                     # bytes the PTY has taken so far
    host.set_budget(7, 65536)           # bytes read per pass at most
    host.resize(7, 120, 40)
    host.kill(7)                        # SIGHUP the process group, forget the pane
    host.child_signal()                 # the server got SIGCHLD

``on_output(pane_id, data)`` runs once per readable pass with everything
drained (``os.read`` until EAGAIN or the budget): one feed per pane per
pass. ``on_exit(pane_id, status)`` runs once the process was reaped and the
rest of its output delivered; ``status`` is an exit code, or minus the
signal number. A killed pane gets no ``on_exit``.

Flood mode (X5.3). A pane whose drains bring ``FLOOD_BYTES`` or more (or
take ``FLOOD_READS`` reads) for ``FLOOD_PASSES`` passes in a row gets a
reader thread: ``os.read`` releases
the GIL, so the next chunk is read while the loop thread feeds the last
one. The thread hands chunks over through a queue bounded by
``FLOOD_QUEUE`` bytes (when it is full the thread stops reading, the PTY
fills and the kernel stops the program) and wakes the loop through the
host's wake pipe; the loop takes at most the pane's budget per pass, so
other panes and clients are served between two feeds. After
``FLOOD_QUIET`` seconds without output the thread ends and the pane is
back on the selector: an idle server runs no thread. Output order is kept:
the selector stops reading the pane before the thread starts, and the pane
goes back to the selector only after the queue is empty.
"""
import collections
import errno
import os
import select
import signal
import threading

__all__ = ["PtyHost", "LocalPtyHost", "MAX_INPUT_QUEUE", "DEFAULT_BUDGET"]

#: bytes of input queued for a pane that does not read; more is dropped
MAX_INPUT_QUEUE = 4 << 20
#: read budget of a new pane (the server adjusts it from the feed rate)
DEFAULT_BUDGET = 65536
#: largest single os.read
READ_CHUNK = 65536
#: seconds between SIGHUP and SIGKILL for a killed pane that does not exit
KILL_GRACE = 5.0
#: flood mode on or off (a reader thread for a pane that floods)
FLOOD_THREAD = True
#: a drain of at least this many bytes, or of this many reads (a fast
#: producer read in small pieces), ...
FLOOD_BYTES = 32 << 10
FLOOD_READS = 32
#: ... this many passes in a row switches the pane to its reader thread
FLOOD_PASSES = 3
#: bytes a reader thread queues before it stops reading (backpressure)
FLOOD_QUEUE = 1 << 20
#: bytes a reader thread reads before it hands a chunk over
FLOOD_CHUNK = 256 << 10
#: seconds without output after which the thread ends (back to the selector)
FLOOD_QUIET = 0.25
#: a drain stops at the first read shorter than this (0: read until EAGAIN)
SHORT_READ = 0


def _native():
    """The Rust core's PTY drain (U5.5): ``(pty_drain, pty_drain_wait)``,
    ``None`` for each the core lacks (no core, an older core, CONUI_CORE=py,
    not Unix). Both read until EAGAIN, end of file or the budget with the
    GIL released and return ``(bytes, state, reads)``; the pure-Python loops
    below stay the reference and the fallback."""
    try:
        from console_ui import _accel
    except ImportError:
        return None, None
    core = _accel.core
    return getattr(core, "pty_drain", None), getattr(core, "pty_drain_wait", None)


#: the native drain functions or None (tests set them to None)
NATIVE_DRAIN, NATIVE_DRAIN_WAIT = _native()
#: their ``state`` values (``console_ui_core.DRAIN_*``)
DRAIN_AGAIN, DRAIN_BUDGET, DRAIN_EOF, DRAIN_TIMEOUT, DRAIN_WOKEN = range(5)


class PtyHost(object):
    """The interface; see the module text. Every method takes a pane id."""

    def spawn(self, pane_id, argv, cols, rows, env, cwd):
        """Start ``argv`` on a new PTY; return its pid (informational).
        Raises OSError when the program cannot be started."""
        raise NotImplementedError

    def resize(self, pane_id, cols, rows):
        raise NotImplementedError

    def write(self, pane_id, data):
        """Queue ``data`` for the pane's PTY without blocking. Returns the
        end offset of ``data`` in the pane's input stream (compare with
        ``written``), or -1 when it was dropped (queue full, pane gone)."""
        raise NotImplementedError

    def written(self, pane_id):
        """Bytes of input the PTY has taken."""
        raise NotImplementedError

    def queued(self, pane_id):
        """Bytes of input waiting."""
        raise NotImplementedError

    def set_budget(self, pane_id, nbytes):
        raise NotImplementedError

    def echo_off(self, pane_id):
        """True while the pane's terminal does not echo (a password prompt)."""
        raise NotImplementedError

    def kill(self, pane_id, sig=signal.SIGHUP):
        """End the pane's process (escalating to SIGKILL) and forget it."""
        raise NotImplementedError

    def child_signal(self):
        """SIGCHLD arrived (a no-op for a host that reaps elsewhere)."""

    def shutdown(self):
        """Kill every pane; the server is going away."""
        raise NotImplementedError


class _Pty(object):
    __slots__ = ("pane", "pid", "fd", "budget", "wq", "wq_bytes", "accepted",
                 "done", "eof", "status", "floods", "reader", "exit_due")

    def __init__(self, pane, pid, fd):
        self.pane = pane
        self.pid = pid
        self.fd = fd
        self.budget = DEFAULT_BUDGET
        self.wq = collections.deque()
        self.wq_bytes = 0
        self.accepted = 0           # input bytes accepted (queued or written)
        self.done = 0               # input bytes the PTY took
        self.eof = False
        self.status = None          # exit status once reaped
        self.floods = 0             # drains of FLOOD_BYTES or more in a row
        self.reader = None          # _Reader while the pane floods
        self.exit_due = False       # reaped while its reader still had output


class _Reader(threading.Thread):
    """The reader thread of a pane that floods (see the module text). Only
    ``run`` executes on the thread; ``take``, ``release`` and ``halt`` are
    called by the loop thread."""

    def __init__(self, host, fd):
        threading.Thread.__init__(self, name="conmux-reader-%d" % fd, daemon=True)
        self.host = host
        self.fd = fd
        self.cond = threading.Condition(threading.Lock())
        self.chunks = collections.deque()
        self.queued = 0
        self.notified = False       # a wake byte is on its way and not consumed
        self.stop = False           # halt: end now, drop the rest
        self.handback = False       # release: end after what was read, keep the order
        self.done = None            # "eof" or "quiet" once the thread ended
        self.reads = 0
        self._r, self._w = os.pipe()

    # ---- the thread ------------------------------------------------------------------
    def run(self):
        fd = self.fd
        cond = self.cond
        poller = select.poll()                  # poll: no FD_SETSIZE limit
        poller.register(fd, select.POLLIN)
        poller.register(self._r, select.POLLIN)
        quiet_ms = int(FLOOD_QUIET * 1000)
        try:
            while True:
                with cond:
                    while self.queued >= FLOOD_QUEUE and not (self.stop or self.handback):
                        cond.wait()
                    stop, handback = self.stop, self.handback
                if stop:
                    return
                if handback:
                    self._finish("quiet")
                    return
                wait = NATIVE_DRAIN_WAIT
                if wait is not None:        # poll and drain in one GIL release
                    data, state, nreads = wait(fd, self._r, quiet_ms, FLOOD_CHUNK, READ_CHUNK)
                    if self.stop:
                        return
                    self.reads += nreads
                    if data:
                        self._push(data)
                    if state == DRAIN_EOF:
                        self._finish("eof")
                        return
                    if state >= DRAIN_TIMEOUT or self.handback:
                        self._finish("quiet")
                        return
                    continue
                try:
                    r = poller.poll(quiet_ms)
                except InterruptedError:
                    continue
                if self.stop:
                    return
                if self.handback or not r:
                    self._finish("quiet")
                    return
                parts = []
                n = 0
                eof = False
                while n < FLOOD_CHUNK:
                    try:
                        b = os.read(fd, READ_CHUNK)
                    except BlockingIOError:
                        break
                    except InterruptedError:
                        continue
                    except OSError:         # EIO: no process holds the slave
                        eof = True
                        break
                    if not b:
                        eof = True
                        break
                    parts.append(b)
                    n += len(b)
                self.reads += len(parts)
                if parts:
                    self._push(parts[0] if len(parts) == 1 else b"".join(parts))
                if eof:
                    self._finish("eof")
                    return
        except BaseException:               # noqa: BLE001 - never leave the pane stuck
            self._finish("eof")

    def _push(self, data):
        with self.cond:
            self.chunks.append(data)
            self.queued += len(data)
            wake = not self.notified
            self.notified = True
        if wake:
            self.host._wake()

    def _finish(self, why):
        with self.cond:
            self.done = why
            wake = not self.notified
            self.notified = True
        if wake:
            self.host._wake()

    # ---- the loop thread -------------------------------------------------------------
    def take(self, budget):
        """Up to ``budget`` bytes of queued chunks (at least one chunk):
        ``(parts, more, done)``; ``done`` only once the queue is empty."""
        with self.cond:
            parts = []
            n = 0
            q = self.chunks
            while q and n < budget:
                b = q.popleft()
                parts.append(b)
                n += len(b)
            self.queued -= n
            more = bool(q)
            if not more:
                self.notified = False
            self.cond.notify()
            done = None if more else self.done
        return parts, more, done

    def release(self):
        """End after the chunk in hand; the pane goes back to the selector."""
        with self.cond:
            self.handback = True
            self.cond.notify()
        self._poke()

    def halt(self):
        """End now (the pane is being killed): wait for the thread, drop
        what it queued, close its pipe. The PTY fd is not touched."""
        with self.cond:
            self.stop = True
            self.cond.notify()
        self._poke()
        self.join()
        self.close()

    def _poke(self):
        try:
            os.write(self._w, b"x")
        except OSError:
            pass

    def close(self):
        for fd in (self._r, self._w):
            try:
                os.close(fd)
            except OSError:
                pass
        self._r = self._w = -1
        self.chunks.clear()


class LocalPtyHost(PtyHost):
    """In-process host over ``console_ui.ptyproc``; registers the masters
    with the server's ``Loop``."""

    def __init__(self, loop, on_output, on_exit):
        from console_ui import ptyproc
        self._ptyproc = ptyproc
        self.loop = loop
        self.on_output = on_output
        self.on_exit = on_exit
        self._panes = {}            # pane id -> _Pty
        self._pids = {}             # pid -> _Pty (until reaped)
        self._killed = {}           # pid -> SIGKILL timer of a killed pane
        self.dropped = 0            # input bytes dropped because a queue was full
        self._flooding = {}         # pane id -> _Pty with a reader thread
        self._wake_r = self._wake_w = -1
        self.switches = 0           # selector -> thread switches (stats, tests)

    # ---- processes ---------------------------------------------------------------
    def spawn(self, pane_id, argv, cols, rows, env, cwd):
        if pane_id in self._panes:
            raise ValueError("pane %d exists" % pane_id)
        pid, fd = self._ptyproc.spawn(argv, cols, rows, env=env, cwd=cwd)
        os.set_blocking(fd, False)
        p = _Pty(pane_id, pid, fd)
        self._panes[pane_id] = p
        self._pids[pid] = p
        self.loop.add_reader(fd, lambda p=p: self._readable(p))
        return pid

    def resize(self, pane_id, cols, rows):
        p = self._panes.get(pane_id)
        if p is not None and p.fd >= 0:
            try:
                self._ptyproc.set_size(p.fd, cols, rows)
            except OSError:
                pass

    def echo_off(self, pane_id):
        p = self._panes.get(pane_id)
        if p is None or p.fd < 0:
            return False
        try:
            return self._ptyproc.echo_off(p.fd)
        except OSError:
            return False

    def set_budget(self, pane_id, nbytes):
        p = self._panes.get(pane_id)
        if p is not None:
            p.budget = int(nbytes)

    def kill(self, pane_id, sig=signal.SIGHUP):
        p = self._panes.pop(pane_id, None)
        if p is None:
            return
        self._close(p)
        if p.status is None:
            try:
                os.killpg(p.pid, sig)
            except OSError:
                try:
                    os.kill(p.pid, sig)
                except OSError:
                    pass
            self._killed[p.pid] = self.loop.call_later(KILL_GRACE, self._force, p.pid)
        else:
            self._pids.pop(p.pid, None)

    def _force(self, pid):
        self._killed.pop(pid, None)
        if pid in self._pids:
            for fn in (os.killpg, os.kill):
                try:
                    fn(pid, signal.SIGKILL)
                    break
                except OSError:
                    continue

    def shutdown(self):
        for pane_id in list(self._panes):
            self.kill(pane_id)
        for t in self._killed.values():
            t.cancel()
        self._killed.clear()
        if self._wake_r >= 0:
            self.loop.remove(self._wake_r)
            os.close(self._wake_r)
            os.close(self._wake_w)
            self._wake_r = self._wake_w = -1

    def _close(self, p):
        if p.reader is not None:
            self._flooding.pop(p.pane, None)
            p.reader.halt()
            p.reader = None
        if p.fd >= 0:
            self.loop.remove(p.fd)
            try:
                os.close(p.fd)
            except OSError:
                pass
            p.fd = -1
        p.wq.clear()
        p.wq_bytes = 0

    def child_signal(self):
        while True:
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            except InterruptedError:
                continue
            if pid == 0:
                return
            p = self._pids.pop(pid, None)
            t = self._killed.pop(pid, None)
            if t is not None:
                t.cancel()
            if p is None or self._panes.get(p.pane) is not p:
                continue                        # killed earlier, or not ours
            p.status = os.waitstatus_to_exitcode(st)
            if p.reader is not None:
                p.exit_due = True               # finished when its reader is done
                continue
            self._finish_exit(p)

    def _finish_exit(self, p):
        if p.fd >= 0 and not p.eof:
            self._drain(p, 1 << 20, switch=False)   # what it wrote before it went
        self._panes.pop(p.pane, None)
        self._close(p)
        self.on_exit(p.pane, p.status)

    # ---- output --------------------------------------------------------------------
    def _drain(self, p, budget, switch=True):
        fd = p.fd
        native = NATIVE_DRAIN
        if native is not None and not SHORT_READ:
            data, state, reads = native(fd, budget, READ_CHUNK)
            if state == DRAIN_EOF:
                p.eof = True
            self._drained(p, fd, budget, switch, data, reads)
            return
        parts = []
        n = 0
        short = SHORT_READ
        while n < budget:
            try:
                b = os.read(fd, READ_CHUNK if budget - n > READ_CHUNK else budget - n)
            except BlockingIOError:
                break
            except InterruptedError:
                continue
            except OSError:                     # EIO: no process holds the slave
                p.eof = True
                break
            if not b:
                p.eof = True
                break
            parts.append(b)
            n += len(b)
            if len(b) < short:
                break
        self._drained(p, fd, budget, switch,
                      parts[0] if len(parts) == 1 else b"".join(parts), len(parts))

    def _drained(self, p, fd, budget, switch, data, reads):
        n = len(data)
        if p.eof:
            self.loop.remove_reader(fd)
        if n:
            self.on_output(p.pane, data)
        if switch and FLOOD_THREAD:
            if n >= FLOOD_BYTES or n >= budget or reads >= FLOOD_READS:
                p.floods += 1
                if (p.floods >= FLOOD_PASSES and not p.eof and p.fd == fd
                        and self._panes.get(p.pane) is p):
                    self._start_reader(p)
            else:
                p.floods = 0

    def _readable(self, p):
        if p.fd >= 0 and p.reader is None:
            self._drain(p, p.budget)

    # ---- flood mode ----------------------------------------------------------------
    def flooding(self, pane_id):
        """True while the pane is read by its reader thread."""
        p = self._panes.get(pane_id)
        return p is not None and p.reader is not None

    def set_flood(self, pane_id, on):
        """Force flood mode on or off (tests). Off takes effect once the
        thread has handed over what it read."""
        p = self._panes.get(pane_id)
        if p is None or p.fd < 0 or p.eof:
            return
        if on and p.reader is None:
            self._start_reader(p)
        elif not on and p.reader is not None:
            p.reader.release()

    def _start_reader(self, p):
        if self._wake_r < 0:
            r, w = os.pipe()
            os.set_blocking(r, False)
            os.set_blocking(w, False)
            self._wake_r, self._wake_w = r, w
            self.loop.add_reader(r, self._woken)
        self.loop.remove_reader(p.fd)       # the selector stops reading it first
        p.floods = 0
        p.reader = _Reader(self, p.fd)
        self._flooding[p.pane] = p
        self.switches += 1
        p.reader.start()

    def _wake(self):
        """Called by a reader thread: something to take."""
        try:
            os.write(self._wake_w, b"\0")
        except (BlockingIOError, InterruptedError):
            pass                            # a wake is pending anyway
        except OSError:
            pass                            # shut down

    def _woken(self):
        try:
            while os.read(self._wake_r, 4096):
                pass
        except (BlockingIOError, InterruptedError):
            pass
        for p in list(self._flooding.values()):
            self._take(p)

    def _take(self, p):
        rd = p.reader
        if rd is None:
            return
        parts, more, done = rd.take(p.budget)
        if parts:
            self.on_output(p.pane, parts[0] if len(parts) == 1 else b"".join(parts))
            if p.reader is not rd:
                return                      # killed by what it printed
        if more:
            self._wake()                    # the rest in a later pass
            return
        if done is None:
            return
        rd.join()
        rd.close()
        p.reader = None
        self._flooding.pop(p.pane, None)
        if done == "eof":
            p.eof = True
        elif p.fd >= 0:
            self.loop.add_reader(p.fd, lambda p=p: self._readable(p))
        if p.exit_due:
            p.exit_due = False
            self._finish_exit(p)

    def quiesce(self):
        """End every reader thread and feed what it read, in order (before
        the server execs itself, X9.2): afterwards everything read from a
        PTY has reached ``on_output`` and no thread runs."""
        for p in list(self._flooding.values()):
            rd = p.reader
            if rd is None:
                continue
            rd.release()
            rd.join()
            while p.reader is rd:
                self._take(p)

    # ---- input ---------------------------------------------------------------------
    def write(self, pane_id, data):
        p = self._panes.get(pane_id)
        if p is None or p.fd < 0:
            return -1
        n = len(data)
        if not n:
            return p.accepted
        if p.wq_bytes + n > MAX_INPUT_QUEUE:
            self.dropped += n
            return -1
        p.accepted += n
        if not p.wq:
            try:
                k = os.write(p.fd, data)
            except (BlockingIOError, InterruptedError):
                k = 0
            except OSError as e:
                if e.errno != errno.EIO:
                    raise
                k = n                           # nobody reads it any more
            p.done += k
            if k == n:
                return p.accepted
            data = memoryview(bytes(data))[k:]
        elif not isinstance(data, bytes):
            data = bytes(data)
        p.wq.append(data)
        p.wq_bytes += len(data)
        self.loop.add_writer(p.fd, lambda p=p: self._writable(p))
        return p.accepted

    def _writable(self, p):
        wq = p.wq
        while wq:
            b = wq[0]
            try:
                k = os.write(p.fd, b)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                k = len(b)
            p.done += k
            p.wq_bytes -= k
            if k == len(b):
                wq.popleft()
            else:
                wq[0] = memoryview(b)[k:]
                return
        self.loop.remove_writer(p.fd)

    def written(self, pane_id):
        p = self._panes.get(pane_id)
        return p.done if p is not None else 0

    def queued(self, pane_id):
        p = self._panes.get(pane_id)
        return p.wq_bytes if p is not None else 0

    def pids(self):
        """pane id -> pid of the live panes (tests, list-panes)."""
        return dict((k, p.pid) for k, p in self._panes.items())
