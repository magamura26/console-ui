"""
widgets_image.py — ``Image``: a picture in the terminal.

Built like the other widget modules: subclasses ``Widget``, measures
nothing in pixels it cannot show, paints inside its own rect, imports no
``app``. Decoding and scaling live in ``console_ui.imagefmt`` (standard
library only: PNG, GIF, JPEG, BMP, binary PGM/PPM; SVG with the optional
module ``console-ui-svg``).

How it draws
------------
A character cell shows several *pixels*, depending on ``mode``:

==========  =======  ====================================================
``half``    1 x 2    ``▀`` with the top pixel as foreground and the bottom
                     one as background. Exact colours; the default.
``quad``    2 x 2    a quadrant block (``▌ ▞ ▙`` ...). Twice the width in
                     pixels, but a cell still has only two colours: the
                     four pixels are split into two groups and each group
                     shows its average.
``braille`` 2 x 4    a braille pattern. Finest grain, one colour a cell:
                     a dot is set where the pixel is brighter than
                     ``threshold``.
==========  =======  ====================================================

The colours are literal ``#rrggbb`` values, which ``Screen.render`` takes
wherever it takes a theme role, and which it maps to the nearest colour in
256- and 16-colour mode by itself. Under ``CONUI_PLAIN`` (ASCII only) the
picture becomes a brightness ramp of ASCII characters.
"""
import time

from . import _accel, termgfx
from .imagefmt import Bitmap, Drawing, ImageError, load_frames
from .screen import hex_to_rgb
from .widgets import Widget, register

__all__ = ["Image"]

#: The compiled accelerator or None (see _accel). Its kernel
#: ``image_cells`` turns the pixels of a frame into cells and gives what
#: the code below gives. It is found by name: an accelerator without it
#: (an older wheel of the same ``CORE_ABI``) loads and this module does
#: the work.
_core = _accel.core

_RAMP = " .:-=+*#%@"
#: pixels per cell, across and down
_GRAIN = {"half": (1, 2), "quad": (2, 2), "braille": (2, 4)}
#: quadrant glyph by mask: 1 upper left, 2 upper right, 4 lower left, 8 lower right
_QUAD = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
#: braille dot bit by (row, column) inside a cell
_DOT = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))
#: Most pixels of a sixel picture. A large box with a large cell size would
#: ask for more; the picture is then made smaller than its box.
SIXEL_PIXELS = 16_000_000
#: frame delay used when a GIF gives none (what browsers do, roughly)
_DEFAULT_DELAY = 0.1


def _no_controls(text):
    """``text`` with C0 / C1 control characters replaced, so nothing in it
    can act as a terminal escape sequence once it is on screen."""
    return "".join("?" if ord(c) < 32 or 127 <= ord(c) < 160 else c
                   for c in str(text))


def _place(room, size, align):
    """Offset of ``size`` cells inside ``room`` for an alignment."""
    if align == "start":
        return 0
    if align == "end":
        return room - size
    return (room - size) // 2


