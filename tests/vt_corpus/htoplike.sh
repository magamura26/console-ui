#!/bin/sh
# A screen in the manner of htop (not on the target): alternate screen, meters
# with cursor addressing, a reverse-video header, a function-key bar, repaints
# that touch only the cells that changed, a scroll region for the process list.
printf '\033[?1049h\033[22;0;0t\033[1;30r\033(B\033[m\033[4l\033[?7h\033[?1h\033=\033[?25l\033[H\033[2J'
meter() {   # meter ROW COL LABEL FILL
    printf '\033[%d;%dH\033[36m%-3s\033[1;30m[\033[0;32m%s\033[31m%s\033[0m%*s\033[1;30m%5.1f%%\033[1;30m]\033[m' \
        "$1" "$2" "$3" "$(printf '%*s' "$4" '' | tr ' ' '|')" "$(printf '%*s' $(($4 / 4)) '' | tr ' ' '|')" \
        $((34 - $4 - $4 / 4)) '' "$(($4 * 3)).0"
}
frame=0
while [ $frame -lt 3 ]; do
    meter 2 3 1 $((6 + frame * 5)); meter 2 52 3 $((12 - frame * 3))
    meter 3 3 2 $((20 - frame * 4)); meter 3 52 4 $((3 + frame * 7))
    printf '\033[4;3H\033[36mMem\033[1;30m[\033[0;32m||||||||\033[34m|||\033[33m||||||||||\033[1;30m%20s2.31G/15.6G]\033[m' ''
    printf '\033[4;52H\033[36mTasks: \033[1;36m%d\033[0;36m, \033[1;32m%d\033[0;32m thr\033[36m; \033[1;32m%d\033[0;36m running\033[m\033[K' $((41 + frame)) $((77 + frame * 2)) $((1 + frame))
    printf '\033[6;1H\033[30;42m    PID USER       PRI  NI  VIRT   RES   SHR S  CPU%% MEM%%   TIME+  Command%33s\033[m' ''
    p=0
    while [ $p -lt 22 ]; do
        pid=$((1000 + p * 37 + frame))
        printf '\033[%d;1H' $((7 + p))
        if [ $p -eq $((frame + 2)) ]; then printf '\033[30;46m'; fi
        printf '%7d root        20   0 %5dM %4dM %4dM S %5.1f %4.1f  0:%02d.%02d ' "$pid" $((100 + p * 13)) $((p * 7 + 3)) $((p * 3 + 1)) "$(((22 - p) * 3 % 97)).$frame" "$((p % 9)).$((p % 7))" $((p * 3 % 60)) $((p * 17 % 100))
        if [ $p -eq $((frame + 2)) ]; then printf '/usr/bin/worker --id %d\033[K\033[m' "$p"; else printf '\033[32m/usr/bin/\033[m\033[1mworker\033[m --id %d\033[K' "$p"; fi
        p=$((p + 1))
    done
    printf '\033[30;1H'
    k=1
    for name in Help Setup Search Filter Tree SortBy Nice- Nice+ Kill Quit; do
        printf '\033[m F%d\033[30;46m%-6s' "$k" "$name"
        k=$((k + 1))
    done
    printf '\033[K\033[m'
    # a scroll of the process list inside its region, as on Page Down
    printf '\033[7;29r\033[29;1H\n\033[7;1H\033[M\033[1;30r'
    frame=$((frame + 1))
done
printf '\033[30;1H\033[m\033[K\033[?25h\033[?1l\033>\033[23;0;0t\033[?1049l'
