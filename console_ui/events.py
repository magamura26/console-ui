"""
events.py — messages that bubble from a widget through its parents to the app.

A **message** says that something happened to a widget: its value changed,
it was activated, a row was selected, a field was submitted. The widget
emits it; the message then visits the widget itself, each of its parents
(innermost first) and finally the app. At every stop it is offered to

1. the handlers registered on that object with ``on(name, fn)``, in the
   order they were registered, then
2. a method ``on_<name>(self, msg, app)`` if the object's **class** defines
   one (an instance attribute of that name is not looked at: ``on_select``
   and friends on the built-in widgets are callbacks with another
   signature, and the message names are chosen not to clash with them).

``msg.stop()`` ends the trip after the current stop (the other handlers of
that same object still see it, as ``stopPropagation`` does in a browser).
Delivery is synchronous, on the thread that emits (the loop thread for
everything the built-in widgets emit). ``App.post_message(msg)`` queues a
message from another thread; it is delivered on the loop thread before the
next batch of input.

::

    from console_ui.events import Changed

    form = Flex(children=[...])            # any container
    form.on("changed", lambda msg, app: app.flash("%s.%s = %r"
            % (msg.sender.kind, msg.attr, msg.new)))

    class Editor(Flex):
        def on_submitted(self, msg, app):  # a SearchInput inside pressed ENTER
            self.run_query(msg.value)
            msg.stop()

Standard messages
-----------------
``Changed(sender, attr, old, new)``
    A watched attribute changed (``console_ui.reactive``): typing in a
    ``TextInput``, toggling a ``Checkbox``, moving a ``ListBox`` selection.
``Activated(sender, value)``
    Where ``on_activate`` fires (a ``Button`` press, ENTER on a ``Table`` /
    ``Tree`` row); ``value`` is what the callback receives (None for a
    button).
``Selected(sender, value)``
    Where ``on_select`` fires (the selection moved by the user).
``Submitted(sender, value)``
    ENTER in a ``SearchInput`` (where ``on_submit`` fires).
``FocusChanged(sender, old)``
    The focused widget changed (``sender`` is the new one, ``old`` the
    previous one, either may be None). Checked once per frame, before it is
    drawn, and only while something listens for ``"focus_changed"``.

The callbacks (``on_change``, ``on_select``, ``on_activate``, ``on_submit``)
are untouched: they fire where and when they did, once, before the message
is emitted.

The path from a widget to the app is ``App.path_of(widget)`` (the visible
children, as the focus ring sees them), and for a widget that is not
visible (a page of a ``Tabs`` that is not shown, the control inside a
``forms.FieldRow``, a child of a ``Flex`` that has not been laid out yet)
the structural walk :func:`all_children`. Paths are kept per widget and
checked link by link before they are used again.

This module imports only the standard library (``console_ui.app`` and
``console_ui.widgets`` are never imported at load time), so it loads without
the UI.
"""
import re
import weakref

__all__ = ["Message", "Changed", "Activated", "Selected", "Submitted",
           "FocusChanged", "message_class", "emit", "on", "off",
           "all_children", "path_for", "listening"]

#: name -> message class, filled by ``Message.__init_subclass__``.
MESSAGES = {}

# Names a message may not take: ``on_<name>`` would be an existing widget or
# app hook or callback with another signature.
_RESERVED = frozenset((
    "key", "click", "paste", "wheel", "drag", "release", "escape", "tick",
    "resize", "focus", "change", "select", "activate", "submit", "toggle",
    "cell", "enter", "leave", "hover", "mouse", "double_click", "progress",
    "error", "done", "step", "finish", "cancel", "dirty"))

# name -> number of listeners: handlers registered with ``on`` (widgets and
# apps alike), plus one per class that defines ``on_<name>`` (forever: a
# class does not go away). ``"*"`` counts handlers of every message. A name
# that is not here has nobody to deliver to: ``emit`` returns at once.
_live = {}

# The app ``emit`` delivers to when the caller does not pass one: the last
# ``App`` built or run (``note_app``), held weakly (an app that is gone is
# not kept alive by having been the last one).
def _current():
    return None

