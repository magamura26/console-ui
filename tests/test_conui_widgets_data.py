"""
Headless tests for console_ui.widgets_data (E3 — data views).

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, drive widgets directly (draw/on_key/on_click/on_wheel)
against a FakeApp, never call app.run() / RawMode. Imports ONLY console_ui.
"""
import os
import sys
import time
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import themes
from console_ui.screen import Screen
from console_ui.widgets_data import (
    BLOCKS, BarChart, Canvas, Gauge, HexView, KeyValue, PropertyGrid,
    Sparkline, Tree,
)

try:  # reuse the shared fixture when the sibling test module is importable
    from test_conui_widgets import FakeApp
except Exception:  # noqa: BLE001 — standalone fallback, same surface
    class FakeApp:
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


def row_text(scr, x0, y, w):
    """Concatenate w cells starting at (x0, y) into a plain string."""
    return "".join(scr.ch[scr._i(x0 + k, y)] for k in range(w))


def col_text(scr, x, y0, h):
    """Concatenate h cells downwards from (x, y0)."""
    return "".join(scr.ch[scr._i(x, y0 + k)] for k in range(h))


# ---------------------------------------------------------------------------
# Tree
# ---------------------------------------------------------------------------
class Node:
    """Node that carries its own .children (the attribute-provider mode)."""

    def __init__(self, name, children=()):
        self.name = name
        self.children = list(children)

    def __str__(self):
        return self.name


def dict_tree():
    """({name: [child names]}, roots) for the callable-provider mode."""
    kids = {
        "root": ["a", "b"],
        "a": ["a1", "a2"],
        "a1": ["a1x"],
        "b": [],
        "a2": [],
        "a1x": [],
    }
    return kids, ["root"]


