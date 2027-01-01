# Terminals inside an app

console_ui can run a program on a pseudo-terminal and show it in a widget: a shell, vim, less. The pieces are separate modules, and the headless ones load no UI code, so a server or a command-line tool can use them too. This page describes each piece, then `LocalTerminal`, which joins them in one process. It was added for the conmux terminal multiplexer, which builds on the same modules; conmux itself is not part of console_ui.

## Support matrix

| Piece | Linux and other POSIX | Windows |
|---|---|---|
| `App.add_reader`, `remove_reader` | yes: the loop selects on the descriptors with the terminal | sockets only, through one reader thread per socket; another descriptor raises `ValueError` |
| `App.call_later`, `call_every` | yes | yes |
| `keyenc`, `vt`, `cellcodec` | yes | yes (pure code) |
| `TerminalView`, `GridSource`, `MirrorSource` | yes | yes |
| `ptyproc` | yes | no: every function raises `OSError` |
| `LocalTerminal` | yes | no: the constructor raises `OSError`; the module imports |
| `App.shell_window()` | yes, via `LocalTerminal` | yes, via ConPTY |
| `Screen.cursor_shape` | yes | yes (not verified here: Windows Terminal is expected to honour DECSCUSR) |
| `App.open_menubar`, `config.load(app=...)` | yes | yes |
| Lazy package init | yes | yes |

Linux and Windows both run the shell window tests. macOS uses the POSIX code path and has not been tested here.

## Lazy package init

`import console_ui` runs `console_ui/__init__.py`, which imports no UI module. `App`, `Screen`, `widgets`, `themes`, `i18n`, `transport` and the other submodules load on first access (PEP 562), so `from console_ui import App`, `from console_ui import *` and `console_ui.widgets` behave as before.

| Import | Loads from console_ui |
|---|---|
| `import console_ui` | nothing but `_lazy` |
| `import console_ui.ptyproc`, `keyenc`, `cellcodec` | the module itself |
| `import console_ui.vt` | `vt`, `vt_parser`, `vt_history`, and `screen` with `_accel` (character widths) |

A test (`tests/test_conui_headless_import.py`) runs these imports in a fresh interpreter and fails when `app`, `widgets`, `menus`, `forms`, `themes`, `i18n`, `transport` or `keyboard` appear. Measured on WSL (warm cache, best of 3): `import console_ui` costs 14 ms and 204 kB since the lazy init, 115 ms and 4 660 kB before; the set `vt`, `cellcodec`, `keyenc`, `ptyproc` costs 58.9 ms and 4 460 kB, almost all of it `screen` and the accelerator, and `console_ui.app` costs 84.3 ms and 4 872 kB.

## ptyproc

```python
from console_ui import ptyproc

pid, fd = ptyproc.spawn(["bash", "-l"], 80, 24, env=env, cwd=home)
ptyproc.set_size(fd, 120, 40)       # the program gets SIGWINCH
ptyproc.get_size(fd)                # (120, 40)
ptyproc.echo_off(fd)                # True while it reads a password
```

