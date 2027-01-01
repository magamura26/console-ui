"""
The product logos as pictures, the About box that shows them, and how the
app learns who can draw a picture.

A terminal names sixel graphics (attribute 4) in its answer to a query of its
device attributes. The answers here are made up: fed to the POSIX decoder, to
the POSIX reader over a pipe (where the platform has it) and to the Windows
console reader as key records, whole, split, late and mixed with keys. No byte
of one may come out as an event. The About box is drawn by the test harness
with quarter blocks, with kitty and with sixel; what a real terminal makes of
the escape strings is not tested here.
"""
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs, i18n, imagefmt, keyboard, logo, termgfx, termsize  # noqa: E402
from console_ui import keyboard_win as kw  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.transport import RecordingTransport, Transport, TtyTransport  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402

SIXEL = "\x1b[?61;4;6;7;14;21;22;23;24;28;32;42;52c"        # longer than other sequences may be
NONE = "\x1b[?62;22c"
#: Variables that would name a terminal of the machine the tests run on.
ENV = ("CONUI_GRAPHICS", "KITTY_WINDOW_ID", "TERM", "TERM_PROGRAM")


def clean_env(**more):
    """``os.environ`` without the variables that name a terminal."""
    env = {k: v for k, v in os.environ.items() if k not in ENV}
    env.update(more)
    return mock.patch.dict(os.environ, env, clear=True)


class Asked(unittest.TestCase):
    """The question has been sent, the answer is outstanding."""

    def setUp(self):
        self.addCleanup(keyboard._attributes.__setitem__, slice(None),
                        list(keyboard._attributes))
        self.addCleanup(self.forget)
        self.ask()

    @staticmethod
    def forget():
        keyboard._open.clear()
        keyboard._answers.clear()
        keyboard._cut[0] = keyboard._sink[0] = ""
        kw._held.clear()

    @staticmethod
    def ask(ago=0.0):
        keyboard._attributes[:] = [time.monotonic() - ago, None]
        Asked.forget()

    def has_sixel(self):
        known = keyboard.terminal_attributes()
        return None if known is None else 4 in known


class Decoder(unittest.TestCase):
    def test_an_answer_is_no_event(self):
        for said in (SIXEL, NONE, "\x1b[?6c", "\x1b[?" + ";".join(["1"] * 100) + "c"):
            self.assertEqual(keyboard.decode_bytes(bytearray(b"a" + said.encode() + b"b")),
                             ["a", "b"], said)
            for cut in range(1, len(said)):
                buf = bytearray(b"a" + said[:cut].encode())
                self.assertEqual(keyboard.decode_bytes(buf), ["a"])
                buf += said[cut:].encode() + b"b"
                self.assertEqual(keyboard.decode_bytes(buf), ["b"])


@unittest.skipIf(sys.platform == "win32", "the POSIX reader")
class PosixReader(Asked):
    def setUp(self):
        super().setUp()
        self.fd, self.w = os.pipe()
        self.addCleanup(os.close, self.fd)
        self.addCleanup(os.close, self.w)
        keyboard._reset()
        self.addCleanup(keyboard._reset)

    def read(self, *parts, gap=0.05):
        """The events of ``parts``, written one after the other with ``gap``
        seconds between them while the reader reads."""
        def write():
            for part in parts:
                os.write(self.w, part.encode())
                time.sleep(gap)

        out = []
        writer = threading.Thread(target=write)
        writer.start()
        try:
            while writer.is_alive():
                out += keyboard.pump_input(self.fd, 0.01)
        finally:
            writer.join()
        for _n in range(3):
            out += keyboard.pump_input(self.fd, 0.05)
        return out

    def test_whole_split_and_mixed(self):
        for said, has in ((SIXEL, True), (NONE, False)):
            for parts in ((said,), ("a" + said + "\x1b[A",), ("a", said[:7], said[7:], "\x1b[A"),
                          ("a", said[:1], said[1:] + "\x1b[A"),
                          ("a", said[:2], said[2:3], said[3:], "\x1b[A")):
                self.ask()
                got = self.read(*parts)
                self.assertEqual(got, ["a", "UP"] if len(parts) > 1 or "a" in parts[0] else [])
                self.assertIs(self.has_sixel(), has, parts)

    def test_late(self):
        self.ask(ago=60)
        self.assertEqual(self.read("x", SIXEL, "y"), ["x", "y"])
        self.assertTrue(self.has_sixel())

    def test_an_escape_key_stays_one(self):
        self.assertEqual(self.read("\x1b", gap=0.5), ["ESCAPE"])
        self.ask(ago=60)
        t0 = time.monotonic()
        self.assertEqual(self.read("\x1b", "[", "x"), ["ESCAPE", "[", "x"])
        self.assertLess(time.monotonic() - t0, 2)
        self.assertIsNone(self.has_sixel())

    def test_the_rest_of_an_answer_behind_an_escape_key(self):
        self.ask(ago=60)
        self.assertEqual(self.read("\x1b", SIXEL[1:9], SIXEL[9:] + "k"), ["ESCAPE", "k"])
        self.assertTrue(self.has_sixel())

    def test_a_read_that_blocks_ends_with_the_answer(self):
        os.write(self.w, NONE.encode())
        self.assertEqual(keyboard.pump_input(self.fd, None), [])
        self.assertIs(self.has_sixel(), False)


