import ast
import os
import subprocess
import sys
import tempfile
import time
import unittest

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(PKG))
POSIX = hasattr(os, "getuid")


def _env(**extra):
    env = dict(os.environ)
    env.pop("CONMUX", None)
    sep = os.pathsep
    env["PYTHONPATH"] = sep.join([ROOT, PKG] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env.update(extra)
    return env


class TestImportRule(unittest.TestCase):
    def test_no_console_ui_after_import_and_parser(self):
        code = (
            "import sys\n"
            "import conmux, conmux.cli\n"
            "conmux.cli.build_parser()\n"
            "bad = [m for m in sys.modules if m == 'console_ui' or m.startswith('console_ui.')]\n"
            "sys.exit(1 if bad else 0)\n"
        )
        r = subprocess.run([sys.executable, "-c", code], env=_env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_control_commands_do_not_import_console_ui(self):
        code = (
            "import sys\n"
            "from conmux import cli\n"
            "for argv in (['ls'], ['kill-server'], ['kill-session'], ['replay', 'f']):\n"
            "    cli.main(argv)\n"
            "bad = [m for m in sys.modules if m.startswith('console_ui')]\n"
            "sys.exit(1 if bad else 0)\n"
        )
        with tempfile.TemporaryDirectory(dir="/tmp") as d:   # no server there: nothing is touched
            r = subprocess.run([sys.executable, "-c", code], env=_env(XDG_RUNTIME_DIR=d, XDG_STATE_HOME=d),
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class TestModule(unittest.TestCase):
    def test_help_everywhere(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "--help"], env=_env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("kill-server", r.stdout)

    @unittest.skipUnless(POSIX and sys.platform.startswith("linux"), "Linux only")
    def test_ls_without_a_server(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d:
            env = _env(XDG_RUNTIME_DIR=d, XDG_STATE_HOME=d)
            t0 = time.perf_counter()
            r = subprocess.run([sys.executable, "-m", "conmux", "ls"], env=env, capture_output=True, text=True)
            self.assertLess(time.perf_counter() - t0, 5)
            self.assertEqual(os.listdir(os.path.join(d, "conmux")), [])
        self.assertEqual(r.returncode, 1)
        self.assertIn("conmux: no server running on", r.stderr)

    @unittest.skipIf(sys.platform.startswith("linux"), "non-Linux only")
    def test_other_platform_message(self):
        r = subprocess.run([sys.executable, "-m", "conmux", "ls"], env=_env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(), "conmux: Linux only")


class TestSources(unittest.TestCase):
    def _files(self):
        for base in (os.path.join(PKG, "conmux"), os.path.join(PKG, "tests")):
            for name in sorted(os.listdir(base)):
                if name.endswith(".py"):
                    yield os.path.join(base, name)

    def test_parse_at_python_39(self):
        for path in self._files():
            with open(path, encoding="utf-8") as f:
                ast.parse(f.read(), path, feature_version=(3, 9))

    def test_no_sleep_in_the_package(self):
        for path in self._files():
            if os.sep + "tests" + os.sep in path:
                continue
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "sleep":
                    self.fail("sleep in " + path)
                if isinstance(node, ast.ImportFrom) and any(a.name == "sleep" for a in node.names):
                    self.fail("sleep in " + path)
