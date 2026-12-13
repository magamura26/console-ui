"""
History compression off the feed (console_ui/vt.py ``on_compress`` and
``Vt.compressed``, conmux plan X5.6).

With the callback set, a history block the byte budget wants compressed is
handed out raw and comes back compressed later: in any order, late, or not
at all. Until then the block is in the history as it is. These tests hold
that path to the synchronous one (the same pane without a callback): the
same history, pages, search hits and snapshots on the corpus and under a
fuzz with random chunks and random arrival of the answers; and they check
what happens to a block that leaves, is cleared, restored over or resized
under while its answer is on the way.
"""
import os
import queue
import random
import re
import sys
import threading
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
from console_ui import vt as vtmod  # noqa: E402
from console_ui import vt_history as vh  # noqa: E402
from console_ui.vt import Vt, MAX_COLS, PENDING_MAX  # noqa: E402
from test_conui_vt_change import random_ops, state  # noqa: E402

FULL = os.environ.get("CONUI_FUZZ", "") == "full"


def python_paths(fn):
    """The test holds the Python emulator's own block objects (it watches
    one change in place, or the decoded-block cache): it runs on
    ``console_ui.vt.PyVt`` whatever backend ``Vt`` is. The Rust emulator
    gives copies; that it hands out, takes back and replaces the same
    blocks is compared with the Python one in tests/test_core_vt_parity.py."""
    def run(self):
        g = fn.__globals__
        old = g["Vt"]
        g["Vt"] = vtmod.PyVt
        try:
            return fn(self)
        finally:
            g["Vt"] = old
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run
ALPHA = "abcdefghijklmnopqrstuvwxyz0123456789 /._-"


def lines_of(n, seed=5, lo=10, hi=38):
    rng = random.Random(seed)
    return ["".join(rng.choice(ALPHA) for _ in range(rng.randint(lo, hi))).rstrip() or "x"
            for _ in range(n)]


class Hand(object):
    """The other side of ``on_compress``: keeps what it was given and
    answers when the test says so."""

    def __init__(self):
        self.vt = None
        self.jobs = []                  # (token, raw) not answered yet
        self.given = []                 # every (token, raw) ever given
        self.answers = []               # (token, result of compressed())

    def __call__(self, token, block):
        assert type(block) is bytes and block[:4] in (vh.RAW, vh.RAW2), block[:4]
        assert type(token) is int
        self.jobs.append((token, block))
        self.given.append((token, block))

    def answer(self, k=None, rng=None):
        """Answer ``k`` jobs, in random order with ``rng``. By default
        all of them, and those their answers bring (an answer makes a
        size known, and the next block may have to go out)."""
        jobs = self.jobs
        out = []
        while jobs:
            if rng is not None:
                rng.shuffle(jobs)
            n = len(jobs) if k is None else min(k, len(jobs))
            for token, block in jobs[:n]:
                got = self.vt.compressed(token, vh.compress_block(block))
                self.answers.append((token, got))
                out.append(got)
            del jobs[:n]
            if k is not None:
                break
        return out


def flood(v, n=600, seed=5, piece=30):
    """``n`` lines in feeds of ``piece`` lines: with ``SMALL`` limits every
    feed closes a block larger than the byte budget."""
    text = lines_of(n, seed)
    for i in range(0, n, piece):
        v.feed(("\r\n".join(text[i:i + piece]) + "\r\n").encode())
    return text


#: limits under which each block is handed out and waits for its answer
SMALL = {"warm_rows": 5, "history_bytes": 600}


def pane(cols=40, rows=6, hand=True, spill=None, **kw):
    h = Hand() if hand else None
    v = Vt(cols, rows, on_compress=h, on_spill=spill, **kw)
    if h is not None:
        h.vt = v
    return v, h


def settle(v):
    n = 0
    while v.housekeep():
        n += 1
        assert n < 100000
    return n


def check(case, v, note=""):
    """What must hold after any call: the counters describe the blocks."""
    cold = v._cold
    case.assertEqual(v._cold_bytes, sum(len(b[2]) for b in cold), note)
    pend = list(v._hpend.values())
    case.assertEqual(v._hpb, sum(len(b[2]) for b in pend), note)
    case.assertLessEqual(len(pend), PENDING_MAX, note)
    # a block is the object itself in the Python emulator; the Rust one
    # gives copies, and there a block is known by its lines
    key = id if type(v) is vtmod.PyVt else (lambda b: (b[0], b[1]))
    ids = [key(b) for b in cold]
    tail = len(cold) - v._nraw
    case.assertGreaterEqual(tail, 0, note)
    for b in pend:
        case.assertIn(key(b), ids[:tail], note)         # in the history, before the tail
        case.assertIn(b[2][:4], (vh.RAW, vh.RAW2), note)
    out = set(key(b) for b in pend)
    for i, b in enumerate(cold):
        if i >= tail:
            case.assertIn(b[2][:4], (vh.RAW, vh.RAW2), note)
        elif key(b) not in out:
            case.assertEqual(b[2][:4], vh.ZIP, note)
    for a, b in zip(cold, cold[1:]):
        case.assertEqual(a[0] + a[1], b[0], note)       # no gap, no overlap
    if cold:
        case.assertEqual(cold[-1][0] + cold[-1][1], v._hfirst, note)
    # the limits: rows, and bytes of everything whose size is known
    case.assertGreaterEqual(v.history_first, v.top - v.history_limit, note)
    if len(cold) > len(pend):
        case.assertLessEqual(v._cold_bytes - v._hpb, v.history_bytes, note)
    case.assertLessEqual(v._cold_bytes, v.history_bytes + PENDING_MAX * 65536, note)
    st = v.history_stats()
    case.assertEqual((st["blocks"], st["raw_blocks"], st["pending_blocks"], st["cold_bytes"]),
                     (len(cold), v._nraw + len(pend), len(pend), v._cold_bytes), note)


