"""ConNAV's source archive, for PyPI.

    python tools/connav_sdist.py [OUT_DIR]      (default: dist/connav-sdist)

`maturin sdist` in apps/connav gives an archive that cannot be built: that
folder is the package itself (python-source = ".."). So the files are laid out
first as <tmp>/pyproject.toml, connav/ and rust/, and maturin packs that.
pip builds the archive with tools/connav_backend.py, which adds the helper
program for the questions of ssh.

The sources are the tracked files, uncommitted edits included. Needs Rust and
    python -m pip install --user "maturin>=1.9,<2"
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

HEAD = """# ConNAV: the Python package (connav/) and its Rust engine (rust/), built by
# build_backend/connav_backend.py. Written by tools/connav_sdist.py.
"""

ASKPASS = """[package]
name = "connav-askpass"
version = "0.0.0"
edition = "2021"
publish = false

[[bin]]
name = "connav-askpass"
path = "main.rs"

[profile.release]
lto = "fat"
codegen-units = 1
panic = "unwind"

[workspace]
"""

SWAPS = (
    ('build-backend = "maturin"', 'build-backend = "connav_backend"\nbackend-path = ["build_backend"]'),
    ('manifest-path = "../../rust/connav-py/Cargo.toml"', 'manifest-path = "rust/connav-py/Cargo.toml"'),
    ('python-source = ".."', 'python-source = "."'),
    ('exclude = ["tests/**/*", "**/__pycache__/**/*", "pyproject.toml", "_core.*"]',
     'exclude = ["**/__pycache__/**/*", "connav/_core.*"]\n'
     'include = [{ path = "build_backend/*.py", format = "sdist" }, '
     '{ path = "askpass/*", format = "sdist" }]'),
)


def pyproject(text):
    """apps/connav/pyproject.toml for the archive's layout."""
    # its comments speak of the checkout's layout
    text = "\n".join(line for line in text.splitlines() if not line.startswith("#")) + "\n"
    for old, new in SWAPS:
        if text.count(old) != 1:
            sys.exit("apps/connav/pyproject.toml: %r found %d times" % (old, text.count(old)))
        text = text.replace(old, new)
    return HEAD + text


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def stage(folder):
    """Lay the sources out in *folder*."""
    folder = Path(folder)
    names = subprocess.check_output(["git", "ls-files", "-z", "--", "apps/connav", "rust"],
                                    cwd=str(REPO)).decode("utf-8").split("\0")
    for name in filter(None, names):
        source = REPO / name
        if not source.is_file():            # deleted, not yet committed
            continue
        if name.startswith("rust/"):
            copy(source, folder / name)
            continue
        inside = name[len("apps/connav/"):]
        if inside.startswith("tests/") or inside == "pyproject.toml":
            continue
        copy(source, folder / "connav" / inside)
    for name in ("README.md", "COPYING", "COPYING.LESSER"):
        copy(REPO / "apps" / "connav" / name, folder / name)
    for name in ("connav_backend.py", "connav_wheels.py"):
        copy(REPO / "tools" / name, folder / "build_backend" / name)
    copy(REPO / "rust" / "connav-askpass" / "src" / "main.rs", folder / "askpass" / "main.rs")
    (folder / "askpass" / "Cargo.toml").write_text(ASKPASS, encoding="utf-8")
    text = (REPO / "apps" / "connav" / "pyproject.toml").read_text(encoding="utf-8")
    (folder / "pyproject.toml").write_text(pyproject(text), encoding="utf-8")


def main(out):
    out = Path(out).resolve()
    env = dict(os.environ)
    env["PATH"] = env.get("PATH", "") + os.pathsep + str(Path.home() / ".cargo" / "bin")
    with tempfile.TemporaryDirectory() as folder:
        stage(folder)
        subprocess.run([sys.executable, "-m", "maturin", "sdist", "-o", str(out)],
                       cwd=folder, env=env, check=True)


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    main(sys.argv[1] if len(sys.argv) == 2 else REPO / "dist" / "connav-sdist")
