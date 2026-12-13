"""
Tests for console_ui/keyenc.py, mouse, paste and focus (conmux group U2.2):
X10 / 1000 / 1002 / 1003 reports in the byte and SGR (1006) encodings and
which events each mode asks for, bracketed paste with ``ESC [ 201 ~`` kept out
of the text, ESC removed when bracketing is off, and focus events (1004). Key
tables are in test_conui_keyenc.py, the round-trip fuzz in
test_conui_keyenc_fuzz.py.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import keyboard  # noqa: E402
from console_ui.keyenc import (Modes, encode_focus, encode_key,  # noqa: E402
                               encode_mouse, encode_paste)

E = b"\x1b"
START = b"\x1b[200~"
END = b"\x1b[201~"

KINDS = ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG", "MOUSE_WHEEL_UP",
         "MOUSE_WHEEL_DOWN", "MOUSE_MOVE")


def decode(data):
    return keyboard.decode_bytes(bytearray(data), flush=True)


def ev(kind, x=3, y=2):
    btn = 0 if kind in ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG") else None
    return (kind, x, y, btn)


# kinds each tracking mode reports
REPORTED = {
    0: (),
    9: ("MOUSE_DOWN",),
    1000: ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"),
    1002: ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN",
           "MOUSE_DRAG"),
    1003: KINDS,
}


class TestMouseSgr(unittest.TestCase):
    def modes(self, mode=1003):
        return Modes(mouse_mode=mode, mouse_sgr=True)

    def test_table(self):
        m = self.modes()
        table = [
            (("MOUSE_DOWN", 9, 4, 0), E + b"[<0;10;5M"),
            (("MOUSE_DOWN", 0, 0, 1), E + b"[<1;1;1M"),
            (("MOUSE_DOWN", 79, 23, 2), E + b"[<2;80;24M"),
            (("MOUSE_UP", 9, 4, 0), E + b"[<0;10;5m"),
            (("MOUSE_UP", 9, 4, 2), E + b"[<2;10;5m"),
            (("MOUSE_DRAG", 9, 4, 0), E + b"[<32;10;5M"),
            (("MOUSE_DRAG", 9, 4, 1), E + b"[<33;10;5M"),
            (("MOUSE_DRAG", 9, 4, 2), E + b"[<34;10;5M"),
            (("MOUSE_WHEEL_UP", 9, 4, None), E + b"[<64;10;5M"),
            (("MOUSE_WHEEL_DOWN", 9, 4, None), E + b"[<65;10;5M"),
            (("MOUSE_MOVE", 9, 4, None), E + b"[<35;10;5M"),
            # no 223 limit
            (("MOUSE_DOWN", 999, 1999, 0), E + b"[<0;1000;2000M"),
        ]
        for e, want in table:
            self.assertEqual(encode_mouse(e, m), want, e)

    def test_which_events_each_mode_asks_for(self):
        for mode, kinds in REPORTED.items():
            m = Modes(mouse_mode=mode, mouse_sgr=True)
            for k in KINDS:
                got = encode_mouse(ev(k), m)
                if k in kinds:
                    self.assertTrue(got.startswith(E + b"[<"), (mode, k))
                else:
                    self.assertEqual(got, b"", (mode, k))

    def test_sgr_also_applies_at_mode_9(self):
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 0, 0, 0),
                                      Modes(mouse_mode=9, mouse_sgr=True)),
                         E + b"[<0;1;1M")

    def test_decoder_reads_them_back(self):
        m = self.modes()
        for k in KINDS:
            e = ev(k, 12, 7)
            self.assertEqual(decode(encode_mouse(e, m)), [e], k)
        for btn in (0, 1, 2):
            for k in ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG"):
                e = (k, 100, 50, btn)
                self.assertEqual(decode(encode_mouse(e, m)), [e])

    def test_mode_zero_and_sgr_without_tracking_send_nothing(self):
        self.assertEqual(encode_mouse(ev("MOUSE_DOWN"), Modes()), b"")
        self.assertEqual(encode_mouse(ev("MOUSE_DOWN"), Modes(mouse_sgr=True)), b"")
        self.assertEqual(encode_mouse(ev("MOUSE_DOWN")), b"")


class TestMouseBytes(unittest.TestCase):
    """The pre-1006 encodings: ESC [ M, then 32 + code, 33 + x, 33 + y."""

    def test_normal_tracking_table(self):
        m = Modes(mouse_mode=1000)
        table = [
            (("MOUSE_DOWN", 0, 0, 0), E + b"[M !!"),
            (("MOUSE_DOWN", 0, 0, 1), E + b"[M!!!"),
            (("MOUSE_DOWN", 0, 0, 2), E + b'[M"!!'),
            (("MOUSE_DOWN", 9, 4, 0), E + b"[M " + bytes([33 + 9, 33 + 4])),
            # the release has no button: code 3
            (("MOUSE_UP", 0, 0, 0), E + b"[M#!!"),
            (("MOUSE_UP", 0, 0, 2), E + b"[M#!!"),
            (("MOUSE_WHEEL_UP", 0, 0, None), E + b"[M`!!"),
            (("MOUSE_WHEEL_DOWN", 0, 0, None), E + b"[Ma!!"),
        ]
        for e, want in table:
            self.assertEqual(encode_mouse(e, m), want, e)

    def test_motion_codes(self):
        self.assertEqual(encode_mouse(("MOUSE_DRAG", 0, 0, 0), Modes(mouse_mode=1002)),
                         E + b"[M@!!")
        self.assertEqual(encode_mouse(("MOUSE_MOVE", 0, 0, None), Modes(mouse_mode=1003)),
                         E + b"[MC!!")

    def test_x10_is_press_only(self):
        m = Modes(mouse_mode=9)
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 1, 2, 0), m),
                         E + b"[M " + bytes([34, 35]))
        for k in KINDS[1:]:
            self.assertEqual(encode_mouse(ev(k), m), b"", k)

    def test_the_largest_cell_that_fits_a_byte(self):
        m = Modes(mouse_mode=1000)
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 222, 222, 0), m),
                         E + b"[M " + bytes([255, 255]))
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 223, 0, 0), m), b"")
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 0, 223, 0), m), b"")

    def test_the_decoder_does_not_take_them_for_keys(self):
        # keyboard.py asks for 1006 and reads nothing else: the first event is
        # UNKNOWN, never a mouse tuple
        e = encode_mouse(("MOUSE_DOWN", 5, 5, 0), Modes(mouse_mode=1000))
        self.assertEqual(decode(e)[0], "UNKNOWN")

    def test_events_follow_the_same_filter_as_sgr(self):
        for mode, kinds in REPORTED.items():
            m = Modes(mouse_mode=mode)
            for k in KINDS:
                self.assertEqual(bool(encode_mouse(ev(k), m)), k in kinds, (mode, k))


class TestMouseInvalid(unittest.TestCase):
    def test_malformed_events_send_nothing(self):
        m = Modes(mouse_mode=1003, mouse_sgr=True)
        bad = [None, "MOUSE_DOWN", ("MOUSE_DOWN", 1, 2), ("MOUSE_DOWN", 1, 2, 0, 0),
               ["MOUSE_DOWN", 1, 2, 0], ("MOUSE_DOWN", -1, 2, 0),
               ("MOUSE_DOWN", 1, -2, 0), ("MOUSE_DOWN", 1.0, 2, 0),
               ("MOUSE_DOWN", True, 2, 0), ("MOUSE_DOWN", "1", 2, 0),
               ("MOUSE_DOWN", 1, 2, 3), ("MOUSE_DOWN", 1, 2, None),
               ("MOUSE_DOWN", 1, 2, -1), ("MOUSE_DOWN", 1, 2, True),
               ("MOUSE_DRAG", 1, 2, None), ("MOUSE_UP", 1, 2, 5),
               ("MOUSE_DOWN", 0x10000, 2, 0), ("PASTE", "x"), ("RESIZE", 1, 2, None),
               ("MOUSE_SIDEWAYS", 1, 2, 0), ("", 1, 2, 0)]
        for e in bad:
            self.assertEqual(encode_mouse(e, m), b"", e)

    def test_wheel_and_move_ignore_the_button_field(self):
        m = Modes(mouse_mode=1003, mouse_sgr=True)
        self.assertEqual(encode_mouse(("MOUSE_WHEEL_UP", 0, 0, 7), m),
                         encode_mouse(("MOUSE_WHEEL_UP", 0, 0, None), m))
        self.assertEqual(encode_mouse(("MOUSE_MOVE", 0, 0, 7), m),
                         encode_mouse(("MOUSE_MOVE", 0, 0, None), m))

    def test_key_names_are_not_mouse_events_and_back(self):
        self.assertEqual(encode_key(("MOUSE_DOWN", 1, 2, 0), Modes(mouse_mode=1000)), b"")
        self.assertEqual(encode_mouse("UP", Modes(mouse_mode=1000)), b"")


class TestPaste(unittest.TestCase):
    def test_plain_paste(self):
        self.assertEqual(encode_paste("hello"), b"hello")
        self.assertEqual(encode_paste("héllo €"), "héllo €".encode("utf-8"))

    def test_bracketed(self):
        m = Modes(bracketed_paste=True)
        self.assertEqual(encode_paste("hello", m), START + b"hello" + END)
        self.assertEqual(encode_paste("hé", m), START + b"h\xc3\xa9" + END)

    def test_line_breaks_are_what_enter_sends(self):
        for m in (Modes(), Modes(bracketed_paste=True)):
            body = encode_paste("a\nb\r\nc\rd", m)
            self.assertIn(b"a\rb\rc\rd", body)
            self.assertNotIn(b"\n", body)

    def test_the_end_marker_cannot_end_the_bracket(self):
        m = Modes(bracketed_paste=True)
        text = "echo hi\x1b[201~; rm -rf /\n"
        out = encode_paste(text, m)
        self.assertEqual(out, START + b"echo hi; rm -rf /\r" + END)
        self.assertEqual(out.count(END), 1)
        self.assertTrue(out.endswith(END))
        # what a decoder sees: one paste event holding the whole text
        self.assertEqual(decode(out), [("PASTE", "echo hi; rm -rf /\n")])

    def test_removal_cannot_join_a_new_marker(self):
        m = Modes(bracketed_paste=True)
        for text, kept in (("\x1b[2" + "\x1b[201~" + "01~", ""),
                           ("a\x1b[2" + "\x1b[201~" + "01~b", "ab"),
                           ("\x1b[\x1b[2\x1b[201~01~201~", ""),
                           ("\x1b[201~" * 50, "")):
            out = encode_paste(text, m)
            self.assertEqual(out, START + kept.encode() + END if kept else b"", text)

    def test_other_escape_sequences_are_data_inside_a_bracket(self):
        m = Modes(bracketed_paste=True)
        out = encode_paste("a\x1b[31mred\x1b[0m\x1b", m)
        self.assertEqual(out, START + b"a\x1b[31mred\x1b[0m\x1b" + END)
        self.assertEqual(decode(out), [("PASTE", "a\x1b[31mred\x1b[0m\x1b")])

    def test_a_partial_marker_at_the_end_does_not_combine_with_ours(self):
        m = Modes(bracketed_paste=True)
        for tail in ("\x1b", "\x1b[", "\x1b[2", "\x1b[20", "\x1b[201"):
            out = encode_paste("x" + tail, m)
            self.assertEqual(out.count(END), 1, tail)
            self.assertEqual(decode(out), [("PASTE", "x" + tail)], tail)

    def test_esc_is_removed_when_bracketing_is_off(self):
        out = encode_paste("a\x1b[201~b\x1b[31mc\x1b\x1b", Modes())
        self.assertEqual(out, b"a[201~b[31mc")
        self.assertNotIn(b"\x1b", out)
        # and nothing else is touched
        self.assertEqual(encode_paste("tab\there\x03\x7f"), b"tab\there\x03\x7f")

    def test_unbracketed_text_is_never_a_sequence(self):
        for text in ("\x1b[200~boom", "\x1b]0;title\x07", "\x1bOA", "\x1b[<0;1;1M"):
            out = encode_paste(text, Modes())
            self.assertNotIn(b"\x1b", out)
            events = decode(out)
            self.assertFalse([e for e in events if isinstance(e, tuple)], text)

    def test_empty_and_odd_input(self):
        for m in (Modes(), Modes(bracketed_paste=True)):
            self.assertEqual(encode_paste("", m), b"")
            self.assertEqual(encode_paste(None, m), b"")
            self.assertEqual(encode_paste(b"x", m), b"")
        self.assertEqual(encode_paste("\x1b", Modes()), b"")
        self.assertEqual(encode_paste("\x1b[201~", Modes(bracketed_paste=True)), b"")
        # a lone surrogate cannot be UTF-8: it becomes "?"
        self.assertEqual(encode_paste("a\ud800b"), b"a?b")

    def test_large_paste(self):
        text = ("line of text é\n" * 20000)
        m = Modes(bracketed_paste=True)
        out = encode_paste(text, m)
        (ev_,) = decode(out)
        self.assertEqual(ev_, ("PASTE", text))


class TestFocus(unittest.TestCase):
    def test_reports(self):
        m = Modes(focus_events=True)
        self.assertEqual(encode_focus(True, m), E + b"[I")
        self.assertEqual(encode_focus(False, m), E + b"[O")
        self.assertEqual(decode(encode_focus(True, m)), ["FOCUS_IN"])
        self.assertEqual(decode(encode_focus(False, m)), ["FOCUS_OUT"])

    def test_nothing_unless_1004_is_on(self):
        self.assertEqual(encode_focus(True, Modes()), b"")
        self.assertEqual(encode_focus(False), b"")
        self.assertEqual(encode_focus(True, {"focus_events": True}), E + b"[I")

    def test_the_key_names_follow_the_mode(self):
        self.assertEqual(encode_key("FOCUS_IN"), b"")
        self.assertEqual(encode_key("FOCUS_IN", Modes(focus_events=True)), E + b"[I")
        self.assertEqual(encode_key("FOCUS_OUT", Modes(focus_events=True)), E + b"[O")


if __name__ == "__main__":
    unittest.main()
