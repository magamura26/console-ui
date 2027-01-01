"""M1: the controls of widgets.py on named actions. For every action of
Button, Checkbox, RadioGroup, Toggle, TextInput, Select, DatePicker, ListBox,
Slider, Table, DataTable and CheckTable: with the default keymap the default
key runs it; after ``app.keymap.bind(id, new_key, kind=...)`` the new key runs
it and the old key is free. Labels resolve in every language."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import (Button, Checkbox, CheckTable, DataTable,  # noqa: E402
                                DatePicker, ListBox, RadioGroup, Select, Slider,
                                Table, TextInput, Toggle)

NEW = "F8"


def _app():
    a = App(cols=80, rows=24, transport=PipeTransport(cols=80, rows=24))
    a.intro = None
    a._running = True
    return a


def _cols():
    return [{"title": "C%d" % i, "w": 8} for i in range(4)]


def _rows(n=30):
    return [["r%dc%d" % (r, c) for c in range(4)] for r in range(n)]


def _counter(w, name):
    """Replace method ``name`` of ``w`` by a call counter ``w.calls``."""
    w.calls = []
    setattr(w, name, lambda app=None, *a, **k: w.calls.append(name))
    return w


def _button():
    w = Button(0, 0, "Go")
    w.calls = []
    w.on_activate = lambda app: w.calls.append(1)
    return w


def _typed(w):
    w.on_key("a", None)         # one undo step
    return w


def _undone(w):
    _typed(w)
    w.undo()
    return w


def _text(caret=5):
    def make():
        w = TextInput(0, 0, 20, "hello world")
        w.caret = caret
        return w
    return make


def _table(cls=Table, **kw):
    def make():
        w = cls(0, 0, _cols(), _rows(), h=8, **kw)
        w.sel = 5
        return w
    return make


def _listbox():
    w = ListBox(0, 0, ["item %d" % i for i in range(30)], h=6)
    w.sel = 10
    return w


def _activate_table(cls):
    def make():
        w = cls(0, 0, _cols(), _rows(), h=8)
        w.calls = []
        w.on_activate = lambda i, app: w.calls.append(i)
        return w
    return make


def _view_table():
    w = DataTable(0, 0, _cols(), _rows(), h=8)
    w.cols[0]["views"] = [("a", str), ("b", str)]
    w.sort_col = 0
    return w


def _cell_table():
    w = DataTable(0, 0, _cols(), _rows(), h=8, select="cell")
    w.sel_col = 1
    return w


def _simple(attrs):
    return lambda w: tuple(getattr(w, a) for a in attrs)


# (class name, action id, default key, factory, state probe)
SPECS = [
    ("Button", "choice.press", "ENTER", _button, lambda w: len(w.calls)),
    ("Button", "choice.press", " ", _button, lambda w: len(w.calls)),
    ("Checkbox", "choice.toggle", " ", lambda: Checkbox(0, 0, "x"), _simple(["checked"])),
    ("Toggle", "choice.toggle", "ENTER", lambda: Toggle(0, 0), _simple(["on"])),
    ("RadioGroup", "choice.next", "DOWN", lambda: RadioGroup(0, 0, ["a", "b", "c"], 1), _simple(["sel"])),
    ("RadioGroup", "choice.next", "RIGHT", lambda: RadioGroup(0, 0, ["a", "b", "c"], 1), _simple(["sel"])),
    ("RadioGroup", "choice.prev", "UP", lambda: RadioGroup(0, 0, ["a", "b", "c"], 1), _simple(["sel"])),
    ("RadioGroup", "choice.prev", "LEFT", lambda: RadioGroup(0, 0, ["a", "b", "c"], 1), _simple(["sel"])),
    ("Select", "choice.open", "ENTER", lambda: _counter(Select(0, 0, ["a", "b"]), "open"), lambda w: len(w.calls)),
    ("Select", "choice.open", "DOWN", lambda: _counter(Select(0, 0, ["a", "b"]), "open"), lambda w: len(w.calls)),
    ("DatePicker", "choice.open", "F4", lambda: _counter(DatePicker(0, 0), "open"), lambda w: len(w.calls)),
    ("Slider", "choice.increase", "RIGHT", lambda: Slider(0, 0, 50), _simple(["value"])),
    ("Slider", "choice.decrease", "LEFT", lambda: Slider(0, 0, 50), _simple(["value"])),
    ("Slider", "choice.minimum", "HOME", lambda: Slider(0, 0, 50), _simple(["value"])),
    ("Slider", "choice.maximum", "END", lambda: Slider(0, 0, 50), _simple(["value"])),
    ("TextInput", "text.left", "LEFT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.right", "RIGHT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.home", "HOME", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.end", "END", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.word_left", "CTRL_LEFT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.word_right", "CTRL_RIGHT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_left", "SHIFT_LEFT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_right", "SHIFT_RIGHT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_home", "SHIFT_HOME", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_end", "SHIFT_END", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_word_left", "CTRL_SHIFT_LEFT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.select_word_right", "CTRL_SHIFT_RIGHT", _text(), _simple(["caret", "sel_anchor"])),
    ("TextInput", "text.undo", "CTRL_Z", lambda: _typed(_text()()), _simple(["value"])),
    ("TextInput", "text.redo", "CTRL_Y", lambda: _undone(_text()()), _simple(["value"])),
    ("TextInput", "text.backspace", "BACKSPACE", _text(), _simple(["value", "caret"])),
    ("TextInput", "text.delete", "DELETE", _text(), _simple(["value", "caret"])),
    ("ListBox", "list.down", "DOWN", _listbox, _simple(["sel"])),
    ("ListBox", "list.up", "UP", _listbox, _simple(["sel"])),
    ("ListBox", "list.home", "HOME", _listbox, _simple(["sel"])),
    ("ListBox", "list.end", "END", _listbox, _simple(["sel"])),
    ("ListBox", "list.page_down", "PGDN", _listbox, _simple(["sel"])),
    ("ListBox", "list.page_up", "PGUP", _listbox, _simple(["sel"])),
    ("Table", "list.down", "DOWN", _table(), _simple(["sel"])),
    ("Table", "list.page_up", "PGUP", _table(), _simple(["sel"])),
    ("Table", "table.activate", "ENTER", _activate_table(Table), lambda w: tuple(w.calls)),
    ("Table", "table.sort", "s", _table(), _simple(["sort_col", "sort_dir"])),
    ("DataTable", "list.end", "END", _table(DataTable), _simple(["sel"])),
    ("DataTable", "table.activate", " ", _activate_table(DataTable), lambda w: tuple(w.calls)),
    ("DataTable", "table.view", "v", _view_table, lambda w: dict(w.view_idx)),
    ("DataTable", "table.col_right", "RIGHT", _cell_table, _simple(["sel_col"])),
    ("DataTable", "table.col_left", "LEFT", _cell_table, _simple(["sel_col"])),
    ("CheckTable", "table.toggle", " ", _table(CheckTable), lambda w: (len(w._checked), w.sel)),
    ("CheckTable", "table.check_all", "a", _table(CheckTable), lambda w: len(w._checked)),
    ("CheckTable", "table.check_none", "n", lambda: _checked(), lambda w: len(w._checked)),
    ("CheckTable", "table.activate", "ENTER", _activate_table(CheckTable), lambda w: tuple(w.calls)),
]


def _checked():
    w = _table(CheckTable)()
    w.check_all(None)
    return w


class PerClass(unittest.TestCase):
    def setUp(self):
        i18n.set("en")

    def _run(self, spec, rebind):
        cls_name, aid, key, make, snap = spec
        a = _app()
        w = make()
        if rebind:
            a.keymap.bind(aid, NEW, kind=cls_name)
        a.add(w)
        before = snap(w)
        a._dispatch(NEW if rebind else key)
        return before, snap(w)

    def test_default_key_runs_the_action(self):
        for spec in SPECS:
            with self.subTest(spec=spec[:3]):
                before, after = self._run(spec, False)
                self.assertNotEqual(before, after)

    def test_rebound_key_runs_the_action(self):
        for spec in SPECS:
            with self.subTest(spec=spec[:3]):
                dflt = self._run(spec, False)
                before, after = self._run(spec, True)
                self.assertEqual(before, dflt[0])
                self.assertEqual(after, dflt[1])

    def test_old_key_is_free_after_rebinding(self):
        for cls_name, aid, key, make, snap in SPECS:
            with self.subTest(spec=(cls_name, aid, key)):
                a = _app()
                w = make()
                a.keymap.bind(aid, NEW, kind=cls_name)
                a.add(w)
                table = a.keymap.table(type(w))
                self.assertNotIn(aid, [x.id for x in table.get(key, [])])
                if key not in table:
                    # nothing else in the class uses the key: the widget ignores it
                    before = snap(w)
                    a._dispatch(key)
                    self.assertEqual(snap(w), before)

    def test_unbound_action_frees_its_keys(self):
        a = _app()
        w = _listbox()
        a.keymap.bind("list.down", None, kind="ListBox")
        a.add(w)
        a._dispatch("DOWN")
        self.assertEqual(w.sel, 10)

    def test_rebinding_one_kind_leaves_the_others(self):
        a = _app()
        lb, tb = _listbox(), _table()()
        a.keymap.bind("list.down", NEW, kind="ListBox")
        a.add(lb)
        a._dispatch("DOWN")
        self.assertEqual(lb.sel, 10)
        a2 = _app()
        a2.keymap.bind("list.down", NEW, kind="ListBox")
        a2.add(tb)
        a2._dispatch("DOWN")
        self.assertEqual(tb.sel, 6)

    def test_global_override_rebinds_every_list(self):
        a = _app()
        lb = _listbox()
        a.keymap.bind("list.down", NEW)
        a.add(lb)
        a._dispatch(NEW)
        self.assertEqual(lb.sel, 11)

    def test_on_key_still_works_without_an_app(self):
        w = _listbox()
        self.assertTrue(w.on_key("DOWN", None))
        self.assertEqual(w.sel, 11)
        t = _text()()
        self.assertTrue(t.on_key("SHIFT_LEFT", None))
        self.assertEqual((t.caret, t.sel_anchor), (4, 5))

    def test_typing_stays_free_text(self):
        a = _app()
        w = _text()()
        a.add(w)
        a._dispatch("x")
        self.assertEqual(w.value, "hellox world")
        s = Select(0, 0, ["apple", "berry"])
        a.add(s)
        s.on_key("b", a)
        self.assertEqual(s.sel, 1)

    def test_checktable_space_toggles_and_moves_when_down_is_rebound(self):
        a = _app()
        a.keymap.bind("list.down", NEW)
        w = _table(CheckTable)()
        a.add(w)
        a._dispatch(" ")
        self.assertEqual((len(w._checked), w.sel), (1, 6))

    def test_disabled_checkbox_ignores_its_key(self):
        c = Checkbox(0, 0, "x", disabled=True)
        self.assertFalse(c.on_key(" ", None))
        self.assertFalse(c.checked)

    def test_key_capture_still_sees_keys_first(self):
        a = _app()
        w = _listbox()
        a.add(w)
        seen = []
        a.key_capture = lambda app, key: seen.append(key)
        a._dispatch("DOWN")
        self.assertEqual(seen, ["DOWN"])
        self.assertEqual(w.sel, 10)


class Labels(unittest.TestCase):
    def test_every_action_label_resolves_in_every_language(self):
        classes = (Button, Checkbox, RadioGroup, Toggle, TextInput, Select, DatePicker,
                   ListBox, Slider, Table, DataTable, CheckTable)
        ids = set()
        for cls in classes:
            for act in cls.key_actions():
                ids.add(act.id)
                self.assertTrue((act.label or "").startswith("@act."), act.id)
        self.assertTrue(len(ids) > 30)
        for code in ("en", "de", "es", "fr", "hu"):
            i18n.set(code)
            for cls in classes:
                for act in cls.key_actions():
                    self.assertTrue(i18n.has("act." + act.id), "%s act.%s" % (code, act.id))
                    self.assertFalse(act.title().startswith("@"), act.id)
                    self.assertNotEqual(act.title(), "")
        i18n.set("en")

    def test_ids_use_the_contract_prefixes(self):
        for cls in (Button, Checkbox, RadioGroup, Toggle, TextInput, Select, DatePicker,
                    ListBox, Slider, Table, DataTable, CheckTable):
            for act in cls.key_actions():
                self.assertIn(act.id.split(".")[0], ("list", "table", "text", "choice"))


if __name__ == "__main__":
    unittest.main()
