"""
Headless tests for the widget spec protocol (F1): PROPS completeness,
REGISTRY / @register, the ACTIONS table and to_spec / from_spec round-trips.

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import, never touch a real terminal. Imports ONLY console_ui.

The two bars this file enforces:

1. every registered class's ``PROPS`` covers every parameter of its own
   ``__init__`` (inherited props such as x/y/w/h/disabled count as covered),
   so a designer can trust a class's declaration as its constructor contract;
2. every registered kind survives ``to_spec() -> from_spec() -> to_spec()``
   unchanged, which is what makes a saved page reloadable.
"""
import datetime
import inspect
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import forms, pathfield, widgets, widgets_data, widgets_ext  # noqa: F401
from console_ui import widgets_diff, widgets_image, widgets_input, widgets_layout  # noqa: F401
from console_ui import widgets_tree, widgets_window, widgets_wizard  # noqa: F401
from console_ui import widgets_overlay  # noqa: F401
from console_ui.widgets import (
    ACTIONS, REGISTRY, Widget, action_name, register_action,
)

ALLOWED_TYPES = {"int", "str", "bool", "list[str]", "dict", "role",
                 "callable", "widgets"}


# ---------------------------------------------------------------------------
# The smallest valid instance of every registered kind. Keys are ``kind``
# strings so a new widget is forced to add itself here (see
# test_every_registered_kind_has_a_sample).
# ---------------------------------------------------------------------------
def _cols():
    return [{"title": "A", "w": 6}, {"title": "B", "w": 6}]


def _rows():
    return [["a1", "b1"], ["a2", "b2"]]


def samples():
    W, X = widgets, widgets_ext
    return {
        # widgets.py
        "label": W.Label(1, 1, "Hello"),
        "button": W.Button(1, 1, "&Save"),
        "checkbox": W.Checkbox(1, 1, "&Wrap"),
        "radio": W.RadioGroup(1, 1, ["one", "two"]),
        "toggle": W.Toggle(1, 1),
        "badge": W.Badge(1, 1, "NEW"),
        "input": W.TextInput(1, 1),
        "select": W.Select(1, 1, ["a", "b"]),
        "datepicker": W.DatePicker(1, 1),
        "listbox": W.ListBox(1, 1, ["a", "b"]),
        "slider": W.Slider(1, 1),
        "progress": W.ProgressBar(1, 1),
        "table": W.Table(1, 1, _cols(), _rows()),
        "datatable": W.DataTable(1, 1, _cols(), _rows()),
        "checktable": W.CheckTable(1, 1, _cols(), _rows()),
        "panel": W.Panel(1, 1, 20, 6, "Title"),
        # widgets_ext.py
        "textview": X.TextView(1, 1, 20, 6),
        "markdown": X.MarkdownView(1, 1, 30, 8, text="# T\n\nsee [a](http://b)"),
        "spinner": X.Spinner(1, 1),
        "hlistbox": X.HighlightListBox(1, 1, ["a", "b"]),
        "searchinput": X.SearchInput(1, 1),
        # forms.py
        "field": forms.FieldRow(1, 1, "host", "Host", {"kind": "text"}),
        "help": forms.HelpPane(1, 1, 20, 6, None),
        "statuslog": forms.StatusLog(1, 1, 20, 6),
        "logpanel": forms.LogPanel(1, 1, 20, 6),
        # widgets_input.py (E2)
        "textarea": widgets_input.TextArea(1, 1),
        "maskedinput": widgets_input.MaskedInput(1, 1),
        "spinbox": widgets_input.SpinBox(1, 1),
        "checklist": widgets_input.CheckList(1, 1, ["a", "b"]),
        "timepicker": widgets_input.TimePicker(1, 1),
        "passwordinput": widgets_input.PasswordInput(1, 1),
        "combobox": widgets_input.ComboBox(1, 1),
        # pathfield.py
        "pathfield": pathfield.PathField(1, 1),
        # widgets_data.py (E3)
        "tree": widgets_data.Tree(1, 1),
        "propgrid": widgets_data.PropertyGrid(1, 1),
        "sparkline": widgets_data.Sparkline(1, 1),
        "gauge": widgets_data.Gauge(1, 1),
        "barchart": widgets_data.BarChart(1, 1),
        "canvas": widgets_data.Canvas(1, 1),
        "linechart": widgets_data.LineChart(1, 1, series=[[1, 2, None, 4], [3, 1]],
                                            labels=["a", "b"], y_range=[0, None]),
        "keyvalue": widgets_data.KeyValue(1, 1),
        "hexview": widgets_data.HexView(1, 1),
        "diffview": widgets_diff.DiffView(1, 1, 30, 6, ["a", "b"], ["a", "c"]),
        # widgets_tree.py (W1)
        "treetable": widgets_tree.TreeTable(1, 1, cols=_cols(), roots=["a", "b"]),
        # widgets_layout.py (E1)
        "tabs": widgets_layout.Tabs(1, 1, 24, 8),
        "segmented": widgets_layout.Segmented(1, 1, ["a", "b"]),
        "collapsible": widgets_layout.Collapsible(1, 1, 24),
        "splitpane": widgets_layout.SplitPane(1, 1, 24, 8),
        "rule": widgets_layout.Rule(1, 1, 12),
        "scrollview": widgets_layout.ScrollView(1, 1, 24, 8, children=[W.Label(0, 10, "deep")]),
        "flex": widgets_layout.Flex(1, 1, 30, 8, children=[W.Label(0, 0, "name"),
                                                       W.TextInput(0, 0)], gap=1),
        "image": widgets_image.Image(1, 1, 10, 4, fit="cover", title="pic"),
        # widgets_wizard.py (W3)
        "stepper": widgets_wizard.Stepper(1, 1, 30, ["a", "b", "c"], current=1, clickable=True),
        "wizard": widgets_wizard.Wizard(1, 1, 40, 12, [("a", W.Label(0, 0, "one")), ("b", None)],
                                        title="Setup"),
        # widgets_overlay.py (W4)
        "loading": widgets_overlay.LoadingOverlay(1, 1, 30, 8, text="Wait", progress=0.5),
        # widgets_window.py (D1)
        "desk": widgets_window.Desk([widgets_window.Window("a", "A", W.Label(0, 0, "one"))]),
        "grid": widgets_layout.Grid(1, 1, 30, 8, columns=2,
                                    children=[W.Label(0, 0, "name"), W.TextInput(0, 0)],
                                    variants=[(60, 0, {"columns": 1})]),
    }


