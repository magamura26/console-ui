"""Temp panels: ten lists of entries that are somewhere else.

``tmp:0`` to ``tmp:9`` are places like any folder: a panel shows them, and copy,
delete, rename and the other jobs work on the entries the rows stand for. The
engine keeps the lists (``core.temp``); a panel holds references, and no file is
ever copied into one. ``TempList`` (``app.temp``) is the screen's part:

* the ways in: marked entries (Ctrl+S, F5, a drop), what a search found, a list
  file (``.temp``: one path in a line) and the output of a command
  (``tmp:<command``);
* the ways out: Enter goes to the folder of an entry, the list can be written to
  a file, and its paths copied;
* the rows that are not looked at. An entry whose place leads away from this
  machine, by its text or by a link, and that nobody chose, has no size and no
  date, and no job takes it. ``confirm`` asks about each of them by itself, with
  the whole text of what is on the way. That yes is for the row alone: nothing
  of it goes into ``app.allowed``.
  A row that waits is a text nobody chose: it is never ``places.PICKED``
  (``trust``), and it waits in every panel it is sent to (``add``).

State files ``temp-0`` to ``temp-9``, one for each panel, so that what is too
much for one costs the others nothing: ``{"version": 2, "rows": [location, ...],
"left": n}``. ``left``: the rows that did not fit into the file; the next start
says so. A yes is not in it. The one file of all panels that ConNAV wrote earlier
(``temp``: ``{"panels": {"0": [location, ...], ...}}``) is read for a panel that
has no file yet, and goes at the first save.

A panel can have a hundred thousand rows, so a worker reads the files, and the
rows come a piece at a time. What is on its way into a panel, from a file or a
list, is in ``_coming``: a run that ends meanwhile saves it with the rest.

A row whose entry is not there stays, and says so: the disk may not be plugged
in, or the folder not mounted yet, and the list is the user's own. It goes when
he takes it off, or with Ctrl+R (``drop_gone``). Whenever rows go that he did not
take off (that, or they did not fit, or are no locations), a message says how
many and from which panel.
"""
import json
import os
import re
import time

from console_ui.widgets_files import BROKEN

from .. import text
from ..core import places, programs, shells, state
from ..core.temp import HELD, PANELS, TempPanels
from ..ui.fit import cut_left, cut_middle
from ..ui.jobs_view import count_of
from ..ui.pick import pick
from . import fileops
from ._console import why_not

__all__ = ["TempList", "register"]

#: The state files, with the number of the panel; and the one of all of them
#: that there was before.
STATE, EARLIER = "temp-%d", "temp"
#: Bytes of the rows in one state file, with room for the rest of it.
FILE = state.MAX_BYTES - 4096
#: What the name of a list file ends with.
ENDING = ".temp"
#: Bytes of a list file, and of the output of a command, that are read.
MOST = 8 * 1024 * 1024
#: Seconds of one look at the rows, between two looks whether to go on, and
#: the time a command may take.
SLICE, PATIENCE = 0.1, 300.0
#: The rows a panel holds (the engine refuses more), and how many texts of a
#: list are worked on between two looks whether that is still wanted.
ROWS, PIECE = 100000, 2000
_COMMAND = re.compile(r"([0-9]?)\s*<(.*)\Z", re.DOTALL)


def register(app):
    app.temp = temp = TempList(app)
    app.save_hooks.append(temp.save)
    app.entered_hooks.append(temp.entered)
    app.location_providers.append(temp.places)
    app.openers.append(temp.opener)
    app.prefixes["tmp"] = temp.prefix
    add = app.add_command
    add("temp.send", temp.send, keys=("CTRL_S",), menu="files/80")
    add("file.copy_paths", copy_paths, menu="files/81")
    add("temp.go", temp.ask_go, menu="commands/32")
    shown = {"when": lambda app, pane: pane.temp is not None and not pane.held
             and pane.temp not in temp.reading}
    add("temp.confirm", temp.ask_confirm, menu="commands/33", **shown)
    add("temp.write", temp.write, menu="commands/34", **shown)
    add("temp.clear", temp.clear, menu="commands/35", **shown)


def copy_paths(app, pane):
    """The full paths of the marked entries go to the clipboard, one in a
    line; of an entry in an archive its place."""
    names = fileops.taken(app, pane, held=True)
    sources = None if names is None else fileops.joined(app, pane.location, names)
    if sources is not None:
        app.copy("\n".join(app.temp.path(at) for at in sources))
        app.say(text.t("paths.copied", count=len(sources)))


