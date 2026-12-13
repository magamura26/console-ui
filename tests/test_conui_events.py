"""E1: messages bubble from a widget through its parents to the app
(console_ui.events)."""
import json
import os
import subprocess
import sys
import threading
import unittest

from console_ui import App
from console_ui import events
from console_ui.events import (Activated, Changed, FocusChanged, Message,
                               Selected, Submitted)
from console_ui.forms import FieldRow
from console_ui.transport import PipeTransport
from console_ui.widgets import Button, DataTable, ListBox, Table, TextInput
from console_ui.widgets_data import Tree
from console_ui.widgets_ext import HighlightListBox, SearchInput
from console_ui.widgets_layout import Flex, Tabs
from console_ui.widgets_tree import TreeTable
from console_ui.widgets_wizard import Stepper


def mkapp():
    return App(transport=PipeTransport(80, 24), cols=80, rows=24)


class Ping(Message):
    name = "ping"


class Handlers(unittest.TestCase):
    def setUp(self):
        self.app = mkapp()
        self.leaf = Button(0, 0, "Go")
        self.mid = Flex(children=[self.leaf])
        self.top = Flex(0, 0, 60, 10, children=[self.mid])
        self.app.add(self.top)
        self.log = []

    def tearDown(self):
        for w in (self.leaf, self.mid, self.top, self.app):
            w.off("ping")
            w.off("*")
            w.off("activated")

    def rec(self, tag):
        return lambda msg, app: self.log.append((tag, msg.name, app is self.app))

    def test_order_sender_parents_app(self):
        self.app.on("ping", self.rec("app"))
        self.top.on("ping", self.rec("top"))
        self.mid.on("ping", self.rec("mid"))
        self.leaf.on("ping", self.rec("leaf"))
        self.leaf.on("ping", self.rec("leaf2"))
        msg = self.leaf.emit(Ping(self.leaf), self.app)
        self.assertEqual([t for t, _n, _a in self.log],
                         ["leaf", "leaf2", "mid", "top", "app"])
        self.assertTrue(all(a for _t, _n, a in self.log))
        self.assertTrue(msg.handled)
        self.assertFalse(msg.stopped)

    def test_stop_ends_after_the_current_stop(self):
        self.app.on("ping", self.rec("app"))
        self.top.on("ping", self.rec("top"))

        def stopper(msg, app):
            self.log.append(("mid", msg.name, True))
            msg.stop()

        self.mid.on("ping", stopper)
        self.mid.on("ping", self.rec("mid2"))
        msg = self.leaf.emit("ping", self.app)
        self.assertEqual([t for t, _n, _a in self.log], ["mid", "mid2"])
        self.assertTrue(msg.stopped)

    def test_name_with_data_and_default_app(self):
        got = []
        self.top.on("ping", lambda m, a: got.append((m.sender, m.n, a)))
        self.leaf.emit("ping", n=7)             # current app: the last built
        self.assertEqual(got, [(self.leaf, 7, self.app)])

    def test_nobody_listening_builds_nothing(self):
        self.assertIsNone(self.leaf.emit("nobody_listens_here"))
        self.assertFalse(events.listening("nobody_listens_here"))

    def test_off(self):
        fn = self.rec("top")
        self.top.on("ping_off", fn)
        self.assertTrue(events.listening("ping_off"))
        self.assertTrue(self.top.off("ping_off", fn))
        self.assertFalse(self.top.off("ping_off", fn))
        self.leaf.emit("ping_off", self.app)
        self.assertEqual(self.log, [])
        self.assertFalse(events.listening("ping_off"))

    def test_wildcard(self):
        self.app.on("*", self.rec("any"))
        self.leaf.emit("ping", self.app)
        self.leaf.emit(Activated(self.leaf), self.app)
        self.assertEqual([n for _t, n, _a in self.log], ["ping", "activated"])

    def test_class_method(self):
        seen = []

        class Box(Flex):
            def on_ping(self, msg, app):
                seen.append((self, msg.sender))

        box = Box(0, 0, 40, 5, children=[TextInput(0, 0)])
        self.app.add(box)
        child = box.body[0]
        child.emit("ping", self.app)
        self.assertEqual(seen, [(box, child)])

    def test_app_subclass_method(self):
        seen = []

        class MyApp(App):
            def on_pong(self, msg, app):
                seen.append((msg.sender, app is self))

        app = MyApp(transport=PipeTransport(80, 24), cols=80, rows=24)
        b = Button(0, 0, "x")
        app.add(b)
        b.emit("pong")
        self.assertEqual(seen, [(b, True)])

    def test_reserved_names(self):
        with self.assertRaises(ValueError):
            class Bad(Message):
                name = "key"
        with self.assertRaises(ValueError):
            self.leaf.on("ping", self.rec("x"))
            self.leaf.emit("click", self.app)

    def test_app_emit_without_sender(self):
        self.app.on("ping", self.rec("app"))
        self.app.emit("ping")
        self.assertEqual(self.log, [("app", "ping", True)])

    def test_post_message_from_a_thread(self):
        got = []
        self.top.on("ping", lambda m, a: got.append((m.sender, threading.current_thread())))
        t = threading.Thread(target=lambda: self.app.post_message(Ping(self.leaf)))
        t.start()
        t.join()
        self.assertEqual(got, [])               # queued, not delivered yet
        self.app._run_posted()
        self.assertEqual(got, [(self.leaf, threading.main_thread())])


