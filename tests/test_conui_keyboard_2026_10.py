"""
Tests for the 2026-10 keyboard-layer work (keyboard.py, keyboard_win.py,
keynames.py): the shared control-byte table, the chunked decoder and its
split-sequence handling, EOF, RawMode cleanup, parse_bg_reply forms, CSI
modifier keys, bracketed paste, CSI u decoding, and the batched Windows
console read.
"""
import contextlib
import io
import os
import random
import sys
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

from console_ui import keyboard, keynames  # noqa: E402
from console_ui import keyboard_win as kw  # noqa: E402

POSIX = sys.platform != "win32"


def _decode_all(data):
    """Reference: the pure decoder over the whole byte string at once."""
    buf = bytearray(data)
    out = []
    while buf:
        ev, n = keyboard._decode(buf)
        if ev is keyboard._MORE or ev is keyboard._MORE_STRING:
            break
        del buf[:n]
        if ev is not keyboard._SKIP:
            out.append(ev)
    return out, bytes(buf)


def _coalesced(events):
    """Collapse every run of same-kind motion events to its last member.
    pump_input does this per batch, so comparing two streams through this
    is independent of where the batch boundaries fell."""
    out = []
    for ev in events:
        keyboard._coalesce_append(out, ev)
    return out


class _Pipe:
    def __enter__(self):
        self.r, self.w = os.pipe()
        keyboard._reset()
        return self

    def __exit__(self, *exc):
        os.close(self.r)
        os.close(self.w)
        keyboard._reset()

    def feed(self, data):
        os.write(self.w, data)

    def pump_all(self, first_timeout=0.2):
        got = []
        while True:
            batch = keyboard.pump_input(self.r, first_timeout)
            if not batch:
                return got
            got.extend(batch)
            first_timeout = 0


# A pool of complete sequences the fuzzer mixes.
_SEQS = [b"\x1b[A", b"\x1b[B", b"\x1b[C", b"\x1b[D", b"\x1b[H", b"\x1b[F", b"\x1b[Z",
         b"\x1b[5~", b"\x1b[6~", b"\x1b[3~", b"\x1b[15~", b"\x1b[24~",
         b"\x1bOP", b"\x1bOQ", b"\x1bOS",
         b"\x1b[<0;5;3M", b"\x1b[<0;5;3m", b"\x1b[<32;10;5M", b"\x1b[<35;10;5M",
         b"\x1b[<64;5;3M", b"\x1b[<65;120;40M",
         b"a", b"Z", b" ", b"~", b"\r", b"\t", b"\x7f", b"\x01", b"\x1a",
         b"\x1bx", b"\x1bq",
         "\u00e9".encode(), "\u20ac".encode(), "\U0001F600".encode(),
         b"\x1b]11;rgb:1010/2020/3030\x1b\\", b"\x1b]52;c;abc\x07", b"\x1bP1$r0q\x1b\\"]


class TestSharedControlTable(unittest.TestCase):
    def test_named_bytes(self):
        self.assertEqual(keynames.control_key(3), "CTRL_C")
        self.assertEqual(keynames.control_key(13), "ENTER")
        self.assertEqual(keynames.control_key(10), "ENTER")
        self.assertEqual(keynames.control_key(9), "TAB")
        self.assertEqual(keynames.control_key(8), "BACKSPACE")
        self.assertEqual(keynames.control_key(127), "BACKSPACE")
        self.assertEqual(keynames.control_key(27), "ESCAPE")
        self.assertEqual(keynames.control_key(1), "CTRL_A")
        self.assertEqual(keynames.control_key(26), "CTRL_Z")
        self.assertIsNone(keynames.control_key(0))
        self.assertIsNone(keynames.control_key(ord("a")))
        self.assertIsNone(keynames.control_key(0x80))

    def test_windows_decode_uses_the_table(self):
        for o, name in keynames.CONTROL_KEYS.items():
            self.assertEqual(kw.decode(chr(o)), name, o)

    def test_modified_spelling_order(self):
        self.assertEqual(keynames.modified("RIGHT"), "RIGHT")
        self.assertEqual(keynames.modified("RIGHT", ctrl=True), "CTRL_RIGHT")
        self.assertEqual(keynames.modified("RIGHT", ctrl=True, shift=True), "CTRL_SHIFT_RIGHT")
        self.assertEqual(keynames.modified("HOME", ctrl=True, alt=True, shift=True),
                         "CTRL_ALT_SHIFT_HOME")
        self.assertEqual(keynames.modified("TAB", shift=True), "BACKTAB")
        self.assertEqual(keynames.modified("BACKTAB", shift=True), "BACKTAB")
        self.assertEqual(keynames.modified("TAB", ctrl=True, shift=True), "CTRL_BACKTAB")


