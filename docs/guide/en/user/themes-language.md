# Themes and language

## Themes

A theme is a set of colours. Each control draws in the colours of named roles, such as the accent, the border or the text colour, so changing the theme changes every control at once. The theme is changed from the system menu's Theme… item, or by the application. A choice made from the Theme… item is written to the configuration file when that file already exists; see [Configuration and environment](config.md).

console_ui ships 21 themes. The key is the name used in the configuration file.

| Key | Name | Key | Name |
|---|---|---|---|
| `syard` | Syard Dark | `dracula` | Dracula |
| `turbovision` | TurboVision | `elflord` | Elflord |
| `amber` | Amber Phosphor | `mono` | Monochrome |
| `green` | Green Phosphor | `monokai` | Monokai |
| `cobalt` | Cobalt | `cobalt-classic` | Cobalt (classic) |
| `tokyo-night` | Tokyo Night | `solarized-dark` | Solarized Dark |
| `moonfly` | Moonfly | `github-dark` | GitHub Dark |
| `ayu-dark` | Ayu Dark | `gruvbox-light` | Gruvbox Light |
| `ayu-light` | Ayu Light | `solarized-light` | Solarized Light |
| `github-light` | GitHub Light | `tokyo-night-day` | Tokyo Night Day |
| `catppuccin-latte` | Catppuccin Latte | | |

The theme list puts the dark themes first and the light themes after them. Within each group, the themes follow the colour wheel by accent colour.

Your own themes are JSON files in the folder `themes` beside the configuration file, or in the folder named by `CONUI_THEMES_DIR` (see [Configuration and environment](config.md)). A file with the same name as a bundled theme replaces it. A theme file may also carry `"parts"`, which colours one piece of the screen apart from the rest, such as the menu bar. A theme without `"parts"` paints as before.

ConTheme builds and checks a theme. Run `python -m apps.contheme` from the repository root. It paints real widgets with the draft, reports the contrast of each role, and saves to the bundled folder, your folder or a folder you name. Use as default writes the key `theme` of the configuration file.

## Language

console_ui ships five languages: English, German, Spanish, French and Hungarian. The language list in the system menu shows each one in its own name.

Choosing a language repaints the screen at once. Text that the application defines in its own language tables changes with it. Text the application writes itself does not change unless the application supports the language.

The language is set by the application. When the application does not choose one, the `CONUI_LANG` environment variable sets it. The configuration file sets it for applications that read that file. See [Configuration and environment](config.md).

Calendar month and weekday names follow the language. Dates, times and numbers that the application formats through console_ui follow the language's format. Key names such as Enter, Esc and Tab are not translated.
