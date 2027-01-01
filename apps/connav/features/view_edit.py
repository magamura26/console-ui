"""F3 and F4: the viewer and the editor, ConNAV's own (ConVU) or other programs.

``Choice`` (``app.programs``) is what the user set: for the viewer and for the
editor "builtin" or "external" with a command, and the associations, which
say for a mask what Enter, F3 and F4 do. It is stored in the ``connav`` block
of the config file. F3 and F4 use the chosen one, Alt+F3 and Alt+F4 the other.

``Documents`` (``app.documents``) opens files in windows of ConNAV. Before a
file is opened the way to it is looked at, as for a folder: one that leads to
a server nobody chose is asked about. No file of the user is opened by its path
here: the engine reads it, with the links the user said yes to
(``EngineSource``), and its first bytes are waited for on a worker thread, so
that the window opens with the right page. To edit a file it is copied to a
private place first (``features._outside``), ConVU edits the copy, and each
save is sent back (``features._save``). Only another program gets the path of a
file of the disk (``Outside.run``).

The quick view (Ctrl+Q) and the history of viewed and edited files (Alt+F11)
are here too.
"""
import threading
import time

from console_ui.bytesource import PENDING
from console_ui.dialogs import form_dialog
from console_ui.widgets_files import BROKEN, SPECIAL

from .. import text
from .._convu import embed
from ..core import engine as _engine
from ..core import places, programs, state
from ..ui import masks, viewer
from ..ui.desk import LeftOut, WindowKind
from ..ui.jobs_view import meets
from ..ui.pick import pick
from ..ui.quickview import QuickView, QuickWindow
from ..ui.viewer import DocumentWindow
from . import fileops
from ._outside import NoRoom, Outside
from ._save import Changed, Saver, Seen, look_at
from .fileops import refused

__all__ = ["Choice", "Documents", "FileHistory", "register"]

#: What an association may say in the place of a command.
SYSTEM, BUILTIN = "<system>", "<builtin>"
#: The parts of an association: what Enter, F3 and F4 do.
PARTS = ("enter", "view", "edit")
#: Associations and files of the history that are kept.
KEPT = 200
#: Seconds the first bytes of a file may take before the window opens without
#: them, and the bytes that are waited for: ConVU looks at that many, and it
#: shows Markdown only when it has all of it.
FIRST_SECONDS = 20.0
FIRST_BYTES, MARKDOWN_BYTES = 64 * 1024, 2 * 1024 * 1024
#: What a file is not, of the flags of a row.
NO_FILE = places.DIR | places.LINK | SPECIAL | BROKEN
#: What the editor takes, of the answers of ``embed.describe``.
TEXTS = ("text", "markdown")
MARKDOWN = (".md", ".markdown", ".mkd", ".mdown", ".mdx")


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

