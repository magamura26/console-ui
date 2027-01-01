"""
``Screen.wire = "2.14"`` (``CONUI_WIRE=2.14``) keeps the lean output of
console_ui 2.14 byte for byte.

``tests/snapshots/wire_2_14.json`` holds the bytes the 2.14 emitter (commit
a6e106a, before the render-performance plan changed ``Screen.render``) sent
for the frame sequences built here. The test replays the same sequences
with ``wire = "2.14"`` and compares every frame with the stored bytes.

Three parts:

``screen``    seeded random frame sequences on a bare ``Screen``: text,
              fills, wide glyphs, combining marks, boxes, shadows, the
              hardware cursor, resizes, full repaints and mask passes, in
              truecolor, 256 and 16 colours, with ``use_rep`` on and off,
              plain mode and the verbose (``lean = False``) stream.
``graphics``  pictures through ``Screen.graphic`` and ``drop_graphics``.
``app``       the fixture app through the run-loop path: first frame, idle
              passes, keys.

The generator below is frozen: it must not share code with other tests, or
a change there would change the sequences. It draws wide glyphs only with
``text`` and ``fill`` and boxes only where no wide glyph is, which keeps it
away from the three buffer faults in ``test_conui_wire_fuzz.TestKnownWireBugs``
(their fixes would change a buffer, not the emitter).

Recording again (``python tests/test_conui_wire_legacy.py --record``) is
right only when the screen content of a scene changed on purpose (a widget
of the fixture app draws differently); say so in that change. A changed
emitter never is a reason.
"""
import json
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
from console_ui.screen import (  # noqa: E402
    BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, Screen,
)
from console_ui.themes import THEMES  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import ListBox, TextInput  # noqa: E402

GOLDEN = os.path.join(HERE, "snapshots", "wire_2_14.json")
PAL = THEMES["syard"]
WIRE = "2.14"

MODES = ["truecolor", "256", "16"]
N_SCREEN = 18
SEED0 = 21400

ROLES = ["text", "textDim", "accent", "winBg", "desktopFg", "label", "border", "title",
         "selFg", "#102030", "~text", "~accent"]
BG_ROLES = ["winBg", "winBg2", "desktopBg", "selBg", "~winBg", "#203040"]
ATTRS = [0, 0, 0, 0, 0, BOLD, UNDERLINE, REVERSE, STRIKE, DIM, ITALIC, BLINK,
         BOLD | UNDERLINE, DIM | STRIKE]
NARROW = "     abcXYZ019.,:·─│█▀éü"
WIDE = "漢字中\U0001f600Ａ"
MARKED = ["é", "ä"]


