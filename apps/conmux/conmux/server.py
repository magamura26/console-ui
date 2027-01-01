"""Starting the server: locks, the daemon, the readiness pipe, the entry point.

``start(name)`` makes sure the server called *name* runs and returns when it
listens. Starters serialise on ``flock`` of the runtime directory (blocking,
no polling); under that lock the one that finds ``<name>.lock`` free removes
a stale socket file, execs a fresh interpreter as a double-forked daemon
that inherits the held lock, and waits on a pipe (``select`` with a
timeout) for the byte the daemon writes after ``listen()``. A starter that
finds the lock held knows a server is up: whoever held the directory lock
before it released it only after the readiness byte.

    python3 -m conmux.server --foreground --name NAME [--ready-fd FD]

runs the server in the calling process (tests, the later PTY host): it takes
the same locks, writes one byte to ``FD`` once it listens, logs to stderr
and stops on SIGTERM, SIGHUP or ``kill-server``.

This module imports nothing from console_ui; the server proper
(``conmux.core``) is imported by ``serve`` only.
"""
import errno
import fcntl
import os
import select
import sys

from conmux import paths

__all__ = ["start", "serve", "main", "read_pid", "READY_TIMEOUT"]

#: seconds a starter waits for the readiness byte
READY_TIMEOUT = 20.0
#: hands the user's own PYTHONPATH to a server that is exec'd: ``=VALUE``, or
#: ``-`` when there is none (``exec_env``, ``_take_user_path``)
USER_PATH = "CONMUX_USER_PYTHONPATH"


class StartError(paths.PathError):
    """The server could not be started (printed by the CLI)."""


def _open_lock(name):
    path = paths.lock_path(name)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    st = os.fstat(fd)
    if st.st_uid != os.getuid():
        os.close(fd)
        raise StartError("%s is not owned by you" % path)
    return fd


def _try_lock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as e:
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return False
        raise


