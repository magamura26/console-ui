"""
xray.py: developer tools laid over the running app.

consoleUI has no inspector: nothing shows where a widget is, how its
colours read or what a frame repainted. This page lays one over the live
app with the frame-effects host (``demo/kit/fx.py``): ``XRay`` is an effect
that reads the frame the app has just drawn and writes, row by row with
``Screen.cells``, what one of its modes sees in it.

Modes (``MODES``)
-----------------
``boxes``     every widget of the page (the top-level ones and their
              children, walked through ``type(w).children`` as
              ``tests/demo_pagecheck.py`` walks them; the backdrop and the
              root layout, which are the page area itself, are left out) is
              outlined in a colour per depth (a layout that draws nothing
              and a wrapper the size of its child only when picked in the
              tree, see ``outlined``), with ``kind w×h`` on its top
              edge where it fits; a one-row widget gets a tinted ground
              instead. The widget selected in the tree on the left gets a
              heavy, bold outline. Glyphs on an edge stay and take the
              depth colour, moved toward black or white until they read
              (``kit.color.readable``).
``contrast``  every cell with a glyph: the WCAG ratio of its ink on its
              ground (``console_ui.themes.contrast``). The ground becomes
              one of three verdict colours (below 3, below 4.5, at least
              4.5) and the glyph a readable ink; the line under the modes
              counts the cells of each verdict.
``colours``   every colour through a colour-vision matrix in linear RGB
              (protanopia, deuteranopia, tritanopia: the severity 1.0
              matrices of Machado, Oliveira and Fernandes, "A
              Physiologically-based Model for Simulation of Color Vision
              Deficiency", IEEE TVCG 15(6), 2009) or to grey by luma; one
              memo per colour.
``repaints``  the cells that differ from the last clean frame flash and fade
              out in ``FADE`` seconds. The effect animates only while
              something fades.
``find``      every match of the typed text in the rows of the screen, case
              ignored, on a highlight ground; the line under the modes says
              how many.
``off``       nothing: the frame as the app drew it.

The lens: with "Lens" on, the mode works only inside a ``LENS`` rectangle
that follows the pointer (``app.hover`` is on meanwhile, and a link in
``app.mouse_capture`` reads the motion) and moves with Ctrl+arrows; every
cell outside it is the app's own.

On the first entry of a live or recorded run a scan line sweeps down the
screen in ``SCAN`` seconds, the X-ray behind it; Enter on the mode strip
sweeps again. A static run shows the overlay at once.

What the page takes and gives back: the effect, its key capture, its link
in ``mouse_capture`` and ``app.hover``.
"""
from console_ui import BOLD, i18n
from console_ui.themes import contrast
from console_ui.widgets import (Badge, Button, Checkbox, Label, ListBox, Panel, ProgressBar,
                                Slider, Table, TextInput, Toggle)
from console_ui.widgets_ext import SearchInput
from console_ui.widgets_layout import Flex, Grid, Segmented

from .. import nav
from ..kit import fx
from ..kit.color import hex_of, luma, mix, readable
from ..kit.hooks import Link
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Framed, Line
from ..registry import PageInfo

__all__ = ["XRayPage", "XRay", "ModeStrip", "LensSwitch", "MODES", "VISIONS", "MATRICES",
           "DEPTH", "VERDICTS", "LENS", "SCAN", "FADE", "walk", "outlined", "simulate"]