@unittest.skipUnless(POSIX, "POSIX decoder")
class TestChunkedDecoder(unittest.TestCase):
    def test_pushback_is_the_decode_buffer(self):
        self.assertIs(keyboard._PUSHBACK, keyboard._BUF)

    def test_burst_is_one_read(self):
        real_read = os.read
        reads = []

        def counting(fd, n):
            reads.append(n)
            return real_read(fd, n)

        with _Pipe() as p:
            p.feed(b"\x1b[A" * 30 + b"x" * 30)
            with mock.patch.object(keyboard.os, "read", counting):
                got = keyboard.pump_input(p.r, 0.2)
        self.assertEqual(got, ["UP"] * 30 + ["x"] * 30)
        self.assertEqual(reads, [keyboard.CHUNK])

    def test_split_csi_waits_then_stays_buffered(self):
        with _Pipe() as p, mock.patch.object(keyboard, "ESC_TIMEOUT", 0.005):
            p.feed(b"\x1b[")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [])       # nothing complete yet
            self.assertEqual(bytes(keyboard._BUF), b"\x1b[")
            p.feed(b"5~\x1b[<0;")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), ["PGUP"])
            self.assertEqual(bytes(keyboard._BUF), b"\x1b[<0;")
            p.feed(b"5;3M")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [("MOUSE_DOWN", 4, 2, 0)])

    def test_split_utf8_completes_across_reads(self):
        with _Pipe() as p, mock.patch.object(keyboard, "ESC_TIMEOUT", 0.005):
            p.feed(b"\xe2\x82")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [])
            p.feed(b"\xacq")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), ["\u20ac", "q"])

    def test_lone_esc_and_alt_byte_resolve_after_esc_timeout(self):
        with _Pipe() as p, mock.patch.object(keyboard, "ESC_TIMEOUT", 0.005):
            p.feed(b"\x1b")
            self.assertEqual(keyboard.read_key(p.r, 0.2), "ESCAPE")
            p.feed(b"\x1bO")                     # SS3 start: stays buffered
            self.assertIsNone(keyboard.read_key(p.r, 0.02))
            p.feed(b"P")
            self.assertEqual(keyboard.read_key(p.r, 0.2), "F1")
            p.feed(b"\x1b\x1b")
            self.assertEqual(keyboard.read_key(p.r, 0.2), "ESCAPE")
            self.assertEqual(keyboard.read_key(p.r, 0.2), "ESCAPE")

    def test_read_key_timeout_with_partial_only_is_none(self):
        with _Pipe() as p, mock.patch.object(keyboard, "ESC_TIMEOUT", 0.005):
            p.feed(b"\x1b[1;")
            self.assertIsNone(keyboard.read_key(p.r, 0.02))
            self.assertEqual(bytes(keyboard._BUF), b"\x1b[1;")

    def test_length_caps_give_unknown_and_resync(self):
        with _Pipe() as p:
            p.feed(b"\x1b[<" + b"1" * 40 + b"x\x1b[" + b";" * 40 + b"q")
            got = p.pump_all()
        self.assertEqual(got, ["UNKNOWN", "x", "UNKNOWN", "q"])
        self.assertEqual(_decode_all(b"\x1b[<" + b"9" * 400)[0], ["UNKNOWN"])

    def test_malformed_csi_does_not_eat_the_next_sequence(self):
        self.assertEqual(_decode_all(b"\x1b[\x1b[A")[0], ["UNKNOWN", "UP"])
        self.assertEqual(_decode_all(b"\x1b[<0;5;3\x1b[A")[0], ["UNKNOWN", "UP"])
        self.assertEqual(_decode_all(b"\x80\xc3q")[0], ["UNKNOWN", "UNKNOWN", "q"])

    def test_read_sgr_mouse_wrapper_still_reads_a_bare_fd(self):
        with _Pipe() as p:
            p.feed(b"0;5;3M")
            self.assertEqual(keyboard._read_sgr_mouse(p.r), ("MOUSE_DOWN", 4, 2, 0))
            p.feed(b"garbage")
            os.close(p.w)
            self.assertEqual(keyboard._read_sgr_mouse(p.r), "UNKNOWN")
            p.w = os.open(os.devnull, os.O_WRONLY)   # so __exit__ can close something

    def test_eof_is_reported_once_then_empty(self):
        with _Pipe() as p:
            p.feed(b"ab")
            os.close(p.w)
            self.assertEqual(keyboard.pump_input(p.r, 0.2), ["a", "b", "EOF"])
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [])
            self.assertEqual(keyboard.pump_input(p.r, None), [])   # does not block
            self.assertIsNone(keyboard.read_key(p.r, None))
            p.w = os.open(os.devnull, os.O_WRONLY)

    def test_eof_inside_a_partial_sequence(self):
        with _Pipe() as p:
            p.feed(b"x\x1b[1;")
            os.close(p.w)
            self.assertEqual(keyboard.pump_input(p.r, 0.2), ["x", "EOF"])
            self.assertEqual(bytes(keyboard._BUF), b"")
            p.w = os.open(os.devnull, os.O_WRONLY)

    def test_dead_tty_read_error_is_eof(self):
        with _Pipe() as p:
            p.feed(b"q")
            with mock.patch.object(keyboard.os, "read", side_effect=OSError(5, "EIO")):
                self.assertEqual(keyboard.pump_input(p.r, 0.2), ["EOF"])

    def test_fuzz_every_split_boundary_matches_unsplit_decode(self):
        rng = random.Random(20261005)
        seqs = [rng.choice(_SEQS) for _ in range(2000)]
        data = b"".join(seqs)
        expect, rest = _decode_all(data)
        self.assertEqual(rest, b"")
        self.assertEqual(len(expect), 2000 - sum(1 for q in seqs if q[:2] in (b"\x1b]", b"\x1bP")))

        # Feed one byte per read: _select() stands in for "the rest of the
        # sequence arrives before the timeout" by writing the next byte
        # whenever the decoder asks whether more is coming.
        pending = list(data)
        with _Pipe() as p:
            def select_feed(fd, timeout):
                if pending:
                    os.write(p.w, bytes([pending.pop(0)]))
                    return True
                return False

            got = []
            with mock.patch.object(keyboard, "_select", select_feed):
                while pending or keyboard._BUF:
                    batch = keyboard.pump_input(p.r, 0.1)
                    if not batch:
                        break
                    got.extend(batch)
        self.assertEqual(_coalesced(got), _coalesced(expect))
        self.assertGreater(len(got), 1500)
        self.assertEqual(bytes(keyboard._BUF), b"")


