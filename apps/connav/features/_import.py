"""Import of a NetBox session file into the list of the sessions (F2 there).

The user picks the file, sees what is in it with a mark for what cannot be taken,
and says yes. A name that the list has already is a question: rename, replace or
skip. The sessions go into the list in one change, and nothing is connected or
looked up: a host, a key file or a folder of the file is a text until the user
connects, and the rules of a connect hold then.

A password of the file goes from the parser (``_netbox.passwords``) into one call of
the engine, which reads it back, looks whether it belongs to the user and the host of
the session, and saves it in the secret store. What comes back is a word. Without a
master password, or with the store locked, the user can make one or type it, or import
without the passwords. A password that is saved already for an account stays. The one
exception: the session that is replaced has that very account, and no session that
stays in the list has it too.

Nothing is ever exported: such a file would have passwords that anybody can read back.
"""
import collections
import os

from console_ui.dialogs import buttons_box, form_dialog
from console_ui.widgets_files import DIR, SPECIAL

from .. import text
from ..core import places
from ..ui.ask_rows import ask_rows
from ..ui.fit import bounded, cut_middle, wrapped
from . import _netbox, _session_list

__all__ = ["run"]

#: Columns of a text, and of a name in a row.
WIDE, SHORT = 60, 40
#: What to do with a name that is taken.
RENAME, REPLACE, SKIP = "rename", "replace", "skip"
#: The answers of the engine about a password (``secrets_import_netbox``), and the last
#: word of the key of the line that counts them. An empty one is no password.
ANSWERS = {"stored": "stored", "no fit": "nofit", "master password": "master",
           "unreadable": "scrambled"}


def run(sites, pane):
    """The import, from the choice of the file to the closing message."""
    app = sites.app
    at = _file(app, pane)
    if at is None:
        return
    name = cut_middle(text.shown(app.core.loc_name(at)), SHORT)
    data, found = _read(sites, at, name)
    if found is None:
        return
    if not _agreed(app, name, found):
        return
    known = sites.now()["sessions"]
    ready = [i for i, one in enumerate(found) if one.state == _netbox.READY]
    keep = any(found[i].password for i in ready)
    if keep:
        keep = _store(sites)
        if keep is None:
            return
    plan = _plan(sites, ready, found, known)
    if plan is None:
        return
    count = collections.Counter(skipped=len(ready) - len(plan))
    if len(known) + sum(old is None for _new, old in plan.values()) > _session_list.MAX_SESSIONS:
        app.say(text.t("sftp.full", count=_session_list.MAX_SESSIONS), "warning", 6)
        return
    wanted = _wanted(sites, plan, found, known, keep, count)
    _take(sites, list(plan.values()))
    why = _passwords(sites, data, wanted, count) if wanted else None
    _closing(sites, name, found, plan, count, why)


def _file(app, pane):
    """The location of the file the user picks, or None."""
    engine, core = app.engine, app.core
    start, why = places.there(engine, core, [pane.location,
                                             core.loc_local(os.path.expanduser("~"))])
    if start is None:
        app.say_error(why, pane.location)
        return None
    got = app.file_dialog(text.t("import.pick"), start=start, mode="open",
                          filters=[(text.t("import.files"), "*.netbox"),
                                   (text.t("import.all"), "*")],
                          links=places.follows(engine, core, app.allowed))
    if got is None:
        return None
    try:
        return core.loc_local(got)
    except (core.EngineError, UnicodeError, ValueError):
        app.say_error("invalid-name", got)
        return None


