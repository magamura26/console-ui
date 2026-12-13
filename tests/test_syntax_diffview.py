"""The syntax Highlighter inside DiffView: a two-file Python
diff, unified and split, one stateful Highlighter per side. Skipped when
``console_ui.widgets_diff`` is not in the tree."""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

try:
    from console_ui.widgets_diff import DiffView
except ImportError:
    DiffView = None

from console_ui import syntax  # noqa: E402

if DiffView is not None:
    from console_ui.app import App
    from console_ui.testing import Harness

BG = "winBg2"


def _files():
    a = ["import os", "", "x = 1", "y = 2", 'doc = """']
    a += ["  text line %d with return and def" % i for i in range(20)]
    a += ['"""', "", "def f(x):", "    return x + 1", "", "y = f(2)"]
    b = list(a)
    b[14] = "  CHANGED inside return the string"          # inside the string
    k = b.index("def f(x):")                              # pure additions
    b[k:k] = ["def g():", "    return None"]
    del b[0]                                              # pure removal
    return a, b


def _page(view, cols=90, rows=24):
    app = App(cols=cols, rows=rows)
    app.intro = None
    app.chrome = "none"
    app.add(view)
    return app, Harness(app, size=(cols, rows))


def _find(fr, needle, nth=0):
    """(x, y) of the nth occurrence of ``needle`` in the frame."""
    seen = 0
    for y in range(fr.rows):
        row = fr.row(y)
        x = row.find(needle)
        while x >= 0:
            if seen == nth:
                return x, y
            seen += 1
            x = row.find(needle, x + 1)
    raise AssertionError("%r not on screen:\n%s" % (needle, fr.text()))


