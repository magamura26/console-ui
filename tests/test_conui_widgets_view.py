"""
U9.1 / U9.2 (conmux plan): byte sources, the sparse line index, the chunked
search (``console_ui/bytesource.py``) and ``FileViewer``
(``console_ui/widgets_view.py``).

Checked: the line-break rule agrees forwards and backwards (fuzzed, with and
without UTF-8), reads stay bounded on a 10 GB source (open, end, 50 %), every
encoding, invalid UTF-8 keeps every byte's column, wrap and sideways
scrolling, tabs, wide glyphs, the status line, hex mode, search (text, hex,
regex, ignore case, backwards, across chunk boundaries, through pending
blocks) with cancel, go to line / offset / percent, follow mode for a
pushing source and for a local file, the pending-block path of the remote
source, a local file that shrinks or vanishes while shown, and that the
byte-source module imports no UI.
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.bytesource import (PENDING, BlockSource, ByteSource, BytesSource,  # noqa: E402
                                   LineIndex, LineSeek, LocalSource, PageCache,
                                   Searcher)
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_view import (FileViewer, layout_line, parse_hex,  # noqa: E402
                                     wrap_bounds)

COLS, ROWS = 64, 16
VX, VY, VW, VH = 2, 1, 58, 12        # text area: VX+1.., VW-2 wide, VH-3 rows
IW, VIS = VW - 2, VH - 3


class SynthSource(ByteSource):
    """``size`` bytes of a repeating pattern, generated on read; counts
    what was read."""

    def __init__(self, size, pattern=b"0123456789abcdef" * 4 + b"\n"):
        self._size = size
        self.pat = pattern
        self.bytes_read = 0
        self.reads = 0

    def read(self, off, n):
        end = min(off + n, self._size)
        if off < 0 or off >= end:
            return b""
        L = len(self.pat)
        k = off % L
        d = (self.pat * ((end - off + k) // L + 2))[k:k + end - off]
        self.bytes_read += len(d)
        self.reads += 1
        return d


def _app(view):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.add(view)
    app._focus_widget(view)
    return app


def _view(data=b"", **kw):
    src = data if isinstance(data, ByteSource) else BytesSource(data)
    return FileViewer(VX, VY, VW, VH, source=src, **kw)


def _draw(view, cols=COLS, rows=ROWS):
    scr = Screen(cols, rows)
    view.draw(scr, 0, None, True)
    return scr


def _row(scr, r, cells=False):
    """Text row ``r`` of the view's text area (as cells when ``cells``)."""
    i = (VY + 1 + r) * scr.cols + VX + 1
    c = scr.ch[i:i + IW]
    return c if cells else "".join(c)


def _status(scr):
    i = (VY + 1 + VIS) * scr.cols + VX + 1
    return "".join(scr.ch[i:i + IW])


def _cell(scr, r, col):
    i = (VY + 1 + r) * scr.cols + VX + 1 + col
    return scr.ch[i], scr.fg[i], scr.bg[i]


def _frame_row(frame, r):
    i = (VY + 1 + r) * frame.cols + VX + 1
    return "".join(frame.ch[i:i + IW])


def _lines_forward(idx):
    """Every (start, content_end, next, newline) from 0 by next_start."""
    out = []
    s = 0
    size = idx.reader.source.size
    while s < size:
        ce, ns, nl = idx.next_start(s)
        assert ns > s, (s, ns)
        out.append((s, ce, ns, nl))
        s = ns
    return out


def setUpModule():
    i18n.set("en")


