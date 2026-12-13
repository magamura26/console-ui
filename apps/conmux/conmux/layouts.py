"""Layout presets and layout files (X7.2).

Presets arrange the panes of a window (``select-layout``)::

    tree = preset_tree("tiled", [1, 2, 3, 4])      # a ``conmux.layout`` tree

Layout files (``~/.config/conmux/layouts/NAME.json``, format in
``apps/conmux/docs/layouts.md``) describe windows, their split structure and
what runs in each pane. ``parse`` validates one (a dict as ``json.load``
gives it) and returns ``WindowSpec`` objects; a bad file raises
``LayoutError`` with the path of the offending key, and nothing is created.
``load_file`` reads a file of the user's config directory (it must be owned
by the user and not writable by others); ``save_file`` writes one (0600, in
a 0700 directory, atomically). ``window_to_spec`` turns a live window back
into that format (``save-layout``, session resurrection, X7.3).

The same ``parse`` runs in the client (before it sends a layout to the
server) and in the server (which does not trust its input): data that came
from a pane's output is never part of a spec, only what the user wrote.

Standard library and ``conmux.layout`` only.
"""
import json
import math
import os
import posixpath
import re
import shlex
import stat
import urllib.parse

from conmux import layout
from conmux import paths

__all__ = ["VERSION", "PRESETS", "LayoutError", "WindowSpec", "preset_tree", "next_preset",
           "parse", "load_file", "save_file", "list_files", "layouts_dir", "window_to_spec",
           "session_to_spec", "relabel", "pane_cwd", "resolve_cwd", "valid_title",
           "MAX_WINDOWS", "MAX_PANES", "MAX_FILE"]

#: format version of layout files and of saved sessions
VERSION = 1
PRESETS = ("even-horizontal", "even-vertical", "main-horizontal", "main-vertical", "tiled")
#: share of the main pane in ``main-horizontal`` / ``main-vertical``
MAIN_RATIO = 0.6
MAX_WINDOWS = 64
MAX_PANES = 64
MAX_DEPTH = 16
MAX_ARGV = 64
MAX_STR = 4096
#: bytes of a layout file read
MAX_FILE = 256 << 10

# flags Windows lacks (conmux runs on Linux only; the tests import this module elsewhere)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)

_WNAME = re.compile(r"\A[^\x00-\x1f\x7f]{1,64}\Z")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_TOP_KEYS = ("version", "name", "windows")
_WIN_KEYS = ("name", "index", "layout", "preset", "panes", "active")
_LEAF_KEYS = ("cwd", "command", "title", "focus", "kind", "right")
_SPLIT_KEYS = ("split", "ratios", "children")


class LayoutError(ValueError):
    """A layout (file or data) is not valid; the message names the key."""


# ---- presets -------------------------------------------------------------------------
def _even(dir_, ids):
    if len(ids) == 1:
        return layout.Leaf(ids[0])
    return layout.Split(dir_, [layout.Leaf(i) for i in ids])


def preset_tree(name, ids):
    """A layout tree of the panes ``ids`` (in that order) arranged by preset
    ``name``: ``even-horizontal`` (side by side), ``even-vertical`` (stacked),
    ``main-horizontal`` (the first pane on top, ``MAIN_RATIO`` of the height,
    the others side by side below), ``main-vertical`` (the first pane on the
    left, the others stacked on the right) and ``tiled`` (a grid with
    ``ceil(sqrt(n))`` columns, the last row filled from the left; its panes
    are wider when it has fewer)."""
    ids = list(ids)
    if not ids:
        raise ValueError("no panes")
    if name not in PRESETS:
        raise LayoutError("unknown layout preset %r (one of %s)" % (name, ", ".join(PRESETS)))
    if len(ids) == 1:
        return layout.Leaf(ids[0])
    if name == "even-horizontal":
        return _even("h", ids)
    if name == "even-vertical":
        return _even("v", ids)
    if name == "main-horizontal":
        return layout.Split("v", [layout.Leaf(ids[0]), _even("h", ids[1:])],
                            [MAIN_RATIO, 1 - MAIN_RATIO])
    if name == "main-vertical":
        return layout.Split("h", [layout.Leaf(ids[0]), _even("v", ids[1:])],
                            [MAIN_RATIO, 1 - MAIN_RATIO])
    n = len(ids)
    cols = int(math.ceil(math.sqrt(n)))
    rows = [ids[i:i + cols] for i in range(0, n, cols)]
    if len(rows) == 1:
        return _even("h", rows[0])
    return layout.Split("v", [_even("h", r) for r in rows])


