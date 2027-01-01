"""One panel of ConNAV: a folder, how it is shown, and where it was before.

``Pane`` owns the ``FileList`` that draws it (``pane.list``, a ``PaneList``,
whose ``pane`` is this object) and the open listing (``pane.source``). It has
one or more tabs; the active one is open, the others are remembered as a
location, a cursor name, a view, an order, a filter and a selection.

Going somewhere is ``go``, whatever the way: Enter, back, a tab, the folder
history, the start, a folder that went away. It takes three steps. The way to
the folder is looked at on a worker thread (``places.way``): when it leads to
a server that the user did not choose, by the text of the location or by a
link, he is asked, or the panel shows the place with a line that says so and
waits for Enter. He is asked only as the answer to his key on this panel: when
something else has the keys by then, the panel waits. Then the listing
starts; the folder that is shown stays, and the keys work on it, until the
new listing has rows or has ended (``poll``, called by the engine's pump).
Then the new one takes its place, or, when it could not be read, the old one
stays and the app says why. So nothing here waits for a disk, and no folder
is listed before its way was looked at. A link that leads away and is put
there later ends the listing: the engine enters none by itself.

A pane that is not seen (``seen``) is not checked for changes on disk; it is
when it comes back into view.
"""
import time

from console_ui.screen import display_width
from console_ui.widgets_files import BROKEN, FILELIST_KEYS, PENDING, FileList
from console_ui.widgets_files import VIEWS as LIST_VIEWS

from .. import text
from ..core import engine as _engine
from ..core import places
from ..core.temp import HELD
from . import facts as _facts
from . import masks, rights, sizes
from .fit import bounded, cut_left, cut_middle

__all__ = ["DESCENDING_FIRST", "LIST_KEYS", "Held", "Pane", "PaneList", "PaneSource", "SORTS",
           "Tab", "VIEWS"]

#: The view modes, in the order of Ctrl+1 to Ctrl+5.
VIEWS = ("brief", "medium", "full", "wide", "detailed")
#: The orders the engine has, in the order of Ctrl+F3 to Ctrl+F9.
SORTS = ("name", "ext", "mtime", "size", "unsorted", "ctime", "atime")
#: Orders that begin with the largest or the newest.
DESCENDING_FIRST = ("mtime", "size", "ctime", "atime")
#: Extra columns of the detailed view, as far as they fit.
DETAILS = ("ctime", "atime", "owner", "group", "links")
#: The views in a temp panel: its rows are in many folders. The column with the
#: folder is as wide as ``ORIGIN``; the status row has all of it.
TEMP_VIEWS = {name: view if view["cols"] > 1 else
              dict(view, fields=("name", "origin") + tuple(view["fields"][1:]))
              for name, view in LIST_VIEWS.items()}
ORIGIN = 16
#: Columns the name of the entry keeps in the status row, at the least, where the
#: words about the rights stand.
SHORTEST = 10

_MOVES = ("up", "down", "column_left", "column_right", "page_up", "page_down", "home", "end",
          "select_up", "select_down", "select_page_up", "select_page_down", "select_home",
          "select_end")
#: The keys a list handles itself: moving, and marking with Shift. All
#: others are actions of ConNAV (``app.add_command``).
LIST_KEYS = {key: act for key, act in FILELIST_KEYS.items() if act in _MOVES}


def _by_column(move, end):
    """The move ``move`` in a view with more than one column, ``end`` in one
    that has a single column."""
    def act(lst, app):
        return lst.perform(move if lst.views[lst.view]["cols"] > 1 else end, app=app)
    return act


LIST_KEYS["LEFT"] = _by_column("column_left", "home")
LIST_KEYS["RIGHT"] = _by_column("column_right", "end")


class PaneSource(_engine.ListingSource):
    """A ``ListingSource`` whose error is safe to draw."""

    _narrow = None

    @property
    def error(self):
        said = super().error
        return None if said is None else text.shown(said)

    def columns(self):
        if self._narrow is None:
            self._narrow = tuple(col[:2] + (ORIGIN,) + col[3:] if col[0] == "origin" else col
                                 for col in super().columns())
        return self._narrow

    def origin(self, i):
        """The folder an entry of a temp panel is in, safe to draw."""
        return text.shown(super().cell(i, "origin") or "")

    def may(self, name):
        """What the account that is logged in may do with the entry ``name``
        of a server, for the status row; "" where nobody says it."""
        i = self.index_of(name)
        found = None if i is None or i is PENDING else self.rights(i)
        return "" if found is None else rights.short(found)

    def cell(self, i, key):
        # what tells two folders apart is the end of their paths
        return cut_left(self.origin(i), ORIGIN) if key == "origin" else super().cell(i, key)


