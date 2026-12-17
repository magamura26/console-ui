"""
``console_ui.markdown``: Markdown laid out as styled rows, and
``widgets_ext.MarkdownView`` that shows them.
"""
import os
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import markdown, markup  # noqa: E402
from console_ui.screen import (BOLD, ITALIC, STRIKE, UNDERLINE, Screen,  # noqa: E402
                               display_width)
from console_ui.widgets import Widget  # noqa: E402
from console_ui.widgets_ext import MarkdownView  # noqa: E402


def rows(src, width=40):
    return [markup.plain(r) for r in markdown.render(src, width).rows]


def span(src, word, width=40):
    """The first span whose text holds ``word``."""
    for row in markdown.render(src, width).rows:
        for s in row:
            if word in s[0]:
                return s
    raise AssertionError("%r not drawn" % word)


class TestInline(unittest.TestCase):
    def test_plain_text_is_itself(self):
        self.assertEqual(rows("just words"), ["just words"])
        self.assertEqual(markdown.render("just words", 40).rows,
                         [[("just words", None, None, 0)]])

    def test_emphasis(self):
        src = "*em* and **strong** and ***both*** and ~~gone~~"
        self.assertEqual(rows(src), ["em and strong and both and gone"])
        self.assertEqual(span(src, "em")[3], ITALIC)
        self.assertEqual(span(src, "strong")[3], BOLD)
        self.assertEqual(span(src, "both")[3], BOLD | ITALIC)
        self.assertEqual(span(src, "gone")[3], STRIKE)

    def test_underscores_work_between_words_only(self):
        src = "_em_ and __strong__ but snake_case_name stays"
        self.assertEqual(rows(src, 60), ["em and strong but snake_case_name stays"])
        self.assertEqual(span(src, "em", 60)[3], ITALIC)
        self.assertEqual(span(src, "strong", 60)[3], BOLD)

    def test_emphasis_nests(self):
        src = "**bold *both* bold**"
        self.assertEqual(rows(src), ["bold both bold"])
        self.assertEqual(span(src, "both")[3], BOLD | ITALIC)
        self.assertEqual(span(src, "bold ")[3], BOLD)

    def test_markers_that_do_not_pair_are_text(self):
        for src in ("2 * 3 * 4", "*unclosed", "**a*", "a ** b", "~single~", "a **** b",
                    "a * b*"):
            self.assertEqual(rows(src), [src], src)

    def test_a_backslash_makes_punctuation_literal(self):
        self.assertEqual(rows("\\*not em\\* and \\[x\\] and \\\\"),
                         ["*not em* and [x] and \\"])
        self.assertEqual(rows("a\\b"), ["a\\b"])

    def test_code_spans(self):
        src = "run `make *all*` now"
        self.assertEqual(rows(src), ["run make *all* now"])
        code = span(src, "make")
        self.assertEqual(code[:3], ("make *all*", "inputFg", "inputBg"))
        self.assertEqual(rows("`` a ` b ``"), ["a ` b"])
        self.assertEqual(rows("a ` b"), ["a ` b"])

    def test_entities(self):
        self.assertEqual(rows("a &amp; b &lt;c&gt; &#65;&#x42; &nosuch;"),
                         ["a & b <c> AB &nosuch;"])

    def test_line_breaks(self):
        self.assertEqual(rows("a\nb"), ["a b"])
        self.assertEqual(rows("a  \nb"), ["a", "b"])
        self.assertEqual(rows("a\\\nb"), ["a", "b"])
        self.assertEqual(rows("a<br>b<br/>c"), ["a", "b", "c"])

    def test_wrapping_keeps_every_word_and_the_width(self):
        src = "one two three four five six seven eight nine ten"
        got = rows(src, 12)
        self.assertEqual(" ".join(got), src)
        self.assertTrue(all(len(r) <= 12 for r in got))

    def test_styles_survive_wrapping(self):
        doc = markdown.render("aaa **bbb ccc** ddd", 7)
        self.assertEqual([markup.plain(r) for r in doc.rows], ["aaa bbb", "ccc ddd"])
        self.assertEqual(doc.rows[0][-1], ("bbb", None, None, BOLD))
        self.assertEqual(doc.rows[1][0], ("ccc", None, None, BOLD))


