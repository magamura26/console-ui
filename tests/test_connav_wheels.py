"""tools/connav_wheels.py: the helper program in ConNAV's wheels."""
import base64
import csv
import hashlib
import io
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import connav_wheels  # noqa: E402
import make_release  # noqa: E402


def make_wheel(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)


class Wheels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def build(self, program, tag, count=1):
        """Wheels with leftovers of both systems, and the helper put into them."""
        helper, wheels = self.tmp / ("helper-" + tag), self.tmp / "wheels"
        helper.mkdir()
        wheels.mkdir(exist_ok=True)
        make_wheel(helper / "console_ui-1-py3-none-x.whl",
                   {"connav_askpass-1.data/scripts/" + program: b"new program"})
        for i in range(count):
            make_wheel(wheels / ("connav-1-cp3%d-%s.whl" % (i, tag)), {
                "connav/__init__.py": b"x = 1\n", "connav/_core.%d.so" % i: b"engine",
                "connav/_askpass": b"old", "connav/_askpass.exe": b"old",
                "connav-1.dist-info/RECORD": "connav/__init__.py,sha256=abc,6\nconnav/_askpass,sha256=x,3\n"
                                             "connav/_askpass.exe,sha256=x,3\nconnav-1.dist-info/RECORD,,\n"})
        with redirect_stdout(io.StringIO()):
            connav_wheels.main(helper, wheels, tag)
        return sorted(wheels.glob("*%s*" % tag))

    def test_the_new_helper_and_no_other(self):
        for program, tag, name in (("connav-askpass", "manylinux", "connav/_askpass"),
                                   ("connav-askpass.exe", "win_amd64", "connav/_askpass.exe")):
            with self.subTest(tag=tag), zipfile.ZipFile(self.build(program, tag)[0]) as z:
                self.assertEqual([n for n in z.namelist() if "_askpass" in n], [name])
                self.assertEqual(z.read(name), b"new program")
                self.assertEqual(z.getinfo(name).external_attr >> 16, 0o100755)
                self.assertEqual(z.read("connav/__init__.py"), b"x = 1\n")
                rows = {r[0]: r[1:] for r in csv.reader(z.read("connav-1.dist-info/RECORD").decode().splitlines())}
                digest = base64.urlsafe_b64encode(hashlib.sha256(b"new program").digest()).rstrip(b"=").decode()
                self.assertEqual(rows, {name: ["sha256=" + digest, "11"], "connav/__init__.py": ["sha256=abc", "6"],
                                        "connav-1.dist-info/RECORD": ["", ""]})

    def test_the_helper_of_another_system(self):
        with self.assertRaisesRegex(SystemExit, "is not for manylinux"):
            self.build("connav-askpass.exe", "manylinux")

    def test_release(self):
        """The release folder has the helper, and refuses wheels without it."""
        wheels = self.build("connav-askpass", "manylinux", 2)
        with mock.patch.multiple(make_release, CONNAV_WHEELS=wheels[0].parent, PYTHONS=["3.0", "3.1"]):
            self.assertEqual(make_release.connav_files("manylinux")["apps/connav/_askpass"], b"new program")
            make_wheel(wheels[1], {"connav/_core.1.so": b"engine"})
            with self.assertRaisesRegex(SystemExit, "expected connav/_askpass in"):
                make_release.connav_files("manylinux")


if __name__ == "__main__":
    unittest.main()
