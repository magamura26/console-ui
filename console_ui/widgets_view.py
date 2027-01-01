"""
widgets_view.py -- a file viewer that never reads a whole file (conmux plan,
U9.1 and U9.2).

``FileViewer`` shows a ``ByteSource`` (``console_ui.bytesource``, re-exported
here): a local file over ``mmap`` (``LocalSource``), bytes in memory
(``BytesSource``) or a remote file behind a block cache (``BlockSource``,
the shape conmux implements over its socket). The source contract, the
pending-read path and the line-break rule are described in
``console_ui.bytesource``; in short, ``read(off, n)`` returns bytes or
``PENDING`` (None), a pending read has already asked for the bytes, and the
source notifies "data" when they arrive. The viewer subscribes, hands each
notice to ``App.post`` (it may come from any thread) and draws again, so a
remote block shows up in the frame after it arrived; rows whose bytes are
not at hand yet are blank and the status line says so.

What is read. The position is a byte offset (``top``, the start of the first
line shown) plus, when wrapping, the row of that line (``top_row``). A frame
reads the lines it shows through a 4 KiB page cache, nothing else: opening a
10 GB file, jumping to its end (``end()``) or to a percentage
(``goto_percent``) reads a few pages around the new position. Line numbers
come from a sparse index learnt on the way (from the top, or by
``goto_line``, which counts newlines in chunks); after a jump the line
number is shown only when it is known. No cache is keyed by content: the
page cache and the laid-out lines are keyed by offsets.

Text. ``encoding`` is one of ``ENCODINGS``: "utf-8" (bytes that are not
UTF-8 show as U+FFFD, one per byte, in the "warning" role, so every byte
keeps its column), "latin-1", "cp1250" (its five unassigned bytes show as
U+FFFD), "cp437" (control bytes as the IBM PC glyphs). Other control
characters show as the Unicode control pictures (U+2400 + n, dimmed); tabs
expand to ``tab_size`` columns; wide glyphs take two columns, measured with
``console_ui.screen.segments`` like everything ``Screen`` draws. ``wrap``
wraps at the text width (a wide glyph that does not fit moves to the next
row); without it LEFT / RIGHT scroll sideways and a line is decoded only as
far as the columns shown.

Hex. ``hex`` shows ``offset  hex bytes  text`` rows of up to 16 bytes; the
text column shows one cell per byte in the current encoding ("." for what
cannot be shown in one cell).

Search and go to. ``search(query, mode, backwards, ignore_case)`` looks for
text (encoded in the file's encoding), hex bytes (``"de ad be ef"``) or a
regex (a bytes pattern, MULTILINE), forwards from the first byte shown or
after the last match, backwards before it. It runs as a ``Searcher`` sliced
on the loop thread: each slice is a ``call_later(0)`` timer that searches
for at most ``slice_budget`` seconds (8 ms) plus one chunk (sized to take
about a quarter of that), then lets the loop run. Not a worker thread,
because ``re`` and ``bytes.find`` hold the GIL for a whole chunk anyway (a
thread would stall the loop just as long, at unpredictable times), because a
remote source would have to be thread safe to be read from a worker, and
because a slice that meets a pending block simply stops and the next one
starts from the source's notice. A regex that takes too long for a chunk (a
repeat in a repeat) ends the search with a message (``REGEX_SECONDS`` of
``console_ui.bytesource``). The status line shows the progress; Escape
or ``cancel()`` stops it. A match is selected and scrolled into view; ``n``
/ ``N`` repeat the search forwards / backwards. ``goto_line``,
``goto_offset`` and ``goto_percent`` move the view; ``goto(text)`` reads
``"120"`` (line), ``"50%"``, ``"0x1F00"`` or ``"@8000"`` (offset).

Follow. With ``follow`` on, the view stays on the end of a growing file: a
source that pushes its size (remote, ``BytesSource``) is followed from its
notice, in the frame after it; a local file is looked at every
``follow_interval`` seconds (``LocalSource.refresh``: there is no portable
change notice in the standard library). A shrinking file is clamped and the
status line says so; a file removed or replaced while shown keeps showing
what can still be read, with a message. Nothing raises.

Colouring. ``syntax`` (default None: no colours) is "auto" (the language
from the file name and the first line, ``console_ui.syntax.get_language``)
or a language name, alias or extension of ``console_ui.syntax``; the lines
shown are coloured by the syntax engine in the theme's colours, read-only
(see ``_SyntaxLines``: the states of the lines above come from walking them
once, a far jump is coloured from a guess until the exact walk catches up in
idle slices, a growing file in follow mode re-colours only its last line).
The hex mode is never coloured.

Keys: UP / DOWN a row, PGUP / PGDN a screen, HOME / END (or CTRL_HOME /
CTRL_END) the top / the end, LEFT / RIGHT sideways (hex: one byte), ``w`` or
F2 wrap, ``h`` or F4 hex, ``e`` or F8 the next encoding, ``f`` follow, ``/``
or F7 search, ``?`` search backwards, ``n`` / SHIFT_F7 and ``N`` the next and
previous match, ``g`` or ALT_F8 go to, Escape cancels a search or go-to.
The wheel scrolls three rows; a click on the scrollbar goes to that place.
"""
import os
import re
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict

from . import i18n
from . import screen as _screen
from .bytesource import (PENDING, LINE_MAX, ByteSource, LocalSource,
                         BytesSource, BlockSource, PageCache, LineIndex, Searcher,
                         LineSeek)
from .screen import display_width
from .themes import part as _theme_part
from .widgets import Widget, draw_scrollbar

__all__ = ["FileViewer", "ENCODINGS", "PENDING", "LINE_MAX", "ByteSource",
           "LocalSource", "BytesSource", "BlockSource", "PageCache", "LineIndex",
           "Searcher", "LineSeek", "layout_line", "wrap_bounds", "parse_hex"]

#: The encodings ``FileViewer`` decodes, in the order ``e`` cycles them.
ENCODINGS = ("utf-8", "latin-1", "cp1250", "cp437")
_ENC_NAMES = {"utf-8": "UTF-8", "latin-1": "Latin-1", "cp1250": "CP1250",
              "cp437": "CP437"}

_CP437_LOW = (" \u263a\u263b\u2665\u2666\u2663\u2660\u2022\u25d8\u25cb\u25d9"
              "\u2642\u2640\u266a\u266b\u263c\u25ba\u25c4\u2195\u203c\u00b6\u00a7"
              "\u25ac\u21a8\u2191\u2193\u2192\u2190\u221f\u2194\u25b2\u25bc")


def _table(enc):
    """str.translate table: what each control character and escaped byte is
    drawn as. Tabs stay (they are expanded later)."""
    t = {}
    for c in range(32):
        if c != 9:
            t[c] = _CP437_LOW[c] if enc == "cp437" else chr(0x2400 + c)
    t[0x7F] = "\u2302" if enc == "cp437" else "\u2421"
    for c in range(0x80, 0xA0):
        t[c] = "\ufffd"
    for c in range(0xDC80, 0xDD00):         # surrogateescape: one per byte
        t[c] = "\ufffd"
    return t


_TABLES = {enc: _table(enc) for enc in ENCODINGS}
_KEEP = ("\t", "\u200c", "\u200d")          # not printable, but drawn
_NARROW = {}                                # char -> one cell on its own


def _all_narrow(s):
    ok = _NARROW.get
    for c in set(s):
        v = ok(c)
        if v is None:
            seg = _screen.segments(c)
            v = len(seg) == 1 and seg[0][1] == 1
            if len(_NARROW) > 8192:
                _NARROW.clear()
            _NARROW[c] = v
        if not v:
            return False
    return True


def _char_offsets(text):
    """Byte offset of each character of ``text`` decoded from UTF-8 with
    ``surrogateescape``, relative to the start, plus the total."""
    out = []
    o = 0
    for c in text:
        out.append(o)
        k = ord(c)
        if k < 0x80 or 0xDC80 <= k <= 0xDCFF:
            o += 1
        elif k < 0x800:
            o += 2
        elif k < 0x10000:
            o += 3
        else:
            o += 4
    return out


class _Lay(object):
    """A line laid out in columns. ``cells`` has one entry per column (a
    wide glyph then ""), ``cidx`` the character index of each column (None:
    the column number is the index), ``text`` the decoded characters,
    ``coff`` the byte offset of each character from ``base`` (None: the
    index is the offset), ``complete`` whether the whole line is in it."""

    __slots__ = ("base", "cells", "cidx", "text", "coff", "complete", "plain", "_rows")

    def __init__(self, base, cells, cidx, text, coff, complete):
        self.base, self.cells, self.cidx = base, cells, cidx
        self.text, self.coff, self.complete = text, coff, complete
        self.plain = text.isprintable()
        self._rows = None

    def off(self, col):
        """Byte offset of column ``col``."""
        ci = col if self.cidx is None else self.cidx[col]
        return self.base + (ci if self.coff is None else self.coff[ci])

    def col_of(self, off):
        """First column whose byte offset is at least ``off`` (len(cells)
        when none is)."""
        lo, hi = 0, len(self.cells)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.off(mid) < off:
                lo = mid + 1
            else:
                hi = mid
        return lo

    def role(self, col):
        c = self.text[col if self.cidx is None else self.cidx[col]]
        k = ord(c)
        if 0xDC80 <= k <= 0xDCFF:
            return "warning"
        if k < 32 or 0x7F <= k < 0xA0:
            return "textDim"
        return "text"


