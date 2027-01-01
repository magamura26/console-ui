"""
``LocalDirSource`` (``console_ui/filesource.py``): a local directory as the
row source of a ``FileList``.

Checked on real temporary trees: the rows and flags, the order for every sort
key, hidden entries and the mask, a directory of 20,000 entries that shows up
in growing pages, a directory deleted during the scan, an entry that cannot
be stat'ed, a listing that fails, change detection, and the class behind a
``FileList`` in a real ``App``, including a name full of escape sequences; the
extra columns, the orders by them, and ``rows(lo, hi)``.
"""
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import filesource  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.filesource import SORT_KEYS, LocalDirSource  # noqa: E402
from console_ui.widgets_files import (BROKEN, DIR, EXEC, FLAGS, HIDDEN, LINK,  # noqa: E402
                                      MODE, MTIME, NAME, PARENT, PENDING, SIZE, SPECIAL,
                                      FileList)

from files_fakes import Links, check_source, draw, find_row, key, row_text  # noqa: E402

WINDOWS = sys.platform == "win32"
LIMIT = 30.0                            # seconds a scan may take before a test gives up


def wait(src, until=None):
    """Poll until no scan runs (or ``until()`` holds); how often rows came."""
    end = time.monotonic() + LIMIT
    n = 0
    while src.loading if until is None else not until():
        if time.monotonic() > end:
            raise AssertionError("the scan did not end")
        if src.poll():
            n += 1
        else:
            time.sleep(0.002)
    return n


def names(src):
    return [src.row(i)[NAME] for i in range(src.count())]


def by_name(src, name):
    return src.row(src.index_of(name))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="conui-src-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def file(self, name, size=0, mtime=None):
        with open(self.path(name), "wb") as f:
            f.write(b"x" * size)
        if mtime is not None:
            os.utime(self.path(name), (mtime, mtime))
        return self.path(name)

    def folder(self, name, mtime=None):
        os.mkdir(self.path(name))
        if mtime is not None:
            os.utime(self.path(name), (mtime, mtime))

    def link(self, target, name, isdir=False):
        try:
            os.symlink(target, self.path(name), target_is_directory=isdir)
        except OSError as exc:
            self.skipTest("no right to make a symbolic link: %s" % exc)

    def source(self, cls=LocalDirSource, **kw):
        src = cls(self.dir, **kw)
        self.addCleanup(src.close)
        wait(src)
        return src


class Rows(Base):
    def test_a_file_a_folder_and_the_parent(self):
        self.file("a.txt", 12, 1000000000)
        self.folder("sub")
        src = self.source()
        self.assertEqual(src.count(), 3)
        self.assertEqual(src.row(0), ("..", None, None, None, PARENT | DIR))
        name, size, mtime, mode, flags = by_name(src, "a.txt")
        self.assertEqual((name, size, mtime, flags), ("a.txt", 12, 1000000000.0, 0))
        self.assertTrue(stat.S_ISREG(mode))
        sub = by_name(src, "sub")
        self.assertIsNone(sub[SIZE])                # a directory has no size
        self.assertIsNotNone(sub[MTIME])
        self.assertTrue(stat.S_ISDIR(sub[MODE]))
        self.assertEqual(sub[FLAGS], DIR)
        self.assertEqual(src.totals(), (1, 1, 12))
        self.assertEqual(src.total_size, 12)
        self.assertIsNone(src.error)
        self.assertIsNone(src.row(3))

    def test_an_empty_directory(self):
        src = self.source()
        self.assertEqual(names(src), [".."])
        self.assertEqual(src.totals(), (0, 0, 0))

    def test_a_root_has_no_parent_row(self):
        src = LocalDirSource(os.path.abspath(os.sep))
        self.addCleanup(src.close)
        wait(src)
        self.assertNotIn("..", names(src))
        self.assertIsNone(src.index_of(".."))

    def test_the_path_is_made_absolute(self):
        src = LocalDirSource(os.path.join(self.dir, "x", os.pardir))
        self.addCleanup(src.close)
        self.assertEqual(src.path, self.dir)

    def test_an_executable(self):
        name = "run.bat" if WINDOWS else "run"
        os.chmod(self.file(name), 0o755)
        self.file("plain.txt")
        src = self.source()
        self.assertEqual(by_name(src, name)[FLAGS], EXEC)
        self.assertEqual(by_name(src, "plain.txt")[FLAGS], 0)

    def test_links_are_not_followed_for_size(self):
        self.file("big", 5000)
        self.folder("sub")
        self.link("big", "to_file")
        self.link("sub", "to_dir", True)
        self.link("nowhere", "to_nothing")
        src = self.source()
        r = by_name(src, "to_file")
        self.assertEqual(r[FLAGS], LINK)
        self.assertNotEqual(r[SIZE], 5000)
        self.assertEqual(r[SIZE], os.lstat(self.path("to_file")).st_size)
        r = by_name(src, "to_dir")
        self.assertEqual((r[SIZE], r[FLAGS]), (None, LINK | DIR))
        self.assertEqual(by_name(src, "to_nothing")[FLAGS], LINK | BROKEN)
        self.assertEqual(src.totals()[:2], (3, 2))
        self.assertLess(src.total_size, 5100)

    @unittest.skipIf(WINDOWS, "POSIX links")
    def test_a_link_to_itself_is_broken(self):
        self.link("loop", "loop")
        self.assertEqual(by_name(self.source(), "loop")[FLAGS], LINK | BROKEN)

    @unittest.skipUnless(WINDOWS, "a junction is a Windows thing")
    def test_a_junction_is_a_link_to_a_directory(self):
        import _winapi
        self.folder("sub")
        self.folder("gone")
        _winapi.CreateJunction(self.path("sub"), self.path("j"))
        _winapi.CreateJunction(self.path("gone"), self.path("dead"))
        os.rmdir(self.path("gone"))
        src = self.source()
        self.assertEqual(by_name(src, "j")[FLAGS], LINK | DIR)
        self.assertEqual(by_name(src, "dead")[FLAGS], LINK | BROKEN)

    @unittest.skipIf(WINDOWS, "no fifo")
    def test_a_fifo_is_special(self):
        os.mkfifo(self.path("pipe"), 0o644)
        self.assertEqual(by_name(self.source(), "pipe")[FLAGS], SPECIAL)

    @unittest.skipIf(WINDOWS, "POSIX file names")
    def test_a_name_that_is_not_utf8(self):
        try:
            with open(os.fsencode(self.dir) + b"/a\xffb", "wb"):
                pass
        except OSError as exc:
            self.skipTest("the file system refuses the name: %s" % exc)
        src = self.source()
        self.assertEqual(src.index_of("a\udcffb"), 1)
        app = App(cols=70, rows=20)
        app.intro = None
        app.add(FileList(0, 0, 70, 20, source=src))
        scr = draw(app)
        self.assertIsNotNone(find_row(scr, "a\ufffdb"))
        scr.render(app.palette, full=True).encode("utf-8")


