# First application

This page builds a small working program, then describes the `App` arguments, the menu bar, accelerator keys, and how an application quits.

## Minimal app

```python
from console_ui import App
from console_ui.widgets import Panel, Button, Checkbox, TextInput

app = App(theme="syard")
app.add(Panel(2, 2, 40, 7, "Login"))
app.add(TextInput(4, 4, w=30, value="admin"))
app.add(Checkbox(4, 6, "&Remember me", checked=True))
app.add(Button(4, 8, "&Sign in", "primary",
               on_activate=lambda a: a.message_box("success", "OK", ["Signed in."])))
app.add(Button(15, 8, "&Quit", on_activate=lambda a: a.quit()))
app.run()
```

Tab and Shift+Tab move focus, the arrow keys adjust the focused control, and Enter or Space activates it. Ctrl+Q quits. Clicking a widget moves focus to it and fires its `on_click`. When the application has a menu bar, F10 opens it.

What the program does:

- `App(...)` creates the application. It reads the terminal size but does not take over the terminal until `run()`.
- `app.add(widget)` registers a widget. The app draws it, hit-tests it for the mouse, and puts it in the focus ring unless it is disabled, hidden or not focusable. Label and Panel are never focus stops. `add` returns the widget.
- Every widget takes absolute `x, y` coordinates in cells, counted from the top-left corner of the screen. Row 0 is the menu row. The `Panel` is drawn first, so the controls added after it sit on top of it.
- `app.run()` takes over the terminal, runs the event loop, and restores the terminal when the loop ends.

The constructors used above:

| Widget | Signature |
|---|---|
| `Panel` | `Panel(x, y, w, h, title, accent="accent")` |
| `TextInput` | `TextInput(x, y, w=22, value="", placeholder="", masked=False, label=None)` |
| `Checkbox` | `Checkbox(x, y, label, checked=False, disabled=False)` |
| `Button` | `Button(x, y, label, variant="default", on_activate=None, disabled=False, style="arrows")` |

`variant` is `"default"`, `"primary"` or `"danger"`. `on_activate` is called with the app as its only argument when the button is activated by Enter, Space or a click. [Widgets](widgets.md) describes the full control set.

`app.message_box(kind, title, lines, buttons=None)` opens a modal dialog and returns the label of the chosen button. `kind` is `"info"`, `"success"`, `"warning"` or `"danger"`. Without `buttons` the dialog has one OK button. [Dialogs and overlays](overlays.md) describes the other dialogs.

## App arguments

```python
App(cols=None, rows=None, theme="syard", title=None, lang=None,
    system_menu=None, transport=None)
```

| Argument | Default | Meaning |
|---|---|---|
| `cols`, `rows` | `None` | Screen size in cells. `None` takes the size the transport reports, with 100 by 38 as the fallback |
| `theme` | `"syard"` | Theme key, one of the keys of `themes.THEMES` |
| `title` | `None` | Application title. `None` takes the string `app.title` from the active string table, and follows a language change |
| `lang` | `None` | Language code for the string tables, or `"auto"`. `None` keeps the language already active. If none is active yet, it loads the language `CONUI_LANG` names, or English |
| `system_menu` | `None` | The trailing `≡` menu (Help, Theme, Language, About, Quit). `None` shows it when `menubar` has entries, `True` always, `False` never |
| `transport` | `None` | What the app writes to and reads from. `None` is the real terminal. `transport.PipeTransport` runs the app inside a process, see [Transport and embedding](transport.md) |

[Themes and localization](themes-i18n.md) describes themes and languages.

## Menu bar

`app.menubar` is a list of `(label, [item, ...])` pairs. Each item is a dict:

| Key | Meaning |
|---|---|
| `"label"` | Item text. `&` marks the accelerator letter |
| `"action"` | Called with the app when the item is chosen |
| `"hint"` | Text shown at the right edge of the item, such as a shortcut |
| `"disabled"` | `True` greys the item out and skips it |
| `"sep"` | `True` makes the item a divider line |
| `"theme"` | A theme key previewed while the item is highlighted |

```python
from console_ui import App
from console_ui.menus import theme_menu

app = App(theme="syard", title="My tool")
app.menubar = [
    ("&File", [
        {"label": "&Save", "hint": "^S", "action": lambda a: a.flash("Saved")},
        {"sep": True},
        {"label": "E&xit", "hint": "^Q", "action": lambda a: a.quit()},
    ]),
    ("&Theme", theme_menu()),
]
```

`menus.theme_menu()` builds a Theme menu from the bundled themes, and `menus.lang_menu()` builds a Language menu from the available string tables. `app.flash(text)` shows a message on the status bar.

`app.open_menubar(index=0)` opens the menu bar on menu `index` and runs it until an item is picked or Esc is pressed; it is what F10, `App.menu_key` and Alt+letter call, and it does nothing when the app has no menus. When the chrome draws no menu row (`chrome="none"`, or before the first frame), the bar is drawn over row 0 for as long as a menu is open and the row goes back to the page afterwards. An application that spends no screen row on a bar (a terminal multiplexer, a full-screen editor) can therefore keep its menus: bind a key of its own to `app.open_menubar`.

## Accelerator keys

An `&` in a button, checkbox or menu label marks the next letter as its accelerator, and the letter is drawn underlined. Only widgets added directly to the App answer to the accelerator. A button inside a container does not. Alt plus a letter is handled in this order:

1. A menu-bar label with that accelerator opens its menu.
2. Otherwise, the first widget added with `app.add` that stores a matching `hotkey` attribute, and is neither disabled nor hidden, takes focus and receives Enter. `Button` stores `hotkey`; `Checkbox` draws the letter but does not store it.

A bare letter never does this, so typing into a `TextInput` is not affected. Inside an open menu, the item letters choose items.

## Quit

Ctrl+Q and Ctrl+C quit. In code, call `app.quit()`. The current loop pass finishes, `app.run()` returns, and the terminal is restored. Use `app.quit()` as a button or menu action:

```python
Button(15, 8, "&Quit", on_activate=lambda a: a.quit())
```

## No console on Windows

Started with no console attached, for example with redirected input or output, an application on Windows fails with `OSError("stdin/stdout is not a console")` when `run()` sets up the console, instead of hanging. Catch it and exit with a message:

```python
import sys

try:
    app.run()
except OSError as exc:
    sys.exit("This program needs a console window: %s" % exc)
```

## Next

- [Layout](layout.md): let `Flex` and `Grid` place widgets instead of fixed coordinates.
- [Widgets](widgets.md): the control set and how to write a widget.
- [Testing](testing.md): run an application headless and check its frames.
