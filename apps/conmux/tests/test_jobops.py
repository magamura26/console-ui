"""F7.1, F7.2, F7.3, F7.4, F7.5, F7.7 in the job host: the added ops ``find``,
``du``, ``verify``, ``compare``, ``rename``, ``utime`` and the result rows
of ``checksum``, through the host protocol (``HostProc``), Linux only."""
import hashlib
import os
import stat
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import jobhost, jobops, jobops_query as Q
    from tests.fs_support import Tree
    from tests.jobs_support import HostProc


def _write(path, data, mode=None):
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(path, mode)


@unittest.skipUnless(LINUX, "Linux only")
class OpsTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.tree = Tree(prefix="conmux-ops-")
        self.addCleanup(self.tree.close)
        self.root = os.fsdecode(self.tree.path())
        self.host = HostProc(self.env, "t")
        self.addCleanup(self.host.close)

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def run_job(self, op, sources, target=None, state="done", **opts):
        jid = self.host.start(op, [s.encode() if isinstance(s, str) else s for s in sources],
                              target, **opts)
        s = self.host.wait_state(jid, "done", "failed", "cancelled")
        self.assertEqual(s["state"], state, (s, self.host.file_events(jid), self.host.log()))
        return jid, s

    def rows(self, jid, first=0, count=500):
        res = self.host.must("control", job=jid, action="results",
                             value={"first": first, "count": count})
        return res["rows"], res

    def refused(self, op, sources, code, **opts):
        spec = {"op": op, "sources": list(sources), "options": opts}
        ok, res = self.host.request("start", spec=spec)
        self.assertFalse(ok, res)
        self.assertEqual(res["error"], code, res)


class Rows(OpsTest):
    def test_rows_are_fetched_in_windows_and_released(self):
        for i in range(30):
            _write(self.p("d", "f%02d.txt" % i), b"x")
        jid, s = self.run_job("find", [self.p("d")], masks="*.txt")
        self.assertEqual(s["found"], 30)
        rows, res = self.rows(jid, 0, 10)
        self.assertEqual(len(rows), 10)
        self.assertEqual(res["total"], 30)
        rows2, _ = self.rows(jid, 25, 100)
        self.assertEqual(len(rows2), 5)
        _r, res = self.rows(jid, 0, 100000)
        self.assertLessEqual(len(_r), jobops.MAX_WINDOW)
        res = self.host.must("control", job=jid, action="release")
        rows, res = self.rows(jid)
        self.assertEqual(rows, [])
        self.assertEqual(res["total"], 30)

    def test_bad_window_is_refused(self):
        _write(self.p("d", "a"), b"x")
        jid, _s = self.run_job("find", [self.p("d")])
        for value in ({"first": -1}, {"count": "x"}, 5):
            ok, res = self.host.request("control", job=jid, action="results", value=value)
            self.assertFalse(ok)
            self.assertEqual(res["error"], "bad-args")

    def test_max_results_bounds_the_rows_and_says_so(self):
        for i in range(20):
            _write(self.p("d", "f%02d" % i), b"x")
        jid, s = self.run_job("find", [self.p("d")], max_results=5)
        rows, res = self.rows(jid)
        self.assertEqual((len(rows), res["total"], res["truncated"]), (5, 20, True))
        self.assertEqual(s["found"], 20)

    def test_the_rows_of_old_ended_jobs_go(self):
        _write(self.p("d", "a"), b"x")
        ids = []
        for _ in range(jobops.KEEP_ROWS_JOBS + 3):
            jid, _s = self.run_job("find", [self.p("d")])
            ids.append(jid)
        kept = [bool(self.rows(j)[0]) for j in ids]
        self.assertEqual(kept[-jobops.KEEP_ROWS_JOBS:], [True] * jobops.KEEP_ROWS_JOBS)
        self.assertEqual(kept[:3], [False] * 3)

    def test_the_host_still_imports_no_ui_module(self):
        st = self.host.must("status")
        mods = st["modules"]
        self.assertFalse([m for m in mods if m.startswith("console_ui")])
        self.assertIn("conmux.jobops_query", mods)