class Paths(unittest.TestCase):
    def test_hidden_tab_page_and_fieldrow_control(self):
        app = mkapp()
        row = FieldRow(0, 0, "name", "Name", {"kind": "text"})
        other = TextInput(0, 0)
        tabs = Tabs(0, 0, 60, 10, pages=[("A", [row]), ("B", [other])])
        app.add(tabs)
        got = []
        tabs.on("ping", lambda m, a: got.append(m.sender))
        row.control.emit("ping", app)
        other.emit("ping", app)                 # on the page not shown
        self.assertEqual(got, [row.control, other])
        self.assertEqual(events.path_for(app, row.control), (row.control, row, tabs))
        tabs.off("ping")

    def test_kept_path_follows_a_move(self):
        app = mkapp()
        leaf = TextInput(0, 0)
        a = Flex(0, 0, 30, 5, children=[leaf])
        b = Flex(0, 6, 30, 5, children=[])
        app.add(a)
        app.add(b)
        self.assertEqual(events.path_for(app, leaf), (leaf, a))
        # in place, no invalidate(); a Flex shows the change at its next
        # layout (its children() are what the last layout let in)
        a.body.remove(leaf)
        b.body.append(leaf)
        app.repaint()
        self.assertEqual(events.path_for(app, leaf), (leaf, b))
        b.body.remove(leaf)
        app.repaint()
        self.assertEqual(events.path_for(app, leaf), (leaf,))

    def test_unknown_widget_gets_only_itself_and_the_app(self):
        app = mkapp()
        lone = Button(0, 0, "x")
        got = []
        app.on("ping", lambda m, a: got.append("app"))
        lone.on("ping", lambda m, a: got.append("lone"))
        lone.emit("ping", app)
        self.assertEqual(got, ["lone", "app"])
        app.off("ping")
        lone.off("ping")


