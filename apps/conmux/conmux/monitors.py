"""Monitors, notify-when-finished and output triggers (X7.5), and the glue of
shell integration (X7.4) on the server.

``Monitors`` sees every read of every pane (``Server.output``, after the
emulator was fed):

- **marks** (OSC 133): a pane whose emulator has new marks gets a
  ``shellint.ShellState``; the end of a command (D) re-sends LAYOUT (the
  border badge: exit code and duration) and completes a pending
  "notify when this command finishes";
- **activity monitor**: output in a pane nobody is looking at (not in the
  window shown to an attached client) sets ``PF_ACTIVITY`` and raises a
  toast once, until the pane is seen;
- **silence monitor**: ``silence`` seconds without output set
  ``PF_SILENCE`` and raise a toast and a bell. One timer per monitored
  pane, armed by the first output after it fired, nothing while it is off
  or while the pane stays silent (no polling, no periodic timer);
- **notify when finished**: one shot. With marks in the pane the D mark
  ends it; without marks the pane's silence for ``secs`` does;
- **triggers**: a regex on the *finished lines* of a pane (bytes up to a
  newline, escape sequences removed, main screen only) raises a toast, a
  bell, a bookmark in the recording, or runs a command.

Triggers come only from ``triggers.json`` in the user's config directory
(owned by the user, not writable by others, same rule as layout files) and
from ``trigger-add`` by a read-write client. Pane output can match a
trigger and nothing else: it never defines one and is never part of a
command line (the matched line is passed to a command in the environment
variable ``CONMUX_MATCH``, and may be shown in a toast or a bookmark
through ``{line}``). Cost control: at most ``LINES_PER_READ`` finished
lines and ``SCAN_SECONDS`` of matching per read of a pane (the rest of a
flood is counted, not matched); a trigger acts at most once per
``min_interval`` seconds per pane (the suppressed matches are counted and
summed up in the next toast); a command is started with an argument list
(no shell), one at a time per trigger, four at a time in all, and killed
after ``COMMAND_SECONDS``.

A mixin of ``conmux.core.Server`` (``MonitorCommands``) and its service
(``Monitors``). Format: ``apps/conmux/docs/triggers.md``.
"""
import json
import math
import os
import re
import stat
import subprocess
import time

from conmux import notify
from conmux import paths
from conmux import proto
from conmux import shellcmd
from conmux.commands import CmdError, _bool

__all__ = ["Monitors", "MonitorCommands", "PaneMon", "Trigger", "TriggerError",
           "parse_triggers", "load_config", "LINES_PER_READ", "SCAN_SECONDS", "MAX_TRIGGERS",
           "COMMAND_SECONDS", "MAX_RUNNING"]

#: finished lines of one read that are matched (the newest ones)
LINES_PER_READ = 256
#: seconds of matching per read of a pane
SCAN_SECONDS = 0.0004
#: characters of a line that are matched
MAX_LINE = 2048
#: bytes of an unfinished line kept until its end arrives
CARRY = 2048
MAX_TRIGGERS = 64
MAX_PATTERN = 1024
MAX_FILE = 256 << 10
#: seconds a trigger's command may run
COMMAND_SECONDS = 60.0
#: trigger commands running at once
MAX_RUNNING = 4
DEFAULT_INTERVAL = 1.0
MIN_INTERVAL = 0.1
DEFAULT_QUIET = 10.0

_ESC = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[ -/]*[0-~]"
                  rb"|[\x00-\x08\x0b-\x1f\x7f]")
_TRIGGER_KEYS = ("name", "match", "ignore_case", "session", "min_interval", "actions")
_ACTION_KEYS = {"toast": ("toast", "level"), "bell": ("bell",), "bookmark": ("bookmark",),
                "command": ("command",)}
_LEVELS = {"info": proto.TOAST_INFO, "warn": proto.TOAST_WARN, "error": proto.TOAST_ERROR}
_NAME = re.compile(r"\A[A-Za-z0-9_.-]{1,64}\Z")


class TriggerError(ValueError):
    """A trigger definition is not valid (the message names the key)."""


