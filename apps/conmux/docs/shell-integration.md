# Shell integration

`conmux shell-init bash|zsh` prints a snippet; it is never written anywhere by conmux. Source it from your rc file:

```sh
eval "$(conmux shell-init bash)"     # ~/.bashrc, after PS1 is set
eval "$(conmux shell-init zsh)"      # ~/.zshrc
```

It does nothing outside a conmux pane (`CONMUX` unset) and runs once per shell. The shell then emits OSC 133 marks (`A` prompt starts, `B` the command line starts, `C` its output starts, `D;status` it ended) and OSC 7 (the working directory). conmux uses them for:

- copy mode: `[` / `]` (or Alt+Up / Alt+Down) jump to the previous / next prompt, `o` selects the output of the command under the cursor (the lines between its `C` and `D` marks); the same from outside copy mode with the commands "Previous prompt", "Next prompt", "Select last output" (View menu);
- the exit status and duration of the last command, drawn at the right end of the pane border (in the border row above the pane, next to its title; a pane on the top row of the screen uses the row below it when no other badge is there; a pane with a border on neither side shows none there; the active pane's is always in the status line, in brackets): `✓ 3.2s` (status 0), `✗ 2 41s` (status 2, 41 seconds), `· 3.2s` (no status given). Durations: `3.2s`, `41s`, `2m05s`, `1h03m`. The duration is the time between the reads of the PTY that carried the `C` and the `D` mark, so it is accurate to a few milliseconds, not to the shell's own clock;
- "notify when this command finishes" (`triggers.md`) and, through OSC 7, the directory that session resurrection saves.

A pane whose shell sends no marks has none of this: the jump commands say "no marks in this pane", no badge is drawn.
