# Page spec format (`console_ui/spec.py`)

A page in this format can be built and edited with the page designer:
`python -m console_ui.designer page.json` (README, "Page designer").
`python -m console_ui.designer --check page.json` validates one.

A **page spec** is a JSON object describing one screen: its widgets and a few
page-level hints. It is plain data — no code, no eval — so a page can be saved,
diffed, edited by hand or written by a future designer, and loaded back into
live widgets.

Two layers make it work:

| layer | where | what it does |
|---|---|---|
| widget protocol | `console_ui/widgets.py` | `PROPS`, `Widget.to_spec()`, `Widget.from_spec()`, `REGISTRY`, `ACTIONS` |
| page document | `console_ui/spec.py` | `dump_page()`, `load_page()`, `read_page()`, `SpecError` |

```python
from console_ui import spec

doc = spec.dump_page(app.widgets, title="Cluster", size=(100, 34))
json.dump(doc, open("page.json", "w"), indent=2)

widgets = spec.load_page("page.json", actions={"save": save})
```

Everything here is stdlib (`json`, `pathlib`, `difflib`) and nothing in the
runtime imports `spec.py`; it exists for tooling and for
`pages.Page.from_spec()`.

---

## 1. The page document

```json
{
  "title": "console_ui forms demo (from JSON)",
  "size": [100, 34],
  "chrome": {"theme": "syard"},
  "menubar": [{"title": "&Theme", "builtin": "theme_menu"}],
  "widgets": [ { "kind": "panel", "x": 2, "y": 2, "w": 60, "h": 13 } ]
}
```

