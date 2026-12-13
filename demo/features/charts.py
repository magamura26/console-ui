"""
charts.py: every chart widget, live.

Six boxes in a ``Grid``: a ``LineChart`` with three live series, a grouped
``BarChart`` of the same series in four windows, ``Sparkline`` and ``Gauge``
rows, every ``ProgressBar`` style, a ``Canvas`` drawing a Lissajous figure
by code and a ``Canvas`` the viewer draws on with the mouse (left button
draws, right button erases).

Above them: the data source (sine mix, random walk, sawtooth), a speed
slider and a live switch. ``Slider`` and ``Toggle`` have no change callback,
so ``tick`` reads them. Everything moves by the app clock (``app.clock()``):
with the frozen clock of ``demo.build(static=True)`` nothing moves and the
first frame is the same on every run. The data comes from
``sim.for_app(app)``.
"""
import math

from console_ui import i18n
from console_ui.widgets import Button, Label, ProgressBar, Slider, Toggle
from console_ui.widgets_data import BarChart, Canvas, Gauge, LineChart, Sparkline
from console_ui.widgets_layout import Flex, Grid, Segmented

from demo.kit import sim as _sim
from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["ChartsPage", "DrawCanvas", "Lissajous", "Feed", "SOURCES", "PAGE"]

#: Data sources, in the order of the segmented control.
SOURCES = ("sine", "walk", "saw")
#: Samples per line.
SAMPLES = 60
#: Series names (also the i18n keys under demo.charts.series.).
SERIES = ("api", "db", "cache")
#: Sparkline and gauge rows.
METRICS = ("cpu", "mem", "disk", "net")
#: ProgressBar variants: (style, label, show_pct, role, text key or None).
BARS = (("block", "after", True, "accent", None),
        ("eighth", "after", True, "info", None),
        ("block", "inside", True, "success", None),
        ("eighth", "inside", True, "warning", "files"),
        ("eighth", "after", False, "danger", None))
#: Longest step of the clock taken in one tick (a page that was away does
#: not jump).
MAX_DT = 0.5


class Feed:
    """The three series of the line and bar charts, from one of three
    sources. ``advance(dt, speed)`` moves time on; ``lines()`` is the
    current window of ``SAMPLES`` values per series."""

    def __init__(self, sim):
        self.phase = 0.0
        self.waves = [sim.wave("charts." + name, lo=8, hi=92) for name in SERIES]
        self.walks = [sim.walk("charts." + name, n=SAMPLES, step=5.0) for name in SERIES]
        self._carry = 0.0

    def advance(self, dt, speed, source):
        self.phase += dt * speed
        if source == "walk":
            self._carry += dt * speed * 6.0
            steps = int(self._carry)
            self._carry -= steps
            for w in self.walks:
                w.step(steps)

    def lines(self, source):
        if source == "walk":
            return [list(w.values) for w in self.walks]
        if source == "saw":
            out = []
            for k in range(len(SERIES)):
                period = 6.0 + 3.0 * k
                vals = []
                for i in range(SAMPLES):
                    t = self.phase * 4.0 - (SAMPLES - 1 - i) * 0.5 + k * 2.0
                    vals.append(round(10 + 80 * ((t % period) / period), 2))
                out.append(vals)
            return out
        return [w.series(SAMPLES, dt=0.35, t=self.phase * 3.0) for w in self.waves]


class DrawCanvas(Canvas):
    """A ``Canvas`` drawn on with the mouse: the left button draws a line
    along the pointer, the right button erases a 3 x 3 cell patch.
    ``cells`` may be handed in, so a drawing survives a remount."""

    stretch = "both"

    def __init__(self, x, y, w=20, h=5, cells=None):
        super().__init__(x, y, w, h)
        if cells is not None:
            self.cells = cells
        self._last = None
        self._erase = False

    def _dot(self, lx, ly):
        return lx * 2, ly * 4 + 1

    def on_click(self, app, lx, ly, btn=0):
        self._erase = btn == 2
        self._last = self._dot(lx, ly)
        self._ink(*self._last)

    def on_drag(self, app, lx, ly):
        here = self._dot(lx, ly)
        if self._last is None:
            self._last = here
        for px, py in _line(self._last, here):
            self._ink(px, py)
        self._last = here

    def on_release(self, app, lx, ly):
        self._last = None

    def _ink(self, px, py):
        if self._erase:
            for dx in range(-3, 4):
                for dy in range(-4, 5):
                    self.unplot(px + dx, py + dy)
        else:
            self.plot(px, py)
            self.plot(px + 1, py)

    def wipe(self):
        """Clear the drawing in place (the dict is shared with page state)."""
        self.cells.clear()

    #: Shown in the middle while nothing is drawn.
    hint = ""

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        if not self.cells and self.hint and self.w > 2 and self.h > 0:
            scr.text_center(self.x, self.y + self.h // 2, self.w, self.hint, "textMuted",
                            "winBg", 0, clip=self.w, ellipsis=True)


