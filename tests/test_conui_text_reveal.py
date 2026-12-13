"""
Headless tests for TextView reveal effects (Task 4).

The helpers below drive the real ``Screen`` buffer and the real
``TextView.draw`` path. They live here only, never in product code.
"""
import ast
import random
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.app import App
from console_ui.screen import Screen
from console_ui.themes import THEMES
from console_ui.widgets import Label, Panel, Widget
from console_ui.widgets_data import Tree
from console_ui.widgets_ext import MarkdownView, TextView
from console_ui.widgets_layout import Tabs

PAL = THEMES["syard"]

CONVERGE_GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "snapshots", "textview_converge_noscroll.txt")
GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "snapshots", "textview_reveal_none.txt")
# Must match the generator that wrote GOLDEN from commit 7033b87.
GOLDEN_CASES = [
    ("plain", 30, 4, ["plain", "second line"], "none"),
    ("wide", 20, 4, ["日本語 ok", "x日y"], "none"),
    ("tags", 30, 4, ["[danger]fail[-] ok", "[@r1]link[@] tail"], "tags"),
    ("ansi", 30, 4, ["\x1b[31mred\x1b[0m plain", "\x1b[1mbold\x1b[0m"], "ansi"),
    ("onecol", 3, 4, ["ab", "c"], "none"),
    ("w1", 1, 3, ["abc"], "none"),
]


def draw_frame_for_test(tv, cols=40, rows=20):
    """Draw ``tv`` once on a fresh Screen through the real draw path."""
    scr = Screen(cols, rows)
    tv.draw(scr, PAL, None, False)
    return scr


def screen_cells(scr):
    """Every cell of ``scr`` as (ch, fg, bg, at) tuples."""
    return list(zip(scr.ch, scr.fg, scr.bg, scr.at))


