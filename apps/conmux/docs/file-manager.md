# The conmux file manager

A file-manager pane is a pane kind of conmux, next to the pane that runs a shell. It has two panels, a command line, a viewer, an editor and archives as folders, and it uses Far Manager's keys. What makes it different from running a file manager inside a shell pane: **the state is kept by the server and the jobs run in a separate process**. A dropped ssh connection, a detach, a client that is killed with `kill -9` or a server upgrade stops nothing, and reattaching brings back the same panels, the same open file and the same job progress.

Every key below is listed with its command id in [keys.md](keys.md) (generated from the code). The message formats are in [protocol.md](protocol.md), the job journal in [journal.md](journal.md), the threat model in [security.md](security.md).

## Starting one

| What | Key (after the prefix `Ctrl+B`) | Menu |
|---|---|---|
| A new window with a file-manager pane | `f` | Window > File manager |
| Split the active pane and put a file manager in the new half | `e` | Pane > Split with a file manager |

Both panels start in the directory the client was started in (`$HOME` when that is not known). Splits, zoom, resize, close and floating panes work on a file-manager pane as on any other. A file-manager pane never joins a synchronized-input group. The prefix key still works inside it, so every conmux command stays reachable.

A read-only client (`attach -r`) browses locally: its cursor and view move, nothing is sent to the server, and changes made by other clients still arrive. It starts no job.

## The screen

Two panels side by side (`Ctrl+F1` and `Ctrl+F2` hide the left or the right one), an info line and a status line for the item under the cursor, and the command line under the panels. The active panel has the keys; `Tab` switches. `F9` opens the menu bar: Left, Files, Commands, Options, Right. The Left and Right menus hold the same panel commands and act on the side they belong to. Everything in the menus is also in the command palette (`F1` or `Ctrl+B :`).

Panel view modes: brief, medium, full, wide, detailed (`Ctrl+1` to `Ctrl+5`). Sort modes: name, extension, time, size, unsorted (`Ctrl+F3` to `Ctrl+F7`, `Ctrl+F12` opens a menu of the same five; choosing the mode already in use turns the order round). `Ctrl+H` shows or hides names that start with a dot. Sorting, filtering and the choice of rows are done by the server; the client asks only for the rows it shows, so a directory of 200 000 entries scrolls like one of 20.

The terminal has to report some keys for this to work. Plain function keys, `Ctrl+letter` and `Alt+letter` do. `Ctrl+1` to `Ctrl+5`, `Ctrl+6` to `Ctrl+0`, `Ctrl+Enter` and `Ctrl+Shift+F4`, `Ctrl+Shift+F8`, `Ctrl+Shift+R` reach conmux only from terminals that speak the kitty keyboard protocol; the same commands are in the menus and the palette.

## By task

### Moving around

