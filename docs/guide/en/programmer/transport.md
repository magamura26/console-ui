# Transport and embedding

Everything the runtime writes to or reads from the terminal goes through one object, `app.transport`, defined in `console_ui/transport.py`. The default talks to the real terminal. Another transport runs the same `App` inside a test, behind a WebSocket, or on any channel that carries bytes. This page describes the interface, the three transports the library ships, recording, and the web sharing examples.

## The Transport interface

`App(transport=...)` takes the object. Without it the app builds a `TtyTransport`.

| Method | Used for |
|---|---|
| `write(s)` / `flush()` | Frame bytes out: repaints, reveal passes, fades, OSC 52 copy, title, bell |
| `read_events(first_timeout)` | One input batch. Blocks up to `first_timeout` seconds and returns a list of decoded events: key names, mouse, `RESIZE` and `PASTE` tuples. May be empty |
| `size(fallback=None)` | `(cols, rows)`. Used for the start-up size and the idle-tick resize poll |
| `enter(hover=False, paste=False, focus=False, kitty=False)` / `exit()` | Raw mode on and off around `run()`. `exit()` is always called, even when `run()` raises |
| `inline_region` / `inline_resize(cols, rows)` | Inline mode: `enter(..., inline=N)` (passed only when set, with `inline_keep=False` only when the area is erased at exit) draws in N rows under the cursor. `inline_region` is `(top, rows)` or `None`; `inline_resize` lays the region out again for a new size and returns True when the app must repaint every cell. See [Inline mode and prompt()](inline-prompt.md) |
| `bg_color()` | The terminal background as `"#rrggbb"`, the colour the intro fade starts from, or `None` |
| `can_ask_graphics()` / `ask_graphics(kitty=True)` | Whether there is a terminal to ask what pictures it can draw, and the question with its answers for `termgfx.read_answers`, or `None`. `App.run()` asks once, after `enter` |
| `wake()` | Makes a `read_events` blocked in another thread return early. `App.post()` calls it |
| `input_pending()` | True when `read_events` would return input at once; never blocks. The loop asks before it composes an animation or idle-tick frame, and reads the input first. Default False |
| `last_write_s` | Attribute: seconds the last `write` and the `flush` after it took. `0.0` for a transport that does not measure. Pacing reads it |
| `set_title(s)` / `bell()` | OSC 2 window title, BEL |
| `wants_sigwinch` | Class attribute. `App` arms a `SIGWINCH` handler only when it is True |

The base class `Transport` gives every method a harmless default: `write` does nothing, `read_events` returns `[]`, `size` returns the fallback or `(80, 24)`, `bg_color` returns `None`, `wake` does nothing, `input_pending` returns False, `last_write_s` is `0.0`, and `set_title` writes an OSC 2 sequence with control characters removed. A subclass overrides what its channel has.

`App.run()` calls `enter` with `hover`, `paste` and `focus` from `App.hover`, `App.paste` and `App.focus_events`. It never passes `kitty`.

## TtyTransport

The default. It uses `keyboard.RawMode`, `keyboard.pump_input`, `keyboard.query_bg_color`, `sys.stdout` and `console_ui.termsize.get_terminal_size`, and looks each one up at call time. A test that patches one of those names, or `contextlib.redirect_stdout`, takes effect without touching the transport. `termsize.get_terminal_size` answers what `shutil.get_terminal_size` does, without importing `shutil`; patch it, not the `shutil` one.

- `enter` passes a keyword to `RawMode` only when it is True, so the default call is a bare `RawMode()`.
- `wants_sigwinch` is True everywhere except Windows. The Windows console backend delivers `("RESIZE", cols, rows, None)` tuples itself.
- `wake` writes one byte to a self-pipe that the POSIX input read also watches. On Windows it sets an event that the console read waits on together with the console input handle, so a blocked read returns at once there too.
- `write` hands a frame over in one piece. On POSIX, while `sys.stdout` is the stream the process started with, it encodes the string once and writes it to the descriptor until every byte is out. Everywhere else (a Windows console, a replaced `sys.stdout`, a stream without a descriptor) it is one `sys.stdout.write`. Either way `last_write_s` records the time.
- `set_title` on Windows calls `SetConsoleTitleW` and falls back to OSC 2 when that fails.

## PipeTransport

The in-process backend. Events go in through a queue, output goes to a list, and the size is fixed. It needs no patching.

```python
PipeTransport(cols=80, rows=24, events=None, stream=None)
```

| Member | Meaning |
|---|---|
| `feed(*events)` | Queues already-decoded events: key names, mouse tuples, `("PASTE", text)`. A single list argument is flattened |
| `resize(cols, rows)` | Changes `size()` and queues `("RESIZE", cols, rows, None)` |
| `close()` | Queues `"EOF"`, which quits the app |
| `out` | Every string written, in order. `text()` joins them; `clear()` empties the list |
| `titles`, `bells` | Every title set, and the number of bells |
| `entered` | True between `enter` and `exit` |
| `events` | The input queue. Pass your own `queue.Queue` to share it |
| `stream` | When given, an object with a `write` method that receives the output as well |

