"""
Replies and OSC strings of the terminal emulator (console_ui/vt.py, conmux
plan U3.5).

The emulator answers through ``on_reply(bytes)``: DA1, DA2, DSR 5 and 6,
DECRQM, XTVERSION, the kitty keyboard query, OSC 10 / 11 / 12. Replies are
byte exact here. It never answers with text the pane supplied: the title
report (``CSI 21 t``), DECRQSS, XTGETTCAP, an OSC 52 read and ENQ get no
answer at all, so a file that is ``cat``-ed cannot type into the shell.
"""
import base64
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

from console_ui import vt as vtmod  # noqa: E402
from console_ui.vt import Vt, COLOR_INDEX as IDX  # noqa: E402


def python_paths(fn):
    """The test watches the Python emulator's own methods, caches or object
    identities (which path took a run, that glyph strings are shared, the
    size of its lists): it runs on ``console_ui.vt.PyVt`` whatever backend
    ``Vt`` is. What the Rust emulator does with the same input is compared
    with the Python one in tests/test_core_vt_parity.py."""
    def run(self):
        from console_ui.vt import PyVt
        g = fn.__globals__
        old = g["Vt"]
        g["Vt"] = PyVt
        try:
            return fn(self)
        finally:
            g["Vt"] = old
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run
from test_conui_vt_parser import SEQUENCES, random_chunk  # noqa: E402


def term(cols=20, rows=5, **kw):
    out = []
    v = Vt(cols, rows, on_reply=out.append, **kw)
    return v, out


def replies(data, setup=b"", **kw):
    v, out = term(**kw)
    v.feed(setup)
    del out[:]
    v.feed(data)
    return b"".join(out)


