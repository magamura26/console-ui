"""
Identity checks for the screen.py fast paths.

Every optimisation in Screen must leave the buffer, the ``_dirty`` mask and
the rendered bytes exactly as the straightforward per-cell implementation
left them. The reference implementations below are the pre-optimisation
code, kept here verbatim so random draws can be replayed against both.
"""
import contextlib
import io
import os
import random
import sys
import types
import unicodedata
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen, display_width  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.widgets import DataTable  # noqa: E402
import fixture_app  # noqa: E402

PAL = THEMES["syard"]
Screen.color_mode = "truecolor"   # pin: byte expectations below are truecolor


# ---- reference implementations (pre-optimisation) ---------------------------
def ref_display_width(s):
    w = 0
    for c in str(s):
        if unicodedata.combining(c):
            continue
        w += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return w


def _char_width(c):
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def ref_fit(s, width, ellipsis=True):
    s = str(s)
    if width <= 0:
        return ""
    if ref_display_width(s) <= width:
        return s
    if ellipsis and width == 1:
        return "…"
    keep = width - 1 if ellipsis else width
    out = []
    used = 0
    for c in s:
        cw = _char_width(c)
        if used + cw > keep:
            break
        out.append(c)
        used += cw
    return "".join(out) + ("…" if ellipsis else "")


class RefScreen(Screen):
    """Screen with the pre-optimisation per-cell primitives."""

    def put(self, x, y, ch, fg=None, bg=None, at=0):
        if not (0 <= x < self.cols and 0 <= y < self.rows):
            return
        i = y * self.cols + x
        changed = False
        if self.ch[i] != ch:
            self.ch[i] = ch
            changed = True
        if fg is not None and self.fg[i] != fg:
            self.fg[i] = fg
            changed = True
        if bg is not None and self.bg[i] != bg:
            self.bg[i] = bg
            changed = True
        if self.at[i] != at:
            self.at[i] = at
            changed = True
        if changed:
            self._dirty[i] = 1

    def text(self, x, y, s, fg=None, bg=None, at=0, clip=None, ellipsis=False):
        s = str(s)
        if clip is not None:
            s = self.fit(s, clip, ellipsis=ellipsis)
        for k, c in enumerate(s):
            self.put(x + k, y, c, fg, bg, at)

    def fill(self, x, y, w, h, ch=" ", fg=None, bg=None, at=0):
        for j in range(h):
            for i in range(w):
                self.put(x + i, y + j, ch, fg, bg, at)

    def hline(self, x, y, w, ch, fg=None, bg=None):
        for i in range(w):
            self.put(x + i, y, ch, fg, bg, 0)

    def vline(self, x, y, h, ch, fg=None, bg=None):
        for j in range(h):
            self.put(x, y + j, ch, fg, bg, 0)


ROLES = ["text", "accent", "winBg", "winBg2", "desktopBg", "label", None]
GLYPHS = " ·X─│█ab"


def _state(scr):
    return (scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:], bytes(scr._dirty))


def random_draw(rng, scr, ops):
    """One random primitive call on ``scr``; args may run off every edge."""
    op = rng.choice(ops)
    x = rng.randint(-3, scr.cols + 2)
    y = rng.randint(-3, scr.rows + 2)
    fg, bg = rng.choice(ROLES), rng.choice(ROLES)
    at = rng.choice((0, 1, 2, 9))
    ch = rng.choice(GLYPHS)
    if op == "put":
        scr.put(x, y, ch, fg, bg, at)
    elif op == "fill":
        scr.fill(x, y, rng.randint(-1, 12), rng.randint(-1, 6), ch, fg, bg, at)
    elif op == "hline":
        scr.hline(x, y, rng.randint(-1, 14), ch, fg, bg)
    elif op == "vline":
        scr.vline(x, y, rng.randint(-1, 8), ch, fg, bg)
    elif op == "text":
        clip = rng.choice((None, None, rng.randint(0, 8)))
        scr.text(x, y, rand_narrow(rng, rng.randint(0, 10)), fg, bg, at,
                 clip=clip, ellipsis=rng.random() < 0.5)
    elif op == "render":
        scr.render(PAL)


