"""The entries of the session manager: the state file, what an entry may hold,
and the names (``features.sessions`` has the screens).

State file ``sessions``::

    {"version": 2, "sessions": [{
        "id": "16 hex digits", "site": "box", "name": "work/box", "kind": "sftp",
        "host": "...", "user": null, "port": null, "identity": null,
        "start": null, "local": null, "timeout": null, "keep_alive": 0,
        "compression": false, "agent": true, "names": false, "tls": "explicit",
        "passive": true}]}

``id``: chosen at random when the entry is made and never changed. Only the
list uses it, to find an entry again whose name was changed.

``name``: any text without a control character; ``/`` makes folders. A folder is
nothing but the front of the names in it, so there is none without a session.

``site``: what stands for the session in a location, ``sftp:<site>/<path>``, made
out of the last part of the name (``site_name``): the engine takes letters,
digits and a few signs there. An entry that is not renamed keeps it, so the
hotlist, the histories and the layouts find their places again.

``kind``: "sftp", "scp" (over a shell of the server) or "ftp" (the engine itself,
no ssh). ``identity`` is of the first two, as are ``keep_alive`` (seconds, 0 is
off), ``compression`` and ``agent``; ``names`` (one more login asks the server for
the names of owners) is of "sftp"; ``tls`` ("explicit", "none") and ``passive`` are
of the last. ``timeout``: seconds the server has for each answer while the
session opens; null is ``remote.TIMEOUT``. ``local``: a location of this machine
that the other panel goes to.

Nothing secret is in it. A password that the user wants kept is in the secret
store, under a name made of the kind, the user, the host and the port.

The list of the versions before, the state file ``sites``, is read once, when
there is no file ``sessions`` yet, and never written: an older ConNAV finds it as
it was.

What the file holds is not trusted: an entry is checked with ``problems`` (the
rules of the engine) in the form and again right before a connect.
"""
import collections
import re
import secrets
import threading

from .. import text
from ..core import places, remote, state

__all__ = ["BOUND", "FIELDS", "KINDS", "MAX_SESSIONS", "NAME", "UNKNOWN", "bound", "entry_of", "load",
           "new_entry", "problems", "site_name"]

STATE = "sessions"
#: The list before there were sessions.
OLD = "sites"
#: What a session can be: the schemes of its locations.
KINDS = ("sftp", "scp", "ftp")
#: What an entry holds, and the value of what is not there.
DEFAULTS = collections.OrderedDict((
    ("id", None), ("site", None), ("name", None), ("kind", "sftp"), ("host", None), ("user", None),
    ("port", None), ("identity", None), ("start", None), ("local", None), ("timeout", None),
    ("keep_alive", 0), ("compression", False), ("agent", True), ("names", False),
    ("tls", "explicit"), ("passive", True)))
FIELDS = tuple(DEFAULTS)
#: What a session is opened with. An entry that is connected keeps these.
BOUND = ("kind", "host", "user", "port", "identity", "tls", "passive")
#: Sessions the list takes; a file that has more is cut there.
MAX_SESSIONS = 1000
#: Characters of a name.
LONGEST = 200
#: Seconds of ``timeout`` at the most, a day, as the engine has it.
DAY = 86400
#: The name of a site, as a location can hold it (``location::is_site``).
NAME = re.compile(r"[A-Za-z0-9._@][A-Za-z0-9._@-]{0,63}\Z")
#: What stands for a protocol of a file that is none of ``KINDS``: refused, and
#: shown in the list.
UNKNOWN = "unknown"
#: Characters of the texts of a file, at the most.
LONG = {"host": 255, "user": 255, "identity": places.LONGEST, "start": places.LONGEST,
        "local": places.LONGEST, "id": 64}
#: The fields that are true or false; None for one that is neither.
SWITCHES = ("compression", "agent", "names", "passive")
#: What the rules of the engine begin with: the field they are about.
_ABOUT = ("host: ", "user: ", "port: ", "identity file: ", "tls: ", "keep-alive: ", "compression: ",
          "agent: ")
#: A host for the check of the other fields. Nothing is started with it.
_ANY = "h"
_moving = threading.Lock()


def site_name(name, taken):
    """What stands for the session ``name`` in a location: the last part of
    the name with ``_`` in the place of what a location cannot hold, and a
    number behind it when one of ``taken`` is the same."""
    base = re.sub(r"[^A-Za-z0-9._@-]", "_", name.rsplit("/", 1)[-1])[:60]
    if base.startswith("-"):
        base = "_" + base[1:]
    if not base.strip("._"):
        base = "session"
    out, n = base, 1
    while out in taken:
        n += 1
        out = "%s-%d" % (base[:56], n)
    return out


def new_entry(**said):
    """An entry with an id of its own; what is not said has its default."""
    return dict(DEFAULTS, id=secrets.token_hex(8), **said)


def _typed(raw):
    """An entry of a file with every field, each of the type it has to have. A
    value of the right type may still be one the rules refuse (``problems``).
    A value of another type, or a text that is too long, becomes one that they
    refuse, never the default: the session would do something else than the file
    says. That is an empty text, the word ``UNKNOWN``, a number out of the range,
    and None for a switch. They are refused as well after they were written."""
    one = {key: default if raw.get(key) is None else raw[key] for key, default in DEFAULTS.items()}
    one["name"] = one["name"][:LONGEST]
    for key, most in LONG.items():
        if one[key] is not None and (not isinstance(one[key], str) or len(one[key]) > most):
            one[key] = ""
    if not isinstance(one["kind"], str) or one["kind"] not in KINDS:
        one["kind"] = UNKNOWN
    if not isinstance(one["tls"], str) or one["tls"] not in ("explicit", "implicit", "none"):
        one["tls"] = UNKNOWN
    for key, none in (("port", 0), ("timeout", 0), ("keep_alive", -1)):
        value = one[key]
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)
                                  or not 0 <= value < 10 ** 9):
            one[key] = none
    for key in SWITCHES:
        if key in raw and not isinstance(raw[key], bool):
            one[key] = None
    return one


