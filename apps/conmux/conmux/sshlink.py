"""``conmux attach --ssh [USER@]HOST`` (X7.13): the client runs here, the
conmux protocol crosses an ssh link and nothing else does.

``ssh -T HOST conmux proxy -L NAME`` is started as a child whose standard
input and output are one end of a socketpair; this process keeps the other
end, so ``client_conn.Connection`` (``proto.Reader`` / ``Writer``, the
client's reader callback on ``App.add_reader``) works on it unchanged. No
thread, no polling: the link is one more descriptor of the App's loop, ssh's
standard error another.

Until WELCOME arrives the terminal belongs to ssh (password and host key
prompts go to ``/dev/tty``, other ssh messages are relayed to standard error
as they come); the client UI starts after WELCOME. From then on ssh's
standard error is only collected (the last line is shown when the link ends),
so nothing can corrupt the screen.

The remote command line is built from fixed words and values that were
validated (host, server name, ssh options); it is one argument of an argv
list: no local shell is involved, the remote shell sees the same words.
"""
import collections
import errno
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import time

from conmux import __version__
from conmux import paths
from conmux import proto as P
from conmux import safe
from conmux.client_conn import Connection, ServerGone

#: The local ssh program: ``ssh`` from PATH unless this names another one.
SSH_ENV = "CONMUX_SSH"
#: The remote program: ``conmux`` unless this names another one (words of
#: ``[A-Za-z0-9_./+~=:-]``, so ``python3 -m conmux`` or ``/opt/c/bin/conmux``).
REMOTE_ENV = "CONMUX_REMOTE"
#: Seconds to wait for WELCOME: ssh may be waiting for a password.
HANDSHAKE_TIMEOUT = 300.0
#: Seconds ssh gets to leave after the connection closed.
REAP_TIMEOUT = 2.0
#: Bytes of ssh's standard error kept (the last lines).
ERR_KEEP = 4096
#: Keepalives so a link that died silently ends in under a minute.
KEEPALIVE = ("-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3")
#: A working directory no remote has: the server then starts panes in the
#: user's home (``panes.spawn``); the local cwd means nothing over there.
REMOTE_CWD = "/.conmux-no-such-cwd"
#: Variables of this client's environment that make sense on the other side.
KEEP_ENV = ("LANG",)

_HOST_RE = re.compile(r"\A(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_:][A-Za-z0-9_.:%-]*\Z")
_WORD_RE = re.compile(r"\A[A-Za-z0-9_./+~=:-]+\Z")
#: ssh options that take the next argument.
_ARG_FLAGS = frozenset("BbcDEeFIiJLlmOopQRSWw")
#: ssh options that would break a protocol stream or run something else.
_REFUSED_FLAGS = {"t": "allocates a terminal", "N": "runs no command", "f": "goes to the background",
                  "n": "reads no input", "s": "starts a subsystem", "W": "forwards stdin and stdout",
                  "O": "controls a master connection", "V": "prints the version",
                  "G": "prints the configuration", "Q": "queries ssh"}


class SshError(Exception):
    """Something in the command line that must not reach ssh."""


class RemoteNoise(Exception):
    """The remote side wrote something that is not the protocol before it."""


# ---- the command line --------------------------------------------------------------------

def valid_host(text):
    """``text`` if it is a plain ``[user@]host`` (a name, an address or a
    ``Host`` alias of ssh_config), else ``SshError``. A name starting with
    ``-`` is refused: it could be taken for an ssh option."""
    if not isinstance(text, str) or not _HOST_RE.match(text) or len(text) > 255 \
            or text.count("@") > 1:
        raise SshError("invalid host %r (use [user@]host: letters, digits and . _ - : %% only, "
                       "not starting with '-')" % (text,))
    return text


