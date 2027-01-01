"""What a location is, as far as its text and the list of drives tell: on a
server or not, on which drive, how it reads as a path of segments.

A location nobody typed or picked (a stored panel folder, an entry of the
folder history) is not looked up when it is on a server: on Windows a lookup
can send the login of the user there. ``server_of`` answers from the text and
the tables of the system alone; ``on_server`` also goes by the links on the way,
as far as they stay on this machine. ``way`` is the check before a folder is
listed: the engine goes from the root down and stops at a link that leads to
a server; it waits for the disk and belongs on a worker thread.
"""
import os
import re
import threading
import unicodedata

from console_ui.widgets_files import DIR, LINK, PARENT

from .. import text
from .shells import misread

__all__ = ["Block", "DIR", "GONE", "Here", "LINK", "NAMED", "PARENT", "PICKED", "REFUSED", "Way",
           "allow", "ask_drives", "can_be", "both", "chain", "folded", "folder_at", "follows", "has_shell", "held", "mode",
           "on_disk", "on_server", "outside", "own_name", "panel_of", "question", "reach",
           "root_of", "segments", "server_of", "site_of", "site_parts", "stands", "start_in", "stored", "there", "typed", "way"]

_WINDOWS = os.name == "nt"
#: Seconds ``on_server`` waits for the disks of this machine.
PATIENCE = 5.0
#: Seconds ``there`` waits, on the loop thread, for a folder.
GLANCE = 0.5
#: What ``_within`` waits for now: {question: (event, [answer])}.
_ASKED, _LOCK = {}, threading.Lock()

#: Codes of a folder that is not there any more.
GONE = ("not-found", "not-a-directory")

#: How far the user chose a location himself, for ``way``. ``PICKED``: from a
#: list that shows its text (history, hotlist, bookmarks, the location menu);
#: a server in the text was chosen with it, a link on the way was not.
#: ``NAMED``: typed by the user from its beginning (``typed``); a link that one
#: of its names stands for is not asked about, one that is met inside the text
#: of another link is. What ConNAV proposed and he left as it was is
#: ``PICKED``. Where the way cannot be looked at, nobody gets on.
PICKED, NAMED = "picked", "named"

#: The errors that say: there is a link on the way that is not gone by.
REFUSED = ("network-link", "unreadable-link")


def own_name(core, location):
    """The name of ``location`` in its parent folder: what the cursor goes
    to after a step up. "" at a root. The root of an archive has the name
    of the archive file."""
    name = core.loc_name(location)
    if not name:
        parts = core.loc_archive_parts(location)
        if parts:
            name = core.loc_name(parts[0])
    return name


def chain(core, location):
    """``location`` and every folder above it, the outermost first."""
    out = []
    while location is not None:
        out.append(location)
        location = core.loc_parent(location)
    out.reverse()
    return out


def segments(core, location):
    """``[(text, location), ...]``: the path as segments to click, each with
    the separator after it. The texts are safe to draw."""
    places = chain(core, location)
    out = []
    for i, at in enumerate(places):
        label = text.shown(own_name(core, at) if i else at)
        if i < len(places) - 1:
            if core.loc_archive_parts(at) and not core.loc_name(at):
                label += "!/"
            elif not label.endswith(("/", "\\")):
                local = core.loc_scheme(at) == "file"
                label += os.sep if local else "/"
        out.append((label, at))
    return out


def panel_of(core, location):
    """The number of the temp panel ``location`` is in, or None. A panel is a
    list of entries that are somewhere else: nothing is made in it."""
    if core.loc_scheme(location) != "tmp":
        return None
    return int(location.partition(":")[2].partition("/")[0])


def site_of(core, location):
    """The site ``location`` is on (``sftp:<site>/<path>``, also an archive
    there), or None. By the text alone: a site is a name of the user's list,
    and nothing is looked up for it."""
    location = outside(core, location)
    if not can(core, location, "site"):
        return None
    return location.partition(":")[2].partition("/")[0]


