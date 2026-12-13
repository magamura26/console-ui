"""F2.1: the job host process and its copy engine, through the host
protocol (``HostProc``) and through a real server (``JobClient``): copies
equal by sha256 (large, sparse, a tree with odd names, symbolic links,
FIFOs, hard links, xattrs, modes and ns times), moves on one file system
(renames) and across two (copy, verify, then the source goes), delete
without following links, the trash, mkdir/chmod/chown/symlink, checksums;
JOB_* routing, read-only rules, the host's ``sys.modules``, a host that
outlives its server, and no CPU while idle."""
import hashlib
import os
import stat
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import jobhost, proto
    from tests.fs_support import Tree
    from tests.jobs_support import HostProc, JobClient, pause, sha256, tree_state

SHM = "/dev/shm"


def _xattr_ok(path):
    try:
        os.setxattr(path, "user.conmux.probe", b"1")
        os.removexattr(path, "user.conmux.probe")
        return True
    except OSError:
        return False


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _write(path, data, mode=None):
    with open(path, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(path, mode)


@unittest.skipUnless(LINUX, "Linux only")
class HostTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-job-")
        self.addCleanup(self.tree.close)
        self.host = HostProc(self.env, "t")
        self.addCleanup(self.host.close)

    def run_job(self, op, sources=(), target=None, state="done", **opts):
        jid = self.host.start(op, sources, target, **opts)
        s = self.host.wait_state(jid, "done", "failed", "cancelled")
        self.assertEqual(s["state"], state, (s, self.host.file_events(jid), self.host.log()))
        return jid, s


class Copy(HostTest):
    def test_large_file_equal_and_metadata_kept(self):
        src = self.tree.path("big.bin")
        data = os.urandom(1 << 20) * 20 + b"tail"          # > LARGE: copied in steps
        _write(src, data, 0o640)
        os.utime(src, ns=(1500000000123456789, 1600000000987654321))
        xattr = _xattr_ok(src)
        if xattr:
            os.setxattr(src, "user.conmux.test", b"value")
        dst = self.tree.mkdir("out")
        jid, s = self.run_job("copy", [src], dst)
        out = os.path.join(dst, b"big.bin")
        a, b = os.stat(src), os.stat(out)           # before reading changes the atime
        self.assertEqual(sha256(out), hashlib.sha256(data).hexdigest())
        self.assertEqual(stat.S_IMODE(b.st_mode), 0o640)
        self.assertEqual(b.st_mtime_ns, a.st_mtime_ns)
        self.assertEqual(b.st_atime_ns, 1500000000123456789)
        if xattr:
            self.assertEqual(os.getxattr(out, "user.conmux.test"), b"value")
        self.assertEqual(s["files"], 1)
        self.assertEqual(s["bytes"], len(data))
        self.assertEqual(s["bytes_total"], len(data))
        self.assertFalse([n for n in os.listdir(dst) if n.endswith(b".conmux-part")])

    def test_sparse_file_stays_sparse(self):
        src = self.tree.path("sparse.img")
        with open(src, "wb") as f:
            f.write(b"head")
            f.seek(64 << 20)
            f.write(b"middle")
            f.truncate(200 << 20)                   # a trailing hole
        st = os.stat(src)
        if st.st_blocks * 512 >= st.st_size:
            self.skipTest("the file system does not keep holes")
        dst = self.tree.mkdir("out")
        self.run_job("copy", [src], dst)
        out = os.path.join(dst, b"sparse.img")
        o = os.stat(out)
        self.assertEqual(o.st_size, st.st_size)
        self.assertLess(o.st_blocks * 512, 1 << 20)
        self.assertEqual(sha256(out), sha256(src))

    def test_small_sparse_file(self):
        src = self.tree.path("small-sparse")
        with open(src, "wb") as f:
            f.seek(1 << 20)
            f.write(b"x")
        dst = self.tree.mkdir("out")
        self.run_job("copy", [src], dst)
        self.assertEqual(sha256(os.path.join(dst, b"small-sparse")), sha256(src))

    def test_tree_with_odd_names_links_fifo_hardlinks(self):
        root = self.tree.bpath("src")
        os.mkdir(root)
        names = [b"plain", b"with space", b"new\nline", b"\xff\xfe-not-utf8", b"-dash",
                 "ünïcödé".encode(), b"x" * 255]
        for i, n in enumerate(names):
            _write(os.path.join(root, n), os.urandom(100 + i * 1000))
        sub = os.path.join(root, b"sub\xe9")
        os.makedirs(os.path.join(sub, b"deep", b"er"))
        _write(os.path.join(sub, b"deep", b"er", b"f"), b"deep file")
        os.mkdir(os.path.join(root, b"empty"))
        os.chmod(os.path.join(root, b"empty"), 0o750)
        os.symlink(b"plain", os.path.join(root, b"rel-link"))
        os.symlink(b"/etc/hostname", os.path.join(root, b"abs-link"))
        os.symlink(b"nowhere", os.path.join(root, b"broken-link"))
        os.symlink(b"sub\xe9", os.path.join(root, b"dir-link"))
        os.mkfifo(os.path.join(root, b"fifo"), 0o604)
        os.link(os.path.join(root, b"plain"), os.path.join(root, b"hard"))
        ro = os.path.join(root, b"readonly")
        _write(ro, b"read only")
        xattr = _xattr_ok(os.path.join(root, b"plain"))
        if xattr:
            os.setxattr(ro, "user.k", b"v")
        os.chmod(ro, 0o444)
        dst = self.tree.mkdir("dst")
        jid, s = self.run_job("copy", [root], dst)
        a = tree_state(root)
        b = tree_state(os.path.join(dst, b"src"))
        self.assertEqual(sorted(a), sorted(b))
        for rel in a:
            self.assertEqual(a[rel], b[rel], rel)
        out = os.path.join(dst, b"src")
        self.assertEqual(os.stat(os.path.join(out, b"plain")).st_ino,
                         os.stat(os.path.join(out, b"hard")).st_ino)     # hard link kept
        self.assertTrue(stat.S_ISFIFO(os.lstat(os.path.join(out, b"fifo")).st_mode))
        self.assertEqual(s["errors"], 0, self.host.file_events(jid))
        self.assertEqual(s["files"], s["files_total"])
        if xattr:
            self.assertEqual(os.getxattr(os.path.join(out, b"readonly"), "user.k"), b"v")

    def test_copy_as_new_name_and_several_into_new_dir(self):
        a = self.tree.file("a", b"aaa")
        b = self.tree.file("b", b"bbb")
        self.run_job("copy", [a], self.tree.bpath("renamed"))
        with open(self.tree.bpath("renamed"), "rb") as f:
            self.assertEqual(f.read(), b"aaa")
        self.run_job("copy", [a, b], self.tree.bpath("newdir"))
        self.assertEqual(sorted(os.listdir(self.tree.bpath("newdir"))), [b"a", b"b"])

    def test_existing_target_options(self):
        src = self.tree.mkdir("s")
        _write(os.path.join(src, b"f"), b"new")
        dst = self.tree.mkdir("d")
        os.mkdir(os.path.join(dst, b"s"))
        old = os.path.join(dst, b"s", b"f")
        _write(old, b"old")
        jid, s = self.run_job("copy", [src], dst, overwrite="skip")
        self.assertEqual(s["skipped"], 1)
        self.assertEqual(_read(old), b"old")
        os.utime(old, ns=(0, 4000000000 * 10 ** 9))           # target newer
        jid, s = self.run_job("copy", [src], dst, overwrite="newer")
        self.assertEqual(_read(old), b"old")
        jid, s = self.run_job("copy", [src], dst, overwrite="overwrite")
        self.assertEqual(_read(old), b"new")
        jid, s = self.run_job("copy", [src], dst, overwrite="rename")
        self.assertEqual(_read(os.path.join(dst, b"s", b"f (2)")), b"new")
        jid = self.host.start("copy", [src], dst)             # ask (F2.3): a question
        self.host.wait(lambda: any(k[0] == jid for k in self.host.questions), what="question")
        st = self.host.wait_state(jid, "waiting")
        q = st["questions"][0]
        self.assertEqual(q["type"], "exists")
        self.host.must("answer", job=jid, question=q["question"], answer="skip")
        self.assertEqual(self.host.wait_state(jid, "done")["skipped"], 1)

    def test_refuses_copy_into_itself_and_bad_specs(self):
        src = self.tree.mkdir("s")
        ok, res = self.host.request("start", spec={"op": "copy", "sources": [os.fsdecode(src)],
                                                   "target": os.fsdecode(src) + "/inner"})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "into-itself")
        for spec in ({"op": "nope"}, {"op": "copy", "sources": ["rel"], "target": "/tmp"},
                     {"op": "delete", "sources": ["/"]}, {"op": "copy", "sources": []},
                     {"op": "chown", "sources": ["/tmp"], "options": {"uid": 0}}
                     if os.getuid() else {"op": "nope"}):
            ok, res = self.host.request("start", spec=spec)
            self.assertFalse(ok, spec)

    def test_copy_and_move_to_a_9p_mount(self):
        # WSL: /mnt/<drive> is 9p (drvfs); a file renamed there while open
        # could not be found by its new name. Runs when the repository
        # itself lives on such a mount (a temp dir of its own, removed after).
        from conmux import fs
        if fs.fs_type(os.fsencode(support.ROOT)) not in ("9p", "drvfs", "v9fs"):
            self.skipTest("the repository is not on a 9p mount")
        import shutil
        import tempfile
        out = tempfile.mkdtemp(prefix=".conmux-job-test-", dir=support.ROOT).encode()
        self.addCleanup(shutil.rmtree, out, True)
        src = self.tree.mkdir("s")
        _write(os.path.join(src, b"small"), os.urandom(5000))
        _write(os.path.join(src, b"large"), os.urandom(9 << 20))
        before = tree_state(src)
        self.run_job("move", [src], out)
        after = tree_state(os.path.join(out, b"s"))
        self.assertEqual(sorted(after), sorted(before))
        for rel in before:
            if "sha" in before[rel]:
                self.assertEqual(after[rel]["sha"], before[rel]["sha"])
        self.assertFalse(os.path.exists(src))

    def test_verify_by_checksum(self):
        src = self.tree.mkdir("s")
        _write(os.path.join(src, b"small"), os.urandom(5000))
        _write(os.path.join(src, b"large"), os.urandom(9 << 20))
        dst = self.tree.mkdir("d")
        self.run_job("copy", [src], dst, verify="sha256")
        self.assertEqual(tree_state(src), tree_state(os.path.join(dst, b"s")))