class TestWindowsConsoleEOF(unittest.TestCase):
    """console_read_key with a kernel32 stub whose ReadConsoleInputW fails."""

    def setUp(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.types = kw._define_types(ctypes, wintypes)
        self._saved_console = dict(kw._console)
        self._saved_eof = kw._eof[0]
        kw._eof[0] = False

        class K32:
            def GetStdHandle(self, which):
                return 111

            def WaitForSingleObject(self, h, ms):
                return kw._WAIT_OBJECT_0

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                return 0

        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes, **self.types)

    def tearDown(self):
        kw._console.clear()
        kw._console.update(self._saved_console)
        kw._eof[0] = self._saved_eof

    def test_failed_read_is_eof_once(self):
        self.assertEqual(kw.console_read_key(timeout=0.01), "EOF")
        self.assertIsNone(kw.console_read_key(timeout=0.01))


class TestCsiModifierKeys(unittest.TestCase):
    """xterm-style ESC [ 1;m X and ESC [ n;m ~ sequences (pure decoder)."""

    def _one(self, raw):
        evs, rest = _decode_all(raw)
        self.assertEqual(rest, b"", raw)
        self.assertEqual(len(evs), 1, raw)
        return evs[0]

    def test_cursor_keys_with_modifiers(self):
        cases = {
            b"\x1b[1;5C": "CTRL_RIGHT", b"\x1b[1;2A": "SHIFT_UP", b"\x1b[1;3H": "ALT_HOME",
            b"\x1b[1;6C": "CTRL_SHIFT_RIGHT", b"\x1b[1;7D": "CTRL_ALT_LEFT",
            b"\x1b[1;8F": "CTRL_ALT_SHIFT_END", b"\x1b[1;9B": "ALT_DOWN",
            b"\x1b[1;1A": "UP", b"\x1b[A": "UP", b"\x1b[Z": "BACKTAB", b"\x1b[1;2Z": "BACKTAB",
        }
        for raw, name in cases.items():
            self.assertEqual(self._one(raw), name, raw)

    def test_tilde_keys_with_modifiers_and_f11_f12(self):
        cases = {
            b"\x1b[5;5~": "CTRL_PGUP", b"\x1b[3;2~": "SHIFT_DELETE", b"\x1b[6;3~": "ALT_PGDN",
            b"\x1b[2;6~": "CTRL_SHIFT_INSERT", b"\x1b[23~": "F11", b"\x1b[24~": "F12",
            b"\x1b[15;5~": "CTRL_F5", b"\x1b[17;2~": "SHIFT_F6", b"\x1b[24;3~": "ALT_F12",
            b"\x1b[21;6~": "CTRL_SHIFT_F10", b"\x1b[5~": "PGUP",
        }
        for raw, name in cases.items():
            self.assertEqual(self._one(raw), name, raw)

    def test_f1_f4_csi_form_with_modifiers(self):
        cases = {b"\x1b[1;5P": "CTRL_F1", b"\x1b[1;2Q": "SHIFT_F2", b"\x1b[1;3R": "ALT_F3",
                 b"\x1b[1;6S": "CTRL_SHIFT_F4", b"\x1bOP": "F1", b"\x1bOS": "F4"}
        for raw, name in cases.items():
            self.assertEqual(self._one(raw), name, raw)

    def test_garbage_parameters_are_unknown_not_crashes(self):
        for raw in (b"\x1b[99~", b"\x1b[7;5C", b"\x1b[0;5~", b"\x1b[;0A", b"\x1b[1;9x"):
            self.assertEqual(self._one(raw), "UNKNOWN", raw)

    @unittest.skipIf(sys.platform == "win32", "select() on an os.pipe is POSIX-only")
    def test_through_the_pipe_in_one_burst(self):
        with _Pipe() as p:
            p.feed(b"\x1b[1;5C\x1b[3;2~\x1b[1;5P\x1b[23~")
            self.assertEqual(keyboard.pump_input(p.r, 0.2),
                             ["CTRL_RIGHT", "SHIFT_DELETE", "CTRL_F1", "F11"])