class TestTextViewReveal(unittest.TestCase):
    def test_reveal_duration_is_clamped_and_rounded(self):
        tv = TextView(0, 0, 30, 8, lines=["x"])
        tv.reveal_duration = 9.99
        self.assertEqual(tv.reveal_duration, 3.0)
        tv.reveal_duration = 0.04
        self.assertEqual(tv.reveal_duration, 0.1)
        tv.reveal_duration = 1.26
        self.assertEqual(tv.reveal_duration, 1.3)

    def test_reveal_duration_defaults_per_effect(self):
        self.assertEqual(TextView(0, 0, 9, 3, reveal="wipe").reveal_duration, 0.4)
        self.assertEqual(TextView(0, 0, 9, 3, reveal="scramble").reveal_duration, 0.6)
        self.assertEqual(TextView(0, 0, 9, 3, reveal="converge").reveal_duration, 0.8)
        self.assertEqual(TextView(0, 0, 9, 3, reveal="sand").reveal_duration, 1.0)

    def test_animating_true_while_effect_runs_and_false_after(self):
        clock = [0.0]
        tv = TextView(0, 0, 30, 8, lines=["hello"], reveal="wipe")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        self.assertTrue(tv.animating)
        clock[0] = 10.0
        draw_frame_for_test(tv)
        self.assertFalse(tv.animating)

    def test_mid_effect_draws_effect_then_final_text(self):
        clock = [0.0]
        tv = TextView(0, 0, 30, 4, lines=["hello"], reveal="wipe")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.2  # half of 0.4 s
        scr = draw_frame_for_test(tv)
        row = "".join(scr.ch[scr._i(1 + k, 1)] for k in range(5))
        self.assertNotEqual(row, "hello")
        self.assertTrue(row.startswith("he"))
        clock[0] = 5.0
        scr = draw_frame_for_test(tv)
        self.assertEqual("".join(scr.ch[scr._i(1 + k, 1)] for k in range(5)), "hello")

    def test_scramble_glyphs_stable_within_one_effect(self):
        clock = [0.0]
        tv = TextView(0, 0, 30, 4, lines=["abcdefghij"], reveal="scramble")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.01
        a = screen_cells(draw_frame_for_test(tv))
        b = screen_cells(draw_frame_for_test(tv))
        self.assertEqual(a, b)

    def test_scroll_completes_reveal_at_once(self):
        tv = TextView(0, 0, 30, 4, lines=["row %d" % i for i in range(20)], reveal="scramble")
        tv.start_reveal()
        tv.on_key("DOWN", None)
        self.assertFalse(tv.animating)

    def test_wheel_and_click_complete_reveal(self):
        tv = TextView(0, 0, 30, 4, lines=["row %d" % i for i in range(20)], reveal="wipe")
        tv.start_reveal()
        tv.on_wheel(1, None)
        self.assertFalse(tv.animating)
        tv.start_reveal()
        tv.on_click(None, 2, 1)
        self.assertFalse(tv.animating)

    def test_resize_clears_reveal_state(self):
        tv = TextView(0, 0, 30, 4, lines=["row"], reveal="sand")
        tv.start_reveal()
        tv.w = 20
        draw_frame_for_test(tv)  # brief's invalidate_layout_for_test: the real draw
        self.assertFalse(tv.animating)

    def test_reveal_all_finishes(self):
        tv = TextView(0, 0, 30, 4, lines=["a", "b"], reveal="converge")
        tv.start_reveal()
        tv.reveal_all()
        self.assertFalse(tv.animating)

    def test_no_reveal_draws_same_cells_as_before(self):
        # Golden cells drawn by TextView at commit 7033b87, before reveal
        # existed (tests/snapshots/textview_reveal_none.txt, generated from a
        # ``git archive 7033b87`` export, not from the working tree).
        want = {}
        with open(GOLDEN, encoding="utf-8") as f:
            for line in f:
                name, y, cells = line.rstrip("\n").split("|", 2)
                want.setdefault(name, []).append(ast.literal_eval(cells))
        self.assertEqual(sorted(want), sorted(c[0] for c in GOLDEN_CASES))
        for name, w, h, lines, mk in GOLDEN_CASES:
            with self.subTest(case=name):
                tv = TextView(0, 0, w, h, lines=lines, markup=mk)
                scr = draw_frame_for_test(tv, 32, 6)
                got = [[(scr.ch[scr._i(x, y)], scr.fg[scr._i(x, y)],
                         scr.bg[scr._i(x, y)], scr.at[scr._i(x, y)])
                        for x in range(scr.cols)] for y in range(scr.rows)]
                self.assertEqual(got, want[name])
                self.assertFalse(tv.animating)

    def test_ansi_reveal_ends_on_unrevealed_cells(self):
        lines = ["\x1b[31mred\x1b[0m plain", "\x1b[1mbold\x1b[0m"]
        clock = [0.0]
        tv = TextView(0, 0, 30, 4, lines=lines, markup="ansi", reveal="scramble")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.1
        mid = draw_frame_for_test(tv)
        plain = draw_frame_for_test(TextView(0, 0, 30, 4, lines=lines, markup="ansi"))
        # scrambled cells keep their colour; escape text never shows
        self.assertEqual(mid.fg, plain.fg)
        self.assertNotIn("[", "".join(mid.ch))
        clock[0] = 10.0
        self.assertEqual(screen_cells(draw_frame_for_test(tv)), screen_cells(plain))

    def test_width_one_does_not_raise_or_leak(self):
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                tv = TextView(5, 1, 1, 3, lines=["abc", "", " "], reveal=eff)
                tv._reveal_clock = lambda: clock[0]
                tv.start_reveal()
                plain = draw_frame_for_test(TextView(5, 1, 1, 3, lines=["abc", "", " "]))
                # the text area the unrevealed draw itself writes to
                dx, dy, _cw, _ch = tv.frame_inset()
                x0, y0 = 5 + dx, 1 + dy
                area = [(x, y) for x in range(x0, x0 + tv._inner_w())
                        for y in range(y0, y0 + tv._vis())]
                for t in (0.05, 0.3, 0.7, 10.0):
                    clock[0] = t
                    scr = draw_frame_for_test(tv)
                    for i in range(len(scr.ch)):
                        x, y = i % scr.cols, i // scr.cols
                        if (x, y) not in area:
                            self.assertEqual(scr.ch[i], plain.ch[i], (t, x, y))
                self.assertEqual(screen_cells(scr), screen_cells(plain))

    def test_scroll_finishes_rows_that_were_running(self):
        lines = ["abcdef %d" % i for i in range(10)]
        clock = [0.0]
        tv = TextView(0, 0, 20, 5, lines=lines, reveal="scramble")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.05
        draw_frame_for_test(tv)
        tv.on_key("DOWN", None)
        scr = draw_frame_for_test(tv)
        # rows 1..2 were on screen before the scroll: they draw final text
        for r, src in ((0, 1), (1, 2)):
            got = "".join(scr.ch[scr._i(1 + k, 1 + r)] for k in range(8))
            self.assertEqual(got, lines[src])

    def test_finished_reveal_matches_unrevealed_cells(self):
        lines = ["[danger]fail[-] ok", "日本語 ok", "", "   "]
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                tv = TextView(0, 0, 20, 6, lines=lines, markup="tags", reveal=eff)
                tv._reveal_clock = lambda: clock[0]
                tv.start_reveal()
                clock[0] = 0.3
                draw_frame_for_test(tv)  # mid-effect must not raise
                clock[0] = 10.0
                got = screen_cells(draw_frame_for_test(tv))
                plain = TextView(0, 0, 20, 6, lines=lines, markup="tags")
                self.assertEqual(got, screen_cells(draw_frame_for_test(plain)))

    def test_wide_chars_untouched_mid_effect(self):
        clock = [0.0]
        tv = TextView(0, 0, 20, 3, lines=["日本語 ok"], reveal="scramble")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.01
        scr = draw_frame_for_test(tv)
        plain = draw_frame_for_test(TextView(0, 0, 20, 3, lines=["日本語 ok"]))
        for x in range(1, 7):  # the three wide glyphs, two cells each
            self.assertEqual(scr.ch[scr._i(x, 1)], plain.ch[plain._i(x, 1)])


