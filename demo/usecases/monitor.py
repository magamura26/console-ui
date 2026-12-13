"""
monitor.py: a system monitor on simulated data.

On screen: one header line (host, uptime, load averages, tasks), a CPU panel
with a sparkline and a percentage per core in a ``Grid``, a memory panel
with gauges for memory, swap and two disks, the process table and a network
chart with the in and out rates.

The process table is sorted by the column chosen (the segmented control
above it, a click on a column title, or ``<`` and ``>`` in the table; ``s``
turns the order round). Every step brings new figures and the rows are
sorted again the same way, with the selection kept on its process. ``k``
or Delete kills the selected process after ``app.confirm``.

The figures move every ``STEP`` seconds of ``app.clock()``: in a static app
they stand still.
"""
from console_ui import i18n, markup
from console_ui.widgets import DataTable
from console_ui.widgets_data import Gauge, LineChart, Sparkline
from console_ui.widgets_layout import Flex, Grid, Segmented

from ..kit import sim as simkit
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["MonitorPage", "PAGE", "CORES", "STEP", "SORTS"]

#: Cores of the simulated machine.
CORES = 8
#: Seconds between two steps of the figures.
STEP = 0.5
#: Samples each chart keeps.
SAMPLES = 60
#: Memory and disks: name, capacity, unit.
MEM_GB = 64.0
SWAP_GB = 8.0
DISKS = (("/", 512.0, 0.58), ("/var", 2048.0, 0.83))
#: The sort choices of the segmented control: (string key, table column).
SORTS = (("cpu", 3), ("mem", 4), ("pid", 0), ("name", 1))
#: Uptime at clock 0, seconds.
UPTIME = 41 * 86400 + 3 * 3600 + 12 * 60


def t(key, **kw):
    return i18n.t("demo.monitor." + key, **kw)


def _cpu_role(v, row=None):
    return "danger" if v >= 60 else "warning" if v >= 25 else "text"


