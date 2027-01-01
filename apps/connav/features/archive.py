"""Archives as folders: Enter opens one, Shift+F1 packs, Shift+F2 unpacks.

An archive is a place of the engine (``zip:<file>!/``), so copying into it and
out of it, and deleting in it, are the commands of ``features.fileops``. Here
is what is special: which file is an archive (its name says so for Enter, its
content for Ctrl+PgDn), which one can be changed (``app.archives``), and the
two dialogs. The engine reads an archive to answer; that runs on a worker
thread and has ``TIMEOUT`` seconds.
"""
import functools
import os
import re

from .. import text
from ..core import places
from ..ui import sizes
from ..ui.fit import quoted
from ..ui.jobs_view import count_of
from . import fileops

__all__ = ["enter", "extract", "pack", "register"]

#: Seconds the engine may take to look into an archive.
TIMEOUT = 10.0
#: What ends the name of a folder that was typed.
_SEPARATORS = ("/", "\\") if os.name == "nt" else ("/",)
_SPLIT = r"[\\/]" if os.name == "nt" else "/"


def register(app):
    app.openers.append(opener)
    app.entered_hooks.append(entered)
    app.add_command("archive.enter", enter_current, keys=("CTRL_PGDN",), menu="files/11")
    app.add_command("archive.pack", pack, keys=("SHIFT_F1",), menu="files/60")
    app.add_command("archive.extract", extract, keys=("SHIFT_F2",), menu="files/61")


# ---- opening ------------------------------------------------------------------------

def opener(app, pane, location, row):
    """Enter on a file whose name says that it is an archive."""
    if app.core.archive_kind(row[0]) is None:
        return False
    enter(app, pane, location)
    return True


def enter_current(app, pane):
    """Ctrl+PgDn: into a folder, or into a file whatever its name is."""
    row = None if pane.held else pane.list.current()
    if row is None or (row[4] or 0) & (places.DIR | places.LINK):
        return pane.open_current()
    at = fileops.joined(app, pane.location, [row[0]])
    if at is not None:
        enter(app, pane, at[0])


def enter(app, pane, location, trust=None):
    """Show the archive file ``location`` as a folder in ``pane``, unless
    the pane went elsewhere while the engine looked at the file. ``trust``:
    that of ``places.way``."""
    here = pane.location

    def there(found):
        app.work(functools.partial(app.core.archive_probe, away=found.away), app.engine,
                 location, TIMEOUT, done=looked)

    def looked(kind):
        if pane.location != here or pane.move is not None:
            return
        if kind is None:
            app.say_error("not-an-archive", location)
        else:
            pane.go(app.core.loc_archive(location, kind))

    fileops.way_to(app, location, trust, text.t("view.ask.title"), there)


def entered(app, pane):
    """A panel shows a folder: when it is the top of an archive, find out
    whether that can be changed, and say how many members were left out."""
    at = pane.location
    if app.core.loc_archive_parts(at) is None or app.core.loc_name(at):
        return

    def looked(info):
        if info is None:
            return
        app.archives[at] = bool(info[5])
        if info[6]:
            first = info[7][0]
            app.say(text.t("archive.left_out", count=info[6], name=text.shown(first[0]),
                           why=text.error(first[1])), "warning", 8)

    # the folder is shown all the same when this fails
    app.work(functools.partial(app.core.archive_info, away=pane.away), app.engine, at, TIMEOUT,
             done=looked, failed=lambda e: None)


# ---- packing ------------------------------------------------------------------------

class Endings:
    """How the name of an archive and its format go together. The ending of
    the name says the format, and a name without one gets that of the format,
    so the two never say different things."""

    def __init__(self, app):
        formats = app.core.archive_formats()
        #: format -> its first ending, of the archives the engine makes
        self.made = {f[0]: f[2][0] for f in formats if f[4]}
        self._known = sorted(((end, f[0]) for f in formats for end in f[2]),
                             key=lambda pair: -len(pair[0]))

    def of(self, name):
        """``(ending, format)`` of a name, ``("", None)`` for no archive's."""
        low = name.lower()
        for end, format_ in self._known:
            if low.endswith(end) and len(low) > len(end) and low[-len(end) - 1] not in "/\\":
                return name[-len(end):], format_
        return "", None

    def final(self, name, format_, stem):
        """The name of the file: ``name`` as it was typed, with the ending of
        the format when it has none, and ``stem`` in a folder."""
        if name.endswith(_SEPARATORS):
            name += stem
        return name if self.of(name)[1] else name + self.made[format_]

    def change(self, values, field):
        """``on_change`` of the form: a format gives the name its ending, an
        ending that was typed says the format."""
        end, format_ = self.of(values["dest"].strip())
        if field == "format" and end and format_ != values["format"]:
            return {"dest": values["dest"].strip()[:-len(end)] + self.made[values["format"]]}
        if field == "dest" and format_ in self.made:
            return {"format": format_}
        return {}


def _archive_name(app, pane, names):
    """The name an archive of ``names`` gets when the user says nothing."""
    name = names[0] if len(names) == 1 else places.own_name(app.core, pane.location)
    if len(names) == 1 and not fileops.flags_of(pane, name) & places.DIR:
        name = name.rpartition(".")[0] or name
    if not name or text.shown(name) != name:
        name = "archive"
    return name


