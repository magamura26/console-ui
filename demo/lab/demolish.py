"""
demolish.py: the screen falls into a heap of its own letters and puts
itself back.

A cell of consoleUI holds a glyph and two colours at a fixed place; nothing
in the library moves one. The effects on this page take a still of the
whole screen (``fx.Frame.grab``, the menu row and the status row included)
and turn every cell that is not a blank on the desktop colour into a
particle: its glyph, its colours, its attributes and its home. A wide glyph
and its placeholder are one particle two cells wide. Each frame the ground
(the still with every particle taken out) is written row by row with
``Screen.cells``, then every particle with one ``Screen.put`` at the
``int()`` of its position; ``put`` writes a wide glyph and its placeholder
together (checked: ``console_ui/screen.py``, the wide branch of ``put``).

The five effects (``EFFECTS``)
------------------------------
``Collapse``  the cells drop column by column and pile up in heaps on the
              bottom row (a sand pile: a cell rolls off a column that is two
              higher than its neighbour)
``Burst``     thrown out from the focused control, then gravity; they land
              on the same kind of heaps
``Vortex``    a spiral into the centre of the screen
``Melt``      the columns run down off the bottom, each at its own pace
``Quake``     the rows shake; nothing breaks

Each one goes out, holds ``HOLD`` seconds and comes back with every cell
flying home on its own delay; none takes longer than ``LONGEST`` seconds.
The positions are a function of time alone (no state carried between
steps), so a frame is the same whatever the tick rate; the random numbers
come from ``random.Random(7)``. "Slow motion" plays at a quarter of the
speed.

Any key or click ends the effect at once and is spent: the page has a key
capture, and a link in ``app.mouse_capture`` (``kit.hooks.Link``) for the
mouse. On the first entry of a live or recorded run the page builds itself
from falling cells (``Build``, 1.2 s): only the page area, so the menu row
and the status row (where a tour names its keys) stand while it does.

The places are worked out in ``paint`` from ``t``, which ``step`` sets, and
kept for that ``t``: a frame composed twice between two ticks costs one
reckoning.

Measured at 100x30 with 3000 particles (every cell a letter; Python 3.14,
Windows): the places 0.2 to 0.9 ms a frame (Vortex, with its sines, the
most), the paint 1.0 to 1.8 ms (the ground by rows, then 3000 ``put``),
taking a still apart 2 to 6 ms once (Collapse and Burst work out their
heaps then); Quake writes 30 shifted rows, 0.5 ms.
"""
import math
import random

from console_ui import i18n
from console_ui.widgets import Button, Panel, ProgressBar, Table, Toggle
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit import fx
from ..kit.bigtext import BigText
from ..kit.hooks import Link
from ..kit.page import DemoPage
from ..kit.widgets import Framed, Line
from ..registry import PageInfo

__all__ = ["DemolishPage", "Wreck", "Collapse", "Burst", "Vortex", "Melt", "Quake", "Build",
           "EFFECTS", "HOLD", "BACK", "STAGGER", "LONGEST", "SLOW", "particles"]

#: Seconds an effect holds its wreck before the cells fly home.
HOLD = 0.6
#: Seconds one cell takes to fly home.
BACK = 0.8
#: The latest a cell starts home, after the hold, seconds.
STAGGER = 0.4
#: No effect takes longer than this at full speed, seconds.
LONGEST = 4.0
#: The speed of "Slow motion".
SLOW = 0.25
#: The seed of every effect.
SEED = 7
#: The cells that are ground, not particles: blanks and the desktop's dots
#: on the desktop colour (a window's shadow included).
_GROUND_BG = ("desktopBg", "~desktopBg")
_GROUND_CH = (" ", "·")
#: What a particle leaves behind.
_HOLE = (" ", "text", "desktopBg", 0)


def _ease(q):
    if q <= 0.0:
        return 0.0
    if q >= 1.0:
        return 1.0
    return q * q * (3.0 - 2.0 * q)