class Held:
    """The row source of a folder that is not open: no rows, and why.
    ``block``: the reason is the way there (``places.Way``). Enter says yes
    to a server, which the location names, and asks about a link. ``site``:
    the SFTP site of the folder, which has no session: Enter connects."""

    epoch = gen = 1
    loading = busy = False
    error_code = None

    def __init__(self, why=None, block=None, site=None):
        self.error, self.block, self.site = why, block, site

    def count(self):
        return 0

    def row(self, i):
        return None

    def poll(self):
        return False

    def sort_keys(self):
        return SORTS

    def sort(self, key, descending=False, dirs_first=True):
        pass

    def set_sizes(self, sizes):
        pass

    def refresh(self):
        pass

    def close(self):
        pass


class Tab:
    """What a tab remembers. ``stored``: the location comes from a state
    file and has not been opened since. ``marks``: the selection, as
    ``FileList.selection_state`` gives it, or None. ``mask`` and ``facts`` are
    the filter (``ui.facts``), None for none."""

    MAX_BACK = 50
    __slots__ = ("location", "cursor", "view", "sort", "descending", "dirs_first", "hidden",
                 "mask", "facts", "back", "forward", "marks", "stored")

    def __init__(self, location, view="full", sort="name", descending=False, dirs_first=True,
                 hidden=True, mask=None, cursor=None, stored=False, facts=None):
        self.location = location
        self.facts = facts
        self.cursor = cursor
        self.view, self.sort, self.descending = view, sort, bool(descending)
        self.dirs_first, self.hidden, self.mask = bool(dirs_first), bool(hidden), mask
        self.back, self.forward = [], []        # [(location, cursor name)], the last one next
        self.marks = None
        self.stored = stored

    def copy(self):
        """A new tab at the same place, shown the same way."""
        new = Tab(self.location, self.view, self.sort, self.descending, self.dirs_first,
                  self.hidden, self.mask, self.cursor, self.stored, self.facts)
        new.back = list(self.back)
        return new

    def state(self):
        """The tab as JSON values."""
        return {"location": self.location, "cursor": self.cursor, "view": self.view,
                "sort": self.sort, "descending": self.descending,
                "dirs_first": self.dirs_first, "hidden": self.hidden, "mask": self.mask,
                "facts": self.facts}

    @classmethod
    def from_state(cls, core, data):
        """The tab ``state()`` made, or None when ``data`` is none. A value
        that is not one of its kind is the default one."""
        if not isinstance(data, dict) or not isinstance(data.get("location"), str):
            return None
        try:
            location = core.loc_parse(data["location"])
        except (core.EngineError, UnicodeError):
            return None
        if not places.can_be(location):
            return None
        tab = cls(location, stored=True)
        if data.get("view") in VIEWS:
            tab.view = data["view"]
        if data.get("sort") in SORTS:
            tab.sort = data["sort"]
        for name in ("descending", "dirs_first", "hidden"):
            if isinstance(data.get(name), bool):
                setattr(tab, name, data[name])
        for name in ("cursor", "mask"):
            if isinstance(data.get(name), str) and data[name]:
                setattr(tab, name, data[name])
        if tab.cursor is not None and not places.can_be(tab.cursor):
            tab.cursor = None
        if tab.mask is not None:
            tab.mask = tab.mask if masks.wrong(core, tab.mask) is None else None
        tab.facts = _facts.valid(data.get("facts"))
        return tab


