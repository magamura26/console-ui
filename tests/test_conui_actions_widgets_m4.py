"""Forms, terminal view, dialog lists and the wave-1 widgets
(TreeTable, DiffView, Wizard) on named actions: rebinding per class, the
wizard keys through key bubbling, the terminal view's forwarding."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import dialogs, i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.forms import FieldRow, LogPanel, StatusLog  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Checkbox, Label, TextInput  # noqa: E402
from console_ui.widgets_diff import DiffView  # noqa: E402
from console_ui.widgets_term import TerminalView  # noqa: E402
from console_ui.widgets_tree import TreeTable  # noqa: E402
from console_ui.widgets_wizard import Wizard  # noqa: E402
from test_conui_widgets_term import FakeSource  # noqa: E402

COLS, ROWS = 80, 24


def _app():
    a = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS))
    a.intro = None
    a._running = True
    return a


def _script(app, events):
    events = list(events)

    def loop(handle):
        for ev in events + ["ESCAPE"] * 4:
            res = handle(ev)
            if res is not app._CONTINUE:
                return res
        return None

    app._modal_loop = loop


class N(object):
    def __init__(self, name, kids=()):
        self.name, self.children = name, list(kids)


def _tree():
    roots = [N("a", [N("a1"), N("a2")]), N("b"), N("c"), N("d")]
    t = TreeTable(0, 0, 40, 8, [{"title": "Name", "w": 0}], roots,
                  cells=lambda n: (n.name,))
    return t, roots


class ActionIds(unittest.TestCase):
    def test_declared_ids_and_labels(self):
        want = {
            TreeTable: {"list.down", "list.up", "list.page_down", "list.page_up",
                        "list.home", "list.end", "tree.expand", "tree.collapse",
                        "tree.toggle", "tree.expand_all", "tree.activate",
                        "table.sort", "table.sort_next"},
            DiffView: {"list.down", "diff.next_change", "diff.prev_change",
                       "diff.toggle_mode", "diff.expand_fold", "diff.expand_all",
                       "diff.collapse_all", "diff.scroll_left", "diff.scroll_right"},
            Wizard: {"wizard.next", "wizard.back", "wizard.cancel"},
            TerminalView: {"term.page_up", "term.page_down", "term.copy_exit",
                           "term.copy_yank", "term.copy_select"},
            StatusLog: {"list.down", "list.up", "list.home", "list.end"},
        }
        for cls, ids in want.items():
            acts = {a.id: a for a in cls.key_actions()}
            self.assertTrue(ids <= set(acts), (cls, ids - set(acts)))
            for a in acts.values():
                self.assertTrue(a.label.startswith("@act."), a.id)
                self.assertNotEqual(i18n.t(a.label[1:]), a.label[1:], a.id)
        self.assertEqual(set(a.id for a in LogPanel.key_actions()),
                         set(a.id for a in StatusLog.key_actions()))


class TreeTableKeys(unittest.TestCase):
    def test_default_and_rebinding(self):
        app = _app()
        t, roots = _tree()
        app.add(t)
        app._focus_widget(t)
        app._dispatch("DOWN")
        self.assertEqual(t.sel, 1)
        app.keymap.bind("list.down", "j", kind="TreeTable")
        app._dispatch("j")
        self.assertEqual(t.sel, 2)
        app._dispatch("DOWN")
        self.assertEqual(t.sel, 2)                  # no longer bound (and moved focus)

    def test_tree_actions_rebind(self):
        app = _app()
        t, roots = _tree()
        app.add(t)
        app._focus_widget(t)
        t.sel = 0
        app.keymap.bind("tree.expand", "l")
        app._dispatch("l")
        self.assertTrue(t.is_expanded(roots[0]))
        app.keymap.bind("table.sort", "o")
        app._dispatch("o")
        self.assertEqual(t.sort_col, 0)

    def test_empty_keys_as_before(self):
        t = TreeTable(0, 0, 20, 5, [{"title": "x", "w": 0}], [])
        for k, want in (("UP", True), ("DOWN", True), ("RIGHT", True), ("HOME", False),
                        ("s", False), ("ENTER", True)):
            self.assertEqual(t.on_key(k, None), want, k)


class DiffViewKeys(unittest.TestCase):
    def test_rebind(self):
        app = _app()
        # context 3: the diff needs more rows than the view has, or there is
        # nothing to page. One change (Rust) or two (Python), both right, give
        # as few as 6 rows with context 1.
        v = DiffView(0, 0, 40, 6, ["x"] * 30, ["x"] * 15 + ["y"] + ["x"] * 14, context=3)
        app.add(v)
        app._focus_widget(v)
        app.keymap.bind("diff.toggle_mode", "t")
        app._dispatch("t")
        self.assertEqual(v.mode, "split")
        app._dispatch("m")
        self.assertEqual(v.mode, "split")
        app.keymap.bind("list.page_down", "f", kind="DiffView")
        app._dispatch("f")
        self.assertGreater(v.top, 0)

    def test_default_keys(self):
        v = DiffView(0, 0, 40, 6, ["a", "b"], ["a", "c"], context=0)
        self.assertTrue(v.on_key("m", None))
        self.assertEqual(v.mode, "split")
        self.assertTrue(v.on_key("DOWN", None))
        self.assertFalse(v.on_key("z", None))


class StatusLogKeys(unittest.TestCase):
    def test_rebind_and_unfocusable(self):
        app = _app()
        log = LogPanel(0, 0, 30, 5)
        app.add(log)
        app._focus_widget(log)
        for i in range(20):
            log.append("info", "line %d" % i)
        at = log.top
        app.keymap.bind("list.up", "k", kind="LogPanel")
        app._dispatch("k")
        self.assertEqual(log.top, at - 1)
        plain = StatusLog(0, 0, 30, 5)
        self.assertFalse(plain.on_key("UP", None))

    def test_fieldrow_forwards(self):
        app = _app()
        row = FieldRow(0, 0, 40, "Name", {"kind": "text"})
        app.add(row)
        app._focus_widget(row)
        app._dispatch("a")
        self.assertEqual(row.value, "a")


class WizardBubbling(unittest.TestCase):
    def make(self):
        app = _app()
        self.name = TextInput(0, 0, w=20)
        self.name.name = "n"
        wiz = Wizard(2, 1, 50, 14, [("A", self.name), ("B", Checkbox(0, 0, "ok")),
                                    ("C", Label(0, 0, "z"))])
        app.add(wiz)
        return app, wiz

    def test_no_key_capture_chaining(self):
        app, wiz = self.make()
        app._compose(app.screen)
        self.assertIsNone(self.name.key_capture)
        self.assertIsNone(wiz.next_btn.key_capture)
        self.assertFalse(hasattr(wiz, "KEYMAP"))

    def test_keys_reach_wizard_from_focused_child(self):
        app, wiz = self.make()
        self.assertIs(app.focused(), self.name)
        self.assertIn(wiz, app.focus_path())
        app._dispatch("CTRL_PGDN")
        self.assertEqual(wiz.index, 1)
        app._dispatch("ALT_LEFT")
        self.assertEqual(wiz.index, 0)

    def test_rebind(self):
        app, wiz = self.make()
        app.keymap.bind("wizard.next", "F8")
        app._dispatch("F8")
        self.assertEqual(wiz.index, 1)
        app._dispatch("CTRL_PGDN")
        self.assertEqual(wiz.index, 1)               # old key unbound
        app.keymap.bind("wizard.cancel", "F9")
        app._dispatch("F9")
        self.assertTrue(wiz.cancelled)


class TerminalKeys(unittest.TestCase):
    def view(self, sent):
        app = _app()
        src = FakeSource(20, 5)
        view = app.add(TerminalView(0, 0, 20, 5, source=src,
                                    sink=lambda ev: sent.append(ev) or True))
        app._focus_widget(view)
        return app, view

    KEYS = ["a", "q", "y", " ", "ENTER", "UP", "DOWN", "LEFT", "RIGHT", "PGUP", "PGDN",
            "HOME", "END", "SHIFT_UP", "SHIFT_END", "ESCAPE", "TAB", "CTRL_A", "F2", "x"]

    def test_every_key_is_still_forwarded(self):
        sent = []
        app, view = self.view(sent)
        for k in self.KEYS:
            view.on_key(k, app)
        self.assertEqual(sent, self.KEYS)

    def test_view_keys_and_copy_mode(self):
        sent = []
        app, view = self.view(sent)
        view.on_key("SHIFT_PGUP", app)
        self.assertTrue(view.copy_mode)
        self.assertEqual(sent, [])
        view.on_key("q", app)
        self.assertFalse(view.copy_mode)

    def test_subclass_copy_key_hook_still_gets_copy_mode_keys(self):
        # conmux's CopyView overrides _copy_key (the pre-actions hook)
        got = []

        class Sub(TerminalView):
            def _copy_key(self, key, app):
                got.append(key)
                return True
        app = _app()
        view = app.add(Sub(0, 0, 20, 5, source=FakeSource(20, 5),
                           sink=lambda ev: True))
        app._focus_widget(view)
        view.enter_copy_mode()
        for k in ("y", "ESCAPE", "w", "UP"):
            view.on_key(k, app)
        self.assertEqual(got, ["y", "ESCAPE", "w", "UP"])
        self.assertTrue(view.copy_mode)               # the base actions did not run

    def test_rebind_copy_exit(self):
        sent = []
        app, view = self.view(sent)
        app.keymap.bind("term.copy_exit", "x")
        view.enter_copy_mode()
        view.on_key("q", app)                         # swallowed, no longer leaves
        self.assertTrue(view.copy_mode)
        view.on_key("x", app)
        self.assertFalse(view.copy_mode)
        self.assertEqual(sent, [])
        app.keymap.bind("term.page_up", "F7")
        view.on_key("F7", app)
        self.assertTrue(view.copy_mode)


class DialogLists(unittest.TestCase):
    def test_choose_follows_list_bindings(self):
        app = _app()
        app.keymap.bind("list.down", "j")
        app.keymap.bind("list.activate", "o")
        _script(app, ["j", "j", "o"])
        self.assertEqual(dialogs.choose(app, "t", ["a", "b", "c"]), 2)
        app.keymap.reset()
        _script(app, ["DOWN", "ENTER"])
        self.assertEqual(dialogs.choose(app, "t", ["a", "b", "c"]), 1)

    def test_popup_list_and_menu_loop(self):
        app = _app()
        app.keymap.bind("list.down", "j")
        _script(app, ["j", "ENTER"])
        self.assertEqual(app.popup_list(2, 2, None, ["a", "b", "c"]), 1)
        _script(app, ["ESCAPE"])
        self.assertIsNone(app.popup_list(2, 2, None, ["a", "b"]))

    def test_palette_uses_list_keys(self):
        app = _app()
        hit = []
        cmds = [("one", lambda a: hit.append(1)), ("two", lambda a: hit.append(2))]
        app.keymap.bind("list.down", "F6")
        _script(app, ["F6", "ENTER"])
        dialogs.command_palette(app, cmds)
        self.assertEqual(hit, [2])


if __name__ == "__main__":
    unittest.main()