def next_preset(current):
    """The preset after ``current`` (None: the first), as ``next-layout`` cycles."""
    if current not in PRESETS:
        return PRESETS[0]
    return PRESETS[(PRESETS.index(current) + 1) % len(PRESETS)]


def relabel(tree, mapping):
    """The tree with every leaf's pane id replaced by ``mapping[id]``."""
    if isinstance(tree, layout.Leaf):
        return layout.Leaf(mapping[tree.pane])
    return layout.Split(tree.dir, [relabel(c, mapping) for c in tree.children],
                        list(tree.ratios))


# ---- the spec -----------------------------------------------------------------------
class WindowSpec(object):
    """One validated window: ``name`` (or None), ``index`` (or None),
    ``tree`` (a layout tree whose leaves are 0 .. n-1), ``panes`` (list of
    ``{"cwd", "command", "title"}`` dicts, None where not given), ``active``
    (the leaf to focus, or 0) and ``is_active`` (the window to show)."""

    __slots__ = ("name", "index", "tree", "panes", "active", "is_active")

    def __init__(self, name, index, tree, panes, active, is_active):
        self.name = name
        self.index = index
        self.tree = tree
        self.panes = panes
        self.active = active
        self.is_active = is_active


def _fail(where, msg):
    raise LayoutError("%s: %s" % (where, msg))


def _unknown(obj, allowed, where):
    for k in obj:
        if k not in allowed:
            _fail(where, "unknown key %r (allowed: %s)" % (k, ", ".join(allowed)))


def _str(v, where, limit=MAX_STR, ctrl_ok=False):
    if not isinstance(v, str):
        _fail(where, "must be a string")
    if len(v) > limit:
        _fail(where, "is longer than %d characters" % limit)
    if "\0" in v or (not ctrl_ok and _CTRL.search(v)):
        _fail(where, "holds a control character")
    return v


def valid_title(text):
    """A pane title made safe to show: control characters removed, at most
    256 characters."""
    return _CTRL.sub("", text)[:256]


def _argv(v, where):
    if isinstance(v, str):
        try:
            argv = shlex.split(v)
        except ValueError as e:
            _fail(where, "cannot split the command: %s" % e)
    elif isinstance(v, list):
        argv = v
    else:
        _fail(where, "must be a list of strings (or one string)")
    if not argv:
        _fail(where, "is empty")
    if len(argv) > MAX_ARGV:
        _fail(where, "has more than %d words" % MAX_ARGV)
    for i, a in enumerate(argv):
        _str(a, "%s[%d]" % (where, i), ctrl_ok=True)
    return list(argv)


def _leaf(obj, where, panes):
    _unknown(obj, _LEAF_KEYS, where)
    spec = {"cwd": None, "command": None, "title": None, "focus": False, "kind": "shell",
            "right": None}
    if obj.get("kind") is not None:
        if obj["kind"] not in ("shell", "fm"):
            _fail(where + ".kind", 'must be "shell" or "fm" (a file-manager pane)')
        spec["kind"] = obj["kind"]
    if obj.get("right") is not None:
        if spec["kind"] != "fm":
            _fail(where + ".right", 'only a pane of kind "fm" has a right panel')
        spec["right"] = _str(obj["right"], where + ".right")
    if obj.get("cwd") is not None:
        spec["cwd"] = _str(obj["cwd"], where + ".cwd")
    if obj.get("command") is not None:
        if spec["kind"] == "fm":
            _fail(where + ".command", 'a file-manager pane runs no command (its shell starts on demand)')
        spec["command"] = _argv(obj["command"], where + ".command")
    if obj.get("title") is not None:
        spec["title"] = _str(obj["title"], where + ".title", 256)
    if "focus" in obj:
        if not isinstance(obj["focus"], bool):
            _fail(where + ".focus", "must be true or false")
        spec["focus"] = obj["focus"]
    panes.append(spec)
    return layout.Leaf(len(panes) - 1)


