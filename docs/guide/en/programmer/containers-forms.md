# Containers, pages and forms

A container is a widget that owns other widgets. This page describes the container contract, each container in `console_ui/widgets_layout.py`, the page layer in `console_ui/pages.py`, and the form widgets in `console_ui/forms.py`. `Flex` and `Grid` are containers too; they are described in [Layout](layout.md). The base `Widget` class and the full catalogue are in [Widgets](widgets.md).

## The container contract

A container owns child widgets that are not registered with `App.add`. The app knows only the container. Two hooks make that work:

- `Widget.children()` returns the container's visible children: the active `Tabs` page, an open `Collapsible` body, both panes of a `SplitPane`. A leaf widget returns `()`, which is the base implementation.
- The app builds its focus ring by walking its focus list and putting each container's children in the container's place, recursively. Tab, Shift+Tab and the arrow keys reach the children this way.

A container that is a focus stop in its own right sets the class attribute `focus_self = True` and keeps its place in front of its children. The `Tabs` strip and the `Collapsible` header do this. `SplitPane`, `ScrollView`, `Flex` and `Grid` set `focus_self = False` and leave the ring; only their children are in it.

Everything else stays with the container:

- It draws its children. They are not in `app.widgets`.
- It routes mouse events to the child under the pointer, because the app's hit-test finds only the container.

Child coordinates are absolute, as for every other widget. A container does not move its children to a new origin. Build the children of a `Tabs` page or a `Collapsible` body inside the container's content rect. `SplitPane` is the exception: it assigns `x`, `y`, `w` and `h` to its two children on every layout pass. `ScrollView` is the other exception: its children use content coordinates.

`children()` returns only what is visible now. A closed `Collapsible` and an inactive `Tabs` page return nothing, which keeps their controls out of the focus ring.

### Moving a container

`widgets.place(wd, x, y, w, h)` gives a widget a new rect. When the widget's class defines `placed(dx, dy)`, `place` calls it with how far the origin moved, and the container takes its children along. Every container that positions a child goes through `place`. Use it, not plain assignment, when you move a container yourself.

### Hosts without a flattened ring

A container also keeps its own focus index over its children (`focus_i`, `focus_child()`, `cycle_focus()`) and forwards keys to that child. That path is used only when the host app does not flatten containers into its ring, such as a stand-in app in a test. With the real `App` the children hold focus themselves, and no key is routed twice.

## Tabs

```python
Tabs(x, y, w, h, pages=None, sel=0, position="top", on_change=None)
```

A boxed container with one page of widgets per tab. `pages` is a list of `(title, [widgets])` pairs. Only the active page is drawn, hit-tested and focusable, so a control on a hidden page is never reached with Tab.

```python
from console_ui.widgets import Button, Label
from console_ui.widgets_layout import Tabs

tabs = Tabs(2, 2, 40, 8, pages=[
    ("Files",  [Label(4, 4, "first page"), Button(4, 6, "&Open")]),
    ("Search", [Label(4, 4, "second page")]),
])
app.add(tabs)
```

The strip is the focus stop, ahead of the page's widgets. While the strip has focus, Left and Right choose the previous and next page, and the choice wraps from the last page to the first. Ctrl+PgUp and Ctrl+PgDn do the same where the terminal passes them through. A click on a tab selects it. Tab from the strip moves into the page.

While a control on the page has focus, Left and Right go to that control. A control that does not use the key leaves it to the app, which moves the focus; the page does not change.

| Member | Meaning |
|---|---|
| `sel` | Index of the active page |
| `select(i, app=None)` | Switch to page `i` (wrapped). Calls `on_change(i, app)` and returns True only when the page changed |
| `active()` | `(title, [widgets])` of the active page, or None |
| `content_rect()` | `(x, y, w, h)` inside the box, where the page widgets belong |
| `position` | `"top"` (the default) or `"bottom"`: the frame line the strip is drawn on. `"border"` is accepted as another name for `"top"`. The strip costs no content row |

A `Flex` or `Grid` with `fill=True` on a page is sized to the content rect, so a page can be one layout that follows the size of the tabs. Every other page widget stays where it was built.

## Segmented

```python
Segmented(x, y, options=None, sel=0, on_change=None, disabled=False)
```

A one-row exclusive choice, the compact form of `RadioGroup`: `[ Single │ Multi │ SHC ]`. Left and Right select the previous and next segment, Home and End the first and last, and a click or the wheel selects too. `on_change(index, app)` runs only on a real change. The width is computed from the options (`Segmented.width_for(options)`), and the widget never draws a frame.

`Segmented` is not a container. It is listed here because it lives in `widgets_layout`.

## Collapsible

```python
Collapsible(x, y, w, title="", children=None, open=False, on_toggle=None)
```

A one-row header with a foldable body of child widgets. The header shows `▸ Title` when closed and `▾ Title` when open. Enter or Space toggles the section, and so does a click on the header. Right opens a closed section and Left closes an open one.