class TestReplies(unittest.TestCase):
    def test_table(self):
        table = [
            (b"\x1b[c", b"\x1b[?62;22c"),
            (b"\x1b[0c", b"\x1b[?62;22c"),
            (b"\x1b[1c", b""),
            (b"\x1bZ", b"\x1b[?62;22c"),
            (b"\x1b[>c", b"\x1b[>1;10;0c"),
            (b"\x1b[>0c", b"\x1b[>1;10;0c"),
            (b"\x1b[>1c", b""),
            (b"\x1b[=c", b""),
            (b"\x1b[5n", b"\x1b[0n"),
            (b"\x1b[6n", b"\x1b[1;1R"),
            (b"\x1b[3;7H\x1b[6n", b"\x1b[3;7R"),
            (b"\x1b[3;7H\x1b[?6n", b"\x1b[?3;7;1R"),
            (b"\x1b[?15n", b"\x1b[?13n"),
            (b"\x1b[?25n", b"\x1b[?20n"),
            (b"\x1b[?26n", b"\x1b[?27;1;0;0n"),
            (b"\x1b[>q", b"\x1bP>|console_ui vt 1\x1b\\"),
            (b"\x1b[>0q", b"\x1bP>|console_ui vt 1\x1b\\"),
            (b"\x1b[>1q", b""),
            (b"\x1b[?u", b"\x1b[?0u"),
            (b"\x1b[>5u\x1b[?u", b"\x1b[?5u"),
            (b"\x1b]10;?\x07", b"\x1b]10;rgb:e5e5/e5e5/e5e5\x07"),
            (b"\x1b]11;?\x1b\\", b"\x1b]11;rgb:0000/0000/0000\x1b\\"),
            (b"\x1b]12;?\x07", b"\x1b]12;rgb:e5e5/e5e5/e5e5\x07"),
            (b"\x1b]10;?;?\x07", b"\x1b]10;rgb:e5e5/e5e5/e5e5\x07\x1b]11;rgb:0000/0000/0000\x07"),
            (b"\x1b]10;#123456\x07", b""),
            (b"\x1b]11;rgb:00/00/00\x07\x1b]112\x07\x1b]12;red\x07", b""),
            (b"\xc2\x9d11;?\xc2\x9c", b"\x1b]11;rgb:0000/0000/0000\x1b\\"),
            (b"\xc2\x9b6n", b"\x1b[1;1R"),
        ]
        for data, want in table:
            self.assertEqual(replies(data), want, data)

    def test_cursor_report_in_origin_mode_and_at_the_margin(self):
        self.assertEqual(replies(b"\x1b[6n", b"\x1b[2;4r\x1b[?6h\x1b[2;3H"), b"\x1b[2;3R")
        self.assertEqual(replies(b"\x1b[6n", b"x" * 20), b"\x1b[1;20R")

    def test_decrqm(self):
        table = [
            (b"", 1, 2), (b"\x1b[?1h", 1, 1), (b"", 7, 1), (b"\x1b[?7l", 7, 2),
            (b"", 25, 1), (b"\x1b[?25l", 25, 2), (b"\x1b[?2004h", 2004, 1),
            (b"", 2004, 2), (b"\x1b[?2026h", 2026, 1), (b"", 2026, 2),
            (b"\x1b[?1049h", 1049, 1), (b"", 1049, 2), (b"\x1b[?1049h", 47, 1),
            (b"\x1b[?1002h", 1002, 1), (b"\x1b[?1002h", 1000, 2), (b"", 1006, 2),
            (b"\x1b[?1006h", 1006, 1), (b"\x1b[?1004h", 1004, 1), (b"\x1b[?6h", 6, 1),
            (b"\x1b[?5h", 5, 1), (b"\x1b[?12h", 12, 1), (b"\x1b=", 66, 1),
            (b"", 3, 4), (b"", 1034, 4), (b"", 9999, 0), (b"", 0, 0),
        ]
        for setup, mode, state in table:
            self.assertEqual(replies(b"\x1b[?%d$p" % mode, setup),
                             b"\x1b[?%d;%d$y" % (mode, state), (setup, mode))
        for setup, mode, state in ((b"", 4, 2), (b"\x1b[4h", 4, 1), (b"\x1b[20h", 20, 1),
                                   (b"", 20, 2), (b"", 12, 4), (b"", 99, 0)):
            self.assertEqual(replies(b"\x1b[%d$p" % mode, setup),
                             b"\x1b[%d;%d$y" % (mode, state), (setup, mode))

    def test_colours_come_from_the_pane_settings(self):
        v, out = term()
        v.default_fg = (1, 2, 3)
        v.default_bg = (0x10, 0x20, 0xff)
        v.cursor_color = (255, 0, 0)
        v.feed(b"\x1b]10;?\x07\x1b]11;?\x07\x1b]12;?\x07")
        self.assertEqual(out, [b"\x1b]10;rgb:0101/0202/0303\x07",
                               b"\x1b]11;rgb:1010/2020/ffff\x07",
                               b"\x1b]12;rgb:ffff/0000/0000\x07"])

    def test_no_callback_no_error(self):
        v = Vt(20, 5)
        v.feed(b"\x1b[c\x1b[6n\x1b]10;?\x07\x1b[?1$p\x1b[>q\x1b]52;c;aGk=\x07")
        self.assertEqual(v.unknown, 0)

    def test_replies_do_not_depend_on_the_chunking(self):
        data = (b"\x1b[c\x1b[>c\x1b[3;4H\x1b[6n\x1b]11;?\x1b\\\x1b[?2004$p\x1b[>q"
                b"\x1b]10;?\x07\x1b[5n\x1b[?u")
        whole = replies(data)
        self.assertEqual(whole.count(b"\x1b"), 11)
        v, out = term()
        for i in range(len(data)):
            v.feed(data[i:i + 1])
        self.assertEqual(b"".join(out), whole)

    def test_a_failing_callback_leaves_the_pane_whole(self):
        def boom(data):
            raise OSError("the pty is gone")
        v = Vt(20, 5, on_reply=boom)
        with self.assertRaises(OSError):
            v.feed(b"a\x1b[6nb\x1b[cc\r\nnext")
        self.assertEqual([t.rstrip() for t in v.text()[:2]], ["abc", "next"])
        self.assertEqual((v.gen, v.cursor()[:2]), (1, (4, 1)))
        out = []
        v.on_reply = out.append
        v.feed(b"\x1b[6n")
        self.assertEqual(out, [b"\x1b[2;5R"])

    def test_replies_keep_their_order(self):
        seen = []
        v = Vt(20, 5, on_reply=lambda d: seen.append(("reply", d)),
               on_clipboard=lambda s, d: seen.append(("clip", d)))
        v.feed(b"\x1b[5n\x1b]52;c;aGk=\x07\x1b[c\x1b]52;c;eW8=\x07\x1b[6n")
        self.assertEqual(seen, [("reply", b"\x1b[0n"), ("clip", b"hi"),
                                ("reply", b"\x1b[?62;22c"), ("clip", b"yo"),
                                ("reply", b"\x1b[1;1R")])

    def test_a_query_changes_no_generation(self):
        v, out = term()
        v.feed(b"x")
        gen = v.gen
        v.feed(b"\x1b[c\x1b[6n\x1b[?1$p\x1b]11;?\x07")
        self.assertEqual(v.gen, gen)
        self.assertEqual(len(out), 4)


