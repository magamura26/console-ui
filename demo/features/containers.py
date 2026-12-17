"""
containers.py: every container the library has, each doing its job.

The page is a ``Tabs`` with four pages:

* **Split.** Three panes from two nested ``SplitPane``s (side by side, then
  stacked). Drag either divider; every pane prints its size and ratio, and
  the ratios are kept in the page state.
* **Scroll & fold.** A ``ScrollView`` over forty rows (wheel, PgUp/PgDn, or
  Tab into a row and the view follows), and an accordion of four
  ``Collapsible`` sections, one open at a time.
* **Frames.** ``Panel`` in its three frame modes (``box``, ``rule``,
  ``none``), ``Rule`` with no caption, a caption left, centred and right,
  and a vertical one, a ``Segmented`` that moves this page's own tab strip
  through every ``position`` value ``Tabs`` takes, a small ``Tabs`` with
  its strip at the bottom, and cell edges: ``Screen.edges`` around a box and
  one word per edge flag (``EDGE_TOP``, ``EDGE_BOTTOM``, ``EDGE_LEFT``,
  ``EDGE_RIGHT``). Edges take no cell; the side lines need a terminal that
  draws them.
* **Align.** The alignment matrix: nine boxes, each a
  ``Flex(orientation="v", justify=<row>, align=<column>)`` holding one chip,
  so all nine start / center / end combinations show at once.

State (``self.state``): ``tab``, ``position``, ``split_a``, ``split_b``
(the two ratios), ``fold`` (the open section) and ``scroll`` (the view's
first row).
"""
from console_ui import i18n
from console_ui.screen import EDGE_BOTTOM, EDGE_LEFT, EDGE_RIGHT, EDGE_TOP, display_width
from console_ui.widgets import Badge, Checkbox, Label, Panel, ProgressBar, Slider, Widget
from console_ui.widgets_data import KeyValue
from console_ui.widgets_ext import TextView
from console_ui.widgets_input import TextInput
from console_ui.widgets_layout import (Collapsible, Flex, Grid, Rule, ScrollView, Segmented,
                                       SplitPane, Tabs)

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Framed, Line, keep_indent
from demo.registry import PageInfo

__all__ = ["ContainersPage", "PAGE", "POSITIONS", "ALIGNS"]

#: Every value ``Tabs.position`` takes ("border" is the plan's alias of "top").
POSITIONS = ("top", "bottom", "border")
#: The three placements of the alignment matrix, rows and columns alike.
ALIGNS = ("start", "center", "end")
#: Rows in the ScrollView.
SCROLL_ROWS = 40
#: Columns of a pane's top border its caption cannot use (corners, the gaps
#: around the caption, the scroll arrow).
TITLE_FRAME = 6
#: The accordion's sections.
FOLDS = ("general", "network", "schedule", "advanced")

_STATES = (("ok", "success"), ("ok", "success"), ("warn", "warning"), ("ok", "success"),
           ("down", "danger"), ("ok", "success"), ("idle", "info"))


class EdgeSample(Widget):
    """Cells with edges. The text is painted first; ``scr.edges`` then marks
    the perimeter of the whole rect, and one word per flag carries that flag
    on its cells (left and right on the first and the last cell only)."""

    kind = "edgesample"
    stretch = "both"
    min_wh = (12, 3)

    #: (word, flag, cells of the word that carry it: "all", "first" or "last").
    WORDS = (("top", EDGE_TOP, "all"), ("bottom", EDGE_BOTTOM, "all"),
             ("left", EDGE_LEFT, "first"), ("right", EDGE_RIGHT, "last"))

    def __init__(self):
        super().__init__(0, 0, 20, 4, focusable=False)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        scr.fill(x, y, w, h, " ", "text", "winBg", 0)
        scr.text(x + 1, y, "scr.edges(x, y, w, h)", "accent", "winBg", 0, clip=max(0, w - 2))
        if h >= 3:
            scr.text(x + 1, y + 1, i18n.t("demo.containers.edges.text"), "textDim", "winBg", 0,
                     clip=max(0, w - 2), ellipsis=True)
        cx, row = x + 1, y + min(h - 1, 2)
        for word, flag, where in self.WORDS:
            if cx + len(word) > x + w - 1:
                break
            scr.text(cx, row, word, "text", "winBg", 0)
            cells = {"all": range(len(word)), "first": (0,), "last": (len(word) - 1,)}[where]
            for i in cells:
                scr.put(cx + i, row, word[i], "text", "winBg", flag)
            cx += len(word) + 2
        scr.edges(x, y, w, h)


