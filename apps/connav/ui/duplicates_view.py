"""The files that are there twice: a header for each group, and its files below.

The rows stay in the engine and are read by the part that is shown. When the
search has ended a worker goes through them once (``outline``) and keeps where each
group begins, because a line of the window is a header or a file. The commands are
in ``features.duplicates``; the menu is "dup"."""
import collections

from console_ui.screen import BOLD, display_width
from console_ui.widgets_files import ROLES

from .. import text
from . import sizes
from .fit import cut_left
from .list_window import ListWindow, when_text

__all__ = ["DuplicatesWindow", "Group", "each", "outline"]

_CHUNK = 1000


class Group(collections.namedtuple("Group", "size files rows")):
    """The bytes of a file, how many files there are (two names of one count
    once), and how many rows."""
    __slots__ = ()

    @property
    def spare(self):
        return self.size * (self.files - 1)


def each(cmp, id):  # noqa: A002
    """All rows of a search, read in parts."""
    at = 0
    while True:
        found = cmp.duplicates(id, at, at + _CHUNK)
        yield from found
        if len(found) < _CHUNK:
            return
        at += _CHUNK


def outline(cmp, id):  # noqa: A002
    """``(starts, groups, linked)``: the first row of each group, the groups,
    and the numbers of the rows that share their file with another one of the
    group. On a worker."""
    starts, groups, linked = [], [], set()
    held = []

    def end():
        if held:
            count = collections.Counter(row.file for row in held)
            first = starts[-1]
            linked.update(first + n for n, row in enumerate(held) if count[row.file] > 1)
            groups.append(Group(held[0].size, len(count), len(held)))
            held.clear()

    for at, row in enumerate(each(cmp, id)):
        if held and held[0].group != row.group:
            end()
        if not held:
            starts.append(at)
        held.append(row)
    end()
    return starts, groups, linked


class DuplicatesWindow(ListWindow):
    kind = "connav_duplicates"
    MENUS = ("dup",)

    def __init__(self, app, cmp, title, pane, sides, away, proof):
        super().__init__(app, title)
        self.cmp, self.pane, self.proof = cmp, pane, proof
        self.sides, self.away = tuple(sides), tuple(away)
        self.HEAD = 1 if proof == "hash" else 0
        self.id = self.entry = self.info = self.lost = None
        self.starts, self.groups, self.linked = [], [], set()
        self.ready = False              # was ``outline`` through?

    def begin(self, entry):
        self.entry, self.id = entry, entry.id

    @property
    def over(self):
        return self.entry.over

    def news(self):
        """The job has something to say."""
        if self.closed:
            return
        self.app.invalidate()
        if self.over and self.info is None:
            try:
                self.info = self.cmp.duplicates_info(self.id)
            except self.app.core.EngineError as e:
                self.lost = e.code
                return
            self.app.work(outline, self.cmp, self.id, done=self._outlined)

    def _outlined(self, found):
        if not self.closed:
            self.starts, self.groups, self.linked = found
            self.ready = True
            self.count = sum(group.rows for group in self.groups) + len(self.groups)
            self.app.invalidate()

    # ---- lines and rows --------------------------------------------------------------
    def place(self, line):
        """``(group, row)`` of a line; the row is None for a header."""
        # the header of a group is at the row it begins with, and one line
        # further for each group before it
        group, end = 0, len(self.starts)
        while end - group > 1:
            middle = (group + end) // 2
            if self.starts[middle] + middle <= line:
                group = middle
            else:
                end = middle
        row = line - self.starts[group] - group - 1
        return group, None if row < 0 else self.starts[group] + row

    @property
    def current(self):
        """The file under the cursor, or None."""
        if self.sel >= self.count or self.lost:
            return None
        row = self.place(self.sel)[1]
        if row is None:
            return None
        try:
            found = self.cmp.duplicates(self.id, row, row + 1)
        except self.app.core.EngineError:
            return None
        return found[0] if found else None

    # ---- drawing ---------------------------------------------------------------------
    def draw_head(self, scr, x, y, w):
        if self.HEAD:
            scr.text(x, y, text.t("dup.only_sums"), "warning", ROLES["bg"], clip=w, ellipsis=True)

    def draw_lines(self, scr, x, y, w, room, focused):
        bg = ROLES["bg"]
        if not self.count:
            scr.text(x, y, text.t("dup.none" if self.ready else "dup.waiting"),
                     ROLES["muted"], bg, clip=w)
            return
        last = min(self.count, self.top + room)
        lines = [self.place(line) for line in range(self.top, last)]
        wanted = [row for _group, row in lines if row is not None]
        try:
            found = self.cmp.duplicates(self.id, wanted[0], wanted[-1] + 1) if wanted else []
        except self.app.core.EngineError as e:
            self.lost, self.count = e.code, 0
            return
        for n, (group, row) in enumerate(lines):
            on = self.top + n == self.sel
            fg, back = self.row_colours(scr, y + n, on, focused)
            if row is None:
                one = self.groups[group]
                scr.text(x, y + n, text.t("dup.group", size=sizes.said(one.size),
                                          count=one.files, spare=sizes.said(one.spare)),
                         fg if on else ROLES["header"], back, BOLD, clip=w, ellipsis=True)
                continue
            if row - wanted[0] >= len(found):
                continue
            one = found[row - wanted[0]]
            head = "  %d " % (one.place + 1) if len(self.sides) > 1 else "  "
            right = when_text(one.mtime_ns) if w > 60 else ""
            if row in self.linked:
                right = text.t("dup.linked") + "  " + right
            wide = display_width(right)
            scr.text(x, y + n, head + cut_left(text.shown(one.location),
                                               w - wide - len(head) - 1), fg, back, clip=w)
            scr.text(x + w - wide, y + n, right, fg, back, clip=wide)

    def draw_foot(self, scr, x, y, w):
        bg = ROLES["bg"]
        for n, side in enumerate(self.sides):
            head = "%d: " % (n + 1) if len(self.sides) > 1 else ""
            scr.text(x, y + n, head + cut_left(text.shown(side), w - len(head)), ROLES["status"],
                     bg, clip=w)
        scr.text(x, y + 2, self.state_text(), ROLES["status"], bg, clip=w, ellipsis=True)

    def state_text(self):
        job, info = self.entry.job, self.info
        if self.lost:
            return text.t("cmp.lost")
        if self.waiting is not None:
            return text.t("list.waiting")
        if not self.over:
            return text.t("dup.running", count=job.files_done,
                          path=cut_left(text.shown(job.current or ""), 40))
        said = []
        if job.error is not None:
            said.append(text.error(job.error.code, None, job.error.reason))
        elif job.state != "done":
            said.append(text.t("job.state." + job.state))
        if info is not None:
            said += [text.t("dup.count", count=info.groups),
                     text.t("dup.spare", bytes=sizes.said(info.spare)),
                     text.t("dup.files", count=info.files)]
        if job.errors or job.skipped:
            said.append(text.t("found.left_out", count=job.errors + job.skipped))
        return ", ".join(said)

    # ---- the end ---------------------------------------------------------------------
    def stop(self):
        if self.over:
            return False
        self.cmp.jobs.cancel(self.entry.id)

    def close(self):
        if not self.over and not self.app.ask_yes(
                text.t("job.kind.duplicates"), text.t("dup.close"), until=lambda: self.over) \
                and not self.over:
            return
        self.stop()
        self.gone()
