"""
designer.py — a page designer: build a page spec without writing its JSON.

    python -m console_ui.designer page.json        open (or start) a page
    python -m console_ui.designer --check page.json   validate, print, exit

Four panes: the page as a tree, the widget kinds that can be added, a live
preview, and the properties of the selected node. The document it edits is
the one ``console_ui.spec`` reads (``docs/spec-format.md``): what the
designer does not know about a file (application keys, ``action:`` names,
``@key`` strings) is kept as it was.

There is no mouse placement: a page is built from ``Flex`` and ``Grid``,
which place their children. ``x`` / ``y`` / ``w`` / ``h`` can still be typed
for a widget that sits outside a layout.

Two layers:

``Design``
    The model. A page document, a selection, undo. No app, no screen:
    everything the designer can do to a page is a method here.

``build_app(design)``
    The application over a ``Design``. ``app.designer`` is its controller.

Keys (also in the menus): Enter on the palette adds that kind at the
selection · Del removes · Alt+↑ / Alt+↓ move among siblings · Alt+← moves out
of the container, Alt+→ into the container before · F5 copy, F6 cut, F7
paste · F8 adds a tab page · Ctrl+Z / Ctrl+Y undo, redo · Ctrl+S save ·
Ctrl+O open · Ctrl+Q quit.
"""
import copy
import json
import os
import re
import sys
import tempfile
import time
from collections import namedtuple

from . import dialogs, forms, spec
from . import pathfield, widgets_data, widgets_image, widgets_input  # noqa: F401  (their kinds)
from .app import App
from .menus import theme_menu
from .screen import REVERSE
from .widgets import REGISTRY, ListBox, Widget, paint, place
from .widgets_data import PropertyGrid
from .widgets_ext import HighlightListBox
from .widgets_layout import Flex, Grid

__all__ = ["Design", "Preview", "Designer", "Row", "build_app", "kinds", "new_spec",
           "main", "STARTERS"]

#: One line of the page tree: the node's path into the document, how deep it
#: sits, what to call it, and what it is: ``"page"``, ``"widget"``,
#: ``"group"`` (a tab page) or ``"slot"`` (an empty single place).
Row = namedtuple("Row", "path depth label kind")

MAX_DEPTH = 64          # nesting shown and built; deeper nodes are left alone
UNDO_LIMIT = 200

#: Props a new widget of a kind starts with, where the declared defaults
#: would build something with nothing to see.
STARTERS = {
    "label": {"text": "Label"},
    "button": {"label": "Button"},
    "checkbox": {"label": "Check"},
    "radio": {"options": ["one", "two", "three"]},
    "badge": {"text": "NEW"},
    "select": {"options": ["one", "two"]},
    "listbox": {"items": ["one", "two", "three"], "w": 20, "h": 5},
    "segmented": {"options": ["one", "two"]},
    "panel": {"title": "Panel", "w": 24, "h": 6},
    "field": {"field_id": "field", "label": "Field", "spec": {"kind": "text"}},
    "spinner": {"label": "Working"},
    "help": {"w": 30, "h": 6},
    "logpanel": {"w": 30, "h": 6},
    "statuslog": {"w": 30, "h": 6},
    "textview": {"w": 30, "h": 6, "lines": ["Text"]},
    "markdown": {"w": 30, "h": 8, "text": "# Heading\n\nText."},
    "tabs": {"w": 30, "h": 8},
    "scrollview": {"w": 30, "h": 8},
    "splitpane": {"w": 30, "h": 8},
    "flex": {"w": 30, "h": 6},
    "grid": {"w": 30, "h": 6, "columns": 2},
    "image": {"w": 16, "h": 6},
    "rule": {"w": 20},
    "collapsible": {"w": 24, "title": "Section"},
    "linechart": {"w": 30, "h": 8, "series": [1, 3, 2, 5, 4]},
    "barchart": {"series": [3, 5, 2, 4]},
    "table": {"cols": [{"title": "Name", "w": 12}, {"title": "Value", "w": 8}],
              "rows": [["one", 1], ["two", 2]]},
    "datatable": {"cols": [{"title": "Name", "w": 12}, {"title": "Value", "w": 8}],
                  "rows": [["one", 1], ["two", 2]]},
}

_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f]")
_CONTROL_KEEP = re.compile("[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]")    # not tab, newline
_UNSET = object()
_REMOVE = object()

USAGE = """usage: python -m console_ui.designer [--check] [page.json]

  page.json   the page to open; a name that does not exist starts a new page
              that is saved there
  --check     validate page.json, print the result and exit (0 valid, 1 not)
"""


def _printable(text):
    """``text`` on one line with no control characters: fit to be drawn."""
    return _CONTROL.sub(" ", str(text))


