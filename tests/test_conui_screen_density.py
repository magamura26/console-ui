"""
Headless tests for the C1 density primitives and the Widget protocol base.

Covers:
  * Screen.rule()          — titled one-row rule, left/center/right, plain
  * Screen.JOIN / put_border / box(join=True) — shared borders between panels
  * Screen.text(clip=, ellipsis=) and Screen.fit() — display-cell clipping
  * Widget base additions  — name/App.find/App.by_name, tooltip, frame, hidden

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, never call app.run() / RawMode.
"""
import contextlib
import io
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App                              # noqa: E402
from console_ui.screen import BOX, JOIN, Screen, display_width  # noqa: E402
from console_ui.themes import THEMES                        # noqa: E402
from console_ui.widgets import Button, Label, Widget        # noqa: E402

PAL = THEMES["syard"]
Screen.color_mode = "truecolor"


def row(scr, y, x0=0, w=None):
    """Glyphs of row ``y`` from column ``x0`` as a plain string."""
    w = scr.cols - x0 if w is None else w
    return "".join(scr.ch[scr._i(x0 + k, y)] for k in range(w))


def col(scr, x, y0=0, h=None):
    """Glyphs of column ``x`` from row ``y0`` as a plain string."""
    h = scr.rows - y0 if h is None else h
    return "".join(scr.ch[scr._i(x, y0 + k)] for k in range(h))


def at(scr, x, y):
    return scr.ch[scr._i(x, y)]


def render(app):
    """repaint() with stdout captured; returns the ANSI string written."""
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        app.repaint()
    return sink.getvalue()


def screen_text(scr):
    """The whole buffer as one string (rows joined by newlines)."""
    return "\n".join(row(scr, y) for y in range(scr.rows))


# ---------------------------------------------------------------------------
class RuleTests(unittest.TestCase):
    def test_plain_rule_has_no_gap(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20)
        self.assertEqual(row(s, 1, 0, 20), "─" * 20)

    def test_left_aligned_title(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20, "Title")
        self.assertEqual(row(s, 1, 0, 20), "─ Title " + "─" * 12)

    def test_center_aligned_title(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20, "Title", align="center")
        # " Title " is 7 cells; text_center puts it at (20 - 7) // 2 == 6
        self.assertEqual(row(s, 1, 0, 20), "─" * 6 + " Title " + "─" * 7)

    def test_right_aligned_title_keeps_closing_cell(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20, "Title", align="right")
        self.assertEqual(row(s, 1, 0, 20), "─" * 12 + " Title " + "─")

    def test_rule_is_one_row_only(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20, "Title")
        self.assertEqual(row(s, 0, 0, 20), " " * 20)
        self.assertEqual(row(s, 2, 0, 20), " " * 20)

    def test_title_roles_differ_from_rule_roles(self):
        s = Screen(24, 3)
        s.rule(0, 1, 20, "Title", fg="border", title_fg="title", bg="winBg")
        self.assertEqual(s.fg[s._i(0, 1)], "border")
        self.assertEqual(s.fg[s._i(2, 1)], "title")     # inside " Title "
        self.assertEqual(s.fg[s._i(19, 1)], "border")
        self.assertEqual(s.bg[s._i(2, 1)], "winBg")

    def test_long_title_is_clipped_and_never_eats_the_end_cells(self):
        s = Screen(24, 3)
        s.rule(0, 1, 10, "VeryLongTitleHere")
        out = row(s, 1, 0, 10)
        self.assertEqual(out, "─ VeryLo…─")
        self.assertEqual(display_width(out), 10)

    def test_style_uses_that_glyph_set(self):
        s = Screen(24, 3)
        s.rule(0, 1, 12, style="thick")
        self.assertEqual(row(s, 1, 0, 12), BOX["thick"]["h"] * 12)

    def test_zero_width_is_a_no_op(self):
        s = Screen(24, 3)
        s.rule(0, 1, 0, "Title")
        self.assertEqual(row(s, 1, 0, 24), " " * 24)


