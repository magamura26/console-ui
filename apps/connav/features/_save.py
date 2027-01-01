"""F2 and Save As in the editor: the private copy goes over the user's file.

ConVU edits a private copy (``features._outside``) and writes that one. Here
it goes back: ``Saver.saved`` looks at the way and at the file, asks where the
two are not what they were, and starts one copy job. The engine writes a part
file beside the file and renames it, so the file is the old one or the new one
at any moment, and goes by no link that leads away without the pair the user
said yes to.

What the user is asked before anything is written or opened:

* the way there leads away over a link nobody said yes to: the question of the
  panels, with the whole text of the link;
* the file is not the one that was opened (another identity, size, time or
  change time, which moves with its rights and its names too), it is gone, there
  is one where none was, or its name is a link by now:
  ``Reload``, ``Save as``, ``Overwrite`` or ``Cancel``. ``Overwrite`` puts the
  file in the place of such a link; what the link leads to is not touched. What
  is not seen: a program that wrote the file where it is, with as many bytes
  and within the same tick of the clock of its file system, or, where a file
  system has no change time, one that puts the time back. The job writes over
  the file of this look and no other (``replaces``); when it is another one by
  then, the look is done again. A job that failed can have moved the change time
  itself, so the file is looked at when it has ended (``_moved``);
* the new file cannot have the rights of the old one: below.

A file that was a link inside this machine when it was opened is written where
the link leads, so it stays a link.

Until the job has ended well the copy is ``unsent``: the window keeps its mark
and F2 tries again.

What the new file has of the old one: owner, group, permission bits and access
list, and on Windows the bits read-only, hidden, system and archive. The engine
puts the rights on before the file has its name (``rights="keep"``), or writes
nothing. Then the user is asked:

1. The file for him alone (``rights="owner-only"``), or Cancel.
2. When that cannot be done either: the rights a new file gets in that folder,
   which can be wider than the old ones; Save as; or Cancel. A yes holds for
   this copy, so for this window, until the file is read again, is another one
   or gets another place (``Copy.new_rights``). It is no way past the first two: each save tries
   them before, without a question, and says what became of the rights.

The disks where only the last one works are those that do not show the rights of
their files: a drive of Windows seen from its Linux subsystem, and every disk of
macOS.

A file that is gone has no rights any more, and what is known of them (bits,
owner and group, but no list) is not all: nothing of it is put back. It is made
again for the user alone (``rights="owner-only"`` for a name that is free,
``replaces=()``), which the question says before. Where the engine cannot do
that, the user is asked again, as in 2. When something has the name by then,
the look is done again. A member of an archive has no rights of that kind.

It is a new file under the old name, as in ConVU alone: other names of the old
one (hard links) keep the old text, and other streams, extended attributes that
are data and compression are those a new file gets in that folder.
"""
import os

from .. import text
from ..core import jobs, places, programs
from ..ui.ask_rows import ask_rows
from ._outside import LEFTOVERS, SHORT, facts_of
from .fileops import ask_destination, submit_to

__all__ = ["Changed", "Saver", "Seen", "look_at"]

_POSIX = os.name != "nt"
#: The bits of Windows a file keeps: read-only, hidden, system, archive.
READ_ONLY, ARCHIVE, KEPT_BITS = 1, 0x20, 0x27
#: Links in a row that are followed by their texts.
LINKS = 40
#: The words of "rights-not-kept" that have a text of their own.
RIGHTS = ("owner", "group", "mode", "access list", "label", "encryption", "link", "unread")
#: What the detail of "rights-not-kept" begins with when the file was written all
#: the same: the job is done then, and only its rights are not those of the old one.
WRITTEN = "the new file has the name"


def _rights(lost):
    """The words of a "rights-not-kept" as text."""
    return "; ".join(text.t("save.right." + one.replace(" ", "_")) if one in RIGHTS
                     else text.shown(one) for one in lost)


