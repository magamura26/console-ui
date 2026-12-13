"""
vt.py: Vt, a small model terminal, and VtView, the widget that shows one.

``Screen.render`` returns the text a terminal is sent. ``Vt`` is a terminal
to send it to: a grid of cells that applies the stream and can be read back,
so a page can show real bytes painting a real screen, at any speed, one
operation at a time.

    from demo.kit.vt import Vt, VtView, split

    vt = Vt(40, 10)
    view = VtView(2, 2, 40, 10, vt, show_cursor=True)    # a widget for the page

    out = screen.render(palette)        # any Screen: an off-screen copy, say
    vt.feed(out)                        # all of it at once, or

    for op in split(out):               # one escape sequence or one glyph
        vt.feed(op)                     # len(op.encode()) bytes went "down the line"
    vt.last                             # ['CUP 3;1', 'SGR 0;38;2;…', '"Saved"']
    vt.mismatches(screen, palette)      # [] when the terminal shows the screen

What the model holds
--------------------
``cols``, ``rows``            the size
``ch``, ``fg``, ``bg``, ``at``  flat lists, cell (x, y) at ``y * cols + x``, as a
                              ``Screen`` holds them: a glyph (a wide one is
                              followed by ``""``), two colours and the
                              attribute bits (``console_ui.BOLD`` ...). A
                              colour is ``"#rrggbb"``, or None for the
                              terminal's default. The lists are the model's
                              own and change in place: copy what must last
                              (``fx.Frame.grab(vt)`` takes a ``Vt`` too).
``cx``, ``cy``                the cursor, from 0. After a glyph in the last
                              column it stays there and ``wrap`` is True.
``cursor_on``                 DECTCEM (``?25``). False at the start, as after
                              the ``?25l`` the app sends when it takes the
                              terminal.
``sync``                      True between ``?2026h`` and ``?2026l``
``pen``                       ``(fg, bg, attributes)`` in force (the SGR state)
``unknown``                   how many sequences and control characters were
                              skipped because the model does not know them
``last``                      the last ``LAST`` (8) operations as short text;
                              glyphs written one after another are one entry
``pending``                   the unfinished sequence ``feed`` is holding

``feed(text)`` applies a piece of the stream, ``reset()`` makes the terminal
fresh, ``resize(cols, rows)`` keeps what fits, ``mismatches(scr, palette)``
compares with a screen as a person sees the two. ``split(text)`` (a function
of the module) cuts a stream into operations.

On a page
---------
Keep the ``Vt`` in the page, put a ``VtView`` of it in the content, and feed
it from the page's ``tick``: return True from a tick that fed something (the
view reads the model on every draw, it is not told) and False from one that
did not, so a finished terminal is silent. To send a stream at a baud rate,
``split`` it once and feed as many operations per tick as the budget pays
for, counting ``len(op.encode("utf-8"))`` bytes each. The stream of a frame
is ``screen.render(palette)`` of any ``Screen``; set ``wire``,
``color_mode`` and the wire switches on that instance.

Measured on one full frame at 100x30 (about 14 KiB, 3000 operations):
``feed`` of the whole frame 2 ms, ``split`` 1 ms, ``feed`` operation by
operation 5 ms in all, ``mismatches`` 0.5 ms, ``VtView.draw`` 0.3 ms.

What it understands
-------------------
Everything ``Screen.render`` sends:

    CUP  CSI row;col H        CUF  CSI n C     CUB  CSI n D
    CHA  CSI col G            VPA  CSI row d   CR, LF
    ECH  CSI n X              EL   CSI 0/1/2 K REP  CSI n b
    SGR  CSI ... m: 0 1 2 3 4 5 7 9 22 23 24 25 27 29 39 49,
         38;2;r;g;b and 48;2;r;g;b, 38;5;n and 48;5;n, 30-37 90-97 40-47 100-107
    CSI ?25 h/l (cursor), CSI ?2026 h/l (synchronized output)
    narrow glyphs, wide glyphs, and what joins a glyph: combining marks,
    ZWJ sequences, flags, skin tones, the selectors U+FE0E and U+FE0F

and BS and TAB (stops every 8 columns); BEL does nothing.

Widths are the library's (``console_ui.screen.segments``), so a glyph takes
the columns ``Screen`` gave it. An erase (ECH, EL) fills with the background
in force. A glyph or an erase over one half of a wide glyph makes the other
half a blank. The 16 basic colours and ``38;5;n`` are the RGB the emitter
meant: ``console_ui.screen.XTERM_256``, whose first 16 entries are the basic
colours (the table ``Screen.render`` quantises with, built from ``_CUBE``
and ``_ANSI16_RGB`` in ``console_ui/screen.py``).

Where it is lenient
-------------------
The tests check the emitter with a strict model that raises for anything
unusual (``tests/wire_interp.py``; the demo cannot import it). This one never
raises, whatever it is fed:

* a sequence it does not know is skipped whole and counted in ``unknown``:
  an OSC (window title), a DCS (sixel picture), an APC (kitty picture), PM,
  SOS, any other CSI (``?1049h``, ``2J``), any other escape, a control
  character other than CR, LF, BS, TAB and BEL. A string sequence ends at
  ST, BEL, CAN or SUB, or at the next escape that is not ST;
* a cursor move off the screen stops at the edge;
* a glyph after the last column wraps to the next row, a wide glyph that
  does not fit the row wraps whole, a LF on the last row scrolls the screen;
* an SGR parameter it does not know is left out (counted once);
* a count of 0 is 1; REP with no glyph before it does nothing; a REP
  repeats any glyph, a wide one too;
* a mark that arrives after another sequence (the 2.14 wire with
  ``use_rep`` sends ``X CSI 4 b`` and then the mark of the fifth X) joins
  the last glyph written, as long as the cursor has not been moved;
* a selector that would widen a glyph standing in the last column is left
  out, and so is a glyph wider than the screen.

``feed`` takes the stream in pieces of any size, cut anywhere: an unfinished
escape sequence waits for the next call (``pending`` shows it), and a
character that joins the glyph before it (a combining mark, a selector)
joins it also when it arrives later. Fed one character at a time the grid is
the same as fed whole. A glyph is in its cell as soon as its first character
has arrived; what joins it later changes that cell.
"""
import re
from collections import deque

