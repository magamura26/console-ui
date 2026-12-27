"""Keys a file manager needs that the readers used to drop or merge: Ctrl+\\,
Ctrl+digit, Alt+digit, Alt+punctuation, the numeric pad, held modifiers and
mouse modifiers on Windows. The console records and the byte sequences are
built here from the documented formats (KEY_EVENT_RECORD, the kitty keyboard
protocol); none was recorded from a terminal. ``Unchanged`` holds what
applications that ask for nothing get, which must stay as it is, and
``KittyFormsWithoutSwitches`` every kitty form that reads differently from
the decoder before these keys existed."""
import io
import os
import re
import subprocess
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

from console_ui import keyboard, keynames  # noqa: E402
from console_ui import keyboard_win as kw  # noqa: E402
from console_ui.actions import (ActionRegistry, Keymap, _reachable, key_text,  # noqa: E402
                                valid_key)
from console_ui.keyenc import Modes, encode_key  # noqa: E402

SHIFT, CTRL, RCTRL, ALT, ALTGR = 0x10, 0x08, 0x04, 0x02, 0x09
ENHANCED, NUMLOCK = 0x100, 0x20


def rec(vk, ch="\0", cks=0):
    return types.SimpleNamespace(wVirtualKeyCode=vk, dwControlKeyState=cks, UnicodeChar=ch)


def win(vk, ch="\0", cks=0):
    return kw.decode_key_record(rec(vk, ch, cks))


def posix(data):
    return keyboard.decode_bytes(bytearray(data), flush=True)


class Switches(unittest.TestCase):
    """Every test starts and ends with the switches off."""

    def setUp(self):
        self._off()
        self.addCleanup(self._off)

    def _off(self):
        keyboard.set_extended_keys(False)
        keyboard.set_keypad_names(False)
        keyboard.set_mod_events(False)
        keyboard.set_kitty_keys(False)


class Unchanged(Switches):
    def test_switches_are_off_by_default(self):
        code = ("from console_ui import keyboard as k\n"
                "print(k.get_extended_keys(), k.get_keypad_names(), k.get_mod_events(), "
                "k.get_kitty_keys())")
        out = subprocess.check_output([sys.executable, "-c", code], cwd=REPO, timeout=60)
        self.assertEqual(out.decode().split(), ["False"] * 4)

    def test_windows_characters_stay_characters(self):
        cases = [((0x31, "1", CTRL), "1"), ((0x31, "1", ALT), "1"), ((0xBA, ";", ALT), ";"),
                 ((0xDC, "\\", CTRL), "\\"), ((0xDC, "\\", ALT), "\\"),
                 ((0x6B, "+", 0), "+"), ((0x6D, "-", 0), "-"), ((0x6A, "*", 0), "*"),
                 ((0x6B, "+", SHIFT), "+"), ((0x6B, "+", ALT), "+"), ((0x6B, "\0", CTRL), None),
                 ((0x0D, "\r", ENHANCED), "ENTER"), ((0x0D, "\n", CTRL | ENHANCED), "CTRL_ENTER"),
                 ((0x41, "\x01", CTRL), "CTRL_A"), ((0x41, "a", ALT), "ALT_a"),
                 ((0x51, "@", ALTGR), "@"), ((0x32, "\u00b2", ALTGR), "\u00b2"),
                 ((0x32, "\0", ALTGR), None), ((0xDB, "\x1b", CTRL), "ESCAPE"),
                 ((0xDD, "\x1d", CTRL), None), ((0x20, " ", ALT), " "), ((0x10, "\0", SHIFT), None)]
        for args, want in cases:
            self.assertEqual(win(*args), want, args)

    def test_posix_names_stay(self):
        cases = {b"\x1c": "\x1c", b"\x1b[92;5u": "CTRL_\\", b"\x1b[49;5u": "CTRL_1",
                 b"\x1b1": "ALT_1", b"\x1b;": "ALT_;", b"+": "+", b"\r": "ENTER",
                 b"\x1b[13;5u": "CTRL_ENTER", b"\x1b[13;2u": "SHIFT_ENTER",
                 b"\x1b[127;5u": "CTRL_BACKSPACE", b"\x1b[49;6u": "CTRL_1"}
        for raw, want in cases.items():
            self.assertEqual(posix(raw), [want], raw)

    def test_msvcrt(self):
        self.assertEqual(kw.decode("\x1c"), "\x1c")

    def test_no_kitty_request(self):
        RM = keyboard._PosixRawMode
        self.assertNotIn("\x1b[>", RM(fd=0).enter_sequence())
        self.assertNotIn("\x1b[>", RM.ENTER + RM.ENTER_HOVER + RM.ENTER_INLINE)


