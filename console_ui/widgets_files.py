"""
widgets_files.py -- file lists for a Far-style file manager (conmux plan, U8).

``FileList`` is a virtual list: it draws the rows of a *row source* and
keeps no list of rows and no object per row. ``FilePanels`` (U8.2, below)
puts two of them side by side. Neither reads a file system: the conmux
client feeds them from server-side listings, by row windows.

Row source (duck type)
----------------------
A directory of a million entries is a source that answers for the rows the
list asks about; the widget reads nothing else::

    count()          int: the number of rows (a plain ``int`` attribute or
                     ``__len__`` do too)
    row(i)           the row at index i, 0 <= i < count, as a tuple
                     ``(name, size, mtime, mode, flags)``, or None while the
                     row is "not loaded yet". ``size`` (bytes), ``mtime``
                     (seconds since the epoch) and ``mode`` (``st_mode``)
                     may each be None: names arrive before the stats, and a
                     row shows "…" in a column it has no value for. A
                     shorter tuple is padded with None. ``flags`` is an int
                     of the bits below (None = 0).

    optional (the widget looks for each by name):

    want(first, n)   the window the list shows now: rows first .. first+n-1
                     (plus ``prefetch`` rows each side). Called when the
                     window changes and, while rows of it are still missing,
                     when ``gen`` moves. A source that loads by windows
                     fetches them here and bumps ``gen`` when they arrive.
    gen              int, grows whenever a row or the count changes
    epoch            compared with ==; changes when index i means another
                     file than before (a re-sort, a refresh, a new
                     directory). The list then finds its cursor again by name.
    sort(key, descending, dirs_first)
                     put the rows in that order (key: "name", "ext",
                     "mtime", "size", "unsorted"). A list never sorts rows
                     itself; a source without ``sort`` keeps its order.
    refresh()        read the directory again
    index_of(name)   index of the row called ``name``: an int, None (no such
                     row) or ``PENDING`` (the source will know later and
                     bumps ``gen``). Used to keep the cursor and to prune the
                     selection after a re-sort or refresh. Without it the
                     list scans ``row(i)`` over the first ``SCAN_LIMIT`` rows.
    find_prefix(prefix, start, forward)
                     index of the first row at or after ``start`` (before it
                     when ``forward`` is false), wrapping, whose name starts
                     with ``prefix`` (compare case-insensitively): an int,
                     None or ``PENDING``. For quick search; without it the
                     list scans ``row(i)`` as above.
    names_matching(mask)
                     iterable of the names a Far mask ("*.txt,*.log|*~")
                     selects; without it the list scans.
    totals()         ``(files, dirs, bytes)`` of the whole listing, any item
                     None when unknown (the line at the foot of the panel)
    total_size       bytes of the whole listing, for the size of a selection
                     made with ``select_all`` (None = unknown)
    loading          true while the listing is still being read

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
the list never holds a name per row. Colour groups come from theme roles
(``FileList.groups`` maps a group name to ``(role, attributes)``).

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
from .screen import BOLD, UNDERLINE, display_width
from .widgets import TYPEAHEAD_RESET, Widget, is_typeahead_key

__all__ = ["FileList", "FilePanels", "FILELIST_KEYS", "FILEPANELS_KEYS", "VIEWS",
           "GROUPS", "ROLES", "PENDING", "file_group", "compile_mask",
           "NAME", "SIZE", "MTIME", "MODE", "FLAGS",
           "DIR", "LINK", "HIDDEN", "EXEC", "ARCHIVE", "BROKEN", "SPECIAL", "PARENT"]

#: Positions in a row tuple.
NAME, SIZE, MTIME, MODE, FLAGS = range(5)
#: Bits of a row's ``flags``.
DIR, LINK, HIDDEN, EXEC, ARCHIVE, BROKEN, SPECIAL, PARENT = (1 << k for k in range(8))

#: Rows ``index_of`` / ``find_prefix`` scan when the source has no method of its own.
SCAN_LIMIT = 100000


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
#: A field is one of "name", "size", "date", "time", "mode".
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
#: (placeholders), ``status``, ``search``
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
    "ENTER": "activate",
    "CTRL_PGUP": "parent", "CTRL_\\": "root", "\x1c": "root",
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
_MIN_NAME = 10          # narrowest name column a single-column view keeps
_SIZE_W = 10
_MODE_W = 10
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
    that exclude. ``*.*`` means every name. Case is ignored unless ``case``."""
    text = str(text)
    inc, _bar, exc = text.partition("|")

    def build(part):
        pats = [p.strip() for p in re.split(r"[,;]", part) if p.strip()]
        if not pats:
            return None
        pats = ["*" if p == "*.*" else p for p in pats]
        rx = "|".join("(?:%s)" % _glob(p) for p in pats)
        return re.compile(rx, 0 if case else re.IGNORECASE)

    yes, no = build(inc) or re.compile(_glob("*")), build(exc)

    def match(name):
        return yes.match(name) is not None and (no is None or no.match(name) is None)
    return match


