"""
Frame bookkeeping: ``App._settle_dirty`` narrows a changed row to the span
of cells that differ and must mark exactly the cells the old one marked;
the frame-start snapshot is kept in step with the screen so its copy can be
skipped, and must hold what a fresh copy would hold; ``Screen.render`` looks
only at the rows that have a dirty cell.

The old ``_settle_dirty`` is kept here as the reference.
"""
import os
import random
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App, i18n  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Button, Label, ListBox, TextInput, Widget  # noqa: E402
from console_ui.widgets_layout import Flex  # noqa: E402


def old_settle(scr, ch0, fg0, bg0, at0, dirty0):
    """``App._settle_dirty`` as it was before the rows were narrowed."""
    chl, fgl, bgl, atl = scr.ch, scr.fg, scr.bg, scr.at
    if len(ch0) != len(chl):
        return                          # resized mid-frame: leave as is
    if chl == ch0 and fgl == fg0 and bgl == bg0 and atl == at0:
        scr._dirty[:] = dirty0
        return
    dirty = scr._dirty
    cols = scr.cols
    for y in range(scr.rows):
        b = y * cols
        e = b + cols
        if (chl[b:e] == ch0[b:e] and fgl[b:e] == fg0[b:e]
                and bgl[b:e] == bg0[b:e] and atl[b:e] == at0[b:e]):
            dirty[b:e] = dirty0[b:e]
            continue
        for i in range(b, e):
            dirty[i] = 1 if (dirty0[i] or chl[i] != ch0[i] or fgl[i] != fg0[i]
                             or bgl[i] != bg0[i] or atl[i] != at0[i]) else 0


class Cells:
    """What ``_settle_dirty`` reads of a Screen."""
    def __init__(self, cols, rows, ch, fg, bg, at, dirty):
        self.cols, self.rows = cols, rows
        self.ch, self.fg, self.bg, self.at = ch, fg, bg, at
        self._dirty = dirty


def fresh(s):
    """A string equal to ``s`` that is another object (cells drawn again
    are equal, not identical)."""
    return "".join(list(s))


CH = [" ", "a", "b", "─", "·", "", "漢", "é"]
ROLES = ["text", "label", "accent", "winBg", "winBg2", "#102030", None, ("rgb", 1, 2, 3)]
ATS = [0, 1, 2, 8, 64, 74]


