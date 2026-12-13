"""
vt.py: a terminal emulator in pure Python (conmux plan, group U3).

``Vt(cols, rows)`` takes the bytes a program writes to its terminal
(``feed``) and keeps the screen they describe: a grid of cells, the cursor,
the modes, the scrollback. It is what ``TERM=xterm-256color`` promises, held
to that terminfo entry by a test.

Cells (the data contract of the plan). A row is a list ``[glyphs, styles,
gen]``: ``glyphs`` is a list of one ``str`` per column as ``Screen.ch`` holds
a row (a wide cluster in its first cell, ``""`` in the second, blank is
``" "``); ``styles`` is an ``array('I')`` of style ids of the same length;
``gen`` is the generation of the row's last write. After the pane was made
narrower a row keeps its cells beyond the width until something erases
them, so ``len(glyphs)`` may be larger than ``cols``; when
``glyphs[cols] == ""`` the cell at ``cols - 1`` is the first half of a cut
wide glyph and is drawn blank. A style id indexes ``Vt.styles``, a list of
tuples ``(fg, bg, attrs, ul, link)``; id 0 is ``DEFAULT_STYLE``.

Soft wraps. When autowrap continues a line on the next row, the row it
left is marked with the number of its cells that belong to the line (the
pane width then, or one less when a wide glyph did not fit). The mark is
kept beside the rows, by absolute line number, so a row keeps the shape
above: ``Vt._wm`` for the main screen and the warm tier, a section of the
cold block for older lines. Erasing the row or its last column, or writing
the last column without wrapping again, takes the mark away; a CR LF never
sets it.

Speed. Text is written as runs: two slice assignments per run, no loop over
characters. That holds for ASCII and for every other character that is one
cell on its own and joins nothing (accented Latin, Greek, Cyrillic, box
drawing): one regular expression, made at the first such text from the
widths ``console_ui.screen`` gives, finds the run. Wide glyphs, marks and
joiners take the cluster path (``_utext``), with short ways for a run of
wide glyphs and for marks on a narrow character. ``Vt.narrow = False``
sends all of it through the cluster path, as before these existed: the
tests compare. A stretch of plain lines longer than the screen never touches
the cells that would scroll away before the stretch ends: those lines go to
the scrollback directly (``_bulk``; ``_nbulk`` for lines with narrow and
wide characters and marks that fit the pane).

The public surface of ``Vt``:

    Vt(cols=80, rows=24, history_limit=10000, history_bytes=4 << 20,
       warm_rows=2000, on_spill=None, on_reply=None, on_clipboard=None,
       on_compress=None)
    feed(data)                  bytes (UTF-8, cut anywhere) or str; never raises
    resize(cols, rows)          no reflow; bumps ``epoch``
    cols, rows
    gen, top, epoch             generation, absolute line of the first visible
                                main-screen row, mirror epoch
    rows_since(gen)             [(y, row)] of the visible rows written after gen
    row(y, palette=None, default_bg=None)   (ch, fg, bg, at) for ``Screen``
    cursor()                    (x, y, visible, shape 0-6)
    modes                       a ``Modes`` object (names in its docstring)
    styles, styles_since(n)     the style table and its tail
    links, links_since(n)       the link table (URLs) and its tail
    title, cwd, marks, bells    OSC 0/2, OSC 7, OSC 133, BEL count
    snapshot(), restore(data), Vt.from_snapshot(data, ...)
    blit_into(screen, x, y, top=None, ...)  draw the pane into a ``Screen``
    history_first               oldest history line in memory (absolute)
    history_text(first=None, count=None)    plain text of history lines
    history_rows(first=None, count=None)    the same as rows of this pane
    lines(first, count)         rows across history and screen, by line number
    row_wrapped(line)           True when autowrap continued the line on the next
    text_range(line0, col0, line1, col1)    text between two positions, the
                                rows of a wrapped line joined (copy, search)
    logical_lines(first=None, count=None)   (line, rows, text) per whole line
    history_chunks()            (first line, [text]) per stored piece: search
    history_stats(), housekeep(), set_history(...)
    compressed(token, block)    the answer to ``on_compress`` (see below)
    text()                      the visible rows as strings (tests, debugging)
    unknown, unknown_log        sequences the emulator did not know
    default_fg, default_bg, cursor_color    (r, g, b) answered to OSC 10/11/12

and of the module: ``prepare()`` makes the character classes of the text
that is not ASCII ahead of the first such character (0.1 s, once).

Callbacks: ``on_reply(bytes)`` (answers for the pane's PTY),
``on_clipboard(selection, data)`` (an OSC 52 write, the policy),
``on_spill(first_line, rows, block)`` (a history block leaves the memory),
``on_compress(token, block)`` (a history block to compress elsewhere).

Compression off the feed (the whole API: one callback, one method, one
constant). ``feed`` compresses a history block only when the byte budget
asks for it, and in a flood that is half its time. With ``on_compress`` set
the emulator hands the block out instead and takes the compressed form
back later:

    on_compress(token, block)   called by the emulator, inside ``feed`` (or
                                ``set_history``, ``resize``: whatever made
                                the cold tier pass ``history_bytes``).
                                ``block`` is a raw block (``bytes``, never
                                changed afterwards), ``token`` an ``int``
                                this pane gives once.
    Vt.compressed(token, data)  the answer, called on the thread that feeds
                                the pane. ``data`` is
                                ``vt_history.compress_block(block)``, made
                                anywhere (zlib releases the GIL), or None:
                                the caller gave up, the emulator compresses
                                the block itself. True when the block took
                                it, False when the block is gone.
    PENDING_MAX                 blocks a pane has out at most (8)

Only the thread that feeds the pane touches the pane: the callback is given
bytes and answers with bytes, in any order, late or never. Until its answer
comes a block stays in the history as it is, raw, and every reader takes it
so (rows, pages, search, ``text_range``, ``logical_lines``). A block that
leaves meanwhile (by the row limit or the byte budget: to the spill hook,
compressed by the emulator; by ``CSI 3 J`` or ``restore``: nowhere) has its
answer dropped when it comes (False): a block does not come back. The
callback may answer at once, inside its own call. ``snapshot`` writes a
block that is out in its compressed form (made for the snapshot; the pane
is not changed), so a snapshot waits for nobody and holds raw blocks only
at the end of the cold tier, as before; ``restore`` gives a pane with no
block out and holds it to the byte budget, now that all sizes count. An
answer that is not the compressed form of that block (not a compressed
block, other lines) is replaced by the emulator's own, and a callback that
raises gets no block: it is compressed inside ``feed`` (``compress_errors``
counts both), as all blocks are without a callback and as the next one is
while ``PENDING_MAX`` blocks are out. ``housekeep`` compresses in place as
before and leaves the blocks that are out alone.

Limits. A block that is out counts in ``history_stats()["cold_bytes"]``
with its raw size and in the row limit with its rows; ``"raw_blocks"``
counts it, ``"pending_blocks"`` says how many are out. Against
``history_bytes`` it counts nothing until its answer is in: its size is not
known. So the memory passes the byte budget by at most ``PENDING_MAX`` raw
blocks (64 KiB each) while answers are on the way, and once they are in
the history holds the lines compression inside ``feed`` would hold, cut
into the same blocks (one of them may be compressed here and still raw
there; after ``housekeep`` the two snapshots are equal bytes;
tests/test_conui_vt_compress.py). Two differences while answers are out:
the pane holds lines the other path has already let go, so ``CSI 3 J``
clears them where the other path has spilled them, and a ``set_history``
that raises the byte budget keeps them.

Backends. ``Vt`` is this class, or with the compiled accelerator
(``console_ui._accel``, ``CONUI_CORE``) the same emulator in Rust with the
same surface (``console_ui/vt_core.py`` says what differs). ``PyVt`` is
always this class: the reference the Rust one is fuzzed against.

This module imports ``console_ui.screen`` for the width of a cluster and
nothing else from the UI.
"""
import base64
import binascii
import codecs
import json
import struct
import sys
import unicodedata
import zlib
from array import array
from bisect import bisect_right
import re

from . import screen as _screen
from . import vt_history as _hist
from .screen import _narrow_str
from .vt_parser import (Parser, params, subparams, MAX_INTER, MAX_STRING,
                        MAX_OSC52, _TOK)

# ---- the data contract (the same literals as console_ui/cellcodec.py) ------
#: a colour is an int: 0 default, COLOR_INDEX | n a palette index 0-255,
#: COLOR_RGB | 0xRRGGBB a direct colour
COLOR_DEFAULT = 0
COLOR_INDEX = 0x01000000
COLOR_RGB = 0x02000000
COLOR_TAG = 0xFF000000

BOLD = 1
UNDERLINE = 2
ITALIC = 4
REVERSE = 8
DIM = 16
BLINK = 32
STRIKE = 64
HIDDEN = 0x80
UNDERLINE2 = 0x100      # double underline, set together with UNDERLINE
UNDERCURL = 0x200       # curly underline, set together with UNDERLINE
OVERLINE = 0x400
#: the attribute bits ``Screen`` knows
SCREEN_ATTRS = 0x7F

#: style id 0: (fg, bg, attrs, underline colour, link id)
DEFAULT_STYLE = (0, 0, 0, 0, 0)

#: typecode of the style-id arrays: 32 bits
TC = "I" if array("I").itemsize == 4 else "L"

# limits of the cell codec: a pane it could not send must not exist
MAX_COLS = 4096
MAX_ROWS = 4096
MAX_CELLS = 1 << 20
MAX_STYLES = 1 << 20
MAX_LINKS = 1 << 16
MAX_URL = 8192
#: the URL text the link table holds at most, counted as four bytes a
#: code point; over it a new URL is no link (id 0), as over ``MAX_LINKS``
MAX_LINK_BYTES = 4 << 20
#: code points one cell holds at most (a base character with its marks, a
#: ZWJ sequence, a flag); what does not fit is dropped (``_segments``)
MAX_CLUSTER = 32
#: the style table is looked over for compaction when it passes this size
STYLE_LIMIT = 16384
#: history blocks ``on_compress`` may hold at a time; the next one is
#: compressed inside ``feed``
PENDING_MAX = 8
_UNDER = UNDERLINE | UNDERLINE2 | UNDERCURL

_intern = sys.intern
_ZWJ = "‍"
#: cell separator of a warm row whose cells are not one code point each
SEP = "\x1f"

#: DEC special graphics, the characters 0x5f-0x7e of ``ESC ( 0``
_DEC_GRAPHICS = dict(zip(
    range(0x5f, 0x7f),
    " ◆▒␉␌␍␊°±␤␋"
    "┘┐┌└┼⎺⎻─⎼⎽"
    "├┤┴┬│≤≥π≠£·"))

_RUN = re.compile(b"(....)\\1*", re.S)
#: a stretch of printable ASCII with CR and LF: what _plain takes
_STRETCH = re.compile("[\x20-\x7e\r\n]+")
#: the frequent pair in ground state: printable ASCII (group 1, may be
#: empty) and then an SGR sequence (group 2: its parameters) or CR LF
#: (group 3). ``lastindex`` says which.
_FAST = re.compile("([\x20-\x7e]*)(?:\x1b\\[([0-9;:]*)m|(\r\n))?")
_LITTLE = sys.byteorder == "little"


_utf32 = codecs.utf_32_le_decode if _LITTLE else codecs.utf_32_be_decode


#: characters past Latin-1: their one-character strings are shared
_BEYOND = re.compile("[\u0100-\U0010ffff]").search
#: the printable ASCII a run ends with
_ATAIL = re.compile("[\x20-\x7e]*\\Z").search
#: the code points the width classes are made for: planes 0 and 1
_CLASS_SPAN = (0xA0, 0x1FFFF)
_NFAST = None
_NP = None
_N1 = {}


def width_classes():
    """``(narrow, wide, marks)`` for the code points of planes 0 and 1
    from U+00A0, as lists of inclusive ranges: those that are one cell on
    their own and join nothing, those that are two cells and join nothing,
    and the combining marks, which join the cell before them and leave
    its width alone. Asked of ``console_ui.screen.segments`` one code
    point at a time, so the emulator and a client's ``Screen`` agree.
    Surrogates, joiners, selectors, skin tones and regional indicators are
    in none of them."""
    seg = _screen.segments
    narrow = []
    wide = []
    marks = []
    for lo, hi in ((_CLASS_SPAN[0], 0xD7FF), (0xE000, _CLASS_SPAN[1])):
        for o in range(lo, hi + 1):
            c = chr(o)
            got = seg(c)
            if len(got) == 1 and got[0][0] == c:
                w = got[0][1]
                if w == 1:
                    out = narrow
                elif w == 2 and not 0x1F1E6 <= o <= 0x1F1FF:
                    out = wide          # a regional indicator pairs up
                elif w == 0 and not 0x1F3FB <= o <= 0x1F3FF:
                    out = marks         # a skin tone is not a mark
                else:
                    continue
                # (a range does not cross into plane 1: the patterns take
                # the planes apart)
                if out and out[-1][1] == o - 1 and o != 0x10000:
                    out[-1][1] = o
                else:
                    out.append([o, o])
    return narrow, wide, marks


def _class(ranges):
    return "".join(["\\U%08x-\\U%08x" % (a, b) for a, b in ranges])


class _Patterns(object):
    """The patterns of the text paths that are not ASCII, made once from
    ``width_classes``. ``N`` is a narrow character of the BMP, ``W`` a wide
    one and ``M`` a mark of planes 0 and 1.

    ``run``       the pattern of ``_FAST`` for runs of printable ASCII and
                  ``N``. A run does not end with an ``N`` before a
                  character that could join it: only before ASCII, a
                  control, the end, or a narrow or wide character of
                  planes 0 and 1 that joins nothing. (ASCII at the end is
                  a cell of its own whatever follows, and a stretch of
                  ASCII is never cut: REP looks at how it was written.)
    ``char``      one ``N``
    ``kind``      a whole run of ``W`` (group 1) or of ``M`` (group 2)
    ``stretch``   lines of ASCII, ``N``, ``W`` and ``M`` with CR and LF
    ``badmark``   in such lines: a mark that is not after ASCII, ``N`` or
                  another mark
    ``clusters``  in such lines: every ``W`` and ``M`` (with one of
                  them the cells are not the characters)
    ``marksep``   a SEP before a mark; ``afterw`` the place after a ``W``
    ``wchar``, ``mchar``    one ``W``, one ``M``
    ``longmark``  ``MAX_CLUSTER`` marks in a row: with the character before
                  them, more than a cell holds

    The pattern compiler keeps a bitmap for the BMP and a list of ranges
    for the other planes, and a character that is not in a class is
    compared with the whole list. So a class that is tried on every
    character has no list: the code points past the BMP are tested with
    one range first and with the list only then.
    """

    def __init__(self):
        narrow, wide, marks = width_classes()
        n = _class([r for r in narrow if r[1] < 0x10000])
        n2 = _class([r for r in narrow if r[1] >= 0x10000])
        w = _class([r for r in wide if r[1] < 0x10000])
        w2 = _class([r for r in wide if r[1] >= 0x10000])
        m = _class([r for r in marks if r[1] < 0x10000])
        m2 = _class([r for r in marks if r[1] >= 0x10000])
        high = "\\U00010000-\\U0010ffff"
        self.run = re.compile(
            "([\x20-\x7e%s]*)(?:(?<=[\x20-\x7e])|(?![^\x00-\x9f%s]))"
            "(?:\x1b\\[([0-9;:]*)m|(\r\n))?" % (n, n + w + w2 + n2)).match
        self.char = re.compile("[%s]" % n).match
        self.kind = re.compile("([%s%s]+)|([%s%s]+)" % (w, w2, m, m2)).fullmatch
        self.stretch = re.compile(
            "[\x20-\x7e\r\n%s%s%s%s%s]+" % (n, w, m, w2, m2)).match
        mark = "(?:[%s]|[%s](?<=[%s]))" % (m, high, m2)
        self.badmark = re.compile(
            "%s(?<![\x20-\x7e%s%s%s].)" % (mark, n, m, m2), re.S).search
        self.clusters = re.compile("[%s%s%s]" % (w, m, high)).findall
        self.ismark = {}
        self.marksep = re.compile("\x1f(?=%s)" % mark).sub
        self.afterw = re.compile("(?<=[%s])|(?<=[%s])(?<=[%s])" % (w, high, w2)).sub
        self.wchar = re.compile("[%s%s]" % (w, w2)).match
        self.mchar = re.compile("[%s%s]" % (m, m2)).match
        self.longmark = re.compile("%s{%d}" % (mark, MAX_CLUSTER)).search


def _patterns():
    global _NP, _NFAST
    if _NP is None:
        _NP = _Patterns()
        _NFAST = _NP.run
    return _NP


def _narrow_fast():
    return _patterns().run


def prepare():
    """Make the patterns of the text that is not ASCII now (about 0.1 s,
    once per process) instead of at the first such character a pane
    gets: for a server, before it has panes."""
    _patterns()


def _narrow1(c):
    """True when ``c`` can start a narrow run."""
    if len(_N1) > 8192:
        _N1.clear()
    v = _N1[c] = _patterns().char(c) is not None
    return v


_WIDE1 = {}


def _wide1(c):
    """True when ``c`` alone is a glyph two columns wide that no later
    base character joins (a regional indicator pairs up, so it is not)."""
    w = (_screen.segments(c) == [(c, 2)] and not 0x1F1E6 <= ord(c) <= 0x1F1FF)
    if len(_WIDE1) > 8192:
        _WIDE1.clear()
    _WIDE1[c] = w
    return w