def _check_identity(ops, seed, cols=24, rows=9, steps=400):
    a = Screen(cols, rows)
    b = RefScreen(cols, rows)
    a.clear()
    b.clear()
    a.render(PAL)
    b.render(PAL)
    for step in range(steps):
        rng = random.Random(seed * 100003 + step)
        random_draw(rng, a, ops)
        rng = random.Random(seed * 100003 + step)
        random_draw(rng, b, ops)
        if _state(a) != _state(b):
            raise AssertionError("diverged at step %d (seed %d)" % (step, seed))
    if a.render(PAL) != b.render(PAL):
        raise AssertionError("render differs (seed %d)" % seed)


class TestPrimitiveIdentity(unittest.TestCase):
    """Buffer, dirty mask and wire bytes after random draws must match the
    per-cell reference exactly."""

    def test_put_fill_hline_vline(self):
        for seed in range(6):
            _check_identity(["put", "fill", "hline", "vline", "render"], seed)

    def test_text(self):
        for seed in range(6):
            _check_identity(["text", "put", "fill", "render"], seed + 10)

    def test_fill_unchanged_row_dirties_nothing(self):
        scr = Screen(10, 3)
        scr.fill(0, 0, 10, 3, " ", "text", "winBg")
        scr.render(PAL)
        scr.fill(0, 1, 10, 1, " ", "text", "winBg")
        self.assertEqual(bytes(scr._dirty), bytes(30))
        scr.fill(2, 1, 3, 1, "x", "text", "winBg")
        self.assertEqual(bytes(scr._dirty), bytes(12) + b"\x01\x01\x01" + bytes(15))


ALPHABET = "abcXYZ 09-_…·│┼ÁéűŐ漢字😀" + "́"   # ascii, latin, box, CJK, emoji, combining


def rand_str(rng, n):
    return "".join(rng.choice(ALPHABET) for _ in range(n))


# Width-1 glyphs only for the buffer identity runs: since the wide-glyph cell
# occupancy change (review §3) text() stores a CJK/emoji glyph as glyph + ""
# placeholder, which the per-cell reference above deliberately does not.
NARROW = "abcXYZ 09-_…·│┼ÁéűŐ"


def rand_narrow(rng, n):
    return "".join(rng.choice(NARROW) for _ in range(n))


class TestAsciiFastPaths(unittest.TestCase):
    def test_display_width_identity(self):
        rng = random.Random(1)
        for _ in range(3000):
            s = rand_str(rng, rng.randint(0, 12))
            self.assertEqual(display_width(s), ref_display_width(s), repr(s))
        for s in ("", "abc", 1234, None, "x" * 100):
            self.assertEqual(display_width(s), ref_display_width(s))

    def test_fit_identity(self):
        rng = random.Random(2)
        for _ in range(3000):
            s = rand_str(rng, rng.randint(0, 12))
            w = rng.randint(-1, 14)
            for ell in (True, False):
                self.assertEqual(Screen.fit(s, w, ellipsis=ell),
                                 ref_fit(s, w, ellipsis=ell), (s, w, ell))
        self.assertEqual(Screen.fit(12345, 3), ref_fit(12345, 3))


class TestSgrCache(unittest.TestCase):
    """The persistent SGR cache must never leak a stale palette."""

    def _paint(self, scr, pal):
        scr.fill(0, 0, scr.cols, scr.rows, "x", "accent", "winBg")
        return scr.render(pal, full=True)

    def test_same_bytes_as_fresh_screen(self):
        a = Screen(12, 3)
        a.use_core = False          # the Python emitter's cache
        out1 = self._paint(a, PAL)
        out2 = self._paint(a, PAL)
        self.assertEqual(out1, out2)
        self.assertEqual(out1, self._paint(Screen(12, 3), PAL))
        self.assertTrue(a._sgr_cache)

    def test_theme_swap_and_in_place_change_invalidate(self):
        a = Screen(12, 3)
        self._paint(a, PAL)
        other = THEMES["dracula"]
        self.assertEqual(self._paint(a, other), self._paint(Screen(12, 3), other))
        mutable = dict(PAL)
        self._paint(a, mutable)
        mutable["accent"] = "#123456"
        self.assertEqual(self._paint(a, mutable), self._paint(Screen(12, 3), mutable))
        self.assertIn("38;2;18;52;86", self._paint(a, mutable))

    def test_palette_like_object_is_keyed_by_identity(self):
        from console_ui.intro import FadePalette
        a = Screen(12, 3)
        self._paint(a, PAL)
        for t in (0.25, 0.5, 1.0):
            fp = FadePalette(PAL, "#000000", t)
            self.assertEqual(self._paint(a, fp), self._paint(Screen(12, 3), fp))
        self.assertEqual(self._paint(a, FadePalette(PAL, "#000000", 1.0)),
                         self._paint(Screen(12, 3), PAL))


