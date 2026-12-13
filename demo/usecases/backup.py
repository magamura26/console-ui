"""
backup.py: a backup console, the first mock application of the demo.

Three views behind the segmented control at the top:

* **Dashboard**: the job table (status, per-job progress), the current run
  (file, progress bar, throughput, ETA, a live throughput chart, Run now and
  Cancel), the activity log and one gauge per storage target.
* **Sources & schedule**: the source tree with check marks (Space or a
  click on the mark), a schedule form (job, date, time, repeat, retention,
  target) and a few options, one of which makes the next run fail.
* **Restore**: a three-step wizard (snapshot, target, confirm). ``validate``
  checks the step before Next moves on, so an empty target is refused.

A run is a ``run_worker`` job. Its steps are planned on the loop thread from
the seeded generators, and the worker takes one step for every credit the
page's ``tick`` hands it, so the same run gives the same picture every time
and nothing moves while the app is static and nobody ticks. ``leave``
cancels a run that is still going.

All state lives in ``self.state`` (jobs, checks, schedule, wizard, run, log);
the widgets are rebuilt from it on every mount.
"""
import datetime
import threading
import time

from console_ui import BOLD, i18n, markup
from console_ui.forms import StatusLog
from console_ui.screen import display_width
from console_ui.widgets import (Button, Checkbox, DataTable, DatePicker, ProgressBar,
                                Select, TextInput, Widget)
from console_ui.widgets_data import BarChart, Gauge, KeyValue, LineChart, Tree
from console_ui.widgets_input import SpinBox, TimePicker
from console_ui.widgets_layout import Flex, Grid, Segmented

from ..kit import sim as simkit
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["BackupPage", "Gate", "run_steps", "SOURCES", "TARGETS", "PAGE"]

#: Name of the run's worker thread; see ``BackupPage.launch``.
PACED_THREAD = "conui-worker (paced by the page)"
#: Seconds of simulated time one worker step stands for.
STEP_SECONDS = 0.1
#: Throughput samples the chart keeps.
HISTORY = 90
#: The day the mock lives on (the clock of a static app is frozen at 0).
TODAY = datetime.date(2026, 12, 7)
#: Seconds of the day at clock 0.
DAY_START = 9 * 3600 + 41 * 60

#: Storage targets: name, capacity in TB, used share at start.
TARGETS = (("vault-a", 8.0, 0.62), ("vault-b", 8.0, 0.81), ("offsite-1", 20.0, 0.44),
           ("tape-07", 12.0, 0.93), ("cloud-eu", 50.0, 0.27))

#: The source tree of the file server: (name, size in GB or children).
SOURCES = (
    ("/home", (("ana", 41.2), ("ben", 18.7), ("chloe", 63.5), ("dmitri", 9.4),
               ("elif", 27.0))),
    ("/srv", (("git", 12.8), ("photos", 388.0), ("media", 912.4), ("www", 4.1))),
    ("/var", (("mail", 96.3), ("backups/db", 140.6), ("log", 22.9))),
    ("/etc", 0.2),
)
#: Leaf paths left out at the start.
UNCHECKED = ("/srv/media", "/var/log")

_DIRS = ("2026", "projects", "invoices", "photos", "archive", "shared", "reports",
         "drafts", "exports", "mail")
_NAMES = ("report", "budget", "IMG_", "backup", "notes", "contract", "export",
          "minutes", "design", "dump", "ledger", "scan")
_EXTS = (".pdf", ".xlsx", ".jpg", ".docx", ".tar.gz", ".png", ".csv", ".sql", ".mbox")


def t(key, **kw):
    return i18n.t("demo.backup." + key, **kw)


def _clock_text(seconds):
    s = int(seconds) % 86400
    return "%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


def _size(gb):
    """GB as short text: MB below one GB, TB from a thousand."""
    if gb >= 1000:
        return "%.1f TB" % (gb / 1000.0)
    if gb >= 1:
        return "%.1f GB" % gb
    return "%d MB" % max(1, round(gb * 1000))


def _bar(pct, cells=8):
    pct = max(0.0, min(100.0, float(pct)))
    full = int(round(pct / 100.0 * cells))
    return "█" * full + "░" * (cells - full)


