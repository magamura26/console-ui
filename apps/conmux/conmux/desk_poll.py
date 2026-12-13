"""How ``conmux desk`` keeps up with the server's sessions.

The server sends no event when a session is created, renamed or killed
(the ``layout`` events are per session), so the desk asks: one control
connection (HELLO ``mode: "control"``), watched with ``App.add_reader``,
and ``list-sessions`` sent once every ``INTERVAL`` seconds from an
``App.call_every`` timer. The answer is compared with the last one by
``(id, name)`` of every session; ``on_change(sessions)`` runs only when that
changed, so an idle desk composes no frame for a poll. One question is
out at a time; one that has had no answer for ``STALE`` seconds drops the
connection.

``on_change(None)`` means "no server": nothing listens on the socket, the
connection was refused or it closed (the server exits when its last
session goes). While there is none, each tick tries to connect again, so a
server started elsewhere (or by the desk's "New session") is found within
one interval. ``refresh()`` asks at once (after the desk changed something
itself). Standard library and conmux only; the app is passed in.
"""
import time

from conmux import paths
from conmux import proto as P
from conmux.client_conn import Connection, ServerGone

__all__ = ["Watch", "INTERVAL"]

#: Seconds between two ``list-sessions``.
INTERVAL = 1.0
#: Seconds an unanswered ``list-sessions`` may take before the connection
#: is dropped (and made again at the next tick).
STALE = 5.0
#: Seconds the handshake of a new control connection may take.
CONNECT_TIMEOUT = 2.0
#: A last answer no answer equals (``refresh(always=True)``).
_ALWAYS = object()


def signature(sessions):
    """What a change is measured by: ``(id, name)`` of every session, or
    None for no server."""
    if sessions is None:
        return None
    return tuple(sorted((s.get("id"), s.get("name")) for s in sessions))


class Watch(object):
    """``Watch(app, server, on_change, interval=INTERVAL)``; ``start(known)``
    with the sessions the desk already has (None: no server), ``stop()`` at
    the end. ``sessions`` is the last answer (a list of ``{id, name, ...}``
    by id, or None). ``polls`` counts the questions sent (for tests).
    ``gen`` goes up each time the connection is lost or cannot be made: a
    session id seen before a change of ``gen`` may name another session
    now (a new server reuses ids)."""

    def __init__(self, app, server, on_change, interval=INTERVAL):
        self.app = app
        self.server = server
        self.on_change = on_change
        self.interval = float(interval)
        self.conn = None
        self.sessions = None
        self.polls = 0
        self.gen = 0
        self._sig = None
        self._asked = None              # monotonic time of the question out, or None
        self._timer = None

    # ---- life -----------------------------------------------------------------
    def start(self, known=None):
        """Begin with ``known`` as the last answer (no ``on_change`` for it)."""
        self.sessions = None if known is None else list(known)
        self._sig = signature(self.sessions)
        if self._timer is None:
            self._timer = self.app.call_every(self.interval, self.poll)

    def stop(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._drop()

    def refresh(self, always=False):
        """Ask now (a new question replaces one that is out). ``always``:
        report the answer even when it did not change (the desk's own
        windows changed and it wants the list again)."""
        if always:
            self._sig = _ALWAYS
        self._asked = None
        if self._timer is not None:
            self.poll()

    # ---- one tick -------------------------------------------------------------
    def poll(self):
        if self.conn is None and not self._connect():
            self.gen += 1
            self._set(None)
            return
        now = time.monotonic()
        if self._asked is not None:
            if now - self._asked < STALE:
                return
            self._drop()                # no answer: try again next tick
            return
        self._asked = now
        self.polls += 1
        try:
            self.conn.command("list-sessions", None, self._reply)
            self.conn.flush()
        except (ServerGone, OSError):
            self._drop()
            self._set(None)

    def _connect(self):
        try:
            path = paths.socket_path(self.server)
            conn = Connection.connect(path, timeout=CONNECT_TIMEOUT)
        except (OSError, paths.PathError):
            return False
        try:
            conn.handshake(mode="control", timeout=CONNECT_TIMEOUT)
        except (ServerGone, P.Refused, P.ProtocolError, OSError):
            conn.close(0)
            return False
        self.conn = conn
        self._asked = None
        self.app.add_reader(conn.sock, self._readable)
        return True

    def _drop(self):
        conn, self.conn = self.conn, None
        self._asked = None
        if conn is not None:
            self.gen += 1
            self.app.remove_reader(conn.sock)
            conn.close(0)

    def _readable(self):
        conn = self.conn
        if conn is None:
            return
        try:
            for mtype, payload in conn.messages():
                if mtype == P.REPLY:
                    conn.reply(payload)
                    if self.conn is not conn:
                        return
        except (ServerGone, P.ProtocolError):
            self._drop()
            self._set(None)

    def _reply(self, ok, result):
        self._asked = None
        if ok and isinstance(result, dict):
            got = result.get("sessions")
            if isinstance(got, list):
                self._set([s for s in got if isinstance(s, dict)
                           and type(s.get("id")) is int and isinstance(s.get("name"), str)])

    def _set(self, sessions):
        sig = signature(sessions)
        if sig == self._sig:
            self.sessions = sessions        # the counts may differ; nothing to show
            return
        self._sig = sig
        self.sessions = sessions
        self.on_change(sessions)
