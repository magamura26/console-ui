# Rendering

This page describes the screen buffer widgets draw into, the drawing methods, and how a frame reaches the terminal. Read it when a cell prints wrong, a colour is off, or a frame sends more bytes than expected.

## The screen buffer

`Screen(cols, rows)` (`console_ui.screen`) is a grid of cells, the same model a terminal has. Each cell holds a glyph, a foreground colour, a background colour and attribute flags. They are stored in four flat lists, indexed `y * cols + x`:

| List | Holds | Fresh value |
|---|---|---|
| `scr.ch` | the glyph: one display cluster | `" "` |
| `scr.fg` | foreground colour | `"text"` |
| `scr.bg` | background colour | `"bg"` |
| `scr.at` | attribute flags (a bitmask) | `0` |

A parallel dirty mask marks the cells the next render must send. A primitive sets a cell's dirty bit only when one of its stored values changes, so drawing identical content costs nothing on the wire.

A double-width glyph (CJK, many emoji) takes two cells: the glyph in the first and the empty placeholder `""` in the second. Render sends nothing for `""`, so the terminal's own two-column advance keeps the row aligned. A wide glyph never straddles an edge: cut by the screen edge, a clip or an odd-width fill, it becomes a space. Overwriting either half of a wide glyph blanks the other half. A combining mark written on its own attaches to the glyph in the cell before it.

`app.screen` is the application's buffer. `app.screen.ch` joined as one string is a quick way to check what is on screen in a test.

## Colours

A colour is a theme role name such as `"accent"`, `"text"`, `"winBg"` or `"success"`, or any `"#rrggbb"`. The buffer stores the role name, and render resolves it through the active theme. `App.set_theme()` therefore leaves the buffer as it is and forces a full repaint, so the new colours reach every cell. A role the theme does not know, and that is not a hex value, renders as black.

`None` as a colour keeps the colour already in the cell.

## Drawing methods

| Method | Draws |
|---|---|
| `put(x, y, ch, fg=None, bg=None, at=0)` | one glyph |
| `text(x, y, s, fg=None, bg=None, at=0, clip=None, ellipsis=False)` | a string from `(x, y)`. `clip` limits it to that many columns; `ellipsis` marks a cut with `…` |
| `text_spans(x, y, spans, fg=None, bg=None, at=0, clip=None)` | styled `(text, fg, bg, at)` spans left to right; returns the columns drawn |
| `text_center(x, y, w, s, fg=None, bg=None, at=0, clip=None, ellipsis=False)` | `s` centred in `w` columns |
| `text_right(x, y, w, s, fg=None, bg=None, at=0, clip=None, ellipsis=False)` | `s` right-aligned in `w` columns |
| `fill(x, y, w, h, ch=" ", fg=None, bg=None, at=0)` | a rectangle of one glyph |
| `hline(x, y, w, ch, fg=None, bg=None)` | a horizontal line |
| `vline(x, y, h, ch, fg=None, bg=None)` | a vertical line |
| `box(x, y, w, h, fg="border", bg="winBg", style="single", join=False)` | a filled box with a border |
| `box_divider(x, y, w, fg="border", bg="winBg", style="single", join=False)` | a horizontal divider across a box, with tee ends |
| `rule(x, y, w, title=None, fg="border", bg="winBg", style="single", title_fg="title", align="left")` | a one-row rule, with an optional caption |
| `put_border(x, y, glyph, fg=None, bg=None, at=0, join=False, style="single")` | one border cell |
| `shadow(x, y, w, h)` | the drop shadow of a box: two columns to its right and one row below |
| `clear(fg="text", bg="desktopBg")` | the whole buffer as blanks |

Border styles are `single`, `double`, `round` and `thick` (`screen.BOX`). With `join=True`, a border drawn over another border merges with it, so two panels can share a line and their corners become tees and crosses.

`Screen.fit(s, width, ellipsis=True)` shortens a string to `width` display columns, and `screen.display_width(s)` measures one. Both count a wide glyph as two columns. `text_center` and `text_right` place the string by its length in characters.

### Control characters are never drawn

`put`, `text` (and what is built on it: `text_spans`, `text_center`, `text_right`, `rule`), `fill`, `hline` and `vline` replace every control character they are given. Tab, line feed, vertical tab, form feed and carriage return become a blank. The rest of U+0000 to U+001F, U+007F, and U+0080 to U+009F become `�` (U+FFFD). One character replaces one, so columns do not move.

