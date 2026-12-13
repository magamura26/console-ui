"""The blit kernel of the compiled emulator against the Python reference.

``console_ui.vt.Vt.blit`` (``console_ui_core.VtCore.blit``) writes rows of
the emulator straight into the cell lists of a ``Screen`` in frame mode.
The reference is what a ``TerminalView`` did before it existed and still
does without it: ``PyVt.row``, the default colours filled in, the columns
cut, the row written with ``Screen.cells`` in pure Python.

``Kernel``: the same input goes into a ``PyVt`` and into the compiled
``Vt``; then the same random rows, columns (wide glyphs cut at either
edge), ``only`` lists, positions, palettes and default colours are written
into two screens that hold the same random cells (wide glyphs under the
edges of the block included). The four lists must be equal cell by cell.
Skipped when the accelerator is not active or has no ``blit``.

``View``: two ``TerminalView``s, one on a ``PyVt`` drawing every row itself
(``use_blit`` False) and one on ``Vt`` as the app uses it, through frames
with feeds, scrolls, selections, history, moves, sizes and resizes in
between. The screens and the cursor must be equal after every frame. With
``CONUI_CORE=py`` both views run the same code and the class still checks
that the ``blit`` hook changes nothing.

Rounds: ``CONUI_BLIT_FUZZ`` (default 300).
"""
import os
import random
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import vt  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets_localterm import VtSource  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402

NATIVE = vt.Vt is not vt.PyVt and hasattr(vt.Vt, "blit")
ROUNDS = int(os.environ.get("CONUI_BLIT_FUZZ", "300"))

TEXT = (["a", "b", "xyz", "hello world", " ", "  ", "~", "0123456789", "|", "-"] * 3
        + ["漢", "字", "漢字漢字", "가", "Ａ", "\U0001f600", "\U0001f468‍\U0001f469",
           "é", "äb", "❤️", "❤", "\U0001f1e9\U0001f1ea", "é", "ж",
           "─", "█", " ", "ก", "\U0001f44d\U0001f3fd"])
SGR = ["0", "1", "2", "3", "4", "5", "7", "8", "9", "22", "27", "28", "30", "31", "37",
       "39", "41", "44", "49", "90", "97", "100", "107", "38;5;1", "38;5;17", "38;5;196",
       "38;5;244", "48;5;22", "48;5;255", "38;2;1;2;3", "48;2;250;128;0", "1;31;44",
       "8;31", "8;48;5;19", "8;48;2;9;9;9", "7;32"]
MOVES = ["\r\n", "\r\n", "\r\n", "\r", "\n", "\t", "\x08", "\x1b[H", "\x1b[K", "\x1b[2K",
         "\x1b[J", "\x1b[2J", "\x1b[%d;%dH", "\x1b[%dC", "\x1b[%dD", "\x1b[%dA", "\x1b[%dB",
         "\x1b[%d@", "\x1b[%dP", "\x1b[%dX", "\x1b[%dL", "\x1b[%dM", "\x1b[%dS", "\x1b[%dT",
         "\x1b[?1049h", "\x1b[?1049l", "\x1bM", "\x1b[?7l", "\x1b[?7h", "\x1b[4h", "\x1b[4l"]


def chunk(rng, n):
    out = []
    for _ in range(n):
        k = rng.random()
        if k < 0.55:
            out.append(rng.choice(TEXT))
        elif k < 0.8:
            out.append("\x1b[%sm" % rng.choice(SGR))
        else:
            m = rng.choice(MOVES)
            c = m.count("%d")
            out.append(m % tuple(rng.randint(1, 9) for _ in range(c)) if c else m)
    return "".join(out)


def palette(rng, empty=True):
    k = rng.randrange(4)
    if k == 0:
        return None
    if k == 1 and empty:
        return []                       # empty: xterm's for ``Vt.row``, as for None
    return ["#%02x%02x%02x" % (i, (i * 7) & 255, rng.randrange(256)) for i in range(256)]


