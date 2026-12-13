"""
``Flex`` and ``Grid`` lay out only when something they read may have changed
(``_Layout._layout_fresh``), instead of on every draw.

The proof is by twins: two apps built the same way get the same changes, one
with the cache (the default), one with ``layout_cache = False`` on every
layout container (lay out on every draw, as before). After every change and
every frame the two must agree on every widget's rect, on who each layout
found room for, on the focus ring and on every cell of the screen.
"""
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import App, i18n                            # noqa: E402
from console_ui import widgets as W                         # noqa: E402
from console_ui import widgets_layout as WL                 # noqa: E402
from console_ui.forms import FieldRow                       # noqa: E402
from console_ui.transport import Transport                  # noqa: E402
from console_ui.widgets import (Button, Checkbox, Label, ListBox, Panel,  # noqa: E402
                                Select, TextInput, Widget)
from console_ui.widgets_layout import (Collapsible, Flex, Grid, Rule,  # noqa: E402
                                       ScrollView, SplitPane, Tabs)


class QuietTransport(Transport):
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.queue = []

    def write(self, s):
        pass

    def flush(self):
        pass

    def read_events(self, first_timeout):
        q, self.queue = self.queue, []
        return q

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


def new_app(cols=90, rows=34):
    app = App(cols=cols, rows=rows, transport=QuietTransport(cols, rows))
    app.EOF_EMPTY_BATCHES = float("inf")
    app.fps = 0
    return app


class Sized(Widget):
    """A widget with a layout hook: its natural size comes from ``n`` (an
    attribute) and from ``rows`` (a list, changed in place by the tests)."""
    kind = "sized"
    stretch = "none"

    def __init__(self, n=3):
        super().__init__(0, 0, 4, 1, focusable=False)
        self.n = n
        self.rows = []

    def natural(self):
        return 4 + self.n, 1 + len(self.rows)

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, "#", "text", "winBg")


class Tag(Label):
    """A widget class with value equality: two tags with the same caption
    compare equal. ``asked`` counts the comparisons."""
    asked = 0

    def __eq__(self, other):
        Tag.asked += 1
        return isinstance(other, Tag) and other.text_ == self.text_

    __hash__ = object.__hash__


def layouts_in(ws, out=None, seen=None):
    """Every Flex / Grid reachable from ``ws``, shown or not."""
    out = [] if out is None else out
    seen = set() if seen is None else seen
    for w in ws:
        if id(w) in seen:
            continue
        seen.add(id(w))
        if isinstance(w, WL._Layout):
            out.append(w)
            layouts_in(w.body, out, seen)
        elif isinstance(w, Tabs):
            for _t, page in w.pages:
                layouts_in(page, out, seen)
        elif isinstance(w, (Collapsible, ScrollView)):
            layouts_in(w.body, out, seen)
        elif isinstance(w, SplitPane):
            layouts_in([c for c in (w.first, w.second) if c is not None], out, seen)
    return out


