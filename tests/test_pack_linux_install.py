"""The installer of the offline Linux archives: install.sh, uninstall.sh,
run.sh and run.py in tools/pack_linux.

Every test builds its own package folder as the packager lays it out, with
small stand-in programs, or with those of this checkout where they have to
run. HOME, the prefix and the XDG folders are temporary; a conmux server gets
a name of its own. Linux only.
"""
import hashlib
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools" / "pack_linux"
SCRIPTS = ("install.sh", "uninstall.sh", "run.sh", "run.py")
SOURCES = {"console_ui": REPO / "console_ui", "convu": REPO / "apps" / "convu",
           "conmux": REPO / "apps" / "conmux" / "conmux"}
VERSION = "%d.%d" % sys.version_info[:2]
UI = "__version__ = '1.0'\ndef core_backend():\n    return 'py'\n"
MAIN = ("import os, sys\nimport console_ui\ndef main():\n"
        "    print('%s', '%s', sys.argv, os.environ.get('PYTHONPATH'))\n    return 7\n")
#: runs the real interpreter, which then says it is 3.6
OLD_PYTHON = """#!/bin/sh
[ "$1" = -I ] && shift
[ "$1" = -c ] || exit 1
code=$2; shift 2
exec '%s' -I -c 'import sys
class V(tuple):
    major, minor, micro = 3, 6, 8
sys.version_info = V((3, 6, 8, "final", 0))
code = sys.argv.pop(1)
exec(code)' "$code" "$@"
"""
#: fails when it runs code that holds a word, at the given time
BREAKS = """#!/bin/sh
case $3 in
    *CS_GNU*) '%(real)s' "$@" | sed '$s|.*|%(me)s|'; exit ;;
    *%(code)s*) echo x >> '%(count)s'
        [ "$(wc -l < '%(count)s')" -ne %(turn)d ] || { echo "no space left" >&2; exit 1; } ;;
esac
exec '%(real)s' "$@"
"""


def have(*command):
    try:
        return subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tree(folder):
    """What is below ``folder``: path, type, mode, content or link target."""
    out = {}
    for base, dirs, files in os.walk(str(folder)):
        for name in dirs + files:
            path = os.path.join(base, name)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                what = os.readlink(path)
            elif stat.S_ISREG(st.st_mode):
                with open(path, "rb") as f:
                    what = hashlib.sha256(f.read()).hexdigest()
            else:
                what = ""
            out[os.path.relpath(path, str(folder))] = (st.st_mode, what)
    return out


def write_sums(folder):
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                   if p.is_file() and p.name != "SHA256SUMS")
    (folder / "SHA256SUMS").write_text("".join(
        "%s  %s\n" % (hashlib.sha256((folder / n).read_bytes()).hexdigest(), n) for n in names))


def make_package(folder, release, modules=("console_ui", "conmux"), rust=False, real=False,
                 pythons=VERSION, machine=None, glibc="2.28", edit=None):
    """A package folder; ``edit(folder)`` changes files before they are hashed."""
    folder.mkdir(parents=True)
    for name in SCRIPTS:
        shutil.copyfile(str(TOOLS / name), str(folder / name))
    for name in modules:
        lib = folder / "lib" / name
        if real:
            shutil.copytree(str(SOURCES[name]), str(lib), ignore=shutil.ignore_patterns(
                "__pycache__", "tests", "docs", "plans", "bench", "build", "*.toml", "*.md", "_core.*"))
            continue
        lib.mkdir(parents=True)
        (lib / "__init__.py").write_text(UI if name == "console_ui" else "__version__ = '2.0'\n")
        if name != "console_ui":
            (lib / "__main__.py").write_text(MAIN % (name, release))
            for part in ("cli", "server", "core", "jobhost", "client_app"):
                (lib / (part + ".py")).write_text("")
    if rust:
        core = folder / "lib" / "console_ui_core"
        core.mkdir()
        (core / "__init__.py").write_text("from .console_ui_core import *\n")
        (core / ("console_ui_core.cpython-%s-x86_64-linux-gnu.so" % VERSION.replace(".", ""))).write_bytes(
            b"\x7fELF not a library")
    (folder / "PACKAGE").write_text(
        "release=%s\nmodules=%s\nrust=%s\npythons=%s\nglibc=%s\nmachine=%s\n" % (
            release, " ".join(modules), "yes" if rust else "no", pythons if rust else "",
            glibc if rust else "", (machine or os.uname()[4]) if rust else ""))
    for name in ("MANIFEST.json", "COMPONENTS.json", "COPYING", "COPYING.LESSER"):
        (folder / name).write_text("{}\n")
    if edit is not None:
        edit(folder)
    write_sums(folder)
    return folder