def styled(v, rows):
    """Rows as glyphs and styles (the link as its URL), without the blank
    cells at the end: a row of the screen keeps cells beyond the pane
    width until something erases them, a restored one does not."""
    out = []
    for r in rows:
        n = len(r[0])
        while n and r[0][n - 1] == " " and r[1][n - 1] == 0:
            n -= 1
        out.append((r[0][:n], [v.styles[i][:4] + (v.links[v.styles[i][4]],) for i in r[1][:n]]))
    return out


def find(v, pattern, lo):
    hits = []
    rx = re.compile(pattern)
    for first, texts in v.history_chunks():
        for i, t in enumerate(texts):
            if first + i >= lo and rx.search(t):
                hits.append((first + i, t))
    return hits


def view(v, lo=None, rng=None):
    """What a reader gets from line ``lo`` on (default: all the history):
    rows, text, whole lines, a range, pages, search hits, soft wraps."""
    first = v.history_first
    if lo is None:
        lo = first
    assert lo >= first, (lo, first)
    top = v.top
    wraps, awraps = v._wrap_dump()
    out = {
        "top": top, "screen": v.text(), "cursor": v.cursor(),
        "counters": (v.gen, v.epoch),
        "text": v.history_text(lo),
        "dump": v._hist_dump()[lo - first:],
        "logical": v.logical_lines(lo),
        "range": v.text_range(lo, 0, top + v.rows, MAX_COLS),
        "wraps": (sorted((k, w) for k, w in wraps.items() if k >= lo), awraps),
        "wrapped": [n for n in range(lo, top) if v.row_wrapped(n)],
        "hits": find(v, r"a.b|7|line 1", lo),
    }
    if rng is not None and top > lo:
        pages = []
        for _ in range(4):
            a = rng.randrange(lo, top + 1)
            k = rng.randrange(1, 40)
            got_first, rows = v.lines(a, k)
            pages.append((a, k, got_first, styled(v, rows)))
            c0, c1 = rng.randrange(0, 12), rng.randrange(0, 50)
            pages.append(v.text_range(a, c0, a + k, c1))
            pages.append(v.logical_lines(a, k))
            pages.append(v.history_text(a, k))
        out["pages"] = pages
    return out


def same(case, a, b, note="", lo=None, seed=1):
    """Pane ``b`` (answers on the way or in) reads as pane ``a`` (no
    callback) from ``lo`` on."""
    va = view(a, lo, random.Random(seed))
    vb = view(b, lo, random.Random(seed))
    for key in va:
        case.assertEqual(vb[key], va[key], "%s: %s" % (key, note))


def decoded(blocks):
    """Spilled blocks as text and wraps by line."""
    out = []
    for first, n, data in blocks:
        f, rows, styles, links, wraps = vh.decode_block_wraps(data)
        assert (f, len(rows)) == (first, n) and data[:4] == vh.ZIP
        out.append((f, [t for t, _r in rows],
                    [[styles[i][:4] + (links[styles[i][4]],)
                      for i in vtmod.expand_row(t, r, 0)[1]] for t, r in rows],
                    sorted(wraps.items())))
    return out


