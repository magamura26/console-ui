"""The command line, its history, and the shell behind the panels (Ctrl+O).

Enter sends what the line holds to the shell and shows it. Some lines are for
ConNAV itself: a plain ``cd`` moves the active panel, a drive alone does on
Windows, and a text that begins with one of ``app.prefixes`` goes to the
feature that took that prefix::

    app.prefixes["tmp"] = fn(app, pane, rest)       # "tmp:1"

On a panel that shows a site whose server has a shell the line runs there
(``features.remoteshell``), as it was typed, and of the prefixes only those
count that work anywhere. A plain ``cd`` moves the panel there too and runs
nothing (``site_cd``): it would be over with its line.

A command stays in the history (Alt+F8, Ctrl+E, Ctrl+X) unless it was typed
with a blank in front. State file ``commands``: ``{"version": 1, "commands":
[text, ...]}``, the newest first. Only what was run from this line gets there.

Names get into the line through ``Shell.word`` (``core.shells``) and nowhere
else, and only from a panel in which commands can be given: the names of an
archive or of a panel that is not open are never typed for a shell.
"""
import os
import re

from console_ui.widgets_files import PENDING

from .. import text
from ..core import places, shells, state
from ..ui.cmdline import CommandLine
from ..ui.fit import cut_middle
from ..ui.pick import pick
from ..ui.shellview import TerminalWindow
from . import archive
from ._console import PATH, Console, close_all, line_why, may_leave, why_not
from .fileops import completer

__all__ = ["CommandHistory", "insert_word", "register"]

_PREFIX = re.compile(r"([a-z][a-z0-9]+):(.*)\Z", re.DOTALL)
#: Commands of the history that completion offers.
OFFERED = 10


class CommandHistory:
    """The commands that were run, the newest first."""

    STATE = "commands"
    KEPT = 500

    def __init__(self):
        self.commands = self._read()[1][:self.KEPT]
        self._removed = set()
        self._at, self._draft = -1, ""  # the entry Ctrl+E shows, and what was there before

    def _read(self):
        data = state.load(self.STATE)
        data = data if isinstance(data, dict) else {}
        found = data.get("commands")
        return data, [c for c in (found if isinstance(found, list) else [])
                      if isinstance(c, str) and c and len(c) <= CommandLine.MOST
                      and c.isprintable()]

    def add(self, command):
        """``command`` was run; ``command`` as it was typed."""
        self._at = -1
        if command.startswith(" "):
            return
        command = command.rstrip()
        if not command.isprintable():
            return
        if command in self.commands:
            self.commands.remove(command)
        self.commands.insert(0, command)
        del self.commands[self.KEPT:]
        self._removed.discard(command)

    def remove(self, command):
        if command in self.commands:
            self.commands.remove(command)
        self._removed.add(command)

    def step(self, line, by):
        """Ctrl+E (``by`` 1): the command before the one that is shown;
        Ctrl+X (-1): the one after it, and in the end the text that was there."""
        if self._at >= 0 and (self._at >= len(self.commands)
                              or line.value != self.commands[self._at]):
            self._at = -1               # another text since
        if self._at < 0:
            self._draft = line.value
        at = self._at + by
        if at < -1 or at >= len(self.commands):
            return False
        self._at = at
        line.set(self._draft if at < 0 else self.commands[at])
        return None

    def save(self, app):
        was, found = self._read()
        app.save(self.STATE, dict(was, version=1, commands=list(dict.fromkeys(
            self.commands + [c for c in found if c not in self._removed]))[:self.KEPT]), was)

    def show(self, app, _pane):
        """Alt+F8. Enter puts the command into the line; it does not run it."""
        at = 0
        while True:
            rows = list(self.commands)
            got = pick(app, text.t("commands.title"), rows, at, ("DELETE",),
                       text.t("commands.hint"))
            if got is None:
                return
            key, at = got
            if key == "ENTER":
                app.command_line.set(rows[at])
                return
            if at is not None:
                self.remove(rows[at])
            at = at or 0


# ---------------------------------------------------------------------------
# Enter
# ---------------------------------------------------------------------------