from console_ui import BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE
from console_ui.screen import XTERM_256, nearest_16, nearest_256, resolve_color, segments
from console_ui.widgets import Widget

__all__ = ["Vt", "VtView", "split", "LAST"]

#: How many operations ``Vt.last`` keeps.
LAST = 8
#: Characters of a text entry in ``Vt.last``.
LAST_TEXT = 20

_HEX256 = tuple("#%02x%02x%02x" % rgb for rgb in XTERM_256)
_VISIBLE_ON_BLANK = UNDERLINE | REVERSE | STRIKE
_ATTR_ON = {1: BOLD, 2: DIM, 3: ITALIC, 4: UNDERLINE, 5: BLINK, 7: REVERSE, 9: STRIKE}
_ATTR_OFF = {22: BOLD | DIM, 23: ITALIC, 24: UNDERLINE, 25: BLINK, 27: REVERSE, 29: STRIKE}
_KEEP = object()                    # an SGR that leaves a colour as it is
_ZWJ = "\u200d"

# A control character: C0, DEL, C1. Text runs between two of them.
_CTL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# CSI: parameter bytes, intermediate bytes, one final byte.
_CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")
_CSI_HEAD = re.compile(r"\x1b\[[0-?]*[ -/]*")
# Any other escape: intermediate bytes and a final byte.
_ESC = re.compile(r"\x1b[ -/]*[0-~]")
_ESC_HEAD = re.compile(r"\x1b[ -/]*")
# Where a string sequence (OSC, DCS, APC, PM, SOS) ends.
_STRING_END = re.compile(r"[\x07\x18\x1a]|\x1b(.)?", re.S)
_STRINGS = {"P": "DCS", "]": "OSC", "_": "APC", "^": "PM", "X": "SOS"}
_CSI_NAMES = {"H": "CUP", "C": "CUF", "D": "CUB", "G": "CHA", "d": "VPA", "X": "ECH",
              "K": "EL", "b": "REP", "m": "SGR"}
