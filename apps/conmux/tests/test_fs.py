"""F1.1: the file-system service through a real server (RawClient): every
FS message, the window protocol, sort and filter, stats in batches,
FS_WRITE atomicity and the changed-since-read refusal, inotify events and
the polled fallback, read-only clients, ordering, threads only while there
is work; and the worker functions of conmux.fs on their own."""
import os
import select
import signal
import socket
import stat
import sys
import time
import unittest
from array import array

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import fs, proto
    from tests.fs_support import FsClient, Tree, by_name


def pause(secs):
    """Wait without sleeping (a pipe nobody writes)."""
    r, w = os.pipe()
    try:
        select.select([r], [], [], secs)
    finally:
        os.close(r)
        os.close(w)


@unittest.skipUnless(LINUX, "Linux only")
class FsTest(unittest.TestCase):
    extra_env = None

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.tree = Tree()
        self.addCleanup(self.tree.close)
        self.srv = support.ServerProc(self.env, "fs", extra_env=self.extra_env)
        self.addCleanup(self.srv.stop)

    def client(self, **kw):
        c = FsClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**kw)
        return c

    def status(self, c):
        return c.ok("fs-status")


class Capability(FsTest):
    def test_cap_fs_negotiated_and_required(self):
        c = self.client()
        self.assertTrue(c.welcome_caps & proto.CAP_FS)
        # a client that did not offer CAP_FS (an older client) does not get
        # it, and an FS message from it closes that connection only
        old = self.client(caps=0)
        self.assertFalse(old.welcome_caps & proto.CAP_FS)
        old.send(proto.FS_STAT, proto.encode_fs_stat(1, self.tree.root))
        old.wait(lambda: old.closed or old.error is not None, what="close")
        self.assertEqual(old.error[0], proto.E_PROTOCOL)
        ok, st = c.stat(self.tree.root)
        self.assertTrue(ok)
        self.assertEqual(st["type"], "dir")

    def test_malformed_and_unknown_fs_messages_close_only_that_connection(self):
        good = self.client()
        bad_payloads = [
            (proto.FS_LIST, b"\x01\x09"),                       # unknown op
            (proto.FS_LIST, b"\x01\x00\x00\x00\x00relative"),   # relative path
            (proto.FS_STAT, b"\x01\x00/a\x00b"),                # NUL in path
            (proto.FS_READ, b"\x01"),                           # truncated
            (proto.FS_WRITE, b"\x01\x07\x01"),                  # unknown op
            (proto.FS_WATCH, b"\x01\x01\x00"),                  # watch id 0
            (proto.FS_RESULT, b"\x01\x00"),                     # server-to-client type
        ]
        for mtype, payload in bad_payloads:
            with self.subTest(mtype=proto.NAMES[mtype], payload=payload):
                b = self.client()
                b.send(mtype, payload)
                b.wait(lambda: b.closed or b.error is not None, what="close")
                ok, st = good.stat(self.tree.root)
                self.assertTrue(ok)
        self.assertTrue(self.srv.alive())


