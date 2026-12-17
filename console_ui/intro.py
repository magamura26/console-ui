"""
Reveal effects for the first frame (``App.intro``) and page transitions.

Everything here is pure: a function takes the screen size (and, for the
per-window effects, the panel rectangles) and returns a ``MaskSeq`` — a lazy
sequence of masks, one ``bytearray`` of ``cols*rows`` flags per pass — that
``App`` feeds to ``Screen.render(mask=...)`` with a short sleep between
passes. The frame itself is composed once, up front, by the normal draw
path; the masks only decide *in which order* its cells reach the terminal.
Nothing in here touches a buffer, a palette or stdout, which is what keeps
it testable.

A ``MaskSeq`` knows its length up front (the App divides the duration by
it) but builds each mask only when it is iterated or indexed, so a 300x100
screen holds a few KB of recipe instead of 1.8 MB of masks. Every mask is
built with slice writes (bands) or ``bytes.translate`` (dissolve); no
per-cell Python loop runs.

Effects:

    "wipe"      a curtain: rows reach the terminal top-down.
    "dissolve"  cells reach the terminal in a fixed random order.
    "windows"   the recommended one: everything that is not a window
                dissolves in first (desktop, menu bar, status bar), then each
                window — panel plus its shadow — curtains down from its top
                border, in widget (z) order.
    "expand"    (transitions only) a single rect grows from its centre.

A mask sequence always covers every cell at least once, so the end state is
exactly the frame a plain full paint would have produced. Rects are clipped
to the screen; a rect entirely off-screen contributes no passes. A 0-column
or 0-row screen yields an empty sequence.
"""
import random

#: Passes used by the desktop dissolve and the plain effects.
DISSOLVE_STEPS = 12
WIPE_STEPS = 12
#: Passes per window in "windows"; a window shorter than this curtains one
#: row per pass instead.
WINDOW_STEPS = 6
#: Passes of the "expand" transition (rings from the centre out).
EXPAND_STEPS = 6

EFFECTS = ("wipe", "dissolve", "windows")
TRANSITION_EFFECTS = EFFECTS + ("expand",)


# ---- lazy mask sequence ---------------------------------------------------

class MaskSeq:
    """Lazy sequence of ``bytearray`` masks over ``n`` cells.

    Each item is a recipe ``(builder, args)``; the mask is built on access
    (``for m in seq``, ``seq[k]``), never stored. Slicing returns another
    ``MaskSeq``; ``+`` concatenates; ``==`` compares the built masks."""

    __slots__ = ("n", "_parts")

    def __init__(self, n, parts=()):
        self.n = n
        self._parts = list(parts)

    def __len__(self):
        return len(self._parts)

    def __bool__(self):
        return bool(self._parts)

    def __iter__(self):
        n = self.n
        for fn, args in self._parts:
            yield fn(n, *args)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return MaskSeq(self.n, self._parts[i])
        fn, args = self._parts[i]
        return fn(self.n, *args)

    def __add__(self, other):
        if not isinstance(other, MaskSeq):
            return NotImplemented
        return MaskSeq(self.n, self._parts + other._parts)

    def __eq__(self, other):
        try:
            return list(self) == list(other)
        except TypeError:
            return NotImplemented

    def __repr__(self):
        return "MaskSeq(n=%d, passes=%d)" % (self.n, len(self._parts))


def _band(n, cols, x, w, y0, y1):
    """Mask of the cells ``x..x+w`` on rows ``y0..y1`` (exclusive)."""
    m = bytearray(n)
    if w <= 0 or y1 <= y0:
        return m
    if x == 0 and w == cols:
        m[y0 * cols:y1 * cols] = b"\x01" * (cols * (y1 - y0))
        return m
    row = b"\x01" * w
    for b in range(y0 * cols + x, y1 * cols + x, cols):
        m[b:b + w] = row
    return m


def _ring(n, cols, outer, inner):
    """Cells of rect ``outer`` not inside rect ``inner`` (both ``(x,y,w,h)``,
    ``inner`` may be None)."""
    x, y, w, h = outer
    m = _band(n, cols, x, w, y, y + h)
    if inner is not None:
        ix, iy, iw, ih = inner
        if iw > 0 and ih > 0:
            gap = bytearray(iw)
            for b in range(iy * cols + ix, (iy + ih) * cols + ix, cols):
                m[b:b + iw] = gap
    return m