_SGR_PLANS_MAX = 4096


def _string_end(text, start):
    """Where the string sequence whose body starts at ``start`` ends: the
    index after its terminator, -1 when the text ends first, -2 when it ends
    on an ESC that may be the first half of ST."""
    m = _STRING_END.search(text, start)
    if m is None:
        return -1
    if text[m.start()] != "\x1b":
        return m.end()                      # BEL, CAN, SUB
    follow = m.group(1)
    if follow is None:
        return -2
    if follow == "\\":
        return m.end()                      # ST
    return m.start()                        # another escape begins: the string is over


def _pieces(text):
    """Cut ``text`` into ``(kind, piece, match)``: ``"text"`` (a run with no
    control character), ``"csi"`` (with its match), ``"string"``, ``"esc"``,
    ``"ctl"`` (one control character), ``"bad"`` (the head of a sequence
    that does not go on as one) and ``"part"`` (an unfinished sequence, at
    the end). The pieces joined are ``text``."""
    i, n = 0, len(text)
    search = _CTL.search
    while i < n:
        m = search(text, i)
        if m is None:
            yield "text", text[i:], None
            return
        j = m.start()
        if j > i:
            yield "text", text[i:j], None
        if text[j] != "\x1b":
            yield "ctl", text[j], None
            i = j + 1
            continue
        m = _CSI.match(text, j)
        if m is not None:
            yield "csi", m.group(0), m
            i = m.end()
            continue
        follow = text[j + 1:j + 2]
        if follow == "[":
            e = _CSI_HEAD.match(text, j).end()
        elif follow in _STRINGS:
            e = _string_end(text, j + 2)
            if e < 0:
                yield "part", text[j:], None
                return
            yield "string", text[j:e], None
            i = e
            continue
        else:
            m = _ESC.match(text, j)
            if m is not None:
                yield "esc", m.group(0), None
                i = m.end()
                continue
            e = _ESC_HEAD.match(text, j).end()
        if e >= n:
            yield "part", text[j:], None    # may still become a sequence
            return
        yield "bad", text[j:e], None        # the next character is not part of it
        i = e


def split(text):
    """Cut a stream into operations, in order: each piece is one escape
    sequence, one control character, or one glyph of text with everything
    that joins it. ``"".join(split(text)) == text``, and feeding the pieces
    one by one gives the grid that feeding ``text`` gives. A sequence the
    text ends inside is the last piece."""
    out = []
    add = out.append
    for kind, piece, _m in _pieces(text):
        if kind != "text":
            add(piece)
        elif piece.isascii():
            out.extend(piece)
        else:
            glyphs = [t for t, _w in segments(piece)]
            # a joiner with nothing before it belongs to no glyph
            out.extend(glyphs if len(piece) == sum(map(len, glyphs)) else piece)
    return out