class Choice:
    """The settings ``viewer``, ``viewer_command``, ``viewer_window``, the
    same for ``editor``, and ``associations``: a list of ``{"mask",
    "enter", "view", "edit", "window"}``, the first that fits counts."""

    def __init__(self, app):
        self.app = app
        self._data = state.settings()

    def external(self, which):
        """Did the user choose another program for the "viewer"/"editor"?"""
        return self._data.get(which) == "external"

    def command(self, which):
        """``(command, does it open its own window?)``"""
        said = self._data.get(which + "_command")
        own = self._data.get(which + "_window")
        if not isinstance(said, str) or not said.strip():
            said, usual = programs.default(which)
        else:
            usual = False
        return said, own if isinstance(own, bool) else usual

    @property
    def associations(self):
        found = self._data.get("associations")
        out = []
        for one in found if isinstance(found, list) else []:
            if isinstance(one, dict) and isinstance(one.get("mask"), str) \
                    and 0 < len(one["mask"]) <= masks.LONGEST:
                entry = {part: one[part] if isinstance(one.get(part), str) else ""
                         for part in PARTS}
                entry.update(mask=one["mask"], window=one.get("window") is not False)
                out.append(entry)
        return out[:KEPT]

    def rule(self, name, part):
        """``(what, own window)`` of the first association for ``name`` that
        says something for ``part``, or None."""
        core = self.app.core
        for one in self.associations:
            try:
                if one[part].strip() and core.mask_match(one["mask"], name):
                    return one[part].strip(), one["window"]
            except (core.EngineError, UnicodeError, ValueError):
                pass
        return None

    def hold(self, values):
        """``values`` hold from now on; the caller writes them."""
        self._data.update(values)

    def change(self, values):
        """Set ``values`` (None takes one out) and write them, on a worker."""
        self.hold(values)

        def written(why):
            if why is not None:
                self.app.say(text.t("state.not_saved", why=why), "danger", 6)

        self.app.work(state.change_settings, dict(values), done=written)

    # ---- the dialogs ------------------------------------------------------------------
    def fields(self, app):
        """The fields about viewer and editor, of the dialog below and of the
        page in Preferences."""
        fields = []
        for which in ("viewer", "editor"):
            fields += [
                {"id": which, "kind": "radio", "label": text.t("programs." + which),
                 "value": "external" if self.external(which) else "builtin",
                 "choices": [(v, text.t("programs." + v)) for v in ("builtin", "external")]},
                self._command_field(app, which),
                {"id": which + "_window", "kind": "check", "label": text.t("programs.window"),
                 "value": self.command(which)[1]},
                {"kind": "label", "label": text.t(
                    "programs.default", command=text.shown(programs.default(which)[0]))}]
        fields.append({"kind": "label", "label": text.t("programs.about")})
        return fields

    @staticmethod
    def wrong(got):
        """``(why, field)`` for a command of the fields that is none."""
        for which in ("viewer", "editor"):
            why = _bad(got[which + "_command"])
            if why:
                return why, which + "_command"
        return None

    def values(self, which, got):
        """The settings that ``got`` says for the "viewer" or the "editor"."""
        said = text.unshown(got[which + "_command"],
                            self._data.get(which + "_command") or "").strip()
        # without a command of the user the box is about the default one,
        # which may be another program tomorrow
        usual = False if said else programs.default(which)[1]
        own = got[which + "_window"]
        return {which: got[which], which + "_command": said or None,
                which + "_window": own if own != usual else None}

    def ask(self, app, _pane):
        """Options > Viewer and editor."""
        got = form_dialog(app, text.t("programs.title"), self.fields(app), validate=self.wrong)
        if got is None:
            return
        values = {}
        for which in ("viewer", "editor"):
            values.update(self.values(which, got))
        self.change(values)

    def _command_field(self, app, which):
        """The field of a command. F4 picks its program on the disk, where a
        panel has a folder of the disk open; what follows the program in the
        command stays."""
        def at_of(said):
            path = programs.named(said)
            return None if path is None else app.core.loc_local(path)

        def took(said, location):
            path = app.core.loc_path(location)
            if text.shown(path) != path:
                raise ValueError(path)      # the field shows no such name as it is
            return programs.with_program(said, path)

        browse = next(filter(None, (
            fileops.browser(app, pane.location, "open", text.t("programs." + which), at_of, took,
                            programs.PROGRAMS)
            for pane in (app.pane, app.other_pane) if pane is not None)), None)
        field = {"id": which + "_command", "kind": "text", "label": text.t("programs.command"),
                 "value": text.shown(self._data.get(which + "_command") or "")}
        if browse is not None:
            field.update(kind="path", complete=lambda said: [], browse=browse)
        return field

    def ask_associations(self, app, _pane):
        """Options > File associations."""
        at = 0
        while True:
            known = self.associations
            rows = [("%-16s " % text.shown(one["mask"]), "  ".join(
                "%s: %s" % (text.t("assoc.short." + part), one[part])
                for part in PARTS if one[part])) for one in known]
            got = pick(app, text.t("assoc.title"), rows, at, ("INSERT", "DELETE", "u"),
                       text.t("assoc.hint"))
            if got is None:
                return
            key, index = got
            at = index or 0
            if key == "INSERT":
                new = self._ask_one(app, None)
                if new is not None:
                    known.insert(at, new)
            elif index is None:
                continue
            elif key == "DELETE":
                del known[index]
            elif key == "u":
                if index:
                    known.insert(index - 1, known.pop(index))
                    at = index - 1
            else:
                new = self._ask_one(app, known[index])
                if new is not None:
                    known[index] = new
            self.change({"associations": known[:KEPT] or None})

    def _ask_one(self, app, one):
        one = one or {"mask": "", "enter": "", "view": "", "edit": "", "window": True}

        def wrong(got):
            mask = got["mask"].strip()
            why = masks.wrong(app.core, mask) if mask else text.error("invalid-mask")
            if why is not None:
                return why
            for part in PARTS:
                why = got[part].strip() not in (SYSTEM, BUILTIN) and _bad(got[part])
                if why:
                    return why
            return None

        got = form_dialog(app, text.t("assoc.title"), [
            {"id": "mask", "kind": "text", "label": text.t("mask.label"),
             "value": text.shown(one["mask"])}]
            + [{"id": part, "kind": "combo", "label": text.t("assoc." + part),
                "value": text.shown(one[part]), "history": [SYSTEM, BUILTIN]}
               for part in PARTS]
            + [{"id": "window", "kind": "check", "label": text.t("programs.window"),
                "value": one["window"]},
               {"kind": "label", "label": text.t("assoc.about")}],
            validate=wrong)
        if got is None:
            return None
        new = {part: text.unshown(got[part], one[part]).strip() for part in ("mask",) + PARTS}
        new["window"] = got["window"]
        return new