def kwarg_names(cls):
    """Constructor parameter names of ``cls``, minus self/*args/**kwargs."""
    out = []
    for name, p in inspect.signature(cls.__init__).parameters.items():
        if name == "self":
            continue
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        out.append(name)
    return out


# ---------------------------------------------------------------------------
class RegistryTests(unittest.TestCase):
    def test_registry_maps_kind_to_class(self):
        self.assertIs(REGISTRY["tabs"], widgets_layout.Tabs)
        self.assertIs(REGISTRY["textarea"], widgets_input.TextArea)
        self.assertIs(REGISTRY["button"], widgets.Button)
        self.assertIs(REGISTRY["field"], forms.FieldRow)

    def test_every_entry_is_a_widget_registered_under_its_own_kind(self):
        for kind, cls in REGISTRY.items():
            with self.subTest(kind=kind):
                self.assertTrue(issubclass(cls, Widget))
                self.assertEqual(cls.kind, kind)

    def test_table_and_datatable_are_distinct_kinds(self):
        """The plan's one mandated kind split: DataTable must not shadow
        Table in the registry."""
        self.assertEqual(widgets.Table.kind, "table")
        self.assertEqual(widgets.DataTable.kind, "datatable")
        self.assertIs(REGISTRY["table"], widgets.Table)
        self.assertIs(REGISTRY["datatable"], widgets.DataTable)

    def test_both_table_kinds_have_a_status_hint(self):
        from console_ui.app import HINTS
        self.assertTrue(HINTS["table"])
        self.assertTrue(widgets.DataTable.hint)

    def test_every_registered_kind_has_a_sample(self):
        self.assertEqual(sorted(samples()), sorted(REGISTRY))


# ---------------------------------------------------------------------------
class PropsMatchConstructorTests(unittest.TestCase):
    def test_props_entries_are_well_formed(self):
        for kind, cls in REGISTRY.items():
            for p in cls.PROPS:
                with self.subTest(kind=kind, prop=p):
                    self.assertEqual(len(p), 4)
                    name, ptype, _default, doc = p
                    self.assertIsInstance(name, str)
                    self.assertIsInstance(doc, str)
                    self.assertTrue(doc.strip(), "prop needs a doc string")
                    self.assertTrue(
                        ptype in ALLOWED_TYPES or ptype.startswith("enum:"),
                        "unknown PROPS type %r" % (ptype,))

    def test_props_names_are_unique_per_class(self):
        for kind, cls in REGISTRY.items():
            names = [p[0] for p in cls.PROPS]
            with self.subTest(kind=kind):
                self.assertEqual(len(names), len(set(names)))

    def test_props_cover_every_constructor_parameter(self):
        """The F1 bar: a class's PROPS is a complete description of its own
        constructor. Inherited props (x/y/w/h, disabled, focusable) count."""
        for kind, cls in sorted(REGISTRY.items()):
            declared = {p[0] for p in cls.PROPS}
            missing = [n for n in kwarg_names(cls) if n not in declared]
            with self.subTest(kind=kind):
                self.assertEqual(missing, [], "%s.PROPS is missing %r"
                                 % (cls.__name__, missing))

    def test_base_props_cover_the_base_constructor(self):
        declared = {p[0] for p in Widget.PROPS}
        for n in kwarg_names(Widget):
            self.assertIn(n, declared)

    def test_prop_attr_aliases_point_at_real_attributes(self):
        for kind, w in sorted(samples().items()):
            for pname, attr in type(w).PROP_ATTRS.items():
                with self.subTest(kind=kind, prop=pname):
                    self.assertIn(pname, {p[0] for p in w.PROPS})
                    self.assertTrue(hasattr(w, attr))


