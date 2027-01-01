"""``ListingSource`` (the engine's listing of a folder) held against
``console_ui.filesource.LocalDirSource``, the reference: the same rows in the
same order for every sort key, both directions, folders first or not, with
and without hidden entries, with masks; the same cells, totals and answers
by name. Then the rules of the row-source contract that ``check_source``
does not check, and lower-casing against ``str.lower``."""
import itertools
import os
import re
import stat
import sys
import time
import unicodedata
import unittest

import connav_support as support
from connav_support import WINDOWS, Tree, core, names, settle

from console_ui.app import App  # noqa: E402
from console_ui.filesource import SORT_KEYS, LocalDirSource  # noqa: E402
from console_ui.widgets_files import (DIR, HIDDEN, LINK, PARENT, PENDING, FileList,  # noqa: E402
                                      compile_mask)

from apps.connav.core import engine  # noqa: E402
from files_fakes import check_source, draw  # noqa: E402

T0 = 1700000000 * 10 ** 9               # a time, in nanoseconds
MASKS = (None, "*", "*.txt", "*.txt;*.gz|b*", "?*.*|*.log", "[a-n]*")


def reference(path, **kw):
    ref = LocalDirSource(path, **kw)
    ref.check_every = None
    end = time.monotonic() + support.LIMIT
    while ref.loading:
        if time.monotonic() > end:
            raise AssertionError("the reference did not finish")
        if not ref.poll():
            time.sleep(0.001)
    return ref


def cells(src, limit=5.0):
    """Every extra cell of every row, once the names of the owners are in."""
    keys = [c[0] for c in src.columns()]
    end = time.monotonic() + limit
    while True:
        got = [[src.cell(i, k) for k in keys] for i in range(src.count())]
        late = any(row[j] is None for row in got for j, k in enumerate(keys)
                   if k in ("owner", "group"))
        if not late or time.monotonic() > end:
            return got
        if not src.poll():
            time.sleep(0.002)