| Task | Key |
|---|---|
| Up, down, page, first, last | `Up`, `Down`, `PgUp`, `PgDn`, `Home`, `End` |
| Several columns: column left, right | `Left`, `Right` (when nothing is typed on the command line) |
| Enter a folder, open a file | `Enter` |
| Enter a folder explicitly | `Ctrl+PgDn` |
| Parent folder | `Ctrl+PgUp` (also `..` + `Enter`) |
| Root folder | `Ctrl+\` |
| Other panel | `Tab` |
| Swap the two panels | `Ctrl+U` |
| Go to a folder by typing its path | `Ctrl+G` |
| Choose a mount point for the left or the right panel | `Alt+F1`, `Alt+F2` (from `/proc/self/mounts`) |
| Re-read the folder | `Ctrl+R` (a watch re-reads it anyway when it changes) |
| Quick search by typing the start of a name | `Alt` + letters |
| Hotlist, bookmarks | `Ctrl+D`; `Ctrl+6` to `Ctrl+0` go to a bookmark |

The cursor and the selection are kept by name: when the folder is re-read or re-sorted they stay on the same files.

### Selecting

| Task | Key |
|---|---|
| Select or deselect the item under the cursor and move down | `Insert` |
| Select while moving | `Shift+Up`, `Shift+Down`, `Shift+PgUp`, `Shift+PgDn`, `Shift+Home`, `Shift+End` |
| Select or unselect by mask | `+`, `-` (Far masks: `*.log`, `*.c,*.h`, `*.*|*.bak`) |
| Invert the selection | `*` |
| Select all, clear the selection | in the menu Files and the palette |

A selection of more than 50 000 names is kept in the pane but is not written to the snapshot on disk (a note says so).

### The command line and the shell

For a separate shell above the panels, choose **F9 → Commands → Shell in a window**. It starts in the active local folder. You can move and resize the floating pane, then type `exit` to close it. The companion shell and its command line stay as they were.

Under the panels sits a command line. Whatever you type there goes to a **companion shell** that belongs to the pane and is started on first use. `Enter`, `Left`, `Right`, `Home`, `End` and `+ - *` go to the command line instead of the panels while something is typed on it. `Esc` clears it. `Ctrl+O` hides the panels and shows the shell full size; `Ctrl+O` again brings the panels back. `Ctrl+Enter` types the file name under the cursor on the command line, `Ctrl+F` the path of the panel.

The directory follows both ways. When the shell changes directory the active panel goes there: the shell's OSC 7 report is used when it sends one (`eval "$(conmux shell-init bash)"`, see [shell-integration.md](shell-integration.md)), else the server reads `/proc/<pid>/cwd` once the shell's output has been quiet for 0.15 s after an `Enter` (only while the shell itself owns the terminal). When you move the active panel, the server types a `cd` into the shell, but only when it knows the command line is empty and the shell owns the terminal; otherwise the `cd` waits for the next quiet point. The path is quoted in printable ASCII, so no file name can add a second command. `fish` gets the `cd` only for names that are plainly quotable.

If the shell exits, the pane stays and the next use starts a new one.

### Copy, move, delete

| Task | Key |
|---|---|
| Copy the selection (or the file under the cursor when nothing is selected) | `F5` |
| Move or rename | `F6` |
| Copy or rename only the file under the cursor, asking for the new name | `Shift+F5`, `Shift+F6` |
| Make a folder | `F7` |
| Delete (to the trash) | `F8` |
| Delete for good | `Shift+F8` (or the check box in the dialog) |

`F5` and `F6` open a Far-style dialog: **Target** (the other panel's folder by default), **If it exists** (ask, overwrite, skip, newer, rename), **Verify** (size, sha256, md5), **Nobody attached** (wait, skip, overwrite, newer, rename: what the job does with a file that raises a question while no client is attached) and **Limit (B/s)**. Then a job is started in the job host. The dialog has no "preserve" option: mode, owner when permitted, times in nanoseconds, extended attributes and sparse holes are always kept. Delete goes to the freedesktop trash (`~/.local/share/Trash`) where the volume has one, and asks where it has none.

The job runs in the job host, not in the client and not in the server. The panels stay usable, and an attached client sees progress, speed and ETA in the jobs panel. A question (the target exists, permission denied, no space) stops only that file: the rest of the job goes on, and every attached client shows the question. While nobody is attached the job applies the policy chosen in "Nobody attached".

### The jobs panel

`Alt+F11` in a file-manager pane, or `Ctrl+B J` anywhere. It lists running, paused, waiting and finished jobs with progress, speed, ETA and the current file, and below them the history read from the journals.

| Key | Does |
|---|---|
| `Up`, `Down`, `PgUp`, `PgDn`, `Home`, `End` | select a job |
| `p` or `Space` | pause a running job; resume a paused or interrupted one |
| `r` | resume a paused or interrupted job |
| `c` or `Delete` | cancel (asks) |
| `l` | bandwidth limit (`10M`, `500k`, `0` for none) |
| `u` | the policy used while nobody is attached |
| `Enter` | answer the first pending question, or show the job's details |
| `h` | show or hide the history |
| `q` or `Esc` | close |

A read-only client sees the panel and the toasts and cannot start, control or answer a job. A bandwidth limit does not apply to files under 8 MiB.

### Viewer

`F3` on a file (or `Enter`) opens the viewer over the panels; `Ctrl+Q` shows the file under the cursor in the other panel (quick view). The viewer reads through a block cache and never the whole file, so a 10 GB log opens at once; only the blocks on screen cross the connection. It follows a growing file like `tail -f`.

| Key | Does |
|---|---|
| `F2` | wrap on or off |
| `F4` | hex mode |
| `F8` | encoding: UTF-8, Latin-1, CP1250, CP437 |
| `F7`, `Shift+F7`, `Alt+F7` | search (text, `hex:...`, `re:...`), next, previous |
| `Alt+F8` | go to a line, a percentage (`50%`), a hex offset (`0x1F00`) or a byte offset (`@8000`) |
| `f` | follow the end of the file |
| `F6` | edit this file |
| `F3`, `F10`, `Esc` | close |
| `F9` | the viewer's menu |

Bytes that are not valid in the encoding are shown as U+FFFD and control characters as visible pictures, so a file cannot send escape sequences to your terminal. The viewer's state (file, offset, wrap, hex, follow, encoding, last search) is part of the pane's model: after a reattach from any client it shows the same place.

### Editor

`F4` on a file opens the editor over the panels. It edits a piece table over the original file (mapped, not loaded), so a 1 GB file opens at once and memory grows with what you change. Typing, selection (stream and column), copy and paste, search and replace, go to line, auto-indent, tabs or spaces, undo and redo (`Ctrl+Z`, `Ctrl+Y`) work in the editor itself. The encoding and the line endings of the file are kept on save, and bytes you did not touch are saved as they were. A UTF-16 file opens read-only. Syntax colouring is available for Python, shell, JSON, YAML, INI and conf files, Go and logs.

| Key | Does |
|---|---|
| `F2`, `Shift+F2` | save, save as |
| `F7`, `Shift+F7`, `Alt+F7`, `Ctrl+F7` | search, next, previous, replace |
| `Alt+F8` | go to |
| `F8` | encoding |
| `Ctrl+Shift+R` | reload from disk (drops your changes) |
| `F10`, `Esc` | close (asks about unsaved changes) |
| `F9` | the editor's menu |

**The swap journal.** While you edit, the client streams every change to the server, which keeps a replica and appends the changes to a swap journal in the state dir (`<state dir>/swap`, mode 0600), forced to disk at most 0.5 s after a change. A killed client, a detach, a server restart, a crash and a reboot lose no change the server had received. Reattach from another client and the text, cursor and undo history are back.

One client writes a file at a time; a second client or pane gets it read-only and is told who writes. Unsaved inserted bytes are capped at 256 MiB per file. Undo history ends at a save.

**Recovery questions.** When a file is opened and an orphaned swap journal exists for it, the editor asks:

| Situation | Choices |
|---|---|
| Changes from an earlier session exist and the file is unchanged since | Recover, Discard, Later |
| Changes exist but the file changed since they were written | Discard them, Keep them and open later (a journal is never applied to a changed file) |
| The same pane showed the file when the server restarted, upgraded or crashed, and the journal belongs to this server | no question: the changes are reopened |

The menu Files has "Recover unsaved changes" and "Discard unsaved changes" for the file under the cursor. Orphaned journals are offered when their file is opened, not at server start. Saving writes a temporary file next to the target, forces it to disk and renames it; if the file changed on disk since you opened it you are asked: overwrite it, reload it (dropping your changes) or save as.

### Archives

Press `Enter` (or `Ctrl+PgDn`) on an archive and it opens as a folder; `..` leaves it. Supported: zip, tar, tar.gz, tar.bz2, tar.xz and single-file gz, bz2 and xz from the standard library. With the tools installed and found on `PATH`: `7z`, `rar` (through `7z`, extraction also through `unrar`) and zstd (`zstd`, `tar.zst`). A format whose tool is missing is not offered; the file is then viewed as a file. **Real 7z, unrar and zstd have not been tested** (only a stand-in for 7z was).

Inside an archive:

| Task | Key |
|---|---|
| View a member | `F3`, `Ctrl+Q` (quick view); `F4` views it read-only |
| Extract the selection or the member to the other panel | `F5` or `Shift+F2` (asks the target) |
| Pack the selection into an archive | `Shift+F1` |
| Add to a zip shown in the other panel | `F5` onto it |
| Delete members from a zip | `F8` |
| Move | `F6` says members are not moved |

Extract, pack, add and delete are journaled jobs like a copy. Extraction checks every member itself: absolute paths are written relative and reported, `..` members and anything that would pass through a symbolic link are refused, devices, FIFOs and sockets are never created, setuid and sticky bits are dropped, hard links only to files the same job extracted. Limits against decompression bombs (member size, total size, member count and compression ratio) raise a question with the ratio while someone is attached and are answered by the "Nobody attached" policy otherwise. A zip is rewritten through a temporary file and a rename, never in place.

Limits: 200 000 members are indexed per archive (then the listing says it was truncated), names of up to 4 096 bytes and 256 levels, nesting of 3 levels. A tar has no index, so the first open of a compressed tar decodes the archive once (measured: a 2 GB tar.gz with 3 000 members opens in 1.84 s the first time and in 18 ms from the cached index afterwards). The index cache is kept in `<state dir>/archives` (at most 64 files, 256 MiB). Viewing a member in the middle of a tar.gz decodes forward from the start after a server restart, since the state of zlib cannot be saved. An archive is a read-only source for the commands that need real files: find, folder sizes, checksums, compare, multi-rename, attributes, symbolic links, make folder, the user menu and the info panel are refused inside an archive with a message. Encrypted members are not read.

### Find and the other commands

| Command | Key | What it does |
|---|---|---|
| Find file | `Alt+F7` | name masks, optional text or regular expression with an encoding, depth. A job in the job host; the results are a panel you can work in: `Enter` goes to the file's folder, `F3`, `F4`, `F5`, `F6`, `F8` act on the selected results, `Esc` leaves (and cancels a search that still runs). Result lists are held by the client and do not survive a reattach |
| Folder sizes | `F3` on a folder, `Shift+F3` (selected folders), `Alt+F3` (all folders) | a job; sizes appear in the size column as each folder is done, cached per folder by its modification time. A folder that grows in place shows the cached size until you ask again |
| Checksums | `Ctrl+F9` | sha256 or md5 of the selected files as a job, as a list of results; optionally written to a checksum file next to them (`sha256sum` format; an existing file is asked about first) |
| Verify checksums | `Ctrl+F10` | verifies a `*.sha256`, `*.md5` or `SHA256SUMS` file as a job; ok, mismatch, missing or error is shown in front of each name |
| Compare folders | `Alt+F9` | the two panels by name, size, time and optionally content (a job); the differences are selected in each panel the way Far does. A recursive compare marks the top-level folder only |
| Multi-rename | `Ctrl+F8` | a pattern with `[N]`, `[N2-5]`, `[E]`, `[C]`, `[P]`, search and replace (plain or regular expression), case; a live preview shows conflicts; nothing is renamed until you confirm, then one job renames |
| Attributes | `Ctrl+A` | mode as check boxes and octal, owner and group, times, recursive (asked first) |
| Symbolic link | `Alt+F6` | creates one |
| Info panel | `Ctrl+L` | folder, mount point, file system type, size, used and free, inodes, number of entries, the selection |
| Hotlist | `Ctrl+D` | folders you keep; `Enter` goes there, `Insert` adds the current folder, `Delete` removes, `F4` edits, `b` + digit makes bookmark 0 to 9 |
| User menu | `F2` | entries from `usermenu.json` (below) |

Names and matched lines shown by these commands are data: they are drawn through a filter that replaces control characters.

### Remote panels

One panel (or both) can show a folder on another host. The other host needs the same conmux and an ssh login; conmux opens no port of its own.

| Key | Command | What it does |
|---|---|---|
| `Alt+F10` | Remote host... | asks for `[user@]host` (hosts used before are offered), connects with `ssh -T HOST conmux proxy --start`, opens the remote home folder. ssh asks for its password or host key on your terminal as usual |
| `Ctrl+Shift+F10` | Connect to the remote host | connects a panel that says "not connected" again (Enter on its row and `Ctrl+R` do the same) |
| `Alt+F12` | Back to a local folder | the panel returns to where it was on this machine |
| `Ctrl+Shift+F5` | Resume host-to-host transfers | continues interrupted transfers |

- Browsing, viewing, making folders, renaming, deleting and changing attributes work on the remote panel. Remote files are not edited in place: `F4` offers to copy the file to this machine and opens that copy; copy it back yourself with `F5`.
- A copy or move **within** one remote host is a job of that host's job host and goes on when you detach. A copy **between** hosts (`F5`/`F6` with one panel local and one remote) runs in your client, because the link is your client's: it stops when you detach or the link drops. It is journaled and resumes file by file; the file that was in flight starts over.
- A move between hosts deletes a source only after everything in it was copied: the sources are scanned once more, and one that holds a skipped file, an error, or anything new or changed since the copy started stays whole.
- Such a copy keeps contents and mode, not times, owners, hard links or sparse holes. "verify: sha256" reads both sides again.
- Find, folder sizes, checksums and verify, compare, making links, the info panel, the user menu, typing names into the command line and archives are refused on a remote panel, each with the reason.
- The link belongs to one client. Another client attached to the same session sees "not connected here" and connects only when you ask it to.

## The user menu and the hotlist (formats)

Both files are read from the config directory (`$XDG_CONFIG_HOME/conmux`, default `~/.config/conmux`) and nowhere else. A file must be a regular file you own that nobody else can write, at most 256 KiB, else it is refused with a message.

`usermenu.json`:

```json
{"version": 1,
 "items": [{"title": "Edit with vim",  "hotkey": "e", "command": "vim !.!"},
           {"title": "Pack selection", "hotkey": "p", "command": "tar czf !/../backup.tgz !&"},
           {"title": "Compare panels", "command": "diff -r !/ !#/"}]}