# ---------------------------------------------------------------------------
# Line breaks and the index
# ---------------------------------------------------------------------------
class LineBreakTests(unittest.TestCase):
    def _check(self, data, utf8, line_max=64):
        idx = LineIndex(PageCache(BytesSource(data), page=32, pages=8), utf8=utf8,
                        line_max=line_max)
        lines = _lines_forward(idx)
        starts = [s for s, _ce, _ns, _nl in lines]
        # backwards agrees: every offset maps to the start of its line
        j = 0
        for p in range(len(data)):
            while j + 1 < len(starts) and starts[j + 1] <= p:
                j += 1
            self.assertEqual(idx.start_of(p), starts[j], "offset %d" % p)
        # no piece longer than 2 * line_max (+3 for UTF-8), newlines exact
        for s, ce, ns, nl in lines:
            self.assertLessEqual(ns - s, 2 * line_max + 4)
            if nl:
                self.assertEqual(data[ns - 1:ns], b"\n")
                self.assertNotIn(b"\n", data[s:ns - 1])
            else:
                self.assertNotIn(b"\n", data[s:ns])
        # a cut is a multiple of line_max (moved by at most 3 for UTF-8)
        # with line_max bytes free of newlines before it, so a line shorter
        # than line_max is never cut
        for s, ce, ns, nl in lines:
            if not nl and ns < len(data):
                q = ns - ns % line_max
                self.assertLessEqual(ns - q, 3 if utf8 else 0)
                self.assertNotIn(b"\n", data[q - line_max:q])
        return lines

    def test_fuzz_forward_and_backward_agree(self):
        rnd = random.Random(9)
        for _ in range(40):
            parts = []
            for _k in range(rnd.randrange(1, 12)):
                n = rnd.choice((0, 1, 5, 30, 63, 64, 65, 127, 128, 200, 400))
                parts.append(bytes(rnd.choice(b"ab\xc3\xa9\xe4\xb8\xad ") for _ in range(n)))
            data = b"\n".join(parts)
            if rnd.random() < 0.5:
                data += b"\n"
            self._check(data, utf8=False)
            self._check(data, utf8=True)

    def test_utf8_forced_breaks_land_on_a_character(self):
        data = "\u4e2d".encode("utf-8") * 200        # 600 bytes, no newline
        lines = self._check(data, utf8=True)
        for s, _ce, _ns, _nl in lines:
            self.assertEqual(s % 3, 0)
        self.assertGreater(len(lines), 2)

    def test_crlf_is_not_content(self):
        idx = LineIndex(PageCache(BytesSource(b"ab\r\ncd\r\n")))
        self.assertEqual(idx.next_start(0), (2, 4, True))
        self.assertEqual(idx.next_start(4), (6, 8, True))

    def test_a_10gb_file_without_newlines_reads_a_few_pages(self):
        src = SynthSource(10 * 1024 ** 3, b"\0")
        idx = LineIndex(PageCache(src))
        mid = 5 * 1024 ** 3 + 12345
        s = idx.start_of(mid)
        self.assertEqual(s % 8192, 0)
        self.assertEqual(idx.next_start(s)[1], s + 8192)
        self.assertEqual(idx.last_start() % 8192, 0)
        self.assertLess(src.bytes_read, 128 * 1024)

    def test_line_numbers_from_sparse_checkpoints(self):
        data = b"".join(b"line %d\n" % i for i in range(1, 20001))
        src = BytesSource(data)
        idx = LineIndex(PageCache(src))
        self.assertEqual(idx.number_at(0), 1)
        self.assertIsNone(idx.number_at(len(data) - 3))         # too far to count
        job = LineSeek(idx, 15000)
        while not job.step(0.01):
            pass
        self.assertEqual(data[job.found:job.found + 11], b"line 15000\n")
        # the scan left checkpoints: counting near them is allowed now
        self.assertEqual(idx.number_at(job.found + 2), 15000)
        job = LineSeek(idx, 99999)
        while not job.step(0.01):
            pass
        self.assertTrue(job.beyond)
        self.assertEqual(data[job.found:], b"line 20000\n")
        job = LineSeek(idx, 1)
        self.assertTrue(job.done)
        self.assertEqual(job.found, 0)


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
class BlockSourceTests(unittest.TestCase):
    def _src(self, data, sync=False, **kw):
        asked = []

        def fetch(off, n):
            asked.append((off, n))
            return data[off:off + n] if sync else None
        src = BlockSource(fetch, len(data), **kw)
        return src, asked

    def test_a_missing_block_is_pending_until_delivered(self):
        data = bytes(range(256)) * 1024             # 256 KiB
        src, asked = self._src(data, block_size=4096)
        seen = []
        src.subscribe(lambda s, what: seen.append(what))
        self.assertIs(src.read(5000, 10), PENDING)
        self.assertEqual(asked, [(4096, 4096)])
        self.assertIs(src.read(5000, 10), PENDING)  # asked once
        self.assertEqual(len(asked), 1)
        src.deliver(4096, data[4096:8192])
        self.assertEqual(seen, ["data"])
        self.assertEqual(src.read(5000, 10), data[5000:5010])
        # a read across two blocks asks for both
        self.assertIs(src.read(8190, 10000), PENDING)
        self.assertEqual(sorted(asked[1:]), [(8192, 4096), (12288, 4096), (16384, 4096)])

    def test_a_fetch_that_answers_at_once(self):
        data = os.urandom(10000)
        src, asked = self._src(data, sync=True, block_size=1024)
        self.assertEqual(src.read(1000, 3000), data[1000:4000])
        self.assertEqual(src.bytes_fetched, 4096)

    def test_lru_keeps_cache_blocks(self):
        data = os.urandom(1 << 20)
        src, _asked = self._src(data, sync=True, block_size=65536, cache_blocks=4)
        for b in range(0, 1 << 20, 65536):
            src.read(b, 1)
        self.assertEqual(len(src.cached()), 4)
        self.assertEqual(src.cached()[-1], (1 << 20) - 65536)

    def test_growth_drops_the_partial_last_block(self):
        data = bytearray(b"a" * 5000)
        src, asked = self._src(data, sync=False, block_size=4096)
        src.read(4096, 10)
        src.deliver(4096, bytes(data[4096:5000]))
        self.assertEqual(src.read(4990, 100), b"a" * 10)
        data += b"b" * 3000
        src.set_size(len(data))
        self.assertIs(src.read(4990, 100), PENDING)
        self.assertEqual(asked[-1], (4096, 3904))
        src.deliver(4096, bytes(data[4096:8192]))
        self.assertEqual(src.read(4990, 20), b"a" * 10 + b"b" * 10)

    def test_fail_and_retry(self):
        data = b"x" * 9000
        src, asked = self._src(data, block_size=4096)
        src.read(0, 10)
        src.fail(0, "link down")
        self.assertEqual(src.error, ("fetch", "link down"))
        self.assertIs(src.read(0, 10), PENDING)
        self.assertEqual(len(asked), 1)             # not asked again
        src.retry()
        self.assertIsNone(src.error)
        src.read(0, 10)
        self.assertEqual(len(asked), 2)


class LocalSourceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="u9view")
        self.path = os.path.join(self.dir, "f.txt")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, data, mode="wb"):
        with open(self.path, mode) as f:
            f.write(data)

    def test_mmap_and_pread_read_the_same(self):
        data = os.urandom(300000)
        self._write(data)
        for use in (True, False):
            src = LocalSource(self.path, use_mmap=use)
            try:
                self.assertEqual(src.size, len(data))
                self.assertEqual(src.read(0, 10), data[:10])
                self.assertEqual(src.read(70000, 100000), data[70000:170000])
                self.assertEqual(src.read(299990, 100), data[299990:])
                self.assertEqual(src.read(400000, 10), b"")
            finally:
                src.close()

    def test_empty_file_and_growth(self):
        self._write(b"")
        src = LocalSource(self.path)
        try:
            self.assertEqual(src.read(0, 10), b"")
            seen = []
            src.subscribe(lambda s, what: seen.append(what))
            self._write(b"hello\n", "ab")
            self.assertTrue(src.refresh())
            self.assertEqual(seen, ["size"])
            self.assertEqual(src.read(0, 100), b"hello\n")
            self._write(b"more\n", "ab")
            self.assertEqual(src.read(0, 100), b"hello\nmore\n")   # a read sees it too
        finally:
            src.close()

    def test_shrink_and_removal_are_reported_not_raised(self):
        self._write(b"x" * 100000)
        src = LocalSource(self.path)
        try:
            self.assertEqual(len(src.read(0, 100000)), 100000)
            with open(self.path, "r+b") as f:
                f.truncate(1000)
            self.assertEqual(len(src.read(0, 100000)), 1000)
            self.assertEqual(src.size, 1000)
            os.remove(self.path)
            self.assertTrue(src.refresh())
            self.assertEqual(src.error, ("removed", None))
            self.assertEqual(src.read(0, 10), b"x" * 10)   # still readable
        finally:
            src.close()

    def test_a_directory_is_refused(self):
        with self.assertRaises(OSError):
            LocalSource(self.dir)


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
class LayoutTests(unittest.TestCase):
    def test_tabs_expand_to_stops(self):
        lay = layout_line(b"a\tbc\td", 0, tab_size=4)
        self.assertEqual("".join(lay.cells), "a   bc  d")
        self.assertEqual(lay.off(4), 2)             # "b"
        self.assertEqual(lay.off(2), 1)             # inside the first tab

    def test_wide_glyphs_take_two_columns_and_never_split(self):
        lay = layout_line("a\u4e2d\u6587b".encode("utf-8"), 100)
        self.assertEqual(lay.cells, ["a", "\u4e2d", "", "\u6587", "", "b"])
        self.assertEqual([lay.off(c) for c in range(6)], [100, 101, 101, 104, 104, 107])
        self.assertEqual(wrap_bounds(lay.cells, 2), [(0, 1), (1, 3), (3, 5), (5, 6)])
        self.assertEqual(wrap_bounds(lay.cells, 3), [(0, 3), (3, 6)])

    def test_invalid_utf8_one_glyph_per_byte(self):
        lay = layout_line(b"a\xff\xe4\xb8z\xc3\xa9", 0)
        self.assertEqual(lay.cells, ["a", "\ufffd", "\ufffd", "\ufffd", "z", "\u00e9"])
        self.assertEqual([lay.off(c) for c in range(6)], [0, 1, 2, 3, 4, 5])
        self.assertEqual(lay.role(1), "warning")
        self.assertEqual(lay.role(4), "text")

    def test_each_encoding(self):
        raw = bytes([0x41, 0xE9, 0x8A, 0x01, 0x7F, 0xB0])
        self.assertEqual("".join(layout_line(raw, 0, "latin-1").cells),
                         "A\u00e9\ufffd\u2401\u2421\u00b0")
        self.assertEqual("".join(layout_line(raw, 0, "cp1250").cells),
                         "A\u00e9\u0160\u2401\u2421\u00b0")
        self.assertEqual("".join(layout_line(raw, 0, "cp437").cells),
                         "A\u0398\u00e8\u263a\u2302\u2591")
        self.assertEqual("".join(layout_line(raw, 0, "utf-8").cells),
                         "A\ufffd\ufffd\u2401\u2421\ufffd")
        # cp1250 has unassigned bytes: one glyph each, positions kept
        lay = layout_line(b"\x81x\x98", 0, "cp1250")
        self.assertEqual(lay.cells, ["\ufffd", "x", "\ufffd"])
        self.assertEqual(lay.role(0), "warning")

    def test_controls_are_pictures_and_dim(self):
        lay = layout_line(b"a\x00\x1b[31mb", 0)
        self.assertEqual("".join(lay.cells), "a\u2400\u241b[31mb")
        self.assertEqual(lay.role(1), "textDim")

    def test_combining_marks_and_an_orphan_mark(self):
        lay = layout_line("e\u0301x".encode("utf-8"), 0)
        self.assertEqual(lay.cells, ["e\u0301", "x"])
        self.assertEqual(lay.off(1), 3)
        lay = layout_line("\u0301x".encode("utf-8"), 0)
        self.assertEqual(lay.cells, ["\u25cc\u0301", "x"])

    def test_max_cols_stops_early(self):
        lay = layout_line(b"x" * 1000, 0, max_cols=10)
        self.assertEqual(len(lay.cells), 10)
        self.assertFalse(lay.complete)

    def test_parse_hex(self):
        self.assertEqual(parse_hex("de ad BE EF"), b"\xde\xad\xbe\xef")
        self.assertEqual(parse_hex("0x0a,0x0d"), b"\n\r")
        for bad in ("abc", "zz", ""):
            with self.assertRaises(ValueError):
                parse_hex(bad)


