"""
sim.py: made-up data for the live pages, the same on every run.

A ``Sim`` holds a seed and a clock and hands out generators. Each generator
has its own ``random.Random`` seeded from the sim's seed and the generator's
name, so what one page draws does not depend on which other pages ran first:

    from demo.kit import sim

    data = sim.for_app(app)                # one Sim per app, on app.clock
    cpu = data.walk("cpu", n=60)           # 60 values to start with
    cpu.step()                             # one more; the oldest drops off
    line = data.logs("tail").next()        # LogLine(seq, time, stamp, level, source, text)
    table = data.processes("top", n=20)    # .rows -> [Process], .step() moves them

With the same seed and a frozen clock (``demo.build(static=True)`` makes
``app.clock`` return 0.0) every generator gives the same values in the same
order, which is what keeps first-frame snapshots stable.

Generators are plain objects with state. A page keeps them in ``page.state``
so they survive a remount; ``Sim`` itself keeps no reference to them.
"""
import math
import random
import string
import time
import weakref
from collections import namedtuple

__all__ = ["SEED", "STATIC_TIME", "Sim", "for_app", "clock_hms", "Walk", "Wave", "LogFeed", "LogLine",
           "Processes", "Process", "Jobs", "Job", "Market", "Quote", "Pulse",
           "LEVELS", "LEVEL_ROLES", "JOB_ROLES"]

#: The seed every page gets unless it asks for another.
SEED = 215
#: ``(hour, minute, second)`` the clocks of an app show that is not live.
STATIC_TIME = (10, 8, 42)

LogLine = namedtuple("LogLine", "seq time stamp level source text")
Process = namedtuple("Process", "pid name user cpu mem threads state")
Job = namedtuple("Job", "id name source target schedule status progress size_gb files last_run")
Quote = namedtuple("Quote", "symbol name price change pct volume history")

#: Log levels, least to most severe.
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
#: Theme role a level is usually drawn in.
LEVEL_ROLES = {"DEBUG": "textMuted", "INFO": "info", "WARN": "warning", "ERROR": "danger"}
#: Theme role for a backup job status.
JOB_ROLES = {"ok": "success", "running": "info", "queued": "textDim",
             "warning": "warning", "failed": "danger"}


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


# --------------------------------------------------------------------------- #
class Sim:
    """A seed, a clock and the generators made from them.

    ``seed``   any int or string; the same seed gives the same data
    ``clock``  callable returning seconds (``time.monotonic`` by default)
    """

    def __init__(self, seed=SEED, clock=None):
        self.seed = seed
        self.clock = clock if clock is not None else time.monotonic

    def now(self):
        return self.clock()

    def rng(self, *name):
        """A ``random.Random`` of its own for ``name``: the same seed and
        name always start the same sequence."""
        return random.Random("%s/%s" % (self.seed, "/".join(str(n) for n in name)))

    def walk(self, name="walk", n=60, start=50.0, step=4.0, lo=0.0, hi=100.0):
        """A random walk between ``lo`` and ``hi``, pre-filled with ``n`` values."""
        return Walk(self.rng("walk", name), n, start, step, lo, hi)

    def wave(self, name="wave", parts=None, lo=0.0, hi=100.0, noise=0.0):
        """A mix of sines read off the clock; see ``Wave``."""
        return Wave(self.rng("wave", name), self.clock, parts, lo, hi, noise)

    def logs(self, name="logs", start=9 * 3600.0):
        """A log line generator; see ``LogFeed``."""
        return LogFeed(self.rng("logs", name), start)

    def processes(self, name="processes", n=24):
        """A process list that moves; see ``Processes``."""
        return Processes(self.rng("processes", name), n)

    def jobs(self, name="jobs", n=8):
        """Backup jobs; see ``Jobs``."""
        return Jobs(self.rng("jobs", name), n)

    def market(self, name="market", n=12, history=40):
        """Market rows with a price history each; see ``Market``."""
        return Market(self.rng("market", name), n, history)

    def pulse(self, seconds):
        """A ``Pulse`` on this sim's clock: how many steps are due."""
        return Pulse(self.clock, seconds)


_SIMS = weakref.WeakKeyDictionary()


