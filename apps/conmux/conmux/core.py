"""The conmux server: one thread, one selector (``conmux.loop``).

It listens on the server's Unix socket, checks every peer with SO_PEERCRED
before reading a byte, runs the HELLO/WELCOME handshake and answers
COMMAND with REPLY. ``conmux.server`` starts it (daemon or foreground).

Imports no UI module: ``console_ui.vt`` (which loads ``console_ui.screen``
for widths), ``cellcodec``, ``keyenc`` and ``ptyproc`` only.
"""
import collections
import marshal
import os
import re
import select
import signal
import socket
import struct
import sys
import time
from array import array

from console_ui import cellcodec
from console_ui import keyenc

from conmux import __version__
from conmux import edit_server
from conmux import fm_persist
from conmux import fm_server
from conmux import floats
from conmux import fs
from conmux import gsearch
from conmux import handover
from conmux import jobs
from conmux import jobs_restore
from conmux import layout
from conmux import model
from conmux import overview
from conmux import paths
from conmux import procs
from conmux import proto
from conmux import recorder
from conmux import scriptsrv
from conmux import scrollback
from conmux import spill
from conmux import stats
from conmux.commands import CmdError, Commands, Deferred
from conmux.floats import FloatCommands
from conmux.overview import OverviewCommands
from conmux import resurrect
from conmux.layoutcmd import LayoutCommands
from conmux.resurrect import ResurrectCommands
from conmux.shellcmd import ShellCommands
from conmux.sync import SyncCommands
from conmux import shellcmd
from conmux import monitors
from conmux.monitors import MonitorCommands
from conmux.loop import Loop
from conmux.panes import PaneSet

#: seconds a connection may take to send HELLO
HELLO_TIMEOUT = 10.0
#: seconds an empty server (no session, no client) stays up
EMPTY_GRACE = 5.0
#: a client whose unsent output passes this is not read until it drains
CLIENT_QUEUE_PAUSE = 4 << 20
#: initial receive buffer of a client connection
CLIENT_READ_BUFFER = 4096
#: seconds a closing connection may take to drain its last messages
CLOSE_LINGER = 2.0
#: emulator history per pane: the line limit is lifted (lines beyond memory
#: go to the spill file), memory is held by the byte budget of cold blocks.
#: 500 warm rows (the emulator's own default is 2000): a flood then holds
#: at most 6 600 rows as Python strings instead of 13 100, and what it
#: frees is whole blocks the allocator can return, not small-object pools
#: it cannot (measured: 2.7 MB per pane with 10 000 x 200
#: history instead of 3.5 to 4 MB)
HISTORY = {"history_limit": 1 << 40, "history_bytes": 2 << 20, "warm_rows": 500}
#: longest hold of a pane's frames while it is in synchronized output (2026)
SYNC_HOLD = 0.15
#: seconds an upgrade waits for the clients' sockets to take what is queued
UPGRADE_FLUSH = 1.0
#: seconds an upgrade waits for file-system work in flight to end (F6.1)
UPGRADE_POOL_WAIT = 2.0
#: seconds between "one row less" and "back" for a pane restored after a crash
NUDGE_SECS = 0.1
_CLIP_TARGET = re.compile(r"\A[cpqs0-7]{0,8}\Z")

#: what a read-only client may still run: detaching itself, asking for a
#: keyframe of what it already sees, copying text out of a pane's history
#: (SCROLLBACK_REQ is allowed as well)
READONLY_COMMANDS = frozenset((
    "detach-client", "refresh-client", "copy-range",
    # X7.9: pure reads and event subscriptions
    "capture-pane", "list-panes", "list-windows", "list-sessions", "ls", "resolve-target",
    "subscribe", "unsubscribe",
    # X7.12: counters; X7.8: the process tree (a read of /proc)
    "stats", "pane-procs",
    # X7.7: a read of the history, bounded
    "search-all", "search-cancel",
    # X7.4: OSC 133 marks as answers (lines, status, seconds)
    "prompt-mark", "command-output", "shell-state",
    # X7.11: the overview is a read of what every client of the session could see anyway
    "overview-open", "overview-close"))

_PEERCRED = struct.Struct("3i")


