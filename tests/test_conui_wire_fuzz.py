"""
Wire fuzz: whatever ``Screen.render`` sends, a terminal that interprets it
must show exactly the cells of the buffer.

Seeded random frame sequences (text, fills, wide glyphs, combining marks,
emoji whose width terminals disagree on, boxes, rows of cells, blits, attributes, shaded and hex colours, alpha and solid shadows, the
hardware cursor, resizes; frames drawn in compare mode and in frame mode
through ``App._settle_dirty``; full repaints and reveal-style mask passes;
in ``PICTURE_SHARE`` of the sequences narrow terminal-drawn pictures, sixel
and kitty, that come, move and go)
go through ``render``; ``tests/wire_interp.Terminal`` replays every frame and
must equal the buffer after it. The matrix: every colour mode in
``COLOR_MODES`` and every switch in ``SWITCHES`` on and off, spread over the
sequences (sequence k: colour mode ``k % 3``, switch values from the digits
of ``k // 3``).

A later phase adds an emitter switch by adding its ``Screen`` attribute
name to ``SWITCHES`` (bool), or to ``SWITCHES`` and ``SWITCH_VALUES`` for
other values. ``CONUI_FUZZ_N`` overrides the number of sequences (the
verification phase runs 3000).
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

from console_ui.app import App  # noqa: E402
from console_ui.screen import (  # noqa: E402
    BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, Screen, _str_width,
)
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import Terminal, mismatches  # noqa: E402

PAL = THEMES["syard"]

#: Colour modes of the matrix (``Screen.color_mode``).
COLOR_MODES = ["truecolor", "256", "16"]
#: Emitter switches (``Screen`` attributes) run on and off across the
#: sequences. Add a name here to put a new switch into the matrix.
SWITCHES = ["use_rep", "carry_sgr", "short_moves", "use_erase", "sync_output"]
#: Values of a switch that is not a bool (default: False, True).
SWITCH_VALUES = {}
#: Held for every sequence: the stream under test is the current lean one
#: (the 2.14 wire is pinned byte for byte by test_conui_wire_legacy), and
#: plain mode swaps glyphs on purpose.
FIXED = {"lean": True, "plain": False, "hardware_cursor": True, "wire": None,
         # the screens here are small: wrap from 90 characters on, so that
         # frames on both sides of the limit come by
         "sync_min": 90}
#: Check the terminal cursor's position after every frame in which the
#: hardware cursor is shown. On since phase B1: an unchanged frame sends
#: nothing, so the cursor stays where the last frame put it.
CHECK_CURSOR_POSITION = True
#: Let a reveal mask hold a wide glyph's placeholder without the glyph. On
#: since the run loop stopped starting a run on a placeholder (see
#: TestKnownWireBugs.test_mask_pass_starting_on_a_placeholder).
MASKS_SPLIT_WIDE = True
#: Combining marks in sequences that run with ``use_rep``. On since phase
#: B5: REP folds whole cells, so the base of a "base + mark" cell stays out
#: of the repeat (see
#: TestKnownWireBugs.test_rep_keeps_a_combining_mark_with_its_glyph).
REP_KEEPS_CLUSTERS = True

#: Share of the sequences that show terminal-drawn pictures
#: (``Screen.graphic``): sixel pictures 1 to 4 cells wide, which a glyph or
#: an erase in their cells destroys, and kitty placements, which have to be
#: sent, placed, moved and taken down. A destroyed sixel picture must have
#: been drawn again by the end of the frame (``Pictures``).
PICTURE_SHARE = 0.4

N_SEQUENCES = int(os.environ.get("CONUI_FUZZ_N", "300"))
SEED0 = 20261206

ROLES = ["text", "textDim", "accent", "winBg", "winBg2", "desktopBg", "desktopFg",
         "label", "border", "title", "shadow", "selBg", "selFg", "#102030", "#ff00ff",
         "~text", "~winBg", "~accent"]
BG_ROLES = ["winBg", "winBg2", "desktopBg", "selBg", "inputBg", "~winBg", "#203040"]
ATTRS = [0, 0, 0, 0, BOLD, UNDERLINE, REVERSE, STRIKE, DIM, ITALIC, BLINK,
         BOLD | UNDERLINE, REVERSE | BOLD, DIM | STRIKE]
NARROW = "    abcXYZ019.,:·─│┌┐└┘█▀éü"
WIDE = "漢字中\U0001f600Ａ"
#: Letters with a combining mark, and a bare combining acute: in a text
#: it joins the glyph before it, or is dropped when it starts the text.
COMBINED = ["é", "ä", "ô", "́"]
#: Glyphs whose width terminals do not agree on: a symbol with the emoji
#: selector, a flag, a skin tone, a ZWJ sequence. The model terminal takes
#: console_ui's measure and raises for a move that relies on it.
EMOJI = ["\u2764\ufe0f", "\U0001f1fa\U0001f1f8", "\U0001f44d\U0001f3fd", "\u2600\ufe0f",
         "\U0001f469\u200d\U0001f4bb"]


def config(k):
    """(colour mode, {switch: value}) of sequence ``k``."""
    mode = COLOR_MODES[k % len(COLOR_MODES)]
    rest = k // len(COLOR_MODES)
    values = {}
    for name in SWITCHES:
        opts = SWITCH_VALUES.get(name, (False, True))
        values[name] = opts[rest % len(opts)]
        rest //= len(opts)
    return mode, values


_MARKS = [True]                 # combining marks in this sequence's content


def rand_text(rng, n):
    out = []
    for _ in range(n):
        r = rng.random()
        if r < 0.12:
            out.append(rng.choice(WIDE))
        elif r < 0.18 and _MARKS[0]:
            out.append(rng.choice(COMBINED))
        elif r < 0.21:
            out.append(rng.choice(EMOJI))
        else:
            out.append(rng.choice(NARROW))
    return "".join(out)


def wide_pairs_intact(scr):
    """Every wide glyph is followed by its "" placeholder, every
    placeholder follows a wide glyph, and no cell holds a glyph of width 0
    (the buffer rules ``render`` relies on)."""
    ch, cols = scr.ch, scr.cols
    for i, c in enumerate(ch):
        if c == "":
            if i % cols == 0 or _str_width(ch[i - 1] or " ") != 2:
                return False
        elif not c.isascii():
            w = _str_width(c)
            if w == 0:
                return False
            if w == 2 and (i % cols == cols - 1 or ch[i + 1] != ""):
                return False
    return True


def rand_op(rng, scr):
    """One random drawing call, undone if it broke a wide glyph pair.

    The fuzz checks the emitter, so the buffer it renders must keep the
    buffer's own rules. A call of a kind in ``ROLL_BACK`` that breaks them
    (a primitive fault, see TestKnownWireBugs) is rolled back and counted
    in ``BROKEN_PAIRS``; any other kind that breaks them fails the fuzz."""
    saved = (scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:], bytearray(scr._dirty))
    kind = _rand_op(rng, scr)
    if not wide_pairs_intact(scr):
        if kind not in ROLL_BACK:
            raise WireFuzzFailure("%s broke a wide glyph pair: %r" % (kind, scr.ch))
        scr.ch[:], scr.fg[:], scr.bg[:], scr.at[:] = saved[:4]
        scr._dirty[:] = saved[4]
        BROKEN_PAIRS[0] += 1


BROKEN_PAIRS = [0]
#: Kinds of drawing call whose broken wide pairs are rolled back, until the
#: primitive fault behind them is fixed. Empty since phase D1 fixed the
#: last three ("vline" over a wide glyph, "put_wide" over half of one,
#: "put_mark" at column 0): every call must keep the pairs intact.
ROLL_BACK = set()


def _rand_op(rng, scr):
    """One random drawing call on ``scr``; returns its kind."""
    cols, rows = scr.cols, scr.rows
    x, y = rng.randint(-2, cols), rng.randint(-1, rows)
    fg, bg, at = rng.choice(ROLES), rng.choice(BG_ROLES + ROLES), rng.choice(ATTRS)
    kind = rng.random()
    if kind < 0.30:
        scr.text(x, y, rand_text(rng, rng.randint(1, 14)), fg, bg, at)
        return "text"
    elif kind < 0.45:
        ch = rng.choice(WIDE) if rng.random() < 0.25 else rng.choice(NARROW)
        scr.fill(x, y, rng.randint(1, cols), rng.randint(1, 3), ch, fg, bg, at)
        return "fill"
    elif kind < 0.65:
        g = (rng.choice(WIDE + NARROW) if rng.random() < 0.9 or not _MARKS[0]
             else rng.choice(COMBINED))
        scr.put(x, y, g, fg, bg, at)
        return "put_wide" if g in WIDE else "put"
    elif kind < 0.72:
        scr.box(x, y, rng.randint(2, 12), rng.randint(2, 6), rng.choice(ROLES),
                rng.choice(BG_ROLES), join=rng.random() < 0.3)
        return "box"
    elif kind < 0.80:
        scr.shadow(x, y, rng.randint(2, 10), rng.randint(1, 5))
        return "shadow"
    elif kind < 0.86:
        # a line of a wide glyph, or of a mark with no width, as well
        scr.hline(x, y, rng.randint(1, cols), rng.choice("─=-漢\u0301"), fg, bg)
        return "hline"
    elif kind < 0.90:
        scr.vline(x, y, rng.randint(1, rows), rng.choice("│││中\u0301"), fg, bg)
        return "vline"
    elif kind < 0.95:
        # a combining mark on its own joins the glyph before it
        if _MARKS[0]:
            scr.put(x, y, "́", fg, bg, at)
        return "put_mark"
    elif kind < 0.965:
        # a row of cells with a colour and attribute per column
        s = rand_text(rng, rng.randint(1, 14))
        n = _str_width(s)
        scr.cells(x, y, s, [rng.choice(ROLES) for _ in range(n)],
                  [rng.choice(BG_ROLES) for _ in range(n)],
                  [rng.choice(ATTRS) for _ in range(n)])
        return "cells"
    elif kind < 0.98:
        # a block copied from an off-screen screen
        w, h = rng.randint(1, 8), rng.randint(1, 3)
        src = Screen(w, h)
        for r in range(h):
            src.text(0, r, rand_text(rng, w), rng.choice(ROLES), rng.choice(BG_ROLES),
                     rng.choice(ATTRS))
        scr.blit(x, y, w, h, src.ch, src.fg, src.bg, src.at)
        return "blit"
    else:
        scr.text(x, y, rng.choice(WIDE) * rng.randint(1, 6), fg, bg, at)
        return "text"


def draw_scene(rng, scr, base, n_ops):
    """App-like frame: a background, a fixed set of panels, then changes."""
    scr.fill(0, 0, scr.cols, scr.rows, "·" if base[0] else " ", "desktopFg", base[1])
    prng = random.Random(base[2])                   # the same panels every frame
    for _ in range(base[3]):
        rand_op(prng, scr)
    for _ in range(n_ops):
        rand_op(rng, scr)


class Pictures:
    """The terminal-drawn pictures of one sequence. They have a random
    stream of their own, so the drawing calls of a sequence are the same
    with and without them."""

    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.on = self.rng.random() < PICTURE_SHARE
        self.pics = {}          # name -> [kind, x, y, cols, rows, kitty id, bg role]
        self.n = 0
        self.enabled = True

    def _fits(self, scr, name, x, y, c, r):
        if x < 0 or y < 0 or x + c > scr.cols or y + r > scr.rows:
            return False
        for other, (_k, ox, oy, oc, orr, _g, _b) in self.pics.items():
            if other != name and x < ox + oc and ox < x + c and y < oy + orr and oy < y + r:
                return False
        return True

    def _place(self, scr, name, pic):
        rng = self.rng
        for _ in range(8):
            c, r = rng.randint(1, 4), rng.randint(1, 2)
            x, y = rng.randrange(scr.cols), rng.randrange(scr.rows)
            if self._fits(scr, name, x, y, c, r):
                pic[1:5] = [x, y, c, r]
                self.pics[name] = pic
                return

    def step(self, scr):
        """Before a frame is drawn: a picture comes, moves or goes; now and
        then no picture may be drawn at all (``graphics_enabled``, an
        overlay is up)."""
        if not self.on:
            return
        rng = self.rng
        self.enabled = scr.graphics_enabled = rng.random() > 0.1
        for name in list(self.pics):
            r = rng.random()
            if r < 0.08:
                del self.pics[name]
            elif r < 0.2:
                self._place(scr, name, self.pics[name])
        if len(self.pics) < 2 and rng.random() < 0.5:
            self.n += 1
            self._place(scr, "p%d" % self.n, [rng.choice(("sixel", "sixel", "kitty")),
                                              0, 0, 1, 1, self.n, rng.choice(BG_ROLES)])

    def resized(self, scr):
        for name in list(self.pics):
            if not self._fits(scr, name, *self.pics[name][1:5]):
                del self.pics[name]

    def draw(self, scr):
        """The last drawing of a frame, as ``widgets_image.Image`` does it:
        blanks under the picture, then the picture is asked for. Half the
        time a cell on each side of it changes too, the case in which a
        renderer is tempted to write over the picture's cells."""
        rng = self.rng
        for name, (kind, x, y, c, r, gid, bg) in self.pics.items():
            scr.fill(x, y, c, r, " ", "text", bg)
            if rng.random() < 0.5:
                scr.put(x - 1, y, rng.choice("abXY"), "text", bg)
                scr.put(x + c, y, rng.choice("abXY"), "text", bg)
            if kind == "sixel":
                data = self.sixel_data(name, c, r)
                scr.graphic(name, x, y, c, r, lambda first, d=data: "\x1bP%s\x1b\\" % d,
                            volatile=True)
            else:
                def draw(first, gid=gid, c=c, r=r):
                    put = "\x1b_Ga=p,i=%d,c=%d,r=%d,C=1,q=2\x1b\\" % (gid, c, r)
                    if first:
                        return "\x1b_Ga=t,f=100,i=%d,q=2,m=0;AAAA\x1b\\" % gid + put
                    return put
                scr.graphic(name, x, y, c, r, draw,
                            erase="\x1b_Ga=d,d=i,i=%d,q=2\x1b\\" % gid,
                            forget="\x1b_Ga=d,d=I,i=%d,q=2\x1b\\" % gid)

    @staticmethod
    def sixel_data(name, c, r):
        return 'q"1;1;%d;%d#%s' % (c * 10, r * 20, name)

    def showing(self, kind):
        if not (self.on and self.enabled):
            return []
        return [(name, v) for name, v in self.pics.items() if v[0] == kind]

    def sixels(self):
        """What ``wire_interp.mismatches`` takes as ``sixels``."""
        return [(x, y, c, r, self.sixel_data(name, c, r))
                for name, (_k, x, y, c, r, _g, _b) in self.showing("sixel")]

    def placements(self):
        """What ``Terminal.placements`` must be."""
        return {g: (x, y, c, r) for _n, (_k, x, y, c, r, g, _b) in self.showing("kitty")}


