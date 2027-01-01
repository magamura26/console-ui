"""
screen.py — character-cell buffer + truecolor ANSI renderer.

This is the heart of the framework: a 2D grid of cells, each holding one glyph
plus a foreground / background color (role name or hex) and attribute flags.
Everything is drawn by composing real characters onto the buffer; render() turns
the buffer into ANSI escape sequences that paint a real terminal.

Storage is four flat lists (``ch``, ``fg``, ``bg``, ``at``) indexed by
``y * cols + x``, plus a parallel ``_dirty`` bytearray. A cell's dirty bit is
set only when one of its stored values actually changes, so a frame that
redraws identical content costs nothing on the wire: render() walks runs of
consecutive dirty cells, positions the cursor once per run and emits SGR only
when color/attributes change inside the run.

No third-party dependencies.
"""
import os
import re
import unicodedata
from operator import ne as _ne, or_ as _or

from . import _accel

#: The compiled accelerator (``console_ui_core``) or None; see _accel.
_core = _accel.core

#: ``Screen.wire`` value that keeps the lean output of console_ui 2.14.
WIRE_2_14 = "2.14"

# ---- attribute flags --------------------------------------------------------
BOLD = 1
UNDERLINE = 2
ITALIC = 4
REVERSE = 8
DIM = 16
BLINK = 32
STRIKE = 64
# Keep the emulator's OVERLINE bit. A bottom border is distinct from a
# link's underline in the buffer, even though ANSI paints them alike.
EDGE_TOP = 0x400
EDGE_BOTTOM = 0x800
EDGE_LEFT = 0x1000
EDGE_RIGHT = 0x2000
_EDGES = EDGE_TOP | EDGE_BOTTOM | EDGE_LEFT | EDGE_RIGHT
_VISIBLE_ON_BLANK = UNDERLINE | REVERSE | STRIKE | EDGE_TOP | EDGE_BOTTOM

# (flag, SGR sequence) in emission order. BOLD/UNDERLINE first, as before.
_ATTR_SGR = (
    (BOLD, "\x1b[1m"),
    (UNDERLINE | EDGE_BOTTOM, "\x1b[4m"),
    (ITALIC, "\x1b[3m"),
    (REVERSE, "\x1b[7m"),
    (DIM, "\x1b[2m"),
    (BLINK, "\x1b[5m"),
    (STRIKE, "\x1b[9m"),
    (EDGE_TOP, "\x1b[53m"),
)

# ---- box-drawing glyph sets -------------------------------------------------
BOX = {
    "single": dict(tl="┌", tr="┐", bl="└", br="┘", h="─", v="│",
                   lt="├", rt="┤", tt="┬", bt="┴", x="┼"),
    "double": dict(tl="╔", tr="╗", bl="╚", br="╝", h="═", v="║",
                   lt="╠", rt="╣", tt="╦", bt="╩", x="╬"),
    "round":  dict(tl="╭", tr="╮", bl="╰", br="╯", h="─", v="│",
                   lt="├", rt="┤", tt="┬", bt="┴", x="┼"),
    "thick":  dict(tl="┏", tr="┓", bl="┗", br="┛", h="━", v="┃",
                   lt="┣", rt="┫", tt="┳", bt="┻", x="╋"),
}


# ---- border junction table --------------------------------------------------
# JOIN[style][(up, down, left, right)] -> the glyph for a border cell whose
# lines continue in exactly those four directions (each bit 0/1). This is what
# makes two panels able to share one border line: the glyph already in a cell
# is decoded back to its direction bits, OR-ed with the bits of the glyph being
# drawn, and the union looked up here (see Screen.merge_border / put_border).
#
# "round" is built from BOX["round"], which differs from "single" only in the
# four pure-corner glyphs — every tee/cross case therefore falls back to
# single's junction automatically, which is what we want: there is no rounded
# ├ ┬ ┼ in the Unicode box-drawing block.
def _join_table(b):
    return {
        (0, 0, 0, 0): " ",
        (0, 0, 0, 1): b["h"], (0, 0, 1, 0): b["h"], (0, 0, 1, 1): b["h"],
        (0, 1, 0, 0): b["v"], (1, 0, 0, 0): b["v"], (1, 1, 0, 0): b["v"],
        (0, 1, 0, 1): b["tl"], (0, 1, 1, 0): b["tr"],
        (1, 0, 0, 1): b["bl"], (1, 0, 1, 0): b["br"],
        (1, 1, 0, 1): b["lt"], (1, 1, 1, 0): b["rt"],
        (0, 1, 1, 1): b["tt"], (1, 0, 1, 1): b["bt"],
        (1, 1, 1, 1): b["x"],
    }


JOIN = {style: _join_table(b) for style, b in BOX.items()}

# Reverse map: glyph -> (up, down, left, right). Built from every style, taking
# the richest bit pattern for a glyph that several patterns share ("─" is
# emitted for a left-only, right-only and left+right cell; as an *input* it
# means a line continuing both ways).
_GLYPH_DIRS = {}
for _tbl in JOIN.values():
    for _bits, _g in _tbl.items():
        if _g == " ":
            continue
        _cur = _GLYPH_DIRS.get(_g)
        if _cur is None or sum(_bits) > sum(_cur):
            _GLYPH_DIRS[_g] = _bits
del _tbl, _bits, _g, _cur


def _char_width(c):
    """Cells occupied by a single code point on its own (0 for combining
    marks and the other zero-width joiners/selectors/modifiers)."""
    o = ord(c)
    if o == 0x200D or o == 0xFE0F or o == 0xFE0E or 0x1F3FB <= o <= 0x1F3FF:
        return 0
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def _emoji_text_base(o):
    """Code point in the ranges whose text-presentation glyph VS16 widens
    (misc symbols, dingbats, arrows/shapes, and the pictograph blocks)."""
    return (0x2600 <= o <= 0x27BF or 0x2B00 <= o <= 0x2BFF
            or 0x1F000 <= o <= 0x1F6FF or 0x1F900 <= o <= 0x1F9FF)


def segments(s):
    """Split ``s`` into display clusters: a list of ``(text, width)``.

    A cluster is one glyph as the terminal advances over it — a base code
    point with its combining marks, a ZWJ sequence (U+200D joins the next
    element into the cluster, which counts once), a regional-indicator pair
    (one flag, width 2), a base with a skin-tone modifier (U+1F3FB..1F3FF,
    width 0) or a presentation selector: U+FE0F widens a text-presentation
    base in the emoji ranges 2600-27BF / 2B00-2BFF / 1F000-1F2FF to 2,
    U+FE0E forces 1. Marks with nothing before them form a width-0 cluster.
    """
    out = []
    zwj = False
    ri = False
    for c in s:
        o = ord(c)
        if o == 0x200D:                       # ZWJ: the next element joins
            if out:
                out[-1][0] += c
                zwj = True
            continue
        if zwj:
            zwj = False
            out[-1][0] += c
            continue
        if o == 0xFE0F:                       # VS16: emoji presentation
            if out:
                last = out[-1]
                last[0] += c
                if last[1] == 1 and _emoji_text_base(ord(last[0][0])):
                    last[1] = 2
            continue
        if o == 0xFE0E:                       # VS15: text presentation
            if out:
                last = out[-1]
                last[0] += c
                if last[1] == 2:
                    last[1] = 1
            continue
        if 0x1F3FB <= o <= 0x1F3FF:           # skin-tone modifier
            if out:
                out[-1][0] += c
            else:
                out.append([c, 0])
            continue
        if 0x1F1E6 <= o <= 0x1F1FF:           # regional indicator
            if ri:
                out[-1][0] += c
                ri = False
            else:
                out.append([c, 2])
                ri = True
            continue
        ri = False
        if unicodedata.combining(c):
            if out:
                out[-1][0] += c
            else:
                out.append([c, 0])
            continue
        out.append([c, 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1])
    return [(t, w) for t, w in out]


_WIDTH_CACHE = {}


def _str_info(s):
    """``(display_width, narrow)`` for a non-ASCII ``str``; ``narrow`` means
    every code point is its own width-1 cell, so ``list(s)`` is the cell
    list. Cached, since the primitives see the same labels frame after
    frame."""
    info = _WIDTH_CACHE.get(s)
    if info is None and _core is not None:
        try:
            info = _core.str_info(s)
        except UnicodeEncodeError:
            pass                        # a lone surrogate: measured below
        else:
            if len(_WIDTH_CACHE) > 4096:
                _WIDTH_CACHE.clear()
            _WIDTH_CACHE[s] = info
    if info is None:
        w = 0
        narrow = True
        for t, cw in segments_py(s):
            w += cw
            if cw != 1 or len(t) != 1:
                narrow = False
        if len(_WIDTH_CACHE) > 4096:
            _WIDTH_CACHE.clear()
        info = _WIDTH_CACHE[s] = (w, narrow)
    return info


def _str_width(s):
    """``display_width`` for an already-``str`` value."""
    if s.isascii():
        return len(s)
    return _str_info(s)[0]


_NARROW1 = {}
_FIT_CACHE = {}         # (s, width, ellipsis) -> Screen.fit of a non-ASCII s


def _narrow_str(s):
    """True when every code point of the non-ASCII ``s`` is a narrow cell
    on its own and joins nothing (no wide glyph, mark, joiner, selector,
    skin tone or regional indicator), so ``s`` is its own cell list.
    Looks at the distinct code points only, so a long row of a few block
    glyphs costs little and nothing is cached per string."""
    ok = _NARROW1.get
    for c in set(s):
        v = ok(c)
        if v is None:
            if len(_NARROW1) > 4096:
                _NARROW1.clear()
            v = _NARROW1[c] = _str_info(c) == (1, True)
        if not v:
            return False
    return True


def _norm_cells(seq):
    """``(cells, plain)`` for ``Screen.cells`` given a sequence of cells.
    ``plain``: every cell is one printable glyph of width 1 (no
    placeholder anywhere); the list is then the caller's own when it is a
    list. Otherwise a new list in which a control character is cleaned, a
    wide glyph keeps the ``""`` placeholder that follows it, and a cell
    that is neither (a wide glyph with no placeholder, a placeholder with
    no wide glyph, a lone mark) is a blank."""
    out = seq if type(seq) is list else list(seq)
    try:
        distinct = set(out)             # a row holds few different glyphs
    except TypeError:
        distinct = ()
    for c in distinct:
        if type(c) is not str or not c or not c.isprintable() or _str_width(c) != 1:
            break
    else:
        if distinct:
            return out, True
    out = [c if type(c) is str else str(c) for c in out]
    n = len(out)
    res = []
    k = 0
    while k < n:
        c = out[k]
        if c and not c.isprintable():
            c = c.translate(_CONTROL_TABLE)
        w = _str_width(c) if c else -1
        if w == 1:
            res.append(c)
        elif w == 2 and k + 1 < n and out[k + 1] == "":
            res.append(c)
            res.append("")
            k += 1
        else:
            res.append(" ")
        k += 1
    return res, False


def cells(s):
    """Cell contents for drawing ``s``: one list entry per column.

    A width-2 cluster contributes itself and then the zero-width placeholder
    ``""`` (the terminal advances two columns over the glyph; render emits
    nothing for the placeholder). A width-0 cluster is appended to the cell
    before it; with nothing before it (a mark that starts ``s``) it takes
    no column and is dropped, so ``len(cells(s)) == display_width(s)``.
    """
    out = []
    for t, w in segments_py(s):
        if w == 1:
            out.append(t)
        elif w == 2:
            out.append(t)
            out.append("")
        elif out:
            out[-2 if out[-1] == "" else -1] += t
    return out


def _char_props(c):
    """What the accelerator asks of ``unicodedata`` for one code point:
    bit 1 a non-zero combining class, bit 2 East Asian width W or F. Rust
    keeps the answers, so both backends use Python's Unicode tables."""
    return ((1 if unicodedata.combining(c) else 0)
            | (2 if unicodedata.east_asian_width(c) in ("W", "F") else 0))


#: The pure-Python cluster functions, the reference the kernels are tested
#: against; ``segments`` and ``cells`` are the accelerator's when it is on,
#: but for a string with a lone surrogate, which it cannot take.
segments_py = segments
cells_py = cells
if _core is not None:
    _core.set_char_props(_char_props)

    def segments(s, _fast=_core.segments):
        try:
            return _fast(s)
        except UnicodeEncodeError:
            return segments_py(s)

    def cells(s, _fast=_core.cells):
        try:
            return _fast(s)
        except UnicodeEncodeError:
            return cells_py(s)

    segments.__doc__, cells.__doc__ = segments_py.__doc__, cells_py.__doc__


def hex_to_rgb(h):
    """'#rrggbb' (or 'rrggbb' / shorthand '#rgb') -> (r, g, b)."""
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


# A color name behind this mark is that color under an alpha shadow: the
# buffer keeps names, so the darkening happens when the palette is applied.
SHADE_MARK = "~"
#: Share of a color's brightness that an alpha shadow leaves.
SHADOW_KEEP = 0.45


def resolve_color(palette, role):
    """RGB of a cell color: a palette role or a hex literal, darkened when it
    carries ``SHADE_MARK``. One that is neither (a fresh buffer's default
    "bg", a typo) is black rather than raising from deep inside a frame."""
    try:
        keep = 1.0
        if isinstance(role, str):
            if role.startswith(SHADE_MARK):
                role, keep = role[1:], SHADOW_KEEP
            role = palette.get(role, role)
        r, g, b = hex_to_rgb(role)
    except (ValueError, TypeError, AttributeError):
        return (0, 0, 0)
    if keep == 1.0:
        return r, g, b
    return int(r * keep), int(g * keep), int(b * keep)


# C0, DEL and C1: the characters a terminal acts on instead of showing. A
# cell never holds one. The whitespace among them becomes a blank, every
# other one U+FFFD, so the text keeps its length and its columns. A lone
# surrogate (a byte of a file name that is no text) is U+FFFD too: it cannot
# be encoded for the terminal.
_CONTROL_TABLE = {c: 0xFFFD for c in list(range(0x20)) + list(range(0x7F, 0xA0))
                  + list(range(0xD800, 0xE000))}
for _c in (0x09, 0x0A, 0x0B, 0x0C, 0x0D):
    _CONTROL_TABLE[_c] = 0x20
del _c


def clean(s):
    """``s`` with every control character replaced by one character: a
    blank for tab, line feed, vertical tab, form feed and carriage return,
    U+FFFD for the rest of U+0000..U+001F, U+007F and U+0080..U+009F, and
    for a lone surrogate.

    ``Screen`` runs every text it is given through this, so nothing drawn
    can reach the terminal as an escape sequence, whatever it came from (a
    file name, a log line, a value from a database). Length and display
    width are unchanged. A string with nothing to replace comes back as the
    same object."""
    if s.isprintable():
        return s            # the common case: one C-level scan
    return s.translate(_CONTROL_TABLE)


def display_width(s):
    """Terminal columns occupied by ``s``.

    East-Asian wide/fullwidth characters take 2 columns, combining marks 0,
    everything else 1; ZWJ sequences count once, a regional-indicator pair is
    one width-2 flag, skin-tone modifiers are 0, U+FE0F widens a
    text-presentation emoji base to 2 and U+FE0E forces 1 (see ``segments``).
    Pure helper — widgets still use ``len()`` for now.
    """
    s = str(s)
    if s.isascii():
        return len(s)      # no wide or combining code points below U+0080
    return _str_width(s)


