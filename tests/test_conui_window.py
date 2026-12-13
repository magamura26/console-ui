"""Overlapping windows: ``Window`` and ``Desk`` of
``console_ui.widgets_window``.

A click raises, a title drag moves, a corner drag resizes, the glyphs close
and maximise, keys reach the child of the top window, an upper window covers
a lower one, the geometry is remembered, nothing leaves the desk when it
shrinks, and the ``window.*`` actions can be rebound. Headless: nothing
reaches a terminal."""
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

from console_ui import actions  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import SHADE_MARK  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import REGISTRY, Label, ListBox, Widget  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402
from console_ui.widgets_window import Desk, Window  # noqa: E402

COLS, ROWS = 100, 30
POSIX = os.name == "posix" and sys.platform != "win32"


class Filler(Widget):
    """A child that paints its whole rectangle with one letter."""
    kind = "wfiller"

    def __init__(self, ch="#"):
        super().__init__(0, 0, 10, 4)
        self.ch = ch

    def draw(self, scr, t, app, focused):
        scr.fill(self.x, self.y, self.w, self.h, self.ch, "text", "winBg", 0)


class Eater(Widget):
    """A child that takes a few keys and leaves the rest."""
    kind = "weater"

    def __init__(self):
        super().__init__(0, 0, 10, 4)
        self.got = []

    def on_key(self, key, app):
        self.got.append(key)
        return key in ("x", "F9", "CTRL_LEFT")


def make_windows():
    return [
        Window("a", "Alpha", ListBox(0, 0, ["one", "two", "three", "four"]),
               (0.0, 0.0, 0.4, 0.5)),
        Window("b", "Beta", Eater(), (1.0, 0.0, 0.4, 0.5)),
        Window("c", "Gamma", Filler("c"), (0.0, 1.0, 0.4, 0.4)),
        Window("d", "Delta", Filler("d"), (1.0, 1.0, 30, 8), min_size=(20, 6)),
    ]


class Base(unittest.TestCase):
    memory = None
    taskbar = True

    def setUp(self):
        self.app = App(cols=COLS, rows=ROWS)
        self.app.intro = None
        self.wins = make_windows()
        self.desk = Desk(self.wins, memory=self.memory, taskbar=self.taskbar)
        self.desk.x, self.desk.y, self.desk.w, self.desk.h = 0, 1, COLS, ROWS - 2
        self.app.add(self.desk)
        self.h = Harness(self.app, size=(COLS, ROWS))
        self.frame = self.h.frame()

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        self.frame = self.h.frame()
        return self.frame

    def win(self, key):
        return self.desk.find(key)

    def rect(self, key):
        return self.desk.rect(self.win(key))

    def press(self, x, y):
        return self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0))


