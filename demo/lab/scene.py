"""
scene.py: full-page pixel effects and a Mandelbrot explorer.

consoleUI paints characters. A cell drawn as ``▀`` shows two colours, one
above the other, so a widget that sets both per cell has square pixels to
work with: ``demo.kit.shader.Shader`` does that for an *effect*, an object
with ``frame(w, h, t)`` returning rows of colours. Five scenes use it, or
do without it:

* **plasma**: the kit's own effect;
* **fire** and **starfield**: two effects of this module, registered in
  the kit's ``EFFECTS`` under those names. Both are pure functions of the
  time (noise scrolled by ``t``; stars placed by ``t``), take their colours
  from the theme and stand still in a static app;
* **rain**: falling glyphs, a widget of characters, not pixels (``Rain``);
* **mandelbrot**: ``Mandel``. The picture is kept as escape counts and
  coloured at draw time, so a theme change costs nothing. A view takes too
  long to compute in one frame, so rows are computed by ``App.run_worker``
  on a thread, a coarse pass first, and handed over a few at a time; each
  batch repaints. A new view cancels the render in progress and shows the
  old picture stretched to it until the new rows arrive. ``leave`` and a
  change of scene cancel the worker. A static app computes in the draw.

The scenes paint on the desktop colour, which is dark in most light themes
as well, where the text colours are dark too. ``standout`` moves a star or
glyph colour that would not show there toward white (or black).

The wheel event the app hands a widget has no position. The page reads the
position off ``App.mouse_capture`` (saved in ``enter``, put back in
``leave``) so the wheel zooms at the pointer.

``Deck`` shows one scene at a time and is the page's one focus stop on the
stage; it hands keys and the mouse to the scene.
"""
import math
import random
import sys

from console_ui import BOLD, i18n
from console_ui.screen import display_width
from console_ui.widgets import Widget, paint, place
from console_ui.widgets_layout import Flex, Segmented

from ..kit import sim
from ..kit.color import gradient, hex_of, mix, standout, to_hex, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import EFFECTS, Effect, Plasma, Shader, Starfield
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["ScenePage", "Deck", "Fire", "Starfield", "Rain", "Mandel", "mandel_row",
           "row_order", "SCENES"]

#: The scenes, in the order of the switch.
SCENES = ("plasma", "fire", "stars", "rain", "mandel")
_BLACK = (0, 0, 0)


# --------------------------------------------------------------------------- #
# fire
# --------------------------------------------------------------------------- #
def _noise(rng, size=64, cell=8):
    """A ``size`` x ``size`` texture of smooth noise, 0..255, that tiles in
    both directions: random values on a grid of ``cell``, blended between."""
    n = size // cell
    grid = [[rng.random() for _ in range(n)] for _ in range(n)]
    ease = []
    for k in range(cell):
        f = k / float(cell)
        ease.append(f * f * (3.0 - 2.0 * f))
    out = []
    for y in range(size):
        gy, fy = divmod(y, cell)
        r0, r1, ty = grid[gy % n], grid[(gy + 1) % n], ease[fy]
        row = []
        for x in range(size):
            gx, fx = divmod(x, cell)
            a0, a1 = r0[gx % n], r0[(gx + 1) % n]
            b0, b1 = r1[gx % n], r1[(gx + 1) % n]
            top = a0 + (a1 - a0) * ease[fx]
            low = b0 + (b1 - b0) * ease[fx]
            row.append(int((top + (low - top) * ty) * 255.0))
        out.append(row)
    return out


