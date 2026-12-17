"""
Deterministic cost budgets: exact counts that do not depend on the machine.

Each budget is what the code costs today (pinned when the render-performance
work started). A
phase that lowers a count lowers its budget in the same change; a budget is
never raised without a reason given in that change. The comment on every
budget names the phase expected to lower it.

Counted through the run-loop path (``_pump`` + ``_dispatch_pending``, which
is what ``App.run()`` does per pass) over a transport that never blocks and
counts writes and bytes. Apps are built static (frozen clock), English, the
syard theme, truecolor, caret blink held, so nothing depends on time,
the environment or the terminal.

Scenes: the fixture app (``tests/fixture_app.py``) and three demo pages:
``inputs`` (forms in layout containers), ``datagrid`` (a table) and
``pictures`` (Image widgets drawn with cells).
"""
import os
import random
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402
from console_ui import widgets_layout as WL  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Label, ListBox  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402

SIZE = (100, 30)

# --------------------------------------------------------------------------- #
# The budgets. (scene, measure) -> exact count.
BUDGETS = {
    # Phase B1 (send nothing when nothing changed) made it 0 (was 1 write
    # of 3 bytes, "\x1b[H").
    ("fixture", "writes_per_idle_pass"): 0,
    ("inputs", "writes_per_idle_pass"): 0,
    ("datagrid", "writes_per_idle_pass"): 0,
    ("pictures", "writes_per_idle_pass"): 0,
    ("fixture", "bytes_per_idle_pass"): 0,
    ("inputs", "bytes_per_idle_pass"): 0,
    ("datagrid", "bytes_per_idle_pass"): 0,
    ("pictures", "bytes_per_idle_pass"): 0,
    # "screen" is a bare 200x60 Screen, cell (100, 30); the fixture changes
    # the last letter of a Label. 2.14: 52 and 50; B1 took the 3 bytes of
    # the home. B2 and B3 leave it: the SGR state is not known when a frame
    # starts, so its only run pays an absolute move (up to 10 bytes), a
    # full truecolor SGR (about 34) and the closing reset (4). The plan's
    # "under 20" needs the state carried from frame to frame.
    ("screen", "bytes_one_cell_change"): 49,
    ("fixture", "bytes_one_cell_change"): 47,
    # The fixture ListBox highlight moves one row. 2.14: 169; B1: 166;
    # B2 (carried SGR): 162 Down (the second row opens with a delta, which
    # is shorter than a full SGR there) and 166 Up (where it is not);
    # B4 (erase): the 30 blanks that end each row are one "\x1b[30X".
    ("fixture", "bytes_list_highlight_down"): 112,
    ("fixture", "bytes_list_highlight_up"): 116,
    # Phases B2, B3: one Down in the data grid. 2.14: 554; B1: 551. The D2
    # row cache writes back the same cells, so the bytes stay.
    ("datagrid", "bytes_table_down"): 516,
    # Phase C1 (focus ring once per frame) made it 1 per frame (was 2, 34,
    # 16 and 25). Counted in an unchanged pass. A pass with a key has one
    # more for the key itself: nothing is kept outside a compose.
    ("fixture", "focus_ring_builds_per_frame"): 1,
    ("inputs", "focus_ring_builds_per_frame"): 0,
    ("datagrid", "focus_ring_builds_per_frame"): 0,
    ("pictures", "focus_ring_builds_per_frame"): 1,
    # Phase C2 (layout only when something changed) made it 0 on an
    # unchanged frame (was 7, 15 and 21). Flex.layout and Grid.layout
    # calls, nested ones included.
    ("fixture", "layout_calls_unchanged_frame"): 0,
    ("inputs", "layout_calls_unchanged_frame"): 0,
    ("datagrid", "layout_calls_unchanged_frame"): 0,
    ("pictures", "layout_calls_unchanged_frame"): 0,
    # Phase D1 (Screen.cells, Image draws rows) made "image" 0: one
    # Image.draw of a 20x8 boxed picture was 112 (18x6 = 108 cells plus the
    # 4 frame corners); the cells are now one Screen.cells call a row and a
    # box draws its top and bottom lines as one row each. The pictures page
    # (images inside layout containers, drawn every frame) was 1853; the
    # rest is single glyphs (hot-key underlines, layout borders, toggles).
    # The fixture frame was never a per-cell put loop (its alpha shadows
    # darken rows, not cells); D1 took the scrollbar track and the frame
    # corners off put. The fourth tab of the pictures page (Logos) added one
    # single glyph to its tab strip: 25 became 26.
    ("image", "screen_put_per_draw"): 0,
    ("pictures", "screen_put_per_frame"): 26,
    ("fixture", "screen_put_per_frame"): 24,
}


# --------------------------------------------------------------------------- #
class CountingTransport(Transport):
    """Never blocks: ``read_events`` returns the queued batch. Counts
    non-empty writes and their UTF-8 bytes."""
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.queue = []
        self.reset()

    def reset(self):
        self.writes = 0
        self.nbytes = 0

    def write(self, s):
        if s:
            self.writes += 1
            self.nbytes += len(s.encode("utf-8"))

    def flush(self):
        pass

    def read_events(self, first_timeout):
        q, self.queue = self.queue, []
        return q

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


