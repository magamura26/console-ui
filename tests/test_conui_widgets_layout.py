"""
Headless tests for console_ui.widgets_layout (E1 — containers and structure)
plus the focus-ring flattening that makes containers reachable by Tab.

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, drive widgets directly (draw/on_key/on_click/on_drag/
on_wheel), never call app.run() / RawMode. Imports ONLY console_ui.

Two host flavours are exercised on purpose:

* a real ``App`` — the flattened ring: children hold focus themselves and the
  app dispatches keys straight to them;
* ``FakeApp`` (no ``_focus_ring``) — the container's own fallback ring, used by
  older embedders, where the container routes keys to its focused child.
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

from console_ui import i18n
from console_ui.app import App, HINTS
from console_ui.screen import BOX, Screen
from console_ui.themes import THEMES
from console_ui.widgets import Button, Checkbox, Label, Widget
from console_ui.widgets_layout import (
    Collapsible, Rule, Segmented, SplitPane, Tabs,
)

PAL = THEMES["syard"]
SGL = BOX["single"]


class FakeApp:
    """A host WITHOUT ``_focus_ring`` — exercises the container fallback."""

    def __init__(self, cols=100, rows=34):
        self.cols, self.rows = cols, rows
        self.widgets, self.focus_list, self.focus_idx = [], [], 0
        self.zebra = True

    def add(self, w):
        self.widgets.append(w)
        if getattr(w, "focusable", True) and not getattr(w, "disabled", False):
            self.focus_list.append(w)
        return w

    def focused(self):
        return self.focus_list[self.focus_idx] if self.focus_list else None


class Probe(Widget):
    """Leaf widget that records every event it is handed, with local coords."""

    kind = "probe"

    def __init__(self, x, y, w=6, h=1, ch="p", **kw):
        super().__init__(x, y, w, h, **kw)
        self.ch = ch
        self.events = []
        self.drawn_focused = None
        self.draws = 0

    def draw(self, scr, t, app, focused):
        self.draws += 1
        self.drawn_focused = focused
        scr.fill(self.x, self.y, self.w, self.h, self.ch, "text", "winBg", 0)

    def on_key(self, key, app):
        self.events.append(("key", key))
        return key == "X"          # only "X" is consumed

    def on_click(self, app, lx, ly):
        self.events.append(("click", lx, ly))

    def on_drag(self, app, lx, ly):
        self.events.append(("drag", lx, ly))

    def on_release(self, app, lx, ly):
        self.events.append(("release", lx, ly))

    def on_wheel(self, d, app):
        self.events.append(("wheel", d))
        return True


def row_text(scr, x0, y, w):
    return "".join(scr.ch[scr._i(x0 + k, y)] for k in range(w))


def blank(cols=60, rows=20):
    s = Screen(cols, rows)
    s.clear()
    return s


# ---------------------------------------------------------------------------
class TabsDrawTests(unittest.TestCase):
    def test_strip_on_the_top_frame_line(self):
        t = Tabs(0, 0, 30, 6, pages=[("Files", []), ("Search", []), ("Log", [])])
        s = blank()
        t.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 0, 0, 30),
                         "┌ Files ┬ Search ┬ Log ──────┐")
        # the strip costs no content row: row 1 is already interior
        self.assertEqual(row_text(s, 0, 1, 3), "│  ")

    def test_strip_on_the_bottom_frame_line_uses_bottom_tees(self):
        t = Tabs(0, 0, 24, 5, pages=[("A", []), ("B", [])], position="bottom")
        s = blank()
        t.draw(s, PAL, None, False)
        self.assertEqual(t.strip_y(), 4)
        line = row_text(s, 0, 4, 24)
        self.assertTrue(line.startswith("└ A ┴ B "), line)
        self.assertTrue(line.endswith("┘"), line)
        self.assertEqual(row_text(s, 0, 0, 3), "┌──")   # top line stays plain

    def test_position_border_is_an_alias_for_top(self):
        t = Tabs(0, 0, 20, 5, pages=[("A", [])], position="border")
        self.assertEqual(t.strip_y(), t.y)

    def test_tabs_that_do_not_fit_are_dropped_not_overdrawn(self):
        t = Tabs(0, 0, 12, 5, pages=[("Alpha", []), ("Beta", []), ("Gamma", [])])
        spans = t.tab_spans()
        self.assertEqual([i for _a, _b, i, _l in spans], [0])
        s = blank()
        t.draw(s, PAL, None, False)
        line = row_text(s, 0, 0, 12)
        self.assertTrue(line.startswith("┌ Alpha "), line)
        self.assertTrue(line.endswith("┐"), line)

    def test_long_title_is_ellipsised_never_clipped_hard(self):
        t = Tabs(0, 0, 14, 5, pages=[("Configuration", [])])
        (_x0, _x1, _i, label), = t.tab_spans()
        self.assertTrue(label.endswith("… "), repr(label))

    def test_only_the_active_page_is_drawn(self):
        a, b = Probe(2, 2, ch="a"), Probe(2, 2, ch="b")
        t = Tabs(0, 0, 20, 6, pages=[("A", [a]), ("B", [b])])
        s = blank()
        t.draw(s, PAL, None, False)
        self.assertEqual(a.draws, 1)
        self.assertEqual(b.draws, 0)
        self.assertEqual(row_text(s, 2, 2, 6), "aaaaaa")
        t.select(1)
        s = blank()
        t.draw(s, PAL, None, False)
        self.assertEqual(b.draws, 1)
        self.assertEqual(row_text(s, 2, 2, 6), "bbbbbb")

    def test_hidden_child_is_not_drawn(self):
        p = Probe(2, 2, ch="a", hidden=True)
        t = Tabs(0, 0, 20, 6, pages=[("A", [p])])
        t.draw(blank(), PAL, None, False)
        self.assertEqual(p.draws, 0)


class TabsBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.a, self.b = Probe(2, 2, ch="a"), Probe(2, 3, ch="b")
        self.t = Tabs(0, 0, 24, 8,
                      pages=[("A", [self.a]), ("B", [self.b])],
                      on_change=lambda i, app: self.seen.append(i))

    def test_children_is_the_active_pages_widgets(self):
        self.assertEqual(self.t.children(), (self.a,))
        self.t.select(1)
        self.assertEqual(self.t.children(), (self.b,))

    def test_select_fires_on_change_only_on_a_real_change(self):
        self.assertTrue(self.t.select(1))
        self.assertFalse(self.t.select(1))
        self.assertEqual(self.seen, [1])

    def test_select_wraps(self):
        self.t.select(-1)
        self.assertEqual(self.t.sel, 1)
        self.t.select(2)
        self.assertEqual(self.t.sel, 0)

    def test_arrow_keys_switch_pages(self):
        app = FakeApp()
        self.assertTrue(self.t.on_key("RIGHT", app))
        self.assertEqual(self.t.sel, 1)
        self.assertTrue(self.t.on_key("LEFT", app))
        self.assertEqual(self.t.sel, 0)

    def test_ctrl_pgup_pgdn_switch_pages(self):
        app = FakeApp()
        self.t.on_key("CTRL_PGDN", app)
        self.assertEqual(self.t.sel, 1)
        self.t.on_key("CTRL_PGUP", app)
        self.assertEqual(self.t.sel, 0)

    def test_single_page_tabs_does_not_swallow_the_arrow_keys(self):
        one = Tabs(0, 0, 20, 5, pages=[("Only", [])])
        self.assertFalse(one.on_key("LEFT", FakeApp()))
        self.assertFalse(one.on_key("RIGHT", FakeApp()))

    def test_no_pages_at_all_is_inert(self):
        empty = Tabs(0, 0, 20, 5)
        self.assertEqual(empty.children(), ())
        self.assertIsNone(empty.active())
        self.assertFalse(empty.select(0))
        empty.draw(blank(), PAL, None, False)

    def test_click_on_the_strip_selects_that_tab(self):
        app = FakeApp()
        x0, _x1, _i, _l = self.t.tab_spans()[1]
        self.t.on_click(app, x0 - self.t.x, 0)
        self.assertEqual(self.t.sel, 1)
        self.assertEqual(self.seen, [1])
        # a click on the strip must not be routed to a child
        self.assertEqual(self.a.events, [])

    def test_click_in_the_content_routes_to_the_child_with_local_coords(self):
        app = FakeApp()
        # the probe sits at (2, 2) and is 6 wide: absolute (4, 2) = local (2, 0)
        self.t.on_click(app, 4, 2)
        self.assertEqual(self.a.events, [("click", 2, 0)])
        self.assertEqual(self.b.events, [])

    def test_drag_and_release_reach_the_child_that_took_the_press(self):
        app = FakeApp()
        self.t.on_click(app, 4, 2)
        self.t.on_drag(app, 5, 2)
        self.t.on_release(app, 5, 2)
        self.assertEqual(self.a.events,
                         [("click", 2, 0), ("drag", 3, 0), ("release", 3, 0)])

    def test_click_over_empty_content_hits_nothing(self):
        app = FakeApp()
        self.t.on_click(app, 18, 6)
        self.t.on_drag(app, 18, 6)
        self.assertEqual(self.a.events, [])

    def test_switching_pages_resets_the_fallback_focus_index(self):
        self.t.focus_i = 3
        self.t.select(1)
        self.assertEqual(self.t.focus_i, 0)

    def test_fallback_ring_forwards_keys_to_the_focused_child_only(self):
        """A host with no _focus_ring: the container routes keys itself."""
        app = FakeApp()
        self.assertTrue(self.t.on_key("X", app))          # probe consumes "X"
        self.assertEqual(self.a.events, [("key", "X")])
        self.assertEqual(self.b.events, [])               # inactive page: never
        self.t.select(1)
        self.t.on_key("X", app)
        self.assertEqual(self.b.events, [("key", "X")])
        self.assertEqual(self.a.events, [("key", "X")])   # unchanged

    def test_flattened_host_never_double_routes_keys(self):
        """With a real App the child has real focus, so the container must not
        forward the key a second time."""
        app = App(cols=60, rows=20)
        app.add(self.t)
        self.assertFalse(self.t.on_key("X", app))
        self.assertEqual(self.a.events, [])

    def test_wheel_goes_to_the_child_that_last_saw_a_press(self):
        app = FakeApp()
        self.t.on_click(app, 4, 2)
        self.assertTrue(self.t.on_wheel(1, app))
        self.assertIn(("wheel", 1), self.a.events)

    def test_props_and_kind(self):
        self.assertEqual(Tabs.kind, "tabs")
        names = [p[0] for p in Tabs.PROPS]
        for base in ("x", "y", "w", "h", "name", "hidden", "frame"):
            self.assertIn(base, names)
        for own in ("pages", "sel", "position", "on_change"):
            self.assertIn(own, names)


# ---------------------------------------------------------------------------
class SegmentedTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.g = Segmented(1, 2, options=["Single", "Multi", "SHC"],
                           on_change=lambda i, app: self.seen.append(i))

    def test_render(self):
        s = blank()
        self.g.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 1, 2, self.g.w), "[ Single │ Multi │ SHC ]")
        self.assertEqual(self.g.w, Segmented.width_for(["Single", "Multi", "SHC"]))
        self.assertEqual(self.g.h, 1)
        self.assertEqual(self.g.frame, "none")

    def test_separator_is_the_single_box_v(self):
        s = blank()
        self.g.draw(s, PAL, None, False)
        x0, _x1, _i = self.g.spans()[1]
        self.assertEqual(s.ch[s._i(x0 - 1, 2)], SGL["v"])

    def test_arrows_select_and_wrap(self):
        app = FakeApp()
        self.assertTrue(self.g.on_key("RIGHT", app))
        self.assertEqual(self.g.sel, 1)
        self.g.on_key("LEFT", app)
        self.g.on_key("LEFT", app)
        self.assertEqual(self.g.sel, 2)                 # wrapped
        self.assertEqual(self.seen, [1, 0, 2])

    def test_home_and_end(self):
        app = FakeApp()
        self.g.on_key("END", app)
        self.assertEqual(self.g.sel, 2)
        self.g.on_key("HOME", app)
        self.assertEqual(self.g.sel, 0)

    def test_click_selects_the_segment_under_the_pointer(self):
        app = FakeApp()
        x0, _x1, _i = self.g.spans()[2]
        self.g.on_click(app, x0 - self.g.x, 0)
        self.assertEqual(self.g.sel, 2)
        self.assertEqual(self.seen, [2])
        # clicking the same segment again fires nothing more
        self.g.on_click(app, x0 - self.g.x, 0)
        self.assertEqual(self.seen, [2])

    def test_click_on_a_separator_selects_nothing(self):
        app = FakeApp()
        x0, _x1, _i = self.g.spans()[1]
        self.g.on_click(app, x0 - 1 - self.g.x, 0)
        self.assertEqual(self.g.sel, 0)
        self.assertEqual(self.seen, [])

    def test_wheel(self):
        app = FakeApp()
        self.assertTrue(self.g.on_wheel(1, app))
        self.assertEqual(self.g.sel, 1)
        self.g.on_wheel(-1, app)
        self.assertEqual(self.g.sel, 0)

    def test_disabled_is_inert(self):
        d = Segmented(0, 0, options=["A", "B"], sel=0,
                      on_change=lambda i, a: self.seen.append(i), disabled=True)
        app = FakeApp()
        self.assertFalse(d.on_key("RIGHT", app))
        d.on_click(app, 2, 0)
        self.assertFalse(d.on_wheel(1, app))
        self.assertEqual(d.sel, 0)
        self.assertEqual(self.seen, [])

    def test_empty_options(self):
        e = Segmented(0, 0)
        self.assertEqual(e.w, 2)
        self.assertFalse(e.on_key("RIGHT", FakeApp()))
        e.draw(blank(), PAL, None, False)

    def test_reuses_the_segmented_hint_already_in_app_HINTS(self):
        """app.py has shipped a "segmented" HINTS entry with no class behind
        it; Segmented.kind adopts it instead of redefining it."""
        self.assertEqual(Segmented.kind, "segmented")
        self.assertEqual(i18n.t(HINTS["segmented"]), "←→: switch")

    def test_the_module_registers_its_own_kinds(self):
        from console_ui.widgets import REGISTRY
        for k in ("tabs", "collapsible", "splitpane"):
            self.assertTrue(REGISTRY[k].hint, k)
        self.assertEqual(REGISTRY["rule"].hint, "")


# ---------------------------------------------------------------------------
class CollapsibleTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.p = Probe(2, 4, ch="c")
        self.c = Collapsible(1, 3, 20, "Advanced", children=[self.p],
                             on_toggle=lambda o, app: self.seen.append(o))

    def test_closed_header(self):
        s = blank()
        self.c.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 1, 3, 11), "▸ Advanced ")
        self.assertEqual(self.c.h, 1)
        self.assertEqual(self.p.draws, 0)

    def test_open_header_and_body(self):
        self.c.set_open(True)
        s = blank()
        self.c.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 1, 3, 11), "▾ Advanced ")
        self.assertEqual(self.p.draws, 1)
        self.assertEqual(self.c.h, 2)              # header + one body row

    def test_children_visibility(self):
        self.assertEqual(self.c.children(), ())
        self.c.set_open(True)
        self.assertEqual(self.c.children(), (self.p,))
        self.c.set_open(False)
        self.assertEqual(self.c.children(), ())

    def test_enter_and_space_toggle(self):
        app = FakeApp()
        self.assertTrue(self.c.on_key("ENTER", app))
        self.assertTrue(self.c.open)
        self.assertTrue(self.c.on_key(" ", app))
        self.assertFalse(self.c.open)
        self.assertEqual(self.seen, [True, False])

    def test_right_opens_left_closes(self):
        app = FakeApp()
        self.assertTrue(self.c.on_key("RIGHT", app))
        self.assertTrue(self.c.open)
        self.assertTrue(self.c.on_key("LEFT", app))
        self.assertFalse(self.c.open)

    def test_toggle_fires_only_on_a_real_change(self):
        self.assertFalse(self.c.set_open(False))
        self.assertEqual(self.seen, [])

    def test_click_on_the_header_toggles(self):
        app = FakeApp()
        self.c.on_click(app, 3, 0)
        self.assertTrue(self.c.open)
        self.assertEqual(self.p.events, [])

    def test_click_in_the_body_routes_to_a_child(self):
        self.c.set_open(True)
        app = FakeApp()
        self.c.on_click(app, 3, 1)          # absolute (4, 4) = probe local (2, 0)
        self.assertEqual(self.p.events, [("click", 2, 0)])

    def test_long_title_is_clipped_to_the_width(self):
        wide = Collapsible(0, 0, 8, "A very long section title")
        s = blank()
        wide.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 0, 0, 9), "▸ A ver… ")

    def test_disabled_is_inert(self):
        d = Collapsible(0, 0, 10, "T", children=[Probe(0, 1)])
        d.disabled = True
        app = FakeApp()
        self.assertFalse(d.on_key("ENTER", app))
        d.on_click(app, 1, 0)
        self.assertFalse(d.open)

    def test_props_and_kind(self):
        self.assertEqual(Collapsible.kind, "collapsible")
        names = [p[0] for p in Collapsible.PROPS]
        for own in ("title", "children", "open", "on_toggle"):
            self.assertIn(own, names)


# ---------------------------------------------------------------------------
class SplitPaneTests(unittest.TestCase):
    def make(self, **kw):
        kw.setdefault("first", Probe(0, 0, ch="1", frame="none"))
        kw.setdefault("second", Probe(0, 0, ch="2", frame="none"))
        return SplitPane(0, 0, 21, 7, **kw)

    def test_horizontal_layout_assigns_child_rects(self):
        sp = self.make(orientation="h", ratio=0.5)
        self.assertEqual(sp._div, 10)
        self.assertEqual((sp.first.x, sp.first.w), (0, 10))
        self.assertEqual((sp.second.x, sp.second.w), (11, 10))
        self.assertEqual(sp.first.h, 7)

    def test_vertical_layout_assigns_child_rects(self):
        sp = SplitPane(0, 0, 21, 7, orientation="v", ratio=0.5,
                       first=Probe(0, 0, ch="1", frame="none"),
                       second=Probe(0, 0, ch="2", frame="none"))
        self.assertEqual(sp._div, 3)
        self.assertEqual((sp.first.y, sp.first.h), (0, 3))
        self.assertEqual((sp.second.y, sp.second.h), (4, 3))
        self.assertEqual(sp.first.w, 21)

    def test_children_are_both_panes(self):
        sp = self.make()
        self.assertEqual(sp.children(), (sp.first, sp.second))

    def test_it_is_not_a_focus_stop_of_its_own(self):
        self.assertIs(SplitPane.focus_self, False)

    def test_unjoined_divider_glyph(self):
        sp = self.make()
        s = blank()
        sp.draw(s, PAL, None, False)
        for j in range(7):
            self.assertEqual(s.ch[s._i(10, j)], SGL["v"])

    def test_vertical_unjoined_divider_glyph(self):
        sp = SplitPane(0, 0, 21, 7, orientation="v",
                       first=Probe(0, 0, ch="1", frame="none"),
                       second=Probe(0, 0, ch="2", frame="none"))
        s = blank()
        sp.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 0, sp._div, 21), SGL["h"] * 21)

    def test_boxed_children_share_one_border_that_joins_into_tees(self):
        class Boxed(Widget):
            def draw(self, scr, t, app, focused):
                scr.box(self.x, self.y, self.w, self.h, "border", "winBg")

        sp = SplitPane(0, 0, 21, 7, first=Boxed(0, 0), second=Boxed(0, 0))
        self.assertTrue(sp.joined())
        # overlapping layout: the two boxes meet in the divider column
        self.assertEqual(sp.first.w + sp.second.w, 21 + 1)
        s = blank()
        sp.draw(s, PAL, None, False)
        d = sp._div
        self.assertEqual(s.ch[s._i(d, 0)], SGL["tt"])       # ┬
        self.assertEqual(s.ch[s._i(d, 6)], SGL["bt"])       # ┴
        self.assertEqual(s.ch[s._i(d, 3)], SGL["v"])

    def test_vertical_boxed_children_join_into_side_tees(self):
        class Boxed(Widget):
            def draw(self, scr, t, app, focused):
                scr.box(self.x, self.y, self.w, self.h, "border", "winBg")

        sp = SplitPane(0, 0, 21, 9, orientation="v",
                       first=Boxed(0, 0), second=Boxed(0, 0))
        s = blank()
        sp.draw(s, PAL, None, False)
        d = sp._div
        self.assertEqual(s.ch[s._i(0, d)], SGL["lt"])       # ├
        self.assertEqual(s.ch[s._i(20, d)], SGL["rt"])      # ┤

    def test_drag_the_divider_resizes(self):
        sp = self.make(ratio=0.5)
        app = FakeApp()
        sp.on_click(app, sp._div, 3)
        self.assertTrue(sp._resizing)
        sp.on_drag(app, 4, 3)
        self.assertEqual(sp._div, 4)
        self.assertEqual(sp.first.w, 4)
        sp.on_release(app, 4, 3)
        self.assertFalse(sp._resizing)
        # the press went to the divider, not to a pane
        self.assertEqual(sp.first.events, [])

    def test_drag_respects_min_size_on_both_sides(self):
        sp = self.make(ratio=0.5, min_size=5)
        app = FakeApp()
        sp.on_click(app, sp._div, 0)
        sp.on_drag(app, 0, 0)                 # yank it all the way left
        self.assertEqual(sp._div, 5)
        self.assertEqual(sp.first.w, 5)
        sp.on_drag(app, 40, 0)                # and all the way right
        self.assertEqual(sp._div, 15)
        self.assertEqual(sp.second.w, 5)

    def test_asymmetric_min_size_pair(self):
        sp = self.make(ratio=0.5, min_size=(8, 3))
        self.assertEqual(sp.mins(), (8, 3))
        sp.set_ratio(0.0)
        self.assertEqual(sp._div, 8)
        sp.set_ratio(1.0)
        self.assertEqual(sp._div, 21 - 1 - 3)

    def test_ratio_is_snapped_to_the_clamped_divider(self):
        sp = self.make(ratio=0.5, min_size=5)
        sp.set_ratio(0.0)
        self.assertAlmostEqual(sp.ratio, 5 / 20.0)
        self.assertGreaterEqual(sp.ratio, 0.0)

    def test_min_sizes_that_cannot_both_fit_centre_the_divider(self):
        sp = SplitPane(0, 0, 7, 5, min_size=20,
                       first=Probe(0, 0, frame="none"),
                       second=Probe(0, 0, frame="none"))
        self.assertEqual(sp._div, 3)

    def test_click_off_the_divider_routes_to_the_pane(self):
        sp = self.make()
        app = FakeApp()
        sp.on_click(app, 2, 1)
        self.assertEqual(sp.first.events, [("click", 2, 1)])
        sp.on_drag(app, 3, 1)
        self.assertEqual(sp.first.events[-1], ("drag", 3, 1))
        sp.on_release(app, 3, 1)
        self.assertEqual(sp.first.events[-1], ("release", 3, 1))

    def test_missing_panes_are_tolerated(self):
        sp = SplitPane(0, 0, 11, 5)
        self.assertEqual(sp.children(), ())
        self.assertFalse(sp.joined())
        sp.draw(blank(), PAL, None, False)

    def test_props_and_kind(self):
        self.assertEqual(SplitPane.kind, "splitpane")
        names = [p[0] for p in SplitPane.PROPS]
        for own in ("orientation", "ratio", "first", "second", "min_size"):
            self.assertIn(own, names)


# ---------------------------------------------------------------------------
class RuleTests(unittest.TestCase):
    def test_plain_horizontal(self):
        r = Rule(2, 3, 10)
        self.assertEqual((r.w, r.h), (10, 1))
        self.assertFalse(r.focusable)
        s = blank()
        r.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 2, 3, 10), SGL["h"] * 10)

    def test_titled_horizontal(self):
        r = Rule(0, 1, 20, "Activity")
        s = blank()
        r.draw(s, PAL, None, False)
        self.assertEqual(row_text(s, 0, 1, 20), "─ Activity ─────────")

    def test_centered_title(self):
        r = Rule(0, 1, 20, "Act", align="center")
        s = blank()
        r.draw(s, PAL, None, False)
        line = row_text(s, 0, 1, 20)
        self.assertIn("Act", line)
        self.assertTrue(line.startswith("─") and line.endswith("─"), line)

    def test_vertical_is_one_column_of_w_rows_and_ignores_the_title(self):
        r = Rule(4, 2, 5, "ignored", orientation="v")
        self.assertEqual((r.w, r.h), (1, 5))
        self.assertEqual(r.length(), 5)
        s = blank()
        r.draw(s, PAL, None, False)
        for j in range(5):
            self.assertEqual(s.ch[s._i(4, 2 + j)], SGL["v"])
        # nothing of the title leaked anywhere on those rows
        for j in range(5):
            self.assertEqual(row_text(s, 4, 2 + j, 8), SGL["v"] + " " * 7)

    def test_zero_width_is_harmless(self):
        r = Rule(0, 0, 0, "x")
        r.draw(blank(), PAL, None, False)

    def test_props_and_kind(self):
        self.assertEqual(Rule.kind, "rule")
        names = [p[0] for p in Rule.PROPS]
        for own in ("title", "orientation", "align"):
            self.assertIn(own, names)


# ---------------------------------------------------------------------------
class FocusRingTests(unittest.TestCase):
    """The one coordinated app.py change: App._focus_ring()."""

    def test_zero_containers_is_byte_identical_to_focus_list(self):
        app = App(cols=80, rows=24)
        ws = [Button(1, 1, "&One"), Checkbox(1, 2, "Two"), Label(1, 3, "lbl"),
              Button(1, 4, "Three"), Checkbox(1, 5, "Four", disabled=True),
              Button(1, 6, "Five", ), Checkbox(1, 7, "Six")]
        ws[5].hidden = True
        for w in ws:
            app.add(w)
        ring = app._focus_ring()
        # same length, same objects, same order — not merely equal
        self.assertEqual(len(ring), len(app.focus_list))
        for got, want in zip(ring, app.focus_list):
            self.assertIs(got, want)
        self.assertEqual(ring, app.focus_list)
        self.assertIsNot(ring, app.focus_list)          # a fresh list each call

    def test_hidden_or_disabled_after_add_leave_the_ring(self):
        app = App(cols=80, rows=24)
        b1 = app.add(Button(1, 1, "One"))
        b2 = app.add(Button(1, 2, "Two"))
        b3 = app.add(Button(1, 3, "Three"))
        app.focus_idx = 1                              # on b2
        self.assertIs(app.focused(), b2)
        b2.hidden = True
        self.assertEqual(app._focus_ring(), [b1, b3])
        self.assertIs(app.focused(), b3)               # moved on, not stuck
        self.assertIn(b2, app.focus_list)              # the list itself is untouched
        b3.disabled = True
        self.assertEqual(app._focus_ring(), [b1])
        b2.hidden = False
        b3.disabled = False
        self.assertEqual(app._focus_ring(), [b1, b2, b3])
        # same filter in front of the container walk
        tabs = app.add(Tabs(1, 5, 30, 8, [("A", [Button(2, 7, "a1")])]))
        tabs.hidden = True
        self.assertEqual(app._focus_ring(), [b1, b2, b3])

    def test_enter_does_not_activate_a_widget_hidden_after_add(self):
        app = App(cols=80, rows=24)
        fired = []
        b1 = app.add(Button(1, 1, "One", on_activate=lambda a: fired.append("one")))
        b2 = app.add(Button(1, 2, "Two", on_activate=lambda a: fired.append("two")))
        app._focus_widget(b2)
        b2.hidden = True
        app._dispatch("ENTER")
        self.assertEqual(fired, ["one"])
        self.assertIs(app.focused(), b1)

    def test_leaf_cache_follows_focus_list_changes(self):
        app = App(cols=80, rows=24)
        b1 = app.add(Button(1, 1, "One"))
        self.assertEqual(app._focus_ring(), [b1])
        self.assertTrue(app._ring_leaf)
        b2 = app.add(Button(1, 2, "Two"))          # add() after a cached ring
        self.assertEqual(app._focus_ring(), [b1, b2])
        tabs = Tabs(1, 3, 30, 8, [("A", [Button(2, 5, "a1")])])
        app.add(tabs)                              # a container appears
        ring = app._focus_ring()
        self.assertFalse(app._ring_leaf)
        self.assertEqual(ring[:3], [b1, b2, tabs])
        self.assertEqual(len(ring), 4)
        app.focus_list.remove(tabs)                # direct list edit
        self.assertEqual(app._focus_ring(), [b1, b2])
        self.assertTrue(app._ring_leaf)
        app.focus_list[:] = []
        self.assertEqual(app._focus_ring(), [])

    def test_empty_app_has_an_empty_ring(self):
        app = App(cols=40, rows=10)
        self.assertEqual(app._focus_ring(), [])
        self.assertIsNone(app.focused())

    def test_tree_instance_attribute_named_children_does_not_break_the_ring(self):
        """widgets_data.Tree stores a callable in self.children; the ring must
        resolve the hook through the class, not the instance."""
        from console_ui.widgets_data import Tree
        app = App(cols=80, rows=24)
        t = Tree(0, 0, 30, 8, roots=["a"], children=lambda n: [])
        app.add(t)
        self.assertEqual(app._focus_ring(), [t])

    def test_tabs_children_are_spliced_in_behind_the_strip(self):
        app = App(cols=80, rows=24)
        before = Button(1, 1, "Before")
        a1, a2 = Probe(2, 4), Probe(2, 5)
        b1 = Probe(2, 4, ch="b")
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1, a2]), ("B", [b1])])
        after = Button(1, 14, "After")
        app.add_all(before, tabs, after)
        self.assertEqual(app._focus_ring(), [before, tabs, a1, a2, after])
        tabs.select(1)
        self.assertEqual(app._focus_ring(), [before, tabs, b1, after])

    def test_tab_cycling_reaches_into_the_active_page(self):
        app = App(cols=80, rows=24)
        a1, a2 = Probe(2, 4), Probe(2, 5)
        b1 = Probe(2, 4, ch="b")
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1, a2]), ("B", [b1])])
        app.add(tabs)
        self.assertIs(app.focused(), tabs)
        app._dispatch("TAB")
        self.assertIs(app.focused(), a1)
        app._dispatch("TAB")
        self.assertIs(app.focused(), a2)
        app._dispatch("TAB")
        self.assertIs(app.focused(), tabs)              # wrapped
        app._dispatch("BACKTAB")
        self.assertIs(app.focused(), a2)

    def test_keys_dispatch_straight_to_the_focused_child(self):
        app = App(cols=80, rows=24)
        a1 = Probe(2, 4)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1])])
        app.add(tabs)
        app._dispatch("TAB")
        self.assertIs(app.focused(), a1)
        app._dispatch("X")
        self.assertEqual(a1.events, [("key", "X")])

    def test_switching_pages_changes_what_tab_can_reach(self):
        app = App(cols=80, rows=24)
        a1 = Probe(2, 4)
        b1 = Probe(2, 4, ch="b")
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1]), ("B", [b1])])
        app.add(tabs)
        app._dispatch("TAB")
        self.assertIs(app.focused(), a1)
        app.focus_idx = 0                                # back onto the strip
        app._dispatch("RIGHT")                           # switches the page
        self.assertEqual(tabs.sel, 1)
        self.assertNotIn(a1, app._focus_ring())
        app._dispatch("TAB")
        self.assertIs(app.focused(), b1)

    def test_a_stale_focus_idx_never_raises_after_the_ring_shrinks(self):
        app = App(cols=80, rows=24)
        a1, a2 = Probe(2, 4), Probe(2, 5)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1, a2]), ("B", [])])
        app.add(tabs)
        app.focus_idx = 2                                # on a2
        self.assertIs(app.focused(), a2)
        tabs.select(1)                                   # ring is now [tabs]
        self.assertIs(app.focused(), tabs)

    def test_collapsible_children_join_the_ring_only_when_open(self):
        app = App(cols=80, rows=24)
        head = Button(1, 1, "Head")
        p = Probe(2, 4)
        c = Collapsible(1, 3, 20, "More", children=[p])
        tail = Button(1, 10, "Tail")
        app.add_all(head, c, tail)
        self.assertEqual(app._focus_ring(), [head, c, tail])
        c.set_open(True)
        self.assertEqual(app._focus_ring(), [head, c, p, tail])
        c.set_open(False)
        self.assertEqual(app._focus_ring(), [head, c, tail])

    def test_a_closed_collapsible_can_still_be_opened_from_the_keyboard(self):
        app = App(cols=80, rows=24)
        p = Probe(2, 4)
        c = Collapsible(1, 3, 20, "More", children=[p])
        app.add(c)
        self.assertIs(app.focused(), c)                  # the header is a stop
        app._dispatch("ENTER")
        self.assertTrue(c.open)
        app._dispatch("TAB")
        self.assertIs(app.focused(), p)

    def test_splitpane_drops_out_of_the_ring_and_leaves_its_panes(self):
        app = App(cols=80, rows=24)
        f, s = Probe(0, 0, frame="none"), Probe(0, 0, frame="none")
        sp = SplitPane(0, 0, 21, 7, first=f, second=s)
        app.add(sp)
        self.assertEqual(app._focus_ring(), [f, s])
        self.assertNotIn(sp, app._focus_ring())

    def test_nested_containers_flatten_recursively(self):
        app = App(cols=80, rows=24)
        deep = Probe(3, 6)
        inner = Collapsible(2, 5, 16, "Inner", children=[deep], open=True)
        outer = Tabs(0, 3, 30, 10, pages=[("A", [inner])])
        app.add(outer)
        self.assertEqual(app._focus_ring(), [outer, inner, deep])
        inner.set_open(False)
        self.assertEqual(app._focus_ring(), [outer, inner])

    def test_disabled_and_hidden_children_stay_out_of_the_ring(self):
        app = App(cols=80, rows=24)
        ok = Probe(2, 4)
        off = Probe(2, 5, disabled=True)
        gone = Probe(2, 6, hidden=True)
        inert = Probe(2, 7, focusable=False)
        tabs = Tabs(0, 3, 30, 9, pages=[("A", [ok, off, gone, inert])])
        app.add(tabs)
        self.assertEqual(app._focus_ring(), [tabs, ok])

    def test_focus_widget_helper_finds_children_by_identity(self):
        app = App(cols=80, rows=24)
        a1, a2 = Probe(2, 4), Probe(2, 5)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1, a2])])
        app.add(tabs)
        self.assertTrue(app._focus_widget(a2))
        self.assertIs(app.focused(), a2)
        self.assertFalse(app._focus_widget(Probe(0, 0)))   # not in the ring
        self.assertIs(app.focused(), a2)

    def test_a_click_on_a_child_focuses_that_child(self):
        app = App(cols=80, rows=24)
        a1 = Probe(4, 5)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1])])
        after = Button(1, 14, "After")
        app.add_all(tabs, after)
        app._dispatch(("MOUSE_DOWN", 6, 5, 0))
        self.assertIs(app.focused(), a1)
        self.assertEqual(a1.events, [("click", 2, 0)])

    def test_a_click_on_a_plain_widget_after_a_container_still_focuses_it(self):
        """The regression the ring exists to avoid: focus_list.index() would
        have pointed at the wrong widget once a container spliced children in."""
        app = App(cols=80, rows=24)
        a1, a2 = Probe(4, 5), Probe(4, 6)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1, a2])])
        after = Button(1, 14, "After")
        app.add_all(tabs, after)
        app._dispatch(("MOUSE_DOWN", after.x + 1, after.y, 0))
        self.assertIs(app.focused(), after)

    def test_drag_capture_reaches_the_child_through_the_container(self):
        app = App(cols=80, rows=24)
        a1 = Probe(4, 5)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1])])
        app.add(tabs)
        app._dispatch(("MOUSE_DOWN", 6, 5, 0))
        app._dispatch(("MOUSE_DRAG", 7, 5, 0))
        app._dispatch(("MOUSE_UP", 7, 5, 0))
        self.assertEqual(a1.events,
                         [("click", 2, 0), ("drag", 3, 0), ("release", 3, 0)])

    def test_repaint_draws_the_container_and_its_active_page(self):
        app = App(cols=80, rows=24)
        a1 = Probe(4, 5, ch="a")
        b1 = Probe(4, 5, ch="b")
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1]), ("B", [b1])])
        app.add(tabs)
        with contextlib.redirect_stdout(io.StringIO()):   # repaint() presents
            app.repaint()
        self.assertGreaterEqual(a1.draws, 1)
        self.assertEqual(b1.draws, 0)

    def test_the_focused_child_is_drawn_focused_and_the_container_is_not(self):
        app = App(cols=80, rows=24)
        a1 = Probe(4, 5)
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [a1])])
        app.add(tabs)
        app._dispatch("TAB")                             # focus the child
        s = blank(80, 24)
        tabs.draw(s, PAL, app, app.focused() is tabs)
        self.assertTrue(a1.drawn_focused)

    def test_status_hint_of_a_focused_child_still_resolves(self):
        app = App(cols=80, rows=24)
        seg = Segmented(2, 4, options=["A", "B"])
        tabs = Tabs(0, 3, 30, 8, pages=[("A", [seg])])
        app.add(tabs)
        app._dispatch("TAB")
        self.assertIs(app.focused(), seg)
        hint, _role = app._status_hint(app.focused())
        self.assertEqual(hint, i18n.t(HINTS["segmented"]))


if __name__ == "__main__":
    unittest.main()
