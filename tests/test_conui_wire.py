"""
The current wire of ``Screen.render``: what each emitter rule sends.

The fuzz (test_conui_wire_fuzz) proves that whatever is sent paints the
buffer; the budgets (test_conui_budget) pin the cost of whole scenes; the
2.14 wire is pinned byte for byte by test_conui_wire_legacy. This file pins
the rules themselves, one small case each, and their switches.
"""
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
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

from console_ui import screen as screen_mod  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui import transport as transport_mod  # noqa: E402
from console_ui.transport import RecordingTransport, Transport, TtyTransport  # noqa: E402
from console_ui.widgets import Label, Panel  # noqa: E402
from wire_interp import Terminal, mismatches  # noqa: E402

PAL = THEMES["syard"]


def screen(cols, rows, **switches):
    """A painted, clean Screen on the current wire, truecolor."""
    scr = Screen(cols, rows)
    scr.color_mode = "truecolor"
    scr.plain = False
    scr.wire = None
    # all four wire features, whatever TERM and CONUI_NO_* say
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    for name, value in switches.items():
        setattr(scr, name, value)
    scr.fill(0, 0, cols, rows, " ", "text", "winBg")
    scr.render(PAL)
    return scr


class Counting(Transport):
    """Never blocks; counts write and flush calls, keeps the strings."""
    wants_sigwinch = False

    def __init__(self, cols=60, rows=16):
        self.cols, self.rows = cols, rows
        self.queue = []
        self.writes = []
        self.flushes = 0

    def write(self, s):
        self.writes.append(s)

    def flush(self):
        self.flushes += 1

    def read_events(self, first_timeout):
        q, self.queue = self.queue, []
        return q

    def size(self, fallback=None):
        return self.cols, self.rows


def small_app(transport):
    app = App(cols=transport.cols, rows=transport.rows, transport=transport)
    app.screen.color_mode = "truecolor"
    app.screen.plain = False
    app.screen.wire = None
    scr = app.screen                    # all four, whatever TERM says
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    app.add(Panel(2, 1, 30, 8, "Box"))
    app.label = app.add(Label(4, 3, "hello"))
    app.caret_blink = 0.0
    app.fps = 0
    app.EOF_EMPTY_BATCHES = float("inf")
    app._running = True
    return app


def step(app, events=()):
    app.transport.queue = list(events)
    app._pump()
    app._dispatch_pending()


# --------------------------------------------------------------------------- #
class TestWireSwitch(unittest.TestCase):
    def test_resolve_wire(self):
        self.assertEqual(screen_mod.resolve_wire({"CONUI_WIRE": "2.14"}), "2.14")
        self.assertEqual(screen_mod.resolve_wire({"CONUI_WIRE": " 2.14 "}), "2.14")
        self.assertIsNone(screen_mod.resolve_wire({}))
        self.assertIsNone(screen_mod.resolve_wire({"CONUI_WIRE": ""}))
        self.assertIsNone(screen_mod.resolve_wire({"CONUI_WIRE": "2.15"}))
        self.assertEqual(screen_mod.WIRE_2_14, "2.14")

    def test_class_default_follows_the_environment(self):
        self.assertEqual(Screen.wire, screen_mod.resolve_wire())


