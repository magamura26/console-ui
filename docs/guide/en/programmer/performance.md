# Performance

This page describes how a frame is made, what costs time and bytes, what the library does for you, what an application should do to keep frames cheap, every switch that controls this, and how to measure. Read it when an app feels slow over SSH, uses CPU while idle, or draws a big animated page.

## How a frame is made

`App.repaint()` makes one frame in four steps:

1. **Compose.** `App._compose` copies the screen's four cell lists as a snapshot, then draws every layer from the desktop up into the `Screen` buffer (see [Rendering](rendering.md)). Widgets with `cache_draw` write back the cells they painted last time instead of drawing.
2. **Settle.** `App._settle_dirty` compares the buffer with the snapshot and marks as dirty only the cells whose value differs from what the terminal shows. A cell that was reset and painted again with the same value is not dirty.
3. **Render.** `Screen.render(palette)` walks the dirty cells as runs and returns one string of ANSI bytes. It returns `""` when nothing is dirty.
4. **Write.** `App._emit` hands the string to `transport.write` and `transport.flush`: one write per frame. An empty string is not written.

A frame costs CPU in steps 1 to 3 and link time in step 4. Compose is most of the CPU on ordinary pages. Render matters on pages that change most cells every frame, such as a full-screen animation.

## What costs time and bytes

- **Cells written one at a time.** `Screen.put` costs about 230 ns a cell. `Screen.cells` writes a row with slice operations and costs about 18 ns a cell for an ASCII string with a colour per cell. A shader page that calls `put` for every cell of a 200x60 screen makes about 11 000 calls a frame.
- **Layout.** A layout container that lays out its children on every frame, nested containers once per level.
- **Focus ring.** Every child of a layout container asks `App.focused()`, which builds the ring of focusable widgets.
- **Frames with nothing new.** A frame composed when nothing changed costs CPU and sends no bytes.
- **Bytes.** Every run of changed cells costs a cursor move, and a colour change costs an SGR sequence. A full SGR in truecolor is about 40 bytes, an absolute cursor move 6 to 8. A frame full of small runs is mostly escape sequences. Bytes are link time: a full-screen animation frame of the demo is 70 to 300 kB, which takes 0.6 to 2.4 s on a 1 Mbit/s link.

## What the library does for you

