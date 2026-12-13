"""
terminal.py: a real shell in a widget (Linux).

``console_ui.widgets_localterm.LocalTerminal`` runs ``$SHELL`` on a PTY in
this process: ``ptyproc`` starts it, ``vt.Vt`` keeps the screen, a
``TerminalView`` draws it, ``App.add_reader`` wakes the loop when the shell
prints. bash, vim and less run inside the page; Shift+PgUp and the wheel
scroll the history, the mouse selects (a program that asked for the mouse
gets it), a paste is bracketed when the program wants it.

The page exists on Linux and other POSIX systems only: ``PAGE`` is None on
Windows (no PTY), and the registry skips a module without a ``PAGE``.

Keys. The view takes every key while it has the focus, Esc included. Four
go on to the app: ``F1`` (help), ``F2`` (Home), ``F10`` (menus) and
``Ctrl+Q`` (quit).

Life of the shell. A live demo starts it on the first visit and keeps it
across visits and remounts (a language switch, a resize): it is the page's
``state``. A shell that exited is dropped when the page is left, so the
next visit starts a new one. A static or recording app (tests, snapshots,
the tour) starts nothing: the page shows a fixed screen of text through the
same view, so a run is the same every time. A shell that cannot start does
the same, with its error on the first row.
"""
import sys

from console_ui import i18n
from console_ui.vt import Vt
from console_ui.widgets_layout import Flex
from console_ui.widgets_localterm import LocalTerminal, VtSource
from console_ui.widgets_term import TerminalView

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line
from ..registry import PageInfo

__all__ = ["TerminalPage", "PASS_KEYS"]

#: Keys the view hands on to the app.
PASS_KEYS = ("F1", "F2", "F10", "CTRL_Q")


def _t(key, **kw):
    return i18n.t("demo.terminal." + key, **kw)


class TerminalPage(DemoPage):
    """A shell in a ``TerminalView``; see the module text."""

    title = "@demo.terminal.title"
    help = "@demo.terminal.help"
    min_size = (40, 10)

    root = head = view = None
    note = ""                   # why there is no live shell, when there is none

    # ---- the shell -----------------------------------------------------------
    def _shell(self, app):
        """The live ``LocalTerminal`` of this page, started if need be; None
        in a static or recording app and when it cannot start."""
        st = self.state
        term = st.get("term")
        if term is not None and term.status is None and not term.closed:
            return term
        if not app.live:
            return None
        try:
            term = LocalTerminal(app, None, 0, 0, 80, 24, on_exit=self._exited(app),
                                 history_limit=5000)
        except OSError as e:
            self.note = "%s: %s" % (type(e).__name__, e)
            return None
        term.view.pass_keys = PASS_KEYS
        st["term"] = term
        return term

    def _exited(self, app):
        def done(status):
            app.toast(_t("exited", status=status), "info", 4)
        return done

    def _fixed(self):
        """The view of a page without a shell: a screen of text."""
        vt = Vt(80, 24)
        text = self.note or _t("static")
        vt.feed(text.replace("\n", "\r\n"))
        view = TerminalView(0, 0, 10, 5, VtSource(vt), None)
        view.pass_keys = PASS_KEYS
        return view

    # ---- the page ------------------------------------------------------------
    def content(self, app):
        term = self._shell(app)
        self.view = term.view if term is not None else self._fixed()
        self.head = Line(self._head(term), role="textDim")
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr", 1],
                         children=[self.head, self.view, Line(_t("keys"), role="textMuted")])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def _head(self, term):
        if term is None:
            return _t("head.none")
        return _t("head.live", title=term.title or "$SHELL")

    def enter(self, app):
        nav.push_capture(app, self.view.capture)

    def leave(self, app):
        nav.pop_capture(app, self.view.capture)
        term = self.state.get("term")
        if term is not None and term.status is not None:
            term.close()
            self.state.pop("term", None)
        return True

    def tick(self, app, now):
        term = self.state.get("term")
        if term is None or self.head is None:
            return False
        text = self._head(term)
        if text != getattr(self, "_shown", None):
            object.__setattr__(self, "_shown", text)
            self.head.set_text(text)
            return True
        return False


#: No PTY on Windows: no page. The registry skips a module without PAGE.
PAGE = None if sys.platform == "win32" else PageInfo(
    "terminal", order=90, title="@demo.terminal.title", blurb="@demo.terminal.blurb",
    factory=TerminalPage,
    tags=("shell", "bash", "pty", "vt", "vim", "less", "emulator", "console"))
