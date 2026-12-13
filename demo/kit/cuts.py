"""
cuts.py: page cuts, one page moving out while another moves in.

The library changes pages in one frame: the old widgets go, the new ones
are drawn, and at most ``App.page_transition`` dissolves the new frame in
through a mask. Nothing in it can move a page. A ``Cut`` does it on the
frame-effects host (``demo/kit/fx.py``): it holds a still of the old page,
and on every frame it reads the new page the app has just drawn and writes,
row by row with ``Screen.cells``, a mix of the two for the eased progress.
Only ``rect`` (the page area) changes; the menu row and the status row are
the new page's from the first frame on.

    from demo.kit import cuts, fx

    old = fx.Frame.grab(app.screen)             # the page as it was shown
    app.open("charts")
    app.fx.play(cuts.Cut(old, "push", 0.4, app.page_rect()))

``KINDS``, the eight cuts (``old`` and ``new`` are the two pages):

==========  ===============================================================
``slide``   new covers old from the right
``push``    old leaves to the left as new comes in from the right
``lift``    the same, upwards
``doors``   old parts in the middle, new shows between the halves
``zip``     odd rows leave to the left, even rows to the right
``melt``    each column of old runs down at its own speed
``cube``    old is squeezed to the left edge while new widens from the
            right; the columns are sampled
``zoom``    new grows from the centre, its cells sampled
==========  ===============================================================

``mix(kind, old, new, p)`` is the picture itself, for two frames of one
size and a progress ``p`` from 0 (all old) to 1 (all new): a list of rows
``(ch, fg, bg, at)`` that ``Screen.cells`` takes, each exactly as wide as
the frames. It is a plain function, so a page can draw a cut frozen at any
point (the film strip of the Page cuts page does).

A row is gathered cell by cell from the two pages, so a wide glyph may lose
its placeholder (or a placeholder its glyph) where the two pages meet or a
column is sampled; ``mix`` writes a blank for such a half, as ``Screen.cells``
would. The colours are what the two frames hold: roles of the same theme, or
hex. A still kept across a theme change shows in the new theme.

``CutWatch`` is a watcher (layer ``fx.WATCH``, not animating): it keeps the
last clean frame and plays a ``Cut`` over ``app.page_rect()`` whenever the
mounted page changes, unless ``app.page_transition`` is set (the library's
own transition plays then) or the app is static.

Time: a cut counts its seconds from the first app tick after ``play``, not
from ``play`` itself, so a frame the library holds while it mounts the page
(``App.reveal`` waits out ``transition_duration``) does not eat the cut.
"""
import random

from console_ui.screen import display_width

from . import fx

__all__ = ["KINDS", "SPEEDS", "SECONDS", "Cut", "CutWatch", "ease", "crop", "mix"]

#: The cuts, in the order the Page cuts page lists them.
KINDS = ("slide", "push", "lift", "doors", "zip", "melt", "cube", "zoom")
#: The lengths the Page cuts page offers, seconds.
SPEEDS = (0.25, 0.4, 0.8)
#: The default length of a cut, seconds.
SECONDS = 0.4
#: ``melt``: the share of the cut over which the columns start to run.
MELT_SPREAD = 0.45


def ease(p):
    """Cubic ease in and out: 0 at 0, 1 at 1, slow at both ends."""
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    if p < 0.5:
        return 4.0 * p * p * p
    q = 2.0 - 2.0 * p
    return 1.0 - q * q * q / 2.0


def crop(frame, x, y, w, h):
    """The ``w`` x ``h`` cells of ``frame`` (a ``Frame`` or a ``Screen``)
    from (x, y), as a new ``fx.Frame``. Cells outside ``frame`` are blanks
    in ``text`` on ``winBg``."""
    w, h = max(0, int(w)), max(0, int(h))
    cols, rows = frame.cols, frame.rows
    ch, fg, bg, at = [], [], [], []
    x0, x1 = max(0, x), min(cols, x + w)
    left, right = max(0, x0 - x), max(0, x + w - max(x1, x0))
    inside = max(0, x1 - x0)
    for yy in range(y, y + h):
        if 0 <= yy < rows and inside:
            a = yy * cols + x0
            e = a + inside
            part = frame.ch[a:e]
            if part[0] == "":               # the glyph of this placeholder is cut off
                part[0] = " "
            c = part[-1]
            if c and not c.isascii() and display_width(c) == 2:     # its placeholder is
                part[-1] = " "
            ch += [" "] * left + part + [" "] * right
            fg += ["text"] * left + frame.fg[a:e] + ["text"] * right
            bg += ["winBg"] * left + frame.bg[a:e] + ["winBg"] * right
            at += [0] * left + frame.at[a:e] + [0] * right
        else:
            ch += [" "] * w
            fg += ["text"] * w
            bg += ["winBg"] * w
            at += [0] * w
    return fx.Frame(w, h, ch, fg, bg, at)