class Find(OpsTest):
    def setUp(self):
        OpsTest.setUp(self)
        _write(self.p("t", "a", "x.txt"), b"hello world\n")
        _write(self.p("t", "a", "y.log"), b"first line\nthe Needle is here\nlast\n")
        _write(self.p("t", "b", "z.txt"), b"needle\n")
        _write(self.p("t", "b", "sub", "deep.txt"), b"NEEDLE deep\n")
        _write(self.p("t", "binary.bin"), b"\0\0\0 needle \0")
        _write(self.p("t", "latin.txt"), "caf\xe9 au lait\n".encode("latin-1"))
        _write(self.p("t", "wide.txt"), "caf\xe9 wide\n".encode("utf-16-le"))
        os.makedirs(self.p("t", "dir.txt"))
        self.t = self.p("t")

    def paths(self, jid):
        return sorted(os.path.relpath(r[0], self.t) for r in self.rows(jid)[0])

    def test_masks_include_and_exclude(self):
        jid, _s = self.run_job("find", [self.t], masks="*.txt")
        self.assertEqual(self.paths(jid), ["a/x.txt", "b/sub/deep.txt", "b/z.txt", "dir.txt",
                                           "latin.txt", "wide.txt"])
        rows = {os.path.relpath(r[0], self.t): r for r in self.rows(jid)[0]}
        self.assertEqual(rows["dir.txt"][1], "d")
        self.assertEqual(rows["a/x.txt"][1], "f")
        self.assertEqual(rows["a/x.txt"][2], 12)
        jid, _s = self.run_job("find", [self.t], masks="*.txt,*.log|z*,*.bin")
        self.assertEqual(self.paths(jid), ["a/x.txt", "a/y.log", "b/sub/deep.txt", "dir.txt",
                                           "latin.txt", "wide.txt"])
        jid, _s = self.run_job("find", [self.t], masks="X.TXT")
        self.assertEqual(self.paths(jid), ["a/x.txt"])           # case does not matter

    def test_literal_text_ignores_case_and_skips_binary_files(self):
        jid, s = self.run_job("find", [self.t], text="needle")
        self.assertEqual(self.paths(jid), ["a/y.log", "b/sub/deep.txt", "b/z.txt"])
        rows = {os.path.relpath(r[0], self.t): r for r in self.rows(jid)[0]}
        self.assertEqual(rows["a/y.log"][4:], [2, "the Needle is here"])
        self.assertEqual(rows["b/z.txt"][4], 1)
        jid, _s = self.run_job("find", [self.t], text="needle", binary=True)
        self.assertIn("binary.bin", self.paths(jid))
        jid, _s = self.run_job("find", [self.t], text="needle", text_icase=False)
        self.assertEqual(self.paths(jid), ["b/z.txt"])
        self.assertGreater(s["bytes"], 0)

    def test_regular_expression_and_its_error(self):
        jid, _s = self.run_job("find", [self.t], text=r"^NEE+DLE\b", regex=True, masks="*.txt")
        self.assertEqual(self.paths(jid), ["b/sub/deep.txt", "b/z.txt"])
        self.refused("find", [self.t], "bad-args", text="(", regex=True)

    def test_encodings(self):
        jid, _s = self.run_job("find", [self.t], text="caf\xe9", encoding="latin-1", masks="*.txt")
        self.assertEqual(self.paths(jid), ["latin.txt"])
        jid, _s = self.run_job("find", [self.t], text="caf\xe9", encoding="utf-16-le",
                               masks="*.txt")
        self.assertEqual(self.paths(jid), ["wide.txt"])           # a NUL is no reason to skip UTF-16
        jid, _s = self.run_job("find", [self.t], text="caf\xe9", encoding="utf-8", masks="*.txt")
        self.assertEqual(self.paths(jid), [])
        self.refused("find", [self.t], "bad-args", text="x", encoding="no-such-encoding")

    def test_depth(self):
        jid, _s = self.run_job("find", [self.t], masks="*.txt", depth=1)
        self.assertEqual(self.paths(jid), ["dir.txt", "latin.txt", "wide.txt"])

    def test_odd_names_survive(self):
        name = b"bad\xffname\nx.txt"
        with open(os.path.join(os.fsencode(self.t), name), "wb") as f:
            f.write(b"needle")
        jid, _s = self.run_job("find", [self.t], text="needle", masks="bad*")
        rows = self.rows(jid)[0]
        self.assertEqual([os.fsencode(r[0]) for r in rows], [os.path.join(os.fsencode(self.t), name)])

    def test_a_file_as_root_and_a_missing_one_are_errors_not_a_crash(self):
        jid, s = self.run_job("find", [self.p("t", "latin.txt"), self.p("nope")])
        self.assertEqual(s["errors"], 2)
        self.assertEqual(self.rows(jid)[0], [])

    def test_symbolic_links_are_listed_never_followed(self):
        os.symlink(self.t, self.p("t", "loop.txt"))
        jid, _s = self.run_job("find", [self.t], masks="loop.txt")
        rows = self.rows(jid)[0]
        self.assertEqual([r[1] for r in rows], ["l"])
        jid, _s = self.run_job("find", [self.t], text="needle")
        self.assertNotIn("loop.txt", self.paths(jid))

    def test_pause_and_cancel_act_between_steps(self):
        big = self.p("big")
        for i in range(3000):
            _write(os.path.join(big, "d%02d" % (i % 30), "f%04d.txt" % i), b"data %d\n" % i)
        jid = self.host.start("find", [big.encode()], None, masks="*.nomatch", text="zzz")
        self.host.request("control", job=jid, action="pause")
        s = self.host.wait_state(jid, "paused", "done")
        if s["state"] == "paused":
            files = self.host.request("control", job=jid, action="pause")      # still paused
            self.assertFalse(files[0])
            res = self.host.must("control", job=jid, action="resume")
            self.assertEqual(res["summary"]["state"], "running")
        self.host.request("control", job=jid, action="cancel")
        s = self.host.wait_state(jid, "cancelled", "done")
        self.assertIn(s["state"], ("cancelled", "done"))

    def test_a_find_writes_no_journal(self):
        jid, _s = self.run_job("find", [self.t])
        jdir = jobhost.jobs_dir()
        self.assertFalse([n for n in os.listdir(jdir) if n.startswith(jid)])


