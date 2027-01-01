"""A ``Desk`` that hosts file panels and terminals side by side.

Drag and drop goes through the desk to the child of the window under the
pointer, and a drag held over a taskbar entry raises that window. A
``FilePanels`` in a ``raw`` window gets the keys the app would take first.
``snapshot`` / ``apply`` give and take the layout as plain data, the
move/size mode places a window with the keys, and ``Window.badge`` puts a
marker in a title. The keys of windows that are not raw stay as they were.
Headless: nothing reaches a terminal."""
import builtins
import json
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import actions, i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Label, TextInput, Widget  # noqa: E402
from console_ui.widgets_files import ROLES, FileList, FilePanels  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402
from console_ui.widgets_window import Desk, Window  # noqa: E402

from files_fakes import ListSource, cell, draw, files, row_text  # noqa: E402

COLS, ROWS = 100, 30


def src(n=10):
    s = ListSource(files(n))
    s.sort("name", False, True)
    return s


class Keys(Widget):
    """A child that records its keys and takes those in ``takes``."""
    kind = "deskhostkeys"

    def __init__(self, takes=()):
        super().__init__(0, 0, 10, 4)
        self.takes = tuple(takes)
        self.got = []

    def on_key(self, key, app):
        self.got.append(key)
        return key in self.takes


class Base(unittest.TestCase):
    def build(self, wins, **kw):
        self.app = app = App(cols=COLS, rows=ROWS)
        app.intro = None
        self.desk = desk = Desk(wins, **kw)
        desk.x, desk.y, desk.w, desk.h = 0, 1, COLS, ROWS - 2
        app.add(desk)
        app._focus_widget(desk)
        self.scr = draw(app)
        return desk

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        self.scr = draw(self.app)
        return self.scr

    def row_of(self, lst, name):
        for y in range(lst.y, lst.y + lst.h):
            if name in row_text(self.scr, y, lst.x, lst.w):
                return y
        raise AssertionError("%r is not drawn" % (name,))

    def task_x(self, key):
        for x0, _x1, win in self.desk._tasks:
            if win.key == key:
                return x0 + 1
        raise AssertionError(key)


