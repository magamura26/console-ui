"""Drag and drop between widgets: ``App.start_drag`` and the drop hooks.

A widget turns the press it is handling into a drag; the app then asks the
widget under the pointer (``drop_accepts``), draws the label, and on release
calls ``on_drop``. Checked here with two ``FileList`` widgets (the gesture,
the highlight, the payload a host callback builds, a drop on a folder row),
through a ``FilePanels``, and for the ways a drag ends without a drop:
Escape, another button, a dialog, a blocking overlay, a widget that went
away, a release that was lost, a release over nothing. Every end tells the
source (``drag_ended``). The old mouse hook signatures are still called as
they were. Headless: nothing reaches a terminal, and no test waits for the
real clock."""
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

from console_ui import app as app_mod  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Label, Widget  # noqa: E402
from console_ui.widgets_files import PENDING, ROLES, FileList, FilePanels  # noqa: E402
from console_ui.widgets_layout import Flex, ScrollView  # noqa: E402

from files_fakes import ListSource, cell, draw, files, key, row_text  # noqa: E402

COLS, ROWS = 100, 30
LW = 40                                 # width of each list; the right one starts at x 40


def src(n=12):
    s = ListSource(files(n))
    s.sort("name", False, True)
    return s


def mouse(kind, x, y, btn=0, mods=0):
    ev = (kind, x, y, btn)
    return keyboard._with_mods(ev, mods)


class Quiet(Transport):
    """A transport that reads nothing and writes nowhere: a dialog a test
    opens paints into it, not to the real stdout."""

    def enter(self, **kw):
        pass

    def exit(self):
        pass

    def write(self, s):
        pass

    def flush(self):
        pass

    def size(self, fallback=None):
        return COLS, ROWS

    def read_events(self, timeout):
        return []