class Du(OpsTest):
    def setUp(self):
        OpsTest.setUp(self)
        _write(self.p("a", "f1"), b"x" * 100)
        _write(self.p("a", "f2"), b"y" * 200)
        _write(self.p("a", "sub", "f3"), b"z" * 25)
        _write(self.p("a", "sub", "deep", "f4"), b"w" * 5)
        _write(self.p("b", "g"), b"q" * 50)
        os.makedirs(self.p("empty"))
        _write(self.p("loose.bin"), b"l" * 7)

    def table(self, jid):
        return {os.path.basename(r[0]): r for r in self.rows(jid)[0]}

    def test_sizes_files_and_directories(self):
        jid, s = self.run_job("du", [self.p("a"), self.p("b"), self.p("empty"),
                                     self.p("loose.bin")])
        t = self.table(jid)
        self.assertEqual([t["a"][1], t["a"][3], t["a"][4]], [330, 4, 2])     # bytes, files, dirs
        self.assertGreaterEqual(t["a"][2], 330)               # disk usage: whole blocks
        self.assertEqual(t["b"][1], 50)
        self.assertEqual([t["empty"][1], t["empty"][3], t["empty"][4]], [0, 0, 0])
        self.assertEqual((t["loose.bin"][1], t["loose.bin"][3]), (7, 1))
        self.assertEqual(s["found"], 4)

    def test_symbolic_links_are_not_followed(self):
        os.symlink(self.p("a"), self.p("b", "link"))
        jid, _s = self.run_job("du", [self.p("b")])
        self.assertEqual(self.table(jid)["b"][1], 50 + len(self.p("a")))     # the link's own size

    def test_cache_per_directory_mtime(self):
        srcs = [self.p("a"), self.p("b")]
        jid1, s1 = self.run_job("du", srcs)
        self.assertGreater(s1["files"], 0)
        jid2, s2 = self.run_job("du", srcs)
        self.assertEqual(self.table(jid2)["a"][1:], self.table(jid1)["a"][1:])
        self.assertEqual(s2["files"], 0)                       # nothing was read again
        # a new file changes its directory's mtime: that directory is read again
        _write(self.p("a", "sub", "new"), b"n" * 1000)
        jid3, s3 = self.run_job("du", srcs)
        self.assertEqual(self.table(jid3)["a"][1], 1330)
        self.assertGreater(s3["files"], 0)
        self.assertLess(s3["files"], s1["files"] + 1)
        # a file that grows in place changes no directory: the cache does not see it ...
        with open(self.p("a", "f1"), "ab") as f:
            f.write(b"+" * 500)
        jid4, _s = self.run_job("du", srcs)
        self.assertEqual(self.table(jid4)["a"][1], 1330)
        # ... fresh does
        jid5, _s = self.run_job("du", srcs, fresh=True)
        self.assertEqual(self.table(jid5)["a"][1], 1830)

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "root reads everything")
    def test_an_unreadable_directory_is_counted_as_an_error(self):
        os.makedirs(self.p("a", "locked"))
        _write(self.p("a", "locked", "hidden"), b"h" * 10)
        os.chmod(self.p("a", "locked"), 0)
        self.addCleanup(os.chmod, self.p("a", "locked"), 0o700)
        jid, s = self.run_job("du", [self.p("a")])
        self.assertEqual(self.table(jid)["a"][1], 330)
        self.assertGreaterEqual(self.table(jid)["a"][5], 1)
        self.assertGreaterEqual(s["errors"], 1)

    def test_a_missing_source_is_a_row_with_an_error(self):
        jid, _s = self.run_job("du", [self.p("nope")])
        self.assertEqual(self.rows(jid)[0][0][5], 1)