class BuiltinEmits(unittest.TestCase):
    """Activated / Selected / Submitted where the callbacks fire, callback
    first and exactly once."""

    def setUp(self):
        self.app = mkapp()
        self.log = []
        for name in ("activated", "selected", "submitted"):
            self.app.on(name, self._msg)

    def tearDown(self):
        for name in ("activated", "selected", "submitted"):
            self.app.off(name)

    def _msg(self, msg, app):
        self.log.append(("msg", msg.name, type(msg.sender).__name__,
                         getattr(msg, "value", None)))

    def cb(self, tag):
        return lambda *a: self.log.append(("cb", tag, a[:-1]))

    def test_button(self):
        b = Button(0, 0, "Go", on_activate=lambda app: self.log.append(("cb", "act")))
        self.app.add(b)
        b.on_key("ENTER", self.app)
        self.assertEqual(self.log, [("cb", "act"), ("msg", "activated", "Button", None)])
        del self.log[:]
        b.disabled = True
        b.on_key("ENTER", self.app)
        self.assertEqual(self.log, [])
        b2 = Button(0, 0, "No callback")
        self.app.add(b2)
        b2.on_key(" ", self.app)
        self.assertEqual(self.log, [("msg", "activated", "Button", None)])

    def test_listbox_key_click_wheel(self):
        lb = ListBox(0, 0, ["a", "b", "c", "d"], w=20, h=6, on_select=self.cb("sel"))
        self.app.add(lb)
        lb.on_key("DOWN", self.app)
        lb.on_key("UP", self.app)
        lb.on_key("UP", self.app)               # at the top: nothing
        lb.on_click(self.app, 2, 3)
        lb.on_wheel(1, self.app)
        self.assertEqual(self.log, [
            ("cb", "sel", (1,)), ("msg", "selected", "ListBox", 1),
            ("cb", "sel", (0,)), ("msg", "selected", "ListBox", 0),
            ("cb", "sel", (2,)), ("msg", "selected", "ListBox", 2),
            ("cb", "sel", (3,)), ("msg", "selected", "ListBox", 3)])

    def test_listbox_without_callback_still_emits(self):
        lb = ListBox(0, 0, ["a", "b"], w=20, h=6)
        self.app.add(lb)
        lb.on_key("DOWN", self.app)
        self.assertEqual(self.log, [("msg", "selected", "ListBox", 1)])

    def test_table_and_datatable(self):
        for cls in (Table, DataTable):
            del self.log[:]
            if cls is Table:
                t = Table(0, 0, ["A"], [["x"], ["y"]], w=20, h=6)
            else:
                t = DataTable(0, 0, [{"title": "A", "w": 5}], [["x"], ["y"]], w=20, h=6)
            t.on_select, t.on_activate = self.cb("sel"), self.cb("act")
            self.app.add(t)
            t.on_key("DOWN", self.app)
            t.on_key("ENTER", self.app)
            self.assertEqual(self.log, [
                ("cb", "sel", (1,)), ("msg", "selected", cls.__name__, 1),
                ("cb", "act", (1,)), ("msg", "activated", cls.__name__, 1)], cls)

    def test_tree(self):
        kids = {"r": ["c1", "c2"]}
        t = Tree(0, 0, 30, 8, ["r"], children=lambda n: kids.get(n, []),
                 on_select=self.cb("sel"), on_activate=self.cb("act"))
        self.app.add(t)
        t.expand("r")
        t.on_key("DOWN", self.app)
        t.on_key("ENTER", self.app)
        self.assertEqual(self.log, [
            ("cb", "sel", ("c1",)), ("msg", "selected", "Tree", "c1"),
            ("cb", "act", ("c1",)), ("msg", "activated", "Tree", "c1")])

    def test_treetable(self):
        kids = {"r": ["c1"]}
        t = TreeTable(0, 0, 40, 8, roots=["r"], children=lambda n: kids.get(n, []),
                      on_select=self.cb("sel"), on_activate=self.cb("act"))
        self.app.add(t)
        t.expand("r")
        t.on_key("DOWN", self.app)
        t.on_key("ENTER", self.app)
        self.assertEqual(self.log, [
            ("cb", "sel", ("c1",)), ("msg", "selected", "TreeTable", "c1"),
            ("cb", "act", ("c1",)), ("msg", "activated", "TreeTable", "c1")])

    def test_highlight_listbox_and_search_input(self):
        h = HighlightListBox(0, 0, ["a", "b"], on_activate=self.cb("act"))
        s = SearchInput(0, 5, value="q", on_submit=self.cb("sub"))
        self.app.add(h)
        self.app.add(s)
        h.on_key("ENTER", self.app)
        s.on_key("ENTER", self.app)
        self.assertEqual(self.log, [
            ("cb", "act", (0,)), ("msg", "activated", "HighlightListBox", 0),
            ("cb", "sub", ("q",)), ("msg", "submitted", "SearchInput", "q")])

    def test_stepper(self):
        st = Stepper(0, 0, 40, steps=["a", "b", "c"], current=2, clickable=True,
                     on_select=self.cb("sel"))
        self.app.add(st)
        self.assertTrue(st.select(0, self.app))
        self.assertEqual(self.log, [("cb", "sel", (0,)), ("msg", "selected", "Stepper", 0)])


class Focus(unittest.TestCase):
    def test_focus_changed_once_per_move(self):
        app = mkapp()
        a, b = Button(0, 0, "A"), Button(0, 2, "B")
        app.add(a)
        app.add(b)
        got = []
        fn = app.on("focus_changed", lambda m, ap: got.append((m.sender, m.old)))
        try:
            app.repaint()
            app._dispatch("TAB")
            app.repaint()
            app.repaint()
            self.assertEqual(got, [(a, None), (b, a)])
            self.assertIsInstance(FocusChanged(b, a), Message)
        finally:
            app.off("focus_changed", fn)


class Headless(unittest.TestCase):
    def test_events_loads_no_ui(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["PYTHONPATH"] = repo + os.pathsep + env.get("PYTHONPATH", "")
        code = ("import sys, json, console_ui.events\n"
                "print(json.dumps(sorted(m for m in sys.modules "
                "if m.startswith('console_ui'))))")
        out = subprocess.run([sys.executable, "-c", code], cwd=repo, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout),
                         ["console_ui", "console_ui._lazy", "console_ui.events"])


class MessageClasses(unittest.TestCase):
    def test_names_and_fields(self):
        self.assertEqual([c.name for c in (Changed, Activated, Selected, Submitted,
                                           FocusChanged)],
                         ["changed", "activated", "selected", "submitted",
                          "focus_changed"])
        c = Changed("w", "value", 1, 2)
        self.assertEqual((c.sender, c.attr, c.old, c.new), ("w", "value", 1, 2))

        class SomethingHappened(Message):
            pass

        self.assertEqual(SomethingHappened.name, "something_happened")
        self.assertIs(events.message_class("something_happened"), SomethingHappened)
        self.assertIn("something_happened", repr(SomethingHappened(None, x=1)))


if __name__ == "__main__":
    unittest.main()
