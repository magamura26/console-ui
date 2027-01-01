# Command line and shell

[Contents](index.md)

What you type in a panel goes to the command line below it. `Enter` runs it in the folder of the active panel.

## The command line

The shell is `cmd` on Windows. Elsewhere it is `bash`: `$SHELL` when that is `bash` or `sh`, else `/bin/sh`. A `sh` that is not `bash` gets no commands from ConNAV.

Some lines are for ConNAV and not for the shell:

| Line | What it does |
|---|---|
| `cd folder`, `cd ..` | the panel goes there |
| `cd -` | the panel goes back |
| `cd ~` | the panel goes to your home folder; except on Windows `cd` alone does the same |
| `d:` | on Windows, the panel goes to that drive |
| `tmp:1` | open a [temp panel](temp.md) |
| `sftp:<name>` | open the [session](remote.md) with this name; `sftp:` alone opens the list |
| `zip:file`, `tar:file` | open an [archive](archives.md) |
| `view:file`, `edit:file` | [view or edit](view.md) a file |

Where the shell cannot work, the line says why: in an archive, on an FTP server, or on Windows in a folder with a network path. On an SFTP or SCP site the line [runs on the server](remote.md#commands-on-a-site).

## Keys of the command line

| Key | What it does |
|---|---|
| `Alt+F8` | list of earlier commands; `Enter` puts one on the line |
| `Ctrl+E`, `Ctrl+X` | earlier and later command |
| `Ctrl+K` | complete the word or the command |
| `Ctrl+Enter` or `Ctrl+P` | insert the name under the cursor |
| `Ctrl+F` | insert its full path |
| `Ctrl+[`, `Ctrl+]` | insert this folder, the other folder |
| `Ctrl+Z`, `Ctrl+Y` | undo, redo |
| `Escape` | empty the line |

The history keeps 500 commands. A command with a blank in front stays out of it.

While the line has text, `Left`, `Right`, `Home`, `End`, `Backspace` and `Delete` edit it and do not move in the panel.

## The shell behind the panels

`Ctrl+O` hides the panels and shows the shell with the output of your commands. `Ctrl+O` again brings the panels back. All other keys go to the shell. "End the shell" and "Start the shell again" are in the Shell menu while the shell is shown.

`Shift+PgUp` and `Shift+PgDn` scroll the output.

## When ConNAV asks

ConNAV types a command only when the shell is ready. When it cannot tell, for example because a program may still wait for input, it asks first. While a program runs in the shell, a message says so and the command stays on the line.

## User menu

`F2` opens a menu of your own commands. `Enter` or the letter of an entry runs it. `F4` opens the menu in the editor; the first time ConNAV makes one with a sample.

```
{"version": 1,
 "items": [{"title": "Pack the marked files", "hotkey": "p",
            "command": "tar -czf ../backup.tgz !&"}]}
```

A folder can have a menu too, in the file `connav-menu.json`. Its entries come after yours. Its commands are shown in full before they run.

## Command for each marked file

`Ctrl+G` runs one command for each [marked file](selection.md), one after the other. The command must hold `!.!`. With more than one file ConNAV shows the whole line first. "Show a command for several files…" in [Confirmations](settings.md#confirmations) switches that off, for the menus of folders too.

## Names in a command

These work in the user menu and with `Ctrl+G`:

| Text | What it stands for |
|---|---|
| `!.!` | the name under the cursor |
| `!&` | the marked names |
| `!/` | the folder of the panel |
| `!#/` | the folder of the other panel |
| `!!` | a `!` |

For a folder and a name together write `!//!.!`, for `cmd` `!/\!.!`.

Each name is one word for the shell, whatever is in it. A name is refused inside quotes, and after a command that reads its words as a command again, such as `eval`, `ssh` or `cmd /c`. For a script, give the name as an argument:

```
sh -c 'prog "$1"' _ !.!
```

What a program does with the name is not covered. In a batch file write `%1` or `"%~1"`; with `"%1"` a part of a name can run as a command.
