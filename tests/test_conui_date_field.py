"""
The date field: ``calendar_model.read_date`` in the forms of the languages, what
``widgets.DatePicker`` does with typed and picked dates, the calendar's mouse,
and the field kind ``date`` of ``dialogs.form_dialog``. Headless.
"""
import datetime
import json
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs, i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.calendar_model import read_date, write_date  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Button, DatePicker, Widget  # noqa: E402

DAY = datetime.date(2026, 12, 30)
AT = datetime.datetime(2026, 12, 30, 14, 5)
LANGS = {"en": "2026-12-30", "de": "30.12.2026", "es": "30/12/2026", "fr": "30/12/2026",
         "hu": "2026. 12. 30."}


def ago(text):
    return text[:-1].isdigit() and text[-1:] in "hd"


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.set("en")
        self.addCleanup(i18n.set, "en")


class Stub:
    """An app with a calendar that answers ``result``, and a toast."""

    def __init__(self, result=None):
        self.result, self.asked, self.said = result, [], []

    def popup_calendar(self, x, y, date):
        self.asked.append((x, y, date))
        return self.result

    def toast(self, text, role="info", secs=3):
        self.said.append((role, text))


def keys(field, app, *names):
    for name in names:
        for key in ([name] if name.isupper() or name[:1] == "F" else name):
            field.on_key(key, app)


class ReadDate(_Case):
    def test_the_form_of_every_language_there_and_back(self):
        for code, text in LANGS.items():
            i18n.set(code)
            form = i18n.t("fmt.date")
            with self.subTest(lang=code):
                self.assertEqual(write_date(DAY, form), text)
                self.assertEqual(read_date(text, form), DAY)
                self.assertEqual(read_date("2026-12-30", form), DAY)    # in every language
                self.assertEqual(read_date(text + " 14:05", form, "minutes"), AT)
                self.assertEqual(write_date(AT, form, "minutes"), text + " 14:05")

    def test_nothing_is_guessed(self):
        """Day first where the language has it so; else a year at the end is
        refused, and so is a date without a year."""
        for code in LANGS:
            i18n.set(code)
            form = i18n.t("fmt.date")
            day_first = code in ("de", "es", "fr")
            with self.subTest(lang=code):
                self.assertEqual(read_date("03/04/2026", form),
                                 datetime.date(2026, 4, 3) if day_first else None)
                self.assertEqual(read_date("3.4.26", form),
                                 datetime.date(2026, 4, 3) if day_first else None)
                self.assertIsNone(read_date("03/04", form))
                self.assertEqual(read_date("26-12-30", form),
                                 datetime.date(2030, 12, 26) if day_first else None)

    def test_what_is_no_date(self):
        for text in ("", "x", "2026-02-30", "2026-13-01", "20261230", "2026-12-30 14:05",
                     "2026-12", "2026-12-30x", "-1-2-3", "2026--12-30", "1" * 100):
            with self.subTest(text=text):
                self.assertIsNone(read_date(text))
        self.assertIsNone(read_date("2026-12-30 24:00", time="minutes"))
        self.assertIsNone(read_date("2026-12-30 14:05:09", time="minutes"))
        self.assertEqual(read_date("2026-12-30T14:05:09", time="seconds"),
                         AT.replace(second=9))
        self.assertEqual(type(read_date("2026-12-30", time="seconds")), datetime.date)

    def test_two_digits_of_a_year_and_other_forms(self):
        self.assertEqual(read_date("1.2.68", "%d.%m.%Y").year, 2068)
        self.assertEqual(read_date("1.2.69", "%d.%m.%Y").year, 1969)
        self.assertEqual(read_date("12/30/2026", "%m/%d/%Y"), DAY)
        self.assertEqual(read_date("30|12|2026", "%d|%m|%Y"), DAY)      # strptime
        self.assertEqual(write_date(datetime.date(99, 1, 2)), "0099-01-02")


