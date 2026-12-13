"""X4.2 security checklist, hostile pane output and hostile pastes, end to
end through a real server: queries that would echo pane-supplied text get
nothing written back to the PTY; a paste holding ``ESC [ 201 ~`` reaches
the pane without it (ESC stripped without bracketed paste); OSC 52 writes
go only to the client active on the pane's window, at most 100 KiB."""
import re
import sys
import unittest

from tests.multi_support import MultiTest
from tests.support import LINUX

if LINUX:
    from conmux import proto  # noqa: F401

# The pane program: raw mode; writes argv[1] (escapes), then reads its
# input until argv[2] (escapes) has arrived and prints everything it read
# as hex on a line "GOT:<hex>".
ECHO_HEX = r"""
import os, sys, tty
tty.setraw(0)
dec = lambda s: s.encode().decode('unicode_escape').encode('latin-1')
os.write(1, dec(sys.argv[1]))
end = dec(sys.argv[2])
got = b''
while end not in got:
    b = os.read(0, 4096)
    if not b:
        break
    got += b
os.write(1, b'\r\nGOT:' + got.hex().encode() + b'\r\n')
os.read(0, 1)
"""


def echo_hex(first, until):
    return [sys.executable, "-c", ECHO_HEX, first, until]


def got_bytes(lines):
    for line in lines:
        if line.startswith("GOT:"):
            return bytes.fromhex(line[4:])
    return None


class HostileOutput(MultiTest):
    def test_hostile_queries_get_no_answer_on_the_pty(self):
        # a title and strings a reply could carry, then the queries that
        # would echo them (title / icon report, DECRQSS, XTGETTCAP, OSC 52
        # read, ENQ answerback), then a cursor report as the fence: replies
        # are written in order, so anything answered would come before it
        first = (r"\x1b]2;rm -rf ~\x07\x1b]1;evil\x07"
                 r"\x1b[21t\x1b[20t\x1bP$qm\x1b\\\x1bP$q\"p\x1b\\\x1bP+q544e\x1b\\"
                 r"\x1b]52;c;?\x07\x1b]52;p;?\x1b\\\x05"
                 r"\x1b[6n")
        a = self.raw((80, 25))
        p = self.new(a, echo_hex(first, "R"))
        a.wait_text(p, "GOT:")
        got = got_bytes(a.text(p))
        self.assertIsNotNone(got)
        self.assertRegex(got, re.compile(rb"\A\x1b\[\d+;\d+R\Z"), got)
        self.assertEqual(a.titles.get(p), "rm -rf ~")       # the title existed


class Paste(MultiTest):
    def test_paste_cannot_end_the_bracket(self):
        from console_ui import keyenc
        hostile = "echo a\x1b[201~; rm -rf ~\x1b[20\x1b[201~1~\n"
        a = self.raw((90, 25))
        # bracketed paste on: the program ends at the real closing bracket
        p = self.new(a, echo_hex(r"\x1b[?2004hREADY\r\n", r"\x1b[201~"))
        a.wait_text(p, "READY")
        a.paste(p, hostile)
        a.wait_text(p, "GOT:")
        got = got_bytes(a.text(p))
        self.assertTrue(got.startswith(b"\x1b[200~"), got)
        self.assertTrue(got.endswith(b"\x1b[201~"), got)
        self.assertEqual(got.count(b"\x1b[201~"), 1, got)
        self.assertNotIn(b"\x1b[201~", got[6:-6])
        self.assertEqual(got[6:-6], b"echo a; rm -rf ~\x1b[201~\r".replace(b"\x1b[201~", b""))
        # the same through the real client app
        q = a.ok("new-window", {"cwd": "/", "env": [],
                                "command": echo_hex(r"\x1b[?2004hREADY\r\n", r"\x1b[201~")})["pane"]
        a.wait_text(q, "READY")
        app = self.app((90, 25))
        self.wait_app(app, lambda: app.active_pane == q, "the app on the new window")
        app._dispatch(("PASTE", hostile))
        app.conn.flush()
        a.wait_text(q, "GOT:")
        self.assertEqual(got_bytes(a.text(q)), got)
        # bracketed paste off: every ESC is removed
        r = a.ok("new-window", {"cwd": "/", "env": [],
                                "command": echo_hex(r"READY\r\n", "END")})["pane"]
        a.wait_text(r, "READY")
        a.paste(r, "x\x1b[31my\x1b[201~\x1bEND")
        a.wait_text(r, "GOT:")
        got = got_bytes(a.text(r))
        self.assertNotIn(b"\x1b", got)
        self.assertEqual(got, keyenc.encode_paste("x\x1b[31my\x1b[201~\x1bEND"))
        self.assertEqual(got, b"x[31my[201~END")


