"""Tree, PropertyGrid, HexView, Tabs, Segmented, Collapsible and
ScrollView on named actions. Per class: rebinding one action makes the new key
work and frees the old one; labels exist in every language; containers keep
their keys to themselves (no key bubbling from a focused child)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import i18n  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui import widgets_data as WD  # noqa: E402
from console_ui import widgets_layout as WL  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

COLS, ROWS = 100, 40


def _app(*widgets):
    a = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS))
    a.intro = None
    a._running = True
    for w in widgets:
        a.add(w)
    return a


def _tree():
    kids = {"root": ["a", "b", "c"], "a": ["a1", "a2"], "b": [], "c": ["c1"],
            "a1": [], "a2": [], "c1": []}
    return WD.Tree(2, 2, 30, 10, roots=["root"], children=lambda n: kids[n])


class Base(unittest.TestCase):
    def tearDown(self):
        i18n.set("en")

    def rebind(self, app, aid, key, **kw):
        app.keymap.bind(aid, key, **kw)

    def press(self, app, key):
        app._dispatch(key)


class TestTree(Base):
    def test_rebind_expand(self):
        w = _tree()
        a = _app(w)
        self.assertFalse(w.is_expanded("root"))
        self.rebind(a, "tree.expand", "l")
        self.press(a, "l")
        self.assertTrue(w.is_expanded("root"))
        w.collapse("root")
        self.press(a, "RIGHT")          # the old key is free
        self.assertFalse(w.is_expanded("root"))

    def test_rebind_nav_and_collapse_and_all(self):
        w = _tree()
        a = _app(w)
        self.rebind(a, "list.down", "j")
        w.expand("root")
        self.press(a, "j")
        self.assertEqual(w.sel, 1)
        self.press(a, "DOWN")
        self.assertEqual(w.sel, 1)
        self.rebind(a, "tree.collapse", "h")
        w.sel = 0
        self.press(a, "h")
        self.assertFalse(w.is_expanded("root"))
        self.rebind(a, "tree.expand_all", "E")
        self.press(a, "E")
        self.assertTrue(w.is_expanded("a"))

    def test_rebind_activate(self):
        got = []
        w = _tree()
        w.on_activate = lambda n, app: got.append(n)
        a = _app(w)
        self.rebind(a, "tree.activate", "o")
        self.press(a, "o")
        self.assertEqual(got, ["root"])
        self.press(a, "ENTER")
        self.assertEqual(got, ["root"])

    def test_empty_tree_defaults(self):
        w = WD.Tree(0, 0, 10, 5, roots=[])
        self.assertTrue(w.on_key("DOWN", None))
        self.assertFalse(w.on_key("HOME", None))


class TestPropertyGrid(Base):
    def _grid(self):
        return WD.PropertyGrid(2, 2, 40, 6, items=[
            ("name", "x", "text"), ("enabled", True, "bool"),
            ("port", 8089, "int")])

    def test_rebind_down_and_activate(self):
        w = self._grid()
        a = _app(w)
        self.rebind(a, "list.down", "j")
        self.press(a, "j")
        self.assertEqual(w.sel, 1)
        self.press(a, "DOWN")
        self.assertEqual(w.sel, 1)
        self.rebind(a, "list.activate", "t")
        self.press(a, "t")                      # toggles the bool
        self.assertFalse(w.items[1][1])
        self.press(a, "ENTER")
        self.assertFalse(w.items[1][1])

    def test_editing_keeps_keys(self):
        w = self._grid()
        a = _app(w)
        w.on_key("ENTER", a)                    # edit the text
        self.assertTrue(w.editing)
        w.on_key("y", a)
        self.assertEqual(w._buf, "xy")
        w.on_key("DOWN", a)                     # not navigation while editing
        self.assertEqual(w.sel, 0)


class TestHexView(Base):
    def test_rebind_page_down(self):
        w = WD.HexView(2, 2, 78, 8, data=bytes(range(256)) * 2)
        a = _app(w)
        self.rebind(a, "list.page_down", "f")
        self.press(a, "f")
        self.assertGreater(w.top, 0)
        top = w.top
        self.press(a, "PGDN")
        self.assertEqual(w.top, top)
        self.press(a, "END")
        self.assertEqual(w.top, max(0, w.total_rows() - w._vis()))


class TestTabs(Base):
    def _tabs(self):
        return WL.Tabs(2, 2, 50, 10, pages=[
            ("One", [W.Button(4, 4, "b1")]), ("Two", [W.Button(4, 4, "b2")]),
            ("Three", [])])

    def test_rebind_next(self):
        w = self._tabs()
        a = _app(w)
        self.assertIs(a.focused(), w)
        self.rebind(a, "tabs.next", "]")
        self.press(a, "]")
        self.assertEqual(w.sel, 1)
        self.press(a, "RIGHT")
        self.assertEqual(w.sel, 1)
        self.press(a, "CTRL_PGDN")
        self.assertEqual(w.sel, 1)

    def test_default_keys(self):
        w = self._tabs()
        a = _app(w)
        self.press(a, "CTRL_PGDN")
        self.assertEqual(w.sel, 1)
        self.press(a, "LEFT")
        self.assertEqual(w.sel, 0)

    def test_child_focus_does_not_bubble(self):
        w = self._tabs()
        a = _app(w)
        self.press(a, "TAB")                    # into the page's button
        self.assertIsNot(a.focused(), w)
        self.press(a, "CTRL_PGDN")
        self.assertEqual(w.sel, 0)


class TestSegmented(Base):
    def test_rebind_each(self):
        w = WL.Segmented(2, 2, ["a", "b", "c"])
        a = _app(w)
        self.rebind(a, "choice.next", "n")
        self.rebind(a, "choice.last", "z")
        self.press(a, "n")
        self.assertEqual(w.sel, 1)
        self.press(a, "RIGHT")
        self.assertEqual(w.sel, 1)
        self.press(a, "z")
        self.assertEqual(w.sel, 2)
        self.rebind(a, "choice.first", "a")
        self.rebind(a, "choice.prev", "p")
        self.press(a, "p")
        self.assertEqual(w.sel, 1)
        self.press(a, "a")
        self.assertEqual(w.sel, 0)
        self.press(a, "HOME")
        self.assertEqual(w.sel, 0)

    def test_disabled_takes_nothing(self):
        w = WL.Segmented(2, 2, ["a", "b"])
        w.disabled = True
        self.assertFalse(w.on_key("RIGHT", None))


class TestCollapsible(Base):
    def _col(self):
        return WL.Collapsible(2, 2, 40, "More", children=[W.Checkbox(4, 3, "inner")])

    def test_rebind_toggle(self):
        w = self._col()
        a = _app(w)
        self.rebind(a, "tree.toggle", "t")
        self.press(a, "t")
        self.assertTrue(w.open)
        self.press(a, "ENTER")
        self.assertTrue(w.open)

    def test_rebind_expand_collapse(self):
        w = self._col()
        a = _app(w)
        self.rebind(a, "tree.expand", "l", kind="Collapsible")
        self.press(a, "l")
        self.assertTrue(w.open)
        self.press(a, "RIGHT")
        self.assertTrue(w.open)
        self.rebind(a, "tree.collapse", "h", kind="Collapsible")
        self.press(a, "LEFT")
        self.assertTrue(w.open)
        self.press(a, "h")
        self.assertFalse(w.open)

    def test_child_focus_does_not_bubble(self):
        w = self._col()
        w.set_open(True)
        a = _app(w)
        self.press(a, "TAB")
        self.assertIsNot(a.focused(), w)
        self.press(a, "LEFT")
        self.assertTrue(w.open)


class TestScrollView(Base):
    def _sv(self):
        return WL.ScrollView(2, 2, 40, 6, children=[
            W.Checkbox(1, i * 2, "row %d" % i) for i in range(8)])

    def test_rebind_page_down(self):
        # the view is not a focus stop in an App: its keys arrive through
        # on_key (a host that routes keys to it, a test)
        w = self._sv()
        a = _app(w)
        self.rebind(a, "scroll.page_down", "f")
        self.assertTrue(w.on_key("f", a))
        top = w.top
        self.assertGreater(top, 0)
        self.assertFalse(w.on_key("PGDN", a))
        self.assertEqual(w.top, top)
        self.rebind(a, "scroll.page_up", "b")
        self.assertTrue(w.on_key("b", a))
        self.assertLess(w.top, top)

    def test_direct_on_key_works_with_child_focus(self):
        w = self._sv()
        a = _app(w)
        self.press(a, "TAB")
        self.assertIsNot(a.focused(), w)
        self.assertTrue(w.on_key("PGDN", a))
        self.assertGreater(w.top, 0)


class TestLabels(unittest.TestCase):
    def tearDown(self):
        i18n.set("en")

    def test_labels_in_all_languages(self):
        classes = (WD.Tree, WD.PropertyGrid, WD.HexView, WL.Tabs, WL.Segmented,
                   WL.Collapsible, WL.ScrollView)
        for lang in ("en", "de", "es", "fr", "hu"):
            i18n.set(lang)
            for cls in classes:
                acts = cls.key_actions()
                self.assertTrue(acts, cls)
                for act in acts:
                    key = "act." + act.id
                    self.assertTrue(i18n.has(key, lang), (lang, key))
                    self.assertEqual(act.title(), i18n.t(key))
                    self.assertNotEqual(act.title(), key)

    def test_expected_ids(self):
        ids = lambda c: sorted(a.id for a in c.key_actions())  # noqa: E731
        self.assertEqual(ids(WL.Tabs), ["tabs.next", "tabs.prev"])
        self.assertEqual(ids(WL.ScrollView), ["scroll.page_down", "scroll.page_up"])
        self.assertIn("list.down", ids(WD.Tree))
        self.assertIn("tree.expand", ids(WL.Collapsible))


if __name__ == "__main__":
    unittest.main()
