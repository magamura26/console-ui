"""X2.1: the daemon, locks, readiness, peer check, handshake, ls, kill-server."""
import os
import socket
import stat
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto


@unittest.skipUnless(LINUX, "Linux only")
class TestForeground(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.srv = support.ServerProc(self.env, "t")
        self.addCleanup(self.srv.stop)

    def client(self, **kw):
        c = support.RawClient(self.srv.socket, **kw)
        self.addCleanup(c.close)
        return c

    def test_runtime_dir_holds_socket_and_lock_only(self):
        rt = os.path.join(self.env.runtime, "conmux")
        self.assertEqual(sorted(os.listdir(rt)), ["t.lock", "t.sock"])
        self.assertEqual(stat.S_IMODE(os.lstat(rt).st_mode), 0o700)
        st = os.lstat(self.srv.socket)
        self.assertTrue(stat.S_ISSOCK(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        with open(os.path.join(rt, "t.lock")) as f:
            self.assertEqual(int(f.read()), self.srv.pid)

    def test_handshake(self):
        c = self.client()
        info = c.hello(mode="control")
        self.assertEqual(info["pid"], self.srv.pid)
        self.assertIsNone(info["session"])
        self.assertTrue(info["server"].startswith("conmux "))

    def test_version_mismatch_refused(self):
        c = self.client()
        c.send(proto.HELLO, proto.encode_hello({"mode": "control"}, vmin=7, vmax=9))
        c.wait(lambda: c.closed or c.error is not None)
        self.assertEqual(c.error[0], proto.E_VERSION)
        self.assertIn("7-9", c.error[1])

    def test_first_message_must_be_hello(self):
        c = self.client()
        c.send(proto.COMMAND, proto.encode_command(1, "ls"))
        c.wait(lambda: c.closed and c.error is not None)
        self.assertEqual(c.error[0], proto.E_PROTOCOL)

    def test_bad_frame_closes_that_connection_only(self):
        good = self.client()
        good.hello(mode="control")
        bad = self.client()
        bad.hello(mode="control")
        bad.sock.send(b"\x00\x00\x00\x02\x01")       # length over 16 MiB
        bad.wait(lambda: bad.closed, what="close")
        self.assertEqual(bad.error[0], proto.E_PROTOCOL)
        unknown = self.client()
        unknown.hello(mode="control")
        unknown.sock.send(proto.HEADER.pack(0, 0x33))  # unknown type
        unknown.wait(lambda: unknown.closed, what="close")
        ok, res = good.command("ls")
        self.assertTrue(ok)
        self.assertEqual(res, {"sessions": []})

    def test_unknown_command(self):
        c = self.client()
        c.hello(mode="control")
        ok, res = c.command("no-such-thing")
        self.assertFalse(ok)
        self.assertEqual(res["error"], "unknown-command")

    def test_second_server_refused(self):
        r = subprocess.run([sys.executable, "-m", "conmux.server", "--foreground", "--name", "t"],
                           env=support.child_env(self.env), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already running", r.stderr)
        self.assertTrue(self.srv.alive())

    def test_ls_and_kill_server_cli(self):
        env = support.child_env(self.env)
        r = subprocess.run([sys.executable, "-m", "conmux", "ls", "-L", "t"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, "no sessions\n"), r.stderr)
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-server", "-L", "t"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.srv.wait(), 0)
        self.assertFalse(os.path.exists(self.srv.socket))
        self.assertIn("stopped", self.srv.log())

    def test_sigterm_is_clean(self):
        c = self.client()
        c.hello(mode="control")
        self.assertEqual(self.srv.stop(), 0)
        self.assertFalse(os.path.exists(self.srv.socket))
        c.wait(lambda: c.closed)
        self.assertEqual(c.error[0], proto.E_SHUTDOWN)

    def test_idle_server_makes_no_wakeups(self):
        c = self.client()
        c.hello(mode="control")
        p1 = c.ok("stats")["passes"]
        t1 = support.proc_cpu_ticks(self.srv.pid)
        self.assertFalse(c.sel.select(2.0))          # nothing arrives
        p2 = c.ok("stats")
        t2 = support.proc_cpu_ticks(self.srv.pid)
        self.assertLessEqual(p2["passes"] - p1, 2)   # the stats command itself
        self.assertEqual(p2["timers"], 0)
        self.assertLessEqual(t2 - t1, 1)

    def test_server_imports_no_ui(self):
        code = ("import sys\n"
                "from conmux import server, core\n"
                "bad = [m for m in ('app', 'widgets', 'menus', 'forms', 'themes', 'i18n', "
                "'transport', 'keyboard') if 'console_ui.' + m in sys.modules]\n"
                "print(','.join(bad))\n")
        r = subprocess.run([sys.executable, "-c", code], env=support.child_env(self.env),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), r.stderr)
        # and at run time, in the live server
        with open("/proc/%d/maps" % self.srv.pid) as f:
            maps = f.read()
        self.assertNotIn("console_ui/app.py", maps)
        c = self.client()
        c.hello(mode="control")
        mods = c.ok("stats").get("ui_modules")
        self.assertEqual(mods, [])


@unittest.skipUnless(LINUX, "Linux only")
class TestInProcess(unittest.TestCase):
    """Server object driven by its loop in this process: the peer check and
    the handshake timeout."""

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        import io
        from unittest import mock
        self.log = io.StringIO()
        p = mock.patch("sys.stderr", self.log)
        p.start()
        self.addCleanup(p.stop)
        from conmux import core, paths
        self.core = core
        self.srv = core.Server("ip", paths.socket_path("ip"))
        self.srv.listen()
        self.addCleanup(self.srv._close_all)
        self.addCleanup(self._restore_signals)

    def _restore_signals(self):
        import signal
        for sig in (signal.SIGCHLD, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.default_int_handler)

    def spin(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        while not pred():
            self.assertLess(time.monotonic(), end, "timed out")
            self.srv.loop.run_once(0.05)

    def test_peer_of_another_uid_refused_before_any_read(self):
        self.srv.uid = os.getuid() + 1
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.connect(self.srv.sock_path)
        s.sendall(proto.pack(proto.HELLO, proto.encode_hello({"mode": "control"})))
        s.setblocking(False)
        got = []

        def closed():
            try:
                b = s.recv(4096)
            except BlockingIOError:
                return False
            except ConnectionResetError:     # closed with our HELLO unread
                return True
            got.append(b)
            return not b
        self.spin(closed)
        self.assertEqual(self.srv.clients, {})
        data = b"".join(got)
        if data:                             # the ERROR may be lost to the reset
            r = proto.Reader()
            r.feed(data)
            (mtype, payload), = list(r.messages())
            self.assertEqual(mtype, proto.ERROR)
            self.assertEqual(proto.decode_error(payload)[0], proto.E_DENIED)
        self.assertIn("refused connection", self.log.getvalue())

    def test_hello_timeout(self):
        self.core.HELLO_TIMEOUT, old = 0.1, self.core.HELLO_TIMEOUT
        self.addCleanup(setattr, self.core, "HELLO_TIMEOUT", old)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.connect(self.srv.sock_path)
        self.spin(lambda: len(self.srv.clients) == 1)
        self.spin(lambda: not self.srv.clients)


@unittest.skipUnless(LINUX, "Linux only")
class TestStart(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.addCleanup(self._kill_daemons)

    def _kill_daemons(self):
        support.kill_conmux(self.env.runtime)

    def run_py(self, code, **kw):
        return subprocess.Popen([sys.executable, "-c", code], env=support.child_env(self.env),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)

    def test_twenty_starters_one_server(self):
        code = "from conmux import server; print(server.start('s'))"
        procs = [self.run_py(code) for _ in range(20)]
        outs = [p.communicate(timeout=60) for p in procs]
        for p, (out, err) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, err)
        pids = support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime)
        self.assertEqual(len(pids), 1, pids)
        self.assertEqual(set(int(o.strip()) for o, _e in outs), set(pids))
        pid = pids[0]
        # a daemon: own session, not a child of any starter, log in the state dir
        self.assertNotEqual(os.getsid(pid), os.getsid(0))
        logp = os.path.join(self.env.statedir(), "s.log")
        self.assertEqual(stat.S_IMODE(os.lstat(logp).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(os.path.join(self.env.runtime, "conmux"))),
                         ["s.lock", "s.sock"])
        # idle: no CPU
        t1 = support.proc_cpu_ticks(pid)
        c = support.RawClient(self.env.socket("s"))
        self.addCleanup(c.close)
        c.hello(mode="control")
        c.sel.select(1.0)
        self.assertLessEqual(support.proc_cpu_ticks(pid) - t1, 2)
        c.close()
        r = subprocess.run([sys.executable, "-m", "conmux", "kill-server", "-L", "s"],
                           env=support.child_env(self.env), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.env.socket("s")))
        self.assertTrue(support.wait_exit(pid, 10))

    def test_stale_socket_removed(self):
        rt = os.path.join(self.env.runtime, "conmux")
        os.makedirs(rt, 0o700, exist_ok=True)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.env.socket("x"))
        s.close()                                   # a dead server's socket
        p = self.run_py("from conmux import server; print(server.start('x'))")
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        c = support.RawClient(self.env.socket("x"))
        self.addCleanup(c.close)
        self.assertEqual(c.hello(mode="control")["pid"], int(out))

    def test_ls_without_server_starts_nothing(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "ls", "-L", "none"],
                           env=support.child_env(self.env), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no server running", r.stderr)
        self.assertEqual(support.pids_with_env("XDG_RUNTIME_DIR", self.env.runtime), [])
        self.assertFalse(os.path.exists(self.env.socket("none")))


if __name__ == "__main__":
    unittest.main()
