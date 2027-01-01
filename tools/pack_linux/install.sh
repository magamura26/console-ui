#!/bin/sh
# Install the programs of this folder:
#
#     sh install.sh [--prefix DIR] [--python PATH]      install (default prefix: ~/.local)
#     sh install.sh --check [--prefix DIR] [--python PATH]   look only, change nothing
#
# It uses no network and no other rights than those of the user who runs it,
# and writes only below the prefix:
#
#     PREFIX/bin/PROGRAM                    start scripts
#     PREFIX/share/conui/RELEASE/           lib/, run.py, installed.txt
#     PREFIX/share/conui/current            link to the release in use
set -u
umask 022
unset CDPATH

MARK='# conui start script, written by install.sh'
NAMES='python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python3'

die() {
    printf 'install.sh: %s\n' "$*" >&2
    exit 1
}

usage() {
    sed -n '2,5s/^# \{0,1\}//p' "$0"
}

# ---- arguments ---------------------------------------------------------------------
prefix=
python=
check_only=no
while [ $# -gt 0 ]; do
    case $1 in
        --prefix=*) prefix=${1#*=}; [ -n "$prefix" ] || die "--prefix needs a folder" ;;
        --python=*) python=${1#*=}; [ -n "$python" ] || die "--python needs a path" ;;
        --prefix) [ -n "${2-}" ] || die "--prefix needs a folder"; prefix=$2; shift ;;
        --python) [ -n "${2-}" ] || die "--python needs a path"; python=$2; shift ;;
        --check) check_only=yes ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown argument: $1" ;;
    esac
    shift
done
if [ -z "$prefix" ]; then
    [ -n "${HOME-}" ] || die "HOME is not set: name a folder with --prefix"
    prefix=$HOME/.local
fi
here=$(cd -- "$(dirname -- "$0")" && pwd) || die "cannot read the folder of this script"

# ---- what the check prints ---------------------------------------------------------
failed=no
ok() { printf 'ok    %s\n' "$*"; }
note() { printf 'note  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; failed=yes; }
more() { printf '%s\n' "$1" | sed 's/^/        /'; }

# ---- the package -------------------------------------------------------------------
# A name that may become a part of a path.
safe_name() (
    LC_ALL=C; export LC_ALL
    case $1 in ''|.*|-*|*[!A-Za-z0-9._+-]*) exit 1 ;; esac
)

