"""Sessions, windows and panes as the server keeps them.

A pane is a ``console_ui.vt.Vt`` plus what the server measures about it:
feed sizes and rate (which set the read budget), the last output time
(housekeeping waits for a quiet pane), exit status, title and bell count
already announced.
"""
import os
import time
from array import array

from console_ui import vt as _vt

from conmux import __version__
from conmux import proto

__all__ = ["Session", "Window", "Pane", "budget_for", "pane_env", "default_shell",
           "BUDGET_MIN", "BUDGET_MAX", "BUDGET_TIME"]

#: variables of the daemon's own environment a pane does not inherit
_DROP = frozenset(("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION",
                   "CONMUX", "CONMUX_PANE", "TMUX", "TMUX_PANE", "STY", "WINDOW",
                   "COLUMNS", "LINES", "WINDOWID", "PWD", "OLDPWD", "SHLVL",
                   "XDG_SESSION_ID"))


def _passed(name):
    return name in proto.PASSENV or name.startswith("LC_")


def pane_env(base, client_env, sock_path, pane_id, cwd):
    """The environment of a new pane: the daemon's environment without the
    terminal's variables and without the ones a client passes (``DISPLAY``,
    ``WAYLAND_DISPLAY``, ``SSH_AUTH_SOCK``, ``SSH_CONNECTION``, ``LANG``,
    ``LC_*``), then those from ``client_env`` (``["NAME=value", ...]``), then
    ``TERM=xterm-256color``, ``COLORTERM=truecolor``, ``TERM_PROGRAM=conmux``,
    ``CONMUX=<socket>``, ``CONMUX_PANE=<id>``, ``PWD=<cwd>``."""
    env = dict((k, v) for k, v in base.items() if k not in _DROP and not _passed(k))
    for item in client_env or ():
        k, sep, v = item.partition("=")
        if sep and _passed(k) and "\0" not in v:
            env[k] = v
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    env["TERM_PROGRAM"] = "conmux"
    env["TERM_PROGRAM_VERSION"] = __version__
    env["CONMUX"] = sock_path
    env["CONMUX_PANE"] = str(pane_id)
    env["PWD"] = cwd
    return env


def default_shell(environ=None):
    """``$SHELL`` when it is an executable, else the user's login shell,
    else /bin/sh."""
    environ = os.environ if environ is None else environ
    sh = environ.get("SHELL")
    if sh and os.path.isabs(sh) and os.access(sh, os.X_OK):
        return sh
    try:
        import pwd
        sh = pwd.getpwuid(os.getuid()).pw_shell
        if sh and os.access(sh, os.X_OK):
            return sh
    except (ImportError, KeyError, OSError):
        pass
    return "/bin/sh"


BUDGET_MIN = 16 << 10
BUDGET_MAX = 256 << 10
#: seconds of feeding one pane's read may cost (the budget is rate x this)
BUDGET_TIME = 0.004
#: feeds smaller than this say nothing about the feed rate
_RATE_MIN_BYTES = 4096
_RING = 1024


def budget_for(rate):
    """Read budget in bytes for a measured feed rate (bytes per second):
    ``clamp(rate x 4 ms, 16 KiB, 256 KiB)``."""
    b = int(rate * BUDGET_TIME)
    if b < BUDGET_MIN:
        return BUDGET_MIN
    if b > BUDGET_MAX:
        return BUDGET_MAX
    return b


#: the line a pane shows when its emulator failed and was replaced
FAILED_TEXT = "[terminal emulator failed: screen reset]"


