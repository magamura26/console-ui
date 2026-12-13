"""DiffView (console_ui/widgets_diff.py): model, folding, navigation, word
highlight, golden frames and the syntax highlighter hook. Headless."""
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

from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness, assert_frame  # noqa: E402
from console_ui.widgets import REGISTRY, Widget  # noqa: E402
import random  # noqa: E402

from console_ui.widgets_diff import DiffView, diff_rows, line_opcodes  # noqa: E402

SNAP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshots")


def _files():
    a = ["line %d" % i for i in range(30)]
    b = list(a)
    b[5] = "line five changed"
    b[20] = "line 20 x"
    del b[12]
    b.insert(25, "new")
    return a, b


def _page(w, cols=50, rows=14):
    app = App(cols=cols, rows=rows)
    app.intro = None
    app.chrome = "none"
    app.add(w)
    return app, Harness(app, size=(cols, rows))


def _view(mode="unified", **kw):
    a, b = _files()
    kw.setdefault("a_title", "old.txt")
    kw.setdefault("b_title", "new.txt")
    return DiffView(0, 0, 50, 14, a, b, mode=mode, **kw)


class FakeHL:
    def __init__(self):
        self.calls = []
        self.invalidated = []
        self.attached = None

    def attach(self, get_line, line_count):
        self.attached = (get_line, line_count)

    def invalidate(self, index):
        self.invalidated.append(index)

    def spans(self, index, text):
        self.calls.append((index, text))
        if text.startswith("line"):
            return [(0, 4, "syn.keyword")]
        return []

    def style(self, role):
        return {"syn.keyword": "#ff00ff"}.get(role)


class Model(unittest.TestCase):
    def test_registered(self):
        self.assertIs(REGISTRY["diffview"], DiffView)
        self.assertTrue(issubclass(DiffView, Widget))

    def test_rows_unified(self):
        a, b = _files()
        rows, changes, _w = diff_rows(a, b, "unified", 3)
        kinds = [r[0] for r in rows]
        self.assertEqual(kinds.count("d"), 3)       # lines 5, 12, 20 removed
        self.assertEqual(kinds.count("a"), 3)       # five changed, 20 x, new
        self.assertEqual(len(changes), 4)
        self.assertEqual(kinds[0], "f")             # leading fold
        self.assertEqual(rows[0][3][0], 2)

    def test_hunk_headers(self):
        v = _view()
        self.assertEqual(v.hunks()[0], "@@ -3,28 +3,28 @@")

    def test_identical_is_one_fold(self):
        v = DiffView(0, 0, 40, 8, ["a", "b", "c"], ["a", "b", "c"])
        self.assertEqual([r[0] for r in v.rows()], ["f"])
        self.assertEqual(v.change_count(), 0)
        self.assertFalse(v.next_change())

    def test_split_pairs(self):
        a, b = _files()
        rows, _c, _w = diff_rows(a, b, "split", 3)
        kinds = [r[0] for r in rows]
        self.assertIn("x", kinds)
        self.assertEqual(kinds.count("d"), 1)        # the deleted line 12
        self.assertEqual(kinds.count("a"), 1)        # the inserted "new"

    def test_string_input_and_assignment_recomputes(self):
        v = DiffView(0, 0, 40, 8, "a\nb\n", "a\nc\n", context=0)
        self.assertEqual(v.a_lines, ["a", "b"])
        self.assertEqual(v.change_count(), 1)
        v.b_lines = ["a", "b"]
        self.assertEqual(v.change_count(), 0)