class TestWindowsModifierSpelling(unittest.TestCase):
    """decode_key_record must spell modifiers exactly like the POSIX decoder."""

    @staticmethod
    def _rec(vk, cks=0, ch="\0"):
        return types.SimpleNamespace(wVirtualKeyCode=vk, dwControlKeyState=cks,
                                     UnicodeChar=ch, bKeyDown=1)

    def test_modified_navigation_and_function_keys(self):
        ctrl, alt, shift = kw._LEFT_CTRL, kw._LEFT_ALT, kw._SHIFT
        cases = [
            (0x27, ctrl, "CTRL_RIGHT"), (0x26, shift, "SHIFT_UP"), (0x24, alt, "ALT_HOME"),
            (0x27, ctrl | shift, "CTRL_SHIFT_RIGHT"), (0x21, ctrl, "CTRL_PGUP"),
            (0x2E, shift, "SHIFT_DELETE"), (0x70, ctrl, "CTRL_F1"), (0x7A, shift, "SHIFT_F11"),
            (0x27, 0, "RIGHT"), (0x7B, 0, "F12"),
            (0x09, shift, "BACKTAB"), (0x0D, shift, "SHIFT_ENTER"), (0x0D, 0, "ENTER"),
        ]
        for vk, cks, name in cases:
            self.assertEqual(kw.decode_key_record(self._rec(vk, cks)), name, name)

    def test_msvcrt_scan_table_uses_the_same_names(self):
        self.assertEqual(kw.decode("\xe0", chr(116)), "CTRL_RIGHT")
        self.assertEqual(kw.decode("\xe0", chr(132)), "CTRL_PGUP")


