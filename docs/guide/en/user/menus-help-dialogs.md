# Menus, help and dialogs

## Menu bar

F10 opens the menu bar. An application whose chrome draws no menu row (`chrome="none"`) still opens it: the bar is drawn over the top row while a menu is open and the row goes back to the page afterwards. Arrow keys move between menus and items, Enter runs the highlighted item, and Esc closes the menu. A click opens a menu, and a click on an item runs it. Alt+letter opens the menu or runs the item whose label marks that letter with `&`.

## System menu

The `≡` at the right end of the menu bar holds the items every console_ui application gets:

| Item | Does |
|---|---|
| Help | Shows help for the focused control, as F1 does |
| Theme… | Opens the theme picker. See [Themes and language](themes-language.md) |
| Language… | Opens the language list. Choosing a language repaints the screen in it |
| About | Shows the program's name and version, or the console_ui version, beside its logo when the screen has room |
| Quit | Quits the application |

## Theme picker

Moving the highlight in the picker previews that theme at once. Enter, Space or a click on a theme keeps it. Esc puts the previous theme back.

## Help

F1 shows help. `?` does the same outside a text field. Help is taken from the first of these that the focused control provides:

1. the control's own help text
2. the control's tooltip
3. the help text of the current page
4. the help text of the application
5. a generated list of the keys

Help text can be a string, a list of lines, or a value the application computes. The help is shown in a popup. A popup of help text is closed by any key. If the text is longer than the popup, Up, Down, PgUp, PgDn, Home and End scroll it, and any other key closes it.

## Dialogs

Dialogs open in the centre of the screen. A dialog takes all keys until it closes.

| Dialog | Use |
|---|---|
| Input box | Type a value. Enter accepts, Esc cancels. Some input boxes hide the text |
| Confirm | A question with Yes and No. Y and N choose, and so does the first letter of a button |
| Message box | Shows lines of text and one or more buttons. It returns the button pressed |
| Choose | A list of items. Enter picks the highlighted one. It can be resized |
| File dialog | Browse folders and pick a file or a folder. Enter on a folder opens it, Enter on a file picks it; in the folder picker Enter picks the folder. In save mode a new name can be typed, and the dialog warns before an existing file is picked. It can be resized. See [File dialog](#file-dialog) |
| Command palette | A list of commands that narrows as you type. Up, Down, PgUp and PgDn move, Enter runs the highlighted command, Esc closes it. It can be resized |
| Form | Several fields and a row of buttons. Tab moves on, Enter accepts, Esc cancels. `▾` marks a field with a list: Enter, Space, F4 or a click opens it. A form with tabs changes the page with Ctrl+PgUp, Ctrl+PgDn or a click on a tab; a dim tab or field cannot be used now |
| Help popup | A box of help text. Any key closes it, except the scroll keys when the text is longer than the box |

Every dialog can be moved by dragging its title bar. Its position is kept until it closes.

## File dialog

The top row shows where you are; click a part of the path to go there. The open and save dialogs have places on the left (home folders, pinned and recent folders, drives) when they are wide enough. A path can also be typed: the rest of a matching name shows as dim text, which Tab or Right takes.

| Key | Effect |
|---|---|
| Letters | Find an entry by the start of its name |
| Left, Backspace | Go to the parent folder. In the folder picker Left collapses the folder or goes to the parent row, and Backspace goes to the parent row |
| Alt+Left, Alt+Right, Alt+Up | Back, forward, up (open and save) |
| Ctrl+D | Pin or unpin the folder shown, not the one under the cursor (open and save) |
| Right click on a folder | A menu to pin or unpin that folder (open and save) |
| Alt+. | Show or hide hidden files |
| Ctrl+R | Read the folder again |
| F7 | New folder (save and folder picker) |
| F4 or `…` | On a path field of a form or page: open the file dialog |

## Messages

A toast is a short message that appears on the screen for a few seconds. An error toast also rings the terminal bell, unless the bell is turned off. See [Display and terminal](display.md).
