"""
walk.py: a 3D gallery to walk through; the pictures are this demo's pages.

consoleUI draws cells. ``Gallery`` is an effect for ``demo.kit.shader``
(``frame(w, h, t)`` returning rows of hex strings) that casts one ray per
column of half-block pixels through a 12 x 12 map of four rooms, the old
first-person way: the ray steps from grid line to grid line until it meets
a wall, the distance gives the height of the wall slice, and where on the
wall it hit gives the column of the texture. Ceiling and floor are two
gradients of the theme's own colours; walls, the door and the pictures are
textures of hex strings, made ready at ``LEVELS`` = 6 distances (each a step
further into the fog), so the pixel loop only indexes lists.

The pictures
------------
Six walls hold pictures of pages of this demo: Scenes, Glass, Charts,
Monitor, Kanban and Home. Each is shot once by a hidden camera, as the
Inception page takes its wall: an ``AppView`` in thumbnail mode on a static
demo of 100 x 30 cells with that page open, drawn onto a scratch
``Screen`` of 50 x 15 cells and read back as 50 x 30 pixels. The shots are
taken again when the theme or the language changes. A live page takes one
shot per tick (the first frame does not wait for six demos to be built);
until then a picture shows a blank canvas. A static app takes them all on
its first frame.

Moving
------
The view is one focus stop (``Walker``, a ``Shader`` that takes keys): Up
and Down walk, Left and Right turn, ``A`` and ``D`` step sideways, the wheel
walks, Home goes back to the door, ``M`` shows a map. Enter in front of a
picture (at most ``REACH`` cells away and facing it) opens that page; Enter
anywhere else does nothing. A wall cannot be walked through: the camera
keeps ``RADIUS`` from every wall and slides along it.

Until the first key the camera walks a fixed loop of way-points
(``TOUR``): from the door to every picture and back. After ``IDLE``
seconds without a key it starts that loop again from the door. A static
app shows one frame from the door, which faces the picture of Home.

Measured on Python 3.14, Windows: a frame of 98 x 48 pixels takes about
0.5 ms along the loop (the first sight of a texture after a theme change
up to 25 ms, once); the six shots take about 90 ms from cold, 6 to 28 ms a
tick when they are taken one a tick, and about 50 ms again after a theme
change.
"""
import math

from console_ui import BOLD, i18n
from console_ui.screen import Screen
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit.appview import AppView
from ..kit.color import hex_of, luma, mix, to_rgb
from ..kit.page import DemoPage
from ..kit.shader import Effect, Shader
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["WalkPage", "Gallery", "Walker", "Tour", "MAP", "PICTURES", "DOOR", "START", "TOUR",
           "LEVELS", "REACH", "RADIUS", "IDLE", "SHOT", "free", "shot_pixels"]