class Trigger(object):
    """One trigger: ``name``, compiled ``rx``, ``session`` (None: any),
    ``interval``, ``actions`` ([(kind, value, level)]), ``source`` (``config``
    or ``runtime``). Counters: ``fired``, ``suppressed``, ``matched``."""

    def __init__(self, name, rx, pattern, session, interval, actions, source):
        self.name = name
        self.rx = rx
        self.pattern = pattern
        self.session = session
        self.interval = interval
        self.actions = actions
        self.source = source
        self.last = {}              # pane id -> time of its last action
        self.pending = {}           # pane id -> matches suppressed since
        self.fired = 0
        self.matched = 0
        self.suppressed = 0
        self.proc = None            # the running command (Popen), or None
        self.timer = None

    def info(self):
        return {"name": self.name, "match": self.pattern, "session": self.session,
                "min_interval": self.interval, "source": self.source, "matched": self.matched,
                "fired": self.fired, "suppressed": self.suppressed,
                "actions": [[k, v] if k != "toast" else [k, v, lv] for k, v, lv in self.actions]}


def _fail(where, msg):
    raise TriggerError("%s: %s" % (where, msg))


def parse_trigger(obj, where, source, names):
    """A ``Trigger`` from its dict; ``TriggerError`` when anything is off."""
    if not isinstance(obj, dict):
        _fail(where, "must be an object")
    for k in obj:
        if k not in _TRIGGER_KEYS:
            _fail(where, "unknown key %r (allowed: %s)" % (k, ", ".join(_TRIGGER_KEYS)))
    name = obj.get("name")
    if name is None:
        name = "t%d" % (len(names) + 1)
        while name in names:
            name += "_"
    if not isinstance(name, str) or not _NAME.match(name):
        _fail(where + ".name", "must be 1 to 64 characters of A-Z a-z 0-9 _ . -")
    if name in names:
        _fail(where + ".name", "%r is used twice" % name)
    pattern = obj.get("match")
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= MAX_PATTERN:
        _fail(where + ".match", "must be a regular expression of 1 to %d characters" % MAX_PATTERN)
    ic = obj.get("ignore_case", False)
    if not isinstance(ic, bool):
        _fail(where + ".ignore_case", "must be true or false")
    try:
        rx = re.compile(pattern, re.I if ic else 0)
    except re.error as e:
        _fail(where + ".match", "not a valid regular expression: %s" % e)
    session = obj.get("session")
    if session is not None:
        try:
            paths.valid_name(session)
        except paths.PathError as e:
            _fail(where + ".session", str(e))
    iv = obj.get("min_interval", DEFAULT_INTERVAL)
    if isinstance(iv, bool) or not isinstance(iv, (int, float)) or not math.isfinite(iv) \
            or not MIN_INTERVAL <= iv <= 86400:
        _fail(where + ".min_interval", "must be seconds from %g to 86400" % MIN_INTERVAL)
    acts = obj.get("actions")
    if not isinstance(acts, list) or not 1 <= len(acts) <= 8:
        _fail(where + ".actions", "must be a list of 1 to 8 actions")
    out = []
    for i, a in enumerate(acts):
        aw = "%s.actions[%d]" % (where, i)
        if not isinstance(a, dict) or not a:
            _fail(aw, "must be an object with one of toast, bell, bookmark, command")
        kinds = [k for k in a if k in _ACTION_KEYS]
        if len(kinds) != 1:
            _fail(aw, "needs exactly one of toast, bell, bookmark, command")
        kind = kinds[0]
        for k in a:
            if k not in _ACTION_KEYS[kind]:
                _fail(aw, "unknown key %r for %s" % (k, kind))
        v = a[kind]
        level = proto.TOAST_INFO
        if kind in ("toast", "bookmark"):
            if not isinstance(v, str) or len(v) > 256 or "\0" in v:
                _fail(aw + "." + kind, "must be a text of at most 256 characters")
            if kind == "toast" and "level" in a:
                if a["level"] not in _LEVELS:
                    _fail(aw + ".level", "must be info, warn or error")
                level = _LEVELS[a["level"]]
        elif kind == "bell":
            if v is not True:
                _fail(aw + ".bell", "must be true")
        else:
            if (not isinstance(v, list) or not 1 <= len(v) <= 32
                    or not all(isinstance(x, str) and x and "\0" not in x and len(x) <= 4096
                               for x in v)):
                _fail(aw + ".command", "must be a list of 1 to 32 words (a program and its "
                                       "arguments; no shell is run)")
            v = list(v)
        out.append((kind, v, level))
    return Trigger(name, rx, pattern, session, float(iv), out, source)


