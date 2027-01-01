"""Copy, move, rename, delete, folders, links and attributes: the dialogs.

A dialog asks, and what it says becomes one job of the file engine
(``app.board.submit``). No file is touched here, and nothing here waits: what
has to look at the disk (where does the typed destination lead, what are the
attributes) runs on a worker thread, and the job is started when that is back.

The names a job works on are the ones the dialog showed: they are taken once,
when it opens.

Where a job writes to. A destination the user typed, or that is the open
folder of the other panel, is one he named. One out of the list of earlier
destinations was picked, and one that is only the name of a folder the other
panel does not have open was not chosen at all. All of them go through
``places.way`` (``settle``), and what leads to a server the user did not
choose is asked about first, as in a panel.
"""
import functools
import os
import time

from console_ui.dialogs import buttons_box, form_dialog
from console_ui.widgets_files import PENDING

from .. import text
from ..core import places
from ..ui import masks
from ..ui.fit import cut_left, quoted
from ..ui.jobs_view import count_of
from ..ui.pick import pick
from . import _links, _mounts
from .history import FolderHistory

__all__ = ["ask_destination", "browser", "completer", "fixed", "flags_of", "has_trash", "joined",
           "link_folder", "listed", "refused", "register", "remember",
           "settle", "start_of", "submit_to", "taken", "unmark", "usual_rule"]

_WINDOWS = os.name == "nt"
#: The rules for a name that is taken, as the dialogs offer them.
RULES = ("ask", "overwrite", "newer", "skip", "rename")
#: Seconds a completion may list a folder, and the names it offers.
LIST_SECONDS, LIST_NAMES = 2.0, 300
#: Columns of a form with a destination, as far as the screen has them.
WIDE = 72
#: The names a question about several entries shows.
_SHOWN = 5


def register(app):
    app.targets = FolderHistory("targets")
    app.save_hooks.append(app.targets.save)
    app.board.ended_hooks.append(functools.partial(_mounts.offer, app))
    add = app.add_command
    add("file.copy", lambda app, pane: transfer(app, pane, "copy"), keys=("F5",),
        menu="files/30")
    add("file.move", lambda app, pane: transfer(app, pane, "move"), keys=("F6",),
        menu="files/31")
    add("file.copy_here", lambda app, pane: rename(app, pane, "copy"), keys=("SHIFT_F5",),
        menu="files/32")
    add("file.rename", lambda app, pane: rename(app, pane, "move"), keys=("SHIFT_F6",),
        menu="files/33")
    add("file.link", link, keys=("ALT_F6",), menu="files/34")
    add("folder.make", make_folder, keys=("F7",), menu="files/40")
    add("file.new", new_file, keys=("SHIFT_F4",), menu="files/41",
        when=lambda app, pane: bool(app.makers))
    add("file.delete", lambda app, pane: delete(app, pane, True), keys=("F8",),
        menu="files/50")
    add("file.wipe", lambda app, pane: delete(app, pane, False), keys=("SHIFT_DELETE",),
        menu="files/51")


# ---------------------------------------------------------------------------
# what a command works on
# ---------------------------------------------------------------------------

def taken(app, pane, held=False):
    """The names a command works on, or None after a message. In a temp panel
    a row that nobody said yes to is asked about first, unless ``held``: then
    the command does nothing with the entry itself."""
    names = pane.selected()
    if names is PENDING:
        app.say(text.t("files.reading"), "warning")
    elif not names:
        app.say(text.t("files.nothing"))
    else:
        waits = [] if held or pane.temp is None else app.temp.held_of(pane, names)
        if not waits:
            return names
        app.temp.confirm(pane, waits)
    return None


def joined(app, folder, names):
    """The locations of ``names`` in ``folder``, or None after a message."""
    try:
        return [app.core.loc_join(folder, name) for name in names]
    except (app.core.EngineError, UnicodeError) as e:
        app.say_error(getattr(e, "code", "invalid-name"), getattr(e, "path", None))
        return None


def flags_of(pane, name):
    """The flags of the row called ``name``, 0 when it is not known."""
    i = pane.source.index_of(name)
    row = None if i is None or i is PENDING else pane.source.row(i)
    return 0 if row is None else row[4] or 0