#: The rooms: ``#`` wall, ``.`` floor. Four rooms with a doorway between
#: each two that share a wall.
MAP = (
    "############",
    "#....#.....#",
    "#....#.....#",
    "#..........#",
    "#....#.....#",
    "##.#####.###",
    "#....#.....#",
    "#..........#",
    "#....#.....#",
    "#....#.....#",
    "#....#.....#",
    "############",
)
#: The pictures: page id (``nav.HOME`` for Home), the two wall cells it
#: hangs on, left to right as seen from the room, and the side of those
#: cells that faces the room (``N`` ``S`` ``E`` ``W``).
PICTURES = (
    (nav.HOME, ((5, 8), (5, 9)), "W"),
    ("scene", ((3, 5), (4, 5)), "S"),
    ("glass", ((2, 0), (3, 0)), "S"),
    ("charts", ((7, 0), (8, 0)), "S"),
    ("monitor", ((11, 2), (11, 3)), "W"),
    ("kanban", ((11, 8), (11, 9)), "W"),
)
#: The door: its two wall cells and the side that faces the room.
DOOR = (((0, 9), (0, 8)), "E")
#: Where the camera stands at the door: x, y (cells) and the angle (radians,
#: 0 looks east, a quarter turn looks south). It faces the picture of Home.
START = (1.5, 9.0, 0.0)
#: The loop the camera walks until the first key: ``(x, y, degrees, hold
#: seconds)``. Straight lines between the points, all through open floor.
TOUR = (
    (1.5, 9.0, 0, 1.2),
    (3.6, 9.0, 0, 1.6),          # Home
    (4.0, 7.3, -90, 1.6),        # Scenes
    (2.5, 6.5, -90, 0),
    (2.5, 4.0, -90, 0),
    (3.0, 2.3, -90, 1.6),        # Glass
    (4.5, 3.5, 0, 0),
    (6.5, 3.5, 0, 0),
    (8.0, 2.3, -90, 1.6),        # Charts
    (9.7, 3.0, 0, 1.6),          # Monitor
    (8.5, 4.0, 90, 0),
    (8.5, 6.5, 90, 0),
    (9.7, 9.0, 0, 1.6),          # Kanban
    (8.0, 7.5, 180, 0),
    (4.5, 7.5, 180, 0),
)
#: Distance steps of the shading.
LEVELS = 6
#: Cells of one distance step.
LEVEL_STEP = 1.7
#: Texels of one wall cell, across and up.
TEX = 48
#: Field of view, radians.
FOV = math.radians(64)
#: Enter opens a picture this close (cells) ...
REACH = 1.5
#: ... when the view is at most this far off facing it (radians).
FACING = math.radians(50)
#: How close the camera comes to a wall, cells.
RADIUS = 0.25
#: A key walks this far (cells) or turns this much (radians).
STEP = 0.25
TURN = math.radians(12)
#: Seconds without a key before the camera walks its loop again.
IDLE = 20.0
#: Walking and turning speed of the loop: cells and radians a second.
SPEED = 1.7
TURN_SPEED = math.radians(140)
#: ``(cols, rows)`` of the demo the camera shoots; the picture is half of it
#: in cells, its full height in pixels.
SHOT = (100, 30)
#: Seconds between two ticks of the page.
TICK = 0.05

_BLACK = (0, 0, 0)
_WHITE = (255, 255, 255)
_NORMALS = {"N": (0.0, -1.0), "S": (0.0, 1.0), "E": (1.0, 0.0), "W": (-1.0, 0.0)}


def _t(key, **kw):
    return i18n.t("demo.walk." + key, **kw)


def _at_luma(color, target):
    """``color`` (``(r, g, b)``) moved toward white or black until its
    brightness (``kit.color.luma``) is ``target``, as far as it can go."""
    target = max(0, min(255, int(target)))
    end = _WHITE if luma(color) < target else _BLACK
    lo, hi = 0.0, 1.0
    for _ in range(12):
        k = (lo + hi) / 2.0
        got = luma(mix(color, end, k))
        if (got < target) == (end is _WHITE):
            lo = k
        else:
            hi = k
    return mix(color, end, (lo + hi) / 2.0)


def free(x, y):
    """Is the map cell under the point ``(x, y)`` open floor?"""
    cx, cy = int(math.floor(x)), int(math.floor(y))
    if not (0 <= cy < len(MAP) and 0 <= cx < len(MAP[0])):
        return False
    return MAP[cy][cx] == "."


def _faces():
    """``{(cx, cy, side): (what, index, run)}``: the picture or the door on
    a wall face, which of its cells this is and how many it spans."""
    out = {}
    for n, (_pid, cells, side) in enumerate(PICTURES):
        for k, (cx, cy) in enumerate(cells):
            out[(cx, cy, side)] = (n, k, len(cells))
    cells, side = DOOR
    for k, (cx, cy) in enumerate(cells):
        out[(cx, cy, side)] = ("door", k, len(cells))
    return out


FACES = _faces()


def shot_pixels(film):
    """The picture on ``film`` (a ``Screen`` a thumbnail ``AppView`` was
    drawn on) as rows of hex strings: two rows per cell row, the upper half
    of a ``▀`` cell from its foreground, everything else from the
    background."""
    cols = film.cols
    ch, fg, bg = film.ch, film.fg, film.bg
    out = []
    for y in range(film.rows):
        a = y * cols
        low = bg[a:a + cols]
        out.append([f if c == "▀" else b for c, f, b in zip(ch[a:a + cols], fg[a:a + cols], low)])
        out.append(list(low))
    return out


