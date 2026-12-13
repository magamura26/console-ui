"""The client entry points (``conmux new``, ``conmux attach``). This module
imports no console_ui at module level; ``client_app`` (which loads the UI)
is imported inside the functions.

``new``: connect to ``paths.socket_path(server)``, starting the server first
when nothing listens (``_start_server``, the one call into the server's
code); HELLO with ``new: true`` (land in no session), then the app sends
COMMAND ``new`` and the server moves the client into the new session.
``attach``: connect (no server: "no server running", exit 1) and HELLO
with the session name (None: the most recently used one). HELLO carries
the terminal size and ``status_rows`` (the status line, 0 with ``attach
--no-status``); LAYOUT ``size`` is the terminal minus those rows.
"""
import errno
import socket
import sys

from conmux import paths
from conmux import proto as P

#: What a failed connect means "no server here".
_NO_SERVER = (errno.ENOENT, errno.ECONNREFUSED)


class NoServer(Exception):
    pass


def _start_server(name):
    """Start the server called ``name`` (or find it running); returns when it
    listens. The only call into the server's code: tests replace it."""
    from conmux import server
    return server.start(name)


def _connect(server, start):
    """A ``client_conn.Connection`` to ``server``; started first when
    ``start`` and nothing listens. ``NoServer`` otherwise."""
    from conmux.client_conn import Connection
    if not hasattr(socket, "AF_UNIX"):          # not Linux: nothing can listen
        raise NoServer("no server running (Unix sockets are not available here)")
    path = paths.socket_path(server)
    try:
        return Connection.connect(path)
    except OSError as e:
        if e.errno not in _NO_SERVER:
            raise
        if not start:
            raise NoServer("no server running on %s" % path) from None
    _start_server(server)
    try:
        return Connection.connect(path)
    except OSError as e:
        raise NoServer("the server did not start on %s (%s)" % (path, e.strerror or e)) from None


def _make_app(readonly=False, transport=None):
    from conmux.client_app import ClientApp
    return ClientApp(readonly=readonly, transport=transport)


def _print(msg):
    if msg:
        print(msg, file=sys.stderr)


def run(server, session=None, readonly=False, new=None, app=None, status_rows=None):
    """Connect, handshake and run the app until detach, server loss or
    quit; returns the exit status. ``new``: the args of the ``new``
    command (the server is started when needed). ``status_rows``: 0 for a
    client without the status line (None: the usual one)."""
    from conmux.client_app import STATUS_ROWS
    from conmux.client_conn import ServerGone
    from conmux.client_x7c import CLIENT_CAPS
    from conmux import desk_link
    link_fd = desk_link.claim()     # in a window of conmux desk: the line from its menus
    try:
        conn = _connect(server, start=new is not None)
    except NoServer as e:
        _print("conmux: %s" % e)
        return 1
    app = app or _make_app(readonly)
    if link_fd is not None:
        app.desk_link = desk_link.ClientLink(app, link_fd)
    if status_rows is None:
        status_rows = STATUS_ROWS
    app.set_status_rows(status_rows)
    try:
        welcome = conn.handshake(size=app.client_size(), session=session, readonly=readonly,
                                 new=new is not None, status_rows=status_rows,
                                 caps=P.CAP_FS | P.CAP_JOBS | CLIENT_CAPS)
    except P.Refused as e:
        conn.close()
        _print("conmux: %s" % e.message)
        return 1
    except (ServerGone, P.ProtocolError) as e:
        conn.close()
        _print("conmux: %s" % (getattr(e, "reason", None) or e))
        return 1
    if new is None and not welcome.get("session"):
        conn.close()
        _print("conmux: no sessions")
        return 1
    app.conn = conn
    if new is not None:
        app.startup = ("new", new)
    status = app.run_client()
    _print(app.exit_message)
    return status


def new_session(server, session, force, layout=None, attach_or_restore=False):
    """Create session *session* (None: next free name) on *server*, starting it if needed, and attach.
    *layout*: the name of a layout file whose windows the session gets (X7.2); an invalid
    file is reported and nothing is started."""
    args = P.spawn_args(name=session) if session else P.spawn_args()
    if attach_or_restore:
        args["attach"] = True
    if layout:
        from conmux import layouts
        try:
            args["layout"], _specs = layouts.load_file(layout)
        except layouts.LayoutError as e:
            _print("conmux: %s" % e)
            return 1
    return run(server, new=args)


def attach(server, target, readonly, force, ssh=None, ssh_opts=(), no_status=False):
    """Attach to session *target* (None: the last one) on *server*; return the exit status.
    With *ssh* (``[user@]host``, X7.13) the server is the one on that machine, reached through
    ``ssh host conmux proxy`` (``conmux.sshlink``); *ssh_opts* are extra options for ssh.
    *no_status*: no status line (local servers only; the command line refuses it with *ssh*)."""
    if ssh:
        from conmux import sshlink
        return sshlink.attach(server, target, readonly, ssh, ssh_opts)
    return run(server, session=target, readonly=readonly, status_rows=0 if no_status else None)
