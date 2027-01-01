"""The key bar of ``chrome = "hotkeys"``: a press runs an entry, and the bar
shows a status text at its right end. Also what the app does with the key
reports it can ask for (``App.key_reports``): the held modifier keys
(``("MODS", bits)`` events, ``App.mods``) and the numeric-pad names that
fall back to the plain key. Headless: nothing reaches a terminal."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import actions, keyboard  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.dialogs import HotkeyBar  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.transport import Transport, TtyTransport  # noqa: E402
from console_ui.widgets import Button, TextInput, Widget  # noqa: E402

COLS, ROWS = 80, 24
BAR = ROWS - 1


class Keys(Widget):
    kind = "keybarkeys"

    def __init__(self, takes=()):
        super().__init__(0, 2, 20, 3)
        self.takes = tuple(takes)
        self.got = []
        self.clicks = []

    def on_key(self, key, app):
        self.got.append(key)
        return key in self.takes

    def on_click(self, app, lx, ly, btn=0):
        self.clicks.append((lx, ly, btn))


class BarApp(App):
    chrome = "hotkeys"


def make(hotkeys):
    app = BarApp(cols=COLS, rows=ROWS)
    app.intro = None
    app.hotkeys = hotkeys
    w = app.add(Keys())
    app._focus_widget(w)
    h = Harness(app, size=(COLS, ROWS))
    return app, w, h


def press(app, x, y=BAR, btn=0):
    app._dispatch(("MOUSE_DOWN", x, y, btn))
    app._dispatch(("MOUSE_UP", x, y, btn))


def span(app, n):
    return app._hotkey_bar().spans(app.cols)[n]


class KeyBarPress(unittest.TestCase):
    def test_a_press_on_a_key_entry_sends_that_key(self):
        app, w, h = make([("F3", "View"), ("F5", "Copy"), ("Ctrl+K", "Cut")])
        self.assertEqual(h.frame().row(BAR).rstrip(), " F3 View  F5 Copy  Ctrl+K Cut")
        x0, x1, key, _label = span(app, 1)
        self.assertEqual((x0, key), (10, "F5"))
        press(app, x0)                              # the first column of the entry
        press(app, x1 - 1)                          # and its last
        self.assertEqual(w.got, ["F5", "F5"])
        press(app, span(app, 2)[0] + 2)
        self.assertEqual(w.got, ["F5", "F5", "CTRL_K"])     # the text of a key, as key_text gives it
        self.assertEqual(w.clicks, [])
        self.assertIsNone(app._drag)                # the bar holds no press

    def test_a_press_on_an_action_entry_runs_the_action(self):
        app, w, h = make(None)
        ran = []
        app.actions.add("test.copy", lambda t, a: ran.append("copy"), keys="F5", label="Copy")
        app.actions.add("test.move", lambda t, a: ran.append("move"), keys="F6", label="Move",
                        enabled=lambda t, a: False)
        app.hotkeys = ["test.copy", "test.move", ("F9", "Menu")]
        self.assertEqual(h.frame().row(BAR).rstrip(), " F5 Copy  F6 Move  F9 Menu")
        press(app, span(app, 0)[0] + 1)
        self.assertEqual(ran, ["copy"])
        self.assertEqual(w.got, [])                 # the action, not its key
        press(app, span(app, 1)[0] + 1)             # disabled: nothing, and no key either
        self.assertEqual(ran, ["copy"])
        self.assertEqual(w.got, [])
        press(app, span(app, 2)[0] + 1)
        self.assertEqual(w.got, ["F9"])

    def test_a_bar_of_its_own_with_actions_under_numbered_entries(self):
        """The layers of a file manager: entries numbered 1 to 10, the
        action of each set by the application."""
        app, w, h = make(None)
        ran = []
        app.actions.add("test.help", lambda t, a: ran.append("help"), label="Help")
        bar = HotkeyBar(0, [("1", "Help"), ("2", "Menu")])
        bar.action_ids = ["test.help", None]
        app.hotkeys = bar
        self.assertEqual(h.frame().row(BAR).rstrip(), " 1 Help  2 Menu")
        press(app, 2)
        self.assertEqual(ran, ["help"])
        press(app, 10)                              # "2" is no key name: a press types nothing
        self.assertEqual(w.got, [])

    def test_only_the_left_button_and_only_on_an_entry(self):
        app, w, h = make([("F3", "View"), ("F5", "Copy")])
        h.frame()
        x0 = span(app, 1)[0]
        press(app, x0, btn=2)                       # right button
        press(app, x0 - 1)                          # the gap between two entries
        press(app, 0)                               # the first column
        press(app, 60)                              # past the last entry
        press(app, x0, y=BAR - 1)                   # the row above
        self.assertEqual(w.got, [])
        app._dispatch(("MOUSE_DRAG", x0, BAR, 0))
        app._dispatch(("MOUSE_WHEEL_DOWN", x0, BAR, None))
        self.assertEqual(w.got, [])

    def test_two_presses_are_two_runs_and_no_double_click(self):
        app, w, h = make([("F5", "Copy")])
        h.frame()
        press(app, 2)
        press(app, 2)
        self.assertEqual(w.got, ["F5", "F5"])       # no ENTER from a double click

    def test_other_chrome_has_no_key_bar(self):
        app = App(cols=COLS, rows=ROWS)
        app.intro = None
        app.hotkeys = [("F5", "Copy")]
        w = app.add(Keys())
        w.y, w.h = BAR - 1, 2                       # a widget on the last row
        Harness(app, size=(COLS, ROWS)).frame()
        press(app, 2)
        self.assertEqual(w.got, [])
        self.assertEqual(w.clicks, [(2, 1, 0)])     # the press is the widget's

    def test_a_macro_records_the_press_once(self):
        app, w, h = make([("F5", "Copy")])
        h.frame()
        app.start_macro()
        press(app, 2)
        rec = app.stop_macro()
        self.assertEqual(rec, [("MOUSE_DOWN", 2, BAR, 0), ("MOUSE_UP", 2, BAR, 0)])

    def test_key_names(self):
        name = App._hotkey_name
        self.assertEqual(name("F5"), "F5")
        self.assertEqual(name("CTRL_K"), "CTRL_K")
        self.assertEqual(name("Ctrl+K"), "CTRL_K")
        self.assertEqual(name("Shift+F6"), "SHIFT_F6")
        self.assertEqual(name("Alt+F1"), "ALT_F1")
        self.assertEqual(name("Enter"), "ENTER")
        self.assertEqual(name("Alt+x"), "ALT_x")
        self.assertEqual(name("PgUp"), "PGUP")
        for text in ("5", "q", "", "Ctrl+K Ctrl+S", "no key", "Space", " ", "Shift+A",
                     "Meta+X", "+"):
            self.assertIsNone(name(text), text)

    def test_only_names_the_keyboard_reports_are_sent(self):
        """A word that looks like a key name is none."""
        name = App._hotkey_name
        for text in ("ESC", "DEL", "SPACE", "NUMENTER", "QUIT", "Quit", "FOO", "F99",
                     "CTRL_FOO", "Ctrl+Quit", "KP_FOO", "FOCUS_IN"):
            got = name(text)
            self.assertNotEqual(got, text.upper().replace("+", "_"), text)
        for text in ("QUIT", "Quit", "FOO", "F99", "CTRL_FOO", "Ctrl+Quit", "KP_FOO",
                     "SPACE", "NUMENTER", "FOCUS_IN"):
            self.assertIsNone(name(text), text)

    def test_the_short_forms_and_the_caret_form(self):
        name = App._hotkey_name
        self.assertEqual(name("Esc"), "ESCAPE")
        self.assertEqual(name("Del"), "DELETE")
        self.assertEqual(name("Ins"), "INSERT")
        self.assertEqual(name("Ctrl+Del"), "CTRL_DELETE")
        self.assertEqual(name("^O"), "CTRL_O")
        self.assertEqual(name("^o"), "CTRL_O")
        self.assertEqual(name("^C"), "CTRL_C")
        self.assertEqual(name("^I"), "TAB")                 # what that byte is
        self.assertEqual(name("^M"), "ENTER")
        self.assertEqual(name("^["), "ESCAPE")
        for text in ("^", "^1", "^OO", "^ "):
            self.assertIsNone(name(text), text)

    def test_every_key_text_reads_back_as_its_key(self):
        """What ``key_text`` shows for a key is what a press sends."""
        names = ["F1", "F12", "UP", "CTRL_UP", "SHIFT_F6", "CTRL_SHIFT_K", "ALT_x", "ALT_X",
                 "CTRL_K", "BACKTAB", "SHIFT_TAB", "ENTER", "ESCAPE", "DELETE", "INSERT",
                 "PGUP", "PGDN", "HOME", "END", "BACKSPACE", "TAB", "KP_PLUS", "KP_MINUS",
                 "KP_STAR", "KP_ENTER", "CTRL_KP_ENTER", "CTRL_BACKSLASH", "CTRL_ALT_DELETE",
                 "ALT_1", "CTRL_1", "CTRL_SHIFT_1", "ALT_;", "CTRL_ENTER", "ALT_ENTER",
                 "CTRL_BACKTAB", "CTRL_ALT_K", "ALT_F4", "CTRL_ALT_SHIFT_F5"]
        for key in names:
            want = "BACKTAB" if key == "SHIFT_TAB" else key
            self.assertEqual(App._hotkey_name(actions.key_text(key)), want, key)
            self.assertEqual(App._hotkey_name(want), want, key)

    def test_a_bar_written_by_hand(self):
        """The bar of a viewer: function keys, a control key in the caret
        form, short forms, a chord, a digit, a word."""
        sent = {}
        for keys in ([("F3", "View"), ("^O", "Open"), ("Esc", "Close"), ("Del", "Delete")],
                     [("Space", "Mark"), ("Enter", "Go"), ("Ctrl+K Ctrl+S", "Chord"),
                      ("1", "One"), ("Quit", "No")]):
            app, w, h = make(keys)
            h.frame()
            spans = app._hotkey_bar().spans(COLS)
            self.assertEqual(len(spans), len(keys))
            for x0, _x1, key, _label in spans:
                del w.got[:]
                press(app, x0)
                sent[key] = list(w.got)
        self.assertEqual(sent, {"F3": ["F3"], "^O": ["CTRL_O"], "Esc": ["ESCAPE"],
                                "Del": ["DELETE"], "Space": [], "Enter": ["ENTER"],
                                "Ctrl+K Ctrl+S": [], "1": [], "Quit": []})


class KeyBarStatus(unittest.TestCase):
    def test_the_status_is_drawn_at_the_right_end(self):
        app, w, h = make([("F3", "View"), ("F5", "Copy")])
        self.assertIsNone(app.hotkeys_status)
        app.hotkeys_status = "3 jobs"
        row = h.frame().row(BAR)
        self.assertEqual(row.rstrip(), " F3 View  F5 Copy" + " " * (COLS - 17 - 7) + "3 jobs")
        self.assertEqual(row[COLS - 1], " ")        # one column in
        app.hotkeys_status = lambda a: "%d cols" % a.cols
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("  80 cols"))
        app.hotkeys_status = None
        self.assertEqual(h.frame().row(BAR).rstrip(), " F3 View  F5 Copy")

    def test_the_entries_end_before_the_status(self):
        keys = [("F%d" % n, "Entry%d" % n) for n in range(1, 9)]
        app, w, h = make(keys)
        full = len(app._hotkey_bar().spans(COLS))
        app.hotkeys_status = "a status text"
        bar = app._hotkey_bar()
        spans = bar.spans(COLS)
        sx, sw = bar.status_span(COLS)
        self.assertEqual((sx, sw), (COLS - 1 - 13, 13))
        self.assertLess(len(spans), full)           # one entry gave way
        self.assertLessEqual(spans[-1][1] + bar.GAP, sx)
        row = h.frame().row(BAR)
        self.assertEqual(row[sx:sx + sw], "a status text")
        press(app, sx + 2)                          # the status is no entry
        self.assertEqual(w.got, [])

    def test_a_long_status_is_cut_at_half_the_row(self):
        bar = HotkeyBar(0, [("F1", "Help")])
        bar.status = "x" * 200
        sx, sw = bar.status_span(COLS)
        self.assertEqual((sx, sw), (COLS - 1 - 39, 39))
        self.assertEqual(bar.spans(COLS)[0][:2], (1, 8))
        bar.status = ""
        self.assertEqual(bar.status_span(COLS), (COLS, 0))
        self.assertEqual(HotkeyBar(0).status, "")

    def test_a_bar_of_its_own_keeps_its_status(self):
        bar = HotkeyBar(0, [("F1", "Help")])
        bar.status = "mine"
        app, w, h = make(bar)
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("mine"))
        app.hotkeys_status = "the app's"
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("the app's"))
        app.hotkeys_status = None                   # and gets it back
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("mine"))
        self.assertEqual(bar.status, "mine")

    def test_a_status_the_app_put_on_a_bar_goes_with_it(self):
        bar = HotkeyBar(0, [("F1", "Help")])
        app, w, h = make(bar)
        app.hotkeys_status = "busy"
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("busy"))
        app.hotkeys_status = None
        self.assertEqual(h.frame().row(BAR).rstrip(), " F1 Help")
        self.assertEqual(bar.status, "")
        app.hotkeys_status = "busy"
        h.frame()
        bar.status = "set by hand"                  # the bar's owner spoke since
        app.hotkeys_status = None
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("set by hand"))

    def test_no_status_from_none_or_an_empty_text(self):
        app, w, h = make([("F3", "View")])
        for status in (lambda a: None, lambda a: "", ""):
            app.hotkeys_status = status
            self.assertEqual(h.frame().row(BAR).rstrip(), " F3 View", status)
            self.assertEqual(app._hotkey_bar().status_span(COLS), (COLS, 0))
        app.hotkeys_status = lambda a: 0            # any other value is shown as text
        self.assertTrue(h.frame().row(BAR).rstrip().endswith(" 0"))

    def test_the_hint_of_a_keyboard_mode_takes_the_status_place(self):
        class Mode(Keys):
            kind = "keybartestmode"
            mode_hint = ""

            def mode_key(self, key, app):
                self.got.append(("mode", key))
                return key == "ESCAPE"

        app = BarApp(cols=COLS, rows=ROWS)
        app.intro = None
        app.hotkeys = [("F3", "View")]
        app.hotkeys_status = "3 jobs"
        w = app.add(Mode())
        app._focus_widget(w)
        h = Harness(app, size=(COLS, ROWS))
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("3 jobs"))
        app._dispatch("ESCAPE")
        self.assertEqual(w.got, ["ESCAPE"])         # no mode: an ordinary key
        w.mode_hint = "arrows move"
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("arrows move"))
        del w.got[:]
        escaped = []
        app.on_escape = lambda a: escaped.append(1) or True
        app.key_capture = lambda a, key: escaped.append(key) or key
        app._dispatch("ESCAPE")                     # the mode has it before the app
        app._dispatch("x")
        self.assertEqual(w.got, [("mode", "ESCAPE"), ("mode", "x"), "x"])
        self.assertEqual(escaped, ["x"])
        w.mode_hint = ""
        self.assertTrue(h.frame().row(BAR).rstrip().endswith("3 jobs"))


class HeldModifiers(unittest.TestCase):
    def test_mods_events_set_app_mods_and_reach_nobody(self):
        app, w, h = make([("F5", "Copy")])
        got = []
        app.key_capture = lambda a, k: got.append(k) or k
        app.mouse_capture = lambda a, ev: got.append(ev) or ev
        self.assertEqual(app.mods, 0)
        app._dispatch(("MODS", keyboard.MOD_SHIFT | keyboard.MOD_CTRL))
        self.assertEqual(app.mods, keyboard.MOD_SHIFT | keyboard.MOD_CTRL)
        app._dispatch(("MODS", 0))
        self.assertEqual(app.mods, 0)
        self.assertEqual(got, [])
        self.assertEqual(w.got, [])

    def test_a_change_asks_for_a_frame(self):
        app, w, h = make([("F5", "Copy")])
        h.frame()
        app._needs_paint = False
        app._dispatch(("MODS", keyboard.MOD_ALT))
        self.assertTrue(app._needs_paint)
        app._needs_paint = False
        app._dispatch(("MODS", keyboard.MOD_ALT))           # no change
        self.assertFalse(app._needs_paint)

    def test_a_bar_that_follows_the_held_keys(self):
        """Through ``app.run()``: a MODS event alone gives a new frame."""
        layers = {0: [("F5", "Copy")], keyboard.MOD_SHIFT: [("F5", "Rename")]}

        class Follows(BarApp):
            def before_frame(self):
                self.hotkeys = layers.get(self.mods, layers[0])

            def _hotkey_bar(self):
                self.before_frame()
                return BarApp._hotkey_bar(self)

        app = Follows(cols=COLS, rows=ROWS)
        app.intro = None
        app.idle_repaint = "auto"
        h = Harness(app, size=(COLS, ROWS))
        seen = [f.row(BAR).strip()
                for f in h.run([[("MODS", keyboard.MOD_SHIFT)], [("MODS", 0)]])]
        self.assertIn("F5 Rename", seen)
        self.assertEqual(seen[-1], "F5 Copy")

    def test_not_in_a_macro_and_not_in_a_dialog(self):
        app, w, h = make([("F5", "Copy")])
        app.start_macro()
        app._dispatch(("MODS", keyboard.MOD_SHIFT))
        app._dispatch("x")
        self.assertEqual(app.stop_macro(), ["x"])
        seen = []
        app.transport = FakePipe()          # the dialog paints nowhere
        app._pending.extend(["a", ("MODS", keyboard.MOD_CTRL), "ESCAPE"])

        def handle(ev):
            seen.append(ev)
            return None if ev == "ESCAPE" else App._CONTINUE

        app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["a", "ESCAPE"])             # the dialog never sees the 2-tuple
        self.assertEqual(app.mods, keyboard.MOD_CTRL)


class _Nothing:
    def __init__(self):
        self.entered = []
        self.at_enter = []              # the four switches at every enter
        self.exits = 0
        self.fail = None                # raised by the first read

    def enter(self, **kw):
        self.entered.append(kw)
        self.at_enter.append(switches())

    def exit(self):
        self.exits += 1

    def write(self, s):
        pass

    def flush(self):
        pass

    def size(self, fallback=None):
        return COLS, ROWS

    def read_events(self, timeout):
        if self.fail is not None:
            raise self.fail
        return []


class FakeTty(_Nothing, TtyTransport):
    """The real terminal's transport with nothing behind it."""