def _line(a, b):
    """Dots of the straight line from ``a`` to ``b``."""
    (x0, y0), (x1, y1) = a, b
    n = max(abs(x1 - x0), abs(y1 - y0), 1)
    return [(round(x0 + (x1 - x0) * k / n), round(y0 + (y1 - y0) * k / n))
            for k in range(n + 1)]


class Lissajous(Canvas):
    """A ``Canvas`` that draws ``x = sin(a t + phase)``, ``y = sin(b t)``
    for its own size on every draw; ``phase`` is moved by the page."""

    stretch = "both"
    ROLE = "info"

    def __init__(self, x, y, w=20, h=5, a=3, b=2):
        super().__init__(x, y, w, h)
        self.a, self.b, self.phase = a, b, 0.0

    def draw(self, scr, t, app, focused):
        self.cells = {}
        pw, ph = self.w * 2, self.h * 4
        if pw > 2 and ph > 2:
            steps = max(120, (pw + ph) * 6)
            for k in range(steps + 1):
                u = 2 * math.pi * k / steps
                x = (math.sin(self.a * u + self.phase) + 1) / 2 * (pw - 1)
                y = (math.sin(self.b * u) + 1) / 2 * (ph - 1)
                self.plot(int(round(x)), int(round(y)))
        super().draw(scr, t, app, focused)


def _spaced(rows, cols):
    """Grid cells for ``rows`` x ``cols`` children with an empty row
    between two rows of them."""
    return [[2 * r, c] for r in range(rows) for c in range(cols)]


def _box(title, children, sizes=None, gap=0):
    return Flex(orientation="v", frame="box", pad=(0, 1), title=title, gap=gap,
                children=children, sizes=sizes)