class TestBracketedPaste(unittest.TestCase):
    def test_paste_is_one_event_with_newlines_normalised(self):
        raw = b"a\x1b[200~line1\r\nline2\rline3\n\x1b[A\x1b[201~b"
        evs, rest = _decode_all(raw)
        self.assertEqual(rest, b"")
        self.assertEqual(evs, ["a", ("PASTE", "line1\nline2\nline3\n\x1b[A"), "b"])

    def test_paste_utf8_and_empty(self):
        self.assertEqual(_decode_all("\x1b[200~h\u00e9 \U0001F600\x1b[201~".encode())[0],
                         [("PASTE", "h\u00e9 \U0001F600")])
        self.assertEqual(_decode_all(b"\x1b[200~\x1b[201~")[0], [("PASTE", "")])

    @unittest.skipUnless(POSIX, "POSIX decoder")
    def test_paste_split_across_reads_waits_for_the_end_marker(self):
        with _Pipe() as p, mock.patch.object(keyboard, "ESC_TIMEOUT", 0.005):
            p.feed(b"\x1b[200~hello ")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [])
            p.feed(b"world\x1b[201")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [])
            p.feed(b"~x")
            self.assertEqual(keyboard.pump_input(p.r, 0.2), [("PASTE", "hello world"), "x"])

    def test_oversized_paste_is_delivered_truncated(self):
        body = b"z" * (keyboard.PASTE_MAX + 10)
        evs, rest = _decode_all(b"\x1b[200~" + body)
        self.assertEqual(evs, [("PASTE", body.decode())])
        self.assertEqual(rest, b"")

    def test_rawmode_paste_opt_in_sequences(self):
        RM = keyboard._PosixRawMode
        default = RM(fd=0).enter_sequence()
        self.assertNotIn("?2004h", default)
        self.assertEqual(RM(fd=0, paste=True).enter_sequence(), default + "\x1b[?2004h")
        self.assertEqual(RM(fd=0, hover=True, paste=True).enter_sequence(),
                         RM.ENTER_HOVER + "\x1b[?2004h")
        for paste in (False, True):
            self.assertIn("\x1b[?2004l", RM(fd=0, paste=paste).exit_sequence())
        self.assertTrue(kw.RawMode(paste=True).paste)      # parity, no-op on Windows


