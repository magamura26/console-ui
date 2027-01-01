# Safety and limits

[Contents](index.md)

What ConNAV asks, what it keeps, and what it cannot do.

## Links and servers

Before ConNAV goes through a link that leads to a server, a device or a network drive, it shows the text of the link and asks. No is the default.

- A path you type says yes to the links it names, and to none behind them.
- A yes is for one link with one text, and lasts until ConNAV ends.
- A place on another machine that you did not type or pick is not looked up. This holds for the start, the [history](places.md#folder-history), the [hotlist](places.md#hotlist), [temp panels](temp.md), [layouts](desk.md#layouts), completion and pasted paths. On Windows a lookup can send your login to that server.
- A junction on another machine is never followed.

## What is asked

- a [delete](files.md#delete); the question before the trash can be switched off
- an overwrite, unless you chose another rule
- a [synchronise](compare.md#synchronise): its plan comes first
- a [command for several files](shell.md#command-for-each-marked-file)
- quitting while [jobs](jobs.md#quitting) work, or while a file has changes

A dialog that opens by itself is not answered by keys you typed before you could see it.

## What a save keeps

A save in the [editor](view.md#saving) writes a new file and gives it the old name.

- Kept: owner, group, mode and access list; on Windows Read-only, Hidden, System and Archive. Where this is not possible, ConNAV asks.
- Not kept: extended attributes, other streams and compression.
- Other hard links to the file keep the old text.

## Limits of copy and delete

- Pipes, sockets and devices are left out of a copy.
- A cancelled job leaves complete files. A move leaves each entry on one side.
- When ConNAV is killed during a replace, the old file can be left under another name. See [Left-over files](jobs.md#left-over-files).
- On Windows a read-only file is deleted without a further question.

## Limits of compare and find

- A compare has at most 500,000 rows.
- On Windows, a file that was exchanged between the compare and the plan for one of the same size and time cannot be told apart.
- When another program writes a file into a folder at the moment a synchronise moves that folder to the trash, the file can go with it. The log does not show it.

## Other limits

- A link that is made in the moment between ConNAV's look and its use can be followed.
- The [viewer](view.md#in-the-viewer) can show old and new text mixed when a file is written while you view it. `F5` reads it again.
- The dialogs of the viewer and the editor are English in every language.
