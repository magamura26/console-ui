"""
What the terminal is asked at the start of an app, and its answers.

Every answer here is recorded or made up; nothing is sent to the terminal of
the machine and nothing is read from it. The answers are read by
``termgfx.read_answers`` and fed to both input backends: whole, late, cut into
pieces, without an end, and with other things than numbers in them. No part of
one may come out as an event. The time limits run on a clock the tests move.
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_conui_picture_logo as logo_tests  # noqa: E402
from console_ui import dialogs, keyboard, termgfx  # noqa: E402
from console_ui import keyboard_win as kw  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.imagefmt import Bitmap  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.transport import (PipeTransport, RecordingTransport, Transport,  # noqa: E402
                                  TtyTransport)
from console_ui.widgets_image import Image  # noqa: E402

clean_env = logo_tests.clean_env
WINDOWS = sys.platform == "win32"

KITTY_OK = "\x1b_Gi=31;OK\x1b\\"
KITTY_NO = "\x1b_Gi=31;ENOTSUPPORTED:graphics are off\x1b\\"
COLOURS = "\x1b[?1;0;1024S"
CELL = "\x1b[6;19;9t"
#: The answers of three terminals, in the order of the questions.
WITH_KITTY = KITTY_OK + CELL + "\x1b[?62;52;c"
WITH_SIXEL = COLOURS + CELL + "\x1b[?61;4;6;7;14;21;22;23;24;28;32;42;52c"
WITH_NONE = "\x1b[?1;2c"
ALL = KITTY_OK + COLOURS + CELL + "\x1b[?62;4c"


class Clock:
    """``time.monotonic`` for the modules under test."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def forget():
    termgfx.tell(None)
    keyboard._attributes[:] = [None, None]
    logo_tests.Asked.forget()


class Case(unittest.TestCase):
    def setUp(self):
        self.addCleanup(keyboard._attributes.__setitem__, slice(None),
                        list(keyboard._attributes))
        self.addCleanup(logo_tests.Asked.forget)
        self.addCleanup(termgfx.tell, termgfx.found())
        forget()
        self.clock = Clock()
        patch = mock.patch.object(keyboard.time, "monotonic", self.clock)
        patch.start()
        self.addCleanup(patch.stop)


# --------------------------------------------------------------------------- #
class Answers(unittest.TestCase):
    """The pure part: what the texts of the answers mean."""

    def test_what_three_terminals_say(self):
        for answers, attributes, want in (
                ({"kitty": "i=31;OK", "cell": "6;19;9"}, {62, 52}, (("kitty", "cells"), None, (9, 19))),
                ({"sixel": "1;0;1024", "cell": "6;20;10"}, {61, 4}, (("sixel", "cells"), 1024, (10, 20))),
                ({"kitty": "i=31;OK", "sixel": "1;0;256"}, {4}, (("kitty", "sixel", "cells"), 256, None)),
                ({}, {1, 2}, (("cells",), None, None)), ({}, None, (("cells",), None, None)),
                ({}, {4}, (("sixel", "cells"), 256, None))):
            self.assertEqual(termgfx.read_answers(answers, attributes), want)

    def test_only_the_answer_to_the_question_counts(self):
        for said in ("i=31;ENOENT:no", "i=3;OK", "i=310;OK", "OK", ";OK", "i=31;OKAY", ""):
            self.assertEqual(termgfx.read_answers({"kitty": said}, None).engines, ("cells",), said)

    def test_numbers(self):
        def colours(said):
            return termgfx.read_answers({"sixel": said}, {4}).sixel_colours

        def cell(said):
            return termgfx.read_answers({"cell": said}, None).cell_pixels

        for said, want in (("1;0;16", 16), ("1;0;0", 2), ("1;0;0000000000000300", 300),
                           ("1;0;" + "9" * 200, 65536), ("1;3;0", 256), ("1;0", 256),
                           ("1;0;", 256), ("1;0;1;2", 256), ("1;0;a", 256), ("1;0;\u0663", 256),
                           ("1;0;-5", 256), ("1;0;1\n", 256)):
            self.assertEqual(colours(said), want, said)
        for said, want in (("6;1;1", (2, 4)), ("6;9999;" + "9" * 200, (128, 256)), ("6;0;9", None),
                           ("6;19;0", None), ("6;19", None), ("6;;", None), ("6;x;9", None),
                           ("4;19;9", None), ("6;19;9;1", None)):
            self.assertEqual(cell(said), want, said)

    def test_how_one_program_names_the_engine_to_another(self):
        for said, want in (("kitty", (("kitty", "cells"), None, None)),
                           ("SIXEL:1024", (("sixel", "cells"), 1024, None)),
                           ("sixel:1", (("sixel", "cells"), 2, None)),
                           ("blocks:16", (("cells",), None, None))):
            self.assertEqual(termgfx.parse_engine(said), want)
        for said in ("", "cells", "sixel:", "sixel:x", "sixel:1:2", "kitty:\u0663", "sixel:" + "x" * 9999):
            with self.assertRaises(ValueError) as caught:
                termgfx.parse_engine(said)
            self.assertLess(len(str(caught.exception)), 200)