def for_app(app, seed=None):
    """The ``Sim`` of ``app``: seeded with ``SEED`` and reading ``app.clock``
    (``time.monotonic`` when the app has none). One object per app, so every
    page gets its generators the same way. With ``seed`` a new, unshared
    ``Sim`` on the same clock."""
    clock = getattr(app, "clock", None) or time.monotonic
    if seed is not None:
        return Sim(seed, clock)
    try:
        sim = _SIMS.get(app)
        if sim is None or sim.clock is not clock:
            sim = _SIMS[app] = Sim(SEED, clock)
        return sim
    except TypeError:                   # an app that cannot be weakly referenced
        return Sim(SEED, clock)


def clock_hms(app):
    """``(hour, minute, second)`` for a clock face.

    A live app (``app.live``: on the real clock, in front of a person) gets
    the local time. Any other gets ``STATIC_TIME`` plus its own clock: a
    static app's clock stands still, so a snapshot always reads the same,
    and the tour recorder's made-up clock makes every recording tick the
    same way."""
    if getattr(app, "live", not getattr(app, "static", False)):
        now = time.localtime()
        return now.tm_hour, now.tm_min, now.tm_sec
    h, m, s = STATIC_TIME
    secs = h * 3600 + m * 60 + s + int(app.clock())
    return secs // 3600 % 24, secs // 60 % 60, secs % 60


# --------------------------------------------------------------------------- #
class Pulse:
    """Turns a clock into step counts: ``due()`` says how many whole periods
    of ``seconds`` passed since it last said so. Never more than ``limit``
    at once (a page that was away does not replay an hour of steps). With a
    frozen clock it is always 0."""

    def __init__(self, clock, seconds, limit=50):
        self.clock = clock
        self.seconds = max(1e-6, float(seconds))
        self.limit = int(limit)
        self._last = clock()

    def due(self, now=None):
        now = self.clock() if now is None else now
        n = int((now - self._last) / self.seconds)
        if n <= 0:
            if now < self._last:        # the clock went back: start again
                self._last = now
            return 0
        self._last += n * self.seconds
        return min(n, self.limit)


# --------------------------------------------------------------------------- #
class Walk:
    """A bounded random walk that drifts back toward the middle.

    ``values`` holds the last ``n`` (oldest first) and is ready to hand to a
    ``Sparkline`` or as one ``LineChart`` series. ``step()`` adds one."""

    def __init__(self, rng, n=60, start=50.0, step=4.0, lo=0.0, hi=100.0):
        self._rng = rng
        self.n = max(1, int(n))
        self.lo, self.hi = float(lo), float(hi)
        self.size = float(step)
        self._v = _clamp(float(start), self.lo, self.hi)
        self.values = []
        self.step(self.n)

    @property
    def value(self):
        """The newest value."""
        return self.values[-1]

    def step(self, count=1):
        """Add ``count`` values, drop the oldest beyond ``n``; returns the newest."""
        rng, lo, hi = self._rng, self.lo, self.hi
        mid = (lo + hi) / 2.0
        v = self._v
        for _ in range(max(0, int(count))):
            v += rng.uniform(-self.size, self.size) + (mid - v) * 0.03
            if v < lo:
                v = lo + (lo - v) * 0.5
            elif v > hi:
                v = hi - (v - hi) * 0.5
            v = _clamp(v, lo, hi)
            self.values.append(round(v, 2))
        self._v = v
        if len(self.values) > self.n:
            del self.values[:len(self.values) - self.n]
        return self.values[-1]


