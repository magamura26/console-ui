"""Shells in a terminal. ``Runner`` is one of them, whatever shows it: the
windows of the desk have one each (``features.deskmode``).

``Console`` is the shell behind the panels (``app.console``), started when it
is first needed and kept until it ends or ConNAV does.

Where it starts: in the folder of the active panel when that is open and on a
drive of this machine, else in the home folder of the user. That is looked at
right before the start (``start_folder``).

A command is typed into the shell as two lines, always. The first is a ``cd``
to the folder of the panel, and the way there is looked at right before it is
typed, however long the shell took to come to its prompt. When the prompt is
there again it has to name that folder, and the way has to lead to the same
folder as before (``places.stands``). Only then the command is typed, without
a path, so it runs where the shell stands. When the shell is somewhere else
the command is not sent. The prompt moves no panel: it is a text, and any
program can write it.

What is left is the time between the look and the ``cd``, some milliseconds. A
link that is made in it is one the shell goes through, also to a server. The
command does not run there then.

One case has no second line: the user said that a shell waits whose prompt is
not known. It gets ``cd`` and command in one line, and the command does not run
when the ``cd`` fails.

Nothing is typed blind. The prompt ends with a mark that nobody sees
(``core.shells``), and ConNAV types only when it is known that the shell waits
(``_prompt``), and on POSIX the terminal belongs to the shell and not to a
program it started. A line the user began to type there is taken away with
Ctrl+C, and the new mark after it is the proof that it worked, in every editing
mode. Before the first prompt a command waits for it.

On Windows the folder a shell is in cannot be renamed or removed. Before a job
does that to it, or to a folder above it, a shell that waits is sent to the home
folder (``make_way``); one that is at work is named as what is in the way.

Else something runs, or the user has changed the prompt, or typed what a
program took. When the shell has been silent for a while ConNAV says that it
cannot tell, and types only after a yes. A shell that never had a mark gets no
command at all.

What the user types while a line of ConNAV's waits is kept and sent after it,
also while the shell has yet to start. Its window is there from the first
moment (``_cover``), so no key for the shell gets to a panel. When nothing is
sent, those keys are dropped.
A line editor has the terminal in a mode of its own: an Enter that comes before
it gives the terminal back is no end of a line for the program that reads it.
So the keys wait until the shell has begun with the line.

What is left on Windows: cmd has its prompt from the environment, and every
program it starts inherits that, the word of the mark with it. A program that
writes a mark of its own can get the next line as its input, no more. A second
cmd that somebody started in the first one shows the same prompt and gets
the commands, as he may want; it may have delayed expansion on, which is why
no name with a "!" is ever written, or the extensions off, and then the ``cd``
fails and the command does not run.
"""
import os
import secrets
import signal
import threading
import time

from console_ui.widgets_shell import ShellTerminal
from console_ui.widgets_window import Window

from .. import text
from ..core import places, shells, state
from ..ui.fit import cut_middle
from ..ui.shellview import SessionWindow, TerminalWindow, WaitingView
from ._prompt import QUIET, Prompt

if os.name != "nt":
    import termios
    # the same thing with the process and the descriptor in reach
    from console_ui.widgets_localterm import LocalTerminal

__all__ = ["Console", "Runner", "close_all", "line_why", "may_leave", "start_folder", "typed_in",
           "why_not"]

_WINDOWS = os.name == "nt"
#: Seconds the end of ConNAV waits for the shell.
LAST = 1.0
#: Seconds until a shell without a first prompt is one that has no mark.
START = 10.0
#: Seconds after which the start file goes, when nothing read it.
FILE = 60.0
#: Seconds a job waits for the shell to leave its folder.
LEAVING = 2.0
#: How often, and seconds apart, a line that was begun is interrupted: after a
#: Ctrl+V the first one is a character of the line. Each one also ends what the
#: prompt runs, so a slow prompt needs its time.
TRIES, AGAIN = 3, 3.0
#: Seconds the keys of the user wait for the shell to begin with a line.
BEGIN = 2.0
#: Columns of a path in a message.
PATH = 40