def fixed(app, location):
    """Is ``location`` in an archive that cannot be changed, as far as its
    text says and ``features.archive`` found out (``app.archives``)?"""
    core = app.core
    parts = core.loc_archive_parts(location)
    if not parts:
        return False
    return (core.loc_scheme(location) != "zip" or core.loc_archive_parts(parts[0]) is not None
            or app.archives.get(core.loc_root(location)) is False)


def refused(app, location):
    """True, after a message, when nothing can be changed at ``location``."""
    if not fixed(app, location):
        return False
    app.say_error("archive-fixed", location)
    return True


def closed(app, pane):
    """True, after a message, for a panel that only names its folder: nothing
    is made in a place that was not opened. Nor is it in a temp panel."""
    if pane.held:
        app.say(text.t("files.closed"), "warning")
        return True
    return listed(app, pane.location)


def listed(app, location):
    """True, after a message, for a place in a temp panel: that is a list, and
    no file is put into one."""
    if places.panel_of(app.core, location) is None:
        return False
    app.say(text.t("temp.no_files"), "warning", 6)
    return True


def unmark(pane, folder, names, into=None, name=None):
    """What to do at the end of a job: the names it finished with are no
    selection any more, and those it skipped or failed on stay marked. All of
    them do when the job does not say which those are. ``into``: the folder it
    wrote to; ``name``: what the only entry is called there."""
    def done(job):
        if job.state != "done" or pane.location != folder or not pane.list.selected_count():
            return
        found = [(folder, None)]
        if into is not None and places.folded(into) != places.folded(folder):
            found.append((into, None if name is None else names[0]))
        left = pane.app.board.left_out(job, found)
        if left is None:
            return
        pane.keep_marks()
        pane.list.mark_names([n for n in names if n not in left], False, pane.app)
    return done


def has_trash(app, location, away=()):
    """Does a delete here go to the trash, as far as the screen can know
    before the job: a folder on a fixed disk of this machine, and not behind
    a link that the user followed to a server (``away``, as the panel has
    it)?"""
    core = app.core
    if core.loc_scheme(location) != "file":
        return False
    root = places.root_of(core, location, app.drives())
    # by the text and ``away`` alone: this runs between F8 and its question, and
    # may not wait for a disk
    return root is not None and root[2] == "fixed" and not away \
        and places.server_of(app.engine, core, location) is None


# ---------------------------------------------------------------------------
# the destination
# ---------------------------------------------------------------------------

def meant(core, base, said):
    """The location a destination field names. For the engine a path that
    begins with a separator begins, in an archive, at the top of that; a
    destination typed like this is one on the disk."""
    if said.startswith(("/", "\\") if _WINDOWS else "/"):
        if core.loc_archive_parts(base):
            base = core.loc_parent(places.outside(core, base)) or base
        elif places.panel_of(core, base) is not None:
            base = core.loc_local(os.path.expanduser("~"))
    return core.loc_resolve(base, said)


def completer(app, base, files=False, resolve=meant):
    """The completion of a destination field: ``fn(text) -> [text, ...]``,
    the folders, with ``files`` every entry, that go on where the text ends,
    from the engine's listing. Runs on a worker thread. A place on a server that
    is not open in a panel is not listed: a text that is half typed names
    nobody yet. ``resolve(core, base, said)``: what a text of the field
    means."""
    engine, core = app.engine, app.core

    def complete(said):
        ends = [said.rfind(c) for c in ("/\\" if _WINDOWS else "/")]
        head, tail = said[:max(ends) + 1], said[max(ends) + 1:]
        folder = resolve(core, base, head) if head else base
        found = places.way(engine, core, folder, frozenset(app.allowed))
        if found.block is not None or found.missing is not None or found.error is not None:
            return []
        listing = engine.listing(folder, check_every=None, away=found.away)
        try:
            end = time.monotonic() + LIST_SECONDS
            while listing.loading:
                if time.monotonic() > end:
                    return []
                if not listing.poll():
                    time.sleep(0.002)
            wanted = places.folded(tail)
            out, at, count = [], 0, listing.count()
            while at < count and len(out) < LIST_NAMES:
                for row in listing.rows(at, at + 1000):
                    name, flags = row[0], row[4] or 0
                    if ((files or flags & places.DIR) and not flags & places.PARENT
                            and places.folded(name).startswith(wanted)
                            and text.shown(name) == name):
                        out.append(head + name)
                at += 1000
            return out
        finally:
            listing.close()

    return complete


