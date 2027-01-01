"""The window of a compare: two folders side by side, as a tree or as a list.

The engine keeps the result, and only the rows on the screen are read
(``Comparer.rows``). While the job runs a timer takes in what came since
(``poll``) and gives the loop more time the longer that takes. The cursor is on a
row and not on a line: after a filter, another order, a fold or news from the
job it is on the same row, or on the folder that hides it.

The commands of the window are in ``features.compare``; its menus are "cmp" and
"cmp_view"."""
import time

from console_ui import i18n
from console_ui.screen import display_width
from console_ui.widgets_files import ROLES

from .. import text
from ..core import places
from ..core.compare import STATES
from . import sizes
from .fit import cut_left, cut_middle
from .list_window import ListWindow, when_text

__all__ = ["CompareWindow", "reason", "SIGNS"]

#: state -> (its sign, the role of its colour)
SIGNS = {"equal": ("=", "textMuted"), "left-newer": (">", "accent"),
         "right-newer": ("<", "info"), "different": ("\u2260", "danger"),
         "left-only": ("L", "accent"), "right-only": ("R", "info"),
         "not-compared": ("?", "warning"), "pending": ("\u2026", "textMuted")}
#: Seconds between two looks at a running compare: at least these, and this many
#: times what the last one took.
_PAUSE, _SHARE = 0.15, 12
#: Rows that are read at once on the way to a folder above.
_BACK = 4000


def reason(code):
    """The words for why a row is as it is, or why a plan leaves it out. A
    code without a text is shown as it is."""
    for key in ("cmp.why.%s", "error.%s"):
        if text.has(key % (code,)):
            return text.t(key % code)
    return text.shown(code)


