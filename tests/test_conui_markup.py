"""
``console_ui.markup``: inline colour tags and ANSI text as styled spans,
``Screen.text_spans``, and the widgets that use them (``Label`` and
``TextView`` with ``markup``).

A span is ``(text, fg, bg, at)``; ``fg`` / ``bg`` are a theme role, a
``#rrggbb`` literal or None for the default.
"""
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

from console_ui import markup  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.markup import cut, escape, from_ansi, parse, plain, strip, wrap  # noqa: E402
from console_ui.screen import BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, Screen  # noqa: E402
from console_ui.widgets import Label, Widget  # noqa: E402
from console_ui.widgets_ext import TextView  # noqa: E402

ESC = chr(27)


def _sgr(*codes):
    return ESC + "[" + ";".join(str(c) for c in codes) + "m"


class TestParse(unittest.TestCase):
    def test_plain_text_is_one_default_span(self):
        self.assertEqual(parse("hello"), [("hello", None, None, 0)])
        self.assertEqual(parse(""), [])

    def test_a_role_tag_colours_what_follows(self):
        self.assertEqual(parse("a [accent]b[-] c"),
                         [("a ", None, None, 0), ("b", "accent", None, 0),
                          (" c", None, None, 0)])

    def test_foreground_background_and_flags(self):
        self.assertEqual(parse("[danger:winBg2:bu]x"),
                         [("x", "danger", "winBg2", BOLD | UNDERLINE)])
        self.assertEqual(parse("[#ff0000:#001122]x"), [("x", "#ff0000", "#001122", 0)])
        self.assertEqual(parse("[#f00]x"), [("x", "#f00", None, 0)])

    def test_every_flag_letter(self):
        self.assertEqual(parse("[::bdiurs]x")[0][3],
                         BOLD | DIM | ITALIC | UNDERLINE | REVERSE | STRIKE)

    def test_an_empty_field_keeps_what_was_set(self):
        self.assertEqual(parse("[accent:winBg2:b]a[::i]b[:selBg]c"),
                         [("a", "accent", "winBg2", BOLD),
                          ("b", "accent", "winBg2", ITALIC),
                          ("c", "accent", "selBg", ITALIC)])

    def test_a_dash_resets_one_field_or_everything(self):
        self.assertEqual(parse("[accent:winBg2:b]a[-:-:-]b"),
                         [("a", "accent", "winBg2", BOLD), ("b", None, None, 0)])
        self.assertEqual(parse("[accent:winBg2:b]a[-]b")[1], ("b", None, None, 0))
        self.assertEqual(parse("[accent:winBg2:b]a[-::]b")[1], ("b", None, "winBg2", BOLD))

    def test_a_doubled_bracket_is_a_literal_one(self):
        self.assertEqual(parse("[[accent]"), [("[accent]", None, None, 0)])
        self.assertEqual(parse("a [[ b"), [("a [ b", None, None, 0)])

    def test_brackets_that_are_not_tags_stay_text(self):
        for text in ("[OK]", "[1]", "list[0]", "[foo:bar]", "[accent:nope]",
                     "[::xyz]", "[accent:winBg:b:extra]", "[", "a [unclosed",
                     "[]", "[ accent ]", "[#12]", "[#gggggg]"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), [(text, None, None, 0)])

    def test_adjacent_tags_leave_no_empty_spans(self):
        self.assertEqual(parse("[accent][danger]x[-][-]"), [("x", "danger", None, 0)])


class TestStripAndEscape(unittest.TestCase):
    def test_strip_removes_tags_and_unescapes(self):
        self.assertEqual(strip("a [accent::b]b[-] [[c]"), "a b [c]")
        self.assertEqual(strip("[OK] done"), "[OK] done")

    def test_escaped_text_parses_back_to_itself(self):
        for text in ("[accent]", "a[b]c", "[[", "[", "x [-] y", "[::b]bold?", "plain"):
            with self.subTest(text=text):
                self.assertEqual(strip(escape(text)), text)
                self.assertEqual(plain(parse(escape(text))), text)
                self.assertTrue(all(s[1:] == (None, None, 0) for s in parse(escape(text))))


