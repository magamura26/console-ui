"""F1.2: errors and edge cases of the file-system service, one test each:
permission denied, files that vanish between listing and stat, symbolic
link loops, names that are not UTF-8, the mount table, free space, very
long names, a directory replaced while it is listed, FIFOs and devices."""
import os
import socket
import stat
import time
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import fs, proto
    from tests.fs_support import FsClient, Tree, by_name

ROOT = LINUX and os.getuid() == 0


@unittest.skipUnless(LINUX, "Linux only")
class EdgeTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.tree = Tree()
        self.addCleanup(self.tree.close)
        self.srv = support.ServerProc(self.env, "fse")
        self.addCleanup(self.srv.stop)
        self.c = FsClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello()

    def listed(self, path, **kw):
        lid = self.c.open(path, **kw)["listing"]
        self.c.wait_done(lid)
        return lid, self.c.rows(lid)

    def err(self, ans):
        ok, res = ans
        self.assertFalse(ok, res)
        return res["error"]


class PermissionDenied(EdgeTest):
    @unittest.skipIf(ROOT, "root is never denied")
    def test_permission_denied(self):
        c, t = self.c, self.tree
        # a directory nobody may read: open, read inside, watch -> permission
        closed = t.mkdir("closed")
        t.file("closed/x")
        os.chmod(closed, 0)
        self.assertEqual(self.err(c.open(closed, check=False)), "permission")
        self.assertEqual(self.err(c.read(os.path.join(closed, b"x"))), "permission")
        self.assertEqual(self.err(c.watch(closed)), "permission")
        ok, st = c.stat(closed)                      # the directory itself: fine
        self.assertEqual((ok, st["mode"] & 0o777), (True, 0))
        # readable but not searchable: names are listed, their stats fail
        nox = t.mkdir("nox")
        t.file("nox/a", b"123")
        os.mkdir(os.path.join(nox, b"sub"))
        os.chmod(nox, 0o600)
        lid, rows = self.listed(nox)
        rows = by_name(rows)
        self.assertEqual(sorted(rows), [b"a", b"sub"])
        self.assertTrue(all(r[2] & proto.RF_ERROR for r in rows.values()))
        self.assertEqual(rows[b"sub"][1], proto.T_DIR)    # the type from d_type stays
        self.assertEqual(rows[b"a"][1], proto.T_FILE)
        os.chmod(nox, 0o700)
        # a file nobody may read; a directory nobody may write into
        f = t.file("secret", b"s", mode=0)
        self.assertEqual(self.err(c.read(f)), "permission")
        ro = t.mkdir("ro")
        keep = t.file("ro/keep", b"old")
        os.chmod(ro, 0o500)
        self.assertEqual(self.err(c.write(keep, b"new")), "permission")
        os.chmod(ro, 0o700)
        with open(keep, "rb") as fh:
            self.assertEqual(fh.read(), b"old")
        self.assertEqual([n for n in os.listdir(ro)], [b"keep"])


class Vanished(EdgeTest):
    def test_files_that_vanish_between_listing_and_stat(self):
        t = self.tree
        for i in range(10):
            t.file("v%d" % i, b"x" * i)
        # deterministic, on the worker functions: scan, delete, stat
        s = fs.scan(t.broot)
        try:
            for i in range(0, 10, 2):
                os.unlink(t.bpath("v%d" % i))
            b = fs.stat_batch(s.dfd, s.names, s.offs, 0, s.n, s.types)
        finally:
            os.close(s.dfd)
        names = [s.names[s.offs[i]:s.offs[i + 1]] for i in range(s.n)]
        gone = sorted(names[k] for k in range(s.n) if b.flags[k] & proto.RF_GONE)
        self.assertEqual(gone, [b"v0", b"v2", b"v4", b"v6", b"v8"])
        self.assertEqual(b.gone, 5)
        self.assertTrue(b.reorder)
        order = fs.build_order(s.names, s.offs, b.types, b.flags, b.sizes, b.mtimes, s.n,
                               proto.SORT_NAME, 0, "")
        self.assertEqual([names[i] for i in order], [b"v1", b"v3", b"v5", b"v7", b"v9"])
        # through the server, racing for real: whatever was deleted before
        # its stat leaves the final order, nothing is left half-known
        big = t.mkdir("big")
        n = 6000
        for i in range(n):
            os.close(os.open(os.path.join(big, b"f%05d" % i), os.O_WRONLY | os.O_CREAT, 0o644))
        res = self.c.open(big)
        for i in range(0, n, 2):
            os.unlink(os.path.join(big, b"f%05d" % i))
        ev = self.c.wait_done(res["listing"])
        rows = self.c.rows(res["listing"])
        self.assertEqual(len(rows), ev[1])
        self.assertFalse(any(r[2] & (proto.RF_GONE | proto.RF_NOSTAT) for r in rows))
        odd = set(b"f%05d" % i for i in range(1, n, 2))
        self.assertTrue(odd <= set(r[0] for r in rows))
        self.assertEqual(self.err(self.c.stat(os.path.join(big, b"f00000"))), "not-found")
        self.assertEqual(self.err(self.c.read(os.path.join(big, b"f00000"))), "not-found")


