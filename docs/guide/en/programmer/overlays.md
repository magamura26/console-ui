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
| `file_dialog(title, start=".", mode="open", filters=None)` | The chosen path, or `None` |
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

A click on a day returns that date. `DatePicker` uses `popup_calendar`.

### message_box

`kind` is `"info"`, `"success"`, `"warning"` or `"danger"`. It picks the icon and the icon's colour role. Any other value is shown as `"info"`. `buttons` is a sequence of labels; the default is one OK button, read from the string table (`dialog.ok`).

The highlight starts on the last button. Esc returns the label of the first button.

## Dialog functions

`App.input_box`, `confirm`, `choose`, `file_dialog`, `command_palette` and `help_popup` are two-line wrappers over the functions of the same name in `console_ui/dialogs.py`. Each function takes the app as its first argument:

| Function | Signature |
|---|---|
| `input_box` | `input_box(app, title, prompt, value="", masked=False)` |
| `buttons_box` | `buttons_box(app, title, lines, buttons, default=None, icon=None, role=None, hotkeys=None, escape=None, pad=8, min_w=28, fill=True)` |
| `confirm` | `confirm(app, title, text, yes=None, no=None)` |
| `choose` | `choose(app, title, items, sel=0, on_highlight=None)` |
| `file_dialog` | `file_dialog(app, title, start=".", mode="open", filters=None)` |
| `command_palette` | `command_palette(app, commands, title=None)` |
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
| `role` | Theme role that colours the icon |
| `hotkeys` | `{char: index}`. A single printable key in it answers at once |
| `escape` | The value returned on Esc, Ctrl+Q or Ctrl+C |
| `pad`, `min_w` | The width rule: the largest of title width + 8, longest line + `pad`, and `min_w` |
| `fill` | False skips the clear of the interior |

It returns the index of the chosen button, or `escape` when dismissed. Left, Right, Up, Down, Tab and Shift+Tab move the highlight. Enter or Space activates it. A click on a button activates that button.

### confirm

`confirm` is `buttons_box` with two buttons and a warning icon. `yes` and `no` default to the string table's `dialog.yes` and `dialog.no`.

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

A file picker over one directory at a time: a list, an editable path field and, when `filters` is given, a filter field. Tab and Shift+Tab move between them.

`filters` is a list of `(label, pattern)` pairs, for example `[("Python files", "*.py"), ("Any file", "*.*")]`.

| `mode` | Behaviour |
|---|---|
| `"open"` | Enter on a directory enters it. Enter on a file returns it. A typed path must be an existing file |
| `"save"` | As `"open"`, but a typed name that does not exist yet is accepted when its parent directory exists |
| `"dir"` | Files are not listed. Enter on a directory returns it; Right goes deeper |

`..` goes to the parent directory. Right or Space enters the highlighted directory in every mode. An unreadable directory lists as empty. Esc returns `None`.

### command_palette

A fuzzy-filtered command list. `commands` is a list of `(label, callback, keys)` tuples; `keys` is an optional hint string such as `"Ctrl+S"`.

```python
app.command_palette([("Save", lambda a: save(a), "Ctrl+S")])
```

Typing filters the list: the typed characters must appear in the label in order, case ignored, best match first. Up, Down, PgUp, PgDn, Home and End move the highlight. Enter runs `callback(app)`. Esc closes the palette.

The callback runs after the modal loop has returned and the overlay is restored, so a command can open a dialog of its own. `command_palette` itself returns `None`.

No key opens the palette by default. Bind it where you build the app, for example in a menu item or a key capture.

### help_popup

A boxed popup of text lines, dismissed by any key or click. When the text does not fit, Up, Down, PgUp, PgDn, Home and End scroll it, other keys dismiss it, and a footer on the bottom border says so.

F1, and `?` outside text inputs, call `App.show_help()`. It walks a chain: the focused widget's `help`, its `tooltip` (shown with `show_tooltip`), the page's help, `App.help`, and a generated key legend. Every step except the tooltip is shown with `help_popup`.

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

- `role` is a theme role name, usually `"info"`, `"success"`, `"warning"` or `"danger"`. It colours the border, the icon and the text. The background stays `winBg2`.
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
