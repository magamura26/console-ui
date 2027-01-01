"""The build backend of ConNAV's source archive: maturin's, and then the helper
program for the questions of ssh, which maturin does not build (it is a crate
of its own), put into the wheel.

tools/connav_sdist.py copies this file and connav_wheels.py into the archive's
build_backend/ folder. pip calls it with the unpacked archive as the current
folder. Standard library and maturin only.
"""
import json
import os
import shutil
import subprocess
import tempfile

import maturin
from maturin import (build_sdist, get_requires_for_build_sdist,  # noqa: F401  (PEP 517 hooks)
                     get_requires_for_build_wheel, prepare_metadata_for_build_wheel)

import connav_wheels


def helper(target):
    """Build the helper program into *target*; its path."""
    # maturin's environment: without a Rust on PATH it installs one for the build
    env = getattr(maturin, "_get_env", lambda: None)() or dict(os.environ)
    cargo = shutil.which("cargo", path=env.get("PATH")) or "cargo"
    out = subprocess.check_output(
        [cargo, "build", "--release", "--manifest-path", os.path.join("askpass", "Cargo.toml"),
         "--target-dir", target, "--message-format=json-render-diagnostics"], env=env)
    for line in out.decode("utf-8", "replace").splitlines():
        message = json.loads(line)
        if message.get("reason") == "compiler-artifact" and message.get("executable"):
            return message["executable"]
    raise SystemExit("cargo built no %s" % connav_wheels.PROGRAM)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name = maturin.build_wheel(wheel_directory, config_settings, metadata_directory)
    with tempfile.TemporaryDirectory() as target:
        with open(helper(target), "rb") as f:
            data = f.read()
    inside = "connav/_askpass" + (".exe" if os.name == "nt" else "")
    connav_wheels.add_helper(os.path.join(wheel_directory, name), inside, data)
    return name
