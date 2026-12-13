"""The PTY host (X9): a small process that owns the panes' processes, so
they outlive the server.

The daemon forks it before it imports the emulator (``fork_host``, called
by ``conmux.server.serve``). The host spawns the panes (``ptyproc.spawn``),
holds their PTY masters, creates their flight-recorder memfds, reaps the
children and passes duplicates of the fds to the server with
``socket.send_fds``. The server reads and writes the masters through its
duplicates (``conmux.ptylink.RemotePtyHost``, the ``PtyHost`` of the
server); the host never reads a master, imports no emulator, no codec and
no UI, runs no thread and no timer while idle (it waits in ``poll``
without a timeout; a pane being killed arms one deadline, ``KILL_GRACE``).

Wire: one ``SOCK_SEQPACKET`` socketpair; a message is the ``marshal`` of
a tuple, fds ride along as ``SCM_RIGHTS`` (received ``MSG_CMSG_CLOEXEC``).

    server -> host
    ("spawn", seq, pane, argv, cols, rows, env, cwd, ring)
                         -> ("spawned", seq, pid) + [master, ring memfd?]
                          | ("error", seq, errno, text)
    ("kill", pane, sig)  end the pane's process group (SIGKILL after
                         KILL_GRACE), close the host's fds of the pane
    ("release", pane)    the server is done with a reaped pane: close its fds
    ("shutdown",)        hang up every pane and exit
    ("info", seq)        -> ("info", seq, {pid, modules, tasks, panes, pss_kb, ...})
    ("listener",) + [fd] the server's listening socket: kept, so that clients
                         connecting while no server runs wait in its backlog
    ("model", blob)      the session model (``conmux.handover.model_state``,
                         marshalled), sent after each change; kept as bytes
    ("adopt", seq)       a new server takes over (``conmux upgrade``):
                         -> ("pane", seq, pane, pid, status) + [master, ring?]
                            per pane, then ("adopted", seq, count, model)

    host -> server
    ("exit", pane, status)   the pane's process was reaped (status: exit
                             code, or minus the signal number)

A pane's fds stay open in the host until ``kill`` or ``release``: output a
program wrote before it exited is still in the PTY when the server drains
it.

When the server goes away without ``shutdown`` (a crash, X9.3), the host
starts a new one (``python3 -m conmux.server --adopt``, its child) that
inherits the lock and the listening socket, asks for the panes (``adopt``)
and redraws them from their rings. Output written meanwhile waits in the
PTYs (a program that fills its PTY blocks; nothing is lost). Without panes
the host just exits; a server that keeps dying is given up (``RESTART_MAX``),
and so is one whose socket was removed (its runtime directory is gone: no
client could reach a new server); the panes are hung up then.
"""
import errno
import marshal
import os
import select
import signal
import socket
import struct
import sys
import time

__all__ = ["fork_host", "Host", "send", "recv", "EOF", "set_title", "HOST_TITLE"]

#: largest message (an environment, a session model)
MSG_MAX = 1 << 18
#: fds per message at most
MAX_FDS = 4
#: seconds between the signal that ends a killed pane and SIGKILL
KILL_GRACE = 5.0
#: a server that dies more than this often within RESTART_WINDOW seconds is
#: not started again (the panes are hung up)
RESTART_MAX = 3
RESTART_WINDOW = 10.0
#: process title of the host (``/proc/<pid>/cmdline`` and ``comm``)
HOST_TITLE = "conmux-ptyhost"

_ANC = socket.CMSG_SPACE(MAX_FDS * 4) if hasattr(socket, "CMSG_SPACE") else 0
_CLOEXEC = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
_DONTWAIT = getattr(socket, "MSG_DONTWAIT", 0)
_TRUNC = getattr(socket, "MSG_TRUNC", 0) | getattr(socket, "MSG_CTRUNC", 0)


class _Eof(object):
    def __repr__(self):
        return "EOF"


#: what ``recv`` returns when the peer closed
EOF = _Eof()


def send(sock, msg, fds=()):
    """Send one message (a tuple) with ``fds``."""
    data = marshal.dumps(msg, 4)
    if fds:
        sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                               struct.pack("%di" % len(fds), *fds))])
    else:
        sock.send(data)


