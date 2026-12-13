"""X3.4: copy mode. The page cache and the motions on fakes; the keys,
the frozen view, search and copy against the fake server; copy-range over
memory and spilled history on a model pane; and the real client headless
against a real foreground server: a selection over cold history copies
the source text, a selection stays on its text while the pane scrolls,
search jumps into history, leaving returns to the live view."""
import select
import shutil
import sys
import tempfile
import time
import unittest

from tests.fake_server import compose, isolate_env, make_client, pump, row_text

from console_ui import cellcodec  # noqa: E402
from console_ui.screen import REVERSE  # noqa: E402

from conmux import client_copy as CC  # noqa: E402
from conmux import proto as P  # noqa: E402

LINUX = sys.platform.startswith("linux")
PREFIX = "CTRL_B"


# ---- the page cache ------------------------------------------------------------------

class PageCacheTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.cache = CC.PageCache(self._req, page_lines=10, keep=4)

    def _req(self, first, count):
        self.sent.append((first, count))
        return len(self.sent)

    def answer(self, req):
        first, count = self.sent[req - 1]
        self.cache.arrived(req, first, first + count, "page@%d" % first)

    def test_missing_page_asked_once_then_kept(self):
        c = self.cache
        self.assertIsNone(c.lookup(25, 100))
        self.assertIsNone(c.lookup(27, 100))             # on its way: not again
        self.assertEqual(self.sent, [(20, 10)])
        self.assertTrue(c.loading(29))
        self.answer(1)
        self.assertFalse(c.loading(29))
        self.assertEqual(c.lookup(25, 100), "page@20")
        for line in range(20, 30):
            c.lookup(line, 100)
        self.assertEqual(len(self.sent), 1)              # scrolling over it: no refetch

    def test_lru_is_bounded_and_drops_the_oldest(self):
        c = self.cache
        for page in range(6):
            c.lookup(page * 10, 1000)
            self.answer(len(self.sent))
        self.assertEqual(len(c.pages), 4)
        self.assertEqual(list(c.pages), [2, 3, 4, 5])
        c.lookup(25, 1000)                               # touched: now the newest
        c.lookup(60, 1000)
        self.answer(len(self.sent))
        self.assertEqual(list(c.pages), [3, 4, 5, 2, 6][1:])
        self.assertIn(2, c.pages)

    def test_page_cut_at_the_live_top_is_asked_again_for_later_lines(self):
        c = self.cache
        c.lookup(42, 45)                                 # top 45: lines 40-44
        self.assertEqual(self.sent, [(40, 5)])
        self.answer(1)
        self.assertEqual(c.lookup(44, 45), "page@40")
        self.assertIsNone(c.lookup(46, 50))              # came into history later
        self.assertEqual(self.sent[-1], (40, 10))
        self.assertEqual(c.lookup(44, 50), "page@40")    # the old copy still serves
        self.answer(2)
        self.assertEqual(c.lookup(46, 50), "page@40")
        self.assertEqual(len(self.sent), 2)

    def test_refused_page_is_not_asked_again(self):
        c = self.cache
        c.lookup(3, 100)
        c.failed(1)
        self.assertIsNone(c.lookup(3, 100))
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(c.loading(3))

    def test_page_requests_are_at_most_256_lines(self):
        cache = CC.PageCache(self._req)
        cache.lookup(1000, 1 << 30)
        self.assertEqual(self.sent, [(768, 256)])
        self.assertEqual(CC.PAGE_LINES, 256)
        self.assertEqual(CC.PAGES_KEPT, 64)


# ---- motions -------------------------------------------------------------------------

def getter(lines):
    def get(n):
        if 0 <= n < len(lines) and lines[n] is not None:
            return list(lines[n])
        return None
    return get


