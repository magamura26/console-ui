"""
widgets_files.py -- file lists for a Far-style file manager (conmux plan, U8).

``FileList`` is a virtual list: it draws the rows of a *row source* and
keeps no list of rows and no object per row. ``FilePanels`` (U8.2, below)
puts two of them side by side. Neither reads a file system: the conmux
client feeds them from server-side listings, by row windows.

Row source (duck type)
----------------------
A directory of a million entries is a source that answers for the rows the
list asks about; the widget reads nothing else. Required::

    count()          int: the number of rows (a plain ``int`` attribute or
                     ``__len__`` do too)
    row(i)           the row at index i, 0 <= i < count, as a tuple
                     ``(name, size, mtime, mode, flags)``, or None while the
                     row is "not loaded yet". ``size`` (bytes), ``mtime``
                     (seconds since the epoch) and ``mode`` (``st_mode``)
                     may each be None: names arrive before the stats, and a
                     row shows "…" in a column it has no value for. A
                     shorter tuple is padded with None. ``flags`` is an int
                     of the bits below (None = 0). The ".." row, if there
                     is one, is row 0 and has the flag ``PARENT``. Names are
                     unique within a listing: a source that could hold two
                     equal names makes them distinct.

Required of some sources::

    epoch            compared with ==. Changes whenever index i may mean
                     another file than before: another order, a refresh, a
                     new directory. Mandatory for a source that has ``sort``
                     or ``refresh`` or that can change by itself.
    gen              int, grows whenever a row, a cell, the count, ``error``
                     or a ``PENDING`` answer changes, and with every change
                     of ``epoch``. Mandatory when an answer can be
                     ``PENDING`` or rows can load late.

A source with neither is static: its rows never change.

Optional (the widget looks for each by name)::

    rows(lo, hi)     the rows lo .. hi-1 (0 <= lo <= hi <= count) as a list
                     of what ``row(i)`` gives, None for a row that is not
                     loaded; a shorter list means the rest is not. A draw
                     then reads its window with this one call and calls
                     ``row`` not at all (keys and clicks still call ``row``
                     for a single row). Must be a method: a ``rows``
                     attribute that is not callable is not looked at.
    want(first, n)   the window the list shows now: rows first .. first+n-1
                     (plus ``prefetch`` rows each side). Called when the
                     window changes and, while rows of it are still missing,
                     when ``gen`` moves. A source that loads by windows
                     starts to fetch them here.
    sort(key, descending, dirs_first)
                     put the rows in that order (key: "name", "ext",
                     "mtime", "size", "unsorted", or one ``sort_keys``
                     declares; see "Order"). It may take effect before the
                     call returns or later: the new order is in effect
                     exactly when ``epoch`` has changed. Asked for the order
                     already in effect it changes nothing and leaves
                     ``epoch`` alone. A list never sorts rows itself; a
                     source without ``sort`` keeps its order.
    set_sizes(sizes) what the app counted for rows without a size: a dict
                     name -> bytes, in the place of the one before. For
                     the order "size" only, see "Order"; takes effect as
                     ``sort`` does. The app calls it, the list never does.
    sort_keys()      every key ``sort`` takes, as a list or tuple of str, the
                     built-in ones it knows included. ``FileList.sort`` then
                     refuses a key that is not in it. Without it: the five
                     above.
    columns()        the extra columns the source can fill, a list or tuple
                     of tuples ``(key, title, width, kind, sort)``: ``key``
                     (str, not "name", "size", "date", "time" or "mode")
                     names the column in ``cell``, in the ``fields`` of a
                     view and in ``FileList.extra_columns``; ``title`` heads
                     it unless the string table has ``files.col.<key>``;
                     ``width`` in cells, None for the usual one of its kind;
                     ``kind`` is "text", "number", "size" (bytes) or "time"
                     (seconds since the epoch); ``sort`` is the sort key a
                     click on the title asks for, or None. Items left off
                     the end are None, a ``kind`` of None is "text". Read
                     once per source and again after ``FileList.refresh``.
                     Nothing of it shows until the app names a column.
    cell(i, column)  the value of the extra column called ``column`` in row
                     i: a str for "text", a number for the other kinds, None
                     while it is not known ("…" is drawn), "" for a cell that
                     stays empty and for a column the source does not have.
                     A cell that becomes known is a change of ``gen``. Called
                     for the rows shown and the columns shown only, never
                     for the ".." row. Goes with ``columns``: without both
                     there are no extra columns.
    refresh()        read the directory again, before it returns or later
    index_of(name)   the index of the row called ``name`` (".." is the
                     ".." row's, if there is one); None only when the
                     listing is complete and the name is not in it;
                     ``PENDING`` while that is not known yet. Without it
                     the list scans ``row(i)`` over the first ``SCAN_LIMIT``
                     rows.
    find_prefix(prefix, start, forward=True)
                     index of the nearest row whose name starts with
                     ``prefix`` (both lowered with ``str.lower``), None or
                     ``PENDING``. The search begins with row ``start``
                     itself in both directions, goes to higher indices (to
                     lower ones when ``forward`` is false) and wraps round
                     once. ``start`` outside the listing is clamped to its
                     first or last row. The ".." row is never an answer. For
                     quick search; without it the list scans as above.
    names_matching(mask)
                     every name a Far mask ("*.txt,*.log|*~", see
                     ``compile_mask``) selects, directories included, ".."
                     never, as an iterable; ``PENDING`` while the listing is
                     not complete. "*" selects every name, one with a
                     newline in it too. Without it the list scans.
    totals()         ``(files, dirs, bytes)`` of the listing without "..", an
                     item None when the source cannot tell. An entry of
                     unknown size counts as 0 bytes. While the listing loads
                     they describe what is loaded so far.
    total_size       the bytes of ``totals()``, for the size of a selection
                     made with ``select_all`` (None = unknown)
    loading          true while the listing is being read
    error            None, or an ``OSError`` or str: the last read failed.
                     Rows of an earlier complete listing stay as they were,
                     with their ``epoch``; when the first read fails the
                     listing is empty (at most "..") and complete. Shown in
                     the bottom border; the selection is not pruned while it
                     is set.
    close()          ends the source's work. Only its owner calls it:
                     ``set_source`` and ``set_panel`` never do.

Rules for every answer:

* Between two values of ``epoch`` a row that was loaded stays loaded, no row
  changes its index and ``count`` does not shrink. ``count`` may grow, by rows
  appended at the end, together with ``gen``.
* A ``PENDING`` answer is always followed by a change of ``gen``: the list
  asks again then, and not before.
* ``gen``, ``epoch``, ``count`` and every other answer change only on the
  app's thread: inside ``poll()``, inside a method the list calls, or inside
  one the application calls there, such as ``LocalDirSource.wait``. A source
  that works on a thread of its own publishes its results in these.
* The list never calls ``poll()``. The application does, from a timer
  (``App.call_every``), and draws again when it returns true. The list brings
  itself in line at its next draw, key or mouse event, or when it is asked
  for its cursor or selection.

Order. The ".." row is first in every order. With ``dirs_first`` the rows with
``DIR`` follow as one group, then the rest as another; without it all the rows
are one group. Inside a group rows ascend by a key, compared item by item:
"name" is ``(lower name, name)``, "ext" is ``(lower ext, lower name, name)``,
"mtime", "size" and every other key that stands for a value are ``(value,
lower name, name)``. "Lower" is ``str.lower()`` (not ``casefold``), strings
compare by code point, None comes before every value. For the key "size" a row
without a size has the one ``set_sizes`` gave for its name. The ext is what follows
the last dot of the name, for directories too; it is empty without a dot or
when the only dot is the first character. "unsorted" is the order in which the
provider listed the entries. ``descending`` reverses the rows inside each
group, ties included (and "unsorted" too), never the groups.

Flags: ``DIR``, ``LINK``, ``HIDDEN``, ``EXEC``, ``ARCHIVE``, ``BROKEN``
(a link to nothing), ``SPECIAL`` (device, fifo, socket), ``PARENT`` (the
".." row; never selectable). ``HIDDEN`` (a leading dot), ``EXEC`` (a mode
with an x bit) and ``ARCHIVE`` (the extension) are also worked out from the
name and mode when the flag is not set; ``file_group`` is the one place
that decides, and ``FileList.classify`` replaces it.

View modes (``FileList.views``, a dict the app may extend): ``brief``
(three columns of names), ``medium`` (two), ``full`` (name, size, date,
time), ``wide`` (name, size, date) and ``detailed`` (full + attributes).
Columns flow top to bottom, then to the next column, as in Far. The list
sits in a double frame: the title (the path) in the top border, column
titles, the rows, a status row for the item under the cursor (``status``)
and, in the bottom border, the totals or the selection (or the quick
search text).

Selection is keyed by name, so it survives a re-sort and a refresh. It is a
set of names, or, after ``select_all``, "everything except these names";
the list never holds a name per row. When a source shows a new listing (its
``epoch`` moved, ``loading`` is false and there is no ``error``) names that are
gone leave the selection, unless ``prune_on_refresh`` is off. The exceptions of
"everything except" are never dropped: a file the user left out stays left out
when it goes away and comes back.

"Everything" is live: a file that appears after ``select_all`` is selected as
well, before any frame showed it. A command that acts on the selection takes
the names once, with ``selection_snapshot()``, when the user confirms, and
works on that list; it does not ask the widget again while it runs.

Colour groups come from theme roles (``FileList.groups`` maps a group name to
``(role, attributes)``).

What a key or a click acts on. ``App`` handles a whole batch of input before
it draws, and a source may change between two frames. A command acts on the
file that the last frame showed under the cursor, or under the pointer, or on
nothing:

* When the rows were put in another order since that frame, the cursor goes to
  the new index of the file that was drawn under it.
* When that file is gone, when the row was drawn as "…", when a name given to
  ``set_cursor_name`` or a quick search has been found since but the cursor was
  not drawn there yet, or when another source was set, ``current()`` is None and
  Enter, Ins and the Shift keys do nothing until the next draw.
* A key that moves the cursor counts on from that frame, so Down and Enter in
  one batch open the next file. After a change of the order it only moves: what
  is under the cursor then has not been seen, and nothing acts on it until the
  next draw. Marking a range (Shift+PgDn) does nothing until then.
* A click goes to the name that was drawn at the cell, whatever has been
  scrolled, sorted or switched to another view since. A double click that does
  not land on a row opens nothing.

Names are data. Without ``display_name`` a lone surrogate (an undecodable
byte) and the characters that reorder text (U+061C, U+200E, U+200F,
U+202A..U+202E, U+2066..U+2069) are drawn as U+FFFD, like the control
characters ``Screen`` replaces; callbacks and the selection keep the name.

Path and tabs, both off until the app sets them. With
``on_path_click(segment_path)`` the title is a row of segments, and a left
click on one calls it with the path up to and including that segment as the
only argument ("/usr" for "usr" in "/usr/lib"). ``split_path`` cuts the title;
``path_segments``, a ``callable(title) -> [(text, path), ...]``, replaces it
for titles of another form (the texts joined are what is drawn, separators
belong to the segment before them, ``path`` is handed back as it is).
``tabs``, a list of labels, puts a tab strip in the row above the column
titles (left out below 5 rows inside the frame); ``tab`` is the index of the
active one, and a left click on another sets ``tab`` and calls
``on_tab(index, app)``. The list shows nothing else by itself: the app
answers with ``set_source``.

Drag and drop, both halves off until the app sets a callback. The list knows
no file system: the app says what a drag carries and what a drop does.

* ``drag_payload(names, app)`` makes a list a source. A left press on the row
  under the cursor, or on a selected row, that then moves ``drag_distance``
  cells (2) starts a drag (``App.start_drag``): of the selected names when the
  pressed row is selected (``selection_snapshot()``; no drag while that is
  ``PENDING``), else of the pressed name. The callback returns the payload, a
  dict the app fills as it likes, or None for no drag; the text under
  "label", when the dict has one, is drawn at the pointer, else the name or
  the number of items. Until the pointer has moved that far the cursor stays;
  a left press on any other row moves the cursor with the pointer as before,
  and the right button marks as before. ".." is never dragged. The press
  holds for the rows it was made on: a key, another source, another order, a
  refresh, the wheel and a source that published since take it back, and the
  pointer then moves the cursor as on any other row.
* ``on_dropped(payload, name, x, y, mods, app)`` makes a list a target.
  While a drag is over it, the row under the pointer is shown as the target
  when it is a folder (``drop_flags``, default ``DIR | PARENT``) and not one
  of the dragged rows; anywhere else the list as a whole is (its frame is
  drawn in the role "drop"; a list with ``border=False`` has no frame, and
  there only the colour of the label at the pointer tells that the list
  takes the drop). The release calls ``on_dropped``: ``name`` is that row's
  name, or None for the list as a whole; ``x``, ``y`` is the screen cell of
  the release (for a menu) and ``mods`` are the modifier bits of the
  release. The release is told what the list answered last, which is what
  it shows: a row is one the last frame drew at that cell, and a list that
  got another source and was not drawn since takes no drop. A terminal may
  keep Shift+drag for itself, so what the drop does should not hang on a
  modifier held during the drag. The list drops on itself too: the app
  refuses what makes no sense.
* ``drag_ended(app, dropped)`` is what the app calls on the source list when
  its drag is over, however it ended.

Keys. ``FILELIST_KEYS`` and ``FILEPANELS_KEYS`` are data: key name -> action
(a name, a ``(name, arg, ...)`` tuple or a ``callable(widget, app)``). An
instance copies the table into ``keymap``; the app edits or replaces that
copy. The event handlers only look keys up. Every action is also a method
of the same name (``FileList.ACTIONS``, ``FilePanels.ACTIONS``) and
``perform(name, *args)`` runs one by name, which is what a command registry
or a menu calls. Quick search follows Far: Alt+letters start and extend it
(Backspace shortens, Up/Down move to the next/previous match, Escape ends
it, any other key ends it and is handled as usual); with ``typeahead=True``
plain letters do the same and the prefix starts over after a second.

Text shown goes through ``console_ui.i18n`` (keys ``files.*`` and
``hint.filelist`` / ``hint.filepanels``).
"""
import re
import stat
import time

from . import i18n
from .keynames import keypad_fallback
from .screen import BOLD, UNDERLINE, display_width
from .widgets import TYPEAHEAD_RESET, Widget, is_typeahead_key, paint, place

