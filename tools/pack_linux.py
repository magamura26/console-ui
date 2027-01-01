"""Build the offline install archives for Linux clients.

    python tools/pack_linux.py --modules convu,conmux --rust yes
    python tools/pack_linux.py --modules convu --rust both --skip-build
    python tools/pack_linux.py --modules convu --rust yes --source
    python tools/pack_linux.py --modules convu,conmux --rust yes --from pypi

An archive holds the chosen programs, the console_ui library, the installer
and what a security review needs: hashes, a manifest, a component list and
the licence texts. With --rust yes it also holds the compiled accelerator for
x86_64 and glibc 2.28 or newer, one binary per CPython version, so the target
needs no compiler. Everything comes from one commit, never from the working
tree. The same commit and wheels give the same archive, byte for byte, on the
same Python.

--from says where the programs come from: a folder with a checkout (default:
this one), or the published packages: "pypi" takes the newest release from
pypi.org, "testpypi" the newest version from test.pypi.org, pre-releases
included. Published packages need no build; the installer files still come from
this checkout.

--source adds an archive with the Python and Rust source, the tests and every
crate, from which the binaries can be built without a network.

After packing, tools/pack_linux_check.sh installs, starts and removes what is
in each archive, without a network. An archive that fails is renamed to
*.FAILED.

--rust yes builds the wheels first: in WSL on Windows, directly on Linux.
--source and the check run there too. One-time setup there:
    rustup, python3 -m pip install --user "maturin>=1.9,<2" ziglang
"""
import argparse
import calendar
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from collections import namedtuple
from pathlib import Path

from make_release import PYTHONS, REPO
from rust_licenses import standard_texts

#: the checkout the programs come from (--from FOLDER)
FOLDER = REPO
#: the package indexes --from knows; pre-releases only from the second
INDEXES = {"pypi": "https://pypi.org", "testpypi": "https://test.pypi.org"}
OUT = REPO / "dist" / "linux-pack"
WHEELS = OUT / "wheels"
TARGET = "x86_64-unknown-linux-gnu"
MACHINE = "x86_64"
GLIBC = "2.28"
CORE = "console_ui_core"

#: installer files, copied to the top of the archive
TEMPLATE_DIR = "tools/pack_linux"
TEMPLATES = ("install.sh", "uninstall.sh", "run.sh", "run.py")
#: packed as soon as the commit holds them
TEXTS = ("README.txt", "SECURITY-REVIEW.md")
#: the same for the source archive; "@NAME@" in BUILDING.md is filled in
SOURCE_TEMPLATES = ("build-from-source.sh", "BUILDING.md")
CHECK = "tools/pack_linux_check.sh"

#: needs     modules it imports
#: version   the file with __version__
#: paths     (path in the repository, path in the archive); the first match wins
#: pure      it runs without a Rust part
#: source    what the source archive holds of it, with the tests; the paths stay
#: crates    its folders in rust/
#: library   (crate, name of the library it builds, path Python loads it from
#:           in the source archive, without the suffix)
#: helper    (crate, name of the program it builds, its path in the source archive)
#: abi       (name, Python file, Rust file) of the number both sides must share
Module = namedtuple("Module", "needs version paths pure source crates library helper abi")

MODULES = {
    "console_ui": Module((), "console_ui/__init__.py", (
        ("console_ui/", "lib/console_ui/"),), True,
        ("console_ui", "tests", "tools/i18n_check.py", "tools/syntax_check.py", "tools/syntax_contrast.py",
         "tools/theme_parts_table.py", "docs/syntax-contrast.md", "docs/guide/en/programmer/themes-i18n.md"),
        ("conui-core", "conui-py"),
        ("conui-py", CORE, CORE + "/" + CORE), None,
        ("CORE_ABI", "console_ui/_accel.py", "rust/conui-core/src/lib.rs")),
    "convu": Module(("console_ui",), "apps/convu/__init__.py", (
        ("apps/convu/README.md", "docs/convu/README.md"),
        ("apps/convu/", "lib/convu/")), True,
        ("apps/convu",), (), None, None, None),
    "conmux": Module(("console_ui",), "apps/conmux/conmux/__init__.py", (
        ("apps/conmux/README.md", "docs/conmux/README.md"),
        ("apps/conmux/docs/", "docs/conmux/docs/"),
        ("apps/conmux/conmux/", "lib/conmux/")), True,
        ("apps/conmux", "tools/conmux_docs.py"), (), None, None, None),
    "connav": Module(("console_ui", "convu"), "apps/connav/__init__.py", (
        ("apps/connav/README.md", "docs/connav/README.md"),
        ("apps/connav/", "lib/connav/")), False,
        ("apps/connav",), ("connav-core", "connav-py", "connav-askpass"),
        ("connav-py", "_core", "apps/connav/_core"),
        ("connav-askpass", "connav-askpass", "apps/connav/_askpass"),
        ("ENGINE_ABI", "apps/connav/core/engine.py", "rust/connav-core/src/lib.rs")),
}

SKIP_DIRS = {"tests", "bench", "build", "plans", "__pycache__"}
SKIP_FILES = {"AGENTS.md", "pyproject.toml", ".gitignore", "COPYING", "COPYING.LESSER"}
SOURCE_SKIP_DIRS = {"build", "plans", "__pycache__"}
SOURCE_SKIP_FILES = {"AGENTS.md", "pyproject.toml", ".gitignore", ".gitattributes"}
#: Tests that need the demo, the examples, the release tools or our
#: pyproject.toml, which are not in the source archive.
SOURCE_SKIP_TEST = re.compile(rb"^\s*(?:import|from) (?:demo|examples|pack_linux|webexport)\b"
                              rb"|\"examples\"|pyproject\.toml|tools\W+pack_linux", re.M)

#: What must not leave the house: home paths and private mail addresses.
#: The names let through are the made-up ones in the examples and tests.
LEAK = re.compile(rb"(?<![\w/])/home/(?!(?:u|me|user|test)[/\"]|mnt/)[^\s/]"
                  rb"|[A-Za-z]:\\{1,2}Users\\{1,2}(?!(?:x|me)\b)\w|@gmail", re.I)
#: tests are full of made-up home folders; there it is the account's own name
LEAK_TESTS = re.compile(rb"(?:/home/|Users[\\/]{1,2})%s\b|@gmail" % re.escape(os.fsencode(Path.home().name)), re.I)
LEAK_BINARY = re.compile(rb"/home/|[A-Za-z]:\\Users|@gmail", re.I)

#: the C library itself, and nothing else
SYSTEM_LIBS = {"libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1",
               "libutil.so.1", "ld-linux-x86-64.so.2"}