def valid_options(opts):
    """The list of extra ssh options if each is an option (or the value of
    one), else ``SshError``. ``-t``, ``-N``, ``-f``, ``-n``, ``-s``, ``-W``
    and a few more are refused: they would change what ssh does with the
    stream."""
    out = []
    want_value = False
    for o in opts or ():
        if "\0" in o:
            raise SshError("a NUL in an ssh option")
        if want_value:
            want_value = False
            out.append(o)
            continue
        if not o.startswith("-") or o == "-" or o == "--":
            raise SshError("%r is not an ssh option (the host is given with --ssh; "
                           "after -- only options for ssh)" % (o,))
        i = 1
        while i < len(o):
            c = o[i]
            if c in _REFUSED_FLAGS:
                raise SshError("ssh option -%s refused: it %s" % (c, _REFUSED_FLAGS[c]))
            if c in _ARG_FLAGS:
                want_value = i == len(o) - 1        # -p2222 carries its value, -p 2222 does not
                break
            i += 1
        out.append(o)
    if want_value:
        raise SshError("the last ssh option %r needs a value" % (opts[-1],))
    return out


def remote_command(server, environ=None, start=False):
    """The command string the remote shell runs: ``conmux proxy -L NAME``
    (words from ``CONMUX_REMOTE`` replace ``conmux``); ``start`` adds
    ``--start`` (a remote panel, F7.8, starts the remote server when none
    runs: it only needs the file-system and job services)."""
    environ = os.environ if environ is None else environ
    prog = environ.get(REMOTE_ENV) or "conmux"
    words = prog.split()
    if not words or not all(_WORD_RE.match(w) for w in words):
        raise SshError("%s must be words of letters, digits and . _ / + ~ = : - (got %r)"
                       % (REMOTE_ENV, prog))
    try:
        paths.valid_name(server)
    except paths.PathError as e:
        raise SshError(str(e))
    return " ".join(words + ["proxy", "-L", shlex.quote(server)] + (["--start"] if start else []))


def ssh_argv(host, server, opts=(), environ=None, start=False):
    """The argv list of the ssh child. ``host`` follows ``--`` as one
    element, so whatever it is, ssh reads it as a host."""
    environ = os.environ if environ is None else environ
    return ([environ.get(SSH_ENV) or "ssh", "-T"] + valid_options(opts) + list(KEEPALIVE)
            + ["--", valid_host(host), remote_command(server, environ, start)])


# ---- the connection ----------------------------------------------------------------------

def clean_env(environ=None):
    """The ``env`` list a spawn command carries from here: the locale only
    (DISPLAY, SSH_AUTH_SOCK and the like are this machine's)."""
    environ = os.environ if environ is None else environ
    return P.client_env(dict((k, v) for k, v in environ.items()
                             if k in KEEP_ENV or k.startswith("LC_")))