def _pass(n, assign, table):
    """One dissolve pass: cells whose assigned pass byte maps to 1."""
    return bytearray(assign.translate(table))


def _split(indices, steps):
    """Cut ``indices`` into ``steps`` consecutive, near-equal chunks (fewer
    when there are not enough indices to go round)."""
    n = len(indices)
    steps = max(1, min(steps, n))
    out = []
    for k in range(steps):
        lo = n * k // steps
        hi = n * (k + 1) // steps
        if hi > lo:
            out.append(indices[lo:hi])
    return out


def _clip(cols, rows, rects):
    """``rects`` clipped to the screen, empty ones dropped."""
    out = []
    for x, y, w, h in rects:
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(cols, x + w), min(rows, y + h)
        if x1 > x0 and y1 > y0:
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def _region(cols, rows, rects, inside):
    """Flags for the cells inside (``inside=True``) or outside the clipped
    ``rects``. Always a bytearray of ``cols*rows``."""
    n = cols * rows
    if inside:
        m, fill = bytearray(n), b"\x01"
    else:
        m, fill = bytearray(b"\x01") * n, b"\x00"
    for x, y, w, h in _clip(cols, rows, rects):
        row = fill * w
        for b in range(y * cols + x, (y + h) * cols + x, cols):
            m[b:b + w] = row
    return m


def _curtains(cols, rows, rects, win_steps):
    """Top-down band passes for each clipped rect, in order."""
    n = cols * rows
    parts = []
    for x, y, w, h in _clip(cols, rows, rects):
        for band in _split(range(y, y + h), win_steps):
            parts.append((_band, (cols, x, w, band[0], band[-1] + 1)))
    return MaskSeq(n, parts)


# ---- effects --------------------------------------------------------------

def wipe_masks(cols, rows, steps=WIPE_STEPS):
    """Top-down curtain: each pass adds the next band of rows."""
    n = cols * rows
    if n <= 0:
        return MaskSeq(0)
    return MaskSeq(n, [(_band, (cols, 0, cols, band[0], band[-1] + 1))
                       for band in _split(range(rows), steps)])


def dissolve_masks(cols, rows, steps=DISSOLVE_STEPS, cells=None, rng=None,
                   region=None):
    """Random-order reveal of ``region`` (a ``cols*rows`` flag mask), of the
    index list ``cells``, or of every cell when both are None.

    Each cell is dealt a random pass (``rng`` seeds it), so passes are
    near-equal in size; a pass that happens to be empty is dropped. Built
    with ``bytes.translate`` and int bit-ops, never a per-cell loop."""
    n = cols * rows
    if n <= 0 or steps <= 0:
        return MaskSeq(max(0, n))
    if region is None and cells is not None:
        region = bytearray(n)
        for i in cells:
            region[i] = 1
    if region is not None and 1 not in region:
        return MaskSeq(n)
    steps = max(1, min(int(steps), 255))
    raw = (rng or random).getrandbits(8 * n).to_bytes(n, "little")
    assign = raw.translate(bytes(v % steps for v in range(256)))
    if region is not None:
        # excluded cells get pass 255, which no pass table maps to 1
        excl = bytes(region).translate(b"\xff" + bytes(255))
        assign = (int.from_bytes(assign, "little")
                  | int.from_bytes(excl, "little")).to_bytes(n, "little")
    parts = []
    for k in range(steps):
        if assign.count(k):
            table = bytes(k) + b"\x01" + bytes(255 - k)
            parts.append((_pass, (assign, table)))
    return MaskSeq(n, parts)


def window_rects(app):
    """``(x, y, w, h)`` of every visible panel, in draw order, widened by the
    shadow it casts when the app draws shadows (two columns right, one row
    below — see ``Screen.shadow``). Clipped to the screen."""
    scr = app.screen
    rects = []
    for w in app.widgets:
        if not getattr(w, "panel", False) or getattr(w, "hidden", False):
            continue
        x, y, ww, hh = w.x, w.y, w.w, w.h
        if app.shadows and getattr(w, "frame", "box") == "box":
            ww += 2
            hh += 1
        rects.append((x, y, ww, hh))
    return _clip(scr.cols, scr.rows, rects)


