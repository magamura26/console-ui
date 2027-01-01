"""The user menu (F2) and one command for each marked file (Ctrl+G).

There are two menus. The user's own is the state file ``usermenu``
(``core.state``). A folder can have one too, in the file ``LOCAL``: it is read
when F2 is pressed there, by the engine, and only when it is a regular file.
The format of both::

    {"version": 1,
     "items": [{"title": "Pack the marked files", "hotkey": "p",
                "command": "tar -czf ../backup.tgz !&"},
               {"title": "Compare the panels", "command": "diff -r !/ !#/"}]}

``title`` is shown, ``hotkey`` (one character, may be left out) runs the entry
while the menu is open, ``command`` is a line for the shell. In it:

    !.!   the name of the file under the cursor
    !/    the folder of the active panel
    !#/   the folder of the other panel
    !&    the names of the marked files, or of the one under the cursor, as
          words of their own
    !!    a "!"

A name gets into the line as one word for the shell (``core.shells``), so it is
data whatever is in it. A place where that word would not surely stay one,
inside quotes or after something like "$(", is refused (``Shell.whole``), and so
is the line when it is not read as it was written (``Shell.reads``). The
command then runs like one of the command line.

A name is one word for the shell ConNAV types into; what a program does with
that word is not covered. After a command that is known to read its arguments
as a command again (``cmd /c``, ``call``, ``eval``, ``ssh``, ...), or to run
what is in the brackets of "a[$(b)]" (``[[``, ``let``, ``read``, ...), there is
no place for a name (``core.shells``). That is a list of the known ones: an
entry that gives a name to another program which runs its argument, or its
input, as a command is the business of whoever wrote it. The right form for a
script is a name behind it, as an argument::

    sh -c 'prog "$1"' _ !.!

In the middle of a word (``out/!.!``) the name becomes a part of that word.
``!/!.!`` has nothing between the folder and the name: that is ``!//!.!``, or
``!/\\!.!`` for cmd.

The menu of a folder is written by whoever made the folder. Nothing in it does
anything until the user picks an entry. Its entries come after the user's own
and do not take a key from them, and its command is always shown in full
before it runs, like any command that was made for more than one file, unless
the option ``confirm_commands`` is off.
"""
import json

from console_ui.dialogs import form_dialog
from console_ui.screen import display_width
from console_ui.widgets_files import DIR, LINK, PENDING, SPECIAL

from .. import text
from ..core import places, shells, state
from ..ui.fit import cut_middle, wrapped
from ..ui.pick import pick
from ._console import PATH, why_not

__all__ = ["LOCAL", "Refused", "expand", "parse", "register"]

STATE = "usermenu"
LOCAL = "connav-menu.json"
MAX_FILE = 256 << 10
MAX_ITEMS = 200
MAX_TITLE = 100
MAX_COMMAND = 4096


class Refused(Exception):
    """The menu or the command cannot be used; the text says why."""


def _printable(said, most):
    return isinstance(said, str) and said.isprintable() and said.strip() and len(said) <= most


def parse(data, name):
    """The entries of a menu file that was read as JSON: ``[(title, hotkey
    or None, command), ...]``. ``Refused`` for anything wrong: a file that is
    half understood is not used at all. ``name`` is that of the file."""
    if not isinstance(data, dict) or data.get("version", 1) != 1 \
            or not isinstance(data.get("items"), list) or len(data["items"]) > MAX_ITEMS:
        raise Refused(text.t("usermenu.bad", name=name, most=MAX_ITEMS))
    out, taken = [], set()
    for i, item in enumerate(data["items"], 1):
        item = item if isinstance(item, dict) else {}
        title, key, command = item.get("title"), item.get("hotkey"), item.get("command")
        if not _printable(title, MAX_TITLE) or not _printable(command, MAX_COMMAND):
            raise Refused(text.t("usermenu.bad_entry", name=name, number=i))
        if key is not None:
            if not _printable(key, 1) or key.lower() in taken:
                raise Refused(text.t("usermenu.bad_key", name=name, number=i))
            taken.add(key.lower())
        out.append((title, key, command))
    return out