class TestTree(unittest.TestCase):
    def make(self, **kw):
        kids, roots = dict_tree()
        self.calls = []

        def children(node):
            self.calls.append(node)
            return kids[node]

        kw.setdefault("roots", roots)
        kw.setdefault("children", children)
        return Tree(0, 0, kw.pop("w", 24), kw.pop("h", 8), **kw)

    def test_collapsed_root_only_and_lazy_defers_children(self):
        t = self.make()
        rows = t.rows()
        self.assertEqual([r[0] for r in rows], ["root"])
        self.assertEqual(rows[0][2], "▸")
        self.assertEqual(self.calls, [])          # provider not called yet

    def test_expand_loads_once_and_caches(self):
        t, app = self.make(), FakeApp()
        t.on_key("RIGHT", app)                     # expand root
        self.assertEqual([r[0] for r in t.rows()], ["root", "a", "b"])
        self.assertEqual(self.calls, ["root"])
        t.on_key("LEFT", app)                      # collapse
        t.on_key("RIGHT", app)                     # re-expand: cached
        self.assertEqual(self.calls, ["root"])

    def test_non_lazy_calls_provider_every_relayout(self):
        t = self.make(lazy=False)
        t.rows()
        first = len(self.calls)
        self.assertGreater(first, 0)
        t.rows()
        self.assertGreater(len(self.calls), first)

    def test_marker_resolves_to_blank_for_a_visited_leaf(self):
        t, app = self.make(), FakeApp()
        t.on_key("RIGHT", app)                     # expand root -> a, b
        t.on_key("DOWN", app)
        t.on_key("DOWN", app)                      # select "b" (a leaf)
        t.on_key("RIGHT", app)                     # visit it
        marks = {r[0]: r[2] for r in t.rows()}
        self.assertEqual(marks["b"], " ")
        self.assertEqual(marks["root"], "▾")

    def test_left_collapses_then_steps_to_parent(self):
        t, app = self.make(), FakeApp()
        t.on_key("RIGHT", app)                     # root expanded
        t.on_key("DOWN", app)                      # sel = a
        t.on_key("RIGHT", app)                     # a expanded
        t.on_key("DOWN", app)                      # sel = a1
        self.assertEqual(t.selected(), "a1")
        t.on_key("LEFT", app)                      # a1 collapsed (already) -> parent
        self.assertEqual(t.selected(), "a")
        t.on_key("LEFT", app)                      # collapse a
        self.assertEqual([r[0] for r in t.rows()], ["root", "a", "b"])

    def test_star_expands_whole_subtree(self):
        t, app = self.make(), FakeApp()
        t.on_key("*", app)
        self.assertEqual([r[0] for r in t.rows()],
                         ["root", "a", "a1", "a1x", "a2", "b"])

    def test_on_select_and_on_activate(self):
        picked, opened = [], []
        t = self.make(on_select=lambda n, a: picked.append(n),
                      on_activate=lambda n, a: opened.append(n))
        app = FakeApp()
        t.on_key("RIGHT", app)
        t.on_key("DOWN", app)
        self.assertEqual(picked, ["a"])
        t.on_key("ENTER", app)
        self.assertEqual(opened, ["a"])
        t.on_key("UP", app)
        self.assertEqual(picked, ["a", "root"])

    def test_node_children_attribute_mode(self):
        leaf = Node("leaf")
        top = Node("top", [leaf])
        t, app = Tree(0, 0, 20, 5, roots=[top]), FakeApp()
        self.assertEqual([str(r[0]) for r in t.rows()], ["top"])
        t.on_key("RIGHT", app)
        self.assertEqual([str(r[0]) for r in t.rows()], ["top", "leaf"])

    def test_label_callable_and_indent_drawn(self):
        kids, roots = dict_tree()
        t = Tree(2, 1, 20, 6, roots=roots, children=lambda n: kids[n],
                 label=lambda n: "<%s>" % n)
        app, scr = FakeApp(), Screen(40, 10)
        t.on_key("RIGHT", app)
        t.draw(scr, 0.0, app, True)
        self.assertEqual(row_text(scr, 2, 1, 8), "▾ <root>")
        self.assertEqual(row_text(scr, 2, 2, 7), "  ▸ <a>")

    def test_scrolls_and_draws_scrollbar(self):
        roots = ["r%d" % i for i in range(20)]
        t = Tree(0, 0, 12, 4, roots=roots, children=lambda n: [])
        app, scr = FakeApp(), Screen(20, 10)
        for _ in range(6):
            t.on_key("DOWN", app)
        self.assertEqual(t.sel, 6)
        self.assertEqual(t.top, 3)
        t.draw(scr, 0.0, app, True)
        # lazy=True: an unvisited node keeps the "may expand" marker
        self.assertEqual(row_text(scr, 0, 0, 4), "▸ r3")
        self.assertEqual(scr.ch[scr._i(11, 0)], "▲")
        self.assertEqual(scr.ch[scr._i(11, 3)], "▼")

    def test_click_on_marker_toggles_click_on_row_selects(self):
        kids, roots = dict_tree()
        t = Tree(0, 0, 20, 6, roots=roots, children=lambda n: kids[n])
        app = FakeApp()
        t.on_click(app, 0, 0)                      # hit the ▸ of root
        self.assertEqual([r[0] for r in t.rows()], ["root", "a", "b"])
        t.on_click(app, 5, 2)                      # row "b", not the marker
        self.assertEqual(t.selected(), "b")
        self.assertEqual([r[0] for r in t.rows()], ["root", "a", "b"])

    def test_wheel_moves_selection(self):
        t, app = self.make(), FakeApp()
        t.on_key("*", app)
        t.on_wheel(1, app)
        self.assertEqual(t.selected(), "a")
        t.on_wheel(-1, app)
        self.assertEqual(t.selected(), "root")


# ---------------------------------------------------------------------------
# PropertyGrid
# ---------------------------------------------------------------------------
def grid_items():
    return [
        ("name", "splunk", "text"),
        ("enabled", True, "bool"),
        ("mode", "fast", "enum:fast|smart|verbose"),
        ("port", 8089, "int"),
    ]