class _Shaded(dict):
    """Colour name -> the name under an alpha shadow (``SHADE_MARK`` in
    front, once). Filled on first use; at most 4096 names are kept."""

    def __missing__(self, c):
        v = SHADE_MARK + c if isinstance(c, str) and not c.startswith(SHADE_MARK) else c
        if len(self) < 4096:
            self[c] = v
        return v


_SHADED = _Shaded()


class _ClipScope:
    """``with screen.clip(x, y, w, h):`` — pops on the way out, error or not."""

    __slots__ = ("scr", "rect")

    def __init__(self, scr, rect):
        self.scr, self.rect = scr, rect

    def __enter__(self):
        self.scr.push_clip(*self.rect)
        return self.scr

    def __exit__(self, *exc):
        self.scr.pop_clip()
        return False


#: Longest address ``Screen.link`` takes, after cleaning (see ``link_url``).
LINK_MAX = 2048
#: The OSC 8 sequences: ``LINK_OPEN % url`` starts a hyperlink, ``LINK_CLOSE``
#: ends it. ST (``ESC \\``) terminates both.
LINK_OPEN = "\x1b]8;;%s\x1b\\"
LINK_CLOSE = "\x1b]8;;\x1b\\"
_LINK_URLS = {}                     # address as given -> cleaned (or None)


def link_url(url):
    """``url`` as it may go out in an OSC 8 hyperlink, or None when it may
    not: surrounding blanks and every control character (C0, DEL, C1) are
    dropped, a blank and anything outside ASCII is percent-encoded (UTF-8),
    as the OSC 8 convention asks (bytes 32 to 126 only); an empty result or
    one longer than ``LINK_MAX`` is None (a cut address would lead
    somewhere else)."""
    if url is None:
        return None
    if not isinstance(url, str):
        url = str(url)
    try:
        return _LINK_URLS[url]
    except KeyError:
        pass
    out = []
    for c in url.strip():
        o = ord(c)
        if o < 0x20 or 0x7F <= o < 0xA0:
            continue
        if o > 0x7E or o == 0x20:
            out.extend("%%%02X" % b for b in c.encode("utf-8", "replace"))
        else:
            out.append(c)
    s = "".join(out)
    v = s if 0 < len(s) <= LINK_MAX else None
    if len(_LINK_URLS) < 1024:
        _LINK_URLS[url] = v
    return v


class _LinkSpan(tuple):
    """One hyperlink span of a row, ``(x0, x1, url)`` (end exclusive), as
    ``Screen.links`` lists it. ``cells`` holds the four cell lists of the
    span as they were when it was recorded: ``render`` keeps only the cells
    that still hold them (cells drawn over lose the link)."""

    def cut(self, a, b):
        """The part ``a <= x < b`` of the span."""
        x0 = self[0]
        sp = _LinkSpan((a, b, self[2]))
        sp.cells = tuple(c[a - x0:b - x0] for c in self.cells)
        return sp


