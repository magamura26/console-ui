"""
markup.py — styled text as spans: inline colour tags and ANSI escapes.

A *span* is ``(text, fg, bg, at)``. ``fg`` and ``bg`` are a theme role name,
a ``#rgb`` / ``#rrggbb`` literal, or None for "whatever the caller draws
with"; ``at`` is a set of ``screen`` attribute bits. ``Screen.text_spans``
draws a list of them; ``Label(markup=True)`` and ``TextView(markup=...)``
build them from their text. No widgets and no screen are imported here.

Inline tags
-----------
``[fg]``, ``[fg:bg]`` or ``[fg:bg:flags]`` switch the style for the text
that follows::

    "[accent]Name[-]: [danger::b]missing[-]"

* a field is a theme role (``accent``, ``danger``, ``winBg2`` ...) or a hex
  colour; an empty field keeps what is set; ``-`` puts that field back to
  the default;
* flags are letters: ``b`` bold, ``d`` dim, ``i`` italic, ``u`` underline,
  ``r`` reverse, ``s`` strike;
* ``[-]`` resets everything;
* ``[[`` is a literal ``[``. ``escape()`` does that to text you do not
  control.

Anything in brackets that is not a valid tag (``[OK]``, ``list[0]``) is left
as text. A bracketed role name *is* a tag: write ``[[title]`` for the words.

Regions
-------
``[@id]`` starts a *region*, a named stretch of text, and ``[@]`` ends it::

    "see [@intro]the introduction[@] first"

The id is anything without brackets. A region ends at ``[@]``, at the next
``[@id]`` or with the text; one without text is dropped. Regions do not
change how the text looks: style it with colour tags. ``parse_regions()``
gives them as ``(id, start, end)`` character offsets into the plain text;
``parse()`` reads the tags and forgets them. ``TextView`` marks regions,
scrolls to them and reports the one activated.

Links
-----
``[link=address]`` starts a *hyperlink* and ``[/link]`` ends it::

    "see [link=https://example.com/docs]the manual[/link]"

The address is anything without brackets. A link ends at ``[/link]``, at
the next ``[link=...]`` (``[link=]`` only ends one) or with the text; one
without text is dropped. Like regions, links do not change how the text
looks. ``parse_links()`` gives them as ``(address, start, end)`` character
offsets into the plain text; ``Label(markup=True)`` and
``TextView(markup="tags")`` make them clickable in the terminal
(``Screen.link``, OSC 8).

ANSI
----
``from_ansi()`` reads SGR colour sequences (16, 256 and 24-bit colours, bold,
dim, italic, underline, reverse, strike and their resets). Every other
escape sequence and every control character is dropped, so the output of a
command can be shown without letting it drive the terminal. Tabs become
spaces up to the next multiple of eight.
"""
import re

from .screen import (BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE,
                     _xterm_256_rgb, display_width)
from .themes import ROLE_KEYS

__all__ = ["parse", "parse_regions", "parse_links", "from_ansi", "strip", "escape", "plain",
           "wrap", "wrap_offsets", "cut", "cut_regions", "width"]

_FLAGS = {"b": BOLD, "d": DIM, "i": ITALIC, "u": UNDERLINE, "r": REVERSE,
          "s": STRIKE}
_HEX = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")
_TAG = re.compile(r"\[([^\[\]]*)\]")


def _colour(field):
    return field in ROLE_KEYS or _HEX.match(field) is not None


def _tag(body, style):
    """The style after the tag ``[body]``, or None when it is not a tag."""
    if body == "-":
        return None, None, 0
    fields = body.split(":")
    if not 1 <= len(fields) <= 3 or not any(fields):
        # "[]" is text; "[:]" / "[::]" are (pointless but valid) tags
        return (style if body in (":", "::") else None)
    fg, bg, at = style
    if fields[0]:
        if fields[0] == "-":
            fg = None
        elif _colour(fields[0]):
            fg = fields[0]
        else:
            return None
    if len(fields) > 1 and fields[1]:
        if fields[1] == "-":
            bg = None
        elif _colour(fields[1]):
            bg = fields[1]
        else:
            return None
    if len(fields) > 2 and fields[2]:
        if fields[2] == "-":
            at = 0
        elif all(c in _FLAGS for c in fields[2]):
            at = 0
            for c in fields[2]:
                at |= _FLAGS[c]
        else:
            return None
    return fg, bg, at


