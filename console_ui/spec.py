"""
spec.py — a page as plain JSON data.

The widget half of the protocol lives in :mod:`console_ui.widgets`: ``PROPS``
declares a class's constructor contract, ``Widget.to_spec()`` renders one
instance as a dict, ``Widget.from_spec()`` builds it back and ``REGISTRY`` maps
a ``kind`` string to its class. This module is the page half: it wraps a list
of widget specs in a page document, writes/reads it as JSON, and turns it back
into live widgets.

    from console_ui import spec
    from console_ui.widgets import Label, Button

    doc = spec.dump_page([Label(2, 2, "Hello"), Button(2, 4, "&Quit")],
                         title="Home", size=(100, 34))
    json.dump(doc, open("home.json", "w"), indent=2)

    widgets = spec.load_page("home.json", actions={"quit": lambda a: a.quit()})

The document shape is documented in ``docs/spec-format.md``; in short::

    {"title": str, "size": [cols, rows], "chrome": {...},
     "menubar": [...], "widgets": [<widget spec>, ...]}

Only ``widgets`` is always present — the four page-level keys are omitted when
they are None, so a minimal page is ``{"widgets": []}``.

Nothing in the runtime imports this module; it exists for tooling (the page
designer in ``console_ui.designer``, a page stored next to a config file) and
for ``pages.Page.from_spec``.
"""
import difflib
import importlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

from .widgets import REGISTRY, Widget, register

#: The page-level keys this module writes, in the order ``dump_page`` emits
#: them. A loader ignores any other key, so an application may carry its own.
PAGE_KEYS = ("title", "size", "chrome", "menubar", "widgets")


class SpecError(ValueError):
    """A page spec is malformed: a bad document shape, a widget entry that is
    not a dict, or a ``kind`` no module has registered.

    Subclasses ``ValueError`` (the failure style ``themes.load_theme`` already
    uses), so ``except ValueError`` keeps working and ``except SpecError``
    catches only spec problems.
    """


# ---------------------------------------------------------------------------
# widget plugin discovery
# ---------------------------------------------------------------------------
#: Entry-point group a package publishes widget kinds under.
ENTRY_POINT_GROUP = "console_ui.widgets"
#: Environment variable listing extra widget modules (comma / semicolon list).
ENV_VAR = "CONUI_WIDGETS"

#: ``[(source, message), ...]`` for every plugin that failed to load, so a
#: loader error can say why a kind is missing. Cleared by ``discover(force=True)``.
PLUGIN_ERRORS = []
_discovered = False


def _load_object(ref):
    """Resolve one plugin reference to a Python object.

    ``pkg.module`` imports a module; ``pkg.module:attr`` (the entry-point
    syntax) returns that attribute; anything ending in ``.py`` or containing a
    path separator is loaded from that file."""
    is_path = ref.endswith(".py") or "/" in ref or "\\" in ref
    if is_path:
        mod, attr = ref, ""                  # may hold a drive colon
    else:
        mod, _, attr = ref.partition(":")
    if is_path:
        name = "conui_plugin_" + re.sub(r"\W", "_", os.path.abspath(mod))
        sp = importlib.util.spec_from_file_location(name, mod)
        if sp is None or sp.loader is None:
            raise ImportError("cannot load %s" % mod)
        module = importlib.util.module_from_spec(sp)
        sys.modules[name] = module
        sp.loader.exec_module(module)
    else:
        module = importlib.import_module(mod)
    obj = module
    for part in filter(None, attr.split(".")):
        obj = getattr(obj, part)
    return obj


def _install(obj):
    """Make a loaded plugin object register its kinds: a module has already
    done so through ``@register`` on import; a ``Widget`` subclass (or a
    sequence of them) is registered here; any other callable is called with
    the ``REGISTRY`` dict."""
    if isinstance(obj, type) and issubclass(obj, Widget):
        register(obj)
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            _install(item)
    elif callable(obj) and not isinstance(obj, type):
        obj(REGISTRY)


def _entry_points():
    from importlib import metadata
    eps = metadata.entry_points()
    if hasattr(eps, "select"):                       # Python 3.10+
        return list(eps.select(group=ENTRY_POINT_GROUP))
    return list(eps.get(ENTRY_POINT_GROUP, ()))      # 3.9: dict of lists


