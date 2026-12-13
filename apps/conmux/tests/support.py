"""Test helpers shared by the server and client tests (Linux only).

    env = TempEnv()                   # fresh XDG_RUNTIME_DIR / XDG_STATE_HOME under /tmp
    srv = ServerProc(env, "t")        # python3 -m conmux.server --foreground, waits for ready
    c = RawClient(srv.socket)         # raw protocol client on proto.Reader/Writer
    c.hello(size=(80, 25))
    ok, res = c.command("new", spawn(env, command=["sh"]))
    c.wait(lambda: c.layout is not None)
    seq = c.key(res["pane"], "a")
    c.wait(lambda: c.acks.get(res["pane"], 0) >= seq)
    c.text(res["pane"])               # the pane's mirror as strings
    srv.stop()

Everything waits on a selector with a deadline; nothing sleeps. Every
process a helper starts is stopped by ``close``/``stop`` (call them from
``addCleanup``); only pids the test itself started are signalled.

Process hygiene (Linux). ``TempEnv.close`` stops whatever still runs in
that environment (a process whose environment holds a path under the
env's root, e.g. its ``XDG_RUNTIME_DIR``): job hosts and PTY hosts first
(a PTY host restarts a server it sees die), then servers, then the rest
(pane processes), and waits until they are gone. The first ``TempEnv`` or
``child_env`` of a test module arms a module guard (``addModuleCleanup``):
at the end of the module it fails the module, naming each process the
module started that is still alive, and stops it. It looks only at
processes started since the previous module ended that carry this test
process's per-module token (``CONMUX_TEST_OWNER``, inherited through every
exec), hold a path under one of the module's ``TempEnv`` roots, or are
children of this process. ``leakcheck.py`` measures the same per module.
"""
import os
import select
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(PKG))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if PKG not in sys.path:
    sys.path.insert(0, PKG)

from conmux import proto  # noqa: E402

LINUX = sys.platform.startswith("linux")
TIMEOUT = 20.0


def child_env(env=None, **extra):
    arm_guard()
    out = dict(os.environ)
    for k in ("CONMUX", "CONMUX_PANE"):
        out.pop(k, None)
    sep = os.pathsep
    out["PYTHONPATH"] = sep.join([ROOT, PKG] + ([out["PYTHONPATH"]] if out.get("PYTHONPATH") else []))
    if env is not None:
        out["XDG_RUNTIME_DIR"] = env.runtime
        out["XDG_STATE_HOME"] = env.state
        out["XDG_CONFIG_HOME"] = env.config
    out.update(extra)
    return out


class TempEnv(object):
    """Fresh runtime and state directories under /tmp, removed by close()."""

    def __init__(self):
        arm_guard()
        self._since = pid_set() if LINUX else set()
        self.root = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        _GUARD["roots"].append(self.root)
        self.runtime = os.path.join(self.root, "run")
        self.state = os.path.join(self.root, "state")
        self.config = os.path.join(self.root, "xdg-config")
        os.mkdir(self.runtime, 0o700)
        os.mkdir(self.config, 0o700)
        self._saved = {}

    def apply(self):
        """Set the variables in this process too (for conmux.paths)."""
        for k, v in (("XDG_RUNTIME_DIR", self.runtime), ("XDG_STATE_HOME", self.state),
                     ("XDG_CONFIG_HOME", self.config)):
            self._saved[k] = os.environ.get(k)
            os.environ[k] = v

    def restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._saved = {}

    def socket(self, name):
        return os.path.join(self.runtime, "conmux", name + ".sock")

    def statedir(self):
        return os.path.join(self.state, "conmux")

    def configdir(self):
        return os.path.join(self.config, "conmux")

    def pids(self):
        """Live processes of this environment (started since it was made)."""
        return env_pids([self.root], since=self._since)

    def stop_processes(self, timeout=TIMEOUT):
        """Stop what still runs in this environment, hosts first; return
        the ``(pid, command line)`` of what had to be stopped."""
        if not LINUX:
            return []
        return stop_ordered(self.pids, timeout)

    def close(self):
        self.restore()
        self.stop_processes()
        shutil.rmtree(self.root, ignore_errors=True)


