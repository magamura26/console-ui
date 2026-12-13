"""The file manager's user menu (F7.6, F2) and folder hotlist: the files and
the expansion of a menu entry's command line. No UI here.

User menu, ``~/.config/conmux/usermenu.json`` (``$XDG_CONFIG_HOME/conmux``)::

    {"version": 1,
     "items": [{"title": "Edit with vim",  "hotkey": "e", "command": "vim !.!"},
               {"title": "Pack selection", "hotkey": "p",
                "command": "tar czf !/../backup.tgz !&"},
               {"title": "Compare panels",  "command": "diff -r !/ !#/"}]}

``title`` is shown in the menu, ``hotkey`` (one character, optional) picks
the entry, ``command`` is the command line. Placeholders, Far's style:

    !.!   the name of the file under the cursor
    !/    the folder of the active panel (no trailing slash)
    !#/   the folder of the other panel
    !&    the names of the selected files, or the file under the cursor when
          nothing is selected, as separate words
    !!    a literal "!"

Every value that replaces a placeholder is quoted with
``fm_model.shell_word`` (one printable ASCII word, whatever the name holds:
quotes, spaces, newlines, bytes that are not UTF-8), so a file name is data
and never becomes part of the command. The result is typed into the
companion shell's command line like a typed command line and is **not
run**: the user reads it and presses Enter. A command line holds no control
character; a file that is not owned by the user, is writable by group or
others, is not a regular file or is over 256 KiB is refused with a message,
as is a bad entry (the rest of the file is not used).

Hotlist, ``hotlist.json`` in the same directory::

    {"version": 1, "entries": [{"name": "work", "path": "/srv/work"}, ...],
     "bookmarks": {"6": "/srv/work", "7": "/var/log"}}

Paths are ``os.fsdecode`` strings; the file is written atomically with mode
0600 and read with the same ownership checks.
"""
import json
import os
import stat

from conmux import fm_model as M
from conmux import paths

__all__ = ["UserMenuError", "usermenu_path", "load_usermenu", "expand", "hotlist_path",
           "load_hotlist", "save_hotlist", "MAX_FILE"]

MAX_FILE = 256 << 10
MAX_ITEMS = 200
MAX_COMMAND = 4096


class UserMenuError(Exception):
    pass


def usermenu_path():
    return os.path.join(paths.config_dir_path(), "usermenu.json")


#: remote hosts kept in ``hosts.json`` (F7.8)
MAX_HOSTS = 30


def hotlist_path():
    return os.path.join(paths.config_dir_path(), "hotlist.json")


def _owner(st, what, path):
    if os.name != "posix":
        return
    if st.st_uid != os.getuid():
        raise UserMenuError("%s %s is not owned by you: refused" % (what, path))
    if st.st_mode & 0o022:
        raise UserMenuError("%s %s is writable by others: refused (chmod go-w)" % (what, path))


def _read_checked(path):
    """The bytes of ``path`` (None when there is no such file), after the
    checks of the module text."""
    d = os.path.dirname(path)
    try:
        _owner(os.stat(d), "directory", d)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise UserMenuError("cannot read %s: %s" % (d, e.strerror or e))
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        raise UserMenuError("cannot read %s: %s" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UserMenuError("%s is not a regular file" % path)
        _owner(st, "file", path)
        if st.st_size > MAX_FILE:
            raise UserMenuError("%s is larger than %d KiB" % (path, MAX_FILE >> 10))
        return os.read(fd, MAX_FILE + 1)
    except OSError as e:
        raise UserMenuError("cannot read %s: %s" % (path, e.strerror or e))
    finally:
        os.close(fd)


def _printable(text):
    return isinstance(text, str) and text.isprintable()


def parse_usermenu(data):
    """The entries of a decoded ``usermenu.json``: ``[{"title", "hotkey",
    "command"}]``; ``UserMenuError`` for anything wrong."""
    if not isinstance(data, dict) or data.get("version", 1) != 1:
        raise UserMenuError("usermenu.json: an object with \"version\": 1 and \"items\"")
    items = data.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise UserMenuError("usermenu.json: \"items\" is a list of at most %d entries" % MAX_ITEMS)
    out = []
    hot = set()
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise UserMenuError("usermenu.json: entry %d is not an object" % i)
        title, cmd, key = it.get("title"), it.get("command"), it.get("hotkey")
        if not _printable(title) or not title or len(title) > 100:
            raise UserMenuError("usermenu.json: entry %d needs a printable title" % i)
        if not _printable(cmd) or not cmd.strip() or len(cmd) > MAX_COMMAND:
            raise UserMenuError("usermenu.json: entry %d (%s) needs a command without "
                                "control characters" % (i, title))
        if key is not None:
            if not isinstance(key, str) or len(key) != 1 or not key.isprintable() or key == " ":
                raise UserMenuError("usermenu.json: entry %d: hotkey is one character" % i)
            if key.lower() in hot:
                raise UserMenuError("usermenu.json: hotkey %r is used twice" % key)
            hot.add(key.lower())
        out.append({"title": title, "hotkey": key, "command": cmd})
    return out


def load_usermenu(path=None):
    """The user's menu entries; ``[]`` when there is no file;
    ``UserMenuError`` when the file is refused or wrong."""
    path = path or usermenu_path()
    raw = _read_checked(path)
    if raw is None:
        return []
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise UserMenuError("%s is not valid JSON: %s" % (path, e))
    return parse_usermenu(data)


def expand(command, current, here, other, selected, kind="posix"):
    """The command line of an entry with its placeholders replaced.
    ``current`` the file name under the cursor (str or None), ``here`` and
    ``other`` the folders of the active and the other panel (str),
    ``selected`` the selected names (list of str, may be empty). Returns
    ``(text, None)`` or ``(None, why)``: a placeholder that has no value
    (no file under the cursor) or a value that cannot be quoted for the
    shell (fish and a name with a quote) refuses the entry."""
    out = []
    i = 0
    n = len(command)

    def word(value):
        w = M.shell_word(M.s2b(value), kind)
        if w is None:
            return None
        return w.decode("ascii")
    while i < n:
        c = command[i]
        if c != "!":
            out.append(c)
            i += 1
            continue
        if command.startswith("!.!", i):
            if not current:
                return None, "this entry needs a file under the cursor"
            w = word(current)
            if w is None:
                return None, "this name cannot be typed for this shell"
            out.append(w)
            i += 3
        elif command.startswith("!#/", i):
            w = word(other)
            if w is None:
                return None, "the other folder cannot be typed for this shell"
            out.append(w)
            i += 3
        elif command.startswith("!/", i):
            w = word(here)
            if w is None:
                return None, "the folder cannot be typed for this shell"
            out.append(w)
            i += 2
        elif command.startswith("!&", i):
            names = list(selected) or ([current] if current else [])
            if not names:
                return None, "this entry needs a selection or a file under the cursor"
            ws = [word(x) for x in names]
            if any(w is None for w in ws):
                return None, "a selected name cannot be typed for this shell"
            out.append(" ".join(ws))
            i += 2
        elif command.startswith("!!", i):
            out.append("!")
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out), None


