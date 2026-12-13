"""
Golden token snapshots of console_ui.syntax.

Every ``tests/syntax/<lang>/<file>`` is tokenized line by line and compared
with ``<file>.tokens``. The language of a folder is the folder name; the
folder ``_engine`` holds test-only definitions (its ``*.json``, registered
for the test) next to their samples, whose language comes from the file
extension. ``CONUI_UPDATE_SNAPSHOTS=1`` rewrites the goldens (and writes the
missing ones). Read a new golden once by eye before committing it.

Golden format, one line per source line (tokens without the ``syn.``
prefix, rows numbered from 1)::

    3: [0,2,keyword] [3,8,function] [8,9,punctuation]
"""
import glob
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

from console_ui.syntax import engine  # noqa: E402
from console_ui.syntax.tokens import TOKENS  # noqa: E402

SYNTAX_DIR = os.path.join(REPO, "tests", "syntax")
ENGINE_DIR = "_engine"


def golden_text(lang, text):
    """The golden snapshot of *text* in *lang* (a Language)."""
    out = []
    state = None
    for i, line in enumerate(text.split("\n"), 1):
        if line.endswith("\r"):
            line = line[:-1]
        spans, state = engine.tokenize_line_ids(lang, line, state)
        out.append("%d:%s" % (i, "".join(" [%d,%d,%s]" % (s, e, TOKENS[t])
                                         for s, e, t in spans)))
    return "\n".join(out) + "\n"


def samples():
    """[(folder, sample path)] for every sample file under tests/syntax."""
    out = []
    if not os.path.isdir(SYNTAX_DIR):
        return out
    for folder in sorted(os.listdir(SYNTAX_DIR)):
        d = os.path.join(SYNTAX_DIR, folder)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if not os.path.isfile(p) or f.endswith(".tokens"):
                continue
            if folder == ENGINE_DIR and f.endswith(".json"):
                continue  # test-only definitions
            out.append((folder, p))
    return out


def _update():
    return os.environ.get("CONUI_UPDATE_SNAPSHOTS", "") not in ("", "0")


class TestGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine_langs = []
        for p in sorted(glob.glob(os.path.join(SYNTAX_DIR, ENGINE_DIR, "*.json"))):
            cls.engine_langs.append(engine.register_language(p).name)

    @classmethod
    def tearDownClass(cls):
        for name in cls.engine_langs:
            engine.unregister_language(name)

    def language_for(self, folder, path):
        if folder == ENGINE_DIR:
            lang = engine.find_language(os.path.splitext(path)[1])
        else:
            lang = engine.find_language(folder)
        self.assertIsNotNone(lang, "no language for %s" % path)
        return lang

    def test_there_are_samples(self):
        folders = {f for f, _ in samples()}
        self.assertIn(ENGINE_DIR, folders)
        self.assertIn("json", folders)

    def test_goldens(self):
        update = _update()
        for folder, path in samples():
            with self.subTest(sample=os.path.relpath(path, REPO)):
                with open(path, encoding="utf-8", newline="") as f:
                    text = f.read()
                got = golden_text(self.language_for(folder, path), text)
                gold = path + ".tokens"
                if update:
                    with open(gold, "w", encoding="utf-8", newline="\n") as f:
                        f.write(got)
                    continue
                self.assertTrue(os.path.exists(gold),
                                "%s has no golden; run with CONUI_UPDATE_SNAPSHOTS=1 "
                                "and read the result" % path)
                with open(gold, encoding="utf-8", newline="") as f:
                    want = f.read().replace("\r\n", "\n")
                self.assertEqual(got, want)

    def test_golden_format(self):
        lang = engine.load_language({"schema": 1, "name": "fmt", "states": {"root": [
            {"match": "[a-z]+", "token": "keyword"}]}})
        self.assertEqual(golden_text(lang, "ab cd\n\nx"),
                         "1: [0,2,keyword] [3,5,keyword]\n2:\n3: [0,1,keyword]\n")


if __name__ == "__main__":
    unittest.main()
