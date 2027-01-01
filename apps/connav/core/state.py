"""ConNAV's state files: history, hotlist, temp panels, layouts.

They are JSON files in the folder ``connav`` beside console_ui's config file
(``%APPDATA%\\conui\\connav`` on Windows, ``~/.config/conui/connav``
elsewhere; ``$CONUI_CONFIG`` moves both). Settings are not among them: they
are the ``connav`` block of the config file itself, which ``settings`` reads
and ``change_settings`` writes.

    state.save("history", {"version": 1, "folders": [...]})    # None, or why not
    state.load("history", default={})

A file that is missing, damaged, too large, a link, or not the user's own
reads as the default: state is a convenience, never a reason to stop. A
save writes a new file with a random name beside the old one, readable by
the user only, and moves it over the old one in one step, so a reader sees
the old file or the new one and never half of one. The bytes are on the disk
before the name moves (``fsync``), so that holds after a power cut too. What
would be larger than ``MAX_BYTES`` is not saved: ``load`` would not read it.

``save`` runs on the thread that calls it. On Windows it can keep that
thread for up to half a second (``_PATIENCE``) when another program has the
old file open, because an open file cannot be replaced there; it tries
again that long and then gives up with a reason.

The folder is also where ConNAV keeps private copies of files for other
programs (``features._outside``). The file engine makes and removes those;
``claim`` gives the name of a folder for them that nobody can guess, and holds
a lock beside it for as long as this ConNAV runs, so that ``unclaimed`` at the
next start finds the folders of a ConNAV that died and no others.

A shell of the sh family gets a start file from here (``shell_file``): a script
of ConNAV's, for the user only, with a name nobody can guess. It is removed as
soon as the shell has read it.

This is the one module of ConNAV that reads and writes files itself; every
other file is the file engine's business. Standard library and
``console_ui.config`` only.
"""
import json
import os
import re
import secrets
import stat
import sys
import threading
import time

from console_ui import config

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

__all__ = ["StateError", "MAX_BYTES", "LOCK", "Claim", "state_dir", "path", "exists", "load", "save",
           "remove", "settings", "change_settings", "claim", "unclaimed", "new_file", "shell_file",
           "drop"]

#: Held while the config file is read and written again: two writers on two
#: worker threads would else drop what the other one wrote.
LOCK = threading.RLock()

#: Bytes a state file has at most: a larger one is not written and not read.
MAX_BYTES = 16 * 1024 * 1024
FOLDER = "connav"

_WINDOWS = sys.platform == "win32"
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_LEFTOVER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.json\.[0-9a-f]{16}\.tmp\Z|"
                       r"shell-[0-9a-f]{32}\.sh\Z")
#: What a write of the secret store that died left (the engine writes that
#: file itself, through its part file: ``core/secret_store.py``): a copy of
#: the store under the master password of that moment. The store removes it
#: at its next write; this is for a run in which it writes nothing.
_PARTS = re.compile(r"secrets\.json(~[0-9a-f]{16})?\.connav-part\Z")
#: Seconds after which a temporary file of a run that died is removed.
_STALE = 3600.0
#: How long a save waits for another program that holds the old file open
#: (Windows only: there an open file cannot be replaced).
_PATIENCE = 0.5
_REPARSE = 0x400                # FILE_ATTRIBUTE_REPARSE_POINT
_swept = set()
_CLAIM = re.compile(r"open-[0-9a-f]{32}\.lock\Z")


class StateError(Exception):
    """The state folder cannot be used, or a name is not a state name."""


def _folder_path():
    return os.path.join(os.path.dirname(os.path.abspath(config.path())), FOLDER)


def _is_link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _ours(st):
    return _WINDOWS or st.st_uid == os.getuid()


def state_dir():
    """The state folder, created (for the user only) when missing and
    checked: a real folder of the user's, not a link, that nobody else can
    write to. Raises ``StateError``."""
    d = _folder_path()
    try:
        os.makedirs(os.path.dirname(d), exist_ok=True)
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(d)
    except OSError as e:
        raise StateError("%s: %s" % (d, e.strerror or e))
    if _is_link(st):
        raise StateError("%s is a link" % d)
    if not stat.S_ISDIR(st.st_mode):
        raise StateError("%s is not a folder" % d)
    if not _ours(st):
        raise StateError("%s is not yours" % d)
    if not _WINDOWS and st.st_mode & 0o022:
        raise StateError("%s can be written by others" % d)
    return d