class Twin:
    """One of the two apps: the widget tree and a flat list of everything
    in it, in creation order (so index ``i`` names the same widget in both
    twins)."""

    def __init__(self, cached):
        self.cached = cached
        self.all = []
        app = self.app = new_app()
        mk = self.mk
        self.row = mk(Flex(orientation="h", gap=1, children=[
            mk(Label(0, 0, "Name")), mk(TextInput(0, 0, w=12)),
            mk(Button(0, 0, "Go")), mk(Checkbox(0, 0, "on")), mk(Sized(2))]))
        self.grid = mk(Grid(columns=2, gap=(0, 1), children=[
            mk(Label(0, 0, "Host")), mk(TextInput(0, 0, w=10)),
            mk(Label(0, 0, "Kind")), mk(Select(0, 0, ["a", "bb", "ccc"], w=10)),
            mk(FieldRow(0, 0, "f", "Field", {"kind": "text"}, "v",
                        label_w=10, control_w=14))],
            cells=[None, None, None, None, [2, 0, 1, 2]],
            variants=[(60, 0, {"columns": 4,
                               "cells": [None, None, None, None, [1, 0, 1, 4]]})]))
        self.page_a = mk(Flex(orientation="h", fill=True, join=True, children=[
            mk(ListBox(0, 0, ["one", "two", "three"], w=14, h=5)),
            mk(Panel(0, 0, 12, 5, "P"))]))
        self.page_b = mk(Grid(columns=2, fill=True, children=[
            mk(Button(0, 0, "B1")), mk(Button(0, 0, "B2")), mk(Sized(1))]))
        self.tabs = mk(Tabs(0, 0, 40, 8, pages=[("a", [self.page_a]),
                                                 ("b", [self.page_b])]))
        self.sec_body = mk(Flex(orientation="v", fill=True, children=[
            mk(Button(0, 0, "S1")), mk(Button(0, 0, "S2"))]))
        self.sec = mk(Collapsible(0, 0, 30, "More", children=[self.sec_body], open=True))
        self.wrap = mk(Flex(orientation="h", wrap=True, gap=1, children=[
            mk(Button(0, 0, "w-%d" % i)) for i in range(7)]))
        self.split = mk(SplitPane(0, 0, 40, 6, first=mk(ListBox(0, 0, ["x", "y"], w=10, h=4)),
                                  second=mk(Flex(orientation="v", children=[
                                      mk(Label(0, 0, "right")), mk(Rule(0, 0, 5)),
                                      mk(TextInput(0, 0, w=8))]))))
        self.sv_body = mk(Flex(orientation="v", fill=True, children=[
            mk(Button(0, 0, "v-%d" % i)) for i in range(9)]))
        self.sv = mk(ScrollView(0, 0, 30, 6, children=[self.sv_body]))
        self.root = mk(Flex(orientation="v", fill=True, children=[
            self.row, self.grid, self.tabs, self.sec, self.wrap, self.split, self.sv],
            sizes=["auto", "auto", 8, "auto", "auto", "1fr", 6]))
        app.add(self.root)
        self.free = mk(Button(70, 30, "Free"))
        app.add(self.free)
        self.layouts = layouts_in([self.root])
        self._switch(self.layouts)

    def _switch(self, layouts):
        if not self.cached:
            for lay in layouts:
                lay.layout_cache = False

    def mk(self, w):
        self.all.append(w)
        return w

    def new_child(self, k):
        """A new widget for an ``add`` (kind ``k``); a new layout among them
        gets this twin's cache setting."""
        if k == 0:
            w = Button(0, 0, "N%d" % len(self.all))
        elif k == 1:
            w = TextInput(0, 0, w=6)
        elif k == 2:
            w = Sized(k)
        else:
            w = Flex(orientation="h", children=[self.mk(Label(0, 0, "in")),
                                                self.mk(Button(0, 0, "ok"))])
            self.layouts.append(w)
            self._switch([w])
        return self.mk(w)

    def frame(self):
        self.app._compose(self.app.screen)

    def state(self):
        scr = self.app.screen
        idx = {id(w): i for i, w in enumerate(self.all)}
        ring = [idx.get(id(w), -1) for w in self.app._focus_ring()]
        return dict(
            rects=[(w.x, w.y, w.w, w.h) for w in self.all],
            kids=[[idx[id(c)] for c in lay._kids] for lay in self.layouts],
            joined=[lay._joined_now for lay in self.layouts],
            ring=ring,
            cells=(list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)))


