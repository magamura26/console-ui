"""Alt+Enter: what the entry under the cursor, or what is marked, is.

The box only shows (``PropertiesBox`` of ConVU, so the two programs have one).
All facts come from the engine, on a worker thread. A fact a place does not
have has no row: an archive has no owner's name, a server no creation time. Of
a link the link itself is meant: where it leads is shown as text, and nobody
goes there. A name for an owner comes from this machine alone, as in the dialog
for the attributes; nobody else is asked. On an SFTP or SCP site it is the name
the server has, with its number, and a row says what the account that is logged
in may do.

Two things are counted only when their button is pressed, each by a quiet job of
the engine with a number that grows and a button that ends it: a checksum of a
file, and what is in the folders. The box ends its job when it closes.
"""
import os

from console_ui import i18n
from console_ui.widgets_files import BROKEN, SPECIAL

from .. import text
from .._convu import embed
from ..core import attrs, places
from ..ui import rights, sizes
from ..ui.attrs_box import ls_form, time_text
from ..ui.pick import pick
from . import attributes, fileops
from .checksum import SUMS
from .view_edit import reach

__all__ = ["Properties", "facts", "register"]

#: What has no bytes of its own that a checksum could be of.
_NO_FILE = places.DIR | places.LINK | SPECIAL | BROKEN
#: The times: {row of the box: place in the row of the engine}. ``made`` is one
#: only where there are attributes of Windows: elsewhere it is ``changed`` again.
_TIMES = (("modified", 5), ("accessed", 7), ("made", 6), ("changed", 14))
#: Results of a job that are asked for at a time.
_CHUNK = 1000


def register(app):
    app.properties = Properties(app)
    app.board.watch_hooks.append(app.properties.news)
    app.add_command("file.properties", app.properties.of_marked, keys=("ALT_ENTER",),
                    menu="files/43")


