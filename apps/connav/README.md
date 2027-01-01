# ConNAV

A dual-pane file manager for the terminal, built on [console_ui](https://github.com/magamura26/console-ui/blob/main/README.md) and laid out like Far Manager: two panels, a command line under them, a key bar, and a shell behind the panels. The Python package is `connav`; its file engine is a Rust extension module, `connav._core`.

Pages: [ConNAV in the repository documentation](https://github.com/magamura26/console-ui/blob/main/docs/suite/connav.md). Inside the program, `F1` lists every key and action.

## What it is, and what it is not

- A file manager for this machine and for folders of SFTP, SCP and FTP servers, with archives, compare and synchronise, find, multi-rename, temp panels, a viewer and editor (ConVU, embedded), a desk mode with movable windows, and a shell.
- Linux and Windows. macOS and BSD were not tried.
- The engine does the file work: listing, copying, deleting, searching, comparing, archives. The Python side draws and asks. Without the engine ConNAV does not start.
- It is not Far Manager. There are no plugins and no macros of Far's kind. A terminal cannot send every key of Far; `F1` names the replacements.
- Servers are reached by SFTP, or SCP where a server has no SFTP, through the `ssh` of the system. ConNAV shows what `ssh` asks (a password, a passphrase, the key of a new host) when that `ssh` is OpenSSH 8.5 or later. A command typed on a site runs on the server, and `Shift+F11` opens a shell there. FTP, plain and with TLS, is in the engine (see "FTP and FTPS"). There is no other remote protocol.
- The texts are in English, German, Hungarian, Spanish and French. English is the default. Choose the language in the `≡` menu under **Language**. The choice is saved in the `config.json` that all console_ui programs share, so the others use it too. When `config.json` or `CONUI_LANG` names a language ConNAV has no texts for, it starts in English and leaves the setting as it is.
- The dialogs of the viewer and the editor (ConVU) are English in every language: ConVU has no language tables yet.
- To add a language, put a `<code>.json` beside `apps/connav/en.json` with the same keys (`de.json`; a key it lacks stays English), for a code that `console_ui/i18n` has a table for too. ConNAV then lists it under **Language** in the system menu. A key that `en.json` does not have is never shown. Check the file with `python apps/connav/tests/lang_check.py <path to the file>` from the top folder, with the engine built: it reports missing and unknown keys, letters that two entries of a menu share, and texts that do not fit on a screen of 80 columns.
- Version 0.1.0.

## Install

ConNAV needs Python 3.9 or newer and three packages of this repository: `console-ui` 1.2.0 or newer, `console-ui-core`, and `convu` 1.2.0 or newer.

From a clone, run it without installing:

```sh
tools/build-connav.sh                 # Windows: tools\build-connav.ps1
python3 -m apps.connav                # from the repository root
```

To install the `connav` command, pass `--install` (Windows: `-Install`). The script installs only `connav` itself (`pip --no-deps`), so install the other three packages first.

## The engine and how to build it

The engine is two crates: `rust/connav-core` (plain Rust) and `rust/connav-py` (the PyO3 module). One engine file serves one CPython version on one platform, for example `_core.cp314-win_amd64.pyd` or `_core.cpython-39-x86_64-linux-gnu.so`. The ABI number of this version is 18. A third crate, `rust/connav-askpass`, is a small program of its own (standard library only): `ssh` starts it for each of its questions, and it hands the question to the ConNAV that started that `ssh`.

The build needs Rust (rustup; the MSVC toolchain on Windows) and `maturin` in the Python that will use the engine:

```sh
python3 -m pip install --user maturin
tools/build-connav.sh                 # Windows: tools\build-connav.ps1
```

The script builds the helper program and a release wheel into `rust/target/wheels`, and copies the engine and the helper (`_askpass.exe` on Windows, `_askpass` elsewhere) into `apps/connav`. `--uninstall` (`-Uninstall`) removes all three. Do not use `maturin develop`: it puts the whole `apps/` folder on the import path.

The source archive for PyPI comes from `python tools/connav_sdist.py` (into `dist/connav-sdist`), not from `maturin sdist` in `apps/connav`, whose archive cannot be built. An install from it builds the engine and the helper.

### What the engine is made of

The Python package has no third-party Python dependency. The engine is a compiled module that needs nothing installed beside it, because the crates it is built from are compiled into it: it is self-contained, and it is made from several sources. They are the hash crates (`sha2`, `md-5`, `crc32fast`), the archive crates (`miniz_oxide`, `bzip2`, `lzma-rust2`), the secret store's (`argon2`, `chacha20poly1305`, `getrandom`, `zeroize`), the FTP and TLS crates (`suppaftp`, `rustls`, `ring`), `regex-automata`, `pyo3` for the binding, the platform crates (`libc`, `windows-sys`), and what all of these pull in. `ring`, through `rustls`, is the one part with C and assembly, so the build needs a C compiler too: on Windows the MSVC compiler that the MSVC toolchain of Rust needs anyway (Visual Studio Build Tools), on Linux `cc`, for example `gcc`. The release wheels for Linux are built with `zig` in its place (`tools/build-wheels-linux.sh`).

Crates of other authors compiled into the binary: <!-- crates:count:connav -->52 on Linux, 54 on Windows<!-- /crates -->. The table also has those that only run while it is built. The wheels and archives carry their licence texts (`.dist-info/licenses/THIRD-PARTY.txt` in a wheel, `licenses/` in an archive). `connav-core` and `connav-py` are of this repository, LGPL-3.0-or-later; the helper program uses the standard library only. The table is written by `python tools/rust_licenses.py --write`, and `--check` fails when it no longer fits `rust/Cargo.lock`.

<!-- crates:table:connav -->
| crate | version | licence | in the binary |
|---|---|---|---|
| `adler2` | 2.0.1 | 0BSD OR MIT OR Apache-2.0 | yes |
| `aead` | 0.6.1 | MIT OR Apache-2.0 | yes |
| `aho-corasick` | 1.1.5 | Unlicense OR MIT | yes |
| `argon2` | 0.6.0 | MIT OR Apache-2.0 | yes |
| `base64ct` | 1.8.3 | Apache-2.0 OR MIT | yes |
| `blake2` | 0.11.0 | MIT OR Apache-2.0 | yes |
| `block-buffer` | 0.12.3 | MIT OR Apache-2.0 | yes |
| `bzip2` | 0.6.1 | MIT OR Apache-2.0 | yes |
| `cc` | 1.16.0 | MIT OR Apache-2.0 | no, build only |
| `cfg-if` | 1.0.5 | MIT OR Apache-2.0 | yes |
| `chacha20` | 0.10.2 | MIT OR Apache-2.0 | yes |
| `chacha20poly1305` | 0.11.0 | Apache-2.0 OR MIT | yes |
| `cipher` | 0.5.3 | MIT OR Apache-2.0 | yes |
| `cmov` | 0.5.4 | Apache-2.0 OR MIT | yes |
| `const-oid` | 0.10.3 | Apache-2.0 OR MIT | yes |
| `cpufeatures` | 0.3.2 | MIT OR Apache-2.0 | yes |
| `crc32fast` | 1.5.6 | MIT OR Apache-2.0 | yes |
| `crypto-common` | 0.2.2 | MIT OR Apache-2.0 | yes |
| `ctutils` | 0.4.9 | Apache-2.0 OR MIT | yes |
| `digest` | 0.11.3 | MIT OR Apache-2.0 | yes |
| `find-msvc-tools` | 0.1.18 | MIT OR Apache-2.0 | no, build only |
| `getrandom` | 0.2.17 | MIT OR Apache-2.0 | yes |
| `getrandom` | 0.4.4 | MIT OR Apache-2.0 | yes |
| `heck` | 0.5.0 | MIT OR Apache-2.0 | no, build only |
| `hybrid-array` | 0.4.16 | MIT OR Apache-2.0 | yes |
| `inout` | 0.2.6 | MIT OR Apache-2.0 | yes |
| `jiff` | 1.1.1 | Unlicense OR MIT | yes |
| `jiff-core` | 1.1.1 | Unlicense OR MIT | yes |
| `lazy-regex` | 3.6.2 | MIT | yes |
| `lazy-regex-proc_macros` | 3.6.2 | MIT | no, build only |
| `libbz2-rs-sys` | 0.2.8 | bzip2-1.0.6 | yes |
| `libc` | 0.2.191 | MIT OR Apache-2.0 | yes |
| `log` | 0.4.35 | MIT OR Apache-2.0 | yes |
| `lzma-rust2` | 0.27.0 | Apache-2.0 | yes |
| `md-5` | 0.11.0 | MIT OR Apache-2.0 | yes |
| `memchr` | 2.8.4 | Unlicense OR MIT | yes |
| `miniz_oxide` | 0.9.1 | MIT OR Zlib OR Apache-2.0 | yes |
| `once_cell` | 1.21.4 | MIT OR Apache-2.0 | yes |
| `poly1305` | 0.9.1 | Apache-2.0 OR MIT | yes |
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 | no, build only |
| `pyo3` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-build-config` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-ffi` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-macros` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-macros-backend` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `quote` | 1.0.47 | MIT OR Apache-2.0 | no, build only |
| `regex` | 1.13.2 | MIT OR Apache-2.0 | yes |
| `regex-automata` | 0.4.19 | MIT OR Apache-2.0 | yes |
| `regex-syntax` | 0.8.12 | MIT OR Apache-2.0 | yes |
| `ring` | 0.17.14 | Apache-2.0 AND ISC | yes |
| `rustls` | 0.23.49 | Apache-2.0 OR ISC OR MIT | yes |
| `rustls-pki-types` | 1.16.0 | MIT OR Apache-2.0 | yes |
| `rustls-webpki` | 0.103.17 | ISC | yes |
| `sha2` | 0.11.3 | MIT OR Apache-2.0 | yes |
| `shlex` | 2.0.1 | MIT OR Apache-2.0 | no, build only |
| `subtle` | 2.6.1 | BSD-3-Clause | yes |
| `suppaftp` | 13.1.0 | MIT OR Apache-2.0 | yes |
| `syn` | 3.0.10 | MIT OR Apache-2.0 | no, build only |
| `target-lexicon` | 0.13.6 | Apache-2.0 WITH LLVM-exception | no, build only |
| `thiserror` | 2.0.27 | MIT OR Apache-2.0 | yes |
| `thiserror-impl` | 2.0.27 | MIT OR Apache-2.0 | no, build only |
| `typenum` | 1.20.1 | MIT OR Apache-2.0 | yes |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | no, build only |
| `universal-hash` | 0.6.1 | MIT OR Apache-2.0 | yes |
| `untrusted` | 0.9.0 | ISC | yes |
| `windows-link` | 0.101.0 | MIT OR Apache-2.0 | yes (Windows only) |
| `windows-sys` | 0.101.0 | MIT OR Apache-2.0 | yes (Windows only) |
| `zeroize` | 1.9.2 | Apache-2.0 OR MIT | yes |
<!-- /crates -->

## The screen, by task

```sh
connav [left] [right] [--desk] [--layout NAME] [--version]
```

Two panels, a command line, a key bar. `F9` opens the menu bar, `F11` the command palette, `F1` the help, `F10` quits.

| Task | Keys |
|---|---|
| Move, select | arrows, `Insert`, `+` `-` `*`, `Alt`+letter for quick search, `Tab` to the other panel |
| Copy, move, make | `F5` copy, `F6` move or rename, `Shift+F5`, `Shift+F6`, `Alt+F6` link, `F7` folder, `Shift+F4` new file |
| Delete | `F8` to the trash, `Shift+Delete` for good |
| Jobs | `Shift+F12`: show, pause, log, cancel. See "The progress box" |
| Attributes, checksums | `Ctrl+A`; checksum files from the Files menu |
| Properties | `Alt+Enter`, or Files > Properties where the terminal keeps that key for itself; a checksum and the content of a folder on request |
| Size of a folder | `F3` on it, or Files > Size of folders for the marked ones. The order by size (`Ctrl+F6`) goes by the counted sizes; `Ctrl+F11` ("Folders first") off puts the folders among the files |
| Views | `Ctrl+1` to `Ctrl+5`: brief, medium, full, wide, detailed; in a view with one column `Left` and `Right` go to the ends while the command line is empty |
| Width of the panels | drag the divider between them, or `Ctrl+Left` and `Ctrl+Right` while the command line is empty: one column each; Window > Same width |
| Order | `Ctrl+F3` name, `Ctrl+F4` extension, `Ctrl+F5` time of writing, `Ctrl+F6` size, `Ctrl+F7` unsorted, `Ctrl+F8` creation, `Ctrl+F9` access; `Ctrl+F10` reverse, `Ctrl+F11` folders first, `Ctrl+F12` menu |
| Hidden files, filter | `Ctrl+H`, `Ctrl+I` |
| Units of sizes | `Shift+F8` or a right click on the title "Size": by 1024, by 1000, all digits, all digits where they fit |
| Rename many | `Alt+F5` |
| Archives | `Enter` or `Ctrl+PgDn` opens, `Shift+F1` packs, `Shift+F2` extracts |
| Find | `Alt+F7` files, `Alt+F10` folder, `Ctrl+T` tree. In the results `Insert`, `+` `-` `*` select, `F5` sends the selected ones, or all, to a temp panel |
| Compare, synchronise | `Shift+F3`; `F2` in the compare window shows the plan |
| Duplicates | Commands menu; it deletes nothing |
| Temp panels | `Ctrl+S` sends, `tmp:0` to `tmp:9` |
| Viewer and editor | `F3`, `F4`, `Alt+F3`, `Alt+F4`, `Ctrl+Q` quick view: text, bytes in hex, pictures drawn with quarter characters; in desk mode a window that follows the active one |
| Command line, shell | type and press `Enter`; `Ctrl+O` shell, `Ctrl+Up` and `Ctrl+Down` lower and raise the panels so that its last lines show below them, `Alt+F8` history, `F2` user menu, `Ctrl+G` command for each file; `Shift+F11` remote shell on a site |
| Desk mode, layouts | `Alt+F9`, `F12`, Window menu; `connav --desk`, `--layout NAME`. A viewer or editor window opens where the last one was left. The window with a conmux session (not on Windows) lists the sessions that run on the server `default`, with a row for another name; `SERVER/` as the name lists those of another server |
| Settings | Options > Preferences, pages: sizes, confirmations, viewer and editor, what the compare and duplicate forms begin with, language and theme |

`F10` quits from every window; a shell window gives it to its program. `Esc` closes the windows of a compare, of find results and of duplicates. The `≡` menu, first in the menu bar, has Help, Theme, Language, FPS counter, Uncapped frame rate, About and Quit.

### The progress box

A copy, move, pack or synchronise shows what it does, from where and to where, a bar of the file in hand, under "Total" the files and bytes done, a bar of the whole job, and the time, the time that remains and the speed. Delete, new folder, link, attributes and rename show files only. The box can pause, go to the background or cancel. The list of jobs shows percentage, speed and remaining time.

### Pictures

In the viewer `p` steps through the ways to draw a picture: half blocks, quadrants, braille, sixel and kitty, of which only those the terminal answered for are offered. `+` or `=`, `-` and `0` zoom from 10 to 400 percent; the arrows, `PgUp`, `PgDn`, `Home` and `End` move over a picture that is larger than the window, as do `Ctrl` with the wheel and a drag. The quick view draws pictures with quarter characters and does not zoom. More about the modes, and which terminals draw which: [ConVU's README](https://github.com/magamura26/console-ui/blob/main/apps/convu/README.md#pictures).

### Command line and shell

The shell is `cmd.exe` on Windows, never PowerShell. Elsewhere it is `$SHELL` when that is a shell of the `sh` family, else `/bin/sh`. Commands are typed only into `bash`: a `sh` that is not `bash` gets none. A plain `cd` moves the active panel. A command typed with a blank in front stays out of the history.

### Sessions: SFTP, SCP and FTP

A session is an entry of a list you keep: a server and how ConNAV reaches it. SFTP and SCP go through the `ssh` of the system (OpenSSH), and `ssh` signs in with your keys, your ssh agent or a password. FTP is spoken by ConNAV itself. When `ssh` or a server asks something, ConNAV shows the question (see "What ssh asks" below). ConNAV never answers a host-key question itself. Without an `ssh` program on the machine a dialog says so and nothing else is tried.

What each kind needs:

| Kind | On this machine | On the server |
|---|---|---|
| SFTP | OpenSSH's `ssh` (8.5 or later, so that ConNAV can show what it asks) | SSH with SFTP |
| SCP | the same | SSH with a shell and `scp` |
| FTP, FTPS | nothing: ConNAV speaks it itself | an FTP server, with TLS for FTPS |

By itself ConNAV never answers the question about the key of a host or about a certificate, never connects again, never passes `ssh` an option you typed as free text, and never shows a saved password.

"Sessions" in the Commands menu opens the list, and `Insert` there the form. It has five pages; `Ctrl+PgUp` and `Ctrl+PgDn` turn them. What a protocol does not use is dim.

| Page | Field | What it takes |
|---|---|---|
| Session | Name | 1 to 200 characters. A `/` makes folders: `work/box` is `box` in the folder `work` of the list. A folder is there as long as a session is in it |
| | Protocol | SFTP, SCP (a server with a shell and `scp`, and no SFTP) or FTP |
| | Host | letters, digits, `.`, `-`, `_` and `:`; no `-` at the start |
| | Port | 1 to 65535. A new session has 22, or 21 for FTP. An empty one is what your `ssh` configuration says, and 21 for FTP |
| | User | letters, digits, `.`, `_`, `-`, `@` and `+`; no `-` at the start. FTP needs one, and so does a saved password |
| | Password, Save password | see "Saved passwords" below |
| | Key file | optional, not for FTP; the full path of a file of this machine. `~/` and a path that is not full count from the home folder. It is a key as OpenSSH writes it |
| Directories | Remote folder | optional; a path of the server that begins with `/`. Without it the panel opens the folder the server starts in |
| | Local folder | optional; the other panel goes there when the session connects from the list, the location menu or its name |
| Connection | Time limit | seconds the server has for each answer while the session opens, 1 to 86400 |
| | Keep-alive | seconds without a word from the server after which `ssh` asks it for a sign of life (`ServerAliveInterval`), 0 to 3600; 0 is off. Not for FTP |
| | Passive mode | FTP only: ConNAV opens the connection for the data. Without it the server does |
| SSH | Compression | `ssh` compresses what it sends (`Compression=yes`) |
| | Try the agent | without it `ssh` asks no agent for a key (`IdentityAgent=none`) |
| FTP | TLS | before the password is sent (explicit), or none. TLS from the first byte (implicit, port 990) can be chosen and is refused |

The settings of `ssh` hold for the panels, for commands and for a shell on the server. There is no field for other options of `ssh`: what your `ssh` configuration says for the host applies. The form says what a field does not take, in the words of the engine. "OK" keeps the session, "Connect" keeps it and connects. The list is the state file `sessions` and holds nothing secret. An entry is checked again right before every connect, so an entry that was edited by hand and breaks a rule starts nothing. The list of an earlier ConNAV, the state file `sites`, is taken over once and stays as it was.

In a location a session is one word, `<site>`: `sftp:<site>/<path>`, `scp:<site>/<path>`, `ftp:<site>/<path>`. It is the last part of the name, with `_` for every character but letters, digits, `.`, `_`, `@` and `-`, and with a number behind it when another session has the word already. A session that gets another name gets another word: a place in the hotlist or the history that has the old one does not find it any more. While ConNAV runs, the word of a session that was removed or renamed goes to no other session; after a restart a new session can get it, and an old place in the hotlist leads there then.

A session that is connected keeps its name, protocol, host, user, port, key file, TLS and passive mode: these fields are dim until it is disconnected. The rest can be changed and holds from the next connect on. When the file `sessions` gets another entry for a connected session, by hand or from another ConNAV, the session stays on the server it was opened with; the next time it is picked, ConNAV shows both entries and asks: disconnect and connect with the entry of the list, or cancel. Cancel is the first answer.

| Task | Where |
|---|---|
| Open the list | "Sessions" in the Commands menu; `sftp:` on the command line; "Sessions" in the location menu (`Alt+F1`, `Alt+F2`) |
| In the list | `Enter` connects or opens a folder, `Insert` adds, `F4` changes, `F5` copies, `F8` or `Delete` removes after a question, `F2` is a menu: disconnect, import, and what is said below of the master password. Typing leaves the rows that have the text |
| Connect | the session in the location menu; `Enter` in the list; "Connect" in the form; `sftp:<name>` or `sftp:<name>/<path>` on the command line (`scp:` and `ftp:` do the same), with the name of the session or its `<site>` (when a text is the name of one and the `<site>` of another, the name counts, and a message says so); `Enter` on a panel that says "Not connected" |
| Disconnect | "Disconnect" with the name of the session in the location menu; `F2` in the list; "Disconnect a session" in the Commands menu. Leaving ConNAV ends every session |

The three commands have no key of their own; they are in the Commands menu and in the palette (`F11`).

While ConNAV connects, a box says so, what is typed meanwhile is dropped, and `Esc` gives up, also while a question of `ssh` is on the screen. A failure is a dialog with what `ssh` said. A name that is not in the list is a message, and nothing is looked up for it. Nothing connects by itself: a panel that was on a site at the last run, in a layout or behind an entry of the history shows its place and "Not connected", and after a session ended a message has the last words of `ssh`. `Enter` connects; after a session that ended, it first shows why and asks. Reading the folder again (`Ctrl+R`) does not connect. A session stays open when its panels left, until the site is disconnected or ConNAV ends; the right end of the key bar names the sessions that are connected.

#### Import from NetBox

"Import from NetBox" in the menu of the list (`F2`) reads a session file that NetBox exported (`*.netbox`, version 2.0 or later, UTF-8, at most 1 MiB and 1000 sessions). ConNAV shows what is in it, with a mark at each session it cannot take: "not supported" (WebDAV, S3, an unknown protocol) or "unreadable" (no host, or a host, user or folder that can be none). After "Import" the others go into the list. For a name the list has already ConNAV asks: a number behind the name, replace, or leave out, for this one or for all. Nothing is connected and nothing is looked up.

- Taken: name with its folders, protocol, host, port, user, password, key file, remote and local folder, TLS and passive mode of FTP, time limit, compression, the agent, and the keep-alive when NetBox had it on. Everything else, such as tunnels and proxies, is left out, and the closing message names it. A session of FTP with implicit TLS is taken and refused at the connect. A key file in PuTTY's form (`.ppk`) is taken as its path; `ssh` needs a key as OpenSSH writes it.
- Passwords in such a file are scrambled, not encrypted: whoever has the file can read them. ConNAV's engine reads each one and puts it into the encrypted store; it is shown nowhere. This needs the master password: ConNAV asks for it, or imports without the passwords. A password is not taken when it belongs to another user or host than the session names, when a master password of NetBox protects it, or when one is saved for the account already. Only a session you replace gets the new one, when it has the same account and no other session of the list has it.
- An FTP session without TLS in the file (`Ftps` 0) is taken as one without TLS. If a password is saved for its account already, the connect sends that password unencrypted, after the warning ConNAV shows before every such connect. The time limit of the file is taken from 1 to 86400 seconds, as in the form.
- The closing message counts what was taken and what was not, and why. Delete the `.netbox` file when you do not need it any more.
- There is no export: a file of that kind would have your passwords in a form that anybody can read.

#### What ssh asks

`ssh` is started with ConNAV's helper program as its askpass program (`SSH_ASKPASS`, with `SSH_ASKPASS_REQUIRE=force`) and with `NumberOfPasswordPrompts=1`. A connect that needs no question runs as before and never starts the helper.

| `ssh` asks | What ConNAV does |
|---|---|
| The password of the site's user at the site's host | Gives the saved one, once. Without a saved one a dialog asks you; the input is hidden |
| The passphrase of the site's key file | The same, with the saved passphrase of that file |
| Whether to trust the key of a host | Shows the question word for word. No is the default. Only your Yes or No goes back |
| Anything else: a one-time code, a question of the server, a password for another user or host | Shows the question, and what you type goes back. It is never saved and never answered from what is saved |

- Cancel or `Esc` in a question of `ssh` ends that `ssh` at once: no empty answer goes to the server. Where a second `ssh` is involved, see "Known limits".
- A saved password is given once in a connect. When the server does not take it, the connect ends, ConNAV says that the password was not taken and asks you for it once. So a wrong saved password is not tried again and again against an account.
- One `ssh` gets six answers at the most, and no more once the session is open or has failed.
- "Save" in a dialog keeps what you typed, and only after the connect worked with it. It is kept only when it was the last thing `ssh` was given and `ssh` did not ask for it again. When something else was answered after it (a one-time code, the key of a host), ConNAV cannot know which answer let you in and saves nothing; the notes of the session say so. So a password is not saved on a server that also wants a code.
- ConNAV answers the questions of an `ssh` from OpenSSH 8.5 on. An older one cannot hand its questions to a program (before 8.4), or does not mark what a server asks (8.4): a server could then ask in the very words of `ssh` and get the saved password. With an older `ssh`, and when the helper program is not built, ConNAV starts `ssh` as before (`BatchMode`): keys and the agent work, a question ends the connect, and the failure dialog says why.
- The question of `ssh` for a password names the user and the host, and no port. When your `ssh` configuration sends the connect through another host (`ProxyJump`) that has the same user and the same host name on another port, that host asks in the same words, and it gets the password that is saved or typed for the site. Give such a host another name in your `ssh` configuration, or use a key for it.
- The name of a host with colons (an IPv6 address) stands in brackets in the name of its item, `ssh-password:<user>@[<host>]:<port>`.

#### Saved passwords

Saved passwords and passphrases are in one file, `secrets.json` in ConNAV's state folder, for you alone. Each one is encrypted (ChaCha20-Poly1305) with a key that Argon2id makes of your master password (64 MiB, about a second).

- The first "Save" asks for a new master password, typed twice. ConNAV asks for it again when it needs a saved password and the store is locked. The store is locked when ConNAV starts and when it ends.
- The master password is stored nowhere. Without it the saved passwords cannot be read, also not by ConNAV. Forgetting it loses the saved passwords and keeps the sessions.
- "Save password" in the form of a session saves what you typed at once, before the server has seen it. The form never shows a saved password: the field has a row of eight marks, whatever its length. What you type takes its place; without the tick the saved one is deleted. "Connect" without the tick uses what you typed once and keeps it nowhere.
- A saved password belongs to the protocol (SSH or FTP), the user, the host and the port. Sessions that have the same ones share it. When one of these is changed in a session, the saved password does not go to the new address: it is deleted, unless another session has it too, and the form asks for a new one. When the last session with it is removed, it goes as well. A saved passphrase of a key file stays.
- `F2` in the list of sessions: change the master password, lock the saved passwords until the master password is typed again, or delete all of them (the way out when the master password is forgotten; Cancel is the first answer).
- The names of the items (`ssh-password:<user>@<host>`, `ssh-key:<path>`, `ftp-password:<user>@<host>`) stand in the file as they are. The file shows which servers have a saved password, not the passwords.
- No password is in the list of sessions, in an argument list, in the environment of a program, in a log or in a message.
- Two limits. A password you type lives for a moment in a Python string, which cannot be wiped. And while the store is open, a program that runs as you can reach what ConNAV can reach.

On a site the panel, `F3`, `F4`, `F5`, `F6`, `F7`, `F8`, `Ctrl+A`, find, select by mask and quick view work as on the disk, also from one site to another. What a server cannot give:

- No trash. `F8` asks, says that the delete is for good, and Cancel is the first answer. This holds for rows of a temp panel that are on a site too.
- Owner and group are numbers of the server, and a number is typed in `Ctrl+A`. Their names are the server's own: `/etc/passwd` and `/etc/group` are read once over the open connection (SCP asks `getent` and `id` in the shell it has, and writes out the two files where `getent` says nothing). "Names by command" in the form of an SFTP session does the same with one more login, also for accounts that are in no file there; `Esc` or Cancel while it goes on ends that login alone. Without a name the number stands alone, and nobody on this machine is asked. "Your rights" is a reading of the mode bits for the account that is logged in: access lists and file systems mounted read-only are not in it. Entries of a site marked together with entries of another place (in a temp panel) keep their owner and group: a number is another account in each place.
- No folder for the shell of this machine. A command typed there runs on the server (see "Commands and a shell on a site"); as long as nothing ran there, `Ctrl+O` starts the local shell in the home folder and says why.
- No path for another program. Names dragged from a site onto the command line or a shell window are refused with a message. A program of this machine gets a private copy of the file, as for a file in an archive.
- A save keeps owner, group and mode where the server lets it, and asks where not. A file that is gone from the server when it is saved is made again for its owner alone (of the mode, the owner's bits), after a question that says so. An access list of the server is lost. On a server without the `posix-rename@openssh.com` extension a save that replaces a file is not atomic.

What a server shows is not trusted in a copy to this machine: see "Security" for links and modes, and "Known limits" for links on a server.

#### Commands and a shell on a site

When the active panel shows a folder of a site, the command line names it (`box:/srv/data>`), and `Enter` runs the line on the server, in that folder. But for a plain `cd` ConNAV does not read the line and adds nothing to it: your shell on the server (`$SHELL` there) gets it as you typed it. When that shell cannot get into the folder, nothing of the line runs.

- The output is behind the panels, as that of the local shell is; `Ctrl+O` on a panel of the site hides and shows it. After the program has ended, `Enter` or `Esc` leads back and takes the output away. One program at a time: while one runs there, the next line stays in the command line, and a message says so.
- `Shift+F11`, "Remote shell" in the Shell menu, opens your shell on the server in the folder of the panel. It is behind the panels too; in desk mode it has a window of its own, and there can be several.
- A plain `cd` moves the panel, as on the disk, and runs nothing on the server: `cd <folder>`, `cd ..`, `cd -` (the last folder), `cd` and `cd ~` (the folder the server starts in). The folder is one word, with quotes or a backslash as in `sh`, on Windows too. With an option, a `$`, a `*` or a second command the line goes to the server as typed, and its `cd` is over with it. Of the words with a colon only `sftp:`, `scp:` and `ftp:` are for ConNAV there. The keys that put names on the line, the completion of paths and the user menu are for the local shell and do nothing on a site.
- Each command and each shell is an `ssh` of its own: it signs in again, by the entry the site was connected with, and what `ssh` asks is a dialog, as above; its title says whether the command line or the remote shell asks. A saved password is given. When `ssh` ends without a connection after that (its code 255), or asks for it again, the saved one is not given again to a command or a shell of that site: you are asked, until you connect the site anew, or type the saved one yourself and it works. So five lines are not five sign-ins with a wrong password. What you type for these is never saved, because ConNAV does not see whether it worked. A question gets an answer in the first five minutes, and for five minutes after each answer. With an `ssh` older than 8.5, or without the helper program, `ssh` asks in its terminal.
- On Windows these need the OpenSSH of Windows itself. When ConNAV is started from Git Bash, the first `ssh` in `PATH` is the one of Git for Windows, a build for MSYS2. Such a build (Cygwin has one too) reads its arguments by its own rules, and a folder name of the server could become a command there. ConNAV tells such a build by the libraries its file needs and by what it says of its version, and takes `OpenSSH\ssh.exe` of the system folder in its place when that is 8.5 or later, for the connection of the site too. That `ssh` asks the agent of Windows, not one that was started in Git Bash. Without it no command and no shell is started, and a dialog says why. A site is still connected with the other `ssh` then, but not with a key file whose path that `ssh` could read as another one: allowed are ASCII letters, digits, blanks and `\ / : . _ - + = , ( ) # & @`.
- A program that still runs is asked about before its window closes, before the site is disconnected, before ConNAV ends, and when no panel and no tab shows the site any more: you go back, or it is ended. Its terminal on the server goes then; a program there that ignores that goes on, as with any `ssh`.
- After a program has ended, the panels of the site read their folders again.
- The folder of the panel is a text of the server and is quoted for every common login shell (`sh`, `bash`, `dash`, `ksh`, `zsh`, `csh`, `tcsh`, `fish`). A folder with a line break in its name is refused, on Windows also one whose name is no UTF-8, and a folder of a Windows server (`/C:/...`), whose shell reads a line by other rules. A login shell of another kind, and a `csh` whose user has changed `histchars`, are not covered.

#### A server without SFTP

A server that has a shell and `scp`, and no SFTP, can be a site too. Its protocol in the form is SCP. Its folders are `scp:<site>/<path>`; `scp:<site>` and `sftp:<site>` on the command line both go there. ConNAV starts one `ssh ... <host> sh` for the site and works through that shell, with `ls`, `mkdir`, `mv`, `rm`, `chmod`, `touch`, `ln` and `scp` of the server. What is said above of `ssh`, of passwords and of a session that ends holds here as well. What is different:

- One thing at a time. While a file is on its way, a listing of that site waits.
- A copy to the server that you stop in the middle of a file ends the session when more than 8 MiB of the file are missing: `scp` has no other way to stop. The part file (`<start of name>~<16 hex digits>.connav-part`) stays then.
- Nothing is added to a file: a copy that was interrupted begins again.
- A name with a line break is shown without size and date, and nothing can be done with it. The same is true of an entry whose row in the listing can be read in two ways.
- Times are as exact as the `ls` of the server shows them: minutes, or days for old files, where it has neither `--full-time` nor `-T`.
- A new name is given only while it is free, by `ln`. Where the server cannot make a hard link, and for a rename, ConNAV looks first and then renames: a file that comes to that name in between is replaced.
- A server whose start files write something into every shell (a greeting is passed over, an echo or a prompt is not) is refused with a message that shows what came.

#### FTP and FTPS

An FTP server can be a site too. ConNAV connects to it by itself, without `ssh` and without any other program, and only to the host and port of the entry: an address that the server names for the data is not used. Its protocol in the form is FTP. Its folders are `ftp:<site>/<path>`. The words in quotes below are those of the state file `sessions`: `"tls"` is the page FTP of the form, `"passive"` is "Passive mode" on the page Connection.

- `"tls": "explicit"` (also when the word is missing) is TLS before the password is sent. A server that has none, or that does not protect the data, is refused; nothing goes on without it. `"tls": "none"` is plain FTP: a warning before every connect says that the password and all files can be read on the way. TLS from the first byte (port 990) is not supported.
- There is no list of authorities. The first time, ConNAV shows the certificate with its SHA-256 fingerprint, and No is the answer that is ready. The one you accept is kept in the state file `ftp_known` for this host and port. A server that shows another one is refused, with both fingerprints. If the certificate is really new, remove the site from the list and add it again.
- `"passive": false` lets the server connect to you for the data. Without it ConNAV connects.
- The password is saved under `ftp-password:<user>@<host>`, another name than that of an SSH account.
- One thing at a time. While a file is on its way, a listing of that site waits.
- No shell: the command line takes no commands there. A link is shown and not followed. Owners and groups cannot be set, rights only where the server has `SITE CHMOD`, times only where it takes them (`MFMT`, or `MDTM` with a time). Nothing is added to a file.
- A copy is written under another name (`<start of name>~<16 hex digits>.connav-part`), its size is compared, and then it is renamed. FTP cannot rename "only when the name is free". ConNAV looks at the name, and then asks the server whether it would rename what has it (`RNFR`). So a file that the listing hides (a dot file, on some servers) is not replaced without a question. A file that comes to that name in the last moment is replaced, and so is one that the server hides from both. Some servers say yes to `RNFR` for any name: then only the look counts, and a note of the session says so.
- A rename that changes only the case of a name (`Name` to `name`) does not ask the server. On a server where these are two names, it can replace another file `name` that the listing hides.
- When a job does not keep the rights of the source, a new file has those that the server gives it. Two kinds have others, where the server has `SITE CHMOD`: a file that replaces one gets the rights of the old one, and the copy of a file that its group or others may not read is closed to them too (a source on Windows has no such rights). When the server says the rights of the old file in no listing (no `UNIX.mode` in `MLSD`, and nothing in `LIST -a`), ConNAV cannot hand them on. The new file then has the rights of the source if others may not read that one. Else it is for its owner alone (`600`), and the log of the job says so: a page that a web server has to read needs its rights set again. Without `SITE CHMOD` nothing can be done, and the new file has the usual rights.
- When others may not read the new file, ConNAV makes the part file empty, closes it to them (`SITE CHMOD 600`) and then fills it with a second upload to the same name. That works where the server keeps the rights of a file it writes again. Some servers write to a hidden file first or make the file anew: there the content has the usual rights until the upload ends, and only then is the file closed. A server that forbids to overwrite a file refuses the second upload, so such a file cannot be copied to it: an error, and nothing is lost. The same goes for a server that says the size of the new file neither with `SIZE` nor in a listing.
- A server without `SITE CHMOD` gives the part file and the finished file its usual rights: other accounts of the server may be able to read them, also when the source, or the file that is replaced, was closed to them.
- A folder link that the server reports as a folder (`type=dir` in `MLSD`, or a `LIST` that resolves links) cannot be told from a folder: a delete with everything in it goes through the link. This was not tried on a real server.
- The saved password belongs to the user, host and port, whatever `"tls"` says. A site that is changed to `"tls": "none"` gives it unencrypted after the warning.
- With `"passive": false` ConNAV waits for the connection of the server. Connections from other addresses are closed at once, but while they keep coming without a pause the time limit is not checked, and the wait can take longer.
- Without `MLSD` the listing is what the server writes for people to read. A line in no form that ConNAV knows, and a name with a control character, are shown, and nothing can be done with them.

Not tried: a real server and a real `ssh`. The tests use a stand-in and, on Linux, the `sftp-server` of OpenSSH and the shells of the system over local folders.

## Configuration and state files

Everything is under the configuration folder of console_ui: `%APPDATA%\conui` on Windows, `~/.config/conui` elsewhere. `$CONUI_CONFIG` moves it.

- Settings, among them the viewer, the editor and the file associations, are the `connav` block of `config.json`. There are also `sync_links`, `sync_verify` and `duplicates_enter_mounts`, what the forms of the compare and of the duplicates begin with; Options > Preferences sets them. The picture mode of the viewer is in the block of ConVU; the theme and the language are those of console_ui.
- State files are in the folder `connav` beside it, one JSON file each: `panels`, `history`, `commands`, `hotlist`, `temp-0` to `temp-9`, `layouts`, `jobs`, `options`, `colours`, `find`, `usermenu`, `targets`, `views`, `sessions` (the list of sessions; nothing secret is in it; `sites` is the one of an earlier version), `secrets` (the saved passwords, encrypted under your master password) and others. ConNAV creates the folder for you alone and does not use it when it is a link, is not yours or can be written by others.
- A user menu file can also stand in a folder.

## Security

- A place on another machine that nobody typed or picked is not looked up, because on Windows a lookup can send your login to that server. This holds at the start, for the folder history, the hotlist, temp panels, layouts, completion and pasted paths.
- Before a link that leads to a server, a device or a network drive is followed, ConNAV asks, shows the text of the link, and No is the default. A path you type says yes to the links it names, and to none behind them. A yes is for one link with one text and lasts until ConNAV ends.
- A host is the same host only by its exact lower-cased name. A trailing dot, an address or another spelling is another server.
- A junction below a device path is treated as leading away, even when its target is on this machine. A junction on another machine names a disk of that machine and is never followed.
- Asked before anything happens: a delete, an overwrite, a synchronise (its plan is shown, and nothing is copied or deleted before you choose Run), a command made for several files, leaving while jobs work.
- Delete goes to the trash unless you choose otherwise. Where there is no trash, ConNAV asks before it deletes for good. A folder that holds a mount of another machine is left alone and named.
- What a synchronise does with links is chosen in the form of the compare. "Leave them out" (the default): a link is never copied, replaced or deleted. "Go through them": what a link leads to is copied; nothing behind a link is changed or deleted. "Compare and copy as links": a link is compared, made, replaced and deleted as itself, by its text and its kind; it is never followed, and nobody looks where it leads. Before each step the link has to hold what was compared. The plan names each link and its text.
- A mount point inside a compared folder is one row and is never entered.
- "Verify by content" in the form of the compare keeps a SHA-256 of every file. The synchronise then reads a file again before it replaces or deletes it and while it copies it, and leaves it when it holds something else. All files are read twice, so it is slow.
- What an SFTP server or an archive shows is not trusted. A link from there is made on this machine only when its text stays inside the folder that is copied; otherwise it is left out and named. A file or folder arrives with mode 755 at the most and no set-id bit. A folder that a copy makes on a server is for its owner alone until it is filled.
- A save writes a new file beside the old one and renames it. Owner, group, mode and access list are kept, on Windows the read-only, hidden, system and archive bits. Where the rights cannot be kept, ConNAV asks. Other hard links keep the old text. Extended attributes, other streams and compression are those of a new file.
- The editor works on a private copy of the file, in ConNAV's own folder, which nobody else can read.
- A question of `ssh` reaches ConNAV over a channel that only your user can open: a named pipe on Windows, a socket in a folder of mode 0700 elsewhere. Its name is random for each `ssh`, and an answer needs a token of 32 random bytes that only that `ssh` was given.
- A saved password protects against somebody who gets the file. It does not protect against a program that runs as you while the store is open: such a program can reach what ConNAV can reach.
- A password you type lives for a moment in memory that Python cannot wipe. The engine wipes its own copies.
- A shell name is one word for the shell ConNAV types into. What a program does with that word is not covered; see `F1`.
- External viewer and editor commands run without a shell. Batch files are not started.

## Known limits

Copy, move, delete:

- Links are copied as links unless "Follow links" is on (copy only). Pipes, sockets and devices are left out.
- On an SFTP server a link is followed by the server. A loop there is not recognised: a copy ends where the server follows no further, 200 folders deep, or after 1,000,000 entries. Compare and find do not follow links on a server. A link copied from one server folder to another, or into an archive, keeps its text unchecked.
- A copy from Windows that makes a folder on a server costs three more requests for each folder, because its default mode is looked up there. An upload of many small folders is slower.
- A cancelled job leaves complete files. A move leaves each entry on one side.
- A kill during a replace can leave the old file under a part name (Linux) or as `.connav-old` (Windows). A part of a copy is named `.connav-part`. The Commands menu lists what stopped jobs left.
- On Windows a read-only file is deleted without a question.
- On Linux, a copy of a large file was measured at 77 to 89 per cent of the speed of `shutil.copyfile`, and holes of a sparse file are lost.

Archives:

- Read: zip (stored, deflate, zip64), tar, tar.gz, tar.bz2, tar.xz. Made: zip, tar, tar.gz. No 7z, rar, zstd, encrypted or multi-part archives.
- Only a local zip that is no link and not inside another archive can be changed.
- At most 500,000 members; nested archives up to 256 MiB and 4 levels; a total of 1 TiB. ConNAV asks when an archive unpacks to more than 100 times its size and more than 64 MiB.

Compare, duplicates, find:

- At most 500,000 rows in a compare and 8 kept results. The difference view takes files up to 2 MiB. Times differ only beyond 2 seconds by default.
- On a disk whose file system gives files no lasting numbers (FAT, exFAT, some network shares), a file that was exchanged between the compare and the plan for one of the same size and time cannot be told apart, unless the compare verifies by content. The plan says so. An archive there that is exchanged for one of the same size and time is taken for the old one, and it is not noticed when a picked folder itself is exchanged after the compare: its entries are held against their size and time.
- On a volume of Windows that gives its entries no number at all (some network shares), ConNAV cannot tell whether two paths lead to one file. A copy or a move onto an entry that is already there on the same volume is left out with "Source and destination are the same file" in the log, also when the two are different files, and the duplicates search counts the files of that volume as one file: it finds no duplicates among them alone. A file with a free name is written as anywhere else. Folders are refused more than they need to be: one is not copied or moved within that volume ("A folder cannot go into itself"), and when one is copied from it to another volume, the folders inside it are left out ("Links in a circle"). The log of the job names each of them, and nothing that was left out is removed. When an archive is written there, a file that has the name of its part file (`<name>.connav-part`) is not packed, whatever folder it is in.
- One folder can be open in two ways that nothing tells apart: two sessions to one server, or a session to this machine beside its own folder. Before a move gives a file its name or replaces a link, ConNAV looks for the new file, which has a name of its own until then, in the source folder. When it is there, the entry would replace itself: it is left out with "Source and destination are the same file", and it stays. For a folder that goes into one of the same name, and for Append and Resume, a small file (`look~` and 16 digits, ending in `.connav-part`) is made in the destination folder for that look and removed again. Where none can be made, the source folder stays when its files are moved, and nothing is added to a file that is as long as the source. A folder that goes into a folder inside itself by such two ways is not recognised: the job makes folder in folder down to its limit of 200 and ends there with an error. No file is lost, and the folders that were made stay.
- A program that mounts a folder of a server on this machine can answer from a listing it kept, and then it does not show a file that is there. So a move from a folder of this machine to a server never replaces a file that has the size and the time of the source, and never a link with the same text. It is left out with "Source and destination are the same file", the log says why, and the source stays, also when the two are really two: delete the source yourself then. Two times that are whole quarter hours apart, up to a day, count as the same, since a mount can show those of another time zone. A time that is missing or a whole minute does not count, and for Append and Resume the size alone decides. Not noticed are a file that was changed or removed on the server since the mount listed it, a mount that sends what is written to it only later, a mount that shows no true time of a file (the time when it was mounted, or now), two such mounts of one server, a file that a copy with Append adds to itself, and an empty folder that is moved onto itself by such a mount.
- A synchronise can say "Changed while the job worked" of a file on Windows that nobody touched: one that is held open for writing, or that was changed under another of its hard links. It is left as it is, and right at the next compare.
- Links as links: an FTP server has none, and a junction is made on Windows only. Making symbolic links on Windows needs Developer Mode or an administrator. What cannot be made is left out, with the reason in the log. A link cannot go to the trash of Windows: the job asks whether to delete it for good.
- "This place cannot hold such a link" can have another cause on Linux, where the system has one word for both: a folder nobody may change (immutable). Nothing has happened then.
- Windows makes a symbolic link by its path only. When the folder is moved in that moment, the link can be made in another folder; the error names the place, and ConNAV does not remove it.
- A link `a\b` in an archive and a link `a\b` of Windows count as equal, although the first is one name on Linux.
- When a link takes the place of a file or a folder and cannot get the name after that one is deleted, it stays under a name that ends in `.connav-new`. The log names it.
- On a server (SFTP, SCP, FTP) entries have no numbers that tell one from another. Before a synchronise deletes or replaces something there, it looks once more at the kind, the size, the time and the text of a link, and leaves what is not as it was compared. Where the server gave no time at either look, the size alone decides. What another program puts at the name between that look and the change is not noticed. The same holds for the folders above the name: right before a job removes, renames or replaces something on a server or gives attributes to a name there, and before a move reads the file it will remove, ConNAV looks whether each folder on the way to it is still a folder and no link. The way begins below the folder the job was started in, the panel's or the picked one: that one and what is above it may be links and are not looked at, and neither is a folder that was entered through a link. What is exchanged in the moment after the look is not noticed. An FTP server without `MLST` tells folders from links only in listings, so there the look counts for five seconds; one that shows a link as the folder it leads to gives no sign. When the size or the time of a file is not what the listing of its folder said, a move asks before it takes that file. With "Verify by content", a file that is replaced over FTP or SCP is read before the new one is sent, not after, so there the open time is as long as the upload.
- A folder on a server is removed only by the server's own call for one folder (`RMDIR` over SFTP, `RMD` over FTP, `rmdir` over SCP). ConNAV never sends a removal that takes the contents along, and relies on the server to refuse a folder that is not empty.
- An old FTP server (one without `MLST`) lists times by the minute or the day. A synchronise says "Changed while the job worked" of files that are on one side only there, and neither copies nor deletes them. The panels do.
- On Unix an entry has another name for a moment while a synchronise deletes it for good.
- A file that another program writes into a folder at the very moment a synchronise moves that folder to the trash can go to the trash with it, without a line in the log.
- The duplicates search stays out of what is mounted inside the searched folders. A box in its form lets it go into the mounts of this machine; those of another machine stay out in both cases. Shared folders of a virtual machine's host (virtiofs, vboxsf, vmhgfs, prl_fs) and disks that several machines share (GFS2, OCFS2, GPFS) count as another machine; an overlay counts as this one, also when the folder below it is on a network. Windows has no such box: a volume mounted at a folder is a link there, and no link is followed. macOS and the BSDs do not tell what is mounted where: the box is dim there, and other devices stay out.
- Find keeps up to 100,000 results. A pattern with a counted repeat has a limit of its own, for example `\w{83}`; ConNAV names a number that can be used.

What `ssh` asks:

- The rule "OpenSSH 8.5 or later" is about the `ssh` that ConNAV starts. When your `ssh` configuration makes that one start a second `ssh` (`ProxyCommand ssh -W ...`), the second one inherits the way to ask. If it is another program and older than 8.5, a question of the host on the way comes unmarked, and that host could ask in the words of `ssh` and get the saved password.
- A saved password can be a wrong one in one case: the server refused it and then let you in by a method that asks nothing, such as a key of your agent. ConNAV cannot see that and saves it.
- A process that `ssh` started can go on for a moment after that `ssh` has ended. The name of the channel is free by then. What such a process asks in that moment would reach a program that took the name, if there is one.
- When you give up a connect, ConNAV ends `ssh` before it could take the missing answer for an empty password, and with it what that `ssh` started: the second `ssh` for a host on the way (`ProxyJump`, `ProxyCommand ssh -W ...`) too. Three things are not reached on Linux and macOS, and could still send an empty password, which counts as a failed sign-in: a program that went into the background; a program of another user (`ProxyCommand sudo ...`); and what an `ssh` started that has ended by itself, when ConNAV was started with the signal SIGCHLD ignored. On Windows one thing is not reached: a program that a service of the system started for the `ssh` (WMI, the task scheduler).
- On Windows each `ssh` runs in a job object of its own. Where Windows gives none, the connect fails and says so. A program that `ssh` starts cannot start another one outside that job object: Windows refuses it ("access denied").
- When ConNAV itself ends in the first moments of a connect, the `ssh` it has just started can send an empty password in the same way.
- Connection sharing (`ControlMaster auto` with `ControlPersist` in your `ssh` configuration; not on Windows, whose `ssh` has none): the first `ssh` that ConNAV starts for a host can leave a master in the background that outlives the panel, the command and ConNAV. It has inherited the way to ask, and the name of its channel is free by then: what it asks later (`ControlMaster ask`, new keys of the host) could reach a program that took the name. ConNAV does not switch sharing off, because without it every command would want your one-time code or a touch of your key again. Start the master yourself before ConNAV, or set `ControlMaster no` for the host, and it cannot happen.

Shell:

- On Windows and macOS a link that is swapped between ConNAV's look and the shell's `cd` is followed.
- A window in a session counts as idle only when its shell is alone (Windows). A program in `cmd` can forge the mark that says the command ended.
- The viewer can mix old and new text of a file that was rewritten to a greater length or with its time set back.
- An SVG picture is drawn in one helper process that the library `console_ui` starts itself, with a fixed command line that holds nothing of the file; it ends with ConNAV or after 5 minutes without an SVG.

Sizes: 16 folder windows, 8 shell windows and 32 windows in a saved layout; 1000 hotlist entries; 200 folders and 500 commands of history; 100,000 rows in a temp panel; 200 names in one drag; 500 lines or 200,000 characters in one paste.

Not tried: a real network share, DFS, a mapped drive, macOS and BSD, a real SFTP server or `ssh`, a real FTP server, FAT and exFAT, cloud placeholder folders such as OneDrive, a copy over 4 GiB end to end, files dropped from Explorer on a real terminal, a second user.

## Tests

```sh
python3 -m unittest discover -s apps/connav/tests -t apps/connav/tests
```

The engine must be in `apps/connav` first. The tests need no terminal. The engine's own tests run with `cargo test` in `rust/`.

## License

LGPL-3.0-or-later. See [COPYING.LESSER](https://github.com/magamura26/console-ui/blob/main/apps/connav/COPYING.LESSER) and [COPYING](https://github.com/magamura26/console-ui/blob/main/apps/connav/COPYING).
