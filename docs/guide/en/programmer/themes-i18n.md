# Themes and localization

A theme is a JSON file that maps 35 colour role names to hex colours. Widgets draw with role names, so a theme change is a palette swap and a repaint, with no widget code involved. Localization works the same way: the library and the application look up strings by key in one flat JSON table per language. This page covers the theme file format, how themes are found and ordered, the `i18n` runtime and the string-table rules. How the person using the application picks a theme or a language is in [Themes and language](../user/themes-language.md).

## Theme files

A theme file holds `name` plus exactly the 35 roles in `themes.ROLE_KEYS`. Every value is a hex colour, `#rgb` or `#rrggbb`. The theme key is the file name without `.json`.

```json
{
  "name": "Monochrome",
  "desktopBg": "#000000",
  "desktopFg": "#222222",
  "winBg": "#121212",
  "winBg2": "#1c1c1c",
  "border": "#555555",
  "borderStrong": "#888888",
  "borderFocus": "#ffffff",
  "title": "#ffffff",
  "titleBarActiveFg": "#000000",
  "text": "#ffffff",
  "textDim": "#b0b0b0",
  "textMuted": "#666666",
  "label": "#cccccc",
  "accent": "#ffffff",
  "accentFg": "#000000",
  "link": "#e0e0e0",
  "selBg": "#ffffff",
  "selFg": "#000000",
  "disabled": "#444444",
  "shadow": "#000000",
  "inputBg": "#000000",
  "inputFg": "#ffffff",
  "btnBg": "#333333",
  "btnFg": "#ffffff",
  "btnFocusBg": "#ffffff",
  "btnFocusFg": "#000000",
  "success": "#ffffff",
  "warning": "#d0d0d0",
  "danger": "#888888",
  "info": "#e0e0e0",
  "secondary": "#aaaaaa",
  "troughBg": "#000000",
  "thumb": "#555555",
  "thumbFocus": "#ffffff",
  "hotkey": "#ffffff"
}
```

That is `console_ui/themes/mono.json`, a complete theme.

### The 35 roles

| Group | Roles |
|---|---|
| Desktop | `desktopBg`, `desktopFg` |
| Surfaces | `winBg`, `winBg2`, `shadow` |
| Borders and titles | `border`, `borderStrong`, `borderFocus`, `title`, `titleBarActiveFg` |
| Text | `text`, `textDim`, `textMuted`, `label`, `disabled`, `hotkey` |
| Accent and links | `accent`, `accentFg`, `link` |
| Selection | `selBg`, `selFg` |
| Inputs | `inputBg`, `inputFg` |
| Buttons | `btnBg`, `btnFg`, `btnFocusBg`, `btnFocusFg` |
| Status | `success`, `warning`, `danger`, `info`, `secondary` |
| Scrollbars | `troughBg`, `thumb`, `thumbFocus` |

The status roles colour badges, toasts, message-box icons and the lines of a `LineChart`. Inline colour tags, spans and every `Screen` drawing call take these names as colours; see [Styled text, Markdown, images and charts](rich-content.md). A `#rrggbb` literal works wherever a role name does, but it does not follow a theme change.

### Validation

`themes.load_theme(path)` reads one file, validates it and returns the dict. It raises `ValueError` with the path and the offending key when:

- `name` is missing;
- a role is missing;
- a key is not one of the 35 roles, with two exceptions: the optional `"syntax"` object, which maps syntax token names to colours and is kept outside the 35 roles ([Syntax highlighting](syntax.md#user-theme-syntax-colours)), and the optional `"parts"` object ([Theme parts](#theme-parts));
- a value is not a string in `#rgb` or `#rrggbb` form.
- a value of `"parts"` is neither a role name nor a hex colour, or names a slot that a known part does not have (the message names the file, the part and the slot);
- a part name is not a valid name, or is a name below a part of the catalogue that the catalogue does not hold (`dialog.dangr`); the message names the part.

Every theme is loaded when `console_ui.themes` is imported, so a malformed file fails at import, not later as a colour error in the middle of a render.

### Theme parts

The 35 roles give every widget of one kind the same colours. A **part** lets a theme colour one piece of the screen apart from the rest, for example the menu bar, the hotkey row or the title row of every table, without a change in any widget code. A part has **slots**: one slot for each colour that piece uses (`bg`, `fg`, `selBg`, ...). A theme file sets some slots of some parts in one optional key, `"parts"`:

```json
"parts": {
  "menubar":   {"bg": "accent", "fg": "accentFg"},
  "hotkeybar": {"bg": "#101014"},
  "tableHead": {"bg": "border", "fg": "title"}
}
```

A value is a role name of the same theme or `#rgb` / `#rrggbb` (kept as `#rrggbb`). Nothing else changes: `"parts"` is read like `"syntax"`, kept on the palette (`Palette.parts`, None when the file has none) and the 35 roles stay required. Only the slots a theme names are replaced. A theme without `"parts"` paints every cell as it did before parts existed, and the bundled themes carry parts for the menu bar, the status bar, the hotkey row and the table heads.

#### One part for each kind of message

A message box, a toast and a log line come in four kinds: `info`, `success`, `warning` and `danger` (`themes.KINDS`). Each kind is a part of its own, named with a dot: `dialog.danger`, `toast.info`, `log.warning`. It has every slot of the part before the dot, its **template**, so a theme sets the template for all four kinds and then writes only the difference:

```json
"parts": {
  "dialog.info":   {"bg": "#1d4f91", "border": "#ffffff", "dim": "#ffffff", "icon": "#ffffff"},
  "dialog.danger": {"bg": "#e04848", "border": "#ffffff", "dim": "#000000", "icon": "#000000"},
  "toast":         {"fg": "text"},
  "log.danger":    {"bg": "#e04848", "fg": "#000000"}
}
```

| Part | Painted by | Slots with an effect |
|---|---|---|
| `dialog.<kind>` | `App.message_box(kind, ...)`, `dialogs.buttons_box` with that `role`, and `confirm`, which is a warning | `bg`, `border`, `titleBg`, `titleFg`, `dim` (the lines), `icon`, and `fg` on blank cells |
| `toast.<kind>` | `App.toast(text, role)`; the role `error` is `danger` | `bg`, `border`, `icon`, `fg` (the text) |
| `log.<kind>` | A line of `StatusLog` and `LogPanel` with that level | `fg` (the text) and `bg`, which fills the whole row |

The other slots of the template are valid in a theme file and have no effect in a kind. The buttons of a coloured box keep the part `button`. The About box and a `buttons_box` without a `role` have no kind: they are the plain part `dialog`. A toast or a box with a role outside the four kinds takes the background of `toast` or `dialog` and keeps its role (a toast: frame, icon and text; a box: the icon). A theme that sets `log.fg` sets the text of all four levels too, until it names `log.<kind>`.

The choice widgets work the same way: `choice` is the template of `checkbox`, `radio` and `toggle`; no widget paints with `choice` itself. `checkList` follows `list` and `spinBox` follows `input`.

A console_ui from before these parts refuses a theme file that holds a part name with a dot.

**What does not have a part.** The desktop (`desktopBg`, `desktopFg`) is outside the parts. A colour an application passes to a widget (`role=`, `accent=`, a table column's `role`) still wins over the part, with one rule: a `ProgressBar` `role` and a `Panel` `accent` that hold the constructor default `"accent"` count as "not given" and follow the part (`fill`, `accent`).

Widgets that are not in the catalogue keep painting with roles: the popup calendar, `HexView`, `TextArea`, `MaskedInput`, `TimePicker`, `EditorView`, the file panels, `Collapsible`, `SplitPane`, `Label`, `Badge` and the charts.

#### Resolution

`themes.part(palette, name, slot)` returns the colour of one slot: a role name or a `#rrggbb`, which `Screen` then resolves against the palette. It looks in three places, in this order:

1. the palette's own `parts[name][slot]`;
2. for a part with a template (`dialog.danger`) or registered with `like=`, the palette's `parts[like][slot]`;
3. the default of the catalogue (`themes.PARTS`): the part's own, else its template's. It is the colour the paint site used before the part existed: a role, with one exception (`button.dangerFg` is `#ffffff`).

There is one level: a template has no template. A palette without parts (a plain dict) gives the default. An unknown part or slot raises `KeyError`: it is a mistake in the code that asks. `themes.part_names()` lists the catalogue's parts and then the registered ones; `themes.slots_of(name)` lists the slots of one; `themes.like_of(name)` is the part it follows, or None; `themes.kind_part("dialog", kind)` is the name `"dialog.<kind>"` for one of the four kinds and `"dialog"` for anything else.

#### Your own part

A widget class paints with the part named by its class attribute `PART` (`Button.PART = "button"`, `ListBox.PART = "list"`). One instance can paint with another part: set its `part` attribute, or write `"part"` in its spec (`to_spec()` writes it when it is set; `"part"` is among the universal props, see [Specs](specs.md)).

```python
from console_ui import themes
from console_ui.widgets import ListBox

themes.register_part("sidebar", like="list")
nav = ListBox(0, 0, ["Home", "Files"])
nav.part = "sidebar"
```

A theme file may then colour the sidebar apart: `"parts": {"sidebar": {"bg": "winBg"}}`. A slot the theme does not set for `sidebar` follows `list`, and then the catalogue. `register_part(name, slots=None, *, like=None)` takes `slots={slot: default}` for new slots or other defaults, and `like=` names a part of the catalogue whose slots it shares. A part name is a lower-case letter followed by letters and digits, or two such names with one dot between them (`sidebar.info`); a slot name has no dot. The names below a part of the catalogue (`dialog.x`, `button.x`) belong to the catalogue. A name of the catalogue, an unknown `like`, a `like` part that follows a template itself (`checkbox`: use `choice`) or a part with neither slots nor `like` raises `ValueError`. Registering the same name with the same content again is not an error. An application registers its parts after the theme files are listed, so a theme file may name a part the catalogue does not hold: it is kept and its slots are not checked. A slot that is wrong for a known part is an error.

The classes that carry a part: `Button` (`button`), `Checkbox` (`checkbox`), `RadioGroup` (`radio`), `Toggle` (`toggle`), `CheckList` (`checkList`), `Segmented` (`segmented`), `Slider` (`slider`), `SpinBox` (`spinBox`), `Stepper` (`stepper`), `TextInput`, `Select` and `DatePicker` (`input`), `ListBox` and `HListBox` (`list`), `Table`, `DataTable`, `CheckTable` and `TreeTable` (`table`, with the title row as `tableHead`), `Tree` (`tree`), `PropertyGrid` (`propertyGrid`), `Tabs` (`tabs`), `ProgressBar` (`progress`), `StatusLog` and `LogPanel` (`log`), `FileViewer` (`viewer`), `LoadingOverlay` (`loading`), and `Panel`, `Flex`, `Grid` and `Wizard` (`panel`). The scrollbar (`scrollbar`) and the frame helpers take the part of the widget that draws them. The chrome parts are drawn by the app itself: `menubar`, `menu`, `statusbar`, `hotkeybar`, `dialog`, `tooltip`, `toast`, `window` and `taskbar`.

The demo page `themeparts` shows the four kinds of box, toast and log line side by side and the choice widgets in their states, and in a second view the same widgets with and without parts, and a list with a registered part.

#### The catalogue

Every slot, with the role that paints it when a theme says nothing. A part that is "like" another has every slot of that one; only what differs is listed. The table is generated from `themes.PARTS` by `tools/theme_parts_table.py`, and a test fails when it differs from the catalogue.

<!-- parts-table:begin -->
| Part | Slots (default role) |
|---|---|
| `menubar` | `bg` (`winBg2`), `fg` (`text`), `selBg` (`selBg`), `selFg` (`selFg`), `muted` (`textMuted`), `hint` (`textDim`) |
| `menu` | `bg` (`winBg2`), `fg` (`text`), `border` (`accent`), `divider` (`accent`), `selBg` (`selBg`), `selFg` (`selFg`), `disabled` (`disabled`), `muted` (`textMuted`) |
| `statusbar` | `bg` (`winBg2`), `fg` (`label`), `accent` (`accent`), `hint` (`textDim`), `muted` (`textMuted`) |
| `hotkeybar` | `bg` (`winBg2`), `fg` (`text`), `key` (`hotkey`) |
| `dialog` | `bg` (`winBg`), `fg` (`text`), `border` (`accent`), `titleBg` (`accent`), `titleFg` (`titleBarActiveFg`), `dim` (`textDim`), `muted` (`textMuted`), `label` (`label`), `accent` (`accent`), `hotkey` (`hotkey`), `divider` (`accent`), `listBg` (`winBg2`), `selBg` (`selBg`), `selFg` (`selFg`), `icon` (`info`) |
| `dialog.info` | like `dialog` |
| `dialog.success` | like `dialog`, `icon` (`success`) |
| `dialog.warning` | like `dialog`, `icon` (`warning`) |
| `dialog.danger` | like `dialog`, `icon` (`danger`) |
| `tooltip` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`) |
| `toast` | `bg` (`winBg2`), `border` (`info`), `icon` (`info`), `fg` (`info`) |
| `toast.info` | like `toast` |
| `toast.success` | like `toast`, `border` (`success`), `icon` (`success`), `fg` (`success`) |
| `toast.warning` | like `toast`, `border` (`warning`), `icon` (`warning`), `fg` (`warning`) |
| `toast.danger` | like `toast`, `border` (`danger`), `icon` (`danger`), `fg` (`danger`) |
| `loading` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`), `accent` (`accent`), `dim` (`textDim`) |
| `window` | `bg` (`winBg`), `fg` (`text`), `border` (`border`), `borderFocus` (`borderFocus`), `title` (`title`), `titleDim` (`textDim`), `barBg` (`accent`), `barFg` (`accentFg`), `barDimBg` (`winBg2`) |
| `taskbar` | `bg` (`winBg2`), `fg` (`textDim`), `accent` (`accent`), `item` (`text`), `muted` (`textMuted`), `active` (`accent`), `activeBg` (`winBg`), `selBg` (`selBg`), `selFg` (`selFg`) |
| `panel` | `bg` (`winBg`), `border` (`border`), `title` (`title`), `accent` (`accent`) |
| `tableHead` | `bg` (`winBg`), `fg` (`label`), `sort` (`accent`), `sep` (`border`), `title` (`title`) |
| `table` | `bg` (`winBg2`), `fg` (`text`), `rowBg` (`winBg`), `altBg` (`winBg2`), `border` (`border`), `borderFocus` (`accent`), `sep` (`border`), `selBg` (`selBg`), `selFg` (`selFg`), `dim` (`textDim`) |
| `list` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`), `borderFocus` (`accent`), `selBg` (`selBg`), `selFg` (`selFg`), `match` (`hotkey`) |
| `checkList` | like `list`, `mark` (`accent`) |
| `tree` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`), `borderFocus` (`accent`), `selBg` (`selBg`), `selFg` (`selFg`) |
| `propertyGrid` | `bg` (`winBg2`), `fg` (`text`), `key` (`label`), `border` (`border`), `borderFocus` (`accent`), `selBg` (`selBg`), `selFg` (`selFg`) |
| `tabs` | `bg` (`winBg`), `border` (`border`), `borderFocus` (`borderFocus`), `title` (`title`), `dim` (`textDim`), `focusBg` (`btnFocusBg`), `focusFg` (`btnFocusFg`) |
| `input` | `bg` (`inputBg`), `fg` (`inputFg`), `border` (`border`), `focus` (`accent`), `caret` (`accent`), `muted` (`textMuted`), `selBg` (`selBg`), `selFg` (`selFg`), `label` (`label`), `arrow` (`textDim`) |
| `spinBox` | like `input` |
| `button` | `bg` (`btnBg`), `fg` (`btnFg`), `focusBg` (`btnFocusBg`), `focusFg` (`btnFocusFg`), `primaryBg` (`accent`), `primaryFg` (`accentFg`), `dangerBg` (`danger`), `dangerFg` (`#ffffff`), `disabledBg` (`winBg2`), `disabledFg` (`disabled`) |
| `choice` | `bg` (`winBg`), `fg` (`text`), `focusFg` (`accent`), `border` (`border`), `borderFocus` (`accent`), `mark` (`accent`), `disabled` (`disabled`) |
| `checkbox` | like `choice` |
| `radio` | like `choice` |
| `toggle` | like `choice`, `onBg` (`accent`), `onFg` (`accentFg`), `offBg` (`troughBg`), `offFg` (`textMuted`) |
| `segmented` | `bg` (`winBg`), `border` (`border`), `borderFocus` (`borderFocus`), `dim` (`textDim`), `selBg` (`selBg`), `selFg` (`selFg`), `focusBg` (`btnFocusBg`), `focusFg` (`btnFocusFg`), `disabled` (`disabled`) |
| `slider` | `bg` (`winBg`), `fill` (`accent`), `knob` (`accent`), `trough` (`border`), `dim` (`textDim`), `focusFg` (`accent`) |
| `stepper` | `bg` (`winBg`), `dim` (`textDim`), `done` (`success`), `activeBg` (`accent`), `activeFg` (`accentFg`) |
| `scrollbar` | `bg` (`troughBg`), `arrow` (`textDim`), `track` (`thumb`), `thumb` (`thumb`), `thumbFocus` (`thumbFocus`) |
| `progress` | `bg` (`winBg`), `fill` (`accent`), `trough` (`border`), `dim` (`textDim`) |
| `log` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`), `borderFocus` (`accent`), `title` (`title`) |
| `log.info` | like `log`, `fg` (`textDim`) |
| `log.success` | like `log`, `fg` (`success`) |
| `log.warning` | like `log`, `fg` (`warning`) |
| `log.danger` | like `log`, `fg` (`danger`) |
| `viewer` | `bg` (`winBg2`), `fg` (`text`), `border` (`border`), `borderFocus` (`accent`), `title` (`title`), `gutter` (`textMuted`), `dim` (`textDim`), `selBg` (`selBg`), `selFg` (`selFg`), `statusBg` (`winBg`), `statusFg` (`textMuted`) |
<!-- parts-table:end -->

### Where themes come from

| Source | Rule |
|---|---|
| `console_ui/themes/*.json` | The bundled set, 21 files |
| The user's folder (`themes.user_dir()`) | Scanned after the bundled set, when it exists. A file with the same stem as a bundled theme replaces it |

Add a theme by dropping a JSON file into `console_ui/themes/`, or keep your own files outside the package in the user's folder (next section). The folder is read when `console_ui.themes` is imported; call `themes.refresh()` to list it again.

`themes.THEMES` is the dict of every loaded theme, keyed by stem.

### The user's themes

`themes.user_dir()` returns the folder of the user's themes: `$CONUI_THEMES_DIR` when the variable is set (set and empty means no folder), else the folder `themes` beside the default config file: `~/.config/conui/themes` on Linux, `%APPDATA%\conui\themes` on Windows. It creates nothing. A machine without the folder behaves as before.

| Call | Effect |
|---|---|
| `themes.user_dir()` | The folder, as above |
| `themes.dump_theme(palette, *, name=None)` | The JSON object of a theme file for a palette: the name, the roles in the order of the bundled files, then `parts` and `syntax` when the palette has them. Empty parts are left out. Checks nothing |
| `themes.save_theme(path, palette, *, name=None)` | Writes the file, reads it back with `load_theme`, and only then replaces the old file. A `ValueError` leaves the old file as it was. Creates the folder; does not register the theme |
| `themes.refresh()` | Lists the bundled and the user's folder again (`THEMES.rescan()`). A palette already in use stays the same object |
| `themes.part_origin(palette, name, slot)` | `(value, origin)`: what `themes.part` returns for the slot and where it comes from: `"theme"`, `"like"` (the part's template) or `"default"` |

### Build a theme on screen

The application ConTheme (`apps/contheme`) builds a theme with real widgets painted by the draft, checks it, and saves it to the bundled folder, the user's folder or a folder you name. It can also make a theme the default: it writes the key `theme` of the config file. Start it from a checkout with `python -m apps.contheme`. See [`apps/contheme/README.md`](../../../../apps/contheme/README.md).

### Bundled themes

Listed in picking order:

| Key | Name | Group |
|---|---|---|
| `ayu-dark` | Ayu Dark | dark |
| `amber` | Amber Phosphor | dark |
| `monokai` | Monokai | dark |
| `cobalt` | Cobalt | dark |
| `cobalt-classic` | Cobalt (classic) | dark |
| `syard` | Syard Dark | dark |
| `green` | Green Phosphor | dark |
| `elflord` | Elflord | dark |
| `solarized-dark` | Solarized Dark | dark |
| `github-dark` | GitHub Dark | dark |
| `tokyo-night` | Tokyo Night | dark |
| `moonfly` | Moonfly | dark |
| `dracula` | Dracula | dark |
| `mono` | Monochrome | dark |
| `gruvbox-light` | Gruvbox Light | light |
| `ayu-light` | Ayu Light | light |
| `solarized-light` | Solarized Light | light |
| `github-light` | GitHub Light | light |
| `tokyo-night-day` | Tokyo Night Day | light |
| `turbovision` | TurboVision | light |
| `catppuccin-latte` | Catppuccin Latte | light |

### Ordering

`themes.ordered(themes=None)` returns the theme keys in picking order. The Theme menu (`menus.theme_menu()`) and the theme picker (`App.pick_theme()`) list themes this way:

1. Dark themes first, then light ones.
2. Inside each group, by accent hue around the colour wheel: red, orange, yellow, green, cyan, blue, purple.
3. Grey accents last in their group.
4. Equal hues: the darker window background first.

A theme counts as light when black reads better than white on its `winBg` (`themes.is_light(theme)`). Your own theme files are placed by the same rule. The Theme menu draws a divider between the dark and the light group.

`themes.contrast(a, b)` returns the WCAG contrast ratio of two hex colours, from 1 (same) to 21. Use it to check text roles against their backgrounds in a new theme.

### Using a theme

| Call | Effect |
|---|---|
| `App(theme="syard")` | The starting theme. The default is `"syard"`. A key that is not in `THEMES` raises `KeyError` |
| `app.set_theme(key)` | Switches theme and forces a full repaint. An unknown key is ignored |
| `app.theme_key`, `app.palette` | The key in use and its dict. `draw()` receives the palette as `t` |
| `app.pick_theme()` | The theme picker dialog. It previews the highlighted theme and applies the pick |

## Localization

### Runtime

```python
from console_ui import App, i18n

i18n.add_dir("myapp/i18n")          # your tables merge over the library's
app = App()                          # no lang: CONUI_LANG if set, else en
app = App(lang="auto")               # CONUI_LANG > LC_ALL > LC_MESSAGES > LANG > en
i18n.t("myapp.greeting", name=user)  # active language, en fallback, key as last resort
i18n.plural("myapp.hosts", n)
app.set_lang("hu")                   # repaints; menus.lang_menu() builds a menubar entry
```

`lang=None`, the default, never reads the OS locale. An application that does not opt in keeps its English output on a Hungarian or German desktop. `CONUI_LANG` is the explicit per-run override. `lang="auto"` follows `LC_ALL`, `LC_MESSAGES` and `LANG` as well. An explicit code with no table falls back to `en` and logs a warning.

`App()` without `lang` keeps a language chosen earlier with `i18n.set` and loads the tables only if nothing has loaded them yet.

A `lang` value of `"auto"` in the config file is ignored. Pass `lang="auto"` to `App` instead. See [Configuration file](../user/config.md).

| Function | Meaning |
|---|---|
| `i18n.add_dir(path)` | Registers a directory of `<code>.json` tables. Tables with the same code are merged, application keys on top. Re-reads the tables if they were already loaded |
| `i18n.load(lang=None)` | Reads every table and activates a language: `None`, `"auto"` or a code. Returns the active code |
| `i18n.set(code)` | Activates a loaded language and notifies the listeners. An unknown code raises `ValueError` |
| `i18n.t(key, **params)` | The string in the active language, then `en`, then the key itself (logged once). `{name}` placeholders are filled from the keyword arguments |
| `i18n.plural(key, n, **params)` | `key.one` when `n == 1` and it exists, else `key.other`, else `key`. `n` also fills `{n}` |
| `i18n.list(key)` | A value joined with the pipe character, split into a Python list |
| `i18n.resolve(value)` | `"@key"` gives `t(key)`, `"@@x"` gives `"@x"`, anything else is returned unchanged |
| `i18n.available()` | `[(code, native name), ...]`, `en` first, then by code |
| `i18n.on_change(fn)` | Calls `fn(code)` after every `set`. A bound method is held weakly |
| `i18n.off_change(fn)` | Removes `fn` |
| `i18n.fmt_date(d)`, `fmt_time(tm, seconds=False)`, `fmt_datetime(dt)` | Dates and times from the table's `fmt.*` patterns |
| `i18n.fmt_number(x, digits=None)` | Grouping and decimal mark from `_meta.group` and `_meta.decimal` |
| `i18n.fmt_bytes(n)` | `1536` gives `"1.5 KB"` in English, unit words from `units.bytes` |
| `i18n.fmt_size(n, mode="auto_binary", width=None, unit=False)` | A number of bytes in one of the four modes of `i18n.SIZE_MODES`, see below |
| `i18n.fmt_size_both(n, mode="auto_binary")` | The scaled and the exact number, `1.45 GiB (1,556,925,644 B)`; one of them alone for a number below the first unit |

The modes of `fmt_size` are:

| Mode | What it writes |
|---|---|
| `auto_binary` | `12.4 MiB`, counted by 1024 (`units.binary`) |
| `auto_decimal` | `13.0 MB`, counted by 1000 (`units.decimal`) |
| `exact_bytes` | All digits, grouped: `13,002,342` |
| `dynamic` | All digits where they fit into `width`, else as `auto_binary`. Without a `width` as `auto_binary` |

A scaled number has two decimals below 10, one below 100 and none from 100 on. A `width` that is too small takes decimals away. `unit=True` puts `B` behind an exact number. An unknown mode raises `ValueError`.

`app.set_lang(code)` calls `i18n.set`. `App` listens through `on_change` and forces a full repaint; `PageManager` rebuilds the mounted page, so `@key` text and a `SpecPage` title resolve again. `app.lang` is the active code. `app.languages()` returns the pairs the Language item of the system menu lists, by default those of `i18n.available()`; override it in an application whose own texts exist in fewer languages.

A placeholder that is not passed stays as written. Attribute and index access in a placeholder (`{n.__class__}`, `{n[0]}`) is never evaluated, so a translated string cannot reach into the objects passed to it.

### Keys in widgets and specs

A widget's `help` and `Page.help` may be `"@key"` strings. Page specs may hold keys instead of text, for example `"label": "@myapp.save"`. See [Page specs](specs.md). The built-in system menu and the F1 help chain read `menu.*` and `help.keys.title`.

### Table format

One flat JSON table per language, UTF-8, the text-mode equivalent of a macOS `.strings` file. The file is named `<code>.json`, with the BCP 47 primary subtag in lower case. `en.json` is the source of truth; every other file carries exactly the same keys, and `tests/test_conui_i18n.py` enforces it.

```json
{
  "_meta": {"language": "Magyar", "code": "hu", "locale": "hu-HU", "direction": "ltr",
            "decimal": ",", "group": " "},
  "dialog.yes": "Igen",
  "file.hint": "Tab: mező   →: belép   Enter: {action}   Esc: mégse"
}
```

The rules:

- Keys are dotted by area. The library's `en.json` uses the namespaces `app.*`, `cal.*`, `clipboard.*`, `cmd.*`, `dialog.*`, `file.*`, `fmt.*`, `help.*`, `hint.*`, `hotkey.*`, `menu.*` and `units.*`. An application picks its own namespaces and must not reuse these.
- `{name}` placeholders are filled at runtime. Keep every placeholder of the English value; the order may change.
- Plurals: `key.one` and `key.other`. Hungarian puts the same text in both.
- Lists (`cal.weekday.short`, `cal.month.long`, `units.bytes`) are `|`-joined strings.
- Dates and numbers are table-driven. `fmt.*` hold `strftime` patterns without `%a %A %b %B %p %c`; the names come from `cal.*`. `_meta.decimal` and `_meta.group` drive `fmt_number`. `locale.setlocale` is never used.
- Key names (`Enter`, `Esc`, `Tab`, `Space`, `PgUp/PgDn`, `Home`, `End`, `Ctrl+R`) and data values (hosts, paths, state codes) are not translated.
- `_meta.language` is the language's own name; the Language menu shows it. `_meta.locale` is informational (BCP 47).
- Every value is a string.

### Add a language

1. `python tools/i18n_check.py --stub xx console_ui/i18n`. It copies `en.json` to `xx.json` and sets `_meta.code`. It never overwrites an existing file.
2. Translate the values only. Keep the keys and the `{placeholders}`.
3. Fill `_meta.language`, `_meta.locale`, `_meta.decimal` and `_meta.group`.
4. Run `python tools/i18n_check.py console_ui/i18n`, then `python -m pytest tests/test_conui_i18n.py -q`.

The file can go to a translator as it is: translate the values, keep the keys and placeholders unchanged, set `_meta`.

An application's own tables follow the same format in their own directory, registered with `i18n.add_dir`.

### The check tool

`tools/i18n_check.py DIR [DIR ...]` compares every table in each directory with that directory's `en.json`. It reports:

- a missing key and an extra key;
- a value whose placeholder set differs from the English one;
- a value that is not a string;
- a `_meta` whose `code` does not match the file name, or that lacks `language`, `locale` or `direction`.

It prints one line per finding and exits 1 when there is any. A clean run prints nothing and exits 0.

## Next

- [Dialogs and overlays](overlays.md): the dialogs whose strings live under `dialog.*`.
- [Page specs](specs.md): `@key` text in specs.
