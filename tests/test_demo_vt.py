"""
The demo's model terminal (demo/kit/vt.py): fed what ``Screen.render``
sends, it shows the cells of the screen, and it agrees cell for cell with
the strict model the wire tests use (tests/wire_interp.py), for both wires,
with and without REP, in every colour mode. Fed in pieces of any size it
ends on the same grid. What it does not know it skips and counts, and
nothing makes it raise.

Headless: nothing reaches a terminal.
"""
import os
import random
import re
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

import test_conui_wire_fuzz as fuzz  # noqa: E402
import wire_interp  # noqa: E402
from console_ui import BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import XTERM_256, Screen, segments  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from demo.kit import fx, vt as vt_module  # noqa: E402
from demo.kit.vt import Vt, VtView, split  # noqa: E402

PAL = THEMES["syard"]
WIRES = (None, "2.14")
MODES = ("truecolor", "256", "16")
#: Frame sequences per wire, REP setting and colour mode.
N_SEQUENCES = int(os.environ.get("CONUI_VT_FUZZ_N", "40"))
SEED0 = 20261210
#: The switches of the current wire that the matrix does not name: on and
#: off across the sequences.
SWITCHES = ("carry_sgr", "short_moves", "use_erase", "sync_output")
#: The 2.14 wire with REP sends a combining mark after the REP that folded
#: its base (pinned by test_conui_wire_fuzz.TestKnownWireBugs). The strict
#: model refuses that; this one joins the mark to the last glyph.
MARK_AFTER_REP = re.compile("\x1b\\[\\d*b[\u0300-\u036f]")