# ---------------------------------------------------------------------------
# drag and drop across windows, and the taskbar
# ---------------------------------------------------------------------------
class DragAcrossWindows(Base):
    def setUp(self):
        self.a = FileList(0, 0, 10, 5, source=src())
        self.b = FileList(0, 0, 10, 5, source=src())
        self.c = Label(0, 0, "plain")
        self.build([Window("c", "Gamma", self.c, (0.5, 1.0, 30, 6)),
                    Window("b", "Beta", self.b, (1.0, 0.0, 0.45, 0.7)),
                    Window("a", "Alpha", self.a, (0.0, 0.0, 0.45, 0.7))])
        self.drops = []
        self.a.drag_payload = lambda names, app: {"names": names}
        self.b.on_dropped = lambda payload, name, x, y, mods, app: \
            self.drops.append((payload, name, x, y))
        self.clock = [100.0]
        self.desk.clock = lambda: self.clock[0]
        self.ended = []                 # what drag_ended of the list in "a" was told
        ended = self.a.drag_ended

        def drag_ended(app, dropped):
            self.ended.append(dropped)
            ended(app, dropped)

        self.a.drag_ended = drag_ended

    def start(self):
        """Drag f03.txt out of the list in window "a"."""
        y = self.row_of(self.a, "f03.txt")
        x = self.a.x + 3
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0))
        self.app._last_click = None                     # no double click
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 2, y, 0))
        self.assertIsNotNone(self.app.drag)
        self.assertIs(self.app.drag.source, self.a)
        return y

    def test_from_one_window_into_the_list_of_another(self):
        self.start()
        ty = self.row_of(self.b, "dir01")
        tx = self.b.x + 4
        self.send(("MOUSE_DRAG", tx, ty, 0))
        self.assertIs(self.app.drag.target, self.b)
        self.assertEqual(self.app.drag.effect, ("row", "dir01"))
        self.assertEqual(cell(self.scr, tx, ty)[1:3], ROLES["drop_row"])
        self.assertEqual(self.desk.active().key, "a")           # hovering raises nothing
        self.send(("MOUSE_UP", tx, ty, 0))
        self.assertEqual(self.drops, [({"names": ["f03.txt"]}, "dir01", tx, ty)])
        self.assertIsNone(self.app.drag)
        self.assertIsNone(self.desk._grab)
        self.assertIsNone(self.a._dragged)
        self.assertIsNone(self.b._drop)
        self.assertEqual(self.desk.active().key, "a")           # a drop raises nothing either

    def over_b(self):
        """Start the drag and take it over a folder of the list in "b"."""
        self.start()
        ty = self.row_of(self.b, "dir01")
        tx = self.b.x + 4
        self.send(("MOUSE_DRAG", tx, ty, 0))
        self.assertEqual(self.app.drag.effect, ("row", "dir01"))
        return tx, ty

    def assert_ended_without_a_drop(self, tx, ty):
        app, desk = self.app, self.desk
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.a._dragging(), ())
        self.assertIsNone(self.a._dragged)
        self.assertIsNone(self.b._drop)
        self.assertIsNone(desk._grab)
        self.assertEqual([h for _d, _s, h in app._timers if not h.cancelled], [])
        self.send(("MOUSE_UP", tx, ty, 0))
        self.assertEqual(self.drops, [])
        self.assertEqual(self.ended, [False])                   # told once
        self.assertFalse(app._dnd_dead)
        self.assertIsNone(app._drag)

    def test_the_source_window_closed_during_the_drag_ends_it(self):
        tx, ty = self.over_b()
        self.desk.close(self.desk.find("a"))
        self.assert_ended_without_a_drop(tx, ty)

    def test_the_source_window_removed_during_the_drag_ends_it(self):
        tx, ty = self.over_b()
        self.desk.remove(self.desk.find("a"))
        self.assert_ended_without_a_drop(tx, ty)

    def test_a_layout_applied_that_closes_the_source_window_ends_the_drag(self):
        tx, ty = self.over_b()
        self.desk.apply({"windows": [{"key": "a", "open": False}]})
        self.assert_ended_without_a_drop(tx, ty)

    def test_another_window_closed_or_a_layout_applied_leaves_the_drag(self):
        desk = self.desk
        tx, ty = self.over_b()
        desk.close(desk.find("c"))
        self.assertIsNotNone(self.app.drag)
        desk.apply(desk.snapshot())
        self.assertIsNotNone(self.app.drag)
        self.assertEqual(desk._grab[0], "child")
        self.send(("MOUSE_DRAG", tx, ty, 0), ("MOUSE_UP", tx, ty, 0))
        self.assertEqual([d[:2] for d in self.drops], [({"names": ["f03.txt"]}, "dir01")])
        self.assertEqual(self.ended, [True])
        self.assertIsNone(desk._grab)

    def test_the_window_on_top_is_the_one_asked(self):
        desk = self.desk
        cover = desk.add(Window("d", "Delta", Label(0, 0, "cover"), (1.0, 0.0, 0.45, 0.7)))
        desk.lift(desk.find("a"))
        self.scr = draw(self.app)
        self.start()
        x, y, w, h = desk.rect(cover)
        self.send(("MOUSE_DRAG", x + 4, y + 3, 0))              # over "d", which covers "b"
        self.assertIs(self.app.drag.target, desk)
        self.assertIsNone(self.app.drag.effect)
        self.send(("MOUSE_UP", x + 4, y + 3, 0))
        self.assertEqual(self.drops, [])

    def test_a_title_bar_a_frame_and_the_bare_desk_take_nothing(self):
        desk = self.desk
        self.start()
        x, y, w, h = desk.rect(desk.find("b"))
        for cx, cy in ((x + 5, y), (x, y + 2), (COLS - 2, ROWS - 4)):
            self.send(("MOUSE_DRAG", cx, cy, 0))
            self.assertIs(self.app.drag.target, desk, (cx, cy))
            self.assertIsNone(self.app.drag.effect)
        self.send(("MOUSE_UP", COLS - 2, ROWS - 4, 0))
        self.assertEqual(self.drops, [])
        self.assertIsNone(self.app.drag)

    def test_child_at(self):
        desk = self.desk
        self.assertIs(desk.child_at(self.a.x + 2 - desk.x, self.a.y + 2 - desk.y), self.a)
        x, y, _w, _h = desk.rect(desk.find("a"))
        self.assertIsNone(desk.child_at(x + 3 - desk.x, y - desk.y))        # the title bar
        self.assertIsNone(desk.child_at(self.task_x("a") - desk.x, desk.h - 1))
        self.assertIsNone(desk.child_at(COLS - 2, 20))                      # the bare desk

    def test_held_over_a_taskbar_entry_the_window_is_raised(self):
        desk, clock = self.desk, self.clock
        self.start()
        self.assertEqual([w.key for w in desk.wins], ["c", "b", "a"])
        bar = desk.y + desk.h - 1
        self.send(("MOUSE_DRAG", self.task_x("c"), bar, 0))
        self.assertEqual(desk.active().key, "a")
        clock[0] += 0.4
        self.app._drag_pulse()                                  # the pointer rests
        self.assertEqual(desk.active().key, "a")                # not yet
        clock[0] += 0.1
        self.app._drag_pulse()
        self.assertEqual(desk.active().key, "c")                # half a second: raised
        self.assertEqual([w.key for w in desk.wins], ["b", "a", "c"])
        self.assertIsNotNone(self.app.drag)                     # the drag goes on
        self.assertIsNone(self.app.drag.effect)                 # the bar takes no drop
        desk.lift(desk.find("a"))
        clock[0] += 5
        self.app._drag_pulse()
        self.assertEqual(desk.active().key, "a")                # once per stay

    def test_the_stay_starts_over_on_another_entry_and_after_leaving(self):
        desk, clock = self.desk, self.clock
        self.start()
        bar = desk.y + desk.h - 1
        self.send(("MOUSE_DRAG", self.task_x("c"), bar, 0))
        clock[0] += 0.4
        self.send(("MOUSE_DRAG", self.task_x("b"), bar, 0))     # another entry
        clock[0] += 0.4
        self.app._drag_pulse()
        self.assertEqual(desk.active().key, "a")
        self.send(("MOUSE_DRAG", 60, 10, 0))                    # away from the bar
        clock[0] += 5
        self.send(("MOUSE_DRAG", self.task_x("b"), bar, 0))     # and back
        self.assertEqual(desk.active().key, "a")
        clock[0] += 0.5
        self.app._drag_pulse()
        self.assertEqual(desk.active().key, "b")

    def test_a_hidden_window_is_opened_and_takes_the_drop(self):
        desk, clock = self.desk, self.clock
        desk.close(desk.find("b"))
        self.scr = draw(self.app)
        self.start()
        bar = desk.y + desk.h - 1
        self.send(("MOUSE_DRAG", self.task_x("b"), bar, 0))
        clock[0] += 0.5
        self.app._drag_pulse()
        self.assertTrue(desk.find("b").open)
        self.assertEqual(desk.active().key, "b")
        self.scr = draw(self.app)
        ty = self.row_of(self.b, "f02.txt")
        self.send(("MOUSE_DRAG", self.b.x + 4, ty, 0), ("MOUSE_UP", self.b.x + 4, ty, 0))
        self.assertEqual([d[1] for d in self.drops], [None])
        self.assertIsNone(desk._hold)

    def test_a_release_on_the_bar_drops_nothing_and_presses_nothing(self):
        desk = self.desk
        self.start()
        bar = desk.y + desk.h - 1
        self.send(("MOUSE_DRAG", self.task_x("c"), bar, 0), ("MOUSE_UP", self.task_x("c"), bar, 0))
        self.assertEqual(self.drops, [])
        self.assertEqual(desk.active().key, "a")
        self.assertIsNone(desk._hold)
        self.assertIsNone(self.app.drag)

    def test_without_a_drag_the_bar_is_as_it_was(self):
        desk = self.desk
        bar = desk.y + desk.h - 1
        self.clock[0] += 10
        self.send(("MOUSE_DOWN", self.task_x("c"), bar, 0), ("MOUSE_UP", self.task_x("c"), bar, 0))
        self.assertEqual(desk.active().key, "c")

    def test_the_old_hooks_of_a_child_are_called_as_before(self):
        class Old(Widget):
            kind = "deskhostold"

            def __init__(self):
                super().__init__(0, 0, 10, 4)
                self.got = []

            def on_click(self, app, lx, ly):
                self.got.append("click")

            def on_drag(self, app, lx, ly):
                self.got.append("drag")

            def on_release(self, app, lx, ly):
                self.got.append("release")

        old = Old()
        self.desk.add(Window("o", "Old", old, (0.5, 0.5, 20, 6)))
        self.scr = draw(self.app)
        x, y = old.x + 1, old.y + 1
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 3, y, 0), ("MOUSE_UP", x + 3, y, 0))
        self.assertEqual(old.got, ["click", "drag", "release"])
        old.got = []
        self.desk.on_click(None, x - self.desk.x, y - self.desk.y)      # no app at all
        self.desk.on_drag(None, x + 1 - self.desk.x, y - self.desk.y)
        self.desk.on_release(None, x + 1 - self.desk.x, y - self.desk.y)
        self.assertEqual(old.got, ["click", "drag", "release"])