class Verify(OpsTest):
    def test_the_lines_of_a_checksum_file(self):
        P = Q.parse_checksum_line
        h = "a" * 64
        self.assertEqual(P("%s  name with space.txt\n" % h), (h, "name with space.txt"))
        self.assertEqual(P("%s *bin.dat" % h.upper()), (h, "bin.dat"))
        self.assertEqual(P("\\%s  a\\\\b\\nc" % h), (h, "a\\b\nc"))
        self.assertEqual(P("SHA256 (f.txt) = %s" % h), (h, "f.txt"))
        for bad in ("", "# comment", "nothex  file", "%s" % h, "abc  file", "%s file" % h):
            self.assertIsNone(P(bad), bad)

    def test_ok_mismatch_missing_and_error(self):
        _write(self.p("s", "a.txt"), b"alpha")
        _write(self.p("s", "b.txt"), b"beta")
        _write(self.p("s", "sub", "my file.txt"), b"gamma")
        os.makedirs(self.p("s", "adir"))
        sums = []
        for rel, data in (("a.txt", b"alpha"), ("b.txt", b"WRONG"), ("gone.txt", b"x"),
                          ("sub/my file.txt", b"gamma"), ("adir", b"x")):
            sums.append("%s  %s\n" % (hashlib.sha256(data).hexdigest(), rel))
        _write(self.p("s", "SHA256SUMS"), "".join(sums).encode())
        jid, s = self.run_job("verify", [self.p("s", "SHA256SUMS")])
        rows = {os.path.relpath(r[0], self.p("s")): r[1] for r in self.rows(jid)[0]}
        self.assertEqual(rows, {"a.txt": "ok", "b.txt": "mismatch", "gone.txt": "missing",
                                "sub/my file.txt": "ok", "adir": "error"})
        self.assertEqual(s["errors"], 3)
        self.assertEqual((s["files"], s["files_total"]), (5, 5))
        self.assertIn("1 mismatch", s["message"])
        self.assertIn("1 missing", s["message"])
        mism = [r for r in self.rows(jid)[0] if r[1] == "mismatch"][0]
        self.assertEqual(mism[2], hashlib.sha256(b"beta").hexdigest())     # what the file has

    def test_md5_by_the_length_of_the_digest(self):
        _write(self.p("m", "a"), b"alpha")
        _write(self.p("m", "x.md5"), ("%s *a\n" % hashlib.md5(b"alpha").hexdigest()).encode())
        jid, _s = self.run_job("verify", [self.p("m", "x.md5")])
        self.assertEqual([r[1] for r in self.rows(jid)[0]], ["ok"])

    def test_an_unreadable_checksum_file_fails_the_job(self):
        jid = self.host.start("verify", [self.p("nope.sha256").encode()])
        s = self.host.wait_state(jid, "failed")
        self.assertIn("cannot read", s["message"])