class Move(HostTest):
    def test_move_on_one_file_system_is_a_rename(self):
        src = self.tree.mkdir("s")
        _write(os.path.join(src, b"f"), b"data")
        ino = os.stat(src).st_ino
        dst = self.tree.mkdir("d")
        self.run_job("move", [src], dst)
        self.assertFalse(os.path.exists(src))
        self.assertEqual(os.stat(os.path.join(dst, b"s")).st_ino, ino)

    def test_move_merges_into_an_existing_directory(self):
        src = self.tree.mkdir("s")
        os.mkdir(os.path.join(src, b"sub"))
        _write(os.path.join(src, b"sub", b"a"), b"a")
        _write(os.path.join(src, b"b"), b"b")
        dst = self.tree.mkdir("d")
        os.makedirs(os.path.join(dst, b"s", b"sub"))
        _write(os.path.join(dst, b"s", b"sub", b"keep"), b"k")
        self.run_job("move", [src], dst)
        self.assertFalse(os.path.exists(src))
        self.assertEqual(sorted(os.listdir(os.path.join(dst, b"s", b"sub"))), [b"a", b"keep"])

    def test_move_across_file_systems(self):
        if not os.path.isdir(SHM) or os.stat(SHM).st_dev == os.stat(self.tree.root).st_dev:
            self.skipTest("no second file system")
        import tempfile
        import shutil
        other = tempfile.mkdtemp(prefix="conmux-job-", dir=SHM)
        self.addCleanup(shutil.rmtree, other, True)
        src = self.tree.mkdir("s")
        for i in range(30):
            _write(os.path.join(src, b"f%d" % i), os.urandom(1000 * i))
        os.mkdir(os.path.join(src, b"sub"))
        _write(os.path.join(src, b"sub", b"big"), os.urandom(10 << 20))
        os.symlink(b"f1", os.path.join(src, b"link"))
        before = tree_state(src)
        self.run_job("move", [src], other.encode())
        self.assertFalse(os.path.exists(src))
        after = tree_state(os.path.join(other.encode(), b"s"))
        self.assertEqual(sorted(before), sorted(after))
        for rel in before:
            if "sha" in before[rel]:
                self.assertEqual(before[rel]["sha"], after[rel]["sha"], rel)

    def test_move_keeps_a_source_that_changed(self):
        # unit level: _remove_source refuses a source whose inode, size or
        # mtime differs from what was copied
        h = jobhost.Host("u", listen=False)
        f = self.tree.file("f", b"one")
        st = os.lstat(f)
        _write(f, b"changed!")

        class J(object):
            errs = []

            def file_error(self, idx, rel, exc, skipped=True):
                self.errs.append(exc)
        j = J()
        dfd = os.open(self.tree.root, os.O_RDONLY)
        try:
            self.assertFalse(h._remove_source(j, 0, b"f", dfd, "f", st))
        finally:
            os.close(dfd)
        self.assertTrue(os.path.exists(f))
        self.assertEqual(j.errs[0].code, "changed")


