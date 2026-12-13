"""The server's side of the PTY host (X9): ``RemotePtyHost``.

The panes' processes, their PTY masters and their flight-recorder memfds
belong to the host process (``conmux.ptyhost``); the server gets duplicates
of the fds over the socketpair. ``RemotePtyHost`` is ``LocalPtyHost`` with
spawning, killing and reaping done by the host: reading the masters (the
drain to EAGAIN and flood mode), writing input, resizing and the ECHO test
run on the duplicates in the server, unchanged. The server never forks a
pane: a pane is never forked from a process that runs reader threads.

    host = RemotePtyHost(loop, on_output, on_exit, sock, host_pid)
    pid = host.spawn(7, argv, 80, 24, env, cwd)     # a request, answered at once
    fd = host.take_ring(7)                          # the pane's ring memfd, or -1

Requests that need an answer (``spawn``) wait for it with ``poll`` and a
deadline; messages the host sends meanwhile (``exit``) are handled after
the request, from the loop.
"""
import errno
import os
import select
import signal
import time

from conmux import host as _host
from conmux import ptyhost as _wire

__all__ = ["RemotePtyHost", "REPLY_TIMEOUT"]

#: seconds the server waits for the host's answer to a request
REPLY_TIMEOUT = 10.0


class RemotePtyHost(_host.LocalPtyHost):
    def __init__(self, loop, on_output, on_exit, sock, pid=0, log=None):
        _host.LocalPtyHost.__init__(self, loop, on_output, on_exit)
        self.sock = sock
        self.host_pid = pid
        self.log = log
        self.rings = {}             # pane id -> ring memfd not taken yet
        self.want_rings = True      # ask for a ring memfd per pane (bool or callable)
        self.gone = False           # the host closed its end
        self.model = None           # the session model the host kept (X9.3)
        self._seq = 0
        self._later = []            # host messages that came during a request
        self._later_timer = None
        loop.add_reader(sock.fileno(), self._host_readable)

    # ---- the link ------------------------------------------------------------------
    def _say(self, msg):
        if self.log is not None:
            self.log(msg)

    def _tell(self, msg, fds=()):
        """Send without an answer; False when the host is not there."""
        if self.gone:
            return False
        try:
            _wire.send(self.sock, msg, fds)
            return True
        except OSError as e:
            self._say("PTY host: %s" % e)
            return False

    def _request(self, msg):
        """Send ``msg`` (``msg[1]`` is its sequence number) and wait for the
        answer carrying that number: ``(answer, fds)``."""
        return self._collect(msg, None)[-1]

    def _collect(self, msg, last):
        """Send ``msg`` and gather the answers carrying its sequence number
        until one whose op is ``last`` (None: the first answer). Other
        messages are kept for the loop."""
        if self.gone:
            raise OSError(errno.EPIPE, "the PTY host is gone")
        _wire.send(self.sock, msg)
        seq = msg[1]
        out = []
        poller = select.poll()
        poller.register(self.sock.fileno(), select.POLLIN)
        deadline = time.monotonic() + REPLY_TIMEOUT
        while True:
            got = _wire.recv(self.sock, block=False)
            if got is None:
                left = deadline - time.monotonic()
                if left <= 0:
                    for _a, fds in out:
                        for fd in fds:
                            os.close(fd)
                    raise OSError(errno.ETIMEDOUT, "the PTY host did not answer")
                try:
                    poller.poll(int(left * 1000) + 1)
                except InterruptedError:
                    pass
                continue
            if got is _wire.EOF:
                self._lost()
                for _a, fds in out:
                    for fd in fds:
                        os.close(fd)
                raise OSError(errno.EPIPE, "the PTY host is gone")
            answer = got[0]
            if len(answer) > 1 and answer[1] == seq and answer[0] != "exit":
                out.append(got)
                if last is None or answer[0] == last:
                    return out
                continue
            self._later.append(got)
            if self._later_timer is None:
                self._later_timer = self.loop.call_later(0, self._run_later)

    def _run_later(self):
        self._later_timer = None
        later, self._later = self._later, []
        for msg, fds in later:
            self._dispatch(msg, fds)

    def _host_readable(self):
        while not self.gone:
            try:
                got = _wire.recv(self.sock, block=False)
            except OSError as e:
                self._say("PTY host: %s" % e)
                continue
            if got is None:
                return
            if got is _wire.EOF:
                self._lost()
                return
            self._dispatch(*got)

    def _dispatch(self, msg, fds):
        for fd in fds:
            os.close(fd)
        if msg[0] == "exit":
            self._exited(msg[1], msg[2])

    def _lost(self):
        if self.gone:
            return
        self.gone = True
        self.loop.remove(self.sock.fileno())
        self._say("the PTY host closed its end: no new panes; the panes "
                  "running now keep their PTYs")

    # ---- processes -----------------------------------------------------------------
    def spawn(self, pane_id, argv, cols, rows, env, cwd):
        if pane_id in self._panes:
            raise ValueError("pane %d exists" % pane_id)
        self._seq += 1
        ring = self.want_rings() if callable(self.want_rings) else self.want_rings
        answer, fds = self._request((
            "spawn", self._seq, pane_id, list(argv), int(cols), int(rows),
            dict(env) if env is not None else None, cwd, bool(ring)))
        if answer[0] != "spawned" or not fds:
            for fd in fds:
                os.close(fd)
            if answer[0] == "error":
                raise OSError(answer[2], answer[3])
            raise OSError(errno.EPROTO, "PTY host answered %r" % (answer[0],))
        if len(fds) > 1:
            self.rings[pane_id] = fds[1]
        self.add_pane(pane_id, answer[2], fds[0])
        return answer[2]

    def info(self):
        """The host's own report (pid, modules, tasks, PSS)."""
        self._seq += 1
        answer, fds = self._request(("info", self._seq))
        for fd in fds:
            os.close(fd)
        return answer[2]

    def add_pane(self, pane_id, pid, fd, ring=-1, status=None):
        """A pane whose master the host passed: read it from the loop. A
        pane the host reaped already (``status``) is finished from the
        loop, after what it wrote was drained."""
        os.set_blocking(fd, False)
        p = _host._Pty(pane_id, pid, fd)
        self._panes[pane_id] = p
        if ring >= 0:
            self.rings[pane_id] = ring
        self.loop.add_reader(fd, lambda p=p: self._readable(p))
        if status is not None:
            p.status = status
            self.loop.call_later(0, self._finish_adopted, p)
        return p

    def _finish_adopted(self, p):
        if self._panes.get(p.pane) is p and p.reader is None:
            self._finish_exit(p)

    def adopt(self):
        """Take over every pane the host holds (a new server, X9):
        ``{pane: (pid, status, master fd, ring fd or -1)}``. The fds are
        not registered yet: the caller builds its panes, then calls
        ``add_pane`` for each (or ``discard``)."""
        self._seq += 1
        out = {}
        for answer, fds in self._collect(("adopt", self._seq), "adopted"):
            if answer[0] == "adopted":
                self.model = answer[3] if len(answer) > 3 else None
                continue
            if answer[0] != "pane":
                continue
            if not fds:
                continue
            out[answer[2]] = (answer[3], answer[4], fds[0], fds[1] if len(fds) > 1 else -1)
        return out

    def give_listener(self, fd):
        """The host keeps a copy of the listening socket: after a crash,
        clients that connect wait in its backlog for the next server."""
        self._tell(("listener",), (fd,))

    def set_model(self, blob):
        """The session model (marshalled ``handover.model_state``) a server
        restarted after a crash will rebuild."""
        self._tell(("model", blob))

    def discard(self, pane_id, fds=()):
        """A pane the host holds that nobody wants: end it."""
        for fd in fds:
            if fd >= 0:
                os.close(fd)
        self._tell(("kill", pane_id, int(signal.SIGHUP)))

    def pending_input(self, pane_id):
        """Input queued for the pane and not written yet (bytes)."""
        p = self._panes.get(pane_id)
        return b"".join(bytes(b) for b in p.wq) if p is not None else b""

    def take_ring(self, pane_id):
        """The pane's flight-recorder memfd (the caller owns it), or -1."""
        return self.rings.pop(pane_id, -1)

    def _drop_ring(self, pane_id):
        fd = self.rings.pop(pane_id, -1)
        if fd >= 0:
            os.close(fd)

    def kill(self, pane_id, sig=signal.SIGHUP):
        p = self._panes.pop(pane_id, None)
        self._drop_ring(pane_id)
        if p is None:
            return
        self._close(p)
        self._tell(("kill", pane_id, int(sig)))

    def _exited(self, pane_id, status):
        p = self._panes.get(pane_id)
        if p is None or p.status is not None:
            return                          # killed meanwhile, or known
        p.status = status
        if p.reader is not None:
            p.exit_due = True               # finished when its reader is done
            return
        self._finish_exit(p)

    def _finish_exit(self, p):
        _host.LocalPtyHost._finish_exit(self, p)
        self._drop_ring(p.pane)
        self._tell(("release", p.pane))

    def child_signal(self):
        """The host is this process's child (unless the server was restarted
        by it): reap it when it ends; the panes are its children."""
        while True:
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            except InterruptedError:
                continue
            if pid == 0:
                return
            if pid == self.host_pid:
                self._say("the PTY host exited (status %d)" % os.waitstatus_to_exitcode(st))

    def shutdown(self):
        for p in list(self._panes.values()):
            self._close(p)
        self._panes.clear()
        for fd in self.rings.values():
            os.close(fd)
        self.rings.clear()
        self._tell(("shutdown",))
        _host.LocalPtyHost.shutdown(self)
        if not self.gone:
            self.gone = True
            self.loop.remove(self.sock.fileno())
        self.sock.close()