class Wave:
    """A sum of sines between ``lo`` and ``hi``, a function of time.

    ``parts`` is a list of ``(amplitude, period_seconds)`` or ``(amplitude,
    period_seconds, phase)``; by default three parts with phases drawn from
    the generator's own random sequence. ``noise`` adds that share of the
    range as jitter (0 = a pure function of ``t``)."""

    def __init__(self, rng, clock, parts=None, lo=0.0, hi=100.0, noise=0.0):
        self._rng = rng
        self.clock = clock
        self.lo, self.hi = float(lo), float(hi)
        self.noise = float(noise)
        if parts is None:
            parts = ((1.0, 11.0), (0.5, 4.3), (0.25, 1.7))
        self.parts = []
        for p in parts:
            phase = p[2] if len(p) > 2 else rng.uniform(0.0, 2 * math.pi)
            self.parts.append((float(p[0]), max(1e-6, float(p[1])), float(phase)))
        self._total = sum(abs(a) for a, _p, _f in self.parts) or 1.0

    def at(self, t=None):
        """The value at ``t`` seconds (the clock's now by default)."""
        t = self.clock() if t is None else t
        s = sum(a * math.sin(2 * math.pi * t / p + f) for a, p, f in self.parts)
        v = 0.5 + 0.5 * s / self._total
        if self.noise:
            v += self._rng.uniform(-self.noise, self.noise)
        return round(self.lo + (self.hi - self.lo) * _clamp(v, 0.0, 1.0), 2)

    def series(self, n, dt=1.0, t=None):
        """``n`` values ``dt`` seconds apart, the last one at ``t``."""
        t = self.clock() if t is None else t
        return [self.at(t - (n - 1 - i) * dt) for i in range(max(0, int(n)))]


# --------------------------------------------------------------------------- #
_RESOURCES = ("orders", "users", "invoices", "sessions", "reports", "items", "search")
_USERS = ("ana", "ben", "chloe", "dmitri", "elif", "farid", "grace", "hiro", "ines", "jonas")
_TABLES = ("orders", "users", "audit_log", "invoices", "sessions", "inventory")
_QUEUES = ("mail", "thumbnails", "exports", "billing", "indexing")
_HOSTS = ("web-01", "web-02", "db-01", "cache-01", "worker-03", "edge-ams", "edge-fra")

# (level, source, text): the fields in braces are filled per line.
_LOG_TEMPLATES = (
    ("DEBUG", "api", "route matched /v1/{res}/{id} handler={res}.show"),
    ("DEBUG", "cache", "hit key={res}:{id} ttl={secs}s"),
    ("DEBUG", "db", "pool checkout conn={small} idle={small2}"),
    ("DEBUG", "worker", "heartbeat queue={queue} lag={ms}ms"),
    ("INFO", "api", "GET /v1/{res} 200 {ms}ms"),
    ("INFO", "api", "GET /v1/{res}/{id} 200 {ms}ms"),
    ("INFO", "api", "POST /v1/{res} 201 {ms}ms"),
    ("INFO", "api", "DELETE /v1/{res}/{id} 204 {ms}ms"),
    ("INFO", "auth", "login ok user={user} from {ip}"),
    ("INFO", "auth", "token refreshed user={user}"),
    ("INFO", "db", "query {table} rows={n} in {ms}ms"),
    ("INFO", "worker", "job {id} done queue={queue} in {secs}s"),
    ("INFO", "scheduler", "started nightly-{queue} run={id}"),
    ("INFO", "cache", "evicted {n} keys, {pct}% full"),
    ("INFO", "backup", "snapshot {id} uploaded, {n} files, {mb} MB"),
    ("WARN", "api", "GET /v1/{res} 429 rate limited client={ip}"),
    ("WARN", "db", "slow query {table} took {slow}ms"),
    ("WARN", "auth", "failed login user={user} from {ip} attempt {small}"),
    ("WARN", "worker", "retry {small}/5 job {id} queue={queue}"),
    ("WARN", "disk", "{host} /var at {pct}% of capacity"),
    ("WARN", "cache", "miss ratio {pct}% over the last minute"),
    ("ERROR", "api", "POST /v1/{res} 500 {slow}ms upstream timeout"),
    ("ERROR", "db", "deadlock detected on {table}, transaction {id} rolled back"),
    ("ERROR", "worker", "job {id} failed queue={queue}: connection reset by {host}"),
    ("ERROR", "auth", "account locked user={user} after {small} attempts"),
    ("ERROR", "backup", "snapshot {id} aborted: {host} unreachable"),
)
_LEVEL_WEIGHTS = (("DEBUG", 14), ("INFO", 62), ("WARN", 16), ("ERROR", 8))


def _stamp(seconds):
    seconds = seconds % 86400.0
    whole = int(seconds)
    return "%02d:%02d:%02d.%03d" % (whole // 3600, whole // 60 % 60, whole % 60,
                                    int((seconds - whole) * 1000))


