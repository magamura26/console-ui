"""Remote panels (F7.8): one panel of a file-manager pane shows a directory
on another host.

    RemoteManager   ``app.fm.remote``: the connections to other hosts of this
                    client, by ``(host, server)``; the host prompt (hosts used
                    before are offered, kept in ``hosts.json`` beside the hotlist); connect,
                    reconnect, drop; what a lost link does to the panels
    RemoteHost      one connection: ``ssh -T HOST conmux proxy -L NAME --start``
                    through ``sshlink.SshConnection`` (the code of ``attach
                    --ssh``: the host is validated and follows ``--``, the
                    server name and extra ssh options are validated, the remote
                    command is words that were checked), HELLO with ``mode:
                    "files"`` (no session, no pane: the remote server's
                    file-system and job services only), an ``FsLink`` for the
                    panel's rows, viewer and writes and a ``JobsClient`` for
                    the jobs on that host
    PlaceholderSource
                    what a remote panel shows while there is no link: one row
                    and the title "remote: HOST (not connected)"

The terminal and ssh. ssh asks for passwords and host keys on ``/dev/tty``.
Until the remote WELCOME arrives the terminal belongs to ssh: ``connect``
runs inside ``app.suspend()`` (raw mode, mouse reporting and the alternate
screen are given back exactly as when the client quits, and taken again
afterwards with a full repaint), ssh's own messages on standard error are
passed to the terminal as they come (``SshConnection.handshake``), and the
handshake is the only blocking step: at most ``sshlink.HANDSHAKE_TIMEOUT``
seconds, Ctrl+C ends it. While it waits the client's loop does not run; the
server of the pane drops its frames for a client that does not read
(``CLIENT_QUEUE_PAUSE``) and sends a fresh picture afterwards, so nothing
is lost and nothing is left half done: the panel that asked is still the old
one until the listing of the new one is in.

What lives where. The connection is the client's: the server never opens ssh
connections. The model of the pane records ``remote: {host, server, by}`` of a
side next to its path; ``by`` is the client id of the connection that holds
the link (the server clears it when that client goes). A client that attaches
and learns of a remote side nobody holds reconnects (asking ssh again if
needed); one that finds it held by another client shows "not connected here"
and connects only when asked (Enter on the row, Ctrl+R, the command).
"""
import os
import sys

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import fm_model as M
from conmux import paths
from conmux import proto as P
from conmux import sshlink
from conmux import usermenu as U
from conmux.client_conn import ServerGone

__all__ = ["KEEP", "RemoteManager", "RemoteHost", "PlaceholderSource", "commands"]

#: ``FmCtl.open_dir(host=KEEP)``: stay on the host the panel is on
KEEP = object()
#: hosts kept in hosts.json
MAX_HOSTS = 30


def label(host, server):
    """``host`` or ``host (server)`` for the title and the messages."""
    return host if server == paths.DEFAULT_NAME else "%s (%s)" % (host, server)


class LinkApp(object):
    """The "app" an ``FsLink`` or a ``JobsClient`` of a remote connection
    sees: ``conn`` is that connection, a lost link is the host's, toasts
    name the host; everything else is the real app's."""

    def __init__(self, host):
        self.host = host
        self.app = host.mgr.app

    @property
    def conn(self):
        return self.host.conn

    def lost(self, reason, retry=False):
        self.host.lost(reason)

    def _after_send(self):
        self.host.after_send()

    def toast(self, text, role="info", secs=3):
        self.app.toast("[%s] %s" % (self.host.host, text), role, secs)

    def __getattr__(self, name):
        return getattr(self.app, name)


