"""Test hygiene: a test leaves no process behind (Linux only).

``TempEnv.close`` stops what still runs in its environment, hosts first, and
waits for it; ``ServerProc.stop`` stops a server the PTY host restarted
(X9.3) with the host; the module guard (``support.module_guard``) fails a
module that leaves a process running and names it, and never touches a
process of another test process."""
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from tests import jobs_support


def _restarted(env, name, old, timeout=support.TIMEOUT):
    """The server the PTY host started after ``old`` was killed."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = [p for p in support.server_pids(env.runtime, name) if p != old]
        if got:
            return got[0]
        support.wait_exit(old, 0.05)
    raise AssertionError("the PTY host started no new server")


@unittest.skipUnless(LINUX, "Linux only")
class Helpers(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)

    def crashed_server(self, name):
        """A server with a pane, killed with SIGKILL: its host restarted it.
        Returns (host, new server, pane pid)."""
        srv = support.ServerProc(self.env, name)
        self.addCleanup(srv.stop)
        c = support.RawClient(srv.socket)
        self.addCleanup(c.close)
        c.hello()
        pane = c.ok("new", spawn(self.env, command=["sleep", "300"]))["pane"]
        pid = [p["pid"] for p in c.ok("list-panes", {"all": True})["panes"] if p["id"] == pane][0]
        host = c.ok("pty-host")["pid"]
        os.kill(srv.pid, signal.SIGKILL)
        self.assertTrue(support.wait_exit(srv.pid, 10))
        return srv, host, _restarted(self.env, name, srv.pid), pid

    def test_env_close_stops_a_restarted_server_its_host_and_panes(self):
        _srv, host, new, pane = self.crashed_server("r")
        self.assertEqual(sorted(self.env.pids()), sorted([host, new, pane]))
        stopped = self.env.stop_processes()
        self.assertEqual(sorted(p for p, _cmd in stopped), sorted([host, new, pane]))
        for pid in (host, new, pane):
            self.assertFalse(support.alive(pid), pid)
        self.assertEqual(self.env.pids(), [])

    def test_server_stop_after_a_crash_stops_the_restarted_server_and_host(self):
        srv, host, new, pane = self.crashed_server("s")
        srv.stop()
        for pid in (host, new):
            self.assertFalse(support.alive(pid), pid)
        # the host hung up the pane when it quit (sleep dies of SIGHUP)
        self.assertTrue(support.wait_exit(pane, 10))
        self.assertEqual(self.env.pids(), [])

    def test_env_close_stops_a_job_host_that_runs_a_job_without_a_server(self):
        tree = os.path.join(self.env.root, "tree")
        src = os.path.join(tree, "src")
        dst = os.path.join(tree, "dst")
        for d in (tree, src, dst, os.path.join(dst, "src")):
            os.mkdir(d)
        for d in (src, os.path.join(dst, "src")):
            with open(os.path.join(d, "f"), "wb") as f:
                f.write(b"x")
        h = jobs_support.HostProc(self.env, "j")
        jid = h.start("copy", [src], dst)                   # asks: the target exists
        h.wait_state(jid, "waiting")
        h.sock.close()                                      # its controller goes, the job stays
        self.assertTrue(support.alive(h.pid))
        self.assertIn(h.pid, self.env.pids())
        self.env.stop_processes()
        self.assertEqual(h.proc.wait(10), -signal.SIGTERM)
        self.assertEqual(self.env.pids(), [])

    def test_kill_conmux_kills_hosts_servers_and_panes_of_the_dir(self):
        _srv, host, new, pane = self.crashed_server("k")
        killed = support.kill_conmux(self.env.runtime)
        self.assertEqual(sorted(p for p, _cmd in killed), sorted([host, new, pane]))
        self.assertEqual(self.env.pids(), [])


GUARDED = '''
import subprocess, unittest
from tests import support

class T(unittest.TestCase):
    def test_x(self):
        %s
'''

LEAKS = '''r = subprocess.run(["sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!"],
                           env=support.child_env(), stdout=subprocess.PIPE, check=True)
        child = subprocess.Popen(["sleep", "301"], env=support.child_env())
        with open("pids", "w") as f:
            f.write("%s %d" % (r.stdout.decode().strip(), child.pid))'''

CLEAN = '''p = subprocess.Popen(["sleep", "300"], env=support.child_env())
        p.kill()
        p.wait()'''


@unittest.skipUnless(LINUX, "Linux only")
class ModuleGuard(unittest.TestCase):
    def run_module(self, body):
        d = tempfile.mkdtemp(prefix="conmux-guard-", dir="/tmp")
        self.addCleanup(subprocess.run, ["rm", "-rf", d])
        name = "guarded_%d" % os.getpid()
        with open(os.path.join(d, name + ".py"), "w") as f:
            f.write(textwrap.dedent(GUARDED) % body)
        env = support.child_env(PYTHONPATH=os.pathsep.join([support.ROOT, support.PKG, d]))
        r = subprocess.run([sys.executable, "-m", "unittest", name], cwd=d, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        pids = []
        if os.path.exists(os.path.join(d, "pids")):
            with open(os.path.join(d, "pids")) as f:
                pids = [int(x) for x in f.read().split()]
        return r.returncode, r.stdout.decode("utf-8", "replace"), pids

    def test_a_module_that_leaves_processes_fails_and_they_are_stopped(self):
        code, out, pids = self.run_module(LEAKS)
        self.assertEqual(len(pids), 2, out)
        self.addCleanup(support.kill_pids, pids)
        self.assertNotEqual(code, 0, out)
        self.assertIn("tearDownModule", out)
        self.assertIn("2 process(es) started by this test module still ran", out)
        for pid in pids:
            self.assertIn("pid %d " % pid, out)
            self.assertTrue(support.wait_exit(pid, 10), pid)
        self.assertIn("sleep 300", out)
        self.assertIn("sleep 301", out)

    def test_a_clean_module_passes(self):
        code, out, _pids = self.run_module(CLEAN)
        self.assertEqual(code, 0, out)
        self.assertIn("OK", out)

    def test_the_guard_looks_only_at_its_own_token_and_roots(self):
        since = support.pid_set()
        token = os.environ[support.OWNER_VAR]
        procs = {}
        for key, extra in (("mine", {}), ("other", {support.OWNER_VAR: "someone-else"}),
                           ("root", {support.OWNER_VAR: "x", "XDG_RUNTIME_DIR": "/tmp/r/run"})):
            p = subprocess.Popen(["sleep", "303"], env=support.child_env(**extra),
                                 start_new_session=True)
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            procs[key] = p.pid
        self.assertEqual(support.env_pids(since=since, token=token), [procs["mine"]])
        self.assertEqual(support.env_pids(["/tmp/r"], since=since), [procs["root"]])
        self.assertEqual(support.env_pids(["/tmp/r/ru"], since=since), [])
        self.assertEqual(sorted(support.env_pids(since=since, children=True)),
                         sorted(procs.values()))


if __name__ == "__main__":
    unittest.main()
