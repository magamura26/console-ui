"""The field test of detach and reattach with real workloads
and its file-manager part (F8.3): ``conmux fieldtest [run|check|example]``.

The configuration (``~/.config/conmux/fieldtest.json``, or ``-c FILE``) is
the user's own: it must be a regular file owned by the user and not
writable by others (nor may its directory be), like the other conmux
configuration files. Lines whose first non-blank characters are ``//`` are
comments; keys that start with ``_`` are ignored. ``conmux fieldtest
example`` prints a commented example; ``apps/conmux/docs/fieldtest.md``
documents every key.

``run`` does, with one conmux session per configured workload:

1. starts each session (in the running server ``-L NAME``, else a new one)
   with ``remain-on-exit`` on, so that a command that ends keeps its pane,
   its history and its exit status; waits until a line of each matches its
   ``healthy`` regex; records the pane pids;
2. attaches one real client per session, each on a PTY of its own that
   this process opens (nothing of the caller's terminal is used);
3. F8.3, for a session with a ``copy`` block: a file-manager pane on the
   source (right panel on the target) and a copy of the source into the
   target as a persistent job of the job host;
4. ends every client as a dropped SSH link does: the PTY's master side is
   closed and the client gets SIGHUP;
5. holds (``--hold`` seconds; a copy still running then is waited for, up
   to its ``timeout``) while it samples the server, the PTY host and the
   job host (RSS and CPU ticks, from ``stats``/``job-status`` and
   ``/proc``) every ``SAMPLE_SECS`` and receives every finished line of
   every pane through an ``output`` event subscription;
6. reattaches each session from a new client process, detaches it again
   (``detach-client``) and checks: pids unchanged, the lines printed while
   detached are in each pane's history (the received stream against
   ``copy-range`` of the same lines) and in its rewind ring (``save-replay``
   of the window, exported as text by ``conmux replay --export-text``), a
   session whose ``done`` line came ended with the expected status, nothing
   died or restarted; F8.3: the copy is complete and equal by sha256 (a
   ``checksum`` job over the source, then a ``verify`` job of those digests
   against the copy: the harness reads no copied file) and the panels are
   as they were left.

The report is a text file and a JSON file (raw samples, lines, timings) with
one verdict per check: ``pass``, ``fail`` or ``not applicable``.

What it never does: kill or change a session it did not create, delete or
overwrite anything in a copy target (a copy whose destination exists is
refused before anything starts; the job runs with ``unattended: skip``),
turn pane output, a file name or a match into a command (only the
configuration's own commands run, as the user). On failure it reports and
leaves the sessions running, saying how to attach.

Waits are ``select`` on the control connections, the clients' PTYs and
pidfds, with timeouts; nothing sleeps. Imports no UI module (the clients it
starts are separate processes) and nothing of console_ui.
"""
import errno
import json
import os
import posixpath
import re
import select
import shlex
import shutil
import socket
import stat
import sys
import time

from conmux import __version__
from conmux import paths
from conmux import proto
from conmux.control import ControlError, NoServer
from conmux.safe import visible, write_text

__all__ = ["ConfigError", "parse_config", "load_config", "config_path", "example_text",
           "inspect", "demo_config", "Harness", "cli", "VERSION", "CHECKS"]

VERSION = 1
FILE_NAME = "fieldtest.json"
#: bytes of a configuration file read
MAX_FILE = 256 << 10
#: seconds between two samples of RSS and CPU
SAMPLE_SECS = 10.0
HOLD_DEFAULT = 600.0
HOLD_MAX = 7 * 86400.0
SIZE_DEFAULT = (120, 40)
HEALTHY_TIMEOUT = 120.0
DONE_TIMEOUT = 600.0
COPY_TIMEOUT = 3600.0
#: seconds a command or a client gets
TIMEOUT = 30.0
#: lines kept with their text per session while detached (beyond: counted)
KEEP_LINES = 200000
#: a line of an ``output`` event is cut here (``conmux.scriptsrv.EVENT_LINE_MAX``)
EVENT_LINE_MAX = 8 << 10
#: lines one ``copy-range`` asks for
CHUNK = 500
#: seconds the demo allows from the start to the detach (clients attaching)
SETUP_SECS = 6.0
#: the checks, in report order (the last two are F8.3)
CHECKS = ("healthy", "detach", "reattach", "pids", "history", "rewind", "exit-status",
          "alive", "no-restart", "copy", "panels")
PASS, FAIL, NA = "pass", "fail", "not applicable"
_JOB_ENDED = ("done", "failed", "cancelled", "interrupted")
_ENV_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_TOP_KEYS = ("version", "server", "hold", "size", "sessions")
_SESSION_KEYS = ("name", "cwd", "command", "shell", "env", "healthy", "done", "exit",
                 "healthy_timeout", "done_timeout", "copy")
_COPY_KEYS = ("source", "target", "wait_done", "timeout", "limit")


class ConfigError(ValueError):
    """The configuration is not valid (or not the user's own); the message
    names the file and the key."""


class Abort(Exception):
    """The run cannot go on (the message says why)."""


# ---- configuration --------------------------------------------------------------------

def config_path():
    """``~/.config/conmux/fieldtest.json`` (``$XDG_CONFIG_HOME`` honoured)."""
    return os.path.join(paths.config_dir_path(), FILE_NAME)


def strip_comments(text):
    """``text`` with every line whose first non-blank characters are ``//``
    blanked (the line stays, so JSON error positions keep their line)."""
    return "\n".join("" if line.lstrip().startswith("//") else line
                     for line in text.split("\n"))


def _check_owner(st, what, path):
    if os.name != "posix":              # conmux runs on Linux; the tests import this elsewhere
        return
    if st.st_uid != os.getuid():
        raise ConfigError("%s %s is not owned by you: refused" % (what, path))
    if st.st_mode & 0o022:
        raise ConfigError("%s %s is writable by others: refused (chmod go-w)" % (what, path))


def load_config(path=None):
    """The configuration file at ``path`` (default ``config_path()``), read,
    checked for ownership and mode, and validated: the normalised dict of
    ``parse_config``. Raises ``ConfigError``."""
    path = os.path.abspath(path or config_path())
    try:
        _check_owner(os.stat(os.path.dirname(path)), "directory", os.path.dirname(path))
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (os.path.dirname(path), e.strerror or e))
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0) \
        | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise ConfigError("%s does not exist (conmux fieldtest example > %s, then fill it in)"
                          % (path, path))
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ConfigError("%s is not a regular file" % path)
        _check_owner(st, "configuration file", path)
        if st.st_size > MAX_FILE:
            raise ConfigError("%s is larger than %d KiB" % (path, MAX_FILE >> 10))
        raw = os.read(fd, MAX_FILE + 1)
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (path, e.strerror or e))
    finally:
        os.close(fd)
    try:
        data = json.loads(strip_comments(raw.decode("utf-8")))
    except (ValueError, UnicodeDecodeError) as e:
        raise ConfigError("%s is not valid JSON: %s" % (path, e))
    cfg = parse_config(data, path)
    cfg["path"] = path
    return cfg


def _keys(d, allowed, where):
    for k in d:
        if not isinstance(k, str) or (k not in allowed and not k.startswith("_")):
            raise ConfigError("%s: unknown key %r (known: %s)" % (where, k, ", ".join(allowed)))


def _num(d, key, default, lo, hi, where, integer=False):
    v = d.get(key, default)
    ok = type(v) is int if integer else type(v) in (int, float)
    if not ok or not lo <= v <= hi:
        raise ConfigError("%s: %r must be %s from %s to %s" % (
            where, key, "an integer" if integer else "a number", lo, hi))
    return v


def _abs_path(d, key, where, required=True):
    v = d.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.startswith("/") or "\0" in v or len(v) > 4096:
        raise ConfigError("%s: %r must be an absolute path" % (where, key))
    return posixpath.normpath(v)


def _regex(d, key, where, required):
    v = d.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v or len(v) > 4096:
        raise ConfigError("%s: %r must be a regular expression (a non-empty string)" % (where, key))
    try:
        re.compile(v)
    except re.error as e:
        raise ConfigError("%s: %r is not a valid regular expression: %s" % (where, key, e))
    return v


_PLACEHOLDER = re.compile(r"\A<[^<>]+>\Z")


def _placeholders(v, at):
    """The places (``sessions[0].cwd``) where ``v`` still holds a ``<...>``
    placeholder of the example."""
    if isinstance(v, str):
        if _PLACEHOLDER.match(v):
            yield at or "(top)"
    elif isinstance(v, list):
        for i, x in enumerate(v):
            for p in _placeholders(x, "%s[%d]" % (at, i)):
                yield p
    elif isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str) and k.startswith("_"):
                continue
            for p in _placeholders(x, "%s.%s" % (at, k) if at else str(k)):
                yield p


def parse_config(data, where="fieldtest.json"):
    """Validate configuration data (as ``json.load`` gives it); returns
    ``{version, server, hold, size, sessions: [session]}`` with every
    default filled in. Raises ``ConfigError``."""
    if not isinstance(data, dict):
        raise ConfigError("%s: the top level must be an object" % where)
    left = list(_placeholders(data, ""))
    if left:
        raise ConfigError("%s: placeholders of the example are still to be filled in: %s" % (
            where, ", ".join(left[:12]) + (" ..." if len(left) > 12 else "")))
    _keys(data, _TOP_KEYS, where)
    if data.get("version") != VERSION:
        raise ConfigError("%s: \"version\" must be %d" % (where, VERSION))
    server = data.get("server", paths.DEFAULT_NAME)
    try:
        paths.valid_name(server)
    except paths.PathError as e:
        raise ConfigError("%s: \"server\": %s" % (where, e))
    hold = _num(data, "hold", HOLD_DEFAULT, 0, HOLD_MAX, where)
    size = data.get("size", list(SIZE_DEFAULT))
    if (not isinstance(size, list) or len(size) != 2 or not all(type(v) is int for v in size)
            or not 40 <= size[0] <= 1000 or not 10 <= size[1] <= 500):
        raise ConfigError("%s: \"size\" must be [columns 40-1000, rows 10-500]" % where)
    sessions = data.get("sessions")
    if not isinstance(sessions, list) or not 1 <= len(sessions) <= 16:
        raise ConfigError("%s: \"sessions\" must be a list of 1 to 16 sessions" % where)
    out = []
    seen = set()
    for i, s in enumerate(sessions):
        spec = _parse_session(s, "%s: sessions[%d]" % (where, i))
        if spec["name"] in seen:
            raise ConfigError("%s: sessions[%d]: the name %r is used twice" % (where, i, spec["name"]))
        seen.add(spec["name"])
        out.append(spec)
    return {"version": VERSION, "server": server, "hold": float(hold), "size": list(size),
            "sessions": out}