def browser(app, base, mode, title, at_of, took, filters=None):
    """``browse`` of a path field: what F4 and its button do. False, no button,
    when ``base``, the folder the text counts from, is not on this machine's
    disk: the file dialog of the library reads nothing else. ``mode`` is that
    of ``App.file_dialog``.

    ``at_of(text)`` is the location a text means, or None; it may raise what
    the engine does for a text that is no place. The dialog starts there, or in
    ``base`` (``places.there``), and follows a link of the folders it shows only
    as ``places.follows`` says. ``took(text, location)`` makes the new text out
    of the location that was picked."""
    engine, core = app.engine, app.core
    if not places.on_disk(engine, core, base):
        return False

    def browse(_app, said):
        tries, name = [], ""
        try:
            at = at_of(said) if said.strip() else None
            if at is not None:
                if mode == "dir" or said.rstrip().endswith(("/", "\\") if _WINDOWS else "/"):
                    tries.append(at)
                else:
                    name = core.loc_name(at)
                tries += [core.loc_parent(at)] if core.loc_parent(at) is not None else []
        except (core.EngineError, UnicodeError, ValueError):
            pass
        start, why = places.there(engine, core, tries + [base])
        if start is None:
            app.say_error(why, base)
            return None
        got = app.file_dialog(title, start=start, mode=mode, filters=filters, name=name,
                              links=places.follows(engine, core, app.allowed))
        if got is None:
            return None
        try:
            return took(said, core.loc_local(got))
        except (core.EngineError, UnicodeError, ValueError):
            app.say_error("invalid-name", got)
            return None

    return browse


class Known:
    """The places a path field got from ConNAV or from the file dialog: the
    text the field shows for one stands for exactly that location, and is no
    more than picked."""

    def __init__(self, *first):
        self.places = {text.shown(at): (at, trust) for at, trust in first}

    def get(self, said):
        """``(location, trust)``, or None for a text of the user."""
        return self.places.get(said)

    def took(self, _said, location):
        said = text.shown(location)
        self.places[said] = location, places.PICKED
        return said


def folder_field(app, base, name, label, value, title, known):
    """A path field for a folder to go to, and ``place(text)``: ``(location,
    trust)`` of what is in it. The engine says what a text means that counts
    from ``base``; ``known``: a ``Known``."""
    core = app.core

    def place(said):
        typed = said.strip()
        return known.get(said) or (core.loc_resolve(base, typed),
                                   places.typed(core, base, typed))

    return {"id": name, "kind": "path", "label": label, "value": value,
            "complete": completer(app, base, resolve=lambda core, at, said:
                                  core.loc_resolve(at, said)),
            "browse": browser(app, base, "dir", title, lambda said: place(said)[0],
                              known.took)}, place


def start_of(app, pane):
    """``(location, trust)`` a destination field begins with: the folder of
    the other panel; "" when there is no other one, and the user types it.
    ConNAV proposes a folder and nobody typed it, so a link that leads away
    on the way there is asked about."""
    other = app.other_pane
    if other is None:
        return "", places.PICKED
    return other.location, None if other.held else places.PICKED


