# Demo

The repository has one demo: `run_demo.py` at the root. It is a small
launcher for the `demo/` package. The demo is a single app with a Home page
and 41 pages (42 on Linux, which adds `terminal`) in three sections, **Features**, **Use cases** and **Lab**. Each
page is a working example of part of the library, and the page's help (F1
twice) says which widgets and APIs it uses.

Run it from the repository root in a truecolor terminal. A terminal of at
least 100x30 shows every page; a page that needs more than the terminal has
shows a card that names the size it needs.

```sh
python run_demo.py                     # Home
python run_demo.py --page datagrid     # open a page first
python run_demo.py --tour              # start the autopilot tour
python run_demo.py --list              # print the pages and exit
```

The demo needs nothing beyond Python. It runs on POSIX terminals and in the
Windows console.

## Command line

| Flag | Effect |
|---|---|
| `--page ID` | Open this page on top of Home. An unknown id exits with status 2 (see `--list`) |
| `--theme KEY` | Start in this theme. An unknown key exits with status 2 and lists the keys |
| `--list` | Print `id  section  title` for every page and exit |
| `--check` | Build every page headless at 100x30 and at 80x24, print one line per page, exit 1 if any page raises. Needs no terminal |
| `--tour` | Start the tour when the demo opens |
| `--record PATH` | Play the tour headless, write it to `PATH` as an asciicast v2 file (an existing file is overwritten), print one summary line and exit. Exit 1 if a step raised or the tour did not reach its end |
| `--no-saver` | Run without the screensaver |

## Keys

| Key | Action |
|---|---|
| `Ctrl+P` | Command palette: type to find Home or any page |
| `F2` | Home |
| `Alt+Left`, `Alt+Right` | The previous or next page in menu order; Home sits between the last page and the first |
| `Alt+1` .. `Alt+9` | The first nine pages of the current section. POSIX terminals only: the Windows console backend does not deliver Alt+digit, so the hints are hidden there. The menus and `Ctrl+P` reach the same pages |
| `Esc` | Back to the previous page. Home is the root, so `Esc` never quits. A page that has something open of its own closes that first |
| `F1` | Tooltip of the focused control; `F1` again opens the help of the page |
| `F10` | Menu bar. `Alt` plus the underlined letter opens a menu directly |
| `Tab`, `Shift+Tab` | Move focus |
| `Ctrl+Q`, `Ctrl+C` | Quit |

The menu bar holds the `≡` system menu (Help, Theme, Language, FPS counter,
Uncapped frame rate, About and Quit), then **Features**, **Use cases**, **Lab**
and **Tour**.
**Theme** lists the themes and previews the highlighted one on the whole
screen while you move; Enter keeps it, Esc puts the old one back. Every section
menu lists its pages and ends with Home.

## Features

One page per area of the library. Every page names the widgets it shows and
changes live as you use them.

| Id | Page | Shows |
|---|---|---|
| `layout` | Layout | Flex and Grid playground: tracks, gaps, wrap, join and variants, live |
| `containers` | Containers | Tabs, nested SplitPanes, ScrollView, accordion, Panel frames, Rules, cell edges (`Screen.edges`, `EDGE_*`), alignment |
| `inputs` | Inputs | Every input widget, with a live mirror of every value |
| `selectors` | Selectors | Every selection widget, all feeding one live sentence |
| `forms` | Forms | FieldRow, HelpPane, validation; the same form built from JSON (`demo/forms_page.json`); `to_spec` |
| `wizard` | Wizard | A three-step Wizard with validation and collected data, and a stand-alone Stepper |
| `loading` | Loading overlay | `LoadingOverlay` through `app.loading()`: a spinner and progress over a list, or over the whole page with Esc to cancel |
| `themeparts` | Theme parts | On entry the four kinds of message box, toast and log line side by side, painted in place with `draw_message_box` and `draw_toast`, and the choice widgets off, on, focused and disabled; a checkbox takes the colours of the parts away. In the second view the same table, list, input, button and progress bar without and with theme parts, and a list with a part an application registered; where each slot of the focused widget's part comes from (`part_origin`); "Save as my theme" writes the right column into the user's theme folder (`save_theme`, `user_dir`, `refresh`); the theme builder is named by its command, `contheme`, and not started |
| `datagrid` | Data grid | A million virtual rows, heat, sparkline cells, a live market with charts |
| `charts` | Charts | Live line and bar charts, sparklines, gauges, progress bars, a canvas to draw on |
| `text` | Text | Colour tags, ANSI, clickable regions, search, reveal effects, Markdown, hex |
| `syntax` | Syntax highlighting | A language list, an editable TextArea with line numbers coloured per language, and fenced Markdown code in the theme's colours |
| `pictures` | Pictures | PNG with alpha, JPEG, a live GIF, fits, cell modes, kitty and sixel, open any file, the product logos |
| `dialogs` | Dialogs | Message boxes, prompts, file dialogs, palette, popups, toasts, tooltips, a context menu, a custom `app.modal` that also closes by itself through `finished=` |
| `dragdrop` | Drag and drop | Two file lists in windows on a desk: drag a file or the marked files to the other list or onto a folder row; the key bar names the last drop (`App.hotkeys_status`), remembers and restores the layout (`Desk.snapshot`, `Desk.apply`) and moves a window with the keys (`window.move_size`) |
| `chrome` | Effects and bars | Intro effects, page transitions, shadows, zebra rows, the desktop and the four menu and status bar layouts |
| `system` | System | Suspend to an editor or a shell, a shell in a window over the page (`app.shell_window`, F4), the clipboard, macros, a key and mouse tester, `@key` strings |

