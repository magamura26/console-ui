"""
bigtext.py: BigText, a banner in block letters with a colour gradient.

The font is five rows high and made of ``█``, ``▀`` and ``▄`` only: stems
are two cells wide, bars a full cell high, and the half blocks round the
corners. It covers A-Z (lower case is drawn as upper case), 0-9, the space
and ``. : - ! /``. Any other character is drawn as a blank.

    from demo.kit.bigtext import BigText, measure

    title = BigText(2, 1, "consoleUI", colors=("accent", "info"))
    clock = BigText(2, 8, "12:45", colors=("#ffcc00", "#ff3300"), axis="y")
    clock.set_text("12:46")
    measure("12:46")                    # the width in cells

The gradient runs through ``colors`` (theme roles or hex strings) across
the columns of the text (``axis="x"``) or down its five rows (``"y"``).
With ``bg=None`` (the default) only the letters are painted, so the banner
can lie over a ``Shader`` or a picture drawn before it.
"""
from console_ui.widgets import Widget

from .color import gradient

__all__ = ["BigText", "measure", "render", "FONT", "ROWS"]

#: Height of the font in cells.
ROWS = 5
#: Blank columns between two glyphs.
GAP = 1

FONT = {
    "A": ("▄████▄", "██  ██", "██████", "██  ██", "██  ██"),
    "B": ("█████▄", "██  ██", "█████ ", "██  ██", "█████▀"),
    "C": ("▄████▄", "██  ▀▀", "██    ", "██  ▄▄", "▀████▀"),
    "D": ("█████▄", "██  ██", "██  ██", "██  ██", "█████▀"),
    "E": ("██████", "██    ", "████  ", "██    ", "██████"),
    "F": ("██████", "██    ", "████  ", "██    ", "██    "),
    "G": ("▄████▄", "██    ", "██ ███", "██  ██", "▀████▀"),
    "H": ("██  ██", "██  ██", "██████", "██  ██", "██  ██"),
    "I": ("██", "██", "██", "██", "██"),
    "J": ("    ██", "    ██", "    ██", "██  ██", "▀████▀"),
    "K": ("██  ██", "██ ██ ", "████  ", "██ ██ ", "██  ██"),
    "L": ("██    ", "██    ", "██    ", "██    ", "██████"),
    "M": ("██▄ ▄██", "██▀█▀██", "██   ██", "██   ██", "██   ██"),
    "N": ("██  ██", "███ ██", "██ ███", "██  ██", "██  ██"),
    "O": ("▄████▄", "██  ██", "██  ██", "██  ██", "▀████▀"),
    "P": ("█████▄", "██  ██", "█████▀", "██    ", "██    "),
    "Q": ("▄████▄", "██  ██", "██  ██", "██ ▄██", "▀████▄"),
    "R": ("█████▄", "██  ██", "█████▀", "██ ██ ", "██  ██"),
    "S": ("▄█████", "██    ", "▀████▄", "    ██", "█████▀"),
    "T": ("██████", "  ██  ", "  ██  ", "  ██  ", "  ██  "),
    "U": ("██  ██", "██  ██", "██  ██", "██  ██", "▀████▀"),
    "V": ("██  ██", "██  ██", "██  ██", " ████ ", "  ██  "),
    "W": ("██   ██", "██   ██", "██   ██", "██▄█▄██", "██▀ ▀██"),
    "X": ("██  ██", " ████ ", "  ██  ", " ████ ", "██  ██"),
    "Y": ("██  ██", "██  ██", " ████ ", "  ██  ", "  ██  "),
    "Z": ("██████", "   ██ ", "  ██  ", " ██   ", "██████"),
    "0": ("▄████▄", "██ ▄██", "██▄▀██", "██▀ ██", "▀████▀"),
    "1": ("▄███  ", "  ██  ", "  ██  ", "  ██  ", "██████"),
    "2": ("▄████▄", "▀▀  ██", " ▄███▀", "██▀   ", "██████"),
    "3": ("▄████▄", "▀▀  ██", "  ███ ", "▄▄  ██", "▀████▀"),
    "4": ("██  ██", "██  ██", "██████", "    ██", "    ██"),
    "5": ("██████", "██    ", "█████▄", "    ██", "█████▀"),
    "6": ("▄████▄", "██    ", "█████▄", "██  ██", "▀████▀"),
    "7": ("██████", "    ██", "   ██ ", "  ██  ", "  ██  "),
    "8": ("▄████▄", "██  ██", " ████ ", "██  ██", "▀████▀"),
    "9": ("▄████▄", "██  ██", "▀█████", "    ██", "▀████▀"),
    " ": ("   ", "   ", "   ", "   ", "   "),
    ".": ("  ", "  ", "  ", "  ", "██"),
    ":": ("  ", "██", "  ", "██", "  "),
    "-": ("    ", "    ", "████", "    ", "    "),
    "!": ("██", "██", "██", "  ", "██"),
    "/": ("    ██", "   ██ ", "  ██  ", " ██   ", "██    "),
}

