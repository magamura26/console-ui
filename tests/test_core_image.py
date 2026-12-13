"""Rust port group D: the compiled codec and scaling kernels against the
Python code of ``console_ui.imagefmt`` (run with ``imagefmt._core`` set to
None), whatever ``CONUI_CORE`` says: PNG row filters, GIF LZW, the JPEG
scan, ``Bitmap.scaled``, and every PNG/GIF/JPEG file of the repository
decoded both ways. A damaged input must give the same ``ImageError``
message. Skipped when the extension is not built.
"""
import glob
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from console_ui import imagefmt as F  # noqa: E402

try:
    import console_ui_core as core
except ImportError:
    core = None


def both(fn, *args):
    """``fn(*args)`` with the kernels and in pure Python: each a result or
    ``("error", message)``."""
    out = []
    saved = F._core
    for k in (core, None):
        F._core = k
        try:
            out.append(fn(*args))
        except F.ImageError as e:
            out.append(("error", str(e)))
        finally:
            F._core = saved
    return out


@unittest.skipIf(core is None, "console_ui_core is not built")
class TestCodecs(unittest.TestCase):
    def test_unfilter(self):
        rng = random.Random(1)
        for _ in range(3000):
            h, rowbytes, bpp = rng.randint(1, 6), rng.randint(1, 20), rng.choice((1, 2, 3, 4, 6, 8))
            raw = bytearray()
            for _y in range(h):
                raw.append(rng.choice((0, 1, 2, 3, 4, 4, 1, 5)) if rng.random() < 0.98 else 9)
                raw += bytes(rng.randrange(256) for _x in range(rowbytes))
            k, p = both(F._unfilter, bytes(raw), h, rowbytes, bpp)
            self.assertEqual(k, p, (h, rowbytes, bpp))

    def test_gif_lzw(self):
        rng = random.Random(2)
        for _ in range(3000):
            mc = rng.choice((2, 3, 4, 8, 8, 1, 12))
            data = bytes(rng.randrange(256) for _x in range(rng.randint(0, 80)))
            count = rng.randint(0, 300)
            k, p = both(F._gif_lzw, data, mc, count)
            self.assertEqual(k, p, (mc, data, count))

    def test_files(self):
        files = [f for f in glob.glob(os.path.join(REPO, "**", "*.*"), recursive=True)
                 if f.lower().endswith((".png", ".gif", ".jpg", ".jpeg"))
                 and os.sep + "rust" + os.sep not in f]
        self.assertTrue(files)
        for f in files:
            with open(f, "rb") as fh:
                data = fh.read()
            k, p = both(F.decode, data)
            if isinstance(k, F.Bitmap):
                self.assertEqual((k.w, k.h, k.data), (p.w, p.h, p.data), f)
            else:
                self.assertEqual(k, p, f)
            # damaged copies: cut short, bytes flipped
            rng = random.Random(len(data))
            for _ in range(6):
                d = bytearray(data[:rng.randint(len(data) // 2, len(data))])
                for _k in range(rng.randint(0, 4)):
                    i = rng.randrange(len(d))
                    d[i] = rng.randrange(256)
                k, p = both(F.decode, bytes(d))
                if isinstance(k, F.Bitmap) and isinstance(p, F.Bitmap):
                    self.assertEqual((k.w, k.h, k.data), (p.w, p.h, p.data), f)
                else:
                    self.assertEqual(k, p, f)

    def test_scaled(self):
        rng = random.Random(3)
        for _ in range(400):
            w, h = rng.randint(1, 30), rng.randint(1, 30)
            alpha = rng.random() < 0.5
            data = bytes(rng.randrange(256) if (i % 4 != 3 or alpha) else 255
                         for i in range(w * h * 4))
            bm = F.Bitmap(w, h, data)
            tw, th = rng.randint(0, 40), rng.randint(0, 40)
            k, p = both(lambda: F.Bitmap(w, h, data).scaled(tw, th))
            self.assertEqual((k.w, k.h, k.data), (p.w, p.h, p.data), (w, h, tw, th, alpha))
            del bm


if __name__ == "__main__":
    unittest.main()