class Order(Base):
    def tree(self):
        self.folder("Zeta.d", 5000)
        self.folder("alpha", 9000)
        self.file("b.txt", 30, 3000)
        self.file("A.txt", 30, 1000)
        self.file("c.LOG", 10, 2000)
        self.file("noext", 20, 3000)
        self.file("d.log", 5, 4000)

    #: key -> the directories and the files, ascending
    WANT = {
        "name": (["alpha", "Zeta.d"], ["A.txt", "b.txt", "c.LOG", "d.log", "noext"]),
        "ext": (["alpha", "Zeta.d"], ["noext", "c.LOG", "d.log", "A.txt", "b.txt"]),
        "mtime": (["Zeta.d", "alpha"], ["A.txt", "c.LOG", "b.txt", "noext", "d.log"]),
        "size": (["alpha", "Zeta.d"], ["d.log", "c.LOG", "noext", "A.txt", "b.txt"]),
    }

    def test_every_key_up_and_down(self):
        self.tree()
        src = self.source()
        for k, (dirs, files) in self.WANT.items():
            with self.subTest(key=k):
                src.sort(k, False, True)
                self.assertEqual(names(src), [".."] + dirs + files)
                src.sort(k, True, True)         # turned round inside the groups
                self.assertEqual(names(src), [".."] + dirs[::-1] + files[::-1])

    def test_directories_among_the_files(self):
        self.tree()
        src = self.source()
        src.sort("name", False, False)
        up = ["A.txt", "alpha", "b.txt", "c.LOG", "d.log", "noext", "Zeta.d"]
        self.assertEqual(names(src), [".."] + up)
        src.sort("name", True, False)
        self.assertEqual(names(src), [".."] + up[::-1])
        src.sort("size", False, False)          # no size comes first
        self.assertEqual(names(src)[1:4], ["alpha", "Zeta.d", "d.log"])
        src.sort("size", True, False)
        self.assertEqual(names(src)[-2:], ["Zeta.d", "alpha"])

    def test_counted_sizes_of_folders(self):
        self.tree()
        self.folder("mid", 100)
        src = self.source()
        src.set_sizes({"Zeta.d": 15, "alpha": 25, "nothing": 1, "d.log": 99})
        plain = names(src)
        self.assertEqual(plain[1:4], ["alpha", "mid", "Zeta.d"])    # another order: as ever
        src.sort("size", False, True)
        self.assertEqual(names(src), ["..", "mid", "Zeta.d", "alpha",
                                      "d.log", "c.LOG", "noext", "A.txt", "b.txt"])
        src.sort("size", True, True)
        self.assertEqual(names(src)[1:4], ["alpha", "Zeta.d", "mid"])
        src.sort("size", False, False)
        self.assertEqual(names(src), ["..", "mid", "d.log", "c.LOG", "Zeta.d", "noext",
                                      "alpha", "A.txt", "b.txt"])
        self.assertEqual(src.row(src.index_of("alpha"))[1], None)
        self.assertEqual(src.totals(), (5, 3, 95))
        ep, gen = src.epoch, src.gen
        src.set_sizes({"Zeta.d": 15, "alpha": 25, "nothing": 1, "d.log": 99})
        self.assertEqual((src.epoch, src.gen), (ep, gen))
        src.refresh()
        wait(src)
        self.assertEqual(names(src).index("alpha"), 6)              # over a scan
        src.set_sizes({})
        self.assertNotEqual(src.epoch, ep)
        self.assertEqual(names(src)[1:4], ["alpha", "mid", "Zeta.d"])

    def test_unsorted_is_the_order_of_the_directory(self):
        self.tree()
        src = self.source()
        with os.scandir(self.dir) as it:
            found = [e.name for e in it]
        src.sort("unsorted", False, False)
        self.assertEqual(names(src), [".."] + found)
        src.sort("unsorted", True, False)
        self.assertEqual(names(src), [".."] + found[::-1])
        src.sort("unsorted", False, True)
        dirs = [n for n in found if n in ("alpha", "Zeta.d")]
        self.assertEqual(names(src), [".."] + dirs + [n for n in found if n not in dirs])

    def test_a_leading_dot_is_no_extension(self):
        class Dots(LocalDirSource):         # Windows drops a dot at the end of a name
            _scandir = staticmethod(lambda path: Fake([".zzz", "a.b", "c", "x."]))
        src = self.source(Dots)
        src.sort("ext", False, True)
        self.assertEqual(names(src), ["..", ".zzz", "c", "x.", "a.b"])

    def test_names_that_differ_in_case_only(self):
        class Two(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake(["ab", "AB", "aB"]))
        src = self.source(Two)
        self.assertEqual(names(src), ["..", "AB", "aB", "ab"])      # by code point
        src.sort("size", True, True)
        self.assertEqual(names(src), ["..", "ab", "aB", "AB"])

    def test_a_new_order_moves_epoch_and_the_same_one_does_not(self):
        self.tree()
        src = self.source()
        ep, gen = src.epoch, src.gen
        src.sort("name", False, True)
        self.assertEqual((src.epoch, src.gen), (ep, gen))
        src.sort("size", False, True)
        self.assertNotEqual(src.epoch, ep)
        self.assertGreater(src.gen, gen)
        self.assertRaises(ValueError, src.sort, "colour")

    def test_index_of_agrees_with_row_in_every_order(self):
        self.tree()
        src = self.source()
        for k in SORT_KEYS:
            for desc in (False, True):
                src.sort(k, desc, not desc)
                for i, n in enumerate(names(src)):
                    self.assertEqual(src.index_of(n), i)
        self.assertIsNone(src.index_of("nothing"))