class PackError(Exception):
    """The archive cannot be made; the text says why."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def to_json(value):
    return (json.dumps(value, indent=2, ensure_ascii=True) + "\n").encode("ascii")


# --- the choice -----------------------------------------------------------

def resolve(names):
    """(chosen, all): both in table order, *all* with the needed modules."""
    chosen = [n.strip() for n in names if n.strip()]
    for name in chosen:
        if name not in MODULES:
            raise PackError("unknown module %r; there are: %s" % (name, ", ".join(MODULES)))
    if not chosen:
        raise PackError("no module chosen; there are: %s" % ", ".join(MODULES))
    needed = set()
    todo = list(chosen)
    while todo:
        name = todo.pop()
        if name not in needed:
            needed.add(name)
            todo.extend(MODULES[name].needs)
    return [n for n in MODULES if n in chosen], [n for n in MODULES if n in needed]


def check_choice(chosen, rust):
    """Refuse a module that cannot go into an archive with (or without) Rust."""
    for name in chosen:
        if not rust and not MODULES[name].pure:
            raise PackError("%s has no pure Python version: its engine is a Rust module. "
                            "Choose --rust yes for it" % name)


def notes(chosen):
    if "connav" in chosen and "conmux" not in chosen:
        return ["connav starts the program conmux when it finds one in PATH; "
                "conmux is not in this archive"]
    return []


def parse_pythons(text):
    wanted = [v.strip() for v in text.split(",") if v.strip()]
    for v in wanted:
        if v not in PYTHONS:
            raise PackError("unknown Python version %r; there are: %s" % (v, ", ".join(PYTHONS)))
    if not wanted:
        raise PackError("no Python version chosen; there are: %s" % ", ".join(PYTHONS))
    return [v for v in PYTHONS if v in wanted]


# --- the commit -----------------------------------------------------------

def git(*args):
    cmd = ["git", "--no-optional-locks", "-C", str(FOLDER), "-c", "core.autocrlf=false", *args]
    done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        raise PackError("git %s: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout


def git_text(*args):
    return git(*args).decode("utf-8").strip()


def committed(commit, *paths):
    """{repository path: bytes} of the files below *paths* at *commit*."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", commit, "--", *paths))) as tar:
        for member in tar:
            if member.isfile():
                files[member.name] = tar.extractfile(member).read()
            elif not member.isdir():
                raise PackError("%s is a link; an archive holds only files" % member.name)
    return files


def find_version(text, where):
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    if not match:
        raise PackError("no __version__ in " + where)
    return match.group(1)


def module_files(commit, names):
    """{archive path: bytes} of the modules *names*."""
    rules = [rule for name in names for rule in MODULES[name].paths]
    files = {}
    source = committed(commit, *(src.rstrip("/") for src, _ in rules))
    for path, data in sorted(source.items()):
        parts = path.split("/")
        if SKIP_DIRS.intersection(parts[:-1]) or parts[-1] in SKIP_FILES or parts[-1].startswith("_core."):
            continue
        for src, dest in rules:
            if path == src or (src.endswith("/") and path.startswith(src)):
                files[dest + path[len(src):]] = data
                break
    return files


def read_templates(commit, allow_uncommitted=False, needed=TEMPLATES, more=TEXTS):
    """The installer files of *commit*; missing ones from the working tree
    only when *allow_uncommitted* says so. Those in *more* may be missing."""
    there = git_text("ls-tree", "-r", "--name-only", commit, "--", TEMPLATE_DIR + "/").split("\n")
    wanted = [n for n in needed + more if TEMPLATE_DIR + "/" + n in there]
    files = {}
    if wanted:
        for path, data in committed(commit, *(TEMPLATE_DIR + "/" + n for n in wanted)).items():
            files[path.rsplit("/", 1)[1]] = data
    missing = [n for n in needed if n not in files]
    if missing and not allow_uncommitted:
        raise PackError("commit %s does not hold %s (in %s)" % (commit[:7], ", ".join(missing), TEMPLATE_DIR))
    for name in missing:
        path = FOLDER / TEMPLATE_DIR / name
        if not path.is_file():
            raise PackError("%s/%s does not exist" % (TEMPLATE_DIR, name))
        print("warning: %s/%s is not committed, taken from the working tree" % (TEMPLATE_DIR, name))
        files[name] = path.read_bytes().replace(b"\r\n", b"\n")
    return files


def warn_uncommitted(commit, names, rust, source=False):
    """Name the edited files that are not in the archive."""
    if commit != git_text("rev-parse", "HEAD"):
        return []
    paths = [src.rstrip("/") for name in names for src, _ in MODULES[name].paths] + [TEMPLATE_DIR]
    if source:
        paths += [src for name in names for src in MODULES[name].source]
    edited = git_text("diff", "--name-only", "HEAD", "--", *paths, *(["rust"] if rust or source else []))
    edited = edited.split("\n") if edited else []
    if edited:
        print("warning: %d edited files are not committed; the archive has the committed text:" % len(edited))
        for path in edited:
            print("   ", path)
    return edited


# --- the part that runs on Linux --------------------------------------------

def linux_command(distro, *command):
    """*command* for Linux, started in the repository: in WSL when this is
    Windows. Paths in it are relative to the repository."""
    if os.name != "nt":
        return list(command)
    return ["wsl.exe"] + (["-d", distro] if distro else []) + ["--cd", str(REPO), "--exec"] + list(command)


def on_linux(distro, task, files, *args):
    """Run *task* of this file on Linux. It finds *files*, a tar, as
    OUT/<task>.tar."""
    OUT.mkdir(parents=True, exist_ok=True)
    export = OUT / (task + ".tar")
    export.write_bytes(files)
    python = "python3" if os.name == "nt" else sys.executable
    cmd = linux_command(distro, python, Path(__file__).resolve().relative_to(REPO).as_posix(), task, *args)
    print(">", " ".join(cmd), flush=True)
    try:
        if subprocess.run(cmd, cwd=REPO).returncode:
            raise PackError("%s failed" % task)
    finally:
        export.unlink()


def unpack_export(task):
    """The files of on_linux() in a new folder, and the environment for cargo."""
    home = Path.home()
    cargo_home = Path(os.environ.get("CARGO_HOME") or home / ".cargo")
    # Under $HOME and not in /tmp: cargo reads its config from every parent
    # folder. Always from nothing: the files of an export carry the time of the
    # commit, and by that time cargo would take an old result for a fresh one.
    work = home / ("conui-pack-" + task)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    with tarfile.open(OUT / (task + ".tar")) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extraction_filter = tarfile.data_filter
        tar.extractall(work)
    env = dict(os.environ, CARGO_TARGET_DIR=str(work / "target"))
    env["PATH"] = os.pathsep.join([str(cargo_home / "bin"), str(home / ".local" / "bin"), env["PATH"]])
    return work, cargo_home, env


# --- building the wheels ----------------------------------------------------

def build(commit, tree, names, distro=None):
    """Build the wheels of the modules *names* at *commit* into WHEELS."""
    on_linux(distro, "build-wheels", git("archive", "--format=tar", commit, "--", "rust"), tree,
             *(n for n in names if MODULES[n].library))


