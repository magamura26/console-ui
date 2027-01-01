# Dialogs and overlays

An overlay is drawn on top of the page. console_ui has two kinds. A modal overlay (popup list, calendar, message box, the dialogs in `console_ui/dialogs.py`, the menu bar) takes all input until it closes, and the call that opened it returns the answer. A toast and the status-bar flash are not modal: the call returns at once. How the person using the application operates each dialog is in [Menus, help and dialogs](../user/menus-help-dialogs.md).

## How a modal overlay runs

Every modal overlay runs its own event loop inside the call that opened it. The call blocks until the overlay closes, then returns a value.

The modal loop does what the main loop does:

- It reads input, runs `post()`ed work and fires `on_tick()` on every pass.
- It follows terminal resizes. The screen buffer is resized at once; `App.on_resize` is held back while the overlay is up and runs once it has closed.
- It paints through the same frame-rate cap.

Events left unread when the overlay closes stay queued for the main loop, so nothing typed after the closing key is lost. Type-ahead that arrived in the same batch as the key that opened the overlay goes to the overlay.

When stdin reaches end of file, an open modal returns `None`.

The app-level captures `App.key_capture` and `App.mouse_capture` run in the main loop only. Set `app.capture_modals = True` to have them see a modal's events too, for app-wide hotkeys.

A modal opened from inside another one leaves the outer one painting. The outer overlay is restored when the inner one closes.

### Your own modal

`App.modal(handle, draw)` is the public entry point every built-in popup uses.

```python
from console_ui import App

def draw(scr):
    scr.box(10, 5, 20, 3, "accent", "winBg2", "single")

def handle(ev):
    return None if ev == "ESCAPE" else App._CONTINUE

app.modal(handle, draw)
```

- `draw(scr)` paints the overlay on every frame. Compute the geometry from `scr` each time: the terminal can be resized while the overlay is up.
- `handle(ev)` receives one event at a time: a key name, or a mouse tuple. Resize events never reach it.
- `handle` returns `App._CONTINUE` to keep the loop running. Any other value, `None` included, ends it, and `modal` returns that value.
- `draw=None` runs the loop without claiming the overlay layer.

## App overlay methods

| Method | Returns |
|---|---|
| `popup_list(x, y, w, items, sel=0)` | The chosen index, or `None` when cancelled |
| `popup_calendar(x, y, date)` | The chosen `datetime.date`, or `None` when cancelled |
| `message_box(kind, title, lines, buttons=None)` | The label of the chosen button |
| `input_box(title, prompt, value="", masked=False)` | The typed string, or `None` when cancelled. `""` is a valid answer |
| `confirm(title, text, yes=None, no=None)` | True for yes; False for no, Esc or a close |
| `choose(title, items, sel=0, on_highlight=None)` | The chosen index, or `None` |
| `file_dialog(title, start=".", mode="open", filters=None, *, name="", ask_overwrite=False, links=True)` | The chosen path, or `None` |
| `command_palette(commands, title=None)` | `None`. It runs the chosen command instead |
| `help_popup(lines, title=None)` | `None` |
| `show_tooltip(w=None)` | True when the widget had a tooltip to show |

### popup_list

A dropdown list anchored at `(x, y)`. `w=None` sizes the box to the widest item, at least 14 columns. An explicit `w` is kept as long as the box fits on screen. A box that would run off the right or bottom edge is shrunk and moved back into view. At most eight rows show; the list scrolls.

Up and Down move the highlight, and the wheel moves it too. Enter or Space returns the highlighted index. A click on an item returns its index. Esc, Ctrl+Q, Ctrl+C or a click outside the box returns `None`.

`Select` uses `popup_list` for its dropdown.

### popup_calendar

A month calendar anchored at `(x, y)`, moved into view when it would run off the screen. `date=None` starts on today.

| Key | Effect |
|---|---|
| Left / Right | One day back / forward |
| Up / Down | One week back / forward |
| PgUp / PgDn | One month back / forward, the day clamped to the month's length |
| Home | Today |
| Enter | Returns the highlighted date |
| Esc, Ctrl+Q, Ctrl+C | Returns `None` |