# ---------------------------------------------------------------------------
# file panels in a raw window
# ---------------------------------------------------------------------------
class PanelsInARawWindow(Base):
    def setUp(self):
        self.panels = FilePanels(0, 0, 60, 16, left=src(), right=src())
        self.seen = []
        on_key = self.panels.on_key
        self.panels.on_key = lambda key, app: (self.seen.append(key), on_key(key, app))[1]
        self.build([Window("x", "Other", Keys(), (1.0, 1.0, 20, 6)),
                    Window("fm", "Files", self.panels, (0.0, 0.0, 70, 20), raw=True)])
        self.other = self.app.add(TextInput(0, 0, w=10))
        self.app._focus_widget(self.desk)
        self.app.key_capture = self.desk.capture
        self.copied = []
        self.app.actions.add("test.copy", lambda t, app: self.copied.append(1), keys="F5")

    def test_tab_switches_the_panel_and_not_the_focus(self):
        p = self.panels
        self.assertIs(p.active, p.left)
        self.send("TAB")
        self.assertIs(p.active, p.right)
        self.assertIs(self.app.focused(), self.desk)
        self.send("TAB")
        self.assertIs(p.active, p.left)
        self.assertEqual(self.seen, ["TAB", "TAB"])             # once each

    def test_ctrl_u_swaps_the_panels(self):
        p = self.panels
        left, right = p.left, p.right
        self.send("CTRL_U")
        self.assertIs(p.left, right)
        self.assertIs(p.right, left)

    def test_f5_reaches_the_panels_and_then_the_app(self):
        self.send("F5")
        self.assertIn("F5", self.seen)                          # the child was offered it
        self.assertEqual(self.copied, [1])                      # and left it to the app

    def test_keys_of_the_list_work(self):
        p = self.panels
        self.send("DOWN", "DOWN")
        self.assertEqual(p.left.current()[0], "dir01")
        self.send("ALT_F")                                      # quick search, not a menu
        self.assertEqual(p.left.current()[0][0], "f")

    def test_the_panels_count_as_focused_only_in_the_top_raw_window(self):
        p, desk, app = self.panels, self.desk, self.app
        self.assertIsNone(p.capture(app, "TAB"))                # taken
        desk.lift(desk.find("x"))                               # another window on top
        self.assertEqual(p.capture(app, "TAB"), "TAB")
        desk.lift(desk.find("fm"))
        desk.find("fm").raw = False                             # not raw: the desk's keys
        self.assertEqual(p.capture(app, "TAB"), "TAB")
        desk.find("fm").raw = True
        app._focus_widget(self.other)                           # the desk lost the focus
        self.assertEqual(p.capture(app, "TAB"), "TAB")
        self.assertEqual(desk.capture(app, "TAB"), "TAB")

    def test_panels_inside_a_container_in_the_window(self):
        panels = FilePanels(0, 0, 60, 12, left=src(), right=src())
        box = Flex(orientation="v", children=[panels, Label(0, 0, "command line")])
        desk = self.desk
        desk.add(Window("box", "Boxed", box, (0.5, 0.5, 70, 18), raw=True))
        self.scr = draw(self.app)
        self.assertIsNone(panels.capture(self.app, "TAB"))
        self.assertIs(panels.active, panels.right)
        desk.lift(desk.find("fm"))
        self.assertEqual(panels.capture(self.app, "TAB"), "TAB")

    def test_a_terminal_in_a_raw_window_still_gets_every_key(self):
        """``TerminalView.capture`` wants the focus, which the desk has: the
        key then goes to the view's ``on_key`` as before."""
        sent = []
        view = TerminalView(0, 0, 30, 8, sink=lambda ev: sent.append(ev) or True)
        self.desk.add(Window("t", "Term", view, (0.5, 0.5, 40, 12), raw=True))
        self.scr = draw(self.app)
        for k in ("TAB", "F5", "CTRL_C", "x"):
            self.assertIsNone(self.desk.capture(self.app, k), k)
        self.assertEqual(sent, ["TAB", "F5", "CTRL_C", "x"])
        self.assertEqual(self.copied, [])
        self.desk.pass_keys = ("F5",)
        self.assertEqual(self.desk.capture(self.app, "F5"), "F5")

    def test_a_drag_between_the_two_panels_in_the_window(self):
        """Desk, panels, list: the press goes down that chain, and the app
        finds the list to drop on the same way."""
        p = self.panels
        drops = []
        p.left.drag_payload = lambda names, app: {"names": names}
        p.right.on_dropped = lambda payload, name, x, y, mods, app: \
            drops.append((payload, name))
        y = self.row_of(p.left, "f03.txt")
        x = p.left.x + 3
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0))
        self.app._last_click = None
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 2, y, 0))
        self.assertIs(self.app.drag.source, p.left)
        ty = self.row_of(p.right, "dir00")
        self.send(("MOUSE_DRAG", p.right.x + 4, ty, 0))
        self.assertIs(self.app.drag.target, p.right)
        self.send(("MOUSE_UP", p.right.x + 4, ty, 0))
        self.assertEqual(drops, [({"names": ["f03.txt"]}, "dir00")])
        self.assertIsNone(self.app.drag)
        self.assertIsNone(self.desk._grab)
        self.assertIsNone(p._grab)
        self.assertIsNone(p.left._dragged)

    def test_a_window_that_is_not_raw_is_left_alone(self):
        desk = self.desk
        desk.lift(desk.find("x"))
        for k in ("TAB", "F6", "x"):
            self.assertEqual(desk.capture(self.app, k), k)
        self.assertEqual(desk.find("x").child.got, [])


