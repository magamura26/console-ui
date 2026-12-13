# Timers and animation

Timers run on the loop thread from a heap; the input read waits no longer than the earliest one. Animations are timers with a frame clock: the loop makes frames only while one runs. With `tick_interval = None` an app with nothing scheduled makes no loop pass at all. Examples on this page run headless on a `PipeTransport` app; `app.run()` in them stops itself after a second.

## Timers

| Call | Does |
|---|---|
| `app.call_later(secs, fn, *args)` / `app.set_timeout(...)` | Run `fn(*args)` once, `secs` from now. Returns a `TimerHandle` |
| `app.call_every(secs, fn, *args)` / `app.set_interval(...)` | Run every `secs` (> 0), first run `secs` from now. Due times do not drift; runs a stalled loop missed are skipped, not caught up |
| `handle.cancel()` | Stop it; allowed from inside `fn`. `cancelled` and `when` are readable |
| `app.debounce(secs, fn)` | Callable that runs `fn` once, `secs` after its last call, with that call's arguments. `cancel()`, `flush()`, `pending` |
| `app.throttle(secs, fn, leading=True, trailing=True)` | Callable that runs `fn` at most once per `secs`: at once when no window is open, and once more with the last arguments when the window ends if it was called meanwhile. `cancel()`, `pending`. `ValueError` with neither edge |