def text_of(data):
    """The text of a list, as the names on this system."""
    if os.name != "nt":
        said = os.fsdecode(data[3:] if data.startswith(b"\xef\xbb\xbf") else data)
    else:
        try:
            said = data.decode("utf-8-sig", "surrogatepass")
        except UnicodeDecodeError:
            said = data.decode("oem", "replace")
    return said


def lines_of(said, stop=lambda: False):
    """``(the lines of ``said`` with something in them, how many others there
    are)``: each line once, no more than a panel can hold, and none that is
    longer than a path can be. Not all at once, so that the loop thread has
    its turns; None when ``stop()`` said so."""
    out, others = {}, 0
    for n, line in enumerate(re.finditer(r"[^\n]+", said)):
        if n % PIECE == 0 and stop():
            return None
        if len(out) >= ROWS:
            others += said.count("\n", line.start()) + (not said.endswith("\n"))
            break
        if line.end() - line.start() > places.LONGEST + 1:
            others += 1
            continue
        line = line.group().rstrip("\r")
        if line.strip():
            out[line] = None
    return list(out), others


def _both(one, two):
    """What two calls of ``TempPanels.add`` did, as one ``Added``."""
    return type(one)(*(a + b for a, b in zip(one, two)))


def kept_rows(data, earlier, panel):
    """``(texts, rows that did not fit)`` of ``panel``: ``data`` is what its own
    file holds, ``earlier`` what the one of all panels does. Any of it can be
    anything."""
    if isinstance(data, dict):
        rows, left = data.get("rows"), data.get("left")
    else:
        panels = earlier.get("panels") if isinstance(earlier, dict) else None
        rows, left = panels.get(str(panel)) if isinstance(panels, dict) else None, 0
    return rows if isinstance(rows, list) else [], \
        left if type(left) is int and left > 0 else 0


def fitting(rows):
    """How many of ``rows`` fit into one state file."""
    if sum(map(len, rows)) * 6 + 6 * len(rows) <= FILE:
        return len(rows)                # (a character takes six bytes at the most)
    size = 0
    for n, row in enumerate(rows):
        size += len(json.dumps(row)) + 4
        if size > FILE:
            return n
    return len(rows)


