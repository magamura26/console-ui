# Inline mode and prompt()

Two ways to use console_ui in a command-line tool without taking over the whole screen. **Inline mode** runs a normal `App` in a few rows under the cursor: the shell's output stays above it and the last frame stays on screen when it quits. **`console_ui.prompt`** reads one line (or a yes / no answer, or a pick from a list) with history, completion, validation and masked input, and loads no UI at all.

## Inline mode

Set `inline` to the number of rows before `run()`:

```python
from console_ui.app import App
from console_ui.widgets import Label, ProgressBar

app = App(inline=4)            # or: app = App(); app.inline = 4
app.chrome = "none"            # no menu row and status bar: every row is the app's
app.add(Label(0, 0, "Exporting"))
bar = app.add(ProgressBar(0, 1, value=0, w=40))
app.call_every(0.1, lambda: setattr(bar, "value", min(100, bar.value + 2)))
app.call_later(6, app.quit)
app.run()
print("done")                  # printed under the kept frame
```

While it runs, `app.rows` is the region's height and `app.cols` the terminal width. Everything else works as in a full-screen app: widgets, focus, mouse, timers, dialogs. `examples/inline_progress.py` is a complete program.

| Attribute | Default | Meaning |
|---|---|---|
| `inline` | `0` | Rows of the region, at least 2 and at most the terminal height. `0` or `None`: full screen |
| `inline_keep` | `True` | At exit, keep the last frame and put the cursor on the line below it. `False` erases the area and leaves the cursor on its first row |
| `inline_region` | | Read only, while running: `(top, rows)`, the terminal row (1-based) of the app's row 0 and the height. `None` when not inline |

Both are also `App(inline=N, inline_keep=False)` keywords.

### What the terminal receives

At start the terminal is not switched to the alternate screen and not cleared. The app:

1. sends the usual enter string without `ESC[?1049h` and `ESC[2J` (hidden cursor, mouse reporting);
2. asks where the cursor is with `ESC[6n` and waits up to 0.2 s for the answer `ESC[row;colR`;
3. prints the line feeds that make room for N rows under the cursor, so the terminal scrolls when the cursor is near the bottom;
4. sets a scroll region over the N rows (`ESC[top;bottomr`, DECSTBM) and origin mode (`ESC[?6h`, DECOM).

Under origin mode every absolute cursor move counts from the region's first row, so both renderers (Python and Rust) draw inside the region unchanged. At exit the app resets origin mode and the region (`ESC[?6l ESC[r`) and moves the cursor below the area, or erases it with `ESC[J`.

A cursor that is not in column 1 (the program printed text without a newline) starts the region on the next line. A terminal that does not answer the cursor query (a dumb terminal, some multiplexers) gets the region on its last rows, as if the cursor were there.

### Resize and mouse

When the terminal changes size, the app resets the region, erases the rows the old frame may now occupy, asks the cursor position again and lays the region out anew; `inline` is clamped to the new height and the next frame paints every cell. A region that ended on the last row stays at the bottom.

Mouse reports arrive with rows relative to the region, so widgets see the same coordinates as in a full-screen app. A click, a wheel notch or hover motion over the shell's output above or below the region is dropped; a release or a drag that left the region still arrives (with a row outside `0 .. rows - 1`) so a drag ends properly.

### Transports and platforms

`transport.enter(inline=N)` receives the request (the keyword is passed only when set); `transport.inline_region` reports the region and `transport.inline_resize(cols, rows)` lays it out again. `PipeTransport` simulates a region on its last rows and converts fed mouse rows the same way, so inline apps are testable headless. See [Transport and embedding](transport.md).

| Platform | Inline mode |
|---|---|
| Linux, macOS, WSL (xterm, VTE, kitty, tmux, ...) | yes |
| Windows Terminal, conhost with virtual terminal processing | yes (the cursor position comes from the console instead of `ESC[6n`) |
| A Windows console without virtual terminal processing | full screen, with a `RuntimeWarning` |
| A terminal lower than 2 rows | full screen |

## prompt()

```python
from console_ui.prompt import prompt, confirm, choose

index = prompt("Index: ", default="main", history="~/.mytool_history",
               completer=["main", "_internal", "summary"])
token = prompt("Token: ", mask="*")
if confirm("Run the search?", default=True):
    fmt = choose("Output:", ["table", ("CSV file", "csv"), "json"])
```

`prompt(message="", default="", history=None, completer=None, validate=None, mask=None, multiline=False, out=None, keys=None)` returns the line. It raises `KeyboardInterrupt` on Ctrl+C and `EOFError` on Ctrl+D (Ctrl+Z on Windows) with an empty line. The line is drawn where the cursor is, with carriage return, erase-to-end-of-line and relative cursor moves only; one row under it shows a validation message or the completion candidates. A line longer than the terminal scrolls sideways. `out` is the stream written to (default `sys.stdout`). `examples/cli_prompt.py` is a complete program.