class TestNeverAnswered(unittest.TestCase):
    QUERIES = [
        b"\x1b[21t", b"\x1b[20t", b"\x1b[14t", b"\x1b[18t", b"\x1b[19t", b"\x1b[13t",
        b"\x1bP$qm\x1b\\", b"\x1bP$q q\x1b\\", b"\x1bP$qr\x1b\\",
        b"\x1bP+q544e\x1b\\", b"\x1bP+q636f6c6f7273\x1b\\",
        b"\x1b]52;c;?\x07", b"\x1b]52;p;?\x1b\\", b"\x1b]52;;?\x07",
        b"\x05", b"\x1b]4;1;?\x07", b"\x1b]0;?\x07", b"\x1b]2;?\x07", b"\x1b]7;?\x07",
        b"\x1b]8;;?\x07", b"\x1b]133;?\x07", b"\x1b[?996n", b"\x1b[=c", b"\x1b[>4m",
        b"\x1b[?4m", b"\x1b[0x", b"\x1b[1x", b"\x1b[?1;2;3S", b"\x1b[#R", b"\x1b[?g",
    ]

    def test_no_answer(self):
        setup = b"\x1b]0;rm -rf ~\r\x07\x1b]2;rm -rf ~\x07"
        for q in self.QUERIES:
            self.assertEqual(replies(q, setup), b"", q)

    def test_title_and_strings_never_come_back(self):
        marker = b"@PWN@"
        v, out = term(on_clipboard=lambda sel, data: None)
        payload = [
            b"\x1b]0;" + marker + b"\x07", b"\x1b]2;" + marker + b"\x1b\\",
            b"\x1b]1;" + marker + b"\x07", b"\x1b]7;file://" + marker + b"\x07",
            b"\x1b]8;id=" + marker + b";http://" + marker + b"\x07",
            b"\x1b]52;c;" + base64.b64encode(marker) + b"\x07",
            b"\x1b]133;D;" + marker + b"\x07", b"\x1b]10;" + marker + b"\x07",
            b"\x1bP$q" + marker + b"\x1b\\", b"\x1bP+q" + marker + b"\x1b\\",
            b"\x1b_" + marker + b"\x1b\\", b"\x1b^" + marker + b"\x1b\\",
            b"\x1bX" + marker + b"\x1b\\", marker,
        ]
        queries = TestNeverAnswered.QUERIES + [
            b"\x1b[c", b"\x1b[>c", b"\x1b[6n", b"\x1b[5n", b"\x1b[>q", b"\x1b[?u",
            b"\x1b]10;?\x07", b"\x1b]11;?\x07", b"\x1b]12;?\x07", b"\x1b[?1$p", b"\x1b[4$p",
            b"\x1b[?6n", b"\x1bZ", b"\x1b[?15n",
        ]
        rng = random.Random(8)
        for _ in range(3000):
            v.feed(rng.choice(payload))
            v.feed(rng.choice(queries))
            if rng.random() < 0.1:
                v.feed(random_chunk(rng))
        got = b"".join(out)
        self.assertGreater(len(out), 500)
        self.assertNotIn(marker, got)
        self.assertNotIn(b"PWN", got)
        self.assertNotIn(b"rm", got)
        # a reply is made of a fixed alphabet: no letter a title could carry in
        allowed = set(b"\x1b[]?>;$0123456789Rncuy\\P|\x07:/rgb abcdef") | set(b"console_ui vt")
        self.assertLessEqual(set(got), allowed)

    def test_random_input_replies_only_from_the_fixed_set(self):
        rng = random.Random(21)
        v, out = term(17, 6)
        for _ in range(20000):
            v.feed(random_chunk(rng))
        import re
        ok = re.compile(
            b"\x1b\\[\\?62;22c|\x1b\\[>1;10;0c|\x1b\\[0n|\x1b\\[\\??\\d+;\\d+(;1)?R"
            b"|\x1b\\[\\?\\d+n|\x1b\\[\\?27;1;0;0n|\x1b\\[\\??\\d+;[0124]\\$y|\x1b\\[\\?\\d+u"
            b"|\x1bP>\\|console_ui vt 1\x1b\\\\"
            b"|\x1b\\]1[012];rgb:[0-9a-f]{4}/[0-9a-f]{4}/[0-9a-f]{4}(\x07|\x1b\\\\)")
        for r in out:
            self.assertTrue(ok.fullmatch(r), r)


