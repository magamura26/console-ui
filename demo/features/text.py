"""
text.py: text widgets, from colour tags to Markdown.

Four tabs:

* **Markup.** A ``TextView`` reading inline colour tags (``markup="tags"``)
  with clickable regions (``[@id]...[@]``, ``on_region``), and one reading
  ANSI colour sequences (``markup="ansi"``) the way a command printed them.
  The search box highlights every match in both (a compiled pattern, so case
  does not matter); ``n`` / ``N`` in a view jump between matches.
* **Reveal.** The four reveal effects (wipe, scramble, converge, sand), one
  view each on the same text, with Replay and the duration.
* **Markdown.** A ``MarkdownView`` with headings, a table, code, task lists,
  quotes and links, beside an outline of its headings. A link to a heading
  scrolls there; any other calls ``on_link``, which only raises a toast.
* **Details.** ``HexView`` over the first bytes of a PNG, ``KeyValue`` read
  from its header, every ``Badge`` role outlined and solid, and ``Label``
  in each text style.

The reveal effects run on the wall clock; in a static app (first-frame
snapshots) they are not started, so the text shows at once.
"""
import re
import struct
from pathlib import Path

from console_ui import BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, i18n, markdown, markup
from console_ui.widgets import Badge, Button, Label
from console_ui.widgets_data import HexView, KeyValue
from console_ui.widgets_diff import DiffView
from console_ui.widgets_ext import HighlightListBox, MarkdownView, SearchInput, TextView
from console_ui.widgets_layout import Flex, Grid, Tabs

from demo.kit.page import DemoPage
from demo.kit.widgets import Line, focus
from demo.registry import PageInfo

__all__ = ["TextPage", "ANSI_SAMPLE", "EFFECTS", "PAGE"]

EFFECTS = ("wipe", "scramble", "converge", "sand")
DEFAULT_DURATION = 1.0
#: The file whose first bytes the hex view shows.
HEX_FILE = Path(__file__).resolve().parent.parent / "assets" / "pngtest01.png"
#: Badge roles, in the order shown.
ROLES = ("accent", "info", "success", "warning", "danger")

_E = "\x1b["


def _rainbow(text):
    """``text`` with a 24-bit colour per character, red through violet."""
    out = []
    n = max(1, len(text) - 1)
    for i, ch in enumerate(text):
        h = i / n * 5.0
        k = int(h)
        f = h - k
        r, g, b = [(255, int(255 * f), 0), (int(255 * (1 - f)), 255, 0), (0, 255, int(255 * f)),
                   (0, int(255 * (1 - f)), 255), (int(255 * f), 0, 255), (255, 0, 255)][min(k, 5)]
        out.append("%s38;2;%d;%d;%dm%s" % (_E, r, g, b, ch))
    return "".join(out) + _E + "0m"


#: What a terminal session might have printed: test output, a listing,
#: 256-colour and 24-bit colour. Control sequences other than colour are
#: dropped by the view (the cursor move below never acts).
ANSI_SAMPLE = "\n".join([
    _E + "1m$ pytest -q" + _E + "0m",
    "tests/test_parser.py " + _E + "32m........" + _E + "0m " + _E + "2m[ 40%]" + _E + "0m",
    "tests/test_render.py " + _E + "32m.....F.." + _E + "0m " + _E + "2m[ 85%]" + _E + "0m",
    "tests/test_io.py " + _E + "32m..." + _E + "33ms" + _E + "0m " + _E + "2m[100%]" + _E + "0m",
    _E + "31;1mFAILED" + _E + "0m tests/test_render.py::test_wide_glyphs - assert 2 == 1",
    _E + "32m19 PASSED" + _E + "0m, " + _E + "31m1 failed" + _E + "0m, " + _E + "33m1 skipped"
    + _E + "0m in 0.42s",
    "",
    _E + "1m$ ls --color" + _E + "0m" + _E + "2K",
    _E + "1;34mdocs/" + _E + "0m  " + _E + "1;34msrc/" + _E + "0m  " + _E + "1;32mbuild.sh"
    + _E + "0m  README.md  " + _E + "1;35mlogo.png" + _E + "0m  " + _E + "31marchive.tgz" + _E + "0m",
    "",
    _E + "1m256 colours" + _E + "0m",
    "".join("%s48;5;%dm  " % (_E, c) for c in range(16, 52, 2)) + _E + "0m",
    "".join("%s48;5;%dm  " % (_E, c) for c in range(232, 256, 1)) + _E + "0m",
    "",
    _E + "1m24-bit colour" + _E + "0m",
    _rainbow("the quick brown fox jumps over the lazy dog"),
    "",
    _E + "4munderline" + _E + "24m  " + _E + "3mitalic" + _E + "23m  " + _E + "9mstrike" + _E
    + "29m  " + _E + "7m reverse " + _E + "27m  " + _E + "2mdim" + _E + "22m",
    _E + "38;2;255;135;0mWARN" + _E + "0m  cache miss ratio 91% over the last minute",
    _E + "38;5;196mERROR" + _E + "0m deadlock detected on orders, transaction 4412 rolled back",
])