def _bad(command):
    """Why a text of the user is no command, or None. An empty one is fine."""
    if not command.strip():
        return None
    try:
        programs.split(command)
    except programs.BadCommand:
        return text.t("programs.wrong")
    return None


# ---------------------------------------------------------------------------
# the history
# ---------------------------------------------------------------------------

class FileHistory:
    """The files that were viewed and edited, the newest first. State file
    ``views``: ``{"version": 1, "files": [["view" or "edit", location],
    ...]}``. Nothing here looks a file up; one is opened when the user picks
    it, and then its way is looked at."""

    STATE = "views"

    def __init__(self):
        self.files = self._read()[1][:KEPT]
        self._removed = set()

    def _read(self):
        data = state.load(self.STATE)
        data = data if isinstance(data, dict) else {}
        found = data.get("files")
        return data, [(f[0], f[1]) for f in (found if isinstance(found, list) else [])
                      if isinstance(f, list) and len(f) == 2 and f[0] in ("view", "edit")
                      and isinstance(f[1], str) and f[1]]

    def add(self, how, location):
        entry = (how, location)
        if entry in self.files:
            self.files.remove(entry)
        self.files.insert(0, entry)
        del self.files[KEPT:]
        self._removed.discard(entry)

    def save(self, app):
        was, found = self._read()
        files = list(dict.fromkeys(self.files + [f for f in found if f not in self._removed]))
        app.save(self.STATE, dict(was, version=1, files=[list(f) for f in files[:KEPT]]), was)

    def show(self, app, pane):
        """Alt+F11."""
        at = 0
        while True:
            rows = list(self.files)
            got = pick(app, text.t("views.title"),
                       [(text.t("views." + how) + "  ", at_) for how, at_ in rows], at,
                       ("DELETE",), text.t("views.hint"))
            if got is None:
                return
            key, at = got
            if key == "DELETE":
                if at is not None:
                    self.files.remove(rows[at])
                    self._removed.add(rows[at])
                at = at or 0
                continue
            how, location = rows[at]
            app.documents.use("viewer" if how == "view" else "editor", pane, location,
                              trust=places.PICKED)
            return


# ---------------------------------------------------------------------------
# opening
# ---------------------------------------------------------------------------