def wait_fd(fd, timeout):
    """True when ``fd`` became readable within ``timeout``."""
    r, _w, _x = select.select([fd], [], [], timeout)
    return bool(r)


class ServerProc(object):
    """``python3 -m conmux.server --foreground`` as a subprocess, ready on
    return (it waits for the readiness byte on a pipe)."""

    def __init__(self, env, name="t", extra_env=None, timeout=TIMEOUT):
        self.env = env
        self.name = name
        self.socket = env.socket(name)
        self.log_path = os.path.join(env.root, "server-%s.log" % name)
        r, w = os.pipe()
        log = open(self.log_path, "ab")
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "conmux.server", "--foreground", "--name", name,
                 "--ready-fd", str(w)],
                pass_fds=(w,), env=child_env(env, **(extra_env or {})),
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=env.root)
        finally:
            log.close()
            os.close(w)
        try:
            ok = wait_fd(r, timeout) and os.read(r, 1) == b"R"
        finally:
            os.close(r)
        if not ok:
            self.stop()
            raise AssertionError("server did not start:\n" + self.log())
        self.pid = self.proc.pid

    def log(self):
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def alive(self):
        return self.proc.poll() is None

    def wait(self, timeout=TIMEOUT):
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def host_pid(self):
        """The pid of this server's PTY host (X9), or None."""
        pids = host_pids(self.env.runtime, self.name)
        return pids[0] if pids else None

    def stop(self, timeout=10.0):
        """SIGTERM, then SIGKILL; returns the exit status. A PTY host that
        outlives its server (it restarted one after a crash, X9.3) is
        stopped too: the server it restarted gets SIGTERM (a clean stop
        tells the host to quit), then what is left of this server name is
        killed, hosts first, and waited for."""
        if self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGTERM)
            except OSError:
                pass
            try:
                status = self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                status = self.proc.wait()
        else:
            status = self.proc.wait()
        if LINUX:
            stop_server(self.env.runtime, self.name, timeout)
        return status


def spawn(env=None, cwd=None, **extra):
    """Args for new / new-window / split: cwd, env list, extras."""
    return proto.spawn_args(cwd or (env.root if env is not None else "/"), {}, **extra)


class Refused(Exception):
    pass