# Called with True / False whenever "somebody listens for Changed" flips
# (``console_ui.widgets`` keeps a module flag so that ``Widget.__setattr__``
# pays one global read while nobody does).
_flag_sinks = []
_watchers_live = [0]            # live ``reactive.watch`` handles


def _snake(name):
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name).lower()


class Message:
    """Base of every message. ``Message(sender, **data)``: each keyword
    becomes an attribute.

    ``name`` (class attribute) is what handlers subscribe to; a subclass
    that does not set it gets its class name in snake case
    (``FocusChanged`` -> ``"focus_changed"``). ``sender`` is the widget that
    emitted it (None for an app-level message). ``stopped`` is set by
    :meth:`stop`; ``handled`` is True once any handler or method saw it."""

    name = "message"
    stopped = False
    handled = False

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if "name" not in cls.__dict__:
            cls.name = _snake(cls.__name__)
        if cls.name in _RESERVED:
            raise ValueError("message name %r is reserved (on_%s is a widget "
                             "hook or callback)" % (cls.name, cls.name))
        MESSAGES[cls.name] = cls

    def __init__(self, sender=None, **data):
        self.sender = sender
        if data:
            self.__dict__.update(data)

    def stop(self):
        """End the trip after the current stop."""
        self.stopped = True

    def __repr__(self):
        extra = ", ".join("%s=%r" % kv for kv in sorted(self.__dict__.items())
                          if kv[0] not in ("sender", "stopped", "handled"))
        kind = getattr(self.sender, "kind", type(self.sender).__name__)
        return "<%s from %s%s>" % (self.name, kind, (" " + extra) if extra else "")


class Changed(Message):
    """A watched attribute of ``sender`` changed from ``old`` to ``new``
    (``old`` is None for a container changed in place, such as the checked
    set of a ``CheckList``)."""
    name = "changed"

    def __init__(self, sender, attr, old, new):
        self.sender = sender
        self.attr, self.old, self.new = attr, old, new


class Activated(Message):
    """``sender`` was activated; ``value`` is what ``on_activate`` gets."""
    name = "activated"

    def __init__(self, sender=None, value=None, **data):
        Message.__init__(self, sender, value=value, **data)


class Selected(Message):
    """The user moved the selection of ``sender``; ``value`` is what
    ``on_select`` gets (an index or a node)."""
    name = "selected"

    def __init__(self, sender=None, value=None, **data):
        Message.__init__(self, sender, value=value, **data)


class Submitted(Message):
    """``sender`` was submitted (ENTER); ``value`` is its text."""
    name = "submitted"

    def __init__(self, sender=None, value=None, **data):
        Message.__init__(self, sender, value=value, **data)


class FocusChanged(Message):
    """Focus moved to ``sender`` (None: nothing focused) from ``old``."""
    name = "focus_changed"

    def __init__(self, sender=None, old=None, **data):
        Message.__init__(self, sender, old=old, **data)


def message_class(name):
    """The message class registered under ``name``, or None."""
    return MESSAGES.get(name)


# ---------------------------------------------------------------------------
# listeners
# ---------------------------------------------------------------------------
def _flag():
    return bool(_watchers_live[0] or "changed" in _live or "*" in _live)


def _count(name, d):
    was = _flag()
    n = _live.get(name, 0) + d
    if n > 0:
        _live[name] = n
    else:
        _live.pop(name, None)
    now = _flag()
    if now != was:
        for sink in _flag_sinks:
            sink(now)


def _refresh_flag():
    now = _flag()
    for sink in _flag_sinks:
        sink(now)


def listening(name):
    """Does anything listen for messages called ``name`` (a handler, a
    class method ``on_<name>``, or a ``"*"`` handler)?"""
    return name in _live or "*" in _live


def on(obj, name, fn):
    """Register ``fn(msg, app)`` for messages called ``name`` reaching
    ``obj`` (a widget or an app); ``"*"`` receives every message. Returns
    ``fn`` (so it works as a decorator through ``functools.partial``)."""
    if not callable(fn):
        raise TypeError("handler must be callable")
    d = obj.__dict__.get("_msg_handlers")
    if d is None:
        d = {}
        object.__setattr__(obj, "_msg_handlers", d)
    # copy on write: a handler that registers another one during delivery
    # does not change the list being walked
    d[name] = d.get(name, ()) + (fn,)
    _count(name, 1)
    return fn


