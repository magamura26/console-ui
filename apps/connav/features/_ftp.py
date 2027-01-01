"""What the screens of the sessions have for FTP alone (``features.sessions`` has
the rest): the question about a certificate, the warning before a session without
TLS, and what the user has said to both.

State file ``ftp_known``::

    {"version": 1, "certificates": {"HOST:21": "<SHA-256, 64 hex digits>"},
     "plain": ["box HOST:21"]}

``certificates``: the one the user took for a host and port. A session takes
this one only. There is no question that replaces it: a server that shows
another one is refused, with both fingerprints on the screen, and the user who
knows the reason removes the session from the list, which forgets the
certificate, and adds it again.

``plain``: the sessions without TLS, by the name in their locations, whose
warning was answered with yes once. It comes before every connect; the first
time No is the button that is ready.
"""
import re
import threading

from console_ui.dialogs import buttons_box

from .. import text
from ..core import state
from ..ui.ask_rows import ask_rows
from ..ui.fit import wrapped

__all__ = ["CERTIFICATE", "Known", "fingerprint", "is_plain"]

STATE = "ftp_known"
#: The kind of the question for a certificate (``remote.Question``).
CERTIFICATE = "certificate"
#: The port of an entry that names none.
PORT = 21
#: Entries of each part of the file.
MOST = 1000
#: Columns the warning is broken at.
WIDE = 60
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _load():
    data = state.load(STATE)
    data = data if isinstance(data, dict) else {}
    pins, plain = data.get("certificates"), data.get("plain")
    return {"version": 1,
            "certificates": {at: sha for at, sha in (pins if isinstance(pins, dict) else {}).items()
                             if isinstance(sha, str) and _SHA.match(sha)},
            "plain": [at for at in (plain if isinstance(plain, list) else [])
                      if isinstance(at, str)][:MOST]}


def _place(one):
    """The host and port of an entry, as the file has them."""
    host = one["host"].lower()
    return "%s:%d" % ("[%s]" % host if ":" in host else host, one.get("port") or PORT)


def is_plain(one):
    """Is it an entry of an FTP site without TLS?"""
    return one.get("kind") == "ftp" and one.get("tls") == "none"


def fingerprint(sha):
    """A SHA-256 as other programs show it, in pairs."""
    return ":".join(sha[i:i + 2] for i in range(0, len(sha), 2)).upper()


class Known:
    """The file, and the two questions. All methods but ``_write`` belong to
    the loop thread."""

    def __init__(self, app):
        self.app = app
        self._new = {}                  # (part, place) -> what no worker has written yet
        self._lock = threading.Lock()

    def _now(self, part, place):
        if (part, place) in self._new:
            return self._new[part, place]
        found = _load()[part]
        return found.get(place) if part == "certificates" else place in found

    def _set(self, part, place, value):
        self._new[part, place] = value
        self.app.work(self._write, done=self._written,
                      failed=lambda e: self._written(str(e)))

    def _write(self):
        """Put what is new into the file, read again. On any thread."""
        with self._lock:
            new = dict(self._new)
            if not new:
                return None
            data = _load()
            for (part, place), value in new.items():
                if part == "certificates":
                    data[part].pop(place, None)
                    if value:
                        data[part][place] = value
                else:
                    data[part] = [at for at in data[part] if at != place] + [place] * bool(value)
            data["certificates"] = dict(list(data["certificates"].items())[-MOST:])
            data["plain"] = data["plain"][-MOST:]
            why = state.save(STATE, data)
            if why is None:
                for key, value in new.items():
                    if self._new.get(key) == value:
                        del self._new[key]
            return why

    def _written(self, why):
        if why is not None:
            self.app.say(text.t("state.not_saved", why=why), "danger", 6)

    def finish(self, app):
        """The end of the run."""
        why = self._write()
        if why is not None:
            app.save_errors.append(why)

    # ---- certificates --------------------------------------------------------------
    def pin(self, one):
        """The SHA-256 the user took for the server of an entry, or None."""
        return self._now("certificates", _place(one))

    def forget(self, one, others):
        """The entry ``one`` left the list: its certificate goes, unless one of
        ``others`` has the same server."""
        def of(entry):
            ok = entry.get("kind") == "ftp" and isinstance(entry.get("host"), str) \
                and isinstance(entry.get("port"), (int, type(None)))
            return _place(entry) if ok else None

        place = of(one)
        if place is not None and place not in [of(other) for other in others]:
            self._set("certificates", place, None)

    def take(self, one, question, title, gone):
        """Show the certificate of a question of the engine. True: the user takes
        it, and it is the one of this host and port from now on."""
        sha, subject, issuer, first, last = (question.text.split("\n") + [""] * 5)[:5]
        if not _SHA.match(sha):
            return False
        rows = [(text.t("ftp.cert.server") + " ", _place(one)),
                (text.t("ftp.cert.sha") + " ", fingerprint(sha)),
                (text.t("ftp.cert.subject") + " ", subject or "?"),
                (text.t("ftp.cert.issuer") + " ", issuer or "?"),
                (text.t("ftp.cert.dates") + " ", "%s \u2013 %s" % (first or "?", last or "?"))]
        app = self.app
        if app.unasked(ask_rows, app, title, text.t("ftp.cert.ask"), rows,
                       [text.t("sftp.ask.yes"), text.t("sftp.ask.no")], whole=True,
                       until=gone) != 0:
            return False
        self._set("certificates", _place(one), sha)
        return True

    def refused(self, one, sha):
        """The rows about a server that shows the certificate ``sha`` and not
        the one that was taken."""
        return [(text.t("ftp.cert.server") + " ", _place(one)),
                (text.t("ftp.cert.known") + " ", fingerprint(self.pin(one) or "")),
                (text.t("ftp.cert.shown") + " ", fingerprint(sha if _SHA.match(sha) else ""))]

    # ---- without TLS ---------------------------------------------------------------
    def plain(self, one, title):
        """The warning before a session without TLS. True: go on."""
        app, place = self.app, "%s %s" % (one["site"], _place(one))
        before = self._now("plain", place)
        lines = wrapped(text.t("ftp.plain", server=text.shown(_place(one))), WIDE)
        if app.unasked(buttons_box, app, title, lines,
                       [text.t("ftp.plain.yes"), text.t("dest.cancel")],
                       default=0 if before else 1, escape=1, icon="!", role="warning") != 0:
            return False
        if not before:
            self._set("plain", place, True)
        return True
