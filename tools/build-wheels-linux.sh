#!/bin/sh
# Release wheels of console-ui-core for Linux x86_64, manylinux_2_28
# (glibc 2.28: Oracle Linux / RHEL 8 and 9, Ubuntu 20.04+), one per CPython
# 3.9 to 3.14, into dist/core-wheels. Built with zig as the linker, so no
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
# Build off /mnt: much faster than the Windows drive. Not under $HOME: the
# SBOM in the wheel records the directory of the build.
work="${TMPDIR:-/tmp}/conui-build"
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
# A fixed name in a shared /tmp: made anew and for this user only. The script
# stops here when the directory belongs to someone else or is made again
# between the two commands.
rm -rf "$work"
mkdir -m 700 "$work"
(cd "$src" && tar --exclude=rust/target --exclude=.git --exclude=dist -cf - .) | tar -xf - -C "$work"
cd "$work"
maturin build --release --zig --target x86_64-unknown-linux-gnu \
    --compatibility manylinux_2_28 -m rust/conui-py/Cargo.toml -o dist \
    -i python3.9 python3.10 python3.11 python3.12 python3.13 python3.14
mkdir -p "$src/dist/core-wheels"
cp dist/*.whl "$src/dist/core-wheels/"
# test the wheel for this machine's python3 on both backends
py=$(python3 -c 'import sys;print("cp%d%d"%sys.version_info[:2])')
python3 -m pip install -q --user --force-reinstall --no-deps dist/console_ui_core-*-$py-$py-manylinux_2_28_x86_64.whl
for m in py rust; do
    echo "suite, CONUI_CORE=$m:"
    CONUI_CORE=$m python3 -m pytest tests -q -p no:cacheprovider | tail -1 || true
done
ls -l "$src"/dist/core-wheels/*manylinux*