class Fire(Effect):
    """Flames. Two layers of smooth noise scroll upward at different
    speeds; their sum, cooled toward the top and heated at the bottom, is
    looked up in a table that runs from the background through ``danger``
    and ``warning`` to near white.

    ``stops``  colours of the table, coldest first; roles follow the theme
    ``speed``  1.0 is a steady burn
    ``rng``    a ``random.Random`` for the noise; None is a fixed seed
    """

    SIZE = 64

    def __init__(self, stops=("desktopBg", "danger", "warning", "#fff6d0"), speed=1.0, rng=None):
        self.stops = tuple(stops)
        self.speed = float(speed)
        rng = rng or random.Random("scene/fire")
        self.coarse = _noise(rng, self.SIZE, 16)
        self.fine = _noise(rng, self.SIZE, 8)
        self._key = None
        self._heat = None
        self._geo = (None, None)
        self._lanes = (None,)

    def prepare(self, palette):
        key = tuple(gradient(self.stops, len(self.stops), palette))
        if key != self._key:
            self._key = key
            table = self.table(key, None, 256, loop=False, levels=48)
            # heat as the frame computes it: two noise values plus a row
            # offset, anything from far too cold to far too hot
            self._heat = [table[max(0, min(255, (i - 512) // 2))] for i in range(1280)]
            self.version += 1

    def _geometry(self, w, h):
        key = (w, h)
        if self._geo[0] != key:
            mask = self.SIZE - 1
            xs = [x & mask for x in range(w)]
            wide = [(x * 3 // 4) & mask for x in range(w)]
            a = [[row[x] for x in wide] for row in self.coarse]
            b = [[row[x] for x in xs] for row in self.fine]
            off = []
            for y in range(h):
                up = 1.0 - y / float(max(1, h - 1))         # 1 at the top
                bias = -250.0 * up ** 1.3 + 95.0 * (1.0 - up) ** 3
                off.append(512 + 2 * int(bias))
            self._geo = (key, (a, b, off))
        return self._geo[1]

    #: Add the two noise layers and the row offsets for the whole frame at
    #: once (16-bit lanes of one big integer) and look each pixel up once.
    #: False: the plain per-pixel loop. Both give the same picture.
    fast = True

    def _frame_fast(self, heat, w, h, t):
        n = w * h
        if n <= 0:
            return [[] for _ in range(h)]
        key = (w, h)
        got = self._lanes
        if got[0] != key:
            a, b, off = self._geometry(w, h)
            order = sys.byteorder
            lo = 0 if order == "little" else 1
            lane = (lambda v: v.to_bytes(2, order))
            # the noise rows as bytes, and the row offsets as one n-lane integer
            got = self._lanes = (key, [bytes(r) for r in a], [bytes(r) for r in b],
                                 int.from_bytes(b"".join(lane(o) * w for o in off), order), lo)
        _key, arows, brows, offs, lo = got
        order = sys.byteorder
        mask = self.SIZE - 1
        tt = t * self.speed
        s1, s2 = int(tt * 14.0), int(tt * 31.0)
        buf = bytearray(2 * n)
        total = offs
        for rows_, s in ((arows, s1), (brows, s2)):
            buf[lo::2] = b"".join([rows_[(y + s) & mask] for y in range(h)])
            total += int.from_bytes(buf, order)
        flat = list(map(heat.__getitem__, memoryview(total.to_bytes(2 * n, order)).cast("H")))
        return [flat[i:i + w] for i in range(0, n, w)]

    def frame(self, w, h, t):
        if self._heat is None:
            self.prepare({})
        heat = self._heat
        if self.fast:
            return self._frame_fast(heat, w, h, t)
        a, b, off = self._geometry(w, h)
        mask = self.SIZE - 1
        tt = t * self.speed
        s1, s2 = int(tt * 14.0), int(tt * 31.0)
        rows = []
        for y in range(h):
            o = off[y]
            rows.append([heat[p + q + o]
                         for p, q in zip(a[(y + s1) & mask], b[(y + s2) & mask])])
        return rows


EFFECTS.setdefault("fire", Fire)


# --------------------------------------------------------------------------- #
# falling glyphs
# --------------------------------------------------------------------------- #
class Rain(Widget):
    """Columns of glyphs falling at their own speeds: characters, one cell
    each, the head of a column bright and its tail fading into the
    background. Where every head is depends only on the time, so a static
    app shows one still frame.

    ``clock``  callable returning seconds; None uses ``app.clock``
    ``rng``    a ``random.Random`` for the columns; None is a fixed seed
    """

    kind = "rain"
    stretch = "both"
    GLYPHS = "0123456789ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ:=*+<>"
    LEVELS = 12

    def __init__(self, clock=None, rng=None):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.clock = clock
        self.rng = rng or random.Random("scene/rain")
        self.cols = []              # per column: [(speed, length, phase, gap), ...]
        self.t = None
        self._static = False
        self._shades = (None, None)

    @property
    def animating(self):
        return not self._static

    def column(self, x):
        """The streams of column ``x`` (made on first use, in order, so a
        column is the same at every width)."""
        cols, rng = self.cols, self.rng
        while len(cols) <= x:
            streams = []
            for _ in range(2):
                streams.append((rng.uniform(5.0, 19.0), rng.randint(5, 18),
                                rng.uniform(0.0, 90.0), rng.randint(10, 60)))
            cols.append(streams)
        return cols[x]

    def shades(self, palette):
        """``(head, [tail colours, brightest first], background)``."""
        key = (standout(palette, "title"), standout(palette, "success", least=64),
               to_hex(palette, "desktopBg"))
        if self._shades[0] != key:
            head, body, bg = key
            tail = [mix(body, bg, k / float(self.LEVELS + 2)) for k in range(self.LEVELS)]
            self._shades = (key, (head, tail, bg))
        return self._shades[1]

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        static = bool(getattr(app, "static", False))
        if static != self._static:
            object.__setattr__(self, "_static", static)
        clock = self.clock or getattr(app, "clock", None)
        now = clock() if clock is not None else 0.0
        object.__setattr__(self, "t", now)
        head, tail, bg = self.shades(t)
        glyphs, n, levels = self.GLYPHS, len(self.GLYPHS), self.LEVELS
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", bg, bg, 0)
            put = scr.put
            for cx in range(w):
                for speed, length, phase, gap in self.column(cx):
                    top = int((now * speed + phase) % (h + length + gap))
                    for k in range(length):
                        cy = top - k
                        if cy < 0:
                            break
                        if cy >= h:
                            continue
                        flip = int(now * 3.0 + ((cx * 5 + cy * 3) % 7) / 7.0)
                        glyph = glyphs[(cx * 31 + cy * 17 + flip * 7) % n]
                        if k == 0:
                            put(x + cx, y + cy, glyph, head, bg, BOLD)
                        else:
                            put(x + cx, y + cy, glyph, tail[k * levels // length], bg, 0)


# --------------------------------------------------------------------------- #
# mandelbrot
# --------------------------------------------------------------------------- #
def mandel_row(x0, span, y0, n, depth):
    """Escape counts of one pixel row: pixel ``i`` is the point
    ``x0 + i * span, y0``. A count of ``depth`` means the point did not
    escape (it is taken to be in the set)."""
    out = []
    add = out.append
    y2 = y0 * y0
    for i in range(n):
        cr = x0 + i * span
        # the main cardioid and the period-2 bulb never escape
        xm = cr - 0.25
        q = xm * xm + y2
        if q * (q + xm) <= 0.25 * y2 or (cr + 1.0) * (cr + 1.0) + y2 <= 0.0625:
            add(depth)
            continue
        zr = zi = 0.0
        k = 0
        while k < depth:
            r2, i2 = zr * zr, zi * zi
            if r2 + i2 > 4.0:
                break
            zi = 2.0 * zr * zi + y0
            zr = r2 - i2 + cr
            k += 1
        add(k)
    return out


def row_order(n):
    """Rows ``0..n-1`` in the order a render takes them: every eighth, then
    the ones between, so a rough picture is there after an eighth of the
    work."""
    return [y for step, first in ((8, 0), (8, 4), (4, 2), (2, 1)) for y in range(first, n, step)]


class Mandel(Widget):
    """The Mandelbrot set, to walk around in.

    ``memory``  a dict the view is kept in (``cx``, ``cy``, ``span``,
                ``depth``): the page's state, so a remount comes back to
                the same place

    The view: ``cx, cy`` is the point at the centre, ``span`` the size of
    one pixel, ``depth`` the iteration limit. ``view()`` gives its
    rectangle. ``zoom``, ``pan``, ``deepen`` and ``home`` change it; the
    mouse and the keys call those (wheel: zoom at ``pointer``, the screen
    cell the page saw the pointer in last; drag: pan; arrows: pan; ``+`` /
    ``-``: zoom; ``]`` / ``[``: depth; Home: start again).

    ``rows`` holds escape counts per pixel (two pixel rows per cell row),
    -1 where nothing is known yet. ``pending()`` is the number of rows the
    current view still waits for; ``worker`` is the render in progress or
    None."""

    kind = "mandel"
    stretch = "both"
    START = (-0.6, 0.0)
    #: Units the first view shows across and down.
    START_SIZE = (3.3, 2.5)
    DEPTHS = (32, 64, 128, 256, 512, 1024)
    #: Rows a worker hands over at a time.
    BATCH = 4
    STOPS = ("winBg2", "info", "accent", "warning", "danger", "secondary")

    def __init__(self, memory=None):
        super().__init__(0, 0, 40, 12, focusable=False)
        self.memory = memory if memory is not None else {}
        m = self.memory
        self.cx, self.cy = float(m.get("cx", self.START[0])), float(m.get("cy", self.START[1]))
        self.span = float(m.get("span", 0.0))       # 0: fit the start view to the size
        self.depth = int(m.get("depth", 64))
        self.rows = []
        self.fresh = []             # per pixel row: computed for the current view
        self.shown = None           # (pw, ph, cx, cy, span, depth) the rows are for
        self.worker = None
        self.gen = 0                # counts renders; a late batch of an old one is dropped
        self.pointer = None
        self.status_hint = ""
        self._grip = None
        self._table = (None, None)

    # ---- the view -----------------------------------------------------------
    def pixels(self):
        """``(columns, rows)`` of pixels."""
        return max(0, self.w), max(0, self.h * 2)

    def fit_span(self):
        """The pixel size at which the start view fills the widget."""
        pw, ph = self.pixels()
        return max(self.START_SIZE[0] / max(1, pw), self.START_SIZE[1] / max(1, ph))

    def _span(self):
        if self.span <= 0.0:
            self.span = self.fit_span()
        return self.span

    def view(self):
        """``(x0, y0, x1, y1)``: the rectangle of the plane on screen."""
        pw, ph = self.pixels()
        s = self._span()
        return (self.cx - pw / 2.0 * s, self.cy - ph / 2.0 * s,
                self.cx + pw / 2.0 * s, self.cy + ph / 2.0 * s)

    def magnification(self):
        return self.fit_span() / self._span()

    def _keep(self):
        self.memory.update(cx=self.cx, cy=self.cy, span=self.span, depth=self.depth)
        self.invalidate()

    def pixel_at(self, ax, ay):
        """The pixel under screen cell ``(ax, ay)``, or None outside."""
        if self.x <= ax < self.x + self.w and self.y <= ay < self.y + self.h:
            return ax - self.x + 0.5, (ay - self.y) * 2 + 1.0
        return None

    def zoom(self, factor, at=None):
        """Make a pixel ``factor`` times its size (under 1 zooms in). The
        point under pixel ``at`` stays where it is (the centre when None)."""
        pw, ph = self.pixels()
        s = self._span()
        new = max(1e-14, min(self.fit_span() * 4.0, s * float(factor)))
        if at is not None:
            dx, dy = at[0] - pw / 2.0, at[1] - ph / 2.0
            self.cx += dx * (s - new)
            self.cy += dy * (s - new)
        self.span = new
        self._keep()

    def pan(self, dx, dy):
        """Move the picture by ``(dx, dy)`` pixels (the view the other way)."""
        s = self._span()
        self.cx -= dx * s
        self.cy -= dy * s
        self._keep()

    def deepen(self, d):
        """The next (1) or previous (-1) iteration limit."""
        ds = self.DEPTHS
        i = min(range(len(ds)), key=lambda k: abs(ds[k] - self.depth))
        self.depth = ds[max(0, min(len(ds) - 1, i + d))]
        self._keep()

    def home(self):
        self.cx, self.cy = self.START
        self.span = 0.0
        self.depth = 64
        self._span()
        self._keep()

    # ---- rendering ----------------------------------------------------------
    def key(self):
        pw, ph = self.pixels()
        return pw, ph, self.cx, self.cy, self._span(), self.depth

    def pending(self):
        return sum(1 for f in self.fresh if not f)

    def _stretch(self, old, rows, key):
        """The old picture as it looks in the new view: nearest pixel, -1
        where the old view had nothing."""
        opw, oph, ocx, ocy, os_, _depth = old
        pw, ph, cx, cy, s, _depth2 = key
        ox0, oy0 = ocx - opw / 2.0 * os_, ocy - oph / 2.0 * os_
        x0, y0 = cx - pw / 2.0 * s, cy - ph / 2.0 * s
        xs = [int(math.floor((x0 + (i + 0.5) * s - ox0) / os_)) for i in range(pw)]
        a = 0
        while a < pw and xs[a] < 0:
            a += 1
        b = a
        while b < pw and xs[b] < opw:
            b += 1
        inside = xs[a:b]
        left, right = [-1] * a, [-1] * (pw - b)
        blank = [-1] * pw
        limit = key[5] if key[5] < old[5] else None     # counts past the new depth
        out = []
        for j in range(ph):
            oy = int(math.floor((y0 + (j + 0.5) * s - oy0) / os_))
            src = rows[oy] if 0 <= oy < oph and oy < len(rows) else None
            if src is None or len(src) != opw:
                out.append(blank)
            elif limit is None:
                out.append(left + [src[i] for i in inside] + right)
            else:
                out.append(left + [min(src[i], limit) for i in inside] + right)
        return out

    def stop(self):
        """Cancel the render in progress. The thread ends at its next row;
        the rows it did not get to are computed when the picture is drawn
        again."""
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.cancel()
        return worker

    def ensure(self, app):
        """Have the rows of the current view, or be on the way to them: a
        static app computes them here, any other starts a worker."""
        key = self.key()
        if key[0] < 1 or key[1] < 1:
            return
        if key == self.shown and (self.worker is not None or not self.pending()):
            return
        old = self.shown
        self.stop()
        self.gen += 1
        pw, ph = key[0], key[1]
        if old == key and len(self.rows) == ph:
            pass                            # a render that was cancelled: go on from it
        elif old is not None and self.rows:
            self.rows = self._stretch(old, self.rows, key)
        else:
            self.rows = [None] * ph
        self.fresh = [False] * ph
        self.shown = key
        x0, y0 = key[2] - pw / 2.0 * key[4], key[3] - ph / 2.0 * key[4]
        job = (x0 + key[4] / 2.0, y0 + key[4] / 2.0, key[4], pw, key[5])
        if getattr(app, "static", False):
            for y in range(ph):
                self._take(self.gen, [(y, mandel_row(job[0], job[2], job[1] + y * job[2], pw,
                                                     job[4]))])
            return
        gen = self.gen
        self.worker = app.run_worker(
            self._render, job, row_order(ph),
            on_progress=lambda batch, a: self._take(gen, batch, a),
            on_done=lambda result, a: self._done(gen),
            on_error=lambda error, a: self._done(gen))

    def _render(self, worker, job, order):
        x0, y0, span, pw, depth = job
        batch = []
        for y in order:
            if worker.cancelled:
                return False
            batch.append((y, mandel_row(x0, span, y0 + y * span, pw, depth)))
            if len(batch) >= self.BATCH:
                worker.progress(batch)
                batch = []
        if batch:
            worker.progress(batch)
        return True

    def _take(self, gen, batch, app=None):
        """Rows from a render: ``[(row index, counts)]``. Rows of a render
        that is no longer the current one are dropped."""
        if gen != self.gen:
            return
        rows, fresh = self.rows, self.fresh
        for y, row in batch:
            if not 0 <= y < len(rows):
                continue
            was, rows[y] = rows[y], row
            fresh[y] = True
            # Until its own turn comes, a row with nothing of its own shows
            # the nearest computed row above it: nothing at all, or the copy
            # of a row further up that this one had too.
            for below in range(y + 1, min(len(rows), y + 8)):
                have = rows[below]
                if fresh[below] or not (have is None or have is was):
                    break
                rows[below] = row
        self.invalidate()
        if app is not None:
            app.invalidate()

    def _done(self, gen):
        if gen == self.gen:
            self.worker = None

    # ---- input --------------------------------------------------------------
    def on_key(self, key, app):
        pw, ph = self.pixels()
        if key in ("+", "="):
            self.zoom(0.8)
        elif key in ("-", "_"):
            self.zoom(1.25)
        elif key == "LEFT":
            self.pan(max(1, pw // 10), 0)
        elif key == "RIGHT":
            self.pan(-max(1, pw // 10), 0)
        elif key == "UP":
            self.pan(0, max(1, ph // 10))
        elif key == "DOWN":
            self.pan(0, -max(1, ph // 10))
        elif key == "]":
            self.deepen(1)
        elif key == "[":
            self.deepen(-1)
        elif key == "HOME":
            self.home()
        else:
            return False
        return True

    def on_click(self, app, lx, ly, btn=0):
        self._grip = (lx, ly)

    def on_drag(self, app, lx, ly):
        grip = self._grip
        if grip is None:
            return
        dx, dy = lx - grip[0], (ly - grip[1]) * 2
        if dx or dy:
            self._grip = (lx, ly)
            self.pan(dx, dy)
            app.invalidate()

    def on_release(self, app, lx, ly):
        self._grip = None

    def on_wheel(self, d, app):
        at = self.pixel_at(*self.pointer) if self.pointer is not None else None
        self.zoom(0.8 if d < 0 else 1.25, at)
        return True

    # ---- drawing ------------------------------------------------------------
    def table(self, palette):
        """Colour per escape count: ``depth + 2`` entries. The last one is
        for -1, a pixel nothing is known about."""
        stops = tuple(to_hex(palette, s) for s in self.STOPS)
        inside, unknown = to_hex(palette, "desktopBg"), to_hex(palette, "winBg")
        key = (stops, inside, unknown, self.depth)
        if self._table[0] != key:
            ramp = gradient(list(stops) + [stops[0]], 96)
            table = [ramp[int(math.sqrt(k) * 13.0) % 96] for k in range(self.depth)]
            self._table = (key, table + [inside, unknown])
        return self._table[1]

    def caption(self):
        """The line over the picture: where, how deep, how far along."""
        text = "re %+.6g  im %+.6g  ×%.4g  depth %d" % (
            self.cx, 0.0 - self.cy, self.magnification(), self.depth)
        todo = self.pending()
        if todo and self.fresh:
            text += "  %d %%" % (100 * (len(self.fresh) - todo) // len(self.fresh))
        return text

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        self.ensure(app)
        table = self.table(t)
        rows = self.rows
        blank = [-1] * w
        with scr.clip(x, y, w, h):
            put = scr.put
            cells = scr.cells
            get = table.__getitem__
            glyphs = ["▀"] * w
            for r in range(h):
                top = rows[r * 2] if r * 2 < len(rows) else None
                low = rows[r * 2 + 1] if r * 2 + 1 < len(rows) else None
                top, low = top or blank, low or top or blank
                n = min(w, len(top), len(low))
                if n == w:
                    cells(x, y + r, glyphs, list(map(get, top[:n])), list(map(get, low[:n])))
                elif n > 0:
                    cells(x, y + r, glyphs[:n], list(map(get, top[:n])), list(map(get, low[:n])))
            # the caption: its cells keep the picture, darkened
            text = self.caption()[:max(0, w - 2)]
            cols, under = scr.cols, scr.bg
            row = y + h - 1
            if 0 <= row < scr.rows:
                ink = to_hex(t, "title")
                label = " " + text + " "
                end = min(x + w, cols, x + len(label))
                if x >= 0 and all(display_width(c) == 1 for c in label[:max(0, end - x)]):
                    # one cell per character: the row in one go
                    a = row * cols
                    backs = [hex_of(mix(to_rgb(t, c), _BLACK, 0.6)) for c in under[a + x:a + end]]
                    if backs:
                        cells(x, row, list(label[:end - x]), ink, backs, 0)
                else:
                    for i, ch in enumerate(label):
                        xx = x + i
                        if xx >= x + w or not 0 <= xx < cols:
                            break
                        was = to_rgb(t, under[row * cols + xx])
                        put(xx, row, ch, ink, hex_of(mix(was, _BLACK, 0.6)), 0)


# --------------------------------------------------------------------------- #
class Deck(Widget):
    """One scene at a time, filling the widget.

    ``cards``      ``[(key, widget)]``; the widgets are not focus stops
    ``sel``        index of the scene shown
    ``on_change``  ``on_change(index, app)`` after another scene is shown

    The deck is the focus stop. A key goes to the scene first; what the
    scene leaves: ``1``..``9`` pick a scene, the left and right arrows the
    one before and after. The mouse goes to the scene."""

    kind = "deck"
    stretch = "both"

    def __init__(self, cards, sel=0, on_change=None):
        super().__init__(0, 0, 40, 12)
        self.cards = list(cards)
        self.sel = max(0, min(len(self.cards) - 1, int(sel)))
        self.on_change = on_change
        self.status_hint = ""
        self.layout()

    def card(self):
        return self.cards[self.sel][1] if self.cards else None

    def key(self):
        return self.cards[self.sel][0] if self.cards else None

    def children(self):
        card = self.card()
        return (card,) if card is not None else ()

    def layout(self):
        card = self.card()
        if card is not None:
            place(card, self.x, self.y, max(0, self.w), max(0, self.h))

    def placed(self, dx, dy):
        self.layout()

    def select(self, i, app=None):
        """Show scene ``i`` (wrapped). True when it changed."""
        if not self.cards:
            return False
        i = int(i) % len(self.cards)
        if i == self.sel:
            return False
        self.sel = i
        self.layout()
        self.invalidate()
        if self.on_change is not None:
            self.on_change(i, app)
        if app is not None:
            app.invalidate()
        return True

    def on_key(self, key, app):
        card = self.card()
        handler = getattr(card, "on_key", None)
        if handler is not None and handler(key, app):
            app.invalidate()
            return True
        if len(key) == 1 and key.isdigit() and 1 <= int(key) <= len(self.cards):
            self.select(int(key) - 1, app)
            return True
        if key in ("LEFT", "RIGHT"):
            self.select(self.sel + (1 if key == "RIGHT" else -1), app)
            return True
        return False

    def on_click(self, app, lx, ly, btn=0):
        card = self.card()
        if card is not None:
            card.on_click(app, lx, ly)

    def on_drag(self, app, lx, ly):
        card = self.card()
        if card is not None:
            card.on_drag(app, lx, ly)

    def on_release(self, app, lx, ly):
        card = self.card()
        if card is not None:
            card.on_release(app, lx, ly)

    def on_wheel(self, d, app):
        card = self.card()
        handler = getattr(card, "on_wheel", None)
        if handler is not None and handler(d, app):
            app.invalidate()
            return True
        return False

    def draw(self, scr, t, app, focused):
        if self.w < 1 or self.h < 1:
            return
        self.layout()
        card = self.card()
        if card is not None:
            with scr.clip(self.x, self.y, self.w, self.h):
                paint(card, scr, t, app, False)


class SceneRoot(Flex):
    """The page's column. The wheel reaches the top-level widget without a
    position; this one gives it to the deck unless the page saw the pointer
    somewhere else last."""

    deck = None
    page = None

    def on_wheel(self, d, app):
        deck, at = self.deck, getattr(self.page, "pointer", None)
        if deck is not None and (at is None or (deck.x <= at[0] < deck.x + deck.w
                                                and deck.y <= at[1] < deck.y + deck.h)):
            return deck.on_wheel(d, app)
        return super().on_wheel(d, app)


# --------------------------------------------------------------------------- #
class ScenePage(DemoPage):
    """Plasma, fire, stars, rain and a fractal to explore."""

    title = "@demo.scene.title"
    help = "@demo.scene.help"
    min_size = (60, 16)

    deck = switch = hint = mandel = root = None
    pointer = None          # screen cell of the last mouse event
    _mouse = None

    def scene(self):
        return max(0, min(len(SCENES) - 1, int(self.state.get("scene", 0))))

    def content(self, app):
        t = i18n.t
        st = self.state
        data = sim.for_app(app)
        self.mandel = Mandel(st.setdefault("view", {}))
        cards = [
            ("plasma", Shader(0, 0, 40, 12, Plasma(
                stops=("desktopBg", "accent", "info", "secondary", "warning"), speed=0.8))),
            ("fire", Shader(0, 0, 40, 12, Fire(rng=data.rng("scene", "fire")))),
            ("stars", Shader(0, 0, 40, 12, Starfield(rng=data.rng("scene", "stars")))),
            ("rain", Rain(clock=app.clock, rng=data.rng("scene", "rain"))),
            ("mandel", self.mandel)]
        self.deck = Deck(cards, sel=self.scene(), on_change=self._changed)
        self.switch = Segmented(0, 0, [t("demo.scene.name." + key) for key in SCENES],
                                sel=self.scene(), on_change=self._switched)
        self.hint = Line(role="textMuted", align="right")
        controls = Flex(orientation="h", gap=2, sizes=["auto", "1fr"],
                        children=[self.switch, self.hint])
        self.root = SceneRoot(orientation="v", fill=True, sizes=[1, "1fr", 1], children=[
            Line(t("demo.scene.lacks")), self.deck, controls])
        self.root.deck, self.root.page = self.deck, self
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._labels()
        return [Backdrop(), self.root]

    def _labels(self):
        key = SCENES[self.scene()]
        fractal = key == "mandel"
        self.hint.set_text(i18n.t("demo.scene.keys.mandel" if fractal else "demo.scene.keys"))
        self.deck.status_hint = i18n.t("demo.scene.status.mandel" if fractal
                                       else "demo.scene.status")

    def _changed(self, index, app):
        """The deck shows another scene."""
        self.state["scene"] = index
        if self.switch.sel != index:
            self.switch.sel = index
        if SCENES[index] != "mandel":
            self.mandel.stop()
        self._labels()

    def _switched(self, index, app):
        self.deck.select(index, app)

    def _see(self, app, ev):
        """``App.mouse_capture``: note where the pointer is, pass it on."""
        if isinstance(ev, tuple) and len(ev) >= 3:
            self.pointer = (ev[1], ev[2])
            if self.mandel is not None:
                self.mandel.pointer = self.pointer
        prev = self.state.get("prev_mouse")
        return prev(app, ev) if prev is not None else ev

    def enter(self, app):
        self.state["prev_mouse"] = app.mouse_capture
        self._mouse = self._see
        app.mouse_capture = self._mouse

    def leave(self, app):
        if self.mandel is not None:
            self.mandel.stop()
        prev = self.state.pop("prev_mouse", None)
        if app.mouse_capture is self._mouse:
            app.mouse_capture = prev
        self._mouse = None
        return True


PAGE = PageInfo("scene", order=50, title="@demo.scene.title", blurb="@demo.scene.blurb",
                factory=ScenePage,
                tags=("shader", "plasma", "fire", "starfield", "matrix", "rain", "mandelbrot",
                      "fractal", "worker", "zoom", "pixels"))
