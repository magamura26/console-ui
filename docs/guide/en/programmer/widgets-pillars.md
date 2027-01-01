# Widgets added by the framework pillars

`TreeTable`, `DiffView`, `Wizard` / `Stepper`, `Window` / `Desk`, clickable hyperlinks and the `highlighter` hook of `TextArea` and `DiffView`. All are registered widgets (`kind`, `PROPS`, spec round trip where it applies), take their keys from [actions](actions-keymaps.md) and draw from the existing theme roles; no theme key was added. The demo shows each of them: TreeTable and DiffView on the Data grid page, Wizard on the `wizard` page, Desk on the Lab "Desktop" page, links on the text page.

Examples share one headless app; `app.add(widget)` places a widget and `app._dispatch(key)` sends a key.

## TreeTable

`TreeTable(x, y, w=60, h=12, cols=None, roots=None, children=None, cells=None, on_select=None, on_activate=None, lazy=True, separators=True, header=True)`. `Tree`'s expand and collapse model with `Table` columns: column 0 holds the indent and the expander.

| Argument | Meaning |
|---|---|
| `cols` | Column dicts `{"title": str, "w": int, "align": "right", "fmt": callable(value) -> str}`. A column without `w` takes the width left over (at least 4); the last column stretches to the right edge when the declared widths fall short |
| `roots`, `children` | As for `Tree`: nodes are opaque and never written to. `children(node)` (or `node.children`) gives the child nodes; with `lazy` they are fetched on first expand |
| `cells(node)` | The raw cell values, one per column, column 0 first. Default: a tuple or list node is its own row, anything else is the single cell `str(node)` |
| `on_select(node, app)`, `on_activate(node, app)` | The selection moved; Enter or a double click |

Rows are flattened once per expand, collapse or sort and only the visible cells are formatted, so 100 000 rows scroll like 20. Sorting orders the nodes inside each level, children stay under their parent: `sort_by(col)` sorts, the same column again reverses it, a click on a title does the same. Text sorts naturally (`"2"` before `"10"`), `None` last. After changing node data in place, call `invalidate()`. Also: `selected()`, `expand(node)`, `collapse(node)`, `toggle(node)`, `expand_all(node)`, `is_expanded(node)`, `rows()`.

Keys, all rebindable: `list.down`, `list.up`, `list.page_down`, `list.page_up`, `list.home`, `list.end` (arrows, PgUp, PgDn, Home, End); `tree.expand` (Right: expand, or step to the first child), `tree.collapse` (Left: collapse, or step to the parent), `tree.toggle` (Space), `tree.expand_all` (`*`), `tree.activate` (Enter); `table.sort` (`s`, again reverses), `table.sort_next` (`S`, next column). A click on a row selects it, a click on the glyph toggles it, the wheel moves.

```python
from console_ui.widgets_tree import TreeTable

class Node:
    def __init__(self, name, size, kids=()):
        self.name, self.size, self.kids = name, size, list(kids)

files = [Node("src", 120, [Node("app.py", 80), Node("util.py", 40)]), Node("README", 3)]
picked = []
tt = app.add(TreeTable(0, 0, 50, 8,
    cols=[{"title": "Name", "w": 24}, {"title": "Size", "w": 8, "align": "right"}],
    roots=files, children=lambda n: n.kids, cells=lambda n: (n.name, n.size),
    on_activate=lambda n, app: picked.append(n.name)))
app.focus_idx = app.widgets.index(tt)
app._dispatch("s")                          # sort by Name: README before src
assert tt.rows()[0][0].name == "README"
assert tt.selected().name == "src"          # the selection follows its node
app._dispatch("RIGHT")                      # expand src
assert len(tt.rows()) == 4
app._dispatch("ENTER")
assert picked == ["src"]
```

Frame cost, 200x58, 2 000 rows expanded, 4 columns: 2.6 ms (py) and 2.0 ms (rust) best, against 2.7 and 1.35 ms for `Tree` in the same run.

## DiffView

