"""F6.3 through real servers, job hosts and raw protocol clients: the job
host across ``conmux upgrade`` and a server crash.

* ``conmux upgrade`` during a 200 MB copy (2 GB with ``CONMUX_TEST_BIG=1``,
  the file under /tmp): the job host and the job are the same, the copy does
  not start over (bytes only grow, end at the total), a watching client
  misses no JOB_EVENT (the host numbers them: no gap) and needs no new
  JR_WATCH, a question pending at the upgrade is answered after it; no fd
  of the server is left inheritable (the job host link's neither).
* ``kill -9`` of the server during a copy with a pending question: the
  server the PTY host starts connects to the job host at start, a client
  that watches again is asked the question again and answers it.

Waits go through ``select`` with deadlines; nothing sleeps. Cleanup stops
only what this test started (found by its private runtime dir)."""
import hashlib
import os
import signal
import subprocess
import sys
import time
import unittest

from tests import support
from tests.support import LINUX, spawn
from tests.test_jobs_restore import MB, NAME, JobsTest, make_file

if LINUX:
    from conmux import proto
    from tests.jobs_support import pause
    from tests.test_ptyhost import leaky


@unittest.skipUnless(LINUX, "Linux only")
class HandOver(JobsTest):
    def copy_with_a_question(self, size):
        """A copy of a large file and of one whose target exists (a
        question that waits), slowed down so it runs through what follows."""
        src = os.path.join("/tmp", "conmux-f6-big-%d" % os.getpid()) if size > 512 * MB \
            else os.path.join(self.data, "big.bin")
        if src.startswith("/tmp/conmux-f6-big"):
            self.addCleanup(lambda: os.path.exists(src) and os.unlink(src))
        make_file(src, size)
        other = os.path.join(self.data, "other.txt")
        with open(other, "w") as f:
            f.write("new\n")
        dst = os.path.join(self.env.root, "dst")
        os.mkdir(dst)
        with open(os.path.join(dst, "other.txt"), "w") as f:
            f.write("old\n")
        return src, other, dst

    def run_upgrade(self, size, rate):
        src, other, dst = self.copy_with_a_question(size)
        srv = self.start()
        c = self.jobs_client(mode="attach", size=(80, 25))
        c.ok("new", spawn(self.env, command=["sh"], name="w"))
        jid, _s = self.start_job(c, [other, src], dst, limit=rate)
        c.wait(lambda: any(k == proto.JE_QUESTION for k, _b in c.job_events), what="the question")
        q = [b for k, b in c.job_events if k == proto.JE_QUESTION][0]
        c.wait(lambda: any(p["bytes"] > size // 8 for p in self.progress(c, jid)), timeout=120,
               what="bytes")
        host = c.ok("job-status")["pid"]
        before = max(p["bytes"] for p in self.progress(c, jid))
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", NAME],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + srv.log())
        secs = float(r.stdout.rsplit(",", 1)[1].split()[0])
        n_at = len(c.job_events)
        c.wait(lambda: any(p["bytes"] > before for p in self.progress(c, jid)), timeout=60,
               what="progress after the upgrade, without a new JR_WATCH")
        self.assertFalse(c.closed)
        st = c.ok("job-status")
        self.assertEqual((st["pid"], st["spawns"], st["reconnects"]), (host, 1, 0))
        self.assertEqual(st["watchers"], 1)
        self.assertEqual(leaky(srv.pid), {})                    # the link's fd too
        # the question pending at the upgrade: answered after it
        ok, res = c.job(proto.JR_ANSWER, {"job": jid, "question": q["question"],
                                          "answer": "overwrite"})
        self.assertTrue(ok, res)
        s = c.wait_job(jid, "done", timeout=max(120, 3 * size // rate))
        with open(os.path.join(dst, "other.txt")) as f:
            self.assertEqual(f.read(), "new\n")
        self.assertEqual(s["bytes"], s["bytes_total"])
        # the copy did not start over: the byte counter only grew
        seen = [p["bytes"] for p in self.progress(c, jid)]
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(len([x for x in seen if x <= before]), 0)
        self.assertGreater(len(c.job_events), n_at)
        # no event lost: the host numbers them, the client saw every number
        ns = [b["n"] for _k, b in c.job_events if "n" in b]
        self.assertEqual(ns, list(range(ns[0], ns[0] + len(ns))), "a JOB_EVENT was lost")
        self.assertEqual(c.ok("job-status")["events"], ns[-1])
        with open(src, "rb") as f1, open(os.path.join(dst, os.path.basename(src)), "rb") as f2:
            h1, h2 = hashlib.sha256(), hashlib.sha256()
            for f, h in ((f1, h1), (f2, h2)):
                while True:
                    b = f.read(4 * MB)
                    if not b:
                        break
                    h.update(b)
            self.assertEqual(h1.hexdigest(), h2.hexdigest())
        sys.stderr.write("\n[upgrade during a %d MB copy: %.3f s, %d events before and %d after, "
                         "none lost] " % (size // MB, secs, n_at, len(c.job_events) - n_at))

    def test_upgrade_during_a_200_mb_copy(self):
        self.run_upgrade(200 * MB, 30 * MB)

    @unittest.skipUnless(os.environ.get("CONMUX_TEST_BIG"), "set CONMUX_TEST_BIG=1 (2 GB in /tmp)")
    def test_upgrade_during_a_2_gb_copy(self):
        self.run_upgrade(2048 * MB, 300 * MB)

    def test_kill_9_of_the_server_the_question_is_asked_again(self):
        src, other, dst = self.copy_with_a_question(32 * MB)
        srv = self.start()
        c = self.jobs_client()
        c.ok("new", spawn(self.env, command=["sh"], name="w"))     # the PTY host restarts
        jid, _s = self.start_job(c, [other, src], dst, limit=4 * MB)
        c.wait(lambda: any(k == proto.JE_QUESTION for k, _b in c.job_events), what="the question")
        q = [b for k, b in c.job_events if k == proto.JE_QUESTION][0]
        host = c.ok("job-status")["pid"]
        c.close()
        os.kill(srv.pid, signal.SIGKILL)
        self.assertTrue(support.wait_exit(srv.pid, 10))
        end = time.monotonic() + support.TIMEOUT
        while not [p for p in support.server_pids(self.env.runtime, NAME) if p != srv.pid]:
            if time.monotonic() > end:
                self.fail("no new server")
            pause(0.05)
        c2 = self.jobs_client(watch=False)
        st = c2.ok("job-status")
        self.assertEqual((st["connected"], st["pid"]), (True, host))   # linked at start
        ok, res = c2.job(proto.JR_WATCH, {"on": True})
        self.assertTrue(ok, res)
        c2.wait(lambda: any(k == proto.JE_QUESTION and b["question"] == q["question"]
                            for k, b in c2.job_events), what="the question asked again")
        ok, res = c2.job(proto.JR_ANSWER, {"job": jid, "question": q["question"],
                                           "answer": "skip"})
        self.assertTrue(ok, res)
        s = c2.wait_job(jid, "done", timeout=120)
        self.assertEqual(s["skipped"], 1)
        with open(os.path.join(dst, "other.txt")) as f:
            self.assertEqual(f.read(), "old\n")


if __name__ == "__main__":
    unittest.main()
