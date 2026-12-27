"""The keys of TextArea, MaskedInput, SpinBox, CheckList,
TimePicker, PasswordInput, ComboBox (widgets_input) and TextView,
HighlightListBox, SearchInput (widgets_ext) are named actions: rebinding one
makes the new key work and frees the old one; labels resolve everywhere."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import actions as A  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets_ext import HighlightListBox, SearchInput, TextView  # noqa: E402
from console_ui.widgets_input import (CheckList, ComboBox, MaskedInput,  # noqa: E402
                                      PasswordInput, SpinBox, TextArea, TimePicker)

COLS, ROWS = 80, 24


def _app():
    a = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS))
    a.intro = None
    a._running = True
    return a


def _area():
    w = TextArea(1, 1, w=30, h=6, text="one two\nthree")
    w.row, w.col = 0, 3
    return w


def _area_edited():
    w = _area()
    w.on_key("x", None)
    return w


def _masked():
    w = MaskedInput(1, 1, mask="999.999", value="123.456")
    w.caret = 2
    return w


def _spin():
    return SpinBox(1, 1, value=5, lo=0, hi=20)


def _check():
    w = CheckList(1, 1, w=20, h=6, items=["a", "b", "c", "d"])
    return w


def _time():
    return TimePicker(1, 1)


def _pass():
    w = PasswordInput(1, 1, value="secret")
    return w


def _combo():
    w = ComboBox(1, 1, options=["alpha", "beta"], value="")
    w.opened = []
    w.open = lambda app: w.opened.append(1)
    return w


def _view():
    return TextView(1, 1, 20, 4, lines=["line %d" % i for i in range(40)],
                    wrap=False, highlight=["line 30"])


def _hlist():
    w = HighlightListBox(1, 1, w=20, h=5, items=["a", "b", "c"])
    w.fired = []
    w.on_activate = lambda i, app: w.fired.append(i)
    return w


def _search():
    w = SearchInput(1, 1, value="x")
    w.fired = []
    w.on_submit = lambda v, app: w.fired.append(v)
    return w


def _state(w):
    return (w.__dict__.get("row"), w.__dict__.get("col"), w.__dict__.get("caret"),
            w.__dict__.get("sel"), w.__dict__.get("seg"), w.__dict__.get("top"),
            w.__dict__.get("value"), w.__dict__.get("masked"),
            tuple(sorted(w.__dict__.get("checked", ()))), len(getattr(w, "fired", ())),
            len(getattr(w, "opened", ())), w.__dict__.get("hscroll"),
            "".join(getattr(w, "buf", ())))


# (factory, action id, default key, new key)
CASES = [
    (_area, "text.right", "RIGHT", "F9"),
    (_area, "text.select_left", "SHIFT_LEFT", "F9"),
    (_area_edited, "text.undo", "CTRL_Z", "F9"),
    (_area, "text.newline", "ENTER", "F9"),
    (_masked, "text.right", "RIGHT", "F9"),
    (_masked, "text.backspace", "BACKSPACE", "F9"),
    (_spin, "choice.increase", "UP", "F9"),
    (_spin, "choice.maximum", "END", "F9"),
    (_check, "list.down", "DOWN", "F9"),
    (_check, "list.toggle", " ", "F9"),
    (_check, "list.check_all", "a", "F9"),
    (_time, "choice.next", "RIGHT", "F9"),
    (_time, "choice.increase", "UP", "F9"),
    (_pass, "text.reveal", "CTRL_R", "F9"),
    (_combo, "choice.open", "ENTER", "F9"),
    (_view, "scroll.down", "DOWN", "F9"),
    (_view, "scroll.find_next", "n", "F9"),
    (_hlist, "list.activate", "ENTER", "F9"),
    (_search, "text.submit", "ENTER", "F9"),
]


class Rebind(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _fresh(self, make, key):
        w = make()
        app = _app()
        app.add(w)
        before = _state(w)
        return w, app, before

    def test_the_default_key_runs_the_action(self):
        for make, aid, key, _ in CASES:
            w, app, before = self._fresh(make, key)
            self.assertTrue(w.on_key(key, app), "%s %s" % (type(w).__name__, aid))
            self.assertNotEqual(_state(w), before, "%s %s" % (type(w).__name__, aid))

    def test_rebinding_gives_the_new_key_and_frees_the_old(self):
        for make, aid, key, new in CASES:
            name = "%s %s" % (make().__class__.__name__, aid)
            w, app, before = self._fresh(make, key)
            app.keymap.bind(aid, new, kind=type(w))
            self.assertIn(aid, app.keymap.ids_for(type(w), new), name)
            self.assertNotIn(aid, app.keymap.ids_for(type(w), key), name)
            self.assertTrue(w.on_key(new, app), name)
            moved = _state(w)
            self.assertNotEqual(moved, before, name)
            w2, app2, _ = self._fresh(make, key)
            app2.keymap.bind(aid, new, kind=type(w2))
            w2.on_key(key, app2)
            self.assertEqual(_state(w2), before, name + " old key still works")

    def test_unbinding_turns_the_key_off(self):
        w, app, before = self._fresh(_check, "DOWN")
        app.keymap.unbind("list.down", kind=CheckList)
        self.assertFalse(w.on_key("DOWN", app))
        self.assertEqual(_state(w), before)

    def test_free_typing_stays(self):
        a = _app()
        for make, ch, field in ((_area, "z", "lines"), (_masked, "9", "buf"),
                                (_spin, "7", "_text"), (_pass, "q", "value"),
                                (_search, "q", "value")):
            w = make()
            a.add(w)
            self.assertTrue(w.on_key(ch, a), type(w).__name__)

    def test_spinbox_home_end_need_a_bound(self):
        w = SpinBox(1, 1, value=5)
        self.assertFalse(w.on_key("HOME", None))
        self.assertFalse(w.on_key("END", None))

    def test_textarea_read_only_keeps_navigation_only(self):
        w = _area()
        w.read_only = True
        self.assertTrue(w.on_key("RIGHT", None))
        self.assertFalse(w.on_key("BACKSPACE", None))
        self.assertFalse(w.on_key("x", None))
        self.assertEqual(w.text, "one two\nthree")

    def test_textarea_goal_column_survives_vertical_moves(self):
        w = TextArea(1, 1, w=30, h=6, text="abcdef\nab\nabcdef")
        w.row, w.col = 0, 4
        w.on_key("RIGHT", None)         # the goal column is now 5
        w.on_key("DOWN", None)
        w.on_key("DOWN", None)
        self.assertEqual((w.row, w.col), (2, 5))

    def test_text_area_highlighter_is_told_about_edits(self):
        class Hl:
            def __init__(self):
                self.inv = []

            def spans(self, i, t):
                return []

            def style(self, role):
                return None

            def invalidate(self, i):
                self.inv.append(i)

        w = _area()
        hl = Hl()
        w.highlighter = hl
        w.on_key("ENTER", None)
        self.assertTrue(hl.inv)
        hl.inv[:] = []
        w.on_key("CTRL_Z", None)
        self.assertTrue(hl.inv)

    def test_subclasses_report_changes_once(self):
        a = _app()
        got = []
        c = ComboBox(1, 1, options=["alpha"], value="", on_change=lambda v, app: got.append(v))
        a.add(c)
        c.on_key("a", a)
        self.assertEqual(got, ["a"])
        a.popup_list = lambda *x: 0
        c.on_key("ENTER", a)
        self.assertEqual(got, ["a", "alpha"])
        p = PasswordInput(1, 1, on_change=lambda v, app: got.append("p" + v))
        a.add(p)
        p.on_key("x", a)
        p.on_key("CTRL_R", a)
        self.assertEqual(got[2:], ["px"])
        self.assertTrue(p.revealed)
        s = SearchInput(1, 1, on_change=lambda v, app: got.append("s" + v))
        a.add(s)
        s.on_key("y", a)
        self.assertEqual(got[-1], "sy")

    def test_textview_wrap_gates_horizontal_scroll(self):
        w = _view()
        w.wrap = True
        self.assertFalse(w.on_key("RIGHT", None))
        w.wrap = False
        self.assertTrue(w.on_key("RIGHT", None))
        self.assertEqual(w.hscroll, 8)


class Labels(unittest.TestCase):
    CLASSES = (TextArea, MaskedInput, SpinBox, CheckList, TimePicker, PasswordInput,
               ComboBox, TextView, HighlightListBox, SearchInput)

    def tearDown(self):
        i18n.set("en")

    def test_every_action_has_an_i18n_label_in_every_language(self):
        for cls in self.CLASSES:
            acts = A.class_actions(cls)
            self.assertTrue(acts, cls.__name__)
            for code in ("en", "de", "es", "fr", "hu"):
                i18n.set(code)
                for aid, act in acts.items():
                    self.assertEqual(act.label, "@act." + aid, "%s %s" % (cls.__name__, aid))
                    self.assertTrue(i18n.has("act." + aid), "%s act.%s" % (code, aid))
                    self.assertNotEqual(act.title(), aid)

    def test_ids_use_the_data_contract_families(self):
        for cls in self.CLASSES:
            for aid in A.class_actions(cls):
                self.assertIn(aid.split(".")[0], ("text", "list", "choice", "scroll"), aid)


if __name__ == "__main__":
    unittest.main()
