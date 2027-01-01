# ConsoleUI — a text-mode UI framework for the terminal
`console_ui` is a dependency-free Python framework for building real text-mode
interfaces: the kind that run in a terminal or over SSH. Character-cell
buffer, truecolor ANSI rendering, box-drawing widgets, keyboard- and
mouse-driven focus, dropdowns, modal dialogs, a page stack, a form layer,
layout containers, syntax highlighting, JSON themes that colour single parts
of the screen (the menu bar, table heads, your own sidebar) beyond the 35 roles,
a terminal emulator widget and file widgets that handle files of any size. Every glyph is a real character and
every colour is a 24-bit ANSI escape; it works on a bare TTY.

This repository holds seven installable packages:

| package | directory | what it is |
|---|---|---|
| `console-ui` | [`console_ui/`](console_ui/) | the framework, pure Python, standard library only |
| `console-ui-core` | [`rust/`](rust/) | optional Rust accelerator for the hot paths; same output byte for byte |
| `console-ui-svg` | [`rust/`](rust/) | optional compiled module that draws SVG pictures; the framework works without it |
| `conmux` | [`apps/conmux/`](apps/conmux/) | a tmux-class terminal multiplexer built on the framework (Linux only) |
| `connav` | [`apps/connav/`](apps/connav/) | a dual-pane file manager with its own Rust file engine (Linux and Windows) |
| `convu` | [`apps/convu/`](apps/convu/) | a tabbed viewer and text editor with live Markdown preview, hex inspection and comparisons |
| `contheme` | [`apps/contheme/`](apps/contheme/) | a theme builder: edit a theme next to real widgets painted with it, check the colours, save it |

```sh
python3 run_demo.py                # the demo: Features, Use cases and Lab pages, a tour
python3 run_demo.py --page forms   # open one page first (--list names them all)
python3 tools/mouse_probe.py        # diagnostic: dump raw read_key() events
```

Linux, macOS (not tested yet) and Windows 10+ consoles, with mouse, locally or over SSH.
Truecolor required: every modern terminal emulator qualifies. Resize to at
least 100x30 for the demo. A full guide lives in [`docs/guide/`](docs/guide/en/index.md).

## Install

Python 3.9 or newer. From PyPI:

```sh
python3 -m pip install console-ui            # the framework
python3 -m pip install "console-ui[fast]"    # with the Rust accelerator
python3 -m pip install conmux                # the multiplexer (Linux; pulls in console-ui)
```

Or from a clone:

```sh
git clone <this repository> consoleui && cd consoleui
python3 -m pip install .                 # console-ui
python3 -m pip install ./apps/conmux     # conmux (needs console-ui installed first)
```

`console-ui` has no dependencies, so you can also copy the `console_ui/`
directory into a project (or add it as a git submodule) and put its parent on
`sys.path`. Keep `import console_ui` lazy if the rest of your program must
import on a machine without `termios`/`tty`.

The accelerator has wheels on PyPI for Linux x86_64 (glibc 2.28+) and
Windows x64, CPython 3.9 to 3.14. Building it yourself needs a Rust toolchain
and maturin:

```sh
python3 -m pip install maturin
tools/build-core.sh                      # builds rust/target/wheels/*.whl and installs it
```

On Windows: `powershell -NoProfile -File tools\build-core.ps1`.

## Platform support


Linux first: the terminal stack below was written and measured on WSL Oracle
Linux 9.5 with Python 3.9.21 (the floor; `tests/test_python_floor.py` rejects
anything newer). Try a windowed shell on either platform with
`python run_demo.py --page system` and **F4**. **F6** opens the full-screen shell.