def recv(sock, block=True):
    """``(message, fds)``, ``EOF``, or None (nothing there, non-blocking).
    The fds are close-on-exec."""
    # socket.recv_fds of 3.9 drops its flags argument: recvmsg directly
    flags = _CLOEXEC | (0 if block else _DONTWAIT)
    while True:
        try:
            data, anc, mflags, _addr = sock.recvmsg(MSG_MAX, _ANC, flags)
            break
        except InterruptedError:
            continue
        except BlockingIOError:
            return None
        except ConnectionResetError:
            return EOF
    fds = []
    for level, kind, body in anc:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            n = len(body) - len(body) % 4
            fds.extend(struct.unpack("%di" % (n // 4), body[:n]))
    for fd in fds:
        os.set_inheritable(fd, False)       # without MSG_CMSG_CLOEXEC
    if mflags & _TRUNC:
        for fd in fds:
            os.close(fd)
        raise OSError(errno.EMSGSIZE, "PTY host message cut")
    if not data:
        for fd in fds:
            os.close(fd)
        return EOF
    return marshal.loads(data), fds


def set_title(words):
    """Show ``words`` as this process's command line and name (``ps``,
    ``/proc/<pid>/cmdline``): the arguments area is rewritten in place
    through ``/proc/self/mem``, standard library only. Best effort."""
    try:
        with open("/proc/self/comm", "w") as f:
            f.write(words[0][:15])
    except OSError:
        pass
    try:
        with open("/proc/self/stat", "rb") as f:
            st = f.read()
        fields = st[st.rindex(b")") + 2:].split()
        start, end = int(fields[45]), int(fields[46])     # arg_start, arg_end
        size = end - start
        if size < 2:
            return
        data = b"\0".join(w.encode("utf-8", "replace") for w in words)[:size - 1]
        data += b"\0" * (size - len(data))
        with open("/proc/self/mem", "r+b", buffering=0) as m:
            m.seek(start)
            m.write(data)
    except (OSError, ValueError, IndexError):
        pass


def log(msg):
    try:
        sys.stderr.write("%s conmux-host[%d]: %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _no_op(signum, frame):
    """A Python handler, so the C handler writes to the wakeup fd."""


class _Pane(object):
    __slots__ = ("id", "pid", "master", "ring", "status", "told")

    def __init__(self, pane, pid, master, ring):
        self.id = pane
        self.pid = pid
        self.master = master
        self.ring = ring
        self.status = None          # exit status once reaped
        self.told = False           # the server got ("exit", ...)

    def fds(self):
        return [self.master] + ([self.ring] if self.ring >= 0 else [])

    def close(self):
        for fd in (self.master, self.ring):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.master = self.ring = -1


class Host(object):
    """The host's state and loop; ``run`` returns the exit status."""

    def __init__(self, sock, lock_fd, name, daemon):
        self.sock = sock
        self.lock_fd = lock_fd
        self.name = name
        self.daemon = daemon
        self.panes = {}             # pane id -> _Pane
        self.pids = {}              # pid -> _Pane (until reaped)
        self.killed = {}            # pid -> SIGKILL deadline of a killed pane
        self.running = True
        self.listener = -1          # the server's listening socket (kept across a crash)
        self.model = None           # the server's last session model (marshal bytes)
        self.server_pid = 0         # a server this host started (its child)
        self.deaths = []            # monotonic times the server went away
        self._ptyproc = None
        self._sig_r = -1

    # ---- the loop ------------------------------------------------------------------
    def run(self):
        from console_ui import ptyproc
        self._ptyproc = ptyproc
        r, w = os.pipe()
        os.set_blocking(r, False)
        os.set_blocking(w, False)
        self._sig_r = r
        signal.set_wakeup_fd(w, warn_on_full_buffer=False)
        signal.signal(signal.SIGCHLD, _no_op)
        for sig in (signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        poller = select.poll()
        poller.register(r, select.POLLIN)
        sfd = self.sock.fileno()
        poller.register(sfd, select.POLLIN)
        while self.running:
            timeout = None
            if self.killed:
                left = min(self.killed.values()) - time.monotonic()
                timeout = max(0, int(left * 1000) + 1)
            try:
                events = poller.poll(timeout)
            except InterruptedError:
                continue
            for fd, _ev in events:
                if fd == r:
                    try:
                        while os.read(r, 512):
                            pass
                    except (BlockingIOError, InterruptedError):
                        pass
                    self.reap()
                elif fd == sfd:
                    self.readable()
                    if self.sock is None:
                        break
                    if self.sock.fileno() != sfd:   # a new server (X9.3)
                        poller.unregister(sfd)
                        sfd = self.sock.fileno()
                        poller.register(sfd, select.POLLIN)
            if self.killed:
                self.expire()
        return 0

    def readable(self):
        while self.sock is not None and self.running:
            try:
                got = recv(self.sock, block=False)
            except OSError as e:
                log("bad message from the server: %s" % e)
                continue
            if got is None:
                return
            if got is EOF:
                self.server_gone()
                return
            msg, fds = got
            try:
                self.handle(msg, fds)
            except Exception as e:  # noqa: BLE001 - one bad request must not end the panes
                log("request %r failed: %s" % (msg[:1], e))
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def handle(self, msg, fds):
        op = msg[0]
        if op == "spawn":
            self.spawn(*msg[1:])
        elif op == "kill":
            self.kill(msg[1], msg[2])
        elif op == "release":
            p = self.panes.pop(msg[1], None)
            if p is not None:
                p.close()
        elif op == "shutdown":
            self.quit()
        elif op == "info":
            self.reply(("info", msg[1], self.info()))
        elif op == "adopt":
            self.adopt(msg[1])
        elif op == "model":
            self.model = msg[1]
        elif op == "listener" and fds:
            if self.listener >= 0:
                os.close(self.listener)
            self.listener = fds.pop(0)
        else:
            log("unknown request %r" % (op,))
        for fd in fds:
            os.close(fd)

    def info(self):
        """What the host is (tests, ``conmux`` command ``pty-host``)."""
        d = {"pid": os.getpid(), "modules": sorted(sys.modules), "panes": len(self.panes),
             "killing": len(self.killed)}
        try:
            d["tasks"] = len(os.listdir("/proc/self/task"))
            with open("/proc/self/smaps_rollup") as f:
                for line in f:
                    k, _sep, v = line.partition(":")
                    if k in ("Rss", "Pss", "Pss_Anon", "Pss_File", "Shared_Clean",
                             "Shared_Dirty", "Private_Clean", "Private_Dirty"):
                        d[k.lower() + "_kb"] = int(v.split()[0])
        except (OSError, ValueError):
            pass
        return d

    def reply(self, msg, fds=()):
        if self.sock is None:
            return
        try:
            send(self.sock, msg, fds)
        except OSError as e:
            log("cannot reach the server: %s" % e)

    # ---- panes ---------------------------------------------------------------------
    def spawn(self, seq, pane, argv, cols, rows, env, cwd, ring):
        if pane in self.panes:
            self.reply(("error", seq, errno.EEXIST, "pane %d exists" % pane))
            return
        try:
            pid, master = self._ptyproc.spawn(argv, cols, rows, env=env, cwd=cwd)
        except (OSError, ValueError) as e:
            self.reply(("error", seq, getattr(e, "errno", None) or errno.EINVAL,
                        getattr(e, "strerror", None) or str(e)))
            return
        rfd = -1
        if ring:
            try:
                rfd = os.memfd_create("conmux-ring-p%d" % pane, os.MFD_CLOEXEC)
            except (OSError, AttributeError):
                rfd = -1
        p = _Pane(pane, pid, master, rfd)
        self.panes[pane] = p
        self.pids[pid] = p
        self.reply(("spawned", seq, pid), p.fds())

    def adopt(self, seq):
        """A new server takes the panes over: one ``pane`` record per pane
        with fresh duplicates of its fds, then ``adopted``."""
        for p in sorted(self.panes.values(), key=lambda p: p.id):
            self.reply(("pane", seq, p.id, p.pid, p.status), p.fds())
            if p.status is not None:
                p.told = True
        self.reply(("adopted", seq, len(self.panes), self.model))

    def kill(self, pane, sig):
        p = self.panes.pop(pane, None)
        if p is None:
            return
        p.close()
        if p.status is None:
            try:
                os.killpg(p.pid, sig)
            except OSError:
                try:
                    os.kill(p.pid, sig)
                except OSError:
                    pass
            self.killed[p.pid] = time.monotonic() + KILL_GRACE

    def expire(self):
        now = time.monotonic()
        for pid, due in list(self.killed.items()):
            if due <= now:
                del self.killed[pid]
                if pid in self.pids:
                    for fn in (os.killpg, os.kill):
                        try:
                            fn(pid, signal.SIGKILL)
                            break
                        except OSError:
                            continue

    def reap(self):
        while True:
            try:
                pid, st = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            except InterruptedError:
                continue
            if pid == 0:
                return
            self.reaped(pid, os.waitstatus_to_exitcode(st))

    def reaped(self, pid, status):
        self.killed.pop(pid, None)
        p = self.pids.pop(pid, None)
        if p is None or self.panes.get(p.id) is not p:
            return                          # killed, or not a pane
        p.status = status
        if self.sock is not None:
            self.reply(("exit", p.id, status))
            p.told = True

    # ---- the end -------------------------------------------------------------------
    def server_gone(self):
        """The server closed its end without ``shutdown``: it crashed. With
        panes to keep, start a new server and let it take them over; give
        up after ``RESTART_MAX`` deaths within ``RESTART_WINDOW`` seconds."""
        self.sock.close()
        self.sock = None
        now = time.monotonic()
        self.deaths = [t for t in self.deaths if now - t < RESTART_WINDOW] + [now]
        if not self.panes and not self.model:
            # (F6.1: a model with sessions, e.g. file-manager panes without
            # a shell, is worth a new server; the server sends b"" for none)
            log("the server is gone and no pane is left: exiting")
            self.quit()
            return
        if len(self.deaths) > RESTART_MAX:
            log("the server died %d times in %g s: hanging up %d panes"
                % (len(self.deaths), RESTART_WINDOW, len(self.panes)))
            self.quit()
            return
        sock = self.socket_path()
        if sock is not None and not os.path.lexists(sock):
            # the runtime directory (or the socket) was removed: no client
            # could ever reach a new server, which would run for good
            log("the server is gone and %s was removed: hanging up %d panes"
                % (sock, len(self.panes)))
            self.quit()
            return
        try:
            self.restart()
        except OSError as e:
            log("cannot start a new server: %s" % e)
            self.quit()

    def socket_path(self):
        """The server's socket path (not created, not checked), or None."""
        from conmux import paths                    # loaded already (the daemon's)
        try:
            return os.path.join(paths.runtime_dir_path(), paths.valid_name(self.name) + ".sock")
        except paths.PathError:
            return None

    def restart(self):
        """Fork and exec ``python3 -m conmux.server --adopt``: it inherits
        the lock, the listening socket and its end of a new socketpair."""
        from conmux import server as _server        # loaded already (the daemon's)
        env = dict(os.environ)
        env["PYTHONPATH"] = _server._pythonpath()
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        argv = [sys.executable, "-m", "conmux.server", "--adopt",
                "--daemon" if self.daemon else "--foreground", "--name", self.name,
                "--lock-fd", str(self.lock_fd), "--host-fd", str(b.fileno()),
                "--host-pid", str(os.getpid())]
        if self.listener >= 0:
            argv += ["--listen-fd", str(self.listener)]
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:                                # the new server
            try:
                a.close()
                for fd in (b.fileno(), self.lock_fd, self.listener):
                    if fd >= 0:
                        os.set_inheritable(fd, True)
                os.execve(sys.executable, argv, env)
            except BaseException:                   # noqa: BLE001
                pass
            os._exit(127)
        b.close()
        self.sock = a
        self.server_pid = pid
        log("the server is gone: started server %d for %d panes" % (pid, len(self.panes)))

    def quit(self):
        """Hang up every pane and stop. The server lock goes first: a new
        server may start at once."""
        if self.lock_fd >= 0:
            os.close(self.lock_fd)
            self.lock_fd = -1
        for p in list(self.panes.values()):
            if p.status is None:
                try:
                    os.killpg(p.pid, signal.SIGHUP)
                except OSError:
                    pass
            p.close()
        self.panes.clear()
        self.running = False


def _close_others(keep):
    """Close every fd of this process but ``keep`` (after the fork: the
    directory lock, the readiness pipe and the server's own fds must not
    stay open here)."""
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        names = [str(fd) for fd in range(3, 1024)]
    for name in names:
        try:
            fd = int(name)
        except ValueError:
            continue
        if fd > 2 and fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


def fork_host(lock_fd, name, daemon):
    """Fork the PTY host (before the emulator is imported); returns
    ``(pid, socket)``, the server's end of the socketpair. The child never
    returns."""
    import gc
    from console_ui import ptyproc  # noqa: F401 - loaded once, shared with the host
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    gc.freeze()                     # the GC of either process leaves shared pages alone
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        status = 70
        try:
            a.close()
            _close_others((b.fileno(), lock_fd))
            set_title([HOST_TITLE, "-L", name])
            status = Host(b, lock_fd, name, daemon).run()
        except BaseException as e:  # noqa: BLE001
            try:
                import traceback
                log("crashed: %s\n%s" % (e, traceback.format_exc()))
            except BaseException:   # noqa: BLE001
                pass
        os._exit(status)
    b.close()
    return pid, a