class TestNothingToSend(unittest.TestCase):
    """B1: a frame with no dirty cell, no cursor change and no pending
    picture is the empty string, and an empty string is not written."""

    def test_unchanged_frame_is_empty(self):
        scr = screen(20, 4)
        self.assertEqual(scr.render(PAL), "")
        scr.put(3, 1, "x", "text", "winBg")
        self.assertNotEqual(scr.render(PAL), "")
        self.assertEqual(scr.render(PAL), "")

    def test_no_leading_cursor_home(self):
        scr = screen(20, 4)
        scr.put(3, 1, "x", "text", "winBg")
        self.assertFalse(scr.render(PAL).startswith("\x1b[H"))
        scr.wire = "2.14"
        scr.put(3, 1, "y", "text", "winBg")
        self.assertTrue(scr.render(PAL).startswith("\x1b[H\x1b[2;4H"))

    def test_2_14_and_verbose_keep_the_home(self):
        scr = screen(20, 4)
        scr.wire = "2.14"
        self.assertEqual(scr.render(PAL), "\x1b[H")
        scr.wire = None
        scr.lean = False
        self.assertEqual(scr.render(PAL), "\x1b[H")

    def test_cursor_change_alone_is_sent(self):
        scr = screen(20, 4)
        term = Terminal(20, 4)
        scr.cursor = (5, 2)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[?25h\x1b[3;6H")
        term.feed(out)
        self.assertEqual(scr.render(PAL), "")           # shown, not moved
        scr.cursor = (6, 2)
        out = scr.render(PAL)
        self.assertNotEqual(out, "")
        term.feed(out)
        self.assertEqual((term.x, term.y), (6, 2))
        scr.cursor = None
        self.assertEqual(scr.render(PAL), "\x1b[?25l")
        self.assertEqual(scr.render(PAL), "")

    def test_hardware_cursor_off_sends_nothing_for_the_cursor(self):
        scr = screen(20, 4)
        scr.hardware_cursor = False
        scr.cursor = (5, 2)
        self.assertEqual(scr.render(PAL), "")

    def test_pending_picture_alone_is_sent(self):
        scr = screen(20, 6)
        scr.graphic("p", 2, 1, 4, 2, lambda first: "<DRAW>", erase="<ERASE>")
        out = scr.render(PAL)
        self.assertIn("<DRAW>", out)                    # no cell changed
        scr.graphic("p", 2, 1, 4, 2, lambda first: "<DRAW>", erase="<ERASE>")
        self.assertEqual(scr.render(PAL), "")           # still showing: nothing
        self.assertEqual(scr.render(PAL), "<ERASE>")    # not asked for again: taken down
        self.assertEqual(scr.render(PAL), "")

    def test_cursor_is_put_back_after_a_picture(self):
        scr = screen(20, 6)
        term = Terminal(20, 6)
        scr.cursor = (7, 4)
        term.feed(scr.render(PAL))
        scr.graphic("p", 2, 1, 4, 2, lambda first: "", erase="")
        term.feed(scr.render(PAL))                      # the picture moved the cursor
        self.assertEqual((term.x, term.y), (7, 4))

    def test_mask_pass_without_cells_is_empty(self):
        scr = screen(8, 2)
        self.assertEqual(scr.render(PAL, mask=bytearray(16)), "")


class TestAppWritesNothingWhenIdle(unittest.TestCase):
    def test_idle_pass_does_not_touch_the_transport(self):
        t = Counting()
        app = small_app(t)
        app.invalidate()
        step(app)
        self.assertEqual((len(t.writes), t.flushes), (1, 1))
        for _ in range(5):
            step(app)
        self.assertEqual((len(t.writes), t.flushes), (1, 1))
        app.label.text_ = "world"
        step(app)
        self.assertEqual((len(t.writes), t.flushes), (2, 2))
        self.assertTrue(all(t.writes))

    def test_emit_skips_the_empty_string(self):
        t = Counting()
        app = small_app(t)
        app._emit("")
        self.assertEqual((t.writes, t.flushes), ([], 0))
        app._emit("x")
        self.assertEqual((t.writes, t.flushes), (["x"], 1))

    def test_reveal_pass_without_cells_is_not_written(self):
        t = Counting()
        app = small_app(t)
        app.invalidate()
        step(app)
        del t.writes[:]
        n = app.screen.cols * app.screen.rows
        some = bytearray(n)
        some[5] = 1
        app._compose(app.screen)
        app._paint_passes(app.screen, [bytearray(n), some, bytearray(n)], 0)
        self.assertEqual(len(t.writes), 1)

    def test_recording_of_an_idle_app_has_one_event(self):
        import fixture_app
        with tempfile.TemporaryDirectory() as d:
            inner = Counting(100, 34)
            rec = RecordingTransport(inner, os.path.join(d, "idle.cast"))
            app = fixture_app.build()
            app.intro, app.intro_fade = None, False
            app.transport = rec
            app.screen.wire = None
            app.caret_blink = 0.0
            app.fps = 0
            app.EOF_EMPTY_BATCHES = float("inf")
            app._running = True
            app._poll_resize()
            app.invalidate()
            for _ in range(8):
                inner.queue = []
                app._pump()
                app._dispatch_pending()
            self.assertEqual(len(rec.events), 1)        # the first frame, then silence
            self.assertEqual(len(inner.writes), 1)

    def test_idle_frames_keep_the_screen(self):
        t = Counting()
        app = small_app(t)
        term = Terminal(t.cols, t.rows)
        app.invalidate()
        for _ in range(4):
            step(app)
        for s in t.writes:
            term.feed(s)
        self.assertEqual(mismatches(term, app.screen, app.palette), [])


# --------------------------------------------------------------------------- #
#: Every emitter switch of the current wire, off. A later phase adds its own.
ALL_OFF = {"carry_sgr": False, "short_moves": False, "use_erase": False,
           "sync_output": False}


def fgp(role):
    """SGR parameters of ``role`` as a truecolor foreground."""
    return "38;2;%d;%d;%d" % screen_mod.resolve_color(PAL, role)


def bgp(role):
    return "48;2;%d;%d;%d" % screen_mod.resolve_color(PAL, role)


TEXT = "\x1b[0;%s;%sm" % (fgp("text"), bgp("winBg"))    # full SGR: text on winBg


def abs_screen(cols, rows, **switches):
    """``screen`` with every run reached by an absolute move, for the tests
    that pin other bytes of the stream."""
    switches.setdefault("short_moves", False)
    return screen(cols, rows, **switches)


def feed(scr, *outs):
    """A model terminal that was fed a full paint of ``scr`` and ``outs``."""
    term = Terminal(scr.cols, scr.rows)
    term.feed(scr.render(PAL, full=True))
    for out in outs:
        term.feed(out)
    return term


class TestSwitchesOffIsThe214Stream(unittest.TestCase):
    """With every switch off the current wire sends the 2.14 bytes without
    the leading cursor-home (and nothing for an unchanged frame). Checked
    on the recorded scenes that hold no wide glyph: where a run starts on a
    placeholder the two differ on purpose."""

    def test_same_bytes_without_the_home(self):
        import test_conui_wire_legacy as legacy
        gold = legacy.load()["screen"]
        checked = 0
        for k in range(legacy.N_SCREEN):
            cfg = legacy.screen_config(k)
            if cfg["wide"] or not cfg["lean"]:
                continue
            got = legacy.screen_sequence(k, wire=None, **ALL_OFF)
            want = [f[len("\x1b[H"):] for f in gold[k]]
            self.assertEqual(got, want, "sequence %d %r" % (k, cfg))
            checked += len(got)
        self.assertGreater(checked, 20)


class TestCarriedSgr(unittest.TestCase):
    """B2: inside a frame a run opens with what differs from the SGR state
    the frame last set."""

    def test_second_run_in_the_same_style_has_no_sgr(self):
        scr = abs_screen(30, 3)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 1, "b", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a\x1b[2;10Hb\x1b[0m")
        self.assertEqual(mismatches(feed(scr), scr, PAL), [])

    def test_state_is_not_known_at_the_start_of_a_frame(self):
        scr = abs_screen(30, 3)
        scr.put(2, 0, "a", "text", "winBg")
        scr.render(PAL)
        scr.put(3, 0, "b", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[1;4H" + TEXT + "b\x1b[0m")

    def test_colour_deltas_between_runs(self):
        scr = abs_screen(30, 3)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 0, "b", "accent", "winBg")           # fg only
        scr.put(2, 1, "c", "accent", "selBg")           # bg only
        scr.put(9, 1, "d", "text", "winBg")             # both
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a"
                         "\x1b[1;10H\x1b[" + fgp("accent") + "mb"
                         "\x1b[2;3H\x1b[" + bgp("selBg") + "mc"
                         "\x1b[2;10H\x1b[" + fgp("text") + ";" + bgp("winBg") + "md\x1b[0m")

    def test_a_blank_between_runs_needs_its_background_only(self):
        scr = abs_screen(30, 3)
        scr.put(2, 0, "a", "accent", "winBg", screen_mod.BOLD)
        scr.put(9, 0, " ", "text", "selBg")             # other fg, no bold: neither shows
        scr.put(12, 0, " ", "label", "selBg", screen_mod.ITALIC)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H\x1b[0;" + fgp("accent") + ";" + bgp("winBg")
                         + "m\x1b[1ma\x1b[1;10H\x1b[" + bgp("selBg") + "m \x1b[1;13H \x1b[0m")
        self.assertEqual(mismatches(feed(scr), scr, PAL), [])

    def test_attribute_added_and_cleared_without_a_reset(self):
        scr = abs_screen(30, 2)
        scr.text(2, 0, "ab", "text", "winBg")
        scr.put(3, 0, "b", "text", "winBg", screen_mod.UNDERLINE)
        scr.text(4, 0, "cd", "text", "winBg")
        scr.put(5, 0, "d", "accent", "winBg", screen_mod.BOLD)
        scr.put(6, 0, "e", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a\x1b[4mb\x1b[24mc"
                         "\x1b[1;" + fgp("accent") + "md\x1b[22;" + fgp("text") + "me\x1b[0m")
        self.assertEqual(mismatches(feed(scr), scr, PAL), [])

    def test_attribute_parameters(self):
        B, U, I, R, D, K, S = (screen_mod.BOLD, screen_mod.UNDERLINE, screen_mod.ITALIC,
                               screen_mod.REVERSE, screen_mod.DIM, screen_mod.BLINK,
                               screen_mod.STRIKE)
        table = [
            (0, B, "1"), (0, U, "4"), (0, I, "3"), (0, R, "7"), (0, D, "2"), (0, K, "5"),
            (0, S, "9"), (0, B | U, "1;4"), (0, B | U | I | R | D | K | S, "1;4;3;7;2;5;9"),
            (B, 0, "22"), (U, 0, "24"), (I, 0, "23"), (R, 0, "27"), (D, 0, "22"),
            (K, 0, "25"), (S, 0, "29"), (B | D, 0, "22"),
            (B | D, D, "22;2"),             # 22 clears both: DIM is set again
            (B | D, B, "22;1"),
            (B, D, "22;2"), (B | U, U | I, "22;3"), (U | R, B, "24;27;1"),
            (B | U | I | R | D | K | S, 0, "22;24;23;27;25;29"),
            (B, B, ""),
        ]
        for cat, at, want in table:
            self.assertEqual(screen_mod._attr_params(cat, at), want, (cat, at))

    def test_blank_before_a_glyph_takes_the_whole_change(self):
        # state: bold on selBg. A plain blank on winBg2 followed by plain
        # text: one SGR at the blank, with the text's fg, not a background
        # for the blank and a second SGR for the text.
        scr = abs_screen(30, 2)
        scr.put(2, 0, "a", "selFg", "selBg", screen_mod.BOLD)
        scr.text(9, 0, " xy", "text", "winBg2")
        scr.fg[9] = "label"                             # the blank's own fg: not sent
        out = scr.render(PAL)
        tail = out[out.index("\x1b[1;10H") + len("\x1b[1;10H"):]
        # (the full SGR is the shortest form of this change)
        self.assertEqual(tail, "\x1b[0;" + fgp("text") + ";" + bgp("winBg2") + "m xy\x1b[0m")
        self.assertEqual(mismatches(feed(scr), scr, PAL), [])
        # the same blank with nothing after it: its background only
        scr = abs_screen(30, 2)
        scr.put(2, 0, "a", "selFg", "selBg", screen_mod.BOLD)
        scr.put(9, 0, " ", "label", "winBg2")
        self.assertTrue(scr.render(PAL).endswith(
            "\x1b[1;10H\x1b[" + bgp("winBg2") + "m \x1b[0m"))

    def test_two_roles_of_one_colour_send_no_colour(self):
        pal = dict(PAL, twin=PAL["text"])
        scr = abs_screen(30, 2)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 0, "b", "twin", "winBg", screen_mod.BOLD)
        self.assertTrue(scr.render(pal).endswith("\x1b[1;10H\x1b[1mb\x1b[0m"))

    def test_the_full_sgr_wins_when_it_is_shorter(self):
        scr = abs_screen(30, 2)
        scr.color_mode = "16"
        scr.render(PAL, full=True)
        scr.put(2, 0, "a", "selFg", "selBg", screen_mod.UNDERLINE)
        scr.put(9, 0, "b", "text", "winBg")
        out = scr.render(PAL)
        # "\x1b[24;37;40m" would be 11 characters, the full SGR is 10
        self.assertRegex(out, r"\x1b\[1;10H\x1b\[0;\d+;\d+mb\x1b\[0m$")
        self.assertEqual(mismatches(feed(scr), scr, PAL), [])

    def test_one_reset_closes_the_frame(self):
        scr = abs_screen(30, 3)
        for y in range(3):
            scr.put(4, y, "x", "accent", "winBg", screen_mod.BOLD)
        out = scr.render(PAL)
        self.assertEqual(out.count("\x1b[0m"), 1)
        self.assertTrue(out.endswith("\x1b[0m"))
        self.assertEqual(out.count("m"), 3)             # one SGR (colours, bold) and the reset

    def test_switch_off(self):
        scr = abs_screen(30, 3, carry_sgr=False)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 1, "b", "text", "winBg")
        self.assertEqual(scr.render(PAL),
                         "\x1b[1;3H" + TEXT + "a\x1b[2;10H" + TEXT + "b\x1b[0m")


class TestMove(unittest.TestCase):
    """B3: ``_move`` picks the shortest cursor move."""

    TABLE = [
        # position not known: CUP, a last parameter of 1 left out
        ((None, None, 0, 0), "\x1b[H"),
        ((None, None, 0, 6), "\x1b[7H"),
        ((None, None, 4, 0), "\x1b[1;5H"),
        ((None, None, 11, 33), "\x1b[34;12H"),
        ((None, 3, 5, 3), "\x1b[4;6H"),                 # the row alone does not help
        # already there
        ((5, 3, 5, 3), ""),
        ((0, 0, 0, 0), ""),
        # same row, to the right: CUF
        ((5, 3, 6, 3), "\x1b[C"),
        ((5, 3, 9, 3), "\x1b[4C"),
        ((5, 3, 150, 3), "\x1b[145C"),
        # same row, to the left: CUB, or CHA when shorter
        ((6, 3, 5, 3), "\x1b[D"),
        ((9, 3, 5, 3), "\x1b[4D"),
        ((20, 3, 10, 3), "\x1b[10D"),                   # CHA "\x1b[11G" is as long: CUB
        ((15, 3, 5, 3), "\x1b[6G"),
        ((150, 3, 5, 3), "\x1b[6G"),
        ((150, 3, 0, 3), "\x1b[G"),
        ((1, 3, 0, 3), "\x1b[D"),                       # "\x1b[G" is as long: CUB
        # other row, same column: VPA
        ((5, 3, 5, 7), "\x1b[8d"),
        ((5, 3, 5, 0), "\x1b[d"),
        ((120, 3, 120, 40), "\x1b[41d"),
        # other row, other column: VPA and a column part only when shorter than CUP
        ((134, 11, 133, 12), "\x1b[13d\x1b[D"),         # 8 against "\x1b[13;134H", 9
        ((133, 11, 134, 12), "\x1b[13d\x1b[C"),
        ((34, 11, 33, 12), "\x1b[13;34H"),              # as long: CUP
        ((130, 11, 134, 12), "\x1b[13;135H"),           # as long: CUP
        ((6, 3, 5, 4), "\x1b[5;6H"),                    # 6 against 7
        ((100, 3, 104, 20), "\x1b[21;105H"),            # as long: CUP
        ((5, 3, 60, 20), "\x1b[21;61H"),
        # column 0 of another row: the CUP without a column is never longer
        ((5, 3, 0, 4), "\x1b[5H"),
        ((0, 3, 0, 4), "\x1b[5H"),                      # VPA is as long: CUP
        ((7, 9, 0, 0), "\x1b[H"),
    ]

    def test_table(self):
        for args, want in self.TABLE:
            self.assertEqual(screen_mod._move(*args), want, args)

    def test_every_move_arrives_and_is_never_longer_than_cup(self):
        import random
        rng = random.Random(7)
        cols, rows = 140, 50
        for _ in range(4000):
            fx, fy = rng.randrange(cols), rng.randrange(rows)
            tx, ty = rng.randrange(cols), rng.randrange(rows)
            if rng.random() < 0.5:                      # near, where short moves win
                tx = min(cols - 1, max(0, fx + rng.randint(-12, 12)))
                ty = min(rows - 1, max(0, fy + rng.randint(-2, 2)))
            mv = screen_mod._move(fx, fy, tx, ty)
            term = Terminal(cols, rows)
            term.feed("\x1b[%d;%dH" % (fy + 1, fx + 1))
            term.feed(mv)
            self.assertEqual((term.x, term.y), (tx, ty), (fx, fy, tx, ty, mv))
            self.assertLessEqual(len(mv), len(screen_mod._move(None, None, tx, ty)))
            self.assertNotIn("\n", mv)
            self.assertNotIn("\r", mv)

    def test_cuf_table_matches_move(self):
        for d in range(1, 256):
            self.assertEqual(screen_mod._CUF[d], screen_mod._move(0, 0, d, 0))


class TestShortMoves(unittest.TestCase):
    """B3: runs are reached the short way, and a short gap of unchanged
    cells is written through."""

    def check(self, scr, out):
        """``out`` on top of the frame before it paints ``scr``."""
        self.assertEqual(mismatches(self.term_before(scr, out), scr, PAL), [])

    @staticmethod
    def term_before(scr, out):
        term = Terminal(scr.cols, scr.rows)
        term.feed(scr.render(PAL, full=True))
        term.feed(out)
        return term

    def test_first_run_of_a_frame_is_reached_with_cup(self):
        scr = screen(30, 4)
        scr.put(9, 2, "a", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[3;10H" + TEXT + "a\x1b[0m")
        scr.put(0, 2, "b", "text", "winBg")             # column 1: not written
        self.assertEqual(scr.render(PAL), "\x1b[3H" + TEXT + "b\x1b[0m")
        scr.put(0, 0, "c", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[H" + TEXT + "c\x1b[0m")

    def test_same_row_is_cuf(self):
        scr = screen(30, 3)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 0, "b", "text", "winBg")
        scr.put(20, 0, "c", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a\x1b[6Cb\x1b[10Cc\x1b[0m")

    def test_other_row_is_cup_or_vpa(self):
        scr = screen(130, 15)
        scr.put(2, 0, "a", "text", "winBg")
        scr.put(9, 1, "b", "text", "winBg")             # far column: CUP
        scr.put(10, 11, "c", "text", "winBg")           # the column the cursor is in: VPA
        scr.put(10, 12, "d", "text", "winBg")           # one to the left: CUP is as short
        scr.put(120, 12, "e", "text", "winBg")
        scr.put(120, 13, "f", "text", "winBg")          # one to the left, long column
        scr.put(0, 14, "g", "text", "winBg")            # column 1: CUP without a column
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a\x1b[2;10Hb\x1b[12dc"
                         "\x1b[13;11Hd\x1b[109Ce\x1b[14d\x1b[Df\x1b[15Hg\x1b[0m")
        scr2 = screen(130, 15)
        self.assertEqual(mismatches(self.term_before(scr2, out), scr, PAL), [])

    def test_after_the_right_edge_only_cup(self):
        scr = screen(30, 3)
        scr.put(29, 0, "a", "text", "winBg")
        scr.put(29, 1, "b", "text", "winBg")            # "one to the left" of column 30?
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;30H" + TEXT + "a\x1b[2;30Hb\x1b[0m")

    def test_after_a_wide_glyph_or_a_cluster_only_cup(self):
        for glyph, start in (("中", 2), ("é", 2)):
            scr = screen(30, 3)
            scr.text(start, 0, glyph, "text", "winBg")
            scr.put(9, 0, "b", "text", "winBg")
            out = scr.render(PAL)
            self.assertIn("\x1b[1;10Hb", out, repr(glyph))
            self.assertNotIn("C", out)
            # the next line too: the column is not trusted
            scr.text(start, 0, glyph + "x", "accent", "winBg")
            w = screen_mod.display_width(glyph + "x")
            scr.put(start + w, 1, "c", "accent", "winBg")
            out = scr.render(PAL)
            self.assertIn("\x1b[2;%dHc" % (start + w + 1), out, repr(glyph))

    def test_gap_of_up_to_four_cells_is_written_through(self):
        for gap in (1, 2, 3, 4):
            scr = screen(30, 2)
            scr.text(2, 0, "abcdefghij", "text", "winBg")
            scr.render(PAL)
            scr.put(2, 0, "A", "text", "winBg")
            scr.put(3 + gap, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + TEXT + "A" + "bcde"[:gap] + "Z\x1b[0m", gap)
            self.check(scr, out)

    def test_gap_of_five_is_a_move(self):
        scr = screen(30, 2)
        scr.text(2, 0, "abcdefghij", "text", "winBg")
        scr.render(PAL)
        scr.put(2, 0, "A", "text", "winBg")
        scr.put(8, 0, "Z", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[1;3H" + TEXT + "A\x1b[5CZ\x1b[0m")

    def test_gaps_are_written_through_one_after_the_other(self):
        scr = screen(30, 2)
        scr.text(2, 0, "abcdefghij", "text", "winBg")
        scr.render(PAL)
        for x in (2, 4, 7, 11):
            scr.put(x, 0, "#", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "#b#de#ghi#\x1b[0m")
        self.check(scr, out)

    def test_gap_in_another_style_is_a_move(self):
        cases = [
            ("accent", "winBg", 0, "b"),                # another foreground
            ("text", "winBg2", 0, "b"),                 # another background
            ("text", "winBg2", 0, " "),                 # a blank shows its background
            ("text", "winBg", screen_mod.BOLD, "b"),    # another attribute
            ("accent", "winBg", screen_mod.UNDERLINE, " "),     # a blank that shows it
        ]
        for fg, bg, at, ch in cases:
            scr = screen(30, 2)
            scr.put(3, 0, ch, fg, bg, at)
            scr.render(PAL)
            scr.put(2, 0, "A", "text", "winBg")
            scr.put(4, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + TEXT + "A\x1b[CZ\x1b[0m", (fg, bg, at, ch))

    def test_blank_gap_with_a_foreground_that_does_not_show_is_written_through(self):
        scr = screen(30, 2)
        scr.put(3, 0, " ", "accent", "winBg", screen_mod.BOLD)
        scr.render(PAL)
        scr.put(2, 0, "A", "text", "winBg")
        scr.put(4, 0, "Z", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "A Z\x1b[0m")
        self.check(scr, out)

    def test_gap_that_is_not_ascii_is_a_move(self):
        for glyph in ("│", "é", "é"):   # 3 bytes, 2 bytes, 2 code points
            scr = screen(30, 2)
            scr.text(3, 0, glyph, "text", "winBg")
            scr.render(PAL)
            scr.put(2, 0, "A", "text", "winBg")
            scr.put(4, 0, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[1;3H" + TEXT + "A\x1b[CZ\x1b[0m", repr(glyph))
            self.check(scr, out)

    def test_wide_glyph_in_or_before_the_gap_is_never_written_through(self):
        # in the gap: the glyph and its placeholder are not ASCII cells
        scr = screen(30, 2)
        scr.text(3, 0, "中", "text", "winBg")
        scr.render(PAL)
        scr.put(2, 0, "A", "text", "winBg")
        scr.put(5, 0, "Z", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "A\x1b[2CZ\x1b[0m")
        self.check(scr, out)
        # before the gap, in the run: the column is not trusted any more
        scr = screen(30, 2)
        scr.text(4, 0, "x", "text", "winBg")
        scr.render(PAL)
        scr.text(2, 0, "中", "text", "winBg")
        scr.put(5, 0, "Z", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "中\x1b[1;6HZ\x1b[0m")
        self.check(scr, out)

    def test_a_mask_paints_its_cells_only(self):
        scr = screen(30, 2)
        scr.text(2, 0, "abcdefghij", "text", "winBg")
        scr.render(PAL)
        mask = bytearray(60)
        mask[2] = mask[4] = 1
        out = scr.render(PAL, mask=mask)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "a\x1b[Cc\x1b[0m")

    def test_a_full_frame_has_one_move_per_row(self):
        scr = screen(30, 4, use_erase=False)
        out = scr.render(PAL, full=True)
        self.assertEqual(out, "\x1b[H" + TEXT + " " * 30 + "\x1b[2H" + " " * 30
                         + "\x1b[3H" + " " * 30 + "\x1b[4H" + " " * 30 + "\x1b[0m")

    def test_cursor_is_placed_from_where_the_cells_left_it(self):
        scr = screen(30, 4)
        scr.cursor = (5, 2)
        scr.render(PAL)
        # typing: the caret goes where the character left the cursor
        scr.put(5, 2, "a", "text", "winBg")
        scr.cursor = (6, 2)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[3;6H" + TEXT + "a\x1b[0m")
        term = self.term_before(scr, out)
        self.assertEqual((term.x, term.y), (6, 2))
        # a caret that stays while a cell to its right changes
        scr.put(9, 2, "b", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[3;10H" + TEXT + "b\x1b[0m\x1b[4D")
        # the caret alone moves: nothing was painted, so an absolute move
        scr.cursor = (7, 2)
        self.assertEqual(scr.render(PAL), "\x1b[3;8H")
        # after a run that ends at the right edge: absolute
        scr.put(29, 2, "c", "text", "winBg")
        self.assertTrue(scr.render(PAL).endswith("c\x1b[0m\x1b[3;8H"))

    def test_switch_off(self):
        scr = screen(30, 3, short_moves=False)
        scr.text(2, 0, "abcdef", "text", "winBg")
        scr.render(PAL)
        scr.put(2, 0, "A", "text", "winBg")
        scr.put(4, 0, "C", "text", "winBg")             # no writing through
        scr.put(20, 0, "x", "text", "winBg")            # no CUF
        scr.put(0, 1, "y", "text", "winBg")             # the column is written
        scr.cursor = (1, 1)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + TEXT + "A\x1b[1;5HC\x1b[1;21Hx\x1b[2;1Hy"
                         "\x1b[0m\x1b[?25h\x1b[2;2H")


class TestErase(unittest.TestCase):
    """B4: a stretch of 8 or more blanks is erased, not written."""

    W2 = None       # set below: text on winBg2, the full SGR

    def check(self, scr, out):
        term = Terminal(scr.cols, scr.rows)
        term.feed(screen(scr.cols, scr.rows).render(PAL, full=True))
        term.feed(out)
        self.assertEqual(mismatches(term, scr, PAL), [])
        return term

    def test_blanks_to_the_right_edge_are_one_el(self):
        scr = screen(30, 3)
        scr.fill(0, 1, 30, 1, " ", "text", "winBg2")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[2H" + self.W2 + "\x1b[K\x1b[0m")
        self.check(scr, out)
        scr = screen(30, 3)
        scr.text(4, 2, "ab" + " " * 24, "text", "winBg2")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[3;5H" + self.W2 + "ab\x1b[K\x1b[0m")
        self.check(scr, out)

    def test_blanks_at_the_end_of_a_run_are_one_ech_and_no_move(self):
        scr = screen(40, 3)
        scr.text(4, 1, "ab" + " " * 12, "text", "winBg2")
        scr.put(30, 1, "z", "text", "winBg2")
        out = scr.render(PAL)
        # the cursor stays after "ab", column 6: "z" is 24 cells further
        self.assertEqual(out, "\x1b[2;5H" + self.W2 + "ab\x1b[12X\x1b[24Cz\x1b[0m")
        self.check(scr, out)

    def test_blanks_inside_a_run_are_ech_and_cuf_when_that_is_shorter(self):
        for n, erased in ((7, False), (8, False), (9, True), (10, False), (11, True),
                          (20, True)):
            scr = screen(40, 2)
            scr.text(2, 0, "a" + " " * n + "b", "text", "winBg2")
            out = scr.render(PAL)
            mid = "\x1b[%dX\x1b[%dC" % (n, n) if erased else " " * n
            self.assertEqual(out, "\x1b[1;3H" + self.W2 + "a" + mid + "b\x1b[0m", n)
            self.check(scr, out)

    def test_fewer_than_eight_blanks_are_written(self):
        scr = screen(30, 2)
        scr.text(21, 0, "ab" + " " * 7, "text", "winBg2")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;22H" + self.W2 + "ab" + " " * 7 + "\x1b[0m")

    def test_every_stretch_of_a_span(self):
        scr = screen(60, 2)
        scr.text(0, 0, "a" + " " * 12 + "b" + " " * 9 + "c" + " " * 4 + "d" + " " * 31,
                 "text", "winBg2")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[H" + self.W2 + "a\x1b[12X\x1b[12Cb\x1b[9X\x1b[9Cc    d"
                         "\x1b[K\x1b[0m")
        self.check(scr, out)

    def test_not_while_underline_reverse_or_strike_is_in_force(self):
        for at in (screen_mod.UNDERLINE, screen_mod.REVERSE, screen_mod.STRIKE):
            scr = screen(30, 2)
            scr.text(0, 0, "ab" + " " * 28, "text", "winBg2", at)
            out = scr.render(PAL)
            self.assertTrue(out.endswith("ab" + " " * 28 + "\x1b[0m"), at)
            self.assertNotIn("\x1b[K", out)
            self.check(scr, out)

    def test_bold_dim_italic_and_blink_do_not_show_on_a_blank(self):
        for at in (screen_mod.BOLD, screen_mod.DIM, screen_mod.ITALIC, screen_mod.BLINK):
            scr = screen(30, 2)
            scr.text(0, 0, "ab" + " " * 28, "text", "winBg2", at)
            out = scr.render(PAL)
            self.assertTrue(out.endswith("ab\x1b[K\x1b[0m"), at)
            self.check(scr, out)

    def test_blanks_after_a_change_of_background_take_the_new_one(self):
        scr = screen(40, 2)
        scr.text(0, 0, "ab" + " " * 11, "text", "winBg2")
        scr.text(13, 0, " " * 27, "text", "selBg")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[H" + self.W2 + "ab\x1b[11X\x1b[11C\x1b["
                         + bgp("selBg") + "m\x1b[K\x1b[0m")
        term = self.check(scr, out)
        self.assertEqual(term.cell(39, 0)[2], screen_mod.resolve_color(PAL, "selBg"))

    def test_blank_that_carries_a_combining_mark_is_written(self):
        scr = screen(40, 2)
        scr.text(2, 0, "a" + " " * 12 + "́" + "b", "text", "winBg2")
        self.assertEqual(scr.ch[13], " ")
        self.assertEqual(scr.ch[14], " ́")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[1;3H" + self.W2 + "a\x1b[11X\x1b[11C ́b\x1b[0m")

    def test_a_mask_erases_its_cells_only(self):
        scr = screen(40, 2)
        scr.fill(0, 0, 40, 1, " ", "text", "winBg2")
        mask = bytearray(80)
        for x in range(5, 17):
            mask[x] = 1
        out = scr.render(PAL, mask=mask)
        self.assertEqual(out, "\x1b[1;6H" + self.W2 + "\x1b[12X\x1b[0m")

    def test_cursor_is_placed_from_where_the_erase_left_it(self):
        scr = screen(40, 3)
        scr.text(4, 1, "ab" + " " * 12, "text", "winBg2")
        scr.cursor = (8, 1)
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[2;5H" + self.W2 + "ab\x1b[12X\x1b[0m\x1b[?25h\x1b[2C")
        term = self.check(scr, out)
        self.assertEqual((term.x, term.y), (8, 1))

    def test_with_rep_the_inside_of_a_run_is_left_to_rep(self):
        scr = screen(40, 2, use_rep=True)
        scr.text(0, 0, "a" + " " * 20 + "b" + " " * 18, "text", "winBg2")
        out = scr.render(PAL)
        self.assertEqual(out, "\x1b[H" + self.W2 + "a \x1b[19bb\x1b[K\x1b[0m")
        self.check(scr, out)

    def test_switch_off(self):
        scr = screen(30, 2, use_erase=False)
        scr.fill(0, 0, 30, 1, " ", "text", "winBg2")
        self.assertEqual(scr.render(PAL), "\x1b[H" + self.W2 + " " * 30 + "\x1b[0m")

    def test_2_14_wire_never_erases(self):
        scr = screen(30, 2)
        scr.wire = "2.14"
        scr.fill(0, 0, 30, 1, " ", "text", "winBg2")
        self.assertEqual(scr.render(PAL), "\x1b[H\x1b[1;1H" + self.W2 + " " * 30 + "\x1b[0m")

    def test_resolve_use_erase(self):
        for term, want in (("xterm-256color", True), ("", True), ("tmux-256color", True),
                           ("linux", True), ("screen", False), ("screen-256color", False),
                           ("SCREEN.xterm", False), ("dumb", False), (" dumb ", False),
                           ("dumber", True)):
            self.assertIs(screen_mod.resolve_use_erase({"TERM": term}), want, term)
        self.assertIs(screen_mod.resolve_use_erase({}), True)

    def test_class_default_follows_the_environment(self):
        self.assertEqual(Screen.use_erase, screen_mod.resolve_use_erase())


TestErase.W2 = "\x1b[0;%s;%sm" % (fgp("text"), bgp("winBg2"))


class TestSyncOutput(unittest.TestCase):
    """B5: a frame of ``sync_min`` characters or more is wrapped in
    synchronized output."""

    ON, OFF = "\x1b[?2026h", "\x1b[?2026l"

    def test_a_large_frame_is_wrapped(self):
        scr = screen(120, 40, use_erase=False)
        out = scr.render(PAL, full=True)                # 4800 blanks and the moves
        self.assertGreaterEqual(len(out), 2048)
        self.assertTrue(out.startswith(self.ON + "\x1b[H"))
        self.assertTrue(out.endswith("\x1b[0m" + self.OFF))
        self.assertEqual(out.count(self.ON), 1)
        self.assertEqual(out.count(self.OFF), 1)
        term = Terminal(120, 40)
        term.feed(out)
        self.assertFalse(term.sync)
        self.assertEqual(term.sync_blocks, 1)
        self.assertEqual(mismatches(term, scr, PAL), [])

    def test_a_small_frame_is_not(self):
        scr = screen(120, 40)
        scr.put(3, 3, "x", "text", "winBg")
        out = scr.render(PAL)
        self.assertNotIn("2026", out)
        self.assertEqual(scr.render(PAL), "")           # and nothing is nothing

    def test_the_limit_is_sync_min_characters(self):
        scr = screen(40, 4, use_erase=False)
        n = len(scr.render(PAL, full=True))
        self.assertLess(n, 2048)
        scr.sync_min = n
        out = scr.render(PAL, full=True)
        self.assertEqual(len(out), n + len(self.ON) + len(self.OFF))
        scr.sync_min = n + 1
        self.assertEqual(len(scr.render(PAL, full=True)), n)

    def test_the_cursor_and_a_picture_are_inside(self):
        scr = screen(40, 6, sync_min=1)
        scr.graphic("p", 2, 1, 4, 2, lambda first: "<DRAW>", erase="<ERASE>")
        scr.cursor = (7, 4)
        out = scr.render(PAL)
        self.assertEqual(out, self.ON + "\x1b[2;3H<DRAW>\x1b[?25h\x1b[5;8H" + self.OFF)

    def test_a_mask_pass_is_a_frame_too(self):
        scr = screen(40, 4, sync_min=1)
        mask = bytearray(160)
        mask[5] = 1
        out = scr.render(PAL, mask=mask)
        self.assertTrue(out.startswith(self.ON) and out.endswith(self.OFF))

    def test_switch_off_and_the_other_streams(self):
        scr = screen(120, 40, sync_output=False)
        self.assertNotIn("2026", scr.render(PAL, full=True))
        scr = screen(120, 40)
        scr.wire = "2.14"
        self.assertNotIn("2026", scr.render(PAL, full=True))
        scr = screen(120, 40)
        scr.lean = False
        self.assertNotIn("2026", scr.render(PAL, full=True))

    def test_app_frame_is_still_one_write(self):
        t = Counting(120, 40)
        app = small_app(t)
        app.invalidate()
        step(app)
        self.assertEqual((len(t.writes), t.flushes), (1, 1))
        self.assertTrue(t.writes[0].startswith(self.ON))
        self.assertTrue(t.writes[0].endswith(self.OFF))


class _Stdout:
    """What ``TtyTransport`` needs of the process's stdout: a descriptor, an
    encoding, ``write`` and ``flush`` (both counted)."""

    def __init__(self, fd, encoding="utf-8", errors="strict"):
        self._fd = fd
        self.encoding = encoding
        self.errors = errors
        self.written = []
        self.flushes = 0

    def fileno(self):
        return self._fd

    def write(self, s):
        self.written.append(s)

    def flush(self):
        self.flushes += 1


class _SlowReader(threading.Thread):
    """Reads a descriptor to its end in small pieces with pauses."""

    def __init__(self, fd, piece=4096, pause=0.001):
        threading.Thread.__init__(self)
        self.fd, self.piece, self.pause = fd, piece, pause
        self.data = bytearray()
        self.start()

    def run(self):
        while True:
            chunk = os.read(self.fd, self.piece)
            if not chunk:
                return
            self.data += chunk
            time.sleep(self.pause)


class TestFrameWrite(unittest.TestCase):
    """B5: ``TtyTransport`` hands a frame over in one piece and measures
    how long that took."""

    FRAME = ("\x1b[0;38;2;240;240;240;48;2;22;22;26m" + "─│ ab" * 40 + "\r") * 1400

    def direct(self, stdout):
        """``stdout`` stands for the stream the process started with, on a
        system where a descriptor write is allowed."""
        return contextlib.ExitStack(), [
            mock.patch.object(transport_mod, "_DIRECT", True),
            mock.patch.object(sys, "stdout", stdout),
            mock.patch.object(sys, "__stdout__", stdout),
        ]

    def test_a_300_kb_frame_reaches_a_pipe_whole_with_a_slow_reader(self):
        self.assertGreater(len(self.FRAME.encode("utf-8")), 300000)
        r, w = os.pipe()
        reader = _SlowReader(r)
        out = _Stdout(w)
        stack, patches = self.direct(out)
        with stack:
            for p in patches:
                stack.enter_context(p)
            t = TtyTransport()
            t.write(self.FRAME)
            t.flush()
        os.close(w)
        reader.join(30)
        os.close(r)
        self.assertEqual(bytes(reader.data), self.FRAME.encode("utf-8"))
        self.assertEqual(out.written, [])               # not through the stream
        self.assertGreater(t.last_write_s, 0.0)

    def test_what_went_through_the_stream_comes_first(self):
        r, w = os.pipe()
        out = _Stdout(w)
        stack, patches = self.direct(out)
        with stack:
            for p in patches:
                stack.enter_context(p)
            t = TtyTransport()
            t.write("abc")
            self.assertEqual(out.flushes, 1)            # before the descriptor write
            t.flush()
        os.close(w)
        self.assertEqual(os.read(r, 100), b"abc")
        os.close(r)

    def test_the_stream_says_how_to_encode(self):
        r, w = os.pipe()
        out = _Stdout(w, encoding="ascii", errors="replace")
        stack, patches = self.direct(out)
        with stack:
            for p in patches:
                stack.enter_context(p)
            TtyTransport().write("a─b")
        os.close(w)
        self.assertEqual(os.read(r, 100), b"a?b")
        os.close(r)

    @unittest.skipUnless(os.name == "posix", "non-blocking pipes and select: POSIX")
    def test_a_descriptor_that_would_block_is_waited_for(self):
        r, w = os.pipe()
        os.set_blocking(w, False)
        reader = _SlowReader(r, piece=1024)
        data = self.FRAME.encode("utf-8")
        transport_mod._write_all(w, data)
        os.close(w)
        reader.join(60)
        os.close(r)
        self.assertEqual(bytes(reader.data), data)

    def test_a_replaced_stdout_is_never_bypassed(self):
        r, w = os.pipe()
        real = _Stdout(w)
        sink = io.StringIO()
        with mock.patch.object(transport_mod, "_DIRECT", True), \
                mock.patch.object(sys, "__stdout__", real), \
                contextlib.redirect_stdout(sink):
            self.assertIsNone(transport_mod._stdout_fd())
            t = TtyTransport()
            t.write("frame")
            t.flush()
        os.close(w)
        self.assertEqual(os.read(r, 100), b"")          # nothing went to the descriptor
        os.close(r)
        self.assertEqual(sink.getvalue(), "frame")

    def test_no_descriptor_no_direct_write(self):
        class NoFd(io.StringIO):
            def fileno(self):
                raise io.UnsupportedOperation("fileno")
        out = NoFd()
        with mock.patch.object(transport_mod, "_DIRECT", True), \
                mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "__stdout__", out):
            self.assertIsNone(transport_mod._stdout_fd())
            TtyTransport().write("frame")
        self.assertEqual(out.getvalue(), "frame")

    def test_direct_only_on_posix(self):
        self.assertEqual(transport_mod._DIRECT, os.name == "posix")
        with mock.patch.object(transport_mod, "_DIRECT", False):
            self.assertIsNone(transport_mod._stdout_fd())   # a Windows console: sys.stdout

    def test_one_write_and_one_flush_per_frame_through_the_stream(self):
        out = _Stdout(-1)
        with mock.patch.object(transport_mod, "_DIRECT", False), \
                mock.patch.object(sys, "stdout", out):
            app = App(cols=60, rows=16)
            self.assertIsInstance(app.transport, TtyTransport)
            app._emit("one frame")
            app._emit("")
        self.assertEqual((out.written, out.flushes), (["one frame"], 1))

    def test_last_write_s(self):
        self.assertEqual(Transport().last_write_s, 0.0)
        self.assertEqual(Counting().last_write_s, 0.0)

        class Slow(io.StringIO):
            def write(self, s):
                time.sleep(0.02)
                return io.StringIO.write(self, s)

            def flush(self):
                time.sleep(0.02)

        t = TtyTransport()
        with contextlib.redirect_stdout(Slow()):
            t.write("x")
            first = t.last_write_s
            t.flush()
        self.assertGreaterEqual(first, 0.015)
        self.assertGreaterEqual(t.last_write_s, first + 0.015)     # the flush counts
        with tempfile.TemporaryDirectory() as d:
            rec = RecordingTransport(t, os.path.join(d, "x.cast"))
            self.assertEqual(rec.last_write_s, t.last_write_s)
            self.assertEqual(RecordingTransport(Counting(), os.path.join(d, "y.cast"))
                             .last_write_s, 0.0)

    def test_recording_still_gets_every_frame(self):
        sink = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.cast")
            rec = RecordingTransport(TtyTransport(), path)
            with contextlib.redirect_stdout(sink):
                rec.write("frame one")
                rec.flush()
                rec.write("frame two")
                rec.flush()
                rec.exit()
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        self.assertTrue(sink.getvalue().startswith("frame oneframe two"))
        self.assertEqual([e[1] for e in rec.events], ["frame one", "frame two"])
        self.assertEqual(len(lines), 3)                 # header and two events


class TestRepWholeCells(unittest.TestCase):
    """B5: REP folds whole cells; a glyph that carries a combining mark
    stays out of the fold."""

    def test_base_of_a_cluster_is_not_folded(self):
        # n "X" and a mark: n - 1 cells of "X" and one of "X" + mark
        for n, want in ((5, "XXXXX́"), (6, "X\x1b[4bX́"),
                        (7, "X\x1b[5bX́"), (12, "X\x1b[10bX́")):
            scr = screen(20, 1, use_rep=True, use_erase=False)
            scr.text(0, 0, "X" * n + "́" + "Y", "text", "winBg")
            out = scr.render(PAL)
            self.assertEqual(out, "\x1b[H" + TEXT + want + "Y\x1b[0m", n)
            term = Terminal(20, 1)
            term.feed(screen(20, 1).render(PAL, full=True))
            term.feed(out)
            self.assertEqual(mismatches(term, scr, PAL), [])

    def test_marks_and_wide_glyphs_are_never_folded(self):
        scr = screen(20, 1, use_rep=True, use_erase=False)
        scr.text(0, 0, "e" + "́" * 6 + "中" * 5, "text", "winBg")
        out = scr.render(PAL)
        self.assertNotIn("b", out.replace("48;2", ""))
        self.assertIn("e" + "́" * 6 + "中" * 5, out)

    def test_plain_repeats_fold_as_before(self):
        scr = screen(20, 1, use_rep=True, use_erase=False)
        scr.text(0, 0, "ab" + "─" * 9 + "cd", "text", "winBg")
        self.assertEqual(scr.render(PAL), "\x1b[H" + TEXT + "ab─\x1b[8bcd\x1b[0m")

    def test_off_by_default(self):
        self.assertIs(Screen.use_rep, False)


if __name__ == "__main__":
    unittest.main()
