# Event loop and background work

This page describes one pass of `App.run()`, when a frame is painted, and how a worker thread or an asyncio program hands work to the loop. Read it when a frame does not update, a key is late, or a thread changes a widget.

## One pass

`App.run()` repeats one pass until the app quits. A pass reads a batch of input, runs posted work and `on_tick()`, dispatches every event in the batch, and then presents at most one frame:

```
transport.read_events(timeout) -> post()ed work -> on_tick()
  -> tooltip, toast and animation timers -> dispatch each event -> present
```

The order inside a pass is fixed:

1. **Read.** `app.transport.read_events(timeout)` blocks for up to `timeout` seconds for the first event, then returns everything already buffered, up to `keyboard.PUMP_MAX` (64) events. The timeout is `App.tick_interval`, or `App.ANIM_INTERVAL` (0.03 s) while a visible widget reports `animating`, whichever is smaller. While `App.pace` finds the link slow the animation interval is longer, at most `App.PACE_SLOWEST` (0.25 s). The timeout is also never longer than the time left until an owed frame is due (see [Painting](#painting)).
2. **Posted work.** Everything queued by `post()` and `inject()` runs. An injected event is therefore dispatched ahead of what the terminal delivered in the same read.
3. **Tick.** `on_tick()` runs and sees the state the posted work left. Then the tooltip, toast and animation timers run.
4. **Queue or idle.** A non-empty batch is queued for dispatch. A batch that holds several `RESIZE` events keeps only the last one (`App.coalesce_resize`). An empty batch (the idle tick) counts toward the lost-stdin guard and polls the terminal size: once a second while a `SIGWINCH` handler is installed (`App.RESIZE_POLL`), on every idle tick otherwise.
5. **Dispatch.** Each queued event goes through the routing described in [Input](input.md), in order. A tick never runs between two events of one batch.
6. **Present.** At most one frame is painted (see [Painting](#painting)).

An idle tick skips the dispatch but still ticks and polls the size. It paints according to `idle_repaint`: always when True, never when False, and only when something changed when `"auto"`. A wake-up caused by `post()` or `inject()` never counts as a dead stdin.

The batch is the reason a held key, a paste, or a slow SSH link catching up is handled in one pass and painted once, not once per event.

## Painting

Drawing and presenting are separate steps:

- `App.invalidate()` marks the frame stale. It only sets a flag, so it is cheap and safe to call from a worker thread.
- `App.repaint()` draws every layer and writes the frame now, without conditions. Call it when the screen must change before control returns to the loop.
- The loop paints only when something asked for it, and applies the frame-rate cap.

A pass paints when any of these is true:

- the batch had input, other than a batch of nothing but `MOUSE_MOVE`;
- the pass was an idle tick and `idle_repaint` is True (the default), or `"auto"` and something changed since the last frame began to be composed;
- something called `invalidate()`, or posted work ran.

Before painting, the loop applies a pending terminal resize, so the frame is drawn at the new size.

**`App.fps`** (default 30) is a soft cap that applies only to frames that follow input. When a batch had events, the next paint is spaced at least `1/fps` seconds from the last input-driven paint. A held arrow key or a fast drag then gathers into the next batch, not one frame per event. The loop does not sleep for this: the frame stays owed, the next input read waits at most until it is due, and input that arrives meanwhile joins the same frame. An idle tick is never delayed, neither is a frame after a full `PUMP_MAX` batch, and a frame after `quit()` goes out at once. An input-driven paint that wrote nothing (the screen did not change: a multiplexer client only forwards the key) does not count as the last input-driven paint, so the frame that later shows the key's effect is not held behind it. Set `fps = 0` to turn the cap off. With `App.pace = False` the loop sleeps the remainder, as before.

Before an animation or idle-tick frame is composed, the loop asks `Transport.input_pending()`. When input is already waiting, the frame is held once, the input is read, and both are painted in one frame. While the link is slow, `App.pace` also spaces animation frames, never frames caused by input or `post()`ed work. See [Performance](performance.md).

**`App.idle_repaint`** sets what an idle tick paints:

| Value | The idle tick |
|---|---|
| `True` (default) | composes a frame every time, so a worker thread that changes widget state without calling anything still shows |
| `False` | paints nothing unless something asked for it: `post()`, `invalidate()`, input, or a tooltip or toast change |
| `"auto"` | composes a frame only when something changed since the last one began to be composed |

An idle app costs one wake-up per `tick_interval` under False and `"auto"`, and no frame diff. `"auto"` notices a widget attribute assigned a different value, `invalidate()`, `layout_changed()`, a resize, a theme or language change, `flash()`, and an overridden `on_tick` that did not return `False`. It does not notice a list or dict changed in place (`listbox.items.append(x)`), a class attribute or a module global, `object.__setattr__`, an attribute of the `App` itself, or a hook that draws from the clock. Those need `invalidate()` outside an input handler, `post()`ed work or `on_tick`. The library's own methods that change a widget in place call it themselves. See [Performance](performance.md).

How a frame is composed and written is in [Rendering](rendering.md).

## Ticks

`App.tick_interval` (default 0.2 s) is the input read timeout. `App.on_tick()` runs on every pass, with or without input. Override it to drain a queue or advance a `Spinner` without blocking the loop:

```python
class MyApp(App):
    def on_tick(self):
        while not self.inbox.empty():       # a queue.Queue a thread fills
            self.lines.append(self.inbox.get())
            self.invalidate()
```

`inbox` and `lines` are the application's own attributes.

Because the idle tick repaints by default, a change made in `on_tick` reaches the screen within one `tick_interval`. Under `idle_repaint = "auto"`, an overridden `on_tick` composes a frame on every pass unless it returns `False`: return `False` when nothing changed.

## Descriptors and timers

`App.add_reader(fd, callback, *args)` calls `callback(*args)` on the loop thread whenever `fd` is readable. `fd` is an int or an object with `fileno()`: a socket, a pipe, a PTY master. `App.remove_reader(fd)` stops watching it and returns True when it was watched; call it before closing the descriptor. A second `add_reader` for the same descriptor replaces the callback.

On POSIX the input read selects on the registered descriptors together with the terminal and the wake pipe: no thread, no polling, no extra wake-up while a descriptor is quiet. Readiness is level-triggered, so a callback may read once, or put the descriptor in non-blocking mode and read until `EAGAIN`. Callbacks run in the pass that sees the descriptor ready, before `post()`ed work and before the input batch is dispatched. A callback that changes the picture calls `invalidate()`; that frame is paced like a frame that follows input: the first one after a quiet interval goes out at once, later ones at most `fps` a second. `invalidate(now=True)` exempts that one frame from the cap; it is meant for a frame that answers the user's own input, such as the echo of a key a server acknowledged. Call it at most once per input event, so frames stay bounded by `fps` plus the input rate.

Where the transport cannot wait on descriptors (Windows, `PipeTransport`, a transport of your own), a daemon thread per descriptor waits on it and wakes the loop; the callback still runs on the loop thread. On Windows only sockets can be waited on, and another descriptor raises `ValueError`.

`App.call_later(secs, fn, *args)` runs `fn(*args)` once on the loop thread, `secs` seconds from now (`time.monotonic`). `App.call_every(secs, fn, *args)` runs it every `secs` seconds (greater than 0), the first time `secs` from now; due times do not drift, and a loop that falls behind skips the missed runs. Both return a `TimerHandle`: `cancel()` stops the timer (also from inside `fn`), `cancelled` and `when` are readable. The input read waits no longer than the earliest timer, so an idle app with timers wakes only when one is due. Timers run in a pass after the reader callbacks and before posted work, and modal loops run them too. A timer added by a timer's callback runs in a later pass at the earliest. Call both from the loop thread, or through `app.post(app.call_later, secs, fn)`.

```python
def on_data(sock=sock):
    app.lines.append(sock.recv(4096))       # sock is non-blocking
    app.invalidate()

app.add_reader(sock, on_data)
handle = app.call_every(60, refresh_clock)   # each minute, no tick needed
...
handle.cancel()
app.remove_reader(sock)
```

`app.lines` and `refresh_clock` are the application's own. `LocalTerminal` is built on these two calls; see [Terminals inside an app](terminal.md).

## Posting from other threads

`App.post(fn, *args)` is the thread-safe way in. It queues `fn(*args)` to run on the loop thread before the next batch is dispatched, and wakes the loop if it is blocked waiting for input. A frame is painted after the posted work runs.

```python
def show(result):
    ...                                     # runs on the loop thread; may touch widgets

def worker():
    result = fetch()
    app.post(show, result)                  # queued for the loop thread, then a repaint

threading.Thread(target=worker, daemon=True).start()
```

Worker threads should change widgets through `post`, not directly. The default transport wakes the loop at once: on POSIX through a pipe the input read also watches, on Windows through an event the console read waits on together with the console input handle. Posted work therefore runs as soon as the loop is free, not at the next tick.

## Workers

`App.run_worker(fn, *args, on_done=None, on_error=None, on_progress=None, **kwargs)` runs `fn(worker, *args, **kwargs)` in a daemon thread and returns a `Worker`:

```python
def load(worker, path):
    rows = []
    for i, row in enumerate(read(path)):
        if worker.cancelled:
            return None
        rows.append(row)
        worker.progress(i)
    return rows

def show_rows(rows, app):          # loop thread: may touch widgets
    ...

def show_progress(i, app):         # loop thread
    ...

w = app.run_worker(load, path, on_done=show_rows, on_progress=show_progress)
w.cancel()
```

- `on_done(result, app)`, `on_error(exception, app)` and `on_progress(value, app)` run on the loop thread, through `post`, so they may touch widgets.
- Without `on_error`, a failure is flashed on the status bar and kept in `worker.error`.
- `worker.cancel()` only sets `worker.cancelled`. The job decides when to stop. A cancelled worker reports nothing.
- `worker.progress(value)` reports any value to `on_progress`.
- After the job ends, `worker.done` is True and `worker.result` or `worker.error` holds what it returned or raised. `worker.thread` is the thread.

## asyncio

`await app.run_async()` is `run()` for an asyncio program. It returns when the app quits.

- Only the blocking input read runs in the default executor. Callbacks, `on_tick` and posted functions stay on the event-loop thread, so they can start tasks or touch loop-bound objects.
- `post()` and `inject()` wake the read at once.
- Cancelling the task quits the app and restores the terminal.
- A modal dialog opened by a callback still runs its own blocking loop. The event loop pauses while the dialog is open.

## Modal dialogs

A modal dialog (`popup_list`, `message_box`, the menu bar, `App.modal`) runs its own loop. It reads input, fires `on_tick()` and follows terminal resizes the same way the main loop does, and paints through the same frame-rate cap. Events left unread when the dialog closes stay queued for the main loop, so nothing typed after the closing key is lost. While a dialog is open, `on_resize` is held back and runs once the dialog has closed. See [Dialogs and overlays](overlays.md).

## Resize

On POSIX, `run()` installs a `SIGWINCH` handler that only sets a flag. The resize is applied on the loop thread before the next paint. On Windows the console backend delivers a `("RESIZE", cols, rows, None)` event, which `App` handles the same way. The idle tick also polls the size, for hosts that send neither: once a second while the `SIGWINCH` handler is installed, on every idle tick on Windows and in loops without the signal. A batch of resize events applies only the last one.

On a resize the screen buffer is resized, `App.on_resize(app)` runs when it is set, and the next frame is a full repaint.

## Suspend and external programs

```python
with app.suspend():                       # raw mode and mouse off
    subprocess.call([os.environ.get("EDITOR", "vi"), path])

code = app.run_external(["less", logfile])   # the same, returning the exit code
```

`suspend()` leaves the terminal as quitting does and takes it back on the way out, also when the body raises. The screen is then repainted in full and a resize made meanwhile is picked up. Outside `run()` the body just runs. `run_external(argv, **kwargs)` passes `kwargs` to `subprocess.call` and returns its exit code.

## End of input

`EOF` arrives once when stdin is closed or the terminal hangs up, and `App` quits on it.

After EOF the input read stops blocking and returns empty batches at once. `App` watches for this: `App.EOF_EMPTY_BATCHES` (50) empty batches in a row, each returned in under a quarter of the read timeout, make `run()` quit, and an open modal returns `None`, instead of spinning at full CPU. A real idle tick always takes the whole read timeout, so ordinary idling never trips this guard.

## Quit

`app.quit()` ends the loop after the current event. The rest of the batch is not dispatched, one last frame is presented, and `run()` then leaves raw mode and restores the terminal. `quit()` only clears a flag; call it on the loop thread, or from another thread through `app.post(app.quit)`. `CTRL_Q`, `CTRL_C` and `EOF` always quit; `App.quit_key` adds one more key.

## Attributes

| Attribute | Default | Meaning |
|---|---|---|
| `tick_interval` | `0.2` | input read timeout in seconds; the idle tick period |
| `ANIM_INTERVAL` | `0.03` | read timeout while a widget animates |
| `fps` | `30` | soft frame cap after input; `0` turns it off |
| `idle_repaint` | `True` | `True`: the idle tick paints every time. `False`: never by itself. `"auto"`: when something changed |
| `pace` | `True` | animation frames follow the measured speed of the link; input is read before an animation frame is composed |
| `RESIZE_POLL` | `1.0` | seconds between size polls while a `SIGWINCH` handler is installed; `0` polls on every idle tick |
| `coalesce_resize` | `True` | a batch applies only its last `RESIZE` event |
| `EOF_EMPTY_BATCHES` | `50` | instant empty batches that count as lost stdin |
| `on_resize` | `None` | `callback(app)` after a resize |
| `quit_key` | `None` | an extra quit key |
| `capture_modals` | `False` | app captures also see dialog events |

To drive the loop in a test without a terminal, use `PipeTransport` or `Harness`. See [Testing](testing.md) and [Transport and embedding](transport.md).

`call_later` aliases, `debounce`, `throttle`, `animate` and `tick_interval = None` (no idle wake-ups) are in [Timers and animation](timers-animation.md); messages that bubble and watchable attributes are in [Events and watchable state](events-state.md).
