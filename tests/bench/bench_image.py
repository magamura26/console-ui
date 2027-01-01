"""
bench_image.py: ms per frame of the picture kernels.

Standalone tool (not a unittest):  python tests/bench/bench_image.py [reps]

Runs on the backend ``CONUI_CORE`` selects (py or rust) and prints it.

  cells   ``Image._cell_rows`` of one frame in a widget of 120 x 40 cells,
          for ``half``, ``quad`` and ``braille``, and the ASCII ramp of
          ``CONUI_PLAIN``. The frame is already scaled (``Image`` keeps the
          scaled frame), so this is the cost of each frame of an animation.
  sixel   ``termgfx.sixel`` of 640 x 400 pixels: a gradient (a palette
          of 256 colours, dithered) and a picture of four flat colours
          (which stay as they are, long runs).

Best of ``reps`` runs (default 5).
"""
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

import console_ui  # noqa: E402
from console_ui import termgfx  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402

COLS, ROWS = 120, 40
W, H = 640, 400


def gradient(w, h):
    data = bytearray()
    for y in range(h):
        for x in range(w):
            data += bytes(((x * 255) // w, (y * 255) // h, (x ^ y) & 255, 255))
    return Bitmap(w, h, bytes(data))


def flat(w, h):
    colours = (b"\xff\x00\x00\xff", b"\x00\xff\x00\xff", b"\x00\x00\xff\xff", b"\x00\x00\x00\x00")
    half = w // 2
    top = colours[0] * half + colours[1] * (w - half)
    low = colours[2] * half + colours[3] * (w - half)
    return Bitmap(w, h, top * (h // 2) + low * (h - h // 2))


def best(fn, reps):
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t0)
    return min(out) * 1000.0


def main():
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    print("Python %s, %s, backend %s" % (sys.version.split()[0], sys.platform,
                                         console_ui.core_backend()))
    picture = gradient(W, H)
    for mode in ("half", "quad", "braille"):
        for plain in (False, True):
            im = Image(0, 0, COLS, ROWS, source=picture, mode=mode, fit="stretch")
            im._cell_rows(COLS, ROWS, {}, plain)        # scales the frame once

            def frame(im=im, plain=plain):
                object.__setattr__(im, "_cells", None)
                im._cell_rows(COLS, ROWS, {}, plain)

            print("cells %-8s%-6s %dx%d cells %9.3f ms"
                  % (mode, "plain" if plain else "", COLS, ROWS, best(frame, reps)))
    for name, bmp in (("gradient", picture), ("flat", flat(W, H))):
        text = termgfx.sixel(bmp)
        print("sixel %-14s %dx%d px    %9.3f ms  %8d chars"
              % (name, W, H, best(lambda bmp=bmp: termgfx.sixel(bmp), reps), len(text)))


if __name__ == "__main__":
    main()