class Screen:
    """Character-cell buffer with a dirty mask and an ANSI renderer.

    Four flat lists (``ch``, ``fg``, ``bg``, ``at``) indexed ``y*cols + x``
    hold one glyph, two colour roles and the attribute flags per cell; a
    parallel ``_dirty`` bytearray marks what the next ``render`` must send.

    Glyphs and cells: ``put``/``text``/``fill`` store one display cluster
    per cell (a base code point with its combining marks, ZWJ sequence,
    selector or skin tone — see ``segments``). A width-2 cluster (CJK,
    emoji) takes two cells: the glyph in the first, the zero-width
    placeholder ``""`` in the second; ``render`` emits nothing for ``""`` so
    the terminal's own two-column advance keeps the row aligned. A wide
    glyph never straddles an edge: cut by the screen edge, a clip, or an
    odd-width ``fill`` it becomes a space, and overwriting either half of a
    wide glyph blanks the other half. A combining mark written on its own
    attaches to the glyph of the cell before it; with no glyph before it
    (``put`` at column 0, a mark that starts a ``text``) it takes no column
    and is dropped. ``fit`` measures with
    ``display_width`` and stops before a cluster that would not fit.

    Renderer switches (class attributes, also settable per instance):
    ``lean`` (byte-lean SGR stream, default True), ``use_rep`` (REP
    compression, default False), ``carry_sgr`` (SGR state kept between the
    runs of a frame), ``short_moves`` (relative cursor moves and writing
    through short gaps), ``use_erase`` (blank stretches erased instead of
    written), ``sync_output`` (large frames wrapped in synchronized
    output) -- these four are on for a terminal that knows the sequences
    and off for an old one, decided from ``TERM`` at import and switched
    by ``CONUI_NO_CARRY``, ``CONUI_NO_SHORT_MOVES``, ``CONUI_NO_ERASE`` and
    ``CONUI_NO_SYNC`` (``resolve_wire_features``) --,
    ``color_mode`` (``"truecolor"``, ``"256"`` or ``"16"``, resolved from
    the environment at import), ``wire`` (None, or ``"2.14"`` for the lean
    stream of console_ui 2.14 byte for byte; ``CONUI_WIRE``) and ``cursor``
    (hardware cursor ``(x, y)`` or None).
    See ``render``.

    Hyperlinks: ``link(x, y, w, url)`` makes drawn cells an OSC 8 link
    (``links``: row -> ``[(x0, x1, url)]``), ``hyperlinks`` switches them
    (``resolve_hyperlinks``: ``TERM``, ``CONUI_NO_LINKS``).
    """

    #: Most entries each of render()'s colour-string caches may hold. There
    #: are six: one string per foreground colour and one per background
    #: colour, in two forms each (the parameter and the whole sequence), one
    #: per colour pair and one per (foreground, background, attributes). A
    #: cache is never larger than this: a full one keeps no further string
    #: and is dropped, alone, at the start of the next frame. Filled to the
    #: cap with truecolor strings the six hold about 15 MB together (per
    #: ``Screen``); an application built from theme roles keeps a few
    #: hundred entries.
    SGR_CACHE_MAX = 16384
    #: Frames for which colour pairs are not kept after the pair cache
    #: filled up (the same for the cache of full sequences). A picture that
    #: changes shows tens of thousands of pairs, most of them once: keeping
    #: them fills the cache every few frames, and dropping it makes every
    #: pair of the next frame a miss. While the cache rests a pair is joined
    #: from the two per-colour strings, which costs about what a hit costs;
    #: after the rest the cache is tried again, so a page with a few hundred
    #: pairs gets its hits back. 0: never rest, a full cache is dropped and
    #: filled again at once (what happened before, for all caches together).
    #: The bytes are the same either way.
    SGR_CACHE_REST = 256

    def __init__(self, cols, rows):
        self.cols = cols
        self.rows = rows
        self._prev = None
        # Frame mode (begin_frame/end_frame): primitives write without
        # comparing or touching _dirty. App._compose uses it because
        # _settle_dirty recomputes the mask from its frame-start snapshot.
        self._blind = False
        # render()'s SGR cache and the palette it was built for.
        self._sgr_pal = None
        self._sgr_snap = None
        self._sgr_mode = None
        self._sgr_cache = {}
        self._fg_cache = {}
        self._bg_cache = {}
        self._fgbg_cache = {}
        self._fgp_cache = {}
        self._bgp_cache = {}
        self._pair_rest = 0                 # frames the pair cache still rests
        self._sgr_rest = 0                  # the same for full sequences
        # hardware cursor bookkeeping (see render)
        self._cursor_shown = False
        self._cursor_at = None
        self._shape_sent = None             # the DECSCUSR shape last sent, None = default
        self.resize(cols, rows)

    def resize(self, cols, rows):
        self.cols = cols
        self.rows = rows
        n = cols * rows
        self.ch = [" "] * n
        self.fg = ["text"] * n
        self.bg = ["bg"] * n
        self.at = [0] * n
        self._dirty = bytearray(b"\x01") * n  # every cell needs painting
        self._prev = None  # force full repaint after resize
        self._stamp += 1
        self.reset_clip()
        # Hyperlinks (see link()): the spans of this buffer, the order they
        # were recorded in (App's draw cache keeps a widget's), and the
        # spans the terminal shows after the last render.
        self.links = {}
        self._link_log = []
        self._links_shown = set()
        # Pixel graphics (see graphic()): whatever was showing is stale now.
        shown = getattr(self, "_gfx_shown", {})
        self._gfx_stale = (getattr(self, "_gfx_stale", [])
                           + [g[2] for g in shown.values() if g[2]])
        self._gfx_now, self._gfx_shown, self._gfx_known = {}, {}, set()
        self._edge_ids = {}

    def edge_cells(self, mask=_EDGES):
        """Return (index, flags) for the visible edges after composition."""
        if _core is not None and self.use_core:
            return _core.edge_cells(self.at, mask)
        return [(i, a & mask) for i, a in enumerate(self.at) if a & mask]

    def _side_graphics(self, palette):
        """Group contiguous visible side cells. A window above another
        splits its sides, and moving it exposes the hidden pieces again."""
        sides = self.edge_cells(EDGE_LEFT | EDGE_RIGHT)
        if not sides:
            self._edge_ids.clear()
            return
        from . import termgfx
        runs = {}
        for i, flags in sides:
            y, x = divmod(i, self.cols)
            for side in (EDGE_LEFT, EDGE_RIGHT):
                if flags & side:
                    spans = runs.setdefault((x, side), [])
                    if spans and spans[-1][1] == y:
                        spans[-1][1] += 1
                    else:
                        spans.append([y, y + 1])
        ids = {}
        rgb = resolve_color(palette, "borderFocus")
        for (x, side), spans in runs.items():
            for start, end in spans:
                key = ("edge", x, start, end, side, rgb)
                gid = ids[key] = self._edge_ids.get(key) or termgfx.new_id()
                termgfx.kitty_side(self, key, gid, x, start, end - start, side == EDGE_RIGHT, rgb)
        self._edge_ids = ids

    # ---- pixel graphics -----------------------------------------------------
    # A widget may ask for a picture the terminal draws itself (the kitty
    # protocol, sixel) to be laid over a box of cells. The screen only keeps
    # the books: what is showing, when it has to be sent again, when it has
    # to go. The escape strings come from the widget (console_ui.termgfx).
    graphics_enabled = True     # App switches it off while an overlay is up

    def graphic(self, key, x, y, cols, rows, draw, erase=None, forget=None,
                volatile=False):
        """Show a terminal-drawn picture over the cells ``(x, y, cols,
        rows)`` in the frame being composed. Call it on every frame the
        picture should stay; one that is not asked for again is taken down.

        ``key`` identifies the picture (any hashable); ``draw(first)``
        returns the escape string that paints it at the cursor, ``first``
        being True when the terminal has never been sent this key (or has
        been made to forget it). ``erase`` takes it off the screen when it
        moves, ``forget`` when it goes for good (default: ``erase``).
        Without ``erase`` the cells under it are repainted instead, which
        is what removes a sixel picture. ``volatile`` says that repainting
        those cells destroys the picture, so it is sent again whenever that
        happens. Returns False, and does nothing, while ``graphics_enabled``
        is off."""
        if not self.graphics_enabled:
            return False
        self._gfx_now[key] = ((x, y, cols, rows), draw, erase,
                              forget if forget is not None else erase, volatile)
        return True

    def drop_graphics(self):
        """Forget every picture: the escape string that removes them from
        the terminal (cells under the ones that cannot be erased are marked
        for repainting). For leaving the screen to someone else."""
        out = list(self._gfx_stale)
        for rect, _erase, forget, _vol in self._gfx_shown.values():
            if forget:
                out.append(forget)
            else:
                self._mark_rect(rect)
        self._gfx_stale = []
        self._gfx_now, self._gfx_shown, self._gfx_known = {}, {}, set()
        return "".join(out)

    def _mark_rect(self, rect):
        x, y, cols, rows = rect
        x0, x1 = max(0, x), min(self.cols, x + cols)
        if x1 <= x0:
            return
        for yy in range(max(0, y), min(self.rows, y + rows)):
            a = yy * self.cols
            self._dirty[a + x0:a + x1] = b"\x01" * (x1 - x0)

    def _rect_dirty(self, dirty, rect):
        x, y, cols, rows = rect
        x0, x1 = max(0, x), min(self.cols, x + cols)
        if x1 <= x0:
            return False
        for yy in range(max(0, y), min(self.rows, y + rows)):
            a = yy * self.cols
            if dirty.find(1, a + x0, a + x1) >= 0:
                return True
        return False

    def _graphics_before(self, every):
        """Settle the pictures against what is showing. Returns the escape
        strings to send before the cells and the keys to draw after them."""
        pre = self._gfx_stale
        self._gfx_stale = []
        now, self._gfx_now = self._gfx_now, {}
        shown, known = self._gfx_shown, self._gfx_known
        if every:                           # the terminal was repainted whole
            pre.extend(g[2] for g in shown.values() if g[2])
            shown.clear()
            known.clear()
        for key in list(shown):
            rect, erase, forget, _vol = shown[key]
            cur = now.get(key)
            if cur is not None and cur[0] == rect:
                continue
            gone = cur is None
            off = forget if gone else erase
            if off:
                pre.append(off)
            else:
                self._mark_rect(rect)       # the cells wipe it
            del shown[key]
            if gone:
                known.discard(key)
        todo = []
        for key, (rect, draw, erase, forget, vol) in now.items():
            if key not in shown or (vol and (every or self._rect_dirty(self._dirty, rect))):
                todo.append((key, rect, draw, erase, forget, vol))
        return pre, todo

    def _picture_cells(self, todo):
        """A flag per cell: 1 where a picture is showing or about to be
        drawn (``todo``, from ``_graphics_before``). ``render`` writes
        nothing there that did not change: a glyph or an erase in a cell of
        a sixel picture takes the picture off that cell."""
        cells = bytearray(len(self.ch))
        cols, rows = self.cols, self.rows
        rects = [g[0] for g in self._gfx_shown.values()]
        rects.extend(t[1] for t in todo)
        for x, y, c, r in rects:
            x0, x1 = max(0, x), min(cols, x + c)
            if x1 <= x0:
                continue
            for yy in range(max(0, y), min(rows, y + r)):
                a = yy * cols
                cells[a + x0:a + x1] = b"\x01" * (x1 - x0)
        return cells

    def _graphics_after(self, todo, out):
        for key, rect, draw, erase, forget, vol in todo:
            first = key not in self._gfx_known
            out.append("\x1b[%d;%dH" % (rect[1] + 1, rect[0] + 1))
            out.append(draw(first))
            self._gfx_known.add(key)
            self._gfx_shown[key] = (rect, erase, forget, vol)

    # ---- clipping -----------------------------------------------------------
    # Every primitive writes only inside the current clip rect, which starts
    # as the whole screen. A container pushes a child's box before drawing
    # it, so the child cannot paint over its neighbours whatever it does.
    def reset_clip(self):
        """Back to the whole screen, dropping every pushed clip."""
        self._cx0 = self._cy0 = 0
        self._cx1, self._cy1 = self.cols, self.rows
        self._clips = []

    @property
    def clip_rect(self):
        """``(x0, y0, x1, y1)`` of the current clip, end exclusive."""
        return self._cx0, self._cy0, self._cx1, self._cy1

    def push_clip(self, x, y, w, h):
        """Restrict writes to ``(x, y, w, h)`` *and* the current clip (a
        clip can only narrow the one around it) until ``pop_clip()``."""
        self._clips.append((self._cx0, self._cy0, self._cx1, self._cy1))
        x0, y0 = max(self._cx0, x), max(self._cy0, y)
        x1, y1 = min(self._cx1, x + w), min(self._cy1, y + h)
        self._cx0, self._cy0 = x0, y0
        self._cx1, self._cy1 = max(x0, x1), max(y0, y1)

    def pop_clip(self):
        """Undo the last ``push_clip()``; a no-op when none is pushed."""
        if self._clips:
            self._cx0, self._cy0, self._cx1, self._cy1 = self._clips.pop()

    def clip(self, x, y, w, h):
        """``with scr.clip(x, y, w, h): ...`` — push, and pop on the way
        out even when the body raises."""
        return _ClipScope(self, (x, y, w, h))

    def begin_frame(self):
        """Enter frame mode: put/fill/text/hline/vline/shadow write blind
        (no per-cell compare, ``_dirty`` untouched). The caller must settle
        the dirty mask itself (see ``App._settle_dirty``). Any clip left
        over from a draw that raised is dropped."""
        self._blind = True
        self._stamp += 1
        if self._clips:
            self.reset_clip()
        # The frame draws everything again, its links too.
        if self._link_log or self.links:
            self.links = {}
            self._link_log = []

    def end_frame(self):
        """Leave frame mode; primitives compare-and-mark again."""
        self._blind = False

    def mark_all_dirty(self):
        """Force the next render() to repaint every cell."""
        self._dirty = bytearray(b"\x01") * len(self.ch)

    # ---- hyperlinks -----------------------------------------------------------
    #: Send OSC 8 hyperlinks (see ``link``). Set at import from ``TERM`` and
    #: ``CONUI_NO_LINKS`` (``resolve_hyperlinks``); False: ``link`` records
    #: nothing and ``render`` sends no OSC 8.
    hyperlinks = True

    def link(self, x, y, w, url):
        """Make the ``w`` cells from ``(x, y)`` a hyperlink to ``url``: the
        terminal lets the user open it (OSC 8; one that does not know the
        sequence shows the text as it is). Call it *after* drawing those
        cells: a link holds only while its cells hold what they held then,
        so whatever is drawn over them later (a dialog, another widget, a
        new text) takes the link off the cells it covers. Clipped like the
        drawing primitives; a later link over the same cells replaces the
        earlier one there. ``clear``, ``resize`` and the start of an App
        frame (``begin_frame``) drop every link, as the cells are drawn
        again.

        ``url`` is cleaned by ``link_url`` (no control characters, at most
        ``LINK_MAX`` characters). Returns False, recording nothing, when
        nothing is left of the span or the address, or ``hyperlinks`` is
        off.

        The spans are in ``links``: row -> ``[(x0, x1, url), ...]`` sorted,
        end exclusive. ``render`` sends a span's cells again, wrapped in
        ``ESC ] 8 ; ; url ESC \\`` ... ``ESC ] 8 ; ; ESC \\``, in a frame
        that paints any of them (the glyphs and colours are the same, so
        nothing changes on the screen but the link), and repaints the cells
        of a link that went away; a frame without links is not touched."""
        if not self.hyperlinks or not (self._cy0 <= y < self._cy1):
            return False
        x0 = x if x > self._cx0 else self._cx0
        x1 = x + w if x + w < self._cx1 else self._cx1
        if x1 <= x0:
            return False
        url = link_url(url)
        if url is None:
            return False
        a = y * self.cols
        sp = _LinkSpan((x0, x1, url))
        sp.cells = (self.ch[a + x0:a + x1], self.fg[a + x0:a + x1],
                    self.bg[a + x0:a + x1], self.at[a + x0:a + x1])
        self._link_put(y, sp)
        self._link_log.append((y, sp))
        return True

    def _link_put(self, y, sp):
        """Add the span ``sp`` to row ``y``, cutting what it covers out of
        the spans there. (App's draw cache replays a widget's spans with
        this.)"""
        row = self.links.get(y)
        if row is None:
            self.links[y] = [sp]
            return
        x0, x1 = sp[0], sp[1]
        keep = []
        for o in row:
            if o[1] <= x0 or o[0] >= x1:
                keep.append(o)
                continue
            if o[0] < x0:
                keep.append(o.cut(o[0], x0))
            if o[1] > x1:
                keep.append(o.cut(x1, o[1]))
        keep.append(sp)
        keep.sort()
        self.links[y] = keep

    def _links_settle(self):
        """Drop from ``links`` the cells that no longer hold what they held
        when their span was recorded. Returns the set of spans left, as
        ``(y, x0, x1, url)``."""
        chl, fgl, bgl, atl = self.ch, self.fg, self.bg, self.at
        cols = self.cols
        left = set()
        for y in list(self.links):
            row = self.links[y]
            a = y * cols
            new = []
            for sp in row:
                x0, x1, url = sp
                c0, c1, c2, c3 = sp.cells
                b, e = a + x0, a + x1
                if (chl[b:e] == c0 and fgl[b:e] == c1 and bgl[b:e] == c2
                        and atl[b:e] == c3):
                    new.append(sp)
                    continue
                s = None                    # start of the cells that hold
                for k in range(x1 - x0):
                    i = b + k
                    same = (chl[i] == c0[k] and fgl[i] == c1[k] and bgl[i] == c2[k]
                            and (atl[i] ^ c3[k]) & ~_EDGES == 0)
                    if same:
                        if s is None:
                            s = k
                    elif s is not None:
                        new.append(sp.cut(x0 + s, x0 + k))
                        s = None
                if s is not None:
                    new.append(sp.cut(x0 + s, x1))
            if new:
                if new != row:
                    self.links[y] = new
                for sp in new:
                    left.add((y,) + tuple(sp))
            else:
                del self.links[y]
        return left

    def _links_mark(self, spans, dirty):
        """Flag the cells of ``spans`` (``(y, x0, x1, url)``) in ``dirty``
        (and the glyph a span's first cell is the second half of)."""
        cols, chl = self.cols, self.ch
        for y, x0, x1, _url in spans:
            if y >= self.rows or x1 > cols:
                continue
            a = y * cols
            b = a + x0
            if x0 > 0 and chl[b] == "":
                b -= 1
            dirty[b:a + x1] = b"\x01" * (a + x1 - b)

    def _links_frame(self, every, dirty, mask):
        """``render``'s first step for hyperlinks: keep the spans whose
        cells still hold (``_links_settle``), flag in ``dirty`` the cells of
        a span that is new since the last frame or gone from it (the frame
        then paints them, with the link or without), and remember what the
        terminal will show. Returns True when there are spans to send."""
        self._link_log = []
        if self.hyperlinks:
            cur = self._links_settle()
        else:
            cur = set()
            self.links = {}
        shown = self._links_shown
        if mask is None and not every and cur != shown:
            self._links_mark(cur - shown, dirty)
            self._links_mark(shown - cur, dirty)
        self._links_shown = cur
        return bool(cur)

    def _links_emit(self, out, every, dirty, mask, pics, sgr):
        """Send the cells of the link spans that this frame painted again,
        each run wrapped in OSC 8 (see ``link``). With ``mask``: only the
        cells it flags. Else a span goes whole when any of its cells is
        dirty or it lies in a gap of up to 4 clean cells between two dirty
        ones (which the frame may have written through), leaving out cells
        under a picture that did not change. Each run opens with an
        absolute move and a full SGR, so it does not depend on what the
        frame left; the pass ends with ``ESC [ 0 m`` as the frame does.
        Returns True when anything was sent."""
        chl, fgl, bgl, atl = self.ch, self.fg, self.bg, self.at
        cols = self.cols
        sent = False
        for y in sorted(self.links):
            a = y * cols
            for x0, x1, url in self.links[y]:
                b, e = a + x0, a + x1
                if mask is not None:
                    keep = mask.__getitem__
                elif every:
                    keep = None
                else:
                    if dirty.find(1, b, e) < 0:
                        # clean: sent again only when the frame wrote
                        # through it, a gap of up to 4 clean cells between
                        # two dirty ones (the lean stream's short moves)
                        p = dirty.rfind(1, a, b)
                        n = dirty.find(1, e, a + cols)
                        if p < 0 or n < 0 or n - p - 1 > 4:
                            continue
                    keep = None
                    if pics is not None and pics.find(1, b, e) >= 0:
                        def keep(i, dirty=dirty, pics=pics):
                            return dirty[i] or not pics[i]
                if keep is None:
                    runs = ((b, e),)
                else:
                    runs = []
                    s = None
                    for i in range(b, e):
                        if keep(i):
                            if s is None:
                                s = i
                        elif s is not None:
                            runs.append((s, i))
                            s = None
                    if s is not None:
                        runs.append((s, e))
                for s, t in runs:
                    if chl[s] == "":
                        # the second half of a wide glyph: start at its
                        # first, or (not allowed to paint that) after it
                        if s > a and (keep is None or keep(s - 1)):
                            s -= 1
                        else:
                            while s < t and chl[s] == "":
                                s += 1
                            if s >= t:
                                continue
                    out.append("\x1b[%d;%dH" % (y + 1, s - a + 1))
                    out.append(LINK_OPEN % url)
                    cfg = cbg = cat = None
                    for i in range(s, t):
                        fg = fgl[i]
                        bg = bgl[i]
                        at = atl[i]
                        if fg != cfg or bg != cbg or at != cat:
                            out.append(sgr(fg, bg, at))
                            cfg, cbg, cat = fg, bg, at
                        out.append(chl[i])
                    out.append(LINK_CLOSE)
                    sent = True
        if sent:
            out.append("\x1b[0m")
        return sent

    display_width = staticmethod(display_width)
    # Border junction lookup, reachable as Screen.JOIN[style][(u, d, l, r)].
    JOIN = JOIN
    BOX = BOX

    # ---- primitives ---------------------------------------------------------
    def _i(self, x, y):
        return y * self.cols + x

    def _in(self, x, y):
        return 0 <= x < self.cols and 0 <= y < self.rows

    def clear(self, fg="text", bg="desktopBg"):
        # Compare before assigning: clearing an already-clear buffer must not
        # dirty anything (the desktop cache in App relies on this).
        if self._link_log or self.links:
            self.links = {}
            self._link_log = []
        chl, fgl, bgl, atl, dirty = self.ch, self.fg, self.bg, self.at, self._dirty
        for i in range(len(chl)):
            if chl[i] != " " or fgl[i] != fg or bgl[i] != bg or atl[i] != 0:
                chl[i] = " "
                fgl[i] = fg
                bgl[i] = bg
                atl[i] = 0
                dirty[i] = 1

    def put(self, x, y, ch, fg=None, bg=None, at=0):
        if not (self._cx0 <= x < self._cx1 and self._cy0 <= y < self._cy1):
            return
        if not ch.isprintable():
            ch = ch.translate(_CONTROL_TABLE)       # no control character in a cell
        i = y * self.cols + x
        chl = self.ch
        if not ch.isascii():
            info = _WIDTH_CACHE.get(ch)
            w = info[0] if info is not None else _str_info(ch)[0]
            if w != 1:
                if w == 0:
                    # combining mark / selector: attach to the glyph before.
                    # At column 0 there is none: it takes no column, so it
                    # is dropped (a cell of width 0 would shift the row).
                    if x > 0:
                        j = i - 2 if chl[i - 1] == "" and x > 1 else i - 1
                        if ch not in chl[j]:
                            chl[j] += ch
                            if not self._blind:
                                self._dirty[j] = 1
                    return
                elif x + 1 < self._cx1:
                    # wide glyph: this cell and a placeholder after it.
                    # A wide glyph the two cells cut in half loses its
                    # other half, as under a two-cell text() write.
                    self._mend(i, i + 2)
                    self._put1(i, ch, fg, bg, at)
                    self._put1(i + 1, "", fg, bg, at)
                    return
                else:
                    ch = " "        # would straddle the right edge
        old = chl[i]
        if old == "":
            # overwriting the second half of a wide glyph: blank its first half
            chl[i - 1] = " "
            if not self._blind:
                self._dirty[i - 1] = 1
        elif not old.isascii() and i + 1 < len(chl) and chl[i + 1] == "":
            # overwriting the first half of a wide glyph: blank the placeholder
            chl[i + 1] = " "
            if not self._blind:
                self._dirty[i + 1] = 1
        if self._blind:
            chl[i] = ch
            if fg is not None:
                self.fg[i] = fg
            if bg is not None:
                self.bg[i] = bg
            self.at[i] = at
            return
        changed = False
        if chl[i] != ch:
            chl[i] = ch
            changed = True
        if fg is not None and self.fg[i] != fg:
            self.fg[i] = fg
            changed = True
        if bg is not None and self.bg[i] != bg:
            self.bg[i] = bg
            changed = True
        if self.at[i] != at:
            self.at[i] = at
            changed = True
        if changed:
            self._dirty[i] = 1

    def _put1(self, i, ch, fg, bg, at):
        """Write one cell by index (no bounds or wide-glyph handling)."""
        if self._blind:
            self.ch[i] = ch
            if fg is not None:
                self.fg[i] = fg
            if bg is not None:
                self.bg[i] = bg
            self.at[i] = at
            return
        changed = False
        if self.ch[i] != ch:
            self.ch[i] = ch
            changed = True
        if fg is not None and self.fg[i] != fg:
            self.fg[i] = fg
            changed = True
        if bg is not None and self.bg[i] != bg:
            self.bg[i] = bg
            changed = True
        if self.at[i] != at:
            self.at[i] = at
            changed = True
        if changed:
            self._dirty[i] = 1

    def _mend(self, b, e):
        """Before cells ``b .. e-1`` of one row are written: blank the half
        of a wide glyph the write cuts off, a placeholder at ``e`` or a
        wide glyph at ``b - 1`` (whose placeholder is ``b``)."""
        chl = self.ch
        if e < len(chl) and chl[e] == "":
            chl[e] = " "
            if not self._blind:
                self._dirty[e] = 1
        if b > 0:
            prev = chl[b - 1]
            if prev and not prev.isascii() and _str_width(prev) == 2:
                chl[b - 1] = " "
                if not self._blind:
                    self._dirty[b - 1] = 1

    def _run(self, sl, want, fg, bg, at):
        """Write the cells addressed by slice ``sl``: glyphs from the list
        ``want`` (one per cell), uniform ``fg``/``bg``/``at``.

        Compare-and-write per list with slice ops: a list whose slice already
        holds the target is left alone; otherwise its changed-cell mask is
        OR-ed into ``_dirty`` and the slice is assigned. Same buffer and
        dirty state as one ``put()`` per cell, at C speed for the common
        unchanged-row case."""
        n = len(want)
        chl = self.ch
        if sl.step is None:
            # A wide glyph cut in half by this write loses its other half:
            # a placeholder right after the slice, or a wide glyph right
            # before it whose placeholder we overwrite, becomes a blank.
            # (Called only when one may be there: an ASCII cell is no half.)
            b, e = sl.start, sl.stop
            if (e < len(chl) and chl[e] == "") or (b > 0 and not chl[b - 1].isascii()):
                self._mend(b, e)
        else:
            # A column (vline): each cell may cut a wide glyph in two, as
            # a one-cell contiguous write would. Over its placeholder the
            # glyph to the left becomes a blank; over the glyph itself its
            # placeholder to the right does. Checked at C speed first.
            step = sl.step
            a = sl.start
            if "" in chl[sl] or "" in chl[a + 1:sl.stop + 1:step]:
                dirty = None if self._blind else self._dirty
                last = len(chl) - 1
                for i in range(a, sl.stop, step):
                    if chl[i] == "":
                        chl[i - 1] = " "
                        if dirty is not None:
                            dirty[i - 1] = 1
                    elif i < last and chl[i + 1] == "":
                        chl[i + 1] = " "
                        if dirty is not None:
                            dirty[i + 1] = 1
        if _core is not None and self.use_core and _core.write_cells(
                chl, self.fg, self.bg, self.at, self._dirty, sl.start,
                sl.step or 1, n, want, fg, bg, at, self._blind, False):
            return
        if self._blind:
            chl[sl] = want
            if fg is not None:
                self.fg[sl] = [fg] * n
            if bg is not None:
                self.bg[sl] = [bg] * n
            self.at[sl] = [at] * n
            return
        mask = None
        cur = self.ch[sl]
        if cur != want:
            mask = list(map(_ne, cur, want))
            self.ch[sl] = want
        if fg is not None:
            cur = self.fg[sl]
            want = [fg] * n
            if cur != want:
                m = [c != fg for c in cur]
                mask = m if mask is None else list(map(_or, mask, m))
                self.fg[sl] = want
        if bg is not None:
            cur = self.bg[sl]
            want = [bg] * n
            if cur != want:
                m = [c != bg for c in cur]
                mask = m if mask is None else list(map(_or, mask, m))
                self.bg[sl] = want
        cur = self.at[sl]
        want = [at] * n
        if cur != want:
            m = [c != at for c in cur]
            mask = m if mask is None else list(map(_or, mask, m))
            self.at[sl] = want
        if mask is not None:
            d = self._dirty
            d[sl] = bytes(map(_or, d[sl], mask))

    def _run_seq(self, sl, want, fg, bg, at):
        """``_run`` for a contiguous slice where ``fg``/``bg``/``at`` may
        each be a list of one value per cell (a colour may also be None:
        keep, or one value)."""
        n = sl.stop - sl.start
        self._mend(sl.start, sl.stop)
        if _core is not None and self.use_core and _core.write_cells(
                self.ch, self.fg, self.bg, self.at, self._dirty, sl.start, 1, n,
                want, fg, bg, at, self._blind, True):
            return
        if fg is not None and type(fg) is not list:
            fg = [fg] * n if isinstance(fg, str) else list(fg)
        if bg is not None and type(bg) is not list:
            bg = [bg] * n if isinstance(bg, str) else list(bg)
        if type(at) is not list:
            at = [at] * n if isinstance(at, int) else list(at)
        if self._blind:
            self.ch[sl] = want
            if fg is not None:
                self.fg[sl] = fg
            if bg is not None:
                self.bg[sl] = bg
            self.at[sl] = at
            return
        if type(want) is not list:
            want = list(want)
        mask = None
        for lst, new in ((self.ch, want), (self.fg, fg), (self.bg, bg), (self.at, at)):
            if new is None:
                continue
            cur = lst[sl]
            if cur != new:
                m = list(map(_ne, cur, new))
                mask = m if mask is None else list(map(_or, mask, m))
                lst[sl] = new
        if mask is not None:
            d = self._dirty
            d[sl] = bytes(map(_or, d[sl], mask))

    # ---- bulk rows -----------------------------------------------------------
    #: Write ``cells``/``blit`` rows and alpha shadows with slice operations.
    #: False: ``cells`` and ``blit`` write through ``put`` cell by cell and
    #: shadows are darkened cell by cell, as before (the same cells).
    bulk = True

    def cells(self, x, y, chars, fg, bg, attr=0):
        """Write one row of cells from (x, y) rightwards in one operation.

        ``chars`` is a str, laid out as ``text`` lays it out (one column per
        narrow glyph, two for a wide one), or a sequence of one cell per
        column as a Screen's ``ch`` list holds them (a wide glyph followed
        by its ``""`` placeholder). ``fg``, ``bg`` and ``attr`` are each one
        value for the whole row or a sequence (list or tuple) of one value
        per column, as long as the row; a colour of None keeps the colour
        the cells have (a sequence holds colours, not None).

        The same rules as ``text``: clipped to the screen and the clip
        rect; a wide glyph cut by an edge, and the half of a wide glyph on
        the screen that the row cuts, become blanks; control characters are
        cleaned (``clean``); in frame mode nothing is compared or marked.
        A cell of a sequence that is not one glyph of width 1 or 2 with its
        placeholder (a lone mark, an orphan ``""``) becomes a blank.
        Raises ValueError when a sequence of values is not as long as the
        row. With ``Screen.bulk`` False the cells go through ``put`` one by
        one."""
        if not self._cy0 <= y < self._cy1:
            return
        if _core is not None and self.use_core and self.bulk and _core.cells_row(
                self.ch, self.fg, self.bg, self.at, self._dirty, x, y, chars,
                fg, bg, attr, (self._cx0, self._cy0, self._cx1, self._cy1),
                self.cols, self._blind):
            return
        if isinstance(chars, str):
            if not chars.isprintable():
                chars = chars.translate(_CONTROL_TABLE)
            if chars.isascii() or _narrow_str(chars):
                cs, plain = chars, True
            else:
                cs, plain = cells(chars), False
        else:
            cs, plain = _norm_cells(chars)
        n = len(cs)
        fseq = not (fg is None or isinstance(fg, str))
        bseq = not (bg is None or isinstance(bg, str))
        aseq = not isinstance(attr, int)
        if (fseq and len(fg) != n) or (bseq and len(bg) != n) or (aseq and len(attr) != n):
            raise ValueError("Screen.cells: a value sequence is not as long as "
                             "the row (%d cells)" % n)
        if not self.bulk:
            put = self.put
            for k in range(n):
                c = cs[k]
                if c:           # a wide glyph's put writes its placeholder
                    put(x + k, y, c, fg[k] if fseq else fg, bg[k] if bseq else bg,
                        attr[k] if aseq else attr)
            return
        r = self._clip_row(x, y, cs, plain)
        if r is None:
            return
        sl, want = r
        if not (fseq or bseq or aseq):
            self._run(sl, want, fg, bg, attr)
            return
        a = sl.start - y * self.cols - x
        e = a + sl.stop - sl.start
        if a or e != n:
            if fseq:
                fg = fg[a:e]
            if bseq:
                bg = bg[a:e]
            if aseq:
                attr = attr[a:e]
        self._run_seq(sl, want, fg, bg, attr)

    def blit(self, x, y, w, h, ch, fg, bg, at):
        """Copy a ``w`` by ``h`` block of cells to (x, y) from four flat
        row-major lists, cell (c, r) of the block at index ``r * w + c``:
        the ``ch``/``fg``/``bg``/``at`` lists of an off-screen ``Screen(w,
        h)``. Each row is written as ``cells`` writes it (clipped, wide
        glyphs repaired at the edges, frame mode respected). Raises
        ValueError when a list holds fewer than ``w * h`` cells."""
        if w <= 0 or h <= 0:
            return
        need = w * h
        if len(ch) < need or len(fg) < need or len(bg) < need or len(at) < need:
            raise ValueError("Screen.blit: the lists hold fewer than %d cells" % need)
        if x >= self._cx1 or x + w <= self._cx0:
            return
        cells_ = self.cells
        for yy in range(max(self._cy0, y), min(self._cy1, y + h)):
            a = (yy - y) * w
            e = a + w
            cells_(x, yy, ch[a:e], fg[a:e], bg[a:e], at[a:e])

    @staticmethod
    def fit(s, width, ellipsis=True):
        """Fit ``s`` into ``width`` display columns.

        Only shortens when it has to: a string that already fits comes back
        unchanged, so callers that pass a width their text fits inside never
        gain a stray ellipsis. With ``ellipsis`` (the default, matching the
        historical ``App._fit``) a real cut is marked with '…'; without it the
        string is hard-truncated. Measured with ``display_width``, so an
        East-Asian/emoji double-width glyph counts as the two cells it really
        occupies and is never split across the limit.
        """
        s = str(s)
        if width <= 0:
            return ""
        if s.isascii():
            if len(s) <= width:
                return s
            if ellipsis:
                return "…" if width == 1 else s[:width - 1] + "…"
            return s[:width]
        size = Screen.fit_cache
        if size:
            key = (s, width, ellipsis)
            got = _FIT_CACHE.get(key)
            if got is not None:
                return got
        if display_width(s) <= width:
            got = s
        elif ellipsis and width == 1:
            got = "…"
        else:
            keep = width - 1 if ellipsis else width
            out = []
            used = 0
            for t, cw in segments(s):
                if used + cw > keep:
                    break
                out.append(t)
                used += cw
            got = "".join(out) + ("…" if ellipsis else "")
        if size:
            if len(_FIT_CACHE) >= size:
                _FIT_CACHE.clear()
            _FIT_CACHE[key] = got
        return got

    #: Results of ``fit`` for non-ASCII strings kept, by (string, width,
    #: ellipsis): at most this many before they are dropped. 0: none kept.
    fit_cache = 2048

    def text(self, x, y, s, fg=None, bg=None, at=0, clip=None, ellipsis=False):
        """Draw ``s`` starting at (x, y).

        ``clip`` limits the string to that many display columns; ``ellipsis``
        marks a cut with '…' instead of hard-truncating. Both default to the
        historical behaviour (no clipping at all).

        Control characters in ``s`` are not drawn: see ``clean()``."""
        if _core is not None and self.use_core:
            if clip is not None:
                s = self.fit(clean(str(s)), clip, ellipsis=ellipsis)
            if _core.text_row(self.ch, self.fg, self.bg, self.at, self._dirty,
                              x, y, s, fg, bg, at,
                              (self._cx0, self._cy0, self._cx1, self._cy1),
                              self.cols, self._blind):
                return
        s = str(s)
        if not s.isprintable():
            s = s.translate(_CONTROL_TABLE)
        if clip is not None:
            s = self.fit(s, clip, ellipsis=ellipsis)
        if not self._cy0 <= y < self._cy1:
            return
        if s.isascii() or _str_info(s)[1]:
            # every code point is one narrow cell: nothing to repair here
            x0 = max(self._cx0, x)
            x1 = min(self._cx1, x + len(s))
            if x1 <= x0:
                return
            b = y * self.cols + x0
            self._run(slice(b, b + x1 - x0),
                      s[x0 - x:x1 - x] if self._blind else list(s[x0 - x:x1 - x]),
                      fg, bg, at)
        else:
            r = self._clip_row(x, y, cells(s), False)    # wide glyph = glyph + ""
            if r is not None:
                self._run(r[0], r[1], fg, bg, at)

    def _clip_row(self, x, y, cs, plain):
        """``(slice, glyphs)``: the part of the row of cells ``cs`` (a str
        of narrow glyphs when ``plain``, else a list of cells with ``""``
        placeholders) drawn from (x, y) that falls inside the clip, or None
        when none does. ``y`` is inside the clip already. Never half a wide
        glyph: a placeholder cut off at the left, or a glyph whose
        placeholder falls past the right edge, becomes a blank. The glyphs
        are a list, except a str slice in frame mode (slice assignment
        takes either)."""
        n = len(cs)
        x0 = max(self._cx0, x)
        x1 = min(self._cx1, x + n)
        if x1 <= x0:
            return None
        if plain:
            want = cs[x0 - x:x1 - x]
            if not self._blind and type(want) is str:
                want = list(want)       # compare mode compares lists
        else:
            want = cs[x0 - x:x1 - x]
            if want[0] == "":
                want[0] = " "
            if x1 - x < n and cs[x1 - x] == "":
                want[-1] = " "
        b = y * self.cols + x0
        return slice(b, b + x1 - x0), want

    def text_spans(self, x, y, spans, fg=None, bg=None, at=0, clip=None):
        """Draw styled spans (``console_ui.markup``) left to right from
        (x, y): each ``(text, fg, bg, at)`` in its own colours, a None
        colour falling back to ``fg`` / ``bg`` and the span's attributes
        added to ``at``. ``clip`` limits the total to that many display
        columns. Returns the columns drawn."""
        used = 0
        for text, sfg, sbg, sat in spans:
            if clip is not None:
                if clip - used <= 0:
                    break
                text = self.fit(text, clip - used, ellipsis=False)
            if text:
                self.text(x + used, y, text, sfg or fg, sbg or bg, at | sat)
                used += display_width(text)
        return used

    def text_center(self, x, y, w, s, fg=None, bg=None, at=0, clip=None, ellipsis=False):
        s = str(s)
        if clip is not None:
            s = self.fit(s, clip, ellipsis=ellipsis)
        self.text(x + max(0, (w - len(s)) // 2), y, s, fg, bg, at)

    def text_right(self, x, y, w, s, fg=None, bg=None, at=0, clip=None, ellipsis=False):
        s = str(s)
        if clip is not None:
            s = self.fit(s, clip, ellipsis=ellipsis)
        self.text(x + max(0, w - len(s)), y, s, fg, bg, at)

    def fill(self, x, y, w, h, ch=" ", fg=None, bg=None, at=0):
        cols = self.cols
        x0 = max(self._cx0, x)
        x1 = min(self._cx1, x + w)
        n = x1 - x0
        if n <= 0:
            return
        if not ch.isprintable():
            ch = ch.translate(_CONTROL_TABLE)
        if ch.isascii():
            row = [ch] * n
        elif _str_width(ch) != 2:
            # a glyph with no width of its own (a combining mark) fills
            # nothing: a cell must take one column
            row = [ch if _str_width(ch) else " "] * n
        else:
            row = [ch, ""] * ((n + 1) // 2)
            del row[n:]
            if row[-1] == ch:
                row[-1] = " "      # odd width: the last glyph would straddle
        y0 = max(self._cy0, y)
        y1 = min(self._cy1, y + h)
        if _core is not None and self.use_core and _core.fill_rows(
                self.ch, self.fg, self.bg, self.at, self._dirty, x0, y0, y1,
                row, fg, bg, at, cols, self._blind):
            return
        for yy in range(y0, y1):
            b = yy * cols + x0
            self._run(slice(b, b + n), row[:], fg, bg, at)

    def hline(self, x, y, w, ch, fg=None, bg=None):
        self.fill(x, y, w, 1, ch, fg, bg, 0)

    def vline(self, x, y, h, ch, fg=None, bg=None):
        cols = self.cols
        if not self._cx0 <= x < self._cx1:
            return
        y0 = max(self._cy0, y)
        y1 = min(self._cy1, y + h)
        n = y1 - y0
        if n <= 0:
            return
        if not ch.isprintable():
            ch = ch.translate(_CONTROL_TABLE)
        if not ch.isascii():
            w = _str_width(ch)
            if w == 2:
                # A glyph two cells wide: each row takes it as put() does,
                # the glyph and its placeholder where both fit the clip, a
                # blank where they do not. (One cell with the glyph alone
                # would make the terminal draw the rest of the row one
                # column to the right.)
                for yy in range(y0, y1):
                    self.put(x, yy, ch, fg, bg, 0)
                return
            if w == 0:
                ch = " "            # no width of its own: a cell takes one column
        b = y0 * cols + x
        self._run(slice(b, b + n * cols, cols), [ch] * n, fg, bg, 0)

    def rule(self, x, y, w, title=None, fg="border", bg="winBg", style="single",
             title_fg="title", align="left"):
        """Draw a one-row horizontal rule, optionally captioned.

            scr.rule(2, 4, 20, "Activity")      ->  ─ Activity ─────────

        ``title=None`` draws a plain unbroken rule. The caption is padded with
        one space on each side and sits one cell in from the near end for
        "left"/"right", or centred for "center"; it is clipped (with '…') so a
        long title can never eat the last rule cell. This is the ``frame="rule"``
        chrome from the density conventions: a titled frame that costs one row
        instead of a box's two rows and two columns.
        """
        if w <= 0:
            return
        b = BOX[style]
        self.hline(x, y, w, b["h"], fg, bg)
        if title is None:
            return
        label = self.fit(" %s " % title, w - 2, ellipsis=True)
        if not label.strip():
            return
        if align == "center":
            # same positioning as text_center, but the rule keeps both ends
            self.text_center(x, y, w, label, title_fg, bg, 0)
        elif align == "right":
            # same positioning as text_right over a width one cell short, so
            # the closing rule cell survives
            self.text_right(x, y, w - 1, label, title_fg, bg, 0)
        else:
            self.text(x + 1, y, label, title_fg, bg, 0)

    # ---- border joining -----------------------------------------------------
    @staticmethod
    def border_dirs(ch):
        """(up, down, left, right) bits for a box-drawing glyph, or None if
        ``ch`` is not one."""
        return _GLYPH_DIRS.get(ch)

    @staticmethod
    def merge_border(cur, new, style="single"):
        """Glyph that carries the lines of both ``cur`` and ``new``.

        Returns None when either character is not a box-drawing glyph — the
        caller then simply overwrites, which is the right answer for drawing a
        border over blank desktop or over text."""
        a = _GLYPH_DIRS.get(cur)
        b = _GLYPH_DIRS.get(new)
        if a is None or b is None:
            return None
        bits = (a[0] | b[0], a[1] | b[1], a[2] | b[2], a[3] | b[3])
        return JOIN.get(style, JOIN["single"]).get(bits, new)

    def put_border(self, x, y, glyph, fg=None, bg=None, at=0, join=False,
                   style="single"):
        """Write one border cell. ``glyph`` is a ``BOX[style]`` key ('h', 'tl',
        …) or a literal box-drawing character.

        With ``join`` the glyph already in the cell is merged with the new one
        (union of their four directions, looked up in ``JOIN``) instead of
        being overwritten — so a panel drawn one cell overlapping its
        neighbour turns the shared corners into ``┬``/``┴``/``├``/``┤``/``┼``
        rather than clobbering them."""
        ch = BOX[style].get(glyph, glyph)
        if join and self._in(x, y):
            merged = self.merge_border(self.ch[self._i(x, y)], ch, style)
            if merged is not None:
                ch = merged
        self.put(x, y, ch, fg, bg, at)

    def edges(self, x, y, w, h):
        """Decorate the perimeter *after* painting the content. Clipping
        cuts off edges without creating new ones at the clip boundary.
        No cell is reserved, even on a one-row or one-column surface."""
        x0, y0 = max(x, self._cx0), max(y, self._cy0)
        x1, y1 = min(x + w, self._cx1), min(y + h, self._cy1)
        if x0 >= x1 or y0 >= y1:
            return
        cols, at = self.cols, self.at
        dirty = None if self._blind else self._dirty

        def mark(start, end, step, flag):
            for i in range(start, end, step):
                if not at[i] & flag:
                    at[i] |= flag
                    if dirty is not None:
                        dirty[i] = 1

        if y == y0:
            mark(y * cols + x0, y * cols + x1, 1, EDGE_TOP)
        if y + h == y1:
            base = (y1 - 1) * cols
            mark(base + x0, base + x1, 1, EDGE_BOTTOM)
        if x == x0:
            mark(y0 * cols + x, y1 * cols + x, cols, EDGE_LEFT)
        if x + w == x1:
            mark(y0 * cols + x1 - 1, y1 * cols + x1 - 1, cols, EDGE_RIGHT)

    def box(self, x, y, w, h, fg="border", bg="winBg", style="single", join=False):
        if w < 2 or h < 2:
            return
        b = BOX[style]
        if not join:
            self.fill(x, y, w, h, " ", fg, bg, 0)
            # top and bottom line each one row write (corner, line, corner)
            mid = b["h"] * (w - 2)
            self.text(x, y, b["tl"] + mid + b["tr"], fg, bg, 0)
            self.text(x, y + h - 1, b["bl"] + mid + b["br"], fg, bg, 0)
            self.vline(x, y + 1, h - 2, b["v"], fg, bg)
            self.vline(x + w - 1, y + 1, h - 2, b["v"], fg, bg)
            return
        # Joining: clear only the interior, so a neighbour's border glyph in
        # the shared row/column is still there to merge with.
        self.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg, 0)
        for i in range(1, w - 1):
            self.put_border(x + i, y, "h", fg, bg, join=True, style=style)
            self.put_border(x + i, y + h - 1, "h", fg, bg, join=True, style=style)
        for j in range(1, h - 1):
            self.put_border(x, y + j, "v", fg, bg, join=True, style=style)
            self.put_border(x + w - 1, y + j, "v", fg, bg, join=True, style=style)
        self.put_border(x, y, "tl", fg, bg, join=True, style=style)
        self.put_border(x + w - 1, y, "tr", fg, bg, join=True, style=style)
        self.put_border(x, y + h - 1, "bl", fg, bg, join=True, style=style)
        self.put_border(x + w - 1, y + h - 1, "br", fg, bg, join=True, style=style)

    def box_divider(self, x, y, w, fg="border", bg="winBg", style="single", join=False):
        if not join:
            b = BOX[style]
            self.put(x, y, b["lt"], fg, bg)
            self.put(x + w - 1, y, b["rt"], fg, bg)
            self.hline(x + 1, y, w - 2, b["h"], fg, bg)
            return
        self.put_border(x, y, "lt", fg, bg, join=True, style=style)
        self.put_border(x + w - 1, y, "rt", fg, bg, join=True, style=style)
        for i in range(1, w - 1):
            self.put_border(x + i, y, "h", fg, bg, join=True, style=style)

    def shadow(self, x, y, w, h):
        """The drop shadow of a ``w`` by ``h`` box at (x, y): two columns to
        its right and one row below. With ``shadow_style`` "alpha" the cells
        there keep their glyphs in darkened colors; "solid" paints them flat
        in the ``shadow`` role."""
        if self.shadow_style == "alpha":
            for j in range(1, h):
                self._shade_span(x + w, x + w + 2, y + j)
            self._shade_span(x + 2, x + w + 2, y + h)
            return
        if self.bulk:
            # the same cells as one _shadow_cell each, written as rows
            self.fill(x + w, y + 1, 2, h, " ", "shadow", "shadow", 0)
            self.fill(x + 2, y + h, w - 2, 1, " ", "shadow", "shadow", 0)
            return
        for j in range(1, h + 1):
            self._shadow_cell(x + w, y + j)
            self._shadow_cell(x + w + 1, y + j)
        for i in range(2, w):
            self._shadow_cell(x + i, y + h)

    def _shade_span(self, x0, x1, y):
        """Darken cells ``x0 <= x < x1`` of row ``y``. A wide glyph the span
        cuts in half is blanked, as its halves cannot differ in color."""
        if not self._cy0 <= y < self._cy1:
            return
        x0, x1 = max(x0, self._cx0), min(x1, self._cx1)
        if x0 >= x1:
            return
        chl, fgl, bgl = self.ch, self.fg, self.bg
        a, e = self._i(x0, y), self._i(x1 - 1, y) + 1
        cut = []
        if chl[a] == "":
            cut += (a - 1, a)
        if e < self._i(self.cols - 1, y) + 1 and chl[e] == "":
            cut += (e - 1, e)
        for i in cut:
            chl[i] = " "
            if not self._blind:
                self._dirty[i] = 1
        if self.bulk:
            # Both colour slices mapped through a cache of shaded names
            # (C-speed lookups); a cell is dirty when either changed.
            cf, cb = fgl[a:e], bgl[a:e]
            try:
                nf = list(map(_SHADED.__getitem__, cf))
                nb = list(map(_SHADED.__getitem__, cb))
            except TypeError:               # an unhashable value in a cell
                nf = None
            if nf is not None:
                if cf != nf or cb != nb:
                    fgl[a:e] = nf
                    bgl[a:e] = nb
                    if not self._blind:
                        d = self._dirty
                        d[a:e] = bytes(map(_or, d[a:e],
                                           map(_or, map(_ne, cf, nf), map(_ne, cb, nb))))
                return
        for i in range(a, e):
            changed = False
            for colors in (fgl, bgl):
                c = colors[i]
                if isinstance(c, str) and not c.startswith(SHADE_MARK):
                    colors[i] = SHADE_MARK + c
                    changed = True
            if changed and not self._blind:
                self._dirty[i] = 1

    def _shadow_cell(self, x, y):
        if not (self._cx0 <= x < self._cx1 and self._cy0 <= y < self._cy1):
            return
        i = self._i(x, y)
        chl = self.ch
        if chl[i] == "":
            chl[i - 1] = " "
            if not self._blind:
                self._dirty[i - 1] = 1
        elif i + 1 < len(chl) and chl[i + 1] == "":
            chl[i + 1] = " "
            if not self._blind:
                self._dirty[i + 1] = 1
        if self._blind or (self.ch[i] != " " or self.fg[i] != "shadow"
                           or self.bg[i] != "shadow" or self.at[i] != 0):
            self.ch[i] = " "
            self.fg[i] = "shadow"
            self.bg[i] = "shadow"
            self.at[i] = 0
            if not self._blind:
                self._dirty[i] = 1

    # ---- ANSI render --------------------------------------------------------
    # Renderer switches (class attributes; set on the class or per instance).
    lean = True          # byte-lean SGR emission; False = verbose legacy stream
    #: Use the compiled accelerator for this screen when it is loaded
    #: (``console_ui.core_backend()``); False keeps the Python code.
    use_core = True
    _core_cc = None      # the accelerator's colour cache (render)
    #: Wire format of the lean stream: None is the current one, ``"2.14"``
    #: the bytes console_ui 2.14 sent (every frame opens with a cursor-home,
    #: none of the later savings). Set from ``CONUI_WIRE`` at import.
    wire = None
    use_rep = False      # REP (CSI n b) compression of glyph runs >= 5
    #: Carry the SGR state from one run to the next inside a frame: a run
    #: opens with the delta against what the frame last set, not with a
    #: full SGR. False: every run opens with a full SGR, as in 2.14.
    #: This and the three below are set from ``TERM`` and the
    #: ``CONUI_NO_*`` variables at import (``resolve_wire_features``).
    carry_sgr = True
    #: Move the cursor to a run the short way (a relative move where that
    #: is fewer bytes than the absolute one) and write through a gap of up
    #: to 4 unchanged cells instead of moving over it. False: every run is
    #: reached with an absolute ``ESC [ row ; col H``, as in 2.14.
    short_moves = True
    #: Erase a stretch of 8 or more blank cells (ECH, or EL at the right
    #: edge) instead of writing the blanks. Needs a terminal that erases
    #: with the current background colour. False: blanks are written, as
    #: in 2.14.
    use_erase = True
    #: Wrap a frame of ``sync_min`` characters or more in synchronized
    #: output (``ESC [ ? 2026 h`` ... ``ESC [ ? 2026 l``): a terminal that
    #: knows the mode shows the frame in one piece, the others ignore it.
    #: False: never, as in 2.14.
    sync_output = True
    sync_min = 2048
    plain = False        # ASCII chrome glyphs on the wire; set from env at import
    color_mode = None    # "truecolor" | "256" | "16"; set from env at import
    cursor = None        # hardware cursor (x, y) or None
    #: Shape of the hardware cursor: None (the default) leaves it to the
    #: terminal and sends nothing; 0-6 is a DECSCUSR shape (0 the terminal's
    #: default, 1/2 blinking/steady block, 3/4 underline, 5/6 bar), sent as
    #: ``CSI Ps SP q`` with the cursor when it changes (see ``render``).
    cursor_shape = None
    #: False keeps the terminal cursor hidden even when a widget parks it
    #: (``cursor`` set): only the caret the widget draws shows. Leave True
    #: for IMEs and screen readers, which follow the terminal cursor.
    hardware_cursor = True
    #: Phase of the drawn caret: False while a blinking caret is in its "off"
    #: half (``App.caret_blink``). ``widgets.draw_caret`` reads it.
    caret_on = True
    shadow_style = "alpha"      # "alpha" darkens what is below; "solid" covers it
    #: Counts what can change the cells or what the terminal shows without
    #: marking a cell dirty: every ``render``, ``begin_frame`` and
    #: ``resize``. ``App`` compares it to know that nothing happened between
    #: two of its frames (see ``App._compose``).
    _stamp = 0

    def reset_cursor_shape(self):
        """The bytes that give the terminal its own cursor shape back
        (``\\x1b[0 q``) when a shape was sent, else ""; the next frame sends
        ``cursor_shape`` again. For leaving the terminal (quit, suspend)."""
        if self._shape_sent is None:
            return ""
        self._shape_sent = None
        return "\x1b[0 q"

    def render(self, palette, full=False, mask=None):
        """Return an ANSI string that paints the current buffer.

        Only dirty cells are painted: each row is walked as runs of
        consecutive dirty cells, the cursor is positioned once per run and SGR
        is emitted only when fg/bg/attributes change within the run. Every
        cell is painted when ``full`` is true or no frame has been rendered
        since the last resize (``_prev is None``). A role the palette does
        not know and that is not a hex literal renders as black.

        ``mask`` (a bytearray of ``cols*rows`` flags) paints exactly the cells
        it flags instead — ``full`` and the dirty state are ignored, and the
        dirty state and ``_prev`` are left untouched. This is the hook for
        reveal effects (``App.intro``): compose the frame once, then emit it
        in several passes with different masks; the regular bookkeeping is
        settled by the caller afterwards.

        **Lean stream** (``Screen.lean``, default True). A blank cell whose
        attributes carry no visible line or reverse video and whose background is
        the terminal's current one emits no SGR at all (its foreground is
        invisible); when only colours change inside a run a fg-only / bg-only
        delta is sent instead of a full reset; glyph spans are joined; one
        ``\\x1b[0m`` closes the frame. The painted cells are identical to the
        verbose stream (``lean = False`` reproduces the historical bytes),
        only the wire size differs — about 8x smaller on a dotted-desktop
        keyframe. ``Screen.use_rep`` (default False) additionally folds runs
        of >= 5 identical narrow glyphs into ``\\x1b[nb`` (REP): whole cells
        only, so a glyph that carries a combining mark stays out of the
        fold. It is off by default: looking for the repeats costs a fifth
        to a quarter of a keyframe's render time, and the terminal has to
        know REP.

        The four switches below are class attributes set at import from
        ``TERM`` and the ``CONUI_NO_*`` variables (``resolve_wire_features``):
        all on for a terminal of today, all off for a VT100, ANSI.SYS or
        ``dumb`` one, all but the erase under ``screen``.

        **Carried SGR state** (``Screen.carry_sgr``, default True). The
        colours and attributes a frame has set stay known from one run to
        the next, so a run opens with what differs from them, often with
        nothing. An attribute change is sent as its own on/off parameters
        (``1``/``22``, ``4``/``24``, ...) together with the colours that
        differ, in one sequence, unless the full SGR is shorter. The state
        is not known when a frame starts: its first run opens with a full
        SGR. ``carry_sgr = False``: every run opens with a full SGR and an
        attribute change is a full SGR, as in 2.14.

        **Short moves** (``Screen.short_moves``, default True). A run is
        reached with the fewest bytes: ``\\x1b[nC`` from the run before it
        on the same row, ``\\x1b[rd`` when only the row differs, else the
        absolute ``\\x1b[r;cH``, whose column is left out for column 1
        (``_move``). A gap of up to 4 unchanged ASCII cells that the colours
        in force paint as they are is written again instead of moved over
        (never under a ``mask``, and never a cell under a picture of
        ``graphic``: writing there would take a sixel picture off the
        cell). A relative move is used only where the
        column is certain: after a run whose text was ASCII, one character
        a cell, and that did not reach the right edge. Terminals do not all
        agree how many columns anything else takes (an emoji with a
        selector, a flag, a skin tone, an East Asian ambiguous character, a
        wide glyph), so after such a run the next one, and the hardware
        cursor, are reached with the absolute ``\\x1b[r;cH``, and no gap is
        written through. The hardware cursor is otherwise placed the same
        way, with no bytes at all when the cells left it in place. No line
        feed is sent.
        ``short_moves = False``: every run and the cursor get
        ``\\x1b[r;cH``, as in 2.14.

        **Erase** (``Screen.use_erase``; not under ``screen`` nor on an
        old terminal). A stretch of 8 or more blank cells is
        erased instead of written, where that is shorter: ECH and a step
        over it inside a run, ECH alone at the end of a run, EL when the
        run reaches the right edge. An erased cell takes the background in
        force, so this is done only while no underline, reverse or strike
        is in force, and it needs a terminal that erases with the current
        background colour. ``use_erase = False``: blanks are written, as in
        2.14.

        **Synchronized output** (``Screen.sync_output``, default True). A
        frame of ``Screen.sync_min`` (2048) characters or more is sent
        between ``\\x1b[?2026h`` and ``\\x1b[?2026l``, so a terminal that
        knows the mode shows it in one piece; smaller frames are not
        wrapped. ``sync_output = False``: never, as in 2.14.

        **Colour mode** (``Screen.color_mode``: ``"truecolor"``, ``"256"`` or
        ``"16"``) is resolved once at import from the environment —
        ``CONUI_COLORS`` wins, else ``COLORTERM`` truecolor/24bit, else a
        ``TERM`` of linux/vt100/dumb gives 16; default truecolor, also for
        ``TERM=xterm-256color`` (``resolve_color_mode`` says why: set
        ``CONUI_COLORS=256`` for 256). 256 maps every colour to the nearest
        xterm-256 index (6x6x6 cube plus grey ramp, ``38;5;n``/``48;5;n``),
        16 to the nearest of the standard colours (``30-37``/``90-97`` and
        ``40-47``/``100-107``).

        **Hardware cursor** (``Screen.cursor = (x, y)`` or None): when set the
        frame ends with ``\\x1b[?25h`` (first time) and a CUP to that cell
        whenever anything was painted or the cursor moved; the transition
        back to None emits ``\\x1b[?25l`` once. ``Screen.cursor_shape``
        (0-6) goes out with it as ``\\x1b[Ps q`` when it changed since the
        last one sent (not while the cursor is hidden); back to None sends
        ``\\x1b[0 q`` once. None throughout sends nothing new.

        **Nothing to send**: a lean frame with no dirty cell, no cursor
        change and no picture to draw or take down is the empty string
        (``App`` then writes nothing). ``Screen.wire = "2.14"``
        (``CONUI_WIRE=2.14``) keeps the lean stream of console_ui 2.14 byte
        for byte: every frame, an unchanged one too, opens with
        ``\\x1b[H``. The verbose stream (``lean = False``) is unchanged.

        **Wide glyphs**: a double-width glyph occupies two cells — the glyph
        in the first, the zero-width placeholder ``""`` in the second, which
        render skips — so the terminal's own advance keeps the row aligned.
        Combining marks are appended to the glyph of the cell before them.

        **Hyperlinks** (``link``; ``hyperlinks`` on): after the cells, from
        either renderer, a pass in Python sends the cells of every link
        span the frame painted again inside ``ESC ] 8 ; ; url ESC \\`` ...
        ``ESC ] 8 ; ; ESC \\``, each run reached with ``ESC [ r ; c H`` and
        opened with a full SGR, and closes with ``ESC [ 0 m``. Cells drawn
        over since their link was recorded lose it; the cells of a link
        that is new since the last frame, or gone from it, are painted in
        this one. With no link now and none shown, all this costs one test
        and the bytes are those of a screen without links.
        """
        self._stamp += 1
        mode = self.color_mode or "truecolor"
        # SGR strings depend only on (fg, bg, at), the palette and the colour
        # mode, so the cache lives on the instance and survives frames. It is
        # dropped when the palette object changes (App.set_theme swaps the
        # dict) or, for a plain dict, when its contents differ from a shallow
        # snapshot. Other palette-like objects (intro.FadePalette) are keyed
        # by identity only.
        if palette is not self._sgr_pal or mode != self._sgr_mode or (
                self._sgr_snap is not None and palette != self._sgr_snap):
            self._sgr_pal = palette
            self._sgr_mode = mode
            self._sgr_snap = dict(palette) if isinstance(palette, dict) else None
            self._sgr_cache = {}
            self._fg_cache = {}
            self._bg_cache = {}
            self._fgbg_cache = {}
            self._fgp_cache = {}
            self._bgp_cache = {}
            self._pair_rest = self._sgr_rest = 0
            self._core_cc = None
        # Roles are a few dozen names, but a picture (widgets_image.Image)
        # paints literal hex colours, thousands of them, and different ones
        # after every resize and every frame of an animation. No cache grows
        # past the cap (SGR_CACHE_MAX): a full one keeps nothing more and is
        # dropped here, alone; the strings are rebuilt on demand and come
        # out the same. The two caches keyed by more than one colour rest
        # after that (SGR_CACHE_REST).
        cap = self.SGR_CACHE_MAX
        if len(self._fgp_cache) >= cap:
            self._fgp_cache = {}
        if len(self._bgp_cache) >= cap:
            self._bgp_cache = {}
        if len(self._fg_cache) >= cap:
            self._fg_cache = {}
        if len(self._bg_cache) >= cap:
            self._bg_cache = {}
        if len(self._fgbg_cache) >= cap:
            self._fgbg_cache = {}
            self._pair_rest = self.SGR_CACHE_REST
        if len(self._sgr_cache) >= cap:
            self._sgr_cache = {}
            self._sgr_rest = self.SGR_CACHE_REST
        pair_rests = self._pair_rest
        if pair_rests:
            self._pair_rest = pair_rests - 1
        sgr_rests = self._sgr_rest
        if sgr_rests:
            self._sgr_rest = sgr_rests - 1
        sgr_cache = self._sgr_cache
        fg_cache = self._fg_cache
        bg_cache = self._bg_cache
        fgbg_cache = self._fgbg_cache
        fgp_cache = self._fgp_cache
        bgp_cache = self._bgp_cache

        def rgb(role):
            return resolve_color(palette, role)

        if mode == "256":
            def fg_param(role):
                return "38;5;%d" % nearest_256(rgb(role))

            def bg_param(role):
                return "48;5;%d" % nearest_256(rgb(role))
        elif mode == "16":
            def fg_param(role):
                n = nearest_16(rgb(role))
                return "%d" % (30 + n if n < 8 else 82 + n)

            def bg_param(role):
                n = nearest_16(rgb(role))
                return "%d" % (40 + n if n < 8 else 92 + n)
        else:
            def fg_param(role):
                return "38;2;%d;%d;%d" % rgb(role)

            def bg_param(role):
                return "48;2;%d;%d;%d" % rgb(role)

        # One parameter string per colour: every sequence below is joined
        # from these, so a pair or a full sequence that is not in its cache
        # costs two lookups and a join, not two colour conversions.
        def fgp(fg):
            p = fg_param(fg)
            if len(fgp_cache) < cap:
                fgp_cache[fg] = p
            return p

        def bgp(bg):
            p = bg_param(bg)
            if len(bgp_cache) < cap:
                bgp_cache[bg] = p
            return p

        def sgr_new(fg, bg, at):
            s = "\x1b[0;" + (fgp_cache.get(fg) or fgp(fg)) + ";" + (
                bgp_cache.get(bg) or bgp(bg)) + "m"
            if at:
                for flag, code in _ATTR_SGR:
                    if at & flag:
                        s += code
            return s

        if sgr_rests:
            sgr = sgr_new
        else:
            def sgr(fg, bg, at):
                key = (fg, bg, at)
                s = sgr_cache.get(key)
                if s is None:
                    s = sgr_new(fg, bg, at)
                    if len(sgr_cache) < cap:
                        sgr_cache[key] = s
                return s

        def sgr_fg(fg):
            s = fg_cache.get(fg)
            if s is None:
                s = "\x1b[" + (fgp_cache.get(fg) or fgp(fg)) + "m"
                if len(fg_cache) < cap:
                    fg_cache[fg] = s
            return s

        def sgr_bg(bg):
            s = bg_cache.get(bg)
            if s is None:
                s = "\x1b[" + (bgp_cache.get(bg) or bgp(bg)) + "m"
                if len(bg_cache) < cap:
                    bg_cache[bg] = s
            return s

        if pair_rests:
            def sgr_fgbg(fg, bg):
                return "\x1b[" + (fgp_cache.get(fg) or fgp(fg)) + ";" + (
                    bgp_cache.get(bg) or bgp(bg)) + "m"
        else:
            def sgr_fgbg(fg, bg):
                key = (fg, bg)
                s = fgbg_cache.get(key)
                if s is None:
                    s = "\x1b[" + (fgp_cache.get(fg) or fgp(fg)) + ";" + (
                        bgp_cache.get(bg) or bgp(bg)) + "m"
                    if len(fgbg_cache) < cap:
                        fgbg_cache[key] = s
                return s

        if mask is not None:
            every = False
            dirty = mask
        else:
            every = full or self._prev is None
            dirty = self._dirty
        todo = ()
        pics = None                         # cells under a picture, if any
        chl, fgl, bgl, atl = self.ch, self.fg, self.bg, self.at
        cols = self.cols
        # The 2.14 wire and the verbose stream open every frame with a
        # cursor-home; the current wire sends nothing it does not need.
        home = self.wire == WIRE_2_14 or not self.lean
        out = ["\x1b[H"] if home else []
        links = False
        if self.links or self._links_shown:
            # hyperlinks (see link): settle them before the cells go out
            links = self._links_frame(every, dirty, mask)
        if mask is None and self.edge_protocol == "kitty" and self.graphics_enabled and not self.plain:
            self._side_graphics(palette)
        if mask is None and (self._gfx_now or self._gfx_shown or self._gfx_stale):
            pre, todo = self._graphics_before(every)
            out.extend(pre)
            dirty = self._dirty             # a picture taken down marks cells
            if self._gfx_shown or todo:
                pics = self._picture_cells(todo)
        last = None                         # where the cells left the cursor
        if self.lean:
            if self.wire == WIRE_2_14:
                self._render_lean_214(out, every, dirty, sgr, sgr_fg, sgr_bg, sgr_fgbg)
            else:
                r = None
                if _core is not None and self.use_core:
                    cc = self._core_cc
                    if cc is None:
                        cc = self._core_cc = _core.Colours(mode, SHADOW_KEEP, cap)
                    r = _core.render_lean_py(
                        chl, fgl, bgl, atl, dirty, cols, self.rows, every,
                        mask is None, pics, self.use_rep, self.carry_sgr,
                        self.short_moves, self.use_erase, fgp_cache, bgp_cache,
                        fgp, bgp, cc, palette)
                if r is None:
                    last = self._render_lean(out, every, dirty, sgr, sgr_fg, sgr_bg,
                                             sgr_fgbg, mask is None, pics)
                else:
                    if r[0]:
                        out.append(r[0])
                    last = r[1]
        else:
            for y in range(self.rows):
                base = y * cols
                end = base + cols
                x = base
                while x < end:
                    if every:
                        run_end = end
                    else:
                        x = dirty.find(1, x, end)
                        if x < 0:
                            break
                        run_end = dirty.find(0, x, end)
                        if run_end < 0:
                            run_end = end
                    out.append("\x1b[%d;%dH" % (y + 1, x - base + 1))
                    cfg = cbg = cat = None
                    for i in range(x, run_end):
                        fg = fgl[i]
                        bg = bgl[i]
                        at = atl[i]
                        if fg != cfg or bg != cbg or at != cat:
                            out.append(sgr(fg, bg, at))
                            cfg, cbg, cat = fg, bg, at
                        out.append(chl[i])
                    out.append("\x1b[0m")
                    x = run_end
        if links and self._links_emit(out, every, dirty, mask, pics, sgr):
            last = None                     # the links moved the cursor
        if todo:
            self._graphics_after(todo, out)
            last = None                     # a picture moved the cursor
        if mask is None:
            self._dirty = bytearray(len(chl))
            self._prev = True  # sentinel: a frame has been rendered since resize
        # Hardware cursor: show + place when set (and something was painted
        # or it moved), hide once on the transition back to None.
        cur = self.cursor if self.hardware_cursor else None
        if cur is not None:
            painted = len(out) > (1 if home else 0)
            if not self._cursor_shown:
                out.append("\x1b[?25h")
                self._cursor_shown = True
                painted = True
            shape = self.cursor_shape
            if shape != self._shape_sent and (shape is None or (
                    type(shape) is int and 0 <= shape <= 6)):
                # DECSCUSR, only when it changes; None is the default (0) again
                out.append("\x1b[%d q" % (shape or 0))
                self._shape_sent = shape
            if painted or cur != self._cursor_at:
                if last is None:
                    out.append("\x1b[%d;%dH" % (cur[1] + 1, cur[0] + 1))
                else:
                    # from where the last run left the cursor: often there
                    out.append(_move(last[0], last[1], cur[0], cur[1]))
            self._cursor_at = cur
        elif self._cursor_shown:
            out.append("\x1b[?25l")
            self._cursor_shown = False
            self._cursor_at = None
        if not out:
            return ""                       # nothing changed: nothing to send
        s = "".join(out)
        if self.plain:
            s = s.translate(PLAIN_TABLE)
        if self.sync_output and not home and len(s) >= self.sync_min:
            # a large frame is shown in one piece by a terminal that knows
            # synchronized output; the others ignore the two sequences
            return "".join(("\x1b[?2026h", s, "\x1b[?2026l"))
        return s

    def _render_lean(self, out, every, dirty, sgr, sgr_fg, sgr_bg, sgr_fgbg,
                     through=True, pics=None):
        """Lean emission of the current wire (see ``render``). Appends to
        ``out``. ``through`` allows writing through a short gap of clean
        cells (never for a ``mask``, which names the cells to paint).
        ``pics`` flags the cells under a picture (``_picture_cells``): a
        gap that holds one is moved over, never written through.
        Returns the cursor position ``(x, y)`` the stream leaves the
        terminal in, or None when that is not known (``short_moves`` off,
        nothing sent, or ``_run_end_x`` cannot tell)."""
        chl, fgl, bgl, atl = self.ch, self.fg, self.bg, self.at
        cols = self.cols
        rep = self.use_rep
        carry = self.carry_sgr
        short = self.short_moves
        through = through and short
        # Blanks are erased where that is shorter (see _erase_end). Inside
        # a run REP, when it is on, is shorter still and takes them.
        erase = self.use_erase
        emid = erase and not rep
        join = "".join
        app = out.append
        n0 = len(out)
        # The terminal's SGR state: the colour roles and attributes this
        # frame last set. Not known at the start of a frame (cat < 0): the
        # first cell then gets a full SGR. Without carry_sgr every run
        # starts like that.
        cfg = cbg = _NO_STATE
        cat = -1
        # The last run sent: it left the cursor on cell ``le`` (a buffer
        # index: the cell after the run, or the first of the blanks erased
        # at its end) of row ``ly``; ``lplain`` says its text was ASCII,
        # one character per cell, the only text whose width every terminal
        # agrees on. ly < 0: no run yet, or short_moves is off.
        le = 0
        ly = -1
        lplain = False
        if every:
            rows = range(self.rows)
        else:
            # only the rows from the first to the last dirty cell
            x = dirty.find(1)
            if x < 0:
                return None                 # nothing is dirty: nothing to send
            rows = range(x // cols, min(self.rows, dirty.rfind(1) // cols + 1))
        for y in rows:
            base = y * cols
            end = base + cols
            x = base if every else dirty.find(1, base, end)
            while x >= 0:
                # A run: the dirty cells x <= i < run_end.
                if every:
                    run_end = end
                else:
                    run_end = dirty.find(0, x, end)
                    if run_end < 0:
                        run_end = end
                if chl[x] == "":
                    # A run never starts on the placeholder of a wide glyph:
                    # it sends nothing, so the cells after it would land one
                    # column to the left. The glyph's own cell paints both.
                    x += 1
                    if x >= run_end:
                        x = -1 if run_end >= end else dirty.find(1, run_end, end)
                        continue
                # Move to the run. (_move says the same; the two usual cases
                # are written out.)
                if ly == y:
                    if lplain and chl[le] != "":
                        d = x - le                  # same row, to the right
                        app(_CUF[d] if d < 256 else "\x1b[%dC" % d)
                    else:
                        app("\x1b[%d;%dH" % (y + 1, x - base + 1))
                elif ly < 0:
                    if short:
                        app(_move(None, None, x - base, y))
                    else:
                        app("\x1b[%d;%dH" % (y + 1, x - base + 1))
                else:
                    col = x - base
                    d = col - (le - ly * cols)
                    if col and -2 < d < 2:      # else CUP is never longer
                        app(_move(_run_end_x(chl, cols, le, ly, lplain), ly, col, y))
                    else:
                        app(_move(None, None, col, y))
                # The first cell opens the run: a full SGR when the state is
                # not known, else only what differs from the carried state.
                fg = fgl[x]
                bg = bgl[x]
                at = atl[x]
                if cat < 0 or not carry:
                    app(sgr(fg, bg, at))
                    cfg, cbg, cat = fg, bg, at
                elif at == cat:
                    # the usual case, kept short: colours only
                    if bg == cbg:
                        if fg != cfg and (chl[x] != " " or at & _VISIBLE_ON_BLANK):
                            app(sgr_fg(fg))
                            cfg = fg
                    elif fg == cfg or (chl[x] == " " and not (at & _VISIBLE_ON_BLANK)):
                        app(sgr_bg(bg))
                        cbg = bg
                    else:
                        app(sgr_fgbg(fg, bg))
                        cfg, cbg = fg, bg
                elif chl[x] != " " or (at | cat) & _VISIBLE_ON_BLANK:
                    app(_sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at))
                    cfg, cbg, cat = fg, bg, at
                elif bg != cbg:
                    # a blank shows its background only (see the loop)
                    if x + 1 < run_end and atl[x + 1] == at and chl[x + 1] != " ":
                        fg = fgl[x + 1]
                        app(_sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at))
                        cfg, cbg, cat = fg, bg, at
                    else:
                        new = sgr_bg(bg)
                        if new != sgr_bg(cbg):
                            app(new)
                        cbg = bg
                s = x               # start of the pending glyph span
                scat = cat          # the attributes in force for that span
                i0 = x + 1
                plain = True        # ASCII so far, one character per cell
                while True:
                    for i in range(i0, run_end):
                        bg = bgl[i]
                        at = atl[i]
                        fg = fgl[i]
                        if bg == cbg:
                            if at == cat:
                                if fg == cfg or (chl[i] == " " and not (at & _VISIBLE_ON_BLANK)):
                                    continue
                                new = sgr_fg(fg)            # fg-only delta
                                cfg = fg
                            elif chl[i] == " " and not ((at | cat) & _VISIBLE_ON_BLANK):
                                continue    # invisible blank, attrs irrelevant
                            elif carry:
                                # attributes change on a cell that shows them
                                new = _sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at)
                                cfg, cat = fg, at
                            else:
                                new = sgr(fg, bg, at)
                                cfg, cat = fg, at
                        elif at == cat:
                            if fg == cfg or (chl[i] == " " and not (at & _VISIBLE_ON_BLANK)):
                                new = sgr_bg(bg)
                            else:
                                new = sgr_fgbg(fg, bg)
                                cfg = fg
                            cbg = bg
                        elif not carry:
                            new = sgr(fg, bg, at)
                            cfg, cbg, cat = fg, bg, at
                        elif chl[i] != " " or (at | cat) & _VISIBLE_ON_BLANK:
                            new = _sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at)
                            cfg, cbg, cat = fg, bg, at
                        elif i + 1 < run_end and atl[i + 1] == at and chl[i + 1] != " ":
                            # A blank, but the glyph after it has its
                            # attributes, which are not the terminal's: set
                            # everything here, once, with that glyph's
                            # foreground (the blank's own does not show).
                            fg = fgl[i + 1]
                            new = _sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at)
                            cfg, cbg, cat = fg, bg, at
                        else:
                            # A blank shows its background only: the
                            # attributes stay as they are.
                            new = sgr_bg(bg)
                            if new == sgr_bg(cbg):
                                cbg = bg
                                continue
                            cbg = bg
                        if i > s:
                            t = join(chl[s:i])
                            if plain and not (t.isascii() and len(t) == i - s):
                                plain = False
                            if i - s >= 5:
                                if emid and not scat & _VISIBLE_ON_BLANK and _SP8 in t:
                                    t = _ERASE_RE.sub(_erase_sub, t)
                                if rep:
                                    t = _REP_RE.sub(_rep_cells, t)
                            app(t)
                        app(new)
                        s = i
                        scat = cat
                    t = join(chl[s:run_end])
                    if plain and not (t.isascii() and len(t) == run_end - s):
                        plain = False
                    # Write through a gap of 1 to 4 clean cells to the next
                    # dirty one when that takes no SGR and no more bytes
                    # than the move over it: every gap cell is one ASCII
                    # character that the state in force paints as it is,
                    # and the run so far leaves no doubt about the column:
                    # it is ASCII (as for a relative move, see _run_end_x). A gap cell
                    # under a picture is left alone: only cells that
                    # changed are written there, and those make a picture
                    # that cannot stand it be drawn again.
                    if run_end >= end:
                        nx = -1
                    else:
                        nx = dirty.find(1, run_end + 1, end)
                        if (nx >= 0 and nx - run_end <= 4 and through and plain
                                and (pics is None or pics.find(1, run_end, nx) < 0)):
                            for i in range(run_end, nx):
                                c = chl[i]
                                if len(c) != 1 or c > "\x7f" or bgl[i] != cbg:
                                    break
                                at = atl[i]
                                if at == cat:
                                    if fgl[i] != cfg and (c != " " or at & _VISIBLE_ON_BLANK):
                                        break
                                elif c != " " or (at | cat) & _VISIBLE_ON_BLANK:
                                    break
                            else:
                                if run_end - s >= 5:
                                    if emid and not scat & _VISIBLE_ON_BLANK and _SP8 in t:
                                        t = _ERASE_RE.sub(_erase_sub, t)
                                    if rep:
                                        t = _REP_RE.sub(_rep_cells, t)
                                app(t)
                                s = i0 = run_end
                                run_end = dirty.find(0, nx, end)
                                if run_end < 0:
                                    run_end = end
                                continue
                    # The run ends here. Blanks at its end are erased
                    # without a move after them: the cursor stays ``back``
                    # cells short of the end of the run.
                    back = 0
                    if run_end - s >= 5:
                        if erase and not scat & _VISIBLE_ON_BLANK and _SP8 in t:
                            t, back = _erase_end(t, run_end >= end, emid)
                        if rep:
                            t = _REP_RE.sub(_rep_cells, t)
                    app(t)
                    break
                if short:
                    le, ly, lplain = run_end - back, y, plain
                x = nx
        if len(out) > n0:
            app("\x1b[0m")
        if ly < 0:
            return None
        fx = _run_end_x(chl, cols, le, ly, lplain)
        return None if fx is None else (fx, ly)

    def _render_lean_214(self, out, every, dirty, sgr, sgr_fg, sgr_bg, sgr_fgbg):
        """The lean emission of console_ui 2.14, kept as it was for
        ``wire = "2.14"``: do not change it. Appends to ``out``."""
        chl, fgl, bgl, atl = self.ch, self.fg, self.bg, self.at
        cols = self.cols
        glyphs = _glyphs_rep if self.use_rep else _glyphs
        app = out.append
        n0 = len(out)
        for y in range(self.rows):
            base = y * cols
            end = base + cols
            x = base
            while x < end:
                if every:
                    run_end = end
                else:
                    x = dirty.find(1, x, end)
                    if x < 0:
                        break
                    run_end = dirty.find(0, x, end)
                    if run_end < 0:
                        run_end = end
                app("\x1b[%d;%dH" % (y + 1, x - base + 1))
                # The first cell opens the run with a full SGR.
                cfg = fgl[x]
                cbg = bgl[x]
                cat = atl[x]
                app(sgr(cfg, cbg, cat))
                s = x               # start of the pending glyph span
                for i in range(x + 1, run_end):
                    bg = bgl[i]
                    at = atl[i]
                    fg = fgl[i]
                    if bg == cbg:
                        if at == cat:
                            if fg == cfg or (chl[i] == " " and not (at & _VISIBLE_ON_BLANK)):
                                continue
                            # fg-only delta
                            if i > s:
                                app(glyphs(chl, s, i))
                            app(sgr_fg(fg))
                            cfg = fg
                            s = i
                            continue
                        if chl[i] == " " and not ((at | cat) & _VISIBLE_ON_BLANK):
                            continue        # invisible blank, attrs irrelevant
                    elif at == cat:
                        if i > s:
                            app(glyphs(chl, s, i))
                        if fg == cfg or (chl[i] == " " and not (at & _VISIBLE_ON_BLANK)):
                            app(sgr_bg(bg))
                        else:
                            app(sgr_fgbg(fg, bg))
                            cfg = fg
                        cbg = bg
                        s = i
                        continue
                    # attrs changed on a visible cell: full SGR
                    if i > s:
                        app(glyphs(chl, s, i))
                    app(sgr(fg, bg, at))
                    cfg, cbg, cat = fg, bg, at
                    s = i
                app(glyphs(chl, s, run_end))
                x = run_end
        if len(out) > n0:
            app("\x1b[0m")


