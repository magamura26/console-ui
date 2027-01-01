"""PYTHONPATH of a pane: the user's own value, or none.

The server needs the folders of conmux and console_ui on its own
PYTHONPATH, because it execs itself and starts other Python processes.
That value is the server's business: a shell in a pane gets what the user
had when the server was started, before and after ``conmux upgrade``,
after a crash, and with or without the PTY host."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests import jobs_support, support
from tests.support import LINUX, PKG, ROOT, spawn

if LINUX:
    from conmux import proto, server

SHOW = ["sh", "-c", 'printf "<%s>\\n" "${PYTHONPATH-unset}"; env | grep -c PYTHONPATH=; exec cat']
#: starts the server the way the installed program does: the folders are on
#: sys.path, not in the environment
START = ("import sys; sys.path[:0] = %r\n"
         "from conmux import server\n"
         "%s\n"
         "print(server.start('pp'))\n")
#: what a server did that does not pass the user's value on
OLD = ("def old():\n"
       "    import os\n"
       "    env = dict(os.environ)\n"
       "    env['PYTHONPATH'] = server._pythonpath()\n"
       "    return env\n"
       "server.exec_env = old\n")


@unittest.skipUnless(LINUX, "Linux only")
class PanePythonPath(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)

    def environ(self, value, **extra):
        env = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home, LANG="C.UTF-8", **extra)
        env.pop("PYTHONPATH")
        if value is not None:
            env["PYTHONPATH"] = value
        return env

    def start(self, value, patch="", **extra):
        r = subprocess.run([sys.executable, "-c", START % ([ROOT, PKG], patch)],
                           env=self.environ(value, **extra), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.pid = int(r.stdout)

    def client(self):
        c = jobs_support.JobClient(self.env.socket("pp"), connect=False)
        self.addCleanup(c.close)
        c.sock.setblocking(True)
        c.sock.connect(c.path)
        c.sock.setblocking(False)
        c.hello(mode="attach", size=(200, 25))
        return c

    def client_or_none(self):
        try:
            return self.client()
        except OSError:
            return None

    def poll(self, ready, what):
        """Ask until ``ready()`` is true and return what it gave."""
        end = time.monotonic() + support.TIMEOUT
        while True:
            got = ready()
            if got:
                return got
            if time.monotonic() > end:
                self.fail("timed out waiting for %s" % what)
            jobs_support.pause(0.02)

    def conmux(self, *args):
        r = subprocess.run([sys.executable, "-m", "conmux"] + list(args) + ["-L", "pp"],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr)

    def stop(self):
        self.conmux("kill-server")
        self.poll(lambda: not self.env.pids(), "the end of the server")

    def upgrade(self):
        self.conmux("upgrade")

    def shows(self, c, value):
        """A new pane has ``value`` (None: no such variable), and no other
        variable of that name reaches it."""
        pane = c.ok("new", spawn(self.env, command=SHOW))["pane"]
        c.wait_text(pane, ">")
        c.wait(lambda: len([x for x in c.text(pane) if x]) >= 2, what="both lines")
        self.assertEqual([x for x in c.text(pane) if x],
                         ["<%s>" % ("unset" if value is None else value),
                          "0" if value is None else "1"])
        return pane

    def job(self, c):
        """A copy runs: the job host, started now, finds its code."""
        folder = tempfile.mkdtemp(dir=self.env.root)
        src = os.path.join(folder, "one")
        dst = os.path.join(folder, "copy")
        with open(src, "w") as f:
            f.write("x")
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [src], "target": dst})
        self.assertTrue(ok, res)
        self.poll(lambda: os.path.exists(dst), "the copy")

    def round_trip(self, value):
        self.start(value)
        c = self.client()
        kept = self.shows(c, value)
        for _i in range(2):
            self.upgrade()
            self.shows(c, value)
        self.job(c)
        self.assertIn(kept, [p["id"] for p in c.ok("stats")["panes"]])

    def test_none(self):
        self.round_trip(None)

    def test_the_users_own(self):
        self.round_trip("/some/where:rel")

    def test_empty(self):
        self.round_trip("")

    def test_the_folders_of_the_package_are_the_users_own_too(self):
        self.round_trip(os.pathsep.join([ROOT, PKG]))

    def test_without_the_pty_host(self):
        for value in (None, "/some/where"):
            with self.subTest(value=value):
                self.start(value, CONMUX_PTY_HOST="0")
                c = self.client()
                self.shows(c, value)
                self.job(c)
                self.stop()

    def test_after_a_crash(self):
        for value in (None, "/some/where"):
            with self.subTest(value=value):
                self.start(value)
                c = self.client()
                self.shows(c, value)
                os.kill(self.pid, signal.SIGKILL)
                self.poll(lambda: not c.pump(0), "the end of the connection")
                c = self.poll(self.client_or_none, "the new server")
                self.shows(c, value)
                self.upgrade()
                self.shows(c, value)
                self.stop()

    def test_a_server_that_did_not_record_the_value(self):
        for value in (None, "/some/where:rel"):
            with self.subTest(value=value):
                self.start(value, patch=OLD)
                c = self.client()
                self.shows(c, value)
                self.upgrade()
                self.shows(c, value)
                self.stop()


if __name__ == "__main__":
    unittest.main()