class Pane(object):
    """One pane: its emulator ``vt`` and what the server knows of it.

    A failed emulator. After a panic in the native core ``Vt`` raises
    RuntimeError and marks itself ``failed``; every later call raises too
    (``console_ui.vt_core``). ``feed``, ``feed_text`` and the callers in
    ``conmux.panes`` take that as the end of that emulator, not of the
    server: ``vt_failed`` puts a new ``Vt`` of the same size in its place
    with ``FAILED_TEXT`` on it, keeps the reason in ``error`` and counts
    ``vt_resets``. The program in the pane goes on and writes to the new
    screen; its history before the failure is gone (the new emulator does
    not spill to the old store). ``on_reset(pane)`` is called when set (the
    pane set drops what it held for the old one); the server sends every
    client a keyframe when ``vt_resets`` differs from ``vt_resets_sent``.
    Any other RuntimeError goes on to the caller. A call not guarded that
    failed (a frame cut) leaves the pane failed until ``vt_check``, which
    the server runs before each frame of it and before an upgrade."""

    def __init__(self, pane_id, cols, rows, argv, history=None, on_reply=None,
                 on_clipboard=None, on_spill=None):
        self.id = pane_id
        h = history or {}
        self.vt = _vt.Vt(cols, rows, on_reply=on_reply, on_clipboard=on_clipboard,
                         on_spill=on_spill, **h)
        #: what a replacement emulator is made with (no spill: line numbers start over)
        self._vt_kw = dict(h, on_reply=on_reply, on_clipboard=on_clipboard)
        self.error = None                # why the emulator failed, see vt_failed
        self.vt_resets = 0               # emulators replaced after a failure
        self.vt_resets_sent = 0          # ... of which the clients were told
        self.on_reset = None
        self.cols = cols                 # the Vt's size
        self.rows = rows
        self.want = (cols, rows)         # the size the layout asks for
        self.resize_ok = 0.0             # earliest time of the next resize
        self.resize_timer = None
        self.argv = list(argv)
        self.pid = 0
        self.window = None
        self.dead = False
        self.status = None
        self.title = ""
        self.bells = 0
        self.flags = 0                   # PF_* last sent in LAYOUT
        self.sent_size = None            # (cols, rows) last sent in LAYOUT
        self.created = time.time()
        # measurements
        self.feeds = 0
        self.bytes_in = 0
        self.feed_s = 0.0                # seconds spent in Vt.feed, in all (X7.12)
        self.frames = 0                  # frames cut for clients, and their bytes (X7.12)
        self.frame_bytes = 0
        self.rate = 0.0                  # bytes per second of Vt.feed, smoothed
        self.budget = 65536
        self.sizes = array("I", bytes(4 * _RING))
        self.last_out = 0.0              # monotonic time of the last output
        self.out_t = 0.0                 # perf_counter of the read not yet framed
        self.hk_timer = None
        self.hk_fed = 0                  # bytes printed since the last housekeeping ended
        self.sync_since = None           # monotonic time mode 2026 was seen set
        self.spill = None
        #: the command declared for this pane (a layout file, or the user:
        #: ``set-pane-command``), run again when the session is restored
        #: (X7.3); None: a shell, never guessed from what runs
        self.restart = None
        self.mon = None                  # monitors.PaneMon while a monitor is set (X7.5)
        self.tcarry = b""                # the unfinished last line of the output, for triggers
        self.sh = None                   # shellint.ShellState once the shell sent OSC 133 (X7.4)
        self.cwd_seen = ""               # the last OSC 7 value the resurrection file knows
        #: set for a popup (``conmux popup``, X7.1): ``{"keep": bool}``; ends with its command
        #: (``keep``: stays on a non-zero exit so the output can be read)
        self.popup = None

    def feed(self, data):
        """Feed one drained read; returns True when the budget changed."""
        n = len(data)
        t0 = time.perf_counter()
        try:
            self.vt.feed(data)
        except RuntimeError as exc:
            if not self.vt_failed(exc):
                raise
            return False                 # (the data that failed is not fed again)
        dt = time.perf_counter() - t0
        self.feed_s += dt
        self.sizes[self.feeds % _RING] = n if n < 0xFFFFFFFF else 0xFFFFFFFF
        self.feeds += 1
        self.bytes_in += n
        if n >= _RATE_MIN_BYTES and dt > 0:
            r = n / dt
            self.rate = r if not self.rate else 0.7 * self.rate + 0.3 * r
            b = budget_for(self.rate)
            if b != self.budget:
                self.budget = b
                return True
        return False

    def median_feed(self):
        k = min(self.feeds, _RING)
        if not k:
            return 0
        s = sorted(self.sizes[:k])
        return s[k // 2]

    def exited(self, status, remain):
        """The process ended. With ``remain`` the pane stays and says so."""
        self.status = status
        self.dead = True
        if remain:
            if status < 0:
                what = "killed by signal %d" % -status
            else:
                what = "exited with status %d" % status
            self.feed_text("\r\n\x1b[0;1m[process %s]\x1b[0m\r\n" % what)

    def feed_text(self, text):
        """Feed what the server writes itself (an exit line, a title):
        on a failed emulator into its replacement (see the class text)."""
        try:
            self.vt.feed(text)
        except RuntimeError as exc:
            if not self.vt_failed(exc):
                raise
            self.vt.feed(text)

    def vt_check(self):
        """Replace an emulator a call not guarded left failed (see the
        class text); True when it did."""
        if not getattr(self.vt, "failed", False):
            return False
        return self.vt_failed(RuntimeError("the terminal emulator failed in an earlier call"))

    def vt_failed(self, exc):
        """``exc`` came from the emulator: when it is failed, replace it
        (see the class text) and return True; else False."""
        old = self.vt
        if not getattr(old, "failed", False):
            return False
        try:
            on_compress = old.on_compress   # (readable on a failed pane)
        except (AttributeError, RuntimeError):
            on_compress = None
        vt = _vt.Vt(self.cols, self.rows, **self._vt_kw)
        if on_compress is not None:
            vt.on_compress = on_compress
        vt.feed("\x1b[0;1m" + FAILED_TEXT + "\x1b[0m\r\n")
        self.vt = vt
        self.error = str(exc)
        self.vt_resets += 1
        if self.on_reset is not None:
            self.on_reset(self)
        return True

    def info(self):
        v = self.vt
        return {"id": self.id, "pid": self.pid, "size": [self.cols, self.rows],
                "dead": self.dead, "status": self.status, "title": v.title,
                "command": self.argv, "feeds": self.feeds, "bytes": self.bytes_in,
                "median_feed": self.median_feed(), "budget": self.budget,
                "feed_s": round(self.feed_s, 6), "frames": self.frames,
                "frame_bytes": self.frame_bytes, "age": round(time.time() - self.created, 3),
                "history": v.history_stats(),
                "spill": self.spill.stats() if self.spill is not None else None}


class Window(object):
    """A window: a layout tree whose leaves are pane ids."""

    def __init__(self, wid, session, index, name):
        self.id = wid
        self.session = session
        self.index = index
        self.name = name
        self.tree = None
        self.panes = {}                  # pane id -> Pane
        self.active = 0                  # pane id
        self.last = 0                    # previously active pane id
        self.zoomed = 0                  # pane id or 0
        self.preset = None               # the layout preset last applied (X7.2)
        self.sync = frozenset()          # pane ids of the synchronized-input group (X7.6)
        #: floating panes (X7.1, ``conmux.floats``): ids bottom to top, the outer
        #: rectangle ``[x, y, cols, rows]`` of each as the user left it (the
        #: effective one is clamped to the window), and whether the layer is hidden.
        #: A floating pane is in ``panes`` but not in the layout tree.
        self.floats = []
        self.frect = {}
        self.fhidden = False
        self.tiled_active = 0            # the tiled pane that was active last

    def select(self, pane_id):
        if pane_id != self.active:
            self.last = self.active
            self.active = pane_id
        if pane_id in self.frect:               # a floating pane comes to the top
            if self.floats[-1] != pane_id:
                self.floats.remove(pane_id)
                self.floats.append(pane_id)
            self.fhidden = False
        else:
            self.tiled_active = pane_id

    def visible(self):
        """Pane ids drawn while this window is shown: the tiled ones (the
        zoomed one alone while zoomed) and, unless the layer is hidden, the
        floating ones."""
        from conmux import layout
        if self.zoomed:
            out = [self.zoomed]
        else:
            out = layout.leaves(self.tree) if self.tree is not None else []
        if self.floats and not self.fhidden:
            out = out + self.floats
        return out

    def order(self):
        """Every pane id of the window: the tiled ones in layout order, then
        the floating ones from the bottom."""
        from conmux import layout
        out = layout.leaves(self.tree) if self.tree is not None else []
        return out + self.floats if self.floats else out


class Session(object):
    def __init__(self, sid, name, size):
        self.id = sid
        self.name = name
        self.created = time.time()
        self.windows = []                # ordered by index
        self.active = None               # Window
        self.last_window = None
        self.clients = set()
        self.size = size                 # (cols, rows) of the pane area
        self.active_client = None
        self.used = 0                    # order of last use (most recent wins)
        self.options = {"remain-on-exit": False}

    def window_by_index(self, index):
        for w in self.windows:
            if w.index == index:
                return w
        return None

    def free_index(self):
        used = set(w.index for w in self.windows)
        i = 0
        while i in used:
            i += 1
        return i

    def select(self, w):
        if w is not self.active:
            self.last_window = self.active
            self.active = w

    def panes(self):
        for w in self.windows:
            for p in w.panes.values():
                yield p
