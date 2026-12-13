#!/bin/sh
# Build the Rust accelerator (console-ui-core) as a wheel and install it
# into the `python3` on PATH (no virtual environment). See build-core.ps1.
#   tools/build-core.sh              release build + install
#   tools/build-core.sh --uninstall  remove it again
set -e
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
if [ "$1" = "--uninstall" ]; then exec "$PY" -m pip uninstall -y console-ui-core; fi
out=rust/target/wheels
rm -f "$out"/console_ui_core-*.whl
"$PY" -m maturin build --release -i "$PY" -m rust/conui-py/Cargo.toml -o "$out"
"$PY" -m pip install --user --force-reinstall --no-deps "$out"/console_ui_core-*.whl
