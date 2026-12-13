"""F5.2: archive jobs in the job host (``HostProc``, the host protocol):
pack then extract equal by sha256 for zip, tar.gz and tar.xz (names with
spaces, quotes, newlines and bytes that are not UTF-8, empty directories,
symbolic links, a sparse file that stays sparse), add to and delete from a
zip; the traversal tests (``../x``, ``/abs/x``, a symbolic link out of the
tree and a member through it, a hard link to an outside path, devices,
FIFOs, setuid bits: nothing written outside the target, every refusal
reported); the bomb tests (1 GB of zeros stopped by the limit without
writing it, 100 000 members stopped by the count limit, the ratio in the
question, "extract" answered by an attached client); ``kill -9`` of the
host during an extract and a resume equal to a clean extract; external
tools (a PATH without them hides their formats; fake tools are used with
the same checks); the host imports no UI module."""
import os
import signal
import stat
import struct
import tarfile
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import archives as A
    from tests.arc_support import ArcTree, T0, file_sha, tree_digest
    from conmux import proto
    from tests.jobs_support import HostProc, JobClient

FAKE_7Z = r'''#!/usr/bin/env python3
# a stand-in for 7z in tests: a ".7z" here is the 7z magic followed by a zip
import os, sys, zipfile, io, stat
args = sys.argv[1:]
cmd = args[0]
path = args[-1] if cmd != "x" or not any(a == "-so" for a in args) else args[args.index("--") + 1]
def zf(p):
    with open(p, "rb") as f:
        data = f.read()
    return zipfile.ZipFile(io.BytesIO(data[6:]))
if cmd == "l":
    for i in zf(path).infolist():
        print("Path = %s\nFolder = %s\nSize = %d\nModified = 2023-11-14 22:13:20\n" % (
            i.filename.rstrip("/"), "+" if i.is_dir() else "-", i.file_size))
elif cmd == "x" and "-so" in args:
    member = args[args.index("--") + 2]
    sys.stdout.buffer.write(zf(path).read(member))
elif cmd == "x":
    out = [a[2:] for a in args if a.startswith("-o")][0]
    z = zf(path)
    for i in z.infolist():
        z.extract(i, out)
    os.mkfifo(os.path.join(out, "evil.fifo"))
    p = os.path.join(out, "setuid.sh")
    with open(p, "wb") as f:
        f.write(b"#!/bin/sh\n")
    os.chmod(p, 0o4755)
else:
    sys.exit(2)
'''


@unittest.skipUnless(LINUX, "Linux only")
class Base(unittest.TestCase):
    extra_env = None

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.t = ArcTree()
        self.addCleanup(self.t.close)
        self.host = HostProc(self.env, "a", extra_env=self.extra_env)
        self.addCleanup(self.host.close)

    def run_job(self, op, sources, target=None, state="done", **opts):
        jid = self.host.start(op, sources, target, **opts)
        s = self.host.wait_state(jid, "done", "failed", "cancelled", timeout=120)
        self.assertEqual(s["state"], state, (s, self.host.file_events(jid), self.host.log()))
        return jid, s

    def events(self, jid):
        return [(e.get("error"), e.get("path")) for e in self.host.file_events(jid)]

    def messages(self, jid):
        return [(e.get("error"), e.get("path"), e.get("message")) for e in self.host.file_events(jid)]

    def outdir(self, name):
        p = self.t.path(name)
        os.mkdir(p)
        return p