class LevelGauge(Gauge):
    """A ``Gauge`` whose bar turns from accent to warning to danger as it
    fills."""

    def draw(self, scr, t_, app, focused):
        f = self.frac()
        role = "danger" if f >= 0.9 else "warning" if f >= 0.75 else "accent"
        x, y, w = self.x, self.y, self.w
        scr.fill(x, y, w, 1, " ", "text", "winBg")
        if w <= 0:
            return
        text = scr.fit(self._label_text(), max(0, w // 2), ellipsis=True)
        lw = len(text)
        bar_w = max(0, w - lw - (1 if lw else 0))
        fill = int(round(f * bar_w))
        for i in range(bar_w):
            on = i < fill
            scr.put(x + i, y, "━" if on else "─", role if on else "border", "winBg")
        if lw:
            scr.text(x + w - lw, y, text, role if f >= 0.75 else "text", "winBg")


class CoreSpark(Sparkline):
    """A core's sparkline, coloured by its newest value."""

    def draw(self, scr, t_, app, focused):
        v = self.values[-1] if self.values else 0
        self.ROLE = "danger" if v >= 85 else "warning" if v >= 60 else "accent"
        super().draw(scr, t_, app, focused)


# --------------------------------------------------------------------------- #
class MonitorPage(DemoPage):
    """The system monitor; see the module text."""

    title = "@demo.monitor.title"
    help = "@demo.monitor.help"
    min_size = (76, 18)
    tick_interval = 0.25

    app = None
    root = None

    # ---- state ---------------------------------------------------------------
    def setup(self, app):
        st = self.state
        if st.get("ready"):
            return
        data = simkit.for_app(app)
        cores = []
        for i in range(CORES):
            busy = (i % 3 == 0)
            cores.append(data.walk("monitor/core%d" % i, n=SAMPLES, start=55 if busy else 18,
                                   step=9 if busy else 5))
        st.update(
            ready=True, t0=app.clock(), pulse=data.pulse(STEP), steps=0,
            cores=cores,
            procs=data.processes("monitor", n=32),
            mem=data.walk("monitor/mem", n=SAMPLES, start=41.0, step=0.6, lo=28.0, hi=60.0),
            swap=data.walk("monitor/swap", n=SAMPLES, start=1.3, step=0.08, lo=0.4, hi=4.0),
            net_in=data.walk("monitor/in", n=SAMPLES, start=48.0, step=7.0, lo=2.0, hi=120.0),
            net_out=data.walk("monitor/out", n=SAMPLES, start=14.0, step=3.0, lo=0.5, hi=60.0),
            disks=[[name, cap, cap * used] for name, cap, used in DISKS],
            load=[0.0, 0.0, 0.0], sort=0, desc=True, sel_pid=None, killed=0)
        cpu = self.cpu_total()
        st["load"] = [cpu * CORES / 100.0 * k for k in (1.0, 0.92, 0.85)]

    def cpu_total(self):
        cores = self.state["cores"]
        return sum(c.value for c in cores) / len(cores)

    def step(self, n=1):
        """Move every figure ``n`` steps."""
        st = self.state
        for _ in range(n):
            for c in st["cores"]:
                c.step()
            st["procs"].step()
            for key in ("mem", "swap", "net_in", "net_out"):
                st[key].step()
            for disk in st["disks"]:
                disk[2] = min(disk[1], disk[2] + disk[1] * 0.00002)
            busy = self.cpu_total() * CORES / 100.0
            for k, alpha in enumerate((0.25, 0.06, 0.02)):
                st["load"][k] += (busy - st["load"][k]) * alpha
            st["steps"] += 1

    # ---- the page --------------------------------------------------------------
    def content(self, app):
        self.app = app
        self.setup(app)
        st = self.state
        self.header = Line(role="text")

        # CPU: a grid of name / sparkline / percentage, two cores a row
        self.core_names, self.sparks, self.core_pcts = [], [], []
        kids = []
        for i in range(CORES):
            name = Line("cpu%d" % i, role="textMuted")
            spark = CoreSpark(0, 0, 10)
            pct = Line(role="text", align="right")
            self.core_names.append(name)
            self.sparks.append(spark)
            self.core_pcts.append(pct)
            kids += [name, spark, pct]
        rows = (CORES + 1) // 2
        cells = [[i // 2, (i % 2) * 3 + k] for i in range(CORES) for k in range(3)]
        self.cpu_split = Line(role="textDim")
        cpu_grid = Grid(columns=[5, "1fr", 5, 5, "1fr", 5], gap=(0, 1),
                        children=kids + [self.cpu_split], rows=[1] * rows,
                        cells=cells + [False],
                        variants=[(0, rows + 2, {"rows": [1] * rows + [1, 1],
                                                 "cells": cells + [[rows + 1, 0, 1, 6]]})])
        self.cpu_box = Flex(orientation="v", frame="box", title=t("cpu.title", pct="0"),
                            pad=(0, 1), children=[cpu_grid], sizes=["1fr"])

        # memory, swap, disks
        self.g_mem = LevelGauge(0, 0, 20, lo=0, hi=MEM_GB)
        self.g_swap = LevelGauge(0, 0, 20, lo=0, hi=SWAP_GB)
        self.g_disks = [LevelGauge(0, 0, 20, lo=0, hi=cap) for _n, cap, _u in st["disks"]]
        labels = [t("mem.mem"), t("mem.swap")] + [t("mem.disk", name=d[0]) for d in st["disks"]]
        mkids = []
        for label, g in zip(labels, [self.g_mem, self.g_swap] + self.g_disks):
            mkids += [Line(markup.escape(label), role="label"), g]
        n = len(labels)
        mcells = [[i // 2, i % 2] for i in range(2 * n)]
        self.mem_split = Line(role="textDim")
        mem_grid = Grid(columns=[7, "1fr"], gap=(0, 1), children=mkids + [self.mem_split],
                        rows=[1] * n, cells=mcells + [False],
                        variants=[(0, n + 2, {"rows": [1] * n + [1, 1],
                                              "cells": mcells + [[n + 1, 0, 1, 2]]})])
        self.mem_box = Flex(orientation="v", frame="box", title=t("mem.title"), pad=(0, 1),
                            children=[mem_grid], sizes=["1fr"])

        # processes
        cols = [{"title": t("col.pid"), "w": 6, "align": "right"},
                {"title": t("col.name"), "w": 15},
                {"title": t("col.user"), "w": 9},
                {"title": t("col.cpu"), "w": 6, "align": "right",
                 "fmt": lambda v: "%.1f" % v, "role": _cpu_role},
                {"title": t("col.mem"), "w": 8, "align": "right",
                 "fmt": lambda v: "%.0f M" % v},
                {"title": t("col.threads"), "w": 4, "align": "right"},
                {"title": t("col.state"), "w": 9,
                 "role": lambda v, row: "success" if v == "running" else "textMuted"}]
        self.table = DataTable(0, 0, cols, [], w=60, h=10, header="border",
                               on_select=self._row_selected)
        self.table.key_capture = self._table_key
        self.sort_seg = Segmented(0, 0, [t("sort." + k) for k, _c in SORTS], sel=st["sort"],
                                  on_change=self._sort_changed)
        self.proc_line = Line(role="textDim", align="right")
        sortbar = Flex(orientation="h", gap=1, children=[
            Line(markup.escape(t("sort.label")), role="label"), self.sort_seg,
            self.proc_line], sizes=[5, "auto", "1fr"])
        procs = Flex(orientation="v", children=[sortbar, self.table], sizes=[1, "1fr"])

        # network
        self.net = LineChart(0, 0, 30, 8, series=[[0], [0]], labels=["in", "out"],
                             y_range=[0, None])
        self.net_box = Flex(orientation="v", frame="box", title=t("net.title"), pad=(0, 1),
                            children=[self.net], sizes=["1fr"])

        self.footer = Line(markup.escape(t("keys")), role="textMuted")
        cells = [[0, 0, 1, 2], [1, 0], [1, 1], [2, 0], [2, 1], [3, 0, 1, 2]]
        self.root = Grid(fill=True, pad=(0, 1), gap=(0, 1),
                         columns=["1fr", 34], rows=[1, rows + 2, "1fr", 1],
                         children=[self.header, self.cpu_box, self.mem_box, procs,
                                   self.net_box, self.footer],
                         cells=cells,
                         variants=[(96, 0, {"columns": ["1fr", 40]}),
                                   (124, 34, {"columns": ["1fr", 52],
                                              "rows": [1, rows + 4, "1fr", 1]})])
        self.sync()
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def enter(self, app):
        focus(app, self.table)

    # ---- sorting and the table -------------------------------------------------
    def sort_key(self):
        """``(column, descending)`` of the current order."""
        st = self.state
        return SORTS[st["sort"]][1], st["desc"]

    def sorted_rows(self):
        col, desc = self.sort_key()
        rows = [list(p) for p in self.state["procs"].rows]
        if col == 1:
            rows.sort(key=lambda r: (r[1].lower(), r[0]), reverse=desc)
        else:
            rows.sort(key=lambda r: (r[col], r[0]), reverse=desc)
        return rows

    def fill_table(self):
        """Rows in the chosen order, the selection on the same pid."""
        table, st = self.table, self.state
        rows = self.sorted_rows()
        table.rows = rows
        col, desc = self.sort_key()
        table.sort_col, table.sort_dir = col, -1 if desc else 1
        pids = [r[0] for r in rows]
        if st["sel_pid"] in pids:
            table.sel = pids.index(st["sel_pid"])
        else:
            table.sel = max(0, min(table.sel, len(rows) - 1))
            st["sel_pid"] = rows[table.sel][0] if rows else None

    def _row_selected(self, idx, app):
        row = self.table.selected_row()
        self.state["sel_pid"] = row[0] if row else None

    def set_sort(self, i, desc=None):
        st = self.state
        i %= len(SORTS)
        if desc is None:
            desc = SORTS[i][0] in ("cpu", "mem") if i != st["sort"] else st["desc"]
        st["sort"], st["desc"] = i, desc
        self.sort_seg.sel = i
        self.fill_table()

    def _sort_changed(self, i, app):
        self.set_sort(i)

    def poll_header_sort(self):
        """A click on a column title sorted the table itself: adopt it."""
        table = self.table
        col, desc = self.sort_key()
        if table.sort_col == col and (table.sort_dir < 0) == desc:
            return
        for i, (_k, c) in enumerate(SORTS):
            if c == table.sort_col:
                self.set_sort(i, table.sort_dir < 0)
                return
        self.fill_table()                       # a column we do not sort by

    def _table_key(self, widget, key, app):
        if key in ("k", "K", "DELETE"):
            self.kill(app)
            return None
        if key in ("<", ">"):
            self.set_sort(self.state["sort"] + (1 if key == ">" else -1))
            return None
        if key in ("s", "S"):
            self.set_sort(self.state["sort"], not self.state["desc"])
            return None
        return key

    def kill(self, app):
        """Kill the selected process after a confirmation. True when it went."""
        row = self.table.selected_row()
        if row is None:
            return False
        pid, name = row[0], row[1]
        if not app.confirm(t("kill.title"), t("kill.text", name=name, pid=pid)):
            return False
        if not self.state["procs"].kill(pid):
            return False
        self.state["killed"] += 1
        self.state["sel_pid"] = None
        app.toast(t("kill.done", name=name, pid=pid), "warning")
        self.fill_table()
        self.sync()
        return True

    # ---- what the page shows -----------------------------------------------------
    def sync(self):
        st = self.state
        cores = st["cores"]
        for i, c in enumerate(cores):
            v = c.value
            self.sparks[i].values = list(c.values)
            self.core_pcts[i].set_text("[%s]%3d%%[-]" % (
                "danger" if v >= 85 else "warning" if v >= 60 else "text", round(v)))
        cpu = self.cpu_total()
        self.cpu_box.title = t("cpu.title", pct="%.0f" % cpu)
        io = min(9.0, 1.0 + st["swap"].value * 1.5)
        sys_ = cpu * 0.22
        self.cpu_split.set_text(markup.escape(t(
            "cpu.split", usr="%.0f" % max(0.0, cpu - sys_ - io * 0.3),
            sys="%.0f" % sys_, io="%.1f" % io, idle="%.0f" % max(0.0, 100 - cpu))))
        mem, swap = st["mem"].value, st["swap"].value
        self.g_mem.value, self.g_mem.label = mem, "%.1f/%d G" % (mem, MEM_GB)
        self.g_swap.value, self.g_swap.label = swap, "%.1f/%d G" % (swap, SWAP_GB)
        self.mem_split.set_text(markup.escape(t(
            "mem.split", cache="%.1f" % ((MEM_GB - mem) * 0.7), free="%.1f" % (
                (MEM_GB - mem) * 0.3))))
        for g, (name, cap, used) in zip(self.g_disks, st["disks"]):
            g.value = used
            g.label = "%d%%" % round(100 * used / cap) if cap < 1000 else "%.1f/%dT" % (
                used / 1024.0, cap / 1024)
        nin, nout = st["net_in"], st["net_out"]
        self.net.series = [list(nin.values), list(nout.values)]
        self.net.labels = [t("net.in", v="%.1f" % nin.value),
                           t("net.out", v="%.1f" % nout.value)]
        procs = st["procs"].rows
        running = sum(1 for p in procs if p.state == "running")
        up = UPTIME + int(self.app.clock() - st["t0"]) if self.app is not None else UPTIME
        load = st["load"]
        self.header.set_text("[accent::b]db-01[-]  [textDim]%s[-]" % markup.escape(t(
            "header", up="%dd %02d:%02d" % (up // 86400, up // 3600 % 24, up // 60 % 60),
            l1="%.2f" % load[0], l5="%.2f" % load[1], l15="%.2f" % load[2],
            tasks=len(procs), running=running, cores=CORES)))
        self.proc_line.set_text(markup.escape(t("procs", n=len(procs), cpu="%.0f" % sum(
            p.cpu for p in procs), mem="%.1f" % (sum(p.mem for p in procs) / 1024.0))))
        self.fill_table()

    # ---- the page's turn ---------------------------------------------------------
    def tick(self, app, now):
        self.poll_header_sort()
        due = self.state["pulse"].due(now)
        if due:
            self.step(due)
            self.sync()


PAGE = PageInfo("monitor", order=30, title="@demo.monitor.title",
                blurb="@demo.monitor.blurb", factory=MonitorPage,
                tags=("system", "monitor", "top", "cpu", "processes", "sparkline", "gauge",
                      "linechart", "kill"))