# --------------------------------------------------------------------------- #
class Fed:
    """The late and hostile answers, for the reader of one backend. ``feed``
    gives the events of pieces that come ``gap`` seconds apart."""

    def ask(self):
        logo_tests.Asked.forget()
        keyboard._attributes[:] = [self.clock.now, None]
        keyboard._open.update(("kitty", "sixel", "cell"))

    def known(self):
        return termgfx.read_answers(keyboard.terminal_answers(), keyboard.terminal_attributes())

    def test_three_terminals(self):
        for said, want in ((WITH_KITTY, (("kitty", "cells"), None, (9, 19))),
                           (WITH_SIXEL, (("sixel", "cells"), 1024, (9, 19))),
                           (WITH_NONE, (("cells",), None, None)),
                           (ALL, (("kitty", "sixel", "cells"), 1024, (9, 19))),
                           (KITTY_NO + WITH_SIXEL, (("sixel", "cells"), 1024, (9, 19)))):
            self.ask()
            self.assertEqual(self.feed([said]), [])
            self.assertEqual(self.known(), want)

    def test_late_and_in_pieces_among_keys(self):
        """An answer comes after the limit, cut anywhere, with a pause that is
        longer than every wait of the reader."""
        for said in (KITTY_OK, COLOURS, CELL, "\x1b[?62;4c"):
            for cut in range(3, len(said)):
                self.ask()
                self.clock.now += 60
                self.assertEqual(self.feed(["a", said[:cut], said[cut:], "b"], gap=30), ["a", "b"],
                                 (said, cut))
        for size in (1, 2, 3, 5):                   # a slow line, piece by piece
            self.ask()
            self.clock.now += 60
            pieces = [ALL[i:i + size] for i in range(0, len(ALL), size)]
            self.assertEqual(self.feed(["a"] + pieces + ["b"], gap=0.01), ["a", "b"], size)
            self.assertEqual(self.known().engines, ("kitty", "sixel", "cells"))

    def test_an_answer_that_says_no_in_pieces(self):
        for cut in range(3, len(KITTY_NO)):
            self.ask()
            self.clock.now += 60
            self.assertEqual(self.feed(["a", KITTY_NO[:cut], KITTY_NO[cut:], "b"], gap=0.9),
                             ["a", "b"], cut)

    def test_behind_an_escape_key(self):
        """An ESC and a pause is the Escape key. The rest is still the answer."""
        for said in (KITTY_OK, COLOURS, CELL, "\x1b[?62;4c"):
            self.ask()
            self.clock.now += 60
            self.assertEqual(self.feed(["\x1b", said[1:], "k"], gap=5), ["ESCAPE", "k"], said)

    def test_a_half_answer_does_not_hold_the_keys(self):
        for half in ("\x1b[?1;0;10", "\x1b[6;19", "\x1b_Gi=31;O", "\x1b_Gi=31;OK\x1b"):
            self.ask()
            got = self.feed([half, "x", "y", self.UP], gap=5)
            if half[-1] == "\x1b":                  # that one begins something new
                self.assertIn(got.pop(0), ("ESCAPE", "ALT_x"))
                got = got if "x" in got else ["x"] + got
            self.assertEqual(got, ["x", "y", "UP"], half)

    def test_a_half_answer_does_not_swallow_a_text(self):
        """Not even one that is typed without a pause."""
        for half in ("\x1b_Gi=31;O", "\x1b_G"):
            self.ask()
            got = self.feed([half] + ["x"] * 200, gap=0.2)
            self.assertGreater(len(got), 170, half)
            self.assertEqual(set(got), {"x"})

    def test_letters_where_digits_belong(self):
        self.ask()
        self.assertEqual(self.feed(["\x1b_Gi=31;\u00e9\u00e8 no\x1b\\", "k"]), ["k"])
        self.assertEqual(self.known().engines, ("cells",))
        self.assertEqual(self.feed(["\x1b[?1;0;" + "9" * 60 + "S", CELL, "\x1b[?4c", "k"]), ["k"])
        self.assertEqual(self.known(), (("sixel", "cells"), 65536, (9, 19)))

    def test_other_letters_where_digits_belong(self):
        for said in ("\x1b[?1;0;abcS", "\x1b[?6x;y2;4c", "\x1b[6;ab;cdt", "\x1b[6;1\u00e92;9t",
                     "\x1b[?1;0;<script>S"):
            for size in (1, 4, 99):
                self.ask()
                pieces = [said[i:i + size] for i in range(0, len(said), size)]
                self.assertEqual(self.feed(["a"] + pieces, gap=0.01), ["a"], (said, size))
                self.assertEqual(self.known(), (("cells",), None, None))
                self.assertEqual(self.feed(["k" + said, CELL + "l"]), ["k", "l"])
                self.assertEqual(self.known().cell_pixels, (9, 19))

    def test_ten_kilobytes_without_an_end(self):
        """Nothing of it is typed, whatever size its pieces have, the keys
        after a pause are, and the next answer is taken."""
        for start, fill in (("\x1b[?", "1"), ("\x1b[6;", "7;"), ("\x1b_G", "A"), ("\x1b_Gi=31;", "OK ")):
            flood = start + (fill * 10240)[:10240]
            for size in (7, 64, 1000, 20000):
                self.ask()
                pieces = [flood[i:i + size] for i in range(0, len(flood), size)]
                self.assertEqual(self.feed(pieces, gap=0.001), [], (start, size))
                self.clock.now += 1
                self.assertEqual(self.feed(["k", CELL, "l"], gap=0.001), ["k", "l"], (start, size))
                self.assertEqual(self.known().cell_pixels, (9, 19))

    def test_a_long_answer_with_an_end(self):
        for said in ("\x1b[?" + "1;" * 3000 + "c", "\x1b_G" + "x" * 3000 + "\x1b\\",
                     "\x1b_G" + "x" * 3000 + "\x07"):
            self.ask()
            self.assertEqual(self.feed(["a", said, "b"], gap=0.001), ["a", "b"])

    def test_the_answers_come_in_any_order(self):
        """A multiplexer answers the last question itself, first."""
        self.ask()
        self.assertEqual(self.feed(["\x1b[?1;2;4c", "x", KITTY_OK, COLOURS + "y", CELL], gap=2),
                         ["x", "y"])
        self.assertEqual(self.known(), (("kitty", "sixel", "cells"), 1024, (9, 19)))

    def test_other_sequences_are_no_answers(self):
        self.ask()
        self.assertEqual(self.feed([self.UP, "a"]), ["UP", "a"])
        self.assertEqual((keyboard.terminal_answers(), keyboard.terminal_attributes()), ({}, None))


