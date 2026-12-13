"""
``console_ui.designer``: the page designer. The model (``Design``) edits a
page document; the app shows a tree, a palette, a preview and a property
grid over it.
"""
import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import designer, spec  # noqa: E402
from console_ui.designer import Design  # noqa: E402
from console_ui.screen import REVERSE  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import REGISTRY, Widget  # noqa: E402

ROOT = ("widgets", 0)


def _own_kinds():
    """The kinds the library registers (other test modules add their own)."""
    return [k for k in designer.kinds()
            if REGISTRY[k].__module__.startswith("console_ui.")]


def _kinds(design):
    return [(row.depth, row.kind, design.node(row.path).get("kind")
             if row.kind == "widget" else None) for row in design.rows()]


class TestNewPage(unittest.TestCase):
    def test_a_new_page_is_one_layout_that_fills_it(self):
        d = Design()
        self.assertEqual(len(d.doc["widgets"]), 1)
        root = d.doc["widgets"][0]
        self.assertEqual((root["kind"], root["fill"], root["orientation"]),
                         ("flex", True, "v"))
        self.assertEqual(d.selected, ROOT)
        self.assertFalse(d.dirty)
        self.assertEqual(d.check(), "")
        self.assertEqual(_kinds(d), [(0, "page", None), (1, "widget", "flex")])

    def test_the_document_is_plain_json(self):
        d = Design()
        d.add("grid")
        d.add("tabs")
        self.assertEqual(json.loads(json.dumps(d.doc)), d.doc)


class TestAdding(unittest.TestCase):
    def test_into_the_selected_container(self):
        d = Design()
        path = d.add("label")
        self.assertEqual(path, ROOT + ("children", 0))
        self.assertEqual(d.selected, path)
        self.assertEqual(d.node(path)["kind"], "label")
        self.assertTrue(d.node(path)["text"])               # something to see
        self.assertTrue(d.dirty)

    def test_after_the_selected_leaf(self):
        d = Design()
        first = d.add("label")
        second = d.add("button")
        self.assertEqual(second, ROOT + ("children", 1))
        d.select(first)
        between = d.add("checkbox")
        self.assertEqual(between, ROOT + ("children", 1))
        self.assertEqual([c["kind"] for c in d.node(ROOT)["children"]],
                         ["label", "checkbox", "button"])

    def test_onto_the_page(self):
        d = Design()
        d.select(())
        path = d.add("label")
        self.assertEqual(path, ("widgets", 1))

    def test_every_registered_kind_can_be_added(self):
        for kind in _own_kinds():
            d = Design()
            path = d.add(kind)
            self.assertIsNotNone(path, kind)
            self.assertEqual(d.node(path)["kind"], kind)
            self.assertEqual(d.check(), "", kind)
            self.assertEqual(json.loads(json.dumps(d.doc)), d.doc, kind)
        self.assertIn("flex", designer.kinds())
        self.assertNotIn("widget", designer.kinds())
        self.assertEqual(designer.kinds(), sorted(designer.kinds()))

    def test_an_unknown_kind_is_refused(self):
        d = Design()
        self.assertIsNone(d.add("no-such-kind"))
        self.assertIn("no-such-kind", d.note)
        self.assertFalse(d.dirty)

    def test_tabs_take_widgets_on_a_page(self):
        d = Design()
        tabs = d.add("tabs")
        pages = d.node(tabs)["pages"]
        self.assertEqual(len(pages), 1)
        filler = pages[0]["widgets"][0]                      # a page lays nothing out
        self.assertEqual((filler["kind"], filler["fill"]), ("flex", True))
        inside = d.add("label")                              # tabs selected
        self.assertEqual(inside, tabs + ("pages", 0, "widgets", 0, "children", 0))
        d.select(tabs)
        page = d.add_page()
        self.assertEqual(page, tabs + ("pages", 1))
        self.assertEqual(d.selected, page)
        on_second = d.add("button")
        self.assertEqual(on_second, page + ("widgets", 0, "children", 0))
        self.assertEqual(_kinds(d), [
            (0, "page", None), (1, "widget", "flex"), (2, "widget", "tabs"),
            (3, "group", None), (4, "widget", "flex"), (5, "widget", "label"),
            (3, "group", None), (4, "widget", "flex"), (5, "widget", "button")])
        self.assertEqual(d.check(), "")

    def test_a_page_without_a_layout_takes_widgets_itself(self):
        d = Design()
        tabs = d.add("tabs")
        page = tabs + ("pages", 0)
        d.select(page + ("widgets", 0))
        d.remove()                                           # the filling flex
        d.select(page)
        self.assertEqual(d.add("label"), page + ("widgets", 0))
        d.select(tabs)
        self.assertEqual(d.add("button"), page + ("widgets", 1))

    def test_a_scroll_view_and_a_section_start_with_a_layout(self):
        for kind in ("scrollview", "collapsible"):
            d = Design()
            host = d.add(kind)
            filler = d.node(host)["children"][0]
            self.assertEqual((filler["kind"], filler["fill"]), ("flex", True), kind)
            self.assertEqual(d.add("label"), host + ("children", 0, "children", 0), kind)
            self.assertEqual(d.check(), "", kind)

    def test_add_page_needs_tabs(self):
        d = Design()
        self.assertIsNone(d.add_page())
        self.assertTrue(d.note)

    def test_a_split_pane_has_two_places(self):
        d = Design()
        split = d.add("splitpane")
        rows = [(r.kind, r.path[-1]) for r in d.rows() if r.path[:-1] == split]
        self.assertEqual(rows, [("slot", "first"), ("slot", "second")])
        d.select(split)
        self.assertEqual(d.add("label"), split + ("first",))
        d.select(split)
        self.assertEqual(d.add("button"), split + ("second",))
        d.select(split)
        self.assertIsNone(d.add("label"))                    # both taken
        self.assertTrue(d.note)
        d.select(split + ("first",))
        d.remove()
        self.assertIsNone(d.node(split)["first"])
        self.assertEqual(d.add("panel"), split + ("first",))     # the empty place
        self.assertEqual(d.check(), "")


