"""
gravity.py: a working form whose controls fall, bounce and can be thrown,
and still take input.

consoleUI places a widget at a cell and leaves it there; nothing in the
library moves a control by itself. ``Yard`` is one container widget that
owns the positions of its children (as ``Desk`` on the Floating windows
page does) and moves them with a small physics world, ``World``. The
children are the real controls of a sign-up form: two labelled text
fields, a check box, a switch, a slider, a progress bar that follows the
slider and three buttons. They are focus stops of the app (the yard is a
container that is not a stop itself, ``focus_self = False``), so Tab, typing
and Enter reach them wherever they are, in flight included.

The world
---------
Every control is a box one row high with a float position and speed in
cells. ``World.advance(now)`` runs fixed steps of ``STEP`` (1/30 s), at most
``MAX_STEPS`` a tick: gravity (``G`` rows/s², down or, after "Upside down",
up), the walls, the floor and the ceiling, restitution ``E`` = 0.35 (a
bump slower than ``BOUNCE_MIN`` does not bounce), friction while a box
rests on something, and box against box in ``PASSES`` = 3 relaxation
passes. Under gravity the boxes are solved from the floor up: a box that
lies lower holds still and the one above it moves, which lets them stack
without jitter. In "Float" there is no gravity, a little drag, and two
boxes that meet share the push.

A box can rest on its *ledge*: its place in the form. A box on its ledge
does not fall through that row (the form lands on it on entry and after
"Tidy"), and two boxes on their ledges never collide (the form has no
overlaps of its own). "Drop", "Shake", "Upside down", "Float", a kick or a
drag take a box off its ledge.

When every speed has stayed under ``QUIET`` for ``SLEEP_AFTER`` seconds the
world sleeps: every box is put on a whole cell, any overlap left is pushed
out, and ``tick`` returns False until something wakes it. A still page
writes nothing.

The mouse
---------
A press on a control focuses it. A press that moves at least one cell
drags the control (the others are pushed out of its way) and the release
throws it with the pointer's speed over the last ``THROW_WINDOW`` seconds.
A press and a release in place is the control's own click, delivered on
the release: the check box ticks, a button is pressed, the slider jumps,
a text field puts its caret there.

Keys
----
Tab and Shift+Tab as everywhere; Ctrl+arrows kick the focused control
(a page key capture: in a text field they no longer jump by words).

On the first entry of a live or recorded run the form lands: every control
from three rows above its place, the lowest row first, at rest within about
1.4 s. A static app shows the form standing in its place.

Kept across a remount (``self.state``): the world (positions and speeds)
and what was typed, ticked and slid.
"""
import math
import random

from console_ui import BOLD, i18n
from console_ui.screen import display_width
from console_ui.widgets import (Button, Checkbox, Label, ProgressBar, Slider, TextInput, Toggle,
                                Widget, paint, place)
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["GravityPage", "Yard", "World", "Body", "Meter", "Switch", "form_places",
           "STEP", "MAX_STEPS", "G", "E", "QUIET", "SLEEP_AFTER", "SEED", "FORM_W"]

#: Seconds of one physics step.
STEP = 1.0 / 30.0
#: Most steps one tick runs; time beyond that is dropped.
MAX_STEPS = 4
#: Gravity, rows per second squared.
G = 90.0
#: Restitution: the share of the speed a bounce keeps.
E = 0.35
#: A bump slower than this (cells a second) does not bounce.
BOUNCE_MIN = 4.0
#: Friction while a box rests on something: speed lost per second, as a
#: share of ``G``.
FRICTION = 0.8
#: Drag in "Float": the share of the speed lost per second.
FLOAT_DRAG = 0.5
#: Relaxation passes of box against box per step.
PASSES = 3
#: Every speed under this (cells a second) ...
QUIET = 0.3
#: ... for this long (seconds), and the world sleeps.
SLEEP_AFTER = 0.5
#: The fastest a box may move, cells a second.
MAX_SPEED = 90.0
#: Spring of "Tidy" (per second squared) and its damping (critical).
SPRING = 120.0
DAMPING = 2.0 * math.sqrt(SPRING)
#: Rows above its place a control starts from on entry, and the delay
#: between two rows of the form.
LIFT = 3
STAGGER = 0.05
#: Seconds of pointer motion a throw takes its speed from.
THROW_WINDOW = 0.12
#: Seed of the world's random numbers.
SEED = 120
#: Width of the form in cells.
FORM_W = 36
#: Tolerance of a contact, in cells.
EPS = 1e-6