`DiffView(x, y, w=80, h=20, a_lines=(), b_lines=(), mode="unified", context=3, a_title=None, b_title=None, frame="none")`. The two texts are lists of `str` (a single `str` is split into lines). The diff comes from `difflib.SequenceMatcher` opcodes (`line_opcodes(a, b)` anchors on unique lines for big inputs). Unchanged runs longer than `2 * context` fold into a hunk header line; changed line pairs get a word-level highlight. Colours blend the `success` (added), `danger` (removed), `warning` (changed words) and `info` (hunk headers) roles into the background.

Assigning `a_lines`, `b_lines`, `mode` or `context` recomputes on the next draw; after changing a list in place call `refresh()` (`set_lines(a, b)` assigns both). Public state: `top`, `left` (sideways scroll), `current` (index of the change the next / previous commands last went to, -1 before any), `on_change(index, app)`. Methods: `changes()`, `change_count()`, `hunks()`, `goto_change(i)`, `next_change()`, `prev_change()`, `toggle_mode()`, `expand_fold()`, `expand_all()`, `collapse_all()`.

Actions: `diff.next_change` (`n`, `F7`), `diff.prev_change` (`p`, `Shift+F7`), `diff.toggle_mode` (`m`), `diff.expand_fold` (Enter, a click on a fold), `diff.expand_all` (`e`), `diff.collapse_all` (`c`), `diff.scroll_left` / `diff.scroll_right` and the `list.*` movement keys.

```python
from console_ui.widgets_diff import DiffView

dv = app.add(DiffView(0, 10, 60, 8, ["a", "b", "c", "d"], ["a", "B", "c", "d", "e"],
                      context=1, a_title="old", b_title="new"))
assert dv.change_count() == 2
assert dv.next_change() and dv.current == 0
dv.mode = "split"                           # two columns
assert dv.rows()
```

A 10 000-line file with 200 changes, 200x58: 2.8 ms median (py, Windows), 4.3 ms (py, WSL); computing the diff takes 11 ms (Windows) with `line_opcodes`, against 377 ms for plain `SequenceMatcher`.

## The `highlighter` hook

`TextArea` and `DiffView` (`highlighter`, and `highlighter_b` for the new side) accept any object that follows one protocol; the syntax highlighter of the syntax work plugs in here and nothing in `console_ui` imports it. With `highlighter = None` (the default) the widgets paint exactly as before.

| Method | Contract |
|---|---|
| `spans(index, text)` | For each visible line: `[(start, end, role)]`, str indices into `text`, end exclusive, `role` a `"syn.<token>"` name that is not a theme key |
| `style(role)` | `None` (default colours), a foreground (`"#rrggbb"` or a role name) or `(fg, attrs)` |
| `invalidate(index)` | Called by the widget for each line an edit changes (key, paste, undo, redo); later lines may change state too. `set_text` invalidates line 0 |
| `attach(get_line, line_count)` | Optional; called when the highlighter is set, so it can pull earlier lines |

A selection is painted after the spans and wins over them.

```python
from console_ui.widgets_input import TextArea

class Shouting:
    """Colours the first letter of every capitalised line."""
    def spans(self, index, text):
        return [(0, 1, "syn.keyword")] if text[:1].isupper() else []
    def style(self, role):
        return "#ff8800"
    def invalidate(self, index):
        pass

ta = TextArea(0, 19, 30, 3, text="Hello\nworld")
ta.highlighter = Shouting()
dv.highlighter = Shouting()
app.add(ta)
app._compose(app.screen)                  # draws a frame into app.screen
```

## Stepper and Wizard

`Stepper(x, y, w=1, steps=None, current=0, clickable=False, on_select=None)` is a one-row step bar, usable alone: `✓ Account › 2 Profile › 3 Done`. Steps before `current` are done, the rest dim; a row too narrow shrinks the other steps to their marker. With `clickable=True` a click on a done step calls `select(i)`, which sets `current` and fires `on_select(i, app)`. It is not a focus stop.

