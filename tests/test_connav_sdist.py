"""tools/connav_sdist.py and tools/connav_backend.py: ConNAV's source archive."""
import importlib
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import connav_sdist  # noqa: E402


@unittest.skipUnless((REPO / ".git").exists(), "the sources are the tracked files of a Git repository")
class Stage(unittest.TestCase):
    def test_a_layout_maturin_can_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            connav_sdist.stage(stage)
            files = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()}
            text = (stage / "pyproject.toml").read_text(encoding="utf-8")
        for name in ("pyproject.toml", "README.md", "COPYING", "COPYING.LESSER", "connav/__init__.py",
                     "connav/app.py", "rust/Cargo.toml", "rust/connav-py/Cargo.toml",
                     "askpass/Cargo.toml", "askpass/main.rs",
                     "build_backend/connav_backend.py", "build_backend/connav_wheels.py"):
            self.assertIn(name, files)
        self.assertEqual([f for f in files if f.startswith(("connav/tests/", "connav/_askpass",
                                                            "connav/_core", "connav/pyproject"))], [])
        self.assertIn('build-backend = "connav_backend"', text)
        self.assertIn('backend-path = ["build_backend"]', text)
        self.assertIn('python-source = "."', text)
        self.assertNotIn("../", text)


class Backend(unittest.TestCase):
    def test_the_wheel_of_a_source_install_has_the_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            def build_wheel(directory, config_settings=None, metadata_directory=None):
                with zipfile.ZipFile(Path(directory) / "connav-1-x.whl", "w") as z:
                    z.writestr("connav-1.dist-info/RECORD", "connav-1.dist-info/RECORD,,\n")
                return "connav-1-x.whl"

            fake = types.ModuleType("maturin")
            fake.build_wheel = build_wheel
            for hook in ("build_sdist", "get_requires_for_build_sdist", "get_requires_for_build_wheel",
                         "prepare_metadata_for_build_wheel"):
                setattr(fake, hook, None)
            program = tmp / "program"
            program.write_bytes(b"helper")
            with mock.patch.dict(sys.modules, {"maturin": fake}):
                sys.modules.pop("connav_backend", None)
                backend = importlib.import_module("connav_backend")
                with mock.patch.object(backend, "helper", lambda target: str(program)):
                    name = backend.build_wheel(str(tmp))
            inside = [n for n in zipfile.ZipFile(tmp / name).namelist() if "_askpass" in n]
            with zipfile.ZipFile(tmp / name) as z:
                self.assertEqual(z.read(inside[0]), b"helper")


if __name__ == "__main__":
    unittest.main()