class Delete(HostTest):
    def test_delete_tree_never_follows_links(self):
        outside = self.tree.mkdir("outside")
        _write(os.path.join(outside, b"precious"), b"keep me")
        victim = self.tree.mkdir("victim")
        os.makedirs(os.path.join(victim, b"a", b"b"))
        _write(os.path.join(victim, b"a", b"b", b"f"), b"x")
        os.symlink(outside, os.path.join(victim, b"link-to-outside"))
        os.symlink(outside, os.path.join(victim, b"a", b"another"))
        os.chmod(os.path.join(victim, b"a", b"b"), 0o500)      # read-only dir: unlink fails
        jid, s = self.run_job("delete", [victim])
        self.assertTrue(os.path.exists(os.path.join(outside, b"precious")))
        self.assertGreaterEqual(s["errors"], 1)                # the file in the read-only dir
        os.chmod(os.path.join(victim, b"a", b"b"), 0o700)
        jid, s = self.run_job("delete", [victim])
        self.assertFalse(os.path.lexists(victim))
        self.assertEqual(s["errors"], 0)
        self.assertTrue(os.path.exists(os.path.join(outside, b"precious")))

    def test_delete_a_symlink_to_a_directory_removes_the_link_only(self):
        d = self.tree.mkdir("d")
        _write(os.path.join(d, b"f"), b"x")
        link = self.tree.bpath("l")
        os.symlink(d, link)
        self.run_job("delete", [link])
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.exists(os.path.join(d, b"f")))

    def test_trash(self):
        data_home = self.tree.mkdir("xdg-data")
        self.host.close()
        self.host = HostProc(self.env, "t2", extra_env={"XDG_DATA_HOME": os.fsdecode(data_home)})
        self.addCleanup(self.host.close)
        f = self.tree.file(os.fsdecode(b"to-trash \xff"), b"bye")
        self.run_job("delete", [f], trash=True)
        self.assertFalse(os.path.lexists(f))
        files = os.listdir(os.path.join(data_home, b"Trash", b"files"))
        self.assertEqual(files, [b"to-trash \xff"])
        info = _read(os.path.join(data_home, b"Trash", b"info", b"to-trash \xff.trashinfo"))
        self.assertIn(b"[Trash Info]\nPath=", info)
        self.assertIn(b"to-trash%20%FF", info)
        self.assertIn(b"DeletionDate=", info)
        g = self.tree.file(os.fsdecode(b"to-trash \xff"), b"again")             # same name: a second entry
        self.run_job("delete", [g], trash=True)
        self.assertEqual(len(os.listdir(os.path.join(data_home, b"Trash", b"files"))), 2)