def hexed(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def against_strict(vt, term):
    """Up to 5 ``(x, y, reason)`` where ``vt`` and the strict ``Terminal``
    hold different cells. A cell the strict model never painted is a blank
    in the default colours here; one it calls damaged (the other half of a
    wide glyph was written over) is a blank here, in whatever colours."""
    if (vt.cols, vt.rows) != (term.cols, term.rows):
        return [(-1, -1, "size")]
    out = []
    for i, cell in enumerate(term.grid):
        got = (vt.ch[i], vt.fg[i], vt.bg[i], vt.at[i])
        if cell is None:
            want = (" ", None, None, 0)
        elif cell[0] == wire_interp.DAMAGED:
            if got[0] == " ":
                continue
            want = (" ", "any", "any", "any")
        else:
            g, tfg, tbg, tat = cell
            want = (g, None if tfg == wire_interp.DEFAULT_FG else hexed(tfg),
                    None if tbg == wire_interp.DEFAULT_BG else hexed(tbg), tat)
        if got != want:
            out.append((i % vt.cols, i // vt.cols, "%r, strict model %r" % (got, want)))
            if len(out) >= 5:
                break
    return out


def state(vt):
    return (vt.cols, vt.rows, vt.ch, vt.fg, vt.bg, vt.at, vt.cx, vt.cy, vt.wrap, vt.cursor_on,
            vt.sync, vt.pen, vt.unknown, vt.pending)


def pairs_intact(vt):
    """Every wide glyph has its placeholder and every placeholder its glyph."""
    for i, c in enumerate(vt.ch):
        if c == "":
            if i % vt.cols == 0 or segments(vt.ch[i - 1] or " ")[0][1] != 2:
                return False
        elif not c.isascii() and segments(c)[0][1] == 2:
            if i % vt.cols == vt.cols - 1 or vt.ch[i + 1] != "":
                return False
    return True


def heal_placeholders(scr):
    """The 2.14 wire starts a run on a placeholder that is dirty on its own
    and so draws the rest of the run one column to the left (pinned by
    TestKnownWireBugs.test_mask_pass_starting_on_a_placeholder). Not what
    is tested here: such a placeholder takes its glyph into the run."""
    dirty, ch = scr._dirty, scr.ch
    i = dirty.find(1)
    while i >= 0:
        if ch[i] == "" and i:
            dirty[i - 1] = 1
        i = dirty.find(1, i + 1)


def run_sequence(case, wire, use_rep, mode, k):
    """One random frame sequence through ``Screen.render`` and into four
    terminals: the strict one, a ``Vt`` fed frame by frame, one fed a
    character at a time and one fed operation by operation."""
    seed = SEED0 + 1000 * (WIRES.index(wire) * 6 + int(use_rep) * 3 + MODES.index(mode)) + k
    rng = random.Random(seed)
    cols, rows = rng.randint(4, 30), rng.randint(2, 9)
    scr = Screen(cols, rows)
    scr.lean, scr.plain, scr.hardware_cursor, scr.sync_min = True, False, True, 90
    scr.wire, scr.use_rep, scr.color_mode = wire, use_rep, mode
    switches = {name: bool(k >> n & 1) for n, name in enumerate(SWITCHES)}
    for name, value in switches.items():
        setattr(scr, name, value)
    scr.shadow_style = rng.choice(("alpha", "solid"))
    old = wire == "2.14"
    fuzz._MARKS[0] = True
    term = wire_interp.Terminal(cols, rows)
    whole, slow, stepped = Vt(cols, rows), Vt(cols, rows), Vt(cols, rows)
    strict = True
    base = (rng.random() < 0.5, rng.choice(fuzz.BG_ROLES), rng.randrange(1 << 30),
            rng.randint(0, 6))
    where = "seed %d wire=%r rep=%r mode=%s %r %dx%d" % (seed, wire, use_rep, mode, switches,
                                                        cols, rows)
    for f in range(rng.randint(3, 8)):
        if f and rng.random() < 0.12:
            cols, rows = rng.randint(4, 30), rng.randint(2, 9)
            scr.resize(cols, rows)
            term.resize(cols, rows)
            for v in (whole, slow, stepped):
                v.resize(cols, rows)
            if scr.cursor is not None:
                scr.cursor = (min(scr.cursor[0], cols - 1), min(scr.cursor[1], rows - 1))
        r = rng.random()
        if r < 0.15:
            scr.cursor = None
        elif r < 0.45:
            scr.cursor = (rng.randrange(scr.cols), rng.randrange(scr.rows))
        n_ops = rng.choice((0, 0, 1, 2, 4, 10))
        if f == 0 or rng.random() < 0.5:
            fuzz.framed(scr, lambda: fuzz.draw_scene(rng, scr, base, n_ops))
        else:
            for _ in range(n_ops):
                fuzz.rand_op(rng, scr)
        if old:
            heal_placeholders(scr)
        kind = rng.random()
        if kind < 0.10:
            streams = [scr.render(PAL, full=True)]
        elif kind < 0.18 and scr._prev is not None and not old:
            streams = [scr.render(PAL, mask=m) for m in fuzz.mask_passes(rng, scr)]
            scr._dirty = bytearray(len(scr.ch))
            scr._prev = True
        else:
            streams = [scr.render(PAL)]
        at = "%s frame %d" % (where, f)
        for s in streams:
            if strict and old and use_rep and MARK_AFTER_REP.search(s):
                strict = False              # the strict model refuses this stream
            if strict:
                term.feed(s)
            whole.feed(s)
            for c in s:
                slow.feed(c)
            ops = split(s)
            case.assertEqual("".join(ops), s, at)
            for op in ops:
                stepped.feed(op)
        last = streams[-1][-300:]
        case.assertEqual(whole.mismatches(scr, PAL), [], "%s\n%r" % (at, last))
        if strict:
            case.assertEqual(wire_interp.mismatches(term, scr, PAL), [], at)
            case.assertEqual(against_strict(whole, term), [], "%s\n%r" % (at, last))
            case.assertEqual((whole.cx, whole.cy), (term.x, term.y), at)
            case.assertEqual(whole.wrap, term.wrap_pending, at)
            case.assertEqual(whole.cursor_on, term.cursor_visible, at)
            case.assertEqual(whole.sync, term.sync, at)
        case.assertEqual(state(slow), state(whole), at)
        case.assertEqual(state(stepped), state(whole), at)
        case.assertEqual(whole.unknown, 0, at)
        case.assertEqual(whole.pending, "", at)
        case.assertTrue(pairs_intact(whole), at)
        case.assertEqual(whole.cursor_on, bool(scr._cursor_shown), at)
        if scr._cursor_shown and scr.cursor is not None and not old:
            # (the 2.14 wire homes the cursor in a frame that changed nothing)
            case.assertEqual((whole.cx, whole.cy), tuple(scr.cursor), at)
    return strict


# --------------------------------------------------------------------------- #
class FuzzTests(unittest.TestCase):
    """Random frame sequences, with the helpers of the wire fuzz."""

    def tearDown(self):
        fuzz._MARKS[0] = True

    def test_the_vt_equals_the_screen_and_the_strict_terminal(self):
        refused = 0
        for wire in WIRES:
            for use_rep in (False, True):
                for mode in MODES:
                    with self.subTest(wire=wire, use_rep=use_rep, mode=mode):
                        for k in range(N_SEQUENCES):
                            if not run_sequence(self, wire, use_rep, mode, k):
                                self.assertEqual((wire, use_rep), ("2.14", True))
                                refused += 1
        # the strict model sat out only a few sequences of the old wire with REP
        self.assertLess(refused, N_SEQUENCES)

    def test_the_basic_colours_are_the_emitters(self):
        self.assertEqual(XTERM_256[:16], wire_interp._ANSI16_RGB)
        self.assertEqual(wire_interp.XTERM_256, XTERM_256)
        for mode in MODES:
            scr = Screen(18, 2)
            scr.color_mode, scr.wire, scr.plain = mode, None, False
            roles = fuzz.ROLES
            scr.cells(0, 0, "x" * 18, roles, roles[::-1])
            scr.cells(0, 1, "y" * 18, roles[::-1], roles)
            v = Vt(18, 2)
            v.feed(scr.render(PAL))
            q = wire_interp.quantiser(mode)
            for i in range(36):
                self.assertEqual(v.fg[i], hexed(q(PAL, scr.fg[i])), (mode, i))
                self.assertEqual(v.bg[i], hexed(q(PAL, scr.bg[i])), (mode, i))


# --------------------------------------------------------------------------- #
class SequenceTests(unittest.TestCase):
    def cell(self, v, x, y=0):
        i = y * v.cols + x
        return v.ch[i], v.fg[i], v.bg[i], v.at[i]

    def test_a_fresh_terminal(self):
        v = Vt(6, 2)
        self.assertEqual((v.cols, v.rows, len(v.ch)), (6, 2, 12))
        self.assertEqual(set(v.ch), {" "})
        self.assertEqual(set(v.fg) | set(v.bg), {None})
        self.assertEqual(set(v.at), {0})
        self.assertEqual((v.cx, v.cy, v.wrap, v.cursor_on, v.sync, v.unknown), (0, 0, False, False,
                                                                               False, 0))
        self.assertEqual(v.last, [])
        self.assertEqual(v.pending, "")
        self.assertEqual((Vt(0, -3).cols, Vt(0, -3).rows), (1, 1))

    def test_cursor_moves(self):
        v = Vt(10, 5)
        for seq, want in (("\x1b[3;4H", (3, 2)), ("\x1b[2C", (5, 2)), ("\x1b[C", (6, 2)),
                          ("\x1b[4D", (2, 2)), ("\x1b[D", (1, 2)), ("\x1b[7G", (6, 2)),
                          ("\x1b[G", (0, 2)), ("\x1b[5d", (0, 4)), ("\x1b[d", (0, 0)),
                          ("\x1b[4H", (0, 3)), ("\x1b[H", (0, 0)), ("\x1b[2;9H\r", (0, 1)),
                          ("\x1b[;3H", (2, 0)), ("ab\n", (4, 1)), ("\x1b[0C", (5, 1))):
            v.feed(seq)
            self.assertEqual((v.cx, v.cy), want, repr(seq))

    def test_moves_stop_at_the_edges(self):
        v = Vt(10, 5)
        for seq, want in (("\x1b[99;99H", (9, 4)), ("\x1b[99D", (0, 4)), ("\x1b[99C", (9, 4)),
                          ("\x1b[99G", (9, 4)), ("\x1b[99d", (9, 4)), ("\x1b[0;0H", (0, 0)),
                          ("\x1b[D", (0, 0)), ("\b", (0, 0)), ("\t", (8, 0)), ("\t", (9, 0))):
            v.feed(seq)
            self.assertEqual((v.cx, v.cy), want, repr(seq))
        self.assertEqual(v.unknown, 0)

    def test_text_colours_and_attributes(self):
        v = Vt(12, 2)
        v.feed("\x1b[0;38;2;1;2;3;48;2;4;5;6mab\x1b[1;4mc\x1b[22md\x1b[0me")
        self.assertEqual(self.cell(v, 0), ("a", "#010203", "#040506", 0))
        self.assertEqual(self.cell(v, 2), ("c", "#010203", "#040506", BOLD | UNDERLINE))
        self.assertEqual(self.cell(v, 3), ("d", "#010203", "#040506", UNDERLINE))
        self.assertEqual(self.cell(v, 4), ("e", None, None, 0))
        self.assertEqual(v.pen, (None, None, 0))
        self.assertEqual((v.cx, v.cy), (5, 0))

    def test_every_sgr_the_emitter_sends(self):
        v = Vt(4, 1)
        on = {1: BOLD, 2: DIM, 3: ITALIC, 4: UNDERLINE, 5: BLINK, 7: REVERSE, 9: STRIKE}
        off = {22: BOLD | DIM, 23: ITALIC, 24: UNDERLINE, 25: BLINK, 27: REVERSE, 29: STRIKE}
        for p, bit in on.items():
            v.feed("\x1b[0;%dm" % p)
            self.assertEqual(v.pen, (None, None, bit), p)
        every = BOLD | DIM | ITALIC | UNDERLINE | BLINK | REVERSE | STRIKE
        for p, bits in off.items():
            v.feed("\x1b[1;2;3;4;5;7;9m\x1b[%dm" % p)
            self.assertEqual(v.pen[2], every & ~bits, p)
        v.feed("\x1b[m")
        self.assertEqual(v.pen, (None, None, 0))
        for n in range(8):
            v.feed("\x1b[%d;%dm" % (30 + n, 40 + n))
            self.assertEqual(v.pen[:2], (hexed(XTERM_256[n]),) * 2)
            v.feed("\x1b[%d;%dm" % (90 + n, 100 + n))
            self.assertEqual(v.pen[:2], (hexed(XTERM_256[8 + n]),) * 2)
        for n in (0, 15, 16, 100, 231, 232, 255):
            v.feed("\x1b[38;5;%dm\x1b[48;5;%dm" % (n, 255 - n))
            self.assertEqual(v.pen[:2], (hexed(XTERM_256[n]), hexed(XTERM_256[255 - n])))
        v.feed("\x1b[38;2;255;128;0;48;2;0;0;0;1m")
        self.assertEqual(v.pen, ("#ff8000", "#000000", BOLD))
        v.feed("\x1b[39m")
        self.assertEqual(v.pen, (None, "#000000", BOLD))
        v.feed("\x1b[49;22m")
        self.assertEqual(v.pen, (None, None, 0))
        self.assertEqual(v.unknown, 0)

    def test_erase(self):
        v = Vt(10, 2)
        v.feed("\x1b[38;2;9;9;9m0123456789\x1b[2;1Habcdefghij")
        v.feed("\x1b[48;2;1;1;1m\x1b[1;3H\x1b[3X")
        self.assertEqual("".join(v.ch[:10]), "01   56789")
        self.assertEqual(self.cell(v, 3), (" ", "#090909", "#010101", 0))
        self.assertEqual((v.cx, v.cy), (2, 0))                # an erase does not move
        v.feed("\x1b[1;8H\x1b[K")
        self.assertEqual("".join(v.ch[:10]), "01   56   ")
        v.feed("\x1b[2;4H\x1b[1K")
        self.assertEqual("".join(v.ch[10:]), "    efghij")
        v.feed("\x1b[2K")
        self.assertEqual("".join(v.ch[10:]), " " * 10)
        v.feed("\x1b[1;9H\x1b[99X")
        self.assertEqual("".join(v.ch[:10]), "01   56   ")
        self.assertEqual(v.unknown, 0)
        v.feed("\x1b[3K")
        self.assertEqual(v.unknown, 1)

    def test_rep(self):
        v = Vt(10, 2)
        v.feed("\x1b[b")                                    # nothing to repeat
        self.assertEqual(set(v.ch), {" "})
        v.feed("\x1b[38;2;1;1;1mx\x1b[38;2;2;2;2m\x1b[4b")
        self.assertEqual("".join(v.ch[:6]), "xxxxx ")
        self.assertEqual((v.fg[0], v.fg[1], v.fg[4]), ("#010101", "#020202", "#020202"))
        v.feed("\x1b[2;1H─\x1b[3b漢\x1b[b")
        self.assertEqual(v.ch[10:18], ["─", "─", "─", "─", "漢", "", "漢", ""])
        v.feed("\x1b[1;1H\x1b[999999999bz")                 # more than the screen holds
        self.assertEqual(v.unknown, 0)

    def test_wide_glyphs_and_what_is_left_of_a_cut_one(self):
        v = Vt(8, 1)
        v.feed("漢字ab")
        self.assertEqual(v.ch, ["漢", "", "字", "", "a", "b", " ", " "])
        self.assertEqual(v.cx, 6)
        v.feed("\x1b[1;2Hx")                                # over the second half
        self.assertEqual(v.ch[:4], [" ", "x", "字", ""])
        v.feed("\x1b[1;3Hy")                                # over the first half
        self.assertEqual(v.ch[:4], [" ", "x", "y", " "])
        v.feed("\x1b[1;1H中\x1b[1;2H中")                     # a wide one over a wide one
        self.assertEqual(v.ch[:4], [" ", "中", "", " "])
        v.feed("\x1b[1;1H字字\x1b[1;2H\x1b[2X")               # an erase through two
        self.assertEqual(v.ch[:4], [" ", " ", " ", " "])
        self.assertTrue(pairs_intact(v))

    def test_marks_and_selectors_join_the_glyph_before_them(self):
        v = Vt(12, 1)
        v.feed("e\u0301x\u0301\u0302")
        self.assertEqual(v.ch[:3], ["e\u0301", "x\u0301\u0302", " "])
        self.assertEqual(v.cx, 2)
        v.feed("\u2764\ufe0f")                              # a selector makes it wide
        self.assertEqual(v.ch[2:5], ["\u2764\ufe0f", "", " "])
        self.assertEqual(v.cx, 4)
        v.feed("\U0001f1fa\U0001f1f8")                      # two indicators, one flag
        self.assertEqual(v.ch[4:7], ["\U0001f1fa\U0001f1f8", "", " "])
        v.feed("\U0001f469\u200d\U0001f4bb")                # joined by a ZWJ
        self.assertEqual(v.ch[6:9], ["\U0001f469\u200d\U0001f4bb", "", " "])
        v.feed("\U0001f44d\U0001f3fd")                      # a skin tone
        self.assertEqual(v.ch[8:11], ["\U0001f44d\U0001f3fd", "", " "])
        self.assertEqual(v.cx, 10)
        self.assertTrue(pairs_intact(v))
        # a mark with nothing before it takes no cell
        w = Vt(4, 1)
        w.feed("\u0301a")
        self.assertEqual(w.ch, ["a", " ", " ", " "])
        w.feed("\x1b[1;1H\u0301")                           # nor after a cursor move
        self.assertEqual(w.ch, ["a", " ", " ", " "])
        # a selector cannot widen a glyph in the last column: it is left out
        w.feed("\x1b[1;4H\u2764\ufe0f")
        self.assertEqual((w.ch, w.cx, w.wrap), (["a", " ", " ", "\u2764"], 3, True))
        w.feed("\x1b[1;1H\u6f22\ufe0e")                     # and one can make it narrow
        self.assertEqual((w.ch, w.cx), (["\u6f22\ufe0e", " ", " ", "\u2764"], 1))

    def test_a_joiner_that_arrives_later_still_joins(self):
        for text in ("e\u0301", "\u2764\ufe0f", "\U0001f1fa\U0001f1f8", "\U0001f44d\U0001f3fd",
                     "\U0001f469\u200d\U0001f4bb", "漢\ufe0e", "ab\u200dc", "\u0301\u0302x",
                     "\U0001f3fd\u200dAb", "\U0001f1fa\U0001f1f8\U0001f1fa", "x\u2764\ufe0f\u0301"):
            for width in (1, 2, 3, 9):
                for lead in ("", "\x1b[38;2;1;2;3m.", "\x1b[1;%dH" % width):
                    whole, slow = Vt(width, 3), Vt(width, 3)
                    whole.feed(lead + text + "\x1b[7mz")
                    for c in lead + text + "\x1b[7mz":
                        slow.feed(c)
                    self.assertEqual(state(slow), state(whole), (text, width, lead))
                    self.assertTrue(pairs_intact(whole), (text, width, lead))

    def test_a_sequence_cut_anywhere_waits_for_its_end(self):
        stream = ("\x1b[2;3H\x1b[0;38;2;10;20;30;48;5;17mAb\x1b[?25h\x1b]0;title\x07"
                  "\x1b[3X\x1b[?2026h\x1bP1;2q#0~~\x1b\\\x1b[4bz\x1b[?2026l\r\n\x1b[Kq")
        whole = Vt(12, 4)
        whole.feed(stream)
        self.assertEqual(whole.unknown, 2)
        for cut in range(1, len(stream)):
            v = Vt(12, 4)
            v.feed(stream[:cut])
            v.feed(stream[cut:])
            self.assertEqual(state(v), state(whole), cut)
        v = Vt(12, 4)
        v.feed("\x1b[2;")
        self.assertEqual(v.pending, "\x1b[2;")
        self.assertEqual((v.cx, v.cy), (0, 0))
        v.feed("3H")
        self.assertEqual((v.cx, v.cy, v.pending), (2, 1, ""))
        v.feed("\x1b")
        self.assertEqual(v.pending, "\x1b")
        v.feed("]0;a title")
        self.assertEqual(v.pending, "OSC")
        v.feed(" that goes on\x1b")
        v.feed("\\x")
        self.assertEqual((v.pending, v.unknown, v.ch[v.cols + 2]), ("", 1, "x"))

    def test_what_it_does_not_know_changes_no_cell_and_is_counted(self):
        unknown = {
            "an OSC title, ended by BEL": "\x1b]0;consoleUI demo\x07",
            "an OSC title, ended by ST": "\x1b]2;consoleUI demo\x1b\\",
            "a kitty picture": "\x1b_Ga=T,f=100,i=7,q=2,m=0;iVBORw0KGgo=\x1b\\",
            "a sixel picture": '\x1bP0;1;0q"1;1;20;12#0;2;0;0;0#0~~@@vv@@~~$-\x1b\\',
            "the alternate screen": "\x1b[?1049h",
            "erase display": "\x1b[2J",
            "a mouse mode and a cursor shape": "\x1b[?1000h",
            "a CSI with an intermediate byte": "\x1b[2 q",
            "save cursor": "\x1b7",
            "a charset": "\x1b(B",
            "a control character": "\x00",
            "a C1 control": "\x9b",
            "a privacy message": "\x1b^secret\x1b\\",
        }
        for name, seq in unknown.items():
            for by_char in (False, True):
                with self.subTest(what=name, by_char=by_char):
                    v = Vt(10, 3)
                    v.feed("\x1b[2;2H\x1b[38;2;1;2;3mab")
                    before = state(v)
                    last = v.last
                    for piece in (seq if by_char else [seq]):
                        v.feed(piece)
                    self.assertEqual(v.unknown, 1)
                    self.assertEqual(state(v)[:12], before[:12])
                    self.assertEqual(v.pending, "")
                    self.assertEqual(v.last[:-1], last)
                    self.assertTrue(v.last[-1].startswith("? "), v.last)
                    v.feed("c")                             # and it goes on where it was
                    self.assertEqual("".join(v.ch[11:14]), "abc")
                    self.assertEqual(v.fg[13], "#010203")

    def test_a_string_ends_at_the_next_escape_too(self):
        v = Vt(10, 1)
        v.feed("\x1b]0;never closed\x1b[1;4Hx")
        self.assertEqual((v.unknown, v.ch[3], v.pending), (1, "x", ""))
        v.feed("\x1bPq~~~\x18y")                            # CAN ends it
        self.assertEqual((v.unknown, v.ch[4]), (2, "y"))
        v.feed("\x1b_G" + "A" * 5000)
        self.assertEqual(v.pending, "APC")
        v.feed("B" * 5000)
        self.assertEqual(v.pending, "APC")
        v.feed("\x1b\\z")
        self.assertEqual((v.unknown, v.ch[5], v.pending), (3, "z", ""))

    def test_an_sgr_parameter_it_does_not_know_is_left_out(self):
        v = Vt(4, 1)
        v.feed("\x1b[1;58;4m")
        self.assertEqual((v.pen, v.unknown), ((None, None, BOLD | UNDERLINE), 1))
        v.feed("\x1b[38;2;300;0;0;7m")                      # a colour out of range
        self.assertEqual((v.pen, v.unknown), ((None, None, BOLD | UNDERLINE | REVERSE), 2))
        v.feed("\x1b[0;38;5m")                              # cut short
        self.assertEqual((v.pen, v.unknown), ((None, None, 0), 3))
        v.feed("\x1b[38:2::1:2:3m")                         # the colon form
        self.assertEqual((v.pen, v.unknown), ((None, None, 0), 4))
        v.feed("\x1b[>4;2m")
        self.assertEqual((v.pen, v.unknown), ((None, None, 0), 5))

    def test_wrap_and_scroll(self):
        v = Vt(4, 2)
        v.feed("abcd")
        self.assertEqual((v.cx, v.cy, v.wrap), (3, 0, True))
        v.feed("e")
        self.assertEqual(("".join(v.ch), v.cx, v.cy, v.wrap), ("abcde   ", 1, 1, False))
        v.feed("fg漢")                                       # the wide glyph wraps whole
        self.assertEqual(v.ch, ["e", "f", "g", " ", "漢", "", " ", " "])
        v.feed("\x1b[48;2;1;1;1m\n")
        self.assertEqual(v.ch, ["漢", "", " ", " ", " ", " ", " ", " "])
        self.assertEqual(v.bg[4:], ["#010101"] * 4)
        self.assertEqual((v.cx, v.cy), (2, 1))
        v.feed("\x1b[1;1H0123456789")
        self.assertEqual("".join(v.ch), "456789  ")
        one = Vt(1, 1)
        one.feed("ab漢c\x1b[5b\n\x1b[K")
        self.assertEqual(one.ch, [" "])

    def test_cursor_and_synchronized_output(self):
        v = Vt(4, 1)
        v.feed("\x1b[?25h")
        self.assertTrue(v.cursor_on)
        v.feed("\x1b[?2026h")
        self.assertTrue(v.sync)
        v.feed("\x1b[?2026l\x1b[?25l")
        self.assertEqual((v.cursor_on, v.sync, v.unknown), (False, False, 0))
        v.feed("\x1b[?25;2026h")
        self.assertEqual((v.cursor_on, v.sync, v.unknown), (True, True, 0))
        v.feed("\x1b[?25;7l")
        self.assertEqual((v.cursor_on, v.sync, v.unknown), (False, True, 1))
        v.feed("\x1b[?25$p")
        self.assertEqual(v.unknown, 2)

    def test_last_names_the_operations(self):
        v = Vt(40, 12)
        v.feed("\x1b[12;40H\x1b[0;38;2;1;2;3mSaved\x1b[9X\x1b[K\x1b[3C\x1b[D\x1b[2G\x1b[4d")
        self.assertEqual(v.last, ["CUP 12;40", "SGR 0;38;2;1;2;3", '"Saved"', "ECH 9", "EL 0",
                                  "CUF 3", "CUB 1", "CHA 2"][-vt_module.LAST + 1:] + ["VPA 4"])
        self.assertEqual(len(v.last), vt_module.LAST)
        v.feed("\r\nx\x1b[5b\x1b[?25h\x1b[?2026l\x1b]0;t\x07\x1b[m")
        self.assertEqual(v.last, ["VPA 4", "CR", "LF", '"x"', "REP 5", "cursor on", "sync off",
                                  "? OSC"][-vt_module.LAST + 1:] + ["SGR 0"])
        v.feed("\x1b[1;1H")
        for c in "one glyph at a time":
            v.feed(c)                                       # one entry for the stretch
        self.assertEqual(v.last[-2:], ["CUP 1;1", '"one glyph at a time"'])
        v.feed("\x1b[2;1H" + "x" * 60)
        self.assertEqual(v.last[-1], '"…' + "x" * (vt_module.LAST_TEXT - 1) + '"')

    def test_reset(self):
        v = Vt(6, 2)
        v.feed("\x1b[?25h\x1b[?2026h\x1b[1;7;38;2;1;1;1mab\x1b[5n\x1b[3")
        self.assertNotEqual(state(v), state(Vt(6, 2)))
        v.reset()
        self.assertEqual(state(v), state(Vt(6, 2)))
        self.assertEqual(v.last, [])
        v.feed("x")
        self.assertEqual(v.ch[0], "x")

    def test_resize(self):
        v = Vt(6, 3)
        v.feed("\x1b[38;2;1;1;1mabcdef\x1b[2;1H12漢字\x1b[3;1Hxyz\x1b[3;6H")
        v.resize(5, 2)
        self.assertEqual((v.cols, v.rows, len(v.ch), len(v.at)), (5, 2, 10, 10))
        self.assertEqual(v.ch, ["a", "b", "c", "d", "e", "1", "2", "漢", "", " "])
        self.assertEqual((v.cx, v.cy), (4, 1))
        self.assertTrue(pairs_intact(v))                    # the cut wide glyph is a blank
        v.resize(8, 4)
        self.assertEqual("".join(v.ch[:8]), "abcde   ")
        self.assertEqual(v.ch[8:16], ["1", "2", "漢", "", " ", " ", " ", " "])
        self.assertEqual(set(v.ch[16:]), {" "})
        self.assertEqual(v.fg[0], "#010101")
        self.assertEqual(set(v.fg[16:]) | set(v.bg[16:]), {None})
        v.resize(8, 4)                                      # the same size: nothing
        self.assertEqual("".join(v.ch[:8]), "abcde   ")
        v.resize(0, 0)
        self.assertEqual((v.cols, v.rows, v.ch), (1, 1, ["a"]))

    def test_nothing_makes_it_raise(self):
        rng = random.Random(7)
        alphabet = ["\x1b", "[", "]", "?", ";", ":", "0", "1", "2", "5", "9", "38", "48", "H", "m",
                    "K", "X", "b", "C", "D", "G", "d", "h", "l", "P", "_", "^", "\\", "\x07",
                    "\r", "\n", "\b", "\t", "\x00", "\x18", "\x7f", "\x9b", " ", "a", "Z", "漢",
                    "\u0301", "\u200d", "\ufe0f", "\ufe0e", "\U0001f1fa", "\U0001f3fd",
                    "\U0001f600", "\u2764", "é", "$", "q", "999999"]
        for n in range(300):
            cols, rows = rng.randint(1, 12), rng.randint(1, 5)
            whole, slow = Vt(cols, rows), Vt(cols, rows)
            stream = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 120)))
            whole.feed(stream)
            for c in stream:
                slow.feed(c)
            ops = split(stream)
            self.assertEqual("".join(ops), stream, n)
            stepped = Vt(cols, rows)
            for op in ops:
                stepped.feed(op)
            for v in (whole, slow, stepped):
                self.assertEqual(len(v.ch), cols * rows, n)
                self.assertEqual((len(v.fg), len(v.bg), len(v.at)), (cols * rows,) * 3, n)
                self.assertTrue(0 <= v.cx < cols and 0 <= v.cy < rows, n)
                self.assertTrue(pairs_intact(v), (n, stream))
                self.assertEqual(len(v.last) <= vt_module.LAST, True)
            self.assertEqual(state(slow), state(whole), (n, stream))
            self.assertEqual(state(stepped), state(whole), (n, stream))