class WindowTests(Base):
    def test_registered_and_spec_round_trip(self):
        self.assertIs(REGISTRY["desk"], Desk)
        wins = [Window(k, k.upper(), Label(0, 0, k), (0.0, 0.0, 10, 4), (8, 4), closable=False)
                for k in "abc"]
        wins.append(Window("d", "D", Label(0, 0, "d"), (1.0, 1.0, 30, 8), min_size=(20, 6)))
        spec = Desk(wins, taskbar=False).to_spec()
        self.assertEqual([w["key"] for w in spec["wins"]], ["a", "b", "c", "d"])
        self.assertEqual(spec["wins"][3]["min_size"], [20, 6])
        self.assertFalse(spec["taskbar"])
        self.assertFalse(spec["wins"][0]["closable"])
        self.assertNotIn("memory", spec)
        back = Widget.from_spec(spec)
        self.assertIsInstance(back, Desk)
        self.assertEqual([w.key for w in back.wins], ["a", "b", "c", "d"])
        self.assertEqual(back.find("d").spot, (1.0, 1.0, 30, 8))
        self.assertEqual(back.to_spec(), spec)

    def test_windows_lie_inside_the_desk_and_children_inside_the_windows(self):
        desk = self.desk
        self.assertEqual(len(desk.children()), 4)
        self.assertIs(self.app.focused(), desk)             # the one focus stop
        wx, wy, ww, wh = desk.work()
        self.assertEqual((wx, wy, ww, wh), (0, 1, COLS, ROWS - 3))      # one row of taskbar
        for win in desk.wins:
            x, y, w, h = desk.rect(win)
            self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww and y + h <= wy + wh, win)
            self.assertEqual((win.child.x, win.child.y, win.child.w, win.child.h),
                             (x + 1, y + 1, w - 2, h - 2))
            self.assertFalse(win.child.focusable)

    def test_a_click_on_a_lower_window_raises_it(self):
        self.assertEqual(self.desk.active().key, "d")
        x, y, w, h = self.rect("a")
        self.assertEqual(self.frame.cell(x + 3, y)[2], "winBg2")        # a quiet title bar
        frame = self.press(x + 2, y + 2)
        self.assertEqual(self.desk.active().key, "a")
        self.assertEqual([w.key for w in self.desk.wins], ["b", "c", "d", "a"])
        self.assertEqual(frame.cell(x + 3, y)[2], "accent")             # the active one
        self.assertEqual(self.rect("a"), (x, y, w, h))                  # and it did not move

    def test_a_title_drag_moves_the_window(self):
        x, y, w, h = self.rect("c")
        self.send(("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", x + 10, y - 3, 0),
                  ("MOUSE_UP", x + 10, y - 3, 0))
        self.assertEqual(self.rect("c"), (x + 6, y - 3, w, h))
        self.assertEqual(self.desk.active().key, "c")
        x, y, w, h = self.rect("c")
        self.send(("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", -40, -40, 0),
                  ("MOUSE_UP", -40, -40, 0))                   # far off: stops at the edge
        wx, wy, _ww, _wh = self.desk.work()
        self.assertEqual(self.rect("c"), (wx, wy, w, h))

    def test_a_corner_drag_resizes_down_to_the_minimum(self):
        self.desk.lift(self.win("a"))
        x, y, w, h = self.rect("a")
        cx, cy = x + w - 1, y + h - 1
        self.send(("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", cx + 5, cy + 2, 0),
                  ("MOUSE_UP", cx + 5, cy + 2, 0))
        self.assertEqual(self.rect("a"), (x, y, w + 5, h + 2))
        a = self.win("a")
        self.assertEqual((a.child.w, a.child.h), (w + 3, h))
        cx, cy = cx + 5, cy + 2
        self.send(("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", x, y, 0), ("MOUSE_UP", x, y, 0))
        self.assertEqual(self.rect("a"), (x, y, a.min_w, a.min_h))

    def test_a_corner_drag_stops_at_the_desk_edge(self):
        self.desk.lift(self.win("d"))
        x, y, w, h = self.rect("d")
        self.send(("MOUSE_DOWN", x + w - 1, y + h - 1, 0), ("MOUSE_DRAG", 500, 500, 0),
                  ("MOUSE_UP", 500, 500, 0))
        wx, wy, ww, wh = self.desk.work()
        nx, ny, nw, nh = self.rect("d")
        self.assertEqual((nx + nw, ny + nh), (wx + ww, wy + wh))

    def test_the_maximise_glyph_maximises_and_restores(self):
        x, y, w, h = self.rect("d")
        self.press(x + w - 6, y)
        self.assertEqual(self.rect("d"), self.desk.work())
        self.assertTrue(self.win("d").maxed)
        wx, wy, ww, wh = self.desk.work()
        self.press(wx + ww - 6, wy)
        self.assertEqual(self.rect("d"), (x, y, w, h))

    def test_the_close_glyph_hides_and_the_taskbar_reopens(self):
        desk = self.desk
        x, y, w, h = self.rect("d")
        frame = self.press(x + w - 3, y)
        d = self.win("d")
        self.assertFalse(d.open)
        self.assertNotIn(d.child, desk.children())
        self.assertIsNone(frame.find("■ Delta"))
        self.assertEqual(desk.active().key, "c")
        bar = desk.y + desk.h - 1
        at = frame.row(bar).find("Delta")
        self.assertGreater(at, 0)
        frame = self.press(at, bar)
        self.assertTrue(d.open)
        self.assertIs(desk.active(), d)
        self.assertIsNotNone(frame.find("■ Delta"))
        self.send("4")                      # the active one: the list hides it
        self.assertFalse(d.open)
        self.send("4")
        self.assertIs(desk.active(), d)
        self.send("1")                      # another one: raised
        self.assertEqual(desk.active().key, "a")

    def test_a_hidden_entry_shows_the_mark_in_place_of_its_whole_number(self):
        wins = [Window("w%d" % k, "W%d" % k, Filler(), (0.0, 0.0, 10, 4)) for k in range(1, 12)]
        desk = Desk(wins)
        desk.x, desk.y, desk.w, desk.h = 0, 1, COLS, ROWS - 2
        self.app.widgets = [desk]
        self.app.invalidate()
        for k in (2, 10, 11):
            desk.close(desk.find("w%d" % k))
        bar = self.h.frame().row(desk.y + desk.h - 1)
        for k in (1, 3, 9):
            self.assertIn(" %d W%d " % (k, k), bar)
        for k in (2, 10, 11):
            self.assertIn(" · W%d " % k, bar)
        self.assertNotIn("·0", bar)
        self.assertNotIn("·1", bar)
        self.assertEqual([w.title for _x0, _x1, w in desk._tasks],
                         ["W%d" % k for k in range(1, 12)])

    def test_a_click_goes_on_to_the_child_with_its_own_coordinates(self):
        lst = self.win("a").child
        self.desk.lift(self.win("a"))
        self.frame = self.h.frame()
        self.press(lst.x + 2, lst.y + 3)        # the frame takes the first row
        self.assertEqual(lst.sel, 2)

    def test_not_closable_and_not_resizable(self):
        win = Window("z", "Fixed", Filler(), (0.5, 0.5, 20, 6), closable=False, resizable=False)
        desk = Desk([win])
        desk.x, desk.y, desk.w, desk.h = 0, 0, 60, 20
        self.app.widgets = [desk]
        self.app.invalidate()
        self.frame = self.h.frame()
        x, y, w, h = desk.rect(win)
        self.assertNotIn("×", self.frame.row(y))
        self.assertNotIn("□", self.frame.row(y)[x + 5:x + w])
        self.assertNotEqual(self.frame.cell(x + w - 1, y + h - 1)[0], "◢")
        before = desk.rect(win)
        for key in ("F8", "F9", "SHIFT_RIGHT", "SHIFT_DOWN"):
            self.app._dispatch(key)
        self.assertEqual(desk.rect(win), before)
        self.assertTrue(win.open and not win.maxed)
        desk.task(win)                      # the taskbar does not hide it either
        self.assertTrue(win.open)
        cx, cy = x + w - 1, y + h - 1       # a corner press is a child click, not a resize
        desk.on_click(self.app, cx - desk.x, cy - desk.y)
        desk.on_drag(self.app, cx + 5, cy + 5)
        self.assertEqual(desk.rect(win), before)

    def test_no_taskbar(self):
        desk = Desk(make_windows(), taskbar=False)
        desk.x, desk.y, desk.w, desk.h = 0, 0, 80, 20
        self.assertEqual(desk.bar_rows(), 0)
        self.assertEqual(desk.work(), (0, 0, 80, 20))
        self.assertTrue(desk.on_key("2", self.app) is False)    # the digit is not a task key


