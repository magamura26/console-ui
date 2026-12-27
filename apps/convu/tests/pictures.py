"""Small picture files for the tests, built without an image library."""

import struct

from console_ui.imagefmt import Bitmap, encode_png


def png(w=6, h=4, color=(200, 30, 40)):
    return encode_png(Bitmap.solid(w, h, color))


def bmp(w=2, h=2):
    row = b"\x10\x20\xf0" * w
    row += bytes(-len(row) % 4)
    head = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(row) * h, 0, 0, 0, 0)
    return b"BM" + struct.pack("<IHHI", 54 + len(row) * h, 0, 0, 54) + head + row * h


def ppm(w=2, h=2, pixel=b"\x00\xff\x10"):
    return b"P6\n# note\n%d %d\n255\n" % (w, h) + pixel * (w * h)


def pgm(w=2, h=2):
    return b"P5 %d %d 255\n" % (w, h) + b"\x80" * (w * h)


def gif(frames=1):
    head = bytes.fromhex("47494638396101000100800000000000ffffff")
    frame = bytes.fromhex("21f904000a0000002c00000000010001000002024401003b"[:-2])
    return head + frame * frames + b"\x3b"


def jpeg():
    """One grey block. Both Huffman tables hold the single code 0."""

    def segment(marker, body):
        return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body

    table = bytes([1] + [0] * 15) + b"\0"
    return (
        b"\xff\xd8"
        + segment(0xDB, b"\0" + b"\1" * 64)
        + segment(0xC0, struct.pack(">BHHB", 8, 8, 8, 1) + b"\1\x11\0")
        + segment(0xC4, b"\0" + table)
        + segment(0xC4, b"\x10" + table)
        + segment(0xDA, b"\1\1\0\0\x3f\0")
        + b"\x3f\xff\xd9"
    )
