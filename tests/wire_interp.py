"""
A strict model terminal for checking what ``Screen.render`` sends.

``Terminal`` replays an output stream into a grid of cells
``(glyph, fg_rgb, bg_rgb, attrs)`` and keeps the cursor, the SGR state, the
cursor visibility and the synchronized-output mode. It understands what the
emitter sends today and what the render-performance plan lets it send:

    CUP  CSI row;col H        CUF  CSI n C     CUB  CSI n D
    CHA  CSI col G            VPA  CSI row d   CR \\r    LF \\n
    ECH  CSI n X              EL   CSI 0/1/2 K REP  CSI n b
    SGR  CSI ... m: 0 1 2 3 4 5 7 9 22 23 24 25 27 29 39 49,
         38;2;r;g;b / 48;2;r;g;b, 38;5;n / 48;5;n, 30-37 90-97 40-47 100-107
    DECTCEM CSI ?25 h/l       synchronized output CSI ?2026 h/l
    DECSCUSR CSI n SP q       cursor shape 0-6 (``Terminal.cursor_shape``)

the scroll region and origin mode of inline mode (``App.inline``):

    DECSTBM CSI top;bottom r / CSI r   the region (top < bottom), cursor home
    DECOM   CSI ?6 h/l        origin mode, cursor home; under it CUP and
                              VPA count rows from the region's top and may
                              not leave the region
    ED      CSI J             erase from the cursor to the end of the screen

and, only with ``Terminal(..., scroll=True)`` (the room-making line feeds
of inline mode), a LF on the region's last row scrolls the region (the
whole screen when no region is set) instead of raising; ``scrolled``
counts the rows that left the top of the screen.

pictures the terminal draws itself (``Screen.graphic``):

    sixel   DCS q "1;1;width;height ... ST   drawn over the cells from the
            cursor on (``Terminal.cell_px`` pixels a cell); every cell it
            covers becomes a ``PICTURE`` cell, which a glyph written there
            or an erase replaces: the picture is gone from that cell. Where
            the cursor is afterwards differs between terminals, so only a
            CUP may follow.
    kitty   APC G a=t (upload), a=p (place at the cursor, with C=1: the
            cursor stays), a=d,d=i / d=I (take off the screen / and forget
            the data) ST. A placement lies over the cells; writing cells
            does not touch it.

hyperlinks (``Screen.link``):

    OSC 8   ESC ] 8 ; params ; uri ST opens a link, ESC ] 8 ; ; ST closes
            it. Every glyph written while one is open carries its address
            (``Terminal.links``, a list parallel to ``grid``; ``link_spans``
            groups it by row). Strict: only ST ends it (not BEL), the
            address is bytes 32 to 126, params are ``key=value`` pairs
            joined by ``:``, opening one while one is open, closing none,
            and an erase while one is open raise.

and glyphs: narrow ones, width-2 ones (East Asian Wide / Fullwidth, they
take the cell and the one after it) and combining marks (they join the
glyph before them in the same text run).

Anything else raises ``WireError`` at once, never skipped: an unknown
escape or CSI final, a C0/C1 control other than CR and LF, a parameter out
of range, a cursor move off the screen, a LF on the last row (it would
scroll), a glyph written while the cursor waits at the right margin (that
relies on autowrap), a wide glyph that would straddle the right edge, REP
of a wide glyph, nested or unbalanced ``?2026``, and format characters.

**Widths terminals disagree on.** Only ASCII takes the same number of
columns on every terminal. After any other text the column the cursor is
in is not certain (an emoji with a selector, a flag, a skin tone, an East
Asian ambiguous character, a wide glyph), so the model raises for a move
that counts from it: CUF, CUB and VPA, until a CUP, a CHA or a CR names the
column again. More text, an erase (ECH, EL), and the CUF that directly
follows an ECH of the same count (erase and step over: the same cells as
that many blanks) may follow. The model itself measures as ``console_ui``
does (a selector U+FE0F widens a symbol to two cells, two regional
indicators make one flag of two cells, a skin tone and a ZWJ join the
glyph before them): what it checks is that no move relies on that measure.
``Terminal(..., trust_widths=True)`` is the terminal that agrees on every
width: it lets the relative moves pass and refuses those code points.

Writing over one half of a wide glyph leaves the other half ``DAMAGED``
(terminals differ in what they show there); a correct stream repaints it.

``mismatches(term, scr, palette)`` compares the model with a ``Screen``
buffer the way a person sees it: glyph and background everywhere,
foreground and attributes where they are visible (a non-blank glyph, or a
blank with underline, reverse or strike). The second cell of a wide glyph
is compared by glyph only: a terminal paints both columns in the glyph's
colours.
"""
import re
import unicodedata

