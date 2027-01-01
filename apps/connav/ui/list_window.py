"""A window with a long list that the engine keeps and that is read by the part
that is shown: what the window of a compare and that of the duplicates share.

While a look, a plan or another answer is on its way (``wait``) no key but
Escape does anything: a key typed then was meant for what the user saw, and may
not act on a row that is there by then."""
import datetime

from console_ui import i18n
from console_ui.widgets import Widget
from console_ui.widgets_files import ROLES

from .. import text
from .fit import cut_middle

__all__ = ["ListWindow", "when_text"]


def when_text(ns):
    """A time of the engine as the user writes it, "" for none."""
    try:
        return "" if ns is None else i18n.fmt_datetime(datetime.datetime.fromtimestamp(ns / 1e9))
    except (OverflowError, OSError, ValueError):
        return ""


class ListWindow(Widget):
    """``count`` lines, ``sel`` the one under the cursor, ``top`` the first
    one on the screen. ``HEAD`` and ``FOOT`` rows stand above and below."""

    stretch = "both"
    MIN = (40, 9)
    HEAD, FOOT = 1, 3

    def __init__(self, app, title):
        super().__init__(0, 0, 78, 18, focusable=False, frame="none")
        self.app, self.title = app, title
        self.framed = False
        self.count = self.sel = self.top = 0
        self.waiting = None             # what is on its way (``wait``)
        self.closed = False
        self.on_close = None
        self.touched = False            # did the user move the cursor?

    def title_text(self):
        return cut_middle(text.shown(self.title), 40)

    # ---- waiting for an answer -------------------------------------------------------
    def wait(self):
        """An answer is on its way; what it is known by."""
        self.waiting = object()
        self.app.invalidate()
        return self.waiting

    def arrived(self, token):
        """The answer ``token`` is there: may it go on? Not when the user has
        given it up or has gone somewhere else."""
        if self.waiting is not token:
            return False
        self.waiting = None
        self.app.invalidate()
        if self.closed:
            return False
        if self.app.front is not self or self.app.overlay is not None:
            self.app.say(text.t("list.late"), "warning")
            return False
        return True

    # ---- the cursor ------------------------------------------------------------------
    @property
    def room(self):
        return max(1, self.h - self.HEAD - self.FOOT)

    def move(self, to):
        self.sel = max(0, min(to, self.count - 1))
        self.touched = True
        self.moved()
        self.app.invalidate()

    def moved(self):
        """The cursor is on another line."""

    def fit(self):
        """Keep the cursor on the screen."""
        self.sel = max(0, min(self.sel, self.count - 1))
        room = self.room
        self.top = max(self.sel - room + 1, 0,
                       min(self.top, self.sel, max(0, self.count - room)))

    # ---- drawing ---------------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        scr.fill(x, y, w, h, " ", "text", ROLES["bg"])
        if h <= self.HEAD + self.FOOT:
            return
        self.fit()
        self.draw_head(scr, x + 1, y, w - 2)
        self.draw_lines(scr, x + 1, y + self.HEAD, w - 2, self.room, focused)
        self.draw_foot(scr, x + 1, y + h - self.FOOT, w - 2)

    def row_colours(self, scr, y, on, focused):
        """Fill the row ``y`` and give its colours."""
        fg, bg = ROLES["cursor" if focused else "cursor_idle"] if on else ("text", ROLES["bg"])
        scr.fill(self.x, y, self.w, 1, " ", fg, bg)
        return fg, bg

    # ---- keys and the mouse -----------------------------------------------------------
    def on_key(self, key, app):
        if app.keymap.pending:
            return False                # the app finishes the chord
        if self.waiting is not None:
            if key == "ESCAPE":
                self.waiting = None
                app.say(text.t("list.given_up"))
            return True
        page = max(1, self.room - 1)
        to = {"UP": self.sel - 1, "DOWN": self.sel + 1, "PGUP": self.sel - page,
              "PGDN": self.sel + page, "HOME": 0, "END": self.count}.get(key)
        if to is None:
            return self.run_key_action(key, app)
        self.move(to)
        return True

    def on_click(self, app, lx, ly, btn=0):
        at = self.top + ly - self.HEAD
        if self.waiting is None and 0 <= ly - self.HEAD < self.room and at < self.count:
            self.move(at)

    def on_wheel(self, d, app):
        if self.waiting is None:
            self.move(self.sel + d)
        return True

    # ---- the end ---------------------------------------------------------------------
    def gone(self):
        """Take the window away and tell its owner."""
        if self.closed:
            return
        self.closed, self.waiting = True, None
        self.app.desk_mode.remove(self)
        if self.on_close is not None:
            self.on_close(self)