def reach(app, at, trust, then, absent=None, lost=None, blocked=None):
    """Look at the way to the file ``at``, off the loop thread, and call
    ``then(away)``, or ``absent(away)`` when there is none; ``away``: how the
    file has to be opened now (see ``places.Way``). A way that leads to a
    server the user did not choose is asked about. A link in an archive is
    not opened. ``lost()`` is called when it comes to nothing, after a
    message. ``blocked(ask)`` decides whether and when ``ask()``, the question
    about a link, comes; by default when no dialog is open."""
    core, engine = app.core, app.engine
    allowed = frozenset(app.allowed)

    def nothing(code=None):
        if code is not None:
            app.say_error(code, at)
        if lost is not None:
            lost()

    def look():
        found = places.way(engine, core, at, allowed, trust)
        if found.block is not None or found.missing is not None:
            return found, 0, None
        if found.error is not None:
            raise core.EngineError(found.error, 0, found.at, None, found.error)
        try:
            if core.loc_archive_parts(at) is not None and \
                    (engine.stat(at, follow=False, away=found.away)[4] or 0) & places.LINK:
                return found, places.LINK, places.held(engine, core, at, found.away)
            return found, (engine.stat(at, follow=True, away=found.away)[4] or 0) & places.DIR, \
                None
        except core.EngineError as e:
            if e.code in places.GONE:
                found.missing = at
                return found, 0, None
            raise

    def looked(result):
        found, flags, said = result
        places.allow(app.allowed, found.passed)
        if found.block is not None:
            if blocked is None:
                app.when_free(ask, found.block)
            else:
                blocked(lambda: ask(found.block))
        elif found.missing is not None:
            if absent is not None and found.missing == at:
                absent(found.away)
            else:
                nothing("not-found")
        elif flags & places.DIR:
            nothing("is-a-directory")
        elif flags & places.LINK:
            app.say_link(core.loc_name(at), said)
            nothing()
        else:
            then(found.away)

    def ask(block):
        said, rows = places.question(block)
        if app.ask_yes(text.t("view.ask.title"), said, rows, whole=True):
            places.allow(app.allowed, (block,))
            reach(app, at, trust, then, absent, lost, blocked)
        else:
            nothing()

    def failed(e):
        app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None) or at)
        nothing()

    app.work(look, done=looked, failed=failed)


def first_bytes(source, name):
    """Wait until ``source`` has what ConVU asks for first. On a worker."""
    news = threading.Event()

    def told(_source, _what):
        news.set()

    source.subscribe(told)
    try:
        end = time.monotonic() + FIRST_SECONDS
        at = 0
        while source.error is None and time.monotonic() < end:
            news.clear()
            if source.opened:
                want = FIRST_BYTES
                if name.lower().endswith(MARKDOWN) and source.size <= MARKDOWN_BYTES:
                    want = MARKDOWN_BYTES
                want = min(want, source.size)
                while at < want:
                    data = source.read(at, want - at)
                    if data is PENDING or not data:
                        break
                    at += len(data)
                if at >= want:
                    return
            news.wait(0.2)
    finally:
        source.unsubscribe(told)