class Compare(OpsTest):
    def setUp(self):
        OpsTest.setUp(self)
        self.L, self.R = self.p("L"), self.p("R")
        for side in (self.L, self.R):
            _write(os.path.join(side, "same.txt"), b"same")
            os.utime(os.path.join(side, "same.txt"), (1700000000, 1700000000))
        _write(os.path.join(self.L, "only-left.txt"), b"l")
        _write(os.path.join(self.R, "only-right.txt"), b"r")
        _write(os.path.join(self.L, "size.txt"), b"short")
        _write(os.path.join(self.R, "size.txt"), b"much longer")
        _write(os.path.join(self.L, "time.txt"), b"abcd")
        _write(os.path.join(self.R, "time.txt"), b"abcd")
        os.utime(os.path.join(self.L, "time.txt"), (1700000500, 1700000500))
        os.utime(os.path.join(self.R, "time.txt"), (1700000000, 1700000000))
        _write(os.path.join(self.L, "content.txt"), b"abcd")
        _write(os.path.join(self.R, "content.txt"), b"abce")
        for side in (self.L, self.R):
            os.utime(os.path.join(side, "content.txt"), (1700000000, 1700000000))
        _write(os.path.join(self.L, "kind"), b"file")
        os.makedirs(os.path.join(self.R, "kind"))
        _write(os.path.join(self.L, "d", "in.txt"), b"1")
        _write(os.path.join(self.R, "d", "in.txt"), b"22")
        os.makedirs(os.path.join(self.L, "d-only-left"))

    def table(self, jid):
        return {r[0]: r[1:] for r in self.rows(jid)[0]}

    def test_by_name_size_and_time(self):
        jid, _s = self.run_job("compare", [self.L, self.R])
        self.assertEqual(self.table(jid), {
            "only-left.txt": ["only-left", 1, None], "only-right.txt": ["only-right", None, 1],
            "size.txt": ["size", 5, 11], "time.txt": ["newer-left", 4, 4],
            "kind": ["type", 4, os.stat(os.path.join(self.R, "kind")).st_size],
            "d-only-left": ["only-left", os.stat(os.path.join(self.L, "d-only-left")).st_size, None]})

    def test_content_finds_what_size_and_time_miss(self):
        jid, _s = self.run_job("compare", [self.L, self.R], content=True)
        self.assertEqual(self.table(jid)["content.txt"][0], "content")
        self.assertNotIn("same.txt", self.table(jid))

    def test_recursive_goes_into_common_directories(self):
        jid, _s = self.run_job("compare", [self.L, self.R], recursive=True)
        self.assertEqual(self.table(jid)["d/in.txt"][0], "size")
        jid, _s = self.run_job("compare", [self.L, self.R])
        self.assertNotIn("d/in.txt", self.table(jid))

    def test_by_name_only_and_the_time_tolerance(self):
        jid, _s = self.run_job("compare", [self.L, self.R], by=[])
        self.assertEqual(sorted(self.table(jid)), ["d-only-left", "kind", "only-left.txt",
                                                   "only-right.txt"])
        jid, _s = self.run_job("compare", [self.L, self.R], by=["time"], tolerance=1000)
        self.assertNotIn("time.txt", self.table(jid))

    def test_needs_two_directories(self):
        self.refused("compare", [self.L], "bad-args")
        self.refused("compare", [self.L, self.R], "bad-args", by=["colour"])