#: What the places of a scheme can do, for the features that ask. A scheme or
#: a word that is not here: they cannot.
#:   "site"     the path begins with the name of a site of the user's list
#:   "shell"    the server has a shell for the user, which ConNAV reaches
#:              through ``ssh``: a command can be given, a shell opened
#:   "rights"   a file has an owner, a group and a mode that a save keeps
#:   "folders"  a folder that is missing can be made on the way to a job
CAN = {"file": frozenset(("rights", "folders")),
       "sftp": frozenset(("site", "shell", "rights", "folders")),
       "scp": frozenset(("site", "shell", "rights", "folders")),
       # (FTP has no command for an owner or a group, and one for a mode only on
       # some servers)
       "ftp": frozenset(("site", "folders"))}


def can(core, location, what):
    """Has ``location`` a scheme whose places can do ``what`` (``CAN``)?"""
    return what in CAN.get(core.loc_scheme(location), ())


def has_shell(core, location):
    """Can a command run in the folder ``location`` of a site? A folder in an
    archive there is none a shell can stand in."""
    return can(core, location, "shell")


def site_parts(core, location):
    """``(site, path)`` of a folder of a site, the path as the server has it;
    None for any other place, also for one in an archive there."""
    if site_of(core, location) is None or outside(core, location) != location:
        return None
    site, slash, path = location.partition(":")[2].partition("/")
    return site, slash + path


#: The longest path a system takes, and more than the longest name one has.
LONGEST, LONG_NAME = 32767, 1024


def can_be(location):
    """Can there be an entry at ``location``, by the length of the text and
    of the names in it? A text out of a file can have any length, and every
    frame would work on it."""
    return len(location) <= LONGEST and (len(location) <= LONG_NAME or max(
        map(len, location.replace("\\", "/").split("/"))) <= LONG_NAME)


def folded(path):
    """``path`` (or a location text) in a form in which two spellings of one
    place are the same text: on Windows without case and with one kind of
    separator."""
    return path.replace("/", "\\").rstrip("\\").lower() if _WINDOWS else path.rstrip("/")


def root_of(core, location, roots):
    """The entry of ``roots`` (``engine.roots()``) ``location`` is on: the
    longest one its path begins with; None when there is none (a server, a
    location that is no path). A folder in an archive is where the archive
    file is."""
    parts = core.loc_archive_parts(location)
    while parts:
        location = parts[0]
        parts = core.loc_archive_parts(location)
    path = core.loc_path(location)
    if path is None:
        return None
    path, best, length = folded(path) + os.sep, None, -1
    for root in roots:
        at = core.loc_path(root[0])
        if at is None:
            continue
        at = folded(at) + os.sep
        if path.startswith(at) and len(at) > length:
            best, length = root, len(at)
    return best


def ask_drives(engine, core=None, locations=()):
    """Have the engine ask the drives for their labels and sizes: those of
    this machine, and the network drives ``locations`` are on, folders that
    are open in a panel. Nobody went to the others."""
    also = None
    if locations:
        roots = engine.roots(False)
        found = [root_of(core, at, roots) for at in locations]
        also = sorted({root[0] for root in found if root is not None and root[2] == "network"})
    engine.roots(True, also=also or None)


def server_of(engine, core, location):
    """The outermost folder of the server ``location`` is on, or None when
    it is on this machine. The engine judges it (``away_reason``), as it does
    for a link that leads there: by the text and the tables of the system, and
    it asks nobody. A place counts as one on a server when that cannot be
    told, or when the system connects it only when it is entered. So does
    every scheme but a local path, an archive on one and a temporary panel."""
    location = outside(core, location)
    scheme = core.loc_scheme(location)
    if scheme != "file":
        return None if scheme == "tmp" else core.loc_root(location)
    if engine.away_reason(location) is None:
        return None
    return next(at for at in chain(core, location) if engine.away_reason(at) is not None)


def on_server(engine, core, location, seconds=PATIENCE):
    """Is ``location`` on another machine, by its text (``server_of``) or
    because a link on the way leads there? The second asks the disks of this
    machine, and nobody else. Waits for them, so it belongs on a worker thread:
    ``server_of``, with the ``away`` of a pane that is open there, answers the
    same without a wait. True also for a way that could not be gone to its end
    (too many links, a folder that may not be entered): the system may go
    further and come to another machine. A disk that says nothing for
    ``seconds`` counts as another machine too: whoever asks leaves the place
    alone then."""
    location = outside(core, location)
    if core.loc_scheme(location) != "file":
        return server_of(engine, core, location) is not None
    return _within(("away", id(engine), location), seconds, "no answer",
                   lambda: engine.away_reason(location, links=True)) is not None


