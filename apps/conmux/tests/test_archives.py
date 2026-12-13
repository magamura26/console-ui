"""F5.1: archives as folders, in process (``conmux.archives``): every
format lists like a directory (nested directories, sizes, times, modes,
names that are not UTF-8 kept as bytes), members read through seekable
streams that equal the original data at any offset without holding a
member in memory, the tar index cached in the state dir (0600 in a 0700
dir, a damaged or stale cache rebuilt, never trusted, a planted link not
followed), the bounds (members, name length, depth, nesting) and hostile
archives (truncated, a member longer than the file, overlapping zip
entries, lying sizes, a pax header claiming gigabytes, a decompression
bomb, garbage) giving per-member errors or one clean error."""
import io
import os
import random
import stat
import struct
import tarfile
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import archives as A
    from conmux import proto as P
    from tests.arc_support import ArcTree, T0, raw_zip, sha


def readb(p):
    with open(p, "rb") as f:
        return f.read()


def names_of(scan):
    return [scan.names[scan.offs[i]:scan.offs[i + 1]] for i in scan.order]


def rows_of(scan):
    out = {}
    for i in scan.order:
        nm = scan.names[scan.offs[i]:scan.offs[i + 1]]
        out[nm] = (scan.types[i], scan.flags[i], scan.modes[i], scan.sizes[i], scan.mtimes[i])
    return out