# ---------------------------------------------------------------------------
# The viewer drawn on a Screen (no loop)
# ---------------------------------------------------------------------------
class ViewerDrawTests(unittest.TestCase):
    def test_lines_wrap_and_unwrap(self):
        data = b"short\n" + b"0123456789" * 6 + b"\nend\n"
        v = _view(data)
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "short")
        self.assertEqual(_row(scr, 1), ("0123456789" * 6)[:IW])
        self.assertEqual(_row(scr, 2).rstrip(), ("0123456789" * 6)[IW:])
        self.assertEqual(_row(scr, 3).rstrip(), "end")
        v.set_wrap(False)
        scr = _draw(v)
        self.assertEqual(_row(scr, 1), ("0123456789" * 6)[:IW])
        self.assertEqual(_row(scr, 2).rstrip(), "end")
        v.on_key("RIGHT", None)
        scr = _draw(v)
        self.assertEqual(_row(scr, 1).rstrip(), ("0123456789" * 6)[8:8 + IW])

    def test_scrolling_rows_lines_and_line_numbers(self):
        data = b"".join(b"line %02d\n" % i for i in range(1, 41))
        v = _view(data)
        v.on_key("DOWN", None)
        self.assertEqual(v.top_line, 2)
        v.on_key("PGDN", None)
        self.assertEqual(v.top_line, 2 + VIS)
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "line %02d" % (2 + VIS))
        self.assertIn("line %d" % (2 + VIS), _status(scr))
        v.on_key("END", None)
        scr = _draw(v)
        self.assertEqual(_row(scr, VIS - 1).rstrip(), "line 40")
        self.assertEqual(v.top_line, 41 - VIS)
        self.assertIn("100%", _status(scr))
        v.on_key("DOWN", None)                      # never past the last screen
        self.assertEqual(v.top_line, 41 - VIS)
        v.on_key("UP", None)
        self.assertEqual(v.top_line, 40 - VIS)
        v.on_key("HOME", None)
        self.assertEqual((v.top, v.top_line), (0, 1))

    def test_wrapped_scroll_moves_by_rows(self):
        data = b"a" * (IW * 3) + b"\nnext\n" + b"x\n" * 30
        v = _view(data)
        v.scroll(1)
        self.assertEqual((v.top, v.top_row), (0, 1))
        v.scroll(2)
        self.assertEqual((v.top, v.top_row), (IW * 3 + 1, 0))
        self.assertEqual(v.top_line, 2)
        v.scroll(-1)
        self.assertEqual((v.top, v.top_row), (0, 2))
        self.assertEqual(v.top_line, 1)

    def test_tabs_and_wide_glyphs_on_screen(self):
        data = "a\tb\n\u4e2d\u6587x\n".encode("utf-8")
        v = _view(data, tab_size=4)
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "a   b")
        cells = _row(scr, 1, cells=True)
        self.assertEqual(cells[:5], ["\u4e2d", "", "\u6587", "", "x"])

    def test_a_wide_glyph_at_the_wrap_edge_moves_down(self):
        data = ("x" * (IW - 1) + "\u4e2d").encode("utf-8")
        v = _view(data)
        scr = _draw(v)
        self.assertEqual(_row(scr, 0), "x" * (IW - 1) + " ")
        self.assertEqual(_row(scr, 1, cells=True)[:2], ["\u4e2d", ""])

    def test_invalid_utf8_keeps_columns_and_match_position(self):
        data = b"ab\xff\xfecd\n"
        v = _view(data)
        v.match = (4, 6)                            # "cd"
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "ab\ufffd\ufffdcd")
        self.assertEqual(_cell(scr, 0, 2)[1], "warning")
        self.assertEqual(_cell(scr, 0, 4)[1:], ("selFg", "selBg"))
        self.assertEqual(_cell(scr, 0, 3)[2], "winBg2")

    def test_every_encoding_on_screen_and_in_the_status(self):
        data = bytes([0x41, 0xE9, 0x8A, 0x0A])
        v = _view(data)
        want = {"utf-8": "A\ufffd\ufffd", "latin-1": "A\u00e9\ufffd",
                "cp1250": "A\u00e9\u0160", "cp437": "A\u0398\u00e8"}
        names = {"utf-8": "UTF-8", "latin-1": "Latin-1", "cp1250": "CP1250", "cp437": "CP437"}
        for enc in ("utf-8", "latin-1", "cp1250", "cp437"):
            scr = _draw(v)
            self.assertEqual(v.encoding, enc)
            self.assertEqual(_row(scr, 0).rstrip(), want[enc])
            self.assertIn(names[enc], _status(scr))
            v.on_key("e", None)
        self.assertEqual(v.encoding, "utf-8")

    def test_hex_mode(self):
        data = bytes(range(40))
        v = _view(data, hex=True)
        scr = _draw(v)
        n = v._per_row()
        self.assertEqual(n, 4 if IW < 8 + 3 + 4 * 8 else 8)
        self.assertTrue(_row(scr, 0).startswith("00000000  00 01 02 03"))
        self.assertIn("hex", _status(scr))
        v.match = (5, 7)
        scr = _draw(v)
        r = _row(scr, 0 if n > 5 else 1)
        col = r.index("05")
        self.assertEqual(_cell(scr, 0 if n > 5 else 1, col)[1:], ("selFg", "selBg"))
        # the text column shows printable bytes, "." for the rest
        v2 = _view(b"AB\x00\xff", hex=True)
        self.assertIn("AB..", _row(_draw(v2), 0))
        # hex keeps the position across the toggle
        v3 = _view(b"".join(b"%04d\n" % i for i in range(500)))
        v3.goto_offset(1000)
        v3.set_hex(True)
        self.assertEqual(v3.top, 1000 - 1000 % v3._per_row())
        v3.set_hex(False)
        self.assertEqual(v3.top, 1000)

    def test_hex_scrolls_and_ends(self):
        v = _view(bytes(1000), hex=True)
        n = v._per_row()
        v.on_key("END", None)
        self.assertEqual(v.top, ((1000 + n - 1) // n - VIS) * n)
        v.on_key("DOWN", None)
        self.assertEqual(v.top, ((1000 + n - 1) // n - VIS) * n)
        v.on_key("HOME", None)
        v.on_key("PGDN", None)
        self.assertEqual(v.top, VIS * n)
        v.on_key("RIGHT", None)
        self.assertEqual(v.top, VIS * n + 1)

    def test_goto_offset_percent_and_text(self):
        data = b"".join(b"%05d\n" % i for i in range(10000))      # 6 bytes a line
        v = _view(data)
        v.goto_offset(6 * 500 + 3)
        self.assertEqual(v.top, 6 * 500)
        v.goto_percent(50)
        self.assertEqual(v.top, 30000)
        v.goto("0x60")
        self.assertEqual(v.top, 96)
        v.goto("@600")
        self.assertEqual(v.top, 600)
        v.goto("25%")
        self.assertEqual(v.top, 15000)
        self.assertFalse(v.goto("nowhere"))
        self.assertIn("nowhere", v.message)
        v.goto("1234")                              # no loop: runs to the end now
        self.assertEqual(data[v.top:v.top + 6], b"01233\n")
        self.assertEqual(v.top_line, 1234)

    def test_10gb_source_reads_little_on_open_end_and_50_percent(self):
        for pattern in (b"\0", b"some log line with words in it\n"):
            src = SynthSource(10 * 1024 ** 3, pattern)
            v = _view(src)
            scr = _draw(v)
            self.assertLess(src.bytes_read, 1 << 20, pattern)
            self.assertIn("UTF-8", _status(scr))
            before = src.bytes_read
            v.end()
            _draw(v)
            self.assertLess(src.bytes_read - before, 1 << 20)
            self.assertIn("100%", _status(_draw(v)))
            before = src.bytes_read
            v.goto_percent(50)
            _draw(v)
            self.assertLess(src.bytes_read - before, 1 << 20)
            v.set_wrap(False)
            before = src.bytes_read
            v.end()
            _draw(v)
            self.assertLess(src.bytes_read - before, 1 << 20)

    def test_status_line(self):
        v = _view(b"abc\n" * 100)
        scr = _draw(v)
        st = _status(scr)
        self.assertIn("0 / 400", st)
        self.assertIn("UTF-8", st)
        self.assertIn("line 1", st)
        self.assertIn("wrap", st)

    def test_empty_source_and_no_source(self):
        scr = _draw(_view(b""))
        self.assertIn("0 / 0", _status(scr))
        v = FileViewer(VX, VY, VW, VH)
        scr = _draw(v)
        v.on_key("DOWN", None)
        v.on_key("END", None)
        self.assertFalse(v.search("x"))

    def test_a_path_that_cannot_be_opened_is_a_message(self):
        v = FileViewer(VX, VY, VW, VH, path=os.path.join(REPO, "no-such-file.u9"))
        scr = _draw(v)
        self.assertIn("cannot open", _status(scr))


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
class SearcherTests(unittest.TestCase):
    def _run(self, job, budget=0.0):
        while not job.step(budget):
            self.assertFalse(job.waiting)
        return job.found

    def test_literal_across_every_chunk_boundary(self):
        data = bytearray(b"." * 300)
        needle = b"NEEDLE"
        for at in range(0, 300 - len(needle)):
            buf = bytearray(data)
            buf[at:at + len(needle)] = needle
            src = BytesSource(bytes(buf))
            for chunk in (7, 16, 64):
                got = self._run(Searcher(src, needle=needle, start=0, chunk=chunk))
                self.assertEqual(got, (at, at + len(needle)), (at, chunk))
                got = self._run(Searcher(src, needle=needle, start=300, backwards=True,
                                         chunk=chunk))
                self.assertEqual(got, (at, at + len(needle)), (at, chunk))

    def test_forward_and_backward_order(self):
        data = b"x foo y foo z foo"
        src = BytesSource(data)
        self.assertEqual(self._run(Searcher(src, needle=b"foo", start=0, chunk=4)), (2, 5))
        self.assertEqual(self._run(Searcher(src, needle=b"foo", start=3, chunk=4)), (8, 11))
        self.assertEqual(self._run(Searcher(src, needle=b"foo", start=14, backwards=True,
                                            chunk=4)), (8, 11))
        self.assertEqual(self._run(Searcher(src, needle=b"foo", start=8, backwards=True,
                                            chunk=4)), (2, 5))
        self.assertIsNone(self._run(Searcher(src, needle=b"foo", start=2, backwards=True)))
        self.assertIsNone(self._run(Searcher(src, needle=b"foo", start=15)))

    def test_regex_across_chunks_and_anchors(self):
        data = b"aaaa\nbb error 42 cc\nerrors\n" * 3
        src = BytesSource(data)
        rx = re.compile(rb"error \d+", re.MULTILINE)
        for chunk in (3, 8, 1 << 20):
            self.assertEqual(self._run(Searcher(src, regex=rx, start=0, chunk=chunk)),
                             (8, 16))
            self.assertEqual(self._run(Searcher(src, regex=rx, start=len(data),
                                                backwards=True, chunk=chunk)),
                             (8 + 54, 16 + 54))
        # ^ matches at line starts only, also where a chunk starts mid-line
        rx = re.compile(rb"^bb", re.MULTILINE)
        got = self._run(Searcher(src, regex=rx, start=6, chunk=1))
        self.assertEqual(got, (5 + 27, 7 + 27) if False else (32, 34))

    #: Patterns that need more steps than anybody waits for, each with a line.
    SLOW = """
import re, signal, time
from console_ui import bytesource
from console_ui.bytesource import BytesSource, Searcher
from console_ui.widgets_edit import EditorView
from console_ui.widgets_view import FileViewer
was = signal.getsignal(signal.SIGINT)
for pattern, line in (("(a+)+$", "a" * 60 + "b"), ("(a|a)*$", "a" * 60 + "b"),
                      ("a*a*a*a*a*a*c", "a" * 9000)):
    bytesource.REGEX_SECONDS = 0.3
    data = ("first\\n" + line + "\\nlast\\n").encode()
    for backwards in (False, True):
        job = Searcher(BytesSource(data), regex=re.compile(pattern.encode(), re.M),
                       start=len(data) if backwards else 0, backwards=backwards)
        while not job.step():
            pass
        print(job.error, job.found)
    for cls in (EditorView, FileViewer):
        view = cls(0, 0, 60, 10, source=BytesSource(data))
        view.search(pattern, mode="regex")
        print(view.message == "this pattern takes too long here: " + pattern, view.busy)
    view = EditorView(0, 0, 60, 10, source=BytesSource(data))
    view.replace_all("x|" + pattern, "y", mode="regex")
    print(view.message == "this pattern takes too long here: x|" + pattern, view.busy,
          view.buffer.read(0, view.size) == data, view.buffer.undo_depth)
    view.goto_offset(6)
    view.on_key("SHIFT_END", None)
    print(view.replace_next(pattern, "y", mode="regex"),
          view.message == "this pattern takes too long here: " + pattern,
          view.buffer.read(0, view.size) == data)
    view = FileViewer(0, 0, 60, 10, source=BytesSource(data))
    bytesource.REGEX_SECONDS = 60
    view.search("l.st", mode="regex")
    print(view.message, view.match == (len(data) - 5, len(data) - 1))
print(signal.getsignal(signal.SIGINT) is was)
"""

    def test_a_pattern_that_never_ends_is_stopped(self):
        """``re`` cannot be interrupted from here, so a child searches."""
        out = subprocess.run([sys.executable, "-c", self.SLOW], cwd=REPO,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(out.stdout.decode("utf-8", "replace").splitlines(), [
            line for _pattern in range(3)
            for line in ("slow None", "slow None", "True None", "True None",
                         "True None True 0", "False True True", "None True")] + ["True"])

    def test_pending_blocks_pause_and_resume(self):
        data = b"z" * 50000 + b"FIND" + b"z" * 1000
        held = []
        src = BlockSource(lambda off, n: held.append((off, n)), len(data), block_size=4096)
        job = Searcher(src, needle=b"FIND", start=0, chunk=8192)
        rounds = 0
        while not job.step(0.0):
            if job.waiting:
                for off, n in held:
                    src.deliver(off, data[off:off + n])
                del held[:]
            rounds += 1
            self.assertLess(rounds, 1000)
        self.assertEqual(job.found, (50000, 50004))


class ViewerSearchTests(unittest.TestCase):
    def test_search_selects_and_scrolls_then_next_and_prev(self):
        data = b"".join(b"line %03d%s\n" % (i, b" hit" if i in (50, 120) else b"")
                        for i in range(200))
        v = _view(data)
        self.assertTrue(v.search("hit"))            # no loop: runs to the end now
        off = data.index(b"hit")
        self.assertEqual(v.match, (off, off + 3))
        self.assertEqual(v.top, data.index(b"line 050"))
        scr = _draw(v)
        self.assertEqual(_cell(scr, 0, 9)[1:], ("selFg", "selBg"))
        v.find_next()
        off2 = data.index(b"hit", off + 1)
        self.assertEqual(v.match, (off2, off2 + 3))
        v.find_prev()
        self.assertEqual(v.match, (off, off + 3))
        v.find_prev()
        self.assertIn("not found", v.message)

    def test_hex_regex_and_ignore_case(self):
        data = b"alpha\nBeta \xde\xad\xbe\xef\ngamma 12345\n"
        v = _view(data)
        v.search("de ad be ef", mode="hex")
        self.assertEqual(v.match, (11, 15))
        v.home()
        v.match = None
        v.search(r"\d{3,}", mode="regex")
        self.assertEqual(v.match, (data.index(b"12345"), data.index(b"12345") + 5))
        v.home()
        v.match = None
        v.search("BETA")
        self.assertIn("not found", v.message)
        v.search("BETA", ignore_case=True)
        self.assertEqual(v.match, (6, 10))
        self.assertFalse(v.search("zz", mode="hex"))
        self.assertIn("not hex", v.message)
        self.assertFalse(v.search("(", mode="regex"))
        self.assertIn("regular expression", v.message)

    def test_search_text_in_the_file_encoding(self):
        data = "x caf\u00e9 y".encode("cp1250")
        v = _view(data, encoding="cp1250")
        v.search("caf\u00e9")
        self.assertEqual(v.match, (2, 6))

    def test_unwrapped_search_scrolls_sideways(self):
        data = b"a" * 300 + b"TARGET" + b"\n"
        v = _view(data, wrap=False)
        v.search("TARGET")
        self.assertLessEqual(v.hscroll, 300)
        self.assertGreater(v.hscroll + IW, 306)
        scr = _draw(v)
        self.assertIn("TARGET", _row(scr, 0))

    def test_sliced_search_with_progress_and_cancel(self):
        src = SynthSource(256 * 1024 * 1024)
        v = _view(src)
        v.slice_budget = 0.0
        v.search_chunk = 65536
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["/", "n", "e", "v", "e", "r", "ENTER"], [], []], max_ticks=1)
        self.assertEqual(v.busy, "search")
        self.assertGreater(v.progress, 0.0)
        frames = h.run([[]])
        self.assertIn("searching", "\n".join(frames[-1].row(y) for y in range(ROWS)))
        h.run([["ESCAPE"]])
        self.assertIsNone(v.busy)
        self.assertIn("cancelled", v.message)
        self.assertIsNone(v.match)

    def test_sliced_search_finds_and_the_loop_keeps_running(self):
        data = b"".join(b"row %06d\n" % i for i in range(50000)) + b"the end\n"
        v = _view(data)
        v.search_chunk = 4096
        v.slice_budget = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["/", "e", "n", "d", "ENTER"]], max_ticks=400)
        self.assertIsNone(v.busy)
        self.assertEqual(v.match, (len(data) - 4, len(data) - 1))
        self.assertIn("the end", _frame_row(h.frames[-1], VIS - 1))

    def test_go_to_line_sliced(self):
        data = b"".join(b"L%d\n" % i for i in range(1, 30001))
        v = _view(data)
        v.slice_budget = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["g", "2", "0", "0", "0", "0", "ENTER"]], max_ticks=60)
        self.assertIsNone(v.busy)
        self.assertEqual(data[v.top:v.top + 7], b"L20000\n")
        self.assertEqual(v.top_line, 20000)