#: The ground and the plain ink of the terminal the sample was printed in.
#: The 16 ANSI colours are fixed, whatever the theme: on a light window
#: yellow and green cannot be read, on their own dark ground they can.
_TERM = _E + "48;2;16;20;24m" + _E + "38;2;208;208;208m"


def on_terminal(text):
    """``text`` (lines with ANSI colour) with the terminal's own ground
    under every line and all lines padded to one width, so the sample is a
    dark block in any theme. A reset inside a line returns to that ground."""
    lines = text.split("\n")
    wide = max(markup.width(markup.from_ansi(ln)) for ln in lines) + 2
    out = []
    for ln in lines:
        pad = wide - markup.width(markup.from_ansi(ln)) - 1
        out.append(_TERM + " " + ln.replace(_E + "0m", _E + "0m" + _TERM) + " " * pad + _E + "0m")
    return "\n".join(out)


def _png_facts(data):
    """``(width, height, bit depth, colour type)`` from a PNG's header, or None."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 29:
        return None
    w, h, depth, ctype = struct.unpack(">IIBB", data[16:26])
    return w, h, depth, ctype


class TextPage(DemoPage):
    """Markup, reveal effects, Markdown and the small text widgets."""

    title = "@demo.text.title"
    help = "@demo.text.help"
    min_size = (64, 18)
    tick_interval = 0.1

    app = None
    tabs = tagged = ansi = search = status = md = outline = shown = None
    views = ()

    def content(self, app):
        self.app = app
        t = i18n.t
        pages = [(t("demo.text.tab.markup"), [self._markup(t)]),
                 (t("demo.text.tab.reveal"), [self._reveal(t)]),
                 (t("demo.text.tab.markdown"), [self._markdown(t)]),
                 (t("demo.text.tab.details"), [self._details(t)]),
                 (t("demo.text.tab.diff"), [self._diff(t)])]
        self.tabs = Tabs(0, 0, 60, 18, pages=pages, sel=self.state.get("tab", 0),
                         on_change=self._tab)
        root = Flex(orientation="v", fill=True, children=[self.tabs])
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        return [root]

    def enter(self, app):
        if self.tabs.sel == 1:
            self.replay(app)

    # ---- markup ---------------------------------------------------------------
    def _markup(self, t):
        self.tagged = TextView(0, 0, 30, 10, lines=t("demo.text.sample").split("\n"),
                               title=t("demo.text.tags.title"), markup="tags")
        self.tagged.on_region = self._region
        self.ansi = TextView(0, 0, 30, 10, lines=on_terminal(ANSI_SAMPLE).split("\n"),
                             wrap=False,
                             title=t("demo.text.ansi.title"), markup="ansi")
        self.search = SearchInput(0, 0, w=30, value=self.state.get("find", ""),
                                  placeholder=t("demo.text.find.hint"),
                                  on_change=self._find, on_submit=self._next)
        self.search.label = t("demo.text.find")
        self.status = Line(role="textMuted", align="right")
        bar = Flex(orientation="h", gap=2, children=[self.search, self.status],
                   sizes=[34, "1fr"])
        hint = Line(t("demo.text.keys.markup"), role="textMuted")
        self._find(self.search.value, None)
        return Grid(fill=True, columns=["1fr"], rows=[1, "1fr", "1fr", 1], gap=(0, 1),
                    children=[bar, self.tagged, self.ansi, hint],
                    variants=[(90, 0, {"columns": ["1fr", "1fr"], "rows": [1, "1fr", 1],
                                       "cells": [[0, 0, 1, 2], [1, 0], [1, 1], [2, 0, 1, 2]]})])

    def _find(self, value, app):
        self.state["find"] = value
        pattern = re.compile(re.escape(value), re.IGNORECASE) if value else None
        count = 0
        for view in (self.tagged, self.ansi):
            view.highlight = pattern
        if pattern is not None:
            plain = [markup.strip(ln) for ln in self.tagged.lines]
            plain += [markup.plain(markup.from_ansi(ln)) for ln in self.ansi.lines]
            count = sum(len(pattern.findall(text)) for text in plain)
        if value:
            self.status.set_text(i18n.t("demo.text.matches", n=count))
        else:
            self.status.set_text(self.state.get("region_note", ""))

    def _next(self, value, app):
        for view in (self.tagged, self.ansi):
            view.find_next()

    def _region(self, rid, app):
        t = i18n.t
        note = t("demo.text.region", id=rid)
        self.state["region_note"] = note
        self.status.set_text(note)
        if rid == "toast":
            app.toast(t("demo.text.toast"), "success")
        elif rid == "theme":
            app.pick_theme()
        elif rid == "markdown":
            self.tabs.select(2, app)
        elif rid == "ansi":
            focus(app, self.ansi)

    # ---- reveal ---------------------------------------------------------------
    def _reveal(self, t):
        lines = t("demo.text.reveal.text").split("\n")
        dur = self.state.get("duration", DEFAULT_DURATION)
        self.views = [TextView(0, 0, 20, 6, lines=lines, title=t("demo.text.effect." + name),
                               reveal=name, reveal_duration=dur) for name in EFFECTS]
        grid = Grid(columns=2, gap=(0, 1), children=list(self.views),
                    variants=[(120, 0, {"columns": 4})])
        self.shown = Label(0, 0, self._duration_text(dur), role="label")
        bar = Flex(orientation="h", gap=2, children=[
            Button(0, 0, t("demo.text.shorter"), on_activate=lambda a: self.set_duration(-0.1)),
            self.shown,
            Button(0, 0, t("demo.text.longer"), on_activate=lambda a: self.set_duration(0.1)),
            Button(0, 0, t("demo.text.replay"), variant="primary", on_activate=self.replay),
            Line(t("demo.text.reveal.hint"), role="textMuted")],
            sizes=["auto", "auto", "auto", "auto", "1fr"])
        return Grid(fill=True, columns=["1fr"], rows=[1, "1fr"], gap=(0, 1),
                    children=[bar, grid])

    @staticmethod
    def _duration_text(seconds):
        return i18n.t("demo.text.duration", s="%.1f" % seconds)

    def set_duration(self, delta):
        seconds = round(min(3.0, max(0.1, self.state.get("duration", DEFAULT_DURATION) + delta)), 1)
        self.state["duration"] = seconds
        for view in self.views:
            view.reveal_duration = seconds
        self.shown.text_ = self._duration_text(seconds)
        self.shown.w = len(self.shown.text_)
        return seconds

    def replay(self, app=None):
        """Run the four effects again (not in a static app: its clock stands)."""
        app = app or self.app
        if app is None or app.static:
            return
        for view in self.views:
            view.start_reveal()

    # ---- markdown -------------------------------------------------------------
    def _markdown(self, t):
        self.md = MarkdownView(0, 0, 40, 12, text=t("demo.text.markdown"),
                               title=t("demo.text.markdown.title"), on_link=self._link)
        doc = markdown.render(self.md.text, 80)       # for the outline: the headings
        heads = [("  " * (level - 1)) + text for level, text, _row in doc.headings]
        self.outline = HighlightListBox(0, 0, heads or ["-"], w=24, h=8,
                                        on_select=self._heading, on_activate=self._heading)
        self.outline.tooltip = t("demo.text.outline.tip")
        self.outline.frame = "none"
        outline = Flex(orientation="v", frame="box", title=t("demo.text.outline"),
                       children=[self.outline])
        hint = Line(t("demo.text.keys.markdown"), role="textMuted")
        return Grid(fill=True, columns=["1fr"], rows=["1fr", 1], gap=(0, 1),
                    children=[self.md, outline, hint],
                    cells=[[0, 0], False, [1, 0]],
                    variants=[(84, 0, {"columns": ["1fr", 26],
                                       "cells": [[0, 0], [0, 1], [1, 0, 1, 2]]})])

    def _heading(self, idx, app):
        self.md.scroll_to_heading(idx)

    def _link(self, url, app):
        app.toast(i18n.t("demo.text.link", url=url), "info")

    # ---- details --------------------------------------------------------------
    def _details(self, t):
        try:
            with open(HEX_FILE, "rb") as fh:
                data = fh.read(4096)
            size = HEX_FILE.stat().st_size
        except OSError:
            data, size = "console_ui ✓ 漢字 ½".encode("utf-8"), 0
        hexview = HexView(0, 0, 40, 8, data=data)
        hexbox = Flex(orientation="v", frame="box", title=t("demo.text.hex.title"),
                      children=[hexview])
        facts = _png_facts(data)
        pairs = [(t("demo.text.kv.file"), HEX_FILE.name),
                 (t("demo.text.kv.size"), t("demo.text.kv.bytes", n="{:,}".format(size))),
                 (t("demo.text.kv.signature"), " ".join("%02X" % b for b in data[:4]))]
        if facts:
            pairs += [(t("demo.text.kv.pixels"), "%d x %d" % facts[:2]),
                      (t("demo.text.kv.depth"), t("demo.text.kv.bits", n=facts[2]))]
        kv = KeyValue(0, 0, 30, pairs)
        kvbox = Flex(orientation="v", frame="box", pad=(0, 1), title=t("demo.text.kv.title"),
                     children=[kv])
        flow = Flex(orientation="h", gap=1, wrap=True,
                    children=[Badge(0, 0, r, role=r) for r in ROLES]
                    + [Badge(0, 0, r, role=r, solid=True) for r in ROLES])
        badges = Flex(orientation="v", frame="box", pad=(0, 1),
                      title=t("demo.text.badge.title"), children=[flow])
        styles = Flex(orientation="h", gap=1, wrap=True, children=[
            Label(0, 0, t("demo.text.style.bold"), role="text", at=BOLD),
            Label(0, 0, t("demo.text.style.italic"), role="text", at=ITALIC),
            Label(0, 0, t("demo.text.style.underline"), role="text", at=UNDERLINE),
            Label(0, 0, t("demo.text.style.dim"), role="text", at=DIM),
            Label(0, 0, t("demo.text.style.strike"), role="text", at=STRIKE),
            Label(0, 0, t("demo.text.style.reverse"), role="text", at=REVERSE),
            Label(0, 0, t("demo.text.style.roles"), markup=True)])
        labels = Flex(orientation="v", frame="box", pad=(0, 1), title=t("demo.text.label.title"),
                      children=[styles])
        right = Flex(orientation="v", children=[kvbox, badges, labels],
                     sizes=[len(pairs) + 2, 7, "1fr"])
        return Grid(fill=True, columns=["1fr"], rows=["1fr", "1fr"], gap=(0, 1),
                    children=[hexbox, right],
                    variants=[(76, 0, {"columns": ["1fr", "1fr"], "rows": ["1fr"],
                                       "cells": [[0, 0], [0, 1]]})])

    # ---- diff -----------------------------------------------------------------
    def _diff(self, t):
        old = ["def total(items):", "    result = 0", "    for item in items:",
               "        result += item.price", "    return result", "", "",
               "def label(item):", "    return item.name", "", "",
               "def show(items):", "    print(label(items[0]))", "    print(total(items))"]
        new = ["def total(items, tax=0):", "    result = 0", "    for item in items:",
               "        result += item.price * (1 + tax)", "    return round(result, 2)", "", "",
               "def label(item):", "    return item.name", "", "",
               "def show(items):", "    print(label(items[0]))", "    print(total(items))",
               "    print(len(items))"]
        view = DiffView(0, 0, 60, 14, old, new, mode="split", context=2,
                        a_title="old.txt", b_title="new.txt")
        view.hint = "demo.text.diff.hint"   # the library's own is too long beside the demo's keys
        # fill: a tab page gets the tab's whole area; without it the box has no size.
        return Flex(orientation="v", fill=True, frame="box", title=t("demo.text.diff.title"),
                    children=[view])

    # ---- tabs -----------------------------------------------------------------
    def _tab(self, idx, app):
        self.state["tab"] = idx
        if idx == 1:
            self.replay(app)


PAGE = PageInfo("text", order=80, title="@demo.text.title", blurb="@demo.text.blurb",
                factory=TextPage,
                tags=("textview", "markup", "ansi", "regions", "search", "reveal", "markdown",
                      "hexview", "keyvalue", "badge", "label"))
