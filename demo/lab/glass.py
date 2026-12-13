"""
glass.py: translucent panels, which consoleUI has no blending for.

A cell holds one glyph and two colours, each a theme role or ``#rrggbb``;
nothing in the library mixes two of them. ``Stage`` does it by hand. It is
a container that first paints its children (a playing GIF, a live chart, a
log feed) and then, for every ``Pane``, goes over the cells the pane covers:

    below = to_rgb(palette, scr.bg[i])          # role or hex -> RGB
    scr.put(x, y, scr.ch[i], hex(mix(fg, tint, a)), hex(mix(below, tint, a)), scr.at[i])

The glyph and its attributes stay, both colours move ``a`` of the way to the
pane's tint, so text, braille dots and the picture's half blocks all show
through coloured glass. A pane drawn later reads what the earlier one wrote:
glass over glass adds up by itself. The edge is colour too (a lighter top
and left, a darker bottom and right), and the caption is written last on a
denser strip in black or white, whichever reads better there.

When is it recomputed? On every frame. The panes are part of the stage's
own ``draw``, the stage is not a ``cache_draw`` widget, and a container
paints its children itself, so there is no cached copy of the cells under
the glass that could go stale. (As a top-level widget placed last, or from
``Widget.after_draw``, it would hold too: the app draws such a widget for
real on every frame and only replays cached widgets *under* it.)

The mix is memoised per colour, tint and opacity: a role resolves once, and
after the first loop of the GIF its colours are all known.
"""
from console_ui import BOLD, i18n
from console_ui.widgets import Label, Slider, Widget, paint, place
from console_ui.widgets_data import LineChart
from console_ui.widgets_layout import Flex, Segmented

from ..kit import sim
from ..kit.assets import adopt_gif, gif_image
from ..kit.color import hex_of, luma, mix, to_rgb
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["GlassPage", "Stage", "Pane", "Feed", "TINTS", "DIM"]

_BLACK = (0, 0, 0)
_WHITE = (255, 255, 255)

#: The tint sets of the switch: three colours each, roles or hex.
TINTS = (
    ("theme", ("accent", "danger", "warning")),
    ("neon", ("#ff2bd6", "#00e5ff", "#b6ff00")),
    ("smoke", ("#0c1016", "#1b1f27", "#05070a")),
    ("frost", ("#ffffff", "#e8f1ff", "#fff4e0")),
)
#: How far a tint is darkened before it is used: glass dims what is under it.
DIM = 0.22
#: Share of white / black the lit and the shaded edge of a pane take on.
BEVEL = 0.16


class Pane:
    """One sheet of glass: where it is (cells, relative to the stage) and
    its tint. ``spot`` is ``(ax, ay, fw, fh)`` for the first layout: the
    size as a share of the stage and the position as a share of the room
    left over."""

    def __init__(self, key, title, tint, spot, min_size=(8, 3)):
        self.key, self.title, self.tint = key, title, tint
        self.spot = spot
        self.min_w, self.min_h = min_size
        self.x = self.y = self.w = self.h = None

    def __repr__(self):
        return "<Pane %s>" % self.key


class _Mixer(dict):
    """colour (role or hex) -> the hex it shows as under the glass."""

    def __init__(self, palette, tint, alpha):
        super().__init__()
        self.palette, self.tint, self.alpha = palette, tint, alpha

    def __missing__(self, color):
        if len(self) > 20000:               # a picture's literal colours
            self.clear()
        v = self[color] = hex_of(mix(to_rgb(self.palette, color), self.tint, self.alpha))
        return v


class Feed(Widget):
    """The last log lines of a ``sim`` feed, newest at the bottom."""

    kind = "feed"
    stretch = "both"

    def __init__(self, lines=()):
        super().__init__(0, 0, 40, 6, focusable=False)
        self.lines = list(lines)

    def push(self, line, keep=60):
        self.lines.append(line)
        del self.lines[:-keep]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        scr.fill(x, y, w, h, " ", "text", "winBg", 0)
        for n, line in enumerate(self.lines[-h:]):
            yy = y + n
            scr.text(x + 1, yy, line.stamp[:8], "textMuted", "winBg", 0, clip=w - 1)
            scr.text(x + 10, yy, "%-5s" % line.level, sim.LEVEL_ROLES.get(line.level, "text"),
                     "winBg", BOLD, clip=max(0, w - 10))
            scr.text(x + 16, yy, line.source, "accent", "winBg", 0, clip=max(0, w - 16))
            scr.text(x + 26, yy, line.text, "text", "winBg", 0, clip=max(0, w - 26),
                     ellipsis=True)


