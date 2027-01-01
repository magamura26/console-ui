"""The packager of the offline Linux archives (tools/pack_linux.py).

Runs on every platform. The content comes from the commit HEAD; the installer
files are stand-ins, and the wheels are made up, so nothing is compiled.
"""
import contextlib
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import pack_linux as pl  # noqa: E402

TREE = "a" * 40
TEMPLATES = {name: b"#!/bin/sh\n" for name in pl.TEMPLATES}
CRATES = [
    {"name": "memchr", "version": "2.0.0", "license": "Unlicense OR MIT", "linked": True,
     "purl": "pkg:cargo/memchr@2.0.0", "sha256": "0" * 64, "texts": ["text one"]},
    {"name": "syn", "version": "3.0.0", "license": "MIT", "linked": False,
     "purl": "pkg:cargo/syn@3.0.0", "sha256": None, "texts": ["text one", "text two"]},
]


def make_elf(needed=("libc.so.6",), versions=("GLIBC_2.2.5", "GLIBC_2.28"), machine=62, extra=b""):
    """The smallest shared library with a dynamic segment: one loaded
    segment, the needed libraries and the symbol versions of the first."""
    strings = bytearray(b"\0")

    def text(value):
        strings.extend(value.encode("ascii") + b"\0")
        return len(strings) - len(value) - 1

    libs = [text(n) for n in needed]
    names = [text(v) for v in versions]
    head, dynamic_at = 64 + 2 * 56, 64 + 2 * 56
    tags = 5 + len(libs)
    verneed_at = head + tags * 16
    verneed = struct.pack("<HHIII", 1, len(names), libs[0] if libs else 0, 16, 0)
    for i, name in enumerate(names):
        verneed += struct.pack("<IHHII", 0, 0, 2, name, 16 if i + 1 < len(names) else 0)
    strings_at = verneed_at + len(verneed)
    base = 0x1000  # addresses differ from offsets, as in a real library
    entries = [(1, n) for n in libs] + [
        (5, base + strings_at), (10, len(strings)), (0x6FFFFFFE, base + verneed_at), (0x6FFFFFFF, 1), (0, 0)]
    size = strings_at + len(strings)
    data = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    data += struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0)
    data += struct.pack("<IIQQQQQQ", 1, 5, 0, base, base, size, size, 0x1000)
    data += struct.pack("<IIQQQQQQ", 2, 6, dynamic_at, base + dynamic_at, base + dynamic_at, tags * 16, tags * 16, 8)
    data += b"".join(struct.pack("<QQ", *e) for e in entries) + verneed + bytes(strings)
    return data + extra


def make_wheels(folder, tree=TREE, pythons=pl.PYTHONS, elf=make_elf, connav=False):
    wheels, crates = {}, {"console_ui": CRATES}
    if connav:
        crates["connav"] = [dict(CRATES[1], linked=True),
                            dict(CRATES[0], name="adler2", version="2", texts=["by someone@gmail.com"])]
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as z:
            z.writestr("connav_askpass-1.data/scripts/connav-askpass", elf(extra=b"program"))
        wheels["connav-askpass/connav_askpass-1-py3-none-manylinux_2_28_x86_64.whl"] = raw.getvalue()
    for version in pythons:
        tag = "cp" + version.replace(".", "")
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as z:
            z.writestr("console_ui_core/__init__.py", "from .console_ui_core import *\n")
            z.writestr("console_ui_core/console_ui_core.cpython-%s-x86_64-linux-gnu.so" % tag[2:],
                       elf(extra=tag.encode("ascii")))
            z.writestr("console_ui_core-1.dist-info/sboms/x.json", "/home/someone/build")
        wheels["conui-py/console_ui_core-1-%s-%s-manylinux_2_28_x86_64.whl" % (tag, tag)] = raw.getvalue()
        if connav:
            raw = io.BytesIO()
            with zipfile.ZipFile(raw, "w") as z:
                z.writestr("_core/__init__.py", "from ._core import *\n")
                z.writestr("_core/_core.cpython-%s-x86_64-linux-gnu.so" % tag[2:],
                           elf(extra=b"engine" + tag.encode("ascii")))
            wheels["connav-py/connav_py-1-%s-%s-manylinux_2_28_x86_64.whl" % (tag, tag)] = raw.getvalue()
    pl.write_build(Path(folder), tree, {"rustc": "rustc 1", "maturin": "maturin 1", "zig": "1"}, wheels, crates)