def _t(key, **kw):
    return i18n.t("demo.gravity." + key, **kw)


def _cell(v):
    """``v`` on a whole cell: rounding that keeps ``a + n`` (n whole) in step
    with ``a``, unlike ``round`` (which rounds halves to even)."""
    return int(math.floor(v + 0.5))


# --------------------------------------------------------------------------- #
# the controls
# --------------------------------------------------------------------------- #
class Meter(ProgressBar):
    """A progress bar that shows the value of ``source`` (a ``Slider``)."""

    def __init__(self, source, w=FORM_W):
        super().__init__(0, 0, source.value, w=w)
        self.source = source

    def draw(self, scr, t, app, focused):
        src = self.source
        span = src.hi - src.lo
        value = 0 if span <= 0 else int(round(100.0 * (src.value - src.lo) / span))
        if self.value != value:
            self.value = value
        super().draw(scr, t, app, focused)


class Switch(Toggle):
    """A ``Toggle`` with a caption after it; a click anywhere on it flips it."""

    def __init__(self, label, on=False):
        super().__init__(0, 0, on)
        self.text_ = label
        self.w = 7 + display_width(label)

    def cache_rect(self):
        return self.x, self.y, self.x + self.w, self.y + 1

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        scr.text(self.x + 7, self.y, self.text_, "accent" if focused else "text", "winBg",
                 BOLD if focused else 0)


# --------------------------------------------------------------------------- #
# the world
# --------------------------------------------------------------------------- #
class Body:
    """One control in the world: a box ``w`` x ``h`` at ``(x, y)`` (cells,
    from the yard's top left, floats) with the speed ``(vx, vy)``.

    ``hx, hy``  its place in the form
    ``ledge``   True while it rests on its place (it does not fall through
                that row, and does not collide with another box on its ledge)
    ``delay``   seconds before it starts to fall (the landing on entry)
    ``held``    True while the pointer drags it
    ``tidy``    True while it springs back to its place"""

    def __init__(self, key, widget):
        self.key, self.widget = key, widget
        self.w, self.h = max(1, widget.w), max(1, widget.h)
        self.x = self.y = 0.0
        self.vx = self.vy = 0.0
        self.hx = self.hy = 0
        self.ledge = True
        self.delay = 0.0
        self.held = False
        self.tidy = False

    def __repr__(self):
        return "<Body %s %.2f,%.2f>" % (self.key, self.x, self.y)

    def cell(self):
        """``(x, y)`` of the cell the box is drawn at."""
        return _cell(self.x), _cell(self.y)

    def home(self):
        """Is the box standing in its place, still?"""
        return (self.ledge and not self.tidy and self.delay <= 0
                and abs(self.x - self.hx) < 0.5 and abs(self.y - self.hy) < 0.5
                and abs(self.vx) < QUIET and abs(self.vy) < QUIET)


def _overlap(a, b):
    """``(ox, oy)``: how far two boxes overlap along each axis (<= 0: apart)."""
    return (min(a.x + a.w, b.x + b.w) - max(a.x, b.x),
            min(a.y + a.h, b.y + b.h) - max(a.y, b.y))


def _bounce(v, e=E):
    """The speed after a bump at speed ``v`` against something still."""
    return -v * e if abs(v) > BOUNCE_MIN else 0.0


