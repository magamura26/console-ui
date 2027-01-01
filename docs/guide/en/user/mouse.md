# Mouse

The mouse works in every console_ui application on Unix terminals and Windows consoles. Controls take the same clicks everywhere, so this page describes the common behaviour once.

## Clicks

- A click on a control moves focus to it and performs its action. A button is pressed, a checkbox toggles, a list selects the row under the pointer.
- A double-click activates the control, as Enter does. The two clicks must come within 0.4 seconds and on the same control.
- Clicking outside an open menu or drop-down list closes it. A dialog stays open: a click outside it does nothing. A click outside a calendar closes it without a date. The help popup is the exception: a click closes it, except a press on its title bar, which starts a drag. A wheel event also closes it.
- A click on a menu bar entry opens its menu. A click on a menu item selects it.

## Right-click

Some controls open a context menu on a right-click. The menu lists the actions that apply to the control under the pointer. A right-click on a control without a menu acts as a click.

## Scrolling and scrollbars

- The mouse wheel scrolls lists, tables, text views, the Markdown view and scrollable containers. In a scrollable container, each notch of the wheel moves three rows.
- Lists, tables, trees, property grids, hex views and scrollable containers have a scrollbar on their right edge with `▲` and `▼` arrows. A click on an arrow moves one row. A click in the trough moves one page. The thumb can be dragged.
- A click on a scrollbar does not select a row. If the highlighted row would scroll out of view, the highlight moves with the view.

## Dragging

| Drag | Effect |
|---|---|
| A slider | Moves the value |
| A scrollbar thumb | Scrolls |
| The divider of a split pane | Resizes the two panes |
| A table's column header edge | Resizes the column |
| Across a text field | Selects text |
| A dialog's title bar | Moves the dialog |
| A dialog's bottom-right corner | Resizes the choose, file and command palette dialogs |

A dialog keeps the position you dragged it to until it closes. It stays on the screen.

## Text selection

Mouse tracking takes over the mouse from the terminal, so the terminal's own drag-to-select does not work in a console_ui window. Select text in a text field with a drag, and copy it with Ctrl+Insert. Some terminals allow their own selection with a modifier key, such as Shift; check the terminal's documentation.

## Hover

Pointer movement without a button held is not reported by default. An application can turn it on. Without hover, the pointer has no effect until a button is pressed.