| key | type | meaning |
|---|---|---|
| `title` | string | Page / window caption. `App(title=…)`, `Page.title`. |
| `size` | `[cols, rows]` | Minimum terminal size this screen wants. A hint: nothing enforces it. |
| `chrome` | object | Opaque desktop-chrome flags (`theme`, `zebra`, `shadows`, `dotted`). The loader does **not** apply them; the application reads what it understands. |
| `menubar` | array | Opaque menu data — see [§5](#5-menubar-is-opaque-for-now). |
| `widgets` | array | The top-level widget specs, in draw/`App.add` order. |

**Emission rules** (`dump_page(widgets, title=None, size=None, menubar=None,
chrome=None)`):

- the four page-level keys are written **only when not `None`**, in the order
  `title, size, chrome, menubar, widgets`, so a minimal document is
  `{"widgets": []}` and a key that is present is a key the page means;
- `widgets` is always present (possibly empty);
- tuples in `size` / `chrome` / `menubar` are normalised to lists (JSON has no
  tuple), so a dumped document equals itself after a JSON round trip;
- only *top-level* widgets are passed in — a container carries its children
  inside its own spec, so pass what `App.add()` got, not the flattened tree.

**Reading rules** (`load_page(path_or_dict, actions=None) -> list[Widget]`):

- the argument is either an already-parsed `dict` or a path to a `.json` file
  (`str`, `pathlib.Path`, any `os.PathLike`), read as UTF-8;
- only `widgets` is consumed. `title`/`size`/`chrome`/`menubar` and any key the
  format does not define are ignored, so an application may carry its own
  page-level data in the same file;
- the return value is a plain list of widgets — nothing is mounted. Hand it to
  `App.add_all(*ws)` or return it from a `Page.build()`.

---

## 2. A widget entry

```json
{"kind": "button", "name": "save", "x": 4, "y": 17, "w": 1, "h": 1,
 "hidden": false, "frame": "box", "focusable": true, "disabled": false,
 "tooltip": null, "label": "&Save", "variant": "primary",
 "style": "arrows", "on_activate": "action:form.save"}
```

- `kind` — **required**. The registry key of the class (`widgets.REGISTRY`),
  e.g. `"label"`, `"button"`, `"field"`, `"datatable"`, `"tabs"`. A `kind` only
  exists once its module has been imported: `import console_ui.widgets_data`
  is what makes `"tree"` loadable.
- `name` — always written (may be `null`). A named widget is indexed in
  `App.by_name` and reachable through `App.find("save")`; that is how a
  data-driven page's callbacks find their own controls without a closure.
- everything else — one key per entry of the class's `PROPS`, including the
  universal ones every widget declares (`x`, `y`, `w`, `h`, `hidden`, `frame`,
  `focusable`, `disabled`, `tooltip`).

Hand-written specs may omit any prop: a constructor parameter that is missing
falls back to its declared `PROPS` default, and a prop the constructor does not
accept is simply dropped. `to_spec()` writes them all so a dump is a complete,
inspectable record.

`PROPS` types (the vocabulary a property editor switches on):

| type | JSON |
|---|---|
| `"int"` | number |
| `"str"` | string (or `null`) |
| `"bool"` | `true` / `false` |
| `"enum:a\|b"` | string, one of the listed literals |
| `"list[str]"` | array |
| `"dict"` | object |
| `"role"` | string — a theme role name (`themes.ROLE_KEYS`) or a literal `#rrggbb` |
| `"part"` | string — a theme part name (`themes.part_names()`); see below |
| `"callable"` | `"action:<name>"` string — see [§3](#3-actions) |
| `"widgets"` | nested widget spec(s) — see [§4](#4-nested-widgets) |

`"part"` names the theme part a widget paints with instead of the one its class
carries (`Widget.PART`): `{"kind": "list", "part": "sidebar", ...}`. It is one of
the universal props every widget declares, beside `tooltip` and `hidden`, and
`to_spec()` writes it only when it is set. The name is a part of the catalogue
(`themes.PARTS`) or one the application registered with
`themes.register_part(...)`; a theme file then colours it apart from the others.
A role-typed prop such as `role` still takes a role name or a hex colour and
wins over the part. See [Theme parts](guide/en/programmer/themes-i18n.md#theme-parts).

---

## 3. Actions

Callbacks are bound **by name**, never by code in the file:

- `to_spec()` writes a callable as `"action:<name>"` when it is registered in
  `widgets.ACTIONS` (`register_action("save", save)`), and **omits the key
  entirely** when it is not — an anonymous lambda cannot be named and a spec
  must stay data;
- `load_page(doc, actions={"save": save})` resolves `"action:save"` back to
  that callable. An **unknown name resolves to `None`**, it does not raise: a
  page still renders (with a dead button) when the host application has not
  bound everything.

The `actions` mapping handed to `load_page` is independent of the global
`ACTIONS` table — `ACTIONS` is what dumping consults, `actions=` is what
loading consults.

---

## 4. Nested widgets

A prop declared `"widgets"` carries child specs. Three shapes exist, exactly as
the container classes encode them:

**A single child** (`SplitPane.first` / `.second`) — one object, or `null`:

```json
{"kind": "splitpane", "x": 0, "y": 0, "w": 40, "h": 12, "orientation": "h",
 "ratio": 0.5, "min_size": [8, 8],
 "first":  {"kind": "label", "x": 2, "y": 2, "text": "left"},
 "second": {"kind": "listbox", "x": 22, "y": 2, "items": ["a", "b"]}}
```

**A list of children** (`Collapsible.children`) — an array of objects. Note the
JSON key is the *prop* name `children`, even though the instance stores them in
`.body` (`PROP_ATTRS = {"children": "body"}`):

```json
{"kind": "collapsible", "x": 0, "y": 0, "w": 30, "title": "Advanced",
 "open": true,
 "children": [{"kind": "checkbox", "x": 2, "y": 2, "label": "&Verbose"}]}
```

**Tabs pages** — `Tabs.pages` is `[(title, [widgets]), …]` in Python, so it gets
its own encoding: an array of `{"title": str, "widgets": [spec, …]}` objects:

```json
{"kind": "tabs", "x": 0, "y": 0, "w": 40, "h": 12, "sel": 0, "position": "top",
 "pages": [
   {"title": "General", "widgets": [{"kind": "label", "x": 2, "y": 2, "text": "hi"}]},
   {"title": "Advanced", "widgets": []}
 ]}
```

Child coordinates are **absolute**, like every other widget's — a container
does not translate its children. The layout containers below are the
exception: they assign their children's rects.

**Layout containers** (`Flex`, `Grid`) take a list of children under
`children`, like `Collapsible`, and assign their rects themselves, so the
children's `x` / `y` / `w` / `h` in the spec only carry each child's natural
size. Size tokens are JSON values: a number of cells, `"auto"`, `"Nfr"`, or
`null` for the default (`"1fr"` when the child may be resized along that
axis, `"auto"` when it may not).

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

`Flex` props: `orientation` (`"h"` / `"v"`), `sizes`, `gap`, `pad` (a number,
`[v, h]` or `[top, right, bottom, left]`), `align`, `justify`, `mins`, `fill`,
`join`, `title`, and `frame` (`"none"` by default).

```json
{"kind": "grid", "fill": true, "columns": [null, null], "gap": [0, 1],
 "rows": [null, null, "1fr", 1],
 "children": [
   {"kind": "label", "text": "Name"},  {"kind": "input"},
   {"kind": "label", "text": "Email"}, {"kind": "input"},
   {"kind": "label", "text": "Notes"}, {"kind": "textarea", "w": 4, "h": 3},
   {"kind": "button", "label": "&Save"}],
 "cells": [null, null, null, null, null, null, [3, 1]],
 "variants": [[70, 0, {"columns": [null, null, null, null],
                       "rows": [null, "1fr", 1],
                       "cells": [[0, 0], [0, 1], [0, 2], [0, 3],
                                 [1, 0], [1, 1, 1, 3], [2, 3]]}]]}
```

`Grid` props: `rows` and `columns` (arrays of tokens; a count is written as
that many `null`s), `cells` (one entry per child: `[row, col]`, `[row, col,
rowspan, colspan]`, `null` for the next free cell, `false` to leave the
child out), `gap` (a number or `[row_gap, col_gap]`), `pad`, `align`,
`min_row`, `min_col`, `fill`, `join`, `title`, `frame`, and `variants`
(`[[min_w, min_h, {"rows": …, "columns": …, "cells": …}], …]`). A cell that
lies outside the columns of the base or of a variant is a `ValueError` when
the grid is built.

A `Flex` or `Grid` with `"fill": true` as a top-level widget takes the page;
as a `Tabs` page widget it takes the tab's content rect.

**`Image`** carries its picture as a path only. A widget whose source was
bytes or a `Bitmap` is written without `source` and reloads empty:

```json
{"kind": "image", "x": 2, "y": 2, "w": 40, "h": 12, "source": "logo.png",
 "fit": "contain", "align": "center", "bg": "winBg", "frame": "box",
 "title": "Logo"}
```

A path that cannot be read does not fail the load: the widget is built with
`.error` set and shows the reason.

**`MarkdownView`** (`markdown`) carries its source in `text`; **`LineChart`**
(`linechart`) its numbers in `series` (`null` is a gap) with `labels`,
`y_range` (`[low, high]`, either may be `null`) and `axis`:

```json
{"kind": "markdown", "x": 2, "y": 2, "w": 60, "h": 20, "title": "Notes",
 "text": "# Notes\n\nSee [the log](#log).", "on_link": "action:open_link"}

{"kind": "linechart", "x": 2, "y": 2, "w": 60, "h": 12,
 "series": [[3, 5, null, 8], [1, 2, 2, 4]], "labels": ["in", "out"],
 "y_range": [0, null], "axis": true}
```

**`DataTable`** has `select` (`"row"`, `"cell"` or `"column"`) and `on_cell`.
A table that sits on a row source instead of a list is written with
`"rows": []`: the source is code, not data, and has to be attached again
after the load.

**`TextView`** regions are part of its `lines` (`"[@id]text[@]"` with
`"markup": "tags"`); which ones are marked is state and is not saved.

Containers are not registered with `App.add()`; the app knows only the
container and splices its `children()` into the focus ring. So a container's
children belong in its spec, never also as top-level `widgets` entries.

---

## 5. `menubar` is opaque, for now

Menus have **no spec protocol** yet. `App.menubar` is a list of
`(title, items)` tuples whose items hold live callables, which is not JSON —
`dump_page` stores whatever `menubar=` is handed **verbatim** (tuples
normalised to lists) and `load_page` never looks at it. Passing a built
`menus.theme_menu()` therefore produces a document that `json.dumps` refuses.

Store data and interpret it in the application. `demo/forms_page.json` uses the
demo's own convention:

```json
"menubar": [{"title": "&Theme", "builtin": "theme_menu"}]
```

and the application maps `"theme_menu"` to `console_ui.menus.theme_menu()`; the demo
does not read the key. A
real menu spec (labels, accelerators, `"action:<name>"` items, separators,
submenus) is future work.

---

## 6. Errors

`spec.SpecError` (a `ValueError` subclass, matching `themes.load_theme`'s
fail-loud style) is raised for:

- a source that is neither a dict nor a path, an unreadable file, invalid JSON,
  or a JSON document that is not an object;
- `"widgets"` that is not a list;
- a widget entry that is not an object, or one with no `"kind"`;
- a `kind` no imported module has registered — the message names the offending
  kind, suggests the closest registered one (`difflib`) and lists every
  registered kind, because a missing import is the usual cause.

The unknown-kind check runs **before** anything is built, and recurses through
`"widgets"`-typed props, so a bad kind nested three tabs deep is reported with
its path (`widgets[2].pages[0].widgets[1]`) instead of silently becoming a bare
`Widget`. It deliberately does *not* walk plain `"dict"` props, because
`forms.FieldRow.spec` legitimately contains a `"kind"` key of its own
(`{"kind": "text"}`) that has nothing to do with widget kinds.

Anything else stays permissive by design: an unknown action name, an unknown
page-level key, or a missing prop never raises.

---

## 7. JSON safety

Every registered kind round-trips through real JSON text —
`tests/test_conui_spec.py` asserts `json.dumps` succeeds for all 42 and that
`dump_page → json → load_page → dump_page` is stable. Four props hold Python
objects JSON cannot carry, so their classes encode them (through the protocol's
`_spec_value` / `_from_spec_value` hooks):

| prop | Python | JSON |
|---|---|---|
| `datepicker.date` | `datetime.date` / `None` | `"2026-09-07"` / `null` (ISO) |
| `timepicker.value` | `datetime.time` | `"13:05:09"` (ISO) |
| `checklist.checked` | `set[int]` | sorted array of indices |
| `hexview.data` | `bytes` | lowercase hex string, e.g. `"68656c6c6f"` |

Two things the format does **not** do:

- **tuples**: JSON has none, so a tuple inside a prop comes back as a list
  (`FieldRow.spec["choices"]`, `SplitPane.min_size`). Every affected widget
  accepts either, and the *second* dump is stable — but `dump == json.loads(
  json.dumps(dump))` only holds when the props were already lists;
- **callables buried inside a `dict` / `list` prop** are not converted to
  `"action:<name>"` — only a prop whose whole value is callable is. A
  `Table`/`DataTable` column dict with a `"fmt"` or `"views"` function is
  therefore not JSON-serialisable. Keep formatting functions out of specs, or
  keep those tables out of saved pages.

---

## 8. A page as a JSON file: `pages.Page.from_spec`

```python
from console_ui.pages import Page, PageManager

pm.goto(Page.from_spec("demo/forms_page.json", actions=ACTIONS))
```

`Page.from_spec(source, actions=None, title=None)` returns a `SpecPage` — an
ordinary `Page` a `PageManager` mounts with no special-casing:

- the document is read once, at construction (`page.spec`, `page.source`,
  `page.actions` stay available for tooling);
- `title` comes from the document's `title` unless the argument overrides it;
- `build(app)` calls `spec.load_page(...)` on **every mount**, so each
  `goto()` / `refresh()` gets fresh widgets — the normal `Page` contract;
- `on_enter` / `on_leave` / `validate` are the base implementations; subclass
  `SpecPage` to add behaviour to a spec-driven page.

The Forms page of the demo is the worked example
(`python run_demo.py --page forms`, code in `demo/features/forms.py`): it
builds one form in code and the same form from `demo/forms_page.json` with
named actions, and compares the two widget lists.

## 9. Localized strings

Any `str` prop may hold a **key** instead of text: a value starting with `@`
is looked up in the string tables (`console_ui/i18n`, see
`console_ui/i18n/README.md`) when the page is loaded:

```json
{"kind": "button", "x": 2, "y": 10, "label": "@form.save"}
```

`to_spec()` writes the key back, so a loaded page dumps identically. A literal
caption that starts with `@` is written `@@`: `"@@home"` loads as `@home`, and
a widget's `to_spec()` (hence `dump_page`'s widget list) escapes such captions
on the way out. The page-level `title` is read by the same rule
(`SpecPage.title`, `spec.resolve_title`), but `dump_page(title=...)` stores the
title verbatim in spec form: pass `"@key"` for a key or `"@@x"` for a literal
leading `@`; it is not auto-escaped.

A language change (`App.set_lang`, `lang_menu`) makes `PageManager` refresh
the current page, so `@` keys and the page title re-resolve; widgets built in
code with `i18n.t()` at construction do not update by themselves. The refresh
rebuilds the widgets, so field values the page does not keep in its own model
are dropped on a language switch.

## 10. Widget plugins

A `kind` only exists in `REGISTRY` once the module that defines it has been
imported. Third-party widgets plug in without the page loader importing them by
hand; `spec.discover()` runs the first time a spec names a kind nobody has
registered, then the lookup is retried.

- **`CONUI_WIDGETS`** — comma- or semicolon-separated list of `pkg.mod`
  (import it; its `@register` decorators do the rest), `pkg.mod:attr` (a
  `Widget` subclass, a list of them, or a callable that receives `REGISTRY`) or
  a path to a `.py` file.
- **Entry points** — a package that declares
  `[project.entry-points."console_ui.widgets"]` with `name = "pkg.mod"` or
  `name = "pkg.mod:attr"` is picked up the same way.

A plugin that raises on import is skipped and recorded in
`spec.PLUGIN_ERRORS`; the `SpecError` for a missing kind then names it.
`spec.discover(force=True)` re-runs discovery.
