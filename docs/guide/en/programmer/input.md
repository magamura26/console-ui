# Input

This page describes the events an application receives: key names, mouse tuples, pastes and focus reports. It lists the order in which `App` routes them, the capture hooks that see them first, and the ways to create events in code.

## Events

The input layer delivers three kinds of event:

| Kind | Form | Example |
|---|---|---|
| Key | a plain string | `"a"`, `"€"`, `"ENTER"`, `"CTRL_RIGHT"` |
| Paste | a 2-tuple | `("PASTE", "first line\nsecond line")` |
| Mouse or resize | a 4-tuple | `("MOUSE_DOWN", 9, 4, 0)`, `("RESIZE", 120, 40, None)` |

`Widget.on_key(key, app)` receives the key strings. The mouse tuples reach the widget mouse methods, and a paste reaches `Widget.on_paste(text, app)`. `App` handles `RESIZE` itself. See [Widgets](widgets.md) for the widget methods.

A fourth kind arrives only when asked for (`keyboard.set_mod_events(True)`, or `"mods"` in `App.key_reports`): `("MODS", bits)`, a 2-tuple, when the held Shift, Alt and Ctrl keys change. `App` keeps the bits in `app.mods` (`keyboard.MOD_SHIFT` 4, `MOD_ALT` 8, `MOD_CTRL` 16), asks for a frame, and passes the event to no widget, no capture and no dialog.

## Key names

A printable character comes through as itself: `"a"`, `"A"`, `"é"`, `"€"`. The space bar is `" "`. Every other key is a name:

