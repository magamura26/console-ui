# Page specs

A page spec is one screen stored as JSON: its widgets and a few page-level hints. It is plain data, with no code and no eval, so a page can be saved, diffed, edited by hand or built with the page designer, and loaded back into live widgets. This page describes the document format, the widget protocol behind it, and how a widget of your own takes part. The full reference is the file docs/spec-format.md in the repository.

## Two layers

| Layer | Where | What it does |
|---|---|---|
| Widget protocol | `console_ui/widgets.py` | `PROPS`, `Widget.to_spec()`, `Widget.from_spec()`, `REGISTRY`, `register`, `ACTIONS`, `register_action` |
| Page document | `console_ui/spec.py` | `dump_page()`, `read_page()`, `load_page()`, `load_widget()`, `discover()`, `SpecError` |

```python
import json
from console_ui import spec
from console_ui.widgets import Label, Button, register_action

def save(app):
    ...

widgets = [Label(2, 2, "Hello"),
           Button(2, 4, "&Save", on_activate=register_action("save", save))]
doc = spec.dump_page(widgets, title="Home", size=(100, 34))
with open("home.json", "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=2)

ws = spec.load_page("home.json", actions={"save": save})
app.add_all(*ws)
```

`spec.py` uses only the standard library. The runtime does not import it: `import console_ui` leaves it unloaded, and `pages.py` imports it only inside the methods of `SpecPage`.

## The page document

```json
{
  "title": "Cluster",
  "size": [100, 34],
  "chrome": {"theme": "syard"},
  "menubar": [{"title": "&Theme", "builtin": "theme_menu"}],
  "widgets": [{"kind": "panel", "x": 2, "y": 2, "w": 60, "h": 13}]
}
```