class TestLinks(unittest.TestCase):
    def test_an_inline_link_is_a_region(self):
        doc = markdown.render("see [the docs](http://x.y/z) now", 40)
        self.assertEqual(markup.plain(doc.rows[0]), "see the docs now")
        self.assertEqual(doc.links, ["http://x.y/z"])
        self.assertEqual(doc.regions, [[("0", 4, 12)]])
        text, fg, _bg, at = doc.rows[0][1]
        self.assertEqual((text, fg, at), ("the docs", "link", UNDERLINE))

    def test_a_title_is_not_part_of_the_address(self):
        self.assertEqual(markdown.render('[t](http://u "the title")', 40).links,
                         ["http://u"])
        self.assertEqual(markdown.render("[t](<http://u v>)", 40).links, ["http://u v"])
        self.assertEqual(markdown.render("[t](http://u/a_(b))", 40).links,
                         ["http://u/a_(b)"])

    def test_link_text_keeps_its_own_style(self):
        src = "[**bold** text](u)"
        self.assertEqual(span(src, "bold")[3], BOLD | UNDERLINE)
        self.assertEqual(span(src, " text")[3], UNDERLINE)
        self.assertEqual(markdown.render(src, 40).regions, [[("0", 0, 9)]])

    def test_links_are_numbered_in_order(self):
        doc = markdown.render("[a](u1) and [b](u2)\n\n[c](u3)", 40)
        self.assertEqual(doc.links, ["u1", "u2", "u3"])
        self.assertEqual(doc.regions, [[("0", 0, 1), ("1", 6, 7)], [], [("2", 0, 1)]])

    def test_a_link_broken_by_wrapping_is_one_region_on_two_rows(self):
        doc = markdown.render("go [one two three](u) on", 10)
        self.assertEqual([markup.plain(r) for r in doc.rows], ["go one two", "three on"])
        self.assertEqual(doc.regions, [[("0", 3, 10)], [("0", 0, 5)]])

    def test_reference_links(self):
        src = "[text][ref], [Ref][] and [ref]\n\n[REF]: http://r 'title'"
        doc = markdown.render(src, 40)
        self.assertEqual([markup.plain(r) for r in doc.rows], ["text, Ref and ref"])
        self.assertEqual(doc.links, ["http://r"] * 3)

    def test_brackets_without_an_address_are_text(self):
        self.assertEqual(rows("[x] and [y][nowhere] and [z]("), ["[x] and [y][nowhere] and [z]("])
        self.assertEqual(markdown.render("[x]", 40).links, [])

    def test_autolinks(self):
        doc = markdown.render("<https://a.b/c> or mail <me@x.org>", 40)
        self.assertEqual(markup.plain(doc.rows[0]), "https://a.b/c or mail me@x.org")
        self.assertEqual(doc.links, ["https://a.b/c", "mailto:me@x.org"])

    def test_bare_addresses(self):
        doc = markdown.render("see https://a.b/c_(d). Then (http://e.f/g) not xhttp://h", 60)
        self.assertEqual(doc.links, ["https://a.b/c_(d)", "http://e.f/g"])
        self.assertEqual(markup.plain(doc.rows[0]),
                         "see https://a.b/c_(d). Then (http://e.f/g) not xhttp://h")

    def test_an_image_is_its_text_linked_to_the_file(self):
        doc = markdown.render("![a chart](img/chart.png) and ![](x.png)", 40)
        self.assertEqual(markup.plain(doc.rows[0]), "a chart and x.png")
        self.assertEqual(doc.links, ["img/chart.png", "x.png"])
        self.assertEqual(doc.rows[0][0][3], UNDERLINE | ITALIC)