# --------------------------------------------------------------------------- #
# where each cell of a cut comes from
# --------------------------------------------------------------------------- #
# Every kind gives, per row, a list of indexes into old + new laid end to end:
# old cell (x, y) is y * w + x, new cell (x, y) is n + y * w + x.

def _span(base, a, e):
    return list(range(base + a, base + e))


def _slide(w, h, n, p, seed):
    k = int(round(w * (1.0 - p)))
    return [_span(y * w, 0, k) + _span(n + y * w, 0, w - k) for y in range(h)]


def _push(w, h, n, p, seed):
    k = int(round(w * p))
    return [_span(y * w, k, w) + _span(n + y * w, 0, k) for y in range(h)]


def _lift(w, h, n, p, seed):
    k = int(round(h * p))
    out = []
    for y in range(h):
        if y < h - k:
            out.append(_span((y + k) * w, 0, w))
        else:
            out.append(_span(n + (y - h + k) * w, 0, w))
    return out


def _doors(w, h, n, p, seed):
    half = w // 2
    kl, kr = int(round(half * p)), int(round((w - half) * p))
    return [_span(y * w, kl, half) + _span(n + y * w, half - kl, half + kr)
            + _span(y * w, half, w - kr) for y in range(h)]


def _zip(w, h, n, p, seed):
    k = int(round(w * p))
    out = []
    for y in range(h):
        if y % 2:                           # leaves to the left
            out.append(_span(y * w, k, w) + _span(n + y * w, 0, k))
        else:                               # leaves to the right
            out.append(_span(n + y * w, w - k, w) + _span(y * w, 0, w - k))
    return out


_DELAYS = {}


def _delays(w, seed):
    """One start delay per column for ``melt``, the same for a width and a
    seed every time."""
    key = (w, seed)
    got = _DELAYS.get(key)
    if got is None:
        if len(_DELAYS) > 64:
            _DELAYS.clear()
        rng = random.Random(seed)
        got = _DELAYS[key] = [rng.random() * MELT_SPREAD for _ in range(w)]
    return got


def _melt(w, h, n, p, seed):
    shift = []
    for d in _delays(w, seed):
        q = (p - d) / (1.0 - MELT_SPREAD)
        q = 0.0 if q < 0.0 else 1.0 if q > 1.0 else q
        shift.append(h if p >= 1.0 else int(h * q * q))       # falls faster as it goes
    out = []
    for y in range(h):
        out.append([(n + y * w + x) if y < s else ((y - s) * w + x)
                    for x, s in enumerate(shift)])
    return out