def random_case(rng):
    """(cols, rows, snapshot lists, new lists, dirty0, dirty before)."""
    cols = rng.choice((1, 2, 3, 5, 8, 16, 17, 40, 80))
    rows = rng.choice((1, 2, 3, 7, 12))
    n = cols * rows
    # rng.choices: one call a list instead of one rng.choice a cell (the
    # same distribution, a fraction of the time)
    old = [rng.choices(CH, k=n), rng.choices(ROLES, k=n),
           rng.choices(ROLES, k=n), rng.choices(ATS, k=n)]
    new = [list(x) for x in old]
    kind = rng.randrange(9)
    lists = rng.sample(range(4), rng.randint(1, 4))
    pool = (CH, ROLES, ROLES, ATS)

    def poke(i, which=None):
        for k in (lists if which is None else which):
            new[k][i] = rng.choice(pool[k])

    if kind == 0:
        pass                                            # nothing changed
    elif kind == 1:
        poke(rng.randrange(n))                          # one cell
    elif kind == 2:
        for y in range(rows):                           # one cell in every row
            poke(y * cols + rng.randrange(cols))
    elif kind == 3:
        for _ in range(rng.randint(1, max(1, n // 4))):  # scattered
            poke(rng.randrange(n), [rng.randrange(4)])
    elif kind == 4:
        y = rng.randrange(rows)                         # a span in one row
        a = rng.randrange(cols)
        b = rng.randrange(a, cols)
        for x in range(a, b + 1):
            poke(y * cols + x)
    elif kind == 5:
        y = rng.randrange(rows)                         # the two ends of a row
        poke(y * cols, [rng.randrange(4)])
        poke(y * cols + cols - 1, [rng.randrange(4)])
    elif kind == 6:
        for i in range(n):                              # everything
            poke(i)
    elif kind == 7:
        # each list differs in another part of the row
        for y in range(rows):
            for k in range(4):
                if rng.random() < 0.6:
                    new[k][y * cols + rng.randrange(cols)] = rng.choice(pool[k])
    else:
        for y in rng.sample(range(rows), rng.randint(1, rows)):   # whole rows
            for x in range(cols):
                poke(y * cols + x)
    if rng.random() < 0.5:
        # equal but not identical objects, as a redraw leaves them
        for k in (0, 1, 2):
            new[k] = [fresh(v) if isinstance(v, str) and rng.random() < 0.5 else v
                      for v in new[k]]
    dk = rng.randrange(5)
    if dk == 0:
        dirty0 = bytearray(n)
    elif dk == 1:
        dirty0 = bytearray(b"\x01") * n
    elif dk == 2:
        dirty0 = bytearray(rng.choices((0, 0, 0, 1), k=n))
    elif dk == 3:
        dirty0 = bytearray(rng.choices((0, 0, 1, 2, 7, 255), k=n))
    else:
        dirty0 = bytearray(n)
        dirty0[rng.randrange(n)] = rng.choice((1, 3))
    before = bytearray(rng.choices((0, 1), k=n)) if rng.random() < 0.5 \
        else bytearray(b"\x01") * n
    return cols, rows, old, new, dirty0, before


class SettleDirty(unittest.TestCase):
    N = int(os.environ.get("CONUI_SETTLE_N", "6000"))

    def check(self, cols, rows, old, new, dirty0, before, msg):
        a = Cells(cols, rows, *[list(x) for x in new], bytearray(before))
        b = Cells(cols, rows, *[list(x) for x in new], bytearray(before))
        c = Cells(cols, rows, *[list(x) for x in new], bytearray(before))
        snap = [list(x) for x in old]
        d0 = bytearray(dirty0)
        old_settle(a, snap[0], snap[1], snap[2], snap[3], d0)
        got = App._settle_dirty(b, snap[0], snap[1], snap[2], snap[3], d0)
        off = App._settle_dirty(c, snap[0], snap[1], snap[2], snap[3], d0, False)
        self.assertEqual(bytes(b._dirty), bytes(a._dirty), msg)
        self.assertEqual(bytes(c._dirty), bytes(a._dirty), msg + " (narrow off)")
        # nothing but the dirty mask is written
        self.assertEqual([snap, d0], [[list(x) for x in old], dirty0], msg)
        self.assertEqual([b.ch, b.fg, b.bg, b.at], [list(x) for x in new], msg)
        # the rows it reports are the rows that differ
        want = [y * cols for y in range(rows)
                if any(new[k][y * cols:(y + 1) * cols] != old[k][y * cols:(y + 1) * cols]
                       for k in range(4))]
        self.assertEqual(got, want, msg)
        self.assertEqual(off, want, msg)

    def test_same_dirty_cells_as_the_old_one(self):
        rng = random.Random(20261206)
        for i in range(self.N):
            self.check(*random_case(rng), msg="case %d" % i)

    def test_every_single_cell_and_every_pair_of_cells_of_a_row(self):
        cols = 9
        base = [["x"] * cols, ["text"] * cols, ["winBg"] * cols, [0] * cols]
        for k in range(4):
            for a in range(cols):
                for b in range(a, cols):
                    new = [list(x) for x in base]
                    new[k][a] = "y" if k < 3 else 1
                    new[(k + 1) % 4][b] = "z" if (k + 1) % 4 < 3 else 2
                    for d in (bytearray(cols), bytearray(b"\x00\x02\x00\x01\x00\x00\x00\x09\x00")):
                        self.check(cols, 1, base, new, d, bytearray(cols),
                                   "list %d cells %d, %d" % (k, a, b))

    def test_resized_mid_frame_settles_nothing(self):
        s = Cells(4, 2, ["a"] * 8, ["t"] * 8, ["b"] * 8, [0] * 8, bytearray(b"\x01" * 8))
        got = App._settle_dirty(s, ["a"] * 6, ["t"] * 6, ["b"] * 6, [0] * 6, bytearray(6))
        self.assertIsNone(got)
        self.assertEqual(bytes(s._dirty), b"\x01" * 8)

    def test_one_cell_changed_marks_one_cell(self):
        n = 200 * 60
        old = [["a"] * n, ["text"] * n, ["winBg"] * n, [0] * n]
        new = [list(x) for x in old]
        new[1][200 * 30 + 77] = "accent"
        s = Cells(200, 60, *new, bytearray(b"\x01") * n)
        self.assertEqual(App._settle_dirty(s, *old, bytearray(n)), [200 * 30])
        self.assertEqual(s._dirty.count(1), 1)
        self.assertEqual(s._dirty[200 * 30 + 77], 1)


# --------------------------------------------------------------------------- #
class QuietT(Transport):
    wants_sigwinch = False

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.out = []

    def write(self, s):
        if s:
            self.out.append(s)

    def flush(self):
        pass

    def read_events(self, first_timeout):
        return []

    def size(self, fallback=None):
        return self.cols, self.rows

    def bg_color(self):
        return "#000000"


class Noise(Widget):
    """Draws ``text`` at its place; ``after`` runs once the cells are down."""
    def __init__(self, x, y, text):
        super().__init__(x, y, len(text), 1)
        self.text = text
        self.cache_draw = False

    def draw(self, scr, pal, app, focused):
        scr.text(self.x, self.y, self.text, "text", "winBg")


def build(snap_keep=True, cols=50, rows=14):
    app = App(cols=cols, rows=rows, transport=QuietT(cols, rows))
    app.snap_keep = snap_keep
    app.intro, app.intro_fade = None, False
    app.fps = 0
    app.EOF_EMPTY_BATCHES = float("inf")
    app.label = Label(2, 2, "caption")
    app.listbox = ListBox(2, 4, ["one", "two", "three", "four"], w=20, h=7)
    app.field = TextInput(26, 4, w=18, value="abc")
    app.noise = Noise(26, 8, "0000")
    app.flex = Flex(26, 10, 22, 3, orientation="h",
                    children=[Button(0, 0, "Yes"), Button(0, 0, "No")])
    for w in (app.label, app.listbox, app.field, app.noise, app.flex):
        app.add(w)
    app._running = True
    app._poll_resize()
    app.invalidate()
    for _ in range(2):
        step(app)
    return app


def step(app, events=()):
    app._pending.extend(events)
    app._had_input = bool(events)
    app._dispatch_pending() if events else (app._pump(), app._dispatch_pending())


def copies(app):
    """How many frames copied the screen into the snapshot, counted by
    watching the snapshot's first list being assigned as a whole."""
    return app._snap[0].whole


class Watched(list):
    """A list that counts whole-list slice assignments."""
    whole = 0

    def __setitem__(self, key, value):
        if isinstance(key, slice) and key == slice(None, None, None):
            self.whole += 1
        list.__setitem__(self, key, value)


def watch(app):
    ch0, fg0, bg0, at0, d0 = app._snap
    app._snap = (Watched(ch0), fg0, bg0, at0, d0)
    return app


class SnapshotKept(unittest.TestCase):
    def setUp(self):
        self._lang = i18n.lang
        i18n.set("en")
        self.addCleanup(i18n.set, self._lang)

    def snapshot_matches_screen(self, app):
        scr = app.screen
        ch0, fg0, bg0, at0, _ = app._snap
        self.assertEqual([list(ch0), fg0, bg0, at0], [scr.ch, scr.fg, scr.bg, scr.at])

    def test_the_snapshot_holds_the_frame_after_every_repaint(self):
        app = build()
        rng = random.Random(5)
        for i in range(120):
            k = rng.randrange(8)
            if k == 0:
                app.label.text_ = "caption %d" % i
            elif k == 1:
                app.noise.text = "%04d" % rng.randrange(10000)
                app.noise.invalidate()
            elif k == 2:
                step(app, ["TAB"])
            elif k == 3:
                step(app, ["DOWN"])
            elif k == 4:
                app.toast("toast %d" % i, secs=0.0)
            elif k == 5:
                app.noise.hidden = not app.noise.hidden
            elif k == 6:
                step(app, ["x"])
            step(app)
            self.assertIsNotNone(app._snap_at)
            self.snapshot_matches_screen(app)

    def test_same_bytes_and_cells_with_and_without(self):
        a, b = build(True), build(False)
        rng = random.Random(11)
        script = []
        for i in range(200):
            script.append((rng.randrange(9), rng.randrange(10000)))
        for i, (k, v) in enumerate(script):
            for app in (a, b):
                del app.transport.out[:]
                if k == 0:
                    app.label.text_ = "caption %d" % v
                elif k == 1:
                    app.noise.text = "%04d" % v
                    app.noise.invalidate()
                elif k == 2:
                    step(app, ["TAB"])
                elif k == 3:
                    step(app, ["DOWN"])
                elif k == 4:
                    app.screen.put(v % app.cols, v % app.rows, "#", "accent", "winBg")
                elif k == 5:
                    app.set_theme("mono" if app.theme_key != "mono" else "amber")
                elif k == 6:
                    app.transport.cols = 40 + v % 20
                    app.transport.rows = 10 + v % 8
                elif k == 7:
                    # something else renders the screen between two frames
                    app.screen.put(1, 1, "@", "accent", "winBg")
                    app.transport.write(app.screen.render(app.palette))
                step(app)
            self.assertEqual(a.transport.out, b.transport.out, "step %d kind %d" % (i, k))
            self.assertEqual(a.screen.ch, b.screen.ch)
            self.assertEqual(bytes(a.screen._dirty), bytes(b.screen._dirty))

    def test_the_copy_is_skipped_between_repaints(self):
        app = watch(build())
        step(app)
        n = copies(app)
        for i in range(6):
            app.label.text_ = "caption %d" % i
            step(app)
            step(app)
        self.assertEqual(copies(app), n)

    def test_the_switch_copies_every_frame(self):
        app = watch(build(False))
        n = copies(app)
        for _ in range(5):
            step(app)
        self.assertEqual(copies(app), n + 5)
        self.assertIsNone(app._snap_at)

    def copied_after(self, between):
        """Does the frame after ``between(app)`` copy the screen?"""
        app = watch(build())
        step(app)
        step(app)
        n = copies(app)
        between(app)
        step(app)
        return copies(app) > n, app

    def test_copied_after_a_put_outside_a_frame(self):
        copied, app = self.copied_after(
            lambda app: app.screen.put(3, 1, "#", "accent", "winBg"))
        self.assertTrue(copied)
        self.snapshot_matches_screen(app)

    def test_copied_after_a_render_by_someone_else(self):
        def between(app):
            app.screen.put(3, 1, "#", "accent", "winBg")
            app.screen.render(app.palette)          # the dirty cell is gone again
        copied, app = self.copied_after(between)
        self.assertTrue(copied)
        self.assertEqual(app.screen.ch[app.screen._i(3, 1)], "·" if app.dotted else " ")

    def test_copied_after_frame_mode_outside_a_frame(self):
        def between(app):
            app.screen.begin_frame()                # writes blind: no dirty cell
            app.screen.put(3, 1, "#", "accent", "winBg")
            app.screen.end_frame()
        copied, app = self.copied_after(between)
        self.assertTrue(copied)
        # the stray cell was seen in the snapshot, so the frame repainted it
        self.assertIn("\x1b[", "".join(app.transport.out[-1:]))

    def test_copied_after_a_resize(self):
        def between(app):
            app.transport.cols, app.transport.rows = 60, 16
        copied, app = self.copied_after(between)
        self.assertTrue(copied)
        self.assertEqual(len(app._snap[0]), 60 * 16)
        self.snapshot_matches_screen(app)

    def test_copied_after_mark_all_dirty(self):
        copied, _ = self.copied_after(lambda app: app.screen.mark_all_dirty())
        self.assertTrue(copied)

    def test_copied_after_compose_without_repaint(self):
        # reveal effects compose and write the frame in passes themselves
        copied, _ = self.copied_after(lambda app: app._compose(app.screen))
        self.assertTrue(copied)

    def test_copied_after_a_draw_that_raised(self):
        def between(app):
            def boom(a, scr):
                raise RuntimeError("boom")
            app.before_draw = boom
            with self.assertRaises(RuntimeError):
                app.repaint()
            app.before_draw = None
        copied, app = self.copied_after(between)
        self.assertTrue(copied)

    def test_resize_inside_a_draw(self):
        app = build()

        def grow(a, scr):
            a.before_draw = None
            a.transport.cols = 64
            a._poll_resize()

        app.before_draw = grow
        app.invalidate()
        step(app)
        self.assertIsNone(app._snap_at)             # nothing settled, nothing kept
        step(app)
        step(app)
        self.assertEqual(len(app.screen.ch), 64 * app.rows)
        self.snapshot_matches_screen(app)


class RenderRows(unittest.TestCase):
    """render looks at the rows from the first to the last dirty cell: the
    bytes are those of a scan of every row."""
    def test_nothing_dirty_sends_nothing(self):
        scr = Screen(40, 10)
        pal = THEMES["amber"]
        scr.color_mode = "truecolor"
        scr.wire = None
        scr.fill(0, 0, 40, 10, " ", "text", "winBg")
        self.assertTrue(scr.render(pal))
        self.assertEqual(scr.render(pal), "")
        self.assertEqual(scr.render(pal), "")

    def test_same_bytes_as_a_scan_of_every_row(self):
        class EveryRow(bytearray):
            """Says its first dirty cell is cell 0 and its last the last
            cell, so every row is scanned, as before."""
            def find(self, value, *bounds):
                return bytearray.find(self, value, *bounds) if bounds else 0

            def rfind(self, value, *bounds):
                return bytearray.rfind(self, value, *bounds) if bounds else len(self) - 1

        pal = THEMES["amber"]
        rng = random.Random(3)
        fixed = [[(0, 0)], [(39, 9)], [(0, 0), (39, 9)], [(5, 3), (6, 3), (20, 7)],
                 [(0, 9)], [(39, 0)], []]
        for i in range(300):
            cells = fixed[i] if i < len(fixed) else [
                (rng.randrange(40), rng.randrange(10)) for _ in range(rng.randint(1, 12))]
            a, b = Screen(40, 10), Screen(40, 10)
            for scr in (a, b):
                scr.color_mode = "truecolor"
                scr.wire = None
                scr.fill(0, 0, 40, 10, " ", "text", "winBg")
                scr.render(pal)
                for x, y in cells:
                    scr.put(x, y, "x", "accent", "winBg")
            b._dirty = EveryRow(b._dirty)
            got = a.render(pal)
            self.assertEqual(got, b.render(pal), cells)
            self.assertEqual(got.count("x"), len(set(cells)))
            self.assertEqual(a.render(pal), "")


if __name__ == "__main__":
    unittest.main()