Build the body widgets one row below the header, in absolute coordinates. The section maintains `h` itself: 1 while closed, and the header plus everything the body covers while open. The constructor argument is `children`; the widgets are stored as `.body`, because `children` is the container hook's name.

`set_open(flag, app=None)` and `toggle(app=None)` change the state from code. Both return True when the state changed, and only then call `on_toggle(open, app)`.

A `Flex` or `Grid` with `fill=True` in the body sits right under the header, at the section's width.

## SplitPane

```python
SplitPane(x, y, w, h, orientation="h", ratio=0.5, first=None, second=None, min_size=None)
```

Two children on either side of a divider. `orientation="h"` puts them side by side, with a divider column; `"v"` stacks them, with a divider row. `ratio` (0 to 1) is the divider's position along that axis. It is clamped so that neither side drops below `min_size` cells: an int applies to both sides, a `(first, second)` pair gives one value each, and None means 1.

`SplitPane` assigns the rects of both children on every layout pass. When both children have `frame="box"`, they overlap by one cell and share one border line, with tee glyphs at its ends. Otherwise the panes have a one-cell gap and a plain divider line.

The pane is not a focus stop; the focus ring shows only its two children. Drag the divider with the mouse to resize. `set_ratio(ratio)` sets the position from code and returns the stored ratio, snapped to the divider cell that survived the `min_size` clamp.

## ScrollView

```python
ScrollView(x, y, w, h, children=None, scroll_y=0)
```

A boxed viewport that scrolls vertically over a taller set of children. Unlike the other containers, the children use content coordinates: `(0, 0)` is the first cell inside the frame, whatever `scroll_y` is, and a child may sit far below the visible rows. The content is `w - 2` columns wide and `content_height()` rows tall, which is the bottom edge of the lowest child.

On every draw the children paint into a scratch `Screen`, and the `h - 2` rows from `scroll_y` are copied into the viewport. A scrollbar sits on the right frame column.

The wheel scrolls three rows. The scrollbar pages on a click and follows a thumb drag. `scroll_to(child)` moves the view the least amount that shows the child, and the view follows the app's focus when Tab moves it to a child outside the window. Mouse events reach the child under the pointer with `scroll_y` applied. PgUp and PgDn scroll a page when the view receives keys itself; with the real `App` the view is not a focus stop, so keys go to its focused child. The constructor argument is `children`; the widgets are stored as `.body`.

## Rule

```python
Rule(x, y, w, title=None, orientation="h", align="left")
```

A standalone divider. It is not focusable and draws no frame. `orientation="h"` draws one row, a plain line or a captioned one when `title` is given; `align` places the caption (`"left"`, `"center"` or `"right"`). `orientation="v"` draws one column of `│` and ignores `title`; put a `Label` beside it instead.

`w` is the length in both orientations. A horizontal rule is `w` columns on one row. A vertical rule is one column over `w` rows, so its `self.w` is 1 and its `self.h` is the length.

## Pages

The App has one flat widget list. `console_ui.pages` adds a navigation stack on top of it.

```python
from console_ui import App
from console_ui.pages import Page, PageManager
from console_ui.widgets import Label, Button

class Home(Page):
    title = "Home"
    def build(self, app):
        return [Label(2, 2, "Hello"),
                Button(2, 4, "&Next", on_activate=lambda a: pm.goto(Second()))]

app = App()
pm = PageManager(app)
pm.goto(Home())
app.run()
```

`Second` is another `Page` subclass, defined the same way.

### Page

Subclass `Page` and override the methods you need.

| Member | Meaning |
|---|---|
| `title` | Page title, a class attribute |
| `help` | Page-level F1 help: None, a string (`"@key"` allowed), a list of strings, or `callable(widget, app)`. Used after the focused widget's own help and tooltip, before `App.help` |
| `build(self, app)` | Return the list of widgets for the page. Called on every mount (`goto`, `refresh`, `back`), so build from a model or state object, not from cached widgets. That is what makes conditional fields possible |
| `on_enter(self, app)` | Called after the page's widgets are mounted |
| `on_leave(self, app)` | Return True to allow navigation away, False to veto it, for example for unsaved edits. The default allows |
| `validate(self, app)` | Return a list of error strings; empty means valid. `PageManager` does not call it. A wizard flow calls it before it moves on |

`Page.from_spec(source, actions=None, title=None)` returns a `SpecPage`: a page whose widgets come from a page spec dict or a `.json` file, with `"action:<name>"` properties resolved through `actions`. To add `on_enter` or `validate` to a spec page, subclass `SpecPage`. The spec format is in [Page specs](specs.md).

### PageManager

`PageManager(app)` owns the current page and rebuilds the app's widget list on every navigation.

| Member | Meaning |
|---|---|
| `goto(page, remember=True)` | Navigate to `page`. Honours the current page's `on_leave` veto. With `remember`, the current page goes on the history stack. Returns True when navigation happened |
| `back()` | Pop the history stack and mount the previous page. Returns True when there was a page to go back to |
| `refresh()` | Rebuild the current page in place, for example after a toggle changed which fields should appear. No history change and no `on_leave` |
| `current` | The mounted page |

