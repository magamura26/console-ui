# Actions and keymaps

An **action** is a command with a name: an id (`app.quit`, `list.down`), a label, a handler, default keys and the predicates the menus need. A **keymap** says which key runs which action. `App._dispatch`, the menu bar, the hotkey bar, the command palette, F1 help and the keys dialog all read the same table (`App.actions` and `App.keymap`), so rebinding a key in the config file moves the shortcut, the menu hint, the palette entry and the help line together. The module is `console_ui.actions`; it imports only `i18n` and the standard library. It is unrelated to `widgets.ACTIONS` / `register_action`, which name callbacks for page specs.

Examples on this page share one headless app (`PipeTransport`); `app._dispatch(key)` sends a key as the terminal would.

```python
from console_ui import config
from console_ui.actions import widget_action
from console_ui.menus import action_items
from console_ui.widgets import ListBox

saved = []
app.config_name = "mytool"      # the application's block in the config file
app.actions.add("app.save", lambda target, app: saved.append("save"),
                keys=("CTRL_S",), label="&Save", group="file", help="Write the file")
app.actions.add("app.save_as", lambda target, app: saved.append("save_as"),
                keys=("CTRL_K CTRL_S",), label="Save &as...", group="file")

app._dispatch("CTRL_S")
app._dispatch("CTRL_K")
app._dispatch("CTRL_S")                 # second key of the chord
assert saved == ["save", "save_as"]
```

## Action

`app.actions.add(id, handler, **fields)` or `app.actions.add(Action(...))` registers an action and returns it; `remove(id)` drops it. `ActionRegistry.version` counts changes.

| Field | Meaning |
|---|---|
| `id` | Dotted lower-case ASCII, `[a-z0-9_]+(\.[a-z0-9_]+)+`. Prefixes in use: `app.`, `focus.`, `prompt.`, and one per widget family: `list.`, `table.`, `tree.`, `text.`, `choice.`, `tabs.`, `scroll.`, `term.`, `window.`, `wizard.`, `diff.` |
| `handler(target, app)` | `target` is the app for `"global"` and `"fallback"` actions and the widget for `"widget"` actions. Returning `False` means "not consumed": dispatch goes on as if the key was not bound. Anything else, `None` included, consumes the key |
| `keys` | Tuple of key strings. A chord is two or three key names joined by one space: `"CTRL_K CTRL_S"` |
| `label` | Text, with `&` before the menu accelerator letter, or `"@i18n.key"`. Without one: the `act.<id>` string-table entry, else the last part of the id |
| `scope` | `"global"` runs before the focused widget sees the key, `"widget"` belongs to a widget class, `"fallback"` runs after the widget and its parents declined |
| `priority` | Orders the actions bound to one key; lower first. For global actions it also places them among the fixed steps of `_dispatch` (table below). Default 50 |
| `group` | Section in the menu, help and keys dialog. Default: the first part of the id |
| `help` | One line for F1 help |
| `enabled(target, app)` | A disabled action does not consume its key and is greyed out in menus |
| `checked(target, app)` | `True` / `False` gives a menu tick, `None` (no predicate) means no state |
| `menu` | Menu path a generated menu files it under |
| `kind` | Widget class, or tuple of classes, for a `"widget"` action added to a registry |

### Dispatch order

`_dispatch` keeps the order it always had; the fixed steps and the actions interleave by priority:

1. Global actions below 20 (macro record / play, 10).
2. Resize, paste and mouse events; the app's `key_capture`; EOF; focus reports.
3. A pending chord (the next key completes, extends or cancels it).
4. Global actions 20 to 59: quit 20, copy 30, menu 40, the system-menu shortcuts 50, keys dialog 55.
5. `Alt+letter` menu and widget accelerators.
6. Global actions from 60: `focus.next` / `focus.prev` (Tab, Shift+Tab).
7. Escape, then the focused widget's `key_capture` and `on_key` (which runs its own widget actions through `run_key_action`).
8. **Key bubbling:** each parent in `App.focus_path()` gets its own widget actions, never its `on_key`.
9. Fallback actions: `app.help` 10, `app.palette` 15, `focus.forward` / `focus.back` (the arrows) 20.

## Built-in actions

| Id | Default keys | Scope, priority |
|---|---|---|
| `app.macro_record`, `app.macro_play` | none (`macro_record_key`, `macro_play_key`) | global 10 |
| `app.quit` | `Ctrl+Q`, `Ctrl+C` | global 20 |
| `app.copy` | `Ctrl+Insert` | global 30; returns `False` with no selection |
| `app.menu` | `F10` | global 40 |
| `app.fps` | `F12` | global 50 |
| `app.uncapped` | `Shift+F12` | global 50 |
| `app.theme`, `app.language`, `app.about` | none | global 50 |
| `app.keys` | none | global 55, opens the keys dialog |
| `focus.next`, `focus.prev` | `Tab`, `Shift+Tab` | global 60 |
| `app.help` | `F1`, `?` | fallback 10 |
| `app.palette` | `Ctrl+Shift+P`, `Alt+X` | fallback 15 |
| `focus.forward`, `focus.back` | `Down`, `Right` / `Up`, `Left` | fallback 20 |