# --------------------------------------------------------------------------- #
# the loop of way-points
# --------------------------------------------------------------------------- #
def _turn_to(a, b):
    """The shortest signed turn from angle ``a`` to angle ``b``."""
    d = (b - a) % (2 * math.pi)
    return d - 2 * math.pi if d > math.pi else d


class Tour:
    """The camera's loop as a function of time: ``pose(t)`` is ``(x, y,
    angle)`` ``t`` seconds into it (the loop repeats). Between two points
    the camera turns to the way it goes, walks, then turns to the point's
    angle and holds."""

    def __init__(self, points=TOUR, speed=SPEED, turn=TURN_SPEED):
        self.parts = []                 # (start, end, kind, data)
        t = 0.0
        pts = [(x, y, math.radians(a), hold) for x, y, a, hold in points]
        x, y, ang, _ = pts[0]
        for nx, ny, na, hold in pts[1:] + pts[:1]:
            dist = math.hypot(nx - x, ny - y)
            if dist > 1e-6:
                way = math.atan2(ny - y, nx - x)
                d = _turn_to(ang, way)
                if abs(d) > 1e-6:
                    t = self._add(t, abs(d) / turn, "turn", (x, y, ang, d))
                    ang = way
                t = self._add(t, dist / speed, "walk", (x, y, nx, ny, ang))
                x, y = nx, ny
            d = _turn_to(ang, na)
            if abs(d) > 1e-6:
                t = self._add(t, abs(d) / turn, "turn", (x, y, ang, d))
                ang = na
            if hold:
                t = self._add(t, hold, "hold", (x, y, ang))
        self.length = t

    def _add(self, t, secs, kind, data):
        self.parts.append((t, t + secs, kind, data))
        return t + secs

    def pose(self, t):
        if self.length <= 0:
            return START
        t = t % self.length
        for t0, t1, kind, data in self.parts:
            if t <= t1:
                k = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
                k = k * k * (3 - 2 * k)                     # ease in and out
                if kind == "turn":
                    x, y, a, d = data
                    return x, y, a + d * k
                if kind == "walk":
                    x0, y0, x1, y1, a = data
                    return x0 + (x1 - x0) * k, y0 + (y1 - y0) * k, a
                return data
        return self.parts[-1][3][:2] + (self.parts[-1][3][-1],)