class MotionTests(unittest.TestCase):
    LINES = ["foo bar.baz  qux", "", "   indented word", "x", None, "last line"]

    def test_word_forward(self):
        get = getter(self.LINES)
        self.assertEqual(CC.word_forward(get, 0, 0, 5), (0, 4))
        self.assertEqual(CC.word_forward(get, 0, 4, 5), (0, 13))    # bar.baz is one word
        self.assertEqual(CC.word_forward(get, 0, 13, 5), (1, 0))    # an empty line stops
        self.assertEqual(CC.word_forward(get, 1, 0, 5), (2, 3))
        self.assertEqual(CC.word_forward(get, 2, 3, 5), (2, 12))
        self.assertEqual(CC.word_forward(get, 3, 0, 5), (4, 0))     # a row not at hand
        self.assertEqual(CC.word_forward(get, 5, 5, 5), (5, 5))     # nothing after

    def test_word_backward(self):
        get = getter(self.LINES)
        self.assertEqual(CC.word_backward(get, 0, 15, 0), (0, 13))
        self.assertEqual(CC.word_backward(get, 0, 13, 0), (0, 4))
        self.assertEqual(CC.word_backward(get, 0, 4, 0), (0, 0))
        self.assertEqual(CC.word_backward(get, 2, 3, 0), (0, 13))   # over the empty line
        self.assertEqual(CC.word_backward(get, 0, 0, 0), (0, 0))

    def test_wide_glyphs_stay_whole(self):
        get = getter([["a", " ", "語", "", "b", " ", "c"]])
        self.assertEqual(CC.word_forward(get, 0, 0, 0), (0, 2))
        self.assertEqual(CC.word_forward(get, 0, 2, 0), (0, 6))
        self.assertEqual(CC.word_backward(get, 0, 6, 0), (0, 2))


# ---- copy mode against the fake server -----------------------------------------------

def commands(sent):
    return [(d[0], d[1], d[2]) for n, d in sent if n == "COMMAND"]


