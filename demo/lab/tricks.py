"""
tricks.py: the index of what this demo does that consoleUI has no widget
for.

Twenty-two entries. Each names what is missing, says in a few lines how the
demo does it anyway, shows a small specimen of the result and opens the
page where it runs. The list on the left is a ``ListBox`` that also takes
Enter (``Index``); the card on the right is one widget (``Card``) that lays
itself out for the room it gets: the specimen band goes first when rows are
short, then the blank lines.

The specimens are drawn here, from characters and theme colours, a few
cells each. They are pictures of the tricks, not the tricks: nothing on
this page builds another app or starts a worker.

A target that is not in the registry (a demo assembled from fewer pages)
gives a toast, not an error. The tour has no page: its entry calls the
Tour menu's Play.
"""
import math

from console_ui import BOLD, i18n, markup
from console_ui.themes import THEMES, ordered
from console_ui.widgets import Button, ListBox, Widget
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit.bigtext import render
from ..kit.color import gradient, hex_of, luma, mix, to_hex, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import Plasma
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["TricksPage", "Card", "Index", "TRICKS", "ART", "HOME", "TOUR", "LABEL", "MEASURE"]

HOME = nav.HOME
#: Target of the entry that has no page.
TOUR = None
#: ``(key, page id)``: the strings of an entry are ``demo.tricks.<key>.*``.
TRICKS = (
    ("spark", "datagrid"),
    ("heat", "datagrid"),
    ("mdpic", "fieldguide"),
    ("editor", "sheet"),
    ("thumbs", HOME),
    ("windows", "desktop"),
    ("glass", "glass"),
    ("inception", "inception"),
    ("wall", "inception"),
    ("morph", "morph"),
    ("scene", "scene"),
    ("bigtype", "bigtype"),
    ("race", "race"),
    ("rewind", "rewind"),
    ("cuts", "cuts"),
    ("demolish", "demolish"),
    ("xray", "xray"),
    ("gravity", "gravity"),
    ("walk", "walk"),
    ("designer", "designer"),
    ("slides", "slides"),
    ("tour", TOUR),
)

#: Columns the labels of a card take, left of its texts.
LABEL = 9
#: The longest line of text on a card, in columns: easy to read.
MEASURE = 72
#: Themes the cross-fade specimen runs between.
FADE = ("dracula", "solarized-light")


# --------------------------------------------------------------------------- #
# specimens: palette -> rows of markup spans
# --------------------------------------------------------------------------- #
def _lines(*rows):
    return [markup.parse(row) for row in rows]


def _halves(pixels):
    """Rows of hex pixels (an even number of them) as rows of ``▀`` spans."""
    return [[("▀", top, low, 0) for top, low in zip(pixels[r], pixels[r + 1])]
            for r in range(0, len(pixels) - 1, 2)]


def _spark(palette):
    return _lines("[textMuted]cpu   [success]▁▂▃▅▆▇█▇▅▃▂▁▂▃",
                  "[textMuted]net   [warning]▃▃▄▄▅▅▆▇▇█▇▆▅▅",
                  "[textMuted]disk  [danger]█▇▅▄▃▂▂▁▁▁▂▂▃▃")


