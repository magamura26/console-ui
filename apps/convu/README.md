# ConVU 1.2 Viewer & Editor

ConVU is a terminal viewer and text editor built on ConsoleUI. It uses the same paged file viewer as the ConMux file manager. It runs locally on Windows and Linux without a ConMux server.

## Run

From the repository root, run `python -m apps.convu README.md` with Python 3.9 or newer. ConVU uses the bundled ConsoleUI framework and the Python standard library. No installation or virtual environment is required.

From inside `apps/convu`, run `python . README.md`. The dot launches the current directory. Relative file paths resolve from your working directory.

To make the `convu` command available outside the checkout, optionally install both packages.

```sh
python -m pip install . ./apps/convu
convu
convu sample.md
convu -e
convu --edit notes.md main.py
convu test.json test.txt
convu --diff before.py after.py
```

From a ConMux shell, run the same installed command on local paths. Desk's F3 continues to handle embedded and remote files.

Open a directory to start the file picker there. Quote paths containing spaces. Use `--` before filenames starting with a dash. Multiple paths open in order, with the first readable file active. Reopening a path selects its tab. Invalid arguments exit with code 2. If every requested file fails to open, the command exits with code 1.

## Edit and save

Start with `python -m apps.convu -e draft.md` or `python . -e draft.md` inside the app directory. Ordinary launches open in the viewer. F6 switches between editing and viewing the same working bytes. A new name under an existing folder stays in memory until you save. Use `-e` without a name or Ctrl+N for an untitled buffer. Binary data, unsupported encodings, borrowed sources and archive members stay read-only.

| Keys in the editor | Action |
| --- | --- |
| F2 or Ctrl+S | Save |
| Ctrl+Shift+S | Save As |
| Ctrl+Z / Ctrl+Y | Undo / redo |
| Ctrl+C / Ctrl+X / Ctrl+V | Copy / cut / paste |
| F7 or Ctrl+F | Find in the current buffer |
| Ctrl+H | Replace. Use Edit → Replace if the terminal sends Backspace |
| F4 | Inspect working bytes in hex and return |
| Tab / Ctrl+Tab | Indent / switch tiles |
| Esc | Cancel the operation or clear selection |

Use **Edit → Replace all** for one undoable change. Regular expressions run on encoded bytes, skip zero-length matches and support Python byte replacement templates such as `\1`. Replace first selects the next match if none is selected. A `re:` pattern is checked while you type it. A pattern that takes too long stops Replace all with a message, and nothing is changed. Hex queries only find matches. An edit clears byte bookmarks. Use the menus if the terminal cannot send a shortcut.

The editor's caret is a thin underline in insert mode and a full block in overwrite mode (Insert key). When the caret jumps two rows or more, or eight columns or more on its row, a short trail (`█▓▒░·`) runs from the old position to the new one in under a tenth of a second.

**View → Live Markdown Preview** shows the editor and rendered text side by side. Choose Markdown in View → Language for an untitled document. The preview refreshes about 180 ms after typing stops, without saving. The preview follows the cursor lazily. While the rendered line you edit is in the middle of the preview, the preview stays still. When the line reaches the top or bottom 10% of the preview, the preview scrolls along. After Page Up, Page Down or a jump, the line lands on the same row as the cursor. Scroll the preview with the wheel to look elsewhere; it returns to the cursor at the next cursor move or refresh that takes the line out of the middle. Drag the divider to resize the panes. Below 72 columns use F8 to switch sides. Toggle Live Markdown Preview again to restore the previous layout. Above 2 MiB rendering pauses until the text shrinks.

An asterisk marks unsaved changes. Editing a local file needs temporary space for a private copy. Esc stops preparation. Save streams to a temporary file beside the target and replaces it on success. A changed or missing file prompts for Reload, Save As, Overwrite or Cancel. Reloading dirty content requires confirmation. Symlinks point to the replacement. Other hard links retain the old bytes. Checks use file identity, size and timestamps. Another process can still change a file between the final check and replacement or restore matching metadata. Save before terminating the terminal. There is no crash recovery.

