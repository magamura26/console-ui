#!/bin/sh
# Build the Rust libraries of this folder for one Python, without a network:
#
#     sh build-from-source.sh [--python PATH]
#
# Needed: rustc and cargo, a C compiler as linker (cc), Python 3.9 or newer.
# Python headers, pip and maturin are not needed. All crates are in rust/vendor.
# It writes only into this folder: build/ and the finished libraries, each under
# the name the chosen Python loads. For a second Python, run it again.
set -u
unset CDPATH

# Only absolute entries of PATH count: no tool comes from the working folder.
clean=
IFS=:
set -f
for d in ${PATH-}; do
    case $d in /*) clean=${clean:+$clean:}$d ;; esac
done
set +f
unset IFS
PATH=${clean:-/usr/bin:/bin}
export PATH

die() {
    printf 'build-from-source.sh: %s\n' "$*" >&2
    exit 1
}

usage() {
    sed -n '2,9s/^# \{0,1\}//p' "$0"
}

python=python3
while [ $# -gt 0 ]; do
    case $1 in
        --python=*) python=${1#*=} ;;
        --python) [ -n "${2-}" ] || die "--python needs a path"; python=$2; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown argument: $1" ;;
    esac
    shift
done
[ -n "$python" ] || die "--python needs a path"
here=$(cd -- "$(dirname -- "$0")" && pwd) || die "cannot read the folder of this script"

# ---- the folder --------------------------------------------------------------------
# cargo and rustup read settings, which can name programs to run, from every
# folder above the build. In /tmp and the like everybody can put such a file.
uid=$(id -u)
owner() { ls -nd -- "$1" | awk '{ print $3 }'; }
up=$(cd -- "$here" && pwd -P) || die "cannot read $here"
while :; do
    bad=
    if [ -z "$(find "$up" -prune \( -user 0 -o -user "$uid" \) -print)" ]; then
        # only root makes folders in "/"; in a user namespace root shows as another owner
        case $up in
            /*/*) bad=yes ;;
            *) [ "$(owner "$up")" = "$(owner /)" ] || bad=yes ;;
        esac
    fi
    [ -z "$(find "$up" -prune -perm -0002 -print)" ] || bad=yes
    if [ -n "$(find "$up" -prune -perm -0020 ! -group 0 -print)" ]; then
        # a group of the same name as the user has no other member as a rule
        [ "$(id -gn)" = "$(id -un)" ] && [ -n "$(find "$up" -prune -group "$(id -g)" -print)" ] || bad=yes
    fi
    [ -z "$bad" ] || die "other users can put settings for cargo in $up; unpack in a folder of your own, for example in your home folder"
    [ "$up" != / ] || break
    up=$(dirname -- "$up")
done

# ---- the tools ---------------------------------------------------------------------
need() {
    command -v "$1" >/dev/null 2>&1 || die "$1 was not found in PATH; $2"
}
need rustc "the Rust compiler is needed"
need cargo "it belongs to the Rust compiler"
need cc "a C compiler is needed as linker, for example gcc"
need sha256sum "it is needed to check the files"

answer=$("$python" -I -c 'import os, sys, sysconfig
if sys.version_info < (3, 9):
    sys.exit(3)
out = "%s\n%s\n" % (sys.executable, sysconfig.get_config_var("EXT_SUFFIX"))
os.write(1, os.fsencode(out))' 2>/dev/null </dev/null)
case $? in
    0) ;;
    3) die "Python 3.9 or newer is needed, $python is older; name another with --python PATH" ;;
    *) die "$python does not run as Python 3; name one with --python PATH" ;;
esac
py=$(printf '%s\n' "$answer" | sed -n 1p)
suffix=$(printf '%s\n' "$answer" | sed -n 2p)
case $py in /*) ;; *) die "$python does not say where it is" ;; esac
case $suffix in .*.so) ;; *) die "$py does not say how it names its libraries" ;; esac

# ---- the build ---------------------------------------------------------------------
cd -- "$here" || die "cannot read $here"
wrong=$(sha256sum -c SHA256SUMS 2>/dev/null | sed -n 's/: FAILED.*$//p' | sed -n 1,10p)
[ -z "$wrong" ] || die "these files are not as they were packed:
$wrong"
libraries=$(sed -n 's/^libraries=//p' PACKAGE)
[ -n "$libraries" ] || die "PACKAGE names no library"

rustc --version
cargo --version
echo "Python: $py"
# cargo finds .cargo/config.toml, which names vendor/, from the working folder
cd rust || die "cannot read $here/rust"
unset CARGO_BUILD_TARGET
for entry in $libraries; do
    crate=${entry%%:*} rest=${entry#*:}
    file=lib${rest%%:*}.so path=$here/${rest#*:}
    PYO3_PYTHON=$py cargo build --release --locked --offline --target-dir "$here/build" -p "$crate" ||
        die "the build of $crate failed"
    [ -f "$here/build/release/$file" ] || die "cargo did not write $here/build/release/$file"
    mkdir -p -- "${path%/*}" || die "cannot write ${path%/*}"
    if [ ! -e "${path%/*}/__init__.py" ]; then     # a library that is a package of its own
        name=${path##*/}
        printf 'from .%s import *\n\n__doc__ = %s.__doc__\nif hasattr(%s, "__all__"):\n    __all__ = %s.__all__\n' \
            "$name" "$name" "$name" "$name" > "${path%/*}/__init__.py" || die "cannot write ${path%/*}"
    fi
    # a new file, so that a program that has the old one loaded keeps it
    cp -- "$here/build/release/$file" "$path.new" && chmod 755 "$path.new" &&
        mv -f -- "$path.new" "$path$suffix" || die "cannot write $path$suffix"
    echo "built  $path$suffix"
done

# programs that are no library: crate:name of the program:path here
for entry in $(sed -n 's/^helpers=//p' "$here/PACKAGE"); do
    crate=${entry%%:*} rest=${entry#*:}
    file=$here/build/release/${rest%%:*} path=$here/${rest#*:}
    cargo build --release --locked --offline --target-dir "$here/build" -p "$crate" --bin "${rest%%:*}" ||
        die "the build of $crate failed"
    cp -- "$file" "$path.new" && chmod 755 "$path.new" && mv -f -- "$path.new" "$path" || die "cannot write $path"
    echo "built  $path"
done

said=$(CONUI_CORE=rust "$py" -I -B -c 'import sys
sys.path.insert(0, sys.argv[1])
import console_ui
print(console_ui.core_backend())' "$here" 2>&1)
[ "$said" = rust ] || die "the library was built but does not load:
$said"
echo "loads  console_ui runs with the Rust core"
[ -d "$here/apps/connav" ] || exit 0
said=$("$py" -I -B -c 'import sys
sys.path.insert(0, sys.argv[1])
from apps.connav.core import engine
print("ok", engine.load().ENGINE_ABI)' "$here" 2>&1)
case $said in
    "ok "*) echo "loads  connav runs with its engine" ;;
    *) die "the engine of connav was built but does not load:
$said" ;;
esac