class TestTitleAndCwd(unittest.TestCase):
    def test_title(self):
        v, _ = term()
        gen = v.gen
        v.feed(b"\x1b]0;first title\x07")
        self.assertEqual(v.title, "first title")
        self.assertEqual(v.gen, gen + 1)
        v.feed(b"\x1b]2;caf\xc3\xa9 \xe6\xbc\xa2\x1b\\")
        self.assertEqual(v.title, "café 漢")
        v.feed(b"\x1b]1;icon\x07")
        self.assertEqual(v.title, "café 漢")
        v.feed(b"\x1b]2;with;semi;colons\x07")
        self.assertEqual(v.title, "with;semi;colons")
        gen = v.gen
        v.feed(b"\x1b]2;with;semi;colons\x07")
        self.assertEqual(v.gen, gen)            # the same title: no change
        v.feed(b"\x1b]2;\x07")
        self.assertEqual(v.title, "")
        self.assertEqual(v.unknown, 0)

    def test_title_is_capped(self):
        v, _ = term()
        v.feed(b"\x1b]2;" + b"t" * 100000 + b"\x07")
        self.assertEqual(len(v.title), 4096 - 2)

    def test_ris_clears_the_title(self):
        v, _ = term()
        v.feed(b"\x1b]2;t\x07\x1bc")
        self.assertEqual(v.title, "")

    def test_cwd(self):
        v, _ = term()
        v.feed(b"\x1b]7;file://host/home/user/src\x1b\\")
        self.assertEqual(v.cwd, "file://host/home/user/src")

    def test_an_osc_number_that_is_no_decimal_number_is_unknown(self):
        # characters str.isdigit() accepts and int() does not (a superscript,
        # a circled digit): feed raised ValueError on them
        for cls in (Vt, vtmod.PyVt):
            out = []
            v = cls(20, 5, on_reply=out.append)
            v.feed(b"\x1b]\xc2\xb2\x07")                    # OSC, superscript two
            v.feed("\x1b]1\u00b2;?\x07\x1b]\u2460;x\x1b\\")
            v.feed(b"\x1b]\xc2")
            v.feed(b"\xb2;title\x07ok")
            self.assertEqual(v.unknown, 4)
            self.assertEqual(v.unknown_log, ["OSC \u00b2", "OSC 1\u00b2", "OSC \u2460", "OSC \u00b2"])
            self.assertEqual((out, v.title, v.text()[0].rstrip()), ([], "", "ok"))
            # digits of another script are a number, as they were
            v.feed("\x1b]\u0661\u0660;?\x07")
            self.assertEqual(out, [b"\x1b]10;rgb:e5e5/e5e5/e5e5\x07"])
            self.assertEqual(v.unknown, 4)

    def test_unknown_osc_is_counted(self):
        v, _ = term()
        v.feed(b"\x1b]31337;x\x07\x1b]abc\x07\x1b]\x07")
        self.assertEqual(v.unknown, 3)
        v.feed(b"\x1b]4;1;#ff0000\x07\x1b]104\x07\x1b]112\x07\x1b]9;note\x07\x1b]1337;x\x07")
        self.assertEqual(v.unknown, 3)