class TestAnsi(unittest.TestCase):
    def test_plain_text(self):
        self.assertEqual(from_ansi("hello"), [("hello", None, None, 0)])

    def test_basic_and_bright_colours(self):
        spans = from_ansi(_sgr(31) + "red" + _sgr(0) + " " + _sgr(92, 44) + "x")
        self.assertEqual(spans, [("red", "#cd0000", None, 0), (" ", None, None, 0),
                                 ("x", "#00ff00", "#0000ee", 0)])

    def test_256_and_truecolor(self):
        self.assertEqual(from_ansi(_sgr(38, 5, 196) + "a" + _sgr(48, 2, 1, 2, 3) + "b"),
                         [("a", "#ff0000", None, 0), ("b", "#ff0000", "#010203", 0)])
        colon = ESC + "[38:2::10:20:30m" + "c"
        self.assertEqual(from_ansi(colon), [("c", "#0a141e", None, 0)])

    def test_attributes_on_and_off(self):
        spans = from_ansi(_sgr(1, 4) + "a" + _sgr(22) + "b" + _sgr(24, 3, 7, 9, 2) + "c"
                          + _sgr(23, 27, 29) + "d")
        self.assertEqual([s[3] for s in spans],
                         [BOLD | UNDERLINE, UNDERLINE, ITALIC | REVERSE | STRIKE | DIM, DIM])

    def test_default_colour_codes_and_bare_reset(self):
        spans = from_ansi(_sgr(31, 42) + "a" + _sgr(39) + "b" + _sgr(49) + "c"
                          + _sgr(1) + ESC + "[m" + "d")
        # c and d share a style (bold was set and reset with no text between)
        self.assertEqual(spans, [("a", "#cd0000", "#00cd00", 0), ("b", None, "#00cd00", 0),
                                 ("cd", None, None, 0)])

    def test_other_escape_sequences_are_dropped(self):
        text = (ESC + "[2J" + ESC + "[10;5H" + "a" + ESC + "]0;title" + chr(7) + "b"
                + ESC + "[?25l" + "c" + ESC + "(B" + "d" + ESC + "]8;;http://x" + ESC + "\\" + "e")
        self.assertEqual(plain(from_ansi(text)), "abcde")

    def test_control_characters_never_come_through(self):
        text = "a" + chr(7) + chr(8) + "b" + chr(13) + chr(0) + "c" + chr(155) + "31m" + ESC
        out = plain(from_ansi(text))
        self.assertTrue(all(ord(c) >= 32 and not 127 <= ord(c) < 160 for c in out), repr(out))
        self.assertEqual(out[:3], "abc")

    def test_tabs_become_spaces_up_to_the_next_stop(self):
        self.assertEqual(plain(from_ansi("a\tb")), "a       b")
        self.assertEqual(plain(from_ansi("12345678\tx")), "12345678        x")

    def test_a_malformed_colour_sequence_is_ignored(self):
        self.assertEqual(from_ansi(_sgr(38, 5) + "a" + _sgr(38, 2, 1) + "b" + _sgr(38, 9, 1) + "c"),
                         [("abc", None, None, 0)])


class TestSpansAsText(unittest.TestCase):
    SPANS = [("ab ", "accent", None, 0), ("cde f", None, None, BOLD), ("gh", "danger", None, 0)]

    def test_plain(self):
        self.assertEqual(plain(self.SPANS), "ab cde fgh")

    def test_cut_takes_a_window_of_characters(self):
        self.assertEqual(cut(self.SPANS, 1, 6),
                         [("b ", "accent", None, 0), ("cde", None, None, BOLD)])
        self.assertEqual(cut(self.SPANS, 8, 99), [("gh", "danger", None, 0)])
        self.assertEqual(cut(self.SPANS, 3, 3), [])
        self.assertEqual(cut(self.SPANS, 0, 99), self.SPANS)

    def test_wrap_keeps_the_styles_across_lines(self):
        lines = wrap(self.SPANS, 6)
        self.assertEqual([plain(ln) for ln in lines], ["ab cde", "fgh"])
        self.assertEqual(lines[0], [("ab ", "accent", None, 0), ("cde", None, None, BOLD)])
        self.assertEqual(lines[1], [("f", None, None, BOLD), ("gh", "danger", None, 0)])

    def test_wrap_matches_the_plain_text_wrapper(self):
        from console_ui.forms import _wrap
        text = "the quick  brown fox jumps over a_very_long_unbreakable_token again"
        spans = parse("[accent]the quick[-]  brown [::b]fox jumps[-] over "
                      "a_very_long_unbreakable_token again")
        for width in (4, 7, 10, 16, 80):
            with self.subTest(width=width):
                self.assertEqual([plain(ln) for ln in wrap(spans, width)], _wrap(text, width))

    def test_wrap_of_nothing_is_one_empty_line(self):
        self.assertEqual(wrap([], 10), [[]])