def screen_config(k):
    """Settings of screen sequence ``k``."""
    return dict(mode=MODES[k % 3], use_rep=(k // 3) % 2 == 1,
                wide=(k // 6) != 1,             # wide glyphs, or boxes
                plain=k in (4, 13), lean=k != 16, hardware_cursor=k != 8)


def _text(rng, n, wide):
    out = []
    for _ in range(n):
        r = rng.random()
        if wide and r < 0.14:
            out.append(rng.choice(WIDE))
        elif r < 0.20 and out:
            out.append(rng.choice(MARKED))
        else:
            out.append(rng.choice(NARROW))
    return "".join(out)


def _op(rng, scr, wide):
    cols, rows = scr.cols, scr.rows
    x, y = rng.randint(-2, cols), rng.randint(-1, rows)
    fg, bg, at = rng.choice(ROLES), rng.choice(BG_ROLES), rng.choice(ATTRS)
    kind = rng.random()
    if kind < 0.35:
        scr.text(x, y, _text(rng, rng.randint(1, 14), wide), fg, bg, at)
    elif kind < 0.55:
        ch = rng.choice(WIDE) if wide and rng.random() < 0.25 else rng.choice(NARROW)
        scr.fill(x, y, rng.randint(1, cols), rng.randint(1, 3), ch, fg, bg, at)
    elif kind < 0.68:
        scr.put(x, y, rng.choice(NARROW), fg, bg, at)
    elif kind < 0.78:
        scr.hline(x, y, rng.randint(1, cols), rng.choice("─=-"), fg, bg)
    elif kind < 0.88:
        scr.shadow(x, y, rng.randint(2, 10), rng.randint(1, 5))
    elif wide:
        scr.text(x, y, rng.choice(WIDE) * rng.randint(1, 6), fg, bg, at)
    else:
        scr.box(x, y, rng.randint(2, 12), rng.randint(2, 6), rng.choice(ROLES),
                rng.choice(BG_ROLES), join=rng.random() < 0.3)


def _framed(scr, draw):
    """Draw in frame mode and settle the dirty mask by comparing with the
    cells before (what ``App._compose`` does, written out here)."""
    before = (list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at))
    scr.begin_frame()
    try:
        draw()
    finally:
        scr.end_frame()
    now = (scr.ch, scr.fg, scr.bg, scr.at)
    dirty = scr._dirty
    for i in range(len(scr.ch)):
        if any(a[i] != b[i] for a, b in zip(before, now)):
            dirty[i] = 1


def _masks(rng, scr):
    n = len(scr.ch)
    k = rng.randint(1, 4)
    masks = [bytearray(n) for _ in range(k)]
    for i in range(n):
        masks[rng.randrange(k)][i] = 1
    return masks


def screen_sequence(k, wire=WIRE, **switches):
    """The frames (strings) of screen sequence ``k``. ``wire`` and
    ``switches`` (Screen attributes) are for other tests that replay the
    same scenes on the current wire; the recording uses neither."""
    cfg = screen_config(k)
    rng = random.Random(SEED0 + k)
    cols, rows = rng.randint(4, 26), rng.randint(2, 7)
    scr = Screen(cols, rows)
    scr.wire = wire
    scr.color_mode = cfg["mode"]
    scr.use_rep = cfg["use_rep"]
    scr.plain = cfg["plain"]
    scr.lean = cfg["lean"]
    scr.hardware_cursor = cfg["hardware_cursor"]
    for name, value in switches.items():
        setattr(scr, name, value)
    scr.shadow_style = rng.choice(("alpha", "solid"))
    wide = cfg["wide"]
    base_bg = rng.choice(BG_ROLES)
    dotted = rng.random() < 0.5
    out = []
    for f in range(rng.randint(3, 6)):
        if f and rng.random() < 0.12:
            cols, rows = rng.randint(4, 26), rng.randint(2, 7)
            scr.resize(cols, rows)
            if scr.cursor is not None:
                scr.cursor = (min(scr.cursor[0], cols - 1), min(scr.cursor[1], rows - 1))
        r = rng.random()
        if r < 0.15:
            scr.cursor = None
        elif r < 0.45:
            scr.cursor = (rng.randrange(scr.cols), rng.randrange(scr.rows))
        n_ops = rng.choice((0, 0, 1, 2, 4, 8))

        def draw():
            if f == 0 or scr._prev is None:
                scr.fill(0, 0, scr.cols, scr.rows, "·" if dotted else " ", "desktopFg", base_bg)
            for _ in range(n_ops):
                _op(rng, scr, wide)

        if rng.random() < 0.5:
            _framed(scr, draw)
        else:
            draw()
        kind = rng.random()
        if kind < 0.10:
            out.append(scr.render(PAL, full=True))
        elif kind < 0.22 and scr._prev is not None:
            for m in _masks(rng, scr):
                out.append(scr.render(PAL, mask=m))
            scr._dirty = bytearray(len(scr.ch))
            scr._prev = True
        else:
            out.append(scr.render(PAL))
    return out


def graphics_sequence():
    """Pictures: shown, unchanged, moved, repainted under, taken down."""
    scr = Screen(20, 6)
    scr.wire = WIRE
    scr.color_mode = "truecolor"
    scr.plain = False
    out = []

    def frame(a_at=None, b=True, touch=None, cursor=None):
        scr.fill(0, 0, 20, 6, " ", "text", "winBg")
        scr.text(1, 0, "pictures", "title", "winBg", BOLD)
        if touch:
            scr.text(touch[0], touch[1], "x", "accent", "winBg")
        if a_at is not None:
            scr.graphic("a", a_at[0], a_at[1], 4, 2,
                        lambda first: "\x1b_Ga=%s,i=1\x1b\\" % ("T" if first else "p"),
                        erase="\x1b_Ga=d,d=i,i=1\x1b\\", forget="\x1b_Ga=d,d=I,i=1\x1b\\")
        if b:
            scr.graphic("b", 12, 3, 5, 2, lambda first: "\x1bPq#0!30~-\x1b\\", volatile=True)
        scr.cursor = cursor
        out.append(scr.render(PAL))

    frame(a_at=(2, 1))
    frame(a_at=(2, 1))                      # nothing changed
    frame(a_at=(3, 2))                      # the kitty-style picture moved
    frame(a_at=(3, 2), touch=(13, 4))       # a cell under the sixel-style one changed
    frame(a_at=(3, 2), cursor=(5, 5))
    frame(a_at=None)                        # one picture gone for good
    frame(a_at=None, b=False)               # the other: its cells repaint
    frame(a_at=(0, 0))
    out.append(scr.drop_graphics())
    out.append(scr.render(PAL))
    return out


class _Capture(Transport):
    """Never blocks; keeps every write, the empty ones too."""
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.queue = []
        self.chunks = []

    def write(self, s):
        self.chunks.append(s)

    def read_events(self, first_timeout):
        q, self.queue = self.queue, []
        return q

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


APP_STEPS = [
    (), (), ["TAB"], ["TAB"], ["TAB"], (), ["BTAB"], "list", ["DOWN"], ["DOWN"], ["UP"],
    (), "text", ["END"], ["a"], ["b"], ["BACKSPACE"], ["HOME"], ["Z"], (), ["TAB"], ["x", "y"],
    (), ["BTAB"], (),
]


def app_sequence():
    """The fixture app at 100x34 through the loop path: one string per
    pass (every write of the pass joined; "" when the pass wrote nothing)."""
    import fixture_app
    random.seed(12345)
    lang = getattr(i18n, "lang", None)
    i18n.set("en")
    try:
        with mock.patch.object(Screen, "wire", WIRE, create=True), \
                mock.patch.object(Screen, "color_mode", "truecolor"), \
                mock.patch.object(Screen, "plain", False):
            app = fixture_app.build()
            app.intro, app.intro_fade = None, False
            # 2.14 drew the system menu behind the app's own menus
            app.system_menu = False
            app.menubar = list(app.menubar) + [(app.SYSTEM_MENU_LABEL, app.system_menu_items())]
            t = app.transport = _Capture(100, 34)
            app.caret_blink = 0.0
            app.fps = 0
            app.EOF_EMPTY_BATCHES = float("inf")
            app._running = True
            app._poll_resize()
            app.invalidate()
            out = []
            for ev in APP_STEPS:
                if ev == "list":
                    assert app._focus_widget(next(w for w in app.widgets
                                                  if isinstance(w, ListBox)))
                    ev = ()
                elif ev == "text":
                    assert app._focus_widget(next(w for w in app.widgets
                                                  if isinstance(w, TextInput)))
                    ev = ()
                del t.chunks[:]
                t.queue = list(ev)
                app._pump()
                app._dispatch_pending()
                out.append("".join(t.chunks))
            return out
    finally:
        if lang:
            i18n.set(lang)


def build_all():
    return {
        "screen": [screen_sequence(k) for k in range(N_SCREEN)],
        "graphics": graphics_sequence(),
        "app": app_sequence(),
    }


def load():
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


class TestWire214(unittest.TestCase):
    """Every frame equals the stored 2.14 bytes."""

    @classmethod
    def setUpClass(cls):
        cls.gold = load()

    def _same(self, name, got, want):
        self.assertEqual(len(got), len(want), "%s: number of frames" % name)
        for i, (g, w) in enumerate(zip(got, want)):
            if g != w:
                n = next((j for j in range(min(len(g), len(w))) if g[j] != w[j]),
                         min(len(g), len(w)))
                self.fail("%s frame %d differs at offset %d:\n  2.14 %r\n  now  %r"
                          % (name, i, n, w[max(0, n - 40):n + 60], g[max(0, n - 40):n + 60]))

    def test_screen_sequences(self):
        self.assertEqual(len(self.gold["screen"]), N_SCREEN)
        for k in range(N_SCREEN):
            self._same("screen %d %r" % (k, screen_config(k)), screen_sequence(k),
                       self.gold["screen"][k])

    def test_the_sequences_cover_the_matrix(self):
        cfgs = [screen_config(k) for k in range(N_SCREEN)]
        self.assertEqual({(c["mode"], c["use_rep"]) for c in cfgs},
                         {(m, r) for m in MODES for r in (False, True)})
        self.assertTrue(any(c["plain"] for c in cfgs))
        self.assertTrue(any(not c["lean"] for c in cfgs))
        frames = [f for seq in self.gold["screen"] for f in seq]
        self.assertGreater(len(frames), 60)
        self.assertTrue(any("\x1b[?25h" in f for f in frames))
        self.assertTrue(any("b" in f and "\x1b[" in f and _has_rep(f) for f in frames))
        self.assertIn("\x1b[H", frames)                 # an unchanged frame

    def test_graphics_sequence(self):
        self._same("graphics", graphics_sequence(), self.gold["graphics"])

    def test_app_sequence(self):
        self._same("app", app_sequence(), self.gold["app"])
        self.assertIn("\x1b[H", self.gold["app"])      # 2.14 wrote idle frames


def _has_rep(frame):
    import re
    return re.search(r"\x1b\[\d+b", frame) is not None


def record():
    doc = build_all()
    os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
    with open(GOLDEN, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, indent=1, ensure_ascii=True)
        f.write("\n")
    n = sum(len(s) for s in doc["screen"]) + len(doc["graphics"]) + len(doc["app"])
    print("wrote %s: %d frames, %d bytes" % (GOLDEN, n, os.path.getsize(GOLDEN)))


if __name__ == "__main__":
    if "--record" in sys.argv:
        record()
    else:
        unittest.main()
