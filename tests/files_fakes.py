"""
files_fakes.py -- row sources for the FileList / FilePanels tests and the
draw benchmark (``tests/bench/bench_files.py``). Not a test module.

``BigSource``    a million virtual rows, named by index, sorted by name, that
                 counts every ``row(i)`` call
``ListSource``   rows in a list, really sorted, with ``index_of`` and
                 ``names_matching``
``PlainSource``  ``count`` and ``row`` and no more; ``StaticSource``  that and
                 a ``sort`` that says nothing about itself
``AsyncSource``  rows that arrive in windows after ``want``: names first,
                 sizes and times later
``LateSource``   a ``ListSource`` that does everything later: rows, orders and
                 answers come in ``poll``
``BatchSource``  a ``ListSource`` with extra columns and sort keys of its own
                 that writes down every call

``Links``        links that are nowhere on the disk: what lists folders shows
                 them, and every question where one leads is written down

``check_source`` runs any row source through the contract in the text of
``console_ui/widgets_files.py``. The rest are the helpers the test files use to
read a composed frame and to send keys.
"""
import os
import stat
import time
from types import SimpleNamespace
from unittest import mock

from console_ui.filesource import LocalDirSource
from console_ui.widgets_files import DIR, PARENT, PENDING, compile_mask

MT = 1700000000


class Links(object):
    """``{path of a link: "dir" or "file"}``, made up: ``scandir`` lists each
    in its folder beside what is there, ``os.lstat`` says that it is a link.
    Whoever asks the system where one leads gets that kind, and the path is
    added to ``asked``. ``start(test)`` until the end of the test."""

    def __init__(self, links):
        self.links = {os.path.normcase(path): (path, kind) for path, kind in links.items()}
        self.asked = []
        self.real = {name: getattr(os, name) for name in ("stat", "lstat", "scandir")}

    def start(self, test):
        for name in ("stat", "lstat", "scandir"):
            patch = mock.patch.object(os, name, getattr(self, name))
            patch.start()
            test.addCleanup(patch.stop)
        patch = mock.patch.object(LocalDirSource, "_scandir", staticmethod(self.scandir))
        patch.start()
        test.addCleanup(patch.stop)
        for name in ("isdir", "isfile", "exists"):
            patch = mock.patch.object(os.path, name, self._test(name, getattr(os.path, name)))
            patch.start()
            test.addCleanup(patch.stop)
        return self

    def _kind(self, path):
        """The kind behind the link ``path``, None for another path. A question."""
        found = self.links.get(os.path.normcase(os.fspath(path))) \
            if isinstance(path, (str, os.PathLike)) else None
        if found is not None:
            self.asked.append(found[0])
        return found and found[1]

    def _test(self, name, real):
        def test(path):
            kind = self._kind(path)
            return real(path) if kind is None else name == "exists" or name[2:] == kind
        return test

    @staticmethod
    def info(mode):
        return SimpleNamespace(st_mode=mode, st_size=1, st_mtime=MT, st_mtime_ns=MT * 10 ** 9,
                               st_ino=0, st_dev=0, st_file_attributes=0, st_reparse_tag=0)

    def stat(self, path, *args, **kw):
        kind = self._kind(path)
        return self.real["stat"](path, *args, **kw) if kind is None else \
            self.info(stat.S_IFDIR if kind == "dir" else stat.S_IFREG)

    def lstat(self, path, *args, **kw):
        if isinstance(path, str) and os.path.normcase(path) in self.links:
            return self.info(stat.S_IFLNK)
        return self.real["lstat"](path, *args, **kw)

    def scandir(self, path="."):
        found = []
        if self._kind(path) is None:
            with self.real["scandir"](path) as entries:
                found = [e for e in entries if os.path.normcase(e.path) not in self.links]
        here = os.path.normcase(os.path.abspath(path))
        return _Entries(found + [_LinkEntry(self, at) for key, (at, _k) in self.links.items()
                                 if os.path.dirname(key) == here])


class _Entries(object):
    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self.entries)

    def close(self):
        pass


