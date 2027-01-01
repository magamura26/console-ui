# Desk mode

[Contents](index.md)

`Alt+F9` turns the panels into windows on a desk, and back. You can then have more than two folders open, beside shells and files.

## The target

`F5`, `F6` and similar commands go from the window in front to the target. The target has `»` before its title. It is the folder window that was in front before, or one that you chose:

- `Shift+F9` chooses the next folder window.
- `Insert` in the list of windows chooses the one under the cursor.

`Tab` goes to the target.

## The list of windows

`F12` lists all windows. It also works while the two panels are shown.

| Key | What it does |
|---|---|
| any letter | search |
| `Enter` | show the window |
| `Insert` | make it the target |
| `Delete` | close it |

The last folder window stays.

## The Window menu

In desk mode the Window menu has: new folder window, new shell window, jobs window, next target, tile, cascade, maximise, minimise, next window and close.

"Move and size with the keys": the arrow keys move the window, `Shift` with an arrow key changes its size, `Enter` ends it, `Escape` puts the window back.

Except on Windows there is also a window with a conmux session. It needs the program `conmux`.

## Shell windows

"New shell window" opens a [shell](shell.md) in the folder of the active panel, also without desk mode. All keys go to the program in it, except `F12`. When the program has ended, `Enter` or `Escape` closes the window.

While something you started runs in a shell window, ConNAV asks before it closes the window. On Windows the shell also holds the folder it is in.

## Layouts

"Save the layout" in the Window menu keeps the windows under a name. "Layouts" lists them: `Enter` opens one, `Delete` removes it. "Layouts" is there without desk mode too.

A layout holds up to 32 windows, among them 16 folder windows and 8 shell windows. When it opens again:

- a shell starts in its folder, without a command
- a folder on a [server](remote.md) is only named, not connected
- a remote shell and a file that is gone are left out

`connav --desk` starts on the desk, and `connav --layout NAME` with a layout. See [Start options](settings.md#start-options).