@unittest.skipUnless(sys.platform.startswith("linux"), "the installer is for Linux")
class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="conui-inst-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.home = self.root / "home"
        self.home.mkdir()
        self.prefix = self.root / "prefix"
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "xterm",
                    "SHELL": "/bin/sh"}
        for name in ("RUNTIME_DIR", "STATE_HOME", "CONFIG_HOME", "DATA_HOME"):
            folder = self.root / "xdg" / name
            folder.mkdir(parents=True, mode=0o700)
            self.env["XDG_" + name] = str(folder)

    def package(self, name, release="1.0-aaaaaaa", **kw):
        return make_package(self.root / name, release, **kw)

    def run_(self, *command, **kw):
        env = dict(self.env, **kw.pop("env", {}))
        return subprocess.run([str(c) for c in command], env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                              timeout=120, cwd=str(kw.pop("cwd", self.root)), **kw)

    def install(self, package, *args, **kw):
        code = kw.pop("code", 0)
        args = args or ("--prefix", self.prefix, "--python", sys.executable)
        r = self.run_("sh", package / "install.sh", *args, **kw)
        self.assertEqual(r.returncode, code, r.stdout)
        return r.stdout

    def uninstall(self, package, *args, **kw):
        code = kw.pop("code", 0)
        r = self.run_("sh", package / "uninstall.sh", "--prefix", self.prefix, *args, **kw)
        self.assertEqual(r.returncode, code, r.stdout)
        return r.stdout

    def start(self, name="conmux"):
        r = self.run_(self.prefix / "bin" / name, "a b", "c")
        return r.returncode, r.stdout.strip()

    def refused(self, package, *args, **kw):
        """The install stops and changes nothing; returns what it said."""
        before = tree(self.root)
        said = self.install(package, *args, code=1, **kw)
        self.assertEqual(tree(self.root), before, said)
        return said


class Planted(Case):
    def test_modules_of_the_working_folder_are_not_run(self):
        package = self.package("pack")
        planted = self.root / "planted"
        planted.mkdir()
        ran = self.root / "ran"
        for name in ("importlib", "locale", "hashlib", "os", "console_ui", "conmux", "compileall"):
            (planted / (name + ".py")).write_text("open(%r, 'a').write(%r)\n" % (str(ran), name + " "))
        for env in ({}, {"PYTHONPATH": str(planted)}):
            for args in (("--check",), ()):
                self.install(package, "--prefix", self.prefix, "--python", sys.executable, *args,
                             cwd=planted, env=env)
                self.assertFalse(ran.exists(), ran.exists() and ran.read_text())