MODES = ("boxes", "contrast", "colours", "repaints", "find", "off")
VISIONS = ("protan", "deutan", "tritan", "grey")
#: Colour-vision matrices in linear RGB, severity 1.0: Machado, Oliveira and
#: Fernandes, IEEE TVCG 15(6), 2009. Each row sums to 1: greys stay grey.
MATRICES = {
    "protan": ((0.152286, 1.052583, -0.204868),
               (0.114503, 0.786281, 0.099216),
               (-0.003882, -0.048116, 1.051998)),
    "deutan": ((0.367322, 0.860646, -0.227968),
               (0.280085, 0.672501, 0.047413),
               (-0.011820, 0.042940, 0.968881)),
    "tritan": ((1.255528, -0.076749, -0.178779),
               (-0.078411, 0.930809, 0.147602),
               (0.004733, 0.691367, 0.303900)),
}
#: Outline colours, one per depth of the widget tree.
DEPTH = ("#ff5f87", "#ffaf00", "#5fd75f", "#5fafff", "#d787ff", "#00d7d7")
#: ``(below, colour)`` of the contrast verdicts, worst first.
VERDICTS = ((3.0, "#c62f3b"), (4.5, "#d98e04"), (None, "#2e8b57"))
#: Highlight of a find match and of a repainted cell.
FOUND = "#ffd700"
FLASH = "#ff3df0"
#: ``(w, h)`` of the lens.
LENS = (30, 9)
#: Seconds the scan line takes from the top to the bottom.
SCAN = 1.0
#: Seconds a repainted cell takes to fade.
FADE = 0.5
_BOX = ("┌", "┐", "└", "┘", "─", "│")
_HEAVY = ("┏", "┓", "┗", "┛", "━", "┃")


def walk(app, skip=None):
    """``[(widget, depth)]`` of every shown widget of the page, depth first:
    the top-level widgets at depth 0, their children (through the class,
    as the app reads them) one deeper. ``skip(widget)`` True leaves a
    widget out, its children not."""
    out = []

    def visit(w, depth):
        if getattr(w, "hidden", False) or depth > 32:
            return
        mine = skip is None or not skip(w)
        if mine:
            out.append((w, depth))
        hook = getattr(type(w), "children", None)
        if callable(hook):
            for c in hook(w) or ():
                visit(c, depth + (1 if mine else 0))

    for w in app.widgets:
        visit(w, 0)
    return out


def outlined(w):
    """Does Boxes outline ``w``? Not a layout that draws nothing of its own
    (a ``Flex`` or ``Grid`` without a frame), nor a wrapper the size of one
    of its children (a ``Framed`` and its panel): their edges would only
    cover their children's. The tree still lists them, and the one picked
    there is outlined."""
    if isinstance(w, (Flex, Grid)) and getattr(w, "frame", "none") == "none":
        return False
    hook = getattr(type(w), "children", None)
    if callable(hook):
        rect = (w.x, w.y, w.w, w.h)
        for c in hook(w) or ():
            if (c.x, c.y, c.w, c.h) == rect:
                return False
    return True


def _lin(v):
    v /= 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _srgb(v):
    v = 0.0 if v < 0.0 else 1.0 if v > 1.0 else v
    v = v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    return int(round(v * 255.0))


def simulate(rgb, vision):
    """``(r, g, b)`` as a person with ``vision`` (one of ``VISIONS``) sees
    it. A grey comes back as it is."""
    r, g, b = rgb
    if vision == "grey":
        v = luma(rgb)
        return v, v, v
    if r == g == b:
        return rgb
    m = MATRICES[vision]
    lin = (_lin(r), _lin(g), _lin(b))
    return tuple(_srgb(row[0] * lin[0] + row[1] * lin[1] + row[2] * lin[2]) for row in m)


class _Memo(dict):
    def __init__(self, make):
        super().__init__()
        self.make = make

    def __missing__(self, key):
        if len(self) > 20000:
            self.clear()
        got = self[key] = self.make(key)
        return got