class SymlinkLoops(EdgeTest):
    def test_symlink_loops(self):
        c, t = self.c, self.tree
        os.symlink("b", t.path("a"))
        os.symlink("a", t.path("b"))
        os.symlink("self", t.path("self"))
        os.symlink("..", t.path("up"))               # a cycle for a tree walk
        os.symlink("nowhere", t.path("dangling"))
        lid, rows = self.listed(t.root)
        rows = by_name(rows)
        for n in (b"a", b"b", b"self", b"dangling"):
            self.assertEqual(rows[n][1], proto.T_LINK, n)
            self.assertTrue(rows[n][2] & proto.RF_BROKEN, n)
        self.assertTrue(rows[b"up"][2] & proto.RF_LINKDIR)
        self.assertEqual(list(rows)[0], b"up")       # a link to a dir sorts with the dirs
        ok, st = c.stat(t.path("a"), proto.ST_LSTAT)
        self.assertEqual((st["type"], st["target"], st["target_type"], st["target_error"]),
                         ("link", "b", "broken", "loop"))
        self.assertEqual(self.err(c.stat(t.path("a"), proto.ST_STAT)), "loop")
        self.assertEqual(self.err(c.read(t.path("self"))), "loop")
        self.assertEqual(self.err(c.open(t.path("a"), check=False)), "loop")
        self.assertEqual(self.err(c.watch(t.path("b"))), "loop")
        self.assertEqual(self.err(c.write(t.path("a"), b"x")), "loop")
        ok, st = c.stat(t.path("dangling"), proto.ST_LSTAT)
        self.assertEqual((st["target_type"], st["target_error"]), ("broken", "not-found"))
        # the listing of "up" (the parent) works and does not recurse
        lid2, up = self.listed(t.path("up"))
        self.assertIn(os.path.basename(t.broot), [r[0] for r in up])


class NotUtf8(EdgeTest):
    def test_names_that_are_not_utf8(self):
        c, t = self.c, self.tree
        bad = [b"caf\xe9.txt", b"\xff\xfe", b"mixed-\xc3\xa9-\x80"]
        for i, n in enumerate(bad):
            t.file(n, b"content %d" % i)
        d = t.mkdir(b"dir-\xfa".decode("utf-8", "surrogateescape"))
        lid, rows = self.listed(t.broot)
        got = [r[0] for r in rows]
        self.assertEqual(sorted(got), sorted(bad + [b"dir-\xfa"]))
        # shown escaped, never as replacement characters
        self.assertEqual(proto.fs_display(b"caf\xe9.txt"), "caf\\xe9.txt")
        self.assertEqual(fs.display_name(b"mixed-\xc3\xa9-\x80"), "mixed-é-\\x80")
        # addressable by the raw bytes: stat, read, write, list inside, mask
        for i, n in enumerate(bad):
            p = os.path.join(t.broot, n)
            ok, st = c.stat(p)
            self.assertEqual((ok, st["size"]), (True, len(b"content %d" % i)))
            self.assertEqual(c.read(p)[3], b"content %d" % i)
        p = os.path.join(t.broot, b"new-\xff\xfe")
        self.assertTrue(c.write(p, b"written")[0])
        self.assertIn(b"new-\xff\xfe", os.listdir(t.broot))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"written")
        open(os.path.join(d, b"inner-\xfe"), "wb").close()
        lid2, inner = self.listed(d)
        self.assertEqual([r[0] for r in inner], [b"inner-\xfe"])
        mine = [m for m in c.ok("fs-status")["mine"] if m["listing"] == lid2][0]
        self.assertEqual(os.fsencode(mine["path"]), d)  # JSON path: surrogateescape round trip
        res = c.sort(lid, proto.SORT_NAME, 0, "caf*")
        self.assertEqual([r[0] for r in c.rows(lid)], [b"dir-\xfa", b"caf\xe9.txt"])
        # str paths in the encoders are fsencoded (surrogateescape)
        ok, st = c.stat(os.fsdecode(os.path.join(t.broot, b"\xff\xfe")))
        self.assertTrue(ok)
        # watch events carry the raw name
        wid = c.watch(t.broot)[1]["watch"]
        open(os.path.join(t.broot, b"ev-\xfd"), "wb").close()
        c.wait_watch(lambda e: e[0] == wid and e[3] == b"ev-\xfd", what="raw name event")