def console_queue(case):
    """Put a list in the place of the console's input buffer for the length of
    a test: each item is what one read finds, ``(key code, character)`` pairs, or
    with the state of the control keys as a third."""
    import ctypes
    from ctypes import wintypes
    queue = []

    class K32:
        def GetStdHandle(self, which):
            return 1

        def WaitForSingleObject(self, h, ms):
            return 0 if queue else 0x102

        def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
            said = queue.pop(0)
            records = (type(rec_ptr._obj) * len(said)).from_address(
                ctypes.addressof(rec_ptr._obj))
            for rec, (vk, ch, *state) in zip(records, said):
                rec.EventType = 1
                key = rec.Event.KeyEvent
                key.bKeyDown, key.wRepeatCount, key.wVirtualKeyCode = 1, 1, vk
                key.UnicodeChar, key.dwControlKeyState = ch, (state or [0])[0]
            n_ptr._obj.value = len(said)
            return 1

    saved, pending = dict(kw._console), list(kw._pending)

    def restore():
        kw._console.clear()
        kw._console.update(saved)
        kw._recbuf.clear()
        kw._pending.clear()
        kw._pending.extend(pending)

    case.addCleanup(restore)
    kw._console.clear()
    kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes,
                       **kw._define_types(ctypes, wintypes))
    kw._pending.clear()
    return queue


class ConsoleReader(Asked):
    """The records the console of Windows puts an answer into: one key press
    a character, without a key code."""

    def setUp(self):
        super().setUp()
        self.queue = console_queue(self)

    def read(self, *parts):
        """The events of ``parts``; a part is what one read finds: text, or
        a list of ``(key code, character)``."""
        out = []
        for part in parts:
            self.queue.append([(0, c) for c in part] if isinstance(part, str) else part)
            while True:
                ev = kw.console_read_key(None, 0)
                if ev is None and not self.queue:
                    break
                if ev is not None:
                    out.append(ev)
        return out

    def test_whole_split_and_mixed(self):
        up = [(0x26, "\0")]
        for said, has in ((SIXEL, True), (NONE, False)):
            for parts in ((said, up), ("a" + said, up), ("a", said[:1], said[1:], up),
                          ("a", said[:7], said[7:] + "b", up)):
                self.ask()
                want = [c for c in "ab" if any(c in p for p in parts if isinstance(p, str))]
                self.assertEqual(self.read(*parts), want + ["UP"])
                self.assertIs(self.has_sixel(), has, parts)

    def test_late(self):
        self.ask(ago=60)
        self.assertEqual(self.read("x", SIXEL, "y"), ["x", "y"])
        self.assertTrue(self.has_sixel())

    def test_late_and_in_slow_parts(self):
        self.ask(ago=60)
        self.assertEqual(self.read(SIXEL[:6]), [])
        kw._held_at[0] -= 0.5
        self.assertEqual(self.read(SIXEL[6:], "y"), ["y"])
        self.assertTrue(self.has_sixel())

    def test_what_is_no_answer_is_handed_on(self):
        self.assertEqual(self.read("\x1b[6;5", "~x"), ["ESCAPE", "[", "6", ";", "5", "~", "x"])
        self.assertIsNone(self.has_sixel())

    def test_an_escape_key_waits_its_time_and_the_rest_is_still_known(self):
        esc = [(0x1B, "\x1b")]
        self.assertEqual(self.read(esc), [])
        self.assertIsNotNone(kw._held_left())
        keyboard._attributes[0] -= 60                       # the usual time holds
        kw._held_at[0] -= 1
        self.assertEqual(self.read([]), ["ESCAPE"])
        self.assertEqual(self.read(SIXEL[1:8], SIXEL[8:], "k"), ["k"])
        self.assertTrue(self.has_sixel())

    def test_nothing_is_held_back_when_nothing_was_asked(self):
        keyboard._attributes[:] = [None, None]
        self.assertEqual(self.read([(0x1B, "\x1b")], "[?"), ["ESCAPE", "[", "?"])


