"""
The web export draws the file dialogs, which show the places, drives, pins
and recent folders of the machine they run on. None of that, and no path of
the machine that builds the pictures, may reach a frame.

The whole export is built once, over a machine whose every value is made to be
seen, and every frame of it is searched.

Headless: nothing reaches a terminal, and nothing is written outside a
temporary folder.
"""
import getpass
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
sys.path.insert(0, os.path.join(REPO, "tools"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import fixture_app  # noqa: E402
from console_ui import filepicker, i18n, places  # noqa: E402

_CWD = os.getcwd()
import webexport  # noqa: E402  (it changes the current directory)
os.chdir(_CWD)

# What the machine of the test "has". The names are short, so that the places
# column (18 cells) does not cut them, and none of them may be in a picture.
SECRET = "zqx"
DRIVE, FREE = "J:", 913 * 2 ** 30               # shown as 913.0 GB or 913,0 GB
HOME, USER = "/zzq-home", "zzq-user"
FORBIDDEN = (SECRET, DRIVE, "913.0", "913,0", "zzq")

#: The file shots and the language of each.
FILE_SHOTS = (("file", "en"), ("hu-file", "hu"), ("de-file", "de"))


def _rows(frame):
    return ["".join(cell[0] for cell in row) for row in frame["cells"]]


def _dialog_part(rows):
    """The path row and the rows of the places column of an Open dialog,
    blanks squeezed."""
    top = next(i for i, row in enumerate(rows) if "◂" in row)
    left = rows[top].rindex("│", 0, rows[top].index("◂"))
    path = rows[top][left + 1:rows[top].index("│", left + 1)]
    edge = rows[top + 1].index("┬", left)       # the rule over the places
    column = []
    for row in rows[top + 2:]:
        if row[left] != "│":                    # the rule under them
            break
        column.append(" ".join(row[left + 1:edge].split()))
    return " ".join(path.split()), [text for text in column if text]


def _expected():
    """The same two, as the made-up machine has them, in the present language."""
    t = i18n.t
    if os.name == "nt":
        path = "◂ ▸ ▴ C: › Projects › website"
        drives = ["C: " + i18n.fmt_bytes(212 * 2 ** 30), "D: " + i18n.fmt_bytes(1340 * 2 ** 30),
                  "Z: " + t("places.network")]
    else:
        path = "◂ ▸ ▴ / › home › demo › website"
        drives = ["/ " + i18n.fmt_bytes(212 * 2 ** 30), "backup"]
    column = [t("places.title")]
    column += [t("places." + kind) for kind in ("home", "desktop", "documents", "downloads")]
    column += [t("places.pinned"), "handbook", t("places.recent"), "reports", "scripts",
               t("places.drives")]
    return path, column + drives


class PrivateExportTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.addCleanup(i18n.reset)
        folder = tempfile.TemporaryDirectory(prefix="conui-export-test-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        config = os.path.join(folder.name, "config.json")
        with open(os.path.join(folder.name, "places.json"), "w", encoding="utf-8") as fh:
            json.dump({"pins": [os.path.join(folder.name, SECRET + "-pin")]}, fh)
        # the user and the home folder are made up too: a real user name may be
        # a word that a picture holds for its own reasons
        env = mock.patch.dict(os.environ, {
            "CONUI_CONFIG": config, "HOME": HOME, "USERPROFILE": HOME,
            "LOGNAME": USER, "USER": USER, "LNAME": USER, "USERNAME": USER})
        env.start()
        self.addCleanup(env.stop)
        real = [
            mock.patch.object(places, "known_folders", lambda: [
                places.Place("home", os.path.join(HOME, SECRET), SECRET)]),
            mock.patch.object(places, "drives", lambda: [
                places.Place("drive", DRIVE + "\\", DRIVE, FREE)]),
            mock.patch.object(places, "pins", lambda: [
                os.path.join(folder.name, SECRET + "-pin")]),
            mock.patch.object(places, "recent", lambda app_name=None: [
                os.path.join(folder.name, SECRET + "-rec")]),
        ]
        for patch in real:
            patch.start()
            self.addCleanup(patch.stop)

    def forbidden(self):
        words = FORBIDDEN + (HOME, USER, os.path.expanduser("~"), getpass.getuser(), REPO,
                             tempfile.gettempdir())
        return sorted({w.lower() for w in words})

    def test_no_shot_of_the_export_shows_this_machine(self):
        shots = {file: frame for file, _group, _label, _caption, frame
                 in webexport.build_frames()}
        words = self.forbidden()
        for file, frame in shots.items():
            text = "\n".join(_rows(frame)).lower()
            with self.subTest(shot=file):
                self.assertEqual([w for w in words if w in text], [])
        # the file shots hold the made-up places, path and files, row for row
        for file, lang in FILE_SHOTS:
            with self.subTest(shot=file):
                i18n.set(lang)
                path, column = _dialog_part(_rows(shots[file]))
                self.assertEqual((path, column), _expected())
                for name in ("assets/", "docs/", "app.py", "setup.py"):
                    self.assertIn(name, "\n".join(_rows(shots[file])))

    def test_a_slow_disk_is_waited_for(self):
        real = filepicker.LocalDirSource

        class Slow(real):
            def wait(self, seconds):
                return False            # the listing comes with a later poll

        with mock.patch.object(filepicker, "LocalDirSource", Slow), \
                webexport.private_machine() as start:
            rows = _rows(webexport.file_shot(fixture_app.build(), "Open", start))
        self.assertIn("setup.py", "\n".join(rows))

    def test_a_listing_that_never_comes_is_an_error(self):
        with webexport.private_machine() as start:
            with self.assertRaises(RuntimeError):
                webexport.file_shot(fixture_app.build(), "Open",
                                    os.path.join(start, "docs"), limit=0.3)

    def machine(self):
        return (places.known_folders, places.drives, places.pins, places.recent,
                filepicker.split_path, filepicker._Picker.show_path)

    def test_everything_is_put_back(self):
        config = os.environ["CONUI_CONFIG"]
        before = self.machine()
        with webexport.private_machine() as start:
            self.assertNotEqual(os.environ["CONUI_CONFIG"], config)
            self.assertTrue(os.path.isdir(start))
            for now, was in zip(self.machine(), before):
                self.assertIsNot(now, was)
        self.assertEqual(os.environ["CONUI_CONFIG"], config)
        self.assertEqual(self.machine(), before)
        self.assertFalse(os.path.exists(start))


if __name__ == "__main__":
    unittest.main()
