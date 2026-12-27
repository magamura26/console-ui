"""
actions.py — named actions and rebindable keymaps.

An **action** is a command with a name: an id (``"app.quit"``,
``"list.down"``), a label, a handler, default keys, and what the menu bar,
the hotkey bar, the command palette, the F1 help and the keys dialog need to
show it. A **keymap** says which key runs which action: the defaults the
actions declare, then the legacy settings of ``App`` (``quit_key``,
``SHORTCUTS`` and the ``keys`` block of the config file), then the user's
overrides for one application.

This module imports only ``i18n`` and the standard library, so it loads
without the UI (``console_ui.app`` is never imported here). It is unrelated
to ``widgets.ACTIONS`` / ``register_action``, which name callbacks for
``to_spec`` / ``from_spec``.

Data contract
-------------
Key string
    A key name as ``keyboard.read_key`` returns it: ``"F5"``, ``"CTRL_K"``,
    ``"ALT_x"``, ``"a"``, ``" "``. A **chord** is two or three key names
    joined by one space: ``"CTRL_K CTRL_S"``. (The space key itself cannot be
    part of a chord.) ``"SHIFT_TAB"`` is read as ``"BACKTAB"``. The names
    ``"KP_PLUS"``, ``"KP_MINUS"``, ``"KP_STAR"``, ``"KP_ENTER"`` (the numeric
    pad) and ``"CTRL_BACKSLASH"`` arrive once the application asks for them
    (``keyboard.set_keypad_names``, ``keyboard.set_extended_keys``).
Action id
    Dotted lower-case ASCII, ``[a-z0-9_]+(\\.[a-z0-9_]+)+``.
Handler
    ``handler(target, app)``. ``target`` is the app for the ``"global"`` and
    ``"fallback"`` scopes and the widget for ``"widget"``. Returning ``False``
    means "not consumed": dispatch goes on as if the key was not bound. Any
    other value (None included) consumes the key.
Scope
    ``"global"`` runs before the focused widget sees the key, ``"widget"``
    belongs to a widget class and runs from the widget's ``on_key``,
    ``"fallback"`` runs after the focused widget and its parents declined.
Priority
    Orders the actions bound to one key (lower first). For global actions it
    also places them among the fixed steps of ``App._dispatch``: below 20
    before the app's ``key_capture``, 20 to 59 before the menu accelerators,
    60 and above after them. Built-ins: macro 10, quit 20, copy 30, menu 40,
    shortcuts 50, palette 55, inspector 56, focus next / previous 60.
Overrides
    ``{"<id>" or "<Kind>:<id>": "KEY" | ["KEY", "KEY2"] | null}``: null
    unbinds. ``Kind`` is a widget class name (``"ListBox"``) or its ``kind``
    (``"listbox"``); the entry then holds for that class and its subclasses
    only. This is the ``keys`` entry of an application's config block.

How to migrate a widget (groups M1 to M4)
-----------------------------------------
A widget whose ``on_key`` is a chain of ``if key == ...`` branches moves each
branch that is a *command* into a method with the ``widget_action``
decorator, and keeps only free typing in ``on_key``::

    from .actions import widget_action

    class ListBox(Widget):
        @widget_action("list.down", keys=("DOWN",))
        def act_down(self, app):
            if self.sel >= len(self.items) - 1:
                return False            # at the end: not consumed, as before
            self.sel += 1

        @widget_action("list.activate", keys=("ENTER", " "))
        def act_activate(self, app):
            if self.on_select:
                self.on_select(self.sel, app)

        def on_key(self, key, app):
            if self.run_key_action(key, app):
                return True
            ...                         # typing, type-ahead: what is left
            return False

Rules:

1. ``on_key`` begins with ``if self.run_key_action(key, app): return True``.
   ``on_key`` stays the entry point: subclasses that call
   ``super().on_key(...)``, tests that call ``w.on_key("DOWN", app)`` and
   containers that forward keys all go through it.
2. A handler takes ``(self, app)``; ``app`` may be None or a test double
   (then the class defaults are used, with no overrides and no chords).
   Return ``False`` exactly where the old branch returned a falsy value
   (so the key travels on: to the parents, to the focus-moving arrows);
   return nothing or True where it returned True.
3. One action per command, not per key: ``keys=("ENTER", " ")`` binds both.
   A branch that needs to know which key it got becomes two actions.
4. A branch that only applies in some state gets ``enabled=`` (a function
   ``(widget, app) -> bool``; a disabled action does not consume its key)
   or returns ``False`` from the handler.
5. Ids are ``<family>.<verb>``; one family per kind of control (``list.``,
   ``table.``, ``tree.``, ``text.``, ``choice.``, ``tabs.``, ``scroll.``,
   ``term.``). Widgets that do the same thing use the same id
   (``list.down`` for every list), so one override rebinds them all and
   ``"Kind:id"`` rebinds one.
6. A subclass that overrides the *method* (same name, no decorator) changes
   what the action does; a subclass that declares the same id on another
   method replaces the action; ``name = None`` in a subclass removes it.
7. Labels: ``label="@act.list.down"`` (an i18n key) or plain text. Without
   one the label is the ``act.<id>`` table entry when there is one, else
   the id's last part ("Page down").
8. Keys that are text in a text field (printable characters) stay in
   ``on_key``. The golden traces (``tests/golden``) must not change.
9. Code that reads list keys without a widget of the class (the list a
   dialog draws itself) asks the keymap which action a key means:
   ``"list.down" in app.keymap.ids_for(ListBox, key)``.

What the app does with it: ``App._dispatch`` runs global actions, then the
focused widget's ``on_key`` (which calls ``run_key_action``), then
``run_key_action`` of each parent in ``App.focus_path()`` (a container's own
actions; never its ``on_key``), then the fallback actions. A test rebinds
with ``app.keymap.bind("list.down", "j")`` (or ``kind="ListBox"`` for one
class) and unbinds with ``app.keymap.unbind("list.down")``.
"""
import re
import sys
import time
import weakref

