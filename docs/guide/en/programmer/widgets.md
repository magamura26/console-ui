# Widgets

Every control in console_ui is a subclass of `Widget` in `console_ui/widgets.py`. This page describes the base class, the methods a widget overrides, how to write your own widget, the draw cache, and the catalogue of every public class in the widget modules. Containers, pages and form rows are described in more detail in [Containers, pages and forms](containers-forms.md). How the person using the application operates each control is in [Controls](../user/controls.md).

## The Widget base class

```python
Widget(x, y, w=1, h=1, focusable=True, disabled=False,
       name=None, tooltip=None, frame="box", hidden=False)
```

| Argument | Meaning |
|---|---|
| `x`, `y` | Column and row of the top-left cell. Coordinates are absolute screen cells, for every widget, including the children of a container |
| `w`, `h` | Width and height in cells |
| `focusable` | The widget takes part in the Tab and arrow focus ring |
| `disabled` | The widget is drawn greyed out and refuses activation |
| `name` | Stable lookup key. `App.add` registers it and `App.find(name)` returns the widget |
| `tooltip` | Hover text: a string, a list of strings, or `callable(widget, app)` |
| `frame` | Chrome drawn around a framed widget: `"box"`, `"rule"` or `"none"`. `w` and `h` are the whole footprint in every mode; `"rule"` and `"none"` give the freed rows and columns to the content |
| `hidden` | The widget is not drawn, not hit by the mouse, and not in the focus ring |

`help` is not a constructor argument. Set it as an attribute: a string (`"@key"` is allowed), a list of lines, or `callable(widget, app)`. F1 shows it.

Most subclasses take only some of these arguments and set the rest themselves. A `Label` is not focusable; a `Rule` sets `frame="none"`. The catalogue below gives each constructor exactly as the source defines it.

### Class attributes

