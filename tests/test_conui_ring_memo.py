"""
The focus ring is built once per composed frame (``App._ring``).

``App.focused()`` used to build the ring at every call, and every child of
a layout container asks once per draw. Now the ring built first in a
``_compose`` is kept until that compose ends, unless something that can
change it happened: a widget attribute write that changed a value, a
``Widget.invalidate()``, or a different ``focus_list``. Outside a compose
nothing is kept.

Every test that changes something between two ``focused()`` calls does it
inside one frame (from ``App.before_draw``, which runs in ``_compose``) and
compares with a ring built from scratch.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import App                                  # noqa: E402
from console_ui.pages import Page, PageManager              # noqa: E402
from console_ui.transport import Transport                  # noqa: E402
from console_ui.widgets import Button, Label, TextInput     # noqa: E402
from console_ui.widgets_layout import (Collapsible, Flex, Grid,  # noqa: E402
                                       SplitPane, Tabs)


class QuietTransport(Transport):
    """Never blocks, swallows the output."""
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


def new_app(cols=80, rows=24):
    app = App(cols=cols, rows=rows, transport=QuietTransport(cols, rows))
    app.EOF_EMPTY_BATCHES = float("inf")
    app.fps = 0
    return app


def step(app, events=()):
    app._running = True
    app.transport.queue = list(events)
    app._pump()
    app._dispatch_pending()


def counting(app):
    """Count ``_focus_ring`` builds; returns the one-item list holding it."""
    n = [0]
    orig = app._focus_ring

    def counted():
        n[0] += 1
        return orig()

    app._focus_ring = counted
    return n


def fresh(app):
    """The focused widget from a ring built from scratch, kept or not."""
    ring = App._focus_ring(app)
    return ring[app.focus_idx % len(ring)] if ring else None


def in_frame(app, body):
    """Run ``body()`` inside one ``_compose`` (as ``before_draw``)."""
    done = []

    def hook(a, scr):
        if not done:
            done.append(True)
            body()

    app.before_draw = hook
    try:
        app._compose(app.screen)
    finally:
        app.before_draw = None
    assert done


class BuildsPerFrame(unittest.TestCase):
    def _page(self):
        app = new_app()
        kids = [Button(0, 0, "B%d" % i) for i in range(12)]
        app.add(Flex(0, 1, 80, 20, orientation="v", children=kids))
        app.add(Button(2, 22, "Last"))
        return app, kids

    def test_one_build_for_a_frame_of_many_calls(self):
        app, kids = self._page()
        app._compose(app.screen)
        n = counting(app)
        app._compose(app.screen)
        self.assertEqual(n[0], 1)

    def test_switch_off_builds_at_every_call(self):
        app, kids = self._page()
        app.ring_memo = False
        app._compose(app.screen)
        n = counting(app)
        app._compose(app.screen)
        # _compose, the status bar and each of the 12 Flex children
        self.assertEqual(n[0], 14)

    def test_same_cells_with_and_without(self):
        app, kids = self._page()
        app._focus_widget(kids[5])
        app._compose(app.screen)
        with_memo = (list(app.screen.ch), list(app.screen.fg), list(app.screen.bg))
        app.ring_memo = False
        app._compose(app.screen)
        self.assertEqual(with_memo, (list(app.screen.ch), list(app.screen.fg),
                                     list(app.screen.bg)))

    def test_nothing_is_kept_between_frames(self):
        app, kids = self._page()
        app._compose(app.screen)
        self.assertIsNone(app._ring_kept)
        self.assertFalse(app._ring_live)
        n = counting(app)
        app.focused()
        app.focused()
        self.assertEqual(n[0], 2)

    def test_in_place_change_outside_a_frame_is_seen_at_once(self):
        app = new_app()
        a, b = Button(1, 3, "A"), Button(1, 4, "B")
        sec = Collapsible(0, 2, 30, "More", children=[a], open=True)
        app.add(sec)
        app._compose(app.screen)
        self.assertEqual(app._focus_ring(), [sec, a])
        sec.body.append(b)                      # no attribute write at all
        self.assertTrue(app._focus_widget(b))
        self.assertIs(app.focused(), b)

    def test_a_draw_that_raises_leaves_no_ring_behind(self):
        app, kids = self._page()

        def boom(a, scr):
            a.focused()
            raise RuntimeError("draw failed")

        app.before_draw = boom
        with self.assertRaises(RuntimeError):
            app._compose(app.screen)
        app.before_draw = None
        self.assertFalse(app._ring_live)
        self.assertIsNone(app._ring_kept)

    def test_a_frame_composed_inside_a_frame(self):
        """A draw that paints the app again (a modal opened from a draw
        does): the outer frame goes on with a ring built at every call."""
        app, kids = self._page()
        seen = []

        def body():
            first = app.focused()
            app.before_draw = None
            app._compose(app.screen)            # the inner frame
            kids[0].disabled = True
            seen.append((first, app.focused(), fresh(app)))

        in_frame(app, body)
        first, second, want = seen[0]
        self.assertIs(first, kids[0])
        self.assertIs(second, want)
        self.assertIs(second, kids[1])


class ChangeInsideOneFrame(unittest.TestCase):
    """Between two ``focused()`` calls of one frame something changes; the
    second call must answer as a ring built from scratch does."""

    def check(self, app, change, expect_changed=True):
        got = []

        def body():
            before = app.focused()
            self.assertIs(before, fresh(app))
            change()
            got.append((before, app.focused(), fresh(app)))

        in_frame(app, body)
        before, after, want = got[0]
        self.assertIs(after, want)
        if expect_changed:
            self.assertIsNot(after, before)
        return before, after

    def _three(self):
        app = new_app()
        ws = [Button(2, 2 + i, "B%d" % i) for i in range(3)]
        for w in ws:
            app.add(w)
        return app, ws

    def test_focus_index(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: setattr(app, "focus_idx", 2))
        self.assertIs(after, ws[2])

    def test_move_focus(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: app.move_focus(1))
        self.assertIs(after, ws[1])

    def test_focus_widget(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: app._focus_widget(ws[2]))
        self.assertIs(after, ws[2])

    def test_hidden(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: setattr(ws[0], "hidden", True))
        self.assertIs(after, ws[1])

    def test_disabled(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: setattr(ws[0], "disabled", True))
        self.assertIs(after, ws[1])

    def test_enabled_again(self):
        app, ws = self._three()
        ws[0].disabled = True
        before, after = self.check(app, lambda: setattr(ws[0], "disabled", False))
        self.assertIs(before, ws[1])
        self.assertIs(after, ws[0])

    def test_focusable_of_a_child(self):
        app = new_app()
        a, b = Button(0, 0, "A"), Button(0, 0, "B")
        app.add(Flex(0, 1, 40, 5, orientation="v", children=[a, b]))
        _, after = self.check(app, lambda: setattr(a, "focusable", False))
        self.assertIs(after, b)

    def test_hidden_child_of_a_layout(self):
        """Hiding a Flex child shows in the ring once the Flex has laid out
        again; the layout writes the children it found room for."""
        app = new_app()
        a, b = Button(0, 0, "A"), Button(0, 0, "B")
        flex = Flex(0, 1, 40, 5, orientation="v", children=[a, b])
        app.add(flex)

        def change():
            a.hidden = True
            flex.layout()

        _, after = self.check(app, change)
        self.assertIs(after, b)

    def test_widget_added(self):
        app = new_app()
        late = Button(2, 5, "Late")
        _, after = self.check(app, lambda: app.add(late))
        self.assertIs(after, late)

    def test_widget_removed(self):
        app, ws = self._three()

        def remove():
            app.widgets.remove(ws[0])
            app.focus_list.remove(ws[0])

        _, after = self.check(app, remove)
        self.assertIs(after, ws[1])

    def test_focus_list_replaced(self):
        app, ws = self._three()
        _, after = self.check(app, lambda: setattr(app, "focus_list", [ws[2], ws[1]]))
        self.assertIs(after, ws[2])

    def test_tabs_page(self):
        app = new_app()
        a, b = Button(3, 3, "A"), Button(3, 3, "B")
        tabs = Tabs(1, 1, 40, 8, pages=[("One", [a]), ("Two", [b])])
        app.add(tabs)
        app.focus_idx = 1
        before, after = self.check(app, lambda: tabs.select(1))
        self.assertIs(before, a)
        self.assertIs(after, b)

    def test_collapsible_opened_and_closed(self):
        app = new_app()
        a = Button(1, 3, "A")
        sec = Collapsible(0, 2, 30, "More", children=[a], open=False)
        last = Button(1, 8, "Last")
        app.add(sec)
        app.add(last)
        app.focus_idx = 1
        before, after = self.check(app, lambda: sec.set_open(True))
        self.assertIs(before, last)
        self.assertIs(after, a)
        before, after = self.check(app, lambda: sec.set_open(False))
        self.assertIs(after, last)

    def test_flex_child_added_and_removed(self):
        app = new_app()
        a, b = Button(0, 0, "A"), Button(0, 0, "B")
        flex = Flex(0, 1, 40, 6, orientation="v", children=[a])
        app.add(flex)
        app.focus_idx = 1
        before, after = self.check(app, lambda: flex.add(b))
        self.assertIs(before, a)
        self.assertIs(after, b)
        app.focus_idx = 0
        _, after = self.check(app, lambda: flex.remove(a))
        self.assertIs(after, b)

    def test_grid_child_added(self):
        app = new_app()
        a, b = Button(0, 0, "A"), Button(0, 0, "B")
        grid = Grid(0, 1, 40, 6, columns=1, children=[a])
        app.add(grid)
        app.focus_idx = 1
        _, after = self.check(app, lambda: grid.add(b))
        self.assertIs(after, b)

    def test_splitpane_child_swapped(self):
        app = new_app()
        a, b, c = (TextInput(0, 0, w=10), TextInput(0, 0, w=10),
                   TextInput(0, 0, w=10))
        split = SplitPane(0, 1, 40, 6, first=a, second=b)
        app.add(split)
        _, after = self.check(app, lambda: setattr(split, "first", c))
        self.assertIs(after, c)

    def test_child_list_changed_in_place_then_invalidate(self):
        """An in-place change is not an attribute write; ``invalidate()``
        after it (the documented call) drops the kept ring."""
        app = new_app()
        a, b = Button(1, 3, "A"), Button(1, 4, "B")
        sec = Collapsible(0, 2, 30, "More", children=[a], open=True)
        app.add(sec)
        app.focus_idx = 2

        def change():
            sec.body.append(b)
            sec.invalidate()

        before, after = self.check(app, change)
        self.assertIs(before, sec)              # index 2 of a ring of 2
        self.assertIs(after, b)

    def test_page_change(self):
        app = new_app()

        class One(Page):
            def build(self, a):
                return [Button(2, 2, "One")]

        class Two(Page):
            def build(self, a):
                return [Label(2, 2, "two"), TextInput(2, 4, w=10)]

        pm = PageManager(app)
        pm.goto(One())
        before, after = self.check(app, lambda: pm.goto(Two()))
        self.assertIsInstance(before, Button)
        self.assertIsInstance(after, TextInput)

    def test_no_change_no_build(self):
        app, ws = self._three()
        n = counting(app)
        self.check(app, lambda: None, expect_changed=False)
        # in the hook: one build for both focused() calls (fresh() builds
        # on the class and is not counted); the rest of the frame reuses it
        self.assertEqual(n[0], 1)


class ModalsAndMenus(unittest.TestCase):
    """A dialog, a popup and a menu run their own loop from a handler;
    every frame they paint has its own ring and none is left behind."""

    def _app(self):
        app = new_app()
        self.a, self.b = Button(2, 2, "A"), Button(2, 4, "B")
        app.add(self.a)
        app.add(self.b)
        app.menubar = [("&File", [{"label": "&Hide A",
                                   "action": lambda a: setattr(self.a, "hidden", True)},
                                  {"label": "E&xit", "action": lambda a: a.quit()}])]
        app._running = True
        app._compose(app.screen)
        return app

    def test_modal_opened_and_closed(self):
        app = self._app()
        seen = []

        def draw(scr):
            seen.append((app.focused(), fresh(app)))

        def handle(ev):
            if ev == "x":
                self.a.disabled = True          # changes the ring mid-dialog
                app.transport.queue = ["ESCAPE"]    # the next batch
                return App._CONTINUE
            return None if ev == "ESCAPE" else App._CONTINUE

        app.transport.queue = ["x"]
        app.modal(handle, draw)
        self.assertTrue(seen)
        for got, want in seen:
            self.assertIs(got, want)
        self.assertIs(seen[0][0], self.a)
        self.assertIs(seen[-1][0], self.b)
        self.assertIsNone(app._ring_kept)
        self.assertIs(app.focused(), self.b)

    def test_menu_action_changes_the_ring(self):
        app = self._app()
        self.assertIs(app.focused(), self.a)
        step(app, ["F10", "ENTER"])             # File > Hide A
        self.assertTrue(self.a.hidden)
        self.assertIs(app.focused(), self.b)
        self.assertIs(app.focused(), fresh(app))

    def test_popup_list_leaves_the_focus_alone(self):
        app = self._app()
        app.focus_idx = 1
        app.transport.queue = ["DOWN", "ENTER"]
        self.assertEqual(app.popup_list(5, 5, None, ["one", "two", "three"]), 1)
        self.assertIs(app.focused(), self.b)
        self.assertIsNone(app._ring_kept)


class RandomChanges(unittest.TestCase):
    """Random changes between ``focused()`` calls inside one frame: the kept
    ring always answers as a fresh one."""

    def test_random(self):
        rng = random.Random(20261206)
        for case in range(40):
            app = new_app()
            leaves = [Button(0, 0, "L%d" % i) for i in range(4)]
            page_a = [Button(3, 12, "PA")]
            page_b = [Button(3, 12, "PB1"), Button(3, 13, "PB2")]
            body = [Button(1, 18, "C1"), Button(1, 19, "C2")]
            flex = Flex(0, 1, 40, 8, orientation="v", children=leaves)
            tabs = Tabs(0, 10, 40, 6, pages=[("a", page_a), ("b", page_b)])
            sec = Collapsible(0, 17, 30, "S", children=body, open=True)
            top = [Button(50, 2 + i, "T%d" % i) for i in range(3)]
            for w in [flex, tabs, sec] + top:
                app.add(w)
            everyone = leaves + page_a + page_b + body + top + [flex, tabs, sec]

            def one_change():
                k = rng.randrange(9)
                w = rng.choice(everyone)
                if k == 0:
                    w.hidden = not w.hidden
                elif k == 1:
                    w.disabled = not w.disabled
                elif k == 2:
                    w.focusable = not w.focusable
                elif k == 3:
                    tabs.select(rng.randrange(2))
                elif k == 4:
                    sec.set_open(not sec.open)
                elif k == 5:
                    app.focus_idx = rng.randrange(20)
                elif k == 6:
                    app.move_focus(rng.choice((-1, 1)))
                elif k == 7:
                    flex.layout()
                else:
                    t = rng.choice(top)
                    if t in app.focus_list:
                        app.focus_list.remove(t)
                    else:
                        app.focus_list.append(t)

            def body_fn():
                for _ in range(30):
                    one_change()
                    self.assertIs(app.focused(), fresh(app), "case %d" % case)
                    if rng.random() < 0.5:
                        self.assertIs(app.focused(), fresh(app))

            in_frame(app, body_fn)


if __name__ == "__main__":
    unittest.main()