class Listing(FsTest):
    def make(self):
        t = self.tree
        t.file("b.txt", b"12345")
        t.file("A.py", b"1")
        t.file("c.TXT", b"123")
        t.file(".hidden", b"12")
        t.file("noext", b"")
        t.mkdir("zdir")
        t.mkdir("adir")
        os.symlink("adir", t.path("ldir"))
        now = time.time()
        for i, n in enumerate(["b.txt", "A.py", "c.TXT", ".hidden", "noext"]):
            os.utime(t.path(n), (now - 1000 + i * 100, now - 1000 + i * 100))

    def names(self, c, lid):
        return [r[0].decode() for r in c.rows(lid)]

    def test_an_empty_directory_is_done_in_the_answer(self):
        # F8.1 found it: the LS_DONE event of an empty directory went out
        # before the answer that names the listing, the client dropped it
        # and showed the panel as loading for good
        c = self.client()
        empty = self.tree.mkdir("empty")
        seen = []
        handle = c._handle

        def h(mtype, payload):
            seen.append(mtype)
            handle(mtype, payload)
        c._handle = h
        res = c.open(empty)
        self.assertEqual((res["state"], res["total"], res["nraw"]), (proto.LS_DONE, 0, 0))
        c.drain(0.2)
        self.assertNotIn(proto.FS_EVENT, seen[:seen.index(proto.FS_RESULT)])
        req, lid, version, total, state, first, rows = c.window(res["listing"])
        self.assertEqual((total, state, rows), (0, proto.LS_DONE, []))

    def test_window_protocol(self):
        self.make()
        c = self.client()
        res = c.open(self.tree.root)
        lid = res["listing"]
        self.assertEqual((res["total"], res["nraw"], res["version"]), (8, 8, 1))
        self.assertIn(res["state"], (proto.LS_STATTING, proto.LS_DONE))
        ev = c.wait_done(lid)
        self.assertEqual(ev[1], 8)                  # total
        self.assertEqual(ev[2], 8)                  # statted
        req, lid2, version, total, state, first, rows = c.window(lid, 0, 3)
        self.assertEqual((lid2, total, state, first, len(rows)), (lid, 8, proto.LS_DONE, 0, 3))
        # directories first (the link to a directory counts as one), then by name
        self.assertEqual([r[0] for r in rows], [b"adir", b"ldir", b"zdir"])
        self.assertEqual(rows[1][1], proto.T_LINK)
        self.assertTrue(rows[1][2] & proto.RF_LINKDIR)
        d = c.window(lid, 6, 10)
        self.assertEqual((d[5], [r[0] for r in d[6]]), (6, [b"c.TXT", b"noext"]))
        self.assertEqual(c.window(lid, 50, 10)[6], [])          # past the end: no rows
        rows = by_name(c.rows(lid))
        self.assertEqual(rows[b"b.txt"][4], 5)
        self.assertEqual(rows[b"b.txt"][1], proto.T_FILE)
        self.assertTrue(stat.S_ISREG(rows[b"b.txt"][3]))
        self.assertEqual(rows[b"b.txt"][5], os.stat(self.tree.path("b.txt")).st_mtime_ns)
        self.assertFalse(any(r[2] & proto.RF_NOSTAT for r in rows.values()))
        # unknown listing, then close: the listing is gone
        self.assertEqual(c.window(99, 0, 1), (False, {"error": "no-such-listing",
                                                     "message": "no listing 99"}))
        self.assertEqual(c.close_listing(lid), (True, {}))
        self.assertFalse(c.window(lid, 0, 1)[0])
        self.assertEqual(self.status(c)["listings"], 0)

    def test_sort_and_filter(self):
        self.make()
        c = self.client()
        lid = c.open(self.tree.root)["listing"]
        c.wait_done(lid)
        dirs = ["adir", "ldir", "zdir"]
        self.assertEqual(self.names(c, lid), dirs + [".hidden", "A.py", "b.txt", "c.TXT", "noext"])
        before = c.listing_events[lid][0]          # 2: the link to a dir moved up
        v = c.sort(lid, proto.SORT_NAME, proto.LF_CASE)
        self.assertEqual(v["version"], before + 1)
        self.assertEqual(self.names(c, lid), dirs + [".hidden", "A.py", "b.txt", "c.TXT", "noext"])
        c.sort(lid, proto.SORT_EXT)                # a leading dot starts no extension
        self.assertEqual(self.names(c, lid)[3:], [".hidden", "noext", "A.py", "b.txt", "c.TXT"])
        c.sort(lid, proto.SORT_SIZE)
        self.assertEqual(self.names(c, lid)[3:], ["b.txt", "c.TXT", ".hidden", "A.py", "noext"])
        c.sort(lid, proto.SORT_SIZE, proto.LF_REVERSE)
        # the link's own size (4) is below the directories' sizes
        self.assertEqual(self.names(c, lid), ["ldir", "zdir", "adir"] +
                         ["noext", "A.py", ".hidden", "c.TXT", "b.txt"])
        c.sort(lid, proto.SORT_TIME)             # newest first
        self.assertEqual(self.names(c, lid)[3:], ["noext", ".hidden", "c.TXT", "A.py", "b.txt"])
        c.sort(lid, proto.SORT_NAME, proto.LF_HIDE_DOT)
        self.assertEqual(self.names(c, lid), dirs + ["A.py", "b.txt", "c.TXT", "noext"])
        c.sort(lid, proto.SORT_NAME, proto.LF_MIXED)
        self.assertEqual(self.names(c, lid), [".hidden", "A.py", "adir", "b.txt", "c.TXT",
                                              "ldir", "noext", "zdir"])
        # masks: directories always pass; case-insensitive unless LF_CASE;
        # "|" starts the exclusions
        res = c.sort(lid, proto.SORT_NAME, 0, "*.txt")
        self.assertEqual(res["total"], 5)
        self.assertEqual(self.names(c, lid), dirs + ["b.txt", "c.TXT"])
        c.sort(lid, proto.SORT_NAME, proto.LF_CASE, "*.txt")
        self.assertEqual(self.names(c, lid), dirs + ["b.txt"])
        c.sort(lid, proto.SORT_NAME, 0, "*.txt;*.py|b*")
        self.assertEqual(self.names(c, lid), dirs + ["A.py", "c.TXT"])
        c.sort(lid, proto.SORT_NAME, 0, "|*.*")
        self.assertEqual(self.names(c, lid), dirs + ["noext"])
        c.sort(lid, proto.SORT_UNSORTED, 0)
        self.assertEqual(sorted(self.names(c, lid)[3:]), [".hidden", "A.py", "b.txt", "c.TXT", "noext"])
        # opening with a sort and a mask
        lid2 = c.open(self.tree.root, proto.SORT_SIZE, proto.LF_HIDE_DOT, "*.txt")["listing"]
        c.wait_done(lid2)
        self.assertEqual(self.names(c, lid2), ["adir", "zdir", "ldir", "b.txt", "c.TXT"])

    def test_stats_arrive_in_batches_names_first(self):
        n = fs.STAT_BATCH * 3 + 7
        for i in range(n):
            self.tree.file("f%05d" % i, b"x" * (i % 13))
        c = self.client()
        res = c.open(self.tree.root, proto.SORT_SIZE)
        lid = res["listing"]
        self.assertEqual(res["total"], n)
        self.assertEqual(res["statted"], 0)
        # before the stats: names and types, flagged RF_NOSTAT (unless the
        # stats already raced in), ordered by name
        d = c.window(lid, 0, 5)
        if d[4] == proto.LS_STATTING:
            self.assertTrue(all(r[1] == proto.T_FILE for r in d[6]))
        ev = c.wait_done(lid)
        self.assertEqual((ev[1], ev[2], ev[3]), (n, n, n))
        progress = [e for e in c.all_listing_events if e[0] == lid and e[5] == proto.LS_STATTING]
        statted = [e[3] for e in progress]
        self.assertEqual(statted, sorted(statted))
        self.assertGreaterEqual(len(progress), 2)
        self.assertEqual(ev[0], 2)                  # one new order: by size once stats were in
        rows = c.rows(lid)
        self.assertEqual(len(rows), n)
        sizes = [r[4] for r in rows]
        self.assertEqual(sizes, sorted(sizes, reverse=True))
        self.assertTrue(all(r[4] == int(r[0][1:]) % 13 for r in rows))
        self.assertFalse(any(r[2] & proto.RF_NOSTAT for r in rows))

    def test_listing_limit_and_drop_on_disconnect(self):
        self.tree.file("a")
        c = self.client()
        lids = [c.open(self.tree.root)["listing"] for _ in range(fs.MAX_LISTINGS)]
        self.assertEqual(len(set(lids)), fs.MAX_LISTINGS)
        ok, res = c.open(self.tree.root, check=False)
        self.assertEqual((ok, res["error"]), (False, "too-many"))
        st = self.status(c)
        self.assertEqual((st["listings"], len(st["mine"])), (fs.MAX_LISTINGS, fs.MAX_LISTINGS))
        c.close_listing(lids[0])
        self.assertTrue(c.open(self.tree.root)["listing"] > lids[-1])
        c.close()
        d = self.client()
        d.wait(lambda: self.status(d)["listings"] == 0, what="listings dropped")
        self.assertEqual(self.status(d)["clients"], 0)

    def test_open_errors(self):
        c = self.client()
        f = self.tree.file("plain")
        ok, res = c.open(f, check=False)
        self.assertEqual((ok, res["error"]), (False, "not-dir"))
        ok, res = c.open(self.tree.path("missing"), check=False)
        self.assertEqual((ok, res["error"], res["errno"]), (False, "not-found", 2))

    def test_packed_memory_per_entry(self):
        n = 5000
        for i in range(n):
            self.tree.file("entry-%06d.dat" % i)
        c = self.client()
        lid = c.open(self.tree.root)["listing"]
        c.wait_done(lid)
        mine = self.status(c)["mine"][0]
        per = mine["bytes"] / float(n)
        sys.stderr.write("[packed listing: %d entries, %d bytes, %.1f B/entry, names %d B] "
                         % (n, mine["bytes"], per, len("entry-000000.dat")))
        self.assertLessEqual(per, 60)