def path(name):
    """The path of the state file ``name`` ("history": ``history.json``);
    makes and checks the folder. Raises ``StateError``."""
    if not (isinstance(name, str) and _NAME.match(name)):
        raise StateError("%r is not a state name (a-z, 0-9, _ and -, at most 64)" % (name,))
    return os.path.join(state_dir(), name + ".json")


def exists(name):
    """Is there anything at the place of the state file ``name``, readable or
    not? True also when that cannot be told."""
    try:
        os.lstat(path(name))
    except FileNotFoundError:
        return False
    except (OSError, StateError):
        pass
    return True


def _same(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _read(p):
    """The bytes of ``p``, None unless it is a plain file of the user's of
    at most ``MAX_BYTES`` (the entry itself: a link is not followed)."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | \
        getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOINHERIT", 0)
    try:
        before = os.lstat(p)
        if _is_link(before) or not stat.S_ISREG(before.st_mode):
            return None
        fd = os.open(p, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        # the file that was opened is the entry that was looked at
        if not stat.S_ISREG(st.st_mode) or not _ours(st) or not _same(st, before) \
                or st.st_size > MAX_BYTES:
            return None
        parts, n = [], 0
        while n <= MAX_BYTES:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            parts.append(chunk)
            n += len(chunk)
        return None if n > MAX_BYTES else b"".join(parts)
    except OSError:
        return None
    finally:
        os.close(fd)


def load(name, default=None):
    """What the state file ``name`` holds, parsed; ``default`` when there is
    no usable file (see the module text)."""
    try:
        p = path(name)
    except StateError:
        return default
    raw = _read(p)
    if raw is None:
        return default
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return default


def _create(tmp):
    """A new file ``tmp`` for the user only, open for writing. Never an
    existing file, and never what a link at that name points to."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | \
        getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOINHERIT", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        # Windows creates through a link to nothing; the name is random, so
        # nobody can have put one there, but look all the same
        at = os.lstat(tmp)
        if _is_link(at) or not _same(os.fstat(fd), at):
            raise OSError("%s is not the file that was created" % tmp)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _replace(tmp, p):
    """Move ``tmp`` over ``p``. On Windows, while another program holds ``p``
    open: try again for ``_PATIENCE`` seconds, sleeping in between (the
    caller's thread waits that long), then raise."""
    end = time.monotonic() + _PATIENCE
    while True:
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if not _WINDOWS or time.monotonic() >= end:
                raise
            time.sleep(0.01)


def _sweep(d):
    """Remove the temporary files that runs which died left in ``d``: once
    per folder and run, plain files of the user's only, an hour old."""
    if d in _swept:
        return
    _swept.add(d)
    try:
        names = os.listdir(d)
    except OSError:
        return
    old = time.time() - _STALE
    for name in names:
        if not _LEFTOVER.match(name) and not _PARTS.match(name):
            continue
        p = os.path.join(d, name)
        try:
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode) and not _is_link(st) and _ours(st) and st.st_mtime < old:
                os.unlink(p)
        except OSError:
            pass