class Trust(Case):
    """Nothing that another user could have changed is written to or started."""

    def check(self, package, code=1):
        return self.install(package, "--check", "--prefix", self.prefix, code=code)

    def mark(self, path):
        """Make module ``path`` leave a trace when it runs."""
        self.ran = self.root / "ran"
        path.write_text("open(%r, 'w').close()\n" % str(self.ran) + path.read_text())

    def test_new_prefix_below_a_folder_of_everyone(self):
        package = self.package("pack")
        for mode, word in ((0o777, "everyone"), (0o775, "group")):
            open_ = self.root / ("open%o" % mode)
            open_.mkdir()
            open_.chmod(mode)
            if mode == 0o775 and self.private_group():
                continue
            for prefix in (open_ / "new", open_ / "a" / "b"):
                self.assertIn(word, self.refused(package, "--prefix", prefix, "--python", sys.executable))
        sticky = self.root / "sticky"
        sticky.mkdir()
        sticky.chmod(0o1777)
        self.install(package, "--prefix", sticky / "new", "--python", sys.executable)

    @staticmethod
    def private_group():
        import grp
        import pwd
        return grp.getgrgid(os.getgid()).gr_name == pwd.getpwuid(os.getuid()).pw_name

    def test_link_above_the_prefix_is_followed_once(self):
        package = self.package("pack")
        good, bad = self.root / "good", self.root / "bad"
        good.mkdir()
        bad.mkdir()
        link = self.root / "link"
        link.symlink_to(good)
        said = self.install(package, "--prefix", link / "p", "--python", sys.executable,
                            env={"PATH": "%s/p/bin:/usr/bin:/bin" % link})
        self.assertIn("PATH: has", said)
        script = (good / "p" / "bin" / "conmux").read_text()
        self.assertIn(str(good), script)
        self.assertNotIn(str(link), script)
        # the link now leads to a folder that others can write to
        link.unlink()
        link.symlink_to(bad)
        bad.chmod(0o777)
        self.assertIn("everyone", self.refused(package, "--prefix", link / "p", "--python", sys.executable))

    def test_link_that_leads_nowhere(self):
        package = self.package("pack")
        (self.root / "link").symlink_to(self.root / "later")
        for prefix in (self.root / "link" / "p", self.root / "link" / "a" / "p"):
            self.assertIn("link", self.refused(package, "--prefix", prefix, "--python", sys.executable))

    def test_folder_swapped_while_it_is_made(self):
        # a stand-in mkdir plays the other user: it makes share a link
        package = self.package("pack")
        other = self.root / "other"
        (other / "conui").mkdir(parents=True)
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "mkdir").write_text(
            "#!/bin/sh\n[ -e '%(p)s' ] || { /bin/mkdir -p '%(p)s'; ln -s '%(o)s' '%(p)s/share'; }\n"
            "exec /bin/mkdir \"$@\"\n" % {"p": self.prefix, "o": other})
        (tools / "mkdir").chmod(0o755)
        said = self.install(package, "--prefix", self.prefix, "--python", sys.executable, code=1,
                            env={"PATH": "%s:/usr/bin:/bin" % tools})
        self.assertIn("is a link. Nothing was installed", said)
        self.assertEqual(list((other / "conui").iterdir()), [])

    def test_folders_of_another_user(self):
        # In a user namespace with one user, files of root show another owner.
        # They stand in for a stranger's: only "/" and what is in it may have it.
        if not have("unshare", "-rm", "true"):
            self.skipTest("no user namespace here")
        package = self.package("pack")
        for prefix, code in (("/usr/lib/new", 1), ("/var/tmp/conui-inst-new", 1), (self.prefix, 0)):
            r = self.run_("unshare", "-r", "sh", package / "install.sh", "--prefix", prefix,
                          "--python", sys.executable)
            self.assertEqual(r.returncode, code, r.stdout)
            if code:
                self.assertIn("belongs to another user. Nothing was installed", r.stdout)

    def test_check_starts_no_interpreter_from_an_unsafe_prefix(self):
        package = self.package("pack")
        self.install(package)
        record = next((self.prefix / "share" / "conui").glob("*/installed.txt"))
        ran = self.root / "ran"
        fake = self.root / "fake"
        fake.write_text("#!/bin/sh\n: > '%s'\nexit 1\n" % ran)
        fake.chmod(0o755)
        record.write_text(re.sub("(?m)^python=.*", "python=%s" % fake, record.read_text()))
        for path in (record, record.parent, self.prefix):
            mode = path.stat().st_mode & 0o777
            path.chmod(mode | 0o002)
            said = self.check(package)
            path.chmod(mode)
            self.assertIn("everyone", said)
            self.assertFalse(ran.exists(), said)

    def test_check_loads_nothing_from_changed_files(self):
        package = self.package("pack")
        self.install(package)
        self.mark(next((self.prefix / "share" / "conui").glob("*/lib/conmux/__init__.py")))
        said = self.check(package)
        self.assertIn("not as it was installed", said)
        self.assertFalse(self.ran.exists(), said)


