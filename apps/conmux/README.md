# conmux

A terminal multiplexer for Linux built on [console_ui](../../README.md), in the class of tmux and GNU screen: a server owns your shells, clients attach to it and detach again, and the programs keep running. It adds a flight recorder you can rewind, panes that survive a server upgrade or crash, a scripting interface, and a Far-Manager-style file manager whose copy jobs and panel state also live in the server.

Reference pages in this directory: [keys](docs/keys.md), [command line](docs/cli.md), [server commands](docs/commands.md) (all three generated from the code), [file manager](docs/file-manager.md), [recording](docs/recording.md), [recording format](docs/cmrec.md), [wire protocol](docs/protocol.md), [security](docs/security.md), [job journal](docs/journal.md), [layout files](docs/layouts.md), [triggers](docs/triggers.md), [shell integration](docs/shell-integration.md), [config keys for themes and the status line](docs/polish.md).

## What it is, and what it is not

- A **server** daemon owns the PTYs, one terminal emulator per pane, the scrollback and the recordings. A **client** is a console_ui app that talks to the server over a Unix socket and draws the panes. Several clients can attach to one session, each with its own terminal size (a pane takes the size of the client that was active last; the others see it letterboxed), and the server sends each of them only the rows that changed.
- **Linux only.** `conmux` exits with "Linux only" elsewhere. The target is Python 3.9 (Oracle Linux 9's system Python) on WSL2; nothing newer is required.
- It needs console_ui (this repository) and nothing else: the standard library is the only other dependency. The optional Rust core of console_ui (`console_ui_core`) makes the emulator several times faster and is used automatically when it is installed; without it everything works in pure Python.
- `conmux` is a working name.
- It is not a drop-in tmux. The default prefix key is `Ctrl+B` and many bindings are tmux's, but there is no `.tmux.conf`, no scripting language of its own and no tmux command line (`conmux send-keys` and `capture-pane` are similar by design, not compatible in every flag).
- It has not been used for real work by its authors on a real terminal for long: the field test with real workloads has not been run (see [Known limits](#known-limits)).
- It opens no network port and has no authentication of its own: a client must be the same Unix user as the server. Remote use is through ssh.

## Install and first run

Python 3.9 or newer on Linux. From a clone of this repository:

```sh
python3 -m pip install .               # console-ui, from the repository root
python3 -m pip install ./apps/conmux   # conmux and its `conmux` command
```

Or run it from the checkout without installing: `PYTHONPATH=.:apps/conmux python3 -m conmux --help` (this is how the test suite runs it). The optional accelerator is `pip install --find-links rust/target/wheels "console-ui[fast]"` after building it (see the console_ui README, "Optional Rust accelerator"). On WSL, work from a path on the Linux file system: the socket is never created on a Windows drive, and imports from `/mnt/d` are slow.

```sh
conmux new -s work         # start the server if none runs, create session "work", attach
# ... Ctrl+B d            # detach; the shells keep running
conmux ls                  # sessions
conmux attach -t work      # come back (without -t: the last one used)
```

Inside, `Ctrl+B ?` lists every key, `F1` or `Ctrl+B :` opens the command palette, `F10` or `Ctrl+B m` the menu bar. Everything is reachable from the keys, the menus, the palette and the pane's right-click menu: they are built from one table, and a rebinding shows in all four. `conmux attach` and `conmux new` refuse to run inside a conmux pane (`CONMUX` is set) unless you add `--force`.

## Concepts

| Term | Meaning |
|---|---|
| Server | One daemon per server name (`-L NAME`, default `default`). Started by the first `new`, survives the terminal that started it, stops with `conmux kill-server` or 5 s after the last session and the last client are gone |
| Session | A named set of windows (`conmux new -s NAME`) |
| Window | A layout of panes, numbered from 0 (`Ctrl+B 0` to `9`) |
| Pane | A shell or another program on its own PTY, or a file manager (no process of its own) |
| Client | A terminal attached to a session: read-write or read-only (`attach -r`) |
| PTY host | A small process (about 4 MB of memory) forked before the emulator is loaded. It holds the PTY masters and reaps children, which is why panes outlive the server |
| Job host | A third process, started on first use, that runs the file manager's copy, move, delete and other jobs and writes their journals |
| Flight recorder | A bounded ring per pane, on by default, that lets you rewind a live pane |

Panes run `$SHELL -l` in the working directory of the client that created them, with a short list of that client's variables (`DISPLAY`, `WAYLAND_DISPLAY`, `SSH_AUTH_SOCK`, `SSH_CONNECTION`, `LANG`, `LC_*`) and the rest from the server's start. Their environment has `TERM=xterm-256color` (conmux cannot install a terminfo entry of its own), `COLORTERM=truecolor`, `TERM_PROGRAM=conmux`, `CONMUX=<socket path>` and `CONMUX_PANE=<id>`. The emulator is held to what `xterm-256color` promises; it does not emulate left/right margins (DECSLRM), 132-column mode, sixel or kitty graphics.

### Where state lives

| Where | What |
|---|---|
| `$XDG_RUNTIME_DIR/conmux/` (else `/tmp/conmux-$UID/`), mode 0700 | `<name>.sock`, `<name>.lock`, and while a job host runs `<name>.jobs.sock`. A tmpfs, so nothing that should reach disk goes here |
| `$XDG_STATE_HOME/conmux/` (default `~/.local/state/conmux/`), mode 0700 | `<name>.log` (server log), `*.spill` (history beyond the memory limit), `recordings/`, `rewind/`, `resurrect/` (saved sessions), `fm/` (file-manager snapshots), `jobs/` (job journals), `swap/` (editor swap journals), `archives/` (archive member indexes), `notices/`, `desk.json` (window positions of `conmux desk`) |
| `$XDG_CONFIG_HOME/conmux/` (default `~/.config/conmux/`) | `layouts/*.json`, `triggers.json`, `usermenu.json`, `hotlist.json`, `jobs.json`: files you write (conmux refuses one that is not yours or that others can write) |
| console_ui's config file (`~/.config/conui/config.json`, or `$CONUI_CONFIG`), block `apps.conmux` | prefix, key bindings, theme, status line, paste confirmation |

## A tour by task

### Start, detach, reattach

`conmux new [-s NAME]` creates a session and attaches. `conmux new -A -s NAME` attaches to `NAME` if it exists, else restores it from the saved sessions, else creates it. `conmux new --layout NAME` creates the windows of a layout file. `Ctrl+B d` detaches; a terminal that is closed or an ssh link that drops does the same, and the shells do not notice. `conmux attach -r` attaches read-only: input is not sent and every command that changes something is refused. `Ctrl+B s` and `Ctrl+B w` choose a session or a window; `Ctrl+B $` and `,` rename them; `Ctrl+B n`, `p`, `l` and `0` to `9` move between windows; `Ctrl+B &` kills a window. `conmux kill-session -t NAME` and `conmux kill-server` end things from outside.

### Split, layouts, floating panes, overview

| Task | Keys |
|---|---|
| Split left/right, top/bottom | `Ctrl+B %`, `Ctrl+B "` |
| Move between panes | `Ctrl+B` + arrow keys, `Ctrl+B o`; a click focuses a pane |
| Resize | `Ctrl+B Ctrl+Left` and the other arrows (repeat without the prefix), or drag a border |
| Zoom a pane | `Ctrl+B z` |
| Layout presets (even-horizontal, even-vertical, main-horizontal, main-vertical, tiled) | `Ctrl+B Alt+1` to `Alt+5`, `Ctrl+B Space` for the next one |
| A floating pane above the layout | `Ctrl+B u` (new), `Ctrl+B g` (float or sink this pane), `Ctrl+B ;` (show or hide), `Ctrl+B Shift+arrows` (move); drag the title bar or a corner |
| A command in a popup that closes when it ends | `Ctrl+B Q`, or `conmux popup -- COMMAND` (`-E` keeps it open when the command fails) |
| Every window as a live thumbnail | `Ctrl+B W`; arrows and `Enter` jump, `Esc` closes |
| Type into several panes at once | `Ctrl+B y` (the whole window), `Ctrl+B a` (choose panes) |

The server owns the geometry of floating panes, so every client sees the same layout. Floating panes are not written to layout files or saved sessions.

### Copy mode and search

`Ctrl+B [` enters copy mode (so does a mouse drag; `Ctrl+B PgUp` pages up in the history). It freezes the view at its position while output goes on underneath, and pages through the history from the server (rows are addressed by absolute line number, so a selection stays on its text while the pane scrolls). Keys: arrows or `h j k l` move; `PgUp`, `PgDn`, `Home`, `End`, `0`, `$`, `g`, `G`, `w`, `b` move further; `/` and `?` search the whole history with a regular expression, `n` and `N` repeat; `Space` or `v` starts a selection, `V` selects whole lines; `[` and `]` (or `Alt+Up`, `Alt+Down`) jump between prompts and `o` selects a command's output (these need [shell integration](docs/shell-integration.md)); `Enter` or `y` copies and leaves, `Esc` or `q` leaves. The copy goes to the clipboard of your terminal through OSC 52, with soft-wrapped lines joined and trailing blanks dropped; a double click selects a word, a triple click a line. `Ctrl+B /` searches the history of every pane at once (`conmux search PATTERN` does the same from a shell; `--recordings` adds the recordings).

### Shell integration

`eval "$(conmux shell-init bash)"` in `~/.bashrc` (or `zsh`, which has not been tried) makes the shell emit prompt marks (OSC 133) and the directory (OSC 7). conmux then jumps between prompts, selects a command's output, shows the exit status and duration at the right end of the pane border, and `conmux capture-pane --last-output` prints what the last command printed. Details: [docs/shell-integration.md](docs/shell-integration.md).

### Recording, rewind, replay

Every pane keeps a flight recorder: `Ctrl+B U` rewinds the live pane through the last minutes, `Ctrl+B Y` saves them. `Ctrl+B R` starts a recording to a file, `Ctrl+B E` stops it, `conmux replay FILE` plays it and can export it as asciicast. An idle pane writes nothing. [docs/recording.md](docs/recording.md) has the details; the format is [docs/cmrec.md](docs/cmrec.md).

### Scripting and control mode

```sh
conmux send-keys -t work:0.1 'make' ENTER           # key names as console_ui spells them: ENTER, CTRL_C, F5, ALT_x
conmux send-keys -l -t %12 'literal text'            # -l: every argument is text
conmux capture-pane -t work:0.1 -S - | less          # -S -: from the oldest line; wrapped lines are joined
conmux capture-pane --last-output                    # the last command's output (needs shell integration)
conmux list-panes -a --json                          # also: list-windows, list-sessions, ls --json
conmux control                                       # JSON lines on stdin and stdout, with events
```

A target is `%12` (a pane id), `@3` (a window id), `work` (a session), `work:2` (a window by index or name) or `work:2.1` (its second pane); inside a pane the default is that pane. In control mode a request is `{"id": 1, "cmd": "capture-pane", "args": {"pane": "%12"}}`, an answer `{"id": 1, "ok": true, "result": {...}}`, and after `subscribe` the server sends `output`, `exit`, `layout` and `bell` events. Text returned from a pane has control characters replaced, so a hostile program cannot use your script's terminal. All commands: [docs/commands.md](docs/commands.md); formats: [docs/protocol.md](docs/protocol.md) ("Scripting").

### Statistics and the process panel

`Ctrl+B I` shows what the server measures: per pane bytes in per second, feed time, frame bytes out, history rows per tier, ring fill; per client the key-to-frame latency (p50 and p99, from the sequence number each key carries); server and PTY host memory. `conmux stats [--interval SECS] [--json]` prints the same. `Ctrl+B P` shows each pane's process tree with CPU and memory from `/proc`; `conmux list-panes --procs` prints it. Nothing is sampled while nobody asks.

### Monitors and triggers

`Ctrl+B Alt+a` flags a window when a pane you are not looking at prints; `Alt+s` raises a toast and a bell after N seconds of silence; `Alt+n` notifies when the current command finishes (an OSC 133 mark, or 10 s of silence without one). A trigger is a regular expression on the finished lines of a pane's output with actions (toast, bell, a bookmark in the recording, a command): add one with `Ctrl+B Alt+t` or write `~/.config/conmux/triggers.json`; `conmux triggers --check` validates the file. Details and limits: [docs/triggers.md](docs/triggers.md).

### Layout files and resurrection

`conmux save-layout NAME [-t SESSION] [--session]` saves the active window (or every window) as `~/.config/conmux/layouts/NAME.json`; `conmux new --layout NAME` or `Ctrl+B L` creates the windows of a file; `conmux layouts` lists and checks them. The format, with panes, commands and directories, is in [docs/layouts.md](docs/layouts.md).

The server writes the shape of every session (windows, splits, directories, titles, and the command you declared for a pane) to the state dir whenever it changes and when it stops cleanly. After a reboot or `kill-server`, `conmux restore` (or `conmux new -A -s NAME`) brings the sessions back as shells in their directories. Scrollback is not restored, nor floating panes, nor monitors and triggers added at run time.

### Upgrade and crash recovery

`conmux upgrade` restarts the server on the code that is installed now. Panes keep their shells, scrollback and screens, clients stay attached and receive one full frame; it took 0.07 to 0.10 s when the code is on ext4. Recordings to a file end at an upgrade and subscriptions are dropped; the flight recorder survives it.

If the server dies (`kill -9`, a bug), the PTY host starts a new one and hands it the shells' file descriptors. Shells and their programs keep their process ids; the screens are redrawn from the flight recorder and full-screen programs are made to repaint; clients reconnect on their own (0.07 to 0.08 s measured on ext4). What is lost: the scrollback, about one second of output the dead server had read but not recorded, monitors and triggers added at run time. A crash of the PTY host itself is out of scope. If the terminal emulator of one pane fails (a panic in the optional Rust core), that pane gets a new, empty screen with the line `[terminal emulator failed: screen reset]`; the program in it goes on, and the server and the other panes are not affected. That pane's scrollback is lost. `CONMUX_PTY_HOST=off` at server start turns the host off, which gives the old in-process behaviour and disables `upgrade`. From `/mnt/d` these took 0.84 to 1.28 s, because of 9p import cost, which misses the 1 s target there.

### The file manager

`Ctrl+B f` opens a Far-style file manager in a new window, `Ctrl+B e` in a split. Two panels, a command line bound to a companion shell, a viewer for files of any size, an editor that keeps unsaved text across a dropped connection, zip and tar archives as folders, find, compare, checksums, multi-rename. Copy, move and delete run in the job host with a journal, so a detach, a dropped ssh link or a server upgrade does not stop them, and after a crash or a reboot unfinished jobs resume where they stopped. Panels, selection, the open viewer and unsaved editor text come back on reattach. The whole guide, including what survives what: [docs/file-manager.md](docs/file-manager.md).

### Attach over ssh

```sh
conmux attach --ssh user@host              # the client runs here; `ssh host conmux proxy` carries the protocol
conmux attach --ssh user@host -t work -- -p 2222     # ssh options go after --
```

Only cell diffs cross the link, and keys, menus, copy mode and paging are handled locally. A three-line scroll was 126 bytes on the link against 523 bytes for a client run on the remote side. conmux opens no port and adds no authentication: sshd decides who may log in, and `conmux proxy` runs as that user, so the server's same-user check holds. The remote session must exist already (`conmux new --ssh` does not exist), and `conmux` must be on the remote `PATH` of a non-interactive shell (`CONMUX_REMOTE` names another program, `CONMUX_SSH` another ssh). To land straight in the multiplexer when you log in, put `command="conmux attach || conmux new"` in `authorized_keys` or a `ForceCommand` in `sshd_config`; that runs the client on the remote side and is plain ssh configuration. **The real ssh path has not been tested on the development machine** (no key login to localhost; the test that needs one is skipped). A stand-in for ssh was used, and added 0.25 ms to the key echo at p50.

### The desk: every session as a window

```sh
conmux desk                 # every session of the default server as a live window
conmux desk -L work         # the sessions of server "work"
```

`conmux desk` shows the sessions of one server side by side on one screen, as windows you move, resize, tile and cascade with the mouse. Each window runs a normal client (`conmux attach -t NAME --no-status`), so prefix keys, splits, copy mode, the file manager and the mouse work inside it as they do in a plain `conmux attach`. With no server running the desk opens empty, and Session > New session starts one. Like `attach`, it refuses to run inside a conmux pane unless you add `--force`; it then leaves out the session it runs in.

| Part | What it does |
|---|---|
| Menu bar (row 0) | Session, Edit, Pane, Tab, Window, Desk. `F12`, a click on a label or on the `≡` at the left of the taskbar opens it. Everything the desk does is in these menus, so the mouse alone is enough |
| Shell in a window | Choose **Pane → Shell in a window** to start a floating shell in the active session. Type `exit` to close it. |
| Keys | Every key but `F12` goes to the active window, `Tab`, `Ctrl+C`, `F10` and `Alt` letters included. The conmux keys work there; Desk > Key bindings lists them as your config binds them |
| Title bar | Drag to move, drag the `◢` corner to resize, double-click (or `□`) to maximize, `×` to close the window. Closing detaches: the session runs on |
| Taskbar | One entry per window: a click raises it, or minimizes the active one. A dim entry (`·`) is a session without a window here; a click opens it |
| Right click | On a title bar or a taskbar entry: that window's menu. On the desktop: the desk's menu. Inside a window it goes to the program, as in a plain client |
| Session menu | New session (with the next free name, or named), Open session, Open all, Rename, Theme, Close window, Kill session (asks first), All commands (the client's command palette) |
| Pane and Tab menus | Split, next pane, zoom, kill pane; new, rename, next, previous, choose and kill tab (a tab is a conmux window in the session), Overview. Kill pane and Kill tab ask first |
| Window menu | Tile, Cascade, Maximize or Restore, Minimize, next and previous window, and `1` to `9` to raise a window by number |

Menu items that are client commands (split, zoom, copy mode, theme, the palette and others) go to the client of the active window through a pipe of its own, by command id: a rebound key or another prefix changes nothing, and the command acts on that window's session only.

**Themes per session.** Session > Theme picks a theme in the active window. The server keeps it as the session option `theme`, so the session shows it after a desk restart, in a reattach from another terminal and after `conmux upgrade`; other sessions keep theirs. A session that never picked one shows the default theme of the config.

**Copy and paste between windows.** Drag over text in a window to select it (double click: a word, triple click: a line), then right-click and Copy selection, or Edit > Copy selection. The copy goes to the desk's list of the last 20 copies (in memory only) and on to your terminal's clipboard through OSC 52. Edit > Paste writes the newest copy into the active window, Edit > Paste an earlier copy picks one from the list. The paste is bracketed when the program asked for it; a multi-line paste into a pane without bracketed paste asks first. The system clipboard comes in through your terminal's own paste key, into the active window. There is no Cut: a terminal cannot remove text from a program's output.

**Windows and sizes.** One window per session. Opening a window attaches a client, so the session takes that window's size, as with any client that was active last. At the start at most nine windows open (those on top when the desk last closed first); the others wait in the taskbar and in Session > Open session. A client that ends by itself (`Ctrl+B d`, kill-session, the server stopping) takes its window off the desk with a message. Desk > Quit desk (or SIGTERM, SIGHUP) detaches every window; the sessions keep running.

**Positions.** The desk saves each window's place, size and stacking per server and session name in `$XDG_STATE_HOME/conmux/desk.json` (mode 0600) and restores them at the next start; a rename moves them to the new name. A missing or damaged file reads as empty. With nothing saved the windows are tiled.

## Configuration

Key bindings and look are in the `apps.conmux` block of console_ui's config file; bad entries are ignored.

| Key | Meaning |
|---|---|
| `prefix` | the prefix key, a console_ui key name (default `"CTRL_B"`) |
| `keys` | `{"split-horizontal": "|", "kill-pane": null}`: command id to the key after the prefix; `null` unbinds. Only differences from the defaults are written. Ids: [docs/keys.md](docs/keys.md) |
| `global_keys` | command id to a key that works without the prefix (default: `command-palette` is `F1`) |
| `fm` | the same `keys` and `global_keys` for the file manager's commands (read by the code; setting it by hand has not been tried) |
| `theme`, `palettes`, `palette` | the default theme (for a session that picked none) and the pane's 16 ANSI colours ([docs/polish.md](docs/polish.md)) |
| `status` | the status line's segments, separator, clock format ([docs/polish.md](docs/polish.md)) |
| `confirm_paste` | ask before pasting this many lines into a pane without bracketed paste (default 2, 0 = never) |

`Ctrl+B b` binds a key from inside; `Ctrl+B T` picks a theme for the session (each session keeps its own; the config's `theme` is only the default).

Environment variables (read by the server when it starts unless noted):

| Variable | Effect |
|---|---|
| `XDG_RUNTIME_DIR`, `XDG_STATE_HOME`, `XDG_CONFIG_HOME` | where the three directories above are |
| `CONUI_CONFIG` | console_ui's config file |
| `CONUI_ESC_TIMEOUT` | the client's wait after `Esc` (default 30 ms) |
| `CONMUX` | set inside panes to the socket path; `new` and `attach` refuse to nest while it is set |
| `CONMUX_FLIGHT_RECORDER` | ring size per pane in KiB (default 2048); `0` or `off` turns the ring off |
| `CONMUX_ALWAYS_RECORD` | `diff` or `stream`: record every new pane to a file |
| `CONMUX_PTY_HOST` | `off` keeps the PTY host out; panes then die with the server and `upgrade` is refused |
| `CONMUX_SSH`, `CONMUX_REMOTE` | the ssh program, and the program run on the remote side, for `attach --ssh` |
| `CONMUX_FS_WATCH=poll`, `CONMUX_FS_POLL_INTERVAL` | check folders by polling instead of inotify |
| `CONMUX_JOB_LARGE`, `CONMUX_JOB_SYNC_BYTES`, `CONMUX_JOB_BATCH_FILES` | job host tuning |
| `CONMUX_FM_SNAPSHOT_DELAY`, `CONMUX_RESURRECT_DELAY` | seconds between a change and the file-manager snapshot or the saved session being written |

## Security in a paragraph

The socket lives in a 0700 directory owned by you, never under a Windows drive, and every connection must come from your own user (`SO_PEERCRED`) before a byte is read; one server per socket name is enforced with a lock. Frames are length-checked before allocation and a malformed one closes only that connection. A read-only client can detach itself and read; everything that changes state is refused. Output of a pane is treated as hostile: the emulator never answers a query with text the program supplied, OSC 52 can write to the clipboard of the client in front (capped at 100 KiB) and never read it, a paste cannot end bracketed paste early, only `http`, `https` and `file` links open and the URL is shown first, and text returned to scripts has control characters replaced. Files in the state dir are 0600; recordings do not record keystrokes unless asked and never while echo is off. File jobs run as you, extraction refuses paths that leave the target, and a move deletes its source only after the target is verified. The full threat model and the test behind each line: [docs/security.md](docs/security.md).

## Performance

Measured on WSL2 Oracle Linux 9.5, Python 3.9.21, 24 CPUs, against tmux 3.2a on the same machine. **Most numbers were taken while other work loaded the machine** (a load average of 3 to 27), so read them as orders of magnitude and rerun them on a quiet box. The same-load pairs (tmux and conmux in turn) are the ones to trust.

| What | conmux | tmux or baseline | Note |
|---|---|---|---|
| Key echo p50 / p99, real client on a PTY, idle | 2.04 / 3.60 ms (Python core), 1.75 / 3.23 ms (Rust core) | tmux 0.45 / 0.95 ms in the same runs | target 5 / 15 ms; after a pacing fix (it was 18 ms) |
| Key held at 30 Hz while another pane runs `yes`, p99 | 10.6 ms | tmux 1.27 ms | target 20 ms |
| `cat` of 100 MB, 200x60 pane | 36 MB/s best (Python, 50 % of that run's PTY ceiling), 70 MB/s best (Rust, 86 % of the best ceiling of its set) | bare PTY 63 to 97 MB/s between runs; tmux 49 MB/s (earlier run) | target 80 % of the PTY ceiling: not met in Python, probably met with Rust, to be confirmed against a fixed ceiling; the ceiling itself moved between runs |
| Emulator feed, offline, plain text / coloured log | 101 / 10 MB/s (Python), 345 / 250 MB/s (Rust) | | |
| Idle CPU, 3 panes, one client, about 100 s | 0 ticks server, 0 to 2 ticks client | tmux 0 | no timer runs while nothing changes |
| Server memory, 3 empty panes | 14.9 MB | tmux 3.4 MB | |
| Extra memory per pane, 10 000 x 200 of history | 2.6 to 2.9 MB | tmux 10.3 MB | history is compressed and spilled to disk beyond 2 MiB |
| Traffic, a full-screen update once a second | 3.8 KB/s | tmux 12.2 KB/s | |
| `conmux ls` | 29.6 ms | `tmux ls` 1.7 ms | |
| Copy, ext4 to ext4, one 2 GiB file | 64 % of `cp` (97 % of `cp` plus `sync`) | | the job waits for the data to reach the disk, `cp` does not |
| Viewer first screen of a 10 GB file / editor open of a 1 GB file / insert at its end | 0.67 ms / 2.3 ms / 8.5 us | | on a quiet machine, first two through the server |

The scripts that took these numbers are in `bench/`; each one states its method in its header.

## Known limits

Not tried, or tried only in part:

- **A real terminal.** The client, the panels, the dialogs, the viewer and the editor were tested through a headless client and through a PTY driven by scripts, not looked at in a real terminal over a long session. The attributes dialog (about 15 rows) and the multi-rename preview may not fit 24 rows. `vttest` was not run by hand; its menus 1, 2 and 8 are covered by unit tests only.
- **The field test.** The three-session workload (a backup job, a viz server, an emulator) has not been run on real workloads; it needs their commands in `~/.config/conmux/fieldtest.json`.
- **Real ssh** (`attach --ssh`), real `7z`, `unrar` and `zstd` (only a stand-in for 7z was tested), the `systemd --user` unit in the job journal document, and the zsh snippet of `shell-init`.
- A reboot is simulated by killing every conmux process; no machine was rebooted.
- One test, `test_fm_e2e.FileManagerEndToEnd.test_panels_browse_select_detach_reattach`, failed once in each of three parallel full runs and passes alone; the cause is not known.

Behaviour you can hit:

- **Terminal keys.** `Ctrl+1` to `Ctrl+5`, `Ctrl+6` to `Ctrl+0`, `Ctrl+Enter` and a few `Ctrl+Shift+` keys of the file manager arrive only from terminals that speak the kitty keyboard protocol; the menu and the palette reach the same commands. Decoding is lossy as in tmux without extended keys (`Ctrl+I` is `Tab`). Ctrl+click on a link needs a terminal that reports modifier bits for the mouse and works on the POSIX input path only. On WSL there is usually no `xdg-open`, so a link is copied to the clipboard instead.
- **Crash and upgrade.** After a crash the scrollback is lost. Monitors, runtime triggers and event subscriptions end at an upgrade. Floating panes are not in layout files or saved sessions. Scrollback is not restored after a reboot.
- **Triggers and search.** Triggers match finished lines; a line redrawn with a bare carriage return is not matched, and in a flood only the newest 256 lines of each read are. A regular expression that backtracks catastrophically can hold the server (search) or the job host (find); Python's `re` cannot be interrupted. `capture-pane --last-output` can lose a last partial line when the shell draws its prompt on that row. A search hit in a recording opens the recording at its start.
- **File manager.** Result lists of find and checksums are kept by the client and do not survive a reattach. Folder sizes are cached by directory modification time. Two clients that replace a whole selection at the same moment can disagree until the next full sync. Files under 8 MiB ignore a job's bandwidth limit. Hard links between files of which only some were copied before a kill become separate copies on resume. Jobs resume automatically after a reboot by default.
- **Memory and speed.** The PTY host is 3.9 to 4.3 MB of proportional memory, above the 3 MB target (a bare Python 3.9 process is 3.5 MB here). The job host is a third process (11.6 MB when started, 16.5 MB after a copy), kept apart from the PTY host so that a job crash cannot take the shells. Flight recorder rings at 2 MiB per pane by default mean ten busy panes hold up to 20 MiB. Listing a very large folder raised the p99 key latency of another pane from 1.7 to 4.3 ms. An unbounded history is limited by disk, not memory.
- **Not implemented.** No `conmux new --ssh`; remote file-manager panels (`Alt+F10`, [docs/file-manager.md](docs/file-manager.md#remote-panels)) have not been tried over a real ssh login yet; no DECSLRM, DECCOLM, sixel or kitty graphics; no tmux config compatibility.

Floating panes are drawn by conmux's own frame code; console_ui's `Window` and `Desk` are not used for them, which is an open follow-up.

## Tests

```sh
# from the repository root; on WSL a path on ext4 is much faster than /mnt/d
PYTHONPATH=.:apps/conmux python3 -m unittest discover -s apps/conmux/tests -t apps/conmux
```

The suite starts real servers and real shells in temporary runtime and state directories (it never touches yours). It takes about 12 minutes from `/mnt/d`. On Windows the tests that need Linux skip; `test_docs_generated` runs there. The reference pages in `docs/` are regenerated with `python3 tools/conmux_docs.py` (`--check` only compares); a test fails when they are out of date.

## License

LGPL-3.0-or-later, like the rest of the repository: see [`COPYING.LESSER`](COPYING.LESSER) and [`COPYING`](COPYING).