def build_wheels(tree, *names):
    """The part of build() that runs on Linux. Writes the wheels, a folder for
    each crate, CRATES.json and, last, BUILD.json."""
    work, cargo_home, env = unpack_export("build-wheels")
    # The binaries must not hold this machine's paths: the Cargo home, which
    # is in the file names of every panic message, is written as /cargo.
    env["CARGO_ENCODED_RUSTFLAGS"] = "--remap-path-prefix=%s=/cargo" % cargo_home

    def ask(*cmd):
        return subprocess.check_output(cmd, cwd=work, env=env).decode("utf-8")

    def start(crate, *more):
        # a target folder of its own: two builds in one would wait for each other
        return crate, subprocess.Popen(
            [sys.executable, "-m", "maturin", "build", "--release", "--locked", "--zig",
             "--target", TARGET, "--compatibility", "manylinux_" + GLIBC.replace(".", "_"),
             "-m", "rust/%s/Cargo.toml" % crate, "-o", str(work / "out" / crate), *more],
            cwd=work, env=dict(env, CARGO_TARGET_DIR=str(work / "target" / crate)))

    running = [start(MODULES[n].library[0], "-i", *("python" + v for v in PYTHONS)) for n in names]
    running += [start(MODULES[n].helper[0]) for n in names if MODULES[n].helper]
    failed = [crate for crate, process in running if process.wait()]
    if failed:
        raise PackError("maturin could not build " + ", ".join(failed))
    tools = {"rustc": ask("rustc", "--version").strip(),
             "maturin": ask(sys.executable, "-m", "maturin", "--version").strip(),
             "zig": ask(sys.executable, "-m", "ziglang", "version").strip()}
    metadata = json.loads(ask("cargo", "metadata", "--locked", "--format-version", "1",
                              "--filter-platform", TARGET, "--manifest-path", "rust/Cargo.toml"))
    lock = (work / "rust" / "Cargo.lock").read_text(encoding="utf-8")
    zig = ask(sys.executable, "-c", "import os, ziglang; print(os.path.dirname(ziglang.__file__))").strip()
    runtime = runtime_parts(Path(ask("rustc", "--print", "sysroot").strip()), Path(zig), tools)
    crates = {}
    for name in names:
        roots = [part[0] for part in (MODULES[name].library, MODULES[name].helper) if part]
        crates[name] = merge_crates([collect_crates(metadata, root, lock) for root in roots] + [runtime])

    # BUILD.json goes first and comes last: without it the folder is not used
    WHEELS.mkdir(parents=True, exist_ok=True)
    if (WHEELS / "BUILD.json").exists():
        (WHEELS / "BUILD.json").unlink()
    for old in list(WHEELS.glob("*.whl")) + list(WHEELS.glob("*/*.whl")):
        old.unlink()
    write_build(WHEELS, tree, tools, {p.relative_to(work / "out").as_posix(): p.read_bytes()
                                      for p in (work / "out").glob("*/*.whl")}, crates)
    shutil.rmtree(work)


def write_build(folder, tree, tools, wheels, crates):
    """*wheels*: {"CRATE/FILE.whl": bytes}, *crates*: {module: crates in it}"""
    crates = to_json(crates)
    for name, data in wheels.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    (folder / "CRATES.json").write_bytes(crates)
    (folder / "BUILD.json").write_bytes(to_json({
        "rust_tree": tree, "tools": tools,
        "files": dict({"CRATES.json": sha256(crates)},
                      **{name: sha256(wheels[name]) for name in sorted(wheels)})}))


def licence_texts(folder):
    """The licence files of one crate, as text."""
    names = sorted(p for p in Path(folder).iterdir() if p.is_file() and re.match(
        r"(licen[cs]e|copying|unlicense|copyright|notice)", p.name, re.I))
    return [p.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").strip("\n") for p in names]


def collect_crates(metadata, root, lock):
    """The crates behind the package *root*, from `cargo metadata`: name,
    version, licence, checksum, licence texts, and whether the code is linked
    into the binary or only used while building (macros, build scripts)."""
    packages = {p["id"]: p for p in metadata["packages"]}
    nodes = {n["id"]: n for n in metadata["resolve"]["nodes"]}
    sums = {(n, v): c for n, v, c in re.findall(
        r'name = "([^"]+)"\nversion = "([^"]+)"\nsource = "[^"]+"\nchecksum = "([^"]+)"', lock)}
    linked = {}
    todo = [(p["id"], True) for p in metadata["packages"] if p["name"] == root]
    if not todo:
        raise PackError("no crate %s in the workspace" % root)
    while todo:
        ident, used = todo.pop()
        if any("proc-macro" in t["kind"] for t in packages[ident]["targets"]):
            used = False
        if linked.get(ident, None) in (True, used):
            continue
        linked[ident] = used
        for dep in nodes[ident]["deps"]:
            kinds = {k["kind"] for k in dep["dep_kinds"]}
            if None in kinds:
                todo.append((dep["pkg"], used))
            elif "build" in kinds:
                todo.append((dep["pkg"], False))
    crates = []
    for ident in sorted(linked, key=lambda i: (packages[i]["name"], packages[i]["version"])):
        p = packages[ident]
        if p["source"] is None:
            continue  # our own: COPYING and COPYING.LESSER hold its licence
        texts = licence_texts(Path(p["manifest_path"]).parent)
        if not texts and p["license"]:
            texts = standard_texts(p["license"])  # a crate that ships no file
        if not texts or not p["license"]:
            raise PackError("the crate %s %s has no licence text" % (p["name"], p["version"]))
        crates.append({"name": p["name"], "version": p["version"],
                       "license": p["license"].replace("/", " OR "), "linked": linked[ident],
                       "purl": "pkg:cargo/%s@%s" % (p["name"], p["version"]),
                       "sha256": sums.get((p["name"], p["version"])), "texts": texts})
    return crates


def merge_crates(lists):
    """One list of several; a crate that one of them links counts as linked."""
    found = {}
    for crate in (c for crates in lists for c in crates):
        key = crate["name"], crate["version"]
        if key not in found or crate["linked"]:
            found[key] = crate
    return list(found.values())


def runtime_parts(sysroot, zig, tools):
    """What the compiler links into the binary beside the crates."""
    rust = sysroot / "share" / "doc" / "rust" / "licenses"
    parts = [("Rust standard library", tools["rustc"].split()[1], "MIT OR Apache-2.0",
              [rust / "MIT.txt", rust / "Apache-2.0.txt"]),
             ("LLVM libunwind (from zig)", tools["zig"], "Apache-2.0 WITH LLVM-exception",
              [zig / "lib" / "libunwind" / "LICENSE.TXT"])]
    out = []
    for name, version, licence, files in parts:
        for path in files:
            if not path.is_file():
                raise PackError("no licence text for the %s: %s is missing" % (name, path))
        out.append({"name": name, "version": version, "license": licence, "linked": True, "purl": None,
                    "sha256": None, "texts": [f.read_text(encoding="utf-8").strip("\n") for f in files]})
    return out


# --- the binaries -----------------------------------------------------------

def read_elf(data):
    """(e_machine, [needed library], [symbol version]) of a 64-bit
    little-endian ELF file, read from its dynamic segment."""
    if data[:6] != b"\x7fELF\x02\x01":
        raise PackError("not a 64-bit little-endian ELF file")
    try:
        machine, = struct.unpack_from("<H", data, 18)
        phoff, = struct.unpack_from("<Q", data, 32)
        phsize, phnum = struct.unpack_from("<HH", data, 54)
        loads, dynamic = [], None
        for i in range(phnum):
            kind, _, offset, vaddr, _, size = struct.unpack_from("<IIQQQQ", data, phoff + i * phsize)
            if kind == 1:
                loads.append((vaddr, offset, size))
            elif kind == 2:
                dynamic = (offset, size)
        if dynamic is None:
            raise PackError("the ELF file has no dynamic segment")

        def at(address):
            for vaddr, offset, size in loads:
                if vaddr <= address < vaddr + size:
                    return address - vaddr + offset
            raise PackError("damaged ELF file")

        needed, tags = [], {}
        for pos in range(dynamic[0], dynamic[0] + dynamic[1], 16):
            tag, value = struct.unpack_from("<QQ", data, pos)
            if tag == 0:
                break
            if tag == 1:
                needed.append(value)
            else:
                tags[tag] = value
        strings = at(tags[5])

        def name(offset):
            return data[strings + offset:data.index(b"\0", strings + offset)].decode("ascii")

        versions = []
        if 0x6FFFFFFE in tags:  # DT_VERNEED, DT_VERNEEDNUM
            pos = at(tags[0x6FFFFFFE])
            for _ in range(tags[0x6FFFFFFF]):
                _, count, _, aux, following = struct.unpack_from("<HHIII", data, pos)
                sub = pos + aux
                for _ in range(count):
                    _, _, _, text, step = struct.unpack_from("<IHHII", data, sub)
                    versions.append(name(text))
                    sub += step
                pos += following
        return machine, [name(n) for n in needed], versions
    except (struct.error, KeyError, ValueError):
        raise PackError("damaged ELF file")


def check_binary(data):
    """(highest glibc version, needed libraries); refuses a binary that does
    not run on x86_64 with glibc 2.28."""
    machine, needed, versions = read_elf(data)
    if machine != 62:
        raise PackError("not built for x86_64 (ELF machine %d)" % machine)
    highest = (0,)
    for version in versions:
        if version.startswith("GLIBC_"):
            if not re.match(r"GLIBC_\d+(\.\d+)+$", version):
                raise PackError("needs the private symbol version " + version)
            highest = max(highest, tuple(int(n) for n in version[6:].split(".")))
    if highest > tuple(int(n) for n in GLIBC.split(".")):
        raise PackError("needs glibc %s, the target has %s" % (".".join(map(str, highest)), GLIBC))
    foreign = sorted(set(needed) - SYSTEM_LIBS)
    if foreign:
        raise PackError("needs %s, which is not part of glibc" % ", ".join(foreign))
    return ".".join(map(str, highest)), needed


#: binaries: those for one Python version, then programs, with python None
Core = namedtuple("Core", "files binaries crates tools")


def installed_path(source):
    """Where a library or program of a source archive is in an install archive."""
    return "lib/" + "/".join(source.split("/")[-2:])


def read_core(folder, tree, pythons, names=("console_ui",)):
    """The binaries of the modules *names* for *pythons*, from the wheels in
    *folder*. Refuses wheels that were built from another rust/ tree or
    changed since."""
    folder = Path(folder)
    again = "; build again (without --skip-build)"
    if not (folder / "BUILD.json").is_file():
        raise PackError("no finished build in %s%s" % (folder, again))
    stamp = json.loads((folder / "BUILD.json").read_text(encoding="utf-8"))
    if stamp["rust_tree"] != tree:
        raise PackError("the wheels were built from another version of rust/ (tree %s, the commit has %s)%s"
                        % (stamp["rust_tree"][:12], tree[:12], again))

    def checked(name):
        path = folder / name
        data = path.read_bytes() if path.is_file() else None
        if data is None or sha256(data) != stamp["files"][name]:
            raise PackError("%s is missing or not the one that was built%s" % (name, again))
        return data

    files, binaries = {}, []

    def add(path, data, version):
        if files.setdefault(path, data) != data:
            raise PackError("%s differs between the wheels" % path)
        if data[:4] != b"\x7fELF":
            return
        try:
            glibc, needed = check_binary(data)
        except PackError as e:
            raise PackError("%s: %s" % (path, e))
        binaries.append({"path": path, "python": version, "size": len(data),
                         "sha256": sha256(data), "glibc": glibc, "needed": needed})

    def wheel(crate, tag, what):
        found = [n for n in stamp["files"] if n.startswith(crate + "/") and n.endswith(".whl") and tag in n]
        if len(found) != 1:
            raise PackError("no wheel of %s%s%s" % (crate, what, again))
        with zipfile.ZipFile(io.BytesIO(checked(found[0]))) as z:
            return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}

    built = [MODULES[n] for n in names if MODULES[n].library]
    for version in pythons:
        for crate, library, source in (m.library for m in built):
            inside = {n: d for n, d in wheel(crate, "-cp%s-" % version.replace(".", ""),
                                             " for Python " + version).items() if n.startswith(library + "/")}
            if not any(n.endswith(".so") for n in inside):
                raise PackError("the wheel of %s for Python %s holds no .so file" % (crate, version))
            for name, data in sorted(inside.items()):
                # a library inside a program needs no package around it
                if name.endswith(".so") or source.startswith(library + "/"):
                    add(installed_path(source).rsplit("/", 1)[0] + name[len(library):], data, version)
    for crate, program, source in (m.helper for m in built if m.helper):
        found = [d for n, d in wheel(crate, "", "").items() if n.endswith("/scripts/" + program)]
        if len(found) != 1:
            raise PackError("the wheel of %s holds no program %s" % (crate, program))
        add(installed_path(source), found[0], None)
    crates = json.loads(checked("CRATES.json").decode("ascii"))
    return Core(files, binaries, merge_crates([crates[n] for n in names if MODULES[n].library]), stamp["tools"])


