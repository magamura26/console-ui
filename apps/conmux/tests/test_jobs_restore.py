"""F6.2 through real servers, job hosts and raw protocol clients.

* A reboot simulated by ``kill -9`` of every conmux process (server, PTY
  host, job host) during a 300 MB copy of many files started persistent and
  a copy started non-persistent: a new server starts a job host by itself
  (journals wait), the persistent copy resumes and ends with sources and
  targets equal by sha256, the other waits in ``interrupted`` for a yes;
  the first read-write client that attaches gets one toast naming both
  (and the next one none); the time until bytes move again is printed.
* A server starts no job host when nothing waits, and connects at start to
  one that runs; the ``persistent`` default comes from ``jobs.json``.
Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started (found by its private runtime dir)."""
import hashlib
import os
import signal
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn

if LINUX:
    from conmux import proto
    from tests.jobs_support import JobClient, pause

NAME = "jr"
MB = 1 << 20


def jobhost_pids(env):
    return support.pids_with_env("XDG_RUNTIME_DIR", env.runtime, needle=b"conmux.jobhost")


def tree_sha(root):
    out = {}
    for d, _dirs, files in os.walk(root):
        for n in files:
            p = os.path.join(d, n)
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while True:
                    b = f.read(MB)
                    if not b:
                        break
                    h.update(b)
            out[os.path.relpath(p, root)] = h.hexdigest()
    return out


def make_file(path, size, seed=b""):
    block = hashlib.sha256(seed + path.encode()).digest() * (MB // 32)
    with open(path, "wb") as f:
        left = size
        i = 0
        while left > 0:
            n = min(left, MB)
            f.write(block[:n - 8] + i.to_bytes(8, "little") if n >= 8 else block[:n])
            left -= n
            i += 1


@unittest.skipUnless(LINUX, "Linux only")
class JobsTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.data = os.path.join(self.env.root, "data")
        os.mkdir(self.data)
        self.servers = []
        self.addCleanup(self._stop)

    def _stop(self):
        for s in self.servers:
            s.stop()
        support.kill_conmux(self.env.runtime)
        for pid in jobhost_pids(self.env):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def start(self, **extra):
        env = {"SHELL": "/bin/sh", "ENV": "", "PS1": "$ ", "HOME": self.home, "LANG": "C.UTF-8"}
        env.update(extra)
        srv = support.ServerProc(self.env, NAME, extra_env=env)
        self.servers.append(srv)
        return srv

    def jobs_client(self, mode="control", watch=True, **kw):
        c = JobClient(self.env.socket(NAME))
        self.addCleanup(c.close)
        c.hello(mode=mode, **kw)
        if watch:
            ok, res = c.job(proto.JR_WATCH, {"on": True})
            self.assertTrue(ok, res)
        return c

    def start_job(self, c, sources, target, **options):
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": sources, "target": target,
                                         "options": options})
        self.assertTrue(ok, res)
        return res["job"], res["summary"]

    def listed(self, c, jid):
        ok, res = c.job(proto.JR_LIST, {})
        self.assertTrue(ok, res)
        return dict((j["job"], j) for j in res["jobs"]).get(jid)

    def progress(self, c, jid):
        return [b for k, b in c.job_events if k == proto.JE_PROGRESS and b.get("job") == jid]


