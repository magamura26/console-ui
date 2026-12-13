"""
Headless tests for the page-spec loader (F2): console_ui.spec's dump_page /
load_page, pages.Page.from_spec, and — the point of this phase — a **real
JSON** round trip for every registered widget kind.

F1's tests already proved the in-memory dict round trip
(to_spec -> from_spec -> to_spec). This file proves the same thing survives
``json.dumps`` / ``json.loads``, which is a strictly harder bar: a spec may
only contain JSON types, so a raw set / bytes / datetime slipping through a
prop is a bug this file catches (it caught four when it was written).

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, never touch a real terminal.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import forms, spec, widgets, widgets_data  # noqa: F401
from console_ui import widgets_ext, widgets_input, widgets_layout  # noqa: F401
from console_ui.pages import Page, PageManager, SpecPage
from console_ui.spec import SpecError, dump_page, load_page, read_page
from console_ui.widgets import REGISTRY, Button, Label, ListBox

# The one sample instance per registered kind, reused from F1's test file
# rather than re-derived (that file's own test keeps it in sync with REGISTRY).
from test_conui_widget_protocol import samples


class FakeApp:
    """Mirrors the parts of App that PageManager touches (same shape as the
    fake in test_conui_forms.py)."""

    def __init__(self):
        self.widgets = []
        self.focus_list = []
        self.focus_idx = 0
        self.by_name = {}

    def add(self, w):
        self.widgets.append(w)
        if w.focusable and not w.disabled and not getattr(w, "hidden", False):
            self.focus_list.append(w)
        if getattr(w, "name", None):
            self.by_name[w.name] = w
        return w

    def find(self, name):
        return self.by_name.get(name)


def a_page():
    """A page that exercises every nesting shape the format has."""
    return [
        widgets.Panel(1, 1, 40, 6, "Panel"),
        widgets_layout.Tabs(1, 8, 40, 10, pages=[
            ("General", [Label(3, 10, "hi"), widgets.Toggle(3, 11, on=True)]),
            ("Advanced", [widgets.Checkbox(3, 10, "&Verbose")]),
        ], sel=1),
        widgets_layout.SplitPane(1, 19, 40, 8,
                                 first=Label(3, 20, "left"),
                                 second=ListBox(20, 20, ["a", "b"])),
        widgets_layout.Collapsible(1, 28, 40, title="More",
                                   children=[Label(3, 29, "inner")], open=True),
        forms.FieldRow(1, 32, "host", "Host", {"kind": "text"}, "cm01"),
        Button(1, 34, "&Quit"),
    ]


# ---------------------------------------------------------------------------
class DumpPageTests(unittest.TestCase):
    def test_minimal_document_is_just_widgets(self):
        self.assertEqual(dump_page([]), {"widgets": []})

    def test_page_level_keys_are_omitted_when_none(self):
        d = dump_page([], title="T")
        self.assertEqual(sorted(d), ["title", "widgets"])
        self.assertEqual(d["title"], "T")

    def test_all_page_level_keys(self):
        d = dump_page([Label(0, 0, "x")], title="T", size=(100, 34),
                      menubar=[{"title": "&Theme"}], chrome={"theme": "sy"})
        self.assertEqual(list(d), ["title", "size", "chrome", "menubar",
                                   "widgets"])
        self.assertEqual(d["size"], [100, 34])       # tuple -> list
        self.assertEqual(d["chrome"], {"theme": "sy"})
        self.assertEqual(d["menubar"], [{"title": "&Theme"}])
        self.assertEqual(d["widgets"][0]["kind"], "label")

    def test_widget_entries_are_to_spec_output_in_order(self):
        ws = [Label(0, 0, "a"), Button(0, 1, "&B")]
        self.assertEqual(dump_page(ws)["widgets"], [w.to_spec() for w in ws])

    def test_non_widget_is_rejected(self):
        with self.assertRaises(SpecError) as cm:
            dump_page([Label(0, 0, "a"), "not a widget"])
        self.assertIn("widgets[1]", str(cm.exception))

    def test_a_container_carries_its_children_not_the_page(self):
        c = widgets_layout.Collapsible(0, 0, 20, children=[Label(1, 1, "x")],
                                       open=True)
        d = dump_page([c])
        self.assertEqual(len(d["widgets"]), 1)
        self.assertEqual(d["widgets"][0]["children"][0]["kind"], "label")


# ---------------------------------------------------------------------------
class JsonRoundTripTests(unittest.TestCase):
    """dump_page -> json text -> load_page -> dump_page, for real."""

    def _round_trip(self, ws, **page):
        doc1 = dump_page(ws, **page)
        text = json.dumps(doc1)          # raises TypeError on a non-JSON prop
        doc2 = json.loads(text)
        rebuilt = load_page(doc2)
        doc3 = dump_page(rebuilt, **page)
        return doc1, doc2, doc3, rebuilt

    def test_every_registered_kind_survives_real_json(self):
        sample = samples()
        self.assertEqual(sorted(sample), sorted(REGISTRY))   # F1 keeps it so
        for kind, w in sorted(sample.items()):
            with self.subTest(kind=kind):
                try:
                    doc1, doc2, doc3, rebuilt = self._round_trip([w])
                except TypeError as e:      # not JSON-serialisable at all
                    self.fail("%s.to_spec() is not JSON-serialisable: %s"
                              % (kind, e))
                self.assertEqual(doc1, doc2,
                                 "%s dumps a non-JSON-native value" % kind)
                self.assertIsInstance(rebuilt[0], type(w))
                self.assertEqual(doc3, doc2)

    def test_every_spec_value_is_a_json_native_type(self):
        """The same bar stated positively, so a failure names the prop."""
        ok = (str, int, float, bool, type(None), list, dict)
        for kind, w in sorted(samples().items()):
            for pname, value in w.to_spec().items():
                with self.subTest(kind=kind, prop=pname):
                    self.assertIsInstance(value, ok)

    def test_the_four_awkward_props_encode_as_json(self):
        """date / time / set / bytes: the props that needed an encoding."""
        import datetime
        cases = {
            "date": (widgets.DatePicker(0, 0, date=datetime.date(2026, 9, 7)),
                     "date", "2026-09-07"),
            "time": (widgets_input.TimePicker(0, 0, seconds=True,
                                              value=datetime.time(13, 5, 9)),
                     "value", "13:05:09"),
            "set": (widgets_input.CheckList(0, 0, ["a", "b", "c"],
                                            checked=[2, 0]), "checked", [0, 2]),
            "bytes": (widgets_data.HexView(0, 0, 40, 4, b"hi\x00\xff"),
                      "data", "6869 00ff".replace(" ", "")),
        }
        for label, (w, prop, expect) in sorted(cases.items()):
            with self.subTest(case=label):
                doc1, doc2, doc3, rebuilt = self._round_trip([w])
                self.assertEqual(doc1["widgets"][0][prop], expect)
                self.assertEqual(doc3, doc2)
        # ... and the values really came back, not just the strings
        back = load_page(json.loads(json.dumps(
            dump_page([c[0] for c in cases.values()]))))
        self.assertEqual(back[0].date, datetime.date(2026, 9, 7))
        self.assertEqual(back[1].value, datetime.time(13, 5, 9))
        self.assertEqual(back[2].checked, {0, 2})
        self.assertEqual(back[3].data, b"hi\x00\xff")

    def test_a_whole_page_with_nested_containers(self):
        doc1, doc2, doc3, rebuilt = self._round_trip(
            a_page(), title="Everything", size=(100, 40),
            chrome={"theme": "syard"})
        self.assertEqual(doc3, doc2)
        self.assertEqual(doc3["title"], "Everything")
        self.assertEqual(len(rebuilt), 6)
        # per-widget equality, not object identity
        for i, w in enumerate(rebuilt):
            with self.subTest(kind=w.kind):
                self.assertEqual(w.to_spec(), doc2["widgets"][i])

    def test_nested_children_are_live_widgets_again(self):
        rebuilt = load_page(json.loads(json.dumps(dump_page(a_page()))))
        tabs, split, coll = rebuilt[1], rebuilt[2], rebuilt[3]
        self.assertEqual([t for t, _ in tabs.pages], ["General", "Advanced"])
        self.assertEqual(tabs.sel, 1)
        self.assertIsInstance(tabs.pages[0][1][1], widgets.Toggle)
        self.assertTrue(tabs.pages[0][1][1].on)
        self.assertIsInstance(split.first, Label)
        self.assertIsInstance(split.second, ListBox)
        self.assertEqual(len(coll.body), 1)
        self.assertTrue(coll.open)

    def test_page_level_keys_do_not_leak_into_the_widgets(self):
        doc = dump_page([Label(0, 0, "x")], title="T")
        self.assertNotIn("title", doc["widgets"][0])


# ---------------------------------------------------------------------------
class LoadPageSourceTests(unittest.TestCase):
    def test_accepts_a_dict(self):
        ws = load_page({"widgets": [{"kind": "label", "x": 1, "y": 2,
                                     "text": "hi"}]})
        self.assertIsInstance(ws[0], Label)
        self.assertEqual((ws[0].x, ws[0].y, ws[0].text_), (1, 2, "hi"))

    def test_accepts_a_file_path_as_str_and_as_path(self):
        doc = dump_page(a_page(), title="From disk")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "page.json"
            p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            for source in (str(p), p):
                with self.subTest(source=type(source).__name__):
                    ws = load_page(source)
                    self.assertEqual(len(ws), 6)
                    self.assertEqual(dump_page(ws, title="From disk"), doc)
            self.assertEqual(read_page(p)["title"], "From disk")

    def test_unknown_page_level_keys_are_ignored(self):
        ws = load_page({"title": "T", "size": [80, 24], "chrome": {"x": 1},
                        "menubar": [{"title": "&F"}], "app_specific": 7,
                        "widgets": [{"kind": "label", "x": 0, "y": 0}]})
        self.assertEqual(len(ws), 1)

    def test_missing_widgets_key_loads_an_empty_page(self):
        self.assertEqual(load_page({"title": "T"}), [])


# ---------------------------------------------------------------------------
class LoadPageErrorTests(unittest.TestCase):
    def test_unknown_kind_raises_a_named_error(self):
        with self.assertRaises(SpecError) as cm:
            load_page({"widgets": [{"kind": "buton", "x": 0, "y": 0}]})
        msg = str(cm.exception)
        self.assertIn("buton", msg)
        self.assertIn("widgets[0]", msg)
        self.assertIn("button", msg)          # the close-match suggestion
        self.assertIsInstance(cm.exception, ValueError)   # stays catchable

    def test_unknown_nested_kind_raises_with_its_path(self):
        doc = {"widgets": [{
            "kind": "tabs", "x": 0, "y": 0, "w": 20, "h": 8,
            "pages": [{"title": "T", "widgets": [
                {"kind": "label", "x": 1, "y": 1, "text": "ok"},
                {"kind": "nope", "x": 1, "y": 2}]}]}]}
        with self.assertRaises(SpecError) as cm:
            load_page(doc)
        self.assertIn("widgets[0].pages", str(cm.exception))
        self.assertIn("nope", str(cm.exception))

    def test_unknown_kind_inside_splitpane_raises(self):
        doc = {"widgets": [{"kind": "splitpane", "x": 0, "y": 0, "w": 20,
                            "h": 8, "first": {"kind": "nope", "x": 0, "y": 0}}]}
        with self.assertRaises(SpecError):
            load_page(doc)

    def test_a_dict_prop_named_kind_is_not_mistaken_for_a_widget(self):
        """forms.FieldRow.spec is {"kind": "text"} — a plain dict prop."""
        ws = load_page({"widgets": [{"kind": "field", "x": 0, "y": 0,
                                     "field_id": "a", "label": "A",
                                     "spec": {"kind": "text"}}]})
        self.assertIsInstance(ws[0], forms.FieldRow)

    def test_missing_kind_raises(self):
        with self.assertRaises(SpecError) as cm:
            load_page({"widgets": [{"x": 0, "y": 0}]})
        self.assertIn("'kind'", str(cm.exception))

    def test_widget_entry_must_be_an_object(self):
        with self.assertRaises(SpecError):
            load_page({"widgets": ["label"]})

    def test_widgets_must_be_a_list(self):
        with self.assertRaises(SpecError):
            load_page({"widgets": {"kind": "label"}})

    def test_bad_source_type_raises(self):
        with self.assertRaises(SpecError):
            load_page(42)

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SpecError):
                load_page(Path(tmp) / "nope.json")

    def test_invalid_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.json"
            p.write_text("{not json", encoding="utf-8")
            with self.assertRaises(SpecError) as cm:
                load_page(p)
            self.assertIn("not valid JSON", str(cm.exception))

    def test_json_that_is_not_an_object_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "arr.json"
            p.write_text("[1, 2]", encoding="utf-8")
            with self.assertRaises(SpecError):
                load_page(p)


# ---------------------------------------------------------------------------
class PropTypeTests(unittest.TestCase):
    """Minimal type validation for the numeric and bool props."""

    def test_string_for_an_int_prop_names_widget_and_index(self):
        with self.assertRaises(SpecError) as cm:
            load_page({"widgets": [{"kind": "label", "x": 0, "y": 0, "text": "a"},
                                   {"kind": "slider", "name": "vol",
                                    "x": "3", "y": 0}]})
        msg = str(cm.exception)
        self.assertIn("widgets[1]", msg)
        self.assertIn("slider", msg)
        self.assertIn("'vol'", msg)
        self.assertIn("'x'", msg)
        self.assertIn("'3'", msg)

    def test_bool_prop_rejects_non_bool(self):
        for bad in (1, "yes", None):
            with self.assertRaises(SpecError) as cm:
                load_page({"widgets": [{"kind": "checkbox", "x": 0, "y": 0,
                                        "label": "c", "checked": bad}]})
            self.assertIn("'checked'", str(cm.exception))
        with self.assertRaises(SpecError):
            load_page({"widgets": [{"kind": "label", "x": 0, "y": 0, "text": "",
                                    "hidden": "no"}]})

    def test_int_prop_rejects_bool_and_float(self):
        with self.assertRaises(SpecError):
            load_page({"widgets": [{"kind": "label", "x": True, "y": 0, "text": ""}]})
        with self.assertRaises(SpecError):
            load_page({"widgets": [{"kind": "listbox", "x": 0, "y": 0,
                                    "items": ["a"], "sel": 0.5}]})

    def test_defaults_widen_the_accepted_type(self):
        # SplitPane.ratio is declared "int" with a float default: numbers ok.
        ws = load_page({"widgets": [{"kind": "splitpane", "x": 0, "y": 0,
                                     "w": 20, "h": 8, "ratio": 0.3}]})
        self.assertAlmostEqual(ws[0].ratio, 0.3)
        # SpinBox.lo defaults to None: null stays accepted, a string does not.
        ws = load_page({"widgets": [{"kind": "spinbox", "x": 0, "y": 0,
                                     "lo": None, "hi": 9, "value": 2}]})
        self.assertIsNone(ws[0].lo)
        with self.assertRaises(SpecError):
            load_page({"widgets": [{"kind": "spinbox", "x": 0, "y": 0,
                                    "lo": "0"}]})

    def test_nested_children_are_validated_too(self):
        doc = {"widgets": [{
            "kind": "tabs", "x": 0, "y": 0, "w": 20, "h": 8,
            "pages": [{"title": "T", "widgets": [
                {"kind": "toggle", "x": 1, "y": 1, "on": "on"}]}]}]}
        with self.assertRaises(SpecError) as cm:
            load_page(doc)
        self.assertIn("widgets[0].pages", str(cm.exception))
        self.assertIn("'on'", str(cm.exception))

    def test_every_registered_kind_still_round_trips(self):
        """The validation must accept what to_spec() itself writes."""
        for kind, w in samples().items():
            with self.subTest(kind=kind):
                load_page({"widgets": [json.loads(json.dumps(w.to_spec()))]})


# ---------------------------------------------------------------------------
class ActionBindingTests(unittest.TestCase):
    DOC = {"widgets": [{"kind": "button", "x": 0, "y": 0, "label": "&Save",
                        "on_activate": "action:save"}]}

    def test_action_string_resolves_through_the_actions_mapping(self):
        def save(app):
            return "saved"

        ws = load_page(self.DOC, actions={"save": save})
        self.assertIs(ws[0].on_activate, save)

    def test_unknown_action_resolves_to_none_without_raising(self):
        self.assertIsNone(load_page(self.DOC)[0].on_activate)
        self.assertIsNone(load_page(self.DOC, actions={})[0].on_activate)
        self.assertIsNone(load_page(self.DOC, {"other": len})[0].on_activate)

    def test_registered_action_survives_a_json_round_trip(self):
        from console_ui.widgets import ACTIONS, register_action
        saved = dict(ACTIONS)
        try:
            def save(app):
                return "saved"

            register_action("save", save)
            doc = json.loads(json.dumps(
                dump_page([Button(0, 0, "&Save", on_activate=save)])))
            self.assertEqual(doc["widgets"][0]["on_activate"], "action:save")
            self.assertIs(load_page(doc, {"save": save})[0].on_activate, save)
        finally:
            ACTIONS.clear()
            ACTIONS.update(saved)

    def test_an_anonymous_callback_is_omitted_not_serialised(self):
        doc = dump_page([Button(0, 0, "&Go", on_activate=lambda a: None)])
        json.dumps(doc)              # must not raise
        self.assertNotIn("on_activate", doc["widgets"][0])


# ---------------------------------------------------------------------------
class PageFromSpecTests(unittest.TestCase):
    DOC = {"title": "Cluster", "widgets": [
        {"kind": "label", "x": 0, "y": 0, "text": "hi"},
        {"kind": "input", "name": "host", "x": 0, "y": 1, "value": "cm01"},
    ]}

    def test_returns_a_usable_page(self):
        page = Page.from_spec(self.DOC)
        self.assertIsInstance(page, Page)
        self.assertIsInstance(page, SpecPage)
        self.assertEqual(page.title, "Cluster")

    def test_title_can_be_overridden(self):
        self.assertEqual(Page.from_spec(self.DOC, title="Other").title, "Other")

    def test_title_defaults_to_empty_string(self):
        self.assertEqual(Page.from_spec({"widgets": []}).title, "")

    def test_build_returns_the_loaded_widgets(self):
        ws = Page.from_spec(self.DOC).build(FakeApp())
        self.assertEqual([w.kind for w in ws], ["label", "input"])
        self.assertEqual(ws[1].value, "cm01")

    def test_page_manager_mounts_it_like_any_other_page(self):
        app = FakeApp()
        pm = PageManager(app)
        self.assertTrue(pm.goto(Page.from_spec(self.DOC)))
        self.assertEqual(len(app.widgets), 2)
        self.assertEqual(len(app.focus_list), 1)    # Label is not focusable
        self.assertEqual(app.focus_idx, 0)
        self.assertIs(app.find("host"), app.widgets[1])

    def test_back_and_refresh_work_with_a_spec_page(self):
        app = FakeApp()
        pm = PageManager(app)
        first = Page.from_spec({"widgets": [{"kind": "label", "x": 0, "y": 0,
                                            "text": "A"}]})
        second = Page.from_spec(self.DOC)
        pm.goto(first)
        pm.goto(second)
        self.assertIs(pm.current, second)
        was = app.widgets[0]
        pm.refresh()                     # rebuilds from the spec, fresh widgets
        self.assertEqual(len(app.widgets), 2)
        self.assertIsNot(app.widgets[0], was)
        self.assertTrue(pm.back())
        self.assertIs(pm.current, first)
        self.assertEqual(len(app.widgets), 1)

    def test_actions_reach_the_rebuilt_widgets(self):
        def save(app):
            return "saved"

        page = Page.from_spec(
            {"widgets": [{"kind": "button", "x": 0, "y": 0, "label": "&S",
                          "on_activate": "action:save"}]},
            actions={"save": save})
        self.assertIs(page.build(FakeApp())[0].on_activate, save)

    def test_accepts_a_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "page.json"
            p.write_text(json.dumps(self.DOC), encoding="utf-8")
            page = Page.from_spec(p)
            self.assertEqual(page.title, "Cluster")
            self.assertEqual(len(page.build(FakeApp())), 2)

    def test_subclassing_spec_page_directly_works(self):
        class Mine(SpecPage):
            entered = 0

            def on_enter(self, app):
                type(self).entered += 1

        app = FakeApp()
        PageManager(app).goto(Mine(self.DOC))
        self.assertEqual(Mine.entered, 1)
        self.assertEqual(len(app.widgets), 2)


# ---------------------------------------------------------------------------
class DemoSpecTests(unittest.TestCase):
    """demo/forms_page.json must reproduce FormPage's screen from JSON only."""

    @staticmethod
    def _plain(spec_dict):
        """Tuples -> lists, so a Python-built spec compares to a JSON one."""
        return json.loads(json.dumps(spec_dict, default=list))

    def _pair(self):
        from demo.features import forms as demo_forms
        built = demo_forms.FormPage().build(FakeApp())
        loaded = Page.from_spec(demo_forms.SPEC_PATH,
                                actions=demo_forms.ACTIONS).build(FakeApp())
        return built, loaded

    def test_same_widgets_in_the_same_places(self):
        built, loaded = self._pair()
        self.assertEqual(len(built), len(loaded))
        for a, b in zip(built, loaded):
            with self.subTest(kind=a.kind):
                self.assertEqual((a.kind, a.x, a.y, a.w, a.h),
                                 (b.kind, b.x, b.y, b.w, b.h))

    def test_same_props_apart_from_callbacks_and_tuples(self):
        built, loaded = self._pair()
        for a, b in zip(built, loaded):
            da, db = self._plain(a.to_spec()), self._plain(b.to_spec())
            db.pop("name", None)          # the JSON names its rows for find()
            da.pop("name", None)
            with self.subTest(kind=a.kind):
                self.assertEqual(da, db)

    def test_the_json_binds_its_three_actions(self):
        _, loaded = self._pair()
        from demo.features import forms as demo_forms
        self.assertIs(loaded[6].provider, demo_forms.help_provider)
        self.assertIs(loaded[8].on_activate, demo_forms.snapshot)
        self.assertTrue(callable(loaded[9].on_activate))

    def test_the_spec_loads_headless_to_eleven_widgets(self):
        from demo.features import forms as demo_forms
        page = Page.from_spec(read_page(demo_forms.SPEC_PATH),
                              actions=demo_forms.ACTIONS)
        self.assertEqual(len(page.build(None)), 11)

    def test_the_shipped_demo_json_round_trips(self):
        from demo.features import forms as demo_forms
        doc = read_page(demo_forms.SPEC_PATH)
        ws = load_page(doc, actions=demo_forms.ACTIONS)
        again = dump_page(ws, title=doc["title"], size=doc["size"],
                          chrome=doc["chrome"], menubar=doc["menubar"])
        json.dumps(again)
        # Reloading the dump gives the same widgets as the hand-written file.
        self.assertEqual([w.to_spec() for w in load_page(again)],
                         [w.to_spec() for w in load_page(doc)])


if __name__ == "__main__":
    unittest.main()
