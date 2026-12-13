# Testing

console_ui runs an application with no terminal in two ways: the `Harness` in `console_ui/testing.py`, which drives a real `App` through its own `run()` loop and captures a frame after every pass, and the `PipeTransport` in `console_ui/transport.py`, which feeds events to an `App` and collects what it writes. This page covers both, golden-file snapshots, recording, the repository's own test suite, and the environment variables used during development.

## The harness

```python
Harness(app, size=(80, 24))
```

`Harness.run` patches the terminal layer for the length of the run and restores it afterwards:

- `keyboard.RawMode` becomes a no-op.
- `keyboard.pump_input` replays the scripted batches, then returns nothing.
- `keyboard.query_bg_color` returns black.
- `console_ui.termsize.get_terminal_size` and `shutil.get_terminal_size` return the harness size and follow `RESIZE` events.
- `time.sleep` does nothing.
- `sys.stdout` is redirected to a buffer.
- `App.pace` is off for the run and restored afterwards, so each pass paints one frame.

Nothing in `app.py` or `keyboard.py` is changed.

One batch is one loop pass: pump the batch, `on_tick`, dispatch, present. A `Frame` is captured after each pass.

```python
from console_ui.testing import Harness, assert_frame

def test_deploy_flashes():
    h = Harness(build(), size=(100, 38))
    frames = h.run([["TAB", "ENTER"],                 # keys, one batch per pass
                    [("MOUSE_DOWN", 15, 4, 0)],       # mouse tuple: x, y, button
                    [("RESIZE", 80, 24, None)]])      # resize
    assert frames[0].find("Validating")               # (x, y) or None
    assert frames[2].cols == 80
    ch, fg, bg, at = frames[1].cell(15, 4)
    print(frames[1].text())                           # rows of glyphs
    assert_frame(frames[1], "tests/snapshots/after_click.txt")

def test_initial_layout():
    f = Harness(build(), size=(100, 38)).frame()      # compose only, no loop
    assert f.row(0).startswith("  File")
```

`build()` stands for your own function that returns an `App`.

### Harness methods and attributes

| Name | Effect |
|---|---|
| `run(batches, max_ticks=None, record=None)` | Replays `batches`, one list of events per loop pass, through `app.run()`. Returns the list of frames, one per pass. `record` names an asciicast file to write |
| `key(*events)` | Runs one batch of `events` and returns the frame after it |
| `frame()` | Composes the current frame without running the loop |
| `initial` | The `Frame` of the first paint, before pass 0 |
| `frames` | The frames of the last `run` |
| `size` | The `(cols, rows)` the app sees. A `RESIZE` event in a batch changes it |

The app quits by itself after the last batch plus `max_ticks` idle passes. `max_ticks` defaults to 1. So `len(frames) == len(batches) + max_ticks`, unless the app quit earlier. When the idle budget is spent, the harness also marks stdin as gone, so a modal dialog left open closes.

The harness wraps the app's own `on_tick`. A user-defined `on_tick` keeps running on every pass and is put back when `run` returns.

## Frames

A `Frame` holds copies of the screen's `ch`, `fg`, `bg` and `at` lists, its `cols` and `rows`, and the ANSI text written for that pass in `ansi`.

| Method | Returns |
|---|---|
| `cell(x, y)` | `(ch, fg, bg, at)` of one cell. Raises `IndexError` outside the frame |
| `row(y)` | Row `y` as a string of glyphs. A wide glyph takes one character here |
| `text()` | Every row joined with newlines |
| `find(text)` | `(x, y)` of the first row that contains `text`, or None |
| `dump(colors=False)` | `text()`. With `colors=True`, also an fg block and a bg block with one letter per colour role, in first-seen order, and a legend. The output is stable for golden files |

## Snapshots

```python
assert_frame(frame, path, update=None)
```

`assert_frame` compares `frame.dump()` with the golden file at `path`.

