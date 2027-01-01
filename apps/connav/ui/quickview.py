"""The quick view (Ctrl+Q): what is under the cursor, in the place of the
passive panel (``QuickView``) or, in desk mode, in a window (``QuickWindow``).

One ``DocumentPane`` of ConVU is made for the first file and used for every
later one. The cursor has to rest for ``DELAY`` seconds before a file is
opened, so holding a key down opens nothing. A file is read through the
engine, on a thread of its own (``EngineSource``), so nothing here waits, and
no file is held open between two reads.

A picture is drawn with quarter characters, whatever mode the viewer has, and a
GIF as its first frame: the page changes with every step of the cursor. It is
read and decoded as in the viewer, beside the loop, and given up when the cursor
goes on.

Nobody pressed a key for what is shown here. So a link is shown as a link, by
its row in the panel, and not read through, and what is in a panel that is not
open is not looked at. A folder is counted by a job of the engine, which
follows no link; the job stops when the cursor goes on.

Before a job writes, moves or removes the file, and before another program
gets it, ``release`` lets it go; when the job has ended it is shown again.
"""
from console_ui import i18n
from console_ui.bytesource import BytesSource
from console_ui.screen import BOLD, display_width
from console_ui.widgets import Widget, paint, place
from console_ui.widgets_files import PENDING, ROLES

from .. import text
from .._convu import embed
from ..core import engine as _engine
from ..core import places
from . import sizes
from .fit import cut_left, cut_middle, wrapped
from .jobs_view import meets

__all__ = ["QuickView", "QuickWindow"]