# --------------------------------------------------------------------------- #
# the picture
# --------------------------------------------------------------------------- #
class Gallery(Effect):
    """The rooms seen from ``pose`` = ``(x, y, angle)``; see the module text.

    ``set_pose(x, y, a)`` moves the camera, ``set_shot(index, pixels)``
    hangs a picture (rows of hex strings; None takes it down). ``version``
    moves whenever the picture would change."""

    def __init__(self):
        self.pose = START
        self.version = 0
        self.shots = [None] * len(PICTURES)
        self._key = None                # the palette's colours the tables were made for
        self._tones = None
        self._walls = None              # [level][u] -> column of hex strings
        self._door = None
        self._pics = [None] * len(PICTURES)
        self._sky = (None, None, None)  # (h, ceiling rows, floor rows)
        self._fogmemo = {}

    # ---- the camera -----------------------------------------------------------
    def set_pose(self, x, y, a):
        a = a % (2 * math.pi)
        if (x, y, a) != self.pose:
            self.pose = (x, y, a)
            self.version += 1

    def set_shot(self, index, pixels):
        """Hang ``pixels`` as picture ``index``; its wall is made ready now
        (in the tick that took the shot), not in the next frame."""
        self.shots[index] = pixels
        self._pics[index] = None
        if self._tones is not None:
            self.picture(index)
        self.version += 1

    # ---- the colours ----------------------------------------------------------
    def prepare(self, palette):
        roles = ("winBg", "winBg2", "text", "desktopBg", "accent", "warning", "border")
        key = tuple(to_rgb(palette, r) for r in roles)
        if key == self._key:
            return
        self._key = key
        self._tones = self.tones(palette)
        self._walls = self._door = None
        self._pics = [None] * len(PICTURES)
        self._sky = (None, None, None)
        self._fogmemo = {}
        self.version += 1

    @staticmethod
    def tones(palette):
        """The room's colours as ``(r, g, b)``, from the theme: ``ceiling``
        (by the wall and far away), ``floor`` (far and near), ``wall``,
        ``base`` (the skirting), ``seam``, ``fog``, ``frame``, ``canvas``,
        ``door``. Light or dark, the ceiling is the lightest, the floor the
        darkest of the three."""
        bg, ink = to_rgb(palette, "winBg"), to_rgb(palette, "text")
        desk, accent = to_rgb(palette, "desktopBg"), to_rgb(palette, "accent")
        gold = to_rgb(palette, "warning")
        light = luma(bg) >= 128
        up, down = _WHITE, _BLACK
        tint = mix(bg, accent, 0.6)
        if light:
            # a bright room: white ceiling, pale walls, a dark tinted floor
            ceiling = mix(bg, up, 0.7)
            wall = mix(bg, ink, 0.20)
            floor_near = _at_luma(tint, luma(wall) - 70)
            fog = mix(bg, desk, 0.35)
        else:
            # a dim room: a dark ceiling, lit walls, a tinted floor between
            ceiling = mix(bg, down, 0.25)
            wall = _at_luma(mix(bg, ink, 0.42), max(luma(mix(bg, ink, 0.42)), luma(ceiling) + 60))
            floor_near = _at_luma(tint, (luma(ceiling) + luma(wall)) // 2)
            fog = mix(mix(bg, desk, 0.5), down, 0.35)
        return {
            "ceiling": ceiling,
            "ceiling_far": mix(ceiling, fog, 0.55),
            "floor": floor_near,
            "floor_far": mix(floor_near, fog, 0.55),
            "wall": wall,
            "base": mix(wall, down, 0.35),
            "seam": mix(wall, down, 0.18),
            "fog": fog,
            "frame": mix(gold, down, 0.30) if light else _at_luma(gold, luma(wall) + 55),
            "canvas": mix(bg, ink, 0.05),
            "door": mix(mix(gold, down, 0.55), accent, 0.15),
            "knob": mix(gold, up, 0.25),
        }

    def _fog(self, color, level):
        """``color`` (hex) ``level`` steps into the fog, as hex."""
        memo = self._fogmemo
        key = (color, level)
        got = memo.get(key)
        if got is None:
            if len(memo) > 200000:
                memo.clear()
            got = memo[key] = hex_of(mix(color, self._tones["fog"], level / float(LEVELS + 1)))
        return got

    def _levels(self, texture):
        """``texture`` (rows of hex strings) as ``[level][u] -> column``."""
        cols = [col + col[-1:] for col in zip(*texture)]     # one spare at the foot
        colours = {c for row in texture for c in row}
        fog = self._fog
        out = []
        for level in range(LEVELS):
            get = {c: fog(c, level) for c in colours}.__getitem__
            out.append([list(map(get, col)) for col in cols])
        return out

    def _plain(self, width):
        """A stretch of wall ``width`` cells wide, as rows of hex strings."""
        tn = self._tones
        wall, base, seam = hex_of(tn["wall"]), hex_of(tn["base"]), hex_of(tn["seam"])
        lit = hex_of(mix(tn["wall"], _WHITE, 0.10))
        w = TEX * width
        rows = []
        for v in range(TEX):
            if v >= TEX - 5:
                rows.append([base] * w)
            elif v < 2:
                rows.append([lit] * w)
            else:
                rows.append([seam if u % TEX in (0, TEX - 1) else wall for u in range(w)])
        return rows

    def walls(self):
        if self._walls is None:
            self._walls = self._levels(self._plain(1))
        return self._walls

    def door(self):
        if self._door is None:
            tn = self._tones
            rows = self._plain(2)
            wood, dark, knob = hex_of(tn["door"]), hex_of(mix(tn["door"], _BLACK, 0.4)), \
                hex_of(tn["knob"])
            u0, u1, v0 = TEX - 22, TEX + 22, 6
            for v in range(v0, TEX - 5):
                row = rows[v]
                for u in range(u0, u1):
                    edge = u in (u0, u1 - 1, TEX - 1, TEX) or v == v0
                    row[u] = dark if edge else wood
            for v in (26, 27):
                for u in (TEX - 5, TEX - 4, TEX + 3, TEX + 4):
                    rows[v][u] = knob
            self._door = self._levels(rows)
        return self._door

    def picture(self, n):
        """The wall with picture ``n``: its frame and the shot (or a blank
        canvas until there is one), ready at every distance."""
        got = self._pics[n]
        if got is None:
            tn = self._tones
            cells = len(PICTURES[n][1])
            rows = self._plain(cells)
            w = TEX * cells
            pw, ph = 62, 37                            # 5:3, the shot's shape
            u0, v0 = (w - pw) // 2, 4
            frame, canvas = hex_of(tn["frame"]), hex_of(tn["canvas"])
            shade = hex_of(mix(tn["frame"], _BLACK, 0.4))
            shot = self.shots[n]
            for v in range(v0 - 2, v0 + ph + 2):
                row = rows[v]
                for u in range(u0 - 2, u0 + pw + 2):
                    row[u] = frame
            for u in range(u0 - 1, u0 + pw + 3):       # its shadow on the wall
                if u < w:
                    rows[v0 + ph + 2][u] = shade
            if shot and shot[0]:
                sh, sw = len(shot), len(shot[0])
                for v in range(ph):
                    src = shot[v * sh // ph]
                    row = rows[v0 + v]
                    row[u0:u0 + pw] = [src[u * sw // pw] for u in range(pw)]
            else:
                for v in range(ph):
                    rows[v0 + v][u0:u0 + pw] = [canvas] * pw
            got = self._pics[n] = self._levels(rows)
        return got

    def sky(self, h):
        """Ceiling and floor rows (``h`` pixel rows): one hex string a row."""
        if self._sky[0] != h:
            tn = self._tones
            half = h // 2
            ceil = [hex_of(mix(tn["ceiling"], tn["ceiling_far"], (y / float(max(1, half))) ** 0.7))
                    for y in range(half)]
            low = h - half
            floor = [hex_of(mix(tn["floor_far"], tn["floor"], (y / float(max(1, low))) ** 0.8))
                     for y in range(low)]
            self._sky = (h, ceil + [""] * low, [""] * half + floor)
        return self._sky[1], self._sky[2]

    # ---- casting --------------------------------------------------------------
    def cast(self, x, y, rx, ry):
        """One ray from ``(x, y)`` along ``(rx, ry)``: ``(distance along the
        view, cell x, cell y, side, where on the face 0..1)``."""
        mx, my = int(math.floor(x)), int(math.floor(y))
        ddx = abs(1.0 / rx) if rx else 1e30
        ddy = abs(1.0 / ry) if ry else 1e30
        if rx < 0:
            sx, side_x = -1, (x - mx) * ddx
        else:
            sx, side_x = 1, (mx + 1.0 - x) * ddx
        if ry < 0:
            sy, side_y = -1, (y - my) * ddy
        else:
            sy, side_y = 1, (my + 1.0 - y) * ddy
        rows, cols = len(MAP), len(MAP[0])
        side = 0
        for _ in range(64):
            if side_x < side_y:
                side_x += ddx
                mx += sx
                side = 0
            else:
                side_y += ddy
                my += sy
                side = 1
            if not (0 <= mx < cols and 0 <= my < rows) or MAP[my][mx] != ".":
                break
        if side == 0:
            dist = side_x - ddx
            hit = y + dist * ry
            face = "W" if sx > 0 else "E"
            u = hit - math.floor(hit)
            if face == "E":
                u = 1.0 - u
        else:
            dist = side_y - ddy
            hit = x + dist * rx
            face = "N" if sy > 0 else "S"
            u = hit - math.floor(hit)
            if face == "N":
                u = 1.0 - u
        return max(1e-4, dist), mx, my, face, u

    def facing(self):
        """``(picture index, distance)`` of the picture straight ahead, or
        None (a wall, the door, or a picture seen too much from the side)."""
        x, y, a = self.pose
        dx, dy = math.cos(a), math.sin(a)
        dist, mx, my, face, _u = self.cast(x, y, dx, dy)
        got = FACES.get((mx, my, face))
        if got is None or got[0] == "door":
            return None
        nx, ny = _NORMALS[face]
        if -(dx * nx + dy * ny) < math.cos(FACING):
            return None
        return got[0], dist

    def frame(self, w, h, t):
        if self._tones is None:
            self.prepare({})
        if w < 1 or h < 1:
            return [[] for _ in range(max(0, h))]
        x, y, a = self.pose
        dx, dy = math.cos(a), math.sin(a)
        k = math.tan(FOV / 2.0)
        px, py = -dy * k, dx * k
        proj = (w / 2.0) / k
        mid = h / 2.0
        ceil, floor = self.sky(h)
        walls = self.walls()
        faces = FACES
        cast = self.cast
        cols = []
        for c in range(w):
            cam = 2.0 * (c + 0.5) / w - 1.0
            rx, ry = dx + px * cam, dy + py * cam
            dist, mx, my, face, u = cast(x, y, rx, ry)
            got = faces.get((mx, my, face))
            if got is None:
                tex = walls
                uu = int(u * TEX)
            else:
                what, idx, run = got
                tex = self.door() if what == "door" else self.picture(what)
                uu = int((idx + u) * TEX)
            level = int(dist / LEVEL_STEP) + (1 if face in ("N", "S") else 0)
            col = tex[level if level < LEVELS else LEVELS - 1][min(uu, len(tex[0]) - 1)]
            line = proj / dist
            y0 = mid - line / 2.0
            top = int(y0 + 0.5)
            bot = int(y0 + line + 0.5)
            a0, b0 = (top if top > 0 else 0), (bot if bot < h else h)
            scale = TEX / line
            if a0 < b0:
                slab = [col[int((yy + 0.5 - y0) * scale)] for yy in range(a0, b0)]
            else:
                slab = []
            cols.append(ceil[:a0] + slab + floor[b0:])
        return [list(r) for r in zip(*cols)]


# --------------------------------------------------------------------------- #
# the view that takes keys
# --------------------------------------------------------------------------- #
class Walker(Shader):
    """The gallery as one focus stop; see the module text.

    ``on_move(app)`` is called after a key moved the camera, ``on_open(index,
    app)`` for Enter in front of a picture. ``show_map`` draws the map in the
    top right corner."""

    kind = "gallery"
    cache_draw = False

    def __init__(self, gallery):
        super().__init__(0, 0, 40, 12, gallery)
        self.focusable = True
        self.paused = True              # frames come from the page's tick, not the clock
        self.gallery = gallery
        self.show_map = False
        self.on_move = None
        self.on_open = None
        self.on_draw = None
        self.status_hint = ""

    @property
    def animating(self):
        return False

    # ---- moving ---------------------------------------------------------------
    def move(self, fwd, side):
        """Walk ``fwd`` cells ahead and ``side`` to the right, sliding along
        the walls. True when the camera moved."""
        x, y, a = self.gallery.pose
        dx, dy = math.cos(a), math.sin(a)
        mx = dx * fwd - dy * side
        my = dy * fwd + dx * side
        nx, ny = x, y
        if mx and self._clear(x + mx, y):
            nx = x + mx
        if my and self._clear(nx, y + my):
            ny = y + my
        if (nx, ny) == (x, y):
            return False
        self.gallery.set_pose(nx, ny, a)
        return True

    @staticmethod
    def _clear(x, y):
        r = RADIUS
        return all(free(x + ox, y + oy) for ox in (-r, r) for oy in (-r, r))

    def turn(self, d):
        x, y, a = self.gallery.pose
        self.gallery.set_pose(x, y, a + d)
        return True

    def home(self):
        self.gallery.set_pose(*START)
        return True

    _KEYS = {"UP": ("move", (STEP, 0.0)), "DOWN": ("move", (-STEP, 0.0)),
             "LEFT": ("turn", (-TURN,)), "RIGHT": ("turn", (TURN,)),
             "a": ("move", (0.0, -STEP)), "A": ("move", (0.0, -STEP)),
             "d": ("move", (0.0, STEP)), "D": ("move", (0.0, STEP)),
             "HOME": ("home", ())}

    def on_key(self, key, app):
        if key in ("m", "M"):
            self.show_map = not self.show_map
            self._moved(app)
            return True
        if key == "ENTER":
            got = self.gallery.facing()
            if got is not None and got[1] <= REACH and self.on_open is not None:
                self.on_open(got[0], app)
            return True
        act = self._KEYS.get(key)
        if act is None:
            return False
        getattr(self, act[0])(*act[1])
        self._moved(app)
        return True

    def on_wheel(self, d, app):
        self.move(-STEP * d, 0.0)
        self._moved(app)
        return True

    def _moved(self, app):
        if self.on_move is not None:
            self.on_move(app)
        self.invalidate(app)

    # ---- drawing --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        if self.on_draw is not None:
            self.on_draw(app)
        super().draw(scr, t, app, focused)
        if self.show_map:
            self.draw_map(scr)

    def draw_map(self, scr):
        """The rooms from above, two columns a cell, in the top right."""
        rows, cols = len(MAP), len(MAP[0])
        w, h = cols * 2 + 2, rows + 2
        if self.w < w + 2 or self.h < h:
            return
        x0, y0 = self.x + self.w - w - 1, self.y
        x, y, a = self.gallery.pose
        pics = {}
        for n, (_pid, cells, _side) in enumerate(PICTURES):
            for c in cells:
                pics[c] = n
        door = set(DOOR[0])
        arrows = "→↘↓↙←↖↑↗"
        me = arrows[int(round((a % (2 * math.pi)) / (math.pi / 4))) % 8]
        with scr.clip(x0, y0, w, h):
            scr.box(x0, y0, w, h, "border", "winBg")
            for cy in range(rows):
                for cx in range(cols):
                    if (cx, cy) in pics:
                        glyph, fg = "▓▓", "accent"
                    elif (cx, cy) in door:
                        glyph, fg = "▒▒", "warning"
                    elif MAP[cy][cx] != ".":
                        glyph, fg = "██", "border"
                    else:
                        glyph, fg = "  ", "text"
                    scr.text(x0 + 1 + cx * 2, y0 + 1 + cy, glyph, fg, "winBg", 0)
            scr.put(x0 + 1 + int(x * 2), y0 + 1 + int(y), me, "title", "winBg", BOLD)


# --------------------------------------------------------------------------- #
class WalkPage(DemoPage):
    """A first-person gallery whose pictures are pages of this demo."""

    title = "@demo.walk.title"
    help = "@demo.walk.help"
    min_size = (48, 14)
    tick_interval = TICK

    walker = hint = root = None
    gallery = None

    # ---- the page -------------------------------------------------------------
    def content(self, app):
        st = self.state
        gallery = st.get("gallery")
        if gallery is None:
            gallery = st["gallery"] = Gallery()
        self.gallery = gallery
        self.walker = Walker(gallery)
        self.walker.on_move = self._moved
        self.walker.on_open = self.open_picture
        self.walker.on_draw = self._before_draw
        self.walker.status_hint = _t("status")
        self.hint = Line("", role="textMuted")
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1],
                         children=[Line(_t("lacks")), self.walker, self.hint])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._say(app)
        return [Backdrop(), self.root]

    # ---- the pictures ---------------------------------------------------------
    @staticmethod
    def maker(app, page_id):
        def make(cols, rows):
            from .. import build
            page = None if page_id == nav.HOME else page_id
            return build(cols, rows, static=True, page=page, registry=app.registry,
                         recording=app.recording)
        return make

    def due(self, app):
        """The pictures without a shot for the theme and language in force."""
        key = (app.theme_key, i18n.ensure_loaded())
        taken = self.state.setdefault("taken", {})
        out = []
        for n, (pid, _cells, _side) in enumerate(PICTURES):
            if taken.get(n) != key and (pid == nav.HOME or app.registry.find(pid) is not None):
                out.append(n)
        return out

    def shoot(self, app, n):
        """Take picture ``n`` now (with the camera kept for it)."""
        st = self.state
        cams = st.setdefault("cameras", {})
        pid = PICTURES[n][0]
        cam = cams.get(n)
        if cam is None:
            cam = cams[n] = AppView(0, 0, SHOT[0] // 2, SHOT[1] // 2, make=self.maker(app, pid),
                                    mode="thumb", size=SHOT, live=False, theme=app.theme_key)
        elif cam.theme != app.theme_key:
            cam.set_theme(app.theme_key)
        key = (app.theme_key, i18n.ensure_loaded())
        if st.setdefault("taken", {}).get(n, key)[1:] != key[1:]:
            cam.reset()                         # another language: build it again
        film = Screen(SHOT[0] // 2, SHOT[1] // 2)
        cam.draw(film, app.palette, app, False)
        st["taken"][n] = key
        if cam.inner is None:
            return False
        self.gallery.set_shot(n, shot_pixels(film))
        return True

    def take_shots(self, app, count=None):
        """Take ``count`` of the pictures that are due (all with None).
        The number taken."""
        todo = self.due(app)
        if count is not None:
            todo = todo[:count]
        for n in todo:
            self.shoot(app, n)
        return len(todo)

    def _before_draw(self, app):
        if app.static:
            self.take_shots(app)
        self._say(app)

    # ---- moving ---------------------------------------------------------------
    def autopilot(self):
        return bool(self.state.get("auto", True))

    def _moved(self, app):
        """A key moved the camera: the loop stops until ``IDLE`` seconds
        without a key."""
        st = self.state
        st["auto"] = False
        st["last_key"] = app.clock()
        self._say(app)

    def open_picture(self, n, app):
        nav.go(app, PICTURES[n][0])

    def _say(self, app):
        """The line under the view: the picture in reach, else the keys."""
        if self.hint is None or self.gallery is None:
            return
        got = self.gallery.facing()
        if got is not None and got[1] <= REACH:
            pid = PICTURES[got[0]][0]
            self.hint.set_text(_t("open", page=self.page_name(app, pid)))
        elif self.autopilot():
            self.hint.set_text(_t("auto"))
        else:
            self.hint.set_text(_t("keys"))

    @staticmethod
    def page_name(app, pid):
        """The title of page ``pid`` as the menus show it."""
        if pid == nav.HOME:
            return _t("home")
        info = app.registry.find(pid)
        return nav.page_title(info) if info is not None else pid

    # ---- life cycle -----------------------------------------------------------
    def enter(self, app):
        st = self.state
        if app.static:
            self.gallery.set_pose(*START)
            st["auto"] = False
        elif "auto" not in st:
            st["auto"] = True
        st["t0"] = None
        self._say(app)

    def tick(self, app, now):
        st = self.state
        moved = self.take_shots(app, None if app.static else 1) > 0
        if app.static:
            return moved
        if not self.autopilot():
            last = st.get("last_key")
            if last is not None and now - last < IDLE:
                return moved
            st["auto"] = True
            st["t0"] = None
            self.gallery.set_pose(*START)
        if st.get("t0") is None:
            st["t0"] = now
        x, y, a = st.setdefault("tour", Tour()).pose(now - st["t0"])
        before = self.gallery.version
        self.gallery.set_pose(x, y, a)
        if self.gallery.version != before:
            self._say(app)
            moved = True
        return moved


PAGE = PageInfo("walk", order=130, title="@demo.walk.title", blurb="@demo.walk.blurb",
                factory=WalkPage,
                tags=("3d", "raycaster", "gallery", "walk", "first person", "pixels", "maze",
                      "pictures"))