def _cube(w, h, n, p, seed):
    s = int(round(w * (1.0 - p)))           # old keeps s columns, new has the rest
    cols = [x * w // s for x in range(s)] + [n + x * w // (w - s) for x in range(w - s)]
    out = []
    for y in range(h):
        b = y * w
        out.append([c + b for c in cols])
    return out


def _zoom(w, h, n, p, seed):
    rw, rh = int(round(w * p)), int(round(h * p))
    x0, y0 = (w - rw) // 2, (h - rh) // 2
    inner = [x0 + x for x in range(rw)]
    src = [x * w // rw for x in range(rw)]
    out = []
    for y in range(h):
        row = _span(y * w, 0, w)
        if y0 <= y < y0 + rh:
            b = n + ((y - y0) * h // rh) * w
            for x, sx in zip(inner, src):
                row[x] = b + sx
        out.append(row)
    return out


_KIND = {"slide": _slide, "push": _push, "lift": _lift, "doors": _doors, "zip": _zip,
         "melt": _melt, "cube": _cube, "zoom": _zoom}


def _mend(ch):
    """Blank a wide glyph without its placeholder and a placeholder without
    its glyph, in place."""
    last = len(ch) - 1
    for i, c in enumerate(ch):
        if c == "":
            if i == 0 or not ch[i - 1] or display_width(ch[i - 1]) != 2:
                ch[i] = " "
        elif not c.isascii() and display_width(c) == 2 and (i == last or ch[i + 1] != ""):
            ch[i] = " "
    return ch


def mix(kind, old, new, p, seed=7):
    """The cut ``kind`` between ``old`` and ``new`` (two frames of one size)
    at progress ``p`` (0: old, 1: new; give it eased): one row
    ``(ch, fg, bg, at)`` per frame row, each list as long as a frame row.
    ``seed`` picks the column speeds of ``melt``. ValueError for an unknown
    kind or frames of two sizes."""
    if kind not in _KIND:
        raise ValueError("no cut %r; the cuts are %s" % (kind, ", ".join(KINDS)))
    if (old.cols, old.rows) != (new.cols, new.rows):
        raise ValueError("cut between a %dx%d and a %dx%d frame"
                         % (old.cols, old.rows, new.cols, new.rows))
    w, h = new.cols, new.rows
    if w < 1 or h < 1:
        return []
    p = 0.0 if p < 0.0 else 1.0 if p > 1.0 else float(p)
    n = w * h
    ch, fg, bg, at = old.ch + new.ch, old.fg + new.fg, old.bg + new.bg, old.at + new.at
    gch, gfg, gbg, gat = ch.__getitem__, fg.__getitem__, bg.__getitem__, at.__getitem__
    wide = "" in ch                         # a frame without placeholders has no wide glyph
    out = []
    for idx in _KIND[kind](w, h, n, p, seed):
        row = list(map(gch, idx))
        if wide:
            _mend(row)
        out.append((row, list(map(gfg, idx)), list(map(gbg, idx)), list(map(gat, idx))))
    return out


# --------------------------------------------------------------------------- #
# the effects
# --------------------------------------------------------------------------- #
class Cut(fx.Effect):
    """One cut from a still of the old page to whatever the app draws now.

    ``old``      a ``Frame`` of the whole screen as the old page showed it
    ``kind``     one of ``KINDS``
    ``seconds``  how long it takes
    ``rect``     ``(x, y, w, h)`` of the screen that moves (the page area,
                 ``app.page_rect()``); None: the whole screen
    ``seed``     the column speeds of ``melt``

    ``progress`` (0..1, not eased) moves on every app tick from the first
    one after ``play``; at 1 the cut is over and the host drops it, so the
    next frame is the plain new page."""

    layer = fx.EFFECT
    animating = True

    def __init__(self, old, kind="slide", seconds=SECONDS, rect=None, seed=7):
        if kind not in _KIND:
            raise ValueError("no cut %r; the cuts are %s" % (kind, ", ".join(KINDS)))
        self.old, self.kind = old, kind
        self.seconds = max(0.01, float(seconds))
        self.rect = None if rect is None else tuple(int(v) for v in rect)
        self.seed = seed
        self.progress = 0.0
        self.t0 = None

    @property
    def done(self):
        return self.progress >= 1.0

    def start(self, app, now):
        self.t0 = None
        self.progress = 0.0

    def step(self, app, now):
        if self.t0 is None:
            self.t0 = now
            return True
        self.progress = max(0.0, min(1.0, (now - self.t0) / self.seconds))
        return self.progress < 1.0

    def area(self, scr):
        """The rect that moves, cut to the screen."""
        x, y, w, h = self.rect if self.rect is not None else (0, 0, scr.cols, scr.rows)
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(scr.cols, x + w), min(scr.rows, y + h)
        return x0, y0, max(0, x1 - x0), max(0, y1 - y0)

    def paint(self, app, scr):
        self.draw(scr, self.progress)

    def draw(self, scr, p):
        """Write the cut at progress ``p`` (not eased) over the frame in
        ``scr``: what ``paint`` does with the cut's own progress."""
        x, y, w, h = self.area(scr)
        if w < 1 or h < 1:
            return
        rows = mix(self.kind, crop(self.old, x, y, w, h), crop(scr, x, y, w, h),
                   ease(p), self.seed)
        cells = scr.cells
        for r, row in enumerate(rows):
            cells(x, y + r, *row)


class CutWatch(fx.Effect):
    """Plays a ``Cut`` whenever the mounted page changes; see the module
    text. ``kind`` and ``seconds`` are read at each page change, so the
    owner may change them while it plays. ``cuts`` counts the cuts played;
    ``cut`` is the one in flight, else None."""

    layer = fx.WATCH
    animating = False

    def __init__(self, kind="slide", seconds=SECONDS):
        self.kind, self.seconds = kind, seconds
        self.last = None            # the last clean frame
        self.page = None            # the page it showed
        self.cut = None
        self.cuts = 0

    def start(self, app, now):
        self.page = app.current_page()
        self.last = None

    def paint(self, app, scr):
        page = app.current_page()
        last = self.last
        if (page is not self.page and last is not None and last.fits(scr)
                and not app.page_transition and not getattr(app, "static", False)):
            if self.cut is not None:
                app.fx.drop(self.cut)
            self.cut = app.fx.play(Cut(last, self.kind, self.seconds, app.page_rect()))
            self.cuts += 1
        self.page = page
        self.last = fx.Frame.grab(scr)

    def step(self, app, now):
        if self.cut is not None and not app.fx.playing(self.cut):
            self.cut = None
        return True

    def stop(self, app):
        if self.cut is not None:
            app.fx.drop(self.cut)
            self.cut = None
        self.last = None
