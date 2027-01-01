"""The form of a session: five pages, and what is done with the password.

A saved password is never shown and never leaves the store: while one is saved
for the account the fields name, the password field holds ``SAVED``, a fixed row
of characters that says so and nothing else. What the user types takes their
place. ``Form.ask`` gives back what he typed in ``Form.typed``, for the one call
that needs it, and the values of the form are gone by then.

The account is the kind, the user, the host and the port (``Remote.items``). When
one of these is changed, the saved password of the old account does not go to
the new one: the field is empty again, and a line says so.
"""
import os

from console_ui.dialogs import form_dialog

from .. import text
from ..core import places, remote
from ..ui.fit import wrapped
from . import _session_list, fileops

__all__ = ["Form", "SAVED"]

#: What the password field holds while a password is saved. No key types these.
_MARK = "\ue000"
SAVED = _MARK * 8
#: The port of each kind, as a new entry has it.
PORTS = {"sftp": "22", "scp": "22", "ftp": "21"}
#: Columns the texts of the form are broken at, and the rows each gets.
WIDE = 58
NOTE, WHY, ABOUT, ABOUT_SSH = 3, 2, 7, 8
#: The pages, and the fields whose rules are said there.
PAGES = (("session", ("name", "kind", "host", "port", "user", "password", "identity")),
         ("folders", ("start", "local")),
         ("connection", ("timeout", "keep_alive", "passive")),
         ("ssh", ("compression", "agent", "names")),
         ("ftp", ("tls",)))
#: What is of ssh alone, of FTP alone, and of SFTP alone.
OF_SSH = ("identity", "keep_alive", "compression", "agent")
OF_FTP = ("tls", "passive")
OF_SFTP = ("names",)
#: Bytes a password has at the most (``core.secret_store``).
LONGEST = 1023


def _rows(said, count):
    """A text as ``count`` rows of a label: the form keeps its size."""
    lines = wrapped(said, WIDE)[:count] if said else []
    return "\n".join(lines + [" "] * (count - len(lines)))


def _number(said):
    """The number a field says, None for an empty one, else the text."""
    said = said.strip()
    if said.isascii() and said.isdigit() and len(said) < 10:
        return int(said)
    return said or None


