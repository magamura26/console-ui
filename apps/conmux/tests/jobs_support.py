"""Test helpers for the job host (F2), Linux only.

    h = HostProc(env, "t")               # python3 -m conmux.jobhost on a socketpair
    jid = h.start("copy", [src], dst)    # -> job id
    s = h.wait_state(jid, "done")        # the job's summary
    h.close()                            # quit (or SIGKILL), wait for the pid

    c = JobClient(srv.socket)            # a RawClient that offers CAP_JOBS
    c.hello()
    ok, res = c.job(proto.JR_START, {...})

Everything waits on a selector with a deadline; nothing sleeps. Only pids
a test started (or that a host it started reported) are signalled.
"""
import hashlib
import os
import select
import signal
import socket
import stat
import subprocess
import sys
import time

from tests import support

if support.LINUX:
    from conmux import jobhost, proto


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def tree_state(root, content=True):
    """``{relative path bytes: description}`` of a tree: type, mode, size,
    mtime (ns), link target, sha256, xattrs (user.*)."""
    out = {}
    broot = os.fsencode(root)
    for d, dirs, files in os.walk(broot):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, broot)
            st = os.lstat(p)
            desc = {"mode": st.st_mode}
            if stat.S_ISLNK(st.st_mode):
                desc["link"] = os.readlink(p)
            elif stat.S_ISREG(st.st_mode):
                desc["size"] = st.st_size
                desc["mtime"] = st.st_mtime_ns
                if content:
                    desc["sha"] = sha256(p)
                try:
                    desc["xattr"] = sorted((x, os.getxattr(p, x)) for x in os.listxattr(p))
                except OSError:
                    pass
            elif stat.S_ISDIR(st.st_mode):
                desc["mtime"] = st.st_mtime_ns
            out[rel] = desc
    return out


def pause(secs):
    r, w = os.pipe()
    try:
        select.select([r], [], [], secs)
    finally:
        os.close(r)
        os.close(w)


class HostConn(object):
    """The controller side of the host protocol, on a blocking socket with
    a selector for waits."""

    def __init__(self, sock, timeout=support.TIMEOUT):
        self.sock = sock
        self.sock.setblocking(False)
        self.timeout = timeout
        self.reader = proto.Reader(sock, accept=jobhost.HOST_TYPES)
        self.writer = proto.Writer(sock)
        self.hello = None
        self.replies = {}
        self.events = []
        self.states = {}                # job -> last summary
        self.questions = {}             # (job, qid) -> question event
        self._req = 0
        self.eof = False

    def send(self, mtype, obj):
        self.writer.send(mtype, jobhost.hdump(obj))
        deadline = time.monotonic() + self.timeout
        while self.writer.pending:
            select.select([], [self.sock], [], max(0, deadline - time.monotonic()))
            self.writer.flush()

    def pump(self, timeout):
        if self.eof:
            return False
        r, _w, _x = select.select([self.sock], [], [], timeout)
        if not r:
            return True
        try:
            for mtype, payload in self.reader.read():
                obj = jobhost.hload(payload)
                if mtype == jobhost.H_HELLO:
                    self.hello = obj
                elif mtype == jobhost.H_REPLY:
                    self.replies[obj["req"]] = (obj["ok"], obj["result"])
                elif mtype == jobhost.H_EVENT:
                    self.events.append(obj)
                    k = obj.get("kind")
                    if k == "state":
                        self.states[obj["job"]] = obj
                    elif k == "progress":
                        s = self.states.setdefault(obj["job"], {})
                        s.update(obj)
                    elif k == "question":
                        self.questions[(obj["job"], obj["question"])] = obj
                    elif k == "answered":
                        self.questions.pop((obj["job"], obj["question"]), None)
        except (ConnectionError, proto.ProtocolError):
            self.eof = True
            return False
        if self.reader.eof:
            self.eof = True
            return False
        return True

    def wait(self, pred, timeout=None, what="condition"):
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while not pred():
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out waiting for %s" % what)
            if not self.pump(left) and not pred():
                raise AssertionError("host connection closed waiting for %s" % what)
        return True

    def do_hello(self):
        self.send(jobhost.H_HELLO, {"version": 1})
        self.wait(lambda: self.hello is not None, what="host HELLO")
        return self.hello

    def request(self, op, **kw):
        self._req += 1
        req = self._req
        kw["op"] = op
        kw["req"] = req
        self.send(jobhost.H_REQ, kw)
        self.wait(lambda: req in self.replies, what="reply to %s" % op)
        return self.replies.pop(req)

    def must(self, op, **kw):
        ok, res = self.request(op, **kw)
        if not ok:
            raise AssertionError("%s failed: %r" % (op, res))
        return res

    def start(self, op, sources=(), target=None, **options):
        spec = {"op": op, "sources": [os.fsdecode(s) for s in sources], "options": options}
        if target is not None:
            spec["target"] = os.fsdecode(target)
        return self.must("start", spec=spec)["job"]

    def wait_state(self, jid, *states, **kw):
        self.wait(lambda: self.states.get(jid, {}).get("state") in states,
                  kw.get("timeout"), what="job %s in %s (now %r)" % (
                      jid, states, self.states.get(jid, {}).get("state")))
        return self.states[jid]

    def file_events(self, jid):
        return [e for e in self.events if e.get("kind") == "file" and e.get("job") == jid]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class HostProc(HostConn):
    """``python3 -m conmux.jobhost --name NAME --fd N`` started by the test
    on a socketpair, as the server would."""

    def __init__(self, env, name="t", extra_env=None, listen=True, hello=True):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.log_path = os.path.join(env.root, "jobhost-%s.log" % name)
        log = open(self.log_path, "ab")
        argv = [sys.executable, "-m", "conmux.jobhost", "--name", name, "--fd", str(b.fileno())]
        if not listen:
            argv.append("--no-listen")
        try:
            self.proc = subprocess.Popen(argv, pass_fds=(b.fileno(),), start_new_session=True,
                                         env=support.child_env(env, **(extra_env or {})),
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                         cwd=env.root)
        finally:
            log.close()
            b.close()
        self.pid = self.proc.pid
        HostConn.__init__(self, a)
        if hello:
            self.do_hello()

    def log(self):
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def kill(self):
        if self.proc.poll() is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.proc.wait()
        HostConn.close(self)

    def close(self):
        """Ask the host to quit when idle; SIGKILL when it does not."""
        if self.proc.poll() is None and not self.eof:
            try:
                self.request("quit")
            except (AssertionError, OSError):
                pass
        HostConn.close(self)
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.kill()