def _node(obj, where, panes, depth):
    if not isinstance(obj, dict):
        _fail(where, "must be an object")
    if "split" not in obj:
        return _leaf(obj, where, panes)
    if depth >= MAX_DEPTH:
        _fail(where, "is nested more than %d splits deep" % MAX_DEPTH)
    _unknown(obj, _SPLIT_KEYS, where)
    d = obj["split"]
    if d not in ("h", "v"):
        _fail(where + ".split", 'must be "h" (side by side) or "v" (stacked)')
    kids = obj.get("children")
    if not isinstance(kids, list) or not 2 <= len(kids) <= MAX_PANES:
        _fail(where + ".children", "must be a list of 2 to %d nodes" % MAX_PANES)
    ratios = obj.get("ratios")
    if ratios is not None:
        if not isinstance(ratios, list) or len(ratios) != len(kids):
            _fail(where + ".ratios", "must be a list with one number per child")
        for i, r in enumerate(ratios):
            if (isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r)
                    or r <= 0):
                _fail("%s.ratios[%d]" % (where, i), "must be a number above 0")
    nodes = []
    for i, k in enumerate(kids):
        nodes.append(_node(k, "%s.children[%d]" % (where, i), panes, depth + 1))
        if len(panes) > MAX_PANES:
            _fail(where, "the window has more than %d panes" % MAX_PANES)
    return layout.Split(d, nodes, ratios)


def _window(obj, where):
    if not isinstance(obj, dict):
        _fail(where, "must be an object")
    _unknown(obj, _WIN_KEYS, where)
    name = obj.get("name")
    if name is not None:
        _str(name, where + ".name", 64)
        if not _WNAME.match(name):
            _fail(where + ".name", "must be 1 to 64 characters")
    index = obj.get("index")
    if index is not None and (type(index) is not int or not 0 <= index <= 9999):
        _fail(where + ".index", "must be an integer from 0 to 9999")
    active = obj.get("active", False)
    if not isinstance(active, bool):
        _fail(where + ".active", "must be true or false")
    panes = []
    if "layout" in obj:
        if "panes" in obj or "preset" in obj:
            _fail(where, '"layout" cannot be combined with "panes" or "preset"')
        tree = _node(obj["layout"], where + ".layout", panes, 0)
    elif "panes" in obj:
        plist = obj["panes"]
        if not isinstance(plist, list) or not 1 <= len(plist) <= MAX_PANES:
            _fail(where + ".panes", "must be a list of 1 to %d panes" % MAX_PANES)
        for i, p in enumerate(plist):
            if not isinstance(p, dict):
                _fail("%s.panes[%d]" % (where, i), "must be an object")
            if "split" in p:
                _fail("%s.panes[%d]" % (where, i), '"split" belongs in "layout", not in a pane list')
            _leaf(p, "%s.panes[%d]" % (where, i), panes)
        preset = obj.get("preset", "even-horizontal")
        if preset not in PRESETS:
            _fail(where + ".preset", "must be one of %s" % ", ".join(PRESETS))
        tree = preset_tree(preset, range(len(panes)))
    else:
        _fail(where, 'needs "layout" (a split tree) or "panes" (a list)')
    focus = [i for i, p in enumerate(panes) if p["focus"]]
    if len(focus) > 1:
        _fail(where, "more than one pane has focus")
    return WindowSpec(name, index, tree, panes, focus[0] if focus else 0, active)