class Typing(_Case):
    def test_type_a_date_and_press_enter(self):
        fired = []
        field, app = DatePicker(0, 0, on_change=lambda a: fired.append(field.date)), Stub()
        keys(field, app, "2026-12-3")
        self.assertEqual((field.date, field.value), (datetime.date(2026, 12, 3), "2026-12-03"))
        self.assertEqual((field.text, fired), ("2026-12-3", []))        # still being typed
        keys(field, app, "ENTER")
        self.assertEqual((field.text, fired), ("2026-12-03", [datetime.date(2026, 12, 3)]))
        keys(field, app, "ENTER")
        self.assertEqual(len(fired), 1)
        keys(field, app, "CTRL_Z")                      # what was typed comes back
        self.assertEqual(field.text, "2026-12-3")

    def test_a_wrong_date_stays_and_says_so(self):
        field, app = DatePicker(0, 0, date=DAY), Stub()
        keys(field, app, "BACKSPACE", "BACKSPACE", "45", "ENTER")
        self.assertEqual((field.text, field.date, field.value), ("2026-12-45", None, ""))
        self.assertEqual(field.error, "Not a date, write YYYY-MM-DD: 2026-12-45")
        self.assertEqual(app.said, [("danger", field.error)])
        self.assertEqual(App._status_hint(field), (field.error, "danger"))
        keys(field, app, "BACKSPACE")
        self.assertEqual(field.error, "")               # being put right
        keys(field, app, "ENTER")
        self.assertEqual(field.text, "2026-12-04")

    def test_empty_is_a_value(self):
        fired = []
        field, app = DatePicker(0, 0, date=DAY, on_change=lambda a: fired.append(1)), Stub()
        keys(field, app, *["BACKSPACE"] * 10 + [" ", "ENTER"])
        self.assertEqual((field.text, field.date, field.value, field.error), ("", None, "", ""))
        self.assertIsNone(field.epoch())
        self.assertEqual((fired, app.said), ([1], []))

    def test_pick_then_edit(self):
        field, app = DatePicker(3, 4, date=DAY, time="minutes"), Stub(datetime.date(2027, 1, 2))
        keys(field, app, " 14:05", "F4")
        self.assertEqual(app.asked, [(3, 5, AT)])
        self.assertEqual(field.text, "2027-01-02 14:05")        # the clock stays
        keys(field, app, "BACKSPACE", "9", "ENTER")
        self.assertEqual(field.date, datetime.datetime(2027, 1, 2, 14, 9))
        app.result = None                               # left without a pick
        keys(field, app, "ALT_DOWN")
        self.assertEqual((len(app.asked), field.text), (2, "2027-01-02 14:09"))

    def test_the_button_and_the_text_take_a_click(self):
        field, app = DatePicker(0, 0, w=14, date=DAY), Stub(datetime.date(2027, 1, 2))
        field.on_click(app, 3, 0)
        self.assertEqual(app.asked, [])
        keys(field, app, "DELETE")
        self.assertEqual(field.text, "206-12-30")
        field.on_click(app, 12, 0, 2)
        self.assertEqual(app.asked, [])
        field.on_click(app, 12, 0)
        self.assertEqual((len(app.asked), field.text), (1, "2027-01-02"))

    def test_a_text_the_caller_accepts(self):
        field, app = DatePicker(0, 0, parse=ago), Stub()
        keys(field, app, "7d", "ENTER")
        self.assertEqual((field.text, field.value, field.date, field.error), ("7d", "7d", None, ""))
        keys(field, app, "x", "ENTER")
        self.assertEqual((field.value, bool(field.error)), ("", True))
        keys(field, app, "BACKSPACE", "ENTER")
        self.assertEqual((field.value, field.error), ("7d", ""))
        field.parse = lambda text: DAY if text == "last" else None
        field.text = "last"
        self.assertEqual((field.text, field.date), ("2026-12-30", DAY))

        def no(text):
            raise ValueError(text)
        field.parse = no
        field.text = "last"
        self.assertTrue(field.error)

    def test_value_forms(self):
        for out, day, at in (("%Y-%m-%d", "2026-12-30", "2026-12-30 14:05"),
                             ("%m/%d/%Y", "12/30/2026", "12/30/2026 14:05")):
            self.assertEqual(DatePicker(0, 0, date=DAY, out_fmt=out).value, day)
            self.assertEqual(DatePicker(0, 0, date=AT, out_fmt=out).value, day)
            self.assertEqual(DatePicker(0, 0, date=AT, out_fmt=out, time="minutes").value, at)
        field = DatePicker(0, 0, date=AT, out_fmt="epoch", time="minutes")
        self.assertEqual(field.value, int(time.mktime(AT.timetuple()[:8] + (-1,))))
        self.assertEqual(field.epoch(True), DatePicker(0, 0, date=DAY).epoch(True))
        self.assertEqual(DatePicker(0, 0, date=DAY, out_fmt="%m/%d/%Y").text, "12/30/2026")

    def test_the_language_is_switched(self):
        field = DatePicker(0, 0, date=DAY)
        for code, text in LANGS.items():
            i18n.set(code)
            self.assertEqual((field.text, field.value), (text, "2026-12-30"))
        self.assertEqual(i18n.date_letters(time="seconds"), "ÉÉÉÉ. HH. NN. óó:pp:mp")
        field.on_key("BACKSPACE", Stub())
        i18n.set("de")                                  # a text being typed stays
        self.assertEqual(field.text, "2026. 12. 30")

    def test_the_spec_form(self):
        for field in (DatePicker(1, 2, date=DAY, fmt="%d.%m.%Y"), DatePicker(1, 2),
                      DatePicker(1, 2, date=AT, time="seconds")):
            spec = json.loads(json.dumps(field.to_spec()))
            back = Widget.from_spec(spec)
            self.assertEqual((back.date, back.text, back.to_spec()),
                             (field.date, field.text, spec))
        spec = DatePicker(0, 0, date="7d", parse=ago).to_spec()
        self.assertEqual(spec["date"], "7d")
        back = Widget.from_spec(dict(spec, parse="action:ago"), {"ago": ago})
        self.assertEqual((back.value, back.error), ("7d", ""))


