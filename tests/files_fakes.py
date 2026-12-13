"""
files_fakes.py -- row sources for the FileList / FilePanels tests and the
draw benchmark (``tests/bench/bench_files.py``). Not a test module.

``BigSource``    a million virtual rows, named by index, sorted by name, that
                 counts every ``row(i)`` call
``ListSource``   rows in a list, really sorted, with ``index_of`` and
                 ``names_matching``
``AsyncSource``  rows that arrive in windows after ``want``: names first,
                 sizes and times later

and the helpers both test files use to read a composed frame and to send keys.
"""
import fnmatch

from console_ui.widgets_files import DIR, PARENT, PENDING

MT = 1700000000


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

    def find_prefix(self, prefix, start, forward):
        q = prefix.lower()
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
    """Rows in a list. ``sort`` sorts them (the ".." row stays first,
    directories first when asked); ``epoch`` moves on every re-order."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.orig = list(rows)
        self.epoch = 0
        self.gen = 0
        self.key, self.desc, self.dirs_first = "unsorted", False, True
        self.wants = []
        self.pending = None
        self.refreshes = 0

    def count(self):
        return len(self.rows)

    def row(self, i):
        return self.rows[i]

    def want(self, first, n):
        self.wants.append((first, n))

    def _key(self, r):
        name, size, mtime = r[0], r[1], r[2]
        k = self.key
        if k == "size":
            return (-1 if size is None else size, name.lower())
        if k == "mtime":
            return (mtime or 0, name.lower())
        if k == "ext":
            dot = name.rfind(".")
            return (name[dot:].lower() if dot > 0 else "", name.lower())
        return (name.lower(),)

    def _order(self):
        rows = list(self.orig)
        if self.key != "unsorted":
            rows.sort(key=self._key, reverse=self.desc)
        if self.dirs_first:
            rows.sort(key=lambda r: not (r[4] or 0) & (DIR | PARENT))
        rows.sort(key=lambda r: not (r[4] or 0) & PARENT)
        self.rows = rows

    def sort(self, key, descending, dirs_first):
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
        for i, r in enumerate(self.rows):
            if r[0] == name:
                return i
        return None

    def names_matching(self, mask):
        # the tests use plain fnmatch masks here (the widget's own parser
        # is tested through the scan fallback of a source without this)
        return [r[0] for r in self.rows if fnmatch.fnmatch(r[0], mask)]


class PlainSource(object):
    """The least a source must have: ``count`` and ``row``."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.reads = []

    def count(self):
        return len(self.rows)

    def row(self, i):
        self.reads.append(i)
        return self.rows[i]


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