# ---------------------------------------------------------------------------
class JoinTableTests(unittest.TestCase):
    def test_single_table_is_complete_and_correct(self):
        t = JOIN["single"]
        self.assertEqual(len(t), 16)
        self.assertEqual(t[(0, 0, 0, 0)], " ")
        self.assertEqual(t[(0, 0, 1, 1)], "─")
        self.assertEqual(t[(1, 1, 0, 0)], "│")
        self.assertEqual(t[(0, 1, 0, 1)], "┌")
        self.assertEqual(t[(0, 1, 1, 0)], "┐")
        self.assertEqual(t[(1, 0, 0, 1)], "└")
        self.assertEqual(t[(1, 0, 1, 0)], "┘")
        self.assertEqual(t[(1, 1, 0, 1)], "├")
        self.assertEqual(t[(1, 1, 1, 0)], "┤")
        self.assertEqual(t[(0, 1, 1, 1)], "┬")
        self.assertEqual(t[(1, 0, 1, 1)], "┴")
        self.assertEqual(t[(1, 1, 1, 1)], "┼")

    def test_double_and_thick_are_structurally_identical(self):
        for style, x, tee in (("double", "╬", "╦"), ("thick", "╋", "┳")):
            with self.subTest(style=style):
                self.assertEqual(JOIN[style][(1, 1, 1, 1)], x)
                self.assertEqual(JOIN[style][(0, 1, 1, 1)], tee)
                self.assertEqual(JOIN[style][(0, 0, 1, 1)], BOX[style]["h"])
                self.assertEqual(JOIN[style][(1, 1, 0, 0)], BOX[style]["v"])

    def test_round_keeps_round_corners_and_falls_back_to_single_junctions(self):
        t = JOIN["round"]
        self.assertEqual(t[(0, 1, 0, 1)], "╭")
        self.assertEqual(t[(0, 1, 1, 0)], "╮")
        self.assertEqual(t[(1, 0, 0, 1)], "╰")
        self.assertEqual(t[(1, 0, 1, 0)], "╯")
        for bits in ((1, 1, 0, 1), (1, 1, 1, 0), (0, 1, 1, 1),
                     (1, 0, 1, 1), (1, 1, 1, 1), (0, 0, 1, 1), (1, 1, 0, 0)):
            self.assertEqual(t[bits], JOIN["single"][bits])

    def test_border_dirs_round_trip(self):
        self.assertEqual(Screen.border_dirs("─"), (0, 0, 1, 1))
        self.assertEqual(Screen.border_dirs("│"), (1, 1, 0, 0))
        self.assertEqual(Screen.border_dirs("┌"), (0, 1, 0, 1))
        self.assertEqual(Screen.border_dirs("┼"), (1, 1, 1, 1))
        self.assertIsNone(Screen.border_dirs("x"))
        self.assertIsNone(Screen.border_dirs(" "))

    def test_merge_border_returns_none_for_non_border_glyphs(self):
        self.assertIsNone(Screen.merge_border(" ", "─"))
        self.assertIsNone(Screen.merge_border("─", "A"))

    def test_merge_border_unions_directions(self):
        self.assertEqual(Screen.merge_border("┐", "┌"), "┬")
        self.assertEqual(Screen.merge_border("┘", "└"), "┴")
        self.assertEqual(Screen.merge_border("└", "┌"), "├")
        self.assertEqual(Screen.merge_border("┘", "┐"), "┤")
        self.assertEqual(Screen.merge_border("┴", "┐"), "┼")
        self.assertEqual(Screen.merge_border("─", "─"), "─")
        self.assertEqual(Screen.merge_border("│", "│"), "│")