def entered(app, history, said):
    """Enter was pressed on the text ``said`` of the command line."""
    pane, line, console = app.pane, app.command_line, app.console
    command = said.strip()
    if not command:
        line.set("")
        return

    def back():
        if not line.value:
            line.set(said)

    if why_not(app, pane) is not None:
        # a prefix that needs no folder of the disk (``anywhere``: a site) also
        # works where no command can be given
        found = _PREFIX.match(command) if pane is not None else None
        handler = app.prefixes.get(found.group(1)) if found else None
        why = line_why(app, pane)
        if handler is not None and getattr(handler, "anywhere", False):
            line.set("")
            history.add(said)
            handler(app, pane, found.group(2).strip())
        elif why is not None:
            app.say(text.t(why), "warning")
        elif site_cd(command) is not None:
            line.set("")
            history.add(said)
            _go_there(app, pane, site_cd(command))
        elif app.remote_shells.run(said, pane, back):
            line.set("")
            history.add(said)
        return
    goes = console.shell.cd_of(command)
    found = None if goes is not None else _PREFIX.match(command)
    handler = app.prefixes.get(found.group(1)) if found else None
    if goes is None and handler is None:
        if console.run(command, pane, back):
            line.set("")
            history.add(said)
        return
    # the line is empty before a panel moves: a question about the way there
    # is asked only while the keys go to the panel
    line.set("")
    history.add(said)
    if handler is not None:
        handler(app, pane, found.group(2).strip())
    elif goes == "-":
        pane.back()
    else:
        at = place_of(app, pane, goes) if goes else \
            app.core.loc_local(os.path.expanduser("~"))
        if at is not None:
            pane.go(at, trust=places.typed(app.core, pane.location, goes) if goes
                    else places.NAMED)


def site_cd(command):
    """Where a ``cd`` typed on a site goes: the text of the folder, "" for the
    home folder there, "-" for the last one; None when ``command`` is no plain
    ``cd``, and the shell of the server gets it. One word, read as a ``sh``
    does, whatever this machine is: ``~/`` counts, and with ``$``, ``*``, an
    option or a second command only the server can tell."""
    head, rest = command[:3], command[3:].strip()
    if command == "cd":
        return ""
    if head not in ("cd ", "cd\t"):
        return None
    if rest[:3] == "-- ":
        rest = rest[3:].strip()
    elif rest[:1] == "-" and rest != "-":
        return None
    sh = shells.PosixShell("/bin/sh")
    if rest == "~":
        return ""
    if rest[:2] == "~/":
        said = sh.in_home(rest)
        return "~/" + said if said else said
    said = sh.literal(rest)
    # (in quotes "~/x" is a folder "~" here, and no home folder)
    return "./" + said if said and said[:2] == "~/" else said or None


def _go_there(app, pane, goes):
    """A ``cd`` on the site that ``pane`` shows. The text names a folder of that
    server and nothing else: no other site, no archive, no drive."""
    core, base = app.core, pane.location
    site, _folder = places.site_parts(core, base)
    if goes == "-":
        pane.back()
        return
    if goes == "" or goes.startswith("~/"):
        found = app.sites.state_of(site)
        base = None if found is None or not found.connected else found.home
        if base is None:
            app.say(text.t("remote.offline", site=cut_middle(text.shown(site), PATH)), "warning")
            return
        if not goes:
            pane.go(base, trust=places.NAMED)
            return
        goes = goes[2:]

    def there(at, said):
        if not said.startswith("/"):
            said = places.site_parts(core, at)[1].rstrip("/") + "/" + said
        return core.loc_parse("%s:%s%s" % (core.loc_scheme(at), site, said))
    try:
        at = there(base, goes)
    except (core.EngineError, UnicodeError, ValueError):
        app.say_error("invalid-name", goes)
        return
    pane.go(at, trust=places.typed(core, base, goes, there))


def place_of(app, pane, said):
    """The location a typed text names, from the folder of ``pane``; None
    after a message."""
    try:
        return app.core.loc_resolve(pane.location, said)
    except (app.core.EngineError, UnicodeError, ValueError):
        app.say_error("invalid-name", said)
        return None


