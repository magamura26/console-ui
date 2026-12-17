# CONMUX

CONMUX (`conmux`) is a terminal multiplexer for Linux, in the class of tmux and GNU screen. A server owns your shells; clients attach to it and detach again, and the programs keep running. It is built on ConsoleUI and needs nothing else.

CONMUX is a working name. It is not a drop-in tmux: the default prefix is `Ctrl+B` and many bindings are tmux's, but there is no `.tmux.conf` and no tmux command-line compatibility.

## What it adds to a plain multiplexer

- **A flight recorder** per pane: rewind a live pane through the last minutes (`Ctrl+B U`).
- **Panes that survive** a server upgrade (`conmux upgrade`) or a server crash.
- **A scripting interface**: `send-keys`, `capture-pane`, `list-panes`, and a JSON control mode.
- **A file manager** in the style of Far Manager, whose copy, move and delete jobs run in a separate job host, so they survive a detach or a dropped ssh link.
- **CONMUX desk**: every session as a movable window on one screen. See [conmux-desk.md](conmux-desk.md).

## Concepts

| Term | Meaning |
|---|---|
| Server | One daemon per server name (`-L NAME`, default `default`). Started by the first `new`; stops with `conmux kill-server`, or 5 seconds after the last session and the last client are gone |
| Session | A named set of windows (`conmux new -s NAME`) |
| Window | A layout of panes, numbered from 0 |
| Pane | A shell or another program on its own PTY, or a file manager |
| Client | A terminal attached to a session: read-write, or read-only with `attach -r` |

## Install

From the repository root:

```sh
python3 -m pip install .               # console-ui, if not installed yet
python3 -m pip install ./apps/conmux   # conmux, with the `conmux` command
```

Python 3.9 or newer on Linux. On WSL, work from a path on the Linux file system; the socket is never created on a Windows drive.

## First session

```sh
conmux new -s work         # start the server if none runs, create session "work", attach
# Ctrl+B d                 # detach; the shells keep running
conmux ls                  # list sessions
conmux attach -t work      # come back
```

Inside a session, `Ctrl+B ?` lists every key. `F1` or `Ctrl+B :` opens the command palette, and `F10` or `Ctrl+B m` opens the menu bar. The keys, the menus, the palette and the pane's right-click menu are built from one table, so a rebinding shows in all four.

## Task guide

The full tour is in the [CONMUX README](../../apps/conmux/README.md#a-tour-by-task). Its sections cover:

- Start, detach and reattach; read-only attach.
- Splits, layouts, zoom, floating panes and the window overview.
- Copy mode and search of the whole history.
- Shell integration (prompt marks, jump between commands).
- Recording, rewind and replay.
- Scripting and control mode.
- Monitors and triggers.
- Layout files and session restore.
- Upgrade and crash recovery.
- The file manager.
- Attaching over ssh.

## Reference

| Page | Content |
|---|---|
| [keys](../../apps/conmux/docs/keys.md) | every client command and its default key (generated from the code) |
| [cli](../../apps/conmux/docs/cli.md) | every subcommand and its options (generated) |
| [commands](../../apps/conmux/docs/commands.md) | every server command, and whether a read-only client may call it (generated) |
| [file-manager](../../apps/conmux/docs/file-manager.md) | the file manager in full |
| [recording](../../apps/conmux/docs/recording.md) and [cmrec](../../apps/conmux/docs/cmrec.md) | recording and its file format |
| [protocol](../../apps/conmux/docs/protocol.md) | the wire protocol |
| [security](../../apps/conmux/docs/security.md) | what CONMUX protects, and what it does not |
| [layouts](../../apps/conmux/docs/layouts.md), [triggers](../../apps/conmux/docs/triggers.md), [shell integration](../../apps/conmux/docs/shell-integration.md) | layout files, triggers, prompt marks |
| [benchmarks](../../apps/conmux/docs/benchmarks.md) | measured figures |

## Limits

CONMUX is Linux only. Known limits are listed in the [CONMUX README](../../apps/conmux/README.md#known-limits). In short: the real ssh path, a real terminal over a long session, and the field test with real workloads have not been run; the emulator does not do DECSLRM, DECCOLM, sixel or kitty graphics; and the scrollback is lost after a crash.