A widget can therefore show a file name, a log line or a database value as it is: the text cannot reach the terminal as an escape sequence. `console_ui.screen.clean(s)` is the same replacement for your own use. `App.set_title()` removes control characters from the title.

Not covered: cells you assign yourself (`scr.ch[i] = ...`) and strings you pass to `Transport.write()` or `Screen.graphic()`.

### Clipping

Every primitive writes only inside the current clip rectangle, which starts as the whole screen. `scr.push_clip(x, y, w, h)` narrows it, and `scr.pop_clip()` undoes the last push. A pushed clip can only narrow the one around it. `with scr.clip(x, y, w, h):` pushes and pops even when the body raises. `scr.clip_rect` is the current clip as `(x0, y0, x1, y1)`, end exclusive. Containers push a child's box before they draw it, so a child cannot paint over its neighbours.

## Attribute flags

The `at` argument is a bitmask. The seven flags are exported from `console_ui.screen` and from `console_ui`:

| Flag | Value | SGR |
|---|---|---|
| `BOLD` | 1 | `1m` |
| `UNDERLINE` | 2 | `4m` |
| `ITALIC` | 4 | `3m` |
| `REVERSE` | 8 | `7m` |
| `DIM` | 16 | `2m` |
| `BLINK` | 32 | `5m` |
| `STRIKE` | 64 | `9m` |

Combine them with `|`:

```python
from console_ui import ITALIC, DIM

scr.text(2, 2, "draft", "accent", "winBg", ITALIC | DIM)
```

Terminal support varies. Bold, underline, reverse and dim work almost everywhere. Italic, blink and strike-through are the ones a given terminal may ignore.

## Shadows

Panels, menus and dialogs cast a shadow. By default it is translucent: what lies under it stays readable in darker colours. `app.shadow_style = "solid"` paints it flat in the theme's `shadow` colour; `"alpha"` is the default. `app.shadows = False` turns panel shadows off.

In the buffer, a shaded colour is the role or hex value behind a `~`, for example `"~winBg"`. `screen.resolve_color(palette, color)` gives the RGB of any cell colour, shaded or not.

## Composing a frame

`App` redraws every layer from the desktop up on every frame. That is the contract widgets rely on to erase what they stop painting. The layers, from bottom to top:

1. the desktop (the dotted background when `app.dotted` is True)
2. the menu bar
3. `App.before_draw(app, screen)`, when set
4. panel shadows
5. the widgets, in `app.widgets` order, each followed by its `after_draw` hook
6. the status bar
7. toasts
8. the tooltip
9. `App.overlay(screen)`, the open modal dialog
10. `App.after_draw(app, screen)`, when set

`App` takes a copy of the buffer at the start of the frame and works out the dirty cells against it at the end. A cell the desktop reset and a widget then painted the same as before never reaches the terminal. A frame with nothing to send is the empty string, and `App` does not write it.

Widgets that set `cache_draw` are not drawn again while their state is unchanged: the cells they painted last time are written back instead. `App.widget_cache = False` turns the cache off. While `before_draw` is set the cache is bypassed. See [Widgets](widgets.md).

When to compose a frame is the event loop's decision. See [Event loop and background work](event-loop.md). What a frame costs, and how to make it cheaper, is in [Performance](performance.md).

## Rendering to the terminal

`scr.render(palette, full=False, mask=None)` returns the ANSI string for the dirty cells. It walks each row as runs of consecutive dirty cells, positions the cursor once per run, and sends an SGR sequence only when colour or attributes change inside the run.

A full repaint happens on request: `scr.render(palette, full=True)`, `scr.mark_all_dirty()`, or `App.set_theme(...)`. It also happens after every resize.

`App.repaint()` composes the frame, renders it and writes it through `app.transport`. Nothing in the frame path writes to stdout directly, so recording and embedding both work at the transport. See [Transport and embedding](transport.md).

### Renderer switches

These are class attributes of `Screen`. Set them on the class, or on one instance.