class Backends(Asked):
    def test_who_is_asked(self):
        keyboard._attributes[:] = [None, None]
        raw = kw._raw_on if sys.platform == "win32" else keyboard._raw_on
        with mock.patch.dict(kw._console), mock.patch.object(kw, "_use_msvcrt", [False]):
            with mock.patch.object(kw if sys.platform == "win32" else keyboard, "_raw_on",
                                   [type(raw[0])()]):
                keyboard_off = keyboard.expect_attributes()
            self.assertFalse(keyboard_off)                  # no RawMode is entered
            with mock.patch.object(kw if sys.platform == "win32" else keyboard, "_raw_on", [True]):
                if sys.platform == "win32":
                    kw._use_msvcrt[0] = True
                    self.assertFalse(keyboard.expect_attributes())
                    kw._use_msvcrt[0] = False
                self.assertTrue(keyboard.expect_attributes())
                self.assertFalse(keyboard.expect_attributes())      # once

    def test_the_transport_sends_the_question_once(self):
        keyboard._attributes[:] = [None, None]
        sent = []
        t = TtyTransport()
        t._raw = object()
        t.write, t.flush = sent.append, lambda: None
        out = types.SimpleNamespace(isatty=lambda: True)
        raw = kw if sys.platform == "win32" else keyboard
        with mock.patch.object(raw, "_raw_on", [True]), mock.patch.object(kw, "_use_msvcrt", [False]), \
                mock.patch.object(sys, "stdout", out):
            self.assertIsNone(t.attributes())
            self.assertIsNone(RecordingTransport(t, "unused").attributes())
            keyboard._note_attributes("62;4")
            self.assertEqual(t.attributes(), {62, 4})
        self.assertEqual(sent, ["\x1b[c"])
        self.assertIsNone(Transport().attributes())


class Told(Transport):
    """A terminal whose answer comes when the test says so."""

    def __init__(self, known=None):
        self.known, self.asked = known, 0

    def attributes(self):
        self.asked += 1
        return self.known


class Choice(unittest.TestCase):
    def test_who_draws(self):
        app = App(cols=80, rows=24)
        for env, known, want in (
                ({}, None, "cells"), ({}, frozenset((62, 22)), "cells"),
                ({}, frozenset((62, 4)), "sixel"),
                ({"KITTY_WINDOW_ID": "1"}, frozenset((4,)), "kitty"),
                ({"CONUI_GRAPHICS": "cells", "KITTY_WINDOW_ID": "1"}, frozenset((4,)), "cells"),
                ({"CONUI_GRAPHICS": "Kitty"}, None, "kitty"),
                ({"CONUI_GRAPHICS": "sixel"}, None, "sixel"),
                ({"CONUI_GRAPHICS": "other"}, frozenset((4,)), "sixel")):
            app.transport = Told(known)
            with clean_env(**env):
                self.assertEqual(app.graphics_protocol(), want, env)
                self.assertEqual(app.transport.asked, 0 if env and "other" not in env.values() else 1)
        app.screen.plain = True
        self.assertEqual(app.graphics_protocol(), "cells")

    def test_the_answer_brings_a_frame(self):
        app = App(cols=80, rows=24)
        app.transport = Told()
        with clean_env():
            self.assertEqual(app.graphics_protocol(), "cells")
            app._needs_paint = False
            app._ingest([], time.monotonic())
            self.assertFalse(app._needs_paint)
            app.transport.known = frozenset((4,))
            app._ingest([], time.monotonic())
            self.assertTrue(app._needs_paint)
            self.assertEqual(app.graphics_protocol(), "sixel")

    def test_a_program_in_a_terminal_of_the_library_draws_with_cells(self):
        for env in ({"CONUI_GRAPHICS": "cells"},            # what ShellTerminal sets
                    {"TERM_PROGRAM": "conmux", "CONUI_GRAPHICS": "sixel"}):
            with clean_env(KITTY_WINDOW_ID="1", **env):
                self.assertEqual((termgfx.auto_protocol(), termgfx.chosen()), ("cells", "cells"))

    @unittest.skipUnless(sys.platform == "win32", "the environment block of Windows")
    def test_the_windows_child_is_told_and_keeps_its_drives(self):
        from console_ui import _conpty
        with mock.patch.object(_conpty, "_drives", lambda: {"=C:": ("=C:", "C:\\x")}):
            block = _conpty._environment({"CONUI_GRAPHICS": "cells"}, True)[:]
        self.assertIn("=C:=C:\\x\0", block)
        self.assertIn("\0CONUI_GRAPHICS=cells\0", block)
        self.assertNotIn("=C:=", _conpty._environment({"CONUI_GRAPHICS": "cells"})[:])