# A program that writes what each key maps to (fanout tests' pattern).
KEYS = r"""
import base64, os, sys, tty
tty.setraw(0)
def osc52(data, marker):
    return b"\x1b]52;c;" + base64.b64encode(data) + b"\x07" + marker + b"\r\n"
table = eval(sys.argv[1])
os.write(1, b'READY\r\n')
while True:
    k = os.read(0, 1)
    if not k or k == b'q':
        break
    out = table.get(k)
    if out is not None:
        os.write(1, out)
"""


class Clipboard(MultiTest):
    def test_osc52_write_only_to_the_active_client_capped(self):
        big = b"z" * (80 * 1024)                    # base64: 109 KiB > the 100 KiB cap
        edge = b"y" * (74 * 1024)                   # base64 + "52;c;": just under 100 KiB
        # built by the program itself (an argument of 200 KiB is too long)
        table = ('{b"c": osc52(b"one", b"C1"), b"d": osc52(b"two", b"D2"),'
                 ' b"b": osc52(b"z" * %d, b"BIG"), b"e": osc52(b"y" * %d, b"EDGE"),'
                 ' b"h": osc52(b"hidden", b"H5\\x07")}' % (len(big), len(edge)))
        a = self.raw((80, 25))
        p = self.new(a, [sys.executable, "-c", KEYS, table])
        b = self.raw((70, 25))
        ro = self.raw((60, 20), readonly=True)       # attached last, never active
        for c in (a, b, ro):
            c.wait_text(p, "READY")
        a.key(p, "c")                                # a typed last: a is active
        for c in (a, b, ro):
            c.wait_text(p, "C1")
        a.wait(lambda: a.clipboard, what="a's clipboard")
        self.assertEqual(a.clipboard, [(p, "c", b"one")])
        self.assertEqual((b.clipboard, ro.clipboard), ([], []))
        b.key(p, "d")                                # now b is active
        for c in (a, b, ro):
            c.wait_text(p, "D2")
        b.wait(lambda: b.clipboard, what="b's clipboard")
        self.assertEqual(b.clipboard, [(p, "c", b"two")])
        self.assertEqual((len(a.clipboard), ro.clipboard), (1, []))
        # 100 KiB of OSC 52 body passes, more is dropped
        b.key(p, "e")
        b.wait(lambda: len(b.clipboard) == 2, what="the 100 KiB clipboard")
        self.assertEqual(b.clipboard[1][2], edge)
        b.key(p, "b")
        b.wait_text(p, "BIG")
        self.round_trip(b)
        self.assertEqual(len(b.clipboard), 2)
        # a pane of a window that is not shown sends nothing (its bell,
        # pushed in the same pass as a clipboard would be, says when)
        b.ok("new-window", {"cwd": "/", "env": [], "command": ["cat"]})
        self.assertEqual(len(b.layout["windows"]), 2)      # LAYOUT came before the REPLY
        b.key(p, "h")
        b.wait(lambda: p in b.bells, what="the hidden pane's bell")
        self.round_trip(b)
        self.assertEqual((len(a.clipboard), len(b.clipboard), ro.clipboard), (1, 2, []))


if __name__ == "__main__":
    unittest.main()