Double-click folders or `..` to navigate in Open and Save. Double-click a file to choose it. Tab to the path field to type a filename. Choose File → Open in folder to browse a directory tree before picking a file. The shared folder picker uses Enter to select, double-click to enter, Up to add one parent, and Esc to stop a scan or dismiss an idle picker.

## Read and navigate

The leftmost **≡** menu contains Help, Theme, Language, FPS counter, Uncapped frame rate, About and Quit. Theme changes apply to the session. Use **View** to select a language, turn off syntax coloring with Plain text, switch Markdown between preview and source, display spaces and line numbers, or highlight a byte range. Large jumps may leave the line number unknown until the viewer can count it. Highlight ranges use an inclusive start and exclusive end. Clear the range by submitting an empty input.

| Keys | Action |
| --- | --- |
| F11 | View → Zen mode fills the terminal with the active document. F11 or Esc restores the layout. |
| F1 / F9 / F10 | Keyboard guide / menu / quit |
| Ctrl+O / Ctrl+W / F5 | Open / close tab / reload local file |
| Ctrl+T / Ctrl+PgUp / Ctrl+PgDn | Search tabs by name / previous / next where the terminal reports the keys |
| F2 / F4 / F8 / f | Wrap / hex / encoding / follow end in source |
| p | On a picture: the next way to draw it |
| F7 or Ctrl+F | Find literal text as you type. Submit `re:pattern` for byte regex or `hex:de ad` for bytes. |
| Shift+F7 / Alt+F7 | Next / previous match |
| Alt+F8 | Go to a line, `50%`, `@8000` or `0x1F00` |
| Ctrl+B | Toggle a source bookmark. Use Search → Bookmarks to return. |
| Esc / F3 | Cancel, leave a comparison or close the active tab |
| Ctrl+Q | Quit |

Zen mode leaves one inverse row. It shows the cursor percentage, line and column when editing, or the percentage visible through the bottom of the viewport when reading source or hex. Markdown shows the rendered row and heading. The filename stays on the right. An asterisk marks unsaved edits.

Markdown preview and live preview require a Markdown filename (`.md`, `.markdown`, `.mkd`, `.mdown` or `.mdx`) or an untitled buffer explicitly set to Markdown.

In Markdown preview use `[` and `]` to select links and Enter to follow a heading. External destinations appear in a message. The preview uses ConsoleUI Markdown, including tables and highlighted fences. Images appear as links or alt text. It does not interpret arbitrary HTML. Preview is limited to 2 MiB. Source outlines cover Markdown headings and Python definitions up to 512 KiB and 500 entries.

### Pictures

**File > Properties** shows the path, size, times and facts of the open file, and computes a SHA-256, MD5 or CRC-32 checksum when you press its button.

PNG, GIF, BMP, PGM, PPM and JPEG files open as pictures, animated GIFs play. So do SVG files with the optional module `console-ui-svg`. F4 switches between the picture and its bytes in hex. For an SVG it goes from the picture to the text, to hex and back to the picture. **View → Picture** returns to it from any view, and **View → Source** shows the bytes as text. Find, bookmarks and Go to work on the bytes and switch to hex first. The last row shows the format, the size in pixels, the way the picture is drawn and the size of the file.

Press **p**, or select **View → Picture mode**, to step through the ways to draw a picture. The menu entry names the current one. **View → Picture in sixel** and **View → Picture in kitty** go straight to one, and are dim when the terminal does not have it.

| Mode | Drawn with | Works in |
| --- | --- | --- |
| half blocks | 1 x 2 pixels a cell, exact colors | Any terminal with Unicode |
| quadrants | 2 x 2 pixels a cell, two colors | Any terminal with Unicode |
| braille | 2 x 4 dots a cell, one color | Any terminal with Unicode |
| sixel | Pixels, by the terminal | Windows Terminal 1.22 or newer, WezTerm, foot, xterm started with `-ti vt340` |
| kitty | Pixels, by the terminal | kitty, WezTerm, Ghostty |