class Columns(Base):
    def test_rows_is_row_in_a_batch(self):
        for i in range(20):
            self.file("f%02d" % i, i)
        src = self.source()
        for lo, hi in ((0, 21), (0, 0), (3, 7), (18, 21), (18, 99), (-5, 2), (30, 40)):
            self.assertEqual(src.rows(lo, hi),
                             [src.row(i) for i in range(max(0, lo), min(hi, 21))], (lo, hi))

    def test_the_columns(self):
        src = self.source()
        self.assertEqual([c[0] for c in src.columns()],
                         ["owner", "group", "perms", "links", "ctime", "atime"])
        for _key, title, width, kind, sort in src.columns():
            self.assertTrue(title and kind in ("text", "number", "time"))
            self.assertTrue(width or kind == "time")
            self.assertTrue(sort is None or sort in src.sort_keys())
        self.file("a")
        src.refresh()
        wait(src)
        self.assertEqual((src.cell(0, "colour"), src.cell(1, "colour")), ("", ""))

    def cells(self, src, name):
        i = src.index_of(name)
        return {c[0]: src.cell(i, c[0]) for c in src.columns()}

    def test_the_cells_of_a_file(self):
        self.file("a.txt", 3)
        os.utime(self.path("a.txt"), (1100000000, 1000000000))
        src = self.source()
        got = self.cells(src, "a.txt")
        st = os.stat(self.path("a.txt"))
        self.assertEqual(got["atime"], 1100000000.0)
        born = getattr(st, "st_birthtime", st.st_ctime)
        self.assertAlmostEqual(got["ctime"], born, 3)
        if WINDOWS:
            self.assertEqual((got["owner"], got["group"], got["links"]), ("", "", None))
            self.assertIn("A", got["perms"])
        else:
            self.assertEqual(got["links"], 1)
            self.assertEqual(got["perms"], stat.filemode(st.st_mode))
        self.assertEqual(set(self.cells(src, "..").values()), {""})
        self.assertIsNone(src.cell(99, "perms"))

    @unittest.skipUnless(WINDOWS, "Windows attributes")
    def test_attribute_letters(self):
        import ctypes
        self.file("x")
        ctypes.windll.kernel32.SetFileAttributesW(
            self.path("x"), stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_READONLY)
        self.addCleanup(ctypes.windll.kernel32.SetFileAttributesW, self.path("x"), 128)
        self.assertEqual(self.cells(self.source(), "x")["perms"], "RH")

    @unittest.skipIf(WINDOWS, "POSIX owners")
    def test_the_names_of_the_owners_come_later(self):
        import grp
        import pwd
        self.file("x")
        os.link(self.path("x"), self.path("y"))
        st = os.stat(self.path("x"))
        for names in (filesource._USERS, filesource._GROUPS):
            names.known.clear()
            names.asked.clear()
        src = self.source()
        i, gen = src.index_of("x"), src.gen
        src.cell(i, "owner"), src.cell(i, "group")
        wait(src, lambda: src.gen > gen and not src._unnamed)
        self.assertEqual(src.cell(i, "owner"), pwd.getpwuid(st.st_uid).pw_name)
        self.assertEqual(src.cell(i, "group"), grp.getgrgid(st.st_gid).gr_name)
        self.assertEqual(src.cell(i, "links"), 2)
        self.assertFalse(src.poll())

    @unittest.skipIf(WINDOWS, "POSIX owners")
    def test_an_owner_without_a_name_is_a_number(self):
        names = filesource._Names(filesource._user)
        self.assertIsNone(names.get(987654321))
        end = time.monotonic() + LIMIT
        while names.get(987654321) is None and time.monotonic() < end:
            time.sleep(0.002)
        self.assertEqual(names.get(987654321), "987654321")

    def test_the_orders_by_time(self):
        for n, t in (("a", 3000), ("b", 1000), ("c", 2000)):
            self.file(n)
            os.utime(self.path(n), (t + 10 ** 9, 5000))
        src = self.source()
        src.sort("atime", False, True)
        self.assertEqual(names(src), ["..", "b", "c", "a"])
        src.sort("atime", True, True)
        self.assertEqual(names(src), ["..", "a", "c", "b"])
        src.sort("ctime", False, True)
        got = [src.cell(i, "ctime") for i in range(1, 4)]
        self.assertEqual(got, sorted(got))
        self.assertEqual(src.sort_keys(), SORT_KEYS)

    def test_an_entry_without_a_stat_has_no_cells(self):
        class NoStat(FakeEntry):
            def stat(self, follow_symlinks=True):
                raise PermissionError(13, "no")

            def is_symlink(self):
                return False

            def is_dir(self, follow_symlinks=True):
                return False

        class Items(Fake):
            def __iter__(self):
                return iter([FakeEntry("good"), NoStat("bad")])

        class Bad(LocalDirSource):
            _scandir = staticmethod(lambda path: Items(()))
        src = self.source(Bad)
        self.assertEqual(set(self.cells(src, "bad").values()), {None})
        src.sort("ctime", False, True)
        self.assertEqual(sorted(names(src)), ["..", "bad", "good"])

    def test_they_show_in_a_list(self):
        self.file("a.txt", 3)
        app = App(cols=120, rows=12)
        app.intro = None
        lst = FileList(0, 0, 120, 12, source=self.source())
        app.add(lst)
        lst.extra_columns = ("perms", "ctime", "atime")
        scr = draw(app)
        for title in ("Access", "Created" if filesource._BIRTH else "Changed", "Accessed"):
            self.assertIn(title, row_text(scr, 1))
        year = time.strftime("%Y-")
        self.assertGreaterEqual(row_text(scr, find_row(scr, "a.txt")).count(year), 3)