def off(obj, name, fn=None):
    """Remove handler ``fn`` (every handler of ``name`` when ``fn`` is
    None) from ``obj``. True when something was removed."""
    d = obj.__dict__.get("_msg_handlers")
    if not d or name not in d:
        return False
    hs = d[name]
    if fn is None:
        keep = ()
    else:
        keep = list(hs)
        for i, h in enumerate(keep):
            if h is fn or h == fn:
                del keep[i]
                break
        keep = tuple(keep)
    gone = len(hs) - len(keep)
    if keep:
        d[name] = keep
    else:
        del d[name]
    for _ in range(gone):
        _count(name, -1)
    return gone > 0


def collect(cls):
    """Class-creation hook (``Widget.__init_subclass__``): count the
    ``on_<name>`` methods the class body defines as listeners."""
    for attr, obj in vars(cls).items():
        if attr.startswith("on_") and callable(obj) and attr != "on_":
            _count(attr[3:], 1)
    return cls


_apps_seen = set()


def note_app(app):
    """``App.__init__`` / ``run``: make ``app`` the one messages go to when
    no app is passed, and count the ``on_<name>`` methods of its class."""
    global _current
    try:
        _current = weakref.ref(app)
    except TypeError:
        _current = lambda: app      # noqa: E731 - an object without weakref support
    cls = type(app)
    if cls not in _apps_seen:
        _apps_seen.add(cls)
        for klass in cls.__mro__:
            if klass.__name__ == "App" and klass.__module__.endswith("console_ui.app"):
                break
            for attr, obj in vars(klass).items():
                if attr.startswith("on_") and callable(obj):
                    if attr[3:] in MESSAGES or attr[3:] not in _RESERVED:
                        _count(attr[3:], 1)


def current_app():
    """The app messages go to by default (the last one built or run)."""
    return _current()


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------
def _is_widget(obj):
    try:
        from .widgets import Widget
    except Exception:  # noqa: BLE001
        return hasattr(obj, "draw") and hasattr(obj, "on_key")
    return isinstance(obj, Widget)


def all_children(w):
    """Every child widget ``w`` owns, shown or not: the class's own
    ``all_children()`` when it has one, else its visible ``children()``
    plus the pages of a ``Tabs`` (``pages``: ``[(title, [widgets])]``), a
    ``body`` list (``Flex``, ``Grid``, ``Collapsible``, ``ScrollView``) and
    the ``first`` / ``second`` / ``control`` widgets (``SplitPane``,
    ``forms.FieldRow``)."""
    cls = type(w)
    hook = getattr(cls, "all_children", None)
    if callable(hook):
        return tuple(hook(w) or ())
    out, seen = [], set()

    def add(c):
        if c is not None and id(c) not in seen and c is not w and _is_widget(c):
            seen.add(id(c))
            out.append(c)

    kids = getattr(cls, "children", None)
    if callable(kids):
        for c in kids(w) or ():
            add(c)
    d = getattr(w, "__dict__", {})
    pages = d.get("pages")
    if isinstance(pages, list):
        for pg in pages:
            if isinstance(pg, (tuple, list)) and len(pg) == 2 and isinstance(pg[1], (list, tuple)):
                for c in pg[1]:
                    add(c)
    body = d.get("body")
    if isinstance(body, (list, tuple)):
        for c in body:
            add(c)
    for attr in ("first", "second", "control"):
        add(d.get(attr))
    return tuple(out)


def _children_of(w):
    hook = getattr(type(w), "children", None)
    if not callable(hook):
        return ()
    return hook(w) or ()


def _owns(parent, child):
    kids = _children_of(parent)
    for c in kids:
        if c is child:
            return True
    for c in all_children(parent):
        if c is child:
            return True
    return False


def _deep_path(app, w):
    """``(w, parent, ..., top)`` through :func:`all_children`, or None."""
    seen = set()

    def find(node, depth):
        if id(node) in seen or depth > 64:
            return None
        seen.add(id(node))
        for c in all_children(node):
            if c is w:
                return (w, node)
            got = find(c, depth + 1)
            if got is not None:
                return got + (node,)
        return None

    for top in app.widgets:
        if top is w:
            return (w,)
        got = find(top, 0)
        if got is not None:
            return got
    return None


