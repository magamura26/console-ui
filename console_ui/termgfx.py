"""
termgfx.py — pictures the terminal draws itself: the kitty graphics protocol
and sixel.

This module makes the escape strings for ``Screen.graphic``. Images and
transparent window edges share the same placement and cleanup machinery.

kitty
    The picture is sent once as PNG (``kitty_upload``) under an id and then
    placed in a box of cells (``kitty_place``); the terminal scales it.
    Moving it only needs the placement again. Supported by kitty, WezTerm
    and Ghostty, among others.

sixel
    The picture is sent as pixels every time (``sixel``), quantised to a
    fixed 6 x 7 x 6 colour cube (252 colours, no dithering). The terminal
    does not scale, so the caller must size the picture in pixels, which
    needs the size of a character cell in pixels: a guess, unless the
    application knows it. Supported by xterm (``-ti vt340``), foot, WezTerm,
    Windows Terminal 1.22 and later, and others.

Nothing here asks the terminal what it supports. ``auto_protocol`` reads the
environment and only ever answers ``"kitty"`` or ``"cells"``; sixel has to be
chosen by the application.
"""
import os
import re

from . import _accel, _lazy

__all__ = ["kitty_upload", "kitty_place", "kitty_unplace", "kitty_delete",
           "sixel", "auto_protocol", "new_id"]

#: The compiled accelerator or None (see _accel). Its ``sixel`` gives the
#: string the code below gives. It is found by name: an accelerator
#: without it (an older wheel of the same ``CORE_ABI``) loads and this
#: module does the work.
_core = _accel.core

_ESC = "\x1b"
_ST = "\x1b\\"
_ids = [0]


def new_id():
    """A fresh image id for the kitty protocol (1 .. 16 million, wrapping)."""
    _ids[0] = _ids[0] % 0xFFFFFF + 1
    return _ids[0]


# --------------------------------------------------------------------------- #
# kitty
# --------------------------------------------------------------------------- #
def kitty_upload(gid, bitmap):
    """Send ``bitmap`` to the terminal as image ``gid`` without showing it:
    PNG, base64, in chunks of at most 4096 characters."""
    import base64
    from .imagefmt import encode_png
    data = base64.b64encode(encode_png(bitmap, 1)).decode("ascii")
    chunks = [data[i:i + 4096] for i in range(0, len(data), 4096)] or [""]
    out = []
    for n, chunk in enumerate(chunks):
        more = 1 if n < len(chunks) - 1 else 0
        head = ("a=t,f=100,i=%d,q=2,m=%d" % (gid, more)) if n == 0 else ("m=%d" % more)
        out.append("%s_G%s;%s%s" % (_ESC, head, chunk, _ST))
    return "".join(out)


def kitty_place(gid, cols, rows):
    """Show image ``gid`` at the cursor, scaled into ``cols`` x ``rows``
    cells, without moving the cursor."""
    return "%s_Ga=p,i=%d,c=%d,r=%d,C=1,q=2%s" % (_ESC, gid, cols, rows, _ST)


def kitty_side(screen, key, gid, x, y, rows, right, rgb):
    """Scale a transparent eight-pixel strip into one column. Only its
    outside eighth carries ink. The original glyph stays selectable."""
    def draw(first):
        upload = ""
        if first:
            from .imagefmt import Bitmap
            ink = bytes((*rgb, 255))
            clear = bytes(7 * 4)
            upload = kitty_upload(gid, Bitmap(8, 1, clear + ink if right else ink + clear))
        return upload + kitty_place(gid, 1, rows)

    screen.graphic(key, x, y, 1, rows, draw, kitty_unplace(gid), kitty_delete(gid))


def kitty_unplace(gid):
    """Take image ``gid`` off the screen but keep its data in the terminal."""
    return "%s_Ga=d,d=i,i=%d,q=2%s" % (_ESC, gid, _ST)


