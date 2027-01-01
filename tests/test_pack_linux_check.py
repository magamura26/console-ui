"""The end-to-end check of the offline Linux archives
(tools/pack_linux_check.sh): archives of this commit pass, damaged ones fail.

Linux only, and only where unshare can make namespaces. No Rust is compiled:
the archive with binaries is tried when dist/linux-pack/wheels fits the commit.
The script runs in namespaces of its own, so nothing here can reach a conmux
server of the user.
"""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import pack_linux as pl  # noqa: E402

SCRIPT = REPO / "tools" / "pack_linux_check.sh"


def can_unshare():
    if not sys.platform.startswith("linux"):
        return False
    try:
        return subprocess.run(["unshare", "-rnpf", "--mount-proc", "true"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def change(archive, name, edit, sums=False):
    """A copy of *archive* called *name*; ``edit(files)`` changes its files.
    With *sums* SHA256SUMS is made again, as by a packager that errs."""
    with tarfile.open(archive) as tar:
        top = tar.getmembers()[0].name
        files = {m.name[len(top) + 1:]: tar.extractfile(m).read() for m in tar if m.isfile()}
    edit(files)
    if sums:
        del files["SHA256SUMS"]
        files["SHA256SUMS"] = "".join("%s  %s\n" % (hashlib.sha256(files[p]).hexdigest(), p)
                                      for p in sorted(files)).encode("ascii")
    out = archive.with_name(name + ".tar.gz")
    with tarfile.open(out, "w:gz") as tar:
        raw = pl.tar_bytes(top, files, 0)
        with tarfile.open(fileobj=io.BytesIO(raw)) as plain:
            for member in plain:
                tar.addfile(member, plain.extractfile(member) if member.isfile() else None)
    return out


@unittest.skipUnless(sys.platform.startswith("linux"), "the script is for Linux")
class BuildFolder(unittest.TestCase):
    def build(self, folder):
        """What build-from-source.sh says in *folder*, with no compiler in PATH."""
        (folder / "build-from-source.sh").write_bytes(
            (REPO / "tools" / "pack_linux" / "build-from-source.sh").read_bytes())
        tools = folder / "tools"
        tools.mkdir()
        for name in ("sh", "id", "ls", "awk", "find", "dirname", "sed"):
            (tools / name).symlink_to(shutil.which(name))
        done = subprocess.run(["sh", str(folder / "build-from-source.sh")], env={"PATH": str(tools)},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
        self.assertEqual(done.returncode, 1, done.stdout)
        return done.stdout

    def test_only_below_folders_that_others_cannot_change(self):
        with tempfile.TemporaryDirectory(dir=str(Path.home())) as tmp:
            for name, mode, wanted in (("own", 0o755, "rustc was not found"), ("open", 0o777, "other users"),
                                       ("sticky", 0o1777, "other users")):
                folder = Path(tmp) / name / "sub"
                folder.mkdir(parents=True)
                folder.parent.chmod(mode)
                self.assertIn(wanted, self.build(folder))


@unittest.skipUnless((REPO / ".git").exists(), "the packager reads a Git repository")
@unittest.skipUnless(can_unshare(), "needs Linux and unshare with user namespaces")
class Check(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.commit = pl.git_text("rev-parse", "HEAD")
        cls.templates = pl.read_templates(cls.commit, True)
        cls.both = cls.pack(["convu", "conmux"])

    @classmethod
    def pack(cls, modules, core=None):
        chosen, names = pl.resolve(modules)
        return pl.pack(cls.commit, chosen, names, cls.templates, cls.tmp, core)

    def check(self, *archives):
        """[(exit status, output)]; the archives are tried at the same time."""
        # it has to work in the home folder: cargo reads settings from the
        # folders above a build, and everybody can write in /tmp
        env = dict(os.environ, TMPDIR="/nonexistent")
        running = [subprocess.Popen(["sh", str(SCRIPT), str(a)], env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
                   for a in archives]
        return [(r.returncode, said) for r, said in [(r, r.communicate()[0]) for r in running]]

    def test_good(self):
        archives = [self.pack(["convu"]), self.pack(["conmux"]), self.both]
        backends = ["pure Python"] * 3
        try:
            core = pl.read_core(pl.WHEELS, pl.git_text("rev-parse", self.commit + ":rust"),
                                ["%d.%d" % sys.version_info[:2]], pl.resolve(["connav", "conmux"])[1])
        except pl.PackError as e:
            print("without Rust: %s" % e)
        else:
            archives.append(self.pack(["conmux", "connav"], core))
            backends.append("Rust core")
        for archive, backend, (code, said) in zip(archives, backends, self.check(*archives)):
            with self.subTest(archive=archive.name):
                self.assertEqual(code, 0, said)
                self.assertNotIn("FAIL", said)
                self.assertIn("after the install: " + backend, said)
                self.assertEqual("convu: opens" in said, "conmux-py" not in archive.name or archive == self.both)
                self.assertEqual("connav: lists" in said, "connav" in archive.name)
                self.assertEqual("conmux: new" in said, "conmux" in archive.name)
                self.assertIn("ok    uninstall.sh: the home folder is as before", said)

    def test_bad(self):
        def without(path):
            return lambda files: files.pop(path)

        def lazy_uninstaller(files):
            files["uninstall.sh"] = b"exit 0\n"

        def litter(files):
            files["lib/convu/__main__.py"] += b"\nopen(__import__('os').path.expanduser('~/litter'), 'w').close()\n"

        # a program that writes beside the folders it was given
        cases = [("removed", without("lib/console_ui/app.py"), False, "SHA256SUMS: status 1"),
                 ("resummed", without("lib/conmux/server.py"), True, "install.sh"),
                 ("lazy", lazy_uninstaller, True, "the home folder is not as before"),
                 ("litter", litter, True, "changed files|not as before")]
        archives = [change(self.both, name, edit, sums) for name, edit, sums, _ in cases]
        other = self.tmp / "other"
        other.mkdir()
        wrong = other / self.both.name
        wrong.write_bytes(self.both.read_bytes())
        (other / (wrong.name + ".sha256")).write_text("%s  %s\n" % ("0" * 64, wrong.name))
        archives.append(wrong)
        cases.append(("wrong hash", None, None, "sha256: status 1"))
        for (name, _, _, text), (code, said) in zip(cases, self.check(*archives)):
            with self.subTest(case=name):
                self.assertEqual(code, 1, said)
                self.assertRegex(said, "(?m)^FAIL  .*(%s)" % text)

    def test_the_script(self):
        text = SCRIPT.read_bytes()
        self.assertNotIn(b"\r", text)
        for script in (SCRIPT, REPO / pl.TEMPLATE_DIR / "build-from-source.sh"):
            self.assertEqual(subprocess.run(["sh", "-n", str(script)]).returncode, 0)
        self.assertEqual(self.check(self.tmp / "nothing.tar.gz")[0][0], 1)

    def test_no_tool_from_the_working_folder(self):
        folder = self.tmp / "planted"
        folder.mkdir()
        for name in ("rustc", "cargo", "cc", "python3", "tar", "unshare", "sha256sum", "dirname"):
            (folder / name).write_text("#!/bin/sh\necho %s >> '%s/ran'\n" % (name, self.tmp))
            (folder / name).chmod(0o755)
        for command in ([REPO / pl.TEMPLATE_DIR / "build-from-source.sh"], [SCRIPT, self.tmp / "nothing.tar.gz"]):
            done = subprocess.run(["/bin/sh"] + [str(c) for c in command], cwd=str(folder), timeout=60,
                                  env={"PATH": ".::/usr/bin:/bin", "HOME": str(self.tmp)},
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertEqual(done.returncode, 1, done.stdout)
        self.assertFalse((self.tmp / "ran").exists())


if __name__ == "__main__":
    unittest.main()
