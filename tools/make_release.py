"""Build the hand-out zips in dist/, with the Rust accelerator inside.

    tools\\release.ps1                  build the binaries, the zips, verify
    python tools/make_release.py --skip-build   reuse dist/core-wheels

Runs on Windows with WSL. Makes dist/conui-demo-<v>.zip (Windows and Linux)
and dist/conmux-<v>.zip (Linux), each also unpacked as a folder. The sources
are the tracked files, uncommitted edits included (untracked files are not).
The binaries carry their CPython version and platform in the file name, so
one console_ui_core/ folder serves them all and Python picks the right one.

One-time setup:
    Windows: rustup (MSVC), python -m pip install --user "maturin>=1.9,<2"
    WSL:     rustup, python3 -m pip install --user "maturin>=1.9,<2" ziglang
"""
import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DIST = REPO / "dist"
WHEELS = DIST / "core-wheels"
PYTHONS = ["3.9", "3.10", "3.11", "3.12", "3.13", "3.14"]


def run(cmd, **kw):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def wsl(script, distro):
    cmd = ["wsl.exe"] + (["-d", distro] if distro else [])
    # --exec: without it wsl.exe hands the line to a shell that expands $vars first
    run(cmd + ["--cd", str(REPO), "--exec", "sh", "-c", script])


def build_wheels(distro):
    WHEELS.mkdir(parents=True, exist_ok=True)
    for old in WHEELS.glob("console_ui_core-*.whl"):
        old.unlink()
    env = dict(os.environ)
    env["PATH"] = str(Path.home() / ".cargo" / "bin") + os.pathsep + env["PATH"]
    # The binaries must not hold this machine's paths: the Cargo home, which
    # is in the file names of every panic message, is written as /cargo.
    env["CARGO_ENCODED_RUSTFLAGS"] = "--remap-path-prefix=%s=/cargo" % (
        env.get("CARGO_HOME") or Path.home() / ".cargo")
    run([sys.executable, "-m", "maturin", "build", "--release",
         "-m", str(REPO / "rust" / "conui-py" / "Cargo.toml"), "-o", str(WHEELS),
         "-i", *("python" + v for v in PYTHONS)], env=env, cwd=REPO)
    wsl('export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"; '
        'export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"; '
        'CARGO_TARGET_DIR="$HOME/conui-build/target" python3 -m maturin build --release --zig '
        "--target x86_64-unknown-linux-gnu --compatibility manylinux_2_28 "
        "-m rust/conui-py/Cargo.toml -o dist/core-wheels -i "
        + " ".join("python" + v for v in PYTHONS), distro)


def core_files(tag):
    """The console_ui_core/ package merged from every wheel of platform *tag*."""
    wheels = sorted(WHEELS.glob("console_ui_core-*%s*.whl" % tag))
    if len(wheels) != len(PYTHONS):
        sys.exit("expected %d %s wheels in %s, found %d" % (len(PYTHONS), tag, WHEELS, len(wheels)))
    files = {}
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as z:
            for name in z.namelist():
                if name.startswith("console_ui_core/") and not name.endswith("/"):
                    files[name] = z.read(name)
    return files


def tracked(*paths):
    """{repo path: bytes} of the tracked files, uncommitted edits included."""
    git = ["git", "-C", str(REPO), "-c", "core.autocrlf=false"]
    ref = subprocess.check_output(git + ["stash", "create"], text=True).strip() or "HEAD"
    data = subprocess.check_output(git + ["archive", "--format=tar", ref, *paths])
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}


def version(path):
    return re.search(r'__version__\s*=\s*"([^"]+)"', (REPO / path).read_text(encoding="utf-8")).group(1)


#: the demo zip carries the library version; the files inside carry none
DEMO = "conui-demo-" + version("console_ui/__init__.py")