@unittest.skipIf(WINDOWS, "the POSIX reader")
class PosixReader(Fed, Case):
    UP = "\x1b[A"

    def feed(self, pieces, gap=0.0):
        """``select`` and ``read`` of the keyboard module over a list of
        ``(time, bytes)``: a wait moves the clock."""
        out, due = [], self.clock.now
        queue = []
        for piece in pieces:
            raw = piece.encode("utf-8")
            while raw:                              # a tty hands out this much
                queue.append((due, raw[:4096]))
                raw = raw[4096:]
            due += gap
        end = due + 5

        def select(rlist, w, x, timeout=None):
            if queue and (timeout is None or queue[0][0] <= self.clock.now + timeout):
                self.clock.now = max(self.clock.now, queue[0][0])
                return [rlist[0]], [], []
            if timeout is None:
                raise AssertionError("a read that never ends")
            self.clock.now += timeout
            return [], [], []

        def read(fd, n):
            at, raw = queue.pop(0)
            if len(raw) > n:
                queue.insert(0, (at, raw[n:]))
            return raw[:n]

        with mock.patch.object(keyboard, "select", types.SimpleNamespace(select=select)), \
                mock.patch.object(keyboard, "_claim", lambda fd: None), \
                mock.patch.object(keyboard.os, "read", read):
            while queue or self.clock.now < end:
                out += keyboard.pump_input(0, 0.2)
        return out

    def ask(self):
        super().ask()
        keyboard._reset()
        keyboard._eof[:] = [False, False]