class Changed(Exception):
    """The file cannot be written as it is; the text says why."""


class Seen:
    """What a file was at one look. ``at``: the file itself, behind the link
    at its name whose text is ``link`` (None: no link). ``facts``: ``(size,
    time, volume, file id)``, None when there was none. ``changed``: its change
    time, which no program can set back; None where the file system has none.
    ``row``: that of ``engine.stat``."""

    __slots__ = ("at", "link", "facts", "changed", "row")

    def __init__(self, at, link=None, row=None):
        self.at, self.link, self.row = at, link, row
        self.facts = None if row is None else (row[1], row[5], row[12], row[13])
        self.changed = None if row is None else row[14]

    def replaced(self, itself=False):
        """The entry as the option ``replaces`` of a job names it: the job
        writes over this one and no other. ``itself``: it is the link."""
        return jobs.replaces_row(self.row, self.link if itself else None)

    def same_but_changed(self, other):
        """The same but for the change time."""
        # another text is another link, also when it has the number and the
        # times of the one before it: both can be given
        return places.folded(self.at) == places.folded(other.at) \
            and self.link == other.link and self.facts == other.facts

    def same(self, other):
        return self.same_but_changed(other) \
            and (None in (self.changed, other.changed) or self.changed == other.changed)


def look_at(engine, core, location, away, follow=True):
    """What is at ``location`` now, ``Seen``. ``away``: that of the ``Way``
    there. Without ``follow`` it is the entry itself, and nothing behind a
    link is asked. Waits."""
    try:
        row = engine.stat(location, follow=False, away=away)
    except core.EngineError as e:
        if e.code in places.GONE:
            return Seen(location)
        raise
    if not (row[4] or 0) & places.LINK:
        return Seen(location, None, row)
    said = engine.link_text(location, away=away)
    if not follow:
        return Seen(location, said, row)
    return Seen(_behind(engine, core, location, away), said,
                engine.stat(location, follow=True, away=away))


def _behind(engine, core, location, away):
    """The file the link at ``location`` stands for, as a place without a link
    in its name. Its texts are followed as they are written, which is wrong
    where ``..`` stands behind another link: so what is found has to be the
    file the system finds, else ``Changed``. Waits."""
    want = engine.stat(location, follow=True, away=away)
    at = location
    try:
        for _link in range(LINKS):
            row = engine.stat(at, follow=False, away=away)
            if not (row[4] or 0) & places.LINK:
                if None not in want[12:14] and row[12:14] == want[12:14]:
                    return at
                break
            at = core.loc_resolve(core.loc_parent(at), engine.link_text(at, away=away))
    except (core.EngineError, UnicodeError, ValueError, TypeError):
        pass
    raise Changed(text.t("save.link", name=core.loc_name(location)))


