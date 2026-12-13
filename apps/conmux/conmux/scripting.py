"""The command line of scripting (X7.9): ``send-keys``, ``capture-pane``,
``list-panes``, ``list-windows``, ``list-sessions`` and the JSON control
mode ``conmux control``. Imports no UI module and none of the server's
(it talks to a running server through ``conmux.control``); the server's half
is ``conmux.scriptsrv``.

Output rules. Pane text, titles and names are data: text output goes through
``safe.visible`` (control characters become visible stand-ins, so a pane
cannot write escape sequences into the caller's terminal) and JSON output
through ``safe.dumps`` (ASCII, valid for any input). The one exception is
``capture-pane --ansi``: the text then holds SGR sequences (colours and
attributes) and nothing else; anything else is made visible here again.

Targets are tmux's ``session:window.pane`` (``conmux.scriptsrv`` lists the
forms). Inside a pane (``CONMUX`` and ``CONMUX_PANE`` set, for this
server) the default target is that pane.

Control mode: one JSON request per line on stdin::

    {"id": 7, "cmd": "capture-pane", "args": {"pane": "main:0.1", "start": -50}}

one JSON line per answer on stdout (``id`` is echoed, any JSON value)::

    {"id": 7, "ok": true, "result": {...}}
    {"id": 7, "ok": false, "error": "no-such-pane", "message": "..."}

and, after ``subscribe``, events without an ``id``::

    {"event": "output", "pane": 3, "lines": [[120, "text"], ...], "skipped": 0}
    {"event": "exit", "pane": 3, "status": 0}
    {"event": "layout", "session": 1, "name": "main", "windows": [...]}
    {"event": "bell", "pane": 3}
    {"event": "lost", "count": 12}          # events dropped: the reader was too slow
    {"event": "closed", "message": "..."}   # the server went; the last line

A line that is not a JSON object with a ``cmd`` is answered with ``error``
``bad-request`` and the mode goes on. At the end of stdin the pending
answers are still written, then the mode ends. ``--read-only`` opens the
connection read-only: the server then refuses every command that changes
something, as for any read-only client.
"""
import os
import select
import sys

from conmux import control
from conmux import paths
from conmux import proto
from conmux.control import Control, ControlError, NoServer
from conmux.safe import dumps, only_sgr, visible, write_text

__all__ = ["send_keys", "capture_pane", "list_panes", "list_windows", "list_sessions",
           "control_mode", "default_target", "search"]

#: longest request line control mode accepts
MAX_LINE = 4 << 20


def default_target(server, target):
    """``target``, else the pane this process runs in (when it is a pane of
    this server), else None."""
    if target:
        return target
    pane = os.environ.get("CONMUX_PANE", "")
    sock = os.environ.get("CONMUX")
    if pane.isdigit() and sock:
        try:
            if os.path.realpath(sock) == os.path.realpath(paths.socket_path(server)):
                return "%" + pane
        except paths.PathError:
            pass
    return None


def _pane_args(server, target, args):
    t = default_target(server, target)
    if t:
        args["pane"] = t
    return args


def send_keys(server, target, keys, literal=False):
    """``conmux send-keys [-t TARGET] [-l] KEY...``"""
    args = _pane_args(server, target, {"args": list(keys)})
    if literal:
        args["literal"] = True

    def go(c):
        c.command("send-keys", args)
        return 0
    return control._run(server, go)


def capture_pane(server, target, start=None, end=None, ansi=False, last_output=False):
    """``conmux capture-pane [-t TARGET] [-S START] [-E END] [--ansi]
    [--last-output]``: the text on stdout."""
    args = _pane_args(server, target, {})
    if start is not None:
        args["start"] = start
    if end is not None:
        args["end"] = end
    if ansi:
        args["ansi"] = True
    if last_output:
        args["last_output"] = True

    def go(c):
        res = c.command("capture-pane", args)
        if "text" not in res:
            text = "\n".join(res.get("lines", ()))
        else:
            text = res["text"]
        text = only_sgr(text) if ansi else visible(text, keep_newline=True)
        if text:
            write_text(sys.stdout, text + "\n")
        return 0
    return control._run(server, go)


def _session_part(target):
    if not target:
        return None
    return target.split(":", 1)[0] or None


def _fetch(server, name, args, key):
    """Run ``name`` and return its list under ``key``; None after an error
    (already reported)."""
    box = []

    def go(c):
        box.append(c.command(name, args).get(key, []))
        return 0
    return box[0] if control._run(server, go) == 0 and box else None


