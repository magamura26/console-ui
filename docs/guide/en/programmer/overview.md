# Architecture

console_ui is one Python package, `console_ui`, with no third-party dependencies. An application creates an `App`, adds widgets to it, and calls `app.run()`. This page lists the modules, describes how a frame reaches the terminal, and states the rules that keep the package independent of the projects that use it.

## How a frame is made

The screen is a grid of cells, the same model a terminal uses. Each cell holds a glyph, a foreground colour, a background colour and attribute flags (bold, underline, italic, reverse, dim, blink, strike-through). Widgets draw themselves by writing characters into this buffer. Widgets give colours as theme role names such as `"accent"` or `"text"`. `Screen.render()` resolves them to 24-bit values through the active theme.

Painting is dirty-tracked. A cell is marked dirty only when one of its stored values changes, and `Screen.render()` sends only the dirty cells. An unchanged frame sends almost nothing. `App.set_theme(...)` and a resize repaint the whole screen.

One pass of `App.run()` pumps a batch of input, runs posted work and `on_tick()`, dispatches every event in the batch, then presents at most one frame. [Event loop and background work](event-loop.md) covers the loop, and [Rendering](rendering.md) covers the buffer and the output stream.

Everything the runtime writes to or reads from the terminal goes through a transport object. The default is the real terminal. `PipeTransport` drives an `App` from inside a process, which is how tests and embedding work. See [Transport and embedding](transport.md).

## Modules

All modules are under `console_ui/`.

| Module | Contents |
|---|---|
| `__init__.py` | Package exports, `__version__`, and the `MIN_PYTHON` check |
| `app.py` | The runtime: focus ring, event loop, menu bar, status bar, overlays, mouse dispatch |
| `screen.py` | Character-cell buffer and the truecolor ANSI renderer |
| `themes.py` | JSON theme loader and validation of the 35 theme roles |
| `themes/*.json` | The 21 bundled themes |
| `keyboard.py` | Unix raw mode and the escape-sequence and SGR mouse parser |
| `keyboard_win.py` | Windows console input through `ReadConsoleInputW`, with a keyboard-only `msvcrt` fallback |
| `keynames.py` | The control-byte to key-name table shared by `keyboard.py` and `keyboard_win.py` |
| `transport.py` | The seam between `App` and the terminal: `Transport`, `PipeTransport`, `RecordingTransport` |
| `widgets.py` | The `Widget` base class and the base control set: `Label`, `Button`, `Checkbox`, `RadioGroup`, `TextInput`, `ListBox`, `Panel` and others |
| `widgets_ext.py` | `TextView`, `MarkdownView`, `Spinner`, `HighlightListBox`, `SearchInput` |
| `widgets_input.py` | `TextArea`, `MaskedInput`, `SpinBox`, `CheckList`, `TimePicker`, `PasswordInput`, `ComboBox` |
| `widgets_data.py` | `Tree`, `PropertyGrid`, `Sparkline`, `Gauge`, `BarChart`, `Canvas`, `LineChart`, `KeyValue`, `HexView` |
| `widgets_layout.py` | `Tabs`, `Segmented`, `Collapsible`, `SplitPane`, `Rule`, `ScrollView`, `Flex`, `Grid` |
| `layout.py` | Track sizing for `Flex` and `Grid`. Arithmetic only, no widgets and no screen |
| `widgets_image.py` | `Image`, a picture drawn with half-block cells |
| `imagefmt.py` | Picture decoding with the standard library only, and `Bitmap` |
| `termgfx.py` | Kitty graphics and sixel escape strings for `Image` |
| `markup.py` | Inline colour tags and ANSI text as styled spans |
| `markdown.py` | Markdown laid out as styled rows, for `MarkdownView` |
| `syntax/` | Syntax highlighting: definition loader, tokenizer, incremental `Highlighter`, detection, theme roles. Not imported by `import console_ui`. See [Syntax highlighting](syntax.md) |
| `syntax/langs/*.json` | The 23 shipped language definitions |
| `gutter.py` | `LineGutter`, the line-number column of `TextArea`, `TextView` and viewers |
| `textfx.py` | Pure text effect functions for the reveal effects |
| `intro.py` | Reveal effects for the first frame (`App.intro`) and page transitions |
| `dialogs.py` | Modal dialogs, the hotkey bar, and the helpers they are built from |
| `pages.py` | `Page`, `SpecPage` and the `PageManager` navigation stack |
| `forms.py` | `FieldRow`, `HelpPane`, `StatusLog`, `LogPanel` |
| `menus.py` | Helpers that build `App.menubar` entries: `theme_menu()`, `lang_menu()` |
| `i18n.py` | String tables for console_ui and the applications built on it |
| `i18n/*.json` | The bundled string tables |
| `config.py` | The user's per-machine preferences file |
| `clipboard.py` | Copy to the user's clipboard through the terminal (OSC 52) |
| `spec.py` | A page as plain JSON data: dump, load, validate |
| `designer.py` | The page designer, `python -m console_ui.designer page.json` |
| `calendar_model.py` | Pure date-grid functions for `DatePicker` |
| `ptyproc.py` | Run a program on a PTY, resize it, see whether it echoes (POSIX). Standard library only |
| `keyenc.py` | Key names, mouse tuples and pastes back to the bytes a terminal program expects |
| `vt.py`, `vt_parser.py`, `vt_history.py` | A terminal emulator in pure Python: parser, screen, scrollback |
| `cellcodec.py` | One compact byte format for cell rows (specified in `docs/cellcodec.md`) |
| `widgets_term.py` | `GridSource`, `MirrorSource`, `TerminalView`: a terminal grid as a widget |
| `widgets_localterm.py` | `LocalTerminal`: a child process on a PTY drawn by a `TerminalView` (POSIX) |
| `testing.py` | `Harness`, `Frame`, `assert_frame` and `Recorder` for headless tests |

Outside the package, the repository holds `tests/` (the headless test suite), `tools/` (test and build scripts, plus Python helpers such as `i18n_check.py`, `syntax_check.py` and `webexport.py`), `rust/` (the optional accelerator and the ConNAV file engine), `apps/conmux/` (a terminal multiplexer built on the package), `apps/connav/` (ConNAV, a dual-pane file manager built on the package), `docs/`, and the demo (`run_demo.py` and the `demo/` package).

The PTY and terminal-emulator modules are described in [Terminals inside an app](terminal.md). They load no UI module: `import console_ui` itself imports none of the table above until a name is used.

## Boundaries

### No third-party dependencies

The package uses the standard library only: `os`, `sys`, `shutil`, `select`, `termios`, `tty`, `json`, `re`, `time`, `datetime`, `pathlib`, and `ctypes` and `msvcrt` on Windows.

console_ui has to run on servers with a bare Python and no package index, where the source tree is copied over. One third-party import would break that. pytest runs the test suite, but nothing under `console_ui/` imports it.

The Python helpers in `tools/` follow the same standard-library rule.

### The package boundary is one-directional

Nothing under `console_ui/` knows about any application built on it. When an application needs behaviour the package lacks, add it to the package in a generic form.