ConVU asks the terminal at its start what it can draw, and offers only that. Until you choose a mode it takes the best one: kitty, else sixel, else half blocks. An animated GIF starts in half blocks, where it plays. If the terminal does not answer within a second, over a slow line for example, there are only the three modes with cells. Start ConVU with `--pixel-engine kitty`, `--pixel-engine sixel` or `--pixel-engine sixel:1024` (the number of colors) to say what the terminal has, and `--pixel-engine blocks` to use cells only. Then nothing is asked. `CONUI_GRAPHICS` set to `kitty`, `sixel` or `cells` does the same for every ConsoleUI program and wins over the option.

Press **+** (or **=**) to zoom in and **-** to zoom out, in steps from 10 % to 400 %. At 100 % the whole picture fits the window, also after the window changes its size, and **0** goes back to that. The arrow keys move over a picture that is larger than the window, **PgUp**, **PgDn**, **Home** and **End** by a whole window. With a mouse, Ctrl and the wheel zoom about the pointer, and a drag moves the picture. The last row shows the zoom when it is not 100 %. Over 100 % the picture is decoded again when the file has more pixels than were kept. Where that takes too long, the kept copy is enlarged and the last row says `of a smaller copy`. An animated GIF plays on in the modes with cells.

Under a menu or dialog the picture shows in half blocks. An animated GIF stands still on its first frame in sixel and kitty. A large picture is decoded again when you change from cells to pixels, because more of it is kept: up to 2048 pixels on the longest side with `console-ui-core`, 768 in pure Python.

The mode holds for the next picture and the next start. It is `picture_mode` (`half`, `quad`, `braille`, `sixel` or `kitty`) in the block `apps.convu` of the ConsoleUI configuration file, `%APPDATA%\conui\config.json` on Windows and `~/.config/conui/config.json` elsewhere. `CONUI_CONFIG` names another file. A program that embeds ConVU shares the setting. In a terminal that does not have the saved mode the best one there is takes its place, and the setting stays.

A picture may have up to 16 million pixels, a file up to 61 MiB. Progressive and CMYK JPEG, compressed BMP and BMP with less than 24 bits per pixel are not supported. A picture that cannot be shown opens in hex, with the reason on its last row. An SVG opens as text then, also when the module is not there. An SVG is drawn anew at every size and zoom, in a helper process that starts with the first one and ends with ConVU or after 5 minutes without one. It opens nothing that the file names. The last row says when text or pictures inside it are not drawn. F6 edits its text. Larger pictures and every SVG decode in the background, one at a time.

ConVU estimates the time of a decode from the headers and opens a picture in hex when it would take more than about two seconds. A decode that is not done after two seconds is stopped with the same result. The estimate also counts work that the stated size does not show, such as a second PNG header, idle GIF codes or oversized JPEG tables. With `console-ui-core` that is rare: a photograph of 16 million pixels passes. Mostly large 16-bit pictures and large GIF animations reach the limit. In pure Python the limit is near one million pixels for a photograph, 0.7 million for a PNG with transparency and 3.9 million for an 8-bit PPM.

## Compare

Open two tabs and select **Compare → Tile** to scroll them independently. In viewer mode Tab moves focus. Use Ctrl+Tab while editing. Drag the divider to adjust widths. Below 36 columns the focused tile fills the workspace. **Compare → Difference** compares snapshots of the source, including line endings. Use **n / N** to jump between hunks, **m** to change split or unified layout, Enter to expand a fold, and the arrow keys to scroll. Below 56 columns a diff uses unified layout. Unsaved sides show revision markers. Use Compare → Compare with saved to check a modified buffer against its last saved file. Refresh comparison rebuilds a stale diff.

Text comparisons allow up to 2 MiB, 20,000 lines and 16 KiB per line per side. The viewer escapes controls with ␛ and marks a missing final newline with ␛EOF. Repetitive inputs with more than a million candidate line pairs fall back to tiles. Binary and mixed comparisons match bytes at equal offsets, up to 16,384 rows of 16 bytes per side. Larger files remain available in the paged viewer.