# What a character outside the font is drawn as.
_UNKNOWN = FONT[" "]


def _glyph(ch):
    return FONT.get(ch.upper(), _UNKNOWN) if ch else _UNKNOWN


def measure(text):
    """Width in cells of ``text`` in the block font (0 for an empty one).
    The height is always ``ROWS``."""
    text = str(text)
    if not text:
        return 0
    return sum(len(_glyph(c)[0]) for c in text) + GAP * (len(text) - 1)


def render(text):
    """``text`` as ``ROWS`` strings of ``measure(text)`` characters each
    (``█``, ``▀``, ``▄`` and blanks)."""
    glyphs = [_glyph(c) for c in str(text)]
    gap = " " * GAP
    return [gap.join(g[r] for g in glyphs) for r in range(ROWS)]


class BigText(Widget):
    """``text`` in block letters at ``(x, y)``.

    ``colors``  gradient stops, theme roles or hex strings; one colour is
                allowed (a role name or a hex string by itself)
    ``axis``    ``"x"`` runs the gradient across the text, ``"y"`` down it
    ``bg``      background role or hex; None paints the letters only
    ``w``       None sizes the widget to the text (and ``set_text`` resizes
                it); a number fixes the width and the text is aligned in it
    ``align``   ``"left"``, ``"center"`` or ``"right"`` inside a fixed width

    The height is always ``ROWS`` (5). Text that does not fit is cut."""

    kind = "bigtext"
    cache_draw = True
    stretch = "w"
    _inks = (None, None, None)      # (key, gradient, palette snapshot) of the last draw

    def __init__(self, x, y, text="", colors=("accent", "info"), axis="x", bg=None,
                 w=None, align="left", name=None):
        self.auto_w = w is None
        super().__init__(x, y, measure(text) if w is None else w, ROWS,
                         focusable=False, name=name)
        self.colors = (colors,) if isinstance(colors, str) else tuple(colors)
        self.axis = "y" if axis == "y" else "x"
        self.bg = bg
        self.align = align if align in ("left", "center", "right") else "left"
        self.text = ""
        self.rows = [""] * ROWS
        self.set_text(text)

    def set_text(self, text):
        """Show another text. Resizes the widget unless its width is fixed."""
        self.text = str(text)
        self.rows = render(self.text)
        if self.auto_w:
            self.w = len(self.rows[0])

    def text_width(self):
        return len(self.rows[0])

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        cx0, cy0, cx1, cy1 = scr.clip_rect
        xa, xb = max(x, cx0), min(x + w, cx1)
        ya, yb = max(y, cy0), min(y + min(h, ROWS), cy1)
        bg = self.bg
        if bg is not None:
            scr.fill(x, y, w, h, " ", "text", bg, 0)
        tw = len(self.rows[0])
        if xa >= xb or ya >= yb or not tw or not self.colors:
            return
        if self.align == "center":
            off = (w - tw) // 2
        elif self.align == "right":
            off = w - tw
        else:
            off = 0
        by_row = self.axis == "y"
        key = (self.colors, ROWS if by_row else tw, id(t))
        cols = self._inks[1] if self._inks[0] == key else None
        if cols is None or (isinstance(t, dict) and self._inks[2] != t):
            cols = gradient(self.colors, ROWS if by_row else tw, t)
            object.__setattr__(self, "_inks", (key, cols, dict(t) if isinstance(t, dict) else t))
        ch_buf, fg_buf, bg_buf = scr.ch, scr.fg, scr.bg
        ncols = scr.cols
        cells = scr.cells
        for yy in range(ya, yb):
            r = yy - y
            line = self.rows[r]
            # text column k is drawn at x + off + k; each run of letter cells
            # (the blanks between keep what is under them) in one write
            k0, k1 = max(0, xa - x - off), min(tw, xb - x - off)
            k = k0
            while k < k1:
                if line[k] == " ":
                    k += 1
                    continue
                e = k + 1
                while e < k1 and line[e] != " ":
                    e += 1
                run = line[k:e]
                xx = x + off + k
                i = yy * ncols + xx
                inks = cols[r] if by_row else cols[k:e]
                if bg is not None:
                    backs = bg
                elif "▀" not in run and "▄" not in run:
                    backs = bg_buf[i:i + e - k]         # full blocks: the ground stays
                else:
                    # The other half of the cell shows what lies under the
                    # banner. A half-block cell there (a Shader, a picture)
                    # keeps one pixel in its foreground and one in its
                    # background: take the one this glyph leaves open.
                    backs = []
                    for n, ch in enumerate(run):
                        j = i + n
                        was = ch_buf[j]
                        if ch != "█" and (was == "█" or was == ("▀" if ch == "▄" else "▄")):
                            backs.append(fg_buf[j])
                        else:
                            backs.append(bg_buf[j])
                cells(xx, yy, run, inks, backs)
                k = e