# ---------------------------------------------------------------------------
# snapshot and apply
# ---------------------------------------------------------------------------
def four():
    return [Window("a", "Alpha", Label(0, 0, "a"), (0.0, 0.0, 0.4, 0.5)),
            Window("b", "Beta", Label(0, 0, "b"), (1.0, 0.0, 0.4, 0.5)),
            Window("c", "Gamma", Label(0, 0, "c"), (0.0, 1.0, 0.4, 0.4)),
            Window("d", "Delta", Label(0, 0, "d"), (1.0, 1.0, 30, 8), min_size=(20, 6))]


class Snapshot(Base):
    def setUp(self):
        self.build(four())

    def state(self, desk=None):
        desk = desk or self.desk
        return [(w.key, w.x, w.y, w.w, w.h, w.open, w.maxed) for w in desk.wins]

    def test_it_is_plain_data(self):
        snap = self.desk.snapshot()
        self.assertEqual(snap["version"], 1)
        self.assertEqual([e["key"] for e in snap["windows"]], ["a", "b", "c", "d"])
        self.assertEqual(sorted(snap["windows"][0]), ["h", "key", "maxed", "open", "w", "x", "y"])
        self.assertEqual(json.loads(json.dumps(snap)), snap)
        snap["windows"][0]["x"] = 99                # a copy: the desk is not touched
        self.assertNotEqual(self.desk.find("a").x, 99)

    def test_round_trip_with_z_order_maximised_and_hidden(self):
        desk = self.desk
        desk.move(desk.find("a"), 6, 3)
        desk.resize(desk.find("b"), -4, 2)
        desk.toggle_max(desk.find("c"))
        desk.close(desk.find("d"))
        desk.lift(desk.find("b"))
        before = self.state()
        self.assertEqual([s[0] for s in before], ["a", "c", "d", "b"])
        snap = json.loads(json.dumps(desk.snapshot()))
        desk.cascade()                              # everything somewhere else
        desk.lift(desk.find("a"))
        desk.lift(desk.find("d"))
        self.assertNotEqual(self.state(), before)
        self.assertEqual(desk.apply(snap), [])
        self.assertEqual(self.state(), before)
        self.assertTrue(desk.find("c").maxed)
        self.assertFalse(desk.find("d").open)
        self.assertEqual(desk.active().key, "b")
        self.assertEqual(desk.memory["z"], ["a", "c", "d", "b"])    # the memory follows

    def test_onto_a_new_desk(self):
        desk = self.desk
        desk.move(desk.find("a"), 6, 3)
        desk.toggle_max(desk.find("b"))
        desk.lift(desk.find("a"))
        snap = desk.snapshot()
        before = self.state()
        other = Desk(four())
        other.x, other.y, other.w, other.h = 0, 1, COLS, ROWS - 2
        other.layout()
        self.assertEqual(other.apply(snap), [])
        self.assertEqual(self.state(other), before)

    def test_a_window_that_is_gone_is_named_and_the_rest_applies(self):
        desk = self.desk
        desk.move(desk.find("a"), 6, 3)
        desk.lift(desk.find("a"))
        snap = desk.snapshot()
        want = {e["key"]: e for e in snap["windows"]}
        desk.remove(desk.find("c"))
        desk.cascade()
        self.assertEqual(desk.apply(snap), ["c"])
        self.assertEqual([w.key for w in desk.wins], ["b", "d", "a"])
        a = desk.find("a")
        self.assertEqual((a.x, a.y, a.w, a.h), tuple(want["a"][n] for n in "xywh"))

    def test_windows_the_snapshot_does_not_name_stay_on_top(self):
        desk = self.desk
        snap = desk.snapshot()
        new = desk.add(Window("n", "New", Label(0, 0, "n"), (0.5, 0.5, 20, 6)))
        desk.lift(desk.find("a"))
        self.scr = draw(self.app)
        box = (new.x, new.y, new.w, new.h)
        desk.apply(snap)
        self.assertEqual([w.key for w in desk.wins], ["a", "b", "c", "d", "n"])
        self.assertEqual((new.x, new.y, new.w, new.h), box)

    def test_bad_data_changes_nothing_or_only_what_is_good(self):
        desk = self.desk
        before = self.state()
        for bad in (None, 5, "x", [], {}, {"windows": None}, {"windows": 7},
                    {"windows": [None, 3, "a", {}, {"x": 1}, {"key": ["unhashable"]}]}):
            self.assertIn(desk.apply(bad), ([], [["unhashable"]]), bad)
            self.assertEqual(self.state(), before, bad)
        snap = {"windows": [
            {"key": "b", "x": "left", "y": 2, "w": 30, "h": 9, "maxed": "yes", "open": 0},
            {"key": "a", "x": 3, "y": 2, "w": 0, "h": 9},           # no width: not a box
            {"key": "c", "x": 4.0, "y": 1, "w": 33, "h": 9, "maxed": True},
            {"key": "c", "x": 50, "y": 1, "w": 33, "h": 9},         # named twice: the first
            {"key": "d", "x": float("nan"), "y": 1, "w": 33, "h": 9, "open": False},
            {"key": "zz", "x": 1, "y": 1, "w": 20, "h": 6},
        ]}
        self.assertEqual(desk.apply(snap), ["zz"])
        got = {s[0]: s for s in self.state()}
        old = {s[0]: s for s in before}
        self.assertEqual(got["b"], old["b"])                        # nothing of it was good
        self.assertEqual(got["a"], old["a"])
        self.assertEqual(got["c"], ("c", 4, 1, 33, 9, True, True))
        self.assertEqual(got["d"], old["d"][:5] + (False, False))   # only "open" was good
        self.assertEqual([w.key for w in desk.wins], ["b", "a", "c", "d"])
        draw(self.app)                                              # and it still draws

    def test_a_truth_value_is_no_number(self):
        desk = self.desk
        before = self.state()
        for field in ("x", "y", "w", "h"):
            entry = {"key": "a", "x": 3, "y": 2, "w": 30, "h": 9}
            entry[field] = True
            self.assertEqual(desk.apply({"windows": [entry]}), [])
            self.assertEqual(self.state(), before, field)
        desk.apply({"windows": [{"key": "a", "x": 3, "y": 2, "w": 30, "h": 9}]})
        self.assertEqual(self.state()[0][:5], ("a", 3, 2, 30, 9))

    def test_a_window_that_cannot_be_closed_stays_open(self):
        desk = self.desk
        desk.find("a").closable = False
        desk.apply({"windows": [{"key": "a", "open": False}, {"key": "b", "open": False}]})
        self.assertTrue(desk.find("a").open)
        self.assertFalse(desk.find("b").open)
        self.assertIn("Alpha", "".join(row_text(draw(self.app), y) for y in range(ROWS)))

    def test_a_snapshot_of_any_version_is_applied_as_far_as_it_is_known(self):
        desk = self.desk
        for version in (1, 2, 99, "next", None):
            snap = {"version": version, "later": {"x": 1},
                    "windows": [{"key": "a", "x": 5, "y": 3, "w": 31, "h": 9, "tab": 4}]}
            desk.find("a").x = 0
            self.assertEqual(desk.apply(snap), [], version)
            self.assertEqual(self.state()[0][:5], ("a", 5, 3, 31, 9), version)
        snap = {"windows": [{"key": "a", "x": 6, "y": 3, "w": 31, "h": 9}]}     # no version
        desk.apply(snap)
        self.assertEqual(self.state()[0][1], 6)

    def test_a_window_that_cannot_be_resized_is_not_maximised(self):
        desk = self.desk
        desk.find("a").resizable = False
        desk.apply({"windows": [{"key": "a", "maxed": True}]})
        self.assertFalse(desk.find("a").maxed)

    def test_apply_ends_a_drag_of_a_title_and_the_move_mode(self):
        desk = self.desk
        snap = desk.snapshot()
        x, y, _w, _h = desk.rect(desk.find("d"))
        self.send(("MOUSE_DOWN", x + 5, y, 0))
        self.assertIsNotNone(desk._grab)
        desk.begin_move_size()
        desk.apply(snap)
        self.assertIsNone(desk._grab)
        self.assertIsNone(desk.move_size)
        self.send(("MOUSE_DRAG", x + 9, y + 2, 0), ("MOUSE_UP", x + 9, y + 2, 0))
        self.assertEqual(self.desk.snapshot(), snap)

    def test_no_file_is_touched(self):
        desk = self.desk
        with mock.patch.object(builtins, "open", side_effect=AssertionError("open")), \
                mock.patch.object(os, "open", side_effect=AssertionError("os.open")):
            snap = desk.snapshot()
            desk.cascade()
            desk.apply(snap)


