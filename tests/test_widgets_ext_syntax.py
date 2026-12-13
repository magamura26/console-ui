"""
Syntax highlighting in ``TextView`` (highlighter hook, line-number gutter)
and in ``MarkdownView`` (coloured fenced code): .
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import markdown, markup, syntax  # noqa: E402
from console_ui.screen import BOLD, Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402
from console_ui.widgets_ext import MarkdownView, TextView  # noqa: E402

AMBER, AYU = THEMES["amber"], THEMES["ayu-dark"]
SRC = ["def f(x):", "    return x  # done", "", "class A: pass"]


class App:
    def __init__(self, palette=None):
        self.palette = palette


def draw(widget, palette=AYU, cols=40, rows=12):
    scr = Screen(cols, rows)
    widget.draw(scr, palette, App(palette), False)
    return scr


def cell(scr, x, y):
    i = scr._i(x, y)
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def row_text(scr, y, x0=0, x1=None):
    x1 = scr.cols if x1 is None else x1
    return "".join(scr.ch[scr._i(x, y)] or " " for x in range(x0, x1))


def find(scr, text, y=None):
    """(x, y) of the first occurrence of ``text`` on a screen row."""
    for yy in range(scr.rows) if y is None else [y]:
        k = row_text(scr, yy).find(text)
        if k >= 0:
            return k, yy
    raise AssertionError("%r not on screen" % text)


def role_fg(palette, role):
    return syntax.style_for(palette, role)[0]


class TextViewHighlight(unittest.TestCase):
    def view(self, lines=SRC, **kw):
        kw.setdefault("wrap", False)
        return TextView(0, 0, 40, 12, lines=list(lines),
                        highlighter=syntax.Highlighter("python"), **kw)

    def test_keyword_cells_carry_the_keyword_colour(self):
        tv = self.view()
        scr = draw(tv)
        kw = role_fg(AYU, "syn.keyword")
        x, y = find(scr, "def")
        for k in range(3):
            self.assertEqual(cell(scr, x + k, y)[1], kw)
        # plain text keeps the widget's colour, over the widget's background
        ch, fg, bg, at = cell(scr, x + 3, y)
        self.assertEqual((ch, fg, bg), (" ", "text", "winBg2"))
        x, y = find(scr, "# done")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment"))
        self.assertEqual(cell(scr, x, y)[3], syntax.style_for(AYU, "syn.comment")[1])

    def test_no_highlighter_draws_as_before(self):
        plain = TextView(0, 0, 40, 12, lines=list(SRC), wrap=False)
        scr = draw(plain)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], "text")
        # and the text is the same with the highlighter
        self.assertEqual([row_text(draw(self.view()), r) for r in range(12)],
                         [row_text(scr, r) for r in range(12)])

    def test_language_name_makes_a_highlighter(self):
        tv = TextView(0, 0, 40, 12, lines=list(SRC), highlighter="python")
        self.assertIsInstance(tv.highlighter, syntax.Highlighter)
        x, y = find(draw(tv), "def")
        self.assertEqual(cell(draw(tv), x, y)[1], role_fg(AYU, "syn.keyword"))
        tv.highlighter = None
        self.assertEqual(cell(draw(tv), x, y)[1], "text")

    def test_wrapped_rows_keep_their_colours(self):
        lines = ["x = 1  # a long comment that has to wrap across several rows of text"]
        tv = TextView(0, 0, 22, 8, lines=lines, wrap=True,
                      highlighter=syntax.Highlighter("python"))
        scr = draw(tv, cols=22, rows=8)
        com = role_fg(AYU, "syn.comment")
        rows = [r for r in range(1, 7) if row_text(scr, r, 1, 21).strip()]
        self.assertGreaterEqual(len(rows), 3)
        for r in rows[1:]:      # continuation rows are inside the comment
            words = row_text(scr, r, 1, 21).rstrip()
            x = 1 + len(words) - len(words.lstrip())
            self.assertEqual(cell(scr, x, r)[1], com, row_text(scr, r))
        x, y = find(scr, "x = 1")
        self.assertEqual(cell(scr, x + 4, y)[1], role_fg(AYU, "syn.number"))

    def test_hscroll_window_keeps_colours(self):
        tv = self.view(["    return x  # done"])
        tv.hscroll = 4
        scr = draw(tv)
        x, y = find(scr, "return")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
        tv.hscroll = 14
        scr = draw(tv)
        x, y = find(scr, "# done")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment"))

    def test_search_highlight_and_marks_draw_on_top(self):
        tv = self.view()
        tv.highlight = ["def"]
        scr = draw(tv)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], "hotkey")
        self.assertTrue(cell(scr, x, y)[3] & BOLD)
        self.assertNotEqual(cell(scr, x + 4, y)[1], "hotkey")   # outside the match

    def test_theme_switch_recolours_without_tokenizing(self):
        tv = self.view()
        hl = tv.highlighter
        scr = draw(tv, AYU)
        x, y = find(scr, "def")
        a = cell(scr, x, y)[1]
        n = hl.tokenized
        self.assertGreater(n, 0)
        scr = draw(tv, AMBER)
        self.assertEqual(hl.tokenized, n)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AMBER, "syn.keyword"))
        self.assertNotEqual(cell(scr, x, y)[1], a)
        scr = draw(tv, AYU)
        self.assertEqual(hl.tokenized, n)
        self.assertEqual(cell(scr, x, y)[1], a)

    def test_frames_do_not_tokenize_again(self):
        tv = self.view(["x = %d" % i for i in range(200)])
        draw(tv)
        n = tv.highlighter.tokenized
        for _ in range(3):
            draw(tv)
        self.assertEqual(tv.highlighter.tokenized, n)
        tv.top = 100            # scrolling tokenizes what comes into view only
        draw(tv)
        self.assertLessEqual(tv.highlighter.tokenized - n, 100 + 12)

    def test_no_syn_role_reaches_the_screen(self):
        tv = self.view()
        for pal in (AYU, None):
            scr = Screen(40, 12)
            tv.draw(scr, AYU, App(pal), False)
            self.assertFalse([f for f in scr.fg if f and str(f).startswith("syn.")])

    def test_without_a_palette_roles_are_palette_independent(self):
        tv = self.view()
        scr = Screen(40, 12)
        tv.draw(scr, AYU, App(None), False)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], syntax.style_for(None, "syn.keyword")[0])

    def test_lines_edited_in_place_invalidate(self):
        lines = ["'''", "def f(): pass", "'''", "x = 1"]
        tv = self.view(lines)
        scr = draw(tv)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment.doc"))
        tv.lines[0] = ""                        # the string is gone
        scr = draw(tv)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
        tv.lines[0] = "'''"                     # and back
        scr = draw(tv)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment.doc"))

    def test_lines_inserted_deleted_and_appended(self):
        tv = self.view(["'''", "def f(): pass", "'''", "x = 1"])
        draw(tv)
        tv.lines.insert(0, "y = 2")             # the string moves down
        scr = draw(tv)
        x, y = find(scr, "def")
        self.assertEqual(y, 3)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment.doc"))
        del tv.lines[1]                         # opening quotes deleted
        scr = draw(tv)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
        tv.lines.append("def g(): pass")        # appended: inside the open string
        scr = draw(tv)
        x, y = find(scr, "def g")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment.doc"))
        del tv.lines[2]                         # the quotes that opened it
        scr = draw(tv)
        x, y = find(scr, "def g")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))

    def test_appending_does_not_start_over(self):
        tv = self.view(["x = %d" % i for i in range(300)])
        draw(tv)
        tv.top = 295
        draw(tv)
        n = tv.highlighter.tokenized
        tv.lines.append("y = 1")
        draw(tv)
        self.assertLessEqual(tv.highlighter.tokenized - n, 3)

    def test_random_edits_match_a_fresh_highlight(self):
        import random
        rnd = random.Random(7)
        pool = ["'''", "x = 1", "def f(): pass", '"', '"""', "# c", "", "s = 'a'",
                "    return"]
        lines = [rnd.choice(pool) for _ in range(60)]
        tv = TextView(0, 0, 30, 14, lines=list(lines), wrap=False,
                      highlighter=syntax.Highlighter("python"))
        for step in range(300):
            op = rnd.randrange(7)
            n = len(tv.lines)
            i = rnd.randrange(n) if n else 0
            if op == 0 and n:
                tv.lines[i] = rnd.choice(pool)
            elif op == 1:
                tv.lines.insert(i, rnd.choice(pool))
            elif op == 2 and n > 1:
                del tv.lines[i]
            elif op == 3:
                tv.lines.append(rnd.choice(pool))
            elif op == 4:                       # paste a block
                tv.lines[i:i] = [rnd.choice(pool) for _ in range(rnd.randrange(1, 40))]
            elif op == 5 and n > 25:            # delete a block
                del tv.lines[i:i + rnd.randrange(1, 25)]
            elif op == 6:                       # the same text assigned again
                tv.lines = list(tv.lines)
            tv.top = rnd.randrange(max(1, len(tv.lines) - 10))
            draw(tv, cols=30, rows=16)
            ref = syntax.highlight("\n".join(tv.lines), "python")
            for r in range(tv.top, min(len(tv.lines), tv.top + tv._vis())):
                self.assertEqual(tv.highlighter.spans(r, tv.lines[r]), ref[r],
                                 "step %d op %d line %d" % (step, op, r))

    def test_set_lines_replaces_everything(self):
        tv = self.view(["'''", "a", "'''"])
        draw(tv)
        tv.set_lines(["def f(): pass", "'''", "b", "'''"])
        scr = draw(tv)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
        x, y = find(scr, "b", 3)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.comment.doc"))

    def test_markup_modes_ignore_the_highlighter(self):
        tv = TextView(0, 0, 40, 6, lines=["def [danger]f[-](x)"], markup="tags",
                      highlighter=syntax.Highlighter("python"))
        scr = draw(tv, cols=40, rows=6)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], "text")
        self.assertEqual(tv.highlighter.tokenized, 0)
        tv.markup = "none"           # back to a plain text: coloured again
        tv.set_lines(["def f(x)"])
        scr = draw(tv, cols=40, rows=6)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))

    def test_not_in_the_spec(self):
        tv = TextView(0, 0, 40, 6, lines=["a"], highlighter="python", line_numbers=True)
        d = tv.to_spec()
        self.assertNotIn("highlighter", d)
        self.assertTrue(d["line_numbers"])
        self.assertTrue(Widget.from_spec(d).line_numbers)