class Clock:
    """``time.monotonic`` for the app, moved by the test alone."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def live_timers(app):
    return [h for _due, _seq, h in app._timers if not h.cancelled]


def modal(app, events, seen=None):
    """Open a dialog that reads ``events`` and ends with the last one."""
    events = list(events)
    app._pending.extend(events)
    left = [len(events)]

    def handle(ev):
        if seen is not None:
            seen.append(ev)
        left[0] -= 1
        return App._CONTINUE if left[0] > 0 else None

    app.modal(handle, lambda scr: None)


class Base(unittest.TestCase):
    """Two lists side by side, each a widget of the app, and a label under
    them that takes no drops."""

    #: False: the app keeps the terminal's transport, for ``Harness.run``.
    quiet = True

    def setUp(self):
        self.app = app = (App(cols=COLS, rows=ROWS, transport=Quiet()) if self.quiet
                          else App(cols=COLS, rows=ROWS))
        app.intro = None
        self.left = app.add(FileList(0, 1, LW, 20, source=src()))
        self.right = app.add(FileList(LW, 1, LW, 20, source=src()))
        self.label = app.add(Label(0, 22, "no drops here"))
        self.built = []                 # what drag_payload was asked for
        self.drops = []                 # what on_dropped was told
        self.ended = []                 # what drag_ended of the left list was told
        self.left.drag_payload = self.build
        self.right.on_dropped = self.dropped
        ended = self.left.drag_ended

        def drag_ended(app_, dropped):
            self.ended.append(dropped)
            ended(app_, dropped)

        self.left.drag_ended = drag_ended
        app._focus_widget(self.left)
        self.scr = draw(app)

    def build(self, names, app):
        self.built.append(list(names))
        return {"names": list(names), "from": "left"}

    def dropped(self, payload, name, x, y, mods, app):
        self.drops.append((payload, name, x, y, mods))

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        self.scr = draw(self.app)
        return self.scr

    def row_of(self, lst, name):
        """Screen row of ``name`` in ``lst`` as the last frame drew it."""
        for y in range(lst.y, lst.y + lst.h):
            if name in row_text(self.scr, y, lst.x, lst.w):
                return y
        raise AssertionError("%r is not drawn" % (name,))

    def click(self, lst, name):
        """Put the cursor on ``name`` with a click, and let the time of a
        double click pass."""
        y = self.row_of(lst, name)
        self.send(mouse("MOUSE_DOWN", lst.x + 3, y), mouse("MOUSE_UP", lst.x + 3, y))
        self.app._last_click = None
        return y

    def start(self, name="f03.txt"):
        """Put the cursor of the left list on ``name`` and drag it two cells
        to the right; returns the row."""
        y = self.click(self.left, name)
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y))
        self.assertIsNotNone(self.app.drag)
        return y

    def assert_idle(self):
        app = self.app
        self.assertIsNone(app.drag)
        self.assertIsNone(app._drag)
        self.assertIsNone(app._dnd_timer)
        self.assertEqual(live_timers(app), [])          # the pulse is cancelled, not left
        self.assertFalse(app._dnd_dead)
        self.assertIsNone(self.left._press)
        self.assertIsNone(self.left._dragged)
        self.assertEqual(self.left._dragging(), ())
        self.assertIsNone(self.left._drop)
        self.assertIsNone(self.right._drop)


class Gesture(Base):
    def test_a_press_on_the_cursor_row_moved_two_cells_starts_a_drag(self):
        app = self.app
        y = self.click(self.left, "f03.txt")
        self.assertEqual(self.left.current()[0], "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y))
        self.assertIsNone(app.drag)
        self.send(mouse("MOUSE_DRAG", 4, y))            # one cell: not yet
        self.assertIsNone(app.drag)
        self.assertEqual(self.built, [])
        self.send(mouse("MOUSE_DRAG", 5, y))            # two cells
        d = app.drag
        self.assertIsNotNone(d)
        self.assertEqual(self.built, [["f03.txt"]])
        self.assertEqual(d.payload, {"names": ["f03.txt"], "from": "left"})
        self.assertEqual(d.label, "f03.txt")
        self.assertIs(d.source, self.left)
        self.assertEqual((d.x, d.y), (5, y))
        self.assertEqual(self.left.current()[0], "f03.txt")

    def test_two_rows_down_count_as_two_cells(self):
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 3, y + 2))
        self.assertIsNotNone(self.app.drag)
        self.assertEqual(self.left.current()[0], "f03.txt")     # the cursor stayed

    def test_the_label_is_drawn_next_to_the_pointer(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", 50, y))
        self.assertEqual(row_text(self.scr, y + 1, 51, 9), " f03.txt ")
        self.send(mouse("MOUSE_DRAG", 50, ROWS - 1))            # last row: above
        self.assertEqual(row_text(self.scr, ROWS - 2, 51, 9), " f03.txt ")
        self.send(mouse("MOUSE_DRAG", COLS - 1, 5))             # right edge: kept on screen
        self.assertEqual(row_text(self.scr, 6, COLS - 9, 9), " f03.txt ")
        self.send(mouse("MOUSE_UP", COLS - 1, 5))
        self.assertNotIn("f03.txt", row_text(self.scr, 6, COLS - 9, 9))

    def test_a_press_on_a_selected_row_drags_the_selection(self):
        self.click(self.left, "f01.txt")
        key(self.app, "INSERT", "INSERT")                       # f01 and f02; cursor on f03
        self.scr = draw(self.app)
        self.assertEqual(self.left.current()[0], "f03.txt")
        y = self.row_of(self.left, "f01.txt")                   # selected, not the cursor row
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 3, y + 2))
        d = self.app.drag
        self.assertIsNotNone(d)
        self.assertEqual(sorted(self.built[0]), ["f01.txt", "f02.txt"])
        self.assertEqual(d.label, "2 items")
        self.assertEqual(self.left.current()[0], "f01.txt")     # the press moved the cursor

    def test_no_drag_from_a_row_that_is_neither_selected_nor_under_the_cursor(self):
        self.click(self.left, "f03.txt")
        y = self.row_of(self.left, "f05.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 9, y + 3))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])
        self.assertEqual(self.left.current()[0], "f08.txt")     # the cursor follows as before
        self.send(mouse("MOUSE_UP", 9, y + 3))
        self.assert_idle()

    def test_the_parent_row_is_never_dragged(self):
        y = self.click(self.left, "..")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 9, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_no_callback_no_drag_and_the_cursor_follows(self):
        self.left.drag_payload = None
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 3, y + 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.left.current()[0], "f05.txt")

    def test_a_callback_that_returns_none_gives_no_drag(self):
        self.left.drag_payload = lambda names, app: None
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 3, y + 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.left.current()[0], "f05.txt")     # an ordinary drag again
        self.send(mouse("MOUSE_UP", 3, y + 2))
        self.assert_idle()

    def test_the_label_of_the_payload_wins(self):
        self.left.drag_payload = lambda names, app: {"label": "copy me"}
        self.start()
        self.assertEqual(self.app.drag.label, "copy me")

    def test_no_drag_while_the_selection_is_not_known(self):
        self.click(self.left, "f03.txt")
        self.left.select_all()
        self.left.selection_snapshot = lambda: PENDING
        self.scr = draw(self.app)
        y = self.row_of(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 3, y + 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_the_right_button_still_marks(self):
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y, 2), mouse("MOUSE_DRAG", 3, y + 2, 2),
                  mouse("MOUSE_UP", 3, y + 2, 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])
        self.assertTrue(self.left.is_selected("f03.txt"))
        self.assertTrue(self.left.is_selected("f05.txt"))

    def test_the_second_press_of_a_double_click_is_no_drag(self):
        """The Enter of the double click opens the folder; the button is
        still down over the rows of another listing."""
        left = self.left
        opened = []

        def activate(name, row, app):
            opened.append(name)
            left.set_source(src())

        left.on_activate = activate
        y = self.row_of(left, "dir01")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_UP", 3, y))
        self.send(mouse("MOUSE_DOWN", 3, y))                    # within the double-click time
        self.assertEqual(opened, ["dir01"])
        self.assertIsNone(left._press)
        self.send(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])
        self.send(mouse("MOUSE_UP", 6, y))
        self.assert_idle()

    def test_a_key_takes_the_press_back(self):
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y))
        self.assertIsNotNone(self.left._press)
        self.send("DOWN")
        self.assertIsNone(self.left._press)
        self.send(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_another_source_takes_the_press_back(self):
        y = self.click(self.left, "f03.txt")
        self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
        self.left.set_source(src())
        self.assertIsNone(self.left._press)
        self.send(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_a_listing_in_another_order_is_no_drag(self):
        """The source sorted itself between the press and the second cell
        of the movement: the row under the press may be another file."""
        left = self.left
        y = self.click(left, "f03.txt")
        self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
        self.assertIsNotNone(left._press)
        left.source.sort("name", True, True)                    # nobody told the list
        self.app._dispatch(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])
        self.assertIsNone(left._press)

    def test_sort_refresh_and_the_wheel_take_the_press_back(self):
        left = self.left
        for change in (lambda: left.set_sort("name", True),
                       lambda: left.refresh(),
                       lambda: self.app._dispatch(mouse("MOUSE_WHEEL_DOWN", 3, 5, None))):
            y = self.click(left, "f03.txt")
            self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
            self.assertIsNotNone(left._press)
            change()
            self.assertIsNone(left._press)
            self.send(mouse("MOUSE_UP", 3, y))

    def test_a_source_that_published_since_is_no_drag(self):
        left = self.left
        y = self.click(left, "f03.txt")
        self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
        left.source.gen += 1                                    # more rows arrived
        self.app._dispatch(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_no_drag_while_nothing_may_be_acted_on(self):
        left = self.left
        y = self.click(left, "f03.txt")
        self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
        left.current = lambda: None                             # the list waits for its frame
        self.app._dispatch(mouse("MOUSE_DRAG", 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.built, [])

    def test_no_drag_when_the_last_frame_has_another_row_there(self):
        """The list scrolled under a press that stayed where it was."""
        left = self.left
        y = self.click(left, "f03.txt")
        self.app._dispatch(mouse("MOUSE_DOWN", 3, y))
        press = left._press
        left._st.drawn = (left._st.drawn[0], left._st.drawn[1] + 1, left._st.drawn[2][1:])
        self.assertFalse(left._press_holds(press))
        left._st.drawn = None
        self.assertFalse(left._press_holds(press))

    def test_hooks_called_without_an_app_do_not_drag(self):
        """Tests and containers call the hooks with ``app=None``."""
        y = self.click(self.left, "f03.txt")
        ly = y - self.left.y
        self.left.on_click(None, 3, ly)
        self.left.on_drag(None, 3, ly + 2)
        self.left.on_release(None, 3, ly + 2)
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.left.current()[0], "f05.txt")


class Drop(Base):
    def test_over_the_other_list_it_is_asked_shows_it_and_takes_the_drop(self):
        app, right = self.app, self.right
        y = self.start()
        self.assertIs(app.drag.target, self.left)               # still over its own list
        self.assertIsNone(app.drag.effect)                      # which takes no drops
        self.assertEqual(cell(self.scr, LW, 1)[1], ROLES["frame"])
        ty = self.row_of(right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertIs(app.drag.target, right)
        self.assertEqual(app.drag.effect, ("panel", None))
        self.assertEqual(cell(self.scr, LW, 1)[1], ROLES["drop"])       # the frame says so
        self.assertEqual(self.drops, [])
        self.send(mouse("MOUSE_UP", LW + 5, ty))
        self.assertEqual(self.drops, [({"names": ["f03.txt"], "from": "left"}, None,
                                       LW + 5, ty, 0)])
        self.assertEqual(cell(self.scr, LW, 1)[1], ROLES["frame"])
        self.assertEqual(self.left.current()[0], "f03.txt")
        self.assertEqual(right.current()[0], "..")              # no cursor moved there
        self.assert_idle()

    def test_a_drop_on_a_folder_row_names_the_folder(self):
        y = self.start()
        ty = self.row_of(self.right, "dir01")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertEqual(self.app.drag.effect, ("row", "dir01"))
        self.assertEqual(cell(self.scr, LW + 5, ty)[1:3], ROLES["drop_row"])
        self.assertEqual(cell(self.scr, LW, 1)[1], ROLES["frame"])      # the row, not the list
        other = self.row_of(self.right, "dir02")
        self.assertNotEqual(cell(self.scr, LW + 5, other)[2], ROLES["drop_row"][1])
        self.send(mouse("MOUSE_UP", LW + 5, ty))
        self.assertEqual([d[1] for d in self.drops], ["dir01"])
        self.assertNotEqual(cell(self.scr, LW + 5, ty)[2], ROLES["drop_row"][1])
        self.assert_idle()
        del y

    def test_the_parent_row_takes_a_drop_and_a_file_row_does_not(self):
        self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, self.row_of(self.right, "..")))
        self.assertEqual(self.app.drag.effect, ("row", ".."))
        self.send(mouse("MOUSE_DRAG", LW + 5, self.row_of(self.right, "f02.txt")))
        self.assertEqual(self.app.drag.effect, ("panel", None))
        self.right.drop_flags = 0
        self.send(mouse("MOUSE_DRAG", LW + 5, self.row_of(self.right, "dir01")))
        self.assertEqual(self.app.drag.effect, ("panel", None))

    def test_the_modifiers_of_the_release_are_passed(self):
        y = self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty),
                  mouse("MOUSE_UP", LW + 5, ty, 0, keyboard.MOD_CTRL))
        self.assertEqual(self.drops[0][4], keyboard.MOD_CTRL)
        del y

    def test_a_folder_released_on_its_own_row_goes_to_the_list_not_into_itself(self):
        left = self.left
        left.on_dropped = self.dropped
        y = self.click(left, "dir00")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 6, y))
        self.assertEqual(self.app.drag.effect, ("panel", None))
        self.assertEqual(left._drop, ("panel", None))
        self.send(mouse("MOUSE_UP", 6, y))
        self.assertEqual([d[:2] for d in self.drops],
                         [({"names": ["dir00"], "from": "left"}, None)])
        self.assert_idle()

    def test_two_folders_released_over_the_second_go_to_the_list(self):
        left = self.left
        left.on_dropped = self.dropped
        self.click(left, "dir00")
        key(self.app, "INSERT", "INSERT")                       # dir00 and dir01
        self.scr = draw(self.app)
        y = self.row_of(left, "dir00")
        self.app._last_click = None
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y),
                  mouse("MOUSE_DRAG", 5, y + 1))
        self.assertEqual(self.app.drag.effect, ("panel", None))
        self.send(mouse("MOUSE_UP", 5, y + 1))
        self.assertEqual([sorted(d[0]["names"]) for d in self.drops], [["dir00", "dir01"]])
        self.assertEqual([d[1] for d in self.drops], [None])
        self.assert_idle()

    def test_the_drop_is_what_was_answered_last_not_worked_out_anew(self):
        """``on_drop`` reads no cell: it hands on what ``drop_accepts`` said."""
        right = self.right
        self.start()
        ty = self.row_of(right, "dir01")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertEqual(right._drop, ("row", "dir01"))
        right.on_drop({"p": 1}, 5, self.row_of(right, "dir02") - right.y, 0, self.app)
        self.assertEqual(self.drops, [({"p": 1}, "dir01", LW + 5, ty, 0)])
        right.drop_leave(self.app)
        right.on_drop({"p": 2}, 5, ty - right.y, 0, self.app)   # nothing was answered
        self.assertEqual(len(self.drops), 1)

    def test_a_listing_that_changed_before_the_release_gives_the_name_that_was_shown(self):
        right = self.right
        self.start()
        ty = self.row_of(right, "dir01")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertEqual(self.app.drag.effect, ("row", "dir01"))
        right.source.sort("name", True, True)                   # another row is there now,
        self.app._dispatch(mouse("MOUSE_UP", LW + 5, ty))       # but no frame showed it
        self.assertEqual([d[1] for d in self.drops], ["dir01"])
        self.scr = draw(self.app)
        self.assert_idle()

    def test_another_source_before_the_release_takes_no_drop(self):
        right = self.right
        self.start()
        ty = self.row_of(right, "dir01")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        right.set_source(src())                                 # another folder, not drawn yet
        self.app._dispatch(mouse("MOUSE_UP", LW + 5, ty))
        self.assertEqual(self.drops, [])
        self.assertEqual(self.ended, [False])
        self.scr = draw(self.app)
        self.assert_idle()

    def test_a_list_that_was_never_drawn_takes_no_drop(self):
        lst = FileList(0, 0, 20, 8, source=src())
        lst.on_dropped = self.dropped
        self.assertIsNone(lst.drop_accepts({}, 3, 3, 0))

    def test_a_list_takes_a_drop_from_itself_but_not_on_a_dragged_row(self):
        left = self.left
        left.on_dropped = self.dropped
        self.click(left, "dir00")
        key(self.app, "INSERT")                                 # dir00 selected
        self.scr = draw(self.app)
        y = self.row_of(left, "dir00")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y))
        self.assertEqual(self.app.drag.effect, ("panel", None))         # not on itself
        self.send(mouse("MOUSE_DRAG", 5, self.row_of(left, "dir01")))
        self.assertEqual(self.app.drag.effect, ("row", "dir01"))
        self.send(mouse("MOUSE_UP", 5, self.row_of(left, "dir01")))
        self.assertEqual(self.drops[0][:2], ({"names": ["dir00"], "from": "left"}, "dir01"))
        self.assert_idle()

    def test_a_list_without_on_dropped_takes_nothing(self):
        self.right.on_dropped = None
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertIs(self.app.drag.target, self.right)
        self.assertIsNone(self.app.drag.effect)
        self.assertEqual(cell(self.scr, LW, 1)[1], ROLES["frame"])
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_the_label_shows_whether_the_drop_is_taken(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", 60, 24))                  # over nothing
        no = cell(self.scr, 62, 25)[1]
        self.send(mouse("MOUSE_DRAG", LW + 5, y))               # over the other list
        yes = cell(self.scr, LW + 7, y + 1)[1]
        self.assertNotEqual(no, yes)

    def test_a_resting_pointer_is_asked_again(self):
        asked = []
        accepts = self.right.drop_accepts

        def spy(payload, lx, ly, mods):
            asked.append((lx, ly))
            return accepts(payload, lx, ly, mods)

        self.right.drop_accepts = spy
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertEqual(asked, [(5, y - 1)])
        self.assertIsNotNone(self.app._dnd_timer)
        self.app._drag_pulse()
        self.assertEqual(asked, [(5, y - 1)] * 2)
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.app._drag_pulse()                                  # a late pulse does nothing
        self.assertEqual(len(asked), 3)                         # the release asked once more
        self.assert_idle()

    def test_the_source_is_told_of_the_drop_before_the_target_gets_it(self):
        order = []
        self.left.drag_ended = lambda app, dropped: order.append(("ended", dropped))
        self.right.on_dropped = lambda *a: order.append(("dropped", self.app.drag))
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y), mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(order, [("ended", True), ("dropped", None)])


class Loop(Base):
    """Through ``app.run()``: the pulse is a timer of the app. The clock is
    the test's: it moves 0.11 s with every pass of the loop."""
    quiet = False

    def test_the_timer_asks_while_the_pointer_rests_and_stops_with_the_drag(self):
        asked = []
        per_pass = []
        accepts = self.right.drop_accepts
        self.right.drop_accepts = lambda p, lx, ly, m: (asked.append(1),
                                                        accepts(p, lx, ly, m))[1]
        app = self.app
        y = self.click(self.left, "f03.txt")
        clock = Clock()

        def tick():
            clock.now += 0.11
            per_pass.append((len(asked), len(live_timers(app))))

        app.on_tick = tick
        h = Harness(app, size=(COLS, ROWS))
        with mock.patch.object(app_mod.time, "monotonic", clock):
            h.run([[mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y),
                    mouse("MOUSE_DRAG", LW + 5, y)], [], [], [], [],
                   [mouse("MOUSE_UP", LW + 5, y)], [], [], []], max_ticks=1)
        counts = [n for n, _live in per_pass]
        # the motion asked once; then one question with every pass in which
        # the pulse was due, and none after the release
        self.assertEqual(counts[1], 1)
        self.assertGreaterEqual(counts[5] - counts[1], 3)
        at_drop = counts[6]
        self.assertEqual(at_drop, counts[5] + 1)                # the release asked once more
        self.assertEqual(counts[6:], [at_drop] * len(counts[6:]))
        self.assertEqual([live for _n, live in per_pass[1:6]], [1] * 5)
        self.assertEqual([live for _n, live in per_pass[6:]], [0] * len(per_pass[6:]))
        self.assertEqual(len(self.drops), 1)
        self.assertEqual(live_timers(app), [])

    def test_the_end_of_run_ends_the_drag(self):
        app = self.app
        y = self.click(self.left, "f03.txt")
        h = Harness(app, size=(COLS, ROWS))
        h.run([[mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y),
                mouse("MOUSE_DRAG", LW + 5, y)]], max_ticks=1)
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(live_timers(app), [])
        self.assertIsNone(self.right._drop)