def _parse_session(s, where):
    if not isinstance(s, dict):
        raise ConfigError("%s: a session is an object" % where)
    _keys(s, _SESSION_KEYS, where)
    name = s.get("name")
    try:
        paths.valid_name(name)
    except paths.PathError as e:
        raise ConfigError("%s: \"name\": %s" % (where, e))
    where = "%s (%s)" % (where, name)
    cwd = _abs_path(s, "cwd", where, required=False) or os.path.expanduser("~")
    shell = s.get("shell", False)
    if not (isinstance(shell, bool) or (isinstance(shell, str) and shell.startswith("/")
                                         and "\0" not in shell)):
        raise ConfigError("%s: \"shell\" must be true, false or the absolute path of a shell" % where)
    cmd = s.get("command")
    if isinstance(cmd, str):
        if not cmd.strip() or "\0" in cmd or len(cmd) > 65536:
            raise ConfigError("%s: \"command\" must not be empty" % where)
        if shell:
            argv = ["/bin/sh" if shell is True else shell, "-c", cmd]
        else:
            try:
                argv = shlex.split(cmd)
            except ValueError as e:
                raise ConfigError("%s: \"command\" cannot be split: %s" % (where, e))
    elif isinstance(cmd, list):
        if (not cmd or len(cmd) > 256
                or not all(isinstance(a, str) and "\0" not in a for a in cmd) or not cmd[0]):
            raise ConfigError("%s: \"command\" must be a non-empty list of strings" % where)
        argv = list(cmd)
        if shell:
            argv = ["/bin/sh" if shell is True else shell, "-c",
                    " ".join(shlex.quote(a) for a in cmd)]
    else:
        raise ConfigError("%s: \"command\" must be a list of strings or one string" % where)
    if not argv:
        raise ConfigError("%s: \"command\" is empty" % where)
    env = s.get("env", {})
    if not isinstance(env, dict):
        raise ConfigError("%s: \"env\" must be an object of NAME: value" % where)
    envl = []
    for k, v in sorted(env.items()):
        if not _ENV_NAME.match(k) or not isinstance(v, str) or "\0" in v:
            raise ConfigError("%s: \"env\": bad variable %r" % (where, k))
        envl.append("%s=%s" % (k, v))
    spec = {"name": name, "cwd": cwd, "command": cmd, "argv": argv, "shell": shell,
            "env": envl, "healthy": _regex(s, "healthy", where, True),
            "done": _regex(s, "done", where, False),
            "exit": _num(s, "exit", 0, 0, 255, where, integer=True),
            "healthy_timeout": float(_num(s, "healthy_timeout", HEALTHY_TIMEOUT, 1, 86400, where)),
            "done_timeout": float(_num(s, "done_timeout", DONE_TIMEOUT, 0, 7 * 86400, where)),
            "copy": None}
    copy = s.get("copy")
    if copy is not None:
        cw = where + ": copy"
        if not isinstance(copy, dict):
            raise ConfigError("%s: must be an object" % cw)
        _keys(copy, _COPY_KEYS, cw)
        wait_done = copy.get("wait_done", False)
        if not isinstance(wait_done, bool):
            raise ConfigError("%s: \"wait_done\" must be true or false" % cw)
        if wait_done and spec["done"] is None:
            raise ConfigError("%s: \"wait_done\" needs the session's \"done\" regex" % cw)
        src = _abs_path(copy, "source", cw)
        dst = _abs_path(copy, "target", cw)
        if src == "/":
            raise ConfigError("%s: \"source\" must not be /" % cw)
        if dst == src or dst.startswith(src.rstrip("/") + "/"):
            raise ConfigError("%s: \"target\" must not be the source or inside it" % cw)
        spec["copy"] = {"source": src, "target": dst, "wait_done": wait_done,
                        "dest": posixpath.join(dst, posixpath.basename(src)),
                        "timeout": float(_num(copy, "timeout", COPY_TIMEOUT, 0, 7 * 86400, cw)),
                        "limit": _num(copy, "limit", 0, 0, 1 << 50, cw, integer=True)}
    return spec


def _which(argv0, env_list):
    if "/" in argv0:
        return argv0 if os.path.isfile(argv0) and os.access(argv0, os.X_OK) else None
    path = os.environ.get("PATH", os.defpath)
    for e in env_list:
        if e.startswith("PATH="):
            path = e[5:]
    return shutil.which(argv0, path=path)


def inspect(cfg):
    """``(problems, lines)``: what stands in the way of a run (each a
    sentence) and what the run would do, from the file system only (nothing
    is started, nothing is written)."""
    problems = []
    lines = []
    for sp in cfg["sessions"]:
        lines.append("session %s:" % sp["name"])
        if os.path.isdir(sp["cwd"]):
            lines.append("  starts in %s" % sp["cwd"])
        else:
            problems.append("session %s: cwd %s is not a directory" % (sp["name"], sp["cwd"]))
            lines.append("  starts in %s (NOT A DIRECTORY)" % sp["cwd"])
        if sp["shell"]:
            lines.append("  runs (through %s -c): %s" % (sp["argv"][0], sp["argv"][2]))
        else:
            lines.append("  runs (no shell): %s" % " ".join(shlex.quote(a) for a in sp["argv"]))
        exe = _which(sp["argv"][0], sp["env"])
        if exe is None:
            problems.append("session %s: %s is not an executable file (or not on PATH)"
                            % (sp["name"], sp["argv"][0]))
            lines.append("  program %s: NOT FOUND" % sp["argv"][0])
        if sp["env"]:
            lines.append("  extra environment: %s" % ", ".join(e.split("=", 1)[0] for e in sp["env"]))
        lines.append("  healthy when a line matches %r (within %g s)"
                     % (sp["healthy"], sp["healthy_timeout"]))
        if sp["done"]:
            lines.append("  done when a line matches %r; then it must exit with status %d "
                         "(within %g s)" % (sp["done"], sp["exit"], sp["done_timeout"]))
        else:
            lines.append("  no done line: expected to run on through the test")
        cp = sp["copy"]
        if cp:
            lines.append("  F8.3: file-manager pane on %s (right panel %s); copy %s -> %s%s, "
                         "checked by sha256" % (cp["source"], cp["target"], cp["source"],
                                                cp["dest"], " after the done line"
                                                if cp["wait_done"] else ""))
            if cp["limit"]:
                lines.append("  copy limited to %d bytes/s" % cp["limit"])
            try:
                sst = os.stat(cp["source"])
            except FileNotFoundError:
                sst = None
                if cp["wait_done"]:
                    lines.append("  copy source %s does not exist yet (the command is to make it)"
                                 % cp["source"])
                else:
                    problems.append("session %s: copy source %s does not exist"
                                    % (sp["name"], cp["source"]))
            except OSError as e:
                problems.append("session %s: copy source %s: %s" % (sp["name"], cp["source"],
                                                                     e.strerror or e))
                sst = None
            try:
                tst = os.stat(cp["target"])
                if not stat.S_ISDIR(tst.st_mode):
                    problems.append("session %s: copy target %s is not a directory"
                                    % (sp["name"], cp["target"]))
            except OSError as e:
                problems.append("session %s: copy target %s: %s" % (sp["name"], cp["target"],
                                                                     e.strerror or e))
                tst = None
            if os.path.lexists(cp["dest"]):
                problems.append("session %s: %s exists: the copy would overwrite it (the field "
                                "test deletes and overwrites nothing; move it or pick another "
                                "target)" % (sp["name"], cp["dest"]))
            if sst is not None and tst is not None:
                lines.append("  source and target on %s" % (
                    "different volumes" if sst.st_dev != tst.st_dev
                    else "THE SAME volume (F8.3 wants another one; the test still runs)"))
    return problems, lines


def example_text():
    """A commented example configuration with the three sessions of the
    field test and placeholders (``<...>``) for what only the user knows."""
    return EXAMPLE


EXAMPLE = """\
// conmux field test (X5.4, F8.3): ~/.config/conmux/fieldtest.json
// Lines that start with // are comments. Replace every <...> placeholder,
// then: conmux fieldtest check, then conmux fieldtest run.
// The file must be yours and not writable by others (chmod 600 it).
// Full description: apps/conmux/docs/fieldtest.md.
{
  "version": 1,
  // the conmux server the sessions run in (as -L NAME); started when it does not run
  "server": "default",
  // seconds the clients stay away; "conmux fieldtest run --hold SECS" overrides it
  "hold": 600,
  // the size of the test's own client terminals: [columns, rows]
  "size": [120, 40],
  "sessions": [
    {
      // the conmux session's name; a session of that name must not exist yet
      "name": "backup",
      // the directory the command starts in
      "cwd": "<directory to start the backup job in>",
      // a list of arguments (no shell), or one string that is split like a
      // shell would split it but run without one unless "shell": true
      "command": ["<path to the backup program>", "<argument>", "<argument>"],
      // extra environment variables for the command (optional), for example
      // "env": {"BACKUP_HOME": "/opt/backup"},
      // a Python regular expression: a line that says the backup runs well
      "healthy": "<regex of a line the backup prints once it is under way>",
      "healthy_timeout": 300,
      // a line that says it finished; the command must then exit with "exit"
      "done": "<regex of the backup's last line>",
      "exit": 0,
      // seconds the test waits, after the done line, for the command to exit
      "done_timeout": 3600,
      // F8.3 (optional): a file-manager pane on "source" (right panel on
      // "target") and a copy of "source" into "target" as a job that runs on
      // while no client is attached; checked by sha256. Use a target on
      // another volume; <target>/<last part of source> must not exist yet.
      // "wait_done": false starts the copy at once, while the backup runs
      // (point "source" at the result of an earlier backup); true waits for
      // this backup's done line first (the backup is then over before the
      // clients drop). "timeout": seconds the test waits for that done line
      // and, after the hold, for the copy. "limit": bytes per second (0: none).
      "copy": {
        "source": "<directory with the result of a finished backup>",
        "target": "<directory on another volume>",
        "wait_done": false,
        "timeout": 7200,
        "limit": 0
      }
    },
    {
      "name": "viz",
      "cwd": "<directory to start the viz server in>",
      "command": "<the viz server's command line>",
      // no "done": it is expected to run on through the whole test
      "healthy": "<regex of the line the viz server prints when it serves>"
    },
    {
      "name": "emulator",
      "cwd": "<directory to start the emulator in>",
      "command": "<the emulator's command line, with pipes or redirections>",
      // run the string through /bin/sh -c (or give a shell's absolute path)
      "shell": true,
      "healthy": "<regex of the emulator's ready line>"
    }
  ]
}
"""