Mounting a page clears `app.widgets`, `app.focus_list` and the name index, sets `app.focus_idx` to 0, calls `build(app)`, adds every widget with `app.add`, then calls `on_enter(app)`.

A language change calls `refresh()` on the mounted page, so `"@key"` text re-resolves. Because refresh rebuilds the widgets, values typed into fields that the page does not keep in its own model are lost on a language switch.

## Forms

`console_ui.forms` holds widgets for settings forms and activity logs. They are ordinary `Widget` subclasses built from `TextInput`, `Checkbox`, `Select` and the `Screen` drawing calls.

```python
from console_ui.forms import FieldRow, HelpPane, LogPanel

rows = [
    FieldRow(2, 2, "host", "Host name", {"kind": "text", "placeholder": "server01"}),
    FieldRow(2, 3, "port", "Port", {"kind": "int"}, value="8089"),
    FieldRow(2, 4, "tls", "Use TLS", {"kind": "bool"}, value="true"),
    FieldRow(2, 5, "mode", "Mode", {"kind": "enum", "choices": ("single", "cluster")}),
]
for r in rows:
    app.add(r)
app.add(HelpPane(2, 7, 58, 5, lambda w: ["Help for", type(w).__name__]))
log = LogPanel(2, 13, 58, 8)
app.add(log)
```

### FieldRow

```python
FieldRow(x, y, field_id, label, spec, value="", label_w=26, control_w=32)
```

A one-row labelled input: the label on the left, a control on the right. `spec` is a dict:

| Key | Meaning |
|---|---|
| `kind` | `"text"`, `"secret"`, `"int"`, `"path"`, `"bool"` or `"enum"`. The default is `"text"` |
| `choices` | Tuple of options, for `"enum"` only |
| `placeholder` | Placeholder text, for the text-like kinds |

| Kind | Control |
|---|---|
| `"text"`, `"int"`, `"path"` | `TextInput`. The row does not check that the text is a number or a path |
| `"secret"` | `TextInput` with `masked=True` |
| `"bool"` | `Checkbox`. `"1"`, `"true"`, `"yes"` and `"on"` start it ticked |
| `"enum"` | `Select` over `choices` |

The `.value` property reads back a string for every kind: the text, `"true"` or `"false"` for a checkbox, or the chosen option. Assigning `.value` sets the control. `field_id` is the key the row reads and writes in the page's data. The control is in `.control`.

The row is one row tall whether it is valid or not. `set_error(msg)` draws a `✗` marker in the control's right-edge cell, shows the message in the status bar while the row has focus, and stores it as the row's tooltip. `set_error("")` or `clear_error()` removes the error and restores the previous tooltip.

### HelpPane

```python
HelpPane(x, y, w, h, provider, title=None)
```

A boxed pane that shows help for the focused widget. It is not focusable. On every draw it calls `app.focused()` and `provider(focused_widget)`, which returns a list of lines; the lines are word-wrapped to the pane. There is no focus event: the pane follows focus because it redraws every frame. Add the `HelpPane` after the form rows so it sees the settled focus. A provider that raises shows nothing rather than breaking the paint. `title=None` uses the translated `help.title` text.

### StatusLog

```python
StatusLog(x, y, w, h, title="Activity", focusable=False)
```

A scrolling, colour-coded activity log. `append(role, text)` adds lines and scrolls to the tail; text with newlines becomes several lines. `clear()` empties the log. The roles are `info`, `ok`, `success`, `warn`, `warning`, `error` and `danger`. A theme colours the lines of each level with the parts `log.info`, `log.success`, `log.warning` and `log.danger`: `fg` is the text, `bg` the whole row. A line with another role is painted as the part `log`. Long lines wrap, and scrolling counts wrapped rows. When `focusable=True`, Up, Down, Home and End scroll the log.

### LogPanel

```python
LogPanel(x, y, w, h, title="Log", max_lines=1000, focusable=True)
```

A `StatusLog` for live logs. `max_lines` bounds the stored messages; the oldest are dropped in batches. The view follows the tail only while it is at the tail: scrolling up with Up or Home freezes it, and End, or scrolling back to the bottom, resumes following.

`panel.handler(app=None, level=logging.NOTSET, fmt=None)` returns a `PanelHandler`:

```python
import logging

logging.getLogger().addHandler(log.handler(app))
```

`LogPanel.role_for(levelno)` maps a `logging` level to a role: `CRITICAL` to `danger`, `ERROR` to `error`, `WARNING` to `warn`, anything lower to `info`.

### PanelHandler

```python
PanelHandler(panel, app=None, level=logging.NOTSET, fmt=None)
```

A `logging.Handler` that appends formatted records to a `LogPanel`. With an `app`, each record goes through `app.post(panel.append, role, text)`, so any thread may log into the panel. Without an `app` the record is appended directly, which is safe on the loop thread only. The default format is `%(asctime)s %(levelname)-7s %(name)s: %(message)s` with the time as `%H:%M:%S`.