class AutoImage(unittest.TestCase):
    """``Image(protocol="auto")`` goes by the same answer."""

    def draw(self, known, cell, **attributes):
        app = App(cols=40, rows=12)
        app.transport = Told(frozenset(known))
        img = Image(0, 0, 4, 2, source=imagefmt.Bitmap.solid(8, 8, (255, 0, 0)), protocol="auto")
        for name, value in attributes.items():
            setattr(img, name, value)
        scr = Screen(40, 12)
        with clean_env(), mock.patch.object(termsize, "cell_pixels", lambda: cell):
            img.draw(scr, app.palette, app, False)
        return "".join(draw(True) for _r, draw, _e, _f, _v in scr._gfx_now.values())

    def test_sixel_with_the_cell_size_of_the_tty(self):
        self.assertEqual(self.draw((22,), None), "")
        self.assertIn('"1;1;40;40', self.draw((4,), None))
        self.assertIn('"1;1;32;36', self.draw((4,), (8, 18)))
        self.assertIn('"1;1;20;20', self.draw((4,), (8, 18), cell_px=(5, 10)))


class Files(unittest.TestCase):
    def test_every_picture(self):
        for name in logo.PICTURES:
            for size, want in ((1, 128), (128, 128), (129, 256), (256, 256), (900, 256)):
                pic = logo.picture(name, size)
                self.assertEqual((pic.w, pic.h), (want, want), name)
            self.assertEqual(pic.pixel(0, 0)[3], 0)                 # the corner is transparent
        with self.assertRaises(KeyError):
            logo.picture("other")

    def test_a_deadline_that_is_past(self):
        with mock.patch.dict(logo._pictures, clear=True):
            with self.assertRaises(imagefmt.ImageError):
                logo.picture("CONNAV", 256, deadline=time.monotonic() - 1)


class Program(App):
    LOGO, LOGO_PICTURE = "CONNAV", True
    SYSTEM_MENU = ()

    def about_lines(self):
        return ["The row number %d" % n for n in range(1, 8)]


def look(size, env=None, keys=("ESCAPE",), cell=None):
    """``(app, frame with the box, frame after it closed, all frames)``."""
    app = Program(cols=size[0], rows=size[1])
    app.intro = None
    app.idle_repaint = True
    opened = []

    def tick():
        if not opened:
            opened.append(1)
            app.about()

    app.on_tick = tick
    with clean_env(**(env or {})), mock.patch.object(termsize, "cell_pixels", lambda: cell):
        frames = Harness(app, size=size).run([[], []] + [[k] for k in keys] + [[], []], max_ticks=3)
    return app, frames


def text_at(frame, word):
    """``(column, row)`` of ``word`` on a frame, or None."""
    for y in range(frame.rows):
        line = "".join(frame.cell(x, y)[0] or " " for x in range(frame.cols))
        if word in line:
            return line.index(word), y
    return None


def box_frame(frames):
    """The first frame that shows the box."""
    return next(f for f in frames if text_at(f, "The row number 1"))


