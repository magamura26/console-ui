"""F2.2: journal and resume. ``kill -9`` of the job host at random points
while it copies or moves mixed trees (small files in batches, large files
with partial-progress records, symbolic links, names that are not UTF-8),
then a new host resumes the job; after every kill: no source is gone whose
target is not complete and equal, no file under its final name is
incomplete; at the end: sources and targets equal, nothing lost or
duplicated, no part file left, and in every journal no REMOVED before the
VERIFIED of the same entry.

The suite runs ``CONMUX_KILL_RUNS`` runs (default 100, the F2.2 gate; about
20 s at load 19). The host runs in a forked child of the test (no
exec: the runs stay fast) with small thresholds (``CONMUX_JOB_LARGE``,
``CONMUX_JOB_SYNC_BYTES``, ``CONMUX_JOB_BATCH_FILES``) so that every kind of
record appears in files of a few MiB."""
import os
import random
import shutil
import signal
import socket
import stat
import tempfile
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import jobhost, journal
    from tests.jobs_support import HostConn, sha256, tree_state

RUNS = int(os.environ.get("CONMUX_KILL_RUNS") or 100)
SEED = int(os.environ.get("CONMUX_KILL_SEED") or 0) or random.randrange(1 << 30)
SHM = "/dev/shm"


def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)


class ForkHost(HostConn if LINUX else object):
    """A job host in a forked child of the test process."""

    def __init__(self, name):
        a, b = socket.socketpair()
        pid = os.fork()
        if pid == 0:                                   # child
            code = 1
            try:
                a.close()
                os.setsid()
                code = jobhost.serve(name, b, listen=False)
            except BaseException:  # noqa: BLE001
                import traceback
                traceback.print_exc()
            finally:
                os._exit(code or 0)
        b.close()
        self.pid = pid
        HostConn.__init__(self, a)
        self.do_hello()

    def kill(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)
        self.close()

    def quit(self):
        try:
            self.request("quit")
        except (AssertionError, OSError):
            pass
        self.close()
        os.waitpid(self.pid, 0)


def make_tree(root, rnd):
    """A mixed tree: small files in nested directories, a few large ones
    (over CONMUX_JOB_LARGE), links, odd names."""
    os.makedirs(root)
    for d in range(rnd.randint(1, 4)):
        sub = os.path.join(root, b"d%d" % d, b"e\xff%d" % rnd.randint(0, 9))
        os.makedirs(sub)
        for i in range(rnd.randint(3, 25)):
            _write(os.path.join(sub, b"f%d.txt" % i), os.urandom(rnd.randint(0, 6000)))
    for i in range(rnd.randint(1, 3)):
        _write(os.path.join(root, b"big%d.bin" % i), os.urandom(rnd.randint(1, 3) << 20))
    os.symlink(b"d0", os.path.join(root, b"link"))
    _write(os.path.join(root, b"name with \n newline"), b"nl")


def contents(root):
    """rel -> sha (files) / link target (links)."""
    out = {}
    for rel, d in tree_state(root).items():
        if "sha" in d:
            out[rel] = d["sha"]
        elif "link" in d:
            out[rel] = b"->" + d["link"]
    return out


def journal_order_ok(path, kinds=None):
    """No REMOVED before the VERIFIED of the same entry; returns the
    number of REMOVED records checked (``kinds`` counts record types)."""
    verified = set()
    n = 0
    for rtype, p, _end in journal.read_records(path):
        if kinds is not None:
            kinds[rtype] = kinds.get(rtype, 0) + 1
        if rtype == journal.R_VERIFIED:
            idx, size, rel = journal.parse_verified(p)
            verified.add((idx, rel))
        elif rtype == journal.R_REMOVED:
            idx, rel = journal.parse_idx_rel(p)
            if (idx, rel) not in verified:
                raise AssertionError("REMOVED before VERIFIED for %r in %s" % (rel, path))
            n += 1
    return n


