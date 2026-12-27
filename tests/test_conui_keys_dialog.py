"""The keys dialog: list, rebind by pressing a key, chords,
conflicts, reset, save to the application's config block, reload."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import i18n  # noqa: E402
from console_ui.actions import widget_action  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Widget  # noqa: E402

COLS, ROWS = 90, 40


class Pad(Widget):
    kind = "pad"

    def __init__(self):
        super().__init__(2, 2, 10, 1)
        self.log = []

    @widget_action("pad.poke", keys=("F6",), label="Poke the pad")
    def act_poke(self, app):
        self.log.append("poke")

    def on_key(self, key, app):
        return self.run_key_action(key, app)


def _app(**kw):
    a = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS), **kw)
    a.intro = None
    a._running = True
    a.actions.add("app.save", lambda t, app: None, keys="CTRL_S", label="&Save file")
    a.pad = a.add(Pad())
    return a


def _screen(app):
    scr = app.screen
    n = scr.cols
    return ["".join(c or " " for c in scr.ch[r * n:(r + 1) * n]) for r in range(scr.rows)]


def _drive(app, events, **kw):
    """Open the keys dialog with ``events`` scripted (ESCAPE when they run
    out). Returns ``(result, frames)``: the screen rows after each event."""
    frames = []
    script = list(events)

    def loop(handle):
        app.repaint()
        frames.append(_screen(app))
        for ev in script + ["ESCAPE"] * 3:
            res = handle(ev)
            app.repaint()
            frames.append(_screen(app))
            if res is not app._CONTINUE:
                return res
        return None

    app._modal_loop = loop
    return app.keys_dialog(**kw), frames


def _row(frame, text):
    hits = [line for line in frame if text in line]
    return hits[0] if hits else None


def _down_to(app, action_id):
    """DOWN presses that move the selection from the first row to the
    action's row (rows are ``actions.all()`` by group)."""
    reg = app.actions
    ids = [a.id for _group, acts in reg.groups(reg.all()) for a in acts]
    return ["DOWN"] * ids.index(action_id)