class TestPropertyGrid(unittest.TestCase):
    def make(self, **kw):
        self.changes = []
        kw.setdefault("items", grid_items())
        kw.setdefault("on_change", lambda k, v, a: self.changes.append((k, v)))
        return PropertyGrid(0, 0, kw.pop("w", 30), kw.pop("h", 6), **kw)

    def test_spec_parsing(self):
        self.assertEqual(PropertyGrid.spec_kind("enum:a|b"), "enum")
        self.assertEqual(PropertyGrid.spec_kind("bool"), "bool")
        self.assertEqual(PropertyGrid.spec_kind("wat"), "text")
        self.assertEqual(PropertyGrid.enum_options("enum:a|b|c"), ["a", "b", "c"])
        self.assertEqual(PropertyGrid.enum_options("text"), [])

    def test_renders_key_and_value_columns(self):
        g, app, scr = self.make(), FakeApp(), Screen(40, 10)
        g.draw(scr, 0.0, app, True)
        kw = g._key_w()                            # 14 for w=30
        self.assertEqual(row_text(scr, 0, 0, 4), "name")
        self.assertEqual(row_text(scr, kw, 0, 6), "splunk")
        self.assertEqual(row_text(scr, kw, 1, 3), "[✗]")
        self.assertEqual(row_text(scr, kw, 2, 8), "◂ fast ▸")
        self.assertEqual(row_text(scr, kw, 3, 4), "8089")

    def test_long_key_and_value_are_clipped_with_ellipsis(self):
        g = PropertyGrid(0, 0, 20, 3,
                         items=[("a" * 40, "b" * 40, "text")])
        app, scr = FakeApp(), Screen(30, 5)
        g.draw(scr, 0.0, app, True)
        kw = g._key_w()                            # max(4, 19 // 2) == 9
        self.assertEqual(row_text(scr, 0, 0, kw), "a" * (kw - 1) + "…")
        self.assertEqual(row_text(scr, kw, 0, 19 - kw), "b" * (19 - kw - 1) + "…")
        self.assertEqual(scr.ch[scr._i(19, 0)], "▲")   # scrollbar owns the last col

    def test_bool_toggles_on_enter_and_fires_on_change(self):
        g, app = self.make(), FakeApp()
        g.on_key("DOWN", app)
        g.on_key("ENTER", app)
        self.assertEqual(self.changes, [("enabled", False)])
        self.assertEqual(g.value_of("enabled"), False)
        g.on_key(" ", app)
        self.assertEqual(g.value_of("enabled"), True)

    def test_enum_cycles_and_wraps(self):
        g, app = self.make(), FakeApp()
        g.sel = 2
        g.on_key("ENTER", app)
        self.assertEqual(g.value_of("mode"), "smart")
        g.on_key("ENTER", app)
        g.on_key("ENTER", app)
        self.assertEqual(g.value_of("mode"), "fast")
        self.assertEqual(self.changes,
                         [("mode", "smart"), ("mode", "verbose"), ("mode", "fast")])

    def test_text_edit_commit_and_cancel(self):
        g, app = self.make(), FakeApp()
        g.on_key("ENTER", app)                     # open the text editor
        self.assertTrue(g.editing)
        g.on_key("BACKSPACE", app)
        g.on_key("!", app)
        g.on_key("ENTER", app)
        self.assertFalse(g.editing)
        self.assertEqual(g.value_of("name"), "splun!")
        self.assertEqual(self.changes, [("name", "splun!")])
        g.on_key("ENTER", app)
        g.on_key("X", app)
        g.on_key("ESCAPE", app)
        self.assertFalse(g.editing)
        self.assertEqual(g.value_of("name"), "splun!")
        self.assertEqual(len(self.changes), 1)

    def test_int_edit_typing_and_up_down_increment(self):
        g, app = self.make(), FakeApp()
        g.sel = 3
        g.on_key("ENTER", app)
        g.on_key("UP", app)
        self.assertEqual(g._buf, "8090")
        g.on_key("DOWN", app)
        g.on_key("DOWN", app)
        self.assertEqual(g._buf, "8088")
        g.on_key("ENTER", app)
        self.assertEqual(g.value_of("port"), 8088)
        self.assertIsInstance(g.value_of("port"), int)
        self.assertEqual(self.changes, [("port", 8088)])

    def test_int_editor_rejects_letters(self):
        g, app = self.make(), FakeApp()
        g.sel = 3
        g.on_key("ENTER", app)
        g.on_key("END", app)
        g.on_key("z", app)
        g.on_key("9", app)
        self.assertEqual(g._buf, "80899")

    def test_edit_mode_shows_buffer_not_stored_value(self):
        g, app, scr = self.make(), FakeApp(), Screen(40, 10)
        g.on_key("ENTER", app)
        g.on_key("!", app)
        g.draw(scr, 0.0, app, True)
        self.assertEqual(row_text(scr, g._key_w(), 0, 7), "splunk!")

    def test_click_activates_row(self):
        g, app = self.make(), FakeApp()
        g.on_click(app, 20, 1)                     # the bool row
        self.assertEqual(g.sel, 1)
        self.assertEqual(self.changes, [("enabled", False)])

    def test_scrolls_when_items_exceed_h(self):
        items = [("k%d" % i, i, "int") for i in range(12)]
        g = PropertyGrid(0, 0, 24, 4, items=items)
        app, scr = FakeApp(), Screen(30, 8)
        for _ in range(5):
            g.on_key("DOWN", app)
        self.assertEqual(g.sel, 5)
        self.assertEqual(g.top, 2)
        g.draw(scr, 0.0, app, True)
        self.assertEqual(row_text(scr, 0, 0, 2), "k2")
        self.assertEqual(scr.ch[scr._i(23, 0)], "▲")