from . import i18n

__all__ = [
    "Action", "ActionRegistry", "Keymap", "widget_action", "class_actions",
    "collect", "forget", "widget_table", "split_keys", "check_key", "valid_key",
    "valid_id", "key_text", "DEFAULT_KEYMAP", "CHORD_TIMEOUT", "MAX_CHORD",
    "SCOPES", "WIDGET_CLASSES",
]

SCOPES = ("global", "widget", "fallback")
#: Seconds a pending chord prefix waits for its next key.
CHORD_TIMEOUT = 1.0
#: Most keys in one chord.
MAX_CHORD = 3
#: Default priority (the "shortcuts" step of the dispatch order).
PRIORITY = 50

_ID = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
_NAME = re.compile(r"^(?:KP_)?[A-Z][A-Z0-9]*$")      # F5, PGUP, KP_PLUS
_MODS = ("CTRL", "ALT", "SHIFT", "META")
_MOD_TEXT = {"CTRL": "Ctrl", "SHIFT": "Shift", "ALT": "Alt", "META": "Meta"}

#: Widget classes that declare actions, in the order they were defined
#: (filled by ``collect``, which ``Widget.__init_subclass__`` calls).
WIDGET_CLASSES = []
_CLASS_ACTIONS = {}     # class -> {id: Action}, through the MRO
_KEYMAPS = weakref.WeakSet()    # every Keymap: forget() drops their tables


# ---------------------------------------------------------------------------
# key strings
# ---------------------------------------------------------------------------
def valid_id(action_id):
    """True for a well-formed action id (see the module text)."""
    return isinstance(action_id, str) and bool(_ID.match(action_id))


def _one_key_ok(key):
    if not isinstance(key, str) or not key:
        return False
    if len(key) == 1:
        return key == " " or (key.isprintable() and not key.isspace())
    parts = key.split("_")
    while len(parts) > 1 and parts[0] in _MODS:
        parts.pop(0)
    rest = "_".join(parts)
    if len(rest) == 1:
        return rest.isprintable() and not rest.isspace()
    return bool(_NAME.match(rest))


def split_keys(spec):
    """A key string as a tuple of key names: ``"CTRL_K CTRL_S"`` ->
    ``("CTRL_K", "CTRL_S")``, ``"F5"`` -> ``("F5",)``, ``" "`` -> ``(" ",)``.
    ``SHIFT_TAB`` becomes ``BACKTAB`` (the name the app dispatches)."""
    if spec == " " or " " not in spec:
        parts = (spec,)
    else:
        parts = tuple(spec.split(" "))
    if "SHIFT_TAB" in parts:
        parts = tuple("BACKTAB" if p == "SHIFT_TAB" else p for p in parts)
    return parts


def valid_key(spec):
    """True when ``spec`` is a key name or a chord of at most ``MAX_CHORD``."""
    if not isinstance(spec, str) or not spec:
        return False
    parts = split_keys(spec)
    if len(parts) > MAX_CHORD:
        return False
    if len(parts) > 1 and " " in parts:
        return False
    return all(_one_key_ok(p) for p in parts)


def check_key(spec):
    """``spec`` normalised (``SHIFT_TAB`` -> ``BACKTAB``); ValueError when it
    is not a key string."""
    if not valid_key(spec):
        raise ValueError("not a key string: %r" % (spec,))
    return " ".join(split_keys(spec))


