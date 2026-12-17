"""
desktop.py: floating windows on the library's ``Desk``.

``console_ui.widgets_window`` has the windows (``Window``, ``Desk``: z-order,
title drag, corner resize, maximise, close, taskbar, ``window.*`` keys). This
page adds what is the demo's: a gradient wallpaper (``Desk`` below overrides
``wallpaper``), five live widgets in the windows (a chart, a table, a plasma,
a clock and an animation) and the page that feeds them.

The sample animation comes from ``demo.kit.assets`` (decoded once per
process, thinned so a frame scales in a millisecond or two) and the time of
day from ``demo.kit.sim.clock_hms``.
"""
from console_ui import i18n
from console_ui.widgets import DataTable, Widget
from console_ui.widgets_data import LineChart
from console_ui.widgets_layout import Flex
from console_ui.widgets_window import Desk as _Desk
from console_ui.widgets_window import Window

from ..kit import sim
from ..kit.assets import adopt_gif, gif_image
from ..kit.bigtext import ROWS as BIG_ROWS
from ..kit.bigtext import BigText
from ..kit.color import gradient, hex_of, mix, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import Plasma, Shader
from ..kit.widgets import Line
from ..registry import PageInfo

__all__ = ["DesktopPage", "Desk", "Window", "ClockFace"]

_BLACK = (0, 0, 0)


# --------------------------------------------------------------------------- #
# the desk
# --------------------------------------------------------------------------- #
class Desk(_Desk):
    """The library desk (``console_ui.widgets_window``) with this page's
    wallpaper: a gradient from the accent-tinted desktop colour down to a
    darker shade."""

    def __init__(self, wins, memory=None, taskbar=True):
        super().__init__(wins, memory, taskbar)
        self._paper = (None, [])

    def on_key(self, key, app):
        win = self.active()
        if key == "F4" and win is not None:
            modes = ("classic", "edge", "none", "rule", "box")
            win.frame = modes[(modes.index(win.frame) + 1) % len(modes)]
            self.layout()
            app.flash("%s · %s · %d × %d" % (win.title, win.frame, win.child.w, win.child.h))
            return True
        return super().on_key(key, app)

    def wallpaper(self, scr, t):
        x, y, w, h = self.x, self.y, self.w, self.h
        top = mix(to_rgb(t, "desktopBg"), to_rgb(t, "accent"), 0.42)
        low = mix(to_rgb(t, "desktopBg"), _BLACK, 0.25)
        key = (top, low, h)
        if self._paper[0] != key:
            object.__setattr__(self, "_paper", (key, gradient([hex_of(top), hex_of(low)], h)))
        for n, shade in enumerate(self._paper[1]):
            scr.fill(x, y + n, w, 1, " ", "desktopFg", shade, 0)


