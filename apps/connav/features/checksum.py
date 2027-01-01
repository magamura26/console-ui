"""Checksums: make them, write them to a file, and check such a file.

Both are jobs of the engine. A checksum file is one line for each file, as
``sha256sum`` and ``md5sum`` write it; the names in it count from the folder of
the panel, so it is written there. Without a file the sums are shown in a list,
which is the only way for a temp panel (its entries have no folder in common)
and for an archive."""
from console_ui.dialogs import form_dialog

from .. import text
from ..core import places
from ..ui.fit import quoted
from ..ui.jobs_view import count_of
from ..ui.pick import pick
from . import fileops

__all__ = ["make", "register", "verify"]

#: The sums; the name is also the ending of a file with them.
SUMS = ("sha256", "md5", "crc32")
#: Rows of a list.
SHOWN = 10_000


def register(app):
    app.add_command("file.checksum", make, menu="files/70")
    app.add_command("file.verify", verify, menu="files/71")


def make(app, pane):
    """The sums of the marked entries, with all files below the folders."""
    names = fileops.taken(app, pane)
    sources = None if names is None else fileops.joined(app, pane.location, names)
    if sources is None:
        return
    core, here, away = app.core, pane.location, pane.away
    in_file = pane.temp is None and not core.loc_archive_parts(here)
    base = names[0] if len(names) == 1 else places.own_name(core, here) or "files"
    fields = [{"kind": "label", "label": text.t("sum.what", what=count_of(names))},
              {"id": "algo", "kind": "radio", "label": text.t("sum.algo"), "value": SUMS[0],
               "choices": [(algo, text.t("sum.algo." + algo)) for algo in SUMS]}]
    first = "%s.%s" % (text.shown(base), SUMS[0])
    if in_file:
        fields += [{"id": "write", "kind": "check", "label": text.t("sum.write"), "value": True},
                   {"id": "name", "kind": "text", "label": text.t("sum.name"), "value": first}]
    # the name in the field is one that can be drawn; until it is changed it means this one
    own = {"%s.%s" % (text.shown(base), algo): "%s.%s" % (base, algo) for algo in SUMS}

    def name_of(got):
        said = own.get(got["name"], got["name"].strip())
        return None if app.core.loc_name(core.loc_join(here, said)) != said else said

    def wrong(got):
        if not got.get("write"):
            return None
        try:
            return None if name_of(got) else text.error("invalid-name")
        except (core.EngineError, UnicodeError, ValueError):
            return text.error("invalid-name")

    def changed(got, field):
        if field == "algo" and in_file and got["name"] in own:
            return {"name": "%s.%s" % (text.shown(base), got["algo"])}
        return None

    got = form_dialog(app, text.t("job.kind.checksum"), fields, validate=wrong, on_change=changed)
    if got is None:
        return
    if not got.get("write"):
        app.board.submit("checksum", sources, away=away, what=count_of(names), algo=got["algo"],
                         done=lambda job: _show(app, job))
        return
    to = core.loc_join(here, name_of(got))

    def start():
        app.board.submit("checksum", sources, to, away=away, what=count_of(names), folders=(here,),
                         algo=got["algo"], done=lambda job: _wrote(app, job, to))

    def look():
        try:
            app.engine.stat(to, follow=False, away=away)
            return True
        except core.EngineError as e:
            if e.code != "not-found":
                raise
            return False

    def looked(there):
        if not there or app.ask_yes(text.t("job.kind.checksum"),
                                    text.t("sum.exists", name=quoted(core.loc_name(to)))):
            start()

    app.work(look, done=lambda there: app.when_free(looked, there) if there else start())


def _nothing(app, job):
    """True, after a message, when a job that ended summed no file."""
    if job.state != "done" or job.files_done:
        return False
    app.say(text.t("sum.nothing.left_out" if job.errors or job.skipped else "sum.nothing"),
            "warning", 8)
    return True


def _wrote(app, job, to):
    if not _nothing(app, job) and job.state == "done" and not job.errors and not job.skipped:
        app.say(text.t("sum.written", count=job.files_done, name=quoted(app.core.loc_name(to))))


def _all(app, job):
    out = []
    while len(out) < SHOWN:
        more = app.board.jobs.results(job.id, len(out), 1000)
        if not more:
            break
        out += more
    return out


def _show(app, job):
    found = _all(app, job)
    if not found:
        _nothing(app, job)
        return

    def show():
        at = 0
        while True:
            got = pick(app, text.t("sum.title", count=job.files_done),
                       [("%s  " % row[1], row[0]) for row in found], at, ("F5",),
                       text.t("sum.hint"))
            if got is None:
                return
            key, at = got
            app.copy(found[at][1] if key == "ENTER" else
                     "".join("%s  %s\n" % (row[1], app.temp.path(row[0])) for row in found))
            app.say(text.t("sum.copied"))
            if key == "ENTER":
                return

    app.when_free(show)


def verify(app, pane):
    """Are the files that the marked checksum files name as they were?"""
    names = fileops.taken(app, pane)
    if names is None:
        return
    if any(fileops.flags_of(pane, name) & places.DIR for name in names):
        app.say(text.t("sum.no_file"), "warning")
        return
    sources = fileops.joined(app, pane.location, names)
    if sources is not None:
        app.board.submit("verify", sources, away=pane.away, what=count_of(names), errors="skip",
                         done=lambda job: _verified(app, pane, job))


def _verified(app, pane, job):
    if job.state != "done":
        return
    found = _all(app, job)
    if not found:
        if not job.files_done:
            app.say(text.t("sum.no_sums"), "warning", 8)
        elif job.skipped:
            app.say(text.t("sum.good.lines", count=job.files_done, bad=job.skipped), "warning", 8)
        else:
            app.say(text.t("sum.good", count=job.files_done), "success", 6)
        return

    def show():
        got = pick(app, text.t("sum.bad", bad=job.results, good=job.files_done),
                   [("%s  " % text.t("sum.status." + row[1]), row[0]) for row in found], 0, (),
                   text.t("sum.bad.hint"))
        if got is None or pane not in app.panes:
            return
        at = found[got[1]][0]
        above = app.core.loc_parent(at)
        if above is not None:
            pane.go(above, places.own_name(app.core, at), trust=places.PICKED)

    app.when_free(show)