# What is wrong with the files of folder $1 against the hash list $2 in it, one
# per line: "bad X", "extra X" (below lib/, or a link), "compiled X" (a file
# Python left there), "other X" (a stranger outside lib/).
compare() (
    LC_ALL=C; export LC_ALL
    cd -- "$1" || exit
    [ -f "$2" ] || { echo "bad $2 (missing)"; exit; }
    sed -n '/^[0-9a-f]\{64\}  /p' "$2" | sha256sum -c - 2>/dev/null |
        sed -n -e 's/^\(.*\): FAILED open or read$/bad \1 (missing)/p' -e 's/^\(.*\): FAILED$/bad \1 (changed)/p'
    find . -type l | sed 's/^\.\//extra /'
    find . ! -type d ! -type l | awk -v list="$2" '
        NR == FNR { if ($0 ~ /^[0-9a-f]+  /) known[substr($0, 67)] = 1; next }
        { sub(/^\.\//, "") }
        $0 == list || ($0 in known) { next }
        /^lib\/.*\/__pycache__\/[^\/]*\.pyc$/ { print "compiled " $0; next }
        /^lib\// { print "extra " $0; next }
        { print "other " $0 }' "$2" -
)

# The lines of SHA256SUMS that are not "<64 hex digits>  <relative path>".
bad_lines() (
    LC_ALL=C; export LC_ALL
    awk '{ p = substr($0, 67); q = "/" p "/" }
        length($0) < 67 || substr($0, 1, 64) ~ /[^0-9a-f]/ || substr($0, 65, 2) != "  " ||
        p ~ /[^A-Za-z0-9._+\/-]/ || q ~ /\/\// || q ~ /\/\.\.?\// || seen[p]++ {
            print "bad SHA256SUMS (line " NR " is not a file with its hash)" }' "$here/SHA256SUMS" 2>/dev/null
)

listed() {
    awk -v want="$1" 'substr($0, 67) == want { found = 1 } END { exit !found }' "$here/SHA256SUMS"
}

# Read PACKAGE and hold every file against SHA256SUMS. Sets the package's
# values, and problems (empty: the package is whole).
release=; modules=; rust=no; pythons=; need_glibc=; need_machine=
read_package() {
    command -v sha256sum >/dev/null 2>&1 || { problems="bad sha256sum (this program is needed)"; return; }
    found=$(bad_lines; compare "$here" SHA256SUMS)
    problems=$(printf '%s\n' "$found" | sed -n -e '/^bad /p' -e '/^extra /p')
    leftovers=$(printf '%s\n' "$found" | sed -n -e '/^compiled /p' -e '/^other /p')
    [ -f "$here/PACKAGE" ] || return
    while IFS= read -r line; do
        case $line in
            release=*) release=${line#*=} ;;
            modules=*) modules=${line#*=} ;;
            rust=*) rust=${line#*=} ;;
            pythons=*) pythons=${line#*=} ;;
            glibc=*) need_glibc=${line#*=} ;;
            machine=*) need_machine=${line#*=} ;;
        esac
    done < "$here/PACKAGE"
    safe_name "$release" || { problems="$problems
bad PACKAGE (release name)"; return; }
    [ -n "$modules" ] || problems="$problems
bad PACKAGE (no modules)"
    set -f
    for m in $modules; do
        if ! safe_name "$m"; then
            problems="$problems
bad PACKAGE (module name)"
        elif ! listed "lib/$m/__init__.py"; then
            problems="$problems
bad lib/$m/__init__.py (not in SHA256SUMS)"
        fi
    done
    set +f
    for f in PACKAGE run.py; do
        listed "$f" || problems="$problems
bad $f (not in SHA256SUMS)"
    done
    problems=$(printf '%s\n' "$problems" | sed '/^$/d')
}

has_module() {
    case " $modules " in *" $1 "*) return 0 ;; esac
    return 1
}

show_problems() {
    printf '%s\n' "$1" | sed -n -e '1,10{s/^bad //;s/^extra \(.*\)/\1 (not part of the package)/;p;}' -e '11s/.*/.../p'
}

# ---- Python ------------------------------------------------------------------------
PROBE='import os, sys
v = sys.version_info
try:
    libc = (os.confstr("CS_GNU_LIBC_VERSION") or "").split()[-1]
except Exception:
    libc = "none"
machine = os.uname()[4] if sys.maxsize > 2 ** 32 else os.uname()[4] + "/32bit"
gil = getattr(sys, "_is_gil_enabled", lambda: True)()
kind = "cpython" if gil and sys.implementation.name == "cpython" else "other"
out = "%d.%d %d.%d.%d %s %s %s\n%s\n" % (v[0], v[1], v[0], v[1], v[2], machine, libc, kind, sys.executable)
os.write(1, os.fsencode(out))'

py=; py_version=; py_full=; machine=; libc=; py_kind=
# Look at interpreter $1; status 0 when it runs and is 3.9 or newer.
probe() {
    answer=$("$1" -I -c "$PROBE" 2>/dev/null </dev/null) || return 1
    first=$(printf '%s\n' "$answer" | sed -n 1p)
    set -f
    # shellcheck disable=SC2086
    set -- $first
    set +f
    [ $# -eq 5 ] || return 1
    py_version=$1 py_full=$2 machine=$3 libc=$4 py_kind=$5
    py=$(printf '%s\n' "$answer" | sed -n 2p)
    case $py in /*) ;; *) return 1 ;; esac
    case $py_version in 3.9|3.[1-9][0-9]*|[4-9].*) return 0 ;; esac
    return 1
}

# Choose the interpreter; py_problem says why there is none.
py_problem=
find_python() {
    if [ -n "$python" ]; then
        probe "$python" && return
        if [ -n "$py_full" ]; then
            py_problem="Python 3.9 or newer is needed, $python is $py_full"
        else
            py_problem="$python does not run as Python 3"
        fi
        py=
        return
    fi
    old=
    for name in $NAMES; do
        command -v "$name" >/dev/null 2>&1 || continue
        py_full=
        probe "$name" && return
        [ -n "$py_full" ] && old="$old, $name is $py_full"
    done
    py=
    py_problem="Python 3.9 or newer is needed and was not found${old}. Name one with --python PATH; on RHEL 8 it is an extra package"
}

# ---- the Rust core -----------------------------------------------------------------
older() {   # is version $1 older than $2 (both like 2.28)
    awk -v a="$1" -v b="$2" 'BEGIN { split(a, x, "."); split(b, y, ".")
        exit !(x[1] + 0 < y[1] + 0 || (x[1] + 0 == y[1] + 0 && x[2] + 0 < y[2] + 0)) }'
}

cpu_fits() { [ "$machine" = "$need_machine" ]; }
glibc_fits() { [ "$libc" != none ] && ! older "$libc" "$need_glibc"; }

# Why the core of this package cannot run here, or nothing.
core_obstacle() {
    if ! cpu_fits; then
        echo "the binaries are for $need_machine, this is $machine"
    elif ! glibc_fits; then
        echo "the binaries need glibc $need_glibc or newer, this system has $libc"
    elif [ "$py_kind" != cpython ]; then
        echo "Python $py_full at $py is not the usual CPython; it cannot load the binaries"
    else
        case " $pythons " in *" $py_version "*) return ;; esac
        echo "the package has it for Python $pythons, not for $py_version; name another Python with --python PATH"
    fi
}

# ---- the target --------------------------------------------------------------------
uid=$(id -u)

# The owner of file or folder $1, when that is neither root nor this user.
foreign() {
    [ -n "$(find "$1" -prune \( -user 0 -o -user "$uid" \) -print)" ] || echo "$1 belongs to another user"
}

# Which others the mode of file or folder $1 lets write, or nothing.
open_mode() {
    if [ -n "$(find "$1" -prune -perm -0002 -print)" ]; then
        echo "$1 can be written by everyone"
    elif [ -n "$(find "$1" -prune -perm -0020 ! -group 0 -print)" ]; then
        # a group of the same name as the user has no other member as a rule
        if [ "$(id -gn)" != "$(id -un)" ] || [ -z "$(find "$1" -prune -group "$(id -g)" -print)" ]; then
            echo "$1 can be written by its group"
        fi
    fi
}

# Who else can change the file or folder $1, or nothing.
others_write() {
    said=$(foreign "$1")
    [ -n "$said" ] || said=$(open_mode "$1")
    [ -z "$said" ] || echo "$said"
}

# Why nothing may be written in folder $1, or nothing.
unsafe_dir() {
    if [ -L "$1" ]; then
        echo "$1 is a link"
    elif [ -e "$1" ] && [ ! -d "$1" ]; then
        echo "$1 is not a folder"
    elif [ -d "$1" ]; then
        others_write "$1"
    fi
}

value_of() {    # the value of key $2 in installed.txt of release folder $1
    sed -n "s/^$2=//p" "$1/installed.txt" 2>/dev/null | sed -n 1p
}

base=
now=            # the release "current" names
set_target() {
    case $prefix in
        *:*) die "the prefix may not hold a colon: PYTHONPATH could not name it" ;;
        *[[:cntrl:]]*) die "the prefix holds a control character" ;;
        /*) ;;
        *) prefix=$(pwd)/$prefix ;;
    esac
    if [ -n "$py" ]; then
        prefix=$("$py" -I -c 'import os, sys
os.write(1, os.fsencode(os.path.abspath(sys.argv[1])))' "$prefix") || die "cannot use the prefix $prefix"
    fi
    # Links on the way to the prefix are followed once, here: what is checked
    # is what is used, also when somebody changes such a link later.
    given=$prefix
    up=$(dirname -- "$prefix") rest=/$(basename -- "$prefix")
    while [ ! -d "$up" ]; do
        [ ! -L "$up" ] || die "$up is a link that leads to no folder"
        rest=/$(basename -- "$up")$rest
        up=$(dirname -- "$up")
    done
    up=$(cd -- "$up" && pwd -P) || die "cannot read the folder above $prefix"
    prefix=${up%/}$rest
    case $prefix in *:*) die "the prefix may not hold a colon: PYTHONPATH could not name it" ;; esac
    base=$prefix/share/conui
    now=
    if [ -L "$base/current" ]; then
        now=$(readlink "$base/current")
        safe_name "$now" && [ -f "$base/$now/installed.txt" ] || now=
    fi
}

owner() { ls -nd -- "$1" | awk '{ print $3 }'; }

# Who else could change what lies in the prefix, or nothing. Until this says
# nothing, no program and no module from the prefix is started.
unsafe_target() {
    up=$prefix
    while [ ! -d "$up" ]; do up=$(dirname -- "$up"); done
    up=$(cd -- "$up" && pwd -P) || { echo "$prefix cannot be read"; return; }
    while :; do
        why=$(foreign "$up")
        case $up in /*/*) ;; *)
            # Only root makes folders in "/". In a user namespace root shows
            # as another owner there, the same for "/" and what is in it.
            [ "$(owner "$up")" != "$(owner /)" ] || why= ;;
        esac
        # in a folder like /tmp (sticky) only its owner can replace what is ours
        if [ -z "$why" ] && [ -z "$(find "$up" -prune -perm -1000 -print)" ]; then
            why=$(open_mode "$up")
        fi
        [ -z "$why" ] || { echo "$why"; return; }
        [ "$up" != / ] || break
        up=$(dirname -- "$up")
    done
    for d in "$prefix" "$prefix/bin" "$prefix/share" "$base" "$base/$release" "$base/${now:-$release}"; do
        why=$(unsafe_dir "$d")
        [ -z "$why" ] || { echo "$why"; return; }
    done
    f=$base/$now/installed.txt
    if [ -n "$now" ]; then
        if [ -L "$f" ]; then echo "$f is a link"; else others_write "$f"; fi
    fi
}

