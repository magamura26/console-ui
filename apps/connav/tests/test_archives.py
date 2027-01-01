"""Tests of archives through the binding: the files Python's ``zipfile`` and
``tarfile`` read and write are the same as the engine's, and an archive is
listed, read, unpacked, changed and packed like a folder."""
import gzip
import io
import lzma
import os
import stat
import subprocess
import sys
import tarfile
import threading
import time
import unittest
import zipfile

import connav_support as support
from connav_support import WINDOWS, Tree, core, idle, names, settle

from apps.connav import text  # noqa: E402
from apps.connav.core import engine, jobs  # noqa: E402

NAMES = {
    "a.txt": b"alpha " * 500,
    "zero": b"",
    "sub/bin": bytes(range(256)) * 400,
    "sub/deep/\u00e4rger \u4e2d!.txt": b"names",
    "sub/deep/" + "n" * 150: b"long",
}
MODES = {"zip": "w", "tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}


class ArchiveTree(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.jobs = jobs.Jobs(self.engine)
        self.addCleanup(self._quiet)

    def _quiet(self):
        for job in self.jobs.all():
            if not job.ended:
                self.jobs.cancel(job.id)
        self.assertTrue(idle(), "an engine thread stays")

    def loc(self, *parts):
        return core.loc_local(self.path(*parts))

    def inside(self, file, member=""):
        at = core.loc_archive(self.loc(file), core.archive_kind(file))
        for name in member.split("/") if member else ():
            at = core.loc_join(at, name)
        return at

    def do(self, kind, sources, dest=None, state="done", **options):
        id = self.jobs.submit(kind, sources, dest, **options)
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual(job.state, state, (job, self.jobs.log(id)))
        return job

    def bytes_of(self, location):
        reader = self.engine.reader(location)
        try:
            return reader.read(0, 1 << 24)
        finally:
            reader.close()

    def fill(self, top):
        for name, data in NAMES.items():
            full = self.path(top, *name.split("/"))
            if not os.path.isdir(os.path.dirname(full)):
                os.makedirs(os.path.dirname(full))
            with open(full, "wb") as f:
                f.write(data)

    def found(self, top):
        out = {}
        for folder, _dirs, files in os.walk(self.path(top)):
            for name in files:
                full = os.path.join(folder, name)
                with open(full, "rb") as f:
                    out[os.path.relpath(full, self.path(top)).replace(os.sep, "/")] = f.read()
        return out

    def list(self, location):
        src = engine.ListingSource(location, engine=self.engine)
        try:
            settle(src)
            self.assertIsNone(src.error)
            return sorted(n for n in names(src) if n != "..")
        finally:
            src.close()


def boxed(call, *args, **kw):
    """The result of a call that is made in a thread of its own, so that one
    which never comes back fails the test and does not hold it."""
    out = []

    def run():
        try:
            out.append((call(*args, **kw), None))
        except core.EngineError as e:
            out.append((None, e))
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(support.LIMIT)
    if not out:
        raise AssertionError("the call does not come back")
    if out[0][1] is not None:
        raise out[0][1]
    return out[0][0]


# Reads the archive named on the command line in every way there is, and
# prints how many bytes of memory the process had more after it than before,
# at its peak.
MEASURE = """
import sys
sys.path[:0] = sys.argv[2:]
import connav_support as support
from connav_support import core

def peak():
    if not support.WINDOWS:
        with open("/proc/self/status") as f:
            return next(int(line.split()[1]) * 1024 for line in f if line.startswith("VmHWM"))
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("peak_set", "set", "a", "b", "c", "d", "file", "peak_file")]
    c = Counters(cb=ctypes.sizeof(Counters))
    get = ctypes.WinDLL("kernel32", use_last_error=True).K32GetProcessMemoryInfo
    get.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    if not get(wintypes.HANDLE(-1), ctypes.byref(c), c.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return c.peak_file

engine = core.Engine()
at = core.loc_archive(core.loc_local(sys.argv[1]), "tar.gz")
before = peak()
info = core.archive_info(engine, at)
print(info[1], peak() - before)
"""


class Exchange(ArchiveTree):
    def test_python_opens_what_is_packed_here(self):
        self.fill("src")
        want = {"src/" + n: d for n, d in NAMES.items()}
        for file in ("a.zip", "a.tar", "a.tar.gz"):
            job = self.do("pack", [self.loc("src")], self.loc(file))
            self.assertEqual((job.files_done, job.errors), (len(NAMES), 0))
            if file == "a.zip":
                with zipfile.ZipFile(self.path(file)) as z:
                    self.assertIsNone(z.testzip())
                    got = {i.filename: z.read(i) for i in z.infolist() if not i.filename.endswith("/")}
                    self.assertIn("src/sub/deep/", z.namelist())
            else:
                with tarfile.open(self.path(file)) as t:
                    got = {m.name: t.extractfile(m).read() for m in t if m.isfile()}
                    self.assertIn("src/sub/deep", t.getnames())
            self.assertEqual(got, want, file)

    def test_what_python_packs_is_read_here(self):
        for kind, mode in MODES.items():
            file = "p." + kind
            if kind == "zip":
                with zipfile.ZipFile(self.path(file), mode) as z:
                    for i, (name, data) in enumerate(NAMES.items()):
                        z.writestr(name, data, (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)[i % 2])
            else:
                with tarfile.open(self.path(file), mode) as t:
                    for i, (name, data) in enumerate(NAMES.items()):
                        t.format = (tarfile.PAX_FORMAT, tarfile.GNU_FORMAT)[i % 2]
                        info = tarfile.TarInfo(name)
                        info.size, info.mtime = len(data), 1500000000
                        t.addfile(info, io.BytesIO(data))
            self.assertEqual(core.archive_probe(self.engine, self.loc(file)), kind)
            self.assertEqual(self.list(self.inside(file)), ["a.txt", "sub", "zero"])
            info = core.archive_info(self.engine, self.inside(file))
            self.assertEqual(info[:4] + info[5:], (kind, len(NAMES), 2, sum(map(len, NAMES.values())), kind == "zip", 0, []))
            for name, data in NAMES.items():
                self.assertEqual(self.bytes_of(self.inside(file, name)), data, (kind, name))
            os.mkdir(self.path("out-" + kind))
            self.do("copy", [self.inside(file)], self.loc("out-" + kind))
            self.assertEqual(self.found("out-" + kind), NAMES)

    def test_python_opens_a_zip_that_was_changed_here(self):
        with zipfile.ZipFile(self.path("c.zip"), "w", zipfile.ZIP_DEFLATED) as z:
            z.comment = b"a comment"
            for name, data in NAMES.items():
                z.writestr(name, data)
            # its sizes are behind the data, as in a zip written to a pipe
            with z.open("behind", "w", force_zip64=True) as f:
                f.write(b"wide" * 1000)
        with open(self.path("new"), "wb") as f:
            f.write(b"new" * 9)
        self.do("copy", [self.loc("new")], self.inside("c.zip", "sub"))
        self.do("copy", [self.loc("new")], self.inside("c.zip"), name="a.txt", exists="overwrite")
        self.do("delete", [self.inside("c.zip", "zero")], trash=False)
        self.do("mkdir", [self.inside("c.zip", "empty")])
        want = dict(NAMES, behind=b"wide" * 1000)
        del want["zero"]
        want.update({"a.txt": b"new" * 9, "sub/new": b"new" * 9, "empty/": b""})
        with zipfile.ZipFile(self.path("c.zip")) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.comment, b"a comment")
            self.assertEqual({n: z.read(n) for n in z.namelist()}, want)

    def test_a_large_member_written_as_a_stream(self):
        with open(self.path("big"), "wb") as f:
            for i in range(24):
                f.write(bytes([i]) * (1 << 20))
        for level in (0, 6):
            file = "big%d.zip" % level
            self.do("pack", [self.loc("big")], self.loc(file), level=level)
            with zipfile.ZipFile(self.path(file)) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(z.getinfo("big").file_size, 24 << 20)


class Places(ArchiveTree):
    def test_an_archive_is_a_place(self):
        file = self.loc("x!y.zip")
        with zipfile.ZipFile(self.path("x!y.zip"), "w") as z:
            z.writestr("d/f", b"1")
        root = core.loc_archive(file, "zip")
        self.assertEqual(root, "zip:" + file.replace("!", "!!") + "!/")
        self.assertEqual(core.loc_parse(root), root)
        self.assertEqual(core.loc_scheme(root), "zip")
        self.assertIsNone(core.loc_path(root))
        self.assertEqual(core.loc_parent(root), core.loc_parent(file))
        member = core.loc_join(core.loc_join(root, "d"), "f")
        self.assertEqual(core.loc_archive_parts(member), (file, "d/f"))
        self.assertEqual(core.loc_archive_parts(root), (file, ""))
        self.assertIsNone(core.loc_archive_parts(file))
        self.assertIsNone(core.archive_info(self.engine, file))
        self.assertEqual(core.loc_parent(core.loc_parent(member)), root)
        with self.assertRaises(core.EngineError) as e:
            core.loc_archive(file, "rar")
        self.assertEqual(e.exception.code, "invalid-argument")
        for name, kind in (("A.ZIP", "zip"), ("a.tgz", "tar.gz"), ("a.tar.bz2", "tar.bz2"), ("a.txz", "tar.xz"),
                           ("a.tar", "tar"), ("a.7z", None), ("a.gz", None), (".zip", None)):
            self.assertEqual(core.archive_kind(name), kind, name)
        formats = {f[0]: f[1:] for f in core.archive_formats()}
        self.assertEqual(set(formats), set(MODES))
        self.assertEqual(formats["zip"][0], "zip")
        self.assertEqual([k for k, f in formats.items() if f[3]], ["zip", "tar.gz", "tar"])
        self.assertEqual(dict(core.archive_limits())["ratio"], 100)

    def test_a_viewer_reads_a_member(self):
        self.fill("src")
        self.do("pack", [self.loc("src")], self.loc("v.tar.gz"))
        src = engine.EngineSource(self.inside("v.tar.gz", "src/sub/bin"), engine=self.engine)
        self.addCleanup(src.close)
        want = NAMES["sub/bin"]
        end = support.time.monotonic() + support.LIMIT
        while True:
            got = src.read(1000, 5000)
            if isinstance(got, bytes) and got:
                break
            self.assertLess(support.time.monotonic(), end)
            support.time.sleep(0.002)
        self.assertEqual((src.size, got), (len(want), want[1000:1000 + len(got)]))

    def test_a_hostile_archive(self):
        def member(name, **kw):
            info = tarfile.TarInfo(name)
            for k, v in kw.items():
                setattr(info, k, v)
            return info
        with tarfile.open(self.path("h.tar"), "w") as t:
            t.addfile(member("../up", size=1), io.BytesIO(b"x"))
            t.addfile(member("/abs", size=1), io.BytesIO(b"x"))
            t.addfile(member("ln", type=tarfile.SYMTYPE, linkname="../../up"))
            t.addfile(member("net", type=tarfile.SYMTYPE, linkname="\\\\.\\x"))
            t.addfile(member("dev", type=tarfile.CHRTYPE))
            t.addfile(member("suid", size=1, mode=0o6755), io.BytesIO(b"x"))
        info = core.archive_info(self.engine, self.inside("h.tar"))
        self.assertEqual(info[6:], (2, [("../up", "unsafe-name"), ("/abs", "unsafe-name")]))
        os.makedirs(self.path("in", "out"))
        id = self.jobs.submit("copy", [self.inside("h.tar")], self.loc("in", "out"), errors="skip")
        self.jobs.wait(id, support.LIMIT)
        self.assertEqual(sorted(line.code for line in self.jobs.log(id)),
                         ["special-file", "unsafe-link", "unsafe-link", "unsafe-name", "unsafe-name"])
        for line in self.jobs.log(id):
            self.assertNotIn("Error (", jobs.log_text(line))
        self.assertEqual(os.listdir(self.path("in", "out")), ["suid"])
        self.assertEqual(sorted(os.listdir(self.path("in"))), ["out"])
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(os.stat(self.path("in", "out", "suid")).st_mode), 0o755)

    def test_errors_without_a_line_show_in_the_counters(self):
        # an archive keeps the first 200 names it left out and the number
        # of all: each is an error of the job, 200 have a line, and the
        # counters say that lines of that kind are not there to read
        with zipfile.ZipFile(self.path("m.zip"), "w") as z:
            z.writestr("good/one.txt", b"one")
            for i in range(300):
                z.writestr("../escape%04d.txt" % i, b"bad")
        os.mkdir(self.path("out"))
        id = self.jobs.submit("copy", [self.inside("m.zip")], self.loc("out"), exists="skip", errors="skip")
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.errors, job.skipped, job.log_lines), ("done", 300, 0, 300))
        self.assertEqual((job.log_written, job.log_kept), ((300, 0, 0), (200, 0, 0)))
        lines = self.jobs.log(id, 0, 10 ** 6)
        self.assertEqual(len(lines), 200)
        self.assertEqual({(line.kind, line.code) for line in lines}, {("error", "unsafe-name")})
        self.assertEqual([line.number for line in lines], list(range(200)))
        self.assertEqual(sorted(os.listdir(self.path("out"))), ["good"])

    def test_the_question_before_a_large_archive(self):
        with zipfile.ZipFile(self.path("r.zip"), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("zeros", bytes(70 << 20))
        os.mkdir(self.path("out"))
        id = self.jobs.submit("copy", [self.inside("r.zip")], self.loc("out"))
        job = self.jobs.wait(id, support.LIMIT)
        q = job.question
        self.assertEqual((q.kind, q.code, q.dst_size), ("unpack", "ratio", 70 << 20))
        said = jobs.question_text(q)
        self.assertIn(q.path, said)
        self.assertIn(format(70 << 20, ","), said)
        self.assertNotIn("{", said)
        self.assertTrue(self.jobs.answer(id, q.id, "cancel"))
        self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "cancelled")
        self.assertEqual(os.listdir(self.path("out")), [])
        self.do("copy", [self.inside("r.zip")], self.loc("out"), ratio="continue")
        self.assertEqual(os.path.getsize(self.path("out", "zeros")), 70 << 20)

    def test_hard_links_that_unpack_to_much(self):
        with tarfile.open(self.path("h.tar"), "w") as t:
            info = tarfile.TarInfo("d/data")
            info.size = 1 << 20
            t.addfile(info, io.BytesIO(os.urandom(1 << 20)))
            for i in range(300):
                info = tarfile.TarInfo("l/%d" % i)
                info.type, info.linkname = tarfile.LNKTYPE, "d/data"
                t.addfile(info)
        os.mkdir(self.path("out"))
        size = os.path.getsize(self.path("h.tar"))
        for member, files in (("", 301), ("l", 300)):
            info = core.archive_info(self.engine, self.inside("h.tar", member))
            self.assertEqual((info[1], info[3]), (files, files << 20))
            self.assertTrue(1 << 20 <= info[4] <= size, info)
            id = self.jobs.submit("copy", [self.inside("h.tar", member)], self.loc("out"))
            q = self.jobs.wait(id, support.LIMIT).question
            self.assertEqual((q.kind, q.code, q.dst_size), ("unpack", "ratio", files << 20))
            self.jobs.answer(id, q.id, "cancel")
            self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "cancelled")
            self.assertEqual(os.listdir(self.path("out")), [])

    def test_an_xz_that_is_cut_does_not_hold_anybody(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
            info = tarfile.TarInfo("big")
            info.size = 1 << 20
            t.addfile(info, io.BytesIO(bytes(1 << 20)))
        raw = buf.getvalue()
        with open(self.path("cut.tar.xz"), "wb") as f:
            f.write(lzma.compress(raw[:1512]) + lzma.compress(raw[1512:])[:26])
        at = self.inside("cut.tar.xz")
        info = boxed(core.archive_info, self.engine, at, timeout=support.LIMIT)
        self.assertEqual(info[6:], (1, [("", "corrupt")]))
        self.assertEqual(self.list(at), ["big"])
        os.mkdir(self.path("out"))
        id = self.jobs.submit("copy", [at], self.loc("out"), errors="skip")
        self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "done")
        self.assertIn("corrupt", [line.code for line in self.jobs.log(id)])
        self.assertEqual(os.listdir(self.path("out")), [])

    def test_a_call_ends_at_its_timeout(self):
        # a gigabyte of zeros in a megabyte
        with tarfile.open(self.path("z.tar"), "w") as t:
            t.addfile(tarfile.TarInfo("m"))
        part = gzip.compress(bytes(16 << 20))
        with open(self.path("z.tar"), "rb") as f:
            head = f.read(512)
        head = bytearray(head)
        head[124:136] = b"77777777777\0"
        head[148:156] = b" " * 8
        head[148:156] = b"%06o\0 " % sum(head)
        with open(self.path("z.tar.gz"), "wb") as f:
            f.write(gzip.compress(bytes(head)))
            for _ in range(64):
                f.write(part)
        at = self.inside("z.tar.gz")
        began = time.monotonic()
        with self.assertRaises(core.EngineError) as e:
            boxed(core.archive_info, self.engine, at, timeout=0.05)
        self.assertEqual(e.exception.code, "timed-out")
        self.assertLess(time.monotonic() - began, 5)
        self.assertTrue(text.has("error.timed-out"))
        with self.assertRaises(core.EngineError) as e:
            core.archive_probe(self.engine, self.loc("z.tar.gz"), timeout=0)
        self.assertEqual(e.exception.code, "timed-out")
        self.assertEqual(core.archive_probe(self.engine, self.loc("z.tar.gz"), timeout=support.LIMIT), "tar.gz")
        self.assertEqual(core.archive_probe(self.engine, self.loc("z.tar.gz"), None), "tar.gz")
        for bad in (-1, float("nan"), float("inf")):
            with self.assertRaises(core.EngineError) as e:
                core.archive_info(self.engine, at, timeout=bad)
            self.assertEqual(e.exception.code, "invalid-argument")

    def test_names_of_owners_take_no_memory(self):
        # 400 members, each with an owner whose name has almost a megabyte
        with tarfile.open(self.path("o.tar.gz"), "w:gz", format=tarfile.PAX_FORMAT, compresslevel=6) as t:
            for i in range(400):
                info = tarfile.TarInfo("m%d" % i)
                info.uname = "%04d" % i + "u" * ((1 << 20) - 100)
                t.addfile(info)
        self.assertLess(os.path.getsize(self.path("o.tar.gz")), 1 << 20)
        p = subprocess.run([sys.executable, "-c", MEASURE, self.path("o.tar.gz"), support.HERE, support.REPO],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        files, grown = map(int, p.stdout.split())
        self.assertEqual(files, 400)
        self.assertLess(grown, 32 << 20)

    @unittest.skipUnless(WINDOWS, "the mark of the web")
    def test_the_mark_of_the_web(self):
        mark = b"[ZoneTransfer]\r\nZoneId=3\r\n"
        with zipfile.ZipFile(self.path("m.zip"), "w") as z:
            z.writestr("a.txt", b"a")
        with open(self.path("m.zip:Zone.Identifier"), "wb") as f:
            f.write(mark)
        os.mkdir(self.path("out"))
        self.do("copy", [self.inside("m.zip")], self.loc("out"))
        with open(self.path("out", "a.txt:Zone.Identifier"), "rb") as f:
            self.assertEqual(f.read(), mark)

    @unittest.skipUnless(WINDOWS, "the mark of the web")
    def test_a_mark_that_is_too_long_becomes_a_short_one(self):
        os.mkdir(self.path("out"))
        for name, data, zone in (("three", b"z" * 4097, 3), ("four", b"ZoneId=4" + b"z" * 4089, 4)):
            with open(self.path(name), "wb") as f:
                f.write(b"data")
            with open(self.path(name + ":Zone.Identifier"), "wb") as f:
                f.write(data)
            self.do("copy", [self.loc(name)], self.loc("out"))
            with open(self.path("out", name + ":Zone.Identifier"), "rb") as f:
                self.assertEqual(f.read(), b"[ZoneTransfer]\r\nZoneId=%d\r\n" % zone)

    @unittest.skipUnless(WINDOWS, "names of 16-bit units")
    def test_a_name_with_half_a_character_is_kept(self):
        os.mkdir(self.path("src"))
        os.mkdir(self.path("out"))
        two = ["x\udc80.txt", "x\udc81.txt"]
        for name in two:
            with open(self.path("src", name), "wb") as f:
                f.write(name.encode("utf-8", "surrogatepass"))
        self.do("copy", [self.loc("src")], self.loc("out"))
        self.assertEqual(self.found("out/src"), self.found("src"))
        self.do("move", [self.loc("src", name) for name in two], self.loc("out"))
        self.assertEqual(sorted(os.listdir(self.path("out"))), ["src"] + two)
        self.assertEqual(os.listdir(self.path("src")), [])

    def tar_of_links(self, name, members):
        """A tar of files (bytes) and symbolic links (text)."""
        with tarfile.open(self.path(name), "w") as t:
            for member, what in members:
                info = tarfile.TarInfo(member)
                if isinstance(what, bytes):
                    info.size = len(what)
                    t.addfile(info, io.BytesIO(what))
                else:
                    info.type, info.linkname = tarfile.SYMTYPE, what
                    t.addfile(info)

    def test_links_to_a_folder_that_are_followed(self):
        size = 2 << 20
        self.tar_of_links("g.tar", [("d/data", bytes(size))] + [("links/%d" % i, "../d") for i in range(200)])
        os.mkdir(self.path("out"))
        for member, times in (("", 201), ("links", 200)):
            at = self.inside("g.tar", member) if member else self.inside("g.tar")
            id = self.jobs.submit("copy", [at], self.loc("out"), follow_links=True)
            q = self.jobs.wait(id, support.LIMIT).question
            self.assertEqual((q.kind, q.code, q.dst_size), ("unpack", "ratio", times * size))
            self.assertLess(q.src_size, size + 200000)
            self.jobs.answer(id, q.id, "cancel")
            self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "cancelled")
            id = self.jobs.submit("copy", [at], self.loc("out"), follow_links=True, ratio="cancel")
            job = self.jobs.wait(id, support.LIMIT)
            self.assertEqual((job.state, job.error.code), ("failed", "ratio"))
            self.assertEqual(os.listdir(self.path("out")), [])

    def test_links_in_levels_end_before_the_first_byte(self):
        members = [("d3/data", bytes(1 << 20))]
        members += [("d%d/%d" % (level, i), "../d%d" % (level + 1)) for level in range(3) for i in range(10)]
        self.tar_of_links("pow.tar", members)
        os.mkdir(self.path("out"))
        id = self.jobs.submit("copy", [self.inside("pow.tar", "d0")], self.loc("out"), follow_links=True,
                              ratio="continue", max_unpacked=300 << 20)
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.error.code, job.bytes_done), ("failed", "limit", 0))
        self.assertEqual(os.listdir(self.path("out")), [])

    def test_a_read_only_zip_is_not_changeable(self):
        with zipfile.ZipFile(self.path("r.zip"), "w") as z:
            z.writestr("m", b"1")
        # (format, files, folders, bytes, packed, changeable, ...)
        self.assertIs(core.archive_info(self.engine, self.inside("r.zip"))[5], True)
        os.chmod(self.path("r.zip"), 0o444)
        try:
            self.assertIs(core.archive_info(self.engine, self.inside("r.zip"))[5], False)
        finally:
            os.chmod(self.path("r.zip"), 0o644)

    def test_the_limits(self):
        limits = dict(core.archive_limits())
        self.assertEqual((limits["owner"], limits["text"], limits["nested"], limits["dictionary"]),
                         (256, 128 << 20, 256 << 20, 64 << 20))

    def test_what_cannot_be_opened_or_changed(self):
        with open(self.path("no.zip"), "wb") as f:
            f.write(b"text")
        self.assertIsNone(core.archive_probe(self.engine, self.loc("no.zip")))
        with self.assertRaises(core.EngineError) as e:
            core.archive_info(self.engine, self.inside("no.zip"))
        self.assertEqual(e.exception.code, "not-an-archive")
        with tarfile.open(self.path("t.tar"), "w") as t:
            t.addfile(tarfile.TarInfo("m"))
        before = self.found(".")
        id = self.jobs.submit("delete", [self.inside("t.tar", "m")], trash=False, errors="skip")
        self.jobs.wait(id, support.LIMIT)
        self.assertEqual([line.code for line in self.jobs.log(id)], ["archive-fixed"])
        self.assertEqual(self.found("."), before)
        # an archive has no trash: the job asks
        with zipfile.ZipFile(self.path("z.zip"), "w") as z:
            z.writestr("m", b"1")
        id = self.jobs.submit("delete", [self.inside("z.zip", "m")])
        q = self.jobs.wait(id, support.LIMIT).question
        self.assertEqual((q.kind, q.code), ("trash", "no-trash"))
        self.jobs.answer(id, q.id, "delete")
        self.assertEqual(self.jobs.wait(id, support.LIMIT).state, "done")
        self.assertEqual(self.list(self.inside("z.zip")), [])

    def test_a_member_name_the_folder_does_not_take_asks_for_another(self):
        # too long for any system; on Windows also a character it keeps
        names = ["n" * 300] + (["a?b"] if os.name == "nt" else [])
        with zipfile.ZipFile(self.path("n.zip"), "w") as z:
            for name in names:
                z.writestr("d/" + name, b"bad name")
            z.writestr("d/ok", b"ok")
        os.mkdir(self.path("out"))
        id = self.jobs.submit("copy", [self.inside("n.zip", "d")], self.loc("out"))
        given = []
        while True:
            job = self.jobs.wait(id, support.LIMIT)
            q = job.question
            if q is None:
                break
            # the question that takes a name, and not the one about an error
            self.assertEqual((q.kind, q.code), ("name", "invalid-name"), q)
            self.assertIn("rename", self.jobs.choices(q.kind))
            given.append("given %d" % len(given))
            self.assertTrue(self.jobs.answer(id, q.id, "rename", name=given[-1]))
        self.assertEqual((job.state, job.errors, job.skipped), ("done", 0, 0), self.jobs.log(id))
        self.assertEqual(len(given), len(names))
        self.assertEqual(sorted(os.listdir(self.path("out", "d"))), sorted(given + ["ok"]))
        # left out by an answer for all: no error, one line each
        id = self.jobs.submit("copy", [self.inside("n.zip", "d")], self.loc("out"), exists="overwrite")
        q = self.jobs.wait(id, support.LIMIT).question
        self.assertEqual(q.kind, "name")
        self.assertTrue(self.jobs.answer(id, q.id, "skip", for_all=True))
        job = self.jobs.wait(id, support.LIMIT)
        self.assertEqual((job.state, job.errors, job.skipped), ("done", 0, len(names)), self.jobs.log(id))
        self.assertEqual([line.code for line in self.jobs.log(id)], ["invalid-name"] * len(names))

    def test_an_entry_of_an_archive_has_no_windows_attributes(self):
        with zipfile.ZipFile(self.path("a.zip"), "w") as z:
            z.writestr("m", b"1")
        self.assertIsNone(self.engine.stat(self.inside("a.zip", "m"))[11])
        self.assertIsNone(self.engine.stat(self.inside("a.zip"))[11])

    def test_every_code_of_archives_has_a_sentence(self):
        for code in ("not-an-archive", "encrypted", "packing-method", "archive-fixed", "unsafe-name", "name-clash",
                     "unsafe-link", "ratio", "network-link", "file-link", "no-mark"):
            self.assertTrue(text.has("error." + code), code)


if __name__ == "__main__":
    unittest.main()
