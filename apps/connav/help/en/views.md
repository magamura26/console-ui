# Views, order and filter

[Contents](index.md)

The menus Left and Right have these commands for one panel each. The keys work on the active panel.

## Views

| Key | View | What it shows |
|---|---|---|
| `Ctrl+1` | Brief | names in three columns |
| `Ctrl+2` | Medium | names in two columns |
| `Ctrl+3` | Full | name, size, date and time |
| `Ctrl+4` | Wide | name, size and date |
| `Ctrl+5` | Detailed | also mode, creation, access, owner, group and links, as far as they fit |

## Order

| Key | Order |
|---|---|
| `Ctrl+F3` | by name |
| `Ctrl+F4` | by extension |
| `Ctrl+F5` | by time of writing |
| `Ctrl+F6` | by size |
| `Ctrl+F7` | unsorted |
| `Ctrl+F8` | by time of creation |
| `Ctrl+F9` | by time of access |
| `Ctrl+F10` | reverse the order |
| `Ctrl+F11` | folders first, on or off |
| `Ctrl+F12` | a menu with all of these |

The same order a second time reverses it. Times and sizes begin with the newest and the largest.

## Units of sizes

`Shift+F8`, or a right click on the title "Size" of a panel, changes how ConNAV writes sizes. Each press goes to the next form:

- KiB, MiB, GiB: counted by 1024; ConNAV begins with this
- KB, MB, GB: counted by 1000
- all digits
- all digits where they fit, else KiB, MiB, GiB

The choice holds for all panels and lists, and for the next run. A number that is too wide for its column is written in the short form.

## Hidden files

`Ctrl+H` shows or hides hidden files. They are shown at first.

## Filter

`Ctrl+I` shows only the files that fit. The filter belongs to the tab. Folders are always shown.

| Field | What you can write |
|---|---|
| Mask | see [Masks](selection.md#masks) |
| Size from, to | `100`, `20k`, `1.5M`, `2G` |
| Written from, to | a date `2026-01-31`, with a time `2026-01-31 12:00`, or an age: `3h`, `7d` |

You can also ask for attributes, such as hidden, link and read-only. Empty the form to see all files again.

## Colour groups

"Colour groups" in the Options menu gives files a colour by mask. The first group that fits counts. Folders keep their own colour. There are up to 50 groups.

| Key | What it does |
|---|---|
| `Enter` | change the group |
| `Insert` | new group |
| `Delete` | remove it |
| `u` | move it up |

## Info panel

`Ctrl+L` shows facts about the active panel in the place of the other one: the folder, the drive with its total and free space, the number and size of the files, and what is selected.

The size of a folder is counted with `F3` on it; see [Size of folders](attributes.md#size-of-folders).