class TestEditing(unittest.TestCase):
    def setUp(self):
        self.d = Design()
        self.a = self.d.add("label")
        self.b = self.d.add("button")
        self.c = self.d.add("checkbox")

    def _order(self):
        return [c["kind"] for c in self.d.node(ROOT)["children"]]

    def test_remove_selects_what_took_its_place(self):
        self.d.select(self.b)
        self.assertTrue(self.d.remove())
        self.assertEqual(self._order(), ["label", "checkbox"])
        self.assertEqual(self.d.selected, self.b)            # the checkbox moved up
        self.d.remove()
        self.assertEqual(self.d.selected, self.a)            # nothing after: the one before
        self.d.remove()
        self.assertEqual(self.d.selected, ROOT)              # none left: the parent

    def test_the_page_cannot_be_removed(self):
        self.d.select(())
        self.assertFalse(self.d.remove())
        self.assertEqual(len(self.d.doc["widgets"]), 1)

    def test_move(self):
        self.d.select(self.c)
        self.assertTrue(self.d.move(-1))
        self.assertEqual(self._order(), ["label", "checkbox", "button"])
        self.assertEqual(self.d.selected, self.b)
        self.assertTrue(self.d.move(-1))
        self.assertFalse(self.d.move(-1))                    # already first
        self.assertEqual(self._order(), ["checkbox", "label", "button"])
        self.assertTrue(self.d.move(1))
        self.assertEqual(self._order(), ["label", "checkbox", "button"])

    def test_indent_and_outdent(self):
        self.d.select(self.a)
        panel = self.d.add("flex")                           # after the label
        self.assertEqual(self._order(), ["label", "flex", "button", "checkbox"])
        self.d.select(ROOT + ("children", 2))                # the button
        self.assertTrue(self.d.indent())                     # into the flex before it
        self.assertEqual(self._order(), ["label", "flex", "checkbox"])
        inside = panel + ("children", 0)
        self.assertEqual(self.d.selected, inside)
        self.assertEqual(self.d.node(inside)["kind"], "button")
        self.assertTrue(self.d.outdent())                    # back out, after the flex
        self.assertEqual(self._order(), ["label", "flex", "button", "checkbox"])
        self.assertEqual(self.d.selected, ROOT + ("children", 2))
        self.d.select(self.a)
        self.assertFalse(self.d.indent())                    # nothing before it

    def test_copy_cut_paste(self):
        self.d.select(self.a)
        self.d.set_prop(self.a, "text", "Copied")
        self.assertTrue(self.d.copy())
        self.d.select(self.c)
        pasted = self.d.paste()
        self.assertEqual(pasted, ROOT + ("children", 3))
        self.assertEqual(self.d.node(pasted)["text"], "Copied")
        self.d.node(pasted)["text"] = "Changed"              # a copy, not the same dict
        self.assertEqual(self.d.node(self.a)["text"], "Copied")
        self.d.select(self.b)
        self.assertTrue(self.d.cut())
        self.assertEqual(self._order(), ["label", "checkbox", "label"])
        self.d.select(ROOT)
        self.assertEqual(self.d.node(self.d.paste())["kind"], "button")
        self.assertEqual(self._order(), ["label", "checkbox", "label", "button"])

    def test_undo_and_redo(self):
        before = json.dumps(self.d.doc, sort_keys=True)
        self.d.select(self.b)
        self.d.remove()
        self.d.set_prop(self.a, "text", "New")
        self.assertTrue(self.d.undo())
        self.assertEqual(self.d.node(self.a)["text"], "Label")
        self.assertTrue(self.d.undo())
        self.assertEqual(json.dumps(self.d.doc, sort_keys=True), before)
        self.assertEqual(self.d.selected, self.b)            # where it was
        self.assertTrue(self.d.redo())
        self.assertEqual(self._order(), ["label", "checkbox"])
        self.assertTrue(self.d.redo())
        self.assertEqual(self.d.node(self.a)["text"], "New")
        self.assertFalse(self.d.redo())
        self.d.undo()
        self.d.add("badge")                                  # a new edit drops the redo
        self.assertFalse(self.d.redo())

    def test_undo_goes_back_to_the_start_and_no_further(self):
        d = Design()
        self.assertFalse(d.undo())
        d.add("label")
        self.assertTrue(d.undo())
        self.assertFalse(d.undo())
        self.assertFalse(d.dirty)                            # as it was opened