def check_abi(commit, names):
    """The Python side of a module and its binary carry the same number.
    console_ui drops an accelerator with another one without a word."""
    for number, *paths in (MODULES[n].abi for n in names if MODULES[n].abi):
        same_number(number, committed(commit, *paths), paths)


def same_number(number, source, paths):
    pattern = rb"^(?:pub const )?%s(?:: u32)? = (\d+)" % number.encode("ascii")
    found = [re.search(pattern, source[p], re.M) for p in paths]
    if None in found or found[0].group(1) != found[1].group(1):
        raise PackError("%s differs between %s and %s" % (number, *paths))


# --- published packages -----------------------------------------------------

#: files      {archive path: bytes}, without the binaries
#: versions   {module: version}
#: facts      where it is from, for MANIFEST.json
#: libraries  {module: version of its Rust part}; None: the module's own
Origin = namedtuple("Origin", "files versions when release facts libraries")
#: one downloaded wheel
Wheel = namedtuple("Wheel", "name version file sha256 when files")


def from_commit(commit, names):
    versions, when, release = describe(commit, names)
    return Origin(module_files(commit, names), versions, when, release,
                  {"commit": commit, "commit_time": iso_time(when)}, None)


def iso_time(when):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def safe_path(path, where):
    """*path* from a downloaded package, or PackError when it could leave the
    folder it is unpacked into."""
    if "\\" in path or ":" in path or "\0" in path or {"", ".", ".."}.intersection(path.split("/")):
        raise PackError("%s holds the unsafe path %r" % (where, path))
    return path


def read_wheel(path):
    """A Wheel; its name is the one of the module or of the Rust core."""
    data = path.read_bytes()
    name, version = path.name.split("-")[:2]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {safe_path(i.filename, path.name): z.read(i) for i in z.infolist() if not i.is_dir()}
        when = max(calendar.timegm(i.date_time + (0, 0, 0)) for i in z.infolist())
    return Wheel(name, version, path.name, sha256(data), when, files)