def layout_line(data, base, encoding="utf-8", tab_size=8, max_cols=None):
    """Lay out the bytes ``data`` of one line (starting at file offset
    ``base``) in columns: a ``_Lay``. ``max_cols`` stops after that many
    columns (``complete`` is then False when something was left)."""
    if encoding == "utf-8":
        text = data.decode("utf-8", "surrogateescape")
    else:
        text = data.decode(encoding, "surrogateescape")
    coff = None if len(text) == len(data) else _char_offsets(text)
    if text.isascii() and text.isprintable():
        cells = list(text if max_cols is None else text[:max_cols])
        return _Lay(base, cells, None, text, coff, len(cells) == len(text))
    mapped = text.translate(_TABLES.get(encoding, _TABLES["utf-8"]))
    if not mapped.isprintable():
        mapped = "".join(c if c.isprintable() or c in _KEEP else "\ufffd" for c in mapped)
    cells, cidx = [], []
    col = 0
    ci = 0
    complete = True
    parts = mapped.split("\t")
    simple = len(parts) == 1
    segments = _screen.segments
    for pi, part in enumerate(parts):
        if max_cols is not None and col >= max_cols:
            complete = False
            break
        if pi:
            k = tab_size - col % tab_size
            cells.extend(" " * k)
            cidx.extend([ci] * k)
            col += k
            ci += 1
        if not part:
            continue
        if _all_narrow(part):
            take = part if max_cols is None else part[:max(0, max_cols - col)]
            cells.extend(take)
            if not simple or len(take) < len(part):
                cidx.extend(range(ci, ci + len(take)))
            col += len(take)
            if len(take) < len(part):
                complete = False
                break
            ci += len(part)
            continue
        simple = False
        if len(cidx) < len(cells):
            cidx = list(range(len(cells)))
        for t, w in segments(part):
            if max_cols is not None and col >= max_cols:
                complete = False
                break
            if w == 2:
                cells.append(t)
                cells.append("")
                cidx.append(ci)
                cidx.append(ci)
                col += 2
            elif w == 1:
                cells.append(t)
                cidx.append(ci)
                col += 1
            else:                       # a mark with no base: on a dotted circle
                cells.append("\u25cc" + t)
                cidx.append(ci)
                col += 1
            ci += len(t)
        if not complete:
            break
    if simple and len(parts) == 1:
        cidx = None
    return _Lay(base, cells, cidx, text, coff, complete)


def wrap_bounds(cells, width):
    """``(start, end)`` column ranges of the rows ``cells`` wraps into at
    ``width``; a wide glyph is never split. An empty line is one row."""
    n = len(cells)
    if n == 0:
        return [(0, 0)]
    width = max(2, width)
    out = []
    a = 0
    while a < n:
        e = min(n, a + width)
        if e < n and cells[e] == "":
            e -= 1
        out.append((a, e))
        a = e
    return out


def parse_hex(text):
    """Bytes from ``"de ad BE EF"`` / ``"deadbeef"`` / ``"0xde 0xad"``;
    ValueError when it is not whole bytes of hex."""
    s = re.sub(r"0[xX]", "", text)
    s = re.sub(r"[\s,:]", "", s)
    if not s or len(s) % 2 or re.search(r"[^0-9a-fA-F]", s):
        raise ValueError(text)
    return bytes.fromhex(s)


def _hex_glyphs(enc):
    """One printable single-cell str per byte value for the hex text column."""
    out = []
    for b in range(256):
        c = "."
        if enc == "utf-8":
            if 0x20 <= b < 0x7F:
                c = chr(b)
        elif enc == "cp437" and (0 < b < 32 or b == 0x7F):
            c = _TABLES["cp437"][b]
        else:
            try:
                d = bytes([b]).decode(enc)
            except UnicodeDecodeError:
                d = ""
            if len(d) == 1 and d.isprintable() and display_width(d) == 1:
                c = d
        out.append(c)
    return tuple(out)


_HEX_GLYPHS = {}


# ---------------------------------------------------------------------------
# syntax colouring over lines addressed by offsets
# ---------------------------------------------------------------------------
_NL = b"\n"


class _Wait(Exception):
    """A read the colouring needs is pending (internal: never escapes)."""


class _Starts(object):
    """Line starts 0 .. n-1 (ascending offsets) in a gap buffer, so an edit
    near the previous one costs little however many lines are known:
    ``h`` holds lines [0, len(h)) as they are; ``t[t0:]`` the lines after
    them, each stored minus ``d`` (an edit shifts every later line by
    changing ``d`` alone)."""

    __slots__ = ("h", "t", "t0", "d")

    def __init__(self, first):
        self.h = array("q", [first])
        self.t = array("q")
        self.t0 = 0
        self.d = 0

    def __len__(self):
        return len(self.h) + len(self.t) - self.t0

    def get(self, i):
        h = self.h
        if i < len(h):
            return h[i]
        return self.t[self.t0 + i - len(h)] + self.d

    def last(self):
        t = self.t
        return t[-1] + self.d if len(t) > self.t0 else self.h[-1]

    def append(self, s):
        if len(self.t) > self.t0:
            self.t.append(s - self.d)
        else:
            self.h.append(s)

    def find(self, s):
        """Index of the last start at or before ``s`` (-1: none)."""
        t, t0 = self.t, self.t0
        if len(t) > t0 and s >= t[t0] + self.d:
            return len(self.h) + bisect_right(t, s - self.d, t0) - 1 - t0
        return bisect_right(self.h, s) - 1

    def _gap(self, k):
        """Move the gap so that ``h`` holds lines [0, k)."""
        h, t, d = self.h, self.t, self.d
        n = len(h)
        if k > n:
            a = self.t0
            b = a + k - n
            seg = t[a:b]
            h.extend(array("q", [x + d for x in seg]) if d else seg)
            if b >= len(t):
                self.t, self.t0, self.d = array("q"), 0, 0
            else:
                self.t0 = b
        elif k < n:
            moved = h[k:]
            del h[k:]
            if d:
                moved = array("q", [x - d for x in moved])
            m = len(moved)
            if self.t0 >= m:
                t[self.t0 - m:self.t0] = moved
                self.t0 -= m
            else:
                rest = t[self.t0:]
                slack = (len(rest) >> 3) + 64       # room for the next moves
                self.t = array("q", [0]) * slack + moved + rest
                self.t0 = slack

    def replace(self, k, j, new, d):
        """Lines ``k + 1 .. j - 1`` become the starts ``new``; lines from
        ``j`` on move by ``d`` bytes."""
        self._gap(j)
        del self.h[k + 1:]
        self.h.extend(new)
        if len(self.t) > self.t0:
            self.d += d

    def shift_all(self, d):
        """Every line moves by ``d`` bytes."""
        self._gap(0)
        self.d += d

    def truncate(self, k):
        """Keep lines [0, k)."""
        h = self.h
        if k <= len(h) and h:
            del h[max(1, k):]
            self.t, self.t0, self.d = array("q"), 0, 0
        else:
            del self.t[self.t0 + k - len(h):]


