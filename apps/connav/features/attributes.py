"""Ctrl+A: owner, group, rights, flags and times of the marked entries.

What is true of the entries now is read on a worker thread (``read``) and shown
in a dialog (``ui.attrs_box``); what the user wants instead goes as one job
"attrs". Of a link the link itself is meant until the user says otherwise; then
the way to where it leads is asked about first, as for a panel.

The names of users and groups are those the engine reads from ``/etc/passwd`` and
``/etc/group``. A number they do not have stays a number: who else knows it can
be a server on the network, and an entry has whatever number its maker gave it.
The system is asked only with the box "Ask the directory", off at first: for the
owner and the group that are shown, and for a name the user types. It is asked
on a thread that can be left behind, and nobody waits for longer than
``PATIENCE``. The lists hold what the files have, and anything can be typed. On
Windows the owner is shown by its identifier; a name only a server knows is
asked for only when the user wants that.

On an SFTP site owner and group are the numbers of the server: no list, no
directory service. A number can be typed. The name the server has for it is
shown beside it, and what the account that is logged in may do with the
entries, by their mode bits (``Engine.people``). Where an entry is, is asked
of the place it stands for, so a row of a temp panel that is on a site counts
as one of the site. Entries of a site together with others, or of two sites,
get no owner and no group here: a number is another account in each place.
"""
import threading
import time

from .. import text
from ..core import attrs, places
from ..ui import rights
from ..ui.attrs_box import AttrsBox, BitsBox, Facts
from ..ui.fit import cut_middle
from ..ui.jobs_view import count_of
from ..ui.pick import pick
from . import fileops

__all__ = ["ask", "open_dialog", "read", "register"]

#: Entries that are looked at for the dialog, and the seconds for that. What
#: the others are like is not known then, and the boxes say so.
MOST, SECONDS = 2000, 3.0
#: Seconds the directory has for an answer.
PATIENCE = 10.0
#: The largest number of a user or a group.
_LAST = 0xfffffffe
_RIGHTS = [1 << n for n in range(12)]
_KIND = {"owner": "user", "group": "group"}
#: The attributes of Windows that the job "attrs" can change (``SETTABLE`` in
#: the engine): read-only, hidden, system, archive, temporary, offline, not in
#: the index of the contents.
_CHANGED = (0x1, 0x2, 0x4, 0x20, 0x100, 0x1000, 0x2000)
#: Those that say what an entry is; the first four are always in the list:
#: {bit: why it is locked}.
_SAID = {0x800: "packed", 0x4000: "packed", 0x200: "writer", 0x400: "what",
         0x10: "what", 0x40: "what", 0x8000: "volume", 0x10000: "what", 0x20000: "volume",
         0x40000: "cloud", 0x80000: "cloud", 0x100000: "cloud", 0x400000: "cloud"}


def register(app):
    app.add_command("file.attributes", ask, keys=("CTRL_A",), menu="files/42")


def ask(app, pane):
    """The command."""
    if fileops.refused(app, pane.location):
        return
    names = fileops.taken(app, pane)
    sources = None if names is None else fileops.joined(app, pane.location, names)
    if sources is not None:
        open_dialog(app, pane, names, sources)


def open_dialog(app, pane, names, sources):
    """The dialog for ``sources``, which are ``names`` in ``pane``."""
    _Dialog(app, pane, names, sources).look()


# ---------------------------------------------------------------------------
# what is true now
# ---------------------------------------------------------------------------