def change(tw, rng_state):
    """Apply the change the random stream ``rng_state`` names to twin
    ``tw``. Both twins get a stream in the same state, so the same change."""
    rng = random.Random(rng_state)
    k = rng.randrange(26)
    lay = tw.layouts[rng.randrange(len(tw.layouts))]
    w = tw.all[rng.randrange(len(tw.all))]
    if k == 0:
        w.hidden = not w.hidden
    elif k == 1:
        boxed = [x for x in tw.all if isinstance(x, (ListBox, Panel))]
        b = rng.choice(boxed)
        b.frame = rng.choice(("box", "none", "rule"))
    elif k == 2:
        tw.sec.set_open(not tw.sec.open)
    elif k == 3:
        tw.tabs.select(rng.randrange(2))
    elif k == 4:
        if isinstance(lay, Flex):
            lay.add(tw.new_child(rng.randrange(4)), rng.choice((None, "auto", 5, "1fr")))
        else:
            lay.add(tw.new_child(rng.randrange(4)))
    elif k == 5:
        if lay.body and lay is not tw.root:
            lay.remove(lay.body[rng.randrange(len(lay.body))])
    elif k == 6:                            # in place, then the documented call
        lay.body.append(tw.new_child(rng.randrange(3)))
        lay.layout_changed()
    elif k == 7:
        if isinstance(lay, Flex) and lay.sizes:
            lay.sizes[rng.randrange(len(lay.sizes))] = rng.choice((None, "auto", 4, "2fr"))
            lay.layout_changed()
    elif k == 8:
        if isinstance(lay, Flex):
            lay.gap = rng.randrange(3)
        else:
            lay.gap = rng.choice((0, 1, [1, 2]))
    elif k == 9:
        lay.pad = rng.choice((0, 1, [0, 1], [1, 0, 0, 2]))
    elif k == 10:
        lay.align = rng.choice(("stretch", "start", "center", "end"))
    elif k == 11:
        if isinstance(lay, Flex):
            lay.justify = rng.choice(("start", "center", "end", "between"))
            lay.orientation = rng.choice(("h", "v"))
    elif k == 12:
        if isinstance(lay, Flex):
            lay.wrap = not lay.wrap
    elif k == 13:
        cols, rows = rng.choice(((90, 34), (60, 20), (120, 40), (40, 12), (90, 20)))
        tw.app._apply_resize(cols, rows)
        tw.app.transport.cols, tw.app.transport.rows = cols, rows
    elif k == 14:                           # moved behind the layout's back
        w.x += rng.randrange(-3, 4)
        w.y += rng.randrange(-2, 3)
    elif k == 15:
        w.w = max(0, w.w + rng.randrange(-3, 4))
        w.h = max(0, w.h + rng.randrange(-1, 2))
    elif k == 16:
        if not isinstance(getattr(type(w), "stretch", None), property):
            w.stretch = rng.choice(("none", "w", "h", "both"))
    elif k == 17:
        if not isinstance(getattr(type(w), "min_wh", None), property):
            w.min_wh = rng.choice(((1, 1), (5, 2), (12, 1)))
    elif k == 18:
        tw.split.set_ratio(rng.random())
    elif k == 19:
        tw.split.orientation = rng.choice(("h", "v"))
    elif k == 20:
        tw.sv.top = rng.randrange(8)
    elif k == 21:
        sized = [x for x in tw.all if isinstance(x, Sized)]
        rng.choice(sized).n = rng.randrange(6)
    elif k == 22:                           # in place, then the documented call
        sized = [x for x in tw.all if isinstance(x, Sized)]
        s = rng.choice(sized)
        s.rows.append(1) if len(s.rows) < 3 else s.rows.pop()
        s.layout_changed()
    elif k == 23:
        if isinstance(lay, Grid):
            lay.columns = WL._tracks(rng.choice((1, 2, 3, ["auto", "1fr"], [6, "2fr", "1fr"])))
            lay.cells = [None] * len(lay.body)
            lay.min_col = rng.randrange(3)
        else:
            lay.mins = rng.choice((None, 3, [2, 0, 4]))
    elif k == 24:
        lay.join = not lay.join
        lay.title = rng.choice((None, "T"))
        lay.frame = rng.choice(("none", "box", "rule"))
    else:
        tw.app.set_theme(rng.choice(("syard", "amber")))
        tw.app.move_focus(rng.choice((-1, 1)))