def download(index, names, pythons):
    """{Python version: {name: Wheel}} of the newest packages on *index* that
    fit together. pip picks them, checks their hashes and runs none of their
    code. Nothing but our own packages is let through: on an index anybody can
    register a name."""
    with tempfile.TemporaryDirectory() as folder:
        running = []
        for version in pythons:
            cmd = [sys.executable, "-m", "pip", "--isolated", "download", "--quiet", "--disable-pip-version-check",
                   "--no-cache-dir", "--only-binary", ":all:", "--implementation", "cp", "--python-version", version,
                   "--platform", "manylinux_%s_%s" % (GLIBC.replace(".", "_"), MACHINE),
                   "--index-url", INDEXES[index] + "/simple/", "--dest", os.path.join(folder, version)]
            cmd += ["--pre"] if index == "testpypi" else []
            running.append((version, subprocess.Popen(cmd + [n.replace("_", "-") for n in names],
                                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)))
        said = [(version, p.communicate()[0].decode("utf-8", "replace").strip(), p.returncode)
                for version, p in running]
        for version, text, code in said:
            if code:
                raise PackError("%s does not have what is needed for Python %s:\n%s" % (index, version, text))
        found = {v: {w.name: w for w in map(read_wheel, sorted(Path(folder, v).iterdir()))} for v in pythons}
    for version, wheels in found.items():
        if set(wheels) != set(names):
            raise PackError("%s gave other packages than asked for: %s"
                            % (index, ", ".join(sorted(set(wheels) ^ set(names)))))
        for name, wheel in wheels.items():
            if wheel.version != found[pythons[0]][name].version:
                raise PackError("%s has %s %s for Python %s, and %s for %s" % (
                    index, name, wheel.version, version, found[pythons[0]][name].version, pythons[0]))
            if index == "pypi" and not re.match(r"\d+(\.\d+)*(\.post\d+)?$", wheel.version):
                raise PackError("pypi has no release of %s, only the pre-release %s" % (name, wheel.version))
    return found


def read_sdist(index, name, version):
    """(sha256, {path: bytes}) of a published source archive. It is only read:
    pip would run its build code."""
    with urllib.request.urlopen("%s/pypi/%s/%s/json" % (INDEXES[index], name.replace("_", "-"), version),
                                timeout=60) as answer:
        found = [u for u in json.loads(answer.read().decode("utf-8"))["urls"] if u["packagetype"] == "sdist"]
    if len(found) != 1:
        raise PackError("%s has no source archive of %s %s; the licences of its crates are read from it"
                        % (index, name, version))
    with urllib.request.urlopen(found[0]["url"], timeout=60) as answer:
        data = answer.read()
    if sha256(data) != found[0]["digests"]["sha256"]:
        raise PackError("%s is not the file %s lists" % (found[0]["filename"], index))
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return sha256(data), {safe_path(m.name, found[0]["filename"]).split("/", 1)[1]: tar.extractfile(m).read()
                              for m in tar if m.isfile() and "/" in m.name}


def published_files(wheels, names):
    """{archive path: bytes} of the modules *names*, without the binaries."""
    files = {}
    for name in names:
        info = "%s-%s.dist-info/" % (name, wheels[name].version)
        for path, data in wheels[name].files.items():
            parts = path.split("/")
            if parts[0] == name and not SKIP_DIRS.intersection(parts) and parts[-1] not in SKIP_FILES \
                    and data[:4] != b"\x7fELF":
                files["lib/" + path] = data
        for text in ("COPYING", "COPYING.LESSER"):
            files[text] = wheels[name].files[info + "licenses/" + text]
        # the text of the package's page is its README
        readme = wheels[name].files[info + "METADATA"].replace(b"\r\n", b"\n").partition(b"\n\n")[2]
        if name != "console_ui" and readme.strip():
            files["docs/%s/README.md" % name] = readme
    return files


def published_core(found, names, crates):
    """The Core of the downloaded wheels; *crates*: see read_core()."""
    files, binaries, rustc = {}, [], set()
    for version, wheels in found.items():
        for name in (n for n in names if MODULES[n].library):
            package = CORE if name == "console_ui" else name
            engines = 0
            for path, data in sorted(wheels[package].files.items()):
                binary = data[:4] == b"\x7fELF"
                if not path.startswith(package + "/") or not (binary or package == CORE):
                    continue
                if files.setdefault("lib/" + path, data) != data:
                    raise PackError("%s differs between the wheels" % path)
                if not binary:
                    continue
                try:
                    glibc, needed = check_binary(data)
                except PackError as e:
                    raise PackError("%s: %s" % (path, e))
                engine = path.endswith(".so")
                engines += engine
                rustc.update(re.findall(rb"rustc version (\d[\w.]* \([^)]*\))", data))
                entry = {"path": "lib/" + path, "python": version if engine else None, "size": len(data),
                         "sha256": sha256(data), "glibc": glibc, "needed": needed}
                if entry not in binaries:
                    binaries.append(entry)
            if engines != 1:
                raise PackError("%s holds %d libraries, not one" % (wheels[package].file, engines))
            helper = MODULES[name].helper
            if helper and installed_path(helper[2]) not in files:
                raise PackError("%s does not hold the program %s" % (wheels[package].file, helper[1]))
    binaries.sort(key=lambda b: b["python"] is None)
    tools = {"rustc": "rustc " + " / ".join(sorted(r.decode("ascii") for r in rustc))} if rustc else {}
    return Core(files, binaries, crates, tools)


def published(index, names, pythons, rust, distro=None):
    """(Origin, Core or None) of the newest packages on *index*."""
    print("asking %s for %s" % (INDEXES[index], ", ".join(names)), flush=True)
    libraries = {n: CORE if n == "console_ui" else n for n in names if MODULES[n].library} if rust else {}
    found = download(index, names + ([CORE] if rust else []), pythons if rust else pythons[:1])
    first = found[next(iter(found))]
    used = sorted({w.file: w for wheels in found.values() for w in wheels.values()}.values(), key=lambda w: w.file)
    facts = {"index": INDEXES[index], "packages": [
        {"name": w.name, "version": w.version, "file": w.file, "sha256": w.sha256} for w in used]}
    versions = {n: first[n].version for n in names}
    core = None
    if rust:
        export = {}
        for name, package in libraries.items():
            digest, sdist = read_sdist(index, package, first[package].version)
            check_published_abi(name, first[name], sdist)
            export.update({name + "/" + p: d for p, d in sdist.items()})
            facts["packages"].append({"name": package, "version": first[package].version,
                                      "file": "source archive, for the licences", "sha256": digest})
        core = published_core(found, names, [])
        export["tools.json"] = to_json(core.tools)
        on_linux(distro, "read-crates", tar_bytes("", export, 0), *libraries)
        result = OUT / "crates.json"
        try:
            core = core._replace(crates=json.loads(result.read_text(encoding="ascii")))
        finally:
            result.unlink()
    # The time is the one of the newest file in the wheels; maturin writes 1980.
    # The name says which versions are inside: programs have releases of their own.
    mark = sha256(to_json([[w.name, w.version] for w in first.values()]))[:7]
    return Origin(published_files(first, names), versions, max(w.when for w in used),
                  "%s-%s-%s" % (versions["console_ui"], index, mark), facts,
                  {n: first[p].version for n, p in libraries.items()}), core


def check_published_abi(name, wheel, sdist):
    """check_abi() for a published package."""
    number, python, rust = MODULES[name].abi
    inside = {n[len("rust/"):] if n.startswith("rust/") else n: d for n, d in sdist.items()}
    source = {python: wheel.files.get(name + "/" + python.split(name + "/", 1)[1], b""),
              rust: inside.get(rust[len("rust/"):], b"")}
    same_number(number, source, (python, rust))