class TestBlocks(unittest.TestCase):
    def test_headings(self):
        doc = markdown.render("# Title\n\ntext\n\n## Two\n### Three\n#### Four", 40)
        self.assertEqual([markup.plain(r) for r in doc.rows],
                         ["Title", "═════", "", "text", "", "Two", "───", "", "Three",
                          "", "Four"])
        self.assertEqual(doc.rows[0], [("Title", "accent", None, BOLD)])
        self.assertEqual(doc.rows[8], [("Three", "accent", None, BOLD)])
        self.assertEqual(doc.rows[10], [("Four", None, None, BOLD)])
        self.assertEqual(doc.headings, [(1, "Title", 0), (2, "Two", 5), (3, "Three", 8),
                                        (4, "Four", 10)])

    def test_heading_marks_need_a_space_and_may_be_closed(self):
        self.assertEqual(rows("#hashtag"), ["#hashtag"])
        self.assertEqual(rows("### Closed ###"), ["Closed"])
        self.assertEqual(rows("####### seven"), ["####### seven"])

    def test_underlined_headings(self):
        self.assertEqual(rows("Title\n=====\n\nSub *part*\n---\ntext"),
                         ["Title", "═════", "", "Sub part", "────────", "", "text"])

    def test_a_long_heading_wraps_and_its_rule_fits(self):
        got = rows("# one two three four", 9)
        self.assertEqual(got, ["one two", "three", "four", "═══════"])

    def test_blank_lines_collapse(self):
        self.assertEqual(rows("\n\na\n\n\n\nb\n\n"), ["a", "", "b"])
        self.assertEqual(rows(""), [])
        self.assertEqual(rows("   \n\n"), [])

    def test_fenced_code_is_shown_as_written(self):
        doc = markdown.render("```py\nx = *1*\n\n  y\n```\nafter", 12)
        self.assertEqual([markup.plain(r) for r in doc.rows],
                         [" x = *1*    ", "            ", "   y        ", "", "after"])
        self.assertEqual(doc.rows[0], [(" x = *1*    ", "inputFg", "inputBg", 0)])

    def test_fences(self):
        self.assertEqual(rows("~~~\na\n```\nb\n~~~", 6), [" a    ", " ```  ", " b    "])
        self.assertEqual(rows("````\n```\n````", 6), [" ```  "])
        self.assertEqual(rows("```\nopen to the end", 20), [" open to the end    "])
        self.assertEqual(rows("```\n```", 4), ["    "])
        self.assertEqual(rows("  ```\n  a\n   b\n  ```", 6), [" a    ", "  b   "])

    def test_a_long_code_line_is_broken_not_lost(self):
        got = rows("```\nabcdefghij\n```", 6)
        self.assertEqual(got, [" abcd ", " efgh ", " ij   "])

    def test_indented_code(self):
        self.assertEqual(rows("text\n\n    code *x*\n\n      more\n\nafter", 14),
                         ["text", "", " code *x*     ", "              ",
                          "   more       ", "", "after"])

    def test_block_quotes(self):
        self.assertEqual(rows("> quoted *text*\n> more\n\nafter"),
                         ["│ quoted text more", "", "after"])
        self.assertEqual(rows("> a\n>\n> b"), ["│ a", "│", "│ b"])
        self.assertEqual(rows("> > deep\n> back"), ["│ │ deep", "│", "│ back"])
        self.assertEqual(rows(">no space"), ["│ no space"])
        self.assertEqual(rows("> one two three", 9), ["│ one two", "│ three"])

    def test_rules(self):
        for src in ("---", "***", "___", "- - -", " * * * *"):
            self.assertEqual(rows("a\n\n" + src + "\n\nb", 8), ["a", "", "─" * 8, "", "b"], src)
        self.assertEqual(span("---", "─", 5)[1], "border")

    def test_comments_are_hidden(self):
        self.assertEqual(rows("a\n\n<!-- hidden -->\n\nb\n\n<!--\nmore\n-->\nc"),
                         ["a", "", "b", "", "c"])