def _app_frame(app):
    scr = app.screen
    app._compose(scr)
    return screen_cells(scr)


class TestAppDrivesReveal(unittest.TestCase):
    def _run(self, build):
        """Animate a reveal through App idle ticks; return the frames and the
        final frame of an identical app without reveal."""
        clock = [0.0]
        app = App(cols=40, rows=12)
        app.intro = None
        tv = build(app, "wipe")
        tv._reveal_clock = lambda: clock[0]
        _app_frame(app)
        tv.start_reveal()
        frames = []
        for t in (0.05, 0.2, 0.35, 5.0):
            clock[0] = t
            app._tick_animating()
            frames.append(_app_frame(app))
        app._tick_animating()
        self.assertFalse(app._animating)
        ref = App(cols=40, rows=12)
        ref.intro = None
        build(ref, None)
        return frames, _app_frame(ref)

    def _check(self, build):
        frames, final = self._run(build)
        self.assertNotEqual(frames[0], frames[1])   # it moves tick to tick
        self.assertNotEqual(frames[0], final)
        self.assertEqual(frames[-1], final)

    def test_reveal_inside_tabs_animates(self):
        def build(app, reveal):
            tv = TextView(0, 0, 30, 5, lines=["hello world", "second"], reveal=reveal)
            app.add(Tabs(1, 1, 36, 9, pages=[("One", [tv])]))
            return tv
        self._check(build)

    def test_reveal_over_panel_animates(self):
        def build(app, reveal):
            app.add(Panel(1, 1, 36, 9, "Box"))
            tv = TextView(3, 3, 30, 5, lines=["hello world", "second"], reveal=reveal)
            app.add(tv)
            return tv
        self._check(build)

    def test_read_timeout_short_only_while_animating(self):
        clock = [0.0]
        app = App(cols=40, rows=12)
        app.intro = None
        tv = TextView(0, 0, 30, 5, lines=["hello"], reveal="wipe")
        tv._reveal_clock = lambda: clock[0]
        app.add(Tabs(1, 1, 36, 9, pages=[("One", [tv])]))
        app._tick_animating()
        self.assertEqual(app._read_timeout(), app.tick_interval)
        tv.start_reveal()
        app._tick_animating()
        self.assertEqual(app._read_timeout(), App.ANIM_INTERVAL)
        clock[0] = 9.0
        app._tick_animating()
        self.assertEqual(app._read_timeout(), app.tick_interval)