def windows_masks(cols, rows, rects, bg_steps=DISSOLVE_STEPS,
                  win_steps=WINDOW_STEPS, rng=None):
    """Dissolve everything outside ``rects``, then curtain each rect down.
    ``bg_steps=0`` skips the desktop phase (the fade has painted it)."""
    n = cols * rows
    if n <= 0:
        return MaskSeq(0)
    masks = MaskSeq(n)
    if bg_steps > 0:
        masks = dissolve_masks(cols, rows, bg_steps, rng=rng,
                               region=_region(cols, rows, rects, inside=False))
    return masks + _curtains(cols, rows, rects, win_steps)


def expand_masks(cols, rows, rect, steps=EXPAND_STEPS):
    """A popup growing from its centre: concentric rings of ``rect``, the
    innermost first. Covers exactly the (clipped) rect."""
    n = cols * rows
    if n <= 0:
        return MaskSeq(0)
    clipped = _clip(cols, rows, [rect])
    if not clipped:
        return MaskSeq(n)
    x, y, w, h = clipped[0]
    cx, cy = x + w / 2.0, y + h / 2.0
    steps = max(1, int(steps))
    subs, prev = [], None
    for k in range(1, steps + 1):
        f = k / steps
        sw, sh = max(1, int(round(w * f))), max(1, int(round(h * f)))
        sx, sy = int(round(cx - sw / 2.0)), int(round(cy - sh / 2.0))
        sx, sy = min(max(sx, x), x + w - sw), min(max(sy, y), y + h - sh)
        sub = (sx, sy, sw, sh)
        if sub != prev:
            subs.append(sub)
            prev = sub
    subs[-1] = (x, y, w, h)
    parts, inner = [], None
    for sub in subs:
        parts.append((_ring, (cols, sub, inner)))
        inner = sub
    return MaskSeq(n, parts)


def transition_masks(cols, rows, old_rects, new_rects, effect="windows",
                     bg_steps=DISSOLVE_STEPS, win_steps=WINDOW_STEPS, rng=None):
    """Reveal a new page over an old one.

    Phase 1: the cells the old panels vacated (inside ``old_rects``, outside
    ``new_rects``) dissolve to the desktop; the rest of the desktop and
    chrome follows in one pass. Phase 2: the new panels appear by
    ``effect`` — "windows" curtains each rect down, "dissolve" dissolves
    their cells, "wipe" curtains the whole screen, "expand" grows the first
    new rect from its centre (the others curtain). Covers every cell."""
    n = cols * rows
    if n <= 0:
        return MaskSeq(0)
    if effect not in TRANSITION_EFFECTS:
        raise ValueError("unknown transition effect %r (use one of %s)"
                         % (effect, TRANSITION_EFFECTS))
    if effect == "wipe":
        return (dissolve_masks(cols, rows, bg_steps, rng=rng,
                               region=_vacated(cols, rows, old_rects, new_rects))
                + wipe_masks(cols, rows))
    outside_new = _region(cols, rows, new_rects, inside=False)
    vacated = _vacated(cols, rows, old_rects, new_rects)
    masks = dissolve_masks(cols, rows, bg_steps, rng=rng, region=vacated)
    rest = (int.from_bytes(outside_new, "little")
            & ~int.from_bytes(vacated, "little")).to_bytes(n, "little")
    if 1 in rest:
        masks = masks + MaskSeq(n, [(_pass, (rest, b"\x00\x01" + bytes(254)))])
    if effect == "dissolve":
        return masks + dissolve_masks(cols, rows, win_steps, rng=rng,
                                      region=_region(cols, rows, new_rects, True))
    rects = _clip(cols, rows, new_rects)
    if effect == "expand" and rects:
        return (masks + expand_masks(cols, rows, rects[0])
                + _curtains(cols, rows, rects[1:], win_steps))
    return masks + _curtains(cols, rows, rects, win_steps)


def _vacated(cols, rows, old_rects, new_rects):
    """Flags for cells inside ``old_rects`` but outside ``new_rects``."""
    n = cols * rows
    old = _region(cols, rows, old_rects, inside=True)
    out = _region(cols, rows, new_rects, inside=False)
    return bytearray((int.from_bytes(old, "little")
                      & int.from_bytes(out, "little")).to_bytes(n, "little"))


