"""Recognize a picture and estimate its decoding time. console_ui.imagefmt decodes."""

import re
import struct
from collections import namedtuple

from console_ui.imagefmt import is_svg

#: Width and height are 0 while the first bytes do not tell them.
PictureInfo = namedtuple("PictureInfo", "format width height")

_PNM = re.compile(rb"P([56])" + rb"(?:\s|#[^\r\n]*[\r\n])+(\d{1,9})" * 3 + rb"\s")
_BMP_HEADERS = (12, 40, 52, 56, 64, 108, 124)


#: Real files have a few thousand parts. Each one costs the decoder a step.
MAX_BLOCKS = 300000
_MARKER = re.compile(rb"\xff+([^\xff])", re.S)
_AFTER_SCAN = re.compile(rb"\xff[^\0\xff\xd0-\xd7]")


def _jpeg_segments(data):
    """Yield (marker, offset of its length, length) as the decoder walks.

    Marker 0 is the last one: outside a scan the decoder refuses it.
    """
    pos = 2
    while True:
        found = _MARKER.match(data, pos)
        if not found or found[1] == b"\xd9":
            return
        marker, pos = found[1][0], found.end()
        if marker == 0:
            yield marker, pos, 0
            return
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            yield marker, pos, 0
            continue
        if pos + 2 > len(data):
            return
        length = struct.unpack_from(">H", data, pos)[0]
        yield marker, pos, length
        pos += length
        if marker == 0xDA:
            found = _AFTER_SCAN.search(data, pos)
            if not found:
                return
            pos = found.start()


def _jpeg_size(data):
    """The size from the frame header, if the sample reaches it."""
    for count, (marker, pos, _) in enumerate(_jpeg_segments(data)):
        if marker == 0xDA or count > MAX_BLOCKS:
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if pos + 7 <= len(data):
                height, width = struct.unpack_from(">HH", data, pos + 3)
                return width, height
            break
    return 0, 0


def probe(sample, size):
    """Return a PictureInfo for a format Image can read, else None.

    size is the length of the whole file. A PGM or PPM must be exactly as long
    as its header says, because plain text can begin like one.
    """
    if sample[:8] == b"\x89PNG\r\n\x1a\n":
        if sample[12:16] == b"IHDR" and len(sample) >= 24:
            return PictureInfo("PNG", *struct.unpack_from(">II", sample, 16))
        return PictureInfo("PNG", 0, 0)
    if sample[:6] in (b"GIF87a", b"GIF89a"):
        if len(sample) >= 10:
            return PictureInfo("GIF", *struct.unpack_from("<HH", sample, 6))
        return PictureInfo("GIF", 0, 0)
    if sample[:3] == b"\xff\xd8\xff":
        return PictureInfo("JPEG", *_jpeg_size(sample))
    if sample[:2] == b"BM" and len(sample) >= 26:
        header = struct.unpack_from("<I", sample, 14)[0]
        if header == 12:
            return PictureInfo("BMP", *struct.unpack_from("<HH", sample, 18))
        if header in _BMP_HEADERS:
            width, height = struct.unpack_from("<ii", sample, 18)
            return PictureInfo("BMP", abs(width), abs(height))
    found = _PNM.match(sample[:4096])
    if found:
        width, height, top = (int(n) for n in found.groups()[1:])
        color = found[1] == b"6"
        need = width * height * (3 if color else 1) * (2 if top > 255 else 1)
        if 0 < top < 65536 and 0 < need == size - found.end():
            return PictureInfo("PPM" if color else "PGM", width, height)
    if is_svg(sample):
        return PictureInfo("SVG", 0, 0)
    return None