| Feature | Linux / POSIX | Windows 10+ |
|---|---|---|
| Widgets, layout, themes, dialogs, mouse, images | yes | yes |
| Drives in the file dialog | `/` and the volumes mounted under `/media`, `/run/media`, `/mnt`, `/Volumes` | drive letters, with free space for fixed drives |
| `App.add_reader` / `remove_reader` | any descriptor | sockets only (one reader thread each) |
| `App.call_later` / `call_every` | yes | yes |
| Actions, keymaps, chords, generated menus / palette / help, keys dialog | yes | yes (a key the console cannot report cannot be bound: `Ctrl+Shift+P`; `Alt+X` opens the palette) |
| `tick_interval = None` (zero idle wake-ups), `animate`, `debounce`, `throttle` | yes | yes |
| Timer accuracy | under 1 ms (`select`) | bounded by the 15.6 ms system timer (not raised) |
| Event bubbling, watchable state, `ChangeTracker` | yes | yes |
| Inline mode (`App(inline=N)`) | yes | Windows Terminal and conhost with VT; a console without VT: full screen with a `RuntimeWarning` |
| `console_ui.prompt` | yes | yes (Ctrl+Z is EOF) |
| `TreeTable`, `DiffView`, `Wizard`, `Desk` | yes | yes |
| OSC 8 hyperlinks | terminal permitting | Windows Terminal: yes; conhost shows plain text |
| `keyenc`, `vt`, `cellcodec`, `TerminalView` | yes | yes |
| `ptyproc`, `LocalTerminal` | yes | no (`OSError`) |
| `App.shell_window()` | yes, via `LocalTerminal` | yes, via ConPTY |
| `FileList`, `FilePanels`, `FileViewer`, `EditorView`, `bytesource`, `editbuf`, `syntax` | yes | yes (local files are read through `mmap` on both) |
| `console_ui_core.pty_drain` (Rust core, used by conmux) | yes | no (Unix only; conmux's Python drain is the fallback) |
| Modifier bits on mouse events (`MouseEvent.mods`) | POSIX input path | no (`keyboard_win` unchanged) |
| conmux (`apps/conmux`) | yes | no (`conmux` exits with "Linux only"; its docs test runs) |
| `Screen.cursor_shape` (DECSCUSR) | yes | sent; Windows Terminal expected to honour it (not verified) |
| Lazy package init | yes | yes |
| Demo "Shell" page | yes | not listed |

macOS shares the POSIX code and has not been run. Details: the guide pages
`docs/guide/en/programmer/platforms.md` and `terminal.md`.

---

## Repo layout

```
console_ui/          the framework package (console-ui) — this is what you import
  __init__.py        package exports + __version__
  screen.py          cell buffer -> diffed truecolor ANSI output
  themes.py          JSON theme loader + role validation
  themes/*.json      21 bundled palettes with per-part colours
  keyboard.py        Unix raw mode + escape-sequence / SGR mouse parser
  keyboard_win.py    Windows: ReadConsoleInputW (+ msvcrt fallback)
  widgets*.py        the control set: input, data, layout, image, tree, diff,
                     wizard, window, overlay, files, viewer, editor, terminal
  layout.py          track sizing for Flex / Grid (pure arithmetic)
  markup.py          inline colour tags, regions and ANSI text as styled spans
  markdown.py        Markdown laid out as styled rows (for MarkdownView)
  termgfx.py         kitty and sixel escape strings for Image
  imagefmt.py        PNG / BMP / PNM decoding, PNG encoding, Bitmap; SVG by a module
  _svg.py            the helper process that draws SVG (_svg_helper.py is what it runs)
  app.py             focus ring, event loop, menus, overlays, mouse dispatch
  ptyproc.py         run a program on a PTY (POSIX); standard library only
  keyenc.py          key names, mouse and paste back to terminal bytes
  vt.py (+ vt_parser.py, vt_history.py)   terminal emulator in pure Python
  cellcodec.py       compact byte format for cell rows (docs/cellcodec.md)
  bytesource.py      ByteSource: local (mmap), in-memory and block-cached sources
  editbuf.py         EditBuffer: piece table, undo groups, operation log
  pages.py, forms.py, menus.py   page stack, form rows, menu helpers
  spec.py, designer.py           pages as JSON, and a page designer
  syntax/            syntax highlighting: tokenizer, Highlighter, langs/*.json
rust/                console-ui-core (conui-core, conui-py), console-ui-svg (conui-svg, conui-svg-py)
                     and the ConNAV engine (connav-core, connav-py)
apps/conmux/         conmux, a terminal multiplexer built on console_ui (Linux only)
apps/connav/         ConNAV, a dual-pane file manager built on console_ui
run_demo.py, demo/  the demo (one launcher, one package)
examples/            small runnable examples (prompt, inline progress, web sharing)
tests/               headless test suite (no TTY needed)
tools/               test, build and maintenance scripts
docs/                the guide and format references
```

Applications import `console_ui` and build their own pages and controllers on
top. The boundary is one-directional: nothing under `console_ui/` knows about
any application. If an application needs behaviour the package does not have,
extend the package generically rather than reach around it.

## Optional Rust accelerator

`console_ui` stays pure Python and needs nothing else. The hot paths (the
lean renderer, colour and SGR building, the drawing primitives `text`,
`fill`, `cells`, the dirty-cell settle, character widths, the terminal
emulator with its history, the syntax tokenizer, the PNG, GIF and JPEG
decoders, image scaling, the cells of the `Image` widget and the sixel
encoder) also exist as a compiled extension,
`console_ui_core`, written in Rust with PyO3 (source in `rust/`). When it is
importable it is used; when it is not, nothing changes. Output is the same
byte for byte: the test suite runs on both backends.

```sh
python3 -m pip install maturin pytest   # once
tools/build-core.sh                     # build the wheel, install it into this python
tools/test.sh --core both               # the suite on both backends
```

On Windows: `tools\build-core.ps1` and `tools\test.ps1 -Core both`.
Building needs a Rust toolchain (`rustup`; on Windows also the MSVC build
tools). The wheel lands in `rust/target/wheels/`; `console-ui[fast]` names it
as an extra (`pip install --find-links rust/target/wheels "console-ui[fast]"`).

`CONUI_CORE` picks the backend at import: unset or `auto` uses the extension
when it is installed and matches, `py` never uses it, `rust` requires it.
`console_ui.core_backend()` says which one is active. A free-threaded
Python build always uses pure Python. Typical numbers on a 200x60 screen
(Python 3.12, Windows 11): scene animation frame 4.9 ms -> 2.2 ms, datagrid
Down 3.4 ms -> 1.9 ms, a JPEG decode 29.8 ms -> 2.1 ms.

## Optional SVG module

SVG pictures need a second compiled module, `console_ui_svg` (distribution
`console-ui-svg`). It is optional and does not depend on the accelerator:
without it an SVG answers "SVG needs the module console-ui-svg", and nothing
else changes. It is built on [resvg](https://crates.io/crates/resvg), with
[its crates](#what-the-rust-parts-are-made-of) compiled in.

```sh
tools/build-svg.sh                      # Windows: tools\build-svg.ps1
```

An SVG is drawn in a helper process, which starts with the first one and ends
with the app or after 5 minutes without one. A file that breaks it costs one
picture. The first build fetches those crates. A file cannot make the module open
anything: no other file, no address, no font it names. Text is drawn with the
fonts of the system.

A copied `console_ui/` picks the extension up the same way: install the wheel
into the target's Python, or unpack it (it is a zip) into a directory on
`sys.path`. A wheel is built for one
CPython version and one platform (`cp312-win_amd64`,
`cp39-manylinux_2_28_x86_64`, ...); with no matching wheel the app simply runs
on pure Python.

## What the Rust parts are made of

The Python library `console_ui` has no third-party dependency. The Rust parts are compiled modules that need nothing installed beside them, because the crates they are built from are compiled in: each is self-contained, and each is made from several sources. For the library they are optional. ConNAV needs its engine.

| module | crates it is built from | crates of others in the binary |
|---|---|---|
| `console-ui-core` | `regex-automata` (search) and `pyo3` (the binding), with what they pull in | <!-- crates:count:console-ui-core -->8 on Linux, 8 on Windows<!-- /crates --> |
| `console-ui-svg` | `resvg` (the pictures) and `pyo3`, with what they pull in | <!-- crates:count:console-ui-svg -->58 on Linux, 58 on Windows<!-- /crates --> |
| `connav` (the engine) | hash, archive, secret-store, FTP and TLS crates, `regex-automata`, `pyo3`, with what they pull in | <!-- crates:count:connav -->52 on Linux, 54 on Windows<!-- /crates --> |

`ring`, which ConNAV's engine has through `rustls`, is the one part with C and assembly. Each wheel and archive carries the licence texts of the crates compiled into it. The lists are in [`rust/README.md`](rust/README.md) and the [ConNAV README](apps/connav/README.md#what-the-engine-is-made-of); the counts come from `rust/Cargo.lock` through `tools/rust_licenses.py`.

## How it works

```
┌ console_ui ──────────────────────────────────────────────────────┐
│ screen.py    cell buffer  →  diffed truecolor ANSI output        │
│ themes.py    role → hex palettes, 21 JSON themes, read on use    │
│ keyboard.py  raw mode + escape-sequence / SGR mouse parser       │
│   keyboard_win.py   Windows: ReadConsoleInputW (+ msvcrt)        │
│ widgets.py   Widget base class + the control set                 │
│   widgets_ext.py    TextView · Spinner · HighlightListBox · …    │
│ app.py       focus ring · event loop · menus · overlays · mouse  │
│   pages.py · forms.py · menus.py · calendar_model.py             │
└──────────────────────────────────────────────────────────────────┘
```

The model is exactly a terminal's: a 2D grid of cells, each with a glyph, a
foreground color, a background color, and attribute flags (bold, underline,
italic, reverse, dim, blink, strike-through). Widgets *draw* themselves by
writing characters onto the buffer.

Painting is **dirty-tracked**. The buffer carries a parallel dirty bitmap, and
a cell's bit is set only when one of its stored values actually changes — so
redrawing identical content costs nothing on the wire. `Screen.render()` walks
runs of consecutive dirty cells, positions the cursor once per run, and emits
an SGR sequence only when color or attributes change *inside* the run. A
frame with nothing to send is the empty string, and `App` writes nothing for it
(`Screen.wire = "2.14"` keeps the old frame that was a cursor-home). A full repaint still happens
when you ask for one (`Screen.render(palette, full=True)`,
`Screen.mark_all_dirty()`, `App.set_theme(...)`) and after every resize.

`App.repaint()` still redraws every layer from the desktop up on every frame —
that is the contract widgets rely on to erase what they stop painting. It
snapshots the buffer at the top of the frame and re-derives the dirty set
against that snapshot at the bottom, so cells the desktop reset and a widget
then repainted identically never reach the terminal. The desktop layer itself
(the dotted background) is built once per size/`dotted` combination and stamped
in as four flat slice assignments instead of one `put()` per cell.

The wire stream is **lean** by default (`Screen.lean = True`): a blank cell
whose background is already current and whose attributes carry nothing
visible emits no SGR at all, a colour-only change inside a run is sent as a
`38;2`/`48;2` delta rather than a full reset, glyph spans are joined, and one
`\x1b[0m` closes the frame. Inside a frame the SGR state is carried from run to
run, runs are reached with the shortest cursor move (`\x1b[nC`, `\x1b[rowd` or
`\x1b[row;colH`), 8 or more blanks are erased (`\x1b[nX`, `\x1b[K`) where that
is shorter, and a frame of 2048 characters or more is wrapped in synchronized
output (`\x1b[?2026h` ... `\x1b[?2026l`). A relative move is sent only after
ASCII text; after any other character the next run is reached with the absolute
`\x1b[row;colH`. Each has a `Screen` switch (`carry_sgr`, `short_moves`,
`use_erase`, `sync_output`), set at import from `TERM` (all off for a VT100,
ANSI.SYS or `dumb` type, all but the erase under `screen`) and from the
variables `CONUI_NO_CARRY`, `CONUI_NO_SHORT_MOVES`, `CONUI_NO_ERASE` and
`CONUI_NO_SYNC`, and
`Screen.wire = "2.14"` (`CONUI_WIRE=2.14`) restores the 2.14 lean stream byte
for byte; see the Performance page of the guide. A dotted-desktop keyframe at 140×70 drops from
306 KB to 18 KB; `Screen.lean = False` restores the verbose stream byte for
byte. `Screen.use_rep = True` (off by default) additionally folds runs of five
or more identical glyphs into `\x1b[nb` (REP) for another 12–15 % at some CPU
cost. `Screen.cursor = (x, y)` places and shows the hardware cursor at the end
of each frame (hidden again once it is set back to None), for IME and screen
readers.

Colours follow `Screen.color_mode`, resolved once at import: `CONUI_COLORS`
(`truecolor`, `256` or `16`) wins; else `COLORTERM=truecolor`/`24bit` gives
truecolor; else `TERM` `linux`/`vt100`/`dumb` gives the 16 standard colours
(`30-37`/`90-97`, `40-47`/`100-107`); everything else, including a plain
`xterm-256color` (SSH rarely forwards `COLORTERM`), stays truecolor. `256`
emits xterm-256 palette indices (`38;5;n`, nearest cube or grey-ramp entry)
and is opt-in via `CONUI_COLORS=256` for terminals that really cannot do
24-bit colour.

Setting `CONUI_TRACE=<path>` makes `repaint()` append one CSV line per frame
(epoch ms, draw ms, render ms, bytes written) to that file; `tests/bench/`
holds the render benchmark (`python -m tests.bench.perf`).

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

`Tab`/`Shift+Tab` move focus, arrows adjust the focused control, `Enter`/`Space`
activate, `F10` opens the menu bar, `Ctrl+Q` quits. Clicking a widget also
moves focus to it and fires its `on_click`.

## Widgets included

`Label` · `Button` (default/primary/danger) · `Checkbox` · `RadioGroup` ·
`Toggle` · `Badge` · `TextInput` (+ masked password) · `Select` (dropdown) ·
`DatePicker` (calendar overlay) · `ListBox` (scrolling) · `PathField` (path
with completion, check mark and browse button) · `Slider` ·
`ProgressBar` · `Table` (sortable, zebra) · `DataTable` (paging + column
scroll) · `CheckTable` (DataTable + check marks) · `Panel`.

Layout containers `Flex` and `Grid`, the `Image` widget, `MarkdownView`,
`LineChart` and the hook points have their own sections below.

Syntax highlighting: `console_ui.syntax` colours code in 23 languages from
JSON definition files (user languages via `register_language` or
`CONUI_SYNTAX_DIR`), incrementally, with colours derived from every theme.
`TextArea` and `TextView` take `highlighter=` and `line_numbers=`;
`MarkdownView` colours fenced code; an optional Rust tokenizer speeds it up.
Guide: `docs/guide/en/programmer/syntax.md` (use) and `syntax-files.md`
(write a language).

Overlays on the `App`: `popup_list(...)` (returns the chosen index),
`popup_calendar(x, y, date)` (returns the chosen `datetime.date` or None) and
`message_box(kind, title, lines, buttons=...)` (returns the chosen label).

### Dialogs (`dialogs.py`)

`App.input_box`, `confirm`, `choose`, `file_dialog`, `command_palette` and
`help_popup` are two-line wrappers over the functions in `console_ui/dialogs.py`,
each taking the app as its first argument. `dialogs.buttons_box(app, title,
lines, buttons, default=None, icon=None, role=None, hotkeys=None, escape=None)`
is the message-box template they share: shadowed frame, title on the top
border, an optional role-coloured icon, the lines, and a centred button row.
It returns the chosen button **index** (`escape`, default `None`, on ESC);
`hotkeys` is `{char: index}`. `confirm` is `buttons_box` with two buttons, a
warning icon and first-letter / `y` / `n` hotkeys.

Every dialog can be **moved** by dragging its title bar (the top border), and
`choose`, `file_dialog` and `command_palette` can be **resized** by dragging the
bottom-right corner cell; the list rows follow the new height. Dialogs open
centred and paint exactly as before until dragged. The position is kept for the
life of that dialog only and is clamped to the screen on every frame.

`app.file_dialog(title, start=".", mode="open", filters=None, *, name="",
ask_overwrite=False, links=True)` returns a path or None and never writes the file. Open
shows places (home folders, pins, recent folders, drives) beside a sortable file
list with a path field; Save shows the same places and list, starts in the name
field and warns before it returns an existing file (`ask_overwrite=True` adds a
question); `mode="dir"` is
a folder tree with the drives as roots. Set `App.recent_folders = "name"` to keep
the recent folders between runs.

`console_ui.help_window.help_window(app, book, names=())` shows help pages in
Markdown in a window with links, Back, a contents list and a search; `book` is a
`HelpBook` over a folder with one folder of pages for each language.

### Scrollbars, typeahead and filters

Every list-like widget (`ListBox`, `Table`, `DataTable`, `Tree`, `CheckList`,
`PropertyGrid`, `HexView`, `ScrollView`) has a clickable scrollbar: the
`▲`/`▼` arrows move one row, the trough above or below the thumb moves one
page, and the thumb can be dragged. A scrollbar click never selects a row or
fires `on_select` (the selection is only pulled along so it stays on
screen). Widgets get this through `Widget.scroll_click()` /
`scroll_drag()`; `widgets.scrollbar_hit()` is the pure hit-test next to
`draw_scrollbar()`.

`ListBox`, `Tree` and `Select` have typeahead: letters jump to the next item
whose label starts with the typed prefix; the prefix resets after one
second of silence (`widgets.TYPEAHEAD_RESET`).

`Table`/`DataTable`: `set_filter(q)` shows only the rows that match — `q` is
a string (case-insensitive substring of any formatted cell) or a
`callable(row) -> bool`; `None`/`""` clears it. `sel` indexes the filtered
view, `selected_row()` returns the row object, and sorting still sorts the
underlying `rows`. Dragging a header edge (the separator cell or the cell
before it) resizes that column, minimum width 1; a click elsewhere on the
header still sorts. `Table` now handles `Home`/`End`/`PgUp`/`PgDn` like
`DataTable`.

`Tree`, `PropertyGrid` and `HexView` default to `frame="none"` (their
historical frameless look) and honour `frame="box"` / `"rule"`.

### Text editing: columns, selection, undo, paste, cursor

`TextInput` (and `PasswordInput`, `ComboBox`, `SearchInput`),
`MaskedInput` and `TextArea` lay out their text in **display columns**, so a
CJK or combining glyph keeps the caret and the right edge in place and a
click maps columns back to the right code point.

- `SHIFT_LEFT` / `SHIFT_RIGHT` / `SHIFT_HOME` / `SHIFT_END` (and
  `SHIFT_UP` / `SHIFT_DOWN` in `TextArea`) extend a selection from
  `sel_anchor`; typing, `Backspace`, `Delete` and `Enter` replace or remove
  it. `copy_text()` returns the selection (`""` when none; a masked
  `PasswordInput` returns `""`). Putting it on the clipboard is the app's
  job (`App.copy(text)`).
- `CTRL_LEFT` / `CTRL_RIGHT` move by words (`TextArea` crosses line ends).
- `CTRL_Z` / `CTRL_Y` undo and redo; consecutive single-character inserts
  form one step, a paste is one step.
- `on_paste(text, app)` takes a bracketed paste: one-line fields turn
  newlines into spaces, `MaskedInput` types the characters through the mask,
  `TextArea` inserts the lines at the caret. `Widget.on_paste` returns
  `False`, which makes the App feed the characters through `on_key`.
- When the `Screen` has a `cursor` attribute, a focused text widget (and
  `TimePicker`, `PropertyGrid` while editing) sets `scr.cursor = (x, y)` so
  the terminal's hardware cursor sits on the caret.

### Mouse button and context menus

`on_click(app, lx, ly, btn=0)` takes an optional button number (0 left,
1 middle, 2 right) — existing three-argument calls keep working — and
`Widget.context_menu(app, lx, ly)` returns a list of menu items (the
`popup_menu` shape) or `None` (the default) for a right-click menu; the
containers forward both to the child under the pointer.

### `ScrollView` — a scrolling viewport

```python
ScrollView(x, y, w, h, children=[...], scroll_y=0)
```

A boxed container (`widgets_layout`) whose children live in **content
coordinates** (`(0, 0)` is the first cell inside the frame) and may extend
far below the visible rows; `content_height()` is the lowest child's bottom
edge. The children draw into a scratch `Screen` and the window from
`scroll_y` is copied into the viewport, with a scrollbar on the right frame
column. The wheel scrolls three rows, `PgUp`/`PgDn` a page, the scrollbar
pages and drags, `scroll_to(child)` shows a child, and the host's focused
child is chased into view automatically. Mouse events reach the child under
the pointer with `scroll_y` applied. Not a focus stop itself.

### `ListBox` selection callback

`ListBox(x, y, items, sel=0, w=26, h=6, on_select=None)` — `on_select`, if
given, is called as `on_select(index, app)` whenever the highlighted item
changes (arrow keys, Home/End, PgUp/PgDn, or a mouse click), letting a
sibling pane update to reflect the current selection without polling.

### `DataTable` — paging, column scroll, row callbacks

`DataTable` extends `Table` (`x, y, cols, rows, w=44, h=8`) with two extra
constructor kwargs:

```python
DataTable(x, y, cols, rows, w=44, h=8, on_select=None, on_activate=None)
```

- `on_select(index, app)` fires whenever the highlighted row changes (same
  triggers as `ListBox.on_select` above).
- `on_activate(index, app)` fires on `Enter`/`Space` on the focused row —
  use it to open a detail view or run an action for that row.

`cols` is the same list-of-dicts shape `Table` takes (`{"title": ..., "w":
..., "align": ..., "role": ..., "fmt": ..., "views": ...}`, `role` may be a
static string or a `(value, row) -> str` callable). Plain `Table` has no
paging, no row-activation and no horizontal scroll — reach for `DataTable`
whenever a result set can be longer or wider than the widget.

Beyond what `Table` already offers (sortable columns via `s`/click, zebra
striping, `Home`/`End`/`PgUp`/`PgDn` paging), `DataTable` adds **horizontal
column scrolling**: when the columns don't fit `w`, `LEFT`/`RIGHT` shift the
visible window one column at a time, and `‹`/`›` markers appear in the
header to show that columns are clipped off either edge.

**Selection modes.** `DataTable(..., select="row" | "cell" | "column")`:

- `"row"` (default): the whole row is marked.
- `"cell"`: one cell is marked. `LEFT`/`RIGHT` move it along the row and
  scroll the columns to keep it whole, a click picks the cell under the
  pointer, `S` sorts by its column, a copy (`App.copy_key`) takes its text.
- `"column"`: the column is marked on every row; `UP`/`DOWN` still scroll.

`sel_col` is the marked column, `selected_cell()` gives `(row, column)`,
`selected_value()` the raw value there, and `on_cell(row, col, app)` is
called when the marked cell moves.

**Row sources.** `rows` (for `Table` and `DataTable`) can be an object
instead of a list:

```python
class Query:
    def __len__(self): ...                  # how many rows there are
    def row(self, i): ...                   # row i, a sequence of cell values
    def sort(self, col, descending): ...    # optional
    def filter(self, query): ...            # optional; None means everything

DataTable(2, 2, cols, Query(), w=80, h=20)
```

The table reads only the rows it draws, so the source can stand for a
database query, a file or a million records: `End` on a million rows reads
the last screenful and nothing else. Any sequence with `len()` and `[i]`
works too. `sort_by` (the `S` key, a click on a title) calls `sort`; a
source without it keeps its order and shows no sort mark. `set_filter`
calls `filter`; a source without it is filtered by the table, which reads
every row. `to_spec()` writes `rows: []` for a source.

### `CheckTable` — multi-select rows

`CheckTable` extends `DataTable` with a check mark per row. It is the
table-shaped `CheckList`: the same `[✗]` / `[ ]` glyphs (`[x]` under
`CONUI_PLAIN`), keys and method names.

```python
CheckTable(x, y, cols, rows, w=44, h=8, on_select=None, on_activate=None,
           header="row", footer=None, separators=True,
           key=None, checkable=None, on_change=None)
```

- A check column is prepended automatically; pass your own `cols`/`rows`
  as for `DataTable`. The check is a virtual column that is never stored in
  your rows: filters, `selected_row()`, `role`, `key` and `checkable`
  callables all see your own row objects, and `rows`/`cols` are shared with
  the widget as `DataTable` shares them (`rows` may be any iterable; only a
  list is shared, anything else is copied into one). Only the column index
  of `sort_by(c)` / `view_idx` is shifted by one (`sort_by(0)` sorts by
  check: `[-]`, `[ ]`, `[✗]`, the reverse on the second `S`).
- `Space` toggles the highlighted row and moves down, `a` checks every
  checkable row the current filter shows, `n` clears every check, `Enter`
  fires `on_activate`. Clicking the check cell toggles it.
- Checks follow the row objects through sorting. `set_data(cols, rows)`
  carries them over to the rows whose `key(row)` (default: the row's cells)
  matches a checked row; rows that disappear lose their check and
  `keep_checks=False` clears all.
- `checkable(row) -> bool` blocks checking for some rows; they render `[-]`.
  It is consulted live, so a row your application locks later shows `[-]`,
  refuses a check and leaves `values()` until it is unlocked (a check it
  already had is suspended, not lost; `n` clears it like any other).
- `values()` returns your checked rows in current order, as `CheckList`'s
  does; `user_row(index)` returns the row at a display index (the index
  that `on_select`/`on_activate` receive: the filtered view);
  `on_change(checked, app)` fires after every change with the checked rows.

### Sorting

`sort_by` (the `S` key, a click on a title) sorts on the raw cell values.

- Numbers, dates and tuples keep their own order.
- Text sorts naturally: `"2"` before `"10"`, `"idx-2"` before `"idx-10"`,
  `"1.9.2"` before `"1.10.0"`. It stays case-sensitive.
- A column of numbers and number strings sorts by value (`"-10"`, `"-5"`,
  `"1.25"`, `"1.5"`). Blank, `-` and `—` cells follow the numbers; `None`
  stays last.
- Thousands separators, units and exponents are not read as numbers
  (`"1,000"`, `"2 GB"`, `"1e5"`): keep the raw number in the cell and render
  it with `fmt`.
- `"natural": False` on a column sorts by characters, for hashes and other
  codes where digit runs mean nothing.
- A row source with its own `sort(col, descending)` does its own ordering.

### `Table`/`DataTable` column display: `fmt` and `views`

Rows may hold raw values (ints, `None`, ...) rather than pre-formatted
strings, so sorting (`s`/click) always operates on the real value instead of
its rendering. A column dict controls how its raw values are *displayed*:

- `"fmt": callable(value) -> str` — one fixed formatter for the column
  (e.g. `lambda v: f"{v:,}"`). Columns without `"fmt"` (and without
  `"views"`) render via plain `str(value)`, unchanged from before either
  feature existed.
- `"views": [(label, callable(value) -> str), ...]` — several selectable
  display representations of the same raw value (e.g. bytes as commas /
  human-readable / raw). The active view is tracked per column index on the
  widget (`view_idx`, default position 0) and takes precedence over a plain
  `"fmt"` on the same column. Press `v` to cycle formats: if the currently
  sorted column has views, `v` cycles that column directly; otherwise, if
  any column has views, `v` opens a popup listing them (via
  `app.popup_list`) to pick which one to cycle; if no column has `"views"`,
  `v` is left unconsumed (returns `False`) so it doesn't swallow the key.
  When a non-default view is active, the column header shows the view's
  label after the title, e.g. `BYTES·human`.

### `DatePicker` — a date that is typed or picked

```python
DatePicker(x, y, w=14, date=None, out_fmt="%Y-%m-%d", on_change=None,
           fmt=None, time=None, parse=None)
# out_fmt: "%Y-%m-%d" | "%m/%d/%Y" | "epoch"
```

A one-line text field with a trailing `▾`. A date is typed in the form of the
language (`fmt.date`, or `fmt`) and read when the field is left or on `Enter`;
a text that is no date stays, in red, with the reason in `error`. `F4`,
`Alt+Down` or a click on `▾` opens a month calendar below the field. Inside the
calendar, `←/→` move a day, `↑/↓` move a week, `PgUp`/`PgDn` or a click on
`◂`/`▸` move a month (the day is clamped to the target month's length), `Home`
jumps to today, `Enter` accepts the highlighted day, `Esc` or a click outside
cancels, and clicking a day cell accepts it.

- `date` is a `datetime.date` or `None`; with `time="minutes"` or `"seconds"` a
  clock may follow, and `date` is a `datetime.datetime` once one was typed.
- `.value` returns the formatted string for the two strftime formats, or the
  int local epoch when `out_fmt == "epoch"`; without a date it returns `""`, or
  the text that `parse` accepted.
- `.epoch(end_of_day=False)` returns the int local-time epoch for the date —
  local midnight, or local end-of-day when `end_of_day=True`. Returns `None`
  when no date is set.
- `parse(text)` is asked about a text that is no date: `True` keeps it (`"7d"`),
  a date is taken in its place.

The calendar's date arithmetic lives in `console_ui.calendar_model` as pure,
stdlib-only functions (`cal_grid(year, month)`, `cal_move(date, key,
today=None)`, `read_date(text, form)`) so it is unit-testable without a
terminal. `App.popup_calendar` just drives them in a nested read-key loop,
exactly like `popup_list`.

## Layout: `Flex` and `Grid`

Every widget has absolute `x, y, w, h`. The two layout containers in
`widgets_layout` assign those for their children, at construction and again
whenever something they read has changed (a layout skips its work while a
record of what it read still holds; `Flex.layout_cache = False` lays out on every
draw, `Widget.layout_changed()` announces an in-place edit), so a page built from
them follows the terminal size with no `on_resize` code. Children are built with any coordinates; their size at
that moment is their *natural* size.

```python
from console_ui.widgets_layout import Flex, Grid

bar  = Flex(children=[Label(0, 0, "Search"), TextInput(0, 0), Button(0, 0, "&Go")], gap=1)
main = Flex(children=[ListBox(0, 0, items, w=22, h=3), Panel(0, 0, 4, 4, "Detail")],
            sizes=["auto", "1fr"], join=True)
app.add(Flex(orientation="v", children=[bar, main], sizes=[1, "1fr"], fill=True))
```

**Sizes.** One token per track, the same in `Flex.sizes`, `Grid.rows` and
`Grid.columns`:

| token | meaning |
|---|---|
| `12` | that many cells |
| `"auto"` | the natural size (Flex: the child's; Grid: the largest among the children alone in that track) |
| `"2fr"` | a weighted share of what the other tracks leave |
| `None` / no entry | `"1fr"` when the child may be resized along that axis, `"auto"` when it may not |

**What may be resized** is declared per widget class as `Widget.stretch`:
`"both"` (lists, tables, text views, panels, containers), `"w"` (one-row
inputs, gauges), `"h"`, or `"none"` (`Label`, `Button`, `Checkbox` and the
other content-sized widgets, which a layout moves but never resizes).
`Widget.min_wh` is the smallest `(w, h)` a layout may give a widget; below it
the child is left out (not drawn, not clickable, not in the focus ring) until
there is room again, and `fr` tracks hold out for it as long as they can, so
on a shrinking screen the first children survive.

**`Flex`** lays children out in a row (`orientation="h"`) or a column
(`"v"`): `gap`, `pad`, `mins`, `align` (`stretch|start|center|end`, across the
main axis), `justify` (`start|center|end|between`, along it when nothing
grows), optional `frame` / `title`, `add()` / `remove()` / `clear()`.

**`Grid`** places children in cells:

```python
Grid(columns=2, fill=True, pad=(1, 2), gap=(0, 1),
     children=[Label(0, 0, "Name"), TextInput(0, 0),
               Label(0, 0, "Email"), TextInput(0, 0)],
     variants=[(70, 0, {"columns": 4})])
```

`rows` / `columns` take a count or a list of tokens; `cells` gives each child
`[row, col]`, `[row, col, rowspan, colspan]`, `None` (next free cell, row by
row) or `False` (left out). `variants` is a list of `(min_w, min_h, {"rows":
…, "columns": …, "cells": …})`: the one with the largest minimums that the
inner size still meets replaces the base layout, so the base describes the
small screen.

**`fill=True`** makes a top-level layout take `App.page_rect()` (the screen
minus the chrome rows) on every draw. A `fill` layout on a `Tabs` page takes
the tab's content rect instead; in a `ScrollView` it takes the viewport's
width and the height it needs (so a long form scrolls); in a `Collapsible`
body it sits under the header at the section's width; inside another layout
the parent decides.

**`Flex(wrap=True)`** continues on a new line when the children do not fit:
a toolbar or a row of tags that reflows. Each child starts from its natural
size, an `fr` child takes what its own line has left, and each line is as
high as its tallest child.

**Content size.** `layout.natural()` is the `(w, h)` the children need and
`layout.height_for(width)` the rows needed at a width. A nested layout in an
`"auto"` track gets its content size; the default track for a nested layout
is still `"1fr"`.

**Clipping.** `Flex`, `Grid` and `SplitPane` draw each child clipped to its
own box (`Screen.push_clip` / `pop_clip`, or `with scr.clip(x, y, w, h):` in
your own container), so a child cannot paint over a neighbour.

**`join=True`** lets boxed neighbours share border lines: they overlap by one
cell and corners merge into `┬ ┴ ├ ┤ ┼`. A left box keeps its scrollbar on
the shared column, a lower box its title on the shared row.

Other containers take part through `widgets.place(widget, x, y, w, h)`, which
assigns a rect and calls the widget's `placed(dx, dy)`: `Tabs`,
`Collapsible` and `FieldRow` carry the widgets they own, `SplitPane` lays
out again. `python3 run_demo.py --page layout` shows all of it on one page.

## `Image`

```python
from console_ui.widgets_image import Image

app.add(Image(2, 2, 40, 12, source="logo.png", fit="contain"))
```

Draws a picture with half-block cells: one cell is two pixels, `▀` with the
top pixel as foreground and the bottom one as background, so a `w` x `h`
widget shows `w` x `2h` pixels. `source` is a path, the bytes of a picture
file, or an `imagefmt.Bitmap`; `set_source()` swaps it. A source that cannot
be read sets `.error` and is shown as text instead of raising.

| `fit` | |
|---|---|
| `contain` (default) | as large as fits, aspect kept, the rest in the `bg` role |
| `cover` | fills the rect, aspect kept, the overhang cropped |
| `stretch` | fills the rect, aspect ignored |
| `none` | one picture pixel per screen pixel |

`align` (`center|start|end`) places or crops on both axes. Transparent pixels
show the `bg` role; partly transparent ones are blended over its colour in
the current theme. `stretch = "both"`, so `Flex` and `Grid` resize it, and
the scaled picture is kept until the size, fit, alignment or source changes.

`mode` picks the grain: `half` (default, 1x2 pixels a cell, exact colours),
`quad` (2x2 pixels with quadrant blocks, two colours a cell) or `braille`
(2x4 dots, one colour). An animated GIF plays (`animate=True`): while it
plays the widget reports `animating` and the app repaints at
`App.ANIM_INTERVAL`, so each frame shows when its delay is over.
`Image.smooth = False` bounds the frame rate by `App.tick_interval`, as before.

With `fit="contain"` a picture zooms from 10 to 400 percent of the size at which
it fits (`zoom_step(1)`, `zoom_step(-1)`, `zoom_to(percent)`), and `pan(dx, dy)`
moves over one that is larger than the widget. The application binds the keys.

`protocol` picks who draws the pixels: `cells` (default, any terminal),
`kitty` or `sixel` (the terminal draws the picture itself, at full
resolution, over the widget's cells), or `auto`, which takes what
`App.graphics_protocol()` says: the first of what the terminal answered that it
has. `App.run()` asks it once in a process, in raw mode and before the first
frame: the kitty graphics query, the number of sixel colours, the cell size in
pixels and last the device attributes, where attribute 4 is sixel. That last
answer ends the wait, which is one second at most
(`keyboard.ANSWERS_DEADLINE`). What was not answered by then is not there, and
a later answer is kept out of the keys. `App.graphics_found` holds the result:
`engines` (best first, `"cells"` always last), `sixel_colours` and
`cell_pixels`. `CONUI_GRAPHICS` (`sixel`, `kitty` or `cells`) sets the choice by
hand, and `termgfx.tell(termgfx.parse_engine("sixel:256"))` before `run()` says
it for a program that knows; then nothing is asked. A program in a
`ShellTerminal` gets `cells`, because the emulator drops such pictures. Where no
terminal can be asked (`PipeTransport`, a test harness, the msvcrt keyboard
backend) the environment decides, as before: kitty where it names kitty, WezTerm
or Ghostty. The cell size of a sixel picture is `Image.cell_px` when you set
it, else what the terminal answered, else 10 by 20; `auto` also takes the tty's
own numbers (`termsize.cell_pixels()`). A sixel picture has a palette of its own,
as large as the terminal said (16 to 1024 colours, 256 when it did not say): a
picture with no more colours than that keeps them, any other one gets the median
cut of its colours and is dithered (Floyd-Steinberg). A large picture is sent in
squares of 2 x 2 pixels or more (`termgfx.sixel_grain`): above 4,000,000 pixels
with the accelerator, above 262,144 without it, and above an eighth of that while
an animation plays. While a dialog, menu, tooltip or toast is up the widget draws
with cells, because the terminal would put the picture on top. Run
`python3 run_demo.py --page pictures` to see what your terminal does with each.

`console_ui.imagefmt` does the decoding, all but the SVG with the standard library only:

| format | read |
|---|---|
| PNG | colour types 0/2/3/4/6, bit depths 1-16, palette, `tRNS`, all filters, interlaced or not |
| JPEG | baseline (8-bit, greyscale or YCbCr, any whole-number sampling, restart markers). **Progressive, CMYK and arithmetic-coded files are refused** with a message that says which |
| GIF | 87a / 89a, every frame (`load_frames`), transparency, disposal, interlace |
| BMP | uncompressed 24- and 32-bit |
| PNM | binary PGM / PPM |
| SVG | with the [optional module](#optional-svg-module); drawn anew at every size it is shown at, so it stays sharp |

plus `encode_png()`. Every failure is an `ImageError`; pictures over
`imagefmt.MAX_PIXELS` (16 million) and animations over `MAX_FRAMES` (4096)
are refused. A megapixel PNG decodes in 0.01-0.7 s depending on its row
filters, a megapixel JPEG in 1-2 s, and scaling to a screenful takes about
0.05 s; load larger pictures off the UI thread (`App.run_worker`) and hand
the `Bitmap` over. `python3 run_demo.py --page pictures` shows the fits and the modes.

## Hooks

All default to `None`; an app that sets none behaves and paints as before.

| hook | signature | when |
|---|---|---|
| `App.key_capture` | `f(app, key) -> key or None` | every key, before the app's own bindings (it sees `CTRL_Q` / `CTRL_C`; never `EOF` or the focus reports) |
| `App.mouse_capture` | `f(app, event) -> event or None` | every mouse tuple; not `RESIZE`, not `PASTE` |
| `Widget.key_capture` | `f(widget, key, app) -> key or None` | a real key press headed for the focused widget, before its `on_key` |
| `App.before_draw` | `f(app, screen)` | after the desktop and the menu bar, under the widgets |
| `App.after_draw` | `f(app, screen)` | last, over everything including a modal |
| `Widget.after_draw` | `f(widget, screen, app, focused)` | right after that widget's `draw()` |

A capture returns the event to let it through, another one to replace it, or
`None` to swallow it. Captures run in the main loop only: a modal dialog
reads its own events. Set `app.capture_modals = True` to have the two app
captures see a dialog's events too (app-wide hotkeys). While `before_draw` is set the widget draw cache is
bypassed, and a widget with `after_draw` is drawn for real every frame.

```python
def keys(app, key):
    if key == "F5":
        refresh(app)
        return None          # handled
    return key

app.key_capture = keys
```

A container that draws its own children calls `widgets.paint(child, scr, t,
app, focused)` instead of `child.draw(...)` so `after_draw` fires there too.

## Styled text: markup and ANSI

`console_ui.markup` turns text into *spans*, `(text, fg, bg, at)`, that
`Screen.text_spans` draws. Two sources:

```python
from console_ui import markup

Label(2, 2, "[accent]Name[-]: [danger::b]missing[-]", markup=True)

view = TextView(2, 4, 60, 12, markup=True, lines=["[success]ok[-]  built in 3 s"])
view.set_ansi(subprocess.run(cmd, capture_output=True, text=True).stdout)
```

**Inline tags** (`markup.parse`): `[fg]`, `[fg:bg]`, `[fg:bg:flags]`. A field is
a theme role (`accent`, `danger`, `winBg2`, ...) or `#rrggbb`; an empty field
keeps what is set and `-` puts it back to the default; flags are `b` bold,
`d` dim, `i` italic, `u` underline, `r` reverse, `s` strike; `[-]` resets
everything; `[[` is a literal `[`. Brackets that are not a valid tag (`[OK]`,
`list[0]`) stay text. Pass text you do not control through `markup.escape()`.

**ANSI** (`markup.from_ansi`): SGR colours (16, 256, 24-bit) and attributes
are kept. Every other escape sequence and every control character is
dropped, so command output cannot move the cursor, set the title or
otherwise drive the terminal. Tabs expand to the next multiple of eight.

`TextView(markup="tags" | "ansi")` wraps, scrolls sideways, searches and
highlights on the visible text. Helpers: `strip`, `escape`, `plain`, `wrap`
(breaks where the plain wrapper breaks), `cut`, `width`.

**Regions.** `[@id]` starts a named stretch of text and `[@]` ends it:

```python
view = TextView(2, 4, 60, 12, markup="tags", lines=[
    "Failed: [@job-17][danger]job 17[-][@], [@job-22][danger]job 22[-][@]"])
view.on_region = lambda rid, app: open_job(rid)     # ENTER, or a click on one
view.mark("job-17")                                 # drawn selected
view.scroll_to_region("job-22")
```

A region does not change how its text looks; style it with colour tags.
`region_ids()` lists the ids in reading order, `marked` holds the marked
ones, `region_at(lx, ly)` is the one at a widget-local position, and `]` /
`[` mark the next / previous region and scroll to it. A region on several
lines, or the same id used twice, is one region. `markup.parse_regions()`
returns `(spans, regions)` with each region as `(id, start, end)`; an id is
anything without brackets. Since 2.13.0 a literal `[@...]` in marked-up
text has to be written `[[@...]`.

## Markdown

```python
from console_ui.widgets_ext import MarkdownView

view = MarkdownView(2, 2, 70, 24, text=open("README.md", encoding="utf-8").read(),
                    title="README", on_link=lambda url, app: app.flash(url))
```

`MarkdownView` is a `TextView` (scrolling, `highlight` and `n`/`N` search,
frames) whose rows come from `console_ui.markdown.render(text, width)`. It
lays the text out again when its width changes.

Read: headings (`#` and underlined), paragraphs with forced breaks,
emphasis / strong / strike, code spans, backslash escapes and entities,
links (inline, reference, `<address>`, bare `http(s)://`), images (their
text, linked to the file), fenced and indented code (shown as written, long
lines broken), block quotes, bullet / numbered / task lists nested in each
other, rules, and tables (cells wrap when the table is wider than the
view). Not read: HTML (shown as text; comments are hidden, `<br>` breaks
the line), footnotes, definition lists.

Links are regions. `]` / `[` mark the next / previous link, ENTER or a
click follows it: a link to a heading of the same text (`[up](#the-heading)`,
GitHub-style anchors) scrolls there, every other link calls
`on_link(url, app)`. The view opens nothing itself. `links` lists the
addresses in order, `marked_link()` is the marked one, `headings` holds
`(level, text, row)` and `scroll_to_heading()` takes an index, the text or
the anchor.

Markdown usually comes from somewhere else, so the renderer holds three
things for any input: control characters never reach a row or an address
(not through an entity such as `&#27;` either); nesting is cut off
(`markdown.MAX_NEST` quotes and lists, `MAX_INLINE` emphasis and links);
and the time taken grows linearly with the text. `python3 run_demo.py --page text` shows it.

## Page designer

```
python -m console_ui.designer page.json           open, or start, a page
python -m console_ui.designer --check page.json   validate and exit (0 / 1)
```

A terminal application for building a page spec (`docs/spec-format.md`)
without writing its JSON. Four panes: the page as a tree, the widget kinds
(everything in `REGISTRY`, plugins included), a live preview, and the
properties of the selected node, taken from its class's `PROPS`.

| Key | Does |
|:----|:-----|
| Enter on a kind | add it at the selection: into a container or an empty place, else right after the selected widget |
| Del | remove the selected widget or tab page |
| Alt+↑ / Alt+↓ | move among siblings |
| Alt+← / Alt+→ | move out of the container / into the container before |
| F5 / F6 / F7 | copy / cut / paste |
| F8 | add a tab page |
| Ctrl+Z / Ctrl+Y | undo / redo (200 steps) |
| Ctrl+S / Ctrl+O | save / open |
| Ctrl+Q | quit; asks when there are unsaved changes |

There is no mouse placement. A page is built from `Flex` and `Grid`, which
place their children; a new page starts with a vertical `Flex` that fills
it. `Tabs`, `ScrollView` and `Collapsible` do not lay their children out,
so a new one starts with a filling `Flex` inside and what you add goes into
that. `x` / `y` / `w` / `h` can still be typed for a widget outside a
layout: in the preview row 1 is the first row of the page (row 0 is an
application's menu bar).

Properties: numbers, flags and choices have their own editors; text is
taken as typed (empty means none where none is the default); an action is
a name (`save` is stored as `"action:save"`); every other shape (lists,
sizes, cells, table columns) is typed as JSON and refused, with the reason,
when it does not parse. A value that parses but cannot be built shows the
error in the preview, and undo takes it back.

What the designer does not know about a file stays as it was: application
keys in the document, props a widget entry leaves out, `action:` names and
`@key` strings. Saving replaces the file in one step.

The preview builds the page from a copy with control characters removed,
and survives a widget that fails to build or to draw: the reason is shown
in place of the page.

The model is usable on its own:

```python
from console_ui.designer import Design

d = Design.load("page.json")            # a missing file starts a new page
row = d.add("button")                   # at d.selected; returns the new path
d.set_prop(row, "label", "&Save")       # "" or the reason it was refused
d.set_prop(row, "on_activate", "save")
d.save()
```

`Design` holds the document (`doc`), the selection (a path of keys into the
document, `()` for the page), `rows()` for the tree, `props(path)` for a
`PropertyGrid`, and `add`, `add_page`, `remove`, `move`, `indent`,
`outdent`, `copy`, `cut`, `paste`, `undo`, `redo`, `check`, `build`.
`designer.build_app(design)` gives the application without running it.

## `LineChart`

```python
from console_ui.widgets_data import LineChart

app.add(LineChart(2, 2, 60, 12, series=[cpu, memory], labels=["cpu", "mem"],
                  y_range=[0, 100]))
```

Lines on braille dots, 2 x 4 dots a cell, so a 60 x 12 chart plots 120 x 48
points. `series` is a list of values or a list of such lists; each line
takes the next colour role of `LineChart.ROLES`. `None` (or anything that
is not a finite number) is a gap. All lines share both scales: point `i`
of the longest series sits at `i / (n - 1)` of the width, and the value
axis spans the lowest to the highest value unless `y_range=[low, high]`
fixes an end (`None` there fits the data; values outside are drawn on the
edge). `axis=True` (default) writes the highest and lowest value in a
gutter on the left, `labels` adds a legend on the last row, and
`plot_rect()` is what is left for the lines. Assign `series` again to
update; the chart stretches both ways in a layout.

## Suspend, external programs and workers

```python
with app.suspend():                       # raw mode and mouse off
    subprocess.call([os.environ.get("EDITOR", "vi"), path])
# back: full repaint, a resize in between is picked up

code = app.run_external(["less", logfile])   # the same, returning the exit code
```

`suspend()` leaves the terminal exactly as quitting does and takes it again
on the way out, also when the body raises. Outside `run()` the body just
runs. `python3 run_demo.py --page system` suspends to an editor and to a shell.

```python
def load(worker, path):
    rows = []
    for i, row in enumerate(read(path)):
        if worker.cancelled:
            return None
        rows.append(row)
        worker.progress(i)
    return rows

w = app.run_worker(load, path, on_done=lambda rows, app: table.set_data(rows),
                   on_progress=lambda i, app: setattr(bar, "value", i))
w.cancel()
```

`run_worker(fn, *args, on_done, on_error, on_progress, **kwargs)` runs
`fn(worker, ...)` in a daemon thread. The three callbacks get `(value, app)`
and run on the loop thread, so they may touch widgets. Without `on_error` a
failure is flashed on the status bar and kept in `worker.error`. A cancelled
worker reports nothing; cancelling only sets `worker.cancelled`, the job
decides when to stop.

## Build your own widget

Subclass `Widget` and implement `draw`. Optionally override `on_key`,
`on_click`, `on_drag`, `on_release` and `on_wheel` — see **Mouse** below for
what each receives and when:

```python
from console_ui.widgets import Widget
from console_ui.screen import BOLD

class Counter(Widget):
    kind = "counter"
    def __init__(self, x, y):
        super().__init__(x, y, w=12, h=1)
        self.n = 0
    def draw(self, scr, theme, app, focused):
        br = "accent" if focused else "border"
        scr.text(self.x, self.y, "[ - ]", br, "winBg")
        scr.text_center(self.x + 5, self.y, 4, str(self.n), "inputFg", "inputBg",
                        BOLD if focused else 0)
        scr.text(self.x + 9, self.y, "[ + ]", br, "winBg")
    def on_key(self, key, app):
        if key in ("RIGHT", "+"): self.n += 1; return True
        if key in ("LEFT", "-"):  self.n -= 1; return True
        return False
```

Add it with `app.add(Counter(2, 2))` — focus, repaint and event routing are
handled for you. `on_drag` defaults to forwarding to `on_click`, so a widget
whose `on_click` is position-based is draggable without writing anything extra.

## Drawing API (`Screen`)

`put(x,y,ch,fg,bg,at)` · `text(...)` · `text_center` · `text_right` · `fill` ·
`hline` · `vline` · `box(x,y,w,h,fg,bg,style)` (`single`/`double`/`round`/`thick`)
· `box_divider` · `shadow`. Colors are role names resolved through the active
theme (e.g. `"accent"`, `"text"`, `"winBg"`, `"success"`), or any `#rrggbb`.

**Control characters are never drawn.** `put`, `text` (and what is built on
it: `text_spans`, `text_center`, `text_right`, `rule`), `fill`, `hline` and
`vline` replace every control character in what they are given: tab, line
feed, vertical tab, form feed and carriage return become a blank, the rest
of U+0000..U+001F, U+007F and U+0080..U+009F become `�` (U+FFFD; `?` in
plain mode). One character for one, so columns do not move. A widget can
therefore show a file name, a log line or a database value as it is: the
text cannot reach the terminal as an escape sequence. `console_ui.screen.
clean(s)` is the same replacement for your own use. `App.set_title()`
removes control characters from the title. What is *not* covered: cells you
assign yourself (`scr.ch[i] = ...`) and strings you hand to
`Transport.write()` or `Screen.graphic()`.

### Attribute flags

The `at` argument is a bitmask. All seven flags are exported from
`console_ui.screen` and re-exported from `console_ui`:

| flag | SGR | flag | SGR |
|---|---|---|---|
| `BOLD` | `1m` | `DIM` | `2m` |
| `UNDERLINE` | `4m` | `BLINK` | `5m` |
| `ITALIC` | `3m` | `STRIKE` | `9m` |
| `REVERSE` | `7m` | | |

OR them together — `scr.text(2, 2, "draft", "accent", "winBg", ITALIC | DIM)`.
Terminal support varies: bold, underline, reverse and dim are near-universal;
italic, blink and strike-through are the ones a given emulator may ignore.

### Shadows

Panels, menus and dialogs cast a shadow. By default it is translucent: what
lies under it stays readable in darkened colors. `app.shadow_style = "solid"`
paints it flat in the theme's `shadow` color instead, and `app.shadows = False`
turns panel shadows off. In the buffer a shadowed color is the role or hex name
behind a `~`; `screen.resolve_color(palette, color)` gives its RGB.

### Buffer helpers

- `Screen.mark_all_dirty()` — force the next `render()` to repaint every cell.
  Use it after mutating `scr.ch` / `scr.fg` / `scr.bg` / `scr.at` behind
  `put()`'s back.
- `Screen.display_width(s)` — the number of terminal columns `s` occupies,
  counting East-Asian wide/fullwidth characters as 2 and combining marks as 0.
  A pure helper, also importable as `console_ui.screen.display_width`; the
  widgets themselves still measure with `len()` (see **Notes**).

## Themes

```python
app.set_theme("turbovision")
```

Moving the highlight in the Theme… picker or in a `menus.theme_menu()` dropdown
previews that theme at once. Enter, Space or a click keeps it; ESC, a click
outside or switching to another menu puts the previous theme back. Your own menu
items preview too when they carry a `"theme": key` entry next to `"action"`.
`App.choose(title, items, sel=0, on_highlight=None)` offers the same hook for
other pickers.

Twenty-one bundled palettes, one JSON file per theme under `console_ui/themes/`, keyed
by filename stem:

| key | name | key | name |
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

The Theme menu and picker list them in `themes.ordered()` order: dark themes
first, then light ones, each group running around the color wheel by accent hue
(red, orange, yellow, green, cyan, blue, purple) with grey accents last. A theme
counts as light when black reads better than white on its `winBg`
(`themes.is_light`). Your own theme files are placed by the same rule. A menu
taller than the screen scrolls, with `▲`/`▼` on its border.

`cobalt-classic` is an older, bluer Cobalt, kept next to `cobalt`, which has
the yellow-accented Cobalt2 look.

Each file must define `name` plus exactly the 35 role keys in
`themes.ROLE_KEYS`, hex `#rgb` or `#rrggbb`. `load_theme()` validates a file
when it is read and raises `ValueError` naming the offending key — a malformed
theme fails at load rather than as a cryptic `hex_to_rgb` crash mid-render.
`themes.THEMES` is a lazy mapping, not a `dict`: the key list comes from the
directory listing and a theme file is read and validated the first time its key
is accessed, so a broken file raises on that first read, not when `console_ui`
is imported. `themes.validate_all()` reads every theme at once and returns the
keys.

Add your own by dropping a JSON file into `console_ui/themes/`, or point
`CONUI_THEMES_DIR` at a directory scanned after the bundled set; a matching
stem overrides the bundled theme.

## Localization

```python
app = App()                # CONUI_LANG if set, else en (OS locale ignored)
app = App(lang="auto")     # CONUI_LANG > LC_ALL > LC_MESSAGES > LANG > en
app.set_lang("hu")         # full repaint; menus.lang_menu() builds a menubar entry
```

String tables live under `console_ui/i18n/` (one flat JSON file per
language); page specs may use `"@key"` in place of literal text. See
`console_ui/i18n/README.md` and `tools/i18n_check.py` for details.

## System menu and help

Every app with a menu bar gets the `≡` menu for free, as its first menu: Help (F1),
Theme…, Language…, FPS counter (frames per second and frame time, shown left
of the screen size in the menu bar), Uncapped frame rate (`App.uncapped`: while
anything animates the loop paints without waiting and the counter counts every
composed frame, so it shows what drawing costs; uses a CPU core), About, Quit.
The demo takes `--fps` and `--no-cap` to start with them on.

Shortcuts work from anywhere: F12 toggles the FPS counter and Shift+F12 the
uncapped frame rate; the menu shows the key next to the item. Any key can be
assigned, or none (null), per item: `fps`, `uncapped`, `theme`, `language`,
`about`, in the config file's `keys` block (`%APPDATA%\conui\config.json`,
`~/.config/conui/config.json`, or `$CONUI_CONFIG`):

```json
{"keys": {"fps": "CTRL_K", "uncapped": "F11", "theme": "CTRL_T"}}
```

In code: `app.shortcuts = dict(App.SHORTCUTS, fps="CTRL_K")`. `App(system_menu=True)` shows it even without
other menus, `False` turns it off, `App.system_menu_items()` is overridable.

F1 (and `?` outside text inputs) calls `App.show_help()`: the focused
widget's `help`, else its `tooltip`, else the page's `Page.help`, else
`App.help`, else a generated key legend. Any of them may be a string
(`"@key"` allowed), a list of lines or `callable(widget, app)`; `help` is a
widget prop and survives page specs.

## Actions and keymaps

A command with a name is an **action** (`console_ui.actions`): id (`app.save`), label, handler, default keys, `enabled` / `checked` predicates, group, help. `App._dispatch`, the menu bar, the hotkey bar, the command palette, F1 help and the keys dialog read one table, `app.actions`, and one keymap, `app.keymap`, so a rebound key moves everywhere at once. Global actions run before the focused widget (ordered by `priority`, which reproduces the old dispatch order), widget actions are declared on the class with `@widget_action` and run from `Widget.on_key` through `run_key_action`, fallback actions (help, palette, arrow focus) run after the widget and its parents declined. A key the focused widget did not take bubbles to the widget actions of each parent in `app.focus_path()`.

```python
from console_ui import config

saved = []
app.config_name = "mytool"
app.actions.add("app.save", lambda target, app: saved.append("save"),
                keys=("CTRL_S",), label="&Save", group="file")
app.actions.add("app.save_as", lambda target, app: saved.append("save_as"),
                keys=("CTRL_K CTRL_S",), label="Save &as...", group="file")   # a chord
app.menubar = [("&File", [{"action": "app.save"}, {"action": "app.save_as"}])]
app.hotkeys = ["app.save", "app.quit"]          # a hotkey bar built from action ids

app._dispatch("CTRL_S")
app._dispatch("CTRL_K"); app._dispatch("CTRL_S")
assert saved == ["save", "save_as"]
```

Users rebind per application in the config file, `config.load(app="mytool")["keys"]`: `{"action.id" or "Kind:action.id": "KEY" | ["KEY", ...] | null}` (`null` unbinds; `Kind:` limits it to one widget class). `app.load_keys("mytool")` applies it, logs invalid entries and keys now bound twice; `app.keys_dialog()` (action `app.keys`) rebinds by pressing a key, shows conflicts and saves the block.

```python
import os, tempfile
path = os.path.join(tempfile.mkdtemp(), "config.json")
config.save({"keys": {"app.save": "F2", "app.save_as": None,
                      "ListBox:list.down": ["j", "DOWN"]}}, path, app="mytool")
assert app.load_keys("mytool", path=path) == []
app._dispatch("F2")
assert saved[-1] == "save" and app.action_keys("app.save") == ("F2",)
```

```json
{"apps": {"mytool": {"keys": {"app.save": "F2", "app.save_as": null,
                              "ListBox:list.down": ["j", "DOWN"]}}}}
```

The palette opens on `Ctrl+Shift+P` and `Alt+X` (`app.palette`, a fallback action: a menu accelerator or a widget that uses the key keeps it; Windows consoles cannot report `Ctrl+Shift+P`, `Keymap.unreachable("win32")` says so). `Ctrl+F12` opens the live inspector (`devtools.inspector`). The nine `keys` entries of the console_ui block (`quit`, `menu`, `help`, `copy`, `fps`, `uncapped`, `theme`, `language`, `about`), `quit_key`, `copy_key`, `menu_key`, `tooltip_key`, `macro_*_key` and `SHORTCUTS` still work and are folded into the keymap. Widgets of one kind of control share ids (`list.down`, `list.page_down`, `text.undo`, `tree.expand`), so one override rebinds every list. Guide: `docs/guide/en/programmer/actions-keymaps.md`.

## Draw cache (per-widget invalidation)

Every frame is composed from the desktop up, but a widget with
`cache_draw = True` is not drawn again while nothing it paints can have
changed: the cells it painted last time are written back and the frame is
byte-identical to a full redraw (a 60-row `DataTable` page composes in 0.22 ms
instead of 1.03 ms). A widget is redrawn when any attribute value changed
(plain assignment is noticed; re-assigning an equal value is not a change),
when `widget.invalidate()` is called, when its focus state or the palette
changed, or when any widget drawn earlier in the frame overlaps it. The page
layout, the desktop, the shadows or the widget list changing drops every cache.

`cache_draw` is **on** for `Label`, `Button`, `Checkbox`, `Toggle`, `Badge`,
`Slider`, `ProgressBar`, `Panel` and `Rule`, and **off** for everything else.
Turn it on for an instance (`table.cache_draw = True`) when its `draw()` is a
pure function of its own attributes, `focused` and the palette. Two rules:

- it must paint inside `cache_rect()` (default: its `x, y, w, h`; override it
  when the paint is sized by content, as `Label` and `Checkbox` do);
- an **in-place** change of a list or dict it holds (`table.rows[3][0] = "x"`,
  `items.append(...)`) is invisible: call `widget.invalidate()` afterwards, or
  assign a new list instead.

`app.widget_cache = False` turns the whole mechanism off. A widget that reads
other widgets or the app in `draw()` (`HelpPane`, form rows, containers) must
leave `cache_draw` off.

## Plain (ASCII) mode

`CONUI_PLAIN=1` (or `Screen.plain = True`) makes `Screen.render` write ASCII
for every chrome glyph the library draws, for terminals and fonts without
box-drawing or block characters (Linux console, serial, some SSH clients):
borders become `+ - |` (`=` for double), scrollbar and bar blocks `# . | _`,
arrows and markers `< > ^ v`, `✓ ✕ ⚠ ℹ` become `v x ! i`, `…` `~` and the
spinner cycles `| / - \`. Every replacement is one cell wide, so layout is
unchanged. Only the bytes written change: the buffer, hit-testing and tests see
the normal glyphs, and third-party widgets are covered too. Text content
(accented and CJK letters included) is left alone.

## Clipboard, title, bell and focus

**Clipboard.** Mouse tracking disables the terminal's own drag-selection, so
the runtime offers OSC 52: `App.copy(text)` writes
`ESC ] 52 ; c ; <base64> ESC \` through the transport (xterm with
`allowWindowOps`, kitty, WezTerm, foot, Alacritty, iTerm2, Windows Terminal
and tmux with `set-clipboard on` honour it, over SSH too since the local
terminal acts on it) and toasts "Copied N chars" (`clipboard.copied` in the
en/hu/de tables). Payloads over 100 KB are dropped. The key `App.copy_key`
(default `CTRL_INSERT`; `None` disables) copies the focused widget's
`copy_text()` when it has one — give your widget that method and it is
copyable. `console_ui.clipboard.copy(text, write=None)` is the bare
function.

**Title and bell.** `App.set_title("…")` sends OSC 2 (`SetConsoleTitleW` on
Windows); `App.bell()` sends BEL unless `CONUI_NO_BELL` is set.
`toast(text, role="error")` rings once and draws in the `danger` colour.

**Focus.** `App.focus_events = True` asks the terminal for focus reports
(`?1004h`); `FOCUS_IN` / `FOCUS_OUT` then keep `app.has_focus` current and
call `app.on_focus(app, has_focus)` when set — pause an animation, dim a
caret, stop polling while the window is in the background.

## Config file

`console_ui.config.load()` reads `$CONUI_CONFIG`, else
`~/.config/conui/config.json` (`$XDG_CONFIG_HOME` honoured;
`%APPDATA%\conui\config.json` on Windows), and returns a dict with only the
known keys; a missing or malformed file is `{}`. `App.apply_config(cfg)`
applies it:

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

`keys.quit` and `keys.menu` add to the built-ins (Ctrl+Q / Ctrl+C and F10
always work); `keys.help` sets `tooltip_key`, `keys.copy` sets `copy_key`.
The system menu's Theme… and Language… picks call `config.save_pref(key,
value)`, which rewrites the file *only if it already exists* — nothing is
ever created unasked; `config.save(cfg)` writes one explicitly.

```python
from console_ui import config
app = build()
app.apply_config(config.load())
app.run()
```

An application keeps its own settings in the same file under `"apps"`, one
block per name: `config.load(app="conmux")` returns that block unfiltered (`{}`
when absent), `config.save(cfg, app="conmux")` replaces it and keeps the rest.
`load()` and `save(cfg)` without `app` are as before.
The application's `"keys"` entry holds its key overrides by action id (`app.load_keys(name)`, see [Actions and keymaps](#actions-and-keymaps)); `"prompt": {"keys": ...}` rebinds the line editor of `console_ui.prompt`.

## Form & page extensions (`pages.py`, `forms.py`)

Two optional modules build on the base control set without modifying it:

- **`console_ui.pages`** — `Page` (`build(app) -> [Widget]`, `on_enter`,
  `on_leave` veto, `validate`) and `PageManager` (`goto` / `back` / `refresh` /
  `current`). PageManager swaps `App.widgets` / `focus_list` / `focus_idx`
  wholesale, giving you a navigation stack the flat App loop doesn't provide.
  Rebuild widgets from a model/state object in `build()` so `refresh()` can
  re-shape a page (e.g. show/hide dependent fields).
- **`console_ui.forms`** — `FieldRow` (a labelled, typed input built from a spec
  — `text` / `secret` / `int` / `path` / `bool` / `enum` — with a `.value`
  string accessor and an inline error line), `HelpPane` (non-focusable; calls
  `app.focused()` every draw so help *follows focus* with no focus-event API),
  `StatusLog` (a scrolling, color-coded activity log) and `LogPanel` (a bounded,
  tail-following `StatusLog`; `panel.handler(app)` is a `logging.Handler` that
  feeds it through `app.post()`, safe from any thread).

See `python3 run_demo.py --page forms` (`demo/features/forms.py`) for a runnable example, and
`tests/test_conui_forms.py` for how to drive them headlessly (stub `termios` /
`tty`, use a fake app, draw onto a `Screen` and assert cells — no `RawMode`).

## Extended widgets

The `console_ui.widgets_ext` module composes the base `Widget` API to provide
four additional controls for specialized text-search and list-browsing workflows:

### `TextView(x, y, w, h, lines=None, title=None, wrap=True, highlight=None)`

A scrollable, optionally word-wrapped text pager. `lines` is a list of logical
(unwrapped) lines. When `wrap=True`, lines are word-wrapped to fit the inner
width. `highlight` is either a list of substrings or a compiled regex
(``re.Pattern``) — matched characters are drawn with the "hotkey" role and bold.

**Key bindings:** `↑/↓` scroll · `PgUp/PgDn` page · `Home/End` jump · `n/N` find
next/previous.

### `Spinner(x, y, label="", role="accent")`

A non-focusable busy indicator that renders an animated frame while ``.active``
is True. Useful for indicating background work or network activity. Call ``.tick()``
to advance the animation frame (typically from `App.on_tick`).

**Key bindings:** None (non-focusable).

### `HighlightListBox(x, y, items, sel=0, w=26, h=6, on_select=None, on_activate=None, highlight=None, render=None)`

A ListBox variant with per-item highlighting and an optional `render` callable
for multi-role row composition. `on_select(index, app)` fires when arrow keys or
clicks change the selection. `on_activate(index, app)` is new and fires on ENTER.
`highlight` is a list of substrings (case-insensitive match). `render(item)` returns
a list of `(text, role)` tuples to draw differently-styled segments (e.g. a badge
and a title); when `render` is None, rows fall back to plain `str(item)`.

**Key bindings:** `↑/↓` select · `PgUp/PgDn` page · `Home/End` jump · `Enter`
activate.

### `SearchInput(x, y, w=22, value="", placeholder="", on_change=None, on_submit=None)`

A TextInput with ENTER-to-submit and change notification. `on_change(value, app)`
fires after any key that changes ``.value`` (typing, backspace, delete). 
`on_submit(value, app)` fires on ENTER (consumed, does not propagate).

**Key bindings:** Type to search · `Enter` submit.

## Widgets added by the framework pillars

- `TreeTable(x, y, w, h, cols, roots, children=None, cells=None, ...)` (`widgets_tree`): `Tree`'s expand and collapse with `Table` columns; virtual (100 000 rows scroll like 20), sorting inside each level, `tree.*` / `table.*` / `list.*` actions.
- `DiffView(x, y, w, h, a_lines, b_lines, mode="unified"|"split", context=3)` (`widgets_diff`): folded hunks, next / previous change, line numbers, word-level highlight, colours blended from `success` / `danger` / `warning` / `info`; `highlighter` hook.
- `Stepper` and `Wizard(x, y, w, h, steps, title, on_finish, on_cancel)` (`widgets_wizard`): per-step `validate(wizard) -> None | error`, Back keeps the entered values, `data` collected from named controls.
- `Desk(wins, memory=None, taskbar=True)` and `Window(key, title, child, spot, min_size, closable, resizable)` (`widgets_window`): overlapping windows with z-order, drag, resize, maximise, close, taskbar, geometry memory, `window.*` actions.
- `TextArea.highlighter` and `DiffView.highlighter`: `spans(index, text) -> [(start, end, role)]`, `style(role)`, `invalidate(index)`, optional `attach(get_line, line_count)`; `None` (the default) paints as before.
- `LoadingOverlay` and `app.loading(widget, text, progress, on_cancel)`: a busy layer over a widget or the page, spinner on a timer, input blocked underneath, safe from worker threads (`with app.loading(table, text="Fetching") as h: ... h.update(progress=0.5)`).
- Live inspector (`console_ui.devtools`, `Ctrl+F12`): widget tree, focus path, styles of the cells, recent events, timers and animations, actions with their keys and conflicts; `p` picks a widget with the mouse. `App.devtools = True` records events while the panel is closed.

```python
from console_ui.widgets_wizard import Wizard
from console_ui.widgets import Label, TextInput

email = TextInput(2, 0, w=20, value=""); email.name = "email"
wiz = app.add(Wizard(0, 0, 50, 12,
                     [("Account", email, lambda w: None if "@" in w.data["email"] else "Enter an address"),
                      ("Done", Label(0, 0, "Ready"))], title="Setup",
                     on_finish=lambda data, app: print(data)))
wiz.next(app)
assert wiz.index == 0 and wiz.error == "Enter an address"
```

**Hyperlinks (OSC 8).** `Screen.link(x, y, w, url)` makes the cells just drawn a link; `Label(link=url)`, `[link=url]text[/link]` in markup, `TextView(markup="tags")` and `MarkdownView` links use it. A Python pass after the render re-sends each painted span wrapped in `ESC ] 8 ; ; url ESC \` ... `ESC ] 8 ; ; ESC \`: the screen looks the same, the terminal makes it clickable; frames without links are byte-identical and the Rust renderer is unchanged. Off for `TERM=dumb`, `vt100`, `linux`, `screen*`, and with `CONUI_NO_LINKS=1`. Guide: `docs/guide/en/programmer/widgets-pillars.md`.

## Mouse

Wired end to end on both platforms. `read_key()` returns a 4-tuple
`(kind, x, y, btn)` where `kind` is one of `MOUSE_DOWN`, `MOUSE_UP`,
`MOUSE_DRAG`, `MOUSE_WHEEL_UP`, `MOUSE_WHEEL_DOWN` — plus `MOUSE_MOVE` when
hover is opted in, see below; coordinates are 0-based cells; `btn` is 0=left,
1=middle, 2=right, and `None` for wheel and for `MOUSE_MOVE`.

| event | routing |
|---|---|
| `MOUSE_DOWN` | menu bar first, then hit-test `self.widgets` in reverse; moves focus, takes the drag capture, calls `on_click(app, lx, ly)` — or `on_click(app, lx, ly, btn)` when the widget's `on_click` takes a fourth argument (inspected once per class) |
| `MOUSE_DRAG` | goes to the capture holder, never a fresh hit-test — the pointer may leave the widget mid-drag; calls `on_drag(app, lx, ly)` |
| `MOUSE_UP` | goes to the capture holder, releases it, calls `on_release(app, lx, ly)` |
| wheel | hit-test under the cursor, calls `on_wheel(d, app)`, `d` = -1 up / +1 down |
| `MOUSE_MOVE` | records the position and stops — no hit-test, no focus change, no drag capture, no double-click seed |

`lx`/`ly` are widget-local. During a drag they can fall outside the widget's own
bounds; that is deliberate and is what makes `Slider` track the pointer past the
end of its trough.

**Modifier keys on mouse events.** A terminal in SGR mouse mode reports Shift,
Alt and Ctrl held during a click. On the POSIX input path such an event is a
`keyboard.MouseEvent`, a subclass of the 4-tuple (it compares equal to and
unpacks like a plain one) with `.mods`, a bit set of `MOD_SHIFT`, `MOD_ALT` and
`MOD_CTRL`; an event without modifiers is still a plain tuple. Read it with
`getattr(ev, "mods", 0)`. `keyboard_win` reports no modifiers. conmux uses it for
Ctrl+click on a link.

`Widget.on_drag` is a no-op by default (a drag must not re-fire `on_click` on
every motion report); widgets with drag semantics (`Slider`, `ListBox`,
`Table`, `TextInput` selection, scrollbar thumbs, `Table` column edges)
override it.

Double-click is activation: a second left click on the same widget within 0.4 s
(`App.DOUBLE_CLICK_SECS`) synthesizes an `ENTER` on it, so Button / ListBox /
Select / Table activate for free. The first click still fires its `on_click`
immediately — nothing is delayed waiting for a possible second. Triples do not
chain. Timing is app-side (`time.monotonic`); the parsers stay stateless.

Overlays handle the mouse too: `popup_list` selects the row under the cursor,
dismisses on a click outside, and scrolls on the wheel; `message_box` returns
the button you click; the menu bar opens, switches and closes on clicks.

**Right-click.** A `MOUSE_DOWN` with `btn == 2` on a widget that defines
`context_menu(app, lx, ly)` and gets a non-empty list back opens that list as
a `popup_list` at the pointer and runs the pick; the click is then consumed
(no `on_click`). Items are menu-style dicts (`{"label": "&Copy", "action":
fn}`), `(label, callable)` pairs or plain strings; actions are called with
the app. An empty list, or no hook, forwards the click as usual.

`python3 tools/mouse_probe.py` dumps raw events. If you see `MOUSE_DOWN`/`MOUSE_UP`
but never `MOUSE_DRAG` while holding and moving, the terminal is not honoring
`?1002h`.

### Hover (`MOUSE_MOVE`) — opt-in

Pointer motion with *no* button held is off by default and has to be asked for:

```python
app = App(theme="syard")
app.hover = True        # or a subclass attribute
app.run()
```

`App.run()` passes it through to `keyboard.RawMode(hover=True)`, which requests
any-event tracking (`?1003h`) instead of button-event tracking (`?1002h`) on
POSIX, and flips the module switch (`keyboard_win.set_hover`) that lets the
Windows console backend surface motion records on Windows. `RawMode.__exit__`
always releases `?1002l`, `?1003l` and `?1000l`, so the terminal is left clean
however it was entered. With the default `hover = False` the bytes written to
the terminal are byte-for-byte what they have always been.

`app.hover = "auto"` is on locally and off when `SSH_CONNECTION` or `SSH_CLIENT`
is set. It is opt-in because `?1003h` sends a report for every cell the pointer crosses,
which floods a slow SSH link. Consecutive `MOUSE_MOVE` events are coalesced to
the latest one in the input pump (as `MOUSE_DRAG` already was), so a fast sweep
costs one event per frame rather than one per cell.

Today the App only records the position — `app._mouse` is
`(x, y, time.monotonic())` from the most recent `MOUSE_MOVE`, or `None`. There
is no tooltip or hover-highlight UI yet; this is the plumbing it will be built
on. Widgets that want hover now can read `app._mouse` in `draw()`.

## Platform backends

| | Unix | Windows |
|---|---|---|
| module | `keyboard.py` | `keyboard_win.py` |
| mechanism | `termios`/`tty` raw mode, `select`, `os.read` | `ReadConsoleInputW` + `WaitForSingleObject` |
| mouse | SGR mouse, `?1002h` (`?1003h` with `hover`) + `?1006h` | native `MOUSE_EVENT` records |
| keys | escape-sequence parser | `dwControlKeyState` + virtual-key table |
| resize | `SIGWINCH` → flag → `console_ui.termsize.get_terminal_size()` | `WINDOW_BUFFER_SIZE_EVENT` → `("RESIZE", cols, rows, None)` |

`keyboard.py` branches on `sys.platform` at import and re-exports `RawMode`,
`read_key` and `pump_input` from `keyboard_win` on Windows, so nothing above the
keyboard layer has a platform branch.

### Resize

Terminal resizes arrive as a signal rather than a poll. On POSIX `App.run()`
arms a `SIGWINCH` handler that only sets a flag; the actual resize is applied on
the loop thread. On Windows the console backend turns `WINDOW_BUFFER_SIZE_EVENT`
records into a `("RESIZE", cols, rows, None)` 4-tuple that comes out of
`read_key()`/`pump_input()` alongside keys and mouse events, and the App handles
it exactly like a `SIGWINCH`. An idle tick still polls the size as a fallback for
hosts with neither (the `msvcrt` backend, exotic terminals). Either way the
buffer is resized, `App.on_resize(app)` fires — unless a modal overlay is up, in
which case the page must not be rebuilt mid-dialog — and the next frame is a
full repaint.

### ESC latency

A bare `ESCAPE` can only be told apart from the first byte of an escape sequence
by waiting for a second byte. `keyboard.ESC_TIMEOUT` is how long (seconds,
default `0.03`). `read_key` reads the module global at call time, so it can be
raised for a laggy link either in code (`keyboard.ESC_TIMEOUT = 0.1`) or via the
environment:

```sh
CONUI_ESC_TIMEOUT=0.1 python3 run_demo.py
```

Unset, unparseable, negative and non-finite values fall back to the 30 ms
default. Raise it if `Esc` is being swallowed or arrow keys arrive as stray
letters over a slow SSH link; lower it if `Esc` feels sluggish on a local
terminal.

### Key names and paste

`on_key(key, app)` receives a plain string. Printable characters come through
as themselves (`"a"`, `"é"`, `"€"`); everything else is a name:

| Keys | Names |
|---|---|
| editing | `ENTER` `TAB` `BACKTAB` (Shift+Tab) `BACKSPACE` `DELETE` `INSERT` `ESCAPE` |
| cursor | `UP` `DOWN` `LEFT` `RIGHT` `HOME` `END` `PGUP` `PGDN` |
| function | `F1` … `F12` |
| control | `CTRL_A` … `CTRL_Z` (`CTRL_C` is always delivered, never a signal) |
| alt | `ALT_a` … (Alt + letter, lower-case) |
| modified | a cursor, editing or function key prefixed with the held modifiers in the fixed order **CTRL, ALT, SHIFT**: `CTRL_RIGHT`, `SHIFT_UP`, `ALT_HOME`, `CTRL_SHIFT_RIGHT`, `CTRL_PGUP`, `SHIFT_DELETE`, `CTRL_F1`, `SHIFT_F11`, `SHIFT_ENTER` |
| end of input | `EOF`, once, when stdin is closed or the tty hangs up |
| unparsed | `UNKNOWN` |

The spellings are the same on Unix (CSI modifier parameters, kitty CSI u) and
Windows (`dwControlKeyState`), so an app never branches on platform. Mouse and
resize events are 4-tuples (see **Mouse** and **Resize**).

kitty keyboard protocol (CSI u) sequences are always decoded — `SHIFT_ENTER`,
`CTRL_TAB`, `CTRL_ENTER`, `ALT_ESCAPE` and Ctrl/Alt + any character — but the
terminal is only asked to send them with `RawMode(kitty=True)`, which pushes
the protocol's disambiguate flag on enter and pops it on exit.

**Bracketed paste.** With `RawMode(paste=True)` the terminal is asked for
bracketed paste (`?2004h`) and the decoder delivers a paste as *one* event,
the 2-tuple `("PASTE", text)`, with CR / CRLF normalised to `"\n"` — instead
of one key per character and `ENTER` per newline. Decoding of the paste
markers is always on; only the request is opt-in, so the default enter
sequence is unchanged. The Windows console backend accepts `paste=` for
parity but reads native key records, so pastes arrive there as keys.

**How `App` routes them.** `EOF` quits. `("PASTE", text)` goes to the
focused widget's `on_paste(text, app)` when it has one and returns truthy;
otherwise every character is fed through `on_key` as typed (`"\n"` as
`ENTER`, `"\t"` as `TAB`, other control characters dropped). `SHIFT_TAB` is
treated exactly like `BACKTAB`. `FOCUS_IN` / `FOCUS_OUT` (see **Clipboard,
title, bell and focus**) update `app.has_focus` and never reach widgets.
Any other `CTRL_*` / `ALT_*` name reaches the focused widget first and then
the app's own key handling, as before. `App.paste = True` asks the terminal
for bracketed paste (the request stays off by default so the enter bytes are
unchanged).

The Windows console backend clears `ENABLE_QUICK_EDIT_MODE` (conhost's
text-selection otherwise swallows every click), which requires
`ENABLE_EXTENDED_FLAGS` in the same `SetConsoleMode` call, and deliberately does
*not* set `ENABLE_VIRTUAL_TERMINAL_INPUT` — it wants native records, not
VT-encoded input. `ENABLE_PROCESSED_INPUT` is cleared so Ctrl+C arrives as an
ordinary key event.

A keyboard-only `msvcrt` fallback ships alongside it. It is selected
automatically if the console backend cannot arm the console, or explicitly with
`CONUI_WIN_BACKEND=msvcrt`. Running with no console attached raises
`OSError("stdin/stdout is not a console")` from `RawMode.__enter__` rather than
hanging — catch it and exit with a message.

## The event loop

One pass of `App.run()` is: pump a batch of input, run posted work and
`on_tick()`, dispatch every event in the batch, then present at most one frame.

```
read_events(first_timeout=tick_interval) → post()ed work → on_tick()
  → tooltip / toast timers → dispatch each event → present
```

The order inside a pass is fixed: `post()` / `inject()` work runs first (so an
injected event is dispatched ahead of what the terminal delivered in the same
read), `on_tick()` sees the state those left, and events are dispatched after
the tick, so a tick never runs between two events of one batch. An empty batch
(the idle tick) skips the dispatch but still ticks and polls the terminal size
(once a second while a `SIGWINCH` handler is installed, `App.RESIZE_POLL`), and
paints as `idle_repaint` says: always for `True`, never for `False`, only when
something changed for `"auto"`. A wake-up caused by `post()` / `inject()`
is never counted as a dead stdin.

**`App.inject(*events)`** queues synthetic input (key names, mouse and `PASTE`
tuples) as if typed. It is thread-safe, works before `run()` and from inside a
handler, and an open modal receives the events like any others.

**Macros.** `app.start_macro()` records every event dispatched from then on
(main loop and dialogs; pointer motion, resizes and focus reports are left out)
and `app.stop_macro()` returns the list, also kept as `app.macro`.
`app.play_macro(events=None, interval=0.0)` replays it through `inject`
(`interval` > 0 spaces the events out from a daemon thread).
`App.save_macro(path, events)` / `App.load_macro(path)` use JSON. Set
`app.macro_record_key` / `app.macro_play_key` (for example `"F8"` / `"F9"`) for
hotkeys; the recording key that ends a macro is not part of it. Mouse events
carry absolute cells, so a macro belongs to one layout.

**`await app.run_async()`** is `run()` for an asyncio program. Only the blocking
input read runs in the default executor; callbacks, `on_tick` and posted
functions stay on the event-loop thread, so they can start tasks or touch loop-
bound objects. `post()`, `inject()` and `quit()` wake the read at once, and
cancelling the task quits the app and restores the terminal. A modal dialog
opened by a callback still runs its own blocking loop (the event loop pauses
while it is open).

**Python versions.** `console_ui` supports Python 3.9 and newer
(`console_ui.MIN_PYTHON`, `requires-python` in `pyproject.toml`); importing it on
an older interpreter raises an `ImportError` that says so.
`tests/test_python_floor.py` parses every source with the 3.9 grammar and scans
for newer stdlib calls.

**Batched input.** `keyboard.pump_input(fd=None, first_timeout=None)` blocks for
the first event exactly like `read_key(timeout=...)`, then drains everything
already buffered without blocking (up to `keyboard.PUMP_MAX`, 64, reads). It
returns a list — empty on timeout — of the same key names and tuples `read_key`
yields, with consecutive `MOUSE_DRAG` / `MOUSE_MOVE` events coalesced to the
last one. A held key, a paste, or a laggy SSH link catching up is therefore
handled in one pass and painted **once** instead of once per event. Wheel
events are deliberately *not* coalesced — every notch is one scroll step.

**Invalidate / present.** Drawing and presenting are split:

- `App.invalidate()` marks the frame stale. It is cheap (it sets a flag) and
  safe enough to call from a worker thread.
- `App.repaint()` is the immediate path — draws every layer and writes the
  frame now, unconditionally.
- The loop goes through `_present_if_needed()`, which paints only when
  something asked for it, and applies the frame-rate cap.

**`App.fps`** (default 30) is a soft cap applied *only* to frames that follow
input: when a batch produced events, the next paint is spaced at least `1/fps`
from the last one, so a held arrow key or a fast drag accumulates into the next
batch rather than producing a frame per event. The loop does not sleep for the
cap: the frame stays owed, the next input read waits at most until it is due, and
input arriving meanwhile joins it (`App.pace = False` sleeps, as before). An idle
tick is never delayed — set `fps = 0` to disable the cap entirely. While a link
is slow, `App.pace` also spaces animation frames from the measured write time,
and input already waiting is read before an animation frame is composed.

## Event sources and timers

`app.add_reader(fd, callback, *args)` runs `callback(*args)` on the loop thread
whenever `fd` (an int or an object with `fileno()`) is readable;
`app.remove_reader(fd)` stops it (True when it was watched; call it before
closing the descriptor). On POSIX the input read selects on the descriptors
with the terminal: no thread, no polling, no wake-up while they are quiet.
Callbacks run before `post()`ed work and before the input batch. A callback
that changes the picture calls `invalidate()`; that frame is paced like one
that follows input (the first after a quiet interval at once, then at most
`fps` a second). Where the transport cannot wait on descriptors (Windows,
`PipeTransport`) a daemon thread per descriptor wakes the loop and the callback
still runs on the loop thread; on Windows only sockets qualify (`ValueError`
otherwise).

`app.call_later(secs, fn, *args)` and `app.call_every(secs, fn, *args)` return
a `TimerHandle` (`cancel()`, `cancelled`, `when`). The input read waits no
longer than the earliest timer, so an app with timers and nothing else wakes
only when one is due. `call_every` keeps its due times (no drift) and skips
runs a stalled loop missed. Timers run after the readers and before posted
work; modal loops run them too.

`app.invalidate(now=True)` marks the frame stale like `invalidate()` and also
exempts that one frame from the `fps` cap. It is for the frame that answers the
user's own input and arrives through a reader (the echo of a key that a server
acknowledges, in a multiplexer client): call it at most once per input event,
so the frame rate stays bounded by `fps` plus the input rate. conmux's real
client measured a key echo of 18 ms before this and 2 ms after (idle, p50).

## Timers and animation

`app.set_timeout(secs, fn, *args)` and `app.set_interval(secs, fn, *args)` are `call_later` / `call_every`; `app.debounce(secs, fn)` runs `fn` once, `secs` after its last call; `app.throttle(secs, fn, leading=True, trailing=True)` runs it at most once per `secs`. All run on the loop thread and are safe to call from any thread. `app.animate(target, attr, to, duration=0.3, easing="out_cubic", start=None, on_step=None, on_done=None, fmt=None)` moves a number, a `"#rrggbb"` colour or a tuple of numbers and returns an `Animation` (`cancel()`, `finish()`, `done`); without `attr` it drives `on_step(value)`. Easing functions are in `console_ui.easing` (`linear`, `in_quad`, `out_quad`, `in_out_quad`, `in_cubic`, `out_cubic`, `in_out_cubic`, `out_back`, `out_elastic`, `out_bounce`, `steps(n)`).

```python
from console_ui.widgets import ProgressBar

bar = app.add(ProgressBar(0, 0, value=0, w=30))
search = app.debounce(0.1, lambda text: print("search", text))
search("a"); search("ab")                       # one call, 0.1 s after the last
app.animate(None, start=0, to=100, duration=0.3, on_step=lambda v: setattr(bar, "value", v))
app.call_later(0.5, app.quit)
app.run()
assert bar.value == 100
```

Frames come only while an animation runs (`App.ANIM_INTERVAL`, 0.03 s; 10 frames for 0.3 s, measured). `app.tick_interval = None` is the opt-in for an idle app that makes no wake-up at all: the read blocks until input, `post()`, a reader descriptor, a resize or the next due timer, tooltip, toast, caret flip or FPS refresh. Measured over 60 s idle: 0 passes and 0.0 CPU s on PipeTransport and on a real PTY, against 4.9 passes a second with the default 0.2 s tick. A worker thread that changes a widget must then use `app.post(fn)` or `app.invalidate()`; the idle tick no longer paints for it. On Windows timer waits round to the 15.6 ms system timer (call_later chains are 13 ms late at p50 and 29 ms at p99, against 0.15 and 0.25 ms on Linux); console_ui does not raise the system timer resolution. Guide: `docs/guide/en/programmer/timers-animation.md`.

## Events and watchable state

`widget.emit(message)` delivers a `Message` (`console_ui.events`) to the widget, each parent and the app; handlers come from `obj.on(name, fn)` (`fn(msg, app)`) and from methods `on_<name>(self, msg, app)`; `msg.stop()` ends the trip. Standard messages: `Changed(attr, old, new)`, `Activated`, `Selected`, `Submitted`, `FocusChanged`. `app.post_message(msg)` queues one from another thread. The callbacks `on_change`, `on_select`, `on_activate` fire as before.

Watchable attributes (`console_ui.reactive`): `class W(Widget): count = reactive(0)`, `watch(obj, "count", fn)` with `fn(obj, attr, old, new)`; the built-in values (`TextInput.value`, `TextArea.text`, `Checkbox.checked`, `Toggle.on`, `RadioGroup.sel`, `Select.sel`, `ListBox.sel`, `Slider.value`, `SpinBox.value`, `DatePicker.date`, `MaskedInput.value`, `CheckList.checked`, `CheckTable.checked_rows`) emit `Changed`. With nobody listening a write pays one global read. `ChangeTracker(container, app, on_dirty=...)` gives a form "unsaved changes" with no per-field wiring: `dirty`, `changed_fields()`, `reset()`, `revert()`; typing a value back clears it.

```python
from console_ui.reactive import ChangeTracker
from console_ui.widgets import Checkbox, TextInput
from console_ui.widgets_layout import Flex

name = TextInput(0, 0, w=20, value="Ada"); name.name = "name"
admin = Checkbox(0, 1, "Admin", checked=False); admin.name = "admin"
form = app.add(Flex(orientation="v", fill=True, children=[name, admin]))
form.on("changed", lambda msg, app: print(msg.sender.name, msg.old, "->", msg.new))
tracker = ChangeTracker(form, app, on_dirty=lambda dirty: print("dirty:", dirty))
name.value = "Grace"
assert tracker.dirty and [f.name for f in tracker.changed_fields()] == ["name"]
name.value = "Ada"
assert not tracker.dirty
```

Guide: `docs/guide/en/programmer/events-state.md`.

## Menus without a menu row, `open_menubar`

`app.open_menubar(index=0)` opens the menu bar on menu `index` and runs it
until a pick or Escape (F10, `App.menu_key` and Alt+letter call it). With
`chrome="none"` (or before the first frame) the bar is drawn over row 0 only
while a menu is open. No menus: nothing happens.

## Cursor shape

`Screen.cursor_shape` is None (send nothing; the terminal keeps its own) or a
DECSCUSR shape 0-6 (0 default, 1/2 blinking/steady block, 3/4 underline, 5/6
bar). It is sent as `CSI Ps SP q` with the hardware cursor when it changes and
reset when the app leaves the terminal, in the Python and the Rust renderer.

## Terminal stack

Modules for running programs inside an app. The headless ones load no UI
module: `import console_ui` imports only `_lazy`; names such as `App`, `Screen`
and `widgets` resolve on first access (PEP 562), so `import console_ui.vt`
loads `vt`, `vt_parser`, `vt_history`, `screen` and `_accel` and nothing of
`app`, `widgets`, `menus`, `forms`, `themes`, `i18n`, `transport`, `keyboard`.
`import console_ui.ptyproc`, `keyenc` or `cellcodec` load the module alone.
Full reference: `docs/guide/en/programmer/terminal.md`.

**`ptyproc`** (POSIX, standard library only). `spawn(argv, cols=80, rows=24,
env=None, cwd=None) -> (pid, master_fd)`: PTY, fork, `setsid`, controlling
terminal, exec. A failure before the program runs raises `OSError` here. The
master is blocking; `os.set_blocking(fd, False)` and drain to `EAGAIN`; `EIO`
on read is the end of output; the caller reaps with `os.waitpid`.
`set_size(fd, cols, rows)` (SIGWINCH), `get_size(fd)`, `echo_off(fd)` (True at
a password prompt). Every function raises `OSError` on Windows.

**`keyenc`**. `encode_key(name, modes)`, `encode_mouse(ev, modes)`,
`encode_paste(text, modes)`, `encode_focus(gained, modes)` return the bytes for
the program's current modes (`keyenc.Modes`, or any object with its attribute
names, such as `Vt.modes`): application cursor keys, keypad, bracketed paste
(`ESC [ 201 ~` is removed from pasted text), mouse 9/1000/1002/1003 with or
without SGR, focus 1004, kitty keyboard flags. A key with no encoding gives
`b""`. Legacy-mode lossiness (Ctrl+I is Tab, Alt+A is `ESC A`) is listed in the
module docstring.

**`vt`**. `Vt(cols, rows, history_limit=10000, ..., on_reply=None,
on_clipboard=None)`: `feed(data)` (bytes cut anywhere, never raises),
`resize(cols, rows)` (no reflow; cut cells survive until overwritten), `gen`,
`top`, `epoch`, `rows_since(gen)`, `row(y, palette=None, default_bg=None) ->
(ch, fg, bg, at)` in `Screen` vocabulary, `cursor() -> (x, y, visible,
shape)`, `modes`, `title`, `cwd`, OSC 133 `marks`, scrollback by absolute line
number (`history_first`, `history_rows`, `history_text`, `lines`),
`snapshot()` / `restore()`. `on_reply(bytes)` carries the answers to DA1, DA2,
DSR, DECRQM, XTVERSION and colour queries; write them to the PTY. Emulated:
what `TERM=xterm-256color` promises (a test walks every string capability of
that terminfo entry), 16/256/truecolor SGR, scroll regions, alternate screen,
mouse, paste, focus and synchronized-output modes, OSC 0/2/7/8/52 (write only)/
133. Not emulated: DECSLRM left/right margins, DECCOLM (accepted, width does
not change), sixel and kitty graphics (dropped). Never answered, so program
text cannot be typed back into a shell: title report `CSI 21 t`, DECRQSS, an
OSC 52 read, ENQ. WSL, Python 3.9.21, 200x60, best of 5: plain text 108.1 MB/s
(64 KiB chunks), 20.5 MB/s (1 230-byte chunks); coloured log 12.2; vim scroll
17.3; full-screen repaints 13.3; `ls --color` 10.3; unicode 3.0
(`python3 -m tests.bench.vt`).

**`cellcodec`**. Byte format for cell rows (frames, keyframes, recordings);
`Mirror` decodes, `screen_table` / `expand_row` map to `Screen` vocabulary.
Specified in `docs/cellcodec.md`.

**`TerminalView`, `GridSource`, `MirrorSource`** (`widgets_term.py`).
`TerminalView(x, y, w, h, source, sink=None, fg="text", bg="winBg")` draws a
source: `cols`, `rows`, `row(y)`, `cursor()`, `gen`, `top`, `epoch`, optional
`rows_since(gen)`, `history`, `history_row(line)`. It redraws only the rows the
source reports. While focused it passes keys, pastes and mouse events to
`sink(event)` (True = taken); events the sink leaves select text and scroll
history; Shift+PgUp enters copy mode; `view.capture` as `App.key_capture`
gives the view Tab, F10, Alt+letters, Ctrl+C and Ctrl+Q (`pass_keys` still go
to the app). `MirrorSource(mirror)` and `widgets_localterm.VtSource(vt)` are
sources.

**`LocalTerminal`** (`widgets_localterm.py`, POSIX; `OSError` on Windows, the
module imports everywhere). `LocalTerminal(app, argv=None, x=0, y=0, w=80,
h=24, env=None, cwd=None, on_exit=None, on_title=None, history_limit=10000,
palette=None, fg="text", bg="winBg", kill_after=1.0, clipboard=False)`;
attributes `view`, `vt`, `source`, `pid`, `fd`, `status`, `closed`, `reaped`,
`running`, `title`; methods `write(data)`, `send_key(name)`, `paste(text)`,
`resize(cols, rows)`, `retheme()`, `close()`. Child environment: a copy of
`os.environ` plus `TERM=xterm-256color`, `COLORTERM=truecolor`, then `env`.
`on_exit(status)` gets the exit code, `-N` for signal N. `close()` sends
SIGHUP, reaps, and sends SIGKILL after `kill_after` seconds, on the app's
timers.

```python
from console_ui import App
from console_ui.widgets_layout import Flex
from console_ui.widgets_localterm import LocalTerminal

app = App()
term = LocalTerminal(app, ["bash"], on_exit=lambda status: app.quit())
term.view.pass_keys = ("F10",)          # every other key goes to bash
app.key_capture = term.view.capture
app.add(Flex(orientation="v", children=[term.view], fill=True))
try:
    app.run()
finally:
    term.close()                        # hang up and reap before leaving
```

Verified: scripted runs of `sh -c` programs, bash, vim (insert, `:wq`, file
checked) and less through a `PipeTransport` (`tests/test_conui_localterm.py`).
Not verified by the author: use in a real terminal with a real keyboard and
mouse. The demo's Shell page is `python3 run_demo.py --page terminal`.

**PTY drain (Rust core).** `console_ui_core.pty_drain(fd, budget, chunk=65536)`
and `pty_drain_wait(fd, wake_fd, timeout_ms, budget, chunk=65536)` read a PTY
until `EAGAIN`, end of file or a byte budget with the GIL released for the
whole loop and return `(bytes, state, reads)`: one call where a Python loop
takes one GIL round trip per read (about 1.2 KB each). Unix only; `CORE_ABI`
is unchanged and an older core lacks the names. conmux uses them for the reader
of a pane that floods and falls back to its own Python loop; an app that reads
a PTY itself can test `getattr(console_ui._accel.core, "pty_drain", None)`.

**Rust emulator.** With the core installed (`CORE_ABI` 4), `console_ui.vt.Vt`
is the Rust emulator (`console_ui_core.VtCore`) and `console_ui.vt.PyVt` is the
pure-Python reference; both have the surface described above, and a
differential fuzz holds them equal (0 mismatches over 10^6 random chunks, on
WSL and on Windows). What differs: rows, `modes` and other internals are copies
(writing to them changes nothing), `rows_since` over all rows of a 60-row pane
costs 73 us against 1.5 us in Python, and callbacks must not call back into the
pane. Offline feed on WSL (200x60, load 5 to 6), Python then Rust: plain text
101 then 345 MB/s, coloured log 10 then 250, vim scroll 17 then 435.

## File widgets

Widgets that never hold a whole file list or a whole file, written for the
conmux file manager and usable on their own. They are pure code, so they run on
Windows too; `bytesource`, `editbuf` and `syntax` import no UI module.

**`FileList` and `FilePanels`** (`widgets_files.py`). `FileList(x, y, w, h,
source=None, title="", view="full", sort="name", ...)` is one Far-style panel: a
double frame around a virtual list that draws only the rows it shows, taken
from a *row source* (`count()`, `row(i) -> (name, size, mtime, mode, flags)` or
`None` while a row has not arrived, and optional `want`, `sort`, `index_of`,
`find_prefix`, `names_matching`, `totals`, `gen`, `epoch`, and `set_sizes` for
sizes of folders the app counted). A source of a
million rows costs the same to draw as one of a hundred. View modes brief,
medium, full, wide and detailed; sort by name, extension, time, size or not at
all (the same key again reverses); selection kept by name, Far masks
(`*.txt,*.log|*~`), quick search, colour groups through theme roles.
`FilePanels(x, y, w, h, left=None, right=None)` puts two side by side with an
info line: `Tab` switches, `Ctrl+U` swaps, `Ctrl+F1` / `Ctrl+F2` hide a side,
`Ctrl+O` hides both. Neither reads a file system; whoever uses them feeds them.

**`bytesource`**. The `ByteSource` contract (`size`, `read(off, n)` returning
bytes or `PENDING`, `subscribe`, `refresh`), with `LocalSource(path)` over
`mmap`, `BytesSource(data)` and `BlockSource(fetch, size)` for a remote file
behind a block cache; `PageCache`, a sparse `LineIndex` that learns line
numbers on the way, and chunked `Searcher` (text, hex, regex, backwards) and
`LineSeek` jobs that report progress and can be cancelled.

**`FileViewer`** (`widgets_view.py`). `FileViewer(x, y, w, h, source=None,
path=None, encoding="utf-8", wrap=True, hex=False, follow=False)` shows a source
without reading it whole: the first screen of a 10 GB sparse file took 2.8 ms
and about 12 KiB of reading (measured, Rust core, load 22 to 26). UTF-8, Latin-1,
CP1250 and CP437; bytes that are not valid show as U+FFFD and control characters
as pictures, so a file cannot send escape sequences to the terminal; hex mode;
search; go to a line, a percentage or an offset; `follow` stays on the end of a
growing file.

**`EditBuffer` and `EditorView`** (`editbuf.py`, `widgets_edit.py`). The buffer
is a piece table over a `ByteSource` (the original is mapped, never copied) with
grouped undo and redo and an operation log that a replica can replay, so a
server can keep a copy of an open editor. `EditorView(x, y, w, h, source=None,
path=None, buffer=None, ...)` has stream and column selection, clipboard
(internal and OSC 52), search and replace, go to line, auto-indent, tabs or
spaces, and keeps a file's encoding and line endings on save; a UTF-16 file opens
read-only. Opening a 1 GB file took 3.1 ms, an insert at its end 8.5 us in the
buffer (measured, load 21). Two figures miss their targets: colouring a screen
after a far jump takes 6.8 to 9.3 ms (target 2 ms), and a replace-all of 1.46
million matches has one slice of 102 ms (target: one frame).

**`syntax`**. `LANGS` holds Python, shell, JSON, YAML, INI (also `.conf`,
`.cfg`, `.toml`), Go and log colouring; `detect(name, first_line)` picks one; a
language colours one line from the state the previous line ended in, and
`StateCache` keeps those states for a view. A screen of a 100 000-line file
colours in 0.5 to 0.8 ms once warm. `EditorView(syntax="auto")` and
`FileViewer` colour through `console_ui.syntax`.

## conmux

`apps/conmux` is a tmux-class terminal multiplexer built on the pieces above
(`add_reader`, `call_later`, `ptyproc`, `keyenc`, `vt`, `cellcodec`,
`TerminalView`, the file widgets): a server owns the shells, clients attach and
detach, panes survive a server upgrade or crash, a flight recorder lets you
rewind a pane, and a Far-style file manager keeps its panels and its copy jobs
in the server. `conmux desk` shows every session of a server as a live window
on one screen (`Desk` and `LocalTerminal`), with menus for sessions, splits and
tabs, tile and cascade, a theme per session, and copy and paste between
windows. It is Linux only, unlike console_ui. Start with
[`apps/conmux/README.md`](apps/conmux/README.md). The reference pages for keys,
the command line and the server commands are generated from the code and live in
[`apps/conmux/docs/`](apps/conmux/docs/). What has not been tried in a real
terminal is listed in the conmux README under "Known limits".

## Background work

`App.tick_interval` (default 0.2 s) is the input-pump timeout, and
`App.on_tick()` is called on every loop pass, whether or not input arrived.
Override it to drain a worker queue or advance a `Spinner` without blocking the
event loop. With the default `idle_repaint = True` the idle tick repaints
unconditionally, so a worker thread that mutates widget state does not have to
call anything — though `App.invalidate()` gets the change on screen at the next
loop pass instead of the next tick.

**`App.post(fn, *args)`** is the thread-safe way in: it queues `fn(*args)` to
run *on the loop thread* before the next batch is dispatched and wakes the
loop at once if it is blocked waiting for input (a self-pipe the input
`select()` also watches on POSIX; on Windows an event the console read waits on
together with the console input handle). A
frame is painted after the posted work ran. Worker threads should mutate
widgets through `post` rather than directly:

```python
def worker():
    result = fetch()
    app.post(table.set_rows, result)        # runs on the loop thread, repaints

threading.Thread(target=worker, daemon=True).start()
```

**Opting out of the idle repaint.** `App.idle_repaint = False` (class or
instance attribute) makes an idle tick paint *nothing* unless something
asked for it — `post()`, `invalidate()`, input, a tooltip or toast change.
An idle app then costs one `select()` wake-up per `tick_interval` and no
frame diff at all. Keep the default (`True`) if you have worker threads that
mutate state without calling anything.

**`App.idle_repaint = "auto"`** composes a frame on an idle tick only when
something changed since the last one began to be composed: a widget attribute
assigned a different value, `invalidate()` or `layout_changed()`, a resize, a
theme or language change, `flash()`, or an overridden `on_tick` that did not
return `False`. It does not see a list or dict changed in place
(`listbox.items.append(x)`), a class attribute or a module global, an attribute
of the `App` itself, or a hook that draws from the clock; call `invalidate()`
for those outside an input handler, `post()`ed work or `on_tick`. The library's
own methods that change a widget in place call it themselves. An overridden
`on_tick` should return `False` when nothing changed.

Modal overlays (`popup_list`, `popup_calendar`, `message_box`, the menu bar) all
run on the same primitive, `App._modal_loop(handle)`, so they pump input, fire
`on_tick()` and follow terminal resizes exactly like the main loop. Events left
unconsumed when a modal closes stay queued for the main loop, so nothing typed
after the closing key is lost.

**Lost stdin.** If stdin hits EOF (the pipe feeding the app closes, the
terminal goes away) the input pump stops blocking and returns empty batches
immediately. `App` notices: `App.EOF_EMPTY_BATCHES` (50) consecutive empty
batches that each came back in under `tick_interval / 4` make `run()` quit —
and an open modal return `None` — instead of spinning at full CPU. A real idle
tick always takes `tick_interval`, so ordinary idling never trips this.

## Inline mode and `prompt()`

`App(inline=N)` (or `app.inline = N`) runs the app in N rows under the cursor: no alternate screen, no clear; the shell's output stays above and the last frame stays on screen at exit (`inline_keep=False` erases it). The terminal receives a cursor-position query (`CSI 6 n`, 0.2 s), the line feeds that make room, a scroll region over the N rows and origin mode, so both renderers draw unchanged; resize re-anchors, mouse rows are region-relative. A terminal that does not answer gets the region on its last rows; a Windows console without VT falls back to full screen with a `RuntimeWarning`.

`console_ui.prompt` is a line editor with no UI loaded: `prompt(message, default, history, completer, validate, mask, multiline, out, keys)`, `confirm(message, default)`, `choose(message, options)`. History (list or file, Up / Down, Ctrl+R), completion (Tab), validation, masked input; the editing keys are `prompt.*` actions rebindable in the `"prompt"` config block. With stdin not a terminal it reads plain lines.

```python
import contextlib, io
from console_ui.prompt import Prompt

keys = iter(list("sea") + ["TAB", "ENTER"])
p = Prompt(completer=["search", "select"], out=io.StringIO(), width=40, keys={})
assert p.run(read_key=lambda: next(keys), raw=contextlib.nullcontext()) == "search"
```

Examples: `examples/inline_progress.py`, `examples/cli_prompt.py`. Guide: `docs/guide/en/programmer/inline-prompt.md`.

## Transport and embedding

Everything the runtime says to or hears from the terminal goes through one
object, `app.transport` (`console_ui/transport.py`):

| method | used for |
|---|---|
| `write(s)` / `flush()` | frame bytes out (`repaint`, reveal passes, fades, OSC 52, title, bell) |
| `read_events(first_timeout)` | one input batch: decoded key names, mouse / RESIZE / PASTE tuples |
| `size(fallback)` | `(cols, rows)` — the start-up poll and the idle-tick resize fallback |
| `enter(hover=, paste=, focus=)` / `exit()` | raw mode on and off around `run()` |
| `bg_color()` | the OSC 11 answer the intro fade starts from, or `None` |
| `wake()` | make a blocked `read_events` return (what `post()` calls) |
| `set_title(s)` / `bell()` | OSC 2 / BEL |
| `wants_sigwinch` | `App` arms `SIGWINCH` only when True |

`TtyTransport` (the default) is exactly the pre-2.4 behaviour: `keyboard.RawMode`,
`keyboard.pump_input`, `keyboard.query_bg_color`, `sys.stdout` and
`console_ui.termsize.get_terminal_size` (the same answer as
`shutil.get_terminal_size`, without importing `shutil`), each looked up at call
time, so the headless harness and tests that patch those names keep working.
A test that fixes the size patches `console_ui.termsize.get_terminal_size`, not
`shutil`'s.

`PipeTransport(cols, rows)` is the in-process backend: `feed(*events)` queues
already-decoded events, `resize(cols, rows)`, `close()` (queues `EOF`), and
every string written lands in `transport.out` (`text()` joins them). It needs
no monkeypatching at all:

```python
from console_ui.transport import PipeTransport

tp = PipeTransport(80, 24)
app = build_app(transport=tp)        # App(transport=tp) somewhere inside
tp.feed("TAB", "ENTER", ("MOUSE_DOWN", 5, 4, 0), "CTRL_Q")
app.run()                            # returns when CTRL_Q is dispatched
assert "Deploy started" in "".join(app.screen.ch)
```

Write your own subclass to embed an App anywhere bytes flow: a WebSocket
(`examples/web_share_inproc.py` does this in ~60 lines, decoding the
browser's bytes with `keyboard.decode_bytes(buf)`), a serial line, a bot.
`RecordingTransport(inner, path)` tees any transport into an asciicast file;
`CONUI_RECORD=session.cast` makes `run()` wrap the transport in one.

## First-frame reveal

`App.intro` (default `None`) animates the first frame of `run()`. The frame is
composed once by the normal draw path, then written in passes through
`Screen.render(mask=...)`, each pass a different subset of cells, spread over
`App.intro_duration` seconds (default 0.4). The end state is cell-for-cell what
a plain first paint produces; afterwards the dirty-cell loop continues untouched.

| `intro`      | effect |
|--------------|--------|
| `"windows"`  | desktop, menu bar and status bar dissolve in, then each panel (with its shadow) curtains down from its top border, in widget order |
| `"wipe"`     | top-down curtain over the whole screen |
| `"dissolve"` | random-order reveal of the whole screen |

Keys pressed during the effect stay queued and are handled afterwards. A
terminal resize mid-effect aborts it and the loop paints the new size in one
go. The mask generators live in `console_ui/intro.py` and are pure functions
of the screen size and the panel rectangles, so they can be unit-tested and
reused for later transitions (page switch, popup open).

### Fade

`App.intro_fade = True` blends the first frame in from the terminal's own
background colour, so the switch from the shell is a cut to a flat colour
followed by a smooth fade rather than a hard swap. `run()` asks the terminal
for that colour with OSC 11 (xterm, kitty, WezTerm, Alacritty, foot, iTerm2,
Windows Terminal answer it, through SSH as well since the local terminal
replies); `App.intro_fade_from = "#rrggbb"` skips the query, and black is used
when nothing answers within 150 ms. Keystrokes that arrive while waiting are
kept for the key decoder.

- `intro_fade_steps` full repaints spread over `intro_fade_duration`
  (0.3 s). The default `None` picks the count that keeps the whole fade
  under `intro_fade_budget` bytes (400 KB: 10 steps on small screens, 8 at
  80×24, 3 from about 75×75 up); an int forces it. Every colour of the palette is interpolated, foreground and
  background, so text emerges from the background instead of popping.
- With `intro = "windows"` only the desktop and chrome fade; the panels then
  curtain down as usual. With any other `intro` the whole frame fades and the
  reveal is skipped.
- `intro_fade_out` (True) runs the same blend in reverse on quit, before the
  alternate screen closes.

**Page transitions.** `App.page_transition = "windows" | "wipe" | "dissolve" |
"expand"` makes `PageManager` reveal each newly mounted page through
`App.reveal(old_rects=...)`: cells the old panels vacate dissolve to the
desktop, then the new panels appear by the effect, over
`transition_duration` seconds (0.25). `App.reveal()` can also be called
directly after replacing widgets. Before `run()` it is a plain repaint.

The fade needs a truecolor terminal, which the renderer assumes anyway. Each
step is a complete frame on the wire (roughly 60 KB at 80×24), not a dirty
subset, so on a slow link lower `intro_fade_steps` or leave the fade off.

## Testing your app

`console_ui/testing.py` runs a real `App` through its own `run()` loop with
no terminal: `RawMode` is a no-op, `pump_input` replays your scripted
batches, the terminal size is pinned, `time.sleep` and the OSC 11 query are
stubbed (`termsize.get_terminal_size` and `shutil.get_terminal_size` both
return the harness size, and `App.pace` is off for the run) and stdout is
captured. One batch is one loop pass (pump, `on_tick`,
dispatch, present); a `Frame` is captured after each pass.

```python
from console_ui.testing import Harness, assert_frame

def test_deploy_flashes():
    h = Harness(build(), size=(100, 38))
    frames = h.run([["TAB", "ENTER"],                 # keys, one batch per pass
                    [("MOUSE_DOWN", 15, 4, 0)],       # mouse tuples as pump_input yields them
                    [("RESIZE", 80, 24, None)]])      # resize
    assert frames[0].find("Validating")               # (x, y) or None
    assert frames[2].cols == 80
    ch, fg, bg, at = frames[1].cell(15, 4)
    print(frames[1].text())                           # rows of glyphs
    assert_frame(frames[1], "tests/snapshots/after_click.txt")   # golden file

def test_initial_layout():
    f = Harness(build(), size=(100, 38)).frame()      # compose only, no loop
    assert f.row(0).startswith("  File")
```

The App quits by itself after the last batch plus `max_ticks` idle passes
(default 1), so `len(frames) == len(batches) + max_ticks` unless the app quit
earlier; a modal left open is cancelled. `h.key(*events)` runs one batch and
returns its frame; `h.initial` is the first paint. A user-defined `on_tick`
keeps running (the harness chains it and restores it afterwards).

`Frame.dump(colors=True)` adds fg and bg blocks (one letter per role, with a
legend). `assert_frame(frame, path)` compares `frame.dump()` to the file,
writes a missing file, rewrites with `update=True` or
`CONUI_UPDATE_SNAPSHOTS=1`, and on a mismatch raises `AssertionError` with a
unified diff.

Recording: `h.run(batches, record="run.cast")` writes an
[asciicast v2](https://docs.asciinema.org/manual/asciicast/v2/) file from the
captured ANSI with a synthetic clock advancing `tick_interval` per pass. For
a live session wrap `run()` in a `Recorder`, which tees `sys.stdout` and
timestamps writes with `time.monotonic`:

```python
from console_ui.testing import Recorder
with Recorder("session.cast"):
    app.run()
```

Or set `CONUI_RECORD=session.cast` in the environment: `run()` then wraps
the transport in a `RecordingTransport` and writes the file when it exits,
with no code change. For tests that want no patching at all, build the App
on a `PipeTransport` (see **Transport and embedding**) and feed it events.

## Web sharing

Two stdlib-only servers in `examples/` put an app in a browser tab through
[xterm.js](https://xtermjs.org/) (loaded from cdnjs) over a hand-rolled
RFC 6455 WebSocket (`examples/wsproto.py`, ~200 lines with the reader):

```sh
python3 examples/web_share.py                        # run_demo.py on http://127.0.0.1:8700/
python3 examples/web_share.py --cmd "python3 run_demo.py --page forms" --port 9000 --cols 100 --rows 34
python3 examples/web_share_inproc.py --app demo:build # N apps in one process, :8701
```

`web_share.py` runs the command
unchanged in a pty, one process per connection; the browser's size arrives
first, the pty is created with `TIOCSWINSZ` already set so the app's first
size poll is right, later resizes become `SIGWINCH`. POSIX only.
`web_share_inproc.py` (on the Transport seam) runs
`build()` per connection in a thread on a `WebSocketTransport` that writes
ANSI frames to the socket and decodes the browser's bytes with
`keyboard.decode_bytes`; it works anywhere Python runs. The page answers
OSC 11 with its own background (so the intro fade works), forwards
resizes as JSON control frames, honours OSC 2 (tab title) and OSC 52
(clipboard), and `--cols/--rows` set size floors. Neither does TLS or
authentication: bind to localhost (the default) or front them with a
reverse proxy. One App is one screen and one focus; for a shared view run
`web_share.py` on top of tmux.

## Tests

```sh
tools/test.sh        # POSIX
.\tools\test.ps1     # Windows
```

Both run `python -m pytest tests -q` from the repo root. pytest is the
documented runner because three files (`test_app_tick.py`,
`test_widgets_ext_list.py`, `test_widgets_ext_textview.py`) use pytest-style
bare functions and are not collected by `python -m unittest discover -s tests
-t tests` — that command still works and runs everything else.

The cases are headless. They stub `termios`/`tty` before importing `console_ui`,
drive widgets and dispatch directly, draw onto a `Screen` and assert cells —
`app.run()` and `RawMode` are never called, so the suite runs on Windows and in
CI with no TTY. One case skips off-Windows.

| file | covers |
|---|---|
| `test_conui_widgets.py` | DataTable / ListBox selection callbacks |
| `test_conui_input.py` | key handling and text input |
| `test_conui_forms.py` | FieldRow / HelpPane / StatusLog |
| `test_conui_themes.py` | theme JSON loading and role validation |
| `test_conui_escape_indicator.py` | `App.on_escape`, top-right size indicator |
| `test_conui_mouse.py` | the mouse layer, both backends |
| `test_keyboard_win.py` | `keyboard_win.decode()` scan-code table |
| `test_app_tick.py` | `App.on_tick` / `tick_interval` (pytest style) |
| `test_widgets_ext_list.py` | `HighlightListBox` / `SearchInput` (pytest style) |
| `test_widgets_ext_textview.py` | `TextView` wrapping and search (pytest style) |
| `test_conui_screen_dirty.py` | dirty tracking, run coalescing, attribute flags, `display_width` |
| `test_conui_pump.py` | `keyboard.pump_input` batching and motion coalescing, both backends |
| `test_conui_intro.py` | `App.intro` mask sequences, `Screen.render(mask=)`, intro in `run()` |
| `test_conui_loop.py` | `invalidate` / `_present_if_needed` / `fps`, `_modal_loop`, `RESIZE` |
| `test_conui_desktop_cache.py` | the desktop template cache and dirty settling |
| `test_conui_hover.py` | `ESC_TIMEOUT` / `CONUI_ESC_TIMEOUT`, `hover` and `MOUSE_MOVE` |
| `test_conui_screen_density.py` | `Screen` density primitives: rules, border joins, clip/ellipsis |
| `test_conui_density_retrofit.py` | frame modes, header-on-border, one-row chrome, `FieldRow` h=1 |
| `test_conui_tooltip.py` | tooltip delay/placement, hover state, F1 fallback, `_status_hint` |
| `test_conui_widgets_input.py` | the input widget family (`widgets_input.py`) |
| `test_conui_widgets_data.py` | the data-view widget family (`widgets_data.py`) |
| `test_conui_widgets_layout.py` | the layout widget family (`widgets_layout.py`) |
| `test_conui_dialogs.py` | `dialogs.py` overlays and their `App` wrappers |
| `test_conui_widget_protocol.py` | `PROPS` completeness, `REGISTRY`, `ACTIONS`, spec round-trips |
| `test_conui_spec.py` | JSON page specs: `spec.py`, `Page.from_spec` |
| `test_conui_i18n.py` | string-table runtime, shipped tables, `App(lang=)`, `lang_menu()`, `@key` specs |
| `test_conui_testing.py` | `console_ui.testing`: `Harness`, `Frame`, `assert_frame` snapshots, asciicast `record=` / `Recorder` |
| `test_conui_paint_identity.py` | SHA-1 digests of list and field widget draws (refactor guard) |
| `test_conui_scrollbar_nav.py` | `scrollbar_hit`, scrollbar clicks/drags, `_nav`, frame modes of the data views |
| `test_conui_text_editing.py` | display-column text widgets, paste, undo/redo, selection, cursor hook, `btn` |
| `test_conui_filter_typeahead.py` | `Table.set_filter`, column resize, typeahead |
| `test_conui_scrollview.py` | `ScrollView` blit, scrolling, focus chase, mouse routing |

`tests/bench/bench_render.py` is a standalone render benchmark, not part of the
suite; `python -m tests.bench.perf` is the benchmark package (see the Performance
page of the guide).

Wire and cost tests: `tests/wire_interp.py` is a model terminal that replays an
output stream and raises on any sequence it does not model;
`test_conui_wire.py` pins each emitter rule byte for byte;
`test_conui_wire_fuzz.py` replays seeded random frame sequences and requires
that the model shows exactly the buffer (`CONUI_FUZZ_N` sets the number of
sequences, 300 by default); `test_conui_wire_legacy.py` pins `wire = "2.14"` to
the 2.14 bytes; `test_conui_budget.py` holds exact counts of writes, bytes,
focus-ring builds, layout calls and `put` calls: lower a budget in the change
that improves it, never raise one without saying why.

## Notes

- Colour depth is per terminal (`Screen.color_mode`, see the renderer notes
  above); the 256- and 16-colour fallbacks quantise to the nearest palette
  entry, so themes designed for truecolor lose their subtle shades there.
- Text is measured with `len()`, not display cells, throughout. Double-width
  CJK/emoji labels truncate one cell short of a border rather than exactly at
  it. Accepted, and consistent across every widget. `Screen.display_width(s)`
  computes the true column count (East-Asian wide = 2, combining marks = 0,
  ZWJ sequences once, regional-indicator pairs = 2, skin tones = 0, VS16
  widens a text-presentation emoji base, VS15 forces 1) if your own widget
  needs it; `Screen.fit` and `Screen.text` use it for clipping and cell
  occupancy, the widgets themselves still use `len()`.
- `console_ui` has no third-party dependencies. Standard library only: `os`, `sys`, `shutil`
  (`testing.py` only),
  `select`, `termios`, `tty`, `json`, `re`, `time`, `datetime`, `pathlib`,
  and `ctypes`/`msvcrt` on Windows.

## License

Copyright (c) 2026 dprezzz.

ConsoleUI (`console-ui`, `console-ui-core` and `conmux`) is free software: you
can redistribute it and/or modify it under the terms of the GNU Lesser General
Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version. See
[`COPYING.LESSER`](COPYING.LESSER) and [`COPYING`](COPYING).

In short: you may use it in any program, open or closed, free or paid. If you
distribute a modified version of ConsoleUI itself, you must publish those
changes under the same license and keep the copyright notice.