def log(msg):
    sys.stderr.write("%s conmux[%d]: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), msg))
    sys.stderr.flush()


class Client(object):
    """One connection. Per visible pane it holds exactly the five integers
    of the plan (``panes[id] = [epoch, gen, top, styles, links]``) plus the
    input sequence acknowledged to it."""

    def __init__(self, cid, sock, pid=0):
        self.id = cid
        self.pid = pid                   # peer pid (SO_PEERCRED), informational
        self.sock = sock
        self.fd = sock.fileno()
        # clients send small messages: a 4 KiB buffer (it grows for a big
        # paste and shrinks back), not the 64 KiB default per connection
        self.reader = proto.Reader(sock, accept=proto.CLIENT_TYPES, size=CLIENT_READ_BUFFER)
        self.writer = proto.Writer(sock)
        self.hello = False
        self.mode = "attach"
        self.readonly = False
        self.size = None                 # (cols, rows) of the client terminal
        self.status_rows = 1
        self.caps = 0
        self.session = None
        self.panes = {}                  # pane id -> [epoch, gen, top, nstyles, nlinks]
        self.acks = {}                   # pane id -> highest seq written to the PTY
        self.sent_ack = {}               # pane id -> ack carried by the last frame
        self.key_t = {}                  # pane id -> (seq, time) of the oldest unanswered key
        self.keylat = stats.Ring()       # this client's INPUT-to-frame seconds (X7.12)
        self.marks = {}                  # pane id -> deque of (byte offset, seq) not yet written
        self.used = 0
        self.next_frame = 0.0
        self.timer = None
        self.want = False                # some visible pane may be newer than sent
        self.layout_dirty = False
        self.titles = set()
        self.bells = set()
        self.clip = None
        self.closing = False
        self.paused = False
        self.hs_timer = None


class Server(Commands, scriptsrv.ScriptCommands, procs.ProcCommands, gsearch.SearchCommands,
             LayoutCommands, ResurrectCommands, SyncCommands, ShellCommands, MonitorCommands,
             FloatCommands, OverviewCommands):
    def __init__(self, name, sock_path, daemon=False, fps=60, host=None, history=None,
                 host_factory=None):
        self.name = name
        self.sock_path = sock_path
        self.daemon = daemon
        self.fps = fps
        self.loop = Loop()
        self.loop.on_error = self._on_error
        self.listener = None
        self._sock_ino = None
        self.clients = {}                # fd -> Client
        self._next_client = 1
        self.sessions = []
        self._empty_timer = None
        self._sig_r = self._sig_w = -1
        self._status = 0
        self.started = time.time()
        self.uid = os.getuid()
        self._ids = {"session": 1, "window": 1}
        self._used = 0
        self.state_dir = None
        self.ps = PaneSet(self.loop, sock_path, self.pane_changed, self.pane_exited,
                          on_clipboard=self.pane_clipboard, host=host,
                          history=HISTORY if history is None else history,
                          spill_factory=self.spill_factory, host_factory=host_factory)
        if hasattr(self.ps.host, "log"):
            self.ps.host.log = log
        self.commands = self.command_table()
        self._dirty = set()              # clients that may be due something
        self.loop.after_pass.append(self._flush_clients)
        ring_on, ring_size, always = recorder_options(os.environ)
        self.rec = recorder.RecorderService(self, ring_on, ring_size, always)
        self.loop.after_pass.append(self.rec.after_pass)   # after the frames
        self.monitors = monitors.Monitors(self)        # X7.4, X7.5
        self.ps.on_output = self._on_output
        self.ps.on_input = self.rec.input
        self.ps.on_forget = self._pane_forgotten
        if hasattr(self.ps.host, "want_rings"):
            self.ps.host.want_rings = lambda: self.rec.ring_on
        self.frames = 0
        self.frame_bytes = 0
        self.full_frames = 0
        self._cut = array("d", bytes(8 * 512))   # read-to-frame seconds, a ring
        self._ncut = 0
        self._key = array("d", bytes(8 * 1024))  # INPUT-to-frame seconds, a ring
        self._nkey = 0
        self.dropped_input = 0
        #: message types handled by a service: type -> fn(client, type, payload)
        self.msg_handlers = {}
        #: fn(client) for every connection that goes
        self.on_client_gone = []
        self.subs = scriptsrv.Subs(self)           # control-mode event subscriptions (X7.9)
        self.fs = fs.FsService(self)
        #: sessions saved on change and restored later (X7.3)
        self.resurrect = resurrect.Resurrect(self)
        #: the server lock fd (set by ``conmux.server``; an upgrade passes it on)
        self.lock_fd = None
        #: how each pane came back after a hand-over (X9): {pane: {...}}
        self.restored = {}
        #: the session model changed since it was last given to the PTY host
        self._model_dirty = False
        self._model_sent = None
        if hasattr(self.ps.host, "set_model"):
            self.loop.after_pass.append(self._sync_model)
        self.fm = fm_server.FmService(self)
        self.edit = edit_server.EditService(self)

        self.jobs = jobs.JobService(self)
        #: F6.1: file-manager snapshots, the lineage; F6.2: jobs at start
        self.fmp = fm_persist.FmPersist(self)
        self.fm.on_change = self.fmp.fm_changed
        self.jobs_restore = jobs_restore.JobsRestore(self)
        #: fn(client, session) after a client attached to a session
        self.on_attach = [self.fmp.attached, self.jobs_restore.attached]

    # ---- set-up ----------------------------------------------------------------
    def listen(self, fd=None, fresh=True):
        """Bind and listen; with ``fd`` take that listening socket over (X9:
        handed down by the previous server). ``fresh=False`` (an upgrade)
        keeps the spill and rewind files: they are this process's own."""
        if fd is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            old = os.umask(0o177)
            try:
                s.bind(self.sock_path)
            finally:
                os.umask(old)
            os.chmod(self.sock_path, 0o600)
            self._sock_ino = os.lstat(self.sock_path).st_ino
            s.listen(64)
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=fd)
            os.set_inheritable(fd, False)
            try:
                self._sock_ino = os.lstat(self.sock_path).st_ino
            except OSError:
                self._sock_ino = None
        s.setblocking(False)
        self.listener = s
        self.loop.add_reader(s.fileno(), self._accept)
        try:
            self.state_dir = paths.state_dir()
            if fresh:
                n = spill.remove_stale(self.state_dir, self.name)
                if n:
                    log("removed %d stale spill files" % n)
                recorder.remove_stale_rewinds(self.state_dir, self.name)
        except paths.PathError as e:
            log("no state dir, history beyond memory is dropped: %s" % e)
        self.monitors.load_config()
        self._signals()
        self._check_empty()
        log("listening on %s (conmux %s, python %s)" % (
            self.sock_path, __version__, sys.version.split()[0]))

    def _signals(self):
        r, w = os.pipe()
        os.set_blocking(r, False)
        os.set_blocking(w, False)
        self._sig_r, self._sig_w = r, w
        signal.set_wakeup_fd(w, warn_on_full_buffer=False)
        for sig in (signal.SIGCHLD, signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, _no_op)
        self.loop.add_reader(r, self._on_signal_fd)

    def _on_signal_fd(self):
        try:
            data = os.read(self._sig_r, 512)
        except BlockingIOError:
            return
        for sig in set(data):
            self.on_signal(sig)

    def on_signal(self, sig):
        if sig == signal.SIGCHLD:
            self.child_signal()
        elif sig in (signal.SIGTERM, signal.SIGINT):
            log("signal %d: shutting down" % sig)
            self.shutdown()
        elif sig == signal.SIGHUP:
            if self.daemon:
                log("SIGHUP ignored (daemon)")
            else:
                log("SIGHUP: shutting down")
                self.shutdown()

    def child_signal(self):
        self.ps.host.child_signal()

    def _on_error(self, fn, exc):
        import traceback
        log("error in %r: %s\n%s" % (fn, exc, traceback.format_exc()))

    def log_error(self, msg):
        log(msg)

    def run(self):
        loop = self.loop
        while loop.running:
            loop.run_once()
        self._close_all()
        return self._status

    # ---- shutdown ----------------------------------------------------------------
    def shutdown(self, status=0):
        if not self.loop.running:
            return
        self._status = status
        err = proto.encode_error(proto.E_SHUTDOWN, "server exiting")
        for c in list(self.clients.values()):
            try:
                c.writer.send(proto.ERROR, err)
                c.writer.flush()
            except OSError:
                pass
        self.loop.stop()

    def _close_all(self):
        if self.listener is not None:
            self.loop.remove(self.listener.fileno())
            self.listener.close()
            self.listener = None
            try:
                if os.lstat(self.sock_path).st_ino == self._sock_ino:
                    os.unlink(self.sock_path)
            except OSError:
                pass
        for c in list(self.clients.values()):
            self._drop(c)
        self.resurrect.final()
        self.fmp.final()
        self.monitors.close()
        self.release_panes()
        self.fs.close()
        self.edit.close()
        self.rec.close()
        bg = getattr(self, "_bg_worker", None)      # the slow-read thread (X7.8, X7.7)
        if bg is not None:
            bg.close()
        if self._sig_w >= 0:
            signal.set_wakeup_fd(-1)
            os.close(self._sig_r)
            os.close(self._sig_w)
            self._sig_r = self._sig_w = -1
        log("stopped")

    def release_panes(self):
        self.ps.shutdown()

    def _check_empty(self):
        """An empty server (no session, no client) exits after a grace
        period; one timer, only while empty."""
        empty = not self.sessions and not self.clients
        if empty and self._empty_timer is None and self.loop.running:
            self._empty_timer = self.loop.call_later(EMPTY_GRACE, self._empty_expired)
        elif not empty and self._empty_timer is not None:
            self._empty_timer.cancel()
            self._empty_timer = None

    def _empty_expired(self):
        self._empty_timer = None
        if not self.sessions and not self.clients:
            log("no sessions and no clients: exiting")
            self.shutdown()

    # ---- connections ---------------------------------------------------------------
    def _accept(self):
        for _ in range(64):
            try:
                sock, _addr = self.listener.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError as e:
                log("accept: %s" % e)
                return
            try:
                pid, uid, _gid = _PEERCRED.unpack(sock.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED.size))
            except OSError:
                sock.close()
                continue
            if uid != self.uid:
                log("refused connection from uid %d (pid %d)" % (uid, pid))
                try:
                    sock.setblocking(False)
                    sock.send(proto.pack(proto.ERROR, proto.encode_error(
                        proto.E_DENIED, "connection refused: not the server's user")))
                except OSError:
                    pass
                sock.close()
                continue
            sock.setblocking(False)
            c = Client(self._next_client, sock, pid)
            self._next_client += 1
            self.clients[c.fd] = c
            c.hs_timer = self.loop.call_later(HELLO_TIMEOUT, self._hello_expired, c)
            self.loop.add_reader(c.fd, lambda c=c: self._readable(c))
            self._check_empty()

    def _hello_expired(self, c):
        c.hs_timer = None
        if not c.hello and c.fd in self.clients:
            self._drop(c)

    def _readable(self, c):
        try:
            for mtype, payload in c.reader.read():
                if not c.hello:
                    self._on_hello(c, mtype, payload)
                else:
                    self._dispatch(c, mtype, payload)
                if c.closing or c.fd not in self.clients:
                    return
        except proto.ProtocolError as e:
            self.close_client(c, proto.E_PROTOCOL, "protocol error: %s" % e)
            return
        except OSError:
            self._drop(c)
            return
        if c.reader.eof:
            self._drop(c)
            return
        if c.writer.queued > CLIENT_QUEUE_PAUSE and not c.paused:
            c.paused = True
            self.loop.remove_reader(c.fd)

    def _writable(self, c):
        try:
            done = c.writer.flush()
        except OSError:
            self._drop(c)
            return
        if not done:
            return
        self.loop.remove_writer(c.fd)
        if c.closing:
            self._drop(c)
            return
        if c.paused:
            c.paused = False
            self.loop.add_reader(c.fd, lambda c=c: self._readable(c))
        self.client_drained(c)

    def client_drained(self, c):
        self.wake(c)

    def send(self, c, mtype, *parts):
        """Queue a message to ``c``; a short write arms the writer."""
        if c.closing or c.fd not in self.clients:
            return False
        try:
            if c.writer.send(mtype, *parts):
                return True
        except OSError:
            self._drop(c)
            return False
        self.loop.add_writer(c.fd, lambda c=c: self._writable(c))
        return False

    def close_client(self, c, code=None, message=""):
        """Close ``c``, after an ERROR when ``code`` is given; queued output
        gets ``CLOSE_LINGER`` seconds to drain."""
        if c.fd not in self.clients or c.closing:
            return
        if code is not None:
            try:
                c.writer.send(proto.ERROR, proto.encode_error(code, message))
            except OSError:
                self._drop(c)
                return
        self.loop.remove_reader(c.fd)
        try:
            done = c.writer.flush()
        except OSError:
            done = True
        if done:
            self._drop(c)
            return
        c.closing = True
        self.loop.add_writer(c.fd, lambda c=c: self._writable(c))
        self.loop.call_later(CLOSE_LINGER, self._drop, c)

    def _drop(self, c):
        if self.clients.get(c.fd) is not c:
            return
        del self.clients[c.fd]
        self.loop.remove(c.fd)
        for t in (c.timer, c.hs_timer):
            if t is not None:
                t.cancel()
        c.timer = c.hs_timer = None
        self.detach(c)
        for fn in self.on_client_gone:
            fn(c)
        try:
            c.sock.close()
        except OSError:
            pass
        self._check_empty()

    def detach(self, c):
        s = c.session
        c.session = None
        c.panes.clear()
        c.acks.clear()
        c.sent_ack.clear()
        c.marks.clear()
        c.titles.clear()
        c.bells.clear()
        c.clip = None
        c.layout_dirty = False
        if s is not None:
            s.clients.discard(c)
            if s.active_client is c:
                s.active_client = self._latest_client(s)
                self.apply_size(s)

    def _latest_client(self, s):
        best = None
        for o in s.clients:
            if not o.readonly and o.size and (best is None or o.used > best.used):
                best = o
        return best

    # ---- handshake ---------------------------------------------------------------------
    def _on_hello(self, c, mtype, payload):
        if mtype != proto.HELLO:
            self.close_client(c, proto.E_PROTOCOL, "expected HELLO")
            return
        try:
            version, codec, caps, info = proto.accept_hello(payload)
        except proto.Refused as e:
            e.details.setdefault("server_version", "conmux %s" % __version__)   # X7.13: names the server in a mismatch
            c.writer.send(proto.ERROR, e.payload())
            self.close_client(c)
            return
        c.hello = True
        if c.hs_timer is not None:
            c.hs_timer.cancel()
            c.hs_timer = None
        c.caps = caps
        c.mode = info.get("mode", "attach")
        c.readonly = bool(info.get("readonly", False))
        size = info.get("size")
        if size:
            c.size = (size[0], size[1])
        sr = info.get("status_rows", 1)
        c.status_rows = sr if type(sr) is int and 0 <= sr <= 4 else 1
        try:
            target = self.hello_target(c, info)
        except CmdError as e:
            self.close_client(c, proto.E_NO_SESSION, e.message)
            return
        self.send(c, proto.WELCOME, proto.encode_welcome(version, codec, caps, {
            "server": "conmux %s" % __version__, "pid": os.getpid(),
            "client_id": c.id, "session": target.name if target is not None else None,
            "ext": [], "home": self.ps.base_env.get("HOME") or "/"}))
        if target is not None and c.fd in self.clients:     # the WELCOME may have dropped a client that left already
            self.attach(c, target)

    def hello_target(self, c, info):
        """The session an attach-mode HELLO lands in: ``session`` by name,
        else the most recently used one, else none (``"new": true`` asks
        for none: the client sends ``new`` next)."""
        if c.mode != "attach":
            return None
        name = info.get("session")
        if name:
            s = self.find_session(name)
            if s is None:
                raise CmdError("no-such-session", "no session %r" % name)
            return s
        if info.get("new"):
            return None
        return self.recent_session()

    def attach(self, c, session):
        """Attach ``c`` to ``session`` (leaving the one it was on)."""
        if c.session is session:
            return
        self.detach(c)
        c.session = session
        session.clients.add(c)
        self.touch(session)
        if not c.readonly:
            session.active_client = c
        self.apply_size(session)
        self.send_layout(session, force=True)
        for fn in self.on_attach:
            fn(c, session)

    # ---- messages ----------------------------------------------------------------------
    def _dispatch(self, c, mtype, payload):
        if c.mode == "files" and mtype not in proto.FILES_MODE_TYPES:
            # F7.8: a files-only connection (a remote panel's link) has the
            # file-system and job services and nothing else
            self.close_client(c, proto.E_DENIED, "%s is not allowed on a files-only connection"
                              % proto.NAMES.get(mtype, "message 0x%02x" % mtype))
            return
        if mtype == proto.COMMAND:
            req, name, args = proto.decode_command(payload)
            self.run_command(c, req, name, args)
        elif mtype == proto.DETACH:
            proto.decode_detach(payload)
            self.close_client(c)
        elif mtype == proto.INPUT:
            pane, seq, event = proto.decode_input(payload)
            if c.readonly or c.mode != "attach":
                return
            self.on_input(c, pane, seq, event)
        elif mtype == proto.RESIZE:
            cols, rows = proto.decode_resize(payload)
            c.size = (cols, rows)
            self.on_resize(c)
        elif mtype == proto.SCROLLBACK_REQ:
            req, pane, kind, params = proto.decode_scrollback_req(payload)
            self.on_scrollback(c, req, pane, kind, params)
        elif mtype == proto.ERROR:
            self._drop(c)
        elif mtype == proto.EXT:
            proto.decode_ext(payload)       # no extensions yet: ignored
        elif mtype in self.msg_handlers:
            self.msg_handlers[mtype](c, mtype, payload)
        else:
            self.close_client(c, proto.E_PROTOCOL, "unexpected %s" % proto.NAMES.get(mtype))

    def on_input(self, c, pane, seq, event):
        p = self.find_pane(pane)
        if p is None or p.dead or p.window.session is not c.session:
            return
        self.make_active(c)
        if event == "ENTER":
            self.resurrect.dirty()          # may have been a cd
        if p.id not in c.key_t:
            c.key_t[p.id] = (seq, time.perf_counter())
        m = p.vt.modes
        if isinstance(event, str):
            if event == "FOCUS_IN" or event == "FOCUS_OUT":
                data = keyenc.encode_focus(event == "FOCUS_IN", m)
            else:
                data = keyenc.encode_key(event, m)
        elif event[0] == "PASTE":
            data = keyenc.encode_paste(event[1], m)
        else:
            data = keyenc.encode_mouse(event, m)
        if not data:
            self._acked(c, p.id, seq)
            return
        if p.window.sync and p.id in p.window.sync:
            self.sync_input(p, event)                   # X7.6: the same to the group
        end = self.ps.write(p, data)
        if end < 0:
            self.dropped_input += len(data)
            return
        if self.ps.written(p) >= end:
            self._acked(c, p.id, seq)
        else:
            q = c.marks.get(p.id)
            if q is None:
                q = c.marks[p.id] = collections.deque()
            q.append((end, seq))

    def _acked(self, c, pane_id, seq):
        if seq > c.acks.get(pane_id, 0):
            c.acks[pane_id] = seq

    def ack_for(self, c, p):
        """The highest input seq of ``c`` the PTY of ``p`` has taken."""
        q = c.marks.get(p.id)
        if q:
            done = self.ps.written(p)
            while q and q[0][0] <= done:
                self._acked(c, p.id, q.popleft()[1])
        return c.acks.get(p.id, 0)

    def on_resize(self, c):
        s = c.session
        if s is None:
            return
        if not c.readonly:
            self.make_active(c)
        self.apply_size(s)

    def on_scrollback(self, c, req, pane, kind, params):
        s = c.session if c.session is not None else self.recent_session()
        if pane:
            p = self.find_pane(pane)
            if p is None or (c.session is not None and p.window.session is not c.session):
                self.reply(c, req, False, {"error": "no-such-pane", "message": "no pane %d" % pane})
                return
            targets = [p]
        else:
            targets = sorted(s.panes(), key=lambda x: x.id) if s is not None else []
        if kind == proto.SB_PAGE:
            first, count = params
            try:
                old, frame = scrollback.page(targets[0], first, count)
            except scrollback.OutOfRange as e:
                self.reply(c, req, False, {"error": "out-of-range", "message": str(e)})
                return
            self.send(c, proto.SCROLLBACK_PAGE, *proto.scrollback_page_parts(req, pane, old, frame))
        elif kind == proto.SB_SEARCH:
            start, flags, max_hits, pattern = params
            try:
                rx = scrollback.compile_pattern(pattern, flags)
            except scrollback.BadPattern as e:
                self.reply(c, req, False, {"error": "bad-args", "message": str(e)})
                return
            self.reply(c, req, True, scrollback.search(targets, rx, start, flags, max_hits))
        else:
            first, count = params
            self.reply(c, req, True, {"marks": scrollback.marks(targets[0], first, count)})

    def reply(self, c, req, ok, result=None):
        if req:
            self.send(c, proto.REPLY, proto.encode_reply(req, ok, result))

    def run_command(self, c, req, name, args):
        fn = self.commands.get(name)
        if fn is None:
            self.reply(c, req, False, {"error": "unknown-command",
                                       "message": "unknown command %r" % name})
            return
        if c.readonly and name not in READONLY_COMMANDS or (
                name == "detach-client" and c.readonly and args.get("client") not in (None, c.id)):
            self.reply(c, req, False, {"error": "read-only",
                                       "message": "read-only client"})
            return
        try:
            args = scriptsrv.normalise_args(self, c, args)     # "pane": "main:0.1"
            result = fn(c, args)
            if isinstance(result, Deferred):
                result.bind(self, c, req)
                return
        except CmdError as e:
            self.reply(c, req, False, {"error": e.code, "message": e.message})
            return
        except (TypeError, ValueError, KeyError) as e:
            self.reply(c, req, False, {"error": "bad-args", "message": str(e)})
            return
        except Exception as e:  # noqa: BLE001 - a bug must not leave the client waiting
            self._on_error(fn, e)
            self.reply(c, req, False, {"error": "failed", "message": "internal error: %s" % e})
            return
        self.reply(c, req, True, result or {})

    def reply_then(self, c, fn):
        """Run ``fn`` after this pass (the REPLY goes out first)."""
        self.loop.call_later(0, fn)

    # ---- the model ---------------------------------------------------------------------
    def touch(self, s):
        self._used += 1
        s.used = self._used

    def make_active(self, c):
        """``c`` is the latest active client of its session: the panes
        follow its size."""
        self._used += 1
        c.used = self._used
        s = c.session
        if s is not None:
            self.touch(s)
            if s.active_client is not c:
                s.active_client = c
                self.apply_size(s)

    def recent_session(self):
        return max(self.sessions, key=lambda s: s.used) if self.sessions else None

    def find_session(self, target):
        for s in self.sessions:
            if s.name == target or s.id == target:
                return s
        return None

    def find_window(self, wid):
        for s in self.sessions:
            for w in s.windows:
                if w.id == wid:
                    return w
        return None

    def find_pane(self, pane_id):
        p = self.ps.get(pane_id) if type(pane_id) is int else None
        return p if p is not None and p.window is not None else None

    def area(self, c):
        cols, rows = c.size
        return cols, max(1, rows - c.status_rows)

    def apply_size(self, s):
        """The pane area follows the session's latest active client."""
        c = s.active_client
        if c is None or not c.size:
            return
        size = self.area(c)
        if size != s.size:
            s.size = size
            self.relayout(s)

    def relayout(self, s):
        for w in s.windows:
            self.size_panes(w)
        self.send_layout(s)

    def size_panes(self, w):
        cols, rows = w.session.size
        for pid, r in layout.place(w.tree, (0, 0, cols, rows)).items():
            if pid != w.zoomed:
                self.ps.resize(w.panes[pid], max(1, r[2]), max(1, r[3]))
        if w.zoomed:
            self.ps.resize(w.panes[w.zoomed], cols, rows)
        for pid, r in floats.effective(w).items():      # X7.1
            self.ps.resize(w.panes[pid], *floats.interior(r))

    def new_id(self, kind):
        n = self._ids[kind]
        self._ids[kind] = n + 1
        return n

    def _spawn(self, argv, cols, rows, env, cwd):
        try:
            return self.ps.spawn(argv, cols, rows, env, cwd)
        except OSError as e:
            raise CmdError("failed", "cannot start %s: %s" % (
                (argv or ["shell"])[0], e.strerror or e))

    def create_session(self, name, size, argv=None, env=(), cwd=None, specs=None):
        if name is None:
            n = 0
            while self.find_session(str(n)) is not None:
                n += 1
            name = str(n)
        elif self.find_session(name) is not None:
            raise CmdError("failed", "session %r exists" % name)
        s = model.Session(self.new_id("session"), name, size)
        self.resurrect.dirty()
        if specs:
            self.build_windows(s, specs, env, cwd)      # X7.2: windows of a layout
        else:
            self.create_window(s, argv, env, cwd)
        self.sessions.append(s)
        self.touch(s)
        self._model_dirty = True
        self._check_empty()
        return s

    def create_window(self, s, argv=None, env=(), cwd=None, name=None):
        cols, rows = s.size
        pane = self._spawn(argv, cols, rows, env, cwd)
        if argv:
            pane.restart = list(argv)       # declared by the user (X7.3)
        w = model.Window(self.new_id("window"), s, s.free_index(),
                         name or os.path.basename(pane.argv[0]) or "shell")
        w.tree = layout.Leaf(pane.id)
        w.panes[pane.id] = pane
        w.active = pane.id
        pane.window = w
        self.rec.pane_added(pane)
        s.windows.append(w)
        s.windows.sort(key=lambda x: x.index)
        s.select(w)
        return w

    def split_pane(self, pane, dir, ratio=0.5, before=False, argv=None, env=(), cwd=None):
        w = pane.window
        s = w.session
        rect = (0, 0) + tuple(s.size)
        if pane.id in w.frect:
            raise CmdError("failed", "a floating pane cannot be split: sink it first")
        if w.zoomed:
            w.zoomed = 0
        if not layout.can_split(w.tree, rect, pane.id, dir):
            raise CmdError("failed", "pane too small to split")
        new_id = self.ps.peek_id()
        tree = layout.split(w.tree, pane.id, new_id, dir, ratio, before)
        r = layout.place(tree, rect)[new_id]
        new = self._spawn(argv, max(1, r[2]), max(1, r[3]), env, cwd)
        assert new.id == new_id
        if argv:
            new.restart = list(argv)        # declared by the user (X7.3)
        w.tree = tree
        w.panes[new.id] = new
        new.window = w
        self.rec.pane_added(new)
        w.select(new.id)
        self.size_panes(w)
        self.send_layout(s)
        return new

    def kill_pane(self, pane):
        """A pane the user closes: its process is ended, the pane goes."""
        self.sync_pane_left(pane, True)
        self.ps.kill(pane)
        self.remove_pane(pane)

    def remove_pane(self, pane):
        w = pane.window
        if w is None:
            return
        pane.window = None
        w.panes.pop(pane.id, None)
        if w.zoomed == pane.id:
            w.zoomed = 0
        if not w.panes:
            w.tree = None
            self.remove_window(w)
            return
        if pane.id in w.frect:                      # a floating pane (X7.1): not in the tree
            floats.forget(w, pane.id)
        elif layout.find(w.tree, pane.id) == () and w.floats:
            floats.promote(w)                       # the last tiled pane: a floating one takes over
        else:
            w.tree = layout.remove(w.tree, pane.id)
        if w.last == pane.id:
            w.last = 0
        if w.tiled_active == pane.id:
            w.tiled_active = 0
        if w.active == pane.id:
            w.active = w.last if w.last in w.panes else layout.leaves(w.tree)[0]
            w.last = 0
        self.size_panes(w)
        self.send_layout(w.session)

    def remove_window(self, w):
        s = w.session
        for p in list(w.panes.values()):
            p.window = None
            self.ps.kill(p)
        w.panes.clear()
        if w in s.windows:
            s.windows.remove(w)
        if s.last_window is w:
            s.last_window = None
        if s.active is w:
            s.active = None
            if s.windows:
                s.select(s.last_window if s.last_window in s.windows else s.windows[0])
        if not s.windows:
            self.remove_session(s)
        else:
            self.send_layout(s)

    def remove_session(self, s, why="ended"):
        for w in list(s.windows):
            for p in list(w.panes.values()):
                p.window = None
                self.ps.kill(p)
        s.windows = []
        self._model_dirty = True
        self.resurrect.dirty()
        if s in self.sessions:
            self.sessions.remove(s)
        self.fmp.dirty(s)                   # its snapshot goes (F6.1)
        for c in list(s.clients):
            self.detach(c)
            self.close_client(c, proto.E_NO_SESSION, "session %s %s" % (s.name, why))
        if not self.sessions:
            self.loop.call_later(0, self._exit_if_empty)

    def _exit_if_empty(self):
        if not self.sessions and self.loop.running:
            log("last session gone: exiting")
            self.shutdown()

    # ---- pane events -------------------------------------------------------------------
    def pane_flags(self, p):
        m = p.vt.modes
        f = 0
        if p.dead:
            f |= proto.PF_DEAD
        if p.window is not None and p.window.zoomed == p.id:
            f |= proto.PF_ZOOMED
        if m.mouse_mode:
            f |= proto.PF_MOUSE
        if m.alt_screen:
            f |= proto.PF_ALTSCREEN
        if m.bracketed_paste:
            f |= proto.PF_BRACKETED_PASTE
        if self.rec.recording(p):
            f |= proto.PF_RECORDING
        w = p.window
        if w is not None and p.id in w.frect:
            f |= proto.PF_FLOATING
        if w is not None and p.id in w.sync and len(w.sync) >= 2:
            f |= proto.PF_SYNC
        if p.mon is not None:
            f |= self.monitors.flags(p)             # PF_ACTIVITY, PF_SILENCE
        return f

    def pane_reset(self, p):
        """The pane's emulator failed and was replaced (``model.Pane``):
        what each client and the recorder hold of the old one is void, so
        the next frame of it is a keyframe."""
        p.vt_resets_sent = p.vt_resets
        for c in self.clients.values():
            c.panes.pop(p.id, None)
        self.rec.vt_reset(p)

    def pane_changed(self, p):
        if p.vt_resets != p.vt_resets_sent:
            self.pane_reset(p)
        self.rec.changed(p)
        w = p.window
        if w is None:
            return
        s = w.session
        if self.pane_flags(p) != p.flags or (p.cols, p.rows) != p.sent_size:
            self.send_layout(s)
        vt = p.vt
        title = vt.title != p.title
        bell = vt.bells != p.bells
        if self.subs.by:
            self.subs.pane_changed(p, bell)
        if title:
            p.title = vt.title
            self.resurrect.dirty()
        if vt.cwd != p.cwd_seen:
            p.cwd_seen = vt.cwd
            self.resurrect.dirty()
        if bell:
            p.bells = vt.bells
        if not s.clients:
            return
        shown = s.active is w and (p.id == w.zoomed if w.zoomed else True
                                   ) or (s.active is w and p.id in w.frect and not w.fhidden)
        for c in s.clients:
            if title:
                c.titles.add(p.id)
            if bell:
                c.bells.add(p.id)
            if title or bell or shown:
                self.wake(c)

    def pane_exited(self, p, status):
        self._model_dirty = True
        self.resurrect.dirty()
        self.rec.pane_exit(p, status)
        if self.subs.by:
            self.subs.pane_exited(p, status)
        w = p.window
        if w is None:
            self.ps.forget(p)
            return
        self.sync_pane_left(p, False)               # X7.6: a pane that ended on its own
        s = w.session
        data = proto.encode_pane_exit(p.id, max(-255, min(255, status)))
        if p.popup is None or status != 0:          # a popup that ends well is not news
            for c in list(s.clients):
                self.send(c, proto.PANE_EXIT, data)
        remain = floats.remain_on_exit(p, status, s.options.get("remain-on-exit"))
        p.exited(status, remain)
        if remain:
            self.pane_changed(p)
            self.send_layout(s)
        else:
            self.ps.forget(p)
            self.remove_pane(p)

    def pane_clipboard(self, p, sel, data):
        """OSC 52 write: only to the client active on the pane's window (the
        session's latest active client, never a read-only one, and only
        while that window is shown), at most ``MAX_CLIPBOARD`` bytes; the
        latest one kept while that client's socket is full. OSC 52 reads
        never get here (the emulator does not answer them)."""
        w = p.window
        if w is None or not _CLIP_TARGET.match(sel) or len(data) > proto.MAX_CLIPBOARD:
            return
        s = w.session
        c = s.active_client
        if c is None or c.closing or c.readonly or s.active is not w:
            return
        c.clip = (p.id, sel, bytes(data))
        self.wake(c)

    def spill_factory(self, pane_id):
        if self.state_dir is None:
            return None
        return spill.SpillStore(self.state_dir, self.name, pane_id)

    def _on_output(self, pane, data):
        """After every read of a pane was fed to its emulator."""
        self.rec.output(pane, data)
        self.monitors.output(pane, data)            # OSC 133 marks, monitors, triggers

    def _pane_forgotten(self, pane):
        self.rec.pane_gone(pane)
        self.monitors.pane_gone(pane)

    # ---- LAYOUT ------------------------------------------------------------------------
    def layout_obj(self, s):
        cols, rows = s.size
        rect = (0, 0, cols, rows)
        wins = []
        panes = []
        for w in s.windows:
            if w.zoomed:
                tree = {"pane": w.zoomed, "rect": [0, 0, cols, rows]}
            else:
                tree = layout.to_json(w.tree, rect)
            wins.append({"id": w.id, "index": w.index, "name": w.name,
                         "active_pane": w.active, "zoomed": w.zoomed,
                         "tree": tree, "floating": floats.layout_floats(w),
                         "floats_hidden": w.fhidden})
            for pid in w.order():
                p = w.panes[pid]
                p.flags = self.pane_flags(p)
                p.sent_size = (p.cols, p.rows)
                entry = {"id": p.id, "window": w.id, "flags": p.flags,
                         "title": p.vt.title or (os.path.basename(p.argv[0]) if pid in w.frect
                                                 else w.name), "size": [p.cols, p.rows]}
                kind = getattr(p, "kind", "pty")
                if kind != "pty":
                    entry["kind"] = kind        # "fm": a file-manager pane (F3)
                if p.sh is not None:
                    b = shellcmd.badge(p)
                    if b is not None:
                        entry["cmd"] = b        # exit status and duration of the last command (X7.4)
                panes.append(entry)
        sess = {"id": s.id, "name": s.name}
        if s.options.get("theme"):
            sess["theme"] = s.options["theme"]      # the session's theme (set-option theme)
        return {"session": sess, "size": [cols, rows],
                "active_window": s.active.id if s.active is not None else 0,
                "windows": wins, "panes": panes}

    def send_layout(self, s, force=False):
        """Send LAYOUT to every client of ``s``; a client with output
        queued gets the latest layout when it drains (never a backlog)."""
        self._model_dirty = True
        if self.subs.by:
            self.subs.layout_changed(s)
        self.resurrect.dirty()
        self.fmp.dirty(s)                   # F6.1: panes, places, the session's name
        if s not in self.sessions and not force:
            return
        data = proto.encode_layout(self.layout_obj(s))
        for c in list(s.clients):
            if c.writer.pending:
                c.layout_dirty = True
            else:
                c.layout_dirty = False
                self.send(c, proto.LAYOUT, data)
            self.update_visible(c)
            self.wake(c)

    def update_visible(self, c):
        s = c.session
        vis = s.active.visible() if s is not None and s.active is not None else ()
        for pid in list(c.panes):
            if pid not in vis:
                del c.panes[pid]
        c.want = True


    # ---- fan-out --------------------------------------------------------------------
    def wake(self, c):
        """``c`` may be due a frame or a coalesced message: looked at once
        at the end of this pass."""
        c.want = True
        self._dirty.add(c)

    def _flush_clients(self):
        if not self._dirty:
            return
        dirty = self._dirty
        self._dirty = set()
        for c in dirty:
            if self.clients.get(c.fd) is c and not c.closing:
                self.push(c)

    def _timer_push(self, c):
        c.timer = None
        if self.clients.get(c.fd) is c:
            self.wake(c)

    def push(self, c):
        """Send ``c`` what it is due, if it can take it now: the coalesced
        LAYOUT, titles, bells and clipboard, then one frame per visible pane
        that changed. Nothing while output is queued (one frame in flight;
        the drain calls back), nothing before ``next_frame`` (fps cap; a
        timer calls back), nothing for a pane holding synchronized output
        (for at most SYNC_HOLD)."""
        if c.writer.pending:
            return
        s = c.session
        if s is None:
            return
        if c.layout_dirty:
            c.layout_dirty = False
            self.send(c, proto.LAYOUT, proto.encode_layout(self.layout_obj(s)))
        if c.titles:
            for pid in c.titles:
                p = self.find_pane(pid)
                if p is not None:
                    self.send(c, proto.TITLE, proto.encode_title(pid, p.title))
            c.titles.clear()
        if c.bells:
            for pid in c.bells:
                self.send(c, proto.BELL, proto.encode_bell(pid))
            c.bells.clear()
        if c.clip is not None:
            pid, sel, data = c.clip
            c.clip = None
            self.send(c, proto.CLIPBOARD, proto.encode_clipboard(pid, sel, data))
        if not c.want or c.writer.pending or s.active is None:
            return
        now = self.loop.clock()
        w = s.active
        early = now < c.next_frame
        c.want = False
        hold = None
        sent = False
        for pid in w.visible():
            p = w.panes.get(pid)
            if p is None:
                continue
            if p.vt_check():
                # failed in a call not guarded (a frame cut above, say)
                self.pane_changed(p)
            vt = p.vt
            st = c.panes.get(pid)
            if st is not None and st[0] == vt.epoch and st[1] == vt.gen:
                continue
            if early and self.ack_for(c, p) <= c.sent_ack.get(pid, 0):
                # inside the fps interval only the echo of this client's
                # own input goes out at once; the rest waits for the timer
                c.want = True
                continue
            if vt.modes.sync and p.sync_since is not None and now - p.sync_since < SYNC_HOLD:
                t = p.sync_since + SYNC_HOLD
                hold = t if hold is None or t < hold else hold
                continue
            self._send_frame(c, p, st)
            sent = True
            if c.closing:
                return
        if sent and not early:
            c.next_frame = now + 1.0 / self.fps
        if hold is not None:
            c.want = True
            if c.timer is None:
                c.timer = self.loop.call_at(max(hold, c.next_frame), self._timer_push, c)
        elif c.want and c.timer is None:
            c.timer = self.loop.call_at(c.next_frame, self._timer_push, c)

    def _send_frame(self, c, p, st):
        vt = p.vt
        ack = self.ack_for(c, p)
        c.sent_ack[p.id] = ack
        kt = c.key_t.get(p.id)
        if kt is not None and ack >= kt[0]:
            del c.key_t[p.id]
            dt = time.perf_counter() - kt[1]
            self._key[self._nkey % len(self._key)] = dt
            self._nkey += 1
            c.keylat.add(dt)
        if st is None or st[0] != vt.epoch:
            styles = vt.styles
            links = vt.links
            frame = cellcodec.encode_frame(
                vt.rows_since(-1), epoch=vt.epoch, gen=vt.gen, top=vt.top, ack=ack,
                full=True, size=(vt.cols, vt.rows), cursor=vt.cursor(),
                styles=styles[1:], links=links[1:])
            c.panes[p.id] = [vt.epoch, vt.gen, vt.top, len(styles), len(links)]
            self.full_frames += 1
        else:
            nst = len(vt.styles)
            nlk = len(vt.links)
            frame = cellcodec.encode_frame(
                vt.rows_since(st[1]), epoch=vt.epoch, gen=vt.gen, top=vt.top, ack=ack,
                size=(vt.cols, vt.rows), cursor=vt.cursor(),
                styles=vt.styles_since(st[3]) if nst > st[3] else (), style_base=st[3],
                links=vt.links_since(st[4]) if nlk > st[4] else (), link_base=st[4])
            st[1] = vt.gen
            st[2] = vt.top
            st[3] = nst
            st[4] = nlk
        if p.out_t:
            self._cut[self._ncut % len(self._cut)] = time.perf_counter() - p.out_t
            self._ncut += 1
            p.out_t = 0.0
        self.frames += 1
        self.frame_bytes += len(frame)
        p.frames += 1
        p.frame_bytes += len(frame)
        self.send(c, proto.PANE_ROWS, *proto.pane_rows_parts(p.id, frame))

    # ---- hand-over (X9) ------------------------------------------------------------
    def cmd_upgrade(self, c, args):
        """``upgrade {}``: the server execs itself (the code on disk now),
        keeping every pane, its screen and history, and every client. The
        REPLY comes from the new process: ``{pid, seconds, panes, clients}``."""
        host = self.ps.host
        if not hasattr(host, "adopt") or host.gone:
            raise CmdError("failed", "upgrade needs the PTY host (CONMUX_PTY_HOST is off "
                                     "or the host is gone)")
        if self.lock_fd is None or self.listener is None:
            raise CmdError("failed", "this server was not started by conmux.server")
        if self.edit.saving():
            raise CmdError("busy", "an editor is saving a file: upgrade when it is done")
        return _Upgrade()

    def upgrade(self, c, req, deadline=None):
        """Write the state to a memfd and exec the new server (X9.2); on a
        failed exec this server goes on and answers the request."""
        pool = self.fs.pool
        if deadline is None:
            deadline = time.monotonic() + UPGRADE_POOL_WAIT
        if (pool.busy or pool._jobs or pool._done) and time.monotonic() < deadline:
            # F6.1: file-system work in flight (editor reads, listings) ends
            # first, so its answers reach the clients (a timer only now)
            self.loop.call_later(0.01, self.upgrade, c, req, deadline)
            return
        t0 = time.time()
        host = self.ps.host
        try:
            host.quiesce()                  # reader threads end, what they read is fed
            if not self.rec.prepare_exec():
                log("upgrade: the recorder worker did not finish in time")
            self._flush_writers(UPGRADE_FLUSH)
            fd = handover.save_upgrade(self.upgrade_state(c, req, t0))
        except Exception as e:  # noqa: BLE001 - the server goes on
            self._on_error(self.upgrade, e)
            self.reply(c, req, False, {"error": "failed", "message": "upgrade: %s" % e})
            return
        keep = [self.listener.fileno(), host.sock.fileno(), self.lock_fd, fd]
        nkeep = len(keep)
        keep += [cl.fd for cl in self.clients.values() if not cl.closing]
        argv = [sys.executable, "-m", "conmux.server", "--adopt",
                "--daemon" if self.daemon else "--foreground", "--name", self.name,
                "--lock-fd", str(self.lock_fd), "--host-fd", str(host.sock.fileno()),
                "--host-pid", str(host.host_pid), "--listen-fd", str(self.listener.fileno()),
                "--state-fd", str(fd)]
        if self.jobs.host is not None:          # F6.3: the job host's link stays open
            keep.append(self.jobs.host.fd)
            nkeep += 1
            argv += ["--jobs-fd", str(self.jobs.host.fd)]
        from conmux import server as _server
        env = dict(os.environ)
        env["PYTHONPATH"] = _server._pythonpath()
        log("upgrade: exec of a new server (%d panes, %d clients, state written in %.3f s)"
            % (len(self.ps.panes), len(keep) - nkeep, time.time() - t0))
        for k in keep:
            os.set_inheritable(k, True)     # for this one exec; the new server clears it
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            os.execve(sys.executable, argv, env)
        except OSError as e:
            for k in keep:
                os.set_inheritable(k, False)
            os.close(fd)
            log("upgrade: exec failed: %s" % e)
            self.reply(c, req, False, {"error": "failed", "message": "exec: %s" % e})

    def _flush_writers(self, timeout):
        """Push out what the clients' writers hold, for at most ``timeout``
        seconds in all (what is left goes to the new server)."""
        end = time.monotonic() + timeout
        for cl in list(self.clients.values()):
            while cl.writer.pending and not cl.closing:
                left = end - time.monotonic()
                if left <= 0:
                    return
                try:
                    if cl.writer.flush():
                        break
                except OSError:
                    break
                select.select([], [cl.sock], [], left)

    def upgrade_state(self, c, req, t0):
        host = self.ps.host
        panes = {}
        for p in self.ps.panes.values():
            p.vt_check()                            # a failed emulator has no snapshot
            panes[p.id] = {"vt": p.vt.snapshot(),
                           "spill": p.spill.state() if p.spill is not None else None,
                           "input": host.pending_input(p.id), "budget": p.budget}
        clients = []
        for cl in self.clients.values():
            if cl.closing:
                continue
            acks = dict(cl.acks)
            for pid, q in cl.marks.items():         # accepted input: the new server writes it
                for _end, seq in q:
                    if seq > acks.get(pid, 0):
                        acks[pid] = seq
            s = cl.session
            clients.append({"fd": cl.fd, "id": cl.id, "pid": cl.pid, "hello": cl.hello,
                            "mode": cl.mode, "readonly": cl.readonly,
                            "size": list(cl.size) if cl.size else None,
                            "status_rows": cl.status_rows, "caps": cl.caps,
                            "session": s.id if s is not None else 0, "used": cl.used,
                            "active": s is not None and s.active_client is cl,
                            "unparsed": cl.reader.unparsed(), "ov": overview.client_state(cl),
                            "pending": handover.writer_pending(cl.writer), "acks": acks})
        return {"v": handover.UPGRADE_VERSION, "t0": t0, "req": [c.id, req],
                "model": handover.model_state(self),
                "server": {"next_client": self._next_client, "started": self.started,
                           "dropped_input": self.dropped_input},
                "panes": panes, "clients": clients,
                # F6.1 / F6.3: file-manager models, editor sessions, the job host link
                "fm": self.fmp.export_panes(), "edit": self.edit.export(),
                "jobs": self.jobs.export(), "trusted": sorted(self.fmp.trusted)}

    def adopt(self, state=None):
        """Take over the panes the PTY host holds (X9). ``state``: what an
        upgrading server wrote (screens, history, clients); without it (the
        previous server crashed) the session model is the last one it
        pushed to the host, screens come back from the flight-recorder
        rings and each pane is resized by one row and back so that
        full-screen programs repaint."""
        host = self.ps.host
        recs = host.adopt()
        if state is not None:
            model_ = state["model"]
        else:
            blob = host.model if hasattr(host, "model") else None
            model_ = marshal.loads(blob) if blob else None
        pstates = state["panes"] if state is not None else {}
        # F6.1: file-manager panes come back with their models: from the
        # upgrade state, else from the crashed server's snapshots
        fstates = (state.get("fm") or {}) if state is not None else {}
        if model_ is not None and model_.get("lineage"):
            self.fmp.lineage = model_["lineage"]
            self.fmp.trusted.add(self.fmp.lineage)
        if state is not None:
            self.fmp.trusted.update(state.get("trusted") or ())
        current = {}
        if state is None and model_ is not None:
            for sd in model_["sessions"]:
                if any(pd.get("kind") == "fm" for wd in sd["windows"] for pd in wd["panes"]):
                    current.update(self.fmp.load_current(sd["name"], sd["id"]))
        taken = set()

        def make(pd):
            pid_ = pd["id"]
            rec = recs.get(pid_)
            st = pstates.get(pid_)
            fm = pd.get("kind") == "fm"
            if rec is None and not fm and not (st is not None and pd["dead"]):
                return None                     # gone while nobody watched
            snap = st["vt"] if st is not None else None
            info = {"source": "snapshot" if snap is not None else "blank", "records": 0}
            if snap is None and rec is not None and rec[3] >= 0:
                snap, info = handover.vt_from_ring(rec[3], self.ps.history)
                info["source"] = "ring" if snap is not None else "blank"
            sp = None
            if st is not None and st.get("spill") and self.state_dir is not None:
                sp = spill.SpillStore.from_state(self.state_dir, st["spill"])
            if fm:
                p = self.fmp.adopt_pane(pd, rec, snap, sp, fstates.get(pid_), current)
                info["kind"] = "fm"
            else:
                p = self.ps.adopt(pid_, pd["argv"], pd["cols"], pd["rows"],
                                  pid=rec[0] if rec is not None else 0, snapshot=snap, spill=sp)
            p.created = pd.get("created", p.created)
            p.title = pd.get("title", p.vt.title)
            p.bells = pd.get("bells", p.vt.bells)
            p.restart = pd.get("restart")
            if st is not None:
                p.budget = st.get("budget", p.budget)
            if rec is None:
                if not fm:                      # an fm pane without its shell is alive
                    p.dead = True
                    p.status = pd.get("status")
            else:
                taken.add(pid_)
                host.add_pane(pid_, rec[0], rec[2], rec[3], rec[1])
                host.set_budget(pid_, p.budget)
                if st is not None and st.get("input"):
                    host.write(pid_, st["input"])
            info["lines"] = [line.rstrip(" ") for line in p.vt.text()]
            info["cursor"] = list(p.vt.cursor()[:2])
            self.restored[pid_] = info
            return p

        if model_ is not None:
            self.restore_model(model_, make)
        for pid_, rec in recs.items():
            if pid_ not in taken:               # the model does not know it
                log("pane %d of the PTY host is in no window: ended" % pid_)
                host.discard(pid_, (rec[2], rec[3]))
        for s in self.sessions:
            for w in s.windows:
                for p in w.panes.values():
                    self.rec.pane_added(p)
        if state is not None:
            self._adopt_clients(state)
            byid = dict((cl.id, cl) for cl in self.clients.values())
            self.fmp.resync_clients()
            if state.get("edit"):
                self.edit.adopt(state["edit"], byid)        # F6.1: same ids, same writers
            if state.get("jobs"):
                self.jobs.adopt(state["jobs"], byid)        # F6.3: the same link
            else:
                self.jobs_restore.start()
        else:
            for p in self.ps.panes.values():
                if not p.dead and p.pid:
                    self._nudge(p)
            self.jobs_restore.start()                       # F6.3: reconnect at start
        self._model_dirty = True
        self.resurrect.dirty()
        self.fmp.dirty()
        self._check_empty()
        log("took over %d panes in %d sessions%s" % (
            len(taken), len(self.sessions), " (upgrade, %.3f s after the request)"
            % (time.time() - state["t0"]) if state is not None else
            " from the PTY host after a crash"))

    def _sync_model(self):
        """After a pass that changed the session model: give it to the PTY
        host (a server it restarts after a crash rebuilds it)."""
        if not self._model_dirty:
            return
        self._model_dirty = False
        # no session: an empty model (a crash then ends the host, F6.1:
        # with sessions it restarts a server even when no pane has a process)
        blob = marshal.dumps(handover.model_state(self), 4) if self.sessions else b""
        if blob != self._model_sent:
            self._model_sent = blob
            self.ps.host.set_model(blob)

    def _nudge(self, p):
        """One row less and back: full-screen programs repaint (X9.3)."""
        rows = p.rows - 1 if p.rows > 1 else p.rows + 1
        self.ps.host.resize(p.id, p.cols, rows)

        def back():
            if self.ps.get(p.id) is p and not p.dead:
                self.ps.host.resize(p.id, p.cols, p.rows)
        self.loop.call_later(NUDGE_SECS, back)

    def restore_model(self, m, make):
        """Rebuild sessions, windows and layout trees from ``model_state``
        data; ``make(pane dict)`` returns the pane or None (gone)."""
        for k, v in m.get("ids", {}).items():
            self._ids[k] = max(self._ids.get(k, 1), v)
        self._used = max(self._used, m.get("used", 0))
        for sd in m["sessions"]:
            s = model.Session(sd["id"], sd["name"], tuple(sd["size"]))
            s.created = sd["created"]
            s.used = sd["used"]
            s.options.update(sd["options"])
            for wd in sd["windows"]:
                w = model.Window(wd["id"], s, wd["index"], wd["name"])
                for pd in wd["panes"]:
                    p = make(pd)
                    if p is not None:
                        w.panes[p.id] = p
                        p.window = w
                        p.popup = pd.get("popup")
                if not w.panes:
                    continue
                w.tree = handover.prune_tree(handover.tree_load(wd["tree"]), w.panes)
                if w.tree is None:
                    for p in w.panes.values():
                        p.window = None
                    continue
                leaves = layout.leaves(w.tree)
                w.active = wd["active"] if wd["active"] in w.panes else leaves[0]
                w.last = wd["last"] if wd["last"] in w.panes else 0
                w.zoomed = wd["zoomed"] if wd["zoomed"] in w.panes else 0
                w.preset = wd.get("preset")
                w.sync = frozenset(i for i in wd.get("sync", ()) if i in w.panes)
                floats.model_load(w, wd)                # X7.1
                s.windows.append(w)
            if not s.windows:
                continue
            s.windows.sort(key=lambda x: x.index)
            byid = dict((w.id, w) for w in s.windows)
            s.active = byid.get(sd["active"], s.windows[0])
            s.last_window = byid.get(sd["last_window"])
            self.sessions.append(s)
        for p in list(self.ps.panes.values()):
            if p.window is None:                    # pruned: not in any window
                if not p.dead:
                    self.ps.host.kill(p.id)
                self.ps.forget(p)

    def _adopt_clients(self, state):
        sv = state.get("server", {})
        self._next_client = max(self._next_client, sv.get("next_client", 1))
        self.started = sv.get("started", self.started)
        self.dropped_input = sv.get("dropped_input", 0)
        for cd in state["clients"]:
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=cd["fd"])
            except OSError:
                continue
            os.set_inheritable(cd["fd"], False)
            sock.setblocking(False)
            c = Client(cd["id"], sock, cd["pid"])
            c.hello = cd["hello"]
            c.mode = cd["mode"]
            c.readonly = cd["readonly"]
            c.size = tuple(cd["size"]) if cd["size"] else None
            c.status_rows = cd["status_rows"]
            c.caps = cd["caps"]
            c.used = cd["used"]
            c.acks = dict(cd["acks"])
            overview.client_restore(c, cd.get("ov"))            # X7.11
            if cd["unparsed"]:
                c.reader.feed(cd["unparsed"])
            if cd["pending"]:
                c.writer._queue([cd["pending"]], 0)
            self.clients[c.fd] = c
            self.loop.add_reader(c.fd, lambda c=c: self._readable(c))
            if c.writer.pending:
                self.loop.add_writer(c.fd, lambda c=c: self._writable(c))
            if not c.hello:
                c.hs_timer = self.loop.call_later(HELLO_TIMEOUT, self._hello_expired, c)
            s = self.find_session(cd["session"]) if cd["session"] else None
            if s is not None:
                c.session = s
                s.clients.add(c)
                if cd["active"]:
                    s.active_client = c
            if cd["unparsed"]:
                self.loop.call_later(0, self._readable, c)
        self.ov_arm()                               # X7.11: an overview that was open
        for s in self.sessions:
            if s.clients:
                self.send_layout(s, force=True)     # and one full frame per visible pane
        cid, req = state["req"]
        for c in self.clients.values():
            if c.id == cid:
                self.reply(c, req, True, {
                    "pid": os.getpid(), "seconds": round(time.time() - state["t0"], 4),
                    "panes": len(self.ps.panes), "clients": len(state["clients"])})
                break

    def cmd_pty_host(self, c, args):
        """``pty-host {}`` -> ``{enabled, pid, modules, tasks, panes,
        rss_kb, pss_kb, ...}``: the PTY host's own report."""
        host = self.ps.host
        if not hasattr(host, "info") or host.gone:
            return {"enabled": False}
        try:
            info = host.info()
        except OSError as e:
            raise CmdError("failed", "PTY host: %s" % (e.strerror or e))
        info["enabled"] = True
        info["restored"] = dict((str(k), v) for k, v in self.restored.items())
        return info

    def extra_stats(self):
        out = {"frames": self.frames, "frame_bytes": self.frame_bytes,
               "full_frames": self.full_frames, "dropped_input": self.dropped_input,
               "flood_switches": getattr(self.ps.host, "switches", 0),
               "pty_host": getattr(self.ps.host, "host_pid", 0),
               "compress": (self.ps.compressor.stats() if self.ps.compressor is not None
                            else None),
               "trims": self.ps.trimmer.runs,
               "cut_us": _quantiles(self._cut, self._ncut),
               "key_us": _quantiles(self._key, self._nkey),
               "recorder": self.rec.stats(),
               "resurrect": self.resurrect.stats(),
               "monitors": self.monitors.stats(),
               "overview": self.ov_stats(),
               "fm_persist": self.fmp.stats(), "jobs_restore": self.jobs_restore.stats()}
        out.update(stats.server_extra(self))        # X7.12: clients, host RSS, sample time
        return out


