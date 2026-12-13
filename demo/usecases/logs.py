"""
logs.py: a log explorer over a live, seeded log feed.

The page keeps every line it has seen (thirty thousand of history at the
start, more arriving live, at most ``MAX_LINES``) and a *view*: the indices
of the lines that pass the level filter and, with "only matches", the
search. Only the rows on screen are ever drawn, so the size of the log does
not cost a frame.

On screen: the level filter (a Segmented: all, info and up, warnings and
up, errors), a regular-expression search with match highlighting, next and
previous match and a badge that turns red on a pattern that does not
compile, the log itself (``LogList``, a widget of this module), a detail
pane for the selected line in a ``SplitPane``, events per minute
(``BarChart``), the rate (``Sparkline``), counts per level and bookmarks.

Live tail: new lines are appended in ``tick`` at a rate that swells and
ebbs. The list follows the newest line until the reader scrolls up; then a
"new lines below" note shows and End (or "Newest") follows again. Pause
stops the feed, so the count stands still.

Time is ``app.clock()``: in a static app no line arrives by itself.
"""
import re

from console_ui import BOLD, i18n, markup
from console_ui.screen import display_width
from console_ui.widgets import Badge, Button, Checkbox, ListBox, Widget, draw_scrollbar
from console_ui.widgets_data import BarChart, Sparkline
from console_ui.widgets_ext import SearchInput, TextView
from console_ui.widgets_layout import Flex, Grid, Segmented, SplitPane

from ..kit import sim as simkit
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["LogsPage", "LogList", "PAGE", "MAX_LINES", "HISTORY_LINES"]

#: Lines of history made when the page first opens.
HISTORY_LINES = 30000
#: Lines kept at most; the oldest go first.
MAX_LINES = 120000
#: The levels the Segmented filter starts at (all, info+, warn+, error).
MIN_LEVELS = (0, 1, 2, 3)
#: Seconds per bucket of the rate sparkline.
RATE_BUCKET = 5
#: Badge width: the badge never changes size.
BADGE_W = 14

#: (seed, lines) -> the history made for it; see ``LogsPage.setup``.
_HISTORY = {}

_LEVEL_N = {lv: i for i, lv in enumerate(simkit.LEVELS)}
_FIELD = re.compile(r"([a-z_]+)=([^\s,:]+)")


def _rate_wave(data):
    """The lines-per-second wave of the feed."""
    return data.wave("logs/rate", parts=((1.0, 420.0), (0.55, 97.0), (0.3, 23.0)),
                     lo=4.0, hi=58.0)


