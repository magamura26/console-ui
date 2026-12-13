"""E3: ChangeTracker (console_ui.reactive) on a nested form with no
per-field wiring, and the "Unsaved changes" tab of the Forms demo page."""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import App, i18n  # noqa: E402
from console_ui.forms import FieldRow  # noqa: E402
from console_ui.reactive import ChangeTracker  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Checkbox, CheckTable, ListBox, TextInput  # noqa: E402
from console_ui.widgets_input import CheckList, TextArea  # noqa: E402
from console_ui.widgets_layout import Flex, Tabs  # noqa: E402
from demo.features import forms  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402


def mkapp():
    return App(transport=PipeTransport(100, 30), cols=100, rows=30)


class NestedForm(unittest.TestCase):
    """Flex > Tabs > Flex > FieldRow (+ a page that is not shown)."""

    def setUp(self):
        self.app = mkapp()
        self.name = FieldRow(0, 0, "name", "Name", {"kind": "text"}, "Ada")
        self.admin = FieldRow(0, 0, "admin", "Admin", {"kind": "bool"}, "false")
        self.role = FieldRow(0, 0, "role", "Role",
                             {"kind": "enum", "choices": ("a", "b", "c")}, "a")
        self.notes = TextArea(0, 0, 30, 3, text="hi")
        self.notes.name = "notes"
        self.pick = CheckList(0, 0, ["x", "y"])
        self.tabs = Tabs(0, 0, 60, 12, pages=[
            ("One", [Flex(orientation="v", fill=True,
                          children=[self.name, self.admin, self.role])]),
            ("Two", [Flex(orientation="v", fill=True, children=[self.notes, self.pick])])])
        self.form = Flex(0, 0, 80, 20, orientation="v", children=[self.tabs])
        self.app.add(self.form)
        self.app.repaint()
        self.flips = []
        self.tr = ChangeTracker(self.form, self.app, on_dirty=self.flips.append)

    def tearDown(self):
        self.tr.detach()

    def type_into(self, w, text):
        for ch in text:
            w.on_key(ch, self.app)

    def test_clean_at_first(self):
        self.assertFalse(self.tr.dirty)
        self.assertEqual(self.tr.changed_fields(), [])
        # the tab strip's own sel is watched? No: Tabs is not a value widget
        self.assertNotIn("sel", self.tabs._WATCHED)

    def test_typing_makes_dirty_and_typing_back_clears(self):
        self.assertTrue(focus_on(self.app, self.name))
        self.app._dispatch("x")
        self.assertTrue(self.tr.dirty)
        f = self.tr.changed_fields()
        self.assertEqual([(x.name, x.attr, x.old, x.new) for x in f],
                         [("name", "value", "Ada", "Adax")])
        self.app._dispatch("BACKSPACE")
        self.assertFalse(self.tr.dirty)
        self.assertEqual(self.flips, [True, False])

    def test_undo_back_to_the_original_clears(self):
        ctl = self.name.control
        self.type_into(ctl, "bc")
        self.assertTrue(self.tr.dirty)
        ctl.on_key("CTRL_Z", self.app)
        self.assertEqual(ctl.value, "Ada")
        self.assertFalse(self.tr.dirty)

    def test_toggle_select_and_the_hidden_page(self):
        self.admin.control.on_key(" ", self.app)
        self.role.value = "c"
        self.notes.on_key("!", self.app)          # page "Two" is not shown
        self.pick.toggle(1, self.app)
        names = [(x.name, x.attr) for x in self.tr.changed_fields()]
        self.assertEqual(names, [("admin", "checked"), ("role", "sel"),
                                 ("notes", "text"), (None, "checked")])
        self.admin.control.on_key(" ", self.app)
        self.role.value = "a"
        self.notes.on_key("BACKSPACE", self.app)
        self.pick.toggle(1, self.app)
        self.assertFalse(self.tr.dirty)

    def test_reset_is_a_save(self):
        self.type_into(self.name.control, "!")
        self.tr.reset()
        self.assertFalse(self.tr.dirty)
        self.name.control.on_key("BACKSPACE", self.app)
        self.assertTrue(self.tr.dirty)              # differs from the new snapshot
        self.assertEqual(self.flips, [True, False, True])

    def test_revert(self):
        self.type_into(self.name.control, "zz")
        self.pick.toggle(0, self.app)
        self.notes.text = "other"
        self.assertEqual(len(self.tr.changed_fields()), 3)
        self.assertEqual(self.tr.revert(), 3)
        self.assertFalse(self.tr.dirty)
        self.assertEqual((self.name.value, self.pick.checked, self.notes.text),
                         ("Ada", set(), "hi"))

    def test_widget_added_later(self):
        late = TextInput(0, 0, value="v")
        self.tabs.pages[0][1][0].body.append(late)
        late.on_key("w", self.app)
        self.assertTrue(self.tr.dirty)
        late.on_key("BACKSPACE", self.app)
        self.assertFalse(self.tr.dirty)

    def test_detach_and_outside_widgets(self):
        other = Checkbox(0, 0, "x")
        self.app.add(other)
        other.on_key(" ", self.app)
        self.assertFalse(self.tr.dirty)              # not under the container
        self.tr.detach()
        self.name.value = "Bob"
        self.assertFalse(self.tr.dirty)

    def test_checktable_and_listbox(self):
        ct = CheckTable(0, 0, [{"title": "A", "w": 4}], [["r1"], ["r2"]])
        lb = ListBox(0, 0, ["a", "b"], w=10, h=4)
        box = Flex(0, 21, 80, 8, children=[ct, lb])
        self.app.add(box)
        tr = ChangeTracker(box, self.app)
        try:
            ct.toggle(0, self.app)
            lb.on_key("DOWN", self.app)
            self.assertEqual([x.attr for x in tr.changed_fields()], ["checked_rows", "sel"])
            ct.toggle(0, self.app)
            lb.on_key("UP", self.app)
            self.assertFalse(tr.dirty)
        finally:
            tr.detach()