# ---------------------------------------------------------------------------
# Sparkline
# ---------------------------------------------------------------------------
class TestSparkline(unittest.TestCase):
    def test_full_range_maps_onto_all_eight_blocks(self):
        s = Sparkline(0, 0, 8, list(range(8)))
        self.assertEqual(s.glyphs(), BLOCKS)

    def test_flat_line_uses_the_mid_block(self):
        s = Sparkline(0, 0, 4, [5, 5, 5])
        self.assertEqual(s.glyphs(), "▄▄▄")
        self.assertEqual(Sparkline(0, 0, 4, [7]).glyphs(), "▄")

    def test_empty_values_draw_nothing(self):
        s, scr = Sparkline(0, 0, 4, []), Screen(10, 3)
        self.assertEqual(s.glyphs(), "")
        s.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 4), "    ")

    def test_downsamples_by_bucket_average(self):
        s = Sparkline(0, 0, 2, [0, 0, 4, 4])
        self.assertEqual(s.buckets(), [0.0, 4.0])
        self.assertEqual(s.glyphs(), "▁█")
        s2 = Sparkline(0, 0, 3, [0, 10, 0, 10, 0, 10])
        self.assertEqual(s2.buckets(), [5.0, 5.0, 5.0])

    def test_draw_places_glyphs_and_leaves_the_tail_blank(self):
        s, scr = Sparkline(3, 2, 6, [0, 7]), Screen(20, 5)
        s.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 3, 2, 6), "▁█    ")
        self.assertEqual(scr.fg[scr._i(3, 2)], "accent")


# ---------------------------------------------------------------------------
# Gauge
# ---------------------------------------------------------------------------
class TestGauge(unittest.TestCase):
    def test_fraction_clamps_at_both_ends(self):
        self.assertEqual(Gauge(0, 0, 10, -50).frac(), 0.0)
        self.assertEqual(Gauge(0, 0, 10, 500).frac(), 1.0)
        self.assertEqual(Gauge(0, 0, 10, 50).frac(), 0.5)
        self.assertEqual(Gauge(0, 0, 10, 5, lo=0, hi=0).frac(), 0.0)
        self.assertEqual(Gauge(0, 0, 10, 15, lo=10, hi=20).frac(), 0.5)

    def test_mid_range_bar_rendering(self):
        g, scr = Gauge(0, 0, 10, 50, label=""), Screen(20, 3)
        g.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 10), "━━━━━─────")
        self.assertEqual(scr.fg[scr._i(0, 0)], "accent")
        self.assertEqual(scr.fg[scr._i(9, 0)], "border")

    def test_full_and_empty(self):
        scr = Screen(20, 3)
        Gauge(0, 0, 6, 100, label="").draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 6), "━" * 6)
        Gauge(0, 1, 6, 0, label="").draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 1, 6), "─" * 6)

    def test_inline_label_is_pinned_right_and_shortens_the_bar(self):
        g, scr = Gauge(0, 0, 12, 100, label="CPU"), Screen(20, 3)
        g.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 12), "━━━━━━━━ CPU")

    def test_default_label_is_the_value(self):
        g, scr = Gauge(0, 0, 12, 42), Screen(20, 3)
        g.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 10, 0, 2), "42")