`spawn(argv, cols=80, rows=24, env=None, cwd=None)` opens a PTY, forks, makes the child a session leader with the PTY as controlling terminal and as stdin, stdout and stderr, and execs it. It returns `(pid, master_fd)`. The master is blocking and close-on-exec; call `os.set_blocking(fd, False)` to drain it to `EAGAIN`. `env` replaces the environment (None keeps the caller's); `cwd` None keeps the caller's. A failure before the program runs (missing program or directory, not executable) raises `OSError` in the parent with the child's errno, and the child is already reaped. Reading the master after the child and every other holder of the slave have gone raises `OSError` (`EIO` on Linux): that is the end of output. The caller reaps the child with `os.waitpid`.

The module imports the standard library only and works on Python 3.9 (no `os.login_tty`, no `termios.tcsetwinsize`). On Windows every function raises `OSError`.

## keyenc

`keyenc` turns the events an `App` delivers back into the bytes a terminal program expects, using the program's current terminal modes. It is the inverse of `keyboard._decode`.

| Function | Input | Output |
|---|---|---|
| `encode_key(name, modes)` | a key name: `"a"`, `"ENTER"`, `"CTRL_RIGHT"`, `"ALT_x"`, `"F5"` | bytes; `b""` when the name has no encoding in that mode |
| `encode_mouse(ev, modes)` | `("MOUSE_DOWN", x, y, btn)` and the other mouse tuples, `x`, `y` 0-based cells | X10, normal or SGR report; `b""` when the program did not ask for that event |
| `encode_paste(text, modes)` | pasted text | bracketed (mode 2004) or raw; `ESC [ 201 ~` is removed from the text, every `ESC` when bracketing is off |
| `encode_focus(gained, modes)` | focus in or out | `ESC [ I` / `ESC [ O` when mode 1004 is on |

`modes` is a `keyenc.Modes` (or a dict or any object with the same attribute names, such as `Vt.modes`): `decckm`, `keypad`, `bracketed_paste`, `mouse_mode` (0, 9, 1000, 1002, 1003), `mouse_sgr`, `focus_events`, `kitty_flags`. Decoding is lossy in a terminal: in legacy mode `CTRL_I` and `TAB` are one byte, `ALT_A` loses its case, and a few combinations have no code and are dropped. The module docstring lists each class.

## vt

`vt.Vt` is a terminal emulator in pure Python. `feed(data)` takes the bytes (or text) a program wrote, cut anywhere, never raises, and keeps the screen they describe.

```python
from console_ui.vt import Vt

vt = Vt(80, 24, history_limit=10000, on_reply=pty_write)
vt.feed(b"\x1b[31mred\x1b[0m\r\n")
ch, fg, bg, at = vt.row(0)          # four lists of 80 entries, Screen vocabulary
vt.cursor()                         # (x, y, visible, shape 0-6)
vt.resize(100, 30)                  # no reflow
```

| Member | Meaning |
|---|---|
| `cols`, `rows`, `resize(cols, rows)` | size; shrinking keeps the cut cells until something overwrites them |
| `gen`, `top`, `epoch` | generation (grows per `feed` that changed anything); absolute line number of the first visible row (grows as lines scroll into history); grows when a mirror of the grid is void (resize, alternate screen, reset, style compaction) |
| `rows_since(gen)` | `[(y, row)]` of the visible rows written after `gen` |
| `row(y, palette=None, default_bg=None)` | `(ch, fg, bg, at)` for `Screen`: colours as `"#rrggbb"` or None for the default; `palette` gives the 256 indexed colours (xterm's when None); cached per row generation |
| `cursor()`, `modes`, `title`, `cwd`, `marks`, `bells` | cursor, terminal modes (names in `vt.Modes`), OSC 0/2 title, OSC 7 directory, OSC 133 marks, BEL count |
| `history_first`, `history_rows(first, count)`, `history_text(...)`, `lines(first, count)` | scrollback by absolute line number |
| `snapshot()`, `restore(data)` | the whole state as self-contained bytes |
| `on_reply(bytes)` | what the terminal answers to the program: write it to the PTY |
| `on_clipboard(selection, data)` | an OSC 52 write; without the callback it is dropped |

Cells are `[glyphs, style ids, generation]` rows with the style table in `Vt.styles`; a colour is kept as the program sent it (default, index 0-255, RGB). History is stored compact (trimmed text plus style runs, then zlib blocks) and addressed by absolute line number.

**Emulated** (`TERM=xterm-256color`): the DEC ANSI parser with incremental UTF-8; cursor movement, erase, insert and delete, scroll regions, origin mode, autowrap with pending wrap, tabs, DEC special graphics, save and restore cursor, alternate screen (47, 1047, 1049); SGR with 16, 256 and truecolor colours, semicolon and colon forms, underline colour, bold, dim, italic, underline (double and curly are drawn as underline), blink, reverse, hidden, strike, overline; modes DECCKM, DECKPAM, 2004, 1000 to 1006, 1004, 2026, DECTCEM, DECSCUSR; OSC 0/2, 7, 8 (links), 10/11/12 queries, 52 (write, through a policy callback), 133; replies to DA1, DA2, DSR, DECRQM, XTVERSION. A test walks every string capability of the `xterm-256color` terminfo entry through the emulator (`tests/test_conui_vt_terminfo.py`); a corpus of recorded streams (bash, vim, less, man, top, `ls --color`, a git graph, a progress bar, a truecolour gradient and a script that draws like htop) has golden final grids (`tests/vt_corpus/`).

**Not emulated or not answered**: left and right margins (DECLRMM, DECSLRM); DECCOLM (accepted, the width does not change); sixel and kitty graphics (the strings are dropped); the title report `CSI 21 t`, DECRQSS and an OSC 52 read are never answered, so text a program printed cannot be typed back into the shell; ENQ has no answerback; DA3 has no answer. The emulator does not reflow lines on resize. Real htop was not run through it (htop is not installed on the test box).

Measured on WSL (Python 3.9.21, 200x60 grid, best of 5, `python3 -m tests.bench.vt`): plain text 108.1 MB/s in 64 KiB chunks and 20.5 MB/s in 1 230-byte chunks, coloured log 12.2 MB/s, vim scrolling 17.3, full-screen repaints 13.3, `ls --color` 10.3, unicode text 3.0; `rows_since` 1.39 us; hot grid 156 568 bytes; 10 000 lines of history 702 215 bytes. A PTY itself delivered 42.0 MB/s of `cat` on that box, so the emulator is not what limits a plain-text flood.

## cellcodec

`cellcodec` is one compact byte format for cell rows: diffs, keyframes, recordings. `Mirror` decodes it into rows of the same shape `Vt` keeps, and `screen_table` / `expand_row` turn those rows into `Screen` vocabulary. The format is specified in [`docs/cellcodec.md`](../../../cellcodec.md); `console_ui/cellcodec.py` is the reference implementation, standard library only.

## TerminalView, GridSource and MirrorSource

`TerminalView(x, y, w, h, source, sink=None, fg="text", bg="winBg")` (`console_ui/widgets_term.py`) draws a grid that something else keeps. It never parses terminal output. What it reads is a `GridSource`:

| Member | Meaning |
|---|---|
| `cols`, `rows` | size of the grid |
| `row(y)` | `(ch, fg, bg, at)` of visible row `y`: four lists, one entry per column, colours as role names or `"#rrggbb"` (never None) |
| `cursor()` | `(x, y, visible, shape)`, shape None or DECSCUSR 0-6 |
| `gen`, `top`, `epoch` | as on `Vt`; the view redraws everything when `epoch` changes |
| `rows_since(gen)` | the `y` that changed after `gen` (default: all) |
| `history`, `history_row(line)` | optional: lines above `top` for scrolling back; `history_row` returns None for a line not at hand |

`MirrorSource(mirror)` makes a `cellcodec.Mirror` a source. `widgets_localterm.VtSource(vt, palette, fg, bg)` makes a `Vt` one: default colours become the roles `fg` and `bg`, so they follow the theme, and history comes from `Vt.history_rows`.

The view writes its rectangle every frame but re-reads only the rows the source reports as changed. While it has the focus it passes keys, pastes and mouse events to `sink(event)`, which returns True when it took the event; a mouse event the sink does not take selects text, and the wheel scrolls the history. Shift+PgUp enters copy mode (arrows, PgUp, PgDn, Home, End, Space to select, Enter or `y` to copy through `App.copy`, Esc or `q` to leave). `view.capture` can be installed as `App.key_capture` so the view also gets Tab, F10, Alt+letters, Ctrl+C and Ctrl+Q; keys in `view.pass_keys` still go on to the app.

## Shell in a window

Call `app.shell_window()` from a button or key handler to open the user's shell over the current screen. Try it with `python run_demo.py --page system` and **F4**. **F6** still hands the whole terminal to the shell.

```python
status = app.shell_window(title="Shell", cwd=project_dir)
```

The window is modal. The app keeps drawing and processing timers while the shell has the keyboard. Drag the title to move it or the bottom-right corner to resize it. Double-click the title or press **F11** to maximise or restore. **F12** or the close button ends the shell and returns `None`. A normal exit returns the child's exit status. Startup errors raise `OSError`.

The optional first argument is an argument list, for example `["bash", "--noprofile"]`. The default is `$SHELL` or `/bin/sh` on POSIX and `%COMSPEC%` or `cmd.exe` on Windows. The Windows backend uses a pseudoconsole and pipes. Both backends use the same terminal emulator and view.

ConNAV puts the same widget, `ShellTerminal` (`console_ui/widgets_shell.py`), behind its panels on Windows. On POSIX it uses `LocalTerminal`.

## LocalTerminal

`LocalTerminal` (`console_ui/widgets_localterm.py`) runs one child on a PTY inside the app: `ptyproc` starts it, `Vt` keeps its screen, a `TerminalView` draws it, and `App.add_reader` wakes the loop when it prints. No thread, no polling while the child is quiet.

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

Constructor: `LocalTerminal(app, argv=None, x=0, y=0, w=80, h=24, env=None, cwd=None, on_exit=None, on_title=None, history_limit=10000, palette=None, fg="text", bg="winBg", kill_after=1.0, clipboard=False)`.

| Argument | Meaning |
|---|---|
| `argv` | program and arguments; default `[$SHELL or "/bin/sh"]` |
| `x, y, w, h` | place the view and give the first terminal size; in a layout the view's size wins and the terminal follows it |
| `env` | mapping added to a copy of `os.environ`; a value of None removes the variable. `TERM=xterm-256color` and `COLORTERM=truecolor` are always set |
| `cwd` | the child's working directory |
| `on_exit(status)` | called once; `status` is the exit code, or `-N` after signal N |
| `on_title(title)` | called when the child sets a new title (OSC 0 or 2) |
| `history_limit` | lines of scrollback in memory |
| `palette` | 256 (or 16) `"#rrggbb"` entries for the indexed colours; xterm's when None. The 16 ANSI colours are not part of a theme, so they stay as given |
| `fg`, `bg` | the roles the default colours map to |
| `kill_after` | seconds between SIGHUP and SIGKILL in `close()` |
| `clipboard` | True lets the child write the clipboard through OSC 52 (`App.copy`); a read is never answered |

A child that cannot start raises `OSError` from the constructor; on Windows the constructor raises `OSError` with a message that names the missing PTY.

| Member | Meaning |
|---|---|
| `view` | the `TerminalView` to add to the app or a layout |
| `vt`, `source` | the emulator and its `GridSource` |
| `pid`, `fd` | child and master descriptor (`fd` is None once it is closed) |
| `status` | None while the child runs; the exit code afterwards |
| `closed`, `reaped`, `running` | `close()` was called; `waitpid` returned; neither exited nor closed |
| `title` | the window title the child set |
| `write(data)` | raw bytes (or text) to the child |
| `send_key(name)`, `paste(text)` | encoded with the child's current modes |
| `resize(cols, rows)` | set the terminal size now (a view in a layout does it on its next draw) |
| `retheme()` | redraw after `source.palette`, `fg` or `bg` changed |
| `close()` | hang up and reap, see below; safe to call again |

Behaviour:

- **Output.** A reader callback reads the master (non-blocking) until `EAGAIN` or 256 KiB, calls `Vt.feed` once and invalidates the app. A flood leaves the loop room for input, timers and frames between two callbacks.
- **Input.** Keys, pastes and mouse events are encoded with `keyenc` using `Vt.modes` and written to the master. A write the child does not take at once is queued (at most 1 MiB; the rest is dropped and counted in `dropped`) and flushed when the child next prints and by a 5 ms timer that runs only while the queue is not empty. The loop never blocks on a write. A mouse event the child did not ask for is left to the view (selection, history scroll). The emulator's replies (cursor position, device attributes, colour queries) go back through the same path.
- **Size.** When a draw finds the view at another size, `Vt.resize` and `ptyproc.set_size` follow and the child gets SIGWINCH.
- **Exit.** The master is read to its end, the child is reaped with `waitpid(WNOHANG)`, `[exited N]` (or `[exited by signal N]`) is written into the screen, `status` is set, the master is closed and `on_exit` runs. On Linux 5.3 and later a `pidfd` watched through `add_reader` detects the exit even when a background process keeps the PTY open; without one, a timer with growing delay (5 ms up to 0.25 s) looks again, only while the child has closed the terminal but not yet exited. Keys after the exit are dropped; the mouse still selects and scrolls.
- **Close.** `close()` sends SIGHUP to the child's process group, closes the master, reaps the child when it is gone and sends SIGKILL after `kill_after` seconds when it is not, all through the app's readers and timers; nothing sleeps. Call it before the app ends; a child still running when the process exits gets SIGHUP from the kernel when the master closes.
- **Not verified.** The tests drive bash, vim and less through scripted keys on a `PipeTransport` (`tests/test_conui_localterm.py`). Use in a real terminal emulator, with a real keyboard and mouse, has not been checked by the author of this page.

The demo has a Shell page (`python3 run_demo.py --page terminal`, Linux only; the page is not listed on Windows).

## Related additions

`Screen.cursor_shape`, `App.open_menubar`, `config.load(app=...)` and the loop APIs are described in [Rendering](rendering.md), [Menus, help and dialogs](../user/menus-help-dialogs.md), [Configuration and environment](../user/config.md) and [Event loop and background work](event-loop.md).

## Next

[Platform backends](platforms.md) describes the Unix and Windows keyboard layers. [Transport and embedding](transport.md) describes `PipeTransport`, which the tests use to drive an `App` without a terminal.