def _part(src, fw, fh, x, y, w, h):
    """The part ``(x, y, w, h)`` of the bitmap ``src`` at ``fw`` x ``fh``
    pixels, without making the rest: the work goes by ``w * h`` and by the
    pixels of ``src`` that show, not by ``fw * fh``."""
    if (x, y, w, h) == (0, 0, fw, fh):
        return src.scaled(fw, fh)

    def side(size, full, at, n):
        """What to cut out of a side of ``src``, and the pixel of that for
        each of the ``n`` wanted ones when it gets longer, else None."""
        if full > size:
            picks = [i * size // full for i in range(at, at + n)]
            return picks[0], picks[-1] + 1, [i - picks[0] for i in picks]
        a = at * size // full
        return a, max(a + 1, (at + n) * size // full), None

    x0, x1, cols = side(src.w, fw, x, w)
    y0, y1, rows = side(src.h, fh, y, h)
    out = src.crop(x0, y0, x1 - x0, y1 - y0)
    out = out.scaled(w if cols is None else out.w, h if rows is None else out.h)
    if cols is None and rows is None:
        return out
    if cols is None:
        cols = range(w)
    if rows is None:
        rows = range(h)
    data, step, lines, made = out.data, out.w * 4, [], (None, b"")
    for r in rows:
        if made[0] != r:
            line = data[r * step:(r + 1) * step]
            made = r, b"".join([line[c * 4:c * 4 + 4] for c in cols])
        lines.append(made[1])
    return Bitmap(w, h, b"".join(lines))


def _hex(rgb):
    return "#%02x%02x%02x" % rgb


def _luma(rgb):
    return (rgb[0] * 299 + rgb[1] * 587 + rgb[2] * 114) // 1000


def _mean(colours):
    n = len(colours)
    return (sum(c[0] for c in colours) // n, sum(c[1] for c in colours) // n,
            sum(c[2] for c in colours) // n)


@register
class Image(Widget):
    """A picture, scaled to the widget and drawn with block characters.

        Image(2, 2, 40, 12, source="logo.png")

    ``source`` is a path, the bytes of a picture file, or an
    ``imagefmt.Bitmap``; ``set_source()`` swaps it later. A source that
    cannot be read does not raise: ``error`` holds the reason and the
    widget shows it in place of the picture.

    ``fit`` decides how the picture meets the widget's pixels:

    ============  =====================================================
    ``contain``   (default) as large as fits, aspect kept, the rest of
                  the rect in the ``bg`` role
    ``cover``     fills the rect, aspect kept, the overhang cropped
    ``stretch``   fills the rect, aspect ignored
    ``none``      one picture pixel per screen pixel, cropped or padded
    ============  =====================================================

    ``align`` (``center``, ``start``, ``end``) places a picture smaller
    than the rect, and picks the part kept when one is cropped, on both
    axes. Transparent pixels show the ``bg`` role; partly transparent ones
    are blended over its colour in the current theme.

    ``mode`` is ``half`` (default), ``quad`` or ``braille``: how many
    pixels a cell shows and how (see the module docstring).
    ``pixel_size()`` tells how many there are.

    A GIF with several frames plays when ``animate`` is true (the
    default): the frame is picked from the clock on every draw and the
    picture loops. While it plays the widget reports ``animating``, so the
    app repaints at ``App.ANIM_INTERVAL`` (about 30 times a second) and
    every frame shows on time, also with ``App.idle_repaint = "auto"``; a
    still picture reports nothing and costs nothing. ``smooth = False``
    (class or instance) gives the playback of before: a frame changes on
    the app's own tick, at most ``1 / App.tick_interval`` times a second
    (five by default). ``frames`` holds ``(bitmap, delay)`` for every
    frame and ``frame_index`` the one showing.

    ``frame="box"`` / ``"rule"`` with ``title`` draws chrome around the
    picture; the default is none. Not focusable. A layout may resize it
    both ways. Each frame is scaled once per size, ``fit``, ``align`` and
    ``mode``, so a steady picture costs no scaling.

    With ``fit="contain"`` the picture can be looked at closely. ``zoom``
    is in percent of the size at which the whole picture fits, 100 at the
    start, so it holds when the widget changes its size. ``zoom_step(1)``
    and ``zoom_step(-1)`` go to the next of ``ZOOMS``, ``zoom_to(percent)``
    to any size between the first and the last of them, and ``pan(dx, dy)``
    moves a picture that is larger than the widget by that many cells. They
    return False when there was nothing to do. The widget takes no keys for
    them: the application binds what it likes. ``set_source()`` leaves the
    zoom as it is.

    ``cell_aspect`` (class attribute, 2.0) is the height of a character
    cell over its width; change it if pictures look squashed in your font.
    ``threshold`` (128) is the brightness from which a braille dot is set.

    ``protocol`` picks who draws the pixels. ``"cells"`` (the default) is
    everything above and works in any terminal. ``"kitty"`` and ``"sixel"``
    hand the picture to the terminal, which shows it at full resolution
    over the widget's cells (``console_ui.termgfx``); ``"auto"`` uses what
    ``App.graphics_protocol()`` says: kitty or sixel where the terminal
    answered that it has it, cells elsewhere. With a pixel protocol ``mode``
    is not used, ``fit="none"``
    behaves as ``contain``, and the widget falls back to cells while a
    dialog, menu, tooltip or toast is up (the terminal would draw the
    picture over it) and under ``CONUI_PLAIN``. Sixel needs the size of a
    character cell in pixels, ``cell_px`` (class attribute, ``(10, 20)``).
    Without a ``cell_px`` of the instance it is what the terminal answered
    (``App.graphics_found``), or with ``"auto"`` the tty's own numbers where
    it has them (``termsize.cell_pixels``). For kitty a picture larger than
    ``max_upload`` (1024) pixels on a side is scaled down before it is sent.

    An SVG is drawn anew for every size it is shown at, so it stays sharp, and
    sent to kitty with up to twice ``max_upload`` pixels on a side. One that
    takes longer than ``draw_seconds`` is scaled from then on.
    """

    kind = "image"
    stretch = "both"
    cell_aspect = 2.0
    cell_px = (10, 20)
    max_upload = 1024
    draw_seconds = 0.2
    threshold = 128
    clock = staticmethod(time.monotonic)
    #: The steps of ``zoom_step``, in percent, and with their ends the limits
    #: of ``zoom_to``.
    ZOOMS = (10, 25, 33, 50, 67, 75, 100, 125, 150, 200, 300, 400)
    zoom = 100
    #: The point of the picture in the middle of the widget, as shares of its
    #: width and height. It may be nearer to an edge than the widget can show
    #: (``_middle``): the place is not lost while the widget is large.
    look = (0.5, 0.5)
    #: While an animation plays, ask the app for animation ticks
    #: (``animating`` is true the whole time), so each frame shows when its
    #: delay is over. False: ``animating`` is true only when the clock says
    #: another frame is due, which the app learns on its regular tick, so
    #: the frames change at most ``1 / App.tick_interval`` times a second
    #: (the playback before ``animating`` existed).
    smooth = True
    # Scaled frames of an animation are kept so each is scaled once, but
    # only up to this many pixels in total: a long animation in a large
    # widget would otherwise hold frames x area for as long as it plays.
    # Past the budget the kept frames are dropped and scaled again later.
    fit_cache_pixels = 4_000_000

    PROPS = Widget.PROPS + (
        ("source", "str", None, "Path of a PNG / GIF / JPEG / BMP / PGM / PPM / SVG file."),
        ("fit", "enum:contain|cover|stretch|none", "contain", "How the picture meets the rect."),
        ("align", "enum:center|start|end", "center", "Placement, and the part kept when cropped."),
        ("bg", "role", "winBg", "Theme role behind and around the picture."),
        ("title", "str", None, "Caption, when frame is box or rule."),
        ("mode", "enum:half|quad|braille", "half", "Pixels per cell: 1x2, 2x2 or 2x4."),
        ("animate", "bool", True, "Play the frames of an animated GIF."),
        ("protocol", "enum:cells|kitty|sixel|auto", "cells", "Who draws the pixels."),
    )

    def __init__(self, x, y, w=20, h=10, source=None, fit="contain",
                 align="center", bg="winBg", title=None, frame="none",
                 mode="half", animate=True, protocol="cells"):
        super().__init__(x, y, w, h, focusable=False, frame=frame)
        self.fit, self.align, self.bg, self.title = fit, align, bg, title
        self.mode = mode if mode in _GRAIN else "half"
        self.animate = bool(animate)
        self.protocol = protocol if protocol in ("cells", "kitty", "sixel", "auto") else "cells"
        self._gids = {}                     # picture key -> kitty image id
        self._sixel = (None, "")            # (key, string) of the last sixel
        self.source = self.bitmap = None
        self.frames = []
        self.frame_index = 0
        self.error = ""
        self._version = 0                   # bumped by set_source
        self._detail = 0                    # bumped when picture_at has more
        self._t0 = None                     # clock value when playback began
        self._fits = (None, {})             # (key, {frame index: fitted})
        self._cells = None                  # (key, rows) of the last draw
        self.set_source(source)

    # -- source ------------------------------------------------------------
    def set_source(self, source):
        """Show another picture: a path, file bytes, a ``Bitmap`` or None.
        Returns True when it loaded (or was None)."""
        self.source = source if isinstance(source, str) else None
        self.bitmap, self.error, self.frames = None, "", []
        self.frame_index = 0
        self._version += 1
        self._t0 = None
        if source is not None:
            try:
                self.frames = load_frames(source)
                self.bitmap = self.frames[0][0]
            except ImageError as e:
                self.error = str(e)
        return self.bitmap is not None or source is None

    @property
    def cache_draw(self):
        """Whether the app may replay this widget's cells instead of
        calling ``draw()``: only a still picture drawn with cells. An
        animation is a new picture every few frames, and a terminal-drawn
        picture has to be asked for on every frame."""
        return (getattr(self, "protocol", "cells") == "cells"
                and not (getattr(self, "animate", False)
                         and len(getattr(self, "frames", ())) > 1))

    def _spec_value(self, pname, ptype, value):
        # Only a path is data; bytes and Bitmap sources stay out of a spec.
        if pname == "source" and not isinstance(value, str):
            return False, None
        return super()._spec_value(pname, ptype, value)

    @property
    def animating(self):
        """True while an animation plays: more than one frame and
        ``animate`` on. The app reads it on every tick (``App`` repaints a
        visible widget that reports ``animating``, at ``App.ANIM_INTERVAL``),
        which is what makes the frames change without anything else
        happening, with ``App.idle_repaint = "auto"`` too. A still picture
        is never animating. With ``smooth`` False it is true only once the
        clock has reached another frame."""
        if not (getattr(self, "animate", False) and len(getattr(self, "frames", ())) > 1):
            return False
        if self.smooth:
            return True
        return self._t0 is not None and self._frame_now() != self.frame_index

    def _frame_now(self):
        """Index of the frame the clock says is showing. The first call
        starts the playback."""
        now = self.clock()
        if self._t0 is None:
            object.__setattr__(self, "_t0", now)
        delays = [d if d >= 0.02 else _DEFAULT_DELAY for _b, d in self.frames]
        at = (now - self._t0) % sum(delays)
        for i, d in enumerate(delays):
            if at < d:
                return i
            at -= d
        return len(delays) - 1

    def _step(self):
        """Pick the frame the clock says is showing."""
        if not (self.animate and len(self.frames) > 1):
            return
        index = self._frame_now()
        if index != self.frame_index:
            self.frame_index = index
            self.bitmap = self.frames[index][0]

    # -- zoom --------------------------------------------------------------
    def _full(self, cw, ch):
        """Width and height in cells of the whole picture in an area of
        ``cw`` x ``ch`` cells, as floats."""
        src, aspect = self.bitmap, self.cell_aspect
        scale = min(cw / src.w, ch * aspect / src.h) * self.zoom / 100.0
        return src.w * scale, src.h * scale / aspect

    def _middle(self, room, full):
        """``look`` as far as the picture allows: past its edges is nothing."""
        out = []
        for r, f, at in zip(room, full, self.look):
            half = r / 2.0 / f
            out.append(0.5 if half >= 0.5 else min(max(at, half), 1 - half))
        return tuple(out)

    def _room(self):
        """The area for the picture in cells, or None: no picture, no room,
        or a ``fit`` that does not zoom."""
        _dx, _dy, cw, ch = self.frame_inset()
        if (cw < 1 or ch < 1 or self.fit != "contain" or self.bitmap is None
                or not self.bitmap.w or not self.bitmap.h):
            return None
        return cw, ch

    def zoom_to(self, percent, at=None):
        """Show the picture at ``percent`` of the size at which it fits,
        brought between the ends of ``ZOOMS``. The point in the middle of the
        widget stays there, or the one at the cell ``at`` of the picture's
        area, ``(x, y)`` from its upper left corner, as far as the picture
        reaches. False when nothing changed."""
        room = self._room()
        percent = min(max(percent, self.ZOOMS[0]), self.ZOOMS[-1])
        if room is None or percent == self.zoom:
            return False
        full = self._full(*room)
        look = self._middle(room, full)
        # how far the point that stays is from the middle, in cells
        away = [0.0, 0.0] if at is None else [p + 0.5 - r / 2.0 for p, r in zip(at, room)]
        point = [min(max(m + d / f, 0.0), 1.0) for m, d, f in zip(look, away, full)]
        self.zoom = percent
        self.look = tuple(p - d / f for p, d, f in zip(point, away, self._full(*room)))
        self.look = self._middle(room, self._full(*room))
        return True

    def zoom_step(self, step, at=None):
        """The next of ``ZOOMS`` above (``step`` 1) or below (-1)."""
        if step > 0:
            wanted = [z for z in self.ZOOMS if z > self.zoom][:1]
        else:
            wanted = [z for z in self.ZOOMS if z < self.zoom][-1:]
        return bool(wanted) and self.zoom_to(wanted[0], at)

    def can_pan(self):
        """Is the picture larger than the area it is shown in?"""
        room = self._room()
        # half a cell is lost in rounding, not hidden
        return room is not None and any(f >= r + 0.5 for f, r in zip(self._full(*room), room))

    def pan(self, dx, dy):
        """Look ``dx`` cells further to the right and ``dy`` further down,
        up to the edges of the picture. False when it did not move."""
        if not self.can_pan():
            return False
        room = self._room()
        full = self._full(*room)
        was = self._middle(room, full)
        self.look = tuple(m + d / f for m, d, f in zip(was, (dx, dy), full))
        self.look = self._middle(room, full)
        return any(abs(a - b) > 1e-9 for a, b in zip(was, self.look))

    def picture_at(self, w, h):
        """The bitmap to draw from when the whole picture is ``w`` x ``h``
        pixels large, of which a part may show. It is ``bitmap`` here. A
        subclass whose source has more to give returns that: of a picture
        that was kept small the larger one, of a vector picture one drawn at
        that size. Only its proportions have to be those of ``bitmap``."""
        return self.bitmap.at(w, h, deadline=time.monotonic() + self.draw_seconds)

    def _zoomed(self, fw, fh, x, y, w, h):
        """``w`` x ``h`` pixels from ``x``, ``y`` on of the whole picture at
        ``fw`` x ``fh``. Of a vector picture only these are drawn."""
        got = None
        if isinstance(self.bitmap, Drawing):
            got = self.bitmap.part(fw, fh, x, y, w, h,
                                   deadline=time.monotonic() + self.draw_seconds)
        return got or _part(self.picture_at(fw, fh), fw, fh, x, y, w, h)

    def _covering(self, w, h):
        """``bitmap``, or a vector picture drawn for ``w`` x ``h`` pixels of
        whatever shape: stretched to it, or so that it covers it."""
        src = self.bitmap
        if not isinstance(src, Drawing):
            return src
        if self.fit == "stretch":
            return self.picture_at(w, h)
        scale = max(w / src.w, h / src.h)
        return self.picture_at(max(w, round(src.w * scale)), max(h, round(src.h * scale)))

    def _zoom_key(self):
        return (self.zoom, self.look) if self.fit == "contain" and self.zoom != 100 else None

    # -- geometry ----------------------------------------------------------
    def pixel_size(self):
        """``(w, h)`` in pixels of the area the picture is drawn in."""
        _dx, _dy, cw, ch = self.frame_inset()
        sx, sy = _GRAIN[self.mode]
        return max(0, cw) * sx, max(0, ch) * sy

    def _fitted(self, cw, ch):
        """``(bitmap, ox, oy)``: the current frame at its on-screen pixel
        size and where it sits in the pixel area. Kept per frame until the
        size, fit, alignment, mode or source changes."""
        key = (cw, ch, self.fit, self.align, self.mode, self._version, self.cell_aspect,
               self._zoom_key(), self._detail, self.bitmap.turn)
        if self._fits[0] != key:
            object.__setattr__(self, "_fits", (key, {}))
        got = self._fits[1].get(self.frame_index)
        if got is not None:
            return got
        src = self.bitmap
        sx, sy = _GRAIN[self.mode]
        aw, ah = cw * sx, ch * sy
        # height of one screen pixel over its width
        par = self.cell_aspect * sx / sy
        fit = self.fit
        if fit in ("stretch", "cover"):
            # a cell of cover is as tall as it is wide, of its pixels
            src = self._covering(aw, ah if fit == "stretch" else int(round(ah * par)))
        if fit == "stretch":
            img = src.scaled(aw, ah)
        elif fit == "none":
            img = src.crop(max(0, _place(src.w, aw, self.align)),
                           max(0, _place(src.h, ah, self.align)), aw, ah)
        elif fit == "cover":
            # the largest part of the source with the area's shape
            want = aw / (ah * par)          # source width per source height
            if src.w >= src.h * want:
                kw, kh = max(1, min(src.w, int(round(src.h * want)))), src.h
            else:
                kw, kh = src.w, max(1, min(src.h, int(round(src.w / want))))
            img = src.crop(_place(src.w, kw, self.align),
                           _place(src.h, kh, self.align), kw, kh).scaled(aw, ah)
        elif self.zoom != 100:
            full = self._full(cw, ch)
            fw, fh = max(1, int(round(full[0] * sx))), max(1, int(round(full[1] * sy)))
            u, v = self._middle((cw, ch), full)
            tw, th = min(aw, fw), min(ah, fh)
            img = self._zoomed(fw, fh, max(0, min(fw - tw, int(round(u * fw - tw / 2.0)))),
                               max(0, min(fh - th, int(round(v * fh - th / 2.0)))), tw, th)
        else:                               # contain
            scale = min(aw / src.w, ah * par / src.h)
            tw = max(1, min(aw, int(round(src.w * scale))))
            th = max(1, min(ah, int(round(src.h * scale / par))))
            img = self.picture_at(tw, th).scaled(tw, th)
        got = (img, _place(aw, img.w, self.align), _place(ah, img.h, self.align))
        kept = self._fits[1]
        if (len(kept) + 1) * max(1, img.w * img.h) > self.fit_cache_pixels:
            kept.clear()
        kept[self.frame_index] = got
        return got

    def _pixels(self, cw, ch, back):
        """The pixel area as rows of ``(r, g, b)`` or None (the background
        role shows there). Partly transparent pixels are blended over
        ``back``."""
        img, ox, oy = self._fitted(cw, ch)
        sx, sy = _GRAIN[self.mode]
        aw, ah = cw * sx, ch * sy
        br, bg, bb = back
        blank = [None] * aw
        rows = [blank] * ah
        data, iw = img.data, img.w
        for y in range(img.h):
            if not 0 <= oy + y < ah:
                continue
            line = [None] * aw
            base = y * iw * 4
            for x in range(iw):
                i = base + x * 4
                a = data[i + 3]
                if a == 255:
                    line[ox + x] = (data[i], data[i + 1], data[i + 2])
                elif a:
                    k = 255 - a
                    line[ox + x] = ((data[i] * a + br * k + 127) // 255,
                                    (data[i + 1] * a + bg * k + 127) // 255,
                                    (data[i + 2] * a + bb * k + 127) // 255)
            rows[oy + y] = line
        return rows

    def _cell_rows(self, cw, ch, t, plain):
        """The ``ch`` rows of ``(glyph, fg, bg)`` cells; a None colour is
        the background role."""
        try:
            back = hex_to_rgb(t.get(self.bg, self.bg))
        except (ValueError, TypeError, AttributeError):
            back = (0, 0, 0)
        key = (cw, ch, self.fit, self.align, self.mode, self._version,
               self.cell_aspect, self.frame_index, back, plain, self.threshold,
               self._zoom_key(), self._detail, self.bitmap.turn)
        if self._cells is not None and self._cells[0] == key:
            return self._cells[1]
        rows = None
        kernel = getattr(_core, "image_cells", None)
        if kernel is not None:
            img, ox, oy = self._fitted(cw, ch)
            # None: arguments the kernel does not take; the code below runs
            rows = kernel(img.data, img.w, img.h, ox, oy, cw, ch,
                          self.mode, bool(plain), back, self.threshold)
        if rows is None:
            rows = self._cell_rows_py(cw, ch, back, plain)
        object.__setattr__(self, "_cells", (key, rows))
        return rows

    def _cell_rows_py(self, cw, ch, back, plain):
        """The rows of ``_cell_rows`` worked out here: the reference for the
        kernel ``image_cells`` of the accelerator."""
        px = self._pixels(cw, ch, back)
        sx, sy = _GRAIN[self.mode]
        if plain:
            build = self._plain_cell
        else:
            build = {"half": self._half_cell, "quad": self._quad_cell,
                     "braille": self._braille_cell}[self.mode]
        rows = []
        for r in range(ch):
            block = px[r * sy:(r + 1) * sy]
            rows.append([build([line[c * sx:(c + 1) * sx] for line in block], back)
                         for c in range(cw)])
        return rows

    # one cell from its block of pixels: block[row][column]
    @staticmethod
    def _half_cell(block, back):
        top, low = block[0][0], block[1][0]
        if top == low:
            return " ", None, top and _hex(top)
        return "▀", top and _hex(top), low and _hex(low)

    @staticmethod
    def _quad_cell(block, back):
        px = (block[0][0], block[0][1], block[1][0], block[1][1])
        if px[0] == px[1] == px[2] == px[3]:
            return " ", None, px[0] and _hex(px[0])
        at = [p or back for p in px]        # where each one is, as a colour

        def far(a, b):
            return sum((u - v) ** 2 for u, v in zip(a, b))

        # the two most different pixels lead the two groups
        _d, i, j = max((far(at[i], at[j]), -i, -j) for i in range(4) for j in range(i + 1, 4))
        i, j = -i, -j
        group = [0 if far(at[k], at[i]) <= far(at[k], at[j]) else 1 for k in range(4)]
        if group[0]:                        # the upper left pixel is in the glyph
            group = [1 - g for g in group]
        mask = sum(1 << k for k in range(4) if group[k] == 0)
        sides = []
        for g in (0, 1):
            members = [px[k] for k in range(4) if group[k] == g]
            real = [m for m in members if m is not None]
            # a group of only transparent pixels is the role itself
            sides.append(_hex(_mean(real)) if len(real) == len(members) and real
                         else (_hex(_mean([m or back for m in members])) if real else None))
        return _QUAD[mask], sides[0], sides[1]

    def _braille_cell(self, block, back):
        bits, lit = 0, []
        for r in range(4):
            for c in range(2):
                p = block[r][c]
                if p is not None and _luma(p) >= self.threshold:
                    bits |= _DOT[r][c]
                    lit.append(p)
        if not bits:
            return " ", None, None
        return chr(0x2800 + bits), _hex(_mean(lit)), None

    @staticmethod
    def _plain_cell(block, back):
        seen = [p for line in block for p in line if p is not None]
        if not seen:
            return " ", None, None
        lum = sum(_luma(p) for p in seen) // len(seen)
        return _RAMP[lum * (len(_RAMP) - 1) // 255], None, None

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        if self.frame != "none":
            self.draw_frame(scr, self.title, bg=self.bg)
        dx, dy, cw, ch = self.frame_inset()
        if cw < 1 or ch < 1:
            return
        x0, y0, bg = self.x + dx, self.y + dy, self.bg
        if self.bitmap is None or not self.bitmap.w or not self.bitmap.h:
            scr.fill(x0, y0, cw, ch, " ", "text", bg)
            if self.error:
                # .error may quote bytes of a hostile file: never raw
                scr.text(x0, y0, "[image: %s]" % _no_controls(self.error),
                         "textDim", bg, clip=cw, ellipsis=True)
            return
        self._step()
        if self._draw_pixels(scr, x0, y0, cw, ch, app):
            self._tell(app)
            return
        rows = self._cell_rows(cw, ch, t, bool(getattr(scr, "plain", False)))
        self._tell(app)
        cells = getattr(scr, "cells", None)
        if cells is None:                   # a screen-like without Screen.cells
            put = scr.put
            for r, row in enumerate(rows):
                yy = y0 + r
                for c, (glyph, fg, back) in enumerate(row):
                    put(x0 + c, yy, glyph, fg or ("text" if glyph == " " else bg), back or bg)
            return
        # One Screen.cells call a row, from per-row glyph and colour lists
        # (the None colours resolved), kept until the rows or bg change.
        drawn = getattr(self, "_drawn", None)
        if drawn is None or drawn[0] is not rows or drawn[1] != bg:
            lists = []
            for row in rows:
                lists.append(([g for g, _f, _b in row],
                              [f or ("text" if g == " " else bg) for g, f, _b in row],
                              [b or bg for _g, _f, b in row]))
            drawn = (rows, bg, lists)
            object.__setattr__(self, "_drawn", drawn)
        for r, (glyphs, fgs, bgs) in enumerate(drawn[2]):
            cells(x0, y0 + r, glyphs, fgs, bgs)

    def _tell(self, app):
        """A vector picture that could not be drawn since its helper process
        only starts is drawn in another frame, when that is there."""
        if isinstance(self.bitmap, Drawing) and hasattr(app, "post"):
            self.bitmap.tell(app)

    # -- terminal-drawn pictures -------------------------------------------
    def _cell_pixels(self):
        """Width and height in pixels of a character cell of the terminal."""
        if "cell_px" in self.__dict__:
            return self.cell_px
        # nobody chose the size of a cell: what the terminal answered, else,
        # when nobody chose sixel either, what the tty says
        known = termgfx.found()
        known = known.cell_pixels if known is not None else None
        if known is None and self.protocol == "auto":
            from .termsize import cell_pixels
            known = cell_pixels()
        return known or self.cell_px

    def _draw_pixels(self, scr, x0, y0, cw, ch, app=None):
        """Hand the picture to the terminal when a pixel protocol is asked
        for and can be used now. True when it did."""
        proto = self.protocol
        if proto == "auto":
            ask = getattr(app, "graphics_protocol", None)
            proto = ask() if callable(ask) else termgfx.auto_protocol()
        if (proto not in ("kitty", "sixel") or getattr(scr, "plain", False)
                or not getattr(scr, "graphics_enabled", False)
                or not hasattr(scr, "graphic")):
            return False
        src, aspect = self.bitmap, self.cell_aspect
        crop = view = None
        drawn = isinstance(src, Drawing)

        def cover(src):
            """What ``fit="cover"`` shows of ``src``."""
            want = cw / (ch * aspect)           # source width per height
            if src.w >= src.h * want:
                kw, kh = max(1, min(src.w, int(round(src.h * want)))), src.h
            else:
                kw, kh = src.w, max(1, min(src.h, int(round(src.w / want))))
            return _place(src.w, kw, self.align), _place(src.h, kh, self.align), kw, kh

        if self.fit in ("stretch", "cover"):
            bx, by, bc, br = 0, 0, cw, ch
            if self.fit == "cover":
                crop = cover(src)
        else:
            scale = min(cw / src.w, ch * aspect / src.h)
            bc = max(1, min(cw, int(round(src.w * scale))))
            br = max(1, min(ch, int(round(src.h * scale / aspect))))
            if self.fit == "contain" and self.zoom != 100:
                full = self._full(cw, ch)
                fc, fr = max(1, int(round(full[0]))), max(1, int(round(full[1])))
                bc, br = min(cw, fc), min(ch, fr)
                if (bc, br) != (fc, fr):
                    # a part shows: cut on cells, which the terminal can place
                    u, v = self._middle((cw, ch), full)
                    view = (fc, fr, max(0, min(fc - bc, int(round(u * fc - bc / 2.0)))),
                            max(0, min(fr - br, int(round(v * fr - br / 2.0)))))
            bx, by = _place(cw, bc, self.align), _place(ch, br, self.align)
        scr.fill(x0, y0, cw, ch, " ", "text", self.bg)
        key = (id(self), self._version, self.frame_index, self.fit, self.align, proto)
        if view is not None or drawn:
            key += (view, bc, br, self._detail, src.turn)

        def anew(pw, ph):
            """A vector picture drawn for ``pw`` x ``ph`` pixels."""
            if self.fit not in ("stretch", "cover"):
                return self.picture_at(pw, ph)
            src = self._covering(pw, ph)
            return src if crop is None else src.crop(*cover(src))

        def part(pw, ph):
            """What shows, at ``pw`` x ``ph`` pixels."""
            fw, fh = (max(n, int(round(all_ * n / float(shown)))) for n, all_, shown in
                      ((pw, view[0], bc), (ph, view[1], br)))
            return self._zoomed(fw, fh, min(fw - pw, int(round(view[2] * pw / float(bc)))),
                                min(fh - ph, int(round(view[3] * ph / float(br)))), pw, ph)

        if view is not None or drawn or proto == "sixel":
            pw, ph = self._cell_pixels()
            pw, ph = bc * pw, br * ph
        if proto == "kitty":
            gid = self._gids.get(key)
            if gid is None:
                self._gids.clear()                  # one picture at a time
                gid = self._gids[key] = termgfx.new_id()
            limit = self.max_upload * (2 if drawn else 1)

            # The crop and the scaling down are made only when the picture
            # is uploaded, not on every frame it stays on the screen.
            def draw(first, gid=gid, src=src, crop=crop, bc=bc, br=br, limit=limit):
                if not first:
                    return termgfx.kitty_place(gid, bc, br)
                if view is not None or drawn:
                    over = max(1.0, max(pw, ph) / float(limit))
                    src = (anew if view is None else part)(max(1, int(pw / over)),
                                                           max(1, int(ph / over)))
                    self._tell(app)
                elif crop is not None:
                    src = src.crop(*crop)
                longest = max(src.w, src.h)
                if longest > limit:
                    src = src.scaled(max(1, src.w * limit // longest),
                                     max(1, src.h * limit // longest))
                return termgfx.kitty_upload(gid, src) + termgfx.kitty_place(gid, bc, br)

            scr.graphic(key, x0 + bx, y0 + by, bc, br, draw,
                        erase=termgfx.kitty_unplace(gid),
                        forget=termgfx.kitty_delete(gid))
        else:
            if pw * ph > SIXEL_PIXELS:
                over = (pw * ph / SIXEL_PIXELS) ** 0.5
                pw, ph = max(1, int(pw / over)), max(1, int(ph / over))
            skey = key + (pw, ph, self._detail)
            if self._sixel[0] != skey:
                grain = termgfx.sixel_grain(pw, ph, self.animate and len(self.frames) > 1)
                pw, ph = max(1, pw // grain), max(1, ph // grain)
                if view is not None:
                    src = part(pw, ph)
                elif drawn:
                    src = anew(pw, ph).scaled(pw, ph)
                elif crop is not None:
                    src = src.crop(*crop).scaled(pw, ph)
                elif self.fit == "stretch":
                    src = src.scaled(pw, ph)
                else:
                    src = self.picture_at(pw, ph).scaled(pw, ph)
                object.__setattr__(self, "_sixel", (skey, termgfx.sixel(src, grain=grain)))
            text = self._sixel[1]
            scr.graphic(skey, x0 + bx, y0 + by, bc, br, lambda first: text,
                        volatile=True)
        return True
