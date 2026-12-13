"""Shared measurement kit: a counting transport, scene builders and a
loop-step driver that goes through the same path ``App.run()`` uses
(``_pump`` -> ``_ingest`` -> ``_dispatch_pending`` -> ``_present_if_needed``
-> ``repaint`` -> ``_compose`` + ``Screen.render`` + ``_emit``), with compose
and render timed from outside by wrapping the instance attributes. No library
file is touched.

Importing this module does not change the process: the throttling opt-out
(``hiqos``) is imported by the benchmark entry point, not here."""
import os
import random
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
TESTS = os.path.join(REPO, "tests")
if REPO not in sys.path:
    sys.path.insert(0, REPO)
if TESTS not in sys.path:
    sys.path.append(TESTS)          # fixture_app

from console_ui.transport import Transport  # noqa: E402


def calib():
    """Calibration figure: best of 3 runs of a fixed pure-Python loop, in ms
    (the loop of ``calib.py``). Lower is a faster / quieter machine."""
    from .calib import loop_seconds
    return min(loop_seconds() for _ in range(3)) * 1000.0


class CountT(Transport):
    """Transport that never blocks: ``read_events`` returns the queued
    batch. Counts ``write()`` and ``flush()`` calls and UTF-8 bytes."""
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.queue = []
        self.reset()

    def reset(self):
        self.writes = 0
        self.flushes = 0
        self.nbytes = 0
        self.chunks = []
        self.t_emit = 0.0

    def write(self, s):
        t = time.perf_counter()
        self.writes += 1
        self.nbytes += len(s.encode("utf-8"))
        self.chunks.append(s)
        self.t_emit += time.perf_counter() - t

    def flush(self):
        self.flushes += 1

    def read_events(self, first_timeout):
        q, self.queue = self.queue, []
        return q

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


class Clock:
    """A made-up clock the scripted steps advance by hand."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


DEMO_PAGES = ("home", "datagrid", "charts", "logs", "scene", "glass", "inception",
              "text", "pictures", "inputs")
SCENES = ("fixture", "form") + DEMO_PAGES
SIZES = ((80, 24), (100, 30), (200, 60))


def form_app():
    """A small form that fits 80x24: a text field and a list box, both on
    screen at every size (the fixture's text fields start at row 24)."""
    from console_ui import App
    from console_ui.widgets import Label, ListBox, Panel, TextInput
    app = App(theme="syard", title="perf form")
    app.add(Panel(2, 2, 44, 12, "Form", "accent"))
    app.add(Label(4, 3, "HOSTNAME"))
    app.add(TextInput(4, 4, w=26, value="splunk-idx-01"))
    app.add(Label(4, 6, "NODES"))
    app.add(ListBox(4, 7, ["cm-01", "lm-01", "idx-01", "idx-02", "idx-03", "sh-01"],
                    sel=1, w=30, h=5))
    return app


def new_app(scene, cols, rows, live=True):
    """The bare app for ``scene`` (not wired to a transport)."""
    random.seed(12345)
    clock = None
    if scene == "fixture":
        import fixture_app
        app = fixture_app.build()
        app.intro = None
        app.intro_fade = False
    elif scene == "form":
        app = form_app()
    else:
        import demo
        app = demo.build(cols, rows, static=True, page=scene)
        clock = Clock()
        if live:
            app.static = False
            app.recording = True
            app.idle_seconds = None
            app.clock = clock
            app.pm.refresh()
    return app, clock


def build(scene, cols, rows, live=True):
    """App for ``scene`` at cols x rows on a ``CountT``, wrapped for timing.
    Demo pages are built static, then set going on a made-up clock exactly
    as ``demo.tour.record_cast`` does (recording=True, no screensaver)."""
    app, clock = new_app(scene, cols, rows, live)
    app.transport = CountT(cols, rows)
    app.screen.color_mode = "truecolor"     # the same bytes whatever the environment says
    app.fps = 0                     # no 1/fps sleep between scripted input frames
    app.EOF_EMPTY_BATCHES = float("inf")
    app._running = True
    app._poll_resize()               # adopt cols x rows
    instrument(app)
    app._clock = clock
    return app


class Stats:
    def __init__(self):
        self.reset()

    def reset(self):
        self.compose = 0.0
        self.render = 0.0


def instrument(app):
    st = Stats()
    app._st = st
    orig_compose = app._compose
    scr = app.screen
    orig_render = scr.render

    def compose(s, trace=None):
        t = time.perf_counter()
        r = orig_compose(s, trace)
        st.compose += time.perf_counter() - t
        return r

    def render(palette, full=False, mask=None):
        t = time.perf_counter()
        r = orig_render(palette, full, mask)
        st.render += time.perf_counter() - t
        return r

    app._compose = compose
    scr.render = render


def step(app, events=(), dt=0.0):
    """One loop pass through the run-loop path. Returns a dict of the pass
    (times in ms)."""
    if dt and app._clock is not None:
        app._clock.t += dt
    t = app.transport
    t.reset()
    app._st.reset()
    t.queue = list(events)
    t0 = time.perf_counter()
    app._pump()
    app._dispatch_pending()
    total = time.perf_counter() - t0
    st = app._st
    return dict(total=total * 1e3, compose=st.compose * 1e3, render=st.render * 1e3,
                emit=t.t_emit * 1e3, bytes=t.nbytes, writes=t.writes, flushes=t.flushes,
                ansi="".join(t.chunks))


def full_paint(app):
    """Warm full repaint (as after a resize): ``_prev = None``, all dirty."""
    app.screen._prev = None
    app.screen.mark_all_dirty()
    app.invalidate()
    return step(app)


def focus_on(app, cls, tries=60):
    """Tab until a widget of ``cls`` has focus. True when it does."""
    for _ in range(tries):
        if isinstance(app.focused(), cls):
            return True
        step(app, ["TAB"])
    return False


def med(xs):
    return statistics.median(xs) if xs else float("nan")


def p95(xs):
    if not xs:
        return float("nan")
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def env_line(calib_ms=None):
    import platform
    from . import hiqos
    if calib_ms is None:
        calib_ms = calib()
    return "Python %s on %s; throttling opt-out=%s; calibration %.2f ms" % (
        platform.python_version(), platform.platform(), hiqos.OK, calib_ms)