class FakePipe(_Nothing, Transport):
    """Any other transport."""


def switches():
    return (keyboard.get_extended_keys(), keyboard.get_keypad_names(),
            keyboard.get_mod_events(), keyboard.get_kitty_keys())


def set_switches(four):
    keyboard.set_extended_keys(four[0])
    keyboard.set_keypad_names(four[1])
    keyboard.set_mod_events(four[2])
    keyboard.set_kitty_keys(four[3])


OFF = (False, False, False, False)
ON = (True, True, True, True)


class KeyReports(unittest.TestCase):
    """``key_reports``: the four process-wide switches are this app's while
    it has the real terminal, and what they were before when it has not."""

    def setUp(self):
        saved = switches()
        self.addCleanup(set_switches, saved)
        set_switches(OFF)

    def begin(self, cls=App, **kw):
        tr = FakeTty()
        app = cls(cols=COLS, rows=ROWS, transport=tr, **kw)
        app.intro = None
        return app, tr, app._run_begin()

    def test_the_default_app_turns_all_four_off_and_puts_them_back(self):
        set_switches(ON)
        self.assertEqual(App.key_reports, ())
        app, tr, saved = self.begin()
        self.assertEqual(switches(), OFF)
        self.assertEqual(tr.at_enter, [OFF])            # set before the terminal is entered
        self.assertFalse(tr.entered[0].get("focus"))
        app._run_end(saved)
        self.assertEqual(switches(), ON)
        self.assertEqual(tr.exits, 1)

    def test_focus_reports_are_asked_for_with_mods_on_posix_only(self):
        """On POSIX a key let go over another window is released by the
        focus report; the Windows console says so by itself."""
        import console_ui.app as app_mod
        app, tr, saved = self.begin(key_reports="mods")
        try:
            for name, want in (("posix", True), ("nt", False)):
                app._leave_terminal()
                with mock.patch.object(app_mod.os, "name", name):
                    app._enter_terminal()
                self.assertEqual(bool(tr.entered[-1].get("focus")), want, name)
        finally:
            app._run_end(saved)
        app, tr, saved = self.begin(key_reports=("keypad", "kitty"))
        try:
            app._leave_terminal()
            with mock.patch.object(app_mod.os, "name", "posix"):
                app._enter_terminal()
            self.assertFalse(tr.entered[-1].get("focus"))       # no "mods": not asked
        finally:
            app._run_end(saved)

    def test_the_names_given_are_on_and_the_rest_off(self):
        keyboard.set_extended_keys(True)
        app, tr, saved = self.begin(key_reports=("keypad", "kitty"))
        self.assertEqual(switches(), (False, True, False, True))
        app._run_end(saved)
        self.assertEqual(switches(), (True, False, False, False))
        app, tr, saved = self.begin(key_reports="mods")
        self.assertEqual(switches(), (False, False, True, False))
        self.assertEqual(bool(tr.entered[0].get("focus")), os.name != "nt")
        app._run_end(saved)
        app, tr, saved = self.begin(key_reports=True)
        self.assertEqual(switches(), ON)
        app._run_end(saved)
        self.assertEqual(App.KEY_REPORTS, ("extended", "keypad", "mods", "kitty"))

    def test_the_class_attribute_works_too(self):
        class Far(App):
            key_reports = ("extended", "mods")

        app, tr, saved = self.begin(Far)
        self.assertEqual(switches(), (True, False, True, False))
        app._run_end(saved)
        self.assertEqual(switches(), OFF)

    def test_an_unknown_name_is_an_error_when_the_app_is_made(self):
        with self.assertRaises(ValueError):
            App(cols=COLS, rows=ROWS, transport=FakeTty(), key_reports=("kitty", "all"))
        with self.assertRaises(ValueError):
            App(cols=COLS, rows=ROWS, transport=FakeTty(), key_reports="everything")

    def test_an_unknown_name_set_later_stops_run_before_it_changes_anything(self):
        tr = FakeTty()
        app = App(cols=COLS, rows=ROWS, transport=tr)
        app.key_reports = ("kitty", "all")
        with self.assertRaises(ValueError):
            app._run_begin()
        self.assertFalse(app._running)
        self.assertFalse(app._in_run)
        self.assertEqual(tr.entered, [])
        self.assertEqual(switches(), OFF)

    def test_another_transport_leaves_the_switches_alone(self):
        keyboard.set_keypad_names(True)
        keyboard.set_kitty_keys(True)
        tr = FakePipe()
        app = App(cols=COLS, rows=ROWS, transport=tr, key_reports=("mods",))
        saved = app._run_begin()
        self.assertEqual(switches(), (False, True, False, True))
        self.assertFalse(tr.entered[0].get("focus"))
        app._run_end(saved)
        self.assertEqual(switches(), (False, True, False, True))

    def test_the_held_keys_start_at_zero_at_every_enter(self):
        app, tr, saved = self.begin(key_reports="mods")
        app.mods = keyboard.MOD_SHIFT
        app._enter_terminal()
        self.assertEqual(app.mods, 0)
        app._run_end(saved)

    def test_suspend_gives_the_switches_back_and_resume_takes_them_again(self):
        app, tr, saved = self.begin(key_reports=True)
        self.assertEqual(switches(), ON)
        with app.suspend():
            self.assertEqual(switches(), OFF)           # the program run meanwhile has its own
            self.assertEqual(tr.exits, 1)
        self.assertEqual(switches(), ON)
        self.assertEqual(tr.at_enter, [ON, ON])         # before each enter
        app._run_end(saved)
        self.assertEqual(switches(), OFF)

    def test_another_app_inside_suspend_does_not_cost_the_outer_one_its_keys(self):
        outer, tr, saved = self.begin(key_reports=True)
        with outer.suspend():
            inner, itr, isaved = self.begin()           # a default App runs meanwhile
            self.assertEqual(switches(), OFF)
            inner._run_end(isaved)
            self.assertEqual(switches(), OFF)
        self.assertEqual(switches(), ON)                # the outer app has its keys again
        outer._run_end(saved)
        self.assertEqual(switches(), OFF)

    def test_an_app_started_from_a_running_one_gives_back_what_it_found(self):
        outer, tr, saved = self.begin(key_reports=("keypad",))
        inner, itr, isaved = self.begin(key_reports=("kitty",))     # no suspend in between
        self.assertEqual(switches(), (False, False, False, True))
        inner._run_end(isaved)
        self.assertEqual(switches(), (False, True, False, False))
        outer._run_end(saved)
        self.assertEqual(switches(), OFF)

    def test_run_external_hands_the_terminal_over_without_them(self):
        app, tr, saved = self.begin(key_reports=("keypad", "kitty"))
        seen = []
        with mock.patch("subprocess.call", lambda argv, **kw: seen.append(switches()) or 7):
            self.assertEqual(app.run_external(["anything"]), 7)
        self.assertEqual(seen, [OFF])
        self.assertEqual(switches(), (False, True, False, True))
        app._run_end(saved)
        self.assertEqual(switches(), OFF)

    def test_a_prompt_after_run_finds_the_switches_as_they_were(self):
        keyboard.set_extended_keys(True)                # set by hand before
        app, tr, saved = self.begin(key_reports=True)
        app._run_end(saved)
        self.assertEqual(switches(), (True, False, False, False))
        self.assertIsNone(app._key_saved)
        self.assertFalse(app._on_tty)

    def test_an_exception_out_of_run_puts_them_back(self):
        tr = FakeTty()
        tr.fail = RuntimeError("the read failed")
        app = App(cols=COLS, rows=ROWS, transport=tr, key_reports=True)
        app.intro = None
        with self.assertRaises(RuntimeError):
            app.run()
        self.assertEqual(tr.at_enter, [ON])
        self.assertEqual(switches(), OFF)
        self.assertEqual(tr.exits, 1)
        self.assertFalse(app._in_run)

    def test_an_enter_that_fails_puts_them_back(self):
        class NoEnter(FakeTty):
            def enter(self, **kw):
                raise OSError("no terminal")

        app = App(cols=COLS, rows=ROWS, transport=NoEnter(), key_reports=True)
        with self.assertRaises(OSError):
            app._run_begin()
        self.assertEqual(switches(), OFF)
        self.assertFalse(app._running)
        self.assertFalse(app._in_run)