| Attribute | Default | Effect |
|---|---|---|
| `Screen.lean` | `True` | byte-lean output. A blank cell whose background is already current and whose attributes show nothing sends no SGR. A colour-only change inside a run is sent as a `38;2` or `48;2` delta, not a full reset. Glyph spans are joined, and one `\x1b[0m` closes the frame. `False` restores the verbose stream byte for byte |
| `Screen.use_rep` | `False` | folds runs of five or more identical glyphs into `\x1b[nb` (REP), whole cells only, at some CPU cost |
| `Screen.carry_sgr` | from `TERM` | a run opens with the SGR that differs from the state the frame last set, not a full SGR |
| `Screen.short_moves` | from `TERM` | runs are reached with `\x1b[nC`, `\x1b[rowd` or `\x1b[row;colH`, and a gap of up to 4 unchanged ASCII cells is written again. A relative move is sent only after ASCII text; after any other character the next run is reached with `\x1b[row;colH`. A gap under a picture of `graphic` is moved over |
| `Screen.use_erase` | from `TERM` | 8 or more blanks are erased with `\x1b[nX` or `\x1b[K` where that is shorter |
| `Screen.sync_output`, `Screen.sync_min` | from `TERM`, `2048` | a frame of `sync_min` characters or more is wrapped in `\x1b[?2026h` ... `\x1b[?2026l` |
| `Screen.wire` | `None` | `"2.14"` (or `CONUI_WIRE=2.14`) sends the lean stream of console_ui 2.14 byte for byte, with none of the four switches above |
| `Screen.cursor` | `None` | `(x, y)` places and shows the hardware cursor at the end of each frame, for IME and screen readers. Setting it back to `None` hides the cursor again |
| `Screen.cursor_shape` | `None` | Shape of the hardware cursor. `None` sends nothing and leaves the shape to the terminal; `0` to `6` is a DECSCUSR shape (0 the terminal's default, 1 blinking block, 2 steady block, 3 blinking underline, 4 steady underline, 5 blinking bar, 6 steady bar), sent as `CSI Ps SP q` with the cursor when it changes and reset (`CSI 0 SP q`) when the app leaves the terminal. `TerminalView` sets it from the program's DECSCUSR. Windows Terminal is expected to honour it (not verified here); a terminal that does not simply ignores the sequence |
| `Screen.color_mode` | from the environment | `"truecolor"`, `"256"` or `"16"` |
| `Screen.plain` | from the environment | ASCII in place of the library's drawing glyphs |

"From `TERM`": the four switches are on for a terminal of today, all off for a VT100, ANSI.SYS or `dumb` type, and all but the erase under `screen`. The environment variables `CONUI_NO_CARRY`, `CONUI_NO_SHORT_MOVES`, `CONUI_NO_ERASE` and `CONUI_NO_SYNC` switch one each. The table of `TERM` values and the rule for the variables are in [Performance](performance.md#the-wire-and-the-terminal).

Lean output changes only the size of the stream; the painted cells are the same. A dotted-desktop keyframe at 140×70 drops from 306 KB to 18 KB.

### Colour mode

`Screen.color_mode` is set once at import by `screen.resolve_color_mode()`:

1. `CONUI_COLORS` set to `truecolor`, `256` or `16` wins. `24bit` and `true` also mean truecolor, and `ansi` means 16.
2. Otherwise `COLORTERM` set to `truecolor` or `24bit` gives truecolor.
3. Otherwise `TERM` set to `linux`, `vt100` or `dumb`, or starting with `linux` or `vt100`, gives the 16 standard colours (`30-37` and `90-97`, `40-47` and `100-107`).
4. Everything else is truecolor, including a plain `xterm-256color`, because SSH rarely forwards `COLORTERM`.

`256` sends xterm-256 palette indices (`38;5;n` and `48;5;n`), using the nearest entry of the 6×6×6 cube or the grey ramp. It is used only when `CONUI_COLORS=256` asks for it, for terminals that cannot show 24-bit colour.

### Plain mode

`CONUI_PLAIN` set to `1`, `true`, `yes` or `on` sets `Screen.plain`. Render then sends one ASCII character of the same width for every drawing glyph the library uses: borders, scrollbars, bars, arrows, markers and the spinner. The buffer is not changed, so widgets and hit tests see no difference, and third-party widgets get the same treatment. Text content, including accented and CJK letters, is left alone. The user side is in [Display and terminal](../user/display.md).

## Frame trace

Set `CONUI_TRACE=<path>` and `repaint()` appends one CSV line per frame to that file:

| Field | Meaning |
|---|---|
| 1 | epoch time in ms |
| 2 | draw time in ms (compose) |
| 3 | render time in ms |
| 4 | bytes written (UTF-8) |

Unset, the trace costs nothing. The render benchmark is the package `tests/bench/perf`. [Performance](performance.md) describes it and every switch.