def parse_triggers(data, source="config"):
    """The ``Trigger`` list of a triggers file's content."""
    if not isinstance(data, dict):
        _fail("triggers", "must be a JSON object")
    if data.get("version") != 1:
        _fail("triggers", 'needs "version": 1')
    for k in data:
        if k not in ("version", "triggers"):
            _fail("triggers", "unknown key %r" % k)
    lst = data.get("triggers")
    if not isinstance(lst, list) or len(lst) > MAX_TRIGGERS:
        _fail("triggers.triggers", "must be a list of at most %d triggers" % MAX_TRIGGERS)
    out, names = [], set()
    for i, t in enumerate(lst):
        tr = parse_trigger(t, "triggers.triggers[%d]" % i, source, names)
        names.add(tr.name)
        out.append(tr)
    return out


def config_path():
    return os.path.join(paths.config_dir_path(), "triggers.json")


def load_config(path=None):
    """The triggers of the user's ``triggers.json`` ([] when there is none).
    Refused (``TriggerError``) when the file or its directory is not the
    user's own or can be written by others, is not a regular file, is larger
    than 256 KiB, or is not valid."""
    path = path or config_path()
    d = os.path.dirname(path)
    try:
        st = os.stat(d)
    except FileNotFoundError:
        return []
    except OSError as e:
        raise TriggerError("cannot read %s: %s" % (d, e.strerror or e))
    _owner(st, "directory", d)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return []
    except OSError as e:
        raise TriggerError("cannot read %s: %s" % (path, e.strerror or e))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise TriggerError("%s is not a regular file" % path)
        _owner(st, "file", path)
        if st.st_size > MAX_FILE:
            raise TriggerError("%s is larger than %d KiB" % (path, MAX_FILE >> 10))
        raw = os.read(fd, MAX_FILE + 1)
    except OSError as e:
        raise TriggerError("cannot read %s: %s" % (path, e.strerror or e))
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise TriggerError("%s is not valid JSON: %s" % (path, e))
    try:
        return parse_triggers(data)
    except TriggerError as e:
        raise TriggerError("%s (file %s)" % (e, path))


def _owner(st, what, path):
    if os.name != "posix":
        return
    if st.st_uid != os.getuid():
        raise TriggerError("%s %s is not owned by you: refused" % (what, path))
    if st.st_mode & 0o022:
        raise TriggerError("%s %s is writable by others: refused (chmod go-w)" % (what, path))


class PaneMon(object):
    """The monitor settings and state of one pane (``Pane.mon``)."""

    __slots__ = ("activity", "silence", "finish", "fin_secs", "act_fired", "sil_fired", "timer",
                 "last")

    def __init__(self):
        self.activity = False
        self.silence = None         # seconds, or None
        self.finish = None          # None, "mark" or "quiet"
        self.fin_secs = DEFAULT_QUIET
        self.act_fired = False
        self.sil_fired = False
        self.timer = None
        self.last = 0.0             # time of the last output

    def idle(self):
        return (not self.activity and self.silence is None and self.finish is None
                and not self.act_fired and not self.sil_fired)