def _segments(s, _comb=unicodedata.combining, _eaw=unicodedata.east_asian_width,
              _base=_screen._emoji_text_base):
    """``console_ui.screen.segments`` held to the cell limit: the clusters
    of ``s`` as ``(text, width)``, none longer than ``MAX_CLUSTER`` code
    points. A cluster that is full takes nothing more: a mark, a joiner, a
    selector or a skin tone that comes then is dropped, and a character
    that would have joined it (after a ZWJ, or as the second regional
    indicator) is a cluster of its own. Where no cluster reaches the limit
    this is what ``screen.segments`` says (a test compares), and
    ``segments`` in ``rust/conui-core/src/vt/mod.rs`` is the same code."""
    out = []
    zwj = False
    ri = False
    cap = MAX_CLUSTER
    for c in s:
        o = ord(c)
        if o == 0x200D:                       # ZWJ: the next element joins
            if out:
                last = out[-1]
                if len(last[0]) < cap:
                    last[0] += c
                    zwj = True
            continue
        if zwj:
            zwj = False
            last = out[-1]
            if len(last[0]) < cap:
                last[0] += c
                continue
            # no room: it is what it would be without the joiner
        if o == 0xFE0F:                       # VS16: emoji presentation
            if out:
                last = out[-1]
                if len(last[0]) < cap:
                    last[0] += c
                    if last[1] == 1 and _base(ord(last[0][0])):
                        last[1] = 2
            continue
        if o == 0xFE0E:                       # VS15: text presentation
            if out:
                last = out[-1]
                if len(last[0]) < cap:
                    last[0] += c
                    if last[1] == 2:
                        last[1] = 1
            continue
        if 0x1F3FB <= o <= 0x1F3FF:           # skin-tone modifier
            if out:
                last = out[-1]
                if len(last[0]) < cap:
                    last[0] += c
            else:
                out.append([c, 0])
            continue
        if 0x1F1E6 <= o <= 0x1F1FF:           # regional indicator
            if ri and len(out[-1][0]) < cap:
                out[-1][0] += c
                ri = False
            else:
                out.append([c, 2])
                ri = True
            continue
        ri = False
        if _comb(c):
            if out:
                last = out[-1]
                if len(last[0]) < cap:
                    last[0] += c
            else:
                out.append([c, 0])
            continue
        out.append([c, 2 if _eaw(c) in ("W", "F") else 1])
    return [(t, w) for t, w in out]


def runs_of(styles):
    """The style runs of a row as bytes: u32 pairs ``(cells, style id)``,
    native byte order, without the default style at the end. ``b""`` when
    the row has the default style only."""
    out = array(TC)
    add = out.append
    try:
        # one code point per cell: a run is what lstrip takes off
        rest = _utf32(styles.tobytes(), "surrogatepass")[0].rstrip("\0")
    except UnicodeDecodeError:          # an id past 0x10ffff
        b = styles.tobytes().rstrip(b"\0")
        if len(b) & 3:
            b += b"\0" * (4 - (len(b) & 3))
        frm = int.from_bytes
        order = sys.byteorder
        for m in _RUN.finditer(b):
            add((m.end() - m.start()) >> 2)
            add(frm(m.group(1), order))
        return out.tobytes()
    while rest:
        c = rest[0]
        nxt = rest.lstrip(c)
        add(len(rest) - len(nxt))
        add(ord(c))
        rest = nxt
    return out.tobytes()


def compact_row(row):
    """``(text, runs)`` of a hot row: what the warm tier keeps of it.

    ``text`` is the glyphs joined, without the blanks at the end. When some
    cell is not exactly one code point (a wide glyph and its ``""``, a
    cluster) the cells are joined with ``SEP`` and the text starts with
    ``SEP``, so the cells come back as they were."""
    return _cells_compact(row[0]), runs_of(row[1])


def _cells_compact(g, t=None):
    """The text of ``compact_row`` for a glyph list (``t``: its cells
    joined, when the caller has that)."""
    if t is None:
        t = "".join(g)
    if len(t) == len(g) and (t.isascii() or "" not in g):
        return t.rstrip(" ")
    n = len(g)
    # the blanks at the end, without a loop: the spaces the text ends
    # with, when the cells there are blanks and nothing else
    k = len(t) - len(t.rstrip(" "))
    if k and g[n - k:].count(" ") == k:
        n -= k
    else:
        while n and g[n - 1] == " ":
            n -= 1
    return SEP + SEP.join(g[:n])


def _cells_text(g, k):
    """The first ``k`` cells of a glyph list as a warm row's text; a wide
    glyph cut by ``k`` is a blank, as it is drawn."""
    if len(g) > k:
        cut = g[:k]
        if k and not g[k]:
            cut[k - 1] = " "
        g = cut
    return _cells_compact(g)


def row_text(text, cells=0, col0=0, col1=None):
    """The plain text of the cells ``col0 .. col1 - 1`` of a warm row's
    text (``col1`` None: to the end). ``cells`` is the row's wrap mark:
    when it is not 0 the row is exactly that many cells, blanks at the
    end included. A wide glyph is taken whole when either of its cells is
    in the range."""
    if text[:1] == SEP:
        cl = text[1:].split(SEP)
        if cells:
            n = len(cl)
            if n < cells:
                cl.extend([" "] * (cells - n))
            elif n > cells:
                if not cl[cells]:
                    cl[cells - 1] = " "
                del cl[cells:]
        if 0 < col0 < len(cl) and not cl[col0]:
            col0 -= 1
        return "".join(cl[col0:col1])
    if cells:
        text = text.ljust(cells) if len(text) < cells else text[:cells]
    return text[col0:col1]


def text_cells(text):
    """The glyph list of a warm row's text (see ``compact_row``)."""
    if text[:1] == SEP:
        return text[1:].split(SEP)
    return list(text)


def _text_ncells(text):
    """How many cells a warm row's text is."""
    if text[:1] == SEP:
        return text.count(SEP)
    return len(text)


def _whole(x, lo=0, hi=1 << 62):
    """A whole number of a snapshot within ``lo .. hi``; ValueError for
    anything else (a float, a string, a number no pane can have)."""
    if type(x) is not int or not lo <= x <= hi:
        raise ValueError("pane snapshot with a number out of range")
    return x


def plain_text(text):
    """A warm row's text as a person reads it."""
    if text[:1] == SEP:
        return text.replace(SEP, "")
    return text


def expand_row(text, runs, cols, gen=0):
    """A hot row ``[glyphs, styles, gen]`` at least ``cols`` wide from a warm
    row. A cell of more than ``MAX_CLUSTER`` code points (no pane writes
    one; a snapshot or a block from elsewhere may hold it) is cut."""
    g = text_cells(text)
    if text[:1] == SEP and max(map(len, g)) > MAX_CLUSTER:
        g = [c[:MAX_CLUSTER] for c in g]
    st = array(TC)
    if runs:
        pairs = array(TC)
        pairs.frombytes(runs)
        one = array(TC, (0,))
        for i in range(0, len(pairs), 2):
            one[0] = pairs[i + 1]
            st.extend(one * pairs[i])
    n = max(cols, len(g), len(st))
    if len(g) < n:
        g.extend([" "] * (n - len(g)))
    if len(st) < n:
        st.extend(array(TC, bytes(4 * (n - len(st)))))
    return [g, st, gen]


def _wshift(wr, lo, hi, d):
    """Rows moved by ``d``: so do the wrap marks of the lines
    ``lo .. hi - 1``; a mark that leaves that span is dropped."""
    if len(wr) < hi - lo:
        keys = [k for k in wr if lo <= k < hi]
    else:
        keys = [k for k in range(lo, hi) if k in wr]
    if keys:
        got = [(k + d, wr.pop(k)) for k in keys]
        for k, w in got:
            if lo <= k < hi:
                wr[k] = w


def _wmarks(items, lo, hi):
    """Wrap marks from a snapshot: ``{line: cells}`` of the valid ones."""
    out = {}
    for k, w in items or ():
        k = int(k)
        w = int(w)
        if lo <= k < hi and 0 < w <= MAX_COLS:
            out[k] = w
    return out