class TestLists(unittest.TestCase):
    def test_bullets(self):
        self.assertEqual(rows("- a\n- b\n* c\n+ d"), ["• a", "• b", "• c", "• d"])
        self.assertEqual(span("- a", "•")[1], "accent")

    def test_numbers_count_from_the_first(self):
        self.assertEqual(rows("1. a\n1. b\n1. c"), ["1. a", "2. b", "3. c"])
        self.assertEqual(rows("9) a\n9) b"), [" 9) a", "10) b"])

    def test_nesting(self):
        self.assertEqual(rows("- a\n  - b\n    - c\n      - d\n- e"),
                         ["• a", "  ◦ b", "    ▪ c", "      ▪ d", "• e"])
        self.assertEqual(rows("1. a\n   - b\n2. c"), ["1. a", "   • b", "2. c"])

    def test_a_wrapped_item_hangs_under_its_text(self):
        self.assertEqual(rows("- one two three four\n- five", 11),
                         ["• one two", "  three", "  four", "• five"])

    def test_a_line_without_a_marker_continues_the_item(self):
        self.assertEqual(rows("- a\nb\n- c"), ["• a b", "• c"])

    def test_blank_lines_make_a_list_loose(self):
        self.assertEqual(rows("- a\n\n- b"), ["• a", "", "• b"])
        self.assertEqual(rows("- a\n\n  b\n- c"), ["• a", "", "  b", "", "• c"])

    def test_tasks(self):
        self.assertEqual(rows("- [ ] todo\n- [x] done\n- [X] too\n- [y] no"),
                         ["[ ] todo", "[x] done", "[x] too", "• [y] no"])

    def test_blocks_inside_an_item(self):
        self.assertEqual(rows("- a\n\n  ```\n  code\n  ```\n\n  > q", 10),
                         ["• a", "", "   code   ", "", "  │ q"])

    def test_a_list_ends_at_other_text(self):
        self.assertEqual(rows("- a\n\ntext"), ["• a", "", "text"])
        self.assertEqual(rows("text\n- a"), ["text", "", "• a"])
        self.assertEqual(rows("- a\n1. b"), ["• a", "", "1. b"])

    def test_an_empty_item_keeps_its_marker(self):
        self.assertEqual(rows("-\n- b"), ["•", "• b"])


class TestTables(unittest.TestCase):
    SRC = "| a | b |\n|---|--:|\n| 1 | 22 |\n| 333 | 4 |"

    def test_columns_are_as_wide_as_their_widest_cell(self):
        self.assertEqual(rows(self.SRC), ["a   │  b", "────┼───", "1   │ 22", "333 │  4"])

    def test_the_header_is_bold_and_the_lines_are_border(self):
        doc = markdown.render(self.SRC, 40)
        self.assertEqual(doc.rows[0][0], ("a", None, None, BOLD))
        self.assertEqual(doc.rows[1], [("────┼───", "border", None, 0)])
        self.assertEqual(span(self.SRC, "│")[1], "border")

    def test_alignment(self):
        src = "a|b|c\n:--|:-:|--:\nxxxxx|yyyyy|zzzzz\n1|2|3"
        self.assertEqual(rows(src), ["a     │   b   │     c", "──────┼───────┼──────",
                                     "xxxxx │ yyyyy │ zzzzz", "1     │   2   │     3"])

    def test_cells_are_styled_and_may_hold_a_pipe(self):
        src = "| a | b |\n|---|---|\n| **x** | `p\\|q` |\n| short |"
        self.assertEqual([r.rstrip() for r in rows(src)],
                         ["a     │ b", "──────┼────", "x     │ p|q", "short │"])
        self.assertEqual(span(src, "x")[3], BOLD)

    def test_a_table_wider_than_the_view_wraps_its_cells(self):
        src = ("| name | what it does |\n|---|---|\n"
               "| alpha | the first of the letters we have |\n| b | short |")
        got = rows(src, 24)
        self.assertTrue(all(display_width(r) <= 24 for r in got), got)
        words = " ".join(got).replace("│", " ").split()
        for word in "alpha the first of the letters we have short".split():
            self.assertIn(word, words)
        self.assertGreater(len(got), 4)             # a cell took more than one row

    def test_a_line_with_a_pipe_alone_is_text(self):
        self.assertEqual(rows("a | b"), ["a | b"])
        self.assertEqual(rows("a | b\n---"), ["a | b", "─────"])     # a heading

    def test_a_table_ends_at_a_blank_line(self):
        self.assertEqual(rows(self.SRC + "\n\nafter")[-2:], ["", "after"])