def _keys_tuple(keys):
    """None | str | iterable of str -> a tuple of checked key strings."""
    if keys is None:
        return ()
    if isinstance(keys, str):
        keys = (keys,)
    out = []
    for k in keys:
        k = check_key(k)
        if k not in out:
            out.append(k)
    return tuple(out)


_KEY_TEXT = {}          # key string -> display text (key_text)
_NAME_TEXT = {"KP_PLUS": "Num+", "KP_MINUS": "Num-", "KP_STAR": "Num*",
              "KP_ENTER": "NumEnter", "BACKSLASH": "\\"}


def key_text(key):
    """A key string as a menu shows it: ``"CTRL_SHIFT_K"`` ->
    ``"Ctrl+Shift+K"``, ``"F12"`` stays, a chord's keys are joined by a
    space (``"Ctrl+K Ctrl+S"``). The same text as ``App.key_text``."""
    if not key:
        return ""
    got = _KEY_TEXT.get(key)
    if got is not None:
        return got
    out = []
    for one in split_keys(key):
        if one == " ":
            out.append("Space")
            continue
        parts = one.split("_")
        mods = []
        while len(parts) > 1 and parts[0] in _MOD_TEXT:
            mods.append(_MOD_TEXT[parts.pop(0)])
        rest = "_".join(parts)
        mods.append(_NAME_TEXT.get(rest) or (rest if len(rest) <= 3 else rest.title()))
        out.append("+".join(mods))
    text = " ".join(out)
    if len(_KEY_TEXT) < 512:
        _KEY_TEXT[key] = text
    return text


# ---------------------------------------------------------------------------
# Action
# ---------------------------------------------------------------------------
class Action:
    """One named command. See the module text for the fields.

    ``label`` is text or ``"@i18n.key"``; ``menu`` is the menu path a
    generated menu files it under (a string, parts separated by ``/``);
    ``kind`` is the widget class (or tuple of classes) a ``"widget"`` action
    added to a registry belongs to (actions declared with ``widget_action``
    get their class from where they are declared)."""

    __slots__ = ("id", "label", "handler", "keys", "scope", "group", "help",
                 "enabled", "checked", "menu", "priority", "kind", "method")

    def __init__(self, id, handler=None, keys=(), label=None, scope="global",  # noqa: A002
                 group=None, help=None, enabled=None, checked=None,  # noqa: A002
                 menu=None, priority=PRIORITY, kind=None, method=None):
        if not valid_id(id):
            raise ValueError("not an action id: %r" % (id,))
        if scope not in SCOPES:
            raise ValueError("scope must be one of %r, not %r" % (SCOPES, scope))
        self.id = id
        self.handler = handler
        self.keys = _keys_tuple(keys)
        self.label = label
        self.scope = scope
        self.group = group if group is not None else id.split(".", 1)[0]
        self.help = help
        self.enabled = enabled
        self.checked = checked
        self.menu = menu
        self.priority = int(priority)
        self.kind = kind
        self.method = method

    def copy(self, **changes):
        """A copy with some fields replaced."""
        if not changes:
            new = object.__new__(Action)        # nothing to validate again
            for name in self.__slots__:
                setattr(new, name, getattr(self, name))
            return new
        kw = {name: getattr(self, name) for name in self.__slots__}
        kw.update(changes)
        return Action(**kw)

    def menu_label(self):
        """The label as a menu shows it: resolved through the string table,
        ``&`` accelerator and a trailing ``…`` kept."""
        label = self.label
        if label is None:
            key = "act." + self.id
            if i18n.has(key) or i18n.has(key, i18n.DEFAULT):
                return i18n.t(key)
            return self.id.rsplit(".", 1)[-1].replace("_", " ").capitalize()
        return str(i18n.resolve(label))

    def title(self):
        """The label as plain text: no ``&`` marker, no trailing ``…``."""
        text = self.menu_label().replace("&", "").rstrip()
        if text.endswith("…"):
            text = text[:-1].rstrip()
        elif text.endswith("..."):
            text = text[:-3].rstrip()
        return text

    def is_enabled(self, target, app):
        en = self.enabled
        return True if en is None else bool(en(target, app))

    def is_checked(self, target, app):
        """True / False for a toggle, None when the action has no state."""
        ck = self.checked
        return None if ck is None else bool(ck(target, app))

    def run(self, target, app):
        """Run the handler when enabled. False = not consumed."""
        en = self.enabled
        if en is not None and not en(target, app):
            return False
        if self.handler is None:
            return False
        return self.handler(target, app) is not False

    def __repr__(self):
        return "<Action %s %s %r>" % (self.id, self.scope, self.keys)


