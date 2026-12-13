"""The file-manager model of one pane (F3): what the server keeps so that
detach, reattach from another client and (F6.1) a server restart show the
same panels, cursor and selection.

One plain, JSON-serialisable structure (dicts, lists, str, int, bool,
None), nothing else, so F6.1 can write it to disk as it is::

    {"v": 1,
     "sides": [side, side],         # left, right (as the panels stand now)
     "active": 0,                   # the side that has the keys
     "panels": True,                # False: Ctrl+O, the companion shell full size
     "show": [True, True],          # Ctrl+F1 / Ctrl+F2: left / right panel shown
     "shell": False,                # the pane's own shell runs (server-owned)
     "quick": False,                # Ctrl+Q: the passive panel shows the file under the cursor
     "viewer": None,                # F3: the file viewer over the panels, or None
     "editor": None}                # F4: {"path": ...} of the file the pane edits (F4.2)

    viewer = {"path": "/home/u/log",  # the file shown (F4.1)
              "offset": 0,          # byte offset of the first line shown
              "wrap": True, "hex": False, "follow": False,
              "encoding": "utf-8",  # one of VIEW_ENCODINGS
              "search": ""}         # the last search, as typed ("hex:..", "re:..")

    side = {"path": "/home/u",      # os.fsdecode of the raw bytes (surrogateescape)
            "sort": "name",         # name ext mtime size unsorted
            "desc": False,          # the order turned round
            "dirs_first": True,
            "hide_dot": False,      # names starting with "." left out
            "view": "full",         # brief medium full wide detailed
            "cursor": "file.txt",   # name under the cursor, or None
            "sel": {"a.txt": 12},   # selected names -> size (None = unknown)
            "sel_all": False,       # True: every name except those in "sel"
            "arc": None,            # F5.1: inside an archive (then "path" is the
                                    # directory holding the archive file)
            "remote": None}         # F7.8: None, or {"host": "user@host", "server": "default",
                                    # "by": client id} -- the panel shows that host's file
                                    # system (then "path" is a path there); "by" is the
                                    # connection that holds the link (0: none, the server
                                    # clears it when that client goes)

    arc = {"chain": ["/home/u/a.zip", "nested.tar"],   # the archive file, nested members
           "inner": "dir/sub"}      # the folder inside the innermost archive ("" its top)

The viewer of an archive member has ``"arc": {"chain": [...], "member":
"dir/file"}`` and ``"path"`` the archive file.

Names and paths are ``str`` decoded from the raw bytes with
``surrogateescape`` (``b2s``), as in the FS messages: a name that is not
UTF-8 keeps its bytes (``s2b`` gives them back) and survives JSON written
ASCII-only.

Changes travel as *patches* (``diff`` makes one, ``apply_patch`` applies
and validates one)::

    {"active": 1, "panels": False, "show": [True, False], "shell": True, "quick": True,
     "viewer": {...} or None,         # replaces the whole viewer state
     "sides": {"0": {"path": ..., "cursor": ..., "sel": {...}, "sel_all": False,
                     "sel_add": {"b": None}, "sel_del": ["a"]}}}

``sel`` replaces the selection, ``sel_add`` / ``sel_del`` change it.

Also here, because the server and the client both need them and neither
may import the other: the text shown for a name (``display_name``), the
shell quoting of a path for an injected ``cd`` (``cd_command``,
``shell_word``), OSC 7 parsing and the tracker that tells whether the
companion shell's command line is empty (``LineTracker``).

Standard library only; imports nothing from console_ui or the server.
"""
import posixpath
import re

__all__ = ["VERSION", "SORT_KEYS", "VIEWS", "VIEW_ENCODINGS", "PatchError", "b2s", "s2b", "new_side",
           "new_model", "copy_model", "check_model", "apply_patch", "diff", "patch_fields",
           "display_name", "shell_word", "cd_command", "shell_kind", "parse_osc7",
           "LineTracker", "parent_of", "join"]

