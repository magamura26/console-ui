# View and edit

[Contents](index.md)

`F3` shows the file under the cursor, `F4` edits it. ConNAV has its own viewer and editor. You can set [other programs](#viewer-and-editor-settings) for both.

## Open a file

| Key | What it does |
|---|---|
| `F3` | view; on a folder, [count its size](attributes.md#size-of-folders) |
| `F4` | edit |
| `Alt+F3` | view with the other viewer |
| `Alt+F4` | edit with the other editor |
| `Shift+Enter` | open with the program the system has for it |
| `Shift+F4` | edit a new file |
| `Alt+F11` | list the files you viewed and edited |

"The other one" is the external program when you use ConNAV's own, and ConNAV's own when you use an external one.

In the list of `Alt+F11`, `Enter` opens the file again and `Delete` removes the entry.

On Windows `Shift+Enter` does not open a name without an ending, because Windows could start another file in its place.

## In the viewer

| Key | What it does |
|---|---|
| `F2` or `w` | wrap long lines |
| `F4` or `F6` | edit |
| `F5` | read the file again |
| `F8` | next encoding |
| `Shift+F4` or `h` | hex view |
| `f` | follow the end of a file that grows |
| `p` | next picture mode |
| `Ctrl+C` | copy the selected text |
| `Escape`, `F3` or `F10` | close |

The View menu also has the source and the preview of a Markdown file, the language for the colours, line numbers and spaces.

When the file changes on the disk while you view it, a message says so. `F5` shows the new one.

## Find in a file

| Key | What it does |
|---|---|
| `F7`, `/` or `Ctrl+F` | find |
| `Shift+F7` or `n` | next match |
| `Alt+F7` or `N` | previous match |
| `Alt+F8` or `g` | go to a line |
| `Ctrl+B` | set or remove a bookmark |

In the editor single letters are typed, so use the function keys there. "Match case", "Bookmarks" and "Outline" are in the Search menu.

## Edit a file

| Key | What it does |
|---|---|
| `F2` or `Ctrl+S` | save |
| `Ctrl+Shift+S` | save under another name |
| `Ctrl+H` | replace |
| `Ctrl+Z`, `Ctrl+Y` | undo, redo |
| `Ctrl+X`, `Ctrl+C`, `Ctrl+V` | cut, copy, paste |
| `Ctrl+A` | select all |

The title has a `*` while there are changes that are not saved. ConNAV asks before it closes such a file.

The editor works in a private copy that nobody else can read. `F2` puts the text back in the place of the file. The copy goes when you close the file. After a crash it is in the list of [left-over files](jobs.md#left-over-files).

A file that is no text is only shown.

## Saving

A save writes a new file and gives it the old name, so the file is always the old one or the new one. ConNAV asks when:

- the file was changed by another program since you opened it: Reload, Save as, Overwrite or Cancel
- the file is gone, or its name is now a link
- the new file cannot have the rights of the old one

What a save keeps is in [Safety](safety.md#what-a-save-keeps).

## Quick view

`Ctrl+Q` shows the file under the cursor in the other panel, and follows the cursor. For a folder it counts what is in it. It does not follow links; it shows where they lead. `Ctrl+Q` again closes it.

## Viewer and editor settings

"Viewer and editor" in the Options menu chooses ConNAV's own or another program, for each of the two.

- A command can hold `{file}` for the file and `{line}` for the line in view. Without `{file}` the file is put at the end.
- Put a path with blanks in quotes. `F4` in the field picks the program.
- No shell reads the command. Batch files are not started.
- "opens its own window" is for programs with a window. Any other program gets the terminal, and ConNAV waits until it ends.

A file in an [archive](archives.md) or on a [server](remote.md) is given to a program as a private copy. When the program changed it, ConNAV asks before it puts the copy back.

## File associations

"File associations" in the Options menu say what `Enter`, `F3` and `F4` do for a [mask](selection.md#masks). The first entry that fits counts.

| Value | What it means |
|---|---|
| a command | start this program |
| `<system>` | what the system has for the file |
| `<builtin>` | ConNAV's own viewer or editor |
| empty | what is usual |

In the list, `Enter` changes an entry, `Insert` adds one, `Delete` removes it and `u` moves it up.