class FakeServerCopy(unittest.TestCase):
    def enter(self, app):
        app._dispatch(PREFIX)
        app._dispatch("[")
        v = app.active_view
        self.assertTrue(v.copy_mode)
        return v

    def test_keys_select_and_copy_through_the_server(self):
        app, fs = make_client(self)
        compose(app)
        v = self.enter(app)
        self.assertEqual(v.copy_cursor, (0, 0))
        for k in ("DOWN", "DOWN", "j", "v", "RIGHT", "l", "w"):
            app._dispatch(k)
        self.assertEqual(v.selection, ((3, 0), (3, 5)))       # "pane 1 line 3": w -> "1"
        scr = compose(app)
        self.assertTrue(scr.at[3 * 80 + 2] & REVERSE)
        self.assertIn("COPY", row_text(scr, 24))
        app._dispatch("y")
        self.assertFalse(v.copy_mode)
        sent = commands(fs.take())
        self.assertEqual([c[1:] for c in sent], [
            ("copy-range", {"pane": 1, "line0": 3, "col0": 0, "line1": 3, "col1": 6})])
        fs.reply(sent[0][0], True, {"pane": 1, "text": "pane 1", "bytes": 6})
        copied = []
        app.copy = copied.append
        pump(app)
        self.assertEqual(copied, ["pane 1"])
        self.assertEqual(app.last_copy, "pane 1")
        self.assertNotIn("COPY", row_text(compose(app), 24))

    def test_line_selection_motions_and_leaving(self):
        app, fs = make_client(self)
        v = self.enter(app)
        app._dispatch("G")
        self.assertEqual(v.copy_cursor, (23, 0))
        app._dispatch("V")
        app._dispatch("UP")
        app._dispatch("UP")
        self.assertEqual(v.selection, ((21, 0), (23, v.w - 1)))
        self.assertEqual(v.copy_args(), {"pane": 1, "line0": 21, "line1": 23, "lines": True})
        app._dispatch("END")
        self.assertEqual(v.copy_cursor, (21, len("pane 1 line 21") - 1))
        app._dispatch("HOME")
        self.assertEqual(v.copy_cursor[1], 0)
        app._dispatch("g")
        self.assertEqual(v.copy_cursor, (0, 0))
        app._dispatch("x")                                    # other keys stay in copy mode
        self.assertTrue(v.copy_mode)
        app._dispatch("ESCAPE")
        self.assertFalse(v.copy_mode)
        self.assertIsNone(v.selection)
        self.assertEqual(v.scroll, 0)
        self.assertEqual([n for n, d in fs.take() if n in ("INPUT", "COMMAND")], [])

    def test_view_freezes_and_the_selection_stays_while_the_pane_scrolls(self):
        app, fs = make_client(self)
        compose(app)
        v = self.enter(app)
        for k in ("DOWN", "DOWN", "DOWN", "v", "RIGHT", "RIGHT", "RIGHT", "RIGHT"):
            app._dispatch(k)
        sel = v.selection
        self.assertEqual(sel, ((3, 0), (3, 4)))
        p = fs.panes[1]
        p.scroll(4, ["new %d" % i for i in range(4)])
        fs.rows(1)
        pump(app)
        scr = compose(app)
        self.assertEqual(v.first_line(), 0)                   # frozen at its first line
        self.assertEqual(v.scroll, 4)
        self.assertEqual(v.selection, sel)
        self.assertIn("COPY +4", row_text(scr, 24))
        reqs = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"]
        self.assertEqual([(r[1], r[2], r[3]) for r in reqs], [(1, P.SB_PAGE, (0, 4))])
        self.assertEqual(row_text(scr, 0, 0, 8), "loading…")  # until the page comes
        rows = []
        for n in range(4):
            r = cellcodec.blank_row(39)
            t = "pane 1 line %d" % n
            r[0][:len(t)] = list(t)
            rows.append((n, r))
        frame = cellcodec.encode_frame(rows, top=0, full=True, size=(39, 4))
        fs.send(P.SCROLLBACK_PAGE, P.encode_scrollback_page(reqs[0][0], 1, 0, frame))
        pump(app)
        scr = compose(app)
        self.assertEqual(row_text(scr, 3, 0, 13), "pane 1 line 3")
        self.assertTrue(all(scr.at[3 * 80 + x] & REVERSE for x in range(5)))
        self.assertFalse(scr.at[3 * 80 + 5] & REVERSE)
        self.assertEqual(row_text(scr, 4, 0, 13), "pane 1 line 4")  # live rows below
        compose(app)
        self.assertEqual([n for n, d in fs.take() if n == "SCROLLBACK_REQ"], [])
        app._dispatch("q")
        scr = compose(app)
        self.assertEqual(row_text(scr, 23, 0, 5), "new 3")    # live, at the bottom

    def test_search_jumps_and_highlights(self):
        app, fs = make_client(self)
        compose(app)
        v = self.enter(app)
        app._dispatch("G")
        app.transport.feed(list("line 1[0-9]") + ["ENTER"])
        app._dispatch("?")
        reqs = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"]
        self.assertEqual(len(reqs), 1)
        req, pane, kind, (start, flags, max_hits, pattern) = reqs[0]
        self.assertEqual((pane, kind, start, pattern), (1, P.SB_SEARCH, 23, "line 1[0-9]"))
        self.assertTrue(flags & P.SB_BACKWARD and flags & P.SB_REGEX and flags & P.SB_ICASE)
        hits = [[1, n, 7, 7] for n in range(19, 9, -1)]
        fs.reply(req, True, {"hits": hits, "next": None})
        pump(app)
        self.assertEqual(v.copy_cursor, (19, 7))
        scr = compose(app)
        self.assertEqual(scr.bg[19 * 80 + 7], "accent")
        self.assertEqual(scr.bg[12 * 80 + 9], "accent")
        self.assertNotEqual(scr.bg[19 * 80 + 2], "accent")
        app._dispatch("n")                                     # again, from the new cursor
        req2, _p, _k, (start2, flags2, _m, _pat) = [d for n, d in fs.take()
                                                    if n == "SCROLLBACK_REQ"][0]
        self.assertEqual(start2, 19)
        fs.reply(req2, True, {"hits": hits, "next": None})
        pump(app)
        self.assertEqual(v.copy_cursor, (18, 7))
        app._dispatch("N")                                     # the other way
        req3, _p, _k, (start3, flags3, _m, _pat) = [d for n, d in fs.take()
                                                    if n == "SCROLLBACK_REQ"][0]
        self.assertFalse(flags3 & P.SB_BACKWARD)
        fs.reply(req3, True, {"hits": [[1, n, 7, 7] for n in range(18, 20)], "next": None})
        pump(app)
        self.assertEqual(v.copy_cursor, (19, 7))

    def test_search_without_a_hit_and_a_bad_pattern(self):
        app, fs = make_client(self)
        self.enter(app)
        app.transport.feed(list("nothing") + ["ENTER"])
        app._dispatch("/")
        req = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"][0][0]
        fs.reply(req, True, {"hits": [], "next": None})
        pump(app)
        self.assertIn("not found", app._flash)
        app._dispatch("n")
        req = [d for n, d in fs.take() if n == "SCROLLBACK_REQ"][0][0]
        fs.reply(req, False, {"error": "bad-args", "message": "bad pattern"})
        pump(app)
        self.assertIn("bad pattern", app._flash)

    def test_mouse_drag_double_and_triple_click(self):
        app, fs = make_client(self)
        compose(app)
        v = app.views[1]
        app._dispatch(("MOUSE_DOWN", 2, 5, 0))
        app._dispatch(("MOUSE_DRAG", 9, 6, 0))
        app._dispatch(("MOUSE_UP", 9, 6, 0))
        self.assertTrue(v.copy_mode)                           # a drag enters copy mode
        self.assertEqual(v.selection, ((5, 2), (6, 9)))
        app._dispatch("ESCAPE")
        app._last_click = None                                 # the drag's press is long ago
        app._dispatch(("MOUSE_DOWN", 12, 7, 0))                # double click: a word
        app._dispatch(("MOUSE_UP", 12, 7, 0))
        app._dispatch(("MOUSE_DOWN", 12, 7, 0))
        app._dispatch(("MOUSE_UP", 12, 7, 0))
        self.assertTrue(v.copy_mode)
        self.assertEqual(v.selection, ((7, 12), (7, 12)))      # "pane 1 line 7": "7"
        app._dispatch(("MOUSE_DOWN", 12, 7, 0))                # triple: the line
        app._dispatch(("MOUSE_UP", 12, 7, 0))
        self.assertEqual(v.selection, ((7, 0), (7, v.w - 1)))
        self.assertEqual(v.copy_args(), {"pane": 1, "line0": 7, "line1": 7, "lines": True})

    def test_oversized_copy_is_a_toast(self):
        app, fs = make_client(self)
        copied = []
        app.copy = copied.append
        app.to_clipboard("x" * (200 << 10))
        self.assertEqual(copied, [])
        self.assertTrue(any("not copied" in t[0] for t in app._toasts))
        app.copy_range({"pane": 1, "line0": 0, "line1": 99999})
        req = [d for n, d in fs.take() if n == "COMMAND"][0][0]
        fs.reply(req, False, {"error": "too-large", "message": "copy-range: too large"})
        pump(app)
        self.assertTrue(any("too large" in t[0] for t in app._toasts))
        self.assertEqual(copied, [])


