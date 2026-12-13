"""E2: watchable attributes (console_ui.reactive) and the Changed message."""
import datetime
import json
import os
import subprocess
import sys
import unittest

from console_ui import App
from console_ui import events
from console_ui import reactive as R
from console_ui import widgets as W
from console_ui.reactive import Watchable, reactive, watch
from console_ui.transport import PipeTransport
from console_ui.widgets import (Checkbox, CheckTable, DatePicker, ListBox,
                                RadioGroup, Select, Slider, TextInput, Toggle,
                                Widget)
from console_ui.widgets_ext import SearchInput
from console_ui.widgets_input import (CheckList, ComboBox, MaskedInput,
                                      PasswordInput, SpinBox, TextArea)
from console_ui.widgets_layout import Flex


def mkapp():
    return App(transport=PipeTransport(80, 24), cols=80, rows=24)


class Counter(Widget):
    count = reactive(0)
    quiet = reactive("", watch=False)
    watched = ("label",)

    def __init__(self):
        super().__init__(0, 0, 10, 1)
        self.label = "start"


class Model(Watchable):
    total = reactive(0)
    watched = ("name",)


class Headless(unittest.TestCase):
    def test_reactive_loads_no_ui(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONPATH"] = repo + os.pathsep + env.get("PYTHONPATH", "")
        code = ("import sys, json, console_ui.reactive\n"
                "print(json.dumps(sorted(m for m in sys.modules "
                "if m.startswith('console_ui'))))")
        out = subprocess.run([sys.executable, "-c", code], cwd=repo, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), ["console_ui", "console_ui._lazy",
                                                  "console_ui.events",
                                                  "console_ui.reactive"])


class Declarations(unittest.TestCase):
    def test_watched_sets(self):
        self.assertEqual(Counter._WATCHED, frozenset({"count", "quiet", "label"}))
        self.assertEqual(Counter._QUIET, frozenset({"quiet"}))
        self.assertEqual(Counter.count, 0)          # the marker is replaced
        self.assertEqual(R.watched_attrs(Counter()), ["count", "label"])

        class Sub(Counter):
            watched = ("extra",)

        self.assertEqual(Sub._WATCHED, frozenset({"count", "quiet", "label", "extra"}))
        self.assertEqual(Widget._WATCHED, frozenset())

    def test_builtin_declarations(self):
        want = {TextInput: "value", SearchInput: "value", PasswordInput: "value",
                ComboBox: "value", TextArea: "text", Checkbox: "checked",
                Toggle: "on", RadioGroup: "sel", Select: "sel", ListBox: "sel",
                Slider: "value", SpinBox: "value", DatePicker: "date",
                MaskedInput: "value", CheckList: "checked",
                CheckTable: "checked_rows"}
        for cls, attr in want.items():
            self.assertIn(attr, cls._WATCHED, cls.__name__)


