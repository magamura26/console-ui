"""The server's side of the job host (F2): routes the JOB_* messages of
clients that agreed on ``CAP_JOBS`` to the job host process
(``conmux.jobhost``) and its events back to the clients that watch.

A server connects at start to ``<runtime dir>/<name>.jobs.sock`` when a
host of this server name still runs (its server crashed or was restarted)
and starts one at start only when unfinished journals wait for it (F6.2,
``conmux.jobs_restore``); otherwise the host is started on first use: the
first JOB_REQ (or ``job-status {start: true}``) connects to that socket,
else spawns one: a socketpair and ``subprocess`` (fork + exec, safe beside
the server's worker threads) of ``python3 -m conmux.jobhost --name NAME
--fd N`` in a new session, so it outlives the server. The host's exit is
noticed through a pidfd on the loop (no SIGCHLD dependency). ``conmux
upgrade`` keeps the connection (F6.3: ``export`` / ``adopt``).

A host that goes while the server runs (killed, crashed) is started again
``RESPAWN_DELAY`` seconds later when unfinished journals wait, so its
persistent jobs resume by themselves as after a server restart (F8.1);
at most ``RESPAWN_MAX`` times in a row, the count starting again once a
host has lived ``RESPAWN_RESET`` seconds (a host that dies at once is not
started for ever). One timer, armed only while that wait lasts.

Rights: a read-only client may LIST and WATCH; START, CONTROL and ANSWER
are answered with error ``read-only``. "Attached" for a job's policy
(F2.3) is the number of watching clients that are not read-only; the host
is told whenever it changes.

Standard library only; nothing here touches the file system on the loop
thread.
"""
import os
import socket
import subprocess
import sys
import time

from conmux import jobhost
from conmux import proto

__all__ = ["JobService"]

#: progress events are dropped for a client with this much output queued
#: (they are snapshots: the next one carries the news)
PROGRESS_QUEUE_LIMIT = 256 << 10
#: a host that went is started again after this many seconds when
#: unfinished journals wait, at most RESPAWN_MAX times in a row; the count
#: starts again once a host lived RESPAWN_RESET seconds
RESPAWN_DELAY = 0.5
RESPAWN_MAX = 3
RESPAWN_RESET = 60.0

_EVENT_KINDS = {"progress": proto.JE_PROGRESS, "state": proto.JE_STATE,
                "question": proto.JE_QUESTION, "answered": proto.JE_ANSWERED,
                "file": proto.JE_FILE, "host": proto.JE_HOST}
_HOST_OPS = {proto.JR_START: "start", proto.JR_LIST: "list", proto.JR_CONTROL: "control",
             proto.JR_ANSWER: "answer"}
_WRITE_OPS = frozenset((proto.JR_START, proto.JR_CONTROL, proto.JR_ANSWER))


class _HostConn(object):
    def __init__(self, sock, proc=None):
        self.sock = sock
        sock.setblocking(False)
        self.fd = sock.fileno()
        self.reader = proto.Reader(sock, accept=jobhost.HOST_TYPES)
        self.writer = proto.Writer(sock)
        self.proc = proc
        self.pidfd = -1
        self.pid = proc.pid if proc is not None else None
        self.hello = None
        self.spawned = proc is not None
        self.up_at = None               # monotonic time of its HELLO


class _ToClient(object):
    """A host answer that goes to a client's request (a plain object, so
    that an upgrade can hand it on as ``(client id, req)``)."""

    __slots__ = ("svc", "c", "req")

    def __init__(self, svc, c, req):
        self.svc, self.c, self.req = svc, c, req

    def __call__(self, ok, res):
        self.svc._result(self.c, self.req, ok, res)


class _Watch(_ToClient):
    """The answer to a JR_WATCH: the client also gets the open questions
    (F6.3: a question that was pending when the server went is asked
    again)."""

    __slots__ = ()

    def __call__(self, ok, res):
        self.svc._result(self.c, self.req, ok, res)
        if ok and self.c in self.svc.watchers:
            for j in res.get("jobs") or ():
                for q in j.get("questions") or ():
                    self.svc.srv.send(self.c, proto.JOB_EVENT,
                                      proto.encode_job_event(proto.JE_QUESTION, q))


def _ignore(ok, res):
    """The answer to a request a server before an upgrade made for itself."""


def _pythonpath():
    here = os.path.dirname(os.path.dirname(os.path.abspath(jobhost.__file__)))
    dirs = [here]
    old = os.environ.get("PYTHONPATH")
    if old:
        dirs.extend(d for d in old.split(os.pathsep) if d and d != here)
    return os.pathsep.join(dirs)


