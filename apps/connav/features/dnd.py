"""Drag and drop: files from a panel to where the pointer lets them go, and
the paths a terminal pastes when files are dropped on it from outside.

``ui.pane.PaneList`` is the source, and it is a target with its folders and
its archives; the command line, a file window and a window with a shell are
targets too (``drop_accepts`` and ``on_drop`` of ``ui.cmdline``, ``ui.viewer``
and ``ui.shellview``). All of them hand what was dropped to ``app.dnd``.

What a drag carries is a ``Load``: the folder and the names, taken when the
drag began. What the panel shows later does not change it.

A drop on a panel starts nothing. It opens a menu where the pointer is, and
only its Copy, Move or Link makes a job, with the rules the Options menu has
for F5 and F6. A key that was typed before the menu could be seen does not
answer it. ``DragAndDrop._start`` is the one way from a menu here to a job: it
looks at the folder again when the choice is made (``fileops.settle``).

A path that is pasted is one that nobody named: it is looked at with the check
of the panels (``places.way``), so one that leads to a server is a text like
any other. The text goes into the command line in every case, at once; only
when every line of it is something that is there, a menu says what else can be
done with it.
"""
import os
import re
import shlex

from console_ui.keyboard import MOD_ALT, MOD_CTRL, MOD_SHIFT
from console_ui.menus import popup_menu

from .. import text
from ..core import places, shells
from ..ui.fit import cut_left, cut_middle
from ..ui.jobs_view import count_of
from . import fileops
from ._console import why_not
from .shell import guarded, insert_word

__all__ = ["DragAndDrop", "Load", "pasted_paths", "register"]

_WINDOWS = os.name == "nt"
#: Columns of a folder in the first row of the menu.
WIDE = 40
#: Lines of a pasted text that are looked at, and the characters it may have.
LINES, PASTED = 500, 200000
#: Names for a shell or the command line in one drop.
WORDS = 200


class Load:
    """What is dragged. ``flags``: the flags of the rows, in the order of
    ``names``; ``away``: that of the pane. ``get("label")``: what is drawn at
    the pointer."""

    def __init__(self, core, pane, names):
        self.pane, self.here, self.names = pane, pane.location, names
        self.flags = [fileops.flags_of(pane, name) for name in names]
        self.sources = [core.loc_join(self.here, name) for name in names]
        self.away = pane.away
        # those a program gets: of the rows of a temp panel the entries
        self.real = [pane.app.temp.real(at) for at in self.sources]
        self.local = all(core.loc_scheme(at) == "file" for at in self.real)
        #: Is one of them on an SFTP site? Those have no path a shell or a
        #: program of this machine could take: a drop there says so.
        self.site = any(places.site_of(core, at) is not None for at in self.real)


def register(app):
    app.dnd = DragAndDrop(app)