# -- Task 5: helpers (test only) --------------------------------------------
LABEL_GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "snapshots", "label_reveal_none.txt")
# Must match the generator that wrote LABEL_GOLDEN from commit 106c5ae.
LABEL_GOLDEN_CASES = [
    ("plain", ("status",), {}),
    ("wide", ("日本語 ok",), {}),
    ("tags", ("[danger]fail[-] ok",), {"markup": True}),
    ("role", ("hot",), {"role": "accent", "at": 1}),
    ("empty", ("",), {}),
]


def _text_origin(wd):
    """(x, y, columns, rows) of the cells a widget paints its text in."""
    if isinstance(wd, Label):
        return wd.x, wd.y, wd._text_width(), 1
    dx, dy, _cw, _ch = wd.frame_inset()
    return wd.x + dx, wd.y + dy, wd._inner_w(), wd._vis()


def screen_text_row(wd, r, scr=None):
    """Text of text row ``r`` as drawn now (wide glyph placeholders dropped)."""
    scr = scr or draw_frame_for_test(wd)
    x0, y0, n, _rows = _text_origin(wd)
    return "".join(scr.ch[scr._i(x0 + k, y0 + r)] for k in range(n))


def screen_attrs_row(wd, r, scr=None):
    """(fg, bg, at) of every cell of text row ``r`` as drawn now."""
    scr = scr or draw_frame_for_test(wd)
    x0, y0, n, _rows = _text_origin(wd)
    out = []
    for k in range(n):
        i = scr._i(x0 + k, y0 + r)
        out.append((scr.fg[i], scr.bg[i], scr.at[i]))
    return out


def finish_all_for_test(wd):
    """End every running effect of ``wd`` at once."""
    wd._reveal.finish_all()
    if isinstance(wd._reveal_live, set):
        wd._reveal_live.clear()


def unrevealed_attrs_row(wd, r):
    """The row's (fg, bg, at) from the same widget built without reveal."""
    if isinstance(wd, Label):
        plain = Label(wd.x, wd.y, wd.text_, role=wd.role, at=wd.at, markup=wd.markup)
    else:
        plain = TextView(wd.x, wd.y, wd.w, wd.h, lines=wd.lines, markup=wd.markup)
    return screen_attrs_row(plain, r)