class ChartsPage(DemoPage):
    """Six chart boxes and the controls that drive them."""

    title = "@demo.charts.title"
    help = "@demo.charts.help"
    min_size = (72, 20)
    tick_interval = 0.1

    app = None
    line = bars = source = speed = live = draw = liss = status = None
    sparks = gauges = progress = ()

    def feed(self, app):
        f = self.state.get("feed")
        if f is None:
            f = self.state["feed"] = Feed(_sim.for_app(app))
            data = _sim.for_app(app)
            self.state["metrics"] = [data.walk("charts.m." + m, n=40, step=7.0)
                                     for m in METRICS]
            self.state["last"] = None
            self.state["carry"] = 0.0
        return f

    def source_key(self):
        return SOURCES[self.state.get("source", 0)]

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.feed(app)
        self.source = Segmented(0, 0, [t("demo.charts.source." + s) for s in SOURCES],
                                sel=self.state.get("source", 0), on_change=self._source)
        self.source.tooltip = t("demo.charts.tip.source")
        self.speed = Slider(0, 0, value=self.state.get("speed", 3), lo=1, hi=10, w=16,
                            unit="x")
        self.speed.tooltip = t("demo.charts.tip.speed")
        self.live = Toggle(0, 0, on=self.state.get("live", True))
        self.live.tooltip = t("demo.charts.tip.live")
        self.status = Line(role="textMuted", align="right", whole=True)
        toolbar = Flex(orientation="h", gap=1, children=[
            self.source, Label(0, 0, " " + t("demo.charts.speed"), role="label"), self.speed,
            Label(0, 0, " " + t("demo.charts.live"), role="label"), self.live, self.status],
            sizes=["auto", "auto", 16, "auto", 6, "1fr"])

        self.line = LineChart(0, 0, 30, 8, series=[[0, 0]] * 3,
                              labels=[t("demo.charts.series." + s) for s in SERIES],
                              y_range=[0, 100])
        self.bars = BarChart(0, 0, 24, 6, series=[[0, 0, 0]] * 4,
                             labels=[t("demo.charts.window.%d" % k) for k in range(4)])
        self.sparks = [Sparkline(0, 0, 10, values=[0, 1]) for _ in METRICS]
        self.gauges = [Gauge(0, 0, 10, value=0) for _ in METRICS]
        cells = []
        for m, sp, g in zip(METRICS, self.sparks, self.gauges):
            cells += [Label(0, 0, t("demo.charts.metric." + m), role="label"), sp, g]
        meters = Grid(columns=[5, "1fr", "1fr"], gap=(0, 1), children=cells,
                      variants=[(0, 2 * len(METRICS) - 1, {"rows": [1, 1] * len(METRICS),
                                                           "cells": _spaced(len(METRICS), 3)})])
        self.progress = []
        rows = []
        for style, label, pct, role, text in BARS:
            bar = ProgressBar(0, 0, value=40, w=20, role=role, show_pct=pct, label=label,
                              style=style)
            bar.text_key = text
            self.progress.append(bar)
            rows.append(bar)
        # One row apart when the box is tall enough, packed when it is not.
        n = len(rows)
        bars = Grid(columns=["1fr"], rows=[1] * n, children=rows,
                    variants=[(0, 2 * n - 1, {"rows": [1] * (2 * n - 1),
                                              "cells": [[2 * k, 0] for k in range(n)]})])
        self.draw = DrawCanvas(0, 0, 20, 5, cells=self.state.setdefault("ink", {}))
        self.draw.tooltip = t("demo.charts.tip.draw")
        self.draw.hint = t("demo.charts.draw.hint")
        clear = Button(0, 0, t("demo.charts.clear"), on_activate=self._clear, style="flat")
        self.liss = Lissajous(0, 0, 20, 5)

        boxes = [
            _box(t("demo.charts.box.line"), [self.line]),
            _box(t("demo.charts.box.bars"), [self.bars]),
            _box(t("demo.charts.box.liss"), [self.liss]),
            _box(t("demo.charts.box.meters"), [meters]),
            _box(t("demo.charts.box.progress"), [bars]),
            _box(t("demo.charts.box.draw"), [self.draw, clear], sizes=["1fr", 1]),
        ]
        self.refresh()
        grid = Grid(fill=True, columns=["1fr", "1fr", "1fr"], rows=[1, "1fr", "1fr"],
                    gap=(0, 1), children=[toolbar] + boxes,
                    cells=[[0, 0, 1, 3], [1, 0], [1, 1], [1, 2], [2, 0], [2, 1], [2, 2]],
                    variants=[(120, 34, {"columns": ["2fr", "1fr", "1fr"]})])
        return [Backdrop(), grid]

    def leave(self, app):
        self.state["speed"] = self.speed.value
        self.state["live"] = self.live.on

    # ---- controls -----------------------------------------------------------
    def _source(self, idx, app):
        self.state["source"] = idx
        self.refresh()

    def _clear(self, app):
        self.draw.wipe()
        self.draw.invalidate()

    # ---- data ---------------------------------------------------------------
    def refresh(self):
        """Put the current data into every widget."""
        feed = self.state["feed"]
        src = self.source_key()
        lines = feed.lines(src)
        self.line.series = lines
        groups = []
        span = SAMPLES // 4
        for k in range(4):
            groups.append([round(sum(line[k * span:(k + 1) * span]) / span, 1)
                           for line in lines])
        self.bars.series = groups
        for walk, sp, g in zip(self.state["metrics"], self.sparks, self.gauges):
            sp.values = list(walk.values)
            g.value = int(round(walk.value))
            g.label = "%d%%" % g.value
        phase = feed.phase
        for k, bar in enumerate(self.progress):
            v = (phase * (9 + 5 * k) + 17 + 19 * k) % 100.0
            bar.value = v
            if bar.text_key:
                done = int(v / 100.0 * 8)
                bar.text = i18n.t("demo.charts.progress." + bar.text_key, done=done, total=8)
        self.liss.phase = phase * 0.8
        self.liss.invalidate()
        self.status.set_text(i18n.t("demo.charts.status." + ("live" if self.live.on else "paused")))

    def tick(self, app, now):
        self.state["speed"] = self.speed.value
        live = self.live.on
        self.state["live"] = live
        last = self.state.get("last")
        self.state["last"] = now
        dt = 0.0 if last is None else max(0.0, min(MAX_DT, now - last))
        if live and dt:
            speed = self.speed.value / 3.0
            feed = self.state["feed"]
            feed.advance(dt, speed, self.source_key())
            carry = self.state.get("carry", 0.0) + dt * speed * 4.0
            steps = int(carry)
            self.state["carry"] = carry - steps
            if steps:
                for walk in self.state["metrics"]:
                    walk.step(steps)
        self.refresh()


PAGE = PageInfo("charts", order=70, title="@demo.charts.title", blurb="@demo.charts.blurb",
                factory=ChartsPage,
                tags=("linechart", "barchart", "sparkline", "gauge", "progressbar", "canvas",
                      "braille", "live", "draw", "lissajous"))