class _LinkEntry(object):
    def __init__(self, links, path):
        self.links, self.path, self.name = links, path, os.path.basename(path)

    def stat(self, follow_symlinks=True):
        return self.links.stat(self.path) if follow_symlinks else self.links.info(stat.S_IFLNK)

    def is_symlink(self):
        return True

    def is_dir(self, follow_symlinks=True):
        return follow_symlinks and self.links._kind(self.path) == "dir"


class BigSource(object):
    """``n`` rows without a list behind them: row j is ``item%07d`` (a
    directory when j % 100 == 0, else ``.txt``). ``sort`` only knows "name"
    ascending and descending; ``reads`` holds every index ``row`` was asked."""

    def __init__(self, n=1000000):
        self.n = n
        self.rev = False
        self.epoch = 0
        self.gen = 0
        self.reads = []
        self.wants = []
        self.sorts = []
        self.total_size = n * 10

    def count(self):
        return self.n

    def _j(self, i):
        return self.n - 1 - i if self.rev else i

    @staticmethod
    def name(j):
        return "item%07d%s" % (j, "" if j % 100 == 0 else ".txt")

    def row(self, i):
        self.reads.append(i)
        j = self._j(i)
        isdir = j % 100 == 0
        return (self.name(j), None if isdir else j * 10, 1700000000 + j,
                0o755 if j % 7 == 0 else 0o644, DIR if isdir else 0)

    def want(self, first, n):
        self.wants.append((first, n))

    def sort(self, key, descending, dirs_first):
        self.sorts.append((key, descending, dirs_first))
        if self.rev != bool(descending):
            self.rev = bool(descending)
            self.epoch += 1
            self.gen += 1

    def index_of(self, name):
        try:
            j = int(name[4:11])
        except ValueError:
            return None
        if not 0 <= j < self.n or self.name(j) != name:
            return None
        return self.n - 1 - j if self.rev else j

    def find_prefix(self, prefix, start, forward=True):
        q = prefix.lower()
        start = max(0, min(start, self.n - 1))
        lo, hi = 0, self.n
        while lo < hi:                  # first j whose name is >= prefix
            mid = (lo + hi) // 2
            if self.name(mid) < q:
                lo = mid + 1
            else:
                hi = mid
        j0 = lo
        lo, hi = j0, self.n
        while lo < hi:                  # first j past the prefix
            mid = (lo + hi) // 2
            if self.name(mid).startswith(q) or self.name(mid) < q:
                lo = mid + 1
            else:
                hi = mid
        j1 = lo
        if j0 >= j1:
            return None
        if self.rev:
            i_lo, i_hi = self.n - j1, self.n - 1 - j0
        else:
            i_lo, i_hi = j0, j1 - 1
        if forward:
            return max(start, i_lo) if start <= i_hi else i_lo
        return min(start, i_hi) if start >= i_lo else i_hi


class ListSource(object):
    """Rows in a list, ``data``, in the order of the contract."""

    def __init__(self, rows):
        self.data = list(rows)
        self.orig = list(rows)
        self.epoch = 0
        self.gen = 0
        self.key, self.desc, self.dirs_first = "unsorted", False, True
        self.wants = []
        self.pending = None
        self.refreshes = 0

    def count(self):
        return len(self.data)

    def row(self, i):
        return self.data[i]

    def rows(self, lo, hi):
        return self.data[lo:hi]

    def want(self, first, n):
        self.wants.append((first, n))

    def value(self, r):
        """What a sort key other than name, ext and unsorted stands for."""
        return r[{"size": 1, "mtime": 2}[self.key]]

    def _key(self, r):
        name = (r[0].lower(), r[0])
        if self.key == "name":
            return name
        if self.key == "ext":
            return (ext(r[0]),) + name
        v = self.value(r)
        return (v is not None, v or 0) + name

    def _order(self):
        self.data = arrange(self.orig, None if self.key == "unsorted" else self._key,
                            self.desc, self.dirs_first)

    def sort(self, key, descending=False, dirs_first=True):
        if (key, descending, dirs_first) == (self.key, self.desc, self.dirs_first):
            return
        self.key, self.desc, self.dirs_first = key, descending, dirs_first
        self._order()
        self.epoch += 1
        self.gen += 1

    def replace(self, rows):
        """The directory changed on disk: shown after ``refresh()``."""
        self.pending = list(rows)

    def refresh(self):
        self.refreshes += 1
        if self.pending is not None:
            self.orig, self.pending = self.pending, None
        self._order()
        self.epoch += 1
        self.gen += 1

    def index_of(self, name):
        for i, r in enumerate(self.data):
            if r[0] == name:
                return i
        return None

    def names_matching(self, mask):
        pred = compile_mask(mask)
        return [r[0] for r in self.data if r[0] != ".." and pred(r[0])]