class TestReviewFocusPins(unittest.TestCase):
    def test_wide_chars_draw_plain_no_drift(self):
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                tv = TextView(0, 0, 20, 3, lines=["日本語 ok"], reveal=eff)
                tv.start_reveal()
                finish_all_for_test(tv)
                plain = TextView(0, 0, 20, 3, lines=["日本語 ok"])
                self.assertEqual(screen_text_row(tv, 0), screen_text_row(plain, 0))
                self.assertTrue(screen_text_row(tv, 0).startswith("日本語 ok"))

    def test_scroll_leaves_no_random_glyphs(self):
        # Fake clock, effect part way, one scroll. Rows that were on screen
        # and running must equal a scrolled no-reveal view, cell for cell;
        # the row that arrives starts its own effect and is not compared.
        lines = ["abc %d" % i for i in range(10)]
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                tv = TextView(0, 0, 20, 5, lines=lines, reveal=eff)
                tv._reveal_clock = lambda: clock[0]
                tv.start_reveal()
                clock[0] = 0.15
                draw_frame_for_test(tv)
                self.assertTrue(tv.animating)
                tv.on_key("DOWN", None)
                plain = TextView(0, 0, 20, 5, lines=lines)
                plain.on_key("DOWN", None)
                got = draw_frame_for_test(tv)
                want = draw_frame_for_test(plain)
                vis = tv._vis()               # 3 rows; top 0 -> 1
                for r in range(vis - 1):      # rows 1, 2 were shown and running
                    y = 1 + r
                    self.assertEqual(
                        [screen_cells(got)[got._i(x, y)] for x in range(got.cols)],
                        [screen_cells(want)[want._i(x, y)] for x in range(want.cols)],
                        (eff, r))
                # the arriving row (row 3) is mid-effect
                self.assertIn((3, 0), tv._reveal_live)
                self.assertTrue(tv.animating)

    def _input_completes_running_rows(self, act):
        """Fake clock, effect part way, one input ``act(tv)``: rows that were
        shown and running equal a no-reveal view given the same input."""
        lines = ["abc %d" % i for i in range(10)]
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                tv = TextView(0, 0, 20, 8, lines=lines, reveal=eff)  # 6 rows: a wheel step is 3
                tv._reveal_clock = lambda: clock[0]
                tv.start_reveal()
                clock[0] = 0.15
                draw_frame_for_test(tv)
                self.assertTrue(tv.animating)
                act(tv)
                plain = TextView(0, 0, 20, 8, lines=lines)
                act(plain)
                got, want = draw_frame_for_test(tv), draw_frame_for_test(plain)
                keep = [r for r in range(tv._vis())
                        if (tv.top + r, 0) not in tv._reveal_live]
                self.assertTrue(keep)
                for r in keep:
                    y = 1 + r
                    self.assertEqual(
                        [screen_cells(got)[got._i(x, y)] for x in range(got.cols)],
                        [screen_cells(want)[want._i(x, y)] for x in range(want.cols)],
                        (eff, r))

    def test_wheel_completes_running_rows_cell_for_cell(self):
        self._input_completes_running_rows(lambda w: w.on_wheel(1, None))

    def test_click_completes_running_rows_cell_for_cell(self):
        # a click scrolls nothing: every row must be final
        self._input_completes_running_rows(lambda w: w.on_click(None, 2, 1))

    def test_converge_without_scroll_matches_106c5ae(self):
        # golden drawn by commit 106c5ae (git archive export), same seed:
        # with no scroll, particles may cross the empty rows of the view
        want = {}
        with open(CONVERGE_GOLDEN, encoding="utf-8") as f:
            for line in f:
                t, _y, cells = line.rstrip("\n").split("|", 2)
                want.setdefault(t, []).append(ast.literal_eval(cells))
        off_text_row = 0
        for t in (0.1, 0.3, 0.5):
            with self.subTest(t=t):
                clock = [0.0]
                tv = TextView(0, 0, 20, 7, lines=["hello"], reveal="converge")
                tv._reveal_clock = lambda: clock[0]
                random.seed(1234)
                tv.start_reveal()
                clock[0] = t
                scr = draw_frame_for_test(tv, 22, 8)
                got = [[(scr.ch[scr._i(x, y)], scr.fg[scr._i(x, y)],
                         scr.bg[scr._i(x, y)], scr.at[scr._i(x, y)])
                        for x in range(scr.cols)] for y in range(scr.rows)]
                self.assertEqual(got, want[str(t)])
                off_text_row += sum(1 for y in range(2, 6) for x in range(1, 19)
                                    if got[y][x][0] != " ")
        self.assertGreater(off_text_row, 0)

    def test_resize_mid_effect_is_safe(self):
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                tv = TextView(0, 0, 20, 3, lines=["hello world"], reveal=eff)
                tv.start_reveal()
                draw_frame_for_test(tv)
                tv.w = 5
                draw_frame_for_test(tv)
                self.assertFalse(tv.animating)
                self.assertTrue(screen_text_row(tv, 0).startswith("hel"))

    def test_empty_and_space_lines_do_not_raise(self):
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                tv = TextView(0, 0, 3, 5, lines=["", "   ", "x"], reveal=eff)
                tv._reveal_clock = lambda: clock[0]
                tv.start_reveal()
                for t in (0.05, 0.3, 0.7):
                    clock[0] = t
                    draw_frame_for_test(tv)
                finish_all_for_test(tv)
                scr = draw_frame_for_test(tv)
                self.assertEqual(screen_text_row(tv, 2, scr).rstrip(), "x")

    def test_markup_colour_kept_after_reveal(self):
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                tv = TextView(0, 0, 20, 4, lines=["[danger]fail[-] ok"],
                              markup="tags", reveal=eff)
                tv.start_reveal()
                finish_all_for_test(tv)
                self.assertEqual(screen_attrs_row(tv, 0), unrevealed_attrs_row(tv, 0))

    def test_markup_colour_kept_mid_effect(self):
        clock = [0.0]
        tv = TextView(0, 0, 20, 4, lines=["[danger]fail[-] ok"],
                      markup="tags", reveal="scramble")
        tv._reveal_clock = lambda: clock[0]
        tv.start_reveal()
        clock[0] = 0.1
        self.assertEqual(screen_attrs_row(tv, 0), unrevealed_attrs_row(tv, 0))