__all__ = ["FileList", "FilePanels", "FILELIST_KEYS", "FILEPANELS_KEYS", "VIEWS",
           "GROUPS", "ROLES", "PENDING", "file_group", "compile_mask", "safe_name",
           "split_path",
           "NAME", "SIZE", "MTIME", "MODE", "FLAGS",
           "DIR", "LINK", "HIDDEN", "EXEC", "ARCHIVE", "BROKEN", "SPECIAL", "PARENT"]

#: Positions in a row tuple.
NAME, SIZE, MTIME, MODE, FLAGS = range(5)
#: Bits of a row's ``flags``.
DIR, LINK, HIDDEN, EXEC, ARCHIVE, BROKEN, SPECIAL, PARENT = (1 << k for k in range(8))

#: Rows ``index_of`` / ``find_prefix`` scan when the source has no method of its own.
SCAN_LIMIT = 100000
#: Rows, and names, whose sizes are read at a time for ``size_mode``: the
#: largest one of the listing, and those of a selection made by name.
SIZE_LIMIT = 20000


class _Pending(object):
    """Answer of ``index_of`` / ``find_prefix``: not known yet."""

    def __repr__(self):
        return "PENDING"


PENDING = _Pending()

ARCHIVE_EXT = frozenset((
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".tbz", ".tbz2", ".xz", ".txz", ".zst",
    ".7z", ".rar", ".lz", ".lz4", ".lzma", ".cab", ".jar", ".war", ".whl", ".deb",
    ".rpm", ".iso", ".z"))

#: view -> ``{"cols": number of columns of the list, "fields": the fields of a row}``.
#: A field is one of "name", "size", "date", "time", "mode", or the key of an
#: extra column of the source (left out while the source has no such column).
VIEWS = {
    "brief": {"cols": 3, "fields": ("name",)},
    "medium": {"cols": 2, "fields": ("name",)},
    "full": {"cols": 1, "fields": ("name", "size", "date", "time")},
    "wide": {"cols": 1, "fields": ("name", "size", "date")},
    "detailed": {"cols": 1, "fields": ("name", "size", "date", "time", "mode")},
}

#: colour group -> (theme role of the text, attributes)
GROUPS = {
    "normal": ("text", 0),
    "dir": ("title", BOLD),
    "exec": ("success", 0),
    "archive": ("secondary", 0),
    "hidden": ("textMuted", 0),
    "link": ("link", 0),
    "broken": ("danger", 0),
    "special": ("warning", 0),
}

#: chrome roles of a list: ``bg`` (body), ``frame`` / ``frame_focus``, ``title``
#: and ``title_focus`` ((fg, bg)), ``header``, ``sep``, ``cursor`` (focused) and
#: ``cursor_idle`` ((fg, bg)), ``marked`` (selected names), ``muted``
#: (placeholders), ``status``, ``search``, ``error`` (the source's last read
#: failed), ``tab`` and ``tab_on`` (the active tab, (fg, bg)), ``drop`` (the
#: frame while a drag would drop on the list) and ``drop_row`` (the row it
#: would drop on, (fg, bg))
ROLES = {
    "bg": "winBg",
    "frame": "border",
    "frame_focus": "accent",
    "title": "title",
    "title_focus": ("selFg", "selBg"),
    "header": "label",
    "sep": "border",
    "cursor": ("selFg", "selBg"),
    "cursor_idle": ("text", "border"),
    "marked": "warning",
    "muted": "textMuted",
    "status": "textDim",
    "search": "accent",
    "error": "danger",
    "tab": "textDim",
    "tab_on": ("text", "border"),
    "drop": "success",
    "drop_row": ("winBg", "success"),
}

#: key -> action, the default table of a ``FileList``
FILELIST_KEYS = {
    "UP": "up", "DOWN": "down", "LEFT": "column_left", "RIGHT": "column_right",
    "PGUP": "page_up", "PGDN": "page_down", "HOME": "home", "END": "end",
    "INSERT": "toggle_select",
    "SHIFT_UP": "select_up", "SHIFT_DOWN": "select_down",
    "SHIFT_PGUP": "select_page_up", "SHIFT_PGDN": "select_page_down",
    "SHIFT_HOME": "select_home", "SHIFT_END": "select_end",
    "+": "select_mask", "-": "deselect_mask", "*": "invert_selection",
    "KP_PLUS": "select_mask", "KP_MINUS": "deselect_mask", "KP_STAR": "invert_selection",
    "ENTER": "activate",
    "CTRL_PGUP": "parent", "CTRL_\\": "root", "\x1c": "root", "CTRL_BACKSLASH": "root",
    "CTRL_R": "refresh",
    "CTRL_F3": ("sort", "name"), "CTRL_F4": ("sort", "ext"),
    "CTRL_F5": ("sort", "mtime"), "CTRL_F6": ("sort", "size"),
    "CTRL_F7": ("sort", "unsorted"),
    "CTRL_1": ("set_view", "brief"), "CTRL_2": ("set_view", "medium"),
    "CTRL_3": ("set_view", "full"), "CTRL_4": ("set_view", "wide"),
    "CTRL_5": ("set_view", "detailed"),
}

#: key -> action, the default table of a ``FilePanels``
FILEPANELS_KEYS = {
    "TAB": "switch_panel", "BACKTAB": "switch_panel",
    "CTRL_U": "swap_panels",
    "CTRL_O": "toggle_panels",
    "CTRL_F1": "toggle_left", "CTRL_F2": "toggle_right",
}

_SORT_OF_FIELD = {"name": "name", "size": "size", "date": "mtime", "time": "mtime"}
_SORT_KEYS = ("name", "ext", "mtime", "size", "unsorted")
_FIELDS = ("name", "size", "date", "time", "mode")      # the built-in columns
#: actions on the file under the cursor: nothing to do while the list waits
#: for a frame
_ON_CURSOR = ("activate", "toggle_select", "select_up", "select_down",
              "select_page_up", "select_page_down", "select_home", "select_end")
_MIN_NAME = 10          # narrowest name column a single-column view keeps
_SIZE_W = 10
_MODE_W = 10
_TEXT_W = 10
_NUMBER_W = 5
_WIDTHS = {}            # strftime pattern -> width of its output


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def file_group(name, mode=None, flags=0):
    """The colour group of a row: "broken", "link", "special", "hidden",
    "dir", "exec", "archive" or "normal" (the first that applies)."""
    flags = flags or 0
    if flags & BROKEN:
        return "broken"
    if flags & LINK:
        return "link"
    if flags & SPECIAL:
        return "special"
    isdir = flags & (DIR | PARENT)
    if not flags & PARENT and (flags & HIDDEN or name.startswith(".")):
        return "hidden"
    if isdir:
        return "dir"
    if flags & EXEC or (mode is not None and mode & 0o111):
        return "exec"
    if flags & ARCHIVE:
        return "archive"
    dot = name.rfind(".")
    if dot > 0 and name[dot:].lower() in ARCHIVE_EXT:
        return "archive"
    return "normal"


def compile_mask(text, case=False):
    """``callable(name) -> bool`` for a Far mask: patterns (``*``, ``?``,
    ``[...]``) separated by commas or semicolons; after a ``|`` the patterns
    that exclude. ``*.*`` means every name. ``*`` and ``?`` match a newline
    like any other character. Case is ignored unless ``case``."""
    text = str(text)
    inc, _bar, exc = text.partition("|")

    def build(part):
        pats = [p.strip() for p in re.split(r"[,;]", part) if p.strip()]
        if not pats:
            return None
        pats = ["*" if p == "*.*" else p for p in pats]
        rx = "|".join("(?:%s)" % _glob(p) for p in pats)
        return re.compile(rx, re.DOTALL | (0 if case else re.IGNORECASE))

    yes, no = build(inc) or re.compile(_glob("*"), re.DOTALL), build(exc)

    def match(name):
        return yes.match(name) is not None and (no is None or no.match(name) is None)
    return match


def _glob(pat):
    """A shell pattern as regex source (for ``re.DOTALL``) that must match the
    whole name."""
    out = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        i += 1
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j = pat.find("]", i + 1)
            if j < 0:
                out.append("\\[")
            else:
                body = pat[i:j]
                i = j + 1
                if body[:1] == "!":
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
        else:
            out.append(re.escape(c))
    return "".join(out) + r"\Z"


# Lone surrogates cannot be encoded for the terminal; the others make a name
# read as another one. ``Screen`` replaces the control characters itself.
_UNSAFE = {c: 0xFFFD for c in list(range(0xD800, 0xE000)) + list(range(0x202A, 0x202F))
           + list(range(0x2066, 0x206A)) + [0x061C, 0x200E, 0x200F]}


def safe_name(name):
    """``name`` as text to draw: every lone surrogate and every character
    that changes the direction of text is U+FFFD. The length stays."""
    return name if name.isprintable() else name.translate(_UNSAFE)


def split_path(path):
    """``[(text, path), ...]``: the root and every folder of a path, each with
    the separators after it, and the path up to there. Knows "/usr/lib",
    "C:\\Users", "\\\\server\\share\\dir", "host:/etc" and "sftp://host/etc"."""
    sep = "/"
    m = re.match(r"[A-Za-z]:[\\/]+|\\\\[^\\/]+[\\/]+[^\\/]+[\\/]*", path)
    if m:
        sep = "\\/"
    else:
        m = re.match(r"/+|[^/]*:/(?:/[^/]*/?)?", path)
    at = m.end() if m else 0
    out = [(path[:at], path[:at])] if at else []
    name = re.compile("([^%s]+)[%s]*" % ((re.escape(sep),) * 2))
    for m in name.finditer(path, at):
        out.append((m.group(), path[:m.end(1)]))
    return out


def _fmt_when(pattern, seconds):
    try:
        return time.strftime(pattern, time.localtime(seconds))
    except (OverflowError, OSError, ValueError):
        return "?"


def _pattern_width(pattern):
    got = _WIDTHS.get(pattern)
    if got is None:
        got = _WIDTHS[pattern] = max(1, len(_fmt_when(pattern, 1000000000)))
    return got


def _fmt_size(size, width):
    """Bytes as digits, or in units when the digits do not fit ``width``."""
    s = "%d" % size
    if len(s) <= width:
        return s
    return i18n.fmt_bytes(size)


def _short_size(size, width):
    """Bytes in units, or as ``_fmt_size`` gives them when that is wider than
    ``width``."""
    s = i18n.fmt_bytes(size)
    return s if display_width(s) <= width else _fmt_size(size, width)


def _fmt_mode(mode, isdir):
    s = stat.filemode(mode)
    if s[:1] == "?":
        s = ("d" if isdir else "-") + s[1:]
    return s


def _tail_fit(s, width):
    """``s`` cut from the left with "…" when it is wider than ``width``."""
    if width <= 0:
        return ""
    if display_width(s) <= width:
        return s
    out, acc = [], 1
    for ch in reversed(s):
        cw = display_width(ch)
        if acc + cw > width:
            break
        out.append(ch)
        acc += cw
    return "…" + "".join(reversed(out))


def _full(r):
    """A row as a 5-tuple, or None when it is not loaded."""
    if r is None or r[0] is None:
        return None
    if len(r) < 5:
        r = tuple(r) + (None,) * (5 - len(r))
    return r


class _Geo(object):
    """Where things are, relative to the widget: the body block (``bx, by,
    bw, bh``), the number of list columns, and per list column the fields
    ``(kind, x offset in the body, width)``; ``seps`` are the x offsets of
    the vertical rules; ``ty`` is the row of the tab strip (0: none). ``bx``
    is 0 for a list without its frame, else 1."""

    __slots__ = ("ty", "hy", "bx", "by", "bw", "bh", "ncols", "spans", "seps", "sy",
                 "per", "header", "status")


class _State(object):
    """What the last draw left behind, and what happened since (kept off the
    widget's attributes so a frame does not count as a widget write, see
    ``Widget.__setattr__``). ``lost`` tells what a key may act on:

    * 0: the file ``aim``, the one drawn under the cursor (or the one a key
      moved to from there);
    * 1: nothing, the row under the cursor has not been drawn with a name;
    * 2: nothing until the next draw, which will show something else there.
    """

    __slots__ = ("epoch", "gen", "asked", "ask_gen", "missing", "parent0", "qs_wait",
                 "cur", "drawn", "geo", "peek", "at", "dirty", "check", "moved", "aim",
                 "lost", "told", "prune", "pruned", "rev", "absent", "cols", "crumbs",
                 "tabs", "largest", "sizes")

    def __init__(self, unseen=False):
        self.epoch = None           # of the last ``_sync``
        self.gen = None
        self.asked = None
        self.ask_gen = None
        self.missing = False
        self.parent0 = None
        self.qs_wait = None
        self.cur = None             # (index, row) of the cursor row the last draw saw
        self.drawn = None           # (stamp, first index, rows) of the last draw
        self.geo = None             # the ``_Geo`` of the last draw
        self.peek = None            # (stamp, index, row) read by a key for the next draw
        self.at = None              # (epoch, gen) ``sel`` is in line with
        self.dirty = False          # the list itself asked for a sort or a refresh
        self.check = False          # a cursor name was set since the last draw
        self.moved = unseen         # the order changed since the last draw
        self.aim = None             # the name a command may act on
        self.lost = 2 if unseen else 0
        self.told = None if unseen else _UNTOLD     # name ``on_select`` was last called for
        self.prune = None           # None, or [gen of the last try, epoch to wait past]
        self.pruned = None          # the epoch the selection was last pruned at
        self.rev = 0                # counts changes of the selection
        self.absent = None          # (key, exceptions the listing does not have)
        self.cols = None            # extra columns: key -> descriptor (None: not read)
        self.crumbs = ()            # (first x, end x, path) of the title's segments
        self.tabs = ()              # (index, first x, width, text) of the tab strip
        self.largest = None         # (key, the largest size of the listing)
        self.sizes = None           # (key, what ``_marked_sizes`` found)


_UNTOLD = object()