class DemoTab(unittest.TestCase):
    """The Forms page's fourth tab: "unsaved changes" shown, Save clears it,
    undoing back to the original clears it."""

    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="forms")
        self.page = self.app.pm.current
        self.page.tabs.select(3, self.app)
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def widget(self, name):
        return [w for w in self.page.tracked if w.name == name][0]

    def test_unsaved_changes_save_and_undo(self):
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("no unsaved changes"))
        self.assertEqual(check.bounds_problems(self.app), [])
        name = self.widget("profile.name")
        self.assertTrue(focus_on(self.app, name))
        for ch in "!!":
            self.app._dispatch(ch)
        self.assertTrue(self.page.tracker.dirty)
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("1 unsaved change: name"))
        # Save: clean, and the saved values moved on
        self.page.tracked_save.activate(self.app)
        self.assertFalse(self.page.tracker.dirty)
        self.assertIsNotNone(check.frame(self.app).find("no unsaved changes"))
        self.assertEqual(self.page.state["tracked"]["saved"]["profile.name"],
                         "Ada Lovelace!!")
        # undo twice: back to what was saved before -> dirty against the new save
        self.app._dispatch("CTRL_Z")
        self.assertTrue(self.page.tracker.dirty)
        self.assertEqual(name.value, "Ada Lovelace")
        self.assertIsNotNone(check.frame(self.app).find("1 unsaved change: name"))
        self.app._dispatch("CTRL_Y")                 # redo: the saved value again
        self.assertFalse(self.page.tracker.dirty)
        self.assertIsNotNone(check.frame(self.app).find("no unsaved changes"))

    def test_changes_on_both_inner_pages_and_revert(self):
        role = self.widget("profile.role")
        role.value = "owner"
        level = self.widget("profile.level")
        level.on_key("RIGHT", self.app)              # on the inner page not shown
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("2 unsaved changes: role, level"))
        self.page.revert_tracked(self.app)
        self.assertEqual((role.value, level.value), ("editor", 3))
        self.assertFalse(self.page.tracker.dirty)
        self.assertIsNotNone(check.frame(self.app).find("no unsaved changes"))

    def test_typed_values_survive_a_remount(self):
        self.widget("profile.email").value = "ada@lab"
        self.app.pm.refresh()
        self.page = self.app.pm.current
        self.assertEqual(self.widget("profile.email").value, "ada@lab")
        self.assertTrue(self.page.tracker.dirty)


if __name__ == "__main__":
    unittest.main()
