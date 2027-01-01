"""
Tests for 2.2.0: the built-in trailing system menu ("≡": Help / Theme /
Language / About / Quit) and the context-help chain behind F1 / "?"
(App.show_help). Headless, same termios stub and scripted-pump pattern as
tests/test_conui_dialogs.py.
"""
import os
import sys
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

from console_ui import i18n, keyboard  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.pages import Page, PageManager  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.widgets import Button, Label, TextInput, Widget  # noqa: E402

COLS, ROWS = 100, 34


def _app(**kw):
    return App(cols=COLS, rows=ROWS, **kw)


def _drive(app, keys, fn):
    """Run ``fn()`` with a scripted keyboard; returns (result, overlays seen)."""
    frames, pending = [], list(keys)
    orig_repaint, orig_pump = app.repaint, keyboard.pump_input
    app.repaint = lambda: frames.append(app.overlay)
    keyboard.pump_input = lambda *a, **k: [pending.pop(0) if pending else "ESCAPE"]
    try:
        res = fn()
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    return res, frames


def _text(app, draw):
    scr = Screen(app.cols, app.rows)
    scr.clear()
    draw(scr)
    return "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                     for y in range(scr.rows))


def _row0(app):
    scr = Screen(app.cols, app.rows)
    scr.clear()
    app._draw_menubar(scr)
    return "".join(scr.ch[scr._i(x, 0)] for x in range(scr.cols))


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()


class SystemMenuTests(_Base):
    def test_auto_mode_hides_the_menu_row_when_no_menubar(self):
        app = _app()
        self.assertIsNone(app.system_menu)
        self.assertEqual(app.menus(), [])
        self.assertNotIn("≡", _row0(app))          # row 0 untouched, as in 2.0

    def test_auto_mode_puts_it_before_user_menus(self):
        app = _app()
        app.menubar = [("&File", [{"label": "&Open", "action": lambda a: None}])]
        labels = [m[0] for m in app.menus()]
        self.assertEqual(labels, ["≡", "&File"])
        self.assertIn("≡", _row0(app))
        self.assertEqual(len(app._menu_x), 2)

    def test_true_shows_it_alone_and_false_never(self):
        alone = _app(system_menu=True)
        self.assertEqual([m[0] for m in alone.menus()], ["≡"])
        self.assertIn("≡", _row0(alone))
        off = _app(system_menu=False)
        off.menubar = [("&File", [])]
        self.assertEqual([m[0] for m in off.menus()], ["&File"])

    def test_items_and_labels_follow_the_table(self):
        app = _app(system_menu=True)
        labels = [it.get("label") for it in app.system_menu_items() if not it.get("sep")]
        self.assertEqual(labels, ["&Help  F1", "&Theme…", "&Language…", "&FPS counter  F12",
                                  "&Uncapped frame rate  Shift+F12", "&About",
                                  "&Quit  Ctrl+Q"])
        app.set_lang("hu")
        labels = [it.get("label") for it in app.system_menu_items() if not it.get("sep")]
        self.assertEqual(labels[0], "&Súgó  F1")
        self.assertEqual(labels[-1], "&Kilépés  Ctrl+Q")

    def test_item_accelerators_unique_per_language(self):
        from console_ui.widgets import parse_hotkey
        for code in ("en", "de", "es", "fr", "hu"):
            i18n.set(code)
            app = _app(system_menu=True)
            hks = [parse_hotkey(it["label"])[2].lower()
                   for it in app.system_menu_items() if not it.get("sep")]
            self.assertEqual(len(hks), len(set(hks)), code)

    def test_f10_opens_the_system_menu_when_it_is_the_only_one(self):
        app = _app(system_menu=True)
        opened = []
        app._run_menubar = lambda i: opened.append(i)
        app._dispatch("F10")
        self.assertEqual(opened, [0])

    def test_quit_item_stops_the_app(self):
        app = _app(system_menu=True)
        app._running = True
        quit_item = [it for it in app.system_menu_items() if it.get("label", "").startswith("&Quit")][0]
        quit_item["action"](app)
        self.assertFalse(app._running)

    def test_about_shows_version(self):
        import console_ui
        app = _app(system_menu=True)
        _, frames = _drive(app, ["ENTER"], app.about)
        body = _text(app, frames[0])
        self.assertIn("console_ui v%s" % console_ui.__version__, body)

    def test_the_rows_of_an_about_box(self):
        import console_ui
        from console_ui import _accel
        from console_ui.syntax import _rust
        app = _app()
        with mock.patch.object(_accel, "core", None):
            self.assertEqual(app.core_text(), "pure Python v%s" % console_ui.__version__)
            self.assertEqual(app.about_rows("Viewer", "ConX", "3.4"), [
                "The Console UI Viewer",
                "ConX:        v3.4",
                "Console UI:  v%s" % console_ui.__version__,
                "Core:        pure Python v%s" % console_ui.__version__])
            self.assertEqual(app.about_rows("Viewer", "ConX", "3.4", [("File engine", "v5")])[1:3],
                             ["ConX:         v3.4", "File engine:  v5"])

        class Core:
            __version__ = "9.8"
            settle_rows = segments = VtCore = image_cells = line_opcodes = None
        with mock.patch.object(_accel, "core", Core), mock.patch.object(_rust, "ON", False):
            self.assertEqual(app.core_text(),
                             "Rust v9.8: screen, text, terminal, pictures, diff")
            with mock.patch.object(_rust, "ON", True):
                self.assertEqual(app.about_rows("Viewer", "ConX", "3.4")[3:], [
                    "Core:        Rust v9.8: screen, text, terminal,",
                    "             pictures, diff, syntax"])

    def test_pick_theme_applies_choice(self):
        from console_ui import themes
        app = _app(system_menu=True)
        names = themes.ordered()
        app.set_theme(names[0])
        # opens on the current theme; DOWN once then ENTER -> the next one
        _drive(app, ["DOWN", "ENTER"], app.pick_theme)
        self.assertEqual(app.theme_key, names[1])

    def test_pick_lang_lists_the_languages_of_the_app(self):
        app = _app()
        self.assertEqual(app.languages(), i18n.available())
        app.languages = lambda: [("en", "English"), ("hu", "Magyar")]
        _drive(app, ["DOWN", "ENTER"], app.pick_lang)
        self.assertEqual(app.lang, "hu")

    def test_pick_lang_applies_choice(self):
        app = _app(system_menu=True)
        langs = i18n.available()               # en first
        _drive(app, ["DOWN", "ENTER"], app.pick_lang)
        self.assertEqual(app.lang, langs[1][0])
        _drive(app, ["ESCAPE"], app.pick_lang)  # cancel keeps it
        self.assertEqual(app.lang, langs[1][0])

    def test_menu_actions_run_through_run_menubar(self):
        app = _app(system_menu=True)
        app.menubar = [("&File", [{"label": "&Open", "action": lambda a: None}])]
        _row0(app)                                # populate _menu_x
        app._running = True
        # open the system menu (the first), go to its last item (Quit), ENTER
        _drive(app, ["UP", "ENTER"], lambda: app._run_menubar(0))
        self.assertFalse(app._running)