class Small(HostTest):
    def test_mkdir_symlink_chmod_chown(self):
        d = self.tree.bpath("new", "deeper")
        self.run_job("mkdir", target=d, parents=True, mode=0o750)
        self.assertTrue(os.path.isdir(d))
        link = self.tree.bpath("lnk")
        self.run_job("symlink", target=link, link_to="new/deeper")
        self.assertEqual(os.readlink(link), b"new/deeper")
        f = os.path.join(d, b"f")
        _write(f, b"x", 0o600)
        self.run_job("chmod", [self.tree.bpath("new")], recursive=True, set=0o044)
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o644)
        self.run_job("chmod", [f], mode=0o400)
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o400)
        self.run_job("chown", [f], uid=os.getuid(), gid=os.getgid())
        if os.getuid() != 0:
            ok, res = self.host.request("start", spec={"op": "chown", "sources": [os.fsdecode(f)],
                                                       "options": {"uid": 0}})
            self.assertFalse(ok)
            self.assertEqual(res["error"], "permission")

    def test_checksum_job_and_output_file(self):
        root = self.tree.mkdir("c")
        files = {}
        for n in (b"a", b"b b", b"c\xff"):
            data = os.urandom(3000)
            _write(os.path.join(root, n), data)
            files[os.path.join(root, n)] = hashlib.sha256(data).hexdigest()
        big = os.path.join(root, b"big")
        _write(big, os.urandom(3 << 20))
        files[big] = sha256(big)
        out = self.tree.bpath("SHA256SUMS")
        jid, s = self.run_job("checksum", [root], out)
        got = dict((os.fsencode(p), d) for p, d in s["results"])
        self.assertEqual(got, files)
        lines = _read(out).splitlines()
        self.assertEqual(len(lines), 4)
        jid, s = self.run_job("checksum", [os.path.join(root, b"a")], algo="md5")
        with open(os.path.join(root, b"a"), "rb") as f:
            self.assertEqual(s["results"][0][1], hashlib.md5(f.read()).hexdigest())