class RoundTrip(Base):
    def test_pack_then_extract_equal(self):
        src = self.t.sample()
        want = tree_digest(src)
        for fmt in ("zip", "tar.gz", "tar.xz"):
            arc = self.t.path("out." + fmt)
            jid, s = self.run_job("pack", [src], arc)
            self.assertEqual(s["errors"], 0, self.events(jid))
            out = self.outdir("x-" + fmt)
            jid, s = self.run_job("extract", [arc], out)
            self.assertEqual(s["errors"], 0, self.events(jid))
            got = tree_digest(os.path.join(out, b"src"))
            self.assertEqual(got, want, fmt)
            sp = os.path.join(out, b"src", b"sparse.img")
            self.assertLess(os.stat(sp).st_blocks * 512, 1 << 20, fmt)   # holes stay holes
            # the archive reads back in the browser too
            a = A.Arc((arc,))
            self.addCleanup(a.close)
            self.assertEqual(a.read(b"src/plain.txt", 0, 6)[3], b"hello\n")

    def test_zip_add_and_delete(self):
        src = self.t.sample()
        arc = self.t.path("z.zip")
        self.run_job("pack", [src], arc)
        extra = self.t.write("more/new file.txt", b"added\n" * 1000)
        self.t.write("more/sub/deep.bin", os.urandom(50000))
        jid, s = self.run_job("zip-add", [os.path.dirname(extra)], arc, dir="src/sub")
        self.assertEqual(s["errors"], 0, self.events(jid))
        out = self.outdir("x1")
        self.run_job("extract", [arc], out)
        want = tree_digest(src)
        self.assertEqual(file_sha(os.path.join(out, b"src/sub/more/new file.txt")), file_sha(extra))
        got = tree_digest(os.path.join(out, b"src"))
        for k in list(got):
            if k.startswith(b"sub/more"):
                del got[k]
        self.assertEqual(got, want)
        import zipfile
        with zipfile.ZipFile(os.fsdecode(arc)) as z:
            self.assertIsNone(z.testzip())
        jid, s = self.run_job("zip-delete", [arc], members=["src/sub/more", "src/plain.txt"])
        self.assertIn("deleted", s["message"])
        out = self.outdir("x2")
        self.run_job("extract", [arc], out)
        self.assertFalse(os.path.lexists(os.path.join(out, b"src/plain.txt")))
        self.assertFalse(os.path.lexists(os.path.join(out, b"src/sub/more")))
        got = tree_digest(os.path.join(out, b"src"))
        del want[b"plain.txt"]
        self.assertEqual(got, want)
        with zipfile.ZipFile(os.fsdecode(arc)) as z:
            self.assertIsNone(z.testzip())
        self.run_job("zip-delete", [arc], state="failed", members=["nope"])

    def test_extract_selection_and_base(self):
        src = self.t.sample()
        arc = self.t.path("s.tar.gz")
        self.run_job("pack", [src], arc)
        out = self.outdir("sel")
        self.run_job("extract", [arc], out, base="src/sub", members=["deeper"])
        self.assertEqual(sorted(os.listdir(out)), [b"deeper"])
        self.assertEqual(file_sha(os.path.join(out, b"deeper/data.bin")),
                         file_sha(os.path.join(src, b"sub/deeper/data.bin")))

    def test_existing_target_question_and_overwrite(self):
        arc = self.t.zipw([(b"a.txt", b"new content", 0o100644)])
        out = self.outdir("ex")
        with open(os.path.join(out, b"a.txt"), "wb") as f:
            f.write(b"old")
        self.host.must("attached", n=1)
        jid = self.host.start("extract", [arc], out)
        self.host.wait(lambda: any(k[0] == jid for k in self.host.questions), what="question")
        (j, q), ev = next(iter(self.host.questions.items()))
        self.assertEqual(ev["type"], "exists")
        self.host.must("answer", job=jid, question=q, answer="overwrite")
        self.host.wait_state(jid, "done")
        with open(os.path.join(out, b"a.txt"), "rb") as f:
            self.assertEqual(f.read(), b"new content")


