# Changelog

## Unreleased

- ConNAV: in the attributes dialog of a Linux file, the reason why a flag cannot be changed is shown whole in German and Hungarian too. Where the names of the boxes leave no room beside them, it stands in the title of the line above; the dialog is no taller.
- `ShellTerminal` on Windows: when the app ends with a program still running in a terminal, the processes of that terminal are ended one by one, the oldest first, and each is waited for, within one second for all terminals. Before, the system ended them in no order, and a program whose helper went first could go on with an empty answer from it: an `ssh` with a program that brings its password could send an empty one.
- ConNAV: the README names what a given-up connect does not reach on Windows.

## 1.2.0

`console-ui` 1.2.0 and `console-ui-core` 1.2.0 (`CORE_ABI` 6, unchanged).
`convu` 1.2.0, `conmux` 0.2.1 and `contheme` 0.2.0; new: `connav` 0.1.0 and `console-ui-svg` 1.2.0. The new releases of `convu`, `conmux` and `contheme` need a `console-ui` newer than 1.1.2.

- The wheels and archives with compiled parts carry the licence texts of the crates compiled into them (`tools/rust_licenses.py`), and the READMEs say which crates those are.
- Fixed `tools/pack_linux.py` refusing to pack ConNAV because two of its crates ship no licence file: the standard text of their licence stands for it.
- Added Spanish (`es`) and French (`fr`) string tables. The library now ships five languages: English, German, Spanish, French and Hungarian. An application with `lang="auto"` on a Spanish or French system now shows them. The demo offers all five.
- Added `dialogs.form_dialog`: a modal form with text, masked, check box, radio group, history combo and path fields, custom buttons and a `validate` hook, for keyboard and mouse. A path field completes local paths, or what its `complete` function returns, and has a "…" button that opens the file dialog. `on_change(values, id)` may set other fields, and labels that have an `id`, while the user edits. A network path it puts in a path field is not looked up, unless the user had named that share there.
- New file dialogs behind `App.file_dialog`. Open has a places column (home folders, pins, recent folders, drives with free space), a sortable file list with size and date, a path field, a type filter and a switch for hidden files. Folder mode is a tree with the drives as roots. All three show messages for missing and unreadable paths, read folders in the background and are larger on large screens. Save and folder mode create folders with F7.
- Changed the Save dialog: it has the same places column as Open, it starts in the name field, and it warns in the dialog before it returns an existing file. The new `ask_overwrite=True` adds a Yes / No question.
- Added `name=` and `ask_overwrite=` to `file_dialog`, and `App.recent_folders`, a name under which the folders files were chosen from are saved. Pinned folders are saved in `places.json` beside `config.json`. `name` is only a name: of a path only the last part counts, and `.` and `..` count as empty.
- Added `PathField` (`console_ui.pathfield`), a text field for a path with completion, a check mark and a button that opens the file dialog. A network path on Windows that nobody typed or picked is not looked up when the field is drawn.
- A `complete` function of a path field runs on a worker thread, so it must not touch the UI.
- Added `console_ui.places`: the home folders, drives, pins and recent folders that the file dialog shows. `places.set_pin` returns True, or False when the change could not be saved.
- Changed `FolderTree`: by default it now also leaves out folders with the Windows hidden attribute, as well as dot names and junctions. New are `roots=` for a tree with several roots and `hidden=` to show hidden folders.
- Added `Tree.reload(node)`: a lazy tree asks for the children of one node again and keeps the rest.
- Added `FolderTree.reload`, which reads a folder again and keeps the open folders open.
- Added `dialogs.progress_dialog`: a progress box that does not block its caller, with a current-file bar and a total bar, speed and time left, and Pause, Background and Cancel. It blocks keys and clicks outside it, stays on top and fits small screens.
- Added `menus.popup_menu`: a popup (context) menu with separators, disabled and checked rows, key hints and one level of submenu. `App.popup_list` is unchanged.
- Added `ShellTerminal.alone()`: on Windows, does the program of the terminal run with nothing that it has started. None where that cannot be told, and on POSIX.
- Added drag and drop between widgets: `App.start_drag(payload, label=, source=)`, `app.drag`, `App.cancel_drag()`, and the optional widget methods `drop_accepts`, `drop_leave`, `on_drop` and `drag_ended`. A drop goes to the widget that answered last. Escape, another mouse button, a dialog, loss of focus and a lost release cancel the drag.
- Added `FileList` as a drag source (`drag_payload`) and a drop target (`on_dropped`): a press on the cursor row or a marked row, moved two cells, starts the drag; a folder row or the panel shows as the target. `FilePanels` and `Desk` pass a drag to the widget under the pointer, and a drag held over a `Desk` taskbar entry for 0.5 s raises that window.
- Added modifier keys for mouse hooks: a hook with a `mods` parameter gets the keys held; `App.mods` and `App.mouse_mods` hold them. Hooks without the parameter are called as before.
- Added `App.key_reports`, the opt-in key reports an application wants ("extended", "keypad", "mods", "kitty"). The app sets them each time it takes the terminal and puts the earlier values back each time it gives it up. An unknown name raises `ValueError`.
- A numeric-pad key, or a kitty name of Enter or Tab such as `SHIFT_ENTER`, that nothing takes is dispatched again as the plain key; a dialog gets the plain key at once.
- Key bar (`chrome = "hotkeys"`): a click on an entry runs its action or sends its key, and `App.hotkeys_status` (`HotkeyBar.status`) draws a text at the right end.
- Added `Desk.snapshot()` and `Desk.apply(snapshot)`, which store and restore place, size, maximised state and z-order of the windows as plain data; the action `window.move_size` (`Desk.begin_move_size()`), which places the active window with the keys; and `Window(badge=)`, a marker before the title.
- Changed `Desk.capture`: for a raw top window it asks the child's own `capture` first, so `FilePanels` in a raw window gets Tab and Ctrl+U.
- Added `LocalDirSource` (`console_ui.filesource`), a row source for `FileList` over a local directory. It reads on a thread and shows the first rows at once, sorts by name, extension, size and the three times, filters by Far mask and hidden state, notices changes on disk, and offers the columns owner, group, permissions, links, creation or change time and access time. It keeps its rows when a later scan fails. `mask` also takes a `callable(name)`, `dot_hidden=True` treats dot names as hidden on every system, and `wait(seconds)` takes a listing that is quick to come.
- Added a movable divider to `FilePanels`: `ratio`, `set_ratio`, the opt-in `divider=True` for dragging the borders with the mouse, and the actions `divider_left` and `divider_right`. Also `swap()`, `hide(side)` and `set_panel(side, item)`. Either side now takes any widget in place of a file list. The defaults are unchanged.
- Added extra columns to `FileList` (`extra_columns`, or the `fields` of a view), filled by a source through `columns()` and `cell(i, column)`, and sort keys that a source declares with `sort_keys()`.
- Added `FileList.border`, `short_sizes` and `dir_slash`: draw without the frame, show sizes in units and put a `/` after folder names. All keep the old look by default.
- Added clickable path segments (`on_path_click`) and a tab strip (`tabs`, `on_tab`) to `FileList`. Both are off until an application sets them.
- Added `FileList.selection_snapshot()`, the selected names as a list for a command to work on.
- The row source contract of `FileList` is written out in full in `console_ui/widgets_files.py`: `rows(lo, hi)` for one read per frame, when `epoch` and `gen` are required, the binding sort order, the answers of `index_of`, `find_prefix` and `names_matching`, `error`, and the rule that a source changes what the list sees only on the application's thread.
- Fixed `FileList` and `FilePanels` acting on a file the user had not seen: a key or click now acts on the file the last frame showed under the cursor or pointer, or on nothing. This covers sorting, refreshing, late answers, scrolling or changing the view in one batch of input, and hidden panels.
- Fixed a double click on a column title, empty space, the info line or a panel that takes no keys opening the file under the cursor.
- Fixed files left out of "select all" becoming selected after they went away and came back, and names of deleted files staying in the selection when the new listing arrives after `refresh`.
- Fixed `FileList(sort=, descending=, dirs_first=)`, which did not reach the source.
- Fixed Far masks: `*` and `?` match a newline.
- Fixed file names with undecodable bytes or text direction marks: they are drawn as U+FFFD. Callbacks and the selection keep the real name.
- `FileList` shows a source's `error` in the bottom border and keeps the selection while it is set. `on_select` is also called when the file under the cursor changes because the source did.
- Added `KP_PLUS`, `KP_MINUS`, `KP_STAR` and `CTRL_BACKSLASH` to `FILELIST_KEYS`.
- Added names for keys the Windows console reader dropped: `CTRL_BACKSLASH` (Ctrl+\\) and `CTRL_0` to `CTRL_9`. `keyboard.set_extended_keys(True)` also reports `ALT_1`, `ALT_;` and the like there, where the bare character arrives otherwise, names Ctrl+\\ `CTRL_BACKSLASH` on a POSIX terminal, and tells `CTRL_SHIFT_1` from `CTRL_1`. Off by default.
- Added `keyboard.set_keypad_names(True)`: the numeric pad's + - * and Enter are `KP_PLUS`, `KP_MINUS`, `KP_STAR` and `KP_ENTER`. `keynames.keypad_fallback(name)` gives the plain key back. Off by default.
- Added `keyboard.set_mod_events(True)`: `("MODS", bits)` when the held Shift, Alt and Ctrl keys change. Off by default.
- Added `keyboard.set_kitty_keys(True)`: every `RawMode` asks a POSIX terminal for the kitty keyboard protocol when it is entered and gives it back when it exits, also around `App.suspend`. `keyboard.kitty_keys(on, out)` builds the two sequences. Off by default.
- The key decoder reads what a kitty terminal sends: the text of a key, the shifted character, the numeric pad's codes, key releases, modifier and lock keys. Shift+Backspace is `BACKSPACE`, as on Windows.
- Fixed a blocking read that stopped watching the wake pipe and the reader fds after input that reports nothing (a terminal's late reply, a key release): `App.post` was not seen until the next key.
- Fixed an inline `RawMode(kitty=True)` on a terminal too low for the region, which left the kitty protocol on in the shell.
- Mouse events of the Windows console carry `mods` (Shift, Alt, Ctrl), as SGR mouse reports do.
- `Keymap.unreachable` takes `kitty=` and `extended=`, and no longer lists Ctrl+digit for Windows.
- Added `ShellTerminal` (`console_ui.widgets_shell`), a live shell or any program in a widget, on Linux (PTY) and on Windows (ConPTY, Windows 10 1809 or later). It is not modal, so several can run in the windows of a `Desk`; `view` is a `TerminalView` with scrollback and copy mode, and `env`, `cwd`, `on_exit`, `on_title` and `history_limit` work on both systems. `App.shell_window()` now uses it. `drain()` reads at once what the program has written, without waiting for the loop.
- Changed `LocalTerminal.write()`, `paste()` and `send_key()`: they return True when the input was taken and False when it was not. Input that does not fit the 1 MiB queue is now refused whole; before, the part that fitted was sent. conmux shows a message when a paste is refused.
- Fixed the Windows shell window: output of many short lines arrived a few lines per frame and is now fed in larger pieces; the last output of a program that exits is no longer lost; a program no longer lives on when its window is closed right after the start or when the application ends without closing it; `cmd.exe` is started by its full path when `COMSPEC` is not set; a NUL in an argument is an error instead of cutting the command line.
- Security: on Windows `ShellTerminal` and `App.shell_window()` no longer start a program from the current directory when they are given a bare name. The name is looked for in the absolute directories of PATH only, the program is started by its full path, and a name that is not found raises `FileNotFoundError`; batch files run through the `cmd.exe` of the system directory.
- Security: fixed `imagefmt.decode_png`: a PNG with a second header chunk is refused with `PNG file has two headers`. The later header used to win, so a program that checked the size in the first one could be made to decode a much larger picture.
- Added `deadline=` to `imagefmt.load`, `load_frames`, `decode`, the decoder of each format and `Bitmap.scaled`: a `time.monotonic()` value after which they raise `ImageError("picture takes too long to decode")`. The clock is read between steps, so a call may run over by one step, at most about 0.6 s for a dense JPEG of 16 million pixels. Without it nothing changes.
- Security: fixed `imagefmt.decode_jpeg`: marker 0 outside a scan is refused. A file could hold millions of such segments, each of which cost a step. `imagefmt.decode_pnm` refuses a header number of more than 4300 digits.
- The Rust accelerator gained a line diff, `line_opcodes`, used by `DiffView` and `widgets_diff.line_opcodes`. Input without unique lines no longer grows with the square of its length. Measured on Windows 11 with Python 3.14.11 (`tests/bench/bench_diff.py`): 4 000 lines of 20 distinct values 397 ms -> 3.9 ms, 20 000 lines with 5% edits 31 ms -> 4.3 ms. A text of 100 000 lines or more in which a repeated line, such as an empty one, is inserted everywhere takes longer than in Python. The Python code stays and is the reference, and does the work for anything but two lists of `str`. Where two diffs are equally right the kernel may match other lines; `tests/test_core_diff_parity.py` checks that both turn one text into the other and that the kernel changes no more lines. `CORE_ABI` stays 6: the kernel is found by name, so an older `console-ui-core` still loads and the diff runs in Python with it.
- `console_ui_core` declares that it needs the GIL (`gil_used = true`).
- Added `App.languages()`, the list `App.pick_lang` offers (default: `i18n.available()`). An application whose own texts exist in fewer languages overrides it.
- Fixed a drop-down menu near the right edge being cut off: it moves to the left.
- Fixed message boxes narrower than their row of buttons: `buttons_box` is as wide as the row needs.
- Fixed long labels and choices of `form_dialog` being cut while the screen had room: the form gets wider.
- Fixed `FileViewer` and `EditorView` standing still for minutes on a regular expression that backtracks without end, such as `(a+)+$`: a search of one chunk ends after one second (`bytesource.REGEX_SECONDS`), with the message that the pattern takes too long. `Searcher.error` is then "slow". The limit works on the main thread.
- `EditorView`: the message of a save that failed gives the reason without the path of the temporary file.
- Fixed measuring and drawing a string that holds a lone surrogate, such as an undecodable byte of a file name, with either core.
- Fixed `help_popup` closing again at once after the click that opened it, and `set_title` with a lone surrogate.
- Fixed undo and redo of a path field not bringing back whose text it was, typed or set by the program.
- Fixed a wait of less than 1 ms on Windows being taken for a lost keyboard, which ended a program with a timer with exit code 0.
- Fixed text fields: after Shift+Home, Shift+Left or Shift+End that moved nothing, the next letter typed was lost.
- Fixed a save by `editbuf.FileSink` on Windows that failed when another program, a virus scanner for example, had the file open at that moment: it now tries again for up to a second (`FileSink.PATIENCE`), and a save that fails leaves no empty `.old` file beside the file. A failed save of a read-only file no longer leaves its temp file: `abort()` clears the read-only bit first.
- The `≡` system menu is now the first menu of the bar, not the last: the index of every other menu is one higher, which matters to a call such as `open_menubar(0)`.
- The About box can show a logo as a picture (`App.LOGO_PICTURE`), drawn with sixel or kitty where the terminal has it and with quarter blocks elsewhere. Added `App.about_rows(kind, name, version, extra=())`, the rows of a program's About box, and `App.core_text()`.
- Added pages to `dialogs.form_dialog`: `pages=` draws a strip of tabs, changed with Ctrl+PgUp, Ctrl+PgDn or a click. The ids are unique over all pages and the result is one dict. `&` in a field label marks its Alt letter on the shown page.
- Added the field kinds `select` (a fixed list that opens), `group` (a rule with a title) and `row` (fields side by side) to `form_dialog`, and room for more buttons.
- Added `enabled` for fields and pages of `form_dialog`; `on_change` switches it with `("enabled", id)`. `validate` may return `(text, id)` to go to a field, also on another page.
- `browse` of a `PathField` and of a path field of `form_dialog` can be a function, which F4 and the "…" button call.
- Added `file_dialog(links=)`: whether links in the listed folders are followed: all, none, or as a function decides. With it set, a link is asked about again right before a folder behind it is read, completion asks before it reads a folder, only names the user typed are followed unasked, and a start folder behind a refused link opens the nearest folder above. `LocalDirSource` has `gate` for the same.
- Changed `DatePicker`: it is a text field. A date is typed in the form of the language (`fmt.date`) and read when the field is left or on Enter; text that is no date stays, marked, with the reason. F4, Alt+Down or a click on `▾` opens the calendar; Enter and Space no longer do. New are `fmt=`, `time=`, `parse=` and `.epoch()`. `form_dialog` has the field kind `date`.
- The popup calendar has `◂` and `▸` for the month before and after, and a click outside it closes it.
- Added `searchbox.search_box` and `replace_box`: the boxes of `FileViewer` and `EditorView` check a `re:` pattern and the replacement text while they are typed, say what is wrong and where, and show examples on F1.
- "Replace all" and replacing step by step stop on a regular expression that takes too long, or on a replacement that names a group the pattern does not have, with a message; "Replace all" then changes nothing.
- Added `help_window` and `HelpBook` (`console_ui.help_window`): help pages from a folder of Markdown files per language, with links, back and forward, contents and search.
- Added `i18n.fmt_size` and `i18n.fmt_size_both`, which write a number of bytes in one of four modes (`i18n.SIZE_MODES`): by 1024, by 1000, exact, or exact where it fits.
- Added `size_mode`, `folder_sizes`, `on_header`, `selected_size()` and `size_status()` to `FileList`. Without a `size_mode` nothing changes.
- Added `LocalDirSource.set_sizes`: sizes of folders that the application counted, which the order by size then uses.
- Changed: in a split pane or another layout container the mouse wheel goes to the child under the pointer, not to the focused one.
- Added theme parts for each kind of message: `dialog.info` to `dialog.danger`, `toast.info` to `toast.danger`, `log.info` to `log.danger`, and parts for the choice widgets. A part follows its template until a theme sets it. A log line with a level colours its whole row. A console_ui from before these parts refuses a theme file that holds a part name with a dot.
- Added `draw_message_box`, `draw_toast`, `message_box_size` and `toast_width`, to draw a box or a toast without opening one.
- Changed: `App.run()` asks the terminal once what it can draw (kitty graphics, sixel and its number of colours, the cell size in pixels), waiting one second at most; `Image` with `auto` takes the best of what answered. `App.graphics_found` holds the answer; `CONUI_GRAPHICS` (`sixel`, `kitty` or `cells`) or `termgfx.tell()` sets the choice by hand. A program in a `ShellTerminal` gets `cells`.
- A sixel picture has a palette of its own, as large as the terminal said (16 to 1024 colours), with dithering; a picture with few colours keeps them.
- Added zoom and pan to `Image` with `fit="contain"`: `zoom_to`, `zoom_step`, `pan` and `can_pan`, from 10 to 400 percent of the size at which the picture fits. Only the part in view is encoded; `picture_at` is the place for a source with more pixels.
- Added SVG pictures, drawn by the optional compiled module `console-ui-svg` 1.2.0 (`tools/build-svg.sh`, Windows: `tools\build-svg.ps1`), which is built on the crate resvg. `Image` draws them anew at every size and zoom, text with the fonts of the system. Nothing a file names is opened: no other file, address or font. Without the module the picture is the line "SVG needs the module console-ui-svg".
- SVG pictures are drawn in a helper process: a file that breaks the drawing costs that picture, not the app. It starts with the first SVG, ends with the app or after 5 minutes without one, and may use 1.75 GiB at most. A drawing without a deadline ends after 3 seconds.
- A file cannot make the drawing of an SVG deeper, longer or larger than its bounds by references, style sheets, inherited values, filters, masks or dashes. A filter that draws another element of the file is refused.
- Added `imagefmt.Drawing` (a `Bitmap` with `own`, `note`, `at` and `part`), `is_svg`, `decode_svg`, and `svg_missing()`, which says why no SVG can be drawn here, or `""`; `size=` for `load`, `load_frames` and `decode`; and `Image.draw_seconds`, the time a drawing for a frame may take.
- Demo: the Dialogs page shows the form, the popup menu, a copy job with its progress box and a `PathField`; its Save as button opens on an existing name, so the warning shows.
- Demo: new page "Drag and drop" with two windows of files, a remembered layout and a window moved with the keys.
- Demo: the date field of the Inputs page types a date by itself; a new page `themeparts` shows the kinds of box, toast and log line; the About box shows the logo, and the system menu is first.
- ConVU 1.2.0: PNG, GIF, BMP, PGM, PPM and baseline JPEG files open as pictures, and animated GIFs play. F4 switches between the picture and its bytes in hex. Pictures decode in the background, one at a time. A picture that would take more than about two seconds to decode opens in hex with the reason; without `console-ui-core` that includes photographs above about one million pixels.
- ConVU 1.2.0: the time estimate for a picture also counts work that the stated size does not show: a second PNG header, a PNG colour key, GIF codes without pixels, empty GIF blocks, and oversized JPEG tables or stuffing. Such a file opens in hex with the reason.
- ConVU 1.2.0: a picture that is not decoded and scaled after two seconds is stopped and opens in hex with the reason, also when the estimate from its headers was too low.
- ConVU 1.2.0: added `convu.embed.describe(path_or_source, name=None)`: `"text"`, `"markdown"`, `"binary"`, `"image"`, `"archive"` or `"unreadable"`, from at most the first 64 KiB.
- ConVU 1.2.0: added `DocumentPane.show(session, *, discard=False)`, which replaces the document of a live pane; if the new document cannot be mounted, the old one stays on screen. Added `DocumentPane.release()`, which closes the file so that others can replace it, and keeps the drawn page with up to 1 MiB around it; a search, jump or preview that needs more ends with a message.
- ConVU 1.2.0: a source that delivers its bytes late is recognized as text, binary or picture when they arrive, and a source that raises shows the reason instead of ending the program. `save`, `save_as`, `reload` and `close` work in a `DocumentWorkspace` without the editor feature.
- ConVU 1.2.0: `convu.embed.DocumentWorkspace.reload` takes an optional `path` or `source`, and `save` takes an optional `path`, for a host that edits a private copy of a file.
- ConVU 1.2.0: added `DocumentHost.place(doc)`, the path File > Properties shows for a document, and `DocumentHost.reason(error)`, the text of an error. A host that edits private copies overrides them, so that the user does not read the path of the copy.
- ConVU 1.2.0: `p` on a picture, or View > Picture mode, steps through half blocks, quadrants, braille, sixel and kitty, of which only those the terminal has are offered. Until a mode is chosen it is kitty, else sixel, else half blocks. The choice is kept; `--pixel-engine` says what the terminal has.
- ConVU 1.2.0: `+`, `-` and `0` zoom a picture from 10 to 400 percent; the arrows, PgUp, PgDn, Home and End move over it, as do Ctrl with the wheel and a drag. Over 100 percent the pixels come from the file.
- ConVU 1.2.0: SVG files open as pictures where the module `console-ui-svg` is installed, always in the background. F4 goes from the picture to its text, to hex and back. Without the module the text opens and the last row says why. `describe(..., edit=True)` answers `"text"` for an SVG.
- ConVU 1.2.0: File > Properties (before: Information) shows the path, size, times and facts of the file, with the size scaled and exact, and computes a SHA-256, MD5 or CRC-32 on request. A host overrides `DocumentHost.properties`; `PropertiesBox` and `document_rows` are in `convu.embed`.
- ConVU 1.2.0: `DocumentPane(..., pictures="quad")` draws every picture in one mode, for a preview.
- ConVU 1.2.0: the About box shows the logo and the versions, and the `≡` menu is the first of the bar.
- ConTHEME 0.2.0: the Dialog tab shows a message box and a toast of every kind in place, a new tab shows the choice widgets, slots that paint nothing are marked, a long path in the status row is cut in the middle, and the list of parts scrolls with the wheel.
- ConTHEME 0.2.0: the About box shows the logo and the versions, and the `≡` menu is the first of the bar.
- conmux 0.2.1: a shell in a pane gets the `PYTHONPATH` the user had, or none, instead of the server's own, also after `conmux upgrade` and after a crash of the server.
- conmux 0.2.1: the About box shows the logo and the versions; the desk and the client have the `≡` system menu as their first menu.
- Added `tools/pack_linux.py`: install archives of convu, conmux and ConNAV for Linux machines without a network, in pure Python (not ConNAV) or with the compiled Rust parts for CPython 3.9 to 3.14, with file hashes, a component list, licence texts and notes for a security review. `--source` adds an archive that builds the Rust parts without a network. Every archive is installed, started and removed once before delivery. `--from` takes the programs from a checkout, from pypi.org (releases) or from test.pypi.org (pre-releases). See `docs/suite/offline-install.md`.
- ConNAV 0.1.0: new application (`apps/connav`, package `connav`), a file manager for Linux and Windows with two panels, a command line and a key bar, and a file engine of its own in Rust (`rust/connav-core`, `rust/connav-py`). It needs OpenSSH 8.5 or later to show what `ssh` asks. See `apps/connav/README.md`.
- ConNAV 0.1.0: panels with tabs, five views, sort orders, hidden files and a filter, selection by hand and by mask, quick search, drag and drop, hotlist, bookmarks, folder history, folder tree and a command palette (F11). Ctrl+Left and Ctrl+Right move the divider between the two panels by a column while the command line is empty.
- ConNAV 0.1.0: copy, move, rename, links, new folders, delete to the trash or for good, run as jobs with a list, pause and cancel. The progress box shows the file in hand, the whole job, time and speed.
- ConNAV 0.1.0: archives open as folders (zip, tar, tar.gz, tar.bz2, tar.xz); it packs zip, tar and tar.gz, extracts, and changes a local zip.
- ConNAV 0.1.0: compare two folders and synchronise them after a shown plan. Links are left out, gone through, or compared and copied as links; "Verify by content" reads each file again before it is replaced or deleted.
- ConNAV 0.1.0: find files by name and content, find a folder, temp panels, multi-rename with a preview, and a search for duplicates that deletes nothing.
- ConNAV 0.1.0: Properties (Alt+Enter), attributes and checksum files; sizes of folders are counted on request, and sizes are written in one of four ways (Shift+F8).
- ConNAV 0.1.0: a command line and a shell behind the panels, whose height Ctrl+Up and Ctrl+Down change; user menu and a command for each file.
- ConNAV 0.1.0: sessions for SFTP and SCP (through the system's `ssh`) and for FTP and FTPS, in a list with folders. On SFTP and SCP sites owners and groups have the names of the server's account files.
- ConNAV 0.1.0: what `ssh` asks is shown as a dialog. Cancel or Esc in such a question ends that `ssh` and what it started at once, also the second `ssh` of a jump host, so no empty answer goes to a server. Saved passwords and passphrases are encrypted under a master password.
- ConNAV 0.1.0: imports a session file of NetBox, with its passwords, into the list and the encrypted store.
- ConNAV 0.1.0: on an SFTP or SCP site a command typed on the panel runs on the server, and Shift+F11 opens a shell there.
- ConNAV 0.1.0: viewer and editor from ConVU, also for files on a site or in an archive, external programs and file associations, and a quick view (Ctrl+Q). Pictures have the picture modes and the zoom of ConVU, and SVG files are shown with the module `console-ui-svg`.
- ConNAV 0.1.0: a desk mode with movable windows for panels, shells, viewers and editors, and saved layouts. The window with a conmux session lists the sessions that run, to pick one of them or to type another name.
- ConNAV 0.1.0: Options > Preferences, help pages on F1, and the languages English, German, Hungarian, Spanish and French. The dialogs of the embedded viewer and editor stay English.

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