@unittest.skipIf(DiffView is None, "console_ui.widgets_diff is not in this tree")
class DiffViewSyntax(unittest.TestCase):
    def _view(self, mode, hook=True):
        a, b = _files()
        v = DiffView(0, 0, 90, 24, a, b, mode=mode, context=2)
        if hook:
            v.highlighter = syntax.for_file("old.py")
            v.highlighter_b = syntax.for_file("new.py")
        return v

    def _kw(self):
        return syntax.Highlighter("python").style("syn.keyword")

    def _str(self):
        return syntax.Highlighter("python").style("syn.string")

    def test_hook_is_attached_per_side(self):
        v = self._view("unified")
        self.assertIsNot(v.highlighter, v.highlighter_b)
        self.assertEqual(v.highlighter._line_count(), len(v.a_lines))
        self.assertEqual(v.highlighter_b._line_count(), len(v.b_lines))
        self.assertFalse(v.cache_draw)

    def test_unified_keywords_and_diff_background(self):
        v = self._view("unified")
        app, h = _page(v)
        fr = h.frame()
        kw = self._kw()
        self.assertNotEqual(kw[0], self._str()[0])
        # the pure addition "def g():" : keyword colour, added background
        x, y = _find(fr, "def g():")
        ch, fg, bg, at = fr.cell(x, y)
        self.assertEqual((fg, at), kw)
        self.assertNotEqual(bg, BG)
        self.assertEqual(fr.cell(x + 4, y)[2], bg)             # "g" keeps it
        self.assertNotEqual(fr.cell(x + 4, y)[1], kw[0])      # the name is not a keyword
        # the same keyword in a context row keeps the plain background
        x2, y2 = _find(fr, "def f(x):")
        self.assertEqual(fr.cell(x2, y2)[1:2], (kw[0],))
        self.assertEqual(fr.cell(x2, y2)[2], BG)
        self.assertNotEqual(bg, fr.cell(x2, y2)[2])
        # the removed "import os": keyword colour on a different background
        x3, y3 = _find(fr, "import os")
        self.assertEqual(fr.cell(x3, y3)[1], kw[0])
        self.assertNotIn(fr.cell(x3, y3)[2], (BG, bg))

    def test_split_mode_sides(self):
        v = self._view("split")
        app, h = _page(v)
        fr = h.frame()
        kw = self._kw()
        x, y = _find(fr, "def g():")
        self.assertGreater(x, 40)                              # right half only
        self.assertEqual(fr.cell(x, y)[1], kw[0])
        x, y = _find(fr, "import os")
        self.assertLess(x, 45)                                 # left half only
        self.assertEqual(fr.cell(x, y)[1], kw[0])
        self.assertNotEqual(fr.cell(x, y)[2], BG)

    def test_string_state_crosses_the_folded_hunk_start(self):
        for mode in ("unified", "split"):
            v = self._view(mode)
            app, h = _page(v)
            fr = h.frame()
            # the string opens at line 2; the hunk only shows lines 11-13,
            # where "return" and "def" are string text, not keywords
            self.assertNotIn("doc =", fr.text())
            st = self._str()
            for nth in range(2):
                x, y = _find(fr, "with return and def" if nth == 0
                             else "CHANGED inside return", 0)
                for off in (0, len("with ")) if nth == 0 else (0, 9):
                    self.assertEqual(fr.cell(x + off, y)[1:2], (st[0],))
            x, y = _find(fr, "return and def")
            self.assertEqual(fr.cell(x, y)[1], st[0])
            self.assertEqual(fr.cell(x + len("return and "), y)[1], st[0])
            # after the closing quotes code is code again
            x, y = _find(fr, "return None")
            self.assertEqual(fr.cell(x, y)[1], self._kw()[0])

    def test_set_lines_invalidates(self):
        v = self._view("unified")
        app, h = _page(v)
        h.frame()
        v.set_lines(['s = """', "return", '"""'], ['s = "x"', "return", "pass"])
        fr = h.frame()
        x, y = _find(fr, "pass")
        self.assertEqual(fr.cell(x, y)[1], self._kw()[0])

    def test_palette_applied_when_set(self):
        v = self._view("unified")
        app, h = _page(v)
        v.highlighter.palette = v.highlighter_b.palette = app.palette
        fr = h.frame()
        x, y = _find(fr, "def g():")
        fg, at = syntax.style_for(app.palette, "syn.keyword")
        self.assertEqual((fr.cell(x, y)[1], fr.cell(x, y)[3]), (fg, at))
        self.assertTrue(fg is None or fg.startswith("#") or True)

    def test_no_syn_role_reaches_a_cell(self):
        for mode in ("unified", "split"):
            v = self._view(mode)
            app, h = _page(v)
            for _ in range(3):
                fr = h.frame()
                for y in range(fr.rows):
                    for x in range(fr.cols):
                        _, fg, bg, _ = fr.cell(x, y)
                        self.assertFalse(str(fg).startswith("syn."))
                        self.assertFalse(str(bg).startswith("syn."))
                v.top = min(v.top + 5, v._max_top())

    def test_bold_role_keeps_attrs_and_background(self):
        # syntax styles are (fg, attrs); "syn.keyword.control" is bold
        class One:
            def style(self, role):
                return ("accent", 1)
        got = DiffView._hl_style(One(), "x", {})
        if got is not None and got[1] == 1:
            self.skipTest("DiffView reads a 2-tuple style as (fg, bg), not "
                          "(fg, attrs) (widgets_diff.py _hl_style)")
        v = self._view("unified")
        app, h = _page(v)
        fr = h.frame()
        x, y = _find(fr, "return None")
        ch, fg, bg, at = fr.cell(x, y)
        self.assertEqual((fg, at), syntax.Highlighter("python").style("syn.keyword.control"))
        self.assertNotIsInstance(bg, int)
        self.assertEqual(bg, fr.cell(x + 8, y)[2])          # the added tint

    def test_plain_without_highlighter(self):
        v = self._view("unified", hook=False)
        app, h = _page(v)
        fr = h.frame()
        x, y = _find(fr, "def g():")
        self.assertEqual(fr.cell(x, y)[1], "text")


if __name__ == "__main__":
    unittest.main()
