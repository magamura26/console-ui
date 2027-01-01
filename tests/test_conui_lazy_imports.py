"""
Group F1 (render performance): ``import console_ui`` no longer imports
``inspect``, ``shutil``, ``subprocess``, ``logging``, ``decimal`` and friends,
the theme table reads a file on first access, and nothing a module used to
expose has disappeared.

* subprocess checks of what ``import console_ui`` and a first frame import;
* every name in ``tests/fixtures/conui_names_2_14_2.json`` (the namespace of
  the touched modules as of 2.14.2) still resolves, is listed by ``dir`` and
  the lazy stdlib ones are the stdlib modules;
* ``termsize.get_terminal_size`` against ``shutil.get_terminal_size``;
* ``themes.THEMES`` (``ThemeMap``) as a mapping;
* ``i18n``, ``forms.PanelHandler``, ``App._theme_preview`` and the click
  signature probe after their imports moved.
"""
import functools
import importlib
import inspect
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import app as app_mod  # noqa: E402
from console_ui import forms, i18n, termsize, themes  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.themes import ThemeMap  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

BANNED = ("inspect", "subprocess", "shutil", "traceback", "decimal", "logging",
          "datetime", "pathlib", "random", "contextlib", "signal", "calendar",
          "fnmatch", "bz2", "lzma", "tempfile", "colorsys", "string", "html",
          "base64")
FIXTURE = os.path.join(REPO, "tests", "fixtures", "conui_names_2_14_2.json")


def _child(code):
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("CONUI_THEMES_DIR", None)
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_PROBE = ("import json, sys; names = %r; {body}; "
          "print(json.dumps([m for m in names if m in sys.modules]))" % (BANNED,))
_BASE = None


def _baseline():
    """Banned modules a bare interpreter already has (a sitecustomize may)."""
    global _BASE
    if _BASE is None:
        _BASE = set(_child(_PROBE.format(body="pass")))
    return _BASE


class ImportsStayLazy(unittest.TestCase):
    def test_bare_import_loads_none_of_the_heavy_modules(self):
        got = set(_child(_PROBE.format(body="import console_ui")))
        self.assertEqual(got - _baseline(), set())

    def test_first_frame_loads_none_of_them_either(self):
        body = ("import console_ui\n"
                "from console_ui import App\n"
                "from console_ui.widgets import Panel, Button\n"
                "from console_ui.transport import PipeTransport\n"
                "a = App(cols=60, rows=20, transport=PipeTransport(60, 20))\n"
                "a.add(Panel(2, 2, 30, 5, 'x')); a.add(Button(4, 4, '&Q'))\n"
                "a.repaint()")
        code = _PROBE.format(body="exec(%r)" % body)
        got = set(_child(code))
        self.assertEqual(got - _baseline(), set())

    def test_feature_modules_are_not_imported_by_a_bare_import(self):
        mods = _child("import sys, json, console_ui; print(json.dumps(sorted("
                      "m for m in sys.modules if m.startswith('console_ui'))))")
        for name in ("intro", "calendar_model", "designer", "spec", "markdown",
                     "imagefmt", "termgfx", "widgets_image", "widgets_data",
                     "widgets_ext", "widgets_input", "widgets_layout", "dialogs",
                     "filepicker", "pathfield", "folder_tree"):
            self.assertNotIn("console_ui." + name, mods)

    def test_package_still_exposes_the_submodules_it_used_to(self):
        code = ("import json, console_ui; print(json.dumps([console_ui.intro.EFFECTS,"
                " console_ui.calendar_model.cal_grid(2024, 2)[0], console_ui.forms.__name__]))")
        effects, week, name = _child(code)
        self.assertEqual(effects, ["wipe", "dissolve", "windows"])
        self.assertEqual(week, [0, 0, 0, 1, 2, 3, 4])
        self.assertEqual(name, "console_ui.forms")