def _within(key, seconds, late, call):
    """What ``call()``, a question to the disk, answers or raises; ``late``
    after ``seconds``. All that ask the same (``key``) wait for one call."""
    with _LOCK:
        asked = _ASKED.get(key)
        if asked is None:               # else another thread waits for the same answer
            asked = _ASKED[key] = threading.Event(), []
            threading.Thread(target=_ask_disk, args=(call, key, asked),
                             name="connav-way", daemon=True).start()
    done, found = asked
    if not done.wait(seconds):
        return late
    if isinstance(found[0], Exception):
        raise found[0]
    return found[0]


def _ask_disk(call, key, asked):
    done, found = asked
    try:
        found.append(call())
    except Exception as e:  # noqa: BLE001  (whoever waits gets it)
        found.append(e)
    finally:
        with _LOCK:
            del _ASKED[key]
        done.set()


def outside(core, location):
    """The file a location in an archive is in (the outermost one)."""
    parts = core.loc_archive_parts(location)
    while parts:
        location = parts[0]
        parts = core.loc_archive_parts(location)
    return location


def typed(core, base, said, resolve=None):
    """The trust of a text the user typed that counts from ``base``. ``NAMED``
    when the text names the whole way, else ``(NAMED, base)``: only what is
    not on the way to ``base`` was typed. That way was chosen earlier and may
    be another one now, so a new link on it is asked about. ``resolve``: what
    makes a location of ``(base, said)``, by default ``core.loc_resolve``."""
    resolve = resolve or core.loc_resolve
    try:
        root = core.loc_root(outside(core, base))
        same = resolve(root, said) == resolve(base, said)
    except (core.EngineError, UnicodeError, ValueError):
        return PICKED
    return NAMED if same else (NAMED, base)


class Block(tuple):
    """``(location, code, said)``: see ``Way.block``. ``reason``: why the
    place a link leads to counts as away, one of ``engine.AWAY_REASONS``. It
    is no part of what the user says yes to: that is one link with one text."""

    def __new__(cls, at, code, said=None, reason=None):
        block = tuple.__new__(cls, (at, code, said))
        block.reason = reason
        return block


class Way:
    """What ``way`` found.

    ``block``    where it stopped, a ``Block``, or None. The
                 code "server" (the location is on a server) or
                 "network-link" (a link that leads out of the place it is
                 in: to a server, to a device, or from a server elsewhere),
                 and for a link the text it holds. The location of a link is
                 the one the engine met: behind a link that stays on the
                 machine it is another one than the path says.
    ``passed``   the places of that kind it went by because the location was
                 ``PICKED`` or ``NAMED``
    ``missing``  the first folder on the way that is not there, or None
    ``error``    the code of another error on the way, or None. It was not
                 seen where the way leads, so nothing is opened, whoever
                 named the place. "away-junction": a junction on another
                 machine, which nobody can say yes to (it names a disk of
                 that machine). "subsystem-link": a link of the Linux
                 subsystem, which Windows cannot follow. ``REFUSED``: one
                 that nobody can say yes to, because its text cannot be read
                 ("unreadable-link") or became another one during the look
                 ("network-link")
    ``at``       the place ``error`` is about, as far as it is known
    ``away``     the links on the way that lead away and that the user said
                 yes to, as the engine takes them: ``((location, text), ...)``,
                 () for nearly every location. The engine is asked about the
                 location, and what is below it, with these and no others.
                 It refuses any other link that leads away, and one of these
                 whose text is another one by then ("network-link").
    """

    __slots__ = ("at", "away", "block", "error", "missing", "passed")

    def __init__(self, block=None, missing=None, passed=(), error=None, away=(), at=None):
        self.block, self.missing, self.passed = block, missing, tuple(passed)
        self.error, self.at = error, at
        self.away = tuple(away)


class Here(str):
    """The path of a folder that ``start_in`` has looked at. The system gets a
    folder to start something in only in this form, and right after the look:
    a path is what it says only as long as nobody makes a link on the way."""
    __slots__ = ()