def _dir_lock():
    """Blocking exclusive flock on the runtime directory: starters (and
    foreground servers until they listen) take turns. Returns the fd."""
    fd = os.open(paths.runtime_dir(), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return fd
        except InterruptedError:
            continue


def read_pid(name):
    """The pid the running server wrote into its lock file, or None."""
    try:
        with open(paths.lock_path(name), "rb") as f:
            text = f.read(32)
        return int(text.strip() or b"0") or None
    except (OSError, ValueError):
        return None


def running(name):
    """True when the lock of server *name* is held (a server is up)."""
    fd = _open_lock(name)
    try:
        if _try_lock(fd):
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        return True
    finally:
        os.close(fd)


def _remove_stale_socket(path):
    """Called only by the holder of the lock: a socket file there is stale."""
    try:
        if os.path.islink(path) or os.path.exists(path):
            os.unlink(path)
    except FileNotFoundError:
        pass


def _own_dirs():
    """This package's parent and the parent of console_ui (found without
    importing it)."""
    import importlib.util
    dirs = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
    spec = importlib.util.find_spec("console_ui")
    if spec is not None and spec.origin:
        dirs.append(os.path.dirname(os.path.dirname(os.path.abspath(spec.origin))))
    return dirs


def _pythonpath():
    """Directories the daemon needs on its path: its own (``_own_dirs``) and
    the caller's PYTHONPATH."""
    dirs = _own_dirs()
    old = os.environ.get("PYTHONPATH")
    if old:
        dirs.extend(old.split(os.pathsep))
    out = []
    for d in dirs:
        if d and d not in out:
            out.append(d)
    return os.pathsep.join(out)


def exec_env():
    """The environment a new server process is exec'd with: PYTHONPATH names
    the folders it needs, ``USER_PATH`` keeps what the user had."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH")
    env[USER_PATH] = "-" if old is None else "=" + old
    env["PYTHONPATH"] = _pythonpath()
    return env


def _take_user_path(handed):
    """Put the user's own PYTHONPATH back into this process's environment,
    which panes and trigger commands inherit; ``sys.path`` is already made.
    ``handed``: another conmux process exec'd this one. Without ``USER_PATH``
    that was a version that did not record the value: it put its own folders
    in front, so they are taken off (when the user's value held them too,
    that cannot be told any more)."""
    kept = os.environ.pop(USER_PATH, None)
    if not handed:
        return
    if kept is None:
        rest = os.environ.get("PYTHONPATH", "").split(os.pathsep)
        own = _own_dirs()
        while rest and rest[0] in own:
            del rest[0]
        kept = "=" + os.pathsep.join(rest) if any(rest) else "-"
    if kept.startswith("="):
        os.environ["PYTHONPATH"] = kept[1:]
    else:
        os.environ.pop("PYTHONPATH", None)


def _open_log(name):
    """``<state dir>/<name>.log``: created 0600 with O_EXCL | O_NOFOLLOW,
    appended to (after an owner and type check) when it exists."""
    path = os.path.join(paths.state_dir(), name + ".log")
    try:
        fd = paths.open_private(path, os.O_WRONLY | os.O_APPEND, exist_ok=True)
    except paths.PathError as e:
        raise StartError(str(e))
    except OSError as e:
        raise StartError("cannot open %s: %s" % (path, e.strerror or e))
    if os.fstat(fd).st_size > (4 << 20):
        os.ftruncate(fd, 0)
    return fd


def _spawn_daemon(name, lock_fd, ready_w):
    """Double fork; the grandchild execs ``python -m conmux.server`` with
    the lock and the readiness pipe inherited, stdio to the log."""
    log_fd = _open_log(name)
    env = exec_env()
    env.pop("CONMUX", None)
    env.pop("CONMUX_PANE", None)
    argv = [sys.executable, "-m", "conmux.server", "--daemon", "--name", name,
            "--lock-fd", str(lock_fd), "--ready-fd", str(ready_w)]
    pid = os.fork()
    if pid == 0:                                    # child
        try:
            os.setsid()
            if os.fork():
                os._exit(0)
            # grandchild: no controlling terminal, not a session leader
            os.chdir("/")
            null = os.open(os.devnull, os.O_RDONLY)
            os.dup2(null, 0)
            os.dup2(log_fd, 1)
            os.dup2(log_fd, 2)
            for fd in (lock_fd, ready_w):
                os.set_inheritable(fd, True)
            os.execve(sys.executable, argv, env)
        except BaseException:                       # noqa: BLE001
            pass
        os._exit(127)
    os.close(log_fd)
    while True:
        try:
            os.waitpid(pid, 0)
            break
        except InterruptedError:
            continue
        except ChildProcessError:
            break


def _wait_ready(fd, timeout):
    """Wait for the readiness byte; True when it came, False on EOF or
    timeout. ``select`` with a deadline: no polling."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        r, _w, _x = select.select([fd], [], [], left)
        if r:
            try:
                return bool(os.read(fd, 64))
            except InterruptedError:
                continue


def start(name=paths.DEFAULT_NAME, timeout=READY_TIMEOUT):
    """Start (or find) the server called *name*; return its pid once it
    listens. Raises ``StartError`` when it did not come up."""
    paths.valid_name(name)
    paths.state_dir()
    dfd = _dir_lock()
    try:
        lock_fd = _open_lock(name)
        try:
            if not _try_lock(lock_fd):
                return read_pid(name)               # up and ready
            _remove_stale_socket(paths.socket_path(name))
            r, w = os.pipe()
            try:
                _spawn_daemon(name, lock_fd, w)
                os.close(w)
                w = -1
                ok = _wait_ready(r, timeout)
            finally:
                os.close(r)
                if w >= 0:
                    os.close(w)
            if not ok:
                raise StartError("the conmux server %r did not start (see %s)"
                                 % (name, os.path.join(paths.state_dir_path(), name + ".log")))
            return read_pid(name)
        finally:
            os.close(lock_fd)                       # the daemon keeps its copy
    finally:
        os.close(dfd)


def host_wanted(environ=None):
    """The panes live in a PTY host process (X9) unless ``CONMUX_PTY_HOST``
    is ``0`` / ``off`` / ``no`` / ``false``."""
    v = (os.environ if environ is None else environ).get("CONMUX_PTY_HOST", "")
    return v.strip().lower() not in ("0", "off", "no", "false")


def _link_factory(sock, pid):
    def make(loop, on_output, on_exit):
        from conmux import ptylink
        return ptylink.RemotePtyHost(loop, on_output, on_exit, sock, pid)
    return make


def serve(name, foreground=True, lock_fd=None, ready_fd=None):
    """Run the server in this process until it stops; return the exit
    status. With ``lock_fd`` (the daemon path) the lock is already held and
    the starter holds the directory lock; otherwise both are taken here."""
    paths.valid_name(name)
    dfd = None
    if lock_fd is None:
        dfd = _dir_lock()
        lock_fd = _open_lock(name)
        if not _try_lock(lock_fd):
            os.close(dfd)
            sys.stderr.write("conmux: server %r is already running\n" % name)
            return 1
    else:
        if not _try_lock(lock_fd):                  # inherited: must still be ours
            sys.stderr.write("conmux: lock not held\n")
            return 1
    os.set_inheritable(lock_fd, False)              # panes must not keep it
    if ready_fd is not None:
        os.set_inheritable(ready_fd, False)
    try:
        sock_path = paths.socket_path(name)
        _remove_stale_socket(sock_path)
        os.ftruncate(lock_fd, 0)
        os.pwrite(lock_fd, b"%d\n" % os.getpid(), 0)
        factory = None
        if host_wanted():
            from conmux import ptyhost              # before the emulator: a small host
            host_pid, host_sock = ptyhost.fork_host(lock_fd, name, not foreground)
            factory = _link_factory(host_sock, host_pid)
        from conmux import core                     # the emulator loads here
        srv = core.Server(name, sock_path, daemon=not foreground, host_factory=factory)
        srv.lock_fd = lock_fd
        srv.listen()
        srv.resurrect.begin()                       # what the last server left becomes pending
        srv.fmp.begin()                             # F6.1: its file-manager snapshots too
        srv.jobs_restore.start()                    # F6.2: a job host that runs, or journals
        if hasattr(srv.ps.host, "give_listener"):
            srv.ps.host.give_listener(srv.listener.fileno())
    except BaseException:
        if dfd is not None:
            os.close(dfd)
        raise
    if dfd is not None:
        os.close(dfd)
    if ready_fd is not None:
        try:
            os.write(ready_fd, b"R")
        finally:
            os.close(ready_fd)
    try:
        return srv.run()
    finally:
        os.close(lock_fd)


def adopt(name, foreground, lock_fd, host_fd, host_pid=0, listen_fd=None, state_fd=None,
          jobs_fd=None):
    """Run a server that takes over from another one (X9): the lock, the
    PTY host's socket and the listening socket are inherited fds;
    ``state_fd`` is the memfd an upgrading server wrote (None: the
    previous server crashed and the host started this one); ``jobs_fd``
    the upgrading server's connection to the job host (F6.3)."""
    paths.valid_name(name)
    for fd in (lock_fd, host_fd, listen_fd, state_fd, jobs_fd):
        if fd is not None:
            os.set_inheritable(fd, False)
    if not _try_lock(lock_fd):
        sys.stderr.write("conmux: lock not held\n")
        return 1
    try:
        sock_path = paths.socket_path(name)
        os.ftruncate(lock_fd, 0)
        os.pwrite(lock_fd, b"%d\n" % os.getpid(), 0)
        import socket
        hsock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, fileno=host_fd)
        from conmux import core, handover
        state = handover.load_upgrade(state_fd) if state_fd is not None else None
        srv = core.Server(name, sock_path, daemon=not foreground,
                          host_factory=_link_factory(hsock, host_pid))
        srv.lock_fd = lock_fd
        if listen_fd is None:
            _remove_stale_socket(sock_path)
        srv.listen(fd=listen_fd, fresh=state is None)
        if listen_fd is None:
            srv.ps.host.give_listener(srv.listener.fileno())
        srv.adopt(state)
    except BaseException:
        os.close(lock_fd)
        raise
    try:
        return srv.run()
    finally:
        os.close(lock_fd)