```

`title` is shown in the menu, `hotkey` (one character, optional) picks the entry, `command` is the command line (at most 4 096 characters, no control character; at most 200 items). Placeholders, in Far's style:

| Placeholder | Replaced by |
|---|---|
| `!.!` | the name of the file under the cursor |
| `!/` | the folder of the active panel (no trailing slash) |
| `!#/` | the folder of the other panel |
| `!&` | the names of the selected files, or the file under the cursor when nothing is selected, as separate words |
| `!!` | a literal `!` |

Every substituted value is quoted as one printable ASCII word, whatever the name holds (quotes, spaces, newlines, bytes that are not UTF-8), so a file name is data and never becomes part of the command. The result is **typed into the companion shell's command line and not run**: you read it and press `Enter`.

`hotlist.json`, written by conmux (mode 0600, atomically):

```json
{"version": 1,
 "entries": [{"name": "work", "path": "/srv/work"}],
 "bookmarks": {"6": "/srv/work", "7": "/var/log"}}
```

## What the server keeps, and what survives what

The model of a pane lives in the server: both panels' directories, sort, view mode, cursor, selection, which side is active, whether the panels are hidden, the quick view, the open viewer (file and offset, wrap, hex, follow, encoding, search) and the file the editor has open. It is written to `<state dir>/fm/<server name>/<session>.json` (mode 0600, directory 0700) at most once a second and only when something changed, through a temporary file, `fsync` and rename. Every client of the session sees the same model; changes are small patches.