class TestScreenTextSpans(unittest.TestCase):
    def _cells(self, scr, y, x0, x1):
        return [(scr.ch[y * scr.cols + x], scr.fg[y * scr.cols + x],
                 scr.bg[y * scr.cols + x], scr.at[y * scr.cols + x]) for x in range(x0, x1)]

    def test_each_span_gets_its_own_style(self):
        scr = Screen(12, 2)
        n = scr.text_spans(1, 0, [("ab", "accent", None, 0), ("c", None, "selBg", BOLD)],
                           "text", "winBg")
        self.assertEqual(n, 3)
        self.assertEqual(self._cells(scr, 0, 1, 4),
                         [("a", "accent", "winBg", 0), ("b", "accent", "winBg", 0),
                          ("c", "text", "selBg", BOLD)])

    def test_default_attributes_are_added_to_the_span(self):
        scr = Screen(6, 1)
        scr.text_spans(0, 0, [("a", None, None, UNDERLINE)], "text", "winBg", BOLD)
        self.assertEqual(scr.at[0], BOLD | UNDERLINE)

    def test_clip_limits_the_columns_drawn(self):
        scr = Screen(12, 1)
        scr.fill(0, 0, 12, 1, "~", "text", "winBg")
        n = scr.text_spans(0, 0, [("abc", None, None, 0), ("defgh", "accent", None, 0)],
                           "text", "winBg", clip=5)
        self.assertEqual(n, 5)
        self.assertEqual("".join(scr.ch), "abcde~~~~~~~")

    def test_wide_glyphs_count_two_columns(self):
        scr = Screen(8, 1)
        n = scr.text_spans(0, 0, [("世", None, None, 0), ("x", "accent", None, 0)], "text", "winBg")
        self.assertEqual(n, 3)
        self.assertEqual(scr.ch[0:3], ["世", "", "x"])
        self.assertEqual(scr.fg[2], "accent")


def _draw(w, cols, rows):
    app = App(cols=cols, rows=rows)
    app.intro = None
    scr = Screen(cols, rows)
    w.draw(scr, app.palette, app, False)
    return scr


class TestLabelMarkup(unittest.TestCase):
    def test_width_is_the_text_without_tags(self):
        lab = Label(0, 0, "[accent]Name[-]: [::b]x", markup=True)
        self.assertEqual(lab.w, 7)
        self.assertEqual(lab.cache_rect(), (0, 0, 7, 1))

    def test_tags_colour_the_cells(self):
        scr = _draw(Label(1, 0, "[accent]ab[-]c[::b]d", markup=True), 8, 1)
        self.assertEqual("".join(scr.ch[1:5]), "abcd")
        self.assertEqual(scr.fg[1:5], ["accent", "accent", "label", "label"])
        self.assertEqual(scr.at[1:5], [0, 0, 0, BOLD])

    def test_without_markup_brackets_are_text(self):
        lab = Label(0, 0, "[accent]x")
        self.assertEqual(lab.w, 9)
        self.assertEqual("".join(_draw(lab, 10, 1).ch[0:9]), "[accent]x")

    def test_changing_the_text_reparses(self):
        lab = Label(0, 0, "[accent]a", markup=True)
        _draw(lab, 8, 1)
        lab.text_ = "[danger]b"
        scr = _draw(lab, 8, 1)
        self.assertEqual((scr.ch[0], scr.fg[0]), ("b", "danger"))

    def test_spec_round_trip(self):
        lab = Label(2, 3, "[accent]hi", markup=True)
        again = Widget.from_spec(lab.to_spec())
        self.assertTrue(again.markup)
        self.assertEqual(again.to_spec(), lab.to_spec())
        self.assertFalse(Widget.from_spec(Label(0, 0, "x").to_spec()).markup)

    def test_the_draw_cache_and_an_uncached_twin_agree(self):
        def frame(app):
            app._compose(app.screen)
            return list(app.screen.ch), list(app.screen.fg), list(app.screen.at)

        apps = []
        for cache in (True, False):
            app = App(cols=30, rows=6)
            app.intro = None
            app.widget_cache = cache
            app.lab = app.add(Label(2, 2, "[accent]one[-] two", markup=True))
            apps.append(app)
        self.assertEqual(frame(apps[0]), frame(apps[1]))
        for app in apps:
            app.lab.text_ = "[danger::b]three"
        self.assertEqual(frame(apps[0]), frame(apps[1]))
        self.assertEqual(frame(apps[0]), frame(apps[1]))


