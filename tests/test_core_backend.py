"""Rust port phase R0: the CONUI_CORE switch in console_ui/_accel.py.

The selection logic is tested with ``_accel.load(env)`` and a stand-in
``console_ui_core`` module, so it runs whether or not the real extension is
built. ``TestRealExtension`` checks the built extension and is skipped when
it is not installed.
"""
import os
import subprocess
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import console_ui  # noqa: E402
from console_ui import _accel  # noqa: E402

try:
    import console_ui_core as _real
except ImportError:
    _real = None


def _fake(abi=_accel.CORE_ABI):
    m = types.ModuleType("console_ui_core")
    m.CORE_ABI = abi
    return m


class _Slot:
    """Put *mod* at ``sys.modules["console_ui_core"]`` and restore only that
    key afterwards (``mock.patch.dict`` would also drop every module imported
    meanwhile, and a re-import elsewhere then makes new module objects)."""
    _MISSING = object()

    def __init__(self, mod):
        self.mod = mod

    def __enter__(self):
        self.old = sys.modules.get("console_ui_core", self._MISSING)
        sys.modules["console_ui_core"] = self.mod

    def __exit__(self, *exc):
        if self.old is self._MISSING:
            sys.modules.pop("console_ui_core", None)
        else:
            sys.modules["console_ui_core"] = self.old


class TestLoad(unittest.TestCase):
    def _with(self, mod):
        return _Slot(mod)

    def test_py_never_imports(self):
        with self._with(_fake()):
            self.assertEqual(_accel.load({"CONUI_CORE": "py"}), (None, "py"))

    def test_auto_uses_a_matching_extension(self):
        fake = _fake()
        with self._with(fake):
            self.assertIs(_accel.load({})[0], fake)
            self.assertIs(_accel.load({"CONUI_CORE": "auto"})[0], fake)

    def test_auto_falls_back_when_missing(self):
        with self._with(None):              # None in sys.modules: ImportError
            self.assertEqual(_accel.load({}), (None, "auto"))

    def test_auto_falls_back_on_abi_mismatch(self):
        with self._with(_fake(abi=_accel.CORE_ABI + 1)):
            self.assertEqual(_accel.load({}), (None, "auto"))

    def test_rust_raises_when_missing(self):
        with self._with(None):
            with self.assertRaises(ImportError):
                _accel.load({"CONUI_CORE": "rust"})

    def test_rust_raises_on_abi_mismatch(self):
        with self._with(_fake(abi=0)):
            with self.assertRaises(ImportError):
                _accel.load({"CONUI_CORE": "rust"})

    def test_free_threaded_interpreter_uses_python(self):
        from unittest import mock
        with self._with(_fake()), mock.patch.object(
                _accel.sys, "_is_gil_enabled", lambda: False, create=True):
            self.assertEqual(_accel.load({}), (None, "auto"))
            with self.assertRaises(ImportError):
                _accel.load({"CONUI_CORE": "rust"})

    def test_value_is_case_and_space_insensitive(self):
        with self._with(_fake()):
            self.assertEqual(_accel.load({"CONUI_CORE": " PY "}), (None, "py"))

    def test_unknown_value_is_an_error(self):
        with self.assertRaises(ValueError):
            _accel.load({"CONUI_CORE": "go"})


class TestBackendReport(unittest.TestCase):
    def test_core_backend_is_exported(self):
        self.assertIs(console_ui.core_backend, _accel.core_backend)
        self.assertIn(console_ui.core_backend(), ("py", "rust"))

    def test_child_with_py_reports_py(self):
        env = dict(os.environ, CONUI_CORE="py")
        out = subprocess.run(
            [sys.executable, "-c", "import console_ui; print(console_ui.core_backend())"],
            cwd=REPO,
            env=env, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "py")


@unittest.skipIf(_real is None, "console_ui_core is not built")
class TestRealExtension(unittest.TestCase):
    def test_abi_matches(self):
        self.assertEqual(_real.CORE_ABI, _accel.CORE_ABI)

    def test_has_version(self):
        self.assertIsInstance(_real.__version__, str)


if __name__ == "__main__":
    unittest.main()
