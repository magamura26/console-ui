"""File-manager panes in the server (F3): a pane kind next to the PTY pane.

A file-manager pane (``FmPane``) sits in a window's layout tree like any
pane (split, close, zoom, resize, select work unchanged; ``list-panes`` and
LAYOUT name its ``kind`` "fm") but starts without a process. It holds the
pane's model (``conmux.fm_model``: both panels' directories, sort, view,
cursor, selection, which side is active, panels hidden or not), so that a
detach and a reattach from another client, or a second client, show the
same panels. The client draws the panels (``conmux.client_fm``) and sends
small patches (FM ``FM_SET``); every change goes to every client of the
session that speaks ``CAP_FS`` (FM_STATE).

F3.2, the companion shell. The pane's own shell is started on first use
(FM ``FM_SHELL``, or the first key typed on the command line under the
panels): it runs on the host under the pane's own id, so its output feeds
the pane's emulator and its frames, INPUT, resize and kill work as for any
pane; Ctrl+O on the client shows that emulator full size. When it exits the
pane stays (the next use starts a new one). The directory follows both ways:

* shell -> panel: an OSC 7 report from the shell when it sends them, else
  ``/proc/<pid>/cwd`` read once the shell's output has been quiet for
  ``QUIET_CWD`` after an Enter went to it (one timer armed by that Enter
  and moved by output, no polling) and only while the shell itself owns
  the terminal (``tpgid`` in ``/proc/<pid>/stat``); a new directory moves
  the active panel there (cursor on the directory left when it went up);
* panel -> shell: when a client moves the active panel (or switches the
  active side) the server types `` cd -- <path>`` + CR into the shell, only
  when its command line is known to be empty (``fm_model.LineTracker`` over
  every byte written to it) and the shell owns the terminal; otherwise the
  cd is owed and typed at the next quiet point with an empty line. The
  path is quoted by ``fm_model.cd_command`` in printable ASCII, so no name
  can inject a control character or a second command.

Imports no UI module (``console_ui.vt`` comes through ``model``).
"""
import os

from conmux import fm_model as M
from conmux import layout
from conmux import model
from conmux import proto
from conmux.commands import CmdError

__all__ = ["FmPane", "FmService", "QUIET_CWD"]

#: seconds the shell's output must be quiet after an Enter before its
#: working directory is read from /proc
QUIET_CWD = 0.15
#: what the window of a new file-manager pane is called
WINDOW_NAME = "files"


class FmPane(model.Pane):
    """A pane without a process until its companion shell starts; ``fm``
    is its model (a plain dict, ``fm_model``)."""

    kind = "fm"

    def __init__(self, pane_id, cols, rows, left, right=None, env=(), history=None,
                 on_reply=None, on_clipboard=None, on_spill=None):
        model.Pane.__init__(self, pane_id, cols, rows, [], history=history, on_reply=on_reply,
                            on_clipboard=on_clipboard, on_spill=on_spill)
        self.fm = M.new_model(left, right)
        self.rev = 0
        self.env = list(env)            # the creating client's variables, for the shell
        self.line = M.LineTracker()     # is the shell's command line empty?
        self.shell_kind = "posix"
        self.shell_cwd = None           # bytes: where the shell is, as last seen
        self.osc7 = ""                  # last OSC 7 report (once one came, /proc is not read)
        self.cwd_due = False            # an Enter went in: read the cwd when output is quiet
        self.cwd_timer = None
        self.cd_sent = None             # bytes: the path of a cd we typed, not yet seen
        self.cd_owed = False            # the panel moved while the line was busy
        self.vt.title = WINDOW_NAME

    def info(self):
        d = model.Pane.info(self)
        d["kind"] = self.kind
        return d


def _readlink(pid):
    try:
        return os.readlink(b"/proc/%d/cwd" % pid)
    except OSError:
        return None