class Watchers(unittest.TestCase):
    def test_watch_and_cancel(self):
        c = Counter()
        got = []
        h = watch(c, "count", lambda o, a, old, new: got.append((o, a, old, new)))
        c.count = 1                      # first instance write: old is the default
        c.count = 1                      # same value: nothing
        c.count = 3
        self.assertEqual(got, [(c, "count", 0, 1), (c, "count", 1, 3)])
        self.assertTrue(h.cancel())
        self.assertFalse(h.cancel())
        c.count = 4
        self.assertEqual(len(got), 2)

    def test_quiet_attribute_calls_watchers_only(self):
        c = Counter()
        got, msgs = [], []
        h = watch(c, "quiet", lambda *a: got.append(a[2:]))
        fn = c.on("changed", lambda m, a: msgs.append(m.attr))
        try:
            c.quiet = "x"
            self.assertEqual(got, [("", "x")])
            self.assertEqual(msgs, [])
        finally:
            h.cancel()
            c.off("changed", fn)

    def test_watch_undeclared_attribute_declares_it_quietly(self):
        class Plain(Widget):
            pass

        class PlainSub(Plain):
            pass

        p, q = Plain(0, 0), PlainSub(0, 0)
        got = []
        h1 = watch(p, "w", lambda *a: got.append(("p",) + a[2:]))
        h2 = watch(q, "w", lambda *a: got.append(("q",) + a[2:]))
        p.w = 5
        q.w = 7
        self.assertEqual(got, [("p", 1, 5), ("q", 1, 7)])
        self.assertIn("w", Plain._QUIET)
        self.assertIn("w", PlainSub._QUIET)
        h1.cancel()
        h2.cancel()

    def test_property_attribute(self):
        ta = TextArea(0, 0, text="one")
        got = []
        h = watch(ta, "text", lambda *a: got.append(a[2:]))
        ta.text = "two"
        ta.text = "two"                 # same text: the setter runs, no call
        h.cancel()
        self.assertEqual(got, [("one", "two")])
        self.assertEqual(ta.text, "two")

    def test_watchable_model(self):
        m = Model()
        got = []
        h = watch(m, "total", lambda o, a, old, new: got.append((a, old, new)))
        h2 = watch(m, "name", lambda o, a, old, new: got.append((a, old, new)))
        m.name = "a"                    # first assignment, no default: not reported
        m.name = "b"
        m.total = 2
        m.other = 1                     # not watched
        m.notify_changed("total")
        self.assertEqual(got, [("name", "a", "b"), ("total", 0, 2), ("total", None, 2)])
        h.cancel()
        h2.cancel()
        with self.assertRaises(TypeError):
            watch(object(), "x", lambda *a: None)

    def test_flag_follows_listeners(self):
        # other tests may leave a listener (a class with on_changed): compare
        # with the state before
        before = W._watch_on
        self.assertEqual(before, events._flag())
        c = Counter()
        h = watch(c, "count", lambda *a: None)
        self.assertTrue(W._watch_on)
        h.cancel()
        self.assertEqual(W._watch_on, before)
        app = mkapp()
        fn = app.on("changed", lambda m, a: None)
        self.assertTrue(W._watch_on)
        app.off("changed", fn)
        self.assertEqual(W._watch_on, before)