class Box(unittest.TestCase):
    def test_quarter_blocks_left_of_the_rows(self):
        _app, frames = look((100, 30))
        frame = box_frame(frames)
        x, y = text_at(frame, "The row number 1")
        quads = [(c, r) for r in range(30) for c in range(100)
                 if frame.cell(c, r)[0] in "▘▝▖▗▚▞▛▜▙▟▌▐"]
        self.assertGreater(len(quads), 100)
        left, right = min(c for c, _r in quads), max(c for c, _r in quads)
        self.assertLess(right, x)                               # the picture, then the rows
        self.assertGreater(right - left, 30)
        top, low = min(r for _c, r in quads), max(r for _c, r in quads)
        self.assertLessEqual(top, y)
        self.assertGreaterEqual(low, y + 6)
        ok = text_at(frame, "OK")
        self.assertGreater(ok[1], low)                          # the button below both
        self.assertNotIn("\x1b_G", "".join(f.ansi for f in frames))
        self.assertNotIn("\x1bP", "".join(f.ansi for f in frames))
        self.assertIsNone(text_at(frames[-1], "The row number 1"))

    def pixels(self, proto, start):
        app, frames = look((100, 30), {"CONUI_GRAPHICS": proto}, cell=(9, 18))
        said = "".join(f.ansi for f in frames)
        self.assertEqual(said.count(start), 1)                  # sent once, not on every frame
        frame = box_frame(frames)
        x, _y = text_at(frame, "The row number 1")
        self.assertFalse([1 for r in range(30) for c in range(x)
                          if frame.cell(c, r)[0] in "▘▝▖▗▚▞▛▜▙▟▌▐"])
        self.assertEqual((app.screen._gfx_shown, app.screen._gfx_now), ({}, {}))
        return said

    def test_kitty(self):
        said = self.pixels("kitty", "\x1b_Ga=t,f=100")
        self.assertIn("\x1b_Ga=d,d=I", said)                    # taken away with the box

    def test_sixel(self):
        self.pixels("sixel", "\x1bP0;1;0q")

    def test_sixel_is_drawn_again_after_a_move_and_wiped_where_it_was(self):
        env = {"CONUI_GRAPHICS": "sixel"}
        _app, frames = look((120, 40), env)
        x, y = text_at(box_frame(frames), i18n.t("menu.about.title"))      # the top border
        app, frames = look((120, 40), env, keys=(
            ("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x - 3, y - 2, 0),
            ("MOUSE_UP", x - 3, y - 2, 0), "ESCAPE"))
        said = "".join(f.ansi for f in frames)
        places = {text_at(f, "The row number 1") for f in frames} - {None}
        self.assertEqual(len(places), 2)
        self.assertEqual(said.count("\x1bP0;1;0q"), 2)
        self.assertEqual(app.screen._gfx_shown, {})

    def test_the_room_follows_the_screen(self):
        lines = ["x" * 30]
        app = Program(cols=80, rows=24)
        with clean_env():
            shown = dialogs._Picture(app, "CONNAV")
            for (cols, rows), want in (((200, 60), (50, 23)), ((91, 29), (50, 23)),
                                       ((91, 28), (40, 18)), ((90, 60), (40, 18)),
                                       ((80, 24), (32, 15)), ((66, 24), (24, 11)),
                                       ((59, 14), (18, 8)), ((58, 60), None), ((200, 13), None)):
                self.assertEqual(shown.room(cols, rows, "About", lines, 24), want, (cols, rows))
            self.assertEqual([shown._image(room).bitmap.w for room in dialogs.PICTURE_BOXES],
                             [256, 256, 128, 128, 128])

    def test_a_small_screen_and_a_picture_that_is_not_ready_in_time(self):
        _app, frames = look((40, 14))
        self.assertIsNotNone(box_frame(frames))
        with mock.patch.dict(logo._pictures, clear=True), \
                mock.patch.object(dialogs, "PICTURE_SECONDS", -1):
            _app, frames = look((100, 30))
            frame = box_frame(frames)
        self.assertIsNotNone(text_at(frame, dialogs.ICONS["info"]))

    def test_a_resize_of_the_terminal(self):
        app, frames = look((100, 30), {"CONUI_GRAPHICS": "sixel"},
                           keys=(("RESIZE", 72, 24, None), "ESCAPE"))
        self.assertEqual("".join(f.ansi for f in frames).count("\x1bP0;1;0q"), 2)
        self.assertEqual(app.screen._gfx_shown, {})


if __name__ == "__main__":
    unittest.main()
