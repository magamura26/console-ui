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
    The picture is sent as pixels every time (``sixel``), with a palette of
    its own: its colours where the terminal has room for them, else the
    median cut of them, dithered. The terminal
    does not scale, so the caller must size the picture in pixels, which
    needs the size of a character cell in pixels: a guess, unless the
    application knows it. Supported by xterm (``-ti vt340``), foot, WezTerm,
    Windows Terminal 1.22 and later, and others.

Who can draw is found out once in a process: ``App.run`` asks the terminal
before its first frame (``TtyTransport.ask_graphics``), ``read_answers`` makes
a ``Found`` of what it said, and ``found()`` tells it from then on. A program
that was told by whoever started it says so with ``tell`` before the app
runs, and nothing is asked. ``CONUI_GRAPHICS`` (``sixel``, ``kitty`` or
``cells``) wins over both. ``App.graphics_found`` and
``App.graphics_protocol`` put the three together.

``auto_protocol`` only reads the environment. It decides where no terminal can
be asked: a transport that is no terminal, or the msvcrt keyboard backend.
"""
import os
import re
from collections import namedtuple

from . import _accel, _lazy

__all__ = ["kitty_upload", "kitty_place", "kitty_unplace", "kitty_delete",
           "sixel", "auto_protocol", "chosen", "new_id",
           "Found", "found", "tell", "read_answers", "parse_engine", "only"]

#: The compiled accelerator or None (see _accel). Its ``sixel_palette`` gives
#: the string the code below gives. It is found by name: an accelerator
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
#: Fewest and most colours of a palette. A terminal may have more registers,
#: but a dithered picture gains nothing from them and gets longer.
SIXEL_PALETTE = (16, 1024)
#: Most pixels that are counted and dithered, with the kernel and without it.
#: ``sixel_grain`` makes squares of the pixels of a larger picture.
SIXEL_WORK = (4_000_000, 262_144)
#: The colours of a picture that has more of them are counted in cubes, which
#: grow until there are no more of these.
_BUCKETS = 32768
#: How much a distance in red, green and blue counts when a box is cut.
_WEIGHT = (3, 4, 2)
# Sixel counts colours in percent: the percent of a byte, and the byte a
# terminal makes of a percent.
_PERCENT = bytes((v * 200 + 255) // 510 for v in range(256))
_SHOWN = bytes((p * 255 + 50) // 100 for p in range(101))
_RUN = re.compile(r"(.)\1*", re.S)
# The fixed cube of 6 x 7 x 6 colours this module used before. Nothing here
# needs it; the names stay for whoever imported them.
_LEVELS = (6, 7, 6)                             # red, green, blue steps
_TO_RED = bytes(int(round(v * 5 / 255.0)) * 42 for v in range(256))
_TO_GREEN = bytes(int(round(v * 6 / 255.0)) * 6 for v in range(256))
_TO_BLUE = bytes(int(round(v * 5 / 255.0)) for v in range(256))
_OPAQUE = bytes(255 if v < 128 else 0 for v in range(256))


def _colour_percent(index):
    r, rest = divmod(index, 42)
    g, b = divmod(rest, 6)
    return (int(round(r * 100 / 5.0)), int(round(g * 100 / 6.0)),
            int(round(b * 100 / 5.0)))


def _run(m):
    return "!%d%s" % (len(m.group(0)), m.group(1))


def _measure(box):
    """``(worth, axis)`` of cutting a box: its longest side times the pixels
    in it, and which side that is. Worth nothing: a box of one colour."""
    best = axis = 0
    for k in range(3):
        side = [e[k] for e in box]
        side = (max(side) - min(side)) * _WEIGHT[k]
        if side > best:
            best, axis = side, k
    return best * sum([e[3] for e in box]), axis


def _palette(pixels, colours):
    """Median cut: ``(palette, nodes, shift)`` for the pixels, a sequence of
    ``(r, g, b)`` with None for no pixel.

    ``palette`` has at most ``colours`` colours in percent, the means of the
    boxes the colours were cut into. The box worth most is cut, of equal ones
    the first, at the median of its longest side. ``nodes`` leads from a
    colour to its number: ``(axis, limit, low, high)`` goes on with node
    ``low`` for a channel up to ``limit``, else with ``high``; a number is
    the end. It does not look at the last ``shift`` bits of a channel."""
    from collections import Counter
    from heapq import heappop, heappush
    counted = Counter(pixels)
    counted.pop(None, None)
    # red, green, blue; pixels; the sums of their channels
    entries = [(r, g, b, n, r * n, g * n, b * n) for (r, g, b), n in counted.items()]
    shift = 0
    while len(entries) > _BUCKETS:
        shift += 1
        merged = {}
        for r, g, b, n, sr, sg, sb in entries:
            key = r >> 1, g >> 1, b >> 1
            e = merged.get(key)
            if e is None:
                merged[key] = [n, sr, sg, sb]
            else:
                e[0] += n
                e[1] += sr
                e[2] += sg
                e[3] += sb
        entries = [key + tuple(e) for key, e in merged.items()]
    nodes, boxes, heap, leaves = [None], {0: entries}, [], 1
    worth, axis = _measure(entries)
    if worth:
        heap.append((-worth, 0, axis))
    while leaves < colours and heap:
        _worth, at, axis = heappop(heap)
        box, counts, seen = boxes.pop(at), {}, 0
        for e in box:
            counts[e[axis]] = counts.get(e[axis], 0) + e[3]
        total = sum(counts.values())
        for cut in sorted(counts)[:-1]:
            seen += counts[cut]
            if 2 * seen >= total:
                break
        nodes[at] = axis, ((cut + 1) << shift) - 1, len(nodes), len(nodes) + 1
        for part in ([e for e in box if e[axis] <= cut], [e for e in box if e[axis] > cut]):
            worth, axis2 = _measure(part)
            if worth:
                heappush(heap, (-worth, len(nodes), axis2))
            boxes[len(nodes)] = part
            nodes.append(None)
        leaves += 1
    number = {}
    for at in sorted(boxes):
        n = sum([e[3] for e in boxes[at]])
        colour = tuple([_PERCENT[(2 * sum([e[k] for e in boxes[at]]) + n) // (2 * n)]
                        for k in (4, 5, 6)])
        nodes[at] = number.setdefault(colour, len(number))
    return list(number), nodes, shift


def _dither(pixels, w, palette, nodes, shift):
    """The number of a colour for each pixel, a list of rows, with the error
    of each spread over its neighbours as Floyd and Steinberg do: 7/16 to the
    right, 3/16, 5/16 and 1/16 to the three below, row by row from the left."""
    shown = [tuple([_SHOWN[p] for p in colour]) for colour in palette]
    known, out = {}, []
    look = known.get
    # Sixteenths for the pixels below, at x + 1. A pixel writes one of the
    # three: the other two wait in (r1, g1, b1) and (r0, g0, b0).
    br = bg = bb = [0] * (w + 1)
    for start in range(0, len(pixels), w):
        ar, ag, ab = br, bg, bb
        br, bg, bb = [0] * (w + 1), [0] * (w + 1), [0] * (w + 1)
        fr = fg = fb = r1 = g1 = b1 = r0 = g0 = b0 = x = 0
        row = []
        for pixel in pixels[start:start + w]:
            if pixel is None:
                row.append(None)
                br[x], bg[x], bb[x] = r1, g1, b1
                r1, g1, b1 = r0, g0, b0
                fr = fg = fb = r0 = g0 = b0 = 0
                x += 1
                continue
            r, g, b = pixel
            x += 1
            r += (ar[x] + fr + 8) >> 4
            g += (ag[x] + fg + 8) >> 4
            b += (ab[x] + fb + 8) >> 4
            r = 0 if r < 0 else 255 if r > 255 else r
            g = 0 if g < 0 else 255 if g > 255 else g
            b = 0 if b < 0 else 255 if b > 255 else b
            key = r >> shift << 16 | g >> shift << 8 | b >> shift
            c = look(key)
            if c is None:
                c = nodes[0]
                while type(c) is tuple:
                    c = nodes[c[2] if (r, g, b)[c[0]] <= c[1] else c[3]]
                known[key] = c
            row.append(c)
            sr, sg, sb = shown[c]
            r -= sr
            g -= sg
            b -= sb
            fr, fg, fb = 7 * r, 7 * g, 7 * b
            br[x - 1], bg[x - 1], bb[x - 1] = r1 + 3 * r, g1 + 3 * g, b1 + 3 * b
            r1, g1, b1 = r0 + 5 * r, g0 + 5 * g, b0 + 5 * b
            r0, g0, b0 = r, g, b
        br[x], bg[x], bb[x] = r1, g1, b1
        out.append(row)
    return out


def sixel_grain(w, h, moving=False):
    """The side of the squares a sixel picture of ``w`` x ``h`` pixels is to
    be made of, so that the work stays within ``SIXEL_WORK``: 1 for most, and
    more for a large picture, in pure Python from about 600 x 440 pixels on.
    ``moving`` is for a picture of an animation, which is encoded while it
    plays: an eighth of the pixels."""
    limit = SIXEL_WORK[getattr(_core, "sixel_palette", None) is None]
    if moving:
        limit //= 8
    grain = 1
    while (w // grain) * (h // grain) > limit:
        grain += 1
    return grain


def sixel(bitmap, colours=None, grain=1):
    """``bitmap`` as a sixel string, to be written at the cursor, each pixel
    as a square of ``grain`` x ``grain``.

    A picture with at most ``colours`` colours (what ``found()`` says, else
    ``SIXEL_COLOURS``; brought into ``SIXEL_PALETTE``) keeps them, as exactly
    as sixel can say them: in percent. Another one gets a palette of its own
    by median cut and is dithered (Floyd-Steinberg). Pixels less than half
    opaque are not drawn, so whatever is under them stays."""
    w, h = bitmap.w, bitmap.h
    if not w or not h:
        return ""
    if colours is None:
        known = found()
        colours = known and known.sixel_colours or SIXEL_COLOURS
    colours = max(SIXEL_PALETTE[0], min(SIXEL_PALETTE[1], colours))
    d = bitmap.data
    kernel = getattr(_core, "sixel_palette", None)
    if kernel is not None:
        out = kernel(d, w, h, colours, grain)
        if out is not None:          # None: left to the code below
            return out
    alpha = d[3::4]
    clear = min(alpha) < 128

    def pixels(d):
        px = list(zip(d[0::4], d[1::4], d[2::4]))
        return [p if a > 127 else None for p, a in zip(px, alpha)] if clear else px

    percent = pixels(d.translate(_PERCENT))
    palette = set(percent) - {None}
    if len(palette) <= colours:
        palette = sorted(palette)
        number = {colour: i for i, colour in enumerate(palette)}
        rows = list(map(number.get, percent))
        rows = [rows[at:at + w] for at in range(0, w * h, w)]
    else:
        px = pixels(d)
        palette, nodes, shift = _palette(px, colours)
        rows = _dither(px, w, palette, nodes, shift)

    def run(m):
        n = len(m.group(0)) * grain
        return "!%d%s" % (n, m.group(1)) if n > 3 else m.group(1) * n

    full = h * grain
    out = ["%sP0;1;0q\"1;1;%d;%d" % (_ESC, w * grain, full)]
    out.extend("#%d;2;%d;%d;%d" % ((i,) + colour) for i, colour in enumerate(palette))
    blank = b"\x3f" * w                         # 63: the sixel for "no dots"
    for y0 in range(0, full, 6):
        end = min(full, y0 + 6)
        lines = {}                              # number of a colour -> its dots
        for y in range(y0 // grain, (end - 1) // grain + 1):
            # the rows of the band that show this row of the picture
            bits = sum(1 << (k - y0) for k in range(y0, end) if k // grain == y)
            for x, c in enumerate(rows[y]):
                if c is not None:
                    try:
                        lines[c][x] += bits
                    except KeyError:
                        lines[c] = line = bytearray(blank)
                        line[x] += bits
        out.append("$".join(["#%d%s" % (c, _RUN.sub(run, lines[c].decode("ascii")))
                             for c in sorted(lines)]) + "-")
    out.append(_ST)
    return "".join(out)


# --------------------------------------------------------------------------- #
# what the terminal can do
# --------------------------------------------------------------------------- #
#: Colours of a sixel picture where the terminal did not tell.
SIXEL_COLOURS = 256
#: What an answer is brought into: a colour count, the width and the height of
#: a cell in pixels.
COLOURS_RANGE = (2, 65536)
CELL_RANGE = ((2, 128), (4, 256))

Found = namedtuple("Found", "engines sixel_colours cell_pixels")
Found.__doc__ = """What can draw a picture on this terminal.