VERSION = 1
SORT_KEYS = ("name", "ext", "mtime", "size", "unsorted")
VIEWS = ("brief", "medium", "full", "wide", "detailed")
#: the encodings the viewer decodes (``console_ui.widgets_view.ENCODINGS``)
VIEW_ENCODINGS = ("utf-8", "latin-1", "cp1250", "cp437")
#: characters of a remembered search
MAX_SEARCH = 4096
#: bytes of a path (as the FS messages allow)
MAX_PATH = 65536
#: bytes of a name
MAX_NAME = 4096
#: selected names at most
MAX_SEL = 1000000
_SIDE_BOOLS = ("desc", "dirs_first", "hide_dot", "sel_all")


class PatchError(ValueError):
    """A patch (or a model) that does not have the shape above."""


# ---- names -----------------------------------------------------------------------

def b2s(b):
    """Raw bytes of a name or path -> str (surrogateescape)."""
    return bytes(b).decode("utf-8", "surrogateescape")


def s2b(s):
    """str from ``b2s`` -> the raw bytes again."""
    return s.encode("utf-8", "surrogateescape")


def parent_of(path):
    """The directory above ``path`` (str or bytes); "/" stays "/"."""
    sep = b"/" if isinstance(path, bytes) else "/"
    p = path.rstrip(sep) or sep
    head = posixpath.dirname(p)
    return head or sep


def join(path, name):
    """``path`` + "/" + ``name`` (both str or both bytes)."""
    sep = b"/" if isinstance(path, bytes) else "/"
    return path.rstrip(sep) + sep + name


_BIDI = frozenset(list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)) +
                  [0x200E, 0x200F, 0x061C])


def display_name(name):
    """A name as text that is safe to draw: bytes that are not UTF-8 as
    ``\\xNN``, control characters (C0, DEL, C1) as ``\\xNN``, bidi controls
    and other unprintable characters as ``\\uNNNN``. The name is data: no
    character of it reaches the terminal as a control."""
    if name.isprintable():
        return name
    out = []
    for ch in name:
        o = ord(ch)
        if ch.isprintable() and o not in _BIDI:
            out.append(ch)
        elif 0xDC80 <= o <= 0xDCFF:
            out.append("\\x%02x" % (o - 0xDC00))
        elif o < 0x100:
            out.append("\\x%02x" % o)
        else:
            out.append("\\u%04x" % o if o < 0x10000 else "\\U%08x" % o)
    return "".join(out)


# ---- the model -------------------------------------------------------------------

def new_side(path="/"):
    return {"path": path, "sort": "name", "desc": False, "dirs_first": True,
            "hide_dot": False, "view": "full", "cursor": None, "sel": {}, "sel_all": False,
            "arc": None, "remote": None}


def new_model(left="/", right=None):
    """A fresh model: both panels on ``left`` unless ``right`` is given."""
    return {"v": VERSION, "sides": [new_side(left), new_side(right or left)], "active": 0,
            "panels": True, "show": [True, True], "shell": False, "quick": False,
            "viewer": None, "editor": None}


def new_viewer(path):
    """The viewer state of a file just opened."""
    return {"path": path, "offset": 0, "wrap": True, "hex": False, "follow": False,
            "encoding": "utf-8", "search": ""}


def copy_model(m):
    """A copy that shares nothing mutable with ``m``."""
    out = dict(m)
    out["sides"] = [dict(s, sel=dict(s["sel"]),
                         remote=dict(s["remote"]) if s.get("remote") else None)
                    for s in m["sides"]]
    out["show"] = list(m["show"])
    if m.get("viewer"):
        out["viewer"] = dict(m["viewer"])
    if m.get("editor"):
        out["editor"] = dict(m["editor"])
    return out


def _path(v):
    if not isinstance(v, str) or not v.startswith("/") or "\0" in v:
        raise PatchError("path must be an absolute path without NUL")
    if len(s2b(v)) > MAX_PATH:
        raise PatchError("path longer than %d bytes" % MAX_PATH)
    return v