class Mounts(EdgeTest):
    def test_mounts_from_proc_self_mounts(self):
        ok, m = self.c.stat(b"", proto.ST_MOUNTS)
        self.assertTrue(ok)
        dirs = dict((e["dir"], e) for e in m["mounts"])
        self.assertIn("/", dirs)
        self.assertEqual(dirs["/proc"]["type"], "proc")
        mine = fs.mounts()
        self.assertEqual(len(m["mounts"]), len(mine))
        # the kernel's octal escapes are decoded (a space, a tab, a backslash)
        fake = self.tree.file("mounts", b"/dev/sda1 / ext4 rw 0 0\n"
                              b"srv:/x\\040y /mnt/with\\040space\\011tab nfs4 rw,ro 0 0\n"
                              b"none /a\\134b tmpfs rw 0 0\n\n")
        got = fs.mounts(fake)
        self.assertEqual(got[1], (b"srv:/x y", b"/mnt/with space\ttab", b"nfs4", b"rw,ro"))
        self.assertEqual(got[2][1], b"/a\\b")
        self.assertEqual(len(got), 3)


class FreeSpace(EdgeTest):
    def test_free_space_through_statvfs(self):
        ok, v = self.c.stat(self.tree.root, proto.ST_STATVFS)
        self.assertTrue(ok)
        mine = os.statvfs(self.tree.root)
        self.assertEqual(v["total"], mine.f_blocks * mine.f_frsize)
        self.assertEqual(v["frsize"], mine.f_frsize)
        self.assertLessEqual(v["avail"], v["free"])
        self.assertLess(abs(v["avail"] - mine.f_bavail * mine.f_frsize), 64 << 20)
        self.assertFalse(v["readonly"])
        self.assertEqual(v["namemax"], mine.f_namemax)
        ok, p = self.c.stat("/proc", proto.ST_STATVFS)
        self.assertEqual((ok, p["total"]), (True, 0))
        self.assertEqual(self.err(self.c.stat(self.tree.path("nope"), proto.ST_STATVFS)), "not-found")


class LongNames(EdgeTest):
    def test_very_long_names(self):
        c, t = self.c, self.tree
        n255 = b"x" * 251 + b".txt"
        n255u = ("é" * 127).encode() + b"z"     # 255 bytes, 128 characters
        self.assertEqual((len(n255), len(n255u)), (255, 255))
        for n in (n255, n255u):
            t.file(n, n[:10])
        lid, rows = self.listed(t.broot)
        self.assertEqual(sorted(r[0] for r in rows), sorted([n255, n255u]))
        p = os.path.join(t.broot, n255)
        self.assertTrue(c.stat(p)[0])
        self.assertEqual(c.read(p)[3], b"x" * 10)
        # the temporary file's name does not grow from the target's
        ok, res = c.write(p, b"rewritten")
        self.assertTrue(ok, res)
        self.assertEqual(c.read(p)[3], b"rewritten")
        h, (ok, res) = c.write_begin(os.path.join(t.broot, n255u), b"chunked")
        self.assertTrue(c.write_commit(h)[0])
        # one byte more: the OS says so, the server answers it
        p256 = os.path.join(t.broot, b"y" * 256)
        self.assertEqual(self.err(c.stat(p256)), "name-too-long")
        self.assertEqual(self.err(c.write(p256, b"x")), "name-too-long")
        self.assertEqual(self.err(c.open(p256, check=False)), "name-too-long")
        deep = t.broot + b"/" + b"/".join([b"d" * 200] * 25)     # past PATH_MAX
        self.assertEqual(self.err(c.stat(deep)), "name-too-long")
        # past the protocol's own limit the frame is malformed: that
        # connection closes, the server goes on
        with self.assertRaises(proto.ProtocolError):
            proto.encode_fs_stat(1, b"/" + b"a" * proto.MAX_FS_PATH)
        bad = FsClient(self.srv.socket)
        self.addCleanup(bad.close)
        bad.hello()
        bad.send(proto.FS_STAT, b"\x01\x00/" + b"a" * proto.MAX_FS_PATH)
        bad.wait(lambda: bad.closed or bad.error is not None, what="close")
        self.assertTrue(c.stat(p)[0])