class ChangedMessages(unittest.TestCase):
    """Typing, toggling and selecting emit one Changed each, which bubbles
    to the container and the app; the callbacks still fire as before."""

    def setUp(self):
        self.app = mkapp()
        self.box = Flex(0, 0, 70, 20, children=[])
        self.app.add(self.box)
        self.msgs, self.top = [], []
        self.box.on("changed", self._got)
        self.app.on("changed", lambda m, a: self.top.append(m.attr))

    def tearDown(self):
        self.box.off("changed")
        self.app.off("changed")

    def _got(self, m, app):
        self.msgs.append((type(m.sender).__name__, m.attr, m.old, m.new))
        self.assertIs(app, self.app)

    def put(self, w):
        self.box.body.append(w)
        return w

    def test_typing_textinput_kinds(self):
        for cls in (TextInput, SearchInput, PasswordInput, ComboBox):
            del self.msgs[:]
            calls = []
            w = self.put(cls(0, 0, w=20))
            w.on_change = lambda v, a: calls.append(v)
            for k in "ab":
                self.app._focus_widget(w) or None
                w.on_key(k, self.app)
            w.on_key("BACKSPACE", self.app)
            w.on_key("LEFT", self.app)          # caret only: nothing
            name = cls.__name__
            self.assertEqual(self.msgs, [(name, "value", "", "a"), (name, "value", "a", "ab"),
                                         (name, "value", "ab", "a")], name)
            if cls is TextInput:
                self.assertEqual(calls, [])     # typing never called on_change
            else:
                self.assertEqual(calls, ["a", "ab", "a"], name)

    def test_textarea(self):
        calls = []
        ta = self.put(TextArea(0, 0, text="", on_change=lambda t, a: calls.append(t)))
        ta.on_key("x", self.app)
        ta.on_key("ENTER", self.app)
        ta.on_key("BACKSPACE", self.app)
        ta.on_key("CTRL_Z", self.app)
        self.assertEqual([m[1:] for m in self.msgs],
                         [("text", None, "x"), ("text", None, "x\n"),
                          ("text", None, "x"), ("text", None, "x\n")])
        self.assertEqual(calls, ["x", "x\n", "x", "x\n"])

    def test_toggles(self):
        cb = self.put(Checkbox(0, 0, "c"))
        tg = self.put(Toggle(0, 1))
        cb.on_key(" ", self.app)
        tg.on_key("ENTER", self.app)
        cb.on_click(self.app, 0, 0)
        self.assertEqual(self.msgs, [("Checkbox", "checked", False, True),
                                     ("Toggle", "on", False, True),
                                     ("Checkbox", "checked", True, False)])
        self.assertEqual(self.top, ["checked", "on", "checked"])

    def test_selecting(self):
        rg = self.put(RadioGroup(0, 0, ["a", "b"]))
        lb = self.put(ListBox(0, 0, ["a", "b", "c"], w=10, h=5))
        sl = self.put(Slider(0, 0))
        sel = self.put(Select(0, 0, ["a", "b", "c"]))
        rg.on_key("DOWN", self.app)
        lb.on_key("DOWN", self.app)
        lb.on_key("UP", self.app)
        lb.on_key("UP", self.app)               # at the top: no change
        sl.on_key("RIGHT", self.app)
        sel.on_key("c", self.app)               # typeahead
        self.assertEqual(self.msgs, [("RadioGroup", "sel", 0, 1), ("ListBox", "sel", 0, 1),
                                     ("ListBox", "sel", 1, 0), ("Slider", "value", 50, 51),
                                     ("Select", "sel", 0, 2)])

    def test_spinbox_datepicker_masked(self):
        sp = self.put(SpinBox(0, 0, value=5))
        dp = self.put(DatePicker(0, 0))
        mi = self.put(MaskedInput(0, 0, "99-99"))
        sp.on_key("UP", self.app)
        dp.date = datetime.date(2026, 1, 2)
        mi.on_key("1", self.app)
        self.assertEqual(self.msgs[0], ("SpinBox", "value", 5, 6))
        self.assertEqual(self.msgs[1], ("DatePicker", "date", None, datetime.date(2026, 1, 2)))
        self.assertEqual(self.msgs[2][:2], ("MaskedInput", "value"))
        self.assertEqual(self.msgs[2][3], mi.value)
        self.assertEqual(len(self.msgs), 3)

    def test_checklist_checktable(self):
        cl = self.put(CheckList(0, 0, ["a", "b"]))
        ct = self.put(CheckTable(0, 0, [{"title": "A", "w": 4}], [["x"], ["y"]]))
        cl.on_key(" ", self.app)
        cl.check_none(self.app)
        ct.toggle(1, self.app)
        ct.check_none(self.app)
        self.assertEqual([m[:2] for m in self.msgs],
                         [("CheckList", "checked"), ("CheckList", "checked"),
                          ("CheckTable", "checked_rows"), ("CheckTable", "checked_rows")])
        self.assertEqual(self.msgs[0][3], {0})
        self.assertEqual(self.msgs[1][3], set())
        self.assertEqual(self.msgs[2][3], (["y"],))
        self.assertEqual(self.msgs[3][3], ())

    def test_constructor_and_same_value_are_silent(self):
        w = self.put(TextInput(0, 0, value="v"))
        cb = self.put(Checkbox(0, 0, "c", checked=True))
        w.value = "v"
        cb.checked = True
        self.assertEqual(self.msgs, [])

    def test_reactive_on_a_custom_widget_bubbles(self):
        c = self.put(Counter())
        c.count = 2
        c.label = "next"
        self.assertEqual(self.msgs, [("Counter", "count", 0, 2),
                                     ("Counter", "label", "start", "next")])

    def test_stop_at_the_widget(self):
        w = self.put(TextInput(0, 0))
        w.on("changed", lambda m, a: m.stop())
        w.on_key("a", self.app)
        w.off("changed")
        self.assertEqual(self.msgs, [])
        self.assertEqual(self.top, [])


if __name__ == "__main__":
    unittest.main()