# ---------------------------------------------------------------------------
# moving and sizing with the keys
# ---------------------------------------------------------------------------
class MoveSizeMode(Base):
    def setUp(self):
        self.keys = Keys(takes=("x", "LEFT", "ENTER"))
        self.plain = Keys(takes=("x",))
        self.build([Window("p", "Plain", self.plain, (0.0, 0.0, 30, 8)),
                    Window("t", "Term", self.keys, (0.5, 0.5, 40, 12), raw=True)])
        self.app.key_capture = self.desk.capture

    def box(self, key="t"):
        w = self.desk.find(key)
        return w.x, w.y, w.w, w.h

    def test_the_action_has_a_label_and_no_key(self):
        acts = actions.class_actions(Desk)
        self.assertEqual(acts["window.move_size"].keys, ())
        self.assertEqual(acts["window.move_size"].label, "@act.window.move_size")
        self.assertEqual(self.app.action_keys("window.move_size"), ())
        for lang in ("en", "de", "hu", "es", "fr"):
            self.assertTrue(i18n.has("act.window.move_size", lang), lang)
            self.assertTrue(i18n.has("desk.move_size.hint", lang), lang)

    def test_arrows_move_shift_arrows_size_enter_ends_for_a_raw_window(self):
        desk = self.desk
        x, y, w, h = self.box()
        self.assertTrue(self.app.run_action("window.move_size"))
        self.assertIs(desk.move_size, desk.find("t"))
        sx, sy = desk.STEP
        self.send("LEFT", "LEFT", "UP")
        self.assertEqual(self.box(), (x - 2 * sx, y - sy, w, h))
        self.send("RIGHT", "DOWN", "DOWN")
        self.assertEqual(self.box(), (x - sx, y + sy, w, h))
        self.send("SHIFT_RIGHT", "SHIFT_DOWN")
        self.assertEqual(self.box(), (x - sx, y + sy, w + sx, h + sy))
        self.send("SHIFT_LEFT", "SHIFT_LEFT", "SHIFT_UP")
        self.assertEqual(self.box(), (x - sx, y + sy, w - sx, h))
        self.assertEqual(self.keys.got, [])                     # the terminal saw none of it
        self.send("ENTER")
        self.assertIsNone(desk.move_size)
        self.assertEqual(self.keys.got, [])
        self.assertEqual(self.box(), (x - sx, y + sy, w - sx, h))
        self.assertEqual(desk.memory["t"][:4], self.box())      # remembered
        self.send("LEFT", "ENTER")                              # the terminal's again
        self.assertEqual(self.keys.got, ["LEFT", "ENTER"])
        self.assertEqual(self.box(), (x - sx, y + sy, w - sx, h))

    def test_escape_puts_the_window_back(self):
        desk = self.desk
        before = self.box()
        desk.begin_move_size()
        self.send("LEFT", "UP", "SHIFT_RIGHT")
        self.assertNotEqual(self.box(), before)
        self.send("ESCAPE")
        self.assertIsNone(desk.move_size)
        self.assertEqual(self.box(), before)
        self.assertEqual(self.keys.got, [])

    def test_any_other_key_ends_the_mode_and_is_handled_as_always(self):
        desk = self.desk
        desk.begin_move_size()
        self.send("LEFT")
        moved = self.box()
        self.send("x")
        self.assertIsNone(desk.move_size)
        self.assertEqual(self.keys.got, ["x"])
        self.assertEqual(self.box(), moved)                     # and keeps the place

    def test_a_mouse_press_ends_the_mode(self):
        desk = self.desk
        desk.begin_move_size()
        self.send(("MOUSE_DOWN", 90, 20, 0), ("MOUSE_UP", 90, 20, 0))
        self.assertIsNone(desk.move_size)

    def test_the_mode_is_shown(self):
        desk = self.desk
        t = desk.find("t")
        x, y, _w, _h = desk.rect(t)
        self.assertEqual(row_text(self.scr, y, x + 3, 4), "Term")
        self.assertEqual(desk.status_hint, "")
        desk.begin_move_size()
        self.scr = draw(self.app)
        x, y, _w, _h = desk.rect(t)
        self.assertEqual(row_text(self.scr, y, x + 3, 6), "↔ Term")
        self.assertEqual(desk.status_hint, i18n.t("desk.move_size.hint"))
        self.send("ENTER")
        x, y, _w, _h = desk.rect(t)
        self.assertEqual(row_text(self.scr, y, x + 3, 4), "Term")
        self.assertEqual(desk.status_hint, "")

    def test_a_window_that_is_not_raw_without_the_capture(self):
        desk = self.desk
        self.app.key_capture = None
        desk.lift(desk.find("p"))
        before = self.box("p")
        self.assertTrue(desk.begin_move_size())
        sx, sy = desk.STEP
        self.send("RIGHT", "DOWN", "SHIFT_RIGHT")
        self.assertEqual(self.box("p"), (before[0] + sx, before[1] + sy, before[2] + sx,
                                         before[3]))
        self.assertEqual(self.plain.got, [])
        self.send("ENTER")
        self.assertIsNone(desk.move_size)
        self.assertEqual(self.plain.got, [])

    def test_it_takes_a_given_window_and_raises_it(self):
        desk = self.desk
        self.assertTrue(desk.begin_move_size(desk.find("p")))
        self.assertEqual(desk.active().key, "p")
        self.assertIs(desk.move_size, desk.find("p"))
        self.assertTrue(desk.end_move_size())
        self.assertFalse(desk.end_move_size())

    def test_not_for_a_maximised_window_or_an_empty_desk(self):
        desk = self.desk
        desk.toggle_max(desk.find("t"))
        self.assertFalse(desk.begin_move_size())
        self.assertFalse(self.app.run_action("window.move_size"))
        self.assertIsNone(desk.move_size)
        desk.toggle_max(desk.find("t"))
        for win in list(desk.wins):
            desk.close(win)
        self.assertFalse(desk.begin_move_size())

    def test_a_window_that_cannot_be_resized_is_only_moved(self):
        desk = self.desk
        desk.find("t").resizable = False
        x, y, w, h = self.box()
        desk.begin_move_size()
        self.send("SHIFT_RIGHT", "SHIFT_DOWN", "LEFT")
        self.assertEqual(self.box(), (x - desk.STEP[0], y, w, h))
        self.assertIsNotNone(desk.move_size)

    def test_the_mode_ends_with_its_window(self):
        desk = self.desk
        desk.begin_move_size()
        desk.lift(desk.find("p"))                               # another window on top
        self.assertIsNone(desk.move_size)
        before = self.box("p")
        self.send("RIGHT")                                      # an arrow the child declines
        self.assertEqual(self.plain.got, ["RIGHT"])
        self.assertEqual(self.box("p"), (before[0] + desk.STEP[0],) + before[1:])   # as before
        desk.lift(desk.find("t"))
        desk.begin_move_size()
        desk.remove(desk.find("t"))
        self.assertIsNone(desk.move_size)
        self.assertIsNone(desk._placing)
        desk.begin_move_size()
        desk.close(desk.find("p"))
        self.assertIsNone(desk._placing)

    def test_a_dialog_gets_the_keys_not_the_mode(self):
        desk, app = self.desk, self.app
        desk.begin_move_size()
        before = self.box()
        app.overlay = lambda scr: None
        try:
            self.assertEqual(desk.capture(app, "LEFT"), "LEFT")
        finally:
            app.overlay = None
        self.assertEqual(self.box(), before)

    def test_a_dialog_that_opens_ends_the_mode_and_the_window_stays(self):
        desk, app = self.desk, self.app
        desk.begin_move_size()
        self.send("LEFT")
        moved = self.box()
        app.overlay = lambda scr: None
        try:
            draw(app)
        finally:
            app.overlay = None
        self.assertIsNone(desk._placing)
        self.assertEqual(desk.mode_hint, "")
        self.assertEqual(self.box(), moved)

    def test_the_mode_ends_when_the_desk_loses_the_focus(self):
        desk, app = self.desk, self.app
        other = app.add(TextInput(0, 0, 10))
        desk.begin_move_size()
        self.send("LEFT")
        moved = self.box()
        app._focus_widget(other)
        self.scr = draw(app)
        self.assertIsNone(desk._placing)
        self.assertEqual(self.box(), moved)                     # the place is kept
        app._focus_widget(desk)
        self.send("LEFT")                                       # the child's key again
        self.assertEqual(self.keys.got, ["LEFT"])
        self.assertEqual(self.box(), moved)

    def test_escape_is_the_modes_whatever_the_app_does_with_it(self):
        """No capture of the desk, an ``on_escape`` that takes Escape, and
        a capture of the app's own that swallows it."""
        desk, app = self.desk, self.app
        escaped = []
        app.on_escape = lambda a: escaped.append("on_escape") or True
        for capture in (None, lambda a, key: None if key == "ESCAPE" else key):
            app.key_capture = capture
            before = self.box()
            self.assertTrue(desk.begin_move_size())
            self.send("LEFT", "SHIFT_DOWN")
            self.assertNotEqual(self.box(), before)
            self.send("ESCAPE")
            self.assertIsNone(desk.move_size)
            self.assertEqual(self.box(), before)
            self.assertEqual(escaped, [])
            self.assertEqual(self.keys.got, [])
        app.key_capture = None
        self.send("ESCAPE")                                     # no mode: the app's again
        self.assertEqual(escaped, ["on_escape"])

    def test_enter_ends_the_mode_before_the_apps_own_keys(self):
        desk, app = self.desk, self.app
        app.key_capture = lambda a, key: None                   # takes every key
        desk.begin_move_size()
        self.send("RIGHT", "ENTER")
        self.assertIsNone(desk.move_size)
        self.assertEqual(self.keys.got, [])

    def test_mode_key_and_mode_hint(self):
        desk, app = self.desk, self.app
        self.assertEqual(desk.mode_hint, "")
        self.assertFalse(desk.mode_key("LEFT", app))            # no mode: not the mode's key
        desk.begin_move_size()
        self.assertEqual(desk.mode_hint, i18n.t("desk.move_size.hint"))
        self.assertTrue(desk.mode_key("LEFT", app))
        self.assertFalse(desk.mode_key("x", app))               # ends the mode, goes on
        self.assertEqual(desk.mode_hint, "")

    def test_the_hint_is_in_the_key_bar_of_an_app_that_has_one(self):
        class BarApp(App):
            chrome = "hotkeys"

        cols = 140
        app = BarApp(cols=cols, rows=ROWS)
        app.intro = None
        app.hotkeys = [("F3", "View")]
        app.hotkeys_status = "3 jobs"
        desk = Desk([Window("t", "Term", Keys(), (0.5, 0.5, 40, 12), raw=True)])
        desk.x, desk.y, desk.w, desk.h = 0, 1, cols, ROWS - 2
        app.add(desk)
        app._focus_widget(desk)
        bar = lambda: row_text(draw(app), ROWS - 1).rstrip()     # noqa: E731
        self.assertTrue(bar().endswith("  3 jobs"))
        desk.begin_move_size()
        self.assertTrue(bar().endswith("  " + i18n.t("desk.move_size.hint")), bar())
        self.assertTrue(bar().startswith(" F3 View"))
        app._dispatch("ENTER")
        self.assertTrue(bar().endswith("  3 jobs"))

    def test_a_window_that_was_never_laid_out(self):
        """It gets its first place when the mode is asked for; a desk
        without room has no place to give, and no mode."""
        desk = Desk([Window("t", "Term", Keys(), (0.5, 0.5, 40, 12))])
        desk.w = desk.h = 0
        self.assertIsNone(desk.find("t").x)
        self.assertFalse(desk.begin_move_size())
        self.assertFalse(desk.begin_move_size(desk.find("t")))
        self.assertIsNone(desk.move_size)
        self.assertIsNone(desk._placing)
        self.assertFalse(desk.mode_key("LEFT", None))
        desk.x, desk.y, desk.w, desk.h = 0, 1, COLS, ROWS - 2
        self.assertTrue(desk.begin_move_size())
        win = desk.find("t")
        self.assertNotIn(None, (win.x, win.y, win.w, win.h))
        self.assertEqual(desk._placing, (win, win.x, win.y, win.w, win.h))
        self.assertTrue(desk.mode_key("LEFT", None))


