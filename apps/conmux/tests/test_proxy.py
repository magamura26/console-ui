"""X7.13: ``conmux proxy``, the remote half of ``attach --ssh``, on its own.

A stand-in server (a listening Unix socket this test holds) and the real
proxy as a subprocess with pipes for standard input and output: bytes cross
in both directions unchanged (a 16 MiB frame, split at odd boundaries),
both ends of EOF, a server that is not there, a standard output that carries
protocol bytes and nothing else, no UI module loaded, no CPU while idle, and
the server's same-uid check holding for a connection made through the proxy.

Every wait is a ``select`` with a deadline; nothing sleeps.
"""
import errno
import hashlib
import os
import random
import select
import selectors
import socket
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

TIMEOUT = 60.0


class Harness(object):
    """A listening socket at the path ``conmux proxy -L NAME`` connects to."""

    def __init__(self, test, name="px"):
        self.env = support.TempEnv()
        test.addCleanup(self.env.close)
        self.env.apply()
        test.addCleanup(self.env.restore)
        from conmux import paths
        self.path = paths.socket_path(name)
        self.name = name
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.path)
        self.listener.listen(4)
        test.addCleanup(self.listener.close)
        self.test = test

    def proxy(self, *extra, **kw):
        args = [sys.executable, "-m", "conmux", "proxy", "-L", self.name] + list(extra)
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=support.child_env(self.env), cwd=self.env.root, bufsize=0)
        self.test.addCleanup(self._stop, p)
        return p

    @staticmethod
    def _stop(p):
        if p.poll() is None:
            p.kill()
        p.wait()
        for f in (p.stdin, p.stdout, p.stderr):
            try:
                f.close()
            except OSError:
                pass

    def accept(self, timeout=20.0):
        r, _w, _x = select.select([self.listener], [], [], timeout)
        self.test.assertTrue(r, "the proxy did not connect")
        conn, _a = self.listener.accept()
        self.test.addCleanup(conn.close)
        return conn


def pieces(rng, total, limit=70001):
    """Odd sizes that add up to ``total``."""
    out = []
    left = total
    while left > 0:
        n = min(left, rng.randrange(1, limit, 2) if left > 1 else 1)
        out.append(n)
        left -= n
    return out


def exchange(proc, conn, up, down, rng, close_stdin=False, timeout=TIMEOUT):
    """Write ``up`` to the proxy's standard input and ``down`` to the socket,
    each in odd pieces, while reading both outputs; returns ``(what the
    socket received, what standard output carried)`` once both are complete."""
    sel = selectors.DefaultSelector()
    fin = proc.stdin.fileno()
    fout = proc.stdout.fileno()
    os.set_blocking(fin, False)
    os.set_blocking(fout, False)
    conn.setblocking(False)
    sel.register(conn, selectors.EVENT_READ | selectors.EVENT_WRITE, "sock")
    sel.register(fin, selectors.EVENT_WRITE, "in")
    sel.register(fout, selectors.EVENT_READ, "out")
    upv, downv = memoryview(up), memoryview(down)
    upos = dpos = 0
    up_pieces = pieces(rng, len(up))
    down_pieces = pieces(rng, len(down))
    ui = di = 0
    got_sock = bytearray()
    got_out = bytearray()
    end = time.monotonic() + timeout
    in_open = True
    while len(got_sock) < len(up) or len(got_out) < len(down) or upos < len(up) or dpos < len(down):
        left = end - time.monotonic()
        if left <= 0:
            raise AssertionError("exchange timed out: up %d/%d down %d/%d" % (
                len(got_sock), len(up), len(got_out), len(down)))
        for key, ev in sel.select(left):
            what = key.data
            if what == "in" and ev & selectors.EVENT_WRITE:
                if upos >= len(up):
                    sel.unregister(fin)
                    continue
                n = os.write(fin, upv[upos:upos + up_pieces[ui]])
                upos += n
                if n == up_pieces[ui]:
                    ui += 1
                else:
                    up_pieces[ui] -= n
                if upos >= len(up):
                    sel.unregister(fin)
                    if close_stdin:
                        proc.stdin.close()
                        in_open = False
            elif what == "out":
                d = os.read(fout, 1 << 20)
                if not d:
                    raise AssertionError("standard output ended early")
                got_out += d
            elif what == "sock":
                if ev & selectors.EVENT_READ:
                    try:
                        d = conn.recv(1 << 20)
                    except BlockingIOError:
                        d = None
                    if d == b"":
                        raise AssertionError("the proxy closed the socket early")
                    if d:
                        got_sock += d
                if ev & selectors.EVENT_WRITE:
                    if dpos >= len(down):
                        sel.modify(conn, selectors.EVENT_READ, "sock")
                        continue
                    try:
                        n = conn.send(downv[dpos:dpos + down_pieces[di]])
                    except BlockingIOError:
                        continue
                    dpos += n
                    if n == down_pieces[di]:
                        di += 1
                    else:
                        down_pieces[di] -= n
    sel.close()
    return bytes(got_sock), bytes(got_out), in_open


