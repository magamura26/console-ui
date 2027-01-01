# Controls

This page describes what each control does for the person using it. The keys are summarised in [Keyboard](keys.md), and the mouse in [Mouse](mouse.md). The programmer's view of each control is in [Widgets](../programmer/widgets.md).

## Buttons, checks and switches

| Control | Use |
|---|---|
| Button | Enter, Space or a click presses it. Buttons come in three looks: default, primary and danger. The primary button is the one an application expects you to press |
| Checkbox | Space, Enter or a click toggles it |
| Radio group | Arrow keys choose one of the options |
| Toggle | Space, Enter or a click switches it on or off |
| Badge | Shows a short status word. It takes no input |
| Label | Shows text. It takes no input |

## Text fields

A text field takes typed text and follows the editing keys in [Keyboard](keys.md#text-fields). A password field hides its text, and Ctrl+R shows or hides it. A combo box accepts typed text and also offers a list of choices.

A masked field has a fixed pattern, such as a phone number or a date. Typing fills the pattern and skips over the fixed characters. A paste goes through the same pattern.

A multi-line text area takes Enter as a new line. Its height is set by the application.

A spin box changes a number with the Up and Down keys. A time picker changes hours, minutes and, where shown, seconds.

## Choices

A select control shows the current choice. Enter, Space or Down opens the list of choices. Up and Down move through the list, Enter or Space accepts, and Esc closes the list without a change. While the list is closed, typing letters jumps to a choice.

A check list shows a list with a check for each item. Space toggles the highlighted item.

## Dates

A date field is a text field with a `▾`. Type the date in the form the empty field shows, then press Enter or go on to the next field. A text that is no date turns red and says why. F4, Alt+Down or a click on `▾` opens a calendar, and accepting a day fills the field. The calendar is described in [Keyboard](keys.md#dates).

## Lists and tables

A list shows items and highlights one. Up, Down, PgUp, PgDn, Home and End move the highlight. Typing letters jumps to an item.

A table shows rows in columns. The header can be clicked to sort. Pressing S sorts by the marked column, or by the first column when the table selects whole rows, and a second press reverses the order. The V key changes how a column displays its values, where the column offers more than one display.

A data table can be wider or longer than its box. Left and Right scroll the columns, and PgUp and PgDn scroll the rows. A table can select a whole row or a single cell, as the application sets it.

A check table adds a check mark to each row. Space checks or unchecks the highlighted row and moves down, A checks every row that can be checked in the current filter, and N clears all checks.

A table can be filtered. The application decides how the filter is entered; the table then shows only the matching rows.

A tree shows nested items. Right expands the highlighted node, Left collapses it, and Enter activates the item. A property grid shows named values. Enter starts editing a text or number value, and toggles a flag or steps to the next choice. Esc cancels the edit, and while a number is edited, Up and Down change it.

## Sliders, bars and charts

A slider changes its value with the Left and Right arrow keys, Home and End go to the ends, and a drag changes it with the mouse. A progress bar and a gauge only show a value. A sparkline, bar chart and line chart show data. They take no input.

## Views

A text view shows text with a scrollbar. It can search the text with N and Shift+N. A Markdown view shows formatted text. Its links are followed with Enter; see [Keyboard](keys.md#lists-tables-and-views).

A hex view shows bytes in hexadecimal with their text. It scrolls like a list.

## Containers

A tab strip shows one page of controls at a time. While the strip has focus, Left and Right choose a tab, and a click on a tab does the same. Tab moves from the strip into the controls of the page.

A collapsible section has a header. Enter or Space opens or folds the section. Right opens it and Left folds it.

A split pane has two areas with a divider. Drag the divider to resize the two areas.

A scrolling container shows a larger area through a window. The wheel and the scrollbar move the window. When focus moves to a control outside the window, the window scrolls to show it.

An image shows a picture. Pictures are drawn with block characters, or at full resolution when the terminal supports it. See [Display and terminal](display.md).