# Why this package may not be installed there, or nothing.
target_problem() {
    why=$(unsafe_target)
    [ -z "$why" ] || { echo "$why"; return; }
    up=$prefix
    while [ ! -d "$up" ]; do up=$(dirname -- "$up"); done
    if [ ! -w "$up" ] || [ ! -x "$up" ]; then
        # a prefix of the administrator with folders of the user in it is fine
        [ -w "$prefix/bin" ] && [ -w "$base" ] || { echo "you cannot write in $up"; return; }
    fi
    if [ -d "$base/$release" ] && [ ! -f "$base/$release/installed.txt" ]; then
        echo "$base/$release was not written by this installer"
        return
    fi
    if [ -e "$base/current" ] && [ ! -L "$base/current" ]; then
        echo "$base/current is not a link"
        return
    fi
    for m in $modules; do
        [ "$m" != console_ui ] || continue
        f=$prefix/bin/$m
        if [ -L "$f" ] || [ -e "$f" ]; then
            if [ -L "$f" ] || [ ! -f "$f" ] || [ "$(sed -n 2p "$f" 2>/dev/null)" != "$MARK" ]; then
                echo "$f exists and was not written by this installer; move it away or choose another --prefix"
                return
            fi
        fi
    done
    [ -n "$now" ] || return
    lost=
    for m in $(value_of "$base/$now" modules); do
        has_module "$m" || lost="$lost $m"
    done
    [ -z "$lost" ] || echo "the installed release $now also has:$lost. This package does not, and installing it would break that. Ask for one package with all of them, or run uninstall.sh first"
}