class CompareWindow(ListWindow):
    """``cmp`` the ``Comparer``, ``sides`` the two folders, ``away`` the links
    that lead away and that may be passed, a tuple for each side, ``options``
    those of ``Comparer.start``; ``entry`` is the job on the board."""

    kind = "connav_compare"
    MENUS = ("cmp", "cmp_view")

    def __init__(self, app, cmp, title, pane, sides, away, options):
        super().__init__(app, title)
        self.cmp, self.pane, self.options = cmp, pane, options
        self.sides, self.away = tuple(sides), tuple(away)
        self.id = self.entry = self.info = None
        #: The code of the error when the engine has no result any more.
        self.lost = None
        self.marked = set()             # the ids of the rows
        self.states = set(STATES)       # those that are shown
        self.sort, self.reverse = "name", False
        self.flat = self.excluded = False
        #: The job that makes the sides alike, while it runs.
        self.sync = None
        self._row = None                # the id of the row under the cursor
        self._page = (None, ())         # (top, rows) of the last read
        self._folders = {}              # path -> id of open folders that were seen

    # ---- the compare -----------------------------------------------------------------
    def begin(self, entry):
        """The job ``entry`` fills the window from now on."""
        self.entry, self.id = entry, entry.id
        self.lost, self.touched, self._row = None, False, None
        self.count = self.sel = self.top = 0
        self.marked.clear()
        self._folders.clear()
        self._look()
        self._tick()

    @property
    def over(self):
        return self.entry.over

    @property
    def busy(self):
        """Does a job write into the sides for this window?"""
        return self.sync is not None and not self.sync.over

    def _tick(self):
        if self.closed or self.over:
            return
        began = time.perf_counter()
        self.news()
        entry, took = self.entry, time.perf_counter() - began
        self.app.call_later(max(_PAUSE, took * _SHARE),
                            lambda: self._tick() if entry is self.entry else None)

    def news(self):
        """Take in what came since."""
        if self.closed or self.lost:
            return
        line = self.sel - self.top
        try:
            count, changed = self.cmp.poll(self.id)
            self.info = self.cmp.info(self.id)
        except self.app.core.EngineError as e:
            self.lost, self.count = e.code, 0
            self._page = (None, ())
            self.app.invalidate()
            return
        if changed or count != self.count:
            self._page = (None, ())
            self.count = count
            self._find(line)
        self.app.invalidate()

    def _find(self, line, instead=()):
        """Put the cursor back on its row, or on the first of ``instead``
        that is there, in the line of the screen where it was."""
        if not self.touched:
            self.sel = self.top = 0     # nobody is on a row yet
        else:
            for row in (self._row,) + tuple(instead):
                at = None if row is None else self.cmp.index(self.id, row)
                if at is not None:
                    self.sel, self.top = at, max(0, at - line)
                    break
        self.fit()
        self.moved()

    def moved(self):
        row = self.current
        self._row = None if row is None else row.id

    def _look(self):
        self.cmp.view(self.id, None if self.states == set(STATES) else
                      [state for state in STATES if state in self.states],
                      self.sort, self.reverse, self.flat, self.excluded)

    def show(self, **values):
        """Another filter or order: ``states``, ``sort``, ``reverse``,
        ``flat``, ``excluded``."""
        # what a filter takes away is behind the folder it is in
        above = [] if self.flat else self._above()
        self.touched = True
        for name, value in values.items():
            setattr(self, name, value)
        self._look()
        self._again(above)

    def _again(self, instead=()):
        """The rows are other ones after a call of the user."""
        line = self.sel - self.top
        self.count = -1
        row = self._row
        self.news()
        if self._row != row and instead:
            self._row = row
            self._find(line, instead)

    # ---- rows ------------------------------------------------------------------------
    def rows(self):
        """The rows on the screen."""
        if self._page[0] != (self.top, self.room, self.count):
            found = ()
            if self.count > 0 and not self.lost:
                try:
                    found = self.cmp.rows(self.id, self.top, self.top + self.room)
                except self.app.core.EngineError as e:
                    self.lost, self.count = e.code, 0
            self._page = ((self.top, self.room, self.count), found)
            for row in found:
                if row.open:
                    self._folders[row.path] = row.id
        return self._page[1]

    @property
    def current(self):
        """The row under the cursor, or None."""
        if not 0 <= self.sel < self.count or self.lost:
            return None
        (at, _room, _count), found = self._page if self._page[0] else ((0, 0, 0), ())
        if at <= self.sel < at + len(found):
            return found[self.sel - at]
        try:
            found = self.cmp.rows(self.id, self.sel, self.sel + 1)
        except self.app.core.EngineError:
            return None
        return found[0] if found else None

    def chosen(self):
        """The ids of the rows a command is for: those that are marked, else
        the one under the cursor."""
        if self.marked:
            return sorted(self.marked)
        row = self.current
        return [] if row is None else [row.id]

    def _above(self):
        """The ids of the folders the row under the cursor is in, the nearest
        first."""
        row, out = self.current, []
        if row is None or self.flat:
            return out
        depth, path, at = row.depth, row.path, self.sel
        while depth > 0:
            path = path.rpartition("/")[0]
            known = self._folders.get(path)
            depth -= 1
            if known is not None and self.cmp.index(self.id, known) is not None:
                out.append(known)
                at = min(at, self.cmp.index(self.id, known))
                continue
            found = None
            while at > 0 and found is None:
                low = max(0, at - _BACK)
                back = self.cmp.rows(self.id, low, at)
                found = next((n for n in range(len(back) - 1, -1, -1)
                              if back[n].depth == depth), None)
                at = low if found is None else low + found
            if found is None:
                break
            out.append(back[found].id)
        return out

    # ---- folds -----------------------------------------------------------------------
    def unfold(self):
        """Right and plus: open the folder; on an open one the next row."""
        row = self.current
        if row is None or row.open is None:
            return
        if row.open:
            self.move(self.sel + 1)
            return
        self.touched = True
        self.cmp.fold(self.id, row.id, True)
        self._again()

    def fold(self):
        """Left and minus: close the folder; on what is none, or is closed,
        go to the folder it is in."""
        row = self.current
        if row is None:
            return
        self.touched = True
        if row.open:
            self.cmp.fold(self.id, row.id, False)
            self._again()
            return
        above = self._above()
        at = self.cmp.index(self.id, above[0]) if above else None
        if at is not None:
            self.move(at)

    def fold_all(self, unfold):
        above = self._above()
        self.touched = True
        self.cmp.fold(self.id, None, unfold)
        self._again(above)

    # ---- marks -----------------------------------------------------------------------
    def mark(self, step=1):
        """Insert: mark the row, or take the mark off, and go on."""
        row = self.current
        if row is not None:
            self.marked ^= {row.id}
            self.move(self.sel + step)

    def exclude(self, out):
        """Take the rows out of the result, or back in."""
        rows = self.chosen()
        if rows:
            count = self.cmp.exclude(self.id, rows, out)
            self.marked.clear()
            self.touched = True
            self._again()
            self.app.say(text.t("cmp.excluded" if out else "cmp.included", count=count))

    # ---- drawing ---------------------------------------------------------------------
    @staticmethod
    def _columns(width):
        """``(columns of the size, of the time)`` on each side."""
        time_wide = len(when_text(0)) or 16
        if width >= 2 * (time_wide + 11) + 40:
            return 9, time_wide + 1
        if width >= 2 * (time_wide + 9) + 18:
            return 8, time_wide + 1
        return (8, 0) if width >= 40 else (0, 0)

    def draw_head(self, scr, x, y, w):
        half = max(1, (w - 3) // 2)
        bg = ROLES["bg"]
        for at, side in ((x, 0), (x + half + 3, 1)):
            scr.text(at, y, cut_left(text.shown(self.sides[side]), half), ROLES["header"], bg,
                     clip=half)
        scr.text(x + half + 1, y, "|", ROLES["sep"], bg, clip=1)

    def draw_lines(self, scr, x, y, w, room, focused):
        if not self.count:
            said = text.t("cmp.waiting") if not self.over and not self.lost else \
                text.t("cmp.nothing")
            scr.text(x, y, said, ROLES["muted"], ROLES["bg"], clip=w)
            return
        size, when = self._columns(w)
        side = size + when
        name = w - 2 * side - 3
        for n, row in enumerate(self.rows()):
            on = self.top + n == self.sel
            fg, bg = self.row_colours(scr, y + n, on, focused)
            sign, role = SIGNS.get(row.state, ("?", "warning"))
            if row.id in self.marked and not on:
                fg = ROLES["marked"]
            elif row.excluded and not on:
                fg = ROLES["muted"]
            self._draw_name(scr, x, y + n, name - 1, row, fg, bg, on)
            at = x + name
            self._draw_cell(scr, at, y + n, size, when, row.left, fg, bg)
            scr.text(at + side + 1, y + n, "-" if row.excluded else sign, fg if on else role, bg,
                     clip=1)
            self._draw_cell(scr, at + side + 2, y + n, size, when, row.right, fg, bg)

    def _draw_name(self, scr, x, y, w, row, fg, bg, on):
        if self.flat:
            head = "* " if row.id in self.marked else "  "
            said = text.shown(row.path)
        else:
            head = "* " if row.id in self.marked else "  "
            head += "  " * min(row.depth, max(0, w // 6))
            head += "  " if row.open is None else "- " if row.open else "+ "
            said = text.shown(row.name)
        if row.right_name is not None:
            said += " = " + text.shown(row.right_name)
        why = "" if row.why is None else " (%s)" % reason(row.why)
        room = max(1, w - display_width(head))
        # the reason has at most half of it, the name the rest
        why = cut_middle(why, max(room - display_width(said), room // 2)) if why else ""
        cut = cut_left if self.flat else cut_middle
        said = head + cut(said, room - display_width(why))
        scr.text(x, y, said, fg, bg, clip=w)
        scr.text(x + display_width(said), y, why, fg if on else ROLES["muted"], bg,
                 clip=max(0, w - display_width(said)))

    @staticmethod
    def _draw_cell(scr, x, y, size, when, cell, fg, bg):
        if cell is None or not size:
            return
        said = text.t("cmp.folder") if cell.flags & places.DIR else \
            "?" if cell.size is None else sizes.cell(cell.size, size - 1)
        said = cut_middle(said, size - 1)
        scr.text(x + size - display_width(said), y, said, fg, bg, clip=size)
        if when:
            said = when_text(cell.mtime_ns)
            scr.text(x + size + 1, y, said, fg, bg, clip=when - 1)

    def draw_foot(self, scr, x, y, w):
        bg = ROLES["bg"]
        row = self.current
        if row is not None:
            said = text.t("cmp.state." + row.state) if text.has("cmp.state." + row.state) else \
                text.shown(row.state)
            if row.why is not None:
                said += " (%s)" % reason(row.why)
            said += "  "
            scr.text(x, y, said, ROLES["status"], bg, clip=w)
            used = display_width(said)
            scr.text(x + used, y, cut_left(text.shown(row.path), w - used), "text", bg,
                     clip=max(0, w - used))
        at = x
        for state in STATES if self.info is not None else ():
            count = self.info.count(state)
            if not count and state != "equal":
                continue
            sign, role = SIGNS[state]
            words = text.t("cmp.count." + state) if w >= 120 else ""
            said = "%s%s %s   " % (sign, " " + words if words else "", i18n.fmt_number(count))
            scr.text(at, y + 1, said, role if state in self.states else ROLES["muted"], bg,
                     clip=max(0, x + w - at))
            at += display_width(said)
        scr.text(x, y + 2, self.state_text(), ROLES["status"], bg, clip=w, ellipsis=True)

    def state_text(self):
        """The last line: how far it is and what is not shown."""
        said, job, info = [], self.entry.job, self.info
        if self.lost or info is None:
            return text.t("cmp.lost")
        if self.waiting is not None:
            said.append(text.t("list.waiting"))
        if info.overlap:
            said.append(text.t("cmp.overlap.short"))
        if not self.over:
            said.append(text.t("cmp.running", path=cut_left(text.shown(job.current or ""), 36)))
        elif not info.done:
            said.append(text.t("cmp.unfinished", why=text.error(
                job.error.code, None, job.error.reason) if job.error is not None else
                text.t("job.state." + job.state)))
        if info.stale:
            said.append(text.t("cmp.stale", key=self.app.key_hint("cmp.again")))
        if self.busy:
            said.append(text.t("cmp.syncing"))
        if self.marked:
            said.append(text.t("cmp.marked", count=len(self.marked)))
        if len(self.states) < len(STATES):
            said.append(text.t("cmp.only", signs=" ".join(
                SIGNS[state][0] for state in STATES if state in self.states) or "-"))
        if info.hidden:
            said.append(text.t("cmp.hidden", count=info.hidden))
        if info.excluded:
            said.append(text.t("cmp.out", count=info.excluded))
        if self.over and (job.errors or job.skipped):
            said.append(text.t("found.left_out", count=job.errors + job.skipped))
        return ", ".join(said) or text.t("cmp.done", count=self.count)

    # ---- the end ---------------------------------------------------------------------
    def stop(self):
        if self.over:
            return False
        self.cmp.jobs.cancel(self.entry.id)

    def close(self):
        """Close the window, and forget the result. A compare that runs is
        asked about."""
        if not self.over and not self.app.ask_yes(
                text.t("job.kind.compare"), text.t("cmp.close"), until=lambda: self.over) \
                and not self.over:
            return
        self.stop()
        self.gone()