#: SGR state "not known" for the colours (never equals a role).
_NO_STATE = object()

# (flag, SGR parameter that sets it, SGR parameter that clears it), in the
# order of _ATTR_SGR. 22 clears BOLD and DIM together.
_ATTR_PARAM = (
    (BOLD, "1", "22"),
    (UNDERLINE, "4", "24"),
    (ITALIC, "3", "23"),
    (REVERSE, "7", "27"),
    (DIM, "2", "22"),
    (BLINK, "5", "25"),
    (STRIKE, "9", "29"),
    (EDGE_TOP, "53", "55"),
)
_ATTR_DELTA = {}


def _attr_params(cat, at):
    """SGR parameters that turn the attribute set ``cat`` into ``at``:
    the clearing ones first, then the setting ones, each group in the order
    of ``_ATTR_PARAM``, joined with ";". 22 clears BOLD and DIM together,
    so whichever of the two stays is set again. Empty when ``cat == at``."""
    key = (cat, at)
    s = _ATTR_DELTA.get(key)
    if s is None:
        if cat & EDGE_BOTTOM:
            cat = (cat & ~EDGE_BOTTOM) | UNDERLINE
        if at & EDGE_BOTTOM:
            at = (at & ~EDGE_BOTTOM) | UNDERLINE
        off = cat & ~at
        on = at & ~cat
        if off & (BOLD | DIM):
            on |= at & (BOLD | DIM)
        ps = []
        for flag, _set, clear in _ATTR_PARAM:
            if off & flag and clear not in ps:
                ps.append(clear)
        for flag, set_, _clear in _ATTR_PARAM:
            if on & flag:
                ps.append(set_)
        s = _ATTR_DELTA[key] = ";".join(ps)
    return s