class Opcodes(unittest.TestCase):
    def _check(self, a, b, ops):
        i = j = 0
        for tag, i1, i2, j1, j2 in ops:
            self.assertEqual((i1, j1), (i, j))
            if tag == "equal":
                self.assertEqual(a[i1:i2], b[j1:j2])
            else:
                self.assertTrue(i2 > i1 or j2 > j1)
            i, j = i2, j2
        self.assertEqual((i, j), (len(a), len(b)))

    def test_anchored_path_is_a_valid_diff(self):
        rnd = random.Random(7)
        for _ in range(12):
            n = rnd.randint(1500, 2500)
            a = ["l%d" % rnd.randint(0, n // 3) if rnd.random() < 0.3 else "u%d" % i
                 for i in range(n)]
            b = list(a)
            for _k in range(rnd.randint(0, 40)):
                op = rnd.choice("rdi")
                p = rnd.randrange(len(b))
                if op == "r":
                    b[p] = "new%d" % p
                elif op == "d":
                    del b[p]
                else:
                    b.insert(p, "ins%d" % p)
            self._check(a, b, line_opcodes(a, b))

    def test_edges(self):
        big = ["x%d" % i for i in range(2000)]
        for a, b in ((big, []), ([], big), (big, big), (big, big[::-1]),
                     (big, big[1:]), (big, big + ["tail"]), (big, ["head"] + big)):
            self._check(a, b, line_opcodes(a, b))

    def test_same_changes_as_sequencematcher_on_clean_edits(self):
        import difflib
        a = ["line %d" % i for i in range(3000)]
        b = list(a)
        for i in range(10, 3000, 150):
            b[i] = "changed"
        want = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
        self.assertEqual(line_opcodes(a, b), want)


class Folding(unittest.TestCase):
    def test_context_zero_and_big(self):
        a, b = _files()
        rows, _c, _w = diff_rows(a, b, "unified", 0)
        self.assertGreater([r[0] for r in rows].count("f"), 2)
        rows, _c, _w = diff_rows(a, b, "unified", 50)
        self.assertEqual([r[0] for r in rows].count("f"), 0)

    def test_expand_with_enter_and_collapse(self):
        v = _view(context=1)
        _app, h = _page(v)
        folds = [r for r in v.rows() if r[0] == "f"]
        n0 = len(v.rows())
        self.assertTrue(v.on_key("ENTER", _app))
        self.assertEqual(len([r for r in v.rows() if r[0] == "f"]), len(folds) - 1)
        self.assertGreater(len(v.rows()), n0 - 1)         # the fold row became lines
        self.assertTrue(v.on_key("e", _app))
        self.assertEqual([r[0] for r in v.rows()].count("f"), 0)
        self.assertEqual(sum(1 for r in v.rows() if r[0] in "cdax"), 27 + 3 + 3)
        self.assertTrue(v.on_key("c", _app))
        self.assertEqual(len([r for r in v.rows() if r[0] == "f"]), len(folds))

    def test_click_on_fold_expands(self):
        v = _view()
        app, h = _page(v)
        h.frame()
        # row 0 is the title, row 1 the first fold
        self.assertEqual(v.rows()[0][0], "f")
        v.on_click(app, 5, 1)
        self.assertNotEqual(v.rows()[0][0], "f")

    def test_new_text_resets_folds(self):
        v = _view()
        v.expand_all()
        v.a_lines = ["x"] * 20
        self.assertEqual(v._expanded, frozenset())


class Navigation(unittest.TestCase):
    def test_next_prev(self):
        v = _view(context=1)
        app, h = _page(v, rows=8)
        ch = v.changes()
        self.assertEqual(len(ch), 4)
        seen = []
        v.on_change = lambda i, a: seen.append(i)
        self.assertTrue(v.on_key("n", app))
        self.assertEqual(v.current, 0)
        v.on_key("F7", app)
        self.assertEqual(v.current, 1)
        v.on_key("n", app)
        v.on_key("n", app)
        v.on_key("n", app)
        self.assertEqual(v.current, 3)               # clamped at the last change
        self.assertTrue(v.top <= ch[3] < v.top + v._vis())
        v.on_key("p", app)
        v.on_key("SHIFT_F7", app)
        self.assertEqual(v.current, 1)
        self.assertEqual(seen, [0, 1, 2, 3, 2, 1])
        self.assertTrue(v.top <= ch[1] < v.top + v._vis())

    def test_scroll_keys(self):
        v = _view()
        app, h = _page(v, rows=6)
        v.on_key("DOWN", app)
        self.assertEqual(v.top, 1)
        v.on_key("END", app)
        self.assertEqual(v.top, v._max_top())
        v.on_key("HOME", app)
        self.assertEqual(v.top, 0)
        self.assertFalse(v.on_key("x", app))

    def test_toggle_mode(self):
        v = _view()
        v.on_key("m", None)
        self.assertEqual(v.mode, "split")
        v.on_key("m", None)
        self.assertEqual(v.mode, "unified")


class Frames(unittest.TestCase):
    def test_unified_golden(self):
        v = _view("unified")
        app, h = _page(v)
        assert_frame(h.frame(), os.path.join(SNAP, "diffview_unified.txt"))

    def test_split_golden(self):
        v = _view("split")
        app, h = _page(v)
        assert_frame(h.frame(), os.path.join(SNAP, "diffview_split.txt"))

    def test_expanded_golden(self):
        v = _view("unified", context=1)
        v.expand_all()
        v.top = 4
        app, h = _page(v)
        assert_frame(h.frame(), os.path.join(SNAP, "diffview_expanded.txt"))

    def test_colors_come_from_blends_of_roles(self):
        v = _view("unified", a_title=None, b_title=None)
        app, h = _page(v)
        fr = h.frame()
        # row 0 fold, 1 header, then context; find the removed row
        y = [i for i, r in enumerate(v.rows()) if r[0] == "d"][0] - v.top
        self.assertEqual(fr.cell(0, y)[0], " ")
        bg_del = fr.cell(30, y)[2]
        bg_ctx = fr.cell(30, y - 1)[2]
        self.assertNotEqual(bg_del, bg_ctx)
        self.assertTrue(bg_del.startswith("#"))
        yh = [i for i, r in enumerate(v.rows()) if r[0] == "h"][0] - v.top
        self.assertEqual(fr.cell(0, yh)[1], "info")

    def test_word_highlight(self):
        a = ["the quick brown fox jumps"]
        b = ["the quick red fox jumps"]
        v = DiffView(0, 0, 50, 4, a, b, context=0)
        app, h = _page(v, rows=4)
        fr = h.frame()
        rows = v.rows()
        yd = [i for i, r in enumerate(rows) if r[0] == "d"][0]
        ya = [i for i, r in enumerate(rows) if r[0] == "a"][0]
        gut = 2 * 3 + 3
        line = fr.row(yd)
        x = line.index("brown")
        base = fr.cell(gut, yd)[2]
        self.assertNotEqual(fr.cell(x, yd)[2], base)          # changed word tinted
        self.assertEqual(fr.cell(x + 5, yd)[2], base)         # the space after it is not
        self.assertEqual(fr.cell(gut + 2, yd)[2], base)
        xr = fr.row(ya).index("red")
        self.assertNotEqual(fr.cell(xr, ya)[2], fr.cell(gut, ya)[2])

    def test_no_word_highlight_for_unrelated_lines(self):
        v = DiffView(0, 0, 50, 4, ["abcdefgh"], ["12345678"], context=0)
        app, h = _page(v, rows=4)
        fr = h.frame()
        y = [i for i, r in enumerate(v.rows()) if r[0] == "d"][0]
        self.assertEqual(fr.cell(12, y)[2], fr.cell(10, y)[2])

    def test_theme_change_recolours(self):
        v = _view()
        app, h = _page(v)
        f1 = h.frame()
        from console_ui.themes import THEMES
        other = [k for k in THEMES if THEMES[k] is not app.palette][0]
        app.set_theme(other)
        f2 = h.frame()
        self.assertEqual(f1.text(), f2.text())
        self.assertNotEqual(f1.bg, f2.bg)

    def test_hscroll(self):
        a = ["x" * 5 + "ABC"]
        v = DiffView(0, 0, 30, 4, a, ["y" * 5 + "ABC"], context=0)
        app, h = _page(v, rows=4)
        v.left = 5
        fr = h.frame()
        y = [i for i, r in enumerate(v.rows()) if r[0] == "d"][0]
        self.assertTrue(fr.row(y).endswith("ABC") or "ABC" in fr.row(y))
        self.assertNotIn("xxxxx", fr.row(y))


class Hook(unittest.TestCase):
    def test_plain_without_highlighter(self):
        v = _view()
        self.assertIsNone(v.highlighter)
        self.assertTrue(v.cache_draw)

    def test_attach_on_assignment_and_spans(self):
        v = _view("unified", a_title=None, b_title=None)
        hl = FakeHL()
        v.highlighter = hl
        self.assertIsNotNone(hl.attached)
        get_line, count = hl.attached
        self.assertEqual(get_line(3), "line 3")
        self.assertEqual(count(), 30)
        self.assertFalse(v.cache_draw)
        app, h = _page(v)
        fr = h.frame()
        self.assertTrue(hl.calls)
        # indices are line indices of the file, texts are the lines
        for idx, text in hl.calls:
            self.assertTrue(text == "x" or text.startswith(("line", "new")))
        y = [i for i, r in enumerate(v.rows()) if r[0] == "c"][0] - v.top
        gut = 2 * 3 + 3
        self.assertEqual(fr.cell(gut, y)[1], "#ff00ff")        # "line" coloured
        self.assertEqual(fr.cell(gut + 4, y)[1], "text")       # the rest is not
        self.assertEqual(fr.cell(gut, y)[2], fr.cell(gut + 6, y)[2])

    def test_diff_background_survives_highlighting(self):
        v = _view("unified", a_title=None, b_title=None)
        v.highlighter = FakeHL()
        app, h = _page(v)
        fr = h.frame()
        y = [i for i, r in enumerate(v.rows()) if r[0] == "d"][0] - v.top
        gut = 9
        self.assertEqual(fr.cell(gut, y)[1], "#ff00ff")
        self.assertNotEqual(fr.cell(gut, y)[2], "winBg2")

    def test_per_side_highlighters_and_indices(self):
        v = _view("split", a_title=None, b_title=None)
        ha, hb = FakeHL(), FakeHL()
        v.highlighter, v.highlighter_b = ha, hb
        app, h = _page(v)
        h.frame()
        self.assertTrue(ha.calls and hb.calls)
        self.assertIn((5, "line 5"), ha.calls)
        self.assertIn((5, "line five changed"), hb.calls)
        self.assertNotIn((5, "line five changed"), ha.calls)

    def test_shared_highlighter_serves_both_sides(self):
        v = _view("split", a_title=None, b_title=None)
        hl = FakeHL()
        v.highlighter = hl
        app, h = _page(v)
        h.frame()
        self.assertIn((5, "line 5"), hl.calls)
        self.assertIn((5, "line five changed"), hl.calls)

    def test_invalidate_on_new_lines(self):
        v = _view()
        hl = FakeHL()
        v.highlighter = hl
        v.a_lines = ["a", "b"]
        self.assertEqual(hl.invalidated, [0])
        v.b_lines = ["a"]
        self.assertEqual(hl.invalidated, [0, 0])     # b side shares the highlighter

    def test_style_shapes(self):
        class H(FakeHL):
            def style(self, role):
                return ("#112233", "#445566", 1)
        v = _view("unified", a_title=None, b_title=None)
        v.highlighter = H()
        app, h = _page(v)
        fr = h.frame()
        y = [i for i, r in enumerate(v.rows()) if r[0] == "c"][0] - v.top
        self.assertEqual(fr.cell(9, y)[1:], ("#112233", "#445566", 1))

    def test_style_fg_attrs_pair(self):
        # the highlighter protocol: a 2-tuple is (fg, attrs), never (fg, bg)
        class H(FakeHL):
            def style(self, role):
                return ("accent", 1)
        v = _view("unified", a_title=None, b_title=None)
        v.highlighter = H()
        app, h = _page(v)
        fr = h.frame()
        y = [i for i, r in enumerate(v.rows()) if r[0] == "c"][0] - v.top
        plain = _view("unified", a_title=None, b_title=None)
        app2, h2 = _page(plain)
        ch, fg, bg, at = fr.cell(9, y)
        self.assertEqual((fg, at), ("accent", 1))
        self.assertEqual(bg, h2.frame().cell(9, y)[2])

    def test_broken_highlighter_does_not_break_frame(self):
        class Bad:
            def spans(self, i, t):
                raise RuntimeError("boom")

            def style(self, r):
                raise RuntimeError("boom")
        v = _view()
        v.highlighter = Bad()
        app, h = _page(v)
        self.assertIn("line", h.frame().text())


if __name__ == "__main__":
    unittest.main()