def facts(engine, core, at, away, real):
    """``([(row, value), ...], flags, size)`` of the entry ``at``, whose place is
    ``real``. Waits. ``EngineError`` when it cannot be looked at."""
    row = engine.stat(at, follow=False, away=away)
    size, mode, flags, windows = row[1], row[3], row[4] or 0, row[11]
    asked, out = attrs.Attributes(engine), []
    archive, site = core.loc_archive_parts(real) is not None, places.site_of(core, real)
    if flags & places.LINK:
        out.append(("type", text.t("attr.kind.broken-link" if flags & BROKEN
                                   else "attr.kind.link")))
        held = places.held(engine, core, at, away)
        out.append(("target", "?" if held is None else text.shown(held)))
    else:
        kind, detail = asked.info(at, follow=False, away=away)
        out.append(("type", text.t("attr.kind." + kind) + (
            ": " + text.shown(detail) if detail else "")))
        if size is not None:
            out.append(("size", sizes.both(size)))
    for name, i in _TIMES:
        if row[i] is not None and (name != "made" or windows is not None):
            out.append((name, " ".join(time_text(row[i] // 1000000)).strip() or "?"))
    if windows is not None:
        out.append(("attributes", ", ".join(
            text.t("attr.attr.%d" % bit) for bit in sorted(_known()) if windows & bit) or "-"))
        owner = _quiet(core, asked.owner, at, away=away)
        if owner:
            out.append(("owner", _account(core, "user", owner)))
    else:
        if mode is not None and not flags & places.LINK:        # a link has no rights of its own
            letter = "d" if flags & places.DIR else "-"
            out.append(("rights", "%04o  %s" % (mode & 0o7777, ls_form(mode, letter))))
        called = (None, None, None) if site is None else \
            _quiet(core, engine.people, at, row[8], row[9], mode) or (None, None, None)
        if called[2] is not None:
            out.append(("yours", rights.said(called[2], bool(flags & places.DIR))))
        for name, kind, number, its in (("owner", "user", row[8], called[0]),
                                        ("group", "group", row[9], called[1])):
            if number is not None and its is not None:
                out.append((name, "%s  (%s)" % (text.shown(its), number)))
            elif number is not None:
                # another machine, or an archive: the number is not one of this machine
                out.append((name, str(number) if archive or site is not None
                            else _account(core, kind, number)))
    if (row[10] or 0) > 1 and not flags & places.DIR:
        out.append(("links", i18n.fmt_number(row[10])))
    return out, flags, size


def _known():
    """The bits of Windows that have a name."""
    return set(attributes._CHANGED) | set(attributes._SAID)


def _quiet(core, call, *args, **kw):
    try:
        return call(*args, **kw)
    except core.EngineError:
        return None


def _account(core, kind, number):
    """The account, with its name when this machine has it."""
    name = _quiet(core, attrs.account_name, kind, number)
    return "%s  (%s)" % (text.shown(name), number) if name else str(number)


class Properties:
    """The command, and the box while it is open."""

    def __init__(self, app):
        self.app = app
        self.box = None
        self.entry = None           # the quiet job of the box, or None
        self.row = None             # the row it fills

    # ---- what it is about --------------------------------------------------------------
    def of_marked(self, app, pane):
        """The command of the panels."""
        names = fileops.taken(app, pane)
        sources = None if names is None else fileops.joined(app, pane.location, names)
        if sources is None:
            return
        change = self._change(pane, names, sources)
        if len(sources) > 1:
            self._several(pane, names, sources, change)
            return
        at, here, away = sources[0], pane.location, pane.away
        real = app.temp.real(at)

        def failed(e):
            app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None),
                          getattr(e, "reason", None))
            if pane.location == here:
                pane.refused(getattr(e, "code", None))

        app.work(facts, app.engine, app.core, at, away, real, failed=failed,
                 done=lambda found: app.when_free(self._one, at, real, away, found, change))

    def of_document(self, window, doc):
        """Those of the file a window shows, not of the private copy of it."""
        app, at = self.app, window.location
        more = [("doc." + name, value) for name, value in embed.document_rows(doc)]

        def show(away):
            app.work(facts, app.engine, app.core, at, away, at,
                     done=lambda found: app.when_free(self._one, at, at, away, found, None, more,
                                                      doc.source.size))

        def absent(_away):          # a new file that was not saved yet
            app.when_free(self._one, at, at, (), ([], SPECIAL, None), None, more)

        reach(app, at, None, show, absent)

    def _change(self, pane, names, sources):
        """What opens the dialog for the attributes, None where there is none."""
        app, here = self.app, pane.location
        if app.core.loc_archive_parts(here) and (fileops.fixed(app, here) or os.name == "nt"):
            return None             # (on Windows the dialog cannot read a member of an archive)
        return lambda: app.doing("file.attributes", attributes.open_dialog, app, pane, names,
                                 sources)

    # ---- the rows ----------------------------------------------------------------------
    def _one(self, at, real, away, found, change=None, more=(), shown=None):
        """The box of one entry. ``more``: the rows of a document; ``shown``: the
        size of what it shows, which is another one when the file has changed."""
        said, flags, size = found
        core = self.app.core
        rows = [("name", text.shown(places.own_name(core, real))),
                ("path", "".join(part for part, _at in places.segments(core, real)))]
        rows += list(said)
        if shown is not None and shown != size:
            rows.append(("doc.size", sizes.both(shown)))
        rows += more
        buttons = []
        if not flags & _NO_FILE:
            buttons += [("sha256", text.t("sum.algo.sha256")), ("other", text.t("prop.other"))]
        elif flags & places.DIR and not flags & places.LINK:
            buttons.append(("inside", text.t("prop.count")))
        self._show(rows, [at], away, buttons, change)

    def _several(self, pane, names, sources, change):
        """The box of more than one: how many, and the sizes that are known."""
        size, left = pane.list.selected_size() if pane.list.selected_count() else (None, 0)
        rows = [("marked", text.t("files.count", count=i18n.fmt_number(len(sources))))]
        if size is None or left and not size:
            rows.append(("size", text.t("info.unknown")))
        else:
            rows.append(("size", text.t("size.part", size=sizes.both(size)) if left
                         else sizes.both(size)))
        folders = any(fileops.flags_of(pane, name) & places.DIR for name in names)
        self._show(rows, sources, pane.away,
                   [("inside", text.t("prop.count"))] if folders else [], change)

    def _show(self, rows, sources, away, buttons, change):
        app = self.app
        if change is not None:
            buttons = buttons + [("change", text.t("act.file.attributes").replace("&", ""))]

        def there():
            """The buttons there are now."""
            if self.entry is not None:
                return [("cancel", text.t("job.choice.cancel")),
                        ("close", text.t("prop.close"))]
            return buttons + [("close", text.t("prop.close"))]

        def press(name):
            if name == "cancel":
                self._end()
            elif name == "change":
                return True
            elif name == "inside":
                self._start("inside", "size", sources, away, self._counted)
            elif name == "other":
                got = pick(app, text.t("prop.other"),
                           [text.t("sum.algo." + algo) for algo in SUMS[1:]], under=box.draw)
                if got is not None:
                    self._sum(SUMS[1 + got[1]], sources, away)
            else:
                self._sum(name, sources, away)
            return None

        box = embed.PropertiesBox(app, text.t("prop.title"),
                                  [(name, text.t("prop." + name), value) for name, value in rows],
                                  there, press, text.t("prop.hint"))
        self.box = box
        try:
            got = box.run()
        finally:
            self._end()
            self.box = None
        if got == "change":
            change()

    # ---- the job of the box ------------------------------------------------------------
    def _sum(self, algo, sources, away):
        self._start(algo, "checksum", sources, away, lambda job, found: found[0][1], algo=algo)

    def _start(self, row, kind, sources, away, said, **options):
        """``said(job, results)``: the value of the row when the job has ended."""
        app, box = self.app, self.box

        def done(job):
            if self.entry is not entry:
                return              # it was ended here, or the box is another one
            self.entry = None
            found = self._results(job)
            if job.state == "done" and found:
                self._say(row, said(job, found))
                return
            code = job.error or next((line for line in app.board.jobs.whole_log(job.id)
                                      if line.kind != "note"), None)
            self._say(row, "?" if code is None else text.error(code.code, code.path, code.reason))

        entry = app.board.submit(kind, sources, away=away, quiet=True, errors="skip", done=done,
                                 **options)
        if entry is not None and self.box is box:
            self.entry, self.row = entry, row
            self._say(row, "\u2026")

    def _results(self, job):
        out = []
        while True:
            more = self.app.board.jobs.results(job.id, len(out), _CHUNK)
            if not more:
                return out
            out += more

    def _counted(self, job, found):
        files, folders, size = (sum(row[i] for row in found) for i in (1, 2, 3))
        if len(found) == 1:
            folders -= 1            # the job counts the folder itself too
        said = text.t("prop.inside.is", size=sizes.both(size), files=i18n.fmt_number(files),
                      folders=i18n.fmt_number(folders))
        left = job.errors + job.skipped
        return said + (" " + text.t("prop.inside.left", count=left) if left else "")

    def _say(self, row, value):
        if self.box is not None:
            key = "sum.algo." + row if row in SUMS else "prop." + row
            self.box.set(row, text.t(key), value)

    def news(self, entry):
        """A quiet job got on (``watch_hooks``)."""
        if entry is not self.entry or entry.over:
            return
        job = entry.job
        if job.kind == "size":
            self._say(self.row, text.t("size.counting"))
        elif job.fraction is not None:
            self._say(self.row, "%d%%" % (job.fraction * 100))

    def _end(self):
        """End the job of the box; its row goes."""
        entry, self.entry = self.entry, None
        if entry is not None:
            self.app.board.cancel(entry)
            self.box.drop(self.row)