def _sgr_to(sgr, sgr_fg, sgr_bg, cfg, cbg, cat, fg, bg, at):
    """The SGR bytes that take a terminal showing colour roles ``cfg`` /
    ``cbg`` and attributes ``cat`` to ``fg`` / ``bg`` / ``at``: one sequence
    with the attribute parameters (``_attr_params``), then the foreground,
    then the background, each only when it differs (two roles of one colour
    do not differ); the full SGR when that is shorter; "" when nothing
    differs. ``sgr``, ``sgr_fg`` and ``sgr_bg`` are render()'s cached
    string builders."""
    parts = []
    if at != cat:
        delta = _attr_params(cat, at)
        if delta:
            parts.append(delta)
    if fg != cfg:
        f = sgr_fg(fg)
        if f != sgr_fg(cfg):
            parts.append(f[2:-1])
    if bg != cbg:
        b = sgr_bg(bg)
        if b != sgr_bg(cbg):
            parts.append(b[2:-1])
    if not parts:
        return ""
    new = "\x1b[" + ";".join(parts) + "m"
    full = sgr(fg, bg, at)
    return full if len(full) < len(new) else new


def _run_end_x(chl, cols, le, ly, plain):
    """The column the cursor is in after a run that ended before cell
    ``le`` (a buffer index) of row ``ly``, or None when it cannot be told
    for sure. ``plain``: the text sent for the run was ASCII, one character
    for each of its cells. Not sure: the run reached the right edge (the
    terminal holds the cursor in the last column); it was not plain
    (terminals do not all agree how many columns a character outside ASCII
    takes: an emoji with a selector or a skin tone, a flag, an East Asian
    ambiguous character, a wide glyph; counting code points does not tell);
    the cell after it is the second half of a wide glyph. After None only
    an absolute move is safe."""
    if not plain or le >= (ly + 1) * cols or chl[le] == "":
        return None
    return le - ly * cols