def quiet(function, *args, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return function(*args, **kw)


class Choice(unittest.TestCase):
    def test_dependencies_are_added(self):
        self.assertEqual(pl.resolve(["conmux", "convu"]), (["convu", "conmux"], ["console_ui", "convu", "conmux"]))
        self.assertEqual(pl.resolve(["console_ui"]), (["console_ui"], ["console_ui"]))
        self.assertEqual(pl.resolve(["connav"]), (["connav"], ["console_ui", "convu", "connav"]))

    def test_unknown_module(self):
        with self.assertRaisesRegex(pl.PackError, "unknown module 'convue'; there are: console_ui, convu"):
            pl.resolve(["convue"])
        with self.assertRaisesRegex(pl.PackError, "no module chosen"):
            pl.resolve([""])

    def test_connav(self):
        with self.assertRaisesRegex(pl.PackError, "connav has no pure Python version"):
            pl.check_choice(["connav"], False)
        pl.check_choice(["connav"], True)
        self.assertIn("conmux is not in this archive", pl.notes(["connav"])[0])
        self.assertEqual(pl.notes(["conmux", "connav"]), [])

    def test_python_versions(self):
        self.assertEqual(pl.parse_pythons("3.12, 3.9"), ["3.9", "3.12"])
        for bad in ("3.8", "3", "3.9,4.0"):
            with self.assertRaisesRegex(pl.PackError, "unknown Python version .*3.9, 3.10"):
                pl.parse_pythons(bad)

    def test_command_line_refusal(self):
        for args, text in ((["--modules", "connav", "--rust", "no"], "connav has no pure Python version"),
                           (["--modules", "nope", "--rust", "no"], "unknown module"),
                           (["--modules", "convu", "--rust", "yes", "--pythons", "2.7"], "unknown Python version")):
            done = subprocess.run([sys.executable, str(REPO / "tools" / "pack_linux.py"), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(done.returncode, 1)
            self.assertIn(text, done.stderr.decode())
            self.assertNotIn("Traceback", done.stderr.decode())


class Elf(unittest.TestCase):
    def test_good(self):
        self.assertEqual(pl.check_binary(make_elf()), ("2.28", ["libc.so.6"]))
        # 2.9 is older than 2.28: the numbers count, not the text
        self.assertEqual(pl.check_binary(make_elf(versions=("GLIBC_2.9", "GCC_3.0")))[0], "2.9")

    def test_refused(self):
        for elf, text in ((make_elf(versions=("GLIBC_2.17", "GLIBC_2.34")), "needs glibc 2.34, the target has 2.28"),
                          (make_elf(versions=("GLIBC_PRIVATE",)), "private symbol version"),
                          (make_elf(machine=183), "not built for x86_64"),
                          (make_elf(needed=("libc.so.6", "libssl.so.3")), "needs libssl.so.3"),
                          (make_elf()[:250], "damaged"),
                          (b"MZ" + b"\0" * 100, "not a 64-bit")):
            with self.assertRaisesRegex(pl.PackError, text):
                pl.check_binary(elf)


class Wheels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_only_the_chosen_versions(self):
        make_wheels(self.folder)
        core = pl.read_core(self.folder, TREE, ["3.9", "3.12"])
        self.assertEqual(sorted(core.files), [
            "lib/console_ui_core/__init__.py",
            "lib/console_ui_core/console_ui_core.cpython-312-x86_64-linux-gnu.so",
            "lib/console_ui_core/console_ui_core.cpython-39-x86_64-linux-gnu.so"])
        self.assertEqual([b["python"] for b in core.binaries], ["3.9", "3.12"])

    def test_connav(self):
        names = ["console_ui", "convu", "connav"]
        make_wheels(self.folder)
        with self.assertRaisesRegex(pl.PackError, "no wheel of connav-py for Python 3.9; build again"):
            pl.read_core(self.folder, TREE, ["3.9"], names)
        make_wheels(self.folder, connav=True)
        core = pl.read_core(self.folder, TREE, ["3.9"], names)
        # the engine is a file of the package connav, without a package of its own
        self.assertEqual(sorted(core.files), [
            "lib/connav/_askpass", "lib/connav/_core.cpython-39-x86_64-linux-gnu.so",
            "lib/console_ui_core/__init__.py", "lib/console_ui_core/console_ui_core.cpython-39-x86_64-linux-gnu.so"])
        self.assertEqual([b["python"] for b in core.binaries], ["3.9", "3.9", None])
        # used while building one library, linked into the other
        self.assertEqual({c["name"]: c["linked"] for c in core.crates}, {"memchr": True, "syn": True, "adler2": True})
        core = pl.read_core(self.folder, TREE, ["3.9"])
        self.assertFalse([p for p in core.files if "connav" in p])
        self.assertEqual({c["name"]: c["linked"] for c in core.crates}, {"memchr": True, "syn": False})

    def test_another_tree(self):
        make_wheels(self.folder, tree="b" * 40)
        with self.assertRaisesRegex(pl.PackError, "built from another version of rust/"):
            pl.read_core(self.folder, TREE, ["3.9"])

    def test_changed_or_missing(self):
        with self.assertRaisesRegex(pl.PackError, "no finished build"):
            pl.read_core(self.folder, TREE, ["3.9"])
        make_wheels(self.folder, pythons=["3.9"])
        with self.assertRaisesRegex(pl.PackError, "no wheel of conui-py for Python 3.12"):
            pl.read_core(self.folder, TREE, ["3.12"])
        wheel = next(self.folder.glob("*/*.whl"))
        wheel.write_bytes(wheel.read_bytes() + b"x")
        with self.assertRaisesRegex(pl.PackError, "not the one that was built"):
            pl.read_core(self.folder, TREE, ["3.9"])

    def test_newer_glibc(self):
        make_wheels(self.folder, elf=lambda extra: make_elf(versions=("GLIBC_2.34",), extra=extra))
        with self.assertRaisesRegex(pl.PackError, "cpython-39-x86_64-linux-gnu.so: needs glibc 2.34"):
            pl.read_core(self.folder, TREE, ["3.9"])

    def test_crates(self):
        """Linked crates and build tools are told apart; no licence text is an error."""
        packages, nodes = [], []
        for name, kind, deps in (("ours", "cdylib", [("used", None), ("macro", None), ("script", "build"),
                                                     ("tested", "dev")]),
                                 ("used", "lib", []), ("macro", "proc-macro", [("parser", None)]),
                                 ("parser", "lib", []), ("script", "lib", []), ("tested", "lib", [])):
            crate = self.folder / name
            crate.mkdir()
            (crate / "LICENSE-MIT").write_bytes(b"terms\r\n")
            packages.append({"id": name, "name": name, "version": "1.0", "license": "MIT/Apache-2.0",
                             "source": None if name == "ours" else "registry",
                             "manifest_path": str(crate / "Cargo.toml"), "targets": [{"kind": [kind]}]})
            nodes.append({"id": name, "deps": [{"pkg": d, "dep_kinds": [{"kind": k}]} for d, k in deps]})
        metadata = {"packages": packages, "resolve": {"nodes": nodes}}
        lock = '[[package]]\nname = "used"\nversion = "1.0"\nsource = "registry"\nchecksum = "abc"\n'
        crates = pl.collect_crates(metadata, "ours", lock)
        self.assertEqual({c["name"]: c["linked"] for c in crates},
                         {"used": True, "macro": False, "parser": False, "script": False})
        used = [c for c in crates if c["name"] == "used"][0]
        self.assertEqual((used["license"], used["sha256"], used["texts"]), ("MIT OR Apache-2.0", "abc", ["terms"]))
        (self.folder / "used" / "LICENSE-MIT").unlink()
        with mock.patch.object(pl, "standard_texts", lambda expression: ["standard"]):
            crates = pl.collect_crates(metadata, "ours", lock)
        self.assertEqual([c["texts"] for c in crates if c["name"] == "used"], [["standard"]])
        with mock.patch.object(pl, "standard_texts", lambda expression: []), \
                self.assertRaisesRegex(pl.PackError, "crate used 1.0 has no licence text"):
            pl.collect_crates(metadata, "ours", lock)


@unittest.skipUnless((REPO / ".git").exists(), "the packager reads a Git repository")
class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.commit = pl.git_text("rev-parse", "HEAD")
        make_wheels(cls.tmp)
        cls.core = pl.read_core(cls.tmp, TREE, ["3.9", "3.12"])
        cls.py = cls.make("py", None)
        cls.rust = cls.make("rust", cls.core)

    @classmethod
    def make(cls, folder, core, modules=("convu", "conmux")):
        chosen, names = pl.resolve(modules)
        return quiet(pl.pack, cls.commit, chosen, names, TEMPLATES, cls.tmp / folder, core)

    def read(self, archive):
        """{path below the top folder: bytes}"""
        with tarfile.open(archive) as tar:
            return {m.name.split("/", 1)[1]: tar.extractfile(m).read() for m in tar if m.isfile()}

    def test_names(self):
        release = pl.describe(self.commit, ["console_ui"])[2]
        self.assertRegex(release, r"^\d+\.\d+\.\d+-%s$" % self.commit[:7])
        self.assertEqual(self.py.name, "conui-%s-convu-conmux-py.tar.gz" % release)
        self.assertEqual(self.rust.name, "conui-%s-convu-conmux-rust-linux-x86_64.tar.gz" % release)
        self.assertIn("-console_ui-py.", self.make("alone", None, ["console_ui"]).name)

    def test_same_bytes_twice(self):
        for first, core in ((self.py, None), (self.rust, self.core)):
            again = self.make("again", core)
            self.assertEqual(first.read_bytes(), again.read_bytes())
            self.assertEqual((first.parent / (first.name + ".sha256")).read_bytes(),
                             ("%s  %s\n" % (hashlib.sha256(first.read_bytes()).hexdigest(), first.name)).encode())

    def test_entries(self):
        when = int(pl.git_text("show", "-s", "--format=%ct", self.commit))
        for archive in (self.py, self.rust):
            top = archive.name[:-len(".tar.gz")]
            with tarfile.open(archive) as tar:
                members = tar.getmembers()
            self.assertEqual([m.name for m in members], sorted(m.name for m in members))
            for m in members:
                self.assertTrue(m.isfile() or m.isdir(), m.name)
                self.assertEqual(m.name.split("/")[0], top)
                self.assertNotIn("..", m.name.split("/"))
                self.assertEqual((m.uid, m.gid, m.uname, m.gname, m.mtime), (0, 0, "", "", when))
                self.assertEqual(m.mode, 0o755 if m.isdir() or m.name.endswith(".sh") else 0o644, m.name)

    def test_text_and_private_data(self):
        for archive in (self.py, self.rust):
            for path, data in self.read(archive).items():
                if path.endswith(".so"):
                    self.assertNotIn(b"/home/", data)
                    continue
                if not path.endswith(".png"):
                    self.assertNotIn(b"\r", data, path)
                # "/home/u" is the made-up path in the examples of conmux;
                # "arrow/home/end" in a comment names keys
                rest = re.sub(rb'/home/u(?=[/"])|(?<=\w)/home/(?=end)', b"", data)
                for private in (b"/home/", b"C:\\Users", b"@gmail"):
                    self.assertNotIn(private, rest, path)
                self.assertNotEqual(path.split("/")[-1], "pyproject.toml")

    def test_leak_is_refused(self):
        for data in (b"see /home/someone/x", b"/home/username/", b"C:\\Users\\someone", b"C:\\\\Users\\\\xy",
                     b"x@gmail.com", b"\x7fELF..x/home/u/"):
            with self.assertRaisesRegex(pl.PackError, "a.txt holds a private path"):
                pl.check_leaks({"a.txt": data})
        pl.check_leaks({"a.txt": b'"/home/u/log", "/home/me", arrow/home/end, "C:\\\\Users", C:\\Users\\x\\y'})

    def test_no_binary_without_rust(self):
        files = self.read(self.py)
        self.assertEqual([p for p, data in files.items() if data[:4] == b"\x7fELF" or p.endswith(".so")], [])
        self.assertFalse([p for p in files if "console_ui_core" in p or p == "THIRD-PARTY.txt"])

    def test_library_is_complete(self):
        tracked = pl.git_text("ls-tree", "-r", "--name-only", self.commit, "console_ui/").split("\n")
        files = self.read(self.py)
        self.assertGreater(len(tracked), 100)
        self.assertEqual([p for p in tracked if "lib/" + p not in files], [])
        self.assertTrue([p for p in tracked if p.endswith(".json")])

    def test_layout(self):
        files = self.read(self.rust)
        for path in ("install.sh", "uninstall.sh", "run.sh", "run.py", "COPYING", "COPYING.LESSER",
                     "lib/convu/__main__.py", "lib/convu/core/__init__.py", "lib/conmux/server.py",
                     "lib/console_ui_core/__init__.py", "docs/convu/README.md", "docs/conmux/README.md",
                     "docs/conmux/docs/security.md"):
            self.assertIn(path, files)
        for path in files:
            self.assertFalse({"tests", "bench", "build", "plans", "__pycache__"} & set(path.split("/")), path)
        self.assertNotIn("lib/convu/README.md", files)
        alone = self.read(self.make("alone", None, ["console_ui"]))
        self.assertEqual({p.split("/")[1] for p in alone if p.startswith("lib/")}, {"console_ui"})

    def test_package_and_sums(self):
        files = self.read(self.rust)
        lines = dict(line.split("=", 1) for line in files["PACKAGE"].decode("ascii").splitlines())
        self.assertEqual(lines, {"release": self.rust.name.split("-convu")[0][len("conui-"):],
                                 "modules": "console_ui convu conmux", "rust": "yes", "pythons": "3.9 3.12",
                                 "glibc": "2.28", "machine": "x86_64"})
        lines = dict(line.split("=", 1) for line in self.read(self.py)["PACKAGE"].decode("ascii").splitlines())
        self.assertEqual([lines[k] for k in ("rust", "pythons", "glibc", "machine")], ["no", "", "", ""])
        sums = dict(reversed(line.split("  ", 1)) for line in files["SHA256SUMS"].decode("ascii").splitlines())
        self.assertEqual(sums, {p: hashlib.sha256(d).hexdigest() for p, d in files.items() if p != "SHA256SUMS"})

    def test_review_files(self):
        files = self.read(self.rust)
        manifest = json.loads(files["MANIFEST.json"].decode("ascii"))
        self.assertEqual(manifest["commit"], self.commit)
        self.assertEqual([m["name"] for m in manifest["modules"]], ["console_ui", "convu", "conmux"])
        for binary in manifest["binaries"]:
            self.assertEqual(binary["sha256"], hashlib.sha256(files[binary["path"]]).hexdigest())
            self.assertEqual((binary["glibc"], binary["needed"]), ("2.28", ["libc.so.6"]))
        listed = json.loads(files["COMPONENTS.json"].decode("ascii"))
        self.assertEqual((listed["bomFormat"], listed["specVersion"]), ("CycloneDX", "1.5"))
        scopes = {c["name"]: c.get("scope") for c in listed["components"]}
        self.assertEqual(scopes, {"console_ui": None, "convu": None, "conmux": None, "console_ui_core": None,
                                  "memchr": "required", "syn": "excluded"})
        third = files["THIRD-PARTY.txt"].decode("utf-8")
        self.assertEqual((third.count("text one"), third.count("text two")), (1, 1))
        pure = self.read(self.py)
        self.assertEqual(json.loads(pure["MANIFEST.json"].decode("ascii"))["binaries"], [])
        self.assertEqual(len(json.loads(pure["COMPONENTS.json"].decode("ascii"))["components"]), 3)

    @unittest.skipUnless((REPO / "rust" / "connav-core").is_dir(), "connav is not in this repository")
    def test_connav(self):
        folder = self.tmp / "with-connav"
        make_wheels(folder, connav=True)
        chosen, names = pl.resolve(["connav", "conmux"])
        core = pl.read_core(folder, TREE, ["3.9", "3.12"], names)
        archive = quiet(pl.pack, self.commit, chosen, names, TEMPLATES, folder, core)
        files = self.read(archive)
        for path in ("lib/connav/__main__.py", "lib/connav/en.json", "lib/connav/_askpass",
                     "lib/connav/_core.cpython-39-x86_64-linux-gnu.so", "lib/convu/embed.py", "docs/connav/README.md"):
            self.assertIn(path, files)
        self.assertFalse([p for p in files if p.startswith("lib/connav/tests/")])
        with tarfile.open(archive) as tar:
            modes = {m.name.split("/", 1)[-1]: m.mode for m in tar}
        self.assertEqual((modes["lib/connav/_askpass"], modes["lib/connav/app.py"]), (0o755, 0o644))
        self.assertIn(b"\npythons=3.9 3.12\n", files["PACKAGE"])
        listed = {c["name"] for c in json.loads(files["COMPONENTS.json"].decode("ascii"))["components"]}
        self.assertLessEqual({"connav", "connav-py", "connav-askpass", "adler2"}, listed)
        # the address of an author stays in the licence text
        self.assertIn(b"by someone@gmail.com", files["THIRD-PARTY.txt"])

    def test_the_number_of_both_sides(self):
        names = pl.resolve(["connav"])[1] if (REPO / "rust" / "connav-core").is_dir() else ["console_ui"]
        pl.check_abi(self.commit, names)
        real = pl.committed

        def other(commit, *paths):
            files = real(commit, *paths)
            files[paths[0]] = b"CORE_ABI = 99999\nENGINE_ABI = 99999\n"
            return files

        for name in (n for n in names if pl.MODULES[n].abi):
            with mock.patch.object(pl, "committed", other), \
                    self.assertRaisesRegex(pl.PackError, "_ABI differs between .*py and rust/"):
                pl.check_abi(self.commit, [name])

    def test_content_is_the_commit(self):
        """An edit in the working tree does not reach the archive."""
        data = pl.git("show", self.commit + ":console_ui/widgets_shell.py")
        self.assertEqual(self.read(self.py)["lib/console_ui/widgets_shell.py"], data)

    def test_templates(self):
        first = pl.git_text("rev-list", "--max-parents=0", "HEAD").split("\n")[0]  # has no installer
        with self.assertRaisesRegex(pl.PackError, "does not hold install.sh"):
            pl.read_templates(first)
        folder = self.tmp / "tree"
        (folder / pl.TEMPLATE_DIR).mkdir(parents=True)
        real_git = pl.git
        with mock.patch.object(pl, "FOLDER", folder), \
                mock.patch.object(pl, "git", lambda *a: real_git(*a) if a[0] != "ls-tree" else b""):
            with self.assertRaisesRegex(pl.PackError, "install.sh does not exist"):
                pl.read_templates(first, allow_uncommitted=True)
            for name in pl.TEMPLATES:
                (folder / pl.TEMPLATE_DIR / name).write_bytes(b"a\r\nb\n")
            files = quiet(pl.read_templates, first, allow_uncommitted=True)
        self.assertEqual(files, {name: b"a\nb\n" for name in pl.TEMPLATES})


MANIFEST = """[workspace]
members = ["one", "two", "three"]

[profile.release]
lto = "fat"
"""


def make_lock(*crates):
    return "version = 4\n" + "".join(
        '\n[[package]]\nname = "%s"\nversion = "%s"\n%s' % (
            name, version, 'source = "registry"\nchecksum = "%s"\ndependencies = [\n "x",\n]\n' % checksum
            if checksum else "") for name, version, checksum in crates)


def make_vendored(lock=make_lock(("ours", "1.0", None), ("used", "2.0", "abc"))):
    """What vendor() gets from Linux: one crate, whose author's address stays."""
    text = b"by someone@gmail.com, built in /home/someone/x\n"
    listed = {"files": {"src/lib.rs": hashlib.sha256(text).hexdigest()}, "package": "abc"}
    return {"rust/Cargo.lock": lock.encode(), "rust/vendor/used/src/lib.rs": text,
            "rust/vendor/used/.cargo-checksum.json": json.dumps(listed).encode()}


class Vendored(unittest.TestCase):
    LOCK = {("ours", "1.0"): None, ("used", "2.0"): "abc", ("other", "3.0"): "def"}

    def test_workspace(self):
        self.assertEqual(pl.workspace(MANIFEST, ["one", "three"]),
                         MANIFEST.replace('"one", "two", "three"', '"one", "three"'))
        with self.assertRaisesRegex(pl.PackError, "has no member four"):
            pl.workspace(MANIFEST, ["one", "four"])
        with self.assertRaisesRegex(pl.PackError, "no list of members"):
            pl.workspace("[workspace]\n", ["one"])

    def test_lock(self):
        self.assertEqual(pl.locked(make_lock(("ours", "1.0", None), ("used", "2.0", "abc"))),
                         {("ours", "1.0"): None, ("used", "2.0"): "abc"})

    def test_crates_are_those_of_the_commit(self):
        pl.check_vendored(make_vendored(), self.LOCK)
        for lock in (make_lock(("used", "2.1", "abc")), make_lock(("used", "2.0", "abd"))):
            with self.assertRaisesRegex(pl.PackError, "used 2.. is not in the Cargo.lock of the commit"):
                pl.check_vendored(make_vendored(lock), self.LOCK)
        with self.assertRaisesRegex(pl.PackError, "does not hold the crates"):
            pl.check_vendored(make_vendored(make_lock(("used", "2.0", "abc"), ("other", "3.0", "def"))), self.LOCK)

    def test_changed_crate(self):
        source = "rust/vendor/used/src/lib.rs"
        for change in ({source: b"changed"}, {source: None}, {"rust/vendor/used/more.rs": b""}):
            files = dict(make_vendored(), **change)
            files = {p: d for p, d in files.items() if d is not None}
            with self.subTest(change=change), \
                    self.assertRaisesRegex(pl.PackError, "rust/vendor/used/.*.rs is not as its author published it"):
                pl.check_vendored(files, self.LOCK)

    def test_shipped_tools(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(pl, "WHEELS", Path(folder)):
            self.assertIsNone(pl.shipped_tools(TREE))
            make_wheels(folder, pythons=["3.9"])
            self.assertEqual(pl.shipped_tools(TREE)["rustc"], "rustc 1")
            self.assertIsNone(pl.shipped_tools("b" * 40))


@unittest.skipUnless((REPO / ".git").exists(), "the packager reads a Git repository")
class SourceArchive(unittest.TestCase):
    TOOLS = {"rustc": "rustc 1.2", "zig": "3"}
    read = Archive.read

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.commit = pl.git_text("rev-parse", "HEAD")
        cls.templates = {n: (REPO / pl.TEMPLATE_DIR / n).read_bytes().replace(b"\r\n", b"\n")
                         for n in pl.SOURCE_TEMPLATES}

    def make(self, folder, modules, tools=TOOLS):
        chosen, names = pl.resolve(modules)
        rust = dict(pl.rust_files(self.commit, names), **make_vendored())
        rust["rust/.cargo/config.toml"] = pl.CARGO_CONFIG
        return quiet(pl.pack_source, self.commit, chosen, names, self.templates, self.tmp / folder,
                     rust, "1.74", tools)

    def test_content(self):
        archive = self.make("one", ["convu", "conmux"])
        release = pl.describe(self.commit, ["console_ui"])[2]
        self.assertEqual(archive.name, "conui-%s-convu-conmux-source.tar.gz" % release)
        self.assertEqual(archive.read_bytes(), self.make("two", ["convu", "conmux"]).read_bytes())
        files = self.read(archive)
        for path in ("console_ui/__init__.py", "apps/convu/tests/test_document.py", "apps/conmux/conmux/server.py",
                     "apps/conmux/tests/support.py", "tools/conmux_docs.py", "tests/test_core_backend.py",
                     "rust/conui-core/src/lib.rs", "rust/conui-py/Cargo.toml", "rust/.cargo/config.toml",
                     "COPYING", "COPYING.LESSER", "build-from-source.sh"):
            self.assertIn(path, files)
        for path, data in files.items():
            self.assertNotIn(path.split("/")[-1], ("pyproject.toml", "AGENTS.md"))
            self.assertFalse(path.startswith(("rust/connav", "apps/connav", "tools/pack", "demo",
                                              "tests/test_demo", "tests/test_pack")), path)
            if not path.startswith("rust/vendor/"):
                self.assertIsNone(pl.LEAK.search(data), path)
        self.assertNotIn(b"connav", files["rust/Cargo.toml"])
        self.assertIn(b'members = ["conui-core", "conui-py"]', files["rust/Cargo.toml"])
        sums = dict(reversed(line.split("  ", 1)) for line in files["SHA256SUMS"].decode("utf-8").splitlines())
        self.assertEqual(sums, {p: hashlib.sha256(d).hexdigest() for p, d in files.items() if p != "SHA256SUMS"})
        self.assertEqual(files["PACKAGE"].decode("ascii"), "release=%s\nmodules=console_ui convu conmux\n"
                         "libraries=conui-py:console_ui_core:console_ui_core/console_ui_core\nhelpers=\n" % release)
        # a crate stays as its author published it
        self.assertEqual(files["rust/vendor/used/src/lib.rs"], make_vendored()["rust/vendor/used/src/lib.rs"])

    def test_chosen_modules_only(self):
        files = self.read(self.make("alone", ["convu"]))
        self.assertEqual({p.split("/")[1] for p in files if p.startswith("apps/")}, {"convu"})
        self.assertNotIn("tools/conmux_docs.py", files)

    def test_building(self):
        text = self.read(self.make("one", ["convu"]))["BUILDING.md"].decode("utf-8")
        self.assertIn("- rustc: rustc 1.2\n- zig: 3\n", text)
        self.assertIn("`rustc` 1.74 or newer", text)
        self.assertNotRegex(text, "@[A-Z_]+@")
        text = self.read(self.make("none", ["convu"], None))["BUILDING.md"].decode("utf-8")
        self.assertIn("no binaries of this release were built", text)
        with self.assertRaisesRegex(pl.PackError, "nothing to put in the place of @NEW@"):
            pl.fill("@OLD@ @NEW@", {"OLD": "x"})

    def test_private_data_is_refused(self):
        with mock.patch.dict(self.templates, {"build-from-source.sh": b"cd /home/someone/x\n"}):
            with self.assertRaisesRegex(pl.PackError, "build-from-source.sh holds a private path"):
                self.make("bad", ["convu"])

    @unittest.skipUnless((REPO / "rust" / "connav-core").is_dir(), "connav is not in this repository")
    def test_connav(self):
        files = self.read(self.make("connav", ["connav"]))
        self.assertIn(b'members = ["conui-core", "conui-py", "connav-core", "connav-py", "connav-askpass"]',
                      files["rust/Cargo.toml"])
        for path in ("rust/connav-core/src/lib.rs", "rust/connav-askpass/src/main.rs", "apps/connav/app.py",
                     "apps/connav/tests/test_engine.py", "apps/convu/embed.py"):
            self.assertIn(path, files)
        self.assertIn(b" connav-py:_core:apps/connav/_core\n"
                      b"helpers=connav-askpass:connav-askpass:apps/connav/_askpass\n", files["PACKAGE"])


def make_wheel(name, version, files, date=(2026, 1, 2, 3, 4, 6), extra=()):
    """A pl.Wheel, read from a real file."""
    info = "%s-%s.dist-info/" % (name, version)
    files = dict({name + "/" + p: d for p, d in files.items()}, **{
        info + "licenses/COPYING": b"licence", info + "licenses/COPYING.LESSER": b"lesser",
        info + "METADATA": b"Name: x\n\n# The page of " + name.encode("ascii"),
        info + "sboms/x.json": b"/home/someone/build"}, **dict(extra))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "%s-%s-py3-none-any.whl" % (name, version))
        with zipfile.ZipFile(path, "w") as z:
            for inside, data in files.items():
                entry = zipfile.ZipInfo(inside, date)
                entry.filename = inside     # ZipInfo makes "/" of "\\"
                z.writestr(entry, data)
        return pl.read_wheel(path)


class Published(unittest.TestCase):
    """--from pypi and --from testpypi, with made-up packages."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.packages = {
            "console_ui": ("1.2.0b1", {"__init__.py": b"x = 1\n", "_accel.py": b"CORE_ABI = 6\n"}),
            "convu": ("1.2.0b2", {"__init__.py": b"", "tests/test_x.py": b"", "help/a.md": b"help"}),
            "connav": ("0.1.0b1", {"__init__.py": b"", "core/engine.py": b"ENGINE_ABI = 12\n",
                                   "_askpass": make_elf(extra=b"program")}),
            "console_ui_core": ("1.2.0b1", {"__init__.py": b"from .console_ui_core import *\n"})}
        self.sdists = {"console_ui_core": {"conui-core/src/lib.rs": b"pub const CORE_ABI: u32 = 6;\n"},
                       "connav": {"rust/connav-core/src/lib.rs": b"pub const ENGINE_ABI: u32 = 12;\n"}}

    def download(self, index, names, pythons):
        found = {}
        for v in pythons:
            suffix = ".cpython-%s-x86_64-linux-gnu.so" % v.replace(".", "")
            engine = make_elf(extra=v.encode("ascii") + b"rustc version 1.90.0 (abc 2026-01-01)")
            more = {"connav": {"_core" + suffix: engine}, "console_ui_core": {"console_ui_core" + suffix: engine}}
            found[v] = {n: make_wheel(n, self.packages[n][0], dict(self.packages[n][1], **more.get(n, {})))
                        for n in names}
        return found

    def published(self, names, pythons=("3.9", "3.12"), rust=True):
        def on_linux(distro, task, files, *args):
            self.assertEqual(task, "read-crates")
            (self.tmp / "crates.json").write_bytes(pl.to_json(CRATES))
        with mock.patch.multiple(pl, download=self.download, on_linux=on_linux, OUT=self.tmp,
                                 read_sdist=lambda index, name, version: ("f" * 64, self.sdists[name])):
            return quiet(pl.published, "testpypi", list(names), list(pythons), rust)

    def test_archive(self):
        names = ["console_ui", "convu", "connav"]
        origin, core = self.published(names)
        archive = quiet(pl.pack, "c" * 40, ["connav"], names, TEMPLATES, self.tmp, core, origin)
        self.assertRegex(archive.name, r"^conui-1\.2\.0b1-testpypi-[0-9a-f]{7}-connav-rust-linux-x86_64\.tar\.gz$")
        with tarfile.open(archive) as tar:
            files = {m.name.split("/", 1)[1]: tar.extractfile(m).read() for m in tar if m.isfile()}
            modes = {m.name.split("/", 1)[1]: m.mode for m in tar if m.isfile()}
        self.assertEqual({p for p in files if p.startswith(("lib/", "docs/"))}, {
            "lib/console_ui/__init__.py", "lib/console_ui/_accel.py", "lib/convu/__init__.py", "lib/convu/help/a.md",
            "lib/connav/__init__.py", "lib/connav/core/engine.py", "lib/connav/_askpass",
            "lib/connav/_core.cpython-39-x86_64-linux-gnu.so", "lib/connav/_core.cpython-312-x86_64-linux-gnu.so",
            "lib/console_ui_core/__init__.py", "lib/console_ui_core/console_ui_core.cpython-39-x86_64-linux-gnu.so",
            "lib/console_ui_core/console_ui_core.cpython-312-x86_64-linux-gnu.so",
            "docs/convu/README.md", "docs/connav/README.md"})
        self.assertEqual(modes["lib/connav/_askpass"], 0o755)
        self.assertEqual((files["COPYING"], files["docs/convu/README.md"]), (b"licence", b"# The page of convu"))
        manifest = json.loads(files["MANIFEST.json"].decode("ascii"))
        self.assertEqual((manifest["index"], manifest["installer_commit"]), ("https://test.pypi.org", "c" * 40))
        self.assertNotIn("commit", manifest)
        self.assertEqual({p["name"] for p in manifest["packages"]}, set(self.packages))
        self.assertEqual([b["python"] for b in manifest["binaries"]], ["3.9", "3.9", "3.12", "3.12", None])
        self.assertEqual(manifest["build_tools"], {"rustc": "rustc 1.90.0 (abc 2026-01-01)"})
        self.assertIn(b"pythons=3.9 3.12\n", files["PACKAGE"])
        self.assertIn(b"text one", files["THIRD-PARTY.txt"])

    def test_the_name_says_which_versions(self):
        first = self.published(["console_ui", "convu"], rust=False)[0].release
        self.assertEqual(self.published(["console_ui", "convu"], rust=False)[0].release, first)
        self.packages["convu"] = ("1.2.0b3", self.packages["convu"][1])
        self.assertNotEqual(self.published(["console_ui", "convu"], rust=False)[0].release, first)

    def test_the_number_of_both_sides(self):
        self.sdists["connav"] = {"rust/connav-core/src/lib.rs": b"pub const ENGINE_ABI: u32 = 11;\n"}
        with self.assertRaisesRegex(pl.PackError, "ENGINE_ABI differs"):
            self.published(["console_ui", "convu", "connav"])

    def test_a_wheel_without_the_helper(self):
        del self.packages["connav"][1]["_askpass"]
        with self.assertRaisesRegex(pl.PackError, "does not hold the program connav-askpass"):
            self.published(["console_ui", "convu", "connav"])

    def ask_pip(self, index, wheels, code=0):
        """download() with a pip that brings *wheels*: {Python: [(name, version)]}"""
        commands = []

        class Pip:
            returncode = code

            def __init__(self, cmd, **_):
                commands.append(cmd)
                folder = Path(cmd[cmd.index("--dest") + 1])
                folder.mkdir()
                for name, version in wheels[folder.name]:
                    with zipfile.ZipFile(folder / ("%s-%s-py3-none-any.whl" % (name, version)), "w") as z:
                        z.writestr(name + "/__init__.py", "")

            def communicate(self):
                return b"No matching distribution", None

        with mock.patch.object(pl.subprocess, "Popen", Pip):
            return pl.download(index, ["console_ui"], list(wheels)), commands

    def test_download(self):
        found, commands = self.ask_pip("pypi", {"3.9": [("console_ui", "1.2.0")]})
        self.assertEqual(found["3.9"]["console_ui"].version, "1.2.0")
        self.assertNotIn("--pre", commands[0])
        self.assertIn("https://pypi.org/simple/", commands[0])
        found, commands = self.ask_pip("testpypi", {"3.9": [("console_ui", "1.2.0b1")]})
        self.assertIn("--pre", commands[0])
        self.assertIn("https://test.pypi.org/simple/", commands[0])

    def test_download_refused(self):
        good = ("console_ui", "1.2.0")
        for text, index, wheels, code in (
                ("only the pre-release 1.2.0b1", "pypi", {"3.9": [("console_ui", "1.2.0b1")]}, 0),
                ("other packages than asked for: stranger", "testpypi", {"3.9": [good, ("stranger", "1")]}, 0),
                ("1.1.0 for Python 3.12, and 1.2.0 for 3.9", "pypi",
                 {"3.9": [good], "3.12": [("console_ui", "1.1.0")]}, 0),
                ("No matching distribution", "pypi", {"3.9": []}, 1)):
            with self.subTest(text), self.assertRaisesRegex(pl.PackError, text):
                self.ask_pip(index, wheels, code)

    def test_a_source_archive_that_was_changed(self):
        listed = {"urls": [{"packagetype": "sdist", "url": "https://x/y", "filename": "y.tar.gz",
                            "digests": {"sha256": "0" * 64}}]}
        with mock.patch.object(pl.urllib.request, "urlopen",
                               side_effect=[io.BytesIO(json.dumps(listed).encode("ascii")), io.BytesIO(b"other")]):
            with self.assertRaisesRegex(pl.PackError, "y.tar.gz is not the file pypi lists"):
                pl.read_sdist("pypi", "connav", "0.1.0")

    def test_made_up_homes_in_tests(self):
        pl.check_leaks({"rust/x/tests/ftp.rs": b"/home/other.txt"})
        for path in ("rust/x/src/ftp.rs", "rust/x/tests/ftp.rs"):
            with self.subTest(path), self.assertRaises(pl.PackError):
                pl.check_leaks({path: b"/home/" + os.fsencode(Path.home().name) + b"/x"})

    def test_unsafe_paths_are_refused(self):
        for path in ("console_ui/../../x", "/etc/x", "a//b", "./x", "a\\..\\b", "C:/x"):
            with self.subTest(path):
                with self.assertRaisesRegex(pl.PackError, "unsafe path"):
                    make_wheel("console_ui", "1", {}, extra={path: b""})
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                    tar.addfile(tarfile.TarInfo("connav-1/" + path if path[0] != "/" else path))
                listed = {"urls": [{"packagetype": "sdist", "url": "https://x/y", "filename": "y.tar.gz",
                                    "digests": {"sha256": pl.sha256(raw.getvalue())}}]}
                answers = [io.BytesIO(json.dumps(listed).encode("ascii")), io.BytesIO(raw.getvalue())]
                with mock.patch.object(pl.urllib.request, "urlopen", side_effect=answers):
                    with self.assertRaisesRegex(pl.PackError, "unsafe path"):
                        pl.read_sdist("pypi", "connav", "1")

    def test_our_own_files_stay_strict(self):
        self.packages["convu"][1]["a.txt"] = b"/home/someone/x"     # public already: named only
        names = ["console_ui", "convu"]
        origin, _ = self.published(names, rust=False)
        quiet(pl.pack, "c" * 40, ["convu"], names, TEMPLATES, self.tmp, None, origin)
        with self.assertRaisesRegex(pl.PackError, "README.txt holds a private path"):
            quiet(pl.pack, "c" * 40, ["convu"], names, dict(TEMPLATES, **{"README.txt": b"/home/someone/x"}),
                  self.tmp, None, origin)

    def test_a_published_path_is_named_only(self):
        with self.assertRaises(pl.PackError):
            pl.check_leaks({"a": b"/home/someone/x"})
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            pl.check_leaks({"a": b"/home/someone/x"}, True)
        self.assertIn("warning: a holds a private path", said.getvalue())


@unittest.skipUnless((REPO / ".git").exists(), "the packager reads a Git repository")
class Folder(unittest.TestCase):
    """--from FOLDER"""

    def setUp(self):
        self.addCleanup(setattr, pl, "FOLDER", pl.FOLDER)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_main(self, *more):
        return quiet(pl.main, ["--modules", "convu", "--rust", "no", "--no-check",
                               "--out", str(self.tmp / "out"), *more])

    def test_the_programs_come_from_it(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.tmp / "there"), "-c", "user.name=t", "-c", "user.email=t@t",
                            "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        files = {"console_ui/__init__.py": '__version__ = "7.0"\n', "apps/convu/__init__.py": '__version__ = "8.0"\n',
                 "rust/Cargo.toml": "", "COPYING": "c", "COPYING.LESSER": "l",
                 "apps/convu/README.md": "r"}
        files.update({"tools/pack_linux/" + name: "#!/bin/sh\n" for name in pl.TEMPLATES})
        for path, text in files.items():
            (self.tmp / "there" / path).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / "there" / path).write_text(text, encoding="ascii")
        git("init")
        git("add", ".")
        git("commit", "-m", "x")
        self.run_main("--from", str(self.tmp / "there"))
        self.assertEqual(len(list((self.tmp / "out").glob("conui-7.0-*-convu-py.tar.gz"))), 1)

    def test_refused(self):
        for text, more in (("no folder .*; --from takes a folder, pypi or testpypi", ("--from", str(self.tmp / "x"))),
                           ("is not a git checkout", ("--from", str(self.tmp))),
                           ("--source needs a folder, not --from pypi", ("--from", "pypi", "--source")),
                           ("--commit needs a folder, not --from testpypi", ("--from", "testpypi", "--commit", "x")),
                           ("--skip-build needs a folder", ("--from", "pypi", "--skip-build"))):
            with self.subTest(text), self.assertRaisesRegex(pl.PackError, text):
                self.run_main(*more)


class Checking(unittest.TestCase):
    """What happens to an archive after pack_linux_check.sh; the script itself
    is a stand-in here (see test_pack_linux_check.py)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archives = []
        for name in ("good.tar.gz", "bad.tar.gz"):
            path = Path(tmp.name) / name
            path.write_bytes(name.encode())
            path.with_name(name + ".sha256").write_bytes(b"sum")
            self.archives.append(path)

    def check(self, archives):
        script = "import sys; print('said something'); sys.exit('bad' in sys.argv[1])"
        said = io.StringIO()
        with mock.patch.object(pl, "linux_command", lambda distro, sh, check, path: [sys.executable, "-c", script, path]), \
                mock.patch.object(pl, "linux_path", lambda path, distro: str(path)), \
                contextlib.redirect_stdout(said):
            try:
                pl.check_archives(archives)
            finally:
                self.said = said.getvalue()

    def test_a_failed_archive_is_renamed(self):
        with self.assertRaisesRegex(pl.PackError, "do not deliver bad.tar.gz.FAILED$"):
            self.check(self.archives)
        folder = self.archives[0].parent
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [
            "bad.tar.gz.FAILED", "bad.tar.gz.sha256.FAILED", "good.tar.gz", "good.tar.gz.sha256"])
        self.assertEqual((folder / "bad.tar.gz.FAILED").read_bytes(), b"bad.tar.gz")
        self.assertIn("good.tar.gz: passed\n  said something", self.said)
        self.assertIn("bad.tar.gz: FAILED\n", self.said)

    def test_passed(self):
        self.check(self.archives[:1])
        self.assertTrue(self.archives[0].exists())

    @unittest.skipUnless((REPO / ".git").exists(), "the packager reads a Git repository")
    def test_no_check(self):
        said = io.StringIO()
        out = self.archives[0].parent
        with mock.patch.object(pl, "read_templates", lambda *a: TEMPLATES), \
                mock.patch.object(pl, "check_archives") as check, contextlib.redirect_stdout(said):
            args = ["--modules", "convu", "--rust", "no", "--out", str(out)]
            pl.main(args + ["--no-check"])
            self.assertFalse(check.called)
            self.assertRegex(said.getvalue(), r"NOT CHECKED \(--no-check\): conui-.*-convu-py\.tar\.gz")
            self.assertNotIn("replaces", said.getvalue())
            archive = next(out.glob("conui-*.tar.gz"))
            archive.write_bytes(b"another")
            pl.main(args)
            self.assertEqual(check.call_args[0], ([archive], None))
            self.assertIn("replaces an archive of the same name", said.getvalue())


if __name__ == "__main__":
    unittest.main()
