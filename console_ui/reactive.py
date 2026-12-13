"""
reactive.py — watchable attributes.

A class names the attributes whose changes others may want to hear about:

    class Counter(Widget):
        count = reactive(0)          # class default 0, watched
        watched = ("label",)         # a plain attribute, watched as well

Each class gets ``_WATCHED``, a frozenset of those names (its bases'
included). Assigning a new value to one of them (``Widget.__setattr__``
already compares old and new: the hook sits inside that "value changed"
branch)

1. calls the watchers registered with :func:`watch` on that object, and
2. on a widget, emits ``events.Changed(sender, attr, old, new)``, which
   bubbles to the parents and the app (``console_ui.events``).

While nothing in the process listens for ``Changed`` and no watcher exists,
the hook costs one global read per changed attribute; then one frozenset
membership test.

The built-in widgets watch their value: ``TextInput.value`` (and its
subclasses), ``TextArea.text``, ``Checkbox.checked``, ``Toggle.on``,
``RadioGroup.sel``, ``Select.sel``, ``ListBox.sel``, ``Slider.value``,
``SpinBox.value``, ``DatePicker.date``, ``MaskedInput.value``,
``CheckList.checked``, ``CheckTable.checked_rows``. Where a value changes in place
(the lines of a ``TextArea``, the checked set of a ``CheckList``) the widget
calls ``Widget.notify_changed(attr)`` itself; ``Changed.old`` is None then.
Callbacks (``on_change``, ``on_select``) are untouched.

Objects that are not widgets inherit :class:`Watchable` to get the same
hook (watchers only: they have no parents to bubble to).

:class:`ChangeTracker` gives a container "unsaved changes" with one line:
``ChangeTracker(form, app, on_dirty=...)``, then ``dirty``,
``changed_fields()``, ``reset()`` after a save, ``revert()``.

``watch(obj, attr, fn)`` -> handle. ``fn(obj, attr, old, new)`` is called
after every change; ``handle.cancel()`` stops it. Watching an attribute the
class did not declare declares it (quietly: watchers are called, no
``Changed`` message, ``ChangeTracker`` ignores it).

This module imports only ``console_ui.events`` and the standard library.
"""
from . import events as _events

__all__ = ["reactive", "watch", "Watchable", "WatchHandle", "watched_attrs",
           "ChangeTracker", "Field", "UNSET"]

#: "no value": the attribute was not set before (a constructor's first
#: assignment, which is never reported).
UNSET = object()


class reactive:
    """Class-level marker: ``name = reactive(default, watch=True)``. The
    class creation hook replaces it by ``default`` (a plain class attribute:
    no descriptor, reads cost nothing) and adds ``name`` to ``_WATCHED``.
    ``watch=False``: watchers are called but no ``Changed`` message is
    emitted (and ``ChangeTracker`` does not track it)."""

    __slots__ = ("default", "watch")

    def __init__(self, default=None, watch=True):
        self.default = default
        self.watch = bool(watch)

    def __repr__(self):
        return "reactive(%r%s)" % (self.default, "" if self.watch else ", watch=False")


def collect(cls):
    """Class-creation hook (``Widget`` and ``Watchable`` subclasses): build
    ``cls._WATCHED`` / ``cls._QUIET`` from the bases, ``watched = (...)``
    and the ``reactive`` markers of the class body."""
    watched, quiet = set(), set()
    for base in cls.__bases__:
        watched |= getattr(base, "_WATCHED", frozenset())
        quiet |= getattr(base, "_QUIET", frozenset())
    decl = cls.__dict__.get("watched")
    if decl:
        names = (decl,) if isinstance(decl, str) else tuple(decl)
        watched.update(names)
        quiet.difference_update(names)
    for name, val in list(cls.__dict__.items()):
        if isinstance(val, reactive):
            setattr(cls, name, val.default)
            watched.add(name)
            if val.watch:
                quiet.discard(name)
            else:
                quiet.add(name)
    cls._WATCHED = frozenset(watched)
    cls._QUIET = frozenset(quiet)
    return cls