| Event | Panels, cursor, selection | Open viewer | Unsaved editor text | Running job |
|---|---|---|---|---|
| Detach, reattach (same or other client) | kept | kept | kept | keeps running |
| Client killed (`kill -9`), ssh link dropped | kept | kept | kept (server has it) | keeps running |
| `conmux upgrade` | kept (clients re-read their listings) | kept | kept | keeps running, the job host's link is handed over |
| Server crash with the PTY host alive | kept; the cursor, selection and viewer offset can be up to 1 s old | kept (same age) | kept (the swap journal) | keeps running (the job host is a separate process) |
| Server stopped and started again (`kill-server`, then `conmux restore` or `new -A`) | restored from the snapshot | restored at its offset | offered back by the question above | an interrupted persistent job resumes |
| Reboot | restored after `conmux restore` / `new -A` | restored | offered back | resumes once a server is started (see below) |
| Result lists of find and checksums | lost on reattach (held by the client) | | | |
| A selection of more than 50 000 names | not stored | | | |

A damaged, foreign or too-new snapshot is set aside as `.damaged`, the pane gets defaults, and a toast says so. A snapshot holds no file contents.

## Jobs and the journal, in user terms

Copy, move, delete, checksum, rename, attribute changes, archive jobs and the rest run in the **job host**, a third process (besides the server and the PTY host) started on first use. It keeps running its jobs when the server dies, and a new server reconnects. Every job writes a **journal** in `<state dir>/jobs`: its header, then one record per finished file, then for a file over 8 MiB a progress record every 64 MiB after the data was forced to disk. Data reaches the disk before the record that says so; a file is written as `<name>.conmux-part` and renamed when complete; in a move across file systems the source is removed only after the target is renamed and verified. After a `kill -9` of the job host, a server crash or a reboot, an unfinished job walks its sources again, skips what the journal says is done and continues a large partial file at its last recorded offset when the source is unchanged. Journals of finished jobs are kept 7 days for the history in the jobs panel. The record layout is in [journal.md](journal.md).