def _sgr_plan(params):
    """``(fg, bg, keep, on, known)`` for the parameters of one SGR: the new
    colours (``_KEEP``: as it is, None: the default), the attribute bits
    that stay and the bits that are set, and whether every parameter was
    known. None when the parameters are not numbers."""
    try:
        ps = [int(p) if p else 0 for p in params.split(";")]
    except ValueError:
        return None
    fg = bg = _KEEP
    keep, on, known = -1, 0, True
    i, n = 0, len(ps)
    while i < n:
        p = ps[i]
        if p == 0:
            fg = bg = None
            keep = on = 0
        elif p in _ATTR_ON:
            on |= _ATTR_ON[p]
        elif p in _ATTR_OFF:
            keep &= ~_ATTR_OFF[p]
            on &= ~_ATTR_OFF[p]
        elif p == 39:
            fg = None
        elif p == 49:
            bg = None
        elif p == 38 or p == 48:
            color = None
            if i + 4 < n and ps[i + 1] == 2:
                rgb = ps[i + 2:i + 5]
                if max(rgb) <= 255 and min(rgb) >= 0:
                    color = "#%02x%02x%02x" % tuple(rgb)
                i += 4
            elif i + 2 < n and ps[i + 1] == 5:
                if 0 <= ps[i + 2] <= 255:
                    color = _HEX256[ps[i + 2]]
                i += 2
            else:
                return fg, bg, keep, on, False      # what follows cannot be read
            if color is None:
                known = False
            elif p == 38:
                fg = color
            else:
                bg = color
        elif 30 <= p <= 37:
            fg = _HEX256[p - 30]
        elif 90 <= p <= 97:
            fg = _HEX256[p - 82]
        elif 40 <= p <= 47:
            bg = _HEX256[p - 40]
        elif 100 <= p <= 107:
            bg = _HEX256[p - 92]
        else:
            known = False
        i += 1
    return fg, bg, keep, on, known


