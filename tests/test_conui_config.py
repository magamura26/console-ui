"""
Tests for console_ui/config.py and App.apply_config: load() from
$CONUI_CONFIG / the default path, tolerant parsing, save() / save_pref()
(never creating a file unasked), and the system menu persisting picks.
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

from console_ui import config, i18n, keyboard  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.dir = self._d.name
        self.path = os.path.join(self.dir, "config.json")
        self._env = mock.patch.dict(os.environ, {"CONUI_CONFIG": self.path})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._d.cleanup()

    def write(self, obj, raw=None):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(raw if raw is not None else json.dumps(obj))


class TestLoad(_Tmp):
    def test_missing_file_is_empty(self):
        self.assertEqual(config.load(), {})
        self.assertFalse(os.path.exists(self.path))

    def test_env_var_wins_and_keys_filtered(self):
        self.write({"theme": "dracula", "lang": "hu", "esc_timeout": 0.05,
                    "intro": "windows", "intro_fade": True,
                    "keys": {"quit": "CTRL_X", "bogus": "F9", "help": 3},
                    "junk": 1})
        cfg = config.load()
        self.assertEqual(cfg, {"theme": "dracula", "lang": "hu", "esc_timeout": 0.05,
                               "intro": "windows", "intro_fade": True,
                               "keys": {"quit": "CTRL_X"}})

    def test_explicit_path_beats_env(self):
        other = os.path.join(self.dir, "o.json")
        with open(other, "w") as f:
            json.dump({"theme": "amber"}, f)
        self.assertEqual(config.load(other), {"theme": "amber"})

    def test_malformed_is_empty_and_logged(self):
        self.write(None, raw="{not json")
        with self.assertLogs("console_ui.config", level="WARNING"):
            self.assertEqual(config.load(), {})
        self.write(None, raw="[1, 2]")
        self.assertEqual(config.load(), {})

    def test_default_path_platforms(self):
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\x\AppData\Roaming"}):
            self.assertEqual(config.default_path(),
                             os.path.join(r"C:\Users\x\AppData\Roaming", "conui", "config.json"))
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg"}):
            self.assertEqual(config.default_path(),
                             os.path.join("/tmp/xdg", "conui", "config.json"))
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"HOME": "/home/u", "USERPROFILE": "/home/u"},
                                 clear=False):
            os.environ.pop("XDG_CONFIG_HOME", None)
            self.assertEqual(config.default_path(),
                             os.path.join("/home/u", ".config", "conui", "config.json"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CONUI_CONFIG", None)
            self.assertEqual(config.path(), config.default_path())


class TestSave(_Tmp):
    def test_save_creates_dir_and_round_trips(self):
        p = os.path.join(self.dir, "deep", "cfg.json")
        config.save({"theme": "mono", "junk": 1, "keys": {"copy": "F7"}}, p)
        self.assertEqual(config.load(p), {"theme": "mono", "keys": {"copy": "F7"}})

    def test_save_pref_never_creates_a_file(self):
        self.assertFalse(config.save_pref("theme", "mono"))
        self.assertFalse(os.path.exists(self.path))

    def test_save_pref_updates_existing_and_keeps_unknown_keys(self):
        self.write({"theme": "amber", "junk": {"keep": 1}})
        self.assertTrue(config.save_pref("theme", "mono"))
        self.assertTrue(config.save_pref("keys.quit", "CTRL_X"))
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw, {"theme": "mono", "junk": {"keep": 1},
                               "keys": {"quit": "CTRL_X"}})

    def test_save_pref_on_broken_file_is_false(self):
        self.write(None, raw="nope")
        self.assertFalse(config.save_pref("theme", "mono"))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "nope")


class TestApplyConfig(_Tmp):
    def _app(self):
        return App(transport=PipeTransport(60, 16))

    def test_apply_sets_everything(self):
        app = self._app()
        saved = keyboard.ESC_TIMEOUT
        try:
            app.apply_config({"theme": "dracula", "lang": "de", "esc_timeout": 0.07,
                              "intro": "wipe", "intro_fade": True,
                              "keys": {"quit": "CTRL_X", "menu": "F2",
                                       "help": "F3", "copy": "F4"}})
            self.assertEqual(app.theme_key, "dracula")
            self.assertEqual(i18n.lang, "de")
            self.assertEqual(keyboard.ESC_TIMEOUT, 0.07)
            self.assertEqual(app.intro, "wipe")
            self.assertTrue(app.intro_fade)
            self.assertEqual((app.quit_key, app.menu_key, app.tooltip_key, app.copy_key),
                             ("CTRL_X", "F2", "F3", "F4"))
            app._running = True
            app._dispatch("CTRL_X")
            self.assertFalse(app._running)
        finally:
            keyboard.ESC_TIMEOUT = saved
            i18n.set("en")

    def test_apply_ignores_garbage(self):
        app = self._app()
        saved = keyboard.ESC_TIMEOUT
        theme, intro_ = app.theme_key, app.intro
        try:
            app.apply_config({"theme": "nope", "lang": "zz", "esc_timeout": "fast",
                              "intro": "spiral", "intro_fade": "yes",
                              "keys": {"quit": 5}})
            self.assertEqual(app.theme_key, theme)
            self.assertEqual(app.intro, intro_)
            self.assertFalse(app.intro_fade)
            self.assertEqual(keyboard.ESC_TIMEOUT, saved)
            self.assertIsNone(app.quit_key)
            self.assertIs(app.apply_config({}), app)
            self.assertIs(app.apply_config(None), app)
        finally:
            keyboard.ESC_TIMEOUT = saved

    def test_menu_key_from_config(self):
        app = self._app()
        app.menubar = [("&File", [{"label": "&Quit", "action": lambda a: a.quit()}])]
        app.apply_config({"keys": {"menu": "F2"}})
        with mock.patch.object(app, "_run_menubar") as rm:
            app._dispatch("F2")
        rm.assert_called_once_with(0)

    def test_system_menu_picks_persist_only_into_an_existing_file(self):
        app = self._app()
        with mock.patch.object(app, "choose", return_value=0):
            app.pick_theme()                      # no file: nothing created
        self.assertFalse(os.path.exists(self.path))
        self.write({"theme": "amber"})
        from console_ui import themes
        first = themes.ordered()[0]
        with mock.patch.object(app, "choose", return_value=0):
            app.pick_theme()
            langs = i18n.available()
            app.pick_lang()
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw["theme"], first)
            self.assertEqual(raw["lang"], langs[0][0])
        finally:
            i18n.set("en")


if __name__ == "__main__":
    unittest.main()