# ---------------------------------------------------------------------------
# the capture of a raw window's child
# ---------------------------------------------------------------------------
class ChildCapture(Base):
    """``Desk.capture`` asks the child's own ``capture`` before its keys."""

    def setUp(self):
        class Capturing(Keys):
            kind = "deskhostcapturing"
            captured = ()

            def capture(self, app, key):
                self.captured = self.captured + (key,)
                return {"a": None, "b": "c", "e": "f"}.get(key, key)

        self.child = Capturing(takes=("c", "d"))
        self.build([Window("t", "Term", self.child, (0.0, 0.0, 40, 12), raw=True)])
        self.app.key_capture = self.desk.capture

    def test_a_key_the_capture_takes_never_reaches_on_key(self):
        self.assertIsNone(self.desk.capture(self.app, "a"))
        self.assertEqual(self.child.captured, ("a",))
        self.assertEqual(self.child.got, [])

    def test_the_key_the_capture_gives_back_is_the_one_that_goes_on(self):
        desk, app, child = self.desk, self.app, self.child
        self.assertIsNone(desk.capture(app, "b"))               # "c" now, which the child takes
        self.assertEqual(child.got, ["c"])
        self.assertIsNone(desk.capture(app, "d"))               # as it was
        self.assertEqual(child.got, ["c", "d"])
        self.assertEqual(desk.capture(app, "e"), "f")           # declined: "f" goes to the app
        self.assertEqual(child.got, ["c", "d", "f"])
        self.assertEqual(child.captured, ("b", "d", "e"))

    def test_through_the_app(self):
        seen = []
        self.app.on_escape = lambda a: seen.append("escape") or True
        self.send("a", "b", "ESCAPE")
        self.assertEqual(self.child.captured, ("a", "b", "ESCAPE"))
        self.assertEqual(self.child.got, ["c", "ESCAPE"])
        self.assertEqual(seen, ["escape"])

    def test_not_asked_for_a_pass_key_or_a_window_that_is_not_raw(self):
        desk, app, child = self.desk, self.app, self.child
        desk.pass_keys = ("F10",)
        self.assertEqual(desk.capture(app, "F10"), "F10")
        desk.find("t").raw = False
        self.assertEqual(desk.capture(app, "a"), "a")
        self.assertEqual(child.captured, ())