def _valid(app, path):
    i = len(path) - 1
    top = path[i]
    for t in app.widgets:
        if t is top:
            break
    else:
        return False
    while i:
        parent = path[i]
        i -= 1
        child = path[i]
        hook = getattr(type(parent), "children", None)
        kids = hook(parent) if hook is not None else None
        if not kids or child not in kids:   # ``in``: identity first
            for c in all_children(parent):
                if c is child:
                    break
            else:
                return False
    return True


_PATH_CAP = 512


def path_for(app, w):
    """``(w, parent, ..., outermost)``: where a message from ``w`` travels
    before it reaches ``app``. ``(w,)`` for a widget the app does not hold.
    Kept per widget; a kept path is checked link by link (each parent still
    holds the child, the outermost is still in ``app.widgets``) before it is
    used, so a child list changed in place is seen at once. (A ``Flex`` or
    ``Grid`` answers with the children its last layout let in, so there a
    change shows from the next frame on.)"""
    cache = app.__dict__.get("_msg_paths")
    if cache is None:
        cache = {}
        app.__dict__["_msg_paths"] = cache
    p = cache.get(id(w))
    if p is not None and p[0] is w and _valid(app, p):
        return p
    return _find_path(app, w, cache)


def _find_path(app, w, cache):
    path_of = getattr(app, "path_of", None)
    p = path_of(w) if path_of is not None else (w,)
    if len(p) < 2:
        p = _deep_path(app, w) or (w,)
    if len(p) > 1 or any(t is w for t in app.widgets):
        if len(cache) >= _PATH_CAP:
            cache.clear()
        cache[id(w)] = p
    return p


# ---------------------------------------------------------------------------
# delivery
# ---------------------------------------------------------------------------
def _visit(node, msg, name, meth, app):
    d = getattr(node, "__dict__", None)
    hs = d.get("_msg_handlers") if d else None
    if hs:
        for fn in hs.get(name, ()):
            msg.handled = True
            fn(msg, app)
        for fn in hs.get("*", ()):
            msg.handled = True
            fn(msg, app)
    m = getattr(type(node), meth, None)
    if m is not None:
        msg.handled = True
        m(node, msg, app)


def make(msg, sender=None, **data):
    """A message object from a message or a name (an unknown name gives a
    plain ``Message`` with that ``name``)."""
    if isinstance(msg, Message):
        return msg
    cls = MESSAGES.get(msg)
    if cls is not None:
        return cls(sender, **data)
    name = str(msg)
    if name in _RESERVED:
        raise ValueError("message name %r is reserved" % name)
    m = Message(sender, **data)
    m.name = name
    return m


def emit(sender, msg, app=None, **data):
    """Deliver ``msg`` (a ``Message`` or a message name plus keyword data)
    from ``sender``: to ``sender``, each of its parents, then ``app`` (the
    current app when None). Returns the message, or None when only a name
    was given and nothing listens for it (the message is not built)."""
    if msg.__class__ is str:
        name = msg
        if name not in _live and "*" not in _live:
            return None             # nobody listens: not even built
        msg = make(name, sender, **data)
    else:
        name = msg.name
        if name not in _live and "*" not in _live:
            return msg
    if app is None:
        app = _current()
    deliver(sender, msg, app)
    return msg


def deliver(sender, msg, app):
    """The trip itself (no "anybody listening" check)."""
    name = msg.name
    meth = "on_" + name
    if sender is not None:
        path = None
        if app is not None:
            cache = getattr(app, "__dict__", {}).get("_msg_paths")
            if cache is not None:
                path = cache.get(id(sender))
                if path is not None and (path[0] is not sender
                                         or not _valid(app, path)):
                    path = None
            if path is None:
                if getattr(app, "widgets", None) is not None:
                    path = path_for(app, sender)
                else:
                    path = (sender,)
        else:
            path = (sender,)
        for node in path:
            d = node.__dict__
            hs = d.get("_msg_handlers") if d else None
            if hs or getattr(type(node), meth, None) is not None:
                _visit(node, msg, name, meth, app)
                if msg.stopped:
                    return msg
    if app is not None:
        _visit(app, msg, name, meth, app)
    return msg