def read_crates(*names):
    """The part of published() that runs on Linux: writes OUT/crates.json."""
    work, _, env = unpack_export("read-crates")

    def ask(*cmd):
        # not in the folder of the downloaded files: cargo reads its config
        # and rustup its toolchain file from the current folder
        return subprocess.check_output(cmd, cwd=Path.home(), env=env).decode("utf-8")

    tools = json.loads((work / "tools.json").read_text(encoding="ascii"))
    ziglang = importlib.util.find_spec("ziglang")
    if ziglang is None:
        raise PackError("no ziglang here: python3 -m pip install --user ziglang")
    zig = os.path.dirname(ziglang.origin)
    lists = [runtime_parts(Path(ask("rustc", "--print", "sysroot").strip()), Path(zig),
                           {"rustc": tools.get("rustc", "rustc unknown"), "zig": "unknown"})]
    for name in names:
        rust = work / name / "rust" if (work / name / "rust").is_dir() else work / name
        cmd = ["cargo", "metadata", "--format-version", "1", "--filter-platform", TARGET,
               "--manifest-path", str(rust / "Cargo.toml")]
        before = locked((rust / "Cargo.lock").read_text(encoding="utf-8"))
        ask(*cmd)  # takes the crates of members that are not in the archive out of Cargo.lock
        lock = (rust / "Cargo.lock").read_text(encoding="utf-8")
        for crate, checksum in locked(lock).items():
            if before.get(crate, "") != checksum:
                raise PackError("%s %s is not in the Cargo.lock of the source archive" % crate)
        lists.append(collect_crates(json.loads(ask(*cmd, "--locked")), MODULES[name].library[0], lock))
    (OUT / "crates.json").write_bytes(to_json(merge_crates(lists)))
    shutil.rmtree(work)


# --- the source archive -----------------------------------------------------

CARGO_CONFIG = b"""# Every crate comes from vendor/, none from the network.
[source.crates-io]
replace-with = "vendored-sources"

[source.vendored-sources]
directory = "vendor"

[net]
offline = true
"""


def workspace(manifest, crates):
    """rust/Cargo.toml with only the members *crates*."""
    found = re.findall(r"^members = \[([^\]]*)\]", manifest, re.M)
    if len(found) != 1:
        raise PackError("no list of members in rust/Cargo.toml")
    unknown = sorted(set(crates) - set(re.findall(r'"([^"]+)"', found[0])))
    if unknown:
        raise PackError("rust/Cargo.toml has no member %s" % ", ".join(unknown))
    return manifest.replace("[%s]" % found[0], "[%s]" % ", ".join('"%s"' % c for c in crates), 1)


def rust_files(commit, names):
    """{path: bytes} of rust/ with the crates of the modules *names* only.
    Cargo.lock is still the one of the whole workspace."""
    crates = [c for name in names for c in MODULES[name].crates]
    files = committed(commit, "rust/Cargo.toml", "rust/Cargo.lock", *("rust/" + c for c in crates))
    files = {p: d for p, d in files.items() if p.rsplit("/", 1)[1] not in SOURCE_SKIP_FILES}
    files["rust/Cargo.toml"] = workspace(files["rust/Cargo.toml"].decode("utf-8"), crates).encode("utf-8")
    return files


def locked(lock):
    """{(name, version): checksum} of a Cargo.lock; None for our own crates."""
    out = {}
    for block in lock.split("[[package]]\n")[1:]:
        values = dict(re.findall(r'^(name|version|checksum) = "([^"]+)"$', block, re.M))
        out[values["name"], values["version"]] = values.get("checksum")
    return out


def vendor(commit, names, distro=None):
    """({path: bytes} of rust/ with vendor/ and the Cargo.lock that belongs to
    it, the oldest rustc that will do)."""
    files = rust_files(commit, names)
    on_linux(distro, "vendor-crates", tar_bytes("", files, 0))
    result = OUT / "vendored.tar"
    try:
        with tarfile.open(result) as tar:
            made = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    finally:
        result.unlink()
    oldest = made.pop("RUST_VERSION").decode("ascii")
    check_vendored(made, locked(files["rust/Cargo.lock"].decode("utf-8")))
    files.update(made)
    files["rust/.cargo/config.toml"] = CARGO_CONFIG
    return files, oldest


def vendor_crates():
    """The part of vendor() that runs on Linux: writes OUT/vendored.tar."""
    work, _, env = unpack_export("vendor-crates")
    rust = work / "rust"

    def cargo(*args):
        return subprocess.check_output(("cargo",) + args, cwd=rust, env=env).decode("utf-8")

    # takes the crates of the other members out of Cargo.lock, and nothing else
    cargo("metadata", "--format-version", "1")
    cargo("vendor", "--quiet", "--locked", "vendor")
    metadata = json.loads(cargo("metadata", "--locked", "--format-version", "1"))
    versions = [p["rust_version"] for p in metadata["packages"] if p.get("rust_version")]
    oldest = max(versions, key=lambda v: [int(n) for n in v.split(".")])
    files = {"RUST_VERSION": oldest.encode("ascii"), "rust/Cargo.lock": (rust / "Cargo.lock").read_bytes()}
    here = os.fsencode(str(Path.home())) + b"/"
    for path in (rust / "vendor").rglob("*"):
        if path.is_symlink():
            raise PackError("%s is a link" % path)
        if path.is_file():
            files[path.relative_to(work).as_posix()] = data = path.read_bytes()
            if here in data:
                raise PackError("%s holds a path of this machine" % path)
    (OUT / "vendored.tar").write_bytes(tar_bytes("", files, 0))
    shutil.rmtree(work)


def check_vendored(files, lock):
    """The crates are those of the commit's Cargo.lock, unchanged: cargo holds
    every file against the hashes beside it, and those of a crate against the
    checksum in Cargo.lock."""
    ours = locked(files["rust/Cargo.lock"].decode("utf-8"))
    for crate, checksum in ours.items():
        if lock.get(crate, "") != checksum:
            raise PackError("%s %s is not in the Cargo.lock of the commit" % crate)
    found = set()
    for path in [p for p in files if re.match(r"rust/vendor/[^/]+/\.cargo-checksum\.json$", p)]:
        listed = json.loads(files[path].decode("utf-8"))
        folder = path[:-len(".cargo-checksum.json")]
        found.add(listed["package"])
        there = {p[len(folder):] for p in files if p.startswith(folder) and p != path}
        wrong = there.symmetric_difference(listed["files"])
        wrong.update(p for p in there & set(listed["files"]) if sha256(files[folder + p]) != listed["files"][p])
        if wrong:
            raise PackError("%s%s is not as its author published it" % (folder, min(wrong)))
    if found != {c for c in ours.values() if c}:
        raise PackError("rust/vendor does not hold the crates of Cargo.lock")


def source_files(commit, names):
    """{path: bytes}: the Python source and the tests, laid out as in the repository."""
    wanted = [path for name in names for path in MODULES[name].source]
    files = {}
    for path, data in committed(commit, *wanted).items():
        folders, name = path.split("/")[:-1], path.split("/")[-1]
        if SOURCE_SKIP_DIRS.intersection(folders) or name in SOURCE_SKIP_FILES or name.startswith("_core."):
            continue
        if folders == ["tests"] and (name.startswith("test_demo_") or SOURCE_SKIP_TEST.search(data)):
            continue
        files[path] = data
    return files


def fill(text, values):
    """Put *values* in the place of the "@NAME@" of a template."""
    for name, value in values.items():
        text = text.replace("@%s@" % name, value)
    left = re.search(r"@[A-Z_]+@", text)
    if left:
        raise PackError("nothing to put in the place of " + left.group(0))
    return text


