"""
Scrollback tiers of the terminal emulator (console_ui/vt.py and
vt_history.py, conmux plan U3.4).

Lines are addressed by absolute number in every tier: warm rows (text and
style runs over the pane's table) and cold blocks (64 KiB, zlib, each with
its own style and link table, so a block is read with no pane at hand).
The limits in rows and in bytes hold, and what leaves the memory goes to
the spill hook in order.
"""
import os
import random
import sys
import types
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import vt as vtmod  # noqa: E402
from console_ui import vt_history as vh  # noqa: E402
from console_ui.vt import Vt, COLOR_INDEX as IDX, COLOR_RGB as RGB, BOLD  # noqa: E402
from console_ui.vt import PyVt  # noqa: E402

ALPHA = "abcdefghijklmnopqrstuvwxyz0123456789 /._-"


def text_lines(n, seed=7, lo=20, hi=120):
    rng = random.Random(seed)
    return ["".join(rng.choice(ALPHA) for _ in range(rng.randint(lo, hi))).rstrip() or "x"
            for _ in range(n)]


def settle(v):
    steps = 0
    while v.housekeep():
        steps += 1
        assert steps < 100000
    return steps


def styled(row, table):
    return [table[i] for i in row[1]]


class TestBlockCodec(unittest.TestCase):
    STYLES = [(0, 0, 0, 0, 0), (IDX | 1, 0, BOLD, 0, 0), (0, RGB | 0x102030, 0, 0, 2),
              (IDX | 7, IDX | 4, 0x7ff, RGB | 1, 1), (1, 2, 3, 4, 0)]
    LINKS = ["", "https://example.org/a", "file:///tmp/x y"]

    def rows(self, rng, n):
        glyph_rows = []
        for _ in range(n):
            g = []
            st = []
            for _ in range(rng.randrange(0, 30)):
                c = rng.choice(["a", "b", " ", "é", "漢", "é", "\U0001F600"])
                sid = rng.choice((0, 0, 0, 1, 2, 3, 4))
                g.append(c)
                st.append(sid)
                if c in ("漢", "\U0001F600"):
                    g.append("")
                    st.append(sid)
            glyph_rows.append(vtmod.compact_row([g, vtmod.array(vtmod.TC, st), 0]))
        return glyph_rows

    def test_round_trip_raw_and_compressed(self):
        rng = random.Random(11)
        for _ in range(60):
            rows = self.rows(rng, rng.randrange(1, 40))
            first = rng.randrange(1 << 40)
            raw = vh.pack_block(first, [t for t, _ in rows], [r for _, r in rows],
                                self.STYLES, self.LINKS)
            self.assertEqual(raw[:4], vh.RAW)
            for data in (raw, vh.compress_block(raw)):
                got_first, got_rows, styles, links = vh.decode_block(data)
                self.assertEqual(got_first, first)
                self.assertEqual(vh.block_info(data), (first, len(rows)))
                self.assertEqual(styles[0], (0, 0, 0, 0, 0))
                self.assertEqual(len(got_rows), len(rows))
                for (t0, r0), (t1, r1) in zip(rows, got_rows):
                    self.assertEqual(t1, t0)
                    a = vtmod.expand_row(t0, r0, 0)
                    b = vtmod.expand_row(t1, r1, 0)
                    self.assertEqual(b[0], a[0])
                    want = [self.STYLES[i][:4] + (self.LINKS[self.STYLES[i][4]],) for i in a[1]]
                    got = [styles[i][:4] + (links[styles[i][4]],) for i in b[1]]
                    self.assertEqual(got, want)
            self.assertEqual(vh.compress_block(vh.compress_block(raw))[:4], vh.ZIP)

    def test_a_block_holds_only_the_styles_it_uses(self):
        rows = [("abc", vtmod.runs_of(vtmod.array(vtmod.TC, [3, 3, 0])))]
        raw = vh.pack_block(5, ["abc"], [rows[0][1]], self.STYLES, self.LINKS)
        _f, _rows, styles, links = vh.decode_block(raw)
        self.assertEqual(styles, [(0, 0, 0, 0, 0), (IDX | 7, IDX | 4, 0x7ff, RGB | 1, 1)])
        self.assertEqual(links, ["", "https://example.org/a"])

    def test_plain_rows_take_the_short_way(self):
        raw = vh.pack_block(0, ["one", "", "three"], [b"", b"", b""], self.STYLES, self.LINKS)
        self.assertEqual(vh.decode_block(raw), (0, [("one", b""), ("", b""), ("three", b"")],
                                                [(0, 0, 0, 0, 0)], [""]))

    def test_damaged_blocks_raise_value_error_only(self):
        rng = random.Random(3)
        rows = self.rows(rng, 12)
        raw = vh.pack_block(9, [t for t, _ in rows], [r for _, r in rows],
                            self.STYLES, self.LINKS)
        packed = vh.compress_block(raw)
        for data in (raw, packed):
            for cut in range(len(data)):
                with self.assertRaises(ValueError):
                    vh.decode_block(data[:cut])
            for _ in range(300):
                bad = bytearray(data)
                for _ in range(rng.randrange(1, 4)):
                    bad[rng.randrange(len(bad))] = rng.randrange(256)
                try:
                    vh.decode_block(bytes(bad))
                except ValueError:
                    pass
        for junk in (b"", b"CVB1", b"CVZ1", b"CVZ1" + b"\0" * 40, b"x" * 100,
                     vh.ZIP + zlib.compress(b"CVB1" + b"\xff" * 60)):
            with self.assertRaises(ValueError):
                vh.decode_block(junk)

    def test_block_size(self):
        texts = text_lines(5000)
        k, data = vh.make_block(0, texts, [b""] * 5000, [(0, 0, 0, 0, 0)], [""], 5000)
        self.assertLessEqual(len(data), 65536)
        self.assertGreater(len(data), 50000)
        self.assertEqual(vh.block_info(data), (0, k))
        wide = ["漢" * 150] * 400
        k, data = vh.make_block(0, wide, [b""] * 400, [(0, 0, 0, 0, 0)], [""], 400)
        self.assertLessEqual(len(data), 65536)
        k, data = vh.make_block(0, ["x" * 100000], [b""], [(0, 0, 0, 0, 0)], [""], 1)
        self.assertEqual(k, 1)                  # one row longer than a block


