"""syntax.for_file: language detection + Highlighter, None for plain text."""
import os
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

from console_ui import syntax  # noqa: E402


class ForFile(unittest.TestCase):
    def test_by_filename(self):
        hl = syntax.for_file("pkg/mod.py")
        self.assertIsInstance(hl, syntax.Highlighter)
        self.assertEqual(hl.language.name, "python")
        spans = hl.spans(0, "def f(): pass")
        self.assertIn("syn.keyword", [r for _, _, r in spans])

    def test_by_first_line_and_name(self):
        self.assertEqual(syntax.for_file("script", "#!/usr/bin/env python3")
                         .language.name, "python")
        self.assertEqual(syntax.for_file(name="py").language.name, "python")

    def test_plain_text_is_none(self):
        self.assertIsNone(syntax.for_file("notes.txt"))
        self.assertIsNone(syntax.for_file())

    def test_kwargs_and_independence(self):
        a, b = syntax.for_file("a.py", window=32), syntax.for_file("a.py")
        self.assertIsNot(a, b)
        self.assertEqual(a.window, 32)


if __name__ == "__main__":
    unittest.main()
