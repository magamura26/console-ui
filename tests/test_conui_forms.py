"""
Headless tests for the console_ui forms/pages extensions.

IMPORTANT: these tests import ONLY console_ui.screen / themes / widgets / pages /
forms. They never import console_ui.app or console_ui.keyboard, which pull in
termios/tty at module top and fail to import on native Windows. Widgets are
driven directly (draw onto a Screen, feed keys to on_key) with a hand-rolled
fake app, so no RawMode / event loop is needed.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# console_ui/__init__.py eagerly imports .app -> .keyboard, which imports the
# Unix-only termios/tty at module scope. Those modules only touch termios inside
# RawMode methods we never call, so stubbing them (a no-op on real Unix, where
# the genuine modules import fine) lets these headless widget tests import the
# package on native Windows without a real TTY.
try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen
from console_ui.themes import THEMES
from console_ui.forms import FieldRow, HelpPane, StatusLog, _wrap
from console_ui.pages import Page, PageManager
from console_ui.widgets import Checkbox, Select, TextInput, Label

PAL = THEMES["syard"]


class FakeApp:
    """Mirrors the parts of App that widgets and PageManager touch."""

    def __init__(self):
        self.widgets = []
        self.focus_list = []
        self.focus_idx = 0
        self.zebra = True

    def add(self, w):
        self.widgets.append(w)
        if getattr(w, "focusable", True) and not getattr(w, "disabled", False):
            self.focus_list.append(w)
        return w

    def focused(self):
        return self.focus_list[self.focus_idx] if self.focus_list else None


def _row_text(scr, x, y, length):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(length))


class TestFieldRowValue(unittest.TestCase):
    def test_text_typing_updates_value(self):
        row = FieldRow(0, 0, "a.b", "Label", {"kind": "text"}, "")
        app = FakeApp()
        for ch in "cm01":
            row.on_key(ch, app)
        self.assertEqual(row.value, "cm01")

    def test_backspace(self):
        row = FieldRow(0, 0, "a.b", "Label", {"kind": "text"}, "abc")
        app = FakeApp()
        row.on_key("END", app)
        row.on_key("BACKSPACE", app)
        self.assertEqual(row.value, "ab")

    def test_bool_toggle(self):
        row = FieldRow(0, 0, "a.b", "TLS", {"kind": "bool"}, "false")
        self.assertEqual(row.value, "false")
        row.on_key(" ", FakeApp())
        self.assertEqual(row.value, "true")

    def test_secret_is_masked_control(self):
        row = FieldRow(0, 0, "a.b", "Pass", {"kind": "secret"}, "s3cret")
        self.assertIsInstance(row.control, TextInput)
        self.assertTrue(row.control.masked)
        self.assertEqual(row.value, "s3cret")

    def test_enum_value_from_selection(self):
        row = FieldRow(0, 0, "a.b", "Mode",
                       {"kind": "enum", "choices": ("none", "api", "manual")}, "api")
        self.assertIsInstance(row.control, Select)
        self.assertEqual(row.value, "api")
        row.control.sel = 2
        self.assertEqual(row.value, "manual")

    def test_value_setter(self):
        row = FieldRow(0, 0, "a.b", "Host", {"kind": "text"}, "")
        row.value = "idx-01"
        self.assertEqual(row.value, "idx-01")
        brow = FieldRow(0, 0, "a.b", "TLS", {"kind": "bool"}, "false")
        brow.value = "yes"
        self.assertEqual(brow.value, "true")


class TestFieldRowDraw(unittest.TestCase):
    def test_label_rendered(self):
        row = FieldRow(2, 3, "a.b", "Hostname", {"kind": "text"}, "x")
        scr = Screen(100, 34)
        row.draw(scr, PAL, FakeApp(), focused=False)
        # label starts at x+2 (after the focus marker gutter)
        self.assertEqual(_row_text(scr, 4, 3, 8), "Hostname")

    def test_error_marker_rendered_when_set(self):
        """C2: FieldRow is h=1 and reserves no error row. An active error is a
        ✗ in the control's right-edge cell, on the row itself (density rule 8);
        the row below it must stay untouched."""
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "abc")
        row.set_error("must be an integer")
        scr = Screen(100, 34)
        row.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(row.h, 1)
        mark_x = row.control.x + row.control.w - 1
        self.assertEqual(scr.ch[scr._i(mark_x, 3)], "✗")
        self.assertEqual(scr.ch[scr._i(mark_x, 4)], " ")   # no second row used

    def test_no_error_marker_when_clear(self):
        row = FieldRow(2, 3, "a.b", "Port", {"kind": "int"}, "8089")
        scr = Screen(100, 34)
        row.draw(scr, PAL, FakeApp(), focused=False)
        mark_x = row.control.x + row.control.w - 1
        self.assertNotEqual(scr.ch[scr._i(mark_x, 3)], "✗")
        # the row below is not part of the widget at all
        self.assertEqual(scr.ch[scr._i(2 + row.label_w, 4)], " ")


class TestHelpPane(unittest.TestCase):
    def test_provider_receives_focused_widget(self):
        seen = {}

        def provider(foc):
            seen["foc"] = foc
            return ["help line"]

        row = FieldRow(0, 5, "a.b", "L", {"kind": "text"}, "")
        app = FakeApp()
        app.add(row)
        pane = HelpPane(0, 0, 30, 6, provider)
        scr = Screen(100, 34)
        pane.draw(scr, PAL, app, focused=False)
        self.assertIs(seen["foc"], row)
        self.assertEqual(_row_text(scr, 2, 1, 9), "help line")

    def test_provider_exception_does_not_crash(self):
        def boom(foc):
            raise RuntimeError("nope")

        pane = HelpPane(0, 0, 30, 6, boom)
        scr = Screen(100, 34)
        pane.draw(scr, PAL, FakeApp(), focused=False)  # must not raise

    def test_long_line_wraps(self):
        long = "word " * 20
        pane = HelpPane(0, 0, 20, 8, lambda foc: [long.strip()])
        scr = Screen(100, 34)
        pane.draw(scr, PAL, FakeApp(), focused=False)
        # second wrapped line should have content on row 2
        self.assertNotEqual(scr.ch[scr._i(2, 2)], " ")


class TestStatusLog(unittest.TestCase):
    def test_append_and_tail_scroll(self):
        log = StatusLog(0, 0, 40, 5)   # 3 visible rows
        for i in range(10):
            log.append("info", f"line {i}")
        self.assertEqual(len(log.lines), 10)
        self.assertEqual(log.top, 10 - log._vis())

    def test_multiline_append_splits(self):
        log = StatusLog(0, 0, 40, 6)
        log.append("ok", "a\nb\nc")
        self.assertEqual(len(log.lines), 3)

    def test_draw_renders_tail(self):
        log = StatusLog(0, 0, 40, 5)
        log.append("error", "boom")
        scr = Screen(100, 34)
        log.draw(scr, PAL, FakeApp(), focused=False)
        self.assertEqual(_row_text(scr, 1, 1, 4), "boom")

    def test_scroll_keys_when_focusable(self):
        log = StatusLog(0, 0, 40, 5, focusable=True)
        for i in range(10):
            log.append("info", f"l{i}")
        log.on_key("HOME", None)
        self.assertEqual(log.top, 0)
        log.on_key("DOWN", None)
        self.assertEqual(log.top, 1)

    # -- wrap ---------------------------------------------------------------

    def test_long_line_wraps_to_multiple_rows(self):
        log = StatusLog(0, 0, 40, 6)  # iw = 38, 4 visible rows
        long_msg = " ".join(f"word{i}" for i in range(20))  # far > 38 chars
        log.append("info", long_msg)
        rows = log._rows()
        self.assertGreater(len(rows), 1)
        for role, seg in rows:
            self.assertLessEqual(len(seg), 38)
        # reassembling the wrapped segments must reproduce the original words
        self.assertEqual(" ".join(seg for _, seg in rows), long_msg)
        # follow-tail scroll math is based on visual rows, not raw messages
        self.assertEqual(log.top, max(0, len(rows) - log._vis()))

    def test_three_visual_line_message_does_not_collapse_scroll(self):
        log = StatusLog(0, 0, 20, 5)  # iw = 18, 3 visible rows
        msg = " ".join(f"tok{i}" for i in range(12))  # wraps to 3+ rows
        log.append("info", msg)
        rows = log._rows()
        self.assertGreaterEqual(len(rows), 3)
        # one logical message, but scrolling must see every visual row
        self.assertEqual(len(log.lines), 1)
        self.assertEqual(log.top, max(0, len(rows) - log._vis()))

    def test_no_write_beyond_bounds_at_various_widths(self):
        for w in (98, 118, 158):
            log = StatusLog(2, 1, w, 8, focusable=True)
            scr = Screen(w + 20, 20)
            for i in range(15):
                # mix of short and very long (multi-wrap) messages
                text = f"short {i}" if i % 2 else ("x" * (w * 2) + f" tail{i}")
                log.append("info", text)
            log.draw(scr, PAL, FakeApp(), focused=True)
            # nothing drawn to the right of the box
            for y in range(1, 1 + 8):
                self.assertEqual(_row_text(scr, log.x + w, y, 5), "     ",
                                  f"width={w} leaked past right edge at y={y}")
            # nothing drawn below the box
            for x in range(log.x, log.x + w):
                self.assertEqual(scr.ch[scr._i(x, log.y + 8)], " ",
                                  f"width={w} leaked past bottom edge at x={x}")
            # every rendered row is clipped to the inner width
            iw = w - 2
            for r in range(log._vis()):
                # positions iw+1.. are outside the box (past the right border)
                row_text = _row_text(scr, log.x + 1, log.y + 1 + r, iw + 5)
                self.assertEqual(row_text[iw + 1:].strip(), "",
                                  f"width={w} row {r} spilled past the box")

    def test_scroll_to_top_and_bottom_with_wrapped_lines(self):
        log = StatusLog(0, 0, 30, 6, focusable=True)  # iw=28, vis=4
        for i in range(5):
            log.append("info", " ".join(f"w{i}_{j}" for j in range(10)))
        rows = log._rows()
        n = len(rows)
        self.assertGreater(n, log._vis())  # must have wrapped enough to scroll
        log.on_key("END", None)
        self.assertEqual(log.top, max(0, n - log._vis()))
        log.on_key("HOME", None)
        self.assertEqual(log.top, 0)

    def test_empty_line_and_exact_width_edge_cases(self):
        log = StatusLog(0, 0, 20, 5)  # iw = 18
        log.append("info", "")
        self.assertEqual(log._rows()[-1], ("info", ""))
        log2 = StatusLog(0, 0, 20, 5)
        exact = "x" * 18  # exactly iw chars
        log2.append("ok", exact)
        rows = log2._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], ("ok", exact))


class TestPageManager(unittest.TestCase):
    def test_goto_mounts_widgets(self):
        class P(Page):
            def build(self, app):
                return [Label(0, 0, "hi"), TextInput(0, 1, value="x")]

        app = FakeApp()
        pm = PageManager(app)
        pm.goto(P())
        self.assertEqual(len(app.widgets), 2)
        self.assertEqual(len(app.focus_list), 1)  # Label not focusable
        self.assertEqual(app.focus_idx, 0)

    def test_back_returns_to_previous(self):
        class A(Page):
            def build(self, app):
                return [Label(0, 0, "A")]

        class B(Page):
            def build(self, app):
                return [Label(0, 0, "B")]

        app = FakeApp()
        pm = PageManager(app)
        a, b = A(), B()
        pm.goto(a)
        pm.goto(b)
        self.assertIs(pm.current, b)
        self.assertTrue(pm.back())
        self.assertIs(pm.current, a)
        self.assertFalse(pm.back())  # history now empty

    def test_on_leave_veto_blocks_goto(self):
        class Sticky(Page):
            def build(self, app):
                return []

            def on_leave(self, app):
                return False

        app = FakeApp()
        pm = PageManager(app)
        s = Sticky()
        pm.goto(s)
        moved = pm.goto(Page())
        self.assertFalse(moved)
        self.assertIs(pm.current, s)

    def test_refresh_rebuilds_current(self):
        calls = {"n": 0}

        class P(Page):
            def build(self, app):
                calls["n"] += 1
                return [Label(0, 0, "hi")]

        app = FakeApp()
        pm = PageManager(app)
        pm.goto(P())
        self.assertEqual(calls["n"], 1)
        pm.refresh()
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(app.widgets), 1)


class TestWrap(unittest.TestCase):
    def test_wraps_at_width(self):
        out = _wrap("aaa bbb ccc", 7)
        self.assertEqual(out, ["aaa bbb", "ccc"])

    def test_hard_breaks_long_token(self):
        out = _wrap("abcdefghij", 4)
        self.assertEqual(out, ["abcd", "efgh", "ij"])


if __name__ == "__main__":
    unittest.main()


class TestStatusLogIncrementalWrap(unittest.TestCase):
    """_rows() caches wrapped rows per source line: draw does not re-wrap,
    append wraps only the new line, a width change rebuilds everything."""

    def _counting(self):
        import console_ui.forms as forms_mod
        calls = []
        real = forms_mod._wrap

        def counting(s, width):
            calls.append(s)
            return real(s, width)
        return forms_mod, real, counting, calls

    def test_append_wraps_only_the_new_line(self):
        forms_mod, real, counting, calls = self._counting()
        log = StatusLog(0, 0, 30, 8)
        for i in range(50):
            log.append("info", "message %d with several words in it" % i)
        forms_mod._wrap = counting
        try:
            log.append("ok", "one more line")
            self.assertEqual(calls, ["one more line"])
            del calls[:]
            scr = Screen(40, 12)
            log.draw(scr, PAL, FakeApp(), focused=False)
            log.draw(scr, PAL, FakeApp(), focused=False)
            self.assertEqual(calls, [])
            del calls[:]
            log.append("warn", "two\nlines")
            self.assertEqual(calls, ["two", "lines"])
        finally:
            forms_mod._wrap = real

    def test_rows_match_a_full_rewrap(self):
        log = StatusLog(0, 0, 24, 6)
        for i in range(30):
            log.append("info", "日本語 %d " % i + "lorem ipsum dolor sit amet " * (i % 4))
        expected = [(r, seg) for r, t in log.lines for seg in _wrap(t, log._inner_w())]
        self.assertEqual(log._rows(), expected)
        self.assertEqual(log.top, max(0, len(expected) - log._vis()))

    def test_width_change_and_replaced_lines_rebuild(self):
        forms_mod, real, counting, calls = self._counting()
        log = StatusLog(0, 0, 30, 8)
        for i in range(5):
            log.append("info", "message %d with several words in it" % i)
        forms_mod._wrap = counting
        try:
            log.w = 20
            rows = log._rows()
            self.assertEqual(len(calls), 5)
            self.assertEqual(rows, [(r, seg) for r, t in log.lines
                                    for seg in _wrap(t, log._inner_w())])
            del calls[:]
            log.lines = [("ok", "fresh")]
            self.assertEqual(log._rows(), [("ok", "fresh")])
            self.assertEqual(calls, ["fresh"])
            del calls[:]
            log.lines.pop()              # shrank in place -> rebuilt, no stale rows
            self.assertEqual(log._rows(), [])
            log.clear()
            self.assertEqual(log._rows(), [])
            log.append("info", "after clear")
            self.assertEqual(log._rows(), [("info", "after clear")])
        finally:
            forms_mod._wrap = real

    def test_draw_cost_flat_in_history_length(self):
        import time
        scr = Screen(140, 70)

        def cost(n):
            log = StatusLog(2, 2, 100, 40)
            for i in range(n):
                log.append("info", "line %d " % i + "word " * 12)
            log.draw(scr, PAL, FakeApp(), focused=False)
            t0 = time.perf_counter()
            for _ in range(20):
                log.draw(scr, PAL, FakeApp(), focused=False)
            return time.perf_counter() - t0
        small, big = cost(50), cost(2000)
        self.assertLess(big, small * 3, (small, big))


def _wrap_reference(s, width):
    """The pre-optimisation _wrap, kept verbatim as the oracle."""
    if width <= 0:
        return [s]
    words = s.split(" ")
    lines, cur = [], ""
    for w in words:
        if not cur:
            cur = w
        elif _dw(cur) + 1 + _dw(w) <= width:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    out = []
    for ln in lines:
        while _dw(ln) > width:
            head = Screen.fit(ln, width, ellipsis=False)
            if not head:
                break
            out.append(head)
            ln = ln[len(head):]
        out.append(ln)
    return out


_dw = Screen.display_width


class TestWrapMatchesReference(unittest.TestCase):
    CORPUS = [
        "", " ", "  double  spaces  ", "single", "a b c d e f g h i j k l m n",
        "the quick brown fox jumps over the lazy dog " * 5,
        "日本語のテキストは 二幅文字で 構成されています " * 3,
        "mixed 日本語 and ascii words 幅 here", "é é é é é é é é é é é é",
        "é combining é marks é here", "x" * 50,
        "supercalifragilistic日本語expialidocious short", "trailing space ",
        " leading", "wide日本語日本語日本語日本語日本語日本語日本語日本語日本語 tail",
    ]

    def test_identical_output_for_every_width(self):
        for s in self.CORPUS:
            for width in (0, 1, 2, 3, 5, 8, 13, 21, 40, 200):
                with self.subTest(s=s, width=width):
                    self.assertEqual(_wrap(s, width), _wrap_reference(s, width))


class TestPageManagerMount(unittest.TestCase):
    class RichApp(FakeApp):
        """FakeApp plus the App attributes _mount has to reset."""

        def __init__(self):
            super().__init__()
            self.by_name = {}
            self._drag = None
            self._last_click = None

        def add(self, w):
            super().add(w)
            if getattr(w, "name", None):
                self.by_name[w.name] = w
            return w

    def test_on_enter_runs_after_build_and_sees_the_widgets(self):
        order = []

        class P(Page):
            def build(self, app):
                order.append("build")
                return [Label(0, 0, "hi")]

            def on_enter(self, app):
                order.append(("enter", len(app.widgets)))

        pm = PageManager(FakeApp())
        pm.goto(P())
        self.assertEqual(order, ["build", ("enter", 1)])

    def test_by_name_does_not_leak_across_pages(self):
        class A(Page):
            def build(self, app):
                ti = TextInput(0, 0, value="a")
                ti.name = "host"
                return [ti]

        class B(Page):
            def build(self, app):
                return [Label(0, 0, "no names here")]

        app = self.RichApp()
        pm = PageManager(app)
        pm.goto(A())
        self.assertIn("host", app.by_name)
        pm.goto(B())
        self.assertEqual(app.by_name, {})

    def test_navigating_from_a_mouse_handler_drops_the_dead_capture(self):
        app = self.RichApp()
        pm = PageManager(app)

        class B(Page):
            def build(self, app):
                return [Label(0, 0, "B")]

        class A(Page):
            def build(self, app):
                from console_ui.widgets import Button
                return [Button(0, 0, "&Go", on_activate=lambda a: pm.goto(B()))]

        pm.goto(A())
        btn = app.widgets[0]
        app._drag = btn                      # what App does on MOUSE_DOWN
        app._last_click = (0.0, 0, 0, 0, btn)
        btn.on_click(app, 0, 0)              # handler navigates mid-press
        self.assertIsNone(app._drag)
        self.assertIsNone(app._last_click)
        self.assertNotIn(btn, app.widgets)

    def test_plain_fake_app_without_those_attributes_still_mounts(self):
        pm = PageManager(FakeApp())
        pm.goto(Page())
        self.assertEqual(pm.current.__class__, Page)