# ---------------------------------------------------------------------------
class ToSpecTests(unittest.TestCase):
    def test_spec_carries_kind_name_and_every_prop(self):
        w = widgets.Button(3, 4, "&Save")
        w.name = "save"          # Button's constructor takes no name kwarg
        d = w.to_spec()
        self.assertEqual(d["kind"], "button")
        self.assertEqual(d["name"], "save")
        self.assertEqual((d["x"], d["y"]), (3, 4))
        self.assertEqual(d["label"], "&Save")      # raw, accelerator intact
        self.assertEqual(d["variant"], "default")
        self.assertEqual(d["style"], "arrows")

    def test_current_values_win_over_declared_defaults(self):
        w = widgets.Slider(0, 0, value=50)
        w.value = 71
        self.assertEqual(w.to_spec()["value"], 71)

    def test_aliased_prop_is_read_from_its_real_attribute(self):
        self.assertEqual(widgets.Label(0, 0, "Hi").to_spec()["text"], "Hi")
        self.assertEqual(widgets.Badge(0, 0, "OK").to_spec()["text"], "OK")

    def test_unregistered_callable_is_omitted_not_serialised(self):
        w = widgets.Button(0, 0, "Go", on_activate=lambda app: None)
        d = w.to_spec()
        self.assertNotIn("on_activate", d)
        self.assertEqual(d["kind"], "button")

    def test_unregistered_bound_method_is_omitted(self):
        """Tree stores callables in .children / .label; neither may leak."""
        t = widgets_data.Tree(0, 0, roots=["a"], children=lambda n: [],
                              label=str)
        d = t.to_spec()
        self.assertNotIn("children", d)
        self.assertNotIn("label", d)
        self.assertEqual(d["roots"], ["a"])


# ---------------------------------------------------------------------------
class ActionsTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(ACTIONS)

    def tearDown(self):
        ACTIONS.clear()
        ACTIONS.update(self._saved)

    def test_registered_callable_serialises_as_action_name(self):
        def save(app):
            return "saved"

        register_action("save", save)
        self.assertEqual(action_name(save), "save")
        d = widgets.Button(0, 0, "&Save", on_activate=save).to_spec()
        self.assertEqual(d["on_activate"], "action:save")

    def test_action_resolves_back_to_the_same_function(self):
        def save(app):
            return "saved"

        register_action("save", save)
        d = widgets.Button(0, 0, "&Save", on_activate=save).to_spec()
        rebuilt = Widget.from_spec(d, actions={"save": save})
        self.assertIsInstance(rebuilt, widgets.Button)
        self.assertIs(rebuilt.on_activate, save)

    def test_unknown_action_name_resolves_to_none_without_raising(self):
        def save(app):
            return "saved"

        register_action("save", save)
        d = widgets.Button(0, 0, "&Save", on_activate=save).to_spec()
        self.assertIsNone(Widget.from_spec(d, actions={}).on_activate)
        self.assertIsNone(Widget.from_spec(d).on_activate)

    def test_action_name_is_none_for_an_unregistered_callable(self):
        self.assertIsNone(action_name(lambda: None))