# ---------------------------------------------------------------------------
class PutBorderTests(unittest.TestCase):
    def test_glyph_key_or_literal_both_accepted(self):
        s = Screen(10, 4)
        s.put_border(0, 0, "tl")
        s.put_border(1, 0, "┐")
        self.assertEqual(at(s, 0, 0), "┌")
        self.assertEqual(at(s, 1, 0), "┐")

    def test_without_join_it_overwrites(self):
        s = Screen(10, 4)
        s.put_border(0, 0, "┐")
        s.put_border(0, 0, "┌")
        self.assertEqual(at(s, 0, 0), "┌")

    def test_with_join_it_merges(self):
        s = Screen(10, 4)
        s.put_border(0, 0, "┐")
        s.put_border(0, 0, "┌", join=True)
        self.assertEqual(at(s, 0, 0), "┬")

    def test_join_over_blank_just_writes(self):
        s = Screen(10, 4)
        s.put_border(3, 2, "┌", join=True)
        self.assertEqual(at(s, 3, 2), "┌")

    def test_join_carries_fg_and_bg(self):
        s = Screen(10, 4)
        s.put_border(0, 0, "┐", "border", "winBg")
        s.put_border(0, 0, "┌", "accent", "winBg2", join=True)
        self.assertEqual(at(s, 0, 0), "┬")
        self.assertEqual(s.fg[s._i(0, 0)], "accent")
        self.assertEqual(s.bg[s._i(0, 0)], "winBg2")

    def test_out_of_range_is_ignored(self):
        s = Screen(10, 4)
        s.put_border(-1, 0, "┌", join=True)
        s.put_border(0, 99, "┌", join=True)   # must not raise


# ---------------------------------------------------------------------------
class BoxJoinTests(unittest.TestCase):
    """Concrete overlap scenarios: boxes 10x5 sharing exactly one row/column."""

    def side_by_side(self):
        # A: cols 0..9, B: cols 9..18 — column 9 is shared.
        s = Screen(24, 10)
        s.box(0, 0, 10, 5)
        s.box(9, 0, 10, 5, join=True)
        return s

    def test_side_by_side_shared_column(self):
        s = self.side_by_side()
        self.assertEqual(at(s, 9, 0), "┬")
        self.assertEqual(at(s, 9, 4), "┴")
        self.assertEqual(col(s, 9, 1, 3), "│││")          # plain between them
        # outer corners untouched
        self.assertEqual(at(s, 0, 0), "┌")
        self.assertEqual(at(s, 18, 0), "┐")
        self.assertEqual(at(s, 0, 4), "└")
        self.assertEqual(at(s, 18, 4), "┘")
        # plain edges
        self.assertEqual(row(s, 0, 1, 8), "─" * 8)
        self.assertEqual(row(s, 0, 10, 8), "─" * 8)
        self.assertEqual(col(s, 0, 1, 3), "│││")
        self.assertEqual(col(s, 18, 1, 3), "│││")

    def test_join_does_not_erase_the_neighbours_interior(self):
        s = Screen(24, 10)
        s.box(0, 0, 10, 5)
        s.text(2, 2, "KEEP")
        s.box(9, 0, 10, 5, join=True)
        self.assertEqual(row(s, 2, 2, 4), "KEEP")

    def test_stacked_shared_row(self):
        # A: rows 0..4, B: rows 4..8 — row 4 is shared.
        s = Screen(24, 10)
        s.box(0, 0, 10, 5)
        s.box(0, 4, 10, 5, join=True)
        self.assertEqual(at(s, 0, 4), "├")
        self.assertEqual(at(s, 9, 4), "┤")
        self.assertEqual(row(s, 4, 1, 8), "─" * 8)
        self.assertEqual(col(s, 0, 1, 3), "│││")
        self.assertEqual(at(s, 0, 0), "┌")
        self.assertEqual(at(s, 9, 8), "┘")

    def test_two_by_two_grid_produces_a_cross(self):
        s = Screen(24, 12)
        s.box(0, 0, 10, 5)
        s.box(9, 0, 10, 5, join=True)
        s.box(0, 4, 10, 5, join=True)
        s.box(9, 4, 10, 5, join=True)
        self.assertEqual(at(s, 9, 4), "┼")     # the four-way meeting point
        self.assertEqual(at(s, 9, 0), "┬")
        self.assertEqual(at(s, 9, 8), "┴")
        self.assertEqual(at(s, 0, 4), "├")
        self.assertEqual(at(s, 18, 4), "┤")
        self.assertEqual(at(s, 0, 0), "┌")
        self.assertEqual(at(s, 18, 0), "┐")
        self.assertEqual(at(s, 0, 8), "└")
        self.assertEqual(at(s, 18, 8), "┘")
        # everything else on the shared lines stays plain
        self.assertEqual(row(s, 4, 1, 8), "─" * 8)
        self.assertEqual(row(s, 4, 10, 8), "─" * 8)
        self.assertEqual(col(s, 9, 1, 3), "│││")
        self.assertEqual(col(s, 9, 5, 3), "│││")

    def test_join_false_still_clobbers_the_neighbour(self):
        """The default is unchanged: an overlapping box overwrites."""
        s = Screen(24, 10)
        s.box(0, 0, 10, 5)
        s.box(9, 0, 10, 5)
        self.assertEqual(at(s, 9, 0), "┌")
        self.assertEqual(at(s, 9, 4), "└")

    def test_round_style_joins_keep_round_outer_corners(self):
        s = Screen(24, 10)
        s.box(0, 0, 10, 5, style="round")
        s.box(9, 0, 10, 5, style="round", join=True)
        self.assertEqual(at(s, 0, 0), "╭")
        self.assertEqual(at(s, 18, 0), "╮")
        self.assertEqual(at(s, 0, 4), "╰")
        self.assertEqual(at(s, 18, 4), "╯")
        self.assertEqual(at(s, 9, 0), "┬")     # no rounded tee exists
        self.assertEqual(at(s, 9, 4), "┴")

    def test_thick_style_joins(self):
        s = Screen(24, 10)
        s.box(0, 0, 10, 5, style="thick")
        s.box(9, 0, 10, 5, style="thick", join=True)
        self.assertEqual(at(s, 9, 0), "┳")
        self.assertEqual(at(s, 9, 4), "┻")
        self.assertEqual(col(s, 9, 1, 3), "┃┃┃")

    def test_box_divider_join_meets_the_side_walls(self):
        s = Screen(24, 10)
        s.box(0, 0, 12, 6)
        s.box_divider(0, 3, 12, join=True)
        self.assertEqual(at(s, 0, 3), "├")
        self.assertEqual(at(s, 11, 3), "┤")
        self.assertEqual(row(s, 3, 1, 10), "─" * 10)

    def test_box_output_is_byte_identical_when_join_is_off(self):
        a = Screen(24, 10)
        b = Screen(24, 10)
        a.box(2, 1, 12, 6, "border", "winBg", "double")
        b.box(2, 1, 12, 6, "border", "winBg", "double", join=False)
        self.assertEqual(a.ch, b.ch)
        self.assertEqual(a.fg, b.fg)
        self.assertEqual(a.bg, b.bg)
        self.assertEqual(a.at, b.at)