class KeyTests(Base):
    def test_keys_reach_the_child_of_the_top_window(self):
        lst = self.win("a").child
        self.desk.lift(self.win("a"))
        before = self.rect("a")
        self.send("DOWN", "DOWN")
        self.assertEqual(lst.sel, 2)
        self.assertEqual(self.rect("a"), before)
        eater = self.win("b").child
        self.desk.lift(self.win("b"))
        self.send("x", "y")
        self.assertEqual(eater.got, ["x", "y"])
        self.assertIs(self.app.focused(), self.desk)        # the focus stayed

    def test_an_arrow_the_child_declines_moves_the_window(self):
        self.desk.lift(self.win("c"))
        x, y, w, h = self.rect("c")
        self.send("RIGHT")
        self.assertEqual(self.rect("c"), (x + self.desk.STEP[0], y, w, h))

    def test_window_keys_win_over_the_child_and_the_digits_press_the_taskbar(self):
        eater = self.win("b").child
        self.desk.lift(self.win("b"))
        self.send("F9")                     # the child would take it: the desk gets it first
        self.assertTrue(self.win("b").maxed)
        self.assertEqual(eater.got, [])
        self.send("F9", "3")
        self.assertEqual(self.desk.active().key, "c")

    def test_keys_move_resize_cycle_and_hide(self):
        desk = self.desk
        self.send("F6")
        self.assertEqual(desk.active().key, "a")            # the bottom one came up
        self.send("SHIFT_F6")
        self.assertEqual(desk.active().key, "d")
        x, y, w, h = self.rect("d")
        self.send("CTRL_LEFT", "CTRL_UP", "SHIFT_RIGHT", "SHIFT_DOWN")
        nx, ny, nw, nh = self.rect("d")
        self.assertEqual((nx, ny), (x - 2, y - 1))
        self.assertEqual((nw, nh), (w + 2, h + 1))
        self.send("F9")
        self.assertEqual(self.rect("d"), desk.work())
        self.send("F9")
        self.assertEqual(self.rect("d"), (nx, ny, nw, nh))
        self.send("F8")
        self.assertFalse(self.win("d").open)
        self.assertEqual(desk.active().key, "c")

    def test_the_resize_keys_stop_at_the_minimum(self):
        for _ in range(30):
            self.app._dispatch("SHIFT_LEFT")
            self.app._dispatch("SHIFT_UP")
        d = self.desk.active()
        self.assertEqual(self.rect(d.key)[2:], (d.min_w, d.min_h))

    def test_no_open_window_leaves_the_keys_alone(self):
        for win in self.wins:
            self.desk.close(win)
        self.assertIsNone(self.desk.active())
        for key in ("F8", "F9", "CTRL_LEFT", "SHIFT_UP", "x"):
            self.assertFalse(self.desk.on_key(key, self.app))

    def test_the_actions_are_declared_with_labels(self):
        acts = actions.class_actions(Desk)
        self.assertEqual(sorted(a for a in acts if a.startswith("window.")),
                         sorted(acts))
        for want in ("cycle", "cycle_back", "close", "maximise", "move_left", "move_right",
                     "move_up", "move_down", "resize_left", "resize_right", "resize_up",
                     "resize_down"):
            self.assertIn("window." + want, acts)
            self.assertEqual(acts["window." + want].label, "@act.window." + want)
        self.assertEqual(acts["window.close"].keys, ("F8",))

    def test_a_window_action_can_be_rebound(self):
        self.app.keymap.bind("window.close", "CTRL_W", kind="Desk")
        self.app.keymap.bind("window.cycle", "F2", kind="Desk")
        self.send("F8")
        self.assertTrue(self.win("d").open)                 # the old key does nothing now
        self.send("CTRL_W")
        self.assertFalse(self.win("d").open)
        self.send("F6")
        self.assertEqual(self.desk.active().key, "c")
        self.send("F2")
        self.assertEqual(self.desk.active().key, "a")

    def test_a_window_action_can_be_unbound(self):
        self.app.keymap.unbind("window.maximise")
        self.send("F9")
        self.assertFalse(self.win("d").maxed)

    def test_actions_run_without_a_keymap(self):
        self.desk.on_key("F9", None)
        self.assertTrue(self.win("d").maxed)