# --------------------------------------------------------------------------- #
# what the windows hold
# --------------------------------------------------------------------------- #
class ClockFace(Widget):
    """Hours and minutes in block letters, the seconds as a bar under them."""

    kind = "clockface"
    stretch = "both"

    def __init__(self, colors=("accent", "info")):
        super().__init__(0, 0, 32, 7, focusable=False)
        self.hms = (0, 0, 0)
        self.big = BigText(0, 0, "00:00", colors=colors, axis="y")

    def set_time(self, h, m, s):
        self.hms = (int(h), int(m), int(s))

    def text(self):
        return "%02d:%02d" % self.hms[:2]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        scr.fill(x, y, w, h, " ", "text", "winBg", 0)
        big = self.big
        if big.text != self.text():
            big.set_text(self.text())
        tw = big.text_width()
        rows = BIG_ROWS + (2 if h >= BIG_ROWS + 2 else 0)
        top = y + max(0, (h - rows) // 2)
        big.x, big.y = x + (w - tw) // 2, top
        big.draw(scr, t, app, False)
        if rows == BIG_ROWS:
            return
        secs = self.hms[2]
        bx, bw = x + max(0, (w - tw) // 2), min(tw, w)
        done = bw * secs // 60
        yy = top + BIG_ROWS + 1
        scr.fill(bx, yy, bw, 1, "─", "border", "winBg", 0)
        scr.fill(bx, yy, done, 1, "━", "accent", "winBg", 0)
        tag = " %02d " % secs
        if bw > len(tag) + 4:
            scr.text(bx + bw - len(tag), yy, tag, "textDim", "winBg", 0)


def _cpu_role(value, row):
    return "danger" if value >= 50 else "warning" if value >= 20 else "text"


def _top(procs):
    """The busiest processes first, as table rows."""
    rows = sorted(procs.rows, key=lambda p: (-p.cpu, p.pid))
    return [[p.pid, p.name, p.cpu, p.mem] for p in rows]


class DesktopPage(DemoPage):
    """Five live widgets in floating windows; see the module text."""

    title = "@demo.desktop.title"
    help = "@demo.desktop.help"
    min_size = (64, 18)
    tick_interval = 0.1

    desk = chart = table = picture = shader = clock = root = None

    def content(self, app):
        t = i18n.t
        st = self.state
        data = sim.for_app(app)
        if "walks" not in st:
            st["walks"] = (data.walk("desktop.in", n=48, start=62, step=7),
                           data.walk("desktop.out", n=48, start=30, step=5))
            st["procs"] = data.processes("desktop", n=12)
        st["fast"], st["slow"] = data.pulse(0.25), data.pulse(1.0)
        up, down = st["walks"]
        self.chart = LineChart(0, 0, 30, 8, series=[list(up.values), list(down.values)],
                               labels=[t("demo.desktop.series.in"),
                                       t("demo.desktop.series.out")], y_range=[0, 100])
        self.table = DataTable(0, 0, [
            {"title": t("demo.desktop.col.pid"), "w": 6, "align": "right"},
            {"title": t("demo.desktop.col.name"), "w": 14},
            {"title": t("demo.desktop.col.cpu"), "w": 6, "align": "right", "role": _cpu_role,
             "fmt": lambda v: "%.1f" % v},
            {"title": t("demo.desktop.col.mem"), "w": 7, "align": "right",
             "fmt": lambda v: "%.0f" % v},
        ], _top(st["procs"]), w=40, h=10)
        self.table.frame = "none"
        self.shader = Shader(0, 0, 20, 8, Plasma(
            stops=("desktopBg", "accent", "info", "secondary", "warning"), scale=1.7))
        self.clock = ClockFace()
        self.clock.set_time(*sim.clock_hms(app))
        self.picture = gif_image(app)
        wins = [
            Window("chart", t("demo.desktop.win.chart"), self.chart, (0.03, 0.08, 0.42, 0.46)),
            Window("table", t("demo.desktop.win.table"), self.table, (0.97, 0.10, 0.43, 0.48)),
            Window("plasma", t("demo.desktop.win.plasma"), self.shader, (0.07, 0.94, 0.30, 0.42)),
            Window("clock", t("demo.desktop.win.clock"), self.clock, (0.97, 0.95, 34, 9),
                   min_size=(20, 7)),
            Window("picture", t("demo.desktop.win.picture"), self.picture,
                   (0.50, 0.56, 0.28, 0.54)),
        ]
        self.desk = Desk(wins, memory=st.setdefault("windows", {}))
        self.desk.hint_text = t("demo.desktop.hint")
        self.desk.status_text = t("demo.desktop.status")
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr"],
                         children=[Line(t("demo.desktop.lacks")), self.desk])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [self.root]

    def tick(self, app, now):
        st = self.state
        steps = st["fast"].due(now)
        if steps:
            for walk in st["walks"]:
                walk.step(steps)
            self.chart.series = [list(walk.values) for walk in st["walks"]]
        if st["slow"].due(now):
            st["procs"].step()
            self.table.rows = _top(st["procs"])
        self.clock.set_time(*sim.clock_hms(app))
        adopt_gif(self.picture, app)
        app.invalidate()


PAGE = PageInfo("desktop", order=10, title="@demo.desktop.title",
                blurb="@demo.desktop.blurb", factory=DesktopPage,
                tags=("windows", "floating", "overlap", "drag", "resize", "z-order", "shadow",
                      "mdi"))