class _Plain(Widget):
    kind = "plain"

    def draw(self, scr, t, app, focused):
        pass


class HelpChainTests(_Base):
    def _help(self, app, key="F1", keys=("x",)):
        """Dispatch ``key``; returns the overlay frames painted while help was up."""
        _, frames = _drive(app, list(keys), lambda: app._dispatch(key))
        return [f for f in frames if f is not None]

    def test_widget_help_wins_and_accepts_key(self):
        app = _app()
        w = app.add(_Plain(2, 2, 10, 1))
        w.help = "@dialog.ok"
        frames = self._help(app)
        self.assertTrue(frames)
        self.assertIn("OK", _text(app, frames[0]))

    def test_widget_tooltip_is_still_the_f1_fallback(self):
        app = _app()
        app.add(_Plain(2, 2, 10, 1, tooltip="tip text"))
        _, frames = _drive(app, ["x"], lambda: app._dispatch("F1"))
        self.assertTrue(all(f is None for f in frames))   # tooltip layer, no overlay
        self.assertIsNone(app._tip)

    def test_page_help_then_app_help_then_key_legend(self):
        app = _app()
        app.add(_Plain(2, 2, 10, 1))
        app.help = ["app level help"]
        self.assertIn("app level help", _text(app, self._help(app)[0]))
        app.page_help = lambda w, a: ["page level help"]
        self.assertIn("page level help", _text(app, self._help(app)[0]))
        app.help = None
        app.page_help = None
        body = _text(app, self._help(app)[0])
        self.assertIn("Tab:move", body)
        self.assertIn("Keys", body)

    def test_key_legend_lists_menu_accelerators_and_widget_hint(self):
        app = _app()
        app.menubar = [("&File", [])]
        app.add(Button(2, 2, "&Go"))
        lines = app.help_keys()
        self.assertIn("Enter/Space: activate", lines)
        self.assertTrue(any(l.startswith("Alt+F  File") for l in lines))

    def test_question_mark_opens_help_outside_text_inputs(self):
        app = _app()
        app.add(_Plain(2, 2, 10, 1))
        app.help = ["from ?"]
        self.assertIn("from ?", _text(app, self._help(app, key="?")[0]))

    def test_question_mark_types_into_a_text_input(self):
        app = _app()
        ti = app.add(TextInput(2, 2, w=10, value=""))
        app.help = ["never"]
        frames = self._help(app, key="?")
        self.assertEqual(frames, [])
        self.assertEqual(ti.value, "?")

    def test_page_manager_publishes_page_help(self):
        class P(Page):
            help = "@help.title"

            def build(self, app):
                return [Label(1, 1, "x")]

        app = _app()
        pm = PageManager(app)
        pm.goto(P())
        self.assertEqual(app.page_help, "@help.title")
        _, frames = _drive(app, ["x"], app.show_help)
        self.assertIn("Help", _text(app, [f for f in frames if f][0]))

    def test_help_prop_round_trips_through_spec(self):
        w = Widget.from_spec({"kind": "button", "x": 1, "y": 1, "label": "b",
                              "help": "@dialog.ok"})
        self.assertEqual(w.help, "OK")
        self.assertEqual(w.to_spec()["help"], "@dialog.ok")
        self.assertIsNone(Button(0, 0, "b").to_spec()["help"])


if __name__ == "__main__":
    unittest.main()
