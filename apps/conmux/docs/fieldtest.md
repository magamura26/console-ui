# Field test

`conmux fieldtest` runs your own workloads through what conmux is for: they keep running while no client is attached, the client's link drops the way a dead SSH connection drops, a new client comes back later, and nothing was lost. It is the acceptance test of detach and reattach and, with a `copy` block, of the file manager's detach-proof jobs.

```
conmux fieldtest example > ~/.config/conmux/fieldtest.json   # then fill it in
chmod 600 ~/.config/conmux/fieldtest.json
conmux fieldtest check                                       # starts nothing
conmux fieldtest run --hold 1800                             # the test
conmux fieldtest run --demo --hold 60                        # a dry run with stand-ins
```

Options: `-c FILE` another configuration file, `-L SERVER` the conmux server (default: the file's `"server"`), `--hold SECS` how long the clients stay away (default: the file's `"hold"`, else 600), `--report FILE` where the text report goes (default `~/.local/state/conmux/fieldtest/DATE.txt`; the JSON goes beside it as `.json`, the files of the checks into `.work/`). Without an action, `check` runs.

## What you put into the file

The file is yours: it must be owned by you and not writable by group or others, and so must its directory (the same rule as `layouts/` and `triggers.json`); a file that breaks it is refused. Lines whose first non-blank characters are `//` are comments; keys that start with `_` are ignored. `conmux fieldtest example` prints the file below with `<...>` placeholders; `check` and `run` refuse a file that still holds one and name where.

| Key | Meaning |
|---|---|
| `version` | `1` |
| `server` | the conmux server the sessions run in (`-L NAME`, default `default`); it is started when it does not run |
| `hold` | seconds the clients stay away (default 600; `--hold` overrides) |
| `size` | `[columns, rows]` of the test's own client terminals (default `[120, 40]`); the sessions are created at that size, so attaching resizes nothing |
| `sessions` | 1 to 16 sessions, below |

Per session:

| Key | Meaning |
|---|---|
| `name` | the conmux session's name (`A-Z a-z 0-9 _ . -`); a session of that name must not exist in the server yet |
| `cwd` | the absolute directory the command starts in (default your home) |
| `command` | a list of arguments, run without a shell; or one string, split as a shell would split it and run without one, unless `shell` says otherwise |
| `shell` | `true` runs the string through `/bin/sh -c`; an absolute path runs it through that shell (`"/bin/bash"`); default `false` |
| `env` | extra environment variables, `{"NAME": "value"}`, on top of the server's environment |
| `healthy` | a Python regular expression: a line of output that says the command is up and working; the test goes on only once every session printed one |
| `healthy_timeout` | seconds to wait for it (default 120) |
| `done` | optional: a line that says the command finished; it must then exit with `exit` |
| `exit` | the exit status expected after `done` (default 0) |
| `done_timeout` | seconds the test waits, after the `done` line, for the command to exit (default 600) |
| `copy` | optional, below |

`copy`: a file-manager pane opens in this session on `source` (right panel on `target`), and a copy of `source` into `target` starts as a job of the job host, so it runs on while no client is attached.

| Key | Meaning |
|---|---|
| `source` | the absolute directory (or file) to copy, for the backup the directory with its result |
| `target` | an existing directory on another volume; `<target>/<last part of source>` must not exist (the test overwrites nothing: `check` and `run` refuse otherwise) |
| `wait_done` | `false` (default): the copy starts at once, while the command runs; point `source` at the result of an earlier, finished backup. `true`: the copy starts after this session's `done` line (the backup is then over before the clients drop) |
| `timeout` | seconds the test waits for that `done` line, and after the hold for a copy still running (default 3600) |
| `limit` | bytes per second for the copy (default 0: no limit) |

For three typical workloads that means:

- `backup` (the backup job, started ad hoc): its program, arguments and directory; `healthy` a line it prints once it is under way (a "starting backup" line, the first bucket); `done` its last line ("backup complete" or what it prints), with `exit` 0; `done_timeout` longer than the backup can take after its last line. Choose `--hold` so the backup runs into the hold (the point is that it goes on while nobody is attached). With `copy`, `source` is where the backup writes its result and `target` a directory on another volume.
- `viz` (the viz server): its command line and the line it prints when it serves; no `done` (it runs on through the whole test).
- `emulator` (the emulator): its command line (with `"shell": true` if it holds pipes or redirections) and its ready line; no `done` unless it ends by itself.

A command whose output is a full-screen program (alternate screen) prints no finished lines: its `history` and `rewind` checks are then not applicable.

## What `run` does