class OnAPage(_Case):
    def script(self, *batches, **kw):
        app = App(cols=90, rows=20)
        app.intro = None
        app.focus_idx = 0
        self.fired = []
        self.field = app.add(DatePicker(2, 2, w=16, on_change=lambda a: self.fired.append(1), **kw))
        app.add(Button(2, 4, "Go"))
        self.app = app
        return Harness(app, size=(90, 20)).run([[k] if isinstance(k, str) else k for k in batches])

    def test_leaving_the_field_reads_it(self):
        frames = self.script(*list("2026-1-5") + ["TAB", [], []])
        self.assertEqual((self.field.date, self.fired), (datetime.date(2026, 1, 5), [1]))
        self.assertTrue(frames[-1].find("2026-01-05"))

    def test_leaving_a_wrong_date_keeps_it_and_tells(self):
        frames = self.script(*list("2026-1-55") + ["TAB", [], []])
        self.assertEqual((self.field.text, self.field.date), ("2026-1-55", None))
        self.assertTrue(frames[-1].find("Not a date"))
        self.assertTrue(frames[-1].find("✗"))

    def test_the_calendar_under_the_mouse(self):
        """The arrows change the month, a day is picked, a click outside
        closes."""
        def click(x, y):
            return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]
        frames = self.script("F4", click(4, 4), date=DAY)
        self.assertTrue(frames[-2].find("November 2026"))
        right = frames[-2].find("▸")
        self.assertTrue(right)
        frames = self.script("F4", click(*right), click(*right), "ENTER", date=DAY)
        self.assertEqual(self.field.date, datetime.date(2027, 2, 28))
        self.script("F4", click(50, 15), "9", "ENTER", date=DAY)
        self.assertEqual((self.field.date, self.field.text), (None, "2026-12-309"))


class InAForm(_Case):
    def form(self, batches, fields, **kw):
        app, got = App(cols=90, rows=24), []

        def capture(app_, key):
            if key != "F5":
                return key
            got.append(dialogs.form_dialog(app_, "Filter", fields, **kw))
            return None
        app.key_capture = capture
        self.frames = Harness(app, size=(90, 24)).run(
            [["F5"]] + [[k] if isinstance(k, str) else k for k in batches])
        return got[0] if got else "still open"

    def fields(self, **kw):
        return [dict({"id": "at", "kind": "date", "label": "From", "value": DAY}, **kw),
                {"id": "n", "kind": "text", "label": "Name", "value": ""}]

    def test_the_values(self):
        for value, want in ((None, None), (DAY, DAY), ("2026-12-30", DAY), ("", None)):
            self.assertEqual(self.form(["ENTER"], self.fields(value=value))["at"], want)
        got = self.form(list(" 14:05") + ["ENTER"], self.fields(time="minutes"))
        self.assertEqual(got["at"], AT)
        got = self.form(["7", "d", "ENTER"], self.fields(value=None, parse=ago))
        self.assertEqual(got["at"], "7d")

    def test_a_wrong_date_keeps_the_form(self):
        changes = []
        got = self.form(["9", "TAB", "x", "ENTER", "BACKSPACE", "ENTER"], self.fields(),
                        on_change=lambda values, name: changes.append((name, values["at"])))
        self.assertEqual((got["at"], got["n"]), (DAY, "x"))
        self.assertEqual(changes, [("at", "2026-12-309"), ("n", "2026-12-309"), ("at", DAY)])
        said = [bool(f.find("Not a date, write YYYY-MM-DD: 2026-12-309")) for f in self.frames]
        self.assertTrue(said[2])                        # said when it was left
        self.assertTrue(said[4])                        # and at Enter, which leads back
        self.assertFalse(said[5])

    def test_the_calendar_in_a_form(self):
        got = self.form(["F4", "RIGHT", "ENTER", "ENTER"], self.fields())
        self.assertEqual(got["at"], datetime.date(2026, 12, 31))
        self.assertTrue(any(f.find("December 2026") for f in self.frames))

    def test_a_form_sets_a_date(self):
        got = self.form(["TAB", "x", "ENTER"], self.fields(),
                        on_change=lambda values, name: {"at": datetime.date(2020, 1, 2)})
        self.assertEqual(got["at"], datetime.date(2020, 1, 2))


if __name__ == "__main__":
    unittest.main()