def start_in(engine, core, location, away=None):
    """On a worker, right before the use: ``(path, None)`` with the ``Here`` of
    a folder a shell or a program can start in, or ``(None, why)``, the code of
    an error. The way there is walked with its links, and it has to stay on
    this machine; or, with ``away``, to pass no link that leads away but
    those. A disk that says nothing for ``PATIENCE``, or a walk that did not
    come to its end, counts as one that leads away. So there is no ``Here`` for
    a path that Windows takes for another one ("invalid-name")."""
    try:
        if core.loc_scheme(location) != "file":
            return None, "unsupported"
        if misread(core.loc_path(location)):
            return None, "invalid-name"
        if away is None and on_server(engine, core, location, PATIENCE):
            return None, "network-link"
        why = reach(engine, core, location, away or ())
        return (Here(core.loc_path(location)), None) if why is None else (None, why)
    except (core.EngineError, UnicodeError, ValueError) as e:
        return None, getattr(e, "code", "invalid-name")


def reach(engine, core, location, away):
    """On a worker: None when the folder ``location`` is there and the way to
    it passes no link that leads away but those of ``away``; else the code of
    an error, "timed-out" when the disk says nothing for ``PATIENCE``. Whoever
    asks goes on after None only, or after one of ``GONE`` when what comes next
    fails by itself in a folder that is not there; any other code, also one
    that is not known here, is a No."""
    return folder_at(engine, core, location, away)[0]


def folder_at(engine, core, location, away, seconds=None):
    """``(None, which)``, or ``(code, None)`` with the code of ``reach``.
    ``which``: the disk and the number of the folder that is there now, None
    where the disk has no numbers. ``seconds``: instead of ``PATIENCE``."""
    try:
        row = _within(("stat", id(engine), location, tuple(away)),
                      PATIENCE if seconds is None else seconds, None,
                      lambda: engine.stat(location, follow=True, away=away))
    except core.EngineError as e:
        return e.code, None
    if row is None:
        return "timed-out", None
    if not (row[4] or 0) & DIR:
        return "not-a-directory", None
    return None, None if None in row[12:14] else tuple(row[12:14])


def on_disk(engine, core, location):
    """Is ``location`` a path on this machine, as far as its text and the tables
    of the system tell: not in an archive, on a site or in a temp panel, and
    not on a server? Asks no disk."""
    return core.loc_scheme(location) == "file" and not core.loc_archive_parts(location) \
        and server_of(engine, core, location) is None


def there(engine, core, locations):
    """``(path, None)`` of the first of ``locations`` that the library's file
    dialog may start in, else ``(None, code)`` with the code of the last one.
    The dialog reads the disk without the engine, so it starts only in a folder
    ``on_disk`` that is there and has no link on the way that leads away. Waits
    ``GLANCE`` seconds at most for each: a disk that sleeps is passed over."""
    code = "not-found"
    for at in locations:
        try:
            if not on_disk(engine, core, at):
                code = "network-link"
                continue
            path = core.loc_path(at)
            code = "invalid-name" if misread(path) else folder_at(
                engine, core, at, (), GLANCE)[0]
        except (core.EngineError, UnicodeError, ValueError) as e:
            code = getattr(e, "code", "invalid-name")
            continue
        if code is None:
            return path, None
    return None, code


def follows(engine, core, allowed):
    """``links`` of the library's file dialog: ``fn(path of a link) -> bool``,
    may the system follow it? As in a panel, ``way`` says so: yes when the way
    stays on this machine, or by a link in ``allowed``, those the user said yes
    to. Nobody is asked about another one. The dialog calls it on the threads
    that read its folders."""
    allowed = frozenset(allowed)

    def follow(path):
        if misread(path):
            return False                # the engine would look at another place
        found = way(engine, core, core.loc_local(path), allowed)
        return found.block is None and found.error is None

    return follow


