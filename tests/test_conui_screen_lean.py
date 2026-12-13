"""
Lean renderer verification.

``Screen.render`` has two emitters: the verbose legacy stream (``lean =
False``, one full SGR per colour change, one reset per run) and the lean
stream (default). They must paint the same cells. The check here is the shared
ANSI interpreter (``tests/wire_interp.py``) that replays either stream into a
(glyph, fg, bg, at) grid;
random frames — random glyphs including blanks, roles, attributes; full,
masked and dirty-subset renders — must come out identical wherever the
difference is visible, and the lean stream must be shorter.

The same interpreter checks REP compression (``use_rep``), the 256- and
16-colour modes (``color_mode``) and the hardware cursor (``cursor``).
"""
import os
import random
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import screen as screen_mod  # noqa: E402
from console_ui.screen import (  # noqa: E402
    BOLD, UNDERLINE, ITALIC, REVERSE, DIM, BLINK, STRIKE,
    Screen, XTERM_256, hex_to_rgb, nearest_256, nearest_16, resolve_color_mode,
)
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import Terminal  # noqa: E402

PAL = THEMES["syard"]
VISIBLE_ON_BLANK = UNDERLINE | REVERSE | STRIKE


def _ansi16(n):
    return screen_mod._ANSI16_RGB[n]


def replay(stream, cols, rows):
    """The stream replayed by the shared strict interpreter
    (``tests/wire_interp.py``); raises on anything it does not know. The
    cursor starts visible, as the interpreter this file used to carry did."""
    t = Terminal(cols, rows, cursor_visible=True)
    t.feed(stream)
    return t


def assert_same_picture(tc, verbose, lean, cols, rows, where=""):
    """Both grids must agree on glyph+bg everywhere, and on fg+attrs where
    the foreground is visible (non-blank glyph, or a blank carrying
    UNDERLINE/REVERSE/STRIKE in either stream)."""
    for i in range(cols * rows):
        a, b = verbose[i], lean[i]
        if a is None and b is None:
            continue
        tc.assertIsNotNone(a, "%s cell %d painted only by lean" % (where, i))
        tc.assertIsNotNone(b, "%s cell %d painted only by verbose" % (where, i))
        tc.assertEqual(a[0], b[0], "%s glyph at %d" % (where, i))
        tc.assertEqual(a[2], b[2], "%s bg at %d" % (where, i))
        visible = a[0] != " " or ((a[3] | b[3]) & VISIBLE_ON_BLANK)
        if visible:
            tc.assertEqual(a[1], b[1], "%s fg at %d (glyph %r)" % (where, i, a[0]))
            tc.assertEqual(a[3], b[3], "%s attrs at %d (glyph %r)" % (where, i, a[0]))
        else:
            # invisible blank: only the attribute flags that could show must agree
            tc.assertEqual(a[3] & VISIBLE_ON_BLANK, b[3] & VISIBLE_ON_BLANK)


ROLES = ["text", "textDim", "accent", "winBg", "winBg2", "desktopBg", "desktopFg",
         "label", "border", "title", "shadow", "#102030", "#ff00ff"]
GLYPHS = "    ··XYab─│┌┐█"      # blanks weighted
ATTRS = [0, 0, 0, BOLD, UNDERLINE, REVERSE, STRIKE, DIM, ITALIC, BLINK,
         BOLD | UNDERLINE, REVERSE | BOLD]


def random_frame(rng, scr, density=0.6):
    """Random content: mostly runs of one style, some per-cell noise."""
    cols, rows = scr.cols, scr.rows
    for y in range(rows):
        x = 0
        while x < cols:
            w = rng.randint(1, 12)
            fg, bg, at = rng.choice(ROLES), rng.choice(ROLES), rng.choice(ATTRS)
            if rng.random() < density:
                if rng.random() < 0.5:
                    scr.fill(x, y, w, 1, rng.choice(GLYPHS), fg, bg, at)
                else:
                    s = "".join(rng.choice(GLYPHS) for _ in range(w))
                    scr.text(x, y, s, fg, bg, at)
            x += w
    for _ in range(rng.randint(0, 20)):
        scr.put(rng.randrange(cols), rng.randrange(rows), rng.choice(GLYPHS),
                rng.choice(ROLES), rng.choice(ROLES), rng.choice(ATTRS))