class TestLinks(unittest.TestCase):
    def test_link_is_a_style_field(self):
        v, _ = term(30, 3)
        v.feed(b"a\x1b]8;;https://example.org/\x1b\\link\x1b]8;;\x1b\\b")
        self.assertEqual(v.links, ["", "https://example.org/"])
        st = [v.styles[i] for i in v._rows[0][1][:6]]
        self.assertEqual([s[4] for s in st], [0, 1, 1, 1, 1, 0])
        self.assertEqual(st[1], (0, 0, 0, 0, 1))

    def test_sgr_keeps_the_link_and_the_link_keeps_the_sgr(self):
        v, _ = term(30, 3)
        v.feed(b"\x1b[31m\x1b]8;id=x;http://a/\x07A\x1b[0mB\x1b[1mC\x1b]8;;\x07D")
        st = [v.styles[i] for i in v._rows[0][1][:4]]
        self.assertEqual(st, [(IDX | 1, 0, 0, 0, 1), (0, 0, 0, 0, 1),
                              (0, 0, vtmod.BOLD, 0, 1), (0, 0, vtmod.BOLD, 0, 0)])

    def test_the_same_url_is_one_id(self):
        v, _ = term(30, 3)
        v.feed(b"\x1b]8;;http://a/\x07A\x1b]8;;http://b/\x07B\x1b]8;id=2;http://a/\x07C")
        self.assertEqual(v.links, ["", "http://a/", "http://b/"])
        self.assertEqual([v.styles[i][4] for i in v._rows[0][1][:3]], [1, 2, 1])

    def test_links_come_back_from_cold_history(self):
        v, _ = term(30, 3, history_limit=10000, warm_rows=0)
        for i in range(300):
            v.feed(b"\x1b]8;;http://host/%d\x07item %d\x1b]8;;\x07\r\n" % (i % 7, i))
        while v.housekeep():
            pass
        self.assertGreater(v.history_stats()["cold_rows"], 200)
        rows = v.history_rows(0, 300)
        for i, row in enumerate(rows):
            self.assertEqual(v.links[v.styles[row[1][0]][4]], "http://host/%d" % (i % 7))
            self.assertEqual(v.styles[row[1][len("item %d" % i)]][4], 0)

    def test_link_table_is_compacted(self):
        v, _ = term(30, 3, history_limit=5, warm_rows=5)
        epoch = v.epoch
        v.feed(b"\x1b]8;;http://keep/\x07K\x1b]8;;\x07\x1b[2;1H")
        for i in range(6000):
            v.feed(b"\x1b]8;;http://host/%d\x07x\x1b]8;;\x07\r" % i)
        self.assertLess(len(v.links), 4200)
        self.assertGreater(v.epoch, epoch)
        self.assertEqual(v.links[0], "")
        self.assertEqual(v.links[v.styles[v._rows[0][1][0]][4]], "http://keep/")
        self.assertEqual(v.links[v.styles[v._rows[1][1][0]][4]], "http://host/5999")
        self.assertEqual(len(set(v.links)), len(v.links))

    @python_paths
    def test_limits(self):
        v, _ = term(30, 3)
        v.links.extend("u%d" % i for i in range(vtmod.MAX_LINKS - 1))
        v._links_at = 1 << 30
        self.assertEqual(len(v.links), vtmod.MAX_LINKS)
        v.feed(b"\x1b]8;;http://one-too-many/\x07A")
        self.assertEqual(v.styles[v._rows[0][1][0]][4], 0)
        self.assertEqual(len(v.links), vtmod.MAX_LINKS)
        self.assertEqual(v._link_id("x" * (vtmod.MAX_URL + 1)), 0)