# ---- the checks --------------------------------------------------------------------
# What may have blocked file $2 with error text $1: hash and control.
blocked_by() {
    if [ -f "$2" ]; then
        rel=${2#"$root"/}
        hash=$(sed -n '/^[0-9a-f]\{64\}  /p' "$root/$list" | awk -v want="$rel" 'substr($0, 67) == want { print substr($0, 1, 64) }')
        echo "file    $2"
        [ -z "$hash" ] || echo "sha256  $hash"
    fi
    if [ "$(no_exec "$root")" = yes ]; then
        echo "control the file system of $root is mounted noexec"
    fi
    case $1 in *ermi*)
        [ "$fapolicyd" = no ] || echo "control fapolicyd is running and may refuse this file"
        if [ "$(cat /sys/fs/selinux/enforce 2>/dev/null)" = 1 ]; then
            echo "control SELinux is enforcing and may refuse this file"
        fi
        echo "Approving the file is up to the administrator of this machine." ;;
    esac
}

no_exec() {     # is the file system that holds (or will hold) folder $1 mounted noexec
    "$py" -I -c 'import os, sys
p = os.path.abspath(sys.argv[1])
while not os.path.exists(p):
    p = os.path.dirname(p)
print("yes" if os.statvfs(p).f_flag & os.ST_NOEXEC else "no")' "$1" 2>/dev/null
}

fapolicyd=no
find_fapolicyd() {
    if grep -qx fapolicyd /proc/[0-9]*/comm 2>/dev/null; then
        fapolicyd=yes
    elif command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet fapolicyd 2>/dev/null; then
        fapolicyd=yes
    fi
}

