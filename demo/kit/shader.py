"""
shader.py: Shader, a widget that paints a picture computed per frame.

Every cell is drawn as ``▀`` with the upper pixel as foreground and the
lower pixel as background, so a ``w`` x ``h`` widget shows ``w`` x ``2h``
square pixels. While it is on screen the app repaints at ``App.ANIM_INTERVAL``
(the widget reports ``animating``), unless the app is static or the shader
is paused.

    from demo.kit.shader import Shader, Plasma

    band = Shader(0, 1, 100, 6, "plasma", clock=app.clock)
    band = Shader(0, 1, 100, 6, Plasma(stops=("#101030", "accent", "#ffffff"), speed=0.5))
    band = Shader(0, 1, 40, 10, lambda x, y, t: (x * 6 % 256, y * 12 % 256, 128))
    band.paused = True                      # hold the current frame

The effect protocol
-------------------
An effect is any object with

    frame(w, h, t) -> list of h rows, each a list of w colours

where ``w`` and ``h`` are in pixels (``h`` is twice the widget's rows), ``t``
is seconds from the shader's clock, pixel (0, 0) is the top left one, and a
colour is a ``#rrggbb`` string or an ``(r, g, b)`` tuple. Strings are the
fast path: an effect that looks its colours up in a table of ready hex
strings pays nothing per pixel for formatting. Optional members:

    prepare(palette)   called before every frame with the app's palette, so
                       an effect can follow the theme
    version            bump it when the same (w, h, t) would now give another
                       picture (the shader keeps the last frame while the
                       time stands still)

A plain function ``f(x, y, t) -> colour`` is accepted too and called once
per pixel: fine for a small area or an experiment, slow for a full screen.
``EFFECTS`` maps names to effect classes; ``"plasma"`` and ``"starfield"``
ship here.
"""
import math
import random
import sys
import time

from console_ui.widgets import Widget

from .color import gradient, standout

__all__ = ["Shader", "Effect", "Plasma", "Starfield", "PixelEffect", "EFFECTS", "make_effect"]


class _HexOf(dict):
    """(r, g, b) -> '#rrggbb', computed once per colour."""

    def __missing__(self, c):
        if len(self) > 65536:
            self.clear()
        r, g, b = c
        v = self[c] = "#%02x%02x%02x" % (
            0 if r < 0 else 255 if r > 255 else int(r),
            0 if g < 0 else 255 if g > 255 else int(g),
            0 if b < 0 else 255 if b > 255 else int(b))
        return v


_HEX = _HexOf()

# width -> ["▀"] * width, the glyph row Shader.draw hands to Screen.cells.
_GLYPHS = {}

# One turn of a sine in 256 steps, as 0..255.
_SIN = [int(127.5 + 127.5 * math.sin(i * 2.0 * math.pi / 256.0)) for i in range(256)]
_ROT = []


def _sin_rotations():
    """256 translation tables (bytes): table ``p`` maps ``i`` to
    ``_SIN[(i + p) & 255]``. Made on first use."""
    if not _ROT:
        twice = _SIN + _SIN
        _ROT.extend(bytes(twice[k:k + 256]) for k in range(256))
    return _ROT


