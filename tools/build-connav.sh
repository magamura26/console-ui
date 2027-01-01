#!/bin/sh
# Build connav's file engine (Rust) and put it where the checkout finds it:
# apps/connav/_core.<tag>.so (ignored by git), and beside it the helper
# program for the questions of ssh, apps/connav/_askpass (ignored by git
# too; the wheel takes it from there). Nothing is installed unless
# --install is given, and no virtual environment is needed. See
# build-connav.ps1.
#   tools/build-connav.sh              release build, into the checkout
#   tools/build-connav.sh --install    the same, and install the wheel `connav` into the `python3` on PATH
#   tools/build-connav.sh --uninstall  remove the engine from the checkout and the installed wheel
# --no-install is accepted and changes nothing: it names what the script
# does without --install. Anything else is refused with the usage line.
# $PYTHON names another interpreter than python3.
#
# --install installs for the user (pip --user), or into the virtual
# environment when the interpreter is one (pip refuses --user there). A
# Python that its system manages refuses both; the engine in the checkout
# is built all the same. The install uses --no-deps: it does not touch an
# installed console-ui, console-ui-core or convu.
set -e
usage="usage: build-connav.sh [--install | --uninstall]"
mode=
for arg in "$@"; do
    case "$arg" in
    --install | --no-install | --uninstall)
        if [ -n "$mode" ]; then
            echo "build-connav.sh: one of --install, --no-install and --uninstall at a time" >&2
            echo "$usage" >&2
            exit 2
        fi
        mode=$arg
        ;;
    -h | --help)
        echo "$usage"
        exit 0
        ;;
    *)
        # a typo, or a switch of the .ps1: it must not fall through to a build
        echo "build-connav.sh: unknown argument: $arg" >&2
        echo "$usage" >&2
        exit 2
        ;;
    esac
done
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
if [ "$mode" = "--uninstall" ]; then
    rm -f apps/connav/_core.* apps/connav/_askpass apps/connav/_askpass.*
    exec "$PY" -m pip uninstall -y connav
fi
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
# The helper program first: the wheel holds the one that was just built. It
# is written to a new file with a random name beside its place, then moved
# over the old one in one step.
cargo build --release --locked --manifest-path rust/Cargo.toml -p connav-askpass --bin connav-askpass
"$PY" - "$PWD/apps/connav" <<'EOF'
import json, os, subprocess, sys, tempfile
dest = sys.argv[1]
meta = json.loads(subprocess.check_output(['cargo', 'metadata', '--format-version', '1', '--no-deps', '--locked', '--manifest-path', os.path.join('rust', 'Cargo.toml')]))
end = '.exe' if os.name == 'nt' else ''
built = os.path.join(meta['target_directory'], 'release', 'connav-askpass' + end)
target = os.path.join(dest, '_askpass' + end)
with open(built, 'rb') as f:
    data = f.read()
fd, tmp = tempfile.mkstemp(dir=dest, prefix='_askpass.', suffix='.tmp')
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    if os.name != 'nt':
        os.chmod(tmp, 0o755)
    os.replace(tmp, target)
except OSError as e:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    sys.exit('cannot write %s (%s): is an ssh that ConNAV started still running?' % (target, e))
print('helper: ' + target)
EOF
out="$PWD/rust/target/wheels"
rm -f "$out"/connav-*.whl
# maturin reads apps/connav/pyproject.toml, which names the crate.
(cd apps/connav && "$PY" -m maturin build --release -i "$PY" -o "$out")
"$PY" tools/rust_licenses.py wheels "$out" --module connav
whl=
for f in "$out"/connav-*.whl; do
    [ -f "$f" ] && whl=$f
done
[ -n "$whl" ] || { echo "maturin built no connav wheel in $out" >&2; exit 1; }
# The engine out of the wheel into the checkout: written to a new file with
# a random name beside its place, then moved over the old engine in one step.
"$PY" - "$whl" "$PWD/apps/connav" <<'EOF'
import os, sys, tempfile, zipfile
wheel, dest = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(wheel) as z:
    names = [n for n in z.namelist() if n.startswith('connav/_core.') and n.count('/') == 1]
    if len(names) != 1:
        sys.exit('expected one engine in %s, found %r' % (wheel, names))
    data = z.read(names[0])
target = os.path.join(dest, names[0].split('/')[1])
fd, tmp = tempfile.mkstemp(dir=dest, prefix='_core.', suffix='.tmp')
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    if os.name != 'nt':
        os.chmod(tmp, 0o755)
    os.replace(tmp, target)
except OSError as e:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    sys.exit('cannot write %s (%s): is a Python that uses the engine still running?' % (target, e))
print('engine: ' + target)
EOF
if [ "$mode" != "--install" ]; then
    echo "wheel:  $whl (not installed; --install installs it)"
    exit 0
fi
# pip refuses --user inside a virtual environment: install into that one.
if "$PY" -c "import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)"; then
    user=
else
    user=--user
fi
"$PY" -m pip install $user --force-reinstall --no-deps "$whl" || {
    status=$?
    echo "build-connav.sh: the wheel was not installed; the engine in the checkout is built" >&2
    exit $status
}