class TestCsiU(unittest.TestCase):
    def _one(self, raw):
        evs, rest = _decode_all(raw)
        self.assertEqual((len(evs), rest), (1, b""), raw)
        return evs[0]

    def test_named_keys_with_modifiers(self):
        cases = {b"\x1b[13;2u": "SHIFT_ENTER", b"\x1b[13;5u": "CTRL_ENTER", b"\x1b[13u": "ENTER",
                 b"\x1b[9;5u": "CTRL_TAB", b"\x1b[9;2u": "BACKTAB", b"\x1b[27;3u": "ALT_ESCAPE",
                 b"\x1b[127;5u": "CTRL_BACKSPACE", b"\x1b[9;6u": "CTRL_BACKTAB"}
        for raw, name in cases.items():
            self.assertEqual(self._one(raw), name, raw)

    def test_letters_and_characters(self):
        cases = {b"\x1b[97;5u": "CTRL_A", b"\x1b[97;7u": "CTRL_ALT_A", b"\x1b[97;3u": "ALT_a",
                 b"\x1b[97;4u": "ALT_A", b"\x1b[97;2u": "A", b"\x1b[97u": "a",
                 b"\x1b[97;6u": "CTRL_A", b"\x1b[233;5u": "CTRL_\u00c9", b"\x1b[233u": "\u00e9",
                 b"\x1b[49;5u": "CTRL_1", b"\x1b[32;2u": " ", b"\x1b[32;5u": "CTRL_ ",
                 b"\x1b[97:65;2u": "A", b"\x1b[97;5:1u": "CTRL_A"}
        for raw, name in cases.items():
            self.assertEqual(self._one(raw), name, raw)

    def test_functional_and_invalid_codes_are_unknown(self):
        for raw in (b"\x1b[57358u", b"\x1b[;5u", b"\x1b[97;0u", b"\x1b[55296u"):
            self.assertEqual(self._one(raw), "UNKNOWN", raw)
        self.assertEqual(self._one(b"\x1b[1;5u"), "CTRL_A")    # C0 code, Ctrl not doubled

    def test_kitty_enable_is_opt_in(self):
        RM = keyboard._PosixRawMode
        self.assertNotIn(">1u", RM(fd=0).enter_sequence())
        self.assertNotIn(">1u", RM(fd=0, paste=True).enter_sequence())
        self.assertTrue(RM(fd=0, kitty=True).enter_sequence().endswith("\x1b[>1u"))
        self.assertEqual(RM(fd=0, paste=True, kitty=True).enter_sequence(),
                         RM.ENTER + RM.PASTE_ON + RM.KITTY_ON)
        self.assertTrue(RM(fd=0).exit_sequence().startswith("\x1b[<u"))
        self.assertTrue(kw.RawMode(kitty=True).kitty)


class TestParseBgReplyForms(unittest.TestCase):
    def test_rgb_component_widths(self):
        P = keyboard.parse_bg_reply
        self.assertEqual(P(b"\x1b]11;rgb:1e1e/2a2a/3c3c\x1b\\"), ("#1e2a3c", b""))
        self.assertEqual(P(b"\x1b]11;rgb:1e1/2a2/3c3\x07"), ("#1e2a3c", b""))
        self.assertEqual(P(b"\x1b]11;rgb:1e/2a/3c\x07"), ("#1e2a3c", b""))
        self.assertEqual(P(b"\x1b]11;rgb:1/a/f\x07"), ("#11aaff", b""))
        self.assertEqual(P(b"\x1b]11;rgb:1e1e/2a/f\x07"), ("#1e2aff", b""))

    def test_rgba_ignores_alpha_and_hash_forms(self):
        P = keyboard.parse_bg_reply
        self.assertEqual(P(b"\x1b]11;rgba:1e1e/2a2a/3c3c/ffff\x1b\\"), ("#1e2a3c", b""))
        self.assertEqual(P(b"\x1b]11;rgba:1e/2a/3c/80\x07"), ("#1e2a3c", b""))
        self.assertEqual(P(b"ab\x1b]11;#1e2a3c\x07cd"), ("#1e2a3c", b"abcd"))
        self.assertEqual(P(b"\x1b]11;#1af\x07"), ("#11aaff", b""))

    def test_incomplete_or_foreign_reply_is_left_alone(self):
        P = keyboard.parse_bg_reply
        for raw in (b"\x1b]11;rgb:1e/2a", b"\x1b]11;#12345\x07", b"\x1b]11;rgb:1e/2a/3c",
                    b"\x1b]10;rgb:1e/2a/3c\x07"):
            self.assertEqual(P(raw), (None, raw), raw)


class _BrokenStdout:
    def write(self, s):
        raise BrokenPipeError(32, "stdout gone")

    def flush(self):
        pass


