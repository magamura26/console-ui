"""Shared helpers of the conmux benchmarks (X5.2). Linux only.

What is here: paths, a fresh environment per run (``Env``: private
XDG_RUNTIME_DIR / XDG_STATE_HOME / HOME / TMUX_TMPDIR under /tmp), the
conmux server (foreground, optionally under ``timed_server.py``) and its
control connection, the headless client process (``tests/mvp_client.py``),
programs on a PTY drained by this process (``PtyProc``: the bare PTY, a
tmux client, a real conmux client), tmux on a private socket, ``/proc``
readings, the test files (written before any clock starts), statistics.

Nothing here sleeps: every wait is ``select`` on descriptors with a
deadline (``pause`` waits on a pipe nobody writes).
"""
import json
import os
import random
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time

BENCH = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(BENCH)
ROOT = os.path.dirname(os.path.dirname(PKG))
for _p in (ROOT, PKG):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests import support  # noqa: E402
from conmux import control  # noqa: E402

DRIVER = os.path.join(PKG, "tests", "mvp_client.py")
TIMED_SERVER = os.path.join(BENCH, "timed_server.py")
EXP_SERVER = os.path.join(BENCH, "exp_server.py")
CLK = os.sysconf("SC_CLK_TCK")
TMUX = shutil.which("tmux")

_never_r, _never_w = os.pipe()


def pause(secs):
    """Wait ``secs`` seconds on a pipe nobody writes (no sleep call)."""
    end = time.monotonic() + secs
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        select.select([_never_r], [], [], left)


def header(title, method):
    """The plain-text head of a report: what runs, where, how."""
    lines = ["=" * 78, title, "=" * 78]
    lines.append("host: %s, python %s, uptime: %s" % (
        os.uname().release, sys.version.split()[0], uptime()))
    lines.append("tree: %s (%s)" % (ROOT, fs_type(ROOT)))
    lines.append("CONUI_CORE=%s (client backend: %s)" % (
        os.environ.get("CONUI_CORE", "auto"), core_backend()))
    lines.append("method: " + method.strip())
    return "\n".join(lines)


def core_backend(env=None):
    """``py`` or ``rust``: what console_ui loads with ``env``'s CONUI_CORE."""
    e = dict(os.environ if env is None else env)
    r = subprocess.run([sys.executable, "-c", "import console_ui; print(console_ui.core_backend())"],
                       env=support.child_env(None, **{"CONUI_CORE": e.get("CONUI_CORE", "auto")}),
                       capture_output=True, text=True)
    return r.stdout.strip() or "?"


def uptime():
    try:
        with open("/proc/loadavg") as f:
            return "load " + " ".join(f.read().split()[:3])
    except OSError:
        return "?"


def fs_type(path):
    best, kind = "", "?"
    try:
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                mnt, typ = parts[1], parts[2]
                if path.startswith(mnt) and len(mnt) > len(best):
                    best, kind = mnt, typ
    except OSError:
        pass
    return kind


# ---- statistics --------------------------------------------------------------------
def pct(values, p):
    if not values:
        return float("nan")
    s = sorted(values)
    k = min(len(s) - 1, max(0, int(round(p / 100.0 * (len(s) - 1)))))
    return s[k]


def median(values):
    return pct(values, 50)


def change(base, value):
    """``(difference, % change)`` of ``value`` against ``base``."""
    if not base:
        return value - base, float("nan")
    return value - base, (value - base) * 100.0 / base


def fmt_change(base, value, unit="", digits=1):
    d, p = change(base, value)
    return "%+.*f%s (%+.1f %%)" % (digits, d, unit, p)


# ---- /proc ------------------------------------------------------------------------
def cpu_ticks(pid):
    return support.proc_cpu_ticks(pid)


def rss_kb(pid):
    try:
        return support.rss_kb(pid)
    except OSError:
        return 0


def children(pid):
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                st = f.read()
        except OSError:
            continue
        if int(st[st.rindex(")") + 2:].split()[1]) == pid:
            out.append(int(d))
    return out


# ---- test files -------------------------------------------------------------------
ALPHA = "abcdefghijklmnopqrstuvwxyz0123456789 /._-"
MARK = "#@!END-OF-STREAM!@#"


def text_file(path, nbytes, width=(20, 120), seed=7, mark=True):
    """A plain text file of about ``nbytes``: lines of ``width`` printable
    ASCII characters (never wider than a 200-column pane), the last line
    ``MARK`` (characters the body never holds, so the marker is written
    whole when it reaches a screen). Written before any clock starts."""
    if os.path.exists(path) and os.path.getsize(path) >= nbytes:
        return path
    rng = random.Random(seed)
    pool = [("".join(rng.choice(ALPHA) for _ in range(rng.randint(*width))) + "\n").encode()
            for _ in range(5000)]
    block = b"".join(pool)
    with open(path + ".part", "wb") as f:
        n = 0
        while n < nbytes:
            f.write(block)
            n += len(block)
        if mark:
            f.write((MARK + "\n").encode())
    os.rename(path + ".part", path)
    return path


