"""
datagrid.py: the data grid page, a million rows and a live market.

Two tabs:

* **Million rows.** A ``DataTable`` over a row source of one million rows
  that exist only while they are on screen (``MillionRows``). Every column
  sorts (``S`` or a click on its title) and the filter box searches all of
  them, both without building the rows: the values are arithmetic on the row
  number (see the class), so a sort is an index formula and a filter a scan
  of numbers, run in a worker thread while a spinner turns. LOAD is heat
  coloured through a column ``role`` callable, TREND is a sparkline cell (a
  ``fmt`` callable returning eighth blocks), BYTES has three value views
  (``V``). The segmented control switches what the selection marks: the
  row, one cell, or a column. The selected row drives the chart beside the
  table.
* **Live market.** Made-up quotes (``Sim.market``) that move every half
  second. The table keeps its sort and its selection through the updates;
  prices flash green or red for one tick; the selected row's history is the
  chart. Check rows in the Compare list and the chart shows those instead,
  each as percent change, so prices of any size share one scale.

State that outlives a remount: the tab, the filter text, the selection
mode, the sort, the selected row of each table, the checked symbols and the
market itself (``self.state``).
"""
import bisect
import math

from console_ui import i18n
from console_ui.widgets import CheckTable, DataTable, Toggle
from console_ui.widgets_tree import TreeTable
from console_ui.widgets_data import KeyValue, LineChart
from console_ui.widgets_ext import SearchInput, Spinner
from console_ui.widgets_layout import Flex, Grid, Segmented, Tabs

from demo import nav
from demo.kit import sim as _sim
from demo.kit.color import gradient, readable
from demo.kit.page import DemoPage
from demo.kit.widgets import Line, focus
from demo.registry import PageInfo

__all__ = ["DatagridPage", "MillionRows", "spark", "PAGE"]

#: The eight levels of a sparkline cell, lowest first.
BLOCKS = "▁▂▃▄▅▆▇█"
#: What the selection marks, in the order of the segmented control.
SELECT = ("row", "cell", "column")
#: Seconds the filter waits after the last key before it runs.
FILTER_DELAY = 0.25
#: Seconds between two market updates.
MARKET_STEP = 0.5


def spark(values, width):
    """``values`` as ``width`` eighth-block glyphs, scaled from their own
    lowest to their highest (a flat series is the middle block). The
    tables call this for every row on screen in every frame: the answer is
    kept per (values, width)."""
    key = (values if type(values) is tuple else tuple(values), width)
    got = _SPARKS.get(key)
    if got is None:
        if len(_SPARKS) >= 4096:
            _SPARKS.clear()
        got = _SPARKS[key] = _spark(key[0], width)
    return got


_SPARKS = {}


