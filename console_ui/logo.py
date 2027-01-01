"""
logo.py — the product logos: pixel-art cats drawn with half blocks, and the
logos as pictures.

The four marks of the framework and its programs (``ConsoleUI``, ``CONMUX``,
``CONTHEME``, ``CONVU``) live in ``logos.json`` beside this file as square
pixel maps of 16, 32 and 64 pixels. Each pixel is one letter of
``PALETTE``; ``.`` is the logo's own dark background.

A character cell is about twice as tall as it is wide, so two vertically
adjacent pixels share one cell: a logo of ``size`` pixels is ``size``
columns by ``size // 2`` rows. The pair becomes

* a blank (``" "``) when both are background,
* ``█`` when both have the same colour,
* ``▀`` (upper pixel as foreground) when only the lower one is background,
* ``▄`` (lower pixel as foreground) when only the upper one is background,
* ``▀`` with the upper pixel as foreground and the lower as background
  when they are two different colours.

The colours are literal ``#rrggbb`` values, which the screen takes wherever
it takes a theme role. A logo keeps its own dark tile under every theme.

``cells(name, size)`` gives the packed rows, ``fit`` picks the largest size
for a space, and ``Logo`` is a widget that paints one. The data is read on
first use and kept.

The logos as pictures are PNG files with transparency in the folder
``logos`` (128 and 256 pixels, square): ``picture(name, size)`` gives one as
an ``imagefmt.Bitmap``. Their names (``PICTURES``) are those of the marks,
``CONNAV``, and ``ConsoleUICore`` for the compiled core. An app whose
``LOGO_PICTURE`` is true shows its logo this way in the About box.
"""
import json
import os

from .widgets import Widget

__all__ = ["PALETTE", "PICTURES", "PICTURE_SIZES", "names", "sizes", "cells", "fit",
           "picture", "Logo"]

#: Palette letter -> colour. ``.`` is the background of every logo.
PALETTE = {
    ".": "#070807",
    "L": "#D6FF3C",
    "M": "#7EE0C6",
    "T": "#FFC34D",
    "V": "#7FD0FF",
    "W": "#ECE7D8",
}
_BG = PALETTE["."]
_IVORY = PALETTE["W"]

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logos.json")
_maps = None            # {name: {size (int): [row strings]}}, read on first use
_cells = {}             # (name, size) -> packed rows


#: Logo name -> its files in the folder ``logos``: ``<file>-<size>.png``.
PICTURES = {
    "ConsoleUI": "console-ui",
    "ConsoleUICore": "console-ui-core",
    "CONNAV": "connav",
    "CONMUX": "conmux",
    "CONVU": "convu",
    "CONTHEME": "contheme",
}
#: Pixels on a side of the files, smallest first.
PICTURE_SIZES = (128, 256)
_pictures = {}          # (name, size) -> imagefmt.Bitmap


def picture(name, size=128, *, deadline=None):
    """Logo ``name`` as an ``imagefmt.Bitmap``, from the smallest file that
    has at least ``size`` pixels on a side, else from the largest. Read on
    first use and kept: do not change it. ``KeyError`` for an unknown name,
    ``imagefmt.ImageError`` when the file cannot be read, or not before
    ``deadline`` (``time.monotonic()``)."""
    if name not in PICTURES:
        raise KeyError("unknown logo %r; known pictures: %s" % (name, ", ".join(PICTURES)))
    n = next((s for s in PICTURE_SIZES if s >= size), PICTURE_SIZES[-1])
    got = _pictures.get((name, n))
    if got is None:
        from .imagefmt import ImageError, load
        path = os.path.join(os.path.dirname(_PATH), "logos", "%s-%d.png" % (PICTURES[name], n))
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as e:
            raise ImageError(str(e))
        got = _pictures[(name, n)] = load(data, deadline=deadline)
    return got


def _load():
    global _maps
    if _maps is None:
        with open(_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
        _maps = {name: {int(s): rows for s, rows in by_size.items()}
                 for name, by_size in raw.items()}
    return _maps


def names():
    """The logo names, in the order of the data file."""
    return list(_load())


def _sizes_of(name):
    maps = _load()
    if name not in maps:
        raise KeyError("unknown logo %r; known logos: %s" % (name, ", ".join(maps)))
    return maps[name]


def sizes(name):
    """The pixel sizes of logo ``name``, smallest first. ``KeyError`` for
    an unknown name."""
    return sorted(_sizes_of(name))


def _pack(top, bottom):
    """One cell from two vertically adjacent pixel colours."""
    if top == bottom:
        return (" ", _IVORY, _BG) if top == _BG else ("█", top, _BG)
    if bottom == _BG:
        return ("▀", top, _BG)
    if top == _BG:
        return ("▄", bottom, _BG)
    return ("▀", top, bottom)


def cells(name, size=16):
    """Rows of ``(glyph, fg, bg)`` of logo ``name`` at ``size`` pixels:
    ``size // 2`` rows of ``size`` cells each, the colours ``#rrggbb``.
    ``KeyError`` for an unknown name, ``ValueError`` for a size the logo
    does not have. The rows are shared: do not change them."""
    by_size = _sizes_of(name)
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise ValueError("logo size must be a whole number, not %r" % (size,))
    if n not in by_size:
        raise ValueError("logo %r has no size %r; sizes: %s"
                         % (name, size, ", ".join(str(s) for s in sorted(by_size))))
    key = (name, n)
    rows = _cells.get(key)
    if rows is None:
        pix = by_size[n]
        rows = []
        for y in range(0, n, 2):
            top, bottom = pix[y], pix[y + 1]
            rows.append([_pack(PALETTE[a], PALETTE[b]) for a, b in zip(top, bottom)])
        _cells[key] = rows
    return rows


def fit(name, cols, rows):
    """The largest size of logo ``name`` that fits ``cols`` x ``rows``
    cells, or None when not even the smallest does."""
    best = None
    for n in sizes(name):
        if n <= cols and n // 2 <= rows:
            best = n
    return best


def _paint(scr, x, y, rows):
    """Paint packed ``rows`` with their top-left cell at (x, y)."""
    bulk = getattr(scr, "cells", None)
    for r, row in enumerate(rows):
        if bulk is not None:
            bulk(x, y + r, [c[0] for c in row], [c[1] for c in row], [c[2] for c in row])
        else:
            for c, (glyph, fg, bg) in enumerate(row):
                scr.put(x + c, y + r, glyph, fg, bg)


class Logo(Widget):
    """A product logo at (x, y): ``size`` columns by ``size // 2`` rows,
    painted with the logo's own colours on its own dark tile. Takes no
    focus. ``KeyError`` / ``ValueError`` (see ``cells``) for a logo that
    does not exist."""

    kind = "logo"
    cache_draw = True

    PROPS = Widget.PROPS + (
        ("name", "str", "ConsoleUI", "The logo: one of logo.names()."),
        ("size", "int", 16, "Pixel size: one of logo.sizes(name)."),
    )
    #: the logo's name is kept apart from ``Widget.name`` (the lookup key)
    PROP_ATTRS = {"name": "logo"}

    def __init__(self, x, y, name, size=16):
        cells(name, size)                       # raises for a logo that is not there
        n = int(size)
        super().__init__(x, y, n, n // 2, focusable=False)
        self.logo = name
        self.size = n

    @property
    def min_wh(self):
        """A layout leaves the logo out rather than cut it."""
        return (self.size, self.size // 2)

    def draw(self, scr, t, app, focused):
        _paint(scr, self.x, self.y, cells(self.logo, self.size))
