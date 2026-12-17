"""Paged inspection uses FileViewer. Only bounded comparisons build rows."""

from ..core.renderer_base import BaseRenderer

WIDTH = 16
MAX_BYTES = 16384 * WIDTH
HEX_START = 10
ASCII_START = HEX_START + WIDTH * 3 + 2


class HexRenderer(BaseRenderer):
    def widget(self, doc):
        if not doc.view.hex:
            toggle(doc)
        doc.state.mode = "hex"
        return doc.view

    def comparison_rows(self, data):
        return rows(data)


def toggle(doc):
    """Keep the original byte anchor when hex row alignment rounds it down."""
    view = doc.view
    if not view.hex:
        anchor, _ = view.visible_range()
        pan = view.hscroll
        previous = doc.state.mode
        view.set_hex(True)
        doc.hex_origin = (view.top, anchor, pan, previous)
        doc.state.mode = "hex"
    else:
        origin = getattr(doc, "hex_origin", None)
        unchanged = origin and origin[0] == view.top
        view.set_hex(False)
        doc.state.mode = "source"
        if unchanged:
            _, anchor, pan, previous = origin
            view.goto_offset(anchor)
            view.hscroll = pan
            doc.state.mode = previous
        doc.hex_origin = None
    return doc.widget


def rows(data):
    """The offset makes otherwise repeated blocks unique in DiffView."""
    if len(data) > MAX_BYTES:
        raise ValueError("Hex comparison exceeds 16,384 rows")
    result = []
    for offset in range(0, len(data), WIDTH):
        chunk = data[offset : offset + WIDTH]
        pairs = chunk.hex(" ").upper().ljust(WIDTH * 3 - 1)
        ascii_text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        result.append(f"{offset:08X}  {pairs}  |{ascii_text:<16}|")
    return result


def spans(data, other, index):
    """Half-open character spans on this side, including any unmatched tail."""
    pairs, gutter = [], []
    start = index * WIDTH
    for col, byte in enumerate(data[start : start + WIDTH]):
        pos = start + col
        if pos >= len(other) or byte != other[pos]:
            x = HEX_START + col * 3
            y = ASCII_START + col
            pairs.append((x, x + 2, "warning"))
            gutter.append((y, y + 1, "warning"))
    return pairs + gutter
