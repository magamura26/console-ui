"""
The Forms page (demo/features/forms.py).

``SpecTwinTests`` are the assertions of ``tests/test_conui_spec.py``
(``DemoSpecTests``) pointed at this module: the JSON file must reproduce
``FormPage``'s widgets, and ``FormPage``, ``help_provider``, ``snapshot``,
``SPEC_PATH`` and ``ACTIONS`` must behave as they did in ``demo_forms.py``
and ``demo_spec.py``. ``FormsPageTests`` cover the page itself: validation
marks and clears rows, the comparison line, the live to_spec view and the
state across a remount. Headless: nothing reaches a terminal.
"""
import json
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
from console_ui import i18n  # noqa: E402
from console_ui.pages import PageManager  # noqa: E402
from console_ui.spec import dump_page, load_page, read_page  # noqa: E402
from demo.features import forms  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402


class FakeApp:
    """The parts of App that PageManager touches (as in test_conui_spec.py)."""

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


class SpecTwinTests(unittest.TestCase):
    """The JSON must reproduce FormPage's screen (copied from DemoSpecTests)."""

    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()

    @staticmethod
    def _plain(spec_dict):
        """Tuples -> lists, so a Python-built spec compares to a JSON one."""
        return json.loads(json.dumps(spec_dict, default=list))

    def _pair(self):
        built = forms.FormPage().build(FakeApp())
        loaded = forms.Page.from_spec(forms.SPEC_PATH, actions=forms.ACTIONS).build(FakeApp())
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
        self.assertIs(loaded[6].provider, forms.help_provider)
        self.assertIs(loaded[8].on_activate, forms.snapshot)
        self.assertTrue(callable(loaded[9].on_activate))

    def test_eleven_widgets_from_the_spec_path(self):
        self.assertTrue(forms.SPEC_PATH.is_file())
        self.assertEqual(forms.SPEC_PATH.name, "forms_page.json")
        self.assertEqual(len(forms.Page.from_spec(forms.SPEC_PATH).build(None)), 11)

    def test_the_shipped_demo_json_round_trips(self):
        doc = read_page(forms.SPEC_PATH)
        ws = load_page(doc, actions=forms.ACTIONS)
        again = dump_page(ws, title=doc["title"], size=doc["size"],
                          chrome=doc["chrome"], menubar=doc["menubar"])
        json.dumps(again)
        # Reloading the dump gives the same widgets as the hand-written file.
        self.assertEqual([w.to_spec() for w in load_page(again)],
                         [w.to_spec() for w in load_page(doc)])

    def test_snapshot_logs_every_field_of_a_mounted_spec_page(self):
        app = FakeApp()
        PageManager(app).goto(forms.Page.from_spec(forms.SPEC_PATH, actions=forms.ACTIONS))
        forms.snapshot(app)
        lines = [text for _role, text in app.find("log").lines]
        self.assertEqual(lines[0], "cluster.host = cm01.internal")
        self.assertIn("cluster.pass = (blank)", lines)
        self.assertEqual(lines[-1], "Snapshot captured.")

    def test_help_follows_the_field(self):
        built = forms.FormPage().build(FakeApp())
        port = [w for w in built if getattr(w, "field_id", None) == "cluster.port"][0]
        self.assertEqual(forms.help_provider(port),
                         ["Splunk management port.", "8089 is the default."])
        self.assertEqual(forms.help_provider(None),
                         ["Move with Tab / arrows.", "", "Help updates to match the",
                          "focused field."])

    def test_the_old_quit_action_still_quits(self):
        class App(FakeApp):
            stopped = False

            def quit(self):
                self.stopped = True

        app = App()
        forms.ACTIONS["app.quit"](app)
        self.assertTrue(app.stopped)


class FormsPageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="forms")
        self.page = self.app.pm.current
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def rows(self, which="coded"):
        return {r.field_id: r for r in self.page.forms[which]["rows"]}

    def test_four_tabs_inside_their_containers(self):
        self.assertEqual(len(self.page.tabs.pages), 4)
        for i in range(4):
            self.page.tabs.select(i, self.app)
            check.frame(self.app)
            self.assertEqual(check.bounds_problems(self.app), [])

    def test_the_json_tab_says_the_forms_match(self):
        self.assertTrue(self.page.same)
        self.page.tabs.select(1, self.app)
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("same 11 widgets"))
        self.assertIsNotNone(frame.find("Cluster master host"))

    def test_test_marks_bad_rows_and_a_fix_clears_them(self):
        rows = self.rows()
        bad = self.page.check("coded", self.app)
        self.assertEqual(bad, 1)                         # the password is blank
        self.assertEqual(rows["cluster.pass"].error, "required")
        self.assertFalse(rows["cluster.host"].error)
        self.assertTrue(focus_on(self.app, rows["cluster.pass"]))
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("✗ required"))   # the status bar
        self.assertIsNotNone(frame.find("✗ cluster.pass: required"))
        for ch in "s3cretpw":
            self.app._dispatch(ch)
        self.app.on_tick()
        self.assertEqual(rows["cluster.pass"].error, "")
        self.assertIsNotNone(check.frame(self.app).find("cluster.pass is valid now"))

    def test_the_port_must_be_a_port(self):
        rows = self.rows()
        rows["cluster.port"].value = "99999"
        rows["cluster.pass"].value = "long enough"
        self.page.check("coded", self.app)
        self.assertEqual(rows["cluster.port"].error, "between 1 and 65535")
        rows["cluster.port"].value = "port"
        self.page.check("coded", self.app)
        self.assertEqual(rows["cluster.port"].error, "a whole number")

    def test_the_json_forms_test_button_validates_its_own_rows(self):
        self.page.tabs.select(1, self.app)
        check.frame(self.app)
        test = [w for w in self.page.tabs.pages[1][1][0].body[3].body if w.kind == "button"][0]
        test.activate(self.app)
        self.assertEqual(self.rows("json")["cluster.pass"].error, "required")
        self.assertEqual(self.rows("coded")["cluster.pass"].error, "")

    def test_the_spec_view_is_live(self):
        self.page.tabs.select(2, self.app)
        self.assertIsNotNone(check.frame(self.app).find('"kind": "panel"'))
        rows = self.rows()
        rows["cluster.host"].value = "cm02.lab"
        self.app.on_tick()
        self.assertIn("cm02.lab", "\n".join(self.page.spec_view.lines))

    def test_values_logs_and_marks_survive_a_remount(self):
        rows = self.rows()
        rows["cluster.host"].value = "cm09"
        self.page.check("coded", self.app)
        self.app.on_tick()
        self.app.pm.refresh()
        rows = self.rows()
        self.assertEqual(rows["cluster.host"].value, "cm09")
        self.assertEqual(rows["cluster.pass"].error, "required")
        log = self.page.forms["coded"]["log"]
        self.assertTrue(any("cluster.host = cm09" in text for _r, text in log.lines))


if __name__ == "__main__":
    unittest.main()