def watched_attrs(obj):
    """The attributes of ``obj`` that emit ``Changed`` (watched, not quiet),
    in name order."""
    cls = type(obj)
    return sorted(getattr(cls, "_WATCHED", frozenset()) - getattr(cls, "_QUIET", frozenset()))


def old_value(obj, name):
    """What ``obj.name`` reads before a first instance assignment: the
    class default, or a property's current value. UNSET when there is
    none (or it cannot be read)."""
    cdef = getattr(type(obj), name, UNSET)
    if cdef is UNSET:
        return UNSET
    get = getattr(type(cdef), "__get__", None)
    if get is None:
        return cdef
    if callable(cdef) and not isinstance(cdef, property):
        return UNSET                    # a method shadowed by an instance attribute
    try:
        return get(cdef, obj, type(obj))
    except Exception:  # noqa: BLE001 - a getter that needs state not set yet
        return UNSET


def fire(obj, name, old, new, app=None, force=False, bubble=True):
    """A watched attribute changed: call the watchers, then (a widget,
    ``bubble``, not quiet) emit ``Changed``. Without ``force`` nothing
    happens when ``old`` is UNSET or equal to ``new``."""
    if not force:
        if old is UNSET or old is new:
            return
        try:
            if old == new:
                return
        except Exception:  # noqa: BLE001
            pass
    elif old is UNSET:
        old = None
    ws = obj.__dict__.get("_watchers")
    if ws:
        for h in ws.get(name, ()):
            h.fn(obj, name, old, new)
    if bubble and name not in type(obj)._QUIET:
        live = _events._live
        if "changed" in live or "*" in live:
            _events.emit(obj, _events.Changed(obj, name, old, new), app)


class WatchHandle:
    """What :func:`watch` returns: ``cancel()`` stops the calls."""

    __slots__ = ("obj", "attr", "fn", "active")

    def __init__(self, obj, attr, fn):
        self.obj, self.attr, self.fn, self.active = obj, attr, fn, True

    def cancel(self):
        """Stop calling ``fn``. True the first time."""
        if not self.active:
            return False
        self.active = False
        ws = self.obj.__dict__.get("_watchers") or {}
        hs = ws.get(self.attr, ())
        keep = tuple(h for h in hs if h is not self)
        if keep:
            ws[self.attr] = keep
        else:
            ws.pop(self.attr, None)
        _events._watchers_live[0] -= 1
        _events._refresh_flag()
        return True

    def __repr__(self):
        return "<WatchHandle %s.%s%s>" % (type(self.obj).__name__, self.attr,
                                          "" if self.active else " cancelled")


def _declare_quiet(cls, attr):
    """Make ``attr`` watched (quietly) on ``cls`` and its subclasses."""
    todo = [cls]
    while todo:
        c = todo.pop()
        if attr not in c.__dict__.get("_WATCHED", frozenset()):
            c._WATCHED = frozenset(getattr(c, "_WATCHED", frozenset()) | {attr})
            c._QUIET = frozenset(getattr(c, "_QUIET", frozenset()) | {attr})
        todo.extend(c.__subclasses__())


def watch(obj, attr, fn):
    """Call ``fn(obj, attr, old, new)`` after each change of ``obj.attr``
    (an assignment of a different value, or a ``notify_changed``). Works on
    widgets and on ``Watchable`` objects. Returns a :class:`WatchHandle`."""
    if not callable(fn):
        raise TypeError("watcher must be callable")
    cls = type(obj)
    if not hasattr(cls, "_WATCHED"):
        raise TypeError("%s is not watchable (subclass Widget or "
                        "reactive.Watchable)" % cls.__name__)
    if attr not in cls._WATCHED:
        _declare_quiet(cls, attr)
    h = WatchHandle(obj, attr, fn)
    ws = obj.__dict__.get("_watchers")
    if ws is None:
        ws = {}
        object.__setattr__(obj, "_watchers", ws)
    ws[attr] = ws.get(attr, ()) + (h,)
    _events._watchers_live[0] += 1
    _events._refresh_flag()
    return h