class TempList:
    """See the module text. All methods belong to the loop thread, but
    ``_read``."""

    def __init__(self, app):
        self.app = app
        self.panels = TempPanels(app.engine)
        self._looking = set()           # panels whose rows are being looked at
        self._last = 0                  # the panel that was chosen last
        self._coming = {panel: [] for panel in range(PANELS)}
        #: The panels whose file is not in them yet. (Of one that is in
        #: ``_unread`` nobody knows what the file holds.)
        self.reading, self._unread = set(range(PANELS)), set(range(PANELS))
        self._kept = {}                 # what the file of a panel holds
        self._earlier = False           # is there the file of all of them?
        for panel in range(PANELS):     # the engine is one of the process
            self.panels.set(panel, [])
        app.work(self._read)

    def _read(self):
        """On a worker: the rows of the state files go into the panels, those
        that are on the screen first."""
        app = self.app
        earlier = state.load(EARLIER)
        self._earlier = earlier is not None
        for panel in sorted(range(PANELS), key=lambda n: all(pane.temp != n for pane in app.panes)):
            try:
                self._read_one(panel, earlier)
            except Exception as e:  # noqa: BLE001  (the other panels have rows too)
                app.post(self._not_read, panel, e)

    def _read_one(self, panel, earlier):
        app = self.app
        data = state.load(STATE % panel)
        said, left = kept_rows(data, earlier, panel)
        found, bad = [], max(0, len(said) - ROWS)
        for at in range(0, min(len(said), ROWS), PIECE):
            if app.board.closing:
                return
            some, none = self._places(said[at:at + PIECE])
            found += some
            bad += none
        # in this order: ``save`` finds the rows in the file, or here
        self._kept[panel] = data
        self._coming[panel].append(found)
        self._unread.discard(panel)
        for at in range(0, len(found), PIECE):
            if app.board.closing:
                return
            bad += self.panels.add(panel, found[at:at + PIECE]).refused
        app.post(self._arrived, panel, found, bad, left)

    def _arrived(self, panel, found, bad, left):
        """The file of ``panel`` is in it; ``bad`` rows of it are no locations,
        or more than a panel holds, and ``left`` ones were in no file."""
        self._coming[panel].remove(found)
        self.reading.discard(panel)
        app = self.app
        if bad:
            app.say(text.t("temp.left.bad", count=bad, number=panel), "warning", 10)
        if left:
            app.say(text.t("temp.left.full", count=left, number=panel), "warning", 10)
        for pane in app.panes:
            if pane.temp == panel:
                pane.note = ""
                pane.source.refresh()       # it sees new rows by itself, but later
                self.count(pane)
        app.invalidate()

    def _not_read(self, panel, e):
        """The panel is as far as it came; what is not in it is still in
        ``_unread`` or ``_coming``, so ``save`` keeps it."""
        self.reading.discard(panel)
        self.app._pump_failed(e, None)

    def _places(self, said, folder=None):
        """``(locations, number of texts that are none)``. ``folder``: what a
        text that is not a full path is relative to. Asks nobody. One that is
        longer than a path can be is none; a place in a temp panel is refused by
        the engine."""
        core, out, bad = self.app.core, [], 0
        for one in said:
            try:
                at = core.loc_parse(one) if folder is None else core.loc_resolve(folder, one)
                if places.can_be(at):
                    out.append(at)
                else:
                    bad += 1
            except (core.EngineError, UnicodeError, TypeError, ValueError):
                bad += 1
        return out, bad

    def save(self, app):
        """The end of the run. A panel whose rows are still on their way gets all
        of them into its file."""
        well, earlier = True, None
        for panel in range(PANELS):
            whole = panel not in self._unread
            coming = [at for some in list(self._coming[panel]) for at in some]
            rows = self.panels.saved(panel)
            if not whole:               # what the file holds, as it is
                earlier = earlier or state.load(EARLIER)
                self._kept[panel] = state.load(STATE % panel)
                coming += [at for at in kept_rows(self._kept[panel], earlier, panel)[0]
                           if isinstance(at, str)]
            if coming:
                rows = list(dict.fromkeys(rows + coming))
            was = self._kept.get(panel)
            if not rows and was is None and not self._earlier:
                continue
            fits = fitting(rows)
            data = {"version": 2, "rows": rows[:fits]}
            if fits < len(rows):
                data["left"] = len(rows) - fits
                app.save_errors.append(text.t("temp.left.full", count=len(rows) - fits, number=panel))
            well = app.save(STATE % panel, data, was) and well
        if well and (self._earlier or earlier is not None):
            state.remove(EARLIER)

    # ---- what the rest of ConNAV asks ----------------------------------------------------
    def real(self, location):
        """The place a row stands for; any other location as it is."""
        core = self.app.core
        if core.loc_scheme(location) != "tmp":
            return location
        try:
            return self.panels.real(location)
        except core.EngineError:
            return location             # the row has gone: whoever uses it hears that

    def trust(self, location, other=None):
        """How far the user chose the place the row ``location`` stands for:
        ``PICKED`` when he said yes to the row, None for one that waits, so
        that whoever goes there asks the usual question; ``other`` for what
        is no row. The one place that knows this."""
        core = self.app.core
        if core.loc_scheme(location) != "tmp":
            return other
        try:
            return places.PICKED if self.panels.confirmed(location) else None
        except core.EngineError:
            return None                 # the row has gone

    def path(self, location):
        """The path of a location for a program or the clipboard; the text of
        one that has none."""
        at = self.real(location)
        return self.app.core.loc_path(at) if self.app.core.loc_scheme(at) == "file" else at

    def location(self, panel):
        return self.panels.location(panel)

    def places(self, _app):
        """The panels that hold something, for the location menu, and the
        first one that does not."""
        out, free = [], False
        for panel in range(PANELS):
            count = len(self.panels.rows(panel))
            if count or not free or panel in self.reading:
                out.append((self._title(panel, count), self.location(panel)))
                free = free or not count and panel not in self.reading
        return out

    def _title(self, panel, count):
        return text.t("temp.panel.reads" if panel in self.reading else "temp.panel",
                      number=panel, count=count)

    # ---- a panel that is shown -----------------------------------------------------------
    def entered(self, _app, pane):
        if pane.temp in self.reading:
            pane.note = text.t("temp.note.reads")
        elif pane.temp is not None:
            self.count(pane)

    def count(self, pane):
        """Off the loop thread: the line below the list says how many rows wait,
        and of how many the entry is not there."""
        app, src = self.app, pane.source

        def work():
            held = gone = 0
            while src.loading:
                if app.board.closing or pane.source is not src:
                    return 0, 0
                time.sleep(0.02)
            for at in range(0, src.count(), PIECE):
                if app.board.closing or pane.source is not src:
                    return 0, 0
                for row in src.rows(at, at + PIECE):
                    flags = row[4] or 0
                    held += bool(flags & HELD)
                    gone += bool(flags & BROKEN and not flags & places.LINK)
            return held, gone

        def done(found):
            if pane.source is src and pane.temp not in self._looking:
                pane.note = ", ".join(text.t("temp.note." + name, count=count)
                                      for name, count in zip(("held", "gone"), found) if count)
                app.invalidate()

        app.work(work, done=done, failed=lambda _e: None)       # (the list was closed)

    def drop_gone(self, panel):
        """Ctrl+R: take the rows off whose entry is gone, off the loop thread. The
        line below the list says how many, and a message when there are any."""
        if panel in self._looking or panel in self.reading:
            return
        self._looking.add(panel)
        app = self.app

        def work():
            first = True
            while not app.board.closing:
                got = self.panels.refresh(panel, timeout=SLICE, restart=first)
                if got.done:
                    return got
                first = False
            return None

        def done(got):
            self._looking.discard(panel)
            if got is None:
                return
            said = ", ".join(text.t("temp.note." + name, count=count) for name, count in (
                ("dropped", got.dropped), ("held", got.held), ("absent", got.absent)) if count)
            for pane in app.panes:
                if pane.temp == panel:
                    pane.note = said
            if got.dropped:
                app.say(text.t("temp.dropped", count=got.dropped, number=panel), "warning", 8)
            app.pump.kick()
            app.invalidate()

        def failed(e):
            self._looking.discard(panel)
            app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None))

        app.work(work, done=done, failed=failed)

    def reveal(self, pane, name):
        """Enter on a row: the folder of the entry, with the cursor on it."""
        core = self.app.core
        row = core.loc_join(pane.location, name)
        at, trust = self.real(row), self.trust(row)
        above = core.loc_parent(at)
        if above is None:               # a drive
            return pane.go(at, trust=trust)
        return pane.go(above, places.own_name(core, at), trust=trust)

    # ---- the ways in ------------------------------------------------------------------------
    def choose(self, title):
        """Which panel? Its number, or None. A digit answers at once."""
        digits = tuple(str(panel) for panel in range(PANELS))
        rows = []
        for panel in range(PANELS):
            held = self.panels.rows(panel)
            rows.append(("%s  " % self._title(panel, len(held)),
                         ", ".join(self.app.core.shown(row.name, 40) for row in held[:3])))
        got = pick(self.app, title, rows, self._last, digits, text.t("temp.choose.hint"))
        if got is None:
            return None
        self._last = got[1] if got[0] == "ENTER" else int(got[0])
        return self._last

    def add(self, panel, locations, confirmed=False, away=(), bad=0):
        """Put ``locations`` on the list of ``panel`` (``TempPanels.add``) and
        say how many; ``bad``: how many texts were no place. A row of a temp
        panel that waits does so in ``panel`` too, whatever ``confirmed``
        says: that he sent it on is no answer to its question."""
        waits = {at for at in locations
                 if confirmed and self.trust(at, places.PICKED) is None}
        got = self.panels.add(panel, [at for at in locations if at not in waits], confirmed, away)
        if waits:
            got = _both(got, self.panels.add(panel, [at for at in locations if at in waits]))
        self._added(panel, got, bad)

    def _added(self, panel, got, bad):
        said = [text.t("temp.added", count=got.added, number=panel)]
        if got.known:
            said.append(text.t("temp.known", count=got.known))
        if got.refused + bad:
            said.append(text.t("temp.refused", count=got.refused + bad))
        self.app.say(" ".join(said), "warning" if got.refused + bad else "info")
        self._changed(panel)

    def _changed(self, panel):
        """Read the panels that show ``panel`` again."""
        for pane in self.app.panes:
            if pane.temp == panel and not pane.held:
                pane.refresh(ask=False)

    def send(self, app, pane):
        """Ctrl+S: the marked entries. The user sees them in a panel that is
        open, so they may be looked at wherever they are; but for the rows of
        a temp panel that wait (``add``)."""
        names = fileops.taken(app, pane, held=True)
        sources = None if names is None else fileops.joined(app, pane.location, names)
        if sources is None:
            return
        away = pane.away
        panel = self.choose(text.t("temp.send.title", what=cut_middle(count_of(names), 40)))
        if panel is not None:
            self.add(panel, sources, True, away)

    def ask_go(self, _app, pane):
        panel = self.choose(text.t("temp.go.title"))
        if panel is not None:
            pane.go(self.location(panel), trust=places.PICKED)

    def opener(self, app, pane, location, row):
        """Enter on a list file."""
        if not row[0].lower().endswith(ENDING) or pane.temp is not None:
            return False
        away, folder = pane.away, pane.location

        def read():
            reader = app.engine.reader(location, away=away)
            try:
                return reader.read(0, MOST + 1)
            finally:
                reader.close()

        def done(data):
            if len(data) > MOST:
                app.say(text.t("temp.large", name=row[0], most=MOST >> 20), "warning", 6)
            else:
                self._fill(pane, bytes(data), places.outside(app.core, folder))

        app.work(read, done=done)
        return True

    def _fill(self, pane, data, folder, panel=None):
        """The paths of a list go into a panel that is chosen now, and ``pane``
        shows it. Nobody saw them, so none is confirmed. The texts are read
        and added on a worker, a piece at a time; it stops when ``pane`` or
        ConNAV is closed."""
        app = self.app

        def stop():
            return app.board.closing or pane not in app.panes

        def read():
            found = lines_of(text_of(data), stop)
            if found is None:
                return None
            out, bad = [], found[1]
            for at in range(0, len(found[0]), PIECE):
                if stop():
                    return None
                some, none = self._places(found[0][at:at + PIECE], folder)
                out += some
                bad += none
            return out, bad

        def choose(found, bad):
            if not found:
                app.say(text.t("temp.no_paths"), "warning")
                return
            to = panel if panel is not None else self.choose(
                text.t("temp.send.title", what=text.t("files.count", count=len(found))))
            if to is not None:
                self._coming[to].append(found)
                app.work(put, to, found, done=lambda got: put_in(to, found, got, bad),
                         failed=lambda e: put_in(to, found, None, bad, e))

        def put_in(to, found, got, bad, e=None):
            self._coming[to].remove(found)
            if e is not None:
                app._pump_failed(e, None)
            elif got is not None:
                shown(to, got, bad)


        def put(to, found):
            got = None
            for at in range(0, len(found), PIECE):
                if stop():
                    return None
                more = self.panels.add(to, found[at:at + PIECE])
                got = more if got is None else _both(got, more)
            return got

        def shown(to, got, bad):
            self._added(to, got, bad)
            if pane in app.panes:
                pane.go(self.location(to), trust=places.PICKED)

        app.work(read, done=lambda got: got is None or app.when_free(choose, *got))

    def prefix(self, app, pane, rest):
        """``tmp:2`` shows a panel, ``tmp:<command`` and ``tmp:2<command`` fill
        one with what a command writes."""
        if re.match(r"[0-9]\Z", rest):
            pane.go(self.location(int(rest)), trust=places.PICKED)
            return
        found = _COMMAND.match(rest)
        command = found.group(2).strip() if found else ""
        if not command:
            app.say(text.t("temp.usage"), "warning", 6)
            return
        why = why_not(app, pane)
        if why is not None:
            app.say(text.t(why), "warning")
            return
        folder = pane.location
        panel = int(found.group(1)) if found.group(1) else None
        app.say(text.t("temp.runs", command=cut_middle(text.shown(command), 50)))

        away = pane.away

        def run():
            # the names it writes count from the folder, so no other one will do
            at, why = places.start_in(app.engine, app.core, folder, away)
            return (why,) if at is None else programs.output(
                shells.here(), command, at, MOST, PATIENCE, lambda: app.board.closing)

        def done(got):
            if len(got) == 1:
                app.say_error(got[0], folder)
                if pane.location == folder:
                    pane.refused(got[0])
                return
            data, whole, status = got
            if not whole:
                app.say(text.t("temp.cut"), "warning", 8)
            elif status and not data.strip():
                app.say(text.t("temp.failed", status=status), "danger", 6)
                return
            self._fill(pane, data, folder, panel)

        app.work(run, done=done)

    # ---- the rows nobody chose --------------------------------------------------------------
    def held_of(self, pane, names):
        """Those of ``names`` that were not looked at."""
        return [name for name in names if fileops.flags_of(pane, name) & HELD]

    def ask_confirm(self, app, pane):
        """The command: the rows that wait among the marked ones, else all."""
        names = pane.selected()
        held = [] if not isinstance(names, list) else self.held_of(pane, names)
        if not held and not pane.list.selected_count():
            held = [name for name in (row.name for row in self.panels.rows(pane.temp))
                    if fileops.flags_of(pane, name) & HELD]
        if not held:
            app.say(text.t("temp.none_held"))
            return
        self.confirm(pane, held)

    def confirm(self, pane, names):
        """Ask about the rows ``names``, one after the other, with everything
        that leads away on the way to each; the first No ends it."""
        app, core, engine = self.app, self.app.core, self.app.engine
        panel, left, said_yes = pane.temp, list(names), []

        def following():
            if left:
                look(left[0], frozenset())
            elif said_yes:
                app.say(text.t("temp.confirmed", count=len(said_yes)))
                self._changed(panel)

        def look(name, allowed):
            """``allowed``: what was said yes to for this row."""
            at = self.real(core.loc_join(self.location(panel), name))
            app.work(places.way, engine, core, at, allowed,
                     done=lambda found: looked(name, at, allowed, found))

        def looked(name, at, allowed, found):
            if found.block is not None:
                app.when_free(ask, name, at, allowed, found.block)
                return
            del left[0]
            if found.error is not None:
                app.say_error(found.error, found.at)
            else:
                self.panels.confirm(panel, [name], away=found.away)
                said_yes.append(name)
            following()

        def ask(name, at, allowed, block):
            said, rows = places.question(block)
            said = text.t("temp.ask", path=cut_left(text.shown(at), 200)) + "\n" + said
            if app.ask_yes(text.t("temp.ask.title"), said, rows, whole=True):
                more = set(allowed)
                places.allow(more, (block,))
                look(name, frozenset(more))
            else:
                del left[:]
                following()

        following()

    # ---- the ways out ----------------------------------------------------------------------------
    def take_off(self, pane, names):
        """The rows go, the entries stay."""
        count = self.panels.remove(pane.temp, names)
        self.app.say(text.t("temp.removed", count=count))
        self._changed(pane.temp)

    def clear(self, app, pane):
        rows = self.panels.rows(pane.temp)
        if rows and app.ask_yes(text.t("temp.clear.title"),
                                text.t("temp.clear", count=len(rows), number=pane.temp)):
            self.take_off(pane, [row.name for row in rows])

    def write(self, app, pane):
        """The list as a file, one path in a line: made in ConNAV's own folder
        and copied to where the user wants it."""
        names = pane.selected() if pane.list.selected_count() else \
            [row.name for row in self.panels.rows(pane.temp)]
        sources = fileops.joined(app, pane.location, names) if isinstance(names, list) else None
        if not sources:
            app.say(text.t("files.nothing"))
            return
        paths = [self.path(at) for at in sources]
        whole = [path for path in paths if "\n" not in path and "\r" not in path]
        other = app.other_pane
        base = None if other is None or other.temp is not None or other.held else other.location
        try:
            start = "" if base is None else app.core.loc_join(base, "list%d%s" % (pane.temp, ENDING))
        except (app.core.EngineError, UnicodeError):
            start = ""
        got = fileops.ask_destination(
            app, text.t("temp.write.title"), text.t("temp.write", count=len(whole)),
            base or pane.location, (start, places.PICKED), [fileops.rule_field(app)],
            mode="save")
        if got is None:
            return
        data = "".join(path + "\n" for path in whole).encode(
            "utf-8", "surrogateescape" if os.name != "nt" else "surrogatepass")

        def start_job(folder, name, away):
            def make():
                room = app.outside.room()
                at = app.core.loc_join(room, name)
                state.new_file(app.core.loc_path(at), data)
                return room, at, app.outside.ways_into(room)

            def copy(made):
                room, at, way = made
                app.board.submit("copy", [at], folder, away=places.both(way, away), what=name,
                                 folders=(folder,), exists=got["exists"], keep_times=False,
                                 done=lambda job: app.outside.drop(room))
                if len(whole) < len(paths):
                    app.say(text.t("temp.write.left", count=len(paths) - len(whole)), "warning", 8)

            app.work(make, done=copy, failed=app.outside.failed)

        def settled(folder, name, away):
            if name is None:            # a folder was named
                name = "list%d%s" % (pane.temp, ENDING)
            start_job(folder, name, away)

        fileops.submit_to(app, pane, got, True, settled)