class Order(FsTest):
    def test_answers_in_order_and_a_slow_listing_does_not_hold_others(self):
        n = 30000
        big = self.tree.mkdir("big")
        for i in range(n):
            with open(os.path.join(big, b"%06d" % i), "wb"):
                pass
        f = self.tree.file("small", b"abc")
        a = self.client()
        b = self.client()
        # pipelined requests of one client come back in the order sent
        reqs = []
        for kind in ("open", "stat", "read", "open"):
            req = a.next_req()
            reqs.append(req)
            if kind == "open":
                a.send(proto.FS_LIST, proto.encode_fs_open(req, big))
            elif kind == "stat":
                a.send(proto.FS_STAT, proto.encode_fs_stat(req, f))
            else:
                a.send(proto.FS_READ, proto.encode_fs_read(req, f, 0, 10))
        order = []
        seen = {}                                   # (client, what) -> arrival time
        orig_a, orig_b = a._handle, b._handle

        def note_a(mtype, payload):
            if mtype in (proto.FS_RESULT, proto.FS_DATA):
                order.append(proto.decode(mtype, payload)[0])
            orig_a(mtype, payload)
            if mtype == proto.FS_EVENT:
                kind, ev = proto.decode_fs_event(payload)
                if kind == proto.EV_LISTING and ev[5] == proto.LS_DONE:
                    seen.setdefault(("a", ev[0]), time.monotonic())
        a._handle = note_a

        def note_b(mtype, payload):
            orig_b(mtype, payload)
            seen.setdefault(("b", mtype), time.monotonic())
        b._handle = note_b
        a.wait(lambda: order, what="the first listing answered")
        # another client asks now: it is answered at once, before the big
        # listing's stats are in (both sockets pumped, arrival times noted)
        req = b.next_req()
        b.send(proto.FS_STAT, proto.encode_fs_stat(req, f))
        end = time.monotonic() + 60
        while not (len(order) == 4 and ("b", proto.FS_RESULT) in seen
                   and ("a", 1) in seen and ("a", 2) in seen):
            self.assertLess(time.monotonic(), end, "answers did not come")
            a.pump(0.001)
            b.pump(0.001)
        self.assertEqual(order, reqs)
        self.assertTrue(b.fs_answers.pop(req)[1][0])
        self.assertLess(seen[("b", proto.FS_RESULT)], seen[("a", 1)])
        self.assertEqual(a.fs_answers.pop(reqs[2])[1][3], b"abc")


