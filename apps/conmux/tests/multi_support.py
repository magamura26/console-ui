"""Helpers for the multi-client and security tests (Linux only).

    class T(MultiTest):                  # a real foreground server per test
        def test_x(self):
            a = self.raw((100, 31))          # support.RawClient, attached
            p = self.new(a, ["cat"])
            app = self.app((80, 25))         # the real ClientApp, headless
            self.wait_app(app, lambda: p in app.sources)
            k = self.proc((60, 21), readonly=True)   # a client in another process
            k.call({"op": "wait_text", "pane": p, "needle": "x"})
            k.kill()                         # SIGKILL

Every process is stopped in cleanup (only the pids started here). Waits go
through ``select`` with a deadline; nothing sleeps.
"""
import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import proto

TIMEOUT = 20.0


def pane_lines(mirror, full=False):
    """A cellcodec mirror's rows as text, trailing blanks cut: cut at the
    pane width, or with ``full`` the whole row (cells beyond the width a
    shrink kept included)."""
    n = None if full else mirror.cols
    return ["".join(r[0][:n]).rstrip() for r in mirror.rows]


@unittest.skipUnless(LINUX, "Linux only")
class MultiTest(unittest.TestCase):
    name = "m"

    def setUp(self):
        from tests.fake_server import isolate_env
        isolate_env(self)
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, self.name)
        self.addCleanup(self.srv.stop)

    # ---- clients ---------------------------------------------------------------------
    def raw(self, size=(80, 25), **kw):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(size=size, **kw)
        return c

    def new(self, c, command, **kw):
        return c.ok("new", spawn(self.env, command=command, **kw))["pane"]

    def app(self, size=(80, 25), session=None, readonly=False):
        """The real client app on a PipeTransport, attached to ``session``
        (None: the most recent one)."""
        from console_ui.transport import PipeTransport
        from conmux.client_app import STATUS_ROWS, ClientApp
        from conmux.client_conn import Connection
        app = ClientApp(transport=PipeTransport(size[0], size[1]), cfg={}, readonly=readonly)
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), session=session, readonly=readonly,
                       status_rows=STATUS_ROWS)
        app.conn = conn
        self.addCleanup(app.stop)
        app.start()
        return app

    def proc(self, size=(80, 25), **info):
        p = ClientProc(self.srv.socket, size, self.env, **info)
        self.addCleanup(p.close)
        return p

    # ---- waiting ---------------------------------------------------------------------
    def wait_app(self, app, pred, what="condition", timeout=TIMEOUT, others=()):
        """Run ``app``'s socket callback (and pump the RawClients in
        ``others``) until ``pred()``."""
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            if left <= 0:
                self.fail("timed out waiting for %s\nserver log:\n%s" % (what, self.srv.log()))
            if app.exit_message is not None:
                self.fail("the client ended waiting for %s: %s" % (what, app.exit_message))
            fds = [app.conn.sock] + [o.sock for o in others if not o.closed]
            select.select(fds, [], [], min(left, 0.2))
            app.on_readable()
            if not app.conn.closed and app.conn.pending:
                app.conn.flush()
            for o in others:
                o.pump(0)

    def app_lines(self, app, pane, full=False):
        src = app.sources.get(pane)
        if src is None or not src.mirror.valid:
            return None
        return pane_lines(src.mirror, full)

    def settle(self, c, pane):
        """Wait until RawClient ``c``'s mirror equals the server's screen."""
        def same():
            if pane not in c.mirrors:
                return False
            cap = c.ok("capture-pane", {"pane": pane})
            return c.text(pane) == cap["lines"] and list(c.mirrors[pane].cursor[:2]) == cap["cursor"]
        c.wait(same, what="mirror of pane %d" % pane)

    def round_trip(self, c):
        """One command answered: every event the server could see before
        it was sent has been handled (a later pass)."""
        c.ok("list-sessions")
        c.ok("list-sessions")

    def fds(self):
        """Sockets the server holds: the listener and one per client. Other
        fds are not per client: the flight recorder makes a pipe (once) and
        a ring memfd per pane at the first record, which can fall anywhere
        in a test."""
        d = "/proc/%d/fd" % self.srv.pid
        n = 0
        for name in os.listdir(d):
            try:
                target = os.readlink(os.path.join(d, name))
            except OSError:
                continue
            if target.startswith("socket:"):
                n += 1
        return n


# A client in its own process (so it can be killed with SIGKILL): a
# support.RawClient driven by JSON lines on stdin, answers on stdout.
CHILD = r"""
import json, os, select, sys
from tests import support
path, size, info = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
c = support.RawClient(path)
w = c.hello(size=size, **info)
out = sys.stdout
def say(obj):
    out.write(json.dumps(obj) + "\n"); out.flush()
say({"welcome": w, "pid": os.getpid()})
buf = b""
while True:
    r, _w, _x = select.select([0, c.sock], [], [])
    if c.sock in r:
        if not c.pump(0):
            say({"closed": True, "error": c.error}); break
    if 0 in r:
        d = os.read(0, 65536)
        if not d:
            break
        buf += d
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            m = json.loads(line)
            op = m["op"]
            if op == "text":
                say({"text": c.text(m["pane"]) if m["pane"] in c.mirrors else None})
            elif op == "key":
                say({"seq": c.key(m["pane"], m["key"])})
            elif op == "wait_text":
                c.wait_text(m["pane"], m["needle"]); say({"ok": True})
            elif op == "wait_lines":
                pn = m["pane"]
                c.wait(lambda: pn in c.mirrors and c.text(pn) == m["lines"], what="lines")
                say({"ok": True})
            elif op == "command":
                ok, res = c.command(m["name"], m.get("args") or {}); say({"ok": ok, "result": res})
"""


class ClientProc(object):
    def __init__(self, path, size, env, **info):
        self.proc = subprocess.Popen(
            [sys.executable, "-c", CHILD, path, json.dumps(list(size)), json.dumps(info)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=support.child_env(env), cwd=support.PKG)
        self.pid = self.proc.pid
        self._buf = b""
        first = self.read()
        self.welcome = first["welcome"]

    def read(self, timeout=TIMEOUT):
        end = time.monotonic() + timeout
        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise AssertionError("client process did not answer")
            d = os.read(fd, 65536)
            if not d:
                raise AssertionError("client process ended: %s" % self.proc.stderr.read().decode())
            self._buf += d
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def call(self, obj, timeout=TIMEOUT):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()
        return self.read(timeout)

    def kill(self):
        """SIGKILL, and wait until it is gone (its fds are closed then)."""
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(TIMEOUT)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(TIMEOUT)
        for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except OSError:
                pass


def run_for(secs, app, others=()):
    """Serve ``app`` and the RawClients in ``others`` for ``secs`` seconds."""
    end = time.monotonic() + secs
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        fds = [app.conn.sock] + [o.sock for o in others if not o.closed]
        select.select(fds, [], [], left)
        app.on_readable()
        for o in others:
            o.pump(0)


def clients(c, **args):
    """list-clients through RawClient ``c``, keyed by id."""
    return dict((o["id"], o) for o in c.ok("list-clients", args)["clients"])

