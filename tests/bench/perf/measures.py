"""The measurements behind the benchmark table, one function per kind.

Scripted frames go through ``kit.step`` (the run-loop path, no real time).
Real-time figures (idle cost, key latency, ``post()`` latency, the slow
link) run the real ``App.run()`` loop on a thread over a ``PipeTransport``
whose blocking ``queue.get(timeout)`` read stands in for
``WaitForSingleObject`` / ``select``. Import and first-frame times come from
child interpreters."""
import os
import random
import statistics
import subprocess
import sys
import threading
import time
import timeit

from . import kit as pk
from console_ui.transport import PipeTransport

PY = sys.executable


# --------------------------------------------------------------------------- #
# scripted frames
def frame_series(scene, cols, rows, events=(), dt=0.0, n=40, warm=5, prepare=None):
    """``n`` loop passes with ``events`` (and the clock advanced by ``dt``)
    after a first paint and ``warm`` passes of the same kind. Returns the
    list of ``kit.step`` dicts and the app."""
    app = pk.build(scene, cols, rows)
    app.invalidate()
    pk.step(app)
    for _ in range(3):
        pk.step(app)
    if prepare is not None:
        prepare(app)
    for _ in range(warm):
        pk.step(app, events, dt)
    return [pk.step(app, events, dt) for _ in range(n)], app


#: Warm-up passes of ``steady_series``. At 1/30 s a pass that is 6.7 s of
#: animation: more than four loops of the glass page's 23-frame, 1.54 s GIF,
#: whose frames are scaled once each during the first loop.
STEADY_WARM = 200


def steady_series(scene, cols, rows, dt=1 / 30, n=40, warm=STEADY_WARM):
    """Animation frames in the steady state: a first paint, ``warm``
    animation passes (the clock advanced by ``dt`` each), then passes until
    ``n`` of them wrote bytes. Returns ``(passes that wrote, passes run for
    them, app)``.

    What this leaves out, and ``frame_series`` counts: the passes in which
    a page fills its caches (a picture scaled for every frame of its
    animation, the renderer's colour strings), and passes that change
    nothing (a picture whose next frame is not due yet), which cost a
    fraction of a frame and would pull a median down. Gives up after
    ``20 * n`` passes; a page that never writes returns an empty list."""
    app = pk.build(scene, cols, rows)
    app.invalidate()
    pk.step(app)
    for _ in range(3):
        pk.step(app)
    for _ in range(warm):
        pk.step(app, (), dt)
    wrote, ran = [], 0
    while len(wrote) < n and ran < 20 * n:
        x = pk.step(app, (), dt)
        ran += 1
        if x["bytes"]:
            wrote.append(x)
    return wrote, ran, app


def logs_prepare(app):
    """Logs page: the list has focus but follows the tail, where Down does
    nothing. Go to the top, then far enough down that every further Down
    scrolls the list by one row."""
    lst = app.current_page().list
    if app.focused() is not lst:
        raise RuntimeError("logs: the log list does not have focus")
    pk.step(app, ["HOME"])
    for _ in range(lst.visible() + 2):
        pk.step(app, ["DOWN"])


def logs_scroll(cols, rows, n):
    """Down with the log list focused, every pass scrolling it one row."""
    xs, app = frame_series("logs", cols, rows, ["DOWN"], 0.0, n, prepare=logs_prepare)
    lst = app.current_page().list
    if lst.follow or lst.top < n:
        raise RuntimeError("logs: Down did not scroll the list (top %d)" % lst.top)
    return xs


def ring_builds(scene, cols, rows, key="TAB"):
    """``App._focus_ring`` calls during one pass with ``key``."""
    app = pk.build(scene, cols, rows)
    app.invalidate()
    pk.step(app)
    for _ in range(3):
        pk.step(app)
    count = [0]
    orig = app._focus_ring

    def counted():
        count[0] += 1
        return orig()

    app._focus_ring = counted
    pk.step(app, [key])
    return count[0]