class _SyntaxLines(object):
    """Syntax colouring (``console_ui.syntax``) of a text whose
    lines are addressed by byte offsets, as ``FileViewer`` and
    ``EditorView`` address them: lines are found through a ``LineIndex``
    (``next_start``, ``start_of``) over a ``PageCache``, and no read may
    block (a pending one stops the colouring where it is; ``spans`` then
    returns ``PENDING``).

    A syntax ``Highlighter`` is attached to the lines counted from the top
    (``first``, after a BOM): line ``i`` is the ``i``-th start learnt by
    scanning forward (``starts``, 8 bytes a line, a gap buffer). The scan
    copies ``LineIndex.next_start``: every newline inside the 8 KiB window
    of a line is found with ``bytes.find``, anything else (a line longer
    than the window, forced breaks) goes through ``next_start`` itself, so
    the lines are exactly the widget's.

    ``spans(s, text)`` for a line start ``s`` shown on screen: when ``s`` is
    a known start, or the scan reaches it within ``SCAN_BYTES`` and
    ``SCAN_MS``, the Highlighter colours line ``i`` (walking earlier lines
    for their states as it does, approximate past its own budget). A line
    further away is a far jump: its line number is not known, so a second,
    nested ``_SyntaxLines`` (``far``) colours the lines from up to
    ``FAR_LINES`` above it (or from the nearest earlier line matching the
    language's ``resync`` pattern) as if the text began there, in the root
    state (``approximate`` is True); edits update it like the main one.
    ``refine(ms)`` then scans on to the far part and walks the exact
    states through it; ``app.call_later`` runs it in idle slices when an
    app is known, else one slice runs at each ``tick()`` (once per frame).
    When the exact states arrive, ``on_refined()`` is called. A far part
    more than ``REFINE_BYTES`` past the known lines stays approximate.

    ``edited(pos, removed, inserted)`` after every change of the text (as
    ``EditBuffer.listen`` reports it): the first touched line is the one
    holding ``pos``; the new lines are scanned until one starts where an
    old line now starts, the starts in between are replaced, later ones
    shift, and the Highlighter is told with ``invalidate`` (first touched
    line, line count changed by the lines added or removed, then the last
    touched line), so re-colouring stops where the states agree again. A
    change that cannot be followed cheaply (pending reads, a re-join more
    than ``EDIT_MS`` away) forgets the lines after the first touched one.
    ``grown(old_size)`` is a growing file (follow mode)."""

    #: A line this many bytes past the known starts is a far jump at once.
    SCAN_BYTES = 128 << 10
    #: Milliseconds a screen may scan for line starts before a far jump.
    SCAN_MS = 2.0
    #: Lines above a far line coloured from the root state.
    FAR_LINES = 200
    #: A far line further than this past the known starts is not refined.
    REFINE_BYTES = 64 << 20
    #: Milliseconds an edit may scan for the place its new lines re-join.
    EDIT_MS = 4.0

    def __init__(self, lang, index, reader, first=0, encoding="utf-8", app=None,
                 on_refined=None, nested=False):
        from .syntax import Highlighter
        self.index = index
        self.reader = reader
        self.first = first
        self.encoding = encoding
        self.app = app
        self.on_refined = on_refined
        #: a far part (see the class text): exact from ``first`` on, no
        #: budget, no far part of its own
        self.nested = nested
        kw = {"budget_lines": 1 << 30, "budget_ms": 1e6} if nested else {}
        self.hl = Highlighter(lang, on_refined=self._refined, **kw)
        self.language = self.hl.language
        self.resync = None
        if self.language.resync_pattern:
            self.resync = re.compile(self.language.resync_pattern)
        self.palette = None
        self.styles = {}
        self.far = None
        self.far_tokenized = 0
        self.timer = None
        self.waiting = False
        self.final = False          # a far part that is never refined
        self.version = 0            # exact states arrived this many times
        self.vn = 0
        self.starts = _Starts(first)
        self.hl.attach(self._get_line, self._count)

    # ---- state --------------------------------------------------------------
    @property
    def tokenized(self):
        """Lines tokenized so far (both Highlighters; tests, benchmarks)."""
        far = self.far
        return self.hl.tokenized + self.far_tokenized + (far.hl.tokenized if far else 0)

    @property
    def approximate(self):
        """True while some lines are coloured from a guessed state."""
        return self.far is not None or self.hl.approximate

    def reset(self):
        """Forget every line (the text was replaced or read differently)."""
        self._drop_far()
        self._cancel()
        self.starts = _Starts(self.first)
        self.vn = 0
        self.hl.reset()

    def set_app(self, app):
        if app is not None and app is not self.app:
            self.app = app
            if self.approximate:
                self._schedule()

    def set_palette(self, palette):
        """Colours from now on under ``palette``; True when it changed."""
        if palette is self.palette:
            return False
        self.palette = self.hl.palette = palette
        self.styles = {}
        return True

    def style(self, role):
        """``(fg, attrs)`` of a ``syn.*`` role; fg "text" when the token
        has no colour of its own."""
        s = self.styles.get(role)
        if s is None:
            fg, at = self.hl.style(role)
            s = self.styles[role] = (fg or "text", at)
        return s

    # ---- lines --------------------------------------------------------------
    def _count(self):
        # what the Highlighter takes for the line count: only its changes
        # matter (lines added or removed by an edit), so it is kept by hand
        return self.vn

    def _next(self, s):
        r = self.index.next_start(s)
        if r is PENDING:
            raise _Wait()
        return r

    def _text(self, s, ce):
        d = self.reader.read(s, ce - s) if ce > s else b""
        if d is PENDING:
            raise _Wait()
        return d.decode(self.encoding, "surrogateescape")

    def _get_line(self, i):
        S = self.starts
        if i + 1 >= len(S):
            self._scan(index=i + 1)
            if i >= len(S):
                return ""
        s = S.get(i)
        if i + 1 < len(S):
            ns = S.get(i + 1)
            d = self.reader.read(s, ns - s)
            if d is PENDING:
                raise _Wait()
            if d[-1:] == _NL:
                d = d[:-2] if d[-2:-1] == b"\r" else d[:-1]
            return d.decode(self.encoding, "surrogateescape")
        ce, _ns, _nl = self._next(s)
        return self._text(s, ce)

    def _scan(self, off=None, index=None, deadline=None):
        """Learn line starts forward until one is at or past ``off`` or
        line ``index`` is known: True, or False at the end of the text or
        past ``deadline``."""
        S = self.starts
        M = self.index.M
        read = self.reader.read
        size = self.reader.source.size
        clock = time.perf_counter
        s = S.last()
        n = len(S)
        while True:
            if (off is not None and s >= off) or (index is not None and n > index):
                return True
            if s >= size:
                return False
            q = min(size, s - s % M + M)
            d = read(s, q - s)
            if d is PENDING:
                raise _Wait()
            i = d.find(_NL)
            if i < 0:
                _ce, ns, nl = self._next(s)
                if ns <= s or (ns >= size and not nl):
                    return False
                S.append(ns)
                n += 1
                s = ns
            else:
                base = s
                while i >= 0:
                    s = base + i + 1
                    S.append(s)
                    n += 1
                    if (off is not None and s >= off) or (index is not None and n > index):
                        return True
                    i = d.find(_NL, i + 1)
            if deadline is not None and clock() > deadline:
                return False

    def _index(self, s, scan=True):
        """Number of the line starting at ``s``, or None (not learnt within
        the scan budget)."""
        S = self.starts
        k = S.find(s)
        if k >= 0 and S.get(k) == s:
            return k
        if not scan or k != len(S) - 1 or s - S.last() > self.SCAN_BYTES:
            return None
        if not self._scan(off=s, deadline=time.perf_counter() + self.SCAN_MS / 1000.0):
            return None
        k = len(S) - 1
        return k if S.get(k) == s else None

    # ---- colouring ------------------------------------------------------------
    def spans(self, s, text):
        """``[(start, end, role), ...]`` of the line starting at offset
        ``s`` whose (whole) text is ``text``, or ``PENDING``."""
        v = self.version
        out = self._spans(s, text)
        if self.version != v and out is not PENDING:
            # the exact states arrived during the call (the Highlighter
            # refines on its own between lines): these spans may be a guess
            out = self._spans(s, text)
        return out

    def _spans(self, s, text):
        try:
            far = self.far
            if far is not None:
                if s >= far.first:
                    k = far._index(s)
                    if k is not None:
                        return far.hl.spans(k, text)
                self._drop_far()
            k = self._index(s)
            if k is None:
                far = _SyntaxLines(self.language, self.index, self.reader,
                                   first=self._far_base(s), encoding=self.encoding,
                                   nested=True)
                far._scan(off=s)        # at most FAR_LINES lines
                k = far._index(s, scan=False)
                if k is None:           # not a line start: plain
                    return []
                self.far = far
                self._schedule()
                return far.hl.spans(k, text)
            out = self.hl.spans(k, text)
            if self.hl.approximate:
                self._schedule()
            return out
        except _Wait:
            self.waiting = True
            return PENDING

    def _far_base(self, top):
        """Where the far part for the line at ``top`` starts: up to
        ``FAR_LINES`` lines above it, or at a ``resync`` line."""
        index = self.index
        rx = self.resync
        first = self.first
        x = top
        for _ in range(self.FAR_LINES):
            if x <= first:
                break
            p = index.start_of(x - 1)
            if p is PENDING:
                raise _Wait()
            x = max(first, p)
            if rx is not None:
                ce, _ns, _nl = self._next(x)
                if rx.search(self._text(x, ce)):
                    break
        return x

    def tick(self):
        """Once per frame, before the screen is built: without an app the
        exact walk behind approximate lines advances one slice here."""
        if self.app is None and self.approximate:
            self.refine()

    def refine(self, ms=None):
        """Advance the exact colouring behind approximate lines for up to
        ``ms`` milliseconds (default the Highlighter's ``budget_ms``). True
        when nothing is approximate any more."""
        ms = self.hl.budget_ms if ms is None else ms
        end = time.perf_counter() + ms / 1000.0
        self.waiting = False
        try:
            far = self.far
            if far is None:
                return self.hl.refine(ms)
            if not self._refinable():
                return False
            S = self.starts
            base = far.first
            if S.last() < base and not self._scan(off=base, deadline=end):
                if S.last() < base:
                    return False
            k = S.find(base)
            if S.get(k) != base:
                far.final = True        # not a line start of the scan: stays
                return False
            # the far part's lines are the exact lines from k on
            left = max(0.0, end - time.perf_counter()) * 1000.0
            if not self.hl.prepare(k + len(far.starts) - 1, left):
                return False
            self._drop_far()
            self._refined()
            return not self.hl.approximate
        except _Wait:
            self.waiting = True
            return False

    def kick(self):
        """The source brought data: carry on with a refinement that waited."""
        if self.waiting and self.approximate:
            self.waiting = False
            self._schedule()

    def _refinable(self):
        far = self.far
        return far is None or (not far.final
                               and far.first - self.starts.last() <= self.REFINE_BYTES)

    def _refined(self):
        self.version += 1
        cb = self.on_refined
        if cb is not None:
            cb()

    def _drop_far(self):
        far = self.far
        if far is not None:
            self.far_tokenized += far.hl.tokenized
            self.far = None

    def _schedule(self):
        app = self.app
        if app is None or self.timer is not None or not self._refinable():
            return
        call_later = getattr(app, "call_later", None)
        if call_later is not None:
            self.timer = call_later(0.001, self._idle)

    def _idle(self):
        self.timer = None
        if not self.refine() and not self.waiting and self.approximate:
            self._schedule()

    def _cancel(self):
        t, self.timer = self.timer, None
        if t is not None:
            try:
                t.cancel()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        self._cancel()

    # ---- changes ---------------------------------------------------------------
    def _forget_after(self, k):
        """Forget the starts and states of the lines after ``k``; line ``k``
        is coloured again."""
        S = self.starts
        n = len(S)
        S.truncate(k + 1)
        # the Highlighter drops its states after k when told that every
        # line after k was deleted
        self.vn -= n + 1
        self.hl.invalidate(k)

    def edited(self, pos, removed, inserted):
        """The text changed (``EditBuffer.listen``): bytes [pos, pos +
        removed) gave way to ``inserted`` bytes."""
        far = self.far
        if far is not None:
            if pos + removed <= far.first:
                far.first += inserted - removed
                far.starts.shift_all(inserted - removed)
            elif pos < far.first:
                self._drop_far()
            else:
                far.edited(pos, removed, inserted)
        if pos < self.first:
            self.reset()
            return
        S = self.starts
        k = S.find(pos)
        try:
            s0 = S.get(k)
            if k > 0 and pos < s0 + 4:
                # a start not after a newline (a forced break of a long line)
                # moves with the bytes around it
                b = self.reader.read(s0 - 1, 1)
                if b is PENDING:
                    raise _Wait()
                if b != _NL:
                    k -= 1
            d = inserted - removed
            n = len(S)
            j = S.find(pos + removed) + 1           # the first line after the change
            if j >= n:
                if k == n - 1 and pos > s0:
                    _ce, ns, nl = self._next(s0)
                    if nl and ns <= pos:
                        return                      # past every known line
                self._forget_after(k)
                return
            size = self.reader.source.size
            new = array("q")
            s = S.get(k)
            deadline = time.perf_counter() + self.EDIT_MS / 1000.0
            while True:
                _ce, ns, nl = self._next(s)
                if ns <= s or (ns >= size and not nl):
                    self._forget_after(k)
                    return
                while j < n and S.get(j) + d < ns:
                    j += 1
                if j >= n:
                    self._forget_after(k)
                    return
                if S.get(j) + d == ns:
                    break                           # an old line, moved
                new.append(ns)
                s = ns
                if len(new) & 255 == 0 and time.perf_counter() > deadline:
                    self._forget_after(k)
                    return
            added = len(new) - (j - k - 1)
            S.replace(k, j, new, d)
            self.vn += added
            hl = self.hl
            hl.invalidate(k)
            if new:
                hl.invalidate(k + len(new))
        except _Wait:
            self._forget_after(k)

    def grown(self, old_size):
        """The text grew at its end from ``old_size`` bytes (follow)."""
        self.edited(old_size, 0, max(0, self.reader.source.size - old_size))


