"""What a search finds, in a window that fills while the search goes on.

Each row is an entry, or with a text that was looked for a line of a file: the
name of the file, the number of the line and the line itself with the match
marked. The last two rows are the full place of the row under the cursor and how
the search gets on.

Rows are selected as in a panel: Insert, the moves with Shift, a mask on the name
of the file, the right mouse button, which also draws over rows. The border says
how many; what the window sends on is then those rows. The commands of the window are in ``features.find``; its
menu is "found"."""
import datetime

from console_ui import i18n
from console_ui.screen import BOLD, UNDERLINE, display_width
from console_ui.widgets import Widget
from console_ui.widgets_files import ROLES

from .. import text
from . import sizes
from .fit import cut_left, cut_middle

__all__ = ["ResultsWindow"]

#: Results that are fetched in one call, and calls for one news of the job.
_CHUNK, _CHUNKS = 1000, 20


def _when(ns):
    try:
        return "" if ns is None else i18n.fmt_datetime(datetime.datetime.fromtimestamp(ns / 1e9))
    except (OverflowError, OSError, ValueError):
        return ""


class ResultsWindow(Widget):
    """``finder`` is the ``core.find.Finder``, ``title`` what is searched for,
    ``entry`` the job on the board; ``pane`` the panel it was started from."""

    kind = "connav_found"
    stretch = "both"
    MENUS = ("found",)
    MIN = (30, 6)

    def __init__(self, app, finder, title, pane, away=()):
        super().__init__(0, 0, 76, 16, focusable=False, frame="none")
        self.app, self.finder, self.pane = app, finder, pane
        self.framed = False
        self.title, self.away = title, away
        self.entry = self.on_close = None
        self.rows = []
        self.sel = self.top = 0
        #: The numbers of the selected rows. A row keeps its number: new ones
        #: come behind the others.
        self.marks = set()
        self._drawing = None            # (mark or unmark, last row) while the right button is held
        self.closed = False

    # ---- the search ----------------------------------------------------------------
    @property
    def job(self):
        return self.entry.job

    @property
    def over(self):
        return self.entry.over

    @property
    def current(self):
        """The result under the cursor, or None."""
        return self.rows[self.sel] if self.sel < len(self.rows) else None

    def news(self):
        """The job has something to say."""
        for _chunk in range(_CHUNKS):
            more = self.finder.results(self.entry.id, len(self.rows), _CHUNK)
            if not more:
                break
            self.rows += more
        else:                           # let the screen be drawn between
            self.app.call_later(0, self.more)
        self.app.invalidate()

    def more(self):
        if not self.closed:
            self.news()

    def stop(self):
        """End the search; what it found stays."""
        if self.over:
            return False
        self.finder.jobs.cancel(self.entry.id)

    def locations(self):
        """The places of the selected rows, or of all when none is, each once."""
        return list(dict.fromkeys(row.location for n, row in enumerate(self.rows)
                                  if not self.marks or n in self.marks))

    # ---- the selection -------------------------------------------------------------
    def mark(self, first, last, on=True):
        """Select the rows from ``first`` to ``last``, or take that back."""
        rows = range(max(0, min(first, last)), min(len(self.rows) - 1, max(first, last)) + 1)
        (self.marks.update if on else self.marks.difference_update)(rows)
        self.app.invalidate()

    def toggle(self):
        """Insert: the row under the cursor, and one down."""
        self.mark(self.sel, self.sel, self.sel not in self.marks)
        self._move(self.sel + 1)

    def invert(self):
        self.marks = set(range(len(self.rows))) - self.marks
        self.app.invalidate()

    def names(self):
        """The names of the files, each once."""
        return list(dict.fromkeys(self._name(row) for row in self.rows))

    def _name(self, row):
        return self.app.core.loc_name(row.location) or row.location

    def mark_names(self, names, on):
        """Select the rows whose file has one of ``names``."""
        names = set(names)
        rows = [n for n, row in enumerate(self.rows) if self._name(row) in names]
        (self.marks.update if on else self.marks.difference_update)(rows)
        self.app.invalidate()

    # ---- the window ----------------------------------------------------------------
    def title_text(self):
        said = cut_middle(text.shown(self.title), 40)
        return said if not self.marks else "%s  [%s]" % (
            said, i18n.t("files.selected", n=i18n.fmt_number(len(self.marks))))

    def close(self):
        self.closed = True
        self.stop()
        self.app.desk_mode.remove(self)
        if self.on_close is not None:
            self.on_close(self)

    def state_text(self):
        """The last line: how far it is."""
        job = self.job
        said = [text.t("found.count", count=job.found),
                text.t("found.looked", count=job.files_done)]
        if job.found > len(self.rows) and self.over:
            said.insert(1, text.t("found.kept", count=len(self.rows)))
        if job.errors or job.skipped:
            said.append(text.t("found.left_out", count=job.errors + job.skipped))
        if not self.over:
            said.append(text.t("found.at", path=cut_left(text.shown(job.current or ""), 40)))
        elif job.state != "done":
            said.append(text.t("job.state." + job.state))
        return ", ".join(said)

    def _move(self, to):
        self.sel = max(0, min(to, len(self.rows) - 1))

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        bg = ROLES["bg"]
        scr.fill(x, y, w, h, " ", "text", bg)
        room = max(1, h - 2)
        self._move(self.sel)
        self.top = max(self.sel - room + 1, min(self.top, self.sel, max(0, len(self.rows) - room)),
                       0)
        if not self.rows:
            scr.text(x + 1, y, text.t("found.none" if self.over else "found.waiting"),
                     ROLES["muted"], bg, clip=w - 2)
        for n, row in enumerate(self.rows[self.top:self.top + room]):
            on, marked = self.top + n == self.sel, self.top + n in self.marks
            fg, back = ROLES["cursor" if focused else "cursor_idle"] if on else (
                ROLES["marked"] if marked else "text", bg)
            scr.fill(x, y + n, w, 1, " ", fg, back)
            self._draw_row(scr, x + 1, y + n, w - 2, row, fg, back, marked, on)
        if h > 2 and self.current is not None:
            scr.text(x + 1, y + h - 2, cut_left(text.shown(self.current.location), w - 2),
                     ROLES["status"], bg, clip=w - 2)
        if h > 1:
            scr.text(x + 1, y + h - 1, self.state_text(), ROLES["status"], bg, clip=w - 2,
                     ellipsis=True)

    def _draw_row(self, scr, x, y, w, row, fg, bg, marked=False, on=False):
        # as a panel draws a selected row, but that in a line of a text only the
        # match is bold: it has to stand out there too
        base = UNDERLINE if marked and on else 0
        if row.offset is None:          # an entry
            base |= BOLD if marked else 0
            size = "" if row.size is None else sizes.said(row.size)
            when = _when(row.mtime_ns)
            right = "%s  %s" % (size, when) if w > 60 else size
            wide = display_width(right)
            scr.text(x, y, cut_left(text.shown(row.location), w - wide - 1), fg, bg, base, clip=w)
            scr.text(x + w - wide, y, right, fg, bg, base, clip=wide)
            return
        name = cut_middle(text.shown(self.app.core.loc_name(row.location)), max(8, w // 3))
        head = "%s:%s  " % (name, "0x%x" % row.offset if row.line is None else row.line)
        scr.text(x, y, head, fg, bg, base, clip=w)
        at, room = x + display_width(head), w - display_width(head)
        if row.text is None or room < 4:
            return
        start, end = row.at, row.at + row.length
        before, found, after = (text.shown(part) for part in (
            row.text[:start].lstrip(), row.text[start:end], row.text[end:]))
        before = cut_left(before, max(room // 3, room - display_width(found + after)))
        for said, attr in ((before, 0), (found, BOLD), (after, 0)):
            left = room - (at - x - display_width(head))
            if left < 1:
                break
            scr.text(at, y, said, fg, bg, base | attr, clip=left, ellipsis=True)
            at += display_width(said)

    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        page = max(1, self.h - 3)
        shift = key.startswith("SHIFT_")
        to = {"UP": self.sel - 1, "DOWN": self.sel + 1, "PGUP": self.sel - page,
              "PGDN": self.sel + page, "HOME": 0, "END": len(self.rows)}.get(
                  key[6:] if shift else key)
        if to is None:
            return self.run_key_action(key, app)
        if shift and self.rows:
            # as in a panel: a row or a page stops before the row it comes to
            short = 0 if key in ("SHIFT_HOME", "SHIFT_END") else 1 if to < self.sel else -1
            self.mark(self.sel, to + short)
        self._move(to)
        app.invalidate()
        return True

    def on_click(self, app, lx, ly, btn=0):
        self._drawing = None
        if self.top + ly < len(self.rows) and ly < max(1, self.h - 2):
            self.sel = self.top + ly
            if btn == 2:
                on = self.sel not in self.marks
                self.mark(self.sel, self.sel, on)
                self._drawing = on, self.sel
            app.invalidate()

    def on_drag(self, app, lx, ly):
        """The right button draws over rows: they become what the first did."""
        if self._drawing is None or not self.rows:
            return
        on, last = self._drawing
        at = self.top + max(0, min(ly, max(1, self.h - 2) - 1))
        self._move(at)
        self.mark(last, self.sel, on)
        self._drawing = on, self.sel

    def on_release(self, app, lx, ly):
        self._drawing = None
        super().on_release(app, lx, ly)

    def on_wheel(self, d, app):
        self._move(self.sel + d)
        app.invalidate()
        return True