def list_panes(server, target, all_sessions, as_json, procs=False):
    """``conmux list-panes [-t SESSION] [-a] [--json] [--procs]``"""
    args = {}
    if all_sessions:
        args["all"] = True
    elif _session_part(target):
        args["session"] = _session_part(target)
    box = []

    def go(c):
        panes = c.command("list-panes", args).get("panes", [])
        if procs and panes:
            pargs = {"all": True} if all_sessions else {"session": panes[0]["session"]}
            trees = dict((x["pane"], x["procs"]) for x in c.command("pane-procs", pargs)["panes"])
            for p in panes:
                p["procs"] = trees.get(p["id"], [])
        box.append(panes)
        return 0
    if control._run(server, go) != 0:
        return 1
    panes = box[0]
    if as_json:
        write_text(sys.stdout, dumps(panes) + "\n")
        return 0
    out = []
    for p in panes:
        flags = (" (active)" if p.get("active") else "") + (" (dead)" if p.get("dead") else "")
        out.append("%s:%s.%s %%%s [%dx%d] pid %s %s%s\n" % (
            visible(str(p.get("session_name"))), p.get("window_index"), p.get("pane_index"),
            p.get("id"), p["size"][0], p["size"][1], p.get("pid"),
            '"%s"' % visible(p.get("title", "")), flags))
        for q in p.get("procs", ()):
            out.append("    %s%s %s\n" % ("  " * q.get("depth", 0), q.get("pid"),
                                          visible(q.get("cmdline") or q.get("name", ""))))
    write_text(sys.stdout, "".join(out))
    return 0


def list_windows(server, target, all_sessions, as_json):
    """``conmux list-windows [-t SESSION] [-a] [--json]``"""
    args = {}
    if all_sessions:
        args["all"] = True
    elif _session_part(target):
        args["session"] = _session_part(target)
    wins = _fetch(server, "list-windows", args, "windows")
    if wins is None:
        return 1
    if as_json:
        write_text(sys.stdout, dumps(wins) + "\n")
        return 0
    out = []
    for w in wins:
        out.append("%s:%s: %s (%d pane%s)%s\n" % (
            visible(str(w.get("session_name"))), w.get("index"), visible(w.get("name", "")),
            len(w.get("panes", ())), "" if len(w.get("panes", ())) == 1 else "s",
            " (active)" if w.get("active") else ""))
    write_text(sys.stdout, "".join(out))
    return 0


def list_sessions(server, as_json):
    """``conmux list-sessions [--json]`` (``conmux ls --json``)."""
    if not as_json:
        return control.list_sessions(server)
    sessions = _fetch(server, "list-sessions", {}, "sessions")
    if sessions is None:
        return 1
    write_text(sys.stdout, dumps(sessions) + "\n")
    return 0


def search(server, pattern, as_json, literal=False, icase=False, recordings=False, session=None,
           limit=200, budget=5.0):
    """``conmux search PATTERN [-F] [-i] [--recordings] [-t SESSION] [--max N]
    [--budget SECS] [--json]``: one line per hit, newest first, ``session:window.pane
    %ID line N: text``; ``--json`` the whole answer of ``search-all``. The
    search stops at ``--max`` results or ``--budget`` seconds (said on stderr)."""
    args = {"pattern": pattern, "regex": not literal, "icase": bool(icase), "max": limit,
            "budget": budget}
    if recordings:
        args["recordings"] = True
    if session:
        args["session"] = _session_part(session)

    def go(c):
        c.sock.settimeout(budget + 15.0)
        res = c.command("search-all", args)
        if as_json:
            write_text(sys.stdout, dumps(res) + "\n")
        else:
            out = []
            for r in res.get("results", ()):
                out.append("%s:%s.%s %%%s line %d: %s\n" % (
                    visible(str(r.get("session_name"))), r.get("window_index"),
                    r.get("pane_index"), r.get("pane"), r["line"], visible(r.get("text", ""))))
            for r in res.get("recordings", ()):
                out.append("recording %s line %d: %s\n" % (
                    visible(r.get("recording", "")), r["line"], visible(r.get("text", ""))))
            if out:
                write_text(sys.stdout, "".join(out))
        if res.get("truncated"):
            sys.stderr.write("conmux: stopped at %d results (--max)\n" % limit)
        if res.get("timed_out"):
            sys.stderr.write("conmux: stopped after %.1f s (--budget); %d lines read\n" % (
                res.get("elapsed", 0.0), res.get("scanned_lines", 0)))
        return 0
    return control._run(server, go)


