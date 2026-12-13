"""conmux plan U5.4: the Rust emulator against the Python one.

``console_ui.vt.PyVt`` is the reference; ``console_ui.vt.Vt`` is the Rust
emulator when the accelerator is active (the tests are skipped when it is
not). Both get the same input in the same chunks and must agree after every
chunk on what a mirror sees (generation, top, epoch, the rows written,
cursor, modes, replies, clipboard writes, spilled blocks) and, every few
chunks and at the end, on everything else: the grids with their
generations, the style and link tables, the history in every tier with the
bytes of its blocks, the wrap marks, the parser's state, what REP repeats,
and that a snapshot of either restores in the other.

Input: random bytes, random pieces of escape sequences and text (narrow,
wide, combining, joiners), plain and coloured floods that take the bulk
paths, and the recorded streams of ``tests/vt_corpus`` cut at random
points; with random resizes, history limits and housekeeping in between.

The count of chunks is ``CONUI_VT_FUZZ`` (default 6000). The gate of U5.4
is 0 mismatches over 10^6:

    CONUI_VT_FUZZ=1000000 python -m tests.test_core_vt_parity
"""
import glob
import json
import os
import random
import struct
import subprocess
import sys
import unittest
import zlib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import vt  # noqa: E402

NATIVE = vt.Vt is not vt.PyVt
CHUNKS = int(os.environ.get("CONUI_VT_FUZZ", "6000"))
CORPUS = sorted(glob.glob(os.path.join(REPO, "tests", "vt_corpus", "*.raw")))

PIECES = [
    b"\x1b", b"[", b"]", b"P", b"\\", b"\x07", b";", b":", b"?", b">", b"<", b"=", b"!", b"$", b" ", b"#",
    b"0", b"1", b"2", b"3", b"4", b"5", b"7", b"8", b"9", b"10", b"25", b"38", b"48", b"1049", b"2004",
    b"m", b"H", b"J", b"K", b"h", b"l", b"r", b"L", b"M", b"@", b"P", b"X", b"b", b"S", b"T", b"A", b"B",
    b"C", b"D", b"E", b"G", b"d", b"n", b"c", b"q", b"u", b"s", b"t", b"p", b"g", b"I", b"Z", b"f",
    b"\r", b"\n", b"\r\n", b"\t", b"\x08", b"\x0e", b"\x0f", b"\x18", b"\x1a", b"\x7f", b"\x00",
    b"a", b"bc", b"hello world", b"x" * 30, b"~", b"_", b"q", b"(0", b"(B", b")0", b"7", b"8", b"c", b"D", b"M",
    "é".encode(), "ж".encode(), "漢".encode(), "字".encode(), "\u0301".encode(), "\u200d".encode(),
    "\ufe0f".encode(), "\ufe0e".encode(), "\U0001f600".encode(), "\U0001f1e9".encode(), "\U0001f3fd".encode(),
    "\u2764".encode(), "─".encode(), "\U00010400".encode(), "\u00a0".encode(), "\u0661".encode(),
    b"\xc2\x9b", b"\xc2\x9d", b"\xc2\x90", b"\xc2\x9c", b"\xc2\x85", b"\xc2\x8d", b"\xff", b"\xe6\xbc", b"\xf0\x9f",
    # characters str.isdigit() takes and int() does not, alone and as the
    # number of an OSC (the Python emulator raised on these), and digits of
    # other scripts, which are numbers
    "\u00b2".encode(), "\u2460".encode(), "\u0969".encode(), "\uff11".encode(), "\u2075".encode(),
    b"\x1b]\xc2\xb2\x07", "\x1b]1\u00b2;?\x07".encode(), "\x1b]\u2460\u2461;x\x1b\\".encode(),
    "\x1b]\u0661\u0660;?\x07".encode(), "\x1b]\uff11\uff12;?\x07".encode(), "\x1b]\u00b9\u0660;?\x07".encode(),
    b"\x1b[m", b"\x1b[0m", b"\x1b[1;31m", b"\x1b[38;5;196m", b"\x1b[48;2;1;2;3m", b"\x1b[4:3m", b"\x1b[K",
    b"\x1b[2J", b"\x1b[H", b"\x1b[5;5H", b"\x1b[?1049h", b"\x1b[?1049l", b"\x1b[?7l", b"\x1b[?7h", b"\x1b[4h",
    b"\x1b[4l", b"\x1b[?6h", b"\x1b[?6l", b"\x1b[2;4r", b"\x1b[r", b"\x1b[3J", b"\x1b[6n", b"\x1b[c",
    b"\x1b]0;title\x07", b"\x1b]8;;http://example.org/\x1b\\", b"\x1b]8;;\x07", b"\x1b]52;c;aGVsbG8=\x07",
    b"\x1b]133;A\x07", b"\x1b]133;B\x07", b"\x1b]133;C\x07", b"\x1b]133;D\x07", b"\x1b]133;D;0\x07",
    b"\x1b]133;D;7\x1b\\", b"\x1b]133;D;err=1;x\x07", b"\x1b]133;A;k=v\x1b\\", b"\x1b]133;E;x\x07", b"\x1b]133;\x07",
    b"\x1b]133;A\x07$ \x1b]133;B\x07ls\r\n\x1b]133;C\x07a b c\r\n\x1b]133;D;0\x07",
    b"\x1b]133;D;2\x07\x1b]133;A\x07\x1b]133;B\x07\x1b]133;C\x07", b"\x1b]133;D;" + b"9" * 80 + b"\x07",
    b"\x1b]10;?\x07", b"\x1b]7;file:///tmp\x1b\\", b"\x1bP+q544e\x1b\\", b"\x1b[?2026h",
    b"\x1b[>1u", b"\x1b[<u", b"\x1b[?u", b"\x1b[20h", b"\x1b[20l", b"\x1bH", b"\x1b[3g", b"\x1b#8", b"\x1b[!p",
    # more marks, joiners, selectors and skin tones than a cell holds (vt.MAX_CLUSTER), in one piece
    # and with something between them
    ("\u0301" * 40).encode(), ("e" + "\u0301" * 31).encode(), ("e" + "\u0301" * 33 + "x").encode(),
    ("\u200d\U0001f600" * 20).encode(), ("\u200d" * 35).encode(), ("\ufe0f" * 33).encode(),
    ("\U0001f1e9" + "\U0001f3fd" * 33 + "\U0001f1e9").encode(), ("\u6f22" + "\ufe0e\u0301" * 20).encode(),
    "\u0301\x07".encode() * 40, "\u0301\x1b[m".encode() * 33, "\u200d\x00\u2764\x07".encode() * 17,
]