class _Upgrade(Deferred):
    """``upgrade``'s result: the exec starts after this pass, the REPLY
    comes from the new process (or from this one if the exec fails)."""

    def bind(self, srv, c, req):
        srv.loop.call_later(0, srv.upgrade, c, req)


def _quantiles(ring, n):
    """p50 / p99 / max in microseconds of the last samples in ``ring``."""
    k = min(n, len(ring))
    if not k:
        return {"n": 0, "p50": 0, "p99": 0, "max": 0}
    v = sorted(ring[:k])
    return {"n": k, "p50": round(v[k // 2] * 1e6, 1),
            "p99": round(v[min(k - 1, int(k * 0.99))] * 1e6, 1), "max": round(v[-1] * 1e6, 1)}


def recorder_options(environ):
    """``(ring on, ring bytes, always-record mode)`` from the environment:
    ``CONMUX_FLIGHT_RECORDER`` (KiB per pane, ``0`` / ``off``: no ring;
    default 2048) and ``CONMUX_ALWAYS_RECORD`` (``diff`` or ``stream``)."""
    ring_on, size = True, recorder.DEFAULT_RING
    v = environ.get("CONMUX_FLIGHT_RECORDER", "").strip().lower()
    if v in ("0", "off", "no", "false"):
        ring_on = False
    elif v:
        try:
            size = max(recorder.MIN_RING, int(v) << 10)
        except ValueError:
            pass
    always = environ.get("CONMUX_ALWAYS_RECORD", "").strip().lower()
    return ring_on, size, (always if always in recorder.MODES else None)


def _no_op(signum, frame):
    """A Python-level handler, so the C handler writes to the wakeup fd."""


UI_MODULES = ("app", "widgets", "menus", "forms", "themes", "i18n", "transport", "keyboard")


def ui_modules():
    """The UI modules of console_ui loaded in this process (must be none)."""
    return [m for m in UI_MODULES if "console_ui." + m in sys.modules]


def rss_kb(pid="self"):
    try:
        with open("/proc/%s/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0
