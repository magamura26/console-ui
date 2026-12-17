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
| File dialog | Browse folders and pick a file. Enter on a folder opens it, Enter on a file picks it. In save mode, a new file name can be typed. It can be resized |
| Command palette | A list of commands that narrows as you type. Up, Down, PgUp and PgDn move, Enter runs the highlighted command, Esc closes it. It can be resized |
| Help popup | A box of help text. Any key closes it, except the scroll keys when the text is longer than the box |

Every dialog can be moved by dragging its title bar. Its position is kept until it closes.

## Messages

A toast is a short message that appears on the screen for a few seconds. An error toast also rings the terminal bell, unless the bell is turned off. See [Display and terminal](display.md).