class Monitors(object):
    """The service (see the module text)."""

    def __init__(self, srv):
        self.srv = srv
        self.triggers = []
        self.running = 0
        self.stats_ = {"reads": 0, "lines": 0, "skipped": 0, "matches": 0, "actions": 0,
                       "suppressed": 0, "commands": 0, "command_errors": 0, "scan_us": 0.0}
        self.config_error = None

    # ---- triggers -------------------------------------------------------------------
    def load_config(self):
        """(Re)read the user's triggers file; runtime triggers stay. Returns
        the error message or None."""
        try:
            conf = load_config()
            self.config_error = None
        except TriggerError as e:
            self.srv.log_error("triggers: %s: none from the file are active" % e)
            conf = []
            self.config_error = str(e)
        keep = [t for t in self.triggers if t.source == "runtime"]
        names = set(t.name for t in keep)
        conf = [t for t in conf if t.name not in names]
        self._stop_all(t for t in self.triggers if t.source == "config")
        self.triggers = conf + keep
        return self.config_error

    def add(self, obj):
        names = set(t.name for t in self.triggers)
        if len(self.triggers) >= MAX_TRIGGERS:
            raise TriggerError("more than %d triggers" % MAX_TRIGGERS)
        t = parse_trigger(obj, "trigger", "runtime", names)
        self.triggers.append(t)
        return t

    def remove(self, name):
        for t in self.triggers:
            if t.name == name:
                self._stop_all([t])
                self.triggers.remove(t)
                return True
        return False

    def _stop_all(self, trs):
        for t in trs:
            if t.timer is not None:
                t.timer.cancel()
                t.timer = None
            if t.proc is not None:
                self._kill(t)

    def close(self):
        self._stop_all(list(self.triggers))
        for s in self.srv.sessions:
            for p in s.panes():
                if p.mon is not None and p.mon.timer is not None:
                    p.mon.timer.cancel()
                    p.mon.timer = None

    # ---- the hook ---------------------------------------------------------------------
    def output(self, pane, data):
        """After a read of ``pane`` was fed to its emulator."""
        vt = pane.vt
        marks = vt.marks
        if marks and (pane.sh is None or marks[-1] is not pane.sh.seen):
            self._marks(pane)
        m = pane.mon
        if m is not None:
            self._activity(pane, m)
        if self.triggers and not vt.modes.alt_screen and pane.window is not None:
            self._scan(pane, data)

    # ---- marks (X7.4) -------------------------------------------------------------------
    def _marks(self, pane):
        for ev in shellcmd.track(self.srv, pane):
            if ev[0] == "D":
                self._finished(pane, ev[2], ev[3])

    def _finished(self, pane, status, secs):
        m = pane.mon
        if m is None or m.finish != "mark":
            return
        m.finish = None
        self.alert(pane, "pane %d: command finished (%s, %s)" % (
            pane.id, "exit %d" % status if status is not None else "no status", notify.fmt_secs(secs)),
            proto.TOAST_INFO if not status else proto.TOAST_WARN, bell=True)
        self._release(pane)

    # ---- activity and silence -----------------------------------------------------------
    def visible(self, pane):
        w = pane.window
        if w is None:
            return False
        s = w.session
        return bool(s.clients) and s.active is w and (not w.zoomed or w.zoomed == pane.id)

    def flags(self, pane):
        """``PF_ACTIVITY`` / ``PF_SILENCE`` of ``pane`` for LAYOUT; an
        activity flag ends once the pane is seen."""
        m = pane.mon
        if m is None:
            return 0
        f = 0
        if m.act_fired:
            if self.visible(pane):
                m.act_fired = False
            else:
                f |= proto.PF_ACTIVITY
        if m.sil_fired:
            f |= proto.PF_SILENCE
        return f

    def _activity(self, pane, m):
        now = self.srv.loop.clock()
        m.last = now
        if m.sil_fired:
            m.sil_fired = False
            if pane.window is not None:
                self.srv.send_layout(pane.window.session)
        if m.activity and not m.act_fired and not self.visible(pane):
            m.act_fired = True
            if pane.window is not None:
                self.srv.send_layout(pane.window.session)
                notify.toast(self.srv, pane.window.session, "activity in pane %d (%s)" % (
                    pane.id, pane.window.name), proto.TOAST_INFO, pane.id)
        if m.timer is None and self._quiet_secs(m) is not None:
            m.timer = self.srv.loop.call_at(now + self._quiet_secs(m), self._due, pane)

    @staticmethod
    def _quiet_secs(m):
        ns = []
        if m.silence is not None and not m.sil_fired:
            ns.append(m.silence)
        if m.finish == "quiet":
            ns.append(m.fin_secs)
        return min(ns) if ns else None

    def _due(self, pane):
        m = pane.mon
        if m is None:
            return
        m.timer = None
        if self.srv.ps.get(pane.id) is not pane or pane.window is None:
            return
        n = self._quiet_secs(m)
        if n is None:
            return
        now = self.srv.loop.clock()
        left = m.last + n - now
        if left > 0.001:
            m.timer = self.srv.loop.call_at(m.last + n, self._due, pane)
            return
        quiet = now - m.last if m.last else n
        s = pane.window.session
        if m.finish == "quiet" and quiet >= m.fin_secs - 0.001:
            m.finish = None
            self.alert(pane, "pane %d has been quiet for %s: the command may have finished"
                       % (pane.id, notify.fmt_secs(quiet)), proto.TOAST_INFO, bell=True)
        if m.silence is not None and not m.sil_fired and quiet >= m.silence - 0.001:
            m.sil_fired = True
            self.alert(pane, "silence in pane %d (%s): no output for %s"
                       % (pane.id, pane.window.name, notify.fmt_secs(quiet)), proto.TOAST_INFO, bell=True)
            self.srv.send_layout(s)
        self._release(pane)
        m = pane.mon
        if m is not None and m.timer is None:       # the other monitor, if still waiting
            n2 = self._quiet_secs(m)
            if n2 is not None:
                m.timer = self.srv.loop.call_at(max(m.last + n2, now), self._due, pane)

    def _release(self, pane):
        if pane.mon is not None and pane.mon.idle():
            pane.mon = None

    def alert(self, pane, text, level, bell=False):
        w = pane.window
        if w is None:
            return
        notify.toast(self.srv, w.session, text, level, pane.id)
        if bell:
            notify.bell(self.srv, w.session, pane.id)

    def set(self, pane, activity=None, silence=False, finish=None, quiet=None):
        """Change a pane's monitors: ``activity`` bool, ``silence`` seconds
        or None (``False``: leave), ``finish`` bool (notify when the command
        finishes), ``quiet`` seconds for the no-marks fallback."""
        m = pane.mon
        if m is None:
            m = pane.mon = PaneMon()
            m.last = self.srv.loop.clock()
        if activity is not None:
            m.activity = bool(activity)
            if not activity:
                m.act_fired = False
        if silence is not False:
            m.silence = silence
            m.sil_fired = False
        if finish is not None:
            if finish:
                m.finish = "mark" if pane.sh is not None else "quiet"
                if quiet is not None:
                    m.fin_secs = quiet
            else:
                m.finish = None
        if m.timer is None and self._quiet_secs(m) is not None:
            m.timer = self.srv.loop.call_at(self.srv.loop.clock() + self._quiet_secs(m), self._due, pane)
        elif m.timer is not None and self._quiet_secs(m) is None:
            m.timer.cancel()
            m.timer = None
        if pane.window is not None:
            self.srv.send_layout(pane.window.session)
        self._release(pane)

    def pane_gone(self, pane):
        m = pane.mon
        if m is not None and m.timer is not None:
            m.timer.cancel()
            m.timer = None

    # ---- triggers: scanning ---------------------------------------------------------------
    def _scan(self, pane, data):
        carry = pane.tcarry
        if carry:
            data = carry + data
        end = data.rfind(b"\n")
        if end < 0:
            pane.tcarry = data[-CARRY:]
            return
        pane.tcarry = data[end + 1:][-CARRY:]
        st = self.stats_
        st["reads"] += 1
        # the newest finished lines of this read
        lines = []
        pos = end
        n = 0
        while pos >= 0 and n < LINES_PER_READ:
            start = data.rfind(b"\n", 0, pos) + 1
            lines.append(data[start:pos])
            pos = start - 1
            n += 1
        st["lines"] += n
        if pos >= 0:
            st["skipped"] += data.count(b"\n", 0, pos + 1)
        lines.reverse()
        loop = self.srv.loop
        t0 = time.perf_counter()
        trs = self.triggers
        sname = pane.window.session.name if pane.window is not None else None
        for i, raw in enumerate(lines):
            if raw.endswith(b"\r"):
                raw = raw[:-1]
            if b"\x1b" in raw or b"\r" in raw:
                raw = _ESC.sub(b"", raw.rsplit(b"\r", 1)[-1] if b"\r" in raw else raw)
            if not raw:
                continue
            text = raw[:MAX_LINE * 2].decode("utf-8", "replace")[:MAX_LINE]
            for t in trs:
                if t.session is not None and t.session != sname:
                    continue
                if t.rx.search(text) is not None:
                    st["matches"] += 1
                    t.matched += 1
                    self._match(t, pane, text, loop.clock())
            if not (i & 15) and time.perf_counter() - t0 > SCAN_SECONDS:
                st["skipped"] += len(lines) - i - 1
                break
        st["scan_us"] += (time.perf_counter() - t0) * 1e6

    # ---- triggers: actions ----------------------------------------------------------------
    def _match(self, t, pane, text, now):
        last = t.last.get(pane.id)
        if last is not None and now - last < t.interval:
            t.suppressed += 1
            t.pending[pane.id] = t.pending.get(pane.id, 0) + 1
            self.stats_["suppressed"] += 1
            return
        t.last[pane.id] = now
        if len(t.last) > 256:                       # panes that are gone
            for k in [k for k in t.last if self.srv.ps.get(k) is None]:
                del t.last[k]
                t.pending.pop(k, None)
        more = t.pending.pop(pane.id, 0)
        t.fired += 1
        self.stats_["actions"] += 1
        line = notify.clean(text, 120)
        for kind, v, level in t.actions:
            if kind == "toast":
                msg = v.replace("{line}", line) if v else "trigger %s: %s" % (t.name, line)
                if more:
                    msg += " (+%d more)" % more
                self.alert(pane, msg, level, bell=False)
            elif kind == "bell":
                if pane.window is not None:
                    notify.bell(self.srv, pane.window.session, pane.id)
            elif kind == "bookmark":
                self._bookmark(pane, v.replace("{line}", line) if v else line)
            else:
                self._run(t, pane, v, text)

    def _bookmark(self, pane, text):
        tap = self.srv.rec.taps.get(pane.id)
        if tap is not None:
            tap.mark("U", pane.vt.top + pane.vt.cy, notify.clean(text, 256),
                     self.srv.loop.clock())

    def _run(self, t, pane, argv, text):
        """Start a trigger's command: an argument list, no shell, the match
        in ``CONMUX_MATCH``; one at a time per trigger, ``MAX_RUNNING`` in
        all."""
        if t.proc is not None:
            if t.proc.poll() is None:
                self.stats_["suppressed"] += 1
                return
            self._reap(t)
        if self.running >= MAX_RUNNING:
            self.stats_["suppressed"] += 1
            return
        env = dict(os.environ)
        for k in ("CONMUX_MATCH", "CONMUX_PANE", "CONMUX_TRIGGER", "CONMUX_SESSION"):
            env.pop(k, None)
        env["CONMUX_MATCH"] = notify.clean(text, 2048)
        env["CONMUX_PANE"] = str(pane.id)
        env["CONMUX_TRIGGER"] = t.name
        if pane.window is not None:
            env["CONMUX_SESSION"] = pane.window.session.name
        try:
            t.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, env=env, cwd="/",
                                      close_fds=True, start_new_session=True)
        except OSError as e:
            t.proc = None
            self.stats_["command_errors"] += 1
            self.srv.log_error("trigger %s: cannot run %s: %s" % (t.name, argv[0], e.strerror or e))
            return
        self.running += 1
        self.stats_["commands"] += 1
        t.timer = self.srv.loop.call_later(COMMAND_SECONDS, self._expired, t, t.proc)

    def _expired(self, t, proc):
        t.timer = None
        if t.proc is proc and proc.poll() is None:
            self.srv.log_error("trigger %s: command ran for %d s: killed" % (t.name, COMMAND_SECONDS))
            self._kill(t)
        elif t.proc is proc:
            self._reap(t)

    def _kill(self, t):
        proc = t.proc
        if proc is None:
            return
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        self._reap(t)

    def _reap(self, t):
        proc, t.proc = t.proc, None
        if t.timer is not None:
            t.timer.cancel()
            t.timer = None
        if proc is not None:
            self.running = max(0, self.running - 1)
            try:
                proc.wait(0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def stats(self):
        d = dict(self.stats_)
        d["scan_us"] = round(d["scan_us"], 1)
        d["triggers"] = [t.info() for t in self.triggers]
        d["running"] = self.running
        d["config_error"] = self.config_error
        d["armed"] = sum(1 for sess in self.srv.sessions for p in sess.panes()
                         if p.mon is not None and p.mon.timer is not None)
        return d


class MonitorCommands(object):
    """Commands of X7.4 and X7.5 (see the module text)."""

    # ---- monitors (X7.5) ------------------------------------------------------------------
    def cmd_set_monitor(self, c, args):
        """``set-monitor {pane?, activity?: bool | "toggle", silence?: secs | null,
        finish?: bool | "toggle", quiet?: secs}`` -> ``{pane, activity, silence,
        finish}``. ``silence``: seconds without output that raise a toast, a
        bell and ``PF_SILENCE`` (null: off). ``finish``: notify when the
        command running (or the next one) ends: by the D mark when the pane
        has marks, else by ``quiet`` seconds of silence (default 10)."""
        p = self._pane(c, args)
        activity = args.get("activity")
        if activity == "toggle":
            activity = not (p.mon is not None and p.mon.activity)
        elif activity is not None and not isinstance(activity, bool):
            raise CmdError("bad-args", 'activity must be true, false or "toggle"')
        silence = False
        if "silence" in args:
            silence = args["silence"]
            if silence is not None and (isinstance(silence, bool)
                                        or not isinstance(silence, (int, float))
                                        or not 0.1 <= silence <= 86400):
                raise CmdError("bad-args", "silence must be seconds from 0.1 to 86400, or null")
        finish = args.get("finish")
        if finish == "toggle":
            finish = not (p.mon is not None and p.mon.finish is not None)
        elif finish is not None and not isinstance(finish, bool):
            raise CmdError("bad-args", 'finish must be true, false or "toggle"')
        quiet = args.get("quiet")
        if quiet is not None and (isinstance(quiet, bool) or not isinstance(quiet, (int, float))
                                  or not 0.1 <= quiet <= 86400):
            raise CmdError("bad-args", "quiet must be seconds from 0.1 to 86400")
        self.monitors.set(p, activity, silence, finish, quiet)
        m = p.mon
        return {"pane": p.id, "activity": bool(m and m.activity),
                "silence": m.silence if m else None, "finish": m.finish if m else None}

    # ---- triggers -------------------------------------------------------------------------
    def cmd_trigger_add(self, c, args):
        """``trigger-add {name?, match, ignore_case?, session?,
        min_interval?, actions}`` -> ``{name}``: a runtime trigger (kept
        until the server stops), by a read-write client; the action
        ``command`` takes an argument list. Format: ``docs/triggers.md``."""
        try:
            t = self.monitors.add(args)
        except TriggerError as e:
            raise CmdError("bad-args", str(e))
        return {"name": t.name}

    def cmd_trigger_remove(self, c, args):
        """``trigger-remove {name}``."""
        name = args.get("name")
        if not isinstance(name, str) or not self.monitors.remove(name):
            raise CmdError("failed", "no trigger %r" % (name,))
        return {"name": name}

    def cmd_trigger_list(self, c, args):
        """``trigger-list {}`` -> ``{triggers: [...], config_error, file}``."""
        return {"triggers": [t.info() for t in self.monitors.triggers],
                "config_error": self.monitors.config_error, "file": config_path()}

    def cmd_trigger_reload(self, c, args):
        """``trigger-reload {}`` -> ``{triggers: n}``: read the user's
        ``triggers.json`` again; ``failed`` with the reason when it is not
        valid (the triggers from the file are then off)."""
        err = self.monitors.load_config()
        if err:
            raise CmdError("failed", err)
        return {"triggers": len([t for t in self.monitors.triggers if t.source == "config"])}
