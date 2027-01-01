"""
pathfield.py - a text field for a path, and the path helpers it is made of.

``PathField`` completes what is typed, marks a path that does not fit, and has
a button that opens the file dialog (``filepicker``). The helpers::

    resolve(text, base)     what a typed text means, as an absolute path
    probe(path)             what is there, as a ``PathInfo``
    matches(text, base)     the texts it can be completed to

``probe`` and ``matches`` ask the disk and may block for as long as a dead
network drive likes: call them on a worker thread. They never raise.

Nothing of the running app imports this module: ``import
console_ui.pathfield`` is what makes ``REGISTRY["pathfield"]`` appear.
"""
import contextlib
import errno
import os
import re
import stat
import sys
import threading
import time
from typing import NamedTuple, Optional

from . import i18n
from .actions import widget_action
from .dialogs import match_filter
from .filesource import _follows, _is_link, _may_ask, _names
from .menus import _PopupMenu
from .screen import BOLD
from .widgets import TextInput, Widget, col_of, draw_caret, draw_field, register
from .widgets_files import safe_name

__all__ = ["GRACE", "PathInfo", "clean", "resolve", "probe", "matches", "PathField"]

#: The longest the UI thread waits for the disk, in seconds.
GRACE = 0.1

_PAUSE = 0.15                   # seconds after the last key before the disk is asked
_LOOKUPS = 4                    # lookups of one field open at a time, one of them verify's
_ROWS = 1000                    # rows the list of matches shows at most

_WINDOWS = sys.platform == "win32"
_SEPS = "\\/" if _WINDOWS else "/"
_DRIVE = re.compile(r"[A-Za-z]:\Z")
#: Windows errors that mean "no such name can exist": ERROR_INVALID_NAME,
#: ERROR_BAD_PATHNAME, ERROR_FILENAME_EXCED_RANGE.
_BAD_NAME = (123, 161, 206)
#: Characters no file name on Windows has, next to the control characters.
_REFUSED = '<>:"|?*'
#: What a network or device path of Windows begins with.
_NETWORK = re.compile(r"[\\/]{2}")


class PathInfo(NamedTuple):
    """What ``probe`` found."""
    kind: str               # "file" "dir" "missing" "no_parent" "denied" "bad"; "link": see verify
    size: Optional[int] = None
    mtime: Optional[float] = None
    reason: str = ""        # strerror of the system for "denied" and "bad"


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------
def clean(text):
    """``text`` without the spaces around it and without one pair of double
    quotes (what "Copy as path" puts around a path on Windows)."""
    text = str(text).strip()
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return text


def _bare(text):
    """A ``~`` or a ``C:`` with nothing behind it: a folder, but one whose
    names do not go on where the text ends."""
    return text == "~" or (_WINDOWS and _DRIVE.match(text) is not None)


def _is_home(text):
    """Does ``text`` begin with a ``~`` that stands for a home folder? On
    Windows only ``~`` and ``~/...`` do: a name such as ``~$report.docx`` is a
    file there, not a user."""
    return text[:1] == "~" and (not _WINDOWS or len(text) == 1 or text[1] in _SEPS)


def _is_rooted(text):
    """Does ``text`` mean the same path in every current directory?"""
    return _is_home(text) or _bare(text) or os.path.isabs(text)


def _expand(text):
    """``~`` worked out, and a bare ``C:`` as the root of that drive."""
    if _WINDOWS and _DRIVE.match(text):
        return text + "\\"
    if not _is_home(text):
        return text
    try:
        return os.path.expanduser(text)
    except (OSError, ValueError, KeyError):
        return text


def resolve(text, base=None):
    """The absolute path a typed ``text`` means: ``clean``ed, ``~`` worked
    out, relative to ``base`` (default: the current directory). ``""`` for an
    empty text. Does not ask the disk."""
    text = clean(text)
    if not text:
        return ""
    path = _expand(text)
    if base:
        path = os.path.join(_expand(os.fspath(base)), path)
    try:
        return os.path.abspath(path)
    except (OSError, ValueError):
        return path


def _typed_names(text, base):
    """The names on the way to the path ``text`` means that are in the text
    itself, as ``filesource._names`` has them. For a relative one that is what it
    adds to ``base``, not ``base`` and the folders above it."""
    text = clean(text)
    names = _names(resolve(text, base))
    drive, rest = os.path.splitdrive(text)
    if _is_rooted(text) or rest[:1] in tuple(_SEPS):
        return names
    # "D:name" counts from the current folder of that drive
    return names - _names(os.path.abspath(os.path.join(_expand(os.fspath(base)), drive)))