class RawClient(object):
    """A protocol client for tests: a non-blocking socket, proto.Reader and
    Writer, one cellcodec.Mirror per pane. ``pump(timeout)`` handles what
    arrives; ``wait(pred)`` pumps until ``pred()`` is true."""

    def __init__(self, path, timeout=TIMEOUT, connect=True):
        self.path = path
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if connect:
            self.sock.connect(path)
        self.sock.setblocking(False)
        self.reader = proto.Reader(self.sock, accept=proto.SERVER_TYPES)
        self.writer = proto.Writer(self.sock)
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.sock, selectors.EVENT_READ)
        self.mirrors = {}
        self.acks = {}
        self.frames = []            # (pane, recv time, ack, nrows, full, nbytes, shift)
        self.keep_frames = True
        self.layout = None
        self.layouts = 0
        self.titles = {}
        self.bells = []
        self.exits = {}
        self.toasts = []
        self.clipboard = []
        self.replies = {}
        self.pages = {}
        self.error = None
        self.welcome = None
        self.closed = False
        self._req = 0
        self._seq = 0
        self.on_frame = None

    # ---- sending ----
    def send(self, mtype, payload=b""):
        self.writer.send(mtype, payload)
        deadline = time.monotonic() + self.timeout
        while self.writer.pending:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("socket stayed full")
            select.select([], [self.sock], [], left)
            self.writer.flush()

    def hello(self, size=(80, 25), session=None, mode="attach", readonly=False, **info):
        d = {"client": "test", "mode": mode, "readonly": readonly}
        if size is not None:
            d["size"] = list(size)
        if session is not None:
            d["session"] = session
        d.update(info)
        self.send(proto.HELLO, proto.encode_hello(d))
        self.wait(lambda: self.welcome is not None or self.error is not None, what="WELCOME")
        if self.error is not None:
            raise Refused(self.error)
        if mode == "attach" and self.welcome.get("session") is not None:
            self.wait(lambda: self.layout is not None, what="LAYOUT")
        return self.welcome

    def command(self, name, args=None, wait=True):
        self._req += 1
        req = self._req
        self.send(proto.COMMAND, proto.encode_command(req, name, args or {}))
        if not wait:
            return req
        self.wait(lambda: req in self.replies, what="REPLY to %s" % name)
        return self.replies.pop(req)

    def ok(self, name, args=None):
        ok, res = self.command(name, args)
        if not ok:
            raise AssertionError("%s failed: %r" % (name, res))
        return res

    def next_seq(self):
        self._seq += 1
        return self._seq

    def input(self, pane, event, seq=None):
        seq = self.next_seq() if seq is None else seq
        self.send(proto.INPUT, proto.encode_input(pane, seq, event))
        return seq

    def key(self, pane, name):
        return self.input(pane, name)

    def type(self, pane, text):
        seq = 0
        for ch in text:
            seq = self.input(pane, "ENTER" if ch == "\r" else ch)
        return seq

    def paste(self, pane, text):
        return self.input(pane, ("PASTE", text))

    def resize(self, cols, rows):
        self.send(proto.RESIZE, proto.encode_resize(cols, rows))

    def page(self, pane, first, count):
        self._req += 1
        req = self._req
        self.send(proto.SCROLLBACK_REQ, proto.encode_page_req(req, pane, first, count))
        self.wait(lambda: req in self.pages or req in self.replies, what="page")
        if req in self.replies:
            return None, self.replies.pop(req)
        return self.pages.pop(req), None

    def search(self, pane, pattern, start=0, flags=0, max_hits=1000):
        self._req += 1
        req = self._req
        self.send(proto.SCROLLBACK_REQ, proto.encode_search_req(req, pane, pattern, start, flags, max_hits))
        self.wait(lambda: req in self.replies, what="search")
        return self.replies.pop(req)

    def detach(self):
        self.send(proto.DETACH, b"")

    # ---- receiving ----
    def pump(self, timeout=0.0):
        """Handle what arrives within ``timeout``; False once closed."""
        if self.closed:
            return False
        if not self.sel.select(timeout):
            return True
        try:
            for mtype, payload in self.reader.read():
                self._handle(mtype, payload)
        except ConnectionError:
            self.closed = True
            return False
        if self.reader.eof:
            self.closed = True
            return False
        return True

    def wait(self, pred, timeout=None, what="condition"):
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while not pred():
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("timed out waiting for %s" % what)
            if not self.pump(left) and not pred():
                raise AssertionError("connection closed waiting for %s (error %r)" % (what, self.error))
        return True

    def drain(self, quiet=0.1, limit=None):
        """Pump until nothing arrived for ``quiet`` seconds."""
        end = None if limit is None else time.monotonic() + limit
        while self.sel.select(quiet):
            if not self.pump(0):
                return
            if end is not None and time.monotonic() > end:
                return

    def _handle(self, mtype, payload):
        from console_ui import cellcodec
        if mtype == proto.PANE_ROWS:
            pane, frame = proto.decode_pane_rows(payload)
            m = self.mirrors.get(pane)
            if m is None:
                m = self.mirrors[pane] = cellcodec.Mirror()
            ys = m.apply(frame)
            self.acks[pane] = max(self.acks.get(pane, 0), m.ack)
            now = time.monotonic()
            if self.keep_frames:
                self.frames.append((pane, now, m.ack, len(ys), m.full, len(frame), m.shift))
            if self.on_frame is not None:
                self.on_frame(pane, m, ys, len(frame), now)
        elif mtype == proto.LAYOUT:
            self.layout = proto.decode_layout(payload)
            self.layouts += 1
        elif mtype == proto.WELCOME:
            self.welcome = proto.check_welcome(mtype, payload)[3]
        elif mtype == proto.REPLY:
            req, ok, result = proto.decode_reply(payload)
            self.replies[req] = (ok, result)
        elif mtype == proto.SCROLLBACK_PAGE:
            req, pane, oldest, frame = proto.decode_scrollback_page(payload)
            m = cellcodec.Mirror()
            m.apply(frame)
            self.pages[req] = (oldest, m)
        elif mtype == proto.TITLE:
            pane, title = proto.decode_title(payload)
            self.titles[pane] = title
        elif mtype == proto.BELL:
            self.bells.append(proto.decode_bell(payload))
        elif mtype == proto.PANE_EXIT:
            pane, status = proto.decode_pane_exit(payload)
            self.exits[pane] = status
        elif mtype == proto.TOAST:
            self.toasts.append(proto.decode_toast(payload))
        elif mtype == proto.CLIPBOARD:
            self.clipboard.append(proto.decode_clipboard(payload))
        elif mtype == proto.ERROR:
            self.error = proto.decode_error(payload)
        else:
            proto.decode(mtype, payload)

    # ---- reading the mirrors ----
    def text(self, pane):
        m = self.mirrors[pane]
        return ["".join(r[0][:m.cols]).rstrip() for r in m.rows]

    def screen(self, pane):
        return "\n".join(self.text(pane))

    def wait_text(self, pane, needle, timeout=None):
        self.wait(lambda: pane in self.mirrors and needle in self.screen(pane),
                  timeout, what="%r in pane %d" % (needle, pane))

    def close(self):
        try:
            self.sel.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.closed = True