class PaneList(FileList):
    """The ``FileList`` of a ``Pane``."""

    def __init__(self, pane):
        super().__init__(0, 0, 20, 8, source=Held(), keymap=LIST_KEYS)
        self.pane = pane
        self.display_name = text.shown
        self.size_mode = sizes.mode     # ``features.sizes`` sets it from then on
        self.on_header = self._header
        self.drag_payload = lambda names, app: app.dnd.begin(pane, names)
        self.on_dropped = lambda payload, name, x, y, mods, app: \
            app.dnd.on_pane(payload, pane, name, x, y, mods)

    def sort(self, key=None, descending=None, dirs_first=None, app=None):
        """As ``FileList.sort``; a time or the size begins with the newest
        or the largest."""
        if descending is None and key is not None and key != self.sort_key:
            descending = key in DESCENDING_FIRST
        if super().sort(key, descending, dirs_first, app) is False:
            return False
        self.pane.tell_apart()

    def _header(self, field, btn, app):
        """A right click on "Size" is the key of the next size mode."""
        if btn != 2 or field != "size":
            return False
        app.commands["view.size_mode"].run(app, self.pane)
        return True

    def set_view(self, view, app=None):
        if super().set_view(view, app) is False:
            return False
        self.extra_columns = DETAILS if view == "detailed" else ()

    def mark_names(self, names, on, app):
        """Select these rows, or take them out of the selection."""
        for name in names:
            self._mark(name, on)
        self._fire_marks(app)

    def _drop_at(self, lx, ly):
        """A file whose name says that it is an archive takes a drop as a
        folder does."""
        where = super()._drop_at(lx, ly)
        hit = self._hit_drawn(lx, ly) if where == ("panel", None) else None
        if hit is None or hit[0] != "item" or hit[2] is None or hit[2] in self._dragging() \
                or self.pane.app.core.archive_kind(hit[2]) is None:
            return where
        i = self.source.index_of(hit[2])
        row = None if i is None or i is PENDING else self.source.row(i)
        if row is None or (row[4] or 0) & (places.DIR | places.LINK):
            return where
        return "row", hit[2]

    def drop_accepts(self, payload, lx, ly, mods):
        if self.pane.held or self.pane.app.dnd.of(payload) is None:
            self.drop_leave()
            return None                 # nobody said yes to this folder yet
        return super().drop_accepts(payload, lx, ly, mods)

    def summary_text(self):
        waiting = self.pane.waiting_text()
        if waiting is not None:
            return waiting, False
        said, marked = super().summary_text()
        more = self.pane.note
        return (said if marked or not more else "%s  %s" % (more, said)), marked

    def size_status(self, row):
        """For a folder that was counted its size."""
        said = self.pane.size_text(row[0]) if row[1] is None else None
        return super().size_status(row) if said is None else said

    def status_text(self, row, width):
        """In a temp panel the folder of the entry. On a server what the user
        may do with it stands before the size and the time; the time goes
        first where there is no room, and then these words."""
        may = self.source.may(row[0]) if isinstance(self.source, PaneSource) else ""
        room = width - display_width(may) - 1
        if may and room - display_width(self.size_status(row)) < SHORTEST + 3:
            may = ""
        name, right = super().status_text(row, room if may else width)
        right = (may + " " + right).rstrip() if may else right
        said = self.pane.size_text(row[0])
        if said is not None:
            pass
        elif (row[4] or 0) & HELD:
            right = text.t("temp.held")
        elif self.pane.temp is not None and (row[4] or 0) & BROKEN \
                and not (row[4] or 0) & places.LINK:
            right = text.t("temp.gone")
        if self.pane.temp is not None:
            i = self.source.index_of(row[0])
            origin = None if i is None or i is PENDING else self.source.origin(i)
            if origin:
                right = right if (row[4] or 0) & (HELD | BROKEN) or said is not None else may
                room = width - display_width(right) - 3
                name = cut_middle(name, max(8, room // 2))
                name += "  " + cut_left(origin, room - display_width(name) - 2)
        return name, right

    def draw(self, scr, t, app, focused):
        self.pane.drawn()
        super().draw(scr, t, app, focused)


class _Move:
    """A folder that is being opened. ``source`` is None while the way there
    is looked at. ``row``: the row of the link it is, which may lead to a
    file. ``again``: the folder that is shown is read again. ``by``: the
    pane that had the keys when it began. ``away``: the links on the way that
    lead away (``places.Way``)."""

    __slots__ = ("location", "source", "cursor", "step", "climb", "tab", "marks", "since",
                 "told", "done", "trust", "ask", "row", "again", "by", "away")

    def __init__(self, location, cursor, step, climb, tab, marks, done, trust, ask, row, again,
                 since, by):
        self.location, self.cursor, self.step = location, cursor, step
        self.climb, self.tab, self.marks, self.done = climb, tab, marks, done
        self.trust, self.ask, self.row, self.again = trust, ask, row, again
        self.by, self.away = by, ()
        self.source = None
        self.since = time.monotonic() if since is None else since
        self.told = False


class Pane:
    """See the module text. ``app`` is the ``ConnavApp``; ``tabs`` a list
    of ``Tab``, at least one."""

    #: Seconds after which the panel says that it waits for a folder.
    SLOW = 0.3
    #: Seconds between two looks whether the folder changed on disk.
    CHECK_EVERY = 1.0

    on_work = None

    def __init__(self, app, tabs, tab=0):
        self.app = app
        self.core, self.engine = app.core, app.engine
        self.tabs = list(tabs)
        self.tab_index = max(0, min(int(tab), len(self.tabs) - 1))
        self.source = Held()
        self.move = None                # the ``_Move`` under way
        self.last_marks = None          # (location, selection) before the last change of all
        self._marks = (False, {})
        self._left = None               # the listing whose folder went away
        self._behind = False            # a filter was chosen that the rows do not show yet
        self._out_of_sight = False
        self._segments = (None, None)
        #: Name of a folder -> (bytes or None, files left out): what was counted,
        #: until another folder is shown. A new dict then, so whoever counts
        #: can see that nobody waits for the number any more.
        self.sizes = {}
        self._unsorted = False          # the engine does not have the last of them yet
        self._told_apart = False        # see ``tell_apart``
        #: What the line below the list says besides the numbers, "" for nothing.
        self.note = ""
        self.list = PaneList(self)
        self.list.on_activate = self.enter
        self.list.on_marks = self._marks_changed
        self.list.on_path_click = self._segment_clicked
        self.list.path_segments = self._path_segments
        self.list.on_tab = self._tab_clicked
        self._show(None, None)

    # ---- what it shows ----------------------------------------------------------
    @property
    def tab(self):
        return self.tabs[self.tab_index]

    @property
    def location(self):
        """The location of the folder that is shown."""
        return self.tab.location

    @property
    def temp(self):
        """The number of the temp panel that is shown, or None."""
        return places.panel_of(self.core, self.location)

    @property
    def held(self):
        """True while the folder is shown by name only and not open."""
        return isinstance(self.source, Held)

    @property
    def away(self):
        """The links on the way to the folder that lead away and that the
        user said yes to (``places.Way``). What the engine does in the folder
        gets these: the ones the rows on the screen came by."""
        return () if self.held else self.source.away

    @property
    def seen(self):
        """Is this pane on the screen? ``app.seen`` says so."""
        return self.app.seen(self)

    def drawn(self):
        """The list is drawn (called for every frame): a pane that comes
        back into view looks at its folder now, not at the next beat. And
        the engine gets the sizes that were counted since the last frame,
        all at once: many counts may end between two."""
        if self._unsorted:
            self._unsorted = False
            self.source.set_sizes(self._whole_sizes())
        if self._out_of_sight and self.seen:
            self._out_of_sight = False
            self._kick()

    def waiting_text(self):
        """The line that says the panel waits for a folder, or None. It
        names Escape only where Escape works, in the active panel, and the
        path keeps its end."""
        move = self.move
        if move is None or not move.told:
            return None
        key = "pane.reading.esc" if self.app.pane is self else "pane.reading"
        room = self.list.w - 6 - display_width(text.t(key, path=""))
        return text.t(key, path=cut_left(text.shown(move.location), room))

    def path_text(self, location=None):
        """A location as text to draw."""
        return "".join(t for t, _at in places.segments(self.core, location or self.location))

    def _path_segments(self, _title):
        said = "; ".join(filter(None, (text.shown(bounded(self.tab.mask or "")),
                                       _facts.words(self.tab.facts))))
        key = (self.location, said)
        if self._segments[0] != key:
            found = places.segments(self.core, self.location)
            if said:
                found.append((" {%s}" % said, self.location))
            self._segments = (key, found)
        return self._segments[1]

    def _segment_clicked(self, location):
        if location == self.location:
            if self.held:                       # a click there is no yes to the question
                self.app.post(self.go, location, self.tab.cursor, None)
            else:
                self.app.post(self.refresh)
            return
        # the cursor goes to the folder on the way down to where it was
        way = places.chain(self.core, self.location)
        name = places.own_name(self.core, way[way.index(location) + 1]) if location in way else None
        self.app.post(self.go, location, name)

    def selected(self):
        """The names a command acts on: the selection, else the row under
        the cursor; [] on "..", ``PENDING`` while the source cannot tell."""
        if self.list.selected_count():
            return self.list.selection_snapshot()
        row = self.list.current()
        return [] if row is None or (row[4] or 0) & places.PARENT else [row[0]]

    # ---- the pump ---------------------------------------------------------------
    @property
    def busy(self):
        return self.source.busy or self.move is not None

    def _kick(self):
        if self.on_work is not None:
            self.on_work()

    def poll(self):
        """Take what the engine has for this panel; True when there is
        something new to draw."""
        src = self.source
        if self.seen or src.busy or src.loading:
            news = src.poll()               # looks for changes on disk too, when that is due
        else:
            news, self._out_of_sight = False, True
        move = self.move
        if move is None:
            if src.error_code in places.GONE and not src.loading and src is not self._left:
                self._left = src                # once: the way up may fail too
                above = self.core.loc_parent(self.location)
                if above is not None:
                    # the folder was removed, or it is not a folder any more
                    self.go(above, places.own_name(self.core, self.location), step=None,
                            climb=True, ask=False)
            elif src.error_code == "network-link" and not src.loading and src is not self._left:
                # another program put a link that leads away in the way
                self._left = src
                self.go(self.location, step=None, ask=False)
            elif src.error_code == "not-connected" and not src.loading and src is not self._left:
                # the session of the site ended: the panel says so and waits
                # for the user, nothing connects again by itself
                self._left = src
                if self._offline(self.location)[1] is not None:
                    self.go(self.location, step=None, ask=False)
            return news
        if not move.told and time.monotonic() - move.since > self.SLOW:
            move.told = news = True
        src = move.source
        if src is None:
            return news
        src.poll()
        rows = src.count() > (0 if self.core.loc_is_root(move.location) else 1)
        if src.loading and not rows:
            return news
        self.move = None
        if src.error_code is not None and not rows:
            self._failed(move)
        else:
            self._arrived(move)
        return True

    # ---- going somewhere ------------------------------------------------------------
    def _listing(self, location, tab, away=()):
        src = PaneSource(location, hidden=tab.hidden, mask=tab.mask, engine=self.engine,
                         check_every=self.CHECK_EVERY, away=away, facts=tab.facts)
        src.on_work = self._kick
        src.sort(tab.sort, tab.descending, tab.dirs_first)
        return src

    def go(self, location, cursor=None, step="new", climb=False, tab=None, marks=None,
           done=None, trust=None, ask=True, row=None, again=False, since=None):
        """Open the folder at ``location`` and put the cursor on ``cursor``.
        Every folder this pane lists goes through here.

        ``step``: "new" remembers the folder that is left for ``back``;
        "back" and "forward" are the steps of ``back`` and ``forward``; None
        remembers nothing. ``climb``: a folder that is not there is replaced
        by the nearest one above it that is. ``tab``: the tab (its index)
        that is shown with it, default the active one. ``marks``: the
        selection to show. ``done()`` is called when the folder is shown.

        ``trust``: ``places.NAMED`` when the user typed or confirmed this
        location, ``places.PICKED`` when he chose it from a list that shows
        its text, else None. What was not chosen and leads to a server is
        asked about; with ``ask`` False (nobody pressed a key for it), and
        when the keys go somewhere else by then, the panel shows the place and
        waits for Enter.

        ``row``: the row of a link; one that leads to a file is given to
        ``app.open_file``. ``again``: the folder that is shown is read
        again. ``since``: when the wait began. False when the location is
        none."""
        self._keep()
        try:
            location = self.core.loc_parse(location)
        except (self.core.EngineError, UnicodeError, ValueError) as e:
            self.app.say_error(getattr(e, "code", "invalid-name"), location)
            return False
        self.stop()
        self._look(_Move(location, cursor, step, climb, self.tab_index if tab is None else tab,
                         marks, done, trust, ask, row, again, since, self.app.pane))
        return True

    def _offline(self, location):
        """``(site, why)``: the SFTP site ``location`` is on, or None, and the
        line to show while that site has no session (``features.sessions``), None
        when it has one."""
        site = places.site_of(self.core, location)
        sites = getattr(self.app, "sites", None)
        return site, None if site is None or sites is None else sites.line(site)

    def _look(self, move):
        """Look at the way to the folder, off the loop thread. A folder of a
        site that has no session is shown by name: nothing is started for it
        here, whoever asked."""
        site, why = self._offline(move.location)
        if why is not None:
            self.move = None
            self._hold(move, why, site=site)
            return
        self.move = move
        allowed = frozenset(self.app.allowed)

        def look():
            found, leads = places.way(self.engine, self.core, move.location, allowed,
                                      move.trust), 0
            if move.row is not None and found.block is None and found.missing is None:
                if found.error is not None:
                    return found, None
                leads = self.engine.stat(move.location, follow=True, away=found.away)[4] or 0
            return found, leads

        def looked(result):
            if self.move is move:               # else the user went on meanwhile
                self._looked(move, *result)

        def failed(e):
            if self.move is move:
                self.move = None
                self._stay(move, getattr(e, "code", "internal"))

        self.app.work(look, done=looked, failed=failed)
        self._kick()

    def _looked(self, move, found, leads):
        places.allow(self.app.allowed, found.passed)
        if found.block is not None:
            self._blocked(move, found.block)
            return
        move.away = found.away
        if move.row is not None:
            if found.missing is not None:
                self.move = None
                self.app.say_error("not-found", move.location)
                return
            if leads is None:
                self.move = None
                self._stay(move, found.error, found.at)
                return
            if not leads & places.DIR:
                self.move = None
                self.app.open_file(self, move.location, move.row)
                return
        if found.error is not None:
            # nobody knows where the way leads, so nothing is listed there,
            # also when the user typed it
            self.move = None
            self._behind = False                # not read again for the filter
            self._stay(move, found.error, found.at)
            return
        if move.again and self.source.away != move.away:
            # another way there now: a new listing, and what was marked were
            # the entries of another folder
            move.again = False
            move.cursor = move.cursor or self.tab.cursor
        if move.again:
            self.move = None
            self._behind = False
            self.list.refresh(self.app)
            if move.cursor:             # after ``refresh``, which notes the row it is on
                self.list.set_cursor_name(move.cursor)
            return
        if move.climb and found.missing is not None:
            above = self.core.loc_parent(found.missing)
            if above is not None:
                move.cursor, move.marks = places.own_name(self.core, found.missing), None
                move.location = above
        try:
            move.source = self._listing(move.location, self.tabs[move.tab], move.away)
        except (self.core.EngineError, UnicodeError, ValueError) as e:
            self.move = None
            self._stay(move, getattr(e, "code", "invalid-name"))
            return
        self._kick()

    def _blocked(self, move, block):
        """The way to the folder leads to a server that the user did not
        choose, or through a link he did not say yes to."""
        self.move = None
        changed = not self.held and block[1] == "network-link" and move.location == self.location
        if changed:                             # the folder was shown, and this was not there
            changed = text.t("pane.changed", path=text.shown(block[0]))
        if move.ask and self.app.keys_go_to(move.by):
            said, rows = places.question(block)
            if changed:
                said = changed + "\n" + said
            if self.app.ask_yes(text.t("pane.ask.title"), said, rows, whole=True):
                places.allow(self.app.allowed, (block,))
                self.stop()                     # what a timer began under the question
                move.since = time.monotonic()
                self._look(move)
                return
            if self.move is not None:
                return
            self._drop(move)
            if not (move.again or changed or self._nowhere(move)):
                self._catch_up()
                return
        elif changed:
            self.app.say(changed, "warning", 8)
        self._hold(move, text.t("pane.on_server" if block[1] == "server" else "pane.on_link"),
                   block)

    def stop(self):
        """Give up the folder that is being opened. False when there is none."""
        move, self.move = self.move, None
        if move is None:
            return False
        if move.source is not None:
            move.source.close()
        return True

    def _nowhere(self, move):
        """Is there no folder to stay in when ``move`` comes to nothing?"""
        return self.held and (move.step is None or move.location == self.location)

    def _stay(self, move, code, at=None):
        """``move`` came to nothing: say why, and show the place by name
        when there is no folder to stay in. ``at``: a place on the way there
        that the error is about."""
        if move.tab != self.tab_index or self._nowhere(move) or \
                code in places.REFUSED and move.location == self.location:
            # also a folder that was shown: the way to it is another one now
            self._hold(move, text.shown(text.error(code)))
        if at in (None, move.location):
            self.app.say_error(code, move.location)
        else:
            self.app.say(text.t("pane.not_behind", why=text.error(code), path=at), "danger", 6)
        self._catch_up()

    def _catch_up(self):
        """Show the filter that was chosen while a folder was being opened."""
        if self._behind and not self.held:
            self.refresh(ask=False)

    def _failed(self, move):
        code = move.source.error_code
        move.source.close()
        if move.step in ("back", "forward") and code in places.GONE:
            self._drop(move)                    # after any other error it stays
            if self._step(move.step, move.since):
                return
        above = self.core.loc_parent(move.location)
        if move.climb and code in places.GONE and above is not None:
            self.go(above, places.own_name(self.core, move.location), move.step, True, move.tab,
                    None, move.done, ask=False, since=move.since)
            return
        self._stay(move, code)

    def _drop(self, move):
        """Take the entry of a step back or forward out of its list."""
        if move.step in ("back", "forward"):
            entries = getattr(self.tab, move.step)
            if entries and entries[-1][0] == move.location:
                entries.pop()

    def _arrived(self, move):
        old = self.source
        self._leave(move)
        tab = self.tab
        tab.stored = False
        self.source = src = move.source
        self._behind = False
        # the order and the filter may have been chosen while the folder was
        # being opened; the ones it was opened with change nothing
        src.sort(tab.sort, tab.descending, tab.dirs_first)
        if (src.hidden, src.mask, src.facts) != (tab.hidden, tab.mask, tab.facts):
            src.hidden, src.mask, src.facts = tab.hidden, tab.mask, tab.facts
            src.refresh()
        self._show(move.cursor, move.marks)
        old.close()
        for hook in list(self.app.entered_hooks):
            hook(self.app, self)
        if move.done is not None:
            move.done()

    def _leave(self, move):
        """The active tab is the one of ``move``, at its location; the folder
        it showed is remembered for the steps back and forward."""
        self._keep()                    # the cursor may have moved since ``go``
        left = self.tab
        self.tab_index = move.tab
        tab = self.tab
        if tab is left and tab.location != move.location:
            here = (tab.location, tab.cursor)
            self._drop(move)
            if move.step == "new":
                del tab.forward[:]
            if move.step in ("new", "forward"):
                tab.back.append(here)
                del tab.back[:-tab.MAX_BACK]
            elif move.step == "back":
                tab.forward.append(here)
        tab.location = move.location

    def _hold(self, move, why, block=None, site=None):
        """Show the place of ``move`` without opening it, and why."""
        old = self.source
        self._leave(move)
        self.source = Held(why, block, site)
        self._show(None, None)
        old.close()
        self.app.invalidate()

    def _show(self, cursor, marks):
        """Hand the list the source and the settings of the active tab."""
        lst, tab = self.list, self.tab
        lst.set_source(self.source)
        self.end_sizes()
        self.note = ""
        lst.views = LIST_VIEWS if self.temp is None else TEMP_VIEWS
        lst.sort_key, lst.sort_desc, lst.dirs_first = tab.sort, tab.descending, tab.dirs_first
        lst.set_view(tab.view)
        lst.title = tab.location
        if cursor:
            lst.set_cursor_name(cursor)
        self._marks = (False, {})
        if marks is not None:
            lst.set_selection(marks[1], marks[0])
            self._marks = marks
        lst.tabs = tuple(self.tab_label(t) for t in self.tabs) if len(self.tabs) > 1 else ()
        lst.tab = self.tab_index

    def tab_label(self, tab):
        """The text of a tab in the strip."""
        name = text.shown(places.own_name(self.core, tab.location) or tab.location)
        return name if len(name) <= 16 else name[:15] + "\u2026"

    def _keep(self):
        """Write what the list shows into the active tab."""
        lst, tab = self.list, self.tab
        tab.view = lst.view
        tab.sort, tab.descending, tab.dirs_first = lst.sort_key, lst.sort_desc, lst.dirs_first
        if self.held:
            return                              # the list has no rows to tell anything of
        tab.cursor = lst.current_name() or lst.cursor_name
        marks = lst.selection_state()
        tab.marks = marks if marks[0] or marks[1] else None

    def open_stored(self, tab=None):
        """Open the tab ``tab`` (default: the active one) whose location is
        out of a state file, when it is on this machine; else show its place
        and wait for the user."""
        index = self.tab_index if tab is None else tab
        kept = self.tabs[index]
        return self.go(kept.location, kept.cursor, None, True, index, ask=False)

    # ---- what the user does ----------------------------------------------------------
    def _open_held(self):
        """Enter and Ctrl+R on a folder that is shown by name only. Where the
        panel says that it is on a server this is the yes to that. A link is
        asked about: what it holds is not on the screen."""
        block = self.source.block
        if block is not None and block[1] == "server":
            places.allow(self.app.allowed, (block,))
        return self.go(self.location, self.tab.cursor, step=None)

    def open_current(self):
        """Enter: the row under the cursor, or the folder that is only
        shown by name. On a site without a session Enter is the user's word
        to connect; reading the folder again (``refresh``) is not. The key is
        used up also where the connect fails: handed on, it would connect a
        second time, and give the password again."""
        if self.held and self.move is None:
            if self.source.site is not None:
                self.app.sites.enter(self, self.source.site, self.location)
                return True
            return self._open_held()
        return self.list.activate(self.app) is not False

    def enter(self, name, row, _app=None):
        """Open the row called ``name``: a folder in this panel, a file with
        what the app has for it (``app.open_file``)."""
        flags = row[4] or 0
        if flags & places.PARENT:
            return self.up()
        if self.temp is not None:       # its rows are in other folders
            return self.app.temp.reveal(self, name)
        try:
            at = self.core.loc_join(self.location, name)
        except (self.core.EngineError, UnicodeError) as e:
            return self.app.say_error(getattr(e, "code", "invalid-name"), name)
        if flags & places.LINK:
            # where it leads is looked at with the way there
            self.go(at, row=row)
        elif flags & places.DIR:
            self.go(at)
        else:
            self.app.open_file(self, at, row)

    def up(self):
        """The folder above, with the cursor on this one. False at a root. In
        a temp panel the folder of the entry under the cursor."""
        row = self.list.current() if self.temp is not None and not self.held else None
        if row is not None and row is not PENDING:
            return self.app.temp.reveal(self, row[0])
        above = self.core.loc_parent(self.location)
        if above is None:
            return False
        return self.go(above, places.own_name(self.core, self.location))

    def root(self):
        """The root of the drive, the server or the archive."""
        root = self.core.loc_root(self.location)
        return False if root == self.location else self.go(root)

    def back(self):
        return self._step("back")

    def forward(self):
        return self._step("forward")

    def _step(self, name, since=None):
        """To the last entry of ``tab.back`` or ``tab.forward``. One that is
        the folder shown now is no step; one that is not there any more is
        dropped, and the one before it is next (``_failed``). False when
        there is none."""
        entries = getattr(self.tab, name)
        while entries and entries[-1][0] == self.location:
            entries.pop()
        if not entries:
            return False
        location, cursor = entries[-1]
        return self.go(location, cursor, name, since=since)

    def refresh(self, cursor=None, ask=True):
        """Read the folder again, and put the cursor on ``cursor`` if given.
        ``ask``: see ``go``; False when no key of the user wants it."""
        if self.held:
            return self._open_held()
        return self.go(self.location, cursor, step=None, again=True, ask=ask)

    def refused(self, code, ask=True):
        """The engine answered ``code`` to something in this folder. For
        ``places.REFUSED`` the way to it has changed since it was opened: look
        at it again, and ask about it (``ask``: see ``go``), so that the rows
        of the old way do not stay."""
        if code in places.REFUSED and not self.held and self.move is None:
            self.refresh(ask=ask)

    def give_up(self):
        """Escape: stop opening a folder. False when none is."""
        if not self.stop():
            return False
        self._catch_up()

    # ---- tabs ------------------------------------------------------------------------
    def _tab_clicked(self, index, _app):
        self.list.tab = self.tab_index          # it changes when the folder is there
        self.app.post(self.select_tab, index)

    def select_tab(self, index):
        """Show another tab."""
        if not 0 <= index < len(self.tabs) or index == self.tab_index:
            return False
        tab = self.tabs[index]
        if tab.stored:
            self.open_stored(index)
        else:
            self.go(tab.location, tab.cursor, None, True, index, tab.marks)

    def next_tab(self, d=1):
        if len(self.tabs) < 2:
            return False
        return self.select_tab((self.tab_index + d) % len(self.tabs))

    def new_tab(self):
        """A tab at the same place, after this one, and show it."""
        self._keep()
        self.tabs.insert(self.tab_index + 1, self.tab.copy())
        self.select_tab(self.tab_index + 1)
        self._strip()

    def close_tab(self):
        """Close the active tab and show the one before it."""
        if len(self.tabs) < 2:
            return False
        self.stop()
        gone = self.tab_index
        del self.tabs[gone]
        self.tab_index = max(0, gone - 1)
        now = self.tab
        # until the folder of that tab is there the list shows the old one
        old, self.source = self.source, Held()
        old.close()
        self._show(None, None)
        if now.stored:
            self.open_stored(self.tab_index)
        else:
            self.go(now.location, now.cursor, None, True, None, now.marks)

    def _strip(self):
        lst = self.list
        lst.tabs = tuple(self.tab_label(t) for t in self.tabs) if len(self.tabs) > 1 else ()
        lst.tab = self.tab_index

    # ---- how it is shown ---------------------------------------------------------------
    def set_view(self, view):
        return self.list.set_view(view, self.app)

    def sort(self, key):
        """Order by ``key``; the same key again turns the order around."""
        return self.list.sort(key, app=self.app)

    def reverse(self):
        return self.list.sort(self.list.sort_key, not self.list.sort_desc, app=self.app)

    def toggle_dirs_first(self):
        lst = self.list
        lst.set_sort(lst.sort_key, lst.sort_desc, not lst.dirs_first, self.app)

    def toggle_hidden(self):
        tab = self.tab
        tab.hidden = not tab.hidden
        if not self.held:
            self.source.hidden = tab.hidden
            self._filtered()

    def _filtered(self):
        """The filter of the folder that is shown changed. While another one
        is on its way that gets the filter when it arrives."""
        self._behind = True
        if self.move is None or self.move.again:
            self.refresh()

    def set_mask(self, mask):
        """Show only the files a Far mask matches; None or "" shows all.
        Raises ``ValueError`` or the engine's error for what is no mask."""
        self.set_filter(mask, self.tab.facts)

    def set_filter(self, mask, facts):
        """``set_mask``, and what the files must be besides (``ui.facts``)."""
        mask, facts = mask or None, facts or None
        if not self.held:
            self.source.mask, self.source.facts = mask, facts
        self.tab.mask, self.tab.facts = mask, facts
        if not self.held:
            self._filtered()

    # ---- the sizes of folders ---------------------------------------------------------------
    def set_size(self, name, size, left=0):
        """The folder ``name`` has ``size`` bytes in it (None: they are being
        counted); ``left``: entries that could not be counted. It stands in the
        size column and in the status row until another folder is shown or a
        quick view covers the panel, and the order by size goes by it when
        nothing was left out."""
        self.sizes[name] = size, left
        self._unsorted = True
        self.app.invalidate()
        self.tell_apart()

    def drop_size(self, name):
        self.sizes.pop(name, None)
        self._unsorted = True
        self.app.invalidate()

    def end_sizes(self):
        """Forget what was counted."""
        self.sizes = self.list.folder_sizes = {}
        self._unsorted = self._told_apart = False
        self.source.set_sizes({})

    def _whole_sizes(self):
        """The sizes the engine sorts by: not of a count that still runs or
        that left something out."""
        return {name: size for name, (size, left) in self.sizes.items()
                if size is not None and not left}

    def tell_apart(self):
        """In the order by size: say why a large folder is not among the large
        files, when that is so. Once, until the sizes are forgotten."""
        lst = self.list
        if self._told_apart or lst.sort_key != "size" or not lst.dirs_first \
                or not self._whole_sizes() or not self.source.totals()[0]:
            return
        self._told_apart = True
        name = text.t("act.sort.dirs_first").replace("&", "")
        key = self.app.key_hint("sort.dirs_first") or "%s > %s" % (
            text.t("menu.commands"), text.t("act.sort.menu").replace("&", ""))
        self.app.say(text.t("size.apart", name=name, key=key), seconds=6)

    def size_text(self, name):
        """What the status row says of the size of a folder, or None."""
        if name not in self.sizes:
            return None
        size, left = self.sizes[name]
        if size is None:
            return text.t("size.counting")
        return text.t("size.part" if left else "size.known", size=sizes.both(size))

    # ---- the selection --------------------------------------------------------------------
    def _marks_changed(self, _app):
        now = self.list.selection_state()
        was = self._marks
        if (was[0] or was[1]) and not (now[0] or now[1]):
            self.last_marks = (self.location, was)
        self._marks = now

    def keep_marks(self):
        """Remember the selection for ``restore_marks`` (before a command
        that changes it as a whole)."""
        now = self.list.selection_state()
        if now[0] or now[1]:
            self.last_marks = (self.location, now)

    def restore_marks(self):
        """Bring the selection back that this folder had before the last
        change of the whole; a second call brings the later one back. False
        when there is none for this folder."""
        kept = self.last_marks
        if kept is None or kept[0] != self.location:
            return False
        now = self.list.selection_state()
        self.last_marks = (self.location, now) if now[0] or now[1] else None
        self.list.set_selection(kept[1][1], kept[1][0])
        self._marks = kept[1]

    # ---- the end ---------------------------------------------------------------------------
    def state(self):
        """The tabs as JSON values, for the state file."""
        self._keep()
        return {"tabs": [t.state() for t in self.tabs], "tab": self.tab_index}

    def close(self):
        self.stop()
        self.source.close()