def expand(command, shell, current, here, other, marked):
    """``command`` with its placeholders replaced: ``(line, files)``, where
    ``files`` is the most names one placeholder stands for. ``current``: the
    name under the cursor or None; ``here`` and ``other``: the paths of the
    two folders, None when there is none for a shell; ``marked``: the marked
    names. ``Refused`` when one has no value, or none this shell can read."""
    out, files, at = "", 0, 0
    put = []                            # (start, end) of the names in ``out``
    table = (("!.!", [current] if current else [], "usermenu.no_file"),
             ("!#/", [other] if other else [], "usermenu.no_other"),
             ("!/", [here] if here else [], "usermenu.no_other"),
             ("!&", list(marked) or ([current] if current else []), "usermenu.no_file"))
    while at < len(command):
        if command.startswith("!!", at):
            out += "!"
            at += 2
            continue
        for mark, values, why in table:
            if command.startswith(mark, at):
                break
        else:
            out += command[at]
            at += 1
            continue
        if not values:
            raise Refused(text.t(why, mark=mark))
        if not shell.whole(out):
            raise Refused(text.t("usermenu.in_quotes", mark=mark))
        for i, value in enumerate(values):
            try:
                out, word = (out + " ", shell.word(value)) if i else shell.put(out, value)
            except shells.NoWord as e:
                raise Refused(text.t(e.why, name=cut_middle(text.shown(value), PATH))) from None
            # the word may be written again with a name that was in it
            put = [p for p in put if p[0] < len(out)] + [(len(out), len(out) + len(word))]
            out += word
        if mark in ("!.!", "!&"):
            files = max(files, len(values))
        at += len(mark)
    ends = [0] + [end for _start, end in put]
    starts = [start for start, _end in put] + [len(out)]
    if not shell.reads([out[a:b] for a, b in zip(ends, starts)], [out[a:b] for a, b in put]):
        raise Refused(text.t("usermenu.in_quotes", mark="!"))
    return out, files


# ---------------------------------------------------------------------------
# running one
# ---------------------------------------------------------------------------

def _names(app, pane):
    """``(name under the cursor or None, marked names)``; None after a
    message when the panel cannot tell yet."""
    row = pane.list.current()
    marked = pane.selected()
    if row is PENDING or marked is PENDING:
        app.say(text.t("usermenu.reading"), "warning")
        return None
    if row is not None and (row[4] or 0) & places.PARENT:
        row = None
    return None if row is None else row[0], \
        list(marked) if pane.list.selected_count() else []


def _folders(app, pane):
    """The paths of the two folders, None for one no command can use."""
    other = app.other_pane
    return (app.core.loc_path(pane.location),
            None if why_not(app, other) is not None else app.core.loc_path(other.location))


def _run(app, pane, line, show):
    """Run ``line``; with ``show`` it is shown in full before."""
    if show and app.options["confirm_commands"]:
        if not app.ask_yes(text.t("usermenu.run.title"), text.t("usermenu.run"),
                           [("", text.shown_command(line))], whole=True):
            return
    app.console.run(line, pane)


def run_entry(app, pane, command, local):
    names = _names(app, pane)
    if names is None:
        return
    try:
        line, files = expand(command, app.console.shell, names[0], *_folders(app, pane), names[1])
    except Refused as e:
        app.say(str(e), "warning", 6)
        return
    _run(app, pane, line, local or files > 1)


# ---------------------------------------------------------------------------
# F2
# ---------------------------------------------------------------------------