def ask_destination(app, title, line, base, start, more=(), label=None, check=None,
                    on_change=None, final=None, taken_as=None, files=False, mode="dir"):
    """The form of a command with a destination. ``start``: ``(location,
    trust)`` the field begins with, "" for an empty one; ``more``: the other fields; ``check(got)``
    may refuse the form with a sentence. ``on_change(values, id)``: that of
    ``form_dialog``; ``final(values)`` is a last line that follows the fields;
    ``taken_as(location)`` makes a destination of a folder that was picked
    from the earlier ones; ``files``: the completion has files too; ``mode``:
    what the file dialog picks, "dir" a folder, "save" a file. The result
    of the form, with "at"
    (the location that is meant), "trust" and "said" (as it was typed); None
    when it was left."""
    core = app.core
    known = Known(start)
    value, values = text.shown(start[0]), {}
    if core.loc_archive_parts(base):
        line += "\n" + text.t("dest.disk")

    def changed(got, field):
        new = dict(on_change(got, field) or {}) if on_change is not None else {}
        was = known.get(got["dest"])
        if was is not None and new.get("dest", got["dest"]) != got["dest"]:
            # what the form makes of a picked place is no more typed than that
            try:
                known.places[new["dest"]] = (meant(core, base, new["dest"].strip()), was[1])
            except (core.EngineError, UnicodeError, ValueError):
                pass
        if final is not None:
            new["final"] = final(dict(got, **new))
        return new

    def place(got):
        said = got["dest"]
        return known.get(said) or (
            meant(core, base, said.strip()),
            places.typed(core, base, said.strip(), lambda at, said: meant(core, at, said)))

    def wrong(got):
        if got["button"] == "history":
            return None
        try:
            if got["dest"].strip():
                place(got)
                return None if check is None else check(got)
        except (core.EngineError, UnicodeError, ValueError):
            pass
        return text.error("invalid-name")

    while True:
        buttons = [("ok", text.t("dest.ok"))]
        if app.targets.folders:
            buttons.append(("history", text.t("dest.history")))
        buttons.append(("cancel", text.t("dest.cancel")))
        fields = [dict(f, value=values.get(f.get("id"), f.get("value"))) for f in more]
        if final is not None:
            now = {f["id"]: f["value"] for f in fields}
            fields.append({"id": "final", "kind": "label",
                           "label": final(dict(now, dest=value))})
        # the line makes the form wide enough for a path
        got = form_dialog(
            app, title,
            [{"kind": "label", "label": line.ljust(WIDE)}]
            + [{"id": "dest", "kind": "path", "label": label or text.t("dest.to"),
                "value": value, "complete": completer(app, base, files),
                "browse": browser(app, base, mode, title, lambda said: place({"dest": said})[0],
                                  known.took)}]
            + fields,
            buttons=buttons, validate=wrong, on_change=changed)
        if got is None:
            return None
        if got["button"] != "history":
            got["at"], got["trust"] = place(got)
            got["said"] = got["dest"]
            return got
        value, values = got["dest"], got
        folders = list(app.targets.folders)
        picked = pick(app, text.t("dest.history.title"), folders, 0, (),
                      text.t("dest.history.hint"))
        if picked is not None and picked[1] is not None:
            at = folders[picked[1]]
            if taken_as is not None:
                at = taken_as(at)
            value = text.shown(at)
            known.places[value] = (at, places.PICKED)


def remember(app, location):
    """Put a destination on the list of the earlier ones."""
    app.targets.add(location)


def way_to(app, at, trust, title, then, otherwise=None):
    """Look at the way to ``at``, off the loop thread, ask about what the
    user did not choose on it (``title``: that of the question), and call
    ``then(found)`` with the ``places.Way``, which ``at`` may be missing on.
    Any other end is a message, a No nothing; ``otherwise()`` is called then."""
    core, engine = app.core, app.engine
    allowed = frozenset(app.allowed)

    def look():
        found = places.way(engine, core, at, allowed, trust)
        if found.block is None and found.error is not None:
            raise core.EngineError(found.error, 0, found.at, None, found.error)
        return found

    def looked(found):
        places.allow(app.allowed, found.passed)
        if found.block is not None:
            app.when_free(ask, found.block)
        else:
            then(found)

    def ask(block):
        said, rows = places.question(block)
        if app.ask_yes(title, said, rows, whole=True):
            places.allow(app.allowed, (block,))
            way_to(app, at, trust, title, then, otherwise)
        elif otherwise is not None:
            otherwise()

    def failed(e):
        app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None),
                      getattr(e, "reason", None))
        otherwise()

    app.work(look, done=looked, failed=None if otherwise is None else failed)