class StatRead(FsTest):
    def test_stat_kinds(self):
        c = self.client()
        f = self.tree.file("f", b"hello")
        os.symlink("f", self.tree.path("l"))
        ok, st = c.stat(f)
        self.assertTrue(ok)
        os_st = os.lstat(f)
        self.assertEqual((st["type"], st["size"], st["mtime_ns"], st["ino"], st["mode"]),
                         ("file", 5, os_st.st_mtime_ns, os_st.st_ino, os_st.st_mode))
        ok, st = c.stat(self.tree.path("l"), proto.ST_LSTAT)
        self.assertEqual((st["type"], st["target"], st["target_type"]), ("link", "f", "file"))
        ok, st = c.stat(self.tree.path("l"), proto.ST_STAT)
        self.assertEqual((st["type"], st["size"]), ("file", 5))
        ok, vfs = c.stat(self.tree.root, proto.ST_STATVFS)
        v = os.statvfs(self.tree.root)
        self.assertEqual(vfs["total"], v.f_blocks * v.f_frsize)
        self.assertGreater(vfs["avail"], 0)
        ok, m = c.stat("", proto.ST_MOUNTS)
        self.assertTrue(ok)
        self.assertIn("/", [e["dir"] for e in m["mounts"]])
        ok, res = c.stat(self.tree.path("nope"))
        self.assertEqual((ok, res["error"]), (False, "not-found"))

    def test_read_ranges(self):
        c = self.client()
        data = os.urandom(fs.proto.FS_READ_MAX + 4096)
        f = self.tree.file("big", data)
        st = os.stat(f)
        size, mt, off, got = c.read(f, 0, 100)
        self.assertEqual((size, mt, off, got), (len(data), st.st_mtime_ns, 0, data[:100]))
        size, mt, off, got = c.read(f, 1000, 1 << 30)     # capped per reply
        self.assertEqual((off, len(got)), (1000, proto.FS_READ_MAX))
        self.assertEqual(got, data[1000:1000 + proto.FS_READ_MAX])
        size, mt, off, got = c.read(f, len(data) - 10, 100)
        self.assertEqual(got, data[-10:])
        self.assertEqual(c.read(f, len(data) + 5, 100)[3], b"")
        size, mt, off, got = c.read(f, 0, 0)               # size and mtime only
        self.assertEqual((size, got), (len(data), b""))
        ok, res = c.read(self.tree.root, 0, 10)
        self.assertEqual((ok, res["error"]), (False, "not-regular"))
        ok, res = c.read(self.tree.path("missing"), 0, 10)
        self.assertEqual((ok, res["error"]), (False, "not-found"))


