"""
Regions: named stretches of text in ``markup`` (``[@id]text[@]``) and what
``TextView`` does with them: mark, scroll to, step through, activate.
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
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402
from console_ui.widgets_ext import TextView  # noqa: E402

PLAIN = (None, None, 0)


class TestRegionTags(unittest.TestCase):
    def test_a_region_is_text_between_an_opening_and_a_closing_tag(self):
        spans, regions = markup.parse_regions("a [@x]bc[@] d")
        self.assertEqual(spans, [("a bc d",) + PLAIN])
        self.assertEqual(regions, [("x", 2, 4)])

    def test_styles_run_through_a_region(self):
        spans, regions = markup.parse_regions("[@go][accent]b[-]c[@]!")
        self.assertEqual(markup.plain(spans), "bc!")
        self.assertEqual(spans[0], ("b", "accent", None, 0))
        self.assertEqual(regions, [("go", 0, 2)])

    def test_an_open_region_ends_with_the_text(self):
        self.assertEqual(markup.parse_regions("[@x]abc")[1], [("x", 0, 3)])

    def test_a_new_region_ends_the_one_before(self):
        self.assertEqual(markup.parse_regions("[@a]1[@b]23")[1],
                         [("a", 0, 1), ("b", 1, 3)])

    def test_a_region_without_text_is_dropped(self):
        self.assertEqual(markup.parse_regions("[@a][@]x[@b]")[1], [])

    def test_an_id_may_hold_anything_but_brackets(self):
        _spans, regions = markup.parse_regions("[@https://example.org/a?b=1&c=2]link[@]")
        self.assertEqual(regions, [("https://example.org/a?b=1&c=2", 0, 4)])

    def test_parse_and_strip_drop_the_tags(self):
        self.assertEqual(markup.parse("[@x]t[@]"), [("t",) + PLAIN])
        self.assertEqual(markup.strip("see [@x]this[@]"), "see this")

    def test_an_escaped_bracket_is_text(self):
        spans, regions = markup.parse_regions("[[@x]t")
        self.assertEqual(markup.plain(spans), "[@x]t")
        self.assertEqual(regions, [])
        self.assertEqual(markup.parse_regions(markup.escape("[@x]"))[1], [])

    def test_cut_regions_keeps_the_part_inside_and_rebases_it(self):
        regions = [("a", 0, 3), ("b", 5, 9), ("c", 12, 14)]
        self.assertEqual(markup.cut_regions(regions, 2, 7), [("a", 0, 1), ("b", 3, 5)])
        self.assertEqual(markup.cut_regions(regions, 9, 12), [])

    def test_wrap_offsets_are_where_wrap_breaks(self):
        spans = markup.parse("[accent]alpha beta[-] gamma delta")
        bounds = markup.wrap_offsets(spans, 11)
        self.assertEqual(bounds, [(0, 10), (11, 22)])
        self.assertEqual([markup.plain(markup.cut(spans, a, b)) for a, b in bounds],
                         [markup.plain(row) for row in markup.wrap(spans, 11)])
        self.assertEqual(markup.wrap_offsets([], 10), [(0, 0)])


def _view(lines, w=22, h=6, **kw):
    return TextView(0, 0, w, h, lines=lines, markup="tags", **kw)


def _draw(view):
    scr = Screen(view.w + 2, view.h + 2)
    view.draw(scr, {}, None, True)
    return scr


def _row(scr, view, r):
    dx, dy, cw, _ch = view.frame_inset()
    at = (view.y + dy + r) * scr.cols + view.x + dx
    return ("".join(c or " " for c in scr.ch[at:at + cw]), scr.fg[at:at + cw],
            scr.bg[at:at + cw])


class TestTextViewRegions(unittest.TestCase):
    LINES = ["see [@a]alpha[@] and [@b]beta[@]", "then [@c]gamma[@]"]

    def test_region_ids_come_in_reading_order_once_each(self):
        view = _view(self.LINES + ["again [@a]alpha[@]"])
        self.assertEqual(view.region_ids(), ["a", "b", "c"])

    def test_the_tags_are_not_shown(self):
        text, _fg, _bg = _row(_draw(_view(self.LINES)), _view(self.LINES), 0)
        self.assertEqual(text.rstrip(), "see alpha and beta")

    def test_a_marked_region_is_drawn_selected(self):
        view = _view(self.LINES)
        view.mark("b")
        self.assertEqual(view.marked, ["b"])
        text, fg, bg = _row(_draw(view), view, 0)
        at = text.index("beta")
        self.assertEqual(set(bg[at:at + 4]), {"selBg"})
        self.assertEqual(set(fg[at:at + 4]), {"selFg"})
        self.assertNotIn("selBg", bg[:at])
        view.mark()
        self.assertNotIn("selBg", _row(_draw(view), view, 0)[2])

    def test_several_regions_can_be_marked(self):
        view = _view(self.LINES)
        view.mark("a", "c")
        self.assertIn("selBg", _row(_draw(view), view, 0)[2])
        self.assertIn("selBg", _row(_draw(view), view, 1)[2])

    def test_a_region_broken_by_wrapping_is_marked_on_both_rows(self):
        view = _view(["one two [@r]three four five[@] six"], w=16)
        view.mark("r")
        scr = _draw(view)
        first, _fg, bg0 = _row(scr, view, 0)
        second, _fg, bg1 = _row(scr, view, 1)
        self.assertEqual(first.rstrip(), "one two three")
        self.assertEqual(second.rstrip(), "four five six")
        self.assertEqual([b == "selBg" for b in bg0[:13]], [False] * 8 + [True] * 5)
        self.assertEqual([b == "selBg" for b in bg1[:13]], [True] * 9 + [False] * 4)

    def test_the_sideways_window_moves_the_mark_with_the_text(self):
        view = _view(["0123456789 [@r]mark[@] tail"], wrap=False)
        view.mark("r")
        view.hscroll = 8
        text, _fg, bg = _row(_draw(view), view, 0)
        at = text.index("mark")
        self.assertEqual(at, 3)
        self.assertEqual([b == "selBg" for b in bg[:9]],
                         [False] * 3 + [True] * 4 + [False] * 2)

    def test_scroll_to_region_brings_it_into_view(self):
        view = _view(["line %d" % i for i in range(20)] + ["[@end]the end[@]"], h=6)
        self.assertEqual(view.top, 0)
        self.assertTrue(view.scroll_to_region("end"))
        vis = view.frame_inset()[3]
        self.assertEqual(view.top, 21 - vis)
        self.assertFalse(view.scroll_to_region("nowhere"))
        view.top = 20
        view.lines = ["[@top]first[@]"] + view.lines
        self.assertTrue(view.scroll_to_region("top"))
        self.assertEqual(view.top, 0)

    def test_a_region_already_in_view_does_not_scroll(self):
        view = _view(["line %d" % i for i in range(20)], h=6)
        view.lines[3] = "[@here]line 3[@]"
        view.top = 1
        view.scroll_to_region("here")
        self.assertEqual(view.top, 1)

    def test_brackets_step_through_the_regions_and_wrap_round(self):
        view = _view(self.LINES)
        seen = []
        for _ in range(4):
            self.assertTrue(view.on_key("]", None))
            seen.append(list(view.marked))
        self.assertEqual(seen, [["a"], ["b"], ["c"], ["a"]])
        self.assertTrue(view.on_key("[", None))
        self.assertEqual(view.marked, ["c"])

    def test_stepping_back_from_nothing_starts_at_the_last(self):
        view = _view(self.LINES)
        view.on_key("[", None)
        self.assertEqual(view.marked, ["c"])

    def test_stepping_scrolls_to_the_region(self):
        view = _view(["line %d" % i for i in range(20)] + ["[@end]the end[@]"], h=6)
        view.on_key("]", None)
        self.assertGreater(view.top, 0)

    def test_without_regions_the_keys_are_not_taken(self):
        view = _view(["no regions here"])
        self.assertFalse(view.on_key("]", None))
        self.assertFalse(view.on_key("[", None))
        self.assertFalse(view.on_key("ENTER", None))

    def test_enter_activates_the_marked_region(self):
        view = _view(self.LINES)
        got = []
        view.on_region = lambda rid, app: got.append((rid, app))
        self.assertFalse(view.on_key("ENTER", "app"))     # nothing marked yet
        view.on_key("]", "app")
        view.on_key("]", "app")
        self.assertTrue(view.on_key("ENTER", "app"))
        self.assertEqual(got, [("b", "app")])

    def test_a_click_marks_and_activates_the_region_under_it(self):
        view = _view(self.LINES)
        got = []
        view.on_region = lambda rid, app: got.append(rid)
        _draw(view)
        dx, dy = view.frame_inset()[:2]
        self.assertEqual(view.region_at(dx + 4, dy), "a")       # the a of alpha
        self.assertEqual(view.region_at(dx + 9, dy), None)      # the space after
        self.assertEqual(view.region_at(dx + 5, dy + 1), "c")
        self.assertEqual(view.region_at(dx + 5, dy + 3), None)  # below the text
        self.assertEqual(view.region_at(0, 0), None)            # the frame
        view.on_click("app", dx + 14, dy)
        self.assertEqual(view.marked, ["b"])
        self.assertEqual(got, ["b"])
        view.on_click("app", dx, dy)                            # plain text
        self.assertEqual(view.marked, ["b"])
        self.assertEqual(got, ["b"])

    def test_a_click_counts_from_the_scroll_position(self):
        view = _view(["line %d" % i for i in range(20)] + ["[@end]the end[@]"], h=6)
        view.scroll_to_region("end")
        dx, dy, _cw, ch = view.frame_inset()
        self.assertEqual(view.region_at(dx + 1, dy + ch - 1), "end")

    def test_plain_and_ansi_views_have_no_regions(self):
        view = TextView(0, 0, 22, 5, lines=["[@a]text[@]"])
        self.assertEqual(view.region_ids(), [])
        self.assertEqual(_row(_draw(view), view, 0)[0].rstrip(), "[@a]text[@]")
        ansi = TextView(0, 0, 22, 5, lines=["[@a]text[@]"], markup="ansi")
        self.assertEqual(ansi.region_ids(), [])

    def test_marks_are_state_not_spec(self):
        view = _view(self.LINES)
        view.mark("a")
        d = view.to_spec()
        self.assertNotIn("marked", d)
        self.assertEqual(Widget.from_spec(d).marked, [])


if __name__ == "__main__":
    unittest.main()