class TestMarkdownReveal(unittest.TestCase):
    TEXT = "# Title\n\nSome **bold** text and `code`.\n\n- one\n- two\n"

    def test_markdown_reveal_ends_on_unrevealed_cells(self):
        clock = [0.0]
        mv = MarkdownView(0, 0, 40, 10, text=self.TEXT, reveal="scramble")
        mv._reveal_clock = lambda: clock[0]
        mv.start_reveal()
        self.assertTrue(mv.animating)
        clock[0] = 0.1
        mid = draw_frame_for_test(mv)
        plain = draw_frame_for_test(MarkdownView(0, 0, 40, 10, text=self.TEXT))
        self.assertNotEqual(screen_cells(mid), screen_cells(plain))
        self.assertEqual(mid.fg, plain.fg)           # styling untouched
        clock[0] = 10.0
        self.assertEqual(screen_cells(draw_frame_for_test(mv)), screen_cells(plain))
        self.assertFalse(mv.animating)

    def test_markdown_every_effect_ends_plain(self):
        plain = screen_cells(draw_frame_for_test(MarkdownView(0, 0, 40, 10, text=self.TEXT)))
        for eff in ("wipe", "scramble", "converge", "sand"):
            with self.subTest(effect=eff):
                clock = [0.0]
                mv = MarkdownView(0, 0, 40, 10, text=self.TEXT, reveal=eff)
                mv._reveal_clock = lambda: clock[0]
                mv.start_reveal()
                clock[0] = 0.3
                draw_frame_for_test(mv)
                clock[0] = 10.0
                self.assertEqual(screen_cells(draw_frame_for_test(mv)), plain)