_SP8 = " " * 8
_ERASE_RE = re.compile(" {8,}")


def _erase_sub(m):
    """A stretch of blanks with more of the run after it: erase and step
    over it, ``ESC [ n X`` ``ESC [ n C``, when that is fewer characters
    than the blanks (9, and 11 or more). A blank that carries a combining
    mark (the next character has no width) is not part of the stretch."""
    a, e = m.span()
    n = e - a
    s = m.string
    if e < len(s) and s[e] >= "̀" and _char_width(s[e]) == 0:
        return _ech_cuf(n - 1) + " "
    return _ECH_CUF[n] if n < 256 else _ech_cuf(n)


def _ech_cuf(n):
    seq = "\x1b[%dX\x1b[%dC" % (n, n)
    return seq if len(seq) < n else " " * n


_ECH_CUF = [_ech_cuf(_n) for _n in range(256)]


def _erase_end(t, edge, mid):
    """Erase forms for the text ``t`` of the last glyph span of a run, all
    blanks of which are plain: no underline, reverse or strike is in force,
    so an erased cell, which takes the background in force, looks like a
    written blank. Returns ``(text, back)``.

    A stretch of 8 or more blanks at the end of the run becomes
    ``ESC [ K`` when the run reaches the right edge (``edge``), else
    ``ESC [ n X``; no move follows, so the cursor stays ``back`` = n cells
    short of the end of the run. With ``mid`` the stretches inside the text
    are erased too (``_erase_sub``)."""
    head = t.rstrip(" ")
    back = len(t) - len(head)
    if back >= 8:
        tail = "\x1b[K" if edge else "\x1b[%dX" % back
    else:
        head, tail, back = t, "", 0
    if mid and _SP8 in head:
        head = _ERASE_RE.sub(_erase_sub, head)
    return head + tail, back


