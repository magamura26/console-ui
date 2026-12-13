#!/bin/sh
# What `git log --graph --oneline --color` prints (git is not on the target).
c() { printf '\033[%sm%s\033[m' "$1" "$2"; }
n=0
while [ $n -lt 14 ]; do
    h=$(printf '%07x' $((n * 7919 + 1048583)))
    c 31 '*'; printf ' '; c 33 "$h"
    if [ $n -eq 0 ]; then printf ' '; c 33 '('; c '1;36' 'HEAD -> '; c '1;32' 'main'; c 33 ', '; c '1;31' 'origin/main'; c 33 ')'; fi
    printf ' Merge branch topic-%d\n' "$n"
    c 31 '|'; c 32 '\'; printf '\n'
    c 31 '|'; printf ' '; c 32 '*'; printf ' '; c 33 "$(printf '%07x' $((n * 104729 + 2097169)))"
    printf ' topic-%d: change the parser, with a subject line that is long enough to reach the margin and wrap\n' "$n"
    c 31 '|'; printf ' '; c 32 '*'; printf ' '; c 33 "$(printf '%07x' $((n * 1299709 + 4194319)))"
    printf ' topic-%d: tests\n' "$n"
    c 31 '|'; c 31 '/'; printf '\n'
    n=$((n + 1))
done
c 31 '*'; printf ' '; c 33 '0000001'; printf ' Initial commit\n'