class Saver:
    """See the module text. All methods belong to the loop thread, but those
    whose text says that they wait. ``docs``: the ``Documents``."""

    def __init__(self, app, docs):
        self.app, self.docs = app, docs

    # ---- F2 -------------------------------------------------------------------------------
    def saved(self, win, then):
        """ConVU wrote the copy of ``win``: send it back; ``then(ok)`` when
        that has ended. One job at a time: what is saved meanwhile goes with
        the next one."""
        copy = win.copy
        copy.unsent = True
        copy.waiting.append(then)
        if copy.busy:
            copy.again = True
            return
        copy.busy = True
        self._start(win, copy)

    def _over(self, win, copy, ok):
        """One round has ended."""
        if copy.again:
            copy.again = False
            copy.unsent = True
            self._start(win, copy)
            return
        copy.busy = False
        if copy.closed:
            self.app.outside.discard(copy)
        waiting, copy.waiting = copy.waiting, []
        self.app.invalidate()
        for fn in waiting:
            fn(ok)

    def _start(self, win, copy, again=False):
        """``again``: the job found another file than the look before it."""
        app = self.app

        def looked(found):
            block, now, away, mine, private = found
            if block is not None:
                app.when_free(ask_way, block)
            elif not now.same(copy.seen):
                app.when_free(self._conflict, win, copy, now, away, mine, private)
            else:
                self._send(win, copy, now, away, mine, private, again=again)

        def ask_way(block):
            said, rows = places.question(block)
            if app.ask_yes(text.t("save.ask.title"), said, rows, whole=True):
                places.allow(app.allowed, (block,))
                self._start(win, copy)
            else:
                self._unsent(win, copy)

        app.work(self._look, copy, done=looked, failed=lambda e: self._failed(win, copy, e))

    def _look(self, copy):
        """``(block, what is there, the links on the way, those on the way to
        the copy, size and time of the copy)``. Waits."""
        app = self.app
        core, engine = app.core, app.engine
        mine = app.outside.ways_to(copy)
        private = facts_of(engine, core, copy.at, mine)
        at = core.loc_parent(copy.location)
        found = self._way(at)
        if found.block is None:
            if found.missing is not None:
                raise core.EngineError("not-found", 0, found.missing, None, "not-found")
            now = look_at(engine, core, copy.location, found.away, False)
            if now.link is not None and now.link == copy.seen.link:
                # it was this link when the file was opened, so it is followed
                found = self._way(copy.location)
                if found.missing is not None:
                    now = Seen(copy.seen.at, now.link)
                elif found.block is None:
                    now = look_at(engine, core, copy.location, found.away)
        if found.block is not None:
            return found.block, None, (), mine, private
        self._writable(copy, now)
        return None, now, found.away, mine, private

    def _way(self, at):
        app = self.app
        found = places.way(app.engine, app.core, at, frozenset(app.allowed))
        if found.error is not None:
            raise app.core.EngineError(found.error, 0, found.at, None, found.error)
        return found

    def _writable(self, copy, now):
        """A file that says it is not to be written is not replaced either."""
        row = now.row
        if row is None or now.link is not None and now.link != copy.seen.link:
            return
        if self.app.core.loc_scheme(now.at) == "file" and (
                row[3] is not None and not row[3] & 0o222 if _POSIX else (row[11] or 0) & READ_ONLY):
            raise Changed(text.t("save.read_only", name=self.app.core.loc_name(now.at)))

    def _conflict(self, win, copy, now, away, mine, private):
        """The file is not what it was."""
        app, was = self.app, copy.seen
        name = text.shown(app.core.loc_name(copy.location))
        rows, reload_ = (), True
        if now.link is not None and now.link != was.link:
            said, rows = text.t("save.is_link", name=name), (("", now.link),)
        elif now.facts is None:
            said, reload_ = text.t("save.gone", name=name), False
            if places.can(app.core, now.at, "rights"):
                said += " " + text.t("save.gone.alone")
        elif was.facts is None:
            said, reload_ = text.t("save.there", name=name), False
        else:
            said = text.t("save.changed", name=name)
        does = (["reload"] if reload_ else []) + ["save_as", "overwrite", "cancel"]
        got = does[app.unasked(ask_rows, app, text.t("save.conflict.title"), said, rows,
                               [text.t("save." + do) for do in does], whole=True)]
        if got == "overwrite":
            link, copy.new_rights = None, False         # that yes was for the file before this one
            if now.link is not None and now.link != was.link:
                link, now = now, Seen(copy.location)    # the file takes the place of the link
            self._send(win, copy, now, away, mine, private, link,
                       "keep" if now.row is not None or link is not None else "owner-only")
            return
        if got == "cancel":
            self._unsent(win, copy)
            return
        self._over(win, copy, False)
        if got == "reload" and win.copy is copy:
            self.docs.again(win)
        elif got == "save_as" and win.copy is copy:
            self.save_as(win)

    def _send(self, win, copy, now, away, mine, private, link=None, rights="keep", again=False):
        """``link``: the ``Seen`` of a link that the file takes the place of.
        ``rights``: that of the job; None: those of a new file."""
        app = self.app
        core = app.core
        there = now if link is None else link
        row = there.row
        # it was there, and is gone (on a site too: without this the file came
        # back with the mode the server gives a new one)
        rightful = places.can(core, now.at, "rights")
        back = row is None and copy.seen.row is not None and rightful
        options = {"replaces": there.replaced(link is not None)} if row is not None else \
            {"replaces": ()} if back else {"exists": "skip"}
        # (a file of a site keeps owner, group and mode too: the engine puts them
        # on over SFTP. Without this the new file had the mode of the private copy.)
        if back or row is not None and rightful:
            options.update({"rights": rights} if rights else {"keep_mode": False})
        elif not rightful and places.can(core, now.at, "site"):
            # the engine hands on what it can of the old mode; never that of the copy
            options["keep_mode"] = False
        folder, name = core.loc_parent(now.at), core.loc_name(now.at)
        shown = {core.loc_parent(copy.location), folder}
        narrow, other = False, None

        def start(more):
            entry = app.board.submit("copy", [copy.at], folder, away=places.both(mine, away),
                                     what=name, folders=tuple(shown), done=ended, name=name,
                                     own=("changed", "rights-not-kept") + ("exists",) * back,
                                     **dict(options, **more))
            if entry is None:
                self._unsent(win, copy)

        def ended(job):
            nonlocal narrow, other
            log = [line for line in app.board.jobs.whole_log(job.id) if line.kind == "error"] \
                if job.errors else []
            if any(line.code == "rights-not-kept" and (line.detail or "").startswith(WRITTEN)
                   for line in log):
                other = [line.detail or text.error(line.code) for line in log]
            if job.state != "done" or job.skipped or job.errors and other is None:
                app.work(self._moved, there, away, done=lambda seen: failed(job, seen),
                         failed=lambda _e: failed(job, there))
                return
            # the yes was for other rights than these
            narrow = copy.new_rights and any(
                line.code == "owner-only" for line in app.board.jobs.whole_log(job.id))
            app.work(self._after, copy, now, away, private, done=sent,
                     failed=lambda e: self._failed(win, copy, e))

        def failed(job, seen):
            nonlocal now, link, there
            log = app.board.jobs.whole_log(job.id)
            # (something that came since is an error of its own only when the file was there before)
            why = next((line for line in log if line.kind == "error"), job.error)
            detail = why.detail or "" if why is not None else ""
            kept = "is kept" in detail or any(form in detail for form in LEFTOVERS)
            if kept:
                app.leftovers.left(folder)
                app.when_free(self._kept, name, detail)
            code = why.code if why is not None else "changed" if job.skipped else None
            if code == "changed" or back and code == "exists":
                if not again:
                    self._start(win, copy, True)
                    return
                if detail and not kept:
                    app.when_free(self._says, name, now.at, detail)
                else:
                    app.say_error(code, now.at)
            elif seen is not there:
                # it is the file of the look, with another change time: that of the job
                if copy.seen.same(there):
                    copy.seen = seen
                now, link, there = (seen, None, seen) if link is None else (now, seen, seen)
            if code == "rights-not-kept" and self._other_rights(
                    win, copy, name, rights, detail.split(", "), send, back):
                return
            self._unsent(win, copy)

        def send(other):
            self._send(win, copy, now, away, mine, private, link, other, again)

        def sent(seen):
            copy.seen, copy.unsent = seen, False
            if narrow:
                app.say(text.t("save.narrowed", name=name), "warning", 12)
            elif options.get("keep_mode") is False:
                app.say(text.t("save.new_rights", name=name), "warning", 12)
            if other is not None:
                app.when_free(self._written, name, other)
            self._over(win, copy, True)

        app.work(self._dress, copy, now, mine, row is not None, done=start,
                 failed=lambda e: self._failed(win, copy, e))

    def _moved(self, there, away):
        """The file ``there``, which a job that failed was to replace, as it is
        now; ``there`` itself when it is not that one any more. Such a job may
        have touched it at its last step. Waits."""
        if there.row is None:
            return there
        engine = self.app.engine
        row = engine.stat(there.at, follow=False, away=away)
        now = Seen(there.at, there.link, row)
        if (row[4] or 0) & places.LINK and engine.link_text(there.at, away=away) != there.link:
            return there
        return now if now.same_but_changed(there) else there

    def _says(self, name, at, detail):
        """The file was changed twice while it was saved: all the engine says."""
        app = self.app
        app.unasked(ask_rows, app, text.t("save.conflict.title"),
                    text.error("changed", app.core.loc_path(at) if app.core.loc_scheme(at) == "file"
                               else at) + ".\n" + text.t("save.says", name=text.shown(name)),
                    (("", detail),), [text.t("dest.ok")], whole=True)

    def _written(self, name, details):
        """The file is saved, and has other rights than the old one: which were
        not kept, and all the engine says about it."""
        app = self.app
        lost = [one for detail in details if detail.startswith(WRITTEN)
                for one in detail.rpartition("(")[2].rstrip(")").split(", ")]
        app.unasked(ask_rows, app, text.t("save.rights.title"),
                    text.t("save.other_rights", name=text.shown(name), what=_rights(lost)),
                    [("", detail) for detail in details], [text.t("dest.ok")], whole=True)

    def _kept(self, name, detail):
        """What had the name has another one now, and nothing else tells the
        user which: all of ``detail`` is shown, in the words of the engine."""
        app = self.app
        app.unasked(ask_rows, app, text.t("save.kept.title"), text.t("save.kept", name=text.shown(name)),
                    (("", detail),), [text.t("dest.ok")], whole=True)

    def _other_rights(self, win, copy, name, rights, lost, send, back):
        """The file cannot have the rights ``lost`` of the old one: ``send``
        with others, when the user wants that. False: there are none. ``back``:
        there is no old one any more."""
        app = self.app

        def alone():
            if app.unasked(ask_rows, app, text.t("save.rights.title"),
                           text.t("save.rights", name=text.shown(name), what=_rights(lost)), (),
                           [text.t("save.alone"), text.t("save.cancel")], whole=True) == 0:
                send("owner-only")
            else:
                self._unsent(win, copy)

        def as_new():
            there = ".site" if back and places.can(app.core, copy.location, "site") else ""
            got = app.unasked(ask_rows, app, text.t("save.rights.title"),
                              text.t("save.gone.wider" + there if back else "save.hidden",
                                     name=text.shown(name)), (),
                              [text.t("save.as_new"), text.t("save.save_as"), text.t("save.cancel")],
                              whole=True)
            if got == 0:
                copy.new_rights = True
                send(None)
                return
            self._unsent(win, copy)
            if got == 1 and win.copy is copy:
                self.save_as(win)

        if rights == "keep":
            if copy.new_rights:
                send("owner-only")
            else:
                app.when_free(alone)
        elif rights == "owner-only":
            if copy.new_rights:
                send(None)
            else:
                app.when_free(as_new)
        return rights is not None

    def _after(self, copy, now, away, private):
        """The file as it is after the job. Waits."""
        engine, core = self.app.engine, self.app.core
        # the work is in the file now, and no longer in the copy alone
        self.app.outside.note(copy.folder, copy.location, private)
        row = engine.stat(now.at, follow=False, away=away)
        copy.member = row[1], row[5]
        return Seen(now.at, now.link, row) if core.loc_scheme(now.at) == "file" else \
            look_at(engine, core, copy.location, away)

    def _dress(self, copy, now, mine, there):
        """Give the copy what the job then takes along to the file, and return
        the options of the job for that. Of a file that is ``there`` that is
        the bits of Windows; the engine sees to the rights. Waits."""
        app = self.app
        if app.core.loc_scheme(now.at) != "file":
            return {}

        def give(**what):
            return app.outside.quiet(SHORT, "attrs", [copy.at], mine, **what)[0]

        row = now.row
        if row is None or _POSIX or not there:
            return {"sync": True}
        own = app.engine.stat(copy.at, follow=False, away=mine)
        if row[11] is not None and own[11] is not None:
            want, have = (row[11] | ARCHIVE) & KEPT_BITS, own[11] & KEPT_BITS
            if want != have:
                give(attrs_set=want & ~have, attrs_clear=have & ~want)
        return {"sync": True}

    def _unsent(self, win, copy):
        """Say that the file is as it was, and where the text is. Every end of a
        save without a file comes here, also after a Cancel: ConVU has said
        "saved" of the copy by then."""
        self._say_unsent(copy)
        self._over(win, copy, False)

    def _say_unsent(self, copy):
        core = self.app.core
        self.app.say(text.t("save.unsent", name=core.loc_name(copy.location),
                            path=core.loc_path(copy.at)), "danger", 12)

    def _failed(self, win, copy, e):
        app = self.app
        if isinstance(e, Changed):
            app.say(str(e), "danger", 8)
        else:
            app.outside.failed(e)
        self._unsent(win, copy)

    # ---- Save As ------------------------------------------------------------------------------
    def save_as(self, win):
        """Ask for a place and write the text there; the window is about that
        file from then on. When it comes to nothing, it is about the old one."""
        app, copy = self.app, win.copy
        core = app.core
        if copy is None or win.document is None:
            return
        if win.document.saving:
            win.say_unwritten(True)
            return
        if copy.busy:
            copy.waiting.append(lambda ok: self.save_as(win))
            return
        base = core.loc_parent(copy.location)
        got = ask_destination(app, text.t("save.as.title"),
                              text.t("save.as", name=text.shown(core.loc_name(copy.location))),
                              base, (copy.location, places.PICKED), files=True, mode="save")
        if got is not None:
            submit_to(app, None, got, True, lambda folder, name, away: self._new_place(
                win, copy, core.loc_join(folder, name or core.loc_name(copy.location))))
        elif copy.unsent and win.copy is copy:          # it was asked for after a save that failed
            self._say_unsent(copy)

    def _new_place(self, win, copy, location):
        app = self.app
        core, out = app.core, app.outside
        if win.copy is not copy or win.closed:
            return
        if places.folded(location) == places.folded(copy.location):
            win.save()
            return
        name = core.loc_name(location)

        def room():
            programs.plain(name)
            folder = out.room()
            out.note(folder, location, None)
            return folder

        def ready(folder):
            if win.copy is not copy or win.closed or copy.busy or win.document.saving:
                out.drop(folder)
                if not win.closed:
                    win.say_unwritten(copy.busy or win.document is not None and win.document.saving)
                return
            dirty = win.dirty
            at = core.loc_join(folder, name)
            win.workspace.save(path=core.loc_path(at),
                               callback=lambda ok: written(ok, folder, at, dirty))

        def written(ok, folder, at, dirty):
            if not ok:
                out.drop(folder)
                win.say_unwritten()
                return
            was = copy.location, copy.seen
            out.drop(copy.folder)
            copy.folder, copy.at, copy.new_rights = folder, at, False
            copy.location, copy.seen = location, Seen(location)

            def back():                 # what is found after a crash is from the old place
                out.note(folder, was[0], None if dirty else facts_of(
                    app.engine, core, at, out.ways_to(copy)))

            def ended(sent):
                if sent:
                    win.location = location
                    self.docs.history.add("edit", location)
                else:
                    copy.location, copy.seen = was
                    copy.unsent = dirty
                    app.work(back)
                app.invalidate()

            self.saved(win, ended)

        app.work(room, done=ready, failed=out.failed)