def read(engine, core, sources, away, follow, real=None):
    """``Facts`` of ``sources``. Waits. An error of a single entry is raised;
    of several, one that cannot be looked at makes the facts unknown. ``real``:
    the place each source stands for (a row of a temp panel), when that is
    not the source itself."""
    asked, rows, cut = attrs.Attributes(engine), [], len(sources) > MOST
    end = time.monotonic() + SECONDS
    for at in sources[:MOST]:
        try:
            rows.append((at, engine.stat(at, follow=follow, away=away)))
        except core.EngineError:
            if len(sources) == 1:
                raise
            cut = True
        if time.monotonic() > end:
            cut = True
            break
    whole = len(rows) == len(sources)   # else nobody knows how many folders there are

    def each(call):
        """What ``call`` says of every entry, None for an error; it ends with
        the time for the look."""
        nonlocal cut
        out = []
        for at, _row in rows:
            if out and time.monotonic() > end:
                cut = True
                break
            out.append(_quiet(core, call, at, follow=follow, away=away))
        return out

    def same(values):
        """The one value all of them have, else None."""
        values = list(values)
        return values[0] if values and not cut and all(v == values[0] for v in values) else None

    def boxes(numbers, bits):
        return {bit: same(bool(number & bit) for number in numbers) for bit in bits}

    flags = [row[4] or 0 for _at, row in rows]
    facts = Facts(count=len(sources), whole=whole,
                  folders=sum(bool(f & places.DIR and not f & places.LINK) for f in flags),
                  links=sum(bool(f & places.LINK) for f in flags),
                  linked=[at for (at, _row), f in zip(rows, flags) if f & places.LINK])
    windows = [row[11] for _at, row in rows if row[11] is not None]
    # Where the entries are, by the places they stand for (``real``): a row of
    # a temp panel is in its folder, which can be one of a site.
    sites = {places.site_of(core, at) for at in (sources if real is None else real)}
    if sites - {None}:
        # A server (SFTP) has a mode and numbers for owner and group, whatever
        # this machine is. The numbers are those of the server: the accounts of
        # this machine say nothing about them, so no list is offered and nobody
        # here is asked. The names are what the server says. It decides what
        # this user may do.
        facts.site = True
        plain = [(row, f) for (_at, row), f in zip(rows, flags) if not f & places.LINK]
        modes = [row[3] for row, _f in plain if row[3] is not None]
        if modes and (len(sites) == 1 or len(modes) == len(plain)):
            facts.rights = boxes(modes, _RIGHTS)
        facts.accounts = {"user": ([], True), "group": ([], True)}
        if len(sites) == 1:
            facts.owner, facts.group = (same(row[i] for _at, row in rows) for i in (8, 9))
            facts.give = facts.regroup = True
            _of_the_server(facts, engine, core, rows, same)
        else:
            # Entries of two servers, or of a server and of this machine: a
            # number means another account in each place. Owner and group are
            # not shown and not changed, and no name is looked up for any row.
            facts.mixed = True
        windows = []
    elif windows:
        said = [bit for i, bit in enumerate(_SAID)
                if i < 4 or any(number & bit for number in windows)]
        facts.attributes = boxes(windows, list(_CHANGED) + said)
        facts.locked = {bit: _SAID[bit] for bit in said}
        _owner_of_windows(facts, core, each(asked.owner), same)
    else:
        # a link has no rights of its own
        modes = [row[3] for (_at, row), f in zip(rows, flags)
                 if row[3] is not None and not f & places.LINK]
        if modes:
            facts.rights = boxes(modes, _RIGHTS)
        _accounts(facts, rows, same)
        _flags(facts, each(asked.flags), same)
    facts.letter = "-" if not whole else "l" if facts.links == len(rows) else \
        "d" if facts.folders == len(rows) else "-"
    keys = [("accessed", 7), ("modified", 5)] + [("made", 6)] * bool(windows) + [("changed", 14)]
    facts.times = {key: same(None if row[i] is None else row[i] // 1000000 for _at, row in rows)
                   for key, i in keys}
    if len(sources) == 1:
        kind, detail = asked.info(sources[0], follow=follow, away=away)
        facts.info = text.t("attr.kind." + kind) + (": " + text.shown(detail) if detail else "")
    else:
        facts.info = text.t("attr.several" if whole else "attr.several.part", count=len(sources),
                            folders=facts.folders, links=facts.links) + (
                                " " + text.t("attr.not_all") if cut else "")
    return facts


def _of_the_server(facts, engine, core, rows, same):
    """The names of the owner and the group, and the rights of the account."""
    found = [_quiet(core, engine.people, at, row[8], row[9], row[3]) or (None, None, None)
             for at, row in rows]
    for kind, number, i in (("user", facts.owner, 0), ("group", facts.group, 1)):
        if number is not None and found[0][i] is not None:
            facts.called[kind, number] = found[0][i]
    may = same(one[2] for one in found)
    if may is not None:
        facts.yours = rights.said(may, facts.folders == len(rows))


def _quiet(core, call, *args, **kw):
    try:
        return call(*args, **kw)
    except core.EngineError:
        return None


def _accounts(facts, rows, same):
    own = attrs.own_accounts()
    facts.accounts = {}
    for kind in _KIND.values():         # the files of this machine; nobody else is asked
        found = attrs.accounts(kind)
        facts.accounts[kind] = found.rows, found.complete and not found.elsewhere
    facts.owner, facts.group = (same(row[i] for _at, row in rows) for i in (8, 9))
    facts.give = own.may_give
    facts.regroup = own.may_give or all(row[8] == own.uid for _at, row in rows)
    facts.names = {(kind, number): name for kind, found in facts.accounts.items()
                   for number, name in found[0]}
    if not own.may_give:                # who is not root gives only to the groups he is in
        facts.accounts["group"] = sorted(
            ((number, facts.names.get(("group", number), str(number))) for number in own.groups),
            key=lambda row: row[1]), True


def _owner_of_windows(facts, core, owners, same):
    """The identifier, with its name when this machine knows it."""
    facts.owner = same(owners)
    name = facts.owner and _quiet(core, attrs.account_name, "user", facts.owner)
    if name:
        facts.names["user", facts.owner] = name


def _flags(facts, found, same):
    """``found``: ``attrs.Flags`` or None of every entry. An entry without
    flags has no say; the job leaves it alone."""
    found = [one for one in found if one is not None]
    known = 0
    for one in found:
        known |= one.known
    if not known:
        return
    facts.flags, facts.sure = {}, all(one.sure for one in found)
    for bit in (1 << n for n in range(32)):
        if known & bit:
            have = [one for one in found if one.known & bit]
            facts.flags[bit] = same(bool(one.flags & bit) for one in have)
            if not all(one.changeable & bit for one in have):
                facts.locked[bit] = "system"
            elif not all(one.mine & bit for one in have):
                facts.locked[bit] = "right"


# ---------------------------------------------------------------------------
# the dialog and its lists
# ---------------------------------------------------------------------------

class _Dialog:
    """One command, from the first look to the job. ``away``: the pairs of the
    links on the way to the entries, and with ``box.follow`` of those the links
    lead to."""

    def __init__(self, app, pane, names, sources):
        self.app, self.pane, self.here = app, pane, pane.location
        self.names, self.sources = names, sources
        #: Where each of them is: a row of a temp panel stands for an entry
        #: of another folder, and that one says whose accounts count.
        self.real = [app.temp.real(at) for at in sources]
        self.own = self.away = pane.away
        self.box = None
        self.asked = None               # the ``threading.Event`` that ends the wait for names

    # ---- reading ---------------------------------------------------------------------
    def look(self):
        app, follow = self.app, self.box is not None and self.box.follow

        def failed(e):
            app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None),
                          getattr(e, "reason", None))
            if self.box is not None:
                self.back()
            elif self.pane.location == self.here:
                self.pane.refused(getattr(e, "code", None))

        def done(facts):
            if self.box is None:
                self.box = AttrsBox(app, count_of(self.names), facts)
            else:
                self.box.load(facts)
            app.when_free(self.show)

        app.work(read, app.engine, app.core, self.sources, self.away, follow, self.real,
                 done=done, failed=failed)

    def follow(self):
        """The box for the links was changed: the ways to where they lead are
        looked at one after the other, then the facts are read again."""
        self.away = self.own
        if not self.box.follow:
            self.look()
            return
        linked = set(self.box.facts.linked)
        left = [at for at, name in zip(self.sources, self.names)
                if at in linked or fileops.flags_of(self.pane, name) & places.LINK]

        def following(found=None):
            if found is not None:
                self.away = places.both(self.away, found.away)
            if left:
                at, temp = left.pop(0), self.app.temp
                fileops.way_to(self.app, temp.real(at), temp.trust(at, places.PICKED),
                               text.t("attr.title"), following, self.back)
            else:
                self.look()

        following()

    def back(self):
        """Where a link leads cannot be read, or the user said No to the way:
        the box is about the link again, with the facts it had."""
        self.box.follow, self.away = False, self.own
        self.app.when_free(self.show)

    # ---- the loop ---------------------------------------------------------------------
    def show(self):
        box = self.box
        while True:
            got = box.run()
            if got is None:
                self.leave()
                return
            if got == "link":
                self.leave()
                self.follow()
                return
            if got == "name":
                self.name()
                return
            if got in ("flags", "attributes"):
                kind = "flag" if got == "flags" else "attr"
                wanted = BitsBox(box, kind, [row[:2] for row in attrs.inode_table()]
                                 if kind == "flag" else
                                 [(bit, "") for bit in _CHANGED + tuple(_SAID)]).run()
                if wanted is not None:
                    box.turn_bits(kind, wanted)
            elif got == "directory":
                self.directory()
            elif got in _KIND:
                self.choose(got)
            elif self.start():
                self.leave()
                return

    def start(self):
        """The job, after a question when it is about more than one entry; False
        for a No."""
        app, box = self.app, self.box
        options, facts = box.options(), box.facts
        if facts.count > 1 or facts.folders:
            said = text.t("attr.ask" if not box.deep else "attr.ask.deep" if facts.whole else
                          "attr.ask.deep.part", what=count_of(self.names), folders=facts.folders)
            if not app.ask_yes(text.t("attr.title"), said,
                               [("", line) for line in box.changes(options)], whole=True):
                return False
        app.board.submit("attrs", self.sources, away=self.away, what=count_of(self.names),
                         folders=(self.here,), **options)
        return True

    # ---- users and groups -------------------------------------------------------------
    def choose(self, who):
        """The list for ``who``: what the files of this machine have."""
        app, box, kind = self.app, self.box, _KIND[who]
        known, whole = box.facts.accounts[kind]
        first, box.first = box.first, ""
        if box.facts.site:
            # A list without rows: the accounts of this machine are not those
            # of the server. A number is typed.
            got = pick(app, text.t("attr.choose." + who), [], 0, hint=text.t("attr.site.number"),
                       search=True, said=first, typed=True, under=box.draw)
            said = got[1].strip() if got is not None and got[0] == "TYPED" else ""
            if said.isascii() and said.isdigit() and int(said) <= _LAST:
                self._call(who, int(said))
                box.choose(who, int(said))
            elif said:
                app.say(text.t("attr.site.number"), "warning", 6)
            return
        got = pick(app, text.t("attr.choose." + who), [
            ("%-10d " % number, name) if box.numbers else ("", "%s  (%d)" % (name, number))
            for number, name in known], next(
            (i for i, (number, _n) in enumerate(known) if number == getattr(box, who)), 0),
            hint=text.t("attr.list.hint" if whole else "attr.list.part"), search=True,
            cut=cut_middle,
            said=first, typed=True, under=box.draw)
        if got is None or got[1] is None:
            return
        if got[0] != "TYPED":
            box.choose(who, known[got[1]][0])
        else:
            self._typed(who, got[1].strip())

    def _call(self, who, number):
        """What the server calls the number that was typed, as far as it is
        known: this is the loop thread, and nobody waits for a server."""
        app = self.app
        user = who == "owner"
        found = _quiet(app.core, app.engine.people, self.sources[0], number if user else None,
                       None if user else number, None, wait=False)
        name = None if found is None else found[0 if user else 1]
        if name is not None:
            self.box.facts.called[_KIND[who], number] = name

    def _typed(self, who, said):
        """A name or a number that was typed. The files answer; the system is
        asked only with the box for it."""
        app, box, kind = self.app, self.box, _KIND[who]
        if said.isascii() and said.isdigit():
            if int(said) > _LAST:
                app.say(text.t("attr.no_account." + kind, name=said), "warning", 6)
                return
            box.choose(who, int(said))
            if box.directory:
                self.name_them()
            return
        number = next((n for (k, n), name in box.facts.names.items()
                       if k == kind and name == said), None)
        if number is not None:
            box.choose(who, number)
            return
        if not box.directory:
            self._in_files(who, said, box.facts.accounts[kind][1])
            return

        def done(found):
            number = found[0]
            if number is None or number > _LAST:
                app.say(text.t("attr.no_account." + kind, name=text.shown(said)), "warning", 6)
                return
            box.learned[kind, number] = said
            box.choose(who, number)
        self._ask([(attrs.account_id, kind, said)], "account", done)

    def _in_files(self, who, said, whole):
        """A name that is not in the list. When that is not all (``whole``), the
        engine looks in the files of this machine; it asks nobody else. "No"
        is said only when they were read to their end."""
        app, box, kind = self.app, self.box, _KIND[who]

        def answer(text_id):
            app.say(text.t("attr.%s.%s" % (text_id, kind), name=text.shown(said)), "warning", 8)

        if whole:
            answer("not_here")
            return

        def done(number):
            if number is None or number > _LAST:
                answer("not_here")
            else:
                box.learned[kind, number] = said
                box.choose(who, number)
                app.invalidate()

        def failed(e):
            code = getattr(e, "code", None)
            if code in ("needs-network", "not-all-read", "timed-out"):
                answer("not_here" if code == "needs-network" else "not_read")
            else:
                app.say_error(code or "internal")

        app.work(attrs.account_id, kind, said, done=done, failed=failed)

    def directory(self):
        """The box "Ask the directory" was changed: ask, or wait no longer."""
        self.leave()
        if self.box.directory:
            self.name_them()

    def name_them(self):
        """Ask the system for the names of the owner and the group that are
        shown, when the files do not have them: two questions at the most."""
        box = self.box
        want = [(kind, getattr(box, who)) for who, kind in _KIND.items()
                if getattr(box, who) is not None and box.named(kind, getattr(box, who)) is None]
        if not want:
            return

        def done(found):
            for key, name in zip(want, found):
                if name is not None:
                    box.learned[key] = name
            if None in found:
                self.app.say(text.t("attr.no_name"), "warning", 6)
        self._ask([(attrs.account_name, kind, number) for kind, number in want], "names", done)

    def _ask(self, calls, what, then):
        """``then([answer, ...])`` for ``calls``, ``(function, arguments...)``.
        The dialog goes on meanwhile. After ``PATIENCE`` seconds, or when the
        user has enough, nobody waits any more; the thread ends when the
        system answers."""
        app, box = self.app, self.box
        self.leave()
        over = self.asked = threading.Event()
        box.waits = what

        def ask(out):
            try:
                out.append([call(*args, ask=True, timeout=PATIENCE) for call, *args in calls])
            except Exception as e:  # noqa: BLE001  (whoever waits gets it)
                out.append(e)
            over.set()

        def wait():
            out = []
            threading.Thread(target=ask, args=(out,), name="connav-directory", daemon=True).start()
            over.wait(PATIENCE)
            if not out:
                raise TimeoutError
            if isinstance(out[0], Exception):
                raise out[0]
            return out[0]

        def ended(show, *args):
            if self.asked is over:      # else nobody wants to know any more
                self.asked = box.waits = None
                show(*args)
                app.invalidate()

        def failed(e):
            box.directory = False
            app.say_error("timed-out" if isinstance(e, TimeoutError) else
                          getattr(e, "code", "internal"))

        app.work(wait, done=lambda found: ended(then, found), failed=lambda e: ended(failed, e))

    def leave(self):
        """Wait for no name any more."""
        over, self.asked = self.asked, None
        self.box.waits = None
        if over is not None:
            over.set()

    def name(self, ask=False):
        """Windows: the name of the owner, for the user's key."""
        app, facts = self.app, self.box.facts

        def done(name):
            if name is None:
                app.say(text.t("attr.no_name"), "warning", 6)
            else:
                self.box.learned["user", facts.owner] = name
            app.when_free(self.show)

        def failed(e):
            if getattr(e, "code", None) == "needs-network" and not ask:
                app.when_free(again)
                return
            app.say_error(getattr(e, "code", "internal"))
            app.when_free(self.show)

        def again():
            if app.ask_yes(text.t("attr.title"), text.t("attr.ask.name", id=facts.owner)):
                self.name(True)
            else:
                self.show()

        app.work(attrs.account_name, "user", facts.owner, ask=ask, done=done, failed=failed)