class NamespaceKept(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, encoding="utf-8") as f:
            cls.names = json.load(f)

    def test_every_recorded_name_resolves_and_is_listed(self):
        lost = []
        for modname, names in sorted(self.names.items()):
            mod = importlib.import_module(modname)
            listed = set(dir(mod))
            for n in names:
                if not hasattr(mod, n):
                    lost.append("%s.%s resolves no more" % (modname, n))
                elif n not in listed:
                    lost.append("%s.%s is not in dir()" % (modname, n))
        self.assertEqual(lost, [])

    def test_lazy_stdlib_names_are_the_stdlib_modules(self):
        table = {
            "console_ui.app": ("shutil", "signal", "datetime", "inspect", "json",
                               "subprocess", "contextlib", "threading"),
            "console_ui.widgets": ("datetime", "decimal", "inspect", "random"),
            "console_ui.i18n": ("datetime", "json", "logging", "string"),
            "console_ui.themes": ("json", "colorsys"),
            "console_ui.transport": ("json", "queue", "shutil"),
            "console_ui.keyboard_win": ("shutil", "threading"),
            "console_ui.forms": ("logging",),
            "console_ui.textfx": ("random",),
            "console_ui.widgets_ext": ("random",),
            "console_ui.markdown": ("html",),
            "console_ui.termgfx": ("base64",),
            "console_ui.clipboard": ("base64",),
            "console_ui.config": ("logging",),
        }
        for modname, attrs in table.items():
            mod = importlib.import_module(modname)
            for a in attrs:
                self.assertIs(getattr(mod, a), importlib.import_module(a), (modname, a))

    def test_lazy_members_are_the_real_objects(self):
        import pathlib
        from console_ui import calendar_model, intro
        self.assertIs(app_mod.cal_grid, calendar_model.cal_grid)
        self.assertIs(app_mod.cal_move, calendar_model.cal_move)
        self.assertIs(app_mod.intro, intro)
        import console_ui
        self.assertIs(console_ui.intro, intro)
        self.assertIs(console_ui.calendar_model, calendar_model)
        self.assertIs(i18n.Path, pathlib.Path)
        self.assertIs(themes.Path, pathlib.Path)
        self.assertIsInstance(i18n.LIB_DIR, pathlib.Path)
        self.assertEqual(i18n.LIB_DIR, pathlib.Path(i18n.__file__).resolve().parent / "i18n")
        self.assertIsInstance(themes._THEMES_DIR, pathlib.Path)
        self.assertEqual(themes._THEMES_DIR, pathlib.Path(themes.__file__).parent / "themes")
        self.assertIsInstance(i18n._log, logging.Logger)
        self.assertEqual(i18n._log.name, "console_ui.i18n")
        self.assertTrue(issubclass(forms.PanelHandler, logging.Handler))
        self.assertIsNotNone(i18n._FMT)
        self.assertEqual(i18n._Formatter.__name__, "_Formatter")
        from console_ui import config
        self.assertEqual(config._log.name, "console_ui.config")

    def test_unknown_attribute_still_raises(self):
        for mod in (app_mod, i18n, themes, forms):
            with self.assertRaises(AttributeError):
                getattr(mod, "no_such_name_here")

    def test_star_import_of_i18n_still_works(self):
        ns = {}
        exec("from console_ui.i18n import *", ns)
        for n in i18n.__all__:
            self.assertIn(n, ns)
        self.assertEqual(ns["LIB_DIR"], i18n.LIB_DIR)
        self.assertNotIn("set", ns)         # the builtins are not shadowed
        self.assertNotIn("list", ns)


def _env(**kw):
    """mock.patch.dict that sets (or, for None, removes) COLUMNS and LINES."""
    patch = mock.patch.dict(os.environ)
    patch.start()
    for k in ("COLUMNS", "LINES"):
        os.environ.pop(k, None)
    for k, v in kw.items():
        if v is not None:
            os.environ[k] = v
    return patch


def _shutil_fills_zeroes():
    """Whether ``shutil.get_terminal_size`` of this Python takes the fallback
    for a dimension the terminal reports as zero. An older one (Python 3.9)
    returns the zero. Call it with COLUMNS and LINES unset."""
    with mock.patch("os.get_terminal_size", lambda fd: os.terminal_size((0, 0))):
        return tuple(shutil.get_terminal_size((7, 5))) == (7, 5)