def _place(app, pane, rest):
    """What the text after a prefix names, and how far it was chosen with it
    (``places.typed``); quotes are taken off."""
    said = app.console.shell.literal(rest) or rest
    if not said.strip():
        app.say_error("invalid-name")
        return None, None
    return place_of(app, pane, said), places.typed(app.core, pane.location, said)


def _open_archive(scheme):
    def go(app, pane, rest):
        if "!/" in rest:                # a place in the archive, as ConNAV writes it
            said = scheme + ":" + rest
            at = place_of(app, pane, said)
            if at is not None:
                pane.go(at, trust=places.typed(app.core, pane.location, said))
            return
        at, trust = _place(app, pane, rest)
        if at is not None:
            archive.enter(app, pane, at, trust)
    return go


def _open_file(which):
    def go(app, pane, rest):
        at, trust = _place(app, pane, rest)
        if at is not None:
            app.documents.use(which, pane, at, trust=trust)
    return go


# ---------------------------------------------------------------------------
# names into the line
# ---------------------------------------------------------------------------

def guarded(app, fn):
    """``fn`` for a key of the command line. The text there can be anything,
    and is read by rules of our own: when one of them fails the user gets a
    message, the line stays as it is, and no unsaved text goes down with it."""
    def call(*args):
        try:
            return fn(*args)
        except Exception as e:
            app._pump_failed(e, None)
            return None
    return call


def insert_word(app, value):
    """Put ``value`` into the command line as one word for the shell, and a
    blank after it. False, after a message, when there is no such word."""
    line, shell = app.command_line, app.console.shell
    # it takes the place of what is selected
    at, end = sorted((line.caret, line.caret if line.sel_anchor is None else line.sel_anchor))
    said = line.value
    try:
        before, word = shell.put(said[:at], value)
    except shells.NoWord as e:
        app.say(text.t(e.why, name=cut_middle(text.shown(value), PATH)), "warning", 6)
        return False
    if not shell.whole(said[:at]) or \
            not shell.takes(before, said[len(before):end], word, said[end:], " "):
        app.say(text.t("line.in_quotes"), "warning", 6)
        return False
    if len(before) < at:                # the word it stands in is written again
        line.sel_anchor, line.caret = len(before), end
    if not line.insert(word + " "):
        app.say(text.t("line.long"), "warning", 6)
        return False
    return True


def _insert_name(full):
    """Ctrl+Enter and Ctrl+F: the row under the cursor."""
    def insert(app, pane):
        row = pane.list.current()
        if why_not(app, pane) is not None or row is None or row is PENDING:
            return
        name = row[0]
        if full:
            try:
                name = app.core.loc_path(
                    app.core.loc_parent(pane.location) or pane.location
                    if (row[4] or 0) & places.PARENT else
                    app.core.loc_join(pane.location, name))
            except (app.core.EngineError, UnicodeError) as e:
                app.say_error(getattr(e, "code", "invalid-name"), name)
                return
        insert_word(app, name)
    return insert


def _insert_folder(app, pane):
    """The folder of ``pane``, which need not be the active one."""
    if why_not(app, app.pane) is None and why_not(app, pane) is None:
        insert_word(app, app.core.loc_path(pane.location))


# ---------------------------------------------------------------------------
# completion
# ---------------------------------------------------------------------------