class KittyFallback(unittest.TestCase):
    """With "kitty" in ``key_reports`` Shift+Enter has a name of its own.
    A widget that knows only Enter still gets one."""

    def make(self, reports=("kitty",), takes=()):
        app = App(cols=COLS, rows=ROWS, key_reports=reports)
        app.intro = None

        class Takes(Keys):
            kind = "kittytesttakes"

            def on_key(self, key, app):
                self.got.append(key)
                return key in takes

        w = app.add(Takes())
        app._focus_widget(w)
        return app, w

    def test_a_name_nobody_takes_is_the_key_without_the_protocol(self):
        app, w = self.make()
        for key, plain in (("SHIFT_ENTER", "ENTER"), ("CTRL_ENTER", "ENTER"),
                           ("CTRL_SHIFT_ENTER", "ENTER"), ("CTRL_ALT_ENTER", "ALT_ENTER"),
                           ("ALT_SHIFT_ENTER", "ALT_ENTER")):
            del w.got[:]
            app._dispatch(key)
            self.assertEqual(w.got, [key, plain], key)

    def test_ctrl_tab_moves_the_focus_as_tab_does(self):
        app, w = self.make()
        other = app.add(TextInput(0, 8, 10))
        app._dispatch("CTRL_TAB")
        self.assertIs(app.focused(), other)
        app._dispatch("CTRL_BACKTAB")
        self.assertIs(app.focused(), w)

    def test_a_widget_that_takes_the_name_gets_only_that(self):
        app, w = self.make(takes=("SHIFT_ENTER",))
        app._dispatch("SHIFT_ENTER")
        self.assertEqual(w.got, ["SHIFT_ENTER"])

    def test_keys_that_are_the_same_either_way_are_left_alone(self):
        app, w = self.make()
        for key in ("ALT_ENTER", "ENTER", "CTRL_BACKSPACE", "SHIFT_ESCAPE",
                    "SHIFT_F6", "CTRL_UP"):
            del w.got[:]
            app._dispatch(key)
            self.assertEqual(w.got.count(key), 1, key)
            self.assertNotIn("ENTER" if key != "ENTER" else "TAB", w.got, key)

    def test_without_kitty_in_key_reports_nothing_changes(self):
        app, w = self.make(reports=("keypad", "extended", "mods"))
        app._dispatch("SHIFT_ENTER")
        app._dispatch("CTRL_ENTER")
        self.assertEqual(w.got, ["SHIFT_ENTER", "CTRL_ENTER"])

    def test_the_pad_enter_with_ctrl_goes_all_the_way(self):
        app, w = self.make(reports=True)
        app._dispatch("CTRL_KP_ENTER")
        self.assertEqual(w.got, ["CTRL_KP_ENTER", "CTRL_ENTER", "ENTER"])

    def test_a_dialog_gets_the_plain_key_at_once(self):
        app, w = self.make()
        seen = []
        app._pending.extend(["SHIFT_ENTER", "CTRL_TAB", "CTRL_KP_ENTER", "ALT_ENTER", "x"])

        def handle(ev):
            seen.append(ev)
            return None if ev == "x" else App._CONTINUE

        with mock.patch.object(app, "_present_if_needed", lambda force=False: None):
            app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["ENTER", "TAB", "ENTER", "ALT_ENTER", "x"])
        self.assertEqual(w.got, [])

    def test_a_dialog_without_kitty_gets_the_names(self):
        app, w = self.make(reports=())
        seen = []
        app._pending.extend(["SHIFT_ENTER", "x"])

        def handle(ev):
            seen.append(ev)
            return None if ev == "x" else App._CONTINUE

        with mock.patch.object(app, "_present_if_needed", lambda force=False: None):
            app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["SHIFT_ENTER", "x"])

    def test_a_macro_holds_the_key_once(self):
        app, w = self.make()
        app.start_macro()
        app._dispatch("SHIFT_ENTER")
        self.assertEqual(app.stop_macro(), ["SHIFT_ENTER"])

    def test_a_blocking_overlay_gets_the_plain_key_when_it_declines_the_name(self):
        class Blocker:
            def __init__(self, takes):
                self.takes, self.got = takes, []

            def blocks(self, app):
                return True

            def on_key(self, key, app):
                self.got.append(key)
                return key in self.takes

        app, w = self.make(reports=True)
        blk = Blocker(("ENTER",))
        app._blockers = [blk]
        app._dispatch("KP_ENTER")                   # the pad name, then its key
        self.assertEqual(blk.got, ["KP_ENTER", "ENTER"])
        del blk.got[:]
        app._dispatch("CTRL_KP_ENTER")              # pad, then kitty, then plain
        self.assertEqual(blk.got, ["CTRL_KP_ENTER", "CTRL_ENTER", "ENTER"])
        del blk.got[:]
        blk.takes = ("KP_PLUS",)
        app._dispatch("KP_PLUS")                    # taken as it is: nothing more
        self.assertEqual(blk.got, ["KP_PLUS"])
        del blk.got[:]
        app._dispatch("F5")                         # no plain key behind it
        self.assertEqual(blk.got, ["F5"])
        self.assertEqual(w.got, [])                 # the page got none of it
        app._blockers = []


