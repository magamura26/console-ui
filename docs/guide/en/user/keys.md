# Keyboard

Every control in console_ui is reached with the keyboard. One control at a time has focus, and it receives the keys. This page lists the keys that work in every application and the keys each kind of control uses. The exact keys for a control are also shown in its application's hint line when it has one.

## Focus

Tab moves focus to the next control. Shift+Tab moves it to the previous one. The focused control is drawn with the focus border. A mouse click also moves focus.

Focus follows the order of the controls on screen. A tab strip is one stop, and the controls of the active tab page follow it. The body of a collapsed section is not reached until the section is opened.

An arrow key that the focused control does not use also moves focus: Down and Right to the next control, Up and Left to the previous one.

## Keys that work everywhere

| Key | Action |
|---|---|
| Tab, Shift+Tab | Next and previous control |
| Arrow keys | Change the focused control: move a selection, change a value, scroll |
| Enter | Activate: press a button, accept a choice, open a list |
| Space | Toggle or activate, as Enter does on buttons and checkboxes |
| Esc | Close the open menu, popup or dialog, or cancel |
| F10 | Open the menu bar |
| F1 | Show help for the focused control. `?` does the same outside a text field |
| Ctrl+Q, Ctrl+C | Quit |
| Ctrl+Insert | Copy the focused control's text, where the control has text to copy |
| Alt+letter | Activate the control or menu item whose label marks that letter with `&` |

## Text fields

| Key | Action |
|---|---|
| Left, Right | Move the caret |
| Home, End | Go to the start and end of the text |
| Backspace, Delete | Remove the character before and after the caret |
| Ctrl+Left, Ctrl+Right | Move by word |
| Shift + Left, Right, Home, End | Extend a selection. In a multi-line field, Shift+Up and Shift+Down do the same |
| Ctrl+Z | Undo |
| Ctrl+Y | Redo |

Typing replaces a selection. When the application turns on bracketed paste, a paste from the terminal is inserted as one step, so one Ctrl+Z removes it.

A password field shows its characters as dots and does not copy them while they are hidden.

## Lists, tables and views

| Key | Action |
|---|---|
| Up, Down | Move the highlight |
| PgUp, PgDn | Move one page |
| Home, End | First and last item |
| Letters | In a list, a tree or a select control, jump to the next item whose label starts with the letters typed. The typed prefix resets after one second without a key |
| S | Sort by the marked column, or by the first column in a table that selects whole rows. Pressing S again reverses the order |
| V | Change the display format of the sorted column, where that column has several formats. Otherwise V opens a list of the columns that have formats, and choosing one changes its format |
| Left, Right in a data table | Scroll columns. In a table that marks a cell or a column, move the mark |
| Enter | Activate the row |
| Space | Activate the row. In a check table, toggle the row's check and move down |

In a check table, A checks every checkable row that the current filter shows. N clears all checks.

Text views and the Markdown view search with N for the next match and Shift+N for the previous one. The Markdown view moves between links with `]` and `[` and follows the marked link with Enter. A link to a heading in the same document scrolls there.

## Dates

A date can be typed into a date field; Enter reads it. F4, Alt+Down or a click on `▾` opens a calendar. In the calendar, the arrow keys move by day and week, PgUp and PgDn move by month, and Home goes to today. Enter accepts the highlighted day and Esc cancels.

## Escape and slow connections

Esc on its own and the start of an arrow key are the same byte, so the terminal waits a short time before it decides which one it was. The default wait is 30 milliseconds. Over a slow SSH connection, arrow keys can then arrive as stray letters or Esc can be lost. The setting `esc_timeout` in the configuration file, in an application that reads it, raises the wait. On a fast local terminal, a lower value makes Esc feel quicker. See [Configuration and environment](config.md).