#: ``TERM`` values of terminals that get none of the wire savings: DEC
#: hardware types and their strict emulations (``vt52``, ``vt100``,
#: ``vt102``, ``vt220``, ...), ``ansi`` and ``pcansi`` (ANSI.SYS and its
#: kin), ``cons25`` (the FreeBSD console), ``eterm`` (Emacs term), ``sun``,
#: ``dumb`` and ``unknown``; each also with a suffix (``vt100-w``,
#: ``ansi-m``, ``eterm-color``, ``cons25r``). ``vte-256color`` is not one.
_TERM_MINIMAL = re.compile(
    r"(?:(?:vt|cons)\d.*|(?:dumb|unknown|ansi|pcansi|eterm|sun)(?![a-z]).*)$")

#: The wire features decided from the environment, with the ``Screen``
#: attribute and the variable that switches each one.
WIRE_FEATURES = (
    ("use_erase", "CONUI_NO_ERASE"),
    ("short_moves", "CONUI_NO_SHORT_MOVES"),
    ("carry_sgr", "CONUI_NO_CARRY"),
    ("sync_output", "CONUI_NO_SYNC"),
)

_ENV_ON = ("1", "true", "yes", "on")
_ENV_OFF = ("0", "false", "no", "off")


def term_class(term):
    """What ``TERM`` says about the terminal, for the wire: ``"minimal"``,
    ``"screen"`` or ``"full"``.

    ``"minimal"`` (``_TERM_MINIMAL``): a VT100, ANSI.SYS or less. ECH is
    VT220, CHA and VPA are later still, the SGR codes that switch one
    attribute off (22 to 29) are not VT100, and a private mode it does not
    know is not always ignored.

    ``"screen"``: a name that starts with ``screen``. GNU screen knows the
    moves, but erases with the default background unless told otherwise.

    ``"full"``: everything else, the empty and the unset ``TERM`` (the
    Windows consoles) and a name not known here included. ``linux``,
    ``xterm*``, ``tmux*``, ``rxvt*``, ``putty*``, ``alacritty``, ``kitty``,
    ``wezterm``, ``foot``, ``konsole*``, ``vte*``, ``st*`` and
    ``ms-terminal`` are known to do all of it. An unknown name is taken
    for one of these and not for an old one: a terminal written since
    xterm set the standard implements ECMA-48 moves and erases with the
    background colour, new names are new emulators, and the old types
    have had their names for decades. (``resolve_color_mode`` takes the
    same side for colours.) Where that is wrong, the variables of
    ``resolve_wire_features`` switch a feature off without code."""
    term = (term or "").strip().lower()
    if _TERM_MINIMAL.match(term):
        return "minimal"
    if term.startswith("screen"):
        return "screen"
    return "full"


