#!/bin/sh
# Start a program from this folder, with nothing installed:
#     sh run.sh [--python PATH] PROGRAM [ARGUMENT ...]
here=$(unset CDPATH; cd -- "$(dirname -- "$0")" && pwd) || exit 1

new_enough() {
    "$1" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1 </dev/null
}

if [ "${1-}" = --python ]; then
    [ $# -ge 2 ] || { echo "run.sh: --python needs a path" >&2; exit 2; }
    if ! new_enough "$2"; then
        echo "run.sh: $2 does not run or is older than Python 3.9" >&2
        exit 1
    fi
    python=$2
    shift 2
else
    python=
    for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python3; do
        if command -v "$name" >/dev/null 2>&1 && new_enough "$name"; then
            python=$name
            break
        fi
    done
    if [ -z "$python" ]; then
        echo "run.sh: Python 3.9 or newer is needed and was not found; name one with --python PATH" >&2
        exit 1
    fi
fi
exec "$python" "$here/run.py" "$@"
