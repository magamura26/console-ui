"""
TextArea syntax highlighting and line numbers, with the
real ``syntax.Highlighter``: a 1 000-edit fuzz (typing, Enter, Backspace,
Delete, selection deletes, multi-line pastes, undo, redo, ``set_text`` and
direct ``lines`` assignments) on a Python document with multi-line strings,
checking after every step that the highlighter's spans for every line equal
a fresh full ``syntax.highlight``; the line-number gutter (widths, continuation
rows, current line, click and caret mapping); selection over tokens; the
palette handed to the highlighter; frames without the feature byte-identical
to the widget before the highlighter hook and E1 (golden hashes).
"""
import hashlib
import os
import random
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

from console_ui.screen import Screen, BOLD  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets_input import TextArea, _common_run  # noqa: E402


class _App:
    """The App attributes TextArea reads."""

    def __init__(self, palette=None):
        self.cols, self.rows = 100, 40
        self.zebra = True
        if palette is not None:
            self.palette = palette


def draw(ta, app=None, focused=True, cols=None, rows=None):
    scr = Screen(cols or ta.x + ta.w + 1, rows or ta.y + ta.h + 1)
    ta.draw(scr, 0.0, app if app is not None else _App(), focused)
    return scr


def cell(scr, x, y):
    i = scr._i(x, y)
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def row_text(scr, y, x0=0, x1=None):
    return "".join(scr.ch[scr._i(x, y)] for x in range(x0, scr.cols if x1 is None else x1))


# ---------------------------------------------------------------------------
# Golden frames: TextArea without a highlighter and without line numbers,
# drawn by the code before the highlighter hook (commit 0a22d8f). The hashes were
# computed there with this very function.
# ---------------------------------------------------------------------------
GOLDEN_TEXT = ("def main(argv):\n"
               "    \"\"\"Doc string that is long enough to wrap around the box.\n"
               "    second line\"\"\"\n"
               "    x = '日本語' + \"tab\\t\"  # comment\n"
               "\n"
               "    return 0")


def golden_frames():
    """sha1 of (ch, fg, bg, at) for a few TextArea configurations."""
    out = []

    def snap(ta, focused):
        scr = Screen(40, 12)
        ta.draw(scr, 0.0, _App(), focused)
        blob = repr((list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)))
        out.append(hashlib.sha1(blob.encode("utf-8")).hexdigest())

    ta = TextArea(1, 1, w=30, h=9, text=GOLDEN_TEXT)            # wrap
    ta.row, ta.col = 1, 20
    snap(ta, True)
    ta.sel_anchor = (0, 4)
    ta.row, ta.col = 3, 10                                      # selection
    snap(ta, True)
    ta = TextArea(2, 0, w=24, h=7, text=GOLDEN_TEXT, wrap=False)
    ta.row, ta.col = 1, 50                                      # hscroll
    snap(ta, True)
    ta.sel_anchor = (1, 30)
    snap(ta, False)
    ta = TextArea(0, 2, w=12, h=4, text=GOLDEN_TEXT, read_only=True)
    snap(ta, False)
    return out


GOLDEN = [                  # golden_frames() at commit 0a22d8f
    "74f3619342bf89de9de92ec61f30114350e2fb5f",
    "f3466e26956d50ae59d76fa9e1e8943217e0acde",
    "c29b7b4f68d0c20e8c4883124c648bef2d3b0ea3",
    "7c1ee1a035e2cc8d57992853c44a425873f15f2c",
    "16764ad50df2507b94c447e0653fd2d42c76cb2d",
]


# ---------------------------------------------------------------------------
def _hl(lang="python"):
    from console_ui import syntax
    return syntax.Highlighter(lang, budget_ms=1e9)


def _reference(ta):
    from console_ui import syntax
    return syntax.highlight(ta.text, "python")


DOC = '''import os

def f(a, b="x"):
    """Docstring
    spanning lines"""
    s = \'\'\'raw
    # not a comment
    \'\'\'
    return a + b  # done

class C:
    x = 1
    y = "two"
'''

ALPHABET = list('abcxyz09 ()=:+.,_') + ['"', "'", "#", "\\", '"""', "'''"]
PASTES = ['"""\n', "x = 1\ny = 2\n", "'''a\nb\n'''", "# c\n\"\"\"\n\n",
          "def g():\n    '''\n    pass\n", "\n\n", "z"]


def _place(ta, rng):
    ta.row = rng.randrange(len(ta.lines))
    ta.col = rng.randint(0, len(ta.lines[ta.row]))


