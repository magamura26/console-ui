# Monitors and triggers

Shell integration (OSC 133 marks, `conmux shell-init`) is in `shell-integration.md`; notify-when-finished uses its marks.

## Monitors (per pane, View menu / palette; or `set-monitor`)

| Monitor | What it does |
|---|---|
| Activity | output in a pane nobody is looking at (not in the window shown to an attached client; every pane counts while the session is detached) sets `PF_ACTIVITY` (window flag `#` in the status line) and raises one toast; it ends when the pane is seen |
| Silence N s | no output for N seconds sets `PF_SILENCE` (window flag `~`), raises a toast and a bell; the next output clears it and re-arms the monitor. One timer, armed by output, none while the pane is silent already or the monitor is off |
| Notify when finished | one shot: with OSC 133 marks the next `D` mark raises a toast (with the exit status and duration) and a bell; in a pane without marks, 10 s (or the value given) of silence does |

Nothing runs while no monitor is armed: no timer, no polling.

## Triggers

A trigger is a regular expression on the **finished lines** of a pane's output (bytes up to a newline, escape sequences removed, only while the pane is on the main screen) and the actions to take when one matches. They come from exactly two places: `~/.config/conmux/triggers.json` (the user's own file: owned by the user, not writable by group or others, in a directory with the same rule, at most 256 KiB; read when the server starts and on `trigger-reload`), and `trigger-add` from a read-write client (kept until the server stops). Pane output can match a trigger; it can never define one and is never part of a command line.

```json
{
  "version": 1,
  "triggers": [
    {
      "name": "errors",
      "match": "\\b(ERROR|FATAL)\\b",
      "ignore_case": false,
      "session": "build",
      "min_interval": 5,
      "actions": [
        {"toast": "error in the log: {line}", "level": "warn"},
        {"bell": true},
        {"bookmark": "ERROR: {line}"},
        {"command": ["notify-send", "conmux", "an error was printed"]}
      ]
    }
  ]
}
```

| Key | Meaning |
|---|---|
| `name` | 1 to 64 characters of `A-Z a-z 0-9 _ . -`; default `t1`, `t2`, ... |
| `match` | Python regular expression (`re.search`), at most 1024 characters |
| `ignore_case` | default false |
| `session` | only panes of that session (default: every pane) |
| `min_interval` | seconds, 0.1 to 86400, default 1: after acting for a pane the trigger stays quiet for this long for that pane; matches in between are counted and the next toast says `(+N more)` |
| `actions` | 1 to 8 of: `{"toast": TEXT, "level": "info"\|"warn"\|"error"}`, `{"bell": true}`, `{"bookmark": TEXT}` (a user bookmark in the pane's recording and flight recorder; nothing when the pane has neither), `{"command": [PROGRAM, ARG...]}` |

`{line}` in a toast or bookmark text is replaced by the matched line (control characters removed, 120 characters). It is **not** substituted into a command: a command is an argument list that is started without a shell (no pipes, no variables), with the matched line in the environment variable `CONMUX_MATCH` (and `CONMUX_PANE`, `CONMUX_SESSION`, `CONMUX_TRIGGER`), stdin and output on `/dev/null`, working directory `/`, in its own session. A trigger runs one command at a time, at most four run at once, and one that runs longer than 60 s is killed.

Cost control: of each read of a pane, at most the newest 256 finished lines are matched and at most 0.4 ms is spent (the rest of a flood is counted in `stats` as `skipped`, not matched). `conmux triggers` shows the counters of a running server (matched, acted, suppressed); `conmux triggers --check` validates the file.

A file that is not valid is reported (server log, `trigger-reload`, `conmux triggers`) and none of its triggers is active; the server keeps running.

What does not survive: monitors and triggers added with `trigger-add` live in the server process, so `conmux upgrade`, a crash restart and a server restart forget them (the triggers file is read again; session resurrection does not save monitors).