def _last(v):
    last = v._last
    if not last:
        return None
    if isinstance(last, str):
        return ("s", last[-1])
    if last[-1]:
        return ("c", last[-1])
    return ("w", last[-2]) if len(last) > 1 else None


def _saved(v):
    return [None if s is None else
            (s[0], s[1], bool(s[2]), s[3], bool(s[4]), s[5] is not None, s[6] is not None, s[7])
            for s in v._saved]


def light(v):
    """What a mirror reads after a feed."""
    return (v.gen, v.top, v.epoch, v.cursor(), bool(v._wrap), v.modes.as_dict(), len(v.styles), len(v.links),
            v.title, v.unknown, v.bells, v.history_first, list(v.marks))


def full(v):
    """Everything, whatever tier a line is in."""
    stats = v.history_stats()
    stats.pop("warm_bytes")
    if not hasattr(vt.PyVt, "compressed"):
        stats.pop("pending_blocks", None)       # (X5.6 is not in the Python class yet)
    return {
        "light": light(v),
        "rows": [(list(r[0]), list(r[1]), r[2]) for r in v._rows],
        "main": [(list(r[0]), list(r[1]), r[2]) for r in v._main],
        "alt": None if v._alt is None else [(list(r[0]), list(r[1]), r[2]) for r in v._alt],
        "styles": list(v.styles), "links": list(v.links), "cwd": v.cwd, "marks": list(v.marks),
        "log": list(v.unknown_log), "tabs": list(v._tabs), "region": (v._top, v._bot), "sid": v._sid,
        "state": (bool(v._lnm), bool(v._irm), bool(v._awm), bool(v._origin), bool(v._tmode), bool(v._hfull),
                  v._gl, [g is not None for g in v._gset]),
        "saved": _saved(v), "last": _last(v), "kitty": [list(k) for k in v._kitty],
        "xtsave": dict(v._xtsave), "parser": (v._st, v._pbuf, v._ibuf, v._slen),
        "stats": stats, "ht": list(v._ht), "hr": list(v._hr),
        "cold": [(b[0], b[1], bytes(b[2])) for b in v._cold], "nraw": v._nraw, "hfirst": v._hfirst,
        "wm": dict(v._wm), "wa": None if v._wa is None else dict(v._wa),
        "hist": v._hist_dump(), "wraps": v._wrap_dump(), "text": v.text(),
        "logical": v.logical_lines(),
    }


class Pair(object):
    """The two emulators and what their callbacks got."""

    def __init__(self, cols, rows, **limits):
        self.out = ([], [])
        self.py = vt.PyVt(cols, rows, on_reply=self._cb(0, "r"), on_clipboard=self._cb(0, "c"),
                          on_spill=self._cb(0, "s"), **limits)
        self.rs = vt.Vt(cols, rows, on_reply=self._cb(1, "r"), on_clipboard=self._cb(1, "c"),
                        on_spill=self._cb(1, "s"), **limits)
        self.log = []
        # the lists of marks the panes gave out first, and the last mark seen
        self.held = [self.py.marks, self.rs.marks]
        self.seen = [None, None]

    def marks(self, test):
        """The list of marks is one object, changed in place, and a mark is
        one tuple for as long as it is in the list: the marks that are new
        since the last look are found by identity, as conmux finds them."""
        new = []
        for k, v in enumerate((self.py, self.rs)):
            marks = v.marks
            if marks is not self.held[k]:
                if self.log and self.log[-1][0] == "restore":
                    self.held[k] = marks        # a restored pane has a new list
                else:
                    test.fail("%s: marks is another list after %r" % (type(v).__name__, self.log[-1:]))
            i = len(marks)
            while i > 0 and marks[i - 1] is not self.seen[k]:
                i -= 1
            new.append(marks[i:] if i or self.seen[k] is None else None)
            if marks:
                self.seen[k] = marks[-1]
        if new[0] != new[1]:
            test.fail("new marks after %r:\n py   %r\n rust %r" % (self.log[-1:], new[0], new[1]))

    def _cb(self, k, kind):
        out = self.out[k]
        return lambda *a: out.append((kind,) + tuple(bytes(x) if isinstance(x, (bytes, bytearray)) else x
                                                     for x in a))

    def both(self, name, *args):
        self.log.append((name, args))
        del self.log[:-40]
        a = getattr(self.py, name)(*args)
        b = getattr(self.rs, name)(*args)
        return a, b

    def check(self, test, deep=False):
        a, b = self.out
        if a != b:
            test.fail("callbacks differ: %r / %r\nlast calls: %r" % (a[-3:], b[-3:], self.log[-6:]))
        del a[:], b[:]
        self.marks(test)
        g0 = self.py.gen - 1
        la, lb = light(self.py), light(self.rs)
        if la == lb:
            ra = [(y, r[0], list(r[1]), r[2]) for y, r in self.py.rows_since(g0)]
            rb = [(y, r[0], list(r[1]), r[2]) for y, r in self.rs.rows_since(g0)]
            if ra != rb:
                la, lb = ra, rb
        if la != lb:
            test.fail("after %r:\n py   %r\n rust %r\nlast calls: %r" % (self.log[-1], la, lb, self.log[-6:]))
        if deep:
            fa, fb = full(self.py), full(self.rs)
            if fa != fb:
                bad = [k for k in fa if fa[k] != fb[k]]
                k = bad[0]
                test.fail("%s differ (%r):\n py   %.2000r\n rust %.2000r\nlast calls: %r"
                          % (k, bad, fa[k], fb[k], self.log[-6:]))