class Filters(Base):
    def tree(self):
        for n in ("a.txt", "b.TXT", "c.log", "d.log~"):
            self.file(n, 3)
        self.folder("folder")
        if WINDOWS:
            import ctypes
            self.secret = "secret"
            self.file("secret", 3)
            ctypes.windll.kernel32.SetFileAttributesW(self.path("secret"),
                                                      stat.FILE_ATTRIBUTE_HIDDEN)
        else:
            self.secret = ".secret"
            self.file(".secret", 3)

    def test_hidden_entries(self):
        self.tree()
        src = self.source()
        self.assertEqual(by_name(src, self.secret)[FLAGS], HIDDEN)
        src = self.source(hidden=False)
        self.assertNotIn(self.secret, names(src))
        self.assertEqual(src.count(), 6)
        self.assertEqual(src.totals(), (4, 1, 12))

    def test_the_mask_leaves_directories_in(self):
        self.tree()
        src = self.source(mask="*.txt,*.log*|*~")
        self.assertEqual(names(src), ["..", "folder", "a.txt", "b.TXT", "c.log"])

    def test_filters_changed_later_show_after_refresh(self):
        self.tree()
        src = self.source()
        src.hidden, src.mask = False, "*.log"
        self.assertEqual(src.count(), 7)
        src.refresh()
        wait(src)
        self.assertEqual(names(src), ["..", "folder", "c.log"])

    def test_a_bad_mask_is_told_to_the_caller(self):
        self.assertRaises(re.error, LocalDirSource, self.dir, mask="[z-a]")

    def test_mask_may_be_a_callable(self):
        self.tree()
        src = self.source(mask=lambda n: n == "a.txt")
        self.assertEqual(names(src), ["..", "folder", "a.txt"])
        src.mask = lambda n: n.endswith(".log")
        src.refresh()
        wait(src)
        self.assertEqual(names(src), ["..", "folder", "c.log"])

    def test_a_callable_mask_that_raises_is_an_error_of_the_scan(self):
        self.tree()
        src = self.source(mask=lambda n: n.no_such_thing)
        self.assertIsInstance(src.error, AttributeError)
        self.assertEqual(names(src), [".."])

    def dots(self):
        self.file(".env")
        self.folder(".git")
        self.file("a.txt")

    def test_dot_hidden_hides_dot_names_on_every_system(self):
        self.dots()
        src = self.source(hidden=False, dot_hidden=True)
        self.assertEqual(names(src), ["..", "a.txt"])
        src = self.source(dot_hidden=True)              # shown, and marked as hidden
        self.assertEqual(names(src), ["..", ".git", ".env", "a.txt"])
        self.assertEqual(by_name(src, ".env")[FLAGS], HIDDEN)
        self.assertEqual(by_name(src, ".git")[FLAGS], HIDDEN | DIR)
        self.assertEqual(by_name(src, "..")[FLAGS], PARENT | DIR)

    def test_dot_hidden_keeps_the_hidden_attribute(self):
        self.tree()
        src = self.source(hidden=False, dot_hidden=True)
        self.assertNotIn(self.secret, names(src))

    def test_dot_hidden_is_off_by_default(self):
        self.dots()
        src = self.source(hidden=False)
        self.assertFalse(src.dot_hidden)
        self.assertEqual(".env" in names(src), WINDOWS)
        src.dot_hidden = True
        src.refresh()
        wait(src)
        self.assertEqual(names(src), ["..", "a.txt"])

    def test_names_matching(self):
        self.tree()
        src = self.source(hidden=False)
        self.assertEqual(src.names_matching("*.txt"), ["a.txt", "b.TXT"])
        self.assertEqual(sorted(src.names_matching("*")),
                         ["a.txt", "b.TXT", "c.log", "d.log~", "folder"])

    def test_find_prefix(self):
        for n in ("ab1", "AB2", "ab3", "x"):
            self.file(n)
        src = self.source()             # .. ab1 AB2 ab3 x
        find = src.find_prefix
        self.assertEqual(find("ab", 0, True), 1)
        self.assertEqual(find("AB", 2, True), 2)
        self.assertEqual(find("ab", 4, True), 1)            # round the end
        self.assertEqual(find("ab", 4, False), 3)
        self.assertEqual(find("ab", 3, False), 3)
        self.assertEqual(find("ab", 0, False), 3)           # round the start
        self.assertIsNone(find("q", 0, True))
        self.assertIsNone(find("q", 0, False))


class Fake(object):
    """A ``scandir`` iterator over made-up names; ``at(k)`` runs before entry
    k and may block or raise."""

    def __init__(self, items, at=None):
        self.items, self.at = items, at

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for k, n in enumerate(self.items):
            if self.at is not None:
                self.at(k)
            yield FakeEntry(n)


class FakeEntry(object):
    path = ""

    def __init__(self, name):
        self.name = name

    def stat(self, follow_symlinks=True):
        return types.SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=1,
                                     st_mtime_ns=10 ** 18, st_file_attributes=0)


class WhereLinksLead(Base):
    def rows(self, links, **found):
        """``{name: flags}`` of a listing with ``links``, and the ``Links``."""
        os.mkdir(self.path("plain"))
        found = Links({self.path("to-dir"): "dir", self.path("to-file"): "file"}).start(self)
        src = LocalDirSource(self.dir, links=links)
        wait(src)
        self.assertIsNone(src.error)
        return {row[NAME]: row[FLAGS] for row in src.rows(1, src.count())}, found

    def test_every_link_is_asked_by_default(self):
        rows, found = self.rows(True)
        self.assertEqual(rows, {"plain": DIR, "to-dir": LINK | DIR, "to-file": LINK})
        self.assertEqual(sorted(found.asked), [self.path("to-dir"), self.path("to-file")])

    def test_no_link_is_asked(self):
        rows, found = self.rows(False)
        self.assertEqual(rows, {"plain": DIR, "to-dir": LINK, "to-file": LINK})
        self.assertEqual(found.asked, [])

    def test_a_function_decides(self):
        said = []
        rows, found = self.rows(lambda path: said.append(path) or path.endswith("dir"))
        self.assertEqual(rows["to-dir"], LINK | DIR)
        self.assertEqual(sorted(said), [self.path("to-dir"), self.path("to-file")])
        self.assertEqual(found.asked, [self.path("to-dir")])

    def test_the_gate_is_asked_before_every_read(self):
        found = Links({self.path("far"): "dir"}).start(self)
        answers = [True, False, True]
        src = LocalDirSource(self.path("far"), gate=lambda: answers.pop(0))
        src.check_every = None
        wait(src)
        self.assertIsNone(src.error)
        del found.asked[:]
        src.refresh()
        wait(src)
        self.assertIsInstance(src.error, filesource.NotFollowed)
        self.assertEqual(found.asked, [])
        src.refresh()
        wait(src)
        self.assertEqual((src.error, answers), (None, []))

    def test_the_look_asks_the_gate_too(self):
        found = Links({self.path("far"): "dir"}).start(self)
        look = filesource._Look(self.path("far"), 0, lambda: False)
        look.run()
        self.assertEqual((look.stamp, look.done, found.asked), (None, True, []))

    def test_an_exception_is_a_no(self):
        def links(path):
            raise RuntimeError("no answer")
        rows, found = self.rows(links)
        self.assertEqual((rows["to-dir"], found.asked), (LINK, []))


