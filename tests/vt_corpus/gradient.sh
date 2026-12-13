#!/bin/sh
# Truecolour gradients: one colour per cell, background and foreground.
y=0
while [ $y -lt 8 ]; do
    x=0
    while [ $x -lt 96 ]; do
        printf '\033[48;2;%d;%d;%dm ' $((x * 255 / 95)) $((y * 32)) $((255 - x * 255 / 95))
        x=$((x + 1))
    done
    printf '\033[0m\n'
    y=$((y + 1))
done
x=0
while [ $x -lt 96 ]; do
    printf '\033[38;2;%d;%d;0m\342\226\210' $((x * 255 / 95)) $((255 - x * 255 / 95))
    x=$((x + 1))
done
printf '\033[0m\n'
x=16
while [ $x -lt 232 ]; do
    printf '\033[48;5;%dm%3d' "$x" "$x"
    [ $(((x - 15) % 36)) -eq 0 ] && printf '\033[0m\n'
    x=$((x + 1))
done
printf '\033[0m\n\033[38:2::255:128:0mcolon form\033[0m \033[4:3m\033[58;5;196mcurly\033[0m\n'