class _ChordStart:
    """Table entry for the first key(s) of a chord: "running" it makes the
    prefix pending (through the app; without one it does nothing)."""

    __slots__ = ("seq", "priority", "enabled", "id", "scope")

    def __init__(self, seq, priority, scope):
        self.seq = seq                  # tuple of the keys so far
        self.priority = priority
        self.enabled = None
        self.id = None
        self.scope = scope

    def handler(self, target, app):
        begin = getattr(app, "_chord_begin", None)
        if begin is None:
            return False
        return begin(self.seq)

    def __repr__(self):
        return "<chord prefix %s>" % " ".join(self.seq)


# ---------------------------------------------------------------------------
# widget classes
# ---------------------------------------------------------------------------
def widget_action(id, keys=(), label=None, **kw):  # noqa: A002
    """Declare a method of a widget class as an action::

        @widget_action("list.down", keys=("DOWN",), label="@act.list.down")
        def act_down(self, app): ...

    The method stays an ordinary method. Keyword arguments are those of
    ``Action`` (``help``, ``group``, ``enabled``, ``checked``, ``menu``,
    ``priority``). The class's actions are collected through its MRO once
    (``class_actions``)."""
    if not valid_id(id):
        raise ValueError("not an action id: %r" % (id,))
    decl = dict(kw, id=id, keys=_keys_tuple(keys), label=label, scope="widget")
    Action(**dict(decl, handler=None))          # validate now, not at first use

    def mark(fn):
        fn._conui_action = decl
        return fn

    return mark


def collect(cls):
    """Class-creation hook (``Widget.__init_subclass__``): note a class that
    declares actions of its own. Cheap: one pass over the class body."""
    for obj in vars(cls).values():
        if getattr(obj, "_conui_action", None) is not None:
            if cls not in WIDGET_CLASSES:
                WIDGET_CLASSES.append(cls)
            break
    return cls


def class_actions(cls):
    """``{id: Action}`` of everything ``cls`` and its bases declare with
    ``widget_action``, base classes first. Built once per class.

    The handler is the attribute the *class* has under the declaring
    method's name, so a subclass that overrides the method changes the
    action, and ``name = None`` in a subclass removes it."""
    got = _CLASS_ACTIONS.get(cls)
    if got is not None:
        return got
    out = {}
    for klass in reversed(getattr(cls, "__mro__", (cls,))):
        for name, obj in list(vars(klass).items()):
            decl = getattr(obj, "_conui_action", None)
            if decl is None:
                if obj is None:
                    for aid, a in list(out.items()):    # removed by a subclass
                        if a.method == name:
                            del out[aid]
                continue
            fn = getattr(cls, name, None)
            if fn is None:
                continue
            for aid, a in list(out.items()):            # same method, new id
                if a.method == name and aid != decl["id"]:
                    del out[aid]
            out.pop(decl["id"], None)                   # redeclared: moves last
            out[decl["id"]] = Action(handler=fn, method=name, kind=klass, **decl)
    _CLASS_ACTIONS[cls] = out
    return out


def forget(cls=None):
    """Drop the collected actions of ``cls`` (all classes when None), for
    code that adds or patches action methods after the class was used."""
    if cls is None:
        _CLASS_ACTIONS.clear()
    else:
        for c in list(_CLASS_ACTIONS):
            if c is cls or (isinstance(c, type) and issubclass(c, cls)):
                del _CLASS_ACTIONS[c]
        collect(cls)
    for km in list(_KEYMAPS):
        km._changed()


def _kind_names(cls):
    """Names a ``"Kind:id"`` override may use for ``cls``, most derived
    first: the class names of the MRO and their ``kind`` strings."""
    names = []
    for c in getattr(cls, "__mro__", (cls,)):
        if c is object:
            continue
        names.append(c.__name__)
        k = vars(c).get("kind")
        if isinstance(k, str) and k:
            names.append(k)
    return names