def _foreground(pid):
    """True when the shell ``pid`` owns its terminal (no program runs in
    front of it): the terminal's foreground group (``tpgid``) is its own."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            st = f.read()
    except OSError:
        return False
    fields = st[st.rfind(b")") + 2:].split()
    try:
        return int(fields[5]) == pid
    except (IndexError, ValueError):
        return False


class FmService(object):
    """FM messages, the ``fm-new`` and ``fm-state`` commands and the
    companion shells of one server (``core.Server`` creates it)."""

    def __init__(self, srv):
        self.srv = srv
        self.ps = srv.ps
        self.loop = srv.loop
        srv.msg_handlers[proto.FM] = self.on_message
        srv.commands["fm-new"] = self.cmd_fm_new
        srv.commands["fm-state"] = self.cmd_fm_state
        srv.on_client_gone.append(self.client_gone)     # F7.8: a remote panel's link is the client's
        #: fn(pane, session, applied patch) after every change of a model (F6.1)
        self.on_change = None
        ps = self.ps
        # chain the pane set's hooks (the recorder holds some of them)
        self._next_exit, ps.on_exit = ps.on_exit, self._on_exit
        self._next_input, ps.on_input = ps.on_input, self._on_input
        self._next_output, ps.on_output = ps.on_output, self._on_output
        self._next_forget, ps.on_forget = ps.on_forget, self._on_forget

    # ---- panes -------------------------------------------------------------------
    def make_pane(self, cols, rows, left, right=None, env=()):
        ps = self.ps

        def make(pane_id):
            spill = ps.spill_factory(pane_id) if ps.spill_factory is not None else None
            p = FmPane(pane_id, cols, rows, left, right, env, history=ps.history,
                       on_reply=lambda data, i=pane_id: ps.host.write(i, data),
                       on_clipboard=(lambda sel, data, i=pane_id: ps._clipboard(i, sel, data)),
                       on_spill=spill.add if spill is not None else None)
            p.spill = spill
            return p
        return ps.register(make)

    def new_window(self, s, left, right=None, env=()):
        srv = self.srv
        cols, rows = s.size
        pane = self.make_pane(cols, rows, left, right, env)
        w = model.Window(srv.new_id("window"), s, s.free_index(), WINDOW_NAME)
        w.tree = layout.Leaf(pane.id)
        w.panes[pane.id] = pane
        w.active = pane.id
        pane.window = w
        srv.rec.pane_added(pane)
        s.windows.append(w)
        s.windows.sort(key=lambda x: x.index)
        s.select(w)
        srv.touch(s)
        srv.send_layout(s)
        return pane

    def split(self, pane, d, ratio, before, left, right=None, env=()):
        """Split ``pane`` (as ``split_pane`` does) with a file-manager pane."""
        srv = self.srv
        w = pane.window
        s = w.session
        rect = (0, 0) + tuple(s.size)
        if w.zoomed:
            w.zoomed = 0
        if not layout.can_split(w.tree, rect, pane.id, d):
            raise CmdError("failed", "pane too small to split")
        new_id = self.ps.peek_id()
        tree = layout.split(w.tree, pane.id, new_id, d, ratio, before)
        r = layout.place(tree, rect)[new_id]
        new = self.make_pane(max(1, r[2]), max(1, r[3]), left, right, env)
        assert new.id == new_id
        w.tree = tree
        w.panes[new.id] = new
        new.window = w
        srv.rec.pane_added(new)
        w.select(new.id)
        srv.size_panes(w)
        srv.touch(s)
        srv.send_layout(s)
        return new

    # ---- commands ----------------------------------------------------------------
    def _start_path(self, args, key):
        v = args.get(key)
        if v is None:
            return None
        if not isinstance(v, str):
            raise CmdError("bad-args", "%s must be an absolute path" % key)
        try:
            return M._path(v)
        except M.PatchError as e:
            raise CmdError("bad-args", "%s: %s" % (key, e))

    def cmd_fm_new(self, c, args):
        """``fm-new {cwd?, right?, env?, window?, session?, pane?, dir?, ratio?,
        before?}`` -> ``{pane, window}``: a file-manager pane, in a new window
        (``window: true``) or splitting ``pane`` (default: the active one;
        ``dir`` "h" right of it, default, or "v" below). Both panels start in
        ``cwd`` (default ``$HOME``), the right one in ``right`` when given."""
        srv = self.srv
        left = self._start_path(args, "cwd") or self.ps.base_env.get("HOME") or "/"
        right = self._start_path(args, "right")
        env = args.get("env", [])
        if not isinstance(env, list) or not all(isinstance(e, str) for e in env):
            raise CmdError("bad-args", "env must be a list of NAME=value strings")
        if args.get("window"):
            s = srv._session(c, args, "session")
            pane = self.new_window(s, left, right, env)
        else:
            p = srv._pane(c, args)
            d = args.get("dir", "h")
            if d not in ("h", "v"):
                raise CmdError("bad-args", "dir must be 'h' or 'v'")
            ratio = args.get("ratio", 0.5)
            if type(ratio) not in (int, float) or not 0.05 <= ratio <= 0.95:
                raise CmdError("bad-args", "ratio must be between 0.05 and 0.95")
            pane = self.split(p, d, ratio, bool(args.get("before", False)), left, right, env)
        srv._focus(c, pane.window.session)
        return {"pane": pane.id, "window": pane.window.id}

    def _fm_pane(self, c, args):
        p = self.srv._pane(c, args)
        if not isinstance(p, FmPane):
            raise CmdError("bad-args", "pane %d is not a file-manager pane" % p.id)
        return p

    def cmd_fm_state(self, c, args):
        """``fm-state {pane?}`` -> ``{pane, rev, model, shell: {pid, cwd,
        line_empty} or null}`` (tests, scripts)."""
        p = self._fm_pane(c, args)
        sh = None
        if p.pid:
            sh = {"pid": p.pid, "cwd": M.b2s(p.shell_cwd) if p.shell_cwd is not None else None,
                  "line_empty": p.line.empty, "kind": p.shell_kind}
        return {"pane": p.id, "rev": p.rev, "model": p.fm, "shell": sh}

    # ---- messages ----------------------------------------------------------------
    def _send(self, c, req, p, kind, origin, body):
        if c.caps & proto.CAP_FS:
            self.srv.send(c, proto.FM_STATE, proto.encode_fm_state(
                req, p.id, p.rev, kind, origin, body))

    def on_message(self, c, mtype, payload):
        srv = self.srv
        if not c.caps & proto.CAP_FS:
            srv.close_client(c, proto.E_PROTOCOL, "FM without CAP_FS")
            return
        req, pane_id, op, body = proto.decode_fm(payload)
        p = srv.find_pane(pane_id)
        if (not isinstance(p, FmPane) or c.session is None
                or p.window.session is not c.session):
            srv.send(c, proto.FM_STATE, proto.encode_fm_state(
                req, pane_id, 0, proto.FMS_GONE, 0,
                {"error": "no-such-pane", "message": "pane %d is no file-manager pane of "
                 "this session" % pane_id}))
            return
        if op == proto.FM_GET:
            self._send(c, req, p, proto.FMS_FULL, 0, p.fm)
            return
        if c.readonly:
            if op == proto.FM_SET:      # resync: a read-only client changes nothing
                self._send(c, req, p, proto.FMS_FULL, 0, p.fm)
            return
        if op == proto.FM_SET:
            before = self._active_path(p)
            try:
                self.apply(p, body, c.id, c, req)
            except M.PatchError as e:
                srv.send(c, proto.TOAST, proto.encode_toast(
                    "file manager: %s" % e, proto.TOAST_ERROR, p.id))
                self._send(c, req, p, proto.FMS_FULL, 0, p.fm)
                return
            if self._active_path(p) != before:
                self.panel_moved(p)
        elif op == proto.FM_SHELL:
            self.start_shell(p, c)
        elif op == proto.FM_INSERT:
            text = body.get("text")
            if isinstance(text, str) and text and "\0" not in text:
                self.insert(p, M.s2b(text), c)

    def apply(self, p, patch, origin=0, c=None, req=0):
        """Apply ``patch`` to ``p``'s model and send it to every client of
        the session (``req`` to ``c``, the client it came from)."""
        applied = M.apply_patch(p.fm, patch, server=origin == 0)
        p.rev += 1
        s = p.window.session if p.window is not None else None
        if s is not None:
            for cc in list(s.clients):
                self._send(cc, req if cc is c else 0, p, proto.FMS_PATCH, origin, applied)
            if self.on_change is not None:
                self.on_change(p, s, applied)       # F6.1: the snapshot
        return applied

    def _active_path(self, p):
        """The directory of the active panel (bytes) for the companion
        shell, or None while that panel shows another host (F7.8): the
        shell here never follows a path of there."""
        side = p.fm["sides"][p.fm["active"]]
        if side.get("remote") is not None:
            return None
        return M.s2b(side["path"])

    def client_gone(self, c):
        """A remote panel is held by the client whose connection it is
        (``remote.by``, F7.8): when that client goes nobody holds it, so a
        client that attaches later may reconnect it."""
        for p in list(self.ps.panes.values()):
            if not isinstance(p, FmPane) or p.window is None:
                continue
            for i, side in enumerate(p.fm["sides"]):
                r = side.get("remote")
                if r is not None and r.get("by") == c.id:
                    self.apply(p, {"sides": {str(i): {"remote": dict(r, by=0)}}})

    @staticmethod
    def _at(p, target):
        """Is the shell (as last seen) in ``target``? /proc names the
        resolved directory, the panel may show a path through a link."""
        cwd = p.shell_cwd
        return cwd is not None and (target == cwd or os.path.realpath(target) == cwd)

    # ---- the companion shell -----------------------------------------------------
    def start_shell(self, p, c=None):
        """Start the pane's own shell in the active panel's directory (no-op
        while one runs)."""
        if p.pid:
            return True
        ps = self.ps
        argv = [model.default_shell(ps.base_env), "-l"]
        cwd = self._active_path(p)
        for d in ([cwd] if cwd is not None else []) + [M.s2b(ps.base_env.get("HOME") or "/"), b"/"]:
            env = model.pane_env(ps.base_env, p.env, ps.sock_path, p.id, M.b2s(d))
            try:
                pid = ps.host.spawn(p.id, argv, p.cols, p.rows, env, d)
                break
            except OSError as e:
                err = e
        else:
            if c is not None:
                self.srv.send(c, proto.TOAST, proto.encode_toast(
                    "cannot start the shell: %s" % (err.strerror or err), proto.TOAST_ERROR, p.id))
            return False
        p.pid = pid
        p.argv = argv
        p.dead = False
        p.shell_kind = M.shell_kind(argv[0])
        p.line.reset()
        p.osc7 = ""
        p.cd_sent = None
        p.cd_owed = False
        p.shell_cwd = _readlink(pid) or d
        p.last_out = self.loop.clock()
        self.apply(p, {"shell": True})
        if cwd is not None and not self._at(p, cwd):
            p.cd_owed = True            # it could not start where the panel is
        return True

    def insert(self, p, data, c=None):
        """Type ``data`` (a name or a path) on the shell's command line as
        one quoted word and a space (Ctrl+Enter / Ctrl+F)."""
        if not p.pid and not self.start_shell(p, c):
            return
        w = M.shell_word(data, p.shell_kind)
        if w is None:
            if c is not None:
                self.srv.send(c, proto.TOAST, proto.encode_toast(
                    "this name cannot be typed for %s" % p.argv[0], proto.TOAST_WARN, p.id))
            return
        self.ps.write(p, w + b" ")

    def panel_moved(self, p):
        """After a client's patch: the shell follows the active panel when
        its command line is empty."""
        if not p.pid:
            return
        target = self._active_path(p)
        if target is None:
            p.cd_owed = False
            return
        if self._at(p, target):
            p.cd_owed = False
            return
        self._try_cd(p, target)

    def _try_cd(self, p, target):
        if not p.line.empty or not _foreground(p.pid):
            p.cd_owed = True
            return False
        cmd = M.cd_command(target, p.shell_kind)
        p.cd_owed = False
        if cmd is None:
            return False
        p.cd_sent = target
        p.shell_cwd = target
        self.ps.write(p, cmd)
        return True

    def _shell_at(self, p, cwd):
        """The shell is in ``cwd`` (OSC 7 or /proc): the active panel follows
        a change that was not our own ``cd``."""
        old, p.shell_cwd = p.shell_cwd, cwd
        sent, p.cd_sent = p.cd_sent, None
        if sent is not None and (cwd == sent or cwd == os.path.realpath(sent)):
            return                      # where our own cd sent it
        if cwd == old and sent is None:
            return
        p.cd_owed = False
        side = p.fm["active"]
        if p.fm["sides"][side].get("remote") is not None:
            return                      # the active panel shows another host
        cur = M.s2b(p.fm["sides"][side]["path"])
        if cwd == cur or os.path.realpath(cur) == cwd:
            return
        cursor = None
        if M.parent_of(cur) == cwd and cur != b"/":
            cursor = M.b2s(os.path.basename(cur.rstrip(b"/")))
        self.apply(p, {"sides": {str(side): {"path": M.b2s(cwd), "cursor": cursor,
                                             "sel": {}, "sel_all": False}}})

    def _arm(self, p, when):
        if p.cwd_timer is None:
            p.cwd_timer = self.loop.call_at(when, self._cwd_check, p)

    def _cwd_check(self, p):
        p.cwd_timer = None
        if not p.pid or self.ps.panes.get(p.id) is not p:
            return
        now = self.loop.clock()
        if now - p.last_out < QUIET_CWD:
            self._arm(p, p.last_out + QUIET_CWD)
            return
        if not _foreground(p.pid):
            return                      # a program runs: its end prints, output re-arms
        p.cwd_due = False
        if not p.osc7:
            cwd = _readlink(p.pid)
            if cwd is not None:
                self._shell_at(p, cwd)
        if p.cd_owed:
            target = self._active_path(p)
            if target is None:
                p.cd_owed = False
            elif self._at(p, target):
                p.cd_owed = False
            else:
                self._try_cd(p, target)

    # ---- pane-set hooks (chained) --------------------------------------------------
    def _on_input(self, pane, data):
        if self._next_input is not None:
            self._next_input(pane, data)
        if isinstance(pane, FmPane) and pane.pid:
            pane.line.feed(data)
            if b"\r" in data or b"\n" in data:
                pane.cwd_due = True
                self._arm(pane, self.loop.clock() + QUIET_CWD)

    def _on_output(self, pane, data):
        if self._next_output is not None:
            self._next_output(pane, data)
        if not isinstance(pane, FmPane) or not pane.pid:
            return
        cwd = pane.vt.cwd
        if cwd and cwd != pane.osc7:
            pane.osc7 = cwd
            path = M.parse_osc7(cwd)
            if path is not None:
                self._shell_at(pane, path)
        if pane.cwd_due:
            self._arm(pane, self.loop.clock() + QUIET_CWD)

    def _on_exit(self, pane, status):
        if not isinstance(pane, FmPane):
            self._next_exit(pane, status)
            return
        pane.pid = 0
        pane.argv = []
        pane.cwd_due = False
        if pane.cwd_timer is not None:
            pane.cwd_timer.cancel()
            pane.cwd_timer = None
        pane.feed_text("\r\n\x1b[0;1m[shell exited]\x1b[0m\r\n")
        self.srv.pane_changed(pane)
        if pane.window is not None:
            self.apply(pane, {"shell": False, "panels": True})

    def _on_forget(self, pane):
        if self._next_forget is not None:
            self._next_forget(pane)
        if isinstance(pane, FmPane) and pane.cwd_timer is not None:
            pane.cwd_timer.cancel()
            pane.cwd_timer = None