class Process(HostTest):
    def test_status_modules_rss_and_idle(self):
        st = self.host.must("status")
        mods = st["modules"]
        self.assertFalse([m for m in mods if m.startswith("console_ui")], mods)
        # hashlib (OpenSSL, about 3.5 MB of RSS) only when a job hashes:
        # F8.2 found it loaded by an idle host (15.0 MB RSS against 12)
        for m in ("conmux.core", "conmux.fs", "ctypes", "threading", "hashlib", "_hashlib"):
            self.assertNotIn(m, mods)
        self.assertGreater(st["rss_kb"], 0)
        self.assertEqual(st["timers"], 0)
        t0 = support.proc_cpu_ticks(self.host.pid)
        pause(1.0)
        self.assertEqual(support.proc_cpu_ticks(self.host.pid) - t0, 0)

    def test_second_host_refused_and_reconnect_on_the_socket(self):
        other = HostProc(self.env, "t", hello=False)
        self.addCleanup(other.kill)
        other.wait(lambda: other.hello is not None, what="refusal")
        self.assertEqual(other.hello.get("error"), "busy")
        self.assertEqual(other.proc.wait(10), 3)
        # a new controller on the listening socket replaces the first one
        import socket as _s
        s = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
        s.connect(jobhost.socket_path("t"))
        from tests.jobs_support import HostConn
        c2 = HostConn(s)
        self.addCleanup(c2.close)
        c2.do_hello()
        self.assertEqual(c2.hello["pid"], self.host.pid)
        self.host.wait(lambda: self.host.eof, what="old controller closed")
        self.assertEqual(c2.must("status")["pid"], self.host.pid)
        c2.request("quit")

    def test_host_exits_when_its_controller_goes_and_nothing_runs(self):
        self.host.sock.close()
        self.assertTrue(support.wait_exit(self.host.pid))
        self.host.proc.wait()
        self.assertFalse(os.path.exists(jobhost.socket_path("t")))


class Proto(unittest.TestCase):
    def test_job_messages_round_trip_and_reject_garbage(self):
        from conmux import proto as P
        name = b"/tmp/\xff odd".decode("utf-8", "surrogateescape")
        b = P.encode_job_req(7, P.JR_START, {"op": "copy", "sources": [name]})
        req, op, body = P.decode_job_req(b)
        self.assertEqual((req, op), (7, P.JR_START))
        self.assertEqual(body["sources"][0].encode("utf-8", "surrogateescape"), b"/tmp/\xff odd")
        self.assertEqual(P.decode_job_event(P.encode_job_event(P.JE_STATE, {"job": "x"})),
                         (P.JE_STATE, {"job": "x"}))
        self.assertEqual(P.decode_job_result(P.encode_job_result(3, False, {"error": "e"})),
                         (3, False, {"error": "e"}))
        for bad in (b"", b"\x01", b"\x01\x09{}", b"\x01\x00[1]", b"\x01\x00{"):
            with self.assertRaises(P.ProtocolError):
                P.decode_job_req(bad)
        with self.assertRaises(P.ProtocolError):
            P.decode_job_event(b"\x09{}")
        self.assertIn(P.JOB_REQ, P.CLIENT_TYPES)
        self.assertIn(P.JOB_EVENT, P.SERVER_TYPES)
        self.assertTrue(P.CAPS_ALL & P.CAP_JOBS)