class TestLabelReveal(unittest.TestCase):
    def test_label_reveal_ends_on_plain_text(self):
        lb = Label(0, 0, "status", reveal="wipe")
        lb.start_reveal()
        finish_all_for_test(lb)
        self.assertEqual(screen_text_row(lb, 0), "status")

    def test_label_duration_same_clamp_and_defaults_as_textview(self):
        lb = Label(0, 0, "x", reveal="sand")
        self.assertEqual(lb.reveal_duration, 1.0)
        lb.reveal_duration = 9.99
        self.assertEqual(lb.reveal_duration, 3.0)
        lb.reveal_duration = 0.04
        self.assertEqual(lb.reveal_duration, 0.1)
        lb.reveal_duration = 1.26
        self.assertEqual(lb.reveal_duration, 1.3)
        self.assertEqual(Label(0, 0, "x", reveal="wipe", reveal_duration=2.04)
                         .reveal_duration, 2.0)

    def test_label_animating_and_mid_effect(self):
        clock = [0.0]
        lb = Label(0, 0, "status", reveal="wipe")
        lb._reveal_clock = lambda: clock[0]
        self.assertFalse(lb.animating)
        lb.start_reveal()
        self.assertTrue(lb.animating)
        clock[0] = 0.2
        self.assertNotEqual(screen_text_row(lb, 0), "status")
        clock[0] = 5.0
        self.assertEqual(screen_text_row(lb, 0), "status")
        self.assertFalse(lb.animating)

    def test_label_keeps_colours_and_wide_glyphs(self):
        clock = [0.0]
        lb = Label(0, 0, "[danger]日本[-] ok", markup=True, reveal="scramble")
        lb._reveal_clock = lambda: clock[0]
        lb.start_reveal()
        clock[0] = 0.01
        self.assertEqual(screen_attrs_row(lb, 0), unrevealed_attrs_row(lb, 0))
        self.assertTrue(screen_text_row(lb, 0).startswith("日本"))

    def test_label_without_reveal_is_a_noop(self):
        lb = Label(0, 0, "x")
        lb.start_reveal()
        self.assertFalse(lb.animating)

    def test_no_reveal_draws_same_cells_as_before(self):
        want = {}
        with open(LABEL_GOLDEN, encoding="utf-8") as f:
            for line in f:
                name, y, cells = line.rstrip("\n").split("|", 2)
                want.setdefault(name, []).append(ast.literal_eval(cells))
        self.assertEqual(sorted(want), sorted(c[0] for c in LABEL_GOLDEN_CASES))
        for name, a, kw in LABEL_GOLDEN_CASES:
            with self.subTest(case=name):
                lb = Label(2, 1, *a, **kw)
                scr = Screen(32, 4)
                lb.draw(scr, PAL, None, False)
                got = [[(scr.ch[scr._i(x, y)], scr.fg[scr._i(x, y)],
                         scr.bg[scr._i(x, y)], scr.at[scr._i(x, y)])
                        for x in range(scr.cols)] for y in range(scr.rows)]
                self.assertEqual(got, want[name])
                self.assertFalse(lb.animating)
                self.assertTrue(lb.cache_draw)

    def test_cache_bypassed_while_animating(self):
        lb = Label(0, 0, "status", reveal="wipe")
        self.assertTrue(lb.cache_draw)
        lb.start_reveal()
        self.assertFalse(lb.cache_draw)
        finish_all_for_test(lb)
        self.assertTrue(lb.cache_draw)

    def _app_run(self, reveal):
        clock = [0.0]
        app = App(cols=40, rows=6)
        app.intro = None
        lb = Label(2, 2, "status line", reveal=reveal)
        lb._reveal_clock = lambda: clock[0]
        app.add(lb)
        return app, lb, clock

    def test_app_animates_cached_label_and_ends_plain(self):
        app, lb, clock = self._app_run("wipe")
        _app_frame(app)                       # primes the draw cache
        lb.start_reveal()
        frames = []
        for t in (0.05, 0.2, 0.35, 5.0):
            clock[0] = t
            app._tick_animating()
            frames.append(_app_frame(app))
        app._tick_animating()
        self.assertFalse(app._animating)
        self.assertNotEqual(frames[0], frames[1])
        ref, _lb2, _c = self._app_run(None)
        self.assertEqual(frames[-1], _app_frame(ref))
        # a later frame comes from the cache again and stays plain
        self.assertEqual(_app_frame(app), frames[-1])


