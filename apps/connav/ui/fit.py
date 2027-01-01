"""Fitting a text into columns."""
from console_ui.screen import display_width, segments

from .. import text

__all__ = ["bounded", "columns", "cut_left", "cut_middle", "cut_path", "pieces", "quoted",
           "wrapped"]

#: Characters that are looked at for a column: a text out of a file can have
#: millions, and every frame fits it anew. More than these in one column are
#: marks that take none, and what is behind them is not drawn.
DEEP = 16


def _long(said, width):
    return len(said) > DEEP * (width + 1)


def columns(said, most):
    """The columns ``said`` takes, ``most`` when they are more."""
    return most if _long(said, most) else min(most, display_width(said))


def bounded(said, most=4096):
    """``said``, or of one that has more than ``most`` characters the
    beginning and the end: for texts that are kept to be drawn."""
    return said if len(said) <= most else \
        said[:most // 2] + "\u2026" + said[-(most // 2):]


def wrapped(said, wide=66):
    """``said`` as lines of at most ``wide`` columns, for a dialog: broken at
    a blank when there is one in the last third of a line, else anywhere, as
    a long path has none."""
    lines = []
    for part in said.split("\n"):
        while columns(part, wide + 1) > wide:
            end = width = 0
            while width + display_width(part[end]) <= wide:
                width += display_width(part[end])
                end += 1
            end = max(end, 1)
            blank = part.rfind(" ", wide * 2 // 3, end + 1)
            if blank > 0:
                end = blank
            lines.append(part[:end])
            part = part[end:].lstrip(" ")
        lines.append(part)
    return lines


def pieces(said, width):
    """All of ``said`` in rows of at most ``width`` columns: put together
    they are ``said``. None when one of its characters is wider."""
    rows, used = [""], 0
    for part, columns in segments(said):
        if columns > width:
            return None
        if used + columns > width:
            rows.append("")
            used = 0
        rows[-1] += part
        used += columns
    return rows


def cut_left(said, width):
    """The end of ``said`` in at most ``width`` columns, with an ellipsis for
    what is left out: a path keeps the folder it is about."""
    if width <= 0:
        return ""
    if _long(said, width):
        said = said[-DEEP * width:]     # one mark more or less at the cut is no matter
    elif display_width(said) <= width:
        return said
    return "\u2026" + "".join(_taken(reversed(segments(said)), width - 1)[::-1])


def _taken(parts, width):
    """The first of ``parts`` that fit, joined."""
    kept, used = [], 0
    for part, columns in parts:
        if used + columns > width:
            break
        kept.append(part)
        used += columns
    return kept


def cut_middle(said, width):
    """The beginning and the end of ``said`` in at most ``width`` columns,
    with an ellipsis between them: a name keeps its first letters and its
    ending."""
    if width <= 0:
        return ""
    if _long(said, width):
        parts, last = segments(said[:DEEP * width]), segments(said[-DEEP * width:])
    elif display_width(said) <= width:
        return said
    else:
        parts = last = segments(said)
    tail = _taken(reversed(last), (width - 1) // 2)[::-1]
    return "".join(_taken(parts, width - 1 - (width - 1) // 2)) + "\u2026" + "".join(tail)


def cut_path(said, width):
    """A path in at most ``width`` columns, cut in its middle. The name at its
    end stays whole when it fits behind an ellipsis; else only the name is
    shown, cut like a name."""
    if not _long(said, width) and display_width(said) <= width:
        return said
    at = max(said.rfind("/", 0, -1), said.rfind("\\", 0, -1))
    name = said[max(at, 0):]            # with the separator before it
    room = width - 1 - columns(name, width + 1)
    if room < 0:
        return cut_middle(said[at + 1:], width)
    folder = said[:max(at, 0)]
    # half of the room for the beginning of the path, half for its last folders
    ends = "" if room < 8 else "".join(
        _taken(reversed(segments(folder[-DEEP * width:])), room // 2)[::-1])
    return "".join(_taken(segments(folder[:DEEP * width]), room - display_width(ends))) + \
        "\u2026" + ends + name


def quoted(name, width=44):
    """A name in a question: in quotes, so that one of blanks is seen, and
    safe to draw; ``width`` columns at the most without the quotes."""
    return '"%s"' % cut_middle(text.shown(name), width)