def _read(sites, at, name):
    """``(bytes, sessions)`` of the file, read once and by the engine; ``(None, None)``
    after a message."""
    app = sites.app
    engine, core, allowed = app.engine, app.core, frozenset(app.allowed)
    box = {}

    def local(said):
        try:
            return core.loc_local(said)
        except (core.EngineError, UnicodeError, ValueError):
            return None

    def read():
        away = places.mode(engine, core, at, allowed, places.PICKED)
        if (engine.stat(at, follow=True, away=away)[4] or 0) & (DIR | SPECIAL):
            raise _netbox.Refused("other")
        reader = engine.reader(at, away=away)
        try:
            data = bytes(reader.read(0, _netbox.MAX_FILE + 1))
        finally:
            reader.close()
        box["got"] = data, _netbox.read(data, local)

    e = sites.toil(read, text.t("import.title"), text.t("import.reading"))
    if e is None:
        data, found = box["got"]
        found = [_judged(sites, one) for one in found]
        if found:
            return data, found
        why = text.t("import.none")
    elif isinstance(e, _netbox.Refused):
        why = text.t("import.refused." + e.why)
    else:
        code = getattr(e, "code", None)
        why = text.error(code) if code else text.t("app.failed", what=type(e).__name__)
    app.say("%s: %s" % (name, why), "warning", 8)
    return None, None


def _entry(one, name):
    """The entry of the session list for a session of the file."""
    return _session_list.new_entry(name=name, **one.values)


def _wrong(sites, entry):
    return _session_list.problems(sites.app.core, sites.remote, entry, places.LONGEST)


def _judged(sites, one):
    """``one``, and not to be taken when its host can be none for the engine."""
    if one.state == _netbox.READY and "host" in _wrong(sites, _entry(one, one.name)):
        return one._replace(state=_netbox.UNREADABLE)
    return one


def _agreed(app, name, found):
    """The list of the sessions of the file. True: import them."""
    rows = []
    for one in found:
        kind = (one.values["kind"] or "?").upper()
        said = "%-5s %s" % (kind, cut_middle(text.shown(one.name), SHORT))
        if one.state != _netbox.READY:
            said += "  [%s]" % text.t("import.mark." + one.state)
        rows.append((said + "  ", bounded(one.values["host"], 80)))
    ready = sum(one.state == _netbox.READY for one in found)
    said = text.t("import.found", name=name, count=len(found), ready=ready)
    buttons = [text.t("import.go")] if ready else []
    return ask_rows(app, text.t("import.title"), said, rows,
                    buttons + [text.t("dest.cancel")]) == 0 and bool(ready)


def _store(sites):
    """Is the secret store open for the passwords? False: import without them, None:
    no import."""
    app = sites.app
    while True:
        found = sites.store_state()
        if found == "open":
            return True
        if found is None:               # there can be none: the closing message says so
            return False
        got = buttons_box(app, text.t("import.title"),
                          wrapped(text.t("import.store." + found), WIDE),
                          [text.t("import.store.set" if found == "none" else "import.store.unlock"),
                           text.t("import.store.without"), text.t("dest.cancel")],
                          default=0, escape=2, icon="?")
        if got != 0:
            return False if got == 1 else None
        sites.master()


def _plan(sites, ready, found, known):
    """``{index: (new entry, the entry it replaces or None)}`` of the sessions that are
    taken; None: Cancel."""
    taken = {one["name"]: one for one in known}
    mine, plan, always = {}, collections.OrderedDict(), None
    for index in ready:
        one = found[index]
        name, old = one.name, None
        if name in taken:
            way = always
            if way is None:
                way, every = _asked(sites.app, name)
                if way is None:
                    return None
                always = way if every else None
            if way == SKIP:
                continue
            if way == REPLACE:
                old = taken[name]
                if name in mine:        # one of the same file, which goes
                    old = plan.pop(mine[name])[1]
            else:
                name = sites.another(name, taken.values())
        new = _entry(one, name)
        if old is not None:
            new["id"] = old["id"]
        plan[index], taken[name], mine[name] = (new, old), new, index
    return plan


def _asked(app, name):
    """What to do with the name ``name``, which the list has: ``(way, for all?)``."""
    fields = [{"kind": "label", "label": line} for line in
              wrapped(text.t("import.exists", name=cut_middle(text.shown(name), SHORT)), WIDE)]
    fields += [{"id": "way", "kind": "radio", "label": text.t("import.way"), "value": RENAME,
                "choices": [(way, text.t("import.way." + way)) for way in (RENAME, REPLACE, SKIP)]},
               {"id": "every", "kind": "check", "label": text.t("import.every"), "value": False}]
    got = form_dialog(app, text.t("import.title"), fields)
    return (None, False) if got is None else (got["way"], got["every"])