def _heat(palette):
    ramp = gradient(("success", "warning", "danger"), 10, palette)
    rows = []
    for r in range(4):
        row = []
        for c in range(7):
            value = (r * 37 + c * 53 + 11) % 100
            bg = ramp[value * (len(ramp) - 1) // 99]
            ink = "#000000" if luma(to_rgb(palette, bg)) > 140 else "#ffffff"
            row.append((" %2d " % value, ink, bg, 0))
        rows.append(row)
    return rows


def _mdpic(palette):
    sky = gradient(("info", "warning"), 6, palette)
    hill = hex_of(mix(to_rgb(palette, "success"), to_rgb(palette, "desktopBg"), 0.45))
    width = 26
    tops = [5 - int(1.6 * math.sin(c / 3.6) + 1.7) for c in range(width)]
    pixels = [[hill if y >= tops[c] else sky[y] for c in range(width)] for y in range(6)]
    return (_lines("[textMuted]![[alt](ridge.png)") + _halves(pixels)
            + _lines("[textDim::i]alt"))


def _editor(palette):
    return _lines("[textMuted]       A        B        C    ",
                  "[textMuted] 1 [text]    1200 [selFg:selBg]=A1*2▏   [-][text]      80 ",
                  "[textMuted] 2 [text]     340      680       95 ",
                  "[textMuted] 3 [text]      75      150      410 ")


def _thumbs(palette):
    out = [[] for _ in range(3)]
    for n in range(3):
        pixels = []
        for y in range(6):
            if y == 0:
                pixels.append(["accent"] * 9)
            else:
                ink = y in (2, 4)
                pixels.append(["textDim" if ink and 1 <= c <= 4 + n + (y // 4) else "winBg"
                               for c in range(9)])
        for r, row in enumerate(_halves(pixels)):
            out[r] += ([("  ", None, None, 0)] if n else []) + row
    return out


def _windows(palette):
    return _lines("[border]╭─[title] A [border]──────╮",
                  "[border]│ [text]10:08:42 [borderFocus]╭─[title] B [borderFocus]─────╮",
                  "[border]╰──────────[borderFocus]│ [textDim]▒▒▒▒▒▒▒[borderFocus] │",
                  "           [borderFocus]╰─────────╯")


def _glass(palette):
    under = ("4F 9A 03 C7 5E 21 B8 6D", "A0 17 E3 58 9C 2B F4 61",
             "3D 86 0F C2 75 1A EB 94", "B7 20 6C D9 43 FE 08 5A")
    roles = ("text", "info", "success", "warning")
    tint = to_rgb(palette, "accent")
    pane = hex_of(mix(to_rgb(palette, "winBg2"), tint, 0.3))
    rows = []
    for r, (line, role) in enumerate(zip(under, roles)):
        if r in (1, 2):
            dim = hex_of(mix(to_rgb(palette, role), tint, 0.5))
            rows.append([(line[:6], role, None, 0), (line[6:18], dim, pane, 0),
                         (line[18:], role, None, 0)])
        else:
            rows.append([(line, role, None, 0)])
    return rows


def _inception(palette):
    return _lines("[border]┌─[title] demo [border]──────────────┐",
                  "[border]│ [borderFocus]┌─[title] demo [borderFocus]──────────┐ [border]│",
                  "[border]│ [borderFocus]│ [accent]▸ [textDim]…………………………………[borderFocus] │ [border]│",
                  "[border]│ [borderFocus]└─────────────────┘ [border]│",
                  "[border]└─────────────────────┘")


def _wall(palette):
    keys = ordered()
    rows = []
    for r in range(3):
        row = []
        for key in keys[r * 7:r * 7 + 7]:
            theme = THEMES[key]
            row += [("▀▀▀", to_hex(theme, "accent"), to_hex(theme, "winBg"), 0),
                    (" ", None, None, 0)]
        rows.append(row[:-1])
    return rows


def _morph(palette):
    a, b = THEMES[FADE[0]], THEMES[FADE[1]]
    roles = ("winBg", "accent", "info", "warning", "danger", "secondary")
    width = 28
    pixels = [[hex_of(mix(to_rgb(a, role), to_rgb(b, role), c / float(width - 1)))
               for c in range(width)] for role in roles]
    return _halves(pixels)


_PLASMA = Plasma(stops=("desktopBg", "accent", "info", "secondary", "warning"), scale=1.6)


def _scene(palette):
    _PLASMA.prepare(palette)
    return _halves(_PLASMA.frame(28, 10, 2.0))


def _bigtype(palette):
    rows = render("BIG")
    inks = gradient(("accent", "info", "secondary"), len(rows[0]), palette)
    return [[(ch, ink, None, 0) for ch, ink in zip(row, inks)] for row in rows]


def _framed(*rows):
    """``rows`` (markup) inside a box of the border colour, all as wide as the widest."""
    spans = [markup.parse(r) for r in rows]
    width = max(markup.width(r) for r in spans)
    out = [markup.parse("[border]┌" + "─" * (width + 2) + "┐")]
    for r in spans:
        out.append(markup.parse("[border]│ ") + r
                   + [(" " * (width - markup.width(r)), None, None, 0)]
                   + markup.parse("[border] │"))
    out.append(markup.parse("[border]└" + "─" * (width + 2) + "┘"))
    return out


def _race(palette):
    return _lines("[textMuted]2.14 [warning]██████████[textDim]░░░░░░░░░░░░",
                  "[textMuted]new  [success]████████████████████[textDim]",
                  "[textMuted]     [textDim]38400 baud, same 24 frames")


def _rewind(palette):
    return _lines("[textMuted]◀◀  [accent]━━━━━━━━[title]●[textDim]──────────  [textMuted]-5 s",
                  "[textDim]    ▁▂▃▅▆▇█▇▅▃▂▁▂▃▅▆▇█▇▅▃▂▁")


def _cuts(palette):
    cells = ("[info]▒▒▒▒▒▒▒ [info]▒▒▒▒[success]░░░ [info]▒▒[success]░░░░░ [success]░░░░░░░")
    return _lines(cells, cells, cells,
                  "[textMuted]  0 %      30 %     60 %     100 %")


def _demolish(palette):
    return _lines("[text]  c o n s o l e   u i  ",
                  "[text]   n   o   l      i    ",
                  "[textDim] c     s      e   u  ",
                  "[textDim]      o   n         ",
                  "[textMuted]▁ocn▂esl▃c▂nui▁▂ols▁")


def _xray(palette):
    return _lines("[info]┌list──────┐ [warning]┌btn─┐",
                  "[info]│[textDim]          [info]│ [warning]│[textDim]    [warning]│",
                  "[info]└──────────┘ [warning]└────┘",
                  "[danger]█[warning]█[success]█ [textMuted]contrast  [info]4.5")


def _gravity(palette):
    return _lines("[textDim]  [ Name ______ ]",
                  "[textMuted]        ↓",
                  "[accent]    ‹ OK ›   [text][[x]",
                  "[textMuted]▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁")


def _walk(palette):
    ceil = to_rgb(palette, "desktopBg")
    floor = mix(to_rgb(palette, "desktopBg"), to_rgb(palette, "accent"), 0.25)
    wall = to_rgb(palette, "info")
    art = to_rgb(palette, "warning")
    width = 26
    pixels = []
    for y in range(10):
        row = []
        for c in range(width):
            near = abs(c - 13)
            half = 1 + near * 4 // 13
            shade = 1.0 - 0.1 * (5 - half)
            if abs(y - 4.5) > half:
                row.append(hex_of(ceil if y < 5 else floor))
            elif near <= 4 and 3 <= y <= 6:
                row.append(hex_of(art))
            else:
                row.append(hex_of(mix(to_rgb(palette, "desktopBg"), wall, shade * 0.7)))
        pixels.append(row)
    return _halves(pixels)


def _designer(palette):
    return _lines("[text]▾ Form    [border]│ [textMuted]Name [text][ ________ ]",
                  "[selFg:selBg]  Input   [-][border]│ [textMuted]Mail [text][ ________ ]",
                  "[text]  Button  [border]│ [accent]     [ Sign up ]")


def _slides(palette):
    return _framed("[title::b]3 / 9[-]   [text]a live chart",
                   "[success]▁▂▃▅▆▇█▇▅▃▂▁▂▃▅▆▇[-]",
                   "[textMuted]PgDn  C: next cut")


def _tour(palette):
    return _lines("[success::b]▶[-]  [text]1 [textMuted]─▸[text] 2 [textMuted]─▸[text] 3 "
                  "[textMuted]─▸[text] 4 [textMuted]─▸ …")


#: key -> ``f(palette)`` returning the specimen: rows of markup spans, five
#: rows at most.
ART = {"spark": _spark, "heat": _heat, "mdpic": _mdpic, "editor": _editor, "thumbs": _thumbs,
       "windows": _windows, "glass": _glass, "inception": _inception, "wall": _wall,
       "morph": _morph, "scene": _scene, "bigtype": _bigtype, "race": _race,
       "rewind": _rewind, "cuts": _cuts, "demolish": _demolish, "xray": _xray,
       "gravity": _gravity, "walk": _walk, "designer": _designer, "slides": _slides,
       "tour": _tour}


# --------------------------------------------------------------------------- #
class Index(ListBox):
    """A ``ListBox`` whose Enter does something: ``on_enter(index, app)``."""

    kind = "index"
    on_enter = None

    def on_key(self, key, app):
        if key == "ENTER" and self.on_enter is not None and self.items:
            self.on_enter(self.sel, app)
            return True
        return super().on_key(key, app)


class Card(Widget):
    """One entry, drawn: title, specimen band, what is missing, how it is
    done, where it runs. Set ``index``; ``where`` is the line the page works
    out (it knows the registry).

    Rows are given up in this order when the card is short: the air round
    the specimen, the specimen, the blank lines. What still does not fit is
    cut at the bottom."""

    kind = "trickcard"
    stretch = "both"

    def __init__(self, index=0):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.index = index
        self.where = ""

    def key(self):
        return TRICKS[max(0, min(len(TRICKS) - 1, int(self.index)))][0]

    @staticmethod
    def text_width(w):
        """Columns the texts of a card ``w`` wide are wrapped to: what is
        left of the labels, ``MEASURE`` at most."""
        return max(8, min(MEASURE, w - LABEL))

    def texts(self, width):
        """``(missing, how)``: each a list of rows of spans, wrapped to
        ``width`` columns."""
        key = self.key()
        return tuple(markup.wrap(markup.parse(i18n.t("demo.tricks.%s.%s" % (key, part))),
                                 max(8, width))
                     for part in ("lacks", "how"))

    def plan(self, w, h, palette):
        """The rows of the card, top to bottom: ``(kind, payload)`` with
        kind ``title``, ``gap``, ``band`` (payload: ``(art rows, row)`` or
        None for the air), ``text`` (payload: ``(label, spans)``)."""
        missing, how = self.texts(self.text_width(w))
        t = i18n.t
        body = []
        for label, rows in ((t("demo.tricks.label.lacks"), missing),
                            (t("demo.tricks.label.how"), how),
                            (t("demo.tricks.label.where"), [markup.parse(self.where)])):
            body.append(("gap", None))
            body += [("text", (label if n == 0 else "", row)) for n, row in enumerate(rows)]
        art = ART[self.key()](palette)
        spare = h - (1 + len(body)) - 1 - len(art)
        if spare < 0:
            art, pad = [], 0
        else:
            pad = min(2, spare // 2)
        rows = [("title", None)]
        if art:
            rows.append(("gap", None))
            rows += [("band", None)] * pad
            rows += [("band", (art, n)) for n in range(len(art))]
            rows += [("band", None)] * pad
        rows += body
        over = len(rows) - h
        if over > 0:                        # still too many: the blank lines go, last first
            for i in range(len(rows) - 1, -1, -1):
                if over <= 0:
                    break
                if rows[i][0] == "gap":
                    del rows[i]
                    over -= 1
        return rows[:max(0, h)]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        key = self.key()
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            for n, (kind, payload) in enumerate(self.plan(w, h, t)):
                yy = y + n
                if kind == "title":
                    count = "%d / %d" % (int(self.index) + 1, len(TRICKS))
                    scr.text(x, yy, i18n.t("demo.tricks.%s.name" % key), "title", "winBg", BOLD,
                             clip=max(0, w - len(count) - 1), ellipsis=True)
                    scr.text(x + w - len(count), yy, count, "textMuted", "winBg", 0)
                elif kind == "band":
                    scr.fill(x, yy, w, 1, " ", "text", "winBg2", 0)
                    if payload is not None:
                        art, row = payload
                        width = max(markup.width(r) for r in art)
                        left = x + max(0, (w - width) // 2)
                        scr.text_spans(left, yy, art[row], "text", "winBg2", 0,
                                       clip=max(0, x + w - left))
                elif kind == "text":
                    label, spans = payload
                    if label:
                        scr.text(x, yy, label, "textMuted", "winBg", BOLD, clip=LABEL - 1)
                    scr.text_spans(x + LABEL, yy, spans, "text", "winBg", 0,
                                   clip=max(0, w - LABEL))


class TricksRoot(Flex):
    """The page's column. The wheel reaches the top-level widget; here it
    always moves the list, wherever the focus is."""

    index = None

    def on_wheel(self, d, app):
        return self.index.on_wheel(d, app) if self.index is not None else False


# --------------------------------------------------------------------------- #
class TricksPage(DemoPage):
    """The index of the demo's tricks, each with a link to its page."""

    title = "@demo.tricks.title"
    help = "@demo.tricks.help"
    min_size = (70, 16)

    index = card = button = root = None

    def sel(self):
        return max(0, min(len(TRICKS) - 1, int(self.state.get("sel", 0))))

    @staticmethod
    def target(n):
        return TRICKS[n][1]

    def where(self, app, n):
        """The line that says where entry ``n`` runs."""
        t = i18n.t
        target = self.target(n)
        if target is TOUR:
            return t("demo.tricks.where.tour")
        if target == HOME:
            return t("demo.tricks.where.home")
        info = app.registry.find(target) if app.registry is not None else None
        if info is None:
            return t("demo.tricks.where.absent")
        return "%s [textMuted]·[-] %s" % (markup.escape(nav.page_title(info)),
                                          markup.escape(nav.section_title(info.section)))

    def content(self, app):
        t = i18n.t
        sel = self.sel()
        self.index = Index(0, 0, [t("demo.tricks.%s.name" % key) for key, _target in TRICKS],
                           sel=sel, w=28, h=10, on_select=self._selected)
        self.index.on_enter = self._index_entered
        self.index.status_hint = t("demo.tricks.status")
        self.card = Card(sel)
        self.card.where = self.where(app, sel)
        self.button = Button(0, 0, t("demo.tricks.go"), variant="primary",
                             on_activate=self.go)
        foot = Flex(orientation="h", gap=2, sizes=["auto", "1fr"], children=[
            self.button, Line(t("demo.tricks.keys"), role="textMuted", align="right")])
        right = Flex(orientation="v", sizes=["1fr", 1], children=[self.card, foot])
        body = Flex(orientation="h", gap=2, sizes=[28, "1fr"], children=[self.index, right])
        self.root = TricksRoot(orientation="v", fill=True, sizes=[1, "1fr"], children=[
            Line(t("demo.tricks.lacks")), body])
        self.root.index = self.index
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def _selected(self, index, app):
        self.state["sel"] = index
        self.card.index = index
        self.card.where = self.where(app, index)
        app.invalidate()

    def _index_entered(self, index, app):
        self.go(app)

    def go(self, app):
        """Open what the marked entry points at."""
        target = self.target(self.sel())
        if target is TOUR:
            return nav.of(app).tour("play")
        if target != HOME and (app.registry is None or app.registry.find(target) is None):
            app.toast(i18n.t("demo.tricks.where.absent"), "info")
            return False
        app.open(target)
        return True


PAGE = PageInfo("tricks", order=990, title="@demo.tricks.title", blurb="@demo.tricks.blurb",
                factory=TricksPage,
                tags=("index", "tricks", "workaround", "how", "missing", "sparkline", "heat",
                      "thumbnail", "editor", "tour"))