# Seconds per million pixels, per million rows and per MiB of file, first for
# the Python decoders, then for console-ui-core. Upper bounds of noise and of
# extreme shapes, measured on Windows 11 with Python 3.14. The PNG row adds
# its second number per byte of a pixel. A GIF counts the pixels of its frames,
# and then the canvas once more for every frame. The last rows are work that no
# size in a header tells: the color key of a PNG, GIF codes that give no pixel
# (per million), bytes FF in a JPEG (per million) and its tables (per MiB).
_COSTS = {
    "PNG": (((0.9, 0.45), 1.5, 0), ((0.06, 0.0125), 1.7, 0)),
    "GIF": ((2.6, 2.0, 0), (0.46, 1.5, 0)),
    "canvas": ((0.75, 0, 0), (0.055, 0, 0)),
    "JPEG": ((1.2, 0, 2.3), (0.055, 0, 0.035)),
    "BMP": ((1.05, 0.5, 0), (0.09, 0.5, 0)),
    "PNM": ((0.5, 0.2, 0), (0.05, 0.2, 0)),
    "PNM16": ((1.4, 0.2, 0), (0.75, 0.2, 0)),
}
_KEY_COST = 0.35
_CODE_COST = 0.25, 0.003
_FF_COST = 0.2
_TABLE_COST = 0.12
#: An SVG has no size here, and what its elements cost only its module can tell.
#: This is reading them, per MiB. The module stops at the time it is given.
_SVG_COST = 0.2
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _gif_frames(data):
    """Yield (width, height, idle codes) of every frame without decoding one.

    None is too many blocks. A code is idle when it cannot give a pixel. A file
    may hold any number of them, whatever the size of its frame.
    """
    if len(data) < 13:
        return
    pos = 13 + (3 << (data[10] & 7) + 1 if data[10] & 0x80 else 0)
    blocks = 0
    while pos < len(data):
        kind, frame = data[pos], None
        if kind == 0x2C and pos + 11 <= len(data):
            frame = struct.unpack_from("<HH", data, pos + 5)
            flags = data[pos + 9]
            pos += 11 + (3 << (flags & 7) + 1 if flags & 0x80 else 0)
            bits = max(2, data[pos - 1]) + 1 if pos <= len(data) else 3
        elif kind == 0x21:
            pos += 2
        else:
            return
        start = pos
        blocks += 1
        while pos < len(data) and data[pos]:
            pos += 1 + data[pos]
            blocks += 1
            if blocks > MAX_BLOCKS:
                break
        if blocks > MAX_BLOCKS:
            yield None
            return
        if frame:
            yield frame + (max(0, (pos - start) * 8 // bits - frame[0] * frame[1]),)
        pos += 1


def _png_extra(data, pixels):
    """Seconds beyond the pixels, and infinity for a file to refuse unread."""
    pos, extra = 8, 0
    for count in range(MAX_BLOCKS):
        if pos + 8 > len(data):
            return extra
        length, kind = struct.unpack_from(">I4s", data, pos)
        if (kind == b"IHDR") != (count == 0):
            break  # Which header is true? The decoder must not decide alone.
        if kind == b"IEND":
            return extra
        if kind == b"tRNS" and data[25] == 2:
            extra = pixels * _KEY_COST / 1e6
        pos += 12 + length
    return float("inf")


def _jpeg_extra(data):
    """The same for a JPEG."""
    marks = data.count(b"\xff")
    if marks - data.count(b"\xff\0") > MAX_BLOCKS:
        return float("inf")
    tables = 0
    for count, (marker, _, length) in enumerate(_jpeg_segments(data)):
        if marker == 0 or count > MAX_BLOCKS:
            return float("inf")
        if marker in (0xC4, 0xDB):
            tables += length
    return marks * _FF_COST / 1e6 + tables * _TABLE_COST / 1048576


def decode_seconds(data, size, compiled):
    """Estimate how long decoding takes, from headers alone. Never too low by much.

    data may be only the beginning of the file. size is that of the whole file.
    """
    info = probe(data, size)
    if info is None:
        # The whole file is no picture, although its beginning was one.
        return 0 if len(data) < size else float("inf")
    kind, width, height = info
    if kind == "SVG":
        return size / 1048576 * _SVG_COST
    if len(data) >= size and not (width and height):
        return float("inf")  # No size, so nothing here bounds the work.

    def cost(name, pixels, rows=0, weight=0):
        per_pixel, per_row, per_mib = _COSTS[name][bool(compiled)]
        if name == "PNG":
            per_pixel = per_pixel[0] + per_pixel[1] * weight
        return (pixels * per_pixel + rows * per_row) / 1e6 + size / 1048576 * per_mib

    if kind == "GIF":
        total = 0
        for frame in _gif_frames(data):
            if frame is None:
                return float("inf")
            total += cost("GIF", frame[0] * frame[1], frame[1])
            total += frame[2] * _CODE_COST[bool(compiled)] / 1e6
            total += cost("canvas", width * height)
        return total
    if kind == "JPEG":
        # The planes are padded to whole blocks of up to 32 pixels a side.
        extra = _jpeg_extra(data)
        return extra + cost(kind, (width + 31 & ~31) * (height + 31 & ~31))
    if kind == "PNG":
        depth, color = data[24:26] if len(data) > 25 else (8, 6)
        weight = max(1, _PNG_CHANNELS.get(color, 4) * depth // 8)
        extra = _png_extra(data, width * height)
        return extra + cost(kind, width * height, height, weight)
    if kind == "BMP":
        return cost(kind, width * height, height)
    deep = int(_PNM.match(data[:4096])[4]) > 255
    return cost("PNM16" if deep else "PNM", width * height, height)