def demo_dir():
    """The stand-in workloads (``apps/conmux/tests/fieldtest``) of a source
    checkout, or None."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(here, "tests", "fieldtest")
    return d if os.path.isfile(os.path.join(d, "backup.py")) else None


def demo_config(root, hold, server, scripts=None):
    """A configuration that runs the three stand-in workloads in ``root``
    (created by the caller): a backup that finishes within the hold, a
    server that beats every second, an emulator that prints bursts; the
    backup session copies a tree of random files (``root/copy-source``)
    into ``root/copy-target``, limited so the copy lasts about half the
    hold."""
    scripts = scripts or demo_dir()
    if scripts is None:
        raise ConfigError("--demo needs the stand-in workloads of a source checkout "
                          "(apps/conmux/tests/fieldtest)")
    py = sys.executable
    out = os.path.join(root, "backup-out")
    src = os.path.join(root, "copy-source")
    dst = os.path.join(root, "copy-target")
    total = 0
    for d in (out, src, os.path.join(src, "sub"), dst):
        os.mkdir(d, 0o700)
    for k in range(8):
        data = os.urandom((256 << 10) + 4099 * k)
        with open(os.path.join(src, "sub" if k % 2 else "", "blob-%d.bin" % k), "wb") as f:
            f.write(data)
        total += len(data)
    # the clients take a few seconds to attach: the backup and the copy run
    # on into the hold, and end in its first half
    span = SETUP_SECS + max(1.0, hold * 0.5)
    data = {
        "version": VERSION, "server": server, "hold": hold,
        "sessions": [
            {"name": "backup", "cwd": root,
             "command": [py, os.path.join(scripts, "backup.py"), "--out", out,
                         "--seconds", "%.1f" % span, "--files", "12"],
             "healthy": r"^backup: started", "done": r"^backup: done", "exit": 0,
             "done_timeout": 60,
             "copy": {"source": src, "target": dst, "limit": max(64 << 10, int(total / span)),
                      "timeout": 120}},
            {"name": "viz", "cwd": root,
             "command": [py, os.path.join(scripts, "viz_server.py"), "--interval", "1"],
             "healthy": r"^viz: listening"},
            {"name": "emulator", "cwd": root,
             "command": [py, os.path.join(scripts, "emulator.py"), "--interval", "0.5",
                         "--burst", "20"],
             "healthy": r"^emulator: emulator ready"},
        ]}
    return parse_config(data, "demo")


# ---- waiting ------------------------------------------------------------------------------

def _now():
    return time.monotonic()


class Hub(object):
    """One ``select`` over every descriptor of the run (control connections,
    client PTYs, pidfds, pipes) plus timers. ``wait(pred, timeout)`` handles
    what arrives until ``pred()`` is true or the time is up."""

    def __init__(self):
        self.readers = {}
        self.timers = []                # [when, interval, fn]
        self._in_timer = False

    def add(self, fd, fn):
        self.readers[fd] = fn

    def remove(self, fd):
        self.readers.pop(fd, None)

    def every(self, secs, fn):
        self.timers.append([_now() + secs, secs, fn])

    def _run_timers(self):
        if self._in_timer:
            return
        now = _now()
        for t in list(self.timers):
            if t[0] <= now:
                t[0] = now + t[1]
                self._in_timer = True
                try:
                    t[2]()
                finally:
                    self._in_timer = False

    def wait(self, pred, timeout, tick=None):
        """True once ``pred()`` is; False after ``timeout`` seconds.
        ``tick``: wake at least that often (to re-test a ``pred`` that no
        descriptor announces)."""
        end = _now() + timeout
        while True:
            if pred():
                return True
            now = _now()
            if now >= end:
                return bool(pred())
            left = end - now
            if not self._in_timer:
                for t in self.timers:
                    left = min(left, max(0.0, t[0] - now))
            if tick is not None:
                left = min(left, tick)
            fds = list(self.readers)
            try:
                ready = select.select(fds, [], [], left)[0] if fds else select.select(
                    [], [], [], left)[0]
            except OSError as e:
                if e.errno == errno.EBADF:      # a descriptor closed under us: drop it
                    for fd in fds:
                        try:
                            os.fstat(fd)
                        except OSError:
                            self.readers.pop(fd, None)
                    continue
                raise
            for fd in ready:
                fn = self.readers.get(fd)
                if fn is not None:
                    fn()
            self._run_timers()

    def pause(self, secs):
        self.wait(lambda: False, secs)


class Link(object):
    """A control connection on the hub: COMMAND / REPLY, JOB_REQ /
    JOB_RESULT, and the events (EXT ``event``, JOB_EVENT) handed to
    ``on_event(obj)`` and ``on_job(kind, body)``."""

    def __init__(self, hub, path, readonly=False, caps=proto.CAP_EXT | proto.CAP_JOBS,
                 timeout=TIMEOUT):
        self.hub = hub
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(path)
        except OSError as e:
            s.close()
            if e.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK):
                raise NoServer(path) from None
            raise
        s.setblocking(False)
        self.sock = s
        self.fd = s.fileno()
        self.reader = proto.Reader(s, accept=proto.SERVER_TYPES)
        self.writer = proto.Writer(s)
        self.replies = {}
        self.job_results = {}
        self.welcome = None
        self.closed = None
        self.on_event = None
        self.on_job = None
        self._req = 0
        hub.add(self.fd, self._readable)
        info = {"client": "conmux-fieldtest %s" % __version__, "mode": "control",
                "ext": ["event"]}
        if readonly:
            info["readonly"] = True
        self._send(proto.HELLO, proto.encode_hello(info, caps=caps))
        if not hub.wait(lambda: self.welcome is not None or self.closed is not None, timeout):
            self.close()
            raise ControlError("timeout", "the server did not answer HELLO")
        if self.welcome is None:
            raise ControlError("refused", self.closed)

    def _send(self, mtype, payload, timeout=TIMEOUT):
        if self.closed is not None:
            raise ControlError("closed", self.closed)
        self.writer.send(mtype, payload)
        end = _now() + timeout
        while self.writer.pending:
            left = end - _now()
            if left <= 0:
                raise ControlError("timeout", "the server does not read")
            select.select([], [self.sock], [], left)
            self.writer.flush()

    def _readable(self):
        try:
            for mtype, payload in self.reader.read():
                self._handle(mtype, bytes(payload))
        except (OSError, proto.ProtocolError) as e:
            self._lost("connection lost: %s" % e)
            return
        if self.reader.eof:
            self._lost("the server closed the connection")

    def _lost(self, why):
        if self.closed is None:
            self.closed = why
        self.hub.remove(self.fd)

    def _handle(self, mtype, payload):
        if self.welcome is None and mtype in (proto.WELCOME, proto.ERROR):
            try:
                self.welcome = proto.check_welcome(mtype, payload)[3]
            except proto.Refused as e:
                self._lost(e.message)
            return
        if mtype == proto.REPLY:
            req, ok, res = proto.decode_reply(payload)
            self.replies[req] = (ok, res)
        elif mtype == proto.JOB_RESULT:
            req, ok, res = proto.decode_job_result(payload)
            self.job_results[req] = (ok, res)
        elif mtype == proto.EXT:
            name, body = proto.decode_ext(payload)
            if name == "event" and self.on_event is not None:
                try:
                    obj = json.loads(bytes(body).decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    return
                self.on_event(obj)
        elif mtype == proto.JOB_EVENT:
            kind, body = proto.decode_job_event(payload)
            if self.on_job is not None:
                self.on_job(kind, body)
        elif mtype == proto.ERROR:
            _code, message, _d = proto.decode_error(payload)
            self._lost(message or "the server sent an error")

    def command(self, name, args=None, timeout=TIMEOUT):
        """One COMMAND; the result dict, or ``ControlError``."""
        self._req += 1
        req = self._req
        self._send(proto.COMMAND, proto.encode_command(req, name, args or {}))
        if not self.hub.wait(lambda: req in self.replies or self.closed is not None, timeout):
            raise ControlError("timeout", "the server did not answer %s within %g s" % (name, timeout))
        if req not in self.replies:
            raise ControlError("closed", self.closed)
        ok, res = self.replies.pop(req)
        if not ok:
            raise ControlError(res.get("error", "failed"), res.get("message", ""))
        return res

    def job(self, op, body, timeout=TIMEOUT):
        """One JOB_REQ; the result dict, or ``ControlError``."""
        self._req += 1
        req = self._req
        self._send(proto.JOB_REQ, proto.encode_job_req(req, op, body))
        if not self.hub.wait(lambda: req in self.job_results or self.closed is not None, timeout):
            raise ControlError("timeout", "the job host did not answer within %g s" % timeout)
        if req not in self.job_results:
            raise ControlError("closed", self.closed)
        ok, res = self.job_results.pop(req)
        if not ok:
            raise ControlError(res.get("error", "failed"), res.get("message", ""))
        return res

    def close(self):
        self._lost("closed")
        try:
            self.sock.close()
        except OSError:
            pass


class PtyClient(object):
    """A real ``conmux attach`` on a PTY this process opened: it is that
    client's terminal (output read and dropped, the cursor-position and
    device-attribute queries answered so a client never waits), and can
    drop it as an SSH link that dies does (``hangup``)."""

    def __init__(self, hub, argv, env, size, cwd="/"):
        import fcntl
        import struct
        import termios
        self.hub = hub
        self.rows = size[1]
        m, s = os.openpty()
        try:
            fcntl.ioctl(s, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
            pid = os.fork()
        except BaseException:
            os.close(m)
            os.close(s)
            raise
        if pid == 0:                                    # the child: exec at once
            try:
                os.close(m)
                os.setsid()
                fcntl.ioctl(s, termios.TIOCSCTTY, 0)
                for fd in (0, 1, 2):
                    os.dup2(s, fd)
                if s > 2:
                    os.close(s)
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        os.close(s)
        os.set_blocking(m, False)
        self.pid = pid
        self.fd = m
        self.bytes = 0
        self.status = None
        self.hung_up = None             # monotonic time of the SIGHUP
        self.exited_at = None
        hub.add(m, self._readable)
        self.pidfd = -1
        try:
            self.pidfd = os.pidfd_open(pid)
            hub.add(self.pidfd, self._reap)
        except (AttributeError, OSError):
            self.pidfd = -1

    def _readable(self):
        while True:
            try:
                b = os.read(self.fd, 1 << 16)
            except BlockingIOError:
                return
            except OSError:
                b = b""
            if not b:
                self.hub.remove(self.fd)
                return
            self.bytes += len(b)
            try:
                if b"\x1b[6n" in b:
                    os.write(self.fd, b"\x1b[%d;1R" % self.rows)
                if b"\x1b[c" in b or b"\x1b[0c" in b:
                    os.write(self.fd, b"\x1b[?62;22c")
            except OSError:
                pass

    def _reap(self):
        self.poll()

    def poll(self):
        """The exit code once the client ended (reaped here), else None."""
        if self.status is None:
            try:
                pid, st = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                pid, st = self.pid, 0
            if pid == self.pid:
                self.status = os.waitstatus_to_exitcode(st) if hasattr(
                    os, "waitstatus_to_exitcode") else st
                self.exited_at = _now()
                if self.pidfd >= 0:
                    self.hub.remove(self.pidfd)
                    os.close(self.pidfd)
                    self.pidfd = -1
        return self.status

    def hangup(self):
        """The terminal goes away and the client gets SIGHUP."""
        import signal
        self._close_master()
        self.hung_up = _now()
        try:
            os.kill(self.pid, signal.SIGHUP)
        except ProcessLookupError:
            pass

    def _close_master(self):
        if self.fd >= 0:
            self.hub.remove(self.fd)
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def wait_exit(self, timeout):
        self.hub.wait(lambda: self.poll() is not None, timeout,
                      tick=None if self.pidfd >= 0 else 0.05)
        return self.status

    def kill(self):
        """SIGKILL (this process started it) and reap."""
        import signal
        self._close_master()
        if self.poll() is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.wait_exit(10.0)


class Child(object):
    """A short helper process (``conmux replay --export-text``) whose end
    and output are waited for on the hub."""

    def __init__(self, hub, argv, env):
        import subprocess
        self.hub = hub
        self.proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/")
        self.out = b""
        self.eof = False
        self.fd = self.proc.stdout.fileno()
        hub.add(self.fd, self._readable)

    def _readable(self):
        b = os.read(self.fd, 1 << 16)
        if b:
            self.out = (self.out + b)[-8192:]
        else:
            self.eof = True
            self.hub.remove(self.fd)

    def wait(self, timeout):
        if not self.hub.wait(lambda: self.eof, timeout):
            self.proc.kill()
        self.hub.remove(self.fd)
        try:
            return self.proc.wait(10)
        finally:
            self.proc.stdout.close()


# ---- the run ---------------------------------------------------------------------------------

def cpu_ticks(pid):
    """utime + stime of ``pid`` in clock ticks (None when it cannot be read)."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12])
    except (OSError, ValueError, IndexError):
        return None