def shipped_tools(tree):
    """The tools that built the wheels in WHEELS; None when those are of
    another rust/ tree."""
    try:
        stamp = json.loads((WHEELS / "BUILD.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return stamp["tools"] if stamp["rust_tree"] == tree else None


def pack_source(commit, chosen, names, templates, out, rust, oldest, tools):
    """Write the source archive; *rust* and *oldest* come from vendor()."""
    versions, when, release = describe(commit, names)
    top = "conui-%s-%s-source" % (release, label(chosen))
    files = source_files(commit, names)
    files.update(rust)
    files.update(committed(commit, "COPYING", "COPYING.LESSER"))
    files.update(templates)
    built = ["- %s: %s" % (name, version) for name, version in sorted((tools or {}).items())]
    files["BUILDING.md"] = fill(templates["BUILDING.md"].decode("utf-8"), {
        "RELEASE": release, "TARGET": TARGET, "GLIBC": GLIBC, "OLDEST_RUST": oldest,
        "TOOLS": "\n".join(built) or "- no binaries of this release were built"}).encode("utf-8")
    libraries = [":".join(MODULES[n].library) for n in names if MODULES[n].library]
    helpers = [":".join(MODULES[n].helper) for n in names if MODULES[n].helper]
    files["PACKAGE"] = package(release=release, modules=" ".join(names), libraries=" ".join(libraries),
                               helpers=" ".join(helpers))
    # The crates of other authors stay as they are, addresses included.
    check_leaks({p: d for p, d in files.items() if not p.startswith("rust/vendor/")})
    return write_archive(top, files, when, out, ["modules  " + listing(versions), "Rust     source, %d crates"
                         % sum(p.endswith("/.cargo-checksum.json") for p in files)])


# --- the archive ------------------------------------------------------------

def components(top, release, when, versions, core, libraries=None):
    """The component list in CycloneDX form. *libraries*: the versions of the
    Rust parts, where they are not those of their modules."""
    libraries = libraries or versions

    def part(kind, name, version, licence, **more):
        return dict({"type": kind, "name": name, "version": version,
                     "licenses": [{"expression": licence}]}, **more)

    ours = "LGPL-3.0-or-later"
    parts = [part("library" if n == "console_ui" else "application", n, v, ours) for n, v in versions.items()]
    if core:
        for name in (n for n in versions if MODULES[n].library):
            parts.append(part("library", CORE if name == "console_ui" else MODULES[name].library[0],
                              libraries[name], ours))
            if MODULES[name].helper:
                parts.append(part("application", MODULES[name].helper[0], libraries[name], ours))
        for c in core.crates:
            more = {"scope": "required" if c["linked"] else "excluded"}
            if not c["linked"]:
                more["description"] = "used while building, not part of the binary"
            if c["purl"]:
                more["purl"] = c["purl"]
            if c["sha256"]:
                more["hashes"] = [{"alg": "SHA-256", "content": c["sha256"]}]
            parts.append(part("library", c["name"], c["version"], c["license"], **more))
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"timestamp": when, "component": {"type": "application", "name": top, "version": release}},
            "components": parts}


def third_party(crates):
    """The licence texts of the crates; a text that several share is printed once."""
    texts = {}
    for c in crates:
        for text in c["texts"]:
            texts.setdefault(text, []).append("%s %s" % (c["name"], c["version"]))
    lines = ["Third-party code in the compiled files of this package", "",
             "Linked into the binaries:", ""]
    lines += ["  %s %s: %s" % (c["name"], c["version"], c["license"]) for c in crates if c["linked"]]
    lines += ["", "Used while building, not part of the binaries:", ""]
    lines += ["  %s %s: %s" % (c["name"], c["version"], c["license"]) for c in crates if not c["linked"]]
    for text, users in texts.items():
        lines += ["", "=" * 78, "Licence text of:"] + ["  " + u for u in users] + ["=" * 78, "", text]
    return ("\n".join(lines) + "\n").encode("utf-8")


def check_leaks(files, public=False):
    """Refuse a private path or address; only name it when the file is *public* already."""
    for path in sorted(files):
        rule = LEAK_BINARY if files[path][:4] == b"\x7fELF" else LEAK_TESTS if "tests" in path.split("/") else LEAK
        found = rule.search(files[path])
        if found:
            text = "%s holds a private path or address: %r" % (path, found.group(0).decode("latin-1"))
            if not public:
                raise PackError(text)
            print("warning: %s (published like this)" % text)


def tar_bytes(top, files, when):
    """A tar: sorted, owner 0:0, every time *when*."""
    helpers = {installed_path(m.helper[2]) for m in MODULES.values() if m.helper}
    folders = {""} if top else set()
    for path in files:
        parts = path.split("/")[:-1]
        folders.update("/".join(parts[:i + 1]) for i in range(len(parts)))
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path in sorted(folders | set(files)):
            info = tarfile.TarInfo((top + "/" + path).strip("/"))
            info.mtime = when
            if path in files:
                info.size = len(files[path])
                info.mode = 0o755 if path.endswith(".sh") or path in helpers else 0o644
                tar.addfile(info, io.BytesIO(files[path]))
            else:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
    return raw.getvalue()


def label(chosen):
    """console_ui is in every archive, so it is in the name only when it is alone."""
    return "-".join([n for n in chosen if n != "console_ui"] or chosen)


def listing(versions):
    return ", ".join("%s %s" % item for item in versions.items())


def describe(commit, names):
    """({module: version}, time of the commit, release name)"""
    where = {name: MODULES[name].version for name in names}
    source = committed(commit, *where.values())
    versions = {name: find_version(source[path].decode("utf-8"), path) for name, path in where.items()}
    when = int(git_text("show", "-s", "--format=%ct", commit))
    return versions, when, "%s-%s" % (versions["console_ui"], commit[:7])


def package(**values):
    """PACKAGE: what the scripts in the archive have to know."""
    return "".join("%s=%s\n" % item for item in values.items()).encode("ascii")