def _place(text, base=None):
    """The drive or share of the path ``text`` means, on POSIX its first two
    components: what hangs together when a device is gone. From the text alone,
    without the disk and the user database. A share whose name may not be
    complete yet is only "the network"."""
    text = clean(text)
    start = text if not base or _is_rooted(text) else os.fspath(base)
    if _is_home(start) and start[1:2] and start[1] not in _SEPS:
        return start.split("/")[0]
    path = resolve(text, base)
    if not _WINDOWS:
        return "/".join(("/" + path.lstrip("/")).split("/")[:3])
    path = path.replace("/", "\\")
    if path[:8].upper() == "\\\\?\\UNC\\":
        path = "\\\\" + path[8:]
    elif path[:4] in ("\\\\?\\", "\\\\.\\"):
        path = path[4:]
    if path[:2] == "\\\\":
        parts = path[2:].split("\\")
        return "\\\\" + ("\\".join(parts[:2]).lower() if len(parts) > 2 else "")
    return os.path.splitdrive(path)[0].lower()


def _refused(name):
    """The first character of the file or folder name ``name`` that the system
    does not take, else ``""``. On Windows that includes the colon, which would
    name a hidden stream of another file."""
    for ch in name:
        if ch == "\0" or (_WINDOWS and (ch in _REFUSED or ch < " ")):
            return ch
    return ""


def probe(path):
    """What is at ``path``: a ``PathInfo``. Never raises.

    ``"missing"`` means that the folder it would be in exists, ``"no_parent"``
    that this folder does not. ``"denied"`` is everything the system refused
    to tell, a drive that is not ready included, and ``"bad"`` a text that can
    be no path (the empty one too, and on Windows one whose last part has a
    character that is ``_refused``)."""
    if not path:
        return PathInfo("bad", reason=os.strerror(errno.ENOENT))
    if _WINDOWS and "\0" not in path and _refused(os.path.basename(path)):
        import ctypes
        return PathInfo("bad", reason=ctypes.FormatError(_BAD_NAME[0]))
    try:
        st = os.stat(path)
    except OSError as e:
        reason = e.strerror or str(e)
        if e.errno in (errno.ENOENT, errno.ENOTDIR):
            parent = os.path.dirname(path)
            if parent == path or not os.path.isdir(parent or os.curdir):
                return PathInfo("no_parent")
            return PathInfo("missing")
        number = getattr(e, "winerror", None)
        if (number in _BAD_NAME or e.errno == errno.ENAMETOOLONG
                or (number is None and e.errno == errno.EINVAL)):
            return PathInfo("bad", reason=reason)
        return PathInfo("denied", reason=reason)
    except ValueError:              # a NUL character, a name that cannot be encoded
        return PathInfo("bad", reason=os.strerror(errno.EINVAL))
    if stat.S_ISDIR(st.st_mode):
        return PathInfo("dir", None, st.st_mtime)
    return PathInfo("file", st.st_size, st.st_mtime)


def _starts(text, start, fold=_WINDOWS):
    """Does ``text`` begin with ``start``, by the rules for file names?"""
    head = text[:len(start)]
    return head == start or (fold and head.lower() == start.lower())


def _pairs(filters):
    """``filters`` as ``(label, pattern)`` pairs, or None. A page file may
    name plain patterns."""
    return [(f, f) if isinstance(f, str) else (f[0], f[1]) for f in filters or ()] or None


def _is_hidden(entry):
    if entry.name.startswith("."):
        return True
    if not _WINDOWS:
        return False
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes
                    & stat.FILE_ATTRIBUTE_HIDDEN)
    except OSError:
        return False


def matches(text, base=None, mode="open", filters=None, links=True, named=None):
    """What ``text`` can be completed to: full replacements for it, folders
    first, each folder with a separator at its end. The part already typed
    keeps its form (relative, ``~``, the kind of slash). Never raises: a folder
    that cannot be read has no matches.

    ``mode="dir"`` leaves files out, and ``filters`` (``(label, pattern)``
    pairs as for ``App.file_dialog``) leaves out the files none of them takes.
    Hidden entries need at least one typed character of their name. ``links``
    is that of ``App.file_dialog``: a link it says no to is left out. The folder
    of ``text`` itself is the caller's choice, unless ``named`` is given: then it
    is read only when ``filesource._may_ask`` allows it."""
    text = str(text).lstrip()
    if text[:1] == '"':
        text = text.strip('"')
    if _bare(text):
        text += os.sep
    cut = max(text.rfind(s) for s in _SEPS) + 1
    head, tail = text[:cut], text[cut:]
    sep = head[-1:] or os.sep
    patterns = None if not filters else [p for _label, p in _pairs(filters)]
    found = []
    folder = resolve(head or os.curdir, base)
    if named is not None and not _may_ask(links, folder, named):
        return []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                if not _starts(name, tail) or (not tail and _is_hidden(entry)):
                    continue
                try:
                    if links is not True and _is_link(entry.stat(follow_symlinks=False)) \
                            and not _follows(links, entry.path):
                        continue
                    folder = entry.is_dir()
                except OSError:
                    folder = False
                if not folder and (mode == "dir" or (patterns and not any(
                        match_filter(name, p) for p in patterns))):
                    continue
                found.append((not folder, name.lower(), name, folder))
    except (OSError, ValueError):
        pass                        # what could be read counts
    found.sort()
    return [head + name + (sep if folder else "") for _f, _l, name, folder in found]


