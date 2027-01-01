# ConNAV

ConNAV (`connav`) is a dual-pane file manager for the terminal, on Linux and Windows, built on ConsoleUI. Its file engine is a Rust extension module; the viewer and editor are ConVU, embedded.

It is laid out like Far Manager and is not Far Manager: there are no plugins, and a terminal cannot send every key.

## What it does

- Two panels with tabs, a command line, a shell behind the panels, a key bar and menus.
- Copy, move, link, rename and delete as jobs that run while you work; delete goes to the trash.
- Archives: read zip and tar (plain, gz, bz2, xz), make zip, tar and tar.gz.
- Find files by mask and content, multi-rename, attributes and checksums.
- Compare folders, synchronise through a plan, find duplicates.
- Temp panels: lists of entries from many folders.
- Sessions: a list with folders and a form for servers over SFTP, SCP and FTP (plain and with TLS). Their folders are panels; a command typed there runs on the server over SSH, and `Shift+F11` opens a shell.
- Saved passwords, encrypted under one master password. The form never shows a saved one.
- Import of the session files of NetBox (`*.netbox`), with the passwords in them.
- Desk mode: every panel, viewer and shell as a movable window, with saved layouts.

## Install and run

From the repository root:

```sh
tools/build-connav.sh                 # Windows: tools\build-connav.ps1
python3 -m apps.connav [left] [right]
```

The build needs Rust, a C compiler (for the TLS crate `ring`) and `maturin`. See the [ConNAV README](../../apps/connav/README.md#install).

## Sessions

| Kind | Needs on this machine | What it is for |
|---|---|---|
| SFTP | OpenSSH's `ssh` | files of a server, commands and a shell on it |
| SCP | OpenSSH's `ssh` | a server with a shell and `scp`, and no SFTP |
| FTP, FTPS | nothing | files of an FTP server |

- By itself ConNAV never answers a host-key or certificate question, never connects again, never passes `ssh` free-text options, and never shows a saved password.
- A question of `ssh` is a dialog with OpenSSH 8.5 or later. Cancel ends that `ssh` at once, and no empty answer goes to the server; the [known limits](../../apps/connav/README.md#known-limits) say where a second `ssh` changes that.
- Saved passwords are encrypted under one master password. It protects against somebody who gets the file. Two limits: a typed password lives for a moment in a Python string, which cannot be wiped; and while the store is open, a program that runs as you can reach what ConNAV can reach. A forgotten master password loses the saved passwords and keeps the sessions.
- Plain FTP warns before every connect: the password and all files cross the network unencrypted. With TLS (FTPS) ConNAV shows the certificate at the first connect and keeps it for this host and port; another one is refused.
- A command typed on an SFTP or SCP site runs on the server, in the folder of the panel. `Shift+F11` opens a shell there.
- The import from NetBox takes the SFTP, SCP and FTP sessions, with their passwords into the encrypted store. It leaves out WebDAV and S3 sessions, tunnels, proxies and other settings ConNAV does not have, and names them. There is no export.
- Owner and group of a site are shown by name where the server's own account files give one.

## Pictures

In the viewer `p` steps through the picture modes the terminal can draw, and `+`, `-` and `0` zoom. See [ConVU's README](../../apps/convu/README.md#pictures).

## What the engine is made of

The library `console_ui` has no third-party dependency. ConNAV's engine is a compiled module that needs nothing installed beside it, because the crates it is built from are compiled in: hash, archive, secret-store, FTP and TLS crates, `regex-automata` and `pyo3`, with what they pull in. Crates of other authors in the binary: <!-- crates:count:connav -->52 on Linux, 54 on Windows<!-- /crates -->. `ring`, through `rustls`, is the one part with C and assembly. The list and the licences are in the [ConNAV README](../../apps/connav/README.md#what-the-engine-is-made-of).

## Reading

- [ConNAV README](../../apps/connav/README.md): install, engine, tasks, state files, [security](../../apps/connav/README.md#security), [known limits](../../apps/connav/README.md#known-limits).
- [Sessions](../../apps/connav/README.md#sessions-sftp-scp-and-ftp): the fields, connecting, [saved passwords](../../apps/connav/README.md#saved-passwords).
- Inside the program, `F1` lists every key and action.