# ---- control mode ---------------------------------------------------------------------

def _out(obj):
    write_text(sys.stdout, dumps(obj) + "\n")


def _bad(rid, message):
    obj = {"ok": False, "error": "bad-request", "message": message}
    if rid is not None:
        obj["id"] = rid
    return obj


def control_mode(server, read_only=False, stdin_fd=0):
    """``conmux control [--read-only]``: see the module text."""
    try:
        path = paths.socket_path(server)
        ctl = Control(path, caps=proto.CAP_EXT, readonly=read_only)
    except NoServer:
        sys.stderr.write("conmux: no server running on %s\n" % path)
        return 1
    except ControlError as e:
        sys.stderr.write("conmux: %s\n" % visible(e.message or e.code))
        return 1
    except OSError as e:
        sys.stderr.write("conmux: %s\n" % (e.strerror or e))
        return 1
    try:
        return _control_loop(ctl, stdin_fd)
    finally:
        ctl.close()


def _control_loop(ctl, stdin_fd):
    sock = ctl.sock
    waiting = {}                        # our request number -> the caller's id (None: none)
    buf = b""
    eof = False
    status = 0
    fds = [sock.fileno(), stdin_fd]
    while True:
        if eof and not waiting:
            return status
        want = [sock.fileno()] if eof else fds
        try:
            ready, _w, _x = select.select(want, [], [])
        except InterruptedError:
            continue
        if stdin_fd in ready and not eof:
            try:
                data = os.read(stdin_fd, 1 << 16)
            except OSError:
                data = b""
            if not data:
                eof = True
                if buf.strip():
                    _request(ctl, waiting, buf)
                buf = b""
            else:
                buf += data
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line, buf = buf[:nl], buf[nl + 1:]
                    if line.strip():
                        _request(ctl, waiting, line)
                if len(buf) > MAX_LINE:
                    _out(_bad(None, "request line over %d MiB" % (MAX_LINE >> 20)))
                    return 1
        if sock.fileno() in ready:
            try:
                for mtype, payload in ctl.reader.read():
                    done = _server_message(mtype, bytes(payload), waiting)
                    if done:
                        return status
            except (OSError, proto.ProtocolError) as e:
                _out({"event": "closed", "message": "connection lost: %s" % e})
                return 1
            if ctl.reader.eof:
                _out({"event": "closed", "message": "the server closed the connection"})
                return 0 if not waiting else 1


def _request(ctl, waiting, line):
    """Handle one request line."""
    import json
    rid = None
    try:
        req = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        _out(_bad(None, "not JSON: %s" % e))
        return
    if not isinstance(req, dict) or not isinstance(req.get("cmd"), str):
        _out(_bad(None, 'a request is a JSON object with a "cmd" string'))
        return
    rid = req.get("id")
    args = req.get("args", {})
    if not isinstance(args, dict):
        _out(_bad(rid, "args must be an object"))
        return
    ctl._req += 1
    n = ctl._req
    try:
        payload = proto.encode_command(n, req["cmd"], args)
    except proto.ProtocolError as e:
        _out(_bad(rid, str(e)))
        return
    waiting[n] = rid
    ctl._send(proto.COMMAND, payload)


def _server_message(mtype, payload, waiting):
    """Write what a message from the server means; True when the mode ends."""
    if mtype == proto.REPLY:
        n, ok, result = proto.decode_reply(payload)
        if n not in waiting:
            return False
        rid = waiting.pop(n)
        obj = {}
        if rid is not None:
            obj["id"] = rid
        if ok:
            obj["ok"] = True
            obj["result"] = result
        else:
            obj["ok"] = False
            obj["error"] = result.get("error", "failed")
            obj["message"] = result.get("message", "")
        _out(obj)
    elif mtype == proto.EXT:
        import json
        name, body = proto.decode_ext(payload)
        if name == "event":
            try:
                _out(json.loads(bytes(body).decode("utf-8")))
            except (UnicodeDecodeError, ValueError):
                pass
    elif mtype == proto.ERROR:
        code, message, _d = proto.decode_error(payload)
        _out({"event": "closed", "message": message or "error %d" % code})
        return True
    return False