class Form:
    """One use of the form. ``sites``: the ``Sessions``. ``one``: the entry
    whose values it shows. ``old``: the entry that is changed, None for a new
    one. ``others``: the rest of the list. ``live``: the session of ``old`` is
    open, so what it was opened with stays."""

    def __init__(self, sites, title, one, old, others, live):
        self.sites, self.app, self.title = sites, sites.app, title
        self.one, self.old, self.others = one, old, others
        self.fixed = ("name",) + _session_list.BOUND if live else ()
        core = self.app.core
        self.home = core.loc_local(os.path.expanduser("~"))
        store = sites.store()
        self.store = store
        self.item = self.first = sites.item_of(one)
        self.kind = one["kind"]
        self.typed = None               # the password the user typed, for one call
        self.keep = False               # ... and it goes into the store
        self.connect = False            # "Connect" was pressed
        self.places = fileops.Known(*(((one["local"], None),) if self._is_place() else ()))

    def _is_place(self):
        return self.one["local"] is not None and not self._wrong(self.one).get("local")

    def _wrong(self, one):
        return _session_list.problems(self.app.core, self.sites.remote, one, places.LONGEST)

    def saved(self, item):
        """Is a password saved under ``item``?"""
        return self.sites.has(item)

    # ---- the values ----------------------------------------------------------------------
    def meant(self, got):
        """``(entry, rules)``: the entry the fields say, and what the texts
        that can be none are not. Always what is in the fields: a value of the
        file that can be none is put right by typing it."""
        one, wrong = dict(self.one), {}
        for key in ("host", "user", "start"):
            one[key] = got[key].strip() or None
        one["name"] = got["name"].strip()
        one["host"] = one["host"] or ""
        for key in ("kind", "compression", "agent", "names", "tls", "passive"):
            one[key] = got[key]
        one["port"], one["timeout"] = _number(got["port"]), _number(got["timeout"])
        one["keep_alive"] = _number(got["keep_alive"]) or 0
        said = got["identity"].strip()
        one["identity"] = (self.sites.full(self.home, said) or said) \
            if said and one["kind"] != "ftp" else None
        one["local"] = None
        if got["local"].strip():
            try:
                one["local"] = self.place(got["local"])[0]
            except (self.app.core.EngineError, UnicodeError, ValueError):
                wrong["local"] = text.t("sftp.rule.local")
        for key in self.fixed:          # as the file has them, to the letter
            one[key] = self.one[key]
        return one, wrong

    def wrong(self, got):
        one, out = self.meant(got)
        found = self._wrong(one)
        found.update(out)
        if "name" not in found and any(e["name"] == one["name"] for e in self.others):
            found["name"] = text.t("sftp.rule.taken")
        typed = got["password"].replace(_MARK, "")
        if not self._can_be(typed):
            found["password"] = text.t("sftp.rule.password")
        elif got["save"] and not got["password"]:
            found["password"] = text.t("sftp.ask.empty")
        if got["save"] and one["user"] is None:
            found["user"] = text.t("session.rule.user")
        return found

    @staticmethod
    def _can_be(typed):
        try:
            return len(typed.encode("utf-8")) <= LONGEST and not set(typed) & set("\0\r\n")
        except UnicodeError:
            return False

    # ---- what follows a change ---------------------------------------------------------------
    def changed(self, got, field):
        out = {}
        if field == "kind":
            if got["port"].strip() == PORTS.get(self.kind):
                out["port"] = PORTS.get(got["kind"], "")
            self.kind = got["kind"]
            out.update(self.switches(got["kind"]))
        got.update({key: value for key, value in out.items() if key in got})
        out.update(self._password(got, field))
        got.update({key: value for key, value in out.items() if key in got})
        out.update(self.labels(got))
        return out

    def switches(self, kind):
        """What the kind does not use is dim."""
        ftp = kind == "ftp"
        out = {("enabled", key): not ftp and key not in self.fixed for key in OF_SSH}
        out.update({("enabled", key): ftp and key not in self.fixed for key in OF_FTP})
        out.update({("enabled", key): kind == "sftp" and key not in self.fixed
                    for key in OF_SFTP})
        out["enabled", "p_ssh"], out["enabled", "p_ftp"] = not ftp, ftp
        return out

    def _password(self, got, field):
        """The password field after a change of ``field``."""
        item = self.sites.item_of(self.meant(got)[0])
        typed = got["password"].replace(_MARK, "")
        moved, self.item = item != self.item, item
        have = self.saved(item)
        if moved and not typed:
            return {"password": SAVED if have else "", "save": have}
        if field == "password" and not typed and have and got["save"]:
            return {"password": SAVED}
        if field == "password" and typed != got["password"]:
            return {"password": typed}
        if field == "save" and not typed:
            return {"password": SAVED if have and got["save"] else ""}
        return {}

    def labels(self, got):
        """The lines below the fields."""
        rules = self.wrong(got)
        if got["save"] and not got["password"]:
            rules.pop("password", None)         # (not before a button is pressed)
        out = {"note": _rows(self._note(got), NOTE),
               "plain": _rows(text.t("session.note.plain") if got["tls"] == "none"
                              else text.t("session.note.tls"), NOTE)}
        for page, fields in PAGES:
            said = next(("%s: %s" % (text.t("sftp.field." + key), rules[key])
                         for key in fields if key in rules), "")
            out["why_" + page] = _rows(said, WHY)
        return out

    def _note(self, got):
        if self.fixed:
            return text.t("session.note.connected")
        have = self.saved(self.item)
        if self.old is not None and self.item != self.first and self.saved(self.first) \
                and not self.sites.shared(self.first, self.others):
            return text.t("session.note.moved")
        if have and not got["save"]:
            return text.t("session.note.dropped")
        if got["password"] == SAVED:
            return text.t("session.note.saved")
        return text.t("session.note.none")

    # ---- the dialog ------------------------------------------------------------------------
    def fields(self):
        """The pages of ``form_dialog``."""
        app, one = self.app, self.one
        shown = {key: "" if one[key] is None else text.shown(str(one[key]))
                 for key in ("name", "host", "user", "port", "identity", "start")}

        def field(key, kind="text", **more):
            out = {"id": key, "kind": kind, "label": text.t("sftp.field." + key)}
            if kind in ("text", "path") and "value" not in more:
                out["value"] = shown[key]
            if key in self.fixed:
                out["disabled"] = True
            out.update(more)
            return out

        def label(name, said="", rows=1):
            return {"kind": "label", "id": name, "label": _rows(said, rows)}

        have = self.saved(self.item)
        local, self.place = fileops.folder_field(
            app, self.home, "local", text.t("sftp.field.local"),
            text.shown(one["local"]) if isinstance(one["local"], str) else "",
            text.t("sftp.field.local"), self.places)
        # the key file is picked as a destination is: from the listing of the
        # engine, never on a server that nobody opened
        key_file = field(
            "identity", "path", complete=fileops.completer(app, self.home, files=True),
            browse=fileops.browser(app, self.home, "open", text.t("sftp.field.identity"),
                                   lambda said: app.core.loc_resolve(self.home, said),
                                   lambda _said, at: text.shown(app.core.loc_path(at))))
        kinds = [(kind, kind.upper()) for kind in _session_list.KINDS]
        ways = [(way, text.t("session.tls." + way)) for way in ("explicit", "none", "implicit")]
        # (a word of the file that is none of the choices: the form would show the
        # first one, so it is a choice, and refused)
        for key, choices in (("kind", kinds), ("tls", ways)):
            if one[key] not in [value for value, _label in choices]:
                choices.append((one[key], text.shown(str(one[key]))[:20]))
        pages = [
            ("session", [
                field("name"),
                field("kind", "select", choices=kinds, value=one["kind"]),
                {"kind": "row", "fields": [field("host"), field("port", width=6)]},
                field("user"),
                field("password", "password", value=SAVED if have else ""),
                field("save", "check", value=have, disabled=self.store is None),
                key_file,
                label("note", rows=NOTE)]),
            ("folders", [
                field("start"), local,
                label(None, text.t("session.about.folders"), ABOUT)]),
            ("connection", [
                field("timeout", value=str(int(remote.TIMEOUT) if one["timeout"] is None
                                           else one["timeout"])),
                field("keep_alive", value=str(one["keep_alive"])),
                field("passive", "check", value=one["passive"]),
                label(None, text.t("session.about.connection"), ABOUT)]),
            ("ssh", [
                field("compression", "check", value=one["compression"]),
                field("agent", "check", value=one["agent"]),
                field("names", "check", value=one["names"]),
                label(None, text.t("session.about.ssh"), ABOUT_SSH)]),
            ("ftp", [
                field("tls", "select", choices=ways, value=one["tls"]),
                label("plain", rows=NOTE)])]
        return [{"id": "p_" + name, "title": text.t("session.page." + name),
                 "fields": fields + [label("why_" + name, rows=WHY)]} for name, fields in pages]

    def ask(self):
        """Show the form: the new entry, or None. ``typed``, ``keep`` and
        ``connect`` say the rest."""
        pages = self.fields()
        got = {}
        for page in pages:              # what the fields begin with
            for field in page["fields"]:
                for one in field.get("fields", (field,)):
                    if one["kind"] != "label":
                        got[one["id"]] = one["value"]
        ready = self.switches(self.one["kind"])
        ready.update(self.labels(got))
        for page in pages:
            page["enabled"] = ready.get(("enabled", page["id"]), True)
            for field in page["fields"]:
                for one in field.get("fields", (field,)):
                    if one["id"] in ready:
                        one["label"] = ready[one["id"]]
                    if ready.get(("enabled", one["id"])) is False and one["id"] not in self.fixed:
                        one["enabled"] = False

        def refuses(got):
            rules = self.wrong(got)
            for _page, fields in PAGES:
                for key in fields:
                    if key in rules:
                        return "%s: %s" % (text.t("sftp.field." + key), rules[key]), key
            return None

        got = form_dialog(self.app, self.title, pages=pages, validate=refuses,
                          on_change=self.changed,
                          buttons=[("ok", text.t("dest.ok")),
                                   ("connect", text.t("session.connect")),
                                   ("cancel", text.t("dest.cancel"))])
        if got is None:
            return None
        self.connect = got["button"] == "connect"
        self.typed = got.pop("password").replace(_MARK, "") or None
        self.keep = got["save"]
        got["password"] = ""
        one = self.meant(got)[0]
        self.item = self.sites.item_of(one)
        return one