class DragAndDrop:
    def __init__(self, app):
        self.app = app

    # ---- a drag ------------------------------------------------------------------
    def begin(self, pane, names):
        """The payload of a drag of ``names``, or None for no drag."""
        if pane.held or not names:
            return None
        try:
            load = Load(self.app.core, pane, names)
        except (self.app.core.EngineError, UnicodeError):
            return None                 # a name no command could work on
        return {"load": load, "label": cut_middle(text.shown(names[0]), 30)
                if len(names) == 1 else count_of(names)}

    @staticmethod
    def of(payload):
        """The ``Load`` in a payload; None for a drag of something else."""
        load = payload.get("load") if isinstance(payload, dict) else None
        return load if isinstance(load, Load) else None

    # ---- a drop on a panel -----------------------------------------------------------
    def on_pane(self, payload, pane, name, x, y, mods):
        """``name``: the folder or the archive under the pointer, None for
        the folder of the panel."""
        app, core, load = self.app, self.app.core, self.of(payload)
        if load is None or pane.held:
            return
        try:
            at = pane.location
            if pane.temp is not None and name is None:
                if self._same(at, load.here):
                    app.say(text.t("drop.same"), "warning")
                else:
                    app.temp.add(pane.temp, load.sources, True, load.away)
                return
            if name == "..":
                at = core.loc_parent(at)
            elif name is not None:
                kind = None if fileops.flags_of(pane, name) & places.DIR else core.archive_kind(name)
                at = app.temp.real(core.loc_join(at, name))
                if kind is not None:
                    at = core.loc_archive(at, kind)
        except (core.EngineError, UnicodeError) as e:
            app.say_error(getattr(e, "code", "invalid-name"), getattr(e, "path", None))
            return
        if at is None or self._same(at, load.here) or any(self._same(at, s) for s in load.sources):
            app.say(text.t("drop.same"), "warning")
            return
        if fileops.refused(app, at):
            return
        if load.pane.temp is not None and load.pane.location == load.here:
            waits = app.temp.held_of(load.pane, load.names)
            if waits:                   # as for F5: first the entries themselves
                app.temp.confirm(load.pane, waits)
                return
        # the folder that is open is one the user chose, one below it is not,
        # and nobody typed either
        trust = places.PICKED if name is None else None
        packed = not load.local or core.loc_scheme(at) != "file"
        kinds = [("copy", True), ("move", not fileops.fixed(app, load.here)), ("link", not packed)]
        kind = self._ask(x, y, count_of(load.names), at, kinds, mods)
        if kind is not None:
            self._start(kind, load.sources, load.flags, load.away, (load.here,), at, trust,
                        lambda folder, name: fileops.unmark(load.pane, load.here, load.names,
                                                            folder, name))

    def _same(self, a, b):
        return places.folded(a) == places.folded(b)

    def _ask(self, x, y, what, at, kinds, mods=0):
        """The menu of a drop: "copy", "move", "link" or None. ``mods``
        choose the entry that is the first one, as in other file managers."""
        first = "link" if mods & MOD_ALT or mods & MOD_CTRL and mods & MOD_SHIFT else \
            "move" if mods & MOD_SHIFT else "copy"
        kinds = sorted(kinds, key=lambda kind: kind[0] != first)
        items = [{"label": self._plain(text.t("drop.head", what=what,
                                              to=cut_left(text.shown(at), WIDE))),
                  "disabled": True}, None]
        items += [{"label": text.t("drop." + kind), "kind": kind, "disabled": not on}
                  for kind, on in kinds]
        items += [None, {"label": text.t("drop.cancel")}]
        got = self.app.unasked(popup_menu, self.app, x, y, items)
        return None if got is None else got.get("kind")

    @staticmethod
    def _plain(said):
        return said.replace("&", " ")   # it marks a letter in a menu

    def _start(self, kind, sources, flags, away, froms, at, trust,
               done=lambda folder, name: None):
        """The job, by the way of F5, F6 and Alt+F6. ``away``: the links on
        the ways to ``sources`` (``places.Way``); ``froms``: the folders
        the sources are in; ``done(folder, name)`` makes what is called at its
        end."""
        app, options = self.app, self._options(kind, flags)

        def start(folder, name, way):
            if name is not None:
                options["name"] = name
            fileops.remember(app, folder)
            changed = (folder,) + tuple(froms) if kind == "move" else (folder,)
            ended = done(folder, name)

            def go():
                app.board.submit(kind, sources, folder, away=places.both(away, way),
                                 what=count_of(sources), folders=changed, done=ended, **options)
            if kind == "link":
                go()
            else:
                app.console.make_way(sources if kind == "move" else (), go)

        fileops.settle(app, at, trust, False, start)

    def _options(self, kind, flags=()):
        if kind == "link":
            options = {"link": "symbolic"}
            options.update(fileops.link_folder(flags))
            return options
        return {"exists": fileops.usual_rule(self.app), "keep_times": True}

    # ---- a drop on something else ----------------------------------------------------
    def _paths(self, load):
        """The paths of ``load`` for a program; None after a message."""
        app = self.app
        if len(load.names) > WORDS:
            app.say(text.t("drop.many", count=WORDS), "warning")
            return None
        try:
            return [app.core.loc_path(at) for at in load.real]
        except (app.core.EngineError, UnicodeError) as e:
            app.say_error(getattr(e, "code", "invalid-name"), getattr(e, "path", None))
            return None

    def _on_site(self, load):
        """True, after a message, for names of an SFTP site: a shell or a
        program of this machine has no path for them."""
        if load is None or not load.site:
            return False
        self.app.say(text.t("drop.site"), "warning", 6)
        return True

    def on_line(self, payload):
        """On the command line: the paths, each as one word, or none. The
        words are for the shell of this machine, so none on the line of a
        site."""
        load, line = self.of(payload), self.app.command_line
        if self._on_site(load):
            return
        why = why_not(self.app, self.app.pane)
        if why is not None:
            self.app.say(text.t(why), "warning", 6)
            return
        paths = None if load is None or not load.local else self._paths(load)
        if paths is None:
            return
        was = line.value, line.caret, line.sel_anchor
        for path in paths:
            if not guarded(self.app, insert_word)(self.app, path):
                if line.value != was[0]:
                    line.set(was[0])
                line.caret, line.sel_anchor = was[1:]
                return

    def on_file(self, payload, window):
        """On a file window: the file in a window of its own, to view or to
        edit as that one does."""
        load = self.of(payload)
        if load is not None and self.is_file(payload):
            self.app.documents.use("editor" if window.editing else "viewer", load.pane,
                                   load.real[0], trust=self.app.temp.trust(load.sources[0]))

    def is_file(self, payload):
        load = self.of(payload)
        return load is not None and len(load.names) == 1 and not load.flags[0] & places.DIR

    def on_session(self, payload, window):
        """On a window with a shell or a program: the paths as if they were
        typed there, without an Enter. Unless it is known that the shell waits
        with an empty line this is asked about, whatever the names are: a
        program may take each character as a command."""
        app, load, runner = self.app, self.of(payload), window.runner
        if self._on_site(load):
            return
        paths = None if load is None or not load.local else self._paths(load)
        if paths is None or not runner.running:
            return
        words = []
        for path in paths:
            try:
                words.append(runner.shell.word(path))
            except shells.NoWord as e:
                app.say(text.t(e.why, name=cut_middle(text.shown(path), 40)), "warning", 6)
                return
        said = " ".join(words) + " "
        if not runner.shell.sendable(said):
            app.say(text.t("line.long"), "warning", 6)
            return
        doing = runner.doing
        if doing is not None and not app.ask_yes(
                text.t("drop.session.title"),
                text.t("drop.session.ask", why=text.t("drop.session." + doing)),
                [("", text.shown(word)) for word in words]):
            return
        if runner.running:
            window.on_paste(said, app)
            app.desk.lift(app.desk_mode.window_of(window))

    # ---- files from outside --------------------------------------------------------
    def pasted(self, pane, before, said):
        """``said`` was pasted into the command line, which was ``before``.
        Is it a list of files?"""
        app, core, line = self.app, self.app.core, self.app.command_line
        if before or why_not(app, pane) is not None or len(said) > PASTED:
            return
        paths = pasted_paths(said)
        if not paths or len(paths) > LINES:
            return
        try:
            found = [core.loc_local(path) for path in paths]
        except (core.EngineError, UnicodeError, ValueError):
            return
        now, here, allowed = line.value, pane.location, frozenset(app.allowed)

        def look():
            """The flags of each and the links on the ways, None when one of
            them is not there or leads somewhere else."""
            flags, away = [], ()
            for at in found:
                way = places.way(app.engine, core, at, allowed)
                if way.block is not None or way.missing is not None or way.error is not None:
                    return None
                flags.append(app.engine.stat(at, follow=True, away=way.away)[4] or 0)
                away = places.both(away, way.away)
            return flags, away

        def looked(what):
            if what is not None:
                app.when_free(offer, *what)

        def offer(flags, away):
            if (line.value, pane.location, app.pane) != (now, here, pane) or pane.held:
                return                  # the user went on meanwhile
            self._offer(pane, found, flags, away)

        app.work(look, done=looked, failed=lambda e: None)

    def _offer(self, pane, found, flags, away):
        """Nobody asked for this menu: its first entry changes nothing, and
        none has a letter."""
        app, core, here = self.app, self.app.core, pane.location
        other = not any(self._same(core.loc_parent(at) or "", here) or self._same(at, here)
                        for at in found) and not fileops.fixed(app, here)
        what = cut_middle(text.shown(core.loc_name(found[0]) or found[0]), 30) \
            if len(found) == 1 else count_of(found)
        items = [{"label": self._plain(text.t("paste.head", what=what)), "disabled": True}, None,
                 {"label": text.t("paste.leave")},
                 {"label": text.t("paste.copy"), "kind": "copy", "disabled": not other},
                 {"label": text.t("paste.move"), "kind": "move", "disabled": not other}]
        if len(found) == 1:
            items.append({"label": text.t("paste.go"), "kind": "go"})
        got = popup_menu(app, pane.list.x + 2, pane.list.y + 2, items)
        kind = None if got is None else got.get("kind")
        if kind is None:
            return
        app.command_line.set("")
        if kind != "go":
            froms = dict.fromkeys(core.loc_parent(at) or at for at in found)
            self._start(kind, found, flags, away, froms, here, places.PICKED)
        elif flags[0] & places.DIR:
            pane.go(found[0])
        else:
            pane.go(core.loc_parent(found[0]), core.loc_name(found[0]))


_QUOTED = re.compile(r'"([^"]*)"(?:\s+|\Z)|([^\s"]+)(?:\s+|\Z)')


def pasted_paths(said):
    """The full paths ``said`` is a list of, one on each line, or None. A
    terminal writes a path as it is, in quotes, or several of them in one line
    with quotes or, for a sh, backslashes. Asks nobody whether they are there."""
    out = []
    for line in said.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.strip(" \t")
        if not line:
            continue
        if _WINDOWS:
            parts, at = [line], 0
            if '"' in line:
                parts = []
                while at < len(line):
                    m = _QUOTED.match(line, at)
                    if m is None:
                        return None
                    parts.append(m[1] if m[1] is not None else m[2])
                    at = m.end()
        elif re.search(r"['\"\\]", line):
            try:
                parts = shlex.split(line)
            except ValueError:
                return None
        else:
            parts = [line]
        if not parts or not all(map(_full, parts)):
            return None
        out += parts
    return out or None


def _full(path):
    """Is ``path`` one of a disk, from its root down? By its text: a path
    with two separators in front names a server."""
    if _WINDOWS:
        return re.match(r"[A-Za-z]:[\\/]", path) is not None
    return path.startswith("/") and not path.startswith("//")
