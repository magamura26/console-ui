"""
layout.py: the Flex and Grid playground.

Two tabs:

* **Flex.** An inspector on the left (orientation, justify, align, gap,
  pad, card count, wrap, join, fill and one size token per card) drives a
  sample ``Flex`` of coloured, numbered cards on the right. Every change
  rebuilds the sample, and the constructor call that makes it is printed
  under the inspector, ready to copy (the Copy button puts it on the
  clipboard). Each card prints its own size, so a track token shows its
  effect in numbers as well as in shape.
* **Grid.** A sample ``Grid`` of six cards with spans and size tokens and
  three ``variants``. A breakpoint bar names the variant in force for the
  sample's current size, live, as the terminal is resized; the code below
  marks the same variant.

Controls with callbacks (``Segmented``, ``SpinBox``, the size strip) and
the ``Toggle``s, which have none, are all read by ``sync()``; ``tick``
calls it, so a polled control and a called-back one behave the same.
Everything the controls set lives in ``self.state`` and survives a remount.

``Card`` is a coloured block that prints its own size.
"""
from console_ui import BOLD, i18n, markup
from console_ui.screen import display_width
from console_ui.widgets import Button, Label, Toggle, Widget, paint, place
from console_ui.widgets_ext import TextView
from console_ui.widgets_input import SpinBox
from console_ui.widgets_layout import Flex, Grid, Segmented, Tabs

from demo.kit.color import hex_of, mix, readable, to_rgb
from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line, keep_indent
from demo.registry import PageInfo

__all__ = ["Card", "Stage", "TokenStrip", "Breakpoints", "LayoutPage", "py", "PAGE"]

#: Theme roles the cards cycle through.
CARD_ROLES = ("accent", "info", "success", "warning", "danger", "secondary")
#: Natural (w, h) of the eight Flex cards: different on purpose, so "auto"
#: tracks and the cross-axis alignment have something to show.
CARD_SIZES = ((12, 3), (8, 5), (16, 4), (10, 6), (14, 3), (9, 4), (11, 5), (13, 3))
#: What one press on the size strip steps through: the default, "auto",
#: three weights and four fixed sizes.
TOKENS = (None, "auto", "1fr", "2fr", "3fr", 4, 8, 12, 20)
ORIENTS = ("h", "v")
JUSTIFY = ("start", "center", "end", "between")
ALIGN = ("stretch", "start", "center", "end")
#: Rows of code under the Flex inspector / under the Grid sample.
CODE_ROWS = 7

#: Flex defaults (the constructor's), for marking what a control changed.
FLEX_DEFAULTS = {"orientation": "h", "gap": 0, "pad": 0, "justify": "start",
                 "align": "stretch", "wrap": False, "join": False, "fill": False}

#: The sample Grid's variants: (name, min_w, overrides). The base (no
#: variant met) is one column with every card placed in turn.
GRID_VARIANTS = (
    ("two", 44, {"columns": ["1fr", "1fr"], "rows": [3, "1fr", "1fr", 3],
                 "cells": [[0, 0, 1, 2], [1, 0], [1, 1], [2, 0], [2, 1], [3, 0, 1, 2]]}),
    ("three", 72, {"columns": [14, "1fr", "2fr"], "rows": [3, "1fr", "1fr", 3],
                   "cells": [[0, 0, 1, 3], [1, 0, 2, 1], [1, 1], [1, 2], [2, 1, 1, 2],
                             [3, 0, 1, 3]]}),
    ("four", 104, {"columns": [16, "1fr", "1fr", "auto"], "rows": [3, "1fr", "1fr"],
                   "cells": [[0, 0, 1, 4], [1, 0, 2, 1], [1, 1], [1, 2], [2, 1, 1, 2],
                             [1, 3, 2, 1]]}),
)
#: Natural sizes of the six Grid cards (the "auto" column reads card F's).
GRID_CARDS = ((20, 3), (14, 6), (16, 5), (16, 5), (24, 4), (18, 6))