class Cycle(Case):
    def test_install_second_release_back_and_uninstall(self):
        one = self.package("one", "1.0-aaaaaaa")
        two = self.package("two", "1.1-bbbbbbb", modules=("console_ui", "conmux", "convu"))
        self.install(one)
        self.assertEqual(self.start(), (7, "conmux 1.0-aaaaaaa ['conmux', 'a b', 'c'] None"))
        said = self.install(two)
        self.assertIn("ln -sfn 1.0-aaaaaaa", said)
        self.assertEqual(self.start()[1].split()[1], "1.1-bbbbbbb")
        base = self.prefix / "share" / "conui"
        # back: the command the installer printed
        line = [x for x in said.splitlines() if "ln -sfn" in x][0].split("go back: ")[1]
        self.assertEqual(self.run_("sh", "-c", line).returncode, 0)
        self.assertEqual(self.start()[1].split()[1], "1.0-aaaaaaa")
        code, said = self.start("convu")
        self.assertEqual(code, 2)
        self.assertIn("convu is not in", said)
        # the release in use stays
        self.assertIn("is in use", self.uninstall(one, "--release", "1.0-aaaaaaa", code=1))
        self.uninstall(two, "--release", "1.1-bbbbbbb")
        self.assertEqual(sorted(os.listdir(str(base))), ["1.0-aaaaaaa", "current"])
        self.assertEqual(os.listdir(str(self.prefix / "bin")), ["conmux"])
        self.assertEqual(self.start()[1].split()[1], "1.0-aaaaaaa")
        self.uninstall(one)
        self.assertEqual(os.listdir(str(self.prefix)), [])

    def test_uninstall_takes_every_release_and_nothing_else(self):
        one = self.package("one", "1.0-aaaaaaa")
        (self.prefix / "bin").mkdir(parents=True)
        (self.prefix / "bin" / "mine").write_text("x")
        self.install(one)
        self.install(self.package("two", "1.1-bbbbbbb"))
        extra = self.prefix / "share" / "conui" / "1.0-aaaaaaa" / "lib" / "conmux" / "notes.txt"
        extra.write_text("mine")
        state = Path(self.env["XDG_STATE_HOME"]) / "conmux"
        state.mkdir()
        said = self.uninstall(one)
        self.assertIn("lib/conmux/notes.txt", said)
        files = sorted(p.relative_to(self.prefix).as_posix() for p in self.prefix.rglob("*") if not p.is_dir())
        self.assertEqual(files, ["bin/mine", "share/conui/1.0-aaaaaaa/lib/conmux/notes.txt"])
        self.assertTrue(state.is_dir())

    def test_folders_that_were_there_stay(self):
        (self.prefix / "bin").mkdir(parents=True)
        one = self.package("one")
        self.install(one)
        self.install(one)
        self.assertIn("Settings", self.uninstall(one))
        self.assertEqual(os.listdir(str(self.prefix)), ["bin"])
        self.assertIn("nothing is installed", self.uninstall(one, code=1))

    def test_default_prefix_and_path_hint(self):
        one = self.package("one")
        said = self.install(one, "--python", sys.executable)
        self.assertTrue((self.home / ".local" / "bin" / "conmux").is_file())
        self.assertIn("is not in it", said)
        said = self.install(one, "--check", env={"PATH": "%s/.local/bin:/usr/bin:/bin" % self.home})
        self.assertIn("ok    PATH", said)

    def test_prefix_with_a_space_and_a_quote(self):
        self.prefix = self.root / "it's a prefix"
        one = self.package("a package")
        self.install(one)
        self.assertEqual(self.start()[0], 7)
        self.uninstall(one)
        self.assertEqual(os.listdir(str(self.prefix)), [])

    def test_relative_prefix(self):
        one = self.package("one")
        self.install(one, "--prefix", "x/../prefix", "--python", sys.executable)
        self.assertEqual(self.start()[0], 7)

    def test_a_strict_umask_does_not_lock_others_out(self):
        one = self.package("one")
        self.run_("sh", "-c", 'umask 077; sh "$0" "$@"', one / "install.sh", "--prefix", self.prefix,
                  "--python", sys.executable)
        for path in [self.prefix] + [p for p in self.prefix.rglob("*") if not p.is_symlink()]:
            self.assertEqual(path.stat().st_mode & 0o044, 0o044, str(path))


class Releases(Case):
    """Packages of one release that hold different things."""

    def test_a_narrower_package_is_refused(self):
        self.install(self.package("one", modules=("console_ui", "conmux")))
        for release in ("1.0-aaaaaaa", "1.1-bbbbbbb"):
            with self.subTest(release=release):
                pkg = self.package("n" + release, release, modules=("console_ui", "convu"), rust=True)
                said = self.refused(pkg)
                self.assertIn("also has: conmux", said)
                self.assertIn("uninstall.sh first", said)
        self.assertEqual(self.start()[0], 7)

    def test_same_release_with_more_modules(self):
        self.install(self.package("one"))
        two = self.package("two", modules=("console_ui", "conmux", "convu"))
        self.install(two)
        self.assertEqual((self.start()[0], self.start("convu")[0]), (7, 7))
        self.assertEqual(sorted(os.listdir(str(self.prefix / "share" / "conui"))), ["1.0-aaaaaaa", "current"])
        self.uninstall(two)
        self.assertEqual(os.listdir(str(self.prefix)), [])

    def test_same_release_from_rust_to_python(self):
        self.install(self.package("one", rust=True))
        lib = self.prefix / "share" / "conui" / "1.0-aaaaaaa" / "lib"
        self.assertTrue((lib / "console_ui_core").is_dir())
        two = self.package("two")
        self.assertIn("not this package", self.install(two, "--check", "--prefix", self.prefix))
        self.install(two)
        self.assertEqual(sorted(os.listdir(str(lib))), ["conmux", "console_ui"])
        self.uninstall(two)
        self.assertEqual(os.listdir(str(self.prefix)), [])