class TestHandOut(unittest.TestCase):
    def test_without_a_callback_nothing_is_handed_out(self):
        v = Vt(40, 6, **SMALL)
        flood(v)
        st = v.history_stats()
        self.assertEqual((st["pending_blocks"], v._hpend, v._hpb, v._htok), (0, {}, 0, 0))
        check(self, v)

    @python_paths
    def test_a_raw_block_goes_out_and_comes_back(self):
        v, h = pane(**SMALL)
        text = flood(v, 200)
        self.assertGreater(len(h.given), 3)
        self.assertEqual(len(set(t for t, _b in h.given)), len(h.given))    # tokens used once
        self.assertEqual(v.history_stats()["pending_blocks"], len(h.jobs))
        check(self, v)
        # the block is read while its answer is out
        self.assertEqual(v.history_text(), text[:v.top])
        token, raw = h.jobs[0]
        blk = v._hpend[token]
        self.assertIs(blk[2], raw)
        v.history_bytes = 1 << 20                       # room for its answer
        before = v._cold_bytes
        self.assertEqual(h.answer(1), [True])
        self.assertEqual(blk[2], vh.compress_block(raw))
        self.assertEqual(v._cold_bytes, before - len(raw) + len(blk[2]))
        self.assertEqual(v.history_text(v.history_first), text[v.history_first:v.top])
        check(self, v)
        # an answer comes once
        self.assertFalse(v.compressed(token, vh.compress_block(raw)))
        self.assertFalse(v.compressed(10 ** 9, vh.compress_block(raw)))
        check(self, v)

    def test_no_more_than_the_bound_are_out(self):
        v, h = pane(warm_rows=5, history_bytes=3000, history_limit=10 ** 9)
        text = lines_of(900, 8)
        fed = 0
        while len(v._hpend) < PENDING_MAX:
            v.feed(("\r\n".join(text[fed:fed + 30]) + "\r\n").encode())
            fed += 30
            check(self, v)
        self.assertEqual(len(h.jobs), PENDING_MAX)
        self.assertEqual(v.history_first, 0)
        # with the bound reached the feed compresses, as without a callback
        zipped = sum(1 for b in v._cold if b[2][:4] == vh.ZIP)
        self.assertEqual(zipped, 0)
        for _ in range(2):
            v.feed(("\r\n".join(text[fed:fed + 30]) + "\r\n").encode())
            fed += 30
            check(self, v)
        self.assertEqual(len(h.given), PENDING_MAX)
        self.assertGreaterEqual(sum(1 for b in v._cold if b[2][:4] == vh.ZIP), 2)
        self.assertLessEqual(v._cold_bytes - v._hpb, 3000)
        self.assertEqual(v.history_text(), text[:v.top])
        v.history_bytes = 1 << 20                               # room for the answers
        got = h.answer(PENDING_MAX, random.Random(3))
        self.assertEqual(got, [True] * PENDING_MAX)             # in any order
        check(self, v)
        self.assertEqual(v.history_text(), text[:v.top])
        v.set_history(history_bytes=3000)
        for _ in range(3):
            v.feed(("\r\n".join(text[fed:fed + 30]) + "\r\n").encode())
            fed += 30
        self.assertGreater(len(h.given), PENDING_MAX)           # and hands out again
        check(self, v)

    @python_paths
    def test_the_cached_block_survives_its_answer(self):
        v, h = pane(**SMALL)
        text = flood(v, 150)
        token, _raw = h.jobs[0]
        blk = v._hpend[token]
        self.assertEqual(v.history_text(blk[0], 1), [text[blk[0]]])
        got = v._hcache[2]
        v.history_bytes = 1 << 20
        h.answer(1)
        self.assertIs(v._hcache[2], got)                        # not decoded again
        self.assertIs(v._hcache[1], blk[2])
        self.assertEqual(v.history_text(blk[0], blk[1]), text[blk[0]:blk[0] + blk[1]])

    def test_a_callback_that_raises_or_answers_at_once(self):
        def boom(token, block):
            raise RuntimeError("no worker")
        a = Vt(40, 6, **SMALL)
        b = Vt(40, 6, on_compress=boom, **SMALL)
        c = Vt(40, 6, **SMALL)
        c.on_compress = lambda token, block: c.compressed(token, vh.compress_block(block))
        for v in (a, b, c):
            flood(v, 700)
            check(self, v)
        self.assertGreater(b.compress_errors, 0)
        self.assertEqual((a.compress_errors, c.compress_errors), (0, 0))
        for v in (b, c):
            self.assertEqual(v._hpend, {})
            self.assertEqual(state(v), state(a))                # block for block
            self.assertEqual(v.snapshot(), a.snapshot())

    def test_an_answer_cut_short_is_taken_and_breaks_the_read(self):
        # Today's behaviour, in both classes, pinned: ``compressed`` checks
        # the head of the answer (magic, first line, rows) and nothing
        # after it, so a compressed block that lost its end is taken as
        # the block. It is not counted as an error, and reading those
        # lines back raises. (A fix: compare the Adler-32 at the end of
        # the answer with that of the raw block the pane still holds.)
        for cls in (Vt, vtmod.PyVt):
            h = Hand()
            v = cls(40, 6, on_compress=h, **SMALL)
            text = flood(v, 150)
            token, raw = h.jobs.pop(0)
            first, rows = vh.block_info(raw)
            v.history_bytes = 1 << 20
            self.assertTrue(v.compressed(token, vh.compress_block(raw)[:-5]))
            self.assertEqual(v.compress_errors, 0)
            self.assertEqual(v.history_stats()["pending_blocks"], len(h.jobs))
            with self.assertRaises(ValueError):
                v.history_text(first, rows)
            with self.assertRaises(ValueError):
                v.text_range(first, 0, first + 1, 5)
            # the lines of the other blocks read, and the pane goes on
            last = v.top - 1
            self.assertEqual(v.history_text(last, 1), [text[last]])
            v.feed(b"more\r\n" * 6)
            self.assertEqual(v.history_text(v.top - 1, 1), ["more"])

    @python_paths
    def test_a_wrong_answer_is_replaced(self):
        v, h = pane(**SMALL)
        w = Vt(40, 6, **SMALL)
        text = flood(v, 240)
        flood(w, 240)
        self.assertGreaterEqual(len(h.jobs), 6)
        jobs = list(h.jobs)
        other = vh.compress_block(jobs[1][1])
        answers = [None, b"junk", other, jobs[3][1],                # gave up, not a block,
                   vh.ZIP + b"\x00\x01", memoryview(vh.compress_block(jobs[5][1]))]
        for (token, raw), ans in zip(jobs, answers):                # other lines, raw, cut
            blk = v._hpend[token]
            self.assertTrue(v.compressed(token, ans))
            self.assertEqual(blk[2], vh.compress_block(raw))
            self.assertIs(type(blk[2]), bytes)
            check(self, v)
        self.assertEqual(v.compress_errors, 4)          # None is not an error, nor the good one
        del h.jobs[:len(answers)]
        h.answer()
        self.assertEqual(v.history_text(), text[v.history_first:v.top])
        same(self, w, v)

    def test_housekeeping_leaves_the_blocks_that_are_out(self):
        v, h = pane(**SMALL)
        text = flood(v, 200)
        v.feed(("\r\n".join(text[:30]) + "\r\n").encode() * 2)
        text += text[:30] * 2
        out = dict(v._hpend)
        self.assertGreater(len(out), 3)
        settle(v)
        check(self, v)
        self.assertEqual(dict(v._hpend), out)
        self.assertEqual(v._nraw, 0)
        for blk in out.values():
            self.assertIn(blk[2][:4], (vh.RAW, vh.RAW2))
        self.assertEqual(h.answer()[:len(out)], [True] * len(out))
        self.assertEqual(v.history_stats()["raw_blocks"], 0)
        self.assertFalse(v.housekeep())
        self.assertEqual(v.history_text(), text[v.history_first:v.top])
        check(self, v)

    def test_bytes_and_rows_are_counted_while_blocks_are_out(self):
        v, h = pane(warm_rows=5, history_bytes=6000, history_limit=10 ** 9)
        w = Vt(40, 6, warm_rows=5, history_bytes=6000, history_limit=10 ** 9)
        for seed in range(6):
            flood(v, 250, seed, 125)
            flood(w, 250, seed, 125)
            check(self, v)
            st = v.history_stats()
            # raw size in the stats, rows in the row count
            self.assertEqual(st["cold_bytes"], sum(len(b[2]) for b in v._cold))
            self.assertEqual(st["cold_rows"] + st["warm_rows"], v.top - v.history_first)
            # the answered part is within the budget; the rest is bounded
            self.assertLessEqual(st["cold_bytes"] - v._hpb, 6000)
            self.assertLessEqual(v._hpb, PENDING_MAX * 65536)
            # nothing the synchronous pane still has is gone
            self.assertLessEqual(v.history_first, w.history_first)
            same(self, w, v, "seed %d" % seed, lo=w.history_first)
            h.answer(rng=random.Random(seed))
            check(self, v)
            self.assertLessEqual(v._cold_bytes, 6000)
            same(self, w, v, "answered, seed %d" % seed)

    def test_the_row_limit_holds_while_blocks_are_out(self):
        v, h = pane(warm_rows=5, history_bytes=1500, history_limit=120)
        w = Vt(40, 6, warm_rows=5, history_bytes=1500, history_limit=120)
        for seed in range(8):
            flood(v, 90, seed)
            flood(w, 90, seed)
            self.assertGreaterEqual(v.history_first, v.top - 120)
            self.assertEqual(len(v.history_text()), v.top - v.history_first)
            self.assertLessEqual(v.top - v.history_first, 120)
            check(self, v)
            same(self, w, v, lo=w.history_first)
        h.answer()
        same(self, w, v)


