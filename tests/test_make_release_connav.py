"""``connav.cmd`` as ``tools/make_release.py`` writes it: it starts no program
from the folder it is run in. ``cmd.exe`` looks there first for a bare name,
and an empty, ``.`` or relative entry of PATH means that folder too."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS = str(Path(__file__).resolve().parent.parent / "tools")
STUB = (b'import os, sys\nprint("STUB", sys.argv[1:])\n'
        b'print("SET", os.environ.get("NoDefaultCurrentDirectoryInExePath".upper()))\n'
        b'print("CWD", os.getcwd())\n'
        b'sys.exit(7)\n')


@unittest.skipUnless(os.name == "nt", "a Windows launcher")
class Launcher(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        sys.path.insert(0, TOOLS)
        self.addCleanup(sys.path.remove, TOOLS)
        import make_release
        out = self.tmp / "a & b"
        out.mkdir()
        with mock.patch.multiple(
                make_release, DIST=out, core_files=lambda tag: {},
                connav_files=lambda tag: {},
                tracked=lambda *paths: {"apps/connav/__main__.py": STUB}), \
                redirect_stdout(io.StringIO()):
            name = make_release.pack_connav()
        self.launcher = out / name / "connav.cmd"
        # the folder ConNAV is started from, with programs planted in it
        self.system = os.environ["SystemRoot"]
        self.cwd = self.start_folder("from (here)")

    def start_folder(self, name):
        folder = self.tmp / name
        folder.mkdir()
        for program in ("py", "python", "where"):
            (folder / (program + ".bat")).write_text("@echo off\necho.>ran-%s\n" % program)
        self.plant(folder)
        return folder

    def plant(self, folder):
        """A ``py.exe`` and a ``python.exe`` that are not Python: run in place
        of it, they do not print the stub's lines."""
        for name in ("py.exe", "python.exe"):
            shutil.copy(os.path.join(self.system, "System32", "where.exe"),
                        str(folder / name))

    def run_launcher(self, path):
        env = {k: v for k, v in os.environ.items()
               if k.upper() not in ("PATH", "NODEFAULTCURRENTDIRECTORYINEXEPATH")}
        env["PATH"] = path
        # "call": cmd would take the quotes off a first word with "&" in its path
        got = subprocess.run(
            [os.path.join(self.system, "System32", "cmd.exe"), "/d", "/c", "call",
             str(self.launcher), "two words", "plain"],
            cwd=str(self.cwd), env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(list(self.cwd.glob("ran-*")), [])
        return got

    def assert_python_ran(self, *entries):
        """Python ran, not a planted program, in the folder of the start, with
        ``entries`` before its own folder on PATH. A start folder on another
        drive is not tested."""
        got = self.run_launcher(os.pathsep.join(
            list(entries) + [os.path.dirname(sys.executable),
                             os.path.join(self.system, "System32")]))
        self.assertIn("STUB ['two words', 'plain']", got.stdout, got.stderr)
        self.assertIn("CWD %s\n" % self.cwd, got.stdout)
        self.assertEqual(got.returncode, 7, got.stderr)
        # what the launcher sets for itself does not reach ConNAV's shells
        self.assertIn("SET None", got.stdout)

    def test_nothing_from_the_current_folder(self):
        # an empty entry and "." mean the current folder to where.exe
        self.assert_python_ran("", ".")

    def test_a_folder_name_like_a_loop_variable(self):
        self.cwd = self.start_folder("from %I")
        self.assert_python_ran("", ".")

    def test_a_relative_entry_of_the_search_path(self):
        (self.cwd / "bin").mkdir()
        self.plant(self.cwd / "bin")
        self.assert_python_ran("bin")

    def test_no_python(self):
        got = self.run_launcher(os.pathsep.join(
            [".", os.path.join(self.system, "System32")]))
        self.assertEqual(got.returncode, 1, got.stdout)
        self.assertIn("Python was not found", got.stderr)


if __name__ == "__main__":
    unittest.main()