class KeypadFallback(unittest.TestCase):
    def test_a_pad_key_nobody_takes_is_the_plain_key(self):
        app = App(cols=COLS, rows=ROWS)
        app.intro = None
        field = app.add(TextInput(0, 2, w=20))
        app._focus_widget(field)
        for k in ("1", "KP_PLUS", "2", "KP_STAR", "KP_MINUS"):
            app._dispatch(k)
        self.assertEqual(field.value, "1+2*-")

    def test_keypad_enter_presses_a_button(self):
        app = App(cols=COLS, rows=ROWS)
        app.intro = None
        hits = []
        b = app.add(Button(0, 2, "Go", on_activate=lambda a: hits.append(1)))
        app._focus_widget(b)
        app._dispatch("KP_ENTER")
        self.assertEqual(hits, [1])

    def test_a_widget_that_takes_the_pad_key_gets_only_that(self):
        app, w, h = make([("F5", "Copy")])
        w.takes = ("KP_PLUS",)
        app._dispatch("KP_PLUS")
        app._dispatch("KP_MINUS")
        self.assertEqual(w.got, ["KP_PLUS", "KP_MINUS", "-"])

    def test_an_action_bound_to_the_pad_key_wins(self):
        app, w, h = make([("F5", "Copy")])
        ran = []
        app.actions.add("test.plus", lambda t, a: ran.append(1), keys="KP_PLUS")
        app._dispatch("KP_PLUS")
        self.assertEqual(ran, [1])
        self.assertEqual(w.got, [])

    def test_key_capture_sees_the_pad_name_first(self):
        app, w, h = make([("F5", "Copy")])
        seen = []
        app.key_capture = lambda a, k: seen.append(k) or (None if k == "KP_STAR" else k)
        app._dispatch("KP_STAR")
        app._dispatch("KP_PLUS")
        self.assertEqual(seen, ["KP_STAR", "KP_PLUS", "+"])
        self.assertEqual(w.got, ["KP_PLUS", "+"])

    def test_a_dialog_gets_the_plain_key(self):
        app, w, h = make([("F5", "Copy")])
        seen = []
        app.transport = FakePipe()          # the dialog paints nowhere
        app._pending.extend(["KP_PLUS", "CTRL_KP_ENTER", "x", "KP_ENTER"])

        def handle(ev):
            seen.append(ev)
            return None if ev == "ENTER" else App._CONTINUE

        app.modal(handle, lambda scr: None)
        self.assertEqual(seen, ["+", "CTRL_ENTER", "x", "ENTER"])

    def test_a_macro_holds_the_pad_key_once(self):
        app, w, h = make([("F5", "Copy")])
        app.start_macro()
        app._dispatch("KP_PLUS")
        self.assertEqual(app.stop_macro(), ["KP_PLUS"])

    def test_other_keys_are_not_dispatched_twice(self):
        app, w, h = make([("F5", "Copy")])
        for k in ("F7", "x", "SKP_X"):
            app._dispatch(k)
        self.assertEqual(w.got, ["F7", "x", "SKP_X"])


if __name__ == "__main__":
    unittest.main()