def kitty_delete(gid):
    """Take image ``gid`` off the screen and free its data."""
    return "%s_Ga=d,d=I,i=%d,q=2%s" % (_ESC, gid, _ST)


# --------------------------------------------------------------------------- #
# sixel
# --------------------------------------------------------------------------- #
_LEVELS = (6, 7, 6)                             # red, green, blue steps
_TO_RED = bytes(int(round(v * 5 / 255.0)) * 42 for v in range(256))
_TO_GREEN = bytes(int(round(v * 6 / 255.0)) * 6 for v in range(256))
_TO_BLUE = bytes(int(round(v * 5 / 255.0)) for v in range(256))
_OPAQUE = bytes(255 if v < 128 else 0 for v in range(256))   # 255 marks "no pixel"
_RUN = re.compile(r"(.)\1{3,}", re.S)


def _colour_percent(index):
    r, rest = divmod(index, 42)
    g, b = divmod(rest, 6)
    return (int(round(r * 100 / 5.0)), int(round(g * 100 / 6.0)),
            int(round(b * 100 / 5.0)))


def _run(m):
    return "!%d%s" % (len(m.group(0)), m.group(1))


def sixel(bitmap):
    """``bitmap`` as a sixel string, pixel for pixel, to be written at the
    cursor. Colours are rounded to a 6 x 7 x 6 cube; pixels less than half
    opaque are not drawn, so whatever is under them stays."""
    w, h = bitmap.w, bitmap.h
    if not w or not h:
        return ""
    d = bitmap.data
    kernel = getattr(_core, "sixel", None)
    if kernel is not None:
        out = kernel(d, w, h)
        if out is not None:          # None: left to the code below
            return out
    n = w * h
    # palette index per pixel, by adding the three channels' shares as one
    # big number (no byte can overflow: the largest index is 251) ...
    index = (int.from_bytes(d[0::4].translate(_TO_RED), "big")
             + int.from_bytes(d[1::4].translate(_TO_GREEN), "big")
             + int.from_bytes(d[2::4].translate(_TO_BLUE), "big"))
    # ... and 255 where the pixel is transparent
    index |= int.from_bytes(d[3::4].translate(_OPAQUE), "big")
    index = index.to_bytes(n, "big")
    used = sorted(set(index) - {255})
    out = ["%sP0;1;0q\"1;1;%d;%d" % (_ESC, w, h)]
    out.extend("#%d;2;%d;%d;%d" % ((c,) + _colour_percent(c)) for c in used)
    base = int.from_bytes(b"\x3f" * w, "big")   # 63: the sixel for "no dots"
    for y0 in range(0, h, 6):
        rows = [index[(y0 + k) * w:(y0 + k + 1) * w] for k in range(min(6, h - y0))]
        colours = sorted(set(b"".join(rows)) - {255})
        lines = []
        for c in colours:
            acc = base
            for k, row in enumerate(rows):
                # this colour's pixels in row k, each worth bit k
                table = bytes(c) + bytes([1 << k]) + bytes(255 - c)
                acc += int.from_bytes(row.translate(table), "big")
            text = acc.to_bytes(w, "big").decode("ascii")
            lines.append("#%d%s" % (c, _RUN.sub(_run, text)))
        out.append("$".join(lines) + "-")
    out.append(_ST)
    return "".join(out)


# --------------------------------------------------------------------------- #
def auto_protocol(env=None):
    """``"kitty"`` when the environment names a terminal known for the kitty
    graphics protocol, else ``"cells"``. Never ``"sixel"``: nothing in the
    environment says a terminal has it."""
    env = os.environ if env is None else env
    term = (env.get("TERM") or "").lower()
    program = (env.get("TERM_PROGRAM") or "").lower()
    if env.get("KITTY_WINDOW_ID") or "kitty" in term or "ghostty" in term \
            or program in ("wezterm", "ghostty"):
        return "kitty"
    return "cells"


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"base64": ("base64", None), "encode_png": ("console_ui.imagefmt", "encode_png")})