class EndsWithoutADrop(Base):
    def test_escape_cancels(self):
        y = self.start()
        ty = self.row_of(self.right, "dir01")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertEqual(self.right._drop, ("row", "dir01"))
        escaped = []
        self.app.on_escape = lambda app: escaped.append(1) or True
        self.send("ESCAPE")
        self.assertEqual(escaped, [])                           # the drag took the key
        self.assertIsNone(self.app.drag)
        self.assertIsNone(self.right._drop)
        self.assertNotEqual(cell(self.scr, LW + 5, ty)[2], ROLES["drop_row"][1])
        self.assertNotIn("f03.txt", row_text(self.scr, ty + 1, LW, LW))    # no label
        self.send(mouse("MOUSE_DRAG", 5, y + 4))                # the button is still down
        self.assertEqual(self.left.current()[0], "f03.txt")     # and moves nothing
        self.assertEqual(len(self.built), 1)                    # nor starts another drag
        self.send(mouse("MOUSE_UP", LW + 5, ty))
        self.assertEqual(self.drops, [])
        self.assertEqual(self.ended, [False])
        self.assert_idle()
        self.send("ESCAPE")
        self.assertEqual(escaped, [1])                          # Escape is the app's again
        self.start("f05.txt")                                   # and a new drag works
        self.assertEqual(self.built[-1], ["f05.txt"])

    def test_a_second_button_cancels_and_is_not_a_click(self):
        """What a POSIX terminal reports: the press of the other button."""
        y = self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty), mouse("MOUSE_DOWN", LW + 5, ty, 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.right.current()[0], "..")         # no click reached the list
        self.assertFalse(self.right.is_selected("f07.txt"))
        self.assertIsNone(self.right._drop)
        self.send(mouse("MOUSE_UP", LW + 5, ty, 2))
        self.assertEqual(self.drops, [])
        self.assert_idle()
        del y

    def test_a_second_button_as_the_windows_console_reports_it(self):
        """No event for the second press, nor for the first button going
        up while the second is down: the motion then names the other
        button, and so does the release."""
        y = self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.assertIsNotNone(self.app.drag)
        self.send(mouse("MOUSE_DRAG", LW + 5, ty + 1, 2))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertIsNone(self.right._drop)
        self.send(mouse("MOUSE_DRAG", 5, y + 3, 2))             # moves nothing
        self.assertEqual(self.left.current()[0], "f03.txt")
        self.send(mouse("MOUSE_UP", 5, y + 3, 2))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_a_release_that_names_another_button_is_no_drop(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y), mouse("MOUSE_UP", LW + 5, y, 2))
        self.assertEqual(self.drops, [])
        self.assertEqual(self.ended, [False])
        self.assert_idle()

    def test_the_right_button_drags_too_and_the_left_one_cancels(self):
        src_w = self.app.add(Source(60, 24, at="click"))
        self.send(mouse("MOUSE_DOWN", 61, 25, 2), mouse("MOUSE_DRAG", 62, 25, 2))
        self.assertIsNotNone(self.app.drag)
        self.send(mouse("MOUSE_DRAG", 63, 25, 0))               # Windows: the left one is down
        self.assertIsNone(self.app.drag)
        self.assertEqual(src_w.ended, [False])

    def test_motion_with_no_button_ends_a_drag_whose_release_was_lost(self):
        """The Windows console reports no release outside its window."""
        y = self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.send(("MOUSE_MOVE", LW + 6, ty, None))
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.drops, [])
        self.assert_idle()                                      # the press is over too
        self.assertNotIn("f03.txt", row_text(self.scr, ty + 1, LW, LW))    # no label
        # and the next click is a click
        self.click(self.right, "f07.txt")
        self.assertEqual(self.right.current()[0], "f07.txt")
        del y

    def test_the_same_button_pressed_again_is_a_new_press(self):
        """The release was lost and no motion was reported either."""
        self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send(mouse("MOUSE_DRAG", LW + 5, ty))
        self.send(mouse("MOUSE_DOWN", LW + 5, ty))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.right.current()[0], "f07.txt")    # the press was not eaten
        self.assertIs(self.app._drag, self.right)
        self.send(mouse("MOUSE_UP", LW + 5, ty))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_the_same_button_again_after_escape_is_a_new_press(self):
        self.start()
        ty = self.row_of(self.right, "f07.txt")
        self.send("ESCAPE")
        self.assertTrue(self.app._dnd_dead)
        self.send(mouse("MOUSE_DOWN", LW + 5, ty))
        self.assertFalse(self.app._dnd_dead)
        self.assertEqual(self.right.current()[0], "f07.txt")
        self.send(mouse("MOUSE_UP", LW + 5, ty))
        self.assert_idle()

    def test_after_escape_nothing_moves_until_the_button_is_up(self):
        y = self.start()
        self.send("ESCAPE")
        self.send(mouse("MOUSE_WHEEL_DOWN", 3, y, None))        # the wheel scrolls nothing
        after_wheel = self.left.current()[0]
        self.assertEqual(after_wheel, "f03.txt")
        self.assertTrue(self.app._dnd_dead)
        self.send(mouse("MOUSE_DRAG", 3, y + 5))                # the button is still down
        self.assertEqual(self.left.current()[0], after_wheel)
        self.send(mouse("MOUSE_DOWN", 3, y + 5, 2))             # another button: nothing
        self.assertEqual(self.left.current()[0], after_wheel)
        self.assertFalse(self.left.is_selected(after_wheel))
        self.assertTrue(self.app._dnd_dead)
        self.send(("MOUSE_MOVE", 3, y + 5, None))               # no button: it is up
        self.assert_idle()
        self.send(mouse("MOUSE_WHEEL_DOWN", 3, y, None))        # and the wheel is back
        self.assertNotEqual(self.left.current()[0], "f03.txt")

    def test_the_loss_of_focus_cancels(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.send("FOCUS_OUT")
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertFalse(self.app.has_focus)                    # the report went on
        self.assertIsNone(self.right._drop)
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_leaving_the_terminal_cancels(self):
        app = self.app
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        app._leave_terminal()                                   # suspend(), the end of run()
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(live_timers(app), [])
        y = self.start_again()
        app._enter_terminal()                                   # resume
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False, False])
        del y

    def start_again(self):
        self.send(("MOUSE_MOVE", 0, 0, None))
        return self.start()

    def test_a_release_over_a_widget_without_the_hooks_does_nothing(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", 3, 22))                   # the label
        self.assertIsNone(self.app.drag.target)
        self.send(mouse("MOUSE_UP", 3, 22))
        self.assertEqual(self.drops, [])
        self.assert_idle()
        del y

    def test_a_release_outside_every_widget_does_nothing(self):
        self.start()
        self.send(mouse("MOUSE_DRAG", 90, 27))
        self.assertIsNone(self.app.drag.target)
        self.send(mouse("MOUSE_UP", 90, 27))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_the_source_removed_during_the_drag(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertIsNotNone(self.right._drop)
        self.app.widgets.remove(self.left)
        self.send(mouse("MOUSE_DRAG", LW + 6, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertIsNone(self.right._drop)
        self.send(mouse("MOUSE_UP", LW + 6, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_the_source_removed_and_the_button_released_at_once(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.app.widgets.remove(self.left)
        self.send(mouse("MOUSE_UP", LW + 5, y))                 # no motion in between
        self.assertEqual(self.drops, [])
        self.assertEqual(self.ended, [False])
        self.assert_idle()

    def test_the_source_hidden_during_the_drag(self):
        y = self.start()
        self.left.hidden = True
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assertIsNone(self.app.drag)
        self.assertIsNone(self.app._dnd_timer)

    def test_the_target_removed_during_the_drag(self):
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertIs(self.app.drag.target, self.right)
        self.app.widgets.remove(self.right)
        self.send(mouse("MOUSE_DRAG", LW + 6, y))
        self.assertIsNotNone(self.app.drag)                     # the drag goes on
        self.assertIsNone(self.app.drag.target)
        self.assertIsNone(self.right._drop)                     # and the list was told
        self.send(mouse("MOUSE_UP", LW + 6, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_a_dialog_opened_during_the_drag_cancels_it(self):
        app = self.app
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        seen = []
        state = []
        app._pending.append("ESCAPE")           # ends the dialog: no real input here

        def handle(ev):
            seen.append(ev)
            state.append(app.drag)
            return None

        app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["ESCAPE"])
        self.assertEqual(state, [None])
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertIsNone(self.right._drop)
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_a_loop_pass_without_an_overlay_leaves_the_drag(self):
        """``modal(handle, None)`` claims no overlay: a host gives the app a
        pass of its loop that way (an app shown inside a widget)."""
        app = self.app
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        d = app.drag
        app._pending.append("x")
        app.modal(lambda ev: None, None)
        self.assertIs(app.drag, d)
        self.assertEqual(self.ended, [])
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(len(self.drops), 1)
        self.assert_idle()

    def test_the_tooltip_loop_takes_the_next_event_and_ends_the_drag(self):
        app = self.app
        self.left.tooltip = "a tip"
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        app._pending.append(mouse("MOUSE_UP", LW + 5, y))       # the dismissal
        self.assertTrue(app.show_tooltip(self.left))
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.drops, [])
        self.assertEqual(live_timers(app), [])

    def test_a_dialog_that_takes_the_release_leaves_nothing_in_the_source(self):
        """The list never gets ``on_release``: it is told by ``drag_ended``,
        and a later drag onto one of its folders finds that folder."""
        app, left, right = self.app, self.left, self.right
        left.on_dropped = self.dropped
        right.drag_payload = lambda names, app: {"names": names, "from": "right"}
        y = self.click(left, "dir01")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y))
        self.assertEqual(left._dragging(), frozenset(["dir01"]))
        seen = []
        modal(app, [mouse("MOUSE_UP", 5, y), "ESCAPE"], seen)
        self.assertEqual([ev[0] if isinstance(ev, tuple) else ev for ev in seen],
                         ["MOUSE_UP", "ESCAPE"])                # the dialog had the release
        self.assertEqual(self.ended, [False])
        self.assertIsNone(left._dragged)
        self.assertEqual(left._dragging(), ())
        self.scr = draw(app)
        ry = self.click(right, "f03.txt")                       # a click: the press is over
        self.send(mouse("MOUSE_DOWN", LW + 3, ry), mouse("MOUSE_DRAG", LW + 5, ry),
                  mouse("MOUSE_DRAG", 5, y))
        self.assertIs(app.drag.source, right)
        self.assertEqual(app.drag.effect, ("row", "dir01"))
        self.send(mouse("MOUSE_UP", 5, y))
        self.assertEqual([d[:2] for d in self.drops],
                         [({"names": ["f03.txt"], "from": "right"}, "dir01")])

    def test_the_dragged_rows_are_those_of_the_drag_under_way_only(self):
        """A subclass whose ``drag_ended`` does not call the list's own: the
        rows are kept out only while that drag is the app's drag, so a later
        drag onto one of them finds it."""
        app, left, right = self.app, self.left, self.right
        left.drag_ended = lambda app, dropped: None             # the list is never told
        left.on_dropped = self.dropped
        right.drag_payload = lambda names, app: {"names": names, "from": "right"}
        y = self.click(left, "dir01")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y))
        self.assertEqual(left._dragging(), frozenset(["dir01"]))
        self.send("ESCAPE", mouse("MOUSE_UP", 5, y))
        self.assertIsNotNone(left._dragged)                     # nobody cleared it
        self.assertEqual(left._dragging(), ())
        self.scr = draw(app)
        ry = self.click(right, "f03.txt")
        self.send(mouse("MOUSE_DOWN", LW + 3, ry), mouse("MOUSE_DRAG", LW + 5, ry),
                  mouse("MOUSE_DRAG", 5, y))
        self.assertEqual(app.drag.effect, ("row", "dir01"))
        self.send(mouse("MOUSE_UP", 5, y))
        self.assertEqual([d[:2] for d in self.drops],
                         [({"names": ["f03.txt"], "from": "right"}, "dir01")])

    def test_no_drag_starts_under_a_dialog(self):
        """A press whose ``on_click`` opens a dialog: the button is down on
        the list while the dialog runs."""
        app, left = self.app, self.left
        got = []
        y = self.click(left, "f03.txt")

        def on_click(app_, lx, ly, btn=0):
            app._pending.append("ESCAPE")

            def handle(ev):
                got.append(app.start_drag({"n": 1}, label="x"))
                got.append(app.drag)
                return None

            app.modal(handle, lambda scr: None)

        left.on_click = on_click
        app._dispatch(mouse("MOUSE_DOWN", 3, y))
        self.assertEqual(got, [False, None])
        self.assertIsNone(self.right._drop)
        self.assertEqual(live_timers(app), [])

    def test_no_drag_starts_under_a_blocking_overlay(self):
        class Blocker:
            def blocks(self, app):
                return True

            def on_key(self, key, app):
                return True

        app = self.app
        y = self.click(self.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y))
        app._blockers = [Blocker()]
        self.assertFalse(app.start_drag({"n": 1}, label="x"))
        self.assertIsNone(app.drag)
        app._blockers = []

    def test_a_target_that_opens_a_dialog_when_asked(self):
        app = self.app

        def accepts(payload, lx, ly, mods):
            app._pending.append("ESCAPE")
            app.modal(lambda ev: None, lambda scr: None)
            return "copy"

        self.right.drop_accepts = accepts
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_a_blocking_overlay_cancels(self):
        class Blocker:
            def blocks(self, app):
                return True

            def on_key(self, key, app):
                return True

        app = self.app
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        app._blockers = [Blocker()]
        self.send(mouse("MOUSE_DRAG", LW + 6, y))
        self.assertIsNone(app.drag)
        self.assertEqual(self.ended, [False])
        self.assertIsNone(self.right._drop)
        app._blockers = []
        self.send(mouse("MOUSE_UP", LW + 6, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_on_drop_may_open_a_dialog(self):
        """The drag is over before ``on_drop`` runs, and the highlight
        stays until it returns."""
        app = self.app
        seen = []

        def dropped(payload, name, x, y, mods, app_):
            app._pending.append("ESCAPE")
            app.modal(lambda ev: None, lambda scr: None)
            seen.append((app.drag, app._drag, self.right._drop, self.left._dragged,
                         list(self.ended)))

        self.right.on_dropped = dropped
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y), mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(seen, [(None, None, ("panel", None), None, [True])])
        self.assertEqual(self.ended, [True])
        self.assert_idle()

    def test_an_on_drop_that_raises_leaves_no_drag_state(self):
        def dropped(*a):
            raise RuntimeError("no")

        self.right.on_dropped = dropped
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        with self.assertRaises(RuntimeError):
            self.app._dispatch(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.ended, [True])
        self.assert_idle()

    def test_a_drop_accepts_that_raises_ends_the_drag(self):
        def accepts(payload, lx, ly, mods):
            raise RuntimeError("boom")

        self.right.drop_accepts = accepts
        y = self.start()
        with self.assertRaises(RuntimeError):
            self.app._dispatch(mouse("MOUSE_DRAG", LW + 5, y))
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(live_timers(self.app), [])
        self.app._drag_pulse()                                  # raises no more
        self.send(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.drops, [])
        self.assert_idle()

    def test_a_drop_accepts_that_raises_at_the_release(self):
        calls = []

        def accepts(payload, lx, ly, mods):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("boom")
            return "copy"

        self.right.drop_accepts = accepts
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        with self.assertRaises(RuntimeError):
            self.app._dispatch(mouse("MOUSE_UP", LW + 5, y))
        self.assertEqual(self.ended, [False])
        self.assertEqual(self.drops, [])
        self.assert_idle()                                      # the press is over as well

    def test_a_drop_leave_that_raises_still_tells_the_source(self):
        def leave(app=None):
            raise RuntimeError("leave")

        self.right.drop_leave = leave
        y = self.start()
        self.send(mouse("MOUSE_DRAG", LW + 5, y))
        with self.assertRaises(RuntimeError):
            self.app._dispatch("ESCAPE")
        self.assertIsNone(self.app.drag)
        self.assertEqual(self.ended, [False])
        self.assertEqual(live_timers(self.app), [])


class Source(Widget):
    """A widget that starts a drag from its press or from its first motion,
    and counts what it is told."""
    kind = "dndsource"

    def __init__(self, x, y, at="drag"):
        super().__init__(x, y, 10, 3)
        self.at = at
        self.calls = []
        self.started = []
        self.ended = []

    def drag_ended(self, app, dropped):
        self.ended.append(dropped)
        self.calls.append("ended")

    def on_click(self, app, lx, ly, btn=0):
        self.calls.append("click")
        if self.at == "click":
            self.started.append(app.start_drag({"n": 1}, label="thing"))

    def on_drag(self, app, lx, ly):
        self.calls.append("drag")
        if self.at == "drag":
            self.started.append(app.start_drag({"n": 1}, label="thing", source="me"))
            self.started.append(app.start_drag({"n": 2}, label="again"))

    def on_release(self, app, lx, ly):
        self.calls.append("release")


class Target(Widget):
    kind = "dndtarget"

    def __init__(self, x, y, effect="copy"):
        super().__init__(x, y, 10, 3)
        self.effect = effect
        self.asked = []
        self.left = 0
        self.got = []

    def drop_accepts(self, payload, lx, ly, mods):
        self.asked.append((lx, ly, mods))
        return self.effect

    def drop_leave(self, app):
        self.left += 1

    def on_drop(self, payload, lx, ly, mods, app):
        self.got.append((payload, lx, ly, mods))


class TakesAll(Widget):
    """``on_drop`` and no ``drop_accepts``."""
    kind = "dndall"

    def __init__(self, x, y):
        super().__init__(x, y, 10, 3)
        self.got = []

    def on_drop(self, payload, lx, ly, mods, app):
        self.got.append((payload, lx, ly))


class AppLevel(unittest.TestCase):
    def setUp(self):
        self.app = app = App(cols=COLS, rows=ROWS, transport=Quiet())
        app.intro = None
        self.src = app.add(Source(0, 2))
        self.dst = app.add(Target(20, 2))
        self.all = app.add(TakesAll(40, 2))
        draw(app)

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        return draw(self.app)

    def test_start_drag_needs_a_button_down_on_a_widget(self):
        app = self.app
        self.assertFalse(app.start_drag({"n": 0}, label="x"))
        self.assertIsNone(app.drag)
        self.assertFalse(app.cancel_drag())
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3))
        self.assertEqual(self.src.started, [True, False])       # one drag at a time
        self.assertEqual(app.drag.payload, {"n": 1})
        self.assertEqual(app.drag.source, "me")
        self.send(mouse("MOUSE_UP", 2, 3))
        self.assertEqual(self.src.ended, [])                    # "me" has no drag_ended

    def test_the_source_is_told_once_for_every_end(self):
        """A drop, a release over nothing, Escape: ``drag_ended`` once
        each, before the ``on_release`` of the same press."""
        self.src.at = "click"
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 21, 3), mouse("MOUSE_UP", 21, 3))
        self.assertEqual(self.src.calls, ["click", "ended", "release"])
        self.assertEqual(self.src.ended, [True])
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 90, 20), mouse("MOUSE_UP", 90, 20))
        self.assertEqual(self.src.ended, [True, False])
        self.send(mouse("MOUSE_DOWN", 1, 3), "ESCAPE", "ESCAPE", mouse("MOUSE_UP", 1, 3))
        self.assertEqual(self.src.ended, [True, False, False])
        self.assertEqual(self.src.calls[-3:], ["click", "ended", "release"])
        self.dst.effect = None                                  # asked, and the answer is no
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 21, 3), mouse("MOUSE_UP", 21, 3))
        self.assertEqual(self.src.ended, [True, False, False, False])

    def test_cancel_drag_tells_target_and_source(self):
        app = self.app
        self.src.at = "click"
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 21, 3))
        self.assertTrue(app.cancel_drag())
        self.assertFalse(app.cancel_drag())
        self.assertEqual(self.dst.left, 1)
        self.assertEqual(self.src.ended, [False])
        self.assertEqual(live_timers(app), [])

    def test_the_source_gets_no_more_drags_and_its_release(self):
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", 21, 3), mouse("MOUSE_DRAG", 22, 3),
                  mouse("MOUSE_UP", 22, 3))
        self.assertEqual(self.src.calls, ["click", "drag", "release"])    # source is "me"
        self.assertEqual(self.dst.asked, [(1, 1, 0), (2, 1, 0), (2, 1, 0)])
        self.assertEqual(self.dst.got, [({"n": 1}, 2, 1, 0)])
        self.assertEqual(self.dst.left, 1)                      # told once, at the end
        self.assertIsNone(self.app.drag)

    def test_a_drag_started_by_the_press(self):
        self.src.at = "click"
        self.send(mouse("MOUSE_DOWN", 1, 3))
        self.assertEqual(self.src.started, [True])
        self.send(mouse("MOUSE_DRAG", 21, 3), mouse("MOUSE_UP", 21, 3))
        self.assertEqual(self.src.calls, ["click", "ended", "release"])
        self.assertEqual(len(self.dst.got), 1)

    def test_leave_is_told_when_the_pointer_moves_on(self):
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", 21, 3))
        self.assertEqual(self.dst.left, 0)
        self.send(mouse("MOUSE_DRAG", 41, 3))
        self.assertEqual(self.dst.left, 1)
        self.assertIs(self.app.drag.target, self.all)
        self.assertIs(self.app.drag.effect, True)               # on_drop alone takes all
        self.send(mouse("MOUSE_UP", 41, 3))
        self.assertEqual(self.all.got, [({"n": 1}, 1, 1)])
        self.assertEqual(self.dst.got, [])

    def test_an_answer_of_none_is_no_drop(self):
        self.dst.effect = None
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", 21, 3), mouse("MOUSE_UP", 21, 3))
        self.assertEqual(self.dst.got, [])
        self.assertEqual(self.dst.left, 1)
        self.assertEqual(self.src.calls, ["click", "drag", "release"])

    def test_a_disabled_or_hidden_target_is_not_asked(self):
        self.dst.disabled = True
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", 21, 3))
        self.assertEqual(self.dst.asked, [])
        self.assertIsNone(self.app.drag.target)
        self.dst.disabled = False
        self.dst.hidden = True
        self.send(mouse("MOUSE_DRAG", 22, 3), mouse("MOUSE_UP", 22, 3))
        self.assertEqual(self.dst.asked, [])
        self.assertEqual(self.dst.got, [])

    def test_held_modifiers_reach_the_target(self):
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", 21, 3, 0, keyboard.MOD_SHIFT))
        self.assertEqual(self.dst.asked[-1], (1, 1, keyboard.MOD_SHIFT))
        self.send(("MODS", keyboard.MOD_CTRL))                  # a key went down, no motion
        self.assertEqual(self.dst.asked[-1], (1, 1, keyboard.MOD_CTRL))
        self.assertEqual(self.app.drag.mods, keyboard.MOD_CTRL)
        self.send(mouse("MOUSE_UP", 21, 3))
        self.assertEqual(self.dst.got[0][3], keyboard.MOD_CTRL)

    def test_a_target_inside_a_container_is_found(self):
        app = self.app
        inner = Target(0, 0)
        box = Flex(orientation="v", children=[Label(0, 0, "above"), inner])
        box.x, box.y, box.w, box.h = 60, 2, 20, 6
        box.layout()
        app.add(box)
        draw(app)
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3),
                  mouse("MOUSE_DRAG", inner.x + 2, inner.y + 1))
        self.assertIs(app.drag.target, inner)
        self.assertEqual(inner.asked, [(2, 1, 0)])
        self.send(mouse("MOUSE_DRAG", box.x + 1, box.y))        # the label above it
        self.assertIsNone(app.drag.target)
        self.assertEqual(inner.left, 1)
        self.send(mouse("MOUSE_UP", inner.x + 2, inner.y + 1))
        self.assertEqual(inner.got, [({"n": 1}, 2, 1, 0)])

    def test_a_scroll_view_hides_what_its_frame_clips(self):
        """On the top and bottom frame rows of a ``ScrollView`` there is
        no child, whatever lies above or below the window."""
        app = self.app
        kids = [Target(0, i * 3) for i in range(5)]
        view = ScrollView(60, 8, 14, 8, children=kids)
        view.top = 3
        app.add(view)
        draw(app)
        self.src.at = "click"
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 62, 8))       # the top frame
        self.assertIsNone(app.drag.target)
        self.send(mouse("MOUSE_DRAG", 62, 15))                  # the bottom frame
        self.assertIsNone(app.drag.target)
        self.assertEqual([k.asked for k in kids], [[]] * 5)
        self.send(mouse("MOUSE_DRAG", 62, 9))                   # the first row inside
        self.assertIs(app.drag.target, kids[1])
        self.assertEqual(kids[1].asked, [(1, 0, 0)])
        self.send(mouse("MOUSE_UP", 62, 9))
        self.assertEqual(len(kids[1].got), 1)

    def inside_a_view(self):
        """A source inside a ``ScrollView``: the view has the press, the
        child is the source."""
        app = self.app

        class Inner(Source):
            def on_click(self, app, lx, ly, btn=0):
                self.started.append(app.start_drag({"n": 3}, label="inner", source=self))

        inner = Inner(0, 0)
        view = app.add(ScrollView(60, 8, 14, 8, children=[inner]))
        draw(app)
        self.send(mouse("MOUSE_DOWN", 62, 9), mouse("MOUSE_DRAG", 22, 3))
        self.assertEqual(inner.started, [True])
        self.assertIs(app._drag, view)
        self.assertIs(app.drag.source, inner)
        self.assertIs(app.drag.target, self.dst)
        return view, inner

    def test_a_source_inside_a_container_that_is_hidden_ends_the_drag(self):
        view, inner = self.inside_a_view()
        inner.hidden = True
        self.send(mouse("MOUSE_DRAG", 23, 3))
        self.assertIsNone(self.app.drag)
        self.assertEqual(inner.ended, [False])
        self.assertEqual(self.dst.left, 1)
        self.send(mouse("MOUSE_UP", 23, 3))
        self.assertEqual(self.dst.got, [])
        self.assertEqual(inner.ended, [False])

    def test_a_source_taken_out_of_its_container_ends_the_drag(self):
        view, inner = self.inside_a_view()
        view.body.remove(inner)
        self.send(mouse("MOUSE_UP", 22, 3))                     # the release itself finds it gone
        self.assertIsNone(self.app.drag)
        self.assertEqual(inner.ended, [False])
        self.assertEqual(self.dst.got, [])

    def test_a_source_that_stays_in_its_container_drops(self):
        view, inner = self.inside_a_view()
        self.send(mouse("MOUSE_UP", 22, 3))
        self.assertEqual(inner.ended, [True])
        self.assertEqual(self.dst.got, [({"n": 3}, 2, 1, 0)])

    def test_the_tooltip_and_pictures_wait_for_the_end(self):
        app = self.app
        self.send(mouse("MOUSE_DOWN", 1, 3), mouse("MOUSE_DRAG", 2, 3))
        self.assertFalse(app.screen.graphics_enabled)
        self.send(mouse("MOUSE_UP", 2, 3))
        self.assertTrue(app.screen.graphics_enabled)