class TestTiers(unittest.TestCase):
    def feed_lines(self, v, lines, chunk=64000):
        data = ("\r\n".join(lines) + "\r\n").encode()
        for i in range(0, len(data), chunk):
            v.feed(data[i:i + chunk])

    def test_every_line_by_its_number_in_every_tier(self):
        lines = text_lines(6000)
        v = Vt(200, 10, history_limit=100000, warm_rows=500)
        self.feed_lines(v, lines)
        self.assertEqual(v.top, 6000 - 9)
        st = v.history_stats()
        self.assertGreater(st["blocks"], 0)
        self.assertEqual(st["warm_rows"] + st["cold_rows"], v.top)
        for when in ("raw", "settled"):
            self.assertEqual(v.history_first, 0)
            self.assertEqual(v.history_text(), lines[:v.top])
            rng = random.Random(1)
            for _ in range(200):
                a = rng.randrange(-5, v.top + 5)
                n = rng.randrange(0, 300)
                self.assertEqual(v.history_text(a, n), lines[max(a, 0):min(max(a + n, 0), v.top)])
            got = []
            at = 0
            for first, texts in v.history_chunks():
                self.assertEqual(first, at)
                at += len(texts)
                got += texts
            self.assertEqual(got, lines[:v.top])
            settle(v)
        st = v.history_stats()
        self.assertEqual(st["raw_blocks"], 0)
        self.assertLessEqual(st["warm_rows"], 500 + v._hslack)

    def test_feed_does_not_compress_but_housekeep_does(self):
        v = Vt(200, 10, history_limit=100000, warm_rows=100)
        self.feed_lines(v, text_lines(3000))
        st = v.history_stats()
        self.assertEqual(st["raw_blocks"], st["blocks"])
        self.assertTrue(all(b[2][:4] == vh.RAW for b in v._cold))
        raw_bytes = st["cold_bytes"]
        self.assertGreater(settle(v), 0)
        st = v.history_stats()
        self.assertTrue(all(b[2][:4] == vh.ZIP for b in v._cold))
        self.assertLess(st["cold_bytes"], raw_bytes)
        self.assertFalse(v.housekeep())

    def test_styles_wide_cells_and_links_come_back_from_cold(self):
        v = Vt(40, 4, history_limit=100000, warm_rows=10)
        for i in range(400):
            v.feed(("\x1b[1;3%dm%03d\x1b[0m plain \x1b[48;2;1;2;%dm漢字\x1b[0m é\r\n"
                    % (i % 8, i, i % 256)).encode())
        settle(v)
        self.assertGreater(v.history_stats()["cold_rows"], 300)
        before = len(v.styles)
        rows = v.history_rows(0, 400)
        self.assertEqual(len(rows), v.top)
        for i, row in enumerate(rows):
            self.assertEqual("".join(row[0]).rstrip(), "%03d plain 漢字 é" % i)
            self.assertEqual(row[0][10:14], ["漢", "", "字", ""])
            st = styled(row, v.styles)
            self.assertEqual(st[0], (IDX | i % 8, 0, BOLD, 0, 0))
            self.assertEqual(st[3], (0, 0, 0, 0, 0))
            self.assertEqual(st[10], (0, RGB | 0x010200 | i % 256, 0, 0, 0))
            self.assertGreaterEqual(len(row[0]), 40)
            self.assertEqual(len(row[0]), len(row[1]))
        self.assertGreaterEqual(len(v.styles), before)

    def test_lines_spans_history_and_screen(self):
        v = Vt(20, 4, history_limit=1000, warm_rows=4)
        self.feed_lines(v, ["line %d" % i for i in range(60)])
        settle(v)
        first, rows = v.lines(v.top - 3, 6)
        self.assertEqual(first, v.top - 3)
        self.assertEqual(["".join(r[0]).rstrip() for r in rows],
                         ["line %d" % i for i in range(v.top - 3, v.top + 3)])
        # (the Python emulator hands out its own row, the Rust one a copy)
        self.assertEqual(rows[3], v._main[0])
        if type(v) is PyVt:
            self.assertIs(rows[3], v._main[0])
        first, rows = v.lines(-10, 12)
        self.assertEqual((first, len(rows)), (0, 2))
        first, rows = v.lines(v.top + 2, 50)
        self.assertEqual((first, len(rows)), (v.top + 2, 2))
        first, rows = v.lines(0, 10 ** 6)
        self.assertEqual(len(rows), v.top + 4)

    def test_a_cold_block_decodes_with_no_pane_state(self):
        v = Vt(30, 4, history_limit=100000, warm_rows=0)
        for i in range(300):
            v.feed(("\x1b[38;5;%dmcolour %d\x1b[0m\r\n" % (i % 200, i)).encode())
        settle(v)
        blocks = [bytes(b[2]) for b in v._cold]
        want = v.history_text()
        v.feed(b"\x1bc\x1b[3J")
        del v
        got = []
        at = 0
        for data in blocks:
            first, rows, styles, links = vh.decode_block(data)
            self.assertEqual(first, at)
            at += len(rows)
            for t, r in rows:
                row = vtmod.expand_row(t, r, 0)
                n = len(got)
                got.append(vtmod.plain_text(t))
                if n < 300 and row[0]:
                    self.assertEqual(styles[row[1][0]], (IDX | n % 200, 0, 0, 0, 0))
        self.assertEqual(got, want[:len(got)])
        self.assertGreater(len(got), 250)

    def test_blocks_survive_a_style_table_compaction(self):
        v = Vt(30, 4, history_limit=100000, warm_rows=0)
        for i in range(200):
            v.feed(("\x1b[38;5;%dmcolour %d\x1b[0m\r\n" % (i % 200, i)).encode())
        settle(v)
        want = v._hist_dump()
        epoch = v.epoch
        for n in range(vtmod.STYLE_LIMIT + 10):
            v.feed(b"\x1b[38;2;7;%d;%dm" % (n >> 8, n & 255))
        v.feed(b"\x1b[0m")
        self.assertGreater(v.epoch, epoch)
        self.assertLess(len(v.styles), 300)
        self.assertEqual(v._hist_dump(), want)
        rows = v.history_rows(5, 1)
        self.assertEqual(styled(rows[0], v.styles)[0], (IDX | 5, 0, 0, 0, 0))

    def test_ed3_clears_every_tier(self):
        v = Vt(200, 4, history_limit=100000, warm_rows=10)
        self.feed_lines(v, text_lines(500))
        settle(v)
        v.feed(b"\x1b[3J")
        st = v.history_stats()
        self.assertEqual((st["warm_rows"], st["cold_rows"], st["cold_bytes"], st["blocks"]),
                         (0, 0, 0, 0))
        self.assertEqual(v.history_first, v.top)
        self.assertEqual(v.history_text(), [])
        self.feed_lines(v, ["after"])
        self.assertEqual(v.history_text(), [text_lines(500)[-3]])

    def test_grow_pulls_back_warm_rows_only(self):
        v = Vt(20, 4, history_limit=1000, warm_rows=2)
        self.feed_lines(v, ["line %d" % i for i in range(200)])
        settle(v)
        warm = v.history_stats()["warm_rows"]
        top = v.top
        v.resize(20, 4 + warm + 50)
        self.assertEqual(v.top, top - warm)
        self.assertEqual(v.history_stats()["warm_rows"], 0)
        self.assertEqual(v.text()[0].rstrip(), "line %d" % (top - warm))
        self.assertEqual(v.history_text()[-1], "line %d" % (top - warm - 1))