When stdin is not a terminal (a pipe, a file), `prompt`, `confirm` and `choose` read plain lines instead, so a tool built on them also runs in scripts.

| Argument | Meaning |
|---|---|
| `message` | The text before the line. Text up to its last newline is printed once above the line |
| `default` | The text the line starts with, editable |
| `history` | A list (updated in place), a file path, or a `History`. Accepted lines go to the end, an earlier copy is removed, at most 1 000 are kept. A file holds one entry per line with `\` and newlines escaped |
| `completer` | A list of words, or `completer(text, caret) -> [candidates]`. Candidates replace the word before the caret (from the last space) |
| `validate` | `validate(text) -> None` (fine) or the message to show; `False` shows a generic one. Enter is refused while the message stands |
| `mask` | `"*"` draws one mask character per character typed; `""` draws nothing. The text never reaches `out`; history, search and completion are off |
| `multiline` | Enter starts a new line; Enter on an empty last line or Alt+Enter accepts |
| `keys` | Rebinding, see below |

### Keys

The editing keys are named actions (`console_ui.actions`) in a keymap of their own:

| Keys | Action | Does |
|---|---|---|
| Enter | `prompt.accept` | Accept the line (multi-line: new line) |
| Alt+Enter | `prompt.submit` | Accept, also in multi-line mode |
| Left, Ctrl+B / Right, Ctrl+F | `prompt.left` / `prompt.right` | Character left / right |
| Ctrl+Left, Alt+B / Ctrl+Right, Alt+F | `prompt.word_left` / `prompt.word_right` | Word left / right |
| Home, Ctrl+A / End, Ctrl+E | `prompt.home` / `prompt.end` | Start / end of the line |
| Backspace / Delete | `prompt.backspace` / `prompt.delete` | Delete left / right |
| Ctrl+W, Alt+Backspace | `prompt.delete_word` | Delete the word left of the caret |
| Ctrl+K / Ctrl+U | `prompt.kill_end` / `prompt.kill_start` | Cut to the end / start of the line |
| Ctrl+Y | `prompt.yank` | Paste the last cut |
| Up, Ctrl+P / Down, Ctrl+N | `prompt.history_prev` / `prompt.history_next` | Walk the history (multi-line: move between lines first) |
| Ctrl+R | `prompt.search` | Search the history backwards |
| Tab | `prompt.complete` | Complete; a second Tab lists the candidates |
| Esc | `prompt.dismiss` | Hide the message or the candidates |
| Ctrl+C | `prompt.interrupt` | Raise `KeyboardInterrupt` |
| Ctrl+D (and Ctrl+Z on Windows) | `prompt.eof` | Empty line: raise `EOFError`; else delete right |

`keys` takes a dict of overrides in the config-file shape, the name of an application whose config block holds them under `"keys"`, or a ready `Keymap`. Without it the `"prompt"` block of the config file is read, so a user can rebind every tool that uses `prompt`:

```json
{"apps": {"prompt": {"keys": {"prompt.search": "CTRL_S", "prompt.yank": null}},
          "mytool": {"keys": {"prompt.accept": ["ENTER", "CTRL_J"]}}}}
```

`prompt(..., keys="mytool")` reads the second block. Only `prompt.*` entries are taken. See [Configuration and environment](../user/config.md) for where the file lives.

### History search

Ctrl+R shows `(search)'': ` in place of the message. Typing narrows to the newest entry that holds the text; Ctrl+R again goes to the next older match; Backspace shortens the text. Enter accepts the match, Esc or Ctrl+G puts the line back as it was, and any other key keeps the match and goes on editing it.

### confirm() and choose()

`confirm(message, default=False)` shows `message [y/N]` (or `[Y/n]`): `y` or `n` answer at once, Enter takes the default, and the answer is written after the question. `choose(message, options, default=0)` lists the options under the message with a `>` marker: Up / Down (the `prompt.history_*` keys) move it, a digit 1-9 picks directly, Enter picks the marked one. Options are strings or `(label, value)` pairs; the value is returned. When done, the list folds into one line `message label`.

### Testing a prompt

`Prompt(...)` is the editor `prompt()` runs: `feed(key)` handles one key, `render()` returns the bytes that bring the terminal up to date, and `run(read_key=..., raw=...)` takes a scripted key source and a stand-in for raw mode:

```python
import contextlib, io
from console_ui.prompt import Prompt

keys = iter(list("sea") + ["TAB", "ENTER"])
p = Prompt(completer=["search", "select"], out=io.StringIO(), width=40, keys={})
assert p.run(read_key=lambda: next(keys), raw=contextlib.nullcontext()) == "search"
```

The `prompt.*` ids and the keymap file block work as described in [Actions and keymaps](actions-keymaps.md).