class SplitTests(unittest.TestCase):
    def test_one_sequence_or_one_glyph_a_piece(self):
        stream = ("\x1b[2;3H\x1b[0;38;2;1;2;3mSa漢e\u0301\u2764\ufe0f\x1b[3X\r\n"
                  "\x1b]0;t\x07\x1b[?25h\U0001f469\u200d\U0001f4bbz")
        self.assertEqual(split(stream), [
            "\x1b[2;3H", "\x1b[0;38;2;1;2;3m", "S", "a", "漢", "e\u0301", "\u2764\ufe0f",
            "\x1b[3X", "\r", "\n", "\x1b]0;t\x07", "\x1b[?25h", "\U0001f469\u200d\U0001f4bb", "z"])
        self.assertEqual(split(""), [])
        self.assertEqual(split("abc"), ["a", "b", "c"])

    def test_the_pieces_are_the_stream(self):
        for stream in ("\x1b[1;1Hab\x1b[", "\x1b", "x\x1b]0;open", "\u200dab", "\ufe0f",
                       "\x1b[1\x1b[2Hq", "\x1b$\x00", "a\x1bP1q\x1b"):
            self.assertEqual("".join(split(stream)), stream, repr(stream))
        self.assertEqual(split("ab\x1b[12")[-1], "\x1b[12")     # the unfinished end
        self.assertEqual(split("\x1b[1\x1b[2H"), ["\x1b[1", "\x1b[2H"])

    def test_bytes_can_be_counted_by_piece(self):
        scr = Screen(30, 4)
        scr.color_mode, scr.wire, scr.plain = "truecolor", None, False
        scr.fill(0, 0, 30, 4, "·", "desktopFg", "desktopBg")
        scr.text(2, 1, "Saved 漢字 é", "accent", "winBg2", BOLD)
        out = scr.render(PAL)
        ops = split(out)
        self.assertEqual(sum(len(op.encode("utf-8")) for op in ops), len(out.encode("utf-8")))
        v = Vt(30, 4)
        painted = []
        for op in ops:
            v.feed(op)
            painted.append(sum(1 for c in v.ch if c != " "))
        self.assertEqual(painted, sorted(painted))          # it fills up as it is fed
        self.assertEqual(v.mismatches(scr, PAL), [])