def _common(found, fold):
    """The part all of ``found`` begin with."""
    if not fold:
        return os.path.commonprefix(found)
    start = found[0][:len(os.path.commonprefix([s.lower() for s in found]))]
    return start if all(_starts(s, start, True) for s in found) else ""


def _fits(mode, info):
    """Is what ``probe`` found what a field of ``mode`` wants?"""
    if mode == "dir":
        return info.kind == "dir"
    return info.kind == "file" or (mode == "save" and info.kind == "missing")


def _message(mode, path, info):
    """What is wrong with ``path`` in a field of ``mode``; ``""`` if nothing."""
    if _fits(mode, info):
        return ""
    name = os.path.basename(path) or path
    if info.kind == "dir":
        return i18n.t("path.is_dir")
    if info.kind == "file":
        return i18n.t("path.is_file")
    if info.kind == "missing":
        return i18n.t("path.missing", name=name)
    if info.kind == "no_parent":
        return i18n.t("path.no_folder", name=os.path.dirname(path) or path)
    if info.kind == "denied":
        return i18n.t("path.denied", name=name, reason=info.reason)
    if info.kind == "link":
        return i18n.t("path.link", name=name)
    return i18n.t("path.bad", reason=info.reason)


# ---------------------------------------------------------------------------
# PathField
# ---------------------------------------------------------------------------
_quiet = False                  # inside _no_lookups()


@contextlib.contextmanager
def _no_lookups():
    """While this is entered, drawing a ``PathField`` asks nothing of the
    disk: for a tool that draws the page of somebody else."""
    global _quiet
    before, _quiet = _quiet, True
    try:
        yield
    finally:
        _quiet = before


class _Lookup:
    """One question of a ``PathField`` to the disk. ``run`` is called on a
    worker thread and touches nothing but this object; ``then(job, app)`` is
    called on the app's thread, if no newer question of the same ``kind`` was
    asked meanwhile. ``number`` grows with every question of the field.
    ``own``: the text is the user's, so a link he typed in it is followed."""

    def __init__(self, field, kind, then, check=False, find=False, typed=False, own=True):
        self.kind, self.then = kind, then
        self.links = field._links
        self.named = frozenset(field._named) | (field._typed_here() if own else frozenset())
        self.check, self.find, self.typed = check, find, typed
        self.number = field._count = field._count + 1
        self.key = field._key()
        self.text, self.mode, self.filters = field.value, field.mode, field.filters
        cwd = field._cwd()
        self.base = field.base if cwd is None else os.path.join(cwd, field.base or "")
        self.place = _place(self.text, self.base)
        self.path = ""                  # worked out in run(): ~name asks the system
        self.complete = field.complete
        self.replaced = False           # nobody waits for the matches any more
        self.info = None                # PathInfo, with ``check``
        self.found = []                 # full replacements, with ``find``
        self.first = ""                 # the one to offer behind the text
        self.done = threading.Event()

    def run(self, worker=None):
        try:
            self.path = resolve(self.text, self.base)
            if self.check:
                self.info = self._probe()
            if self.replaced:
                return
            if self.find and self.complete is None:
                self.found = matches(self.text, self.base, self.mode, self.filters, self.links,
                                     self.named)
            elif self.find:
                self.found = [str(s) for s in self.complete(self.text) or ()]
            self.first = self._first()
        except Exception as e:          # noqa: BLE001 - the caller's callback
            if self.check and self.info is None:
                self.info = PathInfo("bad", reason=str(e))
        finally:
            self.done.set()

    def _probe(self):
        if not _may_ask(self.links, self.path, self.named):
            return PathInfo("link")
        info = probe(self.path)
        if self.mode != "dir" and clean(self.text)[-1:] in tuple(_SEPS):
            # "new/" names a folder: a file, or nothing, is no such folder
            self.path = os.path.join(self.path, "")
            if info.kind in ("file", "missing"):
                return PathInfo("no_parent")
        return info

    def _first(self):
        """The first match that goes on where the text ends, or ``""``: none
        when the text is a match itself."""
        text = self.text
        if not text or text[-1] in _SEPS or (self.complete is None and _bare(text)):
            return ""
        fold = _WINDOWS and self.complete is None
        best = ""
        for s in self.found:
            if _starts(s, text, fold):
                if not s[len(text):].strip(_SEPS):
                    return ""
                best = best or s
        return best


