"""Commands that talk to a running server without drawing: ls, kill-*.

A control connection (HELLO ``mode: "control"``) sends COMMAND and reads the
REPLY over a blocking socket with a timeout. None of these commands starts
a server. This module imports nothing from console_ui.
"""
import errno
import socket
import sys
import time

from conmux import __version__
from conmux import paths
from conmux import proto

__all__ = ["Control", "NoServer", "list_sessions", "kill_session", "kill_server", "upgrade",
           "command"]

TIMEOUT = 10.0


class NoServer(Exception):
    """No server is listening on the socket."""


class ControlError(Exception):
    """The server refused or answered with an error."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


class Control(object):
    """A blocking control connection: ``Control(path).command(name, args)``."""

    def __init__(self, path, timeout=TIMEOUT, caps=0, readonly=False):
        self.path = path
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError as e:
            s.close()
            if e.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK):
                raise NoServer(path) from None
            raise
        self.sock = s
        self.reader = proto.Reader(s, accept=proto.SERVER_TYPES)
        self.writer = proto.Writer(s)
        self._req = 0
        info = {"client": "conmux-control %s" % __version__, "mode": "control"}
        if readonly:
            info["readonly"] = True
        if caps & proto.CAP_EXT:
            info["ext"] = ["event"]
        self._send(proto.HELLO, proto.encode_hello(info, caps=caps))
        mtype, payload = self._next()
        try:
            _v, _c, _caps, self.info = proto.check_welcome(mtype, payload)
        except proto.Refused as e:
            raise ControlError(e.code, e.message) from None

    def _send(self, mtype, payload):
        self.writer.send(mtype, payload)
        while self.writer.pending:
            self.writer.flush()

    def _next(self):
        while True:
            for mtype, payload in self.reader.read():
                return mtype, bytes(payload)
            if self.reader.eof:
                raise ControlError("closed", "the server closed the connection")

    def command(self, name, args=None):
        """Send one COMMAND; return the result dict or raise ControlError."""
        self._req += 1
        req = self._req
        self._send(proto.COMMAND, proto.encode_command(req, name, args or {}))
        while True:
            mtype, payload = self._next()
            if mtype == proto.REPLY:
                r, ok, result = proto.decode_reply(payload)
                if r != req:
                    continue
                if not ok:
                    raise ControlError(result.get("error", "failed"), result.get("message", ""))
                return result
            if mtype == proto.ERROR:
                code, message, _d = proto.decode_error(payload)
                if code == proto.E_SHUTDOWN and name == "kill-server":
                    return {}
                raise ControlError(code, message)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def command(server, name, args=None):
    """One command to server *server*; the result dict."""
    with Control(paths.socket_path(server)) as c:
        return c.command(name, args)


def _run(server, fn):
    try:
        path = paths.socket_path(server)
        with Control(path) as c:
            return fn(c)
    except NoServer:
        sys.stderr.write("conmux: no server running on %s\n" % path)
        return 1
    except ControlError as e:
        sys.stderr.write("conmux: %s\n" % (e.message or e.code))
        return 1
    except socket.timeout:
        sys.stderr.write("conmux: the server did not answer\n")
        return 1
    except OSError as e:
        sys.stderr.write("conmux: %s\n" % (e.strerror or e))
        return 1


def format_session(s):
    created = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(s.get("created", 0)))
    n = s.get("windows", 0)
    line = "%s: %d window%s (created %s)" % (s.get("name"), n, "" if n == 1 else "s", created)
    if s.get("attached"):
        line += " (attached)"
    return line


def list_sessions(server):
    """Print the sessions of *server*; return the exit status."""
    def go(c):
        sessions = c.command("list-sessions").get("sessions", [])
        if not sessions:
            sys.stdout.write("no sessions\n")
        for s in sessions:
            sys.stdout.write(format_session(s) + "\n")
        sys.stdout.flush()
        return 0
    return _run(server, go)


def kill_session(server, target):
    """Kill session *target* (None: the most recently used one); return the exit status."""
    def go(c):
        c.command("kill-session", {"target": target} if target else {})
        return 0
    return _run(server, go)


def kill_server(server):
    """Stop the server called *server*; return the exit status once it is gone."""
    def go(c):
        c.command("kill-server")
        # wait for the server to close the connection: it is then exiting
        try:
            while not c.reader.eof:
                for _m in c.reader.read():
                    pass
        except (OSError, proto.ProtocolError):
            pass
        return 0
    return _run(server, go)


def upgrade(server):
    """Make server *server* exec its code anew (X9.2); panes, screens,
    history and clients stay. Return the exit status."""
    def go(c):
        res = c.command("upgrade")
        sys.stdout.write("upgraded: server pid %s, %s panes, %s clients, %.3f s\n" % (
            res.get("pid"), res.get("panes"), res.get("clients"), res.get("seconds", 0.0)))
        sys.stdout.flush()
        return 0
    return _run(server, go)