@unittest.skipUnless(LINUX, "Linux only")
class Base(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.t = ArcTree()
        self.addCleanup(self.t.close)
        self.state = self.env.statedir()
        A.forget_memory()
        self.addCleanup(A.forget_memory)

    def arc(self, *chain):
        a = A.Arc(chain, self.state)
        self.addCleanup(a.close)
        return a


class Formats(Base):
    def test_every_format_lists_like_a_directory(self):
        src = self.t.sample()
        data = readb(os.path.join(src, b"sub", b"deeper", b"data.bin"))
        for fmt in ("tar", "tar.gz", "tar.bz2", "tar.xz"):
            p = self.t.tar(src, fmt)
            a = self.arc(p)
            self.assertEqual(a.index.format, fmt)
            top = names_of(a.index.listing(b""))
            self.assertEqual(top, [b"src"])
            rows = rows_of(a.index.listing(b"src"))
            self.assertEqual(rows[b"sub"][0], P.T_DIR)
            self.assertEqual(rows[b"empty dir"][0], P.T_DIR)
            self.assertEqual(rows[b"link-rel"][0], P.T_LINK)
            self.assertIn(b"bad-\xff\xfe-utf8", rows)
            self.assertIn(b"new\nline", rows)
            self.assertEqual(rows[b"plain.txt"][3], 600)
            self.assertEqual(stat.S_IMODE(rows[b"plain.txt"][2]) & 0o600, 0o600)
            deeper = rows_of(a.index.listing(b"src/sub/deeper"))
            self.assertEqual(deeper[b"data.bin"][3], len(data))
            sub = rows_of(a.index.listing(b"src/sub"))
            self.assertEqual(stat.S_IMODE(sub[b"mode.sh"][2]), 0o750)
            size, mt, off, got = a.read(b"src/sub/deeper/data.bin", 1000, 5000)
            self.assertEqual((size, got), (len(data), data[1000:6000]), fmt)
            size, _mt, _o, got = a.read(b"src/sparse.img", (5 << 20) - 4, 100)
            self.assertEqual(got, bytes(4) + b"end of sparse\n", fmt)

    def test_zip_and_raw_names(self):
        p = self.t.zipw([(b"d/", b"", 0o40755), (b"d/e/f.txt", b"deep\n" * 200, 0o100640),
                         (b"top-\xff.bin", b"\x00\x01" * 50, 0o100600),
                         ("ünï.txt".encode(), b"u", 0o100644),
                         (b"ctl-\x1b[31m-name", b"esc", 0o100644),
                         (b"l", b"d/e/f.txt", 0o120777)])
        a = self.arc(p)
        rows = rows_of(a.index.listing(b""))
        self.assertEqual(set(rows), {b"d", b"top-\xff.bin", "ünï.txt".encode(),
                                     b"ctl-\x1b[31m-name", b"l"})
        self.assertEqual(rows[b"l"][0], P.T_LINK)
        self.assertEqual(stat.S_IMODE(rows[b"top-\xff.bin"][2]), 0o600)
        self.assertEqual(rows[b"top-\xff.bin"][4], T0)
        self.assertEqual(names_of(a.index.listing(b"d/e")), [b"f.txt"])
        self.assertEqual(a.read(b"d/e/f.txt", 995, 10)[3], (b"deep\n" * 200)[995:1005])
        self.assertEqual(a.stat(b"l")["type"], "link")
        # names are data: shown escaped, the control sequence never raw
        from conmux import fm_model as M
        self.assertNotIn("\x1b", M.display_name(M.b2s(b"ctl-\x1b[31m-name")))

    def test_zip_with_a_wrong_utf8_flag_is_shown_escaped(self):
        # flag 0x800 says UTF-8, the bytes are not: kept raw, not guessed
        blob = raw_zip([(b"caf\xe9.txt", b"x", {"flag": 0x800})])
        p = self.t.write("flag.zip", blob)
        a = self.arc(p)
        self.assertEqual(names_of(a.index.listing(b"")), [b"caf\xe9.txt"])
        self.assertEqual(P.fs_display(b"caf\xe9.txt"), "caf\\xe9.txt")

    def test_single_file_formats(self):
        import bz2
        import lzma
        data = b"".join(b"line %06d\n" % i for i in range(20000))
        for fmt, name, opener in (("gz", "log.txt.gz", None), ("bz2", "log.txt.bz2", bz2.open),
                                  ("xz", "log.txt.xz", lzma.open)):
            if opener is None:
                p = self.t.gz(data, name)
            else:
                p = self.t.path(name)
                with opener(p, "wb") as f:
                    f.write(data)
            a = self.arc(p)
            self.assertEqual(a.index.format, fmt)
            self.assertEqual(names_of(a.index.listing(b"")), [b"log.txt"])
            rows = rows_of(a.index.listing(b""))
            self.assertEqual(rows[b"log.txt"][3], len(data), fmt)
            self.assertEqual(a.read(b"log.txt", 150000, 22)[3], data[150000:150022])

    def test_nested_archives_open_only_to_a_small_depth(self):
        inner = self.t.zipw([(b"a.txt", b"inner a", 0o100644)], "inner.zip")
        mid = self.t.path("mid.tar.gz")
        with tarfile.open(mid, "w:gz") as t:
            t.add(os.fsdecode(inner), "x/inner.zip")
        outer = self.t.zipw([(b"mid.tar.gz", readb(mid), 0o100644)], "outer.zip")
        a = self.arc(outer, b"mid.tar.gz", b"x/inner.zip")
        self.assertEqual(a.read(b"a.txt", 0, 100)[3], b"inner a")
        with self.assertRaises(P.ProtocolError):
            P.encode_fs_arc_open(1, (outer, b"a", b"b", b"c"), b"")
        with self.assertRaises(A.ArcError) as cm:
            A.Arc((outer, b"a", b"b", b"c"))
        self.assertEqual(cm.exception.code, "too-deep")
        with self.assertRaises(A.ArcError):
            A.Arc((outer, b"nope.zip"))

    def test_not_an_archive(self):
        p = self.t.write("plain.zip", b"this is not a zip at all" * 10)
        with self.assertRaises(A.ArcError) as cm:
            A.Arc((p,), self.state)
        self.assertIn(cm.exception.code, ("not-archive", "damaged"))
        d = self.t.path("adir")
        os.mkdir(d)
        with self.assertRaises(A.ArcError) as cm:
            A.Arc((d,), self.state)
        self.assertEqual(cm.exception.code, "not-regular")
        fifo = self.t.path("fifo.zip")
        os.mkfifo(fifo)
        with self.assertRaises(A.ArcError) as cm:   # refused before it is opened: no hang
            A.Arc((fifo,), self.state)
        self.assertEqual(cm.exception.code, "not-regular")

    def test_sort_and_mask_like_a_directory(self):
        p = self.t.zipw([(b"b.txt", b"12", 0o100644), (b"a.log", b"1234", 0o100644),
                         (b"c.txt", b"1", 0o100644), (b"z/", b"", 0o40755)])
        idx = self.arc(p).index
        self.assertEqual(names_of(idx.listing(b"")), [b"z", b"a.log", b"b.txt", b"c.txt"])
        self.assertEqual(names_of(idx.listing(b"", P.SORT_SIZE)), [b"z", b"a.log", b"b.txt", b"c.txt"])
        self.assertEqual(names_of(idx.listing(b"", P.SORT_NAME, 0, "*.txt")), [b"z", b"b.txt", b"c.txt"])
        self.assertEqual(names_of(idx.listing(b"", P.SORT_NAME, P.LF_REVERSE)),
                         [b"z", b"c.txt", b"b.txt", b"a.log"])


class Streams(Base):
    def test_random_access_equals_the_data_and_memory_stays_bounded(self):
        old = A.CKPT_SPACING
        A.CKPT_SPACING = 256 << 10
        self.addCleanup(setattr, A, "CKPT_SPACING", old)
        rnd = random.Random(5)
        data = bytes(rnd.getrandbits(8) for _ in range(200000)) * 20     # 4 MB, compressible
        src = self.t.path("big")
        os.mkdir(src)
        with open(os.path.join(src, b"big.bin"), "wb") as f:
            f.write(data)
        for p, member in ((self.t.tar(src, "tar.gz"), b"big/big.bin"),
                          (self.t.tar(src, "tar.xz"), b"big/big.bin"),
                          (self.t.zipw([(b"big.bin", data, 0o100644)], "big.zip"), b"big.bin")):
            a = self.arc(p)
            i, s = a.reader(member)
            for _ in range(60):
                off = rnd.randrange(len(data))
                n = rnd.randrange(1, 70000)
                self.assertEqual(a.read(member, off, n)[3], data[off:off + n], p)
                if hasattr(s, "cache"):
                    self.assertLessEqual(len(s.cache), A.CACHE_BLOCKS)
            base = a.levels[0][2]
            if base is not None and getattr(base, "ckpts", None) is not None:
                self.assertGreater(len(base.ckpts), 0)       # gz: checkpoints, no full restart

    def test_viewing_a_member_does_not_read_the_whole_archive(self):
        src = self.t.path("many")
        os.mkdir(src)
        rnd = random.Random(1)
        for k in range(40):
            with open(os.path.join(src, b"f%02d" % k), "wb") as f:
                f.write(bytes(rnd.getrandbits(8) for _ in range(100000)))
        p = self.t.tar(src, "tar.gz")
        self.arc(p)                                   # builds the index (reads it all)
        A.forget_memory()
        a = self.arc(p)                               # from the cache file
        self.assertEqual(a.how[0][0], "disk")
        a.read(b"many/f00", 0, 4096)
        self.assertLess(a.source.bytes_read, os.path.getsize(p) // 4)


class Cache(Base):
    def test_second_open_from_the_cache_file(self):
        p = self.t.tar(self.t.sample(), "tar.gz")
        self.assertEqual(self.arc(p).how[0][0], "built")
        self.assertEqual(self.arc(p).how[0][0], "memory")
        A.forget_memory()
        a = self.arc(p)
        self.assertEqual(a.how[0][0], "disk")
        self.assertIn(b"src", names_of(a.index.listing(b"")))
        d = os.path.join(self.state, "archives")
        st = os.lstat(d)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
        files = os.listdir(d)
        self.assertEqual(len(files), 1)
        self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(d, files[0])).st_mode), 0o600)

    def _cache_file(self, p):
        st = os.stat(p)
        return A.cache_path(self.state, A.file_key(st))

    def test_damaged_cache_is_rebuilt_not_trusted(self):
        p = self.t.tar(self.t.sample(), "tar.gz")
        self.arc(p)
        cf = self._cache_file(p)
        blob = bytearray(readb(cf))
        blob[len(blob) // 2] ^= 0xFF
        with open(cf, "wb") as f:
            f.write(blob)
        A.forget_memory()
        a = self.arc(p)
        self.assertEqual(a.how[0][0], "built")
        # a forged file with a valid checksum but wrong arrays
        idx = a.index
        good = idx.dumps(A.file_key(os.stat(p)))
        body = bytearray(good[:-32])
        hl = struct.unpack_from("<I", body, len(A.CACHE_MAGIC))[0]
        off = len(A.CACHE_MAGIC) + 4 + hl + len(idx.names)      # the offsets array
        body[off:off + 4] = struct.pack("<I", 1 << 30)
        import hashlib
        with open(cf, "wb") as f:
            f.write(bytes(body) + hashlib.sha256(bytes(body)).digest())
        A.forget_memory()
        self.assertEqual(self.arc(p).how[0][0], "built")

    def test_stale_cache_after_the_archive_changes(self):
        p = self.t.tar(self.t.sample(), "tar.gz")
        self.arc(p)
        A.forget_memory()
        os.utime(p, ns=(T0, T0))
        self.assertEqual(self.arc(p).how[0][0], "built")

    def test_planted_link_at_the_cache_path_is_not_followed(self):
        p = self.t.tar(self.t.sample(), "tar")
        cf = self._cache_file(p)
        victim = self.t.write("victim", b"keep me")
        os.symlink(victim, cf)
        a = self.arc(p)
        self.assertEqual(a.how[0][0], "built")
        self.assertEqual(readb(victim), b"keep me")
        self.assertFalse(os.path.islink(cf))


class Bounds(Base):
    def test_members_name_length_depth(self):
        old = A.MAX_MEMBERS
        A.MAX_MEMBERS = 50
        self.addCleanup(setattr, A, "MAX_MEMBERS", old)
        p = self.t.zipw([(b"f%03d" % k, b"", 0o100644) for k in range(80)])
        a = self.arc(p)
        self.assertTrue(a.index.info["truncated"])
        self.assertEqual(len(names_of(a.index.listing(b""))), 50)
        A.MAX_MEMBERS = old
        longname = b"x" * (A.MAX_NAME + 10)
        deep = b"/".join([b"d"] * (A.MAX_DEPTH + 5)) + b"/f"
        p = self.t.tar_members([(longname[:100], tarfile.REGTYPE, b"ok", 0o644),
                                (longname, tarfile.REGTYPE, b"long", 0o644),
                                (deep, tarfile.REGTYPE, b"deep", 0o644),
                                (b"../evil", tarfile.REGTYPE, b"e", 0o644),
                                (b"/abs/x", tarfile.REGTYPE, b"a", 0o644)], name="b.tar")
        a = self.arc(p)
        info = a.index.info
        self.assertEqual((info["skipped"], info["unsafe"], info["absolute"]), (2, 1, 1))
        self.assertEqual(set(names_of(a.index.listing(b""))), {longname[:100], b"abs"})


class Hostile(Base):
    def assertClean(self, p, member=None):
        """Either one clean ArcError or a listing; never anything else."""
        try:
            a = A.Arc((p,), self.state)
        except A.ArcError as e:
            return e
        self.addCleanup(a.close)
        if member is not None:
            try:
                a.read(member, 0, 1 << 20)
            except A.ArcError as e:
                return e
        return a

    def test_truncated_tar_gz(self):
        p = self.t.tar(self.t.sample(), "tar.gz")
        blob = readb(p)
        q = self.t.write("cut.tar.gz", blob[:len(blob) // 2])
        r = self.assertClean(q)
        if isinstance(r, A.Arc):
            self.assertIsNotNone(r.index.info["damaged"])

    def test_tar_member_longer_than_the_file(self):
        p = self.t.tar_members([(b"a", tarfile.REGTYPE, b"A" * 2000, 0o644),
                                (b"b", tarfile.REGTYPE, b"B" * 100000, 0o644)])
        blob = readb(p)
        q = self.t.write("short.tar", blob[:5000])
        a = self.assertClean(q)
        self.assertIsInstance(a, A.Arc)
        self.assertEqual(a.read(b"a", 0, 10)[3], b"A" * 10)
        with self.assertRaises(A.ArcError):
            a.read(b"b", 0, 100000)

    def test_zip_overlapping_entries_and_lying_sizes(self):
        blob = raw_zip([(b"one", b"1" * 1000, {}), (b"two", b"2" * 1000, {"hoff": 0}),
                        (b"three", b"3" * 1000, {"usize": 10 ** 9}),
                        (b"four", b"4" * 1000, {"csize": 10 ** 6})])
        p = self.t.write("evil.zip", blob)
        a = self.assertClean(p)
        rows = rows_of(a.index.listing(b""))
        self.assertTrue(rows[b"one"][1] & P.RF_ERROR or rows[b"two"][1] & P.RF_ERROR)
        self.assertTrue(rows[b"four"][1] & P.RF_ERROR)
        for m in (b"one", b"two", b"four"):
            try:
                a.read(m, 0, 2000)
            except A.ArcError:
                pass
        # a size that lies upwards: the data ends where the stream ends
        size, _mt, _o, got = a.read(b"three", 0, 5000)
        self.assertEqual(got, b"3" * 1000)

    def test_pax_header_claiming_gigabytes(self):
        hdr = tarfile.TarInfo("././@PaxHeader")
        hdr.type = tarfile.XHDTYPE
        hdr.size = 3 << 30
        blob = hdr.tobuf(tarfile.USTAR_FORMAT) + b"30 path=" + b"x" * 1000
        p = self.t.write("pax.tar", blob + bytes(10240))
        r = self.assertClean(p)
        self.assertTrue(isinstance(r, A.ArcError) or r.index.info["damaged"])

    def test_decompression_bomb_stops_indexing(self):
        old = A.MAX_RATIO, A.RATIO_SLACK
        A.MAX_RATIO, A.RATIO_SLACK = 50, 1 << 20
        self.addCleanup(lambda: setattr(A, "MAX_RATIO", old[0]) or setattr(A, "RATIO_SLACK", old[1]))
        ti = tarfile.TarInfo("zeros")
        ti.size = 64 << 20
        p = self.t.path("bomb.tar.gz")
        import gzip
        with gzip.open(p, "wb") as f:
            f.write(ti.tobuf())
            z = bytes(1 << 20)
            for _ in range(64):
                f.write(z)
            ti2 = tarfile.TarInfo("after")
            f.write(ti2.tobuf())
        r = self.assertClean(p)
        self.assertIsInstance(r, A.Arc)
        self.assertIn("times the compressed size", r.index.info["damaged"])

    def test_garbage_with_archive_magic(self):
        rnd = random.Random(9)
        for magic, name in ((b"PK\x03\x04", "g.zip"), (b"\x1f\x8b\x08\x00", "g.tar.gz"),
                            (b"BZh91AY&SY", "g.bz2"), (b"\xfd7zXZ\x00", "g.xz")):
            for k in range(5):
                blob = magic + bytes(rnd.getrandbits(8) for _ in range(rnd.randrange(10, 5000)))
                p = self.t.write("%d-%s" % (k, name), blob)
                r = self.assertClean(p)
                if isinstance(r, A.Arc):
                    for i in range(r.index.n):
                        if r.index.types[i] == P.T_FILE:
                            try:
                                r.read(r.index.path(i), 0, 4096)
                            except A.ArcError:
                                pass

    def test_fuzzed_valid_archives(self):
        rnd = random.Random(11)
        src = self.t.sample()
        for fmt in ("tar", "tar.gz", "zip"):
            if fmt == "zip":
                base = readb(self.t.zipw([(b"a/b%d" % k, os.urandom(500) * 3, 0o100644)
                                          for k in range(20)], "base.zip"))
            else:
                base = readb(self.t.tar(src, fmt))
            for k in range(25):
                blob = bytearray(base)
                for _ in range(rnd.randrange(1, 8)):
                    blob[rnd.randrange(len(blob))] = rnd.getrandbits(8)
                p = self.t.write("fz%d.%s" % (k, fmt), bytes(blob))
                A.forget_memory()
                r = self.assertClean(p)
                if isinstance(r, A.Arc):
                    for i in range(min(r.index.n, 30)):
                        if r.index.types[i] == P.T_FILE:
                            try:
                                r.read(r.index.path(i), rnd.randrange(1000), 4096)
                            except A.ArcError:
                                pass


class Tools(Base):
    def test_missing_tools_only_hide_formats(self):
        old = os.environ.get("PATH")
        empty = self.t.path("emptybin")
        os.mkdir(empty)
        os.environ["PATH"] = os.fsdecode(empty)
        self.addCleanup(os.environ.__setitem__, "PATH", old)
        A.reset_tools()
        self.addCleanup(A.reset_tools)
        f = A.formats()
        for fmt in ("7z", "rar", "zst", "tar.zst"):
            self.assertNotIn(fmt, f["browse"])
            self.assertNotIn(fmt, f["extract"])
        self.assertEqual(f["pack"], ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz"])
        p = self.t.write("x.7z", b"7z\xbc\xaf\x27\x1c" + bytes(100))
        with self.assertRaises(A.ArcError) as cm:
            A.Arc((p,), self.state)
        self.assertEqual(cm.exception.code, "not-archive")


if __name__ == "__main__":
    unittest.main()
