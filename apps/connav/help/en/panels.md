# Panels and navigation

[Contents](index.md)

The active panel has the cursor. Most commands work on it, and the other panel is the destination for copy and move.

## Moving in a panel

| Key | What it does |
|---|---|
| `Up`, `Down`, `PgUp`, `PgDn`, `Home`, `End` | move the cursor |
| `Enter` | open the entry under the cursor |
| `Ctrl+PgUp` | the folder above |
| `Ctrl+\` | the root folder |
| `Alt+Left`, `Alt+Right` | back and forward |
| `Ctrl+R` | read the folder again |
| `Escape` | give up a folder that is still being opened |

Each tab remembers up to 50 steps back. "Go to folder" in the Commands menu takes a typed path. [Places](places.md) has the other ways to get to a folder.

## Opening with Enter

`Enter` opens a folder, and a file whose name says that it is an [archive](archives.md). Any other file opens when a [file association](view.md#file-associations) says how. Without one a message says that nothing here opens it. Use `F3` to view it, `F4` to edit it, or `Shift+Enter` for the program the system has for it.

When the command line has text, `Enter` runs that text and does not open the entry. `Escape` empties the line.

## Quick search

Hold `Alt` and type a letter. The cursor goes to the first name that begins with it. Type on to make the text longer.

- `Backspace` takes a letter away.
- `Up` and `Down` go to the previous and the next match.
- `Escape` ends the search.

## Two panels

| Key | What it does |
|---|---|
| `Tab` | the other panel |
| `Ctrl+U` | swap the panels |
| `Ctrl+F1`, `Ctrl+F2` | show or hide the left and the right panel |

"Same width" in the Window menu gives both panels the same width.

The [info panel](views.md#info-panel), [quick view](view.md#quick-view) and the [folder tree](places.md#folder-tree) take the place of the other panel while they are open.

## Tabs

| Key | What it does |
|---|---|
| `Ctrl+N` | new tab |
| `Ctrl+W` | close the tab |
| `Alt+PgDn`, `Alt+PgUp` | next and previous tab |

Each tab has its own folder and its own [filter](views.md#filter).

## Menu bar and palette

`F9` opens the menu bar. The menus Left and Right are for one panel each. `F11` opens the palette, a list of all commands that you search by typing.

The menu `≡` at the end of the bar has Help, Theme, Language, About and Quit.

## Key bar

The bottom row shows the function keys. It has four layers: plain, Shift, Alt and Ctrl. A click on its first cell, or "Next layer of the key bar" in the Options menu, shows the next layer. A click on a cell runs its command.

The right end of the bar shows how many [jobs](jobs.md) there are, which [sessions](remote.md) are connected and, in [desk mode](desk.md), the target.

## Drag and drop

Drag files with the mouse to a panel, to a folder or to an archive. A menu asks Copy, Move, Link or Cancel, and nothing starts before you choose. Dropped on a [temp panel](temp.md), the files are added to its list. Dropped on the command line, their paths are put there. A shell window gets the paths as if you had typed them, without `Enter`.

A drop on the command line or on a shell window takes at most 200 names.
