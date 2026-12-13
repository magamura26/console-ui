"""
Public API of console_ui.syntax: get_language detection
(data-driven over every shipped definition, plus a fixed table on
synthetic languages), register_language, languages(), highlight,
Highlighter, style_for/styled, the plain-text fallback, CONUI_SYNTAX_DIR,
the lazy import and the package data in pyproject.toml.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from fnmatch import fnmatchcase

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import syntax  # noqa: E402
from console_ui.syntax import detect, engine  # noqa: E402

LANGS = os.path.join(REPO, "console_ui", "syntax", "langs")


def shipped():
    """[(file stem, parsed JSON)] of every shipped definition."""
    out = []
    for p in sorted(glob.glob(os.path.join(LANGS, "*.json"))):
        with open(p, encoding="utf-8") as f:
            out.append((os.path.basename(p)[:-5], json.load(f)))
    return out


def example_for_glob(pat):
    """A file name that matches the glob *pat*."""
    out = re.sub(r"\[!?([^\]])[^\]]*\]", r"\1", pat)
    return out.replace("*", "x").replace("?", "x")


def child(code, env_extra=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("CONUI_SYNTAX_DIR", None)
    env.update(env_extra or {})
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


class TestShippedDefinitions(unittest.TestCase):
    """Data-driven over langs/*.json, so languages added later are covered."""

    def test_there_is_at_least_json(self):
        self.assertIn("json", [n for n, _ in shipped()])

    def test_file_name_is_the_language_name_and_lint_clean(self):
        for stem, data in shipped():
            with self.subTest(lang=stem):
                self.assertEqual(data.get("name"), stem)
                self.assertEqual(engine.check(os.path.join(LANGS, stem + ".json"),
                                              languages=syntax.languages()), [])

    def test_names_and_aliases_are_unique(self):
        seen = {}
        for stem, data in shipped():
            for key in [stem] + [a.lower() for a in data.get("aliases", [])]:
                with self.subTest(key=key):
                    self.assertNotIn(key, seen, "%r used by %s and %s"
                                     % (key, seen.get(key), stem))
                    seen[key] = stem

    def declarers(self, field, value, fold=True):
        out = []
        for stem, data in shipped():
            vals = data.get(field, [])
            if fold:
                vals = [v.lower() for v in vals]
                value = value.lower()
            if value in vals:
                out.append(stem)
        return sorted(out)

    def test_name_and_aliases(self):
        for stem, data in shipped():
            for key in [stem] + data.get("aliases", []):
                for variant in (key, key.upper(), " %s " % key):
                    with self.subTest(name=variant):
                        lang = syntax.get_language(name=variant)
                        self.assertIsNotNone(lang)
                        self.assertEqual(lang.name, stem)

    def test_extensions(self):
        for stem, data in shipped():
            for ext in data.get("extensions", []):
                owners = self.declarers("extensions", ext)
                for fname in ("file" + ext, "dir/sub/FILE" + ext.upper(),
                              "C:\\x\\a.b" + ext):
                    with self.subTest(filename=fname):
                        lang = syntax.get_language(filename=fname)
                        self.assertIsNotNone(lang)
                        self.assertEqual(lang.name, owners[0])

    def test_filenames(self):
        for stem, data in shipped():
            for f in data.get("filenames", []):
                if set("*?[") & set(f):
                    fname = example_for_glob(f)
                    self.assertTrue(fnmatchcase(fname, f))
                else:
                    fname = f
                with self.subTest(filename=fname):
                    lang = syntax.get_language(filename="some/dir/" + fname)
                    self.assertIsNotNone(lang)
                    declares = [n for n, d in shipped()
                                if any(fnmatchcase(fname, g) or g == fname
                                       for g in d.get("filenames", []))]
                    self.assertIn(lang.name, declares)

    def test_first_line_patterns_compile_and_shebang_samples_detect(self):
        for stem, data in shipped():
            lang = syntax.get_language(name=stem)
            self.assertEqual(len(lang.first_line_patterns), len(data.get("first_line", [])))
            for p in sorted(glob.glob(os.path.join(REPO, "tests", "syntax", stem, "*"))):
                if p.endswith(".tokens"):
                    continue
                with open(p, encoding="utf-8") as f:
                    first = f.readline()
                if first.startswith("#!") and lang.first_line_patterns:
                    with self.subTest(sample=p):
                        self.assertEqual(syntax.get_language(first_line=first).name, stem)

    def test_shebang_interpreter_by_name(self):
        langs = {n: syntax.get_language(name=n) for n, _ in shipped()}
        for stem, _ in shipped():
            line = "#!/usr/bin/env " + stem
            # a first_line pattern of some language may claim the line first
            claim = [n for n, lg in sorted(langs.items())
                     if any(re.search(p, line) for p in lg.first_line_patterns)]
            with self.subTest(line=line):
                self.assertEqual(syntax.get_language(first_line=line).name,
                                 claim[0] if claim else stem)


class TestDetectionTable(unittest.TestCase):
    """Fixed cases on synthetic languages (independent of what ships)."""

    DEFS = [
        {"schema": 1, "name": "zz-docker", "filenames": ["Zzdockerfile", "Zzdockerfile.*",
                                                        "*.zzdockerfile"],
         "first_line": ["^#\\s*zzsyntax="], "states": {"root": []}},
        {"schema": 1, "name": "zz-make", "aliases": ["zz-mk"], "extensions": [".zmk"],
         "filenames": ["Zzmakefile", "GNUzzmakefile"], "states": {"root": []}},
        {"schema": 1, "name": "zz-snake", "aliases": ["zz-py"],
         "extensions": [".zpy", ".zpyi"], "first_line": ["^#!.*\\bzzpython[0-9.]*\\b"],
         "states": {"root": []}},
        {"schema": 1, "name": "zz-ts", "extensions": [".zts"], "states": {"root": []}},
        {"schema": 1, "name": "zz-dts", "extensions": [".d.zts"], "states": {"root": []}},
        {"schema": 1, "name": "zz-perl", "aliases": ["zzperl"], "states": {"root": []}},
        {"schema": 1, "name": "zz-a", "extensions": [".zdup"], "states": {"root": []}},
        {"schema": 1, "name": "zz-b", "extensions": [".zdup"], "states": {"root": []}},
    ]

    @classmethod
    def setUpClass(cls):
        # the fixture must not shadow a shipped name, alias, extension or
        # file name (the table would then test the shipped languages)
        taken = set()
        for stem, data in shipped():
            taken.update([stem] + data.get("aliases", []) + data.get("extensions", [])
                         + data.get("filenames", []))
        taken = {t.lower() for t in taken}
        for d in cls.DEFS:
            mine = [d["name"]] + d.get("aliases", []) + d.get("extensions", []) \
                + d.get("filenames", [])
            assert not taken & {m.lower() for m in mine}, taken & set(mine)
        for d in cls.DEFS:
            syntax.register_language(d)

    @classmethod
    def tearDownClass(cls):
        for d in cls.DEFS:
            syntax.unregister_language(d["name"])

    def name(self, **kw):
        lang = syntax.get_language(**kw)
        return lang.name if lang is not None else None

    def test_table(self):
        cases = [
            ({"name": "zz-snake"}, "zz-snake"),
            ({"name": "ZZ-PY"}, "zz-snake"),
            ({"name": "zpy"}, "zz-snake"),                 # extension as a name
            ({"filename": "Zzdockerfile"}, "zz-docker"),
            ({"filename": "zzdockerfile"}, "zz-docker"),   # case-insensitive fallback
            ({"filename": "Zzdockerfile.dev"}, "zz-docker"),
            ({"filename": "/srv/app/zzdockerfile.PROD"}, "zz-docker"),
            ({"filename": "base.zzdockerfile"}, "zz-docker"),
            ({"filename": "Zzmakefile"}, "zz-make"),
            ({"filename": "src\\GNUzzmakefile"}, "zz-make"),
            ({"filename": "rules.ZMK"}, "zz-make"),
            ({"filename": "x.zpyi"}, "zz-snake"),
            ({"filename": "types.d.zts"}, "zz-dts"),       # longest extension
            ({"filename": "main.zts"}, "zz-ts"),
            ({"filename": "two.zdup"}, "zz-a"),            # tie: first by name
            ({"filename": "README.zz-none"}, None),
            ({"filename": "noext."}, None),
            ({"first_line": "#!/usr/bin/zzpython3"}, "zz-snake"),
            ({"first_line": "\ufeff#!/usr/bin/env zzpython3.11 -u"}, "zz-snake"),
            ({"first_line": "# zzsyntax=docker/dockerfile:1"}, "zz-docker"),
            ({"first_line": "#!/usr/bin/env -S zzperl -w"}, "zz-perl"),
            ({"first_line": "#!/opt/bin/zzperl5.36"}, "zz-perl"),
            ({"first_line": "#!/usr/bin/env"}, None),
            ({"first_line": "plain text"}, None),
            ({"name": "nosuch", "filename": "a.zts"}, "zz-ts"),   # falls through
            ({"name": "zz-make", "filename": "a.zts"}, "zz-make"),
            ({"filename": "unknown.bin", "first_line": "#!/bin/zzpython"}, "zz-snake"),
            ({}, None),
            ({"name": "", "filename": "", "first_line": ""}, None),
        ]
        for kw, want in cases:
            with self.subTest(**{k: repr(v) for k, v in kw.items()}):
                self.assertEqual(self.name(**kw), want)

    def test_tables_follow_the_registry(self):
        self.assertIsNone(self.name(filename="a.zznew"))
        syntax.register_language({"schema": 1, "name": "zz-new", "extensions": [".zznew"],
                                  "states": {"root": []}})
        try:
            self.assertEqual(self.name(filename="a.zznew"), "zz-new")
        finally:
            syntax.unregister_language("zz-new")
        self.assertIsNone(self.name(filename="a.zznew"))


class TestApi(unittest.TestCase):
    def test_exports(self):
        for name in ("get_language", "register_language", "unregister_language",
                     "languages", "highlight", "tokenize_line", "Highlighter",
                     "style_for", "styled", "Language", "TOKENS"):
            self.assertIn(name, syntax.__all__)
            self.assertTrue(hasattr(syntax, name), name)

    def test_languages_lists_shipped_and_registered(self):
        names = syntax.languages()
        self.assertEqual(names, sorted(names))
        self.assertIn("json", names)
        syntax.register_language({"schema": 1, "name": "zz-listed", "states": {"root": []}})
        try:
            self.assertIn("zz-listed", syntax.languages())
        finally:
            syntax.unregister_language("zz-listed")
        self.assertNotIn("zz-listed", syntax.languages())

    def test_register_validates_and_replaces(self):
        with self.assertRaisesRegex(ValueError, "unknown token 'nope'"):
            syntax.register_language({"schema": 1, "name": "zz-bad", "states": {
                "root": [{"match": "x", "token": "nope"}]}})
        a = syntax.register_language({"schema": 1, "name": "zz-rep", "states": {
            "root": [{"match": "x", "token": "keyword"}]}})
        b = syntax.register_language({"schema": 1, "name": "zz-rep", "states": {
            "root": [{"match": "x", "token": "number"}]}})
        try:
            self.assertIs(syntax.get_language(name="zz-rep"), b)
            self.assertIsNot(a, b)
            self.assertEqual(syntax.highlight("x", "zz-rep"), [[(0, 1, "syn.number")]])
        finally:
            syntax.unregister_language("zz-rep")

    def test_plain_text_fallback(self):
        self.assertIsNone(syntax.get_language())
        self.assertIsNone(syntax.get_language(name="no-such-language"))
        self.assertIsNone(syntax.get_language(filename="notes.txt-nope"))

    def test_highlight_and_highlighter(self):
        lang = syntax.get_language(filename="data.json")
        self.assertEqual(lang.name, "json")
        text = '{"a": [1, true]}\n"x"'
        out = syntax.highlight(text, lang)
        hl = syntax.Highlighter(lang)
        lines = text.split("\n")
        self.assertEqual([hl.spans(i, t) for i, t in enumerate(lines)], out)
        runs = syntax.styled(lines[1], out[1], None, "text", "bg")
        self.assertEqual("".join(r[0] for r in runs), lines[1])
        self.assertEqual(syntax.style_for(None, "syn.string"), hl.style("syn.string"))
        spans, end = syntax.tokenize_line(lang, lines[0])
        self.assertEqual(spans, out[0])


class TestUserDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write(self, name, data):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_user_directory_adds_and_replaces(self):
        self.write("mine.json", {"schema": 1, "name": "zz-mine", "extensions": [".mine"],
                                 "states": {"root": [{"match": "m", "token": "keyword"}]}})
        self.write("json.json", {"schema": 1, "name": "json", "extensions": [".json"],
                                 "states": {"root": [{"match": ".+", "token": "error"}]}})
        code = ("import json, os; from console_ui import syntax\n"
                "os.environ.pop('CONUI_SYNTAX_DIR')\n"   # read once, at import
                "print(json.dumps([syntax.get_language(filename='a.mine').name,"
                " syntax.highlight('{}', 'json'), 'zz-mine' in syntax.languages(),"
                " syntax.get_language(name='json').source]))")
        got = child(code, {"CONUI_SYNTAX_DIR": self.dir})
        self.assertEqual(got[0], "zz-mine")
        self.assertEqual(got[1], [[[0, 2, "syn.error"]]])
        self.assertTrue(got[2])
        self.assertEqual(os.path.dirname(got[3]), self.dir)

    def test_broken_user_file_fails_loud(self):
        self.write("bad.json", {"schema": 1, "name": "zz-bad", "states": {
            "root": [{"match": "x", "token": "nope"}]}})
        env = dict(os.environ, CONUI_SYNTAX_DIR=self.dir,
                   PYTHONPATH=REPO + os.pathsep + os.environ.get("PYTHONPATH", ""))
        out = subprocess.run([sys.executable, "-c",
                              "from console_ui import syntax; syntax.languages()"],
                             cwd=REPO, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("bad.json: state 'root' rule 0: unknown token 'nope'", out.stderr)


class TestLazyImport(unittest.TestCase):
    def test_import_console_ui_does_not_import_syntax(self):
        got = child("import json, sys, console_ui\n"
                    "from console_ui import App\n"
                    "from console_ui.widgets import Panel\n"
                    "print(json.dumps(sorted(m for m in sys.modules"
                    " if m.startswith('console_ui.syntax'))))")
        self.assertEqual(got, [])

    def test_import_syntax_keeps_the_ui_out(self):
        got = child("import json, sys\n"
                    "from console_ui import syntax\n"
                    "syntax.highlight('[1]', 'json')\n"
                    "print(json.dumps(sorted(m for m in sys.modules if m in ("
                    "'console_ui.syntax.highlight', 'console_ui.syntax.theme',"
                    " 'console_ui.screen', 'console_ui.app', 'console_ui.widgets'))))")
        self.assertEqual(got, [])

    def test_highlight_stays_callable_after_the_module_import(self):
        got = child("import json\n"
                    "from console_ui import syntax\n"
                    "a = syntax.highlight('[1]', 'json')\n"
                    "syntax.Highlighter\n"
                    "b = syntax.highlight('[1]', 'json')\n"
                    "import console_ui.syntax.highlight\n"
                    "c = syntax.highlight('[1]', 'json')\n"
                    "from console_ui.syntax.highlight import Highlighter\n"
                    "print(json.dumps([a == b == c, Highlighter is syntax.Highlighter]))")
        self.assertEqual(got, [True, True])

    def test_lazy_names_resolve(self):
        got = child("import json\n"
                    "from console_ui import syntax\n"
                    "print(json.dumps([syntax.Highlighter.__name__,"
                    " syntax.style_for(None, 'syn.keyword')[0] is not None,"
                    " callable(syntax.styled)]))")
        self.assertEqual(got, ["Highlighter", True, True])


def _pyproject():
    """packages and package-data of [tool.setuptools] (tomllib when there is
    one; on 3.9/3.10 a parser for the two simple keys used here)."""
    path = os.path.join(REPO, "pyproject.toml")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        st = tomllib.loads(text)["tool"]["setuptools"]
        return st["packages"], st.get("package-data", {})
    section = None
    packages, data = None, {}
    for line in text.splitlines():
        s = line.split("#", 1)[0].strip()
        if s.startswith("["):
            section = s.strip("[]").strip()
            continue
        m = re.match(r'^("?)([\w.]+)\1\s*=\s*(\[.*\])$', s)
        if not m:
            continue
        if section == "tool.setuptools" and m.group(2) == "packages":
            packages = json.loads(m.group(3))
        elif section == "tool.setuptools.package-data":
            data[m.group(2)] = json.loads(m.group(3))
    return packages, data


class TestPackageData(unittest.TestCase):
    def test_config_ships_the_package_and_its_json(self):
        packages, data = _pyproject()
        self.assertIn("console_ui.syntax", packages)
        # every package directory (with __init__.py) is listed
        for init in glob.glob(os.path.join(REPO, "console_ui", "**", "__init__.py"),
                              recursive=True):
            rel = os.path.relpath(os.path.dirname(init), REPO)
            self.assertIn(rel.replace(os.sep, "."), packages)
        pats = data.get("console_ui.syntax", [])
        pkg = os.path.join(REPO, "console_ui", "syntax")
        files = glob.glob(os.path.join(pkg, "*.json")) + glob.glob(
            os.path.join(pkg, "langs", "*.json"))
        self.assertIn(os.path.join(pkg, "langs", "json.json"), files)
        self.assertIn(os.path.join(pkg, "tuning.json"), files)
        for f in files:
            rel = os.path.relpath(f, pkg).replace(os.sep, "/")
            self.assertTrue(any(fnmatchcase(rel, p) and rel.count("/") == p.count("/")
                                for p in pats), "%s not in package data %r" % (rel, pats))

    def test_wheel_lists_the_json_files(self):
        try:
            import setuptools
        except ImportError:
            self.skipTest("setuptools is not installed (no offline wheel build); "
                          "the package-data config is checked above")
        major = int(setuptools.__version__.split(".")[0])
        if major < 68:
            self.skipTest("setuptools %s < 68 (pyproject needs >= 68)" % setuptools.__version__)
        tmp = tempfile.mkdtemp()
        try:
            src = os.path.join(tmp, "src")
            os.mkdir(src)
            for f in ("pyproject.toml", "README.md"):
                shutil.copy(os.path.join(REPO, f), src)
            shutil.copytree(os.path.join(REPO, "console_ui"), os.path.join(src, "console_ui"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            out = os.path.join(tmp, "dist")
            r = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps",
                                "--no-build-isolation", "--no-index", "-w", out, src],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True, timeout=300)
            if r.returncode != 0:
                self.skipTest("offline wheel build failed: %s" % r.stderr[-300:])
            wheel = glob.glob(os.path.join(out, "*.whl"))[0]
            names = zipfile.ZipFile(wheel).namelist()
            for f in ("console_ui/syntax/__init__.py", "console_ui/syntax/engine.py",
                      "console_ui/syntax/langs/json.json", "console_ui/syntax/tuning.json"):
                self.assertIn(f, names)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