def tok_never():
    return 1 << 40


def chunk(rnd, mode):
    if mode == 0:                       # random bytes
        return bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 40)))
    if mode == 1:                       # pieces of sequences and text
        return b"".join(rnd.choice(PIECES) for _ in range(rnd.randint(1, 12)))
    if mode == 2 and rnd.random() < 0.2:    # a shell with prompt marks (OSC 133)
        out = []
        for i in range(rnd.randint(1, 40)):
            out.append("\x1b]133;A\x07$ \x1b]133;B\x07cmd %d\r\n\x1b]133;C\x07" % i)
            out.append("out\r\n" * rnd.randint(0, 5))
            out.append("\x1b]133;D%s%s" % (rnd.choice(["", ";0", ";1", ";127", ";x=1"]), rnd.choice(["\x07", "\x1b\\"])))
        return "".join(out).encode()
    if mode == 2:                       # a flood of lines: the bulk paths
        lines = []
        kind = rnd.randint(0, 3)
        for i in range(rnd.randint(1, 80)):
            t = ("line %d " % i) + "x" * rnd.randint(0, 60)
            if kind == 1:
                t = "\x1b[3%dm%s\x1b[0m" % (i % 8, t)
            elif kind == 2:
                t += rnd.choice(["", " größer", " жук", " 漢字", " e\u0301", " \U0001f600", " a\u200db"])
                if rnd.random() < 0.03:     # a cell over vt.MAX_CLUSTER: no bulk path
                    t += " e" + "\u0301" * rnd.choice((31, 32, 40))
            elif kind == 3 and rnd.random() < 0.1:
                t += rnd.choice(["\r", "\n", "\x1b[K", "\t"])
            lines.append(t)
        return ("\r\n".join(lines) + rnd.choice(["\r\n", "", "\r\n\r\n", "tail"])).encode()
    # mostly text
    return "".join(rnd.choice("abc xyz012 éж漢\u0301\r\n") for _ in range(rnd.randint(1, 60))).encode()