# ---- copy-range on a model pane: memory and disk -------------------------------------

def numbered(i, cols):
    """Line ``i``: every 9th is longer than the pane (it wraps)."""
    if i % 9 == 4:
        return "N%05d " % i + "".join(chr(97 + (i + k) % 26) for k in range(cols * 2 + 17))
    return "N%05d short" % i


@unittest.skipUnless(LINUX, "the server side is Linux only")
class CopyRangeModel(unittest.TestCase):
    COLS = 60

    def setUp(self):
        from conmux import model, spill
        self.dir = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.dir, True)
        store = spill.SpillStore(self.dir, "t", 1)
        self.addCleanup(store.close)
        self.p = model.Pane(1, self.COLS, 20, ["x"], on_spill=store.add,
                            history={"history_limit": 1 << 40, "history_bytes": 32 << 10,
                                     "warm_rows": 300})
        self.p.spill = store
        data = "".join(numbered(i, self.COLS) + "\r\n" for i in range(12000)).encode()
        for k in range(0, len(data), 65536):
            self.p.vt.feed(data[k:k + 65536])

    def line_of(self, text):
        """The absolute row where ``text`` starts (a search, as the client does)."""
        from conmux import scrollback
        rx = scrollback.compile_pattern(text, 0)
        hits = scrollback.search([self.p], rx, 0, 0, 1)["hits"]
        return hits[0][1]

    def test_range_over_disk_memory_and_screen_joins_wrapped_lines(self):
        from conmux import scrollback
        vt = self.p.vt
        self.assertGreater(self.p.spill.stats()["lines"], 1000)
        a = self.line_of("N00100 ")
        self.assertLess(a, vt.history_first)                  # on disk
        end = vt.top + vt.cy - 1                              # the last line written
        text = scrollback.text_range(self.p, a, 0, end, None)
        self.assertEqual(text, "\n".join(numbered(i, self.COLS) for i in range(100, 12000)))
        # columns: from inside the first line to inside the last one
        b = self.line_of("N11998 ")
        t2 = scrollback.text_range(self.p, a, 3, b, 4)
        self.assertTrue(t2.startswith("100 short\n"))
        self.assertTrue(t2.endswith("\nN119"))
        # whole lines from a middle row of a wrapped line
        w = self.line_of("N00102 short") + 1               # N00103 wraps over 3 rows
        t3 = scrollback.text_range(self.p, w + 1, 7, w + 1, 9, lines=True)
        self.assertEqual(t3, numbered(103, self.COLS))
        # the cap
        with self.assertRaises(scrollback.TooLarge):
            scrollback.text_range(self.p, a, 0, end, None, cap=10000)