class TestTextViewMarkup(unittest.TestCase):
    def test_tags_colour_the_rows(self):
        tv = TextView(0, 0, 20, 4, lines=["[accent]ab[-] cd", "plain"], markup=True)
        scr = _draw(tv, 22, 5)
        row = 1 * 22
        self.assertEqual("".join(scr.ch[row + 1:row + 6]), "ab cd")
        self.assertEqual(scr.fg[row + 1:row + 4], ["accent", "accent", "text"])
        self.assertEqual("".join(scr.ch[2 * 22 + 1:2 * 22 + 6]), "plain")

    def test_wrapping_counts_only_visible_text(self):
        tv = TextView(0, 0, 8, 5, lines=["[accent]abc def[-] [::b]ghi"], markup=True)
        scr = _draw(tv, 10, 6)
        self.assertEqual("".join(scr.ch[10 + 1:10 + 7]), "abc   ")
        self.assertEqual("".join(scr.ch[20 + 1:20 + 7]), "def   ")
        self.assertEqual("".join(scr.ch[30 + 1:30 + 7]), "ghi   ")
        self.assertEqual(scr.fg[20 + 1], "accent")
        self.assertEqual(scr.at[30 + 1], BOLD)

    def test_sideways_scrolling_keeps_the_styles(self):
        tv = TextView(0, 0, 8, 3, lines=["[accent]abcdef[danger]ghijkl"], markup=True, wrap=False)
        tv.hscroll = 4
        scr = _draw(tv, 10, 4)
        self.assertEqual("".join(scr.ch[10 + 1:10 + 7]), "efghij")
        self.assertEqual(scr.fg[10 + 1:10 + 5], ["accent", "accent", "danger", "danger"])

    def test_search_highlight_works_on_the_visible_text(self):
        tv = TextView(0, 0, 20, 3, lines=["[accent]find me[-] here"], markup=True,
                      highlight=["me"])
        scr = _draw(tv, 22, 4)
        self.assertEqual((scr.ch[22 + 6], scr.fg[22 + 6]), ("m", "hotkey"))
        self.assertEqual(scr.fg[22 + 1], "accent")

    def test_ansi_text(self):
        tv = TextView(0, 0, 20, 4)
        tv.set_ansi(_sgr(31) + "err" + _sgr(0) + " ok\n" + _sgr(1) + "bold")
        self.assertEqual(tv.markup, "ansi")
        scr = _draw(tv, 22, 5)
        self.assertEqual("".join(scr.ch[22 + 1:22 + 7]), "err ok")
        self.assertEqual(scr.fg[22 + 1:22 + 5], ["#cd0000"] * 3 + ["text"])
        self.assertEqual(scr.at[44 + 1], BOLD)
        self.assertNotIn(ESC, "".join(scr.ch))

    def test_markup_prop_values(self):
        self.assertEqual(TextView(0, 0, 8, 3).markup, "none")
        self.assertEqual(TextView(0, 0, 8, 3, markup=True).markup, "tags")
        self.assertEqual(TextView(0, 0, 8, 3, markup="ansi").markup, "ansi")
        self.assertEqual(TextView(0, 0, 8, 3, markup=False).markup, "none")

    def test_plain_mode_shows_brackets_as_text(self):
        tv = TextView(0, 0, 20, 3, lines=["[accent]x"])
        scr = _draw(tv, 22, 4)
        self.assertEqual("".join(scr.ch[22 + 1:22 + 10]), "[accent]x")

    def test_spec_round_trip(self):
        tv = TextView(1, 1, 20, 4, lines=["[accent]a", "b"], markup=True)
        again = Widget.from_spec(tv.to_spec())
        self.assertEqual(again.markup, "tags")
        self.assertEqual(again.to_spec(), tv.to_spec())


class TestModuleSurface(unittest.TestCase):
    def test_exports(self):
        for name in ("parse", "from_ansi", "strip", "escape", "plain", "wrap", "cut"):
            self.assertIn(name, markup.__all__)


if __name__ == "__main__":
    unittest.main()