def pack(app, pane):
    """Shift+F1: the names as a new archive, in the folder of the other
    panel when that is on a disk."""
    names = fileops.taken(app, pane)
    if names is None:
        return
    core, here, away = app.core, pane.location, pane.away
    ends = Endings(app)
    stem = _archive_name(app, pane, names)
    folder, trust = fileops.start_of(app, pane)
    if not folder or core.loc_scheme(folder) != "file":
        folder, trust = here, places.PICKED
    if core.loc_scheme(folder) != "file":           # both panels show archives
        folder = core.loc_parent(places.outside(core, folder)) or folder
        if core.loc_scheme(folder) != "file":
            app.say_error("unsupported", folder)
            return
    start = (core.loc_join(folder, stem + ends.made["zip"]), trust)

    def check(got):
        said = got["dest"].strip()
        end, format_ = ends.of(said)
        if end and format_ not in ends.made:
            return text.t("pack.not_made", end=end)
        if end and format_ != got["format"]:
            return text.t("pack.disagree", end=end, format=got["format"])
        try:
            if not 0 <= int(got["level"]) <= 9:
                raise ValueError
        except ValueError:
            return text.t("pack.level.wrong")
        return None

    def final(values):
        said = values["dest"].strip()
        if not said:
            return text.t("pack.no_name")
        said = ends.final(said, values["format"], stem)
        return text.t("pack.final", name=quoted(re.split(_SPLIT, said)[-1], 50))

    got = fileops.ask_destination(
        app, text.t("job.kind.pack"), text.t("pack.what", what=count_of(names)), here, start,
        [{"id": "format", "kind": "radio", "label": text.t("pack.format"), "value": "zip",
          "choices": [(name, name) for name in ends.made]},
         {"id": "level", "kind": "text", "label": text.t("pack.level"), "value": "6"}],
        label=text.t("pack.file"), mode="save", check=check, on_change=ends.change, final=final,
        # an earlier destination is a folder
        taken_as=lambda at: core.loc_join(at, stem + ends.made["zip"]))
    if got is None:
        return
    sources = fileops.joined(app, here, names)
    if sources is None:
        return

    def submit(folder, name, way):
        if core.loc_scheme(folder) != "file":
            app.say_error("unsupported", folder)
            return
        if name is None:                # a folder has the name of the archive
            app.say(text.t("pack.is_folder", name=core.loc_name(folder)), "danger", 8)
            return
        options = {"level": int(got["level"]), "format": got["format"]}
        where = core.loc_join(folder, name)
        target = next((p for p in (pane, app.other_pane)
                       if p is not None and p.location == folder), pane)
        app.board.submit("pack", sources, where, away=places.both(away, way), what=name,
                         folders=(folder,),
                         land=(target, folder, name),
                         done=fileops.unmark(pane, here, names), **options)

    # the file is the one the last line of the form named
    said = got["said"].strip()
    if said.endswith(_SEPARATORS):
        got["at"] = core.loc_join(got["at"], ends.final(stem, got["format"], stem))
    elif not ends.of(said)[0]:
        got["at"] = core.loc_join(core.loc_parent(got["at"]) or got["at"],
                                  core.loc_name(got["at"]) + ends.made[got["format"]])
    got["said"] = ""
    fileops.submit_to(app, pane, got, True, submit)


# ---- unpacking ------------------------------------------------------------------------

def extract(app, pane):
    """Shift+F2: everything in the archives that are selected goes to a
    folder. In an archive it is F5."""
    core, here, away = app.core, pane.location, pane.away
    if core.loc_archive_parts(here):
        fileops.transfer(app, pane, "copy")
        return
    names = fileops.taken(app, pane)
    files = None if names is None else fileops.joined(app, here, names)
    if files is None:
        return

    def look():
        """``([location in the archive], info of the only one, the first
        failure)``."""
        roots, info, why = [], None, None
        for at in files:
            try:
                kind = core.archive_probe(app.engine, at, TIMEOUT, away=away)
                if kind is None:
                    why = why or ("not-an-archive", at)
                    continue
                roots.append(core.loc_archive(at, kind))
                if len(files) == 1:
                    info = core.archive_info(app.engine, roots[0], TIMEOUT, away=away)
            except core.EngineError as e:
                why = why or (e.code, at)
        return roots, info, why

    def looked(result):
        roots, info, why = result
        if why is not None:
            app.say_error(*why)
            if pane.location == here:
                pane.refused(why[0])
            return
        app.when_free(ask, roots, info)

    def ask(roots, info):
        line = text.t("extract.what", what=count_of(names))
        if info is not None:
            line += "  " + text.t("extract.info", format=info[0], files=info[1],
                                  size=sizes.said(info[3]))
        got = fileops.ask_destination(
            app, text.t("extract.title"), line, here, fileops.start_of(app, pane),
            [fileops.rule_field(app),
             {"id": "keep_times", "kind": "check", "label": text.t("copy.keep_times"),
              "value": True}])
        if got is None:
            return

        def submit(folder, _name, way):
            app.board.submit("copy", roots, folder, away=places.both(away, way),
                             what=count_of(names), folders=(folder,),
                             done=done, exists=got["exists"],
                             keep_times=got["keep_times"])

        def done(job):
            # which archive a member belongs to is not in its path in the folder
            if not (job.errors or job.skipped):
                fileops.unmark(pane, here, names)(job)

        # everything in an archive has no one name: the destination is a folder
        fileops.submit_to(app, pane, got, False, submit)

    app.work(look, done=looked)