class Reboot(JobsTest):
    def test_kill_every_process_during_a_300_mb_copy_then_start(self):
        big = os.path.join(self.data, "big")
        small = os.path.join(self.data, "small")
        os.mkdir(big)
        os.mkdir(small)
        for i in range(30):
            make_file(os.path.join(big, "f%03d.bin" % i), 10 * MB)           # 300 MB, files
                                                                             # copied in steps
        for i in range(3):
            make_file(os.path.join(small, "s%02d.bin" % i), 12 * MB, b"s")
        dst = os.path.join(self.env.root, "dst")
        dst2 = os.path.join(self.env.root, "dst2")
        os.mkdir(dst)
        os.mkdir(dst2)
        srv = self.start()
        c = self.jobs_client()
        c.ok("new", spawn(self.env, command=["sh"], name="work"))
        j1, s1 = self.start_job(c, [big], dst, limit=40 * MB)
        self.assertIs(s1["persistent"], True)                  # the default
        j2, s2 = self.start_job(c, [small], dst2, limit=4 * MB, persistent=False)
        self.assertIs(s2["persistent"], False)
        c.wait(lambda: any(p["bytes"] > 60 * MB for p in self.progress(c, j1)), timeout=60,
               what="the copy under way")
        c.wait(lambda: any(p["bytes"] > 2 * MB for p in self.progress(c, j2)), timeout=60,
               what="the second copy under way")
        host = c.ok("job-status")["pid"]
        pty = srv.host_pid()
        # the "reboot": every conmux process, at once
        for pid in (pty, srv.pid, host):
            os.kill(pid, signal.SIGKILL)
        for pid in (pty, srv.pid, host):
            self.assertTrue(support.wait_exit(pid, 10))
        srv.wait()
        c.close()
        self.assertEqual(jobhost_pids(self.env), [])
        t0 = time.monotonic()
        self.start()
        c2 = self.jobs_client()
        st = c2.ok("job-status")
        self.assertTrue(st["connected"])
        self.assertEqual(st["spawns"], 1)                       # started at start: journals waited
        self.assertNotEqual(st["pid"], host)
        c2.wait(lambda: any(p["bytes"] > 0 for p in self.progress(c2, j1)), timeout=60,
                what="bytes moving again")
        moved = time.monotonic() - t0
        sys.stderr.write("\n[after the simulated reboot: bytes move %.3f s after the server "
                         "start began] " % moved)
        c2.wait_job(j1, "done", timeout=120)
        self.assertEqual(tree_sha(os.path.join(dst, "big")), tree_sha(big))
        s = self.listed(c2, j2)
        self.assertEqual(s["state"], "interrupted")            # waits for a yes
        # the first read-write client gets one toast naming both
        c2.ok("new", spawn(self.env, command=["sh"], name="work"))
        a = support.RawClient(self.env.socket(NAME))
        self.addCleanup(a.close)
        a.hello(size=(80, 25), session="work")
        a.wait(lambda: a.toasts, what="the summary toast")
        text = " ".join(str(x) for x in a.toasts[0])
        self.assertIn("1 finished (copy big)", text)
        self.assertIn("1 resumed after a restart (copy big)", text)
        self.assertIn("1 waits for a yes (copy small)", text)
        b = support.RawClient(self.env.socket(NAME))
        self.addCleanup(b.close)
        b.hello(size=(80, 25), session="work")
        b.drain(0.3)
        self.assertEqual(b.toasts, [])                          # once
        self.assertFalse(os.path.exists(os.path.join(self.env.statedir(), "notices",
                                                     NAME + ".jobs.json")))
        # the yes
        ok, res = c2.job(proto.JR_CONTROL, {"job": j2, "action": "resume"})
        self.assertTrue(ok, res)
        c2.wait_job(j2, "done", timeout=60)
        self.assertEqual(tree_sha(os.path.join(dst2, "small")), tree_sha(small))


class AtStart(JobsTest):
    def test_no_host_when_nothing_waits_connect_when_one_runs(self):
        srv = self.start()
        c = self.jobs_client(watch=False)
        st = c.ok("job-status")
        self.assertEqual((st["connected"], st["spawns"]), (False, 0))
        self.assertEqual(jobhost_pids(self.env), [])
        host = c.ok("job-status", {"start": True})["pid"]
        c.ok("new", spawn(self.env, command=["sh"], name="keep"))    # the PTY host restarts
        # a job that runs on (a host with nothing to do ends with its server)
        src = os.path.join(self.data, "slow.bin")
        make_file(src, 32 * MB)
        jid, _s = self.start_job(c, [src], os.path.join(self.env.root, "slow.bin"), limit=MB)
        c.close()
        os.kill(srv.pid, signal.SIGKILL)
        self.assertTrue(support.wait_exit(srv.pid, 10))
        end = time.monotonic() + support.TIMEOUT
        while not [p for p in support.server_pids(self.env.runtime, NAME) if p != srv.pid]:
            if time.monotonic() > end:
                self.fail("no new server")
            pause(0.05)
        c2 = self.jobs_client(watch=False)
        st = c2.ok("job-status")                                # no start: it is linked already
        self.assertTrue(st["connected"])
        self.assertEqual((st["pid"], st["spawns"], st["reconnects"]), (host, 0, 1))
        ok, res = c2.job(proto.JR_CONTROL, {"job": jid, "action": "cancel"})
        self.assertTrue(ok, res)
        self.assertTrue(support.wait_exit(host, 1) is False)    # still linked, still there

    def test_persistent_default_from_the_config_file(self):
        d = self.env.configdir()
        os.makedirs(d, 0o700)
        with open(os.path.join(d, "jobs.json"), "w") as f:
            f.write('{"persistent": false}\n')
        os.chmod(os.path.join(d, "jobs.json"), 0o600)
        self.start()
        c = self.jobs_client()
        src = os.path.join(self.data, "a.bin")
        make_file(src, 1000)
        jid, s = self.start_job(c, [src], os.path.join(self.env.root, "b.bin"))
        self.assertIs(s["persistent"], False)
        jid, s = self.start_job(c, [src], os.path.join(self.env.root, "c.bin"), persistent=True)
        self.assertIs(s["persistent"], True)
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [src], "target": "/tmp/x",
                                         "options": {"persistent": "yes"}})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "bad-args")