class PlaceholderSource(object):
    """A ``FileList`` row source with one row: there is no link to the host
    (yet, any more, or here). Enter on the row, Ctrl+R or the command
    "Connect" connects."""

    is_placeholder = True
    lid = None
    wid = None
    total_size = None
    loading = False
    gen = 0
    epoch = 0
    closed = False
    info = {}

    def __init__(self, rhost, path, why=None, here=False):
        self.rhost = rhost
        self.path = path
        self.why = why
        self.here = here
        self.state = P.LS_DONE
        self.text = self._text()

    def _text(self):
        r = self.rhost
        if self.why:
            return "not connected: %s (Enter connects)" % safe_line(self.why)
        if self.here:
            return "not connected here: another client holds the link (Enter connects)"
        return "not connected (Enter connects)"

    def count(self):
        return 1

    def row(self, i):
        return (self.text, None, None, None, WF.SPECIAL) if i == 0 else None

    def want(self, first, n):
        pass

    def index_of(self, name):
        return 0 if name == self.text else None

    def find_prefix(self, prefix, start, forward):
        return None

    def names_matching(self, mask):
        return []

    def names(self, mask, cb, files_only=False):
        cb(True, [])

    def sort(self, key, descending=False, dirs_first=True):
        pass

    def set_hide_dot(self, on):
        pass

    def refresh(self):
        self.rhost.mgr.connect_soon(self.rhost)

    def totals(self):
        return None

    def open(self):
        pass

    def close(self):
        self.closed = True

    def set_dir_size(self, *a, **kw):
        pass


def safe_line(text):
    return CF.vis(str(text))[:160]


# ---- one connection --------------------------------------------------------------------