# ---- App frame mode ----------------------------------------------------------
def _demo_app(frame_mode):
    """fixture_app.build() at 140x70 with a 29-row DataTable; render() is wrapped to
    record (settled dirty mask, wire bytes) per frame."""
    app = fixture_app.build()
    app.cols, app.rows = 140, 70
    app.screen.resize(140, 70)
    cols = [{"title": "Column %d" % i, "w": 15} for i in range(8)]
    rows = [[("row%03d-c%d" % (r, c)) if c % 2 else r * 100 + c
             for c in range(8)] for r in range(200)]
    app.add(DataTable(2, 36, cols, rows, w=136, h=33))
    scr = app.screen
    if not frame_mode:
        scr.begin_frame = lambda: None       # compose in normal mode
    frames = []
    real_render = scr.render

    def render(palette, full=False):
        d = bytes(scr._dirty)
        out = real_render(palette, full)
        frames.append((d, out))
        return out
    scr.render = render
    return app, frames


def _drive(app):
    with contextlib.redirect_stdout(io.StringIO()):
        app.repaint()                       # keyframe
        app.repaint()                       # steady
        app._dispatch("TAB"); app.repaint()  # keypress
        app._dispatch("TAB"); app.repaint()
        app._focus_widget(app.widgets[-1])
        for _ in range(3):
            app._dispatch("DOWN"); app.repaint()   # scroll
        app._apply_resize(120, 50); app.repaint()  # resize keyframe
        app.repaint()
        app.toast("hello"); app.repaint()
        app.overlay = lambda scr: scr.box(10, 10, 30, 8, "accent", "winBg2")
        app.repaint()
        app.overlay = None
        app.repaint()


class TestFrameModeIdentity(unittest.TestCase):
    def test_frames_identical_to_normal_mode(self):
        a, fa = _demo_app(frame_mode=True)
        b, fb = _demo_app(frame_mode=False)
        _drive(a)
        _drive(b)
        self.assertEqual(len(fa), len(fb))
        self.assertGreaterEqual(len(fa), 12)
        for i, (x, y) in enumerate(zip(fa, fb)):
            self.assertEqual(x[0], y[0], "dirty mask differs in frame %d" % i)
            self.assertEqual(x[1], y[1], "wire bytes differ in frame %d" % i)
        # sanity: the steady frame really is empty and a keypress is not
        self.assertEqual(fa[1][1], "")
        self.assertGreater(len(fa[2][1]), 10)

    def test_frame_mode_restored_after_draw_error(self):
        app, _ = _demo_app(frame_mode=True)

        class Boom(Exception):
            pass

        def bad(scr):
            raise Boom()
        app.overlay = bad
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(Boom):
                app.repaint()
        self.assertFalse(app.screen._blind)

    def test_blind_primitives_skip_dirty(self):
        scr = Screen(8, 2)
        scr.clear()
        scr.render(PAL)
        scr.begin_frame()
        scr.put(1, 0, "x", "accent", "winBg", 1)
        scr.text(0, 1, "abc", "text", "winBg")
        scr.fill(4, 0, 4, 2, "#", "text", "winBg")
        scr.shadow(3, 0, 2, 1)
        scr.end_frame()
        self.assertEqual(bytes(scr._dirty), bytes(16))
        self.assertEqual(scr.ch[1], "x")
        self.assertEqual("".join(scr.ch[8:11]), "abc")
        scr.put(0, 0, "y", "text", "winBg")
        self.assertEqual(scr._dirty[0], 1)


if __name__ == "__main__":
    unittest.main()