SINK = """# The *kitchen* sink

A paragraph with **bold**, _em_, `code`, a [link](http://example.org/a) and
a bare https://example.org/b address, long enough to wrap a few times.

> A quote with a list:
>
> - one
> - two with `code`

1. first
2. second
   - nested bullet with quite a lot of text in it
   - [x] a task

```python
def f(x):
    return x  # a comment long enough to need breaking somewhere
```

| key | value |
|:----|------:|
| a   | 1     |
| long key name | a long value with words |

Setext
------

* * *

Wide: 日本語のテキスト and ｆｕｌｌｗｉｄｔｈ words.
"""


class TestWidthsAndLimits(unittest.TestCase):
    def test_no_row_is_ever_wider_than_asked(self):
        for width in list(range(1, 30)) + [40, 80, 200]:
            doc = markdown.render(SINK, width)
            self.assertEqual(len(doc.rows), len(doc.regions))
            for row in doc.rows:
                self.assertLessEqual(display_width(markup.plain(row)), width,
                                     (width, markup.plain(row)))

    def test_regions_stay_inside_their_rows(self):
        for width in (3, 10, 33, 80):
            doc = markdown.render(SINK, width)
            for row, regions in zip(doc.rows, doc.regions):
                size = len(markup.plain(row))
                for rid, a, b in regions:
                    self.assertTrue(0 <= a < b <= size)
                    self.assertLess(int(rid), len(doc.links))

    def test_control_characters_never_reach_a_row(self):
        src = ("a\x1b[31mb\x07c\x00\x9b2J\n\n&#27;[2J &#x9b;0m &#7;\n\n"
               "`\x1b]0;t\x07`\n\n```\n\x1b[2J\n```\n\n[x\x1b](http://a\x1bb/&#27;c)\n\n"
               "| \x1b[1m |\n|---|\n| \x08 |\r\nend\rof\x7f")
        doc = markdown.render(src, 30)
        for row in doc.rows:
            for ch in markup.plain(row):
                self.assertFalse(ord(ch) < 32 or 127 <= ord(ch) < 160, repr(markup.plain(row)))
        for url in doc.links:
            self.assertFalse(any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in url), repr(url))
        self.assertEqual(doc.links, ["http://ab/c"])

    def test_tabs_become_spaces(self):
        self.assertEqual(rows("-\titem"), ["• item"])
        self.assertEqual(rows("\tcode", 8), [" code   "])
        self.assertEqual(rows("```\na\tb\n```", 9), [" a   b   "])

    def test_deep_nesting_stops_instead_of_recursing(self):
        for src in ("> " * 400 + "x", "".join("  " * i + "- a\n" for i in range(300)),
                    "*" * 3 + "a " * 5 + "**b " * 400, "[" * 300 + "x" + "](u)" * 300):
            doc = markdown.render(src, 20)
            self.assertTrue(doc.rows)
            self.assertTrue(all(display_width(markup.plain(r)) <= 20 for r in doc.rows))

    def test_hostile_text_is_read_in_linear_time(self):
        cases = {
            "stars": "*a " * 20000,
            "mixed stars": "*a **b ***c " * 6000,
            "underscores": "_a " * 20000,
            "brackets": "[" * 30000 + "]" * 30000,
            "open brackets": "[a](" * 20000,
            "ticks": " ".join("`" * (i % 50 + 1) for i in range(20000)),
            "tildes": "~~a " * 20000,
            "entities": "&amp" * 20000 + "&#" * 20000,
            "angles": "<a" * 30000,
            "urls": "http://a" + ")" * 60000,
            "pipes": "|" * 20000 + "\n" + "|-" * 20000,
            "quotes": ">" * 20000,
            "one line": "word " * 60000,
            "one word": "x" * 300000,
            "one wide word": "日本語" * 50000,
            "blanks": "# a" + " " * 100000 + "b\n\n[a](x" + " " * 100000 + "y",
        }
        for name, src in cases.items():
            started = time.time()
            markdown.render(src, 40)
            self.assertLess(time.time() - started, 5.0, name)

    def test_slug(self):
        self.assertEqual(markdown.slug("Getting Started: the *Basics*!"),
                         "getting-started-the-basics")
        self.assertEqual(markdown.slug("  A_b  c-d "), "a_b--c-d")