class TestRevealTreeAndSpec(unittest.TestCase):
    def test_tick_walk_skips_tree_callable_children(self):
        clock = [0.0]
        app = App(cols=40, rows=12)
        app.intro = None
        app.add(Tree(0, 0, roots=["a"], children=lambda node: []))
        tv = TextView(10, 1, 25, 5, lines=["hello"], reveal="wipe")
        tv._reveal_clock = lambda: clock[0]
        app.add(tv)
        tv.start_reveal()
        app._tick_animating()
        self.assertTrue(app._animating)
        clock[0] = 9.0
        app._tick_animating()
        self.assertFalse(app._animating)

    # spec keys at 7033b87, before reveal existed
    OLD_KEYS = {
        "textview": ['disabled', 'focusable', 'frame', 'h', 'help', 'hidden',
                     'highlight', 'kind', 'lines', 'markup', 'name', 'title',
                     'tooltip', 'w', 'wrap', 'x', 'y'],
        "markdown": ['disabled', 'focusable', 'frame', 'h', 'help', 'hidden',
                     'highlight', 'kind', 'name', 'on_link', 'text', 'title',
                     'tooltip', 'w', 'x', 'y'],
        "label": ['at', 'disabled', 'focusable', 'frame', 'h', 'help', 'hidden',
                  'kind', 'markup', 'name', 'role', 'text', 'tooltip', 'w', 'x', 'y'],
    }

    def test_no_reveal_spec_keys_unchanged(self):
        for w in (TextView(0, 0, 9, 3, lines=["a"]), MarkdownView(0, 0, 9, 3, "x"),
                  Label(0, 0, "hi")):
            with self.subTest(kind=w.kind):
                d = w.to_spec()
                self.assertEqual(sorted(d), self.OLD_KEYS[w.kind])
                again = Widget.from_spec(d)
                self.assertIsNone(again.reveal)

    def test_non_reveal_widget_spec_unchanged(self):
        # full specs at 7033b87 (git archive export), keys and values
        from console_ui.widgets import Button
        self.assertEqual(Button(3, 4, "&Save").to_spec(), {
            'kind': 'button', 'name': None, 'x': 3, 'y': 4, 'w': 8, 'h': 1,
            'hidden': False, 'frame': 'box', 'focusable': True,
            'disabled': False, 'tooltip': None, 'help': None, 'label': '&Save',
            'variant': 'default', 'on_activate': None, 'style': 'arrows'})
        self.assertEqual(TextView(0, 0, 9, 3, lines=["a"]).to_spec(), {
            'kind': 'textview', 'name': None, 'x': 0, 'y': 0, 'w': 9, 'h': 3,
            'hidden': False, 'frame': 'box', 'focusable': True,
            'disabled': False, 'tooltip': None, 'help': None, 'lines': ['a'],
            'title': None, 'wrap': True, 'highlight': None, 'markup': 'none'})
        self.assertEqual(Label(0, 0, "hi").to_spec(), {
            'kind': 'label', 'name': None, 'x': 0, 'y': 0, 'w': 2, 'h': 1,
            'hidden': False, 'frame': 'box', 'focusable': False,
            'disabled': False, 'tooltip': None, 'help': None, 'text': 'hi',
            'role': 'label', 'at': 0, 'markup': False})

    def test_reveal_spec_round_trip(self):
        for w in (TextView(0, 0, 9, 3, lines=["a"], reveal="sand", reveal_duration=1.7),
                  Label(0, 0, "hi", reveal="wipe", reveal_duration=2.2)):
            with self.subTest(kind=w.kind):
                d = w.to_spec()
                again = Widget.from_spec(d)
                self.assertEqual(again.reveal, w.reveal)
                self.assertEqual(again.reveal_duration, w.reveal_duration)
        d = TextView(0, 0, 9, 3, reveal="wipe").to_spec()
        self.assertEqual(d["reveal"], "wipe")
        self.assertNotIn("reveal_duration", d)   # never set: effect default


if __name__ == "__main__":
    unittest.main()