class Documents:
    """The windows with files. See the module text."""

    def __init__(self, app):
        self.app = app
        self.history = FileHistory()
        self.saver = Saver(app, self)
        self._asked = None              # what is being opened
        self._made = 0

    @property
    def windows(self):
        return [w.child for w in self.app.desk.wins if isinstance(w.child, DocumentWindow)]

    # ---- F3, F4 and their others ------------------------------------------------------------
    def of_row(self, which, pane, other=False):
        """F3 and F4 on the row under the cursor."""
        app = self.app
        row = None if pane.held else pane.list.current()
        if row is None or row is PENDING or (row[4] or 0) & places.PARENT:
            app.say(text.t("files.closed" if pane.held else "files.nothing"))
            return
        try:
            at = app.core.loc_join(pane.location, row[0])
        except (app.core.EngineError, UnicodeError) as e:
            app.say_error(getattr(e, "code", "invalid-name"), row[0])
            return
        if (row[4] or 0) & places.DIR and not (row[4] or 0) & places.LINK:
            if which == "viewer" and not other:
                app.sizes.count(pane, row[0], at)
            else:
                app.say_error("is-a-directory", at)
            return
        # of a temp panel the entry the row stands for
        at, trust = app.temp.real(at), app.temp.trust(at)
        if (row[4] or 0) & places.LINK and app.core.loc_archive_parts(at) is not None:
            # also where the archive cannot be changed
            app.work(places.held, app.engine, app.core, at, pane.away,
                     done=lambda said: app.say_link(row[0], said))
            return
        self.use(which, pane, at, other, trust)

    def use(self, which, pane, at, other=False, trust=None, line=None, instead=None, new=False,
            offset=None):
        """Open the file ``at`` with the viewer or the editor (``which``)
        the user chose, or with the ``other`` one. ``instead``: the window
        that shows it now; it is shown in its place. ``line`` or ``offset``:
        what the page begins with."""
        app = self.app
        name = app.core.loc_name(at)
        rule = None if other else app.programs.rule(name, "view" if which == "viewer" else "edit")
        what, window = rule or (BUILTIN, True)
        if rule is None and app.programs.external(which) != bool(other):
            what, window = app.programs.command(which)
        self.do(what, window, which, pane, at, trust, line, instead, new, offset)

    def do(self, what, window, which, pane, at, trust=None, line=None, instead=None, new=False,
           offset=None):
        """Open ``at`` with ``what``: ``BUILTIN``, ``SYSTEM`` or a command."""
        app = self.app
        edit = which == "editor"
        if edit and what != SYSTEM and refused(app, at):
            return
        self.history.add("edit" if edit else "view", at)
        if what == BUILTIN:
            self.open(pane, at, edit, trust, instead, new, (line, offset))
            return

        def start(away, new=False):
            app.outside.run(at, None if what == SYSTEM else what, window, line,
                            back=edit or what == SYSTEM, new=new, away=away)

        reach(app, at, trust, start, (lambda away: start(away, True)) if new else None)

    def system(self, pane):
        """Shift+Enter: what the system has for the file."""
        row = None if pane.held else pane.list.current()
        if row is None or row is PENDING or (row[4] or 0) & places.PARENT:
            app = self.app
            app.say(text.t("files.nothing"))
            return
        at, temp = self.app.core.loc_join(pane.location, row[0]), self.app.temp
        self.do(SYSTEM, True, "viewer", pane, temp.real(at), temp.trust(at))

    def opener(self, app, pane, location, row):
        """Enter on a file: its association, if there is one."""
        rule = app.programs.rule(row[0], "enter")
        if rule is None:
            return False
        self.do(rule[0], rule[1], "viewer", pane, location)
        return True

    def maker(self, _app, pane, location):
        """Shift+F4: the editor on a file that need not be there."""
        self.use("editor", pane, location, new=True)
        return True

    # ---- a window ------------------------------------------------------------------------------
    def open(self, pane, at, edit=False, trust=None, instead=None, new=False,
             place=(None, None)):
        """Show the file ``at`` in a window; ``edit``: in the editor."""
        app = self.app
        core = app.core
        asked = self._asked = object()
        # the results of a search, or another window that is no panel
        window = app.front if pane is not None and app.host is None else None

        def wanted():
            """Is the user where he was when he asked for it?"""
            if self._asked is not asked:
                return False
            if instead is not None:
                return app.front is instead and app.overlay is None
            if window is not None:
                return app.front is window and app.overlay is None
            return app.keys_go_to(pane)

        def show(path, source, copy, fresh):
            if start is not None and start.over:
                self._drop(source, copy)
            else:
                app.outside.begins(start, put(path, source, copy, fresh))

        def put(path, source, copy, fresh):
            """True: the file is open."""
            if not wanted():
                app.say(text.t("view.late", name=core.loc_name(at)))
                self._drop(source, copy)
                return False
            if edit and copy is None:
                app.say(text.t("view.no_text", name=core.loc_name(at)), "warning", 6)
            if instead is None:
                win = self._put(at, edit, path, source, copy, fresh)
                if win is None:
                    return False
                win.go_to(*place)
            elif edit and copy is None:
                self._drop(source, copy)        # the page is there already
                return False
            else:
                self._swap(instead, path, source, copy, edit)
            return True

        # out of an archive it can take its time
        start = None if core.loc_scheme(at) == "file" else \
            app.outside.holds(text.t("view.given_up", name=core.loc_name(at)))
        self._load(at, edit, trust, show, new, start=start)

    def _load(self, at, edit, trust, then, new=False, blocked=None, start=None):
        """Get what a window shows of the file ``at``: ``then(path, source,
        copy, fresh)``, or a message. For the viewer ``source`` has its bytes
        from the engine and ``path`` is only a name. For the editor (``edit``)
        there is a private copy and ``path`` is the copy's; ``fresh``: there is
        no file yet (``new``: that is allowed). What is no text comes as for
        the viewer. ``blocked``: that of ``reach``. ``start`` holds the keys
        (``Outside.holds``) until it comes to nothing; ``then`` ends it else."""
        app = self.app
        core, engine = app.core, app.engine
        name = core.loc_name(at)
        if edit:
            try:
                programs.plain(name)            # ConVU opens the copy by its path
            except programs.NoProgram as e:
                app.outside.begins(start, False)
                app.outside.failed(e)
                return
        local = core.loc_scheme(at) == "file"

        def lost():
            app.outside.begins(start, False)

        def copied(copy, fresh=False):
            then(core.loc_path(copy.at), None, copy, fresh)

        def there(away):
            source = _engine.EngineSource(at, engine=engine, away=away)

            def ready(kind):
                if start is not None and start.over:
                    source.close()
                elif source.error is not None and not source.opened:
                    code = source.error_code
                    source.close()
                    lost()
                    app.say_error(code, at)
                elif kind in TEXTS:
                    source.close()
                    app.outside.fetch(at, copied, True, away=away, lost=lost, start=start,
                                      seen=lambda: look_at(engine, core, at, away))
                else:
                    then(core.loc_path(at) if local else name, source, None, False)

            def failed(e):
                source.close()
                lost()
                app.outside.failed(e)

            app.work(self._first, source, name, edit, done=ready, failed=failed)

        def absent(away):
            app.outside.fetch(at, lambda copy: copied(copy, True), True, True, away=away,
                              lost=lost, start=start, seen=lambda: Seen(at))

        reach(app, at, trust, there, absent if new and edit else None, lost, blocked)

    @staticmethod
    def _first(source, name, edit):
        """Wait for the first bytes; for the editor also what they are."""
        first_bytes(source, name)
        return embed.describe(source, name, edit=True) if edit and source.opened else None

    def _drop(self, source, copy):
        """What was read is not shown."""
        if source is not None:
            source.close()
        if copy is not None:
            self.app.outside.closed(copy)

    def _put(self, at, edit, path, source, copy, fresh):
        win = self.window(at, edit, path, source, copy, fresh)
        if win is None:
            self._drop(None, copy)
            return None
        self._made += 1
        self.app.desk_mode.add(win, "document-%d" % self._made)
        if copy is not None and not fresh:
            win.workspace.set_mode("editor")
        return win

    def _swap(self, win, path, source, copy, edit=False):
        """Show it in the place of the page of ``win``."""
        def now():
            old = win.copy
            if win not in self.windows or old is not None and old.busy \
                    or not win.swap(path, source, copy):
                self._drop(source, copy)
                return
            if old is not None:
                old.unsent = False      # the user gave those changes up
                self.app.outside.closed(old)
            self._watch(win)
            if edit:
                win.allow_editor()
                mode, win.next_mode = win.next_mode, "editor"
                win.workspace.set_mode(mode)

        if win.document is not None and win.document.dirty:
            self.app.when_free(now)     # ConVU asks about the changes
        else:
            now()

    def window(self, at, edit, path, source=None, copy=None, fresh=False):
        """The ``DocumentWindow`` of a file that can be opened, on no desk
        yet; None after a message when it cannot."""
        app = self.app
        # its own editor is there when it was asked for, whatever the settings say
        win = DocumentWindow(app, at, edit or not app.programs.external("editor"), copy)
        win.on_saved, win.on_save_as = self.saver.saved, self.saver.save_as
        win.on_reload, win.on_closed = self.again, self._closed
        if not win.open(path, source, fresh):
            win.dispose()
            return None
        self._watch(win)
        return win

    def _watch(self, win):
        """Hear from the source of ``win`` when another file has the name, or
        the file got longer."""
        source = win.source

        def told(_source, _what):
            if source.error_code == "changed":
                self.app.post(self._replaced, win, source)
            elif source.grown:
                self.app.post(self._grown, win, source)

        if source is not None:
            source.subscribe(told)
            told(source, "error")

    def _replaced(self, win, source):
        """The page is of a file that is not there any more. Nothing of the
        new one is shown beside it."""
        if win in self.windows and win.source is source and not win.released and not win.kept:
            win.kept = True             # it is said once
            self.app.say(text.t("view.replaced",
                                name=self.app.core.loc_name(win.location)), "warning", 10)

    def _grown(self, win, source):
        """Something was written to the file of the page, and it is longer
        now. That is a log, or a file that was written anew: nobody can tell."""
        if win in self.windows and win.source is source and not win.released \
                and win.grown is not source:
            win.grown = source          # it is said once
            self.app.say(text.t("view.grown", name=self.app.core.loc_name(win.location)),
                         "info", 8)

    # ---- a window of a layout ------------------------------------------------------------------
    @staticmethod
    def stored(_app, win):
        """What a layout keeps of a window."""
        return {"location": win.location, "edit": win.editing}

    def look_stored(self, app, kept):
        """On a worker: ``(location, source, copy)`` of a file out of a
        layout. Nobody asked for it now, so it is left out unless it is a file
        of this machine, no link and nothing else, and no link on the way leads
        away."""
        core, said = app.core, kept.get("location")
        found = places.stored(app.engine, core, said, False)
        if found is not None and not found[2] & NO_FILE:
            at, copy, name = found[1], None, core.loc_name(found[1])
            source = _engine.EngineSource(at, engine=app.engine)
            try:
                if self._first(source, name, kept.get("edit") is True) in TEXTS:
                    copy = app.outside.fetch_now(at, lambda: look_at(app.engine, core, at, ()))
                if copy is not None or source.opened:
                    return at, None if copy is not None else source, copy
            except (NoRoom, Changed, core.EngineError):
                pass
            finally:
                if copy is not None or not source.opened:
                    source.close()
            source.close()
        try:
            said = core.loc_name(core.loc_parse(said)) or said
        except (core.EngineError, UnicodeError, ValueError, TypeError):
            pass
        raise LeftOut(said if isinstance(said, str) else text.t("desk.kind.file"))

    def restored(self, app, _kept, found):
        at, source, copy = found
        win = self.window(at, copy is not None,
                          app.core.loc_path(at if copy is None else copy.at), source, copy)
        if win is None:
            self._drop(None, copy)
            raise LeftOut(app.core.loc_name(at))
        if copy is not None:
            win.workspace.set_mode("editor")
        return win

    # ---- reading it again ------------------------------------------------------------------------
    def _closed(self, win):
        if win.copy is not None:
            self.app.outside.closed(win.copy)

    def again(self, win, by_itself=False):
        """Read the file of a window again, in the way it was opened. Until
        the new page is there the old one stays. ``by_itself``: nobody asked
        for it. When a link on the way leads away that nobody said yes to, the
        window then says that the way has changed, and the question comes only
        while it is in front; else it waits for F5."""
        app, copy = self.app, win.copy
        if copy is not None and copy.busy:
            copy.waiting.append(lambda ok: self.again(win, by_itself) if ok else None)
            return
        asked = win.asked = object()

        def then(path, source, copy, _fresh):
            if win.asked is asked and win in self.windows:
                self._swap(win, path, source, copy)
            else:
                self._drop(source, copy)

        def blocked(ask):
            if by_itself:
                app.say(text.t("view.way", name=app.core.loc_name(win.location)), "warning", 10)
                if app.front is not win:
                    return
            app.when_free(lambda: ask() if win.asked is asked and win in self.windows else None)

        self._load(win.location, copy is not None, None, then, blocked=blocked)

    # ---- F4 in a window ---------------------------------------------------------------------------
    def edit(self, app, win, mode="editor"):
        """F4 where the window has no editor for its file, or no copy yet."""
        win.next_mode = mode
        if app.programs.external("editor") or \
                app.programs.rule(app.core.loc_name(win.location), "edit"):
            self.use("editor", None, win.location, line=win.line())
        elif win.document.virtual:
            self.use("editor", None, win.location, instead=win)
        else:
            win.invoke("editor")        # which says why it cannot

    def edit_other(self, app, win):
        """Alt+F4 in a window."""
        win.next_mode = "editor"
        if app.programs.external("editor"):
            self.use("editor", None, win.location, other=True, instead=win)
        else:
            self.use("editor", None, win.location, other=True, line=win.line())

    # ---- other programs and jobs ---------------------------------------------------------------------
    def release(self, location):
        for win in self.windows:
            if self._same(win.location, location):
                win.release()

    def _same(self, a, b):
        return places.folded(a) == places.folded(b)

    def shown(self, location):
        return any(self._same(win.location, location) for win in self.windows)

    def changed(self, location, changed):
        """The program that had the file has ended, or has written it."""
        for win in self.windows:
            if not self._same(win.location, location):
                continue
            if changed:
                # until the answer, and after a No, the old text stays: also
                # when the program ends later and has nothing new to tell
                win.kept = True
                self.app.when_free(self._offer, win)
            elif win.released and not win.kept:
                self.again(win, True)

    def _offer(self, win):
        if win in self.windows and self.app.ask_yes(
                text.t("view.changed.title"),
                text.t("view.changed", name=text.shown(self.app.core.loc_name(win.location)))):
            self.again(win, True)

    def before(self, touches):
        for win in self.windows:
            if win.copy is None and meets(self.app.core, touches, win.location):
                win.release()

    def ended(self, entry):
        """A job has ended: a file it may have written is read again."""
        for win in self.windows:
            if win.released and meets(self.app.core, entry.touches, win.location):
                self.again(win, True)

    # ---- the end ---------------------------------------------------------------------------------------
    def may_leave(self, app):
        """The quit hook: a window with changes asks first; ConNAV ends when
        that is answered."""
        for win in self.windows:
            if win.dirty:
                win.close(app.leave)
                return False
        return True

    def close(self, _app):
        for win in self.windows:
            win.dispose()


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------