def particles(frame, rect=None):
    """The particles of ``frame`` and its ground: ``(cells, ground)`` with
    ``cells`` a list of ``(x, y, glyph, fg, bg, at, width)`` in reading
    order and ``ground`` a ``Frame`` with every particle's cells blank on
    the desktop colour. ``rect`` ``(x, y, w, h)`` takes only the cells in
    it apart (None: the whole frame); the others stay in the ground."""
    cols, rows = frame.cols, frame.rows
    ch, fg, bg, at = frame.ch, frame.fg, frame.bg, frame.at
    gch, gfg, gbg, gat = list(ch), list(fg), list(bg), list(at)
    rx, ry, rw, rh = (0, 0, cols, rows) if rect is None else rect
    x0, x1 = max(0, rx), min(cols, rx + rw)
    out = []
    for y in range(max(0, ry), min(rows, ry + rh)):
        base = y * cols
        x = x0
        while x < x1:
            i = base + x
            c = ch[i]
            if c == "" or (c in _GROUND_CH and bg[i] in _GROUND_BG):
                x += 1
                continue
            wide = x + 1 < x1 and ch[i + 1] == ""
            w = 2 if wide else 1
            out.append((x, y, c, fg[i], bg[i], at[i], w))
            for k in range(w):
                gch[i + k], gfg[i + k], gbg[i + k], gat[i + k] = _HOLE
            x += w
    return out, fx.Frame(cols, rows, gch, gfg, gbg, gat)


def _pile(cols, rows, order, landing, widths, rng):
    """Slots on heaps at the bottom: for each particle (taken in ``order``)
    that lands on column ``landing[i]``, the column and row it comes to rest
    on. A cell rolls to a lower neighbour while it would stand two higher.
    Returns ``(xs, ys)``."""
    height = [0] * cols
    xs, ys = [0] * len(landing), [0] * len(landing)
    floor = rows - 1
    for i in order:
        w = widths[i]
        x = max(0, min(cols - w, int(landing[i])))
        for _ in range(cols):
            h = max(height[x:x + w])
            left = max(height[x - 1:x - 1 + w]) if x > 0 else rows * 4
            right = max(height[x + 1:x + 1 + w]) if x + w < cols else rows * 4
            low = min(left, right)
            if low >= h - 1:
                break
            if left == right:
                x += -1 if rng.random() < 0.5 else 1
            else:
                x += -1 if left < right else 1
        level = min(rows - 1, max(height[x:x + w]))
        for k in range(w):
            height[x + k] = level + 1
        xs[i], ys[i] = x, floor - level
    return xs, ys


# --------------------------------------------------------------------------- #
class Wreck(fx.Effect):
    """The base of the effects: a still, its particles, and their places
    over time. A subclass sets ``out`` (seconds going out) and writes
    ``scatter(t)`` (the places at ``t`` <= ``out``, into ``self.px`` and
    ``self.py``) after ``setup``.

    ``slow``    True: a quarter of the speed
    ``origin``  ``(x, y)`` a burst comes from (None: the screen's centre)

    ``t`` is the effect's own time (seconds at full speed since the first
    tick after ``play``); ``total`` its length."""

    layer = fx.EFFECT
    animating = True
    #: Seconds going out.
    out = 1.4

    def __init__(self, slow=False, origin=None, seed=SEED):
        self.speed = SLOW if slow else 1.0
        self.origin = origin
        self.seed = seed
        self.t = 0.0
        self.t0 = None
        self.frame = None           # the still
        self.ground = None
        self.cells = []
        self.px = self.py = ()      # places at ``self._at``
        self._at = None

    @property
    def total(self):
        return self.out + HOLD + STAGGER + BACK

    # ---- time -----------------------------------------------------------------
    def start(self, app, now):
        self.t0 = None
        self.t = 0.0

    def step(self, app, now):
        if self.t0 is None:
            self.t0 = now
            return True
        self.t = (now - self.t0) * self.speed
        return self.t < self.total

    # ---- particles ------------------------------------------------------------
    def setup(self, frame):
        """Take ``frame`` (the still) apart and work out where every cell
        goes."""
        self.frame = frame
        self.cells, self.ground = particles(frame)
        cells = self.cells
        self.hx = [c[0] for c in cells]
        self.hy = [c[1] for c in cells]
        self.wd = [c[6] for c in cells]
        rng = random.Random(self.seed)
        self.rng = rng
        self.prepare(rng)
        n = len(cells)
        self.px, self.py = [0] * n, [0] * n
        self.scatter(self.out)
        self.ex, self.ey = list(self.px), list(self.py)
        self.late = [rng.random() * STAGGER for _ in range(n)]
        self._at = None

    def prepare(self, rng):
        """Work out what ``scatter`` needs (after ``hx``, ``hy``, ``wd``)."""

    def scatter(self, t):
        """The places at time ``t`` of going out."""
        self.px, self.py = list(self.hx), list(self.hy)

    def home(self, u):
        """The places at ``u`` seconds after the hold: every cell on its way
        home, straight, eased, from where it lay."""
        hx, hy, ex, ey, late = self.hx, self.hy, self.ex, self.ey, self.late
        px, py = self.px, self.py
        for i in range(len(hx)):
            q = (u - late[i]) / BACK
            if q <= 0.0:
                px[i], py[i] = ex[i], ey[i]
            elif q >= 1.0:
                px[i], py[i] = hx[i], hy[i]
            else:
                q = q * q * (3.0 - 2.0 * q)
                px[i] = ex[i] + (hx[i] - ex[i]) * q
                py[i] = ey[i] + (hy[i] - ey[i]) * q

    def place(self, t):
        """``self.px``, ``self.py`` for time ``t``."""
        if self._at == t:
            return
        self._at = t
        if t < self.out:
            self.scatter(t)
        elif t < self.out + HOLD:
            self.px, self.py = list(self.ex), list(self.ey)
        else:
            self.home(t - self.out - HOLD)

    # ---- drawing --------------------------------------------------------------
    def paint(self, app, scr):
        if self.frame is None or not self.frame.fits(scr):
            self.setup(fx.Frame.grab(scr))
        self.place(self.t)
        self.draw(scr)

    def draw(self, scr):
        """The ground, then every particle that is on the screen."""
        ground = self.ground
        cols, rows = scr.cols, scr.rows
        cells = scr.cells
        for y in range(rows):
            cells(0, y, *ground.row(y))
        put = scr.put
        px, py, wd = self.px, self.py, self.wd
        for i, c in enumerate(self.cells):
            x, y = int(px[i]), int(py[i])
            if 0 <= y < rows and 0 <= x <= cols - wd[i]:
                put(x, y, c[2], c[3], c[4], c[5])