def stands(engine, core, location, away, which, said, seat=None):
    """On a worker, after a shell was sent to ``location``: None when it is in
    the folder that ``folder_at`` found there right before (``which``), as far as
    that can be told; else a code of ``reach``, or "elsewhere".

    ``said``: the folder in the prompt of the shell, a text. A shell writes
    the way it went and not where that led, so the way is looked at once more:
    when it leads to the same folder before and after the ``cd``, it did so
    meanwhile, too. A shell can also write the path without the links in it;
    then that one has to be the same folder. A drive nobody looked at is not
    asked.

    Two looks do not see a folder that was another one only between them.
    ``seat`` (``shells.seat``) does: it is the system's own link to the folder
    the shell is in. Without one (Windows, macOS) that gap stays.

    "unverified": the text is right, but ``which`` is None, so nobody knows
    whether the folder is the same one."""
    code, now = folder_at(engine, core, location, away)
    if code is not None:
        return code
    if now != which or not said:
        return "elsewhere"
    path = core.loc_path(location)
    if _WINDOWS:
        if said[:3].lower() != path[:3].lower():
            return "elsewhere"
        same = folded(core.loc_local(said)) == folded(location)
    else:                               # the mark has "?" for a control character
        same = re.match("".join(
            "(?:%s|\\?)" % re.escape(c) if unicodedata.category(c) in ("Cc", "Zl", "Zp")
            else re.escape(c) for c in path) + r"\Z", said) is not None
    if not same:
        code, there = folder_at(engine, core, core.loc_local(said), ())
        if code is not None or there is None or there != which:
            return "elsewhere"
    if which is None:
        return "unverified"
    return None if seat is None or _seated(engine, core, core.loc_local(seat), location, away) == which \
        else "elsewhere"


def _seated(engine, core, seat, location, away):
    """``which`` of the folder behind ``seat``, None when it cannot be asked. The
    shell was sent to ``location``; when the user chose one on a server, the
    link of the system leads there as well."""
    code, there = folder_at(engine, core, seat, ())
    if code == "network-link" and (away or on_server(engine, core, location, PATIENCE)):
        try:
            said = engine.link_text(seat, away=())
        except core.EngineError:
            return None
        code, there = folder_at(engine, core, seat, ((seat, said),))
    return there


def stored(engine, core, said, follow):
    """On a worker: ``(path, location, flags)`` of a place out of a state file
    that a program or a plain open gets by its path, or None: nobody asks for
    it now, so it is left out unless it is on this machine, is there, and no
    link on the way leads elsewhere. ``follow``: the flags are those of what
    a link at the end leads to.

    Nor is it taken when Windows has another file, or a device, for the path:
    the engine means the name as it is written, so what was looked at would
    not be what is opened."""
    try:
        at = core.loc_parse(said) if isinstance(said, str) else None
        if at is None or core.loc_scheme(at) != "file" or \
                on_server(engine, core, at):
            return None
        path = core.loc_path(at)
        if misread(path) or _WINDOWS and path.startswith("\\"):
            return None
        found = way(engine, core, at)
        if found.block is None and found.missing is None and found.error is None:
            return path, at, engine.stat(at, follow=follow)[4] or 0
    except (core.EngineError, UnicodeError, ValueError):
        pass
    return None


def way(engine, core, location, allowed=(), trust=None):
    """The check before ``location`` is listed: does the way there lead to a
    server the user did not choose? Returns a ``Way``.

    The engine answers it: it goes from the root down and stops, without
    asking anybody, at a link that leads away, and says which link that is
    and what it holds. A yes is for one link with one text, so the next one
    is asked about again, and so is this one when it holds another text.

    ``allowed``: blocks the user said yes to; they are gone by. ``trust``:
    ``PICKED``, ``NAMED``, what ``typed`` gave, or None. Waits for the disk.
    The one place of ConNAV that knows this rule."""
    passed, above = [], ()
    if isinstance(trust, tuple):
        trust, base = trust
        above = {folded(at) for at in chain(core, outside(core, base))}

    def stops(block, trusted):
        if block in allowed:
            return False
        if trusted:
            passed.append(block)
        return not trusted

    location = outside(core, location)
    server = server_of(engine, core, location)
    if server is not None:
        block = Block(server, "server")
        if stops(block, trust is not None):
            return Way(block)
    if core.loc_scheme(location) != "file":
        return Way(passed=passed)
    try:
        engine.stat(location, follow=True)
        return Way(passed=passed)
    except core.EngineError as e:
        if e.code != "network-link" and e.code not in GONE:
            code, at = _why(engine, core, location, e)
            return Way(passed=passed, error=code, at=at)
    away = {}                           # the links that were passed, and their texts

    def look(at):
        """None when the engine comes to ``at``, else the ``Way`` it is."""
        while True:
            pairs = tuple(away.items())
            try:
                engine.stat(at, follow=True, away=pairs)
                return None
            except core.EngineError as e:
                if e.code in GONE:
                    return Way(missing=at, passed=passed, away=pairs)
                if e.code != "network-link":
                    code, where = _why(engine, core, at, e, pairs)
                    return Way(passed=passed, error=code, at=where)
                if e.link is None or e.path in away:
                    return Way(passed=passed, at=e.path,
                               error="unreadable-link" if e.link is None else e.code)
                block = Block(e.path, e.code, e.link, e.reason)
                if stops(block, trust == NAMED and folded(at) not in above
                         and _stands_for(engine, core, at, e.path, pairs)):
                    return Way(block, passed=passed)
                away[e.path] = e.link

    # one name at a time from the root down: nothing is asked about a link
    # behind a folder that cannot be looked at
    for at in chain(core, location)[1:]:
        found = look(at)
        if found is not None:
            return found
    return Way(passed=passed, away=away.items())