Use **File → Open archive** for a ZIP or uncompressed TAR. Choose a regular member up to 8 MiB from archives up to 64 MiB with at most 4,096 entries. No files are extracted to disk. Archive members are read-only. Nested archives are unsupported.

## Embed in another ConsoleUI application

Run `python -m examples.convu_embed README.md` from the checkout for an independent source viewer and an initially empty scratch editor. The example uses its own menu and deliberately discards notes only after confirmation.

```python
from console_ui.app import App
from convu.embed import DocumentHost, DocumentWorkspace

app = App()
workspace = app.add(DocumentWorkspace(
    DocumentHost(app), features={"viewer", "editor", "open", "tabs", "compare"}
))
workspace.x, workspace.y, workspace.w, workspace.h = app.page_rect()
workspace.open_path("notes.md")
workspace.set_mode("editor")
```

Use `apps.convu.embed` in the checkout and `convu.embed` when installed, never both in one program. The host supplies the event loop, resize handling, menu and shortcuts. Bind actions from `workspace.commands()` through `workspace.invoke(id)`. A command with a state, such as `picture_mode`, names it in `command.text()`. `pane.zoom_picture(step)` and `pane.pan_picture(x, y)` do what the keys do. A pane with `pictures=` set has no zoom. `picture_modes(app)` gives the picture modes the terminal has, `picture_mode(app)` the one a picture opens in. A host that draws a window of its own over ConVU switches `screen.graphics_enabled` off while ConVU draws, or a sixel or kitty picture covers that window. Call `workspace.request_close(callback)` before quitting. Only quit when the callback receives True. For a single pane, pass a `DocumentSession` and host to `DocumentPane`. Detach preserves the session. Dispose releases it. Injected sources are borrowed by default. Use `owns_source=True` to transfer ownership.

### Ask what a file is

`describe(path_or_source, name=None, *, edit=False)` returns `"text"`, `"markdown"`, `"binary"`, `"image"`, `"archive"` or `"unreadable"` without building a view. It reads at most the first 64 KiB with the detection a session uses. A source has no file name, so pass `name` to recognize Markdown. `"archive"` means a ZIP or an uncompressed TAR. A session opens those in hex. A folder, a missing file, or a source that raises an exception is `"unreadable"`. With `edit=True` an SVG is `"text"`, for a host that wants to know what the editor takes. A source whose first bytes have not arrived is `"text"`, or `"markdown"` by its name.

### Change the document of a pane

```python
from convu.embed import DocumentSession

session = DocumentSession.open(path)    # OSError when the file cannot be opened
shown = False
try:
    shown = pane.show(session)
finally:
    if not shown:
        session.close()
```

`DocumentPane.show(session, *, discard=False)` replaces the document, disposes the old session and closes its file. The pane keeps its focus, position and size. The result is False when the old document is being saved, or has unsaved changes and `discard` is not set. It raises `ValueError` when the pane cannot show the new session, for example a closed one. After any exception the old document is on screen again. In all these cases the new session is still yours to close. Markdown opens as source. Call `pane.set_mode("markdown")` for the preview. Pictures open as pictures, and `pane.invoke("hex")` switches to hex and back.

`DocumentPane(session, host, pictures="quad")` is for a preview that shows one file after the other. It draws every picture in that mode, an animated GIF as its first frame, whatever mode the user has saved. The saved mode stays as it is and **p** does nothing there.

### Show a source of your own

`DocumentSession.from_source(source, name, owns_source=True)` shows bytes from anywhere, for example a `BlockSource` that fetches them over a network. A read may return `PENDING`. When the first bytes arrive the pane decides between text, hex and picture. A source that opens its file on a thread of its own has an attribute `opened`, False until its size is known. The pane then decides after its next "data" notice. A picture waits for its bytes without holding a thread.

A picture of more than 64 KiB is read on a thread of its own, so the source must allow reads from another thread, as `BlockSource` does. A source should report a failure through `error`. If `read` raises instead, the pane shows the reason and stays usable.

### Let others change the file

