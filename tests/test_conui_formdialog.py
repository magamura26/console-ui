"""
Headless tests for dialogs.form_dialog: the values of every field kind, the
validation error, keyboard and mouse.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402

SIZE = (100, 30)


def _fields():
    return [
        {"kind": "label", "label": "Copy 3 files to:"},
        {"id": "to", "kind": "path", "label": "To", "value": "",
         "complete": lambda text: [p for p in ("/tmp/alpha/", "/tmp/beta/")
                                   if p.startswith(text)]},
        {"id": "name", "kind": "text", "label": "Name", "value": "a"},
        {"id": "pw", "kind": "password", "label": "Password", "value": ""},
        {"id": "keep", "kind": "check", "label": "Keep dates", "value": False},
        {"id": "mode", "kind": "radio", "label": "Existing", "value": "ask",
         "choices": [("ask", "Ask"), ("over", "Overwrite"), ("skip", "Skip")]},
        {"id": "mask", "kind": "combo", "label": "Mask", "value": "*",
         "history": ["*.py", "R&D*"]},
    ]


def _run(batches, size=SIZE, **kw):
    """Open the form on F5, feed ``batches``; ``(result, frames, app)``."""
    app = App(cols=size[0], rows=size[1])
    got = []

    def capture(app_, key):
        if key != "F5":
            return key
        res = dialogs.form_dialog(app_, "Copy", _fields(), **kw)
        # the harness quits a dialog the script left open: that is no answer
        got.append(res if app_._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=size).run([["F5"]] + batches)
    return (got[0] if got else "still open"), frames, app


def _find(frames, text):
    """The position of ``text`` in the latest frame that shows it."""
    for f in reversed(frames):
        at = f.find(text)
        if at:
            return at
    raise AssertionError("not on screen: %r" % text)


def _probe(text, size=SIZE):
    _res, frames, _app = _run([[]], size=size)
    return _find(frames, text)


def _click(x, y):
    return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]


class TestKeyboard(unittest.TestCase):
    def test_round_trip_of_every_kind(self):
        keys = [["/", "x"], ["TAB"], ["b"], ["TAB"], ["s", "e", "c"], ["TAB"], [" "],
                ["TAB"], ["RIGHT"], ["TAB"], ["ENTER"]]
        res, frames, _app = _run(keys)
        self.assertEqual(res, {"to": "/x", "name": "ab", "pw": "sec", "keep": True,
                               "mode": "over", "mask": "*", "button": "ok"})
        seen = "\n".join(f.text() for f in frames)
        self.assertIn("Copy 3 files to:", seen)
        self.assertNotIn("sec", seen)
        self.assertIn("•••", seen)

    def test_escape_and_cancel_button_return_none(self):
        self.assertIsNone(_run([["ESCAPE"]])[0])
        # Shift+Tab from the first field lands on the last button: Cancel
        self.assertIsNone(_run([["BACKTAB"], ["ENTER"]])[0])

    def test_validation_error_keeps_the_form_open(self):
        seen = []

        def validate(v):
            seen.append(v["name"])
            return "name too short" if len(v["name"]) < 2 else None

        res, frames, _app = _run([["ENTER"], ["TAB"], ["b"], ["ENTER"]], validate=validate)
        self.assertEqual(seen, ["a", "ab"])
        self.assertEqual(res["name"], "ab")
        self.assertTrue(any(f.find("name too short") for f in frames))

    def test_custom_buttons_name_the_one_pressed(self):
        buttons = [("over", "Overwrite"), ("skip", "Skip"), ("cancel", "Cancel")]
        res = _run([["BACKTAB"], ["BACKTAB"], ["ENTER"]], buttons=buttons)[0]
        self.assertEqual(res["button"], "skip")
        self.assertEqual(_run([["ENTER"]], buttons=buttons)[0]["button"], "over")

    def test_path_completion_common_prefix_then_list(self):
        res, frames, _app = _run([["DOWN"], ["DOWN"], ["DOWN"], ["ENTER"], ["ENTER"]])
        self.assertEqual(res["to"], "/tmp/beta/")       # "/tmp/", the list, 2nd row
        self.assertTrue(any(f.find("/tmp/alpha/") for f in frames))

    def test_combo_history_is_taken_as_text(self):
        keys = [["TAB"]] * 5 + [["DOWN"], ["DOWN"], ["ENTER"], ["ENTER"]]
        self.assertEqual(_run(keys)[0]["mask"], "R&D*")

    def test_paste_goes_into_the_focused_field(self):
        self.assertEqual(_run([[("PASTE", "/srv")], ["ENTER"]])[0]["to"], "/srv")


class TestMouse(unittest.TestCase):
    def test_click_check_radio_and_ok(self):
        kx, ky = _probe("Keep dates")
        ox, oy = _probe("Skip")
        res = _run([_click(kx, ky), _click(ox, oy), _click(*_probe(" OK "))])[0]
        self.assertEqual((res["keep"], res["mode"]), (True, "skip"))

    def test_click_list_arrow_opens_history(self):
        _x, my = _probe("Mask")
        _res, frames, _app = _run([[]])
        ax = next(f.row(my).index("▾") for f in frames if "▾" in f.row(my))
        res, frames, _app = _run([_click(ax, my), ["ENTER"], ["ENTER"]])
        self.assertEqual(res["mask"], "*.py")

    def test_click_cancel(self):
        self.assertIsNone(_run([_click(*_probe("Cancel"))])[0])


class TestShape(unittest.TestCase):
    def test_short_screen_scrolls_to_the_focused_field(self):
        res, frames, _app = _run([["TAB"]] * 5 + [["x"]], size=(60, 9))
        self.assertEqual(res, "still open")
        self.assertTrue(any(f.find("Mask") for f in frames))

    def test_narrow_screen_stacks_the_radio_group(self):
        _res, frames, _app = _run([[]], size=(34, 30))
        rows = [_find(frames, t)[1] for t in ("Ask", "Overwrite", "Skip")]
        self.assertEqual(rows, sorted(set(rows)))

    def test_bad_specs_raise(self):
        app = App(cols=80, rows=24)
        for fields in ([{"id": "a", "kind": "nope"}],
                       [{"id": "button", "kind": "text"}],
                       [{"id": "a", "kind": "text"}, {"id": "a", "kind": "text"}]):
            with self.assertRaises(ValueError):
                dialogs.form_dialog(app, "t", fields)


def _form(fields, batches, size=SIZE):
    """Open a form of ``fields`` on F5; ``(result, frames)``."""
    app = App(cols=size[0], rows=size[1])
    got = []

    def capture(app_, key):
        if key != "F5":
            return key
        res = dialogs.form_dialog(app_, "Form", fields)
        got.append(res if app_._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=size).run([["F5"]] + batches)
    return (got[0] if got else "still open"), frames


class TestRobustness(unittest.TestCase):
    def test_a_completion_that_raises_or_returns_none(self):
        def boom(text):
            raise OSError("gone")

        for complete in (boom, lambda text: None):
            res = _form([{"id": "p", "kind": "path", "value": "a", "complete": complete}],
                        [["DOWN"], ["ENTER"]])[0]
            self.assertEqual(res, {"p": "a", "button": "ok"})

    def test_a_field_without_an_id_is_a_value_error(self):
        app = App(cols=80, rows=24)
        with self.assertRaises(ValueError):
            dialogs.form_dialog(app, "t", [{"kind": "text", "label": "x"}])

    def test_typing_after_the_wheel_shows_the_field(self):
        fields = [{"id": "f%d" % i, "kind": "text", "label": "Field%d" % i} for i in range(12)]
        wheel = [("MOUSE_WHEEL_DOWN", 30, 4, None)]
        _res, frames = _form(fields, [wheel] * 8, size=(70, 12))
        shown = [f for f in frames if f.find("Field11")]
        self.assertTrue(shown)
        self.assertIsNone(shown[-1].find("Field0 "))
        _res, frames = _form(fields, [wheel] * 8 + [["z"]], size=(70, 12))
        last = [f for f in frames if f.find("Field")][-1]
        self.assertIsNotNone(last.find("Field0 "))
        self.assertIsNotNone(last.find("z"))

    def test_a_long_history_is_capped_and_scrolls(self):
        history = ["item%02d" % i for i in range(40)]
        fields = [{"id": "m", "kind": "combo", "label": "Mask", "history": history}]
        _res, frames = _form(fields, [["DOWN"]])
        rows = max(sum("item" in f.row(y) for y in range(f.rows)) for f in frames)
        self.assertEqual(rows, 8)
        res = _form(fields, [["DOWN"], ["END"], ["ENTER"], ["ENTER"]])[0]
        self.assertEqual(res["m"], "item39")

    def test_the_list_opens_upward_when_there_is_no_room_below(self):
        fields = [{"id": "t%d" % i, "kind": "text", "label": "T%d" % i} for i in range(8)]
        fields.append({"id": "m", "kind": "combo", "label": "Mask",
                       "history": ["item%02d" % i for i in range(40)]})
        _res, frames = _form(fields, [["TAB"]] * 8 + [["DOWN"]], size=(80, 18))
        frame = next(f for f in reversed(frames) if f.find("item00"))
        field = next(f.find("Mask") for f in frames if f.find("Mask"))[1]
        rows = [y for y in range(frame.rows) if "item" in frame.row(y)]
        self.assertEqual(len(rows), 8)
        self.assertLess(max(rows), field)

    def test_click_a_text_field_and_type(self):
        fields = [{"id": "a", "kind": "text", "label": "First"},
                  {"id": "b", "kind": "text", "label": "Second", "value": "xy"}]
        _res, frames = _form(fields, [[]])
        x, y = next(f.find("Second") for f in frames if f.find("Second"))
        fx = next(f.row(y).index("▏") for f in frames if f.find("Second"))
        # the second cell of the field: the caret goes between x and y
        res = _form(fields, [_click(fx + 2, y), ["-"], ["ENTER"]])[0]
        self.assertEqual(res, {"a": "", "b": "x-y", "button": "ok"})


if __name__ == "__main__":
    unittest.main()