@unittest.skipUnless(LINUX, "Linux only")
class ThroughServer(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-job-")
        self.addCleanup(self.tree.close)
        self.srv = support.ServerProc(self.env, "js")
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

    def test_jobs_routed_events_and_read_only_rules(self):
        c = self.client()
        self.assertTrue(c.welcome_caps & proto.CAP_JOBS)
        self.assertFalse(c.ok("job-status")["connected"])        # not started at server start
        ok, res = c.job(proto.JR_WATCH, {"on": True})
        self.assertTrue(ok, res)
        st = c.ok("job-status")
        self.host_pid = st["pid"]
        self.assertTrue(st["connected"])
        self.assertFalse([m for m in st["modules"] if m.startswith("console_ui")])
        src = self.tree.mkdir("s")
        for i in range(5):
            _write(os.path.join(src, b"f%d\xff" % i), os.urandom(4000))
        dst = self.tree.mkdir("d")
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [os.fsdecode(src)],
                                         "target": os.fsdecode(dst)})
        self.assertTrue(ok, res)
        jid = res["job"]
        s = c.wait_job(jid, "done")
        self.assertEqual(s["files"], 5)
        self.assertEqual(tree_state(src), tree_state(os.path.join(dst, b"s")))
        ok, res = c.job(proto.JR_LIST)
        self.assertIn(jid, [j["job"] for j in res["jobs"]])
        ro = self.client(readonly=True)
        ok, res = ro.job(proto.JR_LIST)
        self.assertTrue(ok)
        ok, res = ro.job(proto.JR_START, {"op": "mkdir", "target": self.tree.path("x")})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "read-only")
        ok, res = ro.job(proto.JR_CONTROL, {"job": jid, "action": "cancel"})
        self.assertEqual(res["error"], "read-only")
        # a client without CAP_JOBS may not send JOB_REQ
        old = JobClient(self.srv.socket)
        self.addCleanup(old.close)
        old.hello(caps=proto.CAP_FS)
        self.assertFalse(old.welcome_caps & proto.CAP_JOBS)
        old.send(proto.JOB_REQ, proto.encode_job_req(1, proto.JR_LIST, {}))
        old.wait(lambda: old.closed or old.error is not None, what="close")

    def test_host_outlives_the_server_and_a_new_server_reconnects(self):
        c = self.client()
        st = c.ok("job-status", {"start": True})
        self.host_pid = st["pid"]
        src = self.tree.file("big", os.urandom(1 << 20) * 24)
        dst = self.tree.mkdir("d")
        ok, res = c.job(proto.JR_START, {"op": "copy", "sources": [os.fsdecode(src)],
                                         "target": os.fsdecode(dst), "options": {
                                             "limit": 8 << 20}})
        jid = res["job"]
        os.kill(self.srv.pid, 9)
        self.srv.proc.wait()
        self.assertTrue(os.path.exists("/proc/%d" % self.host_pid))
        srv2 = support.ServerProc(self.env, "js")
        self.addCleanup(srv2.stop)
        c2 = JobClient(srv2.socket)
        self.addCleanup(c2.close)
        c2.hello()
        ok, res = c2.job(proto.JR_WATCH, {"on": True})
        self.assertTrue(ok, res)
        self.assertIn(jid, [j["job"] for j in res["jobs"]])
        st2 = c2.ok("job-status")
        self.assertEqual(st2["pid"], self.host_pid)
        self.assertEqual(st2["spawns"], 0)
        self.assertEqual(st2["reconnects"], 1)
        c2.wait_job(jid, "done", timeout=60)
        self.assertEqual(sha256(os.path.join(dst, b"big")), sha256(src))

    def test_idle_server_and_host_take_no_cpu(self):
        c = self.client()
        st = c.ok("job-status", {"start": True})
        self.host_pid = st["pid"]
        c.job(proto.JR_WATCH, {"on": True})
        pause(0.2)
        h0 = support.proc_cpu_ticks(self.host_pid)
        s0 = support.proc_cpu_ticks(self.srv.pid)
        pause(1.5)
        self.assertEqual(support.proc_cpu_ticks(self.host_pid) - h0, 0)
        self.assertEqual(support.proc_cpu_ticks(self.srv.pid) - s0, 0)


if __name__ == "__main__":
    unittest.main()
