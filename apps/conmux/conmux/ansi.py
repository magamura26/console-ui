"""Cell rows as terminal output: the ANSI that paints a recorded screen.

Used to export diff recordings to asciicast (each state change becomes an
``"o"`` event that turns the previous screen into the new one), to rebuild
an emulator from a KEYFRAME when a stream recording is seeked, and by the
plain-text export. Colours are written as the program gave them (palette
index or RGB), so the player's palette applies, as in the live pane.

    s = screen_ansi(mirror, meta)        # full repaint of a cellcodec.Mirror
    s = rows_ansi(mirror, ys, shift)     # the rows a diff wrote (+ scroll)

UI-free: standard library and ``console_ui.cellcodec`` constants only.
"""
from console_ui.cellcodec import (BLINK, BOLD, COLOR_INDEX, COLOR_RGB, DIM, HIDDEN,
                                  ITALIC, OVERLINE, REVERSE, STRIKE, UNDERCURL,
                                  UNDERLINE, UNDERLINE2)

__all__ = ["sgr", "row_ansi", "screen_ansi", "rows_ansi", "cursor_ansi", "plain_row"]

_ATTRS = ((BOLD, "1"), (DIM, "2"), (ITALIC, "3"), (BLINK, "5"), (REVERSE, "7"),
          (HIDDEN, "8"), (STRIKE, "9"), (OVERLINE, "53"))


def _colour(c, base, ext):
    tag = c & 0xFF000000
    if tag == COLOR_RGB:
        return "%d;2;%d;%d;%d" % (ext, (c >> 16) & 255, (c >> 8) & 255, c & 255)
    if tag == COLOR_INDEX:
        n = c & 255
        if n < 8:
            return str(base + n)
        if n < 16 and base:
            return str(base + 60 + n - 8)
        return "%d;5;%d" % (ext, n)
    return None


def sgr(style):
    """``ESC [ ... m`` that sets ``style`` (fg, bg, attrs, ul, link) from
    any pen (it starts with 0)."""
    fg, bg, at, ul = style[0], style[1], style[2], style[3]
    p = ["0"]
    for bit, code in _ATTRS:
        if at & bit:
            p.append(code)
    if at & UNDERCURL:
        p.append("4:3")
    elif at & UNDERLINE2:
        p.append("21")
    elif at & UNDERLINE:
        p.append("4")
    if fg:
        p.append(_colour(fg, 30, 38))
    if bg:
        p.append(_colour(bg, 40, 48))
    if ul:
        p.append(_colour(ul, 0, 58))
    return "\x1b[" + ";".join(x for x in p if x) + "m"


def plain_row(glyphs, cols):
    """The text of a row (wide glyphs once, trailing blanks cut)."""
    return "".join(glyphs[:cols]).rstrip(" ")


def row_ansi(glyphs, ids, styles, links, cols):
    """The cells of one row from column 0, starting and ending with the
    default pen; cells after the last non-blank default cell are left to
    the erase that precedes the row."""
    n = min(cols, len(glyphs), len(ids))
    end = n
    while end and glyphs[end - 1] == " " and ids[end - 1] == 0:
        end -= 1
    out = []
    cur = 0
    link = 0
    x = 0
    while x < end:
        sid = ids[x]
        if sid != cur:
            st = styles[sid] if sid < len(styles) else styles[0]
            out.append(sgr(st))
            ln = st[4] if len(st) > 4 else 0
            if ln != link:
                url = links[ln] if 0 < ln < len(links) else ""
                out.append("\x1b]8;;%s\x1b\\" % url)
                link = ln
            cur = sid
        g = glyphs[x]
        if g:
            out.append(g)
        x += 1
    if link:
        out.append("\x1b]8;;\x1b\\")
    if cur:
        out.append("\x1b[0m")
    return "".join(out)


def cursor_ansi(cursor, rows):
    x, y, visible, shape = cursor
    return "\x1b[%d;%dH\x1b[?25%s\x1b[%d q" % (min(y, rows - 1) + 1, x + 1,
                                              "h" if visible else "l", shape or 0)


def _row(m, y):
    r = m.rows[y]
    return "\x1b[%d;1H\x1b[0m\x1b[2K" % (y + 1) + row_ansi(r[0], r[1], m.styles, m.links, m.cols)


def screen_ansi(m, meta=None, clear=True):
    """Paint the whole of mirror ``m``: alternate screen and scroll region
    per ``meta`` (a KEYFRAME's), autowrap off while painting, then the
    cursor, the modes that change what is shown, and the title."""
    meta = meta or {}
    modes = meta.get("modes") or {}
    out = []
    if modes.get("alt_screen"):
        out.append("\x1b[?1049h")
    out.append("\x1b[r\x1b[?6l\x1b[?7l\x1b[0m")
    if clear:
        out.append("\x1b[H\x1b[2J")
    for y in range(m.height):
        out.append(_row(m, y))
    out.append(_tail(m, meta))
    return "".join(out)


def _tail(m, meta):
    modes = meta.get("modes") or {}
    out = ["\x1b[0m"]
    region = meta.get("region")
    if region and 0 <= region[0] < region[1] < m.height and (region[0] or region[1] != m.height - 1):
        out.append("\x1b[%d;%dr" % (region[0] + 1, region[1] + 1))
    out.append("\x1b[?7%s" % ("h" if modes.get("autowrap", True) else "l"))
    if modes.get("insert"):
        out.append("\x1b[4h")
    if modes.get("reverse_screen"):
        out.append("\x1b[?5h")
    x, y, vis, shape = m.cursor
    if modes.get("origin") and region:
        out.append("\x1b[?6h\x1b[%d;%dH" % (max(0, y - region[0]) + 1, x + 1))
        out.append("\x1b[?25%s\x1b[%d q" % ("h" if vis else "l", shape or 0))
    else:
        out.append(cursor_ansi(m.cursor, m.height))
    title = meta.get("title")
    if title:
        out.append("\x1b]2;%s\x1b\\" % title.replace("\x1b", "").replace("\x07", ""))
    return "".join(out)


def rows_ansi(m, ys, shift=0):
    """What turns the previous screen into ``m`` after a diff that shifted
    by ``shift`` lines and wrote rows ``ys``: the scroll (a line feed at the
    bottom of a full-screen region), the rows, the cursor."""
    out = ["\x1b[?7l"]
    if shift:
        out.append("\x1b[r\x1b[%d;1H" % m.height + "\n" * min(shift, m.height))
    for y in ys:
        out.append(_row(m, y))
    out.append("\x1b[0m\x1b[?7h")
    out.append(cursor_ansi(m.cursor, m.height))
    return "".join(out)