class Refusals(Case):
    def test_one_changed_byte_in_any_file(self):
        one = self.package("one", rust=True)
        for path in sorted(p for p in one.rglob("*") if p.is_file()):
            data = path.read_bytes()
            # the last byte: install.sh itself still runs as it was
            for at in ([0, 64, 70, len(data) - 1] if path.name == "SHA256SUMS" else [len(data) - 1]):
                if not data:
                    continue
                with self.subTest(path=path.name, at=at):
                    path.write_bytes(data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
                    self.assertIn("nothing was installed", self.refused(one))
                    path.write_bytes(data)
        self.install(one)

    def test_missing_and_extra_files(self):
        one = self.package("one")
        path = one / "lib" / "conmux" / "cli.py"
        path.unlink()
        self.assertIn("lib/conmux/cli.py (missing)", self.refused(one))
        path.write_text("")
        for name in ("lib/conmux/extra.py", "lib/sitecustomize.py", "lib/conmux/cli.pyc"):
            with self.subTest(name=name):
                (one / name).write_text("raise SystemExit('ran')")
                self.assertIn(name + " (not part of the package)", self.refused(one))
                self.assertIn("FAIL  hashes", self.refused(one, "--check", "--prefix", self.prefix))
                (one / name).unlink()
        os.symlink("/etc", str(one / "lib" / "conmux" / "sub"))
        self.assertIn("lib/conmux/sub (not part", self.refused(one))

    def test_compiled_files_in_the_package_are_named_and_not_installed(self):
        one = self.package("one")
        cache = one / "lib" / "conmux" / "__pycache__"
        cache.mkdir()
        (cache / "strange.cpython-39.pyc").write_bytes(b"x")
        said = self.install(one)
        self.assertIn("lib/conmux/__pycache__/strange.cpython-39.pyc", said)
        self.assertEqual(list(self.prefix.rglob("strange*")), [])

    def test_sums_that_leave_the_package(self):
        one = self.package("one")
        sums = one / "SHA256SUMS"
        text = sums.read_text()
        for line in ("%s  ../one/PACKAGE\n", "%s  " + str(one / "PACKAGE") + "\n", "%s *PACKAGE\n"):
            line = line % hashlib.sha256((one / "PACKAGE").read_bytes()).hexdigest()
            with self.subTest(line=line):
                sums.write_text(text + line)
                self.assertIn("SHA256SUMS (line", self.refused(one))

    def test_names_in_package_are_checked(self):
        for line in ("release=../../x", "release=", "modules=console_ui ../x", "modules=console_ui $(id)",
                     "modules="):
            with self.subTest(line=line):
                def edit(folder):
                    text = (folder / "PACKAGE").read_text()
                    key = line.split("=")[0]
                    (folder / "PACKAGE").write_text(re.sub("(?m)^%s=.*$" % key, lambda _m: line, text))
                name = "p%d" % len(os.listdir(str(self.root)))
                self.assertIn("PACKAGE", self.refused(self.package(name, edit=edit)))

    def test_old_python(self):
        bin_ = self.root / "bin"
        bin_.mkdir()
        # a PATH with the tools and no newer Python
        for name in os.listdir("/usr/bin"):
            if not name.startswith(("python", "pypy")):
                os.symlink("/usr/bin/" + name, str(bin_ / name))
        old = bin_ / "python3"
        old.write_text(OLD_PYTHON % sys.executable)
        old.chmod(0o755)
        one = self.package("one")
        for args in (("--prefix", self.prefix), ("--prefix", self.prefix, "--python", old)):
            said = self.refused(one, *args, env={"PATH": str(bin_)})
            self.assertIn("Python 3.9 or newer is needed", said)
            self.assertIn("is 3.6.8", said)
        said = self.refused(one, "--check", "--prefix", self.prefix, env={"PATH": str(bin_)})
        self.assertIn("FAIL  Python", said)
        r = self.run_("sh", one / "run.sh", "conmux", env={"PATH": str(bin_)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("Python 3.9 or newer", r.stdout)
        self.assertIn("does not run", self.refused(one, "--python", "/nowhere/python3"))

    def test_foreign_files_survive(self):
        one = self.package("one")
        (self.prefix / "bin").mkdir(parents=True)
        foreign = self.prefix / "bin" / "conmux"
        foreign.write_text("#!/bin/sh\necho mine\n")
        self.assertIn("%s exists and was not written by this installer" % foreign, self.refused(one))
        foreign.unlink()
        self.install(one)
        foreign.unlink()
        foreign.write_text("mine")
        self.uninstall(one)
        self.assertEqual(foreign.read_text(), "mine")
        foreign.unlink()
        os.symlink("/bin/true", str(foreign))
        self.assertIn("exists and was not written", self.refused(one))

    def test_unsafe_targets(self):
        one = self.package("one")
        other = self.root / "other"
        other.mkdir()
        os.symlink(str(other), str(self.prefix))
        self.assertIn("is a link", self.refused(one))
        self.prefix.unlink()
        for name in ("bin", "share", "share/conui", "share/conui/1.0-aaaaaaa"):
            with self.subTest(name=name):
                target = self.prefix / name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(str(other), str(target))
                self.assertIn("is a link", self.refused(one))
                target.unlink()
                target.mkdir()
                target.chmod(0o777)
                self.assertIn("can be written by everyone", self.refused(one))
                target.chmod(0o755)
                if name.endswith("aaaaaaa"):
                    self.assertIn("was not written by this installer", self.refused(one))
                target.rmdir()
        self.assertIn("colon", self.refused(one, "--prefix", str(self.prefix) + ":x"))
        self.root.chmod(0o777)
        self.assertIn("can be written by everyone", self.refused(one))

    def test_a_failure_on_the_way_leaves_the_old_release(self):
        self.install(self.package("one"))
        before = tree(self.prefix)
        two = self.package("two", modules=("console_ui", "conmux", "convu"))
        fake = self.root / "python-that-breaks"
        # an interpreter that fails at the copy, or at the second rename: the
        # old release is out of the way then and the new one not in its place
        for code, turn, said in (("hashlib", 1, "cannot copy the files"), ("os.replace", 2, "cannot write")):
            with self.subTest(code=code):
                count = self.root / ("count-" + code)
                fake.write_text(BREAKS % {"real": sys.executable, "me": fake, "code": code, "turn": turn,
                                          "count": count})
                fake.chmod(0o755)
                r = self.install(two, "--prefix", self.prefix, "--python", fake, code=1)
                self.assertIn("no space left", r)
                self.assertIn(said, r)
                self.assertEqual(tree(self.prefix), before, r)
        self.assertEqual(self.start()[0], 7)


class Checks(Case):
    def test_check_changes_nothing_before_and_after(self):
        one = self.package("one")
        args = ("--check", "--prefix", self.prefix, "--python", sys.executable)
        for state in ("nothing in", "ok    installed: 1.0-aaaaaaa"):
            before = tree(self.root)
            said = self.install(one, *args)
            self.assertEqual(tree(self.root), before)
            self.assertIn(state, said)
            for item in ("hashes", "Python", "CPU", "glibc", "Rust core", "console_ui", "conmux", "terminal",
                         "target", "fapolicyd"):
                self.assertEqual(len(re.findall(r"(?m)^(?:ok   |note |FAIL ) %s: " % item, said)), 1, item + said)
            self.install(one)
        (self.prefix / "share/conui/current/lib/conmux/cli.py").write_text("changed")
        said = self.install(one, *args, code=1)
        self.assertIn("FAIL  installed", said)
        self.assertIn("lib/conmux/cli.py (changed)", said)

    def test_a_module_that_does_not_load(self):
        def edit(folder):
            (folder / "lib" / "conmux" / "core.py").write_text("import no_such_module\n")
        one = self.package("one", edit=edit)
        said = self.install(one, code=1)
        self.assertIn("FAIL  conmux: does not load", said)
        self.assertIn("No module named 'no_such_module'", said)

    def test_the_core_is_a_note_with_the_real_error(self):
        said = self.install(self.package("one", rust=True))
        self.assertIn("note  Rust core: does not load; the programs run in Python", said)
        self.assertIn("ImportError", said)
        self.assertRegex(said, r"file +/.*console_ui_core\.cpython.*\.so")
        self.assertRegex(said, r"sha256 +[0-9a-f]{64}")

    def test_what_the_core_does_not_fit_is_a_note(self):
        for i, (kw, text) in enumerate((
                ({"pythons": "3.7 3.8"}, "for Python 3.7 3.8, not for " + VERSION),
                ({"machine": "s390x"}, "the binaries are for s390x"),
                ({"glibc": "9.9"}, "need glibc 9.9 or newer"))):
            with self.subTest(kw=kw):
                said = self.install(self.package("p%d" % i, rust=True, **kw))
                self.assertRegex(said, "note  Rust core: .*" + re.escape(text))

    def test_connav_needs_the_core(self):
        mods = ("console_ui", "convu", "connav")
        said = self.install(self.package("one", modules=mods, rust=True), "--check", "--prefix", self.prefix,
                            code=1)
        self.assertIn("FAIL  Rust core: does not load; connav needs it", said)
        said = self.refused(self.package("two", modules=mods, rust=True, pythons="3.7"))
        self.assertIn("connav needs its binaries", said)

    def test_the_helper_of_connav_can_be_started(self):
        """false ends with 1, as the helper does when nobody asks; true does not."""
        for name, note in (("false", False), ("true", True)):
            with self.subTest(program=name):
                def helper(folder):
                    shutil.copyfile(shutil.which(name), str(folder / "lib" / "connav" / "_askpass"))
                prefix = self.root / ("prefix-" + name)
                # the libraries are no real ones here, so the check after the install fails
                said = self.install(self.package(name, modules=("console_ui", "convu", "connav"), rust=True,
                                                 edit=helper), "--prefix", prefix, code=1)
                lib = prefix / "share" / "conui" / "current" / "lib" / "connav"
                self.assertTrue(os.access(str(lib / "_askpass"), os.X_OK))
                self.assertFalse(os.access(str(lib / "__init__.py"), os.X_OK))
                self.assertEqual("note  connav: its helper program does not start" in said, note, said)

    def test_the_python_of_the_start_scripts_is_gone(self):
        mine = self.root / "py" / "bin" / "python3"
        r = self.run_(sys.executable, "-m", "venv", "--without-pip", self.root / "py")
        if r.returncode:
            self.skipTest("no venv module here")
        one = self.package("one")
        self.install(one, "--prefix", self.prefix, "--python", mine)
        self.assertEqual(self.start()[0], 7)
        shutil.rmtree(str(self.root / "py"))
        said = self.install(one, "--check", "--prefix", self.prefix, code=1)
        self.assertIn("run install.sh again", said)

    @unittest.skipUnless(have("unshare", "-rm", "true"), "needs user namespaces")
    def test_package_on_a_noexec_mount(self):
        one = self.package("one", rust=True)
        mount = self.root / "mount"
        mount.mkdir()
        script = ('mount -t tmpfs -o noexec tmpfs "$1" && cp -r "$2" "$1/p" && cd / && '
                  'if "$1/p/install.sh" 2>/dev/null; then exit 9; fi; '
                  'sh "$1/p/install.sh" --check --prefix "$3" --python "$4" && '
                  'sh "$1/p/install.sh" --prefix "$3" --python "$4" && '
                  'sh "$1/p/install.sh" --prefix "$1/inside" --python "$4"')
        r = self.run_("unshare", "-rm", "sh", "-c", script, "sh", mount, one, self.prefix, sys.executable)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("note  Rust core: cannot be tried before the install", r.stdout)
        self.assertIn("mounted noexec: start the programs with sh PATH", r.stdout)
        self.assertEqual(self.start()[0], 7)

    def test_scripts_parse(self):
        shells = [s for s in ("sh", "dash", "busybox") if shutil.which(s)]
        for name in SCRIPTS[:3]:
            text = (TOOLS / name).read_bytes()
            self.assertNotIn(b"\r", text)
            self.assertIsNone(re.search(rb"\b(sudo|curl|wget|pip|setenforce)\b", text))
            for shell in shells:
                command = [shell, "sh"] if shell == "busybox" else [shell]
                with self.subTest(name=name, shell=shell):
                    r = self.run_(*(command + ["-n", TOOLS / name]))
                    self.assertEqual((r.returncode, r.stdout), (0, ""))


class Terminal(object):
    """A program in a pseudo terminal, its output thrown away."""

    def __init__(self, argv, env, cwd):
        import pty
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(cwd)
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        import fcntl
        import struct
        import termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        self.seen = b""

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                return True
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return False
            if not data:
                return False
            self.seen += data

    def close(self):
        os.close(self.fd)
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if os.waitpid(self.pid, os.WNOHANG)[0]:
                return
            time.sleep(0.02)
        os.kill(self.pid, 9)
        os.waitpid(self.pid, 0)


class RealPrograms(Case):
    """The programs of this checkout, installed and started."""

    def wait(self, ready, term=None, what="condition"):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            got = ready()
            if got:
                return got
            if term is not None:
                term.pump(0.05)
            else:
                time.sleep(0.05)
        self.fail("timed out waiting for %s\n%s" % (what, term.seen[-2000:] if term else ""))

    def conmux(self, *args, **kw):
        r = self.run_(self.prefix / "bin" / "conmux", *args, **kw)
        self.assertEqual(r.returncode, 0, r.stdout)
        return r.stdout

    def session(self, name, term_env):
        """A new session; what its shell has as PYTHONPATH and version."""
        term = Terminal([str(self.prefix / "bin" / "conmux"), "new", "-L", "inst", "-s", name],
                        dict(self.env, **term_env), str(self.root))
        self.addCleanup(term.close)
        self.wait(lambda: self.run_(self.prefix / "bin" / "conmux", "ls", "-L", "inst").stdout.count(name),
                  term, "session " + name)
        return self.pane_says(name, term, "new")

    def pane_says(self, name, term, tag):
        out = self.root / ("%s-%s.txt" % (name, tag))
        self.conmux("send-keys", "-L", "inst", "-t", name,
                    "echo \"${PYTHONPATH-unset} $TERM_PROGRAM_VERSION $$\" > %s.part; mv %s.part %s" % (
                        out, out, out), "ENTER")
        self.wait(out.exists, term, "the shell's answer")
        return out.read_text().split()

    def test_upgrade_to_a_new_release(self):
        def newer(folder):
            path = folder / "lib" / "conmux" / "__init__.py"
            path.write_text(re.sub('__version__ = ".*"', '__version__ = "9.9.9"', path.read_text()))
        one = self.package("one", "1.0-aaaaaaa", real=True)
        two = self.package("two", "1.1-bbbbbbb", real=True, edit=newer)
        # a server that is left after a failure
        self.addCleanup(self.run_, "sh", two / "run.sh", "conmux", "kill-server", "-L", "inst")
        for value in (None, "/some/where:rel"):
            with self.subTest(value=value):
                extra = {} if value is None else {"PYTHONPATH": value}
                want = "unset" if value is None else value
                self.install(one)
                term_seen, old_version, shell = self.session("first", extra)
                self.assertEqual(term_seen, want)
                self.assertNotEqual(old_version, "9.9.9")
                self.install(two)
                said = self.uninstall(two, code=1)
                self.assertIn("a conmux server runs from here", said)
                said = self.conmux("upgrade", "-L", "inst")
                self.assertIn("1 panes", said)
                term = Terminal([str(self.prefix / "bin" / "conmux"), "attach", "-L", "inst", "-t", "first"],
                                dict(self.env), str(self.root))
                self.addCleanup(term.close)
                self.assertEqual(self.pane_says("first", term, "again"), [want, old_version, shell])
                self.assertEqual(self.session("second", {})[:2], [want, "9.9.9"])
                # the release that is not in use goes while the server runs
                self.uninstall(two, "--release", "1.0-aaaaaaa")
                self.conmux("ls", "-L", "inst")
                self.conmux("kill-server", "-L", "inst")
                self.wait(lambda: self.run_("sh", two / "uninstall.sh", "--prefix",
                                            self.prefix).returncode == 0, what="the uninstall")
                self.assertEqual(os.listdir(str(self.prefix)), [])
                for path in self.root.glob("*.txt"):
                    path.unlink()

    def test_convu_starts_installed_and_from_the_folder(self):
        one = self.package("one", modules=("console_ui", "convu", "conmux"), real=True)
        text = self.root / "hello.txt"
        text.write_text("hello from the file\n")
        self.install(one)
        for argv in ([str(self.prefix / "bin" / "convu")], ["sh", str(one / "run.sh"), "convu"]):
            with self.subTest(argv=argv):
                term = Terminal(argv + [str(text)], self.env, str(self.root))
                try:
                    self.wait(lambda: b"hello" in term.seen, term, "the file on the screen")
                finally:
                    term.close()
        self.assertIn("conmux", self.run_("sh", one / "run.sh", "conmux", "--version").stdout)
        r = self.run_("sh", one / "run.sh", "nothing")
        self.assertEqual(r.returncode, 2)
        self.assertIn("programs here: conmux, convu", r.stdout)
        # what Python compiled on the way does not stop an install
        self.install(one)


if __name__ == "__main__":
    unittest.main()
