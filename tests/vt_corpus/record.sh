#!/bin/sh
# Records the conformance corpus of console_ui.vt (conmux plan U3.7).
#
#   sh tests/vt_corpus/record.sh            (on the target box, from the repository)
#
# Every stream is what a program wrote to a 100x30 terminal with
# TERM=xterm-256color, taken with `script -q -T`. Keys for the interactive
# programs come from a pipe with pauses. The work is done in a fresh
# directory under /tmp; only the *.raw files are copied here. The goldens
# are made from them by tests/vt_corpus/make_golden.py and read by eye.
#
# bash, vim, less, man, top and ls are the real programs. htop and git are
# not installed on the target (and nothing may be installed for this), so
# `htoplike.sh` draws a screen with what htop uses (alternate screen, cursor
# addressing, coloured meters, a function-key bar, periodic repaints) and
# `gitgraph.sh` prints what `git log --graph --oneline --color` prints.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d /tmp/vtcorpus.XXXXXX)
trap 'rm -rf "$W"' EXIT
cd "$W"
export TERM=xterm-256color LC_ALL=C.utf8 COLUMNS= LINES=
unset COLUMNS LINES
SIZE='stty rows 30 cols 100'

seq 1 400 | sed 's/.*/line & of the sample file: the quick brown fox jumps over the lazy dog/' > sample.txt
cat > sample.c <<'C'
#include <stdio.h>

/* a small file for the editor */
int main(int argc, char **argv)
{
    for (int i = 0; i < argc; i++) {
        printf("%d: %s\n", i, argv[i]);
    }
    return 0;
}
C

rec() {     # rec NAME COMMAND   (keys on stdin)
    name=$1
    shift
    script -q -T "$W/$name.tim" -c "$SIZE; $*" "$W/$name.out" >/dev/null 2>&1
    python3 - "$W/$name.out" "$HERE/$name.raw" <<'PY'
import sys
data = open(sys.argv[1], "rb").read()
data = data[data.index(b"\n") + 1:]             # "Script started on ..."
end = data.rfind(b"\nScript done on ")
if end >= 0:
    data = data[:end]
open(sys.argv[2], "wb").write(data)
print("%-12s %7d bytes" % (sys.argv[2].rsplit("/", 1)[-1], len(data)))
PY
}

keys() {    # keys PAUSE STRING...   each string after a pause
    pause=$1
    shift
    sleep 1
    for k in "$@"; do
        printf '%b' "$k"
        sleep "$pause"
    done
}

keys 0.4 'echo hello world\n' 'printf "\\033[1;31mred\\033[0m and \\033[4mline\\033[0m\\n"\n' \
    'ls --color=always /etc | head -4\n' 'for i in 1 2 3; do echo "row $i"; done\n' \
    'echo a-long-command-line-that-is-edited' '\001' 'true; ' '\005' '\010\010\010\010\010\010 ok\n' \
    'cd /tmp && pwd\n' 'exit\n' \
    | rec bash "env -i TERM=$TERM LC_ALL=$LC_ALL PATH=/usr/bin:/bin HOME=$W PS1='\\[\\033[32m\\]corpus\\[\\033[0m\\]:\\w\\$ ' bash --norc --noprofile -i"

keys 0.4 ':set nu\r' '\006' '\006' 'G' 'gg' '5j' 'ddp' 'itext with \t tab\033' '/line 2\r' 'n' \
    ':set hlsearch\r' '\014' ':vsplit sample.c\r' ':syntax on\r' '\027l' '10j' ':q!\r' ':q!\r' \
    | rec vim "vim -u NONE -N sample.txt"

keys 0.4 ' ' ' ' 'b' '/line 17\r' 'n' 'G' 'g' '50g' '-N' 'j' 'j' 'k' 'q' \
    | rec less "less sample.txt"

keys 0.5 ' ' ' ' '/color\r' 'q' \
    | rec man "MANPAGER=less MANWIDTH=100 man ls"

keys 2 '' | rec top "top -d 0.5 -n 3"

keys 0.2 '' | rec ls_color "ls --color=always -la /usr/bin | head -120; ls --color=always -C /etc"

keys 0.2 '' | rec progress "sh $HERE/progress.sh"
keys 0.2 '' | rec gradient "sh $HERE/gradient.sh"
keys 0.2 '' | rec gitgraph "sh $HERE/gitgraph.sh"
keys 0.2 '' | rec htoplike "sh $HERE/htoplike.sh"
