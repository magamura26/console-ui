"""
The Python floor. ``pyproject.toml`` says ``requires-python`` >= 3.9 and
``console_ui.MIN_PYTHON`` guards the import; this checks the two agree and
that no source in the package, examples, tools or demos uses syntax or a
stdlib call newer than the floor. It is a static check (the suite itself runs
on whatever interpreter is at hand), so it cannot replace a CI job on the real
oldest interpreter, but it catches the usual regressions: ``match``,
parenthesised ``with``, ``X | Y`` types, ``zip(strict=)``, ``int.bit_count``,
``itertools.pairwise`` and friends.
"""
import ast
import glob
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

import console_ui  # noqa: E402


def _floor():
    with open(os.path.join(REPO, "pyproject.toml"), encoding="utf-8") as f:
        m = re.search(r'requires-python\s*=\s*"\s*>=\s*(\d+)\.(\d+)', f.read())
    return int(m.group(1)), int(m.group(2))


def _sources():
    pats = ("console_ui/**/*.py", "*.py", "examples/*.py", "tools/*.py")
    out = []
    for pat in pats:
        out += glob.glob(os.path.join(REPO, pat), recursive=True)
    return sorted(set(out))


# Attribute / name uses introduced after 3.9 (3.10-3.12 stdlib additions).
NEWER_ATTRS = {"bit_count", "pairwise", "TypeAlias", "ParamSpec", "NoneType",
               "stdlib_module_names", "aclosing"}
NEWER_NAMES = {"anext", "aiter", "EncodingWarning", "ExceptionGroup", "TaskGroup"}


class TestPythonFloor(unittest.TestCase):
    def test_pyproject_and_the_import_guard_agree(self):
        self.assertEqual(_floor(), console_ui.MIN_PYTHON)

    def test_guard_names_the_versions(self):
        with open(os.path.join(REPO, "console_ui", "__init__.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("sys.version_info < MIN_PYTHON", src)

    def test_sources_parse_at_the_floor_grammar(self):
        floor = _floor()
        bad = []
        for path in _sources():
            with open(path, encoding="utf-8") as f:
                src = f.read()
            try:
                ast.parse(src, path, feature_version=floor)
            except SyntaxError as e:
                bad.append("%s:%s %s" % (os.path.relpath(path, REPO), e.lineno, e.msg))
        self.assertEqual(bad, [])

    def test_no_stdlib_calls_newer_than_the_floor(self):
        bad = []
        for path in _sources():
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read(), path)
            rel = os.path.relpath(path, REPO)
            ann = []
            for n in ast.walk(tree):
                if isinstance(n, ast.Attribute) and n.attr in NEWER_ATTRS:
                    bad.append("%s:%d .%s" % (rel, n.lineno, n.attr))
                elif isinstance(n, ast.Name) and n.id in NEWER_NAMES:
                    bad.append("%s:%d %s" % (rel, n.lineno, n.id))
                elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                        and n.func.id == "zip"
                        and any(k.arg == "strict" for k in n.keywords)):
                    bad.append("%s:%d zip(strict=)" % (rel, n.lineno))
                elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                        and n.func.id == "isinstance" and len(n.args) == 2
                        and isinstance(n.args[1], ast.BinOp)):
                    bad.append("%s:%d isinstance(x, A | B)" % (rel, n.lineno))
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = n.args
                    ann += [x.annotation for x in a.args + a.kwonlyargs + a.posonlyargs
                            if x.annotation]
                    if n.returns:
                        ann.append(n.returns)
                elif isinstance(n, ast.AnnAssign):
                    ann.append(n.annotation)
            for a in ann:
                for x in ast.walk(a):
                    if isinstance(x, ast.BinOp) and isinstance(x.op, ast.BitOr):
                        bad.append("%s:%d `X | Y` annotation" % (rel, x.lineno))
        self.assertEqual(bad, [])

    def test_entry_points_lookup_handles_both_apis(self):
        # importlib.metadata.entry_points() returns a dict on 3.9 and a
        # selectable object from 3.10: spec._entry_points must cope with both.
        from unittest import mock
        from console_ui import spec

        class Eps(list):
            def select(self, group):
                return [e for e in self if e == group]

        with mock.patch("importlib.metadata.entry_points",
                        lambda: Eps([spec.ENTRY_POINT_GROUP, "x"])):
            self.assertEqual(spec._entry_points(), [spec.ENTRY_POINT_GROUP])
        with mock.patch("importlib.metadata.entry_points",
                        lambda: {spec.ENTRY_POINT_GROUP: ["a"], "other": ["b"]}):
            self.assertEqual(spec._entry_points(), ["a"])


if __name__ == "__main__":
    unittest.main()