class Collapse(Wreck):
    """The cells drop column by column and pile up at the bottom."""

    out = 1.5
    #: Seconds the sweep takes from the left column to the right one.
    SWEEP = 0.6
    #: Seconds the longest fall takes.
    FALL = 0.75

    def prepare(self, rng):
        cols, rows = self.frame.cols, self.frame.rows
        n = len(self.hx)
        self.g = 2.0 * max(1, rows - 1) / (self.FALL * self.FALL)
        self.delay = [self.hx[i] * self.SWEEP / max(1, cols) + rng.random() * 0.15
                      for i in range(n)]
        order = sorted(range(n), key=lambda i: (-self.hy[i], self.hx[i]))
        self.tx, self.ty = _pile(cols, rows, order, self.hx, self.wd, rng)

    def scatter(self, t):
        hx, hy, tx, ty, delay = self.hx, self.hy, self.tx, self.ty, self.delay
        half_g = 0.5 * self.g
        px, py = self.px, self.py
        for i in range(len(hx)):
            u = t - delay[i]
            if u <= 0.0:
                px[i], py[i] = hx[i], hy[i]
                continue
            span = ty[i] - hy[i]
            if span <= 0:                   # the heap reaches its home: it slides
                q = u / 0.3 if u < 0.3 else 1.0
                px[i] = hx[i] + (tx[i] - hx[i]) * q
                py[i] = hy[i] + span * q
                continue
            d = half_g * u * u
            if d >= span:
                px[i], py[i] = tx[i], ty[i]
            else:
                px[i] = hx[i] + (tx[i] - hx[i]) * d / span
                py[i] = hy[i] + d