`set_timeout` and `set_interval` are methods that delegate to `call_later` / `call_every`, so an override of those is followed. Every entry point is safe from another thread: off the loop thread the timer, the debounced or throttled call and `animate` go through `post()` (a timer's due time still counts from the call, and a handle cancelled before the post ran never fires). `fn` always runs on the loop thread. Timers run after the `add_reader` callbacks and before posted work; modal loops run them too.

```python
found = []
ticks = []
search = app.debounce(0.1, lambda text: found.append(text))
for text in ("a", "ab", "abc"):          # one call per typed character
    search(text)

handle = app.set_interval(0.05, lambda: ticks.append("tick"))
app.set_timeout(0.4, handle.cancel)
refresh = app.throttle(0.2, lambda: ticks.append("throttled"))
refresh(); refresh(); refresh()          # runs now, once more at +0.2 s
app.call_later(0.7, app.quit)
app.run()
assert found == ["abc"]
assert ticks.count("throttled") == 2
assert 6 <= ticks.count("tick") <= 9
```

A debounced search box: `box.on_change = lambda value, app: search(value)`; note that `TextInput` does not call `on_change` for typed keys, so a search-as-you-type field watches `value` instead (see [Events and watchable state](events-state.md)).

## Animation

`app.animate(target, attr=None, to=None, duration=0.3, easing="out_cubic", start=None, on_step=None, on_done=None, fmt=None)` returns an `Animation` with `cancel()`, `finish()`, `done` and `value`. `app.animations` lists the running ones.

- With `attr`: `target.attr` moves from its current value (or `start`) to `to`. Numbers interpolate (integer ends give rounded integers), `"#rrggbb"` / `"#rgb"` colours interpolate in RGB, tuples and lists of numbers of the same length interpolate element-wise. Assigning goes through the widget's `__setattr__`, so the widget is marked dirty and painted.
- Without `attr`: a value animation; `on_step(value)` is called per frame from `start` (default 0 for a number) to `to`. `fmt(value)` turns a frame's value into what is assigned or passed.
- `on_done()` runs after the last frame and after `finish()`, not after `cancel()` and not when a newer animation replaces this one. A newer `animate` of the same `(target, attr)` replaces the running one, which stops where it is.
- `easing` is a name from `console_ui.easing.NAMES`, `"steps(n)"`, or a function of `t` in [0, 1].

```python
from console_ui.widgets import Label, ProgressBar

bar = app.add(ProgressBar(0, 0, value=0, w=30))
label = app.add(Label(0, 2, "moving"))
done = []
app.animate(None, start=0, to=100, duration=0.3,
            on_step=lambda v: setattr(bar, "value", v),
            on_done=lambda: done.append(True))
app.animate(label, "x", 20, duration=0.2, easing="out_back")
app.call_later(0.6, app.quit)
app.run()
assert bar.value == 100 and label.x == 20 and done == [True]
```

Frames come every `App.ANIM_INTERVAL` (0.03 s) while any animation runs, longer while `App.pace` finds the link slow, and without waiting when `app.uncapped` is on. Each frame sets every animation to the value for the wall time elapsed, so a late frame does not stretch the animation. Measured with a 0.3 s animation: 10 frames (gaps 31 ms p50 on Windows, 30.0 ms on Linux), ended at 0.312 s on Windows and 0.3003 s on Linux. After the last frame the loop goes back to its idle rate.

### Easing

`console_ui.easing` (standard library only, importable headless) holds pure functions from `t` in [0, 1] to progress: `linear`, `in_quad`, `out_quad`, `in_out_quad`, `in_cubic`, `out_cubic`, `in_out_cubic`, `out_back`, `out_elastic`, `out_bounce`, `steps(n)`. `out_back`, `out_elastic` and `out_bounce` go past 1 or below 0 on the way. `easing.get(name_or_function)` resolves a name, `easing.interpolate(start, end, p)` gives the value between two numbers, colours or tuples.

```python
from console_ui import easing

assert easing.out_cubic(0.5) == 0.875
assert easing.steps(4)(0.3) == 0.25
assert easing.interpolate("#000000", "#ff8000", 0.5) == "#804000"
assert easing.interpolate((0, 10), (10, 20), 0.5) == (5, 15)
```

## Zero wake-ups: `tick_interval = None`

`App.tick_interval` is 0.2 s by default: the loop wakes five times a second whatever the app does. Setting it to `None` makes the input read block until input, a `post()`, an `add_reader` descriptor, a resize, a signal or the next due item. Everything the idle tick did gets a due time instead:

| Item | Wakes the loop |
|---|---|
| Timers and animation frames | At their due time (frames only while an animation runs) |
| Tooltip | Once per pointer rest, after its delay |
| Toast | At the earliest expiry |
| Caret blink | At the next flip while a caret is shown |
| FPS indicator | While it is shown: when a frame leaves the window, and once `App.FPS_REFRESH` (0.2 s) after the last frame |
| Reveal effects | While one runs |
| Resize | Never polled where the transport reports it: SIGWINCH on POSIX, console records on Windows, `PipeTransport` |

`idle_repaint=True` acts as `"auto"` while the tick is off (no idle frames). EOF is detected from the `"EOF"` event as before and from `App.EOF_BLOCKING_BATCHES` (3) unexplained instant empty batches of a read without timeout.

It is opt-in, and the default stays 0.2, because code written for the tick relies on it: a worker thread that changes a widget and expects the next idle tick to paint it must call `app.post(fn)` or `app.invalidate()` instead, and an overridden `on_tick` runs only when something wakes the loop. Toasts and tooltips are timed by the loop, not by `tick_interval`, so they appear on time either way.

Measured (`tests/bench/pillars_bench.py`, 60 s idle, nothing scheduled):

| | Default App | `tick_interval = None` |
|---|---|---|
| PipeTransport, Windows py / rust | 4.88 passes/s | 0 passes, 0.0 CPU s |
| PipeTransport, Linux py / rust | 5.00 passes/s | 0 passes, 0.0004 / 0.0003 CPU s |
| Real PTY (`TtyTransport`, raw mode, SIGWINCH), Linux | 4.90 passes/s | 0 passes, 0 CPU ticks |

## Timer accuracy by platform

On Linux the wait is a `select()` with a timeout: `call_later(0.05)` chains arrive 0.15 ms late at p50 and 0.25 to 0.94 ms at p99 (measured on WSL, both backends). On Windows the input queue wait and the console wait round up to the 15.6 ms system timer, so the same chain is 12.5 to 13 ms late at p50 and 28 to 29 ms at p99. console_ui does not raise the system timer resolution (`timeBeginPeriod` is a machine-wide setting); an app that needs sub-frame timing on Windows should not count on better than about 16 ms. Animation frames are placed on a grid and advance by wall time, so the lateness does not stretch an animation, it only makes a frame arrive up to one timer period after its slot.

```python
# skip: needs a real terminal
app.tick_interval = None      # before run(): no idle wake-ups
app.run()
```
