"""The crates compiled into each Rust module, and their licence texts.

    python tools/rust_licenses.py                           list crates and licences
    python tools/rust_licenses.py wheels DIR --module NAME  put the texts into the wheels
    python tools/rust_licenses.py --check                   licences and README counts
    python tools/rust_licenses.py --write                   write the README blocks anew

The list comes from `cargo metadata --locked --offline`, filtered to the
platform: the lock file alone does not tell a dev-dependency from a normal one,
or one platform from another, and the licence files are in the crates' own
folders of the cargo registry, which metadata names. Counted are the normal
and build dependencies of the module's crates, no dev-dependencies, and of
those only what `cargo tree` names too: metadata also lists a dependency that
a feature mentions and no build compiles. A
procedural macro, a build script's dependency and all that only these need run
while building: their code is not in the binary. They are listed apart.

A wheel gets the texts as .dist-info/licenses/THIRD-PARTY.txt, named by a
License-File line in METADATA. A crate whose licence is not in ALLOWED stops
the run. A crate without a licence file gets the standard text that rustc
ships, and is named. Standard library, cargo and rustc; no network.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: wheel: (its name in the file name, the workspace crates compiled into it).
#: A new module is one line here and one `wheels` call in its build script.
MODULES = {
    "console-ui-core": ("console_ui_core", ("conui-py",)),
    "console-ui-svg": ("console_ui_svg", ("conui-svg-py",)),
    "connav": ("connav", ("connav-py", "connav-askpass")),
}

#: permissive licences only. bzip2-1.0.6 is the licence of libbz2-rs-sys.
ALLOWED = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Zlib", "0BSD",
           "Unicode-3.0", "Unicode-DFS-2016", "Unlicense", "CC0-1.0", "bzip2-1.0.6"}
#: exceptions that only give more rights
EXCEPTIONS = {"LLVM-exception"}

LINUX = "x86_64-unknown-linux-gnu"
WINDOWS = "x86_64-pc-windows-msvc"
#: the platforms the counts in the READMEs speak of
PLATFORMS = (("Linux", LINUX), ("Windows", WINDOWS))

#: the files that hold generated blocks
DOCS = ("README.md", "rust/README.md", "apps/connav/README.md", "docs/suite/connav.md")
BLOCK = re.compile(r"(<!-- crates:(count|table):([\w-]+) -->)(.*?)(<!-- /crates -->)", re.S)

FILE_NAME = re.compile(r"(licen[cs]e|copying|unlicense|copyright|notice)", re.I)
NOTICE = "THIRD-PARTY.txt"


class LicenceError(Exception):
    """The list cannot be made; the text says why."""


def tool(name):
    found = shutil.which(name) or shutil.which(name, path=str(Path.home() / ".cargo" / "bin"))
    if not found:
        raise LicenceError("%s is not there: a Rust toolchain is needed" % name)
    return found


def ask(*cmd):
    done = subprocess.run(cmd, cwd=str(REPO), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        raise LicenceError("%s failed: %s" % (Path(cmd[0]).stem, done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout.decode("utf-8")


def allowed(expression):
    """Whether the licence *expression* (SPDX, or with "/" for OR) lets us
    take the crate under licences of ALLOWED alone."""
    tokens = re.findall(r"\(|\)|[^\s()]+", (expression or "").replace("/", " OR "))

    def either():
        value = both()
        while tokens and tokens[0] == "OR":
            tokens.pop(0)
            value = both() or value
        return value

    def both():
        value = one()
        while tokens and tokens[0] == "AND":
            tokens.pop(0)
            value = one() and value
        return value

    def one():
        word = tokens.pop(0)
        if word == "(":
            value = either()
            tokens.pop(0)
            return value
        value = word in ALLOWED
        if tokens and tokens[0] == "WITH":
            tokens.pop(0)
            value = tokens.pop(0) in EXCEPTIONS and value
        return value

    try:
        value = either()
    except IndexError:
        return False
    return value and not tokens


def read_text(path):
    return path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").strip("\n")


def rust_texts():
    """The folder of standard licence texts that rustc ships."""
    return Path(ask(tool("rustc"), "--print", "sysroot").strip()) / "share" / "doc" / "rust" / "licenses"


def standard_texts(expression):
    """The standard texts of the licences *expression* names, for a crate that
    ships no file; [] when it is not allowed or rustc has no text of it."""
    if not allowed(expression):
        return []
    folder = rust_texts()
    names = sorted(set(re.findall(r"[\w.-]+", expression)) - {"OR", "AND", "WITH"})
    return [read_text(folder / (n + ".txt")) for n in names if (folder / (n + ".txt")).is_file()]


def licence_files(folder):
    """The texts of the licence files of one crate, also of code it carries."""
    found = []
    for path, folders, files in os.walk(str(folder)):
        folders[:] = sorted(d for d in folders if d not in ("target", "tests", "examples", "benches"))
        found += [Path(path, f) for f in sorted(files)
                  if FILE_NAME.match(f) and not f.endswith((".rs", ".py", ".toml"))]
    return [read_text(p) for p in found]


def walk(metadata, roots):
    """{package id: linked} of all that *roots* are built from."""
    packages = {p["id"]: p for p in metadata["packages"]}
    nodes = {n["id"]: n for n in metadata["resolve"]["nodes"]}
    todo = []
    for root in roots:
        ids = [p["id"] for p in metadata["packages"] if p["name"] == root and p["source"] is None]
        if not ids:
            raise LicenceError("no crate %s in the workspace" % root)
        todo.append((ids[0], True))
    linked = {}
    while todo:
        ident, used = todo.pop()
        if any("proc-macro" in t["kind"] for t in packages[ident]["targets"]):
            used = False
        if linked.get(ident) in (True, used):
            continue
        linked[ident] = used
        for dep in nodes[ident]["deps"]:
            kinds = {k["kind"] for k in dep["dep_kinds"]}
            if None in kinds:
                todo.append((dep["pkg"], used))
            elif "build" in kinds:
                todo.append((dep["pkg"], False))
    return linked


_METADATA = {}


def built(roots, target):
    """{(name, version)} of what cargo compiles for *roots*."""
    out = set()
    for root in roots:
        said = ask(tool("cargo"), "tree", "--locked", "--offline", "--manifest-path",
                   str(REPO / "rust" / "Cargo.toml"), "-p", root, "-e", "normal,build",
                   "--target", target, "--prefix", "none", "-f", "{p}")
        out.update((w[0], w[1].lstrip("v")) for w in (line.split() for line in said.splitlines()) if w)
    return out


def crates(module, target):
    """The crates of other authors behind *module* on *target*, by name."""
    if target not in _METADATA:
        _METADATA[target] = json.loads(ask(
            tool("cargo"), "metadata", "--locked", "--offline", "--format-version", "1",
            "--manifest-path", str(REPO / "rust" / "Cargo.toml"), "--filter-platform", target))
    metadata = _METADATA[target]
    packages = {p["id"]: p for p in metadata["packages"]}
    compiled = built(MODULES[module][1], target)
    out = []
    for ident, linked in walk(metadata, MODULES[module][1]).items():
        p = packages[ident]
        if p["source"] is None or (p["name"], p["version"]) not in compiled:
            continue
        if not allowed(p["license"]):
            raise LicenceError("the crate %s %s has the licence %r, which is not on the list of this script"
                               % (p["name"], p["version"], p["license"]))
        out.append({"name": p["name"], "version": p["version"], "linked": linked,
                    "license": p["license"].replace("/", " OR "),
                    "folder": Path(p["manifest_path"]).parent})
    return sorted(out, key=lambda c: (c["name"], c["version"]))


def notice(module, target):
    """(text of THIRD-PARTY.txt, the crates that ship no licence file)."""
    found = crates(module, target)
    texts, bare = {}, []
    for c in found:
        mine = licence_files(c["folder"])
        if not mine:
            mine = standard_texts(c["license"])
            bare.append("%s %s" % (c["name"], c["version"]))
            if not mine:
                raise LicenceError("no licence text for the crate %s %s" % (c["name"], c["version"]))
        for text in mine:
            texts.setdefault(text, []).append("%s %s" % (c["name"], c["version"]))
    rustc = "Rust standard library " + ask(tool("rustc"), "--version").split()[1]
    for text in standard_texts("MIT OR Apache-2.0"):
        texts.setdefault(text, []).append(rustc)
    lines = ["Code of others in the compiled files of %s (%s)" % (module, target), "",
             "Linked into the binary:", "", "  %s: MIT OR Apache-2.0" % rustc]
    lines += ["  %s %s: %s" % (c["name"], c["version"], c["license"]) for c in found if c["linked"]]
    lines += ["", "Run while building (macros, build scripts), their code is not in the binary:", ""]
    lines += ["  %s %s: %s" % (c["name"], c["version"], c["license"]) for c in found if not c["linked"]]
    if bare:
        lines += ["", "Without a licence file of their own, so the standard text of the stated",
                  "licence stands for them: " + ", ".join(bare)]
    for text, users in texts.items():
        lines += ["", "=" * 78, "Licence text of:"] + ["  " + u for u in users] + ["=" * 78, "", text]
    return ("\n".join(lines) + "\n").encode("utf-8"), bare


def target_of(wheel):
    """The Rust target of a wheel, from the platform tag in its name."""
    tag = Path(wheel).name[:-len(".whl")].split("-")[-1]
    arch = "aarch64" if re.search(r"aarch64|arm64", tag) else "i686" if re.search(r"i686|win32", tag) else "x86_64"
    for mark, system in (("win", "pc-windows-msvc"), ("manylinux", "unknown-linux-gnu"),
                         ("musllinux", "unknown-linux-musl"), ("linux", "unknown-linux-gnu"),
                         ("macosx", "apple-darwin")):
        if tag.startswith(mark):
            return "%s-%s" % (arch, system)
    raise LicenceError("%s: unknown platform %s" % (Path(wheel).name, tag))


def record_line(name, data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return "%s,sha256=%s,%d" % (name, digest, len(data))


def replace(new, old, tries=20, pause=0.25):
    """Put *new* in the place of *old*.

    On Windows a virus scanner or the search index may hold a file that was
    written a moment ago, and the replace is then refused: try again for a few
    seconds before giving up.
    """
    for left in range(tries - 1, -1, -1):
        try:
            os.replace(str(new), str(old))
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(pause)


def add_notice(wheel, data):
    """Write *wheel* anew with *data* as its .dist-info/licenses/THIRD-PARTY.txt."""
    wheel = Path(wheel)
    new = wheel.with_name(wheel.name + ".new")
    try:
        with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(new, "w", zipfile.ZIP_DEFLATED) as out:
            records = [n for n in old.namelist() if n.endswith(".dist-info/RECORD")]
            if len(records) != 1:
                raise LicenceError("%s has no RECORD" % wheel.name)
            info_dir = records[0][:-len("RECORD")]
            metadata, name = info_dir + "METADATA", info_dir + "licenses/" + NOTICE
            head, gap, body = old.read(metadata).partition(b"\n\n")
            line = b"License-File: " + NOTICE.encode("ascii")
            lines = head.split(b"\n")
            if line not in lines:
                at = [i for i, x in enumerate(lines) if x.startswith(b"License-File:")]
                lines.insert(at[-1] + 1 if at else len(lines), line)
            changed = b"\n".join(lines) + gap + body
            for info in old.infolist():
                if info.filename == metadata:
                    out.writestr(info, changed, zipfile.ZIP_DEFLATED)
                elif info.filename not in (records[0], name):
                    out.writestr(info, old.read(info), zipfile.ZIP_DEFLATED)
            record = old.getinfo(records[0])
            info = zipfile.ZipInfo(name, record.date_time)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            out.writestr(info, data, zipfile.ZIP_DEFLATED)
            lines = [x for x in old.read(record).decode("utf-8").splitlines()
                     if x.split(",")[0] not in (name, metadata)]
            lines = [record_line(metadata, changed), record_line(name, data)] + lines
            out.writestr(record, "\n".join(lines) + "\n", zipfile.ZIP_DEFLATED)
        replace(new, wheel)
    finally:
        if new.exists():
            new.unlink()


def into_wheels(folder, module, tag=""):
    """Put the texts into every wheel of *module* in *folder* whose name has *tag*."""
    wheels = sorted(w for w in Path(folder).glob(MODULES[module][0] + "-*.whl") if tag in w.name)
    if not wheels:
        raise LicenceError("no wheel of %s in %s" % (module, folder))
    made = {}
    for wheel in wheels:
        target = target_of(wheel)
        if target not in made:
            made[target] = notice(module, target)
        add_notice(wheel, made[target][0])
    for target, (_, bare) in sorted(made.items()):
        print("licence texts of %s (%s); standard text for: %s" % (module, target, ", ".join(bare) or "none"))
    print("%s put into %d wheels of %s" % (NOTICE, len(wheels), module))


# --- the blocks in the READMEs ----------------------------------------------

def both(module):
    """{(name, version): crate, with "where" and "linked"} over PLATFORMS."""
    out = {}
    for system, target in PLATFORMS:
        for c in crates(module, target):
            entry = out.setdefault((c["name"], c["version"]), dict(c, where=[], linked=False))
            entry["where"].append(system)
            entry["linked"] = entry["linked"] or c["linked"]
    return out


def block(kind, module):
    """What stands between the two marks."""
    if kind == "count":
        return ", ".join("%d on %s" % (sum(c["linked"] for c in crates(module, target)), system)
                         for system, target in PLATFORMS)
    rows = ["| crate | version | licence | in the binary |", "|---|---|---|---|"]
    for _, c in sorted(both(module).items()):
        here = "yes" if c["linked"] else "no, build only"
        if len(c["where"]) == 1:
            here += " (%s only)" % c["where"][0]
        rows.append("| `%s` | %s | %s | %s |" % (c["name"], c["version"], c["license"], here))
    return "\n" + "\n".join(rows) + "\n"


def with_blocks(text, where):
    def fill(match):
        if match.group(3) not in MODULES:
            raise LicenceError("%s: no module %s" % (where, match.group(3)))
        return match.group(1) + block(match.group(2), match.group(3)) + match.group(5)
    return BLOCK.sub(fill, text)


def stale(root=None):
    """The files of DOCS whose blocks are not what the lock file gives."""
    bad = []
    for name in DOCS:
        text = (Path(root or REPO) / name).read_text(encoding="utf-8")
        if not BLOCK.search(text) or with_blocks(text, name) != text:
            bad.append(name)
    return bad


def check(modules):
    """Every licence allowed and with a text on both platforms; READMEs right."""
    for module in modules:
        for system, target in PLATFORMS:
            bare = notice(module, target)[1]
            print("%s, %s: %s linked; standard text for: %s" % (
                module, system, sum(c["linked"] for c in crates(module, target)), ", ".join(bare) or "none"))
    bad = stale()
    if bad:
        raise LicenceError("not what the lock file gives (run with --write): " + ", ".join(bad))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", nargs="?", choices=("wheels",))
    ap.add_argument("folder", nargs="?", help="the folder of the wheels")
    ap.add_argument("--module", choices=sorted(MODULES), help="default: all")
    ap.add_argument("--tag", default="", help="only wheels whose name has this, for example win_amd64")
    ap.add_argument("--target", help="list for this Rust target (default: Linux and Windows)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    modules = [args.module] if args.module else sorted(MODULES)
    try:
        if args.command:
            if not args.folder or not args.module:
                ap.error("wheels needs a folder and --module")
            into_wheels(args.folder, args.module, args.tag)
        elif args.check:
            check(modules)
        elif args.write:
            for name in DOCS:
                path = REPO / name
                text = path.read_bytes().decode("utf-8")
                path.write_bytes(with_blocks(text, name).encode("utf-8"))
        else:
            for module in modules:
                for target in [args.target] if args.target else [t for _, t in PLATFORMS]:
                    found = crates(module, target)
                    print("%s, %s: %d linked, %d build only" % (
                        module, target, sum(c["linked"] for c in found), sum(not c["linked"] for c in found)))
                    for c in found:
                        print("  %-26s %-9s %-40s %s" % (
                            c["name"], c["version"], c["license"], "" if c["linked"] else "build only"))
    except LicenceError as e:
        sys.exit("rust_licenses.py: %s" % e)


if __name__ == "__main__":
    main()