def masks_for(app, effect, rng=None, rects=None):
    """Mask sequence for ``effect`` on ``app``'s current screen and widgets.
    ``rects`` are the ``(x, y, w, h)`` the "windows" effect opens, for a page
    whose boxes are not panels; default ``window_rects(app)``."""
    cols, rows = app.screen.cols, app.screen.rows
    if effect == "wipe":
        return wipe_masks(cols, rows)
    if effect == "dissolve":
        return dissolve_masks(cols, rows, rng=rng)
    if effect == "windows":
        return windows_masks(cols, rows, window_rects(app) if rects is None
                             else _clip(cols, rows, rects), rng=rng)
    raise ValueError("unknown intro effect %r (use one of %s)" % (effect, EFFECTS))


# ---- colour fade ----------------------------------------------------------
#: Full frames in a fade (each is a complete repaint — see README, "Fade").
FADE_STEPS = 10
#: Wire budget of a whole fade, in bytes: ``fade_steps_for`` trims the step
#: count so ``steps * cols * rows * bytes_per_cell`` stays under it. 400 KB
#: is ~8 steps at 80x24 and the 3-step floor from ~75x75 up.
FADE_BUDGET = 400_000
#: Fewest steps a fade is trimmed to (fewer no longer reads as a fade).
FADE_MIN_STEPS = 3
#: Entries after which a FadePalette forgets its blends (a literal-hex role
#: per cell could otherwise grow it without bound).
FADE_CACHE_MAX = 4096


def fade_steps_for(cols, rows, requested, budget=FADE_BUDGET, bytes_per_cell=24):
    """Fade steps the App should use: ``requested`` when the whole fade fits
    in ``budget`` bytes (every step repaints every cell at about
    ``bytes_per_cell`` on the wire), otherwise as many as fit, never fewer
    than ``FADE_MIN_STEPS`` (or than ``requested`` itself when that is
    smaller)."""
    requested = max(1, int(requested))
    per_step = max(1, cols * rows * bytes_per_cell)
    fit = max(1, int(budget) // per_step)
    return max(min(requested, FADE_MIN_STEPS), min(requested, fit))


class FadePalette:
    """A palette view whose every colour is blended ``t`` of the way from
    ``start`` (``'#rrggbb'``) to the real colour. ``t=0`` is a flat screen
    in ``start``; ``t=1`` is the palette unchanged. Quacks like the dict
    ``Screen.render`` expects (``get(role, default)``): a role missing from
    the palette is treated, as there, as a literal hex colour.

    Cosmetic input never raises: an unparsable ``start`` is black, an
    unparsable palette value blends as ``start``."""

    def __init__(self, palette, start, t):
        self.palette = palette
        try:
            self.start = _rgb(start)
        except (ValueError, TypeError, AttributeError):
            self.start = (0, 0, 0)
        try:
            t = float(t)
        except (ValueError, TypeError):
            t = 1.0
        self.t = max(0.0, min(1.0, t))
        self._cache = {}

    # The theme objects outside the 36 keys (``themes.Palette``) are those
    # of the wrapped palette, so a part or a syntax colour resolves during a
    # fade as it does after it; ``get`` then blends what they name.
    @property
    def parts(self):
        return getattr(self.palette, "parts", None)

    @property
    def syntax(self):
        return getattr(self.palette, "syntax", None)

    def get(self, role, default=None):
        s = self._cache.get(role)
        if s is None:
            raw = self.palette.get(role, role if default is None else default)
            try:
                r, g, b = _rgb(raw)
            except (ValueError, TypeError, AttributeError):
                r, g, b = self.start
            sr, sg, sb = self.start
            t = self.t
            s = "#%02x%02x%02x" % (int(round(sr + (r - sr) * t)),
                                   int(round(sg + (g - sg) * t)),
                                   int(round(sb + (b - sb) * t)))
            if len(self._cache) >= FADE_CACHE_MAX:
                self._cache.clear()
            self._cache[role] = s
        return s

    def __getitem__(self, role):
        return self.get(role)


def _rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def fade_palettes(palette, start, steps=FADE_STEPS, reverse=False):
    """The palettes of a fade-in (``t`` = 1/steps .. 1) or, with ``reverse``,
    a fade-out (``t`` = (steps-1)/steps .. 0)."""
    steps = max(1, int(steps))
    ts = [k / steps for k in range(1, steps + 1)]
    if reverse:
        ts = [1.0 - t for t in ts]
    return [FadePalette(palette, start, t) for t in ts]


def outside_mask(cols, rows, rects):
    """Flags for every cell not inside any of ``rects`` (None when there are
    no rects, meaning "everything")."""
    if not rects:
        return None
    return _region(cols, rows, rects, inside=False)