def ext(name):
    dot = name.rfind(".")
    return name[dot + 1:].lower() if dot > 0 else ""


def arrange(rows, key, descending, dirs_first):
    """``rows`` in the order of the contract; ``key`` None is "unsorted"."""
    out = [r for r in rows if (r[4] or 0) & PARENT]
    rest = [r for r in rows if not (r[4] or 0) & PARENT]
    groups = [rest]
    if dirs_first:
        groups = [[r for r in rest if (r[4] or 0) & DIR],
                  [r for r in rest if not (r[4] or 0) & DIR]]
    for g in groups:
        if key is not None:
            g.sort(key=key)
        out += g[::-1] if descending else g
    return out


class LateSource(ListSource):
    """Every request only goes into ``queue``; ``poll(n)`` carries out the
    first n of them, and only there do rows and answers change."""

    def __init__(self, rows):
        ListSource.__init__(self, rows)
        self.queue = []
        self.here = set()               # indices of the loaded rows
        self.known = {}                 # question -> answer
        self.last = (self.key, self.desc, self.dirs_first)

    def _later(self, *job):
        if job not in self.queue:
            self.queue.append(job)

    def poll(self, n=None):
        jobs = self.queue[:n]
        del self.queue[:n]
        for job in jobs:
            what, args = job[0], job[1:]
            if what == "want":
                self.here.update(range(args[0], min(len(self.data), args[0] + args[1])))
                self.gen += 1
            elif what in ("sort", "refresh"):
                ep = self.epoch
                getattr(ListSource, what)(self, *args)
                if self.epoch != ep:
                    self.here.clear()
                    self.known.clear()
            else:
                self.known[job] = getattr(self, "_" + what)(*args)
                self.gen += 1
        return bool(jobs)

    @property
    def loading(self):
        return ("refresh",) in self.queue

    def row(self, i):
        return self.data[i] if i in self.here or self.data[i][0] == ".." else None

    def rows(self, lo, hi):
        return [self.row(i) for i in range(lo, hi)]

    def want(self, first, n):
        self.wants.append((first, n))
        self._later("want", first, n)

    def sort(self, key, descending=False, dirs_first=True):
        if (key, descending, dirs_first) != self.last:
            self.last = (key, descending, dirs_first)
            self._later("sort", key, descending, dirs_first)

    def refresh(self):
        self._later("refresh")

    def _ask(self, *question):
        if question not in self.known:
            self._later(*question)
            return PENDING
        return self.known[question]

    def index_of(self, name):
        i = ListSource.index_of(self, name)
        return i if i is not None and self.row(i) is not None else self._ask("index", name)

    def _index(self, name):
        return ListSource.index_of(self, name)

    def find_prefix(self, prefix, start, forward=True):
        return self._ask("prefix", prefix.lower(), start, forward)

    def _prefix(self, q, start, forward):
        return nearest([r[0] for r in self.data], q, start, forward)

    def names_matching(self, mask):
        return self._ask("names", mask)

    def _names(self, mask):
        return ListSource.names_matching(self, mask)


def nearest(names, prefix, start, forward):
    """``find_prefix`` as the contract has it, over a list of names."""
    n = len(names)
    start = max(0, min(start, n - 1))
    for k in range(n):
        i = (start + (k if forward else -k)) % n
        if names[i] != ".." and names[i].lower().startswith(prefix.lower()):
            return i
    return None