def parse(data, where="layout"):
    """Validate ``data`` (a layout file's content) and return its
    ``WindowSpec`` list. Raises ``LayoutError`` naming the key at fault."""
    if not isinstance(data, dict):
        _fail(where, "must be a JSON object")
    ver = data.get("version")
    if type(ver) is not int:
        _fail(where, 'needs "version": %d' % VERSION)
    if ver > VERSION:
        _fail(where, "is version %d, written by a newer conmux (this one reads version %d)"
              % (ver, VERSION))
    if ver != VERSION:
        _fail(where, "version %d is not known (this conmux reads version %d)" % (ver, VERSION))
    _unknown(data, _TOP_KEYS, where)
    if data.get("name") is not None:
        _str(data["name"], where + ".name", 64)
    wins = data.get("windows")
    if not isinstance(wins, list) or not 1 <= len(wins) <= MAX_WINDOWS:
        _fail(where + ".windows", "must be a list of 1 to %d windows" % MAX_WINDOWS)
    out = [_window(w, "%s.windows[%d]" % (where, i)) for i, w in enumerate(wins)]
    idx = [w.index for w in out if w.index is not None]
    if len(idx) != len(set(idx)):
        _fail(where + ".windows", "two windows have the same index")
    return out


def resolve_cwd(cwd, base):
    """A pane's directory: ``~`` expanded, a relative path taken from
    ``base``; None when none was given."""
    if cwd is None:
        return None
    cwd = os.path.expanduser(cwd)
    if not posixpath.isabs(cwd):
        cwd = posixpath.join(base or "/", cwd)
    return posixpath.normpath(cwd)


# ---- files --------------------------------------------------------------------------
def layouts_dir():
    return os.path.join(paths.config_dir_path(), "layouts")


def _check_owner(st, what, path):
    if os.name != "posix":              # conmux runs on Linux only; the tests import it elsewhere
        return
    if st.st_uid != os.getuid():
        raise LayoutError("%s %s is not owned by you: refused" % (what, path))
    if st.st_mode & 0o022:
        raise LayoutError("%s %s is writable by others: refused (chmod go-w)" % (what, path))


def _path_of(name, base=None):
    try:
        paths.valid_name(name)
    except paths.PathError as e:
        raise LayoutError(str(e))
    return os.path.join(base or layouts_dir(), name + ".json")


def load_file(name, base=None):
    """The layout file ``NAME.json`` of the user's layouts directory, parsed
    and validated: ``(data dict, [WindowSpec])``. Raises ``LayoutError``
    (clear, naming the file) when it is missing, not owned by the user,
    writable by others, too large, not JSON or not a valid layout."""
    path = _path_of(name, base)
    d = os.path.dirname(path)
    try:
        _check_owner(os.stat(d), "layouts directory", d)
    except FileNotFoundError:
        raise LayoutError("no layout %r: %s does not exist" % (name, path))
    except OSError as e:
        raise LayoutError("cannot read %s: %s" % (d, e.strerror or e))
    try:
        fd = os.open(path, os.O_RDONLY | _O_CLOEXEC | _O_NONBLOCK | _O_BINARY)
    except FileNotFoundError:
        raise LayoutError("no layout %r: %s does not exist" % (name, path))
    except OSError as e:
        raise LayoutError("cannot read %s: %s" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise LayoutError("%s is not a regular file" % path)
        _check_owner(st, "layout file", path)
        if st.st_size > MAX_FILE:
            raise LayoutError("%s is larger than %d KiB" % (path, MAX_FILE >> 10))
        raw = os.read(fd, MAX_FILE + 1)
    except OSError as e:
        raise LayoutError("cannot read %s: %s" % (path, e.strerror or e))
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise LayoutError("%s is not valid JSON: %s" % (path, e))
    try:
        return data, parse(data, os.path.basename(path))
    except LayoutError as e:
        raise LayoutError("%s (file %s)" % (e, path))


def list_files(base=None):
    """``[(name, error or None)]`` of the ``*.json`` files in the layouts
    directory, sorted; ``error`` is the message ``load_file`` would give."""
    d = base or layouts_dir()
    try:
        names = sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for n in names:
        try:
            load_file(n, base)
            out.append((n, None))
        except LayoutError as e:
            out.append((n, str(e)))
    return out


def save_file(name, data, base=None):
    """Write ``data`` as layout file ``NAME.json``: validated first, the
    directory created 0700, the file written 0600 to a temporary name and
    renamed (a reader never sees half of it). Returns the path."""
    parse(data, "layout")
    path = _path_of(name, base)
    d = os.path.dirname(path)
    try:
        os.makedirs(os.path.dirname(d), mode=0o700, exist_ok=True)
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        _check_owner(os.stat(d), "layouts directory", d)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC,
                     0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2) + "\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        raise LayoutError("cannot write %s: %s" % (path, e.strerror or e))
    return path