def _fake_termios():
    calls = []
    t = types.ModuleType("termios")
    t.TCSADRAIN, t.TCSAFLUSH = 1, 2
    t.tcgetattr = lambda fd: calls.append(("tcgetattr", fd)) or ["saved"]
    t.tcsetattr = lambda fd, when, attrs: calls.append(("tcsetattr", fd, when, attrs))
    tt = types.ModuleType("tty")
    tt.setraw = lambda fd: calls.append(("setraw", fd))
    return t, tt, calls


class TestPosixRawModeCleanup(unittest.TestCase):
    RM = keyboard._PosixRawMode

    def setUp(self):
        # __exit__ waits LATE_INPUT_WAIT for late terminal reports; not here.
        p = mock.patch.object(keyboard.time, "sleep")
        self.sleep = p.start()
        self.addCleanup(p.stop)

    def test_exit_restores_termios_when_stdout_write_fails(self):
        t, tt, calls = _fake_termios()
        rm = self.RM(fd=7)
        rm.saved = ["saved"]                    # as __enter__ leaves it
        with mock.patch.dict(sys.modules, {"termios": t, "tty": tt}), \
                mock.patch.object(sys, "stdout", _BrokenStdout()):
            with self.assertRaises(BrokenPipeError):
                rm.__exit__(None, None, None)
        self.assertEqual(calls, [("tcsetattr", 7, 2, ["saved"])])
        self.sleep.assert_not_called()          # EXIT never reached the terminal

    def test_exit_waits_then_restores_with_tcsaflush(self):
        # A mouse release sent while a quit fade ran used to reach the shell
        # prompt as "0;79;57m". Exit waits for late reports, then restores
        # the saved termios with TCSAFLUSH, which drops the input queue.
        t, tt, calls = _fake_termios()
        with mock.patch.dict(sys.modules, {"termios": t, "tty": tt}), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.RM(fd=7):
                pass
        self.sleep.assert_called_once_with(self.RM.LATE_INPUT_WAIT)
        self.assertEqual(calls, [("tcgetattr", 7), ("setraw", 7),
                                 ("tcsetattr", 7, 2, ["saved"])])

    def test_exit_restores_even_when_the_wait_is_interrupted(self):
        t, tt, calls = _fake_termios()
        self.sleep.side_effect = KeyboardInterrupt
        with mock.patch.dict(sys.modules, {"termios": t, "tty": tt}), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                with self.RM(fd=7):
                    pass
        self.assertEqual(calls[-1], ("tcsetattr", 7, 2, ["saved"]))

    def test_enter_undoes_raw_mode_when_stdout_write_fails(self):
        t, tt, calls = _fake_termios()
        with mock.patch.dict(sys.modules, {"termios": t, "tty": tt}), \
                mock.patch.object(sys, "stdout", _BrokenStdout()):
            with self.assertRaises(BrokenPipeError):
                self.RM(fd=7).__enter__()
        # TCSADRAIN: type-ahead survives a failed start.
        self.assertEqual(calls, [("tcgetattr", 7), ("setraw", 7),
                                 ("tcsetattr", 7, 1, ["saved"])])


class _StubK32:
    """kernel32 stand-in for ConsoleRawMode: records SetConsoleMode calls."""

    def __init__(self):
        self.set_calls = []

    def GetStdHandle(self, which):
        return 111 if which == kw.STD_IN else 222

    def GetConsoleMode(self, handle, mode_ptr):
        mode_ptr._obj.value = 0xAAAA if handle == 111 else 0xBBBB
        return 1

    def SetConsoleMode(self, handle, mode):
        self.set_calls.append((handle, mode))
        return 1