**Persistent jobs.** A job started from the dialog is persistent unless its options say otherwise; the default comes from `~/.config/conmux/jobs.json` (`{"persistent": true}`; the file must be yours and not writable by others). A persistent job that was interrupted resumes by itself when a job host starts or reconnects; a job that is not persistent waits in the jobs panel for your yes. This default is a choice nobody has confirmed with the user yet.

**Summary on attach.** While no read-write client is attached to any session, the server notes what the jobs did. The first read-write client that attaches gets one toast: "jobs while nobody was attached: 1 finished (copy big); 1 resumed after a restart; 1 waits for a yes". The jobs panel lists the rest.

### After a reboot

Nothing runs until a server is started: `conmux new`, `conmux attach`, `conmux restore` or `conmux new -A` all start one, and a server starts the job host when unfinished journals wait. conmux installs nothing by itself. To start one at login without any code of conmux's own, two ways are described in [journal.md](journal.md); the `systemd --user` unit there reads:

```ini
[Unit]
Description=conmux server (resumes persistent file-manager jobs)

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 -m conmux restore
ExecStop=/usr/bin/python3 -m conmux kill-server
Environment=PYTHONPATH=/path/to/console_ui:/path/to/console_ui/apps/conmux

[Install]
WantedBy=default.target
```