class _Hint:
    """``PathField.hint``: names F4 only while the field has the button."""

    def __get__(self, field, cls):
        return "hint.pathfield" if field is None or field.browse else "hint.pathfield.plain"


@register
class PathField(TextInput):
    """A text field for a path, with completion, a check mark and a button
    that opens the file dialog.

    ``PathField(x, y, w=30, value="", mode="open", *, filters=None,
    base=None, label=None, title=None, complete=None, check=None,
    browse=None, on_change=None)``

    ``mode`` is what the field wants: ``"open"`` an existing file, ``"dir"``
    an existing folder, ``"save"`` a file in an existing folder. ``filters``
    are the ``(label, pattern)`` pairs of ``App.file_dialog``. ``base`` is the
    folder relative paths start from (default: the current directory).

    ``value`` is the text as typed; completion keeps its form. ``path`` is the
    absolute path it means, ``""`` for an empty field.

    While the user types, the rest of the first match shows as dim text
    (``ghost``); Right or End at the end of the text takes it. The app handles
    Tab itself, so on a page Tab takes it only with
    ``app.key_capture = field.capture``; a dialog calls ``take_ghost()``. Down
    takes the only match, else fills in what the matches share, else opens the
    list of them. In the list typing narrows it, Enter takes a row and Esc
    closes only the list.

    The mark is ``✓`` when the path fits ``mode`` and ``✗`` when it does not
    (``ok``: True, False, or None while that is not known). It informs and
    never blocks. The reason is in ``error``; the field shows it on the row
    below when ``h`` is 2 or more. ``…`` and F4 open the file dialog, which
    writes an absolute path. ``title`` is its title (default: ``label``).

    A ``disabled`` field asks nothing of the disk and shows no mark and no
    message. A dialog calls ``cancel_matches`` for input it handles itself
    and ``release`` when it closes.

    ``complete(text) -> [full replacement, ...]`` replaces the completion by
    local files, for a path that is somewhere else. It is called on a worker
    thread. ``check`` and ``browse`` None mean on, but off with ``complete``;
    ``browse`` True keeps ``…`` and F4 there. ``browse(app, text) -> new text
    or None`` is what they do instead of opening the dialog at the path.

    The disk is asked on worker threads, 0.15 s after the last key, and never
    before a key was pressed or the field was drawn in an app. An answer to an
    older text is dropped. A place that hangs (a drive, a share, a mount
    point) keeps one thread for the field and one for ``verify``, and does not
    hold up other places. ``on_change(value, app)`` follows every edit.

    On Windows a network or device path (``\\\\server\\share``) makes the
    system log in there. One the user did not type or pick in this field, from
    a page file or set by the program, is therefore not looked up when the
    field is drawn: ``ok`` stays None until the user edits the field or the app
    calls ``verify``.
    """
    kind = "pathfield"
    hint = _Hint()

    PROPS = Widget.PROPS + (
        ("value", "str", "", "The path as typed."),
        ("mode", "enum:open|dir|save", "open",
         "Wants an existing file, an existing folder, or a file in an existing folder."),
        ("filters", "list[str]", None, "(label, pattern) pairs for files; None = all."),
        ("base", "str", None, "Folder relative paths start from; None = current directory."),
        ("label", "str", None, "Inline caption on the field's own row; None = none."),
        ("title", "str", None, "Title of the file dialog; None = the label."),
        ("complete", "callable", None, "complete(text) -> [full replacement, ...]."),
        ("check", "bool", None, "Mark whether the path fits; None = without complete."),
        ("browse", "bool", None,
         "Show the … button; None = without complete. Or browse(app, text) -> new text."),
        ("on_change", "callable", None, "on_change(value, app) after an edit."),
    )
    #: ``links`` of the file dialog this is the field of, see ``App.file_dialog``,
    #: and what it does not ask about (``filesource._names``).
    _links, _named = True, ()
    # the constructor takes no height: 2 rows show the message
    SPEC_STATE = Widget.SPEC_STATE + ("h",)

    def __init__(self, x, y, w=30, value="", mode="open", *, filters=None, base=None,
                 label=None, title=None, complete=None, check=None, browse=None,
                 on_change=None):
        if mode not in ("open", "dir", "save"):
            raise ValueError("PathField: mode must be open, dir or save, not %r" % (mode,))
        super().__init__(x, y, w, value, label=label)
        self.mode, self.filters = mode, filters
        self.base = None if base is None else os.fspath(base)
        self.title, self.complete = title, complete
        self.check = complete is None if check is None else bool(check)
        self.browse = (complete is None if browse is None
                       else browse if callable(browse) else bool(browse))
        self.on_change = on_change
        self._app = None                # the app it was drawn in or got a key from
        self._focused = None            # as last drawn
        self._told = 0                  # changes announced (on_key)
        self._asked = None              # the _key() last looked at
        self._mine = None               # (value, base) the user typed, picked or confirmed
        self._given = frozenset()       # names in the text that came from a listing
        self._restored = False          # this key was an undo or a redo (on_key)
        self._count = 0                 # lookups made so far
        self._timer = None
        self._answer = None             # the _Lookup ``ok`` and ``ghost`` come from
        self._newest = {}               # kind -> the newest _Lookup, until answered
        self._waiting = {}              # kind -> a _Lookup without a free slot
        self._open = []                 # the ones on a worker
        self._menu = None               # the list of matches while it is open
        self._found = []                # the newest matches for that list

    # -- what the field knows ------------------------------------------------
    @property
    def path(self):
        """The absolute path ``value`` means, ``""`` for an empty field."""
        return resolve(self.value, self.base)

    def _cwd(self):
        """The current directory when the path depends on it, else None."""
        text = clean(self.value)
        if not text or _is_rooted(text) or (self.base and _is_rooted(self.base)):
            return None
        try:
            return os.getcwd()
        except OSError:
            return None

    def _key(self):
        """What an answer has to be for."""
        return self.value, self.mode, self.base, self.check, self._cwd()

    def _shown(self):
        return safe_name(self.value)

    def _current(self):
        a = self._answer
        return a if a is not None and a.key == self._key() else None

    @property
    def ok(self):
        """True or False: the path does or does not fit ``mode``. None while
        that is not known, for an empty field and without ``check``."""
        a = self._current()
        return None if a is None or a.info is None else _fits(self.mode, a.info)

    @property
    def error(self):
        """What is wrong with the path, ``""`` when nothing is known to be."""
        a = self._current()
        if a is None or a.info is None:
            return ""
        return safe_name(_message(self.mode, a.path, a.info))

    def _match(self):
        a = self._current()
        if (a is None or not a.typed or self.caret != len(self.value) or self.selection()
                or (a.info is not None and a.info.kind in ("file", "dir"))):
            return ""
        return a.first

    @property
    def ghost(self):
        """The dim text behind the caret: the rest of the first match."""
        return self._match()[len(self.value):]

    # -- asking the disk -----------------------------------------------------
    def _enter(self, app):
        """The field works in ``app`` from now on. What another app was asked
        for does not count here, and nothing waits for it: it may have ended.
        A ``verify`` that has not started yet starts in this one."""
        if app is self._app or not hasattr(app, "run_worker"):
            return
        self._app, self._asked = app, None
        self._stop_timer()
        for kind in ("list", "look"):
            self._newest.pop(kind, None)
            self._waiting.pop(kind, None)
        self._open = []
        self._run_next(app)

    def _stop_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _own(self):
        """The user typed, picked or confirmed the present text here."""
        self._mine = self.value, self.base

    def _is_own(self):
        return self._mine == (self.value, self.base)

    def _typed_here(self):
        """The names on the way to the path that the user typed himself, see
        ``_typed_names``. Only for the field of a file dialog that does not
        follow every link."""
        if self._links is True or not self._is_own():
            return frozenset()
        return frozenset(_typed_names(self.value, self.base or os.curdir) - self._given)

    def _state(self):
        """An undo step also knows whose text it was."""
        mine = self._mine if self._is_own() else None
        return super()._state() + (mine, self._given)

    def _restore(self, state):
        super()._restore(state[:2])
        (self._mine, self._given), self._restored = state[2:], True

    def _allowed(self):
        """May the disk be asked without a request? See the class text."""
        return (not _WINDOWS or self._mine == (self.value, self.base)
                or not _NETWORK.match(self.path))

    def _notice(self, app, typed=False, again=False):
        """Ask again after the pause if the text (or what is wanted of it) is
        another one than last time, or ``again`` in any case. ``typed``: by
        the user, just now."""
        if _quiet or self.disabled or not hasattr(app, "run_worker"):
            return
        self._enter(app)
        if not (typed or again or self.check):
            return
        key = self._key()
        if not typed and not again and key == self._asked:
            return
        self._asked, self._answer = key, None
        self._stop_timer()
        self._waiting.pop("look", None)
        look = self._newest.pop("look", None)
        if look is not None:
            look.replaced = True
        if typed or (self.check and clean(self.value) and self._allowed()):
            self._timer = app.call_later(_PAUSE, self._look, app, key, typed)

    def release(self):
        """The field is done with, for a dialog that closes: the timer stops
        and the lookups that are open or waiting are dropped, so that no late
        answer acts (``done`` of a ``verify`` is not called). A field that is
        drawn again asks again."""
        self._stop_timer()
        # a thread that still runs stays counted, in _open
        self._newest, self._waiting, self._asked = {}, {}, None

    def _look(self, app, key, typed):
        self._timer = None
        if key != self._key():
            return                      # draw() notices the new text
        if self.disabled:
            self._asked = None          # asked again once it is enabled
            return
        check = bool(self.check and clean(self.value))
        if check or typed:
            self._ask(app, _Lookup(self, "look", self._looked, check, typed, typed,
                                   self._is_own()))

    def _looked(self, job, app):
        if job.key != self._key():
            return
        a = self._current()
        if a is not None and a.number > job.number:
            job.info, job.number = a.info, a.number     # verify was asked later
        self._answer = job
        if self._menu is not None and job.find:
            self._found = job.found
            self._menu.set_items(self._rows(job.found))
            self._menu.over = not job.found
        app.invalidate()

    def _ask(self, app, job):
        """Give ``job`` to a worker, now or as soon as it may start. It takes
        the place of an older one of its kind."""
        old = self._newest.get(job.kind)
        if old is not None:
            old.replaced = True
        self._newest[job.kind] = self._waiting[job.kind] = job
        self._run_next(app)

    def _blocker(self, job):
        """The open lookup ``job`` has to wait for: a place gets one worker,
        and one more for ``verify``."""
        for j in self._open:
            if j.place == job.place and (j.kind == "verify") == (job.kind == "verify"):
                return j
        return None

    def _run_next(self, app):
        self._open = [j for j in self._open if not j.done.is_set()]
        for kind in ("verify", "list", "look"):
            job = self._waiting.get(kind)
            if job is not None and self.disabled and kind != "verify":
                # not started yet: dropped, and asked again once it is enabled
                del self._waiting[kind]
                self._newest.pop(kind, None)
                self._asked = None
                continue
            if job is None or self._blocker(job) is not None:
                continue
            others = sum(j.kind != "verify" for j in self._open)
            if (len(self._open) >= _LOOKUPS
                    or (kind != "verify" and others >= _LOOKUPS - 1)):
                continue
            del self._waiting[kind]
            self._open.append(job)
            app.run_worker(job.run, on_done=lambda _r, a, job=job: self._answered(job, a))

    def _grace(self, app, kind):
        """Wait ``GRACE`` seconds at most for the newest lookup of ``kind``
        and take its answer now if it came."""
        job = self._newest.get(kind)
        if job is None:
            return                      # dropped: the field is disabled
        until = time.monotonic() + GRACE
        first = self._blocker(job) if job in self._waiting.values() else None
        if first is not None and first.done.wait(GRACE):
            self._run_next(app)
        if job.done.wait(max(0, until - time.monotonic())):
            self._answered(job, app)

    def _answered(self, job, app):
        self._run_next(app)
        if self._newest.get(job.kind) is job:
            del self._newest[job.kind]
            job.then(job, app)

    def verify(self, app, done, wait=False, typed=True):
        """Probe the present text on a worker, then call ``done(PathInfo)`` on
        the app's thread. For a dialog that must not return an unchecked path.

        The newest call is always answered, once, and never before ``verify``
        returned unless ``wait`` is true: then the disk gets ``GRACE`` seconds,
        and when it is that quick ``done`` has run when ``verify`` returns.
        It is answered also for an empty text (``"bad"``), without ``check``, and
        when four lookups are open already (it waits for the first free slot).
        It can take as long as the system needs to give up on a drive or a
        share that is gone, and a second call for the same place waits for the
        first one. A newer call takes the place of an older one that has no
        answer yet; ``done`` of the older one is then never called. The answer
        is for the text at the time of the call: a caller that lets the user
        type meanwhile compares ``value`` before it acts on it.

        A text that ends in a separator but names no folder is
        ``"no_parent"``, unless ``mode`` is ``"dir"``. The answer also brings
        ``ok`` and ``error`` up to date, before ``done`` is called.

        ``typed`` False is for a file dialog: the text came from a listing. When
        there is a link on the way that the user did not type and ``links`` of
        the dialog says no to, nothing is asked and the answer is ``"link"``."""
        self._enter(app)
        if typed:
            self._own()

        def then(job, app):
            if self.check and job.key == self._key() and clean(self.value):
                a = self._current()
                if a is None or a.number < job.number:  # else a newer lookup answered
                    if a is not None:   # the dim text stays
                        job.typed, job.found, job.first = a.typed, a.found, a.first
                    self._answer = job
                    app.invalidate()
            done(job.info)

        self._ask(app, _Lookup(self, "verify", then, check=True, own=typed))
        if wait:
            self._grace(app, "verify")

    # -- changing the text ---------------------------------------------------
    def _changed(self, app, typed=True, own=True):
        """The user made the text another one: tell ``on_change``, look
        again. When ``on_change`` put a text of its own there, that one is not
        what the user typed. Not ``own``: the text came back by an undo or a
        redo, and is whose it was."""
        self._told += 1
        if self._given:                 # what went and is typed again is typed
            self._given = self._given & _names(self.path)
        if own:
            self._own()
        text = self.value
        if self.on_change:
            self.on_change(text, app)
        self._notice(app, typed and self.value == text and (own or self._allowed()))

    def _notify(self, app, before):
        """After a paste."""
        if self.value != before:
            self._changed(app)

    def _put(self, text, app, typed=True):
        """Replace the whole text, as one undo step. The disk is asked also
        when the text is the same: what it names may be new."""
        if text != self.value:
            self._snapshot()
            self.value, self.caret, self.sel_anchor = text, len(text), None
            self._changed(app, typed)
        else:
            self.caret, self.sel_anchor = len(text), None
            self._own()
            self._notice(app, typed, again=True)

    def _complete(self, text, app):
        """Replace the text by a match for it. The names this adds are from a
        listing: the user did not type them."""
        before = frozenset() if self._links is True else _names(self.path)
        self._put(text, app)
        if self._links is not True:
            self._given = self._given | (_names(self.path) - before)

    def _fill(self, text, app):
        """The program puts ``text`` there, as one undo step. It counts as
        the user's own only when the text before was that and ``text`` stays on
        the same drive or share: then nothing is asked that the user did not
        name. The same text is no change."""
        if text == self.value:
            return
        place = _place(self.value, self.base)
        kept = self._mine == (self.value, self.base) and place.strip("\\") != ""
        self._snapshot()
        self.value, self.caret, self.sel_anchor = text, len(text), None
        self._told += 1
        if kept and _place(text, self.base) == place:
            self._own()
        if self.on_change:
            self.on_change(text, app)
        self._notice(app)

    def take_ghost(self):
        """Complete the text to the first match. False when no dim text
        shows."""
        text = self._match()
        if not text:
            return False
        self._complete(text, self._app)
        return True

    def capture(self, app, key):
        """``App.key_capture`` hook: while the field has the focus, Tab takes
        the dim text. Without dim text Tab moves on."""
        if key == "TAB" and app.focused() is self and self.take_ghost():
            return None
        return key

    # -- the matches ---------------------------------------------------------
    def open_matches(self, app):
        """What Down does: take the only match, else fill in the part the
        matches share, else open the list of them. The disk gets ``GRACE``
        seconds; when it takes longer the same happens later, unless another
        key came first or the focus moved on."""
        if self._menu is not None or not hasattr(app, "run_worker"):
            return
        self._enter(app)
        where = app.overlay, app.focused()

        def then(job, app):
            if (job.key == self._key() and self._focused is not False
                    and app.overlay is where[0] and app.focused() is where[1]):
                self._offer(app, job.found)

        self._run_next(app)             # forget the ones that are done
        key = self._key()
        job = next((j for j in self._open if j.kind == "list" and j.key == key), None)
        if job is not None:             # Down again: the answer is on its way
            job.then = then
            self._newest["list"] = job
        else:
            self._ask(app, _Lookup(self, "list", then, find=True, own=self._is_own()))
        self._grace(app, "list")

    def _offer(self, app, found):
        fold = _WINDOWS and self.complete is None
        if len(found) == 1:
            self._complete(found[0], app)
        elif found:
            common = _common(found, fold)
            if len(common) > len(self.value) and _starts(common, self.value, fold):
                self._complete(common, app)
            else:
                self._pick(app, found)
        app.invalidate()

    @staticmethod
    def _rows(found):
        return [{"label": safe_name(s), "text": s} for s in found[:_ROWS]]

    def _pick(self, app, found):
        """The list below the field. Keys that are no list keys go to the
        field: the rows narrow at once, and follow the disk when it has
        answered for the new text."""
        def typed(ev):
            before = self.value
            if isinstance(ev, tuple):
                self.on_paste(ev[1], app)
            else:
                self.on_key(ev, app)
            if self.value != before:
                fold = _WINDOWS and self.complete is None
                menu.set_items(self._rows([s for s in self._found
                                           if _starts(s, self.value, fold)]))
            return app._CONTINUE

        menu = _PopupMenu(app, self._field_x(), self.y + 1, self._rows(found), hot=False,
                          min_w=self.w - self._label_w(), max_rows=8, above=self.y,
                          typed=typed)
        self._menu, self._found = menu, found
        try:
            pick = menu.run()
        finally:
            self._menu = None
        if pick is not None:
            self._complete(pick["text"], app)

    # -- the file dialog -----------------------------------------------------
    def _folder(self):
        """Where the file dialog starts."""
        path = self.path
        if not path:
            return resolve(self.base or os.curdir)
        a = self._current()
        if (self.mode == "dir" or clean(self.value)[-1:] in _SEPS
                or (a is not None and a.info is not None and a.info.kind == "dir")):
            return path
        return os.path.dirname(path)

    def browse_now(self, app):
        """Open the file dialog at the present path (F4 and the ``…`` cell): in
        its folder, with the name of the file. The path chosen replaces the
        text. A ``browse`` that is a function is called instead."""
        if self._menu is not None:
            return
        if callable(self.browse):
            got = self.browse(app, self.value)
            if got is not None:
                self._put(str(got), app, typed=False)
            return
        if not hasattr(app, "file_dialog"):
            return
        title = self.title or self.label or i18n.t(
            {"open": "file.open", "save": "file.save", "dir": "file.select"}[self.mode])
        path, start = self.path, self._folder()
        name = os.path.basename(path) if path != start else ""
        got = app.file_dialog(title, start=start, mode=self.mode,
                              filters=_pairs(self.filters), **({"name": name} if name else {}))
        if got is not None:
            got = os.path.abspath(got)
            # quotes keep a space at the end of a name
            self._put(got if clean(got) == got else '"%s"' % got, app, typed=False)

    # -- geometry and drawing ------------------------------------------------
    def _field_w(self):
        w = max(2, self.w - self._label_w())
        return w - 2 if self.browse and w >= 10 else w

    def _has_button(self):
        return self._label_w() + self._field_w() < self.w

    def _inner(self):
        w = self._field_w()
        return w - 4 if self.check and w >= 8 else w - 2       # a gap and the mark

    def draw(self, scr, t, app, focused):
        self._focused = bool(focused)
        self._notice(app)
        fx, fw, inner = self._field_x(), self._field_w(), self._inner()
        p, part = self._part, self.part or self.PART
        bg = p(t, "bg")
        if self.label:
            lfg = p(t, "label")
            scr.fill(self.x, self.y, self._label_w(), 1, " ", lfg, "winBg")
            scr.text(self.x, self.y, self.label, p(t, "focus") if focused else lfg,
                     "winBg", BOLD if focused else 0,
                     clip=self._label_w() - 1, ellipsis=True)
        draw_field(scr, fx, self.y, fw, focused, t=t, part=part)
        self._draw_body(scr, fx + 1, inner, focused, t=t)
        ghost = self.ghost if focused else ""
        if ghost:
            at = col_of(self._shown(), self.caret) - self._start(self._shown(), inner)
            ghost = scr.fit(safe_name(ghost), inner - at, ellipsis=True)
            scr.text(fx + 1 + at, self.y, ghost, p(t, "muted"), bg)
            draw_caret(scr, fx + 1 + at, self.y, ghost[:1] or " ", t=t, part=part)
        ok = None if self.disabled else self.ok
        if ok is not None and inner < fw - 2:
            scr.put(fx + fw - 2, self.y, "✓" if ok else "✗", "success" if ok else "danger", bg)
        if self._has_button():
            role = "muted" if self.disabled else "focus" if focused else "fg"
            scr.put(self.x + self.w - 1, self.y, "…", p(t, role), bg)
        if self.h > 1:
            scr.fill(self.x, self.y + 1, self.w, self.h - 1, " ", "danger", "winBg")
            scr.text(fx, self.y + 1, "" if self.disabled else self.error, "danger",
                     "winBg", clip=fw, ellipsis=True)

    # -- keys and mouse ------------------------------------------------------
    def act_right(self, app):
        if not self.take_ghost():
            super().act_right(app)

    def act_end(self, app):
        if not self.take_ghost():
            super().act_end(app)

    @widget_action("choice.open", keys=("DOWN",), label="@act.choice.open")
    def act_open(self, app):
        self.open_matches(app)

    @widget_action("path.browse", keys=("F4",), label="@act.path.browse",
                   enabled=lambda w, app: bool(w.browse))
    def act_browse(self, app):
        self.browse_now(app)

    def cancel_matches(self, app):
        """A Down that still waits for its answer is taken back: no list
        opens and the text stays. The field does this for its own keys and
        clicks; a dialog calls it for the input it handles itself."""
        self._touched(app)

    def _touched(self, app):
        """A key or a click came: a Down that still waits is taken back."""
        self._enter(app)
        self._newest.pop("list", None)
        self._waiting.pop("list", None)

    def on_key(self, key, app):
        self._touched(app)
        before, told, self._restored = self.value, self._told, False
        r = super().on_key(key, app)
        if self.value != before and self._told == told:
            self._changed(app, own=not self._restored)
        return r

    def on_paste(self, text, app):
        self._touched(app)
        return super().on_paste(text, app)

    def on_click(self, app, lx, ly, btn=0):
        self._touched(app)
        if ly > 0:
            return                      # the message row
        if self._has_button() and lx == self.w - 1:
            if btn in (0, None):
                self.browse_now(app)
            return
        super().on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        # never the button: a drag that passes over it selects
        super().on_drag(app, min(lx, self._label_w() + self._field_w() - 1), 0)