class OverlapTests(Base):
    def test_an_upper_window_hides_what_is_under_it(self):
        desk = self.desk
        c, d = self.win("c"), self.win("d")
        desk.lift(d)
        d.x, d.y = c.x + 2, c.y + 1                         # onto the lower window
        frame = self.h.frame()
        x, y, w, h = desk.rect(d)
        for yy in range(y + 1, y + h - 1):
            for xx in range(x + 1, x + w - 1):
                self.assertEqual(frame.cell(xx, yy)[0], "d", (xx, yy))
        # the lower one still shows beside it
        cx, cy, cw, ch = desk.rect(c)
        self.assertEqual(frame.cell(cx + 1, cy + 1)[0], "c")
        # and the shadow of the upper window darkens the lower one
        fg, bg = frame.cell(x + w, y + 2)[1:3]
        self.assertTrue(str(fg).startswith(SHADE_MARK) and str(bg).startswith(SHADE_MARK),
                        (fg, bg))

    def test_a_child_never_paints_outside_its_window(self):
        desk = self.desk
        c = self.win("c")
        desk.lift(c)
        frame = self.h.frame()
        x, y, w, h = desk.rect(c)
        for yy in range(desk.y, desk.y + desk.h):
            for xx in range(desk.x, desk.x + desk.w):
                if frame.cell(xx, yy)[0] == "c" and not (x < xx < x + w - 1 and y < yy < y + h - 1):
                    self.fail("'c' outside its window at %d,%d" % (xx, yy))

    def test_windows_stay_inside_when_the_desk_shrinks(self):
        desk = self.desk
        before = {w.key: desk.rect(w) for w in desk.wins}
        for size in ((70, 22), (44, 14), (30, 9)):
            desk.w, desk.h = size[0], size[1]
            self.frame = self.h.frame()                     # a draw lays out
            wx, wy, ww, wh = desk.work()
            for win in desk.wins:
                x, y, w, h = desk.rect(win)
                self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww
                                and y + h <= wy + wh, (size, win, (x, y, w, h)))
                self.assertEqual((win.child.x, win.child.w), (x + 1, max(0, w - 2)))
        desk.w, desk.h = COLS, ROWS - 2                     # and a larger one gives it back
        self.frame = self.h.frame()
        self.assertEqual({w.key: desk.rect(w) for w in desk.wins}, before)

    def test_a_resize_key_is_clamped_to_the_work_area(self):
        desk = self.desk
        d = self.win("d")
        for _ in range(60):
            self.app._dispatch("SHIFT_RIGHT")
            self.app._dispatch("SHIFT_DOWN")
        wx, wy, ww, wh = desk.work()
        x, y, w, h = desk.rect(d)
        self.assertEqual((x + w, y + h), (wx + ww, wy + wh))
        for _ in range(60):
            self.app._dispatch("CTRL_LEFT")
            self.app._dispatch("CTRL_UP")
        self.assertEqual(desk.rect(d)[:2], (wx, wy))


class MemoryTests(unittest.TestCase):
    def build(self, memory):
        desk = Desk(make_windows(), memory=memory)
        desk.x, desk.y, desk.w, desk.h = 0, 1, COLS, ROWS - 2
        desk.layout()
        return desk

    def test_geometry_z_order_and_openness_survive_a_rebuild(self):
        mem = {}
        desk = self.build(mem)
        a = desk.find("a")
        x, y, w, h = desk.rect(a)
        desk.lift(a)
        desk.move(a, 4, 2)
        desk.resize(a, 3, 1)
        desk.close(desk.find("c"))
        desk.toggle_max(desk.find("b"))
        self.assertEqual(mem["z"][-1], "a")
        again = self.build(mem)
        self.assertIsNot(again, desk)
        self.assertEqual(again.rect(again.find("a")), desk.rect(a))
        self.assertEqual(again.rect(again.find("a")), (x + 4, y + 2, w + 3, h + 1))
        self.assertEqual(again.active().key, "a")
        self.assertEqual([w.key for w in again.wins], mem["z"])
        self.assertFalse(again.find("c").open)
        self.assertTrue(again.find("b").maxed)

    def test_without_memory_a_desk_keeps_its_own(self):
        desk = self.build(None)
        desk.lift(desk.find("a"))
        self.assertEqual(desk.memory["z"][-1], "a")