def _both(scr, **kw):
    """Render the same screen verbose and lean without disturbing state."""
    dirty = bytearray(scr._dirty)
    prev = scr._prev
    scr.lean = False
    v = scr.render(PAL, **kw)
    scr._dirty, scr._prev = bytearray(dirty), prev
    scr.lean = True
    lean = scr.render(PAL, **kw)
    return v, lean


class TestLeanEquivalence(unittest.TestCase):
    def setUp(self):
        Screen.color_mode = "truecolor"

    def test_random_frames_full_masked_and_dirty(self):
        cols, rows = 32, 7
        for seed in range(50):
            rng = random.Random(seed)
            scr = Screen(cols, rows)
            scr.clear()
            random_frame(rng, scr)
            kind = ("full", "mask", "dirty")[seed % 3]
            first = ""
            if kind == "full":
                kw = dict(full=True)
            elif kind == "mask":
                mask = bytearray(rng.random() < 0.5 for _ in range(cols * rows))
                kw = dict(mask=mask)
            else:
                first = scr.render(PAL)    # settle; now paint a second frame
                random_frame(rng, scr, density=0.25)
                kw = {}
            v, lean = _both(scr, **kw)
            # (a second frame goes to a terminal that shows the first: the
            # lean stream may write an unchanged cell again, where that is
            # shorter than moving over it)
            tv, tl = replay(first + v, cols, rows), replay(first + lean, cols, rows)
            assert_same_picture(self, tv.grid, tl.grid, cols, rows,
                                "seed %d %s" % (seed, kind))
            self.assertLess(len(lean), len(v), "seed %d %s" % (seed, kind))
            if kind != "dirty" or sum(scr._dirty) == 0:
                self.assertTrue(lean.endswith("\x1b[0m") or lean == "\x1b[H")

    def test_verbose_mode_is_the_legacy_stream(self):
        scr = Screen(6, 1)
        scr.clear()
        scr.text(0, 0, "ab cd ", "accent", "winBg")
        scr.lean = False
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[H\x1b[1;1H\x1b[0;38;2;135;206;0;48;2;22;22;26m"
                              "ab cd \x1b[0m")

    def test_lean_rules(self):
        scr = Screen(8, 1)
        scr.carry_sgr = True                # whatever TERM says
        scr.clear("text", "winBg")
        scr.text(0, 0, "ab", "accent", "winBg")
        scr.text(2, 0, "  ", "text", "winBg")           # invisible blanks
        scr.text(4, 0, "cd", "accent", "winBg2")        # bg-only delta
        scr.text(6, 0, "ef", "text", "winBg2", BOLD)    # attrs change: delta
        out = scr.render(PAL)
        self.assertEqual(out.count("\x1b[0;38;2;"), 1)   # the run opens with a full SGR
        self.assertEqual(out.count("\x1b[1;38;2;"), 1)   # bold on and the new fg, no reset
        self.assertEqual(out.count("\x1b[48;2;"), 1)     # the bg-only delta
        self.assertEqual(out.count("\x1b[0m"), 1)        # one reset per frame
        self.assertIn("ab  ", out)                       # joined glyph span
        # an underlined blank is visible, so it keeps its own fg
        scr.put(2, 0, " ", "accent", "winBg", UNDERLINE)
        out = scr.render(PAL)
        self.assertIn("\x1b[4m", out)

    def test_empty_frame_sends_nothing(self):
        scr = Screen(5, 2)
        scr.clear()
        scr.render(PAL)
        self.assertEqual(scr.render(PAL), "")
        # the 2.14 wire and the verbose stream keep their cursor-home
        scr.wire = "2.14"
        self.assertEqual(scr.render(PAL), "\x1b[H")
        scr.wire = None
        scr.lean = False
        self.assertEqual(scr.render(PAL), "\x1b[H")

    def test_bookkeeping_identical(self):
        scr = Screen(10, 3)
        scr.clear()
        scr.render(PAL)
        scr.put(1, 1, "x", "accent", "winBg")
        scr.render(PAL)
        self.assertEqual(sum(scr._dirty), 0)
        self.assertIs(scr._prev, True)
        scr.put(2, 1, "y", "accent", "winBg")
        d = bytearray(scr._dirty)
        scr.render(PAL, mask=bytearray(30))
        self.assertEqual(scr._dirty, d)                  # mask leaves dirty alone


class TestRep(unittest.TestCase):
    def setUp(self):
        Screen.color_mode = "truecolor"

    def tearDown(self):
        Screen.use_rep = False

    def test_rep_folds_runs_and_paints_the_same(self):
        cols, rows = 40, 5
        for seed in range(20):
            rng = random.Random(100 + seed)
            scr = Screen(cols, rows)
            scr.clear()
            random_frame(rng, scr)
            scr.fill(0, 0, 30, 1, "=", "accent", "winBg")
            Screen.use_rep = False
            plain = scr.render(PAL, full=True)
            Screen.use_rep = True
            rep = scr.render(PAL, full=True)
            self.assertIn("\x1b[29b", rep)
            self.assertLess(len(rep), len(plain))
            assert_same_picture(self, replay(plain, cols, rows).grid,
                                replay(rep, cols, rows).grid, cols, rows, "seed %d" % seed)

    def test_rep_threshold(self):
        scr = Screen(12, 1)
        scr.clear()
        scr.text(0, 0, "aaaa" + "bbbbb", "text", "winBg")
        Screen.use_rep = True
        out = scr.render(PAL)
        self.assertIn("aaaab\x1b[4b", out)
        self.assertNotIn("a\x1b[3b", out)


class TestColorModes(unittest.TestCase):
    def tearDown(self):
        Screen.color_mode = "truecolor"

    def test_nearest_256(self):
        self.assertEqual(nearest_256((0, 0, 0)), 16)
        self.assertEqual(nearest_256((255, 255, 255)), 231)
        self.assertEqual(nearest_256((95, 135, 175)), 16 + 36 * 1 + 6 * 2 + 3)
        self.assertEqual(nearest_256((128, 128, 128)), 244)    # grey ramp 128
        self.assertEqual(nearest_256((8, 8, 8)), 232)
        self.assertEqual(nearest_256((255, 0, 0)), 196)
        # brute force agreement on a sample
        rng = random.Random(3)
        for _ in range(200):
            rgb = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
            best = min(range(16, 256), key=lambda k: sum((a - b) ** 2 for a, b in zip(XTERM_256[k], rgb)))
            self.assertEqual(sum((a - b) ** 2 for a, b in zip(XTERM_256[nearest_256(rgb)], rgb)),
                             sum((a - b) ** 2 for a, b in zip(XTERM_256[best], rgb)))

    def test_nearest_16(self):
        self.assertEqual(nearest_16((0, 0, 0)), 0)
        self.assertEqual(nearest_16((255, 255, 255)), 15)
        self.assertEqual(nearest_16((200, 0, 0)), 1)
        self.assertEqual(nearest_16((255, 0, 0)), 9)
        self.assertEqual(nearest_16((0, 0, 230)), 4)
        self.assertEqual(nearest_16((120, 120, 120)), 8)

    def test_resolution_from_env(self):
        r = resolve_color_mode
        self.assertEqual(r({}), "truecolor")
        # TERM alone never downgrades to 256: SSH rarely forwards COLORTERM
        self.assertEqual(r({"TERM": "xterm-256color"}), "truecolor")
        self.assertEqual(r({"TERM": "screen"}), "truecolor")
        self.assertEqual(r({"TERM": "tmux-256color", "CONUI_COLORS": "256"}), "256")
        self.assertEqual(r({"TERM": "linux"}), "16")
        self.assertEqual(r({"TERM": "vt100"}), "16")
        self.assertEqual(r({"TERM": "dumb"}), "16")
        self.assertEqual(r({"TERM": "xterm-256color", "COLORTERM": "truecolor"}), "truecolor")
        self.assertEqual(r({"TERM": "linux", "COLORTERM": "24bit"}), "truecolor")
        self.assertEqual(r({"TERM": "linux", "COLORTERM": "truecolor", "CONUI_COLORS": "256"}), "256")
        self.assertEqual(r({"CONUI_COLORS": "16", "COLORTERM": "truecolor"}), "16")
        self.assertEqual(r({"CONUI_COLORS": "truecolor", "TERM": "linux"}), "truecolor")
        self.assertIn(Screen.color_mode, ("truecolor", "256", "16"))

    def _grid_quantised(self, mode):
        cols, rows = 30, 6
        rng = random.Random(7)
        scr = Screen(cols, rows)
        scr.clear()
        random_frame(rng, scr)
        Screen.color_mode = "truecolor"
        tc = replay(scr.render(PAL, full=True), cols, rows).grid
        Screen.color_mode = mode
        v, lean = _both(scr, full=True)
        return tc, replay(v, cols, rows).grid, replay(lean, cols, rows).grid, cols, rows, v, lean

    def test_256_mode(self):
        tc, gv, gl, cols, rows, v, lean = self._grid_quantised("256")
        self.assertIn("\x1b[0;38;5;", v)
        self.assertNotIn("38;2;", lean)
        assert_same_picture(self, gv, gl, cols, rows, "256")
        self.assertLess(len(lean), len(v))
        for a, b in zip(tc, gv):
            if a[0] != " " or a[3] & VISIBLE_ON_BLANK:
                self.assertEqual(XTERM_256[nearest_256(a[1])], b[1])
            self.assertEqual(XTERM_256[nearest_256(a[2])], b[2])

    def test_16_mode(self):
        tc, gv, gl, cols, rows, v, lean = self._grid_quantised("16")
        self.assertRegex(v, r"\x1b\[0;(3[0-7]|9[0-7]);(4[0-7]|10[0-7])m")
        self.assertNotIn("38;", lean)
        assert_same_picture(self, gv, gl, cols, rows, "16")
        for a, b in zip(tc, gv):
            if a[0] != " " or a[3] & VISIBLE_ON_BLANK:
                self.assertEqual(_ansi16(nearest_16(a[1])), b[1])
            self.assertEqual(_ansi16(nearest_16(a[2])), b[2])

    def test_mode_switch_drops_the_sgr_cache(self):
        scr = Screen(4, 1)
        scr.put(0, 0, "x", "accent", "winBg")
        Screen.color_mode = "truecolor"
        self.assertIn("38;2;135;206;0", scr.render(PAL, full=True))
        Screen.color_mode = "256"
        out = scr.render(PAL, full=True)
        self.assertIn("38;5;%d" % nearest_256(hex_to_rgb(PAL["accent"])), out)
        self.assertNotIn("38;2;", out)


class TestHardwareCursor(unittest.TestCase):
    def setUp(self):
        Screen.color_mode = "truecolor"

    def test_show_place_idle_and_hide(self):
        scr = Screen(10, 3)
        scr.clear()
        scr.render(PAL)
        self.assertEqual(scr.render(PAL), "")
        scr.cursor = (3, 1)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[?25h\x1b[2;4H")
        # idle frame, cursor unchanged: nothing at all, so the terminal
        # cursor stays where it was put
        self.assertEqual(scr.render(PAL), "")
        # cursor moved, nothing painted: positioning only
        scr.cursor = (4, 1)
        self.assertEqual(scr.render(PAL), "\x1b[2;5H")
        # something painted: re-position after the paint
        scr.put(0, 0, "x", "accent", "winBg")
        out = scr.render(PAL)
        self.assertTrue(out.endswith("\x1b[0m\x1b[2;5H"), out)
        t = replay(out, 10, 3)
        self.assertEqual((t.x, t.y), (4, 1))
        self.assertTrue(t.cursor_visible)
        # back to None: hide once
        scr.cursor = None
        self.assertEqual(scr.render(PAL), "\x1b[?25l")
        self.assertEqual(scr.render(PAL), "")
        self.assertFalse(replay("\x1b[?25l", 1, 1).cursor_visible)

    def test_cursor_with_mask_render(self):
        scr = Screen(6, 2)
        scr.clear()
        scr.cursor = (1, 1)
        out = scr.render(PAL, mask=bytearray(b"\x01") * 12)
        self.assertTrue(out.endswith("\x1b[?25h\x1b[2;2H"))
        self.assertTrue(scr._cursor_shown)

    def test_default_is_hidden_and_untracked(self):
        scr = Screen(3, 1)
        self.assertIsNone(scr.cursor)
        self.assertFalse(scr._cursor_shown)
        self.assertNotIn("?25", scr.render(PAL))


if __name__ == "__main__":
    unittest.main()