# ---- the hotlist ---------------------------------------------------------------------------

def _clean_path(p):
    return isinstance(p, str) and p.startswith("/") and "\0" not in p and len(p) < 4096


def load_hotlist(path=None):
    """``{"entries": [{"name", "path"}], "bookmarks": {"6": path}}``; empty
    when there is no file; ``UserMenuError`` when the file is refused or
    wrong."""
    path = path or hotlist_path()
    raw = _read_checked(path)
    empty = {"entries": [], "bookmarks": {}}
    if raw is None:
        return empty
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise UserMenuError("%s is not valid JSON: %s" % (path, e))
    if not isinstance(data, dict):
        raise UserMenuError("%s: an object is expected" % path)
    entries = []
    for e in data.get("entries") or []:
        if (isinstance(e, dict) and _clean_path(e.get("path"))
                and isinstance(e.get("name"), str)):
            entries.append({"name": e["name"][:200], "path": e["path"]})
    marks = {}
    for k, v in (data.get("bookmarks") or {}).items():
        if k in tuple("0123456789") and _clean_path(v):
            marks[k] = v
    return {"entries": entries[:1000], "bookmarks": marks}


def hosts_path():
    return os.path.join(paths.config_dir_path(), "hosts.json")


def load_hosts(path=None):
    """The remote hosts used before (F7.8), newest first: ``[{"host",
    "server"}]``. Same file rules as the hotlist (owner, permissions, size);
    a host that ``attach --ssh`` would refuse is dropped. Empty when there is
    no file; ``UserMenuError`` when the file is refused or not JSON."""
    path = path or hosts_path()
    raw = _read_checked(path)
    if raw is None:
        return []
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise UserMenuError("%s is not valid JSON: %s" % (path, e))
    if not isinstance(data, dict):
        raise UserMenuError("%s: an object is expected" % path)
    from conmux import sshlink
    out = []
    for h in data.get("hosts") or []:
        if not isinstance(h, dict):
            continue
        try:
            host = sshlink.valid_host(h.get("host"))
            server = paths.valid_name(h.get("server", paths.DEFAULT_NAME))
        except (sshlink.SshError, paths.PathError):
            continue
        out.append({"host": host, "server": server})
    return out[:MAX_HOSTS]


def save_hosts(hosts, path=None):
    """Write the host list as ``save_hotlist`` writes the hotlist (0600, atomic)."""
    path = path or hosts_path()
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    data = {"version": 1, "hosts": list(hosts)[:MAX_HOSTS]}
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        os.write(fd, (json.dumps(data, indent=1, ensure_ascii=True) + "\n").encode("ascii"))
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp, path)


def save_hotlist(hot, path=None):
    """Write ``hot`` atomically (a temporary file, ``fsync``, rename) with
    mode 0600 in the config directory (made 0700 when it is new)."""
    path = path or hotlist_path()
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    data = {"version": 1, "entries": hot.get("entries", []), "bookmarks": hot.get("bookmarks", {})}
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        os.write(fd, (json.dumps(data, indent=1, ensure_ascii=True) + "\n").encode("ascii"))
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp, path)