class Write(FsTest):
    def no_temp(self):
        left = [n for n in os.listdir(self.tree.root) if n.startswith(".conmux-")]
        self.assertEqual(left, [])

    def test_write_new_and_existing_keeps_mode(self):
        c = self.client()
        p = self.tree.path("new.txt")
        ok, res = c.write(p, b"hello")
        self.assertTrue(ok, res)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"hello")
        um = fs.umask()
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o666 & ~um)
        old = self.tree.file("old.txt", b"old content", mode=0o640)
        ino = os.stat(old).st_ino
        ok, res = c.write(old, b"new")
        self.assertTrue(ok, res)
        st = os.stat(old)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o640)
        self.assertNotEqual(st.st_ino, ino)                 # replaced by rename, not rewritten
        self.assertEqual((res["size"], res["mtime_ns"]), (3, st.st_mtime_ns))
        ok, res = c.write(old, b"x", mode=0o600)
        self.assertEqual(stat.S_IMODE(os.stat(old).st_mode), 0o600)
        # a symbolic link is written through: the link stays
        os.symlink("old.txt", self.tree.path("link"))
        ok, res = c.write(self.tree.path("link"), b"via link")
        self.assertTrue(ok, res)
        self.assertTrue(os.path.islink(self.tree.path("link")))
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"via link")
        self.no_temp()

    def test_chunked_write_and_abort(self):
        c = self.client()
        p = self.tree.file("doc", b"original")
        h, (ok, res) = c.write_begin(p, b"part1-")
        self.assertTrue(ok, res)
        self.assertEqual(res["handle"], h)
        temps = [n for n in os.listdir(self.tree.root) if n.startswith(".conmux-")]
        self.assertEqual(len(temps), 1)
        self.assertEqual(stat.S_IMODE(os.stat(self.tree.path(temps[0])).st_mode), 0o600)
        self.assertEqual(c.write_data(h, b"part2-")[1]["written"], 12)
        self.assertEqual(c.write_data(h, b"x" * 100000)[1]["written"], 100012)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"original")         # untouched until the commit
        ok, res = c.write_commit(h)
        self.assertTrue(ok, res)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"part1-part2-" + b"x" * 100000)
        self.no_temp()
        # abort: the temporary file goes, the file stays
        h, (ok, res) = c.write_begin(p, b"never")
        self.assertEqual(c.write_abort(h), (True, {}))
        self.assertEqual(os.path.getsize(p), 100012)
        self.no_temp()
        ok, res = c.write_commit(h)
        self.assertEqual((ok, res["error"]), (False, "no-such-write"))
        # a client that goes with a write open leaves no temporary file
        d = self.client()
        h, (ok, res) = d.write_begin(p, b"abandoned")
        self.assertTrue(ok)
        d.close()
        c.wait(lambda: not [n for n in os.listdir(self.tree.root) if n.startswith(".conmux-")],
               what="temporary file removed")
        self.assertEqual(os.path.getsize(p), 100012)

    def test_refuses_a_file_changed_since_read(self):
        c = self.client()
        p = self.tree.file("cfg", b"v1")
        size, mt, _off, data = c.read(p, 0, 100)
        with open(p, "ab") as f:                             # someone else writes
            f.write(b" and more")
        ok, res = c.write(p, b"mine", size=size, mtime_ns=mt)
        self.assertEqual((ok, res["error"], res["size"]), (False, "changed", 11))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"v1 and more")
        ok, res = c.write(p, b"mine", flags=proto.WF_COMMIT | proto.WF_FORCE, size=size,
                          mtime_ns=mt)
        self.assertTrue(ok, res)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"mine")
        # unchanged since read: accepted
        size, mt, _off, data = c.read(p, 0, 100)
        self.assertTrue(c.write(p, b"again", size=size, mtime_ns=mt)[0])
        # a change between begin and commit is caught at the commit
        size, mt, _off, data = c.read(p, 0, 100)
        h, (ok, res) = c.write_begin(p, b"late", size=size, mtime_ns=mt)
        self.assertTrue(ok)
        with open(p, "wb") as f:
            f.write(b"racer!")
        ok, res = c.write_commit(h)
        self.assertEqual((ok, res["error"]), (False, "changed"))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"racer!")
        # deleted since read: changed too; WF_EXCL refuses an existing file
        os.unlink(p)
        ok, res = c.write(p, b"x", size=6, mtime_ns=mt)
        self.assertEqual(res["error"], "changed")
        q = self.tree.file("exists", b"1")
        ok, res = c.write(q, b"2", flags=proto.WF_COMMIT | proto.WF_EXCL)
        self.assertEqual((ok, res["error"]), (False, "exists"))
        self.assertTrue(c.write(self.tree.path("fresh"), b"2", flags=proto.WF_COMMIT | proto.WF_EXCL)[0])
        self.no_temp()

    def test_server_killed_between_temp_write_and_rename_leaves_the_old_file(self):
        c = self.client()
        p = self.tree.file("precious", b"old and good")
        h, (ok, res) = c.write_begin(p, b"half of the new")
        self.assertTrue(ok)
        self.assertTrue(c.write_data(h, b" content")[0])
        os.kill(self.srv.pid, signal.SIGKILL)
        self.srv.wait()
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"old and good")

    def test_read_only_client_may_read_but_not_write(self):
        p = self.tree.file("ro", b"keep")
        c = self.client(readonly=True)
        lid = c.open(self.tree.root)["listing"]
        c.wait_done(lid)
        self.assertEqual([r[0] for r in c.rows(lid)], [b"ro"])
        self.assertTrue(c.stat(p)[0])
        self.assertEqual(c.read(p, 0, 10)[3], b"keep")
        self.assertTrue(c.watch(self.tree.root)[0])
        for ans in (c.write(p, b"no"), c.write_begin(p, b"no")[1], c.write_commit(5),
                    c.write_data(5, b"x"), c.write_abort(5)):
            self.assertEqual((ans[0], ans[1]["error"]), (False, "read-only"))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"keep")
        self.no_temp()


