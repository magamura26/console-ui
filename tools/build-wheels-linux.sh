#!/bin/sh
# Release wheels of console-ui-core and of ConNAV for Linux x86_64,
# manylinux_2_28 (glibc 2.28: Oracle Linux / RHEL 8 and 9, Ubuntu 20.04+),
# one of each per CPython 3.9 to 3.14, into dist/core-wheels and
# dist/connav-wheels. Built with zig as the linker, so no
# gcc and no root are needed. Run from the repository, e.g. in WSL:
#   wsl -d OracleLinux_9_5 -- sh tools/build-wheels-linux.sh
#
# Needs once, in the user's home (no sudo):
#   python3 -m ensurepip --user
#   python3 -m pip install --user "maturin>=1.9,<2" ziglang pytest
#   curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
# and a `cc` for the build scripts that run on the host:
#   printf '#!/bin/sh\nexec python3 -m ziglang cc "$@"\n' > ~/.local/bin/cc; chmod +x ~/.local/bin/cc
set -e
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
src=$(cd "$(dirname "$0")/.." && pwd)
# Build off /mnt: much faster than the Windows drive. Under $HOME and not in
# /tmp: cargo and rustup read .cargo/config.toml and rust-toolchain.toml from
# every parent directory, so no parent may be writable by another user.
# The SBOM in the wheel records this directory.
work="$HOME/conui-build"
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
rm -rf "$work"
mkdir -p "$work"
(cd "$src" && tar --exclude=rust/target --exclude=.git --exclude=dist -cf - .) | tar -xf - -C "$work"
cd "$work"
maturin build --release --zig --target x86_64-unknown-linux-gnu \
    --compatibility manylinux_2_28 -m rust/conui-py/Cargo.toml -o dist \
    -i python3.9 python3.10 python3.11 python3.12 python3.13 python3.14
# ConNAV: maturin reads apps/connav/pyproject.toml, which names the crate.
(cd apps/connav && maturin build --release --zig --target x86_64-unknown-linux-gnu \
    --compatibility manylinux_2_28 -o "$work/dist-connav" \
    -i python3.9 python3.10 python3.11 python3.12 python3.13 python3.14)
# Its helper for the questions of ssh is a program, not a library of one
# Python: built once, then put into every wheel.
maturin build --release --locked --zig --target x86_64-unknown-linux-gnu \
    --compatibility manylinux_2_28 -m rust/connav-askpass/Cargo.toml -o dist-askpass
python3 tools/connav_wheels.py dist-askpass dist-connav manylinux
# the licence texts of the crates compiled in, into each wheel
python3 tools/rust_licenses.py wheels dist --module console-ui-core
python3 tools/rust_licenses.py wheels dist-connav --module connav
mkdir -p "$src/dist/core-wheels" "$src/dist/connav-wheels"
cp dist/*.whl "$src/dist/core-wheels/"
rm -f "$src"/dist/connav-wheels/connav-*manylinux*.whl
cp dist-connav/*.whl "$src/dist/connav-wheels/"
# test the wheel for this machine's python3 on both backends
py=$(python3 -c 'import sys;print("cp%d%d"%sys.version_info[:2])')
python3 -m pip install -q --user --force-reinstall --no-deps dist/console_ui_core-*-$py-$py-manylinux_2_28_x86_64.whl
for m in py rust; do
    echo "suite, CONUI_CORE=$m:"
    CONUI_CORE=$m python3 -m pytest tests -q -p no:cacheprovider | tail -1 || true
done
ls -l "$src"/dist/core-wheels/*manylinux* "$src"/dist/connav-wheels/*manylinux*
