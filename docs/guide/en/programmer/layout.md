# Layout

Every widget has absolute `x, y, w, h`. The two layout containers in `console_ui.widgets_layout`, `Flex` and `Grid`, assign those values for their children, at construction and again whenever something they read has changed (see [When a layout runs](#when-a-layout-runs)). A page built from them follows the terminal size with no `on_resize` code. Children are built with any coordinates; their size at that moment is their natural size.

## Example

```python
from console_ui import App
from console_ui.widgets import Label, TextInput, Button, ListBox, Panel
from console_ui.widgets_layout import Flex, Grid

app = App()
items = ["alpha", "beta", "gamma"]

bar  = Flex(children=[Label(0, 0, "Search"), TextInput(0, 0), Button(0, 0, "&Go")], gap=1)
main = Flex(children=[ListBox(0, 0, items, w=22, h=3), Panel(0, 0, 4, 4, "Detail")],
            sizes=["auto", "1fr"], join=True)
app.add(Flex(orientation="v", children=[bar, main], sizes=[1, "1fr"], fill=True))
```

On an 80 by 24 screen this gives:

- The outer column takes the page rect, `(0, 1, 80, 22)`: the screen minus the menu row and the status row.
- `bar` takes row 1. `Label` "Search" sits at column 0, the `TextInput` fills the space the `Label` and `Button` leave, and the `Button` sits at the right end. The gap between them is 1 cell.
- `main` takes rows 2 to 22. The `ListBox` keeps its natural width of 22 (`"auto"`), and the `Panel` takes the rest (`"1fr"`). With `join=True` the two boxes share one border column, so the `Panel` starts at column 21.

## Sizes

One token per track, the same in `Flex.sizes`, `Grid.rows` and `Grid.columns`:

| Token | Meaning |
|---|---|
| `12` | That many cells |
| `"auto"` | The natural size. Flex: the child's. Grid: the largest among the children that sit alone in that track |
| `"2fr"` | A weighted share of what the other tracks leave |
| `None` or no entry | `"1fr"` when the child may be resized along that axis, `"auto"` when it may not |

## What may be resized

Each widget class declares `Widget.stretch`:

| Value | Meaning | Examples |
|---|---|---|
| `"both"` | Width and height | `ListBox`, `Panel`, tables, text views, containers |
| `"w"` | Width only | One-row inputs such as `TextInput`, gauges |
| `"h"` | Height only | |
| `"none"` | Never resized, only moved. This is the `Widget` default | `Label`, `Button`, `Checkbox` and the other content-sized widgets |

`Widget.min_wh` is the smallest `(w, h)` a layout may give a widget. The `Widget` default is `(1, 1)`; `TextInput` declares `(2, 1)`, `ListBox` and `Panel` `(3, 3)`. Below that size the child is left out: not drawn, not clickable, not in the focus ring, until there is room again. `fr` tracks hold out for their minimum as long as they can, so on a shrinking screen the first children survive.

## Flex

```python
Flex(x=0, y=0, w=0, h=0, orientation="h", children=None,
     sizes=None, gap=0, pad=0, align="stretch", justify="start",
     fill=False, join=False, title=None, frame="none", mins=None,
     wrap=False)
```

| Argument | Meaning |
|---|---|
| `orientation` | `"h"` lays children out in a row, `"v"` in a column |
| `children` | Child widgets, in layout order |
| `sizes` | One track token per child along the main axis |
| `gap` | Cells between neighbours |
| `pad` | Space inside the edge: an int, `(vertical, horizontal)`, or all four sides clockwise from the top |
| `align` | Placement across the main axis: `"stretch"` fills where the child allows it; `"start"`, `"center"` and `"end"` keep the natural size |
| `justify` | Placement along the main axis when no track grows: `"start"`, `"center"`, `"end"` or `"between"` |
| `fill` | Take the current page rect, see [Fill](#fill) |
| `join` | Boxed neighbours share border lines, see [Join](#join) |
| `frame`, `title` | `frame="box"` or `"rule"` with `title` draws chrome around the children. The default `"none"` paints nothing of its own |
| `mins` | The least an `fr` track may get: one int, or a list with one entry per child |
| `wrap` | Children that do not fit continue on a new line, see [Wrap](#wrap) |

`add(widget, size=None)` appends a child with its track size, `remove(widget)` takes one out, and `clear()` removes all. Each lays out again.

A `Flex` is not a focus stop. Its children take its place in the focus ring, in order. The default track for a nested layout is `"1fr"`; see [Content size](#content-size) for a nested layout in an `"auto"` track.

## Grid

```python
from console_ui.widgets import Label, TextInput
from console_ui.widgets_layout import Grid

Grid(columns=2, fill=True, pad=(1, 2), gap=(0, 1),
     children=[Label(0, 0, "Name"), TextInput(0, 0),
               Label(0, 0, "Email"), TextInput(0, 0)],
     variants=[(70, 0, {"columns": 4})])
```

The full signature:

```python
Grid(x=0, y=0, w=0, h=0, rows=None, columns=None,
     children=None, cells=None, gap=0, pad=0, align="stretch",
     fill=False, join=False, title=None, frame="none",
     min_row=0, min_col=0, variants=None)
```

| Argument | Meaning |
|---|---|
| `rows`, `columns` | A count, or a list of track tokens. No `columns` at all is one column. Rows grow as the children need them |
| `cells` | One entry per child: `[row, col]`, `[row, col, rowspan, colspan]`, `None` for the next free cell reading row by row, or `False` to leave the child out. A cell must lie inside the declared columns |
| `gap` | Space between tracks: an int, or `(row_gap, col_gap)` |
| `pad` | Space inside the edge, as on `Flex` |
| `align` | Placement inside the cell on both axes, as on `Flex` |
| `min_row`, `min_col` | The least an `fr` row or column may get |
| `variants` | A list of `(min_w, min_h, {"rows": ..., "columns": ..., "cells": ...})` |
| `fill`, `join`, `frame`, `title` | As on `Flex` |

On every layout, the variant with the largest minimums that the inner size still meets replaces the base `rows`, `columns` and `cells`, only for the keys it gives. With no variant met, the base stands. So the base describes the small screen and each variant says what to do with more room.

In the example, `pad=(1, 2)` puts the first cell 1 row below and 2 columns right of the page rect's corner. On an 80-column screen the inner width is 76, which meets the variant's 70, so the grid has 4 columns: "Name" and its input, then "Email" and its input, all on row 2. On a 60-column screen the base applies: 2 columns, with "Name" on row 2 and "Email" on row 3. The label column is as wide as its longest label, and the input column takes the rest.

`add(widget, row=None, col=None, rowspan=1, colspan=1)` appends a child in a cell, or in the next free cell when neither `row` nor `col` is given. `remove(widget)` and `clear()` work as on `Flex`.

A `Grid` is not a focus stop. Its shown children take its place in the focus ring, row by row as currently placed.

## When a layout runs

`Flex` and `Grid` keep a record of what their last `layout()` read: the layout epoch, the language, their own rectangle, their child list and their tracks. `draw()` and `placed()` skip the layout while the record still holds, so a frame in which nothing changed runs no layout, nested containers included.

The layout epoch (`widgets.layout_epoch()`) moves when:

- a widget's rectangle, `hidden`, `frame`, `stretch` or `min_wh` is assigned a different value;
- any attribute is assigned a different value on a widget whose class defines `natural()`, `height_for()` or `placed()`, or computes `stretch` or `min_wh` (a class lists the attributes that do not change its size in `_layout_ignore`);
- the terminal is resized, the theme changes, a theme is previewed, or the language changes;
- `Widget.layout_changed()` is called, or `widgets.layouts_changed()`.

The epoch is read when a layout starts. A layout whose own writes moved it runs again on the next draw, so a layout is skipped only after one that changed nothing.

An attribute *assignment* is noticed. A list or dict changed *in place* is not: a `natural()` that measures `self.rows` after `rows.append(...)`, or a track list edited with `sizes[0] = 12`. Call `widget.layout_changed(app)` after such a change. `Flex.add`, `remove` and `clear` and the `Grid` ones call it themselves.

`Flex.layout_cache = False` and `Grid.layout_cache = False`, on the class or on one layout, lay out on every draw, as before; `layout_changed()` is then never needed. See [Performance](performance.md).

## Fill

`fill=True` makes a top-level layout take `App.page_rect()`, read again at every draw, so a resize reaches it. `page_rect()` returns `(x, y, w, h)`: the screen minus the chrome rows. With the default chrome that is everything but the menu row at the top and the status row at the bottom.

In other places a `fill` layout takes a different rect:

- On a `Tabs` page: the tab's content rect.
- In a `ScrollView`: the viewport's width and the height it needs, so a long form scrolls.
- In a `Collapsible` body: the space under the header, at the section's width.
- Inside another layout: the parent decides.

## Wrap

`Flex(wrap=True)` continues on a new line when the children do not fit, for a toolbar or a row of tags that reflows. Each child starts from its natural size, an `fr` child takes what its own line has left, and each line is as high as its tallest child.

## Content size

The `natural()` method of `Flex` and `Grid` returns the `(w, h)` the children need, and their `height_for(width)` method returns the rows needed at a given width. For a wrapping `Flex`, `natural()` is the single-line size and `height_for(width)` the wrapped one. A nested layout in an `"auto"` track gets its content size.

## Clipping

`Flex`, `Grid` and `SplitPane` draw each child clipped to its own box, so a child cannot paint over a neighbour. In your own container use `Screen.push_clip(x, y, w, h)` and `Screen.pop_clip()`, or the context manager `Screen.clip`. Inside the container's `draw(self, scr, t, app, focused)`:

```python
from console_ui.widgets import paint

for child in self.children():
    with scr.clip(child.x, child.y, child.w, child.h):
        paint(child, scr, t, app, app.focused() is child)
```

`widgets.paint(w, scr, t, app, focused)` draws a widget and then runs its `after_draw` hook. The app and the built-in containers paint through it.

## Join

`join=True` lets boxed neighbours share border lines. They overlap by one cell, and the corners merge into `┬ ┴ ├ ┤ ┼`. Every shown child must draw a box on the edge of its rect (`frame == "box"`); otherwise `join` is ignored and `gap` applies. In a row, the shared column shows the left child's border, so its scrollbar stays visible and clickable. In a column, the shared row shows the lower child's border, so its title stays.

## Other containers

Other containers take part through `widgets.place(widget, x, y, w, h)`. It assigns the rect and calls the widget's `placed(dx, dy)` with how far the origin moved. `Tabs`, `Collapsible` and `FieldRow` use it to carry the widgets they own, and `SplitPane` lays out again. `place` does not look at `stretch`; deciding the size is the caller's job.

`python run_demo.py --page layout` shows all of this on one page. [Containers, pages and forms](containers-forms.md) describes `Tabs`, `SplitPane`, `Collapsible` and `ScrollView`.