class Traversal(Base):
    def test_hostile_tar_writes_nothing_outside(self):
        outside = self.t.path("outside")
        os.mkdir(outside)
        victim = self.t.write("outside/victim", b"keep")
        members = [
            (b"../x", tarfile.REGTYPE, b"dotdot", 0o644),
            (b"a/../../y", tarfile.REGTYPE, b"dotdot2", 0o644),
            (b"/abs/x", tarfile.REGTYPE, b"absolute", 0o644),
            (b"link", tarfile.SYMTYPE, outside, 0o777),
            (b"link/file", tarfile.REGTYPE, b"through the link", 0o644),
            (b"link/victim", tarfile.REGTYPE, b"overwrite via link", 0o644),
            (b"hard", tarfile.LNKTYPE, victim, 0o644),
            (b"hard2", tarfile.LNKTYPE, b"../outside/victim", 0o644),
            (b"dev", tarfile.CHRTYPE, b"", 0o666),
            (b"fifo", tarfile.FIFOTYPE, b"", 0o644),
            (b"suid", tarfile.REGTYPE, b"#!/bin/sh\n", 0o6755),
            (b"d", tarfile.DIRTYPE, b"", 0o1777),
            (b"inner", tarfile.SYMTYPE, b"d", 0o777),
            (b"inner/f", tarfile.REGTYPE, b"through an inside link", 0o644),
            (b"ok.txt", tarfile.REGTYPE, b"fine", 0o644),
            (b"okhard", tarfile.LNKTYPE, b"ok.txt", 0o644),
        ]
        arc = self.t.tar_members(members, "tar.gz", "evil.tar.gz")
        before = sorted(os.listdir(outside))
        out = self.outdir("target")
        jid, s = self.run_job("extract", [arc], out)
        self.assertEqual(sorted(os.listdir(outside)), before)
        with open(victim, "rb") as f:
            self.assertEqual(f.read(), b"keep")
        self.assertFalse(os.path.lexists(self.t.path("x")))
        self.assertFalse(os.path.lexists(self.t.path("y")))
        names = sorted(os.listdir(out))
        self.assertEqual(names, [b"abs", b"d", b"inner", b"link", b"ok.txt", b"okhard", b"suid"])
        self.assertTrue(os.path.islink(os.path.join(out, b"link")))
        self.assertEqual(os.readlink(os.path.join(out, b"link")), outside)
        with open(os.path.join(out, b"abs/x"), "rb") as f:
            self.assertEqual(f.read(), b"absolute")
        self.assertEqual(os.stat(os.path.join(out, b"okhard")).st_ino,
                         os.stat(os.path.join(out, b"ok.txt")).st_ino)
        mode = os.stat(os.path.join(out, b"suid")).st_mode
        self.assertFalse(mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX))
        self.assertFalse(os.stat(os.path.join(out, b"d")).st_mode & stat.S_ISVTX)
        self.assertEqual(os.listdir(os.path.join(out, b"d")), [])
        codes = {}
        for code, path in self.events(jid):
            codes.setdefault(code, []).append(os.fsencode(path))
        self.assertEqual(len(codes["unsafe-path"]), 5, codes)       # ../x, a/../../y, 3 links
        self.assertEqual(len(codes["unsafe-link"]), 2, codes)
        self.assertEqual(len(codes["special"]), 2, codes)
        self.assertEqual(len(codes["absolute-path"]), 1, codes)
        self.assertFalse([n for n in os.listdir(out) if n.endswith(b".conmux-part")])

    def test_hostile_zip(self):
        outside = self.t.path("outside2")
        os.mkdir(outside)
        arc = self.t.zipw([(b"../escape", b"x", 0o100644), (b"l", outside, 0o120777),
                           (b"l/in", b"y", 0o100644), (b"/root.txt", b"r", 0o104755),
                           (b"good/file", b"g", 0o100644)], "evil.zip")
        out = self.outdir("t2")
        jid, s = self.run_job("extract", [arc], out)
        self.assertEqual(os.listdir(outside), [])
        self.assertFalse(os.path.lexists(self.t.path("escape")))
        self.assertEqual(sorted(os.listdir(out)), [b"good", b"l", b"root.txt"])
        self.assertFalse(os.stat(os.path.join(out, b"root.txt")).st_mode & stat.S_ISUID)
        self.assertEqual(sorted(c for c, p in self.events(jid)),
                         ["absolute-path", "unsafe-path", "unsafe-path"], self.messages(jid))