def _json_text(value):
    """``value`` as JSON on one line with no control character in it: the
    ones JSON leaves as they are (DEL and U+0080 to U+009F) are written as
    ``\\u`` escapes, so the text still reads back as the same value."""
    text = json.dumps(spec._plain(value), ensure_ascii=False, default=str)
    return _CONTROL.sub(lambda m: "\\u%04x" % ord(m.group()), text)


def _safe(value, depth=0):
    """A copy of a document with control characters (other than tab and
    newline) taken out of every string, for building the preview: what a
    file holds must not reach the terminal as an escape sequence."""
    if isinstance(value, str):
        return _CONTROL_KEEP.sub("", value)
    if depth > 4 * MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {k: _safe(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v, depth + 1) for v in value]
    return value


def _replace(src, dst, tries=20, wait=0.05):
    """``os.replace``, tried again for a moment when it is refused. On
    Windows a file that was just written is often held open for an instant
    by a scanner or an indexer, and replacing it fails until that lets go."""
    for attempt in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(wait)


def kinds():
    """The widget kinds that can be added, sorted."""
    return sorted(k for k in REGISTRY if k != "widget")


#: Kinds that draw their children where the children say (they do not lay
#: them out). A new one starts with a layout that fills it, and what is
#: added to it goes into that layout.
HOSTS = ("tabs", "scrollview", "collapsible")


def new_spec(kind):
    """A complete spec for a new widget of ``kind``: every declared prop,
    from ``STARTERS`` or the class's defaults. A kind in ``HOSTS`` starts
    with a filling ``Flex`` inside (``Tabs``: on its first page)."""
    cls = REGISTRY.get(kind)
    if cls is None:
        raise KeyError("unknown widget kind %r" % (kind,))
    seed = dict(STARTERS.get(kind, ()), kind=kind)
    node = spec._plain(cls.from_spec(seed).to_spec())
    if kind == "tabs":
        node["pages"] = [_new_page(1)]
    elif kind in HOSTS:
        node["children"] = [_filler()]
    return node


def _filler():
    """A vertical ``Flex`` with ``fill``: a layout for a place that has none."""
    node = new_spec("flex")
    node.update(fill=True, orientation="v")
    return node


def _new_page(number):
    return {"title": "Tab %d" % number, "widgets": [_filler()]}


def _child_props(node):
    """``(name, default)`` of the props of ``node`` that hold widgets."""
    cls = REGISTRY.get(node.get("kind")) if isinstance(node, dict) else None
    return [(p[0], p[2]) for p in (cls.PROPS if cls else ()) if p[1] == "widgets"]