def make(scene, cols=SIZE[0], rows=SIZE[1]):
    """The scene's app on a CountingTransport, first frame painted and two
    more passes run so that every later pass starts from a settled state."""
    random.seed(12345)
    if scene == "fixture":
        import fixture_app
        app = fixture_app.build()
        app.intro, app.intro_fade = None, False
    else:
        import demo
        app = demo.build(cols, rows, static=True, page=scene)
    app.transport = CountingTransport(cols, rows)
    app.screen.color_mode = "truecolor"
    app.screen.plain = False
    app.screen.wire = None              # the current wire, whatever CONUI_WIRE says
    # ...and all four wire features, whatever TERM and CONUI_NO_* say
    app.screen.carry_sgr = app.screen.short_moves = True
    app.screen.use_erase = app.screen.sync_output = True
    app.caret_blink = 0.0
    app.fps = 0
    app.EOF_EMPTY_BATCHES = float("inf")
    app._running = True
    app._poll_resize()
    app.invalidate()
    for _ in range(3):
        step(app)
    return app


def step(app, events=()):
    """One loop pass; returns the transport with its counts of the pass."""
    t = app.transport
    t.reset()
    t.queue = list(events)
    app._pump()
    app._dispatch_pending()
    return t


def count_calls(app, events=()):
    """(focus-ring builds, Flex/Grid layout() calls, Screen.put calls) in
    one pass."""
    n = {"ring": 0, "layout": 0, "put": 0}
    ring = app._focus_ring
    put = app.screen.put

    def counted_ring():
        n["ring"] += 1
        return ring()

    def counted_put(*a, **k):
        n["put"] += 1
        return put(*a, **k)

    def layout_of(cls):
        orig = cls.layout

        def layout(self, *a, **k):
            n["layout"] += 1
            return orig(self, *a, **k)
        return layout

    app._focus_ring = counted_ring
    app.screen.put = counted_put
    try:
        with mock.patch.object(WL.Flex, "layout", layout_of(WL.Flex)), \
                mock.patch.object(WL.Grid, "layout", layout_of(WL.Grid)):
            step(app, events)
    finally:
        del app._focus_ring
        del app.screen.put
    return n


def measure(scene, what):
    """The count of ``what`` for ``scene`` today."""
    pal = THEMES["syard"]
    if scene == "screen":
        scr = Screen(200, 60)
        scr.color_mode = "truecolor"
        scr.wire = None
        scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
        scr.fill(0, 0, 200, 60, " ", "text", "winBg")
        scr.render(pal)
        scr.put(100, 30, "x", "text", "winBg")
        return len(scr.render(pal).encode("utf-8"))
    if scene == "image":
        img = Image(2, 2, 20, 8, source=_gradient(64, 48), frame="box")
        scr = Screen(40, 14)
        scr.color_mode = "truecolor"
        calls = [0]
        put = scr.put

        def counted(*a, **k):
            calls[0] += 1
            return put(*a, **k)

        scr.put = counted
        img.draw(scr, pal, None, False)
        return calls[0]
    app = make(scene)
    if what == "writes_per_idle_pass":
        return step(app).writes
    if what == "bytes_per_idle_pass":
        return step(app).nbytes
    if what == "focus_ring_builds_per_frame":
        return count_calls(app)["ring"]
    if what == "layout_calls_unchanged_frame":
        return count_calls(app)["layout"]
    if what == "screen_put_per_frame":
        return count_calls(app)["put"]
    if what == "bytes_one_cell_change":
        label = next(w for w in app.widgets if isinstance(w, Label)
                     and w.text_ == "PRIMARY / DEFAULT / DANGER")
        label.text_ = "PRIMARY / DEFAULT / DANGEr"
        return step(app).nbytes
    if what in ("bytes_list_highlight_down", "bytes_list_highlight_up"):
        lb = next(w for w in app.widgets if isinstance(w, ListBox))
        assert app._focus_widget(lb)
        step(app)
        down = step(app, ["DOWN"]).nbytes
        up = step(app, ["UP"]).nbytes
        return down if what.endswith("down") else up
    if what == "bytes_table_down":
        return step(app, ["DOWN"]).nbytes
    raise KeyError(what)


def _gradient(w, h):
    data = bytearray()
    for y in range(h):
        for x in range(w):
            data += bytes((x * 255 // (w - 1), y * 255 // (h - 1), (x + y) % 256, 255))
    return Bitmap(w, h, bytes(data))


class TestBudgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._lang = getattr(i18n, "lang", None)
        i18n.set("en")

    @classmethod
    def tearDownClass(cls):
        if cls._lang:
            i18n.set(cls._lang)

    def test_budgets(self):
        cache = {}
        failures = []
        for (scene, what), budget in sorted(BUDGETS.items()):
            key = (scene, what)
            if key not in cache:
                cache[key] = measure(scene, what)
            got = cache[key]
            if got != budget:
                failures.append("%s / %s: %d, budget %d" % (scene, what, got, budget))
        self.assertEqual(failures, [], "budgets differ (lower a budget in the change "
                                       "that improves it):\n  " + "\n  ".join(failures))


if __name__ == "__main__":
    for (scene, what) in sorted(BUDGETS):
        print("%-10s %-32s %d" % (scene, what, measure(scene, what)))