def settle(app, at, trust, single, then, slash=False):
    """Find out what a destination names, off the loop thread, and call
    ``then(folder, name, away)``: a folder that is there, the name an entry
    gets in it (None: its own), and the links on the way there that the job
    may pass (``places.Way``).

    A folder that is there takes the entries. Otherwise the last part of ``at``
    is the new name of a ``single`` entry; ``slash``: the text ended like a
    folder, so it is none. For several entries, and for a folder above it that
    is not there, the user is asked whether to make the folder. A way that
    leads to a server is asked about first."""
    core, engine = app.core, app.engine
    if refused(app, at) or listed(app, at):
        return

    def there(found):
        if found.missing is not None:
            absent(found.missing, found.away)
        else:
            app.work(look, found.away, done=lambda flags: looked(flags, found.away))

    def look(away):
        try:
            return engine.stat(at, follow=True, away=away)[4] or 0
        except core.EngineError as e:
            if e.code != "not-found":
                raise
            return None

    def looked(flags, away):
        if flags is None:
            absent(at, away)
        elif flags & places.DIR:
            then(at, None, away)
        elif single and not slash:
            then(core.loc_parent(at), core.loc_name(at), away)
        else:
            app.say_error("not-a-directory", at)

    def absent(first, away):
        """``first`` is the outermost part of the way that is not there."""
        above = core.loc_parent(at)
        if single and not slash and above is not None:
            if first == at:
                then(above, core.loc_name(at), away)
                return
            folder, name = above, core.loc_name(at)
        else:
            folder, name = at, None
        if not places.can(core, folder, "folders"):
            app.say_error("not-found", folder)      # one job changes an archive, not two
            return
        app.when_free(ask_folder, folder, name, away)

    def ask_folder(folder, name, away):
        if not app.ask_yes(text.t("folder.title"),
                           text.t("dest.make", path=text.shown(folder))):
            return

        def made(job):
            if job.state == "done" and not job.errors:
                then(folder, name, away)
        app.board.submit("mkdir", [folder], away=away, what=folder,
                         folders=(core.loc_parent(folder),), done=made)

    way_to(app, at, trust, text.t("dest.ask.title"), there)


def submit_to(app, pane, got, single, start):
    """The way from a destination form to its job: ``settle``, then
    ``start(folder, name, away)``; the destination is remembered."""
    def then(folder, name, away):
        remember(app, folder)
        start(folder, name, away)

    settle(app, got["at"], got["trust"], single, then,
           slash=got["said"].rstrip().endswith(("/", "\\") if _WINDOWS else "/"))


# ---------------------------------------------------------------------------
# copy and move
# ---------------------------------------------------------------------------

def usual_rule(app):
    """What happens to a name that is taken, as the Options menu has it."""
    return "ask" if app.options["confirm_overwrite"] else "overwrite"


def rule_field(app):
    """The field that says what happens to a name that is taken."""
    return {"id": "exists", "kind": "radio", "label": text.t("copy.exists"),
            "value": usual_rule(app),
            "choices": [(rule, text.t("copy.rule." + rule)) for rule in RULES]}


def transfer(app, pane, kind):
    """F5 and F6: ask where to, then one job for all the names."""
    if kind == "move" and refused(app, pane.location):
        return
    names = taken(app, pane)
    if names is None:
        return
    here, away = pane.location, pane.away
    # taken now: the panel may show another folder when the form is closed
    folders = {n for n in names if flags_of(pane, n) & places.DIR}
    # what the dialog says it copies decides what the destination is: with
    # several entries it is a folder, whatever a mask leaves of them
    single = len(names) == 1
    more = [rule_field(app)]
    if not single or folders:
        more.append({"id": "mask", "kind": "text", "label": text.t("copy.mask"), "value": ""})
    more.append({"id": "keep_times", "kind": "check", "label": text.t("copy.keep_times"),
                 "value": True})
    if kind == "copy":
        more.append({"id": "follow_links", "kind": "check", "label": text.t("copy.follow"),
                     "value": False})

    # the mask is for the files of this folder: a folder is taken whole, as in
    # a filtered panel
    files = [n for n in names if n not in folders]

    def check(got):
        mask = (got.get("mask") or "").strip()
        why = masks.wrong(app.core, mask)
        if why is None and mask and not folders and masks.few(files, mask) \
                and not any(app.core.mask_match(mask, n) for n in files):
            return text.t("copy.mask.none")
        return why

    got = ask_destination(app, text.t("job.kind." + kind), text.t("%s.what" % kind,
                                                                  what=count_of(names)),
                          here, start_of(app, pane), more, check=check)
    if got is None:
        return
    mask = (got.get("mask") or "").strip()
    if not mask:
        _send(app, pane, kind, got, here, away, names, single)
        return

    def left(found):
        kept = folders.union(found)
        if kept:
            _send(app, pane, kind, got, here, away, [n for n in names if n in kept], single)
        else:
            app.say(text.t("copy.mask.none"), "warning")
    masks.matching(app, files, mask, left)