@unittest.skipUnless(LINUX, "Linux only")
class KillResume(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.saved = {}
        for k, v in (("CONMUX_JOB_LARGE", str(256 << 10)), ("CONMUX_JOB_SYNC_BYTES", str(128 << 10)),
                     ("CONMUX_JOB_BATCH_FILES", "7")):
            self.saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.addCleanup(self._restore)
        self.base = tempfile.mkdtemp(prefix="conmux-kill-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.other = None
        if os.path.isdir(SHM) and os.stat(SHM).st_dev != os.stat(self.base).st_dev:
            self.other = tempfile.mkdtemp(prefix="conmux-kill-", dir=SHM)
            self.addCleanup(shutil.rmtree, self.other, True)
        self.hosts = []
        self.addCleanup(self._kill_hosts)

    def _restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _kill_hosts(self):
        for h in self.hosts:
            try:
                os.kill(h.pid, signal.SIGKILL)
                os.waitpid(h.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass

    def host(self):
        h = ForkHost("k")
        self.hosts.append(h)
        return h

    def check_after_kill(self, before, src, dst, move):
        """The invariants at a kill: every source that is gone has a
        complete, equal target; every file under its final name in the
        target is complete (equal to its source)."""
        now_src = contents(src) if os.path.exists(src) else {}
        now_dst = contents(dst) if os.path.exists(dst) else {}
        for rel, sha in before.items():
            if rel not in now_src:
                self.assertTrue(move, "a source vanished in a copy: %r" % rel)
                self.assertEqual(now_dst.get(rel), sha, "source %r gone, target not equal" % rel)
        for rel, sha in now_dst.items():
            if rel.endswith(b".conmux-part"):
                continue
            self.assertEqual(sha, before.get(rel), "incomplete or foreign target %r" % rel)

    def one_run(self, n, rnd):
        move = rnd.random() < 0.5
        cross = move and self.other is not None and rnd.random() < 0.7
        src = os.path.join(self.base.encode(), b"src%d" % n)
        make_tree(src, rnd)
        before = contents(src)
        tdir = (self.other if cross else self.base).encode()
        out = os.path.join(tdir, b"out%d" % n)
        os.mkdir(out)
        dst = os.path.join(out, os.path.basename(src))
        h = self.host()
        jid = h.start("move" if move else "copy", [src], out)
        kills = 0
        done = False
        for k in range(rnd.randint(1, 3)):
            delay = rnd.uniform(0, 0.06)
            end = time.monotonic() + delay
            while time.monotonic() < end and not h.eof:
                h.pump(max(0, end - time.monotonic()))
                if h.states.get(jid, {}).get("state") in ("done", "failed"):
                    break
            last = h.states.get(jid, {})
            st = last.get("state")
            h.kill()
            h = None
            if st in ("done", "failed"):
                self.assertEqual(st, "done", last)
                done = True
                break
            kills += 1
            self.check_after_kill(before, src, dst, move)
            h = self.host()
            listed = dict((j["job"], j) for j in h.must("list")["jobs"])
            if jid not in listed:
                done = True                         # it ended just before the kill
                break
            self.assertEqual(listed[jid]["state"], "interrupted")
            h.must("control", job=jid, action="resume")
        if not done:
            s = h.wait_state(jid, "done", "failed", timeout=60)
            self.assertEqual(s["state"], "done", s)
        if h is not None:
            h.quit()
        # the end: equal, nothing lost, nothing twice, no part file
        after = contents(dst)
        self.assertEqual(after, before)
        if move:
            self.assertFalse(os.path.lexists(src), "source left after a move")
        for d, dirs, files in os.walk(out):
            for f in files + dirs:
                self.assertFalse(f.endswith(b".conmux-part"), os.path.join(d, f))
        jdir = os.path.join(self.env.statedir(), "jobs")
        checked = 0
        kinds = {}
        for p in os.listdir(jdir):
            if p.startswith(jid) and (p.endswith(".journal") or p.endswith(".done")):
                checked += journal_order_ok(os.path.join(jdir, p), kinds)
        self.kinds[kinds.get(journal.R_PROGRESS, 0) > 0 and kinds.get(journal.R_RESUMED, 0) > 0] += 1
        shutil.rmtree(src, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)
        return kills, checked, move, cross

    def test_kill_at_random_points_then_resume(self):
        rnd = random.Random(SEED)
        self.kinds = {True: 0, False: 0}
        stats = {"kills": 0, "removed_checked": 0, "moves": 0, "cross": 0}
        for n in range(RUNS):
            try:
                kills, checked, move, cross = self.one_run(n, rnd)
            except AssertionError as e:
                raise AssertionError("run %d (seed %d): %s" % (n, SEED, e))
            stats["kills"] += kills
            stats["removed_checked"] += checked
            stats["moves"] += move
            stats["cross"] += cross
        stats["resumed_with_progress_records"] = self.kinds[True]
        if os.environ.get("CONMUX_KILL_REPORT"):
            print("\nkill runs %d seed %d: %r" % (RUNS, SEED, stats))
        self.assertGreater(stats["kills"], 0)


@unittest.skipUnless(LINUX, "Linux only")
class ResumeLargeFile(unittest.TestCase):
    """Through a real (exec'd) host: a large file killed half way goes on
    from its last journaled offset, not from 0; the journal is private and
    ends in the history."""

    def setUp(self):
        from tests.fs_support import Tree
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-kill-")
        self.addCleanup(self.tree.close)

    def test_resume_continues_from_the_last_offset(self):
        from tests.jobs_support import HostProc
        extra = {"CONMUX_JOB_SYNC_BYTES": str(1 << 20)}
        h = HostProc(self.env, "r", extra_env=extra)
        self.addCleanup(h.kill)
        src = self.tree.file("big", os.urandom(1 << 20) * 16)
        dst = self.tree.mkdir("d")
        jid = h.start("copy", [src], dst, limit=4 << 20)
        jdir = os.path.join(self.env.statedir(), "jobs")
        jpath = os.path.join(jdir, jid + ".journal")
        self.assertEqual(stat.S_IMODE(os.stat(jpath).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(jdir).st_mode), 0o700)
        h.wait(lambda: h.states.get(jid, {}).get("bytes", 0) >= 6 << 20, what="6 MiB copied")
        h.kill()
        st = journal.load(jpath)
        off = st.partial(0, b"")[0]
        self.assertGreaterEqual(off, 4 << 20)
        h2 = HostProc(self.env, "r", extra_env=extra)
        self.addCleanup(h2.kill)
        jobs = h2.must("list")["jobs"]
        self.assertEqual([(j["job"], j["state"]) for j in jobs], [(jid, "interrupted")])
        t = time.monotonic()
        h2.must("control", job=jid, action="resume")
        h2.wait(lambda: h2.states.get(jid, {}).get("bytes", 0) > off, what="bytes moving again")
        moving = time.monotonic() - t
        s = h2.wait_state(jid, "done")
        self.assertEqual(s["bytes"], 16 << 20)
        copied = sum(h2.must("status")["copy_methods"])
        self.assertLessEqual(copied, (16 << 20) - off)        # not from 0
        self.assertEqual(sha256(os.path.join(dst, b"big")), sha256(src))
        self.assertLess(moving, 5.0)
        h2.close()
        h3 = HostProc(self.env, "r")
        self.addCleanup(h3.kill)
        hist = h3.must("list")["history"]
        self.assertEqual([x["job"] for x in hist], [jid])
        self.assertEqual(hist[0]["state"], "done")
        self.assertTrue(os.path.exists(os.path.join(jdir, jid + ".done")))
        h3.close()


@unittest.skipUnless(LINUX, "Linux only")
class JournalUnit(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="conmux-jr-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_records_torn_tail_done_set_and_final(self):
        j = journal.Journal.create(self.dir, "j1", {"job": "j1", "spec": {"op": "copy"}})
        self.assertEqual(stat.S_IMODE(os.stat(j.path).st_mode), 0o600)
        st = os.stat(__file__)
        for i in range(1000):
            j.done(0, b"d/f%d\xff" % i, journal.K_COPIED, i)
        j.part(1, b"/x/y.conmux-part")
        j.progress(1, b"big", 1 << 20, st)
        j.verified(1, b"m", 5)
        j.removed(1, b"m")
        j.sync()
        size = os.path.getsize(j.path)
        with open(j.path, "ab") as f:
            f.write(b"\x05\x00\x00\x00\x02abc")          # a torn record
        s = journal.load(j.path)
        self.assertEqual(s.valid, size)
        self.assertTrue(s.has(0, b"d/f999\xff"))
        self.assertFalse(s.has(0, b"d/f1000\xff"))
        self.assertTrue(s.has(1, b"m"))
        self.assertEqual(s.partial(1, b"big"), (1 << 20, st.st_size, st.st_mtime_ns, st.st_ino))
        j.close()
        j2 = journal.Journal.reopen(j.path, s.valid)
        j2.done(1, b"big", journal.K_COPIED, 7)
        j2.finish({"state": "done", "job": "j1"})
        self.assertTrue(j2.path.endswith(".done"))
        self.assertEqual(journal.read_final(j2.path)["state"], "done")
        s2 = journal.load(j2.path)
        self.assertIsNone(s2.partial(1, b"big"))
        self.assertEqual(s2.runs, 2)
        self.assertEqual(s2.final["state"], "done")

    def test_sorted_in_chunks_and_old_journals_removed(self):
        from array import array
        old = journal.SORT_CHUNK
        journal.SORT_CHUNK = 100
        try:
            rnd = random.Random(1)
            a = array("Q", (rnd.randrange(1 << 64) for _ in range(1050)))
            self.assertEqual(list(journal._sorted_array(a)), sorted(a))
        finally:
            journal.SORT_CHUNK = old
        j = journal.Journal.create(self.dir, "old", {"job": "old", "spec": {}})
        j.finish({"state": "done"})
        k = journal.Journal.create(self.dir, "new", {"job": "new", "spec": {}})
        k.finish({"state": "done"})
        os.utime(j.path, (time.time() - 8 * 86400,) * 2)
        self.assertEqual(journal.remove_old(self.dir), 1)
        self.assertEqual(journal.list_journals(self.dir)[1], [k.path])


if __name__ == "__main__":
    unittest.main()