# --------------------------------------------------------------------------- #
class XRay(fx.Effect):
    """The overlay; see the module text. The owner sets what it shows:

    ``mode``      one of ``MODES``
    ``vision``    one of ``VISIONS`` (mode ``colours``)
    ``query``     the text to find (mode ``find``)
    ``lens``      ``(x, y, w, h)`` the mode is cut to, or None
    ``widgets``   ``widgets()`` -> ``[(widget, depth)]`` (mode ``boxes``)
    ``selected``  the widget outlined in bold, or None
    ``tally``     ``tally()`` -> ``(x, y, w)`` of the row the counts go on,
                  or None
    ``say``       ``say(mode, value)`` -> the text of that row: ``value``
                  is ``counts`` (contrast) or ``found`` (find)

    After a frame ``counts`` holds ``[fail, weak, pass]`` (contrast) and
    ``found`` the number of matches (find)."""

    layer = fx.EFFECT
    animating = False

    def __init__(self, mode="boxes"):
        self.mode = mode
        self.vision = "protan"
        self.query = ""
        self.lens = None
        self.widgets = lambda: ()
        self.selected = None
        self.tally = lambda: None
        self.say = lambda mode, value: str(value)
        self.counts = [0, 0, 0]
        self.found = 0
        self.now = 0.0
        self.scan_from = None       # clock time the scan started, while it runs
        self.prev = None            # the last clean frame (mode repaints)
        self.flash = {}             # cell index -> clock time it changed
        self._memo = None           # (palette snapshot, memos)

    # ---- time -----------------------------------------------------------------
    def scan(self, app):
        """Sweep the scan line down the screen once."""
        self.scan_from = app.clock()
        self.animating = True
        app.invalidate()

    def scanning(self):
        return self.scan_from is not None

    def start(self, app, now):
        self.now = now

    def step(self, app, now):
        self.now = now
        if self.scan_from is not None and now - self.scan_from >= SCAN:
            self.scan_from = None
            app.invalidate()
        if self.flash:
            alive = {i: t for i, t in self.flash.items() if now - t < FADE}
            if len(alive) != len(self.flash):
                self.flash = alive
                app.invalidate()
        self.animating = self.scan_from is not None or bool(self.flash)
        return True

    def reset(self):
        """Forget the last frame and the flashes (the mode changed)."""
        self.prev = None
        self.flash = {}
        self.animating = self.scan_from is not None

    # ---- colours ----------------------------------------------------------------
    def memos(self, app):
        """The memos for ``app.palette`` (made again when it changes)."""
        tones = app.fx.tones()
        kept = self._memo
        if kept is None or kept[0] is not tones:
            pal = app.palette

            def ratio(pair):
                return contrast(tones.hex[pair[0]], tones.hex[pair[1]])

            def ink(pair):                  # (colour, ground) -> readable hex
                color, ground = pair
                g = tones.rgb[ground]
                return readable(pal, color, grounds=(tones.hex[ground],), least=3.0,
                                toward="#000000" if luma(g) > 140 else "#ffffff")

            def seen(pair):                 # (colour, vision) -> hex
                return hex_of(simulate(tones.rgb[pair[0]], pair[1]))

            kept = self._memo = (tones, _Memo(ratio), _Memo(ink), _Memo(seen))
        return kept

    # ---- drawing ------------------------------------------------------------------
    def region(self, scr):
        """``(x0, y0, x1, y1)`` the mode works in: the lens or the screen,
        above the scan line while it runs."""
        x0, y0, x1, y1 = 0, 0, scr.cols, scr.rows
        if self.lens is not None:
            lx, ly, lw, lh = self.lens
            x0, y0, x1, y1 = max(0, lx), max(0, ly), min(scr.cols, lx + lw), min(scr.rows, ly + lh)
        return x0, y0, max(x0, x1), max(y0, y1)

    def scan_row(self, scr):
        if self.scan_from is None:
            return None
        return int(scr.rows * max(0.0, self.now - self.scan_from) / SCAN)

    def paint(self, app, scr):
        mode = self.mode
        if mode == "off":
            return
        clean = fx.Frame.grab(scr)
        x0, y0, x1, y1 = self.region(scr)
        line = self.scan_row(scr)
        if line is not None:
            y1 = min(y1, line)
        ch, fg, bg, at = list(clean.ch), list(clean.fg), list(clean.bg), list(clean.at)
        cols = scr.cols
        memos = self.memos(app)
        if mode == "boxes":
            self._boxes(app, scr, ch, fg, bg, at, (x0, y0, x1, y1), memos)
        elif mode == "contrast":
            self._contrast(ch, fg, bg, at, cols, (x0, y0, x1, y1), memos, app)
        elif mode == "colours":
            self._colours(fg, bg, cols, (x0, y0, x1, y1), memos)
        elif mode == "repaints":
            self._repaints(clean, fg, bg, cols, (x0, y0, x1, y1), memos, app)
        elif mode == "find":
            self._find(ch, fg, bg, cols, (x0, y0, x1, y1), memos)
        if self.lens is not None:
            self._corners(ch, fg, cols, (x0, y0) + self.region(scr)[2:])
        cells = scr.cells
        for y in range(y0, max(y0, y1)):
            a, e = y * cols + x0, y * cols + x1
            if (ch[a:e] != clean.ch[a:e] or fg[a:e] != clean.fg[a:e] or bg[a:e] != clean.bg[a:e]
                    or at[a:e] != clean.at[a:e]):
                cells(x0, y, ch[a:e], fg[a:e], bg[a:e], at[a:e])
        if line is not None and 0 <= line < scr.rows:
            a = line * cols
            beam = [hex_of(mix(memos[0].rgb[b], (95, 215, 255), 0.6)) for b in clean.bg[a:a + cols]]
            cells(0, line, clean.ch[a:a + cols], memos[0].hexes(clean.fg[a:a + cols]), beam,
                  clean.at[a:a + cols])
        if mode in ("contrast", "find"):
            self._say(scr, app)

    @staticmethod
    def _pair(ch, fg, bg, at, i, cols):
        """A wide glyph's placeholder takes the glyph's colours."""
        if (i + 1) % cols and i + 1 < len(ch) and ch[i + 1] == "":
            fg[i + 1], bg[i + 1], at[i + 1] = fg[i], bg[i], at[i]

    def _boxes(self, app, scr, ch, fg, bg, at, box, memos):
        x0, y0, x1, y1 = box
        cols = scr.cols
        tones, _ratio, ink, _seen = memos
        page = tuple(app.page_rect())
        labels = {}
        for w, depth in self.widgets():
            rx, ry, rw, rh = w.x, w.y, w.w, w.h
            if rw < 1 or rh < 1 or (rx, ry, rw, rh) == page:
                continue
            if w is not self.selected and not outlined(w):
                continue
            color = DEPTH[depth % len(DEPTH)]
            heavy = w is self.selected
            glyphs = _HEAVY if heavy else _BOX
            if rh == 1:
                yy = ry
                if not y0 <= yy < y1:
                    continue
                for xx in range(max(rx, x0), min(rx + rw, x1)):
                    i = yy * cols + xx
                    if ch[i] == "":
                        continue
                    ground = hex_of(mix(tones.rgb[bg[i]], tones.rgb[color], 0.45))
                    bg[i] = ground
                    fg[i] = ink[(fg[i], ground)]
                    if heavy:
                        at[i] |= BOLD
                    self._pair(ch, fg, bg, at, i, cols)
                continue
            right, bottom = rx + rw - 1, ry + rh - 1
            for yy in range(max(ry, y0), min(ry + rh, y1)):
                edge_row = yy == ry or yy == bottom
                xs = range(max(rx, x0), min(rx + rw, x1)) if edge_row else \
                    [x for x in (rx, right) if x0 <= x < x1]
                for xx in xs:
                    i = yy * cols + xx
                    c = ch[i]
                    if c == "":
                        continue
                    if c == " " or (heavy and "\u2500" <= c <= "\u257f"):
                        if edge_row:
                            corner = xx == rx or xx == right
                            if corner:
                                c = glyphs[(0 if xx == rx else 1) + (0 if yy == ry else 2)]
                            else:
                                c = glyphs[4]
                        else:
                            c = glyphs[5]
                        ch[i] = c
                    fg[i] = ink[(color, bg[i])]
                    if heavy:
                        at[i] |= BOLD
                    self._pair(ch, fg, bg, at, i, cols)
            labels[(rx, ry, rw, rh)] = ("%s %d×%d" % (w.kind, rw, rh), color)
        for (rx, ry, rw, rh), (label, color) in labels.items():
            if len(label) + 2 > rw or not y0 <= ry < y1:
                continue
            text_ink = ink[("#000000" if luma(tones.rgb[color]) > 140 else "#ffffff", color)]
            for k, c in enumerate(label):
                xx = rx + 1 + k
                if x0 <= xx < x1:
                    i = ry * cols + xx
                    ch[i], fg[i], bg[i], at[i] = c, text_ink, color, BOLD
            # the rest of a word the label cut into (a panel's title) gives way
            xx = rx + 1 + len(label)
            while xx < min(rx + rw - 1, x1) and ch[ry * cols + xx].isalnum():
                i = ry * cols + xx
                ch[i], fg[i] = _BOX[4], ink[(color, bg[i])]
                xx += 1

    def _contrast(self, ch, fg, bg, at, cols, box, memos, app):
        x0, y0, x1, y1 = box
        tones, ratio, _ink, _seen = memos
        pal = app.palette
        inks = [readable(pal, "text", grounds=(color,), least=4.5,
                         toward="#000000" if luma(tones.rgb[color]) > 140 else "#ffffff")
                for _below, color in VERDICTS]
        counts = [0, 0, 0]
        for y in range(y0, y1):
            base = y * cols
            for i in range(base + x0, base + x1):
                c = ch[i]
                if c == "" or c == " ":
                    continue
                r = ratio[(fg[i], bg[i])]
                v = 0 if r < 3.0 else 1 if r < 4.5 else 2
                counts[v] += 1
                bg[i], fg[i] = VERDICTS[v][1], inks[v]
                self._pair(ch, fg, bg, at, i, cols)
        self.counts = counts

    def _colours(self, fg, bg, cols, box, memos):
        x0, y0, x1, y1 = box
        seen = memos[3]
        vision = self.vision
        for y in range(y0, y1):
            base = y * cols
            for i in range(base + x0, base + x1):
                fg[i] = seen[(fg[i], vision)]
                bg[i] = seen[(bg[i], vision)]

    def _repaints(self, clean, fg, bg, cols, box, memos, app):
        x0, y0, x1, y1 = box
        prev = self.prev
        if prev is not None and prev.fits(clean):
            pch, pfg, pbg, pat = prev.ch, prev.fg, prev.bg, prev.at
            for y in range(clean.rows):
                a, e = y * cols, (y + 1) * cols
                if (clean.ch[a:e] == pch[a:e] and clean.fg[a:e] == pfg[a:e]
                        and clean.bg[a:e] == pbg[a:e] and clean.at[a:e] == pat[a:e]):
                    continue
                for i in range(a, e):
                    if (clean.ch[i] != pch[i] or clean.fg[i] != pfg[i] or clean.bg[i] != pbg[i]
                            or clean.at[i] != pat[i]):
                        self.flash[i] = self.now
        self.prev = clean
        if self.flash:
            self.animating = True
        tones, _ratio, ink, _seen = memos
        flash = tones.rgb[FLASH]
        for i, t0 in self.flash.items():
            y, x = divmod(i, cols)
            if not (x0 <= x < x1 and y0 <= y < y1):
                continue
            age = max(0.0, self.now - t0) / FADE
            if age >= 1.0:
                continue
            ground = hex_of(mix(flash, tones.rgb[bg[i]], age))
            bg[i] = ground
            fg[i] = ink[(fg[i], ground)]

    def _find(self, ch, fg, bg, cols, box, memos):
        x0, y0, x1, y1 = box
        q = self.query.lower()
        self.found = 0
        if not q:
            return
        ink = memos[2][("#000000", FOUND)]
        for y in range(y0, y1):
            base = y * cols
            text, xs = [], []
            for x in range(x0, x1):
                c = ch[base + x]
                if not c:
                    continue
                low = c.lower()
                text.append(low)
                xs.extend([x] * len(low))
            line = "".join(text)
            at = line.find(q)
            while at >= 0:
                self.found += 1
                first, last = xs[at], xs[at + len(q) - 1]
                if last + 1 < x1 and ch[base + last + 1] == "":
                    last += 1
                for x in range(first, last + 1):
                    bg[base + x], fg[base + x] = FOUND, ink
                at = line.find(q, at + len(q))

    @staticmethod
    def _corners(ch, fg, cols, box):
        x0, y0, x1, y1 = box
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        for (x, y), c in (((x0, y0), "┌"), ((x1 - 1, y0), "┐"), ((x0, y1 - 1), "└"),
                          ((x1 - 1, y1 - 1), "┘")):
            i = y * cols + x
            if ch[i] != "" and not (x < cols - 1 and ch[i + 1] == ""):
                ch[i], fg[i] = c, "#ffffff"

    def _say(self, scr, app):
        rect = self.tally()
        if not rect:
            return
        x, y, w = rect
        if w < 1 or not 0 <= y < scr.rows:
            return
        value = self.counts if self.mode == "contrast" else self.found
        scr.fill(x, y, w, 1, " ", "text", "winBg", 0)
        cx = x
        for text, color, ground in self.say(self.mode, value):
            if cx >= x + w:
                break
            scr.text(cx, y, text, color, ground, 0, clip=x + w - cx)
            cx += len(text)