# ---------------------------------------------------------------------------
# BarChart
# ---------------------------------------------------------------------------
class TestBarChart(unittest.TestCase):
    def test_bars_grow_from_the_bottom(self):
        c, scr = BarChart(0, 0, 2, 2, [1, 2]), Screen(10, 5)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(col_text(scr, 0, 0, 2), " █")   # half height
        self.assertEqual(col_text(scr, 1, 0, 2), "██")   # full height

    def test_fractional_top_uses_an_eighth_block(self):
        c, scr = BarChart(0, 0, 2, 1, [1, 4]), Screen(10, 3)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 2), "▂█")

    def test_partial_block_above_full_cells(self):
        # 3 rows, value 5 of 8 -> 15 eighths -> one full cell + ▇ above it
        c, scr = BarChart(0, 0, 2, 3, [5, 8]), Screen(10, 5)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(col_text(scr, 0, 0, 3), " ▇█")
        self.assertEqual(col_text(scr, 1, 0, 3), "███")

    def test_non_positive_series_draws_nothing(self):
        c, scr = BarChart(0, 0, 3, 2, [0, 0, -4]), Screen(10, 5)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 3), "   ")
        self.assertEqual(row_text(scr, 0, 1, 3), "   ")

    def test_labels_occupy_the_bottom_row_and_are_clipped(self):
        c, scr = BarChart(0, 0, 4, 3, [1, 1], labels=["alpha", "b"]), Screen(10, 5)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 2, 4), "a…b ")   # bw == 2 per bar
        self.assertEqual(row_text(scr, 0, 1, 4), "████")   # bars use h-1 rows

    def test_grouped_series_inserts_a_gap_between_groups(self):
        c = BarChart(0, 0, 7, 2, [[1, 1], [1]])
        self.assertTrue(c.grouped())
        bw, placed, gaps = c.layout()
        self.assertEqual((bw, gaps), (2, 1))
        self.assertEqual([p[0] for p in placed], [0, 2, 5])
        scr = Screen(10, 4)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 1, 7), "████ ██")

    def test_grouped_labels_span_their_group(self):
        c = BarChart(0, 0, 7, 3, [[1, 1], [1]], labels=["idx", "sh"])
        scr = Screen(10, 5)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 2, 7), "idx  sh")


# ---------------------------------------------------------------------------
# Canvas
# ---------------------------------------------------------------------------
class TestCanvas(unittest.TestCase):
    def test_each_of_the_eight_dot_positions(self):
        # (px, py) -> expected single-dot glyph, per the standard dot numbering
        #   1 4 / 2 5 / 3 6 / 7 8  ->  bits 0x01 0x08 / 0x02 0x10 / ...
        cases = {
            (0, 0): "⠁", (1, 0): "⠈",
            (0, 1): "⠂", (1, 1): "⠐",
            (0, 2): "⠄", (1, 2): "⠠",
            (0, 3): "⡀", (1, 3): "⢀",
        }
        for (px, py), want in cases.items():
            c = Canvas(0, 0, 4, 2)
            self.assertTrue(c.plot(px, py))
            self.assertEqual(c.glyph(0, 0), want, "dot at (%d,%d)" % (px, py))

    def test_all_eight_dots_is_u28ff(self):
        c = Canvas(0, 0, 2, 1)
        for py in range(4):
            for px in range(2):
                c.plot(px, py)
        self.assertEqual(c.glyph(0, 0), "⣿")
        self.assertEqual(c.glyph(0, 0), "⣿")

    def test_out_of_range_plots_are_ignored(self):
        c = Canvas(0, 0, 2, 1)                     # 4 x 4 pixels
        self.assertFalse(c.plot(4, 0))
        self.assertFalse(c.plot(0, 4))
        self.assertFalse(c.plot(-1, 0))
        self.assertEqual(c.cells, {})

    def test_unplot_get_and_clear(self):
        c = Canvas(0, 0, 2, 1)
        c.plot(0, 0)
        c.plot(1, 1)
        self.assertTrue(c.get(0, 0))
        self.assertFalse(c.get(1, 0))
        c.unplot(0, 0)
        self.assertFalse(c.get(0, 0))
        self.assertTrue(c.get(1, 1))
        c.clear()
        self.assertEqual(c.cells, {})

    def test_multi_cell_blit(self):
        c = Canvas(2, 1, 3, 2)
        c.plot(0, 0)                                # cell (0, 0), dot 1
        c.plot(2, 0)                                # cell (1, 0), dot 1
        c.plot(5, 7)                                # cell (2, 1), dot 8
        scr = Screen(12, 6)
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 2, 1, 3), "⠁⠁ ")
        self.assertEqual(scr.ch[scr._i(4, 2)], "⢀")
        self.assertEqual(scr.ch[scr._i(2, 2)], " ")
        self.assertEqual(scr.fg[scr._i(2, 1)], "accent")

    def test_draw_clears_stale_dots(self):
        c, scr = Canvas(0, 0, 2, 1), Screen(6, 3)
        c.plot(0, 0)
        c.draw(scr, 0.0, FakeApp(), False)
        c.clear()
        c.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 2), "  ")