def _size(cols, rows):
    cols = max(1, min(int(cols), MAX_COLS))
    rows = max(1, min(int(rows), MAX_ROWS, MAX_CELLS // cols))
    return cols, rows


def _rows_blob(warm):
    """Warm rows as two blobs: the texts joined with LF, and per row a
    u32 pair count followed by its pairs (little-endian)."""
    runs = array(TC)
    for _t, r in warm:
        runs.append(len(r) >> 3)
        if r:
            runs.frombytes(r)
    text = "\n".join([t for t, _r in warm]).encode("utf-8", "surrogatepass")
    return text, _hist._le(runs)


def _rows_unblob(text, runs, nstyles, expect=None):
    """The rows of ``_rows_blob``; ``expect``: how many there must be (the
    blobs are looked at before lists are made of them)."""
    if len(runs) % 4:
        raise ValueError("rows with wrong runs")
    if expect is not None and (text.count(b"\n") + 1 if runs else 0) != expect:
        raise ValueError("rows: not as many as the pane has")
    arr = _hist._from_le(runs)
    if not len(arr):
        if text:
            raise ValueError("rows without runs")
        return []
    text = text.decode("utf-8", "surrogatepass")
    if _hist.has_control(text):
        raise ValueError("rows with a control character")
    texts = text.split("\n")
    out = []
    i = 0
    for t in texts:
        c = arr[i] * 2
        i += 1
        pairs = arr[i:i + c]
        if len(pairs) != c or (c and max(pairs[1::2]) >= nstyles):
            raise ValueError("rows with wrong runs")
        # A row is never wider than the widest pane. Without this a run
        # of 2**30 cells in a damaged snapshot is a row of that many cells.
        if (c and sum(pairs[0::2]) > MAX_COLS) or (
                len(t) > MAX_COLS and _text_ncells(t) > MAX_COLS):
            raise ValueError("rows wider than a pane")
        out.append((t, pairs.tobytes() if c else b""))
        i += c
    if i != len(arr):
        raise ValueError("rows with extra runs")
    return out


class Modes(object):
    """The modes of a pane. The first seven are the ones the key encoder
    reads (``console_ui.keyenc.Modes`` has the same names):

    ``decckm``           DECCKM ``CSI ? 1 h``: cursor keys send ``ESC O x``
    ``keypad``           DECKPAM ``ESC =`` (or ``CSI ? 66 h``): application keypad
    ``bracketed_paste``  mode 2004
    ``mouse_mode``       0 (off), 9, 1000, 1002 or 1003
    ``mouse_sgr``        mode 1006
    ``focus_events``     mode 1004
    ``kitty_flags``      top of the kitty keyboard stack of the active screen

    and the rest describe the display:

    ``mouse_utf8`` 1005, ``mouse_urxvt`` 1015, ``alt_scroll`` 1007,
    ``sync`` 2026 (synchronized output), ``reverse_screen`` DECSCNM,
    ``autowrap`` DECAWM, ``insert`` IRM, ``origin`` DECOM, ``newline`` LNM,
    ``alt_screen`` (47 / 1047 / 1049), ``cursor_visible`` DECTCEM,
    ``cursor_shape`` DECSCUSR 0-6, ``cursor_blink`` mode 12.
    """
    __slots__ = ("decckm", "keypad", "bracketed_paste", "mouse_mode",
                 "mouse_sgr", "focus_events", "kitty_flags",
                 "mouse_utf8", "mouse_urxvt", "alt_scroll", "sync",
                 "reverse_screen", "autowrap", "insert", "origin", "newline",
                 "alt_screen", "cursor_visible", "cursor_shape", "cursor_blink")

    def __init__(self):
        self.reset()

    def reset(self):
        self.decckm = False
        self.keypad = False
        self.bracketed_paste = False
        self.mouse_mode = 0
        self.mouse_sgr = False
        self.focus_events = False
        self.kitty_flags = 0
        self.mouse_utf8 = False
        self.mouse_urxvt = False
        self.alt_scroll = False
        self.sync = False
        self.reverse_screen = False
        self.autowrap = True
        self.insert = False
        self.origin = False
        self.newline = False
        self.alt_screen = False
        self.cursor_visible = True
        self.cursor_shape = 0
        self.cursor_blink = False

    def as_dict(self):
        return dict((k, getattr(self, k)) for k in self.__slots__)

    def __eq__(self, other):
        return isinstance(other, Modes) and self.as_dict() == other.as_dict()

    def __ne__(self, other):
        return not self.__eq__(other)

    __hash__ = None

    def __repr__(self):
        return "Modes(%s)" % ", ".join(
            "%s=%r" % kv for kv in sorted(self.as_dict().items()))


class Vt(Parser):
    """One emulated terminal: see the module text for the public surface.
    Names with a leading underscore are the emulator's own."""

    #: True when a call into the pane ended in a failure of the native
    #: emulator (``console_ui.vt_core``): the pane raises ``RuntimeError``
    #: from then on and is to be replaced. Never true for this class.
    failed = False

    def __init__(self, cols=80, rows=24, history_limit=10000,
                 history_bytes=4 << 20, warm_rows=2000, on_spill=None,
                 on_reply=None, on_clipboard=None, on_compress=None):
        """``on_reply(bytes)``: what the terminal answers to the program
        (device attributes, cursor position, mode and colour queries); it
        is written to the pane's PTY. Without it nothing is answered.
        Callbacks run at the end of the ``feed`` that caused them.
        ``on_clipboard(selection, data)``: an OSC 52 write (``selection``
        the characters the program named, ``data`` the decoded bytes, at
        most 100 KiB); the callback is the policy, without it the write
        is dropped. A clipboard read is never answered.
        ``history_limit``: lines of scrollback kept in memory.
        ``history_bytes``: bytes the cold blocks may take in memory.
        ``warm_rows``: lines kept uncompressed behind the screen.
        ``on_spill(first, rows, block)``: called with each block that
        leaves the memory because of either limit (``block`` is a
        compressed block, see ``console_ui.vt_history``); without it the
        block is dropped.
        ``on_compress(token, block)``: called with a raw block the byte
        budget wants compressed; the caller answers with
        ``compressed(token, data)`` (the module text has the contract).
        Without it the block is compressed inside ``feed``."""
        Parser.__init__(self)
        cols, rows = _size(cols, rows)
        self.cols = cols
        self.rows = rows
        #: generation: grows by one per feed that changed anything
        self.gen = 0
        #: absolute line number of the first visible main-screen row
        self.top = 0
        #: grows when a mirror of this pane is void
        self.epoch = 0
        self.modes = Modes()
        self.history_limit = max(0, int(history_limit))
        self.history_bytes = max(0, int(history_bytes))
        self.warm_rows = max(0, int(warm_rows))
        self.on_spill = on_spill
        self.on_reply = on_reply
        self.on_clipboard = on_clipboard
        self.on_compress = on_compress
        self._pend = []             # replies and clipboard writes of this feed
        #: window title (OSC 0 / 2) and working directory (OSC 7), as sent
        self.title = ""
        self.cwd = ""
        #: OSC 133 marks: (absolute line, kind "A" "B" "C" "D", argument)
        self.marks = []
        #: what OSC 10 / 11 / 12 queries are answered with: (r, g, b)
        self.default_fg = (229, 229, 229)
        self.default_bg = (0, 0, 0)
        self.cursor_color = (229, 229, 229)
        self._links_at = 4096
        #: exceptions the spill hook raised (the block is lost)
        self.spill_errors = 0
        #: exceptions ``on_compress`` raised and answers that were not the
        #: block asked for (the block was compressed here)
        self.compress_errors = 0
        #: link table: index = link id, entry 0 is ""
        self.links = [""]
        self._lids = {"": 0}
        #: four times the code points of ``links``: held to MAX_LINK_BYTES
        self._link_bytes = 0
        #: sequences the emulator did not know, and the last few of them
        self.unknown = 0
        self.unknown_log = []
        # styles
        self.styles = [DEFAULT_STYLE]
        self._sids = {DEFAULT_STYLE: 0}
        self._sid = 0
        self._sgrc = {}             # (style id, SGR parameters) -> style id
        self._compact_at = STYLE_LIMIT
        self._left = 0              # rows that left the warm tier since the last look
        self._rc = {}               # row() cache
        self._rc_key = None
        self._sx = ({}, {}, {}, set())
        self._g = 0                 # the stamp of the feed in progress
        self._misc = False          # something other than cells changed
        self._setup_width()
        self._main = self._new_rows(rows)
        self._alt = None
        self._rows = self._main
        #: soft wraps: {absolute line: cells of the row that belong to the
        #: line} for the main screen and the warm tier; {row: cells} for
        #: the alternate screen while it exists; the one of the screen shown
        self._wm = {}
        self._wa = None
        self._wr = self._wm
        self._ht = []               # warm tier: texts
        self._hr = []               # warm tier: style runs
        self._hfirst = 0            # absolute line of _ht[0]
        self._cold = []             # blocks [first, rows, data], oldest first
        self._cold_bytes = 0
        self._nraw = 0              # blocks at the end not yet compressed
        self._hpend = {}            # token -> block handed to on_compress
        self._hpb = 0               # raw bytes of those blocks
        self._htok = 0              # the last token given
        self._hbusy = False         # _hsqueeze is running
        self._hcache = None         # the block decoded last
        self._nb = 0                # _nbulk looked at the input up to here
        self._hlimits()
        self._reset_state()

    # ---- construction helpers -------------------------------------------
    def _setup_width(self):
        cols = self.cols
        self._blank = [" "] * cols
        self._zero = array(TC, bytes(4 * cols))
        self._zb = bytes(4 * cols)
        self._fills = {0: self._zero}
        self._fuse = {}
        self._fill = self._fills.get(self._sid)
        self._bmap = {0: 0}

    def _new_rows(self, n):
        blank = self._blank
        zero = self._zero
        g = self._g
        return [[blank[:], zero[:], g] for _ in range(n)]

    def _reset_state(self):
        """Everything RIS resets except the cells and the history."""
        self.cx = 0
        self.cy = 0
        self._wrap = False          # the cursor waits at the right margin
        self._top = 0               # scroll region, inclusive
        self._bot = self.rows - 1
        self._awm = True
        self._irm = False
        self._origin = False
        self._lnm = False
        self._gset = [None, None]   # G0, G1: None is ASCII
        self._gl = 0
        self._cmap = None
        self._tmode = False         # text needs the slow path (IRM, charset)
        self._saved = [None, None]  # DECSC of the main and the alternate screen
        self._tabs = list(range(8, self.cols, 8))
        self._last = None           # what REP repeats
        self._sid = 0
        self._fill = self._fills.get(0)
        self.modes.reset()
        self.modes.alt_screen = self._rows is self._alt
        self._kitty = [[], []]
        self._xtsave = {}
        self._hfull = self._rows is self._main

    def _upd(self):
        self._cmap = self._gset[self._gl]
        self._tmode = self._irm or self._cmap is not None
        self._hfull = (self._rows is self._main and self._top == 0
                       and self._bot == self.rows - 1)

    # ---- styles -----------------------------------------------------------
    def _intern_style(self, style):
        sid = self._sids.get(style)
        if sid is None:
            sid = len(self.styles)
            if sid >= MAX_STYLES:
                # the table is full of styles in use: the text is kept,
                # its colours are not, until rows leave and it is compacted
                self._left = 1 << 20
                return 0
            self._sids[style] = sid
            self.styles.append(style)
        return sid

    def _set_pen(self, sid):
        self._sid = sid
        self._fill = self._fills.get(sid)

    def _fillfor(self, n):
        """``n`` style ids of the pen, for a pen with no fill array yet. A
        pen gets one at its third run: a colour gradient never does."""
        sid = self._sid
        fuse = self._fuse
        c = fuse.get(sid, 0) + 1
        if c < 3:
            if len(fuse) > 512:
                fuse.clear()
            fuse[sid] = c
            return array(TC, (sid,)) * n
        fills = self._fills
        if len(fills) > 64:
            fills.clear()
            fills[0] = self._zero
        f = fills[sid] = array(TC, (sid,)) * self.cols
        self._fill = f
        return f[:n]

    def _bsid(self):
        """The style of an erased cell: the pen's background alone (BCE)."""
        b = self._bmap.get(self._sid)
        if b is None:
            bg = self.styles[self._sid][1]
            b = self._intern_style((0, bg, 0, 0, 0)) if bg else 0
            if len(self._bmap) > 1024:
                self._bmap.clear()
            self._bmap[self._sid] = b
        return b

    def _blank_row(self):
        b = self._bmap.get(self._sid)
        if b is None:
            b = self._bsid()
        if b:
            return [self._blank[:], array(TC, (b,)) * self.cols, self._g]
        return [self._blank[:], self._zero[:], self._g]

    # ---- input ---------------------------------------------------------------
    def feed(self, data):
        """Take what the program wrote: ``bytes`` (UTF-8, cut anywhere) or
        ``str``. Never raises."""
        s = self._decode(data)
        if not s:
            return
        g = self._g = self.gen + 1
        before = (self.cx, self.cy, self.top, self.epoch)
        self._nb = 0
        self._run(s)
        if (self._misc or before != (self.cx, self.cy, self.top, self.epoch)
                or self._stamped(g)):
            self.gen = g
            self._misc = False
        if len(self._ht) > self._hmax:
            self._hflush()
        if len(self.styles) > self._compact_at or (
                self._left >= 1024 and len(self.styles) > STYLE_LIMIT) or (
                len(self.links) > self._links_at):
            self._compact_styles()
        if self._pend:
            self._deliver()

    def _stamped(self, g):
        for r in self._rows:
            if r[2] == g:
                return True
        return False

    def _run(self, s):
        """``Parser._run`` with the frequent cases in line: the same
        events in the same order."""
        n = len(s)
        pos = 0
        if self._st:
            pos = self._slow(s, 0, n)
        cols = self.cols
        fast = _FAST.match
        stretch = _STRETCH.match
        tok = _TOK.match
        sgrc = self._sgrc
        fills = self._fills
        narrow = self.narrow
        n1 = _N1.get
        while pos < n:
            m = fast(s, pos)
            e = m.end()
            if e > pos:
                i = m.lastindex
                if i == 2:              # text, then SGR
                    t, p = m.group(1, 2)
                    if t:
                        # _text's first branch, in line
                        cx = self.cx
                        k = len(t)
                        x1 = cx + k
                        if x1 <= cols and not self._wrap and not self._tmode:
                            row = self._rows[self.cy]
                            g = row[0]
                            if not g[cx] and cx:
                                g[cx - 1] = " "
                            if x1 < len(g) and not g[x1]:
                                g[x1] = " "
                            g[cx:x1] = t
                            f = self._fill
                            row[1][cx:x1] = f[:k] if f is not None else self._fillfor(k)
                            row[2] = self._g
                            if x1 == cols:
                                self.cx = cols - 1
                                self._wrap = self._awm
                                if self._wr:
                                    self._nowrap()
                            else:
                                self.cx = x1
                            self._last = t
                        else:
                            self._text(t)
                    sid = sgrc.get((self._sid, p))
                    if sid is None:
                        sid = self._sgr(p)
                    self._sid = sid
                    self._fill = fills.get(sid)
                    pos = e
                    continue
                if i == 3:              # text, then CR LF
                    if e < n and s[e] != "\x1b":
                        c = s[e]
                        if " " <= c <= "~" or c == "\r" or c == "\n":
                            e2 = stretch(s, pos).end()  # a longer stretch: all of it
                            if e2 < n and s[e2] >= "\xa0" and narrow:
                                # it may go on with text that is not ASCII
                                e3 = self._nbulk(s, pos)
                                if e3 != pos:
                                    pos = e3
                                    continue
                                if s.find("\n", e, e2) < 0:
                                    # one line end: the rest of the stretch
                                    # starts a run that goes on past it
                                    e2 = 0
                            if e2:
                                self._plain(s, pos, e2)
                                pos = e2
                                continue
                        elif c >= "\xa0" and narrow:
                            e3 = self._nbulk(s, pos)
                            if e3 != pos:
                                pos = e3
                                continue
                    if m.end(1) > pos:
                        self._text(m.group(1))
                    self.cx = 0
                    self._wrap = False
                    self._lf()
                    pos = e
                    continue
                if e >= n:
                    self._text(m.group(1))
                    break
                c = s[e]
                if c == "\r" or c == "\n":
                    e = stretch(s, pos).end()
                    self._plain(s, pos, e)
                    if e >= n:
                        break
                elif c >= "\xa0" and narrow:
                    e = self._mixed(s, pos, e)
                    if e >= n:
                        break
                    if s[e] < "\xa0":
                        pos = e
                        continue
                    # a wide glyph or a mark is next: no ASCII to look for
                else:
                    self._text(m.group(1))
                pos = e
            elif s[pos] == "\r" or s[pos] == "\n":
                e = stretch(s, pos).end()
                self._plain(s, pos, e)
                if e >= n:
                    break
                pos = e
            m = tok(s, pos)
            if m is None:
                pos = self._slow(s, pos, n)
                continue
            i = m.lastindex
            if i == 3:
                p, inter, final = m.group(1, 2, 3)
                if final == "m" and not inter:
                    sid = sgrc.get((self._sid, p))
                    if sid is None:
                        sid = self._sgr(p)
                    self._sid = sid
                    self._fill = fills.get(sid)
                else:
                    self._csi(p, inter, final)
            elif i == 4:
                if narrow:
                    c = s[pos]
                    v = n1(c)
                    if v is None:
                        v = _narrow1(c)
                    if v:               # a narrow run starts the text
                        e = self._mixed(s, pos, pos)
                        if e != pos:
                            pos = e
                            continue
                self._utext(m.group(4))
            elif i == 5:
                self._c0(m.group(5))
            elif i == 7:
                self._esc(m.group(6), m.group(7))
            else:
                body = m.group(8)
                cut = False
                if len(body) > MAX_STRING:
                    cap = MAX_OSC52 if body[:3] == "52;" else MAX_STRING
                    if len(body) > cap:
                        body = body[:cap]
                        cut = True
                self._osc(body, m.group(9), cut)
            pos = m.end()

    # ---- SGR -------------------------------------------------------------------
    def _sgr(self, p):
        """The style id of the pen after ``CSI p m``; remembered per pen
        and parameter string."""
        sid = self._sid
        if p[:1] in ("<", "=", ">", "?"):
            return sid                  # XTMODKEYS and its query: not SGR
        fg, bg, at, ul, link = self.styles[sid]
        groups = subparams(p)
        n = len(groups)
        i = 0
        while i < n:
            gp = groups[i]
            c = gp[0]
            i += 1
            if c == 0:
                fg = bg = at = ul = 0
            elif c == 1:
                at |= BOLD
            elif c == 2:
                at |= DIM
            elif c == 3:
                at |= ITALIC
            elif c == 4:
                at &= ~_UNDER
                sub = gp[1] if len(gp) > 1 else 1
                if sub == 2:
                    at |= UNDERLINE | UNDERLINE2
                elif sub == 3:
                    at |= UNDERLINE | UNDERCURL
                elif sub:
                    at |= UNDERLINE
            elif c == 5 or c == 6:
                at |= BLINK
            elif c == 7:
                at |= REVERSE
            elif c == 8:
                at |= HIDDEN
            elif c == 9:
                at |= STRIKE
            elif c == 21:
                at = (at & ~_UNDER) | UNDERLINE | UNDERLINE2
            elif c == 22:
                at &= ~(BOLD | DIM)
            elif c == 23:
                at &= ~ITALIC
            elif c == 24:
                at &= ~_UNDER
            elif c == 25:
                at &= ~BLINK
            elif c == 27:
                at &= ~REVERSE
            elif c == 28:
                at &= ~HIDDEN
            elif c == 29:
                at &= ~STRIKE
            elif 30 <= c <= 37:
                fg = COLOR_INDEX | (c - 30)
            elif c == 38 or c == 48 or c == 58:
                col = None
                if len(gp) > 1:         # 38:5:n, 38:2:r:g:b, 38:2:space:r:g:b
                    if gp[1] == 5 and len(gp) > 2:
                        col = COLOR_INDEX | min(gp[2], 255)
                    elif gp[1] == 2 and len(gp) >= 5:
                        r, g, b = gp[3:6] if len(gp) >= 6 else gp[2:5]
                        col = (COLOR_RGB | min(r, 255) << 16 | min(g, 255) << 8
                               | min(b, 255))
                elif i < n:             # 38;5;n and 38;2;r;g;b
                    kind = groups[i][0]
                    if kind == 5:
                        if i + 1 < n:
                            col = COLOR_INDEX | min(groups[i + 1][0], 255)
                        i += 2
                    elif kind == 2:
                        if i + 3 < n:
                            col = (COLOR_RGB | min(groups[i + 1][0], 255) << 16
                                   | min(groups[i + 2][0], 255) << 8
                                   | min(groups[i + 3][0], 255))
                        i += 4
                    else:
                        i += 1
                if col is not None:
                    if c == 38:
                        fg = col
                    elif c == 48:
                        bg = col
                    else:
                        ul = col
            elif c == 39:
                fg = 0
            elif 40 <= c <= 47:
                bg = COLOR_INDEX | (c - 40)
            elif c == 49:
                bg = 0
            elif c == 53:
                at |= OVERLINE
            elif c == 55:
                at &= ~OVERLINE
            elif c == 59:
                ul = 0
            elif 90 <= c <= 97:
                fg = COLOR_INDEX | (c - 82)
            elif 100 <= c <= 107:
                bg = COLOR_INDEX | (c - 92)
            # fonts 10-20, 26, 50-52, 54, 60-65, 73-75: nothing to keep
        new = self._intern_style((fg, bg, at, ul, link))
        cache = self._sgrc
        if len(cache) > 4096:
            cache.clear()
        if len(p) <= 32:
            cache[(sid, p)] = new
        return new

    def _compact_styles(self):
        """Renumber the style table to the styles still in use, when it
        holds more than twice as many. Hot and warm rows are rewritten and
        the epoch grows: every id a client holds is void."""
        self._left = 0
        styles = self.styles
        used = set()
        zb = self._zb
        grids = [g for g in (self._main, self._alt) if g is not None]
        for grid in grids:
            for r in grid:
                if r[1].tobytes() != zb:
                    used.update(r[1])
        warm = []
        hr = self._hr
        for k in range(len(hr)):
            if hr[k]:
                pairs = array(TC)
                pairs.frombytes(hr[k])
                used.update(pairs[1::2])
                warm.append((k, pairs))
        used.add(0)
        used.add(self._sid)
        for sv in self._saved:
            if sv is not None:
                used.add(sv[3])
        links = self.links
        used_links = set([styles[i][4] for i in used])
        used_links.add(0)
        if len(styles) <= 2 * len(used) and not (
                len(links) > self._links_at and len(links) > 2 * len(used_links)):
            self._compact_at = max(STYLE_LIMIT, 2 * len(styles))
            self._links_at = max(self._links_at, 2 * len(links))
            return
        order = sorted(used)
        remap = dict(zip(order, range(len(order))))
        lorder = sorted(used_links)
        lremap = dict(zip(lorder, range(len(lorder))))
        self.links = [links[i] for i in lorder]
        self._lids = dict(zip(self.links, range(len(lorder))))
        self._link_bytes = 4 * sum(map(len, self.links))
        self._links_at = max(4096, 2 * len(lorder))
        self.styles = [styles[i][:4] + (lremap[styles[i][4]],) for i in order]
        self._sids = dict(zip(self.styles, range(len(order))))
        get = remap.__getitem__
        for grid in grids:
            for r in grid:
                if r[1].tobytes() != zb:
                    r[1] = array(TC, map(get, r[1]))
        for k, pairs in warm:
            pairs[1::2] = array(TC, map(get, pairs[1::2]))
            hr[k] = pairs.tobytes()
        self._sid = remap[self._sid]
        for k in (0, 1):
            sv = self._saved[k]
            if sv is not None:
                self._saved[k] = sv[:3] + (remap[sv[3]],) + sv[4:]
        self._sgrc.clear()
        self._bmap = {0: 0}
        self._fills = {0: self._zero}
        self._fuse = {}
        self._fill = self._fills.get(self._sid)
        self._compact_at = max(STYLE_LIMIT, 2 * len(self.styles))
        self.epoch += 1
        self._misc = True

    def _plain(self, s, a, e):
        seg = s[a:e]
        nl = seg.count("\n")
        if nl == 1 and seg[-2:] == "\r\n" and seg.find("\r") == len(seg) - 2:
            if len(seg) > 2:
                self._text(seg[:-2])
            self.cx = 0
            self._wrap = False
            self._lf()
            return
        if nl == 0:
            if "\r" not in seg:
                self._text(seg)
                return
            parts = seg.split("\r")
            if parts[0]:
                self._text(parts[0])
            for k in range(1, len(parts)):
                self.cx = 0
                self._wrap = False
                if parts[k]:
                    self._text(parts[k])
            return
        if (nl > self.rows and self._hfull and self._awm
                and not self._tmode and not self._lnm and self.bulk):
            j = seg.rfind("\n") + 1
            if seg.count("\r\n", 0, j) == nl and seg.count("\r", 0, j) == nl:
                lines = seg[:j].replace("\r\n", "\n").split("\n")
                lines.pop()
                self._bulk(lines)
                if j < len(seg):
                    self._plain(seg, j, len(seg))
                return
        lines = seg.split("\n")
        text = self._text
        lf = self._lf
        for k in range(nl + 1):
            part = lines[k]
            if part:
                if part[-1] == "\r" and part.find("\r") == len(part) - 1:
                    if len(part) > 1:
                        text(part[:-1])
                    self.cx = 0
                    self._wrap = False
                elif "\r" in part:
                    sub = part.split("\r")
                    if sub[0]:
                        text(sub[0])
                    for q in range(1, len(sub)):
                        self.cx = 0
                        self._wrap = False
                        if sub[q]:
                            text(sub[q])
                else:
                    text(part)
            if k < nl:
                lf()
                if self._lnm:
                    self.cx = 0
                    self._wrap = False

    #: set False to send every stretch through the run path (tests compare)
    bulk = True

    def _bulk(self, lines):
        """Lines of printable ASCII, each followed by CR LF, more of them
        than the screen has rows; the main screen with a full-height
        scroll region, autowrap on, no insert mode, ASCII in GL. Lines that
        scroll off before the stretch ends go to the warm tier as text."""
        n = len(lines)
        bot = self.rows - 1
        text = self._text
        lf = self._lf
        i = 0
        while True:
            # the normal way, until a line feed scrolls: the bottom row is
            # then a fresh blank one with the cursor at its start
            if i >= n:
                return
            t = lines[i]
            i += 1
            if t:
                text(t)
            self.cx = 0
            self._wrap = False
            scrolls = self.cy == bot
            lf()
            if scrolls and n - i >= bot + 1:
                break
        cols = self.cols
        rest = lines[i:] if i else lines
        if max(map(len, rest)) > cols:
            vis = []
            add = vis.append
            wm = self._wm
            base = self.top + bot       # the line the first of them is on
            for t in rest:
                if len(t) <= cols:
                    add(t)
                else:
                    q = base + len(vis)
                    vis.extend([t[a:a + cols] for a in range(0, len(t), cols)])
                    # every piece but the last continues on the next row
                    wm.update(dict.fromkeys(range(q, base + len(vis) - 1), cols))
        else:
            vis = rest
        k = len(vis) - bot              # rows that never reach the grid
        grid = self._rows
        hpush = self._hpush
        for r in grid[:bot]:
            hpush(r)
        g = self._g
        sid = self._sid
        b = self._bsid()
        if sid == 0 and b == 0:
            self._ht.extend(map(str.rstrip, vis[:k]))
            self._hr.extend([b""] * k)
            zero = self._zero
            new = [[list(t.ljust(cols)), zero[:], g] for t in vis[k:]]
        else:
            one = array(TC, (sid,))
            pad = array(TC, (b,))
            sty = {}
            run = {}
            ht = self._ht.append
            hr = self._hr.append
            for t in vis[:k]:
                m = len(t)
                r = run.get(m)
                if r is None:
                    r = run[m] = runs_of(one * m + pad * (cols - m))
                ht(t.rstrip(" "))
                hr(r)
            new = []
            for t in vis[k:]:
                m = len(t)
                st = sty.get(m)
                if st is None:
                    st = sty[m] = one * m + pad * (cols - m)
                new.append([list(t.ljust(cols)), st[:], g])
        new.append(self._blank_row())
        grid[:] = new
        self.top += len(vis)
        self.cy = bot
        for t in reversed(rest):
            if t:
                self._last = t
                break
        if len(self._ht) > self._hmax + 4096:
            self._hflush()

    # ---- text ------------------------------------------------------------------
    def _text(self, s):
        """A run of printable ASCII at the cursor, in the pen's style."""
        cols = self.cols
        cx = self.cx
        n = len(s)
        e = cx + n
        if e <= cols and not self._wrap and not self._tmode:
            row = self._rows[self.cy]
            g = row[0]
            if not g[cx] and cx:
                g[cx - 1] = " "
            if e < len(g) and not g[e]:
                g[e] = " "
            g[cx:e] = s
            f = self._fill
            row[1][cx:e] = f[:n] if f is not None else self._fillfor(n)
            row[2] = self._g
            if e == cols:
                self.cx = cols - 1
                self._wrap = self._awm
                if self._wr:
                    self._nowrap()
            else:
                self.cx = e
            self._last = s
            return
        cmap = self._cmap
        if cmap is not None:
            t = s.translate(cmap)
            if t != s:
                self._put_cells(list(map(_intern, t)))
                return
        if self._irm:
            self._put_cells(list(s))
            self._last = s
            return
        rows = self._rows
        stamp = self._g
        awm = self._awm
        i = 0
        while i < n:
            if self._wrap:
                self._wrap = False
                self._awrap(cols)
            cx = self.cx
            k = cols - cx
            if k > n - i:
                k = n - i
            e = cx + k
            row = rows[self.cy]
            g = row[0]
            if not g[cx] and cx:
                g[cx - 1] = " "
            if e < len(g) and not g[e]:
                g[e] = " "
            g[cx:e] = s[i:i + k]
            f = self._fill
            row[1][cx:e] = f[:k] if f is not None else self._fillfor(k)
            row[2] = stamp
            i += k
            if e == cols:
                self.cx = cols - 1
                if self._wr:
                    self._nowrap()
                if awm:
                    self._wrap = True
                elif i < n:
                    i = n - 1           # no autowrap: the last one stays
            else:
                self.cx = e
        self._last = s

    def _awrap(self, used):
        """Autowrap: the cursor goes to the start of the next row, and the
        row it leaves is marked: its first ``used`` cells continue there."""
        cy = self.cy
        if cy == self._bot or cy < self.rows - 1:
            wr = self._wr
            wr[(self.top if wr is self._wm else 0) + cy] = used
        self.cx = 0
        self._lf()

    def _nowrap(self):
        """The last column of the cursor's row was written or erased: the
        line does not continue on the next row (until it wraps again)."""
        wr = self._wr
        wr.pop((self.top if wr is self._wm else 0) + self.cy, None)

    def _wdrop(self, a, b):
        """Rows ``a .. b - 1`` of the screen are new: no wrap marks."""
        wr = self._wr
        if wr is self._wm:
            top = self.top
            for k in range(top + a, top + b):
                if k in wr:
                    del wr[k]
        elif b - a >= self.rows:
            wr.clear()
        else:
            for k in range(a, b):
                wr.pop(k, None)

    #: set False to send non-ASCII text through the cluster path only
    #: (tests compare)
    narrow = True

    def _mixed(self, s, pos, e):
        """``s[pos:e]`` is printable ASCII and ``s[e]`` is not ASCII. Take
        the run of ASCII and narrow characters that starts at ``pos``,
        with the SGR sequence or the CR LF after it, or the ASCII alone
        when the character at ``e`` is not one for the run. Returns where
        the input goes on."""
        if not self._awm:
            # without autowrap the cursor can stay on the last column, and
            # what follows the ASCII then joins the cell before that one
            if e > pos:
                self._text(s[pos:e])
            return e
        if e == pos:
            # the run starts with the character: not after a joiner, which
            # would take it into the cell before
            px = self.cols - 1 if self._wrap else self.cx - 1
            if px >= 0:
                g = self._rows[self.cy][0]
                c = g[px]
                if not c and px:
                    c = g[px - 1]
                if c[-1:] == _ZWJ:
                    return pos
        m = (_NFAST or _narrow_fast())(s, pos)
        if m is None or m.end(1) <= e:
            # nothing past the ASCII
            if e > pos:
                self._text(s[pos:e])
            return e
        i = m.lastindex
        if i == 3 and m.end() < len(s) and pos >= self._nb:
            e = self._nbulk(s, pos)
            if e != pos:
                return e
        self._ntext(m.group(1))
        if i == 2:
            p = m.group(2)
            sid = self._sgrc.get((self._sid, p))
            if sid is None:
                sid = self._sgr(p)
            self._sid = sid
            self._fill = self._fills.get(sid)
        elif i == 3:
            self.cx = 0
            self._wrap = False
            self._lf()
        return m.end()

    def _nbulk(self, s, pos):
        """The bulk path for lines that are not ASCII: ``s`` from ``pos``
        is text and then CR LF. When what follows is a stretch of more
        lines than the screen has rows, each ending in CR LF, of ASCII,
        narrow and wide characters and marks after a narrow one, every
        line no wider than the pane, and the pane is in the state
        ``_bulk`` asks for, the lines that scroll off before the stretch
        ends go to the warm tier as text and the last ones are written
        the normal way. Returns where the input goes on: ``pos`` when
        nothing was taken."""
        if pos < self._nb or not (self.bulk and self.narrow and self._hfull and self._awm
                                  and not self._tmode and not self._lnm):
            return pos
        pt = _NP or _patterns()
        e = pt.stretch(s, pos).end()
        j = s.rfind("\n", pos, e) + 1
        nl = s.count("\n", pos, j)
        if (nl <= self.rows or s.count("\r\n", pos, j) != nl
                or s.count("\r", pos, j) != nl):
            self._nb = e
            return pos
        seg = s[pos:j]
        if pt.badmark(seg) is not None:
            self._nb = e
            return pos
        lines = seg.replace("\r\n", "\n").split("\n")
        lines.pop()
        cols = self.cols
        # what the warm tier keeps of each line, and how many cells it is
        texts = []
        cells = []
        add = texts.append
        addc = cells.append
        clusters = pt.clusters
        ismark = pt.ismark
        for t in lines:
            found = None if t.isascii() else clusters(t)
            if not found:
                m = len(t)              # a cell per character
                add(t.rstrip(" "))
            else:
                if len(found) >= MAX_CLUSTER and pt.longmark(t) is not None:
                    # a cell over the limit: the normal way cuts it
                    self._nb = e
                    return pos
                # the cells joined with SEP: no SEP before a mark, one
                # more (the empty cell) after a wide glyph
                t2 = t.rstrip(" ")
                x = SEP.join(t2)
                found = set(found)
                if len(found) > 8:
                    x = pt.afterw(SEP, pt.marksep("", x))
                else:
                    for c in found:
                        mk = ismark.get(c)
                        if mk is None:
                            if len(ismark) > 8192:
                                ismark.clear()
                            mk = ismark[c] = pt.mchar(c) is not None
                        x = x.replace(SEP + c, c) if mk else x.replace(c, c + SEP)
                m = x.count(SEP) + 1 + len(t) - len(t2)
                add(SEP + x)
            if m > cols:
                self._nb = e
                return pos
            addc(m)
        n = len(lines)
        bot = self.rows - 1
        run = self._run
        lf = self._lf
        i = 0
        while True:
            # the normal way, until a line feed scrolls: the bottom row is
            # then a fresh blank one with the cursor at its start
            if i >= n:
                return j
            t = lines[i]
            i += 1
            if t:
                run(t)
            self.cx = 0
            self._wrap = False
            scrolls = self.cy == bot
            lf()
            if scrolls and n - i >= bot + 1:
                break
        k = n - i - bot                 # lines that never reach the grid
        grid = self._rows
        hpush = self._hpush
        for r in grid[:bot]:
            hpush(r)
        sid = self._sid
        b = self._bsid()
        if sid == 0 and b == 0:
            self._ht.extend(texts[i:i + k])
            self._hr.extend([b""] * k)
        else:
            one = array(TC, (sid,))
            pad = array(TC, (b,))
            runs = {}
            ht = self._ht.append
            hr = self._hr.append
            for q in range(i, i + k):
                m = cells[q]
                r = runs.get(m)
                if r is None:
                    r = runs[m] = runs_of(one * m + pad * (cols - m))
                ht(texts[q])
                hr(r)
        # the last lines are written from the top of an empty screen
        grid[:] = [self._blank_row() for _ in range(bot + 1)]
        self.top += bot + k
        self.cy = 0
        last = None
        for t in lines[i + k:]:
            if t:
                run(t)
                last = t
            self.cx = 0
            self._wrap = False
            lf()
        if last is None:
            # what REP repeats is the last glyph that was written
            for t in reversed(lines[i:i + k]):
                if t:
                    q = len(t)
                    while pt.mchar(t[q - 1]):
                        q -= 1
                    c = t[q - 1]
                    if pt.wchar(c):
                        self._last = [_intern(c), ""]
                    elif q < len(t) and not c.isascii():
                        self._last = [_intern(t[q - 1:])]
                    else:
                        self._last = c
                    break
        if len(self._ht) > self._hmax + 4096:
            self._hflush()
        return j

    def _ntext(self, s):
        """A run of printable ASCII and narrow characters, some of them
        not ASCII: one cell each, as ``_text`` writes them."""
        cols = self.cols
        cx = self.cx
        n = len(s)
        e = cx + n
        if e <= cols and not self._wrap and not self._tmode:
            row = self._rows[self.cy]
            g = row[0]
            if not g[cx] and cx:
                g[cx - 1] = " "
            if e < len(g) and not g[e]:
                g[e] = " "
            # one string per glyph, not one per cell
            g[cx:e] = map(_intern, s) if _BEYOND(s) else s
            f = self._fill
            row[1][cx:e] = f[:n] if f is not None else self._fillfor(n)
            row[2] = self._g
            if e == cols:
                self.cx = cols - 1
                self._wrap = self._awm
                if self._wr:
                    self._nowrap()
            else:
                self.cx = e
            self._last = s
            return
        cmap = self._cmap
        self._put_cells(list(map(_intern, s if cmap is None else s.translate(cmap))))
        if s[-1] <= "~":
            # REP repeats the last character as ``_text`` leaves it: the
            # ASCII at the end of the run, unless the character set made
            # other glyphs of it
            a = _ATAIL(s).group()
            if cmap is None or a.translate(cmap) == a:
                self._last = a

    def _put_cells(self, cl):
        """Cells at the cursor (a wide glyph is itself and then ``""``):
        the general path, with wrapping, insert mode and wide glyphs that
        do not fit before the margin."""
        cols = self.cols
        rows = self._rows
        stamp = self._g
        awm = self._awm
        n = len(cl)
        i = 0
        while i < n:
            if self._wrap:
                self._wrap = False
                self._awrap(cols)
            cx = self.cx
            k = cols - cx
            if k > n - i:
                k = n - i
            if i + k < n and not cl[i + k]:
                k -= 1                  # a wide glyph is not cut by the margin
                if k == 0:
                    if cols < 2:
                        i += 2          # it fits nowhere
                    elif awm:
                        self._awrap(cx)     # the last cell is not the line's
                    else:
                        self.cx = cols - 2
                    continue
            e = cx + k
            row = rows[self.cy]
            g = row[0]
            st = row[1]
            if self._irm:
                self._ins_cells(row, cx, k)
            if not g[cx] and cx:
                g[cx - 1] = " "
            if e < len(g) and not g[e]:
                g[e] = " "
            g[cx:e] = cl[i:i + k]
            f = self._fill
            st[cx:e] = f[:k] if f is not None else self._fillfor(k)
            row[2] = stamp
            i += k
            if e >= cols:
                self.cx = cols - 1
                if self._wr:
                    self._nowrap()
                if awm:
                    self._wrap = True
                elif i < n:
                    i = n - (1 if cl[n - 1] else 2)
            else:
                self.cx = e
        self._last = cl

    def _utext(self, s):
        """A run of non-ASCII text. A mark, a joiner, a selector or the
        second half of a flag joins the cell before the cursor, while
        that cell has room (``MAX_CLUSTER``, ``_segments``)."""
        cols = self.cols
        px = cols - 1 if self._wrap else self.cx - 1
        prev = None
        if px >= 0:
            g = self._rows[self.cy][0]
            if not g[px] and px:
                px -= 1
            prev = g[px] or None
        if self.narrow and (prev is None or prev[-1:] != _ZWJ):
            m = (_NP or _patterns()).kind(s)
            if m is not None:
                if m.lastindex == 1:
                    # wide glyphs that join nothing: each is itself and ""
                    cl = [""] * (2 * len(s))
                    cl[0::2] = map(_intern, s)
                    self._put_cells(cl)
                    return
                if (prev is not None and len(prev) == 1
                        and (prev.isascii() or _N1.get(prev) or _narrow1(prev))
                        and (px + 1 >= len(g) or g[px + 1])):
                    # marks on a narrow character: its cell, as wide as it
                    # was (and no more of them than a cell holds)
                    g[px] = _intern(prev + s[:MAX_CLUSTER - 1])
                    self._rows[self.cy][2] = self._g
                    return
        if prev is None or prev[-1:] != _ZWJ:
            if _narrow_str(s):
                self._put_cells(list(map(_intern, s)))
                return
            wide = _WIDE1.get
            for c in set(s):
                w = wide(c)
                if w is None:
                    w = _wide1(c)
                if not w:
                    break
            else:
                # wide glyphs that join nothing: each is itself and ""
                cl = [""] * (2 * len(s))
                cl[0::2] = map(_intern, s)
                self._put_cells(cl)
                return
        segs = None
        if prev is not None:
            o = ord(s[0])
            if (prev[-1:] == _ZWJ or _screen._char_width(s[0]) == 0
                    or (0x1F1E6 <= o <= 0x1F1FF and len(prev) == 1
                        and 0x1F1E6 <= ord(prev) <= 0x1F1FF)):
                segs = _segments(prev + s)
                self._join(px, segs[0][0], segs[0][1])
                segs = segs[1:]
        if segs is None:
            segs = _segments(s)
        cl = []
        add = cl.append
        for t, w in segs:
            if w == 1:
                add(_intern(t))
            elif w == 2:
                add(_intern(t))
                add("")
        if cl:
            self._put_cells(cl)

    def _join(self, x, text, w):
        """The glyph at column ``x`` of the cursor's row grew to ``text``,
        ``w`` columns wide."""
        cols = self.cols
        row = self._rows[self.cy]
        g = row[0]
        # (the width of the pane, not the length of the row: a row keeps
        # its cells beyond the width of a pane made narrower, and a ``""``
        # at ``cols`` is the kept half of a glyph the width cuts, not a
        # second cell of this one on the screen)
        w0 = 2 if x + 1 < cols and not g[x + 1] else 1
        if w == 2 and w0 == 1:
            # a selector made it wide: it takes the next cell too
            if x + 2 <= cols:
                if x + 2 < len(g) and not g[x + 2]:
                    g[x + 2] = " "
                g[x + 1] = ""
                row[1][x + 1] = row[1][x]
                if x + 2 >= cols:
                    self.cx = cols - 1
                    self._wrap = self._awm
                    if self._wr:
                        self._nowrap()
                else:
                    self.cx = x + 2
                    self._wrap = False
        elif w == 1 and w0 == 2:
            # a selector made it narrow: its second cell is free again
            g[x + 1] = " "
            self.cx = x + 1
            self._wrap = False
        elif w == 1 and x + 1 == cols and cols < len(g) and not g[cols]:
            # a glyph the width cuts is narrow now: the half the row kept
            # is not part of it (the cursor stays where it is, at the
            # last column with the wrap pending)
            g[cols] = " "
        g[x] = _intern(text)
        row[2] = self._g

    def _rep(self, n):
        last = self._last
        if not last:
            return
        n = min(n, self.cols * self.rows)
        if type(last) is str:
            c = last[-1]
            if c.isascii():
                self._text(c * n)
            else:
                self._ntext(c * n)      # a narrow character of a mixed run
            self._last = last
        elif last[-1]:
            self._put_cells(last[-1:] * n)
        elif len(last) > 1:
            self._put_cells(last[-2:] * n)

    # ---- cursor movement -----------------------------------------------------
    def _lf(self):
        """Index: one row down, scrolling at the bottom margin."""
        cy = self.cy
        if cy == self._bot:
            if self._hfull:
                rows = self._rows
                r = rows.pop(0)
                g = r[0]
                t = "".join(g)
                if len(t) == len(g) and t.isascii():
                    self._ht.append(t.rstrip(" "))
                else:
                    self._ht.append(_cells_compact(g, t))
                st = r[1]
                self._hr.append(b"" if st.tobytes() == self._zb else runs_of(st))
                if self._bmap.get(self._sid):
                    rows.append(self._blank_row())
                else:
                    if self._sid not in self._bmap:
                        self._bsid()
                        rows.append(self._blank_row())
                    else:
                        rows.append([self._blank[:], self._zero[:], self._g])
                self.top += 1
            else:
                self._scroll_up(self._top, self._bot, 1, True)
        elif cy < self.rows - 1:
            self.cy = cy + 1

    def _ri(self):
        """Reverse index: one row up, scrolling at the top margin."""
        cy = self.cy
        if cy == self._top:
            self._scroll_down(self._top, self._bot, 1)
        elif cy > 0:
            self.cy = cy - 1

    def _scroll_up(self, top, bot, n, hist):
        """Rows ``top..bot`` move up by ``n``. With ``hist`` on the main
        screen and ``top == 0`` the rows that leave go to the history."""
        rows = self._rows
        n = min(n, bot - top + 1)
        if n <= 0:
            return
        g = self._g
        if hist and top == 0 and rows is self._main:
            for r in rows[:n]:
                self._hpush(r)
            del rows[:n]
            rows[bot - n + 1:bot - n + 1] = [self._blank_row() for _ in range(n)]
            wm = self._wm
            if wm and bot < self.rows - 1:
                # so did their wrap marks
                _wshift(wm, self.top + bot + 1, self.top + self.rows + n, n)
            self.top += n
            # the rows below the region kept their place on the screen
            # while the line numbers moved: they are sent again
            for r in rows[bot + 1:]:
                r[2] = g
            return
        del rows[top:top + n]
        rows[bot - n + 1:bot - n + 1] = [self._blank_row() for _ in range(n)]
        for r in rows[top:bot + 1]:
            r[2] = g
        wr = self._wr
        if wr:
            base = self.top if wr is self._wm else 0
            _wshift(wr, base + top, base + bot + 1, -n)

    def _scroll_down(self, top, bot, n):
        rows = self._rows
        n = min(n, bot - top + 1)
        if n <= 0:
            return
        g = self._g
        del rows[bot - n + 1:bot + 1]
        rows[top:top] = [self._blank_row() for _ in range(n)]
        for r in rows[top:bot + 1]:
            r[2] = g
        wr = self._wr
        if wr:
            base = self.top if wr is self._wm else 0
            _wshift(wr, base + top, base + bot + 1, n)

    def _tab(self, n):
        tabs = self._tabs
        cx = self.cx
        last = self.cols - 1
        for _ in range(min(n, self.cols)):
            i = bisect_right(tabs, cx)
            cx = tabs[i] if i < len(tabs) else last
            if cx >= last:
                cx = last
                break
        self.cx = cx

    def _back_tab(self, n):
        tabs = self._tabs
        cx = self.cx
        for _ in range(min(n, self.cols)):
            i = bisect_right(tabs, cx - 1) - 1
            cx = tabs[i] if i >= 0 else 0
            if cx <= 0:
                break
        self.cx = cx
        self._wrap = False

    def _goto(self, x, y):
        """Absolute position; ``y`` counts from the region top in origin
        mode. Clamped."""
        if self._origin:
            y += self._top
            if y > self._bot:
                y = self._bot
            elif y < self._top:
                y = self._top
        elif y >= self.rows:
            y = self.rows - 1
        elif y < 0:
            y = 0
        if x >= self.cols:
            x = self.cols - 1
        elif x < 0:
            x = 0
        self.cx = x
        self.cy = y
        self._wrap = False

    def _up(self, n):
        cy = self.cy
        lim = self._top if cy >= self._top else 0
        self.cy = max(lim, cy - n)
        self._wrap = False

    def _down(self, n):
        cy = self.cy
        lim = self._bot if cy <= self._bot else self.rows - 1
        self.cy = min(lim, cy + n)
        self._wrap = False

    # ---- erase, insert, delete ------------------------------------------------
    def _erase(self, row, a, b):
        """Cells ``a..b-1`` of the cursor's row become blanks in the erase
        style."""
        if b <= a:
            return
        if b >= self.cols and self._wr:
            self._nowrap()
        g = row[0]
        if a and not g[a]:
            g[a - 1] = " "
        if b < len(g) and not g[b]:
            g[b] = " "
        n = b - a
        g[a:b] = self._blank[:n]
        bs = self._bsid()
        row[1][a:b] = self._zero[:n] if not bs else array(TC, (bs,)) * n
        row[2] = self._g

    def _erase_rows(self, a, b):
        """Rows ``a..b-1`` become blank rows of the pane width."""
        rows = self._rows
        for y in range(a, b):
            rows[y] = self._blank_row()
        if self._wr:
            self._wdrop(a, b)

    def _cut_tail(self, row):
        """Drop the cells a narrower pane kept beyond its width."""
        cols = self.cols
        g = row[0]
        if len(g) > cols:
            if not g[cols]:
                g[cols - 1] = " "
            del g[cols:]
            del row[1][cols:]

    def _ed(self, mode):
        cy = self.cy
        if mode == 0:
            row = self._rows[cy]
            self._cut_tail(row)
            self._erase(row, self.cx, self.cols)
            self._erase_rows(cy + 1, self.rows)
        elif mode == 1:
            self._erase_rows(0, cy)
            self._erase(self._rows[cy], 0, self.cx + 1)
        elif mode == 2:
            self._erase_rows(0, self.rows)
        elif mode == 3:
            self._hclear()

    def _el(self, mode):
        row = self._rows[self.cy]
        if mode == 0:
            self._cut_tail(row)
            self._erase(row, self.cx, self.cols)
        elif mode == 1:
            self._erase(row, 0, self.cx + 1)
        elif mode == 2:
            self._rows[self.cy] = self._blank_row()
            if self._wr:
                self._nowrap()

    def _blanks(self, n):
        bs = self._bsid()
        return self._blank[:n], (self._zero[:n] if not bs else array(TC, (bs,)) * n)

    def _ins_cells(self, row, x, n):
        """ICH: ``n`` blanks at column ``x``, the rest of the row moves
        right and falls off the margin."""
        cols = self.cols
        n = min(n, cols - x)
        if n <= 0:
            return
        g = row[0]
        st = row[1]
        if x and not g[x]:
            g[x - 1] = " "
            g[x] = " "
        if cols - n > x and not g[cols - n]:
            g[cols - n - 1] = " "
        if len(g) > cols and not g[cols]:
            g[cols] = " "
        bg, bst = self._blanks(n)
        g[x:cols] = bg + g[x:cols - n]
        st[x:cols] = bst + st[x:cols - n]
        row[2] = self._g

    def _del_cells(self, row, x, n):
        """DCH: ``n`` cells at column ``x`` go, the rest of the row moves
        left, blanks come in at the margin."""
        cols = self.cols
        n = min(n, cols - x)
        if n <= 0:
            return
        g = row[0]
        st = row[1]
        if x and not g[x]:
            g[x - 1] = " "
            g[x] = " "
        if x + n < cols and not g[x + n]:
            g[x + n] = " "
        if len(g) > cols and not g[cols]:
            g[cols - 1] = " "
            g[cols] = " "
        bg, bst = self._blanks(n)
        g[x:cols] = g[x + n:cols] + bg
        st[x:cols] = st[x + n:cols] + bst
        row[2] = self._g

    # ---- history (warm tier) ---------------------------------------------------
    def _hpush(self, r):
        """A row leaves the top of the main screen."""
        g = r[0]
        t = "".join(g)
        if len(t) == len(g) and t.isascii():
            self._ht.append(t.rstrip(" "))
        else:
            self._ht.append(_cells_compact(g, t))
        st = r[1]
        self._hr.append(b"" if st.tobytes() == self._zb else runs_of(st))

    def _hlimits(self):
        """After a limit changed: the warm tier is flushed when it holds
        ``_hmax`` rows, down to ``_hkeep``."""
        self._hkeep = min(self.history_limit, 4 * self.warm_rows)
        self._hslack = max(16, min(1024, self._hkeep // 4))
        self._hmax = self._hkeep + self._hslack

    def set_history(self, history_limit=None, history_bytes=None, warm_rows=None):
        """Change the history limits of a living pane."""
        if history_limit is not None:
            self.history_limit = max(0, int(history_limit))
        if history_bytes is not None:
            self.history_bytes = max(0, int(history_bytes))
        if warm_rows is not None:
            self.warm_rows = max(0, int(warm_rows))
        self._hlimits()
        self._hflush()

    def _evict(self):
        """The oldest block leaves the memory: to the spill hook, or
        nowhere."""
        cold = self._cold
        if self._nraw == len(cold):
            self._nraw -= 1
        b = cold.pop(0)
        first, n, data = b
        self._cold_bytes -= len(data)
        if self._hpend:
            self._hdrop(b)
        if self.on_spill is not None:
            try:
                self.on_spill(first, n, _hist.compress_block(data))
            except Exception:  # noqa: BLE001  (a full disk must not stop the pane)
                self.spill_errors += 1

    def _pack(self, limit):
        """Up to ``limit`` rows from the head of the warm tier become one
        raw block."""
        ht = self._ht
        hr = self._hr
        wm = self._wm
        k, data = _hist.make_block(self._hfirst, ht, hr, self.styles, self.links,
                                   limit, wm)
        self._cold.append([self._hfirst, k, data])
        self._cold_bytes += len(data)
        self._nraw += 1
        del ht[:k]
        del hr[:k]
        if wm:
            self._wforget(self._hfirst, self._hfirst + k)   # the block has them
        self._hfirst += k
        self._left += k

    def _wforget(self, a, b):
        """The lines ``a .. b - 1`` left the warm tier: so do their wrap
        marks."""
        wm = self._wm
        if len(wm) < b - a:
            gone = [k for k in wm if a <= k < b]
        else:
            gone = wm.keys() & range(a, b)
        for k in gone:
            del wm[k]

    def _compress_one(self):
        cold = self._cold
        b = cold[len(cold) - self._nraw]
        self._cold_bytes -= len(b[2])
        b[2] = _hist.compress_block(b[2])
        self._cold_bytes += len(b[2])
        self._nraw -= 1

    def _hdrop(self, b):
        """Block ``b`` left the history: when it was handed out, its
        answer is no longer wanted."""
        pend = self._hpend
        for tok in pend:
            if pend[tok] is b:
                del pend[tok]
                self._hpb -= len(b[2])
                return

    def _hand_out(self):
        """The oldest raw block of the tail goes to ``on_compress``; it
        stays in the history, raw, until ``compressed`` brings its
        other form."""
        cold = self._cold
        b = cold[len(cold) - self._nraw]
        tok = self._htok = self._htok + 1
        self._nraw -= 1
        self._hpend[tok] = b
        self._hpb += len(b[2])
        try:
            self.on_compress(tok, b[2])
        except Exception:  # noqa: BLE001  (a failing worker must not stop the pane)
            self.compress_errors += 1
            self.compressed(tok, None)

    def compressed(self, token, block):
        """The answer to ``on_compress(token, raw)``: ``block`` is
        ``vt_history.compress_block(raw)``, or None (the caller gave up:
        the emulator compresses the block itself). Call it on the thread
        that feeds the pane. True when the block took its compressed
        form; False when it had left the history in the meantime (or the
        token is not one of this pane's): the answer is dropped."""
        b = self._hpend.pop(token, None)
        if b is None:
            return False
        raw = b[2]
        self._hpb -= len(raw)
        ok = False
        if block is not None:
            try:
                ok = (block[:4] == _hist.ZIP
                      and _hist.block_info(block) == (b[0], b[1]))
            except (ValueError, zlib.error):
                ok = False
            if not ok:
                self.compress_errors += 1       # not that block: made here
        block = bytes(block) if ok else _hist.compress_block(raw)
        b[2] = block
        self._cold_bytes += len(block) - len(raw)
        c = self._hcache
        if c is not None and c[0] is b:
            self._hcache = (b, block, c[2])     # the same rows
        if self._cold_bytes - self._hpb > self.history_bytes and not self._hbusy:
            self._hsqueeze()
        return True

    def _hsqueeze(self):
        """The cold tier is over ``history_bytes``: raw blocks are
        compressed (handed out when there is somebody to do it and fewer
        than ``PENDING_MAX`` are out), then the oldest blocks leave. A
        block handed out counts nothing here: its size is not known
        yet."""
        cold = self._cold
        budget = self.history_bytes
        self._hbusy = True
        try:
            while self._cold_bytes - self._hpb > budget and cold:
                if not self._nraw:
                    self._evict()
                elif self.on_compress is not None and len(self._hpend) < PENDING_MAX:
                    self._hand_out()
                else:
                    self._compress_one()
        finally:
            self._hbusy = False

    def _hflush(self):
        """Hold the history to its limits. Rows beyond ``history_limit``
        leave; the warm tier over its cap is packed into raw blocks (no
        compression on this path: that waits for ``housekeep`` or for the
        byte budget to ask for it); blocks over ``history_bytes`` are
        compressed, then the oldest leave."""
        ht = self._ht
        cold = self._cold
        low = self.top - self.history_limit
        while cold and cold[0][0] + cold[0][1] <= low:
            self._evict()
        if self.on_spill is None and not cold and self._hfirst < low:
            d = min(low - self._hfirst, len(ht))
            del ht[:d]
            del self._hr[:d]
            if self._wm:
                self._wforget(self._hfirst, self._hfirst + d)
            self._hfirst += d
            self._left += d
        keep = self._hkeep
        small = self._hslack // 2
        while len(ht) - keep > small:
            self._pack(len(ht) - keep)
        while cold and cold[0][0] + cold[0][1] <= low:
            self._evict()
        if self._cold_bytes - self._hpb > self.history_bytes and cold:
            self._hsqueeze()

    def housekeep(self):
        """One step of work for an idle moment: pack the warm rows beyond
        ``warm_rows`` into a block, or compress a block. Returns True
        while there is more to do. ``feed`` never compresses unless the
        byte budget forces it, so a server calls this when a pane is
        quiet."""
        over = len(self._ht) - self.warm_rows
        if self._nraw:
            self._compress_one()
        elif over > self._hslack // 2:
            self._pack(over)
            self._compress_one()
            over = len(self._ht) - self.warm_rows
        else:
            return False
        if self._cold_bytes - self._hpb > self.history_bytes:
            self._hflush()
        return bool(self._nraw) or over > self._hslack // 2

    def _hclear(self):
        """``CSI 3 J``: the scrollback is gone (it is not spilled)."""
        self._ht = []
        self._hr = []
        if self._wm:
            self._wforget(self._hfirst, self.top)
        self._hfirst = self.top
        self._cold = []
        self._cold_bytes = 0
        self._nraw = 0
        self._hpend = {}            # their answers are dropped
        self._hpb = 0
        self._hcache = None
        self.epoch += 1

    @property
    def history_first(self):
        """Absolute number of the oldest line of history in memory; equal
        to ``top`` when there is none. History is the lines
        ``history_first .. top - 1``; the screen starts at ``top``."""
        first = self._cold[0][0] if self._cold else self._hfirst
        low = self.top - self.history_limit
        return first if first > low else low

    def _block(self, b):
        """The decoded rows of cold block ``b``; the last one is kept."""
        c = self._hcache
        if c is not None and c[0] is b and c[1] is b[2]:
            return c[2]
        got = _hist.decode_block_wraps(b[2])
        self._hcache = (b, b[2], got)
        return got

    def _hspan(self, first, count):
        lo = self.history_first
        if first is None:
            first = lo
        a = first if first > lo else lo
        b = self.top if count is None else min(self.top, first + count)
        return a, b

    def _hparts(self, a, b):
        """The stored pieces of the history lines ``a .. b - 1``: tuples
        ``(rows, styles, links)`` with ``rows`` a list of warm rows; the
        tables are None for rows over the pane's own."""
        for blk in self._cold:
            end = blk[0] + blk[1]
            if end <= a:
                continue
            if blk[0] >= b:
                break
            _first, rows, styles, links, _wraps = self._block(blk)
            yield (rows[max(a, blk[0]) - blk[0]:min(b, end) - blk[0]], styles, links)
        wf = self._hfirst
        wa = max(a, wf) - wf
        wb = b - wf
        if wb > wa:
            yield (list(zip(self._ht[wa:wb], self._hr[wa:wb])), None, None)

    def history_text(self, first=None, count=None):
        """The history lines ``first .. first + count - 1`` (absolute
        numbers; those that are in memory) as plain text, oldest first.
        With no arguments: all of it."""
        a, b = self._hspan(first, count)
        out = []
        for rows, _styles, _links in self._hparts(a, b):
            out.extend([plain_text(t) for t, _r in rows])
        return out

    def history_rows(self, first=None, count=None):
        """The same lines as rows ``[glyphs, styles, 0]`` in the shape of
        the screen's rows, at least ``cols`` wide, with ids of this
        pane's style table (the styles of a cold block are added to it).
        ``lines`` also reaches the screen."""
        a, b = self._hspan(first, count)
        cols = self.cols
        out = []
        for rows, styles, links in self._hparts(a, b):
            if styles is None:
                out.extend([expand_row(t, r, cols) for t, r in rows])
                continue
            ids = None
            for t, r in rows:
                row = expand_row(t, r, cols)
                if r:
                    if ids is None:
                        lmap = [self._link_id(u) for u in links]
                        ids = [self._intern_style(st[:4] + (lmap[st[4]],))
                               for st in styles]
                    row[1] = array(TC, map(ids.__getitem__, row[1]))
                out.append(row)
        return out

    def lines(self, first, count):
        """Rows by absolute line number across the history and the main
        screen: ``(first line returned, rows)``. The rows of the screen
        are the emulator's own: read, do not change."""
        lo = self.history_first
        a = first if first > lo else lo
        b = first + count
        out = self.history_rows(a, max(0, min(b, self.top) - a)) if a < self.top else []
        if b > self.top:
            y0 = max(a, self.top) - self.top
            out.extend(self._main[y0:b - self.top])
        return a, out

    def _wrows(self, a, b):
        """``(text, cells)`` of the lines ``a .. b - 1`` of the history and
        the main screen: the text as the warm tier keeps it, and the wrap
        mark (0 when the line ends on this row)."""
        top = self.top
        for blk in self._cold:
            end = blk[0] + blk[1]
            if end <= a:
                continue
            if blk[0] >= b:
                break
            first, rows, _styles, _links, wraps = self._block(blk)
            get = wraps.get
            for i in range(max(a, first) - first, min(b, end) - first):
                yield rows[i][0], get(i, 0)
        get = self._wm.get
        wf = self._hfirst
        ht = self._ht
        for n in range(max(a, wf), min(b, top)):
            yield ht[n - wf], get(n, 0)
        cols = self.cols
        main = self._main
        for n in range(max(a, top), min(b, top + len(main))):
            w = get(n, 0)
            yield _cells_text(main[n - top][0], w or cols), w

    def _wrows_screen(self, a, b):
        """The same for the rows ``a .. b - 1`` of the screen shown."""
        wr = self._wr
        base = self.top if wr is self._wm else 0
        cols = self.cols
        rows = self._rows
        for y in range(max(a, 0), min(b, len(rows))):
            w = wr.get(base + y, 0)
            yield _cells_text(rows[y][0], w or cols), w

    def row_wrapped(self, line, screen=False):
        """True when the line with the absolute number ``line`` (history
        or main screen) continues on the next row: autowrap took the
        cursor there. With ``screen`` True, ``line`` is a row of the
        screen shown, 0 at the top (the alternate screen has no line
        numbers)."""
        if screen:
            wr = self._wr
            return (0 <= line < self.rows
                    and (self.top if wr is self._wm else 0) + line in wr)
        if line < self.history_first:
            return False
        if line >= self._hfirst:
            return line in self._wm
        for blk in self._cold:
            if blk[0] <= line < blk[0] + blk[1]:
                return line - blk[0] in self._block(blk)[4]
        return False

    def text_range(self, line0, col0, line1, col1, screen=False):
        """The text from column ``col0`` of line ``line0`` up to, not
        including, column ``col1`` of line ``line1``: absolute line
        numbers over the history and the main screen alike, columns from
        0. Rows of one wrapped line are joined as they were written; a
        row that ends its line is followed by ``"\\n"`` (not the last one)
        and loses the blanks at its end. A wide glyph is taken whole when
        either of its cells is in the range. What lies outside the lines
        in memory, or past the end of a row, is left out; a range that
        ends before it starts is ``""``. For whole lines give ``col0 = 0``
        and a ``col1`` of ``MAX_COLS``.

        A row of the screen is read up to the pane width, a wrapped row
        up to the width it wrapped at, whatever the pane's width is now.
        With ``screen`` True the lines are rows of the screen shown, 0 at
        the top: the way to read the alternate screen."""
        if screen:
            lo, hi = 0, self.rows
        else:
            lo, hi = self.history_first, self.top + len(self._main)
        if line0 < lo:
            line0, col0 = lo, 0
        if line1 >= hi:
            line1, col1 = hi - 1, None
        elif col1 < 0:
            col1 = 0
        if col0 < 0:
            col0 = 0
        if line1 < line0 or (line1 == line0 and col1 is not None and col1 <= col0):
            return ""
        src = (self._wrows_screen if screen else self._wrows)(line0, line1 + 1)
        out = []
        add = out.append
        n = line0
        for t, w in src:
            if n == line0 or n == line1:
                t = row_text(t, w, col0 if n == line0 else 0,
                             col1 if n == line1 else None)
            elif w or t[:1] == SEP:
                t = row_text(t, w)
            add(t)
            if not w and n < line1:
                add("\n")
            n += 1
        return "".join(out)

    def logical_lines(self, first=None, count=None):
        """The lines ``first .. first + count - 1`` (absolute numbers,
        history and main screen; all of them with no arguments) as whole
        lines: a list of ``(line, rows, text)``, the number of the first
        row, how many rows the line takes and its text with the rows
        joined. ``history_text`` gives the same rows one by one. A line
        cut by the span is given as far as the span goes."""
        lo = self.history_first
        hi = self.top + len(self._main)
        if first is None:
            first = lo
        a = first if first > lo else lo
        b = hi if count is None else min(hi, first + count)
        out = []
        parts = []
        start = n = a
        for t, w in self._wrows(a, b):
            parts.append(row_text(t, w) if w or t[:1] == SEP else t)
            n += 1
            if not w or n == b:
                out.append((start, n - start, "".join(parts)))
                parts = []
                start = n
        return out

    def _wrap_dump(self):
        """The wrap marks as tests compare them, whatever tier a line is
        in: ``({line: cells}`` from ``history_first`` on, the marks of the
        alternate screen or None``)``."""
        lo = self.history_first
        out = {}
        for blk in self._cold:
            got = self._block(blk)
            for i, w in got[4].items():
                if got[0] + i >= lo:
                    out[got[0] + i] = w
        for n, w in self._wm.items():
            if n >= lo:
                out[n] = w
        return out, (None if self._wa is None else dict(self._wa))

    def history_chunks(self):
        """``(first line, [plain text of each line])`` per stored piece of
        the history, oldest first: what a search walks, one block in
        memory at a time."""
        a, b = self._hspan(None, None)
        n = a
        for rows, _styles, _links in self._hparts(a, b):
            yield n, [plain_text(t) for t, _r in rows]
            n += len(rows)

    def history_stats(self):
        """Rows and bytes per tier."""
        return {
            "first": self.history_first, "top": self.top,
            "warm_rows": len(self._ht),
            "warm_bytes": (sum(map(sys.getsizeof, self._ht))
                           + sum([sys.getsizeof(r) for r in self._hr if r])
                           + sys.getsizeof(self._ht) + sys.getsizeof(self._hr)),
            "cold_rows": sum(b[1] for b in self._cold),
            "cold_bytes": self._cold_bytes,
            "blocks": len(self._cold),
            "raw_blocks": self._nraw + len(self._hpend),
            "pending_blocks": len(self._hpend),
        }

    def _hist_dump(self):
        """The history as ``(cells, styles)`` per line, the styles as
        tuples with the link as its URL: the same whatever tier a line is
        in (tests compare with it)."""
        out = []
        a, b = self._hspan(None, None)
        for rows, styles, links in self._hparts(a, b):
            if styles is None:
                styles, links = self.styles, self.links
            for t, r in rows:
                row = expand_row(t, r, 0)
                out.append((row[0], [styles[i][:4] + (links[styles[i][4]],)
                                     for i in row[1]]))
        return out

    def _link_id(self, url):
        """The id of a hyperlink target in the pane's link table; 0 (no
        link) for a new one the table has no room for: ``MAX_LINKS``
        entries, ``MAX_LINK_BYTES`` of text."""
        lid = self._lids.get(url)
        if lid is None:
            if len(self.links) >= MAX_LINKS or len(url) > MAX_URL:
                return 0
            n = self._link_bytes + 4 * len(url)
            if n > MAX_LINK_BYTES:
                return 0
            lid = self._lids[url] = len(self.links)
            self.links.append(url)
            self._link_bytes = n
        return lid

    # ---- controls ---------------------------------------------------------------
    def _c0(self, c):
        if c == "\n" or c == "\x0b" or c == "\x0c":
            self._lf()
            if self._lnm:
                self.cx = 0
                self._wrap = False
        elif c == "\r":
            self.cx = 0
            self._wrap = False
        elif c == "\x08":
            if self.cx:
                self.cx -= 1
            self._wrap = False
        elif c == "\t":
            self._tab(1)
        elif c == "\x07":
            self._bell()
        elif c == "\x0e":
            self._gl = 1
            self._upd()
        elif c == "\x0f":
            self._gl = 0
            self._upd()
        # NUL, ENQ (never answered), DEL and the rest: nothing

    def _c1(self, o):
        if o == 0x84:
            self._lf()
        elif o == 0x85:
            self.cx = 0
            self._wrap = False
            self._lf()
        elif o == 0x88:
            self._hts()
        elif o == 0x8d:
            self._ri()

    def _bell(self):
        self.bells += 1
        self._misc = True

    #: BEL characters seen
    bells = 0

    # ---- replies and strings ---------------------------------------------------
    def _reply(self, text):
        """Answer the program. Every reply is built here from numbers and
        fixed text: nothing a program wrote (a title, a string body, a
        clipboard) is ever sent back to it."""
        if self.on_reply is not None:
            self._pend.append((text.encode("ascii"),))

    def _deliver(self):
        """Run the callbacks the feed collected, in order. They run after
        the input is consumed and the pane is whole again, so a callback
        that raises (a PTY that is gone) costs the rest of this list and
        nothing else."""
        pend = self._pend
        self._pend = []
        for item in pend:
            if len(item) == 1:
                cb = self.on_reply
                if cb is not None:
                    cb(item[0])
            else:
                cb = self.on_clipboard
                if cb is not None:
                    cb(item[0], item[1])

    def _da(self, a):
        if a[0] == 0:
            self._reply(DA1)

    def _dsr(self, a):
        if a[0] == 5:
            self._reply("\x1b[0n")
        elif a[0] == 6:
            y = self.cy - self._top if self._origin else self.cy
            self._reply("\x1b[%d;%dR" % (y + 1, self.cx + 1))
        else:
            self._unknown("CSI %dn" % a[0])

    def _dec_dsr(self, a):
        n = a[0]
        if n == 6:
            y = self.cy - self._top if self._origin else self.cy
            self._reply("\x1b[?%d;%d;1R" % (y + 1, self.cx + 1))
        elif n == 15:
            self._reply("\x1b[?13n")        # no printer
        elif n == 25:
            self._reply("\x1b[?20n")        # user-defined keys unlocked
        elif n == 26:
            self._reply("\x1b[?27;1;0;0n")  # keyboard: North American
        elif n in (53, 55, 56, 62, 63, 75, 85, 996):
            pass                            # locator, macros, checksums, theme
        else:
            self._unknown("CSI ?%dn" % n)

    def _decrqm(self, n, private):
        """DECRQM: 1 set, 2 reset, 4 permanently reset, 0 not known."""
        if private:
            v = self._dec_mode_get(n)
            if v is None:
                state = 4 if n in _DEC_IGNORED else 0
            else:
                state = 1 if v else 2
            self._reply("\x1b[?%d;%d$y" % (n, state))
        else:
            if n == 4:
                state = 1 if self._irm else 2
            elif n == 20:
                state = 1 if self._lnm else 2
            else:
                state = 4 if n in (2, 12) else 0
            self._reply("\x1b[%d;%d$y" % (n, state))

    def _osc(self, body, term, cut):
        code, _sep, rest = body.partition(";")
        # (isdecimal, not isdigit: int() takes the first kind only, and a
        # superscript two in the number must not raise out of feed)
        if not code.isdecimal() or len(code) > 5:
            self._unknown("OSC " + code[:8])
            return
        n = int(code)
        if n == 0 or n == 2:
            if rest != self.title:
                self.title = rest
                self._misc = True
        elif n == 8:
            _params, _sep, url = rest.partition(";")
            st = self.styles[self._sid]
            link = self._link_id(url) if url else 0
            if st[4] != link:
                self._set_pen(self._intern_style(st[:4] + (link,)))
        elif n == 133:
            self._mark(rest)
        elif n == 7:
            if rest != self.cwd:
                self.cwd = rest
                self._misc = True
        elif n == 10 or n == 11 or n == 12:
            # a list: each further parameter is for the next colour
            for part in rest.split(";")[:3]:
                if part == "?" and n <= 12:
                    rgb = (self.default_fg, self.default_bg, self.cursor_color)[n - 10]
                    self._reply("\x1b]%d;rgb:%02x%02x/%02x%02x/%02x%02x%s" % (
                        n, rgb[0], rgb[0], rgb[1], rgb[1], rgb[2], rgb[2],
                        "\x07" if term == "\x07" else "\x1b\\"))
                n += 1
        elif n == 52:
            self._osc52(rest, cut)
        elif n in _OSC_IGNORED:
            pass
        else:
            self._unknown("OSC %d" % n)

    def _osc52(self, rest, cut):
        sel, _sep, data = rest.partition(";")
        cb = self.on_clipboard
        if cut or cb is None or not _sep or data == "?" or len(sel) > 16:
            return                      # a read is never answered
        try:
            raw = base64.b64decode(data.encode("ascii", "replace"), validate=True)
        except (binascii.Error, ValueError):
            return
        if len(raw) <= MAX_OSC52:
            self._pend.append((sel, raw))

    def _mark(self, rest):
        """OSC 133: A prompt starts, B the command line starts, C its
        output starts, D it ended (argument: the exit status)."""
        kind = rest[:1]
        if kind not in ("A", "B", "C", "D") or self._rows is not self._main:
            return
        marks = self.marks
        marks.append((self.top + self.cy, kind, rest[2:66]))
        if len(marks) > 4096:
            del marks[:1024]
        self._misc = True

    def _dcs(self, p, inter, final, body, cut):
        # DECRQSS ($q), XTGETTCAP (+q) and the rest: nothing is answered,
        # because the answer would repeat what the program sent
        if (inter + final) not in ("$q", "+q", "q", "+p", "=s", "|", "{", "p", "z"):
            self._unknown("DCS " + p[:16] + inter[:4] + final)

    def _hts(self):
        cx = self.cx
        tabs = self._tabs
        i = bisect_right(tabs, cx)
        if i == 0 or tabs[i - 1] != cx:
            tabs.insert(i, cx)

    def _unknown(self, what):
        self.unknown += 1
        log = self.unknown_log
        log.append(what)
        if len(log) > 32:
            del log[:16]

    # ---- ESC ------------------------------------------------------------------
    def _esc(self, inter, final):
        if not inter:
            if final == "7":
                self._save_cursor()
            elif final == "8":
                self._restore_cursor()
            elif final == "M":
                self._ri()
            elif final == "D":
                self._lf()
            elif final == "E":
                self.cx = 0
                self._wrap = False
                self._lf()
            elif final == "H":
                self._hts()
            elif final == "c":
                self._ris()
            elif final == "=":
                self.modes.keypad = True
                self._misc = True
            elif final == ">":
                self.modes.keypad = False
                self._misc = True
            elif final == "Z":
                self._reply(DA1)        # DECID
            elif final in "\\NOnolm|}~g":
                pass                    # ST; single and locking shifts; memory lock; bell
            else:
                self._unknown("ESC " + final)
            return
        if len(inter) > MAX_INTER:
            self._unknown("ESC " + inter + final)
            return
        if inter in ("(", ")", "*", "+", "-", ".", "/"):
            if inter == "(" or inter == ")":
                self._gset[0 if inter == "(" else 1] = (
                    _DEC_GRAPHICS if final == "0" else None)
                self._upd()
            return
        if inter == "#":
            if final == "8":
                self._decaln()
            elif final not in "3456":
                self._unknown("ESC #" + final)
            return
        if inter == "%" or inter == " ":
            return                      # character set selection, 7/8-bit controls
        self._unknown("ESC " + inter + final)

    def _save_cursor(self):
        self._saved[1 if self._rows is self._alt else 0] = (
            self.cx, self.cy, self._wrap, self._sid, self._origin,
            self._gset[0], self._gset[1], self._gl)

    def _restore_cursor(self):
        sv = self._saved[1 if self._rows is self._alt else 0]
        if sv is None:
            self.cx = 0
            self.cy = 0
            self._wrap = False
            self._origin = self.modes.origin = False
            self._gset = [None, None]
            self._gl = 0
            self._set_pen(0)
        else:
            self.cx = min(sv[0], self.cols - 1)
            self.cy = min(sv[1], self.rows - 1)
            self._wrap = sv[2] and self.cx == self.cols - 1
            self._set_pen(sv[3] if sv[3] < len(self.styles) else 0)
            self._origin = self.modes.origin = sv[4]
            self._gset = [sv[5], sv[6]]
            self._gl = sv[7]
        self._upd()

    def _decaln(self):
        cols = self.cols
        g = self._g
        zero = self._zero
        self._rows[:] = [[["E"] * cols, zero[:], g] for _ in range(self.rows)]
        if self._wr:
            self._wdrop(0, self.rows)
        self._top = 0
        self._bot = self.rows - 1
        self.cx = 0
        self.cy = 0
        self._wrap = False
        self._upd()

    def _ris(self):
        """Full reset. The history stays."""
        if self._rows is self._alt:
            self._alt = None
            self._rows = self._main
            self._wa = None
            self._wr = self._wm
        self._reset_state()
        self._erase_rows(0, self.rows)
        self._title_reset()
        self.epoch += 1
        self._misc = True

    def _title_reset(self):
        self.title = ""

    def _decstr(self):
        """Soft reset: modes and pen, not the cells."""
        self._irm = self.modes.insert = False
        self._origin = self.modes.origin = False
        self._awm = self.modes.autowrap = True
        self.modes.decckm = False
        self.modes.keypad = False
        self.modes.cursor_visible = True
        self._top = 0
        self._bot = self.rows - 1
        self._gset = [None, None]
        self._gl = 0
        self._saved[1 if self._rows is self._alt else 0] = None
        self._set_pen(0)
        self._wrap = False
        self._upd()
        self._misc = True

    # ---- CSI ------------------------------------------------------------------
    def _csi(self, p, inter, final):
        if final == "m" and not inter:
            sid = self._sgrc.get((self._sid, p))
            if sid is None:
                sid = self._sgr(p)
            self._sid = sid
            self._fill = self._fills.get(sid)
            return
        if inter or (p and p[0] > ";"):
            self._csi_ext(p, inter, final)
            return
        h = _CSI.get(final)
        if h is None:
            self._unknown("CSI " + p + final)
        else:
            h(self, params(p))

    def _csi_ext(self, p, inter, final):
        mark = p[0] if p and p[0] > ";" else ""
        if len(inter) > MAX_INTER:
            self._unknown("CSI " + p + inter + final)
            return
        key = mark + inter + final
        if key == "?h" or key == "?l":
            on = final == "h"
            for n in params(p):
                self._dec_mode(n, on)
        elif key == "!p":
            self._decstr()
        elif key in ("?J", "?K"):       # selective erase: as the plain one
            _CSI[final](self, params(p))
        else:
            self._csi_more(key, p, inter, final)

    def _csi_more(self, key, p, inter, final):
        if key == " q":                 # DECSCUSR
            n = params(p)[0]
            self.modes.cursor_shape = n if n <= 6 else 0
            self._misc = True
        elif key == ">u":               # kitty keyboard: push
            k = self._kitty[1 if self._rows is self._alt else 0]
            k.append(params(p)[0] & 31)
            if len(k) > 16:
                del k[0]
            self.modes.kitty_flags = k[-1]
            self._misc = True
        elif key == "<u":               # pop
            k = self._kitty[1 if self._rows is self._alt else 0]
            del k[-(params(p)[0] or 1):]
            self.modes.kitty_flags = k[-1] if k else 0
            self._misc = True
        elif key == "=u":               # set
            a = params(p)
            how = a[1] if len(a) > 1 and a[1] else 1
            k = self._kitty[1 if self._rows is self._alt else 0]
            cur = k[-1] if k else 0
            new = a[0] & 31
            if how == 2:
                new |= cur
            elif how == 3:
                new = cur & ~new
            if k:
                k[-1] = new
            else:
                k.append(new)
            self.modes.kitty_flags = new
            self._misc = True
        elif key == ">c":               # DA2
            if params(p)[0] == 0:
                self._reply(DA2)
        elif key == ">q":               # XTVERSION
            if params(p)[0] == 0:
                self._reply(XTVERSION)
        elif key == "?u":               # kitty keyboard: query
            self._reply("\x1b[?%du" % self.modes.kitty_flags)
        elif key == "?n":
            self._dec_dsr(params(p))
        elif key == "?$p":
            self._decrqm(params(p)[0], True)
        elif key == "$p":
            self._decrqm(params(p)[0], False)
        elif key == "?s":               # XTSAVE
            for n in params(p):
                v = self._dec_mode_get(n)
                if v is not None:
                    self._xtsave[n] = v
        elif key == "?r":               # XTRESTORE
            for n in params(p):
                if n in self._xtsave:
                    self._dec_mode(n, self._xtsave[n])
        elif key in _CSI_IGNORED:
            pass
        else:
            self._unknown("CSI " + p + inter + final)

    def _dec_mode_get(self, n):
        """The state of DEC private mode ``n``: True, False, or None when
        the emulator does not keep it."""
        name = _DEC_MODE_ATTR.get(n)
        if name is not None:
            return getattr(self.modes, name)
        m = self.modes
        if n == 47 or n == 1047 or n == 1049:
            return m.alt_screen
        if n == 9 or n == 1000 or n == 1002 or n == 1003:
            return m.mouse_mode == n
        return None

    def _cuu(self, a):
        self._up(a[0] or 1)

    def _cud(self, a):
        self._down(a[0] or 1)

    def _cuf(self, a):
        self.cx = min(self.cols - 1, self.cx + (a[0] or 1))
        self._wrap = False

    def _cub(self, a):
        self.cx = max(0, self.cx - (a[0] or 1))
        self._wrap = False

    def _cnl(self, a):
        self._down(a[0] or 1)
        self.cx = 0

    def _cpl(self, a):
        self._up(a[0] or 1)
        self.cx = 0

    def _cha(self, a):
        self.cx = min(self.cols, a[0] or 1) - 1
        self._wrap = False

    def _vpa(self, a):
        self._goto(self.cx, (a[0] or 1) - 1)

    def _cup(self, a):
        self._goto((a[1] or 1) - 1 if len(a) > 1 else 0, (a[0] or 1) - 1)

    def _cht(self, a):
        self._tab(a[0] or 1)

    def _cbt(self, a):
        self._back_tab(a[0] or 1)

    def _csi_ed(self, a):
        self._ed(a[0])

    def _csi_el(self, a):
        self._el(a[0])

    def _ech(self, a):
        self._erase(self._rows[self.cy], self.cx,
                    min(self.cols, self.cx + (a[0] or 1)))

    def _ich(self, a):
        self._ins_cells(self._rows[self.cy], self.cx, a[0] or 1)

    def _dch(self, a):
        self._del_cells(self._rows[self.cy], self.cx, a[0] or 1)

    def _il(self, a):
        cy = self.cy
        if self._top <= cy <= self._bot:
            self._scroll_down(cy, self._bot, a[0] or 1)
            self.cx = 0
            self._wrap = False

    def _dl(self, a):
        cy = self.cy
        if self._top <= cy <= self._bot:
            self._scroll_up(cy, self._bot, a[0] or 1, False)
            self.cx = 0
            self._wrap = False

    def _su(self, a):
        self._scroll_up(self._top, self._bot, a[0] or 1, True)

    def _sd(self, a):
        if len(a) <= 1:                 # with more: mouse highlight tracking
            self._scroll_down(self._top, self._bot, a[0] or 1)

    def _csi_rep(self, a):
        self._rep(a[0] or 1)

    def _decstbm(self, a):
        top = (a[0] or 1) - 1
        bot = (a[1] if len(a) > 1 and a[1] else self.rows) - 1
        if bot >= self.rows:
            bot = self.rows - 1
        if top < bot:
            self._top = top
            self._bot = bot
            self._upd()
            self._goto(0, 0)

    def _tbc(self, a):
        if a[0] == 0:
            cx = self.cx
            if cx in self._tabs:
                self._tabs.remove(cx)
        elif a[0] == 3:
            self._tabs = []

    def _sm(self, a):
        for n in a:
            self._ansi_mode(n, True)

    def _rm(self, a):
        for n in a:
            self._ansi_mode(n, False)

    def _ansi_mode(self, n, on):
        if n == 4:
            self._irm = self.modes.insert = on
            self._upd()
        elif n == 20:
            self._lnm = self.modes.newline = on
        elif n in (2, 12):
            pass                        # keyboard lock, local echo
        else:
            self._unknown("CSI %d%s" % (n, "h" if on else "l"))
            return
        self._misc = True

    def _dec_mode(self, n, on):
        m = self.modes
        if n == 1:
            m.decckm = on
        elif n == 5:
            m.reverse_screen = on
        elif n == 6:
            self._origin = m.origin = on
            self._goto(0, 0)
        elif n == 7:
            self._awm = m.autowrap = on
            if not on:
                self._wrap = False
        elif n == 12:
            m.cursor_blink = on
        elif n == 25:
            m.cursor_visible = on
        elif n == 47 or n == 1047:
            self._alt_screen(on, False)
        elif n == 1048:
            if on:
                self._save_cursor()
            else:
                self._restore_cursor()
        elif n == 1049:
            self._alt_screen(on, True)
        elif n == 66:
            m.keypad = on
        elif n == 9 or n == 1000 or n == 1002 or n == 1003:
            if on:
                m.mouse_mode = n
            elif m.mouse_mode == n:
                m.mouse_mode = 0
        elif n == 1004:
            m.focus_events = on
        elif n == 1005:
            m.mouse_utf8 = on
        elif n == 1006:
            m.mouse_sgr = on
        elif n == 1007:
            m.alt_scroll = on
        elif n == 1015:
            m.mouse_urxvt = on
        elif n == 2004:
            m.bracketed_paste = on
        elif n == 2026:
            m.sync = on
        elif n in _DEC_IGNORED or (n == 69 and not on):
            return                      # 69: left and right margins stay off
        else:
            self._unknown("CSI ?%d%s" % (n, "h" if on else "l"))
            return
        self._misc = True

    def _alt_screen(self, on, save):
        """Modes 47, 1047 (``save`` False) and 1049 (``save`` True). The
        alternate grid exists only while it is shown."""
        active = self._rows is self._alt
        if on == active:
            return
        if on:
            if save:
                self._save_cursor()
            self._alt = self._new_rows(self.rows)
            self._rows = self._alt
            self._wa = self._wr = {}
        else:
            self._rows = self._main
            self._alt = None
            self._wa = None
            self._wr = self._wm
            self._saved[1] = None
            if save:
                self._restore_cursor()
        self._wrap = False
        self.modes.alt_screen = on
        k = self._kitty[1 if on else 0]
        self.modes.kitty_flags = k[-1] if k else 0
        self._upd()
        self.epoch += 1
        self._misc = True

    def _csi_s(self, a):
        if a == (0,):
            self._save_cursor()
        else:
            self._unknown("CSI s with parameters (left and right margins)")

    def _csi_u(self, a):
        self._restore_cursor()

    def _ignore(self, a):
        pass

    # ---- size -----------------------------------------------------------------
    def resize(self, cols, rows):
        """A new size, without reflow. A row keeps the cells beyond a
        smaller width; rows that do not fit above the cursor go to the
        history and come back when the pane grows again."""
        cols, rows = _size(cols, rows)
        if cols == self.cols and rows == self.rows:
            return
        old_rows = self.rows
        old_cols = self.cols
        self.gen += 1
        self._g = self.gen
        self.cols = cols
        self._setup_width()
        on_alt = self._rows is self._alt
        if rows != old_rows:
            if on_alt:
                sv = self._saved[0]
                mcy = sv[1] if sv is not None else self.cy
                mcy = self._resize_rows(self._main, min(mcy, old_rows - 1), rows, True)
                if sv is not None:
                    self._saved[0] = sv[:1] + (mcy,) + sv[2:]
                self.cy = self._resize_rows(self._alt, self.cy, rows, False)
            else:
                self.cy = self._resize_rows(self._main, self.cy, rows, True)
            self.rows = rows
        g = self._g
        for grid in (self._main, self._alt):
            if grid is None:
                continue
            for r in grid:
                d = cols - len(r[0])
                if d > 0:
                    r[0].extend([" "] * d)
                    r[1].extend(array(TC, bytes(4 * d)))
                r[2] = g
        self._top = 0
        self._bot = rows - 1
        if self.cx >= cols:
            self.cx = cols - 1
        self._wrap = False
        self._tabs = ([t for t in self._tabs if t < cols]
                      + list(range(max(8, old_cols + 7 - (old_cols + 7) % 8), cols, 8)))
        self._upd()
        self.epoch += 1

    def _resize_rows(self, grid, cy, rows, main):
        """Give ``grid`` the new height; returns the cursor row."""
        old = len(grid)
        wr = self._wm if main else self._wa
        if rows < old:
            d = old - rows
            below = min(d, old - 1 - cy)
            if below:
                del grid[old - below:]
                if wr:
                    lim = (self.top if main else 0) + old - below
                    for k in [k for k in wr if k >= lim]:
                        del wr[k]
            d -= below
            if d:
                if main:
                    for r in grid[:d]:
                        self._hpush(r)
                    self.top += d
                elif wr:
                    _wshift(wr, 0, old, -d)
                del grid[:d]
                cy -= d
        elif rows > old:
            d = rows - old
            k = min(d, len(self._ht), self.top - self.history_first) if main else 0
            if k:
                back = [expand_row(t, r, self.cols, self._g)
                        for t, r in zip(self._ht[-k:], self._hr[-k:])]
                del self._ht[-k:]
                del self._hr[-k:]
                grid[:0] = back
                self.top -= k
                cy += k
            grid.extend(self._plain_rows(d - k))
        return max(0, min(cy, rows - 1))

    def _plain_rows(self, n):
        blank = self._blank
        zero = self._zero
        g = self._g
        return [[blank[:], zero[:], g] for _ in range(n)]

    # ---- reading ---------------------------------------------------------------
    def text(self):
        """The visible rows as strings, cut at the pane width (a wide
        glyph is one character, so such a row is shorter)."""
        cols = self.cols
        return ["".join(r[0][:cols]) for r in self._rows]

    def cursor(self):
        """``(x, y, visible, shape)``; shape is the DECSCUSR number 0-6."""
        m = self.modes
        return (self.cx, self.cy, m.cursor_visible, m.cursor_shape)

    def links_since(self, n):
        """The link targets from id ``n`` up (entry 0 is ``""``)."""
        return self.links[n:]

    # ---- snapshot ---------------------------------------------------------------
    def snapshot(self):
        """The whole pane as ``bytes`` that need nothing else: size, both
        grids, cursor, modes, style and link tables, tabs, title, marks
        and the history in memory. ``restore`` (or ``Vt.from_snapshot``)
        gives a pane that continues where this one is, with the same
        ``gen``, ``top`` and ``epoch``. A sequence the parser is in the
        middle of is not part of it: take a snapshot between feeds of
        whole output, or accept that the rest of that sequence prints.

        Format: ``"CVS1"`` + zlib of: u32 length of the JSON header, the
        header (UTF-8), then the blobs whose lengths the header lists
        (style table, rows of the grids and of the warm tier as text and
        runs, the cold blocks as they are). The soft-wrap marks are the
        header's ``"wrap"`` (main screen and warm tier: pairs of absolute
        line and cells) and ``"awrap"`` (alternate screen: row and cells);
        a snapshot without them restores with no marks.

        A block that is out with ``on_compress`` is written compressed
        (compressed here, for the snapshot only: the pane does not change
        and still takes the answer), so a snapshot holds raw blocks only
        at the end of the cold tier, as it always did.

        What ``restore`` checks before it makes anything of a snapshot:
        every number of the header is a whole number in the range a pane
        can have (sizes, generations, line numbers, limits, the cursors,
        the modes that are numbers); a grid has exactly as many rows as
        the pane; a row has at most ``MAX_COLS`` cells, in its text and in
        the cell counts of its style runs, and no control character (a
        cell of more than ``MAX_CLUSTER`` code points is cut to that); the
        style table has at most ``MAX_STYLES`` entries and names only
        links there are; the link table has at most ``MAX_LINKS`` entries
        and ``MAX_LINK_BYTES`` of text; a mark is one of A, B, C, D. Anything else is
        ``ValueError`` and the pane stays as it was."""
        flat = array(TC)
        for st in self.styles:
            flat.extend(array(TC, st))
        blobs = [_hist._le(flat)]
        gens = []
        for grid in (self._main, self._alt):
            if grid is None:
                gens.append(None)
                continue
            text, runs = _rows_blob([compact_row(r) for r in grid])
            blobs += [text, runs]
            gens.append([r[2] for r in grid])
        text, runs = _rows_blob(list(zip(self._ht, self._hr)))
        blobs += [text, runs]
        if self._hpend:
            out = set(map(id, self._hpend.values()))
            blobs += [_hist.compress_block(b[2]) if id(b) in out else bytes(b[2])
                      for b in self._cold]
        else:
            blobs += [bytes(b[2]) for b in self._cold]
        last = self._last
        saved = []
        for sv in self._saved:
            saved.append(None if sv is None else
                         [sv[0], sv[1], bool(sv[2]), sv[3], bool(sv[4]),
                          sv[5] is not None, sv[6] is not None, sv[7]])
        meta = {
            "v": 1, "cols": self.cols, "rows": self.rows,
            "gen": self.gen, "top": self.top, "epoch": self.epoch,
            "cursor": [self.cx, self.cy, bool(self._wrap)],
            "region": [self._top, self._bot],
            "modes": self.modes.as_dict(),
            "lnm": self._lnm,
            "gset": [self._gset[0] is not None, self._gset[1] is not None, self._gl],
            "saved": saved, "tabs": self._tabs, "sid": self._sid,
            "kitty": self._kitty,
            "xtsave": sorted(self._xtsave.items()),
            "title": self.title, "cwd": self.cwd,
            "marks": [list(m) for m in self.marks],
            "bells": self.bells, "unknown": self.unknown,
            "colors": [self.default_fg, self.default_bg, self.cursor_color],
            "links": self.links,
            "limits": [self.history_limit, self.history_bytes, self.warm_rows],
            "hfirst": self._hfirst, "warm": len(self._ht),
            "cold": [[b[0], b[1]] for b in self._cold], "nraw": self._nraw,
            "gens": gens,
            "wrap": sorted(self._wm.items()),
            "awrap": None if self._wa is None else sorted(self._wa.items()),
            "last": last if last is None or type(last) is str else list(last),
            "blobs": [len(b) for b in blobs],
        }
        head = json.dumps(meta, separators=(",", ":")).encode("utf-8", "surrogatepass")
        return b"CVS1" + zlib.compress(
            b"".join([struct.pack("<I", len(head)), head] + blobs), 1)

    @classmethod
    def from_snapshot(cls, data, on_reply=None, on_clipboard=None, on_spill=None,
                      on_compress=None):
        """A new pane from ``snapshot()`` bytes."""
        v = cls(1, 1, on_reply=on_reply, on_clipboard=on_clipboard, on_spill=on_spill,
                on_compress=on_compress)
        v.restore(data)
        return v

    def restore(self, data):
        """Become the pane ``data`` (from ``snapshot``) describes. The
        callbacks stay. Raises ``ValueError`` on anything else and then
        changes nothing. Blocks handed to ``on_compress`` before are
        forgotten with the history they were part of: their answers are
        dropped (tokens are not used again). A snapshot taken while
        blocks were out holds them compressed; they count against
        ``history_bytes`` from here on, so the oldest blocks may leave."""
        try:
            new = self._restored(data)
        except (KeyError, IndexError, TypeError, AttributeError, struct.error,
                zlib.error, UnicodeError, OverflowError) as exc:
            raise ValueError("not a pane snapshot: %s" % (exc,))
        for name in ("on_reply", "on_clipboard", "on_spill", "on_compress", "_htok"):
            setattr(new, name, getattr(self, name))
        self.__dict__.clear()
        self.__dict__.update(new.__dict__)
        if self._cold_bytes > self.history_bytes and self._cold:
            self._hsqueeze()

    def _restored(self, data):
        if data[:4] != b"CVS1":
            raise ValueError("not a pane snapshot")
        d = zlib.decompressobj()
        body = d.decompress(data[4:], 256 << 20)
        if d.unconsumed_tail or not d.eof:
            raise ValueError("pane snapshot too large or cut")
        n = struct.unpack_from("<I", body)[0]
        meta = json.loads(body[4:4 + n].decode("utf-8", "surrogatepass"))
        if meta["v"] != 1:
            raise ValueError("pane snapshot of another version")
        pos = 4 + n
        blobs = []
        for size in meta["blobs"]:
            blobs.append(body[pos:pos + _whole(size)])
            pos += size
        if pos != len(body):
            raise ValueError("pane snapshot with wrong lengths")
        # Every number is checked before anything is made of it: it is a
        # whole number in the range a pane can have, or the snapshot is
        # refused. (The native class takes the pane this method makes.)
        cols, rows = _whole(meta["cols"]), _whole(meta["rows"])
        if (cols, rows) != _size(cols, rows):
            raise ValueError("pane snapshot with a wrong size")
        limits = [_whole(x) for x in meta["limits"]]
        v = PyVt(cols, rows, limits[0], limits[1], limits[2])
        if not 20 <= len(blobs[0]) <= 20 * MAX_STYLES or len(blobs[0]) % 20:
            raise ValueError("pane snapshot with a wrong style table")
        flat = _hist._from_le(blobs[0])
        v.styles = [tuple(flat[i:i + 5]) for i in range(0, len(flat), 5)]
        ns = len(v.styles)
        if ns < 1 or ns > MAX_STYLES or v.styles[0] != DEFAULT_STYLE or len(flat) % 5:
            raise ValueError("pane snapshot with a wrong style table")
        v._sids = dict(zip(v.styles, range(ns)))
        v.links = [str(u) for u in meta["links"]]
        if not v.links or v.links[0] != "" or len(v.links) > MAX_LINKS:
            raise ValueError("pane snapshot with a wrong link table")
        v._link_bytes = 4 * sum(map(len, v.links))
        if v._link_bytes > MAX_LINK_BYTES:
            raise ValueError("pane snapshot with a link table over the budget")
        if max(flat[4::5]) >= len(v.links):
            raise ValueError("pane snapshot with a link out of range")
        v._lids = dict(zip(v.links, range(len(v.links))))
        k = 1
        grids = []
        for gens in meta["gens"]:
            if gens is None:
                grids.append(None)
                continue
            if len(gens) != rows:
                raise ValueError("pane snapshot with a wrong grid")
            warm = _rows_unblob(blobs[k], blobs[k + 1], ns, rows)
            k += 2
            if len(warm) != rows:
                raise ValueError("pane snapshot with a wrong grid")
            grids.append([expand_row(t, r, cols, _whole(g)) for (t, r), g in zip(warm, gens)])
        if grids[0] is None:
            raise ValueError("pane snapshot without a screen")
        v._main = grids[0]
        v._alt = grids[1]
        v._rows = v._alt if v._alt is not None else v._main
        warm = _rows_unblob(blobs[k], blobs[k + 1], ns, _whole(meta["warm"]))
        k += 2
        if len(warm) != meta["warm"]:
            raise ValueError("pane snapshot with a wrong history")
        v._ht = [t for t, _r in warm]
        v._hr = [r for _t, r in warm]
        v._hfirst = _whole(meta["hfirst"])
        if v._hfirst + len(v._ht) != _whole(meta["top"]):
            raise ValueError("pane snapshot with a wrong history")
        v._cold = []
        for first, n in meta["cold"]:
            blk = blobs[k]
            k += 1
            if _hist.block_info(blk) != (_whole(first), _whole(n)):
                raise ValueError("pane snapshot with a wrong block")
            v._cold.append([first, n, blk])
        if k != len(blobs):
            raise ValueError("pane snapshot with extra data")
        v._cold_bytes = sum(len(b[2]) for b in v._cold)
        v._nraw = min(_whole(meta["nraw"]), len(v._cold))
        v.gen = _whole(meta["gen"])
        v._g = v.gen + 1
        v.top = meta["top"]
        v._wm = v._wr = _wmarks(meta.get("wrap"), v._hfirst, v.top + rows)
        if v._alt is not None:
            v._wa = v._wr = _wmarks(meta.get("awrap"), 0, rows)
        v.epoch = _whole(meta["epoch"])
        cx, cy, wrap = meta["cursor"]
        v.cx = min(_whole(cx), cols - 1)
        v.cy = min(_whole(cy), rows - 1)
        v._wrap = bool(wrap) and v.cx == cols - 1
        top, bot = meta["region"]
        if 0 <= _whole(top) < _whole(bot) < rows:
            v._top, v._bot = top, bot
        m = v.modes
        for name, value in meta["modes"].items():
            if name in ("mouse_mode", "cursor_shape", "kitty_flags"):
                # a number of the few a pane can have, else the default
                if type(value) is int and (value in (9, 1000, 1002, 1003)
                                           if name == "mouse_mode" else 0 <= value <= 6):
                    setattr(m, name, value)
            elif name in Modes.__slots__:
                setattr(m, name, bool(value))
        m.alt_screen = v._alt is not None
        v._awm = bool(m.autowrap)
        v._irm = bool(m.insert)
        v._origin = bool(m.origin)
        v._lnm = bool(meta["lnm"])
        g0, g1, gl = meta["gset"]
        v._gset = [_DEC_GRAPHICS if g0 else None, _DEC_GRAPHICS if g1 else None]
        v._gl = 1 if gl else 0
        saved = []
        for sv in meta["saved"]:
            if sv is None:
                saved.append(None)
            else:
                saved.append((min(_whole(sv[0]), MAX_COLS - 1), min(_whole(sv[1]), MAX_ROWS - 1),
                              bool(sv[2]), sv[3] if 0 <= _whole(sv[3]) < ns else 0, bool(sv[4]),
                              _DEC_GRAPHICS if sv[5] else None,
                              _DEC_GRAPHICS if sv[6] else None, 1 if sv[7] else 0))
        v._saved = saved[:2] + [None] * (2 - len(saved))
        v._tabs = sorted(set(t for t in meta["tabs"] if 0 <= _whole(t) < cols))
        sid = meta["sid"]
        v._set_pen(sid if 0 <= _whole(sid) < ns else 0)
        v._kitty = [[_whole(f) & 31 for f in st][-16:] for st in meta["kitty"]][:2]
        v._kitty += [[] for _ in range(2 - len(v._kitty))]
        k = v._kitty[1 if v._alt is not None else 0]
        m.kitty_flags = k[-1] if k else 0
        v._xtsave = dict((_whole(a, 0, 65535), bool(b)) for a, b in meta["xtsave"])
        v.title = str(meta["title"])
        v.cwd = str(meta["cwd"])
        v.marks = [(_whole(a), b, c[:64]) for a, b, c in meta["marks"][-4096:]]
        for _line, kind, arg in v.marks:
            if kind not in ("A", "B", "C", "D") or type(arg) is not str:
                raise ValueError("pane snapshot with a wrong mark")
        v.bells = _whole(meta["bells"])
        v.unknown = _whole(meta["unknown"])
        colors = [tuple(_whole(x) & 255 for x in c) for c in meta["colors"]]
        if len(colors) != 3 or set(map(len, colors)) != set([3]):
            raise ValueError("pane snapshot with wrong colours")
        v.default_fg, v.default_bg, v.cursor_color = colors
        last = meta["last"]
        v._last = (last if last is None or type(last) is str
                   else [str(c)[:MAX_CLUSTER] for c in last])
        v._upd()
        return v

    def styles_since(self, n):
        """The style definitions from id ``n`` up: what a client that
        holds ``n`` of them lacks. Ids are stable within an epoch."""
        return self.styles[n:]

    def row(self, y, palette=None, default_bg=None):
        """Visible row ``y`` in ``Screen`` vocabulary: ``(ch, fg, bg, at)``,
        four lists of ``cols`` entries (glyphs, ``"#rrggbb"`` or None for
        the default colour, console_ui attribute bits). ``palette`` is a
        sequence of 256 ``"#rrggbb"`` strings for the indexed colours
        (xterm's when None). A hidden cell has fg = bg; with a default
        background that is ``default_bg``, or a blank glyph when that is
        None. Double and curly underline are UNDERLINE; the underline
        colour, overline and links are not part of this view. The result
        is cached per row generation: read, do not change."""
        r = self._rows[y]
        key = (self.epoch, id(palette), default_bg)
        if key != self._rc_key:
            self._rc_key = key
            self._rc = {}
            self._sx = ({}, {}, {}, set())
            self._rc_pal = palette          # keeps id(palette) alive
        line = self.top + y if self._rows is self._main else -1 - y
        got = self._rc.get(line)
        if got is not None and got[0] == r[2]:
            return got[1]
        cols = self.cols
        g = r[0]
        st = r[1]
        ch = g[:cols]
        if len(g) > cols:
            if not g[cols]:
                ch[cols - 1] = " "
            st = st[:cols]
        fgm, bgm, atm, hid = self._sx
        ids = set(st)
        for sid in ids:
            if sid not in fgm:
                self._expand_style(sid, palette, default_bg)
        if len(ids) == 1:
            sid = st[0]
            out = (ch, [fgm[sid]] * cols, [bgm[sid]] * cols, [atm[sid]] * cols)
        else:
            out = (ch, list(map(fgm.__getitem__, st)),
                   list(map(bgm.__getitem__, st)),
                   list(map(atm.__getitem__, st)))
        if hid and not hid.isdisjoint(ids):
            for x in range(cols):
                if st[x] in hid:
                    ch[x] = " "
        rc = self._rc
        if len(rc) > 4 * self.rows + 64:
            rc.clear()
        rc[line] = (r[2], out)
        return out

    def _expand_style(self, sid, palette, default_bg):
        fgm, bgm, atm, hid = self._sx
        fg, bg, at, _ul, _link = self.styles[sid]
        f = _hex(fg, palette)
        b = _hex(bg, palette)
        if at & HIDDEN:
            if b is not None:
                f = b
            elif default_bg is not None:
                f = default_bg
            else:
                hid.add(sid)
        fgm[sid] = f
        bgm[sid] = b
        atm[sid] = at & SCREEN_ATTRS

    def rows_since(self, gen):
        """``[(y, row)]`` for the visible rows written after generation
        ``gen``. The rows are the emulator's own: read, do not change."""
        return [(y, r) for y, r in enumerate(self._rows) if r[2] > gen]

    def blit_into(self, screen, x, y, top=None, palette=None, default_fg=None,
                  default_bg=None):
        """Draw the pane into a ``Screen`` at ``(x, y)`` in one call: every
        row through ``screen.cells``, colours and attributes as ``row``
        gives them. ``top`` None: the screen shown. A number: the rows from
        that absolute line on, history and main screen alike (a line that
        is not in memory is drawn blank). ``default_fg`` and ``default_bg``
        stand for the default colours: a ``Screen`` wants a colour in
        every cell."""
        n = self.rows
        if top is None:
            first, rows = 0, self._rows
        else:
            a, rows = self.lines(top, n)
            first = a - top
        blank = (self._blank, self._zero, 0)
        cache = {}
        cells = screen.cells
        for k in range(n):
            r = rows[k - first] if 0 <= k - first < len(rows) else blank
            ch, fg, bg, at = self._view(r, palette, default_fg, default_bg, cache)
            cells(x, y + k, ch, fg, bg, at)

    def _view(self, r, palette, default_fg, default_bg, cache):
        """``(ch, fg, bg, at)`` of any row of this pane, as ``row`` makes
        them, the default colours filled in."""
        cols = self.cols
        g = r[0]
        st = r[1]
        ch = g[:cols]
        if len(g) > cols and not g[cols]:
            ch[cols - 1] = " "
        fg = []
        bg = []
        at = []
        for k in range(cols):
            sid = st[k]
            e = cache.get(sid)
            if e is None:
                f0, b0, a0, _ul, _link = self.styles[sid]
                f = _hex(f0, palette)
                b = _hex(b0, palette)
                hid = False
                if a0 & HIDDEN:
                    if b is not None:
                        f = b
                    elif default_bg is not None:
                        f = default_bg
                    else:
                        hid = True
                if f is None:
                    f = default_fg
                if b is None:
                    b = default_bg
                e = cache[sid] = (f, b, a0 & SCREEN_ATTRS, hid)
            fg.append(e[0])
            bg.append(e[1])
            at.append(e[2])
            if e[3]:
                ch[k] = " "
        return ch, fg, bg, at


#: DEC private modes that are accepted and change nothing here
_DEC_IGNORED = frozenset((
    2,      # DECANM
    3,      # DECCOLM: 80 / 132 columns
    4,      # DECSCLM: smooth scroll
    8,      # DECARM: auto repeat
    18, 19,  # print form feed, print extent
    30,     # scroll bar
    35,     # rxvt shift keys
    38,     # Tektronix
    40,     # allow 80 / 132
    41,     # more(1) fix
    42,     # national replacement character sets
    44, 45,  # margin bell, reverse wraparound
    67,     # DECBKM: backarrow key
    1001,   # mouse highlight tracking
    1010, 1011,  # rxvt scroll to bottom
    1016,   # SGR pixel mouse
    1034, 1035, 1036, 1037, 1039, 1040, 1041, 1042, 1043, 1044, 1045, 1046,
    1050, 1051, 1052, 1053, 1060, 1061,
    2027,   # grapheme clusters
    2031, 2048,
))

_XTERM_HEX = tuple("#%02x%02x%02x" % rgb for rgb in _screen.XTERM_256)


def _hex(colour, palette):
    """A contract colour as ``Screen`` takes it: None, or ``"#rrggbb"``."""
    if not colour:
        return None
    if colour & COLOR_RGB:
        return "#%06x" % (colour & 0xffffff)
    return (palette or _XTERM_HEX)[colour & 0xff]


#: DEC private modes kept as one attribute of ``Modes``
_DEC_MODE_ATTR = {
    1: "decckm", 5: "reverse_screen", 6: "origin", 7: "autowrap",
    12: "cursor_blink", 25: "cursor_visible", 66: "keypad",
    1004: "focus_events", 1005: "mouse_utf8", 1006: "mouse_sgr",
    1007: "alt_scroll", 1015: "mouse_urxvt", 2004: "bracketed_paste",
    2026: "sync",
}

#: CSI sequences with a marker or an intermediate that are accepted and
#: change nothing: key = marker + intermediates + final
_CSI_IGNORED = frozenset((
    ">m", ">n", "?m",       # XTMODKEYS, its reset and its query
    ">t", ">T",             # title modes
    "\"q",                  # DECSCA: character protection
    "\"p",                  # DECSCL: conformance level
    ">s", ">p",             # shift-escape, pointer mode
    " t", " u",             # DECSWBV, DECSMBV: bell volume
    "$}", "$~",             # DECSASD, DECSSDT: status line
    ">f", "?g",             # XTFMTKEYS
    "=c",                   # DA3: the unit id is not given out
    "%m",                   # vim's probe "CSI 0 % m": xterm ignores it
))

#: replies: fixed text, see Vt._reply
DA1 = "\x1b[?62;22c"            # VT220 with ANSI colour
DA2 = "\x1b[>1;10;0c"           # VT220, version 10
XTVERSION = "\x1bP>|console_ui vt 1\x1b\\"

#: OSC numbers that are accepted and change nothing here
_OSC_IGNORED = frozenset((
    1,                      # icon name
    4, 5, 104, 105,         # palette entries and special colours
    13, 14, 15, 16, 17, 18, 19,     # pointer, Tektronix and highlight colours
    110, 111, 112, 113, 114, 115, 116, 117, 118, 119,       # their resets
    9, 99, 777,             # notifications
    22, 46, 50, 51,         # pointer shape, log file, font, Emacs shell
    176, 1337,              # application ids, iTerm2 extensions
))

_CSI = {
    "A": Vt._cuu, "B": Vt._cud, "C": Vt._cuf, "D": Vt._cub,
    "E": Vt._cnl, "F": Vt._cpl, "G": Vt._cha, "`": Vt._cha,
    "H": Vt._cup, "f": Vt._cup, "d": Vt._vpa, "a": Vt._cuf, "e": Vt._cud,
    "I": Vt._cht, "Z": Vt._cbt,
    "J": Vt._csi_ed, "K": Vt._csi_el, "X": Vt._ech,
    "@": Vt._ich, "P": Vt._dch, "L": Vt._il, "M": Vt._dl,
    "S": Vt._su, "T": Vt._sd, "b": Vt._csi_rep,
    "r": Vt._decstbm, "g": Vt._tbc, "h": Vt._sm, "l": Vt._rm,
    "s": Vt._csi_s, "u": Vt._csi_u,
    "t": Vt._ignore,        # window operations; the title is never reported
    "c": Vt._da, "n": Vt._dsr,
    "i": Vt._ignore,        # media copy
}


#: the pure-Python emulator: the reference, whatever backend is active
PyVt = Vt

if getattr(_screen._core, "VtCore", None) is not None:
    # the accelerator has the emulator (CORE_ABI 4 and later): Vt is the native one
    from . import vt_core as _vt_core
    Vt = _vt_core.build(sys.modules[__name__], _screen._core)