def complete(app, history):
    """Ctrl+K: the commands that begin like it, and the paths
    the last word before the caret can become. A folder on a server is not
    listed because a half typed text names it (``fileops.completer``). On a
    site only the commands: the paths there are read by another shell."""
    line, pane, shell = app.command_line, app.pane, app.console.shell
    if line_why(app, pane) is not None:
        return
    before, after, here = line.value[:line.caret], line.value[line.caret:], pane.location
    commands = [c for c in history.commands if c.startswith(line.value) and c != line.value]
    tail = shell.tail(before) if why_not(app, pane) is None else None
    start, said = tail if tail is not None else (0, "")
    more = shell.open_rest(before, after)       # the rest of a quoted word goes with it
    if more is None:
        tail, more = None, 0

    def look():
        return completer(app, here, files=True)(said) if tail is not None else []

    def found(paths):
        if (line.value, line.caret) != (before + after, len(before)) or app.pane is not pane \
                or pane.location != here or app.overlay is not None:
            return                      # the user went on meanwhile
        rows = commands[:OFFERED] + paths
        if not rows:
            app.say(text.t("line.nothing"))
            return
        at = 0
        if len(rows) > 1:
            got = app.unasked(pick, app, text.t("line.complete.title"), rows, 0, (),
                              text.t("line.complete.hint"))
            if got is None:
                return
            at = got[1]
        if at < len(rows) - len(paths):
            line.set(rows[at])
            return
        try:
            word = shell.word(rows[at])
        except shells.NoWord as e:
            app.say(text.t(e.why, name=cut_middle(text.shown(rows[at]), PATH)), "warning", 6)
            return
        if not shell.takes(before[:start], before[start:] + after[:more], word, after[more:]):
            app.say(text.t("line.in_quotes"), "warning", 6)
            return
        line.set(before[:start] + word + after[more:])
        line.caret = start + len(word)

    found = guarded(app, found)
    app.work(look, done=found, failed=lambda e: found([]))


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------

def _folder_of(app):
    """What the command line shows as the folder it works in."""
    if app.pane is None:
        return ""
    at = app.pane.location
    parts = places.site_parts(app.core, at)
    return app.core.loc_path(at) or "" if parts is None else ":".join(parts)


def register(app):
    app.console = console = Console(app)
    history = CommandHistory()
    app.prefixes.update({"zip": _open_archive("zip"), "tar": _open_archive("tar"),
                         "view": _open_file("viewer"), "edit": _open_file("editor")})
    app.command_line = app.add(CommandLine(
        guarded(app, lambda said: entered(app, history, said)), lambda: line_why(app, app.pane),
        lambda: _folder_of(app)))
    app.command_line.drops = app.dnd
    app.save_hooks.append(history.save)
    app.quit_hooks.append(may_leave)
    app.close_hooks.append(close_all)

    def toggle(app, pane):
        if not app.remote_shells.toggle(pane):
            console.open(pane)

    def end(app, _window):
        if console.may_leave(app):
            console.end()

    def restart(app, pane):
        if console.may_leave(app):
            console.end()
            console.open(pane)

    add = app.add_command
    line = {"scope": "pane", "when": lambda app, pane: why_not(app, pane) is None}
    typed = {"scope": "pane", "when": lambda app, pane: bool(app.command_line.value)}
    add("line.history", history.show, keys=("ALT_F8",), menu="shell/20")
    add("line.older", lambda app, pane: history.step(app.command_line, 1), keys=("CTRL_E",),
        menu="shell/21")
    add("line.newer", lambda app, pane: history.step(app.command_line, -1), keys=("CTRL_X",),
        menu="shell/22")
    add("line.complete", guarded(app, lambda app, pane: complete(app, history)), keys=("CTRL_K",),
        menu="shell/23", **typed)
    # Ctrl+Enter is Enter in a terminal that does not tell them apart
    add("line.name", guarded(app, _insert_name(False)), keys=("CTRL_ENTER", "CTRL_P"), menu="shell/30", **line)
    add("line.path", guarded(app, _insert_name(True)), keys=("CTRL_F",), menu="shell/31", **line)
    # Ctrl+[ is Escape in most terminals
    add("line.folder", guarded(app, _insert_folder), keys=("CTRL_[",), menu="shell/32", **line)
    add("line.other_folder", lambda app, pane: _insert_folder(app, app.other_pane),
        keys=("CTRL_]",), menu="shell/33", **line)
    add("shell.toggle", toggle, keys=("CTRL_O",), menu="shell/40", scope="panels")
    add("shell.restart", restart, menu="commands/72", scope="panels")
    add("shell.panels", lambda app, _window: console.hide(), keys=("CTRL_O",),
        menu="terminal/10", scope=TerminalWindow)
    add("shell.end", end, menu="terminal/20", scope=TerminalWindow)
    add("shell.again", restart, menu="terminal/21", scope=TerminalWindow)