class TestBlocksThatLeave(unittest.TestCase):
    def setUp(self):
        self.text = lines_of(180, 21)

    def fill(self, v):
        for i in range(0, len(self.text), 30):
            v.feed(("\r\n".join(self.text[i:i + 30]) + "\r\n").encode())

    def filled(self, **kw):
        for k, n in SMALL.items():
            kw.setdefault(k, n)
        v, h = pane(**kw)
        self.fill(v)
        self.assertGreater(len(h.jobs), 3)
        self.assertEqual(len(h.jobs), len(v._hpend))
        return v, h

    def twin(self, **kw):
        for k, n in SMALL.items():
            kw.setdefault(k, n)
        w = Vt(40, 6, **kw)
        self.fill(w)
        return w

    def frozen(self, v):
        return (v.history_first, v.top, v._cold_bytes, v._hpb, len(v._cold), v._nraw,
                [(b[0], b[1], b[2]) for b in v._cold], v.history_text())

    def late(self, v, h):
        """Every answer comes now and finds nothing: the pane does not change."""
        before = self.frozen(v)
        n = len(h.jobs)
        self.assertEqual(h.answer(rng=random.Random(4)), [False] * n)
        self.assertEqual(self.frozen(v), before)
        check(self, v)

    def test_trimmed_by_the_row_limit(self):
        v, h = self.filled(history_limit=10 ** 9)
        first = v.history_first
        v.set_history(history_limit=20)
        self.assertGreater(v.history_first, first)
        self.assertEqual(v._hpend, {})
        self.assertEqual(v._hpb, 0)
        check(self, v)
        self.late(v, h)
        self.assertEqual(v.history_text(), self.text[v.history_first:v.top])

    def test_evicted_by_the_byte_budget_goes_to_the_spill_compressed(self):
        spilled = []
        v, h = self.filled(history_limit=10 ** 9, spill=lambda *a: spilled.append(a))
        ws = []
        w = self.twin(history_limit=10 ** 9, on_spill=lambda *a: ws.append(a))
        self.assertLess(len(spilled), len(ws))          # still here: their size is not known
        v.set_history(history_bytes=0, history_limit=0)
        w.set_history(history_bytes=0, history_limit=0)
        self.assertEqual((v.history_first, w.history_first), (v.top, w.top))
        # a block that was out is compressed by the emulator on its way out
        self.assertEqual(v._hpend, {})
        self.assertEqual((v._cold, v._cold_bytes, v._hpb), ([], 0, 0))
        self.assertEqual([(f, n) for f, n, _d in spilled], [(f, n) for f, n, _d in ws])
        self.assertEqual(spilled, ws)                   # byte for byte, in order
        self.assertTrue(all(d[:4] == vh.ZIP for _f, _n, d in spilled))
        self.late(v, h)
        self.assertEqual(len(spilled), len(ws))         # and is not spilled twice
        lines = [t for _f, texts, _s, _w in decoded(spilled) for t in texts]
        self.assertEqual(lines + v.history_text(), self.text[:v.top])

    def test_cleared_by_csi_3_j(self):
        v, h = self.filled()
        v.feed(b"\x1b[3J")
        self.assertEqual((v._hpend, v._hpb, v._cold, v.history_first), ({}, 0, [], v.top))
        check(self, v)
        self.fill(v)                                    # new blocks go out
        fresh = [t for t, _b in h.jobs if t in v._hpend]
        self.assertTrue(fresh)
        old = [(t, b) for t, b in h.jobs if t not in v._hpend]
        self.assertTrue(old)
        before = self.frozen(v)
        for token, block in old:
            self.assertFalse(v.compressed(token, vh.compress_block(block)))
        self.assertEqual(self.frozen(v), before)
        h.jobs = [(t, b) for t, b in h.jobs if t in v._hpend]
        self.assertEqual(h.answer(), [True] * len(fresh))
        check(self, v)

    def test_a_clear_takes_what_was_not_spilled(self):
        """``CSI 3 J`` clears the history in memory and leaves what was
        spilled. A block whose answer is out is in memory, so it goes,
        where compression inside the feed may have spilled it before."""
        spilled, ws = [], []
        v, h = self.filled(history_limit=10 ** 9, spill=lambda *a: spilled.append(a))
        w = self.twin(history_limit=10 ** 9, on_spill=lambda *a: ws.append(a))
        self.assertLess(v.history_first, w.history_first)
        for p in (v, w):
            p.feed(b"\x1b[3J")
            self.assertEqual(p.history_first, p.top)
        self.assertEqual(spilled, ws[:len(spilled)])
        self.assertLess(len(spilled), len(ws))
        self.late(v, h)
        self.assertEqual(spilled, ws[:len(spilled)])

    def test_a_budget_raised_while_blocks_are_out(self):
        """Lines that wait for a size stay when the budget grows before
        the size is known; compression inside the feed has let them go."""
        v, h = self.filled()
        w = self.twin()
        self.assertLess(v.history_first, w.history_first)
        for p in (v, w):
            p.set_history(history_bytes=1 << 20)
        h.answer()
        check(self, v)
        self.assertLess(v.history_first, w.history_first)
        self.assertEqual(v.history_text(), self.text[v.history_first:v.top])
        same(self, w, v, lo=w.history_first)

    def test_ris_keeps_the_history_and_its_answers(self):
        v, h = self.filled()
        v.feed(b"\x1bc")
        check(self, v)
        n = len(h.jobs)
        self.assertEqual(h.answer()[:n], [True] * n)
        w = self.twin()
        w.feed(b"\x1bc")
        same(self, w, v)

    def test_restore_forgets_them_and_does_not_reuse_tokens(self):
        v, h = self.filled()
        snap = v.snapshot()
        self.fill(v)
        self.assertGreater(len(v._hpend), 0)
        h.jobs = [(t, b) for t, b in h.jobs if t in v._hpend]
        old = list(h.jobs)
        old_tokens = set(t for t, _b in old)
        v.restore(snap)
        self.assertIs(v.on_compress, h)                 # the callback stays
        self.assertEqual((v._hpend, v._hpb), ({}, 0))
        check(self, v)
        self.fill(v)
        fresh = set(v._hpend)
        self.assertTrue(fresh)
        self.assertFalse(fresh & old_tokens)            # a late answer cannot hit a new block
        before = self.frozen(v)
        for token, block in old:
            self.assertFalse(v.compressed(token, vh.compress_block(block)))
        self.assertEqual(self.frozen(v), before)
        h.jobs = [(t, b) for t, b in h.jobs if t in fresh]
        self.assertEqual(h.answer(), [True] * len(fresh))
        check(self, v)

    @python_paths
    def test_a_snapshot_while_blocks_are_out(self):
        v, h = self.filled()
        w = self.twin()
        out = dict(v._hpend)
        self.assertGreater(len(out), 2)
        before = self.frozen(v)
        data = v.snapshot()
        # the pane is not changed: the blocks are still out, and raw
        self.assertEqual((self.frozen(v), dict(v._hpend)), (before, out))
        self.assertEqual(v.snapshot(), data)
        check(self, v)
        # in the snapshot they are compressed; only the tail of the cold tier is raw
        u = Vt(1, 1, history_bytes=1 << 30)
        u.__dict__.update(u._restored(data).__dict__)
        self.assertEqual([(b[0], b[1]) for b in u._cold], [(b[0], b[1]) for b in v._cold])
        ids = set(map(id, out.values()))
        for b, c in zip(u._cold, v._cold):
            self.assertEqual(b[2], vh.compress_block(c[2]) if id(c) in ids else c[2])
        tail = len(u._cold) - u._nraw
        self.assertTrue(all(b[2][:4] == vh.ZIP for b in u._cold[:tail]))
        self.assertTrue(all(b[2][:4] != vh.ZIP for b in u._cold[tail:]))
        # a pane restored from it has nothing out and is within its budget
        u = Vt.from_snapshot(data)
        self.assertEqual((u._hpend, u._hpb), ({}, 0))
        check(self, u)
        self.assertLessEqual(u._cold_bytes, SMALL["history_bytes"])
        self.assertLess(len(u._cold), len(v._cold))
        self.assertLessEqual(v.history_first, u.history_first)
        same(self, u, v, lo=u.history_first)
        # the answers still come, and then it is the pane the snapshot gave
        self.assertEqual(h.answer(len(out)), [True] * len(out))
        h.answer()
        check(self, v)
        same(self, u, v)
        same(self, w, v)
        # all three go on alike
        for p in (u, v, w):
            self.fill(p)
            check(self, p)
        h.answer()
        same(self, w, u)
        same(self, w, v)
        settle(u)
        settle(v)
        settle(w)
        self.assertEqual(state(u), state(w))
        self.assertEqual(state(v), state(w))
        self.assertEqual(v.snapshot(), w.snapshot())

    def test_a_resize_while_blocks_are_out(self):
        v, h = self.filled()
        w = self.twin()
        for size in ((17, 3), (60, 9), (5, 2), (40, 6)):
            for p in (v, w):
                p.resize(*size)
                self.fill(p)
            check(self, v)
            same(self, w, v, "size %r" % (size,), lo=w.history_first)
            h.answer(2, random.Random(size[0]))
            check(self, v)
        h.answer()
        same(self, w, v)


