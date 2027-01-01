"""
places.py - the folders a file picker offers beside its list: home folders,
drives, pinned folders and recent folders. No drawing and no translation.

``known_folders()`` and ``drives()`` ask the system and may block (a network
drive, a slow mount): call them on a worker thread.

Pins and the recent folders of a named application are kept in
``places.json`` beside ``config.json``::

    {"pins": ["..."], "recent": {"<app name>": ["..."]}}

Recent folders without an application name are kept in memory only. A file
that cannot be read or written is ignored with a logged warning; a file that
does not parse is kept as ``places.json.bad`` when it is replaced.

Every change reads the file and replaces it as a whole, without a lock. When
two applications write at the same moment, one of the two changes may be lost:
the last writer wins. The file stays valid.
"""
import json
import os
import posixpath
import re
import shutil
import sys
import time
from typing import NamedTuple, Optional

from . import config

__all__ = ["Place", "RECENT_MAX", "known_folders", "drives", "store_path", "pins",
           "set_pin", "recent", "add_recent"]

RECENT_MAX = 5


class Place(NamedTuple):
    kind: str               # "home" "desktop" "documents" "downloads" "pin" "recent" "drive"
    path: str
    name: str = ""          # the last part of the path, "C:" for a drive; the picker translates by kind
    free: Optional[int] = None      # bytes, fixed drives only
    network: bool = False


_WINDOWS = sys.platform == "win32"
_memory = []                        # recent folders of an application without a name
_session = {}                       # app name -> recent folders, as of this run
_unsaved = set()                    # app names whose list did not reach the file

# kind -> (Windows known folder id, user-dirs.dirs key, English name)
_FOLDERS = {
    "home": ("5E6C858F-0E22-4760-9AFE-EA3317B67173", None, None),
    "desktop": ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "XDG_DESKTOP_DIR", "Desktop"),
    "documents": ("FDD39AD0-238F-46AF-ADB4-6C85480369C7", "XDG_DOCUMENTS_DIR", "Documents"),
    "downloads": ("374DE290-123F-4565-9164-39C4925E467B", "XDG_DOWNLOAD_DIR", "Downloads"),
}

# GetDriveTypeW answers
_FIXED = 3
_REMOTE = 4


# -- system calls -------------------------------------------------------------

def _home():
    return os.path.expanduser("~")


def _win_folder(kind):
    """The path of a Windows known folder, or None."""
    import ctypes
    import uuid
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(_FOLDERS[kind][0]).bytes_le)
    out = ctypes.c_void_p()
    try:
        shell = ctypes.WinDLL("shell32")
        ole = ctypes.WinDLL("ole32")
        shell.SHGetKnownFolderPath.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p)]
        shell.SHGetKnownFolderPath.restype = ctypes.c_long
        ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole.CoTaskMemFree.restype = None
        # 0x4000 KF_FLAG_DONT_VERIFY: whether it exists is checked by the caller
        failed = shell.SHGetKnownFolderPath(ctypes.byref(guid), 0x4000, None,
                                            ctypes.byref(out))
        try:
            return None if failed or not out.value else ctypes.wstring_at(out.value)
        finally:
            ole.CoTaskMemFree(out)
    except OSError:
        return None


def _logical_drives():
    """A bit for each drive letter in use, bit 0 for ``A:``."""
    import ctypes
    fn = ctypes.WinDLL("kernel32").GetLogicalDrives
    fn.argtypes = []
    fn.restype = ctypes.c_uint32
    return fn()


def _drive_type(root):
    """GetDriveTypeW. It does not touch the medium or the network."""
    import ctypes
    fn = ctypes.WinDLL("kernel32").GetDriveTypeW
    fn.argtypes = [ctypes.c_wchar_p]
    fn.restype = ctypes.c_uint32
    return fn(root)