A click on a day returns that date. A click on the `◂` or `▸` beside the month shows the month before or after. A click outside the box returns `None`. [`DatePicker`](widgets.md#datepicker) uses `popup_calendar`.

### message_box

`kind` is `"info"`, `"success"`, `"warning"` or `"danger"`. It picks the icon and the theme part `dialog.<kind>` that colours the box ([One part for each kind of message](themes-i18n.md#one-part-for-each-kind-of-message)). Any other value is shown as `"info"`. `buttons` is a sequence of labels; the default is one OK button, read from the string table (`dialog.ok`).

The highlight starts on the last button. Esc returns the label of the first button.

## Dialog functions

`App.input_box`, `confirm`, `choose`, `file_dialog`, `command_palette` and `help_popup` are two-line wrappers over the functions of the same name in `console_ui/dialogs.py`. `buttons_box` and `form_dialog` have no wrapper. Each function takes the app as its first argument:

| Function | Signature |
|---|---|
| `input_box` | `input_box(app, title, prompt, value="", masked=False)` |
| `buttons_box` | `buttons_box(app, title, lines, buttons, default=None, icon=None, role=None, hotkeys=None, escape=None, pad=8, min_w=28, fill=True, *, logo=None)` |
| `confirm` | `confirm(app, title, text, yes=None, no=None)` |
| `choose` | `choose(app, title, items, sel=0, on_highlight=None)` |
| `file_dialog` | `file_dialog(app, title, start=".", mode="open", filters=None, *, name="", ask_overwrite=False, links=True)` |
| `command_palette` | `command_palette(app, commands, title=None)` |
| `form_dialog` | `form_dialog(app, title, fields=(), *, pages=None, buttons=None, validate=None, on_change=None)` |
| `help_popup` | `help_popup(app, lines, title=None)` |

Every dialog in `dialogs.py` opens centred, with a shadow and the title on the top border.

### buttons_box

`buttons_box` is the message-box template that `message_box` and `confirm` share: shadowed frame, title on the top border, an optional icon in the left margin, the lines beside it, and a centred button row.

| Argument | Meaning |
|---|---|
| `lines` | A string or a list of strings |
| `buttons` | The button labels |
| `default` | Index of the button highlighted first. `None` means the last button |
| `icon` | A character drawn in the left margin, or `None`. `dialogs.ICONS` maps `"info"`, `"success"`, `"warning"` and `"danger"` to one |
| `role` | The kind of message: `"info"`, `"success"`, `"warning"` or `"danger"` paints the box with the theme part `dialog.<role>`. `None`, no kind, is the plain part `dialog`. Any other theme role is `dialog` too, with the icon in that role |
| `hotkeys` | `{char: index}`. A single printable key in it answers at once |
| `escape` | The value returned on Esc, Ctrl+Q or Ctrl+C |
| `pad`, `min_w` | The width rule: the largest of title width + 8, longest line + `pad`, and `min_w` |
| `fill` | False skips the clear of the interior |
| `logo` | Keyword only. A product logo (`logo.names()`) drawn left of the lines in place of the icon, see [The About box](#the-about-box). `None`, the default, draws none |

It returns the index of the chosen button, or `escape` when dismissed. Left, Right, Up, Down, Tab and Shift+Tab move the highlight. Enter or Space activates it. A click on a button activates that button.

### A box or a toast drawn in place

`buttons_box` and `App.toast` paint with two functions that a widget can call from its own `draw`. Nothing is modal, the box takes no input, and it follows the palette of every frame: a page can show samples, or a message that stays.

| Function of `console_ui.dialogs` | Meaning |
|---|---|
| `message_box_size(title, lines, buttons=(), icon=None, *, pad=8, min_w=28)` | `(w, h)` that `buttons_box` gives this box. `App.message_box` uses `pad=6, min_w=24` |
| `draw_message_box(scr, x, y, w, h, title, lines, buttons=(), sel=None, *, icon=None, role=None, fill=True, t=None, art=None)` | Paints the box and its shadow. `sel` is the highlighted button: `None` the last one, `-1` none. `t` is the palette; `icon`, `role` and `fill` are those of `buttons_box`. `art=(columns, rows, paint)` takes the place of the icon: `paint(scr, x, y, bg)` draws it |
| `toast_width(text, role="info")` | The columns of a toast. It is three rows high |
| `draw_toast(scr, x, y, w, text, role="info", *, t=None)` | Paints the toast and its shadow, the text cut to `w` |

```python
from console_ui.dialogs import ICONS, draw_message_box, message_box_size

class Trouble(Widget):
    def draw(self, scr, t, app, focused):
        lines = ["The disk is full."]
        w, h = message_box_size("Error", lines, ("OK",), ICONS["danger"])
        draw_message_box(scr, self.x, self.y, w, h, "Error", lines, ("OK",),
                         icon=ICONS["danger"], role="danger", t=t)
```

### The About box

`App.about()` opens the About box from the system menu (action `app.about`). It shows the lines of `about_lines()` beside the logo named by the class attribute `LOGO`:

| Name | Default | Meaning |
|---|---|---|
| `App.LOGO` | `"ConsoleUI"` | The logo, one of `logo.names()`: `"ConsoleUI"`, `"CONMUX"`, `"CONTHEME"`, `"CONVU"`. `None` shows the info icon instead |
| `App.about_lines()` | `["console_ui v<version>"]` | The text lines. Override it to show a program's own name and version |

The logo is 32 pixels (32 by 16 cells) on a screen of 100 by 30 cells or more and 16 pixels (16 by 8 cells) below that. When even the small one would not fit, the box shows the icon and the lines as `message_box` does. Enter, Space or Esc closes the box. `message_box` itself never shows a logo. The About box has no kind: it is the theme part `dialog`, also when a theme colours `dialog.info`.

```python
class Viewer(App):
    LOGO = "CONVU"

    def about_lines(self):
        return ["Viewer 2.0", " made with console_ui v%s" % console_ui.__version__]
```

`console_ui.logo` holds the logos as pixel maps of 16, 32 and 64 pixels. Two pixels above each other share one cell (`▀`, `▄`, `█` or a blank), so a logo of `n` pixels is `n` columns by `n // 2` rows, in its own colours on its own dark tile under every theme:

| Name | Meaning |
|---|---|
| `logo.names()` | The logo names |
| `logo.sizes(name)` | The pixel sizes of one logo, smallest first |
| `logo.cells(name, size=16)` | The rows of `(glyph, fg, bg)` cells, colours as `#rrggbb` |
| `logo.fit(name, cols, rows)` | The largest size that fits that many cells, or `None` |
| `logo.Logo(x, y, name, size=16)` | A widget that paints one logo. It takes no focus |

An unknown name raises `KeyError`, a size the logo does not have `ValueError`.

### confirm

`confirm` is `buttons_box` with two buttons, a warning icon and the kind `warning` (theme part `dialog.warning`). `yes` and `no` default to the string table's `dialog.yes` and `dialog.no`.

- The No button is highlighted first, so a stray Enter never confirms.
- The first letter of each label is a hotkey. When both labels start with the same letter, only Yes gets it.
- `y` and `n` work whatever the labels say.
- Esc returns False.

### input_box

A one-line prompt with a real `TextInput`. `masked=True` hides the typed characters, for a password prompt. Enter returns the current value. Esc returns `None`.

### choose

A single-select list in a centred dialog. Up, Down, PgUp, PgDn, Home and End move the highlight, and the wheel moves it too. Enter or Space, or a click on a row, returns its index. Esc returns `None`. An empty `items` returns `None` without opening anything.

`on_highlight(index)` is called each time the highlight moves to another row. The theme picker uses it to preview the highlighted theme.

### file_dialog

A file picker: `mode="open"` chooses an existing file, `"save"` a file name, `"dir"` a folder. It returns the path as a `str`, or `None`. It never writes the chosen file; the caller does.

```python
path = app.file_dialog("Save report", start="reports", mode="save",
                       filters=[("Markdown", "*.md"), ("Any file", "*")],
                       name="report.md")
```

| Argument | Meaning |
|---|---|
| `start` | The folder the dialog opens, or a file in it, which is then under the cursor. When it does not exist, the nearest folder above it opens |
| `mode` | `"open"`, `"save"` or `"dir"` |
| `filters` | `(label, pattern)` pairs, for example `[("Python files", "*.py"), ("Any file", "*")]`. The first one is active. Ignored in `"dir"` |
| `name` | A name only: of a path only the last part counts, and `.` and `..` count as empty. Open puts the cursor on the entry of that name in the folder `start`; a file that has no row, because it is hidden or left out by the type filter, is put into the path field instead. In Open a file given as `start` takes precedence over `name` and is treated the same way. When `start` does not exist, Open ignores `name`. Save starts with `name` in the name field; without `name`, a file given as `start` supplies the starting name. Ignored in `"dir"` |
| `ask_overwrite` | Save only: ask in a Yes / No box before an existing file is returned. Off by default |
| `links` | May the system be asked where a link in a folder leads? `True`, the default: every one. `False`: none. Or a function `links(path) -> bool`, asked for each link. See below |

To tell a link to a folder from a link to a file, the system has to follow it. On Windows that is a login when the link holds a path on a server. With `links=False` nothing is asked: the link has a row in Open and Save, but it cannot be entered or chosen, and the completion leaves it out. A function decides link by link; it gets the path of the link and runs on the threads that read the disk, so it must not touch the UI and must allow two calls at once. An exception counts as `False`. It is asked for the row and again right before the system goes by the link, to read a folder behind it or to look at a file the user picked, so a link that was changed meanwhile is refused then. The folder picker shows no links in either case. A link the user types is always followed, and so is one on the way to a place he picks beside the list. That is meant for the names he typed: not for the folder a relative path counts from, nor for what the cursor or a completion put into the field. A `start` behind a link: `False` follows it, a function is asked, and after a no the dialog starts in the nearest folder above.

The dialog takes four fifths of the screen, from 84 by 20 to 110 by 34 cells, and all of a smaller screen. It can be moved by its title bar and resized by its bottom-right corner.

The top row shows the folder as a path whose parts can be clicked. A path too long for the row loses its start. One row above the buttons is kept for messages: a path that does not exist, a folder that cannot be read, a missing parent folder. The dialog stays open. Folders are read in the background; a slow one shows `Loading…` with a count and fills in. An Enter that has to wait for the disk shows `Checking…`, and another key or click takes it back.

#### Open

Places are on the left in Open and Save, from 72 cells of dialog width: the home folders (Home, Desktop, Documents, Downloads, those that exist), the pinned folders, the recent folders and the drives. A fixed drive shows its free space, a network drive says "network". On POSIX the drives are `/` and the volumes mounted under `/media`, `/run/media`, `/mnt` and `/Volumes`.

On the right is the file list with name, size, date and time columns; a click on a column title sorts. Below are a path field (a [`PathField`](widgets.md#pathfield)), the type filter (with `filters`) and the Hidden switch. Hidden entries are names with a leading dot and, on Windows, entries with the hidden attribute; they are off at first.

#### Save

The places and the list are those of Open. A folder chosen in the places keeps the name in the name field. The cursor starts in the name field, with the part before the extension selected. The field also takes a path, relative to the folder shown or absolute. The cursor on a file copies its name into the field; entering another folder puts back the name you typed last.

When the file exists, the message row says so with its size and date, and the button reads "Replace" in place of "Save". An existing file is never returned before that warning was on the screen: if Enter comes first, the dialog shows the warning and stays open, and the next Enter returns the file. With `ask_overwrite=True` a Yes / No box asks in addition. Pass it when your program does not ask itself.

`+ New folder` (F7) asks for a name, creates the folder and enters it. The dialog does not add a file extension: the path returned is the path shown.

#### Folder picker

A tree whose roots are the drives (`/` on POSIX; a network share that holds the start folder is a root of its own), open at the start folder. It reads one folder at a time, in pages, with a "Load more" row. A folder that could not be read says why on its row, and Right tries again. The path field and the path row follow the cursor. The buttons are New folder, Cancel and Choose.

#### Keys

| Key | Open and Save | Folder picker |
|---|---|---|
| Enter | Enter the folder, or return the file | Return the folder |
| Double click | As Enter | Expand or collapse, never return |
| Right, Space | Enter the folder | Expand |
| Left | Parent folder | Collapse, or go to the parent row |
| Backspace | Parent folder | Go to the parent row |
| Alt+Left, Alt+Right, Alt+Up | Back, forward, up | Nothing |
| Letters | Find an entry by the start of its name | The same, among the rows shown |
| Ctrl+R | Read the folder again | The same |
| Alt+. | Show or hide hidden entries | The same |
| Ctrl+D | Pin or unpin the folder shown | Nothing |
| Delete | On a pinned row of the places: unpin it | Nothing |
| F7 | New folder (Save only) | New folder |
| Tab, Shift+Tab | List, path or name, type, Hidden, buttons, places | Tree, path, buttons |
| Esc | End the search, else close | End the search, else stop a scan, else close |

The buttons `◂ ▸ ▴` in the path row of Open and Save go back, forward and up. A right click on a folder in the list, or on a row of the places, opens a menu to pin or unpin that folder. While Backspace edits a running search, it does not leave the folder. In the path or name field, Enter does what the main button does, and Down lists the matches of the typed path (in Save, Up and Down move to the file list).

#### Recent folders and pins

Pinned folders are saved in `places.json`, in the folder of `config.json` ([configuration](../user/config.md)), and every console_ui application shows them. A folder is pinned only when the user asks.

The places list up to five recent folders, newest first: those files were chosen from, and those chosen in the folder picker. They are kept in memory and end with the program. To keep them for the next run, give the application a name:

```python
class Editor(App):
    recent_folders = "editor"
```

They are then saved in `places.json` under that name, and only this name shows them. A `places.json` that cannot be read or written is ignored with a logged warning. When a pin or unpin cannot be saved, the dialog also says so.

### command_palette

A fuzzy-filtered command list. `commands` is a list of `(label, callback, keys)` tuples; `keys` is an optional hint string such as `"Ctrl+S"`.

```python
app.command_palette([("Save", lambda a: save(a), "Ctrl+S")])
```

Typing filters the list: the typed characters must appear in the label in order, case ignored, best match first. Up, Down, PgUp, PgDn, Home and End move the highlight. Enter runs `callback(app)`. Esc closes the palette.

The callback runs after the modal loop has returned and the overlay is restored, so a command can open a dialog of its own. `command_palette` itself returns `None`.

No key opens the palette by default. Bind it where you build the app, for example in a menu item or a key capture.

### form_dialog

A modal form: fields from top to bottom, a row of buttons, and one dict as the answer. It is a function of `console_ui.dialogs`; `App` has no method for it.

```python
from console_ui.dialogs import form_dialog

got = form_dialog(app, "New host", [
    {"id": "kind", "kind": "select", "label": "Protocol", "value": "ssh",
     "choices": [("ssh", "SSH"), ("telnet", "Telnet")]},
    {"kind": "row", "fields": [
        {"id": "host", "kind": "text", "label": "Host name"},
        {"id": "port", "kind": "text", "label": "Port", "value": "22", "width": 5}]},
    {"id": "log", "kind": "check", "label": "Keep a log"},
])
# {"kind": "ssh", "host": "alpha", "port": "22", "log": False, "button": "ok"}
```

A field is a dict with a `kind`, a `label`, an `id` that no other field has, and an optional `value`:

| Kind | Value | Extra keys |
|---|---|---|
| `text` | `str` | `masked=True` draws bullets |
| `password` | `str`, drawn as bullets | |
| `check` | `bool` | |
| `radio` | The value of one choice | `choices`: `(value, text)` pairs or plain strings. All choices are visible |
| `select` | The value of one choice | `choices`, as for `radio`. The field shows the text of the current choice and `▾`, and opens the list |
| `combo` | `str`, free text | `history`: strings offered in a list |
| `path` | `str`, the text as typed | Those of [`PathField`](widgets.md#pathfield) |
| `date` | A `datetime.date`, a `datetime.datetime` when a clock was typed, or the text that `parse` accepted | `fmt`, `time`, `parse`, as for [`DatePicker`](widgets.md#datepicker). `▾`, F4 and Alt+Down open the calendar. A wrong text is shown above the buttons when the field is left, and only `"cancel"` closes the form then. `on_change` gets the string |
| `label` | None | `label` is a line of text |
| `group` | None | `label` is the title of a rule across the form |
| `row` | None of its own | `fields`: two or more fields that stand in one line, each behind its own label |

A `label`, a `group` and a `row` need no `id`. In a `row`, `width` is the number of columns the text of a text field or a `select` gets; text fields without it share the rest of the line. On a screen too narrow for the line its fields stand below each other.

| Argument | Meaning |
|---|---|
| `pages` | A form with tabs, in place of `fields`. See below |
| `buttons` | `(key, text)` pairs or plain strings, any number. The default is `ok` and `cancel`. The result names the one that closed the form under `"button"`. The key `"cancel"` returns `None`, as Esc does. Enter in a field presses the first button that is not `"cancel"` |
| `validate` | `validate(result)` runs before the form closes. An error text keeps the form open and is shown above the buttons; `(error text, id)` also puts the focus on that field, on whichever page it is |
| `on_change` | `on_change(values, id)` runs after the user changed the field `id`. It may return a dict of changes, see below |

`"enabled": False` in a field shows it dim and keeps the focus out of it. Its value is still in the result.

#### Pages

`pages` is a list of dicts with a `title` and the `fields` of the page. The titles stand in a strip at the top of the form. `"enabled": False` makes a page that cannot be opened: its title is dim and the keys skip it. All pages have the size of the largest one. The ids are unique over all pages, and the result holds the values of all of them, also of the disabled ones. A page needs an `id` only when `on_change` switches it.

```python
def changed(values, id):
    ftp = values["kind"] == "ftp"
    return {("enabled", "ssh"): not ftp, ("enabled", "ftp"): ftp}

got = form_dialog(app, "Session", pages=[
    {"title": "Session", "fields": [
        {"id": "kind", "kind": "select", "label": "&Protocol",
         "choices": [("sftp", "SFTP"), ("ftp", "FTP")]},
        {"id": "host", "kind": "text", "label": "&Host name"}]},
    {"id": "ssh", "title": "SSH", "fields": [
        {"id": "compress", "kind": "check", "label": "&Compression"}]},
    {"id": "ftp", "title": "FTP", "enabled": False, "fields": [
        {"id": "passive", "kind": "check", "label": "&Passive mode", "value": True}]},
], buttons=[("ok", "OK"), ("connect", "Connect"), ("cancel", "Cancel")],
    on_change=changed)
```

In a form with pages `&` marks the letter of a field label that goes to the field with Alt, and toggles it when it is a check box. It works for the fields of the shown page. Without pages `&` is an ordinary character.

#### Changes from on_change

The dict that `on_change` returns may hold:

| Entry | Effect |
|---|---|
| `id: value` | Sets a field. A `label` or `group` with an `id` gets the value as its text |
| `("enabled", id): bool` | Switches a field or a page on or off |

These changes do not call `on_change` again. The focus moves on when its field is switched off, and the next page is shown when the shown one is. One page has to stay enabled. An unknown id raises `ValueError`.

#### Keys

| Key | Effect |
|---|---|
| Tab, Shift+Tab, Up, Down | Move through the fields and buttons. Down opens the list of a `combo` and completes a `path` |
| Enter | Press the first button that is not `"cancel"`; on a button, press it; on a `select`, open its list |
| Space, F4, Alt+Down | Open the list of a `select` |
| F4, Alt+Down | Open the calendar of a `date` |
| Space | Toggle a check box, move to the next choice of a `radio` |
| Left, Right | Change a `radio` |
| Ctrl+PgUp, Ctrl+PgDn | The page before or after this one, round the end |
| Alt+letter | Go to the field with this letter (forms with pages) |
| Esc | Close the form, the result is `None` |

A click works on a tab, a field, a choice, a `select`, the `▾` of a `combo` or a `date`, the `…` of a `path` and a button. A form higher than the screen scrolls with the focus and the wheel.

### help_popup

A boxed popup of text lines, dismissed by any key or click. When the text does not fit, Up, Down, PgUp, PgDn, Home and End scroll it, other keys dismiss it, and a footer on the bottom border says so.

F1, and `?` outside text inputs, call `App.show_help()`. It walks a chain: the focused widget's `help`, its `tooltip` (shown with `show_tooltip`), the page's help, `App.help`, and a generated key legend. Every step except the tooltip is shown with `help_popup`.

### help_window

```python
from console_ui.help_window import HelpBook, help_window

book = HelpBook("myapp")          # the folder help/ of the package
help_window(app, book, ["find.form"])
```

`help_window(app, book, names=())` shows help pages in Markdown in a window over the screen and returns when it is closed. `help_popup` stays the box for a few lines. The window takes 60 % of the width and 70 % of the height, at least 40 by 10, and can be moved by its title and resized by its lower right corner.

The pages are one folder for each language (`help/en/index.md` is the first page), and `help/context.json`, which maps names to `page.md#heading`. The window opens at the first of `names` that this table has, else at the first page. A page that a translation lacks is the English one.

`HelpBook(source, folder="help", lang=None, extra=None)`: `source` is the name of a package or a path, `extra` holds pages made at run time (name to text, or a function that returns it). `pages` lists the pages, `find(names)` answers `(page, anchor)`, `search(word)` returns the lines of all pages that have a word, and `check()` returns the links and contexts that lead nowhere, for a test.

| Key | Effect |
|---|---|
| Arrows, PgUp, PgDn, Home, End | Scroll |
| Tab, Shift+Tab | Mark the next or previous link, or go between a side list and the page |
| Enter | Follow the marked link |
| Backspace, Alt+Left | Back |
| Alt+Right | Forward |
| F2 | Contents |
| F7, Ctrl+F, `/` | Search all pages |
| Esc | Close the side list, else the window |
| F10, Ctrl+Q, Ctrl+C | Close the window |

A link to another page stays in the window. A link with a scheme, such as `https:`, is shown as its address and opens nothing.

### Moving and resizing

Every dialog in `dialogs.py` can be moved by dragging its title bar, the top border. `choose`, `file_dialog` and `command_palette` can also be resized by dragging the bottom-right corner cell; the list rows follow the new height. A dialog stays centred until it is dragged. The position and size last for the life of that dialog only, and are clamped to the screen on every frame.

`popup_list`, `popup_calendar` and the menu bar are anchored and do not move.

## Tooltips

`App.show_tooltip(w=None)` shows the tooltip of `w`, by default the focused widget, and holds it until the next event, which is consumed as the dismissal. It returns True when there was a tooltip to show. It runs a modal loop without claiming the overlay layer, so an overlay already up stays as it is.

## Toasts

```python
app.toast("Saved", role="success")
app.toast("Connection lost", role="error", secs=5)
```

`App.toast(text, role="info", secs=3)` shows a notification in the top-right corner and returns at once. It does not block, so a callback can raise one mid-flow. From a worker thread, raise it through `App.post`; see [Event loop and background work](event-loop.md).

- `role` is a theme role name, usually `"info"`, `"success"`, `"warning"` or `"danger"`. It colours the border, the icon and the text; the background is `winBg2`. A theme can set all of them for each of the four with the parts `toast.info`, `toast.success`, `toast.warning` and `toast.danger`.
- `role="error"` is shown as `"danger"` and rings the bell.
- The toast is removed on the idle tick after `secs` seconds, so the timing has `tick_interval` granularity.
- Several toasts stack downwards, newest at the bottom. Past `App.TOAST_MAX` (5) the oldest is dropped.

## Flash

`App.flash(msg)` puts a one-line message in the status bar, in place of the focused widget's hint. It only sets the text; the next frame shows it.

The message shows in the bottom status row with `App.chrome = "two-row"` (the default), and in the top row with `"one-row"`. The `"hotkeys"` and `"none"` chrome modes do not show it.

The message is cleared by the next key that reaches the focused widget, by a paste, and by a mouse click on a widget.

A toast and a flash are separate: `toast` never touches the status bar.

## Next

- [Event loop and background work](event-loop.md): the main loop the modal loop mirrors.
- [Themes and localization](themes-i18n.md): role names for `toast` and `buttons_box`, and the `dialog.*` strings.