class ReplacedWhileListed(EdgeTest):
    def test_directory_replaced_while_listed(self):
        t = self.tree
        # deterministic, on the worker functions: the stats follow the
        # directory that was opened, not the name
        d = t.mkdir("d")
        for i in range(5):
            with open(os.path.join(d, b"old%d" % i), "wb") as f:
                f.write(b"x" * i)
        s = fs.scan(d)
        try:
            os.rename(d, t.bpath("d.away"))
            os.mkdir(d)
            open(os.path.join(d, b"new"), "wb").close()
            b = fs.stat_batch(s.dfd, s.names, s.offs, 0, s.n, s.types)
        finally:
            os.close(s.dfd)
        self.assertEqual(b.gone, 0)
        self.assertEqual(sorted(b.sizes), [0, 1, 2, 3, 4])
        # through the server, the swap racing the stats
        big = t.mkdir("big")
        n = 20000
        for i in range(n):
            os.close(os.open(os.path.join(big, b"e%05d" % i), os.O_WRONLY | os.O_CREAT, 0o644))
        res = self.c.open(big)
        os.rename(big, t.bpath("big.away"))
        os.mkdir(big)
        open(os.path.join(big, b"only"), "wb").close()
        ev = self.c.wait_done(res["listing"])
        rows = self.c.rows(res["listing"])
        self.assertEqual((ev[1], len(rows)), (n, n))
        self.assertFalse(any(r[2] & (proto.RF_GONE | proto.RF_ERROR | proto.RF_NOSTAT) for r in rows))
        self.assertTrue(all(stat.S_ISREG(r[3]) for r in rows))
        lid2, now = self.listed(big)                 # the name now holds the new directory
        self.assertEqual([r[0] for r in now], [b"only"])


class FifosAndDevices(EdgeTest):
    def test_fifos_and_devices_are_never_opened_for_read(self):
        c, t = self.c, self.tree
        fifo = t.bpath("pipe")
        os.mkfifo(fifo)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(sock.close)
        sock.bind(t.path("sock"))
        lid, rows = self.listed(t.broot)
        rows = by_name(rows)
        self.assertEqual(rows[b"pipe"][1], proto.T_FIFO)
        self.assertEqual(rows[b"sock"][1], proto.T_SOCK)
        t0 = time.monotonic()
        # a FIFO nobody writes would block a reader forever; a device may
        # act on open: both are refused before any open for reading
        self.assertEqual(self.err(c.read(fifo, 0, 10)), "not-regular")
        self.assertEqual(self.err(c.read(t.path("sock"), 0, 10)), "not-regular")
        for dev in ("/dev/null", "/dev/zero", "/dev/urandom", "/dev/tty"):
            if os.path.exists(dev):
                self.assertEqual(self.err(c.read(dev, 0, 10)), "not-regular", dev)
        self.assertEqual(self.err(c.write(fifo, b"data")), "not-regular")
        self.assertEqual(self.err(c.write("/dev/null", b"data")), "not-regular")
        self.assertLess(time.monotonic() - t0, 10)   # no hang (each answer is immediate)
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))
        ok, st = c.stat(fifo)
        self.assertEqual((ok, st["type"]), (True, "fifo"))
        ok, st = c.stat("/dev/null", proto.ST_STAT)
        self.assertEqual((ok, st["type"]), (True, "char"))
        # a link to a FIFO is refused the same way
        os.symlink("pipe", t.path("to-pipe"))
        self.assertEqual(self.err(c.read(t.path("to-pipe"), 0, 10)), "not-regular")
        # the server still serves (its worker was never stuck)
        self.assertTrue(c.stat(t.root)[0])


if __name__ == "__main__":
    unittest.main()