def _glob(pat):
    """A shell pattern as regex source that must match the whole name."""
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


class _Geo(object):
    """Where things are, relative to the widget: the body block (``bx, by,
    bw, bh``), the number of list columns, and per list column the fields
    ``(kind, x offset in the body, width)``; ``seps`` are the x offsets of
    the vertical rules."""

    __slots__ = ("hy", "bx", "by", "bw", "bh", "ncols", "spans", "seps", "sy",
                 "per", "header", "status")


class _State(object):
    """What the last draw left behind (kept off the widget's attributes so a
    frame does not count as a widget write, see ``Widget.__setattr__``)."""

    __slots__ = ("epoch", "gen", "asked", "ask_gen", "missing", "parent0", "qs_wait",
                 "cur")

    def __init__(self):
        self.epoch = None
        self.gen = None
        self.asked = None
        self.ask_gen = None
        self.missing = False
        self.parent0 = None
        self.qs_wait = None
        self.cur = None             # (index, row) of the cursor row the last draw saw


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
        the cursor moved to another row.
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
    ``display_name``
        ``callable(name) -> str``: the text drawn for a name (status row and
        info line too); None draws the name as it is. An app whose names
        come from a file system sets one that escapes control characters
        and undecodable bytes (names are data). Selection, cursor and
        search keep using the names themselves.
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

    def __init__(self, x, y, w, h, source=None, title="", view="full", sort="name",
                 descending=False, dirs_first=True, on_activate=None, on_select=None,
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
        self.sort_key, self.sort_desc, self.dirs_first = sort, bool(descending), dirs_first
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
        #: drop selected names that no longer exist after ``refresh``
        self.prune_on_refresh = True
        #: ``callable(name) -> str`` shown instead of the name (None: the name)
        self.display_name = None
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
        self._app = None
        object.__setattr__(self, "_st", _State())

    # ---- the source ---------------------------------------------------------
    def set_source(self, source):
        """Show another source (another directory): cursor, window, selection
        and quick search start over."""
        self.source = source
        self.sel = self.top = 0
        self.cursor_name = None
        self._marks.clear()
        self._all = False
        self._qs = None
        self._resolve = False
        object.__setattr__(self, "_st", _State())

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
        r = self.source.row(i)
        if r is None or r[0] is None:
            return None
        if len(r) < 5:
            r = tuple(r) + (None,) * (5 - len(r))
        return r

    def current(self):
        """The row under the cursor, or None (empty, not loaded)."""
        n = self._n()
        if not 0 <= self.sel < n:
            return None
        return self._row(self.sel)

    def current_name(self):
        r = self.current()
        return r[0] if r else None

    def shown_name(self, name):
        """The text drawn for ``name`` (``display_name``, else the name)."""
        f = self.display_name
        return name if f is None else f(name)

    @property
    def resolving(self):
        """True while the cursor waits to be put on its name again (after a
        re-sort, a refresh or ``set_cursor_name``)."""
        return self._resolve

    def set_cursor_name(self, name):
        """Put the cursor on the row called ``name``: now when the source
        knows its index, else when it does (``index_of`` answering
        ``PENDING``). None leaves the cursor where it is."""
        if name is None:
            return
        self.cursor_name = name
        self._resolve = True
        self._st.gen = None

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
    def _field_w(self, kind):
        if kind == "size":
            return _SIZE_W
        if kind == "mode":
            return _MODE_W
        if kind == "date":
            return _pattern_width(i18n.t("fmt.date"))
        return _pattern_width(i18n.t("fmt.time"))

    def _geo(self):
        w, h = self.w, self.h
        g = _Geo()
        iw, ih = max(0, w - 2), max(0, h - 2)
        g.header = 1 if self.header and ih >= 4 else 0
        stat_rows = 2 if self.status and ih >= 5 else 0
        g.status = bool(stat_rows)
        g.bh = max(0, ih - g.header - stat_rows)
        g.bx, g.by, g.bw = 1, 1 + g.header, iw
        g.hy = 1
        g.sy = 1 + g.header + g.bh
        spec = self.views.get(self.view) or VIEWS["full"]
        ncols = max(1, spec["cols"])
        fields = list(spec["fields"])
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
            while len(fields) > 1:
                fixed = sum(self._field_w(k) for k in fields[1:]) + len(fields) - 1
                if iw - fixed >= _MIN_NAME:
                    break
                fields.pop()
            fixed = sum(self._field_w(k) for k in fields[1:]) + len(fields) - 1
            nw = max(1, iw - fixed)
            x0, span = 0, []
            for k, kind in enumerate(fields):
                wd = nw if k == 0 else self._field_w(kind)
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

    def _goto(self, i, app=None):
        n = self._n()
        i = max(0, min(i, n - 1))
        moved = i != self.sel
        self.sel = i
        self.cursor_name = None
        self._chase(n)
        if moved:
            self._fire_select(app)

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

    def _resolve_cursor(self, n, per):
        """After the order changed: put the cursor on the row of its name."""
        name = self.cursor_name
        idx = None
        if name is not None and n:
            idx = self._index_of(name, n)
            if idx is PENDING:
                self._chase(n, per)     # asked again when ``gen`` moves
                return
        self._resolve = False
        if idx is not None:
            self.sel = idx
            if not self.top <= idx < self.top + per:
                self.top = max(0, idx - per // 2)
        self._chase(n, per)

    def _sync(self):
        """Bring cursor and window in line with the source; ``(n, geo)``."""
        src = self.source
        st = self._st
        n = self._n()
        g = self._geo()
        if src is None:
            self.sel = self.top = 0
            return n, g
        ep = getattr(src, "epoch", None)
        gen = getattr(src, "gen", None)
        if ep != st.epoch:
            if st.epoch is not None:
                self._resolve = True
                st.gen = None           # try at once
            st.epoch = ep
        if self._resolve and (st.gen is None or gen != st.gen):
            self._resolve_cursor(n, g.per)
        else:
            self._chase(n, g.per)
        if st.qs_wait is not None and gen != st.gen:
            text, start, fwd = st.qs_wait
            st.qs_wait = None
            if self._qs is not None:
                self._search(text, start, fwd)
        st.gen = gen
        return n, g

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
            st.parent0 = bool(r is not None and len(r) > 4 and r[4] and r[4] & PARENT)
        return st.parent0

    def selected_count(self):
        """How many rows are selected."""
        if not self._all:
            return len(self._marks)
        n = self._n()
        return max(0, n - len(self._marks) - (1 if self._has_parent() else 0))

    def selected_bytes(self):
        """Bytes of the selected rows, or None when a size is not known."""
        sizes = list(self._marks.values())
        if None in sizes:
            return None
        if not self._all:
            return sum(sizes)
        total = getattr(self.source, "total_size", None)
        return None if total is None else max(0, total - sum(sizes))

    def selected_names(self):
        """Names of the selected rows. After ``select_all`` this walks the
        source (``names_matching("*")`` or every row)."""
        if not self._all:
            return list(self._marks)
        return [nm for nm, _s in self._scan("*") if nm not in self._marks and nm != ".."]

    def _scan(self, mask):
        """``(name, size)`` of the rows a mask matches."""
        src = self.source
        f = getattr(src, "names_matching", None)
        if callable(f):
            return [(nm, None) for nm in f(mask)]
        pred = compile_mask(mask)
        out = []
        for i in range(min(self._n(), SCAN_LIMIT * 10)):
            r = src.row(i)
            if r is not None and r[0] is not None and pred(r[0]):
                out.append((r[0], r[1] if len(r) > 1 else None))
        return out

    def select_all(self, app=None):
        """Select every row (kept as "all but these names")."""
        self._all = True
        self._marks.clear()
        self._fire_marks(app)

    def clear_selection(self, app=None):
        self._all = False
        self._marks.clear()
        self._fire_marks(app)

    def invert_selection(self, app=None):
        """Select what is not selected (O(1): the set of names is kept)."""
        self._all = not self._all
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
        lo, hi = max(0, min(a, b)), min(self._n() - 1, max(a, b))
        hi = min(hi, lo + self.range_limit - 1)
        for i in range(lo, hi + 1):
            r = self._row(i)
            if r is not None and not (r[FLAGS] or 0) & PARENT:
                self._mark(r[NAME], True, r[SIZE])
        self._fire_marks(app)

    def select_page_down(self, app=None):
        self._mark_range(self.sel, self.sel + self._per_page() - 1, app)
        self._goto(self.sel + self._per_page(), app)

    def select_page_up(self, app=None):
        self._mark_range(self.sel - self._per_page() + 1, self.sel, app)
        self._goto(self.sel - self._per_page(), app)

    def select_end(self, app=None):
        self._mark_range(self.sel, self._n() - 1, app)
        self._goto(self._n() - 1, app)

    def select_home(self, app=None):
        self._mark_range(0, self.sel, app)
        self._goto(0, app)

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
        ``index_of``; names it answers ``PENDING`` for are kept)."""
        if not callable(getattr(self.source, "index_of", None)):
            return
        for nm in list(self._marks):
            if self.source.index_of(nm) is None:
                del self._marks[nm]

    # ---- moving -------------------------------------------------------------
    def up(self, app=None):
        self._goto(self.sel - 1, app)

    def down(self, app=None):
        self._goto(self.sel + 1, app)

    def page_up(self, app=None):
        self._goto(self.sel - self._per_page(), app)

    def page_down(self, app=None):
        self._goto(self.sel + self._per_page(), app)

    def home(self, app=None):
        self._goto(0, app)

    def end(self, app=None):
        self._goto(self._n() - 1, app)

    def column_left(self, app=None):
        """One list column left (multi-column views only)."""
        g = self._geo()
        if g.ncols < 2:
            return False
        self._goto(self.sel - g.bh, app)

    def column_right(self, app=None):
        g = self._geo()
        if g.ncols < 2:
            return False
        self._goto(self.sel + g.bh, app)

    def move(self, delta, app=None):
        self._goto(self.sel + delta, app)

    # ---- sorting, views -----------------------------------------------------
    def set_sort(self, key, descending=False, dirs_first=None, app=None):
        """Put the source in this order (no toggling)."""
        self._remember_cursor()
        self.sort_key, self.sort_desc = key, bool(descending)
        if dirs_first is not None:
            self.dirs_first = dirs_first
        f = getattr(self.source, "sort", None)
        if callable(f):
            f(self.sort_key, self.sort_desc, self.dirs_first)
        self._resolve = True
        self._st.gen = None

    def sort(self, key=None, descending=None, dirs_first=None, app=None):
        """Sort by ``key`` (Ctrl+F3..F7). The same key again reverses the
        order (Far); ``descending`` says so outright."""
        key = self.sort_key if key is None else key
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
        self._remember_cursor()
        f = getattr(self.source, "refresh", None)
        if callable(f):
            f()
        self._resolve = True
        st = self._st
        st.asked = st.gen = st.parent0 = None
        if self.prune_on_refresh:
            self.prune_selection()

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
        if idx is PENDING:
            self._st.qs_wait = (text, start, forward)
        elif idx is not None:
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
            if r is not None and r[0] is not None and r[0].lower().startswith(q):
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
        if self._qs is not None and self._search_key(key):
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
            nm = self.current_name()
            names = [nm] if nm else []
        return "\n".join(names)

    # ---- mouse --------------------------------------------------------------
    def _hit(self, lx, ly):
        """``("head", field)``, ``("item", index)`` or None for a local cell."""
        g = self._geo()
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
                i = self.top + c * g.bh + r
                if i < self._n():
                    return "item", i
                return None
        return None

    def on_click(self, app, lx, ly, btn=0):
        self._app = app
        self._rdrag = None
        hit = self._hit(lx, ly)
        if hit is None:
            return
        kind, val = hit
        if kind == "head":
            key = _SORT_OF_FIELD.get(val)
            if key:
                self.sort(key, app=app)
            return
        if btn == 2 and self.right_click == "select":
            self._goto(val, app)
            r = self._row(val)
            if r is not None and not (r[FLAGS] or 0) & PARENT:
                on = not self.is_selected(r[NAME])
                self._mark(r[NAME], on, r[SIZE])
                self._rdrag, self._rlast = on, val
                self._fire_marks(app)
            return
        self._goto(val, app)

    def on_drag(self, app, lx, ly):
        hit = self._hit(lx, ly)
        if hit is None or hit[0] != "item":
            return
        i = hit[1]
        if self._rdrag is not None:
            if i == self._rlast:
                return
            self._rlast = i
            self._goto(i, app)
            r = self._row(i)
            if r is not None and not (r[FLAGS] or 0) & PARENT:
                self._mark(r[NAME], self._rdrag, r[SIZE])
                self._fire_marks(app)
            return
        self._goto(i, app)

    def on_release(self, app, lx, ly):
        self._rdrag = None
        super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        self._app = app
        if self._n():
            self._goto(self.sel + d * self.wheel_lines, app)
        return True

    def context_menu(self, app, lx, ly):
        if self.right_click != "menu" or not self.context_items:
            return None
        hit = self._hit(lx, ly)
        if hit is not None and hit[0] == "item":
            self._goto(hit[1], app)
        items = self.context_items
        return items(self, app) if callable(items) else items

    # ---- text ---------------------------------------------------------------
    def summary_text(self):
        """``(text, selected)``: the line in the bottom border: what is
        selected, else the totals of the listing."""
        count = self.selected_count()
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
        text = i18n.plural("files.total", files or 0,
                           size=i18n.fmt_bytes(size) if size is not None else "?")
        if dirs:
            text += ", " + i18n.plural("files.folders", dirs)
        return text, False

    def status_text(self, row, width):
        """``(left, right)`` of the status row for ``row``: the name, and
        size, date and time as far as they are known."""
        name, size, mtime, mode, flags = row
        flags = flags or 0
        parts = []
        if flags & PARENT:
            parts.append(i18n.t("files.up"))
        elif flags & DIR and size is None:
            parts.append(i18n.t("files.dir"))
        elif size is not None:
            parts.append(_fmt_size(size, 12))
        if mtime is not None:
            parts.append(_fmt_when(i18n.t("fmt.date"), mtime))
            parts.append(_fmt_when(i18n.t("fmt.time"), mtime))
        return self.shown_name(name), " ".join(parts)

    # ---- drawing ------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 4 or h < 3:
            return
        self._app = app
        R = self.roles
        bg = R["bg"]
        ffg = R["frame_focus"] if focused else R["frame"]
        scr.box(x, y, w, h, ffg, bg, "double")
        n, g = self._sync()
        self._ask(n, g)
        src = self.source
        st = self._st
        # title
        if self.title and w > 6:
            tfg, tbg = (R["title_focus"] if focused else (R["title"], bg))
            text = " " + _tail_fit(str(self.title), w - 6) + " "
            scr.text(x + max(2, (w - display_width(text)) // 2), y, text, tfg, tbg,
                     BOLD, clip=w - 4)
        bx0, by0 = x + g.bx, y + g.by
        # header and the rules between the columns
        if g.header:
            hfg = R["header"]
            for span in g.spans:
                for kind, x0, wd in span:
                    label = i18n.t("files.col." + kind)
                    key = _SORT_OF_FIELD.get(kind)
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
        row_of = self._row
        resolve = self._resolve
        if src is not None and n:
            for c in range(g.ncols):
                base = self.top + c * g.bh
                if base >= n:
                    break
                fields = g.spans[c]
                for r in range(min(g.bh, n - base)):
                    i = base + r
                    row = row_of(i)
                    if row is None:
                        missing = True
                    if i == sel:
                        cur = row
                    self._draw_row(scr, bx0, by0 + r, g, fields, row, i == sel,
                                   focused, marks, allm)
        st.missing = missing
        st.cur = (sel, cur)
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
        if self._qs is not None and not self._expired():
            text, role, at = i18n.t("files.search", text=self._qs), R["search"], BOLD
        else:
            text, sel_on = self.summary_text()
            role, at = (R["marked"], BOLD) if sel_on else (R["status"], 0)
        if text and w > 6:
            scr.text(x + 2, y + h - 1, " " + text + " ", role, bg, at, clip=w - 4,
                     ellipsis=True)

    def _draw_row(self, scr, bx0, ry, g, fields, row, cursor, focused, marks, allm):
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
        if cursor:
            fg, bg = R["cursor"] if focused else R["cursor_idle"]
            if marked:
                at |= UNDERLINE
            scr.fill(sx0, ry, spanw, 1, " ", fg, bg)
        else:
            fg = role
        muted = R["muted"] if not cursor else fg
        for kind, x0, wd in fields:
            fx = bx0 + x0
            if kind == "name":
                scr.text(fx, ry, name if self.display_name is None else self.display_name(name),
                         fg, bg, at, clip=wd, ellipsis=True)
                continue
            cfg = fg
            if kind == "size":
                if flags & PARENT:
                    s = i18n.t("files.up")
                elif size is not None:
                    s = _fmt_size(size, wd)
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
        a ``FileList`` or a row source (a list is made around it with the
        keyword arguments in ``list_kw``).
    ``info``
        the info line: one row under the panels with the name, size,
        modification time and attributes of the row under the active
        panel's cursor (``info_text()``; replace it with ``info_fn(panels)``).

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
    have focus.

    ``on_switch(index, app)`` is called when the active panel changes; the
    ``on_activate`` / ``on_select`` / ``on_marks`` callbacks of the lists
    are the app's to set on ``left`` and ``right``.
    """

    kind = "filepanels"
    stretch = "both"
    min_wh = (24, 8)
    hint = "hint.filepanels"
    ACTIONS = ("switch_panel", "swap_panels", "toggle_panels", "toggle_left",
               "toggle_right", "focus_left", "focus_right")

    def __init__(self, x, y, w, h, left=None, right=None, info=True, keymap=None,
                 on_switch=None, name=None, tooltip=None, hidden=False, **list_kw):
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
        self._grab = None
        self._app = None
        self._place()

    @staticmethod
    def _make(item, kw):
        if isinstance(item, FileList):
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
        """The ``FileList`` that has the keys."""
        return self._lists[self.active_index]

    @property
    def other(self):
        return self._lists[1 - self.active_index]

    def _info_h(self):
        return 1 if self.info and self.h >= 6 else 0

    def _place(self):
        """Give each list its rectangle (halves of the width, the info line
        under them)."""
        ph = self.h - self._info_h()
        lw = self.w // 2
        for lst, (x, w) in zip(self._lists, ((self.x, lw), (self.x + lw, self.w - lw))):
            lst.x, lst.y, lst.w, lst.h = x, self.y, w, ph

    def _shown(self, index):
        return self.visible and (self.left_on if index == 0 else self.right_on)

    # ---- actions ------------------------------------------------------------
    def _activate_index(self, index, app=None):
        if index != self.active_index:
            self.active_index = index
            if self.on_switch:
                self.on_switch(index, app or self._app)

    def switch_panel(self, app=None):
        """Tab: the other panel gets the keys (a hidden one is skipped)."""
        idx = 1 - self.active_index
        if not self._shown(idx):
            return False
        self._activate_index(idx, app)

    def focus_left(self, app=None):
        if not self._shown(0):
            return False
        self._activate_index(0, app)

    def focus_right(self, app=None):
        if not self._shown(1):
            return False
        self._activate_index(1, app)

    def swap_panels(self, app=None):
        """Ctrl+U: the left panel goes right and the right one left; the
        active side stays where it was."""
        self._lists.reverse()
        self.left_on, self.right_on = self.right_on, self.left_on
        self._place()

    def toggle_panels(self, app=None):
        """Ctrl+O: hide both panels, or show them again."""
        self.visible = not self.visible

    def toggle_left(self, app=None):
        self.left_on = not self.left_on
        if not self.left_on and self.active_index == 0 and self.right_on:
            self._activate_index(1, app)

    def toggle_right(self, app=None):
        self.right_on = not self.right_on
        if not self.right_on and self.active_index == 1 and self.left_on:
            self._activate_index(0, app)

    def perform(self, action, *args, **kw):
        """Run an action of the panels, or of the active list, by name."""
        if action in self.ACTIONS:
            return getattr(self, action)(*args, **kw)
        if action in FileList.ACTIONS:
            return self.active.perform(action, *args, **kw)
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
        if not self.visible:
            return False
        lst = self.active
        return (key in lst.keymap or lst._qs is not None
                or (isinstance(key, str) and len(key) == 5 and key.startswith("ALT_")
                    and key[4].isprintable()))

    def on_key(self, key, app):
        self._app = app
        act = self.keymap.get(key)
        if act is not None and (self.visible or act == "toggle_panels"):
            return self._run(act, app)
        if not self.visible:
            return False
        self._place()
        self.active._app = app
        return self.active.on_key(key, app)

    def capture(self, app, key):
        """``App.key_capture`` hook: while the panels have focus the keys
        they claim never reach the app's own handling (Tab, Alt+letters)."""
        if app.focused() is self and isinstance(key, str) and self.claims(key):
            if self.on_key(key, app):
                return None
        return key

    def copy_text(self):
        return self.active.copy_text()

    # ---- mouse --------------------------------------------------------------
    def _list_at(self, px, py):
        self._place()
        for i, lst in enumerate(self._lists):
            if (self._shown(i) and lst.x <= px < lst.x + lst.w
                    and lst.y <= py < lst.y + lst.h):
                return i, lst
        return None, None

    def on_click(self, app, lx, ly, btn=0):
        self._app = app
        i, lst = self._list_at(self.x + lx, self.y + ly)
        self._grab = lst
        if lst is None:
            return
        self._activate_index(i, app)
        lst.on_click(app, self.x + lx - lst.x, self.y + ly - lst.y, btn)

    def on_drag(self, app, lx, ly):
        g = self._grab
        if g is not None:
            g.on_drag(app, self.x + lx - g.x, self.y + ly - g.y)

    def on_release(self, app, lx, ly):
        g, self._grab = self._grab, None
        if g is not None:
            g.on_release(app, self.x + lx - g.x, self.y + ly - g.y)
        super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        at = getattr(app, "mouse_at", None)
        lst = self.active
        if at is not None:
            _i, under = self._list_at(at[0], at[1])
            if under is not None:
                lst = under
        return lst.on_wheel(d, app)

    def context_menu(self, app, lx, ly):
        i, lst = self._list_at(self.x + lx, self.y + ly)
        if lst is None:
            return None
        items = lst.context_menu(app, self.x + lx - lst.x, self.y + ly - lst.y)
        if items:
            self._activate_index(i, app)
        return items

    # ---- drawing ------------------------------------------------------------
    def info_text(self):
        """The info line: name, size, modification time, attributes of the
        row under the active cursor."""
        if self.info_fn is not None:
            return self.info_fn(self)
        r = self.active.cursor_row()
        if r is None:
            return ""
        name, size, mtime, mode, flags = r
        flags = flags or 0
        parts = [self.active.shown_name(name)]
        if size is not None:
            parts.append(i18n.fmt_number(size))
        if mtime is not None:
            parts.append(_fmt_when(i18n.t("fmt.date") + " " + i18n.t("fmt.time.seconds"), mtime))
        if mode is not None:
            parts.append(_fmt_mode(mode, flags & (DIR | PARENT)))
        return "  ".join(parts)

    def draw(self, scr, t, app, focused):
        if not self.visible or self.w <= 0 or self.h <= 0:
            return
        self._app = app
        self._place()
        for i, lst in enumerate(self._lists):
            if self._shown(i):
                lst.draw(scr, t, app, focused and i == self.active_index)
        ih = self._info_h()
        if ih:
            y = self.y + self.h - 1
            scr.fill(self.x, y, self.w, 1, " ", "textDim", "winBg")
            scr.text(self.x + 1, y, self.info_text(), "textDim", "winBg",
                     clip=max(0, self.w - 2), ellipsis=True)