class PlainSource(object):
    """The least a source must have: ``count`` and ``row``."""

    def __init__(self, rows):
        self.data = list(rows)
        self.reads = []

    def count(self):
        return len(self.data)

    def row(self, i):
        self.reads.append(i)
        return self.data[i]


class StaticSource(PlainSource):
    """Sorts, and has neither ``epoch`` nor ``gen`` to tell (against the
    contract; a list must act on the right file all the same)."""

    def sort(self, key, descending, dirs_first):
        src = ListSource(self.data)
        src.sort(key, descending, dirs_first)
        self.data = src.data


class AsyncSource(object):
    """Rows that arrive by window: ``row`` answers None until ``deliver``
    has put the row in; ``want`` only records the window."""

    def __init__(self, n):
        self.n = n
        self.have = {}
        self.gen = 0
        self.epoch = 0
        self.wants = []
        self.later = {}                 # name -> index_of answer, PENDING by default
        self.index_answers = {}

    def count(self):
        return self.n

    def row(self, i):
        return self.have.get(i)

    def want(self, first, n):
        self.wants.append((first, n))

    @staticmethod
    def name(i):
        return "n%06d" % i

    def deliver(self, first, n, stats=True):
        for i in range(first, min(self.n, first + n)):
            if stats:
                self.have[i] = (self.name(i), 100 + i, 1700000000 + i, 0o644, 0)
            else:
                self.have[i] = (self.name(i), None, None, None, 0)
        self.gen += 1

    def index_of(self, name):
        return self.index_answers.get(name, PENDING)


class BatchSource(ListSource):
    """Extra columns and a sort key by one of them. ``calls`` holds every call
    that reads rows or cells, ``sorts`` every order asked for."""

    COLUMNS = (("owner", "Owner", 8, "text", None), ("links", "Links", 5, "number"),
               ("disk", "On disk", 9, "size", None), ("ctime", "Made", None, "time", "ctime"))

    def __init__(self, rows):
        ListSource.__init__(self, rows)
        self.calls = []
        self.sorts = []
        self.cells = {}                 # (name, column) -> value

    def row(self, i):
        self.calls.append(("row", i))
        return self.data[i]

    def rows(self, lo, hi):
        self.calls.append(("rows", lo, hi))
        return self.data[lo:hi]

    def columns(self):
        self.calls.append(("columns",))
        return self.COLUMNS

    def cell(self, i, column):
        self.calls.append(("cell", i, column))
        if column not in [c[0] for c in self.COLUMNS]:
            return ""
        return self.cells.get((self.data[i][0], column))

    def sort_keys(self):
        return ["name", "ctime"]

    def value(self, r):
        return self.cells.get((r[0], self.key))

    def sort(self, key, descending=False, dirs_first=True):
        self.sorts.append((key, descending, dirs_first))
        ListSource.sort(self, key, descending, dirs_first)