class FuzzTests(unittest.TestCase):
    def _check(self, ta, hl, rng, window=None):
        """Spans of the lines equal a full highlight. ``window`` = (first,
        count) asks for those lines top-down only, as a draw does; else every
        line, top-down or in random order."""
        ref = _reference(ta)
        self.assertEqual(len(ref), len(ta.lines))
        if window is not None:
            order = range(window[0], min(len(ta.lines), window[0] + window[1]))
        else:
            order = list(range(len(ta.lines)))
            if rng.random() < 0.5:
                rng.shuffle(order)
        for i in order:
            got = list(hl.spans(i, ta.lines[i]))
            if got != ref[i]:
                self.fail("line %d %r: %r != %r" % (i, ta.lines[i], got, ref[i]))

    def _fuzz(self, seed, steps, full_every):
        rng = random.Random(seed)
        app = _App(THEMES["syard"])
        ta = TextArea(0, 0, w=50, h=14, text=DOC * 4, line_numbers=True)
        hl = ta.highlighter = _hl()
        counts = {}
        for step in range(steps):
            op = rng.choice(("type", "type", "type", "enter", "backspace",
                             "delete", "seldel", "seltype", "paste", "undo",
                             "redo", "set_text", "assign", "wrap"))
            counts[op] = counts.get(op, 0) + 1
            if op in ("type", "enter", "backspace", "delete", "paste"):
                _place(ta, rng)
            if op == "type":
                for ch in rng.choice(ALPHABET):
                    ta.on_key(ch, app)
            elif op == "enter":
                ta.on_key("ENTER", app)
            elif op == "backspace":
                if rng.random() < 0.4:
                    ta.col = 0              # join with the previous line
                ta.on_key("BACKSPACE", app)
            elif op == "delete":
                if rng.random() < 0.4:
                    ta.col = len(ta.lines[ta.row])   # join with the next line
                ta.on_key("DELETE", app)
            elif op in ("seldel", "seltype"):
                _place(ta, rng)
                anchor = (ta.row, ta.col)
                _place(ta, rng)
                ta.sel_anchor = anchor      # may equal the caret: selects nothing
                if op == "seldel":
                    ta.on_key(rng.choice(("BACKSPACE", "DELETE")), app)
                else:
                    ta.on_key(rng.choice('"\'#x'), app)
            elif op == "paste":
                ta.on_paste(rng.choice(PASTES), app)
            elif op == "undo":
                for _ in range(rng.randint(1, 4)):
                    ta.on_key("CTRL_Z", app)
            elif op == "redo":
                for _ in range(rng.randint(1, 3)):
                    ta.on_key("CTRL_Y", app)
            elif op == "set_text":
                if rng.random() < 0.15:
                    big = DOC * 4
                    ta.set_text(big if rng.random() < 0.5 else big[:rng.randrange(len(big))])
                else:
                    counts[op] -= 1
            elif op == "assign":
                if rng.random() < 0.15:     # outside the keys: noticed by draw
                    lines = list(ta.lines)
                    k = rng.randrange(len(lines))
                    lines[k:k + 1] = ['"""', lines[k]] if rng.random() < 0.5 else []
                    ta.lines = lines or [""]
                    ta.row, ta.col, ta.sel_anchor = 0, 0, None
                    draw(ta, app)
                else:
                    counts[op] -= 1
            elif op == "wrap":
                ta.wrap = not ta.wrap
            if len(ta.lines) > 200:         # keep the document small
                ta.set_text(DOC * 4)
            if rng.random() < 0.5:
                draw(ta, app)               # the draw path asks for visible lines
            # a window somewhere (a scrolled view), then now and then all lines
            self._check(ta, hl, rng, (rng.randrange(len(ta.lines)), 14))
            if full_every and (step % full_every == 0 or step == steps - 1):
                self._check(ta, hl, rng)
        return counts

    def test_fuzz_1000_edits_against_full_highlight(self):
        """Every line checked after every edit."""
        counts = self._fuzz(1235, 1000, 1)        # 1235 hit the stale anchor
        for op in ("type", "enter", "backspace", "delete", "seldel", "seltype",
                   "paste", "undo", "redo", "set_text", "assign"):
            self.assertGreater(counts.get(op, 0), 3, op)    # every kind happened

    def test_fuzz_windows_only(self):
        """Only scrolled windows between rare full checks: a full top-down
        check re-validates every stored state, which could hide a wrong
        line-count shift."""
        for seed in (15, 33, 45):           # these failed before the E1 engine fix
            self._fuzz(seed, 400, 0)
        self._fuzz(2, 400, 50)

    def test_undo_of_trailing_lines(self):
        """Undo that only removes lines at the end: the highlighter must see
        the count change at the right line."""
        app = _App()
        ta = TextArea(0, 0, w=40, h=10, text='a = 1\nb = 2')
        hl = ta.highlighter = _hl()
        ta.row, ta.col = 1, 5
        ta.on_paste('\n"""\nx\ny', app)       # opens a string to the end
        self._check(ta, hl, random.Random(0))
        ta.on_key("CTRL_Z", app)              # removes the three trailing lines
        self.assertEqual(ta.lines, ["a = 1", "b = 2"])
        self.assertEqual(hl._n, 2)
        self._check(ta, hl, random.Random(0))
        ta.row, ta.col = 0, 0
        ta.on_paste('"""\n', app)             # string from the top
        self._check(ta, hl, random.Random(0))
        ta.on_key("CTRL_Z", app)
        ta.on_key("CTRL_Y", app)
        self._check(ta, hl, random.Random(1))

    def test_set_text_resets(self):
        ta = TextArea(0, 0, w=40, h=10, text='"""\n' + "x\n" * 30)
        hl = ta.highlighter = _hl()
        draw(ta)
        self._check(ta, hl, random.Random(0))
        ta.set_text("y = 1\n" * 40)
        for i in range(39, -1, -1):           # bottom-up: no top-down help
            self.assertEqual(list(hl.spans(i, ta.lines[i])), _reference(ta)[i])

    def test_highlighter_keeps_the_frontier_through_a_shift(self):
        """Engine regression found by the fuzz (fixed in E1): an insert above
        the frontier of a half-walked chain must keep that frontier as a
        break, or the early stop trusts stale states after it."""
        from console_ui import syntax
        lines = ["x = %d" % i for i in range(60)]
        hl = _hl()
        hl.attach(lambda i: lines[i], lambda: len(lines))
        for i in range(60):
            hl.spans(i, lines[i])
        lines[40] = 's = """'               # opens a string to the end
        hl.invalidate(40)
        lines[20] = "y = 2"
        hl.invalidate(20)
        hl.spans(40, lines[40])             # walk up to the string, no further
        lines.insert(30, "z = 3")
        hl.invalidate(30)
        ref = syntax.highlight("\n".join(lines), "python")
        self.assertEqual(list(hl.spans(55, lines[55])), ref[55])

    def test_common_run(self):
        a = list("abcdefghij" * 40)
        b = list(a)
        self.assertEqual(_common_run(a, b, len(a)), len(a))
        for k in (0, 1, 15, 16, 17, 100, 399):
            c = list(a)
            c[k] = "#"
            self.assertEqual(_common_run(a, c, len(a)), k)
            self.assertEqual(_common_run(a, c, len(a), True), len(a) - 1 - k)
        self.assertEqual(_common_run(a, a[:5] + ["z"], 6), 5)
        self.assertEqual(_common_run(a, ["z"] + a[-7:], 8, True), 7)