class RemoteHost(object):
    """One host of this client (see the module text). Exists from the first
    time a panel names it; ``up`` while the connection lives."""

    def __init__(self, mgr, host, server):
        from conmux.client_fm import FsLink
        self.mgr = mgr
        self.host = host
        self.server = server
        self.conn = None
        self.up = False
        self.home = "/"
        self.welcome = {}
        self.why = None             # why the link is down, once it was up or failed
        self.attempted = False      # an automatic connect was tried
        self.connecting = False
        self.errfd = None
        self.flush_timer = None
        self.tag = "r%d" % mgr.next_tag()
        self.app = LinkApp(self)
        self.link = FsLink(self.app)
        self.jobs = CJ.JobsClient(self.app)
        self.jobs.rhost = self
        self.jobs.listeners.append(self._mirror)
        self.mirrored = set()
        self.bytes_in = 0           # bytes received on this link (FS and JOB)

    @property
    def name(self):
        return label(self.host, self.server)

    def spec(self, by=0):
        return {"host": self.host, "server": self.server, "by": by}

    # ---- connect -----------------------------------------------------------------
    def connect(self):
        """Open the connection (modal: the terminal is ssh's until WELCOME).
        ``(True, None)`` or ``(False, message)``."""
        if self.up:
            return True, None
        app = self.mgr.app
        try:
            argv = sshlink.ssh_argv(self.host, self.server, self.mgr.ssh_options(), start=True)
        except sshlink.SshError as e:
            return self._fail(str(e))
        try:
            conn = sshlink.SshConnection.spawn(argv, self.host)
        except OSError as e:
            return self._fail("cannot run %s: %s" % (argv[0], e.strerror or e))
        self.connecting = True
        try:
            try:
                with app.suspend():
                    sys.stderr.write("conmux: connecting to %s ...\n" % self.host)
                    sys.stderr.flush()
                    welcome = conn.handshake(
                        mode="files", readonly=app.readonly,
                        caps=P.CAP_FS | P.CAP_JOBS)
            except P.Refused as e:
                conn.close(0.2)
                return self._fail(sshlink.refused_message(e, self.host))
            except sshlink.RemoteNoise as e:
                conn.close(0.2)
                return self._fail(str(e))
            except (ServerGone, P.ProtocolError) as e:
                conn.close(0.2)
                text = getattr(e, "reason", None) or str(e)
                line = conn.last_err_line()         # ssh's last words (the terminal showed them)
                if line and line not in text:
                    text += ": " + line
                return self._fail(text)
            except KeyboardInterrupt:
                conn.close(0.2)
                return self._fail("interrupted")
        finally:
            self.connecting = False
        if not (conn.caps or 0) & P.CAP_FS:
            conn.close(0.2)
            return self._fail("conmux on %s has no file-system service (it did not offer CAP_FS): "
                              "update conmux there" % self.host)
        self.conn = conn
        self.up = True
        self.why = None
        self.welcome = welcome
        home = welcome.get("home")
        self.home = home if isinstance(home, str) and home.startswith("/") else "/"
        self.link.reset()
        self.jobs.reconnected()
        app.add_reader(conn.sock, self.on_readable)
        if conn.errfd is not None and not conn.err_eof:
            app.add_reader(conn.errfd, self._on_err)
            self.errfd = conn.errfd
        self.mgr.remember(self)
        return True, None

    def _fail(self, message):
        self.why = message
        self.attempted = True
        return False, message

    def _on_err(self):
        conn = self.conn
        if conn is not None and conn.read_err() and self.errfd is not None:
            try:
                self.mgr.app.remove_reader(self.errfd)
            except (OSError, ValueError):
                pass
            self.errfd = None

    # ---- messages ----------------------------------------------------------------
    def on_readable(self):
        conn = self.conn
        if conn is None or conn.closed:
            return
        try:
            for mtype, payload in conn.messages():
                self.bytes_in += len(payload) + P.HEADER_SIZE
                if mtype in P.FS_SERVER_TYPES:
                    self.link.on_message(mtype, payload)
                elif mtype in P.JOB_SERVER_TYPES:
                    self.jobs.on_message(mtype, payload)
                elif mtype == P.ERROR:
                    code, message, _d = P.decode_error(payload)
                    self.lost("the server on %s: %s" % (self.host, safe_line(message)))
                    return
                if conn.closed or conn is not self.conn:
                    return
        except ServerGone as e:
            self.lost(e.reason)
            return
        except P.ProtocolError as e:
            self.lost("protocol error from %s: %s" % (self.host, e))
            return
        self.mgr.app.invalidate()
        self.after_send()

    def after_send(self):
        """Queued output goes out when the link takes it: here, and after
        every message that arrives (an answer means the other side has read);
        a short timer only as long as something is still queued."""
        conn = self.conn
        if conn is None or conn.closed or not conn.pending:
            return
        try:
            conn.flush()
        except ServerGone as e:
            self.lost(e.reason)
            return
        if conn.pending and self.flush_timer is None:
            self.flush_timer = self.mgr.app.call_later(
                0.001 if conn.writer.queued > 65536 else 0.005, self._flush_again)

    def _flush_again(self):
        self.flush_timer = None
        self.after_send()

    def send_ok(self):
        return self.up and self.conn is not None and not self.conn.closed

    # ---- the link ends -------------------------------------------------------------
    def lost(self, reason, quiet=False):
        """The link is gone (ssh ended, the server went, a protocol error):
        panels show "not connected", transfers stop and can be resumed.
        ``quiet``: we closed it on purpose (nothing uses it any more)."""
        if not self.up and self.conn is None:
            return
        conn, self.conn = self.conn, None
        self.up = False
        self.why = reason
        app = self.mgr.app
        if conn is not None:
            for fd in (conn.sock, self.errfd):
                if fd is not None:
                    try:
                        app.remove_reader(fd)
                    except (OSError, ValueError):
                        pass
            self.errfd = None
            conn.closed = True
            try:
                conn.sock.close()
            except OSError:
                pass
            try:
                conn.reap()
            except Exception:  # noqa: BLE001 - nothing may stop the cleanup
                pass
        if self.flush_timer is not None:
            self.flush_timer.cancel()
            self.flush_timer = None
        self.link.reset()
        self.jobs.cbs.clear()
        self.jobs.watching = False
        self.jobs.loaded = False
        if not quiet:
            self.mgr.host_down(self, reason)

    def close(self):
        """Leave on purpose: the connection ends; what runs in the remote job
        host goes on."""
        conn = self.conn
        if conn is not None and not conn.closed:
            try:
                conn.detach()
            except (ServerGone, P.ProtocolError):
                pass
        self.lost("disconnected", quiet=True)
        if conn is not None:
            try:
                conn.close(0.2)
            except Exception:  # noqa: BLE001
                pass

    # ---- the jobs of that host in the local jobs table ---------------------------------
    def _mirror(self, s):
        """A job of the remote job host changed: the jobs panel (which shows
        ``app.fm.jobs``) gets a copy under ``r<n>:<id>``, marked with the
        host. Answers and controls go back through ``forward``."""
        jid = s.get("job")
        if jid is None:
            return
        key = "%s:%s" % (self.tag, jid)
        cp = dict(s)
        cp["job"] = key
        cp["host"] = self.host
        cp["rjob"] = jid
        loc = self.mgr.app.fm.jobs
        loc.forward[key] = _Forward(self.jobs, jid)
        loc.jobs[key] = cp
        self.mirrored.add(key)
        loc.changed()