class JobClient(support.RawClient):
    """A RawClient that offers CAP_JOBS and collects JOB_RESULT/JOB_EVENT."""

    def __init__(self, path, timeout=support.TIMEOUT, connect=True):
        support.RawClient.__init__(self, path, timeout, connect)
        self.job_results = {}
        self.job_events = []
        self.job_states = {}

    def hello(self, size=(80, 25), session=None, mode="control", readonly=False, caps=None,
              **info):
        d = {"client": "test-jobs", "mode": mode, "readonly": readonly}
        if size is not None:
            d["size"] = list(size)
        d.update(info)
        self.send(proto.HELLO, proto.encode_hello(
            d, caps=proto.CAP_JOBS | proto.CAP_FS if caps is None else caps))
        self.wait(lambda: self.welcome is not None or self.error is not None, what="WELCOME")
        if self.error is not None:
            raise support.Refused(self.error)
        return self.welcome

    def _handle(self, mtype, payload):
        if mtype == proto.WELCOME:
            v, codec, caps, info = proto.check_welcome(mtype, payload)
            self.welcome = info
            self.welcome_caps = caps
        elif mtype == proto.JOB_RESULT:
            req, ok, res = proto.decode_job_result(payload)
            self.job_results[req] = (ok, res)
        elif mtype == proto.JOB_EVENT:
            kind, body = proto.decode_job_event(payload)
            self.job_events.append((kind, body))
            if kind == proto.JE_STATE:
                self.job_states[body["job"]] = body
        else:
            support.RawClient._handle(self, mtype, payload)

    def job(self, op, body=None, timeout=None):
        self._req += 1
        req = self._req
        self.send(proto.JOB_REQ, proto.encode_job_req(req, op, body or {}))
        self.wait(lambda: req in self.job_results, timeout, what="JOB_RESULT %d" % req)
        return self.job_results.pop(req)

    def wait_job(self, jid, *states, **kw):
        self.wait(lambda: self.job_states.get(jid, {}).get("state") in states,
                  kw.get("timeout"), what="job %s in %s" % (jid, states))
        return self.job_states[jid]