class Panels(unittest.TestCase):
    """The two lists of one ``FilePanels``: the app finds the list under the
    pointer through ``child_at``."""

    def setUp(self):
        self.app = app = App(cols=COLS, rows=ROWS, transport=Quiet())
        app.intro = None
        self.p = p = app.add(FilePanels(0, 1, COLS, 24, left=src(), right=src()))
        self.drops = []
        for side, lst in (("left", p.left), ("right", p.right)):
            lst.drag_payload = lambda names, app, side=side: {"names": names, "from": side}
            lst.on_dropped = lambda payload, name, x, y, mods, app, side=side: \
                self.drops.append((side, payload, name, x, y))
        app._focus_widget(p)
        self.scr = draw(app)

    def send(self, *events):
        for ev in events:
            self.app._dispatch(ev)
        self.scr = draw(self.app)

    def row_of(self, lst, name):
        for y in range(lst.y, lst.y + lst.h):
            if name in row_text(self.scr, y, lst.x, lst.w):
                return y
        raise AssertionError(name)

    def test_from_the_left_panel_onto_a_folder_of_the_right_one(self):
        p = self.p
        y = self.row_of(p.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_UP", 3, y))
        self.app._last_click = None
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y))
        d = self.app.drag
        self.assertIsNotNone(d)
        self.assertIs(d.source, p.left)
        ty = self.row_of(p.right, "dir02")
        tx = p.right.x + 4
        self.send(mouse("MOUSE_DRAG", tx, ty))
        self.assertIs(self.app.drag.target, p.right)
        self.assertEqual(self.app.drag.effect, ("row", "dir02"))
        self.assertEqual(cell(self.scr, tx, ty)[1:3], ROLES["drop_row"])
        self.send(mouse("MOUSE_UP", tx, ty))
        self.assertEqual(self.drops, [("right", {"names": ["f03.txt"], "from": "left"},
                                       "dir02", tx, ty)])
        self.assertIs(p.active, p.left)                         # the keys stay where they were
        self.assertIsNone(self.app.drag)
        self.assertIsNone(p.left._dragged)
        self.assertIsNone(p.right._drop)

    def test_the_info_line_takes_no_drop(self):
        p = self.p
        y = self.row_of(p.left, "f03.txt")
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_UP", 3, y))
        self.app._last_click = None
        self.send(mouse("MOUSE_DOWN", 3, y), mouse("MOUSE_DRAG", 5, y),
                  mouse("MOUSE_DRAG", 5, p.y + p.h - 1))
        self.assertIsNone(self.app.drag.target)
        self.send(mouse("MOUSE_UP", 5, p.y + p.h - 1))
        self.assertEqual(self.drops, [])
        self.assertIsNone(self.app.drag)