class Vt:
    """A terminal of ``cols`` x ``rows`` cells; see the module text."""

    def __init__(self, cols, rows):
        self.cols, self.rows = max(1, int(cols)), max(1, int(rows))
        self._plans = {}
        self.reset()

    # ---- state ---------------------------------------------------------------
    def reset(self):
        """A fresh terminal of the same size: blank cells in the default
        colours, the cursor at the top left and hidden, no colours in force,
        nothing pending, ``unknown`` 0, ``last`` empty."""
        n = self.cols * self.rows
        self.ch = [" "] * n
        self.fg = [None] * n
        self.bg = [None] * n
        self.at = [0] * n
        self.cx = self.cy = 0
        self.wrap = False
        self.cursor_on = False
        self.sync = False
        self.unknown = 0
        self.pen = (None, None, 0)          # fg, bg, attributes in force
        self._rest = ""                     # an unfinished escape sequence
        self._skip = None                   # inside a string sequence: its name
        self._tail = None                   # (cell index or None, text, width) of the last glyph
        self._rep = None                    # (text, width) of the last glyph, for REP
        self._last = deque(maxlen=LAST)

    def resize(self, cols, rows):
        """Another size: what still fits stays where it is, new cells are
        blank, the cursor is kept inside."""
        cols, rows = max(1, int(cols)), max(1, int(rows))
        if (cols, rows) == (self.cols, self.rows):
            return
        oc = self.cols
        keep_w, keep_h = min(cols, oc), min(rows, self.rows)
        new = []
        for old, blank in ((self.ch, " "), (self.fg, None), (self.bg, None), (self.at, 0)):
            lst = []
            pad = [blank] * (cols - keep_w)
            for y in range(keep_h):
                lst.extend(old[y * oc:y * oc + keep_w])
                lst.extend(pad)
            lst.extend([blank] * (cols * (rows - keep_h)))
            new.append(lst)
        ch = new[0]
        for y in range(keep_h):             # a wide glyph cut by the new edge
            i = y * cols + keep_w - 1
            if ch[i] and ch[i] != " " and segments(ch[i])[0][1] == 2:
                ch[i] = " "
        self.ch, self.fg, self.bg, self.at = new
        self.cols, self.rows = cols, rows
        self.cx, self.cy = min(self.cx, cols - 1), min(self.cy, rows - 1)
        self.wrap = False
        self._tail = None

    @property
    def pending(self):
        """The unfinished escape sequence ``feed`` is holding ("" for none);
        while a string sequence is being skipped, its name (``"OSC"``)."""
        return self._skip or self._rest

    @property
    def last(self):
        """The last operations as short text, oldest first: ``"CUP 12;40"``,
        ``"ECH 9"``, ``"SGR 0;38;2;1;2;3"``, ``"CR"``, ``"cursor on"``,
        ``"sync off"``, ``'"Saved"'`` for glyphs (one entry for a stretch of
        them, its last ``LAST_TEXT`` columns), ``"? OSC"`` for what was
        skipped."""
        out = []
        for name, arg in self._last:
            if name == "text":
                shown = arg if len(arg) <= LAST_TEXT else "…" + arg[1 - LAST_TEXT:]
                out.append('"%s"' % shown)
            else:
                out.append(name + " " + arg if arg else name)
        return out

    def _wrote(self, text):
        last = self._last
        if last and last[-1][0] == "text":
            text = last[-1][1] + text
            last[-1] = ("text", text if len(text) <= 4 * LAST_TEXT else text[-2 * LAST_TEXT:])
        else:
            last.append(("text", text))

    def _unknown(self, what):
        self.unknown += 1
        self._last.append(("?", what))

    # ---- input ---------------------------------------------------------------
    def feed(self, text):
        """Apply a piece of the stream. It may end anywhere: see the module
        text."""
        if not text:
            return
        if self._rest:
            text, self._rest = self._rest + text, ""
        if self._skip is not None:
            e = _string_end(text, 0)
            if e < 0:
                if e == -2:
                    self._rest = "\x1b"
                return
            self._unknown(self._skip)
            self._skip = None
            text = text[e:]
        for kind, piece, m in _pieces(text):
            if kind == "text":
                self._text(piece)
            elif kind == "csi":
                self._csi(m.group(1), m.group(2), m.group(3))
            elif kind == "ctl":
                self._control(piece)
            elif kind == "part":
                follow = piece[1:2]
                if follow in _STRINGS:
                    # the body is not kept: it is skipped as it comes
                    self._skip = _STRINGS[follow]
                    self._rest = "\x1b" if _string_end(piece, 2) == -2 else ""
                else:
                    self._rest = piece
            elif kind == "string":
                self._unknown(_STRINGS[piece[1]])
            elif kind == "esc":
                self._unknown("ESC " + piece[1:])
            else:
                self._unknown("CSI" if piece[1:2] == "[" else "ESC")

    def _control(self, c):
        if c == "\r":
            self.cx, self.wrap, self._tail = 0, False, None
            self._last.append(("CR", ""))
        elif c == "\n":
            self.wrap, self._tail = False, None
            self._down()
            self._last.append(("LF", ""))
        elif c == "\b":
            self.cx, self.wrap, self._tail = max(0, self.cx - 1), False, None
            self._last.append(("BS", ""))
        elif c == "\t":
            self.cx = min(self.cols - 1, (self.cx // 8 + 1) * 8)
            self.wrap, self._tail = False, None
            self._last.append(("TAB", ""))
        elif c != "\x07":
            self._unknown("U+%04X" % ord(c))

    def _down(self):
        """The cursor one row down; on the last row the screen scrolls."""
        if self.cy + 1 < self.rows:
            self.cy += 1
            return
        cols = self.cols
        fg, bg, _at = self.pen
        for lst, blank in ((self.ch, " "), (self.fg, fg), (self.bg, bg), (self.at, 0)):
            del lst[:cols]
            lst.extend([blank] * cols)
        self._tail = None

    # ---- text ----------------------------------------------------------------
    def _text(self, run):
        tail = self._tail
        if run.isascii() and not (tail is not None and tail[1].endswith(_ZWJ)):
            self._ascii(run)
        else:
            if tail is None:
                clusters = segments(run)
            else:
                # the head of the run may join the glyph before it
                clusters = segments(tail[1] + run)
                for c in clusters[0][0][len(tail[1]):]:
                    self._char(c)
                del clusters[0]
            put, char = self._put, self._char
            for text, w in clusters:
                if len(text) > 1:
                    for c in text:      # as a terminal gets it: the base, then what joins
                        char(c)
                elif w:
                    put(text, w)
                else:
                    self._tail = (None, text, 0)
        self._wrote(run)

    def _ascii(self, run):
        """A run of ASCII: one cell a character, written row by row."""
        cols = self.cols
        fg, bg, at = self.pen
        n = len(run)
        k = 0
        ch = self.ch
        while k < n:
            if self.wrap:
                self.wrap, self.cx = False, 0
                self._down()
            x = self.cx
            m = min(cols - x, n - k)
            i = self.cy * cols + x
            e = i + m
            if ch[i] == "" and x:
                ch[i - 1] = " "
            if x + m < cols and ch[e] == "":
                ch[e] = " "
            ch[i:e] = run[k:k + m]
            self.fg[i:e] = [fg] * m
            self.bg[i:e] = [bg] * m
            self.at[i:e] = [at] * m
            k += m
            if x + m >= cols:
                self.cx, self.wrap = cols - 1, True
            else:
                self.cx = x + m
        self._tail = (e - 1, run[-1], 1)
        self._rep = (run[-1], 1)

    def _put(self, text, w):
        """One glyph of ``w`` columns at the cursor, in the colours in force."""
        cols = self.cols
        if w > cols:
            return
        if self.wrap or self.cx + w > cols:
            self.wrap, self.cx = False, 0
            self._down()
        x = self.cx
        i = self.cy * cols + x
        ch = self.ch
        if ch[i] == "" and x:
            ch[i - 1] = " "
        if x + w < cols and ch[i + w] == "":
            ch[i + w] = " "
        fg, bg, at = self.pen
        ch[i], self.fg[i], self.bg[i], self.at[i] = text, fg, bg, at
        if w == 2:
            j = i + 1
            ch[j], self.fg[j], self.bg[j], self.at[j] = "", fg, bg, at
        self._tail = (i, text, w)
        self._rep = (text, w)
        if x + w >= cols:
            self.cx, self.wrap = cols - 1, True
        else:
            self.cx = x + w

    def _char(self, c):
        """One code point: it joins the glyph before it, or starts one."""
        tail = self._tail
        if tail is not None:
            got = segments(tail[1] + c)
            if len(got) == 1:
                self._join(got[0][0], got[0][1])
                return
        got = segments(c)
        if not got:
            return                      # a joiner or a selector with nothing before it
        text, w = got[0]
        if w:
            self._put(text, w)
        else:
            self._tail = (None, text, 0)    # a mark with nothing before it: no cell

    def _join(self, text, w):
        """The last glyph grew to ``text``, ``w`` columns wide."""
        i, _old, w0 = self._tail
        if i is None:
            self._tail = (None, text, w0)
            return
        cols = self.cols
        ch = self.ch
        x = i % cols
        if w == 2 and w0 == 1:
            # U+FE0F made it wide: it takes the next cell too
            if x + 2 > cols:
                return                  # in the last column it cannot: left out
            j = i + 1
            if x + 2 < cols and ch[j + 1] == "":
                ch[j + 1] = " "
            ch[j], self.fg[j], self.bg[j], self.at[j] = "", self.fg[i], self.bg[i], self.at[i]
            if x + 2 >= cols:
                self.cx, self.wrap = cols - 1, True
            else:
                self.cx, self.wrap = x + 2, False
            w0 = 2
        elif w == 1 and w0 == 2:
            # U+FE0E made it narrow: its second cell is free again
            ch[i + 1] = " "
            self.cx, self.wrap = x + 1, False
            w0 = 1
        ch[i] = text
        self._tail = (i, text, w0)
        self._rep = (text, w0)

    # ---- sequences -----------------------------------------------------------
    def _csi(self, params, inter, final):
        if inter:
            self._unknown("CSI " + params + inter + final)
            return
        if final == "m":
            self._sgr(params)
            return
        if params[:1] == "?":
            self._mode(params, final)
            return
        name = _CSI_NAMES.get(final)
        if name is None:
            self._unknown("CSI " + params + final)
            return
        try:
            nums = [int(p) if p else 0 for p in params.split(";")] if params else []
        except ValueError:
            self._unknown("CSI " + params + final)
            return
        first = nums[0] if nums else 0
        cols = self.cols
        if final == "H":
            row = first or 1
            col = (nums[1] if len(nums) > 1 else 0) or 1
            self.cx, self.cy = min(cols, col) - 1, min(self.rows, row) - 1
            self.wrap, self._tail = False, None
            self._last.append((name, "%d;%d" % (row, col)))
            return
        n = first or 1
        if final == "C":
            self.cx = min(cols - 1, self.cx + n)
            self.wrap, self._tail = False, None
        elif final == "D":
            self.cx = max(0, self.cx - n)
            self.wrap, self._tail = False, None
        elif final == "G":
            self.cx = min(cols, n) - 1
            self.wrap, self._tail = False, None
        elif final == "d":
            self.cy = min(self.rows, n) - 1
            self.wrap, self._tail = False, None
        elif final == "X":
            self._erase(self.cx, min(cols, self.cx + n))
        elif final == "K":
            n = first
            if n == 0:
                self._erase(self.cx, cols)
            elif n == 1:
                self._erase(0, self.cx + 1)
            elif n == 2:
                self._erase(0, cols)
            else:
                self._unknown("CSI " + params + final)
                return
        else:                               # "b": the last glyph again
            rep = self._rep
            if rep is not None:
                text, w = rep
                count = min(n, cols * self.rows)
                if w == 1 and len(text) == 1 and text.isascii():
                    self._ascii(text * count)
                else:
                    for _ in range(count):
                        self._put(text, w)
        self._last.append((name, "%d" % n))

    def _erase(self, a, b):
        """Blanks in columns ``a <= x < b`` of the cursor's row, in the
        background in force."""
        cols = self.cols
        row = self.cy * cols
        i, e = row + a, row + b
        ch = self.ch
        if a and ch[i] == "":
            ch[i - 1] = " "
        if b < cols and ch[e] == "":
            ch[e] = " "
        fg, bg, _at = self.pen
        m = e - i
        ch[i:e] = [" "] * m
        self.fg[i:e] = [fg] * m
        self.bg[i:e] = [bg] * m
        self.at[i:e] = [0] * m
        self._tail = None

    def _mode(self, params, final):
        if final not in "hl":
            self._unknown("CSI " + params + final)
            return
        on = final == "h"
        for mode in params[1:].split(";"):
            if mode == "25":
                self.cursor_on = on
                self._last.append(("cursor on" if on else "cursor off", ""))
            elif mode == "2026":
                self.sync = on
                self._last.append(("sync on" if on else "sync off", ""))
            else:
                self._unknown("CSI ?" + mode + final)

    def _sgr(self, params):
        plans = self._plans
        plan = plans.get(params)
        if plan is None:
            if len(plans) >= _SGR_PLANS_MAX:
                plans.clear()
            plan = plans[params] = _sgr_plan(params) or ()
        if not plan:
            self._unknown("SGR " + params)
            return
        fg, bg, keep, on, known = plan
        pfg, pbg, pat = self.pen
        self.pen = (pfg if fg is _KEEP else fg, pbg if bg is _KEEP else bg, (pat & keep) | on)
        if known:
            self._last.append(("SGR", params or "0"))
        else:
            self._unknown("SGR " + params)

    # ---- comparing -----------------------------------------------------------
    def mismatches(self, scr, palette, limit=5, color_mode=None):
        """Up to ``limit`` ``(x, y, reason)`` where this terminal does not
        show the cells of ``scr`` (a ``Screen``, or anything with its lists:
        an ``fx.Frame``) as a person sees them: glyph and background
        everywhere, foreground and attributes where they are visible (a
        glyph that is not a blank, or a blank with underline, reverse or
        strike). The second cell of a wide glyph is compared by glyph only.
        An empty list: the terminal shows the screen.

        The colours of ``scr`` are resolved through ``palette`` and brought
        to what the terminal can show in ``color_mode`` (``"truecolor"``,
        ``"256"`` or ``"16"``; None takes ``scr.color_mode``)."""
        if (self.cols, self.rows) != (scr.cols, scr.rows):
            return [(-1, -1, "size %dx%d, buffer %dx%d" % (self.cols, self.rows,
                                                          scr.cols, scr.rows))]
        mode = color_mode or getattr(scr, "color_mode", None) or "truecolor"
        seen = {}

        def shown(color):
            got = seen.get(color)
            if got is None:
                rgb = resolve_color(palette, color)
                if mode == "256":
                    got = _HEX256[nearest_256(rgb)]
                elif mode == "16":
                    got = _HEX256[nearest_16(rgb)]
                else:
                    got = "#%02x%02x%02x" % rgb
                seen[color] = got
            return got

        out = []
        cols = self.cols
        ch, fg, bg, at = self.ch, self.fg, self.bg, self.at
        sch, sfg, sbg, sat = scr.ch, scr.fg, scr.bg, scr.at
        for i in range(len(ch)):
            want = sch[i]
            if ch[i] != want:
                why = "glyph %r, buffer %r" % (ch[i], want)
            elif want == "":
                continue
            elif bg[i] != shown(sbg[i]):
                why = "bg %r, buffer %r" % (bg[i], shown(sbg[i]))
            elif want == " " and not (at[i] | sat[i]) & _VISIBLE_ON_BLANK:
                continue
            elif fg[i] != shown(sfg[i]):
                why = "fg %r, buffer %r (glyph %r)" % (fg[i], shown(sfg[i]), want)
            elif at[i] != sat[i]:
                why = "attributes %d, buffer %d (glyph %r)" % (at[i], sat[i], want)
            else:
                continue
            out.append((i % cols, i // cols, why))
            if len(out) >= limit:
                break
        return out


class VtView(Widget):
    """A ``Vt`` on the page, one cell per cell from the top left of its
    rect. Not focusable.

    ``vt``           the terminal shown; one of the rect's size when none is
                     given. Feed it and ask the app for a frame (return True
                     from the page's ``tick``): the view reads it on every
                     draw
    ``show_cursor``  True: the cursor's cell in reverse; ``"auto"``: while
                     the stream has the cursor on (``vt.cursor_on``); False
    ``fg``, ``bg``   what the terminal's default colours are drawn as

    A terminal larger than the rect is cut at the right and at the bottom;
    around a smaller one the rect is blank in ``bg``.
    """

    kind = "vtview"
    stretch = "both"

    def __init__(self, x, y, w, h, vt=None, show_cursor=False, fg="text", bg="winBg"):
        super().__init__(x, y, w, h, focusable=False)
        self.vt = Vt(w, h) if vt is None else vt
        self.show_cursor = show_cursor
        self.fg, self.bg = fg, bg

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        vt = self.vt
        cols, rows = vt.cols, vt.rows
        fgs, bgs = vt.fg, vt.bg
        if None in fgs:
            ink = self.fg
            fgs = [c or ink for c in fgs]
        if None in bgs:
            ground = self.bg
            bgs = [c or ground for c in bgs]
        with scr.clip(x, y, w, h):
            if cols < w or rows < h:
                scr.fill(x, y, w, h, " ", self.fg, self.bg, 0)
            scr.blit(x, y, cols, rows, vt.ch, fgs, bgs, vt.at)
            show = self.show_cursor
            if show == "auto":
                show = vt.cursor_on
            if show:
                i = vt.cy * cols + vt.cx
                cx = vt.cx
                if vt.ch[i] == "" and cx:   # on the second cell of a wide glyph
                    i, cx = i - 1, cx - 1
                scr.put(x + cx, y + vt.cy, vt.ch[i] or " ", fgs[i], bgs[i], vt.at[i] ^ REVERSE)