def feed_both(a, b, data, rng, hand, sizes=(1, 3, 17, 64, 300, 1230, 4096, 70000)):
    i = 0
    while i < len(data):
        k = rng.choice(sizes)
        a.feed(data[i:i + k])
        b.feed(data[i:i + k])
        i += k
        if hand.jobs and rng.random() < 0.1:
            hand.answer(rng.randrange(1, 4), rng)


class TestCorpus(unittest.TestCase):
    """Every recorded stream, three times over so it scrolls, through a
    pane with small limits: the history of the pane that hands its blocks
    out is the history of the one that compresses them itself."""

    LIMITS = ((400, 4, 10 ** 9), (1500, 0, 10 ** 9), (900, 12, 300), (6000, 3, 10 ** 9))

    def run_stream(self, name, data, limits, seed, spill):
        hb, warm, limit = limits
        rng = random.Random(seed)
        sa, sb = [], []
        a = Vt(corpus.COLS, corpus.ROWS, history_bytes=hb, warm_rows=warm, history_limit=limit,
               on_spill=(lambda *x: sa.append(x)) if spill else None)
        b, h = pane(corpus.COLS, corpus.ROWS, history_bytes=hb, warm_rows=warm,
                    history_limit=limit, spill=(lambda *x: sb.append(x)) if spill else None)
        note = "%s %r seed %d" % (name, limits, seed)
        for _ in range(6):
            feed_both(a, b, data, rng, h)
            check(self, b, note)
            self.assertLessEqual(b.history_first, a.history_first, note)
            same(self, a, b, note, lo=a.history_first, seed=seed)
        h.answer(rng=rng)
        check(self, b, note)
        self.assertEqual(b._hpend, {}, note)
        same(self, a, b, note, seed=seed)
        self.assertEqual(decoded(sb), decoded(sa), note)
        self.assertEqual(sb, sa, note)
        settle(a)
        settle(b)
        same(self, a, b, note, seed=seed)
        self.assertEqual(state(b), state(a), note)
        self.assertEqual(b.snapshot(), a.snapshot(), note)
        return len(h.given)

    def test_every_stream_reads_the_same(self):
        given = 0
        for i, name in enumerate(corpus.names()):
            data = corpus.raw(name)
            for j, limits in enumerate(self.LIMITS):
                given += self.run_stream(name, data, limits, 100 * i + j, spill=bool(j & 1))
        self.assertGreater(given, 60)

    def test_the_corpus_in_one_pane(self):
        data = b"".join(corpus.raw(name) + b"\x1b[?1049l\x1b[r\x1b[0m\r\n"
                        for name in corpus.names())
        given = 0
        for j, limits in enumerate(self.LIMITS):
            given += self.run_stream("all", data, limits, 7000 + j, spill=not j & 1)
        self.assertGreater(given, 30)

    def test_snapshots_on_the_way(self):
        rng = random.Random(77)
        data = b"".join(corpus.raw(name) for name in ("ls_color", "man", "gitgraph", "bash"))
        data = data * 3
        a = Vt(corpus.COLS, corpus.ROWS, history_bytes=500, warm_rows=4)
        b, h = pane(corpus.COLS, corpus.ROWS, history_bytes=500, warm_rows=4)
        i = 0
        cuts = 0
        while i < len(data):
            k = rng.choice((64, 300, 1230, 4096))
            a.feed(data[i:i + k])
            b.feed(data[i:i + k])
            i += k
            if rng.random() < 0.05:
                h.answer(rng.randrange(1, 3), rng)
            if b._hpend and rng.random() < 0.3:
                cuts += 1
                out = len(b._hpend)
                c = Vt.from_snapshot(b.snapshot())
                self.assertEqual((len(b._hpend), len(c._hpend)), (out, 0))
                check(self, c)
                self.assertLessEqual(b.history_first, c.history_first)
                same(self, c, b, "cut at %d" % i, lo=c.history_first)
                same(self, a, c, "cut at %d" % i, lo=max(a.history_first, c.history_first))
                same(self, a, b, "cut at %d" % i, lo=a.history_first)
                if rng.random() < 0.5:                  # go on from the snapshot
                    b.restore(c.snapshot())
                    check(self, b)
        self.assertGreater(cuts, 5)
        h.answer(rng=rng)
        same(self, a, b)