def _send(app, pane, kind, got, here, away, names, single):
    """The job of ``transfer`` for ``names`` in ``here``, as the form ``got`` says."""
    sources = joined(app, here, names)
    if sources is None:
        return
    panel = places.panel_of(app.core, got["at"])
    if panel is not None and kind == "copy" and places.panel_of(app.core, here) != panel:
        app.temp.add(panel, sources, True, away)
        return
    options = {"exists": got["exists"], "keep_times": got["keep_times"]}
    if got.get("follow_links"):
        options["follow_links"] = True
        # then the entries are places to go to, also those that are links
        marked = {places.folded(at) for at in sources}
        away = places.both(away, [(at, said) for at, code, said in app.allowed
                                  if code != "server" and places.folded(at) in marked])

    def start(folder, name, way):
        if name is not None:
            options["name"] = name
        changed = (folder, here) if kind == "move" else (folder,)
        land = (pane, folder, name) if name is not None else None

        ended = unmark(pane, here, names, folder, name)

        def done(job):
            ended(job)
            if options.get("follow_links"):
                _links.offer(app, job, sources, folder, name, both)

        both = places.both(away, way)

        def go():
            app.board.submit(kind, sources, folder, away=both, what=count_of(names),
                             folders=changed, land=land, done=done, **options)
        app.console.make_way([app.temp.real(at) for at in sources] if kind == "move" else (), go)

    if single and places.folded(got["at"]) == places.folded(sources[0]):
        # its own name, maybe in other letters
        name = app.core.loc_name(got["at"])
        if name != names[0]:
            start(here, name, ())
        else:
            app.say_error("same-file", got["at"])
        return
    submit_to(app, pane, got, single, start)


def _new_name(app, folder, typed, old):
    """What a name field means, or None when it is no name in ``folder``."""
    name = text.unshown(typed, old)
    try:
        app.core.loc_join(folder, name)
    except (app.core.EngineError, UnicodeError):
        return None
    return name


def rename(app, pane, kind):
    """Shift+F6 and Shift+F5: the entry under the cursor under a new name in
    its folder."""
    if refused(app, pane.location):
        return
    row = pane.list.current()
    if row is None or (row[4] or 0) & places.PARENT:
        app.say(text.t("files.nothing"))
        return
    if pane.temp is not None:
        _rename_row(app, pane, kind, row)
        return
    here, old, away = pane.location, row[0], pane.away

    def wrong(got):
        name = _new_name(app, here, got["name"], old)
        if name is None:
            return text.error("invalid-name")
        return text.error("same-file") if kind == "copy" and name == old else None

    title = text.t("rename.title" if kind == "move" else "copy_here.title")
    got = form_dialog(app, title, [
        {"kind": "label", "label": cut_left(text.shown(old), 70)},
        {"id": "name", "kind": "text", "label": text.t("rename.to"), "value": text.shown(old)}],
        validate=wrong)
    if got is None:
        return
    name = _new_name(app, here, got["name"], old)
    if name == old:
        return
    sources = joined(app, here, [old])
    if sources is not None:
        app.console.make_way(
            sources if kind == "move" else (),
            lambda: app.board.submit(kind, sources, here, away=away, what=old, folders=(here,),
                                     land=(pane, here, name), name=name))