class Sink(object):
    """What a ``TerminalView`` hands on: every event, taken or not."""

    def __init__(self, take=True):
        self.got = []
        self.take = take

    def __call__(self, ev):
        self.got.append(ev)
        return self.take


class RawBase(Base):
    """The four windows of ``Base`` and a raw one on top holding a
    ``TerminalView`` whose sink records what it is given."""

    def setUp(self):
        super().setUp()
        self.sink = Sink()
        self.view = TerminalView(0, 0, 10, 4, sink=self.sink)
        self.term = Window("t", "Term", self.view, (0.5, 0.5, 40, 12), raw=True)
        self.desk.add(self.term)
        self.frame = self.h.frame()

    def inside(self, key):
        """An absolute cell in the middle of the child of window ``key``."""
        child = self.win(key).child
        return child.x + child.w // 2, child.y + child.h // 2


class RawKeyTests(RawBase):
    def test_a_raw_window_takes_every_key(self):
        keys = ["1", "2", "F6", "SHIFT_F6", "F8", "F9", "CTRL_LEFT", "SHIFT_DOWN", "LEFT", "x"]
        before = self.rect("t")
        self.send(*keys)
        self.assertEqual(self.sink.got, keys)
        self.assertIs(self.desk.active(), self.term)        # no taskbar digit, no cycle
        self.assertEqual(self.rect("t"), before)            # no move, resize or maximise
        self.assertTrue(self.term.open)

    def test_a_key_the_raw_child_declines_does_not_move_the_window(self):
        self.sink.take = False
        before = self.rect("t")
        self.assertFalse(self.desk.on_key("RIGHT", self.app))
        self.assertEqual(self.rect("t"), before)

    def test_a_window_that_is_not_raw_keeps_the_desk_keys(self):
        self.desk.lift(self.win("b"))
        self.send("F9")
        self.assertTrue(self.win("b").maxed)
        self.send("2")                                      # its own taskbar entry: hidden
        self.assertFalse(self.win("b").open)
        self.assertEqual(self.sink.got, [])

    def test_capture_hands_the_app_keys_to_a_raw_window(self):
        desk = self.desk
        desk.pass_keys = ("F12",)
        self.app.key_capture = desk.capture
        quits = []
        self.app.quit = lambda: quits.append(1)
        self.send("TAB", "CTRL_C")
        self.assertEqual(self.sink.got, ["TAB", "CTRL_C"])
        self.assertEqual(quits, [])
        self.assertIs(self.app.focused(), desk)             # Tab moved no focus
        self.assertEqual(desk.capture(self.app, "F12"), "F12")      # kept for the app
        self.desk.lift(self.win("b"))
        self.assertEqual(desk.capture(self.app, "TAB"), "TAB")      # not raw: untouched
        self.assertEqual(self.sink.got, ["TAB", "CTRL_C"])

    def test_capture_leaves_the_keys_of_a_modal_alone(self):
        desk = self.desk
        self.app.overlay = lambda scr: None                 # a dialog or menu is up
        try:
            self.assertEqual(desk.capture(self.app, "ENTER"), "ENTER")
            self.assertEqual(desk.capture(self.app, "x"), "x")
        finally:
            self.app.overlay = None
        self.assertEqual(self.sink.got, [])
        self.assertIsNone(desk.capture(self.app, "x"))      # no overlay: the window's
        self.assertEqual(self.sink.got, ["x"])


class RawPasteTests(RawBase):
    def test_a_paste_reaches_the_raw_child_whole(self):
        self.send(("PASTE", "a\nb c"))
        self.assertEqual(self.sink.got, [("PASTE", "a\nb c")])

    def test_a_child_without_on_paste_still_gets_the_characters(self):
        self.desk.lift(self.win("b"))
        self.send(("PASTE", "hi"))
        self.assertEqual(self.win("b").child.got, ["h", "i"])


class RawWheelTests(RawBase):
    def test_the_wheel_goes_to_the_raw_window_under_the_pointer(self):
        self.desk.lift(self.win("c"))                       # the raw one is not on top
        x, y = self.inside("t")
        self.assertIs(self.desk.window_at(x, y), self.term)
        self.send(("MOUSE_WHEEL_UP", x, y), ("MOUSE_WHEEL_DOWN", x, y))
        lx, ly = x - self.view.x, y - self.view.y
        self.assertEqual(self.sink.got, [("MOUSE_WHEEL_UP", lx, ly, None),
                                         ("MOUSE_WHEEL_DOWN", lx, ly, None)])
        self.assertEqual(self.desk.active().key, "c")       # the wheel raises nothing

    def test_in_copy_mode_the_wheel_scrolls_the_view_not_the_child(self):
        self.view.copy_mode = True
        x, y = self.inside("t")
        self.send(("MOUSE_WHEEL_UP", x, y))
        self.assertEqual(self.sink.got, [])

    def test_the_wheel_elsewhere_keeps_going_to_the_active_window(self):
        lst = self.win("a").child
        self.desk.lift(self.win("a"))
        x, y = self.desk.x + self.desk.w - 1, self.desk.y + self.desk.h - 1     # the taskbar
        self.send(("MOUSE_WHEEL_DOWN", x, y))
        self.assertEqual(lst.sel, 1)
        self.assertEqual(self.sink.got, [])