`Wizard(x, y, w, h, steps=None, title=None, on_finish=None, on_cancel=None)` is a boxed container that shows one step at a time under a `Stepper`, with Cancel at the left of the button row and Back and Next (Finish on the last step) at the right. `h` is at least 7: border and title, step bar, divider, body (`h - 6` rows), error row, buttons.

`steps` is a list of `(title, content)` or `(title, content, validate)`. `content` is a widget, or `callable(wizard) -> widget` called the first time the step is shown (so a later step can read the data of the earlier ones); it is built once and kept, so Back shows the same widget with what the user typed. The wizard sizes it to the body when its `stretch` allows. `validate(wizard) -> None | str` runs when Next or Finish is pressed with the step's values already in `wizard.data`; a string refuses the change and is shown above the buttons. Going Back never validates.

Collected data: when a step is left, `wizard.collect(i)` merges its values into `wizard.data`. If the step widget has a callable `collect()`, a returned dict is merged key by key and any other non-None value is stored under the widget's `name`. Otherwise the step widget and everything below it is walked and every widget with a non-empty `name` contributes `data[name] = widget.value` (`checked` for a `Checkbox`, `sel` for a `RadioGroup`-like widget). `on_finish(data, app)` gets a copy; `finished` and `cancelled` record how it ended. Methods: `next()`, `back()`, `goto(i)`, `cancel()`, `step_widget(i)`; `index`, `error`, `data`.

Actions: `wizard.next` (`Ctrl+PgDn`, `Alt+N`, `Alt+Right`), `wizard.back` (`Ctrl+PgUp`, `Alt+B`, `Alt+Left`), `wizard.cancel` (no key). They are reached through key bubbling from the controls inside the wizard; the wizard itself is not a focus stop.

```python
from console_ui.widgets import Label, TextInput
from console_ui.widgets_wizard import Stepper, Wizard

email = TextInput(2, 0, w=20, value="")
email.name = "email"

def need_address(wiz):
    return None if "@" in wiz.data.get("email", "") else "Enter an address"

results = []
wiz = app.add(Wizard(0, 0, 50, 12,
                     [("Account", email, need_address), ("Done", Label(0, 0, "Ready"))],
                     title="Setup", on_finish=lambda data, app: results.append(data)))
wiz.next(app)
assert wiz.index == 0 and wiz.error == "Enter an address"
email.value = "ada@example.com"
wiz.next(app)
assert wiz.index == 1
wiz.next(app)                                # Finish
assert results == [{"email": "ada@example.com"}] and wiz.finished
assert Stepper(0, 0, 40, ["One", "Two", "Three"], current=1).steps == ["One", "Two", "Three"]
```

## Window and Desk

`Desk(wins=(), memory=None, taskbar=True)` is one container widget that adds overlapping windows to a layout that otherwise has none: a z-order list (bottom first, the last window is active), drag by the title bar, resize by the corner, maximise and close glyphs, a taskbar row (a press raises, reopens or hides a window; the digits `1` to `9` press an entry), geometry memory, and clamping to the work area on every layout, so a smaller terminal moves and shrinks what it must and a larger one gives it back. The desk is the one focus stop; it hands keys to the child of the top window, and an arrow the child has no use for moves the window. `children()` lists the children of the open windows, so the app's animation walk reaches them. `Desk.wallpaper(scr, t)` paints the plain desktop; a subclass overrides it to decorate (the Lab demo adds plasma, a clock and a GIF this way).