class Rename(OpsTest):
    def setUp(self):
        OpsTest.setUp(self)
        self.d = self.p("r")
        os.makedirs(self.d)

    def mk(self, name, data=None):
        _write(os.path.join(self.d, name), (data or name).encode())

    def read(self, name):
        with open(os.path.join(self.d, name), "rb") as f:
            return f.read().decode()

    def rename(self, pairs, state="done", **opts):
        srcs = [os.path.join(self.d, a) for a, _b in pairs]
        dsts = [os.path.join(self.d, b) for _a, b in pairs]
        return self.run_job("rename", srcs, state=state, names=dsts, **opts)

    def test_plain_renames_and_a_move_into_another_directory(self):
        self.mk("a")
        self.mk("b")
        os.makedirs(os.path.join(self.d, "sub"))
        jid, s = self.rename([("a", "a2"), ("b", "sub/b")])
        self.assertEqual((self.read("a2"), self.read("sub/b")), ("a", "b"))
        self.assertFalse(os.path.exists(os.path.join(self.d, "a")))
        self.assertEqual((s["files"], s["errors"]), (2, 0))
        # a journal: the final summary is kept like any job's
        self.assertTrue(os.path.exists(os.path.join(os.fsdecode(jobhost.jobs_dir()), jid + ".done")))

    def test_a_target_that_exists_refuses_the_whole_job(self):
        self.mk("a")
        self.mk("b")
        self.mk("taken", "taken")
        self.refused("rename", [os.path.join(self.d, "a"), os.path.join(self.d, "b")], "exists",
                     names=[os.path.join(self.d, "a2"), os.path.join(self.d, "taken")])
        self.assertEqual(self.read("a"), "a")
        self.assertEqual(self.read("taken"), "taken")

    def test_bad_lists_are_refused(self):
        a, b = os.path.join(self.d, "a"), os.path.join(self.d, "b")
        self.mk("a")
        self.refused("rename", [a], "bad-args", names=[])
        self.refused("rename", [a, a], "bad-args", names=[b, b + "2"])
        self.refused("rename", [a, a + "1"], "bad-args", names=[b, b])
        self.refused("rename", [a], "bad-args", names=[a])
        self.refused("rename", [a], "bad-args", names=["relative"])

    def test_a_swap_goes_through_a_temporary_name(self):
        self.mk("a", "AAA")
        self.mk("b", "BBB")
        jid, s = self.rename([("a", "b"), ("b", "a")])
        self.assertEqual((self.read("a"), self.read("b")), ("BBB", "AAA"))
        self.assertEqual(sorted(os.listdir(self.d)), ["a", "b"])        # no temporary name left
        self.assertEqual(s["errors"], 0)

    def test_a_chain_and_a_cycle_of_three(self):
        for n in "abc":
            self.mk(n, n.upper())
        self.rename([("a", "b"), ("b", "c"), ("c", "d")])                # a chain: c -> d first
        self.assertEqual((self.read("b"), self.read("c"), self.read("d")), ("A", "B", "C"))
        jid, _s = self.rename([("b", "c"), ("c", "d"), ("d", "b")])      # a cycle
        self.assertEqual((self.read("c"), self.read("d"), self.read("b")), ("A", "B", "C"))
        self.assertEqual(sorted(os.listdir(self.d)), ["b", "c", "d"])

    def test_a_missing_source_is_an_error_for_that_pair_only(self):
        self.mk("a")
        jid, s = self.rename([("a", "a2"), ("ghost", "g2")])
        self.assertEqual(self.read("a2"), "a")
        self.assertEqual((s["files"], s["errors"]), (1, 1))
        self.assertTrue(self.host.file_events(jid))

    def test_a_target_that_appeared_meanwhile_is_not_replaced(self):
        self.mk("a")
        self.mk("b", "B")
        # the check at the start passed because the target did not exist; now it does
        jid, s = self.run_job("rename", [os.path.join(self.d, "a")],
                              names=[os.path.join(self.d, "later")])
        self.assertEqual(self.read("later"), "a")
        self.mk("a2")
        self.mk("later2", "keep")
        # direct call of the primitive: never replaces
        with self.assertRaises(FileExistsError):
            from conmux import jobops_write
            jobops_write._renameat2(os.path.join(os.fsencode(self.d), b"a2"),
                                    os.path.join(os.fsencode(self.d), b"later2"))
        self.assertEqual(self.read("later2"), "keep")

    def test_names_that_are_not_utf8(self):
        raw = os.path.join(os.fsencode(self.d), b"bad\xffname")
        with open(raw, "wb") as f:
            f.write(b"x")
        jid, _s = self.run_job("rename", [raw], names=[os.fsdecode(os.path.join(os.fsencode(self.d),
                                                                                b"new\xfe"))])
        self.assertTrue(os.path.exists(os.path.join(os.fsencode(self.d), b"new\xfe")))