class TextViewGutter(unittest.TestCase):
    def test_numbers_left_of_the_text(self):
        tv = TextView(0, 0, 30, 8, lines=list(SRC), wrap=False, line_numbers=True)
        scr = draw(tv, cols=30, rows=8)
        gw = tv._gutter_w()
        self.assertEqual(gw, 4)                         # 3 digits and a separator
        self.assertEqual(row_text(scr, 1, 1, 1 + gw), "  1 ")
        self.assertEqual(row_text(scr, 2, 1, 1 + gw), "  2 ")
        self.assertEqual(row_text(scr, 1, 1 + gw, 10 + gw), "def f(x):")
        self.assertEqual(cell(scr, 3, 1)[1:3], ("textMuted", "winBg2"))
        self.assertEqual(row_text(scr, 5, 1, 1 + gw), "    ")   # below the text

    def test_continuation_rows_are_blank_and_the_text_narrower(self):
        lines = ["alpha beta gamma delta epsilon", "second"]
        plain = TextView(0, 0, 20, 8, lines=lines)
        num = TextView(0, 0, 20, 8, lines=lines, line_numbers=True)
        self.assertEqual(num._inner_w(), plain._inner_w() - 4)
        self.assertGreater(len(num._rows()), len(plain._rows()))
        for row in num._rows():
            self.assertLessEqual(len(row[1]), num._inner_w())
        scr = draw(num, cols=20, rows=8)
        shown = [row_text(scr, r, 1, 5) for r in range(1, 7)]
        first = [i for i, (src, _t) in enumerate(num._rows()) if src == 0]
        self.assertEqual(shown[first[0]], "  1 ")
        for i in first[1:]:
            self.assertEqual(shown[i], "    ")           # continuation rows
        self.assertEqual(shown[len(first)], "  2 ")

    def test_gutter_widens_with_the_line_count(self):
        tv = TextView(0, 0, 30, 4, lines=["x"] * 1200, line_numbers=True, wrap=False)
        self.assertEqual(tv._gutter_w(), 5)
        scr = draw(tv, cols=30, rows=4)
        self.assertEqual(row_text(scr, 1, 1, 6), "   1 ")

    def test_scrolled_numbers_follow_the_text(self):
        tv = TextView(0, 0, 30, 5, lines=["l%d" % i for i in range(40)],
                      line_numbers=True, wrap=False)
        tv.top = 20
        scr = draw(tv, cols=30, rows=5)
        self.assertEqual(row_text(scr, 1, 1, 5), " 21 ")
        self.assertEqual(row_text(scr, 1, 5, 8), "l20")

    def test_gutter_with_highlighter_and_hscroll(self):
        tv = TextView(0, 0, 30, 6, lines=["    return x  # done"], wrap=False,
                      line_numbers=True, highlighter="python")
        tv.hscroll = 4
        scr = draw(tv, cols=30, rows=6)
        self.assertEqual(row_text(scr, 1, 1, 5), "  1 ")
        x, y = find(scr, "return")
        self.assertEqual(x, 5)
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))

    def test_region_clicks_account_for_the_gutter(self):
        tv = TextView(0, 0, 30, 6, lines=["[@a]link[@] text"], markup="tags",
                      line_numbers=True)
        draw(tv, cols=30, rows=6)
        gw = tv._gutter_w()
        self.assertIsNone(tv.region_at(1, 1))                   # the gutter
        self.assertEqual(tv.region_at(1 + gw, 1), "a")
        self.assertEqual(tv.region_at(1 + gw + 3, 1), "a")
        self.assertIsNone(tv.region_at(1 + gw + 5, 1))

    def test_highlight_matches_line_up_with_a_gutter(self):
        tv = TextView(0, 0, 30, 6, lines=["find me here"], highlight=["me"],
                      line_numbers=True)
        scr = draw(tv, cols=30, rows=6)
        x, y = find(scr, "me here")
        self.assertEqual(cell(scr, x, y)[1], "hotkey")
        self.assertEqual(cell(scr, x - 1, y)[1], "text")

    def test_tiny_widget_keeps_a_text_column(self):
        tv = TextView(0, 0, 6, 4, lines=["abc"] * 3, line_numbers=True)
        self.assertGreaterEqual(tv._inner_w(), 1)
        draw(tv, cols=6, rows=4)