def _describe(node, slot=None):
    text = str(node.get("kind"))
    if node.get("name"):
        text += " " + str(node["name"])
    for key in ("text", "label", "title"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            text += ' "%s"' % value.strip().splitlines()[0][:24]
            break
    return "%s: %s" % (slot, text) if slot else text


def _pair(node, live, path, out, depth=0):
    """Record in ``out`` the live widget built from every widget spec under
    ``node``, by the spec's path. ``live`` is what the widget keeps in the
    attribute ``to_spec`` reads, so it has the shape of the spec."""
    if depth > 4 * MAX_DEPTH:
        return
    if isinstance(node, dict) and "kind" in node:
        if not isinstance(live, Widget):
            return
        out[path] = live
        for name, _default in _child_props(node):
            if name in node:
                held = getattr(live, live.PROP_ATTRS.get(name, name), None)
                _pair(node[name], held, path + (name,), out, depth + 1)
    elif isinstance(node, dict) and "widgets" in node:      # a tab page
        inner = None
        if isinstance(live, dict):
            inner = live.get("widgets")
        elif isinstance(live, (list, tuple)) and len(live) == 2:
            inner = live[1]
        _pair(node["widgets"], inner, path + ("widgets",), out, depth + 1)
    elif isinstance(node, (list, tuple)) and isinstance(live, (list, tuple)):
        for i, (one, built) in enumerate(zip(node, live)):
            _pair(one, built, path + (i,), out, depth + 1)


# --------------------------------------------------------------------------- #
# the model
# --------------------------------------------------------------------------- #
class Design:
    """A page document being edited.

    ``doc`` is the document (``{"widgets": [...], ...}``), ``path`` the file
    it belongs to or None, ``selected`` the path of the selected node:
    ``()`` is the page, ``("widgets", 0)`` its first widget,
    ``("widgets", 0, "children", 2)`` that widget's third child. A path is
    the keys that lead from the document to the node.

    Every edit is one undo step. A method that cannot do what was asked
    changes nothing, says why in ``note`` and returns None or False.
    ``version`` goes up whenever the document changes; ``dirty`` says
    whether it differs from what was opened or last saved.
    """

    def __init__(self, doc=None, path=None):
        if doc is None:
            doc = {"widgets": [_filler()]}
        self.doc = doc
        self.path = path
        self.selected = ("widgets", 0) if doc.get("widgets") else ()
        self.note = ""
        self.clipboard = None
        self.version = 0
        self._undo, self._redo = [], []
        self._mark = 0                  # undo depth of the saved state, or None

    # ---- reading --------------------------------------------------------- #
    def node(self, path):
        """The part of the document at ``path``."""
        cur = self.doc
        for key in path:
            cur = cur[key]
        return cur

    def valid(self, path):
        try:
            self.node(path)
        except (KeyError, IndexError, TypeError):
            return False
        return True

    def kind_of(self, path):
        """``"page"``, ``"widget"``, ``"group"``, ``"slot"`` or None."""
        if not path:
            return "page"
        try:
            node = self.node(path)
        except (KeyError, IndexError, TypeError):
            return None
        if isinstance(node, dict):
            return "widget" if "kind" in node else "group" if "widgets" in node else None
        if node is None and isinstance(path[-1], str):
            return "slot"
        return None

    @property
    def dirty(self):
        return self._mark != len(self._undo)

    def rows(self):
        """The page as a list of ``Row``, in reading order."""
        out = [Row((), 0, "page", "page")]
        self._walk_list(self.doc.get("widgets"), ("widgets",), 1, out)
        return out

    def _walk_list(self, items, path, depth, out):
        if isinstance(items, (list, tuple)):
            for i, item in enumerate(items):
                self._walk_item(item, path + (i,), depth, out, None)

    def _walk_item(self, item, path, depth, out, slot):
        if depth > MAX_DEPTH:
            return
        if isinstance(item, dict) and "kind" in item:
            out.append(Row(path, depth, _describe(item, slot), "widget"))
            for name, default in _child_props(item):
                held = item.get(name, default)
                if isinstance(held, (list, tuple)):
                    self._walk_list(held, path + (name,), depth + 1, out)
                elif name in item:
                    self._walk_item(held, path + (name,), depth + 1, out, name)
        elif isinstance(item, dict) and "widgets" in item:
            out.append(Row(path, depth, "page %s" % (item.get("title") or ""), "group"))
            self._walk_list(item.get("widgets"), path + ("widgets",), depth + 1, out)
        elif item is None and slot:
            out.append(Row(path, depth, "%s: (empty)" % slot, "slot"))

    # ---- properties ------------------------------------------------------ #
    @staticmethod
    def _editor(ptype, default, value):
        """How a prop is edited: ``bool``, ``int``, an ``enum:...``,
        ``text`` (as typed), ``action`` (an action name), ``number`` (a
        number or nothing) or ``json``."""
        if ptype == "bool":
            return "bool"
        if ptype.startswith("enum:"):
            return ptype
        if ptype == "int":
            plain = (isinstance(value, int) and not isinstance(value, bool)
                     and default is not None and not isinstance(default, float))
            return "int" if plain else "number"
        if ptype == "callable":
            return "action"
        if ptype in ("str", "role") and (value is None or isinstance(value, str)):
            return "text"
        return "json"

    def props(self, path):
        """``[(name, value, editor)]`` for a ``PropertyGrid``: the page's
        title and size, a tab page's title, or every prop the widget's class
        declares except the ones that hold widgets. Every value is fit to be
        drawn: no control character from the document is in it."""
        kind = self.kind_of(path)
        if kind == "page":
            size = self.doc.get("size")
            return [("title", _printable(self.doc.get("title") or ""), "text"),
                    ("size", _json_text(size) if size else "", "text")]
        if kind == "group":
            return [("title", _printable(self.node(path).get("title") or ""), "text")]
        if kind != "widget":
            return []
        node = self.node(path)
        cls = REGISTRY.get(node.get("kind"))
        out = []
        for name, ptype, default, _doc in (cls.PROPS if cls else ()):
            if ptype == "widgets":
                continue
            value = node.get(name, default)
            how = self._editor(ptype, default, value)
            if how == "bool":
                out.append((name, bool(value), "bool"))
            elif how == "int":
                out.append((name, value, "int"))
            elif how.startswith("enum:"):
                out.append((name, _printable(value), how))
            elif how == "text":
                out.append((name, "" if value is None else _printable(value), "text"))
            elif how == "action":
                shown = value[len("action:"):] if isinstance(value, str) \
                    and value.startswith("action:") else ""
                out.append((name, _printable(shown), "text"))
            else:
                out.append((name, "" if value is None else _json_text(value), "text"))
        return out

    def _parse(self, path, name, value):
        """The value to store for ``name``, from what the grid handed over.
        ``ValueError`` (with a message for the user) when it will not do."""
        kind = self.kind_of(path)
        if kind == "page":
            text = str(value).strip()
            if name == "title":
                return text if text else _REMOVE
            if name == "size":
                if not text:
                    return _REMOVE
                try:
                    size = json.loads(text)
                except ValueError:
                    size = None
                if not (isinstance(size, list) and len(size) == 2
                        and all(isinstance(v, int) and not isinstance(v, bool) and v > 0
                                for v in size)):
                    raise ValueError("size is [columns, rows], for example [100, 34]")
                return size
            raise ValueError("the page has no property %r" % (name,))
        if kind == "group":
            if name != "title":
                raise ValueError("a tab page has a title only")
            return str(value)
        if kind != "widget":
            raise ValueError("nothing to edit here")
        node = self.node(path)
        cls = REGISTRY.get(node.get("kind"))
        decl = {p[0]: p for p in (cls.PROPS if cls else ())}
        if name not in decl or decl[name][1] == "widgets":
            raise ValueError("%s has no property %r" % (node.get("kind"), name))
        _n, ptype, default, _doc = decl[name]
        how = self._editor(ptype, default, node.get(name, default))
        if how == "bool":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if how == "int":
            try:
                return int(value)
            except (TypeError, ValueError):
                raise ValueError("%s is a whole number" % name)
        if how.startswith("enum:"):
            options = how.split(":", 1)[1].split("|")
            if str(value) not in options:
                raise ValueError("%s is one of %s" % (name, ", ".join(options)))
            return str(value)
        text = "" if value is None else str(value)
        if how == "text":
            return None if (text == "" and default is None) else text
        if how == "action":
            text = text.strip()
            if not text:
                return None
            return text if text.startswith("action:") else "action:" + text
        if not text.strip():
            return None if default is None else spec._plain(default)
        try:
            parsed = json.loads(text)
        except ValueError as e:
            raise ValueError("%s: not valid JSON (%s)" % (name, e))
        if how == "number" and not (parsed is None or (
                isinstance(parsed, (int, float)) and not isinstance(parsed, bool))):
            raise ValueError("%s is a number, or empty for none" % name)
        return parsed

    def set_prop(self, path, name, value):
        """Set a property of the node at ``path``. Returns ``""``, or the
        reason the value was refused (nothing changes then)."""
        try:
            new = self._parse(path, name, value)
        except ValueError as e:
            return str(e)
        node = self.node(path)
        old = node.get(name, _UNSET)
        if new is _REMOVE:
            if old is _UNSET:
                return ""
            self._begin()
            del node[name]
            return ""
        if old is not _UNSET and type(old) is type(new) and old == new:
            return ""
        self._begin()
        node[name] = new
        return ""

    # ---- editing --------------------------------------------------------- #
    def _begin(self):
        """Start an edit: remember the document and the selection for undo."""
        if self._mark is not None and self._mark > len(self._undo):
            self._mark = None           # the saved state can no longer be reached
        self._undo.append((copy.deepcopy(self.doc), self.selected))
        if len(self._undo) > UNDO_LIMIT:
            del self._undo[0]
            if self._mark is not None:
                self._mark = self._mark - 1 if self._mark > 0 else None
        del self._redo[:]
        self.version += 1
        self.note = ""

    def _fail(self, why):
        self.note = why
        return None

    def select(self, path):
        """Select the node at ``path`` (the page when there is none)."""
        path = tuple(path)
        self.selected = path if self.kind_of(path) else ()
        return self.selected

    def _list(self, path):
        """The list at ``path``, made when the document does not have it."""
        parent = self.node(path[:-1])
        items = parent.get(path[-1])
        if not isinstance(items, list):
            items = list(items or ())
            parent[path[-1]] = items
        return items

    @staticmethod
    def _owner(path):
        """The row a list path belongs to: its container, tab page or the
        page."""
        while path and isinstance(path[-1], str):
            path = path[:-1]
        return path

    def _target(self, path):
        """Where a new node goes when ``path`` is selected: ``("list", list
        path, index or None for the end)``, ``("slot", path)`` or None."""
        kind = self.kind_of(path)
        if kind == "page":
            return ("list", ("widgets",), None)
        if kind == "group":
            return self._into(path + ("widgets",))
        if kind == "slot":
            return ("slot", path)
        if kind != "widget":
            return None
        node = self.node(path)
        holders = _child_props(node)
        for name, default in holders:
            held = node.get(name, default)
            if isinstance(held, (list, tuple)):
                if name == "pages":                 # tab pages hold the widgets
                    return self._into(path + (name, 0, "widgets"))
                if node.get("kind") in HOSTS:
                    return self._into(path + (name,))
                return ("list", path + (name,), None)
            if held is None:
                return ("slot", path + (name,))
        if holders:
            return None                             # a container with no room
        if isinstance(path[-1], int):               # a leaf: right after it
            return ("list", path[:-1], path[-1] + 1)
        return None

    def _into(self, list_path):
        """The target for a list whose widgets are not laid out: the layout
        with ``fill`` it starts with, when there is one, else the list."""
        try:
            first = self.node(list_path)[0]
        except (KeyError, IndexError, TypeError):
            first = None
        if (isinstance(first, dict) and first.get("kind") in ("flex", "grid")
                and first.get("fill")):
            return ("list", list_path + (0, "children"), None)
        return ("list", list_path, None)

    def _insert(self, target, node):
        if target[0] == "slot":
            self.node(target[1][:-1])[target[1][-1]] = node
            return target[1]
        if len(target[1]) >= 3 and target[1][-3] == "pages":
            pages = self._list(target[1][:-2])
            if not pages:                           # tabs without a page yet
                pages.append({"title": "Tab 1", "widgets": []})
        items = self._list(target[1])
        index = len(items) if target[2] is None else min(target[2], len(items))
        items.insert(index, node)
        return target[1] + (index,)

    def add(self, kind):
        """Add a new widget of ``kind`` at the selection: into a container
        or an empty place, else right after the selected widget. Returns its
        path and selects it."""
        try:
            node = new_spec(kind)
        except Exception as e:  # noqa: BLE001 - whatever a constructor raises
            return self._fail("cannot add %s: %s" % (kind, e))
        target = self._target(self.selected)
        if target is None:
            return self._fail("no room here: select a container or a widget in one")
        self._begin()
        self.selected = self._insert(target, node)
        return self.selected

    def add_page(self):
        """Add a tab page to the selected ``Tabs`` (or the one the selection
        is in). Returns the page's path and selects it."""
        path = self.selected
        while True:
            if self.kind_of(path) == "widget" and any(
                    name == "pages" for name, _d in _child_props(self.node(path))):
                break
            if not path:
                return self._fail("select a tabs widget to add a page to")
            path = path[:-1]
        self._begin()
        pages = self._list(path + ("pages",))
        pages.append(_new_page(len(pages) + 1))
        self.selected = path + ("pages", len(pages) - 1)
        return self.selected

    def _take(self, path):
        """Take the node at ``path`` out of the document and return it."""
        holder = self.node(path[:-1])
        node = holder[path[-1]]
        if isinstance(path[-1], int):
            del holder[path[-1]]
        else:
            holder[path[-1]] = None
        return node

    def remove(self):
        """Remove the selected widget or tab page."""
        path = self.selected
        if self.kind_of(path) not in ("widget", "group"):
            self._fail("nothing to remove here")
            return False
        self._begin()
        self._take(path)
        if isinstance(path[-1], int):
            left = self.node(path[:-1])
            if path[-1] < len(left):
                self.selected = path                # what moved into its place
            elif left:
                self.selected = path[:-1] + (len(left) - 1,)
            else:
                self.selected = self._owner(path[:-1])
        return True

    def move(self, step):
        """Move the selection ``step`` places among its siblings."""
        path = self.selected
        if not path or not isinstance(path[-1], int) or not self.kind_of(path):
            self._fail("this cannot be moved")
            return False
        items = self.node(path[:-1])
        to = path[-1] + step
        if not 0 <= to < len(items):
            return False
        self._begin()
        items.insert(to, items.pop(path[-1]))
        self.selected = path[:-1] + (to,)
        return True

    def indent(self):
        """Move the selected widget into the container just before it."""
        path = self.selected
        if (self.kind_of(path) != "widget" or not isinstance(path[-1], int)
                or path[-1] == 0):
            self._fail("there is no container before this")
            return False
        before = path[:-1] + (path[-1] - 1,)
        target = self._target(before)
        if target is None or target[1][:len(before)] != before:
            self._fail("there is no container before this")
            return False
        self._begin()
        self.selected = self._insert(target, self._take(path))
        return True

    def outdent(self):
        """Move the selected widget out of its container, to right after
        it."""
        path = self.selected
        if self.kind_of(path) != "widget":
            self._fail("this cannot be moved out")
            return False
        for cut in range(len(path) - 1, 0, -1):
            outer = path[:cut]
            if isinstance(outer[-1], int) and self.kind_of(outer) == "widget":
                break
        else:
            self._fail("this is not inside a container")
            return False
        self._begin()
        node = self._take(path)
        self.selected = self._insert(("list", outer[:-1], outer[-1] + 1), node)
        return True

    def copy(self):
        """Remember a copy of the selected widget for ``paste``."""
        if self.kind_of(self.selected) != "widget":
            self._fail("select a widget to copy")
            return False
        self.clipboard = copy.deepcopy(self.node(self.selected))
        return True

    def cut(self):
        return self.copy() and self.remove()

    def paste(self):
        """Add the remembered widget at the selection; its path."""
        if self.clipboard is None:
            return self._fail("nothing was copied")
        target = self._target(self.selected)
        if target is None:
            return self._fail("no room here: select a container or a widget in one")
        self._begin()
        self.selected = self._insert(target, copy.deepcopy(self.clipboard))
        return self.selected

    def undo(self):
        if not self._undo:
            return False
        self._redo.append((self.doc, self.selected))
        self.doc, self.selected = self._undo.pop()
        self.version += 1
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append((self.doc, self.selected))
        self.doc, self.selected = self._redo.pop()
        self.version += 1
        return True

    # ---- files ----------------------------------------------------------- #
    def check(self):
        """``""`` when the page builds, else what is wrong with it."""
        try:
            spec.load_page(self.doc)
        except Exception as e:  # noqa: BLE001 - a bad value can raise anything
            return str(e) or type(e).__name__
        return ""

    def build(self):
        """``(widgets, live)``: the page's top-level widgets, built, and the
        live widget for every widget path. Raises what building raises."""
        doc = _safe(self.doc)
        widgets = spec.load_page(doc)
        live = {}
        _pair(doc.get("widgets"), widgets, ("widgets",), live)
        return widgets, live

    def open(self, path):
        """Replace the document with the file at ``path``; a name that does
        not exist starts a new page there. ``SpecError`` when the file is
        not a page that builds."""
        path = os.fspath(path)
        if os.path.exists(path):
            try:
                doc = spec.read_page(path)
                doc.setdefault("widgets", [])
                spec.load_page(doc)
            except spec.SpecError:
                raise
            except RecursionError:
                raise spec.SpecError("%s: nested too deeply" % path)
            except Exception as e:  # noqa: BLE001 - a bad value can raise anything
                raise spec.SpecError("%s: %s: %s" % (path, type(e).__name__, e))
        else:
            doc = Design().doc
        self.doc, self.path = doc, path
        self.selected = ("widgets", 0) if doc.get("widgets") else ()
        self._undo, self._redo, self._mark = [], [], 0
        self.version += 1
        self.note = ""
        return self

    @classmethod
    def load(cls, path):
        """A ``Design`` for the file at ``path`` (see ``open``)."""
        return cls().open(path)

    def save(self, path=None):
        """Write the document as JSON. The file is replaced in one step, so
        a failed save leaves the old one."""
        path = os.fspath(path) if path else self.path
        if not path:
            self._fail("the page has no file name yet")
            return False
        try:
            text = json.dumps(self.doc, indent=2, ensure_ascii=False) + "\n"
        except (TypeError, ValueError) as e:
            self._fail("cannot save: %s" % e)
            return False
        folder = os.path.dirname(os.path.abspath(path))
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".designer-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            _replace(tmp, path)
        except OSError as e:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            self._fail("cannot save %s: %s" % (os.path.basename(path), e))
            return False
        self.path = path
        self._mark = len(self._undo)
        self.note = "saved %s" % os.path.basename(path)
        return True


# --------------------------------------------------------------------------- #
# the preview
# --------------------------------------------------------------------------- #
class Preview(Widget):
    """The page of a ``Design``, built and drawn inside this widget's frame.

    The content rect stands for the page: a top-level layout with ``fill``
    takes all of it, any other widget is drawn at its own ``x`` / ``y``,
    where row 1 is the first row (row 0 is an application's menu bar). The
    widgets are rebuilt when the design changes; they take no input. The
    selected widget is outlined in reverse video, and the tab page or
    section that holds it is opened.

    A page that does not build, or a widget that fails while drawing, shows
    the reason instead: ``error``. ``live`` maps a widget's path to the
    widget built from it.
    """
    stretch = "both"
    min_wh = (3, 3)

    def __init__(self, design, x=0, y=0, w=20, h=8):
        super().__init__(x, y, w, h, focusable=False)
        self.design = design
        self.widgets, self.live, self.error = [], {}, ""
        self._built = None

    def _sync(self, rect):
        key = (self.design.version, rect, id(self.design.doc))
        if key != self._built:
            self._built = key
            self.widgets, self.live, self.error = [], {}, ""
            x0, y0, cw, ch = rect
            try:
                self.widgets, self.live = self.design.build()
                for w in self.widgets:
                    if getattr(w, "fill", False) and hasattr(w, "_placed"):
                        place(w, x0, y0, cw, ch)
                        w._placed = True
                    else:
                        place(w, w.x + x0, w.y + y0 - 1, w.w, w.h)
            except Exception as e:  # noqa: BLE001 - a bad value can raise anything
                self.widgets, self.live = [], {}
                self.error = str(e) or type(e).__name__
        self._reveal()

    def _reveal(self):
        """Open what hides the selection: its tab page, its section."""
        path = self.design.selected
        for cut in range(1, len(path) + 1):
            held = self.live.get(path[:cut])
            if held is None:
                continue
            rest = path[cut:]
            if len(rest) >= 2 and rest[0] == "pages" and isinstance(rest[1], int) \
                    and hasattr(held, "sel"):
                held.sel = rest[1]
            if rest and hasattr(held, "set_open") and not getattr(held, "open", True):
                held.set_open(True)

    def _selected_widget(self):
        path = self.design.selected
        while path:
            if path in self.live:
                return self.live[path]
            path = path[:-1]
        return None

    def _mark(self, scr):
        wd = self._selected_widget()
        if wd is None or wd.w < 1 or wd.h < 1:
            return
        x0, y0, x1, y1 = wd.x, wd.y, wd.x + wd.w - 1, wd.y + wd.h - 1
        for y in range(max(0, y0), min(scr.rows, y1 + 1)):
            edge = y in (y0, y1)
            for x in range(max(0, x0), min(scr.cols, x1 + 1)):
                if not (edge or x in (x0, x1)):
                    continue
                i = y * scr.cols + x
                if scr.ch[i]:
                    scr.put(x, y, scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i] | REVERSE)

    def draw(self, scr, t, app, focused):
        dx, dy, cw, ch = self.frame_inset()
        self.draw_frame(scr, "Preview %d x %d" % (max(0, cw), max(0, ch)),
                        "border", "winBg", "single")
        if cw < 1 or ch < 1:
            return
        x0, y0 = self.x + dx, self.y + dy
        self._sync((x0, y0, cw, ch))
        if not self.error:
            depth = len(scr._clips)
            try:
                scr.push_clip(x0, y0, cw, ch)
                with pathfield._no_lookups():   # the page may be somebody else's
                    for w in self.widgets:
                        if not getattr(w, "hidden", False):
                            paint(w, scr, t, app, False)
                self._mark(scr)
            except Exception as e:  # noqa: BLE001 - a previewed widget may do anything
                self.error = "%s while drawing: %s" % (type(e).__name__, e)
            finally:
                while len(scr._clips) > depth:  # ours, and any a widget left behind
                    scr.pop_clip()
        if self.error:
            scr.fill(x0, y0, cw, ch, " ", "danger", "winBg")
            for r, line in enumerate(forms._wrap(_printable(self.error), cw)[:ch]):
                scr.text(x0, y0 + r, line, "danger", "winBg", 0, clip=cw)