def save(name, data):
    """Store ``data`` (JSON values) as the state file ``name``. Returns None,
    or the reason it was not saved; the old file is as it was then. Data
    that makes more than ``MAX_BYTES`` is not saved. Can take up to
    ``_PATIENCE`` seconds on Windows (see the module text)."""
    try:
        p = path(name)
        raw = (json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8")
    except (StateError, TypeError, ValueError, RecursionError) as e:
        return str(e)
    if len(raw) > MAX_BYTES:
        # `load` reads no file of this size: saving it would lose it quietly
        return "%s: %d bytes, a state file holds %d at the most" % (p, len(raw), MAX_BYTES)
    _sweep(os.path.dirname(p))
    tmp = "%s.%s.tmp" % (p, secrets.token_hex(8))
    made = False
    try:
        fd = _create(tmp)
        made = True
        try:
            mv = memoryview(raw)
            while mv:
                mv = mv[os.write(fd, mv):]
            os.fsync(fd)
        finally:
            os.close(fd)
        _replace(tmp, p)
    except OSError as e:
        if made:                            # never remove what was there before
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return "%s: %s" % (p, e.strerror or e)
    return None


def remove(name):
    """Delete the state file ``name`` (the entry itself). Returns None, also
    when there was none, or the reason."""
    try:
        p = path(name)
    except StateError as e:
        return str(e)
    try:
        os.unlink(p)
    except FileNotFoundError:
        return None
    except OSError as e:
        return "%s: %s" % (p, e.strerror or e)
    return None


def new_file(p, data):
    """A new file ``p`` with the bytes ``data``, which nobody else can read;
    never over one that is there. ``p`` is in a private folder. ``OSError``."""
    fd = _create(p)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def shell_file(script):
    """A new file with the text ``script``, which a shell reads when it
    starts. Returns its path; ``drop`` removes it. Raises ``StateError``."""
    d = state_dir()
    _sweep(d)
    p = os.path.join(d, "shell-%s.sh" % secrets.token_hex(16))
    try:
        fd = _create(p)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(script.encode("ascii"))
        except OSError:
            drop(p)
            raise
    except OSError as e:
        raise StateError("%s: %s" % (p, e.strerror or e))
    return p


def drop(p):
    """Remove a file that ``shell_file`` made."""
    if _LEFTOVER.match(os.path.basename(p)):
        try:
            os.unlink(p)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

def settings():
    """The ``connav`` block of the config file, {} when there is none."""
    return dict(config.load(app=FOLDER))


def change_settings(values):
    """Put ``values`` (JSON values by name; None takes a name out) into the
    ``connav`` block of the config file and leave the rest of it alone.
    Returns None, or the reason it was not written. A config file that is
    there and cannot be read as one is not written over."""
    with LOCK:
        p = config.path()
        try:
            with open(p, encoding="utf-8") as f:
                if not isinstance(json.load(f), dict):
                    raise ValueError("no config file")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError) as e:
            return "%s: %s" % (p, e)
        block = settings()
        for name, value in values.items():
            if value is None:
                block.pop(name, None)
            else:
                block[name] = value
        try:
            config.save(block, app=FOLDER)
        except (OSError, TypeError, ValueError) as e:
            return "%s: %s" % (p, e)
        return None


# ---------------------------------------------------------------------------
# a folder for private copies
# ---------------------------------------------------------------------------

class Claim:
    """The name of a folder (``folder``; it need not be there) that belongs to
    whoever holds this. ``end(gone)`` gives it up; ``gone``: the folder is not
    there any more, so nothing has to remember it. ``note(data)`` writes down
    what is in the folder, in a state file beside the lock, for whoever finds
    the claim later (``noted()``)."""

    def __init__(self, lock, fd):
        self.folder, self._lock, self._fd = lock[:-len(".lock")], lock, fd
        self._name = os.path.basename(self.folder)

    def note(self, data):
        """None, or why it was not written."""
        return save(self._name, data)

    def noted(self):
        """What the last ``note`` said, or None."""
        return load(self._name)

    def end(self, gone):
        fd, self._fd = self._fd, None
        if fd is None:
            return
        os.close(fd)
        if gone:
            remove(self._name)
            try:
                os.unlink(self._lock)
            except OSError:
                pass


def _locked(fd):
    """Take the lock of an open file: True, False when another process has
    it, None when this file system has no locks."""
    try:
        if _WINDOWS:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except PermissionError:
        return False
    except BlockingIOError:
        return False
    except OSError:
        return None
    return True


def claim():
    """A ``Claim`` on a folder name nobody has used and nobody can guess. The
    folder itself is not made. Raises ``StateError``."""
    d = state_dir()
    for _try in range(8):
        lock = os.path.join(d, "open-%s.lock" % secrets.token_hex(16))
        try:
            fd = _create(lock)
        except OSError as e:
            raise StateError("%s: %s" % (lock, e.strerror or e))
        try:
            # a ConNAV that starts now may have found the file unlocked and
            # taken it away
            if _locked(fd) is not False and _same(os.fstat(fd), os.lstat(lock)):
                return Claim(lock, fd)
        except OSError:
            pass
        os.close(fd)
    raise StateError("%s: no folder could be claimed" % d)


def unclaimed():
    """The claims of ConNAVs that died, now held by this one: a list of
    ``Claim``. Remove each folder, then call ``end``. Never raises. Where the
    file system has no locks nobody can tell, and the list is empty."""
    out = []
    try:
        d = state_dir()
        names = os.listdir(d)
    except (StateError, OSError):
        return out
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | \
        getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOINHERIT", 0)
    for name in names:
        if not _CLAIM.match(name):
            continue
        lock = os.path.join(d, name)
        try:
            before = os.lstat(lock)
            if _is_link(before) or not stat.S_ISREG(before.st_mode):
                continue
            fd = os.open(lock, flags)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            mine = _same(st, before) and _ours(st) and _locked(fd) is True \
                and _same(st, os.lstat(lock))
        except OSError:
            mine = False
        if mine:
            out.append(Claim(lock, fd))
        else:
            os.close(fd)
    return out
