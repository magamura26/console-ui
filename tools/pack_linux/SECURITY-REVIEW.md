# Security review notes

Covers convu, conmux, connav, the library console_ui, its optional Rust core console_ui_core and the installer, on Linux. `PACKAGE` names the programs that are in this package; skip the parts about the others. The facts come from reading the source of this release line. The table of open issues is at the end.

## Summary

| Question | convu | conmux | connav |
|---|---|---|---|
| Network sockets (TCP, UDP) | none | none | TCP, for the FTP sites the user connects; see Network |
| Can reach another machine | no | yes, through the system `ssh` and `xdg-open`; see Network | the same, and FTP sites by itself |
| Update check, telemetry | none | none | none |
| Background process | none | a server per user, until it is ended | none |
| Starts other programs | no | yes, shells and the programs listed below | the same |
| Deletes, moves and overwrites files | saves the file that is edited | in its file manager | yes, that is its purpose |
| Stores passwords | no | no | when the user asks for it, encrypted; see Saved passwords of connav |
| Needs root, setuid, capabilities | no | no | no |
| Listens on | nothing | UNIX sockets, mode 0600, same user only | a UNIX socket, mode 0600, while an `ssh` it started may ask something; a TCP port for one connection of an FTP server, only for a site with `"passive": false` |

convu, conmux and console_ui are Python source. The package marked `py` holds no binary. The package marked `rust` holds one `.so` per Python version in `lib/console_ui_core/`. connav is Python source and a file engine in Rust, one `.so` per Python version, and a small program `_askpass`, all in `lib/connav/`. `MANIFEST.json` lists every binary with its hash.

## Approving the binaries

The Rust core console_ui_core only makes the programs faster. Without it, or with `CONUI_CORE=py`, convu and conmux run in Python, so a site that allows no binaries can use the `py` package for them. connav does not start without its engine. Without `_askpass` it runs, but `ssh` cannot ask for a password.

Where `fapolicyd` or a similar control is active, approve the files by the hashes in `SHA256SUMS`. A file system mounted `noexec` stops the `.so` files from loading, and the start scripts then need `sh PATH`. The installer reports both cases and changes no security setting. A separate source package (`conui-...-source.tar.gz`) holds the source and all crates for a build without network.

## Files

Paths follow the XDG variables; the defaults are shown.

**convu** writes a file only when the user saves it: first to `.<name>.<random>.tmp` beside the target, mode 0600, then renamed. While a file is edited, a copy of the original is in an unnamed temporary file (`TMPDIR`). It has no log and no recording.

**Library**, `~/.config/conui/`: `config.json` (settings), `places.json` (pinned folders of the file dialog), `themes/`.

**connav** reads, copies, moves, deletes and renames the files the user names, with the rights of the user. Delete goes to `~/.local/share/Trash`, or `.Trash-<uid>` on the volume, unless the user chooses otherwise. Part files of a copy are named `.connav-part` and lie beside the target.

| Path | Content |
|---|---|
| `~/.config/conui/connav/` | state, one JSON file each: panels, folder history, **command history**, hotlist, layouts, SFTP and FTP sites (no passwords), the certificates of FTP servers the user accepted, user menu. Folder 0700, files 0600; a folder that is a link, has another owner or can be written by others is not used |
| `~/.config/conui/connav/secrets.json` | saved passwords, encrypted; only after the user chose Save |
| `~/.config/conui/connav/`, folders with random names | **private copies** of files from archives and servers that are open in the viewer, the editor or another program; removed after use, or at the next start after a crash |
| `$XDG_RUNTIME_DIR/connav-askpass-<random>/`, else in `TMPDIR` or `/tmp` | socket for the questions of one `ssh`, folder 0700 |

**conmux**

| Path | Content |
|---|---|
| `$XDG_RUNTIME_DIR/conmux`, else `/tmp/conmux-<uid>` | sockets and lock, folder 0700; a link or a foreign owner is refused |
| `~/.config/conmux/` | layouts, triggers, user menu, host list, job settings; a file that others can write is refused |
| `~/.local/state/conmux/<server>.log` | server log |
| `~/.local/state/conmux/*.spill` | **terminal output** that no longer fits in memory, compressed, at most 512 MiB per pane, deleted with the pane |
| `~/.local/state/conmux/swap/` | **unsaved text** of the editor |
| `~/.local/state/conmux/recordings/`, `rewind/` | recordings the user started, or of all panes when `CONMUX_ALWAYS_RECORD` is set |
| `~/.local/state/conmux/resurrect/` | names, folders and declared commands of sessions, no screen text |
| `~/.local/state/conmux/jobs/`, `xfer/`, `fm/`, `archives/`, `notices/` | state of file jobs and of the file manager |
| `~/.local/share/Trash`, or `.Trash-<uid>` on the volume | files deleted to the trash |

