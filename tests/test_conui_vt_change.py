"""
The change API of the terminal emulator (console_ui/vt.py, conmux plan
U3.6): ``gen``, ``top``, ``epoch``, ``rows_since``, ``cursor``, ``modes``,
``styles_since``, ``links_since``, ``snapshot`` and ``restore``.

A mirror that is driven by ``top``, ``epoch`` and ``rows_since`` alone (what
a client gets) equals the grid after every chunk of a random stream, and a
pane restored from a snapshot is the pane that was saved: same cells, same
history, same answers to whatever comes next.
"""
import os
import random
import subprocess
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.vt import Vt  # noqa: E402
from test_conui_vt_parser import SEQUENCES, random_chunk  # noqa: E402

FULL = os.environ.get("CONUI_FUZZ", "") == "full"


class Mirror(object):
    """What a client holds of a pane: four integers and the rows it was
    sent. It never reads the grid."""

    def __init__(self):
        self.epoch = None
        self.gen = -1
        self.top = 0
        self.nstyles = 1
        self.styles = [(0, 0, 0, 0, 0)]
        self.rows = []
        self.sent = 0               # rows received, for the traffic checks

    def sync(self, v):
        cols = v.cols
        if v.epoch != self.epoch:
            self.epoch = v.epoch
            self.styles = [(0, 0, 0, 0, 0)]
            self.rows = [None] * v.rows
            new = v.rows_since(-1)
        else:
            d = v.top - self.top
            assert d >= 0, "top went back inside an epoch"
            if d:
                self.rows = self.rows[d:] + [None] * min(d, len(self.rows))
            new = v.rows_since(self.gen)
        assert v.styles[:len(self.styles)] == self.styles, "a style id changed its meaning"
        self.styles += v.styles_since(len(self.styles))
        for y, row in new:
            self.rows[y] = (row[0][:cols], row[1][:cols].tolist(), row[2])
        self.sent = len(new)
        self.top = v.top
        self.gen = v.gen

    def check(self, case, v, note=""):
        cols = v.cols
        case.assertEqual(len(self.rows), v.rows, note)
        for y, r in enumerate(v._rows):
            got = self.rows[y]
            case.assertIsNotNone(got, "row %d never sent %s" % (y, note))
            case.assertEqual(got[0], r[0][:cols], "glyphs of row %d %s" % (y, note))
            case.assertEqual(got[1], r[1][:cols].tolist(), "styles of row %d %s" % (y, note))
            case.assertLessEqual(r[2], v.gen)


def random_ops(rng, v):
    """One chunk of output: text, movement, erase, scroll, modes."""
    k = rng.random()
    if k < 0.25:
        words = ["alpha", "beta", "gamma", "漢字", "é", "a" * rng.randrange(1, 40), "x"]
        return (" ".join(rng.choice(words) for _ in range(rng.randrange(1, 6)))
                + rng.choice(("", "\r\n", "\r\n", "\n", "\r"))).encode()
    if k < 0.35:
        return ("".join("line %d\r\n" % rng.randrange(1000)
                        for _ in range(rng.randrange(1, v.rows * 3)))).encode()
    if k < 0.45:
        return rng.choice(SEQUENCES)
    if k < 0.50:
        return random_chunk(rng)
    n = rng.randrange(0, 6)
    m = rng.randrange(0, 12)
    seqs = [
        "\x1b[%d;%dH" % (n, m), "\x1b[%dA" % n, "\x1b[%dB" % n, "\x1b[%dC" % m, "\x1b[%dD" % m,
        "\x1b[%dJ" % rng.randrange(3), "\x1b[%dK" % rng.randrange(3), "\x1b[%dX" % m,
        "\x1b[%d@" % n, "\x1b[%dP" % n, "\x1b[%dL" % n, "\x1b[%dM" % n,
        "\x1b[%dS" % n, "\x1b[%dT" % n, "\x1b[%db" % m, "\x1bM", "\x1bD", "\x1bE",
        "\x1b[%d;%dr" % (n, n + rng.randrange(1, 6)), "\x1b[r", "\x1b[1;%dr" % (n + 2),
        "\x1b[?6h", "\x1b[?6l", "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l",
        "\x1b[?1049h", "\x1b[?1049l", "\x1b[?47h", "\x1b[?47l", "\x1b#8", "\x1bc",
        "\x1b[%dm" % rng.choice((0, 1, 7, 31, 42, 44, 100)), "\x1b[38;2;%d;0;0m" % m,
        "\x1b[3J", "\x1b7", "\x1b8", "\x1b(0", "\x1b(B", "\t", "\x08",
        "\x1b]8;;http://h/%d\x07" % n, "\x1b]8;;\x07", "\x1b]2;title %d\x07" % n,
        "\x1b[!p", "\x1b[%d q" % n, "\x1b[?25l", "\x1b[?25h",
        "\u0301", "\ufe0f", "\ufe0e", "\u200d", "\U0001F469", "\u2764", "\U0001F1E9",
        "\u0301", "\ufe0f", "e", "\U0001F3FD",
    ]
    return "".join(rng.choice(seqs) for _ in range(rng.randrange(1, 4))).encode()