def why_not(app, pane):
    """The text id that says why the shell of this machine can do nothing for
    ``pane`` as the active panel, or None: it needs a folder of the disk to
    work in. Names for that shell come from no other panel."""
    if pane is None:
        return "line.no_panel"
    if pane.held:
        return "line.held"
    location = pane.location
    if app.core.loc_scheme(location) != "file":
        # a shell of this machine cannot stand in a folder of a server
        return "line.remote" if places.site_of(app.core, location) is not None \
            else "line.not_local"
    if _WINDOWS and app.core.loc_path(location).startswith("\\\\"):
        return "line.server"            # cmd has no such current directory
    return None


def line_why(app, pane):
    """The text id that says why the command line takes no command with
    ``pane`` as the active panel, or None. On a site whose server has a shell
    the command runs there (``features.remoteshell``)."""
    why = why_not(app, pane)
    if why != "line.remote":
        return why
    if app.core.loc_archive_parts(pane.location) is not None:
        return "line.not_local"
    return None if places.has_shell(app.core, pane.location) else "line.site"


def start_folder(app, pane, then):
    """``then(folder)`` with the folder a shell for ``pane`` starts in, right
    after it was looked at: the ``places.Here`` of its folder, or None for the
    home folder, with a message that says why: a folder on a server, behind a
    link that leads away, also one that was made since the panel went there, or
    one that nobody can look at. No yes to a link counts here."""
    if pane is None:
        then(None)
        return

    def home(why):
        app.say(text.t("shell.home", why=why), "warning", 6)
        then(None)

    why = why_not(app, pane)
    if why is not None:
        home(text.t(why))
        return
    if pane.away:
        home(text.error("network-link"))
        return
    path = app.core.loc_path(pane.location)
    if shells.misread(path):                    # it would start in another one
        home(text.t("line.odd_name", name=cut_middle(text.shown(path), PATH)))
        return

    def looked(found):
        folder, code = found
        if folder is None:
            home(text.error(code))
        else:
            then(folder)

    app.work(places.start_in, app.engine, app.core, pane.location, done=looked)


class _Line:
    """A command on its way to the shell, for the folder of ``pane``.

    ``stage``: "way", the way to its folder is looked at for the first time,
    and the shell starts; "waits", for the shell; "looks", the way is looked
    at right before the ``cd``; "goes", the ``cd`` was typed; "stands", it is
    looked at where the shell is; "sent"."""

    def __init__(self, command, pane, path, failed):
        self.command, self.failed = command, failed
        self.pane, self.at, self.away, self.path = pane, pane.location, pane.away, path
        self.stage = "way"
        self.which = None               # the folder: see ``places.folder_at``
        self.blind = False              # only the user says that the shell waits
        self.tries, self.due = 0, 0.0
        self.keys = []                  # what the user typed meanwhile
        self.said = False               # that it waits
        self.asked = False              # the user is asked
        self.sent = None                # (marks, when) it was sent
        self.end = 0.0

    def go_on(self, stage):
        self.stage, self.end = stage, time.monotonic() + START


def typed_in(events):
    """Is there a key or a paste among ``events``, not the mouse alone?"""
    return any(not isinstance(event, tuple) or event[0] == "PASTE" for event in events)


