"""
U6.3 (conmux plan): menus without a permanent bar row, and per-application
config blocks.

* ``App.open_menubar(index)``: with ``chrome="none"`` the bar is drawn over
  row 0 while a menu is open and row 0 is the page's again after; F10, the
  config's menu key and Alt+letter open it there too; with ``"one-row"``
  and ``"two-row"`` the drawn row is used as before.
* ``config.load(app=...)`` / ``config.save(cfg, app=...)``: an application's
  keys live under ``"apps"`` and survive console_ui's own load/save; a file
  without the block loads exactly as before.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import config  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import Label  # noqa: E402

COLS, ROWS = 50, 12


def _app(chrome):
    app = App(cols=COLS, rows=ROWS, system_menu=False)     # File is the first menu
    app.intro = None
    app.chrome = chrome
    picked = []
    app.menubar = [("&File", [{"label": "&New", "action": lambda a: picked.append("new")},
                              {"label": "&Open", "action": lambda a: picked.append("open")}]),
                   ("&Edit", [{"label": "&Copy", "action": lambda a: picked.append("copy")}])]
    app.add(Label(0, 0, "page row zero"))
    return app, picked


class OnDemandBarTests(unittest.TestCase):
    def test_f10_with_no_menu_row_draws_the_bar_while_open(self):
        app, picked = _app("none")
        h = Harness(app, size=(COLS, ROWS))
        frames = h.run([["F10"], ["DOWN"], ["ENTER"]])
        self.assertTrue(h.initial.row(0).startswith("page row zero"))
        open_frame = frames[0]
        self.assertIn("File", open_frame.row(0))
        self.assertIn("Edit", open_frame.row(0))
        self.assertIn("New", open_frame.row(2))         # the dropdown under it
        self.assertEqual(picked, ["open"])
        self.assertTrue(frames[-1].row(0).startswith("page row zero"))
        self.assertEqual(app._menu_x, [])
        self.assertIsNone(app._bar_open)

    def test_the_open_menu_is_marked_and_arrows_switch(self):
        app, picked = _app("none")
        frames = Harness(app, size=(COLS, ROWS)).run([["F10"], ["RIGHT"], ["ENTER"]])
        x0 = app._menu_spans()[0][0]
        self.assertEqual(frames[0].bg[x0], "selBg")
        x1 = app._menu_spans()[1][0]
        self.assertEqual(frames[1].bg[x1], "selBg")
        self.assertEqual(picked, ["copy"])

    def test_alt_letter_and_the_menu_key_open_it(self):
        app, picked = _app("none")
        Harness(app, size=(COLS, ROWS)).run([["ALT_e"], ["ENTER"]])
        self.assertEqual(picked, ["copy"])
        app.apply_config({"keys": {"menu": "F2"}})
        Harness(app, size=(COLS, ROWS)).run([["F2"], ["ENTER"]])
        self.assertEqual(picked, ["copy", "new"])

    def test_escape_closes_it_and_runs_nothing(self):
        app, picked = _app("none")
        frames = Harness(app, size=(COLS, ROWS)).run([["F10"], ["ESCAPE"]])
        self.assertEqual(picked, [])
        self.assertTrue(frames[-1].row(0).startswith("page row zero"))

    def test_open_menubar_by_index(self):
        app, picked = _app("none")
        with mock.patch.object(app, "_menu_loop", return_value=0) as loop:
            app.open_menubar(1)
        self.assertEqual(picked, ["copy"])
        self.assertEqual(loop.call_args[0][0], app._menu_spans()[1][0] - 1)

    def test_f10_with_one_row_chrome_opens_the_menus(self):
        app, picked = _app("one-row")
        frames = Harness(app, size=(COLS, ROWS)).run([["F10"], ["ENTER"]])
        self.assertIn("New", frames[0].row(2))
        self.assertEqual(picked, ["new"])
        self.assertIsNone(app._bar_open)               # the row was there already

    def test_two_row_chrome_is_unchanged(self):
        app, picked = _app("two-row")
        Harness(app, size=(COLS, ROWS)).run([["F10"], ["DOWN"], ["ENTER"]])
        self.assertEqual(picked, ["open"])

    def test_without_menus_nothing_opens(self):
        app = App(cols=COLS, rows=ROWS)
        app.chrome = "none"
        with mock.patch.object(app, "_menu_loop") as loop:
            app.open_menubar()
        loop.assert_not_called()


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._d.name, "config.json")
        self._env = mock.patch.dict(os.environ, {"CONUI_CONFIG": self.path})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._d.cleanup()

    def raw(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)


class ConfigNamespaceTests(_Tmp):
    def test_a_namespaced_key_survives_load_and_save(self):
        config.save({"prefix": "CTRL_B", "status": {"clock": True}}, app="conmux")
        config.save({"theme": "amber", "bogus": 1})            # console_ui's own
        self.assertEqual(config.load(), {"theme": "amber"})
        self.assertEqual(config.load(app="conmux"),
                         {"prefix": "CTRL_B", "status": {"clock": True}})
        config.save(config.load())                              # round trip
        self.assertEqual(config.load(app="conmux")["prefix"], "CTRL_B")
        config.save_pref("lang", "hu")
        self.assertEqual(config.load(app="conmux")["prefix"], "CTRL_B")
        self.assertEqual(config.load(), {"theme": "amber", "lang": "hu"})

    def test_apps_do_not_see_each_other(self):
        config.save({"a": 1}, app="one")
        config.save({"b": 2}, app="two")
        self.assertEqual(config.load(app="one"), {"a": 1})
        self.assertEqual(config.load(app="two"), {"b": 2})
        self.assertEqual(config.load(app="three"), {})
        self.assertEqual(self.raw()["apps"], {"one": {"a": 1}, "two": {"b": 2}})

    def test_an_app_save_keeps_the_rest_of_the_file(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"theme": "dracula", "keys": {"quit": "CTRL_X"}, "junk": 3}, f)
        config.save({"x": 1}, app="conmux")
        raw = self.raw()
        self.assertEqual(raw["theme"], "dracula")
        self.assertEqual(raw["junk"], 3)
        self.assertEqual(config.load(), {"theme": "dracula", "keys": {"quit": "CTRL_X"}})

    def test_existing_files_load_unchanged(self):
        old = {"theme": "dracula", "lang": "hu", "keys": {"quit": "CTRL_X", "x": 1}}
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(old, f)
        self.assertEqual(config.load(),
                         {"theme": "dracula", "lang": "hu", "keys": {"quit": "CTRL_X"}})
        self.assertEqual(config.load(app="conmux"), {})
        config.save(config.load())
        self.assertNotIn("apps", self.raw())

    def test_missing_or_malformed_file_and_bad_blocks(self):
        self.assertEqual(config.load(app="conmux"), {})
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"apps": {"conmux": [1, 2]}, "theme": "amber"}, f)
        self.assertEqual(config.load(app="conmux"), {})
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        with self.assertLogs("console_ui.config", level="WARNING"):
            self.assertEqual(config.load(app="conmux"), {})

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            config.load(app="")
        with self.assertRaises(ValueError):
            config.save({}, app=3)
        with self.assertRaises(TypeError):
            config.save([1], app="conmux")

    def test_explicit_path(self):
        other = os.path.join(self._d.name, "o.json")
        config.save({"k": "v"}, other, app="demo")
        self.assertEqual(config.load(other, app="demo"), {"k": "v"})
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