class TestLimits(unittest.TestCase):
    def test_row_limit_is_exact(self):
        v = Vt(20, 3, history_limit=1000, warm_rows=50)
        for i in range(5000):
            v.feed(b"line %d\r\n" % i)
            if i % 611 == 0:
                self.assertEqual(v.top - v.history_first, min(v.top, 1000))
        self.assertEqual(v.history_first, v.top - 1000)
        text = v.history_text()
        self.assertEqual(len(text), 1000)
        self.assertEqual(text[0], "line %d" % (v.top - 1000))
        self.assertEqual(text[-1], "line %d" % (v.top - 1))
        self.assertEqual(v.history_text(0, 10 ** 6), text)
        st = v.history_stats()
        self.assertLess(st["warm_rows"] + st["cold_rows"], 1000 + 2 * vh.BLOCK_ROWS)

    def test_memory_stays_flat_in_a_flood(self):
        v = Vt(200, 60, history_limit=10000)
        lines = text_lines(4700)
        data = ("\r\n".join(lines) + "\r\n").encode()
        peak = 0
        for _ in range(12):
            for i in range(0, len(data), 65536):
                v.feed(data[i:i + 65536])
                st = v.history_stats()
                peak = max(peak, st["warm_bytes"] + st["cold_bytes"])
        self.assertEqual(v.top, 12 * 4700 - 59)
        self.assertEqual(v.top - v.history_first, 10000)
        self.assertLess(peak, 3 << 20)

    def test_byte_budget_compresses_then_drops(self):
        v = Vt(200, 10, history_limit=10 ** 6, history_bytes=200000, warm_rows=100)
        lines = text_lines(20000)
        TestTiers.feed_lines(self, v, lines)
        st = v.history_stats()
        self.assertLessEqual(st["cold_bytes"], 200000)
        self.assertGreater(v.history_first, 0)
        self.assertLess(st["raw_blocks"], st["blocks"])
        first = v.history_first
        self.assertEqual(v.history_text(), lines[first:v.top])

    def test_spill_hook_gets_what_leaves_in_order(self):
        got = []
        v = Vt(200, 10, history_limit=3000, warm_rows=100,
               on_spill=lambda first, n, data: got.append((first, n, data)))
        lines = text_lines(20000)
        TestTiers.feed_lines(self, v, lines)
        self.assertGreater(len(got), 5)
        at = 0
        for first, n, data in got:
            self.assertEqual(first, at)
            self.assertEqual(data[:4], vh.ZIP)
            f, rows, _styles, _links = vh.decode_block(data)
            self.assertEqual((f, len(rows)), (first, n))
            self.assertEqual([t for t, _ in rows], lines[first:first + n])
            self.assertLessEqual(len(zlib.decompress(data[4:])), 65536)
            at += n
        # nothing is lost between the hook and the memory
        self.assertEqual(v._cold[0][0] if v._cold else v._hfirst, at)
        self.assertEqual(v.history_first, v.top - 3000)
        self.assertEqual(v.history_text(), lines[v.top - 3000:v.top])

    def test_spill_with_a_byte_budget(self):
        got = []
        v = Vt(200, 10, history_limit=10 ** 6, history_bytes=100000, warm_rows=100,
               on_spill=lambda first, n, data: got.append((first, n)))
        TestTiers.feed_lines(self, v, text_lines(20000))
        self.assertGreater(len(got), 3)
        self.assertEqual(got[0][0], 0)
        self.assertEqual(sum(n for _, n in got), v.history_first)
        self.assertLessEqual(v.history_stats()["cold_bytes"], 100000)

    def test_a_failing_spill_hook_does_not_stop_the_pane(self):
        def boom(first, n, data):
            raise OSError("disk full")
        v = Vt(200, 10, history_limit=500, warm_rows=20, on_spill=boom)
        TestTiers.feed_lines(self, v, text_lines(5000))
        self.assertGreater(v.spill_errors, 0)
        self.assertEqual(len(v.history_text()), 500)

    def test_limits_of_a_living_pane(self):
        v = Vt(200, 10, history_limit=5000, warm_rows=100)
        lines = text_lines(4000)
        TestTiers.feed_lines(self, v, lines)
        self.assertEqual(v.history_first, 0)
        v.set_history(history_limit=300)
        self.assertEqual(v.history_first, v.top - 300)
        self.assertEqual(v.history_text(), lines[v.top - 300:v.top])
        self.assertLess(v.history_stats()["warm_rows"] + v.history_stats()["cold_rows"],
                        300 + 2 * vh.BLOCK_ROWS)
        v.set_history(history_limit=10 ** 6, history_bytes=0, warm_rows=10)
        TestTiers.feed_lines(self, v, lines)
        self.assertEqual(v.history_stats()["cold_bytes"], 0)
        self.assertLessEqual(v.history_stats()["warm_rows"], 40 + v._hslack)

    def test_no_history_keeps_nothing(self):
        v = Vt(200, 10, history_limit=0)
        TestTiers.feed_lines(self, v, text_lines(5000))
        st = v.history_stats()
        self.assertEqual((st["cold_rows"], st["cold_bytes"]), (0, 0))
        self.assertLess(st["warm_rows"], 200)
        self.assertEqual(v.history_text(), [])
        self.assertFalse(v.housekeep())

    def test_10000_lines_of_200_columns_under_1_5_mb(self):
        v = Vt(200, 60, history_limit=10000)
        lines = text_lines(10059)
        TestTiers.feed_lines(self, v, lines)
        self.assertEqual(v.top - v.history_first, 10000)
        before = v.history_stats()
        settle(v)
        st = v.history_stats()
        total = st["warm_bytes"] + st["cold_bytes"]
        self.assertLessEqual(total, 1500000)
        self.assertLessEqual(before["warm_bytes"] + before["cold_bytes"], 1500000)
        self.assertEqual(v.history_text(), lines[:10000])
        self.assertLessEqual(st["warm_rows"], 2000 + v._hslack)


if __name__ == "__main__":
    unittest.main()