class TwinEquivalence(unittest.TestCase):
    def assert_same(self, a, b, where):
        sa, sb = a.state(), b.state()
        for key in ("rects", "kids", "joined", "ring"):
            self.assertEqual(sa[key], sb[key], "%s: %s differ" % (where, key))
        self.assertEqual(sa["cells"], sb["cells"], "%s: cells differ" % where)

    def test_the_twins_are_built_as_meant(self):
        a, b = Twin(True), Twin(False)
        self.assertTrue(all(lay.layout_cache for lay in a.layouts))
        self.assertFalse(any(lay.layout_cache for lay in b.layouts))
        self.assertGreaterEqual(len(a.layouts), 9)
        a.frame()
        b.frame()
        self.assert_same(a, b, "first frame")

    def test_random_changes(self):
        seeds = int(os.environ.get("CONUI_LAYOUT_SEEDS", "25"))
        for seed in range(seeds):
            rng = random.Random(1000 + seed)
            a, b = Twin(True), Twin(False)
            for step in range(60):
                st = rng.getrandbits(64)
                for _ in range(rng.choice((1, 1, 1, 2, 3))):
                    try:
                        change(a, st)
                        err_a = None
                    except ValueError as e:     # a cell outside the columns, ...
                        err_a = str(e)
                    try:
                        change(b, st)
                        err_b = None
                    except ValueError as e:
                        err_b = str(e)
                    self.assertEqual(err_a, err_b)
                    st += 1
                where = "seed %d step %d" % (seed, step)
                # the state right after the change (add/remove lay out at
                # once), then one frame, sometimes two
                self.assertEqual(a.state()["rects"], b.state()["rects"], where + " (before the frame)")
                for f in range(rng.choice((1, 1, 2))):
                    a.frame()
                    b.frame()
                    self.assert_same(a, b, "%s frame %d" % (where, f))


class Counts(unittest.TestCase):
    def setUp(self):
        self.n = [0]
        n = self.n

        def counted(cls):
            orig = cls.layout

            def layout(self, *a, **k):
                n[0] += 1
                return orig(self, *a, **k)
            return layout

        for cls in (Flex, Grid):
            p = mock.patch.object(cls, "layout", counted(cls))
            p.start()
            self.addCleanup(p.stop)

    def settled(self, tw, frames=4):
        for _ in range(frames):
            tw.frame()
        self.n[0] = 0

    def frames_until_quiet(self, tw, limit=6):
        """Frames that still laid something out, before one that did not."""
        busy = 0
        for _ in range(limit):
            self.n[0] = 0
            tw.frame()
            if not self.n[0]:
                return busy
            busy += 1
        self.fail("layouts never came to rest")

    def test_an_unchanged_frame_lays_nothing_out(self):
        tw = Twin(True)
        self.settled(tw)
        tw.frame()
        tw.frame()
        self.assertEqual(self.n[0], 0)

    def test_switch_off_lays_out_on_every_draw(self):
        tw = Twin(False)
        self.settled(tw)
        tw.frame()
        self.assertGreaterEqual(self.n[0], len(tw.layouts) - 1)   # page b is not shown

    def test_class_switch(self):
        tw = Twin(True)
        self.settled(tw)
        with mock.patch.object(WL._Layout, "layout_cache", False):
            tw.frame()
            self.assertGreater(self.n[0], 0)
        self.settled(tw)
        tw.frame()
        self.assertEqual(self.n[0], 0)

    def test_layout_called_by_hand_always_computes(self):
        tw = Twin(True)
        self.settled(tw)
        tw.row.layout()
        self.assertEqual(self.n[0], 1)

    def test_focus_typing_and_plain_state_do_not_lay_out(self):
        """What a layout does not read does not make it lay out: focus, the
        text of a field, the caption of a label or a button."""
        tw = Twin(True)
        self.settled(tw)
        tw.app.move_focus(1)
        field = next(w for w in tw.all if isinstance(w, TextInput))
        field.value = "typed"
        label = next(w for w in tw.all if isinstance(w, Label))
        label.text_ = "a longer caption"
        tw.frame()
        self.assertEqual(self.n[0], 0)

    def each_invalidates(self, what):
        tw = Twin(True)
        self.settled(tw)
        what(tw)
        busy = self.frames_until_quiet(tw)
        self.assertGreaterEqual(busy, 1)
        self.assertLessEqual(busy, 3)

    def test_resize(self):
        self.each_invalidates(lambda tw: tw.app._apply_resize(100, 30))

    def test_theme(self):
        self.each_invalidates(lambda tw: tw.app.set_theme("amber"))

    def test_theme_preview(self):
        def preview(tw):
            with tw.app._theme_preview() as show:
                show("amber")
                self.n[0] = 0
                tw.frame()
                self.assertGreater(self.n[0], 0)
        self.each_invalidates(preview)

    def test_language(self):
        lang = i18n.lang
        other = next(code for code, _name in i18n.available() if code != lang)
        self.addCleanup(i18n.set, lang)
        self.each_invalidates(lambda tw: i18n.set(other))

    def test_child_hidden(self):
        self.each_invalidates(lambda tw: setattr(tw.row.body[2], "hidden", True))

    def test_child_list_by_add(self):
        self.each_invalidates(lambda tw: tw.row.add(Button(0, 0, "New")))

    def test_child_list_in_place(self):
        self.each_invalidates(lambda tw: tw.row.body.append(Button(0, 0, "New")))

    def test_track_in_place(self):
        self.each_invalidates(lambda tw: tw.root.sizes.__setitem__(2, 6))

    def test_pad_in_place(self):
        def pad(tw):
            tw.row.pad = [0, 0, 0, 0]
            self.settled(tw)
            x = tw.row.body[0].x
            tw.row.pad[3] = 2
            tw.frame()
            self.assertEqual(tw.row.body[0].x, x + 2)
            tw.row.pad[3] = 3
        self.each_invalidates(pad)

    def test_grid_cell_in_place(self):
        self.each_invalidates(lambda tw: tw.grid.cells.__setitem__(0, [0, 1]))

    def test_layout_changed(self):
        self.each_invalidates(lambda tw: tw.free.layout_changed())

    def test_section_opened(self):
        self.each_invalidates(lambda tw: tw.sec.set_open(False))

    def test_tab_switched(self):
        self.each_invalidates(lambda tw: tw.tabs.select(1))


