"""The client's side of one server connection: the socket, the handshake,
request ids, INPUT sequence numbers and the key-to-frame latency samples.

Standard library and ``conmux.proto`` only (no console_ui): the app in
``client_app`` drives it from ``App.add_reader``; the CLI paths in
``client`` use it blocking for the handshake and for ``new``.
"""
import collections
import socket
import time

from conmux import __version__
from conmux import proto as P

#: Latency samples kept (key sent -> frame that acknowledges it).
LATENCY_SAMPLES = 1000
#: Unacknowledged keys remembered per pane (older ones are dropped).
PENDING_MAX = 4096


class ServerGone(Exception):
    """The connection ended: ``reason`` is the one line shown to the user."""

    def __init__(self, reason, status=1):
        Exception.__init__(self, reason)
        self.reason = reason
        self.status = status


class Latency(object):
    """Key-to-frame latency. ``sent(pane, seq)`` when an INPUT goes out,
    ``acked(pane, ack)`` when a PANE_ROWS frame of that pane returns ``ack``
    (the highest sequence number written to the pane before the frame was
    cut): every key of that pane up to ``ack`` yields one sample. The last
    ``LATENCY_SAMPLES`` samples (seconds) stay in ``samples``."""

    def __init__(self, keep=LATENCY_SAMPLES, clock=time.perf_counter):
        self.samples = collections.deque(maxlen=keep)
        self.pending = {}           # pane -> deque of (seq, time sent)
        self.clock = clock

    def sent(self, pane, seq):
        q = self.pending.get(pane)
        if q is None:
            q = self.pending[pane] = collections.deque(maxlen=PENDING_MAX)
        q.append((seq, self.clock()))

    def acked(self, pane, ack):
        q = self.pending.get(pane)
        if not q or q[0][0] > ack:
            return 0
        now = self.clock()
        n = 0
        while q and q[0][0] <= ack:
            self.samples.append(now - q.popleft()[1])
            n += 1
        return n

    def percentile(self, p):
        """The ``p``-th percentile (0-100) of the samples in seconds, or
        None without samples."""
        if not self.samples:
            return None
        s = sorted(self.samples)
        k = min(len(s) - 1, max(0, int(round(p / 100.0 * (len(s) - 1)))))
        return s[k]

    @property
    def p50(self):
        return self.percentile(50)

    @property
    def p99(self):
        return self.percentile(99)