# ---------------------------------------------------------------------------
# ActionRegistry
# ---------------------------------------------------------------------------
class ActionRegistry:
    """The actions of one application.

    Holds the app's own actions (global and fallback scope) and widget-scope
    actions the application adds for a widget class (``kind=``); the actions
    widget classes declare themselves are found through ``for_class``.
    ``version`` counts changes; ``on_change`` callables are called after
    each."""

    def __init__(self):
        self._own = {}          # id -> Action (global / fallback)
        self._kinds = {}        # class -> {id: Action} (widget scope, added)
        self.version = 0
        self.on_change = []

    def _changed(self):
        self.version += 1
        for fn in list(self.on_change):
            fn()

    # -- editing
    def add(self, action, handler=None, **kw):
        """Add (or replace) an action: ``add(Action(...))`` or
        ``add("app.save", handler, keys=("CTRL_S",), label="&Save")``.
        A ``scope="widget"`` action needs ``kind=`` (a widget class or a
        tuple of classes). Returns the action."""
        if not isinstance(action, Action):
            action = Action(action, handler, **kw)
        elif handler is not None or kw:
            raise TypeError("add(Action) takes no further arguments")
        if action.scope == "widget":
            kinds = action.kind
            if kinds is None:
                raise ValueError("a widget action needs kind= (the widget class)")
            if not isinstance(kinds, (tuple, list)):
                kinds = (kinds,)
            for k in kinds:
                self._kinds.setdefault(k, {})[action.id] = action
        else:
            self._own[action.id] = action
        self._changed()
        return action

    def remove(self, action_id):
        """Remove an action added to this registry. True when there was one."""
        hit = self._own.pop(action_id, None) is not None
        for table in self._kinds.values():
            hit = (table.pop(action_id, None) is not None) or hit
        if hit:
            self._changed()
        return hit

    # -- lookup
    def get(self, action_id, cls=None):
        """The action ``action_id``: one of the registry's own, else (with
        ``cls``) one of that widget class, else the first widget class that
        has it. None when unknown."""
        a = self._own.get(action_id)
        if a is not None:
            return a
        if cls is not None:
            return self._class_table(cls).get(action_id)
        for k in self.known_classes():
            a = self._class_table(k).get(action_id)
            if a is not None:
                return a
        return None

    def __contains__(self, action_id):
        return self.get(action_id) is not None

    def __iter__(self):
        """The registry's own actions: global, then fallback, by priority."""
        order = {"global": 0, "fallback": 1}
        acts = sorted(self._own.values(), key=lambda a: (order[a.scope], a.priority))
        return iter(acts)

    def __len__(self):
        return len(self._own)

    def by_scope(self, scope):
        """Own actions of one scope, by priority (stable)."""
        return sorted((a for a in self._own.values() if a.scope == scope),
                      key=lambda a: a.priority)

    def _class_table(self, cls):
        out = class_actions(cls)
        if self._kinds:
            merged = None
            for klass in reversed(getattr(cls, "__mro__", (cls,))):
                extra = self._kinds.get(klass)
                if extra:
                    if merged is None:
                        merged = dict(out)
                    for aid, a in extra.items():
                        merged.pop(aid, None)
                        merged[aid] = a
            if merged is not None:
                return merged
        return out

    def for_class(self, cls):
        """The widget actions of ``cls`` (a class, or an instance's class is
        used): declared through the MRO, plus those added with ``kind=`` for
        a class in it. Base classes first."""
        if not isinstance(cls, type):
            cls = type(cls)
        return list(self._class_table(cls).values())

    def known_classes(self):
        """Widget classes with actions: declared ones and ``kind=`` ones."""
        out = list(WIDGET_CLASSES)
        for k in self._kinds:
            if k not in out:
                out.append(k)
        return out

    def all(self, classes=None):
        """Own actions, then the widget actions of ``classes`` (default:
        every known class), one per id (the first wins)."""
        out = list(self)
        seen = {a.id for a in out}
        for cls in (self.known_classes() if classes is None else classes):
            for a in self.for_class(cls):
                if a.id not in seen:
                    seen.add(a.id)
                    out.append(a)
        return out

    def groups(self, actions=None):
        """``[(group, [actions])]`` in first-seen order."""
        order, table = [], {}
        for a in (self.all() if actions is None else actions):
            if a.group not in table:
                table[a.group] = []
                order.append(a.group)
            table[a.group].append(a)
        return [(g, table[g]) for g in order]