def history(data):
    """``(lines, feed snapshot, rng state, minutes, seconds)``: the
    ``HISTORY_LINES`` lines the page starts with for the seed of ``data``
    (a ``demo.kit.sim.Sim``), and the per-minute and per-bucket counts. Made
    once per process and kept (one seed at a time). Safe to call from a
    worker thread: it makes generators of its own, and two callers at once
    make the same history."""
    key = (data.seed, HISTORY_LINES)
    made = _HISTORY.get(key)
    if made is not None:
        return made
    feed = data.logs("explorer")
    rng = data.rng("logs", "rate")
    wave = _rate_wave(data)
    lines, minutes, seconds = [], {}, {}
    for _ in range(HISTORY_LINES):
        rate = wave.at(feed.time)
        lines.append(feed.next(rng.expovariate(rate)))
    for ln in lines:                    # as LogsPage.count
        minute = int(ln.time // 60)
        minutes[minute] = minutes.get(minute, 0) + 1
        bucket = int(ln.time // RATE_BUCKET)
        seconds[bucket] = seconds.get(bucket, 0) + 1
    made = (tuple(lines), feed.snapshot(), rng.getstate(), minutes, seconds)
    _HISTORY.clear()                    # one seed at a time is kept
    _HISTORY[key] = made
    return made


def warm(app):
    """Make the history ahead of the page's first build (a worker of a live
    app calls this after the first frame; see ``demo.home.WARM_UP``)."""
    history(simkit.Sim(simkit.for_app(app).seed))


def t(key, **kw):
    return i18n.t("demo.logs." + key, **kw)


def _n(v):
    return "{:,}".format(v)


# --------------------------------------------------------------------------- #
class LogList(Widget):
    """The log, one row per line of the page's view, drawn only where it
    shows. Columns: bookmark mark, time, level, source (when there is
    room), message; matches of the search are marked.

    Keys: arrows, PgUp/PgDn, Home/End move the selection (End follows the
    tail again), ``b`` bookmarks the line, ``]`` / ``[`` go to the next /
    previous bookmark, ``n`` / ``N`` to the next / previous match, ``p``
    pauses, ``/`` goes to the search box. A click selects; a click in the
    first column toggles the bookmark; the wheel scrolls."""

    kind = "loglist"
    stretch = "both"
    min_wh = (12, 3)

    def __init__(self, page):
        super().__init__(0, 0, 40, 10)
        self.page = page
        self.sel = 0
        self.top = 0
        self.follow = True
        self.title = ""

    # -- geometry --------------------------------------------------------------
    def inner(self):
        return self.x + 1, self.y + 1, max(0, self.w - 2), max(0, self.h - 2)

    def visible(self):
        return max(1, self.h - 2)

    def clamp(self):
        n = len(self.page.view)
        vis = self.visible()
        if self.follow:
            self.sel = max(0, n - 1)
        self.sel = max(0, min(self.sel, n - 1))
        top = min(self.top, self.sel)
        top = max(top, self.sel - vis + 1)
        self.top = max(0, min(top, max(0, n - vis)))

    def select(self, idx, app=None, center=False):
        """Select row ``idx``; ``center`` scrolls it to the middle of the
        view (a jump), else the view moves as little as it must."""
        n = len(self.page.view)
        self.sel = max(0, min(int(idx), n - 1))
        self.follow = n == 0 or self.sel >= n - 1
        if center:
            vis = self.visible()
            self.top = max(0, min(self.sel - vis // 2, n - vis))
        self.clamp()
        self.page.selected(app)

    # -- drawing ---------------------------------------------------------------
    def draw(self, scr, t_, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 3 or h < 3:
            return
        br = "accent" if focused else "border"
        scr.box(x, y, w, h, br, "winBg2")
        if self.title:
            scr.text(x + 2, y, " %s " % self.title, "title", "winBg2", BOLD,
                     clip=max(0, w - 4), ellipsis=True)
        page = self.page
        self.clamp()
        ix, iy, iw, ih = self.inner()
        iw -= 1                                  # the scrollbar column
        view, lines = page.view, page.lines
        marks, rx = page.state["marks"], page.regex
        wide = iw >= 64
        for r in range(ih):
            idx = self.top + r
            yy = iy + r
            if idx >= len(view):
                scr.fill(ix, yy, iw, 1, " ", "text", "winBg2")
                continue
            ln = lines[view[idx]]
            on = idx == self.sel
            bg = "selBg" if on else "winBg2"
            fg = "selFg" if on else "text"
            scr.fill(ix, yy, iw, 1, " ", fg, bg)
            if ln.seq in marks:
                scr.put(ix, yy, "◆", "selFg" if on else "accent", bg, BOLD)
            col = ix + 2
            scr.text(col, yy, ln.stamp[:8], "selFg" if on else "textMuted", bg)
            col += 9
            role = "selFg" if on else simkit.LEVEL_ROLES[ln.level]
            scr.text(col, yy, ln.level[:5].ljust(5), role, bg,
                     BOLD if ln.level in ("WARN", "ERROR") else 0)
            col += 6
            if wide:
                scr.text(col, yy, ln.source[:9], "selFg" if on else "textDim", bg)
                col += 10
            room = ix + iw - col
            if room <= 0:
                continue
            msg = ln.text
            scr.text(col, yy, msg, fg, bg, BOLD if on else 0, clip=room, ellipsis=True)
            if rx is not None:
                shown = scr.fit(msg, room, ellipsis=True)
                for m in rx.finditer(shown):
                    a, b = m.start(), m.end()
                    if b > a:
                        scr.text(col + display_width(shown[:a]), yy, shown[a:b],
                                 "selFg" if on else "hotkey", "selBg" if not on else bg,
                                 BOLD)
        draw_scrollbar(scr, x + w - 1, iy, ih, len(view), ih, self.top, focused)

    # -- input -----------------------------------------------------------------
    def on_key(self, key, app):
        page = self.page
        n, vis = len(page.view), self.visible()
        step = {"UP": -1, "DOWN": 1, "PGUP": -vis, "PGDN": vis}.get(key)
        if step is not None:
            self.select(self.sel + step, app)
            return True
        if key == "HOME":
            self.select(0, app)
            return True
        if key in ("END", "G"):
            page.newest(app)
            return True
        if key == "b":
            page.toggle_mark(app)
            return True
        if key in ("]", "["):
            page.jump_mark(1 if key == "]" else -1, app)
            return True
        if key in ("n", "N"):
            page.find(1 if key == "n" else -1, app)
            return True
        if key == "p":
            page.toggle_pause(app)
            return True
        if key == "/":
            return focus(app, page.search)
        return n == 0 and key in ("ENTER",)

    def on_click(self, app, lx, ly, btn=0):
        r = ly - 1
        if not 0 <= r < self.visible() or btn:
            return
        idx = self.top + r
        if idx >= len(self.page.view):
            return
        self.select(idx, app)
        if lx == 1:
            self.page.toggle_mark(app)

    def on_wheel(self, d, app):
        n, vis = len(self.page.view), self.visible()
        self.top = max(0, min(max(0, n - vis), self.top + 3 * d))
        if self.sel < self.top:
            self.sel = self.top
        elif self.sel >= self.top + vis:
            self.sel = self.top + vis - 1
        self.follow = self.sel >= n - 1 and d > 0
        self.page.selected(app)
        return True


# --------------------------------------------------------------------------- #
class LogsPage(DemoPage):
    """The log explorer; see the module text."""

    title = "@demo.logs.title"
    help = "@demo.logs.help"
    min_size = (76, 18)
    tick_interval = 0.1

    app = None
    lines = ()
    view = ()
    regex = None
    root = None

    # ---- state ---------------------------------------------------------------
    def setup(self, app):
        st = self.state
        if st.get("ready"):
            self.lines = st["lines"]
            return
        data = simkit.for_app(app)
        feed = data.logs("explorer")
        rng = data.rng("logs", "rate")
        wave = _rate_wave(data)
        st.update(ready=True, feed=feed, rng=rng, wave=wave,
                  last=app.clock(), carry=0.0, paused=False, level=0, query="",
                  only=False, marks={}, sel_seq=None, follow=True, unseen=0,
                  rates=[], minutes={}, seconds={})
        # The history is the same for every page object of one seed (a
        # thumbnail on Home, the page itself, a nested demo): made once per
        # process, then copied, with the generators put where it ended.
        kept, feed_at, rng_at, minutes, seconds = history(data)
        lines = list(kept)
        feed.restore(feed_at)
        rng.setstate(rng_at)
        st["minutes"], st["seconds"] = dict(minutes), dict(seconds)
        st["lines"] = lines
        self.lines = lines

    def count(self, ln):
        st = self.state
        minute = int(ln.time // 60)
        st["minutes"][minute] = st["minutes"].get(minute, 0) + 1
        bucket = int(ln.time // RATE_BUCKET)
        st["seconds"][bucket] = st["seconds"].get(bucket, 0) + 1

    # ---- the view --------------------------------------------------------------
    def passes(self, ln):
        if _LEVEL_N[ln.level] < self.state["level"]:
            return False
        if self.state["only"] and self.regex is not None:
            return self.regex.search(ln.text) is not None
        return True

    def rebuild(self):
        """The view from scratch, keeping the selection on its line."""
        keep = self.state.get("sel_seq")
        lines = self.lines
        level = self.state["level"]
        rx = self.regex if self.state["only"] else None
        if rx is None:
            self.view = [i for i, ln in enumerate(lines) if _LEVEL_N[ln.level] >= level]
        else:
            self.view = [i for i, ln in enumerate(lines)
                         if _LEVEL_N[ln.level] >= level and rx.search(ln.text)]
        self.matches = (sum(1 for i in self.view if self.regex.search(lines[i].text))
                        if self.regex is not None else 0)
        lst = self.list
        if lst is not None:
            if keep is not None and not lst.follow:
                lst.sel = self.index_of(keep)
            lst.clamp()
        self.sync()

    def index_of(self, seq):
        """Position in the view of the line ``seq`` (or of the nearest one
        after it)."""
        view, lines = self.view, self.lines
        lo, hi = 0, len(view)
        while lo < hi:                          # seq grows with the index
            mid = (lo + hi) // 2
            if lines[view[mid]].seq < seq:
                lo = mid + 1
            else:
                hi = mid
        return min(lo, max(0, len(view) - 1))

    def ingest(self, app, n):
        """Append ``n`` new lines from the feed (nothing while paused)."""
        st = self.state
        if st["paused"] or n <= 0:
            return 0
        feed, rng, wave = st["feed"], st["rng"], st["wave"]
        lines = self.lines
        base = len(lines)
        new = []
        for _ in range(n):
            ln = feed.next(rng.expovariate(wave.at(feed.time)))
            lines.append(ln)
            self.count(ln)
            new.append(ln)
        added = 0
        for k, ln in enumerate(new):
            if self.passes(ln):
                self.view.append(base + k)
                added += 1
                if self.regex is not None and self.regex.search(ln.text):
                    self.matches += 1
        if len(lines) > MAX_LINES:              # drop the oldest quarter at once
            cut = len(lines) - MAX_LINES + MAX_LINES // 4
            del lines[:cut]
            self.rebuild()
        elif self.list is not None and not self.list.follow:
            st["unseen"] += added
        return n

    # ---- the page --------------------------------------------------------------
    list = search = None
    matches = 0

    def content(self, app):
        self.app = app
        self.setup(app)
        st = self.state
        self.compile(st["query"])
        self.levels = Segmented(0, 0, [t("lv.all"), t("lv.info"), t("lv.warn"),
                                       t("lv.error")], sel=st["level"],
                                on_change=self._level_changed)
        self.search = SearchInput(0, 0, w=24, value=st["query"],
                                  placeholder=t("search.hint"),
                                  on_change=self._typed, on_submit=self._submitted)
        self.badge = Badge(0, 0, " " * BADGE_W, role="textMuted")
        self.only = Checkbox(0, 0, t("only"), checked=st["only"])
        toolbar = Flex(orientation="h", gap=1,
                       children=[self.levels, self.search, self.badge, self.only],
                       sizes=["auto", "1fr", "auto", "auto"])

        self.list = LogList(self)
        self.list.follow = st["follow"]
        self.detail = TextView(0, 0, 40, 6, markup="tags", title=t("detail.title"))
        self.split = SplitPane(0, 0, 60, 20, orientation="v", ratio=st.get("ratio", 0.74),
                               first=self.list, second=self.detail, min_size=(5, 4))

        # the rate, twice: a row of its own on a narrow screen, in the side panel
        self.rate_line = Line(role="accent")
        self.spark_row = Sparkline(0, 0, 20)
        rate_row = Flex(orientation="h", gap=1, children=[self.rate_line, self.spark_row],
                        sizes=[22, "1fr"])
        self.side_rate = Line(role="accent")
        self.spark = Sparkline(0, 0, 20)
        self.bars_title = Line(role="label")
        self.bars = BarChart(0, 0, 24, 6, series=[1])
        self.bars_axis = Line(role="textMuted")
        self.counts_title = Line(role="label")
        self.counts = [Line(), Line()]
        self.marks_title = Line(role="label")
        self.marks = ListBox(0, 0, [], w=24, h=4, on_select=self._mark_picked)
        self.marks.frame = "none"
        side = Flex(orientation="v", frame="box", title=t("side.title"), pad=(0, 1),
                    children=[self.side_rate, self.spark, Line(), self.bars_title,
                              self.bars, self.bars_axis, Line(),
                              self.counts_title] + self.counts
                    + [Line(), self.marks_title, self.marks],
                    sizes=[1, 1, 1, 1, "2fr", 1, 1, 1, 1, 1, 1, 1, "1fr"])

        self.state_line = Line(role="textDim")
        self.b_pause = Button(0, 0, t("pause"), on_activate=self.toggle_pause)
        self.b_resume = Button(0, 0, t("resume"), variant="primary",
                               on_activate=self.toggle_pause)
        self.b_newest = Button(0, 0, t("newest"), on_activate=self.newest)
        bottom = Flex(orientation="h", gap=1,
                      children=[self.state_line, self.b_newest, self.b_pause, self.b_resume],
                      sizes=["1fr", "auto", "auto", "auto"])

        base = [[0, 0], [1, 0], [2, 0], False, [3, 0]]
        wide = [[0, 0, 1, 2], False, [1, 0], [1, 1], [2, 0, 1, 2]]
        self.root = Grid(fill=True, pad=(0, 1), columns=["1fr"], rows=[1, 1, "1fr", 1],
                         children=[toolbar, rate_row, self.split, side, bottom],
                         cells=base, gap=(0, 1),
                         variants=[(94, 0, {"columns": ["1fr", 30], "rows": [1, "1fr", 1],
                                            "cells": wide}),
                                   (124, 0, {"columns": ["1fr", 38], "rows": [1, "1fr", 1],
                                             "cells": wide})])
        self.rebuild()
        if st["sel_seq"] is not None and not self.list.follow:
            self.list.sel = self.index_of(st["sel_seq"])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self.list.clamp()
        self.selected(app)
        self.sync()
        return [Backdrop(), self.root]

    def enter(self, app):
        focus(app, self.list)

    # ---- what the widgets call -------------------------------------------------
    def compile(self, text):
        """Compile the search. Returns the error text, or '' (no search or a
        good one)."""
        self.regex = None
        if not text:
            return ""
        try:
            self.regex = re.compile(text, re.IGNORECASE)
        except re.error as e:
            return str(e)
        if self.regex.search("") is not None and not self.regex.pattern.strip("^$"):
            self.regex = None                   # matches nothing visible: no marks
        return ""

    def _typed(self, value, app):
        st = self.state
        st["query"] = value
        st["error"] = self.compile(value)
        self.rebuild()

    def _submitted(self, value, app):
        self.find(1, app)

    def _level_changed(self, i, app):
        self.state["level"] = i
        self.rebuild()

    def _mark_picked(self, idx, app):
        marks = sorted(self.state["marks"])
        if 0 <= idx < len(marks):
            self.goto_seq(marks[idx], app)

    def selected(self, app=None):
        """The list's selection moved: remember it, fill the detail pane."""
        lst, st = self.list, self.state
        st["follow"] = lst.follow
        if lst.follow:
            st["unseen"] = 0
        self.sync_state()
        if not self.view:
            st["sel_seq"] = None
            self.detail.set_lines([t("detail.none")])
            return
        ln = self.lines[self.view[lst.sel]]
        st["sel_seq"] = ln.seq
        role = simkit.LEVEL_ROLES[ln.level]
        fields = _FIELD.findall(ln.text)
        esc = markup.escape
        rows = ["[%s::b]%s[-]  [textDim]%s · %s · #%s[-]%s" % (
            role, ln.level, esc(ln.stamp), esc(ln.source), _n(ln.seq),
            ("  [accent::b]◆ %s[-]" % esc(t("detail.marked"))) if ln.seq in st["marks"]
            else ""),
            esc(ln.text)]
        if fields:
            rows.append("[textMuted]%s[-] %s" % (esc(t("detail.fields")), "  ".join(
                "[label]%s[-]=[accent]%s[-]" % (esc(k), esc(v)) for k, v in fields)))
        # the lines around it in the whole log, whatever the filter hides
        at = self.view[lst.sel]
        around = []
        for i in range(max(0, at - 2), min(len(self.lines), at + 3)):
            other = self.lines[i]
            mark = "▶" if i == at else " "
            around.append("[textMuted]%s %s %-5s %s[-]" % (
                mark, esc(other.stamp[:8]), other.level, esc(other.text)))
        rows.append("[label]%s[-]" % esc(t("detail.context")))
        rows.extend(around)
        self.detail.set_lines(rows)
        self.detail.title = t("detail.line", n=_n(ln.seq))

    def goto_seq(self, seq, app=None):
        """Select the line ``seq`` (or the nearest one shown after it)."""
        if not self.view:
            return False
        self.list.follow = False
        self.list.select(self.index_of(seq), app, center=True)
        return True

    def newest(self, app=None):
        self.list.follow = True
        self.list.clamp()
        self.state["unseen"] = 0
        self.selected(app)
        self.sync()
        return True

    def toggle_pause(self, app=None):
        st = self.state
        st["paused"] = not st["paused"]
        st["last"] = self.app.clock() if self.app is not None else st["last"]
        st["carry"] = 0.0
        self.sync()
        return True

    def toggle_mark(self, app=None):
        if not self.view:
            return False
        ln = self.lines[self.view[self.list.sel]]
        marks = self.state["marks"]             # seq -> what the list shows
        if ln.seq in marks:
            del marks[ln.seq]
        else:
            marks[ln.seq] = "%s %-5s %s" % (ln.stamp[:8], ln.level, ln.source)
        self.selected(app)
        self.sync()
        return True

    def jump_mark(self, d, app=None):
        marks = sorted(self.state["marks"])
        if not marks or not self.view:
            return False
        cur = self.lines[self.view[self.list.sel]].seq
        later = [m for m in marks if (m > cur if d > 0 else m < cur)]
        seq = (later[0] if d > 0 else later[-1]) if later else (marks[0] if d > 0 else marks[-1])
        return self.goto_seq(seq, app)

    def find(self, d, app=None):
        """Select the next (``d`` 1) or previous (-1) line that matches the
        search, wrapping around. False when nothing matches."""
        rx, view, lines = self.regex, self.view, self.lines
        if rx is None or not view:
            return False
        n = len(view)
        start = self.list.sel
        for k in range(1, n + 1):
            i = (start + d * k) % n
            if rx.search(lines[view[i]].text):
                self.list.follow = False
                self.list.select(i, app, center=True)
                return True
        return False

    # ---- what the page shows -----------------------------------------------------
    def sync(self):
        if self.list is None:
            return
        self.sync_state()
        self.sync_stats()

    def sync_state(self):
        """Badge, the list's caption, the state line and its buttons."""
        st = self.state
        lst = self.list
        if lst is None:
            return
        # the badge: matches, or the error of a pattern that does not compile
        err = st.get("error", "")
        if err:
            text, role = "✗ " + t("badge.bad"), "danger"
        elif self.regex is not None:
            text, role = t("badge.matches", n=_n(self.matches)), (
                "info" if self.matches else "warning")
        else:
            text, role = t("badge.lines", n=_n(len(self.view))), "textMuted"
        self.badge.text_ = text[:BADGE_W].center(BADGE_W)
        self.badge.role = role
        self.badge.tooltip = err or None
        # the list's caption and the state line
        lst.title = t("list.title", shown=_n(len(self.view)), total=_n(len(self.lines)))
        if st["paused"]:
            state = "[warning::b]❚❚ %s[-]" % markup.escape(t("st.paused"))
        elif lst.follow:
            state = "[success::b]● %s[-]" % markup.escape(t("st.live"))
        elif st["unseen"]:
            state = "[info::b]↓ %s[-]" % markup.escape(t("st.scrolled", n=_n(st["unseen"])))
        else:
            state = "[info::b]↑ %s[-]" % markup.escape(t("st.held"))
        keys = markup.escape(t("st.keys"))
        self.state_line.set_text("%s  [textMuted]%s[-]" % (state, keys))
        self.b_pause.hidden = st["paused"]
        self.b_resume.hidden = not st["paused"]
        self.b_newest.disabled = lst.follow

    def sync_stats(self):
        """Rate, events per minute, level counts and bookmarks."""
        st = self.state
        secs = st["seconds"]
        last = self.lines[-1].time if self.lines else 0.0
        b_now = int(last // RATE_BUCKET)
        rates = [secs.get(b, 0) / float(RATE_BUCKET) for b in range(b_now - 39, b_now + 1)]
        rate = rates[-2] if len(rates) > 1 else 0.0       # the last full bucket
        text = t("rate", n="%.1f" % rate)
        for line in (self.rate_line, self.side_rate):
            line.set_text(markup.escape(text))
        self.spark.values = rates
        self.spark_row.values = rates
        mins = st["minutes"]
        m_now = int(last // 60)
        width = max(4, self.bars.w // 2)
        keys_ = list(range(m_now - width + 1, m_now + 1))
        self.bars.series = [mins.get(m, 0) for m in keys_]
        self.bars_title.set_text(markup.escape(t("bars.title", n=_n(max(self.bars.series)))))
        self.counts_title.set_text(markup.escape(t("counts.title", n=_n(5000))))
        self.bars_axis.set_text(markup.escape(t("bars.axis", a=_hm(keys_[0] * 60),
                                                b=_hm(keys_[-1] * 60))))
        per = {lv: 0 for lv in simkit.LEVELS}
        for ln in self.lines[-5000:]:
            per[ln.level] += 1
        lv = simkit.LEVELS
        self.counts[0].set_text("[%s]● %s %s[-]   [%s]● %s %s[-]" % (
            simkit.LEVEL_ROLES[lv[0]], lv[0], _n(per[lv[0]]),
            simkit.LEVEL_ROLES[lv[1]], lv[1], _n(per[lv[1]])))
        self.counts[1].set_text("[%s]● %s %s[-]    [%s::b]● %s %s[-]" % (
            simkit.LEVEL_ROLES[lv[2]], lv[2], _n(per[lv[2]]),
            simkit.LEVEL_ROLES[lv[3]], lv[3], _n(per[lv[3]])))
        marks = sorted(st["marks"])
        self.marks_title.set_text(markup.escape(t("marks.title", n=len(marks))))
        self.marks.items = [st["marks"][seq] for seq in marks] or [t("marks.none")]

    # ---- the page's turn ---------------------------------------------------------
    def tick(self, app, now):
        st = self.state
        only = self.only.checked
        if only != st["only"]:
            st["only"] = only
            self.rebuild()
        if self.split is not None:
            st["ratio"] = self.split.ratio
        elapsed = now - st["last"]
        st["last"] = now
        if st["paused"] or elapsed <= 0:
            return
        want = st["wave"].at(st["feed"].time) * min(elapsed, 1.0) + st["carry"]
        n = int(want)
        st["carry"] = want - n
        if n:
            self.ingest(app, n)
            if self.list.follow:
                self.list.clamp()
                self.selected(app)
            self.sync()

    def escape(self, app):
        """Esc clears the search before it leaves the page."""
        if self.state.get("query"):
            self.search.value, self.search.caret = "", 0
            self._typed("", app)
            return True
        return False


def _hm(seconds):
    s = int(seconds) % 86400
    return "%02d:%02d" % (s // 3600, s // 60 % 60)


PAGE = PageInfo("logs", order=20, title="@demo.logs.title", blurb="@demo.logs.blurb",
                factory=LogsPage, tags=("log", "tail", "regex", "search", "filter",
                                        "bookmark", "sparkline", "barchart", "splitpane"))