- **Nothing is sent when nothing changed.** `Screen.render` returns `""` for a frame with no dirty cell, no cursor change and no picture to draw or take down, and `App` does not write it. The old leading `\x1b[H` of every frame is gone, which also keeps the visible terminal cursor where a text field left it.
- **SGR state is carried.** A run opens with what differs from the colours and attributes the frame last set, often with nothing (`Screen.carry_sgr`).
- **Short cursor moves.** A run is reached with the shortest of `\x1b[nC`, `\x1b[rowd` and `\x1b[row;colH`, and a gap of up to four unchanged ASCII cells is written again instead of moved over (`Screen.short_moves`). A relative move is sent only after ASCII text: terminals do not agree on how many columns an emoji with a selector, a flag or an East Asian ambiguous character takes, so after any non-ASCII character the next run and the terminal cursor are reached with the absolute `\x1b[row;colH`, and no gap is written through. A gap under a picture of `Screen.graphic` is moved over as well, because writing a cell takes a sixel picture off it. No line feed or carriage return is ever sent.
- **Erase.** A stretch of 8 or more blank cells is erased with `\x1b[nX` or `\x1b[K` where that is fewer bytes than the blanks (`Screen.use_erase`).
- **The terminal decides.** `TERM` switches these savings off for a terminal that may not know the sequences. See [The wire and the terminal](#the-wire-and-the-terminal).
- **Colour strings are kept.** `Screen.render` keeps the SGR string of every colour and colour pair it has sent. A picture that keeps bringing new colours cannot fill the caches over and over: each one is dropped alone at `Screen.SGR_CACHE_MAX` (16 384) entries, and the pair cache then rests for `Screen.SGR_CACHE_REST` (256) frames, in which a pair is joined from its two halves.
- **Synchronized output.** A frame of 2048 characters or more is sent between `\x1b[?2026h` and `\x1b[?2026l`, so a terminal that knows the mode shows it in one piece and others ignore it (`Screen.sync_output`, `Screen.sync_min`).
- **One write per frame.** On POSIX, while `sys.stdout` is the stream the process started with, `TtyTransport.write` encodes the frame once and writes it to the descriptor until every byte is out, and records how long it took (`Transport.last_write_s`).
- **Focus ring once per frame.** The ring built first in a frame is kept until the frame ends (`App.ring_memo`).
- **Layout cache.** `Flex` and `Grid` lay out again only when something they read changed (`Flex.layout_cache`, `Grid.layout_cache`).
- **Table row cache.** `Table`, `DataTable` and `CheckTable` keep the cells of each data row they drew and write them back when the row's runs come out the same, at any screen row. Scrolling by one row draws one row (`Table.row_cache`).
- **Cheaper bookkeeping.** `_settle_dirty` narrows a changed row to the span that differs; the snapshot of the frame just composed is reused for the next frame; the animation check keeps a registry of widgets that can animate; a caret flip redraws one top-level widget.
- **Pacing on a slow link.** `App.pace` measures how long each frame write takes, and spaces animation frames so they use at most half of the measured rate. A frame caused by input or by `post()` is never held. Before an animation or idle-tick frame is composed, the loop checks whether input is waiting (`Transport.input_pending`) and reads it first. The `fps` cap no longer sleeps.
- **Windows wake-up.** `App.post()` wakes a blocked console read on Windows at once, where it used to wait for the next tick. A batch of resize events applies only the last one.
- **Startup.** `import console_ui` imports rarely used standard library modules where they are used, and a theme file is read on its first access, not at import.

## What an application should do

### Write rows, not cells

`Screen.cells(x, y, chars, fg, bg, attr=0)` writes one row from `(x, y)` rightwards in one operation.

- `chars` is a `str`, laid out as `text` lays it out, or a sequence with one cell per column: a wide glyph followed by its `""` placeholder.
- `fg`, `bg` and `attr` are each one value for the whole row or a list or tuple with one value per column. A colour of `None` keeps the cell's colour. A sequence of values that is not as long as the row raises `ValueError`.
- It follows the rules of `text`: clipped to the screen and the clip rectangle, wide glyphs cut by an edge or by the row become blanks, control characters are cleaned, and in frame mode nothing is compared or marked. A cell of a sequence that is not one glyph of width 1 or 2 with its placeholder becomes a blank.

`Screen.blit(x, y, w, h, ch, fg, bg, at)` copies a `w` by `h` block to `(x, y)` from four flat row-major lists, the `ch`, `fg`, `bg` and `at` lists of an off-screen `Screen(w, h)`. Each row is written as `cells` writes it. It raises `ValueError` when a list holds fewer than `w * h` cells.

```python
from console_ui.screen import Screen

scr = Screen(40, 4)

def shade(x, y, t):
    return "#%02x%02x%02x" % ((x * 6 + t) % 256, 80, (y * 60) % 256)

for y in range(4):
    colours = [shade(x, y, 7) for x in range(40)]
    scr.cells(0, y, "▀" * 40, colours, "#101010")      # one call a row

tile = Screen(3, 2)                                    # an off-screen picture
tile.text(0, 0, "abc", "accent", "winBg")
tile.text(0, 1, "de", "accent", "winBg")
scr.blit(10, 1, 3, 2, tile.ch, tile.fg, tile.bg, tile.at)
```

`Screen.bulk = False` sends `cells` and `blit` through `put` cell by cell, with the same result.

### Let the idle tick compose nothing

With the default `App.idle_repaint = True`, every idle tick composes a frame. Set `idle_repaint = "auto"` and the idle tick composes only when something changed since the last frame began to be composed:

- a widget attribute was assigned a value different from the one it held, or `Widget.invalidate()` or `Widget.layout_changed()` was called;
- a resize, a theme change or a language change;
- `on_tick` is overridden and its call this pass did not return `False`;
- `flash()` changed the status-bar message, or the whole screen is owed to the terminal;
- input arrived, `post()`ed work ran, a toast or tooltip came or went, a caret flipped, a visible widget reports `animating`, or something called `App.invalidate()`.

The one rule that changes: **state that changed without a widget attribute assignment needs `invalidate()`.** Of the changes an application makes to its own state, `"auto"` notices `widget.name = value` on a widget instance and no other. It does not see:

- a list or dict changed in place: `listbox.items.append(x)`, `table.rows[0][0] = "x"`, `textview.lines.append(s)`, `sparkline.values.append(n)`, a dict a widget draws from;
- a class attribute (`MyWidget.colour = "accent"`) or a module global that a `draw` reads;
- `object.__setattr__(widget, name, value)`, and a widget class whose own `__setattr__` does not call the inherited one;
- an attribute of the `App` itself (`widgets`, `focus_i`, `title`, `overlay`), a `before_draw` or `after_draw` hook;
- a widget that draws from the clock without reporting `animating`.

Call `widget.invalidate()` or `app.invalidate()` after such a change when it happens outside an input handler, `post()`ed work or `on_tick`. An overridden `on_tick` that has nothing to report returns `False`; any other return value, `None` included, composes a frame.

The library's own methods say so themselves: `StatusLog.append`, `LogPanel.append`, `Canvas.plot` and `unplot`, `Table.sort_by` and `cycle_view`, `CheckTable.check`, `CheckList.toggle`, `TextArea` and `MaskedInput` editing, `PropertyGrid` edits. An `Image` that plays an animated GIF reports `animating` while more than one frame plays, so the app ticks it at `App.ANIM_INTERVAL` and each frame shows when its delay is over; a still picture reports nothing. `Image.smooth = False` changes the frame on the app's regular tick, at most `1 / App.tick_interval` times a second (five by default), as before.

```python
class Job(App):
    idle_repaint = "auto"

    def __init__(self):
        super().__init__()
        self.bar = ProgressBar(2, 2, value=0, w=30)
        self.box = ListBox(2, 4, ["a", "b"], w=10, h=3)
        self.add(self.bar)
        self.add(self.box)
        self.queue = []

    def on_tick(self):
        if not self.queue:
            return False                    # nothing changed: no frame
        self.bar.value = self.queue.pop(0)  # a new value is noticed by itself

    def add_item(self, text):
        self.box.items.append(text)         # in place: not noticed
        self.box.invalidate(self)           # say so
```

Run on a `PipeTransport` with `tick_interval = 0.05` and half a second between steps, an idle `Job` composed 0 frames, a queued value 1, `box.items.append(...)` with no call 0, and `add_item` 1. With `idle_repaint = True` it composed 8 frames in each half second. `idle_repaint = False` composes nothing by itself and leaves every paint to `post()`, `invalidate()` and input.

### Tell layouts about in-place edits

`Flex` and `Grid` notice every attribute assignment that can change a layout, and an in-place edit of their own lists: `body`, `sizes`, `rows`, `columns`, `cells` and a `pad` list. They cannot notice a list or dict changed in place that a widget's `natural()`, `height_for()` or `placed()` measures. Call `widget.layout_changed(app)` after such a change. It does what `invalidate()` does as well. `Flex.add`, `remove` and `clear` and the `Grid` ones call it themselves.

A child list edited in place (`flex.body.append(w)`) is seen by that layout on its next draw. A layout around it, which measured it before, sees the new size one frame later; `add` and `layout_changed()` tell all of them at once.

### Hover and pace

`App.hover = "auto"` turns pointer-motion tracking on locally and off when `SSH_CONNECTION` or `SSH_CLIENT` is set, where motion reports cost the link most. `True` and `False` mean what they meant, and the default stays `False`.

`App.pace` is on by default and needs no setting. Set `App.pace = False` to restore the earlier timing exactly: animation frames at `ANIM_INTERVAL`, the `fps` cap by sleeping. The headless `Harness` turns pacing off for its runs, so each pass is one frame. A transport that does not report a write time (`PipeTransport`, a recording) is never paced.

## The switches

Every behaviour added for speed has a switch that restores the earlier one. Class attributes can be set on the class or on one instance.

| Switch | Default | Turning it off restores |
|---|---|---|
| `Screen.wire` / `CONUI_WIRE=2.14` | `None` | `"2.14"`: the lean stream of console_ui 2.14 byte for byte. Every frame opens with `\x1b[H`, an unchanged frame is `"\x1b[H"`, and none of the savings below apply |
| `Screen.carry_sgr` | `True` | every run opens with a full SGR, an attribute change is a full SGR |
| `Screen.short_moves` | `True` | every run and the cursor are reached with `\x1b[row;colH`; no gap is written through |
| `Screen.use_erase` | `True` | blanks are written, never erased |
| `Screen.sync_output` | `True` | frames are never wrapped in `?2026` |
| `Screen.sync_min` | `2048` | the size from which a frame is wrapped |
| `Screen.use_rep` | `False` | (off already) `True` folds runs of 5 or more identical narrow glyphs into `\x1b[nb`; costs 9 to 31 % more render time on a keyframe |
| `Screen.bulk` | `True` | `cells` and `blit` write through `put`, shadows darken cell by cell |
| `Screen.fit_cache` | `2048` | `0` keeps no non-ASCII `Screen.fit` results; the value is the most entries kept |
| `Screen.SGR_CACHE_REST` | `256` | `0`: a full colour-pair cache is dropped and filled again at once |
| `Image.smooth` | `True` | an animated GIF changes its frame on the app's regular tick, at most `1 / App.tick_interval` times a second |
| `App.ring_memo` | `True` | the focus ring is built at every `focused()` call |
| `Flex.layout_cache`, `Grid.layout_cache` | `True` | a layout runs on every draw; set on the class or on one layout |
| `Table.row_cache` | `True` | every row is drawn run by run with `text` |
| `App.idle_repaint` | `True` | `True` composes on every idle tick; `"auto"` is the new value |
| `App.anim_registry` | `True` | the whole widget tree is walked on every tick to find animating widgets |
| `App.caret_narrow` | `True` | a caret flip redraws every top-level widget |
| `App.RESIZE_POLL` | `1.0` | `0` polls the terminal size on every idle tick; the poll is less frequent only while a `SIGWINCH` handler is installed |
| `App.settle_narrow` | `True` | `_settle_dirty` compares every cell of a changed row |
| `App.snap_keep` | `True` | the four cell lists are copied at the start of every frame |
| `App.cursor_unpark` | `True` | the terminal cursor stays where a text field last parked it |
| `App.run_paints_all` | `True` | the first frame of `run()` is compared with an earlier frame, and sends nothing when equal |
| `App.coalesce_resize` | `True` | every resize event of a batch is applied |
| `App.pace` | `True` | animation frames at `ANIM_INTERVAL`; the `fps` cap sleeps |
| `App.PACE_SLOWEST` | `0.25` | the longest interval pacing sets between animation frames, in seconds |
| `App.PACE_MIN_WRITE` | `0.004` | a write faster than this seconds says the link keeps up |
| `App.PACE_HISTORY` | `8` | frame writes the rate estimate looks at |
| `App.hover` | `False` | `"auto"` is off over SSH and on locally |

`CONUI_WIRE` is read once at import: `2.14` selects the 2.14 stream, any other value the current one. `Screen.lean = False` sends the verbose stream, which none of these change.

`Screen.wire = "2.14"` restores the bytes of `Screen.render`. The bytes an `App` writes also depend on `App.cursor_unpark` and `App.run_paints_all`: set both to `False` as well to get the output of 2.14 through `App`.

### The wire and the terminal

`carry_sgr`, `short_moves`, `use_erase` and `sync_output` are `True` in the table for a terminal of today. The `Screen` class takes all four at import from `TERM` (`screen.resolve_wire_features`, `screen.term_class`):

| `TERM` | Class | `use_erase` | `short_moves` | `carry_sgr` | `sync_output` |
|---|---|---|---|---|---|
| `vt52`, `vt100`, `vt220` and every `vt<digit>`, `ansi`, `pcansi`, `cons25`, `eterm`, `sun`, `dumb`, `unknown`, each also with a suffix (`vt100-w`, `ansi-m`, `sun-color`) | `minimal` | off | off | off | off |
| a name that starts with `screen` | `screen` | off | on | on | on |
| every other name, the empty and the unset `TERM` | `full` | on | on | on | on |

A `minimal` terminal may not know `ECH` (VT220), `CHA` and `VPA` (later), or the SGR codes 22 to 29 that switch one attribute off, and it may not ignore a private mode it does not know. It gets absolute cursor moves, full SGR sequences and written blanks, the sequences of the 2.14 wire. GNU screen knows the moves but erases with the default background unless told otherwise. A name the library does not know counts as `full`: a new name is far more often a new emulator than an old terminal.

The same frame of four runs is 117 bytes for `xterm`, 132 for `screen` and 192 for `vt100`.

One environment variable switches each feature without code, for an operator whose terminal draws a frame wrong:

| Variable | Feature |
|---|---|
| `CONUI_NO_ERASE` | `Screen.use_erase` |
| `CONUI_NO_SHORT_MOVES` | `Screen.short_moves` |
| `CONUI_NO_CARRY` | `Screen.carry_sgr` |
| `CONUI_NO_SYNC` | `Screen.sync_output` |

`1`, `true`, `yes` or `on` switches the feature off whatever `TERM` says. `0`, `false`, `no` or `off` switches it on whatever `TERM` says. Any other value leaves the choice to `TERM`. The variables are read once at import; a program can set the `Screen` attributes afterwards.

```sh
CONUI_NO_ERASE=1 python run_demo.py        # blanks are written, not erased
TERM=vt100 python run_demo.py              # none of the four
```

## Measuring

The benchmark is a package, `tests/bench/perf`, run from the repository root:

```sh
python -m tests.bench.perf                       # the table, about 70 s
python -m tests.bench.perf --quick               # fewer samples, about 25 s
python -m tests.bench.perf --json                # also writes bench-results/perf/<date>-<commit>.json
python -m tests.bench.perf --compare bench-results/perf/<earlier>.json
```

`--json` takes an optional path. `--compare` measures again and compares each row with the stored result, with a tolerance for its kind (times 20 %, latencies 35 %, CPU and stream rows 50 %, byte and count rows none), and exits 1 when a row is worse. `--progress` prints each row as it is measured. `tools/perf.ps1` runs the benchmark with `--json` and passes its other arguments on.

The detailed tables are sub-commands:

| Command | Prints |
|---|---|
| `frames` | compose, render and emit time, bytes and writes per frame for every scene and size |
| `latency` | the real loop on a thread: idle wake-ups, CPU, key latency |
| `wire` | bytes of a list highlight move and a typed character per size; the byte statistics of an asciicast with `--cast` |
| `micro` | nanoseconds per call of the screen primitives |
| `imports` | import times, time to the first frame of the demo, `-X importtime` top lists |
| `prof`, `prof-tour`, `showprof` | cProfile of one job or of the demo tour, and a compact view of a `.prof` file |
| `gopage` | the 100x30 table page used for the Go and Python CPU comparison |

Two rows describe the glass page of the demo, which plays a GIF behind tinted panes. "Animation frame, glass 200x60 (steady)" is the median of the 40 passes that wrote bytes after 200 warm-up passes. "first 40 passes" is what that row measured before: it counts the passes in which every GIF frame is scaled for the first time. A result file records the definition of a row, and `--compare` does not compare a row whose definition differs.

Every table starts with a **calibration figure**: the best of three runs of a fixed pure-Python loop, in milliseconds. A timing taken while it is 20 % above its lowest value is about 20 % too slow. Quote it with every number, and compare numbers only when the figures are close.

On Windows, a process in the background has its busy thread moved to the efficiency cores after a few seconds, which makes every timing two to three times longer. The benchmark opts its process out of that throttling on import (`tests/bench/perf/hiqos.py`). A program you time yourself is not opted out: run it in the foreground, or treat its timings as slower than they are.

`CONUI_TRACE=<path>` makes `App.repaint()` append one CSV line per frame: epoch time in ms, compose time in ms, render time in ms and bytes written. Unset, it costs nothing.

The tests pin what a frame costs without a clock. `tests/test_conui_budget.py` holds exact counts of writes, bytes, focus-ring builds, layout calls and `put` calls for fixed scenes; a change that lowers a count lowers its budget in the same change. `tests/test_conui_wire_fuzz.py` replays random frame sequences through a model terminal and requires that it shows exactly the buffer. See [Testing](testing.md).

## Next

- [Rendering](rendering.md): the buffer, the drawing methods and the renderer switches.
- [Event loop and background work](event-loop.md): when a frame is painted.
- [Layout](layout.md): when a layout runs.