# Import modules from the lib folder $1; the compiled files there are not used
# and none are written.
TRY='import importlib, sys
sys.path[:] = [sys.argv[1]] + [p for p in sys.path if p]
try:
    for name in sys.argv[2].split():
        importlib.import_module(name)
    top = sys.modules[sys.argv[2].split()[0]]
    said = getattr(top, "__version__", "")
    ui = sys.modules.get("console_ui")
    if ui is not None:
        said += " " + ui.core_backend()
    print("ok " + said)
except BaseException as e:
    path = getattr(e, "filename", None) or getattr(e, "path", None) or ""
    print("%s: %s" % (type(e).__name__, " ".join(str(e).split())))
    print(path)'
try_import() {
    "$py" -I -B -X pycache_prefix=/dev/null/none -c "$TRY" "$1" "$2" 2>&1 </dev/null
}

check_core() {
    if [ "$rust" != yes ]; then
        ok "Rust core: not in this package"
        return
    fi
    if has_module connav; then
        bad=fail; so="connav needs it"
    else
        bad=note; so="the programs run in Python"
    fi
    why=$(core_obstacle)
    if [ -n "$why" ]; then
        $bad "Rust core: $why; $so"
        return
    fi
    got=$(CONUI_CORE=rust try_import "$root/lib" "console_ui_core console_ui")
    case $got in "ok "*)
        ok "Rust core: loads in Python $py_version"
        return ;;
    esac
    if [ "$root" = "$here" ] && [ "$(no_exec "$here")" = yes ] && [ "$(no_exec "$prefix")" = no ]; then
        note "Rust core: cannot be tried before the install, this folder is mounted noexec"
        return
    fi
    $bad "Rust core: does not load; $so"
    more "$(printf '%s\n' "$got" | sed -n 1p)"
    more "$(blocked_by "$got" "$(printf '%s\n' "$got" | sed -n '2,$p' | tail -n 1)")"
}

# The program that hands the questions of ssh to connav. Started without a
# channel it says nothing and ends with 1; 126 is what sh says when it may not
# start it.
check_helper() {
    [ -f "$1" ] || return
    env -i "$1" >/dev/null 2>&1 </dev/null
    [ $? -ne 1 ] || return
    if [ "$root" = "$here" ] && [ "$(no_exec "$here")" = yes ] && [ "$(no_exec "$prefix")" = no ]; then
        return
    fi
    note "connav: its helper program does not start; ssh cannot ask for a password then, keys and the agent work"
    more "$(blocked_by "Permission denied" "$1")"
}

check_modules() {
    for m in $modules; do
        case $m in
            console_ui) names="console_ui" ;;
            conmux) names="conmux conmux.__main__ conmux.cli conmux.server conmux.core conmux.jobhost conmux.client_app" ;;
            connav) names="connav connav.__main__ connav._core" ;;
            *) names="$m $m.__main__" ;;
        esac
        got=$(try_import "$root/lib" "$names")
        case $got in
            "ok "*rust) ok "$m: loads, with the Rust core" ;;
            "ok "*) ok "$m: loads, in Python" ;;
            *)
                fail "$m: does not load"
                more "$(printf '%s\n' "$got" | tail -n 2 | sed -n 1p)"
                more "$(blocked_by "$got" "$(printf '%s\n' "$got" | tail -n 1)")" ;;
        esac
        [ "$m" != connav ] || check_helper "$root/lib/connav/_askpass"
    done
}

trusted=yes     # may modules from $root be loaded
check_installed() {
    if [ -z "$now" ]; then
        note "installed: nothing in $prefix yet"
        return
    fi
    if [ "$now" != "$release" ] || [ "$(value_of "$base/$now" modules)" != "$modules" ] ||
       [ "$(value_of "$base/$now" rust)" != "$rust" ]; then
        note "installed: $now ($(value_of "$base/$now" modules)), not this package"
        return
    fi
    if [ -n "$(unsafe_target)" ]; then
        trusted=no
        fail "installed: others could have changed $now (see target); nothing in it was started"
        return
    fi
    found=$(compare "$base/$now" installed.txt)
    wrong=$(printf '%s\n' "$found" | sed -n -e '/^bad /p' -e '/^extra /p')
    root=$base/$now list=installed.txt
    if [ -n "$wrong" ]; then
        trusted=no
        fail "installed: $now in $prefix is not as it was installed; nothing in it was started"
        more "$(show_problems "$wrong")"
    else
        ok "installed: $now in $prefix"
    fi
}

