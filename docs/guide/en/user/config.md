# Configuration and environment

Two places set how a console_ui application starts: a configuration file, and environment variables. Environment variables are read by the library whatever the application. The configuration file is read only by an application that loads it. The console_ui demos and the page designer do not load it.

## Configuration file

The file is JSON. Its location is the first of these that applies:

1. The path in the environment variable `CONUI_CONFIG`.
2. `config.json` in `$XDG_CONFIG_HOME/conui/`, or in `~/.config/conui/` when that variable is not set. On Windows it is `%APPDATA%\conui\config.json`.

A missing or malformed file is ignored. Only the keys in the table below are used by console_ui. Other keys are ignored, and an invalid value for a known key is ignored too. The one exception is `apps`, which belongs to the applications built on console_ui (below).

| Key | Value | Effect |
|---|---|---|
| `theme` | A theme key, such as `dracula` | Starts with this theme. See [Themes and language](themes-language.md) |
| `lang` | A language code, such as `hu` | Starts in this language. A code without a language table is ignored. `auto` is not detected here and is ignored too |
| `esc_timeout` | A number of seconds, such as `0.05` | How long the terminal waits to tell Esc from the start of an arrow key. See [Keyboard](../user/keys.md) |
| `intro` | `windows`, `wipe`, `dissolve`, or `null` | The animation of the first screen. `null` shows the screen at once |
| `intro_fade` | `true` or `false` | Fades the first screen in from the terminal's background colour, and fades out on quit |
| `keys` | An object with `quit`, `menu`, `help` and `copy` | Other keys for those actions. Ctrl+Q, Ctrl+C and F10 always work for quit and menu |

An example:

```json
{
  "theme": "dracula",
  "lang": "hu",
  "esc_timeout": 0.05,
  "intro": "windows",
  "intro_fade": true,
  "keys": {"quit": "CTRL_X", "menu": "F2", "help": "F1", "copy": "CTRL_INSERT"}
}
```

Key names in the `keys` object are written as `CTRL_X`, `F2` and `CTRL_INSERT`. Ctrl+Q and Ctrl+C stay active as quit keys even when `quit` is set to another key.

When the system menu's Theme… or Language… item changes the setting, the choice is written to the file only if the file already exists. The application does not create a configuration file unasked.

## Settings of one application

An application keeps its own settings in the same file, one block per application name under `apps`:

```json
{"theme": "dracula", "apps": {"conmux": {"prefix": "CTRL_B"}}}
```

`config.load(app="conmux")` returns that block as it is (any JSON values, not filtered; `{}` when there is none). `config.save(cfg, app="conmux")` replaces that block and leaves the rest of the file as it is. `config.load()` without `app` still returns only the console_ui keys, so a file without an `apps` block loads exactly as before, and `config.save(cfg)` keeps the `apps` block of the file it rewrites.

## Environment variables

| Variable | Values | Effect |
|---|---|---|
| `CONUI_CONFIG` | A file path | Uses this configuration file |
| `CONUI_LANG` | A language code, such as `hu` | The language, when the application does not choose one. An unknown code falls back to English |
| `CONUI_THEMES_DIR` | A directory path | Your own theme files. A file with the same name as a bundled theme replaces it |
| `CONUI_COLORS` | `truecolor`, `256` or `16` | The colour depth. See [Display and terminal](display.md) |
| `CONUI_PLAIN` | `1` | Draws only ASCII characters |
| `CONUI_NO_BELL` | Any non-empty value | Turns the terminal bell off |
| `CONUI_NO_ERASE` | `1` | Writes blanks instead of erasing them. For a terminal that leaves stripes of the wrong colour |
| `CONUI_NO_SHORT_MOVES` | `1` | Places the cursor with absolute positions only. For a terminal that draws text in the wrong column |
| `CONUI_NO_CARRY` | `1` | Sends the full colour sequence for every piece of text. For a terminal that shows wrong colours or attributes |
| `CONUI_NO_SYNC` | `1` | Does not wrap a frame in synchronized output. For a terminal that prints `?2026` or stops updating |
| `CONUI_ESC_TIMEOUT` | A number of seconds, such as `0.1` | The Esc wait. An unset, unparseable, negative or non-finite value means the default of 0.03 |
| `CONUI_WIN_BACKEND` | `msvcrt` | Uses the Windows keyboard fallback instead of the console interface. It has no mouse input |

The programmer's variables, for tests and tracing, are described in the [Programmer guide](../programmer/testing.md).