# ---- the real client against a real server -------------------------------------------

SCRIPT = r"""
import os, sys
def put(s):
    b = s.encode()
    while b:
        b = b[os.write(1, b):]
out = []
for i in range(%(n)d):
    if i %% 37 == 5:
        out.append("L%%05d " %% i + "".join(chr(97 + (i + k) %% 26) for k in range(230)))
    else:
        out.append("L%%05d short" %% i)
put("\r\n".join(out) + "\r\nEND\r\n")
n = 0
for line in sys.stdin:
    put("".join("M%%05d more\r\n" %% (n + k) for k in range(100)))
    n += 100
"""
N = 4000


def expected(i):
    if i % 37 == 5:
        return "L%05d " % i + "".join(chr(97 + (i + k) % 26) for k in range(230))
    return "L%05d short" % i


@unittest.skipUnless(LINUX, "the server is Linux only")
class RealServerCopy(unittest.TestCase):
    COLS, ROWS = 100, 31

    def setUp(self):
        from tests.support import ServerProc, TempEnv
        isolate_env(self)
        self.env = TempEnv()
        self.addCleanup(self.env.close)
        self.srv = ServerProc(self.env, "c")
        self.addCleanup(self.srv.stop)

    def client(self):
        from console_ui.transport import PipeTransport
        from conmux.client_app import STATUS_ROWS, ClientApp
        from conmux.client_conn import Connection
        from tests.support import spawn
        app = ClientApp(transport=PipeTransport(self.COLS, self.ROWS), cfg={})
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), new=True, status_rows=STATUS_ROWS)
        app.conn = conn
        app.startup = ("new", spawn(self.env, name="cp",
                                    command=[sys.executable, "-c", SCRIPT % {"n": N}]))
        self.addCleanup(app.stop)
        app.copy = lambda text: None                  # no OSC 52 into the pipe
        app.start()
        self.wait(app, lambda: app.active_pane in app.sources
                  and app.sources[app.active_pane].mirror.valid, "the first keyframe")
        self.wait(app, lambda: "END" in self.pane_text(app), "the numbered lines")
        return app

    def wait(self, app, pred, what, timeout=20.0):
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            if left <= 0:
                self.fail("timed out waiting for %s\nserver log:\n%s" % (what, self.srv.log()))
            if app.conn.closed:
                self.fail("connection closed waiting for %s: %s" % (what, app.exit_message))
            select.select([app.conn.sock], [], [], min(left, 0.5))
            app.on_readable()
            if app.conn.pending:
                app.conn.flush()
            app.repaint()                                # draws ask for the pages they need

    def pane_text(self, app):
        m = app.sources[app.active_pane].mirror
        return ["".join(r[0]).rstrip() for r in m.rows] if m.valid else []

    def screen(self, app):
        app.repaint()
        scr = app.screen
        return [row_text(scr, y) for y in range(app.rows)]

    def keys(self, app, *keys):
        for k in keys:
            app._dispatch(k)
        app.conn.flush()

    def search(self, app, key, needle):
        v = app.active_view
        before = v.copy_cursor
        app.transport.feed(list(needle) + ["ENTER"])
        self.keys(app, key)
        self.wait(app, lambda: v.copy_cursor != before, "the search to jump")

    def test_copy_spanning_cold_history_matches_the_source(self):
        app = self.client()
        v = app.active_view
        self.keys(app, PREFIX, "[")
        self.assertTrue(v.copy_mode)
        self.search(app, "?", "L00100 ")
        line, col = v.copy_cursor
        self.assertEqual(col, 0)
        self.assertLess(line, app.sources[app.active_pane].mirror.top - 2000)  # cold rows
        self.wait(app, lambda: any(r.startswith("L00100 short") for r in self.screen(app)),
                  "the history page on screen")
        self.keys(app, "v")
        self.search(app, "/", "^END")
        self.keys(app, "END")
        self.assertEqual(v.copy_cursor[1], 2)
        self.keys(app, "y")
        self.assertFalse(v.copy_mode)
        self.wait(app, lambda: app.last_copy is not None, "the copied text")
        want = "\n".join(expected(i) for i in range(100, N)) + "\nEND"
        self.assertEqual(app.last_copy, want)
        self.assertEqual(v.scroll, 0)                        # live again
        self.assertTrue(any(r.startswith("END") for r in self.screen(app)[:30]))

    def test_selection_stays_on_its_text_while_the_pane_scrolls(self):
        app = self.client()
        v = app.active_view
        src = app.sources[app.active_pane]
        self.keys(app, PREFIX, "[")
        self.search(app, "?", "L03990 ")
        self.keys(app, "V")
        first = v.first_line()
        sel = v.selection
        y = sel[0][0] - first
        top0 = src.mirror.top
        app.command("send-keys", {"pane": app.active_pane, "text": "x\r"})
        app.conn.flush()
        self.wait(app, lambda: src.mirror.top >= top0 + 100, "100 more lines")
        self.wait(app, lambda: self.screen(app)[y].startswith("L03990 short"),
                  "the selected line, frozen in place")
        self.assertTrue(v.copy_mode)
        self.assertEqual(v.first_line(), first)
        self.assertEqual(v.selection, sel)
        scr = app.screen
        self.assertTrue(scr.at[y * self.COLS] & REVERSE)
        self.assertRegex(self.screen(app)[self.ROWS - 1], r"COPY \+\d+")
        self.keys(app, "y")
        self.wait(app, lambda: app.last_copy is not None, "the copied text")
        self.assertEqual(app.last_copy, "L03990 short")
        rows = self.screen(app)
        self.assertFalse(v.copy_mode)
        self.assertTrue(any(r.startswith("M00099 more") for r in rows[:30]), rows)
        self.assertNotIn("COPY", rows[self.ROWS - 1])


if __name__ == "__main__":
    unittest.main()
