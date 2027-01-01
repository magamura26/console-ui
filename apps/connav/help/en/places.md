# Places

[Contents](index.md)

These lists take you to a folder without walking there.

## Locations

`Alt+F1` opens the list of locations for the left panel, `Alt+F2` for the right one. It has:

- the drives, with their free space
- your [bookmarks](#bookmarks)
- the first 30 entries of the [hotlist](#hotlist)
- the [temp panels](temp.md) that hold something
- the [sessions](remote.md), and "Disconnect" for each one that is connected

In [desk mode](desk.md) both keys open the list for the folder window in front.

## Hotlist

`Ctrl+D` opens your list of folders. It holds up to 1000 entries.

| Key | What it does |
|---|---|
| `Enter` | go to the folder |
| `Insert` | add the folder of the panel |
| `F4` | change the name or the folder |
| `Delete` | remove the entry |
| `b` | make the entry a bookmark |
| `0` to `9` | go to the bookmark with that digit |

"Add to hotlist" in the Commands menu adds the folder of the panel at once.

## Bookmarks

A bookmark is a hotlist entry with a digit. Set it with `b` in the hotlist. `Ctrl+6`, `Ctrl+7`, `Ctrl+8`, `Ctrl+9` and `Ctrl+0` go to those five from a panel. The bookmarks 1 to 5 have no key in the panels, because `Ctrl+1` to `Ctrl+5` choose the [view](views.md#views). Reach them with a digit in the hotlist, or in the list of locations.

## Folder history

`Alt+F12` lists the last 200 folders. `Enter` goes there, `Delete` removes an entry.

## Folder tree

`Ctrl+T` shows the folder tree in the place of the other panel. The panel follows the cursor of the tree after a short rest.

| Key | What it does |
|---|---|
| `Enter` | go to the folder |
| `Ctrl+R` | read this folder again |
| `Escape` | close the tree |

A folder on a server is not opened by itself: `Enter` asks first.

## Find a folder

`Alt+F10` finds a folder by a part of its name or by a [mask](selection.md#masks). Choose whether to look below this folder or below the root. `Enter` goes to the folder. The list holds up to 5000 folders, and links are not entered.

To find files, see [Find files](find.md).

## Links that lead away

A link or a folder that leads to a server, a device or a network drive is not opened by itself. ConNAV shows the text of the link and asks; No is the default. [Safety](safety.md#links-and-servers) has the details.