# ---------------------------------------------------------------------------
class DrawTests(unittest.TestCase):
    def test_no_feature_frames_match_golden(self):
        self.assertEqual(golden_frames(), GOLDEN)

    def test_highlighter_without_spans_and_gutter_off_is_identical(self):
        class Empty:
            palette = None

            def spans(self, i, text):
                return []

            def invalidate(self, i):
                pass

            def style(self, role):
                return None

        a = TextArea(1, 1, w=30, h=9, text=GOLDEN_TEXT)
        b = TextArea(1, 1, w=30, h=9, text=GOLDEN_TEXT, line_numbers=False)
        b.highlighter = Empty()
        app = _App(THEMES["syard"])
        sa, sb = draw(a, app), draw(b, app)
        for arr in ("ch", "fg", "bg", "at"):
            self.assertEqual(list(getattr(sa, arr)), list(getattr(sb, arr)))

    def test_tokens_coloured_with_the_app_palette(self):
        from console_ui import syntax
        pal = THEMES["syard"]
        ta = TextArea(0, 0, w=30, h=5, text="def f():\n    return 'x'", wrap=False)
        hl = ta.highlighter = _hl()
        s = draw(ta, _App(pal), focused=False)
        self.assertIs(hl.palette, pal)
        kw_fg, kw_at = syntax.style_for(pal, "syn.keyword")
        self.assertEqual(cell(s, 1, 1)[1], kw_fg)          # "def"
        self.assertEqual(cell(s, 1, 1)[3], kw_at)
        st_fg = syntax.style_for(pal, "syn.string")[0]
        self.assertEqual(cell(s, 13, 2)[1], st_fg)         # 'x'
        self.assertEqual(cell(s, 4, 1)[1], "inputFg")      # the blank
        # without app.palette the palette-independent roles are used
        ta2 = TextArea(0, 0, w=30, h=5, text="def f():")
        ta2.highlighter = _hl()
        s2 = draw(ta2, _App(), focused=False)
        self.assertIsNone(ta2.highlighter.palette)
        self.assertEqual(cell(s2, 1, 1)[1], syntax.style_for(None, "syn.keyword")[0])

    def test_selection_drawn_over_tokens(self):
        pal = THEMES["syard"]
        ta = TextArea(0, 0, w=30, h=5, text="def f():\n    return 1", wrap=False)
        ta.highlighter = _hl()
        ta.sel_anchor = (0, 1)
        ta.row, ta.col = 1, 6
        s = draw(ta, _App(pal), focused=False)
        from console_ui import syntax
        kw = syntax.style_for(pal, "syn.keyword")[0]
        self.assertEqual(cell(s, 1, 1)[1], kw)              # "d" unselected
        for x in (2, 3, 5):
            self.assertEqual(cell(s, x, 1)[1:3], ("selFg", "selBg"))
        for x in range(1, 7):                              # "    re" selected
            self.assertEqual(cell(s, x, 2)[1:3], ("selFg", "selBg"))
        self.assertEqual(cell(s, 7, 2)[1], kw)              # "turn" not
        self.assertNotEqual(cell(s, 7, 2)[2], "selBg")