An open viewer keeps its file open. On Windows others can still delete, rename, write or truncate the file, but they cannot replace it with another file or rename the folder it is in. Call `pane.release()` first. It closes the file and keeps the drawn page, with up to 1 MiB of the file around it. A file of up to 1 MiB stays fully readable. In a larger one a search, a jump or a preview that needs other parts ends with the message `File released. Reload to read on.` Editing continues, because the editor works on a private copy. A switch to the editor that is still copying the file is cancelled, no event reports it, and the viewer stays. Call `show()` with a new session, or `workspace.invoke("reload")`, to read the file again. The result is False during a save and for sources you supplied. For a workspace, release each pane in `workspace.panes.values()`.

### Save from a hosted editor

A `DocumentPane` alone cannot save. Use a `DocumentWorkspace` without the features you do not need. `save`, `save_as`, `reload` and `close` are always among its commands.

```python
workspace = app.add(DocumentWorkspace(DocumentHost(app), features=("viewer", "editor")))
workspace.x, workspace.y, workspace.w, workspace.h = app.page_rect()
workspace.open_path("notes.txt")
workspace.set_mode("editor")
app.focus_idx = 1               # the document, after the tab row

workspace.invoke("save")        # also save_as, reload and close
workspace.request_close(lambda closed: app.quit() if closed else None)
```

`save` returns before a long save ends. The host's `notify` then receives an event of kind `saved`, and `closed` after a document closes. The commands bring their own questions about conflicts, overwriting and unsaved changes. With `features=("viewer",)` there is no editor, but the same four commands work. They save what the host changed itself through `doc.promote()` and `doc.buffer.edit()`. Run `python -m examples.convu_embed --edit notes.txt` for a complete host.

### Edit a private copy

A host that opens files itself, for example out of an archive or from a server, gives the workspace a private copy and sends the saved copy back. ConNAV (`apps/connav/ui/viewer.py`) does this. `workspace.save(path=...)` saves to a path the host has chosen, without a dialog. `workspace.reload(doc, path, source)` reads the document again from another copy or source.

ConVU shows the path and the facts of a document under **File > Properties**, and the message of a system error names a file. Both would be about the copy. Override these methods of `DocumentHost`:

- `place(doc)` returns the path the user reads. The default is `doc.path`.
- `properties(doc)` shows **File > Properties**. The default shows the facts of the file `doc.path` under the path of `place(doc)`. `PropertiesBox` of `convu.embed` is the dialog for a box of your own, and `document_rows(doc)` gives the rows about the open text.
- `reason(error)` returns the text of an exception, or of a message. The default is `str(error)`.

```python
class Host(DocumentHost):
    def place(self, doc):
        return "backup.zip/notes.txt"

    def reason(self, error):
        return getattr(error, "strerror", None) or str(error)
```

## Verification

Run `python -m pytest -q apps/convu/tests` from the repository root. The test matrix covers Windows with Python 3.14 and Linux under WSL with Python 3.9. ConsoleUI's headless harness checks keyboard and mouse events, framing, themes and resizing. The installed Linux command also runs in a pseudo-terminal.

### Local performance sample

Run `python -S -m apps.convu.tests.benchmark` from the checkout. The fixture uses 256 Markdown sections at 100 × 30 cells and 20 single-key frames. Startup includes the app and first headless frame after imports. The refresh measurement includes a 190 ms wait. Peak allocation measures Python allocations during promotion only. These are sample timings, not guaranteed limits.

| Metric | Windows 3.14 | WSL Linux 3.9 |
| --- | ---: | ---: |
| First paint | 59 ms | 318 ms |
| Median key and frame | 2.91 ms | 3.74 ms |
| Initial live render | 8.55 ms | 9.72 ms |
| Debounced refresh | 206 ms | 202 ms |
| 1,000 literal replacements | 2.11 ms | 2.03 ms |
| Stop after a 256 KiB chunk | 0.237 ms | 0.031 ms |
| Peak traced allocations for a 16 MiB snapshot | 771 KiB | 522 KiB |