# ---- environment -----------------------------------------------------------------
class Env(object):
    """A private place for one run: runtime, state, config, HOME, tmux
    socket dir, all under one temp dir on /tmp (ext4 here)."""

    def __init__(self, tag="b"):
        self.root = tempfile.mkdtemp(prefix="cmbench-%s-" % tag, dir="/tmp")
        self.runtime = os.path.join(self.root, "run")
        self.state = os.path.join(self.root, "state")
        self.home = os.path.join(self.root, "home")
        self.config = os.path.join(self.root, "config")
        self.tmux = os.path.join(self.root, "tmux")
        for d in (self.runtime, self.home, self.config, self.tmux):
            os.mkdir(d, 0o700)
        self.procs = []
        self.pids = []

    def env(self, **extra):
        e = support.child_env(None)
        e.update({"XDG_RUNTIME_DIR": self.runtime, "XDG_STATE_HOME": self.state,
                  "XDG_CONFIG_HOME": self.config, "HOME": self.home, "TMUX_TMPDIR": self.tmux,
                  "SHELL": "/bin/sh", "PS1": "$ ", "ENV": "", "LANG": "C.UTF-8",
                  "CONUI_NO_BELL": "1",
                  # HOME moves; the user site (where console_ui_core is
                  # installed) stays where it is
                  "PYTHONUSERBASE": os.environ.get("PYTHONUSERBASE")
                  or os.path.expanduser("~/.local")})
        for k in ("CONUI_CONFIG", "TMUX", "CONMUX", "CONMUX_PANE", "BASH_ENV"):
            e.pop(k, None)
        e.update(dict((k, str(v)) for k, v in extra.items()))
        return e

    def socket(self, name):
        return os.path.join(self.runtime, "conmux", name + ".sock")

    def close(self):
        for p in self.procs:
            try:
                p.close()
            except Exception:  # noqa: BLE001
                pass
        # hosts first: a PTY host starts a new server when it sees the old one die
        support.kill_conmux(self.runtime)
        if TMUX:
            subprocess.run([TMUX, "-L", "bench", "kill-server"], env=self.env(),
                           capture_output=True)
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(self.root, ignore_errors=True)


# ---- the conmux server -----------------------------------------------------------
class Server(object):
    """A foreground conmux server (``python3 -m conmux.server``), or the
    same under ``timed_server.py`` (per-stage timers, written to ``timers``
    on exit), or under ``cProfile`` (``profile`` = output path)."""

    def __init__(self, env, name="b", timers=None, profile=None, extra_env=None, exp=None):
        self.env = env
        self.name = name
        self.socket = env.socket(name)
        r, w = os.pipe()
        if exp is not None:
            argv = [sys.executable] + (["-m", "cProfile", "-o", profile] if profile else []) + [
                EXP_SERVER, timers or os.devnull]
            extra_env = dict(extra_env or {}, CONMUX_EXP=exp)
        elif timers:
            argv = [sys.executable, TIMED_SERVER, timers]
        elif profile:
            argv = [sys.executable, "-m", "cProfile", "-o", profile, "-m", "conmux.server"]
        else:
            argv = [sys.executable, "-m", "conmux.server"]
        argv += ["--foreground", "--name", name, "--ready-fd", str(w)]
        self.log = open(os.path.join(env.root, "server-%s.log" % name), "ab")
        self.proc = subprocess.Popen(argv, pass_fds=(w,), env=env.env(**(extra_env or {})),
                                     stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                                     cwd=env.root)
        os.close(w)
        ok = support.wait_fd(r, 30) and os.read(r, 1) == b"R"
        os.close(r)
        if not ok:
            raise RuntimeError("server did not start")
        self.pid = self.proc.pid
        env.procs.append(self)

    def ctl(self):
        return control.Control(self.socket, timeout=30)

    def command(self, name, args=None):
        with self.ctl() as c:
            return c.command(name, args or {})

    def stats(self):
        return self.command("stats")

    def close(self, timeout=30):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log.close()


def spawn_args(env, command=None, **extra):
    from conmux import proto
    if command is not None:
        extra["command"] = command
    return proto.spawn_args(env.root, {}, **extra)