def _char_styles(n, spans, style):
    """``(fg per character, attrs per character)`` of a line of ``n``
    characters from its spans (``style(role) -> (fg, attrs)``), or None
    when nothing has a colour of its own."""
    fgs = None
    for a, b, role in spans:
        fg, at = style(role)
        if fg == "text" and not at:
            continue
        if b > n:
            b = n
        if b <= a:
            continue
        if fgs is None:
            fgs = ["text"] * n
            ats = [0] * n
        fgs[a:b] = [fg] * (b - a)
        if at:
            ats[a:b] = [at] * (b - a)
    return None if fgs is None else (fgs, ats)


def _pick_language(want, name=None, first_line=None):
    """The syntax Language for ``syntax=``: "auto" (from the file name and
    the first line), a name, alias or extension, a Language, or None."""
    if want is None:
        return None
    from . import syntax
    if want == "auto":
        return syntax.get_language(filename=name or None, first_line=first_line or None)
    if isinstance(want, str):
        return syntax.get_language(name=want)
    return want


class _Rows(object):
    """What a screen shows: per row ``(cells, fg, bg, attrs)`` ready for
    ``Screen.cells``; ``end`` the offset after the last byte shown, ``eof``
    whether the end of the source is on screen, ``pending`` whether a read
    was not answered yet."""

    __slots__ = ("rows", "end", "eof", "pending", "numbers")

    def __init__(self):
        self.rows = []
        self.numbers = {}
        self.end = 0
        self.eof = False
        self.pending = False


class _State(object):
    """The viewer's working state, kept off the widget's attributes so a
    frame does not count as a widget write."""

    __slots__ = ("reader", "index", "lays", "app", "job", "job_kind", "job_done",
                 "job_timer", "follow_timer", "retry", "gen", "size", "rows_key",
                 "rows", "progress_t", "refresh_t", "drawing", "deferred",
                 "last_search", "owns", "sub", "syn", "roles", "pc")

    def __init__(self):
        self.reader = self.index = None
        self.lays = OrderedDict()
        self.app = None
        self.job = self.job_kind = self.job_done = self.job_timer = None
        self.follow_timer = None
        self.retry = None
        self.gen = 0
        self.size = 0
        self.rows_key = self.rows = None
        self.progress_t = 0.0
        self.refresh_t = 0.0
        self.drawing = False
        self.deferred = []
        self.last_search = None
        self.owns = False
        self.sub = None
        self.syn = None
        self.roles = {}
        # The row colours of the last draw (see _VIEWER_ROWS).
        self.pc = _VIEWER_ROWS


#: The theme part slots the rows of a FileViewer are built with, and their
#: values without a palette (the defaults): text, background, selection,
#: hex offsets. Kept on the state and in the row cache key, so a theme with
#: other parts builds the rows again.
_VIEWER_SLOTS = ("fg", "bg", "selFg", "selBg", "dim")
_VIEWER_ROWS = tuple(_theme_part(None, "viewer", s) for s in _VIEWER_SLOTS)

# ByteSource.PENDING is None, which also means a fully read line has no styles.
_ROLES_PENDING = object()


