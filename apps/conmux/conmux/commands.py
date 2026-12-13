"""The commands a client sends in COMMAND, answered with REPLY.

Each ``cmd_<name>(client, args)`` returns the REPLY result (a dict) or raises
``CmdError(code, message)`` with a protocol error code (``bad-args``,
``no-such-session``, ``no-such-window``, ``no-such-pane``, ``failed`` ...).
Targets default to the client's context: its session, that session's
active window, that window's active pane; a control client (no session)
gets the most recently used session. ``apps/conmux/docs/protocol.md``
("Commands") lists the arguments and results.

A mixin of ``conmux.core.Server``; it holds no state of its own.
"""
import os
import re

from conmux import layout
from conmux import paths
from conmux.proto import E_DETACHED as _E_DETACHED

__all__ = ["Commands", "CmdError", "Deferred"]

_DIRS = ("left", "right", "up", "down")
_WNAME = re.compile(r"\A[^\x00-\x1f\x7f]{1,64}\Z")
#: a theme key the ``theme`` session option takes (the client looks it up)
_THEME = re.compile(r"\A[A-Za-z0-9_.-]{1,64}\Z")


class CmdError(Exception):
    """A command failed: ``code`` is a REPLY error code of the protocol."""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


class Deferred(object):
    """A command result that comes later (the worker writes a file first).
    A handler returns it; the server binds it to the request; ``done`` or
    ``fail`` sends the REPLY then, on the loop thread."""

    def __init__(self):
        self._to = None
        self._res = None

    def bind(self, srv, c, req):
        self._to = (srv, c, req)
        if self._res is not None:
            self._send()

    def done(self, result):
        self._res = (True, result or {})
        if self._to is not None:
            self._send()

    def fail(self, code, message):
        self._res = (False, {"error": code, "message": message})
        if self._to is not None:
            self._send()

    def _send(self):
        srv, c, req = self._to
        ok, res = self._res
        self._to = None
        srv.reply(c, req, ok, res)


def _int(args, key, default=None, lo=None, hi=None):
    v = args.get(key, default)
    if v is None:
        return None
    if type(v) is not int or (lo is not None and v < lo) or (hi is not None and v > hi):
        raise CmdError("bad-args", "%s must be an integer%s" % (
            key, "" if lo is None else " from %d" % lo))
    return v


def _bool(args, key, default=None):
    v = args.get(key, default)
    if v is not None and not isinstance(v, bool):
        raise CmdError("bad-args", "%s must be true or false" % key)
    return v


def _argv(args):
    cmd = args.get("command")
    if cmd is None:
        return None
    if (not isinstance(cmd, list) or not cmd or len(cmd) > 256
            or not all(isinstance(a, str) and "\0" not in a for a in cmd)):
        raise CmdError("bad-args", "command must be a list of strings")
    return cmd