class JobService(object):
    """The JOB_* messages of one server (``core.Server`` creates it)."""

    def __init__(self, srv):
        self.srv = srv
        self.loop = srv.loop
        self.name = srv.name
        self.host = None
        self.watchers = set()
        self.pending = {}               # host req -> fn(ok, result)
        self.queue = []                 # requests waiting for the host's HELLO
        self._req = 0
        self.attached_sent = None
        self.spawns = 0
        self.reconnects = 0
        self.respawns = 0               # hosts started again in a row after one went
        self.respawn_timer = None
        self.last_error = None
        #: F6.2 / F6.3 (``conmux.jobs_restore``): fn(spec) -> spec of a START
        #: (raises ValueError), fns(hello) when a host says hello, fns(kind,
        #: body) for every event of the host (watched or not)
        self.spec_hook = None
        self.on_hello = []
        self.on_event = []
        self.events = 0                 # events received from the host
        srv.msg_handlers[proto.JOB_REQ] = self.on_message
        srv.on_client_gone.append(self.client_gone)
        srv.commands["job-status"] = self.cmd_status

    # ---- clients ----------------------------------------------------------------
    def on_message(self, c, mtype, payload):
        if not c.caps & proto.CAP_JOBS:
            self.srv.close_client(c, proto.E_PROTOCOL, "JOB_REQ without CAP_JOBS")
            return
        req, op, body = proto.decode_job_req(payload)
        if op in _WRITE_OPS and c.readonly:
            self._result(c, req, False, {"error": "read-only", "message": "read-only client"})
            return
        if op == proto.JR_WATCH:
            on = body.get("on", True)
            if not isinstance(on, bool):
                self._result(c, req, False, {"error": "bad-args", "message": "on must be a bool"})
                return
            if on:
                self.watchers.add(c)
            else:
                self.watchers.discard(c)
            self._attached()
            self.call({"op": "list"}, _Watch(self, c, req) if on else _ToClient(self, c, req))
            return
        obj = dict(body)
        obj["op"] = _HOST_OPS[op]
        if op == proto.JR_START:
            spec = body
            if self.spec_hook is not None:
                try:
                    spec = self.spec_hook(body)
                except ValueError as e:
                    self._result(c, req, False, {"error": "bad-args", "message": str(e)})
                    return
            obj = {"op": "start", "spec": spec}
        self.call(obj, _ToClient(self, c, req))

    def _result(self, c, req, ok, res):
        if self.srv.clients.get(c.fd) is c:
            self.srv.send(c, proto.JOB_RESULT, proto.encode_job_result(req, ok, res))

    def client_gone(self, c):
        if c in self.watchers:
            self.watchers.discard(c)
            self._attached()

    def _attached(self):
        n = sum(1 for c in self.watchers if not c.readonly)
        if n != self.attached_sent and self.host is not None and self.host.hello:
            self.attached_sent = n
            self._send({"op": "attached", "n": n})

    def cmd_status(self, c, args):
        """``job-status {start?}`` -> the host's status (``pid``,
        ``rss_kb``, ``modules``, ``jobs`` ...) plus ``connected``,
        ``watchers``, ``spawns``, ``reconnects``; without a host and
        without ``start: true`` just ``{connected: false}``."""
        from conmux.commands import Deferred
        mine = {"connected": self.host is not None and bool(self.host.hello),
                "watchers": len(self.watchers), "spawns": self.spawns,
                "reconnects": self.reconnects, "respawns": self.respawns,
                "last_error": self.last_error, "events_in": self.events}
        if self.host is None and not args.get("start"):
            return mine
        d = Deferred()

        def done(ok, res):
            if ok:
                out = dict(res)
                out.update(mine)
                out["connected"] = True
                d.done(out)
            else:
                d.fail(res.get("error", "failed"), res.get("message", ""))
        self.call({"op": "status"}, done)
        return d

    # ---- the host ---------------------------------------------------------------
    def call(self, obj, fn):
        """Send request ``obj`` to the host (started or reconnected first
        when needed); ``fn(ok, result)`` runs with its answer."""
        if self.host is None:
            try:
                self._connect()
            except OSError as e:
                self.last_error = str(e)
                fn(False, {"error": "no-host", "message": "cannot start the job host: %s" % e})
                return
        self._req += 1
        obj = dict(obj)
        obj["req"] = self._req
        self.pending[self._req] = fn
        if self.host.hello:
            self._send(obj)
        else:
            self.queue.append(obj)

    def _connect(self):
        sock = None
        try:
            path = jobhost.socket_path(self.name)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(path)
                sock = s
            except OSError:
                s.close()
        except Exception:  # noqa: BLE001 - no runtime dir: spawn
            sock = None
        if sock is not None:
            self.reconnects += 1
            h = _HostConn(sock)
        else:
            h = self._spawn()
        self._link(h)

    def _link(self, h):
        self.host = h
        self.attached_sent = None
        self.loop.add_reader(h.fd, self._readable)
        self._send({"version": jobhost.HOST_VERSION, "server_pid": os.getpid()}, jobhost.H_HELLO)

    def connect_at_start(self, spawn=False):
        """F6.2: at server start, connect to the host of this server name
        when one runs (its socket answers); with ``spawn``, start one when
        none runs (unfinished journals wait for it). True when linked."""
        if self.host is not None:
            return True
        sock = None
        try:
            path = jobhost.socket_path(self.name)
            if os.path.lexists(path):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    s.connect(path)
                    sock = s
                except OSError:
                    s.close()
        except Exception:  # noqa: BLE001 - no runtime dir
            sock = None
        if sock is None and not spawn:
            return False
        try:
            if sock is not None:
                self.reconnects += 1
                h = _HostConn(sock)
            else:
                h = self._spawn()
        except OSError as e:
            self.last_error = str(e)
            return False
        self._link(h)
        return True

    # ---- upgrade (F6.3) ---------------------------------------------------------
    def export(self):
        """The link to the job host as plain data for ``conmux upgrade``: the
        socket's fd stays open across the exec (the caller makes it
        inheritable for that one ``execve``), with the bytes read and not
        yet parsed, the bytes not yet sent, the requests waiting for an
        answer (those of clients as ``(client id, req)``) and the watchers.
        The host sees nothing happen: no event is lost, it waits in the
        socket for the new process. None when there is no link."""
        h = self.host
        if h is None:
            return None
        pending = {}
        for req, fn in list(self.pending.items()):
            if isinstance(fn, _ToClient):
                pending[req] = [type(fn) is _Watch, fn.c.id, fn.req]
            elif getattr(fn, "internal", False):
                pending[req] = None             # the new process ignores the answer
            else:
                del self.pending[req]
                fn(False, {"error": "host-gone", "message": "the server is being upgraded"})
        from conmux import handover
        return {"fd": h.fd, "pid": h.pid, "spawned": h.spawned, "hello": h.hello,
                "unparsed": h.reader.unparsed(), "out": handover.writer_pending(h.writer),
                "pending": pending, "queue": list(self.queue), "req": self._req,
                "attached": self.attached_sent, "watchers": [c.id for c in self.watchers],
                "spawns": self.spawns, "reconnects": self.reconnects, "events": self.events}

    def adopt(self, st, clients):
        """The new process after an upgrade takes the link of ``export``
        over (``clients``: id -> Client, already adopted)."""
        fd = st["fd"]
        os.set_inheritable(fd, False)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=fd)
        h = _HostConn(sock)
        h.pid = st["pid"]
        h.spawned = st["spawned"]
        h.hello = st["hello"]
        if st["unparsed"]:
            h.reader.feed(st["unparsed"])
        if st["out"]:
            h.writer._queue([st["out"]], 0)
        self.host = h
        self._req = st["req"]
        self.queue = list(st["queue"])
        self.attached_sent = st["attached"]
        self.spawns = st.get("spawns", 0)
        self.reconnects = st.get("reconnects", 0)
        self.events = st.get("events", 0)
        for req, d in st["pending"].items():
            c = clients.get(d[1]) if d is not None else None
            if c is None:
                self.pending[req] = _ignore
            else:
                self.pending[req] = (_Watch if d[0] else _ToClient)(self, c, d[2])
        for cid in st["watchers"]:
            c = clients.get(cid)
            if c is not None:
                self.watchers.add(c)
        self.loop.add_reader(h.fd, self._readable)
        if h.writer.pending:
            self.loop.add_writer(h.fd, self._writable)
        if h.spawned and h.pid:
            try:
                h.pidfd = os.pidfd_open(h.pid)
                self.loop.add_reader(h.pidfd, lambda h=h: self._reap(h))
            except (AttributeError, OSError):
                h.pidfd = -1
        self.loop.call_later(0, self._readable)     # frames that came with the state
        self._attached()

    def _spawn(self):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        env = dict(os.environ)
        env["PYTHONPATH"] = _pythonpath()
        env.pop("CONMUX_PANE", None)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "conmux.jobhost", "--name", self.name,
                 "--fd", str(b.fileno())],
                pass_fds=(b.fileno(),), start_new_session=True, close_fds=True, env=env,
                cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        except BaseException:
            a.close()
            b.close()
            raise
        b.close()
        self.spawns += 1
        h = _HostConn(a, proc)
        try:
            h.pidfd = os.pidfd_open(proc.pid)
            self.loop.add_reader(h.pidfd, lambda h=h: self._reap(h))
        except (AttributeError, OSError):
            h.pidfd = -1
        return h

    def _reap(self, h):
        """The host process ended: collect it (the pidfd became readable)."""
        if h.pidfd >= 0:
            self.loop.remove(h.pidfd)
            os.close(h.pidfd)
            h.pidfd = -1
        if h.proc is not None:
            h.proc.poll()
        elif h.spawned and h.pid:
            try:                        # our child from before an upgrade (no Popen here)
                os.waitpid(h.pid, os.WNOHANG)
            except ChildProcessError:
                pass

    def _send(self, obj, mtype=jobhost.H_REQ):
        h = self.host
        if h is None:
            return
        try:
            if not h.writer.send(mtype, jobhost.hdump(obj)):
                self.loop.add_writer(h.fd, self._writable)
        except OSError:
            self._lost("send failed")

    def _writable(self):
        h = self.host
        if h is None:
            return
        try:
            if h.writer.flush():
                self.loop.remove_writer(h.fd)
        except OSError:
            self._lost("send failed")

    def _readable(self):
        h = self.host
        if h is None:
            return
        try:
            for mtype, payload in h.reader.read():
                obj = jobhost.hload(payload)
                if mtype == jobhost.H_HELLO:
                    self._hello(h, obj)
                elif mtype == jobhost.H_REPLY:
                    fn = self.pending.pop(obj.get("req"), None)
                    if fn is not None:
                        fn(bool(obj.get("ok")), obj.get("result") or {})
                elif mtype == jobhost.H_EVENT:
                    self._event(obj)
                if self.host is not h:
                    return
        except (ValueError, OSError) as e:
            self._lost("bad message from the job host: %s" % e)
            return
        if h.reader.eof:
            self._lost("the job host closed the connection")

    def _hello(self, h, obj):
        if obj.get("error"):
            self._lost("job host: %s" % obj.get("message", obj["error"]), respawn=False)
            return
        h.hello = obj
        h.pid = obj.get("pid", h.pid)
        h.up_at = time.monotonic()
        q, self.queue = self.queue, []
        self._attached()
        for o in q:
            self._send(o)
        self._broadcast(proto.JE_HOST, {"state": "up", "pid": h.pid,
                                         "jobs": len(obj.get("jobs") or [])})
        for fn in list(self.on_hello):
            fn(obj)

    def _event(self, obj):
        kind = _EVENT_KINDS.get(obj.pop("kind", None))
        if kind is None:
            return
        self.events += 1
        self._broadcast(kind, obj)
        for fn in self.on_event:
            fn(kind, obj)

    def _broadcast(self, kind, body):
        if not self.watchers:
            return
        payload = proto.encode_job_event(kind, body)
        for c in list(self.watchers):
            if kind == proto.JE_PROGRESS and c.writer.queued > PROGRESS_QUEUE_LIMIT:
                continue
            self.srv.send(c, proto.JOB_EVENT, payload)

    def _lost(self, why, respawn=True):
        h = self.host
        if h is None:
            return
        self.host = None
        self.last_error = why
        self.loop.remove(h.fd)
        try:
            h.sock.close()
        except OSError:
            pass
        pending, self.pending = self.pending, {}
        self.queue = []
        for fn in pending.values():
            fn(False, {"error": "host-gone", "message": why})
        self._broadcast(proto.JE_HOST, {"state": "gone", "pid": h.pid, "message": why})
        if respawn:
            self._respawn_later(h)

    # ---- a host that went (F8.1) ---------------------------------------------------
    def _respawn_later(self, h):
        """Start a host again soon when unfinished journals wait (its
        persistent jobs then resume as after a server restart)."""
        if h.up_at is not None and time.monotonic() - h.up_at >= RESPAWN_RESET:
            self.respawns = 0
        sd = self.srv.state_dir
        if self.respawn_timer is not None or sd is None or self.respawns >= RESPAWN_MAX:
            return
        from conmux.jobs_restore import has_unfinished
        if not has_unfinished(sd):
            return
        self.respawn_timer = self.loop.call_later(RESPAWN_DELAY, self._respawn)

    def _respawn(self):
        self.respawn_timer = None
        if self.host is not None:
            return                      # a client's request started one meanwhile
        self.respawns += 1
        if not self.connect_at_start(spawn=True):
            self.srv.log_error("jobs: cannot start the job host again: %s" % self.last_error)
