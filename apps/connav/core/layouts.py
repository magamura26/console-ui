"""The layouts of the desk in the state file ``layouts``::

    {"version": 1, "last": layout or null, "named": {name: layout},
     "document": [x, y, w, h]}

A layout is what ``ui.desk.DeskMode`` makes of the windows::

    {"version": 1, "windows": {key: {"kind": "pane", "state": {...}}, ...},
     "desk": what ``Desk.snapshot()`` gives, "target": key or null}

``last`` is the desk as ConNAV left it, null when it ended with the two
panels. ``document`` is where the user left a window with a file the last
time, in cells of the desk; there the next one opens. The file may have been
edited, or be of another program: ``read`` takes out of a layout what can be
used and nothing else. What a window does with its state is for its kind
(``ui.desk.WindowKind``) to check.
"""
from . import state

__all__ = ["MOST", "NAME", "Layout", "change", "known", "load", "named", "place", "read", "usable"]

NAME = "layouts"
VERSION = 1
#: Windows of one layout, layouts with a name, and characters of a name.
MOST, NAMES, LETTERS = 32, 100, 40
#: Characters of the key of a window.
_KEY = 64
#: The largest number of a place.
_FAR = 10_000


def _version(data):
    """Is ``data`` of the one version there is? True is no number."""
    return isinstance(data, dict) and type(data.get("version")) is int \
        and data["version"] == VERSION


def usable(name):
    """Can ``name`` be the name of a layout?"""
    return isinstance(name, str) and 0 < len(name) <= LETTERS and name == name.strip() \
        and name.isprintable()


def load():
    """What the state file holds, {} when it is none of ours."""
    data = state.load(NAME)
    return data if _version(data) else {}


def place(data):
    """``(x, y, w, h)`` for a window with a file, of what ``load`` gave; None
    when there is none that can be used."""
    found = data.get("document")
    if not isinstance(found, list) or len(found) != 4 or any(
            type(n) is not int or not 0 <= n <= _FAR for n in found) or 0 in found[2:]:
        return None
    return tuple(found)


def named(data):
    """``{name: layout}`` of what ``load`` gave."""
    found = _all(data)
    return {name: found[name] for name in sorted(filter(usable, found))[:NAMES]}


def _all(data):
    """Every entry with a name, also one that is not shown."""
    found = data.get("named")
    return found if isinstance(found, dict) else {}


def known(name):
    """Is there a layout ``name`` that can be read?"""
    return read(named(load()).get(name)) is not None


def change(name, layout):
    """Store ``layout`` as ``name``; None takes the name out. Returns None,
    or why it was not written. Reads the file first: another ConNAV may have
    written to it. What is not shown stays in the file."""
    was = load()
    names = dict(_all(was))
    if layout is None:
        names.pop(name, None)
    else:
        names[name] = layout
    return state.save(NAME, dict(was, version=VERSION, named=names))


class Layout:
    """``windows``: ``[(key, kind, state), ...]``, the bottom window first;
    ``desk``: a snapshot of these windows alone; ``target``: a key or None;
    ``more``: how many windows were too many."""

    def __init__(self, windows, desk, target, more):
        self.windows, self.desk, self.target, self.more = windows, desk, target, more


def read(data):
    """The ``Layout`` in ``data``, or None when it is none."""
    if not _version(data):
        return None
    windows, desk = data.get("windows"), data.get("desk")
    entries = desk.get("windows") if isinstance(desk, dict) else None
    if not isinstance(windows, dict) or not isinstance(entries, list):
        return None
    found, kept, keys, more = [], [], set(), 0
    for entry in entries:
        key = entry.get("key") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not 0 < len(key) <= _KEY or key in keys:
            continue
        window = windows.get(key)
        if not isinstance(window, dict) or not isinstance(window.get("kind"), str):
            continue
        keys.add(key)
        if len(found) == MOST:
            more += 1
            continue
        known_as = window.get("state")
        found.append((key, window["kind"], known_as if isinstance(known_as, dict) else {}))
        kept.append(entry)
    target = data.get("target")
    return Layout(found, {"version": 1, "windows": kept},
                  target if isinstance(target, str) and target in keys else None, more)