`bg_color()` returns `"#000000"`. `read_events` returns at most `keyboard.PUMP_MAX` events (64) per batch.

```python
from console_ui import App
from console_ui.transport import PipeTransport
from console_ui.widgets import Label, Button

tp = PipeTransport(80, 24)
app = App(transport=tp)
app.add(Label(2, 2, "Ready"))
app.add(Button(2, 4, "&Deploy", on_activate=lambda a: a.flash("Deploy started")))
tp.feed("ENTER", "CTRL_Q")
app.run()                        # returns when CTRL_Q is dispatched
assert "Ready" in "".join(app.screen.ch)
```

`CTRL_Q`, `CTRL_C` and `EOF` always quit. For tests with frame capture and golden files, see [Testing](testing.md).

## Write your own transport

Subclass `Transport` to put an `App` anywhere bytes flow: a WebSocket, a serial line, a bot. Write the ANSI output to the channel in `write`, and turn incoming bytes into events with the decoder the terminal uses:

```python
from console_ui import keyboard

buf = bytearray()
buf += received_bytes
events = keyboard.decode_bytes(buf)
```

`keyboard.decode_bytes(buf, flush=False)` decodes every complete event at the front of `buf`, a `bytearray`, and removes the bytes it used. An incomplete sequence at the end stays in `buf` for the next call. With `flush=True`, a lone trailing ESC becomes `ESCAPE` and any other partial tail becomes `UNKNOWN`. The function keeps no state of its own, so one buffer per connection is enough.

A transport that delivers its own `RESIZE` tuples leaves `wants_sigwinch` False. A transport whose `read_events` blocks implements `wake`, so that `App.post()` and `App.inject()` wake the loop at once instead of at the next tick.

`examples/web_share_inproc.py` is a complete example: its `WebSocketTransport` writes frames to a socket and feeds the browser's bytes through `keyboard.decode_bytes`.

## RecordingTransport

```python
RecordingTransport(inner, path)
```

Forwards every call to `inner` and logs each `write` with its offset from a `time.monotonic` start. `exit()` exits `inner`, then writes an asciicast v2 file to `path`: a header with the version, `inner`'s size and a timestamp, then one `[time, "o", text]` line per write. The clock restarts at `enter`. `set_title` and `bell` go straight to `inner` and are not in the recording.

Set `CONUI_RECORD` to a file name to record any app with no code change:

```sh
CONUI_RECORD=session.cast python3 run_demo.py
```

`run()` and `run_async()` then wrap the transport in a `RecordingTransport` for the length of the run and put the original back when it ends. The file is written when the app exits.

## Web sharing

Two servers in `examples/` put an app in a browser tab. They use only the standard library. The page loads xterm.js from cdnjs, and the WebSocket is implemented in `examples/wsproto.py`. Both servers serve the same page, from `examples/web_page.py`.

```sh
python3 examples/web_share.py                        # run_demo.py on http://127.0.0.1:8700/
python3 examples/web_share.py --cmd "python3 run_demo.py --page forms" --port 9000 --cols 100 --rows 34
python3 examples/web_share_inproc.py --app demo:build # one process, many apps, port 8701
```

| | `web_share.py` | `web_share_inproc.py` |
|---|---|---|
| Model | Runs the command unchanged in a pty, one process per connection | Runs a `build()` factory per connection, each app in its own thread, in one process |
| Transport | The app's own `TtyTransport`, on the pty | `WebSocketTransport`, decoding with `keyboard.decode_bytes` |
| Size | The browser sends its size first; the pty is created with that size set (`TIOCSWINSZ`), and later resizes arrive as `SIGWINCH` | Resizes arrive as JSON control frames |
| Default port | 8700 | 8701 |
| Platform | POSIX only (`pty`, `fcntl`, `termios`) | Any platform Python runs on |

Shared options: `--host` (default `127.0.0.1`), `--port`, `--cols` and `--rows` (size floors, default 80 and 24) and `--bg` (page background). `web_share.py` takes `--cmd`; `web_share_inproc.py` takes `--app module:factory` (default `demo:build`).

The page answers the OSC 11 background query with its own colour, so the intro fade works in the browser.

Neither server does TLS or authentication. Bind to localhost, the default, or put a reverse proxy in front. One App is one screen and one focus; for a view several people share, run `web_share.py` with tmux as the command.

## Next

- [Platform backends](platforms.md): what `TtyTransport` sits on.
- [Event loop and background work](event-loop.md): `post`, `run_async` and the loop pass.