# ---- live windows to spec ---------------------------------------------------------------
def pane_cwd(pane):
    """The directory of a pane: from OSC 7 when its shell sent one (a
    ``file://host/path`` URL), else ``/proc/<pid>/cwd``; None when neither
    is known. The result is only ever used as a directory to start in."""
    url = pane.vt.cwd
    if url:
        u = urllib.parse.urlsplit(url)
        if u.scheme == "file" and u.path.startswith("/"):
            path = urllib.parse.unquote(u.path)
            if "\0" not in path and len(path) <= MAX_STR:
                return path
    if pane.pid and not pane.dead:
        try:
            path = os.readlink("/proc/%d/cwd" % pane.pid)
        except OSError:
            return None
        if path.startswith("/") and "\0" not in path and len(path) <= MAX_STR:
            return path
    return None


def _dump_node(node, panes_by_id, cwd_of, focus):
    if isinstance(node, layout.Leaf):
        p = panes_by_id[node.pane]
        out = {}
        if getattr(p, "kind", "pty") == "fm":
            # a file-manager pane has no process: its two directories are the state
            sides = p.fm["sides"]
            out["kind"] = "fm"
            # a panel on another host (F7.8) has no folder here: "/" stands in
            dirs = ["/" if sd.get("remote") is not None else sd["path"] for sd in sides]
            out["cwd"] = dirs[0]
            if dirs[1] != dirs[0]:
                out["right"] = dirs[1]
            if p.id == focus:
                out["focus"] = True
            return out
        cwd = cwd_of(p)
        if cwd:
            out["cwd"] = cwd
        if p.restart:
            out["command"] = list(p.restart)
        title = valid_title(p.vt.title) if p.vt.title else ""
        if title:
            out["title"] = title
        if p.id == focus:
            out["focus"] = True
        return out
    return {"split": node.dir, "ratios": [round(r, 4) for r in node.ratios],
            "children": [_dump_node(c, panes_by_id, cwd_of, focus) for c in node.children]}


def window_to_spec(w, cwd_of=pane_cwd, include_index=False, active=False):
    """The window ``w`` as a layout-file window object: split structure and
    ratios, per pane the directory, the command that was declared for it
    (``pane.restart``: given in a layout file or by the user, never guessed
    from what runs) and its title. The zoom state is not part of it."""
    d = {"name": w.name}
    if include_index:
        d["index"] = w.index
    if active:
        d["active"] = True
    d["layout"] = _dump_node(w.tree, w.panes, cwd_of,
                             w.active if len(layout.leaves(w.tree)) > 1 else 0)
    return d


def session_to_spec(s, cwd_of=pane_cwd):
    """The session's windows as a layout file (``windows`` with ``index``,
    the shown one ``active``)."""
    return {"version": VERSION, "name": s.name,
            "windows": [window_to_spec(w, cwd_of, True, w is s.active) for w in s.windows]}