class TestClipboard(unittest.TestCase):
    def clip(self, data, **kw):
        got = []
        v, out = term(on_clipboard=lambda sel, raw: got.append((sel, raw)), **kw)
        v.feed(data)
        return got, out

    def test_write_reaches_the_policy(self):
        got, out = self.clip(b"\x1b]52;c;" + base64.b64encode(b"hello \xff") + b"\x07")
        self.assertEqual(got, [("c", b"hello \xff")])
        self.assertEqual(out, [])
        got, _ = self.clip(b"\x1b]52;pc;aGk=\x1b\\\x1b]52;;aGk=\x07")
        self.assertEqual(got, [("pc", b"hi"), ("", b"hi")])

    def test_read_is_denied(self):
        got, out = self.clip(b"\x1b]52;c;?\x07")
        self.assertEqual((got, out), ([], []))

    def test_bad_base64_is_dropped(self):
        got, _ = self.clip(b"\x1b]52;c;not base64!\x07\x1b]52;c;aGk\x07\x1b]52;c\x07"
                           b"\x1b]52;c;aG k=\x07" + "\x1b]52;c;aGk=é\x07".encode())
        self.assertEqual(got, [])

    def test_size_limit(self):
        ok = base64.b64encode(b"x" * 70000)
        got, _ = self.clip(b"\x1b]52;c;" + ok + b"\x07")
        self.assertEqual(got, [("c", b"x" * 70000)])
        big = base64.b64encode(b"x" * 200000)
        got, _ = self.clip(b"\x1b]52;c;" + big + b"\x07")
        self.assertEqual(got, [])
        v, _ = term(on_clipboard=lambda s, d: got.append(d))
        for i in range(0, len(big), 1000):
            v.feed((b"\x1b]52;c;" if i == 0 else b"") + big[i:i + 1000])
        v.feed(b"\x07")
        self.assertEqual(got, [])

    def test_without_a_policy_nothing_happens(self):
        v, out = term()
        v.feed(b"\x1b]52;c;aGk=\x07")
        self.assertEqual((out, v.unknown), ([], 0))


class TestMarks(unittest.TestCase):
    def test_marks_carry_absolute_lines(self):
        v, _ = term(20, 4)
        v.feed(b"\x1b]133;A\x07$ \x1b]133;B\x07ls\r\n\x1b]133;C\x07a\r\nb\r\nc\r\nd\r\n"
               b"\x1b]133;D;0\x07\x1b]133;A\x07$ ")
        self.assertEqual(v.marks, [(0, "A", ""), (0, "B", ""), (1, "C", ""),
                                   (5, "D", "0"), (5, "A", "")])
        self.assertEqual(v.top, 2)
        self.assertEqual(v.history_text(0, 1), ["$ ls"])

    def test_not_on_the_alternate_screen_and_bounded(self):
        v, _ = term(20, 4)
        v.feed(b"\x1b[?1049h\x1b]133;A\x07\x1b[?1049l\x1b]133;Z\x07\x1b]133;\x07")
        self.assertEqual(v.marks, [])
        v.feed(b"\x1b]133;D;%s\x07" % (b"9" * 500))
        self.assertEqual(len(v.marks[0][2]), 64)
        v.feed(b"\x1b]133;A\x07" * 6000)
        self.assertLessEqual(len(v.marks), 4096)


class TestStringsNeverRaise(unittest.TestCase):
    def test_sequences(self):
        v, out = term(on_clipboard=lambda s, d: None)
        for seq in SEQUENCES:
            v.feed(seq)
        for r in out:
            self.assertIsInstance(r, bytes)


if __name__ == "__main__":
    unittest.main()