class DoubleClickTests(RawBase):
    def title(self, key):
        x, y, w, h = self.rect(key)
        return x + 4, y

    def test_a_double_click_on_a_title_bar_maximises_and_types_nothing(self):
        x, y = self.title("t")
        self.press(x, y)
        self.press(x, y)
        self.assertTrue(self.term.maxed)
        self.assertEqual(self.sink.got, [])
        wx, wy, _ww, _wh = self.desk.work()
        self.press(wx + 4, wy)
        self.press(wx + 4, wy)
        self.assertFalse(self.term.maxed)
        self.assertEqual(self.sink.got, [])

    def test_a_double_click_on_a_title_bar_of_a_plain_window_maximises_it(self):
        x, y = self.title("b")
        self.press(x, y)
        self.press(x, y)
        self.assertTrue(self.win("b").maxed)
        self.assertEqual(self.win("b").child.got, [])

    def test_a_press_after_a_title_drag_is_no_double_click(self):
        x, y = self.title("t")
        self.send(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x - 3, y, 0),
                  ("MOUSE_UP", x - 3, y, 0))
        self.press(x - 3, y)
        self.assertFalse(self.term.maxed)

    def test_clicks_on_two_title_bars_maximise_nothing(self):
        self.press(*self.title("t"))
        self.press(*self.title("a"))
        self.assertFalse(self.term.maxed or self.win("a").maxed)

    def test_a_double_click_inside_a_raw_child_sends_no_enter(self):
        x, y = self.inside("t")
        self.press(x, y)
        self.press(x, y)
        kinds = [ev[0] if isinstance(ev, tuple) else ev for ev in self.sink.got]
        self.assertEqual(kinds, ["MOUSE_DOWN", "MOUSE_UP", "MOUSE_DOWN", "MOUSE_UP"])

    def test_after_a_click_a_typed_enter_is_an_enter(self):
        self.press(*self.title("t"))
        self.send("ENTER")
        self.assertEqual(self.sink.got, ["ENTER"])


class RightClickTests(RawBase):
    def test_a_right_click_over_a_child_reaches_the_child(self):
        menus = []
        self.desk.on_menu = lambda win, app: menus.append(win) or ["never"]
        x, y = self.inside("t")
        self.send(("MOUSE_DOWN", x, y, 2), ("MOUSE_UP", x, y, 2))
        self.assertEqual(self.sink.got[0], ("MOUSE_DOWN", x - self.view.x, y - self.view.y, 2))
        self.assertEqual(menus, [])
        self.assertIsNone(self.desk.context_menu(self.app, x - self.desk.x, y - self.desk.y))

    def test_on_menu_gives_the_menu_of_a_title_bar_the_taskbar_and_the_desktop(self):
        desk = self.desk
        asked = []
        desk.on_menu = lambda win, app: asked.append(win) or ["Item"]
        x, y, w, h = self.rect("t")
        self.assertEqual(desk.context_menu(self.app, x + 4 - desk.x, y - desk.y), ["Item"])
        bar = desk.y + desk.h - 1
        at = self.frame.row(bar).find("Alpha")
        self.assertEqual(desk.context_menu(self.app, at - desk.x, bar - desk.y), ["Item"])
        for win in list(desk.wins):
            desk.close(win)
        desk.context_menu(self.app, 50, 10)
        self.assertEqual(asked, [self.term, self.win("a"), None])

    def test_no_on_menu_no_menu(self):
        x, y, w, h = self.rect("t")
        self.assertIsNone(self.desk.context_menu(self.app, x + 4 - self.desk.x, y - self.desk.y))


