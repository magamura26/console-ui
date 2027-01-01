# Copy, move and delete

[Contents](index.md)

These commands work on the [marked entries](selection.md), or on the one under the cursor. The work runs as a [job](jobs.md), so you can go on meanwhile.

## Copy and move

`F5` copies, `F6` moves or renames. The form has:

| Field | What it does |
|---|---|
| To | the destination; at first the folder of the other panel. `F4` picks a folder |
| Earlier… | the destinations you used before |
| If it is there | [the rule for a name that is taken](#when-the-name-is-taken) |
| Only files | a [mask](selection.md#masks) for the files; folders are taken whole |
| Keep the times | the copy gets the times of the original |
| Follow links | copy only: copy what a link leads to, not the link |

For one entry, a destination that is not there is its new name. For several entries, ConNAV asks whether to make the folder.

When the other panel is a [temp panel](temp.md), `F5` puts the entries on its list and copies nothing.

## One entry, a new name

`Shift+F5` copies and `Shift+F6` renames the entry under the cursor in its own folder. Both take only that one entry, also when others are marked. For many names at once, see [Rename many files](rename.md).

## When the name is taken

The rule in the form is one of: ask, overwrite, overwrite an older one, leave it out, take a free name.

With "ask" the job stops at each such entry and shows both files. Choose Overwrite, Skip, Rename, Append, Resume or Only newer. Skip is the default. "For all" uses the answer for the rest of the job.

"Ask before an overwrite" in [Confirmations](settings.md#confirmations) sets which rule the form begins with.

## Delete

| Key | What it does |
|---|---|
| `F8` | put into [the trash](#the-trash) |
| `Shift+Delete` | delete for good |

Folders go with everything in them. `Shift+Delete` always asks, and Cancel is the default.

A folder that holds a mount of another machine is left alone. After the job, ConNAV names the mounts and asks.

## The trash

`F8` asks before it puts anything into the trash. You can switch this question off in [Confirmations](settings.md#confirmations).

Some places have no trash. In an [archive](archives.md) and on a [server](remote.md) `F8` deletes for good; the question says so, and Cancel is the default. Where ConNAV does not know whether there is a trash, the job asks again before it deletes for good.

In a [temp panel](temp.md) `F8` first asks whether you mean the rows of the list or the entries themselves.

## New folder and new file

`F7` makes a folder. The name can hold several folders below each other, or a path to another place. `Shift+F4` asks for a name and opens a new file in the [editor](view.md#edit-a-file).

## Links

`Alt+F6` makes a link to the entries. The form offers a symbolic link and a hard link, on Windows also a junction.

A copy takes links as links unless "Follow links" is on. Pipes, sockets and devices are left out of a copy.