def _ready(found):
    """The entries of a file (``_typed``). One without a name is left out. What
    identifies an entry is made anew where it is none."""
    raws = [raw for raw in (found if isinstance(found, list) else [])[:MAX_SESSIONS]
            if isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"]]

    def has_site(raw):
        return isinstance(raw.get("site"), str) and NAME.match(raw["site"]) is not None
    # (a word that is made here is none that an entry further down has)
    claimed = {raw["site"] for raw in raws if has_site(raw)}
    out, ids, sites = [], set(), set()
    for raw in raws:
        one = _typed(raw)
        if not has_site(raw) or one["site"] in sites:
            one["site"] = site_name(one["name"], sites | claimed)
        if not one["id"] or one["id"] in ids:
            one["id"] = "-" + one["site"]
        ids.add(one["id"])
        sites.add(one["site"])
        out.append(one)
    return out


def _moved():
    """The sessions of the old list: the name of a site is its place in the
    locations too, and stays that."""
    data = state.load(OLD)
    found = data.get("sites") if isinstance(data, dict) else None
    return _ready([dict(one, id=secrets.token_hex(8), site=one.get("name"))
                   for one in (found if isinstance(found, list) else []) if isinstance(one, dict)])


def load():
    """The list as the file has it now."""
    with _moving:
        if not state.exists(STATE) and state.exists(OLD):
            data = {"version": 2, "sessions": _moved()}
            state.save(STATE, data)     # (when that fails, the next call does it)
            return data
    data = state.load(STATE)
    return {"version": 2, "sessions": _ready(data.get("sessions") if isinstance(data, dict) else None)}


def entry_of(one):
    """The ``remote.Site`` of an entry."""
    return remote.Site(**{key: one[key] for key in remote.Site._fields})


def bound(one):
    """What the session of an entry is opened with."""
    return {key: one[key] for key in BOUND if one["kind"] == "ftp" or key not in ("tls", "passive")}


def _rule(core, call, field):
    """None when the engine takes the field, else its rule in the engine's
    words, without the name of the field in front."""
    try:
        call()
    except core.EngineError as e:
        said = getattr(e, "detail", None) or text.error(e.code)
        for head in _ABOUT:
            if said.startswith(head):
                said = said[len(head):]
        return text.shown(said)
    except (TypeError, ValueError, OverflowError, UnicodeError):
        return text.t("sftp.rule." + field)
    return None


def _is_name(name):
    return isinstance(name, str) and 0 < len(name) <= LONGEST and text.shown(name) == name \
        and all(part and part == part.strip() for part in name.split("/"))


def _is_start(start, longest):
    return isinstance(start, str) and start.startswith("/") and len(start) <= longest \
        and text.shown(start) == start


def _is_local(core, at):
    try:
        return isinstance(at, str) and core.loc_scheme(core.loc_parse(at)) == "file" \
            and not core.loc_archive_parts(at)
    except (core.EngineError, UnicodeError, ValueError):
        return False


def problems(core, sessions, one, longest):
    """``{field: rule}`` of what an entry may not be, {} for one that can be
    connected. ``sessions``: a ``remote.Remote``. The engine checks what goes
    to ssh or to an FTP server (``Remote.args``), each field by itself, so that
    every one has its own rule; nothing is started or looked up. ``longest``:
    characters of a path. What the kind of the entry does not use is not
    looked at."""
    out = collections.OrderedDict()
    if not _is_name(one["name"]):
        out["name"] = text.t("sftp.rule.name")
    if one["kind"] not in KINDS:
        out["kind"] = text.t("sftp.rule.kind")
    ftp = one["kind"] == "ftp"
    base = remote.Site(_ANY, _ANY, kind="ftp") if ftp else remote.Site(_ANY)
    # (FTP has no sign-in without a user)
    needed = ("host", "user") if ftp else ("host",)
    for field in ("host", "user", "port") + (
            ("tls",) if ftp else ("identity", "keep_alive", "compression", "agent")):
        if one[field] is None and field not in needed:
            continue
        why = _rule(core, lambda field=field: sessions.args(base._replace(**{field: one[field]})),
                    field)
        if why is not None:
            out[field] = why
    if ftp and one["identity"] is not None:
        out["identity"] = text.t("ftp.rule.identity")
    # (the engine takes None as "not said", which is not what the file has)
    for field, rule in (("passive", "ftp.rule.passive"),) if ftp else (
            ("compression", "sftp.rule.compression"), ("agent", "sftp.rule.agent"),
            ("names", "sftp.rule.names")):
        if one[field] is None:
            out[field] = text.t(rule)
    if one["start"] is not None and not _is_start(one["start"], longest):
        out["start"] = text.t("sftp.rule.start")
    if one["local"] is not None and not _is_local(core, one["local"]):
        out["local"] = text.t("sftp.rule.local")
    seconds = one["timeout"]
    if seconds is not None and (not isinstance(seconds, int) or isinstance(seconds, bool)
                                or not 1 <= seconds <= DAY):
        out["timeout"] = text.t("sftp.rule.timeout")
    return out