class ConsoleReader(Fed, Case):
    """The reader of Windows: one key record a character. It runs everywhere."""

    UP = [(0x26, "\0")]

    def setUp(self):
        super().setUp()
        self.queue = logo_tests.console_queue(self)

    def feed(self, pieces, gap=0.0):
        out = []
        for piece in pieces:
            if isinstance(piece, str):
                piece = [(0x1B if c == "\x1b" and len(piece) == 1 else 0, c) for c in piece]
            for i in range(0, len(piece), 64):
                self.queue.append(piece[i:i + 64])
                self.drain(out)
            self.clock.now += gap
            self.drain(out)
        self.clock.now += 5
        self.drain(out)
        return out

    def test_what_a_console_leaves_of_a_kitty_answer(self):
        """ConPTY keeps the text to itself and makes a key of the ESC \\ at
        the end, recorded on a layout where that character needs AltGr+Q."""
        end = [(18, "\0", 0x2), (17, "\0", 0xA), (81, "\\", 0xA)]
        for ago in (0, 5):
            self.ask()
            self.clock.now += ago
            self.assertEqual(self.feed(["a", end, "b"]), ["a", "b"])
            self.assertEqual(self.feed([end]), ["\\"])      # once
        for ago, state in ((60, 0xA), (0, 0x9), (0, 0)):    # late, AltGr, a key of its own
            self.ask()
            self.clock.now += ago
            self.assertEqual(self.feed([[(81, "\\", state)]]), ["\\"])

    def drain(self, out):
        while True:
            ev = kw.console_read_key(None, 0)
            if ev is not None:
                out.append(ev)
            elif not self.queue:
                return


# --------------------------------------------------------------------------- #
class Reader:
    """A keyboard module whose input the test wrote down: ``(delay, events,
    answers)`` for each read."""

    def __init__(self, clock, script=()):
        self.clock, self.script, self.sent = clock, list(script), []

    def pump_input(self, fd=None, first_timeout=None):
        if not self.script or self.script[0][0] > first_timeout:
            if self.script:
                self.script[0] = (self.script[0][0] - first_timeout,) + self.script[0][1:]
            self.clock.now += first_timeout
            return []
        delay, events, said = self.script.pop(0)
        self.clock.now += delay
        for m in keyboard._ANSWER.finditer(said):
            keyboard._note_answer(m)
        return list(events)