# --------------------------------------------------------------------------- #
class ModeStrip(Segmented):
    """The modes; Enter sweeps the scan line again (``on_enter(app)``)."""

    on_enter = None

    def on_key(self, key, app):
        if key == "ENTER" and self.on_enter is not None:
            self.on_enter(app)
            return True
        return super().on_key(key, app)


class LensSwitch(Toggle):
    """A ``Toggle`` that says when it flips: ``on_flip(on, app)``."""

    on_flip = None

    def _flipped(self, app):
        if self.on_flip is not None:
            self.on_flip(self.on, app)

    def on_key(self, key, app):
        done = super().on_key(key, app)
        if done:
            self._flipped(app)
        return done

    def on_click(self, app, lx, ly, btn=0):
        super().on_click(app, lx, ly, btn)
        self._flipped(app)


_STEPS = {"CTRL_LEFT": (-2, 0), "CTRL_RIGHT": (2, 0), "CTRL_UP": (0, -1), "CTRL_DOWN": (0, 1)}


class XRayPage(DemoPage):
    """An inspector over the live app: boxes, contrast, colour vision,
    repaints and find."""

    title = "@demo.xray.title"
    help = "@demo.xray.help"
    min_size = (64, 18)

    strip = lens_switch = visions = find = tally = tree = sub = root = None
    effect = None
    nodes = ()
    _capture = None
    _mouse = None
    _hover = None
    _shape = None

    def _t(self, key, **kw):
        return i18n.t("demo.xray." + key, **kw)

    # ---- state ------------------------------------------------------------------
    def mode(self):
        return MODES[max(0, min(len(MODES) - 1, int(self.state.get("mode", 0))))]

    def lens_rect(self, app):
        """The lens, kept inside the screen, or None while it is off."""
        if not self.state.get("lens"):
            return None
        w, h = min(LENS[0], app.cols), min(LENS[1], app.rows)
        cx, cy = self.state.get("lens_at") or (app.cols // 2, app.rows // 2)
        x = max(0, min(app.cols - w, cx - w // 2))
        y = max(0, min(app.rows - h, cy - h // 2))
        return x, y, w, h

    # ---- the page ---------------------------------------------------------------
    def content(self, app):
        t = self._t
        st = self.state
        self.strip = ModeStrip(0, 0, [t("mode." + m) for m in MODES], sel=MODES.index(self.mode()),
                               on_change=self._moded)
        self.strip.on_enter = self.sweep
        self.lens_switch = LensSwitch(0, 0, on=bool(st.get("lens")))
        self.lens_switch.on_flip = self._lensed
        self.visions = Segmented(0, 0, [t("vision." + v) for v in VISIONS],
                                 sel=int(st.get("vision", 0)), on_change=self._seen)
        # a plain TextInput tells on_change about a paste only, not about typing
        self.find = SearchInput(0, 0, 24, value=st.get("query", ""), placeholder=t("find.hint"),
                                on_change=self._typed)
        self.tally = Line("", role="textDim")
        controls = Flex(orientation="h", gap=2, sizes=["auto", 6, "auto", "1fr"], children=[
            self.strip, self.lens_switch, Label(0, 0, t("lens")),
            Line(t("keys"), role="textMuted", align="right")])
        self.sub = Flex(orientation="h", gap=2, sizes=self._tracks(), children=[
            self.visions, self.find, self.tally])
        self.tree = ListBox(0, 0, [], sel=int(st.get("tree", 0)), w=36, h=10,
                            on_select=self._picked)
        self.tree.status_hint = t("status.tree")
        table = Table(0, 0, [{"title": t("col.name"), "w": 12}, {"title": t("col.value"), "w": 8}],
                      [["alpha", "12"], ["beta", "7"], ["gamma", "31"]], w=26, h=7)
        specimen = Flex(orientation="v", gap=0, sizes=[1, 1, 1, 1, 1, 7, 1, 1], children=[
            Button(0, 0, t("spec.button")),
            Checkbox(0, 0, t("spec.check"), checked=True),
            TextInput(0, 0, 24, placeholder=t("spec.input")),
            Slider(0, 0, value=40, w=24),
            ProgressBar(0, 0, value=65, w=24),
            table,
            Badge(0, 0, t("spec.badge"), role="success"),
            Label(0, 0, t("spec.muted"), role="textMuted")])
        right = Framed(Panel(0, 0, 40, 18, t("panel.specimens")), specimen)
        body = Flex(orientation="h", gap=2, sizes=[36, "1fr"], children=[self.tree, right])
        self.root = Flex(orientation="v", fill=True, sizes=[1, 1, 1, 1, "1fr", 1], children=[
            Line(t("lacks")), controls, self.sub, Line(""), body,
            Line(t("foot"), role="textMuted")])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._describe()
        return [Backdrop(), self.root]

    def _tracks(self):
        mode = self.mode()
        if mode == "colours":
            return ["auto", 0, "1fr"]
        if mode == "find":
            return [0, 24, "1fr"]
        return [0, 0, "1fr"]

    def _describe(self):
        mode = self.mode()
        if self.tally is not None:
            self.tally.set_text("" if mode in ("contrast", "find") else self._t("about." + mode))
        if self.sub is not None:
            tracks = self._tracks()
            if list(self.sub.sizes) != tracks:
                self.sub.sizes = tracks

    def _skip(self, w):
        return isinstance(w, Backdrop) or w is self.root

    def widgets(self, app):
        """``[(widget, depth)]`` of the page, without the backdrop and the
        root layout (the page area itself)."""
        return walk(app, self._skip)

    def _items(self, app):
        self.nodes = self.widgets(app)
        return ["%s%s  %d,%d  %d×%d" % ("  " * d, w.kind, w.x, w.y, w.w, w.h)
                for w, d in self.nodes]

    def selected(self):
        if not self.nodes or self.tree is None:
            return None
        return self.nodes[max(0, min(len(self.nodes) - 1, self.tree.sel))][0]

    # ---- callbacks --------------------------------------------------------------
    def _moded(self, index, app):
        self.state["mode"] = index
        self._describe()
        if self.effect is not None:
            self.effect.mode = MODES[index]
            self.effect.reset()
        app.invalidate()

    def _seen(self, index, app):
        self.state["vision"] = index
        if self.effect is not None:
            self.effect.vision = VISIONS[index]

    def _typed(self, value, app):
        self.state["query"] = value
        if self.effect is not None:
            self.effect.query = value

    def _picked(self, index, app):
        self.state["tree"] = index
        if self.effect is not None:
            self.effect.selected = self.selected()

    def _lensed(self, on, app):
        self.state["lens"] = bool(on)
        if on:
            if self._hover is None:
                self._hover = (app.hover,)
            app.hover = True
        elif self._hover is not None:
            app.hover = self._hover[0]
            self._hover = None
        self._aim(app)

    def _aim(self, app):
        if self.effect is not None:
            self.effect.lens = self.lens_rect(app)
        app.invalidate()

    def sweep(self, app):
        """The scan line, once (nothing in a static app)."""
        if self.effect is not None and not app.static:
            self.effect.scan(app)

    def _say(self, mode, value):
        if mode == "find":
            return [(self._t("found", n=value), "text", "winBg")]
        out = []
        for n, (key, (_below, color)) in enumerate(zip(("fail", "weak", "pass"), VERDICTS)):
            out.append(("  ", color, color))
            out.append((" %s  " % self._t("count." + key, n=value[n]), "text", "winBg"))
        return out

    def _tally_rect(self):
        w = self.tally
        if w is None or w.w < 1:
            return None
        return w.x, w.y, w.w

    # ---- input ------------------------------------------------------------------
    def _keys(self, app, key):
        step = _STEPS.get(key)
        if step is None or not self.state.get("lens"):
            return key
        x, y, w, h = self.lens_rect(app)
        self.state["lens_at"] = (x + w // 2 + step[0], y + h // 2 + step[1])
        self._aim(app)
        return None

    def _mice(self, app, ev, prev):
        if (self.state.get("lens") and isinstance(ev, tuple) and len(ev) >= 3
                and ev[0] in ("MOUSE_MOVE", "MOUSE_DRAG")):
            self.state["lens_at"] = (ev[1], ev[2])
            self._aim(app)
        return prev(app, ev) if prev is not None else ev

    # ---- life cycle -------------------------------------------------------------
    def enter(self, app):
        st = self.state
        self._capture = nav.push_capture(app, self._keys)
        self._mouse = Link(app, "mouse_capture", self._mice, True)
        if st.get("lens"):
            self._hover = (app.hover,)
            app.hover = True
        self.tree.items = self._items(app)
        self._shape = self._signature()
        effect = XRay(self.mode())
        effect.vision = VISIONS[int(st.get("vision", 0))]
        effect.query = st.get("query", "")
        effect.lens = self.lens_rect(app)
        effect.widgets = lambda: self.widgets(app)
        effect.selected = self.selected()
        effect.tally = self._tally_rect
        effect.say = self._say
        host = getattr(app, "fx", None)
        if host is not None:
            self.effect = host.play(effect)
            if not app.static and not st.get("arrived"):
                st["arrived"] = True
                self.sweep(app)

    def _signature(self):
        return tuple((id(w), w.x, w.y, w.w, w.h, d) for w, d in self.nodes)

    def leave(self, app):
        host = getattr(app, "fx", None)
        if self.effect is not None and host is not None:
            host.drop(self.effect)
        self.effect = None
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        if self._mouse is not None:
            self._mouse.cut()
            self._mouse = None
        if self._hover is not None:
            app.hover = self._hover[0]
            self._hover = None
        return True

    def tick(self, app, now):
        if self.tree is None:
            return False
        nodes = self.widgets(app)
        shape = tuple((id(w), w.x, w.y, w.w, w.h, d) for w, d in nodes)
        if shape == self._shape:
            return False
        self.tree.items = self._items(app)
        self._shape = shape
        if self.effect is not None:
            self.effect.selected = self.selected()
        app.invalidate()
        return None


PAGE = PageInfo("xray", order=110, title="@demo.xray.title", blurb="@demo.xray.blurb",
                factory=XRayPage,
                tags=("inspector", "devtools", "debug", "contrast", "wcag", "colour blind",
                      "color blind", "repaint", "find", "boxes", "lens"))
