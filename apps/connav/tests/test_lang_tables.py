"""The language tables beside ``en.json``, by ``lang_check``: every one that is
there, and the English itself. ``python apps/connav/tests/lang_check.py FILE``
draws more dialogs than these tests do."""
import glob
import json
import os
import tempfile
import unittest

import lang_check
from console_ui import i18n

from apps.connav import text

TABLES = sorted(glob.glob(os.path.join(os.path.dirname(text.__file__), "*.json")))
#: The dialogs with the least room.
SCENES = ("act.find.files", "act.compare.folders", "act.duplicates.find", "act.options.confirm",
          "act.file.copy", "copy: the file is there", "attributes, Linux", "attributes, Windows",
          "left-over files", "progress of a job", "quit: a job works",
          "temp panel: delete", "sessions: a new one", "sessions: the menu",
          "sessions: the import")


class Tables(unittest.TestCase):
    def test_every_table(self):
        self.assertIn("en.json", [os.path.basename(path) for path in TABLES])
        for path in TABLES:
            with self.subTest(table=os.path.basename(path)):
                self.assertEqual(lang_check.check(path, only=SCENES)[0], [])

    def test_what_is_wrong_is_found(self):
        table = {key: said for key, said in lang_check.english().items() if key != "app.failed"}
        table.update({
            "no.such.key": "x",                                     # nothing shows it
            "act.found.close": "&Close",                            # the letter of Copy there
            "attr.archive": "&\u00c1rchive",                         # typed with Alt
            "multi.case.upper": "Lower",                            # two words of one form
            "cmp.tolerance": "The same time within " + "so many " * 6 + "seconds",
            "col.links": "Connections",
            "jobs.hint": "Enter: " + "show " * 20,
            "act.file.copy": "&Copy " + "very " * 20,
            "bar.file.copy": "Copying"})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "de.json")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(table, f)
            found = lang_check.check(path, only=("act.compare.folders",))[0]
        self.assertEqual({line.partition(": ")[0] for line in found}, {
            "app.failed", "no.such.key", "act.found.close", "attr.archive", "multi.case.upper",
            "cmp.tolerance", "col.links", "jobs.hint", "act.file.copy", "bar.file.copy"}, found)
        self.assertEqual((i18n.lang, text.language), ("en", "en"))


if __name__ == "__main__":
    unittest.main()