class TestMirror(unittest.TestCase):
    def run_fuzz(self, seed, steps, resize=True):
        rng = random.Random(seed)
        v = Vt(rng.choice((8, 20, 33)), rng.choice((3, 6, 10)),
               history_limit=rng.choice((0, 50, 10000)), warm_rows=rng.choice((0, 10, 2000)))
        m = Mirror()
        m.sync(v)
        m.check(self, v)
        for step in range(steps):
            if resize and rng.random() < 0.03:
                v.resize(rng.randrange(1, 40), rng.randrange(1, 12))
            else:
                gen = v.gen
                chunk = random_ops(rng, v)
                v.feed(chunk)
                self.assertIn(v.gen, (gen, gen + 1))
            if rng.random() < 0.8:          # a slow client skips states
                m.sync(v)
                m.check(self, v, "seed %d step %d" % (seed, step))
        m.sync(v)
        m.check(self, v, "seed %d end" % seed)

    def test_mirror_equals_the_grid_after_every_chunk(self):
        for seed in range(400 if FULL else 60):
            self.run_fuzz(seed, 300)

    def test_long_run(self):
        self.run_fuzz(12345, 50000 if FULL else 4000)

    def test_a_scroll_sends_only_the_new_rows(self):
        v = Vt(40, 10)
        m = Mirror()
        v.feed(b"".join(b"line %d\r\n" % i for i in range(9)))
        m.sync(v)
        for k in (1, 2, 5, 9):
            v.feed(b"".join(b"more %d\r\n" % i for i in range(k)))
            m.sync(v)
            m.check(self, v)
            self.assertEqual(m.sent, k + 1 if k < 9 else 10)
        v.feed(b"".join(b"flood %d\r\n" % i for i in range(500)))      # the bulk path
        m.sync(v)
        m.check(self, v)
        self.assertEqual(m.sent, 10)

    def test_typing_sends_one_row(self):
        v = Vt(40, 10)
        m = Mirror()
        v.feed(b"$ ")
        m.sync(v)
        for c in b"echo hello":
            v.feed(bytes([c]))
            m.sync(v)
            self.assertEqual(m.sent, 1)
        epoch = v.epoch
        v.feed(b"\x1b[5n\x1b[c")
        self.assertEqual(v.rows_since(m.gen), [])
        self.assertEqual(v.epoch, epoch)

    def test_epoch_grows_when_a_mirror_is_void(self):
        v = Vt(20, 5)
        v.feed(b"text\r\n" * 8)
        for change in (lambda: v.resize(30, 5), lambda: v.feed(b"\x1b[?1049h"),
                       lambda: v.feed(b"\x1b[?1049l"), lambda: v.feed(b"\x1bc"),
                       lambda: v.feed(b"\x1b[3J")):
            epoch = v.epoch
            change()
            self.assertEqual(v.epoch, epoch + 1)
        epoch = v.epoch
        v.feed(b"plain\r\n\x1b[2J\x1b[H\x1b[1;3r\x1b[r\x1b[31mx")
        v.resize(30, 5)
        self.assertEqual(v.epoch, epoch)

    def test_cursor_and_modes(self):
        v = Vt(20, 5)
        v.feed(b"ab\x1b[3 q")
        self.assertEqual(v.cursor(), (2, 0, True, 3))
        v.feed(b"\x1b[?25l\x1b[4;7H")
        self.assertEqual(v.cursor(), (6, 3, False, 3))
        self.assertEqual(v.modes.as_dict()["cursor_visible"], False)

    def test_styles_since_and_links_since(self):
        v = Vt(20, 5)
        self.assertEqual((v.styles_since(0), v.links_since(0)), ([(0, 0, 0, 0, 0)], [""]))
        self.assertEqual((v.styles_since(1), v.links_since(1)), ([], []))
        v.feed(b"\x1b[31ma\x1b]8;;http://x/\x07b")
        self.assertEqual(len(v.styles_since(1)), 2)
        self.assertEqual(v.links_since(1), ["http://x/"])


