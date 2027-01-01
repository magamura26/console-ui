"""
The Inputs page (demo/features/inputs.py): keys typed into each input
through the app's own dispatch show up in the value mirror at the next
tick, the change log and the "last edit" line follow, and the values
survive a remount. Headless: nothing reaches a terminal.
"""
import datetime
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
from demo.features import inputs  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402


class InputsTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="inputs")
        self.page = self.app.pm.current
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def type(self, key, *keys):
        """Focus the widget under ``key`` and send ``keys`` the way the
        loop does, then tick once."""
        widget = self.page.w[key]
        self.assertTrue(focus_on(self.app, widget), key)
        for k in keys:
            self.app._dispatch(k)
        self.app.on_tick()
        return dict(self.page.mirror.pairs)

    def test_every_widget_is_mirrored(self):
        names = [name for name, _value in self.page.mirror.pairs]
        self.assertEqual(names, [name for _key, name in inputs.FIELDS])
        frame = check.frame(self.app)
        for _key, name in inputs.FIELDS:
            self.assertIsNotNone(frame.find(name), name)

    def test_typing_reaches_the_mirror(self):
        cases = [
            ("text", ("!",), "TextInput", '"Ada Lovelace!"'),
            ("search", ("a", "b", "c"), "SearchInput", '"abc"'),
            ("combo", ("a",), "ComboBox", '"Buda" · 1 match'),
            ("masked", ("HOME", "1", "0"), "MaskedInput", "102.168.100.254 ✓"),
            ("spin", ("4", "4", "3"), "SpinBox", "443"),
            ("number", ("UP", "UP"), "NumberInput", "3.00"),
            ("slider", ("RIGHT", "RIGHT", "RIGHT"), "Slider", "45%"),
            ("time", ("UP",), "TimePicker", "10:30:00"),
        ]
        for key, keys, name, want in cases:
            with self.subTest(widget=name):
                pairs = self.type(key, *keys)
                self.assertEqual(pairs[name], want)
                self.assertIsNotNone(check.frame(self.app).find(want))
                self.assertEqual(self.page.state["changed"], key)

    def test_the_password_stays_hidden_until_revealed(self):
        pairs = self.type("password", "x")
        self.assertEqual(pairs["PasswordInput"], "•••••••• (9)")
        pairs = self.type("password", "CTRL_R")
        self.assertEqual(pairs["PasswordInput"], "hunter22x (shown)")

    def test_the_text_area_counts(self):
        pairs = self.type("area", "Z")
        text = self.page.w["area"].text
        self.assertTrue(text.startswith("Z"))
        self.assertEqual(pairs["TextArea"], "2 lines · %d chars" % len(text))

    def test_the_number_input_steps_by_a_quarter_and_clamps(self):
        from console_ui.widgets_input import NumberInput
        widget = self.page.w["number"]
        self.assertIsInstance(widget, NumberInput)
        self.assertEqual(dict(self.page.mirror.pairs)["NumberInput"], "2.50")
        self.assertIsNotNone(check.frame(self.app).find("2.50"))
        pairs = self.type("number", "7", ".", "5")                # a typed float
        self.assertEqual((widget.value, pairs["NumberInput"]), (7.5, "7.50"))
        pairs = self.type("number", "ENTER", "PGUP")              # ten steps, clamped at 10
        self.assertEqual(pairs["NumberInput"], "10.00")
        pairs = self.type("number", "HOME", "UP")
        self.assertEqual((widget.value, pairs["NumberInput"]), (0.25, "0.25"))
        self.app.pm.refresh()
        self.assertEqual(self.app.pm.current.w["number"].value, 0.25)

    def test_a_picked_date(self):
        self.page.w["date"].date = datetime.date(2027, 1, 2)      # what the calendar sets
        self.app.on_tick()
        self.assertEqual(dict(self.page.mirror.pairs)["DatePicker"], "2027-01-02 · Saturday")

    def test_the_date_types_itself_on_entry(self):
        """And stops when the visitor takes the field."""
        app = demo.build(100, 30, page="inputs")
        page = app.pm.current
        check.frame(app)
        field, seen = page.w["date"], []
        for _tick in range(30):
            page.tick(app, 0)
            seen.append(field.text)
        self.assertIn("2027-1", seen)
        self.assertEqual(seen[-1], "2027-01-05")
        self.assertIsNotNone(check.frame(app).find("typed 2027-1-5, read as 2027-01-05"))
        app = demo.build(100, 30, page="inputs")
        page = app.pm.current
        check.frame(app)
        for _tick in range(10):
            page.tick(app, 0)
        self.assertTrue(focus_on(app, page.w["date"]))
        text = page.w["date"].text
        for _tick in range(30):
            page.tick(app, 0)
        self.assertEqual(page.w["date"].text, text)

    def test_the_change_log_and_the_last_edit(self):
        self.assertIsNotNone(check.frame(self.app).find("Last edit: none yet"))
        self.type("slider", "RIGHT")
        self.type("spin", "UP")
        frame = check.frame(self.app)
        self.assertIsNotNone(frame.find("Last edit: SpinBox"))
        self.assertIsNotNone(frame.find("Slider  →  43%"))
        self.assertIsNotNone(frame.find("SpinBox  →  8090"))
        self.assertEqual(len(self.page.state["events"]), 2)

    def test_values_survive_a_remount(self):
        self.type("text", "BACKSPACE", "BACKSPACE")
        self.type("slider", "END")
        self.type("time", "RIGHT", "UP")
        self.app.pm.refresh()
        page = self.app.pm.current
        self.assertIs(page, self.page)
        self.assertEqual(page.w["text"].value, "Ada Lovela")
        self.assertEqual(page.w["slider"].value, 100)
        self.assertEqual(page.w["time"].text, "09:31:00")
        self.assertEqual(len(page.log.lines), 3)


if __name__ == "__main__":
    unittest.main()