# ---------------------------------------------------------------------------
# FileList
# ---------------------------------------------------------------------------
class FileList(Widget):
    """One panel: a double frame holding a virtual list of files (see the
    module text for the row source and the keys).

    ``source``
        the row source; None is an empty list. ``set_source`` replaces it.
    ``title``
        text in the top border (the path); a long one is cut at its start.
    ``view``
        a key of ``views`` (default "full").
    ``on_activate(name, row, app)``
        Enter, a double click. The list opens nothing itself.
    ``on_select(index, app)``
        another file is under the cursor: a key or the mouse moved it (at
        once), or the draw that just ended shows another file there because
        the source changed or ``set_cursor_name`` took effect. ``current()``
        may be None in the first case; the draw then calls again.
    ``on_marks(app)``
        the selection changed.
    ``on_parent(app)`` / ``on_root(app)``
        Ctrl+PgUp / Ctrl+\\ (the list activates a PARENT row at index 0 when
        ``on_parent`` is not set).
    ``typeahead``
        plain letters start a quick search too.
    ``prefetch``
        rows asked for before and after the window, beyond what is shown.
    ``header`` / ``status``
        draw the column titles / the status row (dropped on a small list).
    ``sort`` / ``descending`` / ``dirs_first``
        the order. Given here, it is asked of the first source the list gets
        (when that has ``sort``); left out, a source keeps the order it came
        in and the list takes that for "name", ascending, folders first.
    ``display_name``
        ``callable(name) -> str``: the text drawn for a name (status row and
        info line too); None draws ``safe_name(name)``. An app that wants
        control characters and undecodable bytes spelled out sets its own
        (names are data). Selection, cursor and search keep using the names
        themselves.
    ``extra_columns``
        keys of the source's extra columns shown after the fields of every
        single-column view, as far as they fit (see ``columns`` in the
        module text). Default: none.
    ``on_path_click(segment_path)`` / ``path_segments``
        the title as clickable segments (module text).
    ``tabs`` / ``tab`` / ``on_tab(index, app)``
        a tab strip above the column titles (module text).
    ``border``
        False leaves out the frame and all that belongs to it: the title, the
        tab strip, the status row and the text in the bottom border (totals,
        selection, quick search, the source's error). The column titles are
        in row 0, on a list of 4 rows or more, and the rows take the rest of
        the rectangle. Not for the lists of a ``FilePanels`` with
        ``divider=True``: it takes the border cells between the two for the
        divider, so a click there would reach no row.
    ``short_sizes``
        sizes in the columns in units ("17.9 KB"), where that fits the
        column, not as digits.
    ``size_mode``
        one of ``i18n.SIZE_MODES``: how sizes are written in the size column,
        in extra columns of the kind "size", in the status row and in the
        bottom border; ``short_sizes`` is not looked at then. The status row
        and a selection have the scaled and the exact number, and the date and
        the time leave the status row where there is no room for all. With
        "exact_bytes" the size column is as wide as the largest size, or the
        total of a listing of more than ``SIZE_LIMIT`` rows, needs. The name
        keeps its least width and the last columns go for that, as in any
        narrow list. None (the default): as ``short_sizes`` says.
    ``folder_sizes``
        what the app counted: a dict name -> ``(bytes, left)`` for entries the
        source has no size for. ``bytes`` is None while they are counted
        ("\u2026"), ``left`` how many entries could not be; the size column has
        a ">" before such a number. It stands in the place of "Folder" and
        counts in ``selected_size``. The order "size" knows it when the app
        gives it to the source too (``set_sizes`` of the row source).
        The app keeps the dict, and draws again when it changes it.
    ``on_header(field, btn, app)``
        a press on a column title, ``btn`` as in ``on_click`` (2: right).
        True: that was all; else the list is sorted by the column, whatever
        the button.
    ``dir_slash``
        a "/" after the names of folders in the list, not after "..". A name
        too long for its column is cut before the "/".
    ``drag_payload(names, app)`` / ``on_dropped(payload, name, x, y, mods, app)``
        drag and drop (module text). Both None: nothing is dragged out of
        the list and nothing dropped on it.
    """

    kind = "filelist"
    stretch = "both"
    min_wh = (8, 4)
    hint = "hint.filelist"
    #: Names of the actions, each also a method (``perform`` runs one by name).
    ACTIONS = ("up", "down", "column_left", "column_right", "page_up", "page_down",
               "home", "end", "toggle_select", "select_up", "select_down",
               "select_page_up", "select_page_down", "select_home", "select_end",
               "select_mask", "deselect_mask", "invert_selection", "select_all",
               "clear_selection", "activate", "parent", "root", "refresh", "sort",
               "set_view", "next_view", "quick_search", "cancel_search")
    #: Rows the wheel moves the cursor.
    wheel_lines = 3
    #: Most rows a Shift+PgUp/PgDn/Home/End selection marks.
    range_limit = 2000
    #: Cells the pointer moves from a left press on the cursor row or on a
    #: selected row before a drag starts (``drag_payload``).
    drag_distance = 2
    #: Flags of the rows that take a drop for themselves (``on_dropped`` gets
    #: their name); a drop on any other row is one on the list as a whole.
    drop_flags = DIR | PARENT

    def __init__(self, x, y, w, h, source=None, title="", view="full", sort=None,
                 descending=None, dirs_first=None, on_activate=None, on_select=None,
                 on_marks=None, typeahead=False, prefetch=0, header=True, status=True,
                 keymap=None, name=None, tooltip=None, hidden=False):
        super().__init__(x, y, w, h, focusable=True, name=name, tooltip=tooltip,
                         frame="none", hidden=hidden)
        self.source = source
        self.title = title
        self.view = view
        self.views = dict(VIEWS)
        self.groups = dict(GROUPS)
        self.roles = dict(ROLES)
        self.keymap = dict(FILELIST_KEYS if keymap is None else keymap)
        self.sort_key = "name" if sort is None else sort
        self.sort_desc = bool(descending)
        self.dirs_first = True if dirs_first is None else dirs_first
        # an order the caller chose, still to be asked of the first source
        self._sort_first = not (sort is None and descending is None and dirs_first is None)
        self.on_activate, self.on_select, self.on_marks = on_activate, on_select, on_marks
        self.on_parent = None
        self.on_root = None
        self.typeahead = typeahead
        self.prefetch = prefetch
        self.header = header
        self.status = status
        #: ``callable(name, mode, flags) -> group name``; replaces ``file_group``
        self.classify = file_group
        #: right click: "select" (Far) or "menu" (``context_items``)
        self.right_click = "select"
        #: items for the context menu in ``App.popup_menu`` shape, or a callable(list, app)
        self.context_items = None
        #: seconds -> monotonic clock (tests replace it)
        self.clock = time.monotonic
        #: drop selected names that a new listing no longer has (after
        #: ``refresh`` or a change the source saw itself; no ``on_marks``).
        #: False: the app looks after that, and the list never asks the source
        #: about selected names
        self.prune_on_refresh = True
        #: ``callable(name) -> str`` shown instead of the name (None: ``safe_name``)
        self.display_name = None
        #: keys of the source's extra columns to show in single-column views
        self.extra_columns = ()
        #: ``callable(segment_path)``: the title is clickable segments
        self.on_path_click = None
        #: ``callable(title) -> [(text, path)]`` replacing ``split_path``
        self.path_segments = None
        #: labels of the tab strip (none: no strip), the active one, and
        #: ``callable(index, app)`` for a click on another
        self.tabs = ()
        self.tab = 0
        self.on_tab = None
        #: drag and drop (module text): ``callable(names, app) -> dict | None``
        #: and ``callable(payload, name, x, y, mods, app)``
        self.drag_payload = None
        self.on_dropped = None
        #: the frame, sizes in units, a "/" after folder names (class text)
        self.border = True
        self.short_sizes = False
        self.dir_slash = False
        #: how sizes are written, those of folders, presses on a title (class text)
        self.size_mode = None
        self.folder_sizes = {}
        self.on_header = None
        self.sel = 0                    # index of the cursor row
        self.top = 0                    # index of the first row shown
        self.cursor_name = None         # name at the cursor, last seen
        self._marks = {}                # name -> size (None = unknown)
        self._all = False               # marks are the exceptions of "all selected"
        self._qs = None                 # quick search text, None = off
        self._qs_at = 0.0
        self._qs_plain = False
        self._resolve = False           # find the cursor by name before drawing
        self._rdrag = None              # right-drag: True = selecting, False = deselecting
        self._rlast = None
        self._last_mask = "*"
        self._chrome_at = None          # when a left press last landed on no row
        self._chrome_held = False       # ... on a path segment or a tab
        # A left press that may become a drag: (lx, ly, name, the source,
        # its (epoch, gen) then).
        self._press = None
        # (the drag of the app, the names in it) while this list is its source.
        self._dragged = None
        self._drop = None               # ("row", name) / ("panel", None): a drag is over it
        self._app = None
        object.__setattr__(self, "_st", _State())
        self._order_first()

    # ---- the source ---------------------------------------------------------
    def set_source(self, source):
        """Show another source (another directory): cursor, window, selection
        and quick search start over. The old one is not closed. When the list
        was drawn before, nothing acts on the new rows until they are drawn."""
        self._disarm()
        self.source = source
        self.sel = self.top = 0
        self.cursor_name = None
        self._marks.clear()
        self._all = False
        self._qs = None
        self._resolve = False
        old = self._st
        object.__setattr__(self, "_st", _State(old.drawn is not None or old.lost == 2))
        self._order_first()

    def _order_first(self):
        """Ask the first source for the order given to the constructor."""
        if self._sort_first and self.source is not None:
            self._sort_first = False
            f = getattr(self.source, "sort", None)
            if callable(f):
                f(self.sort_key, self.sort_desc, self.dirs_first)

    def _n(self):
        src = self.source
        if src is None:
            return 0
        c = getattr(src, "count", None)
        if c is None:
            return len(src)
        return int(c() if callable(c) else c)

    def _row(self, i):
        """Row ``i`` as a 5-tuple, or None when it is not loaded."""
        return _full(self.source.row(i))

    def _stamp(self):
        """What tells one state of the source from another, or None when the
        source has neither ``epoch`` nor ``gen``."""
        ep, gen = getattr(self.source, "epoch", None), getattr(self.source, "gen", None)
        return None if ep is None and gen is None else (ep, gen)

    def _seen_row(self, i):
        """Row ``i``, from the last draw when the source did not change since;
        a row read here is kept for the next draw."""
        stamp = self._stamp()
        st = self._st
        if stamp is not None:
            d, p = st.drawn, st.peek
            if d is not None and not st.moved and d[0] == stamp and d[1] <= i < d[1] + len(d[2]):
                return d[2][i - d[1]]
            if p is not None and p[0] == stamp and p[1] == i:
                return p[2]
        r = self._row(i)
        if stamp is not None and r is not None:
            st.peek = (stamp, i, r)
        return r

    def _read_window(self, lo, hi):
        """The rows lo .. hi-1 for a draw, None for each that is not loaded."""
        f = getattr(self.source, "rows", None)
        if callable(f):
            got = [_full(r) for r in f(lo, hi)][:hi - lo] if hi > lo else []
            return got + [None] * (hi - lo - len(got))
        p, self._st.peek = self._st.peek, None
        if p is not None and p[0] == self._stamp():
            return [p[2] if i == p[1] else self._row(i) for i in range(lo, hi)]
        return [self._row(i) for i in range(lo, hi)]

    def current(self):
        """The row under the cursor, or None: an empty list, a row that was
        not loaded when it was drawn, or a list that waits for its next frame
        (see "What a key or a click acts on" in the module text)."""
        self._catch_up()
        if self._st.lost:
            return None
        n = self._n()
        if not 0 <= self.sel < n:
            return None
        r = self._row(self.sel)
        st = self._st
        if r is not None and st.drawn is not None and r[NAME] != st.aim:
            st.moved, st.lost = True, 2     # a source that did not say it changed
            return None
        return r

    def _unseen(self):
        """The last frame does not show this list (any more): nothing acts on
        its rows until one does."""
        st = self._st
        st.drawn = st.geo = None
        st.moved, st.lost = True, 2

    def current_name(self):
        """The name of ``current()``, with one exception: after
        ``set_source``, while the first frame is still to come, it is the name
        that frame will show under the cursor, so that an app can note where
        its panel stands. A command asks ``current()``, which is None then."""
        r = self.current()
        if r is None and self._st.drawn is None and self.source is not None \
                and 0 <= self.sel < self._n():
            r = self._row(self.sel)
        return r[0] if r else None

    def shown_name(self, name):
        """The text drawn for ``name`` (``display_name``, else ``safe_name``)."""
        f = self.display_name
        return safe_name(name) if f is None else f(name)

    @property
    def resolving(self):
        """True while the cursor waits to be put on its name again (after a
        re-sort, a refresh or ``set_cursor_name``)."""
        return self._resolve

    def set_cursor_name(self, name):
        """Put the cursor on the row called ``name``: at the next draw when
        the source knows its index, else at the draw after it does
        (``index_of`` answering ``PENDING``). Until that draw ``current()`` is
        None if the index is known, else the row drawn under the cursor. None
        leaves the cursor where it is."""
        if name is None:
            return
        self.cursor_name = name
        self._resolve = True
        self._st.gen = None
        self._st.check = True

    def selection_state(self):
        """``(all_, marks)``: the selection as ``set_selection`` takes it
        (``marks`` a new dict name -> size or None; with ``all_`` the names
        that are *not* selected)."""
        return self._all, dict(self._marks)

    def set_selection(self, marks, all_=False):
        """Replace the selection: ``marks`` an iterable of names or a dict
        name -> size; ``all_``: every row except those. No ``on_marks``."""
        if isinstance(marks, dict):
            self._marks = dict(marks)
        else:
            self._marks = dict.fromkeys(marks)
        self._st.rev += 1
        self._marks.pop("..", None)
        self._all = bool(all_)

    def mark_names(self, names, on=True, app=None):
        """Select (``on``) or deselect the rows called ``names`` (sizes
        unknown); ``on_marks`` once."""
        for nm in names:
            self._mark(nm, on)
        self._fire_marks(app)

    def cursor_row(self):
        """The row under the cursor as the last draw saw it, without asking
        the source again (``current()`` when the cursor has moved since)."""
        c = self._st.cur
        if c is not None and c[0] == self.sel and c[1] is not None:
            return c[1]
        return self.current()

    # ---- geometry -----------------------------------------------------------
    def _columns(self):
        """The source's extra columns, key -> 5-tuple (``columns``)."""
        st = self._st
        if st.cols is None:
            st.cols = {}
            f = getattr(self.source, "columns", None)
            if callable(f) and callable(getattr(self.source, "cell", None)):
                for c in f():
                    st.cols[c[0]] = tuple(c) + (None,) * (5 - len(c))
        return st.cols

    def _sort_of(self, kind):
        """The sort key a column's title stands for, or None."""
        if kind in _FIELDS:
            return _SORT_OF_FIELD.get(kind)
        c = self._columns().get(kind)
        return c and c[4]

    def _label(self, kind):
        """The title of a column."""
        key = "files.col." + kind
        if kind in _FIELDS or i18n.has(key):
            return i18n.t(key)
        return safe_name(str(self._columns()[kind][1] or kind))

    def _field_w(self, kind):
        if kind not in _FIELDS:
            _key, _title, width, what, _sort = self._columns()[kind]
            if width:
                return width
            if what == "time":
                return self._field_w("date") + 1 + self._field_w("time")
            return {"size": _SIZE_W, "number": _NUMBER_W}.get(what, _TEXT_W)
        if kind == "size":
            return _SIZE_W
        if kind == "mode":
            return _MODE_W
        if kind == "date":
            return _pattern_width(i18n.t("fmt.date"))
        return _pattern_width(i18n.t("fmt.time"))

    def _largest(self):
        """The largest size of the listing, or its total where that fits the
        usual column too or the listing is long."""
        src, st = self.source, self._st
        n = self._n()
        key = (self._stamp(), n)
        if st.largest is None or st.largest[0] != key:
            most = getattr(src, "total_size", None)
            if n <= SIZE_LIMIT and (most is None or len(i18n.fmt_number(most)) > _SIZE_W):
                f = getattr(src, "rows", None)
                rows = f(0, n) if callable(f) else (src.row(i) for i in range(n))
                rows = (_full(r) for r in rows)
                most = max((r[SIZE] or 0 for r in rows
                            if r is not None and not (r[FLAGS] or 0) & PARENT), default=0)
            st.largest = (key, most or 0)
        return max([st.largest[1]] + [size or 0 for size, _left in self.folder_sizes.values()])

    def _exact_w(self, room):
        """The width of the size column for exact numbers, at most ``room``."""
        return max(_SIZE_W, min(room, len(i18n.fmt_number(self._largest()))))

    def _geo(self):
        w, h = self.w, self.h
        g = _Geo()
        edge = 1 if self.border else 0
        iw, ih = max(0, w - 2 * edge), max(0, h - 2 * edge)
        g.ty = 1 if edge and self.tabs and ih >= 5 else 0
        ih -= g.ty
        g.header = 1 if self.header and ih >= 4 else 0
        stat_rows = 2 if edge and self.status and ih >= 5 else 0
        g.status = bool(stat_rows)
        g.bh = max(0, ih - g.header - stat_rows)
        g.bx, g.by, g.bw = edge, edge + g.ty + g.header, iw
        g.hy = edge + g.ty
        g.sy = g.by + g.bh
        spec = self.views.get(self.view) or VIEWS["full"]
        ncols = max(1, spec["cols"])
        fields = list(spec["fields"])
        if ncols == 1:
            if self.extra_columns:
                fields += [k for k in self.extra_columns if k not in fields]
            if any(k not in _FIELDS for k in fields):
                cols = self._columns()
                fields = [k for k in fields if k in _FIELDS or k in cols] or ["name"]
        seps = []
        if ncols > 1:
            while ncols > 1 and (iw - (ncols - 1)) // ncols < 6:
                ncols -= 1
        if ncols > 1:
            base, extra = divmod(iw - (ncols - 1), ncols)
            spans, x0 = [], 0
            for c in range(ncols):
                wd = base + (1 if c < extra else 0)
                spans.append([("name", x0, wd)])
                x0 += wd
                if c < ncols - 1:
                    seps.append(x0)
                    x0 += 1
        else:
            wide = [0] + [self._field_w(k) for k in fields[1:]]
            if self.size_mode == "exact_bytes" and "size" in fields[1:]:
                k = fields.index("size")
                wide[k] = self._exact_w(iw - _MIN_NAME - sum(wide[:k]) - k)
            while len(fields) > 1 and iw - sum(wide) - len(fields) + 1 < _MIN_NAME:
                fields.pop()
                wide.pop()
            wide[0] = max(1, iw - sum(wide) - len(fields) + 1)
            x0, span = 0, []
            for k, kind in enumerate(fields):
                wd = wide[k]
                span.append((kind, x0, wd))
                x0 += wd
                if k < len(fields) - 1:
                    seps.append(x0)
                    x0 += 1
            spans = [span]
        g.ncols, g.spans, g.seps = ncols, spans, seps
        g.per = max(1, g.bh) * ncols
        return g

    def _per_page(self):
        return self._geo().per

    def window(self):
        """``(first, count)``: the rows the list shows now."""
        n = self._n()
        per = self._per_page()
        return self.top, max(0, min(per, n - self.top))

    # ---- cursor and view ----------------------------------------------------
    def _chase(self, n=None, per=None):
        n = self._n() if n is None else n
        per = self._per_page() if per is None else per
        sel = max(0, min(self.sel, n - 1))
        top = max(0, min(self.top, n - per))
        if sel < top:
            top = sel
        elif sel >= top + per:
            top = sel - per + 1
        self.sel, self.top = sel, top

    def _goto(self, i, app=None, seen=None):
        """Put the cursor on row ``i``. ``seen``: the name the last frame
        showed at the cell that was clicked; without it a key moves the
        cursor from where that frame has it."""
        self._catch_up()
        st = self._st
        n = self._n()
        i = max(0, min(i, n - 1))
        moved = i != self.sel
        self.sel = i
        r = self._seen_row(i) if i < n else None
        # the name, before a timer can put the rows in another order
        name = self.cursor_name = st.aim = None if r is None else r[NAME]
        if r is not None:
            self._resolve = False       # moved by hand: nothing to wait for
        if seen is not None and seen == name:
            st.lost = 0
        elif st.moved or (seen is not None and r is not None):
            st.lost = 2
        else:
            st.lost = 1 if r is None or self._drawn_unnamed(i) else 0
        self._chase(n)
        if moved:
            st.told = name if st.lost == 0 else None
            self._fire_select(app)

    def _drawn_unnamed(self, i):
        """Did the last frame show row ``i`` as "…"? (same order as now)"""
        d = self._st.drawn
        return d is not None and d[1] <= i < d[1] + len(d[2]) and d[2][i - d[1]] is None

    def _fire_select(self, app=None):
        if self.on_select:
            self.on_select(self.sel, app or self._app)

    def _remember_cursor(self):
        if self.cursor_name is None and self.source is not None and self._n():
            r = self._row(self.sel) if self.sel < self._n() else None
            if r is not None:
                self.cursor_name = r[0]

    def _index_of(self, name, n):
        src = self.source
        f = getattr(src, "index_of", None)
        if callable(f):
            return f(name)
        for i in range(min(n, SCAN_LIMIT)):
            r = src.row(i)
            if r is not None and r[0] == name:
                return i
        return None

    def _show_at(self, i, n, per):
        """The cursor to row ``i``, in the middle when it was out of sight."""
        self.sel = i
        if not self.top <= i < self.top + per:
            self.top = max(0, i - per // 2)
        self._chase(n, per)

    def _resolve_cursor(self, n, per):
        """For a draw: put the cursor on the row of ``cursor_name``."""
        name = self.cursor_name
        idx = self._index_of(name, n) if name is not None and n else None
        if idx is PENDING:
            self._chase(n, per)         # asked again when ``gen`` moves
            return
        self._resolve = False
        if idx is None:
            self._chase(n, per)
        else:
            self._show_at(idx, n, per)

    def _new_listing(self, ep):
        """The rows are others, or in another order."""
        st = self._st
        st.parent0 = None
        st.gen = None                   # look for the cursor's name at once
        self._resolve = True
        if self.prune_on_refresh and st.prune is None and (ep is None or ep != st.pruned):
            st.prune = [None, None]

    def _sync(self):
        """For a draw: bring cursor and window in line with the source;
        ``(n, geo)``."""
        src = self.source
        st = self._st
        n = self._n()
        g = self._geo()
        if src is None:
            self.sel = self.top = 0
            return n, g
        ep = getattr(src, "epoch", None)
        gen = getattr(src, "gen", None)
        st.at = (ep, gen)
        if ep != st.epoch or st.dirty:
            if st.epoch is not None or st.dirty:
                self._new_listing(ep)
            st.epoch, st.dirty = ep, False
        if self._resolve and (st.gen is None or gen != st.gen):
            self._resolve_cursor(n, g.per)
        else:
            self._chase(n, g.per)
        if st.prune is not None:
            self._prune_again(ep, gen)
        new, st.gen = gen != st.gen, gen
        if st.qs_wait is not None and new:
            wait, st.qs_wait = st.qs_wait, None
            if self._qs is not None:
                i = self._find_prefix(*wait)
                if i is PENDING:
                    st.qs_wait = wait
                elif i is not None:
                    self.sel, self.cursor_name, self._resolve = i, None, False
                    self._chase(n, g.per)
        return n, g

    def _catch_up(self):
        """For everything but a draw: follow a source that changed since the
        last one. The cursor stays on the file ``aim`` that the frame showed
        under it; where the next frame will show another file there, ``lost``
        says so. The cursor itself goes to a name it waits for in ``_sync``
        only."""
        st = self._st
        src = self.source
        if src is None:
            return
        if st.drawn is None:            # nothing was shown: no frame to keep to
            if self._resolve:
                self._sync()
            return
        at = (getattr(src, "epoch", None), getattr(src, "gen", None))
        if at == st.at and not st.dirty and not st.check:
            return
        new = at != st.at
        moved = st.dirty or at[0] != st.at[0]
        st.at, st.dirty, st.check = at, False, False
        n, per = self._n(), self._per_page()
        if moved:
            st.moved, st.peek = True, None
            self._new_listing(at[0])
            i = self._index_of(st.aim, n) if st.aim is not None and n else None
            if i is None or i is PENDING:
                if i is None:
                    st.aim = None
                st.lost = 2
                self._chase(n, per)
            else:
                self._show_at(i, n, per)
        else:
            self._chase(n, per)
        if st.lost != 2 and n:
            i = None
            if self._resolve and self.cursor_name not in (None, st.aim):
                i = self._index_of(self.cursor_name, n)
            elif new and st.qs_wait is not None and self._qs is not None:
                i = self._find_prefix(*st.qs_wait)
            if i is not None and i is not PENDING and i != self.sel:
                st.lost = 2
        if st.prune is not None:
            self._prune_again(*at)

    def _ask(self, n, g):
        """Tell the source which window is shown (see ``want``)."""
        src = self.source
        f = getattr(src, "want", None)
        if not callable(f):
            return
        st = self._st
        first = max(0, self.top - self.prefetch)
        last = min(n, self.top + g.per + self.prefetch)
        key = (first, last - first, st.epoch, n)
        gen = getattr(src, "gen", None)
        if key != st.asked or (st.missing and gen != st.ask_gen):
            st.asked, st.ask_gen = key, gen
            f(first, last - first)

    # ---- selection ----------------------------------------------------------
    def is_selected(self, name):
        """Is the row called ``name`` selected? ("..": never)"""
        return name != ".." and ((name in self._marks) != self._all)

    def _mark(self, name, on, size=None):
        if name == "..":
            return
        self._st.rev += 1
        if on != self._all:             # a listed name is selected / an exception
            self._marks[name] = size
        else:
            self._marks.pop(name, None)

    def _fire_marks(self, app=None):
        if self.on_marks:
            self.on_marks(app or self._app)

    def _has_parent(self):
        st = self._st
        if st.parent0 is None:
            r = self.source.row(0) if self._n() else None
            if r is None:
                return False            # not loaded yet: ask again
            st.parent0 = bool(len(r) > 4 and r[4] and r[4] & PARENT)
        return st.parent0

    def _absent(self):
        """The exceptions of "all but these" that the listing does not have
        now, as far as the source can tell."""
        src, st = self.source, self._st
        if not (self._all and self._marks and self.prune_on_refresh
                and callable(getattr(src, "index_of", None))):
            return ()
        stamp = self._stamp()
        key = (stamp, st.rev, len(self._marks))
        if stamp is None or st.absent is None or st.absent[0] != key:
            st.absent = (key, frozenset(nm for nm in self._marks if src.index_of(nm) is None))
        return st.absent[1]

    def selected_count(self):
        """How many rows are selected."""
        self._catch_up()
        if not self._all:
            return len(self._marks)
        n = self._n()
        return max(0, n - (len(self._marks) - len(self._absent()))
                   - (1 if self._has_parent() else 0))

    def selected_bytes(self):
        """Bytes of the selected rows, or None when a size is not known."""
        self._catch_up()
        gone = self._absent()
        sizes = [v for nm, v in self._marks.items() if nm not in gone]
        if None in sizes:
            return None
        if not self._all:
            return sum(sizes)
        total = getattr(self.source, "total_size", None)
        return None if total is None else max(0, total - sum(sizes))

    def selected_size(self):
        """``(bytes, left)``: the sizes in the selection that are known, those
        of ``folder_sizes`` included, and how many of its entries have none, or
        have one that is not the whole. ``(None, count)`` when nothing can be
        said. Entries without a size that a source counts as 0 bytes in
        ``totals`` are not in ``left`` after ``select_all``, but for its
        folders."""
        self._catch_up()
        st = self._st
        key = (self._stamp(), st.rev, len(self._marks), self._all)
        if key[0] is None or st.sizes is None or st.sizes[0] != key:
            st.sizes = (key, self._marked_sizes())
        size, left, bare = st.sizes[1]
        if size is None:
            return None, self.selected_count()
        counted = self.folder_sizes
        if self._all:
            here = getattr(self.source, "index_of", None)
            bare = [nm for nm in counted if nm not in self._marks
                    and (not callable(here) or here(nm) is not None)]
        for nm in bare if counted else ():
            got, short = counted.get(nm, (None, 0))
            if got is not None:
                size += got
                left -= not short
        return size, left

    def _marked_sizes(self):
        """For ``selected_size``: ``(bytes, left, names)`` without
        ``folder_sizes``; ``names``: the selected ones that have no size."""
        src = self.source
        gone = self._absent()
        size, bare, look = 0, [], []
        for nm, v in self._marks.items():
            if v is not None and nm not in gone:
                size += v
            elif v is None and nm not in gone:
                look.append(nm)
        find = getattr(src, "index_of", None)
        if len(look) > SIZE_LIMIT:
            return None, 0, ()
        folders = 0
        for nm in look:                     # marked by name: the row has the size
            i = find(nm) if callable(find) else None
            row = None if i is None or i is PENDING else self._row(i)
            if row is None or row[SIZE] is None:
                bare.append(nm)
                folders += row is not None and bool((row[FLAGS] or 0) & DIR)
            else:
                size += row[SIZE]
        if not self._all:
            return size, len(bare), bare
        f = getattr(src, "totals", None)
        total, dirs = getattr(src, "total_size", None), f()[1] if callable(f) else None
        if total is None:
            return None, 0, ()
        # the names are the exceptions; what is still read is not in the total
        left = max(0, (dirs or 0) - folders) + bool(getattr(src, "loading", False))
        return max(0, total - size), left, ()

    def selected_names(self):
        """Names of the selected rows as they are now. After ``select_all``
        this walks the source (``names_matching("*")`` or every row): the
        answer changes with the listing, and has only the rows loaded so far
        while that is not complete. For a command use
        ``selection_snapshot()``."""
        self._catch_up()
        if not self._all:
            return list(self._marks)
        return [nm for nm, _s in self._scan("*") if nm not in self._marks and nm != ".."]

    def selection_snapshot(self):
        """The selected names as a list of its own, for a command (copy,
        delete) to act on: take it once, when the user confirms. ``PENDING``
        while the source cannot name every row (only after ``select_all``);
        ask again when its ``gen`` has moved."""
        self._catch_up()
        if not self._all:
            return list(self._marks)
        src = self.source
        f = getattr(src, "names_matching", None)
        if callable(f):
            names = f("*")
            if names is PENDING:
                return PENDING
        else:
            if getattr(src, "loading", False):
                return PENDING
            names = []
            for i in range(self._n()):
                r = self._row(i)
                if r is None:
                    return PENDING
                names.append(r[NAME])
        return [nm for nm in names if nm not in self._marks and nm != ".."]

    def _scan(self, mask):
        """``(name, size)`` of the rows a mask matches; of those loaded so
        far while the source cannot tell all."""
        src = self.source
        f = getattr(src, "names_matching", None)
        got = f(mask) if callable(f) else PENDING
        if got is not PENDING:
            return [(nm, None) for nm in got]
        pred = compile_mask(mask)
        out = []
        for i in range(min(self._n(), SCAN_LIMIT * 10)):
            r = src.row(i)
            if r is not None and r[0] is not None and pred(r[0]):
                out.append((r[0], r[1] if len(r) > 1 else None))
        return out

    def select_all(self, app=None):
        """Select every row (kept as "all but these names"). This is live: a
        file that appears later is selected too, even before a frame shows
        it. A command therefore acts on ``selection_snapshot()``."""
        self._all = True
        self._marks.clear()
        self._st.rev += 1
        self._fire_marks(app)

    def clear_selection(self, app=None):
        self._all = False
        self._marks.clear()
        self._st.rev += 1
        self._fire_marks(app)

    def invert_selection(self, app=None):
        """Select what is not selected (O(1): the set of names is kept)."""
        self._all = not self._all
        st = self._st
        st.rev += 1
        if not self._all and self._marks and self.prune_on_refresh and self.source is not None:
            # the exceptions were kept while their files were away
            st.prune = [None, None]
            self._prune_again(getattr(self.source, "epoch", None),
                              getattr(self.source, "gen", None))
        self._fire_marks(app)

    def toggle_select(self, advance=True, app=None):
        """Select or deselect the row under the cursor (Ins) and move down."""
        r = self.current()
        if r is not None and not (r[FLAGS] or 0) & PARENT:
            self._mark(r[NAME], not self.is_selected(r[NAME]), r[SIZE])
            self._fire_marks(app)
        if advance:
            self._goto(self.sel + 1, app)

    def select_down(self, app=None):
        """Mark the row under the cursor and move down (Shift+Down)."""
        self._mark_current(app)
        self._goto(self.sel + 1, app)

    def select_up(self, app=None):
        """Mark the row under the cursor and move up (Shift+Up)."""
        self._mark_current(app)
        self._goto(self.sel - 1, app)

    def _mark_current(self, app=None):
        r = self.current()
        if r is not None and not (r[FLAGS] or 0) & PARENT:
            self._mark(r[NAME], True, r[SIZE])
            self._fire_marks(app)

    def _mark_range(self, a, b, app=None):
        """Mark the loaded rows a..b (at most ``range_limit`` of them)."""
        self._st.rev += 1
        lo, hi = max(0, min(a, b)), min(self._n() - 1, max(a, b))
        hi = min(hi, lo + self.range_limit - 1)
        for i in range(lo, hi + 1):
            r = self._row(i)
            if r is not None and not (r[FLAGS] or 0) & PARENT:
                self._mark(r[NAME], True, r[SIZE])
        self._fire_marks(app)

    def _select_to(self, i, a, b, app):
        """Mark the rows a..b and move to ``i``; nothing at all when the rows
        changed since the user saw them."""
        self._catch_up()
        if self._st.moved or self._st.lost == 2:
            return
        self._mark_range(a, b, app)
        self._goto(i, app)

    def select_page_down(self, app=None):
        self._catch_up()
        per = self._per_page()
        self._select_to(self.sel + per, self.sel, self.sel + per - 1, app)

    def select_page_up(self, app=None):
        self._catch_up()
        per = self._per_page()
        self._select_to(self.sel - per, self.sel - per + 1, self.sel, app)

    def select_end(self, app=None):
        self._catch_up()
        self._select_to(self._n() - 1, self.sel, self._n() - 1, app)

    def select_home(self, app=None):
        self._catch_up()
        self._select_to(0, 0, self.sel, app)

    def select_mask(self, mask=None, select=True, app=None):
        """Select (or, ``select=False``, deselect) the names a Far mask
        matches. Without ``mask`` the app is asked (``App.input_box``)."""
        app = app or self._app
        if mask is None:
            box = getattr(app, "input_box", None)
            if box is None:
                return False
            mask = box(i18n.t("files.mask.title" if select else "files.deselect.title"),
                       i18n.t("files.mask.prompt"), self._last_mask)
            if not mask:
                return True
            self._last_mask = mask
        for nm, size in self._scan(mask):
            self._mark(nm, select, size)
        self._fire_marks(app)

    def deselect_mask(self, mask=None, app=None):
        return self.select_mask(mask, False, app)

    def prune_selection(self):
        """Drop selected names that are no longer in the source (needs
        ``index_of``; names it answers ``PENDING`` for are kept). The
        exceptions of "all but these" are never dropped. True when there was
        a ``PENDING``."""
        if self._all or not callable(getattr(self.source, "index_of", None)):
            return False
        pending = False
        for nm in list(self._marks):
            i = self.source.index_of(nm)
            if i is None:
                del self._marks[nm]
                self._st.rev += 1
            elif i is PENDING:
                pending = True
        return pending

    def _prune_again(self, ep, gen):
        """A new listing was announced (``st.prune``): prune once it is in,
        and again while the source does not know every name."""
        st = self._st
        tried, old = st.prune
        if not self.prune_on_refresh:
            st.prune = None
            return
        src = self.source
        if (getattr(src, "loading", False) or getattr(src, "error", None) is not None
                or (gen is not None and gen == tried)):
            return
        if self.prune_selection() or (old is not None and ep == old):
            st.prune = [gen, old]       # when ``gen`` moves
        else:
            st.prune, st.pruned = None, ep

    # ---- moving -------------------------------------------------------------
    def up(self, app=None):
        self.move(-1, app)

    def down(self, app=None):
        self.move(1, app)

    def page_up(self, app=None):
        self.move(-self._per_page(), app)

    def page_down(self, app=None):
        self.move(self._per_page(), app)

    def home(self, app=None):
        self._goto(0, app)

    def end(self, app=None):
        self._goto(self._n() - 1, app)

    def column_left(self, app=None):
        """One list column left (multi-column views only)."""
        g = self._geo()
        if g.ncols < 2:
            return False
        self.move(-g.bh, app)

    def column_right(self, app=None):
        g = self._geo()
        if g.ncols < 2:
            return False
        self.move(g.bh, app)

    def move(self, delta, app=None):
        """Move the cursor ``delta`` rows from the file it is on."""
        self._catch_up()
        self._goto(self.sel + delta, app)

    # ---- sorting, views -----------------------------------------------------
    def set_sort(self, key, descending=False, dirs_first=None, app=None):
        """Put the source in this order (no toggling)."""
        self._disarm()
        self._remember_cursor()
        self.sort_key, self.sort_desc = key, bool(descending)
        if dirs_first is not None:
            self.dirs_first = dirs_first
        f = getattr(self.source, "sort", None)
        if callable(f):
            f(self.sort_key, self.sort_desc, self.dirs_first)
            self._st.dirty = True       # whatever the source says about it
        self._resolve = True
        self._st.gen = None

    def sort_keys(self):
        """The sort keys of the source: what it declares (``sort_keys()``),
        else the five built-in ones."""
        f = getattr(self.source, "sort_keys", None)
        return tuple(f()) if callable(f) else _SORT_KEYS

    def sort(self, key=None, descending=None, dirs_first=None, app=None):
        """Sort by ``key`` (Ctrl+F3..F7). The same key again reverses the
        order (Far); ``descending`` says so outright. False when the source
        declares its keys and this is none of them."""
        key = self.sort_key if key is None else key
        if callable(getattr(self.source, "sort_keys", None)) and key not in self.sort_keys():
            return False
        if descending is None:
            descending = (not self.sort_desc) if key == self.sort_key else False
        self.set_sort(key, descending, dirs_first, app)

    def set_view(self, view, app=None):
        """Show the rows in view mode ``view`` (a key of ``views``)."""
        if view not in self.views:
            return False
        self.view = view
        self._chase()

    def next_view(self, app=None):
        names = list(self.views)
        self.set_view(names[(names.index(self.view) + 1) % len(names)] if self.view in names
                      else names[0])

    def refresh(self, app=None):
        """Read the source again, keeping the cursor on its name and
        dropping selected names that went away."""
        self._disarm()
        self._remember_cursor()
        old = getattr(self.source, "epoch", None)
        f = getattr(self.source, "refresh", None)
        st = self._st
        if callable(f):
            f()
            st.dirty = True
        self._resolve = True
        st.asked = st.gen = st.parent0 = st.cols = None
        if self.prune_on_refresh:
            if getattr(self.source, "error", None) is None:
                self.prune_selection()
            # a source that reads in a thread still answers from the old listing
            st.prune = [None, old]

    # ---- opening ------------------------------------------------------------
    def activate(self, app=None):
        """Enter: call ``on_activate(name, row, app)`` for the row under the cursor."""
        r = self.current()
        if r is not None and self.on_activate:
            self.on_activate(r[NAME], r, app or self._app)
        elif r is None:
            return False

    def parent(self, app=None):
        """Go up: ``on_parent(app)``, or activate the ".." row at index 0."""
        app = app or self._app
        if self.on_parent:
            self.on_parent(app)
        elif self._n() and self.on_activate:
            r = self._row(0)
            if r is not None and (r[FLAGS] or 0) & PARENT:
                self.on_activate(r[NAME], r, app)

    def root(self, app=None):
        """Go to the root: ``on_root(app)``."""
        if self.on_root:
            self.on_root(app or self._app)
        else:
            return False

    # ---- quick search -------------------------------------------------------
    @property
    def search_text(self):
        """The quick search text, or None when it is off."""
        return self._qs

    def quick_search(self, text, app=None):
        """Start or extend the quick search with ``text`` and move to the
        first match at or after the cursor."""
        if self._qs is None or self._expired():
            self._qs = ""
        self._qs += text
        self._qs_at = self.clock()
        self._search(self._qs, self.sel, True)

    def cancel_search(self, app=None):
        self._qs = None
        self._st.qs_wait = None

    def _expired(self):
        return self._qs_plain and self.clock() - self._qs_at > TYPEAHEAD_RESET

    def _search(self, text, start, forward):
        idx = self._find_prefix(text, start, forward)
        self._st.qs_wait = (text, start, forward) if idx is PENDING else None
        if idx is not PENDING and idx is not None:
            self._goto(idx)

    def _find_prefix(self, prefix, start, forward):
        src = self.source
        n = self._n()
        if not n:
            return None
        f = getattr(src, "find_prefix", None)
        if callable(f):
            return f(prefix, start % n, forward)
        q = prefix.lower()
        step = 1 if forward else -1
        for k in range(min(n, SCAN_LIMIT)):
            i = (start + k * step) % n
            r = src.row(i)
            if (r is not None and r[0] is not None and r[0] != ".."
                    and r[0].lower().startswith(q)):
                return i
        return None

    def _search_key(self, key):
        """A key while the quick search is on: True when it took it."""
        q = self._qs
        if self._expired():
            self._qs = None
            return False
        if key == "ESCAPE":
            self.cancel_search()
            return True
        if key == "BACKSPACE":
            q = q[:-1]
            self._qs_at = self.clock()
            if q:
                self._qs = q
                self._search(q, self.sel, True)
            else:
                self.cancel_search()
            return True
        if key in ("DOWN", "UP"):
            fwd = key == "DOWN"
            self._qs_at = self.clock()
            self._search(q, self.sel + (1 if fwd else -1), fwd)
            return True
        if len(key) == 1 and key.isprintable():
            self.quick_search(key)
            return True
        if len(key) == 5 and key.startswith("ALT_") and key[4].isprintable():
            self.quick_search(key[4])
            return True
        self.cancel_search()
        return False                    # ENTER and the rest go on as usual

    # ---- actions, keys ------------------------------------------------------
    def perform(self, action, *args, **kw):
        """Run an action by name (an entry of ``ACTIONS``). Returns what the
        method returned (None for most); raises KeyError for an unknown name."""
        if action not in self.ACTIONS:
            raise KeyError(action)
        self._catch_up()
        if self._st.lost == 2 and action in _ON_CURSOR:
            return None                 # the next frame shows what is there
        return getattr(self, action)(*args, **kw)

    def _run(self, act, app):
        if callable(act):
            r = act(self, app)
        elif isinstance(act, (tuple, list)):
            r = self.perform(act[0], *act[1:], app=app)
        else:
            r = self.perform(act, app=app)
        return r is not False

    def on_key(self, key, app):
        self._app = app
        self._disarm()                  # a key: the press is no drag any more
        if key == "ENTER" and self._eats_enter(app):
            return True
        self._catch_up()
        # a key of the numeric pad is its character while the search is on
        if self._qs is not None and self._search_key(keypad_fallback(key) or key):
            return True
        act = self.keymap.get(key)
        if act is not None:
            return self._run(act, app)
        if isinstance(key, str):
            if len(key) == 5 and key.startswith("ALT_") and key[4].isprintable():
                self._qs_plain = False
                self.quick_search(key[4], app)
                return True
            if self.typeahead and is_typeahead_key(key):
                self._qs_plain = True
                self.quick_search(key, app)
                return True
        return False

    def copy_text(self):
        """The selected names (or the name under the cursor), one per line."""
        names = self.selected_names() if (self._marks or self._all) else []
        if not names:
            r = self.current()
            names = [r[NAME]] if r else []
        return "\n".join(names)

    # ---- mouse --------------------------------------------------------------
    def _hit(self, lx, ly, top=None, n=None):
        """``("path", path)``, ``("tab", index)``, ``("head", field)``,
        ``("item", index)`` or None for a local cell of the last frame (of
        the next one before the first draw); ``top`` and ``n``: for a window
        that starts there and a list that long."""
        g = self._st.geo or self._geo()
        if g.bx and ly == 0:
            if self.on_path_click is not None:
                for x0, x1, path in self._st.crumbs:
                    if x0 <= lx < x1:
                        return "path", path
            return None
        if g.ty and ly == g.ty:
            for i, x0, wd, _text in self._st.tabs:
                if g.bx + x0 <= lx < g.bx + x0 + wd:
                    return "tab", i
            return None
        if g.header and ly == g.hy:
            for span in g.spans:
                for kind, x0, wd in span:
                    if g.bx + x0 <= lx < g.bx + x0 + wd:
                        return "head", kind
            return None
        r = ly - g.by
        if not 0 <= r < g.bh:
            return None
        for c, span in enumerate(g.spans):
            x0 = g.bx + span[0][1]
            x1 = g.bx + span[-1][1] + span[-1][2]
            if x0 <= lx < x1:
                i = (self.top if top is None else top) + c * g.bh + r
                if i < (self._n() if n is None else n):
                    return "item", i
                return None
        return None

    def _hit_drawn(self, lx, ly):
        """What the last frame showed at a cell, ``(kind, value, name)``:
        ``_hit``, with the index where the row drawn there is now and its
        name (None for one drawn as "…"). None when there is nothing, when
        that file is gone or when its place is not known yet."""
        self._catch_up()
        st = self._st
        d = st.drawn
        if d is None:
            hit = None if st.moved else self._hit(lx, ly)
            return hit and hit + (None,)
        hit = self._hit(lx, ly, d[1], d[1] + len(d[2]))
        if hit is None or hit[0] != "item":
            return hit and hit + (None,)
        i = hit[1]
        row = d[2][i - d[1]]
        name = None if row is None else row[NAME]
        if st.moved:
            i = None if name is None else self._index_of(name, self._n())
            if i is None or i is PENDING:
                if i is PENDING:
                    self.set_cursor_name(name)
                st.lost = 2             # the Enter of a double click opens nothing
                return None
        return "item", i, name

    def _press_chrome(self, app, kind, val):
        """A left press on a path segment or a tab."""
        if kind == "path":
            self.on_path_click(val)
        elif val != self.tab:
            self.tab = val
            if self.on_tab is not None:
                self.on_tab(val, app)

    def _eats_enter(self, app):
        """Is an Enter now the one the app adds to a double click that did
        not land on a row?"""
        return (self._chrome_at is not None and self.clock() - self._chrome_at
                <= getattr(app, "DOUBLE_CLICK_SECS", 0.4))

    def _drag_arms(self, name):
        """May a left press on the row drawn as ``name`` become a drag? It
        is selected, or it is the row the last frame has under the cursor."""
        if self.drag_payload is None or name is None or name == "..":
            return False
        if self.is_selected(name):
            return True
        cur = self._st.cur
        return cur is not None and cur[1] is not None and cur[1][NAME] == name

    def _disarm(self):
        """The press that might have become a drag is an ordinary one."""
        if self._press is not None:
            self._press = None

    def _stamp_now(self):
        src = self.source
        return getattr(src, "epoch", None), getattr(src, "gen", None)

    def _press_holds(self, press):
        """Is the row of the armed ``press`` still the one the list shows
        at that cell and acts on? Not after another source or a listing
        that changed since, not when the last frame has another name
        there, not while ``current()`` is None or another row."""
        src = self.source
        if src is None or src is not press[3] or self._stamp_now() != press[4]:
            return False
        cur = self.current()
        if cur is None or cur[NAME] != press[2]:
            return False
        st = self._st
        d = st.drawn
        if d is None or st.moved:
            return False
        hit = self._hit(press[0], press[1], d[1], d[1] + len(d[2]))
        if hit is None or hit[0] != "item":
            return False
        row = d[2][hit[1] - d[1]]
        return row is not None and row[NAME] == press[2]

    def _start_drag(self, app, name):
        """Start the drag of a press on ``name``; False when there is none
        (no callback, no app that drags, a selection that is not known yet,
        a callback that returned None)."""
        start = getattr(app, "start_drag", None)
        build = self.drag_payload
        if start is None or build is None:
            return False
        if self.is_selected(name):
            names = self.selection_snapshot()
            if names is PENDING or not names:
                return False
        else:
            names = [name]
        payload = build(list(names), app)
        if payload is None:
            return False
        label = payload.get("label") if isinstance(payload, dict) else None
        if label is None:
            label = (self.shown_name(names[0]) if len(names) == 1
                     else i18n.plural("files.items", len(names)))
        if not start(payload, label=str(label), source=self):
            return False
        # Kept with the drag itself: the names count only while that drag
        # is the one the app has under way.
        self._dragged = (getattr(app, "drag", None), frozenset(names))
        return True

    def _dragging(self):
        """The names this list is dragging now: those of ``_start_drag``
        while that drag is the one under way in the app, else none."""
        held = self._dragged
        if held is None or held[0] is None:
            return ()
        if getattr(self._app, "drag", None) is not held[0]:
            return ()
        return held[1]

    def drag_ended(self, app, dropped):
        """The drag this list was the source of is over (``App`` calls it
        once per drag, for a drop and for every other end)."""
        if self._dragged is not None:
            self._dragged = None
        self._disarm()

    def on_click(self, app, lx, ly, btn=0):
        self._app = app
        self._rdrag = None
        if self._press is not None:
            self._press = None
        hit = self._hit_drawn(lx, ly)
        kind, val, name = hit or (None, None, None)
        chrome = kind in ("path", "tab")
        if not btn and (chrome or not (self._chrome_held and self._eats_enter(app))):
            # what a segment or a tab does may put a row under the second press
            self._chrome_at = None if kind == "item" else self.clock()
            self._chrome_held = chrome
        if chrome:
            if not btn:
                self._press_chrome(app, kind, val)
        elif kind == "head":
            key = self._sort_of(val)
            if self.on_header is not None and self.on_header(val, btn, app):
                pass
            elif key:
                self.sort(key, app=app)
        elif kind == "item":
            arms = not btn and self._drag_arms(name)    # before the cursor moves
            self._goto(val, app, name)
            if arms:
                self._press = (lx, ly, name, self.source, self._stamp_now())
            if btn == 2 and self.right_click == "select":
                r = self.current()
                if r is not None and not (r[FLAGS] or 0) & PARENT:
                    on = not self.is_selected(r[NAME])
                    self._mark(r[NAME], on, r[SIZE])
                    self._rdrag, self._rlast = on, r[NAME]
                    self._fire_marks(app)

    def on_drag(self, app, lx, ly):
        press = self._press
        if press is not None:
            if max(abs(lx - press[0]), abs(ly - press[1])) < self.drag_distance:
                return                  # not far enough for a drag: the cursor stays
            self._press = None
            # The rows may be others than at the press: then this is no
            # drag, and the pointer moves the cursor.
            if self._press_holds(press) and self._start_drag(app, press[2]):
                return                  # the app has the pointer until the end
        hit = self._hit_drawn(lx, ly)
        if hit is None or hit[0] != "item":
            return
        _kind, i, name = hit
        if self._rdrag is not None:
            if name is not None and name == self._rlast:
                return
            self._rlast = name
            self._goto(i, app, name)
            r = self.current()
            if r is not None and not (r[FLAGS] or 0) & PARENT:
                self._mark(r[NAME], self._rdrag, r[SIZE])
                self._fire_marks(app)
            return
        self._goto(i, app, name)

    def on_release(self, app, lx, ly):
        self._rdrag = None
        self._disarm()
        if not self._chrome_held:
            self._chrome_at = None
        super().on_release(app, lx, ly)

    # ---- a drag over the list (App.start_drag) --------------------------------
    def _drop_at(self, lx, ly):
        """Where a drop on the local cell goes: ``("row", name)`` for a row
        the last frame shows there that takes drops (``drop_flags``) and is
        not being dragged out of this list, else ``("panel", None)``; None
        when no frame shows this source (after ``set_source``, before the
        first draw): nothing there was seen. Reads the last frame and
        changes nothing."""
        st = self._st
        d = st.drawn
        if d is None:
            return None
        hit = self._hit(lx, ly, d[1], d[1] + len(d[2]))
        if hit is not None and hit[0] == "item":
            row = d[2][hit[1] - d[1]]
            if (row is not None and (row[FLAGS] or 0) & self.drop_flags
                    and row[NAME] not in self._dragging()):
                return "row", row[NAME]
        return "panel", None

    def drop_accepts(self, payload, lx, ly, mods):
        """A drag between widgets is over the list: where a drop would go,
        as ``("row", name)`` or ``("panel", None)`` (and the list shows it),
        or None while ``on_dropped`` is not set and while no frame shows
        the source."""
        where = None if self.on_dropped is None else self._drop_at(lx, ly)
        if where != self._drop:
            self._drop = where
        return where

    def drop_leave(self, app=None):
        """The drag left the list, or ended: the target is not shown."""
        if self._drop is not None:
            self._drop = None

    def on_drop(self, payload, lx, ly, mods, app):
        """The drag was released over the list: ``on_dropped(payload, name,
        x, y, mods, app)`` for what ``drop_accepts`` answered last (the app
        asks it at the release), never for a place worked out anew. See the
        module text."""
        hook = self.on_dropped
        where = self._drop
        if hook is None or where is None:
            return
        at = getattr(app, "mouse_at", None) or (self.x + lx, self.y + ly)
        hook(payload, where[1], at[0], at[1], mods, app)

    def on_wheel(self, d, app):
        self._app = app
        self._disarm()
        self._catch_up()
        if self._n():
            self._goto(self.sel + d * self.wheel_lines, app)
        return True

    def context_menu(self, app, lx, ly):
        if self.right_click != "menu" or not self.context_items:
            return None
        hit = self._hit_drawn(lx, ly)
        if hit is not None and hit[0] == "item":
            self._goto(hit[1], app, hit[2])
        items = self.context_items
        return items(self, app) if callable(items) else items

    # ---- text ---------------------------------------------------------------
    def summary_text(self):
        """``(text, selected)``: the line in the bottom border: what is
        selected, else the totals of the listing."""
        count = self.selected_count()
        if count and self.size_mode is not None:
            size, left = self.selected_size()
            if size is None or left and not size:
                return i18n.t("files.selected", n=count), True
            said = i18n.fmt_size_both(size, self.size_mode)
            return i18n.t("files.selected.size", n=count,
                          size=i18n.t("files.over", size=said) if left else said), True
        if count:
            size = self.selected_bytes()
            if size is None:
                return i18n.t("files.selected", n=count), True
            return i18n.t("files.selected.size", n=count, size=i18n.fmt_bytes(size)), True
        src = self.source
        if src is not None and getattr(src, "loading", False):
            return i18n.t("files.loading", n=self._n()), False
        tot = None
        f = getattr(src, "totals", None)
        if callable(f):
            tot = f()
        if not tot:
            return i18n.plural("files.items", self._n()), False
        files, dirs, size = tot
        if size is None:
            size = "?"
        elif self.size_mode is None:
            size = i18n.fmt_bytes(size)
        else:
            size = i18n.fmt_size(size, self.size_mode, unit=True)
        text = i18n.plural("files.total", files or 0, size=size)
        if dirs:
            text += ", " + i18n.plural("files.folders", dirs)
        return text, False

    def _error_text(self):
        """Why the last read of the source failed, or None."""
        e = getattr(self.source, "error", None)
        if isinstance(e, Exception):
            e = getattr(e, "strerror", None) or str(e) or type(e).__name__
        return safe_name(e) if e and isinstance(e, str) else None

    def size_status(self, row):
        """What the status row says of the size of ``row``; "" for nothing."""
        name, size, _mtime, _mode, flags = row
        flags = flags or 0
        left = 0
        if flags & PARENT:
            return i18n.t("files.up")
        if size is None and name in self.folder_sizes:
            size, left = self.folder_sizes[name]
            if size is None:
                return "\u2026"
        if size is None:
            return i18n.t("files.dir") if flags & DIR else ""
        said = _fmt_size(size, 12) if self.size_mode is None else \
            i18n.fmt_size_both(size, self.size_mode)
        return i18n.t("files.over", size=said) if left else said

    def status_text(self, row, width):
        """``(left, right)`` of the status row for ``row``: the name, and
        size, date and time as far as they are known. With a ``size_mode`` the
        time and then the date go where the name would have less than
        ``_MIN_NAME`` columns."""
        mtime = row[MTIME]
        said = self.size_status(row)
        parts = [said] if said else []
        if mtime is not None:
            parts.append(_fmt_when(i18n.t("fmt.date"), mtime))
            parts.append(_fmt_when(i18n.t("fmt.time"), mtime))
        while self.size_mode is not None and len(parts) > 1 \
                and display_width(" ".join(parts)) > width - 2 - _MIN_NAME:
            parts.pop()
        return self.shown_name(row[NAME]), " ".join(parts)

    # ---- drawing ------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        edge = 1 if self.border else 0
        if w < 1 + 3 * edge or h < 1 + 2 * edge:
            self._unseen()
            return
        self._app = app
        R = self.roles
        bg = R["bg"]
        ffg = R["frame_focus"] if focused else R["frame"]
        if self._drop is not None and self._drop[0] == "panel":
            ffg = R.get("drop", ROLES["drop"])      # a drag would drop on the list
        if edge:
            scr.box(x, y, w, h, ffg, bg, "double")
        else:
            scr.fill(x, y, w, h, " ", R["status"], bg)
        n, g = self._sync()
        self._ask(n, g)
        src = self.source
        st = self._st
        st.crumbs = ()
        if edge and self.title and w > 6:
            self._draw_title(scr, *(R["title_focus"] if focused else (R["title"], bg)))
        bx0, by0 = x + g.bx, y + g.by
        st.tabs = self._tab_cells(g.bw) if g.ty else ()
        if g.ty:
            self._draw_tabs(scr, bx0, y + g.ty)
        # header and the rules between the columns
        if g.header:
            hfg = R["header"]
            for span in g.spans:
                for kind, x0, wd in span:
                    label = self._label(kind)
                    key = self._sort_of(kind)
                    if kind == "name" and self.sort_key == "ext":
                        key = "ext"
                    if key and key == self.sort_key and self.sort_key != "unsorted":
                        label = label + ("▼" if self.sort_desc else "▲")
                    scr.text_center(bx0 + x0, y + g.hy, wd, label, hfg, bg, BOLD,
                                    clip=wd, ellipsis=True)
        if g.seps and g.bh + g.header > 0:
            for sx in g.seps:
                scr.vline(bx0 + sx, y + g.hy if g.header else by0, g.header + g.bh,
                          "│", R["sep"], bg)
        # rows
        missing = False
        cur = None
        sel = self.sel
        marks, allm = self._marks, self._all
        resolve = self._resolve
        rows = ()
        if src is not None and n:
            rows = self._read_window(self.top, min(n, self.top + g.bh * g.ncols))
            for c in range(g.ncols):
                base = self.top + c * g.bh
                if base >= n:
                    break
                fields = g.spans[c]
                for r in range(min(g.bh, n - base)):
                    i = base + r
                    row = rows[i - self.top]
                    if row is None:
                        missing = True
                    if i == sel:
                        cur = row
                    self._draw_row(scr, bx0, by0 + r, i, fields, row, i == sel,
                                   focused, marks, allm)
        st.missing = missing
        st.cur = (sel, cur)
        st.drawn, st.geo = (self._stamp(), self.top, rows), g
        st.peek = None
        st.moved = st.check = False
        st.aim = None if cur is None else cur[NAME]
        st.lost = 1 if cur is None and n else 0
        if cur is not None and not resolve:
            self.cursor_name = cur[NAME]
        # status row and the bottom border
        if g.status:
            sy = y + g.sy
            scr.text(x, sy, "╟" + "─" * (w - 2) + "╢", ffg, bg)
            if cur is not None:
                left, right = self.status_text(cur, w - 2)
                sfg = R["status"]
                rw = display_width(right)
                if right:
                    scr.text(x + w - 1 - rw - 1, sy + 1, right, sfg, bg)
                scr.text(x + 1, sy + 1, left, sfg, bg,
                         clip=max(0, w - 2 - (rw + 2 if right else 0)), ellipsis=True)
        if not edge:
            text = ""
        elif self._qs is not None and not self._expired():
            text, role, at = i18n.t("files.search", text=safe_name(self._qs)), R["search"], BOLD
        else:
            text, sel_on = self.summary_text()
            role, at = (R["marked"], BOLD) if sel_on else (R["status"], 0)
            err = self._error_text()
            if err:
                text, role = (text + "  " + err) if sel_on else err, R["error"]
        if text and w > 6:
            scr.text(x + 2, y + h - 1, " " + text + " ", role, bg, at, clip=w - 4,
                     ellipsis=True)
        if cur is None:
            if st.told is _UNTOLD and n:
                st.told = None          # told when the row has a name
        elif cur[NAME] != st.told:
            first, st.told = st.told is _UNTOLD, cur[NAME]
            if not first:
                self._fire_select(app)

    def _draw_title(self, scr, fg, bg):
        """The title in the top border; with ``on_path_click`` its segments
        are noted for the mouse and the separators drawn lighter."""
        x, w = self.x, self.w
        title = str(self.title)
        segs = None
        if self.on_path_click is not None:
            segs = (self.path_segments or split_path)(title)
            title = "".join(t for t, _path in segs)
        show = safe_name if self.display_name is None else str
        text = " " + _tail_fit(show(title), w - 6) + " "
        x0 = max(2, (w - display_width(text)) // 2)
        scr.text(x + x0, self.y, text, fg, bg, BOLD, clip=w - 4)
        if segs is None:
            return
        crumbs = []
        end = x0 + display_width(text) - 1      # a cut title is whole at its end
        for t, path in reversed(segs):
            if end <= x0 + 1:
                break
            t = show(t)
            name = t.rstrip("/\\")
            at = end - display_width(t)
            crumbs.append((max(x0 + 1, at), end, path))
            if name and at + display_width(name) > x0 + 1:
                scr.text(x + at + display_width(name), self.y, t[len(name):], fg, bg)
            end = at
        self._st.crumbs = tuple(reversed(crumbs))

    def _tab_cells(self, width):
        """``(index, x offset, width, text)`` of the tabs that fit, the active
        one among them; "‹" and "›" stand for the next hidden tab there."""
        texts = [" %s " % safe_name(str(t)) for t in self.tabs]
        sizes = [display_width(t) for t in texts]
        n = len(texts)
        act = max(0, min(self.tab, n - 1))
        first, x0, end = 0, 0, width
        if sum(sizes) + n - 1 > width:
            x0, end = 1, width - 1
            sizes = [max(1, min(s, end - x0)) for s in sizes]
            while first < act and sum(sizes[first:act + 1]) + act - first > end - x0:
                first += 1
        out = [(first - 1, 0, 1, "‹")] if first else []
        for i in range(first, n):
            if x0 + sizes[i] > end:
                out.append((i, width - 1, 1, "›"))
                break
            out.append((i, x0, sizes[i], texts[i]))
            x0 += sizes[i] + 1
        return tuple(out)

    def _draw_tabs(self, scr, x, y):
        R = self.roles
        act = max(0, min(self.tab, len(self.tabs) - 1))
        for i, x0, wd, text in self._st.tabs:
            fg, bg, at = R["tab"], R["bg"], 0
            if i == act:
                (fg, bg), at = R["tab_on"], BOLD
            scr.text(x + x0, y, text, fg, bg, at, clip=wd, ellipsis=True)
            if wd > 1 and x0 + wd < self.w - 2:
                scr.text(x + x0 + wd, y, "│", R["sep"], R["bg"])

    def _size_text(self, size, width):
        """A size for a column of ``width``."""
        if self.size_mode is not None:
            return i18n.fmt_size(size, self.size_mode, width)
        return (_short_size if self.short_sizes else _fmt_size)(size, width)

    def _draw_cell(self, scr, x, y, wd, kind, i, fg, muted, bg, at):
        """One cell of an extra column."""
        what = self._columns()[kind][3]
        v = self.source.cell(i, kind)
        if v is None:
            scr.text_right(x, y, wd, "…", muted, bg, 0, clip=wd)
        elif what not in ("time", "size", "number") or v == "":
            scr.text(x, y, safe_name(str(v)), fg, bg, at, clip=wd, ellipsis=True)
        else:
            if what == "time":
                s = _fmt_when(i18n.t("fmt.date") + " " + i18n.t("fmt.time"), v)
            elif what == "size":
                s = self._size_text(v, wd)
            else:
                s = "%d" % v
            scr.text_right(x, y, wd, s, fg, bg, at, clip=wd)

    def _draw_row(self, scr, bx0, ry, i, fields, row, cursor, focused, marks, allm):
        R = self.roles
        bg = R["bg"]
        first = fields[0]
        sx0 = bx0 + first[1]
        spanw = fields[-1][1] + fields[-1][2] - first[1]
        if row is None:
            fg = R["muted"]
            if cursor:
                fg, bg = R["cursor"] if focused else R["cursor_idle"]
                scr.fill(sx0, ry, spanw, 1, " ", fg, bg)
            scr.text(sx0, ry, "…", fg, bg)
            return
        name, size, mtime, mode, flags = row
        flags = flags or 0
        isdir = flags & (DIR | PARENT)
        marked = not flags & PARENT and ((name in marks) != allm)
        role, at = self.groups.get(self.classify(name, mode, flags), self.groups["normal"])
        if isdir:
            at |= BOLD
        if marked:
            role = R["marked"]
            at |= BOLD
        drop = self._drop
        target = drop is not None and drop[0] == "row" and drop[1] == name
        if target:
            # a drag would drop on this row: that shows before the cursor does
            fg, bg = R.get("drop_row", ROLES["drop_row"])
            scr.fill(sx0, ry, spanw, 1, " ", fg, bg)
        elif cursor:
            fg, bg = R["cursor"] if focused else R["cursor_idle"]
            if marked:
                at |= UNDERLINE
            scr.fill(sx0, ry, spanw, 1, " ", fg, bg)
        else:
            fg = role
        muted = fg if (cursor or target) else R["muted"]
        for kind, x0, wd in fields:
            fx = bx0 + x0
            if kind == "name":
                s = self.shown_name(name)
                if self.dir_slash and flags & DIR and not flags & PARENT:
                    s = scr.fit(s, wd - 1) + "/"
                scr.text(fx, ry, s, fg, bg, at, clip=wd, ellipsis=True)
                continue
            if kind not in _FIELDS:
                if not flags & PARENT:
                    self._draw_cell(scr, fx, ry, wd, kind, i, fg, muted, bg, at)
                continue
            cfg = fg
            if kind == "size":
                if flags & PARENT:
                    s = i18n.t("files.up")
                elif size is not None:
                    s = self._size_text(size, wd)
                elif name in self.folder_sizes:
                    size, left = self.folder_sizes[name]
                    if size is None:
                        s, cfg = "…", muted
                    elif left:
                        s = ">" + self._size_text(size, wd - 1)
                    else:
                        s = self._size_text(size, wd)
                elif isdir:
                    s = i18n.t("files.dir")
                else:
                    s, cfg = "…", muted
            elif kind == "mode":
                if mode is None:
                    s, cfg = "…", muted
                else:
                    s = _fmt_mode(mode, isdir)
            else:
                if mtime is None:
                    s, cfg = "…", muted
                else:
                    s = _fmt_when(i18n.t("fmt.date" if kind == "date" else "fmt.time"), mtime)
            scr.text_right(fx, ry, wd, s, cfg, bg, at if cfg is fg else 0, clip=wd)


# ---------------------------------------------------------------------------
# FilePanels
# ---------------------------------------------------------------------------
class FilePanels(Widget):
    """Two ``FileList`` panels side by side with an info line under them.

    ``left`` / ``right``
        a ``FileList``, a row source (a list is made around it with the
        keyword arguments in ``list_kw``) or any other widget (a tree, a
        viewer). ``set_panel(side, item)`` replaces one later. Another widget
        gets the keys while it is the active panel, except those of
        ``keymap``. The active panel is always one that is shown and
        ``focusable`` while there is such a one; while there is none no
        panel gets keys and they go unhandled.
    ``info``
        the info line: one row under the panels with the name, size,
        modification time and attributes of the row under the active
        panel's cursor (``info_text()``; replace it with ``info_fn(panels)``).
        While the active panel is not a list it describes the other one.
    ``ratio``
        the share of the width the left panel gets (0.5). ``set_ratio``
        changes it and lays the panels out; each keeps ``min_panel`` columns
        (a widget too narrow for that is halved).
    ``divider``
        True: the two borders where the panels meet can be dragged. Off by
        default. The actions ``divider_left`` and ``divider_right`` move
        them by ``divider_step`` columns in any case; no key is bound to
        them.

    Each panel draws its own mini status (the item under its cursor) and
    its totals (the bottom border). Tab switches the active panel, Ctrl+U
    swaps the two panels (the active *side* stays), Ctrl+F1 / Ctrl+F2 hide
    the left / right one and Ctrl+O hides both: nothing is drawn and every
    key but the one that shows them again goes unhandled, so the app can
    pass it to a shell. ``FILEPANELS_KEYS`` is the table; a key not in it
    goes to the active panel (``FILELIST_KEYS``). ``perform(name)`` runs an
    action of either level by name.

    ``capture(app, key)`` can be installed as ``App.key_capture`` to give
    the panels the keys the app takes first (Tab, Alt+letters) while they
    have focus. In a ``raw`` window of a ``Desk`` the desk has the focus and
    ``Desk.capture`` is the one to install: it asks this one, which counts
    the panels as focused while they are (in) the child of the desk's top
    window.

    A drag between widgets reaches the list under the pointer
    (``child_at``); see "Drag and drop" in the module text.

    ``on_switch(index, app)`` is called when the active panel changes; the
    ``on_activate`` / ``on_select`` / ``on_marks`` callbacks of the lists
    are the app's to set on ``left`` and ``right``.
    """

    kind = "filepanels"
    stretch = "both"
    min_wh = (24, 8)
    hint = "hint.filepanels"
    ACTIONS = ("switch_panel", "swap_panels", "toggle_panels", "toggle_left",
               "toggle_right", "focus_left", "focus_right", "divider_left",
               "divider_right")
    #: Columns a panel keeps when the divider moves.
    min_panel = 10
    #: Columns ``divider_left`` / ``divider_right`` move the divider.
    divider_step = 2

    def __init__(self, x, y, w, h, left=None, right=None, info=True, keymap=None,
                 on_switch=None, name=None, tooltip=None, hidden=False, ratio=0.5,
                 divider=False, **list_kw):
        super().__init__(x, y, w, h, focusable=True, name=name, tooltip=tooltip,
                         frame="none", hidden=hidden)
        self._lists = [self._make(left, list_kw), self._make(right, list_kw)]
        self.info = info
        #: ``callable(panels) -> str`` replacing ``info_text``
        self.info_fn = None
        self.keymap = dict(FILEPANELS_KEYS if keymap is None else keymap)
        self.on_switch = on_switch
        self.active_index = 0
        self.visible = True             # False: Ctrl+O, nothing is drawn
        self.left_on = True
        self.right_on = True
        self.ratio = max(0.0, min(1.0, float(ratio)))
        self.divider = divider
        self._grab = None
        self._resizing = None           # pointer column - divider column, while dragged
        self._no_enter = False          # drop the Enter of a double click on the divider
        self._app = None
        #: where the last frame has the panels: "at" -> (panel, x, y, w, h)s,
        #: relative to this widget (a dict: a frame is no widget write)
        self._frame = {}
        self._place()
        if not self._takes_keys(0) and self._takes_keys(1):
            self.active_index = 1

    @staticmethod
    def _make(item, kw):
        if isinstance(item, Widget):
            return item
        return FileList(0, 0, 10, 5, source=item, **kw)

    # ---- the panels ---------------------------------------------------------
    @property
    def left(self):
        return self._lists[0]

    @property
    def right(self):
        return self._lists[1]

    @property
    def active(self):
        """The panel that has the keys (a ``FileList``, or the widget in its
        place)."""
        return self._lists[self.active_index]

    @property
    def other(self):
        return self._lists[1 - self.active_index]

    def _info_h(self):
        return 1 if self.info and self.h >= 6 else 0

    def _cut(self, ratio):
        """Width of the left panel for ``ratio``, before the minimums."""
        return int(self.w * ratio + 1e-9)       # 0.5 gives the odd column to the right

    def _left_w(self):
        if self.w < 2 * self.min_panel:         # too narrow for both minimums
            return self.w // 2
        return max(self.min_panel, min(self._cut(self.ratio), self.w - self.min_panel))

    def _place(self):
        """Give each panel its rectangle (``ratio`` of the width, the info
        line under them)."""
        ph = self.h - self._info_h()
        lw = self._left_w()
        for lst, (x, w) in zip(self._lists, ((self.x, lw), (self.x + lw, self.w - lw))):
            if isinstance(lst, FileList):
                lst.x, lst.y, lst.w, lst.h = x, self.y, w, ph
            elif (lst.x, lst.y, lst.w, lst.h) != (x, self.y, w, ph):
                place(lst, x, self.y, w, ph)

    def set_ratio(self, ratio):
        """Give the left panel this share of the width (clamped to 0..1) and
        lay the panels out. Where ``min_panel`` stops the divider the ratio of
        that place is stored, so a drag past it banks nothing. Returns the
        stored ratio."""
        self.ratio = max(0.0, min(1.0, float(ratio)))
        if self.w >= 2 * self.min_panel:
            lw = self._left_w()
            if lw != self._cut(self.ratio):
                self.ratio = lw / float(self.w)
        self._place()
        return self.ratio

    @staticmethod
    def _side(side):
        """0 or 1 for a side given as 0, 1, "left" or "right"."""
        i = {"left": 0, "right": 1}.get(side, side)
        if i not in (0, 1):
            raise ValueError("unknown side %r" % (side,))
        return int(i)

    def set_panel(self, side, item, **list_kw):
        """Put ``item`` (a ``FileList``, a row source or any widget) in the
        place of the panel on ``side`` ("left", "right", 0, 1); returns the
        one that was there, with its state (nothing is closed)."""
        i = self._side(side)
        old, self._lists[i] = self._lists[i], self._make(item, list_kw)
        if self._grab is old:
            self._grab = None
        self._place()
        self._settle()
        return old

    def _on_divider(self, lx, ly):
        """Is this local cell on the borders where the panels meet? The edge
        of a panel that is not a list is its own (a scrollbar)."""
        at = self._rects()
        if not (self.divider and self._shown(0) and self._shown(1) and len(at) == 2
                and 0 <= ly < at[0][4]):
            return False
        lw = at[0][3]
        cols = [lw - 1 + i for i, r in enumerate(at) if isinstance(r[0], FileList)]
        return lx in (cols or [lw])

    def _shown(self, index):
        return self.visible and (self.left_on if index == 0 else self.right_on)

    def _takes_keys(self, index):
        return self._shown(index) and bool(getattr(self._lists[index], "focusable", True))

    def _active_list(self):
        """The list that gets the keys, or None. When the last frame did not
        show it (it was hidden, or put here since) nothing acts on its rows
        before the next one."""
        lst = self.active
        if not isinstance(lst, FileList) or not self._takes_keys(self.active_index):
            return None
        at = self._frame.get("at")
        if at is not None and not any(r[0] is lst for r in at):
            lst._unseen()
        return lst

    def _settle(self, app=None):
        """Give the keys to the other side when the active one is hidden or
        takes none, and that one does."""
        i = self.active_index
        if not self._takes_keys(i) and self._takes_keys(1 - i):
            self._activate_index(1 - i, app)

    # ---- actions ------------------------------------------------------------
    def _activate_index(self, index, app=None):
        if index != self.active_index:
            self.active_index = index
            if self.on_switch:
                self.on_switch(index, app or self._app)

    def switch_panel(self, app=None):
        """Tab: the other panel gets the keys (a hidden one is skipped)."""
        idx = 1 - self.active_index
        if not self._takes_keys(idx):
            return False
        self._activate_index(idx, app)

    def focus_left(self, app=None):
        if not self._takes_keys(0):
            return False
        self._activate_index(0, app)

    def focus_right(self, app=None):
        if not self._takes_keys(1):
            return False
        self._activate_index(1, app)

    def swap_panels(self, app=None):
        """Ctrl+U: the left panel goes right and the right one left; the
        divider stays where it was, and so does the active side unless a
        hidden panel comes there."""
        self._lists.reverse()
        self.left_on, self.right_on = self.right_on, self.left_on
        self._place()
        self._settle(app)

    def swap(self, app=None):
        """``swap_panels``."""
        return self.swap_panels(app)

    def toggle_panels(self, app=None):
        """Ctrl+O: hide both panels, or show them again."""
        self.visible = not self.visible
        self._settle(app)

    def toggle_left(self, app=None):
        self.left_on = not self.left_on
        self._settle(app)

    def toggle_right(self, app=None):
        self.right_on = not self.right_on
        self._settle(app)

    def hide(self, side, on=True, app=None):
        """Hide the panel on ``side`` ("left", "right", 0, 1), or show it
        again with ``on=False``. When it had the keys the other one gets them,
        if that is shown and takes any."""
        i = self._side(side)
        if (self.left_on if i == 0 else self.right_on) == bool(on):
            (self.toggle_left if i == 0 else self.toggle_right)(app)

    def _move_divider(self, d):
        if (not (self._shown(0) and self._shown(1)) or self.w <= 0
                or self.w < 2 * self.min_panel):
            return False
        self.set_ratio((self._left_w() + d) / float(self.w))

    def divider_left(self, app=None):
        """Move the divider ``divider_step`` columns to the left."""
        return self._move_divider(-self.divider_step)

    def divider_right(self, app=None):
        """Move the divider ``divider_step`` columns to the right."""
        return self._move_divider(self.divider_step)

    def perform(self, action, *args, **kw):
        """Run an action of the panels, or of the active list, by name. False
        for a list's action while the active panel is another widget or no
        panel takes keys."""
        if action in self.ACTIONS:
            return getattr(self, action)(*args, **kw)
        if action in FileList.ACTIONS:
            lst = self._active_list()
            return False if lst is None else lst.perform(action, *args, **kw)
        raise KeyError(action)

    @classmethod
    def action_names(cls):
        """Every action name ``perform`` knows (panels first, then lists)."""
        return cls.ACTIONS + FileList.ACTIONS

    def _run(self, act, app):
        if callable(act):
            r = act(self, app)
        elif isinstance(act, (tuple, list)):
            r = self.perform(act[0], *act[1:], app=app)
        else:
            r = self.perform(act, app=app)
        return r is not False

    # ---- keys ---------------------------------------------------------------
    def claims(self, key):
        """Would ``on_key`` take ``key``? (what ``capture`` asks)"""
        if key in self.keymap:
            act = self.keymap[key]
            return self.visible or act == "toggle_panels"
        lst = self._active_list()
        if lst is None:
            return False
        return (key in lst.keymap or lst._qs is not None
                or (isinstance(key, str) and len(key) == 5 and key.startswith("ALT_")
                    and key[4].isprintable()))

    def on_key(self, key, app):
        self._app = app
        if key == "ENTER" and self._no_enter:
            self._no_enter = False
            return True
        act = self.keymap.get(key)
        if act is not None and (self.visible or act == "toggle_panels"):
            return self._run(act, app)
        if not self._takes_keys(self.active_index):
            return False
        self._place()
        lst = self._active_list()
        if lst is not None:
            lst._app = app
        return self.active.on_key(key, app)

    def _has_keys(self, app):
        """Do the panels have the keyboard? They have the focus; or a desk
        has it (a widget with ``wins`` and ``active()``, as ``Desk``), its
        top window is ``raw`` and the panels are that window's child, or
        inside it."""
        f = app.focused()
        if f is self:
            return True
        active = getattr(f, "active", None)
        if getattr(f, "wins", None) is None or not callable(active):
            return False
        win = active()
        child = getattr(win, "child", None)
        if child is None or not getattr(win, "raw", False):
            return False
        return child is self or child in app.path_of(self)[1:]

    def capture(self, app, key):
        """``App.key_capture`` hook: while the panels have the keyboard
        (they have the focus, or they are in the top raw window of the desk
        that has it) the keys they claim never reach the app's own handling
        (Tab, Alt+letters)."""
        if isinstance(key, str) and self._has_keys(app) and self.claims(key):
            if self.on_key(key, app):
                return None
        return key

    def copy_text(self):
        if not self._takes_keys(self.active_index):
            return ""
        self._active_list()
        return self.active.copy_text()

    # ---- mouse --------------------------------------------------------------
    def _rects(self):
        """``(panel, x, y, w, h)`` relative to this widget, where the last
        frame has them (before the first one: where they are now)."""
        at = self._frame.get("at")
        if at is None:
            self._place()
            at = self._now()
        return at

    def _now(self):
        return tuple((p, p.x - self.x, p.y - self.y, p.w, p.h)
                     for i, p in enumerate(self._lists) if self._shown(i))

    def _list_at(self, lx, ly):
        """``(side, panel, x, y)`` of the panel drawn at a local cell, with the
        cell inside it; four times None when there is none, or when it is not
        shown any more."""
        for p, x, y, w, h in self._rects():
            if x <= lx < x + w and y <= ly < y + h:
                for i, q in enumerate(self._lists):
                    if q is p and self._shown(i):
                        return i, p, lx - x, ly - y
        return None, None, None, None

    def child_at(self, lx, ly):
        """The panel the last frame has at a local cell, or None (the info
        line, a hidden panel). A drag between widgets finds the list to drop
        on through this."""
        return self._list_at(lx, ly)[1]

    def _to_child(self, panel, lx, ly):
        return self._inside(panel, lx, ly)

    def _inside(self, panel, lx, ly):
        """A local cell as one of ``panel``."""
        for p, x, y, _w, _h in self._rects():
            if p is panel:
                return lx - x, ly - y
        return self.x + lx - panel.x, self.y + ly - panel.y

    def on_click(self, app, lx, ly, btn=0):
        self._app = app
        self._resizing = None
        self._no_enter = False
        if not btn and self._on_divider(lx, ly):
            self._grab = None
            self._no_enter = True
            self._resizing = lx - self._rects()[0][3]
            return
        i, lst, px, py = self._list_at(lx, ly)
        self._grab = lst
        keys = lst is not None and self._takes_keys(i)
        # the Enter of a double click belongs to what was clicked, not to the
        # active panel
        self._no_enter = not btn and not keys
        if lst is None:
            return
        if keys:
            self._activate_index(i, app)
        # the same question App asks before it hands over the button
        takes = getattr(app, "_click_takes_btn", None)
        if isinstance(lst, FileList) or (takes is not None and takes(lst)):
            lst.on_click(app, px, py, btn)
        else:
            lst.on_click(app, px, py)

    def on_drag(self, app, lx, ly):
        if self._resizing is not None:
            if self.w > 0:
                self.set_ratio((lx - self._resizing) / float(self.w))
            return
        g = self._grab
        if g is not None:
            g.on_drag(app, *self._inside(g, lx, ly))

    def on_release(self, app, lx, ly):
        self._resizing = None
        self._no_enter = False
        g, self._grab = self._grab, None
        if g is not None:
            g.on_release(app, *self._inside(g, lx, ly))
        super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        at = getattr(app, "mouse_at", None)
        lst = self.active if self._takes_keys(self.active_index) else None
        if at is not None:
            _i, under, _x, _y = self._list_at(at[0] - self.x, at[1] - self.y)
            if under is not None:
                lst = under
        return lst.on_wheel(d, app) if lst is not None else False

    def context_menu(self, app, lx, ly):
        i, lst, px, py = self._list_at(lx, ly)
        if lst is None:
            return None
        items = lst.context_menu(app, px, py)
        if items and self._takes_keys(i):
            self._activate_index(i, app)
        return items

    # ---- drawing ------------------------------------------------------------
    def _info_list(self):
        """The list the info line describes: the active panel, else the
        other; one that is not shown does not count."""
        for i in (self.active_index, 1 - self.active_index):
            if isinstance(self._lists[i], FileList) and self._shown(i):
                return self._lists[i]
        return None

    def info_text(self):
        """The info line: name, size, modification time, attributes of the
        row under the active cursor."""
        if self.info_fn is not None:
            return self.info_fn(self)
        lst = self._info_list()
        r = lst.cursor_row() if lst is not None else None
        if r is None:
            return ""
        name, size, mtime, mode, flags = r
        flags = flags or 0
        parts = [lst.shown_name(name)]
        if size is not None:
            parts.append(i18n.fmt_number(size))
        if mtime is not None:
            parts.append(_fmt_when(i18n.t("fmt.date") + " " + i18n.t("fmt.time.seconds"), mtime))
        if mode is not None:
            parts.append(_fmt_mode(mode, flags & (DIR | PARENT)))
        return "  ".join(parts)

    def draw(self, scr, t, app, focused):
        self._app = app
        self._place()
        if not self.visible or self.w <= 0 or self.h <= 0:
            self._frame["at"] = ()
            return
        self._settle(app)               # the app may have set the flags itself
        self._frame["at"] = self._now()
        for i, lst in enumerate(self._lists):
            if not self._shown(i):
                continue
            on = focused and i == self.active_index
            if isinstance(lst, FileList):
                lst.draw(scr, t, app, on)
            elif lst.w > 0 and lst.h > 0:
                with scr.clip(lst.x, lst.y, lst.w, lst.h):
                    paint(lst, scr, t, app, on)
        ih = self._info_h()
        if ih:
            y = self.y + self.h - 1
            scr.fill(self.x, y, self.w, 1, " ", "textDim", "winBg")
            text = self.info_text()
            if getattr(self._info_list(), "display_name", None) is None:
                text = safe_name(str(text))
            scr.text(self.x + 1, y, text, "textDim", "winBg",
                     clip=max(0, self.w - 2), ellipsis=True)