# ---------------------------------------------------------------------------
# KeyValue
# ---------------------------------------------------------------------------
class TestKeyValue(unittest.TestCase):
    def test_labels_align_to_the_widest(self):
        kv = KeyValue(1, 1, 24, [("host", "idx01"), ("component", "up")])
        self.assertEqual(kv.h, 2)
        self.assertEqual(kv.label_w(), 9)
        scr = Screen(30, 6)
        kv.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 1, 1, 17), "host     : idx01 ")
        self.assertEqual(row_text(scr, 1, 2, 14), "component: up ")
        self.assertEqual(scr.ch[scr._i(1 + 9, 1)], ":")
        self.assertEqual(scr.ch[scr._i(1 + 9, 2)], ":")

    def test_label_column_capped_at_half_the_width(self):
        kv = KeyValue(0, 0, 12, [("x" * 20, "v")])
        self.assertEqual(kv.label_w(), 6)
        scr = Screen(20, 3)
        kv.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 12), "xxxxx…: v   ")

    def test_value_is_clipped_to_the_remaining_width(self):
        kv = KeyValue(0, 0, 12, [("k", "v" * 30)])
        scr = Screen(20, 3)
        kv.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(row_text(scr, 0, 0, 12), "k: vvvvvvvv…")

    def test_wide_characters_count_two_columns(self):
        kv = KeyValue(0, 0, 30, [("日本", "a"), ("abc", "b")])
        self.assertEqual(kv.label_w(), 4)          # 日本 is 4 columns wide
        scr = Screen(30, 4)
        kv.draw(scr, 0.0, FakeApp(), False)
        self.assertEqual(scr.ch[scr._i(4, 0)], ":")
        self.assertEqual(scr.ch[scr._i(4, 1)], ":")


# ---------------------------------------------------------------------------
# HexView
# ---------------------------------------------------------------------------
class TestHexView(unittest.TestCase):
    def test_bytes_per_row_from_width(self):
        self.assertEqual(HexView(0, 0, 78, 4).per_row(), 16)
        self.assertEqual(HexView(0, 0, 200, 4).per_row(), 16)
        self.assertEqual(HexView(0, 0, HexView.MIN_W, 4).per_row(), 1)
        self.assertEqual(HexView(0, 0, 5, 4).per_row(), 1)
        self.assertEqual(HexView(0, 0, 30, 4).per_row(), 4)

    def test_row_text_layout(self):
        hv = HexView(0, 0, 78, 4, bytes(range(16)))
        want = ("00000000  " + " ".join("%02X" % b for b in range(16))
                + "  |" + "." * 16 + "|")
        self.assertEqual(hv.row_text(0), want)
        self.assertEqual(len(want), 13 + 4 * 16)
        self.assertEqual(hv.row_text(1), "")

    def test_non_printable_bytes_render_as_dot(self):
        hv = HexView(0, 0, 30, 4, b"A\x00B\x7f")
        text = hv.row_text(0)
        self.assertTrue(text.endswith("|A.B.|"), text)
        self.assertIn("41 00 42 7F", text)

    def test_short_last_row_is_padded(self):
        hv = HexView(0, 0, 30, 4, b"ab")           # 4 bytes/row, 2 present
        self.assertEqual(hv.row_text(0), "00000000  61 62        |ab|")

    def test_offset_hex_and_ascii_columns_on_screen(self):
        hv = HexView(0, 0, 78, 2, bytes(range(32)))
        scr = Screen(80, 6)
        hv.draw(scr, 0.0, FakeApp(), True)
        self.assertEqual(row_text(scr, 0, 0, 8), "00000000")
        self.assertEqual(row_text(scr, 0, 1, 8), "00000010")
        self.assertEqual(row_text(scr, 10, 0, 5), "00 01")
        self.assertEqual(row_text(scr, 59, 0, 18), "|................|")
        self.assertEqual(scr.fg[scr._i(0, 0)], "textDim")
        self.assertEqual(scr.fg[scr._i(10, 0)], "text")
        self.assertEqual(scr.fg[scr._i(59, 0)], "textMuted")

    def test_scrolling_keys_and_wheel(self):
        hv, app = HexView(0, 0, 78, 2, bytes(64)), FakeApp()
        self.assertEqual(hv.total_rows(), 4)
        self.assertTrue(hv.on_key("DOWN", app))
        self.assertEqual(hv.top, 1)
        hv.on_key("END", app)
        self.assertEqual(hv.top, 2)                # 4 rows, 2 visible
        hv.on_key("PGUP", app)
        self.assertEqual(hv.top, 0)
        hv.on_wheel(1, app)
        self.assertEqual(hv.top, 2)
        hv.on_wheel(-1, app)
        self.assertEqual(hv.top, 0)
        self.assertFalse(hv.on_key("z", app))

    def test_scrolled_draw_shows_later_offsets_and_scrollbar(self):
        hv, app = HexView(0, 0, 78, 3, bytes(64)), FakeApp()
        hv.on_key("END", app)                      # 4 rows, 3 visible -> top 1
        self.assertEqual(hv.top, 1)
        scr = Screen(80, 6)
        hv.draw(scr, 0.0, app, True)
        self.assertEqual(row_text(scr, 0, 0, 8), "00000010")
        self.assertEqual(row_text(scr, 0, 2, 8), "00000030")
        self.assertEqual(scr.ch[scr._i(77, 0)], "▲")
        self.assertEqual(scr.ch[scr._i(77, 2)], "▼")


