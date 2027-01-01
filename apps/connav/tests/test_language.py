"""One language on the screen: ConNAV's own texts and the library's change
together, and a language ConNAV has no table for is not used at all."""
import json
import unittest
from unittest import mock

from console_ui import i18n

from apps.connav import text

from test_fileops import FileCase

#: A stand-in for a table ``de.json``; what is not in it stays English.
GERMAN = {"menu.files": "Dateien", "bar.connav.quit": "Ende", "act.connav.quit": "&Ende"}


class Language(FileCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(text.load, "en")
        self.addCleanup(i18n.set, "en")
        i18n.set("en")
        # which tables there are does not depend on the files of the package
        real, self.tables = text._table, {}
        patch = mock.patch.object(text, "_table", lambda name: real(name) if name == "en" else (
            dict(self.tables.get(name, {}))))
        patch.start()
        self.addCleanup(patch.stop)

    def german(self):
        self.tables["de"] = GERMAN

    def config(self, lang):
        self.data(json.dumps({"theme": "syard", "lang": lang}).encode(), "conui", "config.json")

    def saved(self):
        return json.loads(self.read("conui", "config.json").decode())["lang"]

    def said(self, s):
        """A menu title, the head of a column, a cell of the key bar, the
        label of an action, and the button of a dialog."""
        rows = s.frame().text().split("\n")
        size = [word for word in ("Size", "Gr\u00f6\u00dfe") if word in rows[2]]
        return (rows[0].split()[2], " ".join(size), rows[-1].split("10")[1].split()[0],
                s.app.actions.get("connav.quit").title(), i18n.t("dialog.cancel"))

    ENGLISH = ("Files", "Size", "Quit", "Quit", "Cancel")
    BOTH = ("Dateien", "Gr\u00f6\u00dfe", "Ende", "Ende", "Abbrechen")

    def test_a_language_connav_has_no_table_for_is_not_used(self):
        self.config("de")
        s = self.screen()
        self.assertEqual(self.said(s), self.ENGLISH)
        s.app.set_lang("fr")                    # nor when it is set later
        s.play()
        self.assertEqual(self.said(s), self.ENGLISH)
        s.app.leave()
        self.assertEqual(self.saved(), "de")
        i18n.load("de")                         # as CONUI_LANG does it
        self.config("no such language")
        self.assertEqual(self.said(self.screen()), self.ENGLISH)

    def test_with_a_table_both_are_in_the_language(self):
        self.german()
        self.config("de")
        s = self.screen()
        self.assertEqual(self.said(s), self.BOTH)
        self.assertIn("Commands", s.frame().row(0))     # not in the table
        self.assertEqual(self.saved(), "de")

    def test_a_change_while_it_runs(self):
        self.german()
        s = self.screen()
        for code, want in (("de", self.BOTH), ("en", self.ENGLISH), ("de", self.BOTH),
                           ("hu", self.ENGLISH)):
            s.app.set_lang(code)
            s.play()
            self.assertEqual(self.said(s), want, code)

    def test_the_list_has_the_languages_of_connav(self):
        self.config("de")
        s = self.screen()
        s.play(lambda s: s.app.run_action("app.language"), s.shot, "ENTER")
        self.assertTrue(s.shots[-1].find(text.t("lang.only", name="English")[:40]))
        self.assertEqual(self.saved(), "de")            # nothing was chosen
        self.german()
        self.config("en")
        s.play(lambda s: s.app.run_action("app.language"), s.shot, "DOWN", "ENTER")
        self.assertEqual([bool(s.shots[-1].find(name)) for name in (
            "English", "Deutsch", "Espa\u00f1ol", "Fran\u00e7ais", "Magyar")],
            [True, True, False, False, False])
        self.assertEqual((self.saved(), self.said(s)), ("de", self.BOTH))

    def test_the_name_of_a_table(self):
        self.german()
        self.assertEqual([text.known(name) for name in ("en", "de", "fr", "../en", "", None)],
                         [True, True, False, False, False, False])


if __name__ == "__main__":
    unittest.main()