class Round(Case):
    """``TtyTransport.ask_graphics`` and what ``App`` makes of it."""

    def transport(self, *script, tty=True, msvcrt=False):
        t = TtyTransport()
        t._raw, t.sent = object(), []
        t.write, t.flush = t.sent.append, lambda: None
        t.reader = Reader(self.clock, script)
        out = types.SimpleNamespace(isatty=lambda: tty, write=lambda s: None, flush=lambda: None)
        for patch in (mock.patch.object(kw if WINDOWS else keyboard, "_raw_on", [1]),
                      mock.patch.object(kw, "_use_msvcrt", [msvcrt]),
                      mock.patch.object(keyboard, "pump_input", t.reader.pump_input),
                      mock.patch.object(sys, "stdout", out)):
            patch.start()
            self.addCleanup(patch.stop)
        return t

    def test_the_questions(self):
        t = self.transport((0.01, [], WITH_SIXEL))
        answers = t.ask_graphics()
        self.assertEqual("".join(t.sent), "\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"
                                          "\x1b[?1;1;0S\x1b[16t\x1b[c")
        self.assertEqual(termgfx.read_answers(*answers), (("sixel", "cells"), 1024, (9, 19)))
        self.assertAlmostEqual(self.clock.now, 1000.01)

    def test_the_last_answer_ends_the_wait(self):
        t = self.transport((0.2, [], WITH_NONE), (0.1, [], KITTY_OK))
        self.assertEqual(t.ask_graphics(), ({}, {1, 2}))
        self.assertAlmostEqual(self.clock.now, 1000.2)

    def test_without_an_answer_the_wait_ends(self):
        for script in ((), ((0.4, [], KITTY_OK),), ((0.9, ["a"], ""), (5, [], WITH_NONE))):
            forget()
            self.clock.now = 1000.0
            t = self.transport(*script)
            answers, attributes = t.ask_graphics()
            self.assertIsNone(attributes)
            self.assertEqual(self.clock.now, 1000.0 + keyboard.ANSWERS_DEADLINE)
        self.assertEqual(answers, {})

    def test_what_is_typed_meanwhile_is_kept(self):
        t = self.transport((0.1, ["a", "UP"], ""), (0.1, ["b"], ALL), (0.1, ["c"], ""))
        t.ask_graphics()
        self.assertTrue(t.input_pending())
        now = self.clock.now
        self.assertEqual(t.read_events(5), ["a", "UP", "b"])
        self.assertEqual(self.clock.now, now)
        self.assertEqual(t.read_events(5), ["c"])

    def test_the_end_of_the_input_ends_the_wait(self):
        t = self.transport((0.1, ["EOF"], ""))
        t.ask_graphics()
        self.assertAlmostEqual(self.clock.now, 1000.1)
        self.assertEqual(t.read_events(1), ["EOF"])

    def test_who_is_not_asked(self):
        for t in (self.transport(tty=False), self.transport(msvcrt=True) if WINDOWS else None,
                  Transport(), PipeTransport()):
            if t is not None:
                self.assertFalse(t.can_ask_graphics())
                self.assertIsNone(t.ask_graphics())
                self.assertFalse(getattr(t, "sent", None))
        t = self.transport()
        t._raw = None                               # not entered
        self.assertIsNone(t.ask_graphics())
        self.assertEqual(t.sent, [])

    def app(self, t, **env):
        """An app that begins and ends a run on ``t``."""
        app = App(cols=80, rows=24, transport=t)
        t.enter, t.exit = lambda **kw: None, lambda: None
        with clean_env(**env):
            app._run_end(app._run_begin())
        return app

    def test_an_app_asks_once(self):
        t = self.transport((0.1, [], ALL))
        app = self.app(t)
        said = "".join(t.sent)
        self.assertEqual(said.count("\x1b[c"), 1)
        with clean_env():
            self.assertEqual(app.graphics_found, (("kitty", "sixel", "cells"), 1024, (9, 19)))
            self.assertEqual(app.graphics_protocol(), "kitty")
        t = self.transport()
        with clean_env():
            other = self.app(t)                     # the second app of the process
            self.assertNotIn("\x1b[c", "".join(t.sent))
            self.assertEqual(other.graphics_found, app.graphics_found)
        self.assertRaises(AttributeError, setattr, app, "graphics_found", None)

    def test_the_environment_alone_does_not_make_kitty(self):
        for said, engine in ((WITH_NONE, "cells"), (WITH_SIXEL, "sixel"), ("", "cells")):
            forget()
            t = self.transport((0.1, [], said))
            with clean_env(KITTY_WINDOW_ID="1"):
                app = App(cols=80, rows=24, transport=t)
                self.assertEqual(app.graphics_protocol(), "cells")      # not asked yet
            app = self.app(t, KITTY_WINDOW_ID="1")
            with clean_env(KITTY_WINDOW_ID="1"):
                self.assertEqual(app.graphics_protocol(), engine)

    def test_the_edges_of_windows_go_by_the_answer(self):
        for said, env, want in ((WITH_KITTY, {}, "kitty"), (WITH_NONE, {}, "ansi"),
                                (WITH_NONE, {"CONUI_EDGES": "kitty"}, "kitty"),
                                (WITH_NONE, {"CONUI_GRAPHICS": "kitty"}, "kitty")):
            forget()
            with mock.patch.object(Screen, "edge_protocol", "kitty"):
                app = self.app(self.transport((0.1, [], said)), **env)
                self.assertEqual(app.screen.edge_protocol, want, env)

    def test_what_is_chosen_by_hand_wins(self):
        for said, asked, want in (("cells", False, (("cells",), None, None)),
                                  ("kitty", False, (("kitty", "cells"), None, None)),
                                  ("sixel", True, (("sixel", "cells"), 1024, (9, 19)))):
            forget()
            t = self.transport((0.1, [], COLOURS + CELL + WITH_NONE))
            app = self.app(t, CONUI_GRAPHICS=said)
            self.assertEqual("\x1b[c" in "".join(t.sent), asked, said)
            self.assertNotIn("\x1b_G", "".join(t.sent))
            with clean_env(CONUI_GRAPHICS=said):
                self.assertEqual(app.graphics_found, want)
                self.assertEqual(app.graphics_protocol(), said)
        forget()
        t = self.transport()
        self.app(t, TERM_PROGRAM="conmux")          # a pane of conmux draws no pictures
        self.assertNotIn("\x1b[c", "".join(t.sent))

    def test_who_was_told_does_not_ask(self):
        termgfx.tell(termgfx.parse_engine("sixel:16"))
        t = self.transport()
        app = self.app(t)
        self.assertNotIn("\x1b[c", "".join(t.sent))
        with clean_env():
            self.assertEqual(app.graphics_found, (("sixel", "cells"), 16, None))

    def test_a_failed_round_gives_the_terminal_back(self):
        t = self.transport()
        left = []
        app = App(cols=80, rows=24, transport=t)
        t.enter, t.exit = lambda **kw: None, lambda: left.append(1)
        t.ask_graphics = mock.Mock(side_effect=OSError("gone"))
        with clean_env(), self.assertRaises(OSError):
            app._run_begin()
        self.assertEqual((left, app._in_run, app.transport), ([1], False, t))

    def test_a_recording_asks_through(self):
        t = self.transport((0.1, [], ALL))
        rec = RecordingTransport(t, "unused")
        self.assertTrue(rec.can_ask_graphics())
        self.assertEqual(termgfx.read_answers(*rec.ask_graphics()).engines,
                         ("kitty", "sixel", "cells"))
        self.assertEqual(rec.events, [])