# ---- the contract -------------------------------------------------------
def check_source(test, source, limit=30.0):
    """Hold ``source`` against the row-source contract in the text of
    ``console_ui/widgets_files.py``; ``test`` is the ``TestCase``. It may be
    empty, but nothing else may change it meanwhile, and it is left in another
    order. What it answers later has to come within ``limit`` seconds by
    calling its ``poll()``. Not checked: that a failed read keeps the rows, and
    that nothing changes outside ``poll()``."""
    eq, ok = test.assertEqual, test.assertTrue
    end = time.monotonic() + limit

    def has(name):
        return callable(getattr(source, name, None))

    def until(done, what):
        while not done():
            ok(time.monotonic() < end, "never came: %s" % (what,))
            if not (has("poll") and source.poll()):
                time.sleep(0.001)

    def ask(f, *args):
        v = f(*args)
        while v is PENDING:
            gen = source.gen
            until(lambda: source.gen != gen, "gen after PENDING")
            v = f(*args)
        return v

    def count():
        c = getattr(source, "count", None)
        return len(source) if c is None else c() if callable(c) else c

    def listing():
        until(lambda: not getattr(source, "loading", False), "the end of loading")
        epoch, gen = getattr(source, "epoch", None), getattr(source, "gen", None)
        n = count()
        out = [None] * n
        while None in out:
            if has("want"):
                source.want(0, n)
            got = [source.row(i) for i in range(n)]
            for i, r in enumerate(got):
                ok(r is not None or out[i] is None, "row %d was loaded and is not now" % i)
            out = got
            if None in out:
                gen = source.gen
                until(lambda: source.gen != gen, "rows")
        eq(getattr(source, "epoch", None), epoch, "epoch moved while nothing was asked")
        return [tuple(r) + (None,) * (5 - len(r)) for r in out]

    def order(key, desc, dirs, unsorted):
        if key == "unsorted":
            return arrange(unsorted, None, desc, dirs)
        at = {"size": 1, "mtime": 2}.get(key)

        def by(r):
            name = (r[0].lower(), r[0])
            if at is None:
                return name if key == "name" else (ext(r[0]),) + name
            return (r[at] is not None, r[at] or 0) + name
        return arrange(unsorted, by, desc, dirs)

    # what changes says so
    late = [m for m in ("want", "poll", "sort", "refresh") if has(m)]
    if late:
        for name in ("epoch", "gen"):
            ok(getattr(source, name, None) is not None, "no %s, but %s" % (name, late))

    # rows
    rows = listing()
    n = len(rows)
    names = [r[0] for r in rows]
    eq(len(set(names)), n, "two rows of one name")
    for i, (name, size, mtime, mode, flags) in enumerate(rows):
        ok(isinstance(name, str) and name, name)
        ok(size is None or isinstance(size, int), (name, size))
        ok(mtime is None or isinstance(mtime, (int, float)), (name, mtime))
        ok(mode is None or isinstance(mode, int), (name, mode))
        ok(flags is None or isinstance(flags, int), (name, flags))
        eq(bool((flags or 0) & PARENT), name == "..", name)
        ok(name != ".." or i == 0, "'..' is row %d" % i)
    if has("rows"):
        for lo, hi in ((0, n), (0, 0), (n, n), (n // 3, n // 2), (max(0, n - 2), n)):
            got = [tuple(r) + (None,) * (5 - len(r)) for r in source.rows(lo, hi)]
            eq(got, rows[lo:hi], (lo, hi))

    # answers by name
    real = [x for x in names if x != ".."]
    if has("index_of"):
        for i, name in enumerate(names):
            eq(ask(source.index_of, name), i, name)
        eq(ask(source.index_of, "no such name \x01"), None)
        if ".." not in names:
            eq(ask(source.index_of, ".."), None)
    if has("find_prefix"):
        for q in {x[:k] for x in names[:20] for k in (1, 2, len(x))} | {"no such \x01", "."}:
            for start in {-3, 0, 1, n // 2, n - 1, n, n + 5}:
                for forward in (True, False):
                    for q2 in (q, q.upper()):
                        if q2.lower() == q.lower():
                            eq(ask(source.find_prefix, q2, start, forward),
                               nearest(names, q2, start, forward), (q2, start, forward))
        eq(ask(source.find_prefix, "no such \x01", 0), None)
    if has("names_matching"):
        for mask in ("*", "*.*", "*.txt", "?*|*.txt", "[a-f]*", "nothing-has-this"):
            pred = compile_mask(mask)
            eq(sorted(ask(source.names_matching, mask)), sorted(filter(pred, real)), mask)
        eq(len(list(ask(source.names_matching, "*"))), len(real))

    # totals
    if has("totals") and source.totals() is not None:
        dirs = sum(1 for r in rows if (r[4] or 0) & DIR and r[0] != "..")
        want = (len(real) - dirs, dirs,
                sum(r[1] or 0 for r in rows if r[0] != ".." and not (r[4] or 0) & DIR))
        for got, exp in zip(source.totals(), want):
            ok(got is None or got == exp, (source.totals(), want))
        size = getattr(source, "total_size", None)
        ok(size is None or size == want[2], (size, want))

    # extra columns
    if has("columns") and has("cell"):
        cols = source.columns()
        ok(isinstance(cols, (list, tuple)))
        keys = [c[0] for c in cols]
        eq(len(set(keys)), len(keys))
        for c in cols:
            c = tuple(c) + (None,) * (5 - len(c))
            ok(c[0] not in ("name", "size", "date", "time", "mode"), c)
            ok(c[3] in (None, "text", "number", "size", "time"), c)
            if c[4] is not None and has("sort_keys"):
                ok(c[4] in source.sort_keys(), c)
            for i in range(min(n, 50)):
                v = source.cell(i, c[0]) if names[i] != ".." else ""
                ok(v is None or v == "" or isinstance(
                    v, str if c[3] in (None, "text") else (int, float)), (names[i], c[0], v))
        if n:
            eq(source.cell(n - 1, "no such column"), "")

    # orders
    if has("sort"):
        def sort(*want):
            """To another order than the one in effect."""
            epoch, gen = source.epoch, source.gen
            source.sort(*want)
            until(lambda: source.epoch != epoch, "epoch after sort%r" % (want,))
            ok(source.gen != gen, "epoch moved and gen did not")
            return listing()

        declared = source.sort_keys() if has("sort_keys") else ("name", "ext", "mtime", "size",
                                                                "unsorted")
        ok(isinstance(declared, (list, tuple)))
        now = None
        source.sort("name", False, True)            # it may be in this order already
        until(lambda: [r[0] for r in listing()] == [r[0] for r in order(
            "name", False, True, rows)], "the order by name")
        now = ("name", False, True)
        base = rows
        if "unsorted" in declared:
            base = sort("unsorted", False, False)
            now = ("unsorted", False, False)
        for key in declared:
            for dirs in (True, False):
                up = None
                for desc in (False, True):
                    want = (key, desc, dirs)
                    got = listing() if want == now else sort(*want)
                    now = want
                    eq(sorted(map(repr, got)), sorted(map(repr, rows)), want)
                    if key in ("name", "ext", "mtime", "size", "unsorted"):
                        eq([r[0] for r in got], [r[0] for r in order(key, desc, dirs, base)], want)
                    elif up is None:
                        up = got
                    else:                           # turned round inside the groups
                        eq([r[0] for r in got], [r[0] for r in arrange(up, None, True, dirs)],
                           want)
                    if has("index_of") and n:
                        eq(ask(source.index_of, got[-1][0]), n - 1, want)
                    epoch = source.epoch
                    source.sort(*want)              # the order in effect
                    if has("poll"):
                        for _ in range(3):
                            source.poll()
                    eq(source.epoch, epoch, "sort%r twice moved epoch" % (want,))
        rows = got

    # reading again
    if has("refresh"):
        source.refresh()
        got = listing()
        eq([r[0] for r in got], [r[0] for r in rows], "refresh changed the order")


# ---- helpers ------------------------------------------------------------
def draw(app):
    app._compose(app.screen)
    return app.screen


def row_text(scr, y, x0=0, w=None):
    w = scr.cols - x0 if w is None else w
    i = y * scr.cols + x0
    return "".join(scr.ch[i:i + w])


def cell(scr, x, y):
    i = y * scr.cols + x
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def find_row(scr, text, y0=0, y1=None):
    for y in range(y0, scr.rows if y1 is None else y1):
        if text in row_text(scr, y):
            return y
    return None


def files(n=40, parent=True):
    rows = [("..", None, None, None, PARENT)] if parent else []
    rows += [("dir%02d" % i, None, MT + i, 0o755, DIR) for i in range(3)]
    rows += [("f%02d.txt" % i, (i * 37) % 101, MT + i * 3600, 0o644, 0) for i in range(n)]
    return rows


def sorted_source(n=40):
    src = ListSource(files(n))
    src.sort("name", False, True)
    return src


def key(app, *keys):
    for k in keys:
        app._dispatch(k)
