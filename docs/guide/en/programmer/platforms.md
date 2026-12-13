# Platform backends

console_ui runs on Unix terminals (Linux; macOS uses the same code and is not tested yet) and on the Windows console, locally or over SSH. The platform code sits in two modules, `console_ui/keyboard.py` and `console_ui/keyboard_win.py`. Nothing above the keyboard layer branches on the platform. This page describes the two backends, `RawMode`, resize handling, the Esc delay and the environment variables that change them.

## Support matrix

console_ui is Linux first: the terminal stack (PTYs, the emulator, `LocalTerminal`) exists there, and Linux is where it was written and measured (WSL Oracle Linux 9.5, Python 3.9.21). Windows 10 and newer runs everything that does not need a PTY.

| Feature | Linux and other POSIX | Windows |
|---|---|---|
| Widgets, layout, themes, dialogs, mouse | yes | yes |
| Input backend | `termios` raw mode and `select` | `ReadConsoleInputW` |
| `App.add_reader` | any descriptor, selected with the terminal | sockets only, one reader thread each |
| `App.call_later`, `call_every` | yes | yes |
| `keyenc`, `vt`, `cellcodec`, `TerminalView` | yes | yes |
| `ptyproc`, `LocalTerminal` | yes | no: `OSError`; ConPTY is not supported and not planned |
| `Screen.cursor_shape` (DECSCUSR) | yes | sent; Windows Terminal is expected to honour it (not verified here) |
| `App.focus_events` | yes | no: see [Windows](#windows) |
| Rust accelerator (`console_ui_core`) | yes (optional) | yes (optional) |
| Demo "Shell" page | yes | not listed |

Python 3.9 is the floor on both. `tests/test_python_floor.py` rejects syntax and standard-library calls newer than 3.9. [Terminals inside an app](terminal.md) describes the new modules.

## The two backends

| | Unix | Windows |
|---|---|---|
| Module | `keyboard.py` | `keyboard_win.py` |
| Mechanism | `termios` and `tty` raw mode, `select`, `os.read` | `ReadConsoleInputW` and `WaitForSingleObject` |
| Mouse | SGR mouse: `?1002h`, or `?1003h` with `hover`, plus `?1006h` | Native `MOUSE_EVENT` records |
| Keys | Escape-sequence parser | `dwControlKeyState` and a virtual-key table |
| Resize | `SIGWINCH` sets a flag; the loop reads `console_ui.termsize.get_terminal_size()` | `WINDOW_BUFFER_SIZE_EVENT` becomes `("RESIZE", cols, rows, None)` |

On Windows, `keyboard.py` imports `RawMode`, `read_key` and `pump_input` from `keyboard_win` at import time. Code that uses `keyboard.RawMode` gets the right class on both platforms.

Both backends deliver the same key names and the same mouse tuples, so an application never branches on the platform. The names are listed in [Input](input.md).

## RawMode

`RawMode` is the context manager that puts the terminal in raw mode, switches to the alternate screen, hides the cursor and turns on mouse reporting. `TtyTransport.enter` builds one and enters it when `App.run()` starts.

### Unix

```python
RawMode(fd=None, hover=False, paste=False, kitty=False, focus=False)
```

| Argument | Effect |
|---|---|
| `fd` | The terminal file descriptor. `None` uses `sys.stdin.fileno()` |
| `hover` | Any-event mouse tracking (`?1003h`) instead of button-event tracking (`?1002h`). Motion with no button held arrives as `("MOUSE_MOVE", x, y, None)`. Off by default: on a slow link it floods the line with motion reports |
| `paste` | Bracketed paste (`?2004h`). A paste arrives as one `("PASTE", text)` event instead of one key per character |
| `kitty` | Pushes the kitty keyboard protocol's disambiguate flag (`ESC [ > 1 u`), so the terminal reports Shift+Enter, Ctrl+Tab and similar keys as CSI u sequences. Popped on exit |
| `focus` | Focus reports (`?1004h`): `FOCUS_IN` and `FOCUS_OUT` events |

Every option is off by default, so the default enter sequence is unchanged. The decoder always understands bracketed paste and CSI u sequences; the arguments only ask the terminal to send them. Exit releases every tracking mode either setting could have turned on, and restores the saved terminal settings even when the write fails. Only `__enter__` and `__exit__` import `termios` and `tty`, so constructing the object works on any platform.

`App.run()` passes `hover`, `paste` and `focus` from `App.hover`, `App.paste` and `App.focus_events`. To request the kitty protocol, call `RawMode(kitty=True)` or `transport.enter(kitty=True)` yourself.

### Windows

```python
RawMode(fd=None, hover=False, paste=False, kitty=False)
```

The Windows `RawMode` takes no `focus` argument. `App.focus_events = True` therefore fails on Windows: `run()` raises `TypeError: RawMode.__init__() got an unexpected keyword argument 'focus'`. Leave `focus_events` off on Windows.

| Argument | Effect |
|---|---|
| `fd` | Accepted for parity. The backend always uses the console handles |
| `hover` | Sets the module's hover switch. The console delivers motion records regardless; with the switch on, motion with no button becomes `("MOUSE_MOVE", x, y, None)` |
| `paste` | Accepted for parity. Has no effect: the backend reads native key records, so a paste arrives as keys |
| `kitty` | Accepted for parity. Has no effect: modifiers come from `dwControlKeyState` |

`App.run()` sets the hover switch from `App.hover` before it enters raw mode.

## Windows console details

The console backend sets the input mode in one `SetConsoleMode` call:

- It clears `ENABLE_QUICK_EDIT_MODE`. Otherwise conhost's text selection swallows every click. Clearing it requires `ENABLE_EXTENDED_FLAGS` in the same call.
- It does not set `ENABLE_VIRTUAL_TERMINAL_INPUT`. The backend reads native records, not VT-encoded input.
- It clears `ENABLE_PROCESSED_INPUT`, so Ctrl+C arrives as an ordinary key, `CTRL_C`.

Output gets VT processing. A dead console handle is reported once as the key `EOF`.

### The msvcrt fallback

A keyboard-only backend based on `msvcrt` ships alongside the console backend. It has no mouse and cannot detect a closed console. It is used:

- automatically, when the console backend fails to set up the console with an error other than `OSError`, or
- always, when `CONUI_WIN_BACKEND=msvcrt` is set before `console_ui` is imported. The variable is read once, at import.

Resize on the fallback comes only from the idle-tick size poll.

### No console attached

With no console on stdin or stdout, for example when both are redirected, entering `RawMode` raises:

```
OSError: stdin/stdout is not a console
```

It does not hang, and the msvcrt fallback raises the same error. Catch it and exit with a message:

```python
import sys

try:
    app.run()
except OSError as e:
    sys.exit("needs an interactive console: %s" % e)
```

## Resize

A resize arrives as a signal or an event, not by polling every frame.

- On Unix, `App.run()` installs a `SIGWINCH` handler that only sets a flag. The loop thread reads the new size before the next frame. The handler is installed only when `transport.wants_sigwinch` is True and `run()` is on the main thread.
- On Windows, the console backend turns `WINDOW_BUFFER_SIZE_EVENT` records into `("RESIZE", cols, rows, None)` tuples. They come out of `read_key()` and `pump_input()` with the keys and mouse events, and the app handles them like a `SIGWINCH`.
- The idle tick also asks the transport for its size: once a second while the `SIGWINCH` handler is installed (`App.RESIZE_POLL`), on every idle tick otherwise. That covers the msvcrt fallback and terminals with neither mechanism.

When the size changes, the screen buffer is resized, `App.on_resize(app)` is called, and the next frame is a full repaint. While a modal overlay is open, `on_resize` is held back so the page is not rebuilt under the dialog; it runs once the overlay closes.

## Esc delay

A bare Esc and the first byte of an escape sequence are the same byte. The Unix decoder tells them apart by waiting for a second byte. `keyboard.ESC_TIMEOUT` is how long, in seconds; the default is `0.03`.

`read_key` reads the module global each time it waits, so it can be changed at run time:

```python
from console_ui import keyboard
keyboard.ESC_TIMEOUT = 0.1
```

Or through the environment, read once when `keyboard` is imported:

```sh
CONUI_ESC_TIMEOUT=0.1 python3 run_demo.py
```

An unset, unparseable, negative or non-finite value falls back to 30 ms. The `esc_timeout` key of the configuration file, applied by `App.apply_config`, sets the same global. See [Configuration and environment](../user/config.md).

Raise the value when Esc is swallowed or arrow keys arrive as stray letters over a slow SSH link. Lower it when Esc feels slow on a local terminal. The Windows console backend reads native key records and does not use this delay.

## Web sharing

`examples/web_share.py` runs an app in a pty and is POSIX only. `examples/web_share_inproc.py` runs on Windows as well. See [Transport and embedding](transport.md#web-sharing).

## Environment variables

| Variable | Read by | Effect |
|---|---|---|
| `CONUI_ESC_TIMEOUT` | `keyboard.py`, at import | Seconds to wait after a bare Esc on Unix. Default `0.03` |
| `CONUI_WIN_BACKEND` | `keyboard_win.py`, at import | `msvcrt` forces the keyboard-only fallback on Windows |

## Next

- [Input](input.md): key names, mouse tuples and paste routing.
- [Transport and embedding](transport.md): the layer above `RawMode`.
- [Terminals inside an app](terminal.md): PTYs, the emulator and `LocalTerminal`.