FENCE = "intro\n\n```python\ndef f(x):\n    return x  # note\n```\n\nafter\n"


class MarkdownFences(unittest.TestCase):
    def view(self, text=FENCE, w=40, **kw):
        return MarkdownView(0, 0, w, 14, text=text, **kw)

    def test_python_fence_keywords_are_coloured(self):
        mv = self.view()
        scr = draw(mv, AYU, cols=40, rows=14)
        x, y = find(scr, "def")
        for k in range(3):
            ch, fg, bg, at = cell(scr, x + k, y)
            self.assertEqual((fg, bg), (role_fg(AYU, "syn.keyword"), "inputBg"))
        self.assertEqual(cell(scr, x + 3, y)[1:3], ("inputFg", "inputBg"))
        x, y = find(scr, "# note")
        self.assertEqual(cell(scr, x, y)[1:3], (role_fg(AYU, "syn.comment"), "inputBg"))
        # the background still fills the whole row
        self.assertEqual(cell(scr, 38, y)[2], "inputBg")

    def test_unknown_or_missing_info_string_renders_as_before(self):
        for info in ("", "nosuchlanguage", "   ", "text"):
            text = "x\n\n```%s\ndef f(x): return 1  # c\n```\n" % info
            with self.subTest(info=info):
                want = markdown.render(text, 30)
                got = markdown.render(text, 30, syntax=True)
                self.assertEqual(got.rows, want.rows)
                self.assertFalse(got.syntax)
                self.assertEqual(got.rows[2], [(" def f(x): return 1  # c" + " " * 6,
                                                "inputFg", "inputBg", 0)])

    def test_indented_code_stays_plain(self):
        text = "x\n\n    def f(x): return 1\n"
        self.assertEqual(markdown.render(text, 30, syntax=True).rows,
                         markdown.render(text, 30).rows)

    def test_default_render_is_unchanged(self):
        d = markdown.render(FENCE, 30)
        self.assertFalse(d.syntax)
        self.assertEqual(d.rows[2], [(" def f(x):" + " " * 20, "inputFg", "inputBg", 0)])

    def test_the_text_of_the_rows_is_unchanged(self):
        want = [markup.plain(r) for r in markdown.render(FENCE, 30).rows]
        got = [markup.plain(r) for r in markdown.render(FENCE, 30, syntax=True).rows]
        self.assertEqual(got, want)

    def test_palette_free_render_gives_role_names(self):
        d = markdown.render(FENCE, 30, syntax=True)
        self.assertTrue(d.syntax)
        kw = [s for r in d.rows for s in r if s[0] == "def"]
        self.assertEqual(kw, [("def", syntax.style_for(None, "syn.keyword")[0],
                               "inputBg", 0)])
        self.assertFalse([s for r in d.rows for s in r if str(s[1]).startswith("syn.")])

    def test_hard_wrapped_code_keeps_colours_across_the_break(self):
        text = "```python\nx = 12345678  # a comment that is much too long for the row\n```"
        d = markdown.render(text, 16, syntax=True, palette=AYU)
        com = role_fg(AYU, "syn.comment")
        self.assertGreater(len(d.rows), 3)
        self.assertEqual(["".join(s[0] for s in r) for r in d.rows][0], " x = 12345678   ")
        for r in d.rows[1:]:
            body = [s for s in r if s[0].strip()]
            self.assertEqual({s[1] for s in body}, {com})
            self.assertEqual({s[2] for s in r}, {"inputBg"})
        # every row is exactly as wide as the view
        for r in d.rows:
            self.assertEqual(len("".join(s[0] for s in r)), 16)

    def test_attributes_come_from_the_theme(self):
        d = markdown.render(FENCE, 30, syntax=True, palette=AYU)
        com = [s for r in d.rows for s in r if s[0].startswith("# note")]
        self.assertEqual(com[0][3], syntax.style_for(AYU, "syn.comment")[1])

    def test_fence_inside_a_quote_and_a_list(self):
        for text in ("> ```python\n> def f(): pass\n> ```", "- item\n\n  ```python\n  def f(): pass\n  ```"):
            with self.subTest(text=text):
                scr = draw(self.view(text), AYU, cols=40, rows=14)
                x, y = find(scr, "def")
                self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))

    def test_info_string_with_attributes_and_alias(self):
        for info in ("python title=x", "py", "Python"):
            with self.subTest(info=info):
                d = markdown.render("```%s\ndef f(): pass\n```" % info, 30, syntax=True)
                self.assertTrue(d.syntax)

    def test_code_highlight_off(self):
        mv = self.view(code_highlight=False)
        scr = draw(mv, AYU, cols=40, rows=14)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], "inputFg")
        self.assertFalse(mv.to_spec()["code_highlight"])
        self.assertNotIn("code_highlight", self.view().to_spec())

    def test_theme_switch_recolours_without_tokenizing_again(self):
        mv = self.view("```python\ndef f(): pass\n```\n\n" + "```python\nclass A: pass\n```")
        with mock.patch.object(syntax, "highlight", wraps=syntax.highlight) as hl:
            scr = draw(mv, AYU, cols=40, rows=14)
            n = hl.call_count
            x, y = find(scr, "def")
            self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
            draw(mv, AYU, cols=40, rows=14)
            self.assertEqual(hl.call_count, n)              # nothing laid out again
            scr = draw(mv, AMBER, cols=40, rows=14)
            self.assertEqual(cell(scr, x, y)[1], role_fg(AMBER, "syn.keyword"))
            self.assertNotEqual(role_fg(AMBER, "syn.keyword"), role_fg(AYU, "syn.keyword"))
            draw(mv, AYU, cols=40, rows=14)
            self.assertEqual(hl.call_count, n)              # tokens come from the cache

    def test_a_resize_and_a_new_text_lay_out_again(self):
        mv = self.view()
        draw(mv, AYU, cols=40, rows=14)
        mv.w = 30
        scr = draw(mv, AYU, cols=40, rows=14)
        x, y = find(scr, "def")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))
        mv.set_text("```python\nreturn 1\n```")
        scr = draw(mv, AYU, cols=40, rows=14)
        x, y = find(scr, "return")
        self.assertEqual(cell(scr, x, y)[1], role_fg(AYU, "syn.keyword"))

    def test_text_without_coloured_code_never_lays_out_for_a_palette(self):
        mv = self.view("just *words* and\n\n```\nplain\n```")
        draw(mv, AYU, cols=40, rows=14)
        key = mv._cache_key
        rows = mv._styled
        draw(mv, AMBER, cols=40, rows=14)
        self.assertIs(mv._styled, rows)
        self.assertEqual(mv._cache_key, key)

    def test_no_syn_role_reaches_the_screen(self):
        mv = self.view()
        for pal in (AYU, None):
            scr = Screen(40, 14)
            mv.draw(scr, AYU, App(pal), False)
            self.assertFalse([f for f in scr.fg if f and str(f).startswith("syn.")])

    def test_huge_blocks_are_not_coloured(self):
        text = "```python\n" + "x = 1\n" * (markdown.MAX_CODE_LINES + 1) + "```"
        self.assertFalse(markdown.render(text, 20, syntax=True).syntax)


if __name__ == "__main__":
    unittest.main()