class Connection(object):
    """One socket to the server. ``handshake`` is blocking (with a timeout);
    afterwards the socket is non-blocking and ``messages()`` yields what has
    arrived. Sends never block: what the kernel does not take waits in the
    writer (``pending``; call ``flush()``)."""

    def __init__(self, sock):
        self.sock = sock
        self.reader = P.Reader(sock, accept=P.SERVER_TYPES)
        self.writer = P.Writer(sock)
        self.seq = 0
        self.req = 0
        self.replies = {}           # req -> callback(ok, result)
        self.latency = Latency()
        self.version = self.codec = self.caps = None
        self.welcome = {}
        self.closed = False
        self.path = None            # the socket path, when connected by path

    # ---- set-up -----------------------------------------------------------------
    @classmethod
    def connect(cls, path, timeout=10.0):
        """Connect to the Unix socket at ``path`` (OSError when nothing
        listens there)."""
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect(path)
        except BaseException:
            s.close()
            raise
        c = cls(s)
        c.path = path
        return c

    def handshake(self, size=None, session=None, mode="attach", readonly=False,
                  caps=0, timeout=10.0, new=False, status_rows=None):
        """HELLO (``new``: land in no session, a ``new`` command follows;
        ``status_rows``: rows of ``size`` the panes leave free, the server
        subtracts them), then wait (blocking, at most ``timeout`` seconds) for the
        server's first message. Returns WELCOME's info; raises
        ``proto.Refused`` (the server's ERROR or a version the client does
        not speak), ``ServerGone`` when the server closes or does not
        answer. Frames that came after WELCOME stay buffered for
        ``messages()``."""
        sock = self.sock
        sock.settimeout(timeout)
        try:
            self._send_hello(size, session, mode, readonly, caps, new, status_rows)
            first = None
            while first is None:
                for mtype, payload in self.reader.read():
                    first = (mtype, bytes(payload))
                    break
                if first is None and self.reader.eof:
                    raise ServerGone("the server closed the connection during the handshake")
        except socket.timeout:
            raise ServerGone("the server did not answer within %g s" % timeout) from None
        winfo = self.accept_welcome(*first)
        sock.setblocking(False)
        return winfo

    def _send_hello(self, size, session, mode, readonly, caps, new, status_rows):
        info = {"client": "conmux %s" % __version__, "mode": mode,
                "session": session, "readonly": bool(readonly), "ext": []}
        if new:
            info["new"] = True
        if status_rows is not None:
            info["status_rows"] = int(status_rows)
        if size is not None:
            info["size"] = [max(1, min(P.MAX_SIZE, int(size[0]))),
                            max(1, min(P.MAX_SIZE, int(size[1])))]
        self.writer.send(P.HELLO, P.encode_hello(info, caps=caps))
        while self.writer.pending:
            self.writer.flush()

    def start_handshake(self, size=None, session=None, readonly=False, caps=0,
                        status_rows=None, timeout=2.0):
        """The non-blocking half of ``handshake`` (a reconnect from inside
        the app's loop): send HELLO (a fresh socket takes it at once; at
        most ``timeout`` seconds), make the socket non-blocking; the
        caller hands the first message that arrives to ``accept_welcome``.
        Raises ``ServerGone`` when the HELLO cannot be sent."""
        self.sock.settimeout(timeout)
        try:
            self._send_hello(size, session, "attach", readonly, caps, False, status_rows)
        except (OSError, socket.timeout) as e:
            raise ServerGone("connection to the server lost (%s)"
                             % (getattr(e, "strerror", None) or e)) from None
        finally:
            try:
                self.sock.setblocking(False)
            except OSError:
                pass

    def accept_welcome(self, mtype, payload):
        """Check the server's first message (WELCOME, else ``Refused``);
        returns WELCOME's info."""
        version, codec, caps_, winfo = P.check_welcome(mtype, payload)
        self.version, self.codec, self.caps, self.welcome = version, codec, caps_, winfo
        return winfo

    def fileno(self):
        return self.sock.fileno()

    # ---- receiving --------------------------------------------------------------
    def messages(self, budget=8 << 20):
        """Every complete frame available now: what is buffered, then
        receives until the socket has nothing more (or ``budget`` bytes
        were taken, so one busy server cannot hold the loop). Yields
        ``(type, payload)``; a payload is valid until the next step. Raises
        ``ServerGone`` at EOF and on a reset, ``ProtocolError`` on a bad
        frame."""
        r = self.reader
        for m in r.messages():
            yield m
        taken = 0
        while not r.eof and taken < budget:
            before = r.buffered
            got = False
            try:
                for m in r.read():
                    got = True
                    taken += len(m[1]) + P.HEADER_SIZE
                    yield m
            except OSError as e:
                raise ServerGone("connection to the server lost (%s)" % (e.strerror or e)) from None
            if not got and r.buffered == before and not r.eof:
                break                   # EAGAIN: nothing more for now
        if r.eof:
            raise ServerGone("the server closed the connection")

    # ---- sending ----------------------------------------------------------------
    def _send(self, mtype, payload):
        if self.closed:
            return False
        try:
            return self.writer.send(mtype, payload)
        except OSError as e:
            raise ServerGone("connection to the server lost (%s)" % (e.strerror or e)) from None

    def send_msg(self, mtype, payload):
        """Send one message (the file manager's FS_* and FM, F3); raises
        ``ServerGone`` when the connection is lost."""
        return self._send(mtype, payload)

    @property
    def pending(self):
        return self.writer.pending

    def flush(self):
        """Send what is queued; True when nothing is left."""
        if self.closed:
            return True
        try:
            return self.writer.flush()
        except OSError as e:
            raise ServerGone("connection to the server lost (%s)" % (e.strerror or e)) from None

    def send_input(self, pane, event):
        """INPUT for ``pane`` with the next sequence number (returned)."""
        self.seq += 1
        self._send(P.INPUT, P.encode_input(pane, self.seq, event))
        self.latency.sent(pane, self.seq)
        return self.seq

    def command(self, name, args=None, callback=None):
        """COMMAND ``name``; ``callback(ok, result)`` gets the REPLY (no
        REPLY is asked for without one). Returns the request id (0 without
        a callback)."""
        req = 0
        if callback is not None:
            self.req += 1
            req = self.req
            self.replies[req] = callback
        self._send(P.COMMAND, P.encode_command(req, name, args or {}))
        return req

    def reply(self, payload):
        """Route a REPLY payload to its callback; returns (req, ok, result)."""
        req, ok, result = P.decode_reply(payload)
        cb = self.replies.pop(req, None)
        if cb is not None:
            cb(ok, result)
        return req, ok, result

    def resize(self, cols, rows):
        self._send(P.RESIZE, P.encode_resize(max(1, min(P.MAX_SIZE, cols)),
                                             max(1, min(P.MAX_SIZE, rows))))

    def page(self, pane, first, count):
        """SCROLLBACK_REQ for ``count`` lines from absolute line ``first``;
        returns the request id (SCROLLBACK_PAGE or REPLY carries it)."""
        self.req += 1
        self._send(P.SCROLLBACK_REQ, P.encode_page_req(self.req, pane, first, count))
        return self.req

    def search(self, pane, pattern, start, flags=0, max_hits=1000, callback=None):
        """SCROLLBACK_REQ search; the REPLY goes to ``callback(ok, result)``
        like a command's. Returns the request id."""
        self.req += 1
        req = self.req
        payload = P.encode_search_req(req, pane, pattern, start, flags, max_hits)
        if callback is not None:
            self.replies[req] = callback
        self._send(P.SCROLLBACK_REQ, payload)
        return req

    def detach(self):
        self._send(P.DETACH, P.encode_detach())

    def close(self, linger=1.0):
        """Push out what is queued (at most ``linger`` seconds) and close."""
        if self.closed:
            return
        self.closed = True
        try:
            if self.writer.pending:
                self.sock.settimeout(linger)
                while self.writer.pending:
                    self.writer.flush()
        except (OSError, socket.timeout):
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def call(self, name, args=None, timeout=10.0):
        """Blocking COMMAND and its REPLY (CLI use, before the app runs or
        on a control connection). Returns the result; raises
        ``CommandFailed`` for an error reply, ``ServerGone`` otherwise."""
        box = []
        req = self.command(name, args, lambda ok, result: box.append((ok, result)))
        sock = self.sock
        sock.settimeout(timeout)
        try:
            while self.writer.pending:
                self.writer.flush()
            while not box:
                for mtype, payload in self.reader.read():
                    if mtype == P.REPLY:
                        self.reply(payload)
                    elif mtype == P.ERROR:
                        code, message, _d = P.decode_error(payload)
                        raise ServerGone("server: %s" % message)
                    if box:
                        break
                if not box and self.reader.eof:
                    raise ServerGone("the server closed the connection")
        except socket.timeout:
            self.replies.pop(req, None)
            raise ServerGone("the server did not answer %s within %g s" % (name, timeout)) from None
        finally:
            try:
                sock.setblocking(False)
            except OSError:
                pass
        ok, result = box[0]
        if not ok:
            raise CommandFailed(name, result)
        return result


class CommandFailed(Exception):
    """A REPLY with status error: ``code`` and ``message`` from its result."""

    def __init__(self, name, result):
        self.name = name
        self.code = result.get("error", "failed")
        self.message = result.get("message") or self.code
        Exception.__init__(self, "%s: %s" % (name, self.message))