class TestFuzz(unittest.TestCase):
    def one(self, seed, spill):
        rng = random.Random(seed)
        cols, rows = rng.choice((8, 20, 33)), rng.choice((3, 6, 10))
        kw = {"history_limit": rng.choice((0, 50, 400, 10 ** 9)),
              "warm_rows": rng.choice((0, 3, 10)),
              "history_bytes": rng.choice((0, 300, 1200, 5000, 1 << 20))}
        sa, sb = [], []
        a = Vt(cols, rows, on_spill=(lambda *x: sa.append(x)) if spill else None, **kw)
        b, h = pane(cols, rows, spill=(lambda *x: sb.append(x)) if spill else None, **kw)
        note = "seed %d %r" % (seed, kw)
        for step in range(rng.randrange(20, 260)):
            k = rng.random()
            if k < 0.03:
                size = (rng.randrange(1, 40), rng.randrange(1, 12))
                a.resize(*size)
                b.resize(*size)
            elif k < 0.05:
                lim = {"history_bytes": rng.choice((0, 300, 1200, 5000))} if rng.random() < 0.6 \
                    else {"history_limit": rng.choice((0, 50, 400, 10 ** 9))}
                if lim.get("history_bytes", 0) > a.history_bytes:
                    # a larger budget keeps the blocks that waited for a
                    # size (test_a_budget_raised_while_blocks_are_out)
                    h.answer(rng=rng)
                a.set_history(**lim)
                b.set_history(**lim)
            elif k < 0.08:
                # a quiet moment: the answers are in, both panes tidy up
                h.answer(rng=rng)
                settle(a)
                settle(b)
                self.assertEqual(state(b), state(a), note)
            elif k < 0.11:
                data = b.snapshot()
                check(self, b, note)
                if rng.random() < 0.5:
                    # both, so that what a snapshot leaves out (a sequence
                    # the parser is in the middle of) is the same for both
                    b.restore(data)
                    a.restore(a.snapshot())
                    self.assertIs(b.on_compress, h)
                else:
                    c = Vt.from_snapshot(data)
                    check(self, c, note)
                    same(self, c, b, note, lo=c.history_first, seed=seed)
                    if not b._hpend:
                        self.assertEqual(state(c), state(b), note)
                        self.assertEqual(c.snapshot(), data, note)
            elif k < 0.16:
                # answers nobody waits for: old tokens, twice, never given
                for token, block in rng.sample(h.given, min(3, len(h.given))):
                    if token not in b._hpend:
                        self.assertFalse(b.compressed(token, vh.compress_block(block)), note)
                self.assertFalse(b.compressed(-1, None), note)
            else:
                # one chunk of output cut anywhere, the same cuts for both
                data = b"".join(random_ops(rng, a) for _ in range(rng.randrange(1, 5)))
                if spill:
                    # CSI 3 J clears what is in memory and leaves what was
                    # spilled: a block whose answer is out is still in
                    # memory (see test_a_clear_takes_what_was_not_spilled)
                    data = data.replace(b"\x1b[3J", b"\x1b[2J")
                if rng.random() < 0.25:
                    data += ("".join("%s\r\n" % ("w" * rng.randrange(1, 90))
                                     for _ in range(rng.randrange(5, 60)))).encode()
                i = 0
                while i < len(data):
                    n = rng.choice((1, 2, 7, 50, 400, 5000))
                    a.feed(data[i:i + n])
                    b.feed(data[i:i + n])
                    i += n
            if h.jobs and rng.random() < 0.35:
                h.answer(rng.randrange(1, 5), rng)      # some answers, in any order
            check(self, b, "%s step %d" % (note, step))
            self.assertLessEqual(b.history_first, a.history_first, note)
            if step % 9 == 0:
                same(self, a, b, "%s step %d" % (note, step), lo=a.history_first, seed=seed)
        h.answer(rng=rng)
        check(self, b, note)
        self.assertEqual(b._hpend, {}, note)
        same(self, a, b, note, seed=seed)
        self.assertEqual(sb, sa, note)
        settle(a)
        settle(b)
        self.assertEqual(state(b), state(a), note)
        self.assertEqual(b.snapshot(), a.snapshot(), note)
        return len(h.given), len([1 for _t, got in h.answers if not got])

    def test_random_streams_random_answers(self):
        given = dropped = 0
        for seed in range(1500 if FULL else 60):
            g, d = self.one(seed, spill=bool(seed & 1))
            given += g
            dropped += d
        self.assertGreater(given, 300)
        self.assertGreater(dropped, 5)

    def test_housekeeping_at_any_moment(self):
        """Housekeeping steps while answers are out move the block
        borders, so the two panes may let go of different lines; what
        they hold and what they spilled is the same text all the same."""
        for seed in range(300 if FULL else 25):
            rng = random.Random(9000 + seed)
            kw = {"history_limit": 10 ** 9, "warm_rows": rng.choice((0, 3, 10)),
                  "history_bytes": rng.choice((300, 1200, 5000))}
            sa, sb = [], []
            a = Vt(30, 5, on_spill=lambda *x: sa.append(x), **kw)
            b, h = pane(30, 5, spill=lambda *x: sb.append(x), **kw)
            for step in range(120):
                data = ("".join("%d %s\r\n" % (step, "z" * rng.randrange(1, 70))
                                for _ in range(rng.randrange(1, 40)))).encode()
                a.feed(data)
                b.feed(data)
                for _ in range(rng.randrange(0, 3)):
                    a.housekeep()
                    b.housekeep()
                if rng.random() < 0.4:
                    h.answer(rng.randrange(1, 4), rng)
                check(self, b, "seed %d" % seed)
            h.answer(rng=rng)
            full = []
            for v, sp in ((a, sa), (b, sb)):
                lines = [t for _f, texts, _s, _w in decoded(sp) for t in texts]
                self.assertEqual(sum(n for _f, n, _d in sp), v.history_first)
                full.append(lines + v.history_text())
            self.assertEqual(full[1], full[0], "seed %d" % seed)
            self.assertEqual(b.text_range(b.history_first, 0, b.top + 5, MAX_COLS),
                             a.text_range(b.history_first, 0, a.top + 5, MAX_COLS)
                             if a.history_first <= b.history_first else
                             b.text_range(b.history_first, 0, b.top + 5, MAX_COLS))