# --------------------------------------------------------------------------- #
# the application
# --------------------------------------------------------------------------- #
class Designer:
    """The designer's controller: the four panes over one ``Design`` and
    the commands the keys and menus run. ``refresh()`` brings the panes in
    line with the design; call it after changing the design from outside."""

    def __init__(self, app, design):
        self.app, self.design = app, design
        self.tree = ListBox(0, 0, [], w=28, h=8, on_select=self._picked)
        self.palette = HighlightListBox(0, 0, kinds(), w=28, h=8,
                                        on_activate=self._palette)
        self.grid = PropertyGrid(0, 0, 36, 10, [], on_change=self._changed)
        self.preview = Preview(design)
        self.tree.frame = self.palette.frame = "none"
        self._rows = []

        def box(widget, title):
            return Flex(orientation="v", children=[widget], frame="box", title=title)

        self.layout = Grid(
            children=[box(self.tree, "Page"), box(self.palette, "Widgets"),
                      self.preview, box(self.grid, "Properties")],
            fill=True, columns=[26, "1fr"], rows=["1fr", "1fr"],
            cells=[[0, 0], [1, 0], [0, 1], [1, 1]],
            variants=[(110, 0, {"columns": [30, "1fr", 40], "rows": ["1fr", "1fr"],
                                "cells": [[0, 0], [1, 0], [0, 1, 2, 1],
                                          [0, 2, 2, 1]]})])
        app.add(self.layout)
        app.key_capture = self._key
        app.menubar = [
            ("&File", [
                {"label": "&Open…", "hint": "Ctrl+O", "action": lambda a: self.open()},
                {"label": "&Save", "hint": "Ctrl+S", "action": lambda a: self.save()},
                {"label": "Save &as…", "action": lambda a: self.save(ask=True)},
                {"label": "&Quit", "hint": "Ctrl+Q", "action": lambda a: self.quit()}]),
            ("&Edit", [
                {"label": "&Undo", "hint": "Ctrl+Z", "action": lambda a: self.run("undo")},
                {"label": "&Redo", "hint": "Ctrl+Y", "action": lambda a: self.run("redo")},
                {"label": "&Copy", "hint": "F5", "action": lambda a: self.run("copy")},
                {"label": "Cu&t", "hint": "F6", "action": lambda a: self.run("cut")},
                {"label": "&Paste", "hint": "F7", "action": lambda a: self.run("paste")},
                {"label": "&Delete", "hint": "Del", "action": lambda a: self.run("remove")},
                {"label": "Move u&p", "hint": "Alt+↑",
                 "action": lambda a: self.run("move", -1)},
                {"label": "Move dow&n", "hint": "Alt+↓",
                 "action": lambda a: self.run("move", 1)},
                {"label": "Move &out", "hint": "Alt+←",
                 "action": lambda a: self.run("outdent")},
                {"label": "Move &in", "hint": "Alt+→",
                 "action": lambda a: self.run("indent")},
                {"label": "Add ta&b page", "hint": "F8",
                 "action": lambda a: self.run("add_page")}]),
            ("&Theme", theme_menu()),
        ]
        app.help = ["Page designer.", "",
                    "Enter on a kind in Widgets adds it at the selection.",
                    "Del removes, Alt+arrows move, F5 / F6 / F7 copy, cut, paste,",
                    "F8 adds a tab page, Ctrl+Z / Ctrl+Y undo and redo,",
                    "Ctrl+S saves, Ctrl+O opens, Ctrl+Q quits."]
        self.refresh()

    KEYS = {"CTRL_Z": ("undo",), "CTRL_Y": ("redo",), "DELETE": ("remove",),
            "ALT_UP": ("move", -1), "ALT_DOWN": ("move", 1),
            "ALT_LEFT": ("outdent",), "ALT_RIGHT": ("indent",),
            "F5": ("copy",), "F6": ("cut",), "F7": ("paste",), "F8": ("add_page",)}

    # ---- panes ----------------------------------------------------------- #
    def refresh(self):
        """Show the design as it is now: tree, selection, properties."""
        design = self.design
        self._rows = design.rows()
        paths = [row.path for row in self._rows]
        while design.selected not in paths:         # a path that is gone
            design.selected = design.selected[:-1]
        self.tree.items = ["  " * row.depth + _printable(row.label) for row in self._rows]
        self.tree.sel = paths.index(design.selected)
        self._show_props()
        name = _printable(os.path.basename(design.path)) if design.path else "new page"
        self.app.title = "%s%s - console_ui designer" % (name, " *" if design.dirty else "")

    def _show_props(self):
        self.grid.editing = False
        self.grid.items = self.design.props(self.design.selected)
        self.grid.sel = max(0, min(self.grid.sel, len(self.grid.items) - 1))

    def _picked(self, index, app):
        if 0 <= index < len(self._rows):
            self.design.select(self._rows[index].path)
            self._show_props()

    def _palette(self, index, app):
        names = self.palette.items
        if 0 <= index < len(names):
            self.run("add", names[index])

    def _changed(self, key, value, app):
        message = self.design.set_prop(self.design.selected, key, value)
        if message:
            app.flash(_printable(message))
        self.refresh()

    # ---- commands -------------------------------------------------------- #
    def run(self, command, *args):
        """Run a ``Design`` method by name, say why when it refuses, and
        refresh the panes."""
        done = getattr(self.design, command)(*args)
        if done is None or done is False:
            if self.design.note:
                self.app.flash(_printable(self.design.note))
        self.refresh()
        return done

    def save(self, ask=False):
        design = self.design
        path = design.path
        if ask or not path:
            path = dialogs.file_dialog(self.app, "Save page as",
                                       start=os.path.dirname(path) if path else ".",
                                       mode="save", ask_overwrite=True)
            if not path:
                return False
        done = design.save(path)
        self.app.flash(_printable(design.note))
        self.refresh()
        return done

    def _may_discard(self, title):
        design = self.design
        if not design.dirty:
            return True
        name = _printable(os.path.basename(design.path)) if design.path \
            else "the new page"
        return dialogs.confirm(self.app, title, "Discard the changes to %s?" % name)

    def open(self):
        if not self._may_discard("Open"):
            return False
        start = os.path.dirname(self.design.path) if self.design.path else "."
        path = dialogs.file_dialog(self.app, "Open page", start=start, mode="open")
        if not path:
            return False
        try:
            self.design.open(path)
        except spec.SpecError as e:
            self.app.flash(_printable(e))
            return False
        self.refresh()
        return True

    def quit(self):
        if self._may_discard("Quit"):
            self.app.quit()

    def _key(self, app, key):
        if key == "CTRL_S":
            self.save()
            return None
        if key == "CTRL_O":
            self.open()
            return None
        if key in ("CTRL_Q", "CTRL_C"):
            self.quit()
            return None
        if self.grid.editing and app.focused() is self.grid:
            return key                              # typing a value: all keys are text
        command = self.KEYS.get(key)
        if command is None:
            return key
        self.run(*command)
        return None


def build_app(design=None, cols=None, rows=None):
    """The designer application over ``design`` (a new page when None), not
    yet running. ``app.designer`` is the ``Designer``."""
    design = Design() if design is None else design
    app = App(cols=cols, rows=rows, title="console_ui designer")
    app.designer = Designer(app, design)
    return app


def main(argv=None):
    """The command line: see ``USAGE``. Returns the exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "-h" in argv or "--help" in argv:
        print(USAGE)
        return 0
    check = "--check" in argv
    paths = [a for a in argv if not a.startswith("-")]
    if any(a.startswith("-") and a != "--check" for a in argv) or len(paths) > 1 \
            or (check and not paths):
        print(USAGE)
        return 2
    spec.discover()
    if check and not os.path.exists(paths[0]):
        print("%s: no such file" % _printable(paths[0]))
        return 1
    try:
        design = Design.load(paths[0]) if paths else Design()
    except spec.SpecError as e:
        print(_printable(e))
        return 1
    if check:
        count = sum(1 for row in design.rows() if row.kind == "widget")
        print("%s: valid, %d widget%s" % (_printable(paths[0]), count,
                                          "" if count == 1 else "s"))
        return 0
    build_app(design).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