class Utime(OpsTest):
    def test_sets_the_times_of_files_and_trees_never_through_links(self):
        _write(self.p("t", "f"), b"x")
        _write(self.p("t", "sub", "g"), b"y")
        outside = self.p("outside")
        _write(outside, b"o")
        os.utime(outside, ns=(5 * 10 ** 9, 6 * 10 ** 9))
        os.symlink(outside, self.p("t", "link"))
        ns = 1600000000 * 10 ** 9 + 123456789
        jid, s = self.run_job("utime", [self.p("t")], mtime_ns=ns, atime_ns=ns - 10 ** 9,
                              recursive=True)
        for rel in ("f", "sub/g", "sub"):
            st = os.stat(self.p("t", rel))
            self.assertEqual((st.st_mtime_ns, st.st_atime_ns), (ns, ns - 10 ** 9), rel)
        st = os.stat(outside)
        self.assertEqual(st.st_mtime_ns, 6 * 10 ** 9)                  # the link's target is untouched
        self.assertEqual(os.lstat(self.p("t", "link")).st_mtime_ns, ns)
        self.assertGreaterEqual(s["files"], 4)

    def test_one_time_only_keeps_the_other(self):
        _write(self.p("f"), b"x")
        os.utime(self.p("f"), ns=(7 * 10 ** 9, 8 * 10 ** 9))
        self.run_job("utime", [self.p("f")], mtime_ns=9 * 10 ** 9)
        st = os.stat(self.p("f"))
        self.assertEqual((st.st_atime_ns, st.st_mtime_ns), (7 * 10 ** 9, 9 * 10 ** 9))

    def test_bad_options(self):
        _write(self.p("f"), b"x")
        self.refused("utime", [self.p("f")], "bad-args")
        self.refused("utime", [self.p("f")], "bad-args", mtime_ns="soon")
        self.refused("utime", [self.p("f")], "bad-args", mtime_ns=1, recursive="yes")


class ChecksumRows(OpsTest):
    def test_the_checksum_job_keeps_rows_beyond_the_summary(self):
        data = {}
        for i in range(12):
            data["f%02d" % i] = os.urandom(50 + i)
            _write(self.p("c", "f%02d" % i), data["f%02d" % i])
        jid, s = self.run_job("checksum", [self.p("c")], algo="sha256")
        rows, res = self.rows(jid)
        self.assertEqual(len(rows), 12)
        for path, digest, size in rows:
            self.assertEqual(digest, hashlib.sha256(data[os.path.basename(path)]).hexdigest())
            self.assertEqual(size, len(data[os.path.basename(path)]))
        self.assertEqual(s["found"], 12)


if __name__ == "__main__":
    unittest.main()