def write_archive(top, files, when, out, summary):
    """Add SHA256SUMS to *files* and write TOP.tar.gz and its .sha256 into
    *out*; returns the archive path."""
    files["SHA256SUMS"] = "".join("%s  %s\n" % (sha256(files[p]), p) for p in sorted(files)).encode("utf-8")
    packed = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=packed, mode="wb", compresslevel=9, mtime=0) as z:
        z.write(tar_bytes(top, files, when))
    data = packed.getvalue()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    target = out / (top + ".tar.gz")
    if target.exists() and target.read_bytes() != data:
        print("note: replaces an archive of the same name with other content")
    target.write_bytes(data)
    (out / (target.name + ".sha256")).write_bytes(("%s  %s\n" % (sha256(data), target.name)).encode("ascii"))
    print(target)
    for line in summary + ["files    %d" % len(files), "size     %d KiB" % (len(data) // 1024),
                           "sha256   %s" % sha256(data)]:
        print("  " + line)
    return target


def pack(commit, chosen, names, templates, out, core=None, origin=None):
    """Write one install archive and its .sha256 into *out*; returns the
    archive path. *origin*: published packages, instead of *commit*."""
    public = origin is not None
    origin = origin or from_commit(commit, names)
    files, versions, when, release = dict(origin.files), origin.versions, origin.when, origin.release
    stamp = iso_time(when)
    top = "conui-%s-%s-%s" % (release, label(chosen), "rust-linux-" + MACHINE if core else "py")
    downloaded = (set(files) | set(core.files if core else ())) - set(templates)
    files.update(templates)
    if not public:
        files.update(committed(commit, "COPYING", "COPYING.LESSER"))
    pythons = [v for v in PYTHONS if v in {b["python"] for b in core.binaries}] if core else []
    if core:
        files.update(core.files)
        files["THIRD-PARTY.txt"] = third_party(core.crates)
    files["PACKAGE"] = package(release=release, modules=" ".join(names), rust="yes" if core else "no",
                               pythons=" ".join(pythons), glibc=GLIBC if core else "",
                               machine=MACHINE if core else "")
    files["COMPONENTS.json"] = to_json(components(top, release, stamp, versions, core, origin.libraries))
    files["MANIFEST.json"] = to_json({
        "name": top, "release": release, **(dict(origin.facts, installer_commit=commit) if public else origin.facts),
        "modules": [{"name": n, "version": v} for n, v in versions.items()],
        "python_minimum": PYTHONS[0], "rust": bool(core),
        "target": {"system": "linux", "machine": MACHINE, "glibc_minimum": GLIBC, "pythons": pythons}
                  if core else None,
        "build_tools": core.tools if core else None,
        "binaries": core.binaries if core else []})
    # The licence texts of other authors stay as they are, addresses included.
    check_leaks({p: d for p, d in files.items() if p != "THIRD-PARTY.txt" and not (public and p in downloaded)})
    if public:
        check_leaks({p: files[p] for p in downloaded}, True)
    summary = ["modules  " + listing(versions)]
    if core:
        summary.append("Rust     Python %s; glibc %s or newer, %s" % (", ".join(pythons), GLIBC, MACHINE))
    return write_archive(top, files, when, out, summary)


# --- the check ----------------------------------------------------------------

def linux_path(path, distro):
    """*path* as the Linux side sees it."""
    if os.name != "nt":
        return str(path)
    done = subprocess.run(linux_command(distro, "wslpath", "-a", path.as_posix()), stdout=subprocess.PIPE)
    return done.stdout.decode("utf-8").strip() if done.returncode == 0 else path.as_posix()


def check_archives(archives, distro=None):
    """Run CHECK on every archive, all at the same time. One that fails is
    renamed, with its .sha256, to *.FAILED."""
    print("checking %d archives (%s)" % (len(archives), CHECK), flush=True)
    running = [(path, subprocess.Popen(
        linux_command(distro, "sh", CHECK, linux_path(path.resolve(), distro)), cwd=REPO,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)) for path in archives]
    failed = []
    encoding = sys.stdout.encoding or "utf-8"
    for path, check in running:
        said = check.communicate()[0].decode("utf-8", "replace")
        if check.returncode:
            for old in (path, path.with_name(path.name + ".sha256")):
                old.replace(old.with_name(old.name + ".FAILED"))
            failed.append(path.name + ".FAILED")
        print("%s: %s" % (path.name, "FAILED" if check.returncode else "passed"))
        for line in said.splitlines():
            # the text of a screen may hold signs this console does not have
            print("  " + line.encode(encoding, "replace").decode(encoding), flush=True)
    if failed:
        raise PackError("the check failed; do not deliver " + ", ".join(failed))


def choose_folder(path):
    """Take the programs from the checkout *path* from now on."""
    global FOLDER
    FOLDER = Path(path)
    if not FOLDER.is_dir():
        raise PackError("no folder %s; --from takes a folder, %s" % (path, " or ".join(INDEXES)))
    try:
        FOLDER = Path(git_text("rev-parse", "--show-toplevel"))
    except PackError:
        raise PackError("%s is not a git checkout" % path)
    if not (FOLDER / "console_ui" / "__init__.py").is_file():
        raise PackError("%s is not a checkout of console_ui" % path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--modules", required=True, metavar="A,B", help="what to pack: " + ", ".join(MODULES))
    ap.add_argument("--rust", required=True, choices=("yes", "no", "both"),
                    help="with the compiled Rust parts, without them, or one archive of each")
    ap.add_argument("--pythons", default=",".join(PYTHONS), metavar="3.9,3.12",
                    help="CPython versions the binaries are packed for (default: all of %(default)s)")
    ap.add_argument("--from", dest="origin", default=str(REPO), metavar="FOLDER|pypi|testpypi",
                    help="a checkout, the newest release on pypi.org, or the newest version on test.pypi.org, "
                         "pre-releases included (default: %(default)s)")
    ap.add_argument("--commit", help="the commit of the checkout to pack (default: HEAD)")
    ap.add_argument("--skip-build", action="store_true", help="reuse the wheels of the last build")
    ap.add_argument("--source", action="store_true",
                    help="also an archive with the source, the tests and all crates, to build from without a network")
    ap.add_argument("--no-check", action="store_true", help="do not try the archives out after packing")
    ap.add_argument("--out", type=Path, default=OUT, metavar="DIR", help="default: dist/linux-pack")
    ap.add_argument("--distro", help="WSL distribution for build and check (default: the default one)")
    ap.add_argument("--allow-uncommitted-templates", action="store_true",
                    help="take installer files the commit does not hold from the working tree")
    args = ap.parse_args(argv)
    kinds = {"yes": [True], "no": [False], "both": [False, True]}[args.rust]
    chosen, names = resolve(args.modules.split(","))
    pythons = parse_pythons(args.pythons)
    for note in notes(chosen):
        print("note:", note)
    for rust in kinds:
        check_choice(chosen, rust)
    index = args.origin if args.origin in INDEXES else None
    choose_folder(REPO if index else args.origin)
    if index:
        for option, given in (("--source", args.source), ("--commit", args.commit), ("--skip-build", args.skip_build)):
            if given:
                raise PackError("%s needs a folder, not --from %s" % (option, index))
    try:
        commit = git_text("rev-parse", "--verify", (args.commit or "HEAD") + "^{commit}")
    except PackError:
        raise PackError("no commit %r in %s" % (args.commit or "HEAD", FOLDER))
    templates = read_templates(commit, args.allow_uncommitted_templates)
    if args.source:
        source_templates = read_templates(commit, args.allow_uncommitted_templates, SOURCE_TEMPLATES, ())
    warn_uncommitted(commit, [] if index else names, not index and True in kinds, args.source)
    core = origin = None
    if index:
        origin, core = published(index, names, pythons, True in kinds, args.distro)
        print("note: SECURITY-REVIEW.md is the one of commit %s; read it against the published versions" % commit[:7])
    tree = git_text("rev-parse", commit + ":rust")
    if True in kinds and not index:
        check_abi(commit, names)
        if not args.skip_build:
            build(commit, tree, names, args.distro)
        core = read_core(WHEELS, tree, pythons, names)
    archives = [pack(commit, chosen, names, templates, args.out, core if rust else None, origin)
                for rust in kinds]
    if args.source:
        rust, oldest = vendor(commit, names, args.distro)
        archives.append(pack_source(commit, chosen, names, source_templates, args.out, rust, oldest,
                                    shipped_tools(tree)))
    if args.no_check:
        print("NOT CHECKED (--no-check): " + ", ".join(path.name for path in archives))
    else:
        check_archives(archives, args.distro)


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["build-wheels"]:
            build_wheels(*sys.argv[2:])
        elif sys.argv[1:2] == ["vendor-crates"]:
            vendor_crates()
        elif sys.argv[1:2] == ["read-crates"]:
            read_crates(*sys.argv[2:])
        else:
            main()
    except PackError as error:
        sys.exit("pack_linux: %s" % error)
