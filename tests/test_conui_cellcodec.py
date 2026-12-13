"""
console_ui.cellcodec (conmux plan, group U4): the cell codec of
``docs/cellcodec.md``.

- constants against the data contract and console_ui's attribute bits;
- varints;
- the worked example of the spec, byte for byte;
- round-trip fuzz: 100 000 random rows (keyframes and diffs with top
  advances, spans, new styles and links, wide glyphs, clusters, lone
  placeholders, trailing blanks) decode into a mirror equal to a model
  (``CONUI_CODEC_FUZZ_N`` sets the row count);
- every strict prefix of sample frames raises CodecError;
- hostile frames (huge counts, undefined ids, rows outside the mirror,
  non-canonical forms) raise CodecError and void the mirror; random byte
  mutations raise CodecError or decode, never anything else;
- the Screen vocabulary helpers.
"""
import ast
import itertools
import os
import random
import sys
import types
import unittest
from array import array

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import cellcodec as cc  # noqa: E402
from console_ui.cellcodec import CodecError, Mirror, encode_frame  # noqa: E402

V = cc.encode_varint


def row_of(glyphs, ids=None, gen=1):
    n = len(glyphs)
    return [list(glyphs), array("I", ids if ids is not None else [0] * n), gen]


# ---------------------------------------------------------------------------- #
class TestConstants(unittest.TestCase):
    def test_contract_values(self):
        self.assertEqual(cc.COLOR_DEFAULT, 0)
        self.assertEqual(cc.COLOR_INDEX, 0x01000000)
        self.assertEqual(cc.COLOR_RGB, 0x02000000)
        self.assertEqual((cc.HIDDEN, cc.UNDERLINE2, cc.UNDERCURL, cc.OVERLINE),
                         (0x80, 0x100, 0x200, 0x400))
        self.assertEqual(cc.DEFAULT_STYLE, (0, 0, 0, 0, 0))
        self.assertEqual(cc.color_index(200), 0x010000C8)
        self.assertEqual(cc.color_rgb(1, 2, 3), 0x02010203)

    def test_screen_bits_are_console_uis(self):
        from console_ui import screen
        for name in ("BOLD", "UNDERLINE", "ITALIC", "REVERSE", "DIM", "BLINK", "STRIKE"):
            self.assertEqual(getattr(cc, name), getattr(screen, name), name)
        self.assertEqual(cc.SCREEN_ATTRS, 127)

    def test_xterm_palette_is_screens(self):
        from console_ui import screen
        self.assertEqual(cc.xterm_palette(),
                         ["#%02x%02x%02x" % rgb for rgb in screen.XTERM_256])

    def test_imports_standard_library_only(self):
        path = os.path.join(REPO, "console_ui", "cellcodec.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom):
                self.assertEqual(n.level, 0, "relative import")
                names.add(n.module.split(".")[0])
        self.assertLessEqual(names, {"array", "itertools", "operator", "re", "sys"})


class TestVarint(unittest.TestCase):
    def test_round_trip(self):
        for v in (0, 1, 127, 128, 255, 300, 16383, 16384, 2 ** 32 - 1, 2 ** 63, 2 ** 64 - 1):
            b = V(v)
            self.assertEqual(cc.decode_varint(b), (v, len(b)))
        self.assertEqual(V(300), b"\xac\x02")
        self.assertEqual(len(V(2 ** 64 - 1)), 10)

    def test_rejects(self):
        for bad in (b"", b"\x80", b"\xff" * 10 + b"\x01", b"\x80\x00", b"\xff" * 9 + b"\x7f"):
            with self.assertRaises(CodecError, msg=bad.hex()):
                cc.decode_varint(bad)
        for v in (-1, 2 ** 64):
            with self.assertRaises(CodecError):
                V(v)


# ---------------------------------------------------------------------------- #
def worked_example():
    """The frames of the worked example in docs/cellcodec.md."""
    styles = [(cc.color_index(2), 0, cc.BOLD, 0, 0),
              (cc.color_rgb(0xFF, 0x80, 0x00), 0, cc.UNDERLINE | cc.UNDERCURL, 0, 1)]
    links = ["https://x.io"]
    r0 = row_of(list("$ ls") + [" "] * 6, [1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    r1 = row_of(["a", "漢", "", "é", "b"] + [" "] * 5, [0, 2, 2, 2, 0, 0, 0, 0, 0, 0])
    key = encode_frame([(0, r0), (1, r1)], epoch=1, gen=7, top=0, ack=0, full=True,
                       size=(10, 2), cursor=(4, 0, True, 2), styles=styles, links=links)
    r2 = row_of(list("ok") + [" "] * 8)
    diff = encode_frame([(1, r2, 0, 2)], epoch=1, gen=8, top=1, ack=5,
                        cursor=(2, 1, True, 2))
    return key, diff


KEY_HEX = ("03 01 07 00 00 0a 02 04 00 05 01 01 0c 68 74 74 70 73 3a 2f 2f 78 2e 69 6f "
           "02 01 23 01 02 00 00 01 00 80 ff 02 01 00 02 02 00 01 "
           "02 00 00 0a 02 05 01 00 01 09 06 00 04 24 20 6c 73 "
           "01 00 0a 03 05 00 02 00 01 03 06 05 02 01 03 00 04 08 61 e6 bc a2 65 cc 81 62")
DIFF_HEX = "02 01 08 01 05 02 01 05 00 00 01 01 00 02 01 00 00 00 02 6f 6b"


class TestWorkedExample(unittest.TestCase):
    def test_bytes_match_the_spec(self):
        key, diff = worked_example()
        self.assertEqual(key.hex(" "), KEY_HEX)
        self.assertEqual(diff.hex(" "), DIFF_HEX)

    def test_decodes(self):
        key, diff = worked_example()
        m = Mirror()
        self.assertEqual(m.apply(key), [0, 1])
        self.assertEqual(m.rows[1][0], ["a", "漢", "", "é", "b"] + [" "] * 5)
        self.assertEqual(list(m.rows[1][1]), [0, 2, 2, 2, 0, 0, 0, 0, 0, 0])
        self.assertEqual(m.links, ["", "https://x.io"])
        self.assertEqual(m.cursor, (4, 0, True, 2))
        self.assertEqual(m.apply(diff), [1])
        self.assertEqual(m.shift, 1)
        self.assertEqual(m.ack, 5)
        self.assertEqual(m.rows[0][0][:5], ["a", "漢", "", "é", "b"])
        self.assertEqual(m.rows[1][0], ["o", "k"] + [" "] * 8)
        self.assertEqual((m.rows[0][2], m.rows[1][2]), (7, 8))


# ---------------------------------------------------------------------------- #
ASCII = [[c] for c in "abcdefghijklmnopqrstuvwxyz ABCXYZ0123456789.,;:-_/|$#[]()"]
TOKENS = ASCII + [[" "]] * 20 + [
    ["é"], ["─"], ["█"], ["·"],                 # one code point
    ["漢", ""], ["字", ""], ["\U0001f600", ""], ["Ａ", ""],   # wide
    ["é"], ["x́̂"], ["❤️", ""],          # clusters
    ["á", ""], [""], ["\U0001f1e9\U0001f1ea", ""],           # wide cluster, lone ""
]
WEIGHTS = [10] * len(ASCII) + [10] * 20 + [3] * 14


def rand_colour(rng):
    r = rng.random()
    if r < 0.4:
        return 0
    if r < 0.7:
        return cc.color_index(rng.randrange(256))
    return cc.color_rgb(rng.randrange(256), rng.randrange(256), rng.randrange(256))


def rand_style(rng, nlinks):
    return (rand_colour(rng), rand_colour(rng), rng.randrange(0x800) if rng.random() < 0.5 else 0,
            rand_colour(rng) if rng.random() < 0.2 else 0,
            rng.randrange(nlinks) if rng.random() < 0.2 else 0)


def rand_glyphs(rng, n):
    if rng.random() < 0.0005:           # a cluster past 255 code points
        return ["z" + "́" * 300] + [" "] * (n - 1)
    cells = list(itertools.chain.from_iterable(rng.choices(TOKENS, WEIGHTS, k=n)))[:n]
    r = rng.random()
    if r < 0.3:
        t = rng.randint(0, n)
        cells[n - t:] = [" "] * t
    elif r < 0.35:
        cells = [" "] * n
    return cells


def rand_ids(rng, n, nstyles):
    r = rng.random()
    if r < 0.35 or nstyles == 1:
        return array("I", [rng.randrange(nstyles)]) * n
    if r < 0.7:
        out = array("I")
        while len(out) < n:
            out += array("I", [rng.randrange(nstyles)]) * rng.randint(1, 12)
        return out[:n]
    return array("I", rng.choices(range(nstyles), k=n))


class TestFuzzRoundTrip(unittest.TestCase):
    """Random keyframes and diffs against a list model of the mirror."""

    def check_rows(self, m, model, ys=None):
        for y in (range(len(model)) if ys is None else ys):
            got, want = m.rows[y], model[y]
            self.assertEqual(got[0], want[0], "glyphs of row %d" % y)
            self.assertEqual(got[1], want[1], "styles of row %d" % y)
            self.assertEqual(got[2], want[2], "gen of row %d" % y)
            self.assertEqual(len(got[0]), len(got[1]))

    def test_fuzz(self):
        target = int(os.environ.get("CONUI_CODEC_FUZZ_N", "100000"))
        rng = random.Random(0xC0DEC)
        m = Mirror()
        rows_done = frames = 0
        cols = height = 0
        while rows_done < target:
            # ---- keyframe
            if rng.random() < 0.7 or not cols:
                cols, height = rng.randint(1, 140), rng.randint(1, 40)
            epoch = rng.randrange(1 << 40)
            gen = rng.randrange(1 << 20)
            top = rng.choice((0, rng.randrange(1 << 62)))
            links = [""] + ["https://h%d.example/%s" % (i, "é" * rng.randrange(4))
                            for i in range(rng.randrange(4))]
            styles = [cc.DEFAULT_STYLE] + [rand_style(rng, len(links))
                                           for _ in range(rng.choice((0, 3, 40)))]
            model = []
            items = []
            for y in range(height):
                if rng.random() < 0.1:          # left out: blank in the mirror
                    model.append([[" "] * cols, array("I", [0]) * cols, gen])
                    continue
                r = [rand_glyphs(rng, cols), rand_ids(rng, cols, len(styles)), 0]
                if rng.random() < 0.1:          # longer than the pane (after a shrink)
                    r[0] += ["q"] * 3
                    r[1] += array("I", [0]) * 3
                items.append((y, r))
                model.append([r[0][:cols], r[1][:cols], gen])
            cursor = (rng.randint(0, cols), rng.randrange(height), rng.random() < 0.5,
                      rng.randint(0, 6))
            data = encode_frame(items, epoch=epoch, gen=gen, top=top, full=True,
                                size=(cols, height), cursor=cursor,
                                styles=styles[1:], links=links[1:])
            self.assertEqual(m.apply(data), list(range(height)))
            self.assertTrue(m.valid and m.full)
            self.assertEqual((m.cols, m.height, m.epoch, m.gen, m.top, m.cursor),
                             (cols, height, epoch, gen, top, cursor))
            self.assertEqual(m.styles, styles)
            self.assertEqual(m.links, links)
            self.check_rows(m, model)
            rows_done += len(items)
            frames += 1
            # ---- diffs
            for _ in range(rng.randint(1, 25)):
                gen += rng.randint(0, 3)
                shift = 0
                r = rng.random()
                if r < 0.25:
                    shift = rng.randint(1, 3)
                elif r < 0.28:
                    shift = height + rng.randrange(5)
                top += shift
                if shift >= height:
                    model = [[[" "] * cols, array("I", [0]) * cols, gen] for _ in range(height)]
                elif shift:
                    del model[:shift]
                    model += [[[" "] * cols, array("I", [0]) * cols, gen] for _ in range(shift)]
                lbase, sbase = len(links), len(styles)
                if rng.random() < 0.1:
                    links.append("file:///tmp/%d" % rng.randrange(1000))
                if rng.random() < 0.3:
                    styles += [rand_style(rng, len(links)) for _ in range(rng.randint(1, 30))]
                items = []
                ys = []
                for _ in range(rng.randint(0, min(height, 8))):
                    y = rng.randrange(height)
                    srow = [rand_glyphs(rng, cols), rand_ids(rng, cols, len(styles)), 0]
                    if rng.random() < 0.5:
                        items.append((y, srow))
                        x0, x1 = 0, cols
                    else:
                        x0 = rng.randrange(cols)
                        x1 = rng.randint(x0 + 1, cols + 2)
                        items.append((y, srow, x0, x1))
                        x1 = min(x1, cols)
                    model[y][0][x0:x1] = srow[0][x0:x1]
                    model[y][1][x0:x1] = srow[1][x0:x1]
                    model[y][2] = gen
                    ys.append(y)
                ack = rng.randrange(1 << 32)
                cursor = None
                if rng.random() < 0.5:
                    cursor = (rng.randint(0, cols), rng.randrange(height), True, 0)
                data = encode_frame(items, epoch=epoch, gen=gen, top=top, ack=ack,
                                    size=(cols, height), cursor=cursor,
                                    styles=styles[sbase:], style_base=sbase,
                                    links=links[lbase:], link_base=lbase)
                before = m.cursor
                self.assertEqual(m.apply(data), ys)
                self.assertEqual((m.top, m.gen, m.ack, m.shift, m.full),
                                 (top, gen, ack, shift, False))
                self.assertEqual(m.cursor, before if cursor is None else cursor)
                self.check_rows(m, model, set(ys) | set(range(height - min(shift, height), height)))
                rows_done += len(items)
                frames += 1
            self.assertEqual(m.styles, styles)
            self.assertEqual(m.links, links)
            self.check_rows(m, model)
        self.assertGreaterEqual(rows_done, target)


# ---------------------------------------------------------------------------- #
def sample_frames():
    """(keyframe, [diffs]) touching every part of the format."""
    styles = [(cc.color_index(1), cc.color_rgb(9, 9, 9), cc.BOLD | cc.HIDDEN, cc.color_index(3), 1),
              (cc.color_rgb(1, 2, 3), 0, 0x7FF, 0, 2), (0, cc.color_index(255), 0, 0, 0)]
    links = ["https://a.example/é", "file:///x"]
    rows = [row_of(list("hello world") + [" "] * 9, [1] * 5 + [0] + [2] * 5 + [0] * 9),
            row_of(["漢", "", "x́", "", "", "a"] + list("bcdefghijklmn") + [" "],
                   list(range(4)) * 5),
            row_of([" "] * 20),
            row_of(["z" + "́" * 300] + list("0123456789abcdefghi"), [3] * 20)]
    key = encode_frame(list(enumerate(rows)), epoch=3, gen=10, top=1 << 40, ack=1, full=True,
                       size=(20, 4), cursor=(20, 3, False, 5), styles=styles, links=links)
    d1 = encode_frame([(3, row_of(list("abc") + [" "] * 17, [1, 2, 3] + [0] * 17), 1, 3)],
                      epoch=3, gen=11, top=(1 << 40) + 2, ack=99, cursor=(0, 0, True, 1),
                      styles=[(0, 0, cc.ITALIC, 0, 3)], style_base=4,
                      links=["https://b.example"], link_base=3)
    d2 = encode_frame([(0, rows[1]), (2, rows[0], 4, 9)], epoch=3, gen=12, top=(1 << 40) + 9)
    return key, [d1, d2]


class TestTruncation(unittest.TestCase):
    def test_every_prefix_of_the_keyframe(self):
        key, _ = sample_frames()
        Mirror().apply(key)
        for i in range(len(key)):
            m = Mirror()
            with self.assertRaises(CodecError, msg="prefix %d of %d" % (i, len(key))):
                m.apply(key[:i])
            self.assertFalse(m.valid)

    def test_every_prefix_of_the_diffs(self):
        key, diffs = sample_frames()
        for d in diffs:
            m = Mirror()
            m.apply(key)
            m.apply(d)                          # whole: fine
            for i in range(len(d)):
                m = Mirror()
                m.apply(key)
                with self.assertRaises(CodecError, msg="prefix %d of %d" % (i, len(d))):
                    m.apply(memoryview(d)[:i])
                self.assertFalse(m.valid)

    def test_prefixes_of_the_worked_example_and_a_big_frame(self):
        key, diff = worked_example()
        rng = random.Random(7)
        rows = [(y, row_of(rand_glyphs(rng, 50), rand_ids(rng, 50, 4))) for y in range(6)]
        big = encode_frame(rows, epoch=1, gen=1, full=True, size=(50, 6),
                           styles=[rand_style(rng, 1) for _ in range(3)])
        for frame in (key, big):
            for i in range(len(frame)):
                with self.assertRaises(CodecError):
                    Mirror().apply(frame[:i])
        for i in range(len(diff)):
            m = Mirror()
            m.apply(key)
            with self.assertRaises(CodecError):
                m.apply(diff[:i])


# ---------------------------------------------------------------------------- #
def hdr(flags=0, epoch=1, gen=1, top=0, ack=0):
    return bytes([flags]) + V(epoch) + V(gen) + V(top) + V(ack)


KEYHDR = hdr(cc.FLAG_FULL) + V(4) + V(2)        # a 4x2 keyframe
ROW_BLANK = V(0) + V(0) + V(4) + V(1) + b"\x00" + V(4) + V(0) + V(0)   # y 0, all blank


class TestHostile(unittest.TestCase):
    def rejects(self, data, mirror=None):
        m = mirror if mirror is not None else Mirror()
        with self.assertRaises(CodecError):
            m.apply(data)
        self.assertFalse(m.valid)

    def keyed(self):
        m = Mirror()
        m.apply(KEYHDR + V(0) + V(0) + V(0))
        return m

    def test_minimal_frames_decode(self):
        m = Mirror()
        self.assertEqual(m.apply(KEYHDR + V(0) + V(0) + V(1) + ROW_BLANK), [0, 1])
        self.assertEqual(m.apply(hdr() + V(0) + V(0) + V(0)), [])

    def test_huge_counts(self):
        for tail in (V(0) + V(0) + V(2 ** 40),                  # rows
                     V(0) + V(2 ** 40) + V(1) + b"\x00\x00",     # styles
                     V(0) + V(cc.MAX_STYLES) + V(1) + b"\x00\x00",
                     V(2 ** 40) + V(1),                          # links
                     V(1) + V(1) + V(2 ** 30) + b"x",            # URL length
                     V(1) + V(1) + V(cc.MAX_URL + 1) + b"x" * (cc.MAX_URL + 1),
                     V(0) + V(0) + V(1) + V(0) + V(0) + V(4) + V(2 ** 30) + b"\x00",  # runs
                     V(0) + V(0) + V(1) + V(0) + V(0) + V(4) + V(1) + b"\x00" + V(0) + V(2 ** 30),
                     V(0) + V(0) + V(1) + V(0) + V(0) + V(4) + V(1) + b"\x00" + V(0) + V(0)
                     + V(2 ** 30) + b"abcd"):
            self.rejects(KEYHDR + tail)

    def test_size_limits(self):
        for c, h in ((0, 1), (1, 0), (cc.MAX_COLS + 1, 1), (1, cc.MAX_HEIGHT + 1), (2048, 2048)):
            self.rejects(hdr(cc.FLAG_FULL) + V(c) + V(h) + V(0) + V(0) + V(0))

    def test_header_rules(self):
        self.rejects(bytes([0x04]) + KEYHDR[1:] + V(0) + V(0) + V(0))   # unknown flag
        self.rejects(hdr() + V(0) + V(0) + V(0))                        # diff first
        m = self.keyed()
        self.rejects(hdr(epoch=2) + V(0) + V(0) + V(0), m)              # other epoch
        m = self.keyed()
        m.apply(hdr(gen=5, top=5) + V(0) + V(0) + V(0))
        self.rejects(hdr(gen=4, top=5) + V(0) + V(0) + V(0), m)         # gen back
        m = self.keyed()
        m.apply(hdr(gen=5, top=5) + V(0) + V(0) + V(0))
        self.rejects(hdr(gen=5, top=4) + V(0) + V(0) + V(0), m)         # top back
        m = self.keyed()
        self.rejects(hdr() + V(0) + V(0) + V(0) + b"\x00", m)           # trailing byte

    def test_cursor(self):
        for cx, cy, st in ((5, 0, 0), (0, 2, 0), (0, 0, 0x10), (0, 0, 7 << 1)):
            self.rejects(bytes([cc.FLAG_FULL | cc.FLAG_CURSOR]) + KEYHDR[1:]
                         + V(cx) + V(cy) + bytes([st]) + V(0) + V(0) + V(0))

    def test_tables(self):
        def st(*cols):            # one style def, every column 4 bytes wide
            w = 0
            body = b""
            for i, v in enumerate(cols):
                w |= 3 << (2 * i)
                body += v.to_bytes(4, "little")
            return V(1) + V(1) + bytes([w & 0xFF, w >> 8]) + body
        self.rejects(KEYHDR + V(0) + V(1) + V(0) + b"\x00\x00")          # style base 0
        self.rejects(KEYHDR + V(1) + V(0) + V(1) + b"x" + V(0) + V(0))  # link base 0
        self.rejects(KEYHDR + V(0) + st(0x03000000, 0, 0, 0, 0) + V(0))  # colour tag 3
        self.rejects(KEYHDR + V(0) + st(5, 0, 0, 0, 0) + V(0))           # no tag
        self.rejects(KEYHDR + V(0) + st(0, 0, 0x10000, 0, 0) + V(0))     # attrs > 16 bits
        self.rejects(KEYHDR + V(0) + st(0, 0, 0, 0, 1) + V(0))           # undefined link
        self.rejects(KEYHDR + V(0) + V(1) + V(1) + b"\x00\x04" + V(0))  # bad widths word
        self.rejects(KEYHDR + V(1) + V(1) + V(2) + b"\xff\xfe" + V(0) + V(0))   # bad UTF-8
        m = self.keyed()                                                 # diff, wrong mark
        self.rejects(hdr() + V(0) + V(1) + V(2) + b"\x00\x00" + V(0), m)
        Mirror().apply(KEYHDR + V(0) + st(cc.COLOR_MAX, 0, 0xFFFF, 0, 0) + V(0))

    def test_rows(self):
        def row(y=0, x0=0, n=4, k=1, wb=0, cols=b"", t=4, e=0, exc=b"", text=b""):
            return (V(y) + V(x0) + V(n) + V(k) + bytes([wb]) + cols + V(t) + V(e) + exc
                    + V(len(text)) + text)
        m = self.keyed()
        m.apply(hdr() + V(0) + V(0) + V(1) + row(1, 1, 3, t=3))         # fine
        bad = [row(y=2), row(x0=1), row(n=0, t=0), row(n=5, t=5),        # outside
               row(k=0), row(k=5), row(wb=0x10), row(k=1, wb=4),          # run header
               row(k=2, wb=0), row(k=1, wb=1, cols=b"\x01"),              # undefined style
               row(k=2, wb=4, cols=b"\x01\x02"),                          # lengths != n
               row(k=2, wb=4, cols=b"\x04\x00"),                          # zero length
               row(t=5), row(t=0, text=b"abc"), row(t=0, text=b"abcde"),  # text count
               row(t=0, e=1, exc=V(0) + V(1), text=b"bcd"),               # value 1
               row(t=0, e=1, exc=V(0) + V(2), text=b"abcd"),              # value 2
               row(t=0, e=1, exc=V(3) + V(3), text=b"abcd"),              # wide past row
               row(t=0, e=1, exc=V(0) + V(6), text=b"abcd"),              # text short
               row(t=0, e=5, exc=(V(0) + V(0)) * 5),                       # e > cells
               row(t=0, text=b"ab\xffd")]                                 # bad UTF-8
        for b in bad:
            m = self.keyed()
            self.rejects(hdr() + V(0) + V(0) + V(1) + b, m)
        key_partial = KEYHDR + V(0) + V(0) + V(1) + row(n=3, t=3)
        self.rejects(key_partial)
        self.rejects(KEYHDR + V(0) + V(0) + V(2) + ROW_BLANK + ROW_BLANK)   # repeated

    def test_exception_forms_decode(self):
        m = self.keyed()
        text = "漢é".encode()
        m.apply(hdr() + V(0) + V(0) + V(1) + V(0) + V(0) + V(4) + V(1) + b"\x00"
                + V(0) + V(3) + V(0) + V(3) + V(0) + V(4) + V(0) + V(0) + V(len(text)) + text)
        self.assertEqual(m.rows[0][0], ["漢", "", "é", ""])

    def test_random_mutations(self):
        key, diffs = sample_frames()
        rng = random.Random(11)
        n = int(os.environ.get("CONUI_CODEC_MUTATIONS", "20000"))
        ok = 0
        for i in range(n):
            base = key if i % 2 else rng.choice(diffs)
            b = bytearray(base)
            for _ in range(rng.randint(1, 4)):
                r = rng.random()
                p = rng.randrange(len(b))
                if r < 0.6:
                    b[p] = rng.randrange(256)
                elif r < 0.8:
                    del b[p]
                else:
                    b.insert(p, rng.randrange(256))
            m = Mirror()
            if base is not key:
                m.apply(key)
            try:
                m.apply(bytes(b))
                ok += 1
            except CodecError:
                self.assertFalse(m.valid)
        self.assertLess(ok, n)


# ---------------------------------------------------------------------------- #
class TestEncoder(unittest.TestCase):
    def test_runs_and_trailing_blanks(self):
        r = row_of(list("ab") + [" "] * 98, [5] * 2 + [0] * 98)
        data = encode_frame([(0, r)], gen=1)
        # header 5, links 1, styles 1, nrows 1; row: y x0 n 3, runs k wb + ids 05 00
        # + lengths 02 62 = 6, text t e len "ab" = 5: the 98 blanks cost one byte
        self.assertEqual(len(data), 5 + 1 + 1 + 1 + 3 + 6 + 5)
        self.assertEqual(data[-11:], bytes([2, 5, 5, 0, 2, 98, 98, 0, 2]) + b"ab")

    def test_a_style_per_cell_has_no_length_column(self):
        styles = [(cc.color_rgb(i, 0, 0), 0, 0, 0, 0) for i in range(6)]
        r = row_of(list("abcdef"), [1, 2, 3, 4, 5, 6])
        data = encode_frame([(0, r)], full=True, size=(6, 1), styles=styles)
        self.assertIn(bytes([0, 0, 6, 6, 0x01, 1, 2, 3, 4, 5, 6, 0, 0, 6]) + b"abcdef", data)
        m = Mirror()
        m.apply(data)
        self.assertEqual(m.rows[0][1], r[1])

    def test_spans_clamped_and_empty_spans_dropped(self):
        r = row_of(list("abcdef"))
        data = encode_frame([(0, r, 4, 99), (1, r, 3, 3), (2, r, 5, 2)], size=(5, 3))
        m = Mirror()
        m.apply(encode_frame([], full=True, size=(5, 3)))
        self.assertEqual(m.apply(data), [0])
        self.assertEqual(m.rows[0][0], [" ", " ", " ", " ", "e"])

    def test_rejects(self):
        with self.assertRaises(CodecError):
            encode_frame([], full=True)
        with self.assertRaises(CodecError):
            encode_frame([], full=True, size=(10, 2), style_base=3)
        with self.assertRaises(CodecError):
            encode_frame([(0, row_of("ab"))], full=True, size=(3, 1))
        with self.assertRaises(CodecError):
            encode_frame([], epoch=-1)
        with self.assertRaises(CodecError):
            encode_frame([], styles=[(1 << 33, 0, 0, 0, 0)])
        with self.assertRaises(CodecError):
            encode_frame([(0, row_of(["\ud800"]))])
        with self.assertRaises(CodecError):
            encode_frame([], cursor=(0, 0, True, 7))

    def test_keyframe_reuses_rows_and_blanks_the_rest(self):
        m = Mirror()
        m.apply(encode_frame([(0, row_of("abc")), (1, row_of("def"))], gen=1, full=True,
                             size=(3, 2)))
        first = m.rows[1]
        m.apply(encode_frame([(0, row_of("xyz"))], gen=2, epoch=2, full=True, size=(3, 2)))
        self.assertIs(m.rows[1], first)
        self.assertEqual(m.rows[1], [[" "] * 3, array("I", [0, 0, 0]), 2])
        self.assertEqual(m.rows[0][0], ["x", "y", "z"])


class TestScreenVocabulary(unittest.TestCase):
    def test_table_and_expand(self):
        pal = cc.xterm_palette()
        pal[1] = "#aa0000"
        styles = [cc.DEFAULT_STYLE,
                  (cc.color_index(1), cc.color_rgb(1, 2, 3), cc.BOLD | cc.OVERLINE, 0, 0),
                  (cc.color_index(200), cc.color_index(1), cc.HIDDEN | cc.ITALIC, 0, 0),
                  (0, 0, cc.UNDERLINE | cc.UNDERCURL, 0, 0), (0, 0, cc.UNDERCURL, 0, 0),
                  (cc.color_rgb(255, 255, 255), 0, cc.HIDDEN, 0, 0)]
        table = cc.screen_table(styles[:2], pal, "text", "winBg")
        table = cc.screen_table(styles, pal, "text", "winBg", table)
        fgs, bgs, ats = table
        self.assertEqual(fgs, ["text", "#aa0000", "#aa0000", "text", "text", "winBg"])
        self.assertEqual(bgs, ["winBg", "#010203", "#aa0000", "winBg", "winBg", "winBg"])
        self.assertEqual(ats, [0, cc.BOLD, cc.ITALIC, cc.UNDERLINE, cc.UNDERLINE, 0])
        ch, fg, bg, at = cc.expand_row(["a", "漢", "", "b"], array("I", [1, 2, 2, 0]), table)
        self.assertEqual(ch, ["a", "漢", "", "b"])
        self.assertEqual(fg, ["#aa0000", "#aa0000", "#aa0000", "text"])
        self.assertEqual(bg, ["#010203", "#aa0000", "#aa0000", "winBg"])
        self.assertEqual(at, [cc.BOLD, cc.ITALIC, cc.ITALIC, 0])
        self.assertEqual(cc.color_hex(cc.color_index(196)), "#ff0000")
        self.assertIsNone(cc.color_hex(0))
        self.assertEqual(cc.screen_attrs(cc.UNDERLINE2 | cc.HIDDEN | cc.STRIKE),
                         cc.UNDERLINE | cc.STRIKE)

    def test_expanded_row_draws_on_a_screen(self):
        from console_ui.screen import Screen
        key, _ = worked_example()
        m = Mirror()
        m.apply(key)
        table = cc.screen_table(m.styles)
        scr = Screen(10, 2)
        for y in range(2):
            ch, fg, bg, at = cc.expand_row(m.rows[y][0], m.rows[y][1], table)
            scr.cells(0, y, ch, [f or "#c0c0c0" for f in fg], [b or "#000000" for b in bg], at)
        self.assertEqual(scr.ch[10:15], ["a", "漢", "", "é", "b"])
        self.assertEqual(scr.fg[0], "#00cd00")


if __name__ == "__main__":
    unittest.main()