class _Forward(object):
    """Controls and answers of a mirrored job go to the host's own client."""

    def __init__(self, client, rjid):
        self.client = client
        self.rjid = rjid

    def control(self, jid, action, value=None, cb=None):
        self.client.control(self.rjid, action, value, cb)

    def answer(self, jid, q, answer, all_=False, name=None):
        self.client.answer(self.rjid, q, answer, all_, name)


# ---- the manager ------------------------------------------------------------------------

class RemoteManager(object):
    """``app.fm.remote`` (see the module text)."""

    def __init__(self, fmc):
        self.fmc = fmc
        self.app = fmc.app
        self.hosts = {}             # (host, server) -> RemoteHost
        self._tag = 0
        self.xfers = None           # client_xfer.XferManager, made on first use

    def next_tag(self):
        self._tag += 1
        return self._tag

    # ---- hosts ------------------------------------------------------------------------
    def host_of(self, host, server=paths.DEFAULT_NAME):
        key = (host, server)
        rh = self.hosts.get(key)
        if rh is None:
            rh = self.hosts[key] = RemoteHost(self, host, server)
        return rh

    def for_spec(self, spec):
        """The ``RemoteHost`` of a model's ``remote`` (None: local)."""
        if spec is None:
            return None
        return self.host_of(spec["host"], spec["server"])

    def ssh_options(self):
        """Extra ssh options of the config (``fm.ssh_options``, a list of
        strings), validated like the ones of ``attach --ssh``."""
        cfg = self.app.cfg.get("fm") if isinstance(self.app.cfg, dict) else None
        opts = cfg.get("ssh_options") if isinstance(cfg, dict) else None
        if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
            return []
        return opts

    def remember(self, rh):
        """A host that connected goes to the front of the hosts the prompt
        offers (``hosts.json`` beside the hotlist)."""
        try:
            hosts = U.load_hosts()
        except U.UserMenuError:
            return
        hosts = [h for h in hosts if (h["host"], h["server"]) != (rh.host, rh.server)]
        hosts.insert(0, {"host": rh.host, "server": rh.server})
        try:
            U.save_hosts(hosts[:MAX_HOSTS])
        except OSError:
            pass

    # ---- the prompt ---------------------------------------------------------------------
    def ask_host(self):
        """The host prompt: ``(host, server)`` or None. Hosts used before are
        offered first."""
        app = self.app
        used = []
        try:
            used = U.load_hosts()
        except U.UserMenuError:
            pass
        host, server = "", paths.DEFAULT_NAME
        if used:
            items = ["New host..."] + [label(h["host"], h["server"]) for h in used]
            i = app.choose("Remote host", items)
            if i is None:
                return None
            if i > 0:
                host, server = used[i - 1]["host"], used[i - 1]["server"]
                return host, server
        fields = [{"id": "host", "kind": "text", "label": "Host:", "value": host},
                  {"id": "server", "kind": "text", "label": "Server:", "value": server}]

        def validate(v):
            try:
                sshlink.valid_host(v["host"].strip())
                paths.valid_name(v["server"].strip())
            except (sshlink.SshError, paths.PathError) as e:
                return str(e)
            return None
        vals = CF.run_form(app, "Remote host", fields,
                           ["[user@]host as ssh takes it (a Host alias of ssh_config too).",
                            "The remote conmux server is started when none runs."], validate)
        if vals is None:
            return None
        return vals["host"].strip(), vals["server"].strip()

    # ---- connecting -----------------------------------------------------------------------
    def ensure(self, rh):
        """Connect ``rh`` now when it is down; True when it is up."""
        if rh.up:
            return True
        if rh.connecting:
            return False
        ok, msg = rh.connect()
        if not ok:
            self.app.toast("%s: %s" % (rh.host, safe_line(msg)), "danger", 6)
            self.app.invalidate()
            return False
        return True

    def connect_soon(self, rh, auto=False):
        """From the loop, not from inside a draw or a key handler."""
        self.app.call_later(0, self._connect_now, rh)

    def _connect_now(self, rh):
        if rh.up or rh.connecting:
            return
        if self.ensure(rh):
            self.host_up(rh)

    def host_up(self, rh):
        """A link is up: every panel on that host lists its folder again."""
        for ctl in list(self.fmc.ctls.values()):
            for i in (0, 1):
                lst = ctl.list_of(i)
                st = ctl.state(lst)
                if st.host is rh and (lst.source is None or getattr(lst.source, "is_placeholder", False)
                                      or getattr(lst.source, "closed", False)):
                    path = st.path if st.path is not None else M.s2b(rh.home)
                    ctl.open_dir(lst, path, cursor=lst.cursor_name, host=rh)
        self.xfer_resume_hint(rh)
        self.app.invalidate()

    def host_down(self, rh, reason):
        """A link ended: its panels show the placeholder, its viewers go, its
        transfers stop (they can be resumed)."""
        app = self.app
        for ctl in list(self.fmc.ctls.values()):
            ctl.remote_lost(rh, reason)
        if self.xfers is not None:
            self.xfers.link_lost(rh, reason)
        for key in list(rh.mirrored):
            j = app.fm.jobs.jobs.get(key)
            if j is not None and j.get("state") not in CJ.ENDED:
                j["state"] = "interrupted"
        app.toast("link to %s ended: %s" % (rh.host, safe_line(reason)), "warning", 5)
        app.invalidate()

    def xfer_manager(self):
        """``client_xfer.XferManager`` (made on first use; it picks up the
        transfers an earlier run of this client left unfinished)."""
        if self.xfers is None:
            from conmux import client_xfer as CX
            self.xfers = CX.XferManager(self)
            self.xfers.load_interrupted()
        return self.xfers

    def xfer_resume(self, ctl):
        self.xfer_manager().resume_all()

    def xfer_resume_hint(self, rh):
        if self.xfers is not None:
            self.xfers.link_up(rh)

    def mkdir(self, ctl, lst, path, cb):
        """"Make folder" on a host: a ``mkdir`` job of that host's job host;
        ``cb(ok, result)`` when it ends."""
        rh = ctl.state(lst).host
        if rh is None or not rh.up or not rh.jobs.available:
            cb(False, {"message": "no link to the host or no job host there"})
            return
        job_once(rh.jobs, {"op": "mkdir", "target": M.b2s(path), "options": {}},
                 lambda ok, msg, jid=None: cb(ok, {} if ok else {"message": msg}))

    def gc(self):
        """Close the connection of a host no panel shows and no transfer
        uses (jobs started there go on in its job host)."""
        used = set()
        for ctl in self.fmc.ctls.values():
            for i in (0, 1):
                st = ctl.state(ctl.list_of(i))
                for h in (st.host, getattr(st.pending, "rhost", None)):
                    if h is not None:
                        used.add(h)
        busy = self.xfers.hosts_busy() if self.xfers is not None else set()
        for rh in list(self.hosts.values()):
            running = any(j.get("state") in CJ.LIVE for j in rh.jobs.jobs.values())
            if rh.up and rh not in used and rh not in busy and not running and not rh.connecting:
                rh.close()

    def close_all(self):
        """The client ends: transfers stop (their journals stay for a resume),
        the links close; what runs in a remote job host goes on."""
        if self.xfers is not None:
            self.xfers.stop_all("the client detached or quit")
        for rh in list(self.hosts.values()):
            if rh.up:
                rh.close()

    def panel_opened(self, panel):
        """The jobs panel is open: the jobs of every host this client is
        connected to are watched too, so that they show in it."""
        for rh in self.hosts.values():
            if rh.up:
                rh.jobs.panel = panel
                rh.jobs.dialog = True
                if not rh.jobs.update_watch():
                    rh.jobs.refresh_list()

    def panel_closed(self):
        for rh in self.hosts.values():
            rh.jobs.panel = None
            rh.jobs.dialog = False
            if rh.up:
                rh.jobs.update_watch()
                rh.jobs.maybe_dialog()

    def reconnect(self, ctl, lst):
        """Enter on the placeholder, Ctrl+R, the command."""
        st = ctl.state(lst)
        rh = st.host
        if rh is None:
            return
        if rh.up:
            self.host_up(rh)            # another panel connected it: this one lists again
            return
        self.connect_soon(rh)

    # ---- commands --------------------------------------------------------------------------
    def switch(self, ctl, lst):
        """"Remote host...": the host prompt, connect, show its home."""
        asked = self.ask_host()
        if asked is None:
            return
        host, server = asked
        rh = self.host_of(host, server)
        if not self.ensure(rh):
            return
        st = ctl.state(lst)
        if st.host is None:
            st.back = st.path
        self.host_up(rh)
        ctl.open_dir(lst, M.s2b(rh.home), host=rh)
        ctl.touch()

    def leave(self, ctl, lst):
        """Back to a folder of this machine (where the panel was before)."""
        st = ctl.state(lst)
        if st.host is None:
            self.app.toast("this panel shows a folder of this machine already", "info", 2)
            return
        back = st.back or M.s2b(os.environ.get("HOME") or "/")
        ctl.open_dir(lst, back, host=None)
        ctl.touch()