def discover(force=False, env=None):
    """Load widget plugins into ``REGISTRY``; returns the number loaded.

    Two sources, both optional: modules listed in ``$CONUI_WIDGETS``
    (comma or semicolon separated; ``pkg.mod``, ``pkg.mod:attr`` or a path to
    a ``.py`` file) and packages that publish an entry point in the
    ``console_ui.widgets`` group. A plugin module registers its widgets with
    ``@widgets.register`` as usual; an entry point may instead name a
    ``Widget`` subclass, a list of them, or a callable taking ``REGISTRY``.

    A plugin that fails to load never stops the others or the caller: the
    failure goes to ``PLUGIN_ERRORS`` and into the "unknown widget kind"
    message. Runs once per process unless ``force`` (``spec._class_for``
    calls it the first time a kind is missing, so a spec using a plugin kind
    loads without any setup)."""
    global _discovered
    if _discovered and not force:
        return 0
    _discovered = True
    if force:
        del PLUGIN_ERRORS[:]
    env = os.environ if env is None else env
    loaded = 0
    jobs = [(ref.strip(), None) for ref in re.split(r"[,;]", env.get(ENV_VAR) or "")
            if ref.strip()]
    try:
        jobs += [(ep.name + " (" + ep.value + ")", ep) for ep in _entry_points()]
    except Exception as e:  # noqa: BLE001 - a broken metadata dir is not fatal
        PLUGIN_ERRORS.append(("entry points", "%s: %s" % (type(e).__name__, e)))
    for label, ep in jobs:
        try:
            _install(ep.load() if ep is not None else _load_object(label))
            loaded += 1
        except Exception as e:  # noqa: BLE001
            PLUGIN_ERRORS.append((label, "%s: %s" % (type(e).__name__, e)))
    return loaded


# ---------------------------------------------------------------------------
# dump
# ---------------------------------------------------------------------------
def _plain(v):
    """Tuples -> lists, recursively, so a dumped document compares equal to
    the same document after a JSON round trip (JSON has no tuple)."""
    if isinstance(v, (list, tuple)):
        return [_plain(i) for i in v]
    if isinstance(v, dict):
        return {k: _plain(i) for k, i in v.items()}
    return v


def dump_page(widgets, title=None, size=None, menubar=None, chrome=None):
    """The page document for *widgets* as a plain dict.

    ``widgets`` is an iterable of top-level :class:`~console_ui.widgets.Widget`
    instances (a container's children ride along inside its own spec, so pass
    only what ``App.add`` would get). Each is rendered with ``to_spec()``.

    The four page-level arguments are stored as handed over, with tuples
    normalised to lists, and **omitted entirely when None** — a key that is
    present is a key the page means:

    ``title``   window/page caption (str).
    ``size``    minimum terminal size hint, ``(cols, rows)`` -> ``[cols, rows]``.
    ``menubar`` opaque menu data. Menus have no spec protocol of their own yet
                (see ``docs/spec-format.md``), so whatever is passed is stored
                verbatim; a live ``App.menubar`` holds callables and is *not*
                JSON-safe, so pass data, not a built menubar.
    ``chrome``  opaque dict of desktop-chrome flags (``zebra``/``shadows``/
                ``dotted``/``theme``); the loader does not apply it either.

    The result is JSON-safe as long as every widget's props are (they are for
    every registered kind — ``tests/test_conui_spec.py`` enforces it).
    """
    out = {}
    if title is not None:
        out["title"] = title
    if size is not None:
        out["size"] = _plain(size)
    if chrome is not None:
        out["chrome"] = _plain(chrome)
    if menubar is not None:
        out["menubar"] = _plain(menubar)
    specs = []
    for i, w in enumerate(widgets or ()):
        if not hasattr(w, "to_spec"):
            raise SpecError("widgets[%d] is %r, not a Widget" % (i, type(w).__name__))
        specs.append(w.to_spec())
    out["widgets"] = specs
    return out


# ---------------------------------------------------------------------------
# load
# ---------------------------------------------------------------------------
def read_page(source):
    """The page document behind *source*, as a dict.

    *source* is either an already-parsed dict (returned unchanged, not copied)
    or a path to a JSON file (``str``, ``pathlib.Path`` or any os.PathLike),
    which is read as UTF-8 and parsed with the stdlib ``json`` module.
    """
    if isinstance(source, dict):
        return source
    if isinstance(source, (str, Path, os.PathLike)):
        path = Path(source)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            raise SpecError("cannot read page spec %s: %s" % (path, e)) from e
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise SpecError("%s is not valid JSON: %s" % (path, e)) from e
        if not isinstance(doc, dict):
            raise SpecError("%s: a page spec must be a JSON object, got %s"
                            % (path, type(doc).__name__))
        return doc
    raise SpecError("page spec must be a dict or a path, got %s"
                    % (type(source).__name__,))