class TestWindowsRawModeCleanup(unittest.TestCase):
    def setUp(self):
        import ctypes
        from ctypes import wintypes
        self._saved_console = dict(kw._console)
        self.k32 = _StubK32()
        kw._console.clear()
        kw._console.update(k32=self.k32, ctypes=ctypes, wintypes=wintypes,
                           **kw._define_types(ctypes, wintypes))

    def tearDown(self):
        kw._console.clear()
        kw._console.update(self._saved_console)

    def test_exit_restores_modes_when_stdout_write_fails(self):
        import contextlib
        import io
        rm = kw.ConsoleRawMode()
        with contextlib.redirect_stdout(io.StringIO()):
            rm.__enter__()
        with mock.patch.object(sys, "stdout", _BrokenStdout()):
            with self.assertRaises(BrokenPipeError):
                rm.__exit__(None, None, None)
        self.assertEqual(self.k32.set_calls[-2:], [(111, 0xAAAA), (222, 0xBBBB)])

    def test_enter_restores_modes_when_stdout_write_fails(self):
        with mock.patch.object(sys, "stdout", _BrokenStdout()):
            with self.assertRaises(BrokenPipeError):
                kw.ConsoleRawMode().__enter__()
        self.assertEqual(self.k32.set_calls[-2:], [(111, 0xAAAA), (222, 0xBBBB)])


class TestWindowsBatchedRead(unittest.TestCase):
    """ReadConsoleInputW is asked for READ_BATCH records into one
    preallocated array; a stub that fills several per call must have them
    all delivered, in order, across console_read_key / console_pump_input."""

    def setUp(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.types = kw._define_types(ctypes, wintypes)
        self.REC = self.types["INPUT_RECORD"]
        self._saved_console = dict(kw._console)
        self._saved_msvcrt = kw._use_msvcrt[0]
        kw._use_msvcrt[0] = False
        kw._prev_buttons[0] = 0
        kw._pending.clear()
        self.wintypes = wintypes

    def tearDown(self):
        kw._console.clear()
        kw._console.update(self._saved_console)
        kw._use_msvcrt[0] = self._saved_msvcrt
        kw._pending.clear()

    def _key(self, vk=0, ch="\0", down=True):
        r = self.REC()
        r.EventType = kw._KEY_EVENT
        r.Event.KeyEvent.bKeyDown = 1 if down else 0
        r.Event.KeyEvent.wVirtualKeyCode = vk
        r.Event.KeyEvent.UnicodeChar = ch
        return r

    def _install(self, records, per_call):
        ctypes = self.ctypes
        test = self

        class K32:
            calls = []

            def GetStdHandle(self, which):
                return 111

            def WaitForSingleObject(self, h, ms):
                return kw._WAIT_OBJECT_0 if records else 0x102

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                test.assertEqual(count, kw.READ_BATCH)
                base = ctypes.addressof(rec_ptr._obj)
                size = ctypes.sizeof(test.REC)
                k = 0
                while records and k < min(per_call, count):
                    src = records.pop(0)
                    ctypes.memmove(base + k * size, ctypes.addressof(src), size)
                    k += 1
                n_ptr._obj.value = k
                K32.calls.append(k)
                return 1

        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=self.wintypes, **self.types)
        return K32

    def test_multi_record_batches_are_delivered_in_order(self):
        recs = [self._key(ch=c) for c in "abcdefg"]
        recs.insert(2, self._key(vk=0x26, down=False))        # key-up, skipped
        k32 = self._install(recs, per_call=3)
        self.assertEqual(kw.console_read_key(timeout=0.01), "a")
        self.assertEqual(list(kw._pending), ["b"])              # rest of the batch waits
        self.assertEqual(kw.console_pump_input(first_timeout=0.01), list("bcdefg"))
        self.assertEqual(k32.calls, [3, 3, 2])                  # 8 records in 3 reads
        self.assertEqual(kw._pending, kw._pending.__class__())

    def test_array_is_allocated_once_per_binding(self):
        self._install([self._key(ch="x"), self._key(ch="y")], per_call=1)
        b = kw._bind()
        arr1, ptr1, _ = kw._records(b)
        self.assertEqual(kw.console_read_key(timeout=0.01), "x")
        arr2, ptr2, _ = kw._records(b)
        self.assertIs(arr1, arr2)
        self.assertIs(ptr1, ptr2)
        self.assertEqual(len(arr1), kw.READ_BATCH)


if __name__ == "__main__":
    unittest.main()