The state folder is 0700 and private files are 0600. The last 2 MiB of output of each pane are also kept in memory for replay; `CONMUX_FLIGHT_RECORDER=0` turns that off. Recording of typed input is off by default and pauses while the terminal echo is off, as at a password prompt.

## Processes of conmux

Nothing is started through `shell=True` or `os.system`. No start file, systemd unit or cron entry is written: after a reboot nothing runs until the user starts it.

| Process | Started by |
|---|---|
| Server (`python -m conmux.server`), detached from the terminal | the user, with `new`, `desk` or `proxy --start` |
| `conmux-ptyhost`, keeps the shells alive when the server restarts | the server |
| Job host (`python -m conmux.jobhost`), copies, moves and deletes files | the first file job, or an unfinished one at server start |
| Shells and commands in panes | the user, a layout or a restored session |
| Trigger commands | output of a pane that matches a trigger the user wrote |
| `7z`, `7za`, `7zz`, `unrar`, `zstd` | the user opens, packs or unpacks an archive |
| `ssh` | see Network |
| `xdg-open` | the user opens a link and confirms the address |

- The server ends with `conmux kill-server`, or 5 seconds after the last session and client are gone. A running file job is finished first by the job host.
- File jobs that a stop interrupted continue at the next server start. `{"persistent": false}` in `~/.config/conmux/jobs.json` turns that off.
- `conmux-ptyhost` writes its own `/proc/self/mem` to set its process title. Monitoring may report this.

## Processes of connav

Nothing is started through `shell=True` or `os.system`, and nothing stays after connav has ended, except programs the user opened in a window of their own and a master of `ssh` connection sharing when the user's `ssh` configuration asks for one.

| Process | Started by |
|---|---|
| `$SHELL` when it is of the `sh` family, else `/bin/sh` | the user, with a command, the shell view or a shell window |
| Entries of the user menu, file associations, external viewer and editor | the user; the last two run without a shell |
| `ssh`, with `_askpass` for its questions | see Network |
| `xdg-open` | the user opens a file with the program the system has for it |
| `conmux` | the user opens a conmux session in a window; the first one in `PATH` is taken |

## Saved passwords of connav

- Nothing is saved unless the user chooses Save in a question of `ssh` or for the password of an FTP site, and then only after that password worked.
- Each password is encrypted with ChaCha20-Poly1305. The key comes from a master password through Argon2id (64 MiB). The master password is stored nowhere.
- The names of the entries (user, host, path of the key file) are readable in the file.
- It protects against somebody who gets the file. It does not protect against a program that runs as the same user while the store is open.
- A site that forbids saved passwords can tell its users not to use Save. There is no switch that turns it off.

## Network

- The programs open no TCP or UDP socket, except connav for FTP sites. Every other connection to another machine is made by the system `ssh`, or by the browser that `xdg-open` starts.
- connav connects to an FTP site when the user connects it, only to the host and port of its entry, and for the data to the same address. TLS (rustls, with ring) comes before the password. The first certificate of a host and port is shown to the user, and No is the default; the accepted one is pinned, and another one is refused. There is no list of authorities. A site can be set to plain FTP (`"tls": "none"`): a warning comes before every connect, and the password and the files are not protected on the way.
- connav starts `ssh` when the user connects an SFTP site, or runs a command or a shell on one. A panel that was on a site at the last run shows "Not connected" and does not connect by itself. It adds no option that weakens the check of host keys: a question about a host key is shown to the user, and No is the default.
- conmux starts `ssh` when the user runs `conmux attach --ssh HOST` or picks a host in its file manager.
- **conmux also starts it without a question** when a saved file manager had a remote folder open and the user attaches again, and see open issue 3. A site that forbids this can point `CONMUX_SSH` to a program that refuses.
- Files on network mounts are reached by the system. connav asks before it follows a link that leads to one.
- Resolving user and group names goes through the system, which may ask a directory service.

## Local sockets

`<server>.sock` and `<server>.jobs.sock` are created with mode 0600. The peer's user id is read from the kernel (`SO_PEERCRED`) and must be the server's. Any process of the same user can control the server: send keys, read screens and start commands. That is by design, as with tmux.

## Untrusted output and files