# ---- the headless client process (tests/mvp_client.py) ---------------------------
class Driver(object):
    def __init__(self, env, args, size, extra_env=None):
        self.proc = subprocess.Popen(
            [sys.executable, DRIVER, str(size[0]), str(size[1])] + list(args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env.env(**(extra_env or {})), cwd=env.root)
        self.pid = self.proc.pid
        self._buf = b""
        env.procs.append(self)
        first = self.read()
        if "started" not in first:
            raise RuntimeError("client did not start: %r" % first)

    def read(self, timeout=60.0):
        end = time.monotonic() + timeout
        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            left = end - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise RuntimeError("client process did not answer")
            d = os.read(fd, 1 << 20)
            if not d:
                self.proc.wait(10)
                raise RuntimeError("client process ended: %s" % self.proc.stderr.read().decode())
            self._buf += d
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def call(self, op, timeout=60.0, **args):
        args["op"] = op
        args.setdefault("timeout", timeout)
        self.proc.stdin.write((json.dumps(args) + "\n").encode())
        self.proc.stdin.flush()
        return self.read(timeout + 30)

    def ok(self, op, **args):
        r = self.call(op, **args)
        if not r.get("ok"):
            raise RuntimeError("%s failed: %s" % (op, json.dumps(r)[:2000]))
        return r

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()                # (its timers are read with the "timers" op)
            self.proc.wait()
        for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except OSError:
                pass


# ---- programs on a PTY drained here ------------------------------------------------
class PtyProc(object):
    """``argv`` on a PTY of ``cols`` x ``rows``; this process is its
    terminal: it reads (and discards) the output, keeping a tail to search,
    and writes keys. ``answer_queries`` answers a cursor position report
    (``CSI 6 n``) and primary DA so a full-screen client does not wait."""

    def __init__(self, argv, cols, rows, env, cwd=None, answer_queries=True):
        from console_ui import ptyproc
        self.pid, self.fd = ptyproc.spawn(argv, cols, rows, env=env, cwd=cwd)
        os.set_blocking(self.fd, False)
        self.tail = b""
        self.total = 0
        self.eof = False
        self.answer = answer_queries
        self.rows = rows

    def write(self, data):
        os.write(self.fd, data)

    def _read(self, limit=1 << 20):
        """What is there now (at most about ``limit`` bytes per call)."""
        parts = []
        n = 0
        while n < limit:
            try:
                b = os.read(self.fd, 1 << 17)
            except BlockingIOError:
                break
            except OSError:
                self.eof = True
                break
            if not b:
                self.eof = True
                break
            parts.append(b)
            n += len(b)
        got = b"".join(parts)
        if got:
            self.total += len(got)
            if self.answer:
                if b"\x1b[6n" in got:
                    os.write(self.fd, b"\x1b[%d;1R" % self.rows)
                if b"\x1b[c" in got or b"\x1b[0c" in got:
                    os.write(self.fd, b"\x1b[?62;22c")
        return got

    def wait_for(self, needle, timeout=60.0, keep=4096):
        """Read until ``needle`` (bytes) appears in the output; the time it
        was seen (perf_counter), or None on timeout / EOF."""
        end = time.monotonic() + timeout
        while True:
            if needle in self.tail:
                i = self.tail.index(needle)
                self.tail = self.tail[i + len(needle):]
                return time.perf_counter()
            left = end - time.monotonic()
            if left <= 0 or self.eof:
                return None
            if select.select([self.fd], [], [], left)[0]:
                got = self._read()
                self.tail = (self.tail + got)[-keep:]

    def drain(self, quiet=0.3, limit=30.0):
        """Read until nothing came for ``quiet`` seconds."""
        end = time.monotonic() + limit
        while time.monotonic() < end and not self.eof:
            if not select.select([self.fd], [], [], quiet)[0]:
                return
            self._read()
        self.tail = b""

    def drain_until_eof(self, timeout=600.0):
        end = time.monotonic() + timeout
        while not self.eof and time.monotonic() < end:
            if select.select([self.fd], [], [], end - time.monotonic())[0]:
                self._read()

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


# ---- tmux --------------------------------------------------------------------------
def tmux(env, *args, check=True):
    """``tmux -L bench -f /dev/null ARGS`` on the run's private TMUX_TMPDIR."""
    r = subprocess.run([TMUX, "-L", "bench", "-f", "/dev/null"] + list(args), env=env.env(),
                       capture_output=True, text=True, cwd=env.root)
    if check and r.returncode != 0:
        raise RuntimeError("tmux %s: %s" % (" ".join(args), r.stderr))
    return r.stdout


def tmux_server_pid(env):
    return int(tmux(env, "display-message", "-p", "#{pid}").strip())


def tmux_attach(env, cols, rows, session="b"):
    """A tmux client attached through a PTY drained here."""
    p = PtyProc([TMUX, "-L", "bench", "-f", "/dev/null", "attach", "-t", session],
                cols, rows, env.env(TERM="xterm-256color"), cwd=env.root)
    env.procs.append(p)
    return p


UNCAPPED = ("import sys; from conmux import client_app; client_app.ClientApp.uncapped = True; "
            "from conmux import cli; sys.exit(cli.main(sys.argv[1:]))")


def conmux_attach(env, name, cols, rows, session=None, core=None, uncapped=False):
    """A real ``conmux attach`` client (TtyTransport) on a PTY drained here.
    ``uncapped``: a diagnostic, the same client with the App's frame-rate
    cap after input off (``App.uncapped``)."""
    if uncapped:
        argv = [sys.executable, "-c", UNCAPPED, "attach", "-L", name]
    else:
        argv = [sys.executable, "-m", "conmux", "attach", "-L", name]
    if session:
        argv += ["-t", session]
    extra = {"TERM": "xterm-256color"}
    if core:
        extra["CONUI_CORE"] = core
    p = PtyProc(argv, cols, rows, env.env(**extra), cwd=env.root)
    env.procs.append(p)
    return p