class World:
    """The physics of the yard; see the module text.

    ``bodies``  the boxes, in the form's order
    ``W, H``    the room: ``0 <= x``, ``x + w <= W``, ``0 <= y``, ``y + h <= H``
    ``down``    1 when gravity pulls down, -1 after "Upside down"
    ``mode``    ``"fall"`` (gravity) or ``"float"`` (none, a little drag)
    ``awake``   False while it sleeps
    """

    def __init__(self, bodies=(), W=1, H=1, seed=SEED):
        self.bodies = list(bodies)
        self.W, self.H = max(1, int(W)), max(1, int(H))
        self.down = 1
        self.mode = "fall"
        self.awake = False
        self.quiet = 0.0
        self.acc = 0.0
        self.last = None
        self.steps = 0
        self.rng = random.Random(seed)

    # ---- the room -------------------------------------------------------------
    def find(self, key):
        for b in self.bodies:
            if b.key == key:
                return b
        return None

    def resize(self, W, H, places):
        """A new room and new places (``{key: (x, y)}``). A box standing in
        its place moves with it; any other box is kept inside and the world
        wakes, so what floats settles."""
        W, H = int(W), int(H)
        if W < 2 or H < 2:
            return                  # a layout's first pass (or no room): keep the boxes
        changed = (W, H) != (self.W, self.H)
        self.W, self.H = W, H
        for b in self.bodies:
            spot = places.get(b.key)
            if spot is None:
                continue
            was_home = b.home()
            if (b.hx, b.hy) != spot:
                changed = True
            b.hx, b.hy = spot
            if was_home:
                b.x, b.y = float(b.hx), float(b.hy)
            self._inside(b)
        if changed and not all(b.home() for b in self.bodies):
            self.wake()

    def _inside(self, b):
        b.x = max(0.0, min(b.x, float(self.W - b.w))) if b.w <= self.W else 0.0
        b.y = max(0.0, min(b.y, float(self.H - b.h))) if b.h <= self.H else 0.0

    # ---- what wakes it --------------------------------------------------------
    def wake(self):
        if not self.awake:
            self.awake = True
            self.last = None
            self.acc = 0.0
        self.quiet = 0.0

    def place_all(self):
        """Every box in its place, still, on its ledge; the world sleeps."""
        for b in self.bodies:
            b.x, b.y = float(b.hx), float(b.hy)
            b.vx = b.vy = 0.0
            b.ledge, b.delay, b.held, b.tidy = True, 0.0, False, False
        self.down, self.mode = 1, "fall"
        self.awake = False
        self.quiet = 0.0

    def land(self):
        """The entry: every box ``LIFT`` rows above its place, falling onto
        it, the lowest row first."""
        rows = sorted({b.hy for b in self.bodies}, reverse=True)
        order = {row: n for n, row in enumerate(rows)}
        for b in self.bodies:
            b.x = float(b.hx)
            b.y = float(max(0, b.hy - LIFT))
            b.vx = b.vy = 0.0
            b.ledge, b.held, b.tidy = True, False, False
            b.delay = order[b.hy] * STAGGER
        self.down, self.mode = 1, "fall"
        self.wake()

    def drop(self):
        """Gravity down; every box leaves its place with a small hop."""
        rng = self.rng
        self.down, self.mode = 1, "fall"
        for b in self.bodies:
            if b.held:
                continue
            b.ledge = b.tidy = False
            b.delay = 0.0
            b.vx += rng.uniform(-7.0, 7.0)
            b.vy -= rng.uniform(5.0, 11.0)
        self.wake()

    def shake(self):
        """A hard kick to every box against gravity, and sideways."""
        rng = self.rng
        if self.mode == "float":
            self.mode = "fall"
        for b in self.bodies:
            if b.held:
                continue
            b.ledge = b.tidy = False
            b.delay = 0.0
            b.vx += rng.uniform(-24.0, 24.0)
            b.vy -= self.down * rng.uniform(14.0, 30.0)
        self.wake()

    def flip(self):
        """Gravity the other way."""
        rng = self.rng
        self.down = -self.down
        self.mode = "fall"
        for b in self.bodies:
            if b.held:
                continue
            b.ledge = b.tidy = False
            b.delay = 0.0
            b.vx += rng.uniform(-4.0, 4.0)
        self.wake()

    def drift(self):
        """No gravity; every box drifts off at its own speed."""
        rng = self.rng
        self.mode = "float"
        for b in self.bodies:
            if b.held:
                continue
            b.ledge = b.tidy = False
            b.delay = 0.0
            angle = rng.uniform(0.0, 2.0 * math.pi)
            speed = rng.uniform(6.0, 14.0)
            b.vx += math.cos(angle) * speed * 2.0       # cells are twice as tall as wide
            b.vy += math.sin(angle) * speed
        self.wake()

    def tidy(self):
        """Every box springs back to its place."""
        self.down, self.mode = 1, "fall"
        for b in self.bodies:
            if b.held:
                continue
            b.tidy = True
            b.ledge = True
            b.delay = 0.0
        self.wake()

    def kick(self, b, dx, dy):
        """A kick to one box: ``(dx, dy)`` is a direction, -1, 0 or 1."""
        if b is None or b.held:
            return
        b.ledge = b.tidy = False
        b.delay = 0.0
        b.vx += dx * 28.0
        b.vy += dy * 22.0
        self.wake()

    # ---- time -----------------------------------------------------------------
    def advance(self, now):
        """Run the steps due by ``now``. True when a box moved."""
        if not self.awake:
            self.last = None
            return False
        if self.last is None:
            self.last = now
            return True
        self.acc += max(0.0, now - self.last)
        self.last = now
        n = min(MAX_STEPS, int(self.acc / STEP + 1e-9))
        self.acc -= n * STEP
        if n >= MAX_STEPS:
            self.acc = min(self.acc, STEP)
        for _ in range(n):
            self.step(STEP)
            if not self.awake:
                break
        return n > 0

    def step(self, dt=STEP):
        """One step of ``dt`` seconds."""
        self.steps += 1
        fall = self.mode == "fall"
        g = G * self.down * dt
        drag = 1.0 if fall else max(0.0, 1.0 - FLOAT_DRAG * dt)
        for b in self.bodies:
            if b.held:
                continue
            if b.delay > 0:
                b.delay -= dt
                continue
            if b.tidy:
                ax = SPRING * (b.hx - b.x) - DAMPING * b.vx
                ay = SPRING * (b.hy - b.y) - DAMPING * b.vy
                b.vx += ax * dt
                b.vy += ay * dt
                b.x += b.vx * dt
                b.y += b.vy * dt
                if (abs(b.x - b.hx) < 0.05 and abs(b.y - b.hy) < 0.05
                        and abs(b.vx) < 1.0 and abs(b.vy) < 1.0):
                    b.x, b.y, b.vx, b.vy = float(b.hx), float(b.hy), 0.0, 0.0
                    b.tidy = False
                continue
            if fall:
                b.vy += g
            else:
                b.vx *= drag
                b.vy *= drag
            b.vx = max(-MAX_SPEED, min(MAX_SPEED, b.vx))
            b.vy = max(-MAX_SPEED, min(MAX_SPEED, b.vy))
            b.x += b.vx * dt
            b.y += b.vy * dt
        self.solve()
        if fall:
            self._friction(dt)
        self._rest(dt)

    def _free(self):
        """The boxes in the contest: not waiting, not springing home."""
        return [b for b in self.bodies if b.delay <= 0 and not b.tidy]

    def solve(self):
        """Walls, floor, ceiling, ledges and box against box."""
        live = self._free()
        held = [b for b in live if b.held]
        fall = self.mode == "fall"
        if fall:
            # nearest the floor first: it holds still for the boxes above
            order = sorted((b for b in live if not b.held), key=lambda b: -b.y * self.down)
        else:
            order = [b for b in live if not b.held]
        for _ in range(PASSES):
            for i, b in enumerate(order):
                self._walls(b)
                for a in held:
                    self._push(a, b, True)
                if fall:
                    for a in order[:i]:
                        self._push(a, b, True)
                else:
                    for a in order[i + 1:]:
                        self._push(a, b, False)
                self._walls(b)

    def _walls(self, b):
        W, H = self.W, self.H
        if b.x < 0.0:
            b.x = 0.0
            if b.vx < 0:
                b.vx = _bounce(b.vx)
        elif b.x + b.w > W:
            b.x = float(max(0, W - b.w))
            if b.vx > 0:
                b.vx = _bounce(b.vx)
        if b.y + b.h > H:
            b.y = float(max(0, H - b.h))
            if b.vy > 0:
                b.vy = _bounce(b.vy)
        elif b.y < 0.0:
            b.y = 0.0
            if b.vy < 0:
                b.vy = _bounce(b.vy)
        if b.ledge and self.down > 0 and self.mode == "fall" and b.y > b.hy:
            b.y = float(b.hy)
            if b.vy > 0:
                b.vy = _bounce(b.vy)

    def _push(self, a, b, a_still):
        """Push ``b`` out of ``a``; ``a_still``: ``a`` does not move."""
        if a is b or (a.ledge and b.ledge):
            return
        ox, oy = _overlap(a, b)
        if ox <= EPS or oy <= EPS:
            return
        # along the axis of the smaller overlap; a column is half a row
        if oy <= ox * 0.5:
            n = 1.0 if b.y + b.h * 0.5 >= a.y + a.h * 0.5 else -1.0
            if a_still:
                b.y += n * oy
            else:
                b.y += n * oy * 0.5
                a.y -= n * oy * 0.5
            rel = (b.vy - a.vy) * n
            if rel < 0:
                e = E if -rel > BOUNCE_MIN else 0.0
                if a_still:
                    b.vy = a.vy - e * (b.vy - a.vy)
                else:
                    j = -(1.0 + e) * rel * 0.5
                    b.vy += j * n
                    a.vy -= j * n
        else:
            n = 1.0 if b.x + b.w * 0.5 >= a.x + a.w * 0.5 else -1.0
            if a_still:
                b.x += n * ox
            else:
                b.x += n * ox * 0.5
                a.x -= n * ox * 0.5
            rel = (b.vx - a.vx) * n
            if rel < 0:
                e = E if -rel > BOUNCE_MIN else 0.0
                if a_still:
                    b.vx = a.vx - e * (b.vx - a.vx)
                else:
                    j = -(1.0 + e) * rel * 0.5
                    b.vx += j * n
                    a.vx -= j * n

    def _supported(self, b, live):
        """Does ``b`` rest on the floor (the ceiling, upside down), its ledge
        or another box?"""
        if self.down > 0:
            if b.y + b.h >= self.H - 0.02:
                return True
            if b.ledge and b.y >= b.hy - 0.02:
                return True
            edge = b.y + b.h
            return any(a is not b and abs(a.y - edge) < 0.05
                       and min(a.x + a.w, b.x + b.w) - max(a.x, b.x) > EPS for a in live)
        if b.y <= 0.02:
            return True
        return any(a is not b and abs(a.y + a.h - b.y) < 0.05
                   and min(a.x + a.w, b.x + b.w) - max(a.x, b.x) > EPS for a in live)

    def _friction(self, dt):
        live = self._free()
        dv = FRICTION * G * dt
        for b in live:
            if b.held or not b.vx:
                continue
            if self._supported(b, live):
                b.vx = 0.0 if abs(b.vx) <= dv else b.vx - math.copysign(dv, b.vx)

    def _rest(self, dt):
        still = True
        for b in self.bodies:
            if b.held:
                continue
            if b.delay > 0 or b.tidy or abs(b.vx) >= QUIET or abs(b.vy) >= QUIET:
                still = False
                break
        self.quiet = self.quiet + dt if still else 0.0
        if self.quiet >= SLEEP_AFTER - 1e-9:
            self.settle()

    def settle(self):
        """Sleep: every box on a whole cell, overlaps pushed out against
        gravity (then sideways), speeds zero."""
        boxes = [b for b in self.bodies if not b.held]
        for b in boxes:
            b.x, b.y = float(_cell(b.x)), float(_cell(b.y))
            b.vx = b.vy = 0.0
            self._inside(b)
        placed = [b for b in self.bodies if b.held]
        for b in sorted(boxes, key=lambda b: -b.y * self.down):
            for _ in range(self.H + self.W):
                hit = any(_overlap(a, b)[0] > EPS and _overlap(a, b)[1] > EPS
                          and not (a.ledge and b.ledge) for a in placed)
                if not hit:
                    break
                ny = b.y - self.down
                if 0 <= ny <= self.H - b.h:
                    b.y = ny
                else:
                    b.x = float((int(b.x) + 1) % max(1, self.W - b.w + 1))
            placed.append(b)
        self.awake = False
        self.quiet = 0.0
        self.last = None

    # ---- what a test reads ----------------------------------------------------
    def cells(self):
        """``{key: (x, y)}`` of the drawn cells."""
        return {b.key: b.cell() for b in self.bodies}