# ---------------------------------------------------------------------------
# Family-wide contract
# ---------------------------------------------------------------------------
class TestFamilyContract(unittest.TestCase):
    CLASSES = (Tree, PropertyGrid, Sparkline, Gauge, BarChart, Canvas,
               KeyValue, HexView)

    def test_every_class_declares_kind_props_and_a_hint(self):
        from console_ui.widgets import Widget
        seen = set()
        for cls in self.CLASSES:
            self.assertIsInstance(cls.kind, str)
            self.assertNotEqual(cls.kind, Widget.kind)
            self.assertNotIn(cls.kind, seen)
            seen.add(cls.kind)
            self.assertIsInstance(cls.hint, str)
            self.assertTrue(cls.PROPS[:len(Widget.PROPS)] == Widget.PROPS)
            for prop in cls.PROPS:
                self.assertEqual(len(prop), 4)

    def test_draw_never_writes_outside_its_rectangle(self):
        widgets = [
            Tree(2, 2, 10, 3, roots=["a", "b", "c", "d"], children=lambda n: []),
            PropertyGrid(2, 2, 10, 3, items=grid_items()),
            Sparkline(2, 2, 10, [1, 2, 3]),
            Gauge(2, 2, 10, 50),
            BarChart(2, 2, 10, 3, [1, 2, 3], labels=["a", "b", "c"]),
            Canvas(2, 2, 10, 3),
            KeyValue(2, 2, 10, [("k", "v"), ("k2", "v2")]),
            HexView(2, 2, 10, 3, bytes(40)),
        ]
        for w in widgets:
            scr = Screen(20, 10)
            w.draw(scr, 0.0, FakeApp(), True)
            for y in range(10):
                for x in range(20):
                    inside = (2 <= x < 2 + w.w) and (2 <= y < 2 + w.h)
                    if not inside:
                        self.assertEqual(
                            scr.ch[scr._i(x, y)], " ",
                            "%s wrote at (%d,%d)" % (type(w).__name__, x, y))


if __name__ == "__main__":
    unittest.main()