`Window(key, title, child, spot=(0.5, 0.5, 0.4, 0.5), min_size=(14, 5), closable=True, resizable=True, raw=False, frame="classic")` uses the following geometry. Until the first layout, `spot` is `(ax, ay, fw, fh)`, the size as a share of the work area (a whole number is that many cells) and the position as a share of the room left over. After that `x, y, w, h` hold the geometry in cells, relative to the work area, as the user left it. `memory` is a dict (a page's state) the geometry and z-order are kept in, so the windows are where they were after a remount. The child's `focusable` is set to False.

Actions of the desk (`window.*`): `cycle` (`F6`), `cycle_back` (`Shift+F6`), `close` (`F8`), `maximise` (`F9`), `move_left` / `right` / `up` / `down` (`Ctrl+arrows`, `Desk.STEP` = 2 columns, 1 row), `resize_left` / `right` / `up` / `down` (`Shift+arrows`).

```python
# an app with nothing else on the page (F6 goes to the focused desk)
from console_ui.widgets_window import Desk, Window

memory = {}
desk = app.add(Desk([Window("log", "Log", Label(0, 0, "hello"), spot=(0.1, 0.1, 30, 6)),
                     Window("ed", "Editor", TextArea(0, 0, 10, 3), spot=(0.6, 0.5, 30, 6))],
                    memory=memory))
app.focus_idx = app.widgets.index(desk)
app._compose(app.screen)                  # draws a frame into app.screen
assert desk.active().key == "ed"
app._dispatch("F6")                          # bring the next window up
assert desk.active().key == "log"
app._dispatch("F8")                          # hide it
assert not desk.find("log").open
```

### Window frames

Set `Window(..., frame="edge")` to draw lines on the outermost content cells. The window keeps its position and size when you change `win.frame`. Call `desk.layout()` to update the child immediately or let the next draw do it.

| Frame | Content in a 32 × 9 window | Mouse controls |
|---|---|---|
| `classic` (default) | 30 × 7 | Solid title bar and resize corner |
| `box` | 30 × 7 | Title in the top border and resize corner |
| `rule` | 32 × 8 | Draggable title row |
| `edge` | 32 × 9 | Every cell belongs to the child |
| `none` | 32 × 9 | Every cell belongs to the child |

In the Floating windows demo (`python run_demo.py --page desktop`), press F4 to cycle the active window through these styles. Use F6 to change windows, Ctrl+arrows to move and Shift+arrows to resize. In a raw window the child owns the keys, so keep a taskbar or provide another way to manage the window.

For custom drawing, call `screen.edges(x, y, w, h)` after painting the contents. It preserves text, links and existing attributes. For a single cell, combine `EDGE_TOP`, `EDGE_BOTTOM`, `EDGE_LEFT` and `EDGE_RIGHT` with the usual flags, for example `screen.put(x, y, "A", at=BOLD | EDGE_TOP | EDGE_LEFT)`.

The terminal determines which lines are visible. ANSI uses overline and underline where supported. Consoles that ignore overline may show only the bottom line. ConsoleUI adds transparent side lines automatically on terminals it recognizes as supporting Kitty graphics. Set `CONUI_EDGES=ansi` to disable graphics or `CONUI_EDGES=kitty` to request them explicitly. On a classic Windows console, `CONUI_EDGES=win32` enables native grid lines in full-screen mode. Windows may reduce the edge cells to its 16-colour palette. None of these settings changes the content area.

### Windows that change at run time

`Desk(wins=(), memory=None, taskbar=True, on_close=None, on_menu=None)` also serves an app whose windows come and go, such as `conmux desk` (one terminal window per session) or ConNAV (panels, files, shells and jobs, each in a window in desk mode):

- `add(win)` puts a window on the desk: on top, open, last in the taskbar, its child out of the focus ring. Geometry kept in `memory` under its key is recalled (place, and whether it was maximised); otherwise `spot` places it at the next layout. A key already on the desk raises `ValueError`. It returns the window.
- `remove(win)` takes it off the desk (z-order, taskbar, children); a drag or press that involves it ends. Its geometry stays in `memory`, so a window added later with the same key comes back where it was. A window that is not on the desk is ignored.
- `on_close(window, app)` is called when the person closes a window (the close glyph, `window.close`, `request_close`). The window is then removed, unless the callback returns False. Without `on_close`, closing only hides the window and its taskbar entry reopens it.
- `on_menu(window, app)` gives the right-click menu of a title bar, a frame or a taskbar entry, and of the bare desktop with `window` None: menu items as `Widget.context_menu` returns them, or None for no menu. A right click over a window's child goes to the child.
- `tile()` lays the open windows side by side over the whole work area, in taskbar order: of the grids where every window gets at least its `min_size`, the one whose smallest cell is largest (`Desk.TILE_ASPECT` weighs width against height). It restores maximised windows and leaves the z-order and hidden windows alone. When the windows cannot fit, it cascades them and returns False.
- `cascade()` stacks the open windows from the top-left corner, each `Desk.CASCADE_STEP` (4 columns, 1 row) right of and below the one under it, in z-order, all the same size (at most three quarters of the work area, never below `min_size`). It returns False when the steps run past the work area and some title bars are covered.

### Raw windows for terminals

`Window(..., raw=True)` is for a child that wants the keyboard to itself, such as the `TerminalView` of a `LocalTerminal`. While a raw window is the active one, every key goes to its child: no taskbar digits, no `window.*` keys, no arrow moves. A paste reaches the child whole (a terminal child brackets it when its program asked for that), the wheel over a raw window goes to its child's `sink` whether the window is on top or not, and a double click on a title bar maximises instead of sending Enter to the child.

The app still takes some keys before any widget sees them: `Tab`, `Shift+Tab`, `Ctrl+C`, `F10` and `Alt` letters. `Desk.capture` is an `App.key_capture` that hands those to the raw window first:

```python
desk = app.add(Desk([], on_close=closed, on_menu=menu))
desk.pass_keys = ("F12",)          # these go on to the app (here: the app's menu key)
app.key_capture = desk.capture
```

`capture` passes a key on to the app when the desk does not have the focus, when the active window is not raw, when the key is in `pass_keys`, when the child does not take it, and while a menu or a modal dialog is open (with `App.capture_modals` set, those keys are offered to the capture too). Since such an app has no free key for window actions, give every one of them a menu item (`on_menu` and the menu bar); that is how `conmux desk` works.

`capture` asks the child's own `capture(app, key)` first when it has one, then the child's `on_key`. A `FilePanels` in a raw window gets `Tab` and `Ctrl+U` this way: its `capture` counts the panels as focused while they are the child of the top raw window of the desk that has the focus, or inside that child. A key the panels do not take, such as `F5`, goes on to the app. The two panels of ConNAV are a subclass of `FilePanels` in a raw window with `frame="none"` that fills the desk.

### Storing the layout, placing with the keys, title markers

- `desk.snapshot()` returns the layout as plain data: `{"version": 1, "windows": [{"key": ..., "x": ..., "y": ..., "w": ..., "h": ..., "open": ..., "maxed": ...}, ...]}`, the windows in z-order, the bottom one first. `desk.apply(snapshot)` takes one back and returns the keys it names that are not on the desk. Windows the snapshot does not name keep their place and lie above the named ones. An entry or a value that is not valid is skipped, and True or False is no number. A window that is not `closable` stays open whatever the snapshot says. `"version"` is not looked at: a later version may add fields, which `apply` does not read, and gives no field another meaning, so a snapshot of any version is applied as far as it is known. The desk reads and writes no file: the application stores the data. ConNAV keeps a snapshot in each saved layout, beside what it needs to make the windows again (`apps/connav/core/layouts.py`).
- The action `window.move_size` starts a mode for the top window: the arrows move it by `Desk.STEP`, Shift+arrows size it, `Enter` ends the mode and `Esc` ends it and puts the window back. Any other key and a mouse press end it too, and are then handled as usual. The mode takes its keys before the app's own keys, before `App.key_capture` and `App.on_escape`, and before the child of a raw window, so a terminal window can be placed without the mouse and `Esc` always puts the window back. It needs no `key_capture`. The mode also ends, the window staying where it is, when the desk loses the focus to another widget and when a dialog or a menu opens. While it is on, the window's title shows `↔` and the hint of the keys is the desk's `status_hint`; an app with `chrome = "hotkeys"` shows the hint in the status place of its key bar. No key is bound to the action: put it in a menu, or call `desk.begin_move_size(win=None)`, which returns False for a maximised window and for a desk that has no room yet. `desk.move_size` is the window being placed, or None, and `desk.end_move_size(keep=True)` ends the mode.
- `Window(..., badge="")` and `window.badge` put a marker in front of the title in the title bar: a text, or a `callable(window)` that returns one. The taskbar entry shows the title alone. A window with the `edge` or `none` frame has no title row and shows no marker.
- A drag between widgets (`App.start_drag`, see [Input](input.md#drag-and-drop-between-widgets)) reaches the child of the window under the pointer. Held over a taskbar entry for `Desk.TASK_HOLD` seconds (0.5) it raises that entry's window. A window that is closed or removed while a press on its child is a drag cancels that drag. A subclass that takes drops on a window itself overrides `drop_accepts` and `on_drop`.

## Hyperlinks (OSC 8)

`Screen.link(x, y, w, url)` makes the `w` cells from `(x, y)` a link: the terminal lets the user open it, and one that does not know the sequence shows the text as it is. Call it after drawing those cells: a link holds only while its cells keep what they held, so whatever is drawn over them later takes the link off. Clipped like the drawing primitives; a later link over the same cells replaces the earlier one. `Screen.links` is row -> `[(x0, x1, url)]`, end exclusive; `clear()`, `resize()` and the start of an App frame drop every link. `link_url(url)` cleans the address: control characters dropped, blanks and non-ASCII percent-encoded, empty or longer than `LINK_MAX` (2048) gives no link.

```python
from console_ui import markup
from console_ui.screen import Screen

scr = Screen(40, 3)
scr.text(0, 0, "docs")
assert scr.link(0, 0, 4, "https://example.com/docs")
assert scr.links == {0: [(0, 4, "https://example.com/docs")]}
spans, links = markup.parse_links("see [link=https://example.com]the docs[/link]")
assert links == [("https://example.com", 4, 12)]
```

In widgets: `Label(link=url)` links the whole caption; `Label(markup=True)` and `TextView(markup="tags")` link `[link=url]text[/link]` parts (ends at `[/link]`, the next `[link=...]` or the end of the text; `[link=]` only ends one); `MarkdownView` links every link whose address has a scheme (not `#anchors` or relative paths). A widget's draw cache keeps the links it recorded and replays them with its cells.

How it reaches the terminal: after the normal render (the Python renderer, the 2.14 path or the Rust one, none changed, `CORE_ABI` untouched) a Python pass sends each span the frame painted again, as `CUP`, `ESC ] 8 ; ; url ESC \`, the same glyphs and SGR, `ESC ] 8 ; ; ESC \`. The screen looks identical; the terminal makes the span clickable. A frame with no link now and none shown costs one test and its bytes are unchanged. The pass is skipped for `TERM=dumb`, `vt100`, `linux` and `screen*` (`Screen.hyperlinks`); `CONUI_NO_LINKS=1` turns links off everywhere, `CONUI_NO_LINKS=0` on. Windows Terminal honours OSC 8; conhost shows plain text. Cost with 60 links of 20 cells, 200x60: a full frame 0.97 ms against 0.79 ms (py), 0.42 against 0.21 ms (rust); a one-cell change 0.07 ms against 0.004 ms, the price of settling 60 spans.

## LoadingOverlay

`console_ui.widgets_overlay.LoadingOverlay`, opened through `App.loading(widget=None, text="", progress=None, on_cancel=None)`. It shades the widget's rect (the page rect when `widget` is None), draws a box with a spinner, the text, an optional progress bar (`progress` 0..1, None for none) and an `Esc` hint when `on_cancel` is set. The spinner runs on `set_interval(0.08)`: with `tick_interval = None` the loop wakes only for spinner frames while the overlay is shown and makes no pass after `close()`.

```python
def work(worker):
    with app.loading(table, text="Fetching", progress=0.0) as h:
        for i, chunk in enumerate(chunks):
            fetch(chunk)
            h.update(progress=(i + 1) / len(chunks))

app.run_worker(work)
```

Input: the overlay is the topmost widget, so clicks and the wheel over it stop there; keys stop when it covers the page or the focused widget is inside the covered one. `quit_key`, EOF and focus reports pass. `Esc` runs `on_cancel(app)` (action `overlay.cancel`, rebindable). Every handle call from another thread goes through `App.post`. A widget added after `loading()` is drawn above the overlay.

## FileViewer

`FileViewer` (`console_ui.widgets_view`) shows a file, or a `ByteSource`, read-only. It takes focus. Its constructor takes `source` or `path` and the options below. `line_numbers`, `show_whitespace` and `selection` are plain attributes: set them on the instance.

| Option | Default | Effect |
|---|---|---|
| `wrap` | `True` | Wrap lines at the width, else scroll sideways |
| `tab_size` | `8` | Columns between tab stops |
| `hex` | `False` | Hex dump instead of text |
| `follow` | `False` | Stay on the end of a growing file |
| `syntax` | `None` | Colour as `"auto"`, a syntax name, or `None`; see [Syntax highlighting](syntax.md) |
| `line_numbers` | `False` | A 7-column gutter with the line number. Text only: a hex dump or a width under 20 columns shows none. A wrapped row has no number |
| `show_whitespace` | `False` | Draws each space as `·` |
| `selection` | `None` | A half-open byte range `(start, end)` painted as a highlight. While it is set it replaces the search match highlight |

```python
from console_ui.widgets_view import FileViewer

v = FileViewer(0, 1, 80, 22, path="app.py", syntax="auto")
v.line_numbers = True
v.show_whitespace = True
v.selection = (120, 148)     # bytes 120 to 147 are highlighted
```

## EditorView caret

`EditorView` (`console_ui.widgets_edit`) paints its own caret; the terminal cursor stays hidden. These class attributes set how it looks. Set them on the instance or in a subclass. The defaults keep the plain block caret.

| Attribute | Default | Effect |
|---|---|---|
| `insert_caret` | `"block"` | `"underline"` shows a small caret in insert mode: the character under it stays, underlined in the caret colour. Overwrite mode (Insert key) always shows the block |
| `trail` | `False` | A fading trail runs along the straight line from the old caret cell to the new one when a move without an edit jumps two rows or more, or eight columns or more on its row. While it runs, `animating` is True and the app repaints |
| `trail_glyphs` | `"█▓▒░·"` | The trail from head to tail. Its length is the trail's length |
| `trail_time` | `0.08` | Seconds the head takes to reach the new caret |

`App.caret_blink` makes either caret blink.

```python
from console_ui.widgets_edit import EditorView

class Editor(EditorView):
    insert_caret = "underline"
    trail = True
```

## Inspector

`console_ui.devtools`, global action `devtools.inspector` on `Ctrl+F12` (`F12` and `Shift+F12` stay the FPS indicator and the uncapped toggle). The panel is drawn last, docked right (44 columns; the whole screen under 100 columns) and is never in `app.widgets`. While it is open it takes keys and mouse first; the quit keys, `F12` / `Shift+F12`, focus reports and resizes still reach the app. `Esc` or `Ctrl+F12` closes it.

| Tab | Shows |
|---|---|
| Tree | `TreeTable` of `app.widgets` through `children()`: kind, name, rect, hidden / disabled / focusable, draw-cache state |
| Focus | the focus path, the focused widget's attributes and `PROPS` |
| Styles | the colour pairs the selected widget's cells use, sampled from the screen buffer, with rgb |
| Events | the last 500 keys, mouse events and messages, with the handler expected to take each |
| Timers | live `TimerHandle`s and animations with their due times |
| Actions | the registry: keys, scope, enabled for the current focus, `Keymap.conflicts()` |

Tabs switch with `1`-`6`, `Tab` / `Shift+Tab` or a click; `p` starts pick mode (the widget under the mouse is outlined, a click selects it in the tree). The event ring records while the panel is open or `App.devtools = True`; closed and off, dispatch pays one attribute test. A test that opens the panel or sets `App.devtools` turns it off again in its tearDown (the message listener is process-wide).