def _class_for(entry, where):
    """The registered class for one widget spec, or a loud SpecError."""
    if not isinstance(entry, dict):
        raise SpecError("%s: a widget spec must be an object, got %s"
                        % (where, type(entry).__name__))
    kind = entry.get("kind")
    if not isinstance(kind, str) or not kind:
        raise SpecError("%s: widget spec has no 'kind'" % (where,))
    cls = REGISTRY.get(kind)
    if cls is None and discover():
        cls = REGISTRY.get(kind)
    if cls is None:
        near = difflib.get_close_matches(kind, REGISTRY, 1)
        hint = (" — did you mean %r?" % near[0]) if near else ""
        raise SpecError(
            "%s: unknown widget kind %r%s. Registered kinds: %s. (A kind only "
            "appears once its module is imported.)%s"
            % (where, kind, hint, ", ".join(sorted(REGISTRY)),
               "".join(" Plugin %s failed: %s." % e for e in PLUGIN_ERRORS)))
    return cls


def _check(entry, where):
    """Validate one widget spec and, recursively, every child it declares.

    Only values of props the class declares as ``"widgets"`` are walked, so a
    plain dict prop that happens to carry a ``"kind"`` key of its own
    (``forms.FieldRow.spec`` is ``{"kind": "text", ...}``) is never mistaken
    for a widget. Without this pass an unknown nested kind would silently
    become a bare ``Widget`` instead of raising.
    """
    cls = _class_for(entry, where)
    for pname, ptype, default, _doc in cls.PROPS:
        if pname not in entry:
            continue
        if ptype == "widgets":
            _check_children(entry[pname], "%s.%s" % (where, pname))
        elif ptype in ("int", "bool"):
            _check_type(cls, entry, pname, ptype, default, where)


def _expected(ptype, default):
    """``(types, label)`` a spec value for a prop of ``ptype`` may have.

    Derived from the class's declared default where it says more than the
    type name does: an ``"int"`` prop whose default is a float
    (``SplitPane.ratio``) takes any number, and a prop whose default is None
    (``SpinBox.lo``) also takes None."""
    if ptype == "bool":
        types_, label = (bool,), "a bool"
    elif isinstance(default, float):
        types_, label = (int, float), "a number"
    else:
        types_, label = (int,), "an int"
    if default is None:
        types_, label = types_ + (type(None),), label + " or null"
    return types_, label


def _check_type(cls, entry, pname, ptype, default, where):
    value = entry[pname]
    types_, label = _expected(ptype, default)
    ok = isinstance(value, types_) and not (
        isinstance(value, bool) and bool not in types_)
    if not ok:
        name = entry.get("name")
        who = "%s (%s%s)" % (where, cls.kind, (" %r" % name) if name else "")
        raise SpecError("%s: prop %r must be %s, got %r"
                        % (who, pname, label, value))


def _check_children(node, where):
    if isinstance(node, (list, tuple)):
        for i, item in enumerate(node):
            _check_children(item, "%s[%d]" % (where, i))
    elif isinstance(node, dict):
        if "kind" in node:
            _check(node, where)
        elif "widgets" in node:            # a Tabs page: {"title", "widgets"}
            _check_children(node["widgets"], where + ".widgets")


def load_widget(entry, actions=None, where="widget"):
    """One widget spec -> one live widget, via ``REGISTRY[kind].from_spec``."""
    _check(entry, where)
    return _class_for(entry, where).from_spec(entry, actions)


def load_page(source, actions=None):
    """The top-level widgets of a page spec, as live widget instances.

    *source* is a dict or a path to a ``.json`` file (see :func:`read_page`).
    Each entry of the document's ``"widgets"`` list is rebuilt through
    ``REGISTRY[kind].from_spec(entry, actions=actions)``, so containers rebuild
    their children too. The list is returned, not mounted: hand it to
    ``App.add_all(*ws)``, or let ``pages.Page.from_spec`` return it from a
    page's ``build()``.

    ``actions`` maps a name to a callable: a prop whose value is the string
    ``"action:save"`` is handed ``actions["save"]``, and an unknown name
    resolves to None rather than raising (a page renders with a dead button
    instead of failing to load).

    Raises :class:`SpecError` for a malformed document, a widget entry that is
    not an object, a missing ``kind`` or a ``kind`` that no imported module has
    registered — including nested ones.
    """
    doc = read_page(source)
    entries = doc.get("widgets", ())
    if isinstance(entries, dict) or not isinstance(entries, (list, tuple)):
        raise SpecError("page spec 'widgets' must be a list, got %s"
                        % (type(entries).__name__,))
    return [load_widget(e, actions, "widgets[%d]" % i)
            for i, e in enumerate(entries)]


def resolve_title(doc):
    """``doc["title"]`` with ``@key`` resolved through ``console_ui.i18n``
    (``""`` when absent)."""
    from . import i18n
    return i18n.resolve(doc.get("title", "")) or ""


__all__ = ["PAGE_KEYS", "SpecError", "dump_page", "load_page", "load_widget",
           "read_page", "resolve_title"]
