"""
The conformance corpus of the terminal emulator (conmux plan U3.7):
streams recorded on the target with ``script`` (bash, vim, less, man, top,
``ls --color``, a progress bar, truecolour gradients, a ``git log --graph``
like stream and an htop-like screen; see tests/vt_corpus/record.sh) and the
golden grids they must end on (tests/vt_corpus/make_golden.py).

Every stream is fed whole, in random chunks, a byte at a time and with the
bulk scroll path off: the grid is the golden each time. Nothing in the
corpus is unknown to the emulator, a mirror follows every stream, and a
snapshot taken anywhere restores to the same pane.
"""
import json
import os
import random
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "vt_corpus"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import make_golden as corpus  # noqa: E402
from console_ui.vt import Vt  # noqa: E402


def python_paths(fn):
    """The test watches the Python emulator's own methods, caches or object
    identities (which path took a run, that glyph strings are shared, the
    size of its lists): it runs on ``console_ui.vt.PyVt`` whatever backend
    ``Vt`` is. What the Rust emulator does with the same input is compared
    with the Python one in tests/test_core_vt_parity.py."""
    def run(self):
        from console_ui.vt import PyVt
        g = fn.__globals__
        old = g["Vt"]
        g["Vt"] = PyVt
        try:
            return fn(self)
        finally:
            g["Vt"] = old
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run
from test_conui_vt_change import Mirror, state  # noqa: E402

EXPECTED = ["bash", "gitgraph", "gradient", "htoplike", "less", "ls_color", "man",
            "progress", "top", "vim"]


def golden(name):
    with open(corpus.golden_path(name), encoding="utf-8") as f:
        return json.load(f)


def feed_chunks(v, data, rng):
    i = 0
    while i < len(data):
        k = rng.choice((1, 3, 17, 64, 300, 1230, 4096, 70000))
        v.feed(data[i:i + k])
        i += k


class TestCorpus(unittest.TestCase):
    def test_the_corpus_is_complete(self):
        self.assertEqual(corpus.names(), EXPECTED)
        for name in EXPECTED:
            data = corpus.raw(name)
            self.assertGreater(len(data), 500)
            self.assertIn(b"\r\n", data)        # the attributes file kept the bytes
            self.assertEqual([g["at"] for g in golden(name)], corpus.checkpoints(data))

    def test_whole_streams_match_the_goldens(self):
        for name in EXPECTED:
            data = corpus.raw(name)
            for want in golden(name):
                v = Vt(corpus.COLS, corpus.ROWS)
                v.feed(data[:want["at"]])
                self.assertEqual(corpus.grid_of(v, want["at"]), want, name)
                self.assertEqual((v.unknown, v.unknown_log), (0, []), name)

    def test_random_chunks_match_the_goldens(self):
        rng = random.Random(1211)
        for name in EXPECTED:
            data = corpus.raw(name)
            for want in golden(name):
                for _ in range(3):
                    v = Vt(corpus.COLS, corpus.ROWS)
                    feed_chunks(v, data[:want["at"]], rng)
                    self.assertEqual(corpus.grid_of(v, want["at"]), want, name)

    def test_byte_by_byte(self):
        for name in EXPECTED:
            data = corpus.raw(name)
            want = golden(name)[-1]
            v = Vt(corpus.COLS, corpus.ROWS)
            for i in range(len(data)):
                v.feed(data[i:i + 1])
            self.assertEqual(corpus.grid_of(v, want["at"]), want, name)
            self.assertEqual(v.unknown, 0, name)

    @python_paths
    def test_bulk_path_off_and_on(self):
        for name in EXPECTED:
            data = corpus.raw(name)
            a = Vt(corpus.COLS, corpus.ROWS)
            b = Vt(corpus.COLS, corpus.ROWS)
            b.bulk = False
            a.feed(data)
            b.feed(data)
            self.assertEqual(state(a), state(b), name)
            self.assertEqual(corpus.grid_of(b, len(data)), golden(name)[-1], name)
        # and a size at which the plain streams do take the bulk path
        taken = 0
        for name in ("ls_color", "gitgraph", "man", "top"):
            data = corpus.raw(name)
            a = Vt(40, 5)
            b = Vt(40, 5)
            b.bulk = False
            calls = []
            orig = a._bulk
            a._bulk = lambda ls, orig=orig: (calls.append(len(ls)), orig(ls))[1]
            a.feed(data)
            b.feed(data)
            taken += len(calls)
            a._bulk = b._bulk = None
            self.assertEqual(state(a), state(b), name)
        self.assertGreater(taken, 0)

    def test_a_mirror_follows_every_stream(self):
        rng = random.Random(7)
        for name in EXPECTED:
            data = corpus.raw(name)
            v = Vt(corpus.COLS, corpus.ROWS)
            m = Mirror()
            i = 0
            while i < len(data):
                k = rng.choice((7, 64, 300, 1230, 4096))
                v.feed(data[i:i + k])
                i += k
                m.sync(v)
                m.check(self, v, "%s at %d" % (name, i))

    def test_restore_of_a_snapshot_equals_the_pane(self):
        rng = random.Random(9)
        for name in EXPECTED:
            data = corpus.raw(name)
            cuts = sorted([len(data)] + corpus.checkpoints(data)
                          + [rng.randrange(len(data)) for _ in range(4)])
            for cut in cuts:
                v = Vt(corpus.COLS, corpus.ROWS)
                v.feed(data[:cut])
                v.feed(b"\x18")             # a snapshot does not carry half a sequence
                w = Vt.from_snapshot(v.snapshot())
                self.assertEqual(state(w), state(v), "%s at %d" % (name, cut))
                v.feed(data[cut:])
                w.feed(data[cut:])
                self.assertEqual(state(w), state(v), "%s from %d" % (name, cut))

    def test_other_sizes_never_raise(self):
        for name in EXPECTED:
            data = corpus.raw(name)
            for cols, rows in ((1, 1), (7, 3), (80, 24), (200, 60), (333, 9)):
                v = Vt(cols, rows)
                v.feed(data)
                self.assertEqual(len(v._rows), rows)

    def test_what_the_goldens_say(self):
        g = golden("bash")[-1]
        self.assertIn("hello world", g["lines"])
        self.assertIn("red and line", g["lines"])
        row = g["lines"].index("red and line")
        self.assertEqual(g["styles"][row], [[3, "i1", "-", 1], [5, "-", "-", 0], [4, "-", "-", 2]])
        g = golden("vim")[0]
        self.assertTrue(g["alt"])
        self.assertEqual(g["lines"][0], "  1 #include <stdio.h>")
        g = golden("gradient")[-1]
        self.assertEqual(g["styles"][0][0], [1, "-", "#0000ff", 0])
        self.assertEqual(g["styles"][0][95], [1, "-", "#ff0000", 0])
        self.assertEqual(len(g["styles"][0]), 96)
        g = golden("htoplike")[0]
        self.assertTrue(g["lines"][5].startswith("    PID USER       PRI  NI"))
        self.assertEqual(g["styles"][5], [[100, "i0", "i2", 0]])
        self.assertEqual(golden("ls_color")[-1]["top"], 118)


if __name__ == "__main__":
    unittest.main()
