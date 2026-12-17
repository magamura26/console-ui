"""
Every public widget of the library is shown somewhere in the demo.

The test walks the ``console_ui`` modules, takes every public name bound to
a ``Widget`` subclass defined in that module (aliases such as
``NumberInput`` included), and looks for each one in the code of ``demo/``:
an import, a name or an attribute, read with ``ast`` so a word in a comment
or a docstring does not count. A new widget without a demo shows up here.
"""
import ast
import importlib
import inspect
import os
import pkgutil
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
from console_ui.widgets import Widget  # noqa: E402

DEMO = os.path.join(REPO, "demo")

#: Modules left out: the designer's widgets are its own internals (its
#: preview pane), not part of the widget set an app builds with.
SKIP_MODULES = {"console_ui.designer"}
if os.name != "nt":
    # the Windows pseudoconsole: it imports msvcrt, and shell_window imports
    # it on Windows only
    SKIP_MODULES.add("console_ui._conpty")

#: Public widget names the demo need not show, each with its reason. Keep it
#: to bases and abstract classes.
EXCLUDED = {
    "Widget": "the base class every widget derives from",
    # Until a demo page shows them (conmux plan F3.1 feeds them from the
    # server's listings; the demo has no row source of its own yet). Drop
    # these entries with that page.
    "FileList": "draws a row source; shown by a Files page that is not written yet",
    "FilePanels": "two FileLists; shown by the same page",
}


def library_widgets():
    """``{name: "module.name"}`` of every public ``Widget`` subclass (and
    alias of one) defined in a ``console_ui`` module."""
    out = {}
    for info in pkgutil.iter_modules(console_ui.__path__):
        modname = "console_ui." + info.name
        if modname in SKIP_MODULES:
            continue
        mod = importlib.import_module(modname)
        for name, obj in vars(mod).items():
            if name.startswith("_") or not inspect.isclass(obj):
                continue
            if issubclass(obj, Widget) and obj.__module__ == modname:
                out[name] = "%s.%s" % (modname, name)
    return out


def demo_names():
    """Every identifier the code of ``demo/`` uses: imported names, names
    and attribute names."""
    names = set()
    for base, _dirs, files in os.walk(DEMO):
        for fname in files:
            if not fname.endswith(".py"):
                continue
            with open(os.path.join(base, fname), encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), fname)
            for node in ast.walk(tree):
                if isinstance(node, ast.alias):
                    names.add(node.name.rsplit(".", 1)[-1])
                elif isinstance(node, ast.Name):
                    names.add(node.id)
                elif isinstance(node, ast.Attribute):
                    names.add(node.attr)
    return names


class WidgetCoverageTests(unittest.TestCase):
    def test_the_walk_finds_the_widget_set(self):
        found = library_widgets()
        for name in ("Button", "DataTable", "PropertyGrid", "LogPanel", "SpinBox",
                     "NumberInput", "SplitPane", "Image"):
            self.assertIn(name, found)
        self.assertGreater(len(found), 40)
        self.assertNotIn("_Layout", found)

    def test_every_public_widget_appears_in_the_demo(self):
        used = demo_names()
        missing = sorted(where for name, where in library_widgets().items()
                         if name not in used and name not in EXCLUDED)
        self.assertEqual(missing, [], "widgets the demo never shows")

    def test_the_exclusions_are_still_needed(self):
        found = library_widgets()
        for name in EXCLUDED:
            self.assertIn(name, found, "%s is not a library widget any more" % name)


if __name__ == "__main__":
    unittest.main()