class Burst(Wreck):
    """Thrown out from ``origin``, then gravity; they land on heaps."""

    out = 1.6
    G = 60.0

    def prepare(self, rng):
        cols, rows = self.frame.cols, self.frame.rows
        ox, oy = self.origin if self.origin is not None else (cols // 2, rows // 2)
        n = len(self.hx)
        floor = rows - 1
        g = self.G
        vy0, land, when = [0.0] * n, [0.0] * n, [0.0] * n
        for i in range(n):
            dx, dy = self.hx[i] - ox, (self.hy[i] - oy) * 2.0
            dist = math.hypot(dx, dy) or 1.0
            push = 70.0 / (1.0 + dist / 12.0) + rng.random() * 12.0
            vx = dx / dist * push + (rng.random() - 0.5) * 6.0
            vy = max(-24.0, dy / dist * push * 0.5 - 6.0 - rng.random() * 10.0)
            # time to the floor (the later root), and where it would land
            drop = floor - self.hy[i]
            tf = (-vy + math.sqrt(vy * vy + 2.0 * g * max(0.0, drop))) / g
            vy0[i], land[i], when[i] = vy, self.hx[i] + vx * tf, tf
        order = sorted(range(n), key=lambda i: when[i])
        sx, sy = _pile(cols, rows, order, land, self.wd, rng)
        self.tx, self.ty, self.vy = sx, sy, vy0
        self.tl = [0.0] * n
        for i in range(n):
            drop = sy[i] - self.hy[i]
            vy = vy0[i]
            if vy * vy + 2.0 * g * drop < 0.0:             # cannot climb that high
                vy = vy0[i] = -math.sqrt(-2.0 * g * drop) - 1.0
            self.tl[i] = max(0.05, (-vy + math.sqrt(max(0.0, vy * vy + 2.0 * g * drop))) / g)

    def scatter(self, t):
        hx, hy, tx, ty, vy, tl = self.hx, self.hy, self.tx, self.ty, self.vy, self.tl
        half_g = 0.5 * self.G
        px, py = self.px, self.py
        for i in range(len(hx)):
            if t >= tl[i]:
                px[i], py[i] = tx[i], ty[i]
            else:
                px[i] = hx[i] + (tx[i] - hx[i]) * t / tl[i]
                py[i] = hy[i] + vy[i] * t + half_g * t * t


class Vortex(Wreck):
    """A spiral into the centre, and back out the way it came."""

    out = 1.4
    TURNS = 1.25
    #: How far in the cells go (1: into the very centre).
    DEPTH = 0.9

    def prepare(self, rng):
        cols, rows = self.frame.cols, self.frame.rows
        cx, cy = (cols - 1) / 2.0, (rows - 1) / 2.0
        self.cx, self.cy = cx, cy
        n = len(self.hx)
        self.r0, self.a0 = [0.0] * n, [0.0] * n
        rmax = math.hypot(cx, cy * 2.0) or 1.0
        self.lag = [0.0] * n
        for i in range(n):
            dx, dy = self.hx[i] - cx, (self.hy[i] - cy) * 2.0
            self.r0[i], self.a0[i] = math.hypot(dx, dy), math.atan2(dy, dx)
            self.lag[i] = (1.0 - self.r0[i] / rmax) * 0.4       # the rim goes first

    def _spin(self, i, q):
        r = self.r0[i] * (1.0 - self.DEPTH * q)
        a = self.a0[i] + q * 2.0 * math.pi * self.TURNS
        return self.cx + r * math.cos(a), self.cy + r * math.sin(a) * 0.5

    def scatter(self, t):
        px, py, lag = self.px, self.py, self.lag
        span = self.out - 0.4
        for i in range(len(px)):
            q = (t - lag[i]) / span
            q = 0.0 if q <= 0.0 else 1.0 if q >= 1.0 else q * q
            if q <= 0.0:
                px[i], py[i] = self.hx[i], self.hy[i]
            else:
                px[i], py[i] = self._spin(i, q)

    def home(self, u):
        px, py, late = self.px, self.py, self.late
        for i in range(len(px)):
            q = (u - late[i]) / BACK
            if q >= 1.0:
                px[i], py[i] = self.hx[i], self.hy[i]
            else:
                px[i], py[i] = self._spin(i, 1.0 - _ease(q))


class Melt(Wreck):
    """The columns run down off the bottom, each at its own pace."""

    out = 1.4
    SPREAD = 0.5

    def prepare(self, rng):
        cols, rows = self.frame.cols, self.frame.rows
        start = [rng.random() * self.SPREAD for _ in range(cols)]
        self.col_start = start
        run = self.out - self.SPREAD
        self.acc = 2.0 * (rows + 2) / (run * run)

    def scatter(self, t):
        hx, hy, start = self.hx, self.hy, self.col_start
        half = 0.5 * self.acc
        px, py = self.px, self.py
        for i in range(len(hx)):
            u = t - start[hx[i]]
            px[i] = hx[i]
            py[i] = hy[i] + (half * u * u if u > 0.0 else 0.0)


class Quake(Wreck):
    """The rows shake and calm down; no cell leaves its row."""

    out = 0.6
    CALM = 0.8
    #: The most columns a row moves.
    AMPLITUDE = 3.0

    @property
    def total(self):
        return self.out + HOLD + self.CALM

    def setup(self, frame):
        self.frame = frame

    def strength(self, t):
        if t < self.out:
            return t / self.out
        if t < self.out + HOLD:
            return 1.0
        return max(0.0, 1.0 - (t - self.out - HOLD) / self.CALM)

    def draw(self, scr):
        frame, t = self.frame, self.t
        cols, rows = frame.cols, frame.rows
        s = self.strength(t)
        lift = int(round(s * math.sin(t * 2.0 * math.pi * 5.0)))
        blank = [_HOLE[0]] * cols, [_HOLE[1]] * cols, [_HOLE[2]] * cols, [_HOLE[3]] * cols
        for y in range(rows):
            src = y - lift
            ch, fg, bg, at = frame.row(src) if 0 <= src < rows else blank
            dx = int(round(s * self.AMPLITUDE * math.sin(t * 2.0 * math.pi * 7.0 + y * 1.3)))
            dx = max(-cols, min(cols, dx))
            if dx > 0:
                ch, fg = blank[0][:dx] + ch[:cols - dx], blank[1][:dx] + fg[:cols - dx]
                bg, at = blank[2][:dx] + bg[:cols - dx], blank[3][:dx] + at[:cols - dx]
            elif dx < 0:
                ch, fg = ch[-dx:] + blank[0][:-dx], fg[-dx:] + blank[1][:-dx]
                bg, at = bg[-dx:] + blank[2][:-dx], at[-dx:] + blank[3][:-dx]
            scr.cells(0, y, ch, fg, bg, at)

    def place(self, t):
        pass


class Build(Wreck):
    """The entry: every cell of ``rect`` (the page area; None: the whole
    screen) falls from above the screen into its place, the bottom rows
    first; ``total`` is 1.2 s. The menu row and the status row stay."""

    FALL = 0.7
    SPREAD = 0.5

    def __init__(self, rect=None, slow=False, origin=None, seed=SEED):
        super().__init__(slow=slow, origin=origin, seed=seed)
        self.rect = rect

    @property
    def total(self):
        return self.SPREAD + self.FALL

    def prepare(self, rng):
        rows = self.frame.rows
        self.drop = [self.hy[i] + 1 + rng.random() * rows * 0.5 for i in range(len(self.hy))]
        self.delay = [(rows - 1 - self.hy[i]) / max(1, rows) * (self.SPREAD - 0.15)
                      + rng.random() * 0.15 for i in range(len(self.hy))]

    def setup(self, frame):
        self.frame = frame
        self.cells, self.ground = particles(frame, self.rect)
        self.hx = [c[0] for c in self.cells]
        self.hy = [c[1] for c in self.cells]
        self.wd = [c[6] for c in self.cells]
        self.prepare(random.Random(self.seed))
        self.px, self.py = list(self.hx), list(self.hy)
        self._at = None

    def place(self, t):
        if self._at == t:
            return
        self._at = t
        hx, hy, drop, delay = self.hx, self.hy, self.drop, self.delay
        px, py = self.px, self.py
        for i in range(len(hx)):
            q = (t - delay[i]) / self.FALL
            px[i] = hx[i]
            if q >= 1.0:
                py[i] = hy[i]
            elif q <= 0.0:
                py[i] = -1
            else:
                py[i] = hy[i] - drop[i] * (1.0 - q * q)


#: ``(key, class)`` of the five buttons, in their order.
EFFECTS = (("collapse", Collapse), ("burst", Burst), ("vortex", Vortex), ("melt", Melt),
           ("quake", Quake))


# --------------------------------------------------------------------------- #
class DemolishPage(DemoPage):
    """Five ways to break the screen, and the way back."""

    title = "@demo.demolish.title"
    help = "@demo.demolish.help"
    min_size = (60, 16)

    buttons = slow = root = None
    effect = None               # the effect playing, else None
    _capture = None
    _mouse = None
    _eat_release = False

    def _t(self, key, **kw):
        return i18n.t("demo.demolish." + key, **kw)

    def content(self, app):
        t = self._t
        self.buttons = [Button(0, 0, t("do." + key), variant="primary" if n == 0 else "default",
                               on_activate=self._starter(n))
                        for n, (key, _cls) in enumerate(EFFECTS)]
        self.slow = Toggle(0, 0, on=bool(self.state.get("slow", False)))
        rows = []
        for button, (key, _cls) in zip(self.buttons, EFFECTS):
            rows.append(Flex(orientation="h", gap=1, sizes=[14, "1fr"],
                             children=[button, Line(t("what." + key), role="textMuted")]))
        controls = Flex(orientation="v", gap=0, sizes=[1] * len(rows) + [1, 1],
                        children=rows + [Line(""),
                                         Flex(orientation="h", gap=1, sizes=[6, "1fr"],
                                              children=[self.slow, Line(t("slow"), role="text")])])
        left = Framed(Panel(0, 0, 36, 9, t("panel.tools")), controls)
        board = Table(0, 0, [{"title": t("col.part"), "w": 14},
                             {"title": t("col.state"), "w": 12}],
                      [[t("row.menu"), t("ok")], [t("row.page"), t("ok")],
                       [t("row.status"), t("ok")]], w=30, h=7)
        right_body = Flex(orientation="v", gap=0, sizes=[5, 1, 1, 1, 7],
                          children=[BigText(0, 0, "CELLS", colors=("accent", "info")),
                                    Line(""),
                                    Line(t("sample"), role="text"),
                                    ProgressBar(0, 0, value=72, w=30),
                                    board])
        right = Framed(Panel(0, 0, 40, 17, t("panel.page")), right_body)
        body = Flex(orientation="h", gap=2, pad=(1, 1), sizes=[36, "1fr"], children=[
            Flex(orientation="v", sizes=[9, "1fr"], children=[left, Flex()]),
            Flex(orientation="v", sizes=[17, "1fr"], children=[right, Flex()])])
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1],
                         children=[Line(t("lacks")), body,
                                   Line(t("keys"), role="textMuted")])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [self.root]

    # ---- playing --------------------------------------------------------------
    def _starter(self, n):
        return lambda app: self.play(app, n)

    def origin(self, app):
        """The centre of the focused control (where a burst comes from)."""
        w = app.focused()
        if w is None or w.w < 1:
            return None
        return w.x + w.w // 2, w.y + w.h // 2

    def playing(self, app):
        host = getattr(app, "fx", None)
        return self.effect is not None and host is not None and host.playing(self.effect)

    def start(self, app, effect):
        """Play ``effect`` in place of the one playing. Nothing in a static
        app, whose clock stands still."""
        host = getattr(app, "fx", None)
        if host is None or app.static:
            return None
        self.stop(app)
        self.effect = host.play(effect)
        return self.effect

    def play(self, app, n):
        """Effect ``n`` of ``EFFECTS``."""
        self.state["slow"] = self.slow is not None and self.slow.on
        return self.start(app, EFFECTS[n][1](slow=self.state["slow"], origin=self.origin(app)))

    def stop(self, app):
        """End the effect at once; True when one was playing."""
        was = self.playing(app)
        if self.effect is not None and getattr(app, "fx", None) is not None:
            app.fx.drop(self.effect)
        self.effect = None
        return was

    # ---- input while an effect plays --------------------------------------------
    def _keys(self, app, key):
        if self.playing(app):
            self.stop(app)
            return None
        return key

    def _mice(self, app, ev, prev):
        kind = ev[0] if isinstance(ev, tuple) and ev else None
        if self.playing(app) and kind in ("MOUSE_DOWN", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            self.stop(app)
            self._eat_release = kind == "MOUSE_DOWN"
            return None
        if self._eat_release and kind in ("MOUSE_DRAG", "MOUSE_UP"):
            if kind == "MOUSE_UP":
                self._eat_release = False
            return None
        return prev(app, ev) if prev is not None else ev

    # ---- life cycle -------------------------------------------------------------
    def enter(self, app):
        self._capture = nav.push_capture(app, self._keys)
        self._mouse = Link(app, "mouse_capture", self._mice, True)
        self._eat_release = False
        st = self.state
        if not app.static and not st.get("arrived") and getattr(app, "fx", None) is not None:
            st["arrived"] = True
            self.start(app, Build(app.page_rect()))

    def leave(self, app):
        self.stop(app)
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        if self._mouse is not None:
            self._mouse.cut()
            self._mouse = None
        self.state["slow"] = self.slow is not None and self.slow.on
        return True

    def tick(self, app, now):
        if self.effect is not None and not self.playing(app):
            self.effect = None
        return False


PAGE = PageInfo("demolish", order=100, title="@demo.demolish.title",
                blurb="@demo.demolish.blurb", factory=DemolishPage,
                tags=("particles", "physics", "gravity", "explode", "collapse", "vortex",
                      "melt", "quake", "effect"))