# ---------------------------------------------------------------------------
class FromSpecTests(unittest.TestCase):
    def test_dispatches_on_kind_through_the_registry(self):
        w = Widget.from_spec({"kind": "toggle", "x": 5, "y": 6, "on": True})
        self.assertIsInstance(w, widgets.Toggle)
        self.assertEqual((w.x, w.y, w.on), (5, 6, True))

    def test_props_the_constructor_does_not_take_are_dropped(self):
        """A spec carries every declared prop, including inherited ones no
        constructor accepts (Label takes neither w nor frame)."""
        d = widgets.Label(0, 0, "Hello").to_spec()
        self.assertIn("frame", d)
        self.assertIsInstance(Widget.from_spec(d), widgets.Label)

    def test_required_parameter_falls_back_to_its_declared_default(self):
        w = Widget.from_spec({"kind": "help", "x": 0, "y": 0, "w": 10, "h": 4})
        self.assertIsInstance(w, forms.HelpPane)
        self.assertIsNone(w.provider)

    def test_nested_widgets_round_trip_through_a_container(self):
        tabs = widgets_layout.Tabs(0, 0, 30, 10, pages=[
            ("One", [widgets.Label(2, 2, "hi"), widgets.Toggle(2, 3, on=True)]),
            ("Two", []),
        ])
        d = tabs.to_spec()
        self.assertEqual([p["title"] for p in d["pages"]], ["One", "Two"])
        self.assertEqual(d["pages"][0]["widgets"][0]["kind"], "label")
        back = Widget.from_spec(d)
        self.assertIsInstance(back, widgets_layout.Tabs)
        self.assertEqual([t for t, _ in back.pages], ["One", "Two"])
        self.assertIsInstance(back.pages[0][1][1], widgets.Toggle)
        self.assertTrue(back.pages[0][1][1].on)
        self.assertEqual(back.to_spec(), d)

    def test_splitpane_children_round_trip(self):
        sp = widgets_layout.SplitPane(0, 0, 30, 10,
                                      first=widgets.Label(1, 1, "L"),
                                      second=widgets.Toggle(1, 5))
        d = sp.to_spec()
        self.assertEqual(d["first"]["kind"], "label")
        back = Widget.from_spec(d)
        self.assertIsInstance(back.first, widgets.Label)
        self.assertIsInstance(back.second, widgets.Toggle)
        self.assertEqual(back.to_spec(), d)

    def test_collapsible_children_round_trip(self):
        c = widgets_layout.Collapsible(0, 0, 24, title="More",
                                       children=[widgets.Label(1, 2, "x")],
                                       open=True)
        d = c.to_spec()
        self.assertEqual(d["children"][0]["kind"], "label")
        back = Widget.from_spec(d)
        self.assertEqual(len(back.body), 1)
        self.assertEqual(back.to_spec(), d)

    def test_vertical_rule_rebuilds_at_the_same_length(self):
        r = widgets_layout.Rule(0, 0, 9, orientation="v")
        back = Widget.from_spec(r.to_spec())
        self.assertEqual((back.w, back.h, back.orientation), (1, 9, "v"))


# ---------------------------------------------------------------------------
class RoundTripTests(unittest.TestCase):
    def test_every_registered_kind_round_trips_unchanged(self):
        for kind, w in sorted(samples().items()):
            with self.subTest(kind=kind):
                first = w.to_spec()
                rebuilt = Widget.from_spec(first)
                self.assertIsInstance(rebuilt, type(w))
                self.assertEqual(rebuilt.to_spec(), first)

    def test_round_trip_keeps_edited_values(self):
        cases = [
            widgets.TextInput(2, 3, w=30, value="host1", placeholder="host"),
            widgets.Select(0, 0, ["a", "b", "c"], sel=2),
            widgets.ProgressBar(0, 0, value=80, label="inside", style="eighth"),
            widgets.Table(0, 0, _cols(), _rows(), header="border",
                          separators=False),
            widgets.DataTable(0, 0, _cols(), _rows(), footer="2 rows"),
            widgets.DatePicker(0, 0, date=datetime.date(2026, 9, 7)),
            widgets_input.SpinBox(0, 0, value=7, lo=0, hi=9, step=2),
            widgets_input.CheckList(0, 0, ["a", "b"], checked=[1]),
            widgets_data.Gauge(0, 0, value=42, label="cpu"),
            widgets_layout.Segmented(0, 0, ["a", "b"], sel=1),
            forms.FieldRow(0, 0, "port", "Port", {"kind": "int"}, value="8089"),
        ]
        for w in cases:
            with self.subTest(kind=w.kind):
                first = w.to_spec()
                self.assertEqual(Widget.from_spec(first).to_spec(), first)

    def test_universal_state_survives_a_constructor_that_lacks_it(self):
        """ListBox takes none of name/hidden/frame/tooltip/focusable, so
        from_spec has to assign them after construction (SPEC_STATE)."""
        w = widgets.ListBox(0, 0, ["a"])
        w.name, w.hidden, w.frame = "hosts", True, "rule"
        w.tooltip, w.focusable = "pick a host", False
        d = w.to_spec()
        self.assertEqual(d["name"], "hosts")
        self.assertTrue(d["hidden"])
        back = Widget.from_spec(d)
        self.assertIsInstance(back, widgets.ListBox)
        self.assertEqual(back.name, "hosts")
        self.assertTrue(back.hidden)
        self.assertEqual(back.frame, "rule")
        self.assertEqual(back.tooltip, "pick a host")
        self.assertFalse(back.focusable)
        self.assertEqual(back.to_spec(), d)

    def test_disabled_state_survives_a_constructor_that_lacks_it(self):
        w = widgets.TextInput(0, 0)
        w.disabled = True
        self.assertTrue(Widget.from_spec(w.to_spec()).disabled)


if __name__ == "__main__":
    unittest.main()