def _user_dirs():
    """``user-dirs.dirs`` as {key: path}; {} when there is none."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
    try:
        with open(os.path.join(base, "user-dirs.dirs"), encoding="utf-8",
                  errors="surrogateescape") as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        key, eq, value = line.strip().partition("=")
        if not eq or len(value) < 2 or value[0] != '"' or value[-1] != '"':
            continue
        value = value[1:-1]
        relative = value == "$HOME" or value.startswith("$HOME/")
        if relative:
            value = value[len("$HOME"):]
        # the file is written for the shell: a backslash quotes the next character
        value = re.sub(r"\\(.)", r"\1", value)
        if relative:
            value = _home() + value
        elif not value.startswith("/"):
            continue
        out[key] = os.path.normpath(value)
    return out


def _listdir(path):
    return os.listdir(path)


def _user():
    import getpass
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return ""


def _free(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


# -- folders and drives -------------------------------------------------------

def _name(path):
    """The last part of ``path``; the whole of a root."""
    return os.path.basename(path.rstrip("/" + os.sep)) or path


def known_folders(ask=None):
    """Home, Desktop, Documents and Downloads as the system names them, those
    that exist. May block: call it on a worker. ``ask(path) -> bool``: may the
    disk be asked about this one? A folder it says no to is in the list without
    a look."""
    home = _home()
    if _WINDOWS:
        home = _win_folder("home") or home
        found = {kind: _win_folder(kind) for kind in _FOLDERS if kind != "home"}
    else:
        listed = _user_dirs()
        found = {kind: listed.get(key) or os.path.join(home, english)
                 for kind, (_, key, english) in _FOLDERS.items() if key}
        # user-dirs: a folder set to the home folder is switched off
        found = {kind: path for kind, path in found.items()
                 if os.path.normpath(path) != os.path.normpath(home)}
    found = dict(found, home=home)
    return [Place(kind, found[kind], _name(found[kind])) for kind in _FOLDERS
            if found.get(kind) and ((ask is not None and not ask(found[kind]))
                                    or os.path.isdir(found[kind]))]


def _windows_drives():
    mask = _logical_drives()
    out = []
    for i in range(26):
        if not mask >> i & 1:
            continue
        name = chr(ord("A") + i) + ":"
        root = name + "\\"
        kind = _drive_type(root)
        out.append(Place("drive", root, name,
                         _free(root) if kind == _FIXED else None, kind == _REMOTE))
    return out


def _posix_drives():
    # no drive types here: free space is asked of "/" alone, so that a dead
    # network mount is not asked anything more than whether it is mounted
    out = [Place("drive", "/", "/", _free("/"))]
    user = _user()
    folders = ["/media"]
    if user:
        folders += ["/media/" + user, "/run/media/" + user]
    for folder in folders + ["/mnt", "/Volumes"]:
        try:
            names = sorted(_listdir(folder))
        except OSError:
            continue
        for name in names:
            path = posixpath.join(folder, name)
            if os.path.ismount(path):
                out.append(Place("drive", path, name))
    return out


def drives():
    """The drive letters on Windows; ``/`` and the mounted volumes elsewhere.
    May block: call it on a worker."""
    return _windows_drives() if _WINDOWS else _posix_drives()


# -- pins and recent folders --------------------------------------------------

def store_path():
    """``places.json`` in the folder of the config file."""
    return os.path.join(os.path.dirname(config.path()), "places.json")


def _warn(what, p, error):
    import logging
    logging.getLogger("console_ui.places").warning("places: %s %s (%s)", what, p, error)


class _Broken(dict):
    """The empty document that stands for a file which is not one."""


def _read():
    """The whole document: {} when there is none, ``_Broken`` when the file is
    not one, None when it is there and cannot be read (then it must not be
    written)."""
    p = store_path()
    try:
        # -sig: some editors put a byte order mark in front
        with open(p, encoding="utf-8-sig") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except OSError as e:
        _warn("cannot read", p, e)
        return None
    except (ValueError, RecursionError) as e:
        _warn("ignoring", p, e)
        return _Broken()
    if not isinstance(raw, dict):
        _warn("ignoring", p, "not an object")
        return _Broken()
    return raw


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


def _create(folder, tries=5):
    """A new file in ``folder``: (descriptor, name). Not ``tempfile.mkstemp``:
    on Windows it takes a folder that refuses new files for a name already
    taken, and tries again without end."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for attempt in range(tries):
        name = os.path.join(folder, "places-%d-%s.tmp" % (os.getpid(),
                                                          os.urandom(4).hex()))
        try:
            return os.open(name, flags, 0o600), name
        except FileExistsError:
            if attempt == tries - 1:
                raise


def _write(raw):
    """Replace the file with ``raw``. False, with a warning, when it cannot."""
    p = store_path()
    folder = os.path.dirname(p) or "."
    tmp = None
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = _create(folder)
        # backslashreplace: a file name that is not Unicode becomes a JSON escape
        with open(fd, "w", encoding="utf-8", errors="backslashreplace",
                  newline="\n") as f:
            json.dump(raw, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if isinstance(raw, _Broken):    # keep what is about to be replaced
            try:
                os.replace(p, p + ".bad")
            except OSError:
                pass
        _replace(tmp, p)
        tmp = None
    except OSError as e:
        _warn("cannot write", p, e)
        return False
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return True


def _paths(value):
    """The str entries of a list; [] for anything else."""
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def _without(paths, path):
    key = os.path.normcase(path)
    return [p for p in paths if os.path.normcase(p) != key]


def _newest(paths, path):
    return ([path] + _without(paths, path))[:RECENT_MAX]


def pins():
    """The pinned folders, in the order they were pinned."""
    return _paths((_read() or {}).get("pins"))


def set_pin(path, on=True):
    """Pin a folder, or unpin it with ``on=False``. False when that could not
    be saved."""
    path, on = os.fspath(path), bool(on)
    raw = _read()
    if raw is None:
        return False
    old = _paths(raw.get("pins"))
    rest = _without(old, path)
    if on == (len(rest) != len(old)):
        return True                 # already so
    raw["pins"] = old + [path] if on else rest
    return _write(raw)


def _saved(raw, app_name):
    """The list the document holds for ``app_name``, or None."""
    recent_ = raw.get("recent") if raw else None
    entry = recent_.get(app_name) if isinstance(recent_, dict) else None
    return _paths(entry)[:RECENT_MAX] if isinstance(entry, list) else None


def _current(raw, app_name):
    """The file's list, or the one in memory when the file has none or is
    behind it."""
    saved = None if app_name in _unsaved else _saved(raw, app_name)
    return list(_session.get(app_name, [])) if saved is None else saved


def recent(app_name=None):
    """The recent folders, newest first: those in memory, or those saved for
    ``app_name``."""
    if not app_name:
        return list(_memory)
    return _current(None if app_name in _unsaved else _read(), app_name)


def add_recent(path, app_name=None):
    """Remember a folder a file was chosen from: in memory, or in
    ``places.json`` under ``app_name``. A list that cannot be saved still
    lasts until the program ends."""
    path = os.fspath(path)
    if not app_name:
        _memory[:] = _newest(_memory, path)
        return
    raw = _read()
    newest = _session[app_name] = _newest(_current(raw, app_name), path)
    if raw is not None:
        if not isinstance(raw.get("recent"), dict):
            raw["recent"] = {}
        raw["recent"][app_name] = newest
        if _write(raw):
            _unsaved.discard(app_name)
            return
    _unsaved.add(app_name)