def read_all(fd, timeout=TIMEOUT):
    """Everything until EOF."""
    out = bytearray()
    end = time.monotonic() + timeout
    while True:
        left = end - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            raise AssertionError("no end of file within the time")
        d = os.read(fd, 1 << 20)
        if not d:
            return bytes(out)
        out += d


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestCopy(unittest.TestCase):
    def test_both_directions_equal_with_a_16_mib_frame(self):
        from conmux import proto
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        rng = random.Random(7)
        # a real maximal frame in each direction, then a few small ones
        up = (proto.pack(proto.INPUT, os.urandom(proto.MAX_PAYLOAD))
              + b"".join(proto.pack(proto.RESIZE, os.urandom(4)) for _ in range(50)))
        down = (proto.pack(proto.PANE_ROWS, os.urandom(proto.MAX_PAYLOAD))
                + b"".join(proto.pack(proto.BELL, os.urandom(4)) for _ in range(50)))
        self.assertGreater(len(up), 16 * 1024 * 1024)
        got_sock, got_out, _open = exchange(p, conn, up, down, rng)
        self.assertEqual(len(got_sock), len(up))
        self.assertEqual(len(got_out), len(down))
        self.assertEqual(hashlib.sha256(got_sock).digest(), hashlib.sha256(up).digest())
        self.assertEqual(hashlib.sha256(got_out).digest(), hashlib.sha256(down).digest())
        self.assertIsNone(p.poll())     # both ends still open: the proxy stays

    def test_every_byte_value_and_tiny_pieces(self):
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        data = bytes(range(256)) * 40
        got_sock, got_out, _o = exchange(p, conn, data, data[::-1], random.Random(3))
        self.assertEqual(got_sock, data)
        self.assertEqual(got_out, data[::-1])


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestEnds(unittest.TestCase):
    def test_stdin_eof_delivers_what_was_written_then_ends_both(self):
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        data = os.urandom(3 * 1024 * 1024 + 1)
        got_sock, _out, still = exchange(p, conn, data, b"", random.Random(1), close_stdin=True)
        self.assertEqual(got_sock, data)        # everything written before the EOF arrived
        self.assertFalse(still)
        conn.setblocking(True)
        conn.settimeout(20)
        self.assertEqual(conn.recv(10), b"")    # then the socket was closed
        self.assertEqual(p.wait(20), 0)
        self.assertEqual(p.stdout.read(), b"")
        self.assertEqual(p.stderr.read(), b"")

    def test_server_close_delivers_what_it_sent_then_ends(self):
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        data = os.urandom(200000)
        conn.settimeout(20)
        # the server sends and closes at once, before anything was read from the proxy
        conn.sendall(data)
        conn.close()
        got = read_all(p.stdout.fileno())
        self.assertEqual(got, data)
        self.assertEqual(p.wait(20), 0)

    def test_server_close_after_a_large_send(self):
        import threading
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        data = os.urandom(3 * 1024 * 1024 + 5)

        def serve():
            conn.sendall(data)
            conn.close()
        conn.settimeout(30)
        t = threading.Thread(target=serve)
        t.start()
        self.addCleanup(t.join)
        got = read_all(p.stdout.fileno())
        self.assertEqual(hashlib.sha256(got).digest(), hashlib.sha256(data).digest())
        self.assertEqual(p.wait(20), 0)

    def test_the_reader_of_standard_output_going_away_ends_the_proxy(self):
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        p.stdout.close()
        conn.settimeout(20)
        conn.sendall(b"x" * 100000)
        self.assertIn(p.wait(20), (0, 1))
        conn.settimeout(20)
        self.assertEqual(conn.recv(10), b"")

    def test_server_reset_ends_the_proxy(self):
        import struct
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()                            # RST
        self.assertEqual(p.wait(20), 0)

    def test_no_server_is_an_error_on_stderr_only(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        p = subprocess.run([sys.executable, "-m", "conmux", "proxy", "-L", "nothing"],
                           stdin=subprocess.DEVNULL, capture_output=True, env=support.child_env(env),
                           timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")
        self.assertIn(b"no server running", p.stderr)
        # and it started nothing
        self.assertFalse(os.path.exists(env.socket("nothing")))
        self.assertEqual(support.pids_with_env("XDG_RUNTIME_DIR", env.runtime), [])

    def test_a_bad_server_name_is_refused(self):
        p = subprocess.run([sys.executable, "-m", "conmux", "proxy", "-L", "a b;c"],
                           stdin=subprocess.DEVNULL, capture_output=True, env=support.child_env(),
                           timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, b"")

    def test_start_flag_starts_a_server_and_it_answers(self):
        from conmux import proto
        env = support.TempEnv()
        self.addCleanup(env.close)
        self.addCleanup(support.kill_conmux, env.runtime)
        p = subprocess.Popen([sys.executable, "-m", "conmux", "proxy", "-L", "st", "--start"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=support.child_env(env), cwd=env.root, bufsize=0)
        self.addCleanup(Harness._stop, p)
        p.stdin.write(proto.pack(proto.HELLO, proto.encode_hello({"mode": "control"})))
        r = proto.Reader(p.stdout.fileno(), accept=proto.SERVER_TYPES)
        end = time.monotonic() + 30
        first = None
        while first is None and time.monotonic() < end:
            select.select([p.stdout], [], [], 1.0)
            for mtype, payload in r.read():
                first = (mtype, bytes(payload))
                break
        self.assertIsNotNone(first)
        self.assertEqual(first[0], proto.WELCOME)
        p.stdin.close()
        self.assertEqual(p.wait(20), 0)


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestStdout(unittest.TestCase):
    def test_a_stray_print_goes_to_stderr(self):
        h = Harness(self)
        code = ("import sys\n"
                "from conmux import proxy\n"
                "def fake(r, w, s):\n"
                "    print('stray text')\n"
                "    sys.stdout.write('more')\n"
                "    return 0\n"
                "proxy.pump = fake\n"
                "sys.exit(proxy.run('%s'))\n" % h.name)
        p = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                           capture_output=True, env=support.child_env(h.env), timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, b"")
        self.assertIn(b"stray text", p.stderr)

    def test_no_ui_module_no_emulator_no_protocol_code(self):
        h = Harness(self)
        out = os.path.join(h.env.root, "modules.txt")
        code = ("import sys\n"
                "from conmux import cli\n"
                "st = cli.main(['proxy', '-L', '%s'])\n"
                "with open(%r, 'w') as f:\n"
                "    f.write('\\n'.join(sorted(m for m in sys.modules if m.split('.')[0] in "
                "('console_ui', 'conmux', 'ui'))))\n"
                "sys.exit(st)\n" % (h.name, out))
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=support.child_env(h.env), cwd=h.env.root)
        self.addCleanup(Harness._stop, p)
        h.accept()
        p.stdin.close()
        self.assertEqual(p.wait(30), 0)
        with open(out) as f:
            mods = f.read().split("\n")
        self.assertEqual(sorted(m for m in mods if m.startswith("console_ui")), [])
        allowed = {"conmux", "conmux.cli", "conmux.paths", "conmux.safe", "conmux.proxy"}
        self.assertEqual(set(mods) - allowed, set(), "unexpected modules loaded")
        self.assertIn("conmux.proxy", mods)

    def test_no_cpu_while_idle(self):
        h = Harness(self)
        p = h.proxy()
        conn = h.accept()
        conn.sendall(b"hello")                  # something moved once
        got = os.read(p.stdout.fileno(), 100)
        self.assertEqual(got, b"hello")
        p.stdin.write(b"back")
        self.assertEqual(conn.recv(100), b"back")
        before = support.proc_cpu_ticks(p.pid)
        select.select([], [], [], 2.0)          # two idle seconds
        after = support.proc_cpu_ticks(p.pid)
        self.assertEqual(after - before, 0, "the proxy used CPU while nothing moved")
        with open("/proc/%d/status" % p.pid) as f:
            self.assertIn("sleeping", [ln for ln in f.read().splitlines() if ln.startswith("State:")][0])


@unittest.skipUnless(LINUX, "conmux is Linux only")
class TestSameUid(unittest.TestCase):
    """The proxy is one more client of the server's socket, made by the
    logged-in user: the server's SO_PEERCRED check applies to it unchanged.
    A server that sees another uid (patched here, as in test_server_daemon)
    refuses it with ERROR denied before reading anything, and the proxy
    passes that on and ends."""

    def test_a_server_of_another_uid_refuses_the_proxy(self):
        import io
        from unittest import mock
        from conmux import core, paths, proto
        env = support.TempEnv()
        self.addCleanup(env.close)
        env.apply()
        self.addCleanup(env.restore)
        log = io.StringIO()
        patch = mock.patch("sys.stderr", log)
        patch.start()
        self.addCleanup(patch.stop)
        srv = core.Server("ip", paths.socket_path("ip"))
        srv.listen()
        self.addCleanup(srv._close_all)
        srv.uid = os.getuid() + 1
        p = subprocess.Popen([sys.executable, "-m", "conmux", "proxy", "-L", "ip"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=support.child_env(env), cwd=env.root, bufsize=0)
        self.addCleanup(Harness._stop, p)
        p.stdin.write(proto.pack(proto.HELLO, proto.encode_hello({"mode": "control"})))
        got = bytearray()
        end = time.monotonic() + 20
        fd = p.stdout.fileno()
        eof = False
        while not eof and time.monotonic() < end:
            srv.loop.run_once(0.05)
            if select.select([fd], [], [], 0)[0]:
                d = os.read(fd, 65536)
                if d:
                    got += d
                else:
                    eof = True
        self.assertTrue(eof, "the proxy kept the connection of a refused client")
        self.assertEqual(srv.clients, {})
        self.assertIn("refused connection", log.getvalue())
        if got:                                 # the ERROR may be lost to the reset
            r = proto.Reader()
            r.feed(bytes(got))
            (mtype, payload), = list(r.messages())
            self.assertEqual(mtype, proto.ERROR)
            self.assertEqual(proto.decode_error(payload)[0], proto.E_DENIED)
        self.assertEqual(p.wait(20), 0)


if __name__ == "__main__":
    unittest.main()
