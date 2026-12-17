"""The line from ``conmux desk`` to the client in one of its windows.

The desk's menus run client commands (split, zoom, copy mode, the theme
picker ...) in the client of the active window. Typing the keys for them
would break with a rebound key or another prefix, and the server does not
know the client-side ones (copy mode, the pickers). So each window's client
gets a pipe of its own from the desk: the desk keeps the write end, the
client inherits the read end, named by the variable ``CONMUX_DESK_FD``
(the client takes the variable out of its environment at once, so nothing
it starts sees it, and makes the descriptor close-on-exec).

One request per line, ASCII: ``run <command id> <session id>``. The client
runs the registry command (``ClientApp.run_command``: a disabled one gives a
toast) only when

- the command is one of ``COMMANDS`` (what the desk's menus offer),
- the client still shows session ``<session id>`` (a window whose client
  moved to another session acts on none), and
- no dialog or menu of the client is open (a toast says so).

So an item always acts on the session of the window it was sent to, never
another. The desk writes without blocking; a full pipe or a client that has
gone is an error text for the desk's toast.
"""
import os
import stat

__all__ = ["ENV", "COMMANDS", "Link", "claim", "from_env", "run_line", "ClientLink"]

#: the variable that names the client's end of the pipe
ENV = "CONMUX_DESK_FD"
#: the longest request line read
MAX_LINE = 200

#: the registry commands the desk may run in a client
COMMANDS = frozenset((
    "theme", "command-palette",
    "copy-mode", "copy-selection", "search-all",
    "split-horizontal", "split-vertical", "float-new", "next-pane", "zoom-pane", "kill-pane",
    "new-window", "rename-window", "next-window", "previous-window", "choose-window",
    "overview", "kill-window",
))


class Link(object):
    """The desk's end: ``Link()`` makes the pipe; ``env()`` is what the
    client's environment gets (the read end is inheritable until
    ``spawned()``, which the desk calls right after the client started:
    no other child inherits it); ``send(cid, sid)`` returns None or the
    error text; ``close()``."""

    def __init__(self):
        r, w = os.pipe()                    # both close-on-exec
        os.set_blocking(w, False)
        os.set_inheritable(r, True)
        self.child_fd = r
        self.fd = w

    def env(self):
        return {ENV: str(self.child_fd)}

    def spawned(self):
        if self.child_fd is not None:
            os.close(self.child_fd)
            self.child_fd = None

    def send(self, cid, sid):
        if self.fd is None:
            return "the window's client has gone"
        line = ("run %s %d\n" % (cid, int(sid))).encode("ascii")
        try:
            n = os.write(self.fd, line)
        except BlockingIOError:
            return "the window's client is busy"
        except BrokenPipeError:
            return "the window's client has gone"
        except OSError as e:
            return e.strerror or str(e)
        if n != len(line):
            return "the window's client is busy"
        return None

    def close(self):
        self.spawned()
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


def run_line(app, line):
    """Carry out one request ``line`` (bytes, without the newline) in
    client ``app`` (see the module text). Returns True when it ran."""
    try:
        verb, cid, sid = line.decode("ascii").split()
        sid = int(sid)
    except (UnicodeDecodeError, ValueError):
        return False
    if verb != "run" or cid not in COMMANDS:
        return False
    if app.overlay is not None or getattr(app, "_bar_open", None) is not None:
        app.toast("close the open dialog first", "warning", 3)
        return False
    lay = app.layout
    if lay is None or lay.session_id != sid:
        app.toast("this window shows another session now: nothing done", "warning", 4)
        return False
    return bool(app.run_command(cid))


class ClientLink(object):
    """The client's end: reads requests while the client's loop runs and
    carries each one out after the read (``App.post``)."""

    def __init__(self, app, fd):
        self.app = app
        self.fd = fd
        self.buf = b""
        self.skip = False               # in a line that was too long: drop up to its newline
        app.add_reader(fd, self._readable)

    def _readable(self):
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self.close()
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            if self.skip:
                self.skip = False       # the tail of a line that was too long
            elif len(line) <= MAX_LINE:
                self.app.post(run_line, self.app, line)
        if len(self.buf) > MAX_LINE:
            self.buf = b""
            self.skip = True

    def close(self):
        if self.fd is None:
            return
        try:
            self.app.remove_reader(self.fd)
        except (OSError, ValueError, KeyError):
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None


def claim(environ=None):
    """The descriptor of the client's end of the desk's pipe when
    ``environ`` (default ``os.environ``) names one, made close-on-exec and
    non-blocking; else None. The variable is removed either way. Called
    first thing, so a server the client might start inherits neither."""
    environ = os.environ if environ is None else environ
    v = environ.pop(ENV, None)
    if not v or not v.isdigit():
        return None
    fd = int(v)
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            return None
        os.set_inheritable(fd, False)
        os.set_blocking(fd, False)
    except OSError:
        return None
    return fd


def from_env(app, environ=None):
    """``ClientLink`` for ``app`` over ``claim(environ)``, or None."""
    fd = claim(environ)
    return ClientLink(app, fd) if fd is not None else None