The palette is a fallback action on purpose: a menu accelerator on `Alt+X`, or a widget that uses the key, keeps it. `Ctrl+Shift+P` cannot be reported by the Windows console reader (and by some terminals); `Alt+X` is the key that works everywhere. `Ctrl+F12` opens the live inspector (`devtools.inspector`, see `widgets-pillars.md`).

## Widget actions

A widget declares its command keys with `widget_action`. The class's actions are collected through its MRO once per class, so a subclass inherits them, replaces one by declaring the same id on another method, and removes one with `name = None`.

```python
class Pad(ListBox):
    @widget_action("pad.shout", keys=("!",), label="Shout")
    def shout(self, app):
        self.items = [i.upper() for i in self.items]

pad = app.add(Pad(0, 8, ["x", "y"], w=10, h=3))
app.focus_idx = app.widgets.index(pad)
app._dispatch("!")
assert pad.items == ["X", "Y"]
```

`on_key` stays the entry point. A migrated widget begins it with `if self.run_key_action(key, app): return True` and keeps only free typing below. Tests that call `w.on_key("DOWN", app)` directly, subclasses that call `super().on_key(...)` and containers that forward keys behave as before. With no app (or a test double) `run_key_action` uses the class defaults.

Widgets that do the same thing share ids, so one override rebinds all of them: every list is `list.down`, `list.up`, `list.page_down`, `list.page_up`, `list.home`, `list.end`, `list.activate`. (`list.pgdn` / `list.pgup` were renamed to `page_down` / `page_up` during the work; configs naming the short ids need updating.) Text fields use `text.*`, choice controls `choice.*`, trees `tree.*`, tables `table.*`, scrolling views `scroll.*`, `Tabs` `tabs.*`, `TerminalView` `term.*`, `Desk` `window.*`, `Wizard` `wizard.*`, `DiffView` `diff.*`. Printable characters typed into a text field stay in `on_key`; they are not actions.

A container's own actions run only while it is the focused widget or when its own `on_key` is called: a key bubbling up from a focused child does not fire them. So `Tabs` keeps `tabs.next` for its tab row, and a `ScrollView` does not take `PageDown` away from a list inside it. `Wizard` and `Desk` are the exceptions by design: they declare actions that are meant to be reached from the controls inside (`wizard.next` and friends).

A dialog that draws its own list asks the keymap what a key means: `"list.down" in app.keymap.ids_for(ListBox, key)`.

## Overrides and the config file

Keymap layers, lowest first: the keys the actions declare; console_ui's legacy settings (below); the application's overrides. `App.load_keys(app_name=None, path=None)` reads `config.load(app=name)["keys"]`, a table from action id to one key, a list of keys, or `null` (unbind). `"Kind:id"` rebinds for one widget class (class name or its `kind`) and its subclasses.

```python
import os, tempfile
path = os.path.join(tempfile.mkdtemp(), "config.json")
config.save({"keys": {"app.save": "F2",
                      "app.save_as": None,
                      "ListBox:list.down": ["j", "DOWN"]}}, path, app="mytool")

bad = app.load_keys("mytool", path=path)      # entries it ignored: []
assert bad == []
saved.clear()
app._dispatch("F2")
app._dispatch("CTRL_S")                       # no longer bound
assert saved == ["save"]
assert app.action_keys("app.save") == ("F2",)
```

The file that results:

```json
{"apps": {"mytool": {"keys": {"app.save": "F2",
                              "app.save_as": null,
                              "ListBox:list.down": ["j", "DOWN"]}}}}
```

Entries that are not valid (an unknown key name, a chord longer than three keys, a non-string) are returned by `load_keys` and logged to `console_ui.actions`, as are keys now bound to two actions that can be live at once. `app.save_keys()` writes `app.keymap.overrides()` back into the block and keeps its other entries. In code:

```python
km = app.keymap
km.bind("app.save", "F3")                 # replaces the keys of the action
km.bind("list.down", ["j"], kind="ListBox")
km.unbind("app.quit")
assert km.keys_for("app.save") == ("F3",)
km.reset("app.quit")                      # back to the default
print(km.conflicts(), km.unreachable("win32"))
```