class AddRemoveTests(RawBase):
    def test_add_puts_the_window_on_top_in_the_taskbar_and_out_of_the_focus_ring(self):
        desk = self.desk
        self.assertIs(desk.wins[-1], self.term)
        self.assertIs(desk.order[-1], self.term)
        self.assertFalse(self.view.focusable)
        self.assertIn(self.view, desk.children())
        x, y, w, h = desk.rect(self.term)
        self.assertEqual((self.view.x, self.view.y, self.view.w, self.view.h),
                         (x + 1, y + 1, w - 2, h - 2))
        self.assertIn(" 5 Term ", self.frame.row(desk.y + desk.h - 1))
        self.send("5")                                      # a raw window: the 5 is typed
        self.assertEqual(self.sink.got, ["5"])

    def test_a_key_already_on_the_desk_is_refused(self):
        with self.assertRaises(ValueError):
            self.desk.add(Window("t", "Again", Filler()))

    def test_add_recalls_the_geometry_kept_in_memory(self):
        mem = {"n": (3, 4, 30, 9, True, False)}
        desk = Desk([], memory=mem)
        desk.x, desk.y, desk.w, desk.h = 0, 0, 80, 24
        win = desk.add(Window("n", "New", Filler(), (0.5, 0.5, 20, 6)))
        self.assertEqual(desk.rect(win), (3, 4, 30, 9))
        self.assertTrue(win.open)
        self.assertEqual(mem["z"], ["n"])

    def test_remove_takes_the_window_off_everywhere(self):
        desk = self.desk
        desk.remove(self.term)
        self.assertNotIn(self.term, desk.wins)
        self.assertNotIn(self.term, desk.order)
        self.assertNotIn(self.view, desk.children())
        self.assertEqual(desk.active().key, "d")
        self.assertNotIn("t", desk.memory["z"])
        self.assertIn("t", desk.memory)                     # the geometry is kept for later
        frame = self.h.frame()
        self.assertNotIn("Term", frame.row(desk.y + desk.h - 1))
        desk.remove(self.term)                              # a second remove does nothing

    def test_remove_during_a_drag_ends_the_drag(self):
        x, y, w, h = self.rect("t")
        self.send(("MOUSE_DOWN", x + 4, y, 0))
        self.desk.remove(self.term)
        self.send(("MOUSE_DRAG", x + 10, y + 3, 0), ("MOUSE_UP", x + 10, y + 3, 0))
        self.assertNotIn(self.term, self.desk.wins)

    def test_a_stale_taskbar_entry_does_nothing(self):
        bar = self.desk.y + self.desk.h - 1
        at = self.frame.row(bar).find("Term")
        self.desk.remove(self.term)
        self.press(at, bar)                                 # no frame in between
        self.assertNotIn(self.term, self.desk.wins)


class OnCloseTests(RawBase):
    def test_on_close_runs_and_the_window_goes(self):
        closed = []
        self.desk.on_close = lambda win, app: closed.append(win)
        x, y, w, h = self.rect("t")
        self.press(x + w - 3, y)
        self.assertEqual(closed, [self.term])
        self.assertNotIn(self.term, self.desk.wins)

    def test_on_close_false_keeps_the_window(self):
        self.desk.on_close = lambda win, app: False
        x, y, w, h = self.rect("t")
        self.press(x + w - 3, y)
        self.assertIn(self.term, self.desk.wins)
        self.assertTrue(self.term.open)

    def test_the_close_key_asks_on_close_too(self):
        closed = []
        self.desk.on_close = lambda win, app: closed.append(win.key)
        self.desk.lift(self.win("b"))
        self.send("F8")
        self.assertEqual(closed, ["b"])
        self.assertIsNone(self.desk.find("b"))

    def test_the_taskbar_still_only_hides(self):
        closed = []
        self.desk.on_close = lambda win, app: closed.append(win)
        self.desk.task(self.term)
        self.assertEqual(closed, [])
        self.assertFalse(self.term.open)
        self.assertIn(self.term, self.desk.wins)


def tiled(n, cols=80, rows=24, min_size=(14, 5)):
    desk = Desk([Window(str(k), "W%d" % k, Filler(), (0.5, 0.5, 20, 6), min_size=min_size)
                 for k in range(n)])
    desk.x, desk.y, desk.w, desk.h = 0, 0, cols, rows
    desk.layout()
    return desk