| Attribute | Default | Meaning |
|---|---|---|
| `kind` | `"widget"` | Short type name. `register` files the class under it, and page specs name widgets by it |
| `hint` | `""` | i18n key of the status-bar hint for the class. A subclass inherits its parent's hint |
| `cache_draw` | `False` | The app may reuse the cells from the last draw. See [Draw cache](#draw-cache) |
| `stretch` | `"none"` | Which axes a layout container may resize: `"both"`, `"w"`, `"h"` or `"none"`. See [Layout](layout.md) |
| `min_wh` | `(1, 1)` | The smallest `(w, h)` a layout container may give the widget |
| `key_capture` | `None` | Hook `key_capture(widget, key, app)`. It sees a key before `on_key`. Return the key, or another one, to let it through; return `None` to swallow it |
| `after_draw` | `None` | Hook `after_draw(widget, scr, app, focused)`. It runs right after `draw()` wherever the widget is painted. A widget with this hook is never replayed from the draw cache |

`key_capture` sees only keys that were pressed. It does not see the Enter that a double-click or an Alt accelerator sends, a paste, or keys that a container or a `FieldRow` forwards itself.

## Methods a widget overrides

| Method | Called when | Return |
|---|---|---|
| `draw(self, scr, t, app, focused)` | Every frame the widget is drawn. `scr` is the `Screen`, `t` is the current palette (`app.palette`), `focused` is True when the widget has focus | Nothing |
| `on_key(self, key, app)` | A key arrives while the widget has focus. `key` is a key name such as `"ENTER"`, `"RIGHT"` or `"CTRL_R"`, or a typed character | True when the widget used the key |
| `on_click(self, app, lx, ly, btn=0)` | A mouse button is pressed on the widget. `lx`, `ly` are widget-local. `btn` is 0 left, 1 middle, 2 right | Nothing |
| `on_drag(self, app, lx, ly)` | The pointer moves with the left button held, while the widget holds the drag capture | Nothing |
| `on_release(self, app, lx, ly)` | The left button is released over the widget, or while the widget holds the capture | Nothing |
| `on_wheel(self, d, app)` | The wheel turns over the widget. `d` is -1 up, +1 down | True when handled |
| `on_paste(self, text, app)` | A bracketed paste arrives while the widget has focus | True when consumed |
| `context_menu(self, app, lx, ly)` | A right-click. Return a list of items, or None for no menu. An item is a dict with `label` and `action`, a `(label, callable)` pair, or a plain string. The picked item's callable is called with `app` | List or None |
| `copy_text(self)` | A copy command. Return the text to put on the clipboard, or `""` | String |
| `children(self)` | The app builds the focus ring. A container returns its visible children; a leaf returns `()` | Tuple |

When `on_key` returns False, the app handles the key itself. An unused Down or Right moves the focus to the next control, and an unused Up or Left moves it to the previous one.

When `on_paste` returns False, the app feeds the pasted text through `on_key` one character at a time: newlines as `ENTER`, tabs as `TAB`, other control characters skipped.

### Mouse routing

| Event | What the app does |
|---|---|
| `MOUSE_DOWN` | The menu bar gets the first look. Then the app hit-tests the widgets in reverse order, moves the focus, takes the drag capture and calls `on_click(app, lx, ly)`, or `on_click(app, lx, ly, btn)` when the method takes a fourth argument |
| `MOUSE_DRAG` | Goes to the widget that holds the capture, never to a new hit-test. Calls `on_drag(app, lx, ly)` |
| `MOUSE_UP` | Goes to the capture holder, releases the capture, and calls `on_release(app, lx, ly)` |
| Wheel | Hit-tests under the pointer and calls `on_wheel(d, app)`. The call carries no coordinates |

A right-click first asks `context_menu`. When it returns items, the menu opens and `on_click` is not called. A double-click calls `on_click` for the first click as usual, then sends `ENTER` to the widget's `on_key`, so a widget that activates on Enter also activates on a double-click.

During a drag, `lx` and `ly` can fall outside the widget's own rect. That is deliberate: a `Slider` tracks the pointer past the end of its trough this way.

`on_drag` does nothing by default. A drag does not repeat `on_click` on every motion report, so a sweep across checkboxes does not toggle them. Widgets with drag behaviour (`Slider`, `ListBox`, `Table`, `TextInput`) override it. The default `on_release` ends a scrollbar thumb drag.

## Build your own widget

Subclass `Widget` and implement `draw`. Override `on_key` and the mouse methods when the widget takes input.

```python
from console_ui.widgets import Widget
from console_ui.screen import BOLD

class Counter(Widget):
    kind = "counter"

    def __init__(self, x, y):
        super().__init__(x, y, w=14, h=1)
        self.n = 0

    def draw(self, scr, t, app, focused):
        br = "accent" if focused else "border"
        scr.text(self.x, self.y, "[ - ]", br, "winBg")
        scr.text_center(self.x + 5, self.y, 4, str(self.n), "inputFg", "inputBg",
                        BOLD if focused else 0)
        scr.text(self.x + 9, self.y, "[ + ]", br, "winBg")

    def on_key(self, key, app):
        if key in ("RIGHT", "+"):
            self.n += 1
            return True
        if key in ("LEFT", "-"):
            self.n -= 1
            return True
        return False
```

Add it with `app.add(Counter(2, 2))`. The app handles focus, repaint and event routing.

The widget is 14 cells wide because the second bracket ends at `x + 13`. Keep `w` and `h` equal to the cells `draw()` paints: the app hit-tests the mouse on that rect, and the draw cache saves only the cells inside it.

Pass theme role names such as `"accent"`, `"border"` and `"winBg"` as colours, not hex values. `Screen.render` resolves the roles against the palette when it writes the frame, so the widget follows a theme change with no code. The roles are listed in `themes.ROLE_KEYS`.

### Register the widget for the designer and specs

```python
from console_ui.widgets import Widget, register

@register
class Counter(Widget):
    kind = "counter"
    ...
```

`register` files the class in `widgets.REGISTRY` under its `kind`. Do this only when the widget is meant to appear in the page designer or to load from a page spec. The properties a spec reads are declared on the class; see [Page specs](specs.md).

## Draw cache

Every frame is composed from the desktop up. A widget with `cache_draw = True` is not drawn again while nothing it paints can have changed: the app writes back the cells it painted last time, and the frame is byte-identical to a full redraw.

The app redraws a cached widget when:

- any attribute value changes (a plain assignment is noticed; assigning an equal value is not a change),
- `widget.invalidate()` is called,
- its focus state or the palette changes,
- a widget drawn earlier in the frame overlaps it.

A change of the page layout, the desktop, the shadows or the widget list drops every cache.

`cache_draw` is on for `Label`, `Button`, `Checkbox`, `Toggle`, `Badge`, `Slider`, `ProgressBar`, `Panel` and `Rule`. `Label` turns it off while a reveal effect runs. `Image` has it on for a still picture drawn with cells. Every other class has it off.

Turn it on for an instance (`table.cache_draw = True`) when its `draw()` depends only on its own attributes, `focused` and the palette. Two rules apply:

- The widget must paint inside `cache_rect()`. The default is its `x, y, w, h`. Override `cache_rect()` when the paint is sized by content, as `Label` and `Checkbox` do. It returns `(x0, y0, x1, y1)` with the end exclusive.
- An in-place change of a list or dict the widget holds (`table.rows[3][0] = "x"`, `items.append(...)`) is not noticed. Call `widget.invalidate()` afterwards, or assign a new list.

`app.widget_cache = False` turns the mechanism off for the whole app. A widget that reads other widgets or the app in `draw()` (`HelpPane`, form rows, containers) must leave `cache_draw` off.

## Catalogue

One row per public class in the widget modules, grouped by module. The constructor is copied from the source. Subclasses inherit the methods of the class they extend.

### console_ui.widgets

| Class | Constructor | Use |
|---|---|---|
| `Widget` | `Widget(x, y, w=1, h=1, focusable=True, disabled=False, name=None, tooltip=None, frame="box", hidden=False)` | Base class for every control |
| `Label` | `Label(x, y, text, role="label", at=0, markup=False, reveal=None, reveal_duration=0.0)` | Text on one row. Not focusable. `markup=True` reads inline colour tags; `reveal` names a text effect |
| `Button` | `Button(x, y, label, variant="default", on_activate=None, disabled=False, style="arrows")` | Push button. `variant` is `"default"`, `"primary"` or `"danger"`; `style` is `"arrows"`, `"brackets"` or `"flat"`. `on_activate(app)` runs on press. `&` in the label marks the Alt letter |
| `Checkbox` | `Checkbox(x, y, label, checked=False, disabled=False)` | A labelled tick box |
| `RadioGroup` | `RadioGroup(x, y, options, sel=0)` | One choice from a list of options, one per row |
| `Toggle` | `Toggle(x, y, on=False)` | On and off switch |
| `Badge` | `Badge(x, y, text, role="info", solid=False)` | Short status word. Not focusable. `solid=True` draws a filled pill |
| `TextInput` | `TextInput(x, y, w=22, value="", placeholder="", masked=False, label=None)` | One-line editable field |
| `Select` | `Select(x, y, options, sel=0, w=22)` | Shows the current choice and opens a popup list |
| `DatePicker` | `DatePicker(x, y, w=14, date=None, out_fmt="%Y-%m-%d", on_change=None)` | Date field that opens a calendar overlay (`app.popup_calendar`) |
| `ListBox` | `ListBox(x, y, items, sel=0, w=26, h=6, on_select=None)` | Scrolling list. `on_select(index, app)` runs when the highlight moves |
| `Slider` | `Slider(x, y, value=50, lo=0, hi=100, w=28, unit="%")` | Value on a track |
| `ProgressBar` | `ProgressBar(x, y, value=40, w=26, role="accent", show_pct=True, label="after", style="block", text=None)` | Horizontal progress bar. Not focusable |
| `Table` | `Table(x, y, cols, rows, w=44, h=8, header="row", footer=None, separators=True)` | Text-mode table. `cols` are column dicts (`title`, `w`, `align`, `role`, `fmt`, `views`) |
| `DataTable` | `DataTable(x, y, cols, rows, w=44, h=8, on_select=None, on_activate=None, header="row", footer=None, separators=True, select="row", on_cell=None)` | `Table` with vertical paging, horizontal column scrolling and selection and activation callbacks |
| `CheckTable` | `CheckTable(x, y, cols, rows, w=44, h=8, on_select=None, on_activate=None, header="row", footer=None, separators=True, key=None, checkable=None, on_change=None)` | `DataTable` with a check mark per row, for multi-select |
| `Panel` | `Panel(x, y, w, h, title, accent="accent")` | Decorative frame with a titled top border and a left accent rail. Not focusable |

### console_ui.widgets_input

| Class | Constructor | Use |
|---|---|---|
| `TextArea` | `TextArea(x, y, w=40, h=8, text="", wrap=True, read_only=False, on_change=None, line_numbers=False)` | Multi-line text editor. `line_numbers=True` adds a gutter; the `highlighter` property takes a `syntax.Highlighter` ([Syntax highlighting](syntax.md)) |
| `MaskedInput` | `MaskedInput(x, y, w=None, mask="999.999.999.999", value="", on_change=None)` | Fixed-format entry such as an IP address, MAC address, serial number or date |
| `SpinBox` | `SpinBox(x, y, w=12, value=0, lo=None, hi=None, step=1, fmt="{}", on_change=None)` | Numeric entry with up and down arrows at the right edge. `NumberInput` is another name for the same class |
| `CheckList` | `CheckList(x, y, items, checked=None, w=None, h=None, on_change=None)` | Multi-select list with a check per item |
| `TimePicker` | `TimePicker(x, y, value=None, seconds=False)` | `hh:mm` or `hh:mm:ss` field edited one segment at a time |
| `PasswordInput` | `PasswordInput(x, y, w=22, value="", on_change=None)` | Masked `TextInput` with a Ctrl+R reveal toggle |
| `ComboBox` | `ComboBox(x, y, w=22, options=(), value="", on_change=None)` | Editable field with an autocomplete dropdown |

### console_ui.widgets_data

| Class | Constructor | Use |
|---|---|---|
| `Tree` | `Tree(x, y, w=30, h=10, roots=None, children=None, label=None, on_select=None, on_activate=None, lazy=True)` | Hierarchical list with expanders. `children` is a `callable(node)` |
| `PropertyGrid` | `PropertyGrid(x, y, w=40, h=8, items=None, on_change=None)` | Two-column key and value editor; the designer's property inspector |
| `Sparkline` | `Sparkline(x, y, w=20, values=None)` | One-row trend line in eighth blocks. Not focusable |
| `Gauge` | `Gauge(x, y, w=24, value=0, lo=0, hi=100, label=None)` | One-row filled line with an inline label. Not focusable |
| `BarChart` | `BarChart(x, y, w=24, h=6, series=None, labels=None)` | Vertical bars with fractional tops. Not focusable |
| `Canvas` | `Canvas(x, y, w=20, h=5)` | Braille dot drawing surface, 2 by 4 dots per cell. Not focusable |
| `LineChart` | `LineChart(x, y, w=30, h=8, series=None, labels=None, y_range=None, axis=True)` | One or more series as lines on braille dots. Not focusable |
| `KeyValue` | `KeyValue(x, y, w=30, pairs=None)` | Read-only aligned `label: value` block. Not focusable |
| `HexView` | `HexView(x, y, w=78, h=8, data=b"")` | Read-only hex dump: offset, hex bytes, text |

### console_ui.widgets_layout

| Class | Constructor | Use |
|---|---|---|
| `Tabs` | `Tabs(x, y, w, h, pages=None, sel=0, position="top", on_change=None)` | Boxed container with one page of widgets per tab |
| `Segmented` | `Segmented(x, y, options=None, sel=0, on_change=None, disabled=False)` | One-row exclusive choice, the compact form of `RadioGroup` |
| `Collapsible` | `Collapsible(x, y, w, title="", children=None, open=False, on_toggle=None)` | Header with a foldable body of child widgets |
| `SplitPane` | `SplitPane(x, y, w, h, orientation="h", ratio=0.5, first=None, second=None, min_size=None)` | Two children on either side of a draggable divider |
| `Rule` | `Rule(x, y, w, title=None, orientation="h", align="left")` | Horizontal (optionally titled) or vertical divider. Not focusable |
| `ScrollView` | `ScrollView(x, y, w, h, children=None, scroll_y=0)` | Scrolling viewport over children in content coordinates |
| `Flex` | `Flex(x=0, y=0, w=0, h=0, orientation="h", children=None, sizes=None, gap=0, pad=0, align="stretch", justify="start", fill=False, join=False, title=None, frame="none", mins=None, wrap=False)` | Children in a row or a column, sized by tracks. See [Layout](layout.md) |
| `Grid` | `Grid(x=0, y=0, w=0, h=0, rows=None, columns=None, children=None, cells=None, gap=0, pad=0, align="stretch", fill=False, join=False, title=None, frame="none", min_row=0, min_col=0, variants=None)` | Children in the cells of a grid, with spans and size-dependent variants. See [Layout](layout.md) |

### console_ui.widgets_ext

| Class | Constructor | Use |
|---|---|---|
| `TextView` | `TextView(x, y, w, h, lines=None, title=None, wrap=True, highlight=None, markup="none", reveal=None, reveal_duration=0.0, highlighter=None, line_numbers=False)` | Scrollable, optionally word-wrapped text pager. `highlight` is a list of substrings or a compiled regex. `highlighter` (a `syntax.Highlighter` or a language name) colours plain text; `line_numbers=True` adds a gutter |
| `MarkdownView` | `MarkdownView(x, y, w, h, text="", title=None, highlight=None, on_link=None, reveal=None, reveal_duration=0.0, code_highlight=True)` | Scrolling view of Markdown text. Fenced code of a known language is coloured unless `code_highlight=False` |
| `Spinner` | `Spinner(x, y, label="", role="accent")` | Busy indicator. Not focusable. Draws only while `.active` is True; call `.tick()` to advance it, for example from `App.on_tick` |
| `HighlightListBox` | `HighlightListBox(x, y, items, sel=0, w=26, h=6, on_select=None, on_activate=None, highlight=None, render=None)` | `ListBox` with Enter to activate, substring highlighting and an optional `render(item)` that returns `(text, role)` segments |
| `SearchInput` | `SearchInput(x, y, w=22, value="", placeholder="", on_change=None, on_submit=None)` | `TextInput` that calls `on_change(value, app)` after each change and `on_submit(value, app)` on Enter |

### console_ui.widgets_image

| Class | Constructor | Use |
|---|---|---|
| `Image` | `Image(x, y, w=20, h=10, source=None, fit="contain", align="center", bg="winBg", title=None, frame="none", mode="half", animate=True, protocol="cells")` | A PNG, GIF, BMP, PGM or PPM picture scaled to the widget. Not focusable |

### console_ui.forms

| Class | Constructor | Use |
|---|---|---|
| `FieldRow` | `FieldRow(x, y, field_id, label, spec, value="", label_w=26, control_w=32)` | One-row labelled input built from a spec. See [Forms](containers-forms.md#forms) |
| `HelpPane` | `HelpPane(x, y, w, h, provider, title=None)` | Boxed pane that shows help for the focused widget. Not focusable |
| `StatusLog` | `StatusLog(x, y, w, h, title="Activity", focusable=False)` | Scrolling, colour-coded activity log |
| `LogPanel` | `LogPanel(x, y, w, h, title="Log", max_lines=1000, focusable=True)` | Bounded `StatusLog` for live logs, fed by a `logging.Handler` |
| `PanelHandler` | `PanelHandler(panel, app=None, level=logging.NOTSET, fmt=None)` | `logging.Handler` that appends records to a `LogPanel`. Not a widget |

### console_ui.pages

| Class | Constructor | Use |
|---|---|---|
| `Page` | `Page()` | One screen of widgets. Subclass it and override `build(app)`. Not a widget |
| `SpecPage` | `SpecPage(source, actions=None, title=None)` | A `Page` whose widgets come from a page spec. Not a widget |
| `PageManager` | `PageManager(app)` | Navigation stack that swaps the app's widget list. Not a widget |

The keys each control uses are listed in [Controls](../user/controls.md) and [Keyboard](../user/keys.md).