- Control sequences from files and programs are removed before text reaches the terminal. Open issue 4 is the exception.
- A program in a pane can **write** the clipboard of the terminal (OSC 52, at most 100 KiB) while its window is shown. There is no switch for it. It cannot read the clipboard.
- convu reads members of ZIP and TAR files in memory, with limits, and extracts nothing.
- connav reads ZIP and TAR (gzip, bzip2, xz) in its engine, with limits on members, size, depth and ratio. Links from an archive or a server are made only when they stay inside the target folder. Files from there arrive with mode 755 at most and without set-id bits. It starts no unpacker.
- conmux extracts ZIP and TAR itself: no path outside the target, no device files, no setuid bits, limits on size, count and ratio. 7z and RAR are left to the external program (open issue 5).

## Settings that can run commands

Anyone who can write these files as the user can run commands as the user: `triggers.json`, `layouts/`, `usermenu.json`, `fieldtest.json`, saved sessions, the user menu of connav, and `fm.ssh_options` and the block `connav` (viewer, editor, file associations) in `~/.config/conui/config.json`. A user menu file of connav can also stand in a folder; its commands run when the user picks them. conmux checks owner and mode of its own configuration files. `config.json` is **not** checked and is written with the user's umask, so with a umask such as 002 the group can change it.

## Code that loads code

No `eval`, `exec` or `pickle`, and no plugin folder. `marshal` passes state between conmux's own processes. `ctypes` loads libc only. The user's own `PYTHONPATH` stays in effect, after the package's `lib` folder.

## Rust parts

**Engine of connav** (`rust/connav-core`, `rust/connav-py`): it does all file work, so it opens, writes and deletes files, starts threads and starts `ssh`; it also holds the FTP and TLS client. `ring` in it is C and assembly. `unsafe` is used for system calls (`src/sys/`) and for access to Python objects. **`_askpass`** (`rust/connav-askpass`) uses only the standard library: it takes the question of `ssh` to the socket named in its environment and prints the answer.

**console_ui_core**: it opens no file and no socket and starts no process or thread. Its system calls are `read` and `poll` on descriptors that Python hands over. `unsafe` is used for access to Python objects (`rust/conui-py`) and for those two calls (`rust/conui-core/src/drain.rs`). Crates with version, licence and hash are in `COMPONENTS.json`; build tools and compiler versions are in `MANIFEST.json`.

## Installer

- `install.sh` writes only below the prefix: `bin/<program>`, `share/conui/<release>/` and the link `share/conui/current`. It checks every file against `SHA256SUMS` before it writes and again while it copies.
- It starts the chosen Python and standard system tools, and imports the installed modules once as a test. It uses no network, no `sudo` and no pip.
- It refuses a prefix that another user can change, and a program in `bin` that it did not write.
- `uninstall.sh` removes the files recorded at install time. Settings and state stay.
- `SHA256SUMS` shows damage and change, not origin. Compare the hash of the archive with the one received by another way.

## Open issues

| # | Issue | Who is affected |
|---|---|---|
| 1 | File manager with fish as shell: a folder name that ends in a backslash breaks the quoting, and the next folder name is read as commands. | fish users who enter folders made by others |
| 2 | tcsh, nushell, xonsh and PowerShell are quoted like a POSIX shell. | users of these shells in the file manager |
| 3 | A remote server the user attached to can make the client start `ssh` to a host the server names. | users of `attach --ssh` to a server they do not trust |
| 4 | Error text of a server is printed without removing control sequences. | the same |
| 5 | 7z and RAR archives are unpacked by the external program first and checked after. A hostile archive can fill the disk, and an old 7z can write outside the target. | users who unpack archives from others |
| 6 | Copies from a remote machine keep setuid, setgid and world-writable bits. The files belong to the user who copies. | users of the remote file manager |
| 7 | connav: a host that `ssh` goes through (`ProxyJump`) with the same user and host name as the site on another port asks in the same words and gets the password of the site. | users of such an `ssh` configuration |
| 8 | connav: with connection sharing (`ControlMaster auto`) the master can outlive connav, and what it asks later could reach a program of the same user that took the free name of the socket. | the same |
| 9 | `config.json` is not checked for owner and mode; see Settings that can run commands. | systems with a umask that lets the group write |

## Not verified

- connav against a real `ssh` server: its tests use a stand-in and the `sftp-server` of OpenSSH over local folders.
- connav against a real FTP server: its tests use a stand-in on 127.0.0.1.
- Running under `fapolicyd` and with SELinux denials.
- A system with exactly glibc 2.28. The highest glibc symbol version each binary needs was read from the file and is in `MANIFEST.json`.