# ---------------------------------------------------------------------------
class FitAndClipTests(unittest.TestCase):
    CASES = [
        ("", 0), ("", 5), ("abc", 0), ("abc", -1), ("abc", 1), ("abc", 2),
        ("abc", 3), ("abc", 4), ("abcdefghi", 5), ("abcdefghi", 9),
        ("abcdefghi", 10), ("x", 1), (" Menu item ", 6), (123456, 4),
    ]

    def test_fit_matches_the_old_app_fit_for_narrow_text(self):
        """App._fit is now a thin alias; verify the behaviour it used to have
        (s[:w-1] + '…') still holds for single-width characters."""
        for s, w in self.CASES:
            with self.subTest(s=s, w=w):
                s2 = str(s)
                if w <= 0:
                    expect = ""
                elif len(s2) <= w:
                    expect = s2
                elif w > 1:
                    expect = s2[:w - 1] + "…"
                else:
                    expect = "…"
                self.assertEqual(Screen.fit(s, w), expect)
                self.assertEqual(App._fit(s, w), expect)

    def test_fit_never_returns_more_cells_than_asked(self):
        for s, w in self.CASES:
            with self.subTest(s=s, w=w):
                self.assertLessEqual(display_width(Screen.fit(s, w)), max(0, w))

    def test_fit_without_ellipsis_hard_truncates(self):
        self.assertEqual(Screen.fit("abcdefghi", 5, ellipsis=False), "abcde")
        self.assertEqual(Screen.fit("abc", 5, ellipsis=False), "abc")
        self.assertEqual(Screen.fit("abc", 0, ellipsis=False), "")

    def test_fit_counts_wide_characters_as_two_cells(self):
        s = "日本語テスト"                    # 6 chars, 12 cells
        out = Screen.fit(s, 5)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(out, "日本…")
        self.assertEqual(display_width(out), 5)
        # never split a wide glyph across the limit
        self.assertEqual(display_width(Screen.fit(s, 4, ellipsis=False)), 4)
        self.assertEqual(display_width(Screen.fit(s, 5, ellipsis=False)), 4)

    def test_text_clip_with_ellipsis(self):
        s = Screen(20, 3)
        s.text(0, 0, "ABCDEFGHI", clip=5, ellipsis=True)
        out = row(s, 0, 0, 5)
        self.assertEqual(out, "ABCD…")
        self.assertEqual(display_width(out), 5)
        self.assertEqual(at(s, 5, 0), " ")     # nothing beyond the clip

    def test_text_clip_without_ellipsis(self):
        s = Screen(20, 3)
        s.text(0, 0, "ABCDEFGHI", clip=5)
        self.assertEqual(row(s, 0, 0, 6), "ABCDE ")

    def test_text_without_clip_is_unchanged(self):
        s = Screen(20, 3)
        s.text(0, 0, "ABCDEFGHI")
        self.assertEqual(row(s, 0, 0, 9), "ABCDEFGHI")

    def test_text_center_and_right_accept_clip(self):
        s = Screen(20, 3)
        s.text_center(0, 0, 9, "ABCDEFGHI", clip=5, ellipsis=True)
        self.assertEqual(row(s, 0, 0, 9), "  ABCD…  ")
        s2 = Screen(20, 3)
        s2.text_right(0, 0, 9, "ABCDEFGHI", clip=5, ellipsis=True)
        self.assertEqual(row(s2, 0, 0, 9), "    ABCD…")