# ---------------------------------------------------------------------------
# the mouse hooks as they were, and with ``mods``
# ---------------------------------------------------------------------------
class Old3(Widget):
    kind = "dndold3"

    def __init__(self, x):
        super().__init__(x, 2, 8, 3)
        self.got = []

    def on_click(self, app, lx, ly):
        self.got.append(("click", lx, ly))

    def on_drag(self, app, lx, ly):
        self.got.append(("drag", lx, ly))

    def on_release(self, app, lx, ly):
        self.got.append(("release", lx, ly))

    def on_wheel(self, d, app):
        self.got.append(("wheel", d))


class Old4(Old3):
    kind = "dndold4"

    def on_click(self, app, lx, ly, btn=0):
        self.got.append(("click", lx, ly, btn))


class WithMods(Widget):
    kind = "dndmods"

    def __init__(self, x):
        super().__init__(x, 2, 8, 3)
        self.got = []

    def on_click(self, app, lx, ly, btn=0, mods=0):
        self.got.append(("click", lx, ly, btn, mods))

    def on_drag(self, app, lx, ly, *, mods=0):
        self.got.append(("drag", lx, ly, mods))

    def on_release(self, app, lx, ly, **kw):
        self.got.append(("release", lx, ly, kw))

    def on_wheel(self, d, app, mods=0):
        self.got.append(("wheel", d, mods))


