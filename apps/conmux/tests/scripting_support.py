"""Helpers of the X7 tests: a real server, an attach client with a mirror, the
command line as a subprocess, a control-mode process read line by line.

Everything waits on ``select`` with a deadline; nothing sleeps.
"""
import json
import os
import select
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn  # noqa: F401

UI = ("app", "widgets", "menus", "forms", "themes", "i18n", "transport", "keyboard")


class Cli(object):
    """``python -m conmux ARGS`` against the test's private runtime dir."""

    def __init__(self, env, name):
        self.env = env
        self.name = name

    def run(self, *argv, **kw):
        inp = kw.pop("input", None)
        server = kw.pop("server", True)
        cmd = [sys.executable, "-m", "conmux"] + list(argv)
        if server:
            cmd += ["-L", self.name]
        return subprocess.run(cmd, env=support.child_env(self.env, **kw.pop("extra_env", {})),
                              input=inp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=kw.pop("timeout", 60), cwd=self.env.root)

    def json(self, *argv, **kw):
        r = self.run(*argv, **kw)
        if r.returncode != 0:
            raise AssertionError("conmux %s failed (%d): %s" % (" ".join(argv), r.returncode,
                                                                r.stderr.decode("utf-8", "replace")))
        return json.loads(r.stdout.decode("ascii"))


class LineProc(object):
    """A subprocess whose stdout is read line by line with a deadline."""

    def __init__(self, argv, env, cwd, timeout=20.0):
        self.timeout = timeout
        self.proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.fd = self.proc.stdout.fileno()
        self.buf = b""

    def send(self, obj_or_bytes):
        data = obj_or_bytes if isinstance(obj_or_bytes, bytes) else (
            json.dumps(obj_or_bytes) + "\n").encode()
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def line(self, timeout=None):
        """The next stdout line parsed as JSON; None at EOF."""
        end = time.monotonic() + (self.timeout if timeout is None else timeout)
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out waiting for a line (have %r)" % self.buf)
            if select.select([self.fd], [], [], left)[0]:
                data = os.read(self.fd, 65536)
                if not data:
                    if self.buf:
                        raise AssertionError("EOF inside a line: %r" % self.buf)
                    return None
                self.buf += data
        raw, self.buf = self.buf.split(b"\n", 1)
        return json.loads(raw.decode("ascii"))

    def until(self, pred, timeout=None):
        """Lines until ``pred(obj)``; that object (others are kept in
        ``skipped``)."""
        self.skipped = []
        while True:
            obj = self.line(timeout)
            if obj is None:
                raise AssertionError("EOF; skipped %r" % self.skipped)
            if pred(obj):
                return obj
            self.skipped.append(obj)

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()


class ServerBase(unittest.TestCase):
    """A server, an attach client ``a`` with one pane running ``sh``."""

    name = "x"
    command = ["sh"]
    server_env = None
    size = (80, 25)

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, self.name, extra_env=self.server_env)
        self.addCleanup(self.srv.stop)
        self.cli = Cli(self.env, self.name)
        self.a = support.RawClient(self.srv.socket)
        self.addCleanup(self.a.close)
        self.a.hello(size=self.size, new=True)
        res = self.a.ok("new", spawn(self.env, command=self.command))
        self.pane = res["pane"]
        self.session = res["session"]
        self.a.wait(lambda: self.a.layout is not None and self.pane in self.a.mirrors,
                    what="first frame")

    def client(self, **kw):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        kw.setdefault("mode", "control")
        kw.setdefault("size", None)
        c.hello(**kw)
        return c

    def keys(self, *words, **kw):
        """send-keys to the pane through the command, waiting for nothing."""
        args = {"pane": kw.pop("pane", self.pane), "args": list(words)}
        args.update(kw)
        return self.a.ok("send-keys", args)

    def sh(self, line, needle=None, pane=None):
        """Type a shell line and, when ``needle`` is given, wait until it
        shows on the pane."""
        pane = self.pane if pane is None else pane
        self.keys(line, "ENTER", pane=pane)
        if needle is not None:
            self.a.wait_text(pane, needle)

    def capture(self, **args):
        args.setdefault("pane", self.pane)
        return self.a.ok("capture-pane", args)

    def new_pane(self, command=None, wait=True):
        res = self.a.ok("split", spawn(self.env, command=command or ["sh"], pane=self.pane))
        if wait:
            self.a.wait(lambda: res["pane"] in self.a.mirrors, what="split frame")
        return res["pane"]


def real_client(test, cols=110, rows=32, name="t", command=("sh",)):
    """``(app, srv, env)``: the real client app (headless, ``PipeTransport``,
    its socket on the app's loop) attached to a real server through ``new``,
    waited for until the first pane has a frame. For overlay tests."""
    from tests.fake_server import isolate_env
    from console_ui.transport import PipeTransport
    from conmux.client_app import STATUS_ROWS, ClientApp
    from conmux.client_conn import Connection
    isolate_env(test)
    env = support.TempEnv()
    test.addCleanup(env.close)
    srv = support.ServerProc(env, name)
    test.addCleanup(srv.stop)
    app = ClientApp(transport=PipeTransport(cols, rows), cfg={})
    conn = Connection.connect(srv.socket)
    conn.handshake(size=app.client_size(), session=None, new=True, status_rows=STATUS_ROWS)
    app.conn = conn
    app.startup = ("new", spawn(env, name="work", command=list(command)))
    test.addCleanup(app.stop)
    app.start()
    end = time.monotonic() + 15
    while not (app.layout is not None and app.active_pane in app.sources
               and app.sources[app.active_pane].mirror.valid):
        test.assertLess(time.monotonic(), end, "no first frame")
        select.select([conn.sock], [], [], 0.5)
        app.on_readable()
    return app, srv, env