# --------------------------------------------------------------------------- #
class MismatchTests(unittest.TestCase):
    def setUp(self):
        self.scr = scr = Screen(10, 3)
        scr.color_mode, scr.wire, scr.plain = "truecolor", None, False
        scr.fill(0, 0, 10, 3, " ", "text", "winBg")
        scr.text(1, 1, "ab漢", "accent", "winBg2", BOLD)
        self.vt = Vt(10, 3)
        self.vt.feed(scr.render(PAL))

    def test_a_terminal_that_shows_the_screen(self):
        self.assertEqual(self.vt.mismatches(self.scr, PAL), [])
        self.assertEqual(self.vt.mismatches(fx.Frame.grab(self.scr), PAL), [])
        frame = fx.Frame.grab(self.vt)                      # a Vt can be grabbed as well
        self.assertEqual((frame.cols, frame.rows, frame.ch), (10, 3, self.vt.ch))

    def test_what_a_person_would_see_is_reported(self):
        scr, v = self.scr, self.vt
        i = 1 * 10 + 1
        for name, change, word in (
                ("glyph", lambda: v.ch.__setitem__(i, "x"), "glyph"),
                ("background", lambda: v.bg.__setitem__(i, "#000001"), "bg"),
                ("foreground", lambda: v.fg.__setitem__(i, "#000001"), "fg"),
                ("attributes", lambda: v.at.__setitem__(i, 0), "attributes"),
                ("default background", lambda: v.bg.__setitem__(0, None), "bg")):
            with self.subTest(what=name):
                keep = (v.ch[:], v.fg[:], v.bg[:], v.at[:])
                change()
                got = v.mismatches(scr, PAL)
                self.assertEqual(len(got), 1)
                self.assertIn(word, got[0][2])
                self.assertEqual(got[0][:2], (0, 0) if name.startswith("default") else (1, 1))
                v.ch[:], v.fg[:], v.bg[:], v.at[:] = keep

    def test_what_nobody_sees_is_not(self):
        scr, v = self.scr, self.vt
        v.fg[0] = "#123456"                                 # the ink of a blank
        v.at[0] = BOLD
        v.fg[14], v.bg[14], v.at[14] = None, None, 0        # the second cell of the wide glyph
        self.assertEqual(v.mismatches(scr, PAL), [])
        v.at[0] = UNDERLINE                                 # a blank with a line under it shows
        self.assertEqual(len(v.mismatches(scr, PAL)), 1)

    def test_limit_size_and_colour_mode(self):
        scr, v = self.scr, self.vt
        other = Vt(10, 3)
        self.assertEqual(len(other.mismatches(scr, PAL)), 5)
        self.assertEqual(len(other.mismatches(scr, PAL, limit=30)), 30)
        self.assertEqual(Vt(9, 3).mismatches(scr, PAL)[0][:2], (-1, -1))
        for mode in ("256", "16"):
            self.assertNotEqual(v.mismatches(scr, PAL, color_mode=mode), [])
            scr.color_mode = mode
            w = Vt(10, 3)
            w.feed(scr.render(PAL, full=True))
            self.assertEqual(w.mismatches(scr, PAL), [])
            self.assertNotEqual(w.mismatches(scr, PAL, color_mode="truecolor"), [])