def pack(name, files, extra):
    for rel, text in extra.items():
        eol = "\r\n" if rel.endswith((".cmd", ".txt")) else "\n"
        files[rel] = text.replace("\n", eol).encode("ascii")
    folder = DIST / name
    if folder.exists():
        # only ever remove a folder this script made
        if not (folder / "START-HERE.txt").is_file():
            sys.exit("refusing to remove %s: it has no START-HERE.txt" % folder)
        shutil.rmtree(folder)
    target = DIST / (name + ".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in sorted(files):
            out = folder / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(files[rel])
            info = zipfile.ZipInfo.from_file(out, name + "/" + rel)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = 0o755 if rel.endswith(".sh") else 0o644
            info.external_attr = (0o100000 | mode) << 16
            z.writestr(info, files[rel])
    print(target.name, len(files), "files", target.stat().st_size // 1024, "KiB")


RUST_NOTE = """
Rust accelerator: included, nothing to install. It is used automatically on
CPython 3.9 to 3.14, %s. Anywhere else the program runs in pure Python.
Set CONUI_CORE=py to turn it off. Which one is active:
    %s -c "import console_ui; print(console_ui.core_backend())"
"""


def pack_demo():
    files = tracked("console_ui", "demo", "run_demo.py", "docs/guide", "COPYING", "COPYING.LESSER")
    files.update(core_files("win_amd64"))
    files.update(core_files("manylinux"))
    pack(DEMO, files, {
        "run-demo.cmd": '@echo off\ncd /d "%~dp0"\nwhere py >nul 2>nul && (py -3 run_demo.py %*) || (python run_demo.py %*)\nif errorlevel 1 pause\n',
        "run-demo.sh": '#!/bin/sh\ncd "$(dirname "$0")" && exec python3 run_demo.py "$@"\n',
        "START-HERE.txt": """console_ui demo (console_ui %s)

Needs Python 3.9 or newer. Nothing to install, no other packages.

Windows 10 or 11 (use Windows Terminal):
    double-click run-demo.cmd
    or: py -3 run_demo.py

Linux:
    sh run-demo.sh
    or: python3 run_demo.py

Self-check without opening the screen:
    python3 run_demo.py --check        (Windows: py -3 run_demo.py --check)
""" % version("console_ui/__init__.py")
        + RUST_NOTE % ("Windows x64 and Linux x86_64 (glibc 2.28+)", "python3"),
    })


def pack_conmux():
    name = "conmux-" + version("apps/conmux/conmux/__init__.py")
    files = tracked("console_ui", "apps/conmux", "tools/conmux_docs.py", "COPYING", "COPYING.LESSER")
    files.update(core_files("manylinux"))
    pack(name, files, {
        "conmux.sh": """#!/bin/sh
# Run conmux from this folder, nothing installed.
here=$(cd "$(dirname "$0")" && pwd)
PYTHONPATH="$here:$here/apps/conmux${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m conmux "$@"
""",
        "run-tests.sh": """#!/bin/sh
# The conmux test suite (starts real servers in temporary directories; several minutes).
cd "$(dirname "$0")" && PYTHONPATH=.:apps/conmux exec python3 -m unittest discover -s apps/conmux/tests -t apps/conmux "$@"
""",
        "START-HERE.txt": """conmux %s, a terminal multiplexer (tmux-like)

Linux only (WSL works). Needs Python 3.9 or newer. Nothing to install.
Unzip on a Linux file system, then, inside this folder:

    sh conmux.sh new -s work        start and attach
    Ctrl+B ?                        list every key
    F1 or Ctrl+B :                  command palette
    F10 or Ctrl+B m                 menu bar
    Ctrl+B d                        detach, the shells keep running
    sh conmux.sh ls                 list sessions
    sh conmux.sh attach -t work     come back
    sh conmux.sh desk               every session as a window (F12: menu)
    sh conmux.sh kill-server        stop everything when done

Tests:      sh run-tests.sh
Full docs:  apps/conmux/README.md and apps/conmux/docs/
""" % name.split("-", 1)[1] + RUST_NOTE % ("Linux x86_64 (glibc 2.28+)", "python3"),
    })
    return name


def verify(conmux_name, distro):
    """Unzip into a fresh directory and require the accelerator there."""
    probe = "import console_ui; assert console_ui.core_backend() == 'rust'; print('rust active')"
    env = dict(os.environ, CONUI_CORE="rust", PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(DIST / (DEMO + ".zip")) as z:
            z.extractall(tmp)
        root = Path(tmp) / DEMO
        run([sys.executable, "-c", probe], cwd=root, env=env)
        run([sys.executable, "run_demo.py", "--check"], cwd=root, env=env, stdout=subprocess.DEVNULL)
        print("demo --check passed on Windows, Python %d.%d" % sys.version_info[:2])
    wsl('set -e; w=$(mktemp -d); trap \'rm -rf "$w"\' EXIT; '
        'for z in %s %s; do python3 -m zipfile -e "dist/$z.zip" "$w"; done; '
        "export CONUI_CORE=rust PYTHONDONTWRITEBYTECODE=1; unset PYTHONPATH; "
        'cd "$w/%s"; python3 -c "%s"; python3 run_demo.py --check >/dev/null; '
        'cd "$w/%s"; PYTHONPATH=.:apps/conmux python3 -c "%s"; sh conmux.sh --version; '
        'echo "demo --check and conmux passed on Linux, $(python3 -V)"'
        % (DEMO, conmux_name, DEMO, probe, conmux_name, probe), distro)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--skip-build", action="store_true", help="reuse the wheels in dist/core-wheels")
    ap.add_argument("--distro", help="WSL distribution (default: the default one)")
    args = ap.parse_args()
    if not args.skip_build:
        build_wheels(args.distro)
    DIST.mkdir(exist_ok=True)
    pack_demo()
    name = pack_conmux()
    verify(name, args.distro)


if __name__ == "__main__":
    main()