Save it as `~/.config/systemd/user/conmux.service` and enable it with `systemctl --user enable --now conmux.service` (and `loginctl enable-linger $USER` to start it at boot without a login). **This unit has not been tried**: the simulated reboot in the tests kills every conmux process, it does not restart a machine or run systemd. `conmux restore` exits with status 1 when there was nothing to restore, so write `ExecStart=-...` if that matters to you. The alternative is the line `python3 -m conmux restore >/dev/null 2>&1 || true` in `~/.profile`, with `PYTHONPATH` set.

## Limits

- The panels and the dialogs have not been looked at in a real terminal by their authors; they were tested through a headless client. The attributes dialog (about 15 rows) and the multi-rename preview may not fit 24 rows.
- A regular expression that backtracks catastrophically holds the job host (find, multi-rename); Python's `re` cannot be interrupted.
- Folder sizes are cached in the job host by directory mtime; a file that grows in place shows the old size until you ask again.
- Two clients that replace a whole selection at the same moment can disagree until the next full sync.
- Copy throughput on ext4 to ext4 measured 64 % of `cp` for one 2 GiB file and 47 % for 20 000 small files, because a job forces its data to disk (`fdatasync`, `syncfs`) and `cp` does not; against `cp` plus `sync` it is 97 % and 58 %. To a 9p mount (`/mnt/d` on WSL) it was faster than `cp` (138 % and 171 %). The script: `apps/conmux/bench/fm_bench.py`.
- Hard links between files of which only some were copied before a kill become separate copies on resume. A mount point inside a tree being deleted was not tested (it needs root). Rename resume after a kill is implemented and untested.
- A listing of a huge directory runs on worker threads that share the interpreter lock with the server's loop: key latency in another pane rose from 0.4 ms to 1.4 ms at p99 while a 200 000-entry directory listed (the median did not change).
- The F7 commands (find, sizes, checksums, rename, attributes and the rest) are refused inside an archive.
- Remote panels and host-to-host copies were tested against a second conmux server on the same machine through a stand-in for `ssh`, not over a real ssh login to another host.