def state(v):
    """Everything that must survive a snapshot."""
    cols = v.cols

    def grid(g):
        if g is None:
            return None
        out = []
        for r in g:
            n = len(r[0])
            while n > cols and r[0][n - 1] == " " and r[1][n - 1] == 0:
                n -= 1
            out.append((r[0][:n], r[1][:n].tolist(), r[2]))
        return out
    return {
        "size": (v.cols, v.rows), "counters": (v.gen, v.top, v.epoch),
        "main": grid(v._main), "alt": grid(v._alt), "on_alt": v._rows is v._alt,
        "cursor": (v.cursor(), v._wrap), "region": (v._top, v._bot),
        "modes": v.modes.as_dict(), "flags": (v._awm, v._irm, v._origin, v._lnm, v._tmode,
                                              v._hfull),
        "styles": v.styles, "links": v.links, "pen": v._sid, "tabs": v._tabs,
        "saved": [None if sv is None else sv[:5] + (sv[5] is None, sv[6] is None, sv[7])
                  for sv in v._saved],
        "charsets": (v._gset[0] is None, v._gset[1] is None, v._gl),
        "kitty": v._kitty, "xtsave": v._xtsave,
        "title": v.title, "cwd": v.cwd, "marks": v.marks, "bells": v.bells,
        "history": v._hist_dump(), "first": v.history_first,
        "wraps": (v._wm, v._wa),
        "stats": sorted((k, n) for k, n in v.history_stats().items() if k != "warm_bytes"),
        "last": v._last,
        "limits": (v.history_limit, v.history_bytes, v.warm_rows),
    }


TAIL = (b"\x1b[6n\x1b[5b tail \x1b8X\x1b[u\x1b[?1049l after\r\n" + b"more\r\n" * 30
        + "漢́\x1b[b".encode() + b"\x1b[?6n\x1b[?u\x1b[?1$p")


