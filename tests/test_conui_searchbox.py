"""The box that asks for a search (``console_ui/searchbox.py``): what it says
about a ``re:`` pattern while it is typed, in every language, and where; that
Enter does not leave it with a wrong one; and that a right one searches as
before, in the viewer and in the editor. That a replace whose pattern takes
too long ends and changes nothing is in ``test_conui_widgets_view.py``, with
the search."""
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n, searchbox  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.bytesource import BytesSource  # noqa: E402
from console_ui.searchbox import CHECKED, PatternCheck, regex_error  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import TextInput  # noqa: E402
from console_ui.widgets_edit import EditorView  # noqa: E402
from console_ui.widgets_view import FileViewer  # noqa: E402

LANGS = ("en", "de", "es", "fr", "hu")

#: A wrong pattern, the text it gets, and the character it is about.
WRONG = (("(a", "open", 0), ("á(b", "open", 1), ("a)", "close", 1), ("é[a", "set", 1),
         ("[z-a]", "range", 1), ("*a", "repeat", 0), ("ű**", "twice", 2), ("a{3,2}", "order", 2),
         ("a\\", "end", 1), ("é\\q", "escape", 1), ("\\x4", "escape", 0), ("(?P=x)", "group", 4),
         ("(a)\\2", "group", 4), ("(?P<1>a)", "name", 4), ("(?z)", "extension", 1),
         ("(?<=a+)b", "behind", None), ("a{99999999999}", "large", None))


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.set("en")
        self.addCleanup(i18n.set, "en")


class Check(_Case):
    def test_what_is_wrong_and_where(self):
        for code in LANGS:
            i18n.set(code)
            for pattern, key, at in WRONG:
                with self.subTest(lang=code, pattern=pattern):
                    text = i18n.t("viewer.regex." + key)
                    self.assertNotIn("viewer.regex", text)
                    self.assertEqual(regex_error(pattern), (text, at))

    def test_what_is_right(self):
        for pattern in ("", "a", r"(ár) (?P<n>\d+)", "[[a]", "^a.*b$"):
            self.assertIsNone(regex_error(pattern))
        text, at = regex_error("aű", "cp1252")
        self.assertEqual((text, at), (i18n.t("viewer.regex.char", encoding="cp1252"), 1))

    def test_a_long_one_is_not_looked_at(self):
        asked = []
        real, searchbox.regex_error = searchbox.regex_error, lambda *a: asked.append(a)
        try:
            for n, times in ((CHECKED, 1), (CHECKED + 1, 0)):
                check = PatternCheck(TextInput(0, 0, value="re:" + "(" * n))
                for _again in range(3):
                    self.assertIsNone(check.error())
                self.assertEqual(len(asked), times)
                del asked[:]
        finally:
            searchbox.regex_error = real

    def test_the_examples_are_patterns(self):
        """What F1 shows can be typed: every line is a pattern that finds
        what the line is about."""
        for code in LANGS:
            i18n.set(code)
            lines = i18n.t("viewer.search.examples").split("\n")
            self.assertEqual(len(lines), 5)
            for line, finds, leaves in zip(lines, ("a cat", "cat", "42", "a dog", "cat."),
                                           ("concat", "a cat", "x", "cow", "cats")):
                pattern = line.split()[0]
                with self.subTest(lang=code, line=line):
                    self.assertTrue(pattern.startswith("re:"))
                    self.assertIsNone(regex_error(pattern[3:]))
                    self.assertTrue(re.search(pattern[3:], finds))
                    self.assertFalse(re.search(pattern[3:], leaves))


class Box(_Case):
    DATA = "tea\nár 13 és 7\n".encode()

    def ask(self, cls, *keys):
        """Ctrl+F and ``keys`` on a view of ``DATA``; the view."""
        app = App(cols=80, rows=20)
        app.intro = None
        view = app.add(cls(0, 0, 80, 20, source=BytesSource(self.DATA)))
        app.key_capture = lambda app, key: view.prompt_search(app) if key == "F9" else key
        self.frames = Harness(app, size=(80, 20)).run([["F9"]] + [[k] for k in keys] + [[]])
        return view

    def test_a_wrong_pattern_stays_in_the_box(self):
        said = "( without its ) (character 4)"
        for cls in (FileViewer, EditorView):
            with self.subTest(cls=cls.__name__):
                view = self.ask(cls, *list("re:ár (\\d") + ["ENTER", "+", ")", "ENTER"])
                frames = self.frames
                before = next(f for f in frames if f.find("re:ár") and not f.find("re:ár ("))
                self.assertFalse(before.find("character"))
                self.assertTrue(before.find("F1"))
                wrong = [f for f in frames if f.find(said)]
                self.assertEqual(len(wrong), 4)         # ( d Enter +; the \ has its own
                x, y = wrong[-1].find("(\\d+")
                self.assertEqual(wrong[-1].row(y + 1)[x], "▲")
                self.assertFalse(frames[-1].find("re:"))
                found = view.match if cls is FileViewer else view.selection()
                self.assertEqual(found, (4, 10))

    def test_the_mark_of_a_place_out_of_sight(self):
        self.ask(FileViewer, *list("re:(" + "a" * 90))
        x, y = self.frames[-2].find("aaaa")
        self.assertEqual(self.frames[-2].row(y + 1)[x], "◂")

    def test_the_examples_and_the_way_out(self):
        view = self.ask(FileViewer, "F1", "ENTER", *list("re:("), "ESCAPE")
        self.assertTrue(any(f.find("the word cat") for f in self.frames))
        self.assertTrue(any(f.find("re:(") for f in self.frames))
        self.assertFalse(self.frames[-1].find("re:"))
        self.assertIsNone(view.match)

    def test_a_text_is_no_pattern(self):
        view = self.ask(FileViewer, *list("13"), "ENTER")
        self.assertEqual(view.match, (8, 10))
        self.assertFalse(any(f.find("character") for f in self.frames))


if __name__ == "__main__":
    unittest.main()
