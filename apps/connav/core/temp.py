"""The temp panels: ten lists of entries that are somewhere else.

    panels = TempPanels()
    panels.add(1, [r.location for r in found])      # what a search found
    src = ListingSource(panels.location(1))         # shown as any folder
    panels.remove(1, names)                         # the rows; no file goes

A panel is the location ``tmp:<n>``, a row ``tmp:<n>/<name of the row>``:
every call that takes a location takes these, and a job works on the entry a
row stands for. Two entries of one name are two rows (``a.txt`` and
``a <2>.txt``); the column "origin" shows the folder.

A location that leads away from this machine is not looked up until the user
says yes to it: such a row has the flag ``HELD``, no size and no date, and
what one does with it fails with ``network-link``. A row the engine could not
look at (no permission, say) and that nobody confirmed is held, too. A row
whose entry is gone has the flag ``BROKEN`` until ``refresh`` drops it.

``confirm`` is the yes. It has two parts, and the row keeps both: that its
location may be asked although it is on another machine, and which links on the
way to it may be passed (``away``, pairs as everywhere: the error of a look at
``real(row)`` names each). It is a yes to these links with these texts and to
no other: a row that needs one more is held again. ``set`` takes a list that
was kept in a file, and neither part is in it.

The rows follow the jobs of the engine: an entry that a job renamed has its
row under the new name, one that it deleted or moved has none any more. An
entry that failed or was left out keeps its row, and the names of the other
rows do not change.

``rust/connav-core/src/temp.rs`` has the rules in full.
"""
import collections

from . import engine as _engine

__all__ = ["PANELS", "HELD", "Added", "Row", "Refreshed", "TempPanels"]

#: Panels, numbered from 0.
PANELS = 10
#: The flag of a row that was not looked up (``console_ui.widgets_files`` has
#: the flags below it).
HELD = 256


class Added(collections.namedtuple("Added", "added known refused waiting")):
    """What ``add`` and ``set`` did, in rows: new ones, ones that were there
    already, and locations that cannot be a row (a drive, one that is longer
    than a path can be: 32,767 UTF-16 units). ``waiting``: the names of the
    rows ``add(confirmed=True)`` did not confirm, because they were made from
    a row nobody said yes to; ``confirm`` takes them, after the user was asked
    for those that lead away (``HELD`` in a listing)."""
    __slots__ = ()


class Row(collections.namedtuple("Row", "name location confirmed")):
    """A row: its name in the panel, the location it stands for, and whether
    the user said yes to it."""
    __slots__ = ()


class Refreshed(collections.namedtuple("Refreshed", "left dropped held absent rest")):
    """What ``refresh`` found in this round until now, in rows: those the
    panel has now, those that went, those that wait for ``confirm``, those
    whose drive is not there (or did not answer) and that stayed, and those
    that are still to be looked at."""
    __slots__ = ()

    @property
    def done(self):
        """Every row was looked at; the next call begins a new round."""
        return self.rest == 0


class TempPanels(object):
    """The temp panels of one engine (default: the engine of the process).
    Only ``refresh`` waits for a file system. A listing of a panel that is
    open sees a change by itself."""

    def __init__(self, engine=None):
        self.core = _engine.load()
        self.engine = engine if engine is not None else _engine.get()

    def location(self, panel):
        """The location of the panel, for a listing or a search."""
        return self.core.loc_parse("tmp:%d" % panel)

    def add(self, panel, locations, confirmed=False, away=()):
        """``confirmed``: the user picked these entries just now, in a panel
        that shows them, so they may be looked up wherever they are. ``away``,
        with it: the links that panel passed (``ListingSource.away``).

        It is a yes to real locations, and to rows of a temp panel that have
        one. A row without a yes (one that came from a file, say) stays
        without one in every panel, and ``Added.waiting`` names it."""
        return Added(*self.core.temp_add(self.engine, panel, list(locations), confirmed=bool(confirmed),
                                         away=away))

    def remove(self, panel, names):
        """Take the rows called ``names`` out; how many went. No file goes."""
        return self.core.temp_remove(self.engine, panel, list(names))

    def rows(self, panel):
        return [Row(*row) for row in self.core.temp_rows(self.engine, panel)]

    def saved(self, panel):
        """The real locations in their order: what ``set`` takes back, and
        what to keep in a file."""
        return [row.location for row in self.rows(panel)]

    def set(self, panel, locations):
        """These rows and no others, for a list that was kept in a file. None
        of them is confirmed, whatever it was before."""
        return Added(*self.core.temp_set(self.engine, panel, list(locations)))

    def real(self, location):
        """The location that a row, or an entry below a row, stands for."""
        return self.core.temp_real(self.engine, location)[0]

    def confirmed(self, location):
        """Did the user say yes to the row ``location`` is, or is below?"""
        return self.core.temp_real(self.engine, location)[1]

    def confirm(self, panel, names, away=()):
        """The user said yes to these rows, and to the links ``away`` on the
        way to them, in the place of what they had; how many there are."""
        return self.core.temp_confirm(self.engine, panel, list(names), away=away)

    def refresh(self, panel, timeout=None, restart=False):
        """Drop the rows whose entry is gone. Waits for the file system: not
        for the loop thread. After ``timeout`` seconds it returns with what it
        has, and the next call goes on with the row it came to, so a caller
        that wants to be able to stop, or to show how far it is, calls it with
        a short timeout until ``done``:

            while not panels.refresh(1, timeout=0.05).done:
                if stopped():
                    break

        Every call looks at one row at the least, with any timeout, so such
        a loop ends. A row that was added since is looked at in the same round.
        ``restart`` begins a new round, for the first call after one that was
        left off.

        A panel has one round, whoever calls. When several callers refresh the
        same panel, they get on with that round together: ``done`` is True for
        the call that ended it, and the next call of any other begins a new
        one. So a caller may rely on this: when its own loop is done, every row
        was looked at in the round that ended then, some of them perhaps before
        the loop began (``restart`` at its first call: all of them after).
        ``dropped`` and the other numbers are those of that round; what another
        caller dropped in the one before is not in them."""
        return Refreshed(*self.core.temp_refresh(self.engine, panel, timeout, restart=bool(restart)))