check_terminal() {
    got=$("$py" -I -c 'import locale, os, sys
term = os.environ.get("TERM", "")
code = locale.getpreferredencoding(False)
if not os.isatty(0) or not os.isatty(2):
    print("this is not a terminal; the programs need one")
elif term in ("", "dumb"):
    print("TERM is %r; the programs need a terminal that can move the cursor" % term)
elif code.lower().replace("-", "") != "utf8":
    print("the locale uses %s, not UTF-8; frames and symbols will look wrong" % code)
else:
    print("ok %s, %s" % (term, code))' 2>/dev/null)
    case $got in
        "ok "*) ok "terminal: ${got#ok }" ;;
        *) note "terminal: ${got:-not known}" ;;
    esac
}

check_path() {
    case ":${PATH-}:" in
        *":$prefix/bin:"* | *":$given/bin:"*) ;;
        *) note "PATH: $prefix/bin is not in it; start the programs with their full path or add the folder"; return ;;
    esac
    for m in $modules; do
        first=$(command -v "$m" 2>/dev/null) || continue
        if [ -f "$prefix/bin/$m" ] && [ "$first" != "$prefix/bin/$m" ] && [ "$first" != "$given/bin/$m" ]; then
            note "PATH: the command $m is $first, not $prefix/bin/$m"
            return
        fi
    done
    ok "PATH: has $prefix/bin"
}

run_checks() {
    root=$here list=SHA256SUMS
    find_fapolicyd
    if [ -n "$problems" ]; then
        fail "hashes: this package is not as it was made; nothing in it was started"
        more "$(show_problems "$problems")"
        return
    fi
    ok "hashes: every file is as listed in SHA256SUMS"
    if [ -n "$leftovers" ]; then
        note "hashes: not part of the package, and never installed:"
        more "$(show_problems "$(printf '%s\n' "$leftovers" | sed 's/^[a-z]* //')")"
    fi
    if [ -n "$py" ]; then
        ok "Python: $py_full at $py"
        if [ "$rust" = yes ]; then
            if cpu_fits; then ok "CPU: $machine"
            elif has_module connav; then fail "CPU: $machine, the binaries are for $need_machine"
            else note "CPU: $machine, the binaries are for $need_machine"; fi
            if glibc_fits; then ok "glibc: $libc ($need_glibc or newer is needed)"
            elif has_module connav; then fail "glibc: $libc, the binaries need $need_glibc or newer"
            else note "glibc: $libc, the binaries need $need_glibc or newer"; fi
        else
            ok "CPU: $machine (this package has no binaries)"
            ok "glibc: $libc (this package has no binaries)"
        fi
        check_installed
        if [ "$trusted" = yes ]; then
            check_core
            check_modules
        fi
        check_terminal
    else
        fail "Python: $py_problem"
        check_installed
    fi
    why=$(target_problem)
    if [ -n "$why" ]; then
        fail "target: $why"
    elif [ -n "$py" ] && [ "$(no_exec "$prefix")" = yes ]; then
        note "target: the file system of $prefix is mounted noexec: start the programs with sh PATH, and binaries cannot load"
    else
        ok "target: $prefix"
    fi
    if [ "$fapolicyd" = yes ]; then
        note "fapolicyd: is running; it may refuse files its administrator has not approved"
    else
        ok "fapolicyd: is not running"
    fi
    check_path
}

# ---- start -------------------------------------------------------------------------
problems=; leftovers=
read_package

if [ "$check_only" = yes ]; then
    find_python
    set_target
    # after the install: the Python the start scripts use, not another one
    if [ -z "$python" ] && [ -n "$now" ] && [ -z "$(unsafe_target)" ]; then
        used=$(value_of "$base/$now" python)
        if [ -n "$used" ] && [ "$used" != "$py" ]; then
            python=$used py= py_full=
            find_python
            [ -n "$py" ] || py_problem="$py_problem. The start scripts in $prefix/bin use it; run install.sh again"
        fi
    fi
    run_checks
    [ "$failed" = no ]
    exit
fi

if [ -n "$problems" ]; then
    show_problems "$problems" >&2
    die "this package is not as it was made; nothing was installed"