class TestTreeRowsCache(unittest.TestCase):
    def test_rows_cached_until_expand_collapse_or_roots_change(self):
        roots = [Node("a", [Node("a1"), Node("a2")]), Node("b")]
        tr = Tree(0, 0, 30, 10, roots)
        r1 = tr.rows()
        self.assertIs(tr.rows(), r1)
        tr.expand(roots[0])
        r2 = tr.rows()
        self.assertIsNot(r2, r1)
        self.assertEqual([str(n) for n, _d, _m in r2], ["a", "a1", "a2", "b"])
        self.assertIs(tr.rows(), r2)
        tr.collapse(roots[0])
        self.assertEqual([str(n) for n, _d, _m in tr.rows()], ["a", "b"])
        tr.roots.append(Node("c"))
        self.assertEqual([str(n) for n, _d, _m in tr.rows()], ["a", "b", "c"])
        tr.expand_all(roots[0])
        self.assertEqual(len(tr.rows()), 5)
        roots[0].children.append(Node("a3"))   # in-place edit: needs invalidate()
        tr.invalidate()
        tr._kids.clear()
        self.assertEqual(len(tr.rows()), 6)

    def test_reload_asks_for_one_node_again(self):
        kids, asked = {"r": ["a", "b"], "a": ["a1"], "b": ["b1"]}, []

        def children(node):
            asked.append(node)
            return kids.get(node, ())
        tr = Tree(0, 0, 30, 10, ["r"], children=children)
        tr.reload("r")                          # never opened: nothing to ask for
        self.assertEqual(asked, [])
        for node in ("r", "a", "b"):
            tr.expand(node)
        before = tr.rows()
        del asked[:]
        kids["a"] = ["a1", "a2"]
        kids["b"] = []
        self.assertIs(tr.rows(), before)
        tr.reload("a")
        self.assertEqual(asked, ["a"])
        self.assertEqual([n for n, _d, _m in tr.rows()], ["r", "a", "a1", "a2", "b", "b1"])
        self.assertTrue(tr.is_expanded("b"))
        tr.collapse("b")
        kids["b"] = ["b2"]
        tr.reload("b")                          # closed: when it is opened again
        self.assertEqual(tr.rows()[-1], ("b", 1, "\u25b8"))
        self.assertEqual(asked, ["a"])
        tr.expand("b")
        self.assertEqual(tr.rows()[-1][0], "b2")

    def test_keys_in_a_tree_of_50000_build_no_rows(self):
        """50,000 rows: they are put together once for each change, and moving
        through them takes no time that grows with them."""
        kids = {"r": ["n%d" % i for i in range(50000)]}
        built = []

        class Counting(Tree):
            def _children_of(self, node):       # once for "r" in each rebuild
                if node == "r":
                    built.append(1)
                return super()._children_of(node)
        tr, app = Counting(0, 0, 30, 10, ["r"], children=lambda n: kids.get(n, ())), FakeApp()
        tr.expand("r")
        self.assertEqual(len(tr.rows()), 50001)
        del built[:]
        scr, began = Screen(30, 10), time.perf_counter()
        theme = next(iter(themes.THEMES.values()))
        for _ in range(100):
            for key in ("DOWN", "PGDN", "UP", "END", "HOME"):
                tr.on_key(key, app)
            tr.draw(scr, theme, app, True)
        self.assertEqual(built, [])
        self.assertLess(time.perf_counter() - began, 3.0)       # a rebuild each: minutes
        kids["r"] = kids["r"][:-1]
        tr.reload("r")
        for _ in range(3):
            tr.on_key("DOWN", app)
            tr.draw(scr, theme, app, True)
        self.assertEqual((len(tr.rows()), len(built)), (50000, 1))

    def test_non_lazy_tree_is_not_cached(self):
        kids = {"r": ["x"]}
        tr = Tree(0, 0, 30, 10, ["r"], children=lambda n: kids.get(n, ()), lazy=False)
        tr.expand("r")
        self.assertEqual(len(tr.rows()), 2)
        kids["r"] = ["x", "y"]
        self.assertEqual(len(tr.rows()), 3)


class TestHexViewRowCache(unittest.TestCase):
    def test_row_text_cached_and_invalidated(self):
        hv = HexView(0, 0, 30, 4, bytes(range(64)))
        a = hv.row_text(1)
        self.assertIs(hv.row_text(1), a)
        hv.set_data(bytes(range(64, 128)))
        self.assertNotEqual(hv.row_text(1), a)
        hv.data = bytes(range(64))            # direct reassignment also noticed
        self.assertEqual(hv.row_text(1), a)
        hv.w = 90                             # bytes-per-row change
        self.assertEqual(hv.row_text(0), hv._format_row(0, hv.per_row()))
        self.assertEqual(hv.row_text(100), "")