class DefaultKeysUnchanged(Base):
    """What the keys of a window that is not raw did before, they do now."""

    def setUp(self):
        self.child = Keys(takes=("x",))
        self.build([Window("o", "Other", Keys(), (0.0, 0.0, 30, 8)),
                    Window("p", "Plain", self.child, (0.5, 0.5, 40, 12))])

    def test_the_declared_keys(self):
        acts = actions.class_actions(Desk)
        keys = {a.id: a.keys for a in acts.values() if a.keys}
        self.assertEqual(keys, {
            "window.cycle": ("F6",), "window.cycle_back": ("SHIFT_F6",),
            "window.close": ("F8",), "window.maximise": ("F9",),
            "window.move_left": ("CTRL_LEFT",), "window.move_right": ("CTRL_RIGHT",),
            "window.move_up": ("CTRL_UP",), "window.move_down": ("CTRL_DOWN",),
            "window.resize_left": ("SHIFT_LEFT",), "window.resize_right": ("SHIFT_RIGHT",),
            "window.resize_up": ("SHIFT_UP",), "window.resize_down": ("SHIFT_DOWN",)})

    def test_arrows_enter_and_escape_without_the_mode(self):
        desk = self.desk
        p = desk.find("p")
        box = (p.x, p.y, p.w, p.h)
        self.send("ENTER", "ESCAPE", "x")
        self.assertEqual(self.child.got, ["ENTER", "ESCAPE", "x"])
        self.assertEqual((p.x, p.y, p.w, p.h), box)
        self.send("LEFT")                                       # declined: moves the window
        self.assertEqual((p.x, p.y), (box[0] - desk.STEP[0], box[1]))
        self.send("SHIFT_RIGHT")
        self.assertEqual(p.w, box[2] + desk.STEP[0])
        self.send("F6")
        self.assertEqual(desk.active().key, "o")
        self.send("2")
        self.assertEqual(desk.active().key, "p")