class Runner:
    """One shell, or one program, in a terminal. All of it belongs to the loop
    thread.

    ``argv``   a program instead of the shell of the user. It is not asked
               whether it is at work: ``busy`` is False.
    ``env``    what the environment of that program has besides, None as a
               value: has not."""

    env = None

    #: Windows: may the shell count as waiting only while nothing else runs in
    #: its job? A program there can write what looks like the prompt.
    ALONE = True
    #: Terminals that were closed while ConNAV runs: their loop has the rest
    #: to do, unless ConNAV ends first (``close_all``).
    closed = []

    def __init__(self, app, argv=None):
        self.app, self.argv = app, argv
        self.shell = shells.here()
        self.term = self.prompt = None
        self._went = None               # the folder ConNAV started it in, or sent it to
        self._typed = False             # there is something on its input line, maybe
        self._line = None               # a ``_Line`` on its way
        self._mark_seen = False         # the last question was not needed: see ``_sure``
        self._watch = None
        self._unproven = None           # the terminal the user said yes for: see ``_came``
        self._file = None               # the start file, until it was read
        self._token, self._lines = "", 0

    # ---- the terminal ------------------------------------------------------------
    @property
    def running(self):
        return self.term is not None and self.term.running

    def begin(self, folder, ended):
        """Start it in the folder ``folder`` (``places.Here`` or None), else in
        the home folder. ``ended(status)``: it ended by itself. False with a
        message when it does not start."""
        if folder is not None and not isinstance(folder, places.Here):
            raise TypeError("a folder nobody looked at")
        app, home = self.app, os.path.expanduser("~")
        make = ShellTerminal if _WINDOWS else LocalTerminal
        # another word for every shell: what one of them started may live on
        token, why, start = secrets.token_hex(6), None, None
        script = self.shell.start_file(token) if self.argv is None else None
        if script is not None:
            try:
                start = state.shell_file(script)
            except state.StateError as e:       # it runs, and gets no commands
                app.say(text.t("shell.no_start", why=cut_middle(str(e), 28)), "warning", 8)
        for at in dict.fromkeys((folder, home)):
            if at is None:
                continue
            try:
                term = make(app, self.argv or self.shell.argv(start), w=max(1, app.cols),
                            h=max(1, app.rows - 2), cwd=at,
                            env=self.shell.env(token, os.environ, start)
                            if self.argv is None else self.env, on_exit=ended)
                break
            except (OSError, ValueError) as e:
                why = e                 # the folder is gone, or no folder for a program
        else:
            if start is not None:
                state.drop(start)
            app.say(text.t("shell.not_started", why=why), "danger", 8)
            return False
        self.term, self._typed, self._went = term, False, at
        self._file, self._token, self._lines = start, token, 0
        if start is not None:
            # a shell that is this slow gets no commands, and leaves no file
            app.call_later(FILE, lambda: self._file == start and self._forget())
        if why is not None:
            app.say(text.t("shell.home", why=why), "warning", 6)
        view = term.view
        sink, vt = view.sink, view.source.vt
        feed, resize = vt.feed, vt.resize
        self.prompt = prompt = Prompt(token, self.shell if _WINDOWS else None, vt,
                                      (lambda: self._own) if _WINDOWS and self.ALONE else None)

        def read(data):
            prompt.feed(data, feed)
            if prompt.count and self.prompt is prompt:
                self._forget()
                if _WINDOWS and self._watch is None:
                    self._watch = app.call_every(0.05, self._settle)

        def typed(event):
            if self._line is not None:
                self._line.keys.append(event)
                return True
            self._note(event)
            return sink(event)

        def sized(cols, rows):
            prompt.resized(cols, rows)
            return resize(cols, rows)

        vt.feed, vt.resize, view.sink = read, sized, typed
        return True

    def began_in(self, folder):
        """Right after ``begin(folder, ...)``: did it start there, and not in the
        home folder in place of it? What the user typed for a folder is given to
        a shell in that folder and to no other."""
        return folder is not None and self._went == folder

    def end(self):
        """End it, if it runs."""
        term, self.term = self.term, None
        self._forget()
        if self._watch is not None:
            self._watch.cancel()
            self._watch = None
        if term is not None:
            term.close()
            Runner.closed[:] = [t for t in Runner.closed if not t.reaped]
            if not _WINDOWS and not term.reaped:
                Runner.closed.append(term)

    def _forget(self):
        """The start file was read, or never will be."""
        start, self._file = self._file, None
        if start is not None:
            state.drop(start)

    # ---- what it is doing ------------------------------------------------------------
    def _note(self, event):
        """A key or a paste goes to the shell."""
        prompt = self.prompt
        if isinstance(event, tuple):
            if event[0] != "PASTE":
                return                  # the mouse
            keys = event[1].replace("\r\n", "\r").replace("\n", "\r")
        elif event in ("CTRL_J", "CTRL_M") or event.endswith("ENTER"):
            keys = "\r"
        elif event == "BACKSPACE":
            keys = "\b"
        else:
            keys = event if len(event) == 1 else None
        self._drain()                   # what is known now is not known later
        # Ctrl+D on an empty line: the end of the shell, or a new prompt
        if event == "CTRL_C" or event == "CTRL_D" and not self._typed and not _WINDOWS:
            prompt.interrupt()
            self._typed = False
            return
        for n, said in enumerate([keys] if keys is None else keys.split("\r")):
            if n:
                prompt.line()
                self._typed = False
            if said != "":
                prompt.key(said if said == "\b" or said and said.isprintable() else None)
                self._typed = True

    @property
    def _own(self):
        """Does the terminal belong to the shell? True where nobody knows,
        but in a shell window on Windows, where that is not enough."""
        if _WINDOWS:
            return not self.ALONE or self.term is not None and self.term.alone() is True
        try:
            return os.tcgetpgrp(self.term.fd) == self.term.pid
        except (OSError, TypeError, ValueError):
            return True

    def _drain(self):
        """Read all that the shell has written."""
        if self.running:
            self.term.drain()

    def _editing(self):
        """Has the line editor of the shell the terminal? It turns off the
        mode in which a program gets whole lines."""
        try:
            return self._own and not termios.tcgetattr(self.term.fd)[3] & termios.ICANON
        except (termios.error, OSError, TypeError, ValueError):
            return False

    def _settle(self):
        """Look at the output again until it is known what it means."""
        self._drain()
        if self.prompt.look() != "soon" and self._watch is not None:
            self._watch.cancel()
            self._watch = None

    @property
    def state(self):
        """"idle": it is known that the shell waits; "soon": that is not
        known yet, but nothing says otherwise; "busy": something runs;
        "unknown": it is silent, and there is no mark; "mute": there never
        was one."""
        self._drain()
        if not self.running:
            return "busy"
        prompt = self.prompt
        quiet = time.monotonic() - prompt.last
        if not prompt.count:            # the files of the user may run programs
            prompt.mute = prompt.mute or quiet >= START
            return "mute" if prompt.mute else "soon"
        if not self._own:
            return "busy"
        return prompt.look(self._editing) or ("busy" if quiet < QUIET else "unknown")

    @property
    def busy(self):
        """Has the shell a line, of whomever, that is not surely done?"""
        return self.running and self.argv is None and (
            self._line is not None or self.prompt.used and self.state not in ("idle", "soon"))

    @property
    def doing(self):
        """None: it is known that a shell waits here, with nothing on its
        line. Else what is in the way: "program", "line" or, when nobody can
        tell, "unknown"."""
        state = self.state
        if self.argv is not None or state == "busy":
            return "program"
        if self._typed or self._line is not None:
            return "line"
        return None if state == "idle" else "unknown"

    def _proof(self):
        """A new word for the end of a line."""
        self._lines += 1
        return "%s.%04d" % (self._token, self._lines)

    @property
    def cwd(self):
        """The folder the shell is in, as its last prompt said it; None when
        none did. What a program prints is not taken (``Prompt.place``)."""
        return None if self.term is None else self.prompt.place()

    def _is_in(self, location):
        """Is the shell in the folder ``location`` or below it, as far as its
        prompt said, or where ConNAV sent it since? For what is shown and for
        ``make_way`` only: a line that runs may have gone somewhere else."""
        core, said = self.app.core, self.prompt.said
        for at in {said or self._went, said if self.prompt.look() else self._went}:
            try:
                if at and places.folded(location) in map(
                        places.folded, places.chain(core, core.loc_local(at))):
                    return True
            except (core.EngineError, UnicodeError, ValueError):
                pass
        return False

    def holds(self, location):
        """Is the shell why something cannot be done to ``location``?"""
        return _WINDOWS and self.running and bool(location) and self._is_in(location)


