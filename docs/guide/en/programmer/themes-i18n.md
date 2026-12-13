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
- a key is not one of the 35 roles, with one exception: the optional `"syntax"` object, which maps syntax token names to colours and is kept outside the 35 roles ([Syntax highlighting](syntax.md#user-theme-syntax-colours));
- a value is not a string in `#rgb` or `#rrggbb` form.

Every theme is loaded when `console_ui.themes` is imported, so a malformed file fails at import, not later as a colour error in the middle of a render.

### Where themes come from

| Source | Rule |
|---|---|
| `console_ui/themes/*.json` | The bundled set, 21 files |
| `CONUI_THEMES_DIR` | A directory scanned after the bundled set. A file with the same stem as a bundled theme replaces it |

Add a theme by dropping a JSON file into `console_ui/themes/`, or keep your own files outside the package and point `CONUI_THEMES_DIR` at their directory. The variable is read once, when `console_ui.themes` is imported, so set it before the first `console_ui` import.

`themes.THEMES` is the dict of every loaded theme, keyed by stem.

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

`app.set_lang(code)` calls `i18n.set`. `App` listens through `on_change` and forces a full repaint; `PageManager` rebuilds the mounted page, so `@key` text and a `SpecPage` title resolve again. `app.lang` is the active code.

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