def _log_fields():
    """field name -> ``fn(rng)`` giving its value for one line."""
    def pick(seq):
        n = len(seq)
        return lambda rng: seq[int(rng.random() * n)]

    def between(lo, hi):
        span = hi - lo
        return lambda rng: lo + int(rng.random() * span)

    def ip(rng):
        r = rng.random
        return "10.%d.%d.%d" % (int(r() * 4), int(r() * 256), 1 + int(r() * 254))

    return {"res": pick(_RESOURCES), "id": between(1000, 99999), "user": pick(_USERS),
            "table": pick(_TABLES), "queue": pick(_QUEUES), "host": pick(_HOSTS), "ip": ip,
            "ms": between(2, 180), "slow": between(900, 9000), "secs": between(1, 90),
            "n": between(1, 5000), "mb": between(12, 4096), "pct": between(71, 99),
            "small": between(1, 6), "small2": between(0, 12)}


_LOG_FIELDS = _log_fields()


def _compiled(template):
    """``(source, text, ((field, maker), ...))`` of a template: only the
    fields its text names are drawn, in the order they first appear."""
    _level, source, text = template
    names = []
    for _lit, name, _spec, _conv in string.Formatter().parse(text):
        if name and name not in names:
            names.append(name)
    return source, text, tuple((name, _LOG_FIELDS[name]) for name in names)


class LogFeed:
    """Log lines with levels and messages that read like a service's.

    ``next()`` returns a ``LogLine``: ``seq`` (1, 2, ...), ``time`` (seconds
    of the day), ``stamp`` (``"09:00:01.250"``), ``level`` (one of
    ``LEVELS``), ``source`` and ``text``. The feed's own time moves forward
    by a random gap per line, or by ``dt`` seconds when given, so stamps do
    not depend on the wall clock.

    ``snapshot()`` gives the feed's position as plain data and
    ``restore(snapshot)`` puts a feed of the same seed and name there, so a
    long history can be made once and shared (the log explorer does)."""

    def __init__(self, rng, start=9 * 3600.0):
        self._rng = rng
        self.seq = 0
        self.time = float(start)
        self._by_level = {lv: [_compiled(t) for t in _LOG_TEMPLATES if t[0] == lv]
                          for lv in LEVELS}
        total = float(sum(w for _lv, w in _LEVEL_WEIGHTS))
        acc, self._cuts = 0.0, []
        for lv, w in _LEVEL_WEIGHTS:
            acc += w / total
            self._cuts.append((acc, lv))

    def next(self, dt=None):
        rng = self._rng
        rand = rng.random
        self.seq += 1
        self.time += rng.expovariate(1.4) if dt is None else max(0.0, float(dt))
        at = rand()
        level = self._cuts[-1][1]
        for cut, lv in self._cuts:
            if at < cut:
                level = lv
                break
        templates = self._by_level[level]
        source, text, makers = templates[int(rand() * len(templates))]
        fields = {name: make(rng) for name, make in makers}
        return LogLine(self.seq, self.time, _stamp(self.time), level, source,
                       text.format(**fields))

    def snapshot(self):
        """``(seq, time, state of the random generator)``."""
        return self.seq, self.time, self._rng.getstate()

    def restore(self, snapshot):
        """Go on from where ``snapshot()`` was taken."""
        self.seq, self.time, state = snapshot
        self._rng.setstate(state)

    def take(self, n, dt=None):
        """The next ``n`` lines as a list."""
        return [self.next(dt) for _ in range(max(0, int(n)))]


# --------------------------------------------------------------------------- #
_PROC_NAMES = ("systemd", "sshd", "postgres", "nginx", "python3", "node", "redis-server",
               "dockerd", "containerd", "cron", "rsyslogd", "java", "backupd", "indexer",
               "prometheus", "grafana", "bash", "kworker/0:1", "kworker/3:2", "chronyd",
               "haproxy", "celery", "gunicorn", "logrotate", "udevd", "dbus-daemon",
               "memcached", "php-fpm", "rabbitmq", "etcd", "vault", "consul")