class AtomicUnit(unittest.TestCase):
    """The write engine on its own: a failing rename leaves the old file."""

    @unittest.skipUnless(LINUX, "Linux only")
    def test_failed_rename_leaves_the_old_file_and_no_temp(self):
        t = Tree()
        self.addCleanup(t.close)
        p = t.file("x", b"before")
        w = fs.write_begin(1, p, 0, 0, -1, -1, b"after", 0o022)
        self.assertTrue(os.path.exists(w.tmp))

        def boom(a, b):
            raise OSError(5, "simulated crash before rename")
        saved = fs._rename
        fs._rename = boom
        try:
            with self.assertRaises(OSError):
                fs.write_commit(w)
        finally:
            fs._rename = saved
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"before")
        self.assertEqual(os.listdir(t.root), ["x"])


class Watch(FsTest):
    def test_inotify_create_modify_rename_delete(self):
        c = self.client()
        d = self.tree.mkdir("w")
        ok, res = c.watch(d)
        self.assertEqual((ok, res["mode"]), (True, "inotify"))
        wid = res["watch"]
        self.assertEqual(self.status(c)["inotify"], "on")
        with open(os.path.join(d, b"a"), "wb") as f:
            c.wait_watch(lambda e: e == (wid, proto.W_CREATE, 0, b"a"), what="create")
            f.write(b"data")
            f.flush()
            c.wait_watch(lambda e: e[1] & proto.W_MODIFY and e[3] == b"a", what="modify")
        os.rename(os.path.join(d, b"a"), os.path.join(d, b"b"))
        fr = c.wait_watch(lambda e: e[1] == proto.W_MOVED_FROM, what="moved from")[0]
        to = c.wait_watch(lambda e: e[1] == proto.W_MOVED_TO, what="moved to")[0]
        self.assertEqual((fr[3], to[3]), (b"a", b"b"))
        self.assertEqual(fr[2], to[2])
        self.assertNotEqual(fr[2], 0)
        os.unlink(os.path.join(d, b"b"))
        c.wait_watch(lambda e: e == (wid, proto.W_DELETE, 0, b"b"), what="delete")
        os.mkdir(os.path.join(d, b"sub"))
        c.wait_watch(lambda e: e == (wid, proto.W_CREATE | proto.W_ISDIR, 0, b"sub"), what="mkdir")
        os.rmdir(os.path.join(d, b"sub"))
        # removed watch: no more events; a second watch of the same dir
        # by another client shares the kernel watch
        e2 = self.client()
        wid2 = e2.watch(d)[1]["watch"]
        self.assertEqual(c.unwatch(wid), (True, {}))
        self.assertEqual(self.status(c)["watches"]["inotify"], 1)
        n = len(c.watch_events)
        open(os.path.join(d, b"later"), "wb").close()
        e2.wait_watch(lambda e: e[3] == b"later", what="event for the other client")
        c.drain(0.2)
        self.assertEqual(len(c.watch_events), n)
        # the watched directory itself goes
        os.unlink(os.path.join(d, b"later"))
        os.rmdir(d)
        e2.wait_watch(lambda e: e[0] == wid2 and e[1] & proto.W_GONE, what="gone")
        ok, res = c.unwatch(999)
        self.assertEqual((ok, res["error"]), (False, "no-such-watch"))

    def test_watch_of_missing_path(self):
        c = self.client()
        ok, res = c.watch(self.tree.path("nothing"))
        self.assertEqual((ok, res["error"]), (False, "not-found"))