# ---------------------------------------------------------------------------
# Keymap
# ---------------------------------------------------------------------------
def _reachable(key, platform, kitty=False, extended=False):
    """False when ``platform``'s reader cannot report ``key`` (a heuristic
    over the decoders in ``keyboard.py`` / ``keyboard_win.py``). ``kitty``:
    the terminal speaks the kitty keyboard protocol and was asked for it
    (``keyboard.set_kitty_keys``; POSIX only). ``extended``:
    ``keyboard.set_extended_keys`` is on. A numeric-pad name counts as
    reported on Windows, where only ``keyboard.set_keypad_names`` is
    needed."""
    if key == "\x1c":
        # Ctrl+\ from a POSIX terminal, until it is named CTRL_BACKSLASH
        return not (extended or platform.startswith("win"))
    if len(key) == 1:
        return True
    parts = key.split("_")
    mods = []
    while len(parts) > 1 and parts[0] in _MODS:
        mods.append(parts.pop(0))
    rest = "_".join(parts)
    win = platform.startswith("win")
    kitty = kitty and not win
    if "META" in mods:
        return False
    if rest.startswith("KP_"):
        from .keynames import KEYPAD_KEYS       # here: this module loads alone
        # without kitty a POSIX terminal sends the same bytes as the main key
        return (win or kitty) and rest in KEYPAD_KEYS
    if not mods:
        return True
    if rest == "BACKSLASH":
        return mods == ["CTRL"] and (win or extended)
    if len(rest) == 1:
        # a printable base: Ctrl+letter and Alt+letter are all there is
        # (and with the kitty protocol Ctrl, Alt or both with any character)
        if kitty and mods in (["CTRL"], ["ALT"], ["CTRL", "ALT"]):
            return not (extended and key == "CTRL_\\")     # CTRL_BACKSLASH then
        if mods == ["CTRL", "SHIFT"] and rest in "0123456789":
            return extended and (win or kitty)
        if mods == ["CTRL"]:
            if win and rest in "0123456789":
                return True
            if not rest.isalpha() or not rest.isascii():
                return False
            if win:
                return True
            return rest.upper() not in ("H", "I", "J", "M")   # BACKSPACE TAB ENTER
        if mods == ["ALT"]:
            return rest.isalpha() or extended if win else True
        return False                    # Ctrl+Shift+P, Shift+a, Ctrl+Alt+x
    if kitty:
        return key != "SHIFT_BACKSPACE"         # reported as BACKSPACE
    if rest in ("TAB", "BACKTAB", "ESCAPE", "BACKSPACE"):
        return False if win else mods == ["ALT"]
    if rest == "ENTER":
        return True if win else mods == ["ALT"]
    return True                         # cursor, edit and function keys