def wait_exit(pid, timeout=TIMEOUT):
    """True when process ``pid`` (any, not only a child) is gone within
    ``timeout``: a pidfd becomes readable when it exits."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    try:
        return wait_fd(fd, timeout)
    finally:
        os.close(fd)


def proc_cpu_ticks(pid):
    """utime + stime of ``pid`` in clock ticks."""
    with open("/proc/%d/stat" % pid) as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def rss_kb(pid):
    with open("/proc/%d/status" % pid) as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def pid_set():
    """The pids alive now (to look only at processes started later)."""
    return set(int(d) for d in os.listdir("/proc") if d.isdigit())


def _stat(pid):
    """``(state, ppid, start ticks)`` of ``pid``, or None when it is gone."""
    st = _read("/proc/%d/stat" % pid)
    if not st:
        return None
    try:
        f = st.rsplit(b")", 1)[1].split()
        return f[0].decode(), int(f[1]), int(f[19])
    except (IndexError, ValueError):
        return None


def alive(pid):
    """True while ``pid`` runs (a zombie has ended)."""
    st = _stat(pid)
    return st is not None and st[0] not in ("Z", "X")


def proc_cmdline(pid):
    return (_read("/proc/%d/cmdline" % pid) or b"").replace(b"\0", b" ").strip().decode(
        "utf-8", "replace")


def pids_with_env(var, value, needle=b"conmux.server"):
    """Pids of this user's live processes whose environment has
    ``var=value`` and whose command line holds ``needle`` (to find a
    daemon a test started through ``server.start``)."""
    out = []
    want = ("%s=%s" % (var, value)).encode()
    me = str(os.getpid())
    for d in os.listdir("/proc"):
        if not d.isdigit() or d == me:
            continue
        cmd = _read("/proc/%s/cmdline" % d)
        if cmd is None or needle not in cmd:
            continue
        envb = _read("/proc/%s/environ" % d)
        if envb is not None and want in envb.split(b"\0") and alive(int(d)):
            out.append(int(d))
    return out


#: the command line of a PTY host (``conmux.ptyhost``, X9) starts so
HOST_TITLE = b"conmux-ptyhost\0"


def _named(cmd, name):
    return name is None or (b"\0--name\0" + name.encode() + b"\0") in cmd


def host_pids(runtime, name=None):
    """Pids of the PTY hosts of the servers on the private ``runtime`` dir
    (of server ``name`` only when given)."""
    needle = HOST_TITLE + (b"-L\0" + name.encode() + b"\0" if name else b"")
    return pids_with_env("XDG_RUNTIME_DIR", runtime, needle=needle)


def jobhost_pids(runtime, name=None):
    """Pids of the job hosts (``conmux.jobhost``) on the private ``runtime``
    dir (of server ``name`` only when given)."""
    return [pid for pid in pids_with_env("XDG_RUNTIME_DIR", runtime, needle=b"conmux.jobhost")
            if _named(_read("/proc/%d/cmdline" % pid) or b"", name)]


def server_pids(runtime, name=None):
    """Pids of the servers on the private ``runtime`` dir (``name`` only)."""
    return [pid for pid in pids_with_env("XDG_RUNTIME_DIR", runtime)
            if _named(_read("/proc/%d/cmdline" % pid) or b"", name)]


def _kind(pid):
    """0: a host (PTY host or job host: stopped first, a PTY host restarts
    a server it sees die), 1: a server, 2: anything else (panes)."""
    cmd = _read("/proc/%d/cmdline" % pid) or b""
    if cmd.startswith(HOST_TITLE) or b"conmux.jobhost" in cmd:
        return 0
    if b"conmux.server" in cmd:
        return 1
    return 2


def _signal(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def wait_all(pids, timeout=TIMEOUT):
    """Wait (a pidfd each, one deadline) until every pid has exited;
    returns the pids still running."""
    fds = {}
    for pid in pids:
        try:
            fds[os.pidfd_open(pid)] = pid
        except OSError:
            pass
    end = time.monotonic() + timeout
    try:
        while fds:
            left = end - time.monotonic()
            if left <= 0:
                break
            r, _w, _x = select.select(list(fds), [], [], left)
            for fd in r:
                os.close(fd)
                del fds[fd]
    finally:
        for fd in fds:
            os.close(fd)
    return sorted(fds.values())


def kill_pids(pids, timeout=TIMEOUT):
    """SIGKILL the recorded ``pids`` that still run and wait for them;
    returns the pids still running."""
    pids = [p for p in pids if alive(p)]
    _signal(pids, signal.SIGKILL)
    return wait_all(pids, timeout)


def stop_ordered(find, timeout=TIMEOUT, polite=True):
    """Stop the processes ``find()`` returns, and what turns up meanwhile:
    hosts first, then servers (SIGTERM, a clean shutdown, when ``polite``;
    SIGKILL after a grace or at once), then the rest (SIGKILL), each group
    waited for. Returns ``[(pid, command line)]`` of what was stopped."""
    stopped = []
    seen = set()
    for _round in range(20):
        pids = [p for p in find() if alive(p)]
        if not pids:
            break
        cmds = dict((p, proc_cmdline(p)) for p in pids)
        groups = ([], [], [])
        for p in pids:
            groups[_kind(p)].append(p)
        for kind, group in enumerate(groups):
            if not group:
                continue
            if polite and kind < 2:
                _signal(group, signal.SIGTERM)
                group = wait_all(group, 2.0 if kind == 0 else 5.0)
            _signal(group, signal.SIGKILL)
            wait_all(group, timeout)
        stopped.extend((p, cmds[p]) for p in pids if p not in seen)
        seen.update(pids)
    return stopped


def kill_conmux(runtime, name=None, timeout=TIMEOUT):
    """SIGKILL what a test started on its private ``runtime`` dir and wait
    until it is gone: the job hosts and PTY hosts first (a host restarts a
    server it sees die), then the servers (of server ``name`` only when
    given), and without ``name`` every other process of that dir too (the
    panes). Returns ``[(pid, command line)]`` of what was killed."""
    def find():
        out = host_pids(runtime, name) + jobhost_pids(runtime, name) + server_pids(runtime, name)
        if name is None:
            out += [p for p in pids_with_env("XDG_RUNTIME_DIR", runtime, needle=b"")
                    if p not in out]
        return out
    return stop_ordered(find, timeout, polite=False)


def stop_server(runtime, name, timeout=10.0):
    """After server ``name`` exited or was killed: a PTY host still there
    restarted it (X9.3) or is about to quit. A server it restarted gets
    SIGTERM (its clean shutdown tells the host to quit); what is left of
    the name after ``timeout`` is killed, hosts first."""
    hosts = host_pids(runtime, name)
    servers = server_pids(runtime, name)
    if hosts:
        _signal(servers, signal.SIGTERM)
        if not wait_all(hosts + servers, min(timeout, 5.0)):
            return []
    elif not servers:
        return []
    return kill_conmux(runtime, name)


# ---- the module guard ----------------------------------------------------------------
#: the variable that carries this test process's per-module token to every
#: process a test starts (``child_env`` and the daemons copy ``os.environ``)
OWNER_VAR = "CONMUX_TEST_OWNER"
#: seconds the guard gives a process that is already on its way out
GUARD_GRACE = 3.0
_GUARD = {"armed": False, "roots": [], "since": set(), "token": None}


def _reset_guard():
    _GUARD["roots"] = []
    _GUARD["since"] = pid_set() if LINUX else set()
    _GUARD["token"] = "%d-%s" % (os.getpid(), os.urandom(6).hex())
    os.environ[OWNER_VAR] = _GUARD["token"]


def env_pids(roots=(), since=None, token=None, children=False):
    """Live processes (not this one) that belong to a test's private
    environment: their environment holds a value equal to or under one of
    ``roots`` (a ``TempEnv``'s ``XDG_RUNTIME_DIR`` / ``XDG_STATE_HOME``,
    ...) or ``OWNER_VAR=token``; with ``children`` also this process's own
    children. Only pids not in ``since`` (taken before) are looked at."""
    me = os.getpid()
    rb = [os.fsencode(r) for r in roots]
    want = (OWNER_VAR + "=" + token).encode() if token else None
    out = []
    for pid in sorted(pid_set() - (since or set())):
        if pid == me:
            continue
        st = _stat(pid)
        if st is None or st[0] in ("Z", "X"):
            continue
        if children and st[1] == me:
            out.append(pid)
            continue
        envb = _read("/proc/%d/environ" % pid)
        if not envb:
            continue
        for item in envb.split(b"\0"):
            if want is not None and item == want:
                out.append(pid)
                break
            v = item.partition(b"=")[2]
            if v and any(v == r or v.startswith(r + b"/") for r in rb):
                out.append(pid)
                break
    return out


def describe(pids):
    """One line per pid: pid, age, command line, for a failure message."""
    try:
        with open("/proc/uptime") as f:
            up = float(f.read().split()[0])
    except (OSError, ValueError):
        up = None
    hz = os.sysconf("SC_CLK_TCK")
    lines = []
    for pid in pids:
        st = _stat(pid)
        age = "?" if st is None or up is None else "%.1f s" % (up - st[2] / float(hz))
        lines.append("  pid %d (age %s): %s" % (pid, age, proc_cmdline(pid)[:200]))
    return "\n".join(lines)


def arm_guard():
    """Register the module guard for the test module that runs now (once
    per module; called by ``TempEnv`` and ``child_env``)."""
    if not LINUX or _GUARD["armed"]:
        return
    _GUARD["armed"] = True
    unittest.addModuleCleanup(module_guard)


def module_guard(grace=GUARD_GRACE):
    """Module cleanup: fail when a process the module started still runs
    (it is stopped, hosts first, and named in the failure)."""
    _GUARD["armed"] = False
    roots, since, token = list(_GUARD["roots"]), _GUARD["since"], _GUARD["token"]

    def find():
        return env_pids(roots, since=since, token=token, children=True)
    try:
        left = find()
        if left:
            wait_all(left, grace)
            left = find()
        if not left:
            return
        text = describe(left)
        stop_ordered(find)
    finally:
        _reset_guard()
    raise AssertionError("%d process(es) started by this test module still ran at its end "
                         "(now stopped):\n%s" % (len(left), text))


if LINUX:
    _reset_guard()