- A missing file is written, and the call passes.
- `update=True` rewrites the file.
- With `update` left at None, the environment variable `CONUI_UPDATE_SNAPSHOTS` decides. Any value other than empty or `0` rewrites the file.
- On a mismatch it raises `AssertionError` with a unified diff of the file against the frame.

The repository keeps its own golden files in `tests/snapshots/`. To refresh them after an intended change to the drawing, run the suite once with the variable set, then review the diff in git:

```powershell
$env:CONUI_UPDATE_SNAPSHOTS = "1"; .\tools\test.ps1; Remove-Item Env:CONUI_UPDATE_SNAPSHOTS
```

```sh
CONUI_UPDATE_SNAPSHOTS=1 tools/test.sh
```

## Recording

`h.run(batches, record="run.cast")` writes an asciicast v2 file from the ANSI the harness captured. The clock in the file is synthetic: it advances by `app.tick_interval` per pass, and the first paint is at time 0.

For a live session, wrap `run()` in a `Recorder`. It replaces `sys.stdout` with a tee that passes every write to the real stdout and logs it with a `time.monotonic` timestamp. It writes the file on exit and restores stdout.

```python
from console_ui.testing import Recorder

with Recorder("session.cast"):
    app.run()
```

`Recorder(path, size=None)` takes the terminal size at exit when `size` is not given.

To record with no code change, set `CONUI_RECORD` to a file name. `App.run` then wraps the transport in a `RecordingTransport`, which writes the file when the app exits.

## PipeTransport

`PipeTransport` needs no patching at all. The app reads its events from a queue and writes its frames to a list.

```python
PipeTransport(cols=80, rows=24, events=None, stream=None)
```

| Member | Effect |
|---|---|
| `feed(*events)` | Queues decoded events: key names, mouse tuples, `("PASTE", text)`. A single list argument is flattened |
| `resize(cols, rows)` | Changes `size()` and queues a `RESIZE` event |
| `close()` | Queues `EOF`, which the app treats as quit |
| `out` | Every string the app wrote |
| `text()` | `out` joined into one string |
| `clear()` | Empties `out` |
| `titles`, `bells` | Every title the app set, and the number of bells |
| `stream` | When given, an object with a `write` method that receives the output as well |

```python
from console_ui.transport import PipeTransport

tp = PipeTransport(80, 24)
app = build_app(transport=tp)        # App(transport=tp) somewhere inside
tp.feed("TAB", "ENTER", ("MOUSE_DOWN", 5, 4, 0), "CTRL_Q")
app.run()                            # returns when CTRL_Q is dispatched
assert "Deploy started" in "".join(app.screen.ch)
```

`CTRL_Q`, `CTRL_C` and `EOF` always quit the main loop. Queue one of them last, or call `tp.close()`, or `run()` waits for more events.

Use the harness when the test needs a frame per pass. Use `PipeTransport` when it needs only the end state or the written bytes. Writing your own transport is described in [Transport and embedding](transport.md).

## Run the test suite

The repository's suite lives in `tests/` and runs with pytest. pytest is a developer tool: nothing under `console_ui/` imports it, and it must be installed for the Python that runs the suite.

```powershell
.\tools\test.ps1     # Windows
```

```sh
tools/test.sh        # POSIX
```

Both scripts change to the repository root and run the same command:

```sh
python -m pytest tests -q
```

Arguments after the script name go on to pytest, for example `tools/test.sh tests/test_conui_testing.py`.

pytest is required, not optional. Three files, `tests/test_app_tick.py`, `tests/test_widgets_ext_list.py` and `tests/test_widgets_ext_textview.py`, use pytest-style bare functions and asserts. `python -m unittest discover -s tests -t tests` does not collect them. That command still runs every other file and serves as a smoke test, but it is not the full suite.