from console_ui.screen import (  # noqa: F401  (re-exported for the tests)
    BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, XTERM_256, _ANSI16_RGB,
    nearest_16, nearest_256, resolve_color,
)

#: The colours of a cell painted before any SGR set one. They never equal an
#: RGB triple, so a cell the stream painted without colours fails a check.
DEFAULT_FG = "default-fg"
DEFAULT_BG = "default-bg"
#: Glyph of a cell whose wide-glyph partner was overwritten.
DAMAGED = "\x00damaged"
#: Glyph of a cell under a sixel picture: ``(PICTURE, (data, dx, dy), None,
#: 0)``, the piece ``dx, dy`` of the picture whose sixel data is ``data``.
PICTURE = "\x00picture"
VISIBLE_ON_BLANK = UNDERLINE | REVERSE | STRIKE

_CSI = re.compile(r"\x1b\[([\x30-\x3f]*)([\x20-\x2f]*)([\x40-\x7e])")
_TEXT_STOP = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SGR_ATTR_ON = {1: BOLD, 2: DIM, 3: ITALIC, 4: UNDERLINE, 5: BLINK, 7: REVERSE, 9: STRIKE}
_SGR_ATTR_OFF = {22: BOLD | DIM, 23: ITALIC, 24: UNDERLINE, 25: BLINK, 27: REVERSE,
                 29: STRIKE}


class WireError(AssertionError):
    """The stream holds something this model does not know or forbids."""


def _emoji_text_base(o):
    """A symbol that U+FE0F widens to two cells."""
    return (0x2600 <= o <= 0x27BF or 0x2B00 <= o <= 0x2BFF
            or 0x1F000 <= o <= 0x1F6FF or 0x1F900 <= o <= 0x1F9FF)


def _width(c):
    """Cells one base code point takes; raises for those it does not model."""
    o = ord(c)
    if (0xFE00 <= o <= 0xFE0F or 0x1F1E6 <= o <= 0x1F1FF or 0x1F3FB <= o <= 0x1F3FF
            or 0xE0100 <= o <= 0xE01EF):
        raise WireError("code point U+%04X: width not modelled" % o)
    cat = unicodedata.category(c)
    if cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
        raise WireError("code point U+%04X (%s): not a glyph" % (o, cat))
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