class Loading(Base):
    def gated(self, items, stop, **kw):
        """A source whose scan waits before entry ``stop`` until released."""
        gate = threading.Event()
        self.addCleanup(gate.set)

        def at(k):
            if k == stop:
                gate.wait(LIMIT)

        class Gated(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake(items, at))
        src = Gated(self.dir, **kw)
        self.addCleanup(src.close)
        return src, gate

    def test_pending_until_the_rows_are_in(self):
        src, gate = self.gated(["a", "b"], 0)
        self.assertTrue(src.loading)
        self.assertEqual(names(src), [".."])
        self.assertEqual(src.index_of(".."), 0)
        self.assertIs(src.index_of("a"), PENDING)
        self.assertIs(src.find_prefix("a", 0, True), PENDING)
        self.assertIs(src.names_matching("*"), PENDING)
        self.assertEqual((src.totals(), src.total_size), ((0, 0, 0), 0))
        self.assertFalse(src.poll())
        ep, gen = src.epoch, src.gen
        gate.set()
        wait(src)
        self.assertNotEqual(src.epoch, ep)
        self.assertGreater(src.gen, gen)
        self.assertEqual(src.index_of("a"), 1)
        self.assertIsNone(src.index_of("zz"))

    def test_the_first_page_shows_before_the_scan_ends(self):
        items = ["n%04d" % ((i * 7919) % 1000) for i in range(1000)]
        src, gate = self.gated(items, 600)
        wait(src, lambda: src.count() > 512)
        self.assertTrue(src.loading)
        got = names(src)[1:]
        self.assertEqual(got, sorted(items[:len(got)]))
        self.assertEqual(src.totals(), (len(got), 0, len(got)))     # what is there so far
        self.assertIs(src.names_matching("*"), PENDING)
        self.assertIs(src.index_of(items[-1]), PENDING)
        src.sort("name", True, True)            # while it loads
        self.assertEqual(names(src)[1:], got[::-1])
        gate.set()
        wait(src)
        self.assertEqual(names(src)[1:], sorted(items, reverse=True))

    def test_a_slow_directory_shows_what_it_has(self):
        slow = threading.Event()

        class Slow(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake("abc", lambda k: slow.wait(0.3)))
        src = Slow(self.dir)
        self.addCleanup(src.close)
        wait(src, lambda: src.count() > 1)
        self.assertTrue(src.loading)
        wait(src)
        self.assertEqual(names(src), ["..", "a", "b", "c"])

    def test_the_rows_change_in_poll_only(self):
        src, gate = self.gated(["a"], 0)
        job = src._job
        gate.set()
        end = time.monotonic() + LIMIT
        while job.results.empty() and time.monotonic() < end:
            time.sleep(0.002)
        self.assertEqual((src.count(), src.epoch), (1, 0))
        self.assertTrue(src.poll())
        self.assertEqual((src.count(), src.epoch), (2, 1))

    def test_a_refresh_keeps_the_old_rows_until_it_is_done(self):
        self.file("old")
        src = self.source()
        self.file("new")
        src.refresh()
        self.assertTrue(src.loading)
        self.assertEqual(names(src), ["..", "old"])
        self.assertEqual(src.index_of("old"), 1)
        self.assertIs(src.index_of("new"), PENDING)
        self.assertEqual(wait(src), 1)
        self.assertEqual(names(src), ["..", "new", "old"])

    def test_a_refresh_during_a_scan_scans_once_more(self):
        src, gate = self.gated(["a"], 0)
        first = src._job
        src.refresh()
        src.refresh()
        self.assertIs(src._job, first)
        gate.set()
        wait(src, lambda: src._job is not first)
        self.assertTrue(src.loading)
        second = src._job
        wait(src, lambda: src._job is not second)
        self.assertFalse(src.loading)

    def test_close_ends_the_scan(self):
        read = []
        gate = threading.Event()
        self.addCleanup(gate.set)

        def at(k):
            read.append(k)
            if k == 3:
                gate.wait(LIMIT)

        class Gated(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake(["n%d" % i for i in range(1000)], at))
        before = set(threading.enumerate())
        src = Gated(self.dir)
        scan, = set(threading.enumerate()) - before
        end = time.monotonic() + LIMIT
        while len(read) < 4 and time.monotonic() < end:
            time.sleep(0.002)
        src.close()
        self.assertTrue(scan.is_alive())            # close waited for nothing
        gate.set()
        scan.join(LIMIT)
        self.assertFalse(scan.is_alive())
        self.assertLessEqual(len(read), 5)          # it read no further
        self.assertFalse(src.loading)
        src.refresh()
        self.assertFalse(src.poll())
        self.assertEqual(names(src), [".."])

    def test_another_dot_hidden_drops_the_scan_that_runs(self):
        src, gate = self.gated([".a", "b"], 0, hidden=False)
        first = src._job
        src.dot_hidden = True
        src.refresh()
        self.assertIsNot(src._job, first)
        gate.set()
        wait(src)
        self.assertEqual(names(src), ["..", "b"])

    def test_wait_returns_true_with_the_complete_listing(self):
        self.file("a")
        src = LocalDirSource(self.dir)
        self.addCleanup(src.close)
        self.assertTrue(src.wait(5))
        self.assertFalse(src.loading)
        self.assertEqual(names(src), ["..", "a"])
        self.assertEqual(src.names_matching("*"), ["a"])
        self.assertEqual((src.epoch, src.gen), (1, 1))

    def test_wait_gives_up_on_a_blocked_scan(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def blocked(path):
            gate.wait(LIMIT)
            return Fake(["a"])

        class Blocked(LocalDirSource):
            _scandir = staticmethod(blocked)
        src = Blocked(self.dir)
        self.addCleanup(src.close)
        t0 = time.monotonic()
        self.assertFalse(src.wait(0.05))
        self.assertLess(time.monotonic() - t0, 2)
        self.assertFalse(src.wait(0))
        self.assertFalse(src.wait(-1))
        self.assertTrue(src.loading)
        self.assertEqual((names(src), src.epoch, src.gen), ([".."], 0, 0))
        gate.set()
        self.assertTrue(src.wait(LIMIT))
        self.assertEqual(names(src), ["..", "a"])

    def test_wait_takes_the_pages_there_are(self):
        src, gate = self.gated(["n%04d" % i for i in range(1000)], 600)
        end = time.monotonic() + LIMIT
        while src.count() < 512 and time.monotonic() < end:
            self.assertFalse(src.wait(0.02))
        self.assertGreater(src.count(), 512)
        self.assertGreater(src.gen, 0)
        gate.set()
        self.assertTrue(src.wait(LIMIT))
        self.assertEqual(src.count(), 1001)

    def test_wait_waits_for_the_scan_asked_for_meanwhile(self):
        src, gate = self.gated(["a"], 0)
        src.refresh()
        gate.set()
        self.assertTrue(src.wait(LIMIT))
        self.assertIsNone(src._job)
        self.assertEqual(src._scans, 2)

    def test_wait_on_a_complete_or_closed_source_returns_at_once(self):
        self.file("a")
        src = self.source()
        at = src.epoch, src.gen
        t0 = time.monotonic()
        self.assertTrue(src.wait(60))
        self.assertEqual((src.epoch, src.gen), at)
        src, gate = self.gated(["a"], 0)
        src.close()
        self.assertTrue(src.wait(60))
        self.assertLess(time.monotonic() - t0, LIMIT)
        self.assertEqual((names(src), src.epoch, src.gen), ([".."], 0, 0))

    def test_wait_on_a_scan_that_fails(self):
        src = LocalDirSource(self.path("nothing"))
        self.addCleanup(src.close)
        self.assertTrue(src.wait(LIMIT))
        self.assertIsInstance(src.error, FileNotFoundError)
        self.assertEqual(names(src), [".."])

    def test_wait_on_a_rescan_that_fails_keeps_the_rows(self):
        self.file("a")
        src = self.source()
        epoch, gen = src.epoch, src.gen

        def fail(path):
            raise PermissionError(13, "no")
        src._scandir = fail
        src.refresh()
        self.assertTrue(src.wait(LIMIT))
        self.assertIsInstance(src.error, PermissionError)
        self.assertEqual((names(src), src.epoch), (["..", "a"], epoch))
        self.assertGreater(src.gen, gen)

    def test_another_order_while_the_listing_waits_to_be_taken(self):
        src, gate = self.gated(["a", "b", "c"], 0)
        job = src._job
        gate.set()
        end = time.monotonic() + LIMIT
        while job.results.empty() and time.monotonic() < end:
            time.sleep(0.002)
        src.sort("name", True, True)
        self.assertTrue(src.poll())
        self.assertFalse(src.loading)
        self.assertEqual(names(src), ["..", "c", "b", "a"])
        self.assertEqual(src.index_of("c"), 1)
        ep = src.epoch
        src.sort("name", True, True)
        self.assertEqual(src.epoch, ep)


class Trouble(Base):
    def test_a_directory_deleted_during_the_scan(self):
        for i in range(40):
            self.file("f%02d" % i, 1)
        real = os.scandir

        class Half(object):
            def __init__(self, path):
                self.it = real(path)
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.it.close()

            def __iter__(self):
                for k, e in enumerate(self.it):
                    if k == 20:
                        shutil.rmtree(self.path, True)
                    yield e

        class Dying(LocalDirSource):
            _scandir = staticmethod(Half)
        src = Dying(self.dir)
        self.addCleanup(src.close)
        wait(src)                               # it ends, with the rows it read
        self.assertGreaterEqual(src.count(), 21)
        self.assertIsNone(src.error)
        had, epoch, gen = names(src), src.epoch, src.gen
        src._scandir = os.scandir
        src.check_every = 0
        src._next_check = 0
        wait(src, lambda: src.error is not None)
        self.assertIsInstance(src.error, OSError)
        self.assertEqual((names(src), src.epoch), (had, epoch))     # they stay
        self.assertGreater(src.gen, gen)

    def test_a_missing_directory(self):
        src = LocalDirSource(self.path("nothing"))
        self.addCleanup(src.close)
        self.assertIsNone(src.error)
        wait(src)
        self.assertIsInstance(src.error, FileNotFoundError)
        self.assertEqual(names(src), [".."])
        src.check_every = 0
        src._next_check = 0
        for _ in range(50):                     # it is not read again and again
            self.assertFalse(src.poll())
            self.assertFalse(src.loading)
            time.sleep(0.002)
        self.folder("nothing")                  # until it is there
        wait(src, lambda: src.error is None)
        self.assertEqual(src.totals(), (0, 0, 0))

    def test_an_error_half_way_through_the_first_scan(self):
        def at(k):
            if k == 2:
                raise PermissionError(13, "no")

        class Bad(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake("abcd", at))
        src = self.source(Bad)
        self.assertIsInstance(src.error, PermissionError)
        self.assertEqual(names(src), [".."])
        self.assertIsNone(src.index_of("a"))        # this listing is complete
        self.assertEqual(src.names_matching("*"), [])

    def test_a_rescan_that_fails_keeps_rows_and_selection(self):
        for n in "abc":
            self.file(n, 1)
        src = self.source()
        app = App(cols=60, rows=16)
        app.intro = None
        lst = app.add(FileList(0, 0, 60, 14, source=src))
        draw(app)
        lst.select_mask("[ab]")
        had, epoch = names(src), src.epoch
        real = src._scandir

        def fail(path):
            raise PermissionError(13, "no entry")
        src._scandir = fail
        os.remove(self.path("a"))
        lst.refresh()
        wait(src)
        self.assertIsInstance(src.error, PermissionError)
        self.assertEqual((names(src), src.epoch, src.totals()), (had, epoch, (3, 0, 3)))
        self.assertIn("no entry", row_text(draw(app), 13))
        self.assertEqual(sorted(lst.selected_names()), ["a", "b"])
        src._scandir = real
        src.refresh()
        wait(src)
        self.assertIsNone(src.error)
        draw(app)
        self.assertEqual(lst.selected_names(), ["b"])

    def test_an_entry_without_a_stat(self):
        class NoStat(FakeEntry):
            def stat(self, follow_symlinks=True):
                raise PermissionError(13, "no")

            def is_symlink(self):
                return False

            def is_dir(self, follow_symlinks=True):
                if self.name == "odd":
                    raise PermissionError(13, "no")
                return self.name == "dir"

        class Mixed(Fake):
            def __iter__(self):
                for n in self.items:
                    yield (FakeEntry if n == "good" else NoStat)(n)

        class Bad(LocalDirSource):
            _scandir = staticmethod(lambda path: Mixed(["good", "bad", "odd", "dir"]))
        src = self.source(Bad)
        self.assertIsNone(src.error)
        self.assertEqual(names(src), ["..", "dir", "bad", "good", "odd"])
        self.assertEqual(by_name(src, "bad"), ("bad", None, None, None, 0))
        self.assertEqual(by_name(src, "odd"), ("odd", None, None, None, 0))
        self.assertEqual(by_name(src, "dir"), ("dir", None, None, None, DIR))
        self.assertEqual(src.totals(), (3, 1, 1))           # unknown sizes count as 0
        self.assertEqual(src.total_size, 1)
        for k in ("size", "mtime"):
            src.sort(k, False, True)
            self.assertEqual(names(src), ["..", "dir", "bad", "odd", "good"])

    @unittest.skipIf(WINDOWS or getattr(os, "geteuid", lambda: 0)() == 0,
                     "needs POSIX permissions and a user they bind")
    def test_a_directory_that_may_be_listed_but_not_entered(self):
        self.folder("d")
        self.file(os.path.join("d", "f"), 5)
        os.chmod(self.path("d"), 0o444)
        self.addCleanup(os.chmod, self.path("d"), 0o755)
        src = LocalDirSource(self.path("d"))
        self.addCleanup(src.close)
        wait(src)
        self.assertIsNone(src.error)
        self.assertEqual(by_name(src, "f"), ("f", None, None, None, 0))
        os.chmod(self.path("d"), 0)
        src.refresh()
        wait(src)
        self.assertIsInstance(src.error, PermissionError)


class Changes(Base):
    def test_a_new_file_is_seen(self):
        self.file("a")
        src = self.source()
        src.check_every = 0
        src._next_check = 0
        self.assertFalse(src.poll())
        self.assertFalse(src.loading)           # nothing changed: no scan
        gen = src.gen
        self.file("b")
        os.utime(self.dir, (1, 1))              # whatever the clock's grain
        wait(src, lambda: src.gen != gen)
        self.assertEqual(names(src), ["..", "a", "b"])
        os.remove(self.path("a"))
        os.utime(self.dir, (2, 2))
        wait(src, lambda: src.index_of("a") is None)
        self.assertEqual(names(src), ["..", "b"])

    def test_it_looks_once_per_check_every(self):
        src = self.source()
        now = [src._next_check - 0.01]
        src._clock = lambda: now[0]
        os.utime(self.dir, (1, 1))
        src.poll()
        self.assertFalse(src.loading)
        self.assertIsNone(src._look)
        now[0] += 0.02
        wait(src, lambda: src.loading)

    def test_it_can_be_turned_off(self):
        src = self.source()
        src.check_every = None
        src._next_check = 0
        os.utime(self.dir, (1, 1))
        src.poll()
        self.assertFalse(src.loading)


    def test_a_directory_that_does_not_answer(self):
        self.file("a")
        src = self.source()
        gate, looks = threading.Event(), []
        self.addCleanup(gate.set)

        def slow(path):
            looks.append(threading.current_thread())
            if looks[-1].name == "dir-source-look":
                gate.wait(LIMIT)
                return 4
            return 5
        self.addCleanup(setattr, filesource, "_stamp", filesource._stamp)
        filesource._stamp = slow
        src.check_every = 0
        src._next_check = 0
        t0 = time.monotonic()
        for _ in range(30):
            self.assertFalse(src.poll())
            time.sleep(0.002)
        self.assertLess(time.monotonic() - t0, LIMIT / 2)
        self.assertEqual([t.name for t in looks], ["dir-source-look"])      # one at a time
        self.file("b")
        src.refresh()                           # the user need not wait for it
        wait(src)
        self.assertEqual(names(src), ["..", "a", "b"])
        scans = src._scans
        gate.set()                              # it looked before that scan: no news
        looks[0].join(LIMIT)
        src.poll()
        self.assertEqual(src._scans, scans)
        gate.clear()
        wait(src, lambda: src._look is not None)
        src.close()                             # waits for nothing
        self.assertFalse(src.poll())

    def quick_clock(self, stamp_age=0.0):
        """A source with "a" in it whose directory changed ``stamp_age``
        seconds ago, and its clock (a list of one)."""
        self.file("a")
        t = time.time_ns() - int(stamp_age * 1e9)
        os.utime(self.dir, ns=(t, t))
        now = [100.0]

        class Clocked(LocalDirSource):
            _clock = staticmethod(lambda: now[0])
        src = self.source(Clocked)
        src.check_every = 1000.0                # the modification time tells nothing here
        src._next_check = 10 ** 9
        return src, now

    def same_tick(self, name):
        """A new file that leaves the directory's time as it was."""
        t = os.stat(self.dir).st_mtime_ns
        self.file(name)
        os.utime(self.dir, ns=(t, t))

    def test_a_change_in_the_same_tick_of_the_clock(self):
        src, now = self.quick_clock()
        self.same_tick("b")
        self.assertFalse(src.poll())
        now[0] += 1.0
        self.assertFalse(src.poll())
        self.assertIsNone(src._job)
        now[0] += 1.5
        wait(src, lambda: src.count() == 3)
        self.assertEqual(names(src), ["..", "a", "b"])
        self.assertFalse(src.loading)

    def test_that_second_reading_shows_nothing_when_nothing_changed(self):
        src, now = self.quick_clock()
        epoch, gen, scans = src.epoch, src.gen, src._scans
        now[0] += 2.5
        self.assertFalse(src.poll())
        self.assertIsNotNone(src._job)
        self.assertFalse(src.loading)
        self.assertIsNone(src.index_of("b"))
        end = time.monotonic() + LIMIT
        while src._job is not None and time.monotonic() < end:
            self.assertFalse(src.poll())
            time.sleep(0.002)
        self.assertEqual((src.epoch, src.gen, src._scans), (epoch, gen, scans + 1))
        now[0] += 50                            # and it is the only one
        self.assertFalse(src.poll())
        self.assertIsNone(src._job)

    def test_an_old_time_needs_no_second_reading(self):
        src, now = self.quick_clock(60)
        now[0] += 50
        src.poll()
        self.assertIsNone(src._job)

    def test_a_refresh_during_the_second_reading(self):
        src, now = self.quick_clock()
        now[0] += 2.5
        src.poll()
        gen = src.gen
        src.refresh()
        self.assertTrue(src.loading)
        self.assertIs(src.index_of("b"), PENDING)
        wait(src)
        self.assertGreater(src.gen, gen)        # who was told PENDING asks again


class Contract(Base):
    """``LocalDirSource`` against the text in ``widgets_files``."""

    def check(self, src):
        self.addCleanup(src.close)
        src.check_every = None
        check_source(self, src, LIMIT)

    def test_a_tree(self):
        self.tree()
        self.check(LocalDirSource(self.dir))

    def test_a_callable_mask(self):
        self.tree()
        src = LocalDirSource(self.dir, mask=lambda n: "t" in n)
        self.check(src)
        self.assertEqual(sorted(names(src)), sorted(
            ["..", "Zeta.d", "alpha", "b.txt", "A.txt", "noext", "Stra\u00dfe", "stz"]))

    def test_dot_names_hidden(self):
        self.tree()
        src = LocalDirSource(self.dir, dot_hidden=True)
        self.check(src)
        self.assertEqual(by_name(src, ".rc")[FLAGS], HIDDEN)
        src = LocalDirSource(self.dir, hidden=False, dot_hidden=True)
        self.check(src)
        self.assertNotIn(".rc", names(src))

    def tree(self):
        for i, n in enumerate(("b.txt", "A.txt", "c.LOG", "noext", "d.log", ".rc", "x.y.z",
                               "Stra\u00dfe", "\u0130x", "stz")):
            self.file(n, (i * 7) % 4, 1000 + i % 3)
        self.folder("Zeta.d", 5000)
        self.folder("alpha", 1000)

    def test_an_empty_directory_and_a_missing_one(self):
        self.check(LocalDirSource(self.dir))
        self.check(LocalDirSource(self.path("nothing")))

    def test_names_no_disk_here_may_hold(self):
        class Odd(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake(
                ["ab", "AB", "aB", "x\ny.txt", "x.", ".x", "a b", "z\udcff", "a.B", "A.b"]))
        self.check(Odd(self.dir))

    def test_through_pages(self):
        class Paged(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake(
                ["n%04d.%s" % ((i * 7919) % 1500, "abc"[i % 3]) for i in range(1500)]))
        self.check(Paged(self.dir))

    def test_values_that_are_not_known(self):
        class Some(FakeEntry):
            def stat(self, follow_symlinks=True):
                if self.name < "e":
                    raise PermissionError(13, "no")
                return FakeEntry.stat(self)

            def is_symlink(self):
                return False

            def is_dir(self, follow_symlinks=True):
                return self.name == "b"

        class Mixed(Fake):
            def __iter__(self):
                return iter([Some(n) for n in self.items])

        class Bad(LocalDirSource):
            _scandir = staticmethod(lambda path: Mixed("hgfedcba"))
        self.check(Bad(self.dir))


class Many(Base):
    N = 20000

    def test_twenty_thousand_entries(self):
        paths = [self.path("item%05d.txt" % i) for i in range(self.N)]

        def make(path):
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY))
        # by threads: a virus scanner makes each file cost a millisecond
        pool = ThreadPoolExecutor(16)
        self.addCleanup(pool.shutdown)
        list(pool.map(make, paths))
        self.addCleanup(lambda: list(pool.map(os.remove, paths)))
        src = LocalDirSource(self.dir)
        self.addCleanup(src.close)
        seen = []
        end = time.monotonic() + LIMIT
        while src.loading and time.monotonic() < end:
            if src.poll():
                seen.append(src.count())
            time.sleep(0.0005)
        self.assertFalse(src.loading)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(src.count(), self.N + 1)
        self.assertEqual(names(src)[1:], ["item%05d.txt" % i for i in range(self.N)])
        self.assertEqual(src.index_of("item12345.txt"), 12346)
        self.assertEqual(src.find_prefix("ITEM19", 0, True), 19001)
        self.assertEqual(len(src.names_matching("*7.txt")), self.N // 10)
        src.sort("name", True, True)
        self.assertEqual(src.row(1)[NAME], "item%05d.txt" % (self.N - 1))


class InAList(Base):
    def make(self, src, h=20):
        app = App(cols=70, rows=h)
        app.intro = None
        lst = FileList(0, 0, 70, h, source=src)
        app.add(lst)
        app._focus_widget(lst)
        return app, lst

    def test_it_drives_a_file_list(self):
        for i in range(30):
            self.file("f%02d.txt" % i, i)
        self.folder("sub")
        app, lst = self.make(self.source())
        self.assertIsNotNone(find_row(draw(app), "f00.txt"))
        key(app, "DOWN", "DOWN", "DOWN")
        draw(app)
        self.assertEqual(lst.current_name(), "f01.txt")
        key(app, "CTRL_F6", "CTRL_F6")          # by size, then largest first
        draw(app)
        self.assertEqual(lst.current_name(), "f01.txt")
        self.assertEqual(lst.source.row(2)[NAME], "f29.txt")
        key(app, "ALT_f", "ALT_2")
        self.assertEqual(lst.current_name(), "f29.txt")
        key(app, "ESCAPE")
        lst.select_mask("f0*")
        self.assertEqual(lst.selected_count(), 10)
        lst.select_all()
        self.assertEqual((lst.selected_count(), lst.selected_bytes()), (31, sum(range(30))))

    def test_the_cursor_stays_on_its_file_after_a_refresh(self):
        for n in ("b", "c", "d"):
            self.file(n)
        app, lst = self.make(self.source())
        draw(app)
        lst.set_cursor_name("c")
        draw(app)
        lst.toggle_select(advance=False)
        self.file("a")
        lst.refresh()
        draw(app)
        self.assertEqual(lst.current_name(), "c")
        wait(lst.source)
        draw(app)
        self.assertEqual(lst.current_name(), "c")
        self.assertEqual(lst.sel, 3)
        self.assertEqual(lst.selected_names(), ["c"])

    def test_a_change_between_the_frame_and_the_key(self):
        for n in ("b", "c", "d"):
            self.file(n, 1)
        app, lst = self.make(self.source())
        opened = []
        lst.on_activate = lambda name, row, a: opened.append(name)
        draw(app)
        lst.set_cursor_name("c")
        draw(app)
        self.file("a")
        lst.source.refresh()
        wait(lst.source)                        # a timer took the new rows
        key(app, "ENTER")
        lst.source.sort("name", True, True)
        key(app, "ENTER")
        self.assertEqual(opened, ["c", "c"])
        os.remove(self.path("c"))
        lst.source.refresh()
        wait(lst.source)
        key(app, "ENTER")
        self.assertEqual(opened, ["c", "c"])    # it is gone: nothing opens

    def test_a_deleted_file_does_not_stay_selected(self):
        for n in ("b", "c", "d"):
            self.file(n, 1)
        app, lst = self.make(self.source())
        draw(app)
        lst.select_mask("[bc]")
        os.remove(self.path("c"))
        lst.refresh()
        draw(app)
        self.assertEqual(lst.selected_count(), 2)       # the old rows are still shown
        wait(lst.source)
        self.assertEqual(lst.selected_names(), ["b"])

    def test_an_order_for_the_list_reaches_the_source(self):
        self.file("small", 1)
        self.file("big", 9)
        src = self.source()
        FileList(0, 0, 40, 10, source=src, sort="size", descending=True)
        self.assertEqual(names(src), ["..", "big", "small"])

    def test_the_cursor_goes_to_a_name_that_comes_later(self):
        self.file("m")
        app, lst = self.make(self.source())
        draw(app)
        self.file("new")
        lst.refresh()
        lst.set_cursor_name("new")
        draw(app)
        self.assertTrue(lst.resolving)
        wait(lst.source)
        draw(app)
        self.assertEqual(lst.current_name(), "new")

    #: what a name may hold on a POSIX file system
    EVIL = "x\x1b]0;owned\x07\x1b[2J\r\n\t\x9b31m\x7fz"

    def test_a_name_full_of_escape_sequences(self):
        """No control character of a name reaches a cell or the terminal:
        ``Screen`` cleans every text (``screen.clean``)."""
        evil = self.EVIL

        class Evil(LocalDirSource):
            _scandir = staticmethod(lambda path: Fake([evil, "plain"]))
        app, lst = self.make(self.source(Evil))
        lst.title = self.EVIL
        for view in lst.views:
            lst.set_view(view)
            lst.set_cursor_name(evil)
            scr = draw(app)                     # the row, the status row, the title
            self.assertEqual(lst.current_name(), evil)
            self.assertIsNotNone(find_row(scr, "x\ufffd]0;owned\ufffd\ufffd[2J"))
            for ch in scr.ch:
                self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) < 160 for c in ch), repr(ch))
            out = scr.render(app.palette, full=True)
            for bad in ("\x1b]0;", "\x1b[2J", "\x07", "\x9b", "\x7f", "\t"):
                self.assertNotIn(bad, out)
        self.assertEqual(len(row_text(scr, 0)), 70)

    @unittest.skipIf(WINDOWS, "Windows refuses such a name")
    def test_such_a_file_on_disk(self):
        try:
            self.file(self.EVIL.replace("/", ""))
        except OSError as exc:
            self.skipTest("the file system refuses the name: %s" % exc)
        app, lst = self.make(self.source())
        self.assertIsNotNone(find_row(draw(app), "\ufffd]0;owned"))
        self.assertEqual(lst.source.index_of(self.EVIL), 1)


if __name__ == "__main__":
    unittest.main()