class WhatTheCacheSees(unittest.TestCase):
    def frame(self, app):
        app._compose(app.screen)

    def test_label_text_in_a_flex(self):
        """A Label keeps the size it came into the Flex with, whatever its
        text becomes: its natural size is taken when it is added. That was
        so before the cache and is so with it and without it."""
        for cached in (True, False):
            app = new_app(40, 6)
            lab, btn = Label(0, 0, "abc"), Button(0, 0, "Go")
            flex = Flex(0, 1, 40, 3, children=[lab, btn], gap=1)
            flex.layout_cache = cached
            app.add(flex)
            self.frame(app)
            before = (lab.w, btn.x)
            lab.text_ = "abcdefghij"
            self.frame(app)
            self.assertEqual((lab.w, btn.x), before, "cached=%s" % cached)
            row = "".join(app.screen.ch[40:80])
            # the caption runs on up to the button, which stays where it was
            self.assertTrue(row.startswith("abcd"), row)
            self.assertEqual(row[btn.x:btn.x + 6], "► Go ◄", row)

    def test_a_child_that_measures_itself_is_laid_out_on_the_next_frame(self):
        app = new_app(40, 8)
        s, btn = Sized(2), Button(0, 0, "Go")
        flex = Flex(0, 1, 40, 5, children=[s, btn], gap=1, align="start")
        app.add(flex)
        self.frame(app)
        self.assertEqual((s.w, btn.x), (6, 7))
        s.n = 9                                 # an attribute: seen
        self.frame(app)
        self.assertEqual((s.w, btn.x), (13, 14))

    def test_data_changed_in_place_needs_layout_changed(self):
        app = new_app(40, 8)
        s, btn = Sized(2), Button(0, 0, "Go")
        flex = Flex(0, 1, 40, 5, orientation="v", children=[s, btn], align="start")
        app.add(flex)
        self.frame(app)
        self.frame(app)
        self.assertEqual((s.h, btn.y), (1, 2))
        s.rows.append("row")                    # in place: nobody was told
        self.frame(app)
        self.assertEqual((s.h, btn.y), (1, 2))  # still the old layout
        s.layout_changed()
        self.frame(app)
        self.assertEqual((s.h, btn.y), (2, 3))

    def test_a_child_replaced_by_one_that_compares_equal_is_laid_out(self):
        """The child list is compared by identity. Two widgets of a class
        with ``__eq__`` may compare equal; the new one still has no rect."""
        for cached in (True, False):
            app = new_app(40, 8)
            a, b, btn = Tag(0, 0, "one"), Tag(0, 0, "one"), Button(0, 0, "Go")
            self.assertEqual(a, b)
            flex = Flex(0, 2, 40, 5, orientation="v", children=[a, btn], align="start")
            flex.layout_cache = cached
            app.add(flex)
            self.frame(app)
            self.frame(app)
            self.assertEqual((a.x, a.y), (0, 2))
            self.assertEqual((b.x, b.y), (0, 0))
            flex.body[0] = b                    # in place: nobody was told
            self.frame(app)
            self.assertEqual((b.x, b.y), (0, 2), "cached=%s" % cached)

    def test_the_freshness_check_does_not_call_eq_on_a_child(self):
        """``_layout_fresh`` asks which objects the list holds, not whether
        they are equal: a child whose ``__eq__`` raises does not stop it."""
        app = new_app(40, 8)
        a, b, btn = Tag(0, 0, "one"), Tag(0, 0, "two"), Button(0, 0, "Go")
        flex = Flex(0, 2, 40, 5, orientation="v", children=[a, btn], align="start")
        app.add(flex)
        self.frame(app)
        self.frame(app)
        flex.body[0] = b
        e = W.layout_epoch()
        with mock.patch.object(Tag, "__eq__", side_effect=RuntimeError("no ==")):
            flex._layout_fresh()                # an edited list: lays out, tells the others
        self.assertEqual((b.x, b.y), (0, 2))
        self.assertGreater(W.layout_epoch(), e)

    def test_without_the_cache_it_is_seen_at_once(self):
        app = new_app(40, 8)
        s, btn = Sized(2), Button(0, 0, "Go")
        flex = Flex(0, 1, 40, 5, orientation="v", children=[s, btn], align="start")
        flex.layout_cache = False
        app.add(flex)
        self.frame(app)
        s.rows.append("row")
        self.frame(app)
        self.assertEqual((s.h, btn.y), (2, 3))

    def test_layout_changed_also_invalidates_and_can_schedule_a_paint(self):
        app = new_app(40, 8)
        btn = Button(0, 0, "Go")
        app.add(btn)
        self.frame(app)
        object.__setattr__(btn, "_inv", False)
        app._needs_paint = False
        e = W.layout_epoch()
        btn.layout_changed(app)
        self.assertTrue(btn._inv)
        self.assertTrue(app._needs_paint)
        self.assertEqual(W.layout_epoch(), e + 1)

    def test_the_epoch_moves_only_for_what_a_layout_reads(self):
        btn = Button(0, 0, "Go")
        e = W.layout_epoch()
        btn.text_ = "Other"                     # a plain widget: not read
        btn.disabled = True
        self.assertEqual(W.layout_epoch(), e)
        btn.hidden = True
        self.assertEqual(W.layout_epoch(), e + 1)
        btn.hidden = True                       # the same value again
        self.assertEqual(W.layout_epoch(), e + 1)
        for name, value in (("x", 5), ("y", 5), ("w", 9), ("h", 2), ("frame", "none"),
                            ("stretch", "w"), ("min_wh", (2, 2))):
            e = W.layout_epoch()
            setattr(btn, name, value)
            self.assertEqual(W.layout_epoch(), e + 1, name)
        s = Sized()                             # has natural(): everything counts
        e = W.layout_epoch()
        s.anything = 1
        self.assertEqual(W.layout_epoch(), e + 1)
        rule = Rule(0, 0, 5)                    # stretch is a property
        e = W.layout_epoch()
        rule.title = "t"
        self.assertEqual(W.layout_epoch(), e + 1)


if __name__ == "__main__":
    unittest.main()