| Keys | Names |
|---|---|
| editing | `ENTER` `TAB` `BACKTAB` (Shift+Tab) `BACKSPACE` `DELETE` `INSERT` `ESCAPE` |
| cursor | `UP` `DOWN` `LEFT` `RIGHT` `HOME` `END` `PGUP` `PGDN` |
| function | `F1` … `F12` |
| control | `CTRL_A` … `CTRL_Z`. `CTRL_C` is always delivered as a key, never as a signal |
| alt | `ALT_a` …: Alt and a letter, in lower case |
| modified | a cursor, editing or function key with the held modifiers as prefixes, in the fixed order CTRL, ALT, SHIFT: `CTRL_RIGHT`, `SHIFT_UP`, `ALT_HOME`, `CTRL_SHIFT_RIGHT`, `CTRL_PGUP`, `SHIFT_DELETE`, `CTRL_F1`, `SHIFT_F11`, `SHIFT_ENTER` |
| focus reports | `FOCUS_IN` `FOCUS_OUT` (only when focus reports are on, see [Focus reports](#focus-reports)) |
| end of input | `EOF`, once, when stdin is closed or the terminal hangs up |
| unparsed | `UNKNOWN` |

Some control bytes have their own name and never arrive as `CTRL_` names. Ctrl+H is `BACKSPACE`, Ctrl+I is `TAB`, Ctrl+J and Ctrl+M are `ENTER`, and Ctrl+[ is `ESCAPE`. The table is `keynames.CONTROL_KEYS`, which the POSIX decoder and both Windows backends share.

Shift+Tab is always spelled `BACKTAB`, never `SHIFT_TAB` (`keynames.modified`). If a `SHIFT_TAB` arrives from another source, `App` treats it as `BACKTAB`.

The legacy Alt encoding (ESC followed by the character) is always lower case: Alt+Shift+A arrives as `ALT_a`. Alt with a digit or other character gives that character: `ALT_1`.

The spellings are the same on Unix and on Windows, so an application does not branch on the platform. See [Platform backends](platforms.md).

### Sample byte sequences

These are terminal byte sequences and what `keyboard.decode_bytes` returns for them. Every row was checked against the decoder.

| Bytes | Event |
|---|---|
| `\r` or `\n` | `ENTER` |
| `\t` | `TAB` |
| `\x7f` or `\x08` | `BACKSPACE` |
| `\x1b[Z` | `BACKTAB` |
| `\x1b[A` `\x1b[B` `\x1b[C` `\x1b[D` | `UP` `DOWN` `RIGHT` `LEFT` |
| `\x1b[H`, `\x1b[1~`, `\x1bOH` | `HOME` |
| `\x1b[F`, `\x1b[4~`, `\x1bOF` | `END` |
| `\x1b[2~` `\x1b[3~` | `INSERT` `DELETE` |
| `\x1b[5~` `\x1b[6~` | `PGUP` `PGDN` |
| `\x1bOP`, `\x1b[11~` | `F1` |
| `\x1b[15~` `\x1b[21~` `\x1b[24~` | `F5` `F10` `F12` |
| `\x01` `\x03` `\x11` `\x1a` | `CTRL_A` `CTRL_C` `CTRL_Q` `CTRL_Z` |
| `\x1ba`, `\x1bA` | `ALT_a` |
| `\x1b[1;5C` | `CTRL_RIGHT` |
| `\x1b[1;2A` | `SHIFT_UP` |
| `\x1b[1;3H` | `ALT_HOME` |
| `\x1b[1;6C` | `CTRL_SHIFT_RIGHT` |
| `\x1b[1;7D` | `CTRL_ALT_LEFT` |
| `\x1b[5;5~` | `CTRL_PGUP` |
| `\x1b[3;2~` | `SHIFT_DELETE` |
| `\x1b[2;5~` | `CTRL_INSERT` |
| `\x1b[1;5P` | `CTRL_F1` |
| `\x1b[23;2~` | `SHIFT_F11` |
| `\x1b[13;2u` | `SHIFT_ENTER` |
| `\x1b[13;5u` | `CTRL_ENTER` |
| `\x1b[9;5u` | `CTRL_TAB` |
| `\x1b[27;3u` | `ALT_ESCAPE` |
| `\x1b[97;5u` | `CTRL_A` |
| `\x1b[I` `\x1b[O` | `FOCUS_IN` `FOCUS_OUT` |
| `\x1b[99~` | `UNKNOWN` |
| `\x1b` alone | nothing yet; `ESCAPE` after the Esc wait, or with `flush=True` |

The modifier parameter in a CSI sequence is xterm's: 2 is Shift, 3 Alt, 5 Ctrl, and sums of them for combinations (6 is Ctrl+Shift, 7 Ctrl+Alt).

### kitty keyboard protocol

The decoder always understands kitty keyboard protocol sequences (CSI u): `SHIFT_ENTER`, `CTRL_TAB`, `CTRL_ENTER`, `ALT_ESCAPE`, and Ctrl or Alt with any character. In that protocol Alt+Shift+A arrives as `ALT_A`, and Ctrl+1 as `CTRL_1`.

The terminal sends these sequences only after a request. `keyboard.RawMode(kitty=True)` pushes the protocol's disambiguate flag (`ESC [ > 1 u`) on enter and pops it on exit. `App.run()` makes the request when `App.key_reports` names `"kitty"`.

### Key reports an app asks for

`App.key_reports` (a class attribute, or `App(key_reports=...)`) names the opt-in key reports an app wants: `"extended"`, `"keypad"`, `"mods"` and `"kitty"`, or True for all four. They are the process-wide switches `keyboard.set_extended_keys`, `set_keypad_names`, `set_mod_events` and `set_kitty_keys`. A name that is none of the four raises `ValueError` when the app is made.

The app sets all four every time it takes the real terminal: at the start of `run()`, when `app.suspend()` ends and after `run_external()`. They are on for the names given and off for the rest, so an app that names none has them off while it runs. The app puts back what the switches were before every time it gives the terminal up: when `run()` returns or raises, inside `suspend()` and while the program of `run_external()` runs. A prompt after `run()`, a program run from the app and another `App` run inside `suspend()` each find the switches as they were, and the app has its own again afterwards. An app on another transport leaves them alone.

| Name | What it adds |
|---|---|
| `"extended"` | `CTRL_BACKSLASH`, `CTRL_1`, `ALT_1` and the like as names of their own |
| `"keypad"` | `KP_PLUS`, `KP_MINUS`, `KP_STAR` and `KP_ENTER` for the numeric pad. A `KP_` name that nothing takes is dispatched again as the key it stands for (`+`, `-`, `*`, `ENTER`). A modal dialog never sees a `KP_` name: it gets that key at once |
| `"mods"` | `("MODS", bits)` events: `app.mods` follows the held Shift, Alt and Ctrl keys. On POSIX the terminal is also asked for focus reports, which let go of a key that was released over another window |
| `"kitty"` | A POSIX terminal is asked for the kitty keyboard protocol, which the other three need there. With it Enter and Tab pressed with Shift or Ctrl get names of their own: `SHIFT_ENTER`, `CTRL_ENTER`, `CTRL_SHIFT_ENTER`, `CTRL_TAB`, `CTRL_BACKTAB` (and with Alt: `ALT_SHIFT_ENTER`, `CTRL_ALT_ENTER`, `CTRL_ALT_TAB`, `CTRL_ALT_BACKTAB`). Without the protocol those arrive as `ENTER`, `TAB`, `BACKTAB`, `ALT_ENTER`, `ALT_TAB` and `ALT_BACKTAB`. A name of this kind that nothing takes is dispatched again as that key, so a widget that knows only `ENTER` still gets it. A modal dialog gets that key at once |

### Esc wait

A lone `ESCAPE` can be told apart from the start of an escape sequence only by waiting for a second byte. `keyboard.ESC_TIMEOUT` is that wait in seconds; the default is `0.03`. `read_key` reads the module global at call time, so it can be changed in code:

```python
from console_ui import keyboard
keyboard.ESC_TIMEOUT = 0.1
```

The environment variable `CONUI_ESC_TIMEOUT` sets it at import. Unset, unparseable, negative and non-finite values give the 30 ms default. Raise it when `Esc` is lost or arrow keys arrive as stray letters over a slow SSH link. Lower it when `Esc` feels slow on a local terminal. The user side of this setting is in [Keyboard](../user/keys.md).

## Mouse events

`read_key()` returns a mouse event as the 4-tuple `(kind, x, y, btn)`:

- `kind` is `MOUSE_DOWN`, `MOUSE_UP`, `MOUSE_DRAG`, `MOUSE_WHEEL_UP` or `MOUSE_WHEEL_DOWN`, and `MOUSE_MOVE` when hover is on.
- `x` and `y` are 0-based screen cells.
- `btn` is 0 for left, 1 for middle and 2 for right. It is `None` for the wheel and for `MOUSE_MOVE`.

A resize uses the same shape: `("RESIZE", cols, rows, None)`. On Windows the console backend sends it. On POSIX `App` learns of a resize from `SIGWINCH`, and no `RESIZE` tuple comes from the decoder.

`App` routes each kind as follows:

| Event | Routing |
|---|---|
| `MOUSE_DOWN` | The menu bar first. Then a hit test of `app.widgets` in reverse order. The hit widget takes focus and the drag capture, and gets `on_click(app, lx, ly)`, or `on_click(app, lx, ly, btn)` when its `on_click` takes a fourth argument (inspected once per class) |
| `MOUSE_DRAG` | The widget that holds the drag capture, without a new hit test, so the pointer can leave the widget during a drag. Calls `on_drag(app, lx, ly)` |
| `MOUSE_UP` | The capture holder, which then releases the capture. Calls `on_release(app, lx, ly)` |
| wheel | A hit test under the pointer. Calls `on_wheel(d, app)` with `d` = -1 for up and +1 for down |
| `MOUSE_MOVE` | Records the position in `app._mouse` and stops: no hit test, no focus change, no drag capture, no double-click |

`lx` and `ly` are widget-local. During a drag they can be outside the widget's own bounds. That is what lets a `Slider` follow the pointer past the end of its track.

`Widget.on_drag` does nothing by default, so a drag does not repeat `on_click` on every motion report. Widgets with drag behaviour override it.

**Modifiers.** A mouse hook (`on_click`, `on_drag`, `on_release`, `on_wheel`) that has a parameter named `mods`, or takes `**kwargs`, is also given `mods=`: the modifier bits of the mouse report (`keyboard.MOD_SHIFT`, `MOD_ALT`, `MOD_CTRL`) with `App.mods` added. A hook without it is called as before. Write `on_click(self, app, lx, ly, btn=0, mods=0)`; a fifth parameter named `mods` is not taken for the button. `app.mouse_mods` holds the same value while the event is dispatched, for a widget inside a container that passes the old arguments on. Many terminals keep Shift+click and Shift+drag for their own text selection, so those reports may never arrive.

**Double-click.** A second left click on the same widget within `App.DOUBLE_CLICK_SECS` (0.4 s) sends `ENTER` to that widget's `on_key`. The first click still calls `on_click` at once. Triple clicks do not chain.

**Right-click.** A `MOUSE_DOWN` with `btn == 2` on a widget whose `context_menu(app, lx, ly)` returns a non-empty list opens that list as a popup at the pointer and runs the chosen item. The click is then consumed and `on_click` is not called. Items are menu-style dicts (`{"label": "&Copy", "action": fn}`), `(label, callable)` pairs or plain strings. Actions are called with the app. An empty list, or `None`, passes the click on as usual.

**Coalescing.** Consecutive `MOUSE_DRAG` events in one batch are reduced to the last one, and so are consecutive `MOUSE_MOVE` events. Wheel events are not coalesced: each notch is one scroll step.

### Drag and drop between widgets

A widget turns the press it is handling into a drag with `app.start_drag(payload, *, label="", source=None)`, called from its `on_drag` or `on_click`. `payload` is any object and is handed on as it is. `label` is drawn next to the pointer. `source` is what `app.drag.source` reads (default: the widget that has the press). The call returns False, and starts nothing, when no button is down on a widget, while another drag is under way, and while a modal dialog, a menu or a blocking overlay is up.

Until the button is released the app owns the pointer:

| What happens | What the app does |
|---|---|
| The pointer moves, or rests for `App.DRAG_PULSE` seconds (0.1) | Finds the innermost widget under the pointer that has `drop_accepts` or `on_drop`, entering containers through their `child_at(lx, ly)`, and calls `drop_accepts(payload, lx, ly, mods)`. None means no drop there. Any other value is the effect, kept in `app.drag.effect`. A widget with `on_drop` and no `drop_accepts` takes everything |
| The pointer leaves that widget, or the drag ends | Calls its `drop_leave(app)` when it has one. That is the place to take a highlight back |
| The button is released | Asks the widget under the pointer once more, then calls `on_drop(payload, lx, ly, mods, app)` of that widget when its answer was not None. `on_drop` is only ever called on the widget that answered last, with the cell of that answer, so what is dropped on is what was shown. Over anything else nothing happens |
| `Esc` | Cancels the drag. No drop |
| A report that names another button than the one that began the drag (a press, a motion or a release) | Cancels the drag. No drop. That press is not a click |
| Pointer motion with no button down (`MOUSE_MOVE`, with hover on), or a new press of the button that began the drag | The release was lost (the Windows console reports none outside its window). Cancels the drag, ends the press, and a new press is handled as any press |
| The terminal loses the focus (`FOCUS_OUT`), or the app gives the terminal up (`suspend()`, `run_external()`, the end of `run()`) | Cancels the drag |
| A modal dialog or a menu opens, a blocking overlay comes up, the widget that has the press is removed or hidden, or the source is a widget that left the page (hidden, taken out, in a `Desk` window that was closed) | Cancels the drag. No drop |
| A drop hook raises | The drag is ended first, as if cancelled, then the exception goes on |

Every drag ends exactly once, and the app then calls `source.drag_ended(app, dropped)` when the source has that method. `dropped` is True when a widget took the drop; its `on_drop` is called next. This is the one call a source can rely on, and the place to forget what it was dragging: `on_release` is not. The widget that has the press gets no `on_drag` during the drag and gets its `on_release` when the release arrives while the app is reading the events. A dialog that opens during the drag reads the release itself, and a `Desk` window that is closed lets its press go; `drag_ended` is called in those cases too.

On a POSIX terminal a second button pressed during a drag is reported as a press. The Windows console reports nothing for a second button while the first is held, nor for one of two buttons going up; the next motion or release then names the button that is still down, and that report cancels the drag. After a cancelled drag nothing moves until the button is up: the app passes on no motion, no wheel and no press of another button.

`app.drag` is the drag under way, or None; it has `payload`, `label`, `source`, `target`, `effect`, `x`, `y` and `mods`. `app.cancel_drag()` ends it without a drop. The drop hooks and `drag_ended` are optional methods; `Widget` does not define them. A container hides what its frame clips: the app does not enter a container at a cell where its `_on_frame(lx, ly)` is true (`ScrollView` on its border).

`mods` are the modifier bits of the last mouse report, with `App.mods` added. Do not make a drag depend on a modifier held during it: a terminal may keep Shift+drag for itself. Use the modifiers of the release to preselect, and ask in a menu.

`FileList` is a source when its `drag_payload(names, app)` is set and a target when its `on_dropped(payload, name, x, y, mods, app)` is set (see `console_ui/widgets_files.py`). `FilePanels` and `Desk` pass a drag on to the widget under the pointer. A drag held over a `Desk` taskbar entry for `Desk.TASK_HOLD` seconds (0.5) raises that window.

### Hover

Pointer motion with no button held is off by default. Set `App.hover` before `run()`:

```python
app = App(theme="syard")
app.hover = True        # or a subclass attribute
app.run()
```

`run()` passes it to `keyboard.RawMode(hover=True)`. On POSIX that requests any-event tracking (`?1003h`) in place of button-event tracking (`?1002h`). On Windows it sets `keyboard_win.set_hover`. It is off by default because `?1003h` sends a report for every cell the pointer crosses, which can flood a slow SSH link. `App.hover = "auto"` turns it on locally and off when `SSH_CONNECTION` or `SSH_CLIENT` is set.

`App.set_hover(on)` changes hover while the program runs. `on` is `True`, `False` or `"auto"`. Assigning `hover` alone takes effect only at the next `run()`, because the terminal is told which reports to send when it is entered. `set_hover` tells the terminal at once, and turning hover off also hides a tooltip that is showing. Before `run()` it only stores the value.

With hover on, a pointer that rests `App.tooltip_delay` seconds (default 0.5) over a widget with a `tooltip` shows that tooltip. A widget can also read `app._mouse` in `draw()`: it is `(x, y, time.monotonic())` from the most recent `MOUSE_MOVE`, or `None`.

## Paste

With bracketed paste on, the terminal marks a paste and the decoder delivers it as one event, `("PASTE", text)`. CR and CRLF in the text are changed to `"\n"`. Without it, a paste arrives as one key per character and `ENTER` per line.

Set `App.paste = True` before `run()` to ask the terminal for bracketed paste (`?2004h`). The request is off by default, so the bytes sent at start-up do not change. The decoder always recognises the paste markers. The Windows console backend accepts `paste=` but reads native key records, so on Windows a paste arrives as keys.

`App` routes a paste to the focused widget:

1. If the widget has `on_paste(text, app)` and it returns a true value, the paste is done.
2. Otherwise every character goes through `on_key` as if typed. `"\n"` becomes `ENTER`, `"\t"` becomes `TAB`, and other control characters are dropped.

A paste never reaches the app capture hooks. `mouse_capture` does not see `PASTE` tuples.

## Focus reports

Set `App.focus_events = True` before `run()` to ask the terminal for focus reports (`?1004h`). `FOCUS_IN` and `FOCUS_OUT` then keep `app.has_focus` current and call `app.on_focus(app, has_focus)` when it is set and the state changes. Use it to pause an animation or stop polling while the window is in the background. The reports never reach widgets.

Focus reports are a POSIX terminal feature. `keyboard_win.RawMode` has no `focus` argument, so with the default terminal transport `run()` raises `TypeError` on Windows when `focus_events` is True.

## How App routes a key

`App` handles each key in this order. A step that consumes the key ends the list.

1. `macro_record_key` and `macro_play_key`, when set (see [Macros](#macros)).
2. `App.key_capture`, when set. It does not see `EOF`, `FOCUS_IN` or `FOCUS_OUT`.
3. `CTRL_Q`, `CTRL_C`, `EOF`, and `App.quit_key` when set: the app quits.
4. `FOCUS_IN`, `FOCUS_OUT`: update `has_focus`.
5. `SHIFT_TAB` is changed to `BACKTAB`.
6. `App.copy_key` (default `CTRL_INSERT`): copies the focused widget's `copy_text()` when it is not empty. Otherwise the key goes on.
7. `F10`, and `App.menu_key` when set: open the menu bar.
8. `ALT_` + letter: a menu bar label with that hotkey, then a focusable widget with that hotkey, which gets focus and `ENTER`.
9. `TAB` and `BACKTAB`: move focus.
10. `ESCAPE`: `App.on_escape(app)` when set. A true return consumes the key.
11. The focused widget's `key_capture(widget, key, app)`, when set, and then its `on_key(key, app)`. A true return from `on_key` consumes the key.
12. `App.tooltip_key` (default `F1`) and `?`: show help for the focused widget.
13. `DOWN` and `RIGHT` move focus forward; `UP` and `LEFT` move it back.
14. A numeric-pad name (`KP_PLUS`, `KP_ENTER`, with `"keypad"` in `App.key_reports`) or a kitty name of Enter or Tab (`SHIFT_ENTER`, `CTRL_TAB`, with `"kitty"` in `App.key_reports`) that no step took goes through the list again as the key it stands for. `CTRL_KP_ENTER` becomes `CTRL_ENTER` and then `ENTER`.

While a drag between widgets is under way, `ESCAPE` cancels it before step 1 and does nothing else, and `FOCUS_OUT` cancels it and goes on.

A widget on the focus path (the focused widget or a container around it) that is in a keyboard mode of its own gets every key before step 2, so before `App.key_capture`, the quit keys and `App.on_escape`. Such a widget has a true `mode_hint` (a text) while the mode is on and a method `mode_key(key, app)` that returns True for a key it took. `Desk` does this while a window is moved and sized with the keys. With `chrome = "hotkeys"` the key bar shows the `mode_hint` in its status place. `EOF` and the focus reports are not offered.

So any `CTRL_` or `ALT_` name not taken by steps 1 to 10 reaches the focused widget first and then the app's own handling. A bare letter never triggers a hotkey: only the `ALT_` form does, so typing in a text field is not affected.

A modal dialog reads its own events and does not use this list. See [Dialogs and overlays](overlays.md).

## Capture and draw hooks

All hooks default to `None`. An app that sets none behaves as if they did not exist.

| Hook | Signature | When |
|---|---|---|
| `App.key_capture` | `f(app, key) -> key or None` | every key, before the app's own bindings. It sees `CTRL_Q` and `CTRL_C`, never `EOF` or the focus reports |
| `App.mouse_capture` | `f(app, event) -> event or None` | every mouse tuple; not `RESIZE`, not `PASTE` |
| `Widget.key_capture` | `f(widget, key, app) -> key or None` | a key headed for the focused widget, before its `on_key` |
| `App.before_draw` | `f(app, screen)` | after the desktop and the menu bar, under the widgets |
| `App.after_draw` | `f(app, screen)` | last, over everything including a modal |
| `Widget.after_draw` | `f(widget, screen, app, focused)` | right after that widget's `draw()` |

A capture returns the event to let it through, a different event to replace it, or `None` to swallow it.

Captures run in the main loop only, because a modal dialog reads its own events. Set `app.capture_modals = True` to have the two app captures see a dialog's events too, for example for app-wide hotkeys.

While `before_draw` is set, the widget draw cache is bypassed. A widget with `after_draw` is drawn for real every frame. See [Rendering](rendering.md) for the layer order.

## Synthetic input

`App.inject(*events)` queues events as if the user had typed them: key names, mouse tuples and `PASTE` tuples. A single list argument is flattened. It is thread-safe because it goes through `App.post`. It works before `run()` and from inside a handler, and an open modal receives the events like any others. Injected events are dispatched after work already posted and before what the terminal delivers in the same pass. See [Event loop and background work](event-loop.md).

```python
app.inject("TAB", "TAB", "ENTER")
app.inject(("PASTE", "hello"))
```

### Macros

- `app.start_macro()` records every event dispatched from then on, in the main loop and in dialogs. Pointer motion, resizes, focus reports and `EOF` are not recorded.
- `app.stop_macro()` returns the list and keeps it as `app.macro`. It returns `[]` when nothing was recording. `app.recording_macro` is True while recording.
- `app.play_macro(events=None, interval=0.0)` replays a list, by default `app.macro`, through `inject`. With `interval` greater than 0 the events are injected one at a time from a daemon thread, so each step shows on screen.
- `App.save_macro(path, events)` and `App.load_macro(path)` write and read JSON.
- Set `app.macro_record_key` and `app.macro_play_key` (for example `"F8"` and `"F9"`) for hotkeys. The recording key that ends a macro is not part of it.

Mouse events carry absolute cells, so a macro belongs to one layout.

## Decoding bytes yourself

`keyboard.decode_bytes(buf, flush=False)` is the decoder without a terminal. It is for an embedding that receives terminal bytes from somewhere else: a WebSocket, a pty, a test.

- `buf` must be a `bytearray`. The function consumes the bytes it decodes and returns the events as a list. A `bytes` object raises `TypeError`.
- Bytes of an incomplete sequence at the end stay in `buf` for the next call, so a sequence split across two reads decodes once the rest arrives.
- With `flush=True`, a lone trailing ESC is `ESCAPE`, a truncated terminal reply string is dropped, and any other partial tail is `UNKNOWN`.
- Consecutive `MOUSE_DRAG` and `MOUSE_MOVE` events are coalesced, as in the terminal input pump.

```python
from console_ui import keyboard

buf = bytearray(b"\x1b[1;")
keyboard.decode_bytes(buf)        # [] : the sequence is not complete
buf.extend(b"5C")
keyboard.decode_bytes(buf)        # ['CTRL_RIGHT']
```

To feed decoded events into an `App`, write a transport. See [Transport and embedding](transport.md).

## Reading keys without App

`keyboard.read_key(fd=None, timeout=None)` returns one event, or `None` when nothing complete arrives within `timeout` seconds (`None` waits for ever). `keyboard.pump_input(fd=None, first_timeout=None)` blocks for the first event in the same way, then returns everything already buffered, up to `keyboard.PUMP_MAX` (64) events, as a list. Both need the terminal in raw mode:

```python
from console_ui import keyboard

with keyboard.RawMode():
    key = keyboard.read_key(timeout=5)
```

`keyboard.RawMode(fd=None, hover=False, paste=False, kitty=False, focus=False)` is the POSIX signature. On Windows `keyboard.RawMode` is `keyboard_win.RawMode(fd=None, hover=False, paste=False, kitty=False)`.

Keys that run commands are named actions with rebindable keys, chords and a per-application override in the config file; see [Actions and keymaps](actions-keymaps.md).
