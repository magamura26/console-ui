# Changelog

## Unreleased

- Added Spanish (`es`) and French (`fr`) string tables. The library now ships five languages: English, German, Spanish, French and Hungarian. An application with `lang="auto"` on a Spanish or French system now shows them. The demo offers all five.
- Added `dialogs.form_dialog`: a modal form with text, masked, check box, radio group, history combo and path-completion fields, custom buttons and a `validate` hook, for keyboard and mouse.
- Added `dialogs.progress_dialog`: a progress box that does not block its caller, with a current-file bar and a total bar, speed and time left, and Pause, Background and Cancel. It blocks keys and clicks outside it, stays on top and fits small screens.
- Added `menus.popup_menu`: a popup (context) menu with separators, disabled and checked rows, key hints and one level of submenu. `App.popup_list` is unchanged.
- Demo: the Dialogs page shows the form, the popup menu and a copy job with its progress box.
- Added names for keys the Windows console reader dropped: `CTRL_BACKSLASH` (Ctrl+\\) and `CTRL_0` to `CTRL_9`. `keyboard.set_extended_keys(True)` also reports `ALT_1`, `ALT_;` and the like there, where the bare character arrives otherwise, names Ctrl+\\ `CTRL_BACKSLASH` on a POSIX terminal, and tells `CTRL_SHIFT_1` from `CTRL_1`. Off by default.
- Added `keyboard.set_keypad_names(True)`: the numeric pad's + - * and Enter are `KP_PLUS`, `KP_MINUS`, `KP_STAR` and `KP_ENTER`. `keynames.keypad_fallback(name)` gives the plain key back. Off by default.
- Added `keyboard.set_mod_events(True)`: `("MODS", bits)` when the held Shift, Alt and Ctrl keys change. Off by default.
- Added `keyboard.set_kitty_keys(True)`: every `RawMode` asks a POSIX terminal for the kitty keyboard protocol when it is entered and gives it back when it exits, also around `App.suspend`. `keyboard.kitty_keys(on, out)` builds the two sequences. Off by default.
- The key decoder reads what a kitty terminal sends: the text of a key, the shifted character, the numeric pad's codes, key releases, modifier and lock keys. Shift+Backspace is `BACKSPACE`, as on Windows.
- Fixed a blocking read that stopped watching the wake pipe and the reader fds after input that reports nothing (a terminal's late reply, a key release): `App.post` was not seen until the next key.
- Fixed an inline `RawMode(kitty=True)` on a terminal too low for the region, which left the kitty protocol on in the shell.
- Mouse events of the Windows console carry `mods` (Shift, Alt, Ctrl), as SGR mouse reports do.
- `Keymap.unreachable` takes `kitty=` and `extended=`, and no longer lists Ctrl+digit for Windows.
- Added `ShellTerminal` (`console_ui.widgets_shell`), a live shell or any program in a widget, on Linux (PTY) and on Windows (ConPTY, Windows 10 1809 or later). It is not modal, so several can run in the windows of a `Desk`; `view` is a `TerminalView` with scrollback and copy mode, and `env`, `cwd`, `on_exit`, `on_title` and `history_limit` work on both systems. `App.shell_window()` now uses it.
- Changed `LocalTerminal.write()`, `paste()` and `send_key()`: they return True when the input was taken and False when it was not. Input that does not fit the 1 MiB queue is now refused whole; before, the part that fitted was sent. conmux shows a message when a paste is refused.
- Fixed the Windows shell window: output of many short lines arrived a few lines per frame and is now fed in larger pieces; the last output of a program that exits is no longer lost; a program no longer lives on when its window is closed right after the start or when the application ends without closing it; `cmd.exe` is started by its full path when `COMSPEC` is not set; a NUL in an argument is an error instead of cutting the command line.
- Security: on Windows `ShellTerminal` and `App.shell_window()` no longer start a program from the current directory when they are given a bare name. The name is looked for in the absolute directories of PATH only, the program is started by its full path, and a name that is not found raises `FileNotFoundError`; batch files run through the `cmd.exe` of the system directory.
- Security: fixed `imagefmt.decode_png`: a PNG with a second header chunk is refused with `PNG file has two headers`. The later header used to win, so a program that checked the size in the first one could be made to decode a much larger picture.
- The Rust accelerator gained a line diff, `line_opcodes`, used by `DiffView` and `widgets_diff.line_opcodes`. Input without unique lines no longer grows with the square of its length. Measured on Windows 11 with Python 3.14.11 (`tests/bench/bench_diff.py`): 4 000 lines of 20 distinct values 397 ms -> 3.9 ms, 20 000 lines with 5% edits 31 ms -> 4.3 ms. A text of 100 000 lines or more in which a repeated line, such as an empty one, is inserted everywhere takes longer than in Python. The Python code stays and is the reference, and does the work for anything but two lists of `str`. Where two diffs are equally right the kernel may match other lines; `tests/test_core_diff_parity.py` checks that both turn one text into the other and that the kernel changes no more lines. `CORE_ABI` stays 6: the kernel is found by name, so an older `console-ui-core` still loads and the diff runs in Python with it.
- `console_ui_core` declares that it needs the GIL (`gil_used = true`).
- ConVU 1.2.0: PNG, GIF, BMP, PGM, PPM and baseline JPEG files open as pictures, and animated GIFs play. F4 switches between the picture and its bytes in hex. Pictures decode in the background, one at a time. A picture that would take more than about two seconds to decode opens in hex with the reason; without `console-ui-core` that includes photographs above about one million pixels.
- ConVU 1.2.0: the time estimate for a picture also counts work that the stated size does not show: a second PNG header, a PNG colour key, GIF codes without pixels, empty GIF blocks, and oversized JPEG tables or stuffing. Such a file opens in hex with the reason.
- ConVU 1.2.0: added `convu.embed.describe(path_or_source, name=None)`: `"text"`, `"markdown"`, `"binary"`, `"image"`, `"archive"` or `"unreadable"`, from at most the first 64 KiB.
- ConVU 1.2.0: added `DocumentPane.show(session, *, discard=False)`, which replaces the document of a live pane; if the new document cannot be mounted, the old one stays on screen. Added `DocumentPane.release()`, which closes the file so that others can replace it, and keeps the drawn page with up to 1 MiB around it; a search, jump or preview that needs more ends with a message.
- ConVU 1.2.0: a source that delivers its bytes late is recognized as text, binary or picture when they arrive, and a source that raises shows the reason instead of ending the program. `save`, `save_as`, `reload` and `close` work in a `DocumentWorkspace` without the editor feature.

## 1.1.2

`console-ui` 1.1.2 and `console-ui-core` 1.1.2 (`CORE_ABI` 6, unchanged).
`convu` 1.1.1, `conmux` 0.2.0 and `contheme` 0.1.0 stay.

- The Rust accelerator gained two kernels for pictures. `image_cells` turns the pixels of a frame into the cells of the `Image` widget (`half`, `quad`, `braille` and the ASCII ramp of `CONUI_PLAIN`), and `sixel` is the encoder of `termgfx.sixel`. Both give the output of the Python code cell for cell and character for character (`tests/test_core_image_cells.py`); the Python code stays and is the reference. Measured on Windows 11 with Python 3.14.11 (`tests/bench/bench_image.py`), a frame of 120 x 40 cells: `half` 5.5 ms -> 0.41 ms, `quad` 62 ms -> 0.56 ms, `braille` 18 ms -> 0.34 ms; a sixel of 640 x 400 pixels with 252 colours 35 ms -> 0.97 ms. `CORE_ABI` stays 6: the two kernels are found by name, so `console-ui-core` 1.1.0 still loads and those two paths run in Python with it.
- Fixed a test of the terminal size (`tests/test_conui_lazy_imports.py`) that failed on Python 3.9, whose `shutil.get_terminal_size` returns a zero dimension as it is. `console_ui.termsize` is unchanged: it fills a zero from the fallback on every Python.

## 1.1.1

`console-ui` 1.1.1 and `convu` 1.1.1. `console-ui-core` stays 1.1.0
(`CORE_ABI` 6, unchanged), as do `conmux` 0.2.0 and `contheme` 0.1.0.

- Fixed the colour of separators in menus and dialogs: the parts `menu.divider` and `dialog.divider` now default to `accent`, the colour of the frame around them, so a separator line and its tee ends no longer stand out from the box. A theme can still set either part.
- Added `markdown.Document.blocks` and `Document.row_of_line(line)`, and `MarkdownView.row_of_line(line)`: the rendered row that shows a line of the Markdown source, exact where a block starts and in code, an estimate inside a wrapped paragraph.
- Added `EditorView.cursor_row()`, the cursor's row in the text area.
- Added caret shapes to `EditorView`: `insert_caret = "underline"` draws a small caret in insert mode (overwrite keeps the block). `draw_caret` takes `shape="underline"` and `bg=`.
- Added an opt-in jump trail to `EditorView` (`trail = True`): when the caret jumps two rows or more, or eight columns or more on its row, without an edit, a fading `█▓▒░·` line runs from the old cell to the new one in `trail_time` (0.08 s). The editor reports `animating` while it runs.
- ConVU 1.1.1: the live Markdown preview follows the cursor. It stays still while the edited line is in the middle of the preview, scrolls along when the line reaches the top or bottom 10%, and lines the line up with the cursor after Page Up, Page Down or a jump. The editor shows the small caret in insert mode, the block in overwrite mode, and the jump trail.

## 1.1.0

`console-ui` 1.1.0 and `console-ui-core` 1.1.0. `conmux` 0.2.0. New packages:
`convu` 1.1.0 and `contheme` 0.1.0. `console-ui` 1.0.1 was not published to
PyPI; its change is part of this release.

| package | version | what it is |
|---|---|---|
| `console-ui` | 1.1.0 | the framework, pure Python, standard library only |
| `console-ui-core` | 1.1.0 | optional Rust accelerator; same output byte for byte |
| `conmux` | 0.2.0 | terminal multiplexer built on the framework (Linux only) |
| `convu` | 1.1.0 | viewer, editor and file comparator |
| `contheme` | 0.1.0 | theme builder |

`CORE_ABI` is 6 in this release (5 in 1.0.0): `console-ui` 1.1.0 loads only
`console-ui-core` 1.1.0, and runs in pure Python with an older one.

- Added cell edges (`Screen.edges`, `EDGE_TOP`, `EDGE_BOTTOM`, `EDGE_LEFT`, `EDGE_RIGHT`) and the window frame `"edge"`.
- Added `App.shell_window()`, a shell in a window, and `App.modal(handle, draw, *, finished=None)`.
- ConMux 0.2.0: Shell in a window from the panes and from the file manager.
- ConVU: Zen mode; the Markdown preview is offered for Markdown files only.
- Fixed the scrollback compression on Python builds whose zlib is zlib-ng (Windows 3.14 among them): its level 1 hardly compressed text with little repetition, so the history passed its byte budget. The level is now chosen by library.
- Added `App.set_hover(on)`, which switches pointer-motion reports while the program runs. Assigning `hover` after `run` started had no effect on the terminal, so a page that turned it on later got no tooltips. The demo's Dialogs page uses it.
- Fixed the demo's Text page: the Diff tab was empty because its box had no size.
- Added the product logos. `console_ui.logo` holds the four marks (ConsoleUI, CONMUX, CONTHEME, CONVU) at 16, 32 and 64 pixels, drawn with half blocks in their own colours: `logo.names()`, `logo.sizes()`, `logo.cells()`, `logo.fit()` and the widget `logo.Logo`. The About box shows the logo named by the class attribute `App.LOGO` (default `"ConsoleUI"`, `None` for none) beside `App.about_lines()`, at 32 pixels on a screen of 100 x 30 cells or more, else 16, and without it when the screen is too small; `buttons_box` takes it as the keyword `logo=`. ConMux, ConTheme and ConVU show their own. `message_box` is unchanged. New tab Logos on the demo page `pictures`.
- Added the user's theme folder. `themes.user_dir()` is `$CONUI_THEMES_DIR`, else the folder `themes` beside the config file; it is scanned when it exists, and a machine without it behaves as before. New functions: `themes.dump_theme()`, `themes.save_theme()` (writes a file and reads it back before it replaces the old one), `themes.refresh()` and `themes.part_origin()`.
- Added ConTheme (`contheme`), a theme builder that shows real widgets painted with the draft, checks contrast, and saves to the bundled folder, the user's folder or a folder you name. "Use as default" writes the key `theme` of the config file.
- Added theme parts. A theme file may carry the optional key `"parts"`, which colours one piece of the screen apart from the rest (`{"menubar": {"bg": "accent"}}`); a value is a role of the theme or a hex colour. The catalogue `themes.PARTS` lists 23 parts and their slots, each with the role that paints it today, and `themes.part()` resolves a slot: the theme's own part, then the part it is like, then the catalogue. `themes.register_part(name, like=)` adds an application's own part, a widget takes it through its `part` attribute or `"part"` in a spec, and a colour given to a widget still wins. A theme without `"parts"` paints cell for cell as before. The bundled themes now carry parts for the menu bar, status bar, hotkey row and table heads. `CORE_ABI` did not change. New demo page `themeparts`.
- Added ConVU 1.1 Viewer & Editor with reusable document panes, tabbed editing, live Markdown preview, guarded saves and comparisons of unsaved changes.
- Added double-click navigation to Open and Save and a cancellable, paged tree to the folder picker.
- Added optional line numbers, visible spaces and byte-range highlighting to `FileViewer`.

## 1.0.1

`console-ui` 1.0.1. `console-ui-core` 1.0.0 and `conmux` 0.1.0 are unchanged.

- Toasts and dialog boxes leave two cells between an icon and its text, so an
  icon that the terminal draws two columns wide no longer touches it.

## 1.0.0: first public release

The first published version of the three packages in this repository.
Earlier development was not public; its version numbers are not continued.

| package | version | what it is |
|---|---|---|
| `console-ui` | 1.0.0 | the framework, pure Python, standard library only |
| `console-ui-core` | 1.0.0 | optional Rust accelerator; same output byte for byte |
| `conmux` | 0.1.0 | terminal multiplexer built on the framework (Linux only) |

`console-ui-core` carries the number of the `console-ui` release it belongs
to. The library loads it only when its `CORE_ABI` (5 in this release)
matches; otherwise it runs in pure Python.

What `console-ui` 1.0.0 holds:

- Cell buffer with dirty tracking and truecolor ANSI output; a transport
  layer for local terminals, pipes and remote clients.
- Keyboard and mouse input on Linux and Windows 10+ (click, drag, wheel,
  hover), bracketed paste, kitty keyboard protocol.
- Widgets: buttons, inputs, lists, tables, trees, tabs, menus, dialogs,
  forms, layout containers, floating windows with a desk and taskbar.
- Rich content: Markdown, images (PNG, GIF, JPEG, BMP, PNM; kitty, sixel and
  cell modes), line charts, syntax highlighting for 23 languages.
- File widgets for files of any size: viewer, editor, diff.
- A terminal emulator (`console_ui.vt`) with history, and terminal widgets
  that run a program in a pane.
- Themes (21, JSON), localization (English, German, Hungarian), page specs
  in JSON and a page designer.
- A demo (`run_demo.py`) and a guide (`docs/guide/`).

Limits a program in a terminal pane meets (`console_ui.vt`):

- at most 32 code points in one cell (`MAX_CLUSTER`);
- at most 65536 hyperlink targets and 4 MiB of target text
  (`MAX_LINKS`, `MAX_LINK_BYTES`);
- a failure in the Rust core raises an exception and closes that pane; the
  application goes on.

Known open issues are listed in [`docs/roadmap.md`](docs/roadmap.md) and,
for conmux, in [`apps/conmux/docs/security.md`](apps/conmux/docs/security.md).