class Bombs(Base):
    extra_env = {"CONMUX_JOB_BATCH_FILES": "64"}

    def zeros_zip(self, lie=False):
        p = self.t.path("zeros.zip")
        z0 = bytes(1 << 20)
        with open(p, "wb") as f:
            z = A.ZipWriter(f)
            e = z.begin(b"zeros.bin", 0o100644, T0, 8, 1 << 30, level=1)
            for _ in range(1024):
                z.write(e, z0)
            z.end(e)
            z.close()
        if lie:                             # the directories say 1000 bytes
            with open(p, "r+b") as f:
                data = f.read()
                cd = data.rfind(b"PK\x01\x02")
                f.seek(cd + 24)
                f.write(struct.pack("<I", 1000))
                f.seek(22)
                f.write(struct.pack("<I", 1000))
        return p

    def test_one_gigabyte_of_zeros_is_stopped_without_writing_it(self):
        out = self.outdir("z")
        jid, s = self.run_job("extract", [self.zeros_zip()], out, unattended="skip")
        self.assertEqual(os.listdir(out), [])
        self.assertEqual(s["skipped"], 1)
        self.assertLess(s["bytes"], 1 << 20)
        q = [e for e in self.host.events if e.get("kind") == "question" or
             (e.get("kind") == "state" and e.get("job") == jid)]
        self.assertTrue(q)
        # the same archive with the member limit: asked, and the ratio is in the question
        self.host.must("attached", n=1)
        out2 = self.outdir("z2")
        jid = self.host.start("extract", [self.zeros_zip()], out2, max_member=100 << 20)
        self.host.wait(lambda: any(k[0] == jid for k in self.host.questions), what="question")
        ev = [v for k, v in self.host.questions.items() if k[0] == jid][0]
        self.assertEqual(ev["type"], "limit")
        self.assertEqual(ev["info"]["reason"], "member")
        self.assertGreater(ev["info"]["ratio"], 200)
        self.host.must("answer", job=jid, question=ev["question"], answer="skip")
        s = self.host.wait_state(jid, "done")
        self.assertEqual(os.listdir(out2), [])

    def test_lying_sizes_are_caught_while_writing(self):
        out = self.outdir("lie")
        jid, s = self.run_job("extract", [self.zeros_zip(lie=True)], out, unattended="skip")
        self.assertEqual([n for n in os.listdir(out) if not n.endswith(b".conmux-part")], [])
        self.assertLess(s["bytes"], 64 << 20)

    def test_tar_gz_bomb_ratio(self):
        p = self.t.path("zeros.tar.gz")
        import gzip
        with gzip.open(p, "wb", compresslevel=1) as f:
            w = A.TarWriter(f)
            w.header(b"zeros", A.T_FILE, 0o644, 1 << 30, T0)
            z = bytes(1 << 20)
            for _ in range(1024):
                w.write(z)
            w.end_member()
            w.close()
        out = self.outdir("tg")
        jid, s = self.run_job("extract", [p], out, unattended="skip")
        self.assertEqual([n for n in os.listdir(out) if not n.endswith(b".conmux-part")], [])
        self.assertLess(s["bytes"], 64 << 20)
        self.assertEqual(s["skipped"], 1)

    def test_member_count_limit(self):
        p = self.t.path("many.tar")
        with open(p, "wb") as f:
            w = A.TarWriter(f)
            for k in range(100000):
                w.header(b"d%d/m%06d" % (k // 1000, k), A.T_FILE, 0o644, 0, T0)
                w.end_member()
            w.close()
        out = self.outdir("cnt")
        jid, s = self.run_job("extract", [p], out, unattended="skip", max_count=1000)
        n = sum(len(fs) for _d, _ds, fs in os.walk(out))
        self.assertEqual(n, 1000)
        self.assertEqual(s["skipped"], 1)
        # attached and answered "extract": the rest follows
        self.host.must("attached", n=1)
        out2 = self.outdir("cnt2")
        jid = self.host.start("extract", [p], out2, max_count=1000)
        self.host.wait(lambda: any(k[0] == jid for k in self.host.questions), timeout=120,
                       what="question")
        ev = [v for k, v in self.host.questions.items() if k[0] == jid][0]
        self.assertEqual((ev["type"], ev["info"]["reason"]), ("limit", "count"))
        self.host.must("answer", job=jid, question=ev["question"], answer="extract")
        self.host.wait_state(jid, "done", timeout=300)
        n = sum(len(fs) for _d, _ds, fs in os.walk(out2))
        self.assertEqual(n, 100000)


class Resume(Base):
    extra_env = {"CONMUX_JOB_BATCH_FILES": "16"}

    def test_kill_9_during_extract_then_resume_equals_a_clean_extract(self):
        src = self.t.path("big")
        os.mkdir(src)
        for k in range(300):
            self.t.write("big/d%d/f%03d.bin" % (k % 7, k), os.urandom(30000 + k * 97))
        self.t.write("big/huge.bin", os.urandom(24 << 20))
        for fmt in ("tar.gz", "zip"):
            arc = self.t.path("r." + fmt)
            if fmt == "zip":
                jid, s = self.run_job("pack", [src], arc)
            else:
                arc = self.t.tar(src, fmt, "r." + fmt)
            clean = self.outdir("clean-" + fmt)
            self.run_job("extract", [arc], clean)
            out = self.outdir("killed-" + fmt)
            jid = self.host.start("extract", [arc], out, limit=12 << 20)
            self.host.wait(lambda: self.host.states.get(jid, {}).get("files", 0) >= 60,
                           timeout=120, what="progress")
            self.host.kill()
            self.host = HostProc(self.env, "a", extra_env=self.extra_env)
            self.addCleanup(self.host.close)
            res = self.host.must("list")
            mine = [j for j in res["jobs"] if j["job"] == jid]
            self.assertEqual(mine[0]["state"], "interrupted")
            self.host.must("control", job=jid, action="resume")
            s = self.host.wait_state(jid, "done", "failed", timeout=120)
            self.assertEqual(s["state"], "done", (s, self.host.file_events(jid)))
            self.assertIn("resumed", s["message"])
            self.assertEqual(tree_digest(out), tree_digest(clean), fmt)
            self.assertFalse([f for d, ds, fs in os.walk(out) for f in fs
                              if f.endswith(b".conmux-part")])


class Cancel(Base):
    def test_cancel_leaves_no_part_and_no_half_file(self):
        src = self.t.path("c")
        os.mkdir(src)
        self.t.write("c/huge.bin", os.urandom(64 << 20))
        arc = self.t.tar(src, "tar.gz", "c.tar.gz")
        out = self.outdir("cx")
        jid = self.host.start("extract", [arc], out, limit=4 << 20)
        self.host.wait(lambda: self.host.states.get(jid, {}).get("bytes", 0) > (1 << 20),
                       timeout=60, what="progress")
        self.host.must("control", job=jid, action="pause")
        self.host.wait_state(jid, "paused")
        self.host.must("control", job=jid, action="cancel")
        self.host.wait_state(jid, "cancelled")
        left = [f for d, ds, fs in os.walk(out) for f in fs]
        self.assertEqual(left, [])


class Tools(Base):
    def test_missing_tools_hide_formats(self):
        empty = self.t.path("nobin")
        os.mkdir(empty)
        self.host.close()
        self.host = HostProc(self.env, "a", extra_env={"PATH": os.fsdecode(empty)})
        self.addCleanup(self.host.close)
        src = self.t.sample()
        ok, res = self.host.request("start", spec={"op": "pack", "sources": [os.fsdecode(src)],
                                                   "target": os.fsdecode(self.t.path("x.7z"))})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "unsupported")
        fake = self.t.write("f.7z", b"7z\xbc\xaf\x27\x1c" + bytes(64))
        out = self.outdir("t7")
        jid, s = self.run_job("extract", [fake], out)
        self.assertEqual([c for c, p in self.events(jid)], ["not-archive"])
        # the zip / tar formats still work with no tool at all
        jid, s = self.run_job("pack", [src], self.t.path("plain.tar.xz"))
        self.assertEqual(s["errors"], 0)

    def test_fake_7z_extract_is_checked_like_our_own(self):
        bindir = self.t.path("bin")
        os.mkdir(bindir)
        tool = os.path.join(bindir, b"7z")
        with open(tool, "w") as f:
            f.write(FAKE_7Z)
        os.chmod(tool, 0o755)
        self.host.close()
        self.host = HostProc(self.env, "a", extra_env={
            "PATH": os.fsdecode(bindir) + ":" + os.environ.get("PATH", "/usr/bin:/bin")})
        self.addCleanup(self.host.close)
        z = self.t.zipw([(b"top/a.txt", b"from 7z", 0o100644), (b"top/sub/", b"", 0o40755)], "in.zip")
        with open(z, "rb") as f:
            blob = b"7z\xbc\xaf\x27\x1c" + f.read()
        arc = self.t.write("t.7z", blob)
        out = self.outdir("o7")
        jid, s = self.run_job("extract", [arc], out)
        self.assertEqual(sorted(os.listdir(out)), [b"setuid.sh", b"top"])
        with open(os.path.join(out, b"top/a.txt"), "rb") as f:
            self.assertEqual(f.read(), b"from 7z")
        self.assertFalse(os.stat(os.path.join(out, b"setuid.sh")).st_mode & stat.S_ISUID)
        self.assertIn("special", [c for c, p in self.events(jid)], (self.messages(jid), self.host.log()))
        self.assertFalse([n for n in os.listdir(out) if n.startswith(b".conmux-x-")])


@unittest.skipUnless(LINUX, "Linux only")
class ThroughServer(unittest.TestCase):
    def test_extract_through_the_server_and_read_only_refused(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        env.apply()
        t = ArcTree()
        self.addCleanup(t.close)
        srv = support.ServerProc(env, "aj")
        self.addCleanup(srv.stop)
        c = JobClient(srv.socket)
        self.addCleanup(c.close)
        c.hello()
        arc = t.zipw([(b"d/a.txt", b"through the server", 0o100644)])
        out = t.path("o")
        os.mkdir(out)
        c.job(proto.JR_WATCH, {"on": True})
        spec = {"op": "extract", "sources": [os.fsdecode(arc)], "target": os.fsdecode(out),
                "options": {}}
        ok, res = c.job(proto.JR_START, spec)
        self.assertTrue(ok, res)
        pid = c.ok("job-status")["pid"]

        def kill_host():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            support.wait_exit(pid)
        self.addCleanup(kill_host)
        s = c.wait_job(res["job"], "done", "failed", timeout=60)
        self.assertEqual(s["state"], "done")
        with open(os.path.join(out, b"d/a.txt"), "rb") as f:
            self.assertEqual(f.read(), b"through the server")
        ro = JobClient(srv.socket)
        self.addCleanup(ro.close)
        ro.hello(readonly=True)
        ok, res = ro.job(proto.JR_START, dict(spec, op="pack", target=os.fsdecode(t.path("p.zip"))))
        self.assertEqual((ok, res["error"]), (False, "read-only"))


class Process(Base):
    def test_host_imports_no_ui_module_after_archive_jobs(self):
        arc = self.t.zipw([(b"a", b"b", 0o100644)])
        out = self.outdir("m")
        self.run_job("extract", [arc], out)
        mods = self.host.must("status")["modules"]
        self.assertIn("conmux.jobops_archive", mods)
        self.assertFalse([m for m in mods if m.startswith(("console_ui", "conmux.client"))])


if __name__ == "__main__":
    unittest.main()
