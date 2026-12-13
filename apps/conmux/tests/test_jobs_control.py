"""F2.3: control of jobs. A question on one file does not stop the other
files; "apply to all"; the unattended policy (wait, or a default answer)
also through a real server when the client goes; pause and resume (no
CPU while paused), cancel (part files go, finished files stay, also for an
interrupted job), the bandwidth limit, I/O niceness, several jobs at once
with a limit, permission-denied questions, and progress events that are
rate-limited, with no CPU while a job waits for an answer."""
import os
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto
    from tests.fs_support import Tree
    from tests.jobs_support import HostProc, JobClient, pause, sha256


def _write(path, data, mode=None):
    with open(path, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(path, mode)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


@unittest.skipUnless(LINUX, "Linux only")
class ControlTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-ctl-")
        self.addCleanup(self.tree.close)
        self.host = HostProc(self.env, "c")
        self.addCleanup(self.host.close)
        self.host.must("attached", n=1)

    def conflicts(self, n_files=40, clash=(b"f07",)):
        src = self.tree.mkdir("s")
        for i in range(n_files):
            _write(os.path.join(src, b"f%02d" % i), b"new %d" % i)
        dst = self.tree.mkdir("d")
        os.mkdir(os.path.join(dst, b"s"))
        for c in clash:
            _write(os.path.join(dst, b"s", c), b"old")
        return src, dst

    def question(self, jid, n=1):
        h = self.host
        h.wait(lambda: len([q for q in h.questions if q[0] == jid]) >= n, what="question")
        return sorted((q for k, q in h.questions.items() if k[0] == jid),
                      key=lambda q: q["question"])


class Questions(ControlTest):
    def test_a_question_does_not_stop_the_other_files(self):
        src, dst = self.conflicts()
        h = self.host
        jid = h.start("copy", [src], dst)
        q = self.question(jid)[0]
        self.assertEqual(q["type"], "exists")
        self.assertEqual(os.fsencode(q["path"]), os.path.join(src, b"f07"))
        self.assertIn("overwrite", q["choices"])
        s = h.wait_state(jid, "waiting")
        self.assertEqual(s["files"], 39)                    # everything else is in
        for i in range(40):
            if i != 7:
                self.assertEqual(_read(os.path.join(dst, b"s", b"f%02d" % i)), b"new %d" % i)
        self.assertEqual(_read(os.path.join(dst, b"s", b"f07")), b"old")
        self.assertEqual(len(s["questions"]), 1)
        # waiting for an answer costs no CPU
        t0 = support.proc_cpu_ticks(h.pid)
        pause(1.0)
        self.assertEqual(support.proc_cpu_ticks(h.pid) - t0, 0)
        h.must("answer", job=jid, question=q["question"], answer="overwrite")
        s = h.wait_state(jid, "done")
        self.assertEqual(_read(os.path.join(dst, b"s", b"f07")), b"new 7")
        self.assertEqual(s["files"], 40)

    def test_rename_with_a_name_and_apply_to_all(self):
        src, dst = self.conflicts(clash=(b"f01", b"f02", b"f03", b"f04"))
        h = self.host
        jid = h.start("copy", [src], dst)
        qs = self.question(jid, 4)
        # conflicts arrive in directory order, not name order
        first = int(os.path.basename(os.fsencode(qs[0]["path"]))[1:])
        h.must("answer", job=jid, question=qs[0]["question"], answer="rename", name="mine")
        self.assertEqual(h.request("answer", job=jid, question=qs[1]["question"],
                                   answer="bogus")[0], False)
        h.must("answer", job=jid, question=qs[1]["question"], answer="skip", all=True)
        s = h.wait_state(jid, "done")
        self.assertEqual(s["skipped"], 3)
        self.assertEqual(_read(os.path.join(dst, b"s", b"mine")), b"new %d" % first)
        for c in (b"f01", b"f02", b"f03", b"f04"):
            self.assertEqual(_read(os.path.join(dst, b"s", c)), b"old")
        answered = [e for e in h.events if e.get("kind") == "answered" and e["job"] == jid]
        self.assertEqual(len(answered), 4)
        self.assertEqual(s["auto"], {"exists": "skip"})

    def test_newer_only_and_cancel_from_a_question(self):
        src, dst = self.conflicts(clash=(b"f00",))
        os.utime(os.path.join(dst, b"s", b"f00"), ns=(0, 1))   # target older
        h = self.host
        jid = h.start("copy", [src], dst)
        q = self.question(jid)[0]
        h.must("answer", job=jid, question=q["question"], answer="newer")
        h.wait_state(jid, "done")
        self.assertEqual(_read(os.path.join(dst, b"s", b"f00")), b"new 0")
        os.utime(os.path.join(src, b"f00"), ns=(0, 1))
        jid = h.start("copy", [src], dst, overwrite="ask")
        qs = self.question(jid, 1)
        h.must("answer", job=jid, question=qs[0]["question"], answer="cancel")
        self.assertEqual(h.wait_state(jid, "cancelled")["state"], "cancelled")

    def test_permission_denied_is_a_question(self):
        if os.getuid() == 0:
            self.skipTest("root reads everything")
        src = self.tree.mkdir("s")
        _write(os.path.join(src, b"ok"), b"ok")
        _write(os.path.join(src, b"secret"), b"no", 0o000)
        dst = self.tree.mkdir("d")
        h = self.host
        jid = h.start("copy", [src], dst)
        q = self.question(jid)[0]
        self.assertEqual(q["type"], "denied")
        self.assertEqual(q["info"]["error"], "permission")
        os.chmod(os.path.join(src, b"secret"), 0o600)
        h.must("answer", job=jid, question=q["question"], answer="retry")
        s = h.wait_state(jid, "done")
        self.assertEqual(s["files"], 2)
        self.assertEqual(_read(os.path.join(dst, b"s", b"secret")), b"no")


class Policy(ControlTest):
    def test_unattended_default_answer_and_wait(self):
        h = self.host
        h.must("attached", n=0)
        src, dst = self.conflicts(clash=(b"f01", b"f02"))
        jid = h.start("copy", [src], dst, unattended="overwrite")
        s = h.wait_state(jid, "done")
        self.assertEqual(_read(os.path.join(dst, b"s", b"f01")), b"new 1")
        self.assertFalse([e for e in h.events if e.get("kind") == "question"])
        # "wait": the question stays while nobody is attached
        dst = self.tree.mkdir("d2")
        os.mkdir(os.path.join(dst, b"s"))
        for c in (b"f01", b"f02"):
            _write(os.path.join(dst, b"s", c), b"old")
        jid = h.start("copy", [src], dst)
        s = h.wait_state(jid, "waiting")
        self.assertEqual(len(s["questions"]), 2)
        # someone attaches, sets a policy, leaves: the policy answers
        h.must("attached", n=1)
        h.must("control", job=jid, action="unattended", value="skip")
        h.must("attached", n=0)
        s = h.wait_state(jid, "done")
        self.assertEqual(s["skipped"], 2)


@unittest.skipUnless(LINUX, "Linux only")
class DetachedThroughServer(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-ctl-")
        self.addCleanup(self.tree.close)
        self.srv = support.ServerProc(self.env, "dt")
        self.addCleanup(self.srv.stop)
        self.host_pid = None
        self.addCleanup(self._kill_host)

    def _kill_host(self):
        if self.host_pid:
            try:
                os.kill(self.host_pid, 9)
            except ProcessLookupError:
                pass
            support.wait_exit(self.host_pid)

    def client(self, **kw):
        c = JobClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**kw)
        return c

    def test_a_detached_job_follows_its_policy(self):
        src = self.tree.mkdir("s")
        for i in range(10):
            _write(os.path.join(src, b"f%d" % i), b"new")
        dst = self.tree.mkdir("d")
        os.mkdir(os.path.join(dst, b"s"))
        for i in (2, 5):
            _write(os.path.join(dst, b"s", b"f%d" % i), b"old")
        c = self.client()
        self.host_pid = c.ok("job-status", {"start": True})["pid"]
        c.job(proto.JR_WATCH, {"on": True})
        big = self.tree.file("big", os.urandom(1 << 20) * 6)
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [os.fsdecode(big),
                                                                   os.fsdecode(src)],
                                         "target": os.fsdecode(dst),
                                         "options": {"unattended": "skip", "limit": 4 << 20}})
        self.assertTrue(ok, res)
        jid = res["job"]
        c.close()                                    # detached while it runs
        c2 = self.client(readonly=True)              # read-only watchers do not count
        ok, res = c2.job(proto.JR_WATCH, {"on": True})
        c2.wait_job(jid, "done", timeout=60)
        s = c2.job_states[jid]
        self.assertEqual(s["skipped"], 2)
        self.assertEqual(_read(os.path.join(dst, b"s", b"f2")), b"old")
        self.assertEqual(sha256(os.path.join(dst, b"big")), sha256(big))
        # an attached client gets the question instead
        c3 = self.client()
        c3.job(proto.JR_WATCH, {"on": True})
        ok, res = c3.job(proto.JR_START, {"op": "copy", "sources": [os.fsdecode(src)],
                                          "target": os.fsdecode(dst),
                                          "options": {"unattended": "skip"}})
        jid = res["job"]
        c3.wait(lambda: any(k == proto.JE_QUESTION for k, b in c3.job_events), what="question")
        q = [b for k, b in c3.job_events if k == proto.JE_QUESTION][0]
        ok, res = c2.job(proto.JR_ANSWER, {"job": jid, "question": q["question"],
                                           "answer": "skip"})
        self.assertEqual(res["error"], "read-only")
        c3.close()                                   # nobody attached: the policy answers
        c2.wait_job(jid, "done", timeout=30)