class TermSize(unittest.TestCase):
    def _same(self, fallback=None, query=None, like_shutil=True):
        """The size from ``termsize``, checked against ``shutil`` unless
        ``like_shutil`` is false."""
        args = () if fallback is None else (fallback,)
        patches = []
        if query is not None:
            patches.append(mock.patch("os.get_terminal_size", query))
        for p in patches:
            p.start()
        try:
            want = shutil.get_terminal_size(*args)
            got = termsize.get_terminal_size(*args)
        finally:
            for p in patches:
                p.stop()
        if like_shutil:
            self.assertEqual(got, want)
        self.assertIsInstance(got, os.terminal_size)
        return got

    def test_environment_wins_when_positive(self):
        p = _env(COLUMNS="132", LINES="43")
        self.addCleanup(p.stop)
        self.assertEqual(tuple(self._same()), (132, 43))

    def test_one_variable_the_other_from_the_terminal(self):
        p = _env(COLUMNS="90", LINES=None)
        self.addCleanup(p.stop)
        got = self._same(query=lambda fd: os.terminal_size((70, 33)))
        self.assertEqual(tuple(got), (90, 33))

    def test_unusable_variables_are_ignored(self):
        for cols, lines in (("abc", "xyz"), ("0", "-5"), ("", "12"), ("-3", "40")):
            p = _env(COLUMNS=cols, LINES=lines)
            try:
                self._same(query=lambda fd: os.terminal_size((101, 31)))
            finally:
                p.stop()

    def test_fallback_when_stdout_is_not_a_terminal(self):
        p = _env()
        self.addCleanup(p.stop)

        def boom(fd):
            raise OSError(25, "not a tty")

        self.assertEqual(tuple(self._same(query=boom)), (80, 24))
        self.assertEqual(tuple(self._same((100, 38), query=boom)), (100, 38))

    def test_zero_answer_uses_the_fallback_per_dimension(self):
        p = _env()
        self.addCleanup(p.stop)
        # termsize never gives a zero, whatever the shutil of this Python
        # does: the two are compared only where shutil fills the zero too
        like = _shutil_fills_zeroes()
        got = self._same((77, 55), query=lambda fd: os.terminal_size((0, 20)), like_shutil=like)
        self.assertEqual(tuple(got), (77, 20))
        got = self._same((77, 55), query=lambda fd: os.terminal_size((120, 0)), like_shutil=like)
        self.assertEqual(tuple(got), (120, 55))

    def test_no_stdout_at_all(self):
        p = _env()
        self.addCleanup(p.stop)
        with mock.patch.object(sys, "__stdout__", None):
            self.assertEqual(tuple(termsize.get_terminal_size()), (80, 24))
            self.assertEqual(tuple(shutil.get_terminal_size()), (80, 24))

    def test_the_real_query_agrees_with_shutil(self):
        p = _env()
        self.addCleanup(p.stop)
        self._same()

    def test_transport_goes_through_the_module_function(self):
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fb=None: os.terminal_size((33, 11))):
            from console_ui.transport import TtyTransport
            self.assertEqual(TtyTransport().size(), (33, 11))
            self.assertEqual(TtyTransport().size((5, 6)), (33, 11))

    def test_windows_resize_event_uses_the_module_function(self):
        from console_ui import keyboard_win
        with mock.patch.object(termsize, "get_terminal_size",
                               lambda fb=None: os.terminal_size((50, 12))):
            self.assertEqual(keyboard_win._resize_event(("RESIZE", 9999, 3000, None)),
                             ("RESIZE", 50, 12, None))


def _keys_of(m):
    return list(m)


class ThemeMapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bundled = os.path.join(self.tmp.name, "bundled")
        self.user = os.path.join(self.tmp.name, "user")
        os.mkdir(self.bundled)
        os.mkdir(self.user)
        with open(os.path.join(themes._THEME_DIR_PATH, "dracula.json"), encoding="utf-8") as f:
            self.sample = json.load(f)

    def _write(self, d, key, name=None, **over):
        data = dict(self.sample, name=name or key.title(), **over)
        with open(os.path.join(d, key + ".json"), "w", encoding="utf-8") as f:
            json.dump(data, f)
        return data

    def test_listing_opens_no_file(self):
        reads = []
        real = themes.load_theme
        with mock.patch.object(themes, "load_theme", lambda p: reads.append(p) or real(p)):
            m = ThemeMap()
            self.assertGreaterEqual(len(m), 21)
            self.assertIn("syard", m)
            self.assertNotIn("nope", m)
            self.assertEqual(sorted(_keys_of(m)), sorted(m.keys()))
            self.assertEqual(reads, [])
            m["syard"]
            self.assertEqual(len(reads), 1)
            m["syard"]
            self.assertEqual(len(reads), 1)       # read once

    def test_same_content_and_order_as_the_eager_scan(self):
        eager = themes._scan_dir(themes._THEME_DIR_PATH)
        m = ThemeMap()
        self.assertEqual(list(m), list(eager))
        self.assertEqual(dict(m), eager)
        self.assertEqual(list(m.values()), list(eager.values()))
        self.assertEqual(list(m.items()), list(eager.items()))
        self.assertTrue(m == eager)
        self.assertEqual(m.copy(), eager)
        self.assertEqual(repr(m), repr(eager))
        self.assertEqual(list(reversed(m)), list(reversed(list(eager))))
        self.assertIs(m["dracula"], m["dracula"])
        self.assertIs(m.get("dracula"), m["dracula"])
        self.assertIsNone(m.get("nope"))
        self.assertEqual(m.get("nope", 5), 5)
        with self.assertRaises(KeyError):
            m["nope"]

    def test_module_themes_is_a_theme_map_and_ordered_works(self):
        self.assertIsInstance(themes.THEMES, ThemeMap)
        keys = themes.ordered()
        self.assertEqual(sorted(keys), sorted(themes.THEMES))
        self.assertEqual(themes.ordered(dict(themes.THEMES)), keys)

    def test_assignment_deletion_and_update(self):
        m = ThemeMap(self.bundled, None)
        self._write(self.bundled, "a")
        self._write(self.bundled, "b")
        m = ThemeMap(self.bundled, None)
        mine = dict(self.sample, name="Mine")
        m["mine"] = mine                      # apps register themes this way
        self.assertEqual(list(m), ["a", "b", "mine"])
        self.assertIs(m["mine"], mine)
        m["a"] = dict(mine, name="A2")        # replaces in place
        self.assertEqual(list(m), ["a", "b", "mine"])
        self.assertEqual(m["a"]["name"], "A2")
        del m["b"]
        self.assertEqual(list(m), ["a", "mine"])
        self.assertEqual(len(m), 2)
        m.update({"c": mine})
        self.assertEqual(m.pop("c"), mine)
        self.assertEqual(m.setdefault("z", mine), mine)
        self.assertIn("z", m)

    def test_user_directory_overrides_in_place_and_appends(self):
        self._write(self.bundled, "a", name="bundled A")
        self._write(self.bundled, "b", name="bundled B")
        self._write(self.user, "a", name="user A")
        self._write(self.user, "c", name="user C")
        m = ThemeMap(self.bundled, self.user)
        self.assertEqual(list(m), ["a", "b", "c"])
        self.assertEqual([m[k]["name"] for k in m], ["user A", "bundled B", "user C"])

    def test_broken_file_fails_where_it_is_read(self):
        self._write(self.bundled, "good")
        bad = self._write(self.bundled, "bad")
        del bad["accent"]
        with open(os.path.join(self.bundled, "bad.json"), "w", encoding="utf-8") as f:
            json.dump(bad, f)
        m = ThemeMap(self.bundled, None)
        self.assertEqual(list(m), ["bad", "good"])        # listing is fine
        self.assertEqual(m["good"]["name"], "Good")
        with self.assertRaisesRegex(ValueError, "accent"):
            m["bad"]
        with self.assertRaisesRegex(ValueError, "accent"):
            m["bad"]                                      # failure is not cached
        with self.assertRaisesRegex(ValueError, "accent"):
            m.load_all()
        with self.assertRaisesRegex(ValueError, "accent"):
            dict(m)
        self._write(self.bundled, "bad")                  # fixed on disk
        self.assertEqual(m["bad"]["name"], "Bad")

    def test_not_json_is_a_value_error_too(self):
        with open(os.path.join(self.bundled, "junk.json"), "w", encoding="utf-8") as f:
            f.write("{nope")
        m = ThemeMap(self.bundled, None)
        with self.assertRaises(ValueError):
            m["junk"]

    def test_missing_directory_is_an_empty_map(self):
        m = ThemeMap(os.path.join(self.tmp.name, "gone"), None)
        self.assertEqual(len(m), 0)
        self.assertEqual(list(m), [])

    def test_validate_all_reads_every_bundled_theme(self):
        keys = themes.validate_all()
        self.assertEqual(keys, list(themes.THEMES))
        self.assertGreaterEqual(len(keys), 21)
        for k in keys:
            self.assertEqual(set(themes.THEMES[k]) - {"name"}, set(themes.ROLE_KEYS))

    def test_load_theme_takes_str_and_path(self):
        import pathlib
        p = os.path.join(themes._THEME_DIR_PATH, "dracula.json")
        self.assertEqual(themes.load_theme(p), themes.load_theme(pathlib.Path(p)))