def py(value):
    """``value`` as Python source, strings in double quotes."""
    if value is None or isinstance(value, bool):
        return repr(value)
    if isinstance(value, str):
        return '"%s"' % value
    if isinstance(value, (list, tuple)):
        return "[%s]" % ", ".join(py(v) for v in value)
    if isinstance(value, dict):
        return "{%s}" % ", ".join("%s: %s" % (py(k), py(v)) for k, v in value.items())
    return str(value)


# --------------------------------------------------------------------------- #
class Card(Widget):
    """A coloured block that knows its natural size and prints what it got.

    ``caption(card)`` returns the lines to print (default: the number and
    the current ``w×h``). As many lines as fit are centred inside; with
    room for it (4x3 and ``frame == "box"``) the card draws a border in its
    colour, so ``join`` can merge neighbouring cards."""

    stretch = "both"

    def __init__(self, number, w, h, role=None, caption=None, name=None):
        super().__init__(0, 0, w, h, focusable=False)
        self.number = number
        self.nat = (w, h)
        self.role = role or CARD_ROLES[(number - 1) % len(CARD_ROLES)]
        self.caption = caption
        self.name = name

    def natural(self):
        """The size the card asks for, whatever a layout gave it last."""
        return self.nat

    def lines(self):
        if self.caption is not None:
            return list(self.caption(self))
        return [str(self.number), "%d×%d" % (self.w, self.h)]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        tint = hex_of(mix(to_rgb(t, self.role), to_rgb(t, "winBg"), 0.78))
        # The number is written in the card's colour on its own tint: in a
        # theme whose role is close to the window colour that needs help.
        ink = readable(t, self.role, (tint,))
        scr.fill(x, y, w, h, " ", self.role, tint, 0)
        boxed = self.frame == "box" and w >= 4 and h >= 3
        if boxed:
            scr.box(x, y, w, h, self.role, tint)
            ix, iy, iw, ih = x + 1, y + 1, w - 2, h - 2
        else:
            ix, iy, iw, ih = x, y, w, h
        lines = self.lines()[:max(0, ih)]
        top = iy + max(0, (ih - len(lines)) // 2)
        for n, s in enumerate(lines):
            s = scr.fit(s, iw, ellipsis=True)
            off = max(0, (iw - display_width(s)) // 2)
            scr.text(ix + off, top + n, s, ink if n == 0 else "text", tint,
                     BOLD if n == 0 else 0)


class Stage(Widget):
    """The box a sample layout is shown in: a dotted floor (which shows
    through every gap and pad of a frameless layout) and the sample on top.

    A sample with ``fill`` takes the whole floor, as a top-level layout
    with ``fill=True`` takes the page; one without keeps its natural size,
    as a layout built without ``fill`` keeps the size it was built with."""

    stretch = "both"
    min_wh = (3, 3)

    def __init__(self, title=""):
        super().__init__(0, 0, 20, 6, focusable=False)
        self.title = title
        self.sample = None

    def children(self):
        return (self.sample,) if self.sample is not None else ()

    def inner_rect(self):
        return self.x + 1, self.y + 1, max(0, self.w - 2), max(0, self.h - 2)

    def fit(self):
        s = self.sample
        if s is None:
            return
        ix, iy, iw, ih = self.inner_rect()
        if getattr(s, "fill", False):
            place(s, ix, iy, iw, ih)
        else:
            nw, nh = s.natural()
            place(s, ix, iy, min(nw, iw), min(nh, ih))

    def placed(self, dx, dy):
        self.fit()

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 3 or h < 3:
            return
        scr.box(x, y, w, h, "border", "winBg")
        ix, iy, iw, ih = self.inner_rect()
        scr.fill(ix, iy, iw, ih, "·", "border", "winBg", 0)
        self.fit()
        s = self.sample
        if s is not None:
            size = "%d×%d" % (s.w, s.h)
            tail = " %s " % size
            room = w - 4
            if self.title:
                head = scr.fit(" %s " % self.title, max(0, room - display_width(tail) - 1))
                scr.text(x + 2, y, head, "title", "winBg", BOLD)
            if display_width(tail) <= room:
                scr.text(x + w - 2 - display_width(tail), y, tail, "textMuted", "winBg")
            with scr.clip(ix, iy, iw, ih):
                paint(s, scr, t, app, False)


class TokenStrip(Widget):
    """One size token per card: the card numbers in their colours on the
    first row, the tokens under them. ←/→ pick a card, ↑/↓ (Space, Enter,
    a click, the wheel) step its token through ``TOKENS``. Slots past
    ``count`` are drawn dim and cannot be picked."""

    stretch = "w"
    min_wh = (8, 2)
    SLOT = 4

    def __init__(self, tokens, count, sel=0, on_change=None):
        super().__init__(0, 0, len(tokens) * (self.SLOT + 1) - 1, 2)
        self.tokens = list(tokens)
        self.count = count
        self.sel = sel
        self.on_change = on_change
        self.status_hint = None

    @staticmethod
    def label(tok):
        return "·" if tok is None else str(tok)

    def slots(self):
        """``[(x, index)]`` of the slots that fit."""
        out = []
        for i in range(len(self.tokens)):
            sx = self.x + i * (self.SLOT + 1)
            if sx + self.SLOT > self.x + self.w:
                break
            out.append((sx, i))
        return out

    def step(self, d, app=None):
        i = self.sel
        cur = self.tokens[i]
        at = next((k for k, tok in enumerate(TOKENS) if tok == cur and type(tok) is type(cur)), 0)
        self.tokens[i] = TOKENS[(at + d) % len(TOKENS)]
        self.invalidate()
        if self.on_change:
            self.on_change(list(self.tokens), app)

    def pick(self, i):
        self.sel = max(0, min(int(i), self.count - 1))

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        scr.fill(x, y, w, 2, " ", "text", "winBg", 0)
        self.sel = max(0, min(self.sel, self.count - 1))
        for sx, i in self.slots():
            live = i < self.count
            on = live and i == self.sel
            role = CARD_ROLES[i % len(CARD_ROLES)]
            num = str(i + 1).center(self.SLOT)
            scr.text(sx, y, num, role if live else "textMuted", "winBg", BOLD if on else 0)
            if on:
                fg, bg = ("selFg", "selBg") if focused else ("accent", "winBg2")
            else:
                fg = ("text" if self.tokens[i] is not None else "textMuted") if live else "border"
                bg = "winBg2" if live else "winBg"
            scr.text(sx, y + 1, self.label(self.tokens[i]).center(self.SLOT)[:self.SLOT],
                     fg, bg, BOLD if on else 0)
        if focused:
            self.status_hint = i18n.t("demo.layout.strip.hint", n=self.sel + 1,
                                      token=py(self.tokens[self.sel]))

    def on_key(self, key, app):
        if key == "LEFT":
            self.pick(self.sel - 1)
        elif key == "RIGHT":
            self.pick(self.sel + 1)
        elif key == "HOME":
            self.pick(0)
        elif key == "END":
            self.pick(self.count - 1)
        elif key in ("UP", " ", "ENTER"):
            self.step(1, app)
        elif key == "DOWN":
            self.step(-1, app)
        else:
            return False
        return True

    def on_click(self, app, lx, ly, btn=0):
        ax = self.x + lx
        for sx, i in self.slots():
            if sx <= ax < sx + self.SLOT and i < self.count:
                if i == self.sel:
                    self.step(-1 if btn else 1, app)
                self.pick(i)
                return

    def on_wheel(self, d, app):
        self.step(-d, app)
        return True


class Breakpoints(Widget):
    """One row: every variant of ``page.sample_grid`` by name, the one in
    force for the sample's current inner size marked, then that size. It
    reads the sample at draw time, so a resize shows at once."""

    stretch = "w"

    def __init__(self, page):
        super().__init__(0, 0, 40, 1, focusable=False)
        self.page = page

    def spans(self, level=0):
        """The row as spans. ``level`` 1 drops the caption and the size,
        2 also the names of the variants not in force."""
        page = self.page
        active = page.active_variant()
        grid = page.sample_grid
        out = [] if level else [(i18n.t("demo.layout.grid.variants") + "  ", "textDim", None, 0)]
        names = [("base", 0)] + [(name, mw) for name, mw, _o in GRID_VARIANTS]
        for name, mw in names:
            label = i18n.t("demo.layout.var." + name)
            if level >= 2 and name != active:
                label = ""
            text = (" %s " % label if not mw else " ≥%d %s " % (mw, label)).replace("  ", " ")
            if name == active:
                out.append(("▸" + text, "selFg", "selBg", BOLD))
            else:
                out.append((" " + text, "textMuted", None, 0))
            out.append((" ", None, None, 0))
        if grid is not None and not level:
            _x, _y, iw, ih = grid.inner_rect()
            out.append((" " + i18n.t("demo.layout.grid.inner", w=iw, h=ih), "textDim", None, 0))
        return out

    def draw(self, scr, t, app, focused):
        x, y, w = self.x, self.y, self.w
        if w < 1:
            return
        scr.fill(x, y, w, 1, " ", "text", "winBg", 0)
        for level in (0, 1, 2):
            spans = self.spans(level)
            if markup.width(spans) <= w:
                break
        scr.text_spans(x, y, spans, "text", "winBg", 0, clip=w)


# --------------------------------------------------------------------------- #
class LayoutPage(DemoPage):
    """The playground; see the module text."""

    title = "@demo.layout.title"
    help = "@demo.layout.help"
    min_size = (58, 18)
    tick_interval = 0.1

    app = None
    tabs = stage = gstage = code = gcode = sample = sample_grid = None
    ctl = None

    DEFAULTS = {"tab": 0, "orientation": "h", "justify": "start", "align": "stretch",
                "gap": 1, "pad": 0, "cards": 4, "wrap": False, "join": False,
                "fill": True, "sizes": [None, "auto", "1fr", 12, None, None, None, None],
                "strip": 0, "g_gap": 0, "g_join": True, "g_align": "stretch"}

    def setting(self, key):
        st = self.state
        if key not in st:
            value = self.DEFAULTS[key]
            st[key] = list(value) if isinstance(value, list) else value
        return st[key]

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        s = self.setting
        ctl = self.ctl = {}

        def lab(key):
            return Label(0, 0, t("demo.layout.ctl." + key), role="textDim")

        ctl["orientation"] = Segmented(0, 0, list(ORIENTS), ORIENTS.index(s("orientation")),
                                       on_change=self._changed)
        ctl["justify"] = Segmented(0, 0, list(JUSTIFY), JUSTIFY.index(s("justify")),
                                   on_change=self._changed)
        ctl["align"] = Segmented(0, 0, list(ALIGN), ALIGN.index(s("align")),
                                 on_change=self._changed)
        ctl["gap"] = SpinBox(0, 0, w=8, value=s("gap"), lo=0, hi=4, on_change=self._changed)
        ctl["pad"] = SpinBox(0, 0, w=8, value=s("pad"), lo=0, hi=3, on_change=self._changed)
        ctl["cards"] = SpinBox(0, 0, w=8, value=s("cards"), lo=1, hi=len(CARD_SIZES),
                               on_change=self._changed)
        for key in ("wrap", "join", "fill"):
            ctl[key] = Toggle(0, 0, on=s(key))
        ctl["sizes"] = TokenStrip(s("sizes"), s("cards"), s("strip"), on_change=self._changed)
        for key, w in ctl.items():
            w.tooltip = t("demo.layout.tip." + key)
        inspector = Grid(
            frame="box", title=t("demo.layout.inspector"), pad=(0, 1),
            columns=[12, 8, 8, "1fr"], gap=(0, 1),
            children=[lab("orientation"), lab("gap"), lab("pad"), lab("cards"),
                      ctl["orientation"], ctl["gap"], ctl["pad"], ctl["cards"],
                      lab("justify"), ctl["justify"], lab("align"), ctl["align"],
                      lab("wrap"), lab("join"), lab("fill"),
                      ctl["wrap"], ctl["join"], ctl["fill"],
                      lab("sizes"), ctl["sizes"]],
            cells=[[0, 0], [0, 1], [0, 2], [0, 3],
                   [1, 0], [1, 1], [1, 2], [1, 3],
                   [2, 0, 1, 4], [3, 0, 1, 4], [4, 0, 1, 4], [5, 0, 1, 4],
                   [6, 0], [6, 1], [6, 2], [7, 0], [7, 1], [7, 2],
                   [8, 0, 1, 4], [9, 0, 1, 4]],
            rows=[1, 1, 1, 1, 1, 1, 1, 1, 1, 2])
        self.code = TextView(0, 0, 20, 5, title=t("demo.layout.code"), wrap=True, markup="tags")
        copy = Button(0, 0, t("demo.layout.copy"), style="brackets",
                      on_activate=lambda a: a.copy(self.flex_code(plain=True)))
        copy.tooltip = t("demo.layout.tip.copy")
        codebox = Flex(orientation="v", children=[
            self.code,
            Flex(children=[copy, Line(t("demo.layout.copy.note"), role="textMuted")],
                 sizes=["auto", "1fr"], gap=1)],
            sizes=["1fr", 1])
        self.stage = Stage(t("demo.layout.preview"))
        flex_tab = Grid(
            fill=True, gap=(0, 1),
            columns=["1fr"], rows=["auto", "1fr"],
            children=[inspector, codebox, self.stage],
            cells=[[0, 0], False, [1, 0]],
            variants=[(70, 0, {"columns": [43, "1fr"], "rows": ["auto", "1fr"],
                               "cells": [[0, 0], [1, 0], [0, 1, 2, 1]]})])

        # -- Grid tab --
        ctl["g_gap"] = SpinBox(0, 0, w=7, value=s("g_gap"), lo=0, hi=2, on_change=self._changed)
        ctl["g_join"] = Toggle(0, 0, on=s("g_join"))
        ctl["g_align"] = Segmented(0, 0, list(ALIGN), ALIGN.index(s("g_align")),
                                   on_change=self._changed)
        for key in ("g_gap", "g_join", "g_align"):
            ctl[key].tooltip = t("demo.layout.tip." + key)

        def pair(key, widget):
            # the right pad keeps pairs apart; the bar's gap would also
            # space the wrapped lines, which have no row to spare
            return Flex(children=[lab(key[2:]), widget], gap=1, pad=(0, 3, 0, 0),
                        sizes=["auto", "auto"])

        bar = Flex(children=[pair("g_gap", ctl["g_gap"]), pair("g_join", ctl["g_join"]),
                             pair("g_align", ctl["g_align"])],
                   sizes=["auto", "auto", "auto"], wrap=True)
        self.breakpoints = Breakpoints(self)
        self.gstage = Stage(t("demo.layout.grid.preview"))
        self.gcode = TextView(0, 0, 20, 5, title=t("demo.layout.code"), wrap=False,
                              markup="tags")
        grid_tab = Grid(
            fill=True, columns=["1fr"], rows=[1, 2, "1fr", CODE_ROWS],
            children=[self.breakpoints, bar, self.gstage, self.gcode],
            variants=[(67, 0, {"rows": [1, 1, "1fr", CODE_ROWS]}),
                      (67, 34, {"rows": [1, 1, "1fr", CODE_ROWS + 4]})])

        self.tabs = Tabs(0, 0, 40, 10, pages=[(t("demo.layout.tab.flex"), [flex_tab]),
                                              (t("demo.layout.tab.grid"), [grid_tab])],
                         sel=s("tab"), on_change=self._tab)
        self.tabs.tooltip = t("demo.layout.tip.tabs")
        self._seen = None
        self.sync(force=True)
        root = Flex(orientation="v", fill=True, children=[self.tabs])
        return [Backdrop(), root]

    # ---- controls -> state -> sample ----------------------------------------
    def _changed(self, *_args):
        self.sync()

    def _tab(self, index, app):
        self.state["tab"] = index

    def read_controls(self):
        """Every control's value, by state key."""
        c = self.ctl
        return {"orientation": ORIENTS[c["orientation"].sel],
                "justify": JUSTIFY[c["justify"].sel],
                "align": ALIGN[c["align"].sel],
                "gap": int(c["gap"].value), "pad": int(c["pad"].value),
                "cards": int(c["cards"].value),
                "wrap": bool(c["wrap"].on), "join": bool(c["join"].on),
                "fill": bool(c["fill"].on),
                "sizes": list(c["sizes"].tokens), "strip": c["sizes"].sel,
                "g_gap": int(c["g_gap"].value), "g_join": bool(c["g_join"].on),
                "g_align": ALIGN[c["g_align"].sel]}

    def sync(self, force=False):
        """Read the controls; rebuild the samples and the code when anything
        changed (or ``force``). Returns True when it rebuilt."""
        if self.ctl is None:
            return False
        now = self.read_controls()
        if not force and now == self._seen:
            return False
        self.state.update({k: (list(v) if isinstance(v, list) else v) for k, v in now.items()})
        self._seen = now
        self.ctl["sizes"].count = now["cards"]
        self.build_flex()
        self.build_grid()
        if self.app is not None:
            self.app.invalidate()
        return True

    # ---- the Flex sample ----------------------------------------------------
    def flex_args(self):
        s = self.state
        n = s["cards"]
        return {"orientation": s["orientation"], "sizes": list(s["sizes"][:n]),
                "gap": s["gap"], "pad": s["pad"], "justify": s["justify"],
                "align": s["align"], "wrap": s["wrap"], "join": s["join"],
                "fill": s["fill"]}

    def build_flex(self):
        args = self.flex_args()
        n = self.state["cards"]
        cards = [Card(i + 1, w, h) for i, (w, h) in enumerate(CARD_SIZES[:n])]
        self.sample = Flex(children=cards, **args)
        self.stage.sample = self.sample
        self.stage.fit()
        self.code.set_lines([keep_indent(ln) for ln in self.flex_code().split("\n")])

    def flex_code(self, plain=False):
        """The call that builds the sample, as tagged lines (or plain)."""
        a = self.flex_args()
        n = self.state["cards"]

        def arg(name, value=None):
            v = a[name] if value is None else value
            src = py(v)
            if plain:
                return "%s=%s" % (name, src)
            changed = name == "sizes" and any(tok is not None for tok in v) \
                or name != "sizes" and FLEX_DEFAULTS.get(name) != v
            role = "success" if changed else "textMuted"
            return "[text]%s[-][textDim]=[-][%s]%s[-]" % (name, role, markup.escape(src))

        head = "Flex(" if plain else "[accent::b]Flex[-]("
        lines = [head,
                 "  %s," % arg("orientation"),
                 "  %s," % arg("sizes"),
                 "  %s, %s," % (arg("gap"), arg("pad")),
                 "  %s, %s," % (arg("justify"), arg("align")),
                 "  %s, %s, %s," % (arg("wrap"), arg("join"), arg("fill")),
                 ("  children=cards[:%d])" % n) if plain
                 else "  [text]children[-][textDim]=[-]cards[[:%d])" % n]
        return "\n".join(lines)

    # ---- the Grid sample ----------------------------------------------------
    def grid_caption(self, card):
        grid = self.sample_grid
        idx = card.number - 1
        cell = None
        if grid is not None:
            _rows, _cols, cells = grid.active()
            cell = cells[idx] if idx < len(cells) else None
        where = py(cell) if cell else i18n.t("demo.layout.grid.flow")
        return [card.name, where, "%d×%d" % (card.w, card.h)]

    def build_grid(self):
        s = self.state
        cards = [Card(i + 1, w, h, caption=self.grid_caption, name="ABCDEF"[i])
                 for i, (w, h) in enumerate(GRID_CARDS)]
        self.sample_grid = Grid(
            children=cards, columns=["1fr"], gap=s["g_gap"], join=s["g_join"],
            align=s["g_align"], fill=True,
            variants=[(mw, 0, dict(over)) for _name, mw, over in GRID_VARIANTS])
        self.gstage.sample = self.sample_grid
        self.gstage.fit()
        self.refresh_grid_code()

    def active_variant(self):
        """Name of the variant in force for the sample grid ("base" when
        none is met), chosen as ``Grid.active`` chooses."""
        grid = self.sample_grid
        if grid is None:
            return "base"
        _x, _y, iw, ih = grid.inner_rect()
        best = None
        for name, mw, _over in GRID_VARIANTS:
            if mw <= iw and (best is None or mw >= best[1]):
                best = (name, mw)
        return best[0] if best else "base"

    def grid_code(self):
        """``(tagged lines, index of the active variant's first line)``."""
        s = self.state
        active = self.active_variant()

        def kv(name, value, default):
            role = "success" if value != default else "textMuted"
            return "[text]%s[-][textDim]=[-][%s]%s[-]" % (name, role, markup.escape(py(value)))

        lines = ["[accent::b]Grid[-](",
                 "  %s, %s, %s," % (kv("gap", s["g_gap"], 0), kv("join", s["g_join"], False),
                                     kv("align", s["g_align"], "stretch")),
                 "  %s, %s," % (kv("columns", ["1fr"], None), kv("fill", True, False)),
                 "  [text]children[-][textDim]=[-][[a, b, c, d, e, f],",
                 "  [text]variants[-][textDim]=[-][["]
        at = 0
        for name, mw, over in GRID_VARIANTS:
            on = name == active
            if on:
                at = len(lines)
            mark = ("  [selFg:selBg:b] ◂ %s [-]" % i18n.t("demo.layout.grid.active")) if on else ""
            label = i18n.t("demo.layout.var." + name)
            lines.append("    (%d, 0, {  [textMuted]# %s[-]%s" % (mw, label, mark))
            role = "text" if on else "textDim"
            for key in ("columns", "rows", "cells"):
                lines.append("      [%s]%s: %s,[-]" % (role, markup.escape(py(key)),
                                                       markup.escape(py(over[key]))))
            lines.append("    }),")
        lines.append("  ])")
        if active == "base":
            lines[2] += "  [selFg:selBg:b] ◂ %s [-]" % i18n.t("demo.layout.grid.active")
            at = 0
        return lines, at

    def refresh_grid_code(self):
        lines, at = self.grid_code()
        self._grid_variant = self.active_variant()
        self.gcode.set_lines(lines)
        self.gcode.top = at

    def tick_grid(self):
        if self.sample_grid is not None and self.active_variant() != getattr(
                self, "_grid_variant", None):
            self.refresh_grid_code()

    def tick(self, app, now):
        moved = self.sync()
        if self.sample_grid is not None and self.active_variant() != getattr(
                self, "_grid_variant", None):
            moved = True
        self.tick_grid()
        return None if moved else False


PAGE = PageInfo("layout", order=10, title="@demo.layout.title", blurb="@demo.layout.blurb",
                factory=LayoutPage, tags=("flex", "grid", "variants", "responsive", "sizes",
                                          "justify", "align", "wrap", "join"))