def _name(v):
    if not isinstance(v, str) or not v or "\0" in v or "/" in v:
        raise PatchError("a name must be a non-empty str without NUL or /")
    if len(v) > MAX_NAME:
        raise PatchError("name longer than %d bytes" % MAX_NAME)
    return v


def _size(v):
    if v is None:
        return None
    if type(v) is not int or v < 0:
        raise PatchError("a size must be a non-negative int or null")
    return v


def _sel(v):
    if not isinstance(v, dict) or len(v) > MAX_SEL:
        raise PatchError("sel must be an object of at most %d names" % MAX_SEL)
    for k, s in v.items():
        _name(k)
        _size(s)
    return v


def _bool(v, what):
    if not isinstance(v, bool):
        raise PatchError("%s must be true or false" % what)
    return v


_VIEWER_BOOLS = ("wrap", "hex", "follow")
#: levels of an archive chain (the file, then nested archives; proto.MAX_ARC_LEVELS)
MAX_ARC_LEVELS = 3


def _arc_chain(v):
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_ARC_LEVELS:
        raise PatchError("an archive chain is a list of 1 to %d paths" % MAX_ARC_LEVELS)
    out = [_path(v[0])]
    for m in v[1:]:
        if not isinstance(m, str) or not m or "\0" in m or len(s2b(m)) > MAX_PATH:
            raise PatchError("an archive member is a non-empty str without NUL")
        out.append(m)
    return out


def _arc(v, key="inner"):
    """A side's ``arc`` (key "inner") or a viewer's (key "member"), or None."""
    if v is None:
        return None
    if not isinstance(v, dict) or set(v) != {"chain", key}:
        raise PatchError("arc must be {\"chain\": [...], \"%s\": ...} or null" % key)
    inner = v[key]
    if not isinstance(inner, str) or "\0" in inner or len(s2b(inner)) > MAX_PATH \
            or (key == "member" and not inner):
        raise PatchError("arc %s must be a str without NUL" % key)
    return {"chain": _arc_chain(v["chain"]), key: inner}


def remote_spec(v):
    """A side's ``remote`` (None, or ``{"host", "server", "by"}``) checked.
    The host goes through the same check as ``attach --ssh`` (a plain
    ``[user@]host``, never an ssh option), the server name through
    ``paths.valid_name``."""
    if v is None:
        return None
    if not isinstance(v, dict) or not set(v) <= {"host", "server", "by"} \
            or not {"host", "server"} <= set(v):
        raise PatchError("remote must be {\"host\": ..., \"server\": ..., \"by\": ...} or null")
    from conmux import paths, sshlink
    try:
        host = sshlink.valid_host(v["host"])
        server = paths.valid_name(v["server"])
    except (sshlink.SshError, paths.PathError) as e:
        raise PatchError("remote: %s" % e)
    by = v.get("by", 0)
    if type(by) is not int or not 0 <= by < (1 << 31):
        raise PatchError("remote by must be a client id")
    return {"host": host, "server": server, "by": by}