def litter(rng, screens):
    """The same random cells in every screen, wide glyphs included."""
    a = screens[0]
    n = len(a.ch)
    ch = [rng.choice("abc .#") for _ in range(n)]
    for _ in range(n // 6 + 1):
        i = rng.randrange(n)
        if i % a.cols + 1 < a.cols:
            ch[i], ch[i + 1] = rng.choice(["漢", "字", "\U0001f600"]), ""
    for i in range(1, n):               # no second half without a first
        if ch[i] == "" and (i % a.cols == 0 or ch[i - 1] in ("", " ") or ch[i - 1].isascii()):
            ch[i] = " "
    fg = [rng.choice(["text", "#111111", "accent"]) for _ in range(n)]
    bg = [rng.choice(["winBg", "#222222"]) for _ in range(n)]
    at = [rng.choice([0, 0, 1, 8]) for _ in range(n)]
    for s in screens:
        s.ch[:], s.fg[:], s.bg[:], s.at[:] = ch, fg, bg, at


def lists(scr):
    return scr.ch, scr.fg, scr.bg, scr.at


def reference(scr, pv, x, y, src_y0, nrows, col0, width, only, pal, dfg, dbg):
    """What ``blit`` must write: ``PyVt.row``, filled, cut, ``Screen.cells``."""
    for r in range(src_y0, src_y0 + nrows):
        if only is not None and r not in only:
            continue
        ch, fg, bg, at = pv.row(r, pal, dbg)
        fg = [dfg if v is None else v for v in fg]
        bg = [dbg if v is None else v for v in bg]
        e = col0 + width
        scr.cells(x, y + r - src_y0, ch[col0:e], fg[col0:e], bg[col0:e], at[col0:e])


def pair(rng, cols=None, rows=None):
    cols = cols or rng.randint(2, 40)
    rows = rows or rng.randint(1, 8)
    hist = rng.choice([0, 5, 200])
    return vt.PyVt(cols, rows, history_limit=hist), vt.Vt(cols, rows, history_limit=hist)


def py_screen(cols, rows):
    s = Screen(cols, rows)
    s.use_core = False                  # the pure-Python drawing code
    return s


@unittest.skipUnless(NATIVE, "the compiled emulator with blit is not active")
class Kernel(unittest.TestCase):
    def check(self, rng, pv, nv, note):
        cols, rows = nv.cols, nv.rows
        src_y0 = rng.randrange(rows)
        nrows = rng.randint(0, rows - src_y0)
        col0 = rng.randrange(cols)
        width = rng.randint(0 if rng.random() < 0.05 else 1, cols - col0)
        if rng.random() < 0.4:
            src_y0, nrows, col0, width = 0, rows, 0, cols
        only = None
        if rng.random() < 0.5:
            only = [rng.randrange(-1, rows + 1) for _ in range(rng.randint(0, rows + 1))]
        scols = width + rng.randint(0, 6)
        srows = nrows + rng.randint(0, 3)
        if scols == 0 or srows == 0:
            scols, srows = max(1, scols), max(1, srows)
        x = rng.randint(0, scols - width)
        y = rng.randint(0, srows - nrows)
        pal = palette(rng)
        dfg, dbg = rng.choice([("text", "winBg"), ("#010203", "#fefefe")])
        ref, got = py_screen(scols, srows), Screen(scols, srows)
        litter(rng, (ref, got))
        ref.begin_frame()
        got.begin_frame()
        reference(ref, pv, x, y, src_y0, nrows, col0, width, only, pal, dfg, dbg)
        done = nv.blit(got.ch, got.fg, got.bg, got.at, y * scols + x, scols, src_y0,
                       nrows, col0, width, only, pal, dfg, dbg)
        self.assertIs(done, True, note)
        for name, a, b in zip("ch fg bg at".split(), lists(ref), lists(got)):
            if a != b:
                i = next(i for i in range(len(a)) if a[i] != b[i])
                self.fail("%s: %s differs at cell %d (%d, %d): reference %r, blit %r; "
                          "rows %d+%d cols %d+%d only %r at (%d, %d) of %dx%d"
                          % (note, name, i, i % scols, i // scols, a[i], b[i], src_y0,
                             nrows, col0, width, only, x, y, scols, srows))

    def test_random_grids_and_clips(self):
        rng = random.Random(20261213)
        for n in range(ROUNDS):
            pv, nv = pair(rng)
            for step in range(rng.randint(1, 6)):
                data = chunk(rng, rng.randint(1, 60))
                pv.feed(data)
                nv.feed(data)
                if rng.random() < 0.3:
                    c, r = rng.randint(2, 40), rng.randint(1, 8)
                    pv.resize(c, r)
                    nv.resize(c, r)
                for _ in range(3):
                    self.check(rng, pv, nv, "round %d step %d" % (n, step))

    def test_wide_glyphs_cut_at_either_edge(self):
        rng = random.Random(7)
        for text in ("漢字漢字漢字", "a漢字b漢c字", "\U0001f600\U0001f600x\U0001f600",
                     "ab❤️cd漢", "é漢ä字"):
            pv, nv = vt.PyVt(12, 2), vt.Vt(12, 2)
            for v in (pv, nv):
                v.feed("\x1b[31m" + text + "\r\n\x1b[44m " + text)
            for col0 in range(12):
                for width in range(1, 12 - col0 + 1):
                    ref, got = py_screen(14, 3), Screen(14, 3)
                    litter(rng, (ref, got))
                    ref.begin_frame()
                    got.begin_frame()
                    x = rng.randint(0, 14 - width)
                    reference(ref, pv, x, 1, 0, 2, col0, width, None, None, "text", "winBg")
                    self.assertTrue(nv.blit(got.ch, got.fg, got.bg, got.at, 14 + x, 14,
                                            0, 2, col0, width, None, None, "text", "winBg"))
                    self.assertEqual(lists(ref), lists(got), (text, col0, width, x))

    def test_a_pane_made_narrower_through_a_wide_glyph(self):
        pv, nv = vt.PyVt(8, 2), vt.Vt(8, 2)
        for v in (pv, nv):
            v.feed("abc漢字漢\r\n漢字漢字")
            v.resize(5, 2)
        for width in range(1, 6):
            ref, got = py_screen(8, 2), Screen(8, 2)
            ref.begin_frame()
            got.begin_frame()
            reference(ref, pv, 1, 0, 0, 2, 0, width, None, None, "text", "winBg")
            self.assertTrue(nv.blit(got.ch, got.fg, got.bg, got.at, 1, 8, 0, 2, 0, width,
                                    None, None, "text", "winBg"))
            self.assertEqual(lists(ref), lists(got), width)

    def test_styles_follow_the_palette_the_defaults_and_a_restore(self):
        pv, nv = vt.PyVt(10, 2), vt.Vt(10, 2)
        for v in (pv, nv):
            v.feed("\x1b[31mred\x1b[0m d \x1b[8mhid\x1b[0;48;5;4;8mhb")
        pal_a = ["#%06x" % (i * 3) for i in range(256)]
        pal_b = ["#%06x" % (i * 5 + 1) for i in range(256)]

        def same(pal, dfg, dbg):
            ref, got = py_screen(10, 2), Screen(10, 2)
            ref.begin_frame()
            got.begin_frame()
            reference(ref, pv, 0, 0, 0, 2, 0, 10, None, pal, dfg, dbg)
            self.assertTrue(nv.blit(got.ch, got.fg, got.bg, got.at, 0, 10, 0, 2, 0, 10,
                                    None, pal, dfg, dbg))
            self.assertEqual(lists(ref), lists(got))
            return got
        s = same(None, "text", "winBg")
        self.assertEqual(s.fg[0], "#cd0000")
        self.assertEqual((s.fg[4], s.bg[4]), ("text", "winBg"))
        self.assertEqual(s.fg[6], "winBg")              # hidden on the default background
        self.assertEqual(same(pal_a, "text", "winBg").fg[0], pal_a[1])
        self.assertEqual(same(pal_b, "text", "winBg").fg[0], pal_b[1])
        self.assertEqual(same(pal_b, "fg2", "bg2").fg[4], "fg2")
        self.assertEqual(same(None, "fg2", "bg2").fg[6], "bg2")
        # another pane's snapshot: the style ids mean other styles now
        other = vt.PyVt(10, 2)
        other.feed("\x1b[32mgreen\x1b[45m on m")
        for v in (pv, nv):
            v.restore(other.snapshot())
        self.assertEqual(same(None, "fg2", "bg2").fg[0], "#00cd00")

    def test_only_and_the_rows_left_alone(self):
        nv = vt.Vt(4, 4)
        nv.feed("aaaa\r\nbbbb\r\ncccc\r\ndddd")
        scr = Screen(6, 6)
        scr.begin_frame()
        scr.fill(0, 0, 6, 6, ".", "text", "winBg")
        self.assertTrue(nv.blit(scr.ch, scr.fg, scr.bg, scr.at, 6 + 1, 6, 1, 3, 1, 2,
                                [3, 1, 3, 0, 9], None, "text", "winBg"))
        rows = ["".join(scr.ch[i * 6:i * 6 + 6]) for i in range(6)]
        self.assertEqual(rows, ["......", ".bb...", "......", ".dd...", "......", "......"])

    def test_what_is_not_done_changes_nothing(self):
        nv = vt.Vt(4, 2)
        nv.feed("abcd\r\nefgh")
        scr = Screen(6, 3)
        scr.begin_frame()
        scr.fill(0, 0, 6, 3, ".", "text", "winBg")
        before = [list(x) for x in lists(scr)]
        b = (scr.ch, scr.fg, scr.bg, scr.at)
        ok = ("text", "winBg")
        for args in (
                b + (0, 6, 0, 3, 0, 4, None, None) + ok,        # a row past the pane
                b + (0, 6, 0, 2, 1, 4, None, None) + ok,        # a column past the pane
                b + (0, 6, -1, 2, 0, 4, None, None) + ok,
                b + (0, 6, 0, 2, -1, 4, None, None) + ok,
                b + (-1, 6, 0, 2, 0, 4, None, None) + ok,       # before the lists
                b + (9, 6, 0, 2, 0, 4, None, None) + ok,        # past their end
                b + (0, 3, 0, 2, 0, 4, None, None) + ok,        # rows over each other
                b + (0, 6, 0, 2, 0, 4, None, None, None, "winBg"),
                b + (0, 6, 0, 2, 0, 4, None, None, "text", None),
                (tuple(scr.ch), scr.fg, scr.bg, scr.at, 0, 6, 0, 2, 0, 4, None, None) + ok,
                (scr.ch, scr.fg[:-1], scr.bg, scr.at, 0, 6, 0, 2, 0, 4, None, None) + ok):
            self.assertIs(nv.blit(*args), False, args[4:])
            self.assertEqual([list(x) for x in lists(scr)], before)
        # nothing to write is done
        self.assertIs(nv.blit(*(b + (0, 6, 0, 0, 0, 4, None, None) + ok)), True)
        self.assertIs(nv.blit(*(b + (0, 6, 0, 2, 0, 4, [], None) + ok)), True)
        self.assertEqual([list(x) for x in lists(scr)], before)

    def test_numbers_that_would_wrap_round_are_not_done(self):
        nv = vt.Vt(4, 6)
        nv.feed("a\r\nb\r\nc\r\nd\r\ne\r\nf")
        scr = Screen(4, 2)
        scr.begin_frame()
        scr.fill(0, 0, 4, 2, ".", "text", "winBg")
        before = [list(x) for x in lists(scr)]
        b = (scr.ch, scr.fg, scr.bg, scr.at)
        ok = ("text", "winBg")
        big = 2 ** 63 - 1
        for args in (
                b + (0, 2 ** 62, 0, 5, 0, 1, [0, 4], None) + ok,   # 4 * 2**62 is 2**64
                b + (0, big, 0, 3, 0, 1, None, None) + ok,
                b + (0, 4, big, 1, 0, 1, None, None) + ok,
                b + (0, 4, 1, big, 0, 1, None, None) + ok,
                b + (0, 4, 0, 1, big, 1, None, None) + ok,
                b + (0, big, 0, 1, 1, big, None, None) + ok,
                b + (big, 4, 0, 1, 0, 1, None, None) + ok):
            self.assertIs(nv.blit(*args), False, args[4:10])
            self.assertEqual([list(x) for x in lists(scr)], before)

    def test_a_palette_entry_of_none_is_the_default_colour(self):
        pv, nv = vt.PyVt(6, 1), vt.Vt(6, 1)
        for v in (pv, nv):
            v.feed("\x1b[31ma\x1b[44mb\x1b[0;8;38;5;2mc\x1b[0;7;38;5;3md")
        pal = [None] * 256
        ref, got = py_screen(6, 1), Screen(6, 1)
        ref.begin_frame()
        got.begin_frame()
        reference(ref, pv, 0, 0, 0, 1, 0, 6, None, pal, "text", "winBg")
        self.assertTrue(nv.blit(got.ch, got.fg, got.bg, got.at, 0, 6, 0, 1, 0, 6,
                                None, pal, "text", "winBg"))
        self.assertEqual(lists(ref), lists(got))
        self.assertEqual(got.fg[:4], ["text", "text", "winBg", "text"])

    def test_the_python_emulator_has_no_kernel(self):
        self.assertFalse(hasattr(vt.PyVt, "blit"))
        src = VtSource(vt.PyVt(4, 2))
        self.assertIs(src.blit([], [], [], [], 0, 4, 2, 4, None), False)


class View(unittest.TestCase):
    """``TerminalView`` with and without the source's ``blit``."""

    COLS, ROWS = 46, 14

    def make(self, cls, rng_seed, use_blit, use_core):
        rng = random.Random(rng_seed)
        v = cls(rng.randint(2, 30), rng.randint(1, 8), history_limit=50)
        src = VtSource(v, palette(rng, empty=False))
        view = TerminalView(0, 0, 1, 1, src)
        object.__setattr__(view, "use_blit", use_blit)
        scr = Screen(self.COLS, self.ROWS)
        scr.use_core = use_core
        return v, src, view, scr

    def frame(self, scr, view, focused):
        scr.begin_frame()
        scr.cursor = None
        scr.cursor_shape = None
        scr.fill(0, 0, scr.cols, scr.rows, "·", "text", "winBg")
        for x, y, g in ((0, 3, "漢"), (20, 5, "字"), (44, 7, "漢"), (10, 0, "\U0001f600")):
            scr.text(x, y, g * 3, "accent", "winBg")
        view.draw(scr, 0.0, None, focused)
        scr.end_frame()

    def test_frames_are_the_same_with_and_without_the_kernel(self):
        rng = random.Random(99)
        calls = [0]
        for n in range(max(1, ROUNDS // 6)):
            seed = rng.randrange(1 << 30)
            pv, psrc, pview, pscr = self.make(vt.PyVt, seed, False, False)
            nv, nsrc, nview, nscr = self.make(vt.Vt, seed, True, True)
            kernel = nsrc.blit

            def counting(*a, _k=kernel):
                done = _k(*a)
                calls[0] += bool(done)
                return done
            nsrc.blit = counting
            for step in range(rng.randint(3, 25)):
                k = rng.random()
                if k < 0.6:
                    data = chunk(rng, rng.randint(1, 40))
                    pv.feed(data)
                    nv.feed(data)
                elif k < 0.7:
                    c, r = rng.randint(2, 30), rng.randint(1, 8)
                    pv.resize(c, r)
                    nv.resize(c, r)
                elif k < 0.8:
                    x, w = rng.randint(0, 20), rng.randint(1, 26)
                    y, h = rng.randint(0, 6), rng.randint(1, 8)
                    for view in (pview, nview):
                        view.x, view.y, view.w, view.h = x, y, w, h
                elif k < 0.87:
                    d = rng.randint(-4, 6)
                    for view in (pview, nview):
                        view.scroll_by(d)
                elif k < 0.95:
                    first = pview.first_line()
                    a = (first + rng.randint(-2, 8), rng.randint(0, 20))
                    b = (first + rng.randint(-2, 8), rng.randint(0, 20))
                    for view in (pview, nview):
                        view.select(a, b)
                else:
                    for view in (pview, nview):
                        view.clear_selection()
                focused = rng.random() < 0.7
                for _ in range(rng.randint(1, 2)):
                    self.frame(pscr, pview, focused)
                    self.frame(nscr, nview, focused)
                    note = "round %d (seed %d) step %d" % (n, seed, step)
                    for name, a, b in zip("ch fg bg at".split(), lists(pscr), lists(nscr)):
                        if a != b:
                            i = next(i for i in range(len(a)) if a[i] != b[i])
                            self.fail("%s: %s differs at (%d, %d): reference %r, got %r"
                                      % (note, name, i % self.COLS, i // self.COLS, a[i], b[i]))
                    self.assertEqual((pscr.cursor, pscr.cursor_shape),
                                     (nscr.cursor, nscr.cursor_shape), note)
                    self.assertEqual(pview.scroll, nview.scroll, note)
        if NATIVE:
            self.assertGreater(calls[0], 20, "the kernel did not run")
        else:
            self.assertEqual(calls[0], 0)

    def test_use_blit_false_never_asks_the_source(self):
        v = vt.Vt(6, 2)
        v.feed("abc")
        src = VtSource(v)
        asked = []
        src.blit = lambda *a: asked.append(a) or False
        view = TerminalView(0, 0, 6, 2, src)
        scr = Screen(8, 3)
        self.frame(scr, view, False)
        self.assertEqual(len(asked), 1)
        self.assertEqual("".join(scr.ch[:6]), "abc   ")     # the view drew the rows
        object.__setattr__(view, "use_blit", False)
        v.feed("d")
        self.frame(scr, view, False)
        self.assertEqual(len(asked), 1)
        self.assertEqual("".join(scr.ch[:6]), "abcd  ")

    def test_a_view_with_its_own_draw_row_never_asks_the_source(self):
        class Marked(TerminalView):
            def _draw_row(self, cells, src, line, x, y, w, sel):
                TerminalView._draw_row(self, cells, src, line, x, y, w, sel)
                cells(x, y, ">", "accent", "winBg")

        v = vt.Vt(6, 2)
        v.feed("abc\r\ndef")
        src = VtSource(v)
        asked = []
        kernel = src.blit
        src.blit = lambda *a: asked.append(a) or kernel(*a)
        view = Marked(0, 0, 6, 2, src)
        scr = Screen(8, 3)
        self.frame(scr, view, False)
        self.assertEqual(asked, [])
        self.assertEqual(["".join(scr.ch[i:i + 6]) for i in (0, 8)], [">bc   ", ">ef   "])


if __name__ == "__main__":
    unittest.main()