# ---------------------------------------------------------------------------
# Loop: follow, pending blocks, files changing under the view
# ---------------------------------------------------------------------------
class FollowTests(unittest.TestCase):
    def test_a_pushing_source_is_followed_in_the_next_frame(self):
        src = BytesSource(b"".join(b"old %d\n" % i for i in range(30)))
        v = _view(src, follow=True)
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([[]])
        self.assertIn("old 29", _frame_row(h.frames[-1], VIS - 1))
        src.append(b"new line 1\nnew line 2\n")
        frames = h.run([[]], max_ticks=0)
        self.assertIn("new line 2", _frame_row(frames[0], VIS - 1))
        self.assertIn("follow", "".join(frames[0].row(VY + 1 + VIS)))
        v.on_key("UP", app)                         # scrolling up stops following
        self.assertFalse(v.follow)

    def test_a_local_file_is_followed(self):
        d = tempfile.mkdtemp(prefix="u9view")
        try:
            path = os.path.join(d, "log.txt")
            with open(path, "wb") as f:
                f.write(b"".join(b"first %d\n" % i for i in range(20)))
            v = FileViewer(VX, VY, VW, VH, path=path, follow=True)
            v.follow_interval = 0.0
            app = _app(v)
            h = Harness(app, size=(COLS, ROWS))
            h.run([[]])
            self.assertIn("first 19", _frame_row(h.frames[-1], VIS - 1))
            with open(path, "ab") as f:
                f.write(b"appended\n")
            frames = h.run([[], []])
            self.assertTrue(any("appended" in _frame_row(fr, VIS - 1) for fr in frames))
            v.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class PendingTests(unittest.TestCase):
    def test_remote_blocks_show_when_they_arrive(self):
        data = b"".join(b"remote line %d\n" % i for i in range(5000))
        asked = []
        src = BlockSource(lambda off, n: asked.append((off, n)), len(data), block_size=4096)
        v = _view(src)
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        frames = h.run([[]])
        text = "\n".join(frames[-1].row(y) for y in range(ROWS))
        self.assertIn("loading", text)
        self.assertNotIn("remote line 0", text)
        self.assertEqual(asked, [(0, 4096)])
        for off, n in asked:
            src.deliver(off, data[off:off + n])
        frames = h.run([[]], max_ticks=0)
        self.assertIn("remote line 0", _frame_row(frames[0], 0))
        # END needs the last blocks: pending, then done when they come
        h.run([["END"]])
        self.assertEqual(v.top, 0)
        for off, n in asked[1:]:
            src.deliver(off, data[off:off + n])
        frames = h.run([[]], max_ticks=0)
        self.assertIn("remote line 4999", _frame_row(frames[0], VIS - 1))
        # only blocks near the two ends were fetched
        self.assertLessEqual(src.bytes_fetched, 4 * 4096)

    def test_search_through_pending_blocks(self):
        data = b"q" * 100000 + b"needle" + b"q" * 100
        asked = []
        src = BlockSource(lambda off, n: asked.append((off, n)), len(data), block_size=8192)
        v = _view(src)
        v.slice_budget = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        for off, n in list(asked):
            src.deliver(off, data[off:off + n])
        h.run([[]])
        v.search("needle")
        for _ in range(100):
            if v.busy is None:
                break
            for off, n in list(asked):
                src.deliver(off, data[off:off + n])
            h.run([[]], max_ticks=0)
        self.assertEqual(v.match, (100000, 100006))


class ChangingFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="u9view")
        self.path = os.path.join(self.dir, "f.txt")
        with open(self.path, "wb") as f:
            f.write(b"".join(b"line %d\n" % i for i in range(400)))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_file_that_shrinks_while_shown(self):
        v = FileViewer(VX, VY, VW, VH, path=self.path)
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["END"]])
        with open(self.path, "r+b") as f:
            f.truncate(20)
        v.refresh_interval = 0.0
        frames = h.run([[], [], ["UP"], ["PGDN"]])
        status = "".join(frames[-1].row(VY + 1 + VIS))
        self.assertIn("shrank", status)
        self.assertLessEqual(v.top, 20)
        self.assertIn("line 0", _frame_row(frames[-1], 0))
        v.close()

    def test_a_file_that_vanishes_while_shown(self):
        v = FileViewer(VX, VY, VW, VH, path=self.path)
        v.refresh_interval = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([[]])
        os.remove(self.path)
        frames = h.run([[], ["PGDN"], []])
        status = "".join(frames[-1].row(VY + 1 + VIS))
        self.assertIn("removed", status)
        self.assertIn("line", _frame_row(frames[-1], 0))   # what was there still shows
        v.close()

    def test_truncated_to_nothing(self):
        v = FileViewer(VX, VY, VW, VH, path=self.path)
        v.refresh_interval = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["PGDN"]])
        with open(self.path, "r+b") as f:
            f.truncate(0)
        frames = h.run([[], ["DOWN"], ["END"], ["n"]])
        self.assertEqual(v.top, 0)
        self.assertIn("0 / 0", "".join(frames[-1].row(VY + 1 + VIS)))
        v.close()


# ---------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------
class ImportTests(unittest.TestCase):
    def test_bytesource_loads_no_ui(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
        code = ("import sys, json, console_ui.bytesource\n"
                "print(json.dumps(sorted(m for m in sys.modules if m.startswith('console_ui'))))")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), ["console_ui", "console_ui._lazy",
                                                  "console_ui.bytesource"])


def test_fileviewer_optional_text_decorations():
    from console_ui.app import App
    from console_ui.bytesource import BytesSource
    from console_ui.testing import Harness
    from console_ui.widgets_view import FileViewer

    app = App()
    v = app.add(FileViewer(0, 1, 38, 9, source=BytesSource(b"one two\nthree")))
    h = Harness(app)
    assert "one two" in h.frame().text()
    v.line_numbers = v.show_whitespace = True
    v.selection = (0, 3)
    frame = h.frame()
    assert "1 one·two" in frame.text() and "2 three" in frame.text()
    x, y = frame.find("one")
    assert frame.cell(x, y)[2] != frame.cell(x + 4, y)[2]
    v.close()


if __name__ == "__main__":
    unittest.main()
