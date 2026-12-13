# Events and watchable state

Two parts of `console_ui` that work together. **Messages** (`console_ui.events`) travel from a widget through its parents to the app and can be stopped on the way. **Watchable attributes** (`console_ui.reactive`) turn an assignment to a value attribute into a `Changed` message and into calls to registered watchers. `ChangeTracker` builds "this form has unsaved changes" on both. The callbacks the widgets always had (`on_change`, `on_select`, `on_activate`, `on_submit`) keep firing where and when they did, once, before the message is emitted.

Examples share one headless app.

```python
from console_ui.events import Message, Changed
from console_ui.reactive import ChangeTracker, Watchable, reactive, watch
from console_ui.widgets import Checkbox, TextInput, Widget
from console_ui.widgets_layout import Flex

name = TextInput(0, 0, w=20, value="Ada")
admin = Checkbox(0, 1, "Admin", checked=False)
name.name, admin.name = "name", "admin"
form = Flex(orientation="v", fill=True, children=[name, admin])
app.add(form)
```

## Messages

`Message(sender, **data)`: every keyword becomes an attribute. `name` (class attribute) is what handlers subscribe to; a subclass without one gets its class name in snake case. `stopped` and `handled` are flags, `stop()` ends the trip after the current stop (the other handlers of that object still see the message). A name that would make `on_<name>` collide with a widget hook (`on_key`, `on_select`, ...) is refused with `ValueError`.

| Message | Fields | Emitted where the callback fires |
|---|---|---|
| `Changed` | `attr`, `old`, `new` | a watched attribute changed |
| `Activated` | `value` | `on_activate`: `Button`, Enter on a `Table`, `Tree`, `TreeTable`, `HighlightListBox` row |
| `Selected` | `value` | `on_select`: `ListBox`, `Table`, `DataTable`, `CheckTable`, `Tree`, `TreeTable`, `Stepper.select` |
| `Submitted` | `value` | Enter in a `SearchInput` |
| `FocusChanged` | `old` | the focused widget changed; checked once per frame, only while something listens |

Delivery is synchronous on the emitting thread, in this order: the sender, each parent from the innermost out (`App.path_of(widget)`, the same cached walk as `focus_path()`), then the app. At each stop the handlers registered with `obj.on(name, fn)` run first, in registration order, then the method `on_<name>(self, msg, app)` if the object's class defines one. An instance attribute named `on_<name>` is not looked at. A handler is `fn(msg, app)`; `"*"` subscribes to every message. `obj.off(name, fn=None)` removes one handler, or all of `name`.

```python
seen = []
form.on("changed", lambda msg, app: seen.append((msg.sender.name, msg.attr, msg.old, msg.new)))

class Saved(Message):
    name = "saved"

app.on("saved", lambda msg, app: seen.append(("saved", msg.path)))
name.emit(Saved(name, path="/tmp/x"), app)        # widget -> parents -> app
name.value = "Grace"
assert seen == [("saved", "/tmp/x"), ("name", "value", "Ada", "Grace")]
```

A class method stops a message for everything above it:

```python
class Panel(Flex):
    def on_changed(self, msg, app):
        self.log = getattr(self, "log", []) + [msg.attr]
        msg.stop()                    # the app never hears of it
```

`widget.emit(msg_or_name, app=None, **data)` returns the message (`None` when only a name was given and nobody listens: nothing is built then). `app.emit(...)` delivers from a given sender, or to the app's handlers only. `app.post_message(msg)` is `emit` from any thread: it is queued with `post()` and delivered on the loop thread before the next batch of input. An emit with nobody listening for the name costs one dict lookup (about 0.2 us); a `Changed` four levels deep with one handler at the top costs about 2.2 us.

## Watchable attributes

A class declares them:

```python
class Counter(Widget):
    count = reactive(0)             # class default 0, watched
    watched = ("label",)            # a plain attribute, watched too

    def __init__(self):
        super().__init__(0, 0, 8, 1)
        self.label = "n"

counter = Counter()
log = []
handle = watch(counter, "count", lambda obj, attr, old, new: log.append((old, new)))
counter.count = 3
counter.label = "m"
handle.cancel()
counter.count = 4
assert log == [(0, 3)]
```

`reactive(default, watch=True)` is replaced by a plain class attribute at class creation (reads cost nothing); `watch=False` calls watchers but emits no `Changed` and `ChangeTracker` ignores it. Each class gets `_WATCHED`, a frozenset including its bases'. `Widget.__setattr__` already compares old and new; when the value changed and the name is in `_WATCHED` it stores, calls the watchers `fn(obj, attr, old, new)` and emits `Changed`. The first assignment in a constructor is not reported. `watch(obj, attr, fn)` on an attribute the class did not declare declares it quietly (watchers only). Objects that are not widgets inherit `Watchable` and get the watcher half. `widget.notify_changed(attr)` reports a change made in place (a set or list mutated), with `old` as `None`.

Hot path: with nobody listening for `Changed` and no watcher, a write of a watched attribute pays one global read; the cost measured against the unwatched version was +23 ns on a 345 ns write (inside the noise of the machine). With a `Changed` listener elsewhere, a watched write adds about 1.3 to 1.4 us.

Built-in watched attributes:

| Widget | Attribute |
|---|---|
| `TextInput` and subclasses (`SearchInput`, `PasswordInput`, `ComboBox`) | `value` |
| `TextArea` | `text` (assignment and every edit path) |
| `Checkbox` | `checked` |
| `Toggle` | `on` |
| `RadioGroup`, `Select`, `ListBox` | `sel` |
| `Slider`, `SpinBox` | `value` |
| `DatePicker` | `date` |
| `MaskedInput` | `value` |
| `CheckList` | `checked` (changed in place, `old` is `None`) |
| `CheckTable` | `checked_rows` (read-only property) |

`TextInput` typing now emits `Changed` for every key although `on_change` still does not fire for typed keys (it never did; only paste calls it). Use a `Changed` handler or `watch(box, "value", fn)` for search-as-you-type.

## ChangeTracker

`ChangeTracker(container, app=None, on_dirty=None)` snapshots every watched value of every widget under `container`: pages of a `Tabs` that are not shown, the controls inside a `forms.FieldRow`, the bodies of `Flex` and `Grid`. It listens for `Changed` at the container. `dirty` is true while any value differs from its snapshot, so typing a value back, or undoing, clears it. `on_dirty(bool)` is called when `dirty` flips, and `app.invalidate()` runs so a title or status line that shows it is painted.

| Member | Meaning |
|---|---|
| `dirty` | True while something differs from the snapshot |
| `changed_fields()` | `[Field(widget, attr, old, new, name)]` in tree order; `name` is the widget name, else the `FieldRow`'s `field_id` |
| `reset()` | Take a new snapshot (after a save) |
| `revert()` | Assign the snapshot values back where the attribute can be assigned |
| `check()` | Compare again (changes made while the container was not on the page) |
| `detach()` | Stop listening |

```python
name.value = "Ada"             # back to the loaded value
flags = []
tracker = ChangeTracker(form, app, on_dirty=flags.append)
name.value = "Grace"
admin.checked = True
assert tracker.dirty
assert [(f.name, f.old, f.new) for f in tracker.changed_fields()] == [
    ("name", "Ada", "Grace"), ("admin", False, True)]
name.value = "Ada"
admin.checked = False
assert not tracker.dirty and flags == [True, False]
name.value = "Grace"
tracker.reset()                     # saved: this is the new original
assert not tracker.dirty
```

The Forms page of the demo has a tab "Unsaved changes": a profile form over `Tabs > Flex > FieldRow` and a `Slider` / `TextArea` on a page that is not shown, one tracker, a status line ("2 unsaved changes: role, level"), Save (`reset`) and Revert. A widget added under the container after the snapshot is tracked from its first change on, with the value before that change as its original.