class Watchable:
    """Mixin for objects that are not widgets: ``reactive(...)`` markers and
    ``watched = (...)`` work as on a widget, and :func:`watch` calls the
    watchers after each change. No ``Changed`` message (a model has no
    parents); a watcher can emit one from a widget if it wants."""

    _WATCHED = frozenset()
    _QUIET = frozenset()

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        collect(cls)

    def __setattr__(self, name, value):
        if name in type(self)._WATCHED:
            old = self.__dict__.get(name, UNSET)
            if old is UNSET:
                old = old_value(self, name)
            object.__setattr__(self, name, value)
            fire(self, name, old, value, bubble=False)
            return
        object.__setattr__(self, name, value)

    def notify_changed(self, attr, old=None):
        """Say that ``attr`` changed in place (a list appended to)."""
        fire(self, attr, old, getattr(self, attr), force=True, bubble=False)


# ---------------------------------------------------------------------------
# ChangeTracker
# ---------------------------------------------------------------------------
class Field(tuple):
    """One changed value of a :class:`ChangeTracker`: ``(widget, attr, old,
    new, name)``. ``name`` is the widget's ``name``, else the ``field_id``
    of the ``forms.FieldRow`` that holds it, else None."""

    __slots__ = ()

    def __new__(cls, widget, attr, old, new, name):
        return tuple.__new__(cls, (widget, attr, old, new, name))

    widget = property(lambda self: self[0])
    attr = property(lambda self: self[1])
    old = property(lambda self: self[2])
    new = property(lambda self: self[3])
    name = property(lambda self: self[4])

    def __repr__(self):
        return "Field(%s.%s: %r -> %r)" % (self[4] or type(self[0]).__name__,
                                          self[1], self[2], self[3])


def _copy(v):
    """A snapshot that later in-place changes do not reach."""
    if isinstance(v, (set, frozenset)):
        return frozenset(v)
    if isinstance(v, list):
        return list(v)
    if isinstance(v, dict):
        return dict(v)
    return v


def _same(a, b):
    if a is b:
        return True
    try:
        return bool(a == b)
    except Exception:  # noqa: BLE001
        return False


