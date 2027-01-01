"""tools/rust_licenses.py: the licence list of the Rust modules and the counts
the READMEs state."""
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
if not (REPO / "tools" / "rust_licenses.py").is_file():
    raise unittest.SkipTest("the release tools are not here")
sys.path.insert(0, str(REPO / "tools"))
import rust_licenses as rl  # noqa: E402


def has_crates():
    """cargo is there and the registry holds the crates of both platforms."""
    try:
        for _, target in rl.PLATFORMS:
            for module in rl.MODULES:
                rl.crates(module, target)
    except rl.LicenceError as e:
        return "not on the list" in str(e)      # that is a failure, not a skip
    return True


class Rules(unittest.TestCase):
    def test_allowed(self):
        for text in ("MIT", "MIT OR Apache-2.0", "MIT/Apache-2.0", "(MIT OR Apache-2.0) AND Unicode-3.0",
                     "Apache-2.0 WITH LLVM-exception", "GPL-3.0-only OR MIT", "Apache-2.0 AND ISC"):
            self.assertTrue(rl.allowed(text), text)
        for text in ("GPL-3.0-only", "MIT AND GPL-2.0-only", "Apache-2.0 WITH Other", "", None, "(MIT"):
            self.assertFalse(rl.allowed(text), text)

    def test_target_of(self):
        self.assertEqual(rl.target_of("a-1-cp39-cp39-win_amd64.whl"), rl.WINDOWS)
        self.assertEqual(rl.target_of("a-1-cp39-cp39-manylinux_2_28_x86_64.whl"), rl.LINUX)
        with self.assertRaises(rl.LicenceError):
            rl.target_of("a-1-py3-none-any.whl")

    def test_add_notice(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder, "a-1-cp39-cp39-win_amd64.whl")
            with zipfile.ZipFile(wheel, "w") as z:
                z.writestr("a-1.dist-info/METADATA", "Name: a\nLicense-File: COPYING\n\ntext\n")
                z.writestr("a-1.dist-info/RECORD", "a-1.dist-info/METADATA,sha256=x,1\n")
            rl.add_notice(wheel, b"one")
            rl.add_notice(wheel, b"two")
            with zipfile.ZipFile(wheel) as z:
                self.assertEqual(z.read("a-1.dist-info/licenses/THIRD-PARTY.txt"), b"two")
                self.assertEqual(z.read("a-1.dist-info/METADATA"),
                                 b"Name: a\nLicense-File: COPYING\nLicense-File: THIRD-PARTY.txt\n\ntext\n")
                record = z.read("a-1.dist-info/RECORD").decode()
                self.assertEqual(sorted(line.split(",")[0] for line in record.splitlines()),
                                 ["a-1.dist-info/METADATA", "a-1.dist-info/licenses/THIRD-PARTY.txt"])

    def test_wheels_with_and_without_a_tag(self):
        # no tag: a pattern with ** in a name is an error before Python 3.13
        names = ["connav-1-cp39-cp39-manylinux_2_28_x86_64.whl", "connav-1-cp39-cp39-win_amd64.whl"]
        with tempfile.TemporaryDirectory() as folder:
            for name in names + ["console_ui_core-1-cp39-cp39-win_amd64.whl"]:
                Path(folder, name).touch()
            for tag, wanted in (("", names), ("win_amd64", names[1:])):
                done = []
                with mock.patch.object(rl, "notice", lambda module, target: (b"text", [])), \
                        mock.patch.object(rl, "add_notice", lambda wheel, data: done.append(wheel.name)), \
                        mock.patch("builtins.print"):
                    rl.into_wheels(folder, "connav", tag)
                self.assertEqual(done, wanted)
            with self.assertRaises(rl.LicenceError):
                rl.into_wheels(folder, "connav", "macosx")

    def test_a_held_file_is_tried_again(self):
        calls = []

        def held(new, old):
            calls.append((new, old))
            if len(calls) < 3:
                raise PermissionError(13, "held")

        with mock.patch.object(rl.os, "replace", held), mock.patch.object(rl.time, "sleep", lambda s: None):
            rl.replace("a.new", "a")
            self.assertEqual(calls, [("a.new", "a")] * 3)
            del calls[:]
            with self.assertRaises(PermissionError):
                rl.replace("a.new", "a", tries=2)
            self.assertEqual(len(calls), 2)


@unittest.skipUnless(has_crates() and shutil.which("git"), "no cargo, or its registry lacks crates")
class TheRepository(unittest.TestCase):
    def test_readmes_state_what_the_lock_file_gives(self):
        self.assertEqual(rl.stale(), [], "run: python tools/rust_licenses.py --write")

    def test_a_wrong_count_is_found(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in rl.DOCS:
                Path(folder, name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / name, Path(folder, name))
            page = Path(folder, "README.md")
            text = page.read_text(encoding="utf-8")
            page.write_text(text.replace(" on Linux, ", "9 on Linux, ", 1), encoding="utf-8")
            self.assertEqual(rl.stale(folder), ["README.md"])

    def test_notice_names_the_crates(self):
        text, bare = rl.notice("connav", rl.LINUX)
        for name in ("suppaftp", "lazy-regex-proc_macros"):
            self.assertIn(name.encode(), text)
            self.assertTrue([b for b in bare if b.startswith(name + " ")])


if __name__ == "__main__":
    unittest.main()