def _spark(values, width):
    vals = [float(v) for v in values]
    n = len(vals)
    if not n or width <= 0:
        return ""
    if n > width:
        vals = [sum(vals[i * n // width:max(i * n // width + 1, (i + 1) * n // width)])
                / max(1, max(i * n // width + 1, (i + 1) * n // width) - i * n // width)
                for i in range(width)]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return BLOCKS[3] * len(vals)
    span = hi - lo
    return "".join(BLOCKS[min(7, max(0, int(round((v - lo) / span * 7))))] for v in vals)


def _human(n):
    """Bytes as ``"95.4 MB"``."""
    n = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1000.0
    return "%.1f GB" % n


def _volume(n):
    """A share volume as ``"12.3M"``."""
    n = float(n)
    if n >= 1e6:
        return "%.1fM" % (n / 1e6)
    if n >= 1e3:
        return "%.0fk" % (n / 1e3)
    return "%d" % n


# --------------------------------------------------------------------------- #
class _Periodic:
    """The ids below ``count`` whose remainder modulo ``period`` is in
    ``offsets``: a sequence with ``len`` and ``[i]`` in constant time."""

    def __init__(self, offsets, period, count):
        self.offsets, self.period, self.count = sorted(offsets), period, count
        full, rest = divmod(count, period)
        self._len = full * len(self.offsets) + sum(1 for o in self.offsets if o < rest)

    def __len__(self):
        return self._len

    def __getitem__(self, i):
        if i < 0:
            i += self._len
        if not 0 <= i < self._len:
            raise IndexError(i)
        q, r = divmod(i, len(self.offsets))
        return q * self.period + self.offsets[r]

    def __iter__(self):
        return (self[i] for i in range(self._len))


class MillionRows:
    """A row source of ``count`` made-up sensor rows that are never stored.

    Row ``i`` is ``(id, name, site, load, history, change, bytes)``:

    * ``name`` is ``KINDS[i % 5] + "-%06d" % i`` and ``site`` is
      ``SITES[i % 7]``, so a filter word that names a kind or a site matches
      a periodic set of ids, counted in constant time;
    * ``load``, ``change`` and ``bytes`` are monotonic in an affine
      permutation of ``i`` (``(a * i + b) % count``), so sorting by them is
      the inverse permutation, again constant time per row;
    * ``history`` is 24 points of a walk from ``load - change`` to ``load``,
      drawn from a generator seeded with the row id: the same row always
      looks the same. Sorting TREND sorts by its last point, the load.

    ``sort(col, descending)`` and ``filter(query)`` are what ``DataTable``
    calls. ``compute(query)`` is the slow part of a filter, safe to run in
    a worker thread; ``filter`` uses its result when it is in ``ready``.
    ``asked`` counts the rows built, to show how few that is."""

    KINDS = ("pump", "valve", "fan", "meter", "relay")
    SITES = ("ams", "fra", "lon", "nyc", "sfo", "sgp", "syd")
    #: (multiplier, offset) of the permutations behind load, change, bytes
    PERMS = ((387403, 120941), (618033, 7777), (271829, 314159))
    HISTORY = 24

    def __init__(self, count=1000000, seed=_sim.SEED):
        self.count = int(count)
        self.seed = seed
        self.asked = 0
        self.sort_col, self.descending = -1, False
        self.query = None
        self.ready = {}                 # query -> ascending ids (compute())
        self._ids = None                # the filtered ids in the current order
        self._cache = {}
        # Each multiplier is moved up to the next one coprime to ``count``,
        # so every count gives true permutations.
        self.perms = []
        for a, b in self.PERMS:
            while math.gcd(a, self.count) != 1:
                a += 1
            self.perms.append((a, b))
        self._inv = [pow(a, -1, self.count) for a, _b in self.perms]
        self._groups = {1: self._group_table(self.KINDS), 2: self._group_table(self.SITES)}

    # ---- values ------------------------------------------------------------
    def _perm(self, k, i):
        a, b = self.perms[k]
        return (a * i + b) % self.count

    def _unperm(self, k, v):
        _a, b = self.perms[k]
        return (self._inv[k] * (v - b)) % self.count

    def load(self, i):
        return self._perm(0, i) * 100.0 / self.count

    def change(self, i):
        return self._perm(1, i) * 50.0 / self.count - 25.0

    def nbytes(self, i):
        return self._perm(2, i) * 99 + 512

    def name(self, i):
        return "%s-%06d" % (self.KINDS[i % 5], i)

    def site(self, i):
        return self.SITES[i % 7]

    def history(self, i):
        """24 points ending at the row's load, starting ``change`` lower.

        The generator is ``Sim(seed).rng("datagrid", i)``, from one ``Sim``
        kept for the source, and its ``uniform(-6, 6)`` is written out
        (``-6 + 12 * random()``, what ``uniform`` computes), so a row keeps
        the history it always had."""
        sim = self.__dict__.get("_sim")
        if sim is None or sim.seed != self.seed:
            sim = self._sim = _sim.Sim(self.seed)
        draw = sim.rng("datagrid", i).random
        end = self.load(i)
        start = max(0.0, min(100.0, end - self.change(i)))
        rise = end - start
        shape = self._shape()
        out, wobble = [], 0.0
        for f, bend in shape:
            wobble = wobble * 0.6 + (-6.0 + 12.0 * draw())
            v = start + rise * f + wobble * bend
            out.append(round(0.0 if v < 0.0 else 100.0 if v > 100.0 else v, 2))
        out[-1] = round(end, 2)
        return tuple(out)

    def _shape(self):
        """``[(f, sin(pi * f))]`` for the ``HISTORY`` points, f from 0 to 1."""
        n = self.HISTORY
        got = self.__dict__.get("_shape_of")
        if got is None or got[0] != n:
            got = self._shape_of = (n, [(k / (n - 1), math.sin(math.pi * (k / (n - 1))))
                                        for k in range(n)])
        return got[1]

    def make(self, i):
        """Row ``i``, built (and kept for a while)."""
        row = self._cache.get(i)
        if row is None:
            self.asked += 1
            row = (i, self.name(i), self.site(i), self.load(i), self.history(i),
                   self.change(i), self.nbytes(i))
            if len(self._cache) > 512:
                self._cache.clear()
            self._cache[i] = row
        return row

    # ---- order -------------------------------------------------------------
    def _group_table(self, words):
        """For a column whose value is ``words[i % m]``: the residues in
        alphabetical order with the first sorted position of each."""
        m = len(words)
        order = sorted(range(m), key=lambda r: words[r])
        starts, at = [], 0
        for r in order:
            starts.append(at)
            at += len(range(r, self.count, m))
        return m, order, starts

    def key(self, col):
        """The sort key of column ``col`` as a function of the id."""
        if col in (1, 2):
            m, order, _starts = self._groups[col]
            rank = {r: k for k, r in enumerate(order)}
            return lambda i: (rank[i % m], i)
        if col in (3, 4):
            return lambda i: self._perm(0, i)
        if col == 5:
            return lambda i: self._perm(1, i)
        if col == 6:
            return lambda i: self._perm(2, i)
        return lambda i: i

    def _nth(self, k):
        """The id at sorted position ``k`` of the whole, unfiltered set."""
        if self.descending:
            k = self.count - 1 - k
        col = self.sort_col
        if col in (1, 2):
            m, order, starts = self._groups[col]
            g = bisect.bisect_right(starts, k) - 1
            return order[g] + m * (k - starts[g])
        if col in (3, 4):
            return self._unperm(0, k)
        if col == 5:
            return self._unperm(1, k)
        if col == 6:
            return self._unperm(2, k)
        return k

    # ---- the row-source protocol ------------------------------------------
    def __len__(self):
        return self.count if self._ids is None else len(self._ids)

    def row(self, k):
        return self.make(self._nth(k) if self._ids is None else self._ids[k])

    def sort(self, col, descending):
        self.sort_col, self.descending = col, bool(descending)
        self._order()

    def filter(self, query):
        query = (query or "").strip().lower() or None
        self.query = query
        if query is not None and query not in self.ready:
            self.ready[query] = self.compute(query)
        self._order()

    def _order(self):
        if self.query is None:
            self._ids = None
            return
        ids = self.ready[self.query]
        if self.sort_col <= 0:
            self._ids = ids if not self.descending else _Reversed(ids)
        else:
            self._ids = sorted(ids, key=self.key(self.sort_col), reverse=self.descending)

    def compute(self, query):
        """The ids (ascending) whose name or site contains ``query``."""
        q = (query or "").strip().lower()
        if not q:
            return range(self.count)
        if not any(c.isdigit() for c in q):
            kinds = {k for k, w in enumerate(self.KINDS) if q in w + "-"}
            sites = {s for s, w in enumerate(self.SITES) if q in w}
            offsets = [o for o in range(35) if o % 5 in kinds or o % 7 in sites]
            return _Periodic(offsets, 35, self.count)
        if q.isdigit():
            return [i for i in range(self.count) if q in "%06d" % i]
        name, site = self.name, self.site
        return [i for i in range(self.count) if q in name(i) or q in site(i)]


class _Reversed:
    """A sequence read backwards, without a copy."""

    def __init__(self, seq):
        self.seq = seq

    def __len__(self):
        return len(self.seq)

    def __getitem__(self, i):
        return self.seq[len(self.seq) - 1 - i]


# --------------------------------------------------------------------------- #
class DatagridPage(DemoPage):
    """Two tabs of tables and charts; see the module text."""

    title = "@demo.datagrid.title"
    help = "@demo.datagrid.help"
    min_size = (60, 18)
    tick_interval = 0.1

    app = None
    tabs = table = search = spinner = status = chart = kv = side = None
    tree_table = None
    market_table = compare = market_chart = live = market_status = None

    # ---- state --------------------------------------------------------------
    @property
    def source(self):
        src = self.state.get("source")
        if src is None:
            src = self.state["source"] = MillionRows()
        return src

    def market(self, app):
        m = self.state.get("market")
        if m is None:
            data = _sim.for_app(app)
            m = self.state["market"] = data.market("datagrid", n=16, history=48)
            self.state["pulse"] = data.pulse(MARKET_STEP)
            self.state["prev"] = {q.symbol: q.price for q in m.rows}
            self.state["moved"] = {}
            self.state["ticks"] = 0
        return m

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.heat_for(app)
        million = self._million(app, t)
        live = self._live(app, t)
        self.tabs = Tabs(0, 0, 60, 18, pages=[(t("demo.datagrid.tab.million"), [million]),
                                              (t("demo.datagrid.tab.market"), [live]),
                                              (t("demo.datagrid.tab.tree"), [self._tree(t)])],
                         sel=self.state.get("tab", 0), on_change=self._tab)
        root = Flex(orientation="v", fill=True, children=[self.tabs])
        # Laid out now, not first on the first draw: enter() focuses a table,
        # and the focus ring only holds what a layout has placed.
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        return [root]

    def _million(self, app, t):
        src = self.source
        cols = [
            {"title": t("demo.datagrid.col.id"), "w": 7, "align": "right",
             "fmt": lambda v: "%d" % v},
            {"title": t("demo.datagrid.col.name"), "w": 12},
            {"title": t("demo.datagrid.col.site"), "w": 5},
            {"title": t("demo.datagrid.col.load"), "w": 6, "align": "right",
             "fmt": lambda v: "%.1f" % v, "role": self._heat},
            {"title": t("demo.datagrid.col.trend"), "w": 10,
             "fmt": lambda h: spark(h, 10), "role": lambda h, row: self._sign(row[5])},
            {"title": t("demo.datagrid.col.change"), "w": 7, "align": "right",
             "fmt": lambda v: "%+.1f" % v, "role": lambda v, row: self._sign(v)},
            {"title": t("demo.datagrid.col.bytes"), "w": 10, "align": "right",
             "views": [(t("demo.datagrid.view.bytes"), lambda v: "{:,}".format(v)),
                       (t("demo.datagrid.view.human"), _human),
                       (t("demo.datagrid.view.raw"), lambda v: "%d" % v)]},
        ]
        self.table = DataTable(0, 0, cols, src, w=60, h=10, footer=self._footer,
                               select=SELECT[self.state.get("select", 0)])
        self.table.view_idx = dict(self.state.get("views", {}))
        if src.query:
            self.table.set_filter(src.query)
        if self.state.get("sort") is not None:
            self.table.sort_col, self.table.sort_dir = self.state["sort"]
        self.table.sel = self.state.get("sel", 0)
        self.table.tooltip = t("demo.datagrid.tip.table")
        self.search = SearchInput(0, 0, w=26, value=self.state.get("query", ""),
                                  placeholder=t("demo.datagrid.filter.hint"),
                                  on_change=self._typed, on_submit=self._typed)
        self.search.label = t("demo.datagrid.filter")
        mode = Segmented(0, 0, [t("demo.datagrid.select." + s) for s in SELECT],
                         sel=self.state.get("select", 0), on_change=self._select)
        mode.tooltip = t("demo.datagrid.tip.select")
        self.spinner = Spinner(0, 0, t("demo.datagrid.filtering"))
        self.status = Line(role="textMuted", align="right")
        toolbar = Flex(orientation="h", gap=2, children=[self.search, mode, self.spinner,
                                                         self.status],
                       sizes=[30, "auto", "auto", "1fr"])
        self.kv = KeyValue(0, 0, 26, [("", "")] * 5)
        self.chart = LineChart(0, 0, 26, 8, series=[0, 0])
        self.side = Flex(orientation="v", frame="box", pad=(0, 1), gap=1,
                         title=t("demo.datagrid.side"), children=[self.kv, self.chart],
                         sizes=["auto", "1fr"])
        hint = Line(t("demo.datagrid.keys.million"), role="textMuted")
        beside = [[0, 0, 1, 2], [1, 0], [1, 1], [2, 0, 1, 2]]
        self._show_row()
        return Grid(fill=True, columns=["1fr"], rows=[1, "1fr", 1], gap=(0, 1),
                    children=[toolbar, self.table, self.side, hint],
                    cells=[[0, 0], [1, 0], False, [2, 0]],
                    variants=[(86, 0, {"columns": ["1fr", 30], "cells": beside}),
                              (124, 0, {"columns": ["1fr", 46], "cells": beside})])

    def _tree(self, t):
        """A TreeTable: folders and files with a size column; sort per level."""
        def folder(name, *kids):
            return (name, sum(k[1] for k in kids), "dir", list(kids))
        roots = [folder("src", ("main.py", 1200, "file", []), ("util.py", 340, "file", []),
                        folder("lib", ("a.py", 2000, "file", []), ("b.py", 510, "file", []))),
                 folder("docs", ("readme.md", 700, "file", [])),
                 ("setup.py", 90, "file", [])]
        cols = [{"title": t("demo.datagrid.col.name"), "w": 24},
                {"title": t("demo.datagrid.col.size"), "w": 8, "align": "right"},
                {"title": t("demo.datagrid.col.kind"), "w": 8}]
        self.tree_table = TreeTable(0, 0, 60, 10, cols, roots, children=lambda n: n[3],
                                    cells=lambda n: n[:3])
        self.tree_table.expand(roots[0])
        return Flex(orientation="v", frame="box", title=t("demo.datagrid.tab.tree"),
                    children=[self.tree_table])

    def _live(self, app, t):
        market = self.market(app)
        rows = self._sorted_quotes(market.rows)
        cols = [
            {"title": t("demo.datagrid.col.symbol"), "w": 5, "role": "accent"},
            {"title": t("demo.datagrid.col.price"), "w": 9, "align": "right",
             "fmt": lambda v: "%.2f" % v, "role": self._flash},
            {"title": "%", "w": 7, "align": "right", "fmt": lambda v: "%+.2f" % v,
             "role": lambda v, row: self._sign(v)},
            {"title": t("demo.datagrid.col.trend"), "w": 12,
             "fmt": lambda h: spark(h[-24:], 12), "role": lambda h, row: self._sign(row[4])},
            {"title": t("demo.datagrid.col.volume"), "w": 7, "align": "right",
             "fmt": _volume},
            {"title": t("demo.datagrid.col.company"), "w": 15, "role": "textDim"},
        ]
        self.market_table = DataTable(0, 0, cols, rows, w=60, h=10)
        if self.state.get("msort") is not None:
            self.market_table.sort_col, self.market_table.sort_dir = self.state["msort"]
        self.market_table.sel = self._index_of(rows, self.state.get("symbol"))
        self.market_chart = LineChart(0, 0, 30, 8, series=[0, 0])
        chart_box = Flex(orientation="v", frame="box", pad=(0, 1), children=[self.market_chart],
                         title=t("demo.datagrid.chart"))
        self.chart_box = chart_box
        checked = list(self.state.get("checked", ()))
        self.compare = CheckTable(0, 0, [{"title": t("demo.datagrid.col.symbol"), "w": 5,
                                          "role": "accent"},
                                         {"title": "%", "w": 7, "align": "right",
                                          "fmt": lambda v: "%+.2f" % v,
                                          "role": lambda v, row: self._sign(v)},
                                         {"title": t("demo.datagrid.col.company"), "w": 15,
                                          "role": "textDim"}],
                                  self._compare_rows(market), w=34, h=8,
                                  key=lambda row: row[0], header="border",
                                  footer=lambda table: i18n.t("demo.datagrid.compare",
                                                              n=len(table.values())))
        for idx, row in enumerate(self.compare.rows):
            if row[0] in checked:
                self.compare.toggle(idx)
        self.compare.on_change = self._checked
        self.compare.tooltip = t("demo.datagrid.tip.compare")
        self.live = Toggle(0, 0, on=self.state.get("live", True))
        self.live.tooltip = t("demo.datagrid.tip.live")
        self.market_status = Line(role="textMuted", align="right")
        toolbar = Flex(orientation="h", gap=1,
                       children=[Line(t("demo.datagrid.live"), role="label"), self.live,
                                 self.market_status],
                       sizes=[len(t("demo.datagrid.live")), 6, "1fr"])
        hint = Line(t("demo.datagrid.keys.market"), role="textMuted")
        self._show_market()
        return Grid(fill=True, columns=["1fr", 30], rows=[1, "1fr", "1fr", 1], gap=(0, 1),
                    children=[toolbar, self.market_table, chart_box, self.compare, hint],
                    cells=[[0, 0, 1, 2], [1, 0, 2, 1], [1, 1], [2, 1], [3, 0, 1, 2]],
                    variants=[(90, 0, {"columns": ["1fr", 36]})])

    def enter(self, app):
        nav.push_capture(app, self._capture)
        if self.state.get("tab", 0) == 0:
            focus(app, self.table)
        elif self.state.get("tab", 0) == 2:
            focus(app, self.tree_table)
        else:
            focus(app, self.market_table)

    def leave(self, app):
        nav.pop_capture(app, self._capture)
        self._remember()

    def _remember(self):
        """Copy what the widgets hold into the page state."""
        if self.table is not None:
            self.state["sel"] = self.table.sel
            self.state["views"] = dict(self.table.view_idx)
            if self.table.sort_col >= 0:
                self.state["sort"] = (self.table.sort_col, self.table.sort_dir)
        if self.market_table is not None:
            row = self.market_table.selected_row()
            if row is not None:
                self.state["symbol"] = row[0]
            if self.market_table.sort_col >= 0:
                self.state["msort"] = (self.market_table.sort_col, self.market_table.sort_dir)
            self.state["live"] = self.live.on

    # ---- colours ------------------------------------------------------------
    def heat_for(self, app):
        """Eleven colours from cool to hot in the current theme, each one
        readable on both row grounds of the table (a blend of two roles need
        not be, and in a light theme often is not)."""
        key = app.theme_key
        if self.state.get("heat_theme") != key:
            self.state["heat_theme"] = key
            scale = gradient(["info", "success", "warning", "danger"], 11, app.palette)
            self.state["heat"] = [readable(app.palette, c, ("winBg", "winBg2")) for c in scale]
        return self.state["heat"]

    def _heat(self, value, row):
        heat = self.state.get("heat") or ["text"]
        return heat[max(0, min(len(heat) - 1, int(value / 100.0 * (len(heat) - 1) + 0.5)))]

    @staticmethod
    def _sign(v):
        return "success" if v > 0 else "danger" if v < 0 else "textDim"

    def _flash(self, price, row):
        moved = self.state.get("moved", {}).get(row[0], 0)
        return "success" if moved > 0 else "danger" if moved < 0 else "text"

    # ---- million rows ---------------------------------------------------------
    def _footer(self, table):
        n = len(self.source)
        at = min(table.sel + 1, n)
        if self.source.query:
            return i18n.t("demo.datagrid.footer.filtered", at="{:,}".format(at),
                          n="{:,}".format(n), built="{:,}".format(self.source.asked))
        return i18n.t("demo.datagrid.footer", at="{:,}".format(at), n="{:,}".format(n),
                      built="{:,}".format(self.source.asked))

    def _typed(self, value, app):
        self.state["query"] = value
        self.state["typed"] = app.clock()
        if app.static:
            self.apply_filter(app, value, wait=True)

    def _select(self, idx, app):
        self.state["select"] = idx
        self.table.select = SELECT[idx]

    def apply_filter(self, app, query, wait=False):
        """Filter the table by ``query``. The scan runs in a worker unless
        ``wait`` (or the result is known already)."""
        src = self.source
        q = (query or "").strip().lower()
        self.state["applied"] = query
        if not q or q in src.ready or wait:
            self._filtered(query)
            return
        self.spinner.active = True
        self.state["busy"] = query
        start = app.clock()

        def scan(worker, q=q):
            return src.compute(q)

        def done(ids, app2, q=q, query=query, start=start):
            src.ready[q] = ids
            if self.state.get("busy") == query:
                self.state["busy"] = None
                if self.spinner is not None:
                    self.spinner.active = False
                self.state["took"] = app.clock() - start
                self._filtered(query)

        app.run_worker(scan, on_done=done)

    def _filtered(self, query):
        table = self.table
        sort = (table.sort_col, table.sort_dir)
        table.set_filter(query or None)
        if sort[0] >= 0:            # set_filter keeps the source's order
            table.sort_col, table.sort_dir = sort
        self._show_row()

    def _show_row(self):
        row = self.table.selected_row() if self.table is not None else None
        t = i18n.t
        if row is None:
            self.kv.pairs = [(t("demo.datagrid.kv.none"), "")]
            self.chart.series = []
            self.side.title = t("demo.datagrid.side")
            self.state["shown"] = None
            return
        self.state["shown"] = row[0]
        self.side.title = t("demo.datagrid.side.row", name=row[1])
        self.kv.pairs = [(t("demo.datagrid.col.site"), row[2].upper()),
                         (t("demo.datagrid.col.load"), "%.1f %%" % row[3]),
                         (t("demo.datagrid.col.change"), "%+.1f" % row[5]),
                         (t("demo.datagrid.col.bytes"), _human(row[6])),
                         (t("demo.datagrid.kv.peak"), "%.1f %%" % max(row[4]))]
        self.chart.series = list(row[4])
        self.chart.labels = None

    # ---- market ---------------------------------------------------------------
    @staticmethod
    def _index_of(rows, symbol):
        for i, row in enumerate(rows):
            if row[0] == symbol:
                return i
        return 0

    def _sorted_quotes(self, quotes):
        """``quotes`` as table rows, in the order the table is sorted by."""
        rows = [_quote_row(q) for q in quotes]
        sort = self.state.get("msort")
        if sort is not None and sort[0] >= 0:
            col, d = sort
            rows.sort(key=lambda r: r[col], reverse=d < 0)
        return rows

    @staticmethod
    def _compare_rows(market):
        return [[q.symbol, q.pct, q.name] for q in market.rows]

    def _checked(self, rows, app):
        self.state["checked"] = [r[0] for r in rows]
        self._show_market()

    def _show_market(self):
        market = self.state["market"]
        quotes = {q.symbol: q for q in market.rows}
        picked = [s for s in self.state.get("checked", ()) if s in quotes][:6]
        t = i18n.t
        if picked:
            series = []
            for s in picked:
                h = quotes[s].history
                series.append([round((v / h[0] - 1.0) * 100.0, 2) for v in h])
            self.market_chart.series = series
            self.market_chart.labels = picked
            self.market_chart.y_range = None
            self.chart_box.title = t("demo.datagrid.chart.compare", n=len(picked))
        else:
            row = self.market_table.selected_row()
            q = quotes.get(row[0]) if row is not None else None
            if q is None:
                self.market_chart.series = []
                return
            self.market_chart.series = list(q.history)
            self.market_chart.labels = None
            self.chart_box.title = t("demo.datagrid.chart.one", symbol=q.symbol, name=q.name)
        self.market_status.set_text(t("demo.datagrid.market.status",
                                      ticks=self.state.get("ticks", 0)))

    def step_market(self, app, n=1):
        """Move the market ``n`` steps and bring both tables and the chart
        along, keeping sort, selection and checks."""
        market = self.market(app)
        before = {q.symbol: q.price for q in market.rows}
        for _ in range(n):
            market.step()
        self.state["ticks"] = self.state.get("ticks", 0) + n
        after = market.rows
        self.state["moved"] = {q.symbol: (q.price > before[q.symbol]) - (q.price < before[q.symbol])
                               for q in after}
        table = self.market_table
        row = table.selected_row()
        symbol = row[0] if row is not None else self.state.get("symbol")
        if table.sort_col >= 0:
            self.state["msort"] = (table.sort_col, table.sort_dir)
        rows = self._sorted_quotes(after)
        top = table.top
        table.rows = rows
        table.sel = self._index_of(rows, symbol)
        table.top = top
        table.invalidate()
        cmp_rows = self._compare_rows(market)
        sel, ctop = self.compare.sel, self.compare.top
        sort = (self.compare.sort_col, self.compare.sort_dir)
        self.compare.set_data(self.compare.user_cols, cmp_rows, keep_checks=True)
        self.compare.sel, self.compare.top = sel, ctop
        if sort[0] >= 0:
            self.compare.sort_col, self.compare.sort_dir = sort[0], -sort[1]
            self.compare.sort_by(sort[0])
        self._show_market()

    # ---- keys and time ----------------------------------------------------------
    def _tab(self, idx, app):
        self.state["tab"] = idx

    def _capture(self, app, key):
        """``/`` jumps to the filter box from anywhere on the first tab."""
        if key == "/" and self.tabs.sel == 0 and app.focused() is not self.search:
            focus(app, self.search)
            return None
        return key

    def tick(self, app, now):
        """Follow the selection, the filter box and the market. False when
        nothing moved: what changes here is a widget write, which repaints
        by itself, except the market and the filter, which say so."""
        moved = False
        self.heat_for(app)
        if self.table is not None:
            row = self.table.selected_row()
            if (row[0] if row is not None else None) != self.state.get("shown"):
                self._show_row()
            if self.table.sort_col >= 0:
                self.state["sort"] = (self.table.sort_col, self.table.sort_dir)
            query = self.state.get("query", "")
            typed = self.state.get("typed")
            if (query != self.state.get("applied", "") and typed is not None
                    and now - typed >= FILTER_DELAY and self.state.get("busy") != query):
                self.apply_filter(app, query)
                moved = True
            if self.spinner.active:
                self.spinner.tick()
                moved = True
            took = self.state.get("took")
            if self.source.query and took is not None:
                self.status.set_text(i18n.t("demo.datagrid.took", ms=int(took * 1000)))
            elif not self.source.query:
                self.status.set_text("")
        if self.market_table is not None:
            row = self.market_table.selected_row()
            symbol = row[0] if row is not None else None
            if symbol != self.state.get("symbol"):
                self.state["symbol"] = symbol
                self._show_market()
            self.state["live"] = self.live.on
            pulse = self.state["pulse"]
            due = pulse.due(now)
            if due and self.live.on:
                self.step_market(app, due)
                moved = True
        return None if moved else False


def _quote_row(q):
    """A ``Quote`` as the market table's row: symbol, price, pct, history,
    volume, company name."""
    return (q.symbol, q.price, q.pct, q.history, q.volume, q.name)


PAGE = PageInfo("datagrid", order=60, title="@demo.datagrid.title",
                blurb="@demo.datagrid.blurb", factory=DatagridPage,
                tags=("table", "datatable", "checktable", "sort", "filter", "sparkline",
                      "chart", "linechart", "market", "virtual", "million"))