def _duration(seconds):
    s = max(0, int(round(seconds)))
    return "%d:%02d" % (s // 60, s % 60)


# --------------------------------------------------------------------------- #
# the worker
# --------------------------------------------------------------------------- #
class Gate:
    """Credits from the loop thread to the worker: the page's ``tick`` gives
    one per tick, the worker takes one per step. ``done`` counts the steps
    taken and reported (tests wait on it); ``ended`` is set when the job
    function is through, however it ended."""

    def __init__(self):
        self._sem = threading.Semaphore(0)
        self._moved = threading.Condition()
        self.done = 0
        self.ended = False

    def give(self, n=1):
        for _ in range(max(0, int(n))):
            self._sem.release()

    def take(self, worker):
        """Wait for a credit. False once the worker is cancelled."""
        while not worker.cancelled:
            if self._sem.acquire(timeout=0.2):
                return not worker.cancelled
        return False

    def mark(self, ended=False):
        """The worker's side: one more step is reported, or the job ended."""
        with self._moved:
            if ended:
                self.ended = True
            else:
                self.done += 1
            self._moved.notify_all()

    def step(self, worker, patience=2.0):
        """Give one credit and wait until the worker has used it: the step
        is reported (``done`` moved on) or the job ended. When it ended the
        thread is waited for as well, so what it posts is in the app's
        queue when this returns.

        For an app that is not live (a static one, the tour recorder): what
        is drawn then follows the ticks alone, never how fast a thread got
        its turn. ``patience`` is real seconds, in all; a worker that takes
        longer is left to arrive when it does."""
        want = self.done + 1
        end = time.perf_counter() + patience
        self.give(1)
        with self._moved:
            self._moved.wait_for(lambda: self.done >= want or self.ended, patience)
        thread = getattr(worker, "thread", None)
        if self.ended and thread is not None:
            thread.join(max(0.0, end - time.perf_counter()))


def run_steps(worker, steps, gate, fail_at=None, fail_text=""):
    """The job ``run_worker`` runs: report each planned step once a credit
    allows it. Raises ``OSError(fail_text)`` at step ``fail_at``."""
    try:
        for k, step in enumerate(steps):
            if not gate.take(worker):
                return None
            if fail_at is not None and k >= fail_at:
                raise OSError(fail_text)
            worker.progress(step)
            gate.mark()
        return len(steps)
    finally:
        gate.mark(ended=True)


# --------------------------------------------------------------------------- #
# widgets of this page
# --------------------------------------------------------------------------- #
class StoreGauge(Gauge):
    """A storage target: name, a gauge coloured by how full it is, used of
    capacity."""

    def __init__(self, name, used, cap):
        super().__init__(0, 0, 30, value=used, lo=0, hi=cap)
        self.name = name

    def role(self):
        f = self.frac()
        return "danger" if f >= 0.9 else "warning" if f >= 0.8 else "success"

    def draw(self, scr, t_, app, focused):
        x, y, w = self.x, self.y, self.w
        scr.fill(x, y, w, 1, " ", "text", "winBg")
        if w < 4:
            return
        name_w = min(10, max(0, w // 3))
        tail = "%3d%%  %4.1f of %2d TB" % (round(self.frac() * 100), self.value, self.hi)
        if w - name_w < len(tail) + 14:
            tail = "%3d%%" % round(self.frac() * 100)
        bar_w = max(0, w - name_w - len(tail) - 1)
        scr.text(x, y, self.name, "label", "winBg", 0, clip=max(0, name_w - 1),
                 ellipsis=True)
        fill = int(round(self.frac() * bar_w))
        role = self.role()
        for i in range(bar_w):
            on = i < fill
            scr.put(x + name_w + i, y, "━" if on else "─", role if on else "border",
                    "winBg", BOLD if on else 0)
        scr.text(x + w - len(tail), y, tail, role if self.frac() >= 0.8 else "textDim",
                 "winBg", 0, clip=len(tail))


class Stepper(Widget):
    """The wizard's step line: ``① Snapshot ── ② Target ── ③ Confirm``."""

    stretch = "w"

    def __init__(self, labels):
        super().__init__(0, 0, 40, 1, focusable=False)
        self.labels = list(labels)
        self.step = 0

    def draw(self, scr, t_, app, focused):
        x, y, w = self.x, self.y, self.w
        scr.fill(x, y, w, 1, " ", "text", "winBg")
        if w < 1:
            return
        marks = "①②③④⑤"
        parts = []
        for i, label in enumerate(self.labels):
            done, here = i < self.step, i == self.step
            mark = "✓" if done else marks[i % len(marks)]
            role = "accent" if here else "success" if done else "textMuted"
            parts.append((mark + " " + label, role, BOLD if here else 0))
        sep = " ── "
        need = sum(display_width(p[0]) for p in parts) + len(sep) * (len(parts) - 1)
        if need > w:                        # narrow: the current step only
            p = parts[self.step]
            scr.text(x, y, "%d/%d  %s" % (self.step + 1, len(parts), p[0]), p[1],
                     "winBg", BOLD, clip=w, ellipsis=True)
            return
        cx = x
        for i, (text, role, at) in enumerate(parts):
            if i:
                scr.text(cx, y, sep, "border", "winBg")
                cx += len(sep)
            scr.text(cx, y, text, role, "winBg", at)
            cx += display_width(text)


class ActivityLog(StatusLog):
    """The activity log, always showing its newest lines: the view is
    clamped to the tail on every draw, whatever size the log was given."""

    def draw(self, scr, t_, app, focused):
        self.top = max(0, len(self._rows()) - self._vis())
        super().draw(scr, t_, app, focused)


class SourceNode:
    """One folder of the source tree."""

    def __init__(self, path, name, size=0.0, children=(), depth=0):
        self.path, self.name, self.size = path, name, size
        self.children = list(children)
        self.depth = depth

    def leaves(self):
        if not self.children:
            return [self]
        out = []
        for c in self.children:
            out.extend(c.leaves())
        return out

    def total(self):
        return sum(leaf.size for leaf in self.leaves())


def source_roots():
    roots = []
    for name, body in SOURCES:
        if isinstance(body, tuple):
            kids = [SourceNode(name + "/" + n, n, s, depth=1) for n, s in body]
            roots.append(SourceNode(name, name, 0.0, kids))
        else:
            roots.append(SourceNode(name, name, body))
    return roots


class SourceTree(Tree):
    """The source tree with a check mark per folder: Space toggles the row,
    a click on the mark toggles it too. A folder shows ``■`` while only
    some of the folders under it are in."""

    def __init__(self, page, roots):
        super().__init__(0, 0, 30, 8, roots=roots, label=self._label, lazy=False)
        self.page = page
        for r in roots:
            self.expand(r)

    def _label(self, node):
        state = self.page.check_state(node)
        mark = {"all": "[✓]", "some": "[■]", "none": "[ ]"}[state]
        name = node.name.ljust(14 - 2 * node.depth)
        return "%s %s %9s" % (mark, name, _size(node.total()))

    def on_key(self, key, app):
        if key == " ":
            node = self.selected()
            if node is not None:
                self.page.toggle_source(node, app)
            return True
        return super().on_key(key, app)

    def on_click(self, app, lx, ly, btn=0):
        rows = self.rows()
        idx = self.top + ly
        super().on_click(app, lx, ly, btn)
        if 0 <= idx < len(rows) and btn == 0:
            node, depth, _mark = rows[idx]
            at = 2 * depth + 2                  # the "[" after the expander
            if at <= lx <= at + 2:
                self.page.toggle_source(node, app)


# --------------------------------------------------------------------------- #
class BackupPage(DemoPage):
    """The backup console; see the module text."""

    title = "@demo.backup.title"
    help = "@demo.backup.help"
    min_size = (76, 20)
    tick_interval = 0.1

    VIEWS = ("dashboard", "sources", "restore")

    app = None
    worker = None
    gate = None

    # ---- state ---------------------------------------------------------------
    def setup(self, app):
        """Fill ``self.state`` the first time the page is mounted."""
        st = self.state
        if st.get("ready"):
            return
        data = simkit.for_app(app)
        st["t0"] = app.clock()
        st["view"] = 0
        jobs = []
        for j in data.jobs("backup", n=12).rows:
            jobs.append([j.name, j.status, j.progress, j.target, j.size_gb, j.last_run,
                         j.schedule, j.id, j.source, j.files])
        st["jobs"] = jobs
        st["sched_rng"] = data.rng("backup", "scheduler")
        st["pulse"] = data.pulse(1.0)
        st["checked"] = {leaf.path for r in source_roots() for leaf in r.leaves()
                         if leaf.path not in UNCHECKED}
        st["stores"] = [[name, round(cap * used, 1), cap] for name, cap, used in TARGETS]
        st["schedule"] = {"job": 0, "date": TODAY, "time": datetime.time(2, 0),
                          "repeat": 0, "keep": 30, "target": 0}
        st["options"] = {"encrypt": True, "compress": 1, "fault": False}
        st["wiz"] = {"step": 0, "snap": 0, "target": "", "overwrite": False,
                     "verify": True, "error": ""}
        st["snaps"] = self.make_snapshots(data)
        st["run"] = None                # the run going on or last finished
        # the throughput of last night's run, until a run of our own
        st["history"] = data.walk("backup/night", n=HISTORY, start=330, step=28,
                                  lo=140, hi=560).values
        st["runs"] = 0
        st["log"] = []
        for name, status, last in (("Mail archive", "ok", "02:00"),
                                   ("Database dumps", "warning", "03:14"),
                                   ("Photo library", "ok", "04:30")):
            role = "warning" if status == "warning" else "ok"
            st["log"].append((role, "%s  %s" % (last, t("log.night." + status, job=name))))
        st["log"].append(("info", "%s  %s" % (_clock_text(DAY_START)[:5],
                                              t("log.ready", n=len(jobs)))))
        st["ready"] = True

    def make_snapshots(self, data):
        rng = data.rng("backup", "snapshots")
        out = []
        days = ("Mon 7 Dec", "Sun 6 Dec", "Sat 5 Dec", "Fri 4 Dec", "Thu 3 Dec",
                "Sun 29 Nov")
        for d, day in enumerate(days):
            for job in self.state["jobs"]:
                if job[5] == "never" or rng.random() < 0.55:
                    continue
                kind = t("kind.full") if d in (1, 5) else t("kind.incr")
                files = rng.randrange(800, 90000)
                size = round(job[4] * (1.0 if d in (1, 5) else rng.uniform(0.02, 0.2)), 1)
                stamp = "%s %02d:%02d" % (day, rng.choice((1, 2, 3, 23)), rng.choice((0, 30)))
                out.append([stamp, job[0], kind, files, size, job[3], job[8]])
        return out

    def now_text(self, app):
        return _clock_text(DAY_START + app.clock() - self.state["t0"])

    def log(self, app, role, text):
        line = "%s  %s" % (self.now_text(app)[:5], text)
        log = self.state["log"]
        log.append((role, line))
        del log[:-200]
        if self.logview is not None:
            self.logview.lines = list(log)

    # ---- sources ---------------------------------------------------------------
    def check_state(self, node):
        checked = self.state["checked"]
        leaves = node.leaves()
        n = sum(1 for leaf in leaves if leaf.path in checked)
        return "all" if n == len(leaves) else "none" if n == 0 else "some"

    def toggle_source(self, node, app=None):
        checked = self.state["checked"]
        paths = {leaf.path for leaf in node.leaves()}
        if self.check_state(node) == "all":
            checked.difference_update(paths)
        else:
            checked.update(paths)
        if self.tree is not None:
            self.tree.invalidate()
        self.sync_sources()

    def sync_sources(self):
        roots = self.tree.roots if self.tree is not None else source_roots()
        leaves = [leaf for r in roots for leaf in r.leaves()]
        on = [leaf for leaf in leaves if leaf.path in self.state["checked"]]
        if self.sel_line is not None:
            self.sel_line.set_text(markup.escape(t(
                "sources.summary", n=len(on), total=len(leaves),
                size=_size(sum(leaf.size for leaf in on)))))

    # ---- the page --------------------------------------------------------------
    tree = sel_line = logview = None

    def content(self, app):
        self.app = app
        self.setup(app)
        st = self.state
        self.seg = Segmented(0, 0, [t("view.dashboard"), t("view.sources"),
                                    t("view.restore")], sel=st["view"],
                             on_change=self._view_changed)
        self.status = Line(role="textDim", align="right")
        top = Flex(orientation="h", gap=2, children=[self.seg, self.status],
                   sizes=["auto", "1fr"])
        self.views = [self.build_dashboard(app), self.build_sources(app),
                      self.build_restore(app)]
        body = Flex(orientation="h", children=self.views)
        self.root = Flex(orientation="v", fill=True, pad=(0, 1), gap=0,
                         children=[top, body], sizes=[1, "1fr"])
        self.show_view(st["view"])
        self.sync_jobs()
        self.sync_run()
        self.sync_sources()
        self.sync_wizard()
        self.sync_upcoming()
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    # -- dashboard -----------------------------------------------------------
    def build_dashboard(self, app):
        st = self.state
        cols = [
            {"title": t("col.name"), "w": 14},
            {"title": t("col.status"), "w": 10, "fmt": self._status_text,
             "role": lambda v, row: simkit.JOB_ROLES.get(v, "text")},
            {"title": t("col.progress"), "w": 13, "fmt": lambda v: "%s %3d%%" % (
                _bar(v, 8), round(v)),
             "role": lambda v, row: simkit.JOB_ROLES.get(row[1], "text")},
            {"title": t("col.target"), "w": 9},
            {"title": t("col.size"), "w": 8, "align": "right", "fmt": _size},
            {"title": t("col.last"), "w": 15},
            {"title": t("col.schedule"), "w": 16},
            {"title": t("col.id"), "w": 7},
        ]
        self.table = DataTable(0, 0, cols, list(st["jobs"]), w=50, h=8, header="border",
                               on_select=self._job_selected)
        self.table.sel = min(st.get("job_sel", 0), len(st["jobs"]) - 1)

        self.run_title = Line(role="title")
        self.run_btn = Button(0, 0, t("run.start"), variant="primary",
                              on_activate=self.start_backup)
        self.cancel_btn = Button(0, 0, t("run.cancel"), on_activate=self.cancel_run)
        self.file_line = Line(role="textMuted")
        self.progress = ProgressBar(0, 0, value=0, style="eighth")
        self.stats = Line(role="textDim")
        self.chart = LineChart(0, 0, 30, 3, series=list(st["history"]),
                               y_range=[0, None])
        head = Flex(orientation="h", gap=1, children=[self.run_title, self.run_btn,
                                                      self.cancel_btn],
                    sizes=["1fr", "auto", "auto"])
        run = Flex(orientation="v", frame="box", title=t("run.title"), pad=(0, 1),
                   children=[head, self.file_line, self.progress, self.stats, self.chart],
                   sizes=[1, 1, 1, 1, "1fr"])

        self.logview = ActivityLog(0, 0, 30, 6, title=t("log.title"))
        self.logview.lines = list(st["log"])

        self.gauges = [StoreGauge(name, used, cap) for name, used, cap in st["stores"]]
        self.total_line = Line(role="textMuted")
        store = Flex(orientation="v", frame="box", title=t("store.title"), pad=(0, 1),
                     children=self.gauges + [self.total_line],
                     sizes=[1] * len(self.gauges) + [1], gap=0)
        self.sync_stores()

        cells = [[0, 0], [1, 0], [0, 1], [1, 1]]
        return Grid(columns=["1fr", 30], rows=["1fr", 10], join=True,
                    children=[self.table, run, self.logview, store], cells=cells,
                    variants=[(96, 26, {"columns": ["1fr", 36], "rows": ["1fr", 12]}),
                              (124, 32, {"columns": ["1fr", 46], "rows": ["1fr", 15]})])

    @staticmethod
    def _status_text(status):
        return "● " + t("status." + status)

    # -- sources and schedule ------------------------------------------------
    def build_sources(self, app):
        st = self.state
        self.tree = SourceTree(self, source_roots())
        self.sel_line = Line(role="textDim")
        tree_box = Flex(orientation="v", frame="box", title=t("sources.title"),
                        pad=(0, 1), children=[self.tree, self.sel_line],
                        sizes=["1fr", 1])

        sc = st["schedule"]
        jobs = [j[0] for j in st["jobs"]]
        self.f_job = Select(0, 0, jobs, sel=sc["job"], w=20)
        self.f_date = DatePicker(0, 0, w=14, date=sc["date"])
        self.f_time = TimePicker(0, 0, value=sc["time"])
        self.f_repeat = Segmented(0, 0, [t("repeat.daily"), t("repeat.weekly"),
                                         t("repeat.monthly")], sel=sc["repeat"],
                                  on_change=self._repeat_changed)
        self.f_keep = SpinBox(0, 0, w=12, value=sc["keep"], lo=1, hi=365,
                              fmt=t("keep.fmt"), on_change=self._keep_changed)
        self.f_target = Select(0, 0, [name for name, _c, _u in TARGETS],
                               sel=sc["target"], w=14)
        labels = [t("field.job"), t("field.date"), t("field.time"), t("field.repeat"),
                  t("field.keep"), t("field.target")]
        fields = [self.f_job, self.f_date, self.f_time, self.f_repeat, self.f_keep,
                  self.f_target]
        kids = []
        for label, field in zip(labels, fields):
            kids += [Line(markup.escape(label), role="label"), field]
        form = Grid(columns=[10, "1fr"], gap=(0, 1), children=kids)
        form_rows = len(fields)
        self.next_line = Line(role="accent")
        save = Button(0, 0, t("field.save"), variant="primary",
                      on_activate=self.save_schedule)
        bottom = Flex(orientation="h", gap=2, children=[save, self.next_line],
                      sizes=["auto", "1fr"])
        sched = Flex(orientation="v", frame="box", title=t("sched.title"), pad=(0, 1),
                     children=[form, Line(), bottom], sizes=[form_rows, 1, 1])

        op = st["options"]
        self.o_encrypt = Checkbox(0, 0, t("opt.encrypt"), checked=op["encrypt"])
        self.o_compress = Segmented(0, 0, [t("opt.c.off"), t("opt.c.fast"),
                                           t("opt.c.best")], sel=op["compress"],
                                    on_change=self._compress_changed)
        self.o_fault = Checkbox(0, 0, t("opt.fault"), checked=op["fault"])
        crow = Flex(orientation="h", gap=1, children=[
            Line(markup.escape(t("opt.compress")), role="label"), self.o_compress],
            sizes=[12, "auto"])
        options = Flex(orientation="v", frame="box", title=t("opt.title"), pad=(0, 1),
                       children=[self.o_encrypt, crow, self.o_fault], sizes=[1, 1, 1])
        ucols = [{"title": t("up.when"), "w": 17}, {"title": t("up.job"), "w": 14},
                 {"title": t("up.target"), "w": 9}]
        self.upcoming = DataTable(0, 0, ucols, [], w=40, h=5, header="border")
        self.upcoming.title = t("up.title")
        self.sync_schedule()
        return Grid(columns=["1fr", 44], rows=[11, 5, "1fr"], join=True,
                    children=[tree_box, sched, options, self.upcoming],
                    cells=[[0, 0, 3, 1], [0, 1], [1, 1], [2, 1]],
                    variants=[(110, 0, {"columns": ["1fr", 52]})])

    # -- restore wizard ------------------------------------------------------
    def build_restore(self, app):
        st = self.state
        wiz = st["wiz"]
        self.stepper = Stepper([t("wiz.s1"), t("wiz.s2"), t("wiz.s3")])
        self.wiz_prompt = Line(role="textDim")
        # step 1: the snapshot
        cols = [{"title": t("snap.when"), "w": 17}, {"title": t("snap.job"), "w": 14},
                {"title": t("snap.kind"), "w": 6},
                {"title": t("snap.files"), "w": 7, "align": "right",
                 "fmt": lambda v: "{:,}".format(v)},
                {"title": t("snap.size"), "w": 9, "align": "right", "fmt": _size},
                {"title": t("snap.target"), "w": 9}]
        self.snaps = DataTable(0, 0, cols, st["snaps"], w=60, h=8,
                               on_select=self._snap_selected)
        self.snaps.sel = wiz["snap"]
        step1 = Flex(orientation="v", children=[self.snaps], sizes=["1fr"])
        # step 2: the target
        self.w_target = TextInput(0, 0, w=40, value=wiz["target"],
                                  placeholder=t("wiz.target.hint"),
                                  label=t("wiz.target"))
        self.w_target.on_change = self._target_typed
        b_orig = Button(0, 0, t("wiz.orig"), on_activate=self._use_original)
        b_scratch = Button(0, 0, t("wiz.scratch"), on_activate=self._use_scratch)
        self.w_over = Checkbox(0, 0, t("wiz.overwrite"), checked=wiz["overwrite"])
        self.w_verify = Checkbox(0, 0, t("wiz.verify"), checked=wiz["verify"])
        quick = Flex(orientation="h", gap=1, children=[b_orig, b_scratch])
        step2 = Flex(orientation="v", gap=0, children=[
            self.w_target, Line(), quick, Line(), self.w_over, self.w_verify,
            Line()], sizes=[1, 1, 1, 1, 1, 1, "1fr"])
        # step 3: confirm and run
        self.summary = KeyValue(0, 0, 40, pairs=[("", "")] * 7)
        self.r_progress = ProgressBar(0, 0, value=0, style="eighth")
        self.r_status = Line(role="textDim")
        step3 = Flex(orientation="v", children=[self.summary, Line(), self.r_progress,
                                                self.r_status, Line()],
                     sizes=[7, 1, 1, 1, "1fr"])
        self.steps = [step1, step2, step3]
        steps = Flex(orientation="v", children=self.steps)
        self.w_error = Line(role="danger")
        self.b_back = Button(0, 0, t("wiz.back"), on_activate=self.wizard_back)
        self.b_next = Button(0, 0, t("wiz.next"), variant="primary",
                             on_activate=self.wizard_next)
        self.b_restore = Button(0, 0, t("wiz.restore"), variant="primary",
                                on_activate=self.wizard_next)
        nav = Flex(orientation="h", gap=1,
                   children=[self.w_error, self.b_back, self.b_next, self.b_restore],
                   sizes=["1fr", "auto", "auto", "auto"])
        wizard = Flex(orientation="v", frame="box", title=t("wiz.title"), pad=(0, 1),
                      children=[self.stepper, self.wiz_prompt, steps, nav],
                      sizes=[1, 1, "1fr", 1], gap=0)
        # beside it, from 96 columns: the snapshot under the highlight
        self.detail = KeyValue(0, 0, 30, pairs=[("", "")] * 5)
        self.history_title = Line(role="label")
        self.bars = BarChart(0, 0, 30, 6, series=[1], labels=[""])
        side = Flex(orientation="v", frame="box", title=t("side.title"), pad=(0, 1),
                    children=[self.detail, Line(), self.history_title, self.bars],
                    sizes=[5, 1, 1, "1fr"])
        return Grid(columns=["1fr"], rows=["1fr"], join=True, children=[wizard, side],
                    cells=[[0, 0], False],
                    variants=[(96, 0, {"columns": ["1fr", 34], "cells": [[0, 0], [0, 1]]}),
                              (124, 0, {"columns": ["1fr", 44],
                                        "cells": [[0, 0], [0, 1]]})])

    def sync_side(self):
        snap = self.snapshot()
        if snap is None:
            return
        self.detail.pairs = [(t("sum.snap"), snap[0]), (t("sum.job"), snap[1]),
                             (t("snap.kind"), snap[2]),
                             (t("sum.files"), "{:,}".format(snap[3])),
                             (t("sum.from"), snap[5])]
        same = [s_ for s_ in self.state["snaps"] if s_[1] == snap[1]][:8]
        same.reverse()
        self.history_title.set_text(markup.escape(t("side.history", job=snap[1])))
        self.bars.series = [max(0.01, s_[4]) for s_ in same]
        self.bars.labels = [s_[0].split()[0] for s_ in same]

    # ---- views -----------------------------------------------------------------
    def show_view(self, i):
        self.state["view"] = i
        for k, v in enumerate(self.views):
            v.hidden = k != i
        self.root.layout()

    def _view_changed(self, i, app):
        self.show_view(i)
        if app is not None:
            app.invalidate()

    # ---- jobs --------------------------------------------------------------------
    def selected_job(self):
        row = self.table.selected_row()
        return row if row is not None else self.state["jobs"][0]

    def _job_selected(self, idx, app):
        self.state["job_sel"] = idx
        self.sync_run()

    def sync_jobs(self):
        jobs = self.state["jobs"]
        running = sum(1 for j in jobs if j[1] == "running")
        failed = sum(1 for j in jobs if j[1] == "failed")
        total = sum(j[4] for j in jobs if j[1] != "queued")
        parts = []
        if running:
            parts.append("[info]● %s[-]" % markup.escape(t("top.running", n=running)))
        if failed:
            parts.append("[danger]● %s[-]" % markup.escape(t("top.failed", n=failed)))
        parts.append(markup.escape(t("top.protected", size=_size(total))))
        self.status.set_text("  ".join(parts))

    def sync_stores(self):
        used = sum(g.value for g in self.gauges)
        cap = sum(g.hi for g in self.gauges)
        self.total_line.set_text(markup.escape(t("store.total", used="%.1f" % used,
                                                  cap="%d" % cap)))

    # ---- the run -----------------------------------------------------------------
    def running(self):
        return self.worker is not None and not self.worker.done and not self.worker.cancelled

    def plan(self, app, job, kind="backup", files=None, total_gb=None):
        """The steps of one run, planned here from the seeded generators:
        ``[(file index, path, files done, MB done, MB/s)]`` and the file count."""
        st = self.state
        st["runs"] += 1
        rng = simkit.for_app(app).rng("backup", "run", st["runs"])
        n = files or rng.randrange(60, 150)
        sizes = []
        for _ in range(n):
            big = rng.random() < 0.12
            sizes.append(rng.uniform(40, 420) if big else rng.uniform(0.05, 9.0))
        if total_gb:
            scale = total_gb * 1000.0 / sum(sizes)
            sizes = [s * scale for s in sizes]
        src = job[8] if kind == "backup" else st["wiz"]["target"] or job[8]
        paths = ["%s/%s/%s%s%s" % (src.rstrip("/"), rng.choice(_DIRS), rng.choice(_NAMES),
                                   rng.randrange(1, 999), rng.choice(_EXTS))
                 for _ in range(n)]
        steps, rate = [], rng.uniform(260, 420)
        done_mb, idx, left = 0.0, 0, sizes[0]
        while idx < n:
            rate = max(60.0, min(620.0, rate + rng.uniform(-45, 45) + (340 - rate) * 0.05))
            budget = rate * STEP_SECONDS
            while budget > 0 and idx < n:
                take = min(budget, left)
                budget -= take
                left -= take
                done_mb += take
                if left <= 1e-9:
                    idx += 1
                    left = sizes[idx] if idx < n else 0.0
            steps.append((min(idx, n - 1), paths[min(idx, n - 1)], idx, round(done_mb, 1),
                          round(rate, 1)))
        return steps, n, sum(sizes)

    def start_backup(self, app):
        """Run now: back up the job selected in the table."""
        if self.running():
            app.toast(t("toast.busy"), "warning")
            return False
        job = self.selected_job()
        steps, n, mb = self.plan(app, job)
        job[1], job[2], job[5] = "running", 0.0, t("last.now")
        self.log(app, "info", t("log.start", job=job[0], target=job[3]))
        return self.launch(app, "backup", job, steps, n, mb)

    def launch(self, app, kind, job, steps, n, mb, snap=None):
        st = self.state
        self.gate = Gate()
        fault = None
        if kind == "backup" and st["options"]["fault"]:
            fault = int(len(steps) * 0.6)
        run_id = st["runs"]
        st["run"] = {"id": run_id, "kind": kind, "job": job[0], "target": job[3],
                     "files": n, "mb": mb, "done": 0, "mbdone": 0.0, "rate": 0.0,
                     "file": "", "steps": 0, "state": "running", "snap": snap}
        st["history"] = [None] * HISTORY     # the run's line grows in from the right
        self.worker = app.run_worker(
            run_steps, steps, self.gate, fault,
            t("fail.text", target=job[3]),
            on_progress=lambda v, a: self._progress(run_id, v, a),
            on_done=lambda r, a: self._done(run_id, r, a),
            on_error=lambda e, a: self._failed(run_id, e, a))
        # This thread waits for the page's ticks and never ends by itself:
        # under its own name the tour recorder does not wait for it (it
        # waits for threads named as the library names them).
        self.worker.thread.name = PACED_THREAD
        self.sync_jobs()
        self.sync_run()
        return True

    def _current(self, run_id):
        run = self.state.get("run")
        return run is not None and run["id"] == run_id and run["state"] == "running"

    def _progress(self, run_id, step, app):
        if not self._current(run_id):
            return
        run = self.state["run"]
        _idx, path, done, mbdone, rate = step
        run.update(file=path, done=done, mbdone=mbdone, rate=rate)
        run["steps"] += 1
        hist = self.state["history"]
        hist.append(rate)
        del hist[:-HISTORY]
        if run["kind"] == "backup":
            job = self.job_named(run["job"])
            if job is not None:
                job[2] = round(100.0 * mbdone / max(1.0, run["mb"]), 1)
        else:
            self.sync_wizard()
        self.sync_run()

    def _done(self, run_id, result, app):
        if not self._current(run_id):
            return
        run = self.state["run"]
        run["state"] = "done"
        run["done"], run["mbdone"] = run["files"], run["mb"]
        secs = run["steps"] * STEP_SECONDS
        gb = run["mb"] / 1000.0
        if run["kind"] == "backup":
            job = self.job_named(run["job"])
            if job is not None:
                job[1], job[2], job[5] = "ok", 100.0, t("last.just")
            for store in self.state["stores"]:
                if store[0] == run["target"]:
                    store[1] = round(min(store[2], store[1] + gb * 0.4), 1)
            for g in self.gauges:
                if g.name == run["target"]:
                    g.value = self.store_used(g.name)
            self.state["snaps"].insert(0, ["%s %s" % (TODAY.strftime("%a %d %b").replace(
                " 0", " "), self.now_text(app)[:5]), run["job"], t("kind.incr"),
                run["files"], round(gb, 1), run["target"], job[8] if job else "/"])
            self.snaps.rows = self.state["snaps"]
            text = t("toast.done", job=run["job"], size=_size(gb), time=_duration(secs))
            self.log(app, "ok", t("log.done", job=run["job"], files="{:,}".format(
                run["files"]), size=_size(gb), time=_duration(secs)))
        else:
            text = t("toast.restored", files="{:,}".format(run["files"]),
                     target=self.state["wiz"]["target"])
            self.log(app, "ok", text)
        app.toast(text, "success", 4)
        self.sync_stores()
        self.sync_jobs()
        self.sync_run()
        self.sync_wizard()

    def _failed(self, run_id, error, app):
        if not self._current(run_id):
            return
        run = self.state["run"]
        run["state"] = "failed"
        job = self.job_named(run["job"])
        if job is not None and run["kind"] == "backup":
            job[1], job[5] = "failed", t("last.failed")
        self.log(app, "error", t("log.failed", job=run["job"], error=str(error)))
        app.toast(t("toast.failed", job=run["job"], error=str(error)), "danger", 5)
        self.sync_jobs()
        self.sync_run()
        self.sync_wizard()

    def cancel_run(self, app=None, quiet=False):
        """Stop the worker. True when there was a run to stop."""
        if not self.running():
            return False
        self.worker.cancel()
        self.gate.give(1)                   # wake it, so the thread ends now
        run = self.state["run"]
        run["state"] = "cancelled"
        job = self.job_named(run["job"])
        if job is not None and run["kind"] == "backup":
            job[1], job[5] = "warning", t("last.cancelled")
        if not quiet and app is not None:
            self.log(app, "warn", t("log.cancelled", job=run["job"]))
            app.toast(t("toast.cancelled", job=run["job"]), "warning")
        self.sync_jobs()
        self.sync_run()
        self.sync_wizard()
        return True

    def job_named(self, name):
        for j in self.state["jobs"]:
            if j[0] == name:
                return j
        return None

    def store_used(self, name):
        for store in self.state["stores"]:
            if store[0] == name:
                return store[1]
        return 0.0

    def sync_run(self):
        run = self.state.get("run")
        busy = self.running()
        self.cancel_btn.disabled = not busy
        self.run_btn.disabled = busy
        self.chart.series = list(self.state["history"])
        if run is None:
            job = self.selected_job()
            self.run_title.set_text("[accent::b]%s[-]  [textDim]→ %s[-]" % (
                markup.escape(job[0]), markup.escape(job[3])))
            self.file_line.set_text(markup.escape(t("run.idle")))
            self.progress.value = 0
            self.stats.set_text(markup.escape(t("run.idle.stats", source=job[8],
                                                rate="%.0f" % self.state["history"][-1])))
            return
        pct = 100.0 * run["mbdone"] / max(1.0, run["mb"])
        state = run["state"]
        verb = {"running": "", "done": t("run.state.done"),
                "failed": t("run.state.failed"),
                "cancelled": t("run.state.cancelled")}[state]
        role = {"running": "accent", "done": "success", "failed": "danger",
                "cancelled": "warning"}[state]
        self.progress.role = role
        self.progress.value = pct
        tail = "  [%s::b]%s[-]" % (role, markup.escape(verb)) if verb else ""
        self.run_title.set_text("[accent::b]%s[-]  [textDim]→ %s[-]%s" % (
            markup.escape(run["job"]), markup.escape(run["target"]), tail))
        self.file_line.set_text(markup.escape(run["file"] or t("run.starting")))
        left = max(0.0, run["mb"] - run["mbdone"])
        avg = run["mbdone"] / max(STEP_SECONDS, run["steps"] * STEP_SECONDS)
        eta = _duration(left / avg) if (avg > 0 and state == "running") else "–"
        self.stats.set_text(markup.escape(t(
            "run.stats", done="{:,}".format(run["done"]),
            files="{:,}".format(run["files"]), rate="%.0f" % run["rate"],
            mb="%.1f" % (run["mbdone"] / 1000.0), total="%.1f" % (run["mb"] / 1000.0),
            eta=eta)))

    # ---- schedule ----------------------------------------------------------------
    def _repeat_changed(self, i, app):
        self.state["schedule"]["repeat"] = i
        self.sync_schedule()

    def _keep_changed(self, v, app):
        self.state["schedule"]["keep"] = v
        self.sync_schedule()

    def _compress_changed(self, i, app):
        self.state["options"]["compress"] = i

    def poll_schedule(self):
        """Widgets without a change callback, read once per tick."""
        sc, op = self.state["schedule"], self.state["options"]
        new = {"job": self.f_job.sel, "date": self.f_date.date, "time": self.f_time.value,
               "target": self.f_target.sel}
        changed = any(sc.get(k) != v for k, v in new.items())
        sc.update(new)
        op["encrypt"] = self.o_encrypt.checked
        op["fault"] = self.o_fault.checked
        if changed:
            self.sync_schedule()
        return changed

    def schedule_text(self):
        sc = self.state["schedule"]
        repeat = (t("repeat.daily"), t("repeat.weekly"), t("repeat.monthly"))[sc["repeat"]]
        date = sc["date"] or TODAY
        return "%s %s %s" % (repeat.lower(), date.strftime("%d %b").lstrip("0"),
                             sc["time"].strftime("%H:%M"))

    def sync_upcoming(self):
        """The next runs, read off the jobs' schedules."""
        order = {"hourly": 0, "daily": 1, "weekdays": 2, "weekly": 3, "monthly": 4}
        rows = []
        for j in self.state["jobs"]:
            word = j[6].split()[0] if j[6] else ""
            rows.append((order.get(word, 5), j[6], j[0], j[3]))
        rows.sort(key=lambda r: (r[0], r[1]))
        self.upcoming.rows = [[r[1], r[2], r[3]] for r in rows]

    def sync_schedule(self):
        sc = self.state["schedule"]
        date = sc["date"] or TODAY
        self.next_line.set_text(markup.escape(t(
            "sched.next", day=date.strftime("%a %d %b").replace(" 0", " "),
            time=sc["time"].strftime("%H:%M"), target=TARGETS[sc["target"]][0],
            keep=sc["keep"])))

    def save_schedule(self, app):
        self.poll_schedule()
        sc = self.state["schedule"]
        job = self.state["jobs"][sc["job"]]
        job[6] = self.schedule_text()
        job[3] = TARGETS[sc["target"]][0]
        self.sync_upcoming()
        self.log(app, "info", t("log.sched", job=job[0], when=job[6], target=job[3],
                                keep=sc["keep"]))
        app.toast(t("toast.sched", job=job[0]), "success")
        return True

    # ---- wizard --------------------------------------------------------------------
    def _snap_selected(self, idx, app):
        self.state["wiz"]["snap"] = idx
        self.sync_side()

    def _target_typed(self, value, app):
        wiz = self.state["wiz"]
        wiz["target"] = value
        if wiz["error"]:
            wiz["error"] = ""
            self.sync_wizard()

    def snapshot(self):
        snaps = self.state["snaps"]
        i = self.state["wiz"]["snap"]
        return snaps[i] if 0 <= i < len(snaps) else None

    def _set_target(self, value, app):
        self.w_target.value, self.w_target.caret = value, len(value)
        self._target_typed(value, app)

    def _use_original(self, app):
        snap = self.snapshot()
        if snap is not None:
            self._set_target(snap[6], app)

    def _use_scratch(self, app):
        snap = self.snapshot()
        if snap is not None:
            name = snap[1].lower().replace(" ", "-")
            self._set_target("/restore/%s-%s" % (name, snap[0].split()[1]), app)

    def validate(self, app):
        """Errors that keep the wizard on its current step (``Page.validate``)."""
        wiz = self.state["wiz"]
        step = wiz["step"]
        if step == 0 and self.snapshot() is None:
            return [t("err.snap")]
        if step == 1:
            target = wiz["target"].strip()
            if not target:
                return [t("err.empty")]
            if not (target.startswith("/") or target.startswith("\\")
                    or (len(target) > 2 and target[1] == ":")):
                return [t("err.absolute")]
        if step == 2 and self.running():
            return [t("err.busy")]
        return []

    def wizard_next(self, app):
        wiz = self.state["wiz"]
        self.poll_wizard()
        errors = self.validate(app)
        if errors:
            wiz["error"] = errors[0]
            self.sync_wizard()
            return False
        wiz["error"] = ""
        if wiz["step"] < 2:
            wiz["step"] += 1
            self.sync_wizard()
            self.root.layout()
            focus(app, self.w_target if wiz["step"] == 1 else self.b_restore)
            return True
        return self.start_restore(app)

    def wizard_back(self, app):
        wiz = self.state["wiz"]
        if wiz["step"] == 0:
            return False
        wiz["step"] -= 1
        wiz["error"] = ""
        self.sync_wizard()
        return True

    def start_restore(self, app):
        snap = self.snapshot()
        job = self.job_named(snap[1]) or self.state["jobs"][0]
        files = max(40, min(160, snap[3] // 300))
        steps, n, mb = self.plan(app, job, "restore", files=files,
                                 total_gb=max(0.3, min(4.0, snap[4])))
        self.log(app, "info", t("log.restore", snap=snap[0], job=snap[1],
                                target=self.state["wiz"]["target"]))
        rjob = list(job)
        rjob[0], rjob[3] = snap[1], self.state["wiz"]["target"]
        return self.launch(app, "restore", rjob, steps, n, mb, snap=snap[0])

    def poll_wizard(self):
        wiz = self.state["wiz"]
        wiz["overwrite"] = self.w_over.checked
        wiz["verify"] = self.w_verify.checked
        # a plain TextInput calls on_change for a paste only: typing is read here
        if self.w_target.value != wiz["target"]:
            self._target_typed(self.w_target.value, None)

    def sync_wizard(self):
        wiz = self.state["wiz"]
        step = wiz["step"]
        self.stepper.step = step
        for k, s in enumerate(self.steps):
            s.hidden = k != step
        self.wiz_prompt.set_text(markup.escape(t("wiz.p%d" % (step + 1))))
        self.w_error.set_text(("[danger::b]✗[-] [danger]%s[-]" % markup.escape(wiz["error"]))
                              if wiz["error"] else "")
        self.b_back.disabled = step == 0
        self.b_next.hidden = step == 2
        self.b_restore.hidden = step != 2
        snap = self.snapshot()
        self.sync_side()
        if snap is not None:
            yes, no = t("yes"), t("no")
            self.summary.pairs = [
                (t("sum.snap"), snap[0]), (t("sum.job"), snap[1]),
                (t("sum.files"), "{:,}".format(snap[3])), (t("sum.size"), _size(snap[4])),
                (t("sum.from"), snap[5]), (t("sum.to"), wiz["target"] or "–"),
                (t("sum.options"), "%s %s · %s %s" % (
                    t("wiz.overwrite.short"), yes if wiz["overwrite"] else no,
                    t("wiz.verify.short"), yes if wiz["verify"] else no))]
        run = self.state.get("run")
        if run is not None and run["kind"] == "restore":
            pct = 100.0 * run["mbdone"] / max(1.0, run["mb"])
            self.r_progress.value = pct
            self.r_progress.role = {"done": "success", "failed": "danger",
                                    "cancelled": "warning"}.get(run["state"], "accent")
            self.r_status.set_text(markup.escape(t(
                "wiz.r." + run["state"], done="{:,}".format(run["done"]),
                files="{:,}".format(run["files"]))))
        else:
            self.r_progress.value = 0
            self.r_status.set_text(markup.escape(t("wiz.r.idle")))
        if self.root is not None:
            self.root.layout()

    root = None

    # ---- the page's turn ---------------------------------------------------------
    def tick(self, app, now):
        st = self.state
        if self.running():
            if getattr(app, "live", True):
                self.gate.give(1)
            else:
                self.gate.step(self.worker)
        # the scheduler: jobs the sim started move on their own (live only)
        due = st["pulse"].due(now)
        if due:
            rng = st["sched_rng"]
            mine = st["run"]["job"] if self.running() else None
            for j in st["jobs"]:
                if j[1] == "running" and j[0] != mine:
                    j[2] = round(min(100.0, j[2] + rng.uniform(0.5, 3.0) * due), 1)
                    if j[2] >= 100.0:
                        j[1], j[5] = "ok", t("last.just")
                        self.log(app, "ok", t("log.sched.done", job=j[0]))
            self.sync_jobs()
        scheduled = self.poll_schedule()
        self.poll_wizard()
        # False: nothing moved (idle_repaint="auto" composes no frame). The
        # jobs are changed in place, which the library does not see.
        return None if (due or scheduled or self.running()) else False

    def enter(self, app):
        view = self.state["view"]
        focus(app, (self.table, self.tree, self.snaps)[view])

    def escape(self, app):
        """Esc in the wizard goes one step back before it leaves the page."""
        if self.state.get("view") == 2 and self.state["wiz"]["step"] > 0:
            return self.wizard_back(app)
        return False

    def leave(self, app):
        self.cancel_run(app, quiet=True)
        return True


PAGE = PageInfo("backup", order=10, title="@demo.backup.title", blurb="@demo.backup.blurb",
                factory=BackupPage, tags=("backup", "restore", "wizard", "worker", "jobs",
                                          "schedule", "gauge", "progress"))