class Control(ControlTest):
    def big_job(self, mib=12, limit=4 << 20, **opts):
        src = self.tree.file("big", os.urandom(1 << 20) * mib)
        dst = self.tree.mkdir("d")
        jid = self.host.start("copy", [src], dst, limit=limit, **opts)
        return src, dst, jid

    def test_bandwidth_limit(self):
        src = self.tree.file("b", os.urandom(1 << 20) * 6)
        dst = self.tree.mkdir("d")
        t = time.monotonic()
        jid = self.host.start("copy", [src], dst, limit=4 << 20)
        self.host.wait_state(jid, "done")
        dt = time.monotonic() - t
        self.assertGreater(dt, 1.0)                  # 6 MiB at 4 MiB/s, 0.25 s of burst
        self.assertLess(dt, 8.0)
        prog = [e for e in self.host.events if e.get("kind") == "progress" and e["job"] == jid]
        self.assertLessEqual(len(prog), dt / 0.5 + 3)  # at most every 0.5 s
        self.assertEqual(sha256(os.path.join(dst, b"b")), sha256(src))

    def test_pause_resume_and_limit_change(self):
        src, dst, jid = self.big_job()
        h = self.host
        h.wait(lambda: h.states.get(jid, {}).get("bytes", 0) > 0, what="bytes moving")
        h.must("control", job=jid, action="pause")
        b0 = h.wait_state(jid, "paused")["bytes"]
        pause(0.2)
        t0 = support.proc_cpu_ticks(h.pid)
        pause(1.0)
        self.assertEqual(support.proc_cpu_ticks(h.pid) - t0, 0)
        st = h.must("list")["jobs"][0]
        self.assertEqual(st["bytes"], b0)
        h.must("control", job=jid, action="limit", value=0)   # no limit any more
        h.must("control", job=jid, action="resume")
        h.wait_state(jid, "done")
        self.assertEqual(sha256(os.path.join(dst, b"big")), sha256(src))

    def test_cancel_removes_parts_keeps_finished_files(self):
        root = self.tree.mkdir("s")                   # sources go in order: these first
        for i in range(5):
            _write(os.path.join(root, b"a%d" % i), b"small %d" % i)
        big = self.tree.file("zz-big", os.urandom(1 << 20) * 12)
        dst = self.tree.mkdir("d")
        h = self.host
        jid = h.start("copy", [root, big], dst, limit=2 << 20)
        h.wait(lambda: os.path.exists(os.path.join(dst, b"zz-big.conmux-part")), what="part")
        h.must("control", job=jid, action="cancel")
        h.wait_state(jid, "cancelled")
        self.assertEqual(sorted(os.listdir(dst)), [b"s"])     # no part, no big file
        out = os.path.join(dst, b"s")
        for i in range(5):                            # copied before: kept
            self.assertEqual(_read(os.path.join(out, b"a%d" % i)), b"small %d" % i)

    def test_cancel_of_an_interrupted_job_removes_its_parts(self):
        src, dst, jid = self.big_job(limit=2 << 20)
        part = os.path.join(dst, b"big.conmux-part")
        self.host.wait(lambda: os.path.exists(part), what="part")
        self.host.kill()
        self.assertTrue(os.path.exists(part))
        self.host = HostProc(self.env, "c")
        self.addCleanup(self.host.close)
        jobs = self.host.must("list")["jobs"]
        self.assertEqual([(j["job"], j["state"]) for j in jobs], [(jid, "interrupted")])
        self.host.must("control", job=jid, action="cancel")
        self.assertFalse(os.path.exists(part))
        hist = self.host.must("list")
        self.assertEqual(hist["jobs"][0]["state"], "cancelled")

    def test_several_jobs_at_once_with_a_limit_and_nice(self):
        h = self.host
        jids = []
        for i in range(4):
            src = self.tree.file("b%d" % i, os.urandom(1 << 20) * 3)
            dst = self.tree.mkdir("d%d" % i)
            jids.append(h.start("copy", [src], dst, limit=3 << 20, nice="idle"))
        h.wait(lambda: sum(1 for j in jids if h.states.get(j, {}).get("state") == "running") == 2,
               what="two running")
        states = [h.states[j]["state"] for j in jids]
        self.assertEqual(states.count("queued"), 2, states)
        for j in jids:
            h.wait_state(j, "done", timeout=60)
        st = h.must("status")
        self.assertIn(st["ioprio"], (True, False))    # optional: reported, never fatal


if __name__ == "__main__":
    unittest.main()