# ---------------------------------------------------------------------------
# the title marker
# ---------------------------------------------------------------------------
class Badge(Base):
    def title(self, key, n):
        x, y, _w, _h = self.desk.rect(self.desk.find(key))
        return row_text(self.scr, y, x, n)

    def test_a_marker_in_front_of_the_title(self):
        self.build([Window("a", "Alpha", Label(0, 0, "a"), (0.0, 0.0, 40, 8)),
                    Window("b", "Beta", Label(0, 0, "b"), (1.0, 0.0, 40, 8), frame="box"),
                    Window("r", "Rule", Label(0, 0, "r"), (0.0, 1.0, 40, 8), frame="rule")])
        desk = self.desk
        self.assertEqual(self.title("a", 8), " □ Alpha")
        self.assertEqual(desk.find("a").badge, "")
        self.assertEqual(desk.find("a").badge_text(), "")
        desk.find("a").badge = "▶"
        desk.find("b").badge = lambda win: "[%s]" % win.key
        desk.find("r").badge = None
        self.scr = draw(self.app)
        self.assertEqual(self.title("a", 10), " □ ▶ Alpha")
        self.assertEqual(self.title("b", 12)[2:], " [b] Beta ")
        self.assertIn(" Rule ", self.title("r", 12))
        self.assertNotIn("None", self.title("r", 40))
        bar = row_text(self.scr, desk.y + desk.h - 1)
        self.assertIn(" 1 Alpha ", bar)                         # the taskbar: the title alone
        self.assertNotIn("▶", bar)
        desk.find("a").badge = ""
        self.scr = draw(self.app)
        self.assertEqual(self.title("a", 8), " □ Alpha")

    def test_the_constructor_takes_it_and_a_long_one_is_cut_with_the_title(self):
        win = Window("a", "Alpha", Label(0, 0, "a"), (0.0, 0.0, 16, 6), badge="target")
        self.assertEqual(win.badge_text(), "target")
        self.build([win])
        x, y, w, _h = self.desk.rect(win)
        row = row_text(self.scr, y, x, w)
        self.assertTrue(row.startswith(" ■ targ"), row)
        self.assertEqual(len(row), w)
        self.assertIn("×", row)                                 # the buttons are kept

    def test_a_frameless_window_shows_none(self):
        win = Window("a", "Alpha", Label(0, 0, "child"), (0.0, 0.0, 30, 6), frame="none",
                     badge="MARK")
        self.build([win])
        x, y, w, h = self.desk.rect(win)
        text = "".join(row_text(self.scr, yy, x, w) for yy in range(y, y + h))
        self.assertNotIn("MARK", text)

    def test_the_spec_is_as_it_was(self):
        desk = Desk([Window("a", "A", Label(0, 0, "a"), badge="x")])
        self.assertNotIn("badge", desk.to_spec()["wins"][0])


class Clock:
    """``time.monotonic`` for the app and the desk, moved by the test alone."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class RunLoop(unittest.TestCase):
    """The taskbar hold through ``app.run()``: no event arrives while the
    pointer rests, the app's timer asks. The clock is the test's: it moves
    0.11 s with every pass of the loop."""

    def test_a_resting_drag_raises_the_window_after_the_hold(self):
        app = App(cols=COLS, rows=ROWS)
        app.intro = None
        a = FileList(0, 0, 10, 5, source=src())
        a.drag_payload = lambda names, app: {"names": names}
        desk = Desk([Window("b", "Beta", Label(0, 0, "b"), (1.0, 0.0, 0.45, 0.7)),
                     Window("a", "Alpha", a, (0.0, 0.0, 0.45, 0.7))])
        desk.x, desk.y, desk.w, desk.h = 0, 1, COLS, ROWS - 2
        app.add(desk)
        clock = desk.clock = Clock()
        self.assertEqual(desk.TASK_HOLD, 0.5)
        scr = draw(app)
        y = next(yy for yy in range(a.y, a.y + a.h) if "f03.txt" in row_text(scr, yy, a.x, a.w))
        x = a.x + 3
        bx = next(x0 for x0, _x1, win in desk._tasks if win.key == "b") + 1
        bar = desk.y + desk.h - 1
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y, 0))
        app._last_click = None
        top = []                        # (seconds on the entry, the top window) per pass

        def tick():
            clock.now += 0.11
            top.append((round(clock.now - 1000.0, 2), desk.active().key, app.drag is not None))

        app.on_tick = tick
        h = Harness(app, size=(COLS, ROWS))
        with mock.patch("console_ui.app.time.monotonic", clock):
            h.run([[("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + 2, y, 0),
                    ("MOUSE_DRAG", bx, bar, 0)]] + [[]] * 9, max_ticks=1)
        self.assertTrue(all(on for _t, _k, on in top[1:-1]), top)
        early = [k for t, k, _on in top if t <= 0.5]
        late = [k for t, k, _on in top if t >= 0.9]
        self.assertTrue(early and late, top)
        self.assertEqual(set(early), {"a"}, top)                # not before the hold is over
        self.assertEqual(set(late), {"b"}, top)
        self.assertIsNone(app.drag)                             # run() ended, and the drag with it
        self.assertEqual([hh for _d, _s, hh in app._timers if not hh.cancelled], [])


if __name__ == "__main__":
    unittest.main()