# ---------------------------------------------------------------------------
class WidgetProtocolTests(unittest.TestCase):
    def test_defaults_are_todays_behaviour(self):
        w = Widget(1, 2)
        self.assertIsNone(w.name)
        self.assertIsNone(w.tooltip)
        self.assertEqual(w.frame, "box")
        self.assertFalse(w.hidden)

    def test_every_subclass_inherits_the_new_attributes(self):
        for w in (Label(0, 0, "hi"), Button(0, 0, "&Go")):
            with self.subTest(kind=w.kind):
                self.assertIsNone(w.name)
                self.assertIsNone(w.tooltip)
                self.assertEqual(w.frame, "box")
                self.assertFalse(w.hidden)

    def test_props_is_a_declaration_tuple_of_four_tuples(self):
        self.assertIsInstance(Widget.PROPS, tuple)
        allowed_kinds = {"int", "str", "bool", "list[str]", "role",
                         "callable", "widgets"}
        for p in Widget.PROPS:
            with self.subTest(prop=p):
                self.assertEqual(len(p), 4)
                name, kind, _default, doc = p
                self.assertIsInstance(name, str)
                self.assertIsInstance(doc, str)
                self.assertTrue(kind in allowed_kinds or kind.startswith("enum:"),
                                "unknown PROPS type %r" % (kind,))

    def test_tooltip_is_stored_raw_and_never_called(self):
        calls = []

        def tip(widget, app):
            calls.append((widget, app))
            return "nope"

        self.assertEqual(Widget(0, 0, tooltip="hello").tooltip, "hello")
        self.assertEqual(Widget(0, 0, tooltip=["a", "b"]).tooltip, ["a", "b"])
        w = Widget(0, 0, tooltip=tip)
        self.assertIs(w.tooltip, tip)
        app = App(cols=40, rows=12)
        app.add(w)
        render(app)
        self.assertEqual(calls, [])