def _wanted(sites, plan, found, known, keep, count):
    """``{index: (item, (kind, user, host, port))}`` of the passwords the engine is to
    read. The others are counted. ``known``: the list before the import."""
    gone = {old["id"] for _new, old in plan.values() if old is not None}
    stay = [one for one in known if one["id"] not in gone]
    out = {}
    for index, (new, old) in plan.items():
        if not found[index].password:
            continue
        item = sites.item_of(new)
        if not keep:
            count["without"] += 1
        elif item is None:
            count["account"] += 1
        elif sites.has(item) and (old is None or sites.item_of(old) != item
                                  or sites.shared(item, stay)):
            count["kept"] += 1          # it is of a session nobody chose to replace
        else:
            out[index] = item, (new["kind"], new["user"], new["host"], new["port"])
    return out


def _take(sites, plan):
    """Put the entries into the list. The password of an account that no session has any
    more goes, as when a session is changed."""
    def fn(data):
        known = data["sessions"]
        for new, old in plan:
            at = next((i for i, one in enumerate(known) if old is not None
                       and one["id"] == old["id"]), None)
            if at is None:
                known.append(sites.placed(new, None, known))
            else:
                known[at] = sites.placed(new, known[at], known)

    sites.change(fn)
    left = sites.now()["sessions"]
    for new, old in plan:
        if old is not None:
            item = sites.item_of(old)
            if item != sites.item_of(new) and not sites.shared(item, left):
                sites.drop(item)


def _passwords(sites, data, wanted, count):
    """Hand the texts to the engine, on a worker thread. None, or the error that ended
    it: what was not stored then is counted."""
    store, core = sites.store(), sites.app.core
    stored = set()

    def work():
        for index, scrambled in _netbox.passwords(data, wanted):
            item, (kind, user, host, port) = wanted[index]
            if item in stored:          # two sessions of the file with one account
                count["kept"] += 1
                continue
            try:
                answer = ANSWERS.get(store.import_netbox(kind, scrambled, user, host, port))
                count[answer] += 1
                if answer == "stored":
                    stored.add(item)
            except core.EngineError as e:
                if e.code != "invalid-argument":
                    raise
                count["account"] += 1

    before = sum(count.values())
    e = sites.toil(work)
    if e is not None:
        count["failed"] = len(wanted) - (sum(count.values()) - before)
    return e


def _closing(sites, name, found, plan, count, why):
    """What was taken, and what was not and why."""
    app = sites.app
    taken = [found[index] for index in plan]
    count["taken"] = len(plan)
    count["unsupported"] = sum(one.state == _netbox.UNSUPPORTED for one in found)
    count["unreadable"] = sum(one.state == _netbox.UNREADABLE for one in found)
    count["port"] = sum(one.port for one in taken)
    count["fix"] = sum(bool(_wrong(sites, new)) for new, _old in plan.values())
    code = getattr(why, "code", None)
    why = "" if why is None else text.error(code) if code else type(why).__name__
    rows = [("", text.t("import.done." + word, count=count[word], why=why))
            for word in ("taken", "skipped", "unsupported", "unreadable", "stored", "kept", "nofit",
                         "master", "scrambled", "account", "without", "failed", "port", "fix")
            if count[word] or word == "taken"]
    left = sorted({element for one in taken for element in one.left})
    if left:
        names = ", ".join(text.shown(element[:_netbox.WORD]) for element in left[:_netbox.MAX_LEFT])
        if len(left) > _netbox.MAX_LEFT:
            names += ", \u2026"
        rows.append(("", text.t("import.done.left", names=names)))
    ask_rows(app, text.t("import.title"), text.t("import.done", name=name), rows,
             [text.t("dest.ok")], whole=True)