class KittyFormsWithoutSwitches(Switches):
    """The complete list of forms that read differently from the decoder
    before these keys were named, all switches off (old reading in the
    comments). A terminal sends them only after a kitty protocol request."""

    def _check(self, cases):
        for raw, want in cases.items():
            self.assertEqual(posix(raw), want, raw)

    def test_associated_text(self):
        self._check({b"\x1b[32;;97u": ["a"],                  # " "
                     b"\x1b[0;;97u": ["a"],                   # UNKNOWN
                     b"\x1b[0;;97:98u": [("PASTE", "ab")],    # UNKNOWN
                     b"\x1b[97;5;97u": ["CTRL_A"],            # the same: Ctrl wins
                     b"\x1b[1;;55296u": ["UNKNOWN"]})         # CTRL_A

    def test_shifted_character(self):
        self._check({b"\x1b[49:33;2u": ["!"],                 # "1"
                     b"\x1b[49:33;4u": ["ALT_!"]})            # ALT_1

    def test_keypad_codes(self):                              # all UNKNOWN
        plain = list("0123456789") + [
            ".", "/", "*", "-", "+", "ENTER", "=", ",", "LEFT", "RIGHT", "UP", "DOWN",
            "PGUP", "PGDN", "HOME", "END", "INSERT", "DELETE"]
        self.assertEqual(len(plain), 57426 - 57399 + 1)
        self._check({b"\x1b[%du" % (57399 + i): [k] for i, k in enumerate(plain)})
        self._check({b"\x1b[57417;5u": ["CTRL_LEFT"], b"\x1b[57413;5u": ["CTRL_+"],
                     b"\x1b[57427u": ["UNKNOWN"]})

    def test_modifier_and_lock_keys(self):                    # all UNKNOWN
        self._check({b"\x1b[%du" % cp: []
                     for cp in list(range(57441, 57455)) + [57358, 57359, 57360]})
        self._check({b"\x1b[57441;2u": [], b"\x1b[57440u": ["UNKNOWN"],
                     b"\x1b[57455u": ["UNKNOWN"], b"\x1b[57361u": ["UNKNOWN"]})

    def test_kind_of_event(self):
        self._check({b"\x1b[1;5:1C": ["CTRL_RIGHT"],          # UNKNOWN
                     b"\x1b[1;5:2C": ["CTRL_RIGHT"],          # UNKNOWN
                     b"\x1b[3;:1~": ["DELETE"],               # UNKNOWN
                     b"\x1b[97;:1u": ["a"],                   # UNKNOWN
                     b"\x1b[1;5:3C": [],                      # UNKNOWN
                     b"\x1b[97;5:3u": [],                     # CTRL_A
                     b"\x1b[57361;1:3u": []})                 # UNKNOWN

    def test_shift_backspace(self):                           # SHIFT_BACKSPACE
        self._check({b"\x1b[127;2u": ["BACKSPACE"], b"\x1b[127;130u": ["BACKSPACE"],
                     b"\x1b[8;2u": ["BACKSPACE"],
                     b"\x1b[127;6u": ["CTRL_SHIFT_BACKSPACE"]})
        self.assertEqual(win(0x08, "\x08", SHIFT), "BACKSPACE")


class _Screen:
    """The kitty keyboard stacks of a terminal, one per screen, as the
    escape strings move them."""

    def __init__(self):
        self.stacks, self.alt, self.log = [["shell"], []], 0, []

    def write(self, s):
        for m in re.finditer(r"\x1b\[(\?1049h|\?1049l|>(\d+)u|<u)", s):
            if m.group(1).startswith("?"):
                self.alt = int(m.group(1).endswith("h"))
            elif m.group(2):
                self.stacks[self.alt].append(int(m.group(2)))
                self.log.append("push")
            else:
                if self.stacks[self.alt]:
                    self.stacks[self.alt].pop()
                self.log.append("pop")
        return len(s)

    def flush(self):
        pass


