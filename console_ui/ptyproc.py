"""
ptyproc.py - run a program on a pseudo-terminal (POSIX).

    pid, fd = ptyproc.spawn(["bash", "-l"], 80, 24, env=env, cwd=home)
    os.write(fd, b"ls\\r")          # what the user types
    data = os.read(fd, 65536)        # what the program prints
    ptyproc.set_size(fd, 120, 40)    # the program gets SIGWINCH
    ptyproc.echo_off(fd)             # True while it reads a password

``spawn`` opens a PTY pair, forks, makes the child a session leader with
the PTY as its controlling terminal and stdin/stdout/stderr, and execs the
program; the parent keeps the master descriptor (blocking, close-on-exec)
and reaps the child itself (``os.waitpid``). Unlike ``pty.spawn`` nothing
is copied to the caller's stdio and nothing blocks.

Standard library only, and nothing from console_ui: a server or PTY host can
import it without loading any UI module. On Windows (no PTY) every function
raises ``OSError``; a program in a Windows pseudoconsole (ConPTY) is what
``widgets_shell.ShellTerminal`` runs there.
"""
import errno
import os
import struct
import sys

__all__ = ["spawn", "set_size", "get_size", "echo_off"]

_WINDOWS_MSG = ("console_ui.ptyproc needs a POSIX system (Linux, macOS, WSL): "
                "Windows has no PTY; use console_ui.widgets_shell.ShellTerminal")


def _posix():
    if os.name != "posix" or sys.platform == "win32":
        raise OSError(errno.ENOSYS, _WINDOWS_MSG)
    import fcntl
    import termios
    return fcntl, termios


def _winsize(cols, rows):
    cols, rows = int(cols), int(rows)
    if not (0 < cols < 65536 and 0 < rows < 65536):
        raise ValueError("bad PTY size %dx%d" % (cols, rows))
    return struct.pack("HHHH", rows, cols, 0, 0)


def set_size(fd, cols, rows):
    """Set the window size of the PTY behind ``fd`` (master or slave) to
    ``cols`` x ``rows``; the kernel sends SIGWINCH to the foreground process
    group when it changed."""
    fcntl, termios = _posix()
    fcntl.ioctl(fd, termios.TIOCSWINSZ, _winsize(cols, rows))


def get_size(fd):
    """``(cols, rows)`` of the PTY behind ``fd``."""
    fcntl, termios = _posix()
    rows, cols, _x, _y = struct.unpack(
        "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return cols, rows


def echo_off(fd):
    """True when the terminal behind ``fd`` does not echo input (ECHO
    cleared: a password prompt, ``read -s``, ``stty -echo``; also a raw-mode
    program such as an editor)."""
    _fcntl, termios = _posix()
    return not (termios.tcgetattr(fd)[3] & termios.ECHO)


def spawn(argv, cols=80, rows=24, env=None, cwd=None):
    """Start ``argv`` (a non-empty list; ``argv[0]`` is looked up on PATH,
    the PATH of ``env`` when given) on a new PTY of ``cols`` x ``rows``.
    ``env`` (a mapping) replaces the environment, None keeps this
    process's; ``cwd`` is the child's working directory, None keeps this
    process's. Returns ``(pid, master_fd)``.

    A failure before the program runs (``cwd`` missing, program not found,
    not executable) raises ``OSError`` here with the child's errno, and the
    child is already reaped. The master is in blocking mode; use
    ``os.set_blocking(fd, False)`` to drain it to ``EAGAIN``. Reading it
    after the child and everything holding the slave have gone raises
    ``OSError`` (EIO on Linux): that is the end of output."""
    fcntl, termios = _posix()
    argv = [a if isinstance(a, bytes) else str(a) for a in argv]
    if not argv:
        raise ValueError("spawn needs a program to run")
    size = _winsize(cols, rows)
    envb = None
    if env is not None:
        envb = {str(k): str(v) for k, v in env.items()}
    master, slave = os.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
        err_r, err_w = os.pipe()            # close-on-exec: EOF on exec
    except BaseException:
        os.close(master)
        os.close(slave)
        raise
    try:
        pid = os.fork()
    except BaseException:
        for fd in (master, slave, err_r, err_w):
            os.close(fd)
        raise
    if pid == 0:                            # child: never returns
        _child(argv, envb, cwd, master, slave, err_r, err_w, fcntl, termios)
    os.close(slave)
    os.close(err_w)
    try:
        report = b""
        while True:
            chunk = os.read(err_r, 4096)
            if not chunk:
                break
            report += chunk
    finally:
        os.close(err_r)
    if report:
        os.close(master)
        _reap(pid)
        code, _sep, msg = report.partition(b":")
        try:
            code = int(code)
        except ValueError:
            code = errno.EIO
        raise OSError(code, "%s: %s" % (msg.decode("utf-8", "replace"),
                                         argv[0]))
    return pid, master


def _reap(pid):
    while True:
        try:
            os.waitpid(pid, 0)
            return
        except InterruptedError:
            continue
        except ChildProcessError:
            return


def _child(argv, env, cwd, master, slave, err_r, err_w, fcntl, termios):
    """After fork, in the child: set up the PTY and exec. Reports a failure
    as ``b"<errno>:<message>"`` on ``err_w`` and exits 127."""
    try:
        os.close(master)
        os.close(err_r)
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        for target in (0, 1, 2):
            if slave != target:
                os.dup2(slave, target)      # inheritable by default
        if slave > 2:
            os.close(slave)
        import signal
        # what the parent changed must not leak into the program
        for name in ("SIGINT", "SIGQUIT", "SIGTERM", "SIGHUP", "SIGPIPE",
                     "SIGCHLD", "SIGWINCH", "SIGTSTP", "SIGTTIN", "SIGTTOU",
                     "SIGXFSZ"):
            sig = getattr(signal, name, None)
            if sig is not None:
                try:
                    signal.signal(sig, signal.SIG_DFL)
                except (OSError, ValueError):
                    pass
        if hasattr(signal, "pthread_sigmask"):
            signal.pthread_sigmask(signal.SIG_SETMASK, [])
        if cwd is not None:
            os.chdir(cwd)
        if env is None:
            os.execvp(argv[0], argv)
        else:
            os.execvpe(argv[0], argv, env)
    except BaseException as e:              # noqa: BLE001 - reported to the parent
        code = getattr(e, "errno", None) or errno.EIO
        msg = getattr(e, "strerror", None) or str(e) or type(e).__name__
        try:
            os.write(err_w, ("%d:%s" % (code, msg)).encode("utf-8", "replace"))
        except BaseException:               # noqa: BLE001
            pass
    os._exit(127)
