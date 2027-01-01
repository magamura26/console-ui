"""Commands and a shell on the server of a site.

``app.remote_shells.run(line, pane, back)`` runs a line of the command line on
the server of the site ``pane`` shows, in the folder of the panel; the command
"Remote shell" opens a shell of the user there. Both are an ``ssh`` of their
own in a terminal, started from an argument list (``core.remote``,
``Remote.terminal``), for the entry the session of the site was opened with.
ConNAV reads the line for nothing and adds nothing to it: the shell of the user
on the server reads it as he typed it.

Where they are shown: the output of a line is behind the panels, as that of the
local shell is, and Ctrl+O on a panel of the site shows it. There is one such
place. While a program runs there no other line is taken, and the message names
the key. The remote shell is there too, or in a window of its own in desk mode.
After the program has ended its output stays until Enter or Escape, or until
the next line.

What ssh asks is a dialog, as while a site connects (``features.sessions``,
``Sessions.asked``): the terminal belongs to the program on the server, and a
question of the server in it could not be told from one of ssh. A saved
password and a saved passphrase of this entry are given without a dialog, each
once. What is typed for these is never saved. Cancel ends that ssh, and its place
goes; it is not told that there is no answer, since it would send an empty one to
the server, which counts as a sign-in that failed. Where the helper program
is not there, or ssh is older than 8.5, ssh asks in its terminal by itself.
The title of the dialog says that it is the command line or the remote shell
that asks, so it is not taken for a question of the file session.

A saved password that was not taken is not given again (``_judge``): each line
is a sign-in of its own, and five of them with a wrong password can lock an
account. When ssh ends with 255, its own code for "no connection", after it got
the saved password, or asked for it a second time, the user is asked from then
on, until the site is connected anew or he has typed the saved one himself and
it worked. (A line that itself ends with 255 looks the same from here; then he
types a password once more than needed.)

The end: a program that runs is asked about before its window closes, before
the site is disconnected, before ConNAV ends, and when no panel (no tab of one)
shows the site any more: the user goes back, or it is ended. The local ssh ends
then, and the server takes the terminal from what ran there. The channel for
the questions goes only after the process is gone (``_let_go``), so that nobody
can have its name before. When a program has ended, the panels of its site read
their folders again.
"""
import os
import threading
import time

from console_ui.dialogs import buttons_box
from console_ui.widgets_window import Window

from .. import text
from ..core import places, programs
from ..ui.ask_rows import ask_rows
from ..ui.fit import cut_middle, wrapped
from ..ui.shellview import RemoteSession, RemoteWindow, WaitingView
from ._console import LAST, Runner, line_why, typed_in

__all__ = ["RemoteRunner", "RemoteShells", "register"]

_WINDOWS = os.name == "nt"
#: Seconds a worker waits in the engine for a question of ssh before it asks
#: again.
WATCH = 1.0
#: How often it is looked whether a panel still shows the site, and whether a
#: process that was hung up is gone.
LOOK, GONE = 0.5, 0.05
#: What ssh itself ends with when there is no connection, or no sign-in.
NOT_IN = 255
#: Columns of a site and of a line in a message.
SHORT, WIDE = 40, 60


class RemoteRunner(Runner):
    """An ssh in a terminal, for the site ``site``. ``at``: the location of
    the folder it works in. ``pane``: the panel it was asked for in.
    ``over``: nothing is started in it any more. ``title``: of the dialogs
    with the questions of this ssh."""

    def __init__(self, shells, site, pane, title="remote.title"):
        super().__init__(shells.app, ["ssh"])
        self.shells, self.site, self.pane, self.at = shells, site, pane, pane.location
        self.ask = None                 # the number of its channel (``Remote.terminal``)
        self.over = self.began = False
        self.title = text.t(title, site=cut_middle(text.shown(site), SHORT))
        self.eye = None                 # the timer of ``RemoteShells._fallen``

    @property
    def busy(self):
        return self.running

    @property
    def cwd(self):
        return None                     # nothing a server writes is a folder of this machine

    @property
    def waits(self):
        """Is it still on its way to a terminal?"""
        return not self.began and not self.over

    def end(self):
        self.over = True
        self.unseen()
        self.shells.hang_up(self)
        term = self.term
        super().end()
        if term is not None:
            self.shells._let_go(self, term)


    def unseen(self):
        """Nobody has to look after it any more."""
        if self.eye is not None:
            self.eye.cancel()
            self.eye = None