class _Builder:
    """Collects text into spans, merging neighbours of the same style."""

    def __init__(self):
        self.spans = []
        self.length = 0                 # characters added so far

    def add(self, text, style):
        if not text:
            return
        self.length += len(text)
        if self.spans and self.spans[-1][1:] == style:
            self.spans[-1] = (self.spans[-1][0] + text,) + style
        else:
            self.spans.append((text,) + style)


def parse(text):
    """Spans from text with inline tags (see the module docstring)."""
    return parse_regions(text)[0]


def parse_regions(text):
    """``(spans, regions)`` from text with inline tags: the spans as
    ``parse()`` gives them and the regions as ``(id, start, end)``, offsets
    into ``plain(spans)``, in the order they start."""
    return _parse(text)[:2]


def parse_links(text):
    """``(spans, links)`` from text with inline tags: the spans as
    ``parse()`` gives them and the links as ``(address, start, end)``,
    offsets into ``plain(spans)``, in the order they start."""
    spans, _regions, links = _parse(text)
    return spans, links


def _parse(text):
    """``(spans, regions, links)``: the work of ``parse_regions`` and
    ``parse_links``."""
    text = str(text)
    out = _Builder()
    regions = []
    links = []
    region, began = None, 0
    link, lbegan = None, 0
    style = (None, None, 0)
    pos, n = 0, len(text)
    while pos < n:
        at = text.find("[", pos)
        if at < 0:
            out.add(text[pos:], style)
            break
        out.add(text[pos:at], style)
        if text.startswith("[[", at):
            out.add("[", style)
            pos = at + 2
            continue
        m = _TAG.match(text, at)
        if m and m.group(1).startswith("@"):
            if region is not None and out.length > began:
                regions.append((region, began, out.length))
            region, began = (m.group(1)[1:] or None), out.length
            pos = m.end()
            continue
        if m and (m.group(1).startswith("link=") or m.group(1) == "/link"):
            if link is not None and out.length > lbegan:
                links.append((link, lbegan, out.length))
            link, lbegan = (m.group(1)[5:].strip() or None), out.length
            pos = m.end()
            continue
        new = _tag(m.group(1), style) if m else None
        if new is None:
            out.add("[", style)
            pos = at + 1
        else:
            style = new
            pos = m.end()
    if region is not None and out.length > began:
        regions.append((region, began, out.length))
    if link is not None and out.length > lbegan:
        links.append((link, lbegan, out.length))
    return out.spans, regions, links


def plain(spans):
    """The text of ``spans`` with the styling dropped."""
    return "".join(s[0] for s in spans)


def strip(text):
    """``text`` with its tags removed and ``[[`` turned back into ``[``."""
    return plain(parse(text))


def escape(text):
    """``text`` made safe to put inside marked-up text: every ``[`` doubled."""
    return str(text).replace("[", "[[")


def width(spans):
    """Display columns ``spans`` occupy."""
    return display_width(plain(spans))


def cut(spans, start, end):
    """The part of ``spans`` between character offsets ``start`` and
    ``end`` (end exclusive), styles kept."""
    out, pos = [], 0
    for text, fg, bg, at in spans:
        nxt = pos + len(text)
        if nxt > start and pos < end:
            piece = text[max(0, start - pos):max(0, end - pos)]
            if piece:
                out.append((piece, fg, bg, at))
        pos = nxt
        if pos >= end:
            break
    return out


def cut_regions(regions, start, end):
    """The regions (``(id, start, end)``) that reach into the characters
    ``start`` to ``end``, clipped to them and counted from ``start``."""
    return [(rid, max(a, start) - start, min(b, end) - start)
            for rid, a, b in regions if a < end and b > start]


def wrap_offsets(spans, width):
    """Where ``wrap()`` breaks ``spans``: a ``(start, end)`` pair of
    character offsets for each row. The blanks at a break belong to no row."""
    from .forms import _wrap            # forms imports widgets; keep it lazy
    text = plain(spans)
    bounds, pos = [], 0
    for row in _wrap(text, width):
        at = text.find(row, pos) if row else pos
        if at < 0:                      # cannot happen; never lose text
            at = pos
        bounds.append((at, at + len(row)))
        pos = at + len(row)
    return bounds or [(0, 0)]