class TestSnapshot(unittest.TestCase):
    def roundtrip(self, v, note=""):
        data = v.snapshot()
        self.assertIsInstance(data, bytes)
        self.assertEqual(data[:4], b"CVS1")
        w = Vt.from_snapshot(data)
        self.assertEqual(state(w), state(v), note)
        self.assertEqual(w.snapshot(), data, note)
        # the same future
        out_v, out_w = [], []
        v.on_reply = out_v.append
        w.on_reply = out_w.append
        for pane in (v, w):
            pane.feed(TAIL)
        self.assertEqual(state(w), state(v), note)
        self.assertEqual(out_w, out_v, note)
        v.on_reply = None
        return w

    def test_fresh_pane(self):
        self.roundtrip(Vt(80, 24))
        self.roundtrip(Vt(1, 1))

    def test_everything_at_once(self):
        v = Vt(30, 6, history_limit=5000, warm_rows=20)
        for i in range(400):
            v.feed(("\x1b[3%dm%d\x1b[0m \x1b]8;;http://h/%d\x07link\x1b]8;;\x07 漢字\r\n"
                    % (i % 8, i, i % 5)).encode())
        while v.housekeep():
            pass
        for i in range(120):
            v.feed(b"raw %d\r\n" % i)
        v.feed(b"\x1b]2;the title\x07\x1b]7;file:///home\x07\x1b]133;A\x07"
               b"\x1b[2;5r\x1b[?6h\x1b[4h\x1b[?1;1002;1006;2004h\x1b=\x1b[>5u\x1b[3 q"
               b"\x1b(0\x1b)0\x0e\x1b[1;44mpen\x1b7\x1b[H\x1b[3g\x1b[1;7H\x1bH\x07"
               b"\x1b[?2004s\x1b[?1049h\x1b[2;2Halt screen\x1b[?25l")
        self.assertGreater(v.history_stats()["blocks"], 0)
        self.assertGreater(v.history_stats()["raw_blocks"], 0)
        w = self.roundtrip(v)
        self.assertEqual(w.title, "the title")

    def test_random_streams(self):
        rng = random.Random(2026)
        for case in range(150 if FULL else 40):
            v = Vt(rng.choice((7, 20, 40)), rng.choice((2, 5, 9)),
                   history_limit=rng.choice((0, 30, 10000)), warm_rows=rng.choice((0, 5, 2000)))
            for _ in range(rng.randrange(1, 150)):
                if rng.random() < 0.04:
                    v.resize(rng.randrange(1, 40), rng.randrange(1, 12))
                else:
                    v.feed(random_ops(rng, v))
                if rng.random() < 0.05:
                    v.housekeep()
            self.roundtrip(v, "case %d" % case)

    def test_rows_wider_than_the_pane_survive(self):
        v = Vt(20, 3)
        v.feed(b"0123456789abcdefghij\r\n\x1b[41mwide")
        v.resize(8, 3)
        w = Vt.from_snapshot(v.snapshot())
        self.assertEqual(state(w), state(v))
        w.resize(20, 3)
        self.assertEqual(w.text()[0], "0123456789abcdefghij")
        self.assertEqual(w.styles[w._rows[1][1][3]], w.styles[w._sid])
        self.roundtrip(v)

    def test_restore_keeps_the_callbacks_and_resets_the_parser(self):
        out = []
        v = Vt(20, 4, on_reply=out.append)
        v.feed(b"abc\x1b[")
        data = v.snapshot()
        w = Vt(5, 5, on_reply=out.append)
        w.feed(b"\x1b]0;half")
        w.restore(data)
        self.assertEqual((w.cols, w.rows), (20, 4))
        w.feed(b"6n")
        self.assertEqual(w.text()[0].rstrip(), "abc6n")
        w.feed(b"\x1b[6n")
        self.assertEqual(out, [b"\x1b[1;6R"])

    def test_bad_snapshots_raise_value_error_and_change_nothing(self):
        v = Vt(20, 4)
        v.feed(b"\x1b[31mcolour\r\n" * 30)
        data = v.snapshot()
        w = Vt(10, 3)
        w.feed(b"keep")
        before = state(w)
        rng = random.Random(4)
        import zlib
        body = zlib.decompress(data[4:])
        bad = [b"", b"CVS1", b"junk" * 10, data[:-5], data[:len(data) // 2],
               b"CVS1" + zlib.compress(b"\x05\0\0\0{}"), b"CVS1" + zlib.compress(body[:-3])]
        for _ in range(200):
            b = bytearray(body)
            for _ in range(rng.randrange(1, 4)):
                b[rng.randrange(len(b))] = rng.randrange(256)
            bad.append(b"CVS1" + zlib.compress(bytes(b)))
        raised = 0
        for d in bad:
            try:
                w.restore(d)
            except ValueError:
                raised += 1
                self.assertEqual(state(w), before)
            else:
                w = Vt(10, 3)           # a damaged body that still made sense
                w.feed(b"keep")
        self.assertGreater(raised, 20)

    def test_a_run_of_2_30_cells_in_a_snapshot_is_refused(self):
        # The cell count of a style run (the first u32 of a ``(cells, style
        # id)`` pair in the runs of a row) was expanded before anything
        # looked at it: 2**30 made a row of 2**30 cells, some 10 GB in the
        # Python class and 30 GB through the Rust one. Run in a process of
        # its own, its address space held to 4 GB where that can be set.
        code = r"""
import json, struct, sys, zlib
try:
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    lim = (4 << 30) if hard == resource.RLIM_INFINITY else min(hard, 4 << 30)
    if soft == resource.RLIM_INFINITY or soft > lim:
        resource.setrlimit(resource.RLIMIT_AS, (lim, hard))
except (ImportError, ValueError, OSError):
    pass
from console_ui import vt
src = vt.PyVt(20, 4, warm_rows=5)
src.feed(b"\x1b[31mcolour\r\n" * 40)
body = zlib.decompress(src.snapshot()[4:])
n = struct.unpack_from("<I", body)[0]
sizes = json.loads(body[4:4 + n].decode())["blobs"]     # styles, grid text, grid runs, warm text, warm runs
bad = []
for blob, what in ((2, "grid"), (4, "warm tier")):
    for cells in (1 << 30, 0xffffffff, 4097):
        b = bytearray(body)
        struct.pack_into("<I", b, 4 + n + sum(sizes[:blob]) + 4, cells)
        snap = b"CVS1" + zlib.compress(bytes(b), 1)
        for cls in (vt.PyVt, vt.Vt):
            v = cls(10, 3)
            v.feed(b"keep")
            before = (v.text(), v.gen, v.top, v.epoch, v.cursor(), list(v.styles), v.history_text())
            try:
                v.restore(snap)
                bad.append("%s, %s, %d cells: restored" % (cls.__name__, what, cells))
            except ValueError:
                if before != (v.text(), v.gen, v.top, v.epoch, v.cursor(), list(v.styles), v.history_text()):
                    bad.append("%s, %s: the pane changed" % (cls.__name__, what))
            except BaseException as exc:
                bad.append("%s, %s, %d cells: %s" % (cls.__name__, what, cells, type(exc).__name__))
print("\n".join(bad) or "refused")
"""
        out = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(HERE), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True,
                             env=dict(os.environ, PYTHONPATH=os.pathsep.join(
                                 [os.path.dirname(HERE)] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])))
        self.assertEqual(out.stdout.strip(), "refused")

    def test_snapshot_size(self):
        v = Vt(200, 60)
        v.feed(("\r\n".join("line %d of some log output" % i for i in range(10000))).encode())
        data = v.snapshot()
        self.assertLess(len(data), 200000)


if __name__ == "__main__":
    unittest.main()