class PolledWatch(FsTest):
    extra_env = {"CONMUX_FS_WATCH": "poll", "CONMUX_FS_POLL_INTERVAL": "0.2"}

    def test_poll_fallback_runs_only_while_a_directory_is_shown(self):
        c = self.client()
        st = self.status(c)
        self.assertEqual((st["force_poll"], st["poll_timer"], st["poll_interval"]), (True, False, 0.2))
        self.assertEqual(c.ok("stats")["timers"], 0)
        d = self.tree.mkdir("p")
        ok, res = c.watch(d)
        self.assertEqual((ok, res["mode"]), (True, "poll"))
        wid = res["watch"]
        self.assertTrue(self.status(c)["poll_timer"])
        self.assertEqual(self.status(c)["inotify"], "off")
        open(os.path.join(d, b"new"), "wb").close()
        c.wait_watch(lambda e: e[0] == wid and e[1] == proto.W_CHANGED, what="changed")
        n = len(c.watch_events)
        c.drain(0.7)                                       # nothing changed: no event
        self.assertEqual(len(c.watch_events), n)
        c.unwatch(wid)
        self.assertFalse(self.status(c)["poll_timer"])
        self.assertEqual(c.ok("stats")["timers"], 0)
        # a disconnecting client takes its polled watches (and the timer) along
        wid = c.watch(d)[1]["watch"]
        c.close()
        e = self.client()
        e.wait(lambda: not self.status(e)["poll_timer"], what="timer gone")
        self.assertEqual(self.status(e)["watches"]["poll"], 0)

    def test_polled_watch_sees_the_directory_go(self):
        c = self.client()
        d = self.tree.mkdir("gone")
        wid = c.watch(d)[1]["watch"]
        os.rmdir(d)
        c.wait_watch(lambda e: e[0] == wid and e[1] == proto.W_GONE, what="gone")


class DefaultPoll(FsTest):
    def test_default_poll_interval_is_two_seconds_and_no_timer_idle(self):
        c = self.client()
        st = self.status(c)
        self.assertEqual((st["poll_interval"], st["poll_timer"], st["force_poll"]), (2.0, False, False))