def wrap(spans, width):
    """``spans`` word-wrapped to ``width`` columns: a list of span lists.
    Breaks exactly where ``forms._wrap`` breaks the same text, so styled and
    plain text line up; always at least one (possibly empty) line."""
    return [cut(spans, a, b) for a, b in wrap_offsets(spans, width)]


# --------------------------------------------------------------------------- #
# ANSI
# --------------------------------------------------------------------------- #
# CSI ... final byte | OSC ... (BEL or ST) | any other two-byte escape
_ESCAPE = re.compile(
    "\x1b\\[([0-9;:?<=>!]*)[ -/]*([@-~])"       # CSI
    "|\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\)?"    # OSC
    "|\x1b[PX^_][^\x1b]*(?:\x1b\\\\)?"          # DCS / SOS / PM / APC
    "|\x1b[ -/]*[0-~]?"                         # everything else after ESC
    "|\x9b([0-9;:?<=>!]*)[ -/]*([@-~])")        # 8-bit CSI


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def _sgr(params, style):
    """Apply one SGR sequence (its parameter string) to ``style``."""
    fg, bg, at = style
    try:
        codes = [int(p) if p else 0 for p in params.replace(":", ";").split(";")]
    except ValueError:
        return style
    i, n = 0, len(codes)
    while i < n:
        c = codes[i]
        if c == 0:
            fg, bg, at = None, None, 0
        elif c == 1:
            at |= BOLD
        elif c == 2:
            at |= DIM
        elif c == 3:
            at |= ITALIC
        elif c == 4:
            at |= UNDERLINE
        elif c == 7:
            at |= REVERSE
        elif c == 9:
            at |= STRIKE
        elif c == 22:
            at &= ~(BOLD | DIM)
        elif c == 23:
            at &= ~ITALIC
        elif c == 24:
            at &= ~UNDERLINE
        elif c == 27:
            at &= ~REVERSE
        elif c == 29:
            at &= ~STRIKE
        elif 30 <= c <= 37:
            fg = _hex(_xterm_256_rgb(c - 30))
        elif 90 <= c <= 97:
            fg = _hex(_xterm_256_rgb(c - 90 + 8))
        elif c == 39:
            fg = None
        elif 40 <= c <= 47:
            bg = _hex(_xterm_256_rgb(c - 40))
        elif 100 <= c <= 107:
            bg = _hex(_xterm_256_rgb(c - 100 + 8))
        elif c == 49:
            bg = None
        elif c in (38, 48):
            colour, used = None, 0
            if i + 2 < n and codes[i + 1] == 5 and 0 <= codes[i + 2] <= 255:
                colour, used = _hex(_xterm_256_rgb(codes[i + 2])), 2
            elif i + 1 < n and codes[i + 1] == 2:
                # 38;2;r;g;b, or the colon form 38:2::r:g:b (an empty
                # colour-space field, read as 0, sits before r)
                rgb = codes[i + 2:i + 6] if n - i - 2 >= 4 else codes[i + 2:i + 5]
                rgb = rgb[-3:]
                if len(rgb) == 3 and all(0 <= v <= 255 for v in rgb):
                    colour, used = _hex(rgb), min(n - i - 1, 5 if n - i - 2 >= 4 else 4)
            if colour is None:
                return style            # malformed: ignore the whole sequence
            if c == 38:
                fg = colour
            else:
                bg = colour
            i += used
        i += 1
    return fg, bg, at


def from_ansi(text):
    """Spans from text carrying ANSI SGR sequences. Other escape sequences
    and control characters are removed; tabs expand to spaces."""
    text = str(text)
    out = _Builder()
    style = (None, None, 0)
    col = 0

    def emit(chunk):
        nonlocal col
        buf = []
        for ch in chunk:
            o = ord(ch)
            if ch == "\t":
                pad = 8 - col % 8
                buf.append(" " * pad)
                col += pad
            elif o < 32 or 127 <= o < 160:
                continue                # control characters never go through
            else:
                buf.append(ch)
                col += 1
        out.add("".join(buf), style)

    pos = 0
    for m in _ESCAPE.finditer(text):
        emit(text[pos:m.start()])
        pos = m.end()
        final = m.group(2) or m.group(4)
        if final == "m":
            params = m.group(1) if m.group(2) else m.group(3)
            style = _sgr(params or "", style)
    emit(text[pos:])
    return out.spans