The suite is headless. A test file that needs the app or keyboard modules stubs `termios` and `tty` before it imports `console_ui`, so the suite needs no terminal. Most cases build a widget, dispatch keys or mouse events to it directly, draw onto a `Screen` and assert on cells. Some drive a whole `App` through the harness or a `PipeTransport`. A few cases apply to one platform only and are skipped on the other, for example the POSIX `select()` input path or the Windows console `RawMode`.

The suite must pass on Windows and on POSIX. The keyboard and mouse layers have two backends, `keyboard.py` on Unix and `keyboard_win.py` on Windows, and a change can pass on one and break the other.

### What the test files cover

| Area | Files |
|---|---|
| Screen buffer and rendering | `test_conui_screen_*.py`, `test_conui_graphics.py`, `test_conui_alpha_shadow.py`, `test_conui_desktop_cache.py` |
| Keyboard, mouse, input decoding and hooks | `test_conui_input.py`, `test_conui_mouse.py`, `test_conui_hover.py`, `test_conui_pump.py`, `test_keyboard_win.py`, `test_conui_keyboard_2026_10.py`, `test_conui_hooks.py`, `test_conui_escape_indicator.py` |
| Event loop, ticks, intro and transport | `test_conui_loop.py`, `test_app_tick.py`, `test_conui_intro.py`, `test_conui_transport.py`, `test_conui_runtime_2026_10.py`, `test_conui_app_extras.py` |
| Widgets | `test_conui_widgets*.py`, `test_widgets_ext_*.py`, `test_conui_checktable.py`, `test_conui_datatable_virtual.py`, `test_conui_text_editing.py`, `test_conui_scrollview.py`, `test_conui_widget_cache.py`, `test_conui_natural_sort.py`, `test_conui_filter_typeahead.py`, `test_conui_scrollbar_nav.py`, `test_conui_density_retrofit.py` |
| Forms | `test_conui_forms.py`, `test_conui_wrap_linear.py` |
| Layout | `test_conui_flex.py`, `test_conui_grid.py`, `test_conui_layout_*.py`, `test_conui_place.py`, `test_conui_stretch.py` |
| Styled text, Markdown, images and charts | `test_conui_markup.py`, `test_conui_regions.py`, `test_conui_markdown.py`, `test_conui_image*.py`, `test_conui_jpeg.py`, `test_conui_linechart.py`, `test_conui_textfx.py`, `test_conui_text_reveal.py` |
| Dialogs, menus and tooltips | `test_conui_dialogs.py`, `test_conui_menus.py`, `test_conui_sysmenu.py`, `test_conui_tooltip.py`, `test_conui_calendar.py`, `test_conui_clipboard.py` |
| Themes, localization and configuration | `test_conui_theme*.py`, `test_conui_badge_contrast.py`, `test_conui_i18n.py`, `test_conui_config.py` |
| Page specs and designer | `test_conui_widget_protocol.py`, `test_conui_spec.py`, `test_conui_designer.py` |
| Test harness | `test_conui_testing.py` |
| Demos and examples | `test_demo_*.py`, `test_examples_web_share.py` |
| Review follow-ups and regressions | `test_conui_review_widgets.py`, `test_conui_fixes_2026_10.py` |
| Refactor and floor guards | `test_conui_paint_identity.py`, `test_conui_perf_identity.py`, `test_python_floor.py` |
| Wire bytes and render cost | `test_conui_wire.py`, `test_conui_wire_legacy.py`, `test_conui_wire_fuzz.py`, `test_conui_budget.py`, `test_conui_cells.py`, `test_conui_settle.py` |
| Frame work and timing | `test_conui_idle_auto.py`, `test_conui_layout_cache.py`, `test_conui_ring_memo.py`, `test_conui_row_cache.py`, `test_conui_pacing.py`, `test_conui_win_wake.py`, `test_conui_first_frame.py`, `test_conui_cursor_park.py`, `test_conui_lazy_imports.py` |

### Wire tests and budgets

The bytes `Screen.render` sends are tested without a terminal, with a model terminal in `tests/wire_interp.py`.