``engines``        a tuple, the best first: ``"kitty"`` and ``"sixel"`` where
                   the terminal has them, and always ``"cells"`` at the end
``sixel_colours``  how many colours a sixel picture may have, or None without
                   sixel
``cell_pixels``    ``(width, height)`` of a character cell in pixels, or None
                   where the terminal did not tell"""

_found = [None]


def found():
    """The ``Found`` of this process, or None while nothing is known."""
    return _found[0]


def tell(result):
    """Set what ``found()`` says. Before ``App.run`` it takes the place of the
    questions to the terminal. None forgets it."""
    _found[0] = result


def _number(text, limits):
    """``text`` as a number within ``limits``, or None when it is none: ASCII
    digits only, and at most 9 of them behind leading zeros."""
    if not re.match(r"[0-9]+\Z", text):
        return None
    text = text.lstrip("0") or "0"
    return max(limits[0], min(limits[1], int(text[:10])))


def read_answers(answers, attributes, sixel=False):
    """The ``Found`` for what a terminal said: ``answers`` as
    ``keyboard.terminal_answers()`` gives them, ``attributes`` the numbers of
    its device attributes or None. Pure; what does not parse was not said.
    ``sixel=True`` counts sixel as there whatever the attributes say."""
    engines = []
    m = re.match(r"([^;]*);OK\Z", answers.get("kitty", ""))
    if m and "i=31" in m.group(1).split(","):
        engines.append("kitty")
    colours = None
    if sixel or 4 in (attributes or ()):
        engines.append("sixel")
        parts = answers.get("sixel", "").split(";")
        if len(parts) == 3 and parts[:2] == ["1", "0"]:
            colours = _number(parts[2], COLOURS_RANGE)
        colours = colours or SIXEL_COLOURS
    cell = None
    parts = answers.get("cell", "").split(";")
    if len(parts) == 3 and parts[0] == "6":
        cell = _number(parts[2], CELL_RANGE[0]), _number(parts[1], CELL_RANGE[1])
        if None in cell or not int(parts[1][-9:]) or not int(parts[2][-9:]):
            cell = None
    return Found(tuple(engines) + ("cells",), colours, cell)


def only(engine, known=None):
    """The ``Found`` of a terminal that is to draw with ``engine``
    (``"kitty"``, ``"sixel"`` or ``"cells"``) and nothing better, with the
    numbers of ``known``, another ``Found``."""
    colours = None
    if engine == "sixel":
        colours = known and known.sixel_colours or SIXEL_COLOURS
    return Found(("cells",) if engine == "cells" else (engine, "cells"), colours,
                 known and known.cell_pixels)


def parse_engine(text):
    """The ``Found`` for ``<kitty|sixel|blocks>[:<colours>]``, how one program
    names the engine to another it starts. ValueError for anything else. The
    colours count for sixel only."""
    name, colon, count = text.strip().lower().partition(":")
    engine = {"kitty": "kitty", "sixel": "sixel", "blocks": "cells"}.get(name)
    colours = _number(count, COLOURS_RANGE) if colon else SIXEL_COLOURS
    if engine is None or colours is None:
        raise ValueError("not <kitty|sixel|blocks>[:<colours>]: %r" % text[:40])
    return only(engine, Found((), colours, None))


def chosen(env=None):
    """The protocol ``CONUI_GRAPHICS`` names (``"sixel"``, ``"kitty"`` or
    ``"cells"``), or None when it is unset or holds anything else. In a
    pane of conmux it is always ``"cells"``: its emulator drops pictures, and
    what the variables say is about the terminal outside."""
    env = os.environ if env is None else env
    if (env.get("TERM_PROGRAM") or "").lower() == "conmux":
        return "cells"
    said = (env.get("CONUI_GRAPHICS") or "").strip().lower()
    return said if said in ("sixel", "kitty", "cells") else None


def auto_protocol(env=None):
    """What the environment says: the protocol ``chosen`` by hand, else
    ``"kitty"`` when it names a terminal known for the kitty graphics
    protocol, else ``"cells"``. ``"sixel"`` only by hand: nothing else in
    the environment says a terminal has it. A guess, for where no terminal
    can be asked (see ``App.graphics_protocol``)."""
    env = os.environ if env is None else env
    if chosen(env):
        return chosen(env)
    term = (env.get("TERM") or "").lower()
    program = (env.get("TERM_PROGRAM") or "").lower()
    if env.get("KITTY_WINDOW_ID") or "kitty" in term or "ghostty" in term \
            or program in ("wezterm", "ghostty"):
        return "kitty"
    return "cells"


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"base64": ("base64", None), "encode_png": ("console_ui.imagefmt", "encode_png")})