def _draw(view):
    scr = Screen(view.w + 2, view.h + 2)
    view.draw(scr, {}, None, True)
    return scr


def _text(scr, view, r):
    dx, dy, cw, _ch = view.frame_inset()
    at = (view.y + dy + r) * scr.cols + view.x + dx
    return "".join(c or " " for c in scr.ch[at:at + cw]).rstrip()


class TestMarkdownView(unittest.TestCase):
    SRC = ("# Guide\n\nSee [the docs](http://docs) and [more](http://more).\n\n"
           + "\n\n".join("Paragraph %d." % i for i in range(12))
           + "\n\n## Last Part\n\nBack to the [top](#guide).")

    def _view(self, **kw):
        return MarkdownView(0, 0, 44, 10, text=self.SRC, **kw)

    def test_it_shows_the_rendered_text(self):
        view = self._view()
        scr = _draw(view)
        self.assertEqual([_text(scr, view, r) for r in range(4)],
                         ["Guide", "═════", "", "See the docs and more."])
        dx, dy = view.frame_inset()[:2]
        self.assertEqual(scr.fg[(dy + 3) * scr.cols + dx + 4], "link")

    def test_it_lays_out_again_at_a_new_width(self):
        view = self._view()
        many = len(view._rows())
        view.w = 13
        self.assertGreater(len(view._rows()), many)
        scr = _draw(view)
        self.assertEqual(_text(scr, view, 3), "See the")

    def test_links_and_headings_are_listed(self):
        view = self._view()
        view._rows()
        self.assertEqual(view.links, ["http://docs", "http://more", "#guide"])
        self.assertEqual([(lv, text) for lv, text, _row in view.headings],
                         [(1, "Guide"), (2, "Last Part")])

    def test_stepping_marks_a_link_and_enter_follows_it(self):
        got = []
        view = self._view(on_link=lambda url, app: got.append((url, app)))
        self.assertEqual(view.marked_link(), None)
        view.on_key("]", "app")
        self.assertEqual(view.marked_link(), "http://docs")
        view.on_key("]", "app")
        self.assertTrue(view.on_key("ENTER", "app"))
        self.assertEqual(got, [("http://more", "app")])

    def test_a_click_follows_a_link(self):
        got = []
        view = self._view(on_link=lambda url, app: got.append(url))
        _draw(view)
        dx, dy = view.frame_inset()[:2]
        view.on_click("app", dx + 5, dy + 3)
        self.assertEqual(got, ["http://docs"])
        view.on_click("app", dx + 1, dy + 3)
        self.assertEqual(got, ["http://docs"])

    def test_a_link_to_a_heading_scrolls_there(self):
        got = []
        view = self._view(on_link=lambda url, app: got.append(url))
        view.on_key("[", None)                      # the last link: [top](#guide)
        self.assertGreater(view.top, 0)
        self.assertTrue(view.on_key("ENTER", None))
        self.assertEqual(view.top, 0)
        self.assertEqual(got, [])                   # handled here, not reported

    def test_scroll_to_heading(self):
        view = self._view()
        self.assertTrue(view.scroll_to_heading("Last Part"))
        row = view.headings[1][2]
        self.assertEqual(view.top, min(row, len(view._rows()) - view.frame_inset()[3]))
        self.assertTrue(view.scroll_to_heading("#guide"))
        self.assertEqual(view.top, 0)
        self.assertTrue(view.scroll_to_heading(1))
        self.assertGreater(view.top, 0)
        self.assertFalse(view.scroll_to_heading("nowhere"))
        self.assertFalse(view.scroll_to_heading(7))

    def test_set_text_starts_again(self):
        view = self._view()
        view.on_key("]", None)
        view.top = 5
        view.set_text("new *text*")
        self.assertEqual((view.top, view.marked), (0, []))
        self.assertEqual(_text(_draw(view), view, 0), "new text")
        self.assertEqual(view.links, [])

    def test_search_works_on_the_shown_text(self):
        view = self._view(highlight=["Paragraph 9"])
        view.find_next()
        self.assertGreater(view.top, 0)

    def test_as_a_widget(self):
        view = self._view()
        self.assertEqual(view.stretch, "both")
        self.assertEqual(view.min_wh, (3, 3))
        self.assertTrue(view.focusable)

    def test_spec_round_trip(self):
        view = MarkdownView(1, 2, 30, 8, text="@ starts *with* an at", title="Notes")
        d = view.to_spec()
        self.assertEqual(d["kind"], "markdown")
        self.assertNotIn("lines", d)
        again = Widget.from_spec(d)
        self.assertEqual(again.text, "@ starts *with* an at")
        self.assertEqual(again.title, "Notes")
        self.assertEqual(again.to_spec(), d)

    def test_an_empty_view_draws(self):
        view = MarkdownView(0, 0, 20, 5)
        _draw(view)
        self.assertEqual(view.region_ids(), [])
        self.assertFalse(view.on_key("]", None))

    def test_row_of_line_follows_the_width(self):
        view = self._view()
        last = self.SRC.split("\n").index("## Last Part")
        plain = [text for _, text in view._rows()]
        self.assertEqual(plain[view.row_of_line(last)], "Last Part")
        view.w = 13
        plain = [text for _, text in view._rows()]
        self.assertEqual(plain[view.row_of_line(last)], "Last Part")


