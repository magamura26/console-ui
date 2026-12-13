#!/bin/sh
# A progress bar as build tools draw it: CR, a coloured bar, erase to the end.
i=0
printf 'Downloading packages\n'
while [ $i -le 50 ]; do
    done_=$(printf '%*s' "$i" '' | tr ' ' '#')
    rest=$(printf '%*s' $((50 - i)) '')
    printf '\r\033[1;34m[\033[32m%s\033[0m%s\033[1;34m]\033[0m %3d%% \033[K' "$done_" "$rest" $((i * 2))
    i=$((i + 5))
done
printf '\n\033[?25l'
for f in alpha beta gamma delta; do
    printf '\r\033[2Kunpacking %s ...' "$f"
    printf '\033[s\033[1;90H\033[7m %5s \033[0m\033[u' "$f"
done
printf '\r\033[2Kdone\033[?25h\n'
