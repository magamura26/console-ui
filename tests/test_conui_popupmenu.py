"""
Headless tests for menus.popup_menu: disabled rows, separators, check marks,
hints and the submenu, by keyboard and mouse.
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

from console_ui.app import App  # noqa: E402
from console_ui.menus import popup_menu  # noqa: E402
from console_ui.testing import Harness  # noqa: E402

SIZE = (80, 24)


def _run(batches, at=(5, 3), items=None):
    """Open the menu on F5, feed ``batches``; ``(label, ran, frames)``."""
    app = App(cols=SIZE[0], rows=SIZE[1])
    ran, got = [], []
    if items is None:
        items = [
            {"label": "&Copy", "hint": "F5", "action": lambda a: ran.append("copy")},
            {"label": "&Paste", "disabled": True, "action": lambda a: ran.append("paste")},
            "-",
            {"label": "&Hidden files", "checked": True},
            {"label": "&Sort", "submenu": [
                {"label": "&Name", "checked": True},
                {"label": "Si&ze", "action": lambda a: ran.append("size")},
            ]},
        ]

    def capture(a, key):
        if key != "F5":
            return key
        pick = popup_menu(a, at[0], at[1], items)
        # the harness quits a menu the script left open: that is no answer
        got.append((pick and pick["label"]) if a._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=SIZE).run([["F5"]] + batches)
    return (got[0] if got else "still open"), ran, frames


def _find(frames, text):
    for f in reversed(frames):
        at = f.find(text)
        if at:
            return at
    raise AssertionError("not on screen: %r" % text)


def _click(x, y):
    return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]


class TestKeyboard(unittest.TestCase):
    def test_draws_marks_hints_and_runs_the_action(self):
        label, ran, frames = _run([["ENTER"]])
        self.assertEqual((label, ran), ("&Copy", ["copy"]))
        seen = "\n".join(f.text() for f in frames)
        for want in ("Copy", "F5", "✓ Hidden files", "Sort", "►", "├"):
            self.assertIn(want, seen)

    def test_disabled_and_separator_are_skipped(self):
        self.assertEqual(_run([["DOWN"], ["ENTER"]])[0], "&Hidden files")
        self.assertEqual(_run([["p"]])[0], "still open")

    def test_submenu_by_keys(self):
        label, ran, _f = _run([["END"], ["RIGHT"], ["DOWN"], ["ENTER"]])
        self.assertEqual((label, ran), ("Si&ze", ["size"]))
        self.assertEqual(_run([["s"], ["z"]])[1], ["size"])
        # Left / Esc close the submenu only
        self.assertEqual(_run([["s"], ["LEFT"], ["c"]])[0], "&Copy")
        self.assertEqual(_run([["s"], ["ESCAPE"], ["c"]])[0], "&Copy")
        self.assertIsNone(_run([["ESCAPE"]])[0])

    def test_two_levels_of_submenu_are_refused(self):
        app = App(cols=80, rows=24)
        items = [{"label": "a", "submenu": [{"label": "b", "submenu": []}]}]
        with self.assertRaises(ValueError):
            popup_menu(app, 0, 0, items)


class TestMouse(unittest.TestCase):
    def test_disabled_row_ignores_clicks_and_outside_closes(self):
        x, y = _find(_run([[]])[2], "Paste")
        label, ran, _f = _run([_click(x, y)])
        self.assertEqual((label, ran), ("still open", []))
        self.assertIsNone(_run([_click(70, 20)])[0])

    def test_submenu_by_click(self):
        sx, sy = _find(_run([[]])[2], "Sort")
        zx, zy = _find(_run([_click(sx, sy)])[2], "Size")
        label, ran, _f = _run([_click(sx, sy), _click(zx, zy)])
        self.assertEqual((label, ran), ("Si&ze", ["size"]))

    def test_hover_moves_the_highlight(self):
        sx, sy = _find(_run([[]])[2], "Sort")
        frames = _run([[("MOUSE_MOVE", sx, sy, None)]])[2]
        _find(frames, "Size")

    def test_menu_at_the_edge_stays_on_screen_and_submenu_flips(self):
        frames = _run([["END"], ["RIGHT"]], at=(79, 23))[2]
        sx, _sy = _find(frames, "Sort")
        nx, _ny = _find(frames, "Name")
        self.assertLess(nx, sx)


class TestNothingToPick(unittest.TestCase):
    def items(self, ran):
        return [{"label": "&Copy", "disabled": True, "action": lambda a: ran.append("copy")},
                "-",
                {"label": "&Delete", "disabled": True,
                 "action": lambda a: ran.append("delete")}]

    def test_keys_never_choose_a_disabled_row(self):
        for keys in (["END", "ENTER"], ["HOME", "ENTER"], ["DOWN", "ENTER"], ["c"], [" "]):
            ran = []
            label, _r, _f = _run([[k] for k in keys], items=self.items(ran))
            self.assertEqual((label, ran), ("still open", []), keys)

    def test_clicks_never_choose_a_disabled_row(self):
        ran = []
        x, y = _find(_run([[]], items=self.items(ran))[2], "Delete")
        label, _r, _f = _run([_click(x, y)], items=self.items(ran))
        self.assertEqual((label, ran), ("still open", []))

    def test_only_separators(self):
        for keys in (["END", "ENTER"], ["HOME", "ENTER"]):
            label = _run([[k] for k in keys], items=["-", None, {"sep": True}])[0]
            self.assertEqual(label, "still open", keys)

    def test_an_empty_submenu_is_a_disabled_row_without_an_arrow(self):
        items = [{"label": "&Open with", "submenu": []}, {"label": "&Quit"}]
        label, _r, frames = _run([["o"], ["RIGHT"], ["ENTER"]], items=items)
        self.assertEqual(label, "&Quit")
        self.assertFalse(any(f.find("►") for f in frames))


class TestLongMenu(unittest.TestCase):
    ITEMS = [{"label": "row %02d" % i} for i in range(60)]

    def test_it_scrolls_to_the_last_row(self):
        label, _r, frames = _run([["END"]], items=self.ITEMS)
        _find(frames, "row 59")
        _find(frames, "▲")
        self.assertEqual(_run([["END"], ["ENTER"]], items=self.ITEMS)[0], "row 59")

    def test_a_click_picks_the_row_shown(self):
        x, y = _find(_run([["END"]], items=self.ITEMS)[2], "row 50")
        self.assertEqual(_run([["END"], _click(x, y)], items=self.ITEMS)[0], "row 50")


if __name__ == "__main__":
    unittest.main()
