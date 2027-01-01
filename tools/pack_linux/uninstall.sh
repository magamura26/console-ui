#!/bin/sh
# Remove what install.sh installed:
#
#     sh uninstall.sh [--prefix DIR]                  everything (default prefix: ~/.local)
#     sh uninstall.sh --release NAME [--prefix DIR]   one release that is not in use
#     --force                                         also while a conmux server runs from it
#
# It removes the files installed.txt lists, the files Python compiled from
# them, the start scripts and the folders that are empty then. Settings and
# saved sessions stay.
set -u
unset CDPATH

MARK='# conui start script, written by install.sh'

die() {
    printf 'uninstall.sh: %s\n' "$*" >&2
    exit 1
}

usage() {
    sed -n '2,6s/^# \{0,1\}//p' "$0"
}

prefix=
only=
force=no
while [ $# -gt 0 ]; do
    case $1 in
        --prefix=*) prefix=${1#*=}; [ -n "$prefix" ] || die "--prefix needs a folder" ;;
        --release=*) only=${1#*=}; [ -n "$only" ] || die "--release needs a name" ;;
        --prefix) [ -n "${2-}" ] || die "--prefix needs a folder"; prefix=$2; shift ;;
        --release) [ -n "${2-}" ] || die "--release needs a name"; only=$2; shift ;;
        --force) force=yes ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "unknown argument: $1" ;;
    esac
    shift
done
if [ -z "$prefix" ]; then
    [ -n "${HOME-}" ] || die "HOME is not set: name a folder with --prefix"
    prefix=$HOME/.local
fi
base=$prefix/share/conui
[ ! -L "$prefix" ] && [ ! -L "$prefix/share" ] && [ ! -L "$base" ] || die "$base is or lies in a link"
[ -d "$base" ] || die "nothing is installed in $prefix"
prefix=$(cd -- "$prefix" && pwd) || die "cannot read $prefix"
base=$prefix/share/conui

safe_name() (
    LC_ALL=C; export LC_ALL
    case $1 in ''|.*|-*|*[!A-Za-z0-9._+-]*) exit 1 ;; esac
)

value_of() {    # the value of key $2 in installed.txt of release $1
    sed -n "s/^$2=//p" "$base/$1/installed.txt" 2>/dev/null | sed -n 1p
}

releases=
for f in "$base"/*/installed.txt; do
    [ -f "$f" ] || continue
    r=${f%/installed.txt}
    [ ! -L "$r" ] || continue
    r=${r##*/}
    safe_name "$r" && releases="$releases $r"
done
[ -n "$releases" ] || die "nothing is installed in $prefix"
now=
[ ! -L "$base/current" ] || now=$(readlink "$base/current")

gone=$releases
rest=
if [ -n "$only" ]; then
    case " $releases " in *" $only "*) ;; *) die "$only is not installed; installed:$releases" ;; esac
    for r in $releases; do [ "$r" = "$only" ] || rest="$rest $r"; done
    if [ -n "$rest" ]; then
        gone=$only
        [ "$only" != "$now" ] || die "$only is in use. Change to another one first (ln -sfn NAME '$base/current'), installed:$rest"
    fi
fi