def rss_kb(pid):
    try:
        with open("/proc/%d/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _status_text(status):
    if isinstance(status, int) and status < 0:
        return "killed by signal %d" % -status
    return "exit status %s" % status


def _norm(text):
    """A line as an ``output`` event carries it."""
    return visible(text.rstrip(" ")[:EVENT_LINE_MAX])


def _child_env():
    """The environment of the clients and helpers this process starts:
    ours, without the variables of a pane we may run in, with a terminal
    type and the paths of conmux and console_ui first on PYTHONPATH."""
    import importlib.util
    env = dict(os.environ)
    for k in ("CONMUX", "CONMUX_PANE"):
        env.pop(k, None)
    if not env.get("TERM") or env.get("TERM") == "dumb":
        env["TERM"] = "xterm-256color"
    dirs = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
    spec = importlib.util.find_spec("console_ui")
    if spec is not None and spec.origin:
        dirs.append(os.path.dirname(os.path.dirname(os.path.abspath(spec.origin))))
    old = env.get("PYTHONPATH")
    if old:
        dirs.extend(d for d in old.split(os.pathsep) if d and d not in dirs)
    env["PYTHONPATH"] = os.pathsep.join(dirs)
    return env


class Sess(object):
    """What the run knows of one configured session."""

    def __init__(self, spec):
        self.spec = spec
        self.name = spec["name"]
        self.rx_healthy = re.compile(spec["healthy"])
        self.rx_done = re.compile(spec["done"]) if spec["done"] else None
        self.session = None             # server ids
        self.created = None
        self.window = None
        self.pane = None
        self.pid = None
        self.started_at = None
        self.healthy_at = None
        self.healthy_line = None
        self.done_at = None
        self.done_line = None
        self.exit_status = None
        self.exited_at = None
        self.exit_phase = None
        self.lines = 0                  # finished lines received in all
        self.win = []                   # (line, text, run) received while detached
        self.win_count = 0
        self.win_skipped = []           # (first line, count) the stream skipped while detached
        self.run_id = 0
        self.client = None              # the first client (PtyClient)
        self.client2 = None             # the client that reattached
        self.client_id2 = None
        self.fm_pane = None
        self.fm_before = None
        self.copy_job = None
        self.copy_started = None
        self.copy_error = None
        self.attached_after = None      # clients of the session once the first one ended
        self.notes = []


class Harness(object):
    """One field-test run. ``run()`` returns the exit status (0: every
    check passed or did not apply, 1: a check failed, 2: the run could not
    be done) after writing the report."""

    def __init__(self, cfg, hold, report, out=None, demo_root=None, sample_secs=SAMPLE_SECS):
        self.cfg = cfg
        self.server = cfg["server"]
        self.hold = float(hold)
        self.size = tuple(cfg["size"])
        self.out = out or sys.stdout
        self.demo_root = demo_root
        self.sample_secs = sample_secs
        base = report[:-4] if report.endswith(".txt") else report
        self.report_txt = base + ".txt" if not report.endswith(".txt") else report
        self.report_json = base + ".json"
        self.work = base + ".work"
        self.hub = Hub()
        self.rw = None
        self.ro = None
        self.sessions = [Sess(sp) for sp in cfg["sessions"]]
        self.by_pane = {}
        self.samples = []
        self.timings = {}
        self.verdicts = {}
        self.phase = "start"
        self.t0 = _now()
        self.wall0 = time.time()
        self.started_server = False
        self.lost_events = 0
        self.jobs = {}
        self.ids0 = {}
        self.error = None
        self.traceback = None
        self.env = _child_env()
        self.clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

    # ---- output ----
    def say(self, text):
        write_text(self.out, "fieldtest: %s\n" % text)

    def t(self):
        return round(_now() - self.t0, 3)

    # ---- connections and events ----
    def _connect(self):
        try:
            path = paths.socket_path(self.server)
        except paths.PathError as e:
            raise Abort(str(e))
        try:
            self.rw = Link(self.hub, path)
        except NoServer:
            from conmux import server as _server
            self.say("no server %r runs: starting it" % self.server)
            try:
                _server.start(self.server)
            except paths.PathError as e:
                raise Abort(str(e))
            self.started_server = True
            self.rw = Link(self.hub, path)
        self.ro = Link(self.hub, path, readonly=True)
        self.ro.on_event = self._on_event
        self.ro.on_job = self._on_job
        self.ro.command("subscribe", {"events": ["output", "exit"]})
        if any(s.spec["copy"] for s in self.sessions):
            self.ro.job(proto.JR_WATCH, {"on": True})

    def _on_event(self, obj):
        ev = obj.get("event")
        if ev == "output":
            s = self.by_pane.get(obj.get("pane"))
            if s is None:
                return
            lines = obj.get("lines") or []
            skipped = obj.get("skipped") or 0
            detached = self.phase == "hold"
            if skipped:
                s.run_id += 1
                if detached and lines:
                    s.win_skipped.append((lines[0][0] - skipped, skipped))
                elif detached:
                    s.notes.append("%d lines skipped by the event stream" % skipped)
            for line, text in lines:
                s.lines += 1
                if s.healthy_at is None and s.rx_healthy.search(text):
                    s.healthy_at, s.healthy_line = self.t(), text
                if s.rx_done is not None and s.done_at is None and s.rx_done.search(text):
                    s.done_at, s.done_line = self.t(), text
                if detached:
                    s.win_count += 1
                    if len(s.win) < KEEP_LINES:
                        s.win.append((line, text, s.run_id))
        elif ev == "exit":
            s = self.by_pane.get(obj.get("pane"))
            if s is not None and s.exit_status is None:
                s.exit_status = obj.get("status")
                s.exited_at = self.t()
                s.exit_phase = self.phase
                self.say("session %s: the command ended with status %s (%s)" % (
                    s.name, s.exit_status, "while detached" if self.phase == "hold"
                    else "phase %s" % self.phase))
        elif ev == "lost":
            # events were dropped (this process read too slowly): the stream
            # has a gap of unknown size, so the lines on either side of it are
            # not compared as neighbours
            self.lost_events += obj.get("count", 0)
            for s in self.sessions:
                s.run_id += 1
                if self.phase == "hold":
                    s.notes.append("%d events lost while detached" % obj.get("count", 0))
        elif ev == "closed":
            self.error = self.error or "the server closed the event connection: %s" % obj.get("message")

    def _on_job(self, kind, body):
        if kind == proto.JE_STATE and "job" in body:
            self.jobs[body["job"]] = dict(body)
        elif kind == proto.JE_PROGRESS and "job" in body:
            self.jobs.setdefault(body["job"], {}).update(body)

    # ---- samples ----
    def sample(self, phase=None):
        try:
            st = self.rw.command("stats")
            js = self.rw.command("job-status")
        except ControlError as e:
            self.samples.append({"t": self.t(), "phase": phase or self.phase, "error": str(e)})
            return
        host = st.get("host") or {}
        rec = {"t": self.t(), "wall": round(time.time(), 3), "phase": phase or self.phase,
               "server": {"pid": st.get("pid"), "rss_kb": st.get("rss_kb"),
                          "ticks": cpu_ticks(st["pid"]) if st.get("pid") else None},
               "pty_host": {"pid": host.get("pid") or None, "rss_kb": host.get("rss_kb"),
                            "ticks": cpu_ticks(host["pid"]) if host.get("pid") else None},
               "job_host": None,
               "lines": dict((s.name, s.lines) for s in self.sessions),
               "lines_detached": dict((s.name, s.win_count) for s in self.sessions)}
        if js.get("connected") and js.get("pid"):
            rec["job_host"] = {"pid": js["pid"], "rss_kb": js.get("rss_kb") or rss_kb(js["pid"]),
                               "ticks": cpu_ticks(js["pid"])}
            if "job_host" not in self.ids0:
                self.ids0["job_host"] = js["pid"]
                self.ids0["job_spawns"] = js.get("spawns", 0)
        self.samples.append(rec)

    def _tick(self):
        self.sample()

    # ---- steps ----
    def _check_free(self):
        names = set(x["name"] for x in self.rw.command("list-sessions").get("sessions", []))
        taken = [s.name for s in self.sessions if s.name in names]
        if taken:
            raise Abort("session%s %s exist%s already in server %r: the field test starts its "
                        "own sessions and touches no other (pick other names or end them)" % (
                            "s" if len(taken) > 1 else "", ", ".join(taken),
                            "" if len(taken) > 1 else "s", self.server))

    def _create(self, s):
        sp = s.spec
        env = proto.client_env() + sp["env"]
        cols, rows = self.size
        placeholder = [sys.executable, "-c", "import signal; signal.pause()"]
        r = self.rw.command("new", {"name": s.name, "cwd": sp["cwd"], "env": env,
                                    "size": [cols, rows - 1], "command": placeholder})
        s.session = r["session"]
        first = r["window"]
        # the pane of the command must keep its history and status when it
        # ends: the option is set before the command starts
        self.rw.command("set-option", {"name": "remain-on-exit", "value": True,
                                       "session": s.name})
        r = self.rw.command("new-window", {"session": s.name, "name": s.name, "cwd": sp["cwd"],
                                           "env": env, "command": sp["argv"]})
        s.window, s.pane = r["window"], r["pane"]
        self.by_pane[s.pane] = s
        s.started_at = self.t()
        self.rw.command("kill-window", {"window": first})
        row = self._pane_row(s.pane)
        s.pid = row.get("pid") if row else None
        for x in self.rw.command("list-sessions").get("sessions", []):
            if x["id"] == s.session:
                s.created = x.get("created")
        self.say("session %s: pane %%%s, pid %s: %s" % (s.name, s.pane, s.pid,
                                                        " ".join(sp["argv"])[:200]))

    def _panes(self):
        return self.rw.command("list-panes", {"all": True}).get("panes", [])

    def _pane_row(self, pane):
        for p in self._panes():
            if p["id"] == pane:
                return p
        return None

    def _screen_match(self, s, rx):
        """A line on the pane's screen that matches ``rx`` (a line that is
        not finished yet), or None."""
        try:
            lines = self.rw.command("capture-pane", {"pane": s.pane}).get("lines", [])
        except ControlError:
            return None
        for line in lines:
            if rx.search(line):
                return line
        return None

    def _wait_healthy(self):
        pending = list(self.sessions)
        deadline = dict((s.name, _now() + s.spec["healthy_timeout"]) for s in self.sessions)
        failed = []

        def settle():
            for s in list(pending):
                if s.healthy_at is not None:
                    pending.remove(s)
                    self.say("session %s: healthy after %.1f s: %s" % (
                        s.name, s.healthy_at - s.started_at, visible(s.healthy_line)[:120]))
                elif s.exit_status is not None or _now() > deadline[s.name]:
                    pending.remove(s)
                    failed.append(s)
            return not pending

        def screens():
            for s in pending:
                if s.healthy_at is None:
                    line = self._screen_match(s, s.rx_healthy)
                    if line is not None:
                        s.healthy_at, s.healthy_line = self.t(), line
        longest = max(s.spec["healthy_timeout"] for s in self.sessions)
        while not settle():
            self.hub.wait(settle, min(1.0, longest))
            if pending:
                screens()
        self.timings["healthy"] = self.t()
        return failed

    def _attach(self, s, label):
        argv = [sys.executable, "-m", "conmux", "attach", "-L", self.server, "-t", s.name]
        c = PtyClient(self.hub, argv, self.env, self.size, cwd=s.spec["cwd"])
        state = {"seen": -1, "id": None, "asked": 0.0}

        def attached():
            if c.poll() is not None:
                return True
            # ask when the client painted something new, else once a second
            if c.bytes == state["seen"] and _now() - state["asked"] < 1.0:
                return False
            state["seen"] = c.bytes
            state["asked"] = _now()
            try:
                cl = self.rw.command("list-clients", {"session": s.name}).get("clients", [])
            except ControlError:
                return False
            for x in cl:
                if x.get("pid") == c.pid:
                    state["id"] = x["id"]
                    return True
            return False
        ok = self.hub.wait(attached, TIMEOUT, tick=0.5) and c.poll() is None
        if not ok:
            st = c.poll()
            c.kill()
            raise Abort("session %s: the %s client did not attach within %g s%s" % (
                s.name, label, TIMEOUT, "" if st is None else " (it exited with %s)" % st))
        return c, state["id"]

    def _start_copy(self, s):
        cp = s.spec["copy"]
        if cp["wait_done"] and s.done_at is None:
            self.say("session %s: waiting up to %g s for its done line before the copy"
                     % (s.name, cp["timeout"]))
            self.hub.wait(lambda: s.done_at is not None or s.exit_status is not None,
                          cp["timeout"])
            if s.done_at is None:
                s.copy_error = "the done line did not come, so the copy did not start"
                return
        if os.path.lexists(cp["dest"]):
            s.copy_error = "%s exists: not copied (the field test overwrites nothing)" % cp["dest"]
            return
        r = self.rw.command("fm-new", {"window": True, "session": s.name, "cwd": cp["source"],
                                       "right": cp["target"]})
        s.fm_pane = r["pane"]
        opts = {"unattended": "skip"}
        if cp["limit"]:
            opts["limit"] = cp["limit"]
        try:
            r = self.rw.job(proto.JR_START, {"op": "copy", "sources": [cp["source"]],
                                             "target": cp["target"], "options": opts})
        except ControlError as e:
            s.copy_error = "the copy did not start: %s" % (e.message or e.code)
            return
        s.copy_job = r["job"]
        s.copy_started = self.t()
        self.say("session %s: file-manager pane %%%s, copy job %s: %s -> %s" % (
            s.name, s.fm_pane, s.copy_job, cp["source"], cp["dest"]))

    def _settle_client(self, c, quiet=0.5, limit=5.0):
        """Until the client painted nothing for ``quiet`` seconds."""
        end = _now() + limit
        while _now() < end and c.fd >= 0:
            n = c.bytes
            self.hub.wait(lambda: c.bytes != n, quiet)
            if c.bytes == n:
                return

    def _fm_model(self, s):
        try:
            return self.rw.command("fm-state", {"pane": s.fm_pane})
        except ControlError as e:
            return {"error": e.message or e.code}

    def _copies_ended(self):
        for s in self.sessions:
            if s.copy_job is not None and self.jobs.get(s.copy_job, {}).get("state") not in _JOB_ENDED:
                return False
        return True

    def _wait_job(self, jid, timeout):
        self.hub.wait(lambda: self.jobs.get(jid, {}).get("state") in _JOB_ENDED, timeout)
        return self.jobs.get(jid, {})

    def run(self):
        self.say("server %r, %d sessions, hold %g s, report %s" % (
            self.server, len(self.sessions), self.hold, self.report_txt))
        status = 2
        try:
            self._run()
            status = 0
        except Abort as e:
            self.error = str(e)
        except (ControlError, NoServer, OSError) as e:
            self.error = "%s: %s" % (type(e).__name__, getattr(e, "message", None) or e)
        except Exception as e:  # noqa: BLE001 - a bug here must still leave a report
            import traceback
            self.error = "internal error: %s: %s" % (type(e).__name__, e)
            self.traceback = traceback.format_exc()
        finally:
            for s in self.sessions:
                for c in (s.client, s.client2):
                    if c is not None and c.poll() is None:
                        c.kill()          # our own clients only: the sessions stay
        if self.error:
            self.say("stopped: %s" % self.error)
        failed = self._finish()
        if status == 0 and failed:
            status = 1
        return status

    def _run(self):
        try:
            os.makedirs(self.work, 0o700)
        except FileExistsError:
            pass
        self._connect()
        st = self.rw.command("stats")
        self.ids0 = {"server": st.get("pid"), "pty_host": (st.get("host") or {}).get("pid"),
                     "uptime": st.get("uptime")}
        self.hub.every(self.sample_secs, self._tick)
        self.sample("start")
        self._check_free()
        self.phase = "starting"
        for s in self.sessions:
            self._create(s)
        failed = self._wait_healthy()
        if failed:
            raise Abort("not healthy: %s (the sessions keep running)" % ", ".join(
                "%s (%s)" % (s.name, "its command ended with status %s" % s.exit_status
                             if s.exit_status is not None else "no matching line within %g s"
                             % s.spec["healthy_timeout"]) for s in failed))
        self.phase = "attached"
        for s in self.sessions:
            s.client, _cid = self._attach(s, "first")
            self.say("session %s: client pid %d attached" % (s.name, s.client.pid))
        for s in self.sessions:
            if s.spec["copy"]:
                self._start_copy(s)
        for s in self.sessions:
            if s.client is not None:
                self._settle_client(s.client)
        for s in self.sessions:
            if s.fm_pane is not None:
                s.fm_before = self._fm_model(s)
        self.sample("before-detach")
        # ---- the link drops: terminal closed, SIGHUP ----
        self.phase = "hold"
        self.timings["detach"] = self.t()
        self.wall_detach = time.time()
        for s in self.sessions:
            s.client.hangup()
        for s in self.sessions:
            s.client.wait_exit(10.0)
            if s.client.poll() is None:
                s.notes.append("the first client did not end within 10 s of SIGHUP; killed")
                s.client.kill()
                s.client.status = "killed"

        def no_clients():
            att = dict((x["id"], x.get("attached")) for x in
                       self.rw.command("list-sessions").get("sessions", []))
            for s in self.sessions:
                s.attached_after = att.get(s.session, "gone")
            return all(s.attached_after == 0 for s in self.sessions)
        self.hub.wait(no_clients, 10.0, tick=0.1)
        self.timings["detached"] = self.t()
        self.say("clients dropped (terminal closed, SIGHUP); holding %g s" % self.hold)
        hold_end = _now() + self.hold
        copy_end = hold_end + max([s.spec["copy"]["timeout"] for s in self.sessions
                                   if s.spec["copy"]] or [0.0])
        self.hub.pause(max(0.0, hold_end - _now()))
        if not self._copies_ended():
            self.say("the copy is still running: waiting for it (at most %g s)"
                     % (copy_end - _now()))
            self.hub.wait(self._copies_ended, max(0.0, copy_end - _now()))
        self.sample("before-reattach")
        self.timings["reattach"] = self.t()
        self.phase = "reattach"
        for s in self.sessions:
            s.client2, s.client_id2 = self._attach(s, "new")
            self.say("session %s: new client pid %d attached" % (s.name, s.client2.pid))
        for s in self.sessions:
            self._settle_client(s.client2)
        self.timings["reattached"] = self.t()
        self.phase = "checks"
        self.state_after = {}
        for s in self.sessions:
            if s.fm_pane is not None:
                self.state_after[s.name] = self._fm_model(s)
        for s in self.sessions:
            try:
                self.rw.command("detach-client", {"client": s.client_id2})
            except ControlError as e:
                s.notes.append("detach-client: %s" % (e.message or e.code))
            s.client2.wait_exit(10.0)
            if s.client2.poll() is None:
                s.client2.kill()
        # a session whose done line came: wait for its command to end
        for s in self.sessions:
            if s.done_at is not None and s.exit_status is None:
                left = s.spec["done_timeout"] - (self.t() - s.done_at)
                if left > 0:
                    self.say("session %s: waiting up to %.0f s for its command to exit"
                             % (s.name, left))
                    self.hub.wait(lambda s=s: s.exit_status is not None, left)
        self._check_all()
        self.sample("end")

    # ---- checks ----
    def _verdict(self, name, per, detail=""):
        """``per``: session name -> (verdict, text)."""
        vs = [v for v, _t in per.values()]
        if FAIL in vs:
            v = FAIL
        elif PASS in vs:
            v = PASS
        else:
            v = NA
        self.verdicts[name] = {"verdict": v, "detail": detail,
                               "sessions": dict((k, {"verdict": a, "detail": b})
                                                for k, (a, b) in per.items())}

    def _healthy_verdict(self):
        per = {}
        for s in self.sessions:
            if s.healthy_at is not None:
                per[s.name] = (PASS, "after %.1f s: %s" % (
                    s.healthy_at - (s.started_at or 0.0), visible(s.healthy_line or "")[:100]))
            elif s.started_at is None:
                per[s.name] = (NA, "not started")
            elif s.exit_status is not None:
                per[s.name] = (FAIL, "the command ended with status %s before a line matched %r"
                               % (s.exit_status, s.spec["healthy"]))
            else:
                per[s.name] = (FAIL, "no line matched %r within %g s" % (
                    s.spec["healthy"], s.spec["healthy_timeout"]))
        self._verdict("healthy", per)

    def _check_all(self):
        panes = dict((p["id"], p) for p in self._panes())
        sessions = dict((x["id"], x) for x in self.rw.command("list-sessions").get("sessions", []))
        self._healthy_verdict()
        # detach: SIGHUP ended each client, the session stayed without one
        per = {}
        for s in self.sessions:
            c = s.client
            if c.status == "killed":
                per[s.name] = (FAIL, "the client did not end on SIGHUP with its terminal closed")
            elif s.attached_after != 0:
                per[s.name] = (FAIL, "after the client ended the session %s" % (
                    "was gone" if s.attached_after == "gone"
                    else "still had %s clients" % s.attached_after))
            else:
                per[s.name] = (PASS, "client pid %d ended %.2f s after SIGHUP (%s); the session "
                               "stayed, with no client" % (
                                   c.pid, (c.exited_at or c.hung_up) - c.hung_up,
                                   _status_text(c.status)))
        self._verdict("detach", per)
        # reattach
        per = {}
        for s in self.sessions:
            c = s.client2
            per[s.name] = (PASS, "client pid %d attached, painted %d bytes" % (c.pid, c.bytes))
        self._verdict("reattach", per)
        # pids
        per = {}
        for s in self.sessions:
            p = panes.get(s.pane)
            if p is None:
                per[s.name] = (FAIL, "pane %%%s is gone" % s.pane)
            elif p.get("dead"):
                per[s.name] = (NA, "its command ended (status %s)" % p.get("status"))
            elif p.get("pid") == s.pid:
                per[s.name] = (PASS, "pid %s unchanged" % s.pid)
            else:
                per[s.name] = (FAIL, "pid was %s, is %s" % (s.pid, p.get("pid")))
        self._verdict("pids", per)
        # history and rewind ring
        self._verdict("history", dict((s.name, self._guard(self._check_history, s)) for s in self.sessions),
                      "the finished lines received while detached against copy-range of "
                      "the same lines")
        self._verdict("rewind", dict((s.name, self._guard(self._check_rewind, s)) for s in self.sessions),
                      "the lines received while detached, in order, in save-replay of the "
                      "window exported as text")
        # exit status
        per = {}
        for s in self.sessions:
            if s.done_at is None:
                per[s.name] = (NA, "no done line came" if s.rx_done else "no done regex")
            elif s.exit_status is None:
                per[s.name] = (FAIL, "done line at %.1f s, but the command did not exit within "
                               "%g s" % (s.done_at, s.spec["done_timeout"]))
            elif s.exit_status == s.spec["exit"]:
                per[s.name] = (PASS, "exit status %s, as expected" % s.exit_status)
            else:
                per[s.name] = (FAIL, "exit status %s, expected %s" % (s.exit_status, s.spec["exit"]))
        self._verdict("exit-status", per)
        # alive: nothing died (a command may end only after its done line)
        per = {}
        for s in self.sessions:
            p = panes.get(s.pane)
            if p is None:
                per[s.name] = (FAIL, "pane %%%s is gone" % s.pane)
            elif not p.get("dead"):
                per[s.name] = (PASS, "running")
            elif s.done_at is not None and (s.exited_at is None or s.exited_at >= s.done_at):
                per[s.name] = (PASS, "ended after its done line")
            else:
                per[s.name] = (FAIL, "the command died without its done line: status %s at "
                               "%s s (%s)" % (p.get("status"), s.exited_at,
                                              "while detached" if s.exit_phase == "hold"
                                              else s.exit_phase))
        self._verdict("alive", per)
        # nothing restarted
        st = self.rw.command("stats")
        js = self.rw.command("job-status")
        problems = []
        if st.get("pid") != self.ids0.get("server"):
            problems.append("server pid %s -> %s" % (self.ids0.get("server"), st.get("pid")))
        hp = (st.get("host") or {}).get("pid")
        if hp != self.ids0.get("pty_host"):
            problems.append("PTY host pid %s -> %s" % (self.ids0.get("pty_host"), hp))
        if self.ids0.get("job_host") and js.get("pid") != self.ids0["job_host"]:
            problems.append("job host pid %s -> %s" % (self.ids0["job_host"], js.get("pid")))
        if self.ids0.get("job_host") and js.get("spawns", 0) != self.ids0.get("job_spawns"):
            problems.append("the job host was started again (%d -> %d starts)" % (
                self.ids0.get("job_spawns"), js.get("spawns", 0)))
        if st.get("uptime", 0) < (self.ids0.get("uptime") or 0):
            problems.append("server uptime went back")
        per = {}
        for s in self.sessions:
            x = sessions.get(s.session)
            bad = list(problems)
            if x is None or x.get("name") != s.name:
                bad.append("session %s (id %s) is gone" % (s.name, s.session))
            elif x.get("created") != s.created:
                bad.append("session created %s -> %s" % (s.created, x.get("created")))
            p = panes.get(s.pane)
            if p is not None and p.get("session") != s.session:
                bad.append("pane %%%s moved" % s.pane)
            per[s.name] = (FAIL, "; ".join(bad)) if bad else (
                PASS, "server %s, PTY host %s%s, session and pane ids the same" % (
                    st.get("pid"), hp, ", job host %s" % js.get("pid") if js.get("pid") else ""))
        self._verdict("no-restart", per)
        # F8.3
        self._verdict("copy", dict((s.name, self._guard(self._check_copy, s)) for s in self.sessions),
                      "complete and equal by sha256: a checksum job over the source, a verify "
                      "job of its digests against the copy")
        per = {}
        for s in self.sessions:
            if s.fm_pane is None:
                per[s.name] = (NA, "no file-manager pane" if not s.spec["copy"] else
                               "no file-manager pane (%s)" % s.copy_error)
                continue
            a = (s.fm_before or {}).get("model")
            b = (self.state_after.get(s.name) or {}).get("model")
            if a is None or b is None:
                per[s.name] = (FAIL, "the panels could not be read: %s" % (
                    (s.fm_before or {}).get("error") or (self.state_after.get(s.name) or {}).get("error")))
            elif a == b:
                per[s.name] = (PASS, "both panels as left: %s | %s, cursor %r | %r" % (
                    a["sides"][0]["path"], a["sides"][1]["path"], a["sides"][0].get("cursor"),
                    a["sides"][1].get("cursor")))
            else:
                diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
                per[s.name] = (FAIL, "the panels changed: %s" % ", ".join(diff))
        self._verdict("panels", per)

    @staticmethod
    def _guard(check, s):
        """A check of one session; a failure to measure is that check's fail."""
        try:
            return check(s)
        except (ControlError, OSError, ValueError) as e:
            return FAIL, "could not be measured: %s: %s" % (
                type(e).__name__, getattr(e, "message", None) or e)

    def _oldest(self, pane):
        res = self.rw.command("capture-pane", {"pane": pane, "start": "-", "end": -(1 << 31) + 1})
        return res.get("first", 0)

    def _history_lines(self, pane, line0, line1):
        """The logical lines ``line0`` .. ``line1`` (absolute) of the pane's
        history, as text lines; asks in halves when an answer is too large."""
        try:
            res = self.rw.command("copy-range", {"pane": pane, "line0": line0, "line1": line1,
                                                 "lines": True})
        except ControlError as e:
            if e.code == "too-large" and line1 > line0:
                mid = (line0 + line1) // 2
                return self._history_lines(pane, line0, mid) + self._history_lines(pane, mid + 1, line1)
            raise
        return res.get("text", "").split("\n")

    def _check_history(self, s):
        if not s.win and not s.win_skipped:
            return NA, "no line was printed while detached"
        oldest = self._oldest(s.pane)
        gone = sum(1 for line, _t, _r in s.win if line < oldest)
        gone += sum(min(n, max(0, oldest - first)) for first, n in s.win_skipped)
        bad = []
        compared = 0
        runs = {}
        for line, text, run in s.win:
            if line >= oldest:
                runs.setdefault(run, []).append((line, text))
        for run in sorted(runs):
            items = runs[run]
            for i in range(0, len(items), CHUNK):
                part = items[i:i + CHUNK]
                got = self._history_lines(s.pane, part[0][0], part[-1][0])
                if len(got) != len(part):
                    bad.append("lines %d-%d: %d lines in history, %d in the stream" % (
                        part[0][0], part[-1][0], len(got), len(part)))
                for (line, text), h in zip(part, got):
                    compared += 1
                    if _norm(h) != text and len(bad) < 20:
                        bad.append("line %d: stream %r, history %r" % (line, text[:80], _norm(h)[:80]))
        detail = "%d lines while detached, %d compared%s" % (
            s.win_count, compared, "" if s.win_count <= KEEP_LINES else
            " (the first %d kept with their text)" % KEEP_LINES)
        if s.win_skipped:
            detail += ", %d only counted (the event stream skipped them)" % sum(
                n for _f, n in s.win_skipped)
        if gone:
            bad.insert(0, "%d lines are gone from the history (its oldest line is %d)" % (gone, oldest))
        if bad:
            return FAIL, detail + ": " + "; ".join(bad)
        return PASS, detail

    def _check_rewind(self, s):
        if not s.win:
            return NA, "no line was printed while detached"
        minutes = (time.time() - self.wall_detach) / 60.0 + 1.0
        path = os.path.join(self.work, "%s-rewind.cmrec" % s.name)
        txt = os.path.join(self.work, "%s-rewind.txt" % s.name)
        for p in (path, txt):
            if os.path.lexists(p):
                os.unlink(p)                # ours, from an earlier run with this report name
        try:
            res = self.rw.command("save-replay", {"pane": s.pane, "minutes": round(minutes, 3),
                                                  "path": path}, timeout=120)
        except ControlError as e:
            return FAIL, "save-replay: %s" % (e.message or e.code)
        ch = Child(self.hub, [sys.executable, "-m", "conmux", "replay", path, "--export-text", txt],
                   self.env)
        rc = ch.wait(300)
        if rc != 0:
            return FAIL, "conmux replay --export-text failed (%s): %s" % (
                rc, visible(ch.out.decode("utf-8", "replace"))[-300:])
        with open(txt, encoding="utf-8", errors="replace") as f:
            flat = re.sub(r"\s+", "", f.read())
        pos = 0
        missing = []
        for line, text, _r in s.win:
            t = re.sub(r"\s+", "", text)
            if not t:
                continue
            k = flat.find(t, pos)
            if k < 0:
                missing.append((line, text))
            else:
                pos = k + len(t)
        detail = "%d lines in %s (%d bytes, %.1f minutes)" % (
            len(s.win) - len(missing), os.path.basename(path), res.get("bytes", 0), minutes)
        if missing:
            return FAIL, "%d of %d lines missing from the ring, first: line %d %r" % (
                len(missing), len(s.win), missing[0][0], missing[0][1][:80])
        return PASS, detail

    def _check_copy(self, s):
        cp = s.spec["copy"]
        if not cp:
            return NA, "no copy block"
        if s.copy_job is None:
            return FAIL, s.copy_error or "the copy did not start"
        job = self.jobs.get(s.copy_job, {})
        if job.get("state") not in _JOB_ENDED:
            return FAIL, "the copy is still %s after the hold and its timeout (left running)" % (
                job.get("state") or "unknown")
        if job.get("state") != "done" or job.get("errors") or job.get("skipped"):
            return FAIL, "the copy ended %s: %s errors, %s skipped %s" % (
                job.get("state"), job.get("errors"), job.get("skipped"), job.get("message", ""))
        # the digests of the source, by the job host ...
        src_sums = os.path.join(self.work, "%s-source.sha256" % s.name)
        dst_sums = os.path.join(self.work, "%s-copy.sha256" % s.name)
        for p in (src_sums, dst_sums):
            if os.path.lexists(p):
                os.unlink(p)
        try:
            jid = self.rw.job(proto.JR_START, {"op": "checksum", "sources": [cp["source"]],
                                               "target": src_sums,
                                               "options": {"algo": "sha256"}})["job"]
        except ControlError as e:
            return FAIL, "the checksum job did not start: %s" % (e.message or e.code)
        cs = self._wait_job(jid, max(600.0, cp["timeout"]))
        if cs.get("state") != "done" or cs.get("errors"):
            return FAIL, "the checksum job of the source ended %s (%s errors) %s" % (
                cs.get("state"), cs.get("errors"), cs.get("message", ""))
        # ... turned into the copy's names (the file the job wrote, not the copied files) ...
        n = self._retarget(src_sums, dst_sums, cp["source"], cp["dest"])
        # ... and verified against the copy by the job host
        try:
            vid = self.rw.job(proto.JR_START, {"op": "verify", "sources": [dst_sums],
                                               "options": {"algo": "sha256", "max_results": 1000}})["job"]
        except ControlError as e:
            return FAIL, "the verify job did not start: %s" % (e.message or e.code)
        vs = self._wait_job(vid, max(600.0, cp["timeout"]))
        info = "%d files, %s bytes, copied in %.1f s" % (
            n, job.get("bytes"), (job.get("ended") or 0) - (job.get("started") or 0)
            if job.get("ended") and job.get("started") else 0.0)
        if vs.get("state") != "done" or vs.get("errors") or vs.get("files") != n:
            bad = self._verify_rows(vid)
            return FAIL, "%s; verify: %s, %s of %d files checked, %s errors %s%s" % (
                info, vs.get("state"), vs.get("files"), n, vs.get("errors"),
                vs.get("message", ""), (": " + "; ".join(bad)) if bad else "")
        return PASS, "%s; sha256 of every file equal (%s)" % (info, os.path.basename(dst_sums))

    def _verify_rows(self, jid):
        try:
            res = self.rw.job(proto.JR_CONTROL, {"job": jid, "action": "results",
                                                 "value": {"first": 0, "count": 500}})
        except ControlError:
            return []
        rows = res.get("rows") or []
        return ["%s %s" % (visible(str(r[0]))[-80:], r[1]) for r in rows
                if isinstance(r, list) and len(r) > 1 and r[1] != "ok"][:10]

    @staticmethod
    def _retarget(src_file, dst_file, source, dest):
        """Write the ``sha256sum`` lines of ``src_file`` (absolute paths below
        ``source``) with ``dest`` in place of ``source``; returns the count."""
        from conmux.jobops_query import parse_checksum_line
        with open(src_file, "rb") as f:
            raw = f.read().decode("utf-8", "surrogateescape")
        pre = source.rstrip("/") + "/"
        out = []
        for line in raw.split("\n"):
            r = parse_checksum_line(line)
            if r is None:
                continue
            digest, path = r
            if path == source:
                path = dest
            elif path.startswith(pre):
                path = os.path.join(dest, path[len(pre):])
            else:
                continue
            p = path.encode("utf-8", "surrogateescape")
            if b"\\" in p or b"\n" in p:
                p = p.replace(b"\\", b"\\\\").replace(b"\n", b"\\n")
                out.append(b"\\" + digest.encode() + b"  " + p + b"\n")
            else:
                out.append(digest.encode() + b"  " + p + b"\n")
        fd = os.open(dst_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
                     0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(b"".join(out))
        return len(out)

    # ---- report ----
    def _finish(self):
        if "healthy" not in self.verdicts and any(s.started_at is not None for s in self.sessions):
            self._healthy_verdict()
        for name in CHECKS:
            if name not in self.verdicts:
                self.verdicts[name] = {"verdict": NA if self.error is None else FAIL
                                       if name == self._failed_step() else NA,
                                       "detail": "not reached: %s" % self.error if self.error
                                       else "", "sessions": {}}
        failed = [n for n in CHECKS if self.verdicts[n]["verdict"] == FAIL]
        doc = self._doc(failed)
        try:
            os.makedirs(os.path.dirname(self.report_txt) or ".", exist_ok=True)
            with open(self.report_json, "w", encoding="utf-8") as f:
                f.write(json.dumps(doc, indent=1, ensure_ascii=True) + "\n")
            text = self._text(doc)
            with open(self.report_txt, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            self.say("cannot write the report: %s" % e)
            text = self._text(doc)
        write_text(self.out, text)
        started = [s.name for s in self.sessions if s.session is not None]
        if started and (not self.demo_root or failed or self.error):
            self.say("the sessions keep running; look at them with: %s" % "; ".join(
                "conmux attach -L %s -t %s" % (self.server, n) for n in started))
            if not (failed or self.error):
                self.say("end one with: conmux kill-session -L %s -t NAME" % self.server)
        return failed or self.error

    def _failed_step(self):
        if self.phase in ("start", "starting"):
            return "healthy"
        if self.phase == "attached":
            return "detach"
        if self.phase in ("hold", "reattach"):
            return "reattach"
        return None

    def close(self):
        for link in (self.rw, self.ro):
            if link is not None:
                link.close()

    def _doc(self, failed):
        sess = {}
        for s in self.sessions:
            sess[s.name] = {
                "session": s.session, "pane": s.pane, "pid": s.pid, "command": s.spec["argv"],
                "cwd": s.spec["cwd"], "started_at": s.started_at, "healthy_at": s.healthy_at,
                "healthy_line": s.healthy_line, "done_at": s.done_at, "done_line": s.done_line,
                "exit_status": s.exit_status, "exited_at": s.exited_at,
                "lines_total": s.lines, "lines_detached": s.win_count,
                "lines_skipped_detached": sum(n for _f, n in s.win_skipped),
                "first_detached_line": s.win[0][0] if s.win else None,
                "last_detached_line": s.win[-1][0] if s.win else None,
                "client_pids": [c.pid for c in (s.client, s.client2) if c is not None],
                "client_exit": [c.status for c in (s.client, s.client2) if c is not None],
                "fm_pane": s.fm_pane, "copy_job": s.copy_job, "copy_started": s.copy_started,
                "copy": self.jobs.get(s.copy_job) if s.copy_job else None,
                "copy_spec": s.spec["copy"], "notes": s.notes}
        return {"version": VERSION, "result": "fail" if failed or self.error else "pass",
                "error": self.error, "traceback": self.traceback, "started": time.strftime(
                    "%Y-%m-%dT%H:%M:%S%z", time.localtime(self.wall0)),
                "server": self.server, "started_server": self.started_server,
                "config": self.cfg.get("path") or ("demo: %s" % self.demo_root),
                "hold": self.hold, "size": list(self.size), "sample_secs": self.sample_secs,
                "clk_tck": self.clk_tck, "lost_events": self.lost_events,
                "harness_console_ui_modules": sorted(
                    m for m in sys.modules if m == "console_ui" or m.startswith("console_ui.")),
                "timings": self.timings, "ids_at_start": self.ids0,
                "verdicts": dict((n, self.verdicts[n]) for n in CHECKS),
                "sessions": sess, "samples": self.samples,
                "work_dir": self.work, "report_json": self.report_json}

    def _text(self, doc):
        out = ["conmux field test (X5.4, F8.3) %s: %s" % (doc["started"], doc["result"].upper())]
        out.append("server %r%s, config %s, hold %g s, clients %dx%d" % (
            doc["server"], " (started by the test)" if doc["started_server"] else "",
            doc["config"], doc["hold"], doc["size"][0], doc["size"][1]))
        if doc["error"]:
            out.append("stopped early: %s" % doc["error"])
        out.append("")
        out.append("Verdicts")
        for n in CHECKS:
            v = doc["verdicts"][n]
            out.append("  %-13s %s%s" % (n + ":", v["verdict"],
                                         (" - " + v["detail"]) if v["detail"] else ""))
            for k, sv in sorted(v["sessions"].items()):
                out.append("      %-8s %s: %s" % (k, sv["verdict"], visible(sv["detail"])[:400]))
        out.append("")
        out.append("Sessions")
        for name, s in doc["sessions"].items():
            out.append("  %s: pane %%%s pid %s, healthy at %s s, done line at %s, exit %s, "
                       "%d lines (%d while detached%s)" % (
                           name, s["pane"], s["pid"], s["healthy_at"],
                           "-" if s["done_at"] is None else "%s s" % s["done_at"],
                           "-" if s["exit_status"] is None else "%s at %s s" % (
                               s["exit_status"], s["exited_at"]),
                           s["lines_total"], s["lines_detached"],
                           "" if s["first_detached_line"] is None else ", line %s to %s" % (
                               s["first_detached_line"], s["last_detached_line"])))
            for note in s["notes"]:
                out.append("      note: %s" % visible(note))
        out.append("")
        out.append("Timings (s from the start): %s" % ", ".join(
            "%s %s" % (k, v) for k, v in doc["timings"].items()))
        out.append("")
        out.append("Samples (RSS in kB, CPU in ticks of 1/%d s, cumulative; lines received)"
                   % doc["clk_tck"])
        out.append("  %8s %-15s %8s %7s %8s %7s %8s %7s  %s" % (
            "t", "phase", "srv RSS", "ticks", "pty RSS", "ticks", "job RSS", "ticks", "lines"))
        for r in doc["samples"]:
            if "error" in r:
                out.append("  %8.1f %-15s %s" % (r["t"], r["phase"], r["error"]))
                continue
            j = r.get("job_host") or {}
            out.append("  %8.1f %-15s %8s %7s %8s %7s %8s %7s  %s" % (
                r["t"], r["phase"], r["server"]["rss_kb"], r["server"]["ticks"],
                r["pty_host"]["rss_kb"], r["pty_host"]["ticks"], j.get("rss_kb", "-"),
                j.get("ticks", "-"), " ".join("%s=%s" % kv for kv in r["lines"].items())))
        out.append("")
        out.append("JSON with the raw samples: %s" % doc["report_json"])
        return "\n".join(out) + "\n"


# ---- the command line -------------------------------------------------------------------------

def _default_report():
    d = paths.private_subdir(paths.state_dir(), "fieldtest")
    return os.path.join(d, time.strftime("%Y%m%d-%H%M%S") + ".txt")


def cli(server, action, config, hold, report, demo):
    """``conmux fieldtest [run|check|example] [-c FILE] [--hold SECS]
    [--report FILE] [--demo] [-L SERVER]``."""
    action = action or "check"
    if action == "example":
        write_text(sys.stdout, example_text())
        return 0
    demo_root = None
    try:
        if demo:
            if action != "run":
                raise ConfigError("--demo goes with run")
            import tempfile
            demo_root = tempfile.mkdtemp(prefix="conmux-fieldtest-demo-")
            cfg = demo_config(demo_root, HOLD_DEFAULT if hold is None else hold,
                              server or "fieldtest-demo")
        else:
            cfg = load_config(config)
            if server:
                cfg["server"] = server
    except ConfigError as e:
        sys.stderr.write("conmux: %s\n" % e)
        if demo_root:
            shutil.rmtree(demo_root, ignore_errors=True)
        return 1
    hold = cfg["hold"] if hold is None else hold
    problems, lines = inspect(cfg)
    if action == "check":
        out = ["config %s: %s (%d session%s)" % (cfg.get("path"), "valid" if not problems
                                                  else "NOT READY", len(cfg["sessions"]),
                                                  "" if len(cfg["sessions"]) == 1 else "s")]
        try:
            sock = paths.socket_path(cfg["server"])
            running = os.path.exists(sock)
        except paths.PathError:
            running = False
        out.append("server %r: %s" % (cfg["server"], "a socket exists (the running server is used)"
                                      if running else "not running: it would be started"))
        out.extend(lines)
        out.append("a run would: start the sessions, wait until each is healthy, attach one "
                   "client per session on its own PTY, start the copies, drop the clients "
                   "(terminal closed, SIGHUP), hold %g s sampling every %g s, reattach from new "
                   "clients, check and write the report (text and JSON)" % (hold, SAMPLE_SECS))
        for p in problems:
            out.append("problem: %s" % p)
        write_text(sys.stdout, "\n".join(visible(x) for x in out) + "\n")
        return 1 if problems else 0
    if problems:
        for p in problems:
            sys.stderr.write("conmux: %s\n" % visible(p))
        sys.stderr.write("conmux: nothing was started (conmux fieldtest check)\n")
        return 1
    report = os.path.abspath(report) if report else _default_report()
    h = Harness(cfg, hold, report, demo_root=demo_root)
    try:
        status = h.run()
        if demo_root and status == 0:
            _demo_cleanup(h, demo_root)
        elif demo_root:
            h.say("demo data left in %s" % demo_root)
    finally:
        h.close()
    return status


def _demo_cleanup(h, root):
    """After a demo that passed: the sessions it created and its data go
    (nothing else: a server it started ends by itself once empty)."""
    for s in h.sessions:
        if s.session is None or h.rw is None:
            continue
        try:
            h.rw.command("kill-session", {"target": s.session})
        except ControlError as e:
            h.say("session %s: %s" % (s.name, e.message or e.code))
    h.close()
    shutil.rmtree(root, ignore_errors=True)
    h.say("demo sessions ended, demo data removed")