def cut_wide(rnd, p):
    """The pane made narrower through a wide glyph, and something that
    joins that glyph: wide glyphs from the new last column to the end of
    the row, the cursor saved behind them and back there after the resize
    (the last column, a wrap pending), then a selector, a mark or a joiner.
    The row keeps the glyph's second cell beyond the new width."""
    cols, rows = p.py.cols, p.py.rows
    if cols < 2:
        return
    k = rnd.randint(max(1, cols - 12), cols - 1)
    n = cols - (k - 1)
    wide = rnd.choice(["\u6f22", "\U0001f600", "\u2764\ufe0f", "\u6f22\u0301"])
    p.both("feed", "\x1b[%d;%dH%s%s\x1b7" % (rnd.randint(1, rows), k, wide * (n // 2), "x" * (n % 2)))
    p.both("resize", k, rnd.choice([rows, rows, rnd.randint(1, 30)]))
    p.both("feed", rnd.choice(["", "\x1b[?7l", "\x1b[4h"]) + "\x1b8"
           + rnd.choice(["\ufe0e", "\ufe0f", "\u0301", "\u200db", "\U0001f3fd", "\ufe0e\ufe0f", "\u200d\u6f22"])
           + rnd.choice(["", "\n\n\n\n\nx", "\x1b[1K", "\x1b[K", "xy", "\u6f22", "\x1b[2@", "\x1b[P", "\t", "\x1b[3b",
                         "\x1b[?7h\x1b[4l"]))


def session(test, rnd, n):
    """One pane fed ``n`` chunks; returns how many it took."""
    cols, rows = rnd.choice([(1, 1), (2, 3), (5, 2), (10, 4), (20, 6), (40, 10), (80, 24), (132, 5)])
    limits = rnd.choice([{}, {}, dict(history_limit=50, history_bytes=4096, warm_rows=5),
                         dict(history_limit=300, history_bytes=1 << 16, warm_rows=20),
                         dict(history_limit=0, history_bytes=0, warm_rows=0),
                         dict(history_limit=2000, history_bytes=3000, warm_rows=100)])
    p = Pair(cols, rows, **limits)
    for flag in ("bulk", "narrow"):
        if rnd.random() < 0.15:
            setattr(p.py, flag, False)
            setattr(p.rs, flag, False)
    weights = rnd.choice([(1, 6, 2, 3), (6, 2, 0, 1), (0, 3, 6, 2), (1, 8, 1, 1)])
    for i in range(n):
        x = rnd.random()
        if x < 0.02:
            p.both("resize", rnd.randint(1, 90), rnd.randint(1, 30))
        elif x < 0.025:
            cut_wide(rnd, p)
        elif x < 0.03:
            a, b = p.both("housekeep")
            test.assertEqual(a, b)
        elif x < 0.035:
            a, b = p.both("set_history", rnd.choice([0, 10, 500, 10000]), rnd.choice([0, 2000, 1 << 20]),
                          rnd.choice([0, 3, 100, 2000]))
        elif x < 0.045:
            lo = p.py.history_first
            first = rnd.randint(lo - 2, p.py.top + rows)
            a, b = p.both("lines", first, rnd.randint(0, 2 * rows))
            test.assertEqual((a[0], [(r[0], list(r[1])) for r in a[1]]),
                             (b[0], [(r[0], list(r[1])) for r in b[1]]))
            c0, c1 = rnd.randint(-1, cols + 2), rnd.randint(-1, cols + 2)
            l1 = first + rnd.randint(0, rows)
            a, b = p.both("text_range", first, c0, l1, c1)
            test.assertEqual(a, b)
            a, b = p.both("row_wrapped", l1)
            test.assertEqual(a, b)
            a, b = p.both("text_range", 0, c0, rnd.randint(0, rows), c1, True)
            test.assertEqual(a, b)
        else:
            data = chunk(rnd, rnd.choices((0, 1, 2, 3), weights)[0])
            if rnd.random() < 0.05:
                data = data.decode("utf-8", "replace")
            p.both("feed", data)
        p.check(test, deep=(i % 97 == 96))
    p.check(test, deep=True)
    # a snapshot of either restores in either, to the same pane (it does
    # not hold the parser's state or the log of unknown sequences, and a
    # row comes back without the blank cells it kept beyond the width)
    views = []
    for snap in (p.py.snapshot(), p.rs.snapshot()):
        for cls in (vt.PyVt, vt.Vt):
            f = full(cls.from_snapshot(snap))
            f.pop("parser"), f.pop("log")
            views.append(f)
    for k, f in enumerate(views[1:]):
        if f != views[0]:
            bad = [name for name in f if f[name] != views[0][name]]
            test.fail("snapshot %d restores differently: %r\n %.1500r\n %.1500r"
                      % (k + 1, bad, views[0][bad[0]], f[bad[0]]))
    return n


def corpus_session(test, rnd, path, budget):
    """One recorded stream cut at random points; returns the chunks fed."""
    with open(path, "rb") as f:
        data = f.read()
    p = Pair(80, 24, **rnd.choice([{}, dict(history_limit=200, history_bytes=1 << 14, warm_rows=20)]))
    pos = 0
    n = 0
    big = rnd.random() < 0.3
    while pos < len(data) and n < budget:
        k = rnd.randint(1, 4000 if big else 60)
        p.both("feed", data[pos:pos + k])
        pos += k
        n += 1
        p.check(test, deep=(n % 211 == 210))
    p.check(test, deep=True)
    return n


def fuzz(test, chunks, seed):
    rnd = random.Random(seed)
    done = 0
    while done < chunks:
        seed2 = rnd.getrandbits(32)
        sub = random.Random(seed2)
        try:
            if CORPUS and sub.random() < 0.25:
                done += corpus_session(test, sub, sub.choice(CORPUS), min(4000, chunks - done))
            else:
                done += session(test, sub, min(sub.randint(20, 400), chunks - done))
        except AssertionError as exc:
            raise AssertionError("session seed %d (run seed %r): %s" % (seed2, seed, exc))
    return done


# ---- damaged snapshots ---------------------------------------------------------------
#: what a number, a list or a name of a snapshot's header is replaced with
NASTY = [-1, 0, 1, 2, 4095, 4096, 4097, 65535, 65536, 1 << 20, (1 << 31) - 1, 1 << 31, (1 << 32) - 1,
         1 << 40, 1 << 62, (1 << 63) - 1, 1 << 64, 10 ** 30, -10 ** 30, 1.5, -0.0, 1e300, "x", "", "A", "D",
         None, True, False, [], [1, 2, 3], {}, [[]], [[1, 2]], "A" * 100, [1 << 40, 1 << 40, 1 << 40]]
#: and a u32 of a blob (a run count, a style id, a field of a block's head)
NASTY32 = [0, 1, 2, 4096, 4097, 65536, 1 << 20, 0x30000000, 0x7fffffff, 0x80000000, 0xffffffff]
#: address space of the process that restores them, where it can be set
SNAP_CAP = 4 << 30


def snapshot_sources():
    """Snapshots with something of everything, written by both classes."""
    busy = (b"\x1b]2;title\x07\x1b]7;file:///tmp\x07\x1b[1;31mred\x1b[0m \x1b]8;;http://a/\x07link\x1b]8;;\x07\r\n"
            + "wide 漢字 e\u0301 ж\r\n".encode() + b"\x1b]133;A\x07$ \x1b]133;B\x07ls\r\n\x1b]133;C\x07out\r\n"
            b"\x1b]133;D;3\x07\x1b[2;5r\x1b[?6h\x1b7\x1b[?1h\x1b[?2004h\x1b[>5u\x1b[?1000h\x1b[?1006h\x1b[3 q"
            b"\x1b[?25l\x1bH\x1b[4h\x1b(0\x1b[?1049s" + b"x" * 50 + b"\x1b[3b")
    flood = b"".join(b"\x1b[3%dmrow %d %s\x1b[0m\r\n" % (i % 8, i, b"x" * (i % 60)) for i in range(1500))
    alt = b"main\r\n\x1b[?1049h\x1b[2J\x1b[3;3Halt \x1b[7mscreen\x1b[0m" + b"y" * 70
    out = []
    for cls in (vt.PyVt, vt.Vt):
        for size, kw, feeds in (((20, 4), {}, [b"\x1b[31mcolour\r\n" * 30]),
                                ((40, 8), {}, [busy]),
                                ((30, 6), dict(history_limit=1000, history_bytes=6000, warm_rows=20), [flood]),
                                ((30, 6), dict(history_limit=800, history_bytes=1 << 20, warm_rows=10), [flood[:20000]]),
                                ((24, 5), {}, [alt])):
            v = cls(*size, **kw)
            for data in feeds:
                v.feed(data)
            v.housekeep()
            out.append(v.snapshot())
            if kw:
                v.resize(12, 4)         # rows that keep cells beyond the width
                out.append(v.snapshot())
    return out


def _paths(x, at=()):
    """Every place in a header: (path, value)."""
    yield at, x
    if isinstance(x, dict):
        for k in x:
            for got in _paths(x[k], at + (k,)):
                yield got
    elif isinstance(x, list):
        for k in range(min(len(x), 40)):
            for got in _paths(x[k], at + (k,)):
                yield got


def _set(x, path, value):
    for k in path[:-1]:
        x = x[k]
    x[path[-1]] = value


def mutate_snapshot(rnd, data):
    """A snapshot with something wrong in it, and a word for what."""
    body = bytearray(zlib.decompress(data[4:]))
    n = struct.unpack_from("<I", body)[0]
    kind = rnd.choice(("flip", "cut", "head", "head", "head", "u32", "u32", "blob", "zip"))
    what = kind
    if kind == "flip":
        for _ in range(rnd.randrange(1, 4)):
            body[rnd.randrange(len(body))] = rnd.randrange(256)
    elif kind == "cut":
        del body[rnd.randrange(len(body)):]
    elif kind == "zip":
        z = bytearray(data)
        if rnd.random() < 0.5:
            del z[rnd.randrange(4, len(z)):]
        else:
            z[rnd.randrange(len(z))] = rnd.randrange(256)
        return bytes(z), what
    else:
        meta = json.loads(bytes(body[4:4 + n]).decode("utf-8", "surrogatepass"))
        rest = body[4 + n:]
        if kind == "head":
            for _ in range(rnd.choice((1, 1, 1, 2, 3))):
                places = [p for p, _x in _paths(meta) if p]
                path = rnd.choice(places)
                value = json.loads(json.dumps(rnd.choice(NASTY)))      # a copy
                _set(meta, path, value)
                what = "head %s = %.40r" % ("/".join(map(str, path)), value)
        elif kind == "u32":
            # one u32 of one blob (run counts and style ids of the rows,
            # the fields of a cold block, the style table)
            sizes = meta["blobs"]
            k = rnd.randrange(len(sizes))
            if sizes[k] >= 4:
                off = sum(sizes[:k]) + 4 * rnd.randrange(sizes[k] // 4)
                value = rnd.choice(NASTY32)
                struct.pack_into("<I", rest, off, value)
                what = "blob %d at %d = %#x" % (k, off - sum(sizes[:k]), value)
        else:
            # a blob longer or shorter than the header says, or the header wrong
            sizes = meta["blobs"]
            k = rnd.randrange(len(sizes))
            if rnd.random() < 0.5:
                sizes[k] = rnd.choice((0, sizes[k] + 4, max(0, sizes[k] - 4), 1 << 31, 1 << 40, sizes[k] * 2))
            else:
                rest[sum(sizes[:k]):sum(sizes[:k])] = bytes(rnd.choice((4, 8, 1000)))
            what = "blob %d resized" % k
        head = json.dumps(meta, separators=(",", ":")).encode("utf-8", "surrogatepass")
        body = struct.pack("<I", len(head)) + head + bytes(rest)
    return b"CVS1" + zlib.compress(bytes(body), 1), what


def _restore_outcome(cls, bad):
    """What ``restore`` of a damaged snapshot does to a pane of ``cls``:
    ``("ValueError",)`` with the pane as it was, or the pane it became and
    how it goes on."""
    v = cls(10, 3)
    v.feed(b"keep")
    before = full(v)
    try:
        v.restore(bad)
    except ValueError:
        return ("ValueError",) if full(v) == before else ("ValueError, and the pane changed",)
    except Exception as exc:  # noqa: BLE001  (anything else is a finding)
        return ("raised", type(exc).__name__, str(exc)[:120])
    out = ["restored"]
    for step in range(2):
        try:
            out.append(full(v))
        except ValueError as exc:
            out.append("reading it: ValueError")        # a block the restore did not open
        except Exception as exc:  # noqa: BLE001
            out.append(("reading it raised", type(exc).__name__, str(exc)[:120]))
        if step:
            break
        try:
            v.feed(b"\x1b[1;32mafter\x1b[0m\r\n" * 4 + b"\x1b8\x1b[5b\x1b[?1049h\x1b[?1049l\x1b[6n" + "é漢\r\n".encode())
            v.resize(33, 7)
            for _ in range(200):
                if not v.housekeep():
                    break
            v.feed(b"x\r\n" * 20)
        except Exception as exc:  # noqa: BLE001
            out.append(("going on raised", type(exc).__name__, str(exc)[:120]))
            break
    return out


def snapshot_cases():
    """The sizes a snapshot states are checked before anything is made of
    them. The first case is the one that took 30 GB: the cell count of a
    style run (the first u32 of a ``(cells, style id)`` pair in the runs of
    a grid row) set to 2**30 made a row of that many cells."""
    src = vt.PyVt(20, 4, history_limit=500, warm_rows=5)
    src.feed(b"\x1b[31mcolour\r\n" * 60)
    while src.housekeep():
        pass
    data = src.snapshot()
    body = zlib.decompress(data[4:])
    n = struct.unpack_from("<I", body)[0]
    meta = json.loads(body[4:4 + n].decode())
    sizes = meta["blobs"]           # styles, grid text, grid runs, warm text, warm runs, blocks

    def with_u32(blob, off, value):
        b = bytearray(body)
        struct.pack_into("<I", b, 4 + n + sum(sizes[:blob]) + off, value)
        return b"CVS1" + zlib.compress(bytes(b), 1)

    def with_head(**kw):
        m = dict(meta, **kw)
        head = json.dumps(m, separators=(",", ":")).encode()
        return b"CVS1" + zlib.compress(struct.pack("<I", len(head)) + head + body[4 + n:], 1)

    refused = [
        ("cells of a run, grid row", with_u32(2, 4, 1 << 30)),
        ("cells of a run, grid row, 4097", with_u32(2, 4, 4097)),
        ("cells of a run, warm row", with_u32(4, 4, 0x30000000)),
        ("runs of a row", with_u32(2, 0, 0x7fffffff)),
        ("cols", with_head(cols=1 << 40)), ("rows", with_head(rows=1 << 40)),
        ("cols as a float", with_head(cols=20.0)),
        ("warm rows", with_head(warm=1 << 40)), ("top", with_head(top=1 << 70)),
        ("gen", with_head(gen=-1)), ("epoch", with_head(epoch=10 ** 30)),
        ("limits", with_head(limits=[10 ** 30, 0, 0])), ("row generations", with_head(gens=[[1 << 70] * 4, None])),
        ("a blob length", with_head(blobs=[1 << 40] + sizes[1:])),
        ("cursor", with_head(cursor=[-5, 0, False])),
        ("marks", with_head(marks=[[1, "ABC", ""]])), ("colours", with_head(colors=[[1, 2, 3]])),
        ("unknown", with_head(unknown=1 << 64)), ("nraw", with_head(nraw=-3)),
    ]
    bad = []
    for name, snap in refused:
        got = [_restore_outcome(cls, snap) for cls in (vt.PyVt, vt.Vt)]
        if got != [("ValueError",), ("ValueError",)]:
            bad.append("%s: %.300r" % (name, got))
    # a row of a cold block is as narrow: the block is refused when it is read
    assert len(sizes) > 5, sizes
    blk = body[4 + n + sum(sizes[:5]):4 + n + sum(sizes[:6])]
    raw = zlib.decompress(blk[4:]) if blk[:4] == b"CVZ1" else blk
    from console_ui import vt_history
    first, rows, styles, _links = vt_history.decode_block(raw)
    head = struct.Struct("<4sQIIIII")
    f = head.unpack_from(raw)
    runs_at = head.size + 20 * f[3] + f[4] + f[5]
    wide = bytearray(raw)
    struct.pack_into("<I", wide, runs_at + 4, 1 << 30)
    for cls in (vt.PyVt, vt.Vt):
        try:
            vt_history.decode_block(bytes(wide))
            bad.append("the Python decoder took a block with a row of 2**30 cells")
        except ValueError:
            pass
        v = cls(20, 4, history_limit=500, warm_rows=5, history_bytes=1 << 30)
        v.restore(data)
        tok = []
        v.on_compress = lambda t, b: tok.append(t)
        # (a block from outside reaches a pane through a snapshot: the same
        # snapshot with this block in the place of the first)
        b2 = bytearray(body)
        if len(wide) == sizes[5]:
            b2[4 + n + sum(sizes[:5]):4 + n + sum(sizes[:6])] = wide
            v.restore(b"CVS1" + zlib.compress(bytes(b2), 1))
            try:
                v.history_text(first, 3)
                bad.append("%s read a block with a row of 2**30 cells" % cls.__name__)
            except ValueError:
                pass
    return bad


def snapshot_fuzz(count, seed):
    """``count`` damaged snapshots restored in both classes: the same
    outcome, and only ever ValueError or a pane. Returns the mismatches."""
    rnd = random.Random(seed)
    sources = snapshot_sources()
    bad = []
    tally = {}
    for i in range(count):
        snap, what = mutate_snapshot(rnd, rnd.choice(sources))
        a = _restore_outcome(vt.PyVt, snap)
        b = _restore_outcome(vt.Vt, snap)
        tally[a[0]] = tally.get(a[0], 0) + 1
        if a != b or a[0] not in ("ValueError", "restored") or any(type(x) is tuple for x in a[1:]):
            k = next((j for j in range(min(len(a), len(b))) if a[j] != b[j]), 0)
            x, y = a[k], b[k]
            if isinstance(x, dict) and isinstance(y, dict):
                keys = [name for name in x if x[name] != y.get(name)]
                x, y = (keys, x[keys[0]]), (keys, y.get(keys[0]))
            bad.append("mutation %d (seed %d), %s:\n py   %.500r\n rust %.500r" % (i, seed, what, x, y))
            if len(bad) >= 5:
                break
    return bad, tally


@unittest.skipUnless(NATIVE, "console_ui.vt.Vt is the Python emulator (no accelerator)")
class Parity(unittest.TestCase):
    def test_random_chunks(self):
        self.assertGreaterEqual(fuzz(self, CHUNKS, 20261211), CHUNKS)

    def test_corpus_whole_and_split(self):
        rnd = random.Random(7)
        for path in CORPUS:
            with open(path, "rb") as f:
                data = f.read()
            p = Pair(80, 24)
            p.both("feed", data)
            p.check(self, deep=True)
            corpus_session(self, rnd, path, 3000)

    def test_large_floods_flush_at_the_same_points(self):
        # more lines in one feed than the warm tier holds: the bulk paths
        # flush in the middle of the feed, and the blocks must be the same
        for text in ("y\r\n" * 40000, "ж漢 e\u0301\r\n" * 30000,
                     "".join("\x1b[3%dmline %d\x1b[0m\r\n" % (i % 8, i) for i in range(30000))):
            p = Pair(80, 24)
            p.both("feed", text.encode())
            p.check(self, deep=True)
            while p.both("housekeep") != (False, False):
                pass
            p.check(self, deep=True)

    def test_the_bulk_paths_are_taken(self):
        # (the U3 tests that watch the Python methods run on PyVt)
        for text in ("line\r\n" * 200, "ж漢 e\u0301\r\n" * 200):
            v = vt.Vt(40, 6)
            v.feed(text.encode())
            self.assertGreater(v._bulk_calls, 0)
            self.assertEqual(v.top, 195)
            w = vt.Vt(40, 6)
            w.bulk = False
            w.feed(text.encode())
            self.assertEqual(w._bulk_calls, 0)
            self.assertEqual(full(v), full(w))

    def test_feed_leaves_the_gil_to_other_threads(self):
        import threading
        v = vt.Vt(200, 60)
        data = ("\x1b[3%dmline\x1b[0m\r\n" * 20000 % tuple(i % 8 for i in range(20000))).encode()
        ticks = []
        stop = threading.Event()

        def spin():
            while not stop.is_set():
                ticks.append(1)
        t = threading.Thread(target=spin)
        t.start()
        try:
            for _ in range(20):
                v.feed(data)
        finally:
            stop.set()
            t.join()
        self.assertGreater(len(ticks), 0)
        self.assertEqual(v.top, 20 * 20000 - 59)

    @unittest.skipUnless(hasattr(vt.PyVt, "compressed"), "the Python emulator has no on_compress yet")
    def test_blocks_compressed_elsewhere(self):
        # conmux plan X5.6: the same blocks go out with the same tokens, and
        # the panes stay equal whatever comes back, in whatever order
        from console_ui import vt_history as hist
        rnd = random.Random(56)
        for case in range(40):
            limits = dict(history_limit=rnd.choice([300, 5000, 100000]),
                          history_bytes=rnd.choice([3000, 20000, 1 << 16]),
                          warm_rows=rnd.choice([5, 50]))
            out = ([], [])
            spill = ([], [])
            panes = [cls(60, 5, on_compress=lambda t, b, k=k: out[k].append((t, bytes(b))),
                         on_spill=lambda *a, k=k: spill[k].append(a), **limits)
                     for k, cls in enumerate((vt.PyVt, vt.Vt))]
            py, rs = panes
            for step in range(rnd.randint(20, 120)):
                x = rnd.random()
                if x < 0.05:
                    self.assertEqual(py.housekeep(), rs.housekeep())
                elif x < 0.08:
                    data = b"\x1b[3J"
                    py.feed(data), rs.feed(data)
                elif x < 0.11:
                    snap = py.snapshot()
                    self.assertEqual(full(vt.PyVt.from_snapshot(rs.snapshot())), full(vt.PyVt.from_snapshot(snap)))
                    py.restore(snap), rs.restore(snap)
                elif x < 0.14:
                    args = (rnd.choice([100, 10000]), rnd.choice([0, 5000, 1 << 20]), rnd.choice([3, 100]))
                    py.set_history(*args), rs.set_history(*args)
                else:
                    data = chunk(rnd, 2)
                    py.feed(data), rs.feed(data)
                self.assertEqual(out[0], out[1], (case, step))
                while out[0] and rnd.random() < 0.6:
                    k = rnd.randrange(len(out[0]))
                    tok, raw = out[0].pop(k)
                    out[1].pop(k)
                    # (not a compressed block cut short: its header is whole,
                    # so both classes take it, and reading it back raises)
                    ans = rnd.choice([hist.compress_block(raw)] * 4 + [None, b"junk", raw, b"CVZ1junk"])
                    self.assertEqual(py.compressed(tok, ans), rs.compressed(tok, ans), (case, step))
                    self.assertEqual(out[0], out[1], (case, step))
                self.assertEqual(py.compressed(tok_never(), None), rs.compressed(tok_never(), None))
                self.assertEqual(spill[0], spill[1], (case, step))
                self.assertEqual(py.compress_errors, rs.compress_errors, (case, step))
                fa, fb = full(py), full(rs)
                if fa != fb:
                    bad = [name for name in fa if fa[name] != fb[name]]
                    self.fail("case %d step %d: %r differ\n %.1200r\n %.1200r" % (case, step, bad, fa[bad[0]], fb[bad[0]]))

    def test_damaged_snapshots_under_a_memory_cap(self):
        # In a process of its own with its address space held to 4 GB where
        # that can be set: a size that is allocated before it is checked
        # fails there, instead of taking the memory of the machine. The
        # case that did: the cell count of a style run in a grid row.
        count = os.environ.get("CONUI_VT_SNAPSHOTS", "1500")
        env = dict(os.environ, PYTHONIOENCODING="utf-8",
                   PYTHONPATH=os.pathsep.join([REPO] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]))
        got = subprocess.run([sys.executable, os.path.abspath(__file__), "--snapshots", count, "7"],
                             cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             universal_newlines=True, encoding="utf-8", errors="replace")
        self.assertEqual(got.returncode, 0, got.stdout[-6000:])
        self.assertIn("0 mismatches", got.stdout)

    def test_marks_are_one_live_list_of_the_same_tuples(self):
        # conmux (shellint, monitors, recorder) keeps the last mark it saw
        # and finds the new ones with ``marks[i] is seen``; the Rust class
        # gave new tuples at every look, so every mark was new every time
        # and the status of the last command was read from the wrong one
        dumps = []
        for cls in (vt.PyVt, vt.Vt):
            v = cls(40, 6, history_limit=50)
            held = v.marks
            self.assertEqual(held, [])
            v.feed(b"\x1b]133;A\x07$ \x1b]133;B\x07true\r\n\x1b]133;C\x07\x1b]133;D;0\x07")
            self.assertIs(v.marks, held)
            self.assertEqual(held, [(0, "A", ""), (0, "B", ""), (1, "C", ""), (1, "D", "0")])   # live
            seen = held[-1]
            self.assertIs(v.marks[-1], seen)
            v.feed(b"\x1b]133;A\x07$ \x1b]133;B\x07sleep 0.3; printf; (exit 7)\r\n\x1b]133;C\x07"
                   b"l1\r\nl2\r\nl3\r\n")
            v.feed(b"\x1b]133;D;7\x07\x1b]133;A\x07")
            marks = v.marks
            self.assertIs(marks, held)
            i = len(marks)
            while i > 0 and marks[i - 1] is not seen:
                i -= 1
            self.assertEqual(i, 4)
            self.assertEqual([(m[1], m[2]) for m in marks[i:]],
                             [("A", ""), ("B", ""), ("C", ""), ("D", "7"), ("A", "")])
            self.assertEqual([m[0] for m in marks[i:]], [1, 1, 2, 5, 5])        # several on one line
            # the list is cut from the front when it passes 4096, in place
            seen = marks[-1]
            for n in range(13):
                v.feed(b"\x1b]133;D;%d\x07x\r\n" % n * 400)
                self.assertIs(v.marks, held)
            self.assertLessEqual(len(held), 4096)
            self.assertNotIn(seen, held[:1])
            tail = held[-1]
            v.feed(b"\x1b]133;A;k\x07")
            self.assertIs(held[-2], tail)
            self.assertEqual(held[-1][1:], ("A", "k"))
            # the style and link tables are live too, between compactions
            styles, links = v.styles, v.links
            n = len(styles)
            v.feed(b"\x1b[38;2;1;2;3m\x1b]8;;http://live/\x07x\x1b]8;;\x07\x1b[m")
            self.assertEqual((len(styles), links[-1]), (n + 2, "http://live/"))
            self.assertIs(v.styles, styles)
            # also when a read adds the styles of a cold block to the table
            u = cls(20, 4, history_limit=500, warm_rows=4)
            u.feed(b"".join(b"\x1b[3%dmrow %d\x1b[0m\r\n" % (i % 8, i) for i in range(200)))
            while u.housekeep():
                pass
            table = u.styles
            u.feed(b"\x1b[0m" + b"\r\n" * 40)                  # the colours leave the grid
            first, rows = u.lines(u.history_first, 20)
            self.assertIs(u.styles, table)
            self.assertTrue(all(sid < len(table) for r in rows for sid in r[1]))
            # and the log of unknown sequences: one list, cut in place
            log = v.unknown_log
            self.assertEqual(log, [])
            v.feed(b"\x1b[5y\x1b]4711;x\x07")
            self.assertEqual(log, ["CSI 5y", "OSC 4711"])
            v.feed(b"".join(b"\x1b[%dy" % k for k in range(40)))
            self.assertIs(v.unknown_log, log)
            self.assertEqual((len(log), log[-1], v.unknown), (26, "CSI 39y", 42))
            # a restored pane has the marks of the snapshot in a new list
            snap = v.snapshot()
            w = cls.from_snapshot(snap)
            self.assertEqual(w.marks, held)
            v.restore(snap)
            self.assertEqual(v.marks, w.marks)
            v.feed(b"\x1b]133;B\x07")
            self.assertEqual(v.marks[-1][1], "B")
            dumps.append((list(held), list(v.marks), v.top))
        self.assertEqual(dumps[0], dumps[1])

    def test_the_plain_attributes_can_be_assigned(self):
        # what users of the Python class assign (conmux: the title of a
        # file-manager pane, the callbacks, a history limit)
        got = []
        for cls in (vt.PyVt, vt.Vt):
            v = cls(20, 4)
            v.feed(b"\x1b]2;old\x07\x07x")
            gen = v.gen
            v.title = "files"
            v.cwd = "file:///tmp"
            v.bells = 7
            v.unknown = 3
            v.history_limit, v.history_bytes, v.warm_rows = 50, 1000, 5
            v.default_fg = (1, 2, 3)
            out = []
            v.on_reply = out.append
            v.feed(b"\x1b]10;?\x07\x1b]2;files\x07")       # the same title: no change
            got.append((v.title, v.cwd, v.bells, v.unknown, v.history_limit, v.history_bytes,
                        v.warm_rows, v.gen - gen, out, full(v)))
            v.feed(b"\x1b]2;new\x07")
            self.assertEqual((v.title, v.gen - gen), ("new", 1))
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0][:9], ("files", "file:///tmp", 7, 3, 50, 1000, 5, 0,
                                      [b"\x1b]10;rgb:0101/0202/0303\x07"]))

    def test_an_answer_inside_the_callback(self):
        # compressed() called by on_compress itself, and a callback that
        # answers and then raises: the same panes
        from console_ui import vt_history as hist
        text = "".join("line %d %s\r\n" % (i, "x" * (i % 37)) for i in range(900)).encode()
        for mode in ("at once", "none", "raises after", "wrong token"):
            panes = []
            for cls in (vt.PyVt, vt.Vt):
                v = cls(40, 6, warm_rows=5, history_bytes=600)
                got = []

                def cb(token, block, v=v, got=got):
                    if mode == "at once":
                        got.append(v.compressed(token, hist.compress_block(block)))
                        got.append(v.compressed(token, hist.compress_block(block)))
                    elif mode == "none":
                        got.append(v.compressed(token, None))
                    elif mode == "raises after":
                        got.append(v.compressed(token, hist.compress_block(block)))
                        raise RuntimeError("after the answer")
                    else:
                        got.append(v.compressed(token + 1000, hist.compress_block(block)))
                v.on_compress = cb
                for k in range(0, len(text), 700):
                    v.feed(text[k:k + 700])
                panes.append((full(v), got, v.compress_errors))
            self.assertEqual(panes[0][1:], panes[1][1:], mode)
            self.assertEqual(panes[0][0], panes[1][0], mode)

    def test_a_callback_may_read_the_pane(self):
        got = []
        v = vt.Vt(20, 4)
        v.on_reply = lambda data: got.append((data, v.cursor(), v.text()[0].rstrip()))
        v.feed(b"abc\x1b[6n")
        self.assertEqual(got, [(b"\x1b[1;4R", (3, 0, True, 0), "abc")])

    def test_blit_into_equals_python(self):
        from console_ui.screen import Screen
        p = Pair(30, 6)
        p.both("feed", b"plain \x1b[1;31mred\x1b[0m \x1b[8mhidden\x1b[0m \x1b[48;5;22m bg \x1b[0m\r\n" * 9
               + "漢字 wide e\u0301\r\n".encode())
        for top in (None, p.py.top, p.py.top - 3, p.py.history_first - 2, p.py.top + 4):
            got = []
            for v in (p.py, p.rs):
                s = Screen(40, 10)
                v.blit_into(s, 3, 2, top, None, "text", "winBg")
                got.append((list(s.ch), list(s.fg), list(s.bg), list(s.at)))
            self.assertEqual(got[0], got[1], top)
        self.assertEqual([p.py.row(y) for y in range(6)], [p.rs.row(y) for y in range(6)])
        self.assertEqual(p.py.row(-1, None, "#000000"), p.rs.row(-1, None, "#000000"))


def _snapshots_main(count, seed):
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        lim = SNAP_CAP if hard == resource.RLIM_INFINITY else min(hard, SNAP_CAP)
        if soft == resource.RLIM_INFINITY or soft > lim:
            resource.setrlimit(resource.RLIMIT_AS, (lim, hard))
        else:
            lim = soft                  # the caller's cap is tighter
        cap = "address space held to %d MB" % (lim >> 20)
    except (ImportError, ValueError, OSError):
        cap = "no memory cap on this system"
    bad = snapshot_cases()
    more, tally = snapshot_fuzz(count, seed)
    bad += more
    for line in bad:
        print(line)
    print("damaged snapshots (%s): %d mutations, seed %d, outcomes %s, %d mismatches"
          % (cap, count, seed, sorted(tally.items()), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    if not NATIVE:
        from console_ui import _accel
        sys.exit("console_ui.vt.Vt is the Python emulator: install the accelerator (CORE_ABI %d)"
                 % _accel.CORE_ABI)
    if sys.argv[1:2] == ["--snapshots"]:
        sys.exit(_snapshots_main(int(sys.argv[2]), int(sys.argv[3])))
    seed = int(os.environ.get("CONUI_VT_SEED", "1"))

    class _T(unittest.TestCase):
        def runTest(self):
            pass

    got = fuzz(_T(), CHUNKS, seed)
    print("differential fuzz: %d chunks, seed %d, 0 mismatches" % (got, seed))