fi
find_python
[ -n "$py" ] || die "$py_problem. Nothing was installed"
set_target
why=$(target_problem)
[ -z "$why" ] || die "$why. Nothing was installed"
if [ "$rust" = yes ] && has_module connav; then
    why=$(core_obstacle)
    [ -z "$why" ] || die "connav needs its binaries: $why. Nothing was installed"
fi

stage=$base/.new.$$
old=$base/.old.$$
tidy() {
    if [ -d "$old" ]; then
        if [ -e "$base/$release" ]; then rm -rf -- "$old"; else mv -- "$old" "$base/$release"; fi
    fi
    rm -rf -- "$stage"
    rm -f -- "$prefix"/bin/.*.new.$$
}
trap tidy EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# the folders this installer makes in the prefix; uninstall.sh takes them away
made=
for r in "$base"/*/installed.txt; do
    [ -f "$r" ] && made="$made $(sed -n 's/^dir=//p' "$r" | tr '\n' ' ')"
done
for d in bin share; do
    [ -d "$prefix/$d" ] || made="$made $d"
done
mkdir -p -- "$prefix/bin" "$base" || die "cannot write in $prefix"
# look again: somebody may have been faster while the folders were made
why=$(unsafe_target)
[ -n "$why" ] || [ "$(cd -- "$base" && pwd -P)" = "$base" ] || why="$base has become a link"
[ -z "$why" ] || die "$why. Nothing was installed"
mkdir -- "$stage" || die "cannot write in $prefix"

# Copy only what SHA256SUMS lists, and hash what is written.
"$py" -I -c 'import hashlib, os, sys
here, stage, made = sys.argv[1:4]
heads = sys.argv[4:]
out = ["# written by install.sh, read by uninstall.sh"] + heads
out += ["dir=" + d for d in ("bin", "share") if d in made.split()]
with open(os.path.join(here, "SHA256SUMS"), encoding="ascii") as f:
    lines = f.read().splitlines()
for line in lines:
    want, path = line[:64], line[66:]
    if path != "run.py" and not path.startswith("lib/"):
        continue
    with open(os.path.join(here, path), "rb") as f:
        data = f.read()
    if hashlib.sha256(data).hexdigest() != want:
        sys.exit("install.sh: %s has changed since it was checked" % path)
    target = os.path.join(stage, path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    # a program, not a library: it needs the right to be started
    mode = 0o777 if data[:4] == b"\x7fELF" and ".so" not in os.path.basename(path) else 0o666
    with open(target, "xb", opener=lambda name, flags: os.open(name, flags, mode)) as f:
        f.write(data)
    out.append(line)
with open(os.path.join(stage, "installed.txt"), "xb") as f:
    f.write(os.fsencode("\n".join(out) + "\n"))' "$here" "$stage" "$made" \
    "release=$release" "modules=$modules" "rust=$rust" "python=$py" || die "cannot copy the files; nothing was installed"

"$py" -I -m compileall -q -s "$stage" -p "$base/$release" "$stage/lib" ||
    note "some files could not be compiled ahead; the programs start slower"

rename() { "$py" -I -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$1" "$2"; }

if [ -d "$base/$release" ]; then
    rename "$base/$release" "$old" || die "cannot replace $base/$release"
fi
rename "$stage" "$base/$release" || die "cannot write $base/$release"

quoted() { printf "'%s'" "$(printf '%s\n' "$1" | sed "s/'/'\\\\''/g")"; }
for m in $modules; do
    [ "$m" != console_ui ] || continue
    new=$prefix/bin/.$m.new.$$
    printf '#!/bin/sh\n%s\nexec %s %s %s "$@"\n' "$MARK" "$(quoted "$py")" \
        "$(quoted "$base/current/run.py")" "$m" > "$new" && chmod 755 "$new" &&
        mv -f -- "$new" "$prefix/bin/$m" || die "cannot write $prefix/bin/$m"
done

ln -s "$release" "$stage" && rename "$stage" "$base/current" || die "cannot set the link $base/current"
before=$now
now=$release
[ ! -d "$old" ] || rm -rf -- "$old"

echo "Installed $release ($modules) in $prefix"
if [ -n "$before" ] && [ "$before" != "$release" ]; then
    echo "The release before stays. To go back: ln -sfn $before $(quoted "$base/current")"
fi
run_checks
if [ "$failed" = yes ]; then
    echo "The files are in place, but the check above found a problem." >&2
    exit 1
fi
