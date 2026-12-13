"""
U1.5: lazy package init. ``import console_ui.ptyproc`` (and later ``vt``,
``cellcodec``, ``keyenc``) loads no UI module, while every public name of
the package still resolves.

Each check runs in a fresh interpreter (``sys.modules`` of this process
already holds everything).
"""
import json
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

UI = ("console_ui.app", "console_ui.widgets", "console_ui.menus",
      "console_ui.forms", "console_ui.themes", "console_ui.i18n",
      "console_ui.transport", "console_ui.keyboard", "console_ui.screen",
      "console_ui._accel")
HEADLESS = ("ptyproc", "vt", "cellcodec", "keyenc", "easing")
VT_NEEDS = ("console_ui.screen", "console_ui._accel")


def _child(code):
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


class HeadlessImport(unittest.TestCase):
    def test_headless_modules_load_no_ui(self):
        present = [m for m in HEADLESS
                   if os.path.exists(os.path.join(REPO, "console_ui", m + ".py"))]
        self.assertIn("ptyproc", present)
        code = ("import sys, json\n"
                + "".join("import console_ui.%s\n" % m for m in present)
                + "print(json.dumps(sorted(m for m in sys.modules "
                  "if m.startswith('console_ui'))))")
        mods = _child(code)
        # The emulator takes character widths and segmentation from
        # console_ui.screen (the client must measure text the same way), and
        # screen loads _accel. Nothing else of the UI may come along.
        allowed = VT_NEEDS if "vt" in present else ()
        self.assertEqual([m for m in UI if m in mods and m not in allowed], [])
        for m in present:
            self.assertIn("console_ui." + m, mods)

    def test_headless_modules_without_the_emulator_load_no_screen(self):
        present = [m for m in HEADLESS if m != "vt"
                   and os.path.exists(os.path.join(REPO, "console_ui", m + ".py"))]
        code = ("import sys, json\n"
                + "".join("import console_ui.%s\n" % m for m in present)
                + "print(json.dumps(sorted(m for m in sys.modules "
                  "if m.startswith('console_ui'))))")
        mods = _child(code)
        self.assertEqual([m for m in UI if m in mods], [])

    def test_bare_import_loads_no_ui(self):
        mods = _child("import sys, json, console_ui; print(json.dumps(sorted("
                      "m for m in sys.modules if m.startswith('console_ui'))))")
        self.assertEqual([m for m in UI if m in mods], [])

    def test_version_and_min_python_are_eager(self):
        got = _child("import sys, json, console_ui as c; print(json.dumps("
                     "[c.__version__, list(c.MIN_PYTHON), 'console_ui.app' in sys.modules]))")
        self.assertEqual(got[1], [3, 9])
        self.assertTrue(got[0])
        self.assertFalse(got[2])

    def test_every_name_in_all_resolves(self):
        got = _child(
            "import json, types, console_ui as c\n"
            "out = {}\n"
            "for n in c.__all__:\n"
            "    v = getattr(c, n)\n"
            "    out[n] = type(v).__name__\n"
            "out['_backend'] = c.core_backend()\n"
            "print(json.dumps(out))")
        self.assertEqual(got["App"], "type")
        self.assertEqual(got["Screen"], "type")
        self.assertEqual(got["widgets"], "module")
        self.assertEqual(got["keyboard"], "module")
        self.assertEqual(got["BOLD"], "int")
        self.assertIn(got["_backend"], ("py", "rust"))

    def test_star_import(self):
        got = _child(
            "import json\n"
            "ns = {}\n"
            "exec('from console_ui import *', ns)\n"
            "import console_ui, console_ui.app\n"
            "print(json.dumps([sorted(n for n in console_ui.__all__ if n not in ns),"
            " ns['App'] is console_ui.app.App]))")
        self.assertEqual(got, [[], True])

    def test_from_import_app_and_submodule_first(self):
        # a submodule imported before the package's lazy names were touched
        got = _child(
            "import json\n"
            "from console_ui.widgets import Panel\n"
            "from console_ui import App, BOLD, widgets, forms\n"
            "import console_ui.screen as s\n"
            "print(json.dumps([App.__module__, BOLD == s.BOLD, widgets.Panel is Panel,"
            " forms.__name__]))")
        self.assertEqual(got, ["console_ui.app", True, True, "console_ui.forms"])

    def test_dir_lists_the_lazy_names(self):
        got = _child("import json, console_ui as c; print(json.dumps(sorted(dir(c))))")
        for n in ("App", "Screen", "widgets", "intro", "forms", "core_backend",
                  "__version__", "MIN_PYTHON"):
            self.assertIn(n, got)


if __name__ == "__main__":
    unittest.main()