class I18nPieces(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.addCleanup(i18n.reset)

    def test_available_lists_the_bundled_languages(self):
        codes = [c for c, _ in i18n.available()]
        self.assertEqual(codes, ["en", "de", "es", "fr", "hu"])

    def test_add_dir_takes_str_and_path_and_merges(self):
        import pathlib
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "xx.json"), "w", encoding="utf-8") as f:
                json.dump({"_meta": {"language": "Xish"}, "k": "v"}, f)
            i18n.add_dir(pathlib.Path(d))
            i18n.add_dir(d)                              # same directory once
            self.assertEqual(len(i18n._dirs), 2)
            self.assertIn(("xx", "Xish"), i18n.available())
            i18n.set("xx")
            self.assertEqual(i18n.t("k"), "v")

    def test_missing_key_is_logged_once(self):
        with self.assertLogs("console_ui.i18n", level="WARNING") as cm:
            self.assertEqual(i18n.t("no.such.key"), "no.such.key")
            self.assertEqual(i18n.t("no.such.key"), "no.such.key")
        self.assertEqual(len(cm.records), 1)

    def test_placeholders_still_fill(self):
        i18n.load("en")
        i18n._tables["en"]["x.n"] = "{n} of {m} {gone} {n.__class__}"
        self.assertEqual(i18n.t("x.n", n=2, m=5), "2 of 5 {gone} {n.__class__}")

    def test_import_alone_does_not_import_logging_or_read_tables(self):
        mods = _child("import json, sys, console_ui; from console_ui import i18n; "
                      "print(json.dumps([('logging' in sys.modules), bool(i18n._tables), i18n._loaded]))")
        logging_loaded, tables, loaded = mods
        self.assertFalse(tables)
        self.assertFalse(loaded)
        if "logging" not in _baseline():
            self.assertFalse(logging_loaded)


class PanelHandlerStillWorks(unittest.TestCase):
    def test_handler_feeds_the_panel_and_keeps_levels(self):
        panel = forms.LogPanel(0, 0, 40, 6)
        h = panel.handler(None, logging.INFO, "%(message)s")
        self.assertIsInstance(h, forms.PanelHandler)
        self.assertIs(type(h), forms.PanelHandler)
        self.assertEqual(h.level, logging.INFO)
        log = logging.getLogger("conui.test.f1.panel")
        log.propagate = False
        log.setLevel(logging.DEBUG)
        log.addHandler(h)
        self.addCleanup(log.removeHandler, h)
        log.info("hello")
        log.error("broken")
        log.debug("quiet")
        self.assertEqual(panel.lines, [("info", "hello"), ("error", "broken")])
        self.assertEqual(panel.handler().level, logging.NOTSET)

    def test_level_roles(self):
        for level, role in ((logging.CRITICAL, "danger"), (logging.ERROR, "error"),
                            (logging.WARNING, "warn"), (logging.INFO, "info"),
                            (logging.DEBUG, "info")):
            self.assertEqual(forms.LogPanel.role_for(level), role)
        self.assertEqual(forms.LogPanel.LEVEL_ROLE,
                         ((logging.CRITICAL, "danger"), (logging.ERROR, "error"),
                          (logging.WARNING, "warn")))


class AppPieces(unittest.TestCase):
    def _app(self):
        return App(cols=60, rows=20, transport=PipeTransport(60, 20))

    def test_theme_preview_restores_and_does_not_swallow(self):
        app = self._app()
        start = app.theme_key
        other = next(k for k in themes.THEMES if k != start)
        with app._theme_preview() as show:
            show(other)
            self.assertEqual(app.theme_key, other)
        self.assertEqual(app.theme_key, start)
        with self.assertRaises(RuntimeError):
            with app._theme_preview() as show:
                show(other)
                raise RuntimeError("boom")
        self.assertEqual(app.theme_key, start)
        self.assertIs(app.palette, themes.THEMES[start])

    def test_click_probe_matches_inspect(self):
        def plain3(self, app, lx):
            pass

        def plain5(self, app, lx, ly, btn):
            pass

        def varargs(self, *a):
            pass

        def kwonly(self, app, lx, ly, *, btn):
            pass

        def wrapper(fn):
            @functools.wraps(fn)
            def inner(*a, **k):
                return fn(*a, **k)
            return inner

        class W:
            pass

        cases = {"plain3": plain3, "plain5": plain5, "varargs": varargs,
                 "kwonly": kwonly, "wrapped5": wrapper(plain5),
                 "wrapped3": wrapper(plain3), "lambda": lambda s, a, x, y, b: 0,
                 "partial": functools.partial(plain5, 1)}
        for name, fn in cases.items():
            klass = type("W_" + name, (W,), {"on_click": fn})
            params = list(inspect.signature(klass.on_click).parameters.values())
            positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            want = any(p.kind == p.VAR_POSITIONAL for p in params) or len(positional) >= 5
            App._CLICK_SIG.pop(klass, None)
            self.assertEqual(App._click_takes_btn(klass()), want, name)

    def test_wake_event_is_one_event(self):
        from console_ui import keyboard_win
        ev = keyboard_win._wake_event()
        self.assertIs(keyboard_win._wake_event(), ev)
        self.assertIs(keyboard_win._wake_py, ev)
        self.assertTrue(hasattr(ev, "wait") and hasattr(ev, "set"))
        with keyboard_win._wake_lock:
            pass


if __name__ == "__main__":
    unittest.main()