class RemoteShells:
    """``app.remote_shells``. All of it belongs to the loop thread.

    ``start``   ``fn(entry, folder, line, saved) -> remote.Terminal``: what a
                terminal runs; ``Remote.terminal``. Called on a worker."""

    def __init__(self, app):
        self.app = app
        self.start = lambda *said: app.sites.remote.terminal(*said)
        self.runner = self.window = None        # the one behind the panels
        self._held = []                         # what was typed for it before it began
        self._runners = []                      # all that are not over
        self._ending = []                       # (runner, terminal): hung up, maybe not gone
        self._asking = False                    # the question of ``_left`` is on its way
        self._refused = set()                   # sites whose saved password was not taken
        self._timer = None

    # ---- what there is -----------------------------------------------------------------
    @property
    def _taken(self):
        """Is the place behind the panels in use?"""
        return self.runner is not None and (self.runner.running or self.runner.waits)

    def _of(self, site):
        return [r for r in self._runners if r.site == site and (r.running or r.waits)]

    # ---- the commands ------------------------------------------------------------------
    def run(self, line, pane, back=None):
        """Run ``line`` on the server of ``pane``. False after a message when
        it cannot be; ``back()`` when that turns out later."""
        return self._behind(pane, line, back)

    def shell(self, app, pane):
        """The command "Remote shell"."""
        if not app.desk_mode.on:
            self._behind(pane, None, None)
            return
        asked = self._ready(pane)
        if asked is None:
            return
        site, entry, folder = asked
        runner = RemoteRunner(self, site, pane)
        win = RemoteSession(app, runner, pane.location,
                            "%s:%s" % (site, folder), self._close)
        app.desk_mode.add(win, app.desk_mode.key("remote"))

        def ok():
            win.began(runner.at)

        def failed():
            if typed_in(win.held):
                app.say(text.t("shell.dropped.start"), "warning", 8)
            app.desk_mode.remove(win)
        self._begin(runner, entry, folder, None, ok, failed)

    def _close(self, win):
        """The user closes a window with a remote shell."""
        if win.runner.running and not self._sure(win.runner.site):
            return
        win.runner.end()
        self.app.desk_mode.remove(win)

    def _ready(self, pane):
        """``(site, entry, folder)`` for ``pane``: its site, the entry the
        session was opened with, and the path on the server. None after a
        message."""
        app = self.app
        why = line_why(app, pane)
        parts = None if why is not None else places.site_parts(app.core, pane.location)
        if parts is None:
            app.say(text.t(why or "line.site"), "warning")
            return None
        site, folder = parts
        entry = app.sites.opened_with(site)
        if entry is None:
            app.say(text.t("remote.offline", site=cut_middle(text.shown(site), SHORT)), "warning")
            return None
        return site, entry, folder or "/"

    def _behind(self, pane, line, back):
        """Start a line or a shell in the place behind the panels, and show it."""
        app = self.app
        asked = self._ready(pane)
        if asked is None:
            return False
        if self._taken:
            app.say(text.t("remote.busy", site=cut_middle(text.shown(self.runner.site), SHORT),
                           key=app.key_hint("shell.toggle")), "warning", 6)
            return False
        self.clear()
        site, entry, folder = asked
        self.runner = runner = RemoteRunner(
            self, site, pane, "remote.title" if line is None else "remote.line.title")
        self.window = window = Window("remote", text.t("remote.title", site=site),
                                      RemoteWindow(self, WaitingView(self._held.append)),
                                      closable=False, resizable=False, raw=True, frame="none")
        window.maxed = True
        app.desk.add(window)

        def ok():
            view, held = runner.term.view, self._held[:]
            del self._held[:]
            window.child.view = view
            for event in held:
                view.sink(event)
            if self._timer is None:
                self._timer = app.call_every(LOOK, self._look)

        def failed():
            if typed_in(self._held):
                app.say(text.t("shell.dropped.start"), "warning", 8)
            self.clear()
            if back is not None:
                back()
        self._begin(runner, entry, folder, line, ok, failed)
        return True

    def _begin(self, runner, entry, folder, line, ok, failed):
        """Start the ssh of ``runner``: what it is started with is made on a
        worker, which waits for the disk."""
        app = self.app
        self._runners.append(runner)

        def made(got):
            if runner.over:                     # its window was closed meanwhile
                self._free(got.ask)
                return
            runner.argv, runner.env, runner.ask = got.argv, dict(got.env), got.ask
            if _WINDOWS:                        # ssh hands it on, and nothing here sets it
                runner.env["TERM"] = "xterm-256color"
            runner.began = True
            if not runner.begin(None, lambda status: self._ended(runner, status)):
                ask, runner.ask = runner.ask, None
                self._free(ask)                 # no process has its name
                runner.end()
                self._forget(runner)
                failed()
                return
            runner.eye = app.call_every(LOOK, self._fallen, runner)
            if runner.ask is not None:
                self._watch(runner, 0)
            ok()

        def broken(e):
            if runner.over:
                return
            runner.end()
            self._forget(runner)
            failed()
            if isinstance(e, programs.NoProgram) and e.why == "own_rules":
                app.when_free(ask_rows, app, runner.title, text.t("remote.own_rules"),
                              [("", e.name)], [text.t("dest.ok")])
            elif isinstance(e, programs.NoProgram):
                app.say(text.t("sftp.no_ssh"), "danger", 8)
            elif isinstance(e, app.core.EngineError):
                why = getattr(e, "detail", None) or text.error(e.code)
                app.say(text.t("remote.refused", why=cut_middle(text.shown(why), 120)), "danger", 8)
            else:
                app._pump_failed(e, None)

        app.work(self.start, entry, folder, line, runner.site not in self._refused, done=made,
                 failed=broken)

    # ---- the place behind the panels ---------------------------------------------------
    def toggle(self, pane):
        """Ctrl+O on ``pane``: show what runs, or ran, on its site. False when
        there is nothing: the key is for the local shell then."""
        if self.runner is None:
            return False
        site = None if pane is None else places.site_of(self.app.core, pane.location)
        if site != self.runner.site and not (pane is None and self._taken):
            return False
        self.app.desk.lift(self.window)
        return True

    def hide(self):
        """Back to the panels; what runs goes on."""
        if self.window is not None:
            view = self.window.child.view
            if view.copy_mode:
                view.exit_copy_mode()
            self.app.desk.close(self.window)

    def leave(self):
        """Enter or Escape in the window after the program has ended."""
        self.clear()

    def ask_end(self):
        """The command "End the program"."""
        if self.runner is not None and (not self.runner.running or self._sure(self.runner.site)):
            self.clear()

    def clear(self):
        """Take what is behind the panels away, and end what runs there."""
        runner, self.runner = self.runner, None
        window, self.window = self.window, None
        del self._held[:]
        if runner is not None:
            runner.end()
            self._forget(runner)
        if window is not None:
            self.app.desk.remove(window)
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _sure(self, site):
        return self.app.ask_yes(text.t("shell.leave.title"),
                                text.t("remote.leave", site=cut_middle(text.shown(site), SHORT)))

    def _look(self):
        """Does a panel still show the site? A panel that is on its way
        somewhere is waited for."""
        runner, app = self.runner, self.app
        if self._asking or runner is None or not runner.running or self._shown(runner) \
                or any(pane.move is not None for pane in app.panes):
            return
        self._asking = True
        app.when_free(self._left, runner)

    def _shown(self, runner):
        core = self.app.core
        return any(places.site_of(core, tab.location) == runner.site
                   for pane in self.app.panes for tab in [pane.tab] + list(pane.tabs))

    def _left(self, runner):
        """The user has left the site while a program runs there: it is ended,
        or he goes back. To go back is the first answer, and what Escape
        means."""
        app = self.app

        def past():
            return runner is not self.runner or not runner.running
        try:
            if past() or self._shown(runner):
                return
            said = text.t("remote.left", site=cut_middle(text.shown(runner.site), SHORT))
            got = app.unasked(buttons_box, app, text.t("remote.left.title"), wrapped(said, WIDE),
                              [text.t("remote.left.back"), text.t("remote.left.end")], default=0,
                              escape=0, icon="?", until=past)
            if past():
                return
            if got == 1:
                self.clear()
                return
            pane = runner.pane if runner.pane in app.panes else app.pane or app.panes[0]
            pane.go(runner.at)
        finally:
            self._asking = False

    # ---- the questions of ssh ----------------------------------------------------------
    def _watch(self, runner, seen):
        """Wait on a worker for a question of the ssh of ``runner``, as long as
        one can still get an answer."""
        app, ask, sessions = self.app, runner.ask, self.app.sites.remote

        def came(got, _app):
            if runner.ask != ask or not runner.running:
                return
            listens, question = got
            if question is not None:
                app.when_free(self._asked, runner, question)
            elif listens:
                self._watch(runner, seen)
        app.run_worker(lambda _worker: sessions.ask_question(ask, seen, WATCH), on_done=came,
                       on_error=lambda _e, _app: None)

    def _asked(self, runner, question):
        ask, sessions = runner.ask, self.app.sites.remote

        def gone():
            return runner.ask != ask or not runner.running

        def give(id, answer, _save):
            sessions.ask_answer(ask, id, answer)
        if gone():
            return
        if self.app.sites.asked(runner.site, question, gone, give, runner.title):
            if not gone():
                self._watch(runner, question.id)
        else:
            self._end(runner)                   # Cancel: this ssh goes, and hears of no answer

    def hang_up(self, runner):
        if runner.ask is not None:
            self.app.sites.remote.ask_hang_up(runner.ask)

    # ---- a saved password that was not taken -------------------------------------------
    def _judge(self, runner, status):
        """The ssh of ``runner`` is gone. ``status``: what it ended with; None:
        it was hung up, and that says nothing."""
        got = None if runner.ask is None else self.app.sites.remote.ask_password(runner.ask)
        if got is None:
            return
        given, again = got
        site, out = runner.site, again or status == NOT_IN
        if given == "saved" and out and site not in self._refused:
            self._refused.add(site)
            self.app.say(text.t("remote.password", site=cut_middle(text.shown(site), SHORT)),
                         "warning", 10)
        elif given == "same" and not out and status is not None:
            self._refused.discard(site)

    def connected(self, site, refused):
        """``site`` was connected anew. ``refused``: with a typed password, after
        one was not taken, and without saving it."""
        (self._refused.add if refused else self._refused.discard)(site)

    # ---- the end -----------------------------------------------------------------------
    def _free(self, ask):
        """The process of the channel ``ask`` is gone, or was never there."""
        if ask is not None:
            sessions = self.app.sites.remote
            self.app.run_worker(lambda _worker: sessions.ask_end(ask),
                                on_error=lambda _e, _app: None)

    def _forget(self, runner):
        if runner in self._runners:
            self._runners.remove(runner)

    def _fallen(self, runner):
        """A terminal whose emulator failed closes and tells nobody. When its
        process is gone it has ended like any other."""
        term = runner.term
        if term is not None and not term.running and self._is_gone(term):
            self._ended(runner, "?" if term.status is None else term.status)

    def _ended(self, runner, status):
        """The program has ended by itself. Its output stays."""
        if runner.over:
            return
        runner.unseen()
        self._judge(runner, status)
        ask, runner.ask = runner.ask, None
        self._free(ask)
        runner.over = True
        self._forget(runner)
        app, site = self.app, cut_middle(text.shown(runner.site), SHORT)
        app.say(text.t("remote.ended", site=site, code=status), "info")
        app.sites.reread(runner.site)
        app.invalidate()

    @staticmethod
    def _is_gone(term):
        return term.status is not None if _WINDOWS else term.reaped

    def _let_go(self, runner, term):
        """``term`` was hung up. When its process is gone the channel goes too,
        and the panels of the site read their folders again."""
        self._forget(runner)
        if runner.ask is None and self._is_gone(term):
            return                              # it had ended before
        entry = (runner, term)
        self._ending.append(entry)

        def look():
            if not self._is_gone(term):
                return
            timer.cancel()
            if entry in self._ending:
                self._ending.remove(entry)
                self._judge(runner, None)
                ask, runner.ask = runner.ask, None
                self._free(ask)
                self.app.sites.reread(runner.site)
        timer = self.app.call_every(GONE, look)

    def may_end(self, site):
        """May what runs on ``site`` be ended? Asked when something does."""
        return not any(r.running for r in self._of(site)) or self._sure(site)

    def end_all(self, site):
        """End what runs on ``site``. The windows go."""
        for runner in self._of(site):
            self._end(runner)

    def _end(self, runner):
        """End ``runner``. Its window goes."""
        if runner is self.runner:
            self.clear()
            return
        runner.end()
        for win in list(self.app.desk.wins):
            if getattr(win.child, "runner", None) is runner:
                self.app.desk_mode.remove(win.child)

    def finish(self):
        """The end of ConNAV, after every terminal was hung up and the
        processes of POSIX were waited for (``_console.close_all``): the
        channels of those that are gone go."""
        end, pause = time.monotonic() + LAST, threading.Event()
        ending, self._ending = self._ending, []
        for runner, term in ending:
            while _WINDOWS and not self._is_gone(term) and time.monotonic() < end:
                pause.wait(0.01)
            ask, runner.ask = runner.ask, None
            if ask is not None and (not _WINDOWS or self._is_gone(term)):
                self.app.sites.remote.ask_end(ask)


def register(app):
    app.remote_shells = shells = RemoteShells(app)
    app.add_command("remote.shell", shells.shell, keys=("SHIFT_F11",), menu="shell/41",
                    scope="pane", when=lambda app, pane: line_why(app, pane) is None
                    and places.has_shell(app.core, pane.location))
    app.add_command("remote.panels", lambda app, _win: shells.hide(), keys=("CTRL_O",),
                    menu="remote/10", scope=RemoteWindow)
    app.add_command("remote.end", lambda app, _win: shells.ask_end(), menu="remote/20",
                    scope=RemoteWindow)