def _view(title, lines):
    view = TextView(0, 0, 10, 4, title=title, wrap=True)
    view.set_lines([keep_indent(ln) for ln in lines])
    view.focusable = True
    return view


class ContainersPage(DemoPage):
    """The containers; see the module text."""

    title = "@demo.containers.title"
    help = "@demo.containers.help"
    min_size = (60, 18)
    tick_interval = 0.1

    app = None
    tabs = outer = inner = scroll = scroll_note = edge_sample = None
    panes = ()
    folds = ()

    DEFAULTS = {"tab": 0, "position": "top", "split_a": 0.3, "split_b": 0.62,
                "fold": "general", "scroll": 0}

    def setting(self, key):
        return self.state.setdefault(key, self.DEFAULTS[key])

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        pages = [(t("demo.containers.tab.split"), [self.split_tab()]),
                 (t("demo.containers.tab.scroll"), [self.scroll_tab()]),
                 (t("demo.containers.tab.frames"), [self.frames_tab()]),
                 (t("demo.containers.tab.align"), [self.align_tab()])]
        self.tabs = Tabs(0, 0, 40, 10, pages=pages, sel=self.setting("tab"),
                         position=self.setting("position"), on_change=self._tab)
        self.tabs.tooltip = t("demo.containers.tip.tabs")
        self.tick(app, app.clock())
        return [Backdrop(), Flex(orientation="v", fill=True, children=[self.tabs])]

    def _tab(self, index, app):
        self.state["tab"] = index

    # ---- Split --------------------------------------------------------------
    def split_tab(self):
        t = i18n.t
        nav = _view(t("demo.containers.pane.nav"), t("demo.containers.pane.nav.text").split("\n"))
        editor = _view(t("demo.containers.pane.editor"),
                       t("demo.containers.pane.editor.text").split("\n"))
        console = _view(t("demo.containers.pane.console"),
                        t("demo.containers.pane.console.text").split("\n"))
        self.panes = (nav, editor, console)
        self.inner = SplitPane(0, 0, 20, 10, orientation="v", ratio=self.setting("split_b"),
                               first=editor, second=console, min_size=4)
        self.outer = SplitPane(0, 0, 40, 10, orientation="h", ratio=self.setting("split_a"),
                               first=nav, second=self.inner, min_size=(14, 24))
        return Flex(orientation="v", fill=True, pad=(0, 1),
                    children=[Line(t("demo.containers.split.note"), role="textDim"), self.outer],
                    sizes=[1, "1fr"])

    def pane_titles(self):
        """Each pane's caption: its name, its size and the ratio of the
        divider that sizes it; in a pane too narrow for all three the
        ratio goes first, then the size."""
        t = i18n.t
        nav, editor, console = self.panes
        a, b = self.outer.ratio, self.inner.ratio
        out = []
        for pane, name, ratio in ((nav, "nav", a), (editor, "editor", b),
                                  (console, "console", 1 - b)):
            name = t("demo.containers.pane." + name)
            forms = (t("demo.containers.pane.title", name=name, w=pane.w, h=pane.h,
                       ratio="%.2f" % ratio),
                     t("demo.containers.pane.title.size", name=name, w=pane.w, h=pane.h),
                     name)
            room = pane.w - TITLE_FRAME
            out.append(next((f for f in forms if display_width(f) <= room), name))
        return out

    # ---- Scroll & fold ------------------------------------------------------
    def scroll_tab(self):
        t = i18n.t
        rows = []
        for i in range(SCROLL_ROWS):
            word, role = _STATES[i % len(_STATES)]
            box = Checkbox(0, 0, "svc-%02d" % (i + 1), checked=i % 3 == 0)
            load = ProgressBar(0, 0, value=(i * 37) % 101, w=12,
                               role="warning" if word == "warn" else "accent")
            badge = Badge(0, 0, t("demo.containers.state." + word), role=role)
            rows.append(Flex(children=[box, load, badge], sizes=[12, "1fr", 8], gap=1))
        body = Flex(orientation="v", fill=True, pad=(0, 1), children=rows)
        self.scroll = ScrollView(0, 0, 30, 10, children=[body], scroll_y=self.setting("scroll"))
        self.scroll_note = Line(role="textDim")
        left = Flex(orientation="v", children=[self.scroll_note, self.scroll], sizes=[1, "1fr"])

        def section(key, body):
            fold = Collapsible(0, 0, 30, t("demo.containers.fold." + key),
                               children=[body], open=self.setting("fold") == key,
                               on_toggle=lambda is_open, app, k=key: self._fold(k, is_open))
            fold.key = key
            return fold

        general = Flex(orientation="v", fill=True, pad=(0, 2), children=[
            Label(0, 0, t("demo.containers.fold.general.text"), role="textDim"),
            Checkbox(0, 0, t("demo.containers.fold.general.check"), checked=True)])
        network = Flex(orientation="v", fill=True, pad=(0, 2), children=[
            KeyValue(0, 0, 30, pairs=[(t("demo.containers.kv.host"), "cm01.internal"),
                                      (t("demo.containers.kv.port"), "8089"),
                                      (t("demo.containers.kv.tls"), t("demo.containers.kv.on"))])])
        schedule = Flex(orientation="v", fill=True, pad=(0, 2), gap=0, children=[
            Segmented(0, 0, [t("demo.containers.seg.hourly"), t("demo.containers.seg.daily"),
                             t("demo.containers.seg.weekly")], sel=1),
            Slider(0, 0, value=40, w=26, unit=" min")])
        advanced = Flex(orientation="v", fill=True, pad=(0, 2), children=[
            TextInput(0, 0, w=26, value="", placeholder=t("demo.containers.fold.advanced.hint"),
                      label=t("demo.containers.fold.advanced.label")),
            Label(0, 0, t("demo.containers.fold.advanced.text"), role="textDim")])
        self.folds = [section("general", general), section("network", network),
                      section("schedule", schedule), section("advanced", advanced)]
        accordion = Flex(orientation="v", children=[Line(t("demo.containers.fold.note"),
                                                         role="textDim")] + self.folds,
                         sizes=[1] + ["auto"] * len(self.folds), gap=0)
        return Grid(fill=True, pad=(0, 1), gap=(1, 2), columns=["1fr"], rows=["1fr", "1fr"],
                    children=[left, accordion],
                    variants=[(64, 0, {"columns": ["1fr", "1fr"], "rows": ["1fr"],
                                       "cells": [[0, 0], [0, 1]]})])

    def _fold(self, key, is_open):
        """Accordion: opening one section closes the others."""
        if is_open:
            self.state["fold"] = key
            for fold in self.folds:
                if fold.key != key and fold.open:
                    fold.set_open(False)
        elif self.state.get("fold") == key:
            self.state["fold"] = None

    # ---- Frames -------------------------------------------------------------
    def frames_tab(self):
        t = i18n.t
        panels = []
        for mode in ("box", "rule", "none"):
            panel = Panel(0, 0, 10, 5, t("demo.containers.panel." + mode))
            panel.frame = mode
            body = Flex(orientation="v", children=[
                Label(0, 0, 'frame="%s"' % mode, role="accent"),
                Label(0, 0, t("demo.containers.panel.%s.text" % mode), role="textDim")])
            panels.append(Framed(panel, body))
        rules = Flex(orientation="v", children=[
            Rule(0, 0, 10),
            Rule(0, 0, 10, title=t("demo.containers.rule.left")),
            Rule(0, 0, 10, title=t("demo.containers.rule.center"), align="center"),
            Rule(0, 0, 10, title=t("demo.containers.rule.right"), align="right")])
        upright = Flex(children=[
            Rule(0, 0, 4, orientation="v"),
            Flex(orientation="v", children=[
                Label(0, 0, 'orientation="v"', role="accent"),
                Label(0, 0, t("demo.containers.rule.v1"), role="textDim"),
                Label(0, 0, t("demo.containers.rule.v2"), role="textDim"),
                Label(0, 0, t("demo.containers.rule.v3"), role="textDim")])],
            sizes=[1, "1fr"], gap=1)
        self.position = Segmented(0, 0, list(POSITIONS), POSITIONS.index(self.setting("position")),
                                  on_change=self._position)
        self.position.tooltip = t("demo.containers.tip.position")
        mover = Flex(orientation="v", children=[
            Label(0, 0, t("demo.containers.position"), role="label"),
            self.position,
            Line(t("demo.containers.position.note"), role="textDim")], gap=0)
        small = Tabs(0, 0, 20, 5, position="bottom", pages=[
            (t("demo.containers.small.one"), [Flex(orientation="v", fill=True, pad=(0, 1), children=[
                Label(0, 0, 'Tabs(position="bottom")', role="accent"),
                Label(0, 0, t("demo.containers.small.one.text"), role="textDim")])]),
            (t("demo.containers.small.two"), [Flex(orientation="v", fill=True, pad=(0, 1), children=[
                Label(0, 0, t("demo.containers.small.two.text"), role="textDim")])]),
            (t("demo.containers.small.three"), [Flex(orientation="v", fill=True, pad=(0, 1), children=[
                Label(0, 0, t("demo.containers.small.three.text"), role="textDim")])])])
        small.tooltip = t("demo.containers.tip.small")
        self.edge_sample = EdgeSample()
        return Grid(fill=True, pad=(0, 1), gap=(1, 2),
                    columns=["1fr", "1fr", 28], rows=[6, 4, "1fr"], min_row=5,
                    children=panels + [rules, mover, upright, self.edge_sample, small],
                    cells=[[0, 0], [0, 1], [0, 2], [1, 0, 1, 2], [1, 2], [2, 0], [2, 1],
                           [2, 2]])

    def _position(self, index, app):
        value = POSITIONS[index]
        self.state["position"] = value
        if self.tabs is not None:
            self.tabs.position = value
            self.tabs.invalidate(app)

    # ---- Align --------------------------------------------------------------
    def align_tab(self):
        t = i18n.t
        boxes = []
        for v in ALIGNS:
            for h in ALIGNS:
                chip = Badge(0, 0, "●", role="accent", solid=True)
                boxes.append(Flex(orientation="v", justify=v, align=h, children=[chip],
                                  frame="box", title="%s · %s" % (v, h), pad=(0, 1)))
        matrix = Grid(columns=3, rows=3, join=True, children=boxes)
        heads = Flex(children=[Line("align=\"%s\"" % h, role="accent", align="center")
                               for h in ALIGNS])
        sides = Flex(orientation="v", children=[
            Flex(orientation="v", justify="center",
                 children=[Line("justify=", role="accent"), Line("\"%s\"" % v, role="accent")])
            for v in ALIGNS])
        return Grid(fill=True, pad=(0, 1), columns=[10, "1fr"], rows=[1, 1, "1fr"],
                    children=[Line(t("demo.containers.align.note"), role="textDim"),
                              heads, sides, matrix],
                    cells=[[0, 0, 1, 2], [1, 1], [2, 0], [2, 1]])

    # ---- time ---------------------------------------------------------------
    def tick(self, app, now):
        st = self.state
        if self.outer is not None:
            st["split_a"] = round(self.outer.ratio, 3)
            st["split_b"] = round(self.inner.ratio, 3)
            for pane, title in zip(self.panes, self.pane_titles()):
                if pane.title != title:
                    pane.title = title
        view = self.scroll
        if view is not None:
            st["scroll"] = view.top
            rows = view.viewport()[1]
            first = min(view.top + 1, SCROLL_ROWS)
            last = min(view.top + rows, SCROLL_ROWS)
            self.scroll_note.set_text(i18n.t("demo.containers.scroll.note",
                                             first=first, last=last, total=SCROLL_ROWS))
        return False            # every change above is a widget write


PAGE = PageInfo("containers", order=20, title="@demo.containers.title",
                blurb="@demo.containers.blurb", factory=ContainersPage,
                tags=("tabs", "splitpane", "scrollview", "collapsible", "accordion",
                      "segmented", "rule", "panel", "align", "justify"))