class Differential(Tree):
    def setUp(self):
        Tree.setUp(self)
        self.began = time.time() - 1.0      # the clock of a file system may be a little late
        self.planted = {}                   # name: the time of the last access it was given

    def file(self, name, size=0, mtime=None, data=None):
        self.planted[name] = mtime
        return Tree.file(self, name, size, mtime, data)

    def folder(self, name, mtime=None):
        self.planted[name] = mtime
        return Tree.folder(self, name, mtime)

    def check_atime(self, name, value):
        """The system may move the time of the last access whenever somebody
        looks, and late: it is the planted one or one of this test."""
        self.assertIsInstance(value, float, name)
        given = self.planted.get(name)
        if given is None or abs(value - given / 1e9) > 1e-3:
            self.assertGreaterEqual(value, self.began, (name, given))

    def plant(self):
        """A folder with every kind of name and entry the system allows.
        Returns the kinds that could not be made."""
        missing = []
        f, d = self.file, self.folder
        # sizes and times that tie, and some that do not
        f("a.txt", 30, T0 + 3000)
        f("b.txt", 30, T0 + 3000)
        f("c.LOG", 10, T0 + 2000)
        f("d.log", 5, T0 + 4000)
        f("e.log", 5, T0 + 4000)
        f("noext", 20, T0 + 3000)
        f("empty", 0, T0)
        f("big.bin", 70000, T0 + 123456789)
        f("with space.txt", 1, T0 + 1)
        f("two.dots.tar.gz", 2, T0 + 2)
        f(".dotfile", 3, T0 + 3)
        f(".hidden.txt", 4, T0 + 4)
        f("nine.txt", 9, T0 - 5 * 10 ** 9)
        f("UPPER.TXT", 7, T0 + 7)
        f("Mixed.Txt", 7, T0 + 7)
        # letters whose lower case is not the plain one
        for i, name in enumerate((
                "\u00dfeta.txt", "Stra\u00dfe", "\u1e9e.txt", "\u0130stanbul.txt",
                "\u0131stanbul.txt", "\u039f\u0394\u039f\u03a3.\u039f\u0394\u039f\u03a3",
                "\u0391\u03a3.\u03a3", "\u03a3", "\u01c5.txt", "\u00c9clair.TXT",
                "\u00e9clair.txt2", "\u65e5\u672c\u8a9e.txt", "\U0001f600.bin",
                "\ufb01.txt", "\u2167.txt", "\u212a.txt", "\u212b.txt", "\u00c4.\u00c4",
                # an extension is lowered by itself: a capital sigma at its
                # end is the letter of the middle of a word, not the final one
                "z.\u03a3", "a.\u03c3", "\u03b1.\u03c3", "b.\u03c2")):
            f(name, i, T0 + 100 * i)
        d("dir", T0 + 9000)
        d("Dir2.d", T0 + 5000)
        d(".dotdir", T0 + 5000)
        d("emptydir", T0 + 5000)
        d("\u00c4DIR", T0 + 1)
        d("zdir.txt", T0 + 2)
        f(os.path.join("dir", "inside"), 5)
        # names that differ in case only
        try:
            f("case", 1, T0)
            if os.path.exists(self.path("CASE")):
                raise OSError("this folder ignores case")
            f("CASE", 2, T0)
            f("Case", 3, T0)
        except OSError:
            missing.append("names that differ in case only")
        # names that are not Unicode
        try:
            if WINDOWS:
                f("lone\udc80.txt", 1, T0)
                f("\ud83d.high", 2, T0)
            else:
                for raw in (b"bad\xff.txt", b"\xfeFirst", b"mid\x80\xe9dle.\xff"):
                    with open(os.path.join(os.fsencode(self.dir), raw), "wb") as fh:
                        fh.write(b"12")
        except (OSError, ValueError):
            missing.append("names that are not Unicode")
        if WINDOWS:
            import _winapi
            import ctypes
            f("winhidden.txt", 6, T0)
            d("winhidden.dir", T0)
            f("readonly.txt", 6, T0)
            f("program.EXE", 6, T0)
            f("script.cmd", 6, T0)
            set_attrs = ctypes.windll.kernel32.SetFileAttributesW
            set_attrs(self.path("winhidden.txt"), stat.FILE_ATTRIBUTE_HIDDEN)
            set_attrs(self.path("winhidden.dir"),
                      stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_DIRECTORY)
            set_attrs(self.path("readonly.txt"),
                      stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_SYSTEM)
            d("gone")
            _winapi.CreateJunction(self.path("dir"), self.path("junction"))
            _winapi.CreateJunction(self.path("gone"), self.path("junction.dead"))
            os.rmdir(self.path("gone"))
        else:
            f("new\nline.txt", 1, T0)
            f("star*.txt", 1, T0)
            f("trailing.", 1, T0)
            f("back\\slash", 1, T0)
            f("program", 6, T0)
            os.chmod(self.path("program"), 0o755)
            f("locked", 6, T0)
            os.chmod(self.path("locked"), 0o000)
            f("setuid", 6, T0)
            os.chmod(self.path("setuid"), 0o4755)
            os.mkfifo(self.path("fifo"))
            d("sticky")
            os.chmod(self.path("sticky"), 0o1777)
        if self.link("a.txt", "link.file"):
            self.link("dir", "link.dir", True)
            self.link("nothing-here", "link.broken")
            self.link("link.loop", "link.loop")
        else:
            missing.append("symbolic links")
        return missing

    def both(self, hidden, mask):
        ref = reference(self.dir, hidden=hidden, mask=mask)
        self.addCleanup(ref.close)
        src = self.source(hidden=hidden, mask=mask)
        return ref, src

    def rows(self, src):
        return [src.row(i) for i in range(src.count())]

    def by_cell(self, src, column, desc, dirs):
        """The rows of ``src`` as the contract orders them by the values of
        an extra column: ".." first, folders as a group when ``dirs``, None
        before every value, then the lowered name, then the name; ``desc``
        turns each group round."""
        rows = self.rows(src)
        value = dict((r[0], src.cell(i, column)) for i, r in enumerate(rows))
        head = [r for r in rows if r[4] & PARENT]
        rest = [r for r in rows if not r[4] & PARENT]

        def key(r):
            v = value[r[0]]
            return (v is not None, v or 0, r[0].lower(), r[0])
        groups = [[r for r in rest if r[4] & DIR], [r for r in rest if not r[4] & DIR]] \
            if dirs else [rest]
        out = list(head)
        for group in groups:
            out += sorted(group, key=key, reverse=desc)
        return out

    def test_the_same_rows_in_every_order(self):
        missing = self.plant()
        compared = 0
        for hidden, mask in itertools.product((True, False), MASKS):
            ref, src = self.both(hidden, mask)
            self.assertEqual(sorted(names(src)), sorted(names(ref)), (hidden, mask))
            for key, desc, dirs in itertools.product(SORT_KEYS, (False, True), (True, False)):
                ref.sort(key, desc, dirs)
                src.sort(key, desc, dirs)
                settle(src)
                want, got = self.rows(ref), self.rows(src)
                if key == "atime":
                    # the time of the last access moves when somebody looks
                    # at a folder (a scan does), so two scans need not see
                    # the same one: the rule, on the values the engine has
                    want = self.by_cell(src, "atime", desc, dirs)
                if want != got:
                    self.assertEqual([r[0] for r in got], [r[0] for r in want],
                                     (hidden, mask, key, desc, dirs))
                self.assertEqual(got, want, (hidden, mask, key, desc, dirs))
                self.assertEqual(src.rows(0, src.count()), want)
                self.assertEqual(sorted(map(repr, got)), sorted(map(repr, self.rows(ref))))
                self.assertEqual(src.order, (key, desc, dirs))
                compared += 1
            self.assertEqual(src.totals(), tuple(ref.totals()), (hidden, mask))
            self.assertEqual(src.total_size, ref.total_size)
        self.assertEqual(compared, 2 * len(MASKS) * 28)
        if missing:
            print("\n(not on this system: %s)" % ", ".join(missing), file=sys.stderr)

    def test_counted_sizes_give_the_same_order(self):
        self.plant()
        ref, src = self.both(True, None)
        folders = [r[0] for r in self.rows(ref) if r[4] & DIR and not r[4] & PARENT]
        some = {name: size for name, size in zip(folders, (7, 30, 5, 10 ** 13, 0))}
        self.assertLess(len(some), len(folders))
        for sizes in (some, dict(some, dir=8, nothing=3), {}):
            for key, desc, dirs in itertools.product(
                    ("size", "name"), (False, True), (True, False)):
                ref.sort(key, desc, dirs)
                src.sort(key, desc, dirs)
                ref.set_sizes(sizes)
                src.set_sizes(sizes)
                settle(src)
                self.assertEqual(self.rows(src), self.rows(ref), (sizes, key, desc, dirs))
                size = [sizes.get(r[0]) if r[1] is None else r[1] for r in self.rows(src)
                        if r[4] & DIR or not dirs][1:]
                if key == "size":
                    self.assertEqual(size, sorted(
                        size, key=lambda n: -1 if n is None else n, reverse=desc))
        self.assertEqual(src.totals(), tuple(ref.totals()))

    def test_the_cursor_stays_on_its_entry_when_a_count_ends(self):
        for name in ("a", "b", "c", "d"):
            self.folder(name)
        self.file("f", 5)
        for limit in (None, 0):             # in the call, and on an engine thread
            src = self.source(sync_limit=limit)
            app = App(cols=40, rows=12)
            app.intro = None
            lst = FileList(0, 0, 40, 12, source=src)
            app.add(lst)
            lst.sort("size", True, True)
            settle(src)
            lst.set_cursor_name("c")
            lst.set_selection(["a", "f"])
            draw(app)
            self.assertEqual((lst.current_name(), lst.sel), ("c", 2))
            src.set_sizes({"c": 9})
            settle(src)
            draw(app)
            self.assertEqual((lst.current_name(), lst.sel), ("c", 1))
            src.set_sizes({"c": 9, "a": 10, "b": 11})
            settle(src)
            draw(app)
            self.assertEqual((lst.current_name(), lst.sel), ("c", 3))
            self.assertEqual(sorted(lst.selected_names()), ["a", "f"])

    def test_the_extension_is_lowered_by_itself(self):
        for name in ("z.\u03a3", "a.\u03c3", "\u03b1.\u03c3", "\u0391\u03a3.\u03a3", "b.\u03c2"):
            self.file(name)
        ref, src = self.both(True, None)
        want = ["..", "b.\u03c2", "a.\u03c3", "z.\u03a3", "\u03b1.\u03c3", "\u0391\u03a3.\u03a3"]
        for desc in (False, True):
            ref.sort("ext", desc, True)
            src.sort("ext", desc, True)
            settle(src)
            self.assertEqual(names(src), names(ref), desc)
            self.assertEqual(names(src), want[:1] + (want[:0:-1] if desc else want[1:]))

    def test_indexes_beyond_every_row(self):
        for i in range(3):
            self.file("f%d" % i)
        ref, src = self.both(True, None)
        far = (10 ** 30, -10 ** 30, 2 ** 63, 2 ** 63 - 1, -2 ** 63, -2 ** 63 - 1, 2 ** 64, 2 ** 62)
        for i in far:
            self.assertEqual(src.row(i), ref.row(i), i)
            self.assertIsNone(src.row(i))
            self.assertEqual(src.cell(i, "owner"), ref.cell(i, "owner"), i)
            self.assertIsNone(src.cell(i, "owner"))
            for lo, hi in ((0, i), (i, 3), (-i, i), (i, i), (i, -i), (1, i)):
                self.assertEqual(src.rows(lo, hi), ref.rows(lo, hi), (lo, hi))
            self.assertIsNone(src.want(0, i))
            self.assertIsNone(src.want(i, 5))
            self.assertIsNone(src.want(i, i))
            for forward in (True, False):
                for prefix in ("f", "f1", "", "x"):
                    self.assertEqual(src.find_prefix(prefix, i, forward),
                                     ref.find_prefix(prefix, i, forward), (prefix, i, forward))
        self.assertEqual(src.find_prefix("f", 10 ** 30), 3)
        self.assertEqual(len(src.rows(0, 10 ** 30)), 4)

    def test_the_rows_have_what_they_should(self):
        """The reference could be wrong the same way: a few rows by hand."""
        self.plant()
        src = self.source()
        row = dict((r[0], r) for r in self.rows(src))
        self.assertEqual(self.rows(src)[0], ("..", None, None, None, PARENT | DIR))
        self.assertEqual(row["a.txt"][1:3], (30, (T0 + 3000) / 1e9))
        self.assertEqual(row["dir"][1], None)
        self.assertEqual(row["dir"][4] & DIR, DIR)
        self.assertEqual(row["big.bin"][1], 70000)
        if "link.file" in row:
            self.assertEqual(row["link.file"][4] & (LINK | DIR), LINK)
            self.assertEqual(row["link.dir"][4] & (LINK | DIR), LINK | DIR)
        if WINDOWS:
            self.assertTrue(row["winhidden.txt"][4] & HIDDEN)
            self.assertFalse(row[".dotfile"][4] & HIDDEN)
            self.assertEqual(row["junction"][4] & (LINK | DIR), LINK | DIR)
        else:
            self.assertTrue(row[".dotfile"][4] & HIDDEN)
            self.assertEqual(stat.S_IMODE(row["setuid"][3]), 0o4755)
        self.assertEqual(len(row), src.count(), "every name once")

    def test_the_same_cells(self):
        self.plant()
        ref, src = self.both(True, None)
        self.assertEqual(tuple(src.columns()), tuple(ref.columns()))
        self.assertEqual(tuple(src.sort_keys()), tuple(SORT_KEYS))
        for order in (("name", False, True), ("ctime", True, False), ("atime", False, False)):
            ref.sort(*order)
            src.sort(*order)
            settle(src)
            if order[0] != "atime":
                self.assertEqual(names(src), names(ref), order)
            keys = [c[0] for c in ref.columns()]
            want = dict(zip(names(ref), cells(ref)))
            got = dict(zip(names(src), cells(src)))
            self.assertEqual(sorted(got), sorted(want))
            for name in want:
                for k, a, b in zip(keys, want[name], got[name]):
                    if k == "atime":        # it moves (see above): the same kind of value
                        self.assertEqual(type(b), type(a), (name, k))
                        if a not in ("", None):
                            self.check_atime(name, a)
                            self.check_atime(name, b)
                    else:
                        self.assertEqual(b, a, (name, k))
        n = src.count()
        self.assertEqual(src.cell(n - 1, "no such column"), "")
        self.assertEqual(src.cell(0, "owner"), "")          # the ".." row
        self.assertIsNone(src.cell(n, "owner"))
        self.assertIsNone(src.cell(-1, "owner"))

    def test_the_same_answers_by_name(self):
        self.plant()
        for hidden, mask in ((True, None), (False, "*.txt")):
            ref, src = self.both(hidden, mask)
            for order in (("name", False, True), ("size", True, False)):
                ref.sort(*order)
                src.sort(*order)
                settle(src)
                all_names = names(ref)
                n = len(all_names)
                for i, name in enumerate(all_names):
                    self.assertEqual(src.index_of(name), i, name)
                self.assertIsNone(src.index_of("no such name"))
                self.assertEqual(src.index_of(".."), 0)
                prefixes = {x[:k] for x in all_names for k in (1, 2, 3)} | {
                    "", "zzzz", ".", "A", "\u00df", "\u03c3", "\u03a3", "ss", "i\u0307", "\u0130"}
                for q in sorted(prefixes):
                    for start in (-5, 0, 1, n // 2, n - 1, n, n + 9):
                        for forward in (True, False):
                            self.assertEqual(src.find_prefix(q, start, forward),
                                             ref.find_prefix(q, start, forward),
                                             (q, start, forward))
                for m in ("*", "*.*", "*.txt", "?", "*.txt,*.log|a*", "[!a-m]*", "*\n*", "*.\u03a3",
                          "\u00c4*", "nothing", "", "|*.txt", "*[", "a.txt", "*.TXT"):
                    self.assertEqual(list(src.names_matching(m)), list(ref.names_matching(m)), m)
                    self.assertEqual(list(src.names_matching(m, True)),
                                     [x for x in all_names
                                      if x != ".." and compile_mask(m, True)(x)], m)

    def test_an_empty_folder_and_a_root(self):
        self.folder("void")
        ref = reference(self.path("void"))
        src = self.source("void")
        self.assertEqual(self.rows(src), self.rows(ref))
        self.assertEqual(self.rows(src), [("..", None, None, None, PARENT | DIR)])
        self.assertEqual(src.totals(), (0, 0, 0))
        self.assertIsNone(src.find_prefix("", 0))
        self.assertEqual(list(src.names_matching("*")), [])
        root = core.loc_root(self.loc())
        top = engine.ListingSource(root, engine=self.engine, check_every=None)
        self.addCleanup(top.close)
        settle(top)
        self.assertIsNone(top.error)
        self.assertNotIn("..", names(top))
        self.assertIsNone(top.index_of(".."))

    def test_filters_changed_later_show_after_refresh(self):
        self.plant()
        ref, src = self.both(True, None)
        all_names = names(src)
        src.hidden, src.mask = False, "*.log"
        ref.hidden, ref.mask = False, "*.log"
        self.assertEqual(names(src), all_names)
        src.refresh()
        ref.refresh()
        settle(src)
        while ref.loading:
            ref.poll()
        self.assertEqual(names(src), names(ref))
        self.assertLess(src.count(), len(all_names))
        self.assertEqual((src.hidden, src.mask), (False, "*.log"))
        with self.assertRaises(Exception) as bad:
            src.mask = "[z-a]"
        self.assertEqual(bad.exception.code, "invalid-mask")
        self.assertEqual(src.mask, "*.log")
        self.assertRaises(ValueError, src.names_matching, "[z-a]")
        self.assertRaises(ValueError, src.sort, "colour")


class Steady(engine.ListingSource):
    def sort_keys(self):
        return tuple(k for k in engine.ListingSource.sort_keys(self) if k != "atime")

    def columns(self):
        return tuple(c[:4] + (None,) if c[4] == "atime" else c
                     for c in engine.ListingSource.columns(self))


class Contract(Tree):
    def plant(self, n=40):
        for i in range(n):
            self.file("file%02d.%s" % (i, ("txt", "log", "Txt", "")[i % 4]), i % 7, T0 + (i % 5))
        for name in ("alpha", "Beta.d", ".git"):
            self.folder(name, T0)

    def steady(self, **kw):
        """A source for ``check_source``, which reads the folder twice and
        wants the same order both times: without the order by the time of
        the last access, which a scan of a folder moves."""
        kw.setdefault("check_every", None)
        src = Steady(self.loc(), engine=self.engine, **kw)
        self.addCleanup(src.close)
        return src

    def test_check_source(self):
        self.plant()
        src = self.steady()
        settle(src)
        check_source(self, src, limit=support.LIMIT)

    def test_check_source_when_the_engine_sorts_later(self):
        self.plant()
        src = self.steady(sync_limit=0)
        settle(src)
        check_source(self, src, limit=support.LIMIT)

    def test_check_source_on_an_empty_folder(self):
        check_source(self, self.steady(), limit=support.LIMIT)

    def test_check_source_while_the_folder_is_still_read(self):
        self.plant(300)
        check_source(self, self.steady(), limit=support.LIMIT)

    def state(self, src):
        return (src.gen, src.epoch, src.count(), src.rows(0, src.count()), src.totals(),
                src.loading, src.error, src.index_of("new.txt"))

    def quiet_engine(self):
        """Wait, without a poll, until the engine's threads are done."""
        self.assertTrue(support.idle(), "the engine did not finish")

    def test_nothing_changes_outside_poll(self):
        self.plant()
        src = self.source()
        before = self.state(src)
        self.file("new.txt", 3)
        src.refresh()
        self.quiet_engine()             # the engine thread has read the folder again
        time.sleep(0.05)
        now = self.state(src)
        # loading says a scan was asked for (inside refresh, a call of ours);
        # the answer for a name that is not there is "not known yet"
        self.assertEqual(now[:5], before[:5])
        self.assertEqual(now[5:], (True, None, PENDING))
        self.assertTrue(src.poll())
        after = self.state(src)
        self.assertNotEqual(after[1], before[1])
        self.assertGreater(after[0], before[0])
        self.assertEqual(after[2], before[2] + 1)
        self.assertIsInstance(after[7], int)
        self.assertFalse(src.loading)
        self.assertFalse(src.poll())

    def test_a_sort_on_an_engine_thread_shows_in_poll_only(self):
        self.plant()
        src = self.source(sync_limit=0)
        before = self.state(src)
        src.sort("size", True, False)
        self.quiet_engine()
        time.sleep(0.05)
        self.assertEqual(self.state(src), before)
        self.assertEqual(src.order, ("name", False, True))
        self.assertTrue(src.poll())
        self.assertEqual(src.order, ("size", True, False))
        self.assertNotEqual(src.epoch, before[1])
        self.assertGreater(src.gen, before[0])
        ref = reference(self.dir)
        self.addCleanup(ref.close)
        ref.sort("size", True, False)
        self.assertEqual(names(src), names(ref))
        # the order that is in effect: nothing moves
        gen, epoch = src.gen, src.epoch
        src.sort("size", True, False)
        self.quiet_engine()
        self.assertFalse(src.poll())
        self.assertEqual((src.gen, src.epoch), (gen, epoch))

    def test_a_sort_before_the_first_poll(self):
        """The order asked for is in effect exactly when ``epoch`` has moved,
        and rows never show in an order that was not asked for last."""
        for i in range(60):
            self.file("f%02d" % i, (i * 7) % 11, T0 + i)
        ref = reference(self.dir)
        self.addCleanup(ref.close)
        asked = ("size", True, False)
        ref.sort(*asked)
        for sync_limit in (None, 20, 0):
            src = engine.ListingSource(self.loc(), engine=self.engine, check_every=None,
                                       **({} if sync_limit is None else {"sync_limit": sync_limit}))
            self.addCleanup(src.close)
            self.quiet_engine()         # the rows wait in the engine, in the order of the start
            self.assertEqual((src.epoch, src.count()), (0, 1))
            epoch = src.epoch
            src.sort("mtime", False, True)
            src.sort(*asked)            # asked last: this one counts
            shown = [(src.epoch, src.order, src.count())]
            end = time.monotonic() + support.LIMIT
            while src.loading or src.busy or src.count() == 1:
                self.assertLess(time.monotonic(), end, "the rows never show")
                if src.poll():
                    shown.append((src.epoch, src.order, src.count()))
                else:
                    time.sleep(0.001)
            src.poll()
            shown.append((src.epoch, src.order, src.count()))
            in_effect = False
            for (e0, _o0, _n0), (e1, order, _n1) in zip([(epoch, None, 0)] + shown, shown):
                if e1 != e0 and e1 != epoch:
                    self.assertEqual(order, asked, (sync_limit, shown))
                if in_effect:
                    self.assertEqual(order, asked, "the order went back: %r" % (shown,))
                in_effect = in_effect or order == asked
                if _n1 > 1:
                    self.assertEqual(order, asked, "rows in an order nobody asked for: %r" % (shown,))
            self.assertEqual(src.order, asked)
            self.assertEqual(names(src), names(ref), sync_limit)
            # the rows came once, sorted: not first in another order
            self.assertEqual(len({e for e, _o, n in shown if n > 1}), 1, shown)
            src.close()

    def test_a_sort_while_a_reread_waits(self):
        for i in range(60):
            self.file("f%02d" % i, (i * 7) % 11, T0 + i)
        for sync_limit in (None, 20, 0):
            src = self.source(**({} if sync_limit is None else {"sync_limit": sync_limit}))
            self.file("zz", 99, T0)
            src.refresh()
            self.quiet_engine()         # the new rows wait, in name order
            asked = ("size", True, False)
            before = src.epoch
            src.sort(*asked)
            in_call = src.epoch != before
            self.assertEqual(in_call, sync_limit != 0 and (sync_limit or 4096) >= 60)
            self.assertEqual(src.order == asked, in_call)
            seen = []
            end = time.monotonic() + support.LIMIT
            while src.loading or src.busy:
                self.assertLess(time.monotonic(), end)
                epoch = src.epoch
                if src.poll() and src.epoch != epoch:
                    seen.append(src.order)
                else:
                    time.sleep(0.001)
            epoch = src.epoch
            if src.poll() and src.epoch != epoch:
                seen.append(src.order)
            self.assertEqual(set(seen), {asked}, (sync_limit, seen))
            self.assertEqual(names(src)[1], "zz")
            self.assertEqual(src.order, asked)
            os.remove(self.path("zz"))
            src.close()

    def test_a_small_folder_is_sorted_in_the_call(self):
        self.plant()
        src = self.source()
        epoch, gen = src.epoch, src.gen
        src.sort("size", False, True)
        self.assertNotEqual(src.epoch, epoch)
        self.assertGreater(src.gen, gen)
        epoch, gen = src.epoch, src.gen
        src.sort("size", False, True)
        self.assertEqual((src.epoch, src.gen), (epoch, gen))

    def test_a_read_that_fails_keeps_the_rows(self):
        self.folder("sub")
        for name in ("one", "two", "three"):
            self.file(os.path.join("sub", name), 1)
        src = self.source("sub")
        before = self.state(src)
        self.assertEqual(src.count(), 4)
        for name in ("one", "two", "three"):
            os.remove(self.path("sub", name))
        os.rmdir(self.path("sub"))
        src.refresh()
        settle(src)
        after = self.state(src)
        self.assertEqual(after[1:5], before[1:5], "rows, count and epoch stay")
        self.assertGreater(after[0], before[0], "error is a change of gen")
        self.assertIsInstance(src.error, str)
        self.assertEqual(src.error_code, "not-found")
        # the sentence is the code and the path; what the system said is
        # beside it
        self.assertEqual(src.error, "Not found: %s" % self.path("sub"))
        with self.assertRaises(core.EngineError) as e:
            self.engine.stat(self.loc("sub", "one"))
        self.assertEqual(src.error_detail, e.exception.detail)
        self.assertFalse(src.loading)
        # the folder is back: the error goes
        self.folder("sub")
        self.file(os.path.join("sub", "four"), 1)
        src.refresh()
        settle(src)
        self.assertIsNone(src.error)
        self.assertEqual(names(src), ["..", "four"])
        self.assertNotEqual(src.epoch, before[1])

    def test_a_first_read_that_fails_is_empty_and_complete(self):
        src = engine.ListingSource(self.loc("no such folder"), engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        settle(src)
        self.assertFalse(src.loading)
        self.assertEqual(src.error_code, "not-found")
        self.assertLessEqual(src.count(), 1)
        self.assertEqual([n for n in names(src) if n != ".."], [])
        self.assertIsNone(src.index_of("anything"))
        self.assertEqual(list(src.names_matching("*")), [])
        self.assertEqual(src.totals(), (0, 0, 0))

    def test_names_are_not_known_while_a_folder_that_failed_is_read_again(self):
        src = engine.ListingSource(self.loc("later"), engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        settle(src)
        ref = reference(self.path("later"))
        self.addCleanup(ref.close)
        self.assertEqual(src.error_code, "not-found")
        self.assertEqual(list(src.names_matching("*")), list(ref.names_matching("*")))
        self.folder("later")
        for i in range(3):
            self.file(os.path.join("later", "f%d" % i))
        src.refresh()
        ref.refresh()
        # no read of this folder has succeeded: its names are not known, to
        # the reference (while it reads) and to the engine
        if ref.loading:
            self.assertIs(ref.names_matching("*"), PENDING)
        self.assertTrue(src.loading)
        self.assertIs(src.names_matching("*"), PENDING)
        self.assertIs(src.index_of("f1"), PENDING)
        self.quiet_engine()
        self.assertIs(src.names_matching("*"), PENDING)     # nothing changes outside poll()
        settle(src)
        self.assertEqual(list(src.names_matching("*")), ["f0", "f1", "f2"])
        self.assertIsNone(src.error)
        # after a read that succeeded, a re-read answers from the rows shown
        src.refresh()
        self.assertEqual(list(src.names_matching("*")), ["f0", "f1", "f2"])
        settle(src)

    def test_nobody_closes_the_source_but_its_owner(self):
        self.plant()
        closed = []

        class Counted(engine.ListingSource):
            def close(self):
                closed.append(1)
                engine.ListingSource.close(self)

        src = Counted(self.loc(), engine=self.engine, check_every=None)
        self.addCleanup(engine.ListingSource.close, src)
        settle(src)
        other = self.source()
        app = support.FakeApp()
        pump = engine.pump(app, self.engine)
        pump.watch(src)
        panel = FileList(0, 0, 60, 20, source=src)
        panel.set_source(other)
        panel.set_source(src)
        panel.sort("size")
        src.refresh()
        self.assertTrue(app.spin(lambda: not src.loading and not src.busy))
        pump.unwatch(src)
        pump.watch(src)
        pump.close()
        del panel
        self.assertEqual(closed, [])
        # and it still works
        self.file("later.txt")
        src.refresh()
        settle(src)
        self.assertIn("later.txt", names(src))

    def test_a_change_on_disk_is_seen_by_itself(self):
        self.plant(3)
        src = engine.ListingSource(self.loc(), engine=self.engine, check_every=0.05)
        self.addCleanup(src.close)
        settle(src)
        epoch = src.epoch
        self.file("appeared.txt")
        end = time.monotonic() + support.LIMIT
        while "appeared.txt" not in names(src):
            self.assertLess(time.monotonic(), end, "the new file was not seen")
            # a look on the off chance is not "loading", and a name that is
            # not there is not "pending"
            self.assertFalse(src.loading)
            self.assertIsNone(src.index_of("no such name"))
            src.poll()
            time.sleep(0.005)
        self.assertNotEqual(src.epoch, epoch)

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_folder_that_becomes_a_link_to_a_device_is_not_entered(self):
        # another program puts a link in the place of the folder that is
        # shown; the look on the timer finds it, and no key is pressed
        self.folder("shown")
        self.file(os.path.join("shown", "a"))
        src = engine.ListingSource(self.loc("shown"), engine=self.engine, check_every=0.05)
        self.addCleanup(src.close)
        settle(src)
        self.assertEqual(names(src), ["..", "a"])
        os.rename(self.path("shown"), self.path("shown-was"))
        try:
            os.symlink("\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex(), self.path("shown"), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not permitted here")
        end = time.monotonic() + support.LIMIT
        while src.error_code is None:
            self.assertLess(time.monotonic(), end, "the listing did not end")
            src.poll()
            time.sleep(0.005)
        self.assertEqual(src.error_code, "network-link")
        self.assertIn(self.path("shown"), src.error)
        self.assertEqual(names(src), ["..", "a"])
        self.assertFalse(src.loading)
        src.refresh()
        settle(src)
        self.assertEqual(src.error_code, "network-link")


class Loading(Tree):
    def test_pending_until_the_rows_are_in(self):
        for i in range(50):
            self.file("f%02d" % i)
        src = engine.ListingSource(self.loc(), engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        self.assertTrue(src.loading)
        self.assertEqual(names(src), [".."])        # the rows come in poll()
        self.assertIs(src.index_of("f07"), PENDING)
        self.assertIs(src.find_prefix("f", 0), PENDING)
        self.assertIs(src.names_matching("*"), PENDING)
        gen = src.gen
        settle(src)
        self.assertGreater(src.gen, gen)
        self.assertEqual(src.index_of("f07"), 8)
        self.assertEqual(src.find_prefix("F4", 0), 41)
        self.assertEqual(len(src.names_matching("*")), 50)
        self.assertIsNotNone(src.seconds)

    def test_a_closed_source_keeps_its_rows_and_reads_no_more(self):
        self.file("one")
        src = self.source()
        src.close()
        self.file("two")
        src.refresh()
        time.sleep(0.05)
        src.poll()
        self.assertEqual(names(src), ["..", "one"])
        self.assertFalse(src.loading)
        src.close()


#: An old ``re`` (Python 3.9 has it, 3.14 has not): a set of several members
#: does not match a letter beyond U+FFFF that is one of them when case is
#: ignored. The engine matches it, as the ``re`` of today does.
OLD_RE = re.match("[x\U00010400y]", "\U00010400", re.IGNORECASE) is None


class Masks(unittest.TestCase):
    """A mask of the engine against ``compile_mask`` of the list, which is
    what a panel without the engine selects by."""

    def same(self, mask, name):
        for case in (False, True):
            if OLD_RE and not case and any(ord(c) > 0xFFFF for c in mask):
                continue
            try:
                want = bool(compile_mask(mask, case)(name))
            except ValueError:
                want = "no mask"
            try:
                got = core.mask_match(mask, name, case)
            except core.EngineError as e:
                self.assertEqual(e.code, "invalid-mask")
                got = "no mask"
            self.assertEqual(got, want, (ascii(mask), ascii(name), case))

    def test_sets_of_letters_that_share_a_lower_case(self):
        # the Kelvin sign and k, the dotted capital I and i, the three forms
        # of dz, Ohm and omega, the two sharp s, the long s, Angstrom
        letters = ("k", "K", "\u212a", "i", "I", "\u0130", "\u0131", "\u01c4", "\u01c5",
                   "\u01c6", "\u2126", "\u03c9", "\u03a9", "\u1e9e", "\u00df", "s", "S",
                   "\u017f", "\u00e5", "\u00c5", "\u212b", "\u00b5", "\u039c", "\u03bc",
                   "\u03c3", "\u03c2", "\u03a3", "\ufb05", "\ufb06", "\U00010400",
                   "\U00010428", "\U00010429", "\uffff", "\U00010000", "a", "z", "A", "Z",
                   "\u1f80", "\u1f88", "\u0390", "\u1fd3")
        for member in letters:
            for name in letters:
                self.same("[%s]" % member, name)
                self.same("[!%s]" % member, name)
                self.same("[x%sy]" % member, name)
                self.same(member, name)

    def test_ranges_that_span_such_letters(self):
        names = ("k", "K", "\u212a", "i", "I", "\u0130", "\u0131", "\u2126", "\u03c9",
                 "\u00e5", "\u212b", "s", "\u017f", "a", "A", "z", "Z", "[", "`", "\u00df",
                 "\u1e9e", "\U00010400", "\U00010428", "\U00010450", "\uffff", "\U00010000",
                 "\u01c5", "\u01c6", "\u01c4", "\u03a3", "\u03c2", "\u03c3")
        for lo, hi in (("a", "z"), ("A", "Z"), ("i", "k"), ("I", "K"), ("\u2125", "\u212b"),
                       ("\u0100", "\u017f"), ("\u012f", "\u0131"), ("\u01c4", "\u01c6"),
                       ("\u03a0", "\u03a9"), ("\u03c0", "\u03c9"), ("\u1e00", "\u1eff"),
                       ("\U00010400", "\U00010401"), ("\U00010428", "\U00010429"),
                       ("\uffff", "\U00010000"), ("\ufff0", "\U00010430"), ("Z", "a"),
                       ("\u00c0", "\u00de"), ("\u00e0", "\u00fe")):
            for name in names:
                self.same("[%s-%s]" % (lo, hi), name)
                self.same("[!%s-%s]" % (lo, hi), name)
                self.same("*[%s-%s]" % (lo, hi), "x" + name)

    def test_what_the_review_found(self):
        for mask, name in (
                ("[\u212a]", "k"), ("[\u212a]", "K"), ("[\u0130]", "i"), ("[\u01c5]", "\u01c6"),
                ("[\u2126]", "\u03c9"), ("[\u1e9e]", "\u00df"), ("\u212a", "k"),
                ("[k]", "\u212a"), ("[a-z]", "\u212a"), ("[\u017f]", "S"), ("[s]", "\u017f"),
                ("[!\u212a]", "k"), ("*.[tT]xt", "a.TXT"), ("[A-Z]", "\u0131"), ("[i]", "\u0131"),
                ("[\u0131]", "I"), ("\u00b5", "\u039c"), ("[\u00b5]", "\u039c"),
                ("[\u03c2]", "\u03a3"), ("[\ufb05]", "\ufb06"), ("a,b", "a"), ("a ; b", "b"),
                ("[a;b]", "a"), ("[a,b]x", "a,b]x")):
            self.same(mask, name)
        self.assertTrue(core.mask_match("[\u212a]", "k"))
        self.assertFalse(core.mask_match("[!\u212a]", "k"))
        self.assertFalse(core.mask_match("[\u212a]", "k", True))
        # what an old ``re`` gets wrong (see OLD_RE)
        self.assertTrue(core.mask_match("[x\U00010400y]", "\U00010400"))
        self.assertTrue(core.mask_match("[x\U00010400y]", "\U00010428"))

    def test_many_names_in_one_call(self):
        names = ["a.txt", "B.TXT", "c.md", "\u00e4.txt", "x.txt.bak"]
        for mask in ("*.txt", "[ab]*", "|*.txt", "", "nothing"):
            for case in (False, True):
                want = [name for name in names if core.mask_match(mask, name, case)]
                self.assertEqual(core.mask_match_many(mask, names, case), want, (mask, case))
        self.assertEqual(core.mask_match_many("*", []), [])
        for mask, code in (("[z-a]", "invalid-mask"), ("a" * 4097, "limit")):
            with self.assertRaises(core.EngineError) as caught:
                core.mask_match_many(mask, names)
            self.assertEqual(caught.exception.code, code)

    def test_a_mask_that_is_too_long(self):
        """The engine alone has an end; up to there the two are the same."""
        for name in ("a" * 60, "x.k7", "b"):
            for mask in ("*.k1;" * 800 + "*.k7", "a" * 4096, "a" * 60 + ";b" * 2000):
                self.same(mask, name)
        for mask in ("a" * 4097, "*;" * 100000):
            with self.assertRaises(core.EngineError) as caught:
                core.mask_match(mask, "a")
            self.assertEqual(caught.exception.code, "limit")


class Lower(unittest.TestCase):
    """The engine orders by lower-cased names; so does the reference, with
    ``str.lower``. The two must be the same function."""

    def test_every_character(self):
        """The same lower case for every character this Python knows. The
        engine's tables may be of a newer Unicode: a character that this
        Python has no name for yet may have a lower case there."""
        bad, newer = [], 0
        for cp in range(sys.maxunicode + 1):
            if 0xD800 <= cp <= 0xDFFF:
                continue
            c = chr(cp)
            if core.lower(c) != c.lower():
                if unicodedata.category(c) == "Cn":
                    newer += 1
                else:
                    bad.append(hex(cp))
        self.assertEqual(bad, [])
        self.assertLess(newer, 2000)

    def test_sigma_and_its_neighbours(self):
        letters = ("\u0391", "\u03a3", "\u03c3", ".", " ", "a", "\u0301", "\u0130", "'", ":",
                   "\u00b7", "\U0001d400")
        bad = []
        for n in range(1, 5):
            for combo in itertools.product(letters, repeat=n):
                s = "".join(combo)
                if core.lower(s) != s.lower():
                    bad.append(s)
        self.assertEqual(bad[:10], [])

    def test_some_names(self):
        for s in ("\u039f\u0394\u039f\u03a3 \u03a3\u0391\u03a3.TXT", "\u0391\u03a3.\u03a3",
                  "\u0130stanbul", "STRA\u1e9eE", "\u01c4\u01c5\u01c6", "\u2126\u212a\u212b",
                  "", "ABC abc 123", "\U00010400\U00010428"):
            self.assertEqual(core.lower(s), s.lower(), ascii(s))

    @unittest.skipUnless(WINDOWS, "a lone surrogate is a name on Windows only")
    def test_lone_surrogates(self):
        for s in ("A\ud800B", "\udc00\u03a3", "A\u03a3\udfff"):
            self.assertEqual(core.lower(s), s.lower(), ascii(s))


if __name__ == "__main__":
    unittest.main()
