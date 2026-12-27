"""
widgets_image.py — ``Image``: a picture in the terminal.

Built like the other widget modules: subclasses ``Widget``, measures
nothing in pixels it cannot show, paints inside its own rect, imports no
``app``. Decoding and scaling live in ``console_ui.imagefmt`` (standard
library only: PNG, GIF, BMP, binary PGM/PPM).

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
from .imagefmt import ImageError, load_frames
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

    ``cell_aspect`` (class attribute, 2.0) is the height of a character
    cell over its width; change it if pictures look squashed in your font.
    ``threshold`` (128) is the brightness from which a braille dot is set.

    ``protocol`` picks who draws the pixels. ``"cells"`` (the default) is
    everything above and works in any terminal. ``"kitty"`` and ``"sixel"``
    hand the picture to the terminal, which shows it at full resolution
    over the widget's cells (``console_ui.termgfx``); ``"auto"`` uses kitty
    where the environment names a terminal known for it and cells
    elsewhere. With a pixel protocol ``mode`` is not used, ``fit="none"``
    behaves as ``contain``, and the widget falls back to cells while a
    dialog, menu, tooltip or toast is up (the terminal would draw the
    picture over it) and under ``CONUI_PLAIN``. Sixel needs the size of a
    character cell in pixels, ``cell_px`` (class attribute, ``(10, 20)``):
    set it to your terminal's. For kitty a picture larger than
    ``max_upload`` (1024) pixels on a side is scaled down before it is sent.
    """

    kind = "image"
    stretch = "both"
    cell_aspect = 2.0
    cell_px = (10, 20)
    max_upload = 1024
    threshold = 128
    clock = staticmethod(time.monotonic)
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
        ("source", "str", None, "Path of a PNG / GIF / BMP / PGM / PPM file."),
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
        key = (cw, ch, self.fit, self.align, self.mode, self._version, self.cell_aspect)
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
        else:                               # contain
            scale = min(aw / src.w, ah * par / src.h)
            tw = max(1, min(aw, int(round(src.w * scale))))
            th = max(1, min(ah, int(round(src.h * scale / par))))
            img = src.scaled(tw, th)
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
               self.cell_aspect, self.frame_index, back, plain, self.threshold)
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
        if self._draw_pixels(scr, x0, y0, cw, ch):
            return
        rows = self._cell_rows(cw, ch, t, bool(getattr(scr, "plain", False)))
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

    # -- terminal-drawn pictures -------------------------------------------
    def _draw_pixels(self, scr, x0, y0, cw, ch):
        """Hand the picture to the terminal when a pixel protocol is asked
        for and can be used now. True when it did."""
        proto = self.protocol
        if proto == "auto":
            proto = termgfx.auto_protocol()
        if (proto not in ("kitty", "sixel") or getattr(scr, "plain", False)
                or not getattr(scr, "graphics_enabled", False)
                or not hasattr(scr, "graphic")):
            return False
        src, aspect = self.bitmap, self.cell_aspect
        crop = None
        if self.fit in ("stretch", "cover"):
            bx, by, bc, br = 0, 0, cw, ch
            if self.fit == "cover":
                want = cw / (ch * aspect)           # source width per height
                if src.w >= src.h * want:
                    kw, kh = max(1, min(src.w, int(round(src.h * want)))), src.h
                else:
                    kw, kh = src.w, max(1, min(src.h, int(round(src.w / want))))
                crop = (_place(src.w, kw, self.align), _place(src.h, kh, self.align), kw, kh)
        else:
            scale = min(cw / src.w, ch * aspect / src.h)
            bc = max(1, min(cw, int(round(src.w * scale))))
            br = max(1, min(ch, int(round(src.h * scale / aspect))))
            bx, by = _place(cw, bc, self.align), _place(ch, br, self.align)
        scr.fill(x0, y0, cw, ch, " ", "text", self.bg)
        key = (id(self), self._version, self.frame_index, self.fit, self.align, proto)
        if proto == "kitty":
            gid = self._gids.get(key)
            if gid is None:
                self._gids.clear()                  # one picture at a time
                gid = self._gids[key] = termgfx.new_id()
            limit = self.max_upload

            # The crop and the scaling down are made only when the picture
            # is uploaded, not on every frame it stays on the screen.
            def draw(first, gid=gid, src=src, crop=crop, bc=bc, br=br, limit=limit):
                if not first:
                    return termgfx.kitty_place(gid, bc, br)
                if crop is not None:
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
            pw, ph = bc * self.cell_px[0], br * self.cell_px[1]
            skey = key + (pw, ph)
            if self._sixel[0] != skey:
                if crop is not None:
                    src = src.crop(*crop)
                object.__setattr__(self, "_sixel",
                                   (skey, termgfx.sixel(src.scaled(pw, ph))))
            text = self._sixel[1]
            scr.graphic(skey, x0 + bx, y0 + by, bc, br, lambda first: text,
                        volatile=True)
        return True