class Commands(object):
    """Command handlers (mixed into the server)."""

    def command_table(self):
        t = {}
        for name in dir(self):
            if name.startswith("cmd_"):
                t[name[4:].replace("_", "-")] = getattr(self, name)
        t["ls"] = self.cmd_list_sessions
        return t

    # ---- targets ---------------------------------------------------------------------
    def _session(self, c, args, key="target"):
        t = args.get(key)
        if t is not None:
            if not isinstance(t, (str, int)) or isinstance(t, bool):
                raise CmdError("bad-args", "%s must be a session name or id" % key)
            s = self.find_session(t)
            if s is None:
                raise CmdError("no-such-session", "no session %r" % (t,))
            return s
        if c.session is not None:
            return c.session
        s = self.recent_session()
        if s is None:
            raise CmdError("no-such-session", "no sessions")
        return s

    def _window(self, c, args):
        wid = _int(args, "window", lo=1)
        if wid is not None:
            w = self.find_window(wid)
            if w is None:
                raise CmdError("no-such-window", "no window %d" % wid)
            return w
        s = self._session(c, args, "session")
        if s.active is None:
            raise CmdError("no-such-window", "session has no window")
        return s.active

    def _pane(self, c, args):
        pid = _int(args, "pane", lo=1)
        if pid is not None:
            p = self.find_pane(pid)
            if p is None:
                raise CmdError("no-such-pane", "no pane %d" % pid)
            return p
        w = self._window(c, args)
        p = w.panes.get(w.active)
        if p is None:
            raise CmdError("no-such-pane", "window has no active pane")
        return p

    def _spawn_args(self, args):
        return _argv(args), args.get("env", []), args.get("cwd")

    def _focus(self, c, s):
        """After a command that created or chose something, an attach
        client shows that session."""
        if c.mode == "attach" and c.session is not s and not c.closing:
            self.attach(c, s)

    # ---- creating --------------------------------------------------------------------
    def cmd_new(self, c, args):
        """``new {cwd, env, name?, size?: [cols, rows], command?: [argv]}``
        -> ``{session, name, window, pane}``. An attach client moves to
        the new session."""
        name = args.get("name")
        if name is not None:
            try:
                paths.valid_name(name)
            except paths.PathError as e:
                raise CmdError("bad-args", str(e))
        size = args.get("size")
        if size is not None:
            if (not isinstance(size, list) or len(size) != 2
                    or not all(type(v) is int and 1 <= v <= 4096 for v in size)):
                raise CmdError("bad-args", "size must be [cols, rows]")
            size = (size[0], size[1])
        elif c.size:
            size = self.area(c)
        else:
            size = (80, 23)
        if args.get("layout") is not None or args.get("attach"):
            return self.new_extended(c, args, name, size)       # X7.2, X7.3
        argv, env, cwd = self._spawn_args(args)
        s = self.create_session(name, size, argv, env, cwd)
        w = s.active
        self._focus(c, s)
        return {"session": s.id, "name": s.name, "window": w.id, "pane": w.active}

    def cmd_new_window(self, c, args):
        """``new-window {cwd, env, session?, name?, command?}`` -> ``{window, pane, index}``."""
        s = self._session(c, args, "session")
        name = args.get("name")
        if name is not None and (not isinstance(name, str) or not _WNAME.match(name)):
            raise CmdError("bad-args", "bad window name")
        argv, env, cwd = self._spawn_args(args)
        w = self.create_window(s, argv, env, cwd, name)
        self.touch(s)
        self.send_layout(s)
        self._focus(c, s)
        return {"window": w.id, "pane": w.active, "index": w.index}

    def cmd_split(self, c, args):
        """``split {cwd, env, pane?, dir?: "h"|"v", ratio?, before?, command?}``
        -> ``{pane, window}``. ``"h"`` puts the new pane right of the old
        one, ``"v"`` (default) below; ``ratio`` is the new pane's share."""
        p = self._pane(c, args)
        d = args.get("dir", "v")
        if d not in ("h", "v"):
            raise CmdError("bad-args", "dir must be 'h' or 'v'")
        ratio = args.get("ratio", 0.5)
        if type(ratio) not in (int, float) or not 0.05 <= ratio <= 0.95:
            raise CmdError("bad-args", "ratio must be between 0.05 and 0.95")
        before = bool(_bool(args, "before", False))
        argv, env, cwd = self._spawn_args(args)
        new = self.split_pane(p, d, ratio, before, argv, env, cwd)
        self.touch(new.window.session)
        return {"pane": new.id, "window": new.window.id}

    # ---- killing ---------------------------------------------------------------------
    def cmd_kill_pane(self, c, args):
        """``kill-pane {pane?}``."""
        self.kill_pane(self._pane(c, args))
        return {}

    def cmd_kill_window(self, c, args):
        """``kill-window {window?}``."""
        self.remove_window(self._window(c, args))
        return {}

    def cmd_kill_session(self, c, args):
        """``kill-session {target?}`` (name or id; default: the client's or
        the most recent session)."""
        s = self._session(c, args)
        self.remove_session(s, "was killed")
        return {"session": s.id, "name": s.name}

    def cmd_kill_server(self, c, args):
        """``kill-server {}``: replies, then the server exits."""
        self.reply_then(c, self.shutdown)
        return {}

    # ---- choosing --------------------------------------------------------------------
    def cmd_select_pane(self, c, args):
        """``select-pane {pane}`` or ``{dir: left|right|up|down}`` or
        ``{last: true}`` -> ``{pane}``."""
        d = args.get("dir")
        if d is not None:
            if d not in _DIRS:
                raise CmdError("bad-args", "dir must be one of %s" % ", ".join(_DIRS))
            w = self._window(c, args)
            s = w.session
            if w.zoomed:
                return {"pane": w.active}
            target = layout.neighbour(w.tree, (0, 0) + tuple(s.size), w.active, d)
            if target is None:
                return {"pane": w.active}
            p = w.panes[target]
        elif _bool(args, "last"):
            w = self._window(c, args)
            if w.last not in w.panes:
                raise CmdError("no-such-pane", "no previous pane")
            p = w.panes[w.last]
        else:
            p = self._pane(c, args)
        w = p.window
        s = w.session
        if w.zoomed and w.zoomed != p.id:
            w.zoomed = 0
            self.size_panes(w)
        w.select(p.id)
        s.select(w)
        self.touch(s)
        self.send_layout(s)
        self._focus(c, s)
        return {"pane": p.id}

    def cmd_select_window(self, c, args):
        """``select-window {window}`` | ``{index}`` | ``{delta: +-n}`` |
        ``{last: true}`` -> ``{window, index}``."""
        if "window" in args:
            w = self._window(c, args)
        else:
            s = self._session(c, args, "session")
            if not s.windows:
                raise CmdError("no-such-window", "session has no window")
            idx = _int(args, "index", lo=0)
            delta = _int(args, "delta")
            if idx is not None:
                w = s.window_by_index(idx)
                if w is None:
                    raise CmdError("no-such-window", "no window %d" % idx)
            elif delta is not None:
                i = s.windows.index(s.active) if s.active in s.windows else 0
                w = s.windows[(i + delta) % len(s.windows)]
            elif _bool(args, "last"):
                w = s.last_window
                if w is None or w not in s.windows:
                    raise CmdError("no-such-window", "no previous window")
            else:
                raise CmdError("bad-args", "select-window needs window, index, delta or last")
        s = w.session
        s.select(w)
        self.touch(s)
        self.send_layout(s)
        self._focus(c, s)
        return {"window": w.id, "index": w.index}

    def cmd_attach_session(self, c, args):
        """``attach-session {target}``: an attach client moves there."""
        s = self._session(c, args)
        if c.mode != "attach":
            raise CmdError("failed", "a control client cannot attach")
        self.attach(c, s)
        return {"session": s.id, "name": s.name}

    def cmd_refresh_client(self, c, args):
        """``refresh-client {pane?}``: the asking client's next frame of that
        pane (default: every pane it sees) is a keyframe, sent at once. A
        client asks after it rejected a frame (its mirror is void)."""
        if "pane" in args:
            p = self._pane(c, args)
            c.panes.pop(p.id, None)
            pid = p.id
        else:
            c.panes.clear()
            pid = None
        c.want = True
        c.next_frame = 0.0
        self.reply_then(c, lambda: self.push(c) if not c.closing else None)
        return {"pane": pid}

    def cmd_detach_client(self, c, args):
        """``detach-client {client?}``: without ``client`` (or with the
        issuer's own id) the issuing connection is closed after the REPLY
        (the same as the DETACH message); another client gets ERROR
        ``E_DETACHED`` and is closed (it does not reconnect)."""
        cid = _int(args, "client", lo=1)
        if cid is None or cid == c.id:
            self.reply_then(c, lambda: self.close_client(c))
            return {}
        other = self.find_client(cid)
        if other is None:
            raise CmdError("failed", "no client %d" % cid)
        s = other.session
        self.close_client(other, _E_DETACHED, "detached by client %d%s" % (
            c.id, " (from session %s)" % s.name if s is not None else ""))
        return {"client": cid}

    def cmd_list_clients(self, c, args):
        """``list-clients {session?, all?}`` -> ``{clients: [{id, pid,
        session, size, readonly, active, mode, self}]}`` (every client
        with ``all``, else those on the target session)."""
        if _bool(args, "all"):
            s = None
        else:
            s = self._session(c, args, "session")
        out = []
        for o in sorted(self.clients.values(), key=lambda o: o.id):
            if not o.hello or o.closing or (s is not None and o.session is not s):
                continue
            os_ = o.session
            out.append({"id": o.id, "pid": o.pid, "mode": o.mode,
                        "session": os_.name if os_ is not None else None,
                        "size": list(o.size) if o.size else None,
                        "readonly": o.readonly,
                        "active": os_ is not None and os_.active_client is o,
                        "self": o is c})
        return {"clients": out}

    def find_client(self, cid):
        for o in self.clients.values():
            if o.id == cid and o.hello and not o.closing:
                return o
        return None

    # ---- shaping ---------------------------------------------------------------------
    def cmd_resize_pane(self, c, args):
        """``resize-pane {pane?, dx?, dy?}`` (grow by cells, negative
        shrinks) or ``{pane?, cols?, rows?}`` (absolute) or ``{pane?,
        move: left|right|up|down, amount?, level?}`` (move a border in that
        direction, tmux's ``resize-pane -L/-R/-U/-D``; ``level``: the split
        at that depth of the path to the pane, for a border drag) ->
        ``{size}``."""
        p = self._pane(c, args)
        w = p.window
        s = w.session
        if p.id in w.frect:                         # a floating pane (X7.1)
            return self.float_resize_pane(w, p, args)
        rect = (0, 0) + tuple(s.size)
        move = args.get("move")
        if move is not None:
            if move not in _DIRS:
                raise CmdError("bad-args", "move must be one of %s" % ", ".join(_DIRS))
            amount = _int(args, "amount", 1, lo=0, hi=4096)
            level = _int(args, "level", lo=0, hi=255)
            if w.zoomed:
                raise CmdError("failed", "the window is zoomed")
            try:
                tree = layout.move_border(w.tree, rect, p.id, move, amount, level)
            except ValueError as e:
                raise CmdError("bad-args", str(e))
            if tree != w.tree:
                w.tree = tree
                self.size_panes(w)
                self.send_layout(s)
            r = layout.place(w.tree, rect)[p.id]
            return {"pane": p.id, "size": [r[2], r[3]]}
        r = layout.place(w.tree, rect)[p.id]
        dx = _int(args, "dx", 0)
        dy = _int(args, "dy", 0)
        cols = _int(args, "cols", lo=1)
        rows = _int(args, "rows", lo=1)
        if cols is not None:
            dx = cols - r[2]
        if rows is not None:
            dy = rows - r[3]
        if dx or dy:
            w.tree = layout.resize(w.tree, rect, p.id, dx, dy)
            self.size_panes(w)
            self.send_layout(s)
        r = layout.place(w.tree, rect)[p.id]
        return {"pane": p.id, "size": [r[2], r[3]]}

    def cmd_zoom_pane(self, c, args):
        """``zoom-pane {pane?, on?}`` (toggle when ``on`` is missing) -> ``{zoomed}``."""
        p = self._pane(c, args)
        w = p.window
        on = _bool(args, "on")
        if p.id in w.frect:
            raise CmdError("failed", "a floating pane cannot be zoomed: sink it first")
        if on is None:
            on = w.zoomed != p.id
        if on and len(w.panes) > 1:
            w.zoomed = p.id
            w.select(p.id)
        elif not on and w.zoomed:
            w.zoomed = 0
        self.size_panes(w)
        self.send_layout(w.session)
        return {"zoomed": w.zoomed}

    def cmd_rename_session(self, c, args):
        """``rename-session {name, target?}``."""
        s = self._session(c, args)
        name = args.get("name")
        try:
            paths.valid_name(name)
        except paths.PathError as e:
            raise CmdError("bad-args", str(e))
        other = self.find_session(name)
        if other is not None and other is not s:
            raise CmdError("failed", "session %r exists" % name)
        s.name = name
        self.send_layout(s)
        return {"session": s.id, "name": name}

    def cmd_rename_window(self, c, args):
        """``rename-window {name, window?}``."""
        w = self._window(c, args)
        name = args.get("name")
        if not isinstance(name, str) or not _WNAME.match(name):
            raise CmdError("bad-args", "bad window name")
        w.name = name
        self.send_layout(w.session)
        return {"window": w.id, "name": name}

    def cmd_set_option(self, c, args):
        """``set-option {name: "remain-on-exit", value: bool, session?}``;
        ``{name: "theme", value: KEY | null, session?}``: the session's
        theme (a console_ui theme key, which the clients look up; null: the
        clients' default), sent in LAYOUT ``session.theme``; server-wide:
        ``always-record`` (false, "diff", "stream"), ``flight-recorder``
        (bool), ``flight-recorder-size`` (bytes)."""
        name = args.get("name")
        if name in _SERVER_OPTIONS:
            return self._server_option(name, args.get("value"))
        s = self._session(c, args, "session")
        if name == "theme":
            v = args.get("value")
            if v is None:
                s.options.pop("theme", None)
            elif isinstance(v, str) and _THEME.match(v):
                s.options["theme"] = v
            else:
                raise CmdError("bad-args", "value must be a theme key (A-Z a-z 0-9 _ . -, "
                                           "1 to 64 characters) or null")
            self.send_layout(s)
            return {"name": name, "value": v}
        if name != "remain-on-exit":
            raise CmdError("bad-args", "unknown option %r" % (name,))
        v = _bool(args, "value")
        if v is None:
            raise CmdError("bad-args", "value must be true or false")
        s.options[name] = v
        return {"name": name, "value": v}

    def _server_option(self, name, v):
        rec = self.rec
        if name == "always-record":
            if v is False or v is None:
                v = None
            elif v is True:
                v = "diff"
            elif v not in ("diff", "stream"):
                raise CmdError("bad-args", "value must be false, \"diff\" or \"stream\"")
            rec.always = v
            return {"name": name, "value": v or False}
        if name == "flight-recorder":
            if not isinstance(v, bool):
                raise CmdError("bad-args", "value must be true or false")
            rec.ring_on = v
            for p in list(self.ps.panes.values()):
                if p.window is None:
                    continue
                if v:
                    rec.ring_start(p)
                else:
                    rec.ring_stop(p)
            return {"name": name, "value": v}
        if type(v) is not int or not rec_min_ring() <= v <= 1 << 30:
            raise CmdError("bad-args", "value must be bytes from %d" % rec_min_ring())
        rec.ring_size = v
        return {"name": name, "value": v}

    # ---- recording (X6) ----------------------------------------------------------------
    def _rec_mode(self, args):
        mode = args.get("mode", "diff")
        if mode not in ("diff", "stream"):
            raise CmdError("bad-args", "mode must be \"diff\" or \"stream\"")
        return mode

    def _abs_path(self, args, key="path"):
        path = args.get(key)
        if path is None:
            return None
        if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
            raise CmdError("bad-args", "%s must be an absolute path" % key)
        return path

    def cmd_record_start(self, c, args):
        """``record-start {pane?, session?, mode?: "diff"|"stream", path?,
        input?: bool}`` -> ``{recordings: [{pane, path, mode, input, ...}]}``.
        With ``session`` (and no ``pane``) every pane of the session is
        recorded, panes created later too; ``path`` is then a directory."""
        mode = self._rec_mode(args)
        inp = bool(_bool(args, "input", False))
        path = self._abs_path(args)
        out = []
        try:
            if "session" in args and "pane" not in args:
                s = self._session(c, args, "session")
                if path is not None and not os.path.isdir(path):
                    raise CmdError("bad-args", "path must be a directory for a session")
                s.options["record"] = {"mode": mode, "input": inp, "dir": path}
                for p in sorted(s.panes(), key=lambda x: x.id):
                    if not self.rec.recording(p):
                        out.append(self.rec.file_info(p.id, self.rec.start(p, mode, None, inp, path)))
            else:
                p = self._pane(c, args)
                s = p.window.session
                out.append(self.rec.file_info(p.id, self.rec.start(p, mode, path, inp)))
        except OSError as e:
            raise CmdError("failed", "cannot record: %s" % (e.strerror or e))
        self.send_layout(s)
        return {"recordings": out}

    def cmd_record_stop(self, c, args):
        """``record-stop {pane?, session?}`` -> ``{stopped: [{pane, path,
        mode, bytes, records, lost}]}``, sent once the files are complete."""
        if "session" in args and "pane" not in args:
            s = self._session(c, args, "session")
            s.options.pop("record", None)
            panes = sorted(s.panes(), key=lambda x: x.id)
        else:
            p = self._pane(c, args)
            s = p.window.session
            panes = [p]
        d = Deferred()
        out = []
        left = [0]

        def one(infos):
            out.extend(infos)
            left[0] -= 1
            if not left[0]:
                d.done({"stopped": sorted(out, key=lambda i: i["pane"])})
        for p in panes:
            if self.rec.recording(p):
                left[0] += 1
        if not left[0]:
            return {"stopped": []}
        for p in panes:
            if self.rec.recording(p):
                self.rec.stop(p, one)
        self.send_layout(s)
        return d

    def cmd_record_status(self, c, args):
        """``record-status {pane?}`` -> ``{pane, recordings, ring, records,
        echo_off}``."""
        return self.rec.pane_status(self._pane(c, args))

    def cmd_record_mark(self, c, args):
        """``record-mark {pane?, text?}``: a user bookmark (MARK ``U``) in
        the pane's recordings and flight recorder."""
        p = self._pane(c, args)
        text = args.get("text", "")
        if not isinstance(text, str) or len(text) > 256:
            raise CmdError("bad-args", "text must be a string of at most 256 characters")
        tap = self.rec.taps.get(p.id)
        if tap is None:
            raise CmdError("failed", "pane %d is not recorded" % p.id)
        tap.mark("U", p.vt.top + p.vt.cy, text, self.loop.clock())
        return {"pane": p.id}

    def cmd_flight_recorder(self, c, args):
        """``flight-recorder {pane?, on: bool, size?}`` -> ``{pane, ring}``."""
        p = self._pane(c, args)
        on = _bool(args, "on")
        if on is None:
            raise CmdError("bad-args", "on must be true or false")
        size = _int(args, "size", lo=rec_min_ring(), hi=1 << 30)
        if not on or (size is not None and p.id in self.rec.rings):
            self.rec.ring_stop(p)
        if on:
            self.rec.ring_start(p, size)
        return {"pane": p.id, "ring": self.rec.pane_status(p)["ring"]}

    def _save(self, c, args, sub, what):
        p = self._pane(c, args)
        minutes = args.get("minutes")
        if minutes is not None and (type(minutes) not in (int, float) or minutes <= 0):
            raise CmdError("bad-args", "minutes must be a positive number")
        path = self._abs_path(args) if sub == "recordings" else None
        d = Deferred()

        def done(info, exc):
            if exc is not None:
                d.fail("failed", "save failed: %s" % exc)
            else:
                d.done(info)
        try:
            self.rec.save_replay(p, path, minutes, done, what=what, sub=sub)
        except ValueError as e:
            raise CmdError("failed", str(e))
        except OSError as e:
            raise CmdError("failed", "cannot save: %s" % (e.strerror or e))
        return d

    def cmd_save_replay(self, c, args):
        """``save-replay {pane?, minutes?, path?}`` -> ``{pane, path, bytes}``
        once the file is written: the flight recorder (or its last
        ``minutes``) as a diff ``.cmrec``."""
        return self._save(c, args, "recordings", "-replay")

    def cmd_rewind_open(self, c, args):
        """``rewind-open {pane?}`` -> ``{pane, path, bytes}``: the flight
        recorder saved to a file in ``<state>/rewind`` that the client plays
        (``player.ReplaySource``) while the pane runs on;
        ``rewind-close {path}`` deletes it."""
        return self._save(c, args, "rewind", "-rewind")

    def cmd_rewind_close(self, c, args):
        """``rewind-close {path}``: delete a file ``rewind-open`` made."""
        path = self._abs_path(args)
        base = self.state_dir
        if path is None or base is None:
            raise CmdError("bad-args", "path must be a rewind file")
        d = os.path.join(base, "rewind")
        if (os.path.dirname(path) != d or not os.path.basename(path).startswith(self.name + "-")
                or not path.endswith(".cmrec")):
            raise CmdError("bad-args", "path must be a rewind file")
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            raise CmdError("failed", str(e))
        return {"path": path}

    # ---- reading ---------------------------------------------------------------------
    def cmd_list_sessions(self, c, args):
        """``list-sessions`` / ``ls`` -> ``{sessions: [{id, name, windows,
        attached, created, theme?}]}`` (``theme``: the session option, when
        set)."""
        return {"sessions": [self.session_info(s) for s in
                             sorted(self.sessions, key=lambda s: s.id)]}

    def session_info(self, s):
        out = {"id": s.id, "name": s.name, "windows": len(s.windows),
               "attached": len(s.clients), "created": int(s.created)}
        theme = s.options.get("theme")
        if theme:
            out["theme"] = theme
        return out

    def cmd_copy_range(self, c, args):
        """``copy-range {pane?, line0, col0?, line1, col1?, lines?}`` ->
        ``{pane, text, bytes}``: the text of a copy-mode selection, by
        absolute line numbers over the whole history and the screen;
        ``col1`` excluded (missing: to the end of the row); soft-wrapped
        rows joined, trailing blanks dropped; ``lines``: whole logical
        lines. Error ``too-large`` past 1 MiB. Read-only clients may run
        it (it reads what SCROLLBACK_REQ reads)."""
        from conmux import scrollback
        p = self._pane(c, args)
        if c.session is not None and p.window is not None and p.window.session is not c.session:
            raise CmdError("no-such-pane", "no pane %d" % p.id)
        line0 = _int(args, "line0", lo=0)
        line1 = _int(args, "line1", lo=0)
        if line0 is None or line1 is None:
            raise CmdError("bad-args", "line0 and line1 are required")
        col0 = _int(args, "col0", 0, lo=0, hi=1 << 20)
        col1 = _int(args, "col1", lo=0, hi=1 << 20)
        whole = bool(_bool(args, "lines", False))
        try:
            text = scrollback.text_range(p, line0, col0, line1, col1, lines=whole)
        except scrollback.TooLarge as e:
            raise CmdError("too-large", "copy-range: %s" % e)
        return {"pane": p.id, "text": text, "bytes": len(text.encode("utf-8", "surrogatepass"))}

    def cmd_stats(self, c, args):
        """``stats {}`` -> server counters."""
        import time
        out = {"pid": os.getpid(), "passes": self.loop.passes,
               "timers": self.loop.timers(), "clients": len(self.clients),
               "rss_kb": _rss_kb(), "uptime": round(time.time() - self.started, 3),
               "errors": self.loop.errors, "ui_modules": _ui_modules(),
               "sessions": len(self.sessions),
               "panes": [p.info() for p in sorted(self.ps.panes.values(), key=lambda p: p.id)]}
        out.update(self.extra_stats())
        return out

    def extra_stats(self):
        return {}


_SERVER_OPTIONS = ("always-record", "flight-recorder", "flight-recorder-size")


def rec_min_ring():
    from conmux.recorder import MIN_RING
    return MIN_RING


def _rss_kb():
    from conmux.core import rss_kb
    return rss_kb()


def _ui_modules():
    from conmux.core import ui_modules
    return ui_modules()