- `wire_interp.Terminal(cols, rows)` replays an output stream into a grid of cells and keeps the cursor, the SGR state, the cursor visibility and the synchronized-output mode. It raises `WireError` at once on anything it does not model: an unknown sequence, a line feed on the last row, a glyph written while the cursor waits at the right margin, a wide glyph that would straddle the edge. `wire_interp.mismatches(term, scr, palette)` lists the cells where the model differs from a `Screen` buffer as a person sees them, and `wire_interp.painted(stream, cols, rows)` counts the cells a stream paints.
- `tests/test_conui_wire.py` pins each emitter rule byte for byte, one small case each, with its switch. Use `Terminal` and `mismatches` in a new case to check that the bytes also paint the buffer.
- `tests/test_conui_wire_fuzz.py` replays seeded random frame sequences (text, fills, wide glyphs, combining marks, boxes, rows of cells, blits, shadows, the hardware cursor, resizes, mask passes) through `render` and a `Terminal`, which must equal the buffer after every frame. The matrix spreads every colour mode and every emitter switch, on and off, over the sequences. A new emitter switch joins it by adding its `Screen` attribute name to `SWITCHES`. `CONUI_FUZZ_N` sets the number of sequences: 300 by default, and the verification runs use 3000.
- `tests/test_conui_wire_legacy.py` proves that `Screen.wire = "2.14"` still sends the bytes of console_ui 2.14, against `tests/snapshots/wire_2_14.json`. Recording it again (`python tests/test_conui_wire_legacy.py --record`) is right only when the content of a scene changed on purpose; a changed emitter never is a reason.
- `tests/test_conui_budget.py` holds exact counts that do not depend on the machine: writes and bytes per idle pass, bytes of one changed cell, of a list highlight move and of a table Down, focus-ring builds, layout calls and `Screen.put` calls, for the fixture app and three demo pages. A change that lowers a count lowers its budget in the same change. A budget is never raised without a reason given in that change. The wall-clock numbers are not tests; they belong to the benchmark in [Performance](performance.md).

## Environment variables for development

| Variable | Read by | Effect |
|---|---|---|
| `CONUI_TRACE` | `App.repaint` | Names a file. Each frame appends one CSV line: epoch time in ms, draw time in ms, render time in ms, and the frame's size in UTF-8 bytes. Unset, no timing calls are made |
| `CONUI_RECORD` | `App.run` | Names a file. The transport is wrapped in a `RecordingTransport` and the session is written there as asciicast v2 when the app exits |
| `CONUI_WIRE` | `screen` (at import) | `2.14` selects the lean stream of console_ui 2.14. Tests that pin the current bytes set `Screen.wire = None` themselves |
| `TERM`, `CONUI_NO_ERASE`, `CONUI_NO_SHORT_MOVES`, `CONUI_NO_CARRY`, `CONUI_NO_SYNC` | `screen` (at import) | Decide `Screen.use_erase`, `short_moves`, `carry_sgr` and `sync_output`. A test that compares bytes sets all four on its screen, so it does not depend on the terminal it runs in. See [Performance](performance.md#the-wire-and-the-terminal) |
| `CONUI_FUZZ_N` | `tests/test_conui_wire_fuzz.py` | Number of random frame sequences. Default 300 |
| `CONUI_LAYOUT_SEEDS` | `tests/test_conui_layout_cache.py` | Number of random seeds of the cached against uncached layout comparison. Default 25 |
| `CONUI_UPDATE_SNAPSHOTS` | `testing.assert_frame` | Any value other than empty or `0` rewrites golden files instead of comparing them |
| `CONUI_WIDGETS` | `spec.discover` | Extra widget modules to load into `widgets.REGISTRY`, separated by commas or semicolons. Each entry is `pkg.mod`, `pkg.mod:attr` or a path to a `.py` file. See [Page specs](specs.md) |

## Next

- [Contributing](contributing.md): the rules a change must follow.
- [Transport and embedding](transport.md): the transport interface and your own backends.