def _rename_row(app, pane, kind, row):
    """``rename`` for a row of a temp panel: the entry gets the name in the
    folder it is in, which the way is looked at to."""
    if app.temp.held_of(pane, [row[0]]):
        app.temp.confirm(pane, [row[0]])
        return
    core, away = app.core, pane.away
    source = core.loc_join(pane.location, row[0])
    at = app.temp.real(source)
    if places.panel_of(core, at) is not None:
        app.say_error("not-found", row[0])      # the row has gone
        return
    folder, old = core.loc_parent(at), core.loc_name(at)
    if folder is None or refused(app, folder):
        return

    def wrong(got):
        name = _new_name(app, folder, got["name"], old)
        return text.error("invalid-name") if name is None else \
            text.error("same-file") if kind == "copy" and name == old else None

    got = form_dialog(app, text.t("rename.title" if kind == "move" else "copy_here.title"), [
        {"kind": "label", "label": cut_left(text.shown(at), 70)},
        {"id": "name", "kind": "text", "label": text.t("rename.to"), "value": text.shown(old)}],
        validate=wrong)
    name = None if got is None else _new_name(app, folder, got["name"], old)
    if name in (None, old):
        return

    def start(_folder, _name, way):
        way = places.both(away, way)
        if kind == "move":              # as a rename, so that the row goes along
            app.console.make_way([at], lambda: app.board.submit(
                "rename", [source], away=way, what=old, folders=(folder,), new_names=[name]))
        else:
            app.board.submit("copy", [source], folder, away=way, what=old, folders=(folder,),
                             name=name)

    settle(app, folder, app.temp.trust(source), False, start)


# ---------------------------------------------------------------------------
# folders, new files, links
# ---------------------------------------------------------------------------

def make_folder(app, pane):
    """F7. The text may name several folders, one in the other, or a place
    elsewhere."""
    core, here, away = app.core, pane.location, pane.away
    if closed(app, pane) or refused(app, here):
        return

    def wrong(got):
        try:
            if got["name"].strip():
                core.loc_resolve(here, got["name"])
                return None
        except (core.EngineError, UnicodeError, ValueError):
            pass
        return text.error("invalid-name")

    got = form_dialog(app, text.t("folder.title"), [
        {"id": "name", "kind": "text", "label": text.t("folder.name"), "value": ""}],
        validate=wrong)
    if got is None:
        return
    at = core.loc_resolve(here, got["name"])
    way = places.chain(core, at)
    # the first new part of the way is what the panel shows of it
    below = way[way.index(here) + 1] if here in way[:-1] else None
    land = None if below is None else (pane, here, core.loc_name(below))

    def make(away):
        app.board.submit("mkdir", [at], away=away, what=text.shown(at),
                         folders=(here if below is not None else core.loc_parent(at) or at,),
                         land=land)
    if below is not None:
        make(away)
    else:
        way_to(app, at, places.typed(core, here, got["name"]), text.t("dest.ask.title"),
               lambda found: make(found.away))


def new_file(app, pane):
    """Shift+F4: ask for a name and hand it to what makes files
    (``app.makers``: the editor). The engine has no job for an empty file."""
    here = pane.location
    if closed(app, pane) or refused(app, here):
        return
    got = form_dialog(app, text.t("new.title"), [
        {"id": "name", "kind": "text", "label": text.t("new.name"), "value": ""}],
        validate=lambda got: text.error("invalid-name")
        if _new_name(app, here, got["name"], None) is None else None)
    if got is None:
        return
    at = app.core.loc_join(here, got["name"])
    for maker in list(app.makers):
        if maker(app, pane, at):
            return


def link_folder(flags):
    """The option of a job of symbolic links that says what they lead to, when
    the rows of the panel know it: then nobody has to look."""
    folders = {bool(f & places.DIR) for f in flags}
    if len(folders) != 1 or any(f & places.LINK for f in flags):
        return {}
    return {"link_folder": folders.pop()}