class QuickView(Widget):
    kind = "connav_quickview"
    stretch = "both"

    #: The panel it covers forgets the sizes of folders that were counted.
    ENDS_SIZES = True
    #: Seconds the cursor rests before a file is opened.
    DELAY = 0.12

    def __init__(self, app):
        super().__init__(0, 0, 20, 8, focusable=False, frame="none")
        self.app = app
        self.pane = None                # the ``DocumentPane``, from the first file on
        self.source = None              # the ``EngineSource`` of the file shown, or None
        self.location = None            # what is shown, or None
        self._key = None                # the row the cursor was on at the last frame
        self._timer = None
        self._count = None              # the job that counts a folder
        self._lines = []                # what is said in the place of a file
        self._released = False
        self._closed = False
        app.pump.subscribe("job", self._job)

    # ---- what is under the cursor -----------------------------------------------------
    def followed(self):
        """The pane whose cursor it follows, or None: it stays as it is."""
        return self.app.pane

    def _row(self):
        """What to show, as a key that changes with it: ``(location of the
        folder, row, the links on the way there)``, or None for nothing."""
        pane = self.followed()
        if pane is None or pane.held:
            return None
        row = pane.list.current()
        if row is None or row is PENDING:
            return None
        return pane.location, tuple(row[:5]), pane.away

    def _follow(self):
        """Look where the cursor is; called for every frame."""
        key = self._row()
        if self.followed() is None or key == self._key:
            return                      # the keys are elsewhere: it stays as it is
        self._key = key
        self._stop_timer()
        self._timer = self.app.call_later(self.DELAY, self._show)

    def _stop_timer(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _show(self):
        """The cursor rests: show the row."""
        self._timer = None
        if self._closed:
            return
        self._stop_count()
        self._released = False
        key, core = self._key, self.app.core
        self.location, self._lines = None, []
        if key is None:
            self._empty()
            return
        folder, row, away = key
        flags = row[4] or 0
        if flags & places.PARENT:
            self._empty()
            return
        try:
            at = core.loc_join(folder, row[0])
        except (core.EngineError, UnicodeError) as e:
            self._empty([text.error(getattr(e, "code", "invalid-name"))])
            return
        self.location = at
        if self.app.board.touching(at):
            self._released = True       # it is shown when the job has ended
            self._empty([text.t("quick.job")])
        elif flags & places.LINK:
            said = [text.t("quick.link.folder" if flags & places.DIR else
                           "quick.link" if core.loc_archive_parts(at) is None else
                           "quick.link.member")]
            self._empty(said)
            self.app.work(places.held, self.app.engine, core, at, away,
                          done=lambda held: self._told(key, said, held))
        elif flags & places.DIR:
            self._empty([text.t("quick.counting")])
            self._start_count(at, away)
        else:
            self._open(at, row[0], away)

    def _told(self, key, said, held):
        """What the link under the cursor holds."""
        if key == self._key and self.source is None and held is not None and not self._closed:
            self._empty(said + [text.t("quick.link.text", target=text.shown(held))])

    # ---- a file -------------------------------------------------------------------------
    def _open(self, at, name, away):
        source = _engine.EngineSource(at, engine=self.app.engine, away=away)
        source.subscribe(self._news)
        try:
            self._put(embed.DocumentSession.from_source(source, name, owns_source=True))
        except Exception:  # noqa: BLE001  (the owner of a source closes it, whatever happened)
            source.close()
            raise
        self.source = source

    def _put(self, session):
        """Give the one pane another document; the one before is closed, and
        its source with it."""
        if self.pane is None:
            self.pane = embed.DocumentPane(session, embed.DocumentHost(self.app),
                                           features=("viewer",), boxed=False, pictures="quad")
        else:
            self.pane.show(session)
        self.app.invalidate()

    def _empty(self, lines=()):
        """Show ``lines`` and no file."""
        self._lines, self.source = list(lines), None
        if self.pane is not None:
            self._put(embed.DocumentSession.from_source(BytesSource(b""), "", owns_source=True))
        self.app.invalidate()

    def _news(self, source, _what):
        """The bytes or an error of the source are there. On its thread."""
        self.app.post(self._look_at, source)

    def _look_at(self, source):
        """Draw what came."""
        if source is self.source:
            if source.error_code == "changed" or source.grown:
                # another file has the name, or this one has more in it: show that
                self._released = True
                self.again()
                return
            self._refused(source.error_code)
        self.app.invalidate()

    def _refused(self, code):
        """A link on the way that changed is the business of the panels that
        show the folder: they name it only, then."""
        for pane in list(self.app.panes) if self._key else ():
            if pane.location == self._key[0]:
                pane.refused(code, False)

    # ---- a folder ------------------------------------------------------------------------
    def _start_count(self, at, away):
        core = self.app.core
        try:
            self._count = self.app.board.jobs.submit("size", [at], errors="skip",
                                                     away=away)
        except (core.EngineError, UnicodeError, ValueError) as e:
            self._lines = [text.error(getattr(e, "code", "invalid-name"))]
            return
        self.app.pump.kick()

    def _stop_count(self):
        id, self._count = self._count, None  # noqa: A001
        if id is not None:
            jobs = self.app.board.jobs
            jobs.cancel(id)
            jobs.forget(id)             # when it ends

    def _job(self, _kind, id, *_rest):  # noqa: A002
        if id != self._count:
            return
        jobs = self.app.board.jobs
        job = jobs.get(id)
        if job is None:
            self._count = None
            return
        files, folders, size = job.files_done, None, job.bytes_done
        if job.ended:
            found, log = jobs.results(id) or [], jobs.whole_log(id)
            self._stop_count()
            if not found:
                code = job.error.code if job.error else next(
                    (line.code for line in log if line.kind != "note"), "io")
                self._lines = [text.error(code)]
                self._refused(code)
                self.app.invalidate()
                return
            _at, files, folders, size = found[0]
        self._lines = [] if job.ended else [text.t("quick.counting")]
        self._lines.append("%s  %s" % (text.t("info.files"), i18n.fmt_number(files)))
        if folders is not None:
            self._lines.append("%s  %s" % (text.t("info.folders"), i18n.fmt_number(folders)))
        self._lines.append("%s  %s" % (text.t("info.size"), sizes.said(size)))
        if job.ended and job.errors:
            self._lines.append(text.t("quick.left_out", count=job.errors))
        self.app.invalidate()

    # ---- letting go -------------------------------------------------------------------------
    def release(self, location=None):
        """Let go of the file when it is ``location`` (None: whatever it is);
        the page stays."""
        if self.source is not None and location in (None, self.location):
            self.pane.release()
            self.source.close()
            self._released = True

    def before(self, touches):
        """A job starts that writes, moves or removes ``touches``."""
        if self.location is not None and meets(self.app.core, touches, self.location):
            self.release()
            if self._count is not None:
                self._stop_count()
                self._released = True

    def again(self, location=None):
        """Show the row again: a job, or the program that had the file, has
        ended."""
        if self._released and location in (None, self.location):
            self._released = False
            self._key = None
            self.app.invalidate()

    def close(self):
        """The panel goes away: close the file and the job."""
        if self._closed:
            return
        self._closed = True
        self._stop_timer()
        self._stop_count()
        self.app.pump.unsubscribe("job", self._job)
        if self.pane is not None:
            self.pane.dispose(discard=True)
        self.source = None

    def shown_name(self):
        """The name of what is shown, safe to draw; "" for nothing."""
        return "" if self.location is None else \
            text.shown(places.own_name(self.app.core, self.location))

    # ---- the widget ------------------------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 4 or h < 3:
            return
        self._follow()
        bg, frame = ROLES["bg"], ROLES["frame"]
        scr.box(x, y, w, h, frame, bg, "double")
        name, title = self.shown_name(), " %s " % text.t("quick.title")
        if name:
            title = " %s " % cut_left(name, max(4, w - 6))
        scr.text_center(x, y, w, title, ROLES["title"], bg, BOLD, clip=w - 2)
        self._page(scr, t, app, x + 1, y + 1, w - 2, h - 2)

    def _page(self, scr, t, app, x, y, w, h):
        """The file, or what is said in its place, in these cells."""
        source = self.source
        lines = self._lines
        if source is not None and source.error and not source.opened:
            lines = [source.error[1]]   # it could not be opened: nothing to draw a page of
        elif source is not None:
            pane = self.pane
            if (pane.x, pane.y, pane.w, pane.h) != (x, y, w, h):
                place(pane, x, y, w, h)
                pane.layout()
            paint(pane, scr, t, app, False)
            return
        at = y
        for line in lines:
            for part in wrapped(text.shown(line), max(8, w - 2)):
                if at < y + h:
                    scr.text(x + 1, at, part, "text", ROLES["bg"],
                             clip=min(w - 2, display_width(part)))
                at += 1

    def on_wheel(self, d, app):
        return bool(self.source is not None and self.pane.on_wheel(d, app))


class QuickWindow(QuickView):
    """The quick view of desk mode: a window that follows the pane that had the
    keys last. It opens beside that pane and leaves it the keys
    (``DeskMode.add_beside``). In front it scrolls with the keys of a page;
    the key of the quick view and Escape close it. It is no part of a layout,
    and it goes when desk mode ends."""

    MENUS = ()
    MIN = (24, 6)
    DESK_ONLY = True
    framed = False
    #: Keys for the page while the window is in front.
    SCROLLS = frozenset(("UP", "DOWN", "LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END"))
    #: Columns of the title: the taskbar leaves out what does not fit.
    TITLE = 28

    def followed(self):
        pane = self.app.desk_mode.active
        return pane if pane in self.app.panes else None

    def title_text(self):
        name, title = self.shown_name(), text.t("quick.title")
        return cut_middle("%s: %s" % (title, name), self.TITLE) if name else title

    def close(self):
        super().close()
        self.app.desk_mode.remove(self)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 4 or h < 1:
            return
        self._follow()
        scr.fill(x, y, w, h, " ", "text", ROLES["bg"])
        self._page(scr, t, app, x, y, w, h)

    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        if key == "ESCAPE" or key in app.action_keys("pane.quick"):
            self.close()
            return True
        if key in self.SCROLLS and self.source is not None:
            self.pane.session.widget.on_key(key, app)
            app.invalidate()
            return True
        return self.run_key_action(key, app)