class Effect:
    """Base class for effects: ``frame`` plus the two optional members with
    do-nothing defaults. Subclassing is optional (see the module text)."""

    version = 0

    def prepare(self, palette):
        pass

    def frame(self, w, h, t):
        return [["#000000"] * w for _ in range(h)]

    @staticmethod
    def table(stops, palette=None, n=256, loop=True, levels=None):
        """``n`` hex strings running through ``stops`` (roles allowed when
        ``palette`` is given). With ``loop`` the last entry meets the first
        again, for effects that cycle through the table. ``levels`` is
        the number of colour steps the table is cut into: fewer steps make
        longer runs of equal cells, which is fewer bytes to the terminal."""
        stops = list(stops)
        if loop and len(stops) > 1:
            stops.append(stops[0])
        n = max(1, int(n))
        k = n if not levels else max(2, min(n, int(levels)))
        if palette is not None:
            tab = gradient(stops, k, palette)
        else:
            tab = [c if isinstance(c, str) else _HEX[tuple(c)] for c in gradient(stops, k)]
        return tab if k == n else [tab[i * k // n] for i in range(n)]


class PixelEffect(Effect):
    """Wraps ``fn(x, y, t) -> colour``: one call per pixel."""

    def __init__(self, fn):
        self.fn = fn

    def frame(self, w, h, t):
        fn = self.fn
        xs = range(w)
        return [[fn(x, y, t) for x in xs] for y in range(h)]


class Plasma(Effect):
    """The classic plasma: four sine fields (across, down, diagonal, radial)
    added up and looked up in a colour table.

    ``stops``   colours of the table, roles or hex; roles follow the theme
    ``speed``   1.0 is a calm drift; negative runs it backwards
    ``scale``   size of the blobs; larger is finer
    ``levels``  colour steps in the table (2..256). 64 looks smooth and
                sends about half the bytes of 256 for a full screen.
    """

    def __init__(self, stops=("desktopBg", "accent", "info", "winBg"), speed=1.0, scale=1.0,
                 levels=64):
        self.stops = tuple(stops)
        self.speed = float(speed)
        self.scale = float(scale)
        self.levels = int(levels)
        self._key = None
        self._table = None
        self._geo = (None, None)
        self._bplanes = None
        self._lanes = (None, 0, 0)

    def prepare(self, palette):
        key = tuple(gradient(self.stops, len(self.stops), palette))
        if key != self._key:
            self._key = key
            self._table = self.table(key, None, 256, levels=self.levels)
            self.version += 1

    def _geometry(self, w, h):
        key = (w, h, self.scale)
        if self._geo[0] != key:
            k = self.scale
            xa = [int(x * 5.3 * k) & 255 for x in range(w)]
            xd = [int(x * 3.1 * k) for x in range(w)]
            ya = [int(y * 7.9 * k) & 255 for y in range(h)]
            yd = [int(y * 4.7 * k) for y in range(h)]
            mx, my = w / 2.0, h / 2.0
            rad = [[int(math.hypot(x - mx, y - my) * 9.0 * k) & 255 for x in range(w)]
                   for y in range(h)]
            self._geo = (key, (xa, xd, ya, yd, rad))
        return self._geo[1]

    #: Compute a frame with whole-frame byte operations (``bytes.translate``
    #: for the sine lookups, one big-integer sum for the four fields) and one
    #: table lookup per pixel. False: the plain per-pixel loop. Both give
    #: the same picture.
    fast = True

    def _planes(self, w, h):
        """The geometry as four byte strings of ``w * h`` values, row after
        row: the index into the sine table of each field before its phase
        is added (across, down, diagonal, radial)."""
        key = (w, h, self.scale)
        got = self._bplanes
        if got is None or got[0] != key:
            xa, xd, ya, yd, rad = self._geometry(w, h)
            planes = (bytes(xa) * h,
                      b"".join(bytes((v,)) * w for v in ya),
                      bytes((d + e) & 255 for e in yd for d in xd),
                      b"".join(bytes(r) for r in rad))
            got = self._bplanes = (key, planes)
        return got[1]

    def _frame_fast(self, pal, w, h, t):
        n = w * h
        if n <= 0:
            return [[] for _ in range(h)]
        order = sys.byteorder
        lo = 0 if order == "little" else 1
        lanes = self._lanes
        if lanes[0] != n:
            # 1 in every 16-bit lane of an n-lane integer, and 255 in every
            # lane (the mask that keeps a lane's low byte).
            ones = int.from_bytes((b"\x01\x00" if lo == 0 else b"\x00\x01") * n, order)
            lanes = self._lanes = (n, ones, ones * 255)
        tt = t * self.speed
        phases = (int(tt * 23.0), int(tt * 31.0), int(tt * 17.0), int(tt * -41.0))
        rot = _sin_rotations()
        buf = bytearray(2 * n)
        # The colour shift in every lane, then the four fields: each pixel's
        # sin[(index + phase) & 255] widened to its 16-bit lane of one big
        # integer, so they add up lane by lane (at most 1023 + 1020, no
        # carry into the next lane).
        total = (int(tt * 12.0) & 1023) * lanes[1]
        for plane, p in zip(self._planes(w, h), phases):
            buf[lo::2] = plane.translate(rot[p & 255])
            total += int.from_bytes(buf, order)
        # (sum >> 2) & 255 in every lane: the shift moves two bits of each
        # lane into the top of the one below, which the mask clears. The
        # low byte of each lane is then the colour's index.
        index = ((total >> 2) & lanes[2]).to_bytes(2 * n, order)[lo::2]
        flat = list(map(pal.__getitem__, index))
        return [flat[i:i + w] for i in range(0, n, w)]

    def frame(self, w, h, t):
        pal = self._table
        if pal is None:
            pal = self._table = self.table(
                [s for s in self.stops if isinstance(s, str) and s.startswith("#")]
                or ["#000000", "#ffffff"], None, 256, levels=self.levels)
        if self.fast:
            return self._frame_fast(pal, w, h, t)
        xa, xd, ya, yd, rad = self._geometry(w, h)
        sin = _SIN
        tt = t * self.speed
        p1, p2 = int(tt * 23.0), int(tt * 31.0)
        p3, p4 = int(tt * 17.0), int(tt * -41.0)
        shift = int(tt * 12.0)
        col = [sin[(a + p1) & 255] + shift for a in xa]
        rows = []
        for y in range(h):
            base = sin[(ya[y] + p2) & 255]
            dy = yd[y] + p3
            rows.append([pal[((c + base + sin[(d + dy) & 255] + sin[(r + p4) & 255]) >> 2) & 255]
                         for c, d, r in zip(col, xd, rad[y])])
        return rows


class Starfield(Effect):
    """Stars flying past. Each star has a fixed direction and a depth that
    runs toward the viewer with the time and starts again at the back, so
    the picture at ``t`` depends on nothing but ``t``. Near stars are
    brighter and leave a short trail.

    ``count``  number of stars
    ``speed``  1.0 is a slow cruise
    ``stops``  colours from the background to the brightest star
    ``rng``    a ``random.Random`` for the stars; None is a fixed seed
    """

    LEVELS = 24

    def __init__(self, count=260, speed=1.0, stops=("desktopBg", "textMuted", "text", "title"),
                 rng=None):
        rng = rng or random.Random("scene/stars")
        self.stars = [(rng.uniform(-1.0, 1.0), rng.uniform(-1.0, 1.0), rng.random())
                      for _ in range(int(count))]
        self.speed = float(speed)
        self.stops = tuple(stops)
        self._key = None
        self._table = None

    def prepare(self, palette):
        stops = self.stops
        key = tuple(gradient(stops, len(stops), palette))
        near = standout(palette, stops[-1], stops[0])
        if near != key[-1]:
            # The nearest star would not show on this theme's ground: run
            # from the ground to a colour that does.
            key = tuple(gradient([key[0], near], len(stops)))
        if key != self._key:
            self._key = key
            self._table = gradient(key, self.LEVELS)
            self.version += 1

    def frame(self, w, h, t):
        if self._table is None:
            self.prepare({})
        table = self._table
        top = self.LEVELS - 1
        rows = [[table[0]] * w for _ in range(h)]
        cx, cy = w / 2.0, h / 2.0
        drift = t * self.speed * 0.11
        for x, y, z0 in self.stars:
            z = 0.03 + 0.97 * ((z0 - drift) % 1.0)          # 1 far, 0.03 near
            sx, sy = int(cx + x / z * cx * 0.5), int(cy + y / z * cy * 0.5)
            if 0 <= sx < w and 0 <= sy < h:
                level = max(1, int((1.0 - z) ** 1.5 * top + 0.5))
                rows[sy][sx] = table[level]
                if z < 0.3:                                 # a trail, back along its path
                    z2 = z + 0.02
                    tx, ty = int(cx + x / z2 * cx * 0.5), int(cy + y / z2 * cy * 0.5)
                    if (tx, ty) != (sx, sy) and 0 <= tx < w and 0 <= ty < h:
                        rows[ty][tx] = table[max(1, level // 2)]
        return rows


#: name -> effect class (called without arguments). The lab adds its own
#: (``demo/lab/scene.py``: ``"fire"``).
EFFECTS = {"plasma": Plasma, "starfield": Starfield}


def make_effect(spec):
    """An effect object from a name in ``EFFECTS``, an object with
    ``frame``, or a per-pixel function."""
    if isinstance(spec, str):
        try:
            return EFFECTS[spec]()
        except KeyError:
            raise ValueError("unknown effect %r (have: %s)"
                             % (spec, ", ".join(sorted(EFFECTS)))) from None
    if hasattr(spec, "frame"):
        return spec
    if callable(spec):
        return PixelEffect(spec)
    raise TypeError("effect must be a name, an object with frame() or a function, not %r"
                    % (spec,))


class Shader(Widget):
    """A ``w`` x ``h`` cell area showing ``effect`` at ``w`` x ``2h`` pixels.

    ``effect``  a name from ``EFFECTS``, an effect object, or ``f(x, y, t)``
    ``clock``   callable returning seconds; None uses ``app.clock`` when the
                app has one (the demo's does), else ``time.monotonic``
    ``static``  True never animates (one frame at the clock's value); None
                follows ``app.static``
    ``paused``  attribute; True holds the frame that is showing
    ``step``    attribute; seconds per frame: the clock is cut down to a
                whole number of steps, so the picture changes at most
                ``1 / step`` times a second, however often the app draws
                (a key between two steps redraws the same picture). None
                (the default) takes the clock as it is, and so does an app
                with ``uncapped`` set

    ``animating`` is what the app reads to repaint at animation speed: True
    unless paused or static. ``t`` is the time of the frame drawn last."""

    kind = "shader"
    stretch = "both"

    def __init__(self, x, y, w, h, effect="plasma", clock=None, static=None, name=None):
        super().__init__(x, y, w, h, focusable=False, name=name)
        self.effect = make_effect(effect)
        self.clock = clock
        self.static = static
        self.paused = False
        self.step = None
        self.t = None
        self._app_static = False
        self._last = (None, None)           # (key, rows) of the frame drawn last

    @property
    def animating(self):
        if self.paused:
            return False
        return not (self._app_static if self.static is None else self.static)

    @property
    def cache_draw(self):
        # A frame that stands still is a pure function of the widget's
        # state, so the app may replay its cells instead of drawing.
        return not self.animating

    def set_effect(self, effect):
        self.effect = make_effect(effect)

    def pixels(self, w, h, t, palette=None):
        """The effect's picture at time ``t`` as ``h`` rows of ``w`` hex
        strings (``palette`` is handed to the effect's ``prepare``)."""
        effect = self.effect
        if palette is not None:
            prepare = getattr(effect, "prepare", None)
            if prepare is not None:
                prepare(palette)
        key = (w, h, t, id(effect), getattr(effect, "version", 0))
        if self._last[0] == key:
            return self._last[1]
        rows = effect.frame(w, h, t)
        if rows and rows[0] and not isinstance(rows[0][0], str):
            hx = _HEX
            rows = [[c if isinstance(c, str) else hx[tuple(c)] for c in row] for row in rows]
        object.__setattr__(self, "_last", (key, rows))
        return rows

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        if self.static is None:
            now_static = bool(getattr(app, "static", False))
            if now_static != self._app_static:
                object.__setattr__(self, "_app_static", now_static)
        if self.t is not None and not self.animating:
            now = self.t                    # the time stands still
        else:
            clock = self.clock or getattr(app, "clock", None) or time.monotonic
            now = clock()
            step = self.step
            if step and not getattr(app, "uncapped", False):
                # (uncapped: every frame a new picture, so the frame rate
                # shows what drawing costs)
                now = math.floor(now / step + 1e-6) * step     # (a clock summed from steps)
            object.__setattr__(self, "t", now)
        cx0, cy0, cx1, cy1 = scr.clip_rect
        xa, xb = max(x, cx0), min(x + w, cx1)
        ya, yb = max(y, cy0), min(y + h, cy1)
        if xa >= xb or ya >= yb:
            return
        rows = self.pixels(w, h * 2, now, t)
        # One row of cells per screen row (Screen.cells clips to the screen
        # and the clip rect): the upper pixel row is the foreground of
        # "▀", the lower one its background. The glyph list is kept per
        # width; cells copies what it writes, so the lists are reused.
        glyphs = _GLYPHS.get(w)
        if glyphs is None:
            if len(_GLYPHS) > 64:
                _GLYPHS.clear()
            glyphs = _GLYPHS[w] = ["▀"] * w
        cells = scr.cells
        for yy in range(ya, yb):
            r = (yy - y) * 2
            if r + 1 >= len(rows):
                break
            top, low = rows[r], rows[r + 1]
            if len(top) == w and len(low) == w:
                cells(x, yy, glyphs, top, low)
            else:                           # a row of another length: as many as both have
                n = min(len(top), len(low), w)
                if n > 0:
                    cells(x, yy, glyphs[:n], list(top[:n]), list(low[:n]))