def framed(scr, draw):
    """Draw like ``App._compose``: snapshot, frame mode, settle."""
    ch0, fg0, bg0, at0 = list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)
    d0 = bytearray(scr._dirty)
    scr.begin_frame()
    try:
        draw()
    finally:
        scr.end_frame()
    App._settle_dirty(scr, ch0, fg0, bg0, at0, d0)


def mask_passes(rng, scr):
    """1 to 4 masks whose union is every cell (a reveal effect). Unless
    MASKS_SPLIT_WIDE, a wide glyph's placeholder goes into the same mask as
    the glyph."""
    n_cells = len(scr.ch)
    k = rng.randint(1, 4)
    masks = [bytearray(n_cells) for _ in range(k)]
    last = 0
    for i in range(n_cells):
        if not MASKS_SPLIT_WIDE and scr.ch[i] == "" and i % scr.cols:
            masks[last][i] = 1
            continue
        last = rng.randrange(k)
        masks[last][i] = 1
    return masks


class WireFuzzFailure(AssertionError):
    pass


def run_sequence(k):
    """Run sequence ``k``; raises WireFuzzFailure with the seed and the
    first differing cells on a mismatch (a WireError from the interpreter
    passes through with the seed added)."""
    seed = SEED0 + k
    rng = random.Random(seed)
    mode, switches = config(k)
    cols, rows = rng.randint(4, 30), rng.randint(2, 9)
    scr = Screen(cols, rows)
    for name, value in FIXED.items():
        setattr(scr, name, value)
    scr.color_mode = mode
    for name, value in switches.items():
        setattr(scr, name, value)
    scr.shadow_style = rng.choice(("alpha", "solid"))
    _MARKS[0] = REP_KEEPS_CLUSTERS or not getattr(scr, "use_rep", False)
    term = Terminal(cols, rows)
    pics = Pictures(seed * 31 + 7)
    base = (rng.random() < 0.5, rng.choice(BG_ROLES), rng.randrange(1 << 30), rng.randint(0, 6))
    where = "seed %d (k=%d) mode=%s switches=%r size %dx%d" % (seed, k, mode, switches, cols, rows)
    frames = rng.randint(3, 8)
    for f in range(frames):
        if f and rng.random() < 0.12:
            cols, rows = rng.randint(4, 30), rng.randint(2, 9)
            scr.resize(cols, rows)
            term.resize(cols, rows)
            pics.resized(scr)
            if scr.cursor is not None:      # a redraw parks it inside again
                scr.cursor = (min(scr.cursor[0], cols - 1), min(scr.cursor[1], rows - 1))
        r = rng.random()
        if r < 0.15:
            scr.cursor = None
        elif r < 0.45:
            scr.cursor = (rng.randrange(scr.cols), rng.randrange(scr.rows))
        n_ops = rng.choice((0, 0, 1, 2, 4, 10))
        pics.step(scr)
        if f == 0 or rng.random() < 0.5:
            framed(scr, lambda: (draw_scene(rng, scr, base, n_ops), pics.draw(scr)))
        else:
            for _ in range(n_ops):
                rand_op(rng, scr)
            pics.draw(scr)
        kind = rng.random()
        if pics.on and 0.10 <= kind < 0.18:
            # a mask pass paints the cells it names and no picture (App
            # runs them for the intro and a page change)
            kind = 1.0
        streams = [""]
        try:
            if kind < 0.10:
                streams = [scr.render(PAL, full=True)]
            elif kind < 0.18 and scr._prev is not None:
                streams = [scr.render(PAL, mask=m) for m in mask_passes(rng, scr)]
                scr._dirty = bytearray(len(scr.ch))       # App._settle_intro
                scr._prev = True
            else:
                streams = [scr.render(PAL)]
            for s in streams:
                term.feed(s)
        except AssertionError as e:
            raise WireFuzzFailure("%s frame %d: %s\nstream %r" % (where, f, e, streams[-1][:400]))
        bad = mismatches(term, scr, PAL, sixels=pics.sixels())
        if term.placements != pics.placements():
            raise WireFuzzFailure("%s frame %d: kitty placements %r, should be %r\nlast stream %r"
                                  % (where, f, term.placements, pics.placements(),
                                     streams[-1][:600]))
        if bad:
            raise WireFuzzFailure("%s frame %d: %s\nlast stream %r" % (
                where, f, "; ".join("(%d,%d) %s" % b for b in bad), streams[-1][:600]))
        if term.sync:
            raise WireFuzzFailure("%s frame %d: synchronized output left on" % (where, f))
        if term.cursor_visible != bool(scr._cursor_shown):
            raise WireFuzzFailure("%s frame %d: terminal cursor visible=%s, screen says %s"
                                  % (where, f, term.cursor_visible, scr._cursor_shown))
        if CHECK_CURSOR_POSITION and scr._cursor_shown and scr.cursor is not None:
            if (term.x, term.y) != tuple(scr.cursor):
                raise WireFuzzFailure("%s frame %d: cursor at %r, should be at %r"
                                      % (where, f, (term.x, term.y), scr.cursor))