def _stands_for(engine, core, at, link, away):
    """Is ``link``, where the engine met a link that leads away, the entry the
    last name of ``at`` stands for? Else it was met inside the text of another
    link. An entry is a folder and a name in it, so the folders are compared,
    with what the system says they are: behind a link the engine has another
    text for the same folder. False when that cannot be told. Waits for the
    disk, and goes only where the engine was already."""
    if folded(link) == folded(at):
        return True

    try:
        # behind a link to a device the engine names places that are no locations
        ups = core.loc_parent(at), core.loc_parent(link)
        if folded(core.loc_name(link)) != folded(core.loc_name(at)):
            return False                # so neither is a root
        first, second = (engine.stat(up, follow=True, away=away)[12:14] for up in ups)
    except core.EngineError:
        return False
    return None not in first and first == second


def both(first, second):
    """The links on two ways, for a job that goes both (``Way.away``). When
    one link has two texts it was changed between the two looks: only the
    first counts, and the engine refuses the other way."""
    out = {folded(at): (at, said) for at, said in first}
    for at, said in second:
        out.setdefault(folded(at), (at, said))
    return tuple(out.values())


def _why(engine, core, location, error, away=()):
    """``(error, at)`` of a ``Way`` for the engine's ``error`` at ``location``.
    A link the system cannot follow is an entry like any other, and what is
    below it is none; the engine has no name for the link."""
    code = error.code
    if code != "unsupported":
        return code, location
    if error.reason == "junction":
        return "away-junction", error.path
    link = None
    for at in chain(core, location):
        try:
            row = engine.stat(at, follow=False, away=away)
        except core.EngineError:
            break
        link = at if (row[4] or 0) & LINK else None
    return (code, location) if link is None else ("subsystem-link", link)


def mode(engine, core, location, allowed, trust=None):
    """``away`` for what the engine is asked about ``location`` right after
    this, when the user is not asked anything: the error "network-link" where
    he would be, and any other error on the way (``REFUSED`` and others).
    Waits for the disk."""
    found = way(engine, core, location, allowed, trust)
    if found.block is not None:
        at, code, said = found.block
        raise core.EngineError("network-link", 0, at, None, code, said, found.block.reason)
    if found.error is not None:
        raise core.EngineError(found.error, 0, found.at, None, found.error)
    return found.away


def held(engine, core, link, away=()):
    """The text a link holds, not made safe to draw, or None when it cannot
    be read. ``away``: that of the ``Way`` to it. Asks nobody where it leads.
    Waits for the disk."""
    try:
        return engine.link_text(link, away=away)
    except (core.EngineError, UnicodeError):
        return None


def allow(allowed, blocks):
    """Put ``blocks``, which the user said yes to, into the set
    ``allowed``."""
    allowed.update(blocks)


def question(block):
    """``(said, rows)`` for ``app.ask_yes``: may ConNAV go by ``block``? It
    says where the link leads; the text of the link is shown whole."""
    at, code, said = block
    if code == "server":
        return text.t("pane.ask.server", path=text.shown(at)), ()
    where = text.t("pane.ask.link." + (getattr(block, "reason", None) or "unknown"))
    return text.t("pane.ask.link", path=text.shown(at), where=where), (("", said),)