class KittySwitch(Switches):
    RM = keyboard._PosixRawMode

    def _raw(self, height=24, **kw_):
        """A RawMode that enters and exits without a tty, and its screen."""
        scr, raw = _Screen(), self.RM(fd=0, **kw_)
        tio = types.SimpleNamespace(tcgetattr=lambda fd: [0], tcsetattr=lambda *a: None,
                                    TCSADRAIN=1, TCSAFLUSH=2)
        for p in (mock.patch.dict(sys.modules, {
                      "termios": tio, "tty": types.SimpleNamespace(setraw=lambda fd: None)}),
                  mock.patch.object(sys, "stdout", scr),
                  mock.patch.object(keyboard, "query_cursor_pos", return_value=(1, 1)),
                  mock.patch.object(self.RM, "_height", return_value=height),
                  mock.patch.object(self.RM, "LATE_INPUT_WAIT", 0)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(keyboard._raw_on.__setitem__, 0, keyboard._raw_on[0])
        return raw, scr

    def test_every_enter_pushes_and_every_exit_pops(self):
        keyboard.set_kitty_keys(True)
        for kw_, height, alt in (({}, 24, 1), ({"kitty": True}, 24, 1), ({"plain": True}, 24, 0),
                                 ({"plain": True, "kitty": True}, 24, 0), ({"inline": 5}, 24, 0),
                                 ({"inline": 5}, 1, 1), ({"inline": 5, "kitty": True}, 1, 1)):
            raw, scr = self._raw(height, **kw_)
            for _ in ("start", "resume", "resume"):
                raw.__enter__()
                self.assertEqual(scr.alt, alt)
                want = [["shell"], []]
                want[alt].append(29)
                self.assertEqual(scr.stacks, want, kw_)
                raw.__exit__()                       # suspend, suspend, quit
                self.assertEqual(scr.stacks, [["shell"], []], kw_)
            self.assertEqual(scr.log.count("push"), scr.log.count("pop"), kw_)

    def test_flags_follow_the_modifier_events_at_each_enter(self):
        keyboard.set_kitty_keys(True)
        raw, scr = self._raw()
        for on, flags in ((False, 29), (True, 31), (False, 29)):
            keyboard.set_mod_events(on)
            with raw:
                self.assertEqual(scr.stacks[1], [flags])

    def test_plain_exit_pops_what_its_enter_pushed(self):
        raw, scr = self._raw(plain=True)
        keyboard.set_kitty_keys(True)
        raw.__enter__()
        keyboard.set_kitty_keys(False)
        raw.__exit__()
        self.assertEqual(scr.log, ["push", "pop"])
        raw.__enter__()
        keyboard.set_kitty_keys(True)
        raw.__exit__()
        self.assertEqual(scr.log, ["push", "pop"])

    def test_sequences(self):
        RM = self.RM
        self.assertEqual(RM(fd=0).enter_sequence(), RM.ENTER)
        self.assertEqual(RM(fd=0, kitty=True).enter_sequence(), RM.ENTER + "\x1b[>1u")
        self.assertEqual(RM(fd=0, plain=True).enter_sequence(), "")
        self.assertEqual(RM(fd=0, plain=True).exit_sequence(), "")
        keyboard.set_kitty_keys(True)
        self.assertTrue(keyboard.get_kitty_keys())
        self.assertEqual(RM(fd=0, focus=True).enter_sequence(),
                         RM.ENTER + "\x1b[>29u" + RM.FOCUS_ON)
        self.assertEqual(RM(fd=0, kitty=True).enter_sequence(), RM.ENTER + "\x1b[>29u")
        self.assertEqual(RM(fd=0).exit_sequence(), RM.EXIT)
        self.assertEqual(RM(fd=0, plain=True).exit_sequence(), "\x1b[<u")

    def test_nothing_on_windows(self):
        keyboard.set_kitty_keys(True)
        out = []
        with mock.patch.object(kw, "_write", out.append):
            modes = kw._ScreenModes()
            modes._enter_output(True)
            modes._exit_output()
        self.assertEqual(out, [kw.ENTER_SEQ, kw.EXIT_SEQ])


@unittest.skipIf(sys.platform == "win32", "the POSIX reader (select on a pipe)")
class SkippedInputKeepsWatching(Switches):
    """A blocking read that got only input that reports nothing (a key
    release) still returns for the wake pipe and for a reader fd."""

    def setUp(self):
        super().setUp()
        self.fds = []
        self.stdin, self.keys = self._pipe()
        self.wake, self.poke = self._pipe()
        os.set_blocking(self.wake, False)
        keyboard._reset()
        self.addCleanup(keyboard._reset)

    def _pipe(self):
        pair = os.pipe()
        for fd in pair:
            self.addCleanup(os.close, fd)
        return pair

    def _blocked(self, read, then):
        """``read()`` in a thread; ``then()`` once it blocks. Its result; a
        key ends a read that hangs, so a failure does not."""
        got = []
        t = threading.Thread(target=lambda: got.append(read()), daemon=True)
        t.start()
        time.sleep(0.15)
        self.assertEqual(got, [])
        then()
        t.join(1.0)
        hung = t.is_alive()
        if hung:
            os.write(self.keys, b"x")
            t.join(5.0)
        self.assertFalse(hung, "the read did not see the wake")
        return got[0]

    def test_wake_pipe(self):
        keyboard.set_wake_fd(self.wake)
        self.addCleanup(keyboard.set_wake_fd, None)
        for raw in (b"\x1b[97;1:3u", b"\x1b[57441;2u", b"\x1b]11;rgb:0/0/0\x07"):
            os.write(self.keys, raw)
            self.assertEqual(self._blocked(lambda: keyboard.pump_input(self.stdin, None),
                                           lambda: os.write(self.poke, b"\0")), [], raw)

    def test_reader_fd(self):
        keyboard.set_reader_fds([self.wake])
        self.addCleanup(keyboard.set_reader_fds, ())
        os.write(self.keys, b"\x1b[97;1:3u")
        self.assertEqual(self._blocked(lambda: keyboard.pump_input(self.stdin, None),
                                       lambda: os.write(self.poke, b"\0")), [])
        self.assertEqual(keyboard.take_ready_fds(), [self.wake])

    def test_the_next_key_still_ends_the_read(self):
        keyboard.set_wake_fd(self.wake)
        self.addCleanup(keyboard.set_wake_fd, None)
        os.write(self.keys, b"\x1b[97;1:3u")
        self.assertEqual(self._blocked(lambda: keyboard.pump_input(self.stdin, None),
                                       lambda: os.write(self.keys, b"b")), ["b"])
        os.write(self.keys, b"\x1b[97;1:3u")
        self.assertEqual(self._blocked(lambda: keyboard.read_key(self.stdin),
                                       lambda: os.write(self.keys, b"c")), "c")

    def test_modifier_events_through_the_reader(self):
        keyboard.set_mod_events(True)
        os.write(self.keys, b"\x1b[57442;5u\x1b[57448;5u\x1b[Oa")
        self.assertEqual(keyboard.pump_input(self.stdin, 1.0),
                         [("MODS", keyboard.MOD_CTRL), ("MODS", 0), "FOCUS_OUT", "a"])


class WindowsNames(Switches):
    def test_keys_without_a_character_get_their_name(self):
        self.assertEqual(win(0xDC, "\x1c", CTRL), "CTRL_BACKSLASH")
        self.assertEqual(win(0xDC, "\x1c", RCTRL), "CTRL_BACKSLASH")
        for d in "0123456789":
            self.assertEqual(win(ord(d), "\0", CTRL), "CTRL_" + d)
            self.assertEqual(win(ord(d), "\0", ALT), "ALT_" + d)
        self.assertEqual(win(0x36, "\x1e", CTRL | SHIFT), "CTRL_6")

    def test_extended(self):
        keyboard.set_extended_keys(True)
        cases = [((0x31, "1", CTRL), "CTRL_1"), ((0x31, "1", ALT), "ALT_1"),
                 ((0x31, "!", ALT | SHIFT), "ALT_!"), ((0xBA, ";", ALT), "ALT_;"),
                 ((0xDC, "\\", ALT), "ALT_\\"), ((0xDC, "\\", CTRL), "CTRL_BACKSLASH"),
                 ((0xBF, "/", ALT), "ALT_/"), ((0x33, "\x1b", CTRL), "CTRL_3"),
                 # unaffected: letters, AltGr, Alt codes on the numeric pad, Alt+Space
                 ((0x41, "a", ALT), "ALT_a"), ((0x41, "\x01", CTRL), "CTRL_A"),
                 ((0x51, "@", ALTGR), "@"), ((0x61, "1", ALT | NUMLOCK), "1"),
                 ((0x20, " ", ALT), " "), ((0x31, "1", 0), "1"), ((0x31, "!", SHIFT), "!")]
        for args, want in cases:
            self.assertEqual(win(*args), want, args)
        self.assertEqual(kw.decode("\x1c"), "CTRL_BACKSLASH")

    def test_ctrl_shift_digit(self):
        both = CTRL | SHIFT
        for vk, ch in ((0x31, "\0"), (0x31, "!"), (0x32, "\0"), (0x36, "\x1e")):
            keyboard.set_extended_keys(True)
            self.assertEqual(win(vk, ch, both), "CTRL_SHIFT_" + chr(vk))
            self.assertEqual(win(vk, "\0", CTRL), "CTRL_" + chr(vk))
            keyboard.set_extended_keys(False)
            self.assertEqual(win(vk, ch, both), "!" if ch == "!" else "CTRL_" + chr(vk))

    def test_keypad(self):
        keyboard.set_keypad_names(True)
        cases = [((0x6B, "+", NUMLOCK), "KP_PLUS"), ((0x6D, "-", 0), "KP_MINUS"),
                 ((0x6A, "*", 0), "KP_STAR"), ((0x0D, "\r", ENHANCED), "KP_ENTER"),
                 ((0x6B, "\0", CTRL), "CTRL_KP_PLUS"), ((0x6B, "+", SHIFT), "SHIFT_KP_PLUS"),
                 ((0x6D, "-", ALT), "ALT_KP_MINUS"),
                 ((0x0D, "\n", CTRL | ENHANCED), "CTRL_KP_ENTER"),
                 # the main keyboard's keys, and the pad's digits
                 ((0xBB, "+", SHIFT), "+"), ((0xBD, "-", 0), "-"), ((0x38, "*", SHIFT), "*"),
                 ((0x0D, "\r", 0), "ENTER"), ((0x61, "1", NUMLOCK), "1")]
        for args, want in cases:
            self.assertEqual(win(*args), want, args)

    def test_mouse_modifiers(self):
        def ev(cks, flags=0, state=1):
            pos = types.SimpleNamespace(X=4, Y=2)
            return kw.decode_mouse(types.SimpleNamespace(
                dwMousePosition=pos, dwButtonState=state, dwControlKeyState=cks,
                dwEventFlags=flags))

        self.addCleanup(kw._prev_buttons.__setitem__, 0, 0)
        for cks, mods in ((SHIFT, keyboard.MOD_SHIFT), (ALT, keyboard.MOD_ALT),
                          (0x01, keyboard.MOD_ALT), (CTRL, keyboard.MOD_CTRL),
                          (RCTRL | SHIFT, keyboard.MOD_CTRL | keyboard.MOD_SHIFT)):
            kw._prev_buttons[0] = 0
            for got, want in ((ev(cks), ("MOUSE_DOWN", 4, 2, 0)),
                              (ev(cks, 1), ("MOUSE_DRAG", 4, 2, 0)),
                              (ev(cks, 0, 0), ("MOUSE_UP", 4, 2, 0)),
                              (ev(cks, 4, 120 << 16), ("MOUSE_WHEEL_UP", 4, 2, None))):
                self.assertEqual(got, want)
                self.assertEqual(got.mods, mods)
        kw._prev_buttons[0] = 0
        plain = ev(NUMLOCK | 0x80)                       # lock keys are not modifiers
        self.assertIs(type(plain), tuple)
        self.assertIsNone(ev(CTRL, 1, 0))                # silent motion stays silent


class PosixNames(Switches):
    def test_extended(self):
        keyboard.set_extended_keys(True)
        self.assertEqual(posix(b"\x1c\x1b[92;5u\x1b[28u"), ["CTRL_BACKSLASH"] * 3)
        self.assertEqual(posix(b"\x1b[49;5u\x1b1\x1b\\"), ["CTRL_1", "ALT_1", "ALT_\\"])

    def test_ctrl_shift_digit(self):
        raw = b"\x1b[49;6u\x1b[49:33;6u\x1b[57:40;134u"          # the last: Num Lock on
        self.assertEqual(posix(raw), ["CTRL_1", "CTRL_1", "CTRL_9"])
        keyboard.set_extended_keys(True)
        self.assertEqual(posix(raw), ["CTRL_SHIFT_1", "CTRL_SHIFT_1", "CTRL_SHIFT_9"])
        self.assertEqual(posix(b"\x1b[49;5u\x1b[97;6u\x1b[9;2u"), ["CTRL_1", "CTRL_A", "BACKTAB"])

    def test_keypad(self):
        keyboard.set_keypad_names(True)
        self.assertEqual(posix(b"\x1b[57413;129;43u\x1b[57412u\x1b[57411u\x1b[57414u"),
                         ["KP_PLUS", "KP_MINUS", "KP_STAR", "KP_ENTER"])
        self.assertEqual(posix(b"\x1b[57413;5u\x1b[57413;2u\x1b[57414;5u"),
                         ["CTRL_KP_PLUS", "SHIFT_KP_PLUS", "CTRL_KP_ENTER"])
        self.assertEqual(posix(b"+\x1b[43u\x1b[57410u\x1b[57400;129;49u"), ["+", "+", "/", "1"])

    def test_text_arrives_as_text_under_the_full_request(self):
        for raw, want in ((b"\x1b[97;;97u", "a"), (b"\x1b[97:65;2;65u", "A"),
                          (b"\x1b[97:65;65;65u", "A"),               # Caps Lock
                          (b"\x1b[49:33;2;33u", "!"), (b"\x1b[49:33;2u", "!"),
                          (b"\x1b[113;;64u", "@"),                   # AltGr+Q
                          (b"\x1b[32;1;32u", " "), (b"\x1b[0;;20320u", "\u4f60"),
                          (b"\x1b[59:58;4u", "ALT_:"), (b"\x1b[13;129u", "ENTER"),
                          (b"\x1b[97:65;6u", "CTRL_A"), (b"\x1b[49:33;6u", "CTRL_1")):
            self.assertEqual(posix(raw), [want], raw)
        self.assertEqual(posix(b"\x1b[0;;20320:22909u"), [("PASTE", "\u4f60\u597d")])
        self.assertEqual(posix(b"\x1b[97;;55296u"), ["UNKNOWN"])
        self.assertEqual(posix(b"\x1b[97;;9999999u"), ["UNKNOWN"])

    def test_releases_are_no_keys(self):
        self.assertEqual(posix(b"\x1b[97;1:3u\x1b[1;5:3C\x1b[3;1:3~\x1b[57413;1:3u"), [])
        self.assertEqual(posix(b"\x1b[97;5:1u\x1b[1;5:1C\x1b[1;5:2C"),
                         ["CTRL_A", "CTRL_RIGHT", "CTRL_RIGHT"])

    def test_request(self):
        with mock.patch.object(keyboard.sys, "platform", "linux"):
            self.assertEqual(keyboard.kitty_keys(), "\x1b[>29u")
            self.assertEqual(keyboard.kitty_keys(False), "\x1b[<u")
            keyboard.set_mod_events(True)
            out = io.StringIO()
            self.assertEqual(keyboard.kitty_keys(True, out), "\x1b[>31u")
            self.assertEqual(out.getvalue(), "\x1b[>31u")
        with mock.patch.object(keyboard.sys, "platform", "win32"):
            out = io.StringIO()
            self.assertEqual(keyboard.kitty_keys(True, out), "")
            self.assertEqual(out.getvalue(), "")


class ModEvents(Switches):
    S, A, C = keyboard.MOD_SHIFT, keyboard.MOD_ALT, keyboard.MOD_CTRL

    def test_posix(self):
        raw = (b"\x1b[57442;5u"                          # Ctrl down
               b"\x1b[57441;6u\x1b[57441;6:2u"           # Shift down, repeats
               b"\x1b[57442;2:3u\x1b[57441;1:3u"         # Ctrl up, Shift up
               b"\x1b[57443;131u\x1b[57443;129:3u"       # Alt, Num Lock on
               b"\x1b[57444;9u\x1b[57358;65u")           # Super, Caps Lock: nothing
        self.assertEqual(posix(raw[:-len(b"\x1b[57358;65u")]), [])
        keyboard.set_mod_events(True)
        self.assertEqual(posix(raw), [("MODS", b) for b in (
            self.C, self.C | self.S, self.S, 0, self.A, 0)])
        self.assertEqual(posix(b"\x1b[57441;1u"), [("MODS", self.S)])   # bit not reported

    def test_posix_reports_changes_only(self):
        keyboard.set_mod_events(True)
        self.assertEqual(posix(b"\x1b[57442;5u\x1b[57448;5u"), [("MODS", self.C)])
        self.assertEqual(posix(b"\x1b[57442;5:3u"), [])          # the right one is still down
        self.assertEqual(posix(b"\x1b[57448;1:3u"), [("MODS", 0)])
        self.assertEqual(posix(b"\x1b[57448;1:3u"), [])

    def test_posix_focus_out_lets_go(self):
        keyboard.set_mod_events(True)
        self.assertEqual(posix(b"\x1b[57443;3u\x1b[Ox"),
                         [("MODS", self.A), ("MODS", 0), "FOCUS_OUT", "x"])
        self.assertEqual(posix(b"\x1b[O\x1b[I"), ["FOCUS_OUT", "FOCUS_IN"])
        self.assertEqual(posix(b"\x1b[57443;3u"), [("MODS", self.A)])
        keyboard.set_mod_events(False)
        self.assertEqual(posix(b"\x1b[O"), ["FOCUS_OUT"])

    def _read(self, records):
        """What the console backend returns for ``records`` (each a function
        that fills one real INPUT_RECORD), one ReadConsoleInputW each."""
        import ctypes
        from ctypes import wintypes

        queue = list(records)

        class K32:
            def GetStdHandle(self, which):
                return 1

            def WaitForSingleObject(self, h, ms):
                return 0 if queue else 0x102

            def ReadConsoleInputW(self, h, rec_ptr, count, n_ptr):
                queue.pop(0)(rec_ptr._obj)
                n_ptr._obj.value = 1
                return 1

        saved, pending = dict(kw._console), list(kw._pending)

        def restore():
            kw._console.clear()
            kw._console.update(saved)
            kw._recbuf.clear()
            kw._pending.clear()
            kw._pending.extend(pending)

        self.addCleanup(restore)
        kw._console.clear()
        kw._console.update(k32=K32(), ctypes=ctypes, wintypes=wintypes,
                           **kw._define_types(ctypes, wintypes))
        kw._pending.clear()
        out = []
        while True:
            ev = kw.console_read_key(None, 0)
            if ev is None:
                return out
            out.append(ev)

    @staticmethod
    def _key(vk, down, cks, ch="\0"):
        def fill(r):
            r.EventType = 1
            ke = r.Event.KeyEvent
            ke.bKeyDown, ke.wRepeatCount, ke.wVirtualKeyCode = down, 1, vk
            ke.UnicodeChar, ke.dwControlKeyState = ch, cks
        return fill

    @staticmethod
    def _focus(r):
        r.EventType = 0x10

    def _session(self):
        k = self._key
        return [k(0x11, 1, CTRL), k(0x11, 1, CTRL), k(0x74, 1, CTRL), k(0x74, 0, CTRL),
                k(0x10, 1, CTRL | SHIFT), k(0x11, 0, SHIFT), k(0x10, 0, 0),
                k(0x12, 1, ALT), k(0x41, 1, 0, "a"),      # the Alt release went elsewhere
                k(0x12, 1, ALT), self._focus]

    def test_windows(self):
        self.assertEqual(self._read(self._session()), ["CTRL_F5", "a"])
        keyboard.set_mod_events(True)
        S, A, C = self.S, self.A, self.C
        self.assertEqual(self._read(self._session()), [
            ("MODS", C), "CTRL_F5", ("MODS", C | S), ("MODS", S), ("MODS", 0),
            ("MODS", A), ("MODS", 0), "a", ("MODS", A), ("MODS", 0)])


class Tables(Switches):
    def test_fallback(self):
        for name, want in (("KP_PLUS", "+"), ("KP_MINUS", "-"), ("KP_STAR", "*"),
                           ("KP_ENTER", "ENTER"), ("CTRL_KP_ENTER", "CTRL_ENTER"),
                           ("SHIFT_KP_ENTER", "SHIFT_ENTER"), ("SHIFT_KP_PLUS", "+"),
                           ("CTRL_KP_PLUS", "CTRL_+"), ("+", None), ("ENTER", None),
                           ("KP_7", None), ("CTRL_A", None), (("MODS", 4), None)):
            self.assertEqual(keynames.keypad_fallback(name), want, name)

    def test_encoder_knows_every_name(self):
        for name, plain, code in (("KP_PLUS", b"+", 57413), ("KP_MINUS", b"-", 57412),
                                  ("KP_STAR", b"*", 57411), ("KP_ENTER", b"\r", 57414)):
            self.assertIn(name, keynames.KEYPAD_KEYS)
            self.assertEqual(encode_key(name), plain)
            self.assertEqual(encode_key(name, Modes(kitty_flags=8)), b"\x1b[%du" % code)
            self.assertEqual(encode_key("CTRL_" + name, Modes(kitty_flags=9)),
                             b"\x1b[%d;5u" % code)
        self.assertEqual(encode_key("KP_STAR", Modes(keypad=True)), b"\x1bOj")
        self.assertEqual(encode_key("CTRL_BACKSLASH"), b"\x1c")
        self.assertEqual(encode_key("CTRL_BACKSLASH", Modes(kitty_flags=1)), b"\x1b[92;5u")
        self.assertEqual(encode_key("BACKSLASH"), b"")
        self.assertEqual(encode_key(("MODS", 4)), b"")

    def test_round_trip(self):
        keyboard.set_extended_keys(True)
        keyboard.set_keypad_names(True)
        names = ["CTRL_BACKSLASH", "CTRL_1", "CTRL_SHIFT_1", "ALT_1", "ALT_;"]
        for pad in keynames.KEYPAD_KEYS:
            names += [pad, "CTRL_" + pad, "ALT_" + pad, "SHIFT_" + pad, "CTRL_ALT_" + pad]
        for name in names:
            self.assertEqual(posix(encode_key(name, Modes(kitty_flags=9))), [name])
        for name in ("CTRL_BACKSLASH", "ALT_1", "ALT_;"):
            self.assertEqual(posix(encode_key(name)), [name])

    def test_key_strings(self):
        for name, text in (("KP_PLUS", "Num+"), ("CTRL_KP_STAR", "Ctrl+Num*"),
                           ("KP_ENTER", "NumEnter"), ("CTRL_BACKSLASH", "Ctrl+\\"),
                           ("CTRL_1", "Ctrl+1"), ("ALT_;", "Alt+;"),
                           ("CTRL_SHIFT_1", "Ctrl+Shift+1")):
            self.assertTrue(valid_key(name), name)
            self.assertEqual(key_text(name), text)
        for bad in ("KP_", "KP_a", "PAGE_UP", "CTRL_KP_"):
            self.assertFalse(valid_key(bad), bad)

    def _unreachable(self, keys, *args, **kw_):
        r = ActionRegistry()
        r.add("app.x", keys=keys)
        return [k for k, _ids in Keymap(r).unreachable(*args, classes=[], **kw_)]

    def test_unreachable(self):
        self.assertEqual(self._unreachable("KP_PLUS", "linux"), ["KP_PLUS"])
        self.assertEqual(self._unreachable("KP_PLUS", "win32"), [])
        self.assertEqual(self._unreachable("KP_PLUS", "linux", kitty=True), [])
        keys = ("CTRL_1", "ALT_1", "ALT_;", "CTRL_ENTER", "CTRL_BACKSLASH", "CTRL_KP_ENTER",
                "CTRL_TAB", "CTRL_SHIFT_P")
        self.assertEqual(self._unreachable(keys, "win32"),
                         ["ALT_1", "ALT_;", "CTRL_SHIFT_P", "CTRL_TAB"])
        self.assertEqual(self._unreachable(keys, "win32", extended=True),
                         ["CTRL_SHIFT_P", "CTRL_TAB"])
        self.assertEqual(self._unreachable(keys, "win32", kitty=True),      # POSIX only
                         ["ALT_1", "ALT_;", "CTRL_SHIFT_P", "CTRL_TAB"])
        self.assertEqual(self._unreachable(keys, "linux"),
                         ["CTRL_1", "CTRL_BACKSLASH", "CTRL_ENTER", "CTRL_KP_ENTER",
                          "CTRL_SHIFT_P", "CTRL_TAB"])
        self.assertEqual(self._unreachable(keys, "linux", kitty=True, extended=True),
                         ["CTRL_SHIFT_P"])

    def test_only_the_four_pad_names_are_reachable(self):
        for plat, kitty in (("win32", False), ("linux", True)):
            for name in keynames.KEYPAD_KEYS:
                self.assertTrue(_reachable(name, plat, kitty), name)
                self.assertTrue(_reachable("CTRL_" + name, plat, kitty), name)
            for name in ("KP_DIVIDE", "KP_7", "KP_FOO", "CTRL_KP_DIVIDE"):
                self.assertFalse(_reachable(name, plat, kitty), name)

    def test_reachable_follows_the_switches(self):
        self.assertTrue(_reachable("\x1c", "linux"))
        self.assertFalse(_reachable("\x1c", "linux", extended=True))
        self.assertFalse(_reachable("\x1c", "win32"))
        self.assertTrue(_reachable("CTRL_SHIFT_1", "win32", extended=True))
        self.assertTrue(_reachable("CTRL_SHIFT_1", "linux", kitty=True, extended=True))
        for args in (("win32",), ("linux",), ("linux", True), ("linux", False, True)):
            self.assertFalse(_reachable("CTRL_SHIFT_1", *args), args)
        self.assertFalse(_reachable("SHIFT_BACKSPACE", "linux", kitty=True))
        self.assertTrue(_reachable("CTRL_BACKSPACE", "linux", kitty=True))


if __name__ == "__main__":
    unittest.main()