def job_once(jobs, spec, cb, want_id=False):
    """Start a job on ``jobs`` (a ``JobsClient``) and call ``cb(ok, message,
    job id)`` once when it has ended (``ok``: it finished without errors).
    The job is the user's own: its questions pop up as for any job."""
    box = {}

    def finish(j):
        if box.get("done"):
            return
        box["done"] = True
        try:
            jobs.listeners.remove(listener)
        except ValueError:
            pass
        ok = j.get("state") == "done" and not j.get("errors")
        msg = j.get("message") or ""
        if not ok and not msg:
            errs = jobs.errors.get(j.get("job"), [])
            msg = "%s: %s" % (errs[0][1], errs[0][2]) if errs else (j.get("state") or "failed")
        cb(ok, msg, j.get("job"))

    def listener(j):
        if j.get("job") == box.get("jid") and j.get("state") in CJ.ENDED:
            finish(j)

    def started(jid):
        box["jid"] = jid
        j = jobs.jobs.get(jid)
        if j is not None and j.get("state") in CJ.ENDED:
            finish(j)

    jobs.listeners.append(listener)

    def failed(message):
        if not box.get("done"):
            box["done"] = True
            try:
                jobs.listeners.remove(listener)
            except ValueError:
                pass
            cb(False, message, None)
    jobs.start(spec, {}, quiet=True, on_started=started, on_failed=failed)


def commands(c):
    """Registry entries (``client_fm.fm_commands`` passes its ``c``)."""
    def act(name, *args):
        return lambda a: a.fm.cmd(name, *args)
    return [
        c("fm-remote", "Remote &host...", "Panel", "ALT_F10", act("remote")),
        c("fm-remote-connect", "&Connect to the remote host", "Panel", "CTRL_SHIFT_F10",
          act("remote_connect"), _on_remote),
        c("fm-remote-local", "Back to a &local folder", "Panel", "ALT_F12", act("remote_leave"),
          _on_remote),
        c("fm-xfer-resume", "Resume host-to-host &transfers", "Commands", "CTRL_SHIFT_F5",
          act("xfer_resume")),
    ]


def _on_remote(app):
    fmc = getattr(app, "fm", None)
    ctl = fmc.active_ctl() if fmc is not None else None
    if ctl is None:
        return False
    return ctl.state(ctl.target()).host is not None