class ChangeTracker:
    """"Unsaved changes" for everything under a container, with no wiring
    per field.

    ``ChangeTracker(container, app=None, on_dirty=None)`` snapshots every
    watched value (``reactive.watched_attrs``) of the widgets under
    ``container`` (all of them: pages of a ``Tabs`` that are not shown, the
    controls of ``forms.FieldRow``, ``Flex`` / ``Grid`` bodies) and listens
    for ``events.Changed`` at the container. ``dirty`` is True while any
    value differs from its snapshot: typing a field back to what it was
    (or undoing) clears it again. ``on_dirty(dirty)`` is called whenever
    ``dirty`` flips (and ``app.invalidate()``, when there is an app, so a
    title or status line that shows it is painted).

    ``changed_fields()`` lists the values that differ (:class:`Field`),
    ``reset()`` takes a new snapshot (after a Save), ``revert()`` puts the
    snapshot values back (where the attribute can be assigned),
    ``check()`` compares everything again (after changes made while the
    container was not on the page), ``detach()`` stops listening.

    A widget added under the container after the snapshot is tracked from
    its first change on, with the value before that change as its
    original."""

    def __init__(self, container, app=None, on_dirty=None):
        self.container = container
        self.app = app
        self.on_dirty = on_dirty
        self._orig = {}             # (id(w), attr) -> [w, attr, snapshot, name]
        self._diff = {}             # (id(w), attr) -> True, in change order
        self._dirty = False
        self._attached = True
        self.reset()
        container.on("changed", self._changed)

    # -- what is under the container --------------------------------------
    def _walk(self):
        out, seen = [], set()

        def go(w, owner, depth):
            if id(w) in seen or depth > 64:
                return
            seen.add(id(w))
            out.append((w, owner))
            for c in _events.all_children(w):
                go(c, w, depth + 1)

        go(self.container, None, 0)
        return out

    @staticmethod
    def _name(w, owner):
        name = getattr(w, "name", None)
        if name:
            return name
        if owner is not None and owner.__dict__.get("control") is w:
            return getattr(owner, "field_id", None) or getattr(owner, "name", None)
        return None

    def reset(self):
        """Take a new snapshot of every watched value (after a Save): not
        dirty any more."""
        orig = {}
        for w, owner in self._walk():
            attrs = watched_attrs(w)
            if not attrs:
                continue
            name = self._name(w, owner)
            for a in attrs:
                try:
                    v = getattr(w, a)
                except Exception:  # noqa: BLE001
                    continue
                orig[(id(w), a)] = [w, a, _copy(v), name]
        self._orig = orig
        self._diff = {}
        self._set_dirty(False)

    def revert(self):
        """Assign the snapshot values back (a value that cannot be assigned,
        such as a ``CheckTable``'s ``checked_rows``, stays). Returns the
        number of values put back."""
        n = 0
        for key in list(self._diff):
            ent = self._orig.get(key)
            if ent is None:
                continue
            w, a, v = ent[0], ent[1], ent[2]
            if isinstance(v, frozenset) and isinstance(getattr(w, a, None), set):
                v = set(v)
            elif isinstance(v, (list, dict)):
                v = _copy(v)
            try:
                setattr(w, a, v)
            except Exception:  # noqa: BLE001
                continue
            n += 1
            self._recheck(key)
        return n

    def check(self):
        """Compare every tracked value with its snapshot now: for changes no
        ``Changed`` reached the container with (made while the container
        was not on the app's page, or to attributes changed in place
        without ``notify_changed``). Returns ``dirty``."""
        for key in list(self._orig):
            self._recheck(key)
        self._set_dirty(bool(self._diff))
        return self._dirty

    def detach(self):
        """Stop listening (the snapshot stays readable)."""
        if self._attached:
            self._attached = False
            self.container.off("changed", self._changed)

    # -- state ---------------------------------------------------------------
    @property
    def dirty(self):
        """True while a watched value under the container differs from the
        snapshot."""
        return self._dirty

    def changed_fields(self):
        """The values that differ from the snapshot, in the order of the
        widget tree (widgets added later last): a list of :class:`Field`."""
        out = []
        for key, ent in self._orig.items():
            if key in self._diff:
                w, a, v, name = ent
                out.append(Field(w, a, v, getattr(w, a, None), name))
        return out

    # -- events --------------------------------------------------------------
    def _set_dirty(self, flag):
        flag = bool(flag)
        if flag == self._dirty:
            return
        self._dirty = flag
        if self.on_dirty is not None:
            self.on_dirty(flag)
        inv = getattr(self.app, "invalidate", None)
        if inv is not None:
            inv()

    def _recheck(self, key):
        ent = self._orig.get(key)
        if ent is None:
            return
        w, a = ent[0], ent[1]
        try:
            now = getattr(w, a)
        except Exception:  # noqa: BLE001
            now = _UNREADABLE
        if _same(now, ent[2]):
            self._diff.pop(key, None)
        else:
            self._diff[key] = True
        self._set_dirty(bool(self._diff))

    def _changed(self, msg, app):
        w, attr = msg.sender, msg.attr
        if attr in getattr(type(w), "_QUIET", ()):
            return
        key = (id(w), attr)
        ent = self._orig.get(key)
        if ent is None or ent[0] is not w:
            # not there at the snapshot: what it held before this change is
            # its original (unknown for a change in place: always differs)
            base = _copy(msg.old) if msg.old is not None else _UNREADABLE
            self._orig[key] = [w, attr, base, getattr(w, "name", None) or None]
        self._recheck(key)


_UNREADABLE = object()