class KeysDialog(unittest.TestCase):
    def setUp(self):
        i18n.set("en")
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "config.json")

    def test_lists_actions_grouped_with_their_keys(self):
        a = _app()
        res, frames = _drive(a, [])
        self.assertFalse(res)
        first = frames[0]
        self.assertTrue(any("Keyboard shortcuts" in line for line in first))
        self.assertIsNotNone(_row(first, "Application"))
        self.assertIn("Ctrl+Q, Ctrl+C", _row(first, "Quit"))
        self.assertIn("Ctrl+S", _row(first, "Save file"))
        self.assertIn("F12", _row(first, "FPS counter"))
        self.assertIn("TAB", _row(first, "Next field"))
        self.assertEqual(a.keymap.overrides(), {})
        # a widget class's actions are listed too (further down: the list
        # holds every class known to have actions, and scrolls)
        _res, frames = _drive(a, _down_to(a, "pad.poke"))
        last = frames[-1]
        self.assertIn("F6", _row(last, "Poke the pad"))
        self.assertIsNotNone(_row(last, " Pad "))

    def test_rebind_by_pressing_a_key(self):
        a = _app()
        res, frames = _drive(a, _down_to(a, "app.save") + ["ENTER", "F9", "ENTER"])
        self.assertTrue(res)
        self.assertEqual(a.keymap.keys_for("app.save"), ("F9",))
        row = _row(frames[-1], "Save file")
        self.assertIn("F9", row)
        self.assertNotIn("Ctrl+S", row)
        self.assertIn("*", row)                                 # overridden
        prompt = frames[len(_down_to(a, "app.save")) + 1]
        self.assertTrue(any("Press the new key" in line for line in prompt))

    def test_enter_as_the_first_key_is_bound_literally_and_escape_cancels(self):
        a = _app()
        _drive(a, _down_to(a, "app.save") + ["ENTER", "ENTER", "ENTER"])
        self.assertEqual(a.keymap.keys_for("app.save"), ("ENTER",))
        b = _app()
        res, _ = _drive(b, _down_to(b, "app.save") + ["ENTER", "ESCAPE"])
        self.assertFalse(res)
        self.assertEqual(b.keymap.keys_for("app.save"), ("CTRL_S",))

    def test_chord_capture_and_the_timer(self):
        a = _app()
        _drive(a, _down_to(a, "app.save") + ["ENTER", "CTRL_K", "CTRL_S", "ENTER"])
        self.assertEqual(a.keymap.keys_for("app.save"), ("CTRL_K CTRL_S",))
        # three keys end the capture by themselves
        b = _app()
        _drive(b, _down_to(b, "app.save") + ["ENTER", "CTRL_K", "CTRL_L", "F2"])
        self.assertEqual(b.keymap.keys_for("app.save"), ("CTRL_K CTRL_L F2",))
        # one key and no Enter: the timeout commits it
        c = _app()
        script = _down_to(c, "app.save") + ["ENTER", "F9"]

        def loop(handle):
            for ev in script:
                handle(ev)
            self.assertEqual(len(c._timers), 1)
            handle_t = c._timers[0][2]
            handle_t.fn(*handle_t.args)             # what the loop runs when due
            return handle("ESCAPE")

        c._modal_loop = loop
        self.assertTrue(c.keys_dialog())
        self.assertEqual(c.keymap.keys_for("app.save"), ("F9",))

    def test_add_a_key_unbind_and_reset(self):
        a = _app()
        down = _down_to(a, "app.save")
        _drive(a, down + ["+", "F9", "ENTER"])
        self.assertEqual(a.keymap.keys_for("app.save"), ("CTRL_S", "F9"))
        _drive(a, down + ["DELETE"])
        self.assertEqual(a.keymap.keys_for("app.save"), ())
        self.assertEqual(a.keymap.overrides(), {"app.save": None})
        res, frames = _drive(a, down + ["r"])
        self.assertTrue(res)
        self.assertEqual(a.keymap.keys_for("app.save"), ("CTRL_S",))
        self.assertEqual(a.keymap.overrides(), {})
        self.assertNotIn("*", _row(frames[-1], "Save file"))

    def test_conflict_is_shown(self):
        a = _app()
        res, frames = _drive(a, _down_to(a, "app.save") + ["ENTER", "F12", "ENTER"])
        self.assertTrue(res)
        last = frames[-1]
        self.assertTrue(any("F12 also runs: FPS counter" in line for line in last))
        self.assertIn("!", _row(last, "Save file"))
        self.assertIn("!", _row(last, "FPS counter"))
        self.assertEqual(a.keymap.conflicts(), [("F12", "global", None,
                                                 ("app.fps", "app.save"))])

    def test_saved_file_has_the_override_and_a_reload_applies_it(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"theme": "mono", "apps": {"demo": {"other": 1}}}, f)
        a = _app()
        a.config_name = "demo"
        res, _ = _drive(a, _down_to(a, "pad.poke") + ["ENTER", "F7", "ENTER"],
                        path=self.path)
        self.assertTrue(res)
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["apps"]["demo"], {"other": 1, "keys": {"pad.poke": "F7"}})
        self.assertEqual(raw["theme"], "mono")
        a._dispatch("F7")                       # applies at once
        self.assertEqual(a.pad.log, ["poke"])
        b = _app()
        b.load_keys("demo", self.path)
        b._dispatch("F6")
        self.assertEqual(b.pad.log, [])         # the old key is free
        b._dispatch("F7")
        self.assertEqual(b.pad.log, ["poke"])

    def test_nothing_is_written_without_a_name_or_a_change(self):
        a = _app()
        res, _ = _drive(a, _down_to(a, "app.save") + ["ENTER", "F9", "ENTER"],
                        path=self.path)
        self.assertTrue(res)
        self.assertFalse(os.path.exists(self.path))     # no config_name
        b = _app()
        b.config_name = "demo"
        res, _ = _drive(b, ["DOWN", "UP"], path=self.path)
        self.assertFalse(res)
        self.assertFalse(os.path.exists(self.path))     # nothing changed
        c = _app()
        res, _ = _drive(c, _down_to(c, "app.save") + ["ENTER", "F9", "ENTER"],
                        path=self.path, app_name="demo", save=False)
        self.assertFalse(os.path.exists(self.path))     # save=False

    def test_the_action_opens_it_and_every_language_has_the_strings(self):
        a = _app()
        opened = []
        a.keys_dialog = lambda *args, **kw: opened.append(1)
        self.assertTrue(a.run_action("app.keys"))
        self.assertEqual(opened, [1])
        self.assertEqual(a.keymap.keys_for("app.keys"), ())
        for code in ("en", "de", "es", "fr", "hu"):
            i18n.set(code)
            for key in ("keys.title", "keys.hint", "keys.press", "keys.conflict",
                        "keys.invalid", "keys.save_failed", "act.app.keys"):
                self.assertTrue(i18n.has(key), "%s %s" % (code, key))
        i18n.set("en")

    def test_mouse_selects_a_row(self):
        a = _app()
        _res, frames = _drive(a, [])
        first = frames[0]
        y = [i for i, line in enumerate(first) if "Save file" in line][0]
        x = first[y].index("Save file")
        _drive(a, [("MOUSE_DOWN", x, y, 0), "DELETE"])
        self.assertEqual(a.keymap.keys_for("app.save"), ())


if __name__ == "__main__":
    unittest.main()