class Console(Runner):
    """The shell behind the panels. See the module text."""

    # The lines ConNAV sends end with a word that is new each time, and a
    # window program that was started here must not keep the next line back.
    ALONE = False

    def __init__(self, app):
        super().__init__(app)
        self.window = self._timer = None
        self._starts = None             # [(then, failed), ...] while its folder is looked at
        self._held = []                 # what was typed for it before it began

    @property
    def front(self):
        """Does it have the screen?"""
        return self.window is not None and self.app.desk.active() is self.window

    def start(self, pane, then=None, failed=None):
        """Start the shell, when there is none, and call ``then()``; or
        ``failed()``, after a message, when it does not start. A worker looks
        at the folder first, so both can come later."""
        waits = (then or (lambda: None), failed or (lambda: None))
        if self.running:
            waits[0]()
            return
        if self._starts is not None:
            self._starts.append(waits)
            return
        self._cover()
        self._starts = starts = [waits]

        def begin(folder):
            if self._starts is not starts:
                return                  # it was ended before it began
            self._starts = None
            ok = self.begin(folder, self._ended)
            if ok:
                view, held = self.term.view, self._held
                self.window.child.view, self._held = view, []
                if self.began_in(folder):
                    for event in held:
                        view.sink(event)
                elif typed_in(held):
                    self.app.say(text.t("shell.dropped.home"), "warning", 8)
            for then, failed in starts:
                (then if ok else failed)()
            self._uncover()
        start_folder(self.app, pane, begin)

    def open(self, pane):
        """Show the shell, and start it when there is none."""
        self.start(pane)
        self.show()

    def _cover(self):
        """The window of the shell, before there is one: what is typed there
        is kept until it begins."""
        if self.term is not None and not self.running:
            line, self._line = self._line, None     # it waits for the new one
            self.end()
            self._line = line
        if self.window is not None:
            return
        desk = self.app.desk
        self.window = Window("shell", text.t("shell.title"), TerminalWindow(WaitingView(self._hold)),
                             closable=False, resizable=False, raw=True, frame="none")
        self.window.maxed = True
        desk.add(self.window)
        desk.close(self.window)

    def _hold(self, event):
        (self._held if self._line is None else self._line.keys).append(event)

    def _uncover(self):
        """No shell begins: its window goes, and what was typed for it."""
        if self.term is not None or self._starts is not None or self._line is not None:
            return
        window, self.window = self.window, None
        held, self._held = self._held, []
        if window is not None:
            self.app.desk.remove(window)
        if typed_in(held):
            self.app.say(text.t("shell.dropped.start"), "warning", 8)

    def end(self):
        """Take the shell away; the next command starts another one."""
        starts, self._starts = self._starts, None
        window, self.window = self.window, None
        line = self._drop()
        del self._held[:]
        if window is not None:
            self.app.desk.remove(window)
        super().end()
        if line is not None and line.stage != "sent" and line.failed is not None:
            line.failed()
        for _then, failed in starts or ():
            failed()

    def _ended(self, status):
        """The shell ended by itself (``exit``)."""
        self.end()
        self.app.say(text.t("shell.ended", code=status), "info")

    def show(self):
        if self.window is not None:
            self.app.desk.lift(self.window)

    def _appear(self):
        """A command is given to it: it comes to the front, unless its last
        lines are seen below the panels. They keep the keys then."""
        if self.window is not None and not (
                self.app.desk.under(self.window.child)
                and self.app.panels.cut(self.app.desk.work()[3])):
            self.show()

    def hide(self):
        if self.window is not None:
            if self.term is not None:
                self.term.view.exit_copy_mode()
            self.app.desk.close(self.window)

    # ---- commands -----------------------------------------------------------------------
    def run(self, command, pane, failed=None):
        """Type ``command`` into the shell, in the folder of ``pane``, and
        show it (``_appear``). False, after a message, when that is not possible. That can
        turn out later, when the way to the folder has changed, or the shell has
        to start or to come to its prompt first: ``failed()`` is called then,
        after a message."""
        app = self.app
        why = why_not(app, pane)
        if why is not None:
            app.say(text.t(why), "warning")
            return False
        path = app.core.loc_path(pane.location)
        # the longest line there can be, so that it is known now
        if self._made(path, "cd", path, command) is None or not self._free():
            return False
        blind = False
        if self.running and self.state == "unknown":
            if not self._sure():
                return False
            blind = not self._mark_seen
        # From here on what is typed is for the command: the shell is shown at
        # once, also one that has yet to start. (Not below lowered panels.)
        self._line = line = _Line(command, pane, path, failed)
        line.blind = blind
        if not self.running:
            self._cover()
        self._appear()

        def no():
            if self._line is line:
                self._failed()

        def looked(code):
            if self._no_way(line, code):
                return
            self.start(pane, send, no)

        def send():
            if self._line is not line:
                return
            line.go_on("waits")
            self._timer = app.call_every(0.02, self._step)
            self._step()
            self._appear()

        self._ask_disk(line, looked, places.reach, line.at, line.away)
        return True

    def _ask_disk(self, line, then, look, *args):
        """``then(answer)`` of ``look``, one of ``core.places`` that waits,
        while ``line`` is still the one that waits."""
        app = self.app

        def done(answer):
            if self._line is line:
                then(answer)

        def failed(e):
            app._pump_failed(e, None)
            if self._line is line:
                self._failed()

        app.work(look, app.engine, app.core, *args, done=done, failed=failed)

    def _no_way(self, line, code):
        """Is ``code``, the answer of ``places.reach``, a No? Then it is said,
        nothing is sent, and the pane looks at its folder again, which asks
        about a new link. Every code is one, but for those of a folder that is
        not there: the ``cd`` fails there by itself, and the shell says it."""
        if code is None or code in places.GONE:
            return False
        self.hide()
        self.app.say_error(code, line.path)
        self._failed()
        if line.pane.location == line.at:
            line.pane.refused(code)
        return True

    def _made(self, path, how, *args):
        """``(line, proof)`` to type: what the method ``how`` of the shell
        makes of ``args``. None after a message."""
        app, shell = self.app, self.shell
        try:
            line, proof = getattr(shell, how)(*args, self._proof())
        except shells.NoWord as e:
            app.say(text.t(e.why, name=cut_middle(text.shown(path), PATH)), "warning", 6)
            return None
        except shells.NoGroup:
            app.say(text.t("shell.group"), "warning", 8)
            return None
        line = " " + line               # the blank keeps it out of the history of the shell
        if not shell.sendable(line):
            app.say(text.t("shell.cannot"), "warning", 6)
            return None
        return line, proof

    def _free(self):
        """Can a command wait for the shell now? False after a message."""
        state = self.state if self.running else "soon"
        if self._line is not None or state == "busy":
            self.app.say(text.t("shell.busy", key=self.app.key_hint("shell.toggle")), "warning", 6)
            return False
        if state == "mute":
            self._say_mute()
            return False
        return True

    def _sure(self):
        """Ask whether the shell waits. True: the user says so, or it is
        known by now (``_mark_seen``), and it is still the same shell."""
        term, app = self.term, self.app
        self._mark_seen = False
        if not app.ask_yes(text.t("shell.unsure.title"), text.t("shell.unsure")) \
                or self.term is not term or not self.running:
            return False
        if self.state == "busy" and not self._own:
            app.say(text.t("shell.busy", key=app.key_hint("shell.toggle")), "warning", 6)
            return False                # a program has the terminal: that is known
        self._mark_seen = self.state == "idle"
        if not self._mark_seen:
            self.prompt.trust()
        return True

    def make_way(self, locations, then):
        """``then()``, once the shell is in none of ``locations`` nor below
        one, or at once when it cannot be sent away."""
        home = os.path.expanduser("~")

        def held():
            return any(self.holds(at) for at in locations) and not self._typed \
                and self._line is None

        if not held() or self.state not in ("idle", "soon"):
            return then()
        try:
            line, proof = self.shell.go(home, self._proof())
            line = " " + line
        except shells.NoWord:
            return then()
        if not self.shell.sendable(line):
            return then()
        term, end, went = self.term, time.monotonic() + LEAVING, False

        def look():
            nonlocal went
            if self.term is term and term.running and time.monotonic() < end:
                state = self.state
                if state != "idle":
                    if went or state == "soon":
                        return
                elif not went and held() and term.write(line + "\r"):
                    went, self._went = True, home
                    self.prompt.command(proof)
                    return
            timer.cancel()
            then()
        timer = self.app.call_every(0.02, look)
        look()
        return None

    def _type(self, line, stage, made):
        """Type a line of ConNAV's for ``line``, which is at ``stage`` then."""
        if made is None:
            self._failed()
            return
        said, proof = made
        marks = self.prompt.count
        line.go_on(stage)
        if not self.term.write(said + "\r"):
            self.app.say(text.t("shell.full"), "danger", 6)
            self._failed()
            return
        self.prompt.command(proof)
        if stage == "sent":
            line.sent = marks, time.monotonic()
            self._appear()

    def _look_again(self, line):
        """The shell waits: the way to the folder is looked at once more, and
        right after it the shell is sent there."""
        line.stage = "looks"

        def looked(answer):
            code, which = answer
            if self._no_way(line, code):
                return
            if self.state != "idle" or self._typed:
                line.stage = "waits"    # it wrote something meanwhile
                return
            line.which, self._went = which, line.path
            if line.blind:
                self._type(line, "sent", self._made(line.path, "cd", line.path, line.command))
            else:
                self._type(line, "goes", self._made(line.path, "go", line.path))

        self._ask_disk(line, looked, places.folder_at, line.at, line.away)

    def _came(self, line):
        """The shell has done its ``cd``: the command follows when it is in the
        folder that was looked at."""
        line.stage = "stands"

        def looked(code):
            if code is None or code == "unverified" and self._unproven is self.term:
                self._type(line, "sent", self._made(line.path, "here", line.command))
            elif code == "unverified":
                self.app.when_free(ask, self.term)
            elif code == "elsewhere" or code in places.GONE:
                self.app.say(text.t("shell.elsewhere", path=cut_middle(text.shown(line.path), PATH)),
                             "danger", 8)
                self._failed()
            else:
                self._no_way(line, code)

        def ask(term):
            """The prompt names the folder, and the disk has no numbers to tell
            whether it is the one that was looked at. Asked once for a shell."""
            if self._line is not line or self.term is not term:
                return
            sure = self.app.ask_yes(text.t("shell.unproven.title"), text.t(
                "shell.unproven", path=cut_middle(text.shown(line.path), PATH)))
            if self._line is not line or self.term is not term:
                return
            if sure:
                self._unproven = term
                self._came(line)        # the dialog may have been open for long
            else:
                self._failed()

        self._ask_disk(line, looked, places.stands, line.at, line.away, line.which,
                       self.prompt.said, shells.seat(self.term))

    def _say_mute(self):
        self._forget()
        self.app.say(text.t("shell.mute", name=self.shell.program), "warning", 8)

    def _drop(self):
        """Nothing waits any more; what did."""
        line, self._line = self._line, None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return line

    def _step(self):
        """Send the line that waits, once the shell does too, and then what
        the user typed meanwhile."""
        line, now = self._line, time.monotonic()
        if line.asked or line.stage in ("looks", "stands"):
            return
        if line.sent is not None:
            marks, when = line.sent
            self._drain()
            if self.term is not None and (
                    _WINDOWS or not self._editing() or self.prompt.count > marks or now > when + BEGIN):
                self._drop()
                for event in line.keys:
                    self.term.view.sink(event)
            return
        state = self.state
        if line.stage == "goes":
            if state == "idle":
                self._came(line)
                return
            if now < line.end:
                return
            line.tries = TRIES          # nothing is typed there any more
        elif state == "idle" and not self._typed:
            self._look_again(line)
            return
        if state == "idle" or line.tries:
            if now < line.due:
                return
            if line.tries < TRIES:
                line.tries, line.due = line.tries + 1, now + AGAIN
                self.term.write(shells.INTERRUPT)
                self.prompt.interrupt()
                self._typed = False
                return
        elif state == "unknown":
            line.asked = True
            self.app.when_free(self._ask, line)
            return
        elif state != "mute" and now < line.end:
            if not line.said and now > line.end - START + QUIET:
                line.said = True
                self.app.say(text.t("shell.starts"))
            return
        if self.prompt.count:
            self.app.say(text.t("shell.no_prompt", key=self.app.key_hint("shell.toggle")),
                         "warning", 8)
        else:
            self.prompt.mute = True
            self._say_mute()
        self._failed()

    def _ask(self, line):
        """The shell said its prompt and then more: only the user knows."""
        if self._line is not line:
            return
        sure = self._sure()
        if self._line is line:
            line.asked, line.blind = False, not self._mark_seen
            if not sure:
                self._failed()

    def _failed(self):
        """The line that waits is not sent, and neither is what was typed
        after it: nobody knows what would read it."""
        line = self._drop()
        if line is None:
            return
        if typed_in(line.keys):
            self.app.say(text.t("shell.dropped"), "warning", 8)
        self._uncover()
        if line.failed is not None:
            line.failed()

    # ---- the end -----------------------------------------------------------------------------
    def holder(self, location):
        """Which shell is why something cannot be done to ``location``: "shell"
        for this one, "window" for one of the desk, None."""
        found = [r for r in _runners(self.app) if r.holds(location)]
        return None if not found else "shell" if self in found else "window"

    def may_leave(self, app):
        """May the shell be ended?"""
        return not self.busy or app.ask_yes(text.t("shell.leave.title"), text.t("shell.leave"))


