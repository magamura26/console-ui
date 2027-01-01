"""The progress box of a job, and the figures in it.

``Meter`` makes the figures out of what the engine reports of a job: how far
the file in hand and the whole job are, how fast it goes, how long it still
takes. It is fed at every read of the job and asks no file system. ``JobBox``
draws it, in three blocks: the file, the total, the time.

The bytes and the size of the file in hand, its target and whether the total
can still grow are what the engine says (``core.jobs.Job``).
"""
import collections

from console_ui import i18n
from console_ui.dialogs import ProgressDialog
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text
from ..core import jobs as _jobs
from . import sizes
from .fit import cut_path

__all__ = ["JobBox", "Meter", "clock_text"]

#: Seconds the speed is the average of.
SPEED_OVER = 5.0
#: Seconds a job works before a speed is told.
SPEED_FROM = 1.0
#: The least seconds between two samples that are kept for the speed.
SAMPLE = 0.25
#: Seconds in which the remaining time follows about 60 % of a change.
EASE = 5.0
#: What is shown for a time that is not known.
NO_TIME = "--:--:--"
#: The columns of the box, where the screen has them.
WIDE = 100
#: The columns a number of bytes may take in the box.
_BYTES = 26

#: Jobs that write files: their box has a target and a bar for the file.
_WRITES = ("copy", "move", "pack", "sync")
#: Jobs told by their files alone.
_FILES = ("delete", "mkdir", "link", "attrs", "rename")
#: Jobs that count first.
_COUNTS = _WRITES + ("delete", "checksum")