# ---- a conmux server that runs from here -------------------------------------------
servers() {
    lib=$(cd -- "$base/current/lib" 2>/dev/null && pwd -P) || return
    for f in $(grep -l -a -e 'conmux\.server' -e '^conmux-ptyhost' /proc/[0-9]*/cmdline 2>/dev/null); do
        pid=${f#/proc/} pid=${pid%/cmdline}
        # its first PYTHONPATH entry is the folder it was started from
        path=$(tr '\0' '\n' 2>/dev/null < "/proc/$pid/environ" | sed -n 's/^PYTHONPATH=\([^:]*\).*/\1/p')
        [ -n "$path" ] && [ "$(cd -- "$path" 2>/dev/null && pwd -P)" = "$lib" ] || continue
        echo "$pid $(tr '\0' ' ' 2>/dev/null < "/proc/$pid/cmdline")"
    done
}
if [ "$force" = no ] && [ -z "$rest" ]; then
    running=$(servers)
    if [ -n "$running" ]; then
        printf '%s\n' "$running" >&2
        die "a conmux server runs from here (process above). End it with conmux kill-server, or use --force. Nothing was removed"
    fi
fi

# ---- remove ------------------------------------------------------------------------
# The paths of installed.txt, only those that stay inside the release folder.
files() {
    LC_ALL=C awk '/^[0-9a-f]+  / && length($0) > 66 { p = substr($0, 67); q = "/" p "/"
        if (p !~ /[^A-Za-z0-9._+\/-]/ && q !~ /\/\// && q !~ /\/\.\.?\// && p !~ /^-/) print p }' installed.txt
}

remove_release() (
    cd -- "$base/$1" || exit 1
    strange=$(find . -type l | sed -n 1p)
    [ -z "$strange" ] || die "$base/$1/$strange is a link the installer did not make; $1 was not removed"
    # __pycache__/NAME.<tag>.pyc belongs to the listed NAME.py
    find . -type f -path '*/__pycache__/*.pyc*' | sed 's/^\.\///' | LC_ALL=C awk '
        NR == FNR { if ($0 ~ /^[0-9a-f]+  /) known[substr($0, 67)] = 1; next }
        /[^A-Za-z0-9._+\/-]/ { next }
        { dir = $0; sub(/__pycache__\/[^\/]*$/, "", dir)
          name = $0; sub(/^.*\//, "", name); sub(/\..*$/, "", name)
          if ((dir name ".py") in known) print }' installed.txt - | xargs rm -f --
    files | xargs rm -f --
    rm -f -- installed.txt
    find . -depth ! -name . -type d -exec rmdir -- {} \; 2>/dev/null
    left=$(find . ! -type d | sed 's/^\.\///' | sed -n 1,10p)
    cd -- "$base" || exit 1
    if [ -n "$left" ]; then
        echo "Left in $base/$1, not from the installer:"
        printf '%s\n' "$left" | sed 's/^/    /'
    else
        rmdir -- "$1"
    fi
)

made=
kept=
for r in $releases; do made="$made $(sed -n 's/^dir=//p' "$base/$r/installed.txt" | tr '\n' ' ')"; done
for r in $rest; do kept="$kept $(value_of "$r" modules)"; done
status=0
for r in $gone; do
    mods=$(value_of "$r" modules)
    remove_release "$r" || { status=1; kept="$kept $mods"; continue; }
    for m in $mods; do
        safe_name "$m" || continue
        case " $kept " in *" $m "*) continue ;; esac
        f=$prefix/bin/$m
        if [ -f "$f" ] && [ ! -L "$f" ] && [ "$(sed -n 2p "$f")" = "$MARK" ]; then rm -f -- "$f"; fi
    done
    echo "Removed $r from $prefix"
done
if [ -L "$base/current" ] && [ ! -e "$base/current" ]; then rm -f -- "$base/current"; fi
[ -n "$rest" ] || rmdir -- "$base" 2>/dev/null
if [ ! -d "$base" ]; then
    for d in share bin; do
        case " $made " in *" $d "*) rmdir -- "$prefix/$d" 2>/dev/null ;; esac
    done
    echo "Settings and saved state stay where they are:"
    any=no
    for d in "${XDG_CONFIG_HOME:-${HOME-}/.config}/conui" "${XDG_CONFIG_HOME:-${HOME-}/.config}/conmux" \
             "${XDG_STATE_HOME:-${HOME-}/.local/state}/conmux"; do
        [ ! -d "$d" ] || { echo "    $d"; any=yes; }
    done
    [ "$any" = yes ] || echo "    none found"
fi
exit $status