class TestSourceRows(unittest.TestCase):
    def test_block_starts_map_to_their_first_row(self):
        src = "# Title\n\npara one\n\n```\na\nb\nc\n```\n\n- x\n- y\n"
        doc = markdown.render(src, 40)
        text = [markup.plain(r) for r in doc.rows]
        lines = src.split("\n")
        self.assertEqual(text[doc.row_of_line(0)], "Title")
        self.assertEqual(text[doc.row_of_line(2)].strip(), "para one")
        self.assertEqual(text[doc.row_of_line(6)].strip(), "b")
        self.assertIn("x", text[doc.row_of_line(lines.index("- x"))])

    def test_reference_lines_keep_the_numbering(self):
        src = "[a]: http://a\n\n# One\n\ntext\n\n[b]: http://b\n\n# Two\n"
        doc = markdown.render(src, 40)
        text = [markup.plain(r) for r in doc.rows]
        self.assertEqual(text[doc.row_of_line(2)], "One")
        self.assertEqual(text[doc.row_of_line(8)], "Two")

    def test_out_of_range_lines_are_clamped(self):
        doc = markdown.render("# A\n\nb\n", 20)
        self.assertEqual(doc.row_of_line(-5), 0)
        self.assertEqual(doc.row_of_line(999), len(doc.rows) - 1)
        self.assertEqual(markdown.render("", 20).row_of_line(3), 0)


if __name__ == "__main__":
    unittest.main()
