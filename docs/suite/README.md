# ConsoleUI, CONMUX and CONMUX desk

This repository ships three things that depend on each other. Start with the one you need.

| Name | What it is | Read |
|---|---|---|
| **ConsoleUI** (`console-ui`) | A dependency-free Python framework for text-mode interfaces: widgets, dialogs, layouts, themes, input and rendering. Standard library only. | [consoleui.md](consoleui.md), then the full [ConsoleUI guide](../guide/en/index.md) |
| **CONMUX** (`conmux`) | A terminal multiplexer for Linux, built on ConsoleUI, in the class of tmux and GNU screen. A server owns the shells; clients attach and detach. | [conmux.md](conmux.md), then the [CONMUX README](../../apps/conmux/README.md) |
| **CONMUX desk** (`conmux desk`) | A window manager inside CONMUX: every session of a server as a live, movable window on one screen. | [conmux-desk.md](conmux-desk.md) |

## ConNAV

**ConNAV** (`connav`) is a dual-pane file manager built on ConsoleUI, for Linux and Windows, with its own Rust file engine. Read [connav.md](connav.md), then the [ConNAV README](../../apps/connav/README.md).

## How they relate

- ConsoleUI draws every screen of CONMUX, including the desk. CONMUX needs ConsoleUI and nothing else (the optional Rust accelerator for ConsoleUI is used automatically when installed).
- CONMUX desk is a subcommand of CONMUX. Each desk window runs an ordinary `conmux attach` client, so every CONMUX key and mouse action works inside a window.

## Platform

- ConsoleUI runs on Linux (also macOS and SSH) and on Windows 10+ consoles.
- CONMUX runs on Linux only; it exits with "Linux only" elsewhere. The target is Python 3.9 or newer. On Windows, use WSL2 and work from a Linux path.

## Install

From the repository root:

```sh
python3 -m pip install .               # console-ui
python3 -m pip install ./apps/conmux   # conmux, with the `conmux` command
```

For a Linux machine without a network, make an install archive: [offline-install.md](offline-install.md).

Without installing, run from the checkout: `PYTHONPATH=.:apps/conmux python3 -m conmux --help`.

## Where to go next

- Using the framework: [ConsoleUI guide](../guide/en/index.md) (user guide and programmer guide).
- Using the multiplexer: [conmux.md](conmux.md) for the concepts and a tour, then [CONMUX reference pages](../../apps/conmux/README.md#what-it-is-and-what-it-is-not) for keys, commands and formats.
- Using the desk: [conmux-desk.md](conmux-desk.md).

## Status and limits

The known limits of CONMUX, including what has not been run on a real terminal or a real ssh login, are listed in the [CONMUX README](../../apps/conmux/README.md#known-limits). They apply to the desk as well.