class SshConnection(Connection):
    """A ``Connection`` whose socket is the parent's end of the socketpair
    ssh talks through, plus the child and its standard error."""

    def __init__(self, sock, proc, host):
        Connection.__init__(self, sock)
        self.proc = proc
        self.host = host
        self.errfd = proc.stderr.fileno() if proc.stderr is not None else None
        self.err = bytearray()          # the end of ssh's standard error
        self.err_eof = self.errfd is None
        self.relay = None               # the writer of ssh's standard error until WELCOME
        self._reaped = False

    @classmethod
    def spawn(cls, argv, host):
        """Start ``argv`` with a socketpair as its standard input and output."""
        parent, child = socket.socketpair()
        try:
            proc = subprocess.Popen(argv, stdin=child, stdout=child, stderr=subprocess.PIPE,
                                    bufsize=0, close_fds=True)
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        os.set_blocking(proc.stderr.fileno(), False)
        return cls(parent, proc, host)

    # ---- ssh's standard error ----------------------------------------------------------
    def read_err(self):
        """Take what ssh wrote to its standard error; True at its end. Until
        WELCOME the text is passed on to the terminal (control characters
        made visible); afterwards it is only kept (``ERR_KEEP`` bytes)."""
        while not self.err_eof:
            try:
                data = os.read(self.errfd, 65536)
            except (BlockingIOError, InterruptedError):
                return False
            except OSError:
                data = b""
            if not data:
                self.err_eof = True
                break
            if self.relay is not None:
                text = safe.visible(data.decode("utf-8", "replace"), keep_newline=True)
                self.relay(text)
            self.err += data
            if len(self.err) > ERR_KEEP:
                del self.err[:len(self.err) - ERR_KEEP]
        return True

    def last_err_line(self):
        text = self.err.decode("utf-8", "replace")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return safe.visible(lines[-1]) if lines else ""

    # ---- the handshake -----------------------------------------------------------------
    def handshake(self, size=None, session=None, mode="attach", readonly=False,
                  caps=0, timeout=HANDSHAKE_TIMEOUT, new=False, status_rows=None):
        """HELLO, then wait for WELCOME while ssh's standard error is passed
        to the terminal. Returns WELCOME's info; ``P.Refused`` when the server
        refuses, ``RemoteNoise`` when something else comes first, ``ServerGone``
        when the link ends or does not answer."""
        sock = self.sock
        self.relay = lambda text: (sys.stderr.write(text), sys.stderr.flush())
        sock.settimeout(timeout)
        try:
            self._send_hello(size, session, mode, readonly, caps, new, status_rows)
        except OSError:
            pass                        # ssh is gone already: the read below says so
        sock.settimeout(None)
        end = time.monotonic() + timeout
        first = None
        try:
            while first is None:
                left = end - time.monotonic()
                fds = [sock] + ([] if self.err_eof else [self.errfd])
                ready = select.select(fds, [], [], max(0.0, left))[0] if left > 0 else []
                if not ready:
                    raise ServerGone("no answer from %s within %g s" % (self.host, timeout))
                if self.errfd in ready:
                    self.read_err()
                if sock not in ready:
                    continue
                try:
                    for mtype, payload in self.reader.read():
                        first = (mtype, bytes(payload))
                        break
                except P.ProtocolError:
                    raise self._noise() from None
                except OSError:
                    first = None
                    self.reader.eof = True
                if first is None and self.reader.eof:
                    if self.reader.buffered:
                        raise self._noise()
                    raise ServerGone(self._ended("ssh to %s ended before the server answered" % self.host,
                                                 with_err=False))
        finally:
            self.relay = None
        winfo = self.accept_welcome(*first)
        sock.setblocking(False)
        return winfo

    def _noise(self):
        raw = self.reader.unparsed()[:60]
        shown = safe.visible(raw.decode("utf-8", "replace"))
        return RemoteNoise(
            "the remote side wrote text before the conmux protocol (%r); something in the shell "
            "startup on %s (.bashrc, .zshenv, a banner script) prints to standard output "
            "for non-interactive logins: it must print nothing there" % (shown, self.host))

    # ---- the link ending ---------------------------------------------------------------
    def _ended(self, what, with_err=True):
        """One line: what ended, ssh's exit status, ssh's last stderr line
        (``with_err`` false: the terminal showed it already)."""
        rc = self._exit_status()
        self.read_err()
        line = self.last_err_line() if with_err else ""
        text = what
        if rc is not None and rc < 0:
            text += " (ssh killed by signal %d)" % -rc
        elif rc not in (None, 0):
            text += " (ssh exit status %d)" % rc
        if rc == 127:
            text += (": conmux was not found on %s; install it there or give its full path "
                     "in %s" % (self.host, REMOTE_ENV))
        elif line:
            text += ": " + line
        elif rc == 0 and with_err:
            text += ": the server on %s closed the connection" % self.host
        return text

    def _exit_status(self):
        try:
            return self.proc.wait(REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            return None

    def _gone(self):
        return ServerGone(self._ended("the link to %s ended" % self.host))

    def messages(self, budget=8 << 20):
        try:
            for m in Connection.messages(self, budget):
                yield m
        except ServerGone:
            raise self._gone() from None

    def _send(self, mtype, payload):
        try:
            return Connection._send(self, mtype, payload)
        except ServerGone:
            raise self._gone() from None

    def flush(self):
        try:
            return Connection.flush(self)
        except ServerGone:
            raise self._gone() from None

    def command(self, name, args=None, callback=None):
        """As ``Connection.command``; a spawn command leaves out what only
        means something on this machine (working directory, environment)."""
        if args and (name in P.SPAWN_COMMANDS or "cwd" in args or "env" in args):
            args = dict(args)
            if name == "fm-new":
                args.pop("cwd", None)       # the server's default: the remote home
            elif "cwd" in args:
                args["cwd"] = REMOTE_CWD
            if "env" in args:
                args["env"] = clean_env()
        return Connection.command(self, name, args, callback)

    # ---- closing -----------------------------------------------------------------------
    def close(self, linger=1.0):
        Connection.close(self, linger)
        self.reap()

    def reap(self):
        """The socket is closed, so ssh sees the end of its input and leaves;
        a child that stays is terminated, then killed."""
        if self._reaped:
            return
        self._reaped = True
        proc = self.proc
        try:
            proc.wait(REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(REAP_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.read_err()
        try:
            proc.stderr.close()
        except OSError:
            pass


# ---- the command ---------------------------------------------------------------------------

def _versions(v):
    """``[lo, hi]`` as ints, else None."""
    if (isinstance(v, list) and len(v) == 2 and all(type(x) is int for x in v)):
        return v
    return None


def refused_message(e, host):
    """The line for a handshake the server refused; for a version mismatch it
    names both versions (the local client, the remote server) and says which
    side to update."""
    if e.code == P.E_PROTOCOL and "HELLO mode" in (e.message or ""):
        return ("conmux on %s does not know the files-only connection a remote panel needs "
                "(HELLO mode \"files\", conmux %s speaks it); update conmux there" % (host, __version__))
    if e.code != P.E_VERSION:
        return e.message
    det = e.details or {}
    sv = _versions(det.get("server"))
    name = det.get("server_version")
    remote = "conmux%s on %s" % (" " + name.replace("conmux ", "", 1) if isinstance(name, str) and name else "", host)
    local = "local conmux %s speaks protocol %s" % (__version__, _span([P.PROTOCOL_MIN, P.PROTOCOL_VERSION]))
    if sv is None:
        return ("protocol version mismatch: %s, %s refused it (%s); update the older of the two"
                % (local, remote, e.message))
    if sv[0] > P.PROTOCOL_VERSION:
        fix = "the local conmux is older: update it"
    elif sv[1] < P.PROTOCOL_MIN:
        fix = "conmux on %s is older: update it there" % host
    else:
        fix = "update the older of the two"
    return "protocol version mismatch: %s, but %s speaks protocol %s; %s" % (
        local, remote, _span(sv), fix)


def _span(v):
    return str(v[0]) if v[0] == v[1] else "%d-%d" % (v[0], v[1])


def _print(msg):
    if msg:
        print(msg, file=sys.stderr)


def attach(server, target, readonly, host, opts):
    """``conmux attach --ssh HOST``: returns the exit status."""
    from conmux import client
    from conmux.client_app import STATUS_ROWS
    from conmux.client_x7c import CLIENT_CAPS
    try:
        argv = ssh_argv(host, server, opts)
    except SshError as e:
        _print("conmux: %s" % e)
        return 1
    try:
        conn = SshConnection.spawn(argv, host)
    except OSError as e:
        _print("conmux: cannot run %s: %s" % (argv[0], e.strerror or e))
        return 1
    try:
        app = client._make_app(readonly)
        try:
            welcome = conn.handshake(size=app.client_size(), session=target, readonly=readonly,
                                     status_rows=STATUS_ROWS,
                                     caps=P.CAP_FS | P.CAP_JOBS | CLIENT_CAPS)
        except P.Refused as e:
            _print("conmux: %s" % refused_message(e, host))
            return 1
        except RemoteNoise as e:
            _print("conmux: %s" % e)
            return 1
        except (ServerGone, P.ProtocolError) as e:
            _print("conmux: %s" % (getattr(e, "reason", None) or e))
            return 1
        except KeyboardInterrupt:
            _print("conmux: interrupted")
            return 130
        if not welcome.get("session"):
            _print("conmux: no sessions on %s" % host)
            return 1
        app.conn = conn
        if conn.errfd is not None and not conn.err_eof:
            def on_err():
                if conn.read_err():
                    try:
                        app.remove_reader(conn.errfd)
                    except (OSError, ValueError):
                        pass
            app.add_reader(conn.errfd, on_err)
        status = app.run_client()
        _print(app.exit_message)
        return status
    finally:
        conn.close(0.2)