# --------------------------------------------------------------------------- #
# bytes of small changes
def _screen(cols, rows):
    from console_ui.screen import Screen
    s = Screen(cols, rows)
    s.color_mode = "truecolor"
    return s


def _palette():
    from console_ui.themes import THEMES
    return THEMES["syard"]


def one_cell_bytes(cols=200, rows=60):
    """Bytes of a frame that changes one cell in the middle of the screen."""
    pal = _palette()
    s = _screen(cols, rows)
    s.fill(0, 0, cols, rows, " ", "text", "winBg")
    s.render(pal)
    s.put(cols // 2, rows // 2, "x", "text", "winBg")
    return len(s.render(pal).encode("utf-8"))


def cell_per_row_bytes(cols=200, rows=70):
    """Bytes of a frame that changes one cell on each of ``rows`` rows."""
    pal = _palette()
    s = _screen(cols, rows)
    s.fill(0, 0, cols, rows, " ", "text", "winBg")
    s.render(pal)
    for y in range(rows):
        s.put(cols // 2, y, "x", "text", "winBg")
    return len(s.render(pal).encode("utf-8"))


def list_move_bytes():
    """Fixture ListBox, Down/Up alternating (the highlight moves one row and
    nothing scrolls): median bytes per pass at each size."""
    from console_ui.widgets import ListBox
    out = {}
    for cols, rows in pk.SIZES:
        app = pk.build("fixture", cols, rows)
        app.invalidate()
        pk.step(app)
        lb = next(w for w in app.widgets if isinstance(w, ListBox))
        if not app._focus_widget(lb):
            raise RuntimeError("fixture: ListBox not in the focus ring")
        pk.step(app)
        xs = [pk.step(app, [k])["bytes"] for k in ("DOWN", "UP") * 10]
        out["%dx%d" % (cols, rows)] = statistics.median(xs)
    return out


def type_bytes(cols, rows):
    """Bytes of one typed character in a TextInput that is on screen (the
    ``form`` scene fits 80x24). The caret blink is held so that a flip
    cannot land in a measured pass."""
    from console_ui.widgets import TextInput
    app = pk.build("form", cols, rows)
    app.caret_blink = 0.0
    app.invalidate()
    pk.step(app)
    ti = next(w for w in app.widgets if isinstance(w, TextInput))
    if not (ti.x + ti.w <= cols and ti.y < rows):
        raise RuntimeError("form: TextInput is not on screen at %dx%d" % (cols, rows))
    if not app._focus_widget(ti):
        raise RuntimeError("form: TextInput not in the focus ring")
    pk.step(app)
    pk.step(app, ["END"])
    xs = [pk.step(app, [c])["bytes"] for c in "abcdefghij"]
    return statistics.median(xs)


# --------------------------------------------------------------------------- #
# micro
def settle_dirty_ms(repeat=7):
    """``App._settle_dirty`` on a 200x60 frame with one changed cell per
    row: median over ``repeat`` timeit repeats, ms per call."""
    from console_ui.app import App
    pal = _palette()
    full = _screen(200, 60)
    rng = random.Random(1)
    roles = [r for r in pal if isinstance(pal[r], str) and pal[r].startswith("#")][:12]
    for i in range(len(full.ch)):
        full.ch[i] = rng.choice("ab ·─")
        full.fg[i] = rng.choice(roles)
        full.bg[i] = roles[(i // 200) % 3]
    full.render(pal)
    ch0, fg0, bg0, at0 = list(full.ch), list(full.fg), list(full.bg), list(full.at)
    d0 = bytearray(len(ch0))
    fg1 = list(fg0)
    for x in range(0, len(fg1), 200):
        fg1[x + 5] = "zz"
    timer = timeit.Timer(lambda: App._settle_dirty(full, ch0, fg1, bg0, at0, d0))
    number, _ = timer.autorange()
    runs = timer.repeat(repeat, number)
    return statistics.median(r / number * 1e3 for r in runs)


# --------------------------------------------------------------------------- #
# the real loop on a thread
class LoopT(PipeTransport):
    """PipeTransport that time-stamps every non-empty write and measures how
    long the loop thread spends outside ``read_events`` (its busy time)."""
    wants_sigwinch = False

    def __init__(self, cols, rows):
        super().__init__(cols, rows)
        self.writes = []                # (perf_counter, bytes)
        self.got = threading.Event()
        self.busy = 0.0
        self.reads = 0
        self._left = None

    def write(self, s):
        if s:
            self.writes.append((time.perf_counter(), len(s.encode("utf-8"))))
            self.got.set()

    def read_events(self, first_timeout):
        now = time.perf_counter()
        if self._left is not None:
            self.busy += now - self._left
        self.reads += 1
        try:
            return PipeTransport.read_events(self, first_timeout)
        finally:
            self._left = time.perf_counter()


class TtyWakeT(LoopT):
    """``wake()`` as ``TtyTransport.wake`` does it on this platform.

    Windows: the real mechanism. ``enter`` arms the ``keyboard_win`` wake
    event (as ``TtyTransport.enter`` does) and ``read_events`` blocks in
    ``keyboard_win.wait_input``, the wait ``console_read_key`` makes, on
    that event together with a stand-in console handle (an event that is
    never signalled: no console exists headless). ``wake()`` is
    ``keyboard_win.wake``. POSIX: the queue wake, standing in for the
    self-pipe ``select`` wakes on."""

    WIN = sys.platform == "win32"

    def __init__(self, cols, rows):
        super().__init__(cols, rows)
        self._console = None

    def enter(self, **kw):
        PipeTransport.enter(self, **kw)
        if self.WIN:
            from console_ui import keyboard_win
            keyboard_win.arm_wake()
            self._console = keyboard_win.new_event()

    def exit(self):
        PipeTransport.exit(self)
        if self.WIN:
            from console_ui import keyboard_win
            keyboard_win.disarm_wake()
            keyboard_win.close_event(self._console)
            self._console = None

    def wake(self):
        if self.WIN:
            from console_ui import keyboard_win
            keyboard_win.wake()
            return
        PipeTransport.wake(self)

    def read_events(self, first_timeout):
        if self._console is None:
            return LoopT.read_events(self, first_timeout)
        from console_ui import keyboard_win
        now = time.perf_counter()
        if self._left is not None:
            self.busy += now - self._left
        self.reads += 1
        try:
            if self.events.empty():
                ms = None if first_timeout is None else max(0, int(first_timeout * 1000))
                keyboard_win.wait_input(self._console, ms)
            return PipeTransport.read_events(self, 0)
        finally:
            self._left = time.perf_counter()


class SlowLinkT(LoopT):
    """A link that accepts ``rate`` bytes per second behind a send buffer
    of ``cap`` bytes: a write returns at once while the buffer has room and
    blocks until it has otherwise, as a socket would. Every frame's
    delivery time (its last byte across the link) is computed.
    ``last_write_s`` is the time the write blocked, as a real slow link's
    ``os.write`` reports it to the pacing (``App.pace``)."""

    last_write_s = 0.0

    def __init__(self, cols, rows, rate=125000.0, cap=65536):
        super().__init__(cols, rows)
        self.rate, self.cap = float(rate), cap
        self.busy_until = 0.0
        self.frames = []                # (write start, delivered, bytes)

    def write(self, s):
        if not s:
            return
        n = len(s.encode("utf-8"))
        now = time.perf_counter()
        backlog = max(0.0, self.busy_until - now) * self.rate
        over = backlog + n - self.cap
        if over > 0:
            time.sleep(over / self.rate)
        self.last_write_s = time.perf_counter() - now
        self.busy_until = max(self.busy_until, now) + n / self.rate
        self.frames.append((now, self.busy_until, n))
        self.writes.append((now, n))
        self.got.set()


def live_app(scene, cols, rows, transport):
    """A running-mode app (real clock) for the loop measurements."""
    if scene == "fixture":
        import fixture_app
        app = fixture_app.build()
        app.intro, app.intro_fade = None, False
    else:
        import demo
        app = demo.build(cols, rows, static=False, page=scene)
        app.page_transition = None
        app.idle_seconds = None
    app.transport = transport
    app.screen.color_mode = "truecolor"
    return app


class Running:
    """``with Running(app) as r:`` runs ``app.run()`` on a daemon thread and
    records when each key was dispatched (``r.dispatched``)."""

    def __init__(self, app):
        self.app = app
        self.error = None
        self.dispatched = []            # (perf_counter, event)
        orig = app._dispatch

        def dispatch(ev):
            self.dispatched.append((time.perf_counter(), ev))
            return orig(ev)

        app._dispatch = dispatch
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            self.app.run()
        except BaseException as e:      # noqa: BLE001 - reported by __exit__
            self.error = e

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.app.quit()
        PipeTransport.wake(self.app.transport)
        self.thread.join(10)
        if self.error is not None and exc[0] is None:
            raise RuntimeError("app.run() raised: %r" % (self.error,))


def _window(t, secs):
    """Writes, busy share and process CPU of the next ``secs`` seconds."""
    n0, b0 = len(t.writes), t.busy
    c0, w0 = time.process_time(), time.perf_counter()
    time.sleep(secs)
    cpu, wall = time.process_time() - c0, time.perf_counter() - w0
    ws = t.writes[n0:]
    sizes = [b for _w, b in ws]
    return dict(writes_per_s=len(ws) / wall,
                bytes_per_write=statistics.median(sizes) if sizes else 0,
                bytes_per_s=sum(sizes) / wall,
                busy_pct=100.0 * (t.busy - b0) / wall,
                cpu_pct=100.0 * cpu / wall)


def _key_latencies(r, t, n, key="TAB"):
    """Feed ``key`` ``n`` times at varying points of the tick; the time from
    the feed to the first write that started after the key was dispatched."""
    lats = []
    for i in range(n):
        time.sleep(0.137 + (i % 7) * 0.031)
        d0 = len(r.dispatched)
        t.got.clear()
        t0 = time.perf_counter()
        t.feed(key)
        deadline = t0 + 2.0
        while time.perf_counter() < deadline:
            td = next((w for w, ev in r.dispatched[d0:] if ev == key), None)
            if td is not None:
                later = [w for w, _b in t.writes if w >= td]
                if later:
                    lats.append((later[0] - t0) * 1e3)
                    break
            t.got.wait(0.02)
            t.got.clear()
    return lats


def idle_fixture(secs, idle_repaint=None):
    """The fixture app idling; ``idle_repaint`` sets ``App.idle_repaint``
    (None: the default)."""
    t = LoopT(100, 30)
    app = live_app("fixture", 100, 30, t)
    if idle_repaint is not None:
        app.idle_repaint = idle_repaint
    with Running(app):
        time.sleep(1.0)
        return _window(t, secs)


def home_idle_and_keys(secs, nkeys):
    t = LoopT(100, 30)
    app = live_app("home", 100, 30, t)
    with Running(app) as r:
        time.sleep(1.0)
        idle = _window(t, secs)
        lats = _key_latencies(r, t, nkeys)
    idle["key_ms"] = lats
    return idle


def post_latency(n):
    """``post()`` from another thread to the first frame painted after the
    posted function ran, fixture app idle, wake-up as ``TtyTransport`` does
    it on this platform. The posted function changes one letter of a label:
    a frame with nothing changed is not written (phase B1), so there would
    be no write to time."""
    from console_ui.widgets import Label
    t = TtyWakeT(100, 30)
    app = live_app("fixture", 100, 30, t)
    label = next(w for w in app.widgets if isinstance(w, Label)
                 and w.text_ == "PRIMARY / DEFAULT / DANGER")
    lats = []
    with Running(app):
        time.sleep(0.5)
        for i in range(n):
            time.sleep(0.25 + (i * 0.0371) % 0.2)     # land all over the tick
            ran = []
            t.got.clear()
            t0 = time.perf_counter()

            def work(i=i, ran=ran):
                label.text_ = "PRIMARY / DEFAULT / DANGE" + "rR"[i % 2]
                ran.append(time.perf_counter())

            app.post(work)
            deadline = t0 + 2.0
            while time.perf_counter() < deadline:
                if ran:
                    later = [w for w, _b in t.writes if w >= ran[0]]
                    if later:
                        lats.append((later[0] - t0) * 1e3)
                        break
                t.got.wait(0.02)
                t.got.clear()
    return lats


def slow_link(nkeys, cols=200, rows=60, rate=125000.0):
    """Scene page animating at ``cols`` x ``rows`` over a ``rate`` B/s link
    (``SlowLinkT``): time from a key press until the frame that shows it has
    crossed the link. Computed from the transport model, not a real link."""
    t = SlowLinkT(cols, rows, rate=rate)
    app = live_app("scene", cols, rows, t)
    lats = []
    with Running(app) as r:
        time.sleep(2.5)                 # the send buffer fills up
        for i in range(nkeys):
            d0 = len(r.dispatched)
            t0 = time.perf_counter()
            t.feed("TAB")
            deadline = t0 + 15.0
            while time.perf_counter() < deadline:
                td = next((w for w, ev in r.dispatched[d0:] if ev == "TAB"), None)
                if td is not None:
                    fr = [f for f in t.frames if f[0] >= td]
                    if fr:
                        lats.append((fr[0][1] - t0) * 1e3)
                        break
                time.sleep(0.02)
            time.sleep(0.3 + 0.17 * i)
        frames = [f[2] for f in t.frames]
    return dict(key_ms=lats, frame_bytes=statistics.median(frames) if frames else 0,
                frame_ms=1e3 * statistics.median(frames) / rate if frames else 0)


# --------------------------------------------------------------------------- #
# child interpreters
def _child(code):
    pre = ("import sys, time; sys.path[:0] = [%r, %r]; import hiqos; "
           "t0 = time.perf_counter()\n" % (pk.HERE, pk.REPO))
    t = time.perf_counter()
    p = subprocess.run([PY, "-c", pre + code], capture_output=True, text=True, cwd=pk.REPO)
    wall = (time.perf_counter() - t) * 1e3
    if p.returncode != 0:
        raise RuntimeError("child failed: %s" % p.stderr[-800:])
    return [float(v) for v in p.stdout.split()], wall


def import_ms(n):
    """``import console_ui`` in a fresh interpreter, ms from just before the
    import (throttling opt-out already imported, as in the first baseline)."""
    return [_child("import console_ui; print((time.perf_counter() - t0) * 1e3)")[0][0]
            for _ in range(n)]


FIRST_FRAME = r"""
import demo
from console_ui.transport import PipeTransport

class FirstFrame(PipeTransport):
    wants_sigwinch = False
    t1 = None

    def write(self, s):
        if s and self.t1 is None:
            self.t1 = time.perf_counter()
            app.quit()

t = FirstFrame(%d, %d)
app = demo.build(%d, %d)
app.transport = t
app.idle_seconds = None
app.run()
print((t.t1 - t0) * 1e3)
"""


def first_frame_ms(n, cols=100, rows=30):
    """Fresh interpreter: ``import demo``, ``demo.build()`` (live, as
    ``run_demo.py`` builds it) and ``app.run()`` up to the first byte of the
    first frame. Returns (in-process ms, process wall ms incl. interpreter
    start and exit) lists."""
    code = FIRST_FRAME % (cols, rows, cols, rows)
    ins, walls = [], []
    for _ in range(n):
        vals, wall = _child(code)
        ins.append(vals[0])
        walls.append(wall)
    return ins, walls