class FileViewer(Widget):
    """A scrolling view of a ``ByteSource`` (see the module text).

    ``FileViewer(x, y, w, h, source=None, path=None, ...)``: give a source,
    or a ``path`` to open as a ``LocalSource`` (the viewer then closes it in
    ``close()``; a path that cannot be opened shows the error). The bottom
    row inside the frame is the status line: offset of the first byte shown
    and the size, the percentage shown up to the last row, the encoding,
    the line number when it is known, the modes, and a message."""

    kind = "fileviewer"
    PART = "viewer"
    stretch = "both"
    min_wh = (12, 4)
    hint = "hint.fileviewer"

    PROPS = Widget.PROPS + (
        ("source", "str", None, "The ByteSource shown."),
        ("path", "str", None, "A local file to open when no source is given."),
        ("encoding", "enum:utf-8|latin-1|cp1250|cp437", "utf-8", "How bytes are decoded."),
        ("wrap", "bool", True, "Wrap lines at the width instead of scrolling sideways."),
        ("tab_size", "int", 8, "Columns between tab stops."),
        ("hex", "bool", False, "Show a hex dump instead of text."),
        ("follow", "bool", False, "Stay on the end of a growing file."),
        ("syntax", "str", None, "Colour as: auto, a console_ui.syntax name, or None."),
        ("title", "str", None, "Caption on the top border (default: the file name)."),
    )

    #: Seconds a search or go-to slice may take before the loop runs again.
    slice_budget = 0.008
    #: First chunk size of a search (it adapts to the slice budget).
    search_chunk = 65536
    #: Seconds between two looks at a local file in follow mode.
    follow_interval = 0.25
    #: Seconds between two looks at a local file for changes while drawn.
    refresh_interval = 0.5
    #: Columns LEFT / RIGHT scroll by.
    hstep = 8
    #: Rows one wheel step scrolls.
    wheel_rows = 3
    line_numbers = False
    show_whitespace = False
    selection = None  # optional half-open byte range for text

    def __init__(self, x, y, w, h, source=None, path=None, encoding="utf-8", wrap=True,
                 tab_size=8, hex=False, follow=False, title=None, name=None,
                 tooltip=None, hidden=False, syntax=None):
        super().__init__(x, y, w, h, focusable=True, name=name, tooltip=tooltip,
                         hidden=hidden)
        object.__setattr__(self, "_st", _State())
        self.source = None
        self.path = path
        self.encoding = encoding if encoding in ENCODINGS else "utf-8"
        self.wrap = bool(wrap)
        self.tab_size = max(1, int(tab_size))
        self.hex = bool(hex)
        self.follow = False
        self.title = title
        self.top = 0
        self.top_row = 0
        self.hscroll = 0
        self.top_line = 1           # line number of the line at ``top``, or None
        self.match = None           # (start, end) of the selected match
        self.message = None         # status-line message (shown text)
        self.syntax = None          # name of the language coloured, or None
        self._want_syntax = syntax
        if source is not None:
            self.set_source(source, title=title)
        elif path is not None:
            self.open(path, title=title)
        if follow:
            self.set_follow(True)

    # ---- source -------------------------------------------------------------
    def open(self, path, title=None, use_mmap=True):
        """Show the local file ``path`` (closed again by ``close()`` or the
        next ``open``/``set_source``). False with a message when it cannot
        be opened."""
        try:
            src = LocalSource(path, use_mmap=use_mmap)
        except OSError as e:
            self.set_source(None)
            self.path = path
            self.title = title if title is not None else os.path.basename(path)
            self.message = i18n.t("viewer.err.open", error=e.strerror or str(e))
            return False
        self.set_source(src, title=title if title is not None else os.path.basename(path))
        self.path = path
        self._st.owns = True
        self._pick_syntax()
        return True

    def set_source(self, source, title=None):
        """Show ``source`` from its start."""
        st = self._st
        self.cancel(quiet=True)
        if self.source is not None:
            self.source.unsubscribe(st.sub)
            if st.owns:
                self.source.close()
        st.owns = False
        self.source = source
        if title is not None:
            self.title = title
        st.reader = PageCache(source) if source is not None else None
        st.index = (LineIndex(st.reader, utf8=self.encoding == "utf-8")
                    if source is not None else None)
        st.lays.clear()
        st.retry = None
        st.gen += 1
        st.size = source.size if source is not None else 0
        st.last_search = None
        if source is not None:
            if st.sub is None:
                st.sub = self._source_event
            source.subscribe(st.sub)
        self.top = self.top_row = self.hscroll = 0
        self.top_line = 1
        self.match = None
        self.message = None
        self._pick_syntax()
        if self.follow:
            self.end()
            self._arm_follow()

    # ---- colouring ------------------------------------------------------------
    def _pick_syntax(self):
        want = self._want_syntax
        first = None
        st = self._st
        if want == "auto" and self.source is not None:
            ln = st.index.next_start(0)
            if ln is not PENDING:
                data = st.reader.read(0, min(ln[0], 256))
                if data is not PENDING:
                    first = data.decode(self.encoding, "surrogateescape")
        try:
            lang = _pick_language(want, self.path or self.title, first)
        except Exception:  # noqa: BLE001 - a broken user definition: no colours
            lang = None
        self.set_syntax(lang)

    def set_syntax(self, name):
        """Colour as language ``name`` (a name, alias or extension known to
        ``console_ui.syntax``, or a ``Language``), as detected ("auto"), or
        not at all (None). ``syntax`` becomes the language's name (None for
        plain text). ValueError for an unknown name."""
        st = self._st
        if name == "auto":
            self._want_syntax = "auto"
            self._pick_syntax()
            return
        lang = None
        if name is not None:
            lang = _pick_language(name)
            if lang is None:
                raise ValueError("unknown language %r" % (name,))
        if st.syn is not None:
            st.syn.close()
            st.syn = None
        self.syntax = lang.name if lang is not None else None
        if lang is not None and self.source is not None:
            st.syn = _SyntaxLines(lang, st.index, st.reader, encoding=self.encoding,
                                  app=st.app, on_refined=self._syn_refined)
        st.roles.clear()
        st.gen += 1

    def _syn_refined(self):
        st = self._st
        st.roles.clear()
        st.gen += 1
        self.invalidate(st.app)

    def _roles(self, s, ce, lay):
        """Syntax colours per character of the line [s, ce) (see
        ``EditorView._roles``), None for plain text, or _ROLES_PENDING."""
        st = self._st
        syn = st.syn
        if syn is None or ce <= s:
            return None
        key = (s, ce)
        roles = st.roles.get(key, False)
        if roles is not False:
            return roles
        if lay.complete:
            text = lay.text
        else:
            data = st.reader.read(s, ce - s)
            if data is PENDING:
                return _ROLES_PENDING
            text = data.decode(self.encoding, "surrogateescape")
        spans = syn.spans(s, text)
        if spans is PENDING:
            return _ROLES_PENDING
        roles = _char_styles(len(text), spans, syn.style) if spans else None
        if len(st.roles) > 512:
            st.roles.clear()
        st.roles[key] = roles
        return roles

    def close(self):
        """Stop timers and jobs, stop listening to the source, and close it
        when the viewer opened it."""
        st = self._st
        self.cancel(quiet=True)
        if st.follow_timer is not None:
            st.follow_timer.cancel()
            st.follow_timer = None
        if st.syn is not None:
            st.syn.close()
        if self.source is not None:
            self.source.unsubscribe(st.sub)
            if st.owns:
                self.source.close()
        st.owns = False

    @property
    def size(self):
        return self.source.size if self.source is not None else 0

    def _source_event(self, src, what):
        app = self._st.app
        if app is not None:
            app.post(self._apply_source_event, src, what)
        else:
            self._apply_source_event(src, what)

    def _apply_source_event(self, src, what):
        st = self._st
        if src is not self.source:
            return
        if st.drawing:
            st.deferred.append((src, what))
            return
        st.gen += 1
        if what == "size":
            self._on_size()
        elif what == "error":
            self._show_source_error()
        if what == "data" and st.syn is not None:
            st.syn.kick()
        if what in ("data", "size"):
            retry, st.retry = st.retry, None
            if retry is not None:
                retry[0](*retry[1])
            job = st.job
            if job is not None and job.waiting:
                self._schedule_job()
        self.invalidate(st.app)

    def _on_size(self):
        st = self._st
        new = self.source.size
        old, st.size = st.size, new
        st.roles.clear()
        if st.syn is not None:
            if new < old:
                st.syn.reset()
            elif new > old:
                st.syn.grown(old)
        if new < old:
            st.reader.clear()
            st.lays.clear()
            st.index.truncate(new)
            self.message = i18n.t("viewer.shrank", size=new)
            if self.match is not None and self.match[1] > new:
                self.match = None
            if self.top >= new or self.follow:
                self.end()
            else:
                self.top = self._start_of(self.top, self.top)
                self._clamp_end()
        elif new > old and self.follow:
            self.end()

    def _show_source_error(self):
        err = self.source.error
        if err is None:
            return
        code, detail = err
        self.message = i18n.t("viewer.err." + code, error=detail or "")

    def refresh(self):
        """Look at the source again now (a local file: size, removed or
        replaced). True when something changed."""
        return self.source is not None and bool(self.source.refresh())

    # ---- settings -----------------------------------------------------------
    def _settings_changed(self):
        st = self._st
        st.lays.clear()
        st.gen += 1

    def set_encoding(self, encoding):
        if encoding not in ENCODINGS:
            raise ValueError("unknown encoding %r" % (encoding,))
        if encoding == self.encoding:
            return
        self.encoding = encoding
        st = self._st
        if st.index is not None:
            st.index.utf8 = encoding == "utf-8"
            if not self.hex:
                self.top = self._start_of(self.top, self.top)
                self.top_row = 0
        if st.syn is not None:
            st.syn.encoding = encoding
            st.syn.reset()
        st.roles.clear()
        self._settings_changed()

    def cycle_encoding(self):
        i = ENCODINGS.index(self.encoding)
        self.set_encoding(ENCODINGS[(i + 1) % len(ENCODINGS)])

    def set_wrap(self, on):
        on = bool(on)
        if on == self.wrap:
            return
        anchor = self._first_offset()
        self.wrap = on
        self.hscroll = 0
        self._settings_changed()
        if not self.hex:
            self._show_offset(anchor, keep_col=False)

    def set_tab_size(self, n):
        self.tab_size = max(1, int(n))
        self._settings_changed()

    def set_hex(self, on):
        on = bool(on)
        if on == self.hex:
            return
        anchor = self._first_offset()
        self.hex = on
        self._settings_changed()
        self._show_offset(anchor, keep_col=False)

    def set_follow(self, on):
        """Follow the end of the file (see the module text)."""
        on = bool(on)
        self.follow = on
        st = self._st
        if not on:
            if st.follow_timer is not None:
                st.follow_timer.cancel()
                st.follow_timer = None
            return
        if self.source is not None:
            self.refresh()
            self.end()
        self._arm_follow()

    def _arm_follow(self):
        st = self._st
        src = self.source
        if (not self.follow or src is None or getattr(src, "pushes", False)
                or st.app is None or st.follow_timer is not None):
            return
        st.follow_timer = st.app.call_later(self.follow_interval, self._follow_tick)

    def _follow_tick(self):
        st = self._st
        st.follow_timer = None
        if not self.follow or self.source is None:
            return
        self.refresh()
        self._arm_follow()

    # ---- geometry -----------------------------------------------------------
    def _gutter(self):
        return 7 if self.line_numbers and not self.hex and self.w >= 20 else 0

    def _inner_w(self):
        cw = self.frame_inset()[2]
        return max(1, cw - self._gutter() - (self.frame != "box"))

    def _vis(self):
        ch = self.frame_inset()[3]
        return max(1, ch - 1) if ch >= 2 else max(1, ch)

    def _per_row(self):
        """Bytes per hex row for the current width."""
        digits = self._digits()
        n = (self._inner_w() - digits - 3) // 4
        if n >= 4:
            n -= n % 4
        return max(1, min(16, n))

    def _digits(self):
        size = self.size
        return max(8, len("%X" % max(0, size - 1)))

    # ---- reading lines ------------------------------------------------------
    def _start_of(self, p, fallback=0):
        st = self._st
        if st.index is None:
            return 0
        s = st.index.start_of(p)
        return fallback if s is PENDING else s

    def _lay(self, s, ce, max_cols=None):
        """The line [s, ce) laid out (up to ``max_cols`` columns), cached by
        offsets; PENDING while its bytes are not at hand."""
        st = self._st
        if max_cols is not None:
            max_cols = (max_cols // 256 + 1) * 256
            nb = min(ce - s, (max_cols + 1) * 4 + 16)
        else:
            nb = ce - s
        key = (s, ce, max_cols)
        lay = st.lays.get(key)
        if lay is not None:
            st.lays.move_to_end(key)
            return lay
        if max_cols is not None and nb >= ce - s:
            full = st.lays.get((s, ce, None))
            if full is not None:
                return full
        while True:
            data = st.reader.read(s, nb)
            if data is PENDING:
                return PENDING
            cut = nb < ce - s
            if cut and self.encoding == "utf-8":
                data = _trim_utf8(data)
            lay = layout_line(data, s, self.encoding, self.tab_size, max_cols)
            if not cut or max_cols is None or len(lay.cells) >= max_cols:
                lay.complete = lay.complete and not cut
                break
            nb = min(ce - s, nb * 2)
        st.lays[key] = lay
        if len(st.lays) > 512:
            st.lays.popitem(last=False)
        return lay

    def _line_rows(self, s, iw):
        """``(lay, bounds, (ce, ns, nl))`` of the line at ``s`` in wrap mode,
        or PENDING."""
        st = self._st
        ln = st.index.next_start(s)
        if ln is PENDING:
            return PENDING
        lay = self._lay(s, ln[0])
        if lay is PENDING:
            return PENDING
        rows = lay._rows
        if rows is None or rows[0] != iw:
            rows = lay._rows = (iw, wrap_bounds(lay.cells, iw))
        return lay, rows[1], ln

    def _nrows(self, s, iw):
        if not self.wrap:
            return 1
        got = self._line_rows(s, iw)
        return PENDING if got is PENDING else len(got[1])

    # ---- screen -------------------------------------------------------------
    def _screen(self):
        """The rows the current position shows (cached by position, sizes,
        settings and the source's notices)."""
        st = self._st
        iw, vis = self._inner_w(), self._vis()
        key = (self.top, self.top_row, self.hscroll, iw, vis, self.wrap, self.hex,
               self.encoding, self.tab_size, self.match, self.size, st.gen,
               self.source is None, self.syntax, self.top_line, self.show_whitespace,
               self.selection, self.line_numbers, st.pc)
        if key == st.rows_key and st.rows is not None:
            return st.rows
        out = _Rows()
        if self.source is not None:
            if self.hex:
                self._hex_rows(out, iw, vis)
            else:
                self._text_rows(out, iw, vis)
        else:
            out.eof = True
        st.rows_key, st.rows = key, out
        return out

    def _paint_row(self, lay, a, b, iw, roles=None):
        """``(cells, fg, bg, attrs)`` of columns [a, b) of ``lay``, padded
        to ``iw``; ``roles`` the line's syntax colours (``_roles``)."""
        cells = lay.cells[a:b]
        if self.show_whitespace:
            cells = ["·" if c == " " else c for c in cells]
        n = len(cells)
        if n and cells[0] == "":
            cells[0] = " "              # the right half of a cut wide glyph
        pad = iw - n
        if pad > 0:
            cells.extend(" " * pad)
        m = self.selection or self.match
        hit = (m is not None and n and lay.off(a) < m[1]
               and (lay.off(b - 1) >= m[0]))
        vfg, vbg, vsfg, vsbg, _dim = self._st.pc
        if lay.plain and not hit and roles is None:
            return cells, vfg, vbg, 0
        fg = [vfg] * iw
        at = 0
        if roles is not None:
            fgs, ats = roles
            at = [0] * iw
            cidx = lay.cidx
            if cidx is None:
                part = fgs[a:a + n]
                fg[:len(part)] = part
                at[:len(part)] = ats[a:a + n]
            else:
                lim = len(fgs)
                for k in range(n):
                    ci = cidx[a + k]
                    if ci < lim:
                        fg[k] = fgs[ci]
                        at[k] = ats[ci]
        if not lay.plain:
            role = lay.role
            for k in range(n):
                rr = role(a + k)
                if roles is None or rr != "text":
                    fg[k] = rr
        if vfg != "text" and (roles is not None or not lay.plain):
            # plain text in a syntax or a layout role is the part's text
            fg = [vfg if r == "text" else r for r in fg]
        bg = vbg
        if hit:
            bg = [vbg] * iw
            off = lay.off
            for k in range(n):
                o = off(a + k)
                if m[0] <= o < m[1]:
                    fg[k] = vsfg
                    bg[k] = vsbg
        return cells, fg, bg, at

    def _text_rows(self, out, iw, vis):
        idx = self._st.index
        size = self.size
        s = self.top
        r0 = self.top_row
        end = s
        syn = self._st.syn
        roles = None
        number = self.top_line
        while len(out.rows) < vis and s < size:
            ln = idx.next_start(s)
            if ln is PENDING:
                out.pending = True
                break
            ce, ns, _nl = ln
            if self.line_numbers and not r0:
                out.numbers[len(out.rows)] = number if number is not None else "?"
            if number is not None and _nl:
                number += 1
            if self.wrap:
                got = self._line_rows(s, iw)
                if got is PENDING:
                    out.pending = True
                    break
                lay, bounds, _ln = got
                if syn is not None:
                    roles = self._roles(s, ce, lay)
                    if roles is _ROLES_PENDING:
                        out.pending = True
                        break
                rest = bounds[r0:]
                take = rest[:vis - len(out.rows)]
                for a, b in take:
                    out.rows.append(self._paint_row(lay, a, b, iw, roles))
                r0 = 0
                if len(take) < len(rest):
                    # the screen ends inside this line
                    end = lay.off(rest[len(take)][0])
                    break
            else:
                lay = self._lay(s, ce, self.hscroll + iw)
                if lay is PENDING:
                    out.pending = True
                    break
                if syn is not None:
                    roles = self._roles(s, ce, lay)
                    if roles is _ROLES_PENDING:
                        out.pending = True
                        break
                a = min(self.hscroll, len(lay.cells))
                b = min(len(lay.cells), self.hscroll + iw)
                out.rows.append(self._paint_row(lay, a, b, iw, roles))
            end = s = ns
        if not out.pending and s >= size:
            out.eof = True
            end = size
        out.end = min(size, max(end, self.top))

    def _hex_rows(self, out, iw, vis):
        st = self._st
        n = self._per_row()
        digits = self._digits()
        size = self.size
        glyphs = _HEX_GLYPHS.get(self.encoding)
        if glyphs is None:
            glyphs = _HEX_GLYPHS[self.encoding] = _hex_glyphs(self.encoding)
        top = self.top
        want = min(size, top + n * vis) - top
        data = st.reader.read(top, want) if want > 0 else b""
        if data is PENDING:
            out.pending = True
            data = b""
        m = self.selection or self.match
        vfg, vbg, vsfg, vsbg, vdim = st.pc
        hx = digits + 2
        tx = hx + 3 * n + 1
        for r in range(vis):
            off = top + r * n
            if off >= size or r * n >= len(data):
                if off >= size:
                    out.eof = True
                break
            chunk = data[r * n:r * n + n]
            line = ("%0*X" % (digits, off)).ljust(hx)
            line += " ".join("%02X" % b for b in chunk).ljust(3 * n - 1) + "  "
            line += "".join(glyphs[b] for b in chunk)
            line = line[:iw].ljust(iw)
            fg = [vdim] * digits + [vfg] * (iw - digits)
            bg = vbg
            if m is not None and off < m[1] and off + len(chunk) > m[0]:
                bg = [vbg] * iw
                for k in range(len(chunk)):
                    if m[0] <= off + k < m[1]:
                        for c in (hx + 3 * k, hx + 3 * k + 1, tx + k):
                            if c < iw:
                                fg[c] = vsfg
                                bg[c] = vsbg
            out.rows.append((list(line), fg[:iw], bg, 0))
            out.end = off + len(chunk)
        if not out.rows:
            out.end = top
        if out.end >= size:
            out.eof = True

    # ---- positions ----------------------------------------------------------
    def _first_offset(self):
        """Offset of the first byte shown."""
        if self.hex or not self.wrap or self.top_row == 0 or self.source is None:
            return self.top
        got = self._line_rows(self.top, self._inner_w())
        if got is PENDING:
            return self.top
        lay, bounds, _ln = got
        r = min(self.top_row, len(bounds) - 1)
        a, b = bounds[r]
        return lay.off(a) if b > a else self.top

    def visible_range(self):
        """``(first, end)``: the offsets of the first byte shown and of the
        byte after the last one."""
        rows = self._screen()
        return self._first_offset(), rows.end

    def _set_pos(self, top, row=0, line=None):
        self.top = top
        self.top_row = row
        self.top_line = line
        if line is not None and self._st.index is not None:
            self._st.index.learn(top, line - 1)

    def _defer(self, fn, *args):
        self._st.retry = (fn, args)

    def scroll(self, n):
        """Move ``n`` rows down (up when negative). False while a read is
        pending (the move is made when the bytes arrive)."""
        if self.source is None or n == 0:
            return True
        if self.hex:
            per = self._per_row()
            self.top = max(0, self.top + n * per)
            if n > 0:
                self._clamp_end()
            return True
        if n > 0:
            ok = self._down(n)
            self._clamp_end()
        else:
            ok = self._up(-n)
        return ok

    def _down(self, n):
        st = self._st
        idx = st.index
        iw = self._inner_w()
        size = self.size
        while n > 0:
            ln = idx.next_start(self.top)
            if ln is PENDING:
                self._defer(self.scroll, n)
                return False
            nr = self._nrows(self.top, iw)
            if nr is PENDING:
                self._defer(self.scroll, n)
                return False
            left = nr - 1 - self.top_row
            if left >= n:
                self.top_row += n
                return True
            if ln[1] >= size:
                self.top_row = nr - 1
                return True
            n -= left + 1
            line = self.top_line + 1 if (self.top_line is not None and ln[2]) else self.top_line
            self._set_pos(ln[1], 0, line)
        return True

    def _up(self, n):
        st = self._st
        idx = st.index
        iw = self._inner_w()
        while n > 0:
            if self.top_row > 0:
                d = min(self.top_row, n)
                self.top_row -= d
                n -= d
                continue
            if self.top <= 0:
                return True
            p = idx.start_of(self.top - 1)
            if p is PENDING:
                self._defer(self.scroll, -n)
                return False
            nr = self._nrows(p, iw)
            if nr is PENDING:
                self._defer(self.scroll, -n)
                return False
            line = self.top_line
            if line is not None:
                b = st.reader.byte(self.top - 1)
                if b is PENDING:
                    self._defer(self.scroll, -n)
                    return False
                if b == 10:
                    line -= 1
            self._set_pos(p, nr - 1, line)
            n -= 1
        return True

    def _end_pos(self):
        """``(top, top_row)`` of the last full screen, or PENDING."""
        st = self._st
        vis = self._vis()
        size = self.size
        if self.hex:
            return (self._hex_end(), 0)
        if size == 0:
            return (0, 0)
        iw = self._inner_w()
        s = st.index.last_start()
        if s is PENDING:
            return PENDING
        need = vis
        while True:
            nr = self._nrows(s, iw)
            if nr is PENDING:
                return PENDING
            if nr >= need:
                return (s, nr - need)
            need -= nr
            if s <= 0:
                return (0, 0)
            s = st.index.start_of(s - 1)
            if s is PENDING:
                return PENDING

    def _clamp_end(self):
        """After a move down: never past the last full screen."""
        if self.source is None:
            return
        rows = self._screen()
        if rows.pending or not rows.eof or len(rows.rows) >= self._vis():
            return
        pos = self._end_pos()
        if pos is PENDING:
            return
        if pos < (self.top, self.top_row):
            line = self.top_line
            if line is not None and pos[0] != self.top:
                c = self._st.index.count(pos[0], self.top)
                line = None if c is PENDING else line - c
            self._set_pos(pos[0], pos[1], line)

    def _hex_end(self):
        """Top offset of the last full hex screen (rows keep the current
        top's phase, so a LEFT / RIGHT shift survives)."""
        n = self._per_row()
        size = self.size
        phase = self.top % n
        if size <= phase:
            return 0
        total = (size - phase + n - 1) // n
        return phase + max(0, total - self._vis()) * n

    def home(self):
        """The start of the file."""
        self._st.retry = None
        self._set_pos(0, 0, 1)
        self.hscroll = 0

    def end(self):
        """The last screen of the file (reads only the bytes near the end).
        False while the bytes are not at hand: the move is made when they
        arrive."""
        if self.source is None:
            return True
        if self.hex:
            self.top = self.top % self._per_row()
            self.top = self._hex_end()
            self.top_row = 0
            self.top_line = None
            return True
        pos = self._end_pos()
        if pos is PENDING:
            self._defer(self.end)
            return False
        if (pos[0], pos[1]) != (self.top, self.top_row):
            st = self._st
            line = st.index.number_at(pos[0], limit=1 << 16) if pos[0] else 1
            self._set_pos(pos[0], pos[1], None if line is PENDING else line)
        return True

    def goto_offset(self, off):
        """Show the line holding byte ``off`` (hex: the row)."""
        if self.source is None:
            return True
        off = max(0, min(int(off), self.size))
        return self._show_offset(off, keep_col=False)

    def goto_percent(self, pct):
        """Show the line at ``pct`` per cent of the file."""
        pct = max(0.0, min(100.0, float(pct)))
        return self.goto_offset(int(self.size * pct / 100.0))

    def _show_offset(self, off, end=None, keep_col=True):
        """Scroll so byte ``off`` is on the first row (as far as the last
        screen allows); unwrapped, sideways too so its column shows."""
        if self.source is None:
            return True
        st = self._st
        if self.hex:
            n = self._per_row()
            self.top = max(0, off - off % n)
            self.top_row = 0
            self.top_line = None
            self._clamp_end()
            return True
        s = st.index.start_of(off)
        if s is PENDING:
            self._defer(self._show_offset, off, end, keep_col)
            return False
        row = 0
        iw = self._inner_w()
        if self.wrap:
            got = self._line_rows(s, iw)
            if got is PENDING:
                self._defer(self._show_offset, off, end, keep_col)
                return False
            lay, bounds, _ln = got
            col = lay.col_of(off)
            for r, (a, b) in enumerate(bounds):
                if a <= col < b or (r == len(bounds) - 1):
                    row = r
                    break
        else:
            ln = st.index.next_start(s)
            if ln is PENDING:
                self._defer(self._show_offset, off, end, keep_col)
                return False
            lay = self._lay(s, ln[0])
            if lay is PENDING:
                self._defer(self._show_offset, off, end, keep_col)
                return False
            col = lay.col_of(off)
            ecol = lay.col_of(end) if end is not None else col + 1
            if not keep_col or not (self.hscroll <= col and ecol <= self.hscroll + iw):
                self.hscroll = max(0, col - iw // 3) if col >= iw else 0
        line = st.index.number_at(s, limit=1 << 16)
        self._set_pos(s, row, None if line is PENDING else line)
        self._clamp_end()
        return True

    def goto_line(self, n, on_done=None):
        """Show line ``n`` (1-based), counting newlines from the nearest
        known line in slices (see the module text). ``on_done(viewer)``
        afterwards."""
        if self.source is None:
            return False
        n = max(1, int(n))
        job = LineSeek(self._st.index, n)

        def done(job):
            if job.cancelled or job.found is None:
                return
            off = job.found
            if self.hex:
                self._show_offset(off, keep_col=False)
            else:
                self._set_pos(off, 0, None if job.beyond else n)
                self.hscroll = 0
                self._clamp_end()
            if on_done is not None:
                on_done(self)

        self.follow = False
        self._start_job(job, "goto", done)
        return True

    def goto(self, text):
        """Go to what ``text`` names: ``"120"`` line, ``"50%"`` percent,
        ``"0x1F00"`` or ``"@8000"`` offset. False with a message when it
        names nothing."""
        s = str(text).strip().replace("_", "")
        try:
            if s.endswith("%"):
                return self.goto_percent(float(s[:-1]))
            if s[:2].lower() == "0x":
                return self.goto_offset(int(s[2:], 16))
            if s.startswith("@"):
                return self.goto_offset(int(s[1:], 0))
            return self.goto_line(int(s))
        except ValueError:
            self.message = i18n.t("viewer.bad_goto", what=s)
            return False

    # ---- jobs ---------------------------------------------------------------
    @property
    def busy(self):
        """"search" or "goto" while one runs, else None."""
        return self._st.job_kind if self._st.job is not None else None

    @property
    def progress(self):
        job = self._st.job
        return job.progress if job is not None else None

    def _start_job(self, job, kind, done):
        st = self._st
        self.cancel(quiet=True)
        st.job, st.job_kind, st.job_done = job, kind, done
        self.message = None
        if job.done:
            self._finish_job()
            return
        self._schedule_job()

    def _schedule_job(self):
        st = self._st
        job = st.job
        if job is None or st.job_timer is not None:
            return
        if st.app is None:
            # no loop to slice on: run it here, up to a pending read
            while not job.step(1.0):
                if job.waiting:
                    return
            self._finish_job()
            return
        st.job_timer = st.app.call_later(0, self._job_tick)

    def _job_tick(self):
        st = self._st
        st.job_timer = None
        job = st.job
        if job is None:
            return
        done = job.step(self.slice_budget)
        if done:
            self._finish_job()
            return
        if not job.waiting:
            self._schedule_job()
        now = time.monotonic()
        if now - st.progress_t >= 0.1:
            st.progress_t = now
            self.invalidate(st.app)

    def _finish_job(self):
        st = self._st
        job, done = st.job, st.job_done
        st.job = st.job_kind = st.job_done = None
        if st.job_timer is not None:
            st.job_timer.cancel()
            st.job_timer = None
        st.gen += 1
        if done is not None:
            done(job)
        self.invalidate(st.app)

    def cancel(self, quiet=False):
        """Stop a running search or go-to. True when one was running."""
        st = self._st
        job = st.job
        if job is None:
            return False
        job.cancel()
        st.job = st.job_kind = st.job_done = None
        if st.job_timer is not None:
            st.job_timer.cancel()
            st.job_timer = None
        if not quiet:
            self.message = i18n.t("viewer.cancelled")
        self.invalidate(st.app)
        return True

    # ---- search -------------------------------------------------------------
    def _compile(self, query, mode, ignore_case):
        enc = self.encoding
        if mode == "hex":
            try:
                return parse_hex(query), None
            except ValueError:
                raise ValueError(i18n.t("viewer.bad_hex", what=query))
        if mode == "regex":
            try:
                pat = query.encode(enc) if isinstance(query, str) else bytes(query)
                flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
                rx = re.compile(pat, flags)
            except (re.error, UnicodeEncodeError, OverflowError, RecursionError) as e:
                raise ValueError(i18n.t("viewer.bad_regex", error=str(e)))
            return None, rx
        try:
            needle = query.encode(enc) if isinstance(query, str) else bytes(query)
        except UnicodeEncodeError as e:
            raise ValueError(i18n.t("viewer.bad_text", error=str(e)))
        if not needle:
            raise ValueError(i18n.t("viewer.bad_text", error="empty"))
        if ignore_case:
            return None, re.compile(re.escape(needle), re.IGNORECASE)
        return needle, None

    def search(self, query, mode="text", backwards=False, ignore_case=False,
               on_done=None):
        """Look for ``query`` (see the module text); ``mode`` is "text",
        "hex" or "regex". Runs in slices; afterwards the match is in
        ``match`` and on screen, or the status line says it was not found,
        and ``on_done(viewer, found)`` is called. False (with a message)
        when the query is not valid."""
        if self.source is None:
            return False
        try:
            needle, rx = self._compile(query, mode, ignore_case)
        except ValueError as e:
            self.message = str(e)
            return False
        self._st.last_search = (query, mode, ignore_case, needle, rx, on_done)
        return self._run_search(backwards)

    def find_next(self):
        """Repeat the last search forwards."""
        return self._repeat(False)

    def find_prev(self):
        """Repeat the last search backwards."""
        return self._repeat(True)

    def _repeat(self, backwards):
        if self._st.last_search is None or self.source is None:
            return False
        return self._run_search(backwards)

    def _run_search(self, backwards):
        st = self._st
        query, mode, _ic, needle, rx, on_done = st.last_search
        first, end = self.visible_range()
        m = self.match
        on_screen = m is not None and first <= m[0] <= max(end, first)
        if backwards:
            start = m[0] if on_screen else first
        else:
            start = m[0] + 1 if on_screen else first
        job = Searcher(self.source, needle=needle, regex=rx, start=start,
                       backwards=backwards, chunk=self.search_chunk)

        def done(job):
            if job.cancelled:
                return
            if job.found is not None:
                self.match = job.found
                self._show_offset(job.found[0], job.found[1])
            elif job.error is not None:
                self.message = i18n.t("viewer.too_slow", what=query)
            else:
                self.message = i18n.t("viewer.not_found", what=query)
            if on_done is not None:
                on_done(self, job.found)

        self.follow = False
        self._start_job(job, "search", done)
        return True

    # ---- status -------------------------------------------------------------
    def status_text(self):
        """The status line as text: ``(left, right)``."""
        st = self._st
        size = self.size
        rows = self._screen()
        first = self._first_offset() if self.source is not None else 0
        pct = 100 if size == 0 else int(rows.end * 100 // size)
        parts = [i18n.t("viewer.status", offset=_num(first), size=_num(size),
                        percent=pct, encoding=_ENC_NAMES.get(self.encoding, self.encoding))]
        if self.top_line is not None and not self.hex:
            parts.append(i18n.t("viewer.line", n=_num(self.top_line)))
        if self.hex:
            parts.append(i18n.t("viewer.hex"))
        elif self.wrap:
            parts.append(i18n.t("viewer.wrap"))
        if self.follow:
            parts.append(i18n.t("viewer.follow"))
        if self.syntax and not self.hex:
            parts.append(self.syntax)
        left = "  ".join(parts)
        job = st.job
        if job is not None:
            key = "viewer.searching" if st.job_kind == "search" else "viewer.seeking"
            right = i18n.t(key, percent=int(job.progress * 100))
        elif rows.pending:
            right = i18n.t("viewer.loading")
        else:
            right = self.message or ""
        return left, right

    # ---- draw ---------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        st = self._st
        if app is not None and st.app is not app:
            st.app = app
            if self.follow:
                self._arm_follow()
        syn = st.syn
        if syn is not None:
            syn.set_app(st.app)
            if syn.set_palette(getattr(st.app, "palette", None)):
                st.roles.clear()
                st.gen += 1
            syn.tick()
        src = self.source
        if src is not None and not getattr(src, "pushes", False) and not self.follow:
            now = time.monotonic()
            if now - st.refresh_t >= self.refresh_interval:
                st.refresh_t = now
                st.drawing = True
                try:
                    src.refresh()
                finally:
                    st.drawing = False
                self._run_deferred()
        st.drawing = True
        try:
            self._draw(scr, focused, t=t)
        finally:
            st.drawing = False
        self._run_deferred()

    def _run_deferred(self):
        st = self._st
        while st.deferred:
            src, what = st.deferred.pop(0)
            if st.app is not None:
                st.app.post(self._apply_source_event, src, what)
            else:
                self._apply_source_event(src, what)

    def _draw(self, scr, focused, t=None):
        p = self._part
        st = self._st
        pc = tuple(p(t, s) for s in _VIEWER_SLOTS)
        if pc != st.pc:
            st.pc = pc                  # part of the row cache key
        vfg, vbg = pc[0], pc[1]
        br = p(t, "borderFocus" if focused else "border")
        self.draw_frame(scr, self.title, br, vbg, "single", p(t, "title"))
        dx, dy, cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        if cw <= 0 or ch <= 0:
            return
        iw, vis = self._inner_w(), self._vis()
        rows = self._screen()
        gutter = self._gutter()
        gfg = p(t, "gutter")
        for r in range(vis):
            if gutter:
                label = str(rows.numbers.get(r, ""))
                if len(label) >= gutter:
                    label = "…"+label[-(gutter-2):]
                scr.text(cx, cy + r, label.rjust(gutter-1)+" ", gfg, vbg)
            if r < len(rows.rows):
                cells, fg, bg, at = rows.rows[r]
                scr.cells(cx + gutter, cy + r, cells, fg, bg, at)
            else:
                scr.fill(cx + gutter, cy + r, iw, 1, " ", vfg, vbg)
        iw += gutter
        if ch >= 2:
            # the message wins room over the modes; the offset keeps 14
            # columns while there are that many
            left, right = self.status_text()
            sy = cy + vis
            sbg, sfg = p(t, "statusBg"), p(t, "statusFg")
            scr.fill(cx, sy, iw, 1, " ", sfg, sbg)
            rw = min(display_width(right), max(0, iw - 14)) if right else 0
            lw = iw - rw - (2 if rw else 0)
            if lw > 0:
                scr.text(cx, sy, left, sfg, sbg, 0, clip=lw, ellipsis=True)
            if rw:
                scr.text(cx + iw - rw, sy, right, "warning", sbg, 0, clip=rw,
                         ellipsis=True)
        size = self.size
        sx, sy0, sh = self.scrollbar_span()
        first = self.top
        seen = max(1, rows.end - first)
        draw_scrollbar(scr, sx, sy0, sh, max(1, size), min(seen, max(1, size)),
                       min(first, max(0, size - seen)), focused, t=t)

    # ---- events -------------------------------------------------------------
    def on_key(self, key, app):
        st = self._st
        if app is not None:
            st.app = app
        if not isinstance(key, str):
            return False
        if key == "ESCAPE":
            return self.cancel()
        vis = self._vis()
        if key == "DOWN":
            self.scroll(1)
        elif key == "UP":
            self.follow = False
            self.scroll(-1)
        elif key == "PGDN":
            self.scroll(vis)
        elif key == "PGUP":
            self.follow = False
            self.scroll(-vis)
        elif key in ("HOME", "CTRL_HOME"):
            self.follow = False
            self.home()
        elif key in ("END", "CTRL_END"):
            self.end()
        elif key in ("LEFT", "RIGHT"):
            d = -1 if key == "LEFT" else 1
            if self.hex:
                self.top = max(0, min(max(0, self.size - 1), self.top + d))
            elif not self.wrap:
                self.hscroll = max(0, self.hscroll + d * self.hstep)
        elif key in ("w", "F2"):
            self.set_wrap(not self.wrap)
        elif key in ("h", "F4"):
            self.set_hex(not self.hex)
        elif key in ("e", "F8"):
            self.cycle_encoding()
        elif key in ("f", "F"):
            self.set_follow(not self.follow)
        elif key in ("/", "F7", "?"):
            self.prompt_search(app, backwards=key == "?")
        elif key in ("n", "SHIFT_F7"):
            self.find_next()
        elif key == "N":
            self.find_prev()
        elif key in ("g", "ALT_F8"):
            self.prompt_goto(app)
        else:
            return False
        return True

    def prompt_search(self, app, backwards=False):
        """Ask for a search: plain text, ``hex:de ad`` or ``re:pattern``."""
        if app is None:
            return
        from .searchbox import search_box
        prev = ""
        if self._st.last_search is not None:
            q, mode, _ic, _n, _r, _d = self._st.last_search
            prev = {"hex": "hex:", "regex": "re:"}.get(mode, "") + (q if isinstance(q, str) else "")
        text = search_box(app, i18n.t("viewer.search.title"), i18n.t("viewer.search.prompt"),
                          value=prev, encoding=self.encoding)
        if not text:
            return
        mode = "text"
        if text.startswith("hex:"):
            mode, text = "hex", text[4:]
        elif text.startswith("re:"):
            mode, text = "regex", text[3:]
        self.search(text, mode=mode, backwards=backwards)

    def prompt_goto(self, app):
        """Ask where to go (line, percent, offset)."""
        if app is None:
            return
        text = app.input_box(i18n.t("viewer.goto.title"), i18n.t("viewer.goto.prompt"))
        if text:
            self.goto(text)

    def on_wheel(self, d, app):
        if app is not None:
            self._st.app = app
        if d < 0:
            self.follow = False
        self.scroll(d * self.wheel_rows)
        return True

    def on_click(self, app, lx, ly, btn=0):
        if app is not None:
            self._st.app = app
        sx, sy, sh = self.scrollbar_span()
        if self.x + lx == sx and sh > 2 and self.size:
            k = self.y + ly - sy
            if 0 < k < sh - 1:
                self.goto_percent(100.0 * (k - 1) / max(1, sh - 3))
            elif k <= 0:
                self.scroll(-1)
            else:
                self.scroll(1)


def _trim_utf8(data):
    """``data`` without a UTF-8 sequence cut at its end (a cut read must not
    show the cut bytes as invalid)."""
    j = len(data)
    i = j - 1
    while i >= 0 and j - i < 4 and 0x80 <= data[i] < 0xC0:
        i -= 1
    if i < 0 or data[i] < 0xC0:
        return data
    need = 2 if data[i] < 0xE0 else 3 if data[i] < 0xF0 else 4
    return data[:i] if j - i < need else data


def _num(n):
    """An integer with the locale's digit grouping."""
    try:
        return i18n.fmt_number(n)
    except Exception:  # noqa: BLE001
        return str(n)