def link(app, pane):
    """Alt+F6: links to the names in another folder."""
    names = taken(app, pane)
    if names is None:
        return
    here, away = pane.location, pane.away
    flags = [flags_of(pane, n) for n in names]
    kinds = ["symbolic", "hard"] + ["junction"] * _WINDOWS
    got = ask_destination(app, text.t("job.kind.link"),
                          text.t("link.what", what=count_of(names)), here, start_of(app, pane),
                          [{"id": "link", "kind": "radio", "label": text.t("link.kind"),
                            "value": "symbolic",
                            "choices": [(k, text.t("link.kind." + k)) for k in kinds]}])
    if got is None:
        return
    sources = joined(app, here, names)
    if sources is None:
        return
    options = {"link": got["link"]}
    if got["link"] == "symbolic":
        options.update(link_folder(flags))

    def start(folder, name, way):
        if name is not None:
            options["name"] = name
        app.board.submit("link", sources, folder, away=places.both(away, way),
                         what=count_of(names), folders=(folder,),
                         land=(pane, folder, name or names[0]),
                         done=unmark(pane, here, names, folder, name), **options)

    submit_to(app, pane, got, len(sources) == 1, start)


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------

def delete(app, pane, trash):
    """F8 (to the trash) and Shift+Del (for good). The question before the
    trash can be switched off in the Options menu, the other one not. What the
    trash cannot take the engine asks about. In an archive there is none, so
    there F8 is a delete for good; nor is there one on a server (SFTP), and
    the question says so."""
    here, away = pane.location, pane.away
    if refused(app, here):
        return
    names = taken(app, pane, held=pane.temp is not None and trash)
    if names is None:
        return
    if pane.temp is not None and trash:
        got = app.unasked(buttons_box, app, text.t("temp.delete.title"),
                          [text.t("temp.delete", what=cut_left(count_of(names), 60))],
                          [text.t("temp.delete.row"), text.t("temp.delete.file"), text.t("dest.cancel")],
                          default=0, icon="!")
        if got == 0:
            app.temp.take_off(pane, names)
        if got != 1:
            return
        waits = app.temp.held_of(pane, names)
        if waits:
            app.temp.confirm(pane, waits)
            return
    sources = joined(app, here, names)
    if sources is None:
        return
    # A server has no trash either: F8 on entries of a site asks as Shift+Del
    # does, says why, and has Cancel as its first answer. Where an entry is, is
    # asked of the place it stands for: a row of a temp panel is in its folder.
    real = [app.temp.real(at) for at in sources]
    there = [places.site_of(app.core, at) is not None for at in real]
    on_site, some = all(there), any(there)
    trash = trash and not app.core.loc_archive_parts(here) and not on_site
    if not trash or some or app.options["confirm_delete"]:
        # the rows of a temp panel are in many folders
        homes = [here] if pane.temp is None else list(dict.fromkeys(
            app.core.loc_parent(at) or at for at in real))
        sure = trash and not some and all(has_trash(app, at, away) for at in homes[:1000])
        lines = [text.t("delete.trash" if trash else "delete.wipe",
                        what=quoted(names[0]) if len(names) == 1 else count_of(names))]
        if not sure:
            # (rows of a server among others: those go for good, and the job
            # asks about each of them once more)
            lines.append(text.t("delete.site.some" if trash and some else "delete.maybe" if trash
                                else "delete.site" if on_site else "delete.wipe.good"))
        if len(names) > 1:
            lines += ["  " + quoted(n, 56) for n in names[:_SHOWN]]
            if len(names) > _SHOWN:
                lines.append("  " + text.t("delete.more", count=len(names) - _SHOWN))
        if any(flags_of(pane, n) & places.DIR and not flags_of(pane, n) & places.LINK
               for n in names[:1000]):
            lines.append(text.t("delete.folders"))
        # F8 and Enter, typed at once, delete to the trash as in Far: the
        # user's own key opened the question, and the entry can be taken back.
        # Where it may be for good the default is No, and no key counts that
        # was typed before the question was seen.
        ask = buttons_box if sure else functools.partial(app.unasked, buttons_box)
        got = ask(app, text.t("job.kind.delete"), lines,
                  [text.t("delete.yes" if trash else "delete.yes.wipe"),
                   text.t("dest.cancel")], default=0 if sure else 1, icon="!",
                  role="warning" if trash else "danger")
        if got != 0:
            return
    app.console.make_way(real, lambda: app.board.submit(
        "delete", sources, away=away, what=count_of(names), folders=(here,), trash=trash))