def register(app):
    app.programs = Choice(app)
    app.outside = out = Outside(app)
    app.documents = docs = Documents(app)
    app.window_kinds["file"] = WindowKind(DocumentWindow, docs.stored, docs.restored,
                                          docs.look_stored)

    out.release_hooks.append(docs.release)
    out.changed_hooks.append(docs.changed)
    out.shown = docs.shown
    app.board.before_hooks.append(docs.before)
    app.board.ended_hooks.append(docs.ended)
    app.openers.insert(0, docs.opener)      # what the user set goes before what a name says
    app.makers.append(docs.maker)
    app.quit_hooks[:0] = [docs.may_leave, out.may_leave]
    app.save_hooks.append(docs.history.save)
    app.close_hooks += [docs.close, out.close]
    app.post(out.begin)

    add = app.add_command
    add("file.view", lambda app, pane: docs.of_row("viewer", pane), keys=("F3",),
        menu="files/12")
    add("file.edit", lambda app, pane: docs.of_row("editor", pane), keys=("F4",),
        menu="files/13")
    add("file.view_other", lambda app, pane: docs.of_row("viewer", pane, True),
        keys=("ALT_F3",), menu="files/14")
    add("file.edit_other", lambda app, pane: docs.of_row("editor", pane, True),
        keys=("ALT_F4",), menu="files/15")
    add("file.system", lambda app, pane: docs.system(pane), keys=("SHIFT_ENTER",),
        menu="files/16")
    add("history.files", docs.history.show, keys=("ALT_F11",), menu="commands/43")
    add("options.programs", app.programs.ask, menu="options/31", scope="panels")
    add("options.associations", app.programs.ask_associations, menu="options/32",
        scope="panels")
    viewer.register(app, docs.edit, docs.edit_other)

    add("pane.quick", quick_view, keys=("CTRL_Q",), menu="commands/51",
        when=lambda app, pane: app.host.can_cover or app.desk_mode.on,
        checked=lambda app, pane: _quick_window(app) is not None if app.desk_mode.on
        else isinstance(app.host.covering, QuickView))
    # (the state None: it is no part of a layout, as the one of the panels is not)
    app.window_kinds["quick"] = WindowKind(QuickWindow, lambda app, win: None,
                                           lambda app, _kept, _found: QuickWindow(app),
                                           key="quick", most=1)
    app.close_hooks.append(lambda app: [w.child.close() for w in list(app.desk.wins)
                                        if isinstance(w.child, QuickWindow)])

    def quick(call):
        def tell(*args):
            for view in [app.panels.covering] + [w.child for w in app.desk.wins]:
                if isinstance(view, QuickView):
                    call(view, *args)
        return tell

    out.release_hooks.append(quick(lambda view, at: view.release(at)))
    out.changed_hooks.append(quick(lambda view, at, _changed: view.again(at)))
    app.board.before_hooks.append(quick(lambda view, touches: view.before(touches)))
    app.board.ended_hooks.append(quick(lambda view, _entry: view.again()))


def _quick_window(app):
    """The open window with the quick view of desk mode, or None."""
    win = app.desk.find("quick")
    return win if win is not None and win.open else None


def quick_view(app, _pane):
    """Ctrl+Q: show the quick view in the place of the passive panel, in desk
    mode in a window beside the active one, or take it away again. One that is
    minimised comes back beside it."""
    if app.desk_mode.on:
        win, shown = app.desk.find("quick"), _quick_window(app) is not None
        if win is not None:
            win.child.close()
        if not shown:
            app.desk_mode.add_beside(QuickWindow(app), "quick")
        return
    host = app.host
    if isinstance(host.covering, QuickView):
        host.drop_cover()
    else:
        host.cover(QuickView(app))