def _viewer(v):
    """A viewer state (or None) checked, missing fields filled in."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise PatchError("viewer must be an object or null")
    out = new_viewer(_path(v.get("path")))
    for k, x in v.items():
        if k == "path":
            continue
        if k == "offset":
            if type(x) is not int or not 0 <= x < (1 << 63):
                raise PatchError("viewer offset must be a non-negative int")
        elif k in _VIEWER_BOOLS:
            _bool(x, "viewer " + k)
        elif k == "encoding":
            if x not in VIEW_ENCODINGS:
                raise PatchError("viewer encoding must be one of %s" % ", ".join(VIEW_ENCODINGS))
        elif k == "search":
            if not isinstance(x, str) or "\0" in x or len(x) > MAX_SEARCH:
                raise PatchError("viewer search must be text of at most %d characters" % MAX_SEARCH)
        elif k == "arc":
            x = _arc(x, "member")
        else:
            raise PatchError("unknown viewer field %r" % (k,))
        out[k] = x
    return out


def _editor(v):
    """The editor field (or None) checked: ``{"path": ...}``."""
    if v is None:
        return None
    if not isinstance(v, dict) or set(v) != {"path"}:
        raise PatchError("editor must be {\"path\": ...} or null")
    return {"path": _path(v["path"])}


def _side_patch(sp):
    if not isinstance(sp, dict):
        raise PatchError("a side patch must be an object")
    out = {}
    for k, v in sp.items():
        if k == "path":
            out[k] = _path(v)
        elif k == "sort":
            if v not in SORT_KEYS:
                raise PatchError("sort must be one of %s" % ", ".join(SORT_KEYS))
            out[k] = v
        elif k == "view":
            if v not in VIEWS:
                raise PatchError("view must be one of %s" % ", ".join(VIEWS))
            out[k] = v
        elif k in _SIDE_BOOLS:
            out[k] = _bool(v, k)
        elif k == "cursor":
            out[k] = None if v is None else _name(v)
        elif k in ("sel", "sel_add"):
            out[k] = dict(_sel(v))
        elif k == "sel_del":
            if not isinstance(v, list) or len(v) > MAX_SEL:
                raise PatchError("sel_del must be a list of names")
            out[k] = [_name(x) for x in v]
        elif k == "arc":
            out[k] = _arc(v)
        elif k == "remote":
            out[k] = remote_spec(v)
        else:
            raise PatchError("unknown side field %r" % (k,))
    return out


def check_patch(patch, server=False):
    """The patch validated (a new dict); ``server`` allows server-owned
    fields ("shell"). Raises ``PatchError``."""
    if not isinstance(patch, dict):
        raise PatchError("a patch must be an object")
    out = {}
    for k, v in patch.items():
        if k == "active":
            if v not in (0, 1) or isinstance(v, bool):
                raise PatchError("active must be 0 or 1")
            out[k] = v
        elif k == "panels":
            out[k] = _bool(v, k)
        elif k == "show":
            if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, bool) for x in v)):
                raise PatchError("show must be [bool, bool]")
            out[k] = list(v)
        elif k == "shell":
            if not server:
                raise PatchError("shell is set by the server")
            out[k] = _bool(v, k)
        elif k == "quick":
            out[k] = _bool(v, k)
        elif k == "viewer":
            out[k] = _viewer(v)
        elif k == "editor":
            out[k] = _editor(v)
        elif k == "sides":
            if not isinstance(v, dict):
                raise PatchError("sides must be an object")
            sides = {}
            for i, sp in v.items():
                if i not in ("0", "1"):
                    raise PatchError("a side is \"0\" or \"1\"")
                sides[i] = _side_patch(sp)
            if sides:
                out[k] = sides
        else:
            raise PatchError("unknown field %r" % (k,))
    return out


def apply_patch(model, patch, server=False):
    """Validate ``patch`` and apply it to ``model`` in place; returns the
    validated patch (what was applied). Raises ``PatchError`` and leaves
    ``model`` untouched when anything in the patch is malformed."""
    p = check_patch(patch, server)
    for k in ("active", "panels", "shell", "quick"):
        if k in p:
            model[k] = p[k]
    for k in ("viewer", "editor"):
        if k in p:
            model[k] = dict(p[k]) if p[k] is not None else None
    if "show" in p:
        model["show"] = list(p["show"])
    for i, sp in p.get("sides", {}).items():
        side = model["sides"][int(i)]
        for k, v in sp.items():
            if k == "sel":
                side["sel"] = dict(v)
            elif k == "sel_add":
                side["sel"].update(v)
            elif k == "sel_del":
                sel = side["sel"]
                for name in v:
                    sel.pop(name, None)
            else:
                side[k] = v
        if len(side["sel"]) > MAX_SEL:
            raise PatchError("selection over %d names" % MAX_SEL)
    return p


def check_model(m):
    """A model (e.g. read back from disk) checked and completed with the
    defaults of missing fields; raises ``PatchError``."""
    if not isinstance(m, dict) or not isinstance(m.get("sides"), list) or len(m["sides"]) != 2:
        raise PatchError("not a file-manager model")
    out = new_model(_path(m["sides"][0].get("path", "/")), _path(m["sides"][1].get("path", "/")))
    patch = {k: m[k] for k in ("active", "panels", "show", "quick", "viewer", "editor")
             if k in m}
    patch["sides"] = {str(i): {k: v for k, v in m["sides"][i].items() if k != "path"}
                      for i in (0, 1)}
    apply_patch(out, patch)
    if isinstance(m.get("shell"), bool):
        out["shell"] = m["shell"]
    return out


def _side_diff(a, b):
    out = {}
    for k in ("path", "sort", "desc", "dirs_first", "hide_dot", "view", "cursor", "arc", "remote"):
        if a.get(k) != b.get(k):
            out[k] = b.get(k)
    sa, sb = a["sel"], b["sel"]
    if a["sel_all"] != b["sel_all"]:
        out["sel_all"] = b["sel_all"]
        out["sel"] = dict(sb)
    elif sa is not sb and sa != sb:
        adds = {k: v for k, v in sb.items() if k not in sa or sa[k] != v}
        dels = [k for k in sa if k not in sb]
        if len(adds) + len(dels) > max(16, len(sb)):
            out["sel"] = dict(sb)
        else:
            if adds:
                out["sel_add"] = adds
            if dels:
                out["sel_del"] = dels
    return out


def diff(old, new):
    """The patch that turns ``old`` into ``new`` ({} when they are equal)."""
    p = {}
    for k in ("active", "panels", "shell", "quick", "viewer", "editor"):
        if old.get(k) != new.get(k):
            p[k] = new.get(k)
    if list(old["show"]) != list(new["show"]):
        p["show"] = list(new["show"])
    sides = {}
    for i in (0, 1):
        sp = _side_diff(old["sides"][i], new["sides"][i])
        if sp:
            sides[str(i)] = sp
    if sides:
        p["sides"] = sides
    return p


def patch_fields(patch):
    """What a patch touches, for conflict checks on the client: a dict
    ``field -> True`` (the whole field) or ``-> set of names`` (selection
    names changed by ``sel_add`` / ``sel_del``). Fields: "active",
    "panels", "show", "shell", "0.path", "0.cursor", "0.sel" ..."""
    out = {}
    for k in ("active", "panels", "show", "shell", "quick", "viewer", "editor"):
        if k in patch:
            out[k] = True
    for i, sp in patch.get("sides", {}).items():
        for k in sp:
            if k in ("sel", "sel_all"):
                out[i + ".sel"] = True
            elif k in ("sel_add", "sel_del"):
                cur = out.get(i + ".sel")
                if cur is not True:
                    names = set(sp[k])
                    out[i + ".sel"] = names if cur is None else (cur | names)
            else:
                out[i + "." + k] = True
    return out


# ---- the companion shell ---------------------------------------------------------

#: bytes a word may hold without quoting
_PLAIN = re.compile(rb"\A[A-Za-z0-9_./,:=@%+-]+\Z")
#: bytes that may stand inside single quotes as they are (printable ASCII but ')
_SQ_OK = re.compile(rb"\A[\x20-\x26\x28-\x7e]*\Z")
#: bytes a printf format may hold as they are (no %, no \, no quotes, no space)
_PF_OK = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./,:=@+-")


def shell_kind(argv0):
    """"posix" (sh, bash, zsh, ksh, dash ...) or "fish" for the shell
    ``argv0`` (a path or a name, str or bytes)."""
    if isinstance(argv0, bytes):
        argv0 = b2s(argv0)
    base = posixpath.basename(argv0 or "").lstrip("-")
    return "fish" if base.startswith("fish") else "posix"


def shell_word(data, kind="posix"):
    """``data`` (bytes: a name or a path) as one shell word, written in
    printable ASCII only, so typing it into a terminal line editor can
    neither send a control character nor depend on the locale:

    * plain when it holds only ``[A-Za-z0-9_./,:=@%+-]``;
    * in single quotes when it is printable ASCII without a single quote;
    * else (quotes, newlines, control bytes, anything not ASCII, bytes
      that are not UTF-8) ``"$(printf '...')"`` with every other byte as a
      three-digit octal escape (POSIX printf; the builtin of sh, bash,
      zsh, ksh, dash). A trailing newline, which command substitution would
      drop, is kept by ending the word in ``/.``, only for a path.

    ``kind`` "fish": plain or single quotes; None when neither fits (fish
    has no ``$(...)`` that keeps newlines: the caller does not inject)."""
    data = bytes(data)
    if data and _PLAIN.match(data):
        return data
    if _SQ_OK.match(data):
        return b"'" + data + b"'"
    if kind == "fish":
        return None
    body = data
    if body.endswith(b"\n") and body.startswith(b"/"):
        body += b"/."
    fmt = []
    for c in body:
        if c in _PF_OK:
            fmt.append(chr(c))
        else:
            fmt.append("\\%03o" % c)
    return b"\"$(printf '" + "".join(fmt).encode("ascii") + b"')\""


def cd_command(path, kind="posix"):
    """The bytes to type into the companion shell to change to ``path``
    (absolute, bytes) when its command line is empty: a leading space
    (``HISTCONTROL=ignorespace`` keeps it out of the history), ``cd --``,
    the quoted path, CR. None when the shell cannot be given the path
    safely (see ``shell_word``)."""
    w = shell_word(path, kind)
    if w is None:
        return None
    return b" cd -- " + w + b"\r"


def parse_osc7(text):
    """The path (bytes) of an OSC 7 report ``file://host/path`` (percent
    escapes decoded), or None."""
    if not isinstance(text, str) or not text.startswith("file://"):
        return None
    rest = text[7:]
    slash = rest.find("/")
    if slash < 0:
        return None
    raw = rest[slash:].encode("utf-8", "surrogateescape")
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        c = raw[i]
        if c == 0x25 and i + 2 < n and re.match(rb"[0-9A-Fa-f]{2}", raw[i + 1:i + 3]):
            out.append(int(raw[i + 1:i + 3], 16))
            i += 3
        else:
            out.append(c)
            i += 1
    if b"\0" in out:
        return None
    return bytes(out).rstrip(b"/") or b"/"


class LineTracker(object):
    """Is the companion shell's command line empty? Fed every byte written
    to the shell's PTY (keys of every client, pastes, injected text): a
    count of characters typed since the last CR, LF, Ctrl+C or Ctrl+U;
    Backspace takes one off; escape sequences (cursor keys, a bracketed
    paste's brackets) count for nothing but leave the line "unknown" once
    something was typed. ``empty`` is True only when the line is known to
    be empty, so a ``cd`` is never typed into a half-written command."""

    __slots__ = ("count", "esc", "_csi")

    def __init__(self):
        self.count = 0
        self.esc = False            # an escape sequence moved the line editor's cursor
        self._csi = 0               # 0 ground, 1 after ESC, 2 inside CSI/SS3

    @property
    def empty(self):
        return self.count == 0 and not self.esc

    def reset(self):
        self.count = 0
        self.esc = False
        self._csi = 0

    def feed(self, data):
        for c in bytes(data):
            st = self._csi
            if st == 1:
                self._csi = 2 if c in (0x5B, 0x4F) else 0      # ESC [ / ESC O
                if self.count:
                    self.esc = True
                continue
            if st == 2:
                if 0x40 <= c <= 0x7E:
                    self._csi = 0
                continue
            if c in (0x0D, 0x0A, 0x03, 0x15):                    # CR LF ^C ^U
                self.count = 0
                self.esc = False
            elif c == 0x1B:
                self._csi = 1
            elif c in (0x7F, 0x08):                              # DEL, BS
                if self.count:
                    self.count -= 1
            elif c >= 0x20:
                self.count += 1
            elif self.count:
                self.esc = True                                  # ^W, ^A ...: unknown