def clock_text(seconds):
    """``seconds`` as "00:00:21"; the hours grow as they have to, from 100 000
    on it is ">99999 h". None is a time that is not known."""
    if seconds is None:
        return NO_TIME
    seconds = int(seconds)
    hours = seconds // 3600
    if hours > 99999:
        return ">99999 h"
    return "%02d:%02d:%02d" % (hours, seconds // 60 % 60, seconds % 60)


def _part(done, total):
    return min(1.0, max(0.0, done / total)) if total else None


class Meter:
    """The figures of one job.

    ``sources``  what the job works on; for a "sync" the sides it writes to
    ``clock``    ``fn() -> seconds``, one that never goes back"""

    def __init__(self, core, clock, kind, sources, destination=None, trash=True):
        self.core, self.clock, self.kind = core, clock, kind
        self.sources, self.destination = tuple(sources), destination
        self.trash = trash
        self.job = None
        self.started = clock()
        self.removes = False            # a sync: does it delete the file in hand?
        self._samples = collections.deque()     # (when, bytes, files), the oldest first
        self._end = self._eased = self._of = None
        self.unpacks = kind == "copy" and bool(self.sources) and \
            core.loc_archive_parts(self.sources[0]) is not None

    # ---- what the engine says ----------------------------------------------------------
    def feed(self, job):
        """``job`` as it was read just now."""
        now, was, self.job = self.clock(), self.job, job
        if self.kind == "sync" and (was is None or job.current != was.current):
            self.removes = self._goes(job.current)
        if job.state != "running":
            self._samples.clear()       # a rest is no slow work
            self._end = None
            return
        kept = self._samples
        if kept and (job.bytes_done < kept[-1][1] or job.files_done < kept[-1][2]):
            kept.clear()                # a file is begun again
        if not kept or now - kept[-1][0] >= SAMPLE:
            kept.append((now, job.bytes_done, job.files_done))
        while len(kept) > 1 and kept[1][0] <= now - SPEED_OVER:
            kept.popleft()

    def _goes(self, current):
        """Does a sync delete ``current``? It does when that is on the only side
        the sync writes to."""
        at = (current or None) if len(self.sources) == 1 else None
        while at is not None and at != self.sources[0]:
            at = self.core.loc_parent(at)
        return at is not None

    # ---- the figures -------------------------------------------------------------------
    @property
    def files_only(self):
        return self.kind in _FILES

    @property
    def counting(self):
        """Can the total of the job still grow?"""
        job = self.job
        return job is not None and self.kind in _COUNTS and \
            (job.files_total is None or job.counting)

    def totals(self):
        """``(files done, files, bytes done, bytes)``; of a job that still
        counts what it has counted so far. None: not known."""
        job = self.job
        return job.files_done, job.files_total, job.bytes_done, job.bytes_total

    def _measure(self):
        """``(done, total, by bytes?)``: what the bar and the times go by."""
        files, all_files, size, all_size = self.totals()
        if all_size and not self.files_only:
            return size, all_size, True
        return files, all_files, False

    @property
    def fraction(self):
        """How far the whole job is, 0.0 to 1.0, or None."""
        if self.job is None or self.counting:
            return None
        return _part(*self._measure()[:2])

    @property
    def file(self):
        """How far the file in hand is, or None: no file is in hand, or its
        size is not known."""
        job = self.job
        if job.file_done is None:
            return None
        return 1.0 if job.file_done == job.file_total else _part(job.file_done, job.file_total)

    def _rate(self, n):
        """What is done in a second, of the n-th figure of a sample; None
        while there is too little to tell."""
        job = self.job
        if job is None or job.state != "running":
            return 0.0
        now = self.clock()
        since = None
        for one in self._samples:       # (at most ``SPEED_OVER / SAMPLE`` and one)
            if since is None or one[0] <= now - SPEED_OVER:
                since = one
        if since is None or now - since[0] < SPEED_FROM:
            return None
        return max(0, (job.bytes_done, job.files_done)[n - 1] - since[n]) / (now - since[0])

    @property
    def speed(self):
        """Bytes a second over the last seconds; None at the beginning."""
        return self._rate(1)

    @property
    def passed(self):
        """Seconds since the job was started, rests and questions included."""
        return max(0.0, self.clock() - self.started)

    @property
    def left(self):
        """Seconds until the job is done, or None. What the speed says is
        followed slowly, so that the time counts down and does not jump."""
        rate = total = None
        if self.job is not None and not self.counting:
            done, total, by_bytes = self._measure()
            rate = self._rate(1 if by_bytes else 2)
        if not rate or not total:
            self._end = None
            return None
        now = self.clock()
        said = now + max(0, total - done) / rate
        if self._end is None or total != self._of:
            self._end = said
        else:
            passed = now - self._eased
            self._end += (said - self._end) * passed / (passed + EASE)
        self._eased, self._of = now, total
        # (rounded up)
        return max(1 if total > done else 0, -int((now - self._end) // 1))

    # ---- in words ------------------------------------------------------------------------
    def doing(self):
        """What is done now, or why nothing is."""
        state = self.job.state
        if state != "running":
            return _jobs.state_text(state)
        if self.kind == "delete":
            return text.t("job.now.trash" if self.trash else "job.now.delete")
        if self.kind == "sync":
            return text.t("job.now.delete" if self.removes else "job.now.copy")
        if self.kind in _WRITES:
            return text.t("job.now." + ("unpack" if self.unpacks else self.kind))
        return _jobs.kind_text(self.kind)

    def source(self):
        """The entry in hand; before the first one the only source, or the
        folder of the sources."""
        if self.job.current or not self.sources or self.kind == "sync":
            return self.job.current or ""
        return self.sources[0] if len(self.sources) == 1 else \
            self.core.loc_parent(self.sources[0]) or ""

    def target(self):
        """Where the entry in hand goes; before its name there is settled, the
        folder everything goes to. (An answer can have given an archive another
        name: that one is known from the engine alone.)"""
        job = self.job
        if job.target or job.current and self.kind == "pack":
            return job.target
        return self.destination or ""

    def speed_text(self):
        speed = None if self.files_only else self.speed
        return "" if speed is None else i18n.t("dialog.rate", size=sizes.said(int(speed)))

    def row(self, wide=True):
        """The figures for a row of a list; ``wide``: speed and time too."""
        fraction, said = self.fraction, []
        if fraction is not None:
            said.append("%3d%%" % int(fraction * 100))
        if wide and self.job.state == "running":
            said.append(self.speed_text())
            left = self.left
            said.append("" if left is None else clock_text(left))
        return "  ".join(s for s in said if s)


class JobBox(ProgressDialog):
    """The box of ``console_ui.dialogs.ProgressDialog`` with its buttons and
    its keys, drawn in blocks out of a ``Meter``."""

    #: Seconds between two frames while the job says nothing: the time goes on.
    TICK = 1.0

    def __init__(self, app, title, meter, *calls):
        super().__init__(app, title, *calls)
        self.meter = meter
        self._ticks = None

    def show(self):
        super().show()
        if self.shown and self._ticks is None:
            self._ticks = self.app.call_every(self.TICK, self.app.invalidate)

    def _detach(self):
        ticks, self._ticks = self._ticks, None
        if ticks is not None:
            ticks.cancel()
        super()._detach()

    def news(self):
        """The job was read again."""
        self._keep_on_top()
        self.app.invalidate()

    # ---- the rows ----------------------------------------------------------------------
    def parts(self, room):
        """The rows between the frame and the buttons, by name; ``room`` is how
        many there may be. The kind of the job alone decides: the box does not
        change its shape while the job works."""
        kind = self.meter.kind
        rows = ["doing", "source"]
        if kind in _WRITES:
            rows += ["to", "target"]
        if not self.meter.files_only:
            rows.append("file")
        rows += ["line_total", "files"]
        if not self.meter.files_only:
            rows.append("bytes")
        rows += ["total", "line", "times", "blank"]
        for less in ("blank", "to", "line", "doing", "line_total", "target", "file", "bytes",
                     "files", "times", "source", "total"):
            if len(rows) > room and less in rows:
                rows.remove(less)
        return rows

    def _rect(self, scr):
        """Inside the page, as the box of the library: never under the menu or
        the row of keys."""
        _px, py, _pw, ph = self.app.page_rect()
        if ph < 3:
            py, ph = 0, scr.rows
        w = min(WIDE, max(20, scr.cols - 4), scr.cols)
        x, y, w, h = self.win.rect(scr, w, min(ph, len(self.parts(max(0, ph - 3))) + 3))
        return x, max(py, min(y, py + ph - h)), w, h

    def draw(self, scr, t, app, focused):
        if (self.w, self.h) != (scr.cols, scr.rows):
            self.w, self.h = scr.cols, scr.rows
        x, y, w, h = self._rect(scr)
        look = {slot: part(app.palette, "dialog", slot) for slot in (
            "bg", "fg", "dim", "accent", "border", "divider", "titleFg", "titleBg")}
        bg = look["bg"]
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, look["border"], bg, "single")
        scr.text_center(x, y, w, " %s " % self.title, look["titleFg"], look["titleBg"], BOLD,
                        clip=w - 4, ellipsis=True)
        meter, left, room = self.meter, x + 2, max(0, w - 4)
        if meter.job is not None and room:
            for n, name in enumerate(self.parts(h - 3), y + 1):
                if name in ("line", "line_total"):
                    scr.box_divider(x, n, w, look["divider"], bg)
                    if name == "line_total":
                        scr.text_center(x, n, w, " %s " % text.t("job.box.total"), look["fg"],
                                        bg, clip=w - 4)
                elif name != "blank":
                    getattr(self, "_draw_" + name)(scr, left, n, room, look)
        self._draw_buttons(scr, x, y + h - 2, w)

    def _draw_doing(self, scr, x, y, w, look):
        scr.text(x, y, self.meter.doing(), look["dim"], look["bg"], clip=w, ellipsis=True)

    def _draw_source(self, scr, x, y, w, look):
        self._draw_path(scr, x, y, w, look, self.meter.source())

    def _draw_to(self, scr, x, y, w, look):
        if not self.meter.removes:
            scr.text(x, y, text.t("job.box.to"), look["dim"], look["bg"], clip=w, ellipsis=True)

    def _draw_target(self, scr, x, y, w, look):
        self._draw_path(scr, x, y, w, look, self.meter.target())

    def _draw_path(self, scr, x, y, w, look, at):
        scr.text(x, y, cut_path(text.shown(at), w), look["fg"], look["bg"], clip=w)

    def _draw_file(self, scr, x, y, w, look):
        self._draw_bar(scr, x, y, w, look, self.meter.file, "")

    def _draw_total(self, scr, x, y, w, look):
        self._draw_bar(scr, x, y, w, look, self.meter.fraction,
                       text.t("job.box.counting") if self.meter.counting
                       and self.meter.job.state != "queued" else "")

    def _draw_bar(self, scr, x, y, w, look, fraction, word):
        """A bar with its percentage; ``word`` stands there when that is not
        known."""
        said = word if fraction is None else "%d%%" % int(fraction * 100)
        n = max(1, w - 1 - max(4, display_width(said)))
        full = int((fraction or 0.0) * n)
        scr.text(x, y, "\u2588" * full + "\u2591" * (n - full), look["accent"], look["bg"], clip=w)
        self._draw_right(scr, x, y, w, said, look["dim"], look["bg"])

    def _draw_files(self, scr, x, y, w, look):
        done, total = self.meter.totals()[:2]
        self._draw_count(scr, x, y, w, look, "job.box.files", i18n.fmt_number(done),
                         None if total is None else i18n.fmt_number(total))

    def _draw_bytes(self, scr, x, y, w, look):
        done, total = self.meter.totals()[2:]
        self._draw_count(scr, x, y, w, look, "job.box.bytes", sizes.cell(done, _BYTES),
                         None if total is None else sizes.cell(total, _BYTES))

    def _draw_count(self, scr, x, y, w, look, key, done, total):
        if total is not None:
            # what is counted so far is not all
            done += " / " + total + ("\u2026" if self.meter.counting else "")
        scr.text(x, y, text.t(key), look["dim"], look["bg"], clip=w)
        self._draw_right(scr, x, y, w, done, look["fg"], look["bg"])

    def _draw_times(self, scr, x, y, w, look):
        meter, fg, bg = self.meter, look["fg"], look["bg"]
        passed = text.t("job.box.time", time=clock_text(meter.passed))
        left = text.t("job.box.left", time=clock_text(meter.left))
        speed = meter.speed_text()
        a, b, c = (display_width(said) for said in (passed, left, speed))
        at = max(a + 2, (w - b) // 2)
        scr.text(x, y, passed, fg, bg, clip=w)
        if at + b <= w:                 # (a small screen shows the first of the three)
            scr.text(x + at, y, left, fg, bg)
            if at + b + 2 + c <= w:
                self._draw_right(scr, x, y, w, speed, fg, bg)

    def _draw_right(self, scr, x, y, w, said, fg, bg):
        wide = min(w, display_width(said))
        scr.text(x + w - wide, y, said, fg, bg, clip=wide)

    def _draw_buttons(self, scr, x, y, w):
        pal = self.app.palette
        for x0, _x1, i, said in self._button_row(x, w):
            on = i == self.sel
            scr.text(x0, y, said, part(pal, "button", "focusFg" if on else "fg"),
                     part(pal, "button", "focusBg" if on else "bg"), BOLD if on else 0,
                     clip=max(0, x + w - 1 - x0))