class TileCascadeTests(unittest.TestCase):
    def assert_inside(self, desk):
        wx, wy, ww, wh = desk.work()
        for win in desk.wins:
            x, y, w, h = desk.rect(win)
            self.assertTrue(wx <= x and wy <= y and x + w <= wx + ww and y + h <= wy + wh,
                            (win, (x, y, w, h)))
            self.assertGreaterEqual(w, win.min_w)
            self.assertGreaterEqual(h, win.min_h)
            self.assertEqual((win.x, win.y, win.w, win.h), (x - wx, y - wy, w, h))

    def test_tile_covers_the_work_area_without_overlap(self):
        for n in (1, 2, 5, 9):
            desk = tiled(n)
            desk.toggle_max(desk.wins[0])
            self.assertTrue(desk.tile(), n)
            self.assert_inside(desk)
            self.assertFalse(any(w.maxed for w in desk.wins))
            wx, wy, ww, wh = desk.work()
            seen = set()
            for win in desk.wins:
                x, y, w, h = desk.rect(win)
                cells = {(cx, cy) for cx in range(x, x + w) for cy in range(y, y + h)}
                self.assertFalse(seen & cells, (n, win))
                seen |= cells
            self.assertEqual(len(seen), ww * wh, n)

    def test_tile_puts_two_side_by_side_and_keeps_the_taskbar_order_and_z(self):
        desk = tiled(2)
        z = list(desk.wins)
        desk.tile()
        self.assertEqual(desk.rect(desk.order[0]), (0, 0, 40, 23))
        self.assertEqual(desk.rect(desk.order[1]), (40, 0, 40, 23))
        self.assertEqual(desk.wins, z)

    def test_tile_leaves_hidden_windows_alone(self):
        desk = tiled(3)
        gone = desk.wins[0]
        desk.close(gone)
        before = (gone.x, gone.y, gone.w, gone.h)
        desk.tile()
        self.assertEqual((gone.x, gone.y, gone.w, gone.h), before)
        self.assertEqual(desk.rect(desk.wins[1])[2:], (40, 23))

    def test_cascade_shows_every_title_bar(self):
        for n in (1, 2, 5, 9):
            desk = tiled(n)
            self.assertTrue(desk.cascade(), n)
            self.assert_inside(desk)
            rects = [desk.rect(w) for w in desk.wins]
            for k, (x, y, w, h) in enumerate(rects):
                for (ox, oy, ow, oh) in rects[k + 1:]:          # the windows above it
                    self.assertFalse(ox <= x + 1 < ox + ow and oy <= y < oy + oh, (n, k))

    def test_too_many_to_tile_cascades_instead(self):
        desk = tiled(30)
        self.assertFalse(desk.tile())
        self.assert_inside(desk)
        self.assertFalse(desk.cascade())                   # some title bars are covered
        self.assert_inside(desk)

    def test_a_work_area_smaller_than_the_minimum(self):
        desk = tiled(3, cols=10, rows=4)
        self.assertFalse(desk.tile())
        wx, wy, ww, wh = desk.work()
        for win in desk.wins:
            x, y, w, h = desk.rect(win)
            self.assertTrue(x + w <= wx + ww and y + h <= wy + wh)

    def test_nothing_open_is_nothing_to_do(self):
        desk = tiled(2)
        for win in list(desk.wins):
            desk.close(win)
        self.assertTrue(desk.tile())
        self.assertTrue(desk.cascade())


class RawSpecTests(unittest.TestCase):
    def test_raw_round_trips(self):
        desk = Desk([Window("t", "T", Label(0, 0, "x"), raw=True), Window("p", "P", Label(0, 0, "y"))])
        spec = desk.to_spec()
        self.assertEqual([w["raw"] for w in spec["wins"]], [True, False])
        back = Widget.from_spec(spec)
        self.assertTrue(back.find("t").raw)
        self.assertFalse(back.find("p").raw)


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class RealTerminalTests(unittest.TestCase):
    """A shell in a raw window of a desk in a real ``App.run`` loop."""

    def test_digits_paste_and_wheel_reach_the_shell(self):
        import time
        from unittest import mock
        from console_ui import keyboard
        from console_ui.transport import PipeTransport
        from console_ui.widgets_localterm import LocalTerminal

        class Raw(object):
            def __init__(self, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False

        tp = PipeTransport(COLS, ROWS)
        patch = mock.patch.object(keyboard, "RawMode", Raw)
        patch.start()
        self.addCleanup(tp.close)
        self.addCleanup(patch.stop)
        app = App(transport=tp, cols=COLS, rows=ROWS)
        app.intro = None
        app.caret_blink = 0
        app.intro_fade = False
        app.tick_interval = 0.2
        term = LocalTerminal(app, ["/bin/sh", "-c",
                                   "printf '\\033[?2004h\\033[?1000h\\033[?1006h'; "
                                   "echo ready; exec cat -v"], w=40, h=10)
        self.addCleanup(term.close)
        desk = Desk([Window("x", "Other", Filler())], taskbar=True)
        desk.x, desk.y, desk.w, desk.h = 0, 0, COLS, ROWS
        app.add(desk)
        win = desk.add(Window("sh", "Shell", term.view, (0.5, 0.5, 50, 14), raw=True))
        app.key_capture = desk.capture
        view = term.view

        def text():
            scr = app.screen
            return "\n".join("".join(scr.ch[(view.y + r) * scr.cols + view.x:
                                            (view.y + r) * scr.cols + view.x + view.w])
                             for r in range(view.h))

        steps = []

        def script():
            yield lambda: "ready" in text()
            x, y = view.x + 2, view.y + 1
            tp.feed("1", "2", ("PASTE", "p q"), ("MOUSE_WHEEL_UP", x, y), "ENTER")
            yield lambda: "^[[<64;3;2M" in text()
            steps.append(text())

        it = script()
        state = {"cond": None, "error": None}
        deadline = time.monotonic() + 15

        def step():
            try:
                if time.monotonic() > deadline:
                    raise AssertionError("timed out; screen:\n%s" % text())
                while True:
                    cond = state["cond"]
                    if cond is not None and not cond():
                        return
                    state["cond"] = next(it)
            except StopIteration:
                app.quit()
            except BaseException as e:      # noqa: BLE001 - re-raised below
                state["error"] = e
                app.quit()
        app.call_every(0.002, step)
        app.run()
        if state["error"] is not None:
            raise state["error"]
        self.assertIn("12^[[200~p q^[[201~^[[<64;3;2M", steps[0])
        self.assertIs(desk.active(), win)
        self.assertFalse(win.maxed)


if __name__ == "__main__":
    unittest.main()