# ---------------------------------------------------------------------------
class AppNameRegistryTests(unittest.TestCase):
    def test_find_round_trip(self):
        app = App(cols=40, rows=12)
        b = Button(2, 2, "&Go")
        b.name = "go"
        app.add(b)
        self.assertIs(app.find("go"), b)
        self.assertIs(app.by_name["go"], b)

    def test_unnamed_widgets_are_not_registered(self):
        app = App(cols=40, rows=12)
        app.add(Button(2, 2, "&Go"))
        self.assertEqual(app.by_name, {})
        self.assertIsNone(app.find("go"))
        self.assertIsNone(app.find(None))

    def test_add_all_registers_names_too(self):
        app = App(cols=40, rows=12)
        a = Widget(0, 0, name="a")
        b = Widget(0, 1, name="b")
        app.add_all(a, b)
        self.assertIs(app.find("a"), a)
        self.assertIs(app.find("b"), b)

    def test_widget_name_kwarg(self):
        w = Widget(0, 0, name="thing")
        self.assertEqual(w.name, "thing")


# ---------------------------------------------------------------------------
class HiddenWidgetTests(unittest.TestCase):
    def make(self, hidden):
        app = App(cols=44, rows=10)
        app.shadows = False
        app.dotted = False          # bare desktop, so "drawn" == "not blank"
        lab = Label(2, 3, "SECRETLABEL")
        lab.hidden = hidden
        btn = Button(2, 5, "&Go")
        btn.hidden = hidden
        app.add(lab)
        app.add(btn)
        return app, lab, btn

    def test_hidden_widget_is_kept_out_of_focus_list(self):
        app, lab, btn = self.make(True)
        self.assertEqual(app.focus_list, [])
        self.assertIn(btn, app.widgets)

    def test_visible_widget_is_focusable(self):
        app, lab, btn = self.make(False)
        self.assertEqual(app.focus_list, [btn])

    def test_hidden_widget_is_not_drawn(self):
        app, lab, btn = self.make(True)
        render(app)
        self.assertNotIn("SECRETLABEL", screen_text(app.screen))
        self.assertEqual(row(app.screen, 3, 2, 11), " " * 11)

    def test_visible_widget_is_drawn(self):
        app, lab, btn = self.make(False)
        render(app)
        self.assertIn("SECRETLABEL", screen_text(app.screen))

    def test_hidden_widget_is_not_hit_tested(self):
        app, lab, btn = self.make(True)
        self.assertIsNone(app._hit_test(3, 3))
        self.assertIsNone(app._hit_test(3, 5))

    def test_hidden_widget_does_not_respond_to_a_click(self):
        fired = []
        app = App(cols=44, rows=10)
        btn = Button(2, 5, "&Go", on_activate=lambda a: fired.append(1))
        btn.hidden = True
        app.add(btn)
        app._dispatch_mouse(("MOUSE_DOWN", 3, 5, 0))
        app._dispatch_mouse(("MOUSE_UP", 3, 5, 0))
        self.assertEqual(fired, [])
        self.assertEqual(app.focus_list, [])

    def test_visible_widget_does_respond_to_a_click(self):
        fired = []
        app = App(cols=44, rows=10)
        btn = Button(2, 5, "&Go", on_activate=lambda a: fired.append(1))
        app.add(btn)
        app._dispatch_mouse(("MOUSE_DOWN", 3, 5, 0))
        self.assertEqual(fired, [1])

    def test_hidden_panel_casts_no_shadow(self):
        from console_ui.widgets import Panel
        app = App(cols=44, rows=12)
        p = Panel(2, 2, 20, 5, "Hi")
        p.hidden = True
        app.add(p)
        render(app)
        self.assertNotIn("shadow", app.screen.bg)

    def test_hidden_widget_is_still_addressable_by_name(self):
        app = App(cols=44, rows=10)
        w = Widget(0, 0, name="ghost", hidden=True)
        app.add(w)
        self.assertIs(app.find("ghost"), w)
        self.assertEqual(app.focus_list, [])


if __name__ == "__main__":
    unittest.main()