def resolve_wire_features(env=None):
    """The wire features for this environment: a dict of ``use_erase``,
    ``short_moves``, ``carry_sgr`` and ``sync_output`` (the ``Screen``
    attributes of those names; the class takes them at import).

    From ``TERM`` (``term_class``): a ``"minimal"`` terminal gets none of
    them, which leaves absolute ``CUP`` moves, full SGR sequences and
    written blanks, the sequences of the 2.14 wire; ``"screen"`` gets all
    but ``use_erase``; ``"full"`` gets all four.

    Then one variable per feature, for an operator: ``CONUI_NO_ERASE``,
    ``CONUI_NO_SHORT_MOVES``, ``CONUI_NO_CARRY``, ``CONUI_NO_SYNC``. A true
    value (1, true, yes, on) switches the feature off whatever ``TERM``
    says; a false one (0, false, no, off) switches it on whatever ``TERM``
    says; anything else leaves the choice to ``TERM``."""
    if env is None:
        env = os.environ
    kind = term_class(env.get("TERM"))
    out = {}
    for attr, var in WIRE_FEATURES:
        on = kind == "full" or (kind == "screen" and attr != "use_erase")
        v = (env.get(var) or "").strip().lower()
        if v in _ENV_ON:
            on = False
        elif v in _ENV_OFF:
            on = True
        out[attr] = on
    return out


def resolve_use_erase(env=None):
    """May blanks be erased (ECH, EL) instead of written? The
    ``use_erase`` of ``resolve_wire_features``: not on a ``"minimal"``
    terminal, which may not know ECH, nor under ``screen``, which does not
    promise to erase with the current background colour, nor with
    ``CONUI_NO_ERASE`` set."""
    return resolve_wire_features(env)["use_erase"]


def resolve_hyperlinks(env=None):
    """May ``render`` send OSC 8 hyperlinks (``Screen.hyperlinks``)? Not
    on a ``"minimal"`` terminal (``term_class``: ``dumb``, ``vt100`` and
    the like), not on the Linux console (``TERM=linux``), which does not
    know OSC 8, nor under ``screen``, which passes it only in recent
    versions. ``CONUI_NO_LINKS`` with a true value (1, true, yes, on)
    switches them off whatever ``TERM`` says, a false one (0, false, no,
    off) on."""
    if env is None:
        env = os.environ
    term = (env.get("TERM") or "").strip().lower()
    on = term_class(term) == "full" and not term.startswith("linux")
    v = (env.get("CONUI_NO_LINKS") or "").strip().lower()
    if v in _ENV_ON:
        on = False
    elif v in _ENV_OFF:
        on = True
    return on


#: CUF by distance, for the distances a screen has.
_CUF = ["", "\x1b[C"] + ["\x1b[%dC" % _n for _n in range(2, 256)]


def _move(fx, fy, tx, ty):
    """The shortest bytes that move the cursor from column ``fx``, row
    ``fy`` to column ``tx``, row ``ty`` (all from 0); "" when it is there.
    ``fx`` None (the position is not known) gives the absolute CUP
    ``ESC [ row ; col H``. Otherwise the choice is between CUP and a row
    part followed by a column part, CUP on a tie:

    - row part: nothing on the same row, else VPA ``ESC [ row d``;
    - column part: nothing in the same column, CUF ``ESC [ n C`` to the
      right, to the left the shorter of CUB ``ESC [ n D`` and CHA
      ``ESC [ col G`` (CUB on a tie).

    A last parameter of 1 is left out everywhere: ``ESC [ C``, ``ESC [ G``,
    ``ESC [ 7 H`` (row 7, column 1), ``ESC [ H``. No line feed and no
    carriage return are used: a line feed can scroll inside margins another
    program left behind, and a text layer between this string and the
    terminal may rewrite it."""
    if tx:
        cup = "\x1b[%d;%dH" % (ty + 1, tx + 1)
    elif ty:
        cup = "\x1b[%dH" % (ty + 1)
    else:
        cup = "\x1b[H"
    if fx is None:
        return cup
    if fy == ty:
        rel = ""
    elif ty:
        rel = "\x1b[%dd" % (ty + 1)
    else:
        rel = "\x1b[d"
    d = tx - fx
    if d > 0:
        rel += "\x1b[C" if d == 1 else "\x1b[%dC" % d
    elif d < 0:
        cub = "\x1b[D" if d == -1 else "\x1b[%dD" % -d
        cha = "\x1b[%dG" % (tx + 1) if tx else "\x1b[G"
        rel += cha if len(cha) < len(cub) else cub
    return rel if len(rel) < len(cup) else cup


def _glyphs(chl, s, e):
    return "".join(chl[s:e])


_REP_RE = re.compile(r"(.)\1{4,}", re.S)


def _rep_sub(m):
    g = m.group(1)
    if not (g.isascii() or _char_width(g) == 1):
        return m.group(0)        # a wide glyph is never folded
    return g + "\x1b[%db" % (len(m.group(0)) - 1)


def _rep_cells(m):
    """``_rep_sub`` for the current wire: it folds whole cells only. When
    the character after the repeat has no width (a combining mark), the
    last of the repeated characters is the base of that cell and stays out
    of the fold, so the mark still follows its own base."""
    g = m.group(1)
    if not (g.isascii() or _char_width(g) == 1):
        return m.group(0)        # neither a wide glyph nor a mark is folded
    a, e = m.span()
    s = m.string
    if e < len(s) and s[e] >= "̀" and _char_width(s[e]) == 0:
        if e - a < 6:
            return m.group(0)
        return g + "\x1b[%db" % (e - a - 2) + g
    return g + "\x1b[%db" % (e - a - 1)


def _glyphs_rep(chl, s, e):
    """Glyph span with REP compression (the 2.14 wire; the current one does
    the same in ``_render_lean`` with ``_rep_cells``): a run of >= 5
    identical narrow glyphs becomes the glyph followed by
    ``\\x1b[(n-1)b``. Placeholders ("") emit nothing and so never take
    part; wide glyphs are left alone."""
    joined = "".join(chl[s:e])
    if e - s < 5:
        return joined
    return _REP_RE.sub(_rep_sub, joined)


# ---- colour modes -------------------------------------------------------------
_CUBE = (0, 95, 135, 175, 215, 255)


def _xterm_256_rgb(n):
    """RGB of xterm-256 palette index ``n`` (0-255, xterm defaults)."""
    if n < 16:
        return _ANSI16_RGB[n]
    if n < 232:
        n -= 16
        return (_CUBE[n // 36], _CUBE[(n // 6) % 6], _CUBE[n % 6])
    g = 8 + 10 * (n - 232)
    return (g, g, g)


# xterm's default 16-colour palette.
_ANSI16_RGB = (
    (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
    (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
)
XTERM_256 = tuple(_xterm_256_rgb(n) for n in range(256))

_near256 = {}
_near16 = {}


def nearest_256(rgb):
    """Index (16-255: the 6x6x6 cube and the grey ramp) of the xterm-256
    colour nearest to ``rgb`` by RGB distance; cached per colour."""
    n = _near256.get(rgb)
    if n is None:
        r, g, b = rgb
        best = None
        for k in range(16, 256):
            cr, cg, cb = XTERM_256[k]
            d = (cr - r) ** 2 + (cg - g) ** 2 + (cb - b) ** 2
            if best is None or d < best:
                best, n = d, k
        _near256[rgb] = n
    return n


def nearest_16(rgb):
    """Index (0-15) of the standard colour nearest to ``rgb``; cached."""
    n = _near16.get(rgb)
    if n is None:
        r, g, b = rgb
        best = None
        for k, (cr, cg, cb) in enumerate(_ANSI16_RGB):
            d = (cr - r) ** 2 + (cg - g) ** 2 + (cb - b) ** 2
            if best is None or d < best:
                best, n = d, k
        _near16[rgb] = n
    return n


# ---- plain (ASCII) glyph mode ----------------------------------------------
# ``Screen.plain`` (``CONUI_PLAIN=1``) makes render() swap every chrome glyph
# the library draws — borders, scrollbars, bars, arrows, markers, the spinner —
# for one ASCII character of the same width. The buffer is untouched (widgets,
# hit-testing and the dirty bookkeeping never see the difference); only the
# bytes written change, so it works for third-party widgets too. Text content,
# including accented and CJK letters, is left alone.
def _plain_table():
    m = {}
    for st in ("single", "round", "thick", "double"):
        b = BOX[st]
        h = "=" if st == "double" else "-"
        for k in ("h",):
            m[b[k]] = h
        m[b["v"]] = "|"
        for k in ("tl", "tr", "bl", "br", "lt", "rt", "tt", "bt", "x"):
            m[b[k]] = "+"
    for ch, r in zip("▁▂▃▄▅▆▇█", "_.,-=+*#"):
        m[ch] = r
    m.update({"▉": "#", "▊": "#", "▋": "#", "▌": "#",
              "▍": "|", "▎": "|", "▏": "|", "▕": "|",
              "░": ".", "▓": "#",
              "▲": "^", "▴": "^", "▼": "v", "▾": "v",
              "▸": ">", "►": ">", "◂": "<", "◄": "<",
              "●": "*", "◖": "(", "◗": ")",
              "←": "<", "↑": "^", "→": ">", "↓": "v",
              "‹": "<", "›": ">", "…": "~", "—": "-",
              "·": ".", "•": "*", "×": "x", "≡": "=",
              "ℹ": "i", "⚠": "!", "✓": "v", "✕": "x",
              "✗": "x", "\ufffd": "?"})
    for ch, r in zip("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",
                     "|/-\\|/-\\|/"):
        m[ch] = r
    return {ord(k): v for k, v in m.items()}


PLAIN_TABLE = _plain_table()


def resolve_plain(env=None):
    """Is ``CONUI_PLAIN`` set to a true value (1, true, yes, on)?"""
    if env is None:
        env = os.environ
    return (env.get("CONUI_PLAIN") or "").strip().lower() in ("1", "true", "yes", "on")


def resolve_wire(env=None):
    """Wire format from the environment: ``CONUI_WIRE=2.14`` gives
    ``"2.14"`` (the lean stream exactly as console_ui 2.14 sent it), anything
    else None (the current stream)."""
    if env is None:
        env = os.environ
    v = (env.get("CONUI_WIRE") or "").strip()
    return WIRE_2_14 if v == WIRE_2_14 else None


def resolve_color_mode(env=None):
    """Colour mode from the environment: ``CONUI_COLORS`` (truecolor/256/16)
    wins; else ``TERM`` linux/vt100/dumb -> 16; else truecolor. A plain
    ``TERM=xterm-256color`` stays truecolor: SSH rarely forwards COLORTERM
    and every modern emulator renders 24-bit SGR, so downgrading on TERM
    alone would silently cost colour for most remote users. Set
    ``CONUI_COLORS=256`` for a terminal that really cannot."""
    if env is None:
        env = os.environ
    v = (env.get("CONUI_COLORS") or "").strip().lower()
    if v in ("truecolor", "24bit", "true"):
        return "truecolor"
    if v in ("256",):
        return "256"
    if v in ("16", "ansi"):
        return "16"
    if (env.get("COLORTERM") or "").lower() in ("truecolor", "24bit"):
        return "truecolor"
    term = (env.get("TERM") or "").lower()
    if term in ("linux", "vt100", "dumb") or term.startswith(("linux", "vt100")):
        return "16"
    return "truecolor"


def resolve_edge_protocol(env=None):
    """Keep automatic pixel overlays out of multiplexers and plain terminals."""
    env = os.environ if env is None else env
    mode = env.get("CONUI_EDGES", "auto").lower()
    if mode in ("ansi", "kitty", "win32"):
        return mode
    if env.get("TMUX") or env.get("STY") or env.get("TERM", "").startswith(("screen", "tmux")):
        return "ansi"
    if env.get("KITTY_WINDOW_ID") or env.get("TERM_PROGRAM") or env.get("TERM"):
        from .termgfx import auto_protocol
        if auto_protocol(env) == "kitty":
            return "kitty"
    return "ansi"


Screen.edge_protocol = resolve_edge_protocol()
Screen.color_mode = resolve_color_mode()
Screen.wire = resolve_wire()
for _attr, _on in resolve_wire_features().items():
    setattr(Screen, _attr, _on)
del _attr, _on
Screen.hyperlinks = resolve_hyperlinks()
Screen.plain = resolve_plain()
