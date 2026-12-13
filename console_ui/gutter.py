"""Line-number gutter: the column of numbers (and optional change markers) to
the left of a text area, a viewer or a diff.

``LineGutter`` only draws; it owns no state beyond its settings, so one
instance can serve several widgets. Layout, left to right::

    [marker column, only when ``markers`` is set] [right-aligned digits] [separator]

Usage::

    gutter = LineGutter(first=1, markers={3: "+", 7: "~"})
    w = gutter.width(len(lines))                   # columns to reserve
    # one entry per screen row: a logical line index, or None for a wrapped
    # continuation row or an empty row below the text
    rows = [0, 1, 1 and None, 2]
    gutter.draw(scr, x, y, rows, current=caret_line, width=w)
    text_x = x + w

Colours are theme role names (never hex): ``fg`` / ``bg`` for the numbers,
``current_fg`` plus BOLD for the current line, and for the marker column the
roles ``success`` (``+``), ``danger`` (``-``), ``warning`` (``~``) and
``hotkey`` (any other character, e.g. a bookmark).
"""
from .screen import BOLD

__all__ = ["LineGutter", "MARKER_ROLES"]

#: Marker character -> palette role. Any other character uses ``MARKER_OTHER``.
MARKER_ROLES = {"+": "success", "-": "danger", "~": "warning"}
MARKER_OTHER = "hotkey"


class LineGutter:
    """Line numbers with an optional marker column.

    ``first`` is the number shown for line index 0 (1 for editors, 0 for
    zero-based views). ``markers`` is ``None`` (no marker column), a dict
    ``line_index -> marker char`` or a callable ``line_index -> char | None``;
    giving either (even an empty dict) reserves the marker column so the layout
    does not shift when the first marker appears. Only the first character of a
    marker is drawn. ``min_digits`` keeps the gutter from jittering on short
    texts.

    >>> LineGutter().width(9), LineGutter().width(1000)
    (4, 5)
    """

    def __init__(self, first=1, markers=None, min_digits=3,
                 fg="textMuted", bg="winBg2", current_fg="text"):
        self.first = first
        self.markers = markers
        self.min_digits = min_digits
        self.fg = fg
        self.bg = bg
        self.current_fg = current_fg
        self._blank = ""        # cached run of spaces for blank rows

    def _digits(self, line_count):
        last = self.first + line_count - 1
        return max(self.min_digits, len(str(max(last, 0))))

    def width(self, line_count):
        """Columns the gutter takes for a text of ``line_count`` lines: the
        digits of the largest number (at least ``min_digits``), one separator
        column and, only when ``markers`` is set, one marker column."""
        return self._digits(line_count) + 1 + (self.markers is not None)

    def draw(self, scr, x, y, rows, current=None, width=None):
        """Draw the gutter at ``(x, y)``, one screen row per entry of ``rows``.

        An entry is a logical line index (drawn as ``first + index``,
        right-aligned) or ``None`` (a wrapped continuation row or an empty row
        below the text: drawn blank, background only). ``current`` is the line
        index to highlight (``current_fg`` + BOLD). ``width`` is the columns
        reserved by the caller (``self.width(line_count)``); when omitted it is
        derived from the largest index in ``rows``. Nothing is drawn outside
        ``width`` columns. Returns the width used."""
        marks = self.markers
        if width is None:
            top = -1
            for r in rows:
                if r is not None and r > top:
                    top = r
            width = self.width(top + 1)
        if width <= 0:
            return 0
        digits = width - 1 - (marks is not None)
        first, fg, bg, cfg = self.first, self.fg, self.bg, self.current_fg
        text = scr.text
        if len(self._blank) != width:
            self._blank = " " * width
        blank = self._blank
        if marks is not None:
            look = marks if callable(marks) else marks.get
            pad = " "                   # the marker column, painted over below
        else:
            look = None
            pad = ""
        yy = y
        for r in rows:
            if r is None:
                text(x, yy, blank, fg, bg, 0, clip=width)
            else:
                if digits > 0:
                    num = "%*d" % (digits, first + r)
                    if len(num) > digits:           # too narrow: keep the low digits
                        num = num[-digits:]
                    s = pad + num + " "
                else:
                    s = blank
                if r == current:
                    text(x, yy, s, cfg, bg, BOLD, clip=width)
                else:
                    text(x, yy, s, fg, bg, 0, clip=width)
                if look is not None:
                    m = look(r)
                    if m:
                        m = m[0]
                        scr.put(x, yy, m, MARKER_ROLES.get(m, MARKER_OTHER), bg, 0)
            yy += 1
        return width
