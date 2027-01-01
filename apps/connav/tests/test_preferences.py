"""Options > Preferences: the pages at both sizes in every language, what OK and
Cancel write, and a changed default in the form it belongs to."""
import glob
import json
import os
from unittest import mock

import lang_check
from console_ui import config, i18n, termgfx
from screen_support import ScreenCase, inside, unittest

from apps.connav import text
from apps.connav.core import state
from apps.connav.features import duplicates
from apps.connav.ui import help as pages
from apps.connav.ui import sizes

TABLES = {os.path.splitext(os.path.basename(p))[0]: p for p in glob.glob(
    os.path.join(os.path.dirname(text.__file__), "*.json"))}
PAGES = 5


class Preferences(ScreenCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, sizes, "mode", sizes.mode)

    def open(self, s):
        """A step of ``play`` that runs the command."""
        return lambda _s: s.app.commands["options.preferences"].run(s.app, s.app.pane)

    def config(self):
        with open(os.environ["CONUI_CONFIG"], encoding="utf-8") as f:
            return json.load(f)

    def written(self, s):
        s.until(lambda: not s.app.working)

    def test_every_page_fits_in_every_language(self):
        self.assertEqual(sorted(TABLES), ["de", "en", "es", "fr", "hu"])
        for code, path in TABLES.items():
            table = lang_check.read(path)[0]
            for size in ((80, 24), (100, 30)):
                with self.subTest(code=code, size=size), lang_check.speaking(code, table):
                    s = self.screen(size=size)
                    wanted, seen = [], []

                    def look(_s):
                        wanted.append(s.app.options._pages(s.app))
                    steps = [look, self.open(s), s.shot]
                    for _page in range(PAGES - 1):
                        steps += ["CTRL_PGDN", s.shot]
                    s.play(*steps, "ESCAPE")
                    seen = [inside(shot) for shot in s.shots[-PAGES:]]
                    self.assertEqual(len(wanted[0]), PAGES)
                    for page, rows in zip(wanted[0], seen):
                        all_ = "\n".join(rows)
                        # nothing is scrolled, the buttons are there
                        self.assertNotIn("\u25bc", all_, page["title"])
                        self.assertNotIn("\u25b2", all_, page["title"])
                        self.assertIn(i18n.t("dialog.ok"), all_)
                        self.assertIn(i18n.t("dialog.cancel"), all_)
                        for field in page["fields"]:
                            said = [field["label"]] if field["label"] else []
                            if field["kind"] == "radio":
                                said += [name for _value, name in field["choices"]]
                            elif field["kind"] == "select":
                                said += [dict(field["choices"])[field["value"]]]
                            for one in said:
                                # the line of the default command names a program
                                # of this machine, which may be long
                                if not one.startswith(text.t("programs.default", command="")):
                                    self.assertIn(one, all_, (page["title"], one))
                    s.app.close()

    def test_ok_saves_all_pages_and_cancel_nothing(self):
        state.change_settings({"viewer": "builtin"})
        before = self.config()
        s = self.panels()
        # page 1: the sizes; page 2: the first question; page 4: links, verify
        changes = ["RIGHT", "CTRL_PGDN", " ", "CTRL_PGDN", "CTRL_PGDN", "RIGHT", "RIGHT",
                   "TAB", " "]
        s.play(self.open(s), *changes, "ESCAPE")
        self.written(s)
        self.assertEqual(self.config(), before)
        self.assertIsNone(state.load("options"))
        self.assertEqual(sizes.mode, "auto_binary")
        s.play(self.open(s), *changes, "ENTER")
        self.assertIsNone(s.app.overlay)
        self.written(s)
        self.assertEqual(state.load("options"), {"version": 1, "confirm_delete": False})
        block = state.settings()
        self.assertEqual((block["size_display_mode"], block["sync_links"], block["sync_verify"],
                          block["viewer"]), ("auto_decimal", "copy", True, "builtin"))
        self.assertEqual(sizes.mode, "auto_decimal")
        self.assertFalse(s.app.options["confirm_delete"])
        self.assertEqual(s.app.pane.list.size_mode, "auto_decimal")

    def test_ok_without_a_change_writes_nothing(self):
        s = self.panels()
        s.play(self.open(s), "ENTER")
        self.written(s)
        self.assertFalse(os.path.exists(os.environ["CONUI_CONFIG"]))
        self.assertIsNone(state.load("options"))

    def test_viewer_picture_theme_and_language(self):
        state.change_settings({"viewer": "builtin"})
        s = self.panels()
        was = s.app.theme_key
        self.addCleanup(s.app.set_theme, was)
        self.addCleanup(s.app.set_lang, "en")
        # page 3: another program as viewer, its command, the next picture mode;
        # page 5: the second language and the next theme
        s.play(self.open(s), "CTRL_PGDN", "CTRL_PGDN", "RIGHT", "TAB", "p", "a", "g",
               "TAB", "TAB", "TAB", "TAB", "TAB", "ENTER", "DOWN", "ENTER",
               "CTRL_PGDN", "CTRL_PGDN", "ENTER", "DOWN", "ENTER", "TAB", "ENTER", "DOWN", "ENTER",
               "TAB", "ENTER")
        self.assertIsNone(s.app.overlay)
        self.written(s)
        apps = self.config()["apps"]
        self.assertEqual((apps["connav"]["viewer"], apps["connav"]["viewer_command"]),
                         ("external", "pag"))
        self.assertEqual(apps["convu"]["picture_mode"], "quad")
        self.assertNotEqual(s.app.lang, "en")
        self.assertEqual(self.config()["lang"], s.app.lang)
        self.assertNotEqual(s.app.theme_key, was)
        self.assertEqual(self.config()["theme"], s.app.theme_key)
        self.assertTrue(s.app.programs.external("viewer"))

    def test_the_picture_modes_are_those_the_terminal_has(self):
        self.addCleanup(termgfx.tell, None)
        s = self.panels()
        config.save({"picture_mode": "kitty"}, app="convu")
        for engines, value in (((), "quad"), (("sixel",), "sixel"), (("kitty", "sixel"), "kitty")):
            termgfx.tell(termgfx.Found(engines + ("cells",), None, None))
            (field,) = [f for page in s.app.options._pages(s.app) for f in page["fields"]
                        if f.get("id") == "picture"]
            self.assertEqual(field["value"], value)
            self.assertEqual([mode for mode, _label in field["choices"]],
                             ["half", "quad", "braille"] + [m for m in ("sixel", "kitty")
                                                            if m in engines])
        s.play(self.open(s), "ENTER")
        self.written(s)
        self.assertEqual(config.load(app="convu"), {"picture_mode": "kitty"})

    def test_a_changed_default_shows_in_the_form(self):
        s = self.panels(size=(100, 40))
        # the form of the last compare does not hold the old value
        s.app.compares._last = {"links": "follow", "recursive": False}
        s.play(self.open(s), "CTRL_PGDN", "CTRL_PGDN", "CTRL_PGDN", "RIGHT", "RIGHT", "ENTER")
        self.written(s)
        s.play("SHIFT_F3", s.shot, "ESCAPE")
        rows = "\n".join(inside(s.shots[-1]))
        self.assertIn("(\u2022) " + text.t("cmp.links.copy"), rows)
        self.assertEqual(s.app.compares._last, {"recursive": False})
        # and after a restart, from the file
        again = self.again(self.loc("a"), self.loc("b"))
        self.assertEqual(again.app.options.start("sync_links"), "copy")

    def test_enter_mounts(self):
        with mock.patch.object(duplicates, "_MOUNTS", True):
            s = self.panels(size=(100, 40))
            s.play(self.open(s), "CTRL_PGDN", "CTRL_PGDN", "CTRL_PGDN", "TAB", "TAB", " ",
                   "ENTER")
            self.written(s)
            self.assertIs(state.settings()["duplicates_enter_mounts"], True)
            s.play(lambda _s: s.app.duplicates.ask(s.app, s.app.pane), s.shot, "ESCAPE")
            row = next(r for r in inside(s.shots[-1]) if text.t("dup.enter_mounts") in r)
            self.assertIn("[x]", row)
        with mock.patch.object(duplicates, "_MOUNTS", None):
            self.assertNotIn("duplicates_enter_mounts", [
                f.get("id") for p in s.app.options._pages(s.app) for f in p["fields"]])

    def test_the_name_for_the_help(self):
        self.assertEqual(pages.of_dialog("options.preferences"),
                         ("help.page.preferences", "help.page.options"))
        s = self.panels()
        self.assertEqual(s.app.items_of("options")[0]["action_id"], "options.preferences")

    def panels(self, size=None):
        return self.screen(size=size)


if __name__ == "__main__":
    unittest.main()