def read_local(app, at, away):
    """The entries of the menu file ``at``, [] when there is none. The panel
    shows the folder, so the way there is no question (``away``: that of the
    panel); a link is not followed. Waits for the disk."""
    core, engine = app.core, app.engine
    name = core.loc_name(at)
    try:
        flags = engine.stat(at, follow=False, away=away)[4] or 0
        if flags & (DIR | LINK | SPECIAL):
            raise Refused(text.t("usermenu.no_regular", name=name))
        reader = engine.reader(at, away=away)
        try:
            data = reader.read(0, MAX_FILE + 1)
        finally:
            reader.close()
    except core.EngineError as e:
        if e.code in places.GONE:
            return []
        raise Refused("%s: %s" % (name, text.error(e.code)), e.code) from None
    if len(data) > MAX_FILE:
        raise Refused(text.t("usermenu.large", name=name, most=MAX_FILE >> 10))
    try:
        found = json.loads(bytes(data).decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise Refused(text.t("usermenu.no_json", name=name)) from None
    return parse(found, name)


class _Menu:
    """The two menus while F2 shows them. ``rows`` and ``keys`` grow when
    the menu of the folder has been read."""

    def __init__(self):
        self.entries = []               # (title, hotkey or "", command, local)
        self.keys = {"F4"}

    def add(self, found, local):
        for title, key, command in found:
            if key is None or self.keys & {key, key.lower(), key.upper()}:
                key = ""                # the user's own menu has it
            else:
                self.keys |= {key, key.lower(), key.upper()}
            self.entries.append((title, key, command, local))

    def rows(self, cols):
        """What ``pick`` shows; a long command keeps its first word."""
        wide = min(40, cols // 3, max([len(title) for title, _k, _c, _l in self.entries] or [0]))
        out = []
        for title, key, command, local in self.entries:
            head = "%s %-1s  %s  " % (text.t("usermenu.local") if local else " ", key,
                                      cut_middle(text.shown(title), wide).ljust(wide))
            out.append((head, cut_middle(text.shown(command), cols - 8 - display_width(head))))
        return out

    def index(self, key):
        """The entry ``key`` runs."""
        for i, (_title, own, _command, _local) in enumerate(self.entries):
            if own and own.lower() == key.lower():
                return i
        return None


def show(app, pane):
    """F2."""
    here, menu = pane.location, _Menu()
    local = app.core.loc_join(here, LOCAL)
    data = state.load(STATE)
    if data is not None:
        try:
            menu.add(parse(data, STATE + ".json"), False)
        except Refused as e:
            app.say(str(e), "warning", 8)

    def read(found):
        menu.add(found, True)
        app.invalidate()

    def failed(e):
        if not isinstance(e, Refused):
            raise e
        app.say(e.args[0], "warning", 8)
        if len(e.args) > 1:
            pane.refused(e.args[1], False)

    app.work(read_local, app, local, pane.away, done=read, failed=failed)
    got = pick(app, text.t("usermenu.title"), lambda: menu.rows(app.cols), 0, menu.keys,
               text.t("usermenu.hint"))
    menu.add = lambda *_late: None
    if got is None or app.pane is not pane or pane.location != here:
        return
    key, at = got
    if key == "F4":
        if at is not None and menu.entries[at][3]:
            app.documents.use("editor", pane, local)
        else:
            edit(app, pane)
        return
    if key != "ENTER":
        at = menu.index(key)
    if at is not None:
        run_entry(app, pane, *menu.entries[at][2:])


def edit(app, pane):
    """The user's own menu in the editor; a first one is made when there is
    no file."""
    try:
        at = app.core.loc_local(state.path(STATE))
    except state.StateError as e:
        app.say(str(e), "danger", 6)
        return

    def ready():
        try:
            app.engine.stat(at, follow=False, away=places.mode(
                app.engine, app.core, at, frozenset(app.allowed), places.PICKED))
        except app.core.EngineError as e:
            if e.code not in places.GONE:
                raise
            return state.save(STATE, {"version": 1, "items": [
                {"title": text.t("usermenu.sample"), "hotkey": "l",
                 "command": app.console.shell.LIST}]})
        return None

    def then(why):
        if why is not None:
            app.say(text.t("state.not_saved", why=why), "danger", 6)
        elif app.pane is pane and app.overlay is None:
            app.documents.use("editor", pane, at, trust=places.PICKED)

    app.work(ready, done=then, failed=lambda e: app.say_error(
        getattr(e, "code", "internal"), getattr(e, "path", None) or at))


# ---------------------------------------------------------------------------
# Ctrl+G
# ---------------------------------------------------------------------------

class Apply:
    """One command for each marked file, one after the other."""

    def __init__(self):
        self.last = ""

    def ask(self, app, pane):
        names = _names(app, pane)
        if names is None:
            return
        files = names[1] or ([names[0]] if names[0] else [])
        if not files:
            app.say(text.t("files.nothing"))
            return
        got = form_dialog(app, text.t("apply.title"), [
            {"id": "command", "kind": "text", "label": text.t("apply.prompt"),
             "value": self.last}]
            + [{"kind": "label", "label": line} for line in wrapped(text.t("apply.about"))])
        if got is None or not got["command"].strip():
            return
        self.last = command = got["command"].strip()
        shell = app.console.shell
        here, other = _folders(app, pane)
        try:
            lines = [expand(command, shell, name, here, other, [name]) for name in files]
        except Refused as e:
            app.say(str(e), "warning", 6)
            return
        if not lines[0][1]:
            app.say(text.t("apply.no_file"), "warning", 6)
            return
        try:
            line = shell.join([line for line, _files in lines])
        except shells.NoGroup:
            app.say(text.t("apply.apart"), "warning", 8)
            return
        _run(app, pane, line, len(files) > 1)


def register(app):
    when = {"when": lambda app, pane: why_not(app, pane) is None}
    app.add_command("usermenu.show", show, keys=("F2",), menu="shell/10", **when)
    app.add_command("usermenu.apply", Apply().ask, keys=("CTRL_G",), menu="shell/11", **when)