class Terminal:
    """See the module text. ``cursor_visible`` starts False, as after the
    ``?25l`` that ``RawMode`` sends on entry."""

    def __init__(self, cols, rows, cursor_visible=False, trust_widths=False, scroll=False):
        self.cols, self.rows = cols, rows
        self.trust_widths = trust_widths
        #: A LF on the bottom margin scrolls (else it raises).
        self.scroll = scroll
        self.scrolled = 0
        #: DECSTBM margins (0-based, inclusive) and DECOM.
        self.top, self.bottom = 0, rows - 1
        self.origin = False
        #: False after text that is not ASCII (see the module text).
        self.column_sure = True
        self._ech = None                # count of the ECH just before, else None
        self.grid = [None] * (cols * rows)
        #: The hyperlink address of every cell (OSC 8), None for none.
        self.links = [None] * (cols * rows)
        #: The address of the open hyperlink, None while none is open.
        self.link = None
        self.x = self.y = 0
        self.wrap_pending = False
        self.fg, self.bg, self.at = DEFAULT_FG, DEFAULT_BG, 0
        self.last = None                # (glyph, width) of the last glyph, for REP
        self.cursor_visible = cursor_visible
        #: DECSCUSR shape last set (0-6), None while the stream set none.
        self.cursor_shape = None
        self.sync = False
        self.sync_blocks = 0
        #: Pixels of one cell, for the size of a sixel picture in cells.
        self.cell_px = (10, 20)
        #: False after a sixel picture: only a CUP may follow.
        self.cursor_known = True
        self.images = set()             # kitty image ids the terminal holds
        self.placements = {}            # kitty image id -> (x, y, cols, rows)

    # -- size -------------------------------------------------------------
    def resize(self, cols, rows):
        """A terminal resized: what still fits stays, new cells are unknown."""
        old, oc = self.grid, self.cols
        olinks = self.links
        grid = [None] * (cols * rows)
        links = [None] * (cols * rows)
        for y in range(min(rows, self.rows)):
            for x in range(min(cols, oc)):
                grid[y * cols + x] = old[y * oc + x]
                links[y * cols + x] = olinks[y * oc + x]
        self.grid, self.cols, self.rows = grid, cols, rows
        self.links = links
        self.x, self.y = min(self.x, cols - 1), min(self.y, rows - 1)
        self.wrap_pending = False
        self.top, self.bottom = 0, rows - 1     # terminals reset the margins

    def text_row(self, y):
        """Row ``y`` as plain text (unknown cells as spaces), right-stripped."""
        row = self.grid[y * self.cols:(y + 1) * self.cols]
        return "".join(" " if c is None or c[0] in ("", DAMAGED) else c[0]
                       for c in row).rstrip()

    def _scroll_up(self):
        """The region (or the screen) moves up one row; a blank row comes
        in at its bottom."""
        c = self.cols
        if self.top == 0:
            self.scrolled += 1
        g = self.grid
        g[self.top * c:(self.bottom + 1) * c] = (
            g[(self.top + 1) * c:(self.bottom + 1) * c] + [None] * c)

    def cell(self, x, y):
        return self.grid[y * self.cols + x]

    # -- input ------------------------------------------------------------
    def feed(self, s):
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c == "\x1b":
                if s.startswith("\x1b]", i):
                    j = s.find("\x1b\\", i)
                    if j < 0:
                        raise WireError("OSC %r at offset %d never ends (ST)" % (s[i:i + 12], i))
                    self._osc(s[i + 2:j])
                    i = j + 2
                    continue
                if s.startswith(("\x1bP", "\x1b_"), i):
                    j = s.find("\x1b\\", i)
                    if j < 0:
                        raise WireError("string %r at offset %d never ends" % (s[i:i + 12], i))
                    if s[i + 1] == "P":
                        self._sixel(s[i + 2:j])
                    else:
                        self._kitty(s[i + 2:j])
                    i = j + 2
                    continue
                m = _CSI.match(s, i)
                if m is None:
                    raise WireError("unknown escape %r at offset %d" % (s[i:i + 12], i))
                params, inter, final = m.groups()
                if inter == " " and final == "q":
                    (n,) = self._nums(params, m.group(0), 1, 0)
                    if not 0 <= n <= 6:
                        raise WireError("DECSCUSR %r: no such shape" % m.group(0))
                    self.cursor_shape = n
                    i = m.end()
                    continue
                if inter:
                    raise WireError("CSI with intermediate bytes %r" % m.group(0))
                self._csi(params, final, m.group(0))
                i = m.end()
            elif c == "\r":
                self._need_cursor("CR")
                self.x = 0
                self.column_sure = True
                self.wrap_pending = False
                i += 1
            elif c == "\n":
                self._need_cursor("LF")
                if self.y == self.bottom:
                    if not self.scroll:
                        raise WireError("LF on the last row would scroll the screen")
                    self._scroll_up()
                elif self.y + 1 >= self.rows:
                    raise WireError("LF on the last row would scroll the screen")
                else:
                    self.y += 1
                self.wrap_pending = False
                i += 1
            elif _TEXT_STOP.match(c):
                raise WireError("control character U+%04X at offset %d" % (ord(c), i))
            else:
                m = _TEXT_STOP.search(s, i)
                j = n if m is None else m.start()
                self._text(s[i:j])
                i = j

    def _home(self):
        self.x, self.y = 0, (self.top if self.origin else 0)
        self.wrap_pending = False
        self.cursor_known = True
        self.column_sure = True

    def _need_cursor(self, what):
        if not self.cursor_known:
            raise WireError("%s after a sixel picture: where the cursor is then differs "
                            "between terminals, only a CUP may follow" % what)

    # -- hyperlinks -------------------------------------------------------
    def _osc(self, body):
        """``OSC 8 ; params ; uri ST``: open (uri) or close (empty) a link."""
        if not body.startswith("8;"):
            raise WireError("OSC not modelled: %r" % body[:24])
        params, sep, uri = body[2:].partition(";")
        if not sep:
            raise WireError("OSC 8 without the second ';': %r" % body[:40])
        for kv in params.split(":") if params else ():
            k, eq, v = kv.partition("=")
            if not eq or not k or not v or not all(32 < ord(c) < 127 for c in kv):
                raise WireError("bad OSC 8 parameter %r" % kv)
        if not all(32 <= ord(c) <= 126 for c in uri):
            raise WireError("OSC 8 address with a byte outside 32-126: %r" % uri[:40])
        if uri:
            if self.link is not None:
                raise WireError("OSC 8 link %r opened while %r is open" % (uri, self.link))
            self.link = uri
        else:
            if self.link is None:
                raise WireError("OSC 8 closes a link while none is open")
            self.link = None

    # -- pictures ---------------------------------------------------------
    def _sixel(self, body):
        """``DCS <params> q "1;1;<width>;<height> <data> ST``."""
        self._need_cursor("a sixel picture")
        m = re.match(r'[0-9;]*q"\d+;\d+;(\d+);(\d+)', body)
        if m is None:
            raise WireError("sixel without raster attributes: size not modelled (%r)"
                            % body[:24])
        pw, ph = self.cell_px
        c = -(-int(m.group(1)) // pw)
        r = -(-int(m.group(2)) // ph)
        if self.wrap_pending:
            raise WireError("sixel picture at the right margin")
        if c < 1 or r < 1 or self.x + c > self.cols or self.y + r > self.rows:
            raise WireError("sixel picture of %dx%d cells at (%d,%d) leaves the %dx%d screen"
                            % (c, r, self.x, self.y, self.cols, self.rows))
        y0 = self.y
        for dy in range(r):
            self.y = y0 + dy
            self._damage(self.x, self.x + c)
            row = self.y * self.cols + self.x
            for dx in range(c):
                self.grid[row + dx] = (PICTURE, (body, dx, dy), None, 0)
                self.links[row + dx] = None
        self.y = y0
        self.cursor_known = False

    def _kitty(self, body):
        """``APC G <key=value,...> ; <payload> ST``."""
        if not body.startswith("G"):
            raise WireError("unknown APC string %r" % body[:24])
        control = body[1:].split(";", 1)[0]
        try:
            keys = dict(kv.split("=", 1) for kv in control.split(",") if kv)
        except ValueError:
            raise WireError("bad kitty graphics command %r" % control)
        action = keys.get("a")
        if action is None and set(keys) == {"m"}:
            return                                  # a further chunk of an upload
        gid = int(keys.get("i", "0"))
        if gid < 1:
            raise WireError("kitty graphics command without an image id: %r" % control)
        if action == "t":
            self.images.add(gid)
        elif action == "p":
            self._need_cursor("a kitty placement")
            if gid not in self.images:
                raise WireError("kitty placement of image %d, which was never sent" % gid)
            if gid in self.placements:
                raise WireError("kitty image %d placed twice" % gid)
            if keys.get("C") != "1":
                raise WireError("kitty placement without C=1 moves the cursor: %r" % control)
            c, r = int(keys.get("c", "0")), int(keys.get("r", "0"))
            if c < 1 or r < 1 or self.x + c > self.cols or self.y + r > self.rows:
                raise WireError("kitty placement of %dx%d cells at (%d,%d) leaves the screen"
                                % (c, r, self.x, self.y))
            self.placements[gid] = (self.x, self.y, c, r)
        elif action == "d" and keys.get("d") in ("i", "I"):
            self.placements.pop(gid, None)
            if keys["d"] == "I":
                self.images.discard(gid)
        else:
            raise WireError("kitty graphics command not modelled: %r" % control)

    def _need_column(self, seq):
        if not self.column_sure:
            raise WireError("%r after text that is not ASCII: terminals do not all agree "
                            "how many columns it took, only CUP, CHA or CR may follow"
                            % seq)

    def _text(self, run):
        self._need_cursor("text")
        self._ech = None
        loose = not self.trust_widths
        if loose and not run.isascii():
            self.column_sure = False
        out = []                        # [glyph, width] per cluster
        zwj = ri = False
        for c in run:
            o = ord(c)
            if loose and (o == 0x200D or zwj or o == 0xFE0F or 0x1F3FB <= o <= 0x1F3FF):
                # joins the glyph before it, as console_ui.screen.segments has it
                if not out:
                    raise WireError("U+%04X with no glyph before it in the same run" % o)
                last = out[-1]
                last[0] += c
                if o == 0xFE0F and last[1] == 1 and _emoji_text_base(ord(last[0][0])):
                    last[1] = 2
                zwj = o == 0x200D
                continue
            if loose and 0x1F1E6 <= o <= 0x1F1FF:
                if ri:
                    out[-1][0] += c
                else:
                    out.append([c, 2])
                ri = not ri
                continue
            ri = False
            if unicodedata.category(c) in ("Mn", "Me") and not 0xFE00 <= o <= 0xFE0F:
                if not out:
                    raise WireError("combining mark U+%04X with no glyph before it in "
                                    "the same run" % o)
                out[-1][0] += c
                continue
            out.append([c, _width(c)])
        for glyph, w in out:
            self._put(glyph, w)

    def _damage(self, a, b):
        """Cells ``a <= x < b`` of the cursor row are about to change: a
        wide glyph cut in half there loses its other half."""
        row = self.y * self.cols
        g = self.grid
        if a > 0 and g[row + a] is not None and g[row + a][0] == "" and a - 1 >= 0:
            g[row + a - 1] = (DAMAGED, None, None, 0)
            self.links[row + a - 1] = None
        if b < self.cols and g[row + b] is not None and g[row + b][0] == "":
            first = g[row + b - 1]
            if first is not None and first[0] not in ("", DAMAGED):
                g[row + b] = (DAMAGED, None, None, 0)
                self.links[row + b] = None

    def _put(self, glyph, w):
        if self.wrap_pending:
            raise WireError("glyph %r written at the right margin: relies on autowrap" % glyph)
        x = self.x
        if x + w > self.cols:
            raise WireError("wide glyph %r at the last column straddles the edge" % glyph)
        self._damage(x, x + w)
        i = self.y * self.cols + x
        cell = (glyph, self.fg, self.bg, self.at)
        self.grid[i] = cell
        self.links[i] = self.link
        if w == 2:
            self.grid[i + 1] = ("", self.fg, self.bg, self.at)
            self.links[i + 1] = self.link
        self.last = (glyph, w)
        if x + w >= self.cols:
            self.x = self.cols - 1
            self.wrap_pending = True
        else:
            self.x = x + w

    def _erase(self, a, b):
        if self.link is not None:
            raise WireError("erase while the link %r is open: terminals differ in "
                            "whether the erased cells take it" % self.link)
        self._damage(a, b)
        row = self.y * self.cols
        blank = (" ", self.fg, self.bg, 0)
        for x in range(a, b):
            self.grid[row + x] = blank
            self.links[row + x] = None

    @staticmethod
    def _nums(params, seq, count, default):
        if not params:
            return [default] * count
        parts = params.split(";")
        if len(parts) > count:
            raise WireError("too many parameters in %r" % seq)
        out = []
        for p in parts + [""] * (count - len(parts)):
            if p and not p.isdigit():
                raise WireError("bad parameter in %r" % seq)
            out.append(int(p) if p else default)
        return out

    def _csi(self, params, final, seq):
        ech, self._ech = self._ech, None
        if final == "m":
            self._sgr(params, seq)
            return
        if final in "CDGdXKb":
            self._need_cursor(repr(seq))
        if params.startswith("?"):
            if final not in "hl":
                raise WireError("unknown private sequence %r" % seq)
            mode = params[1:]
            on = final == "h"
            if mode == "25":
                self.cursor_visible = on
            elif mode == "6":
                self.origin = on
                self._home()
            elif mode == "2026":
                if on == self.sync:
                    raise WireError("%r while synchronized output is %s"
                                    % (seq, "on" if self.sync else "off"))
                self.sync = on
                if not on:
                    self.sync_blocks += 1
            else:
                raise WireError("unknown private mode %r" % seq)
            return
        if final == "r":
            top, bottom = self._nums(params, seq, 2, 0)
            top = top or 1
            bottom = bottom or self.rows
            if not 1 <= top < bottom <= self.rows:
                raise WireError("DECSTBM %r: not a region of the %d rows" % (seq, self.rows))
            self.top, self.bottom = top - 1, bottom - 1
            self._home()
            return
        if final == "J":
            (p,) = self._nums(params, seq, 1, 0)
            if p != 0:
                raise WireError("ED %r: only 0 (to the end) is modelled" % seq)
            self._erase(self.x, self.cols)
            blank = (" ", self.fg, self.bg, 0)
            for k in range((self.y + 1) * self.cols, self.rows * self.cols):
                self.grid[k] = blank
            return
        if final == "H":
            row, col = self._nums(params, seq, 2, 1)
            if self.origin:
                if not (1 <= row <= self.bottom - self.top + 1 and 1 <= col <= self.cols):
                    raise WireError("CUP %r outside the %d-row region" % (
                        seq, self.bottom - self.top + 1))
                row += self.top
            elif not (1 <= row <= self.rows and 1 <= col <= self.cols):
                raise WireError("CUP %r off the %dx%d screen" % (seq, self.cols, self.rows))
            self.x, self.y = col - 1, row - 1
            self.wrap_pending = False
            self.cursor_known = True
            self.column_sure = True
        elif final in "CD":
            (n,) = self._nums(params, seq, 1, 1)
            if n < 1:
                raise WireError("%r: a count of 0" % seq)
            if not (final == "C" and ech == n):
                self._need_column(seq)
            if self.wrap_pending:
                raise WireError("%r at the right margin: terminals disagree" % seq)
            x = self.x + n if final == "C" else self.x - n
            if not 0 <= x < self.cols:
                raise WireError("%r moves the cursor off the screen (x %d)" % (seq, x))
            self.x = x
        elif final == "G":
            (col,) = self._nums(params, seq, 1, 1)
            if not 1 <= col <= self.cols:
                raise WireError("CHA %r off the screen" % seq)
            self.x = col - 1
            self.wrap_pending = False
            self.column_sure = True
        elif final == "d":
            self._need_column(seq)
            (row,) = self._nums(params, seq, 1, 1)
            if self.origin:
                if not 1 <= row <= self.bottom - self.top + 1:
                    raise WireError("VPA %r outside the region" % seq)
                row += self.top
            elif not 1 <= row <= self.rows:
                raise WireError("VPA %r off the screen" % seq)
            self.y = row - 1
            self.wrap_pending = False
        elif final == "X":
            (n,) = self._nums(params, seq, 1, 1)
            if n < 1:
                raise WireError("%r: a count of 0" % seq)
            if self.wrap_pending:
                raise WireError("%r at the right margin: terminals disagree" % seq)
            self._erase(self.x, min(self.cols, self.x + n))
            self._ech = n
        elif final == "K":
            (p,) = self._nums(params, seq, 1, 0)
            if self.wrap_pending:
                raise WireError("%r at the right margin: terminals disagree" % seq)
            if p == 0:
                self._erase(self.x, self.cols)
            elif p == 1:
                self._erase(0, self.x + 1)
            elif p == 2:
                self._erase(0, self.cols)
            else:
                raise WireError("EL %r: unknown mode" % seq)
        elif final == "b":
            (n,) = self._nums(params, seq, 1, 1)
            if self.last is None:
                raise WireError("REP %r with no glyph before it" % seq)
            glyph, w = self.last
            if w != 1:
                raise WireError("REP %r of a wide glyph" % seq)
            for _ in range(n):
                self._put(glyph, 1)
        else:
            raise WireError("unknown CSI sequence %r" % seq)

    def _sgr(self, params, seq):
        if not params:
            ps = [0]
        else:
            if ":" in params or "?" in params:
                raise WireError("SGR form not modelled: %r" % seq)
            ps = [int(p) if p else 0 for p in params.split(";")]
        i = 0
        while i < len(ps):
            p = ps[i]
            if p == 0:
                self.fg, self.bg, self.at = DEFAULT_FG, DEFAULT_BG, 0
            elif p in _SGR_ATTR_ON:
                self.at |= _SGR_ATTR_ON[p]
            elif p in _SGR_ATTR_OFF:
                self.at &= ~_SGR_ATTR_OFF[p]
            elif p == 39:
                self.fg = DEFAULT_FG
            elif p == 49:
                self.bg = DEFAULT_BG
            elif p in (38, 48):
                kind = ps[i + 1] if i + 1 < len(ps) else None
                if kind == 2:
                    rgb = tuple(ps[i + 2:i + 5])
                    if len(rgb) != 3 or not all(0 <= v <= 255 for v in rgb):
                        raise WireError("bad truecolor SGR %r" % seq)
                    i += 4
                elif kind == 5:
                    if i + 2 >= len(ps) or not 0 <= ps[i + 2] <= 255:
                        raise WireError("bad 256-colour SGR %r" % seq)
                    rgb = XTERM_256[ps[i + 2]]
                    i += 2
                else:
                    raise WireError("bad extended colour SGR %r" % seq)
                if p == 38:
                    self.fg = rgb
                else:
                    self.bg = rgb
            elif 30 <= p <= 37:
                self.fg = _ANSI16_RGB[p - 30]
            elif 90 <= p <= 97:
                self.fg = _ANSI16_RGB[p - 90 + 8]
            elif 40 <= p <= 47:
                self.bg = _ANSI16_RGB[p - 40]
            elif 100 <= p <= 107:
                self.bg = _ANSI16_RGB[p - 100 + 8]
            else:
                raise WireError("unknown SGR parameter %d in %r" % (p, seq))
            i += 1


# --------------------------------------------------------------------------- #
def painted(stream, cols, rows):
    """How many cells ``stream`` paints on a ``cols`` x ``rows`` terminal:
    written or erased, each cell once."""
    term = Terminal(cols, rows)
    term.feed(stream)
    return sum(1 for cell in term.grid if cell is not None)


def link_spans(term):
    """The hyperlinks ``term`` shows: row -> ``[(x0, x1, url), ...]`` (end
    exclusive), runs of neighbouring cells with the same address."""
    out = {}
    cols, links = term.cols, term.links
    for y in range(term.rows):
        row = links[y * cols:(y + 1) * cols]
        spans = []
        x = 0
        while x < cols:
            url = row[x]
            if url is None:
                x += 1
                continue
            s = x
            while x < cols and row[x] == url:
                x += 1
            spans.append((s, x, url))
        if spans:
            out[y] = spans
    return out


def quantiser(mode):
    """RGB the terminal shows for a colour role in ``mode``."""
    if mode == "256":
        return lambda palette, role: XTERM_256[nearest_256(resolve_color(palette, role))]
    if mode == "16":
        return lambda palette, role: _ANSI16_RGB[nearest_16(resolve_color(palette, role))]
    return resolve_color


def cell_mismatch(got, ch, fg_rgb, bg_rgb, at):
    """Why the model cell ``got`` does not show buffer cell (ch, fg, bg, at),
    or None when it does."""
    if got is None:
        return "never painted"
    g, tfg, tbg, tat = got
    if g != ch:
        return "glyph %r, buffer %r" % (g, ch)
    if ch == "":
        return None
    if tbg != bg_rgb:
        return "bg %r, buffer %r" % (tbg, bg_rgb)
    if ch != " " or (at | tat) & VISIBLE_ON_BLANK:
        if tfg != fg_rgb:
            return "fg %r, buffer %r (glyph %r)" % (tfg, fg_rgb, ch)
        if tat != at:
            return "attributes %d, buffer %d (glyph %r)" % (tat, at, ch)
    return None


def mismatches(term, scr, palette, cells=None, limit=5, sixels=()):
    """Up to ``limit`` ``(x, y, reason)`` where ``term`` does not show the
    buffer of ``scr`` (all cells, or the indexes in ``cells``).

    ``sixels``: ``(x, y, cols, rows, data)`` of every sixel picture that
    must be showing, ``data`` being what stands between ``DCS`` and ``ST``.
    Its cells must hold that picture whole (a cell written or erased after
    it was drawn does not); everywhere else a picture cell is a mismatch,
    as it does not equal the buffer."""
    if (term.cols, term.rows) != (scr.cols, scr.rows):
        return [(-1, -1, "size %dx%d, buffer %dx%d" % (term.cols, term.rows,
                                                      scr.cols, scr.rows))]
    q = quantiser(scr.color_mode or "truecolor")
    cache = {}

    def rgb(role):
        v = cache.get(role)
        if v is None:
            v = cache[role] = q(palette, role)
        return v

    out = []
    chl, fgl, bgl, atl, grid = scr.ch, scr.fg, scr.bg, scr.at, term.grid
    under = {}
    for px, py, pc, pr, data in sixels:
        for dy in range(pr):
            for dx in range(pc):
                under[(py + dy) * scr.cols + px + dx] = (PICTURE, (data, dx, dy), None, 0)
    for i in (range(len(chl)) if cells is None else cells):
        want = under.get(i)
        if want is not None:
            if grid[i] != want:
                out.append((i % scr.cols, i // scr.cols,
                            "picture cell %r is gone: %r" % (want[1][1:], grid[i] and grid[i][0])))
                if len(out) >= limit:
                    break
            continue
        why = cell_mismatch(grid[i], chl[i], rgb(fgl[i]), rgb(bgl[i]), atl[i])
        if why is not None:
            out.append((i % scr.cols, i // scr.cols, why))
            if len(out) >= limit:
                break
    return out