# ---------------------------------------------------------------------------
# all of them
# ---------------------------------------------------------------------------

def _runners(app):
    """Every shell there is: the one behind the panels, what runs on a server
    behind them, and those of the windows."""
    remote = app.remote_shells.runner
    return [app.console] + ([] if remote is None else [remote]) + [
        w.child.runner for w in app.desk.wins if isinstance(w.child, SessionWindow)]


def may_leave(app):
    """The quit hook: one question for all the shells that are at work."""
    busy = [r for r in _runners(app) if r.busy]
    if not busy:
        return True
    if busy == [app.console]:
        return app.console.may_leave(app)
    return app.ask_yes(text.t("shell.leave.title"),
                       text.t("desk.leave" if len(busy) > 1 else "desk.leave.one",
                              count=len(busy)))


def close_all(app):
    """The end of the run. The loop of the app is over: what it would do for
    a shell that does not end is done here, for all of them together."""
    for runner in _runners(app):
        runner.end()
    left, Runner.closed[:] = [t for t in Runner.closed if t.app is app], \
        [t for t in Runner.closed if t.app is not app]
    end, pause = time.monotonic() + LAST, threading.Event()
    while left:
        late = time.monotonic() > end
        for term in list(left):
            try:
                if not term.reaped:
                    if late:
                        os.kill(term.pid, signal.SIGKILL)
                    if os.waitpid(term.pid, 0 if late else os.WNOHANG) == (0, 0):
                        continue
            except OSError:
                pass
            left.remove(term)
        if left:
            pause.wait(0.01)
    app.remote_shells.finish()