class TestProperties(unittest.TestCase):
    def setUp(self):
        self.d = Design()
        self.label = self.d.add("label")

    def _prop(self, path, name):
        return [p for p in self.d.props(path) if p[0] == name][0]

    def test_the_grid_lists_what_the_class_declares(self):
        names = [p[0] for p in self.d.props(self.label)]
        for name in ("name", "x", "y", "w", "h", "text", "role", "markup"):
            self.assertIn(name, names)
        self.assertEqual(self._prop(self.label, "x")[1:], (0, "int"))
        self.assertEqual(self._prop(self.label, "markup")[1:], (False, "bool"))
        self.assertEqual(self._prop(self.label, "text")[2], "text")
        self.assertEqual(self._prop(ROOT, "orientation")[2].split(":")[0], "enum")
        self.assertNotIn("children", [p[0] for p in self.d.props(ROOT)])

    def test_text_number_bool_and_enum(self):
        self.assertEqual(self.d.set_prop(self.label, "text", "Hello"), "")
        self.assertEqual(self.d.set_prop(self.label, "x", 7), "")
        self.assertEqual(self.d.set_prop(self.label, "markup", True), "")
        self.assertEqual(self.d.set_prop(ROOT, "orientation", "h"), "")
        node = self.d.node(self.label)
        self.assertEqual((node["text"], node["x"], node["markup"]), ("Hello", 7, True))
        self.assertEqual(self.d.node(ROOT)["orientation"], "h")

    def test_lists_and_other_shapes_are_written_as_json(self):
        name, value, editor = self._prop(ROOT, "mins")
        self.assertEqual((value, editor), ("", "text"))          # None shows empty
        self.assertEqual(self._prop(ROOT, "sizes")[1], "[]")
        self.assertEqual(self.d.set_prop(ROOT, "sizes", '["auto", "1fr", 3]'), "")
        self.assertEqual(self.d.node(ROOT)["sizes"], ["auto", "1fr", 3])
        self.assertEqual(self._prop(ROOT, "sizes")[1], '["auto", "1fr", 3]')
        self.assertEqual(self.d.set_prop(ROOT, "sizes", ""), "")
        self.assertIsNone(self.d.node(ROOT)["sizes"])

    def test_bad_json_changes_nothing(self):
        before = json.dumps(self.d.doc)
        message = self.d.set_prop(ROOT, "sizes", '["auto", ')
        self.assertTrue(message)
        self.assertEqual(json.dumps(self.d.doc), before)
        self.assertTrue(self.d.undo())                           # the add, not this
        self.assertEqual(self.d.node(ROOT)["children"], [])

    def test_an_empty_text_is_none_where_none_is_the_default(self):
        self.d.set_prop(self.label, "name", "caption")
        self.d.set_prop(self.label, "name", "")
        self.assertIsNone(self.d.node(self.label)["name"])
        self.d.set_prop(self.label, "text", "")
        self.assertEqual(self.d.node(self.label)["text"], "")

    def test_a_number_that_may_be_none(self):
        spin = self.d.add("spinbox")
        self.assertEqual(self._prop(spin, "lo")[2], "text")
        self.assertEqual(self.d.set_prop(spin, "lo", "5"), "")
        self.assertEqual(self.d.node(spin)["lo"], 5)
        self.assertEqual(self.d.set_prop(spin, "lo", ""), "")
        self.assertIsNone(self.d.node(spin)["lo"])
        self.assertTrue(self.d.set_prop(spin, "lo", "five"))

    def test_an_action_is_a_name(self):
        button = self.d.add("button")
        self.assertEqual(self._prop(button, "on_activate")[1:], ("", "text"))
        self.d.set_prop(button, "on_activate", "save")
        self.assertEqual(self.d.node(button)["on_activate"], "action:save")
        self.assertEqual(self._prop(button, "on_activate")[1], "save")
        self.d.set_prop(button, "on_activate", "action:quit")
        self.assertEqual(self.d.node(button)["on_activate"], "action:quit")
        self.d.set_prop(button, "on_activate", "")
        self.assertIsNone(self.d.node(button).get("on_activate"))
        self.assertEqual(self.d.check(), "")

    def test_the_same_value_is_not_an_edit(self):
        self.d.set_prop(self.label, "text", "Same")
        marks = len(self.d._undo)
        self.d.set_prop(self.label, "text", "Same")
        self.assertEqual(len(self.d._undo), marks)

    def test_the_page_has_a_title_and_a_size(self):
        self.assertEqual([p[0] for p in self.d.props(())], ["title", "size"])
        self.assertEqual(self.d.set_prop((), "title", "Home"), "")
        self.assertEqual(self.d.set_prop((), "size", "[100, 34]"), "")
        self.assertEqual((self.d.doc["title"], self.d.doc["size"]), ("Home", [100, 34]))
        self.assertTrue(self.d.set_prop((), "size", "[100]"))
        self.d.set_prop((), "size", "")
        self.d.set_prop((), "title", "")
        self.assertNotIn("size", self.d.doc)
        self.assertNotIn("title", self.d.doc)

    def test_a_tab_page_has_a_title(self):
        tabs = self.d.add("tabs")
        page = tabs + ("pages", 0)
        self.assertEqual([p[0] for p in self.d.props(page)], ["title"])
        self.d.set_prop(page, "title", "General")
        self.assertEqual(self.d.node(tabs)["pages"][0]["title"], "General")
        label = [r.label for r in self.d.rows() if r.path == page][0]
        self.assertIn("General", label)

    def test_rows_name_what_they_are(self):
        self.d.set_prop(self.label, "text", "Search for")
        self.d.set_prop(self.label, "name", "caption")
        row = [r for r in self.d.rows() if r.path == self.label][0]
        self.assertIn("label", row.label)
        self.assertIn("caption", row.label)
        self.assertEqual(self.d.rows()[0].label, "page")


class TestFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "page.json")

    def test_save_and_load(self):
        d = Design()
        d.set_prop((), "title", "Home")
        label = d.add("label")
        d.set_prop(label, "text", "Héllo")
        self.assertTrue(d.save(self.path))
        self.assertFalse(d.dirty)
        self.assertEqual(d.path, self.path)
        with open(self.path, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.endswith("}\n"))
        self.assertIn("Héllo", text)                             # not \\u-escaped
        again = Design.load(self.path)
        self.assertEqual(again.doc, d.doc)
        self.assertFalse(again.dirty)
        self.assertEqual(len(spec.load_page(self.path)), 1)      # a page any app can load

    def test_what_the_designer_does_not_know_is_kept(self):
        doc = {"title": "T", "app_key": {"x": 1},
               "widgets": [{"kind": "button", "label": "&Save",
                            "on_activate": "action:save", "x": 2, "y": 3}]}
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        d = Design.load(self.path)
        d.set_prop(("widgets", 0), "x", 9)
        self.assertTrue(d.save(), d.note)
        with open(self.path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["app_key"], {"x": 1})
        self.assertEqual(saved["widgets"][0]["on_activate"], "action:save")
        self.assertEqual(saved["widgets"][0]["x"], 9)
        self.assertEqual(saved["widgets"][0]["y"], 3)
        self.assertNotIn("w", saved["widgets"][0])               # not filled in

    def test_a_missing_file_starts_a_new_page_there(self):
        d = Design.load(self.path)
        self.assertEqual(d.path, self.path)
        self.assertEqual(d.doc["widgets"][0]["kind"], "flex")
        self.assertFalse(os.path.exists(self.path))

    def test_a_broken_file_is_an_error(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertRaises(spec.SpecError):
            Design.load(self.path)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"widgets": [{"kind": "nosuch"}]}')
        with self.assertRaises(spec.SpecError):
            Design.load(self.path)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("[" * 5000 + "]" * 5000)
        with self.assertRaises(spec.SpecError):
            Design.load(self.path)

    def test_a_replace_that_is_refused_for_a_moment_is_tried_again(self):
        # Windows: a scanner or indexer holds a file that was just written.
        calls = []
        real = designer.os.replace

        def refused_twice(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError(13, "held by another program")
            real(src, dst)

        designer.os.replace = refused_twice
        try:
            d = Design()
            self.assertTrue(d.save(self.path), d.note)
            self.assertEqual(len(calls), 3)
            calls[:] = []
            designer.os.replace = lambda src, dst: (_ for _ in ()).throw(
                PermissionError(13, "still held"))
            d.add("label")
            real_replace = designer._replace
            designer._replace = lambda s, t: real_replace(s, t, tries=2, wait=0)
            try:
                self.assertFalse(d.save())
            finally:
                designer._replace = real_replace
            self.assertIn("cannot save", d.note)
            self.assertTrue(d.dirty)
        finally:
            designer.os.replace = real
        self.assertEqual(os.listdir(self.tmp.name), ["page.json"])

    def test_save_without_a_name_fails(self):
        d = Design()
        self.assertFalse(d.save())
        self.assertTrue(d.note)

    def test_a_failed_save_keeps_the_old_file(self):
        d = Design()
        d.save(self.path)
        d.add("label")
        d.doc["bad"] = {1, 2}                                    # not JSON
        self.assertFalse(d.save())
        self.assertTrue(d.dirty)
        self.assertEqual(len(Design.load(self.path).node(ROOT)["children"]), 0)
        self.assertEqual(os.listdir(self.tmp.name), ["page.json"])   # no temp file left

    def test_check_names_the_problem(self):
        d = Design()
        label = d.add("label")
        d.node(label)["kind"] = "labell"
        self.assertIn("labell", d.check())
        with self.assertRaises(Exception):
            d.build()

    def test_build_gives_the_live_widgets_by_path(self):
        d = Design()
        label = d.add("label")
        d.add("button")
        d.select(label)
        tabs = d.add("tabs")                                     # between the two
        inner = d.add("checkbox")                                # onto its page
        split = d.add("splitpane")                               # after the checkbox
        d.select(split)
        first = d.add("label")
        widgets, live = d.build()
        self.assertEqual(len(widgets), 1)
        self.assertIs(live[ROOT], widgets[0])
        self.assertEqual(live[label].kind, "label")
        self.assertEqual(live[tabs].kind, "tabs")
        self.assertEqual(live[inner].kind, "checkbox")
        self.assertEqual(live[split].kind, "splitpane")
        self.assertEqual(live[first].kind, "label")
        self.assertIs(live[first], live[split].first)
        self.assertEqual(live[ROOT + ("children", 2)].kind, "button")


class TestCommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _run(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = designer.main(list(argv))
        return code, out.getvalue()

    def test_check_passes_a_good_file(self):
        path = os.path.join(self.tmp.name, "good.json")
        Design().save(path)
        code, text = self._run("--check", path)
        self.assertEqual(code, 0)
        self.assertIn("1 widget", text)

    def test_check_fails_a_bad_or_missing_file(self):
        path = os.path.join(self.tmp.name, "bad.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"widgets": [{"kind": "nosuch"}]}')
        code, text = self._run("--check", path)
        self.assertEqual(code, 1)
        self.assertIn("nosuch", text)
        code, text = self._run("--check", os.path.join(self.tmp.name, "none.json"))
        self.assertEqual(code, 1)

    def test_help(self):
        code, text = self._run("--help")
        self.assertEqual(code, 0)
        self.assertIn("console_ui.designer", text)
        code, text = self._run("a.json", "b.json")
        self.assertEqual(code, 2)


# --------------------------------------------------------------------------- #
# the app
# --------------------------------------------------------------------------- #
SIZE = (130, 38)


def _frame(app):
    app._compose(app.screen)
    return app.screen


def _page(scr):
    return "\n".join("".join(c or " " for c in scr.ch[y * scr.cols:(y + 1) * scr.cols])
                     for y in range(scr.rows))


class _Exploding(Widget):
    """A widget whose draw fails: the designer has to survive it. Registered
    only while its test runs, so other tests see the library's kinds."""
    kind = "test-exploding"

    def __init__(self, x=0, y=0, w=4, h=1):
        super().__init__(x, y, w, h, focusable=False)

    def draw(self, scr, t, app, focused):
        scr.push_clip(self.x, self.y, 1, 1)                      # and leaves a clip behind
        raise RuntimeError("boom in draw")


class TestDesignerApp(unittest.TestCase):
    def setUp(self):
        self.design = Design()
        self.app = designer.build_app(self.design, *SIZE)
        self.ui = self.app.designer

    def test_the_four_panes_show(self):
        page = _page(_frame(self.app))
        for title in ("Page", "Widgets", "Preview", "Properties"):
            self.assertIn(title, page)
        self.assertIn("flex", page)                              # tree and palette
        self.assertIn("orientation", page)                       # a property
        self.assertEqual(self.ui.tree.items[0].strip(), "page")
        self.assertEqual(self.ui.palette.items, designer.kinds())

    def test_enter_on_the_palette_adds_that_kind(self):
        _frame(self.app)
        self.app._focus_widget(self.ui.palette)
        self.ui.palette.sel = designer.kinds().index("button")
        self.app._dispatch("ENTER")
        path = ROOT + ("children", 0)
        self.assertEqual(self.design.node(path)["kind"], "button")
        page = _page(_frame(self.app))
        self.assertIn("Button", page)                            # drawn in the preview
        self.assertEqual(self.ui.tree.sel, 2)                    # page, flex, button
        self.assertIn("label", [it[0] for it in self.ui.grid.items])

    def test_choosing_a_row_shows_its_properties(self):
        self.design.add("label")
        self.ui.refresh()
        _frame(self.app)
        self.app._focus_widget(self.ui.tree)
        self.app._dispatch("UP")                                 # label -> flex
        self.assertEqual(self.design.selected, ROOT)
        self.assertIn("orientation", [it[0] for it in self.ui.grid.items])
        self.app._dispatch("DOWN")
        self.assertIn("markup", [it[0] for it in self.ui.grid.items])

    def test_an_edit_in_the_grid_reaches_the_page(self):
        label = self.design.add("label")
        self.ui.refresh()
        self.ui.grid.on_change("text", "Find what", self.app)
        self.assertEqual(self.design.node(label)["text"], "Find what")
        page = _page(_frame(self.app))
        self.assertIn("Find what", page)
        self.assertIn("Find what", self.ui.tree.items[2])

    def test_a_bad_value_is_reported_and_put_back(self):
        self.ui.grid.on_change("sizes", "[oops", self.app)
        self.assertEqual(self.design.node(ROOT)["sizes"], [])
        self.assertTrue(self.app._flash)
        self.assertEqual([it[1] for it in self.ui.grid.items if it[0] == "sizes"], ["[]"])

    def test_keys(self):
        self.design.add("label")
        self.design.add("button")
        self.ui.refresh()
        self.app._dispatch("DELETE")
        self.assertEqual(len(self.design.node(ROOT)["children"]), 1)
        self.app._dispatch("CTRL_Z")
        self.assertEqual(len(self.design.node(ROOT)["children"]), 2)
        self.app._dispatch("CTRL_Y")
        self.assertEqual(len(self.design.node(ROOT)["children"]), 1)
        self.app._dispatch("CTRL_Z")
        self.app._dispatch("ALT_UP")
        self.assertEqual([c["kind"] for c in self.design.node(ROOT)["children"]],
                         ["button", "label"])
        self.app._dispatch("ALT_DOWN")
        self.assertEqual([c["kind"] for c in self.design.node(ROOT)["children"]],
                         ["label", "button"])
        _frame(self.app)

    def test_delete_inside_a_text_being_edited_is_left_alone(self):
        self.design.add("label")
        self.ui.refresh()
        _frame(self.app)
        self.app._focus_widget(self.ui.grid)
        self.ui.grid.editing = True
        self.app._dispatch("DELETE")
        self.assertEqual(len(self.design.node(ROOT)["children"]), 1)

    def test_save_writes_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.design.path = os.path.join(tmp, "out.json")
            self.design.add("label")
            self.app._dispatch("CTRL_S")
            self.assertFalse(self.design.dirty)
            self.assertEqual(len(spec.load_page(self.design.path)), 1)
            self.assertIn("out.json", self.app._flash)

    def test_the_selected_widget_is_marked_in_the_preview(self):
        label = self.design.add("label")
        self.ui.refresh()
        scr = _frame(self.app)
        live = self.ui.preview.live[label]
        at = live.y * scr.cols + live.x
        self.assertTrue(scr.at[at] & REVERSE)
        self.design.select(())
        self.ui.refresh()
        scr = _frame(self.app)
        self.assertFalse(scr.at[at] & REVERSE)

    def test_nothing_from_the_file_reaches_the_screen_as_a_control_character(self):
        esc, csi = "\x1b[2J", "\x9b31m"
        hostile = {"kind": "flex", "name": "n" + esc, "frame": "box" + esc,
                   "orientation": csi, "sizes": ["a" + csi, esc], "title": "t" + csi,
                   "tooltip": [esc], "fill": True,
                   "children": [{"kind": "label", "text": "x" + esc + csi,
                                 "role": "accent" + esc},
                                {"kind": "tabs", "pages": [
                                    {"title": "p" + esc + csi, "widgets": []}]}]}
        design = Design({"title": "T" + esc + csi, "widgets": [hostile]},
                        path=os.path.join("dir", "na" + esc + "me" + csi + ".json"))
        app = designer.build_app(design, *SIZE)
        ui = app.designer

        def bad(text):
            return [ch for ch in str(text) if ord(ch) < 32 or 127 <= ord(ch) < 160]

        for row in design.rows():
            design.select(row.path)
            ui.refresh()
            scr = _frame(app)
            for name, value, _editor in ui.grid.items:
                self.assertEqual(bad(value), [], (row.path, name))
            for item in ui.tree.items:
                self.assertEqual(bad(item), [])
            self.assertEqual(bad(app.title), [])
            self.assertEqual(bad("".join(c for c in scr.ch if c)), [], row.path)
        self.assertEqual(design.doc["widgets"][0]["name"], "n" + esc)   # the file's own

    def test_a_page_that_cannot_be_built_shows_why(self):
        label = self.design.add("label")
        self.design.node(label)["kind"] = "labell"
        self.ui.refresh()
        page = _page(_frame(self.app))
        self.assertIn("labell", page)
        self.assertTrue(self.ui.preview.error)

    def test_a_widget_that_fails_to_draw_does_not_take_the_designer_down(self):
        REGISTRY["test-exploding"] = _Exploding
        self.addCleanup(REGISTRY.pop, "test-exploding", None)
        self.assertIsNotNone(self.design.add("test-exploding"), self.design.note)
        self.ui.refresh()
        scr = _frame(self.app)
        self.assertIn("boom in draw", _page(scr))
        self.assertEqual(scr.clip_rect, (0, 0, scr.cols, scr.rows))
        self.design.undo()
        self.ui.refresh()
        self.assertNotIn("boom", _page(_frame(self.app)))

    def test_a_tab_page_holding_the_selection_is_shown(self):
        tabs = self.design.add("tabs")
        self.design.add_page()
        inner = self.design.add("label")
        self.design.set_prop(inner, "text", "On the second")
        self.ui.refresh()
        page = _page(_frame(self.app))
        self.assertEqual(self.ui.preview.live[tabs].sel, 1)
        self.assertIn("On the second", page)

    def test_quit_asks_when_there_are_changes(self):
        asked = []
        real = designer.dialogs.confirm
        designer.dialogs.confirm = lambda app, title, text, **kw: asked.append(text) or False
        try:
            self.app._running = True
            self.app._dispatch("CTRL_Q")                         # clean: quits at once
            self.assertEqual(asked, [])
            self.assertFalse(self.app._running)
            self.app._running = True
            self.design.add("label")
            self.app._dispatch("CTRL_Q")                         # answered no: stays
            self.assertEqual(len(asked), 1)
            self.assertTrue(self.app._running)
            designer.dialogs.confirm = lambda app, title, text, **kw: True
            self.app._dispatch("CTRL_Q")
            self.assertFalse(self.app._running)
        finally:
            designer.dialogs.confirm = real

    def test_it_runs_and_resizes_in_the_real_loop(self):
        frames = Harness(self.app, size=SIZE).run([
            ["DOWN"], [("RESIZE", 60, 20)], ["TAB"], [("RESIZE", 9, 4)],
            [("RESIZE", 1, 1)], [("RESIZE", 140, 40)], ["CTRL_Q"]])
        self.assertEqual((frames[-1].cols, frames[-1].rows), (140, 40))
        self.assertIn("Preview", _page(frames[-1]))

    def test_every_kind_previews_without_an_error(self):
        for kind in _own_kinds():
            design = Design()
            design.add(kind)
            app = designer.build_app(design, *SIZE)
            _frame(app)
            self.assertEqual(app.designer.preview.error, "", kind)


if __name__ == "__main__":
    unittest.main()