class Stage(Widget):
    """The children, then the glass over them; see the module text.

    ``panes``    the sheets, bottom first; the last one is the selected one
    ``opacity``  0..1, how far the colours under a pane move to its tint;
                 a callable is asked on every draw (the page hands in the
                 slider)
    ``memory``   a dict the pane rectangles are kept in across remounts
    """

    kind = "glass"
    stretch = "both"
    STEP = (2, 1)
    #: Write each row of a pane with one ``Screen.cells`` call (a row with
    #: a wide glyph in it or across its edge still goes cell by cell).
    #: False: every row cell by cell, as before. The same cells either way.
    by_rows = True

    def __init__(self, picture, chart, feed, panes, opacity=0.5, memory=None):
        super().__init__(0, 0, 60, 16)
        self.picture, self.chart, self.feed = picture, chart, feed
        self.panes = list(panes)
        self.opacity = opacity
        self.memory = memory if memory is not None else {}
        self.status_hint = ""
        self.show_glass = True
        self._grab = None
        self._mixers = {}
        self._recall()

    # ---- memory -------------------------------------------------------------
    def _recall(self):
        mem = self.memory
        for pane in self.panes:
            got = mem.get(pane.key)
            if got:
                pane.x, pane.y, pane.w, pane.h = got
        rank = {key: n for n, key in enumerate(mem.get("z", ()))}
        self.panes.sort(key=lambda p: rank.get(p.key, len(rank)))

    def remember(self):
        mem = self.memory
        for pane in self.panes:
            mem[pane.key] = (pane.x, pane.y, pane.w, pane.h)
        mem["z"] = [pane.key for pane in self.panes]

    # ---- geometry -----------------------------------------------------------
    def level(self):
        """The opacity in force, 0..1."""
        value = self.opacity() if callable(self.opacity) else self.opacity
        return 0.0 if value < 0 else 1.0 if value > 1 else float(value)

    def rect(self, pane):
        """Where ``pane`` is drawn, absolute, clamped into the stage."""
        if pane.x is None:
            return self.x, self.y, 0, 0
        w = min(max(pane.w, pane.min_w), self.w)
        h = min(max(pane.h, pane.min_h), self.h)
        x = min(max(pane.x, 0), self.w - w)
        y = min(max(pane.y, 0), self.h - h)
        return self.x + x, self.y + y, w, h

    def _settle(self, pane):
        x, y, w, h = self.rect(pane)
        pane.x, pane.y, pane.w, pane.h = x - self.x, y - self.y, w, h

    def layout(self):
        """The picture left, the chart over the feed right; first positions
        for panes that have none."""
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            for c in self.children():
                place(c, x, y, 0, 0)
            return
        left = min(w, max(1, w * 44 // 100))
        rest = max(0, w - left - 1)
        top = h if h < 8 else max(4, h * 52 // 100)
        place(self.picture, x, y, left, h)
        place(self.chart, x + left + 1, y, rest, min(h, top))
        place(self.feed, x + left + 1, y + top + 1, rest, max(0, h - top - 1))
        for pane in self.panes:
            if pane.x is None:
                ax, ay, fw, fh = pane.spot
                pw = min(w, max(pane.min_w, int(round(w * fw))))
                ph = min(h, max(pane.min_h, int(round(h * fh))))
                pane.x, pane.y = int(round((w - pw) * ax)), int(round((h - ph) * ay))
                pane.w, pane.h = pw, ph

    def placed(self, dx, dy):
        self.layout()

    def children(self):
        return (self.picture, self.chart, self.feed)

    # ---- the panes ----------------------------------------------------------
    def selected(self):
        return self.panes[-1] if self.panes else None

    def find(self, key):
        for pane in self.panes:
            if pane.key == key:
                return pane
        return None

    def pane_at(self, ax, ay):
        for pane in reversed(self.panes):
            x, y, w, h = self.rect(pane)
            if x <= ax < x + w and y <= ay < y + h:
                return pane
        return None

    def lift(self, pane):
        if self.panes[-1] is not pane:
            self.panes.remove(pane)
            self.panes.append(pane)
        self.remember()

    def move(self, pane, dx, dy):
        self._settle(pane)
        pane.x = min(max(pane.x + dx, 0), max(0, self.w - pane.w))
        pane.y = min(max(pane.y + dy, 0), max(0, self.h - pane.h))
        self.remember()

    def resize(self, pane, dw, dh):
        self._settle(pane)
        pane.w = min(max(pane.w + dw, min(pane.min_w, self.w)), max(1, self.w - pane.x))
        pane.h = min(max(pane.h + dh, min(pane.min_h, self.h)), max(1, self.h - pane.y))
        self.remember()

    # ---- input --------------------------------------------------------------
    def on_click(self, app, lx, ly, btn=0):
        ax, ay = self.x + lx, self.y + ly
        self._grab = None
        pane = self.pane_at(ax, ay)
        if pane is None:
            return
        self.lift(pane)
        self._settle(pane)
        x, y, w, h = self.rect(pane)
        if ax >= x + w - 2 and ay == y + h - 1:
            self._grab = ("size", pane, x, y)
        else:
            self._grab = ("move", pane, ax - x, ay - y)

    def on_drag(self, app, lx, ly):
        if self._grab is None:
            return
        what, pane, gx, gy = self._grab
        ax, ay = self.x + lx, self.y + ly
        if what == "move":
            pane.x = min(max(ax - gx - self.x, 0), max(0, self.w - pane.w))
            pane.y = min(max(ay - gy - self.y, 0), max(0, self.h - pane.h))
        else:
            pane.w = min(max(ax - gx + 1, min(pane.min_w, self.w)), max(1, self.w - pane.x))
            pane.h = min(max(ay - gy + 1, min(pane.min_h, self.h)), max(1, self.h - pane.y))

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        if self._grab is not None:
            self._grab = None
            self.remember()

    _MOVES = {"LEFT": (-1, 0), "RIGHT": (1, 0), "UP": (0, -1), "DOWN": (0, 1)}

    def on_key(self, key, app):
        pane = self.selected()
        if pane is None:
            return False
        if key in ("F6", "SHIFT_F6"):
            if len(self.panes) > 1:
                if key == "F6":
                    self.lift(self.panes[0])
                else:
                    self.panes.insert(0, self.panes.pop())
                    self.remember()
            return True
        sx, sy = self.STEP
        step = self._MOVES.get(key)
        if step is not None:
            self.move(pane, step[0] * sx, step[1] * sy)
            return True
        if key.startswith("SHIFT_") and key[6:] in self._MOVES:
            step = self._MOVES[key[6:]]
            self.resize(pane, step[0] * sx, step[1] * sy)
            return True
        return False

    # ---- drawing ------------------------------------------------------------
    def tint_rgb(self, pane, palette):
        """The colour ``pane`` pulls the cells under it toward."""
        return mix(to_rgb(palette, pane.tint), _BLACK, DIM)

    def _mixer(self, palette, tint, alpha):
        key = (tint, alpha)
        got = self._mixers.get(key)
        if got is None or got.palette is not palette or got.snap != palette:
            if len(self._mixers) > 48:
                self._mixers.clear()
            got = self._mixers[key] = _Mixer(palette, tint, alpha)
            got.snap = dict(palette) if isinstance(palette, dict) else palette
        return got

    def _glass(self, scr, palette, pane, alpha, top):
        x, y, w, h = self.rect(pane)
        cx0, cy0, cx1, cy1 = scr.clip_rect
        xa, xb = max(x, cx0), min(x + w, cx1)
        ya, yb = max(y, cy0), min(y + h, cy1)
        if xa >= xb or ya >= yb:
            return
        tint = self.tint_rgb(pane, palette)
        body = self._mixer(palette, tint, alpha)
        lit = self._mixer(palette, mix(tint, _WHITE, 0.5), min(1.0, alpha + BEVEL))
        dark = self._mixer(palette, mix(tint, _BLACK, 0.5), min(1.0, alpha + BEVEL))
        cols = scr.cols
        ch, fg, bg, at = scr.ch, scr.fg, scr.bg, scr.at
        put = scr.put
        last_x, last_y = x + w - 1, y + h - 1
        end = len(ch)
        for yy in range(ya, yb):
            row = lit if yy == y else dark if yy == last_y else body
            a = yy * cols + xa
            e = a + xb - xa
            glyphs = ch[a:e]
            if self.by_rows and "" not in glyphs and not (e < end and ch[e] == ""):
                # No wide glyph in or across the span: the row in one go.
                fgs = list(map(row.__getitem__, fg[a:e]))
                bgs = list(map(row.__getitem__, bg[a:e]))
                if row is body:             # the dark right and the lit left edge
                    if xb - 1 == last_x:
                        fgs[-1], bgs[-1] = dark[fg[e - 1]], dark[bg[e - 1]]
                    if xa == x:
                        fgs[0], bgs[0] = lit[fg[a]], lit[bg[a]]
                scr.cells(xa, yy, glyphs, fgs, bgs, at[a:e])
                continue
            i = a
            for xx in range(xa, xb):
                glyph = ch[i]
                if glyph:                   # "" is the second half of a wide glyph
                    m = row
                    if m is body:
                        m = lit if xx == x else dark if xx == last_x else body
                    put(xx, yy, glyph, m[fg[i]], m[bg[i]], at[i])
                i += 1
        # the caption: on a denser strip, in whichever of black and white reads
        label = (" ◆ %s " if top else " %s ") % pane.title
        if h >= 3 and w >= 6:
            strip = self._mixer(palette, mix(tint, _BLACK, 0.35), 0.72)
            yy = y + 1
            for n, c in enumerate(label[:w - 2]):
                xx = x + 1 + n
                if not (xa <= xx < xb and ya <= yy < yb):
                    continue
                back = strip[bg[yy * cols + xx]]
                ink = "#ffffff" if luma(to_rgb(palette, back)) < 140 else "#101216"
                put(xx, yy, c, ink, back, BOLD if top else 0)
        if top and h >= 2 and w >= 2:
            i = last_y * cols + last_x
            if xa <= last_x < xb and ya <= last_y < yb:
                put(last_x, last_y, "◢", lit[fg[i]], bg[i], 0)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        self.layout()
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            for c in self.children():
                if c.w > 0 and c.h > 0:
                    with scr.clip(c.x, c.y, c.w, c.h):
                        paint(c, scr, t, app, False)
            if not self.show_glass:
                return
            alpha = round(self.level(), 3)
            top = self.selected()
            for pane in self.panes:
                px, py, pw, ph = self.rect(pane)
                if pw > 0 and ph > 0:
                    scr.shadow(px, py, pw, ph)
                    self._glass(scr, t, pane, alpha, focused and pane is top)


# --------------------------------------------------------------------------- #
class GlassPage(DemoPage):
    """Three sheets of coloured glass over a GIF, a chart and a log."""

    title = "@demo.glass.title"
    help = "@demo.glass.help"
    min_size = (64, 16)
    tick_interval = 0.05

    stage = slider = tints = picture = chart = feed = root = None

    def tint_set(self):
        return max(0, min(len(TINTS) - 1, int(self.state.get("tints", 0))))

    def apply_tints(self):
        colors = TINTS[self.tint_set()][1]
        for n, key in enumerate(("a", "b", "c")):
            self.stage.find(key).tint = colors[n]

    def content(self, app):
        t = i18n.t
        st = self.state
        data = sim.for_app(app)
        if "walks" not in st:
            st["walks"] = (data.walk("glass.a", n=64, start=58, step=6),
                           data.walk("glass.b", n=64, start=34, step=8))
            st["logs"] = data.logs("glass")
            st["lines"] = st["logs"].take(40)
        st["fast"], st["slow"] = data.pulse(0.2), data.pulse(0.7)
        self.picture = gif_image(app)
        self.chart = LineChart(0, 0, 30, 8, series=[list(w.values) for w in st["walks"]],
                               labels=[t("demo.glass.series.a"), t("demo.glass.series.b")],
                               y_range=[0, 100])
        self.feed = Feed(st["lines"])
        self.slider = Slider(0, 0, value=int(st.get("opacity", 55)), w=26)
        self.tints = Segmented(0, 0, [t("demo.glass.tint." + name) for name, _ in TINTS],
                               sel=self.tint_set(), on_change=self._tinted)
        panes = [Pane("a", t("demo.glass.pane.a"), "accent", (0.36, 0.16, 0.30, 0.46)),
                 Pane("b", t("demo.glass.pane.b"), "danger", (0.96, 0.30, 0.27, 0.44)),
                 Pane("c", t("demo.glass.pane.c"), "warning", (0.52, 0.90, 0.44, 0.36))]
        self.stage = Stage(self.picture, self.chart, self.feed, panes,
                           opacity=lambda: self.slider.value / 100.0,
                           memory=st.setdefault("panes", {}))
        self.stage.status_hint = t("demo.glass.status")
        self.apply_tints()
        controls = Flex(orientation="h", gap=2, sizes=["auto", 26, "auto", "1fr"], children=[
            Label(0, 0, t("demo.glass.opacity")), self.slider, self.tints,
            Line(t("demo.glass.keys"), role="textMuted", align="right")])
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1], children=[
            Line(t("demo.glass.lacks")), self.stage, controls])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def _tinted(self, index, app):
        self.state["tints"] = index
        self.apply_tints()

    def tick(self, app, now):
        st = self.state
        st["opacity"] = self.slider.value
        steps = st["fast"].due(now)
        if steps:
            for walk in st["walks"]:
                walk.step(steps)
            self.chart.series = [list(walk.values) for walk in st["walks"]]
        for _ in range(st["slow"].due(now)):
            self.feed.push(st["logs"].next())
        adopt_gif(self.picture, app)
        app.invalidate()


PAGE = PageInfo("glass", order=20, title="@demo.glass.title", blurb="@demo.glass.blurb",
                factory=GlassPage,
                tags=("translucent", "transparency", "alpha", "blend", "tint", "opacity",
                      "overlay"))