class ModsNoButton(Widget):
    """``mods`` in the place where another widget has ``btn``."""
    kind = "dndmodsonly"

    def __init__(self, x):
        super().__init__(x, 2, 8, 3)
        self.got = []

    def on_click(self, app, lx, ly, mods=0):
        self.got.append(("click", lx, ly, mods))


class HookSignatures(unittest.TestCase):
    def setUp(self):
        self.app = app = App(cols=COLS, rows=ROWS, transport=Quiet())
        app.intro = None
        self.o3 = app.add(Old3(0))
        self.o4 = app.add(Old4(10))
        self.wm = app.add(WithMods(20))
        self.mo = app.add(ModsNoButton(30))

    def gesture(self, x, btn=0, mods=0):
        for ev in (mouse("MOUSE_DOWN", x, 3, btn, mods), mouse("MOUSE_DRAG", x + 1, 3, btn, mods),
                   mouse("MOUSE_UP", x + 1, 3, btn, mods),
                   mouse("MOUSE_WHEEL_DOWN", x + 1, 3, None, mods)):
            self.app._dispatch(ev)

    def test_the_old_signatures_are_called_as_before(self):
        self.gesture(1, 2, keyboard.MOD_CTRL)
        self.assertEqual(self.o3.got, [("click", 1, 1), ("drag", 2, 1), ("release", 2, 1),
                                       ("wheel", 1)])
        self.gesture(11, 2, keyboard.MOD_CTRL)
        self.assertEqual(self.o4.got, [("click", 1, 1, 2), ("drag", 2, 1), ("release", 2, 1),
                                       ("wheel", 1)])

    def test_a_hook_that_takes_mods_gets_them(self):
        m = keyboard.MOD_CTRL | keyboard.MOD_SHIFT
        self.gesture(21, 0, m)
        self.assertEqual(self.wm.got, [("click", 1, 1, 0, m), ("drag", 2, 1, m),
                                       ("release", 2, 1, {"mods": m}), ("wheel", 1, m)])
        self.assertEqual(self.app.mouse_mods, m)
        self.wm.got = []
        self.gesture(21)
        self.assertEqual(self.wm.got, [("click", 1, 1, 0, 0), ("drag", 2, 1, 0),
                                       ("release", 2, 1, {"mods": 0}), ("wheel", 1, 0)])

    def test_mods_as_the_fifth_parameter_is_not_the_button(self):
        self.gesture(31, 2, keyboard.MOD_ALT)
        self.assertEqual(self.mo.got, [("click", 1, 1, keyboard.MOD_ALT)])

    def test_the_held_keys_are_added_to_the_mouse_report(self):
        self.app._dispatch(("MODS", keyboard.MOD_ALT))
        self.gesture(21, 0, keyboard.MOD_CTRL)
        self.assertEqual(self.wm.got[0], ("click", 1, 1, 0, keyboard.MOD_ALT | keyboard.MOD_CTRL))

    def test_a_hook_set_on_the_instance_is_called_the_old_way(self):
        got = []
        self.wm.on_click = lambda app, lx, ly, btn=0: got.append((lx, ly, btn))
        self.gesture(21, 2, keyboard.MOD_CTRL)
        self.assertEqual(got, [(1, 1, 2)])

    def test_a_hook_of_the_class_replaced_at_run_time_is_inspected_again(self):
        """Neither answer is kept for a class whose hook is another one."""
        class Changing(Widget):
            kind = "dndchanging"

            def on_drag(self, app, lx, ly, mods=0):
                got.append(("with", lx, mods))

            def on_click(self, app, lx, ly, btn=0):
                got.append(("click4", btn))

        got = []
        w = self.app.add(Changing(50, 2, 8, 3))
        self.gesture(51, 2, keyboard.MOD_CTRL)
        self.assertEqual(got, [("click4", 2), ("with", 2, keyboard.MOD_CTRL)])
        del got[:]
        Changing.on_drag = lambda self_, app, lx, ly: got.append(("without", lx))
        Changing.on_click = lambda self_, app, lx, ly: got.append(("click3",))
        self.gesture(51, 2, keyboard.MOD_CTRL)
        self.assertEqual(got, [("click3",), ("without", 2)])
        del got[:]
        Changing.on_drag = lambda self_, app, lx, ly, **kw: got.append(("kw", kw))
        self.gesture(51, 2, keyboard.MOD_CTRL)
        self.assertEqual(got, [("click3",), ("kw", {"mods": keyboard.MOD_CTRL})])
        del w


if __name__ == "__main__":
    unittest.main()