## Use cases

Small applications built from the same widgets.

| Id | Page | Shows |
|---|---|---|
| `backup` | Backup console | Jobs, a live run with throughput, storage gauges and a restore wizard |
| `logs` | Log explorer | Live tail over thousands of lines: level filter, regex search, bookmarks |
| `monitor` | System monitor | Cores, memory, disks, network and a process table you can sort and kill from |
| `kanban` | Kanban board | Drag cards between columns with the mouse or move them with keys |
| `fieldguide` | Field guide | A documentation reader with pictures inline in the text |
| `guide` | Guide browser | This library's own guide: contents, links and full-text search |
| `files` | File commander | Two panes over this repository, with a preview for every kind of file; F3 opens a `FileViewer` with line numbers (`l`) and visible spaces (`s`) |
| `sheet` | Spreadsheet | Cells edited in place, formulas, recalculation and a live chart |
| `designer` | Page designer | The library's own page designer in one view, over a sign-up form that builds itself; `Ctrl+G` hands the keys back |
| `slides` | Slide deck | A talk about console_ui given from the terminal: nine slides, a live chart, a small running program and a cut between slides |

## Lab

Effects and experiments at the edge of what a terminal does.

| Id | Page | Shows |
|---|---|---|
| `desktop` | Floating windows | Overlapping, draggable, resizable windows with live content; F4 cycles the active window through the frames classic, edge, none, rule and box |
| `glass` | Glass | Translucent panels over a playing GIF and a live chart |
| `inception` | Inception | The demo running inside itself, and one page in all 21 themes at once |
| `morph` | Theme morph | Themes cross-fade into each other instead of switching |
| `scene` | Scenes | Plasma, fire, a starfield, falling glyphs and a Mandelbrot explorer |
| `bigtype` | Big type | Block-letter banners, a large clock, your own text and a marquee |
| `race` | Wire race | Two terminals inside the app paint the same 24 frames at modem speed, one through the 2.14 wire and one through the current one |
| `rewind` | Rewind | The demo records itself; the whole screen runs backwards under a scrub bar, and the tape can be saved as a `.cast` file |
| `cuts` | Page cuts | Eight cuts (slide, push, lift, doors, zip, melt, cube, zoom) between pages, a film strip of each, and a switch that plays the chosen one on every page change |
| `demolish` | Demolition | Collapse, Burst, Vortex, Melt and Quake take the screen apart cell by cell and put it back |
| `xray` | X-ray | Developer tools over the live app: widget boxes, a contrast map, colour-vision simulation, repaints and find, with a lens that follows the pointer |
| `gravity` | Gravity | A sign-up form whose controls fall, bounce and can be thrown, and still take input |
| `walk` | Gallery walk | A first-person 3D gallery hung with this demo's own pages; Enter in front of a picture opens that page |
| `tricks` | Tricks | What the framework lacks and how the demo does it anyway, with links |
| `terminal` | Shell | A real shell in a widget (Linux only; not listed on Windows): `$SHELL` on a PTY, drawn by a `TerminalView` from `console_ui.vt`; bash, vim and less run inside the page |

## Idle and speed

The demo sets `idle_repaint = "auto"` (see the Performance page of the guide). An
idle tick composes a frame only when something changed, so a page that does not
animate writes nothing to the terminal while you read it. A page's `tick(app, now)`
returns `False` when it moved nothing. The preview on Home advances the highlighted
page in turn, in its own pass every 0.2 seconds (`PREVIEW_TICK` in `demo/home.py`),
and only a page that a draw has already built; the hero band animates by itself.
The scene, big type, glass and inception pages and the shared shader and big-text kits draw rows with `Screen.cells`.

## Tour and recording

The **Tour** menu (or `--tour`) plays the demo by itself: it opens Home and
every page in menu order, types into fields, switches tabs, drags a card and a
window and zooms a fractal. The events go through `App.inject`, so a page
receives what a person would send. A caption bar on the last row of the page
area says what is going on. While the tour plays: `Space` pauses, `+` and `-`
change the speed, any other key stops it. The Tour menu also sets the speed to
0.5x, 1x or 2x.

**Tour, Record** in the menu writes `conui-tour.cast` in the current
directory, after asking when the file exists. From a shell:

```sh
python run_demo.py --record tour.cast
```

The output is an asciicast v2 file, played back with `asciinema play
tour.cast`. Recording is headless and runs on a made-up clock, so it needs no
terminal. `--theme KEY` records in that
theme. What each page does during the tour is defined in `demo/tour.py`;
the captions are in `demo/i18n/tour/en.json`.

## Screensaver