def _usage():
    sys.stderr.write("usage: python3 -m conmux.server --foreground --name NAME [--ready-fd FD]\n")
    return 2


def main(argv=None):
    """Entry point of ``python3 -m conmux.server`` (no argparse: it is not
    needed and costs memory in a long-lived process)."""
    argv = sys.argv[1:] if argv is None else list(argv)
    name = paths.DEFAULT_NAME
    foreground = False
    daemon = False
    lock_fd = ready_fd = None
    take = False
    fds = {"--host-fd": None, "--host-pid": 0, "--listen-fd": None, "--state-fd": None,
           "--jobs-fd": None}
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--foreground":
                foreground = True
            elif a == "--daemon":
                daemon = True
            elif a == "--name":
                i += 1
                name = argv[i]
            elif a == "--ready-fd":
                i += 1
                ready_fd = int(argv[i])
            elif a == "--lock-fd":
                i += 1
                lock_fd = int(argv[i])
            elif a == "--adopt":
                take = True
            elif a in fds:
                i += 1
                fds[a] = int(argv[i])
            else:
                return _usage()
            i += 1
    except (IndexError, ValueError):
        return _usage()
    if foreground == daemon or (daemon and lock_fd is None):
        return _usage()
    if take and (lock_fd is None or fds["--host-fd"] is None):
        return _usage()
    _take_user_path(take or daemon)
    try:
        if take:
            return adopt(name, foreground, lock_fd, fds["--host-fd"], fds["--host-pid"],
                         fds["--listen-fd"], fds["--state-fd"], fds["--jobs-fd"])
        return serve(name, foreground=foreground, lock_fd=lock_fd, ready_fd=ready_fd)
    except paths.PathError as e:
        sys.stderr.write("conmux: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