# --------------------------------------------------------------------------- #
class ViewTests(unittest.TestCase):
    def sample(self, cols=12, rows=4):
        v = Vt(cols, rows)
        v.feed("\x1b[1;1H\x1b[0;38;2;1;2;3;48;2;4;5;6;1mab漢\x1b[0mcd\x1b[2;1Hsecond\x1b[%d;%dH#"
               % (rows, cols))
        v.feed("\x1b[1;2H")
        return v

    def draw(self, view, cols=20, rows=8):
        scr = Screen(cols, rows)
        scr.fill(0, 0, cols, rows, ".", "label", "desktopBg")
        view.draw(scr, PAL, None, False)
        return scr

    def test_one_cell_per_cell(self):
        v = self.sample()
        view = VtView(3, 2, 12, 4, v)
        self.assertFalse(view.focusable)
        self.assertIs(view.vt, v)
        scr = self.draw(view)
        for y in range(4):
            a = (2 + y) * 20 + 3
            self.assertEqual(scr.ch[a:a + 12], v.ch[y * 12:(y + 1) * 12], y)
            self.assertEqual(scr.at[a:a + 12], v.at[y * 12:(y + 1) * 12], y)
        a = 2 * 20 + 3
        self.assertEqual((scr.fg[a], scr.bg[a]), ("#010203", "#040506"))
        self.assertEqual((scr.fg[a + 4], scr.bg[a + 4]), ("text", "winBg"))   # the defaults
        # nothing outside the rect
        for i, c in enumerate(scr.ch):
            x, y = i % 20, i // 20
            if not (3 <= x < 15 and 2 <= y < 6):
                self.assertEqual((c, scr.bg[i]), (".", "desktopBg"), (x, y))

    def test_the_default_colours_are_the_views(self):
        view = VtView(0, 0, 12, 4, self.sample(), fg="accent", bg="winBg2")
        scr = self.draw(view)
        self.assertEqual((scr.fg[4], scr.bg[4]), ("accent", "winBg2"))
        self.assertEqual((scr.fg[0], scr.bg[0]), ("#010203", "#040506"))

    def test_the_cursor_cell_in_reverse(self):
        v = self.sample()
        self.assertEqual((v.cx, v.cy, v.cursor_on), (1, 0, False))
        for show, on, want in ((False, True, False), (True, False, True), ("auto", False, False),
                               ("auto", True, True)):
            v.cursor_on = on
            scr = self.draw(VtView(3, 2, 12, 4, v, show_cursor=show))
            a = 2 * 20 + 3
            self.assertEqual(scr.at[a + 1], BOLD | REVERSE if want else BOLD, (show, on))
            self.assertEqual(scr.at[a], BOLD)
            self.assertEqual(scr.ch[a + 1], "b")
        v.feed("\x1b[1;4H")                                 # on the second cell of the wide glyph
        scr = self.draw(VtView(3, 2, 12, 4, v, show_cursor=True))
        a = 2 * 20 + 3
        self.assertEqual(scr.ch[a + 2:a + 4], ["漢", ""])
        self.assertEqual(scr.at[a + 2:a + 4], [BOLD | REVERSE] * 2)
        v.feed("\x1b[4;12H")                                # the last cell, off a small view
        scr = self.draw(VtView(3, 2, 6, 2, v, show_cursor=True))
        self.assertEqual(scr.ch.count("#"), 0)

    def test_a_terminal_larger_or_smaller_than_the_view(self):
        v = self.sample()
        scr = self.draw(VtView(3, 2, 5, 2, v))              # cut at the right and the bottom
        a = 2 * 20 + 3
        self.assertEqual(scr.ch[a:a + 6], ["a", "b", "漢", "", "c", "."])
        self.assertEqual(scr.ch[a + 20:a + 26], list("secon."))
        self.assertEqual(scr.ch[a + 40:a + 46], list("......"))
        scr = self.draw(VtView(3, 2, 3, 1, v))              # the cut goes through the wide glyph
        self.assertEqual(scr.ch[a:a + 4], ["a", "b", " ", "."])
        scr = self.draw(VtView(1, 1, 16, 6, v))             # smaller: blank around it
        a = 1 * 20 + 1
        self.assertEqual(scr.ch[a:a + 16], ["a", "b", "漢", "", "c", "d"] + [" "] * 10)
        self.assertEqual(scr.bg[a + 15], "winBg")
        self.assertEqual(scr.ch[6 * 20 + 1:6 * 20 + 18], [" "] * 16 + ["."])
        self.assertEqual(scr.ch[7 * 20 + 1], ".")

    def test_a_view_makes_its_own_terminal(self):
        view = VtView(0, 0, 7, 3)
        self.assertEqual((view.vt.cols, view.vt.rows), (7, 3))
        self.assertEqual((VtView(0, 0, 0, 0).vt.cols, VtView(0, 0, 0, 0).vt.rows), (1, 1))

    def test_it_composes_at_every_size_down_to_1x1(self):
        v = self.sample(30, 10)
        for size in ((140, 40), (100, 30), (80, 24), (40, 12), (12, 5), (3, 3), (1, 1)):
            with self.subTest(size=size):
                app = App(cols=size[0], rows=size[1])
                x, y, w, h = app.page_rect()
                view = VtView(x, y, max(0, w), max(0, h), v, show_cursor=True)
                app.add(view)
                frame = Harness(app, size=size).frame()
                self.assertEqual((frame.cols, frame.rows), size)
                if w >= 2 and h >= 1:
                    self.assertEqual(frame.cell(x, y)[0], "a")
                for off in ((-5, -3), (size[0] - 2, size[1] - 2), (0, 0)):
                    view.x, view.y = off
                    view.w, view.h = 9, 4
                    Harness(app, size=size).frame()         # partly or wholly off the screen

    def test_fed_through_the_real_loop(self):
        app = App(cols=40, rows=12)
        v = Vt(20, 5)
        app.add(VtView(2, 2, 20, 5, v))
        harness = Harness(app, size=(40, 12))
        first = harness.run([[]])[-1]
        self.assertIsNone(first.find("hello"))
        v.feed("\x1b[2;3Hhello")
        frame = harness.run([[]])[-1]
        self.assertEqual(frame.find("hello"), (4, 3))


class RuleTests(unittest.TestCase):
    def test_the_module_stands_without_the_tests(self):
        with open(vt_module.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("wire_interp", src.split('"""', 2)[2])
        self.assertIsNone(re.search(r"^\s*(from|import)\s+tests?\b", src, re.M))
        self.assertIsNone(re.search(r"\b(?:scr|screen|app)\._[a-z]", src))


if __name__ == "__main__":
    unittest.main()