# ---------------------------------------------------------------------------
class StaleAnchorTests(unittest.TestCase):
    """An anchor on the caret selects nothing; an edit must not leave it
    behind (it went past the end after a line join: IndexError on the next
    key; before typed text it became a phantom selection)."""

    def _ta(self, text, row, col):
        ta = TextArea(0, 0, w=30, h=8, text=text)
        ta.row, ta.col = row, col
        ta.on_key("SHIFT_RIGHT", None)
        ta.on_key("SHIFT_LEFT", None)          # back: anchor == caret
        self.assertEqual(ta.sel_anchor, (row, col))
        self.assertIsNone(ta.selection())
        return ta

    def test_backspace_join_then_type(self):
        app = _App()
        ta = self._ta("ab\ncd\nef", 2, 0)
        ta.on_key("BACKSPACE", app)             # joins line 2 into line 1
        self.assertEqual(ta.lines, ["ab", "cdef"])
        ta.on_key("x", app)
        self.assertEqual(ta.lines, ["ab", "cdxef"])
        self.assertIsNone(ta.selection())

    def test_delete_join_then_type(self):
        app = _App()
        ta = self._ta("ab\ncd\nef", 1, 2)       # end of line 1
        ta.on_key("DELETE", app)                # joins line 2 into line 1
        self.assertEqual(ta.lines, ["ab", "cdef"])
        ta.on_key("BACKSPACE", app)
        self.assertEqual(ta.lines, ["ab", "cef"])

    def test_typing_makes_no_phantom_selection(self):
        app = _App()
        ta = self._ta("hello", 0, 2)
        ta.on_key("x", app)
        ta.on_key("y", app)
        self.assertEqual(ta.lines, ["hexyllo"])
        self.assertIsNone(ta.selection())
        self.assertEqual(ta.copy_text(), "")


