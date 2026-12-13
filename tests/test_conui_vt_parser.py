"""
The parser of the terminal emulator (console_ui/vt_parser.py, conmux plan
U3.1): the DEC ANSI state machine, incremental UTF-8, C0 and C1 controls.

A stream gives the same events however it is cut into chunks: every sequence
below is fed whole, split in two at every byte, and one byte at a time. The
limits hold (32 parameters, values clamped at 65 535, string bodies cut at
4 KiB and OSC 52 at 100 KiB), and random input never raises and never grows
the parser's state past them. ``CONUI_FUZZ=full`` runs 10^6 random chunks.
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

from console_ui import vt_parser  # noqa: E402
from console_ui.vt_parser import Parser, params, subparams  # noqa: E402

FULL = os.environ.get("CONUI_FUZZ", "") == "full"


class Rec(Parser):
    """Records the events, in a form that does not depend on the chunking:
    neighbouring text runs are one run, parameters are parsed, the ST that
    ends a string is not an event of its own."""

    def __init__(self):
        Parser.__init__(self)
        self.ev = []

    def _run_of(self, kind, s):
        ev = self.ev
        if ev and ev[-1][0] == kind:
            ev[-1] = (kind, ev[-1][1] + s)
        else:
            ev.append((kind, s))

    def _text(self, s):
        assert s and all(" " <= c <= "~" for c in s), repr(s)
        self._run_of("text", s)

    def _utext(self, s):
        assert s and all(ord(c) >= 0xa0 for c in s), repr(s)
        self._run_of("utext", s)

    def _c0(self, c):
        assert len(c) == 1 and (ord(c) < 0x20 or c == "\x7f") and c != "\x1b", repr(c)
        if c != "\x7f":
            self.ev.append(("c0", c))

    def _c1(self, o):
        self.ev.append(("c1", o))

    def _csi(self, p, inter, final):
        mark = p[:1] if p[:1] in ("<", "=", ">", "?") else ""
        self.ev.append(("csi", mark, params(p), subparams(p), inter[:3], final))

    def _esc(self, inter, final):
        if (inter, final) != ("", "\\"):
            self.ev.append(("esc", inter[:3], final))

    def _osc(self, body, term, cut):
        self.ev.append(("osc", body, "BEL" if term == "\x07" else "ST", cut))

    def _dcs(self, p, inter, final, body, cut):
        self.ev.append(("dcs", params(p), inter[:3], final, body, cut))


def events(chunks):
    r = Rec()
    for c in chunks:
        r.feed(c)
    return r.ev, r


def state_size(p):
    return len(p._pbuf), len(p._ibuf), p._slen, sum(len(x) for x in p._sbuf)


def check_bounds(case, p):
    case.assertLessEqual(len(p._pbuf), 1 + vt_parser.MAX_PARAMS * 6)
    case.assertLessEqual(len(p._ibuf), vt_parser.MAX_INTER + 1)
    case.assertLessEqual(p._slen, vt_parser.MAX_OSC52)
    case.assertEqual(p._slen, sum(len(x) for x in p._sbuf))
    case.assertLessEqual(len(p._dec.getstate()[0]), 4)


SEQUENCES = [
    b"plain text\r\nsecond line\r\n",
    b"a\tb\x08c\x07d\x0e\x0f",
    b"\x1b[31mred\x1b[0m",
    b"\x1b[1;2;3;4;5H\x1b[;H\x1b[;;m\x1b[m",
    b"\x1b[?25l\x1b[?1049h\x1b[?2004;1006h\x1b[>c\x1b[>0;1u\x1b[<u\x1b[=5;1u",
    b"\x1b[2 q\x1b[!p\x1b[?12$p\x1b[1;2\"q\x1b[0 q",
    b"\x1b[38:2::10:20:30m\x1b[4:3m\x1b[58;5;9m",
    b"\x1b7\x1b8\x1bM\x1bD\x1bE\x1bH\x1bc\x1b=\x1b>\x1b\\",
    b"\x1b(0\x1b)B\x1b*A\x1b+0\x1b#8\x1b%G\x1b F",
    b"\x1b]0;window title\x07after",
    b"\x1b]2;title two\x1b\\after",
    b"\x1b]8;id=1;https://example.org/\x1b\\link\x1b]8;;\x1b\\",
    b"\x1b]52;c;aGVsbG8=\x07",
    b"\x1b]133;A\x07$ \x1b]133;B\x07ls\r\n\x1b]133;C\x07out\r\n\x1b]133;D;0\x07",
    b"\x1b]0;caf\xc3\xa9 \xe6\xbc\xa2\xe5\xad\x97\x07x",
    b"\x1bP$qm\x1b\\\x1bP+q544e\x1b\\\x1bP1;2;3|body \x07 text\x1b\\z",
    b"\x1bPq#0;2;0;0;0#0~~@@vv@@~~@@~~$\x1b\\",
    b"\x1b_Gf=24,s=1,v=1;AAAA\x1b\\x\x1b^pm\x1b\\y\x1bXsos\x1b\\z",
    b"caf\xc3\xa9 na\xc3\xafve \xe6\xbc\xa2\xe5\xad\x97 \xf0\x9f\x98\x80 e\xcc\x81",
    b"\xf0\x9f\x91\xa8\xe2\x80\x8d\xf0\x9f\x91\xa9 \xf0\x9f\x87\xa9\xf0\x9f\x87\xaa",
    b"bad \xff\xfe utf8 \xc3( \xe2\x82 cut \xf0\x9f end",
    b"\xc2\x9b31m c1 csi \xc2\x9d0;c1 osc\xc2\x9c \xc2\x90q dcs\xc2\x9c \xc2\x85\xc2\x84\xc2\x8d\xc2\x88",
    b"\xc2\x9e apc \xc2\x9c \xc2\x98 sos \x1b\\ \xc2\x9f pm \xc2\x9c done",
    b"\x1b[3\n1m\x1b[\r1;\x082H\x1b\x07[m",          # C0 inside sequences
    b"\x1b[31\x18m \x1b[32\x1am \x1b]0;abc\x18def\x07 \x1bPq12\x1a34\x1b\\",
    b"\x1b[1\x1b[2m \x1b]0;a\x1b[3m \x1bP1q\x1b[4m \x1b\x1b\x1b[5m",
    b"\x1b[?1?2h\x1b[1 2m\x1b[1!2p\x1b[:1m\x1b[1:m ok",   # csi ignore, colons
    b"\x1b[!!!!p\x1b(((((B\x1b[1   q",
    b"\x1b[" + b";".join(b"%d" % i for i in range(40)) + b"m",
    b"\x1b[" + b"1;" * 100 + b"m\x1b[99999;65535;65536;000000012;0099999H",
    b"\x1b[" + b"9" * 300 + b";" + b"0" * 300 + b"7m",
    b"\x1b[1\x7f2\x7fm\x1b\x7f[3m\x1b]0;a\x7fb\x07\x7f",
    b"\x1b[31\xc3\xa9m \x1b\xc3\xa9 \x1b(\xe6\xbc\xa2 \x1b[1 \xc3\xa9q",   # text aborts
    b"\x1b]0;unterminated then \x1b[1m\x1b]1;x\x1b]2;y\x07",
    b"\x1bPunterminated\x1bPagain\x1b\\\x1b^x\x1b_y\x1bXz\x1b\\",
    b"\x00\x01\x02\x03\x04\x05\x06\x0b\x0c\x10\x11\x1c\x1d\x1e\x1f\x7f",
    b"\x1b[1;1H\x1b[2J\x1b[38;2;1;2;3;48;5;200mX\x1b[K\x1b[10b\x1b[5X\x1b[3@\x1b[2P\x1b[4L\x1b[1M",
    b"\x1b[1;24r\x1b[5S\x1b[2T\x1b[3g\x1b[20h\x1b[4l\x1b[6n\x1b[c\x1b[5n\x1b[22;0;0t\x1b[s\x1b[u",
]


class TestParams(unittest.TestCase):
    def test_empty_is_zero(self):
        self.assertEqual(params(""), (0,))
        self.assertEqual(params(";"), (0, 0))
        self.assertEqual(params("?"), (0,))
        self.assertEqual(params("1;;3"), (1, 0, 3))

    def test_private_marker_is_skipped(self):
        for mark in "<=>?":
            self.assertEqual(params(mark + "25;7"), (25, 7))

    def test_values_are_clamped(self):
        self.assertEqual(params("65535"), (65535,))
        self.assertEqual(params("65536"), (65535,))
        self.assertEqual(params("99999999999999999999"), (65535,))
        self.assertEqual(params("0000000000000000000012"), (12,))
        self.assertEqual(params("0" * 400), (0,))

    def test_at_most_32(self):
        p = ";".join(str(i) for i in range(100))
        self.assertEqual(params(p), tuple(range(32)))
        self.assertEqual(len(params(";" * 500)), 32)
        self.assertEqual(sum(len(g) for g in subparams(":".join(["1"] * 90))), 32)

    def test_colons(self):
        self.assertEqual(params("38:2::10:20:30"), (38, 2, 0, 10, 20, 30))
        self.assertEqual(subparams("38:2::10:20:30;1;4:3"),
                         ((38, 2, 0, 10, 20, 30), (1,), (4, 3)))
        self.assertEqual(subparams(""), ((0,),))


class TestEvents(unittest.TestCase):
    def test_text_and_controls(self):
        ev, _ = events([b"ab\r\ncd\x07"])
        self.assertEqual(ev, [("text", "ab"), ("c0", "\r"), ("c0", "\n"),
                              ("text", "cd"), ("c0", "\x07")])

    def test_csi(self):
        ev, _ = events([b"\x1b[1;31m\x1b[?25l\x1b[2 q\x1b[H"])
        self.assertEqual(ev, [
            ("csi", "", (1, 31), ((1,), (31,)), "", "m"),
            ("csi", "?", (25,), ((25,),), "", "l"),
            ("csi", "", (2,), ((2,),), " ", "q"),
            ("csi", "", (0,), ((0,),), "", "H")])

    def test_esc_and_charsets(self):
        ev, _ = events([b"\x1b7\x1b(0\x1b#8\x1bM"])
        self.assertEqual(ev, [("esc", "", "7"), ("esc", "(", "0"),
                              ("esc", "#", "8"), ("esc", "", "M")])

    def test_osc_terminators(self):
        ev, _ = events([b"\x1b]0;one\x07\x1b]2;two\x1b\\\xc2\x9d0;three\xc2\x9c"])
        self.assertEqual(ev, [("osc", "0;one", "BEL", False),
                              ("osc", "2;two", "ST", False),
                              ("osc", "0;three", "ST", False)])

    def test_dcs_and_ignored_strings(self):
        ev, _ = events([b"\x1bP1;2$qbody\x1b\\\x1b_apc body\x1b\\\x1b^pm\x1b\\\x1bXsos\x1b\\x"])
        self.assertEqual(ev, [("dcs", (1, 2), "$", "q", "body", False), ("text", "x")])

    def test_utf8_runs(self):
        ev, _ = events(["é漢字 ok".encode("utf-8")])
        self.assertEqual(ev, [("utext", "é漢字"), ("text", " ok")])

    def test_invalid_utf8_is_replaced(self):
        ev, _ = events([b"a\xffb\xc3(c"])
        self.assertEqual(ev, [("text", "a"), ("utext", "�"), ("text", "b"),
                              ("utext", "�"), ("text", "(c")])

    def test_c0_inside_a_csi_is_executed(self):
        ev, _ = events([b"\x1b[3\n1m"])
        self.assertEqual(ev, [("c0", "\n"), ("csi", "", (31,), ((31,),), "", "m")])

    def test_can_and_sub_abort(self):
        ev, _ = events([b"\x1b[31\x18m\x1b]0;t\x1ax\x07"])
        self.assertEqual(ev, [("text", "mx"), ("c0", "\x07")])

    def test_esc_restarts_a_sequence(self):
        ev, _ = events([b"\x1b[1\x1b[2m"])
        self.assertEqual(ev, [("csi", "", (2,), ((2,),), "", "m")])

    def test_csi_ignore(self):
        ev, _ = events([b"\x1b[?1?2hA\x1b[1 2mB"])
        self.assertEqual(ev, [("text", "AB")])

    def test_c1_controls(self):
        ev, _ = events(["\x85\x84\x8d\x88\x9b1m".encode("utf-8")])
        self.assertEqual(ev, [("c1", 0x85), ("c1", 0x84), ("c1", 0x8d), ("c1", 0x88),
                              ("csi", "", (1,), ((1,),), "", "m")])

    def test_str_input(self):
        a, _ = events(["\x1b[1mé x"])
        b, _ = events(["\x1b[1mé x".encode("utf-8")])
        self.assertEqual(a, b)

    def test_bytearray_and_memoryview(self):
        a, _ = events([bytearray(b"\x1b[1mx"), memoryview(b"\x1b[2my")])
        b, _ = events([b"\x1b[1mx\x1b[2my"])
        self.assertEqual(a, b)

    def test_state_names(self):
        self.assertEqual(len(vt_parser.STATE_NAMES), vt_parser.SPA_STRING + 1)


class TestChunkBoundaries(unittest.TestCase):
    def test_every_split_point(self):
        for seq in SEQUENCES:
            whole, _ = events([seq])
            for cut in range(1, len(seq)):
                got, p = events([seq[:cut], seq[cut:]])
                self.assertEqual(got, whole, "%r cut at %d" % (seq, cut))
                check_bounds(self, p)

    def test_byte_by_byte(self):
        for seq in SEQUENCES:
            whole, _ = events([seq])
            got, _ = events([seq[i:i + 1] for i in range(len(seq))])
            self.assertEqual(got, whole, repr(seq))

    def test_all_sequences_in_one_stream(self):
        stream = b"".join(SEQUENCES)
        whole, _ = events([stream])
        rng = random.Random(31)
        for _ in range(20):
            chunks = []
            i = 0
            while i < len(stream):
                k = rng.choice((1, 1, 2, 3, 5, 8, 21, 64, 300))
                chunks.append(stream[i:i + k])
                i += k
            got, _ = events(chunks)
            self.assertEqual(got, whole)

    def test_ends_in_ground(self):
        for seq in SEQUENCES:
            _, p = events([seq + b"\x18"])
            self.assertEqual(p._st, vt_parser.GROUND, repr(seq))


class TestLimits(unittest.TestCase):
    def test_parameter_count_and_value(self):
        seq = b"\x1b[" + b";".join(b"%d" % (70000 + i) for i in range(100)) + b"m"
        for chunks in ([seq], [seq[i:i + 1] for i in range(len(seq))]):
            ev, p = events(chunks)
            self.assertEqual(ev, [("csi", "", (65535,) * 32, ((65535,),) * 32, "", "m")])
            check_bounds(self, p)

    def test_parameters_never_grow_the_state(self):
        p = Rec()
        p.feed(b"\x1b[")
        for _ in range(200):
            p.feed(b"1234567890;:" * 50)
            check_bounds(self, p)
        p.feed(b"m")
        self.assertEqual(len(p.ev), 1)
        self.assertEqual(len(p.ev[0][2]), 32)

    def test_intermediates_never_grow_the_state(self):
        p = Rec()
        p.feed(b"\x1b[1")
        for _ in range(100):
            p.feed(b" !\"#$%&'()*+,-./" * 20)
            check_bounds(self, p)
        p.feed(b"q\x1b")
        for _ in range(100):
            p.feed(b" !\"#" * 20)
            check_bounds(self, p)

    def test_string_body_is_cut_at_4k(self):
        body = b"0;" + b"t" * 10000
        for chunks in ([b"\x1b]" + body + b"\x07"],
                       [b"\x1b]", body[:5000], body[5000:], b"\x07"],
                       [b"\x1b]"] + [body[i:i + 7] for i in range(0, len(body), 7)] + [b"\x07"]):
            ev, p = events(chunks)
            self.assertEqual(len(ev), 1)
            self.assertEqual(len(ev[0][1]), vt_parser.MAX_STRING)
            self.assertTrue(ev[0][3])
            self.assertEqual(ev[0][1], body.decode()[:vt_parser.MAX_STRING])

    def test_osc52_body_is_cut_at_100k(self):
        ok = b"52;c;" + b"A" * 90000
        big = b"52;c;" + b"A" * 200000
        for body, cut in ((ok, False), (big, True)):
            want = body.decode()[:vt_parser.MAX_OSC52]
            for chunks in ([b"\x1b]" + body + b"\x1b\\"],
                           [b"\x1b]5", b"2", b";c;"] + [body[5:][i:i + 4099]
                                                       for i in range(0, len(body) - 5, 4099)]
                           + [b"\x1b", b"\\"]):
                ev, p = events(chunks)
                self.assertEqual(ev, [("osc", want, "ST", cut)])
                check_bounds(self, p)

    def test_dcs_body_is_cut_at_4k(self):
        ev, p = events([b"\x1bPq", b"x" * 50000, b"y" * 50000, b"\x1b\\"])
        self.assertEqual(ev, [("dcs", (0,), "", "q", "x" * vt_parser.MAX_STRING, True)])

    def test_unterminated_strings_keep_nothing_beyond_the_cap(self):
        for intro in (b"\x1b]", b"\x1bP", b"\x1b_", b"\x1b^", b"\x1bX", b"\x1b]52;c;"):
            p = Rec()
            p.feed(intro)
            for _ in range(60):
                p.feed(b"z" * 4096)
                check_bounds(self, p)
            if intro in (b"\x1b_", b"\x1b^", b"\x1bX"):
                self.assertEqual(p._slen, 0)
            elif intro == b"\x1b]52;c;":
                self.assertEqual(p._slen, vt_parser.MAX_OSC52)
            else:
                self.assertEqual(p._slen, vt_parser.MAX_STRING)


ALPHABET = (
    [b"\x1b"] * 8 + [b"[", b"]", b"P", b"_", b"^", b"X", b"\\", b"(", b")", b"#"] * 2
    + [b"0", b"1", b"5", b"9", b";", b";", b":", b"?", b">", b"<", b"=", b" ", b"!", b"$"]
    + [b"m", b"H", b"h", b"l", b"q", b"p", b"J", b"K", b"c", b"n", b"u", b"t", b"r"]
    + [b"\x07", b"\x18", b"\x1a", b"\r", b"\n", b"\t", b"\x08", b"\x7f", b"\x00", b"\x0e", b"\x0f"]
    + [b"\xc2\x9b", b"\xc2\x9d", b"\xc2\x90", b"\xc2\x9c", b"\xc2\x85", b"\xc2\x9e"]
    + [b"abc", b"hello world", b"52;c;", b"0;title", b"\xc3\xa9", b"\xe6\xbc\xa2",
       b"\xf0\x9f\x98\x80", b"\xff", b"\xc3", b"\xe2\x82", b"\xf0\x9f", b"\x80", b"\xbf"]
)


def random_chunk(rng):
    kind = rng.random()
    if kind < 0.15:
        return bytes(rng.randrange(256) for _ in range(rng.randrange(1, 12)))
    if kind < 0.20:
        return rng.choice(SEQUENCES)
    if kind < 0.22:
        return rng.choice(ALPHABET) * rng.randrange(1, 3000)
    return b"".join(rng.choice(ALPHABET) for _ in range(rng.randrange(1, 9)))


class TestFuzz(unittest.TestCase):
    def test_random_chunks_never_raise_and_state_stays_bounded(self):
        n = 1000000 if FULL else 30000
        rng = random.Random(20261211)
        p = Parser()
        seen = 0
        for i in range(n):
            p.feed(random_chunk(rng))
            if i % 16 == 0:
                check_bounds(self, p)
                seen = max(seen, p._slen)
        check_bounds(self, p)
        self.assertGreater(seen, 0)

    def test_random_streams_chunked_two_ways_give_equal_events(self):
        rounds = 3000 if FULL else 150
        rng = random.Random(4242)
        for _ in range(rounds):
            stream = b"".join(random_chunk(rng) for _ in range(rng.randrange(1, 40)))
            whole, _ = events([stream])
            chunks = []
            i = 0
            while i < len(stream):
                k = rng.choice((1, 1, 2, 3, 4, 7, 16, 100, 5000))
                chunks.append(stream[i:i + k])
                i += k
            got, p = events(chunks)
            self.assertEqual(got, whole, repr(stream[:200]))
            check_bounds(self, p)


if __name__ == "__main__":
    unittest.main()