class Keymap:
    """Which key runs which action.

    Layers, later ones win: the actions' default ``keys``; the legacy layer
    (``set_legacy``: what ``App`` folds in from ``quit_key``, ``SHORTCUTS``
    and the config file's ``keys`` block); the user's overrides
    (``load_overrides`` / ``bind``), by action id or ``"Kind:id"``.

    ``table(scope_or_class)`` is the lookup the dispatch uses: key string ->
    tuple of entries (actions by priority; a chord's leading keys map to an
    entry that makes the prefix pending). ``version`` counts changes."""

    CHORD_TIMEOUT = CHORD_TIMEOUT

    def __init__(self, registry=None, clock=None):
        self.registry = registry if registry is not None else ActionRegistry()
        self._legacy = {}       # id -> tuple of keys
        self._user = {}         # "id" | "Kind:id" -> tuple of keys
        self._kinded = False    # any "Kind:id" override
        self._tables = {}
        self.version = 0
        self.on_change = []
        self.clock = clock or time.monotonic
        #: Keys of a chord typed so far (``()`` when none is pending).
        self.pending = ()
        self.pending_at = 0.0
        self.registry.on_change.append(self._registry_changed)
        _KEYMAPS.add(self)

    # -- change tracking
    def _registry_changed(self):
        self._tables = {}
        self.version += 1
        for fn in list(self.on_change):
            fn()

    _changed = _registry_changed

    # -- layers
    def set_legacy(self, mapping):
        """Replace the legacy layer: ``{action id: key | keys | None}``
        (None or ``()`` = no key)."""
        new = {}
        for aid, keys in (mapping or {}).items():
            try:
                new[aid] = _keys_tuple(keys)
            except (ValueError, TypeError):
                # A legacy attribute holds whatever the application put
                # there: keep any single key name, drop the rest.
                if isinstance(keys, str):
                    keys = (keys,)
                new[aid] = tuple(k for k in (keys or ())
                                 if isinstance(k, str) and k and (k == " " or " " not in k))
        if new != self._legacy:
            self._legacy = new
            self._changed()

    def load_overrides(self, mapping, replace=True):
        """Take the user's overrides (the ``keys`` entry of an app's config
        block). Returns the entries that were ignored, as
        ``[(name, value, reason)]``: a bad name or a value that is not a
        key string, a list of them, or null. An id no action has (yet) is
        kept: the action may be added later."""
        bad = []
        new = {} if replace else dict(self._user)
        if mapping is None:
            mapping = {}
        if not isinstance(mapping, dict):
            return [("", mapping, "not a table")]
        for name, value in mapping.items():
            aid = name.rsplit(":", 1)[-1] if isinstance(name, str) else None
            if not aid or not valid_id(aid) or (":" in name and not name.split(":", 1)[0]):
                bad.append((name, value, "not an action id"))
                continue
            if isinstance(value, (list, tuple)) and not all(isinstance(v, str) for v in value):
                bad.append((name, value, "not a key string"))
                continue
            if not (value is None or isinstance(value, (str, list, tuple))):
                bad.append((name, value, "not a key string"))
                continue
            try:
                new[name] = _keys_tuple(value)
            except ValueError:
                bad.append((name, value, "not a key string"))
        if new != self._user:
            self._user = new
            self._kinded = any(":" in n for n in new)
            self._changed()
        return bad

    def overrides(self):
        """The user's overrides in the config shape: ``{name: "KEY" |
        ["KEY", ...] | None}`` (what ``load_overrides`` takes)."""
        out = {}
        for name, keys in self._user.items():
            out[name] = None if not keys else (keys[0] if len(keys) == 1 else list(keys))
        return out

    def bind(self, action_id, keys, kind=None):
        """Override the keys of an action (``kind``: for one widget class
        name only). ``keys``: a key string, a list of them, or None."""
        name = action_id if kind is None else "%s:%s" % (
            kind if isinstance(kind, str) else kind.__name__, action_id)
        if not valid_id(action_id):
            raise ValueError("not an action id: %r" % (action_id,))
        keys = _keys_tuple(keys)
        if self._user.get(name) != keys or name not in self._user:
            self._user[name] = keys
            self._kinded = any(":" in n for n in self._user)
            self._changed()

    def unbind(self, action_id, kind=None):
        """Leave the action with no key (an override of null)."""
        self.bind(action_id, None, kind)

    def reset(self, action_id=None, kind=None):
        """Drop the user's override of one action (all of them when None)."""
        if action_id is None:
            if self._user:
                self._user = {}
                self._kinded = False
                self._changed()
            return
        name = action_id if kind is None else "%s:%s" % (
            kind if isinstance(kind, str) else kind.__name__, action_id)
        if name in self._user:
            del self._user[name]
            self._kinded = any(":" in n for n in self._user)
            self._changed()

    # -- effective keys
    def _keys(self, a, cls, user=True):
        u = self._user
        if user and u:
            if cls is not None and self._kinded:
                for name in _kind_names(cls):
                    got = u.get(name + ":" + a.id)
                    if got is not None:
                        return got
            got = u.get(a.id)
            if got is not None:
                return got
        got = self._legacy.get(a.id)
        if got is not None:
            return got
        return a.keys

    def keys_for(self, action_id, cls=None):
        """The keys that run the action now (a tuple, empty when unbound or
        unknown). ``cls``: for that widget class (``"Kind:id"`` overrides)."""
        if cls is not None and not isinstance(cls, type):
            cls = type(cls)
        a = self.registry.get(action_id, cls)
        if a is None:
            return ()
        return self._keys(a, cls if a.scope == "widget" else None)

    def default_keys(self, action_id, cls=None):
        """The keys the action has without the user's overrides."""
        if cls is not None and not isinstance(cls, type):
            cls = type(cls)
        a = self.registry.get(action_id, cls)
        if a is None:
            return ()
        return self._keys(a, None, user=False)

    def is_overridden(self, action_id):
        """True when a user override names the action (any kind)."""
        return any(n == action_id or n.endswith(":" + action_id) for n in self._user)

    # -- tables
    def bindings(self, scope, cls=None):
        """``[(key string, action)]`` of one scope (``"widget"`` needs
        ``cls``), in the order the keys are tried."""
        if scope == "widget":
            # by priority; then the most derived class first (an action the
            # application added for a kind before the declared ones); then
            # the order of declaration
            mro = list(getattr(cls, "__mro__", (cls,)))
            acts = self.registry.for_class(cls)
            acts.sort(key=lambda a: (a.priority, mro.index(a.kind) if (
                a.method is not None and a.kind in mro) else -1))
            return [(k, a) for a in acts for k in self._keys(a, cls)]
        return [(k, a) for a in self.registry.by_scope(scope) for k in self._keys(a, None)]

    def table(self, key):
        """The dispatch table of ``"global"``, ``"fallback"`` or a widget
        class: ``{key string: (entry, ...)}``. A full chord is under its
        joined string; each leading part of a chord holds a prefix entry
        after the real actions of that key. Kept until something changes."""
        t = self._tables.get(key)
        if t is not None:
            return t
        if isinstance(key, str):
            scope, pairs = key, self.bindings(key)
        else:
            scope, pairs = "widget", self.bindings("widget", key)
        lists, starts = {}, {}
        for seq, a in pairs:
            lists.setdefault(seq, []).append(a)
            parts = split_keys(seq)
            for n in range(1, len(parts)):
                pre = parts[:n]
                cur = starts.get(pre)
                if cur is None or a.priority < cur.priority:
                    starts[pre] = _ChordStart(pre, a.priority, scope)
        for pre, start in starts.items():
            lists.setdefault(" ".join(pre), []).append(start)
        t = {k: tuple(v) for k, v in lists.items()}
        self._tables[key] = t
        return t

    def resolve(self, scope, cls, key):
        """The actions bound to ``key`` (a key or a whole chord string) in
        ``scope`` (``cls``: the widget class for ``"widget"``), in the order
        they are tried."""
        t = self.table(cls if scope == "widget" else scope)
        return [a for a in t.get(key, ()) if not isinstance(a, _ChordStart)]

    def ids_for(self, cls, key):
        """The ids of the actions ``key`` runs for widget class ``cls`` (or
        the scope ``"global"`` / ``"fallback"``), in the order they are
        tried. For code that handles keys without a widget of that class,
        such as the list inside a dialog: ``"list.down" in
        keymap.ids_for(ListBox, key)`` follows the user's bindings."""
        return tuple(a.id for a in self.table(cls).get(key, ()) if a.id is not None)

    def is_prefix(self, scope, cls, key):
        """True when ``key`` is the beginning of a longer chord there."""
        t = self.table(cls if scope == "widget" else scope)
        return any(isinstance(a, _ChordStart) for a in t.get(key, ()))

    # -- chords
    def begin(self, seq):
        """Make ``seq`` (a tuple of keys) the pending chord prefix."""
        self.pending = tuple(seq)
        self.pending_at = self.clock()

    def cancel(self):
        self.pending = ()

    def expired(self, now=None):
        """True when a prefix is pending for longer than ``CHORD_TIMEOUT``."""
        if not self.pending:
            return False
        now = self.clock() if now is None else now
        return now - self.pending_at > self.CHORD_TIMEOUT

    # -- reports
    def _scan(self, classes):
        yield "global", None, self.table("global")
        yield "fallback", None, self.table("fallback")
        for cls in (self.registry.known_classes() if classes is None else classes):
            yield "widget", cls, self.table(cls)

    def conflicts(self, classes=None):
        """Keys bound to two actions that can be live at once: two global
        (or two fallback) actions, or two actions of one widget class; a key
        that is both a binding and the start of a chord counts too. Returns
        ``[(key, scope, class or None, (action id, ...))]``, each set of
        ids once. ``classes``: the widget classes to look at (default: every
        class known to have actions)."""
        out, seen = [], set()
        for scope, cls, table in self._scan(classes):
            for key in sorted(table):
                entries = table[key]
                if len(entries) < 2:
                    continue
                ids = []
                for a in entries:
                    if isinstance(a, _ChordStart):
                        n = len(a.seq)
                        for seq, acts in table.items():
                            parts = split_keys(seq)
                            if len(parts) > n and parts[:n] == a.seq:
                                ids.extend(x.id for x in acts if not isinstance(x, _ChordStart))
                    else:
                        ids.append(a.id)
                uniq = tuple(dict.fromkeys(ids))
                if len(uniq) < 2:
                    continue
                mark = (key, scope, uniq)
                if mark in seen:
                    continue
                seen.add(mark)
                out.append((key, scope, cls, uniq))
        return out

    def unreachable(self, platform=None, classes=None, kitty=False, extended=False):
        """Bound keys the platform's reader cannot report, as ``[(key
        string, (action id, ...))]``. ``platform``: a ``sys.platform`` value
        (default: this one). ``kitty``: the terminal reports keys through
        the kitty protocol; ``extended``: ``keyboard.set_extended_keys`` is
        on. A heuristic, see ``_reachable``."""
        platform = sys.platform if platform is None else platform
        found = {}
        for _scope, _cls, table in self._scan(classes):
            for key, entries in table.items():
                ids = [a.id for a in entries if not isinstance(a, _ChordStart)]
                if not ids:
                    continue
                if all(_reachable(p, platform, kitty, extended) for p in split_keys(key)):
                    continue
                cur = found.setdefault(key, [])
                for i in ids:
                    if i not in cur:
                        cur.append(i)
        return [(k, tuple(v)) for k, v in sorted(found.items())]


#: The keymap ``Widget.run_key_action`` uses when there is no app (or the
#: app has none): the class defaults, no overrides.
DEFAULT_KEYMAP = Keymap()


def widget_table(cls, app=None):
    """The dispatch table of widget class ``cls`` under ``app``'s keymap
    (``DEFAULT_KEYMAP`` without one)."""
    km = getattr(app, "keymap", None)
    if not isinstance(km, Keymap):
        km = DEFAULT_KEYMAP
    return km.table(cls)