_PROC_USERS = ("root", "root", "postgres", "www-data", "app", "app", "redis", "root")


class Processes:
    """A process list whose CPU and memory figures move.

    ``rows`` is a list of ``Process`` tuples (``pid``, ``name``, ``user``,
    ``cpu`` in percent of one core, ``mem`` in MB, ``threads``, ``state``),
    in pid order. ``step()`` moves the figures; ``kill(pid)`` removes one."""

    def __init__(self, rng, n=24):
        self._rng = rng
        self._rows = []
        pid = 1
        for i in range(max(0, int(n))):
            name = _PROC_NAMES[i % len(_PROC_NAMES)]
            if i >= len(_PROC_NAMES):
                name = "%s:%d" % (name, i // len(_PROC_NAMES))
            busy = rng.random() < 0.3
            self._rows.append([
                pid, name, _PROC_USERS[i % len(_PROC_USERS)],
                round(rng.uniform(8, 70) if busy else rng.uniform(0, 4), 1),
                round(rng.uniform(4, 900), 1), rng.randrange(1, 64),
                "running" if busy else "sleeping"])
            pid += rng.randrange(3, 400)

    @property
    def rows(self):
        return [Process(*r) for r in self._rows]

    def step(self):
        """Move every process a little. Returns ``rows``."""
        rng = self._rng
        for r in self._rows:
            busy = r[6] == "running"
            if rng.random() < 0.04:
                busy = not busy
                r[6] = "running" if busy else "sleeping"
            aim = 35.0 if busy else 1.0
            r[3] = round(_clamp(r[3] + (aim - r[3]) * 0.2 + rng.uniform(-6, 6) * (busy or 0.1),
                                0.0, 100.0), 1)
            r[4] = round(_clamp(r[4] + rng.uniform(-3, 3.2), 1.0, 4096.0), 1)
        return self.rows

    def kill(self, pid):
        """Remove the process with this pid. True when there was one."""
        for i, r in enumerate(self._rows):
            if r[0] == pid:
                del self._rows[i]
                return True
        return False

    def cpu_total(self):
        """Sum of the ``cpu`` column."""
        return round(sum(r[3] for r in self._rows), 1)

    def mem_total(self):
        """Sum of the ``mem`` column, MB."""
        return round(sum(r[4] for r in self._rows), 1)


# --------------------------------------------------------------------------- #
_JOB_NAMES = ("Documents", "Mail archive", "Photo library", "Database dumps", "Source repos",
              "VM images", "Web root", "Finance share", "Design assets", "Home folders",
              "Config sets", "Media masters")
_JOB_SOURCES = ("/home", "/var/mail", "/srv/photos", "/var/backups/db", "/srv/git",
                "/var/lib/vm", "/var/www", "//fs01/finance", "//fs01/design", "/home",
                "/etc", "/srv/media")
_JOB_TARGETS = ("vault-a", "vault-b", "offsite-1", "tape-07", "cloud-eu")
_JOB_SCHEDULES = ("daily 02:00", "daily 23:30", "hourly", "weekly Sun 03:00",
                  "weekdays 19:00", "monthly 1st 01:00")
_JOB_LAST = ("today 02:00", "today 03:14", "yesterday 23:30", "yesterday 19:00",
             "2 days ago", "3 days ago", "last Sunday", "never")


class Jobs:
    """Backup jobs for a job table.

    ``rows`` is a list of ``Job`` tuples: ``id``, ``name``, ``source``,
    ``target``, ``schedule``, ``status`` (``ok``, ``running``, ``queued``,
    ``warning``, ``failed``), ``progress`` (0..100), ``size_gb``, ``files``,
    ``last_run``. ``step()`` advances the running ones and starts the next
    queued job when one finishes."""

    def __init__(self, rng, n=8):
        self._rng = rng
        self._rows = []
        for i in range(max(0, int(n))):
            k = i % len(_JOB_NAMES)
            roll = rng.random()
            status = ("running" if i == 1 else "queued" if roll < 0.2 else
                      "failed" if roll < 0.3 else "warning" if roll < 0.42 else "ok")
            progress = (round(rng.uniform(8, 80), 1) if status == "running"
                        else 0.0 if status == "queued" else 100.0)
            name = _JOB_NAMES[k] if i < len(_JOB_NAMES) else "%s %d" % (_JOB_NAMES[k], i + 1)
            self._rows.append([
                "JOB-%03d" % (i + 1), name, _JOB_SOURCES[k], rng.choice(_JOB_TARGETS),
                rng.choice(_JOB_SCHEDULES), status, progress,
                round(rng.uniform(0.4, 860.0), 1), rng.randrange(120, 480000),
                "now" if status == "running" else rng.choice(_JOB_LAST)])

    @property
    def rows(self):
        return [Job(*r) for r in self._rows]

    def step(self):
        """Advance the running jobs. Returns ``rows``."""
        rng = self._rng
        finished = False
        for r in self._rows:
            if r[5] != "running":
                continue
            r[6] = round(min(100.0, r[6] + rng.uniform(0.4, 3.5)), 1)
            if r[6] >= 100.0:
                r[5] = "warning" if rng.random() < 0.15 else "ok"
                r[9] = "just now"
                finished = True
        if finished or not any(r[5] == "running" for r in self._rows):
            for r in self._rows:
                if r[5] == "queued":
                    r[5], r[6], r[9] = "running", 0.0, "now"
                    break
        return self.rows

    def start(self, job_id):
        """Put a job in the running state from 0. True when it exists."""
        for r in self._rows:
            if r[0] == job_id:
                r[5], r[6], r[9] = "running", 0.0, "now"
                return True
        return False


# --------------------------------------------------------------------------- #
_SYMBOLS = (("ACME", "Acme Tooling"), ("GLBX", "Globex Freight"), ("INTK", "Initek Systems"),
            ("UMBR", "Umbra Biotech"), ("HLIO", "Helio Energy"), ("NRTH", "Northwind Foods"),
            ("TYRL", "Tyrel Robotics"), ("VNDL", "Vandelay Imports"), ("WNKA", "Wonka Sweets"),
            ("APRT", "Aperture Optics"), ("SOYL", "Soylent Farms"), ("OSCP", "Oscorp Labs"),
            ("NKTM", "Nakatomi Trading"), ("STRL", "Sterling Media"), ("PIED", "Piper Networks"),
            ("DNDR", "Dunder Paper"))


class Market:
    """Rows of made-up quotes, each with its own price history.

    ``rows`` is a list of ``Quote`` tuples: ``symbol``, ``name``, ``price``,
    ``change`` and ``pct`` against the first price of the history,
    ``volume`` and ``history`` (a list, oldest first, ``history`` long).
    ``step()`` moves every price once."""

    def __init__(self, rng, n=12, history=40):
        self._rng = rng
        self.history = max(2, int(history))
        self._rows = []
        for i in range(max(0, int(n))):
            symbol, name = _SYMBOLS[i % len(_SYMBOLS)]
            if i >= len(_SYMBOLS):
                symbol = "%s%d" % (symbol, i // len(_SYMBOLS))
            row = {"symbol": symbol, "name": name,
                   "drift": rng.uniform(-0.002, 0.003), "vol": rng.uniform(0.004, 0.03),
                   "volume": rng.randrange(20, 9000) * 1000,
                   "prices": [round(rng.uniform(4.0, 900.0), 2)]}
            self._rows.append(row)
            for _ in range(self.history - 1):
                self._move(row)

    def _move(self, row):
        rng = self._rng
        last = row["prices"][-1]
        nxt = max(0.01, last * (1.0 + row["drift"] + rng.gauss(0.0, row["vol"])))
        row["prices"].append(round(nxt, 2))
        if len(row["prices"]) > self.history:
            del row["prices"][:len(row["prices"]) - self.history]
        row["volume"] += rng.randrange(0, 40) * 100

    @property
    def rows(self):
        out = []
        for row in self._rows:
            prices = row["prices"]
            first, last = prices[0], prices[-1]
            out.append(Quote(row["symbol"], row["name"], last, round(last - first, 2),
                             round((last - first) / first * 100.0, 2), row["volume"],
                             list(prices)))
        return out

    def step(self):
        """Move every price once. Returns ``rows``."""
        for row in self._rows:
            self._move(row)
        return self.rows
