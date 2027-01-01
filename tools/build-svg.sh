#!/bin/sh
# Build the module for SVG pictures (console-ui-svg) as a wheel and install it
# into the `python3` on PATH (no virtual environment). See build-svg.ps1.
#   tools/build-svg.sh              release build + install
#   tools/build-svg.sh --uninstall  remove it again
set -e
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
if [ "$1" = "--uninstall" ]; then exec "$PY" -m pip uninstall -y console-ui-svg; fi
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
out=rust/target/wheels
rm -f "$out"/console_ui_svg-*.whl
"$PY" -m maturin build --release --locked -i "$PY" -m rust/conui-svg-py/Cargo.toml -o "$out"
"$PY" tools/rust_licenses.py wheels "$out" --module console-ui-svg
"$PY" -m pip install --user --force-reinstall --no-deps "$out"/console_ui_svg-*.whl