After 60 seconds without a key or a mouse event the whole screen shows an
animated scene with the time in block letters drifting across it. The scene
changes every few seconds. Any key or mouse event brings the demo back exactly
as it was; the event that wakes it is swallowed, so it presses nothing
(`Ctrl+Q` and `Ctrl+C` wake it and still quit). It never starts during the
tour, while a dialog, menu or tooltip is open, or in a static or nested app.
`--no-saver` turns it off. The code is `demo/saver.py`.

## Checking the demo

```sh
python run_demo.py --check
```

builds every page headless at 100x30 and 80x24 and prints one line per page.
The tests are `tests/test_demo_*.py`: `test_demo_registry.py` composes every
page at 140x40, 100x30, 80x24, 40x12 and 1x1 and fails if a widget leaves its
container; each page with behaviour of its own has a `test_demo_<id>.py`.

## Adding a page

Drop one module into `demo/features/`, `demo/usecases/` or `demo/lab/`. The
registry scans those folders; there is no list to edit and the menus, the
palette, `--list`, `--check` and the tour pick the page up. The section a
page belongs to is the folder it lives in.

```python
# demo/lab/example.py
from demo.kit.page import DemoPage
from demo.registry import PageInfo
from console_ui import widgets


class ExamplePage(DemoPage):
    min_size = (60, 16)            # page area; at most 100x28
    help = "@demo.example.help"

    def content(self, app):
        return [widgets.Label(2, 1, "...")]


PAGE = PageInfo("example", order=80, title="@demo.example.title",
                blurb="@demo.example.blurb", factory=ExamplePage, tags=("lab",))
```

The contract:

- **Module.** `PAGE = PageInfo(id, order=, title=, blurb=, factory=, tags=)`.
  Discovery does not catch import errors: a module that fails to import
  breaks the whole demo, so import it before saving.
- **Page class.** Subclass `DemoPage` and implement `content(app)`, which
  returns the widgets. `enter(app)`, `leave(app)`, `tick(app, now)` and
  `escape(app)` are optional; `tick` returns False when nothing moved, so
  that an idle pass composes nothing; `escape` returns True when the page closed
  something of its own. Never override `build`, `on_enter` or `on_leave`.
  Keep state that must survive a remount in `self.state`. `tick_interval` on
  the class sets a faster tick while the page is mounted.
- **Size.** `min_size` is `(cols, rows)` of the page area, which is the screen
  without the menu and status rows. Below it the base class shows the size
  card and does not call `content`.
- **Layout.** Use `Flex` and `Grid` with `fill=True` and `variants`.
- **Keys.** `app.key_capture`, `app.on_escape` and `app.on_resize` belong to
  the shell. Add a capture with `nav.push_capture(app, fn)` in `enter` and
  `nav.pop_capture(app, fn)` in `leave`. Taken: `Ctrl+P`, `F2`,
  `Alt+Left`, `Alt+Right`, `Alt+1` .. `Alt+9`, the menu letters, `Tab`, `F1`,
  `F10`, `Esc`, `Ctrl+Q`, `Ctrl+C`.
- **Time.** Use `app.clock()` and `sim.for_app(app)` (`from demo.kit import sim`), never
  `time.time()` or `random` directly: a static app must draw the same frame on
  every run.
- **Strings.** Every string is in `demo/i18n/<id>/en.json` under the prefix
  `demo.<id>.`, with placeholders written `{name}`. Needed keys: `title`,
  `blurb` and `help`. Every `demo.<id>.` literal in the module must exist in
  the file.
- **Tests.** `tests/test_demo_registry.py` covers every page automatically. A
  page with behaviour of its own gets `tests/test_demo_<id>.py`.

The module docstrings of `demo/kit/` (`page.py`, `sim.py`, `color.py`,
`appview.py`, `shader.py`, `bigtext.py`) describe the shared pieces, and
`demo/nav.py` describes the keys and the capture chain.

Five more modules of `demo/kit/` serve the pages that work on the finished
frame, the hook chains and the terminal's bytes:

| Module | What it gives a page |
|---|---|
| `fx` | The frame-effects host (`app.fx`). An effect reads the cells the app has just drawn and writes others over them; when it ends, the next frame is the plain app again. `fx.Frame` copies a screen |
| `hooks` | `Link`: one link in a hook chain of the app (`mouse_capture`, `key_capture`, `before_draw`, `after_draw`), so several parts of the demo can hold the same hook and leave in any order |
| `cuts` | `Cut`: a page moving out while another moves in, for the eight kinds of the Page cuts page; `mix` is the picture itself, for two frames and a progress |
| `vt` | `Vt`, a small model terminal that applies the bytes `Screen.render` writes, and `VtView`, the widget that shows one |
| `tape` | `Tape`, which records every changed frame of the session as cells, and `Replay`, which runs the screen back under a scrub bar |

## The test fixture

`tests/fixture_app.py` is the former root `demo.py`, a single kitchen-sink
screen of the basic controls kept as a fixture for the tests that need a
small, stable app (`python tests/fixture_app.py` runs it). The web export tool
`tools/webexport.py` takes its kitchen-sink screenshot from it.