class Respawn(JobsTest):
    """F8.1 found it: after ``kill -9`` of the job host alone (the server
    runs on) nothing started a host again, so a persistent job stayed
    ``interrupted`` until a client happened to send a job request."""

    def host_up(self, c, old):
        """Kill host ``old``; the job-status of the host started again."""
        n = len(c.job_events)
        os.kill(old, signal.SIGKILL)
        c.wait(lambda: any(k == proto.JE_HOST and b.get("state") == "up" and b.get("pid") != old
                           for k, b in c.job_events[n:]), timeout=30,
               what="a host started again after %d went" % old)
        return c.ok("job-status")

    def test_a_killed_host_is_started_again_and_resumes_persistent_jobs(self):
        from conmux import jobs
        self.start()
        c = self.jobs_client()
        src = os.path.join(self.data, "big.bin")
        make_file(src, 24 * MB)
        other = os.path.join(self.data, "other.bin")
        make_file(other, 12 * MB, b"o")
        dst = os.path.join(self.env.root, "dst")
        os.mkdir(dst)
        jid, _s = self.start_job(c, [src], dst, limit=8 * MB)
        j2, _s = self.start_job(c, [other], dst, limit=4 * MB, persistent=False)
        c.wait(lambda: any(p["bytes"] > 2 * MB for p in self.progress(c, jid)), what="bytes")
        host = c.ok("job-status")["pid"]
        t0 = time.monotonic()
        st = self.host_up(c, host)
        self.assertEqual((st["spawns"], st["respawns"]), (2, 1))
        c.wait_job(jid, "done", timeout=60)
        sys.stderr.write("\n[kill -9 of the job host alone: a new one up and the job done "
                         "%.2f s later] " % (time.monotonic() - t0))
        self.assertEqual(tree_sha(dst).get("big.bin"), tree_sha(self.data)["big.bin"])
        self.assertEqual(self.listed(c, j2)["state"], "interrupted")   # waits for a yes
        # a host that keeps dying is started RESPAWN_MAX times in a row, then no more
        for _i in range(jobs.RESPAWN_MAX - 1):
            st = self.host_up(c, st["pid"])
        self.assertEqual(st["respawns"], jobs.RESPAWN_MAX)
        os.kill(st["pid"], signal.SIGKILL)
        self.assertTrue(support.wait_exit(st["pid"], 10))
        pause(1.5)
        st = c.ok("job-status")
        self.assertEqual((st["connected"], st["respawns"]), (False, jobs.RESPAWN_MAX))
        self.assertEqual(jobhost_pids(self.env), [])

    def test_no_host_is_started_again_when_no_journal_waits(self):
        self.start()
        c = self.jobs_client()
        host = c.ok("job-status", {"start": True})["pid"]
        os.kill(host, signal.SIGKILL)
        self.assertTrue(support.wait_exit(host, 10))
        c.wait(lambda: any(k == proto.JE_HOST and b.get("state") == "gone"
                           for k, b in c.job_events), what="the host gone")
        pause(1.0)
        st = c.ok("job-status")
        self.assertEqual((st["connected"], st["spawns"], st["respawns"]), (False, 1, 0))
        self.assertEqual(jobhost_pids(self.env), [])


if __name__ == "__main__":
    unittest.main()