| Key | Type | Meaning |
|---|---|---|
| `title` | string | Page or window caption |
| `size` | `[cols, rows]` | The smallest terminal this screen wants. A hint; nothing enforces it |
| `chrome` | object | Desktop flags such as `theme`, `zebra`, `shadows`, `dotted`. The loader does not apply them; the application reads what it understands |
| `menubar` | array | Menu data the application interprets. See [Menus](#menus) |
| `widgets` | array | The top-level widget specs, in draw and `App.add` order |

### Writing: dump_page

```python
spec.dump_page(widgets, title=None, size=None, menubar=None, chrome=None)
```

- Each widget is written with its `to_spec()`.
- A page-level key is written only when its argument is not `None`, in the order `title`, `size`, `chrome`, `menubar`, `widgets`. The smallest document is `{"widgets": []}`.
- `widgets` is always present.
- Tuples become lists, recursively, because JSON has no tuple.
- Pass only top-level widgets, the ones `App.add` received. A container writes its children inside its own spec.
- An item without `to_spec` raises `SpecError`.

### Reading: read_page and load_page

```python
spec.read_page(source)
spec.load_page(source, actions=None)
spec.load_widget(entry, actions=None, where="widget")
```

- `source` is a parsed `dict` or a path to a JSON file (`str`, `pathlib.Path` or any `os.PathLike`), read as UTF-8. `read_page` returns the dict; a dict passes through unchanged.
- `load_page` reads only `widgets`. Every other key, including keys the format does not define, is ignored, so an application can keep its own data in the same file.
- `load_page` returns a plain list of widgets. Nothing is mounted. Hand the list to `App.add_all(*ws)` or return it from `Page.build()`.
- `load_widget` builds one widget from one entry.

## A widget entry

```json
{"kind": "button", "name": "save", "x": 4, "y": 17, "w": 1, "h": 1,
 "hidden": false, "frame": "box", "focusable": true, "disabled": false,
 "tooltip": null, "label": "&Save", "variant": "primary",
 "style": "arrows", "on_activate": "action:form.save"}
```

- `kind` is required. It is the key of the class in `widgets.REGISTRY`.
- `name` is always written, `null` when unset. `App.add` indexes a named widget in `App.by_name`, and `App.find("save")` returns it, so a callback on a data-driven page finds its controls without a closure.
- Every other key is one entry of the class's `PROPS`, including the universal ones every widget has: `x`, `y`, `w`, `h`, `hidden`, `frame`, `focusable`, `disabled`, `tooltip`, `help`.

A hand-written entry may leave out any prop. A constructor parameter with no default that the entry does not give takes the declared `PROPS` default. A key the constructor does not accept is not passed to it; the universal state (`name`, `tooltip`, `help`, `frame`, `hidden`, `focusable`, `disabled`) is assigned after construction. `to_spec()` writes every prop except an unregistered callback and a reveal effect that is off, so a dump is a complete record.

### A kind exists once its module is imported

`register` fills `REGISTRY` at import time. `import console_ui` registers the kinds in `widgets.py` and `forms.py`. The other widget modules must be imported before a page that uses their kinds is loaded:

| Module | Kinds |
|---|---|
| `console_ui.widgets` | `badge`, `button`, `checkbox`, `checktable`, `datatable`, `datepicker`, `input`, `label`, `listbox`, `panel`, `progress`, `radio`, `select`, `slider`, `table`, `toggle` |
| `console_ui.forms` | `field`, `help`, `logpanel`, `statuslog` |
| `console_ui.widgets_input` | `checklist`, `combobox`, `maskedinput`, `passwordinput`, `spinbox`, `textarea`, `timepicker` |
| `console_ui.widgets_data` | `barchart`, `canvas`, `gauge`, `hexview`, `keyvalue`, `linechart`, `propgrid`, `sparkline`, `tree` |
| `console_ui.widgets_layout` | `collapsible`, `flex`, `grid`, `rule`, `scrollview`, `segmented`, `splitpane`, `tabs` |
| `console_ui.widgets_ext` | `hlistbox`, `markdown`, `searchinput`, `spinner`, `textview` |
| `console_ui.widgets_image` | `image` |

## PROPS: the declaration protocol

A widget class declares its properties as a tuple of 4-tuples:

```python
PROPS = (
    ("name", "type", default, "one-line doc"),
    ...
)
```

`name` is the attribute and keyword name, `default` the value used when nothing is given, and `type` one word from the fixed vocabulary below. The base `Widget.PROPS` declares the universal props. A subclass appends its own:

```python
class Button(Widget):
    kind = "button"
    PROPS = Widget.PROPS + (
        ("label", "str", "", "Caption; '&' marks the ALT accelerator letter."),
        ("variant", "enum:default|primary|danger", "default", "Colour treatment."),
        ("on_activate", "callable", None, "on_activate(app) on Enter/Space/click."),
        ("style", "enum:arrows|brackets|flat", "arrows", "Decoration around the label."),
    )
```

A class's `PROPS` covers every parameter of its `__init__`. A parameter the base already declares (`x`, `y`, `w`, `h`, `disabled`, `focusable`) is not declared again, so the declared default of a geometry prop is the base default.

| Type | JSON value |
|---|---|
| `"int"` | number |
| `"str"` | string or `null` |
| `"bool"` | `true` or `false` |
| `"enum:a\|b"` | string, one of the listed literals |
| `"list[str]"` | array |
| `"dict"` | object |
| `"role"` | string: a theme role name from `themes.ROLE_KEYS`, or a literal `#rrggbb` |
| `"callable"` | `"action:<name>"` string. See [Actions](#actions) |
| `"widgets"` | nested widget specs. See [Nested widgets](#nested-widgets) |

The loader checks the type of `int` and `bool` props before it builds anything. A `bool` prop takes only `true` or `false`. An `int` prop takes an integer; it takes any number when its declared default is a float (`SplitPane.ratio`), and also `null` when its declared default is `None`. A wrong type raises `SpecError` naming the entry, the kind and the prop, for example `widgets[0] (counter): prop 'x' must be an int, got '1'`.

Two more class attributes belong to the protocol:

| Attribute | Meaning |
|---|---|
| `PROP_ATTRS` | Maps a prop name to the attribute that holds it, for a constructor that stores a parameter under another name. `Label` stores `text` in `self.text_`, so `PROP_ATTRS = {"text": "text_"}` |
| `SPEC_STATE` | The universal state `from_spec` assigns after construction: `name`, `tooltip`, `help`, `frame`, `hidden`, `focusable`, `disabled` |

`Widget.to_spec()` reads each prop off the instance and returns `{"kind": ..., "name": ..., **props}`. `Widget.from_spec(d, actions=None)` looks up `d["kind"]` in `REGISTRY`, so `Widget.from_spec(d)` builds whatever class the entry names. A class overrides `_spec_value` and `_from_spec_value` to encode a prop the generic rules do not cover, as `Tabs` does for its pages.

## Actions

Callbacks are bound by name, never by code in the file.

- `register_action(name, fn)` puts `fn` in `widgets.ACTIONS` and returns `fn`, so `on_activate=register_action("save", save)` registers and passes it in one step.
- `to_spec()` writes a callable that is in `ACTIONS` as `"action:<name>"`. A callable that is not registered, such as a lambda, is left out of the entry.
- `load_page(doc, actions={"save": save})` resolves `"action:save"` to that callable. An unknown name resolves to `None` and does not raise: the page renders with a dead button.

`ACTIONS` is what dumping consults. The `actions` mapping is what loading consults. The two are independent.

## Nested widgets

A prop of type `"widgets"` carries child specs, in one of three shapes.

A single child, one object or `null` (`SplitPane.first` and `second`):

```json
{"kind": "splitpane", "x": 0, "y": 0, "w": 40, "h": 12, "orientation": "h",
 "ratio": 0.5,
 "first":  {"kind": "label", "x": 2, "y": 2, "text": "left"},
 "second": {"kind": "listbox", "x": 22, "y": 2, "items": ["a", "b"]}}
```

`SplitPane.min_size` is declared `"int"`, so in a spec it is a number or `null`. The loader rejects a list such as `[8, 8]`.

A list of children (`Collapsible.children`). The JSON key is the prop name, `children`, although the instance keeps them in `.body`:

```json
{"kind": "collapsible", "x": 0, "y": 0, "w": 30, "title": "Advanced",
 "open": true,
 "children": [{"kind": "checkbox", "x": 2, "y": 2, "label": "&Verbose"}]}
```

Tabs pages. `Tabs.pages` is `[(title, [widgets]), ...]` in Python and an array of `{"title": ..., "widgets": [...]}` objects in JSON:

```json
{"kind": "tabs", "x": 0, "y": 0, "w": 40, "h": 12, "sel": 0, "position": "top",
 "pages": [
   {"title": "General", "widgets": [{"kind": "label", "x": 2, "y": 2, "text": "hi"}]},
   {"title": "Advanced", "widgets": []}
 ]}
```

Child coordinates are absolute, like every widget's. A container does not translate its children.

`Flex` and `Grid` are the exception: they assign their children's rects, so a child's `x`, `y`, `w` and `h` in the spec give only its natural size. They take their children under `children`. A size token is a number of cells, `"auto"`, `"Nfr"`, or `null` for the default. A `Flex` or `Grid` with `"fill": true` takes the whole page at the top level and the content rect of a tab inside a `Tabs` page. The props and tokens are described in [Layout](layout.md).

```json
{"kind": "flex", "x": 0, "y": 0, "w": 0, "h": 0, "orientation": "v",
 "fill": true, "gap": 0, "pad": [0, 1], "sizes": [1, "1fr"],
 "children": [
   {"kind": "flex", "gap": 1, "children": [
      {"kind": "label", "text": "Search"},
      {"kind": "input"},
      {"kind": "button", "label": "&Go", "on_activate": "action:search"}]},
   {"kind": "flex", "join": true, "sizes": ["auto", "1fr"], "children": [
      {"kind": "listbox", "w": 22, "h": 3, "items": ["one", "two"]},
      {"kind": "panel", "w": 4, "h": 4, "title": "Detail"}]}
 ]}
```

A container's children belong in its spec and never also as top-level `widgets` entries. The app knows only the container and splices its children into the focus ring.

### Props with a special form

| Kind | Rule |
|---|---|
| `image` | `source` is a path only. A picture built from bytes or a `Bitmap` is written without `source` and reloads empty. A path that cannot be read does not fail the load: the widget is built with `.error` set and shows the reason |
| `markdown` | The Markdown source is in `text`; `on_link` is an action |
| `linechart` | `series` holds the numbers, `null` for a gap; `labels`, `y_range` (`[low, high]`, either may be `null`) and `axis` |
| `datatable` | `select` is `"row"`, `"cell"` or `"column"`; `on_cell` is an action. A table on a row source is written with `"rows": []`; attach the source again after the load |
| `textview` | Regions are part of `lines` (`"[@id]text[@]"` with `"markup": "tags"`). Which regions are marked is state and is not saved |
| `datepicker` | `date` is an ISO string such as `"2026-09-07"`, or `null` |
| `timepicker` | `value` is an ISO string such as `"13:05:09"` |
| `checklist` | `checked` is a sorted array of indices |
| `hexview` | `data` is a lowercase hex string, such as `"68656c6c6f"` |

## Localized strings

A `str` prop may hold an i18n key instead of text. A value that starts with `@` is looked up in the string tables when the page is loaded:

```json
{"kind": "button", "x": 2, "y": 10, "label": "@form.save"}
```

`to_spec()` writes the key back, so a loaded page dumps the same. A literal caption that starts with `@` is written `@@`: `"@@home"` loads as `@home`, and `to_spec()` escapes it again on the way out. The page `title` follows the same rule when read (`spec.resolve_title(doc)`, `SpecPage.title`), but `dump_page(title=...)` stores the title as given; pass `"@key"` for a key or `"@@x"` for a literal leading `@`.

A language change makes `PageManager` refresh the current page, so `@` keys and the title resolve again. The refresh rebuilds the widgets: a field value the page does not keep in its own model is lost on a language switch. The string tables are described in [Themes and localization](themes-i18n.md).

## Menus

The format has no menu protocol. `App.menubar` holds live callables, which are not JSON. `dump_page` stores whatever `menubar=` receives, with tuples turned into lists, and `load_page` never reads it. A built `menus.theme_menu()` therefore produces a document that `json.dumps` refuses. Store data and interpret it in the application. The demo uses `{"title": "&Theme", "builtin": "theme_menu"}`, and the application maps `"theme_menu"` to `console_ui.menus.theme_menu()`. `demo/forms_page.json` carries the key as data; the demo does not read it.

## Errors

`spec.SpecError` is a subclass of `ValueError`. It is raised for:

- a source that is neither a dict nor a path, an unreadable file, invalid JSON, or a document that is not a JSON object,
- a `widgets` value that is not a list,
- a widget entry that is not an object, or one with no `kind`,
- an `int` or `bool` prop with a value of the wrong type,
- a `kind` that no imported module has registered.

The unknown-kind message names the kind, suggests the closest registered one and lists every registered kind. The check runs before anything is built and walks every `"widgets"` prop, so a bad kind deep inside a container is reported with its path, for example `widgets[0].pages[0].widgets[0]: unknown widget kind 'lable'`. It does not walk `"dict"` props, because `forms.FieldRow.spec` holds a `"kind"` key of its own.

An unknown action name, an unknown page-level key and a missing prop never raise.

## What JSON cannot carry

- A tuple inside a prop comes back as a list. The widgets that hold one (`FieldRow.spec["choices"]`, for example) accept either.
- Only a prop whose whole value is a callable becomes `"action:<name>"`. A callable inside a `dict` or `list` prop is not converted, so a `Table` or `DataTable` column dict with a `fmt` or `views` function cannot be written as JSON. Keep formatting functions out of saved pages.

## Register your own widget

A widget of your own takes part when it is registered and declares `PROPS` for its constructor parameters:

```python
from console_ui.widgets import Widget, register
from console_ui.screen import BOLD

@register
class Counter(Widget):
    kind = "counter"
    PROPS = Widget.PROPS + (
        ("n", "int", 0, "Current count."),
        ("on_change", "callable", None, "on_change(n, app) after each step."),
    )

    def __init__(self, x, y, n=0, on_change=None):
        super().__init__(x, y, w=14, h=1)
        self.n = n
        self.on_change = on_change

    def draw(self, scr, t, app, focused):
        scr.text(self.x, self.y, "[ %4d ]" % self.n, "inputFg", "inputBg",
                 BOLD if focused else 0)
```

`Counter(2, 2, n=5).to_spec()` writes `"kind": "counter"`, the universal props, `"n": 5` and `"on_change": null`. `spec.load_page({"widgets": [{"kind": "counter", "x": 1, "y": 1}]})` builds a `Counter` with `n` at 0. The module that defines the class must be imported before the page is loaded, or listed as a plugin.

## Widget plugins

`spec.discover()` loads widget modules that the page loader does not import itself. It runs once per process, the first time an entry names a kind that is not in `REGISTRY`; the lookup is then retried. Two sources:

- `CONUI_WIDGETS`: a comma- or semicolon-separated list. Each item is `pkg.mod` (imported; its `@register` decorators do the rest), `pkg.mod:attr` (a `Widget` subclass, a list of them, or a callable that receives `REGISTRY`), or a path to a `.py` file.
- Entry points: a package that publishes `[project.entry-points."console_ui.widgets"]` with `name = "pkg.mod"` or `name = "pkg.mod:attr"`.

```python
spec.discover(force=False, env=None)   # returns the number of plugins loaded
```

A plugin that fails to load does not stop the others. The failure is recorded in `spec.PLUGIN_ERRORS` as `(source, message)`, and the unknown-kind `SpecError` names it. `discover(force=True)` clears the list and runs discovery again. `env` replaces `os.environ` for the lookup of `CONUI_WIDGETS`.

## A page from a file: Page.from_spec

```python
from console_ui.pages import Page

pm.goto(Page.from_spec("demo/forms_page.json", actions=ACTIONS))
```

`Page.from_spec(source, actions=None, title=None)` returns a `SpecPage`, an ordinary `Page` that a `PageManager` mounts like any other.

- The document is read once, at construction. `page.spec`, `page.source` and `page.actions` stay available.
- The title comes from the document unless the `title` argument overrides it.
- `build(app)` calls `spec.load_page` on every mount, so each `goto()` or `refresh()` gets fresh widgets.
- Subclass `SpecPage` to add `on_enter`, `on_leave` or `validate`.

The Forms page of the demo (`python run_demo.py --page forms`, code in `demo/features/forms.py`) builds one form in code and the same form from `demo/forms_page.json`, binds the named actions, and compares the two widget lists. Pages and `PageManager` are described in [Containers, pages and forms](containers-forms.md).

## The page designer

`python -m console_ui.designer page.json` builds and edits a page spec in the terminal. `python -m console_ui.designer --check page.json` validates one and exits with 0 when it is valid and 1 when it is not. Its panes list every kind in `REGISTRY`, plugins included, and edit the props of the selected widget from its class's `PROPS`. How to operate it is in [Page designer](../user/designer.md).

## Next

- [Transport and embedding](transport.md): run an app on something other than a terminal.
- [Widgets](widgets.md): the base class and the catalogue.