class TestWorkerThread(unittest.TestCase):
    def test_a_thread_compresses_while_the_pane_is_fed(self):
        """The shape a server gives it: the callback queues the bytes, a
        thread compresses them, the answers go back on the feeding thread."""
        jobs = queue.Queue()
        done = queue.Queue()

        def work():
            while True:
                job = jobs.get()
                if job is None:
                    return
                done.put((job[0], vh.compress_block(job[1])))

        t = threading.Thread(target=work)
        t.start()
        try:
            a = Vt(120, 30, history_bytes=200000, warm_rows=50, history_limit=10 ** 9)
            b = Vt(120, 30, history_bytes=200000, warm_rows=50, history_limit=10 ** 9,
                   on_compress=lambda token, block: jobs.put((token, block)))
            text = lines_of(3000, 3, 20, 110)
            data = ("\r\n".join(text) + "\r\n").encode()
            taken = 0
            for rep in range(12):
                for i in range(0, len(data), 30000):
                    a.feed(data[i:i + 30000])
                    b.feed(data[i:i + 30000])
                    while True:
                        try:
                            token, z = done.get_nowait()
                        except queue.Empty:
                            break
                        taken += b.compressed(token, z)
                    check(self, b)
            while b._hpend:
                token, z = done.get(timeout=30)
                taken += b.compressed(token, z)
        finally:
            jobs.put(None)
            t.join()
        self.assertGreater(taken, 20)
        check(self, b)
        same(self, a, b)
        settle(a)
        settle(b)
        self.assertEqual(b.snapshot(), a.snapshot())


if __name__ == "__main__":
    unittest.main()