# --------------------------------------------------------------------------- #
# the form
# --------------------------------------------------------------------------- #
#: Rows of the form, with room and packed: key -> row.
ROWS_ROOMY = {"title": 0, "name": 2, "email": 3, "news": 5, "dark": 6, "volume": 8,
              "meter": 9, "buttons": 11}
ROWS_PACKED = {"title": 0, "name": 1, "email": 2, "news": 3, "dark": 4, "volume": 5,
               "meter": 6, "buttons": 7}
#: The keys of the buttons, left to right on their row.
BUTTONS = ("signup", "clear", "bounce")


def form_places(W, H, sizes):
    """``{key: (x, y)}``: where each control stands in a room of ``W`` x
    ``H``. ``sizes`` maps a key to its width. The form is centred; it keeps
    blank rows between its groups when there is room to land from
    ``LIFT`` rows above, else it packs them."""
    rows = ROWS_ROOMY if H >= max(ROWS_ROOMY.values()) + 1 + LIFT else ROWS_PACKED
    tall = max(rows.values()) + 1
    top = max(0, (H - tall) // 2)
    width = max([FORM_W] + [sum(sizes.get(k, 0) for k in BUTTONS) + 2 * (len(BUTTONS) - 1)])
    left = max(0, (W - width) // 2)
    out = {}
    for key, w in sizes.items():
        if key in BUTTONS:
            continue
        out[key] = (max(0, min(left, W - w)), min(max(0, H - 1), top + rows[key]))
    x = left
    for key in BUTTONS:
        w = sizes.get(key, 0)
        out[key] = (max(0, min(x, W - w)), min(max(0, H - 1), top + rows["buttons"]))
        x += w + 2
    return out


class Yard(Widget):
    """The container the controls fall in; see the module text.

    ``world``  the ``World`` (kept in the page's state across a remount)

    The bottom row is the ground. The children are the controls, in the
    form's order (the focus order); the one dragged is drawn last."""

    kind = "yard"
    stretch = "both"
    focus_self = False

    def __init__(self, world):
        super().__init__(0, 0, 60, 16)
        self.world = world
        self._press = None          # [body, x0, y0, dx, dy, moved, samples] while pressed
        self.status_text = ""

    # ---- geometry -------------------------------------------------------------
    def ground(self):
        """Rows of ground at the bottom (0 when the yard is too low)."""
        return 1 if self.h >= 6 else 0

    def room(self):
        """``(W, H)`` the boxes live in."""
        return max(1, self.w), max(1, self.h - self.ground())

    def layout(self):
        """The world takes the room and the form's places; every control
        goes to the cell of its box."""
        world = self.world
        W, H = self.room()
        sizes = {b.key: b.w for b in world.bodies}
        world.resize(W, H, form_places(W, H, sizes))
        self.sync()

    def sync(self):
        x0, y0 = self.x, self.y
        for b in self.world.bodies:
            cx, cy = b.cell()
            w = min(b.w, max(1, self.w))
            place(b.widget, x0 + cx, y0 + cy, w, b.h)

    def placed(self, dx, dy):
        self.layout()

    def children(self):
        return tuple(b.widget for b in self.world.bodies)

    @property
    def status_hint(self):
        return self.status_text

    def body_at(self, ax, ay):
        """The top box under the screen cell, or None."""
        for b in reversed(self.order()):
            w = b.widget
            if w.x <= ax < w.x + w.w and w.y <= ay < w.y + w.h:
                return b
        return None

    def body_of(self, widget):
        for b in self.world.bodies:
            if b.widget is widget:
                return b
        return None

    def order(self):
        """The boxes in drawing order: the one held last."""
        bodies = self.world.bodies
        held = [b for b in bodies if b.held]
        return [b for b in bodies if not b.held] + held

    # ---- mouse ----------------------------------------------------------------
    def on_click(self, app, lx, ly, btn=0):
        ax, ay = self.x + lx, self.y + ly
        b = self.body_at(ax, ay)
        self._press = None
        if b is None:
            return
        w = b.widget
        if w.focusable and not w.disabled:
            focus(app, w)
        if btn:
            if not w.disabled:
                w.on_click(app, ax - w.x, ay - w.y, btn)
            return
        now = app.clock()
        self._press = [b, ax, ay, ax - w.x, ay - w.y, False, [(now, ax, ay)]]

    def on_drag(self, app, lx, ly):
        press = self._press
        if press is None:
            return
        b, x0, y0, dx, dy, moved, samples = press
        ax, ay = self.x + lx, self.y + ly
        if not moved:
            if abs(ax - x0) < 1 and abs(ay - y0) < 1:
                return
            press[5] = True
            b.held = True
            b.ledge = b.tidy = False
            b.delay = 0.0
        now = app.clock()
        samples.append((now, ax, ay))
        while len(samples) > 2 and now - samples[1][0] > THROW_WINDOW:
            del samples[0]
        world = self.world
        W, H = world.W, world.H
        b.x = float(max(0, min(ax - dx - self.x, W - b.w)))
        b.y = float(max(0, min(ay - dy - self.y, H - b.h)))
        b.vx, b.vy = self._speed(samples)
        world.wake()
        self.sync()
        app.invalidate()

    @staticmethod
    def _speed(samples):
        t1, x1, y1 = samples[-1]
        for t0, x0, y0 in samples:
            if t1 - t0 <= THROW_WINDOW and t1 - t0 > 1e-3:
                return ((max(-MAX_SPEED, min(MAX_SPEED, (x1 - x0) / (t1 - t0)))),
                        (max(-MAX_SPEED, min(MAX_SPEED, (y1 - y0) / (t1 - t0)))))
        return 0.0, 0.0

    def on_release(self, app, lx, ly):
        super().on_release(app, lx, ly)
        press, self._press = self._press, None
        if press is None:
            return
        b, _x0, _y0, _dx, _dy, moved, samples = press
        ax, ay = self.x + lx, self.y + ly
        w = b.widget
        if not moved:
            if not w.disabled:
                w.on_click(app, ax - w.x, ay - w.y)
                w.on_release(app, ax - w.x, ay - w.y)
            return
        samples.append((app.clock(), ax, ay))
        b.vx, b.vy = self._speed(samples)
        b.held = False
        self.world.wake()
        app.invalidate()

    def on_wheel(self, d, app):
        f = app.focused()
        b = self.body_of(f)
        return bool(b is not None and f.on_wheel(d, app))

    # ---- drawing --------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        self.sync()
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg", 0)
            if self.ground():
                scr.fill(x, y + h - 1, w, 1, "▀", "border", "winBg2", 0)
            for b in self.world.bodies:          # the places of the boxes that left them
                if not b.ledge and not b.held:
                    scr.fill(x + b.hx, y + b.hy, min(b.w, w), 1, "·", "border", "winBg", 0)
            on = app.focused()
            for b in self.order():
                wd = b.widget
                # a control does not paint every cell of its rect (the gap
                # after a slider's track): it covers what lies under it
                scr.fill(wd.x, wd.y, wd.w, wd.h, " ", "text", "winBg", 0)
                paint(wd, scr, t, app, wd is on)


# --------------------------------------------------------------------------- #
class GravityPage(DemoPage):
    """A sign-up form whose controls fall, bounce and can be thrown."""

    title = "@demo.gravity.title"
    help = "@demo.gravity.help"
    min_size = (60, 16)
    tick_interval = STEP

    yard = root = hint = drop_button = None
    fields = None               # key -> widget
    _capture = None

    # ---- the page -------------------------------------------------------------
    def content(self, app):
        st = self.state
        self.keep()                 # a remount: what the widgets it replaces hold
        kept = st.get("values", {})
        name = TextInput(0, 0, FORM_W, value=kept.get("name", ""), placeholder=_t("name.hint"),
                         label=_t("name"))
        email = TextInput(0, 0, FORM_W, value=kept.get("email", ""),
                          placeholder=_t("email.hint"), label=_t("email"))
        news = Checkbox(0, 0, _t("news"), checked=kept.get("news", True))
        dark = Switch(_t("dark"), on=kept.get("dark", False))
        volume = Slider(0, 0, value=kept.get("volume", 60), w=FORM_W)
        meter = Meter(volume)
        signup = Button(0, 0, _t("signup"), variant="primary", on_activate=self.sign_up)
        clear = Button(0, 0, _t("clear"), on_activate=self.clear)
        bounce = Button(0, 0, _t("bounce"), on_activate=self.bounce)
        title = Label(0, 0, _t("form"), role="title", at=BOLD)
        self.fields = {"title": title, "name": name, "email": email, "news": news, "dark": dark,
                       "volume": volume, "meter": meter, "signup": signup, "clear": clear,
                       "bounce": bounce}
        order = ("title", "name", "email", "news", "dark", "volume", "meter") + BUTTONS
        world = st.get("world")
        old = {b.key: b for b in world.bodies} if world is not None else {}
        bodies = []
        for key in order:
            b = Body(key, self.fields[key])
            was = old.get(key)
            if was is not None:
                b.x, b.y, b.vx, b.vy = was.x, was.y, was.vx, was.vy
                b.hx, b.hy, b.ledge, b.delay, b.tidy = was.hx, was.hy, was.ledge, was.delay, was.tidy
            bodies.append(b)
        if world is None:
            world = st["world"] = World(bodies)
            fresh = True
        else:
            world.bodies = bodies
            fresh = False
        self.yard = Yard(world)
        self.yard.status_text = _t("status")
        self.drop_button = Button(0, 0, _t("drop"), variant="primary", on_activate=self.drop)
        strip = Flex(orientation="h", gap=1, sizes=["auto"] * 5 + ["1fr"], children=[
            self.drop_button,
            Button(0, 0, _t("shake"), on_activate=self.shake),
            Button(0, 0, _t("flip"), on_activate=self.flip),
            Button(0, 0, _t("float"), on_activate=self.drift),
            Button(0, 0, _t("tidy"), on_activate=self.tidy),
            Line("")])
        said = st.get("said")
        self.hint = Line(_t(said[0], **said[1]) if said else _t("keys"), role="textMuted")
        self.root = Flex(orientation="v", fill=True, sizes=[1, 1, "1fr", 1],
                         children=[Line(_t("lacks")), strip, self.yard, self.hint])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        if fresh:
            self.yard.layout()
            world.place_all()
            self.yard.sync()
        return [Backdrop(), self.root]

    def world(self):
        return self.state.get("world")

    def keep(self):
        """What was typed, ticked and slid, for the next mount."""
        f = self.fields
        if not f:
            return
        self.state["values"] = {"name": f["name"].value, "email": f["email"].value,
                                "news": f["news"].checked, "dark": f["dark"].on,
                                "volume": f["volume"].value}

    # ---- the strip and the form's buttons ---------------------------------------
    def drop(self, app):
        self.world().drop()

    def shake(self, app):
        self.world().shake()

    def flip(self, app):
        self.world().flip()

    def drift(self, app):
        self.world().drift()

    def tidy(self, app):
        self.world().tidy()

    def bounce(self, app):
        """The Bounce button jumps."""
        world = self.world()
        world.kick(world.find("bounce"), 0, -world.down)

    def clear(self, app):
        f = self.fields
        f["name"].value, f["name"].caret = "", 0
        f["email"].value, f["email"].caret = "", 0
        f["news"].checked = False
        f["dark"].on = False
        f["volume"].value = 50
        self.say("cleared")

    def sign_up(self, app):
        f = self.fields
        name, email = f["name"].value.strip(), f["email"].value.strip()
        if not name:
            self.say("need")
            return
        self.say("done", name=name, email=email or "-", volume=f["volume"].value)

    def say(self, key, **kw):
        """Show the string ``key`` on the line under the yard (kept for a
        remount, so a language switch says it again in the new language)."""
        self.state["said"] = (key, kw)
        if self.hint is not None:
            self.hint.set_text(_t(key, **kw))

    # ---- keys -----------------------------------------------------------------
    _KICKS = {"CTRL_LEFT": (-1, 0), "CTRL_RIGHT": (1, 0), "CTRL_UP": (0, -1), "CTRL_DOWN": (0, 1)}

    def _keys(self, app, key):
        """Ctrl+arrows kick the focused control."""
        kick = self._KICKS.get(key)
        if kick is None or self.yard is None:
            return key
        b = self.yard.body_of(app.focused())
        if b is None:
            return key
        self.world().kick(b, *kick)
        return None

    # ---- life cycle -----------------------------------------------------------
    def enter(self, app):
        st = self.state
        self._capture = nav.push_capture(app, self._keys)
        if st.get("landed"):
            return
        st["landed"] = True         # a static app: the form stands, its end state
        if app.static:
            return
        self.yard.layout()
        self.world().land()
        self.yard.sync()

    def leave(self, app):
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        if self.yard is not None:
            self.yard._press = None
            for b in self.world().bodies:
                b.held = False
        self.keep()
        return True

    def tick(self, app, now):
        world = self.world()
        if world is None or self.yard is None:
            return False
        moved = world.advance(now)
        if moved:
            self.yard.sync()
        return moved


PAGE = PageInfo("gravity", order=120, title="@demo.gravity.title", blurb="@demo.gravity.blurb",
                factory=GravityPage,
                tags=("physics", "gravity", "bounce", "throw", "drag", "form", "falling",
                      "controls"))