class NobodyToAsk(Case):
    """Where no terminal can be asked everything is as it was."""

    def test_a_harness(self):
        for env, want in (({}, "cells"), ({"KITTY_WINDOW_ID": "1"}, "kitty")):
            app = App()
            with clean_env(**env):
                harness = Harness(app, (40, 10))
                harness.key()
                self.assertEqual(app.graphics_protocol(), want)
                self.assertEqual(app.graphics_found.engines[0], want)
            self.assertNotIn("\x1b[c", harness.initial.ansi)
            self.assertIsNone(termgfx.found())

    def test_a_plain_screen(self):
        termgfx.tell(termgfx.parse_engine("kitty"))
        app = App(cols=40, rows=10)
        app.screen.plain = True
        with clean_env():
            self.assertEqual((app.graphics_protocol(), app.graphics_found.engines), ("cells", ("cells",)))


class CellSize(Case):
    def size(self, **kw):
        """Width and height of the sixel picture an ``Image`` sends."""
        img = Image(0, 0, 4, 2, source=Bitmap(8, 8, bytes((1, 2, 3, 255)) * 64), protocol="sixel",
                    fit="stretch")
        for name, value in kw.items():
            setattr(img, name, value)
        app = App(cols=20, rows=5)
        app.screen.graphics_enabled = True
        self.sent = []

        def sixel(bitmap, grain=1):
            self.sent.append(bitmap.w * bitmap.h)
            return "%dx%d" % (bitmap.w * grain, bitmap.h * grain)

        with mock.patch.object(termgfx, "sixel", side_effect=sixel):
            img.draw(app.screen, app.palette, app, False)
        return img._sixel[1]

    def test_the_answer_sizes_a_picture(self):
        self.assertEqual(self.size(), "40x40")
        termgfx.tell(termgfx.Found(("sixel", "cells"), 256, (9, 19)))
        self.assertEqual(self.size(), "36x38")
        self.assertEqual(self.size(cell_px=(10, 20)), "40x40")

    def test_a_picture_has_a_limit(self):
        termgfx.tell(termgfx.Found(("sixel", "cells"), 256, (128, 256)))
        with mock.patch("console_ui.widgets_image.SIXEL_PIXELS", 10000):
            w, h = map(int, self.size().split("x"))
        self.assertTrue(9000 < w * h <= 10000, (w, h))
        # squares of pixels: the size stays, and there is less to dither
        with mock.patch.object(termgfx, "SIXEL_WORK", (5000, 5000)):
            w, h = map(int, self.size().split("x"))
        self.assertTrue(500 < w <= 512 and 500 < h <= 512, (w, h))
        self.assertLessEqual(self.sent[0], 5000)

    def test_the_logo_uses_it(self):
        app = App(cols=100, rows=40)
        termgfx.tell(termgfx.Found(("sixel", "cells"), 256, (7, 15)))
        with clean_env():
            img = dialogs._Picture(app, "CONVU")._image((18, 8))
        self.assertEqual((img.protocol, img.cell_px), ("sixel", (7, 15)))


if __name__ == "__main__":
    unittest.main()