1. Connects to the server (starts it if it does not run) on two control connections: one that commands, one read-only that receives every finished line of every pane (`subscribe output, exit`) and the job events. It changes no session it did not create.
2. Creates each session with `remain-on-exit` on (so that a command that ends keeps its pane, its history and its exit status), starts the command in it, records the pane's pid and waits until each printed its `healthy` line.
3. Attaches one real `conmux attach` client per session, each on a PTY the test opens itself (your terminal is not used; the test answers the client's terminal queries and reads what it paints).
4. With `copy`: opens the file-manager pane, starts the copy (`unattended: skip`, so no question waits for a client), and notes the panels' state once the client painted it.
5. Drops every client as a dead SSH link does: the PTY's master side is closed and the client gets SIGHUP. The client must end, and the session must stay, with no client.
6. Holds for `--hold` seconds; when a copy is still running then, it waits for it, at most its `timeout`. Every 10 s (and at each step) it samples the server, the PTY host and the job host (when one runs): RSS (`stats`, `job-status`: what `conmux stats --json` shows) and CPU ticks (utime + stime from `/proc/PID/stat`), and the lines each session printed.
7. Reattaches each session from a new client process (on a new PTY), lets it paint, reads the panels, and detaches it (`detach-client`). A session whose `done` line came is given `done_timeout` to exit.
8. Checks, writes the report, and leaves the sessions running (they are yours: `conmux attach -L SERVER -t NAME`, `conmux kill-session -L SERVER -t NAME`).

The test only waits on its connections, the clients' PTYs and pidfds (`select` with timeouts): it does not sleep. Two waits also ask again on a timer, because no event announces what they wait for: `list-clients` at most once a second while a new client attaches (and whenever it paints), and `list-sessions` every 0.1 s, for at most 10 s, until a dropped client's session shows no client. It loads no UI module; the clients are processes of their own. Only the commands of your file are run, as you; nothing from a pane's output, a file name or a regex match ever becomes a command.

## The checks

Each check has one verdict, `pass`, `fail` or `not applicable`, and one per session under it. A check fails when it fails for any session.

| Check | Passes when | How it is measured |
|---|---|---|
| `healthy` | every session printed its `healthy` line in time | regex over the finished lines (and the screen, for a line without a newline) |
| `detach` | every first client ended after SIGHUP with its terminal closed, and its session stayed with no client | the client is our child (exit status, killed by signal 1 is normal); `list-sessions` `attached` |
| `reattach` | a new client process attached to every session and painted | `list-clients` shows its pid on the session |
| `pids` | the pid of every pane that still runs is the one recorded at the start (`not applicable` for a command that ended) | `list-panes` |
| `history` | every line printed while detached is in the pane's history, with the same text | the lines received through the subscription while detached, against `copy-range` of the same absolute lines (`lines: true`); the pane's oldest line (`capture-pane -S -`) must be older than the first of them |
| `rewind` | every line printed while detached is in the pane's rewind ring (flight recorder), in order | `save-replay` of the window (minutes since the detach + 1) into the work directory, exported by `conmux replay --export-text`, the lines searched in order (blanks ignored: the ring holds screen rows) |
| `exit-status` | a session whose `done` line came exited with `exit` (`not applicable` without a `done` line) | the subscription's `exit` event |
| `alive` | no command ended except after its `done` line | `list-panes` `dead`; when it died is in the detail (while detached or not) |
| `no-restart` | the server, the PTY host and the job host are the processes they were, no job host was started again, every session and pane has its id and creation time | `stats`, `job-status` (`pid`, `spawns`), `list-sessions`, `list-panes` |
| `copy` | the copy job ended `done` with no error or skipped file, and every file of the source is in the copy with the same sha256 | a `checksum` job of the job host over the source writes `NAME-source.sha256`; the test rewrites its names to the copy's (it reads that file, never the copied files) into `NAME-copy.sha256`; a `verify` job checks it against the copy. Files in the target that are not in the source are not looked at |
| `panels` | the file-manager pane's model (both panels' paths, cursor, selection, sort, view, active side) after the reattach equals the one before the detach | `fm-state` |

Lines are compared as the event stream carries them: trailing blanks dropped, cut at 8 KiB, control characters made visible. When the event stream itself had to skip lines (more than 500 finished lines in one pass of the server) those lines are only counted; their line numbers must still be in the history.

## Reading the report

The text report (also printed at the end) has:

- the result, `PASS` or `FAIL`, and why the run stopped early if it did;
- `Verdicts`: one line per check, then one line per session with the evidence (times, line counts, pids, the first differing line, the copy's size and time);
- `Sessions`: per session the pane, pid, when it was healthy, its `done` line and exit, how many lines it printed in all and while detached (with their absolute line numbers);
- `Timings`: seconds from the start of healthy, detach, reattach;
- `Samples`: the raw numbers, one row per sample: seconds from the start, the step, RSS in kB and cumulative CPU ticks (1/`clk_tck` s, usually 1/100) of the server, the PTY host and the job host, and the lines received per session.

The JSON file holds the same and more: every sample with pids, the verdicts with their details, per session the command, the client pids and exit statuses, the copy job's summary, the ids at the start, `lost_events` (events the server dropped because the test read too slowly; the lines on both sides of such a gap are not compared as neighbours) and `harness_console_ui_modules` (empty: the test loaded nothing of console_ui).

Exit status of `conmux fieldtest run`: 0 every check passed or did not apply, 1 a check failed, 2 the run could not be completed (a session never became healthy, a client did not attach, the server went away); the report says which step.

## On failure

The test stops nothing of yours: the sessions keep running, the copy job (if any) goes on, and the report and the last lines printed say how to attach (`conmux attach -L SERVER -t NAME`). It never deletes or overwrites anything in the copy target. The work directory beside the report keeps the rewind recordings, their text and the checksum files the checks used. `--demo` removes its own sessions and data only when everything passed; otherwise it leaves them and says where.

## The demo

`conmux fieldtest run --demo` needs a source checkout: it runs the three stand-ins of `apps/conmux/tests/fieldtest` (`backup.py` writes numbered lines and files and exits 0, `viz_server.py` prints a heartbeat every second, `emulator.py` prints bursts of lines and logs a SIGHUP it gets) in a server called `fieldtest-demo` (or `-L`), in a temporary directory, with a copy of 2 MiB of random files limited so it lasts into the hold. It does not read your configuration file.