# ---------------------------------------------------------------------------
class GutterTests(unittest.TestCase):
    def test_widths(self):
        for n, gw in ((1, 4), (9, 4), (999, 4), (1000, 5), (99999, 6)):
            ta = TextArea(0, 0, w=40, h=6, text="\n".join("x" * n), line_numbers=True)
            ta.lines = ["x"] * n
            self.assertEqual(ta._gutter_w(), gw, n)
            self.assertEqual(ta._inner_w(), 38 - gw)
        off = TextArea(0, 0, w=40, h=6, text="a")
        self.assertEqual((off._gutter_w(), off._inner_w()), (0, 38))

    def test_numbers_and_text_offset(self):
        ta = TextArea(0, 0, w=20, h=6, text="alpha\nbeta\ngamma", line_numbers=True)
        s = draw(ta, focused=False)
        self.assertEqual(row_text(s, 1, 1, 19), "  1 alpha" + " " * 9)
        self.assertEqual(row_text(s, 2, 1, 19), "  2 beta" + " " * 10)
        self.assertEqual(row_text(s, 3, 1, 19), "  3 gamma" + " " * 9)
        self.assertEqual(row_text(s, 4, 1, 19), " " * 18)      # below the text
        self.assertEqual(cell(s, 2, 2)[1], "textMuted")

    def test_current_line(self):
        ta = TextArea(0, 0, w=20, h=6, text="alpha\nbeta\ngamma", line_numbers=True)
        ta.row, ta.col = 1, 2
        s = draw(ta, focused=True)
        ch, fg, bg, at = cell(s, 3, 2)
        self.assertEqual((ch, fg, bg), ("2", "text", "winBg2"))
        self.assertTrue(at & BOLD)
        self.assertFalse(cell(s, 3, 1)[3] & BOLD)
        self.assertEqual(cell(s, 3, 1)[1], "textMuted")
        # the caret is drawn after the gutter: line 1 col 2 -> x = 1 + 4 + 2
        self.assertEqual(cell(s, 7, 2)[0], "t")
        self.assertEqual(cell(s, 7, 2)[2], "accent")

    def test_wrapped_continuation_rows_blank(self):
        ta = TextArea(0, 0, w=14, h=8, text="aaa bbb ccc ddd eee\nx",
                      line_numbers=True)                   # inner 12 - 4 = 8
        s = draw(ta, focused=False)
        self.assertEqual(row_text(s, 1, 1, 5), "  1 ")
        self.assertEqual(row_text(s, 2, 1, 5), "    ")
        self.assertEqual(row_text(s, 3, 1, 5), "    ")
        self.assertEqual(row_text(s, 4, 1, 5), "  2 ")
        self.assertEqual(row_text(s, 1, 5, 13), "aaa bbb ")
        self.assertEqual(row_text(s, 2, 5, 13), "ccc ddd ")

    def test_click_maps_past_the_gutter(self):
        app = _App()
        ta = TextArea(0, 0, w=20, h=6, text="alpha\nbeta", line_numbers=True)
        ta.on_click(app, 1 + 4 + 3, 2)          # "a" of "beta"
        self.assertEqual((ta.row, ta.col), (1, 3))
        ta.on_click(app, 2, 1)                  # on the number: column 0
        self.assertEqual((ta.row, ta.col), (0, 0))
        ta.on_drag(app, 1 + 4 + 2, 2)
        self.assertEqual(ta.selection(), ((0, 0), (1, 2)))
        # horizontal scroll and the gutter together
        wide = TextArea(0, 0, w=14, h=4, text="0123456789abcdefghij", wrap=False,
                        line_numbers=True)          # text 8 columns wide
        wide.row, wide.col = 0, 15
        draw(wide)
        self.assertGreater(wide.hscroll, 0)
        wide.on_click(app, 1 + 4 + 2, 1)
        self.assertEqual(wide.col, wide.hscroll + 2)
        s = draw(wide)
        self.assertEqual(cell(s, 1 + 4 + 2, 1)[0], wide.lines[0][wide.col])

    def test_too_narrow_hides_the_gutter(self):
        ta = TextArea(0, 0, w=6, h=4, text="abc", line_numbers=True)
        self.assertEqual(ta._gutter_w(), 0)
        s = draw(ta, focused=False)
        self.assertEqual(row_text(s, 1, 1, 5), "abc ")

    def test_gutter_with_highlighting(self):
        pal = THEMES["syard"]
        ta = TextArea(0, 0, w=30, h=5, text="def f():\n    pass", line_numbers=True)
        ta.highlighter = _hl()
        s = draw(ta, _App(pal), focused=False)
        from console_ui import syntax
        self.assertEqual(row_text(s, 1, 1, 8), "  1 def")
        self.assertEqual(cell(s, 5, 1)[1], syntax.style_for(pal, "syn.keyword")[0])
        self.assertEqual(cell(s, 3, 1)[1], "text")          # current line
        self.assertEqual(cell(s, 3, 2)[1], "textMuted")

    def test_spec_round_trip(self):
        ta = TextArea(0, 0, w=20, h=5, text="a", line_numbers=True)
        d = ta.to_spec()
        self.assertIs(d["line_numbers"], True)
        self.assertIs(TextArea.from_spec(d).line_numbers, True)
        self.assertIs(TextArea(0, 0).to_spec()["line_numbers"], False)


if __name__ == "__main__":
    unittest.main()
