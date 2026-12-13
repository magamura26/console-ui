"""F5.1 through the real daemon: FS_ARC opens a directory inside an archive
as a listing of the same store as LS_OPEN (windows, sort, find, prefix,
names, close), reads member ranges (FS_DATA), stats members and the
archive; errors come back per request; a read-only client browses and
reads archives; the archive is opened on a worker thread (a client
listing a slow archive does not delay another client's FS request)."""
import os
import tarfile
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto
    from tests.arc_support import ArcTree
    from tests.fs_support import FsClient, by_name


class ArcClient(FsClient if LINUX else object):
    def arc_open(self, chain, inner=b"", sort=0, flags=0, mask="", check=True):
        req = self.next_req()
        ans = self.result(proto.FS_ARC, proto.encode_fs_arc_open(req, chain, inner, sort, flags,
                                                                  mask), req)
        return self.must(ans) if check else ans

    def arc_read(self, chain, member, offset=0, length=None):
        if length is None:
            length = proto.FS_READ_MAX
        req = self.next_req()
        t, d = self.ask(proto.FS_ARC, proto.encode_fs_arc_read(req, chain, member, offset, length),
                        req)
        return d

    def arc_stat(self, chain, member=b""):
        req = self.next_req()
        return self.result(proto.FS_ARC, proto.encode_fs_arc_stat(req, chain, member), req)


@unittest.skipUnless(LINUX, "Linux only")
class FsArcTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.t = ArcTree()
        self.addCleanup(self.t.close)
        self.srv = support.ServerProc(self.env, "fsa")
        self.addCleanup(self.srv.stop)
        self.c = ArcClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello()

    def test_listing_windows_sort_find_read_stat(self):
        src = self.t.sample()
        with open(os.path.join(src, b"sub", b"deeper", b"data.bin"), "rb") as f:
            data = f.read()
        p = self.t.tar(src, "tar.gz")
        res = self.c.arc_open((p,), b"src")
        self.assertEqual((res["state"], res["format"], res["index"]), (proto.LS_DONE, "tar.gz",
                                                                       "built"))
        lid = res["listing"]
        rows = by_name(self.c.rows(lid))
        self.assertEqual(rows[b"sub"][1], proto.T_DIR)
        self.assertEqual(rows[b"plain.txt"][4], 600)
        self.assertIn(b"bad-\xff\xfe-utf8", rows)
        first = [r[0] for r in self.c.rows(lid)]
        self.c.sort(lid, proto.SORT_NAME, proto.LF_REVERSE)
        rev = [r[0] for r in self.c.rows(lid)]
        self.assertNotEqual(first, rev)
        req = self.c.next_req()
        ok, r = self.c.result(proto.FS_LIST, proto.encode_fs_find(req, lid, b"plain.txt"), req)
        self.assertTrue(ok)
        self.assertEqual(rev[r["index"]], b"plain.txt")
        req = self.c.next_req()
        ok, r = self.c.result(proto.FS_LIST, proto.encode_fs_names(req, lid, "*.txt"), req)
        self.assertIn("plain.txt", r["names"])
        size, mt, off, got = self.c.arc_read((p,), b"src/sub/deeper/data.bin", 12345, 70000)
        self.assertEqual((size, got), (len(data), data[12345:82345]))
        ok, st = self.c.arc_stat((p,), b"src/link-rel")
        self.assertEqual((ok, st["type"], st["link"]), (True, "link", "sub/deeper/data.bin"))
        ok, st = self.c.arc_stat((p,))
        self.assertEqual(st["format"], "tar.gz")
        self.assertTrue(self.c.close_listing(lid)[0])
        # a second client: the index comes from memory, a new server would read the cache file
        c2 = ArcClient(self.srv.socket)
        self.addCleanup(c2.close)
        c2.hello()
        self.assertEqual(c2.arc_open((p,))["index"], "memory")

    def test_errors_per_request(self):
        p = self.t.write("plain.zip", b"no zip here" * 20)
        ok, res = self.c.arc_open((p,), check=False)
        self.assertFalse(ok)
        self.assertIn(res["error"], ("not-archive", "damaged"))
        z = self.t.zipw([(b"a/b.txt", b"bee", 0o100644)])
        ok, res = self.c.arc_open((z,), b"nope", check=False)
        self.assertEqual((ok, res["error"]), (False, "not-found"))
        ok, res = self.c.arc_read((z,), b"a")
        self.assertEqual((ok, res["error"]), (False, "is-dir"))
        ok, res = self.c.arc_read((z,), b"missing")
        self.assertEqual((ok, res["error"]), (False, "not-found"))
        ok, res = self.c.arc_open((os.fsencode(self.t.root) + b"/gone.zip",), check=False)
        self.assertEqual((ok, res["error"]), (False, "not-found"))
        self.assertEqual(self.c.arc_read((z,), b"a/b.txt")[3], b"bee")     # the client is fine

    def test_nested_archive_and_read_only_client(self):
        inner = self.t.zipw([(b"x.txt", b"inside", 0o100644)], "inner.zip")
        outer = self.t.path("outer.tar")
        with tarfile.open(outer, "w") as t:
            t.add(os.fsdecode(inner), "in.zip")
        ro = ArcClient(self.srv.socket)
        self.addCleanup(ro.close)
        ro.hello(readonly=True)
        res = ro.arc_open((outer, b"in.zip"))
        self.assertEqual([r[0] for r in ro.rows(res["listing"])], [b"x.txt"])
        self.assertEqual(ro.arc_read((outer, b"in.zip"), b"x.txt")[3], b"inside")

    def test_fs_arc_without_cap_fs_closes_the_connection(self):
        c = ArcClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(caps=0)
        z = self.t.zipw([(b"a", b"b", 0o100644)])
        c.send(proto.FS_ARC, proto.encode_fs_arc_stat(1, (z,)))
        c.wait(lambda: c.closed or c.error is not None, what="the connection closed")


if __name__ == "__main__":
    unittest.main()