class Threads(FsTest):
    def test_no_thread_and_no_cpu_when_idle(self):
        c = self.client()
        base = len(os.listdir("/proc/%d/task" % self.srv.pid))
        for i in range(300):
            self.tree.file("f%d" % i, b"x")
        lid = c.open(self.tree.root)["listing"]
        c.wait_done(lid)
        c.stat(self.tree.root)
        c.read(self.tree.path("f1"), 0, 1)
        c.write(self.tree.path("w"), b"x")
        c.watch(self.tree.root)
        c.wait(lambda: self.status(c)["threads"] == 0, what="workers ended")
        st = self.status(c)
        self.assertGreater(st["threads_started"], 0)
        c.wait(lambda: len(os.listdir("/proc/%d/task" % self.srv.pid)) == base,
               what="threads gone from /proc")
        self.assertEqual(st["switch_interval"], sys.getswitchinterval())   # restored
        t0 = support.proc_cpu_ticks(self.srv.pid)
        pause(1.0)
        self.assertLessEqual(support.proc_cpu_ticks(self.srv.pid) - t0, 1)
        self.assertEqual(c.ok("stats")["timers"], 0)


@unittest.skipUnless(LINUX, "Linux only")
class WorkerFunctions(unittest.TestCase):
    """conmux.fs without a server."""

    def test_scan_and_stat_batch(self):
        t = Tree()
        self.addCleanup(t.close)
        for n in ("b", "a", "c"):
            t.file(n, n.encode() * 3)
        t.mkdir("d")
        s = fs.scan(t.broot)
        try:
            self.assertEqual(s.n, 4)
            names = [s.names[s.offs[i]:s.offs[i + 1]] for i in s.order]
            self.assertEqual(names, [b"d", b"a", b"b", b"c"])
            self.assertTrue(all(f == proto.RF_NOSTAT for f in s.flags))
            b = fs.stat_batch(s.dfd, s.names, s.offs, 0, s.n, s.types)
            sizes = dict((s.names[s.offs[i]:s.offs[i + 1]], b.sizes[i]) for i in range(s.n))
            self.assertEqual(sizes[b"a"], 3)
            self.assertEqual(list(b.flags), [0] * 4)
        finally:
            os.close(s.dfd)

    def test_chunked_sort_equals_one_sort(self):
        import random
        rnd = random.Random(5)
        for n in (fs.SINGLE_SORT_MAX, fs.SINGLE_SORT_MAX + fs.SORT_CHUNK * 2 + 17):
            keys = [(rnd.randint(0, 50), bytes(rnd.getrandbits(8) for _ in range(2)))
                    for _ in range(n)]
            got = fs._sorted_positions(keys)
            self.assertEqual(got, sorted(range(n), key=keys.__getitem__))   # stable too

    def test_build_order_and_masks(self):
        names = [b"x.c", b"a.h", b"B.c", b".d", b"dir"]
        blob = b"".join(names)
        offs = array("I", [0])
        for n in names:
            offs.append(offs[-1] + len(n))
        types = array("B", [proto.T_FILE] * 4 + [proto.T_DIR])
        flags = array("B", [0] * 5)
        sizes = array("q", [3, 1, 2, 0, 4096])
        mtimes = array("q", [1, 2, 3, 4, 5])

        def order(sort, lflags=0, mask=""):
            o = fs.build_order(blob, offs, types, flags, sizes, mtimes, 5, sort, lflags, mask)
            return [names[i] for i in o]
        self.assertEqual(order(proto.SORT_NAME), [b"dir", b".d", b"a.h", b"B.c", b"x.c"])
        self.assertEqual(order(proto.SORT_NAME, proto.LF_CASE), [b"dir", b".d", b"B.c", b"a.h", b"x.c"])
        self.assertEqual(order(proto.SORT_EXT), [b"dir", b".d", b"B.c", b"x.c", b"a.h"])
        self.assertEqual(order(proto.SORT_SIZE), [b"dir", b"x.c", b"B.c", b"a.h", b".d"])
        self.assertEqual(order(proto.SORT_NAME, 0, "*.C"), [b"dir", b"B.c", b"x.c"])
        flags[0] = proto.RF_GONE                            # vanished entries never show
        self.assertEqual(order(proto.SORT_NAME), [b"dir", b".d", b"a.h", b"B.c"])


if __name__ == "__main__":
    unittest.main()