class TestWireFuzz(unittest.TestCase):
    def test_matrix_covers_every_switch_both_ways(self):
        seen = {}
        for k in range(N_SEQUENCES):
            mode, sw = config(k)
            for name, value in sw.items():
                seen.setdefault((mode, name), set()).add(value)
        for mode in COLOR_MODES:
            for name in SWITCHES:
                self.assertEqual(seen[(mode, name)],
                                 set(SWITCH_VALUES.get(name, (False, True))), (mode, name))

    def test_random_frame_sequences(self):
        for k in range(N_SEQUENCES):
            run_sequence(k)


class TestKnownWireBugs(unittest.TestCase):
    """Real emitter faults the fuzz exposes, kept here until the phase that
    fixes them; each fails today (expectedFailure) and must pass after it.
    A fixed one stays as a plain test."""

    def test_unchanged_frame_leaves_the_hardware_cursor_in_place(self):
        # Up to 2.14 an unchanged frame was "\x1b[H": it moved the visible
        # hardware cursor (parked on a text field's caret) to the top left
        # corner on every idle tick. Fixed by phase B1 (send nothing when
        # nothing changed); the 2.14 wire keeps the old behaviour.
        scr = Screen(10, 3)
        scr.color_mode = "truecolor"
        scr.hardware_cursor = True
        scr.wire = None
        term = Terminal(10, 3)
        scr.fill(0, 0, 10, 3, " ", "text", "winBg")
        scr.cursor = (4, 1)
        term.feed(scr.render(PAL))
        self.assertEqual((term.x, term.y), (4, 1))
        self.assertEqual(scr.render(PAL), "")           # nothing changed
        term.feed(scr.render(PAL))
        self.assertEqual((term.x, term.y), (4, 1))
        scr.wire = "2.14"
        term.feed(scr.render(PAL))
        self.assertEqual((term.x, term.y), (0, 0))

    def test_vline_over_a_wide_glyph_keeps_the_row_aligned(self):
        # Up to phase D1 Screen.vline wrote through Screen._run with a
        # stepped slice, and _run repaired a cut wide glyph only for a
        # contiguous slice: a vertical line over the first half of a wide
        # glyph left its "" placeholder behind, render sent nothing for it,
        # and every glyph after it on that row landed one column to the
        # left. Fuzz seed 20261206 found it. Fixed: each cell of a column
        # repairs what it cuts, as a one-cell text() write does (the other
        # half becomes a blank).
        for x, row in ((0, ["│", " ", "a", "b"]), (1, [" ", "│", "a", "b"])):
            scr = Screen(4, 2)
            scr.color_mode = "truecolor"
            term = Terminal(4, 2)
            scr.text(0, 0, "漢ab", "text", "winBg")
            scr.text(0, 1, "漢ab", "text", "winBg")
            term.feed(scr.render(PAL))
            scr.vline(x, 0, 2, "│", "text", "winBg")
            self.assertEqual(scr.ch[:4], row)
            self.assertEqual(scr.ch[4:], row)
            term.feed(scr.render(PAL))
            self.assertEqual(mismatches(term, scr, PAL), [])
        # the same in frame mode: the buffer is the same, nothing marked
        scr = Screen(4, 1)
        scr.text(0, 0, "漢ab", "text", "winBg")
        scr.render(PAL)
        scr.begin_frame()
        scr.vline(1, 0, 1, "│", "text", "winBg")
        scr.end_frame()
        self.assertEqual(scr.ch, [" ", "│", "a", "b"])
        self.assertEqual(bytes(scr._dirty), bytes(4))

    def test_wide_put_over_half_of_a_wide_glyph(self):
        # Up to phase D1 Screen.put of a wide glyph wrote its two cells with
        # _put1, which did not repair what it cut: over the placeholder of a
        # wide glyph at x-1 that glyph lost its placeholder, and render then
        # advanced two columns for it and drew everything after it one
        # column to the right (the same fault over the first half of a wide
        # glyph at x+1 orphaned that glyph's placeholder). Fuzz seed
        # 20261243 found it. Fixed: the wide path repairs as the narrow path
        # and a two-cell text() write do (the cut half becomes a blank).
        for start, x, row in (("漢abcd", 1, [" ", "字", "", "b", "c", "d"]),
                              ("a漢bcd", 0, ["字", "", " ", "b", "c", "d"])):
            scr = Screen(6, 1)
            scr.color_mode = "truecolor"
            term = Terminal(6, 1)
            scr.text(0, 0, start, "text", "winBg")
            term.feed(scr.render(PAL))
            scr.put(x, 0, "字", "text", "winBg")
            self.assertEqual(scr.ch, row)
            term.feed(scr.render(PAL))
            self.assertEqual(mismatches(term, scr, PAL), [])
            other = Screen(6, 1)                    # the text() equivalent
            other.text(0, 0, start, "text", "winBg")
            other.text(x, 0, "字", "text", "winBg")
            self.assertEqual(other.ch, row)

    def test_lone_combining_mark_at_column_0(self):
        # Up to phase D1 a combining mark with nothing before it (put at
        # x 0, or text whose first code point is a mark: see screen.cells)
        # was stored as a cell of its own. A terminal does not advance over
        # it, so the rest of the run landed one column to the left. Fuzz
        # seed 20261310 found it. Fixed: such a mark takes no column and is
        # dropped, so a text takes display_width(s) columns as it measures
        # (a mark after a glyph still joins that glyph, and put at x > 0
        # still attaches it to the cell before).
        scr = Screen(4, 1)
        scr.color_mode = "truecolor"
        term = Terminal(4, 1)
        scr.text(0, 0, "abcd", "text", "winBg")
        term.feed(scr.render(PAL))
        scr.text(0, 0, "́xy", "text", "winBg")
        self.assertEqual(scr.ch, ["x", "y", "c", "d"])
        term.feed(scr.render(PAL))
        self.assertEqual(mismatches(term, scr, PAL), [])
        scr.text(2, 0, "́z", "text", "winBg")        # not at column 0 either
        self.assertEqual(scr.ch, ["x", "y", "z", "d"])
        scr.put(0, 0, "́", "text", "winBg")          # nothing before it
        self.assertEqual(scr.ch, ["x", "y", "z", "d"])
        scr.put(1, 0, "́", "text", "winBg")          # joins the x
        self.assertEqual(scr.ch, ["x́", "y", "z", "d"])
        term.feed(scr.render(PAL))
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_mask_pass_starting_on_a_placeholder(self):
        # Up to 2.14 render(mask=...) started a run wherever the mask did.
        # A run that started on the "" placeholder of a wide glyph got a CUP
        # to that column, the placeholder sent nothing, and the next glyph
        # was drawn in the placeholder's column: one to the left. A dissolve
        # reveal (App.intro, page_transition) masks cells at random, so it
        # did this over CJK or emoji text. Fuzz seed 20261206 found it.
        # Fixed: a run never starts on a placeholder, it begins at the next
        # cell (the glyph's own cell paints both columns). The 2.14 wire
        # keeps the fault.
        scr = Screen(4, 1)
        scr.color_mode = "truecolor"
        scr.wire = None
        term = Terminal(4, 1)
        scr.text(0, 0, "漢ab", "text", "winBg")
        term.feed(scr.render(PAL, mask=bytearray([1, 0, 0, 0])))
        term.feed(scr.render(PAL, mask=bytearray([0, 1, 1, 1])))
        self.assertEqual(mismatches(term, scr, PAL), [])
        # a pass that holds nothing but a placeholder sends nothing
        self.assertEqual(scr.render(PAL, mask=bytearray([0, 1, 0, 0])), "")
        # and the dirty path: a placeholder that is dirty on its own
        scr.render(PAL)
        scr._dirty[1] = 1
        self.assertEqual(scr.render(PAL), "")
        scr.wire = "2.14"
        old = Terminal(4, 1)
        old.feed(scr.render(PAL, mask=bytearray([1, 0, 0, 0])))
        old.feed(scr.render(PAL, mask=bytearray([0, 1, 1, 1])))
        self.assertNotEqual(mismatches(old, scr, PAL), [])

    def test_rep_keeps_a_combining_mark_with_its_glyph(self):
        # Up to 2.14, with use_rep, _glyphs_rep ran a regex over the joined
        # code points of a run, not over cells: four "X" cells and an "X" +
        # U+0301 cell became "X\x1b[4b" + U+0301, the mark arriving after
        # the CSI with nothing before it in its text. What a terminal does
        # with that differs (attach, drop, or a cell of its own). use_rep
        # is off by default; fuzz seed 20261210 found it. Fixed in phase B5:
        # the fold takes whole cells only, the base of a "base + mark" cell
        # stays out of it. The 2.14 wire keeps the fault.
        scr = Screen(8, 1)
        scr.color_mode = "truecolor"
        scr.wire = None
        scr.use_rep = True
        term = Terminal(8, 1)
        scr.text(0, 0, "XXXXX́Yab", "text", "winBg")
        out = scr.render(PAL)
        term.feed(out)
        self.assertEqual(mismatches(term, scr, PAL), [])
        self.assertNotIn("\x1b[4b", out)                # 4 whole cells: too few to fold
        scr.wire = "2.14"
        self.assertIn("X\x1b[4b́", scr.render(PAL, full=True))


if __name__ == "__main__":
    unittest.main()