`Keymap` methods: `bind`, `unbind`, `reset(action_id=None, kind=None)`, `keys_for(id, cls=None)`, `default_keys`, `is_overridden`, `overrides()`, `load_overrides(mapping)`, `resolve(scope, cls, key)`, `ids_for(cls, key)`, `conflicts(classes=None)`, `unreachable(platform=None)`. `Keymap.CHORD_TIMEOUT` is 1.0 s: the first key of a chord shows `Ctrl+K ...` in the status row and waits; the next key completes or cancels it, a timeout clears it.

### The legacy settings

Everything that configured keys before actions still works and is folded into the keymap whenever it changes: `App.quit_key`, `copy_key`, `menu_key`, `tooltip_key`, `macro_record_key`, `macro_play_key`, `App.SHORTCUTS` / `app.shortcuts`, and the top-level `keys` block of the config file (`quit`, `menu`, `help`, `copy`, `fps`, `uncapped`, `theme`, `language`, `about`, applied by `apply_config`). They map to `app.quit`, `app.menu`, `app.help`, `app.copy`, `app.fps` and so on. An application's `keys` block (action ids) is applied after them and wins.

```python
app.apply_config({"keys": {"fps": "CTRL_K"}})
assert app.action_keys("app.fps") == ("CTRL_K",)
```

Change an `App.SHORTCUTS` dict in place and call `app.keys_changed()` so the keymap rebuilds.

## Surfaces generated from actions

**Menus.** An item dict may name an action; its label, key hint, `disabled` and tick come from the action. An entry in the item dict (`label`, `hint`, `disabled`) wins over the generated value. An item without `"action"` as a string behaves exactly as before. `menus.action_items(app, ids)` builds a list (`None` or `"-"` is a divider). The system menu is generated from `app.*` actions.

```python
app.menubar = [("&File", action_items(app, ["app.save", "app.save_as", None, "app.quit"])),
               ("&Tools", [{"action": "app.palette"}])]
labels = [i.get("label") for i in app.menus()[0][1]]
assert labels[0].startswith("&Save  ")
```

**Hotkey bar.** `app.hotkeys = ["app.save", "app.quit"]` (action ids, or `(key, label)` pairs) draws the bar for every frame, so a rebound key shows at once; `HotkeyBar.from_actions(app, ids)` builds one. An action without a key is left out. With `App.chrome = "hotkeys"` a left press on an entry runs it: the action of an entry made from an action id (`run_action`, so a disabled action does nothing), or the key of a `(key, label)` entry. The key text of such an entry is read back into the name the keyboard reports, and only such a name is sent: a key name (`F5`, `SHIFT_F6`), the text `key_text` gives for one (`Ctrl+K`, `Shift+F6`, `Num+`, `Backtab`), the short forms `Esc`, `Del` and `Ins`, and the caret form of a control key (`^O` is `CTRL_O`). An entry whose text is a chord, a single character, `Space` or a word that names no key is drawn and not pressed. A `HotkeyBar` of your own can name an action per entry in `action_ids`.

`app.hotkeys_status`, a text or a `callable(app)` that returns one, is drawn at the right end of the bar; the entries end before it. None or an empty text, also from the callable, draws no status. On a `HotkeyBar` of your own the app puts its status in `bar.status` and puts back what the bar had when `hotkeys_status` is None again. While the focused widget is in a keyboard mode of its own (`mode_hint`, see [Input](input.md#how-app-routes-a-key)) the bar shows that hint in the status place.

**Command palette.** `app.command_palette()` with no argument lists every enabled action the focus path and the app can run (label, group, keys). `Ctrl+Shift+P` and `Alt+X` open it. `command_palette(commands, title)` with `[(label, callback(app), keys_text)]` still works.

```python
labels = [label for label, _run, _keys in app.palette_commands()]
assert "File: Save" in labels or "Save" in labels
```

**Help.** F1 help lists the actions by group, the focused widget's first (`app.help_keys()`).

**Keys dialog.** `app.keys_dialog(title=None, save=True, app_name=None, path=None)` lists the actions by group with their keys. Enter on a row waits for the new key (a chord: more keys within `CHORD_TIMEOUT`, Enter ends it), `+` adds a key, Delete unbinds, `r` resets, `*` marks an override and `!` a conflict. Changes apply at once and are saved to the application's config block on close when it has a name. The action `app.keys` opens it; give it a menu item or a key: `app.keymap.bind("app.keys", "F9")`.

## Running an action from code

`app.run_action("app.save")` runs an action as its key would (`enabled` respected) and returns `True` when it ran and did not return `False`. `app.find_action(id)` returns `(action, target)`; `app.action_keys(id)` the current keys.

## Platform notes

Keys the Windows console reader cannot report cannot be bound there. `Keymap.unreachable("win32")` lists the bound ones (today `Ctrl+Shift+P`); the keys dialog marks them. The dispatch cost is within noise of the hard-coded version (listbox key 4.8 us, F12 shortcut 1.5 us, key nobody handles 3.3 us on a loaded Windows machine); a chord costs about 4 us per key.
