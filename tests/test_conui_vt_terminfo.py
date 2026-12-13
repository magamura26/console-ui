"""
terminfo coverage of the terminal emulator (conmux plan U3.8).

Panes run with ``TERM=xterm-256color`` (the target has no ``tic``, so conmux
cannot install an entry of its own). This test holds the emulator to that
entry: it walks every string capability through ``curses.tigetstr`` and
``curses.tparm``, feeds what a program would write, and fails on any
sequence the emulator counts as unknown, unless the capability is on the
ignore list below, which gives one reason per entry. A second part checks
what the central capabilities do.

Skipped where ``curses`` or the entry is missing (Windows). The curses
calls run in a child process: ``setupterm`` works once per process.
"""
import json
import os
import re
import struct
import subprocess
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

from console_ui.vt import Vt  # noqa: E402

TERM = "xterm-256color"

#: the string capabilities of terminfo(5), in the order of <term.h>
STANDARD = """
cbt bel cr csr tbc clear el ed hpa cmdch cup cud1 home civis cub1 mrcup cnorm cuf1 ll
cuu1 cvvis dch1 dl1 dsl hd smacs blink bold smcup smdc dim smir invis prot rev smso smul
ech rmacs sgr0 rmcup rmdc rmir rmso rmul flash ff fsl is1 is2 is3 if ich1 il1 ip kbs
ktbc kclr kctab kdch1 kdl1 kcud1 krmir kel ked kf0 kf1 kf10 kf2 kf3 kf4 kf5 kf6 kf7 kf8
kf9 khome kich1 kil1 kcub1 kll knp kpp kcuf1 kind kri khts kcuu1 rmkx smkx lf0 lf1 lf10
lf2 lf3 lf4 lf5 lf6 lf7 lf8 lf9 rmm smm nel pad dch dl cud ich indn il cub cuf rin cuu
pfkey pfloc pfx mc0 mc4 mc5 rep rs1 rs2 rs3 rf rc vpa sc ind ri sgr hts wind ht tsl uc hu
iprog ka1 ka3 kb2 kc1 kc3 mc5p rmp acsc pln kcbt smxon rmxon smam rmam xonc xoffc enacs
smln rmln kbeg kcan kclo kcmd kcpy kcrt kend kent kext kfnd khlp kmrk kmsg kmov knxt kopn
kopt kprv kprt krdo kref krfr krpl krst kres ksav kspd kund kBEG kCAN kCMD kCPY kCRT kDC
kDL kslt kEND kEOL kEXT kFND kHLP kHOM kIC kLFT kMSG kMOV kNXT kOPT kPRV kPRT kRDO kRPL
kRIT kRES kSAV kSPD kUND rfi kf11 kf12 kf13 kf14 kf15 kf16 kf17 kf18 kf19 kf20 kf21 kf22
kf23 kf24 kf25 kf26 kf27 kf28 kf29 kf30 kf31 kf32 kf33 kf34 kf35 kf36 kf37 kf38 kf39 kf40
kf41 kf42 kf43 kf44 kf45 kf46 kf47 kf48 kf49 kf50 kf51 kf52 kf53 kf54 kf55 kf56 kf57 kf58
kf59 kf60 kf61 kf62 kf63 el1 mgc smgl smgr fln sclk dclk rmclk cwin wingo hup dial qdial
tone pulse hook pause wait u0 u1 u2 u3 u4 u5 u6 u7 u8 u9 op oc initc initp scp setf setb
cpi lpi chr cvr defc swidm sdrfq sitm slm smicm snlq snrmq sshm ssubm ssupm sum rwidm
ritm rlm rmicm rshm rsubm rsupm rum mhpa mcud1 mcub1 mcuf1 mvpa mcuu1 porder mcud mcub
mcuf mcuu scs smgb smgbp smglp smgrp smgt smgtp sbim scsd rbim rcsd subcs supcs docr
zerom csnm kmous minfo reqmp getm setaf setab pfxl devt csin s0ds s1ds s2ds s3ds smglr
smgtb birep binel bicr colornm defbi endbi setcolor slines dispc smpch rmpch smsc rmsc
pctrm scesc scesa ehhlm elhlm elohlm erhlm ethlm evhlm sgr1 slength OTi2 OTrs4 OTnl OTbc
OTko OTma OTG2 OTG3 OTG1 OTG4 OTGR OTGL OTGU OTGD OTGH OTGV OTGC meml memu box1
""".split()

#: user-defined capabilities xterm entries carry; the compiled entry is read
#: for more when it is found
EXTENDED = """
AX BD BE Cr Cs E0 E3 Enmg Ms PE PS RV Rmol S0 Se Setulc Smol Smulx Ss Sync TS XM XR XT
fd fe grbom gsbom rmxx rv smxx xm xr
""".split()

#: The ignore list. Capabilities that are not fed or that the emulator may
#: count as unknown, each with its reason.
IGNORE = {
    "smglr": ("unknown", "sets left and right margins (DECLRMM ?69h + DECSLRM); the emulator "
                         "has no horizontal margins, no program in the corpus sets them, and "
                         "mgc (?69l, clear them) is accepted"),
    "u6": ("not output", "the format of the cursor position report the terminal sends"),
    "u8": ("not output", "the format of the device attributes report the terminal sends"),
    "xm": ("not output", "the format of an SGR mouse report the terminal sends"),
    "rv": ("not output", "the format of the secondary device attributes report"),
    "xr": ("not output", "the format of the XTVERSION report"),
    "PS": ("not output", "the marker the terminal sends before a bracketed paste"),
    "PE": ("not output", "the marker the terminal sends after a bracketed paste"),
    "acsc": ("not output", "the line-drawing map, not a sequence; its pairs are checked in "
                           "test_line_drawing_map"),
}
#: and by rule: every capability whose name starts with "k" is a key, what
#: the keyboard sends (console_ui/keyenc.py), never what a program writes.

CHILD = r"""
import curses, json, os, sys
term, names = sys.argv[1], sys.argv[2].split(",")
try:
    curses.setupterm(term, os.open(os.devnull, os.O_WRONLY))
except curses.error as exc:
    print(json.dumps({"error": str(exc)}))
    sys.exit(0)
out = {}
for name in names:
    v = curses.tigetstr(name)
    if not v:
        continue
    variants = []
    if b"%" not in v:
        variants.append(v)
    elif b"%s" in v:
        variants.append(v.replace(b"%p1%s", b"c").replace(b"%p2%s", b"aGk="))
    else:
        k = max([int(v[i + 2:i + 3]) for i in range(len(v) - 2) if v[i:i + 2] == b"%p"] or [0])
        if name == "sgr":
            sets = [[0] * 9, [1] * 9] + [[int(i == j) for j in range(9)] for i in range(9)]
        elif name in ("setaf", "setab", "setf", "setb"):
            sets = [[0], [1], [7], [8], [9], [15], [16], [100], [255]]
        elif name == "rep":
            sets = [[120, 5], [121, 1], [122, 300]]
        elif name == "csr":
            sets = [[2, 10], [0, 23]]
        else:
            sets = [[1] * k, list(range(2, 2 + k)), [0] * k, [200] * k]
        for args in sets:
            variants.append(curses.tparm(v, *args))
    out[name] = [x.hex() for x in variants]
print(json.dumps(out))
"""


def extended_names():
    """The user-defined string capabilities of the compiled entry, when it
    is where ncurses keeps it (the format of term(5))."""
    dirs = [os.environ.get("TERMINFO", ""), os.path.expanduser("~/.terminfo"),
            "/etc/terminfo", "/lib/terminfo", "/usr/share/terminfo", "/usr/lib/terminfo"]
    for d in dirs:
        path = os.path.join(d, TERM[0], TERM)
        if d and os.path.isfile(path):
            break
    else:
        return None, None
    with open(path, "rb") as f:
        d = f.read()
    try:
        magic, nsz, nb, nn, ns, ssz = struct.unpack_from("<6h", d)
        wide = 4 if magic == 0o1036 else 2
        p = 12 + nsz + nb
        p += p & 1
        p += nn * wide
        present = sum(1 for o in struct.unpack_from("<%dh" % ns, d, p) if o >= 0)
        p += ns * 2 + ssz
        p += p & 1
        if p + 10 > len(d):
            return present, []
        eb, en, es, _eo, esz = struct.unpack_from("<5h", d, p)
        p += 10 + eb
        p += p & 1
        p += en * wide
        voffs = struct.unpack_from("<%dh" % es, d, p)
        p += es * 2
        noffs = struct.unpack_from("<%dh" % (eb + en + es), d, p)
        p += (eb + en + es) * 2
        tab = d[p:p + esz]
        base = 0
        for o in voffs:
            if o >= 0:
                base = max(base, tab.index(b"\0", o) + 1)
        names = [tab[base + o:tab.index(b"\0", base + o)].decode("ascii") for o in noffs]
        return present, names[eb + en:]
    except (struct.error, ValueError, UnicodeError):
        return None, None


def load():
    try:
        import curses  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise unittest.SkipTest("no curses here: %s" % exc)
    present, ext = extended_names()
    names = sorted(set(STANDARD) | set(EXTENDED) | set(ext or ()))
    proc = subprocess.run([sys.executable, "-c", CHILD, TERM, ",".join(names)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr.decode("utf-8", "replace"))
    caps = json.loads(proc.stdout.decode("ascii"))
    if "error" in caps:
        raise unittest.SkipTest("no %s entry: %s" % (TERM, caps["error"]))
    caps = dict((k, [bytes.fromhex(x) for x in v]) for k, v in caps.items())
    return caps, present, ext


PADDING = re.compile(rb"\$<[^>]*>")


def fresh():
    v = Vt(80, 24)
    v.feed(b"some text on the screen\r\nsecond line\r\n\x1b[5;10H")
    return v


class TestTerminfo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.caps, cls.present, cls.ext = load()

    def test_the_walk_misses_no_capability(self):
        self.assertEqual(len(set(STANDARD)), len(STANDARD))
        self.assertEqual(len(STANDARD), 414)
        if self.present is None:
            self.skipTest("compiled entry not found: the count cannot be checked")
        got = [n for n in self.caps if n in set(STANDARD)]
        self.assertEqual(len(got), self.present,
                         "the entry has standard strings the walk did not reach")
        for n in self.ext:
            if n not in self.caps:
                self.fail("extended capability %s was not read" % n)
        self.assertGreater(len(self.caps), 150)

    def test_every_output_capability_is_known(self):
        fed = 0
        bad = []
        for name in sorted(self.caps):
            if name.startswith("k") or IGNORE.get(name, ("",))[0] == "not output":
                continue
            for seq in self.caps[name]:
                v = fresh()
                v.feed(PADDING.sub(b"", seq))
                fed += 1
                if v.unknown and name not in IGNORE:
                    bad.append((name, seq, v.unknown_log))
                self.assertEqual(v._st, 0, "%s left the parser inside a sequence" % name)
        self.assertEqual(bad, [])
        self.assertGreater(fed, 150)

    def test_the_ignore_list_is_not_stale(self):
        for name, (kind, reason) in IGNORE.items():
            self.assertGreater(len(reason), 20, name)
            if kind == "unknown" and name in self.caps:
                counted = 0
                for seq in self.caps[name]:
                    v = fresh()
                    v.feed(PADDING.sub(b"", seq))
                    counted += v.unknown
                self.assertGreater(counted, 0, "%s is handled now: take it off the list" % name)
            else:
                self.assertIn(kind, ("unknown", "not output"))

    def test_keys_are_input(self):
        keys = [n for n in self.caps if n.startswith("k")]
        self.assertGreater(len(keys), 50)
        self.assertEqual(self.caps["kcuu1"], [b"\x1bOA"])     # with smkx, as keyenc sends

    def cap(self, name, i=0):
        return PADDING.sub(b"", self.caps[name][i])

    def test_cursor_capabilities(self):
        c = self.caps
        v = fresh()
        v.feed(c["cup"][1])                         # tparm(cup, 2, 3)
        self.assertEqual(v.cursor()[:2], (3, 2))
        v.feed(c["home"][0])
        self.assertEqual(v.cursor()[:2], (0, 0))
        v.feed(c["cud"][1] + c["cuf"][1])
        self.assertEqual(v.cursor()[:2], (2, 2))
        v.feed(c["cuu1"][0] + c["cub1"][0] + c["cuf1"][0] + c["cud1"][0])
        self.assertEqual(v.cursor()[:2], (2, 2))
        v.feed(c["hpa"][1] + c["vpa"][1])
        self.assertEqual(v.cursor()[:2], (2, 2))
        v.feed(c["cuu"][1] + c["cub"][1])
        self.assertEqual(v.cursor()[:2], (0, 0))
        v.feed(c["sc"][0] + c["cup"][3] + c["rc"][0])
        self.assertEqual(v.cursor()[:2], (0, 0))
        v.feed(b"\t" + c["cbt"][0])
        self.assertEqual(v.cx, 0)
        v.feed(c["cup"][1] + c["hts"][0] + c["cr"][0] + c["ht"][0])
        self.assertEqual(v.cx, 3)
        v.feed(c["tbc"][0] + c["cr"][0] + c["ht"][0])
        self.assertEqual(v.cx, 79)
        v.feed(c["nel"][0])
        self.assertEqual(v.cursor()[:2], (0, 3))

    def test_erase_and_edit_capabilities(self):
        c = self.caps
        v = Vt(20, 5)
        v.feed(b"0123456789\r\nabcdefghij\r\nXYZ" + c["cup"][1])       # row 2, col 3
        v.feed(c["el"][0])
        self.assertEqual(v.text()[2].rstrip(), "XYZ")
        v.feed(c["cuu1"][0] + c["el1"][0])
        self.assertEqual(v.text()[1], "    efghij          ")
        v.feed(c["ich"][1])                         # two blanks at column 3
        self.assertEqual(v.text()[1], "      efghij        ")
        v.feed(b"\r" + c["dch"][1] + c["cuf"][1] + c["ech"][1])
        self.assertEqual(v.text()[1], "    efghij          ")
        v.feed(c["home"][0] + c["il1"][0])
        self.assertEqual(v.text()[1].rstrip(), "0123456789")
        v.feed(c["dl1"][0] + c["dl"][0])
        self.assertEqual(v.text()[1].rstrip(), "XYZ")
        v.feed(c["clear"][0])
        self.assertEqual("".join(v.text()).strip(), "")
        self.assertEqual(v.cursor()[:2], (0, 0))
        v.feed(b"a\r\nb\r\nc\r\nd\r\ne\r\nf" + c["E3"][0])
        self.assertEqual(v.history_text(), [])
        v.feed(c["home"][0] + c["ed"][0])
        self.assertEqual("".join(v.text()).strip(), "")
        v.feed(c["rep"][0])                         # x five times
        self.assertEqual(v.text()[0].rstrip(), "xxxxx")

    def test_scrolling_capabilities(self):
        c = self.caps
        v = Vt(20, 12)
        v.feed(b"".join(b"line %d\r\n" % i for i in range(11)) + b"line 11")
        v.feed(c["csr"][0])                         # rows 3-11 (2;10 counted from 0)
        self.assertEqual((v._top, v._bot), (2, 10))
        v.feed(c["cup"][3] + c["indn"][1])
        self.assertEqual(v.text()[2].rstrip(), "line 4")
        v.feed(c["rin"][1])
        self.assertEqual(v.text()[4].rstrip(), "line 4")
        v.feed(c["cup"][1] + c["ri"][0])
        self.assertEqual(v.text()[3].rstrip(), "")
        v.feed(c["cup"][3])
        self.assertEqual(v.text()[0].rstrip(), "line 0")
        self.assertEqual(v.text()[11].rstrip(), "line 11")

    def test_mode_capabilities(self):
        c = self.caps
        v = fresh()
        v.feed(c["smcup"][0])
        self.assertTrue(v.modes.alt_screen)
        v.feed(c["rmcup"][0])
        self.assertFalse(v.modes.alt_screen)
        self.assertEqual(v.text()[0].rstrip(), "some text on the screen")
        v.feed(c["civis"][0])
        self.assertFalse(v.modes.cursor_visible)
        v.feed(c["cvvis"][0])
        self.assertTrue(v.modes.cursor_visible and v.modes.cursor_blink)
        v.feed(c["cnorm"][0])
        self.assertTrue(v.modes.cursor_visible and not v.modes.cursor_blink)
        v.feed(c["smkx"][0])
        self.assertTrue(v.modes.decckm and v.modes.keypad)
        v.feed(c["rmkx"][0])
        self.assertFalse(v.modes.decckm or v.modes.keypad)
        v.feed(c["rmam"][0])
        self.assertFalse(v.modes.autowrap)
        v.feed(c["smam"][0] + c["smir"][0])
        self.assertTrue(v.modes.autowrap and v.modes.insert)
        v.feed(c["rmir"][0] + self.cap("flash"))
        self.assertFalse(v.modes.insert or v.modes.reverse_screen)
        v.feed(c["Ss"][1])
        self.assertEqual(v.cursor()[3], 2)
        v.feed(c["Se"][0])
        self.assertEqual(v.cursor()[3], 2)          # Se is "CSI 2 q": steady block
        v.feed(c["XM"][0])
        self.assertEqual((v.modes.mouse_mode, v.modes.mouse_sgr), (1000, True))
        v.feed(c["XM"][2])
        self.assertEqual((v.modes.mouse_mode, v.modes.mouse_sgr), (0, False))
        for name, attr in (("BE", "bracketed_paste"), ("fe", "focus_events")):
            if name in c:
                v.feed(c[name][0])
                self.assertTrue(getattr(v.modes, attr))
        v.feed(c["smkx"][0] + c["rs1"][0])
        self.assertFalse(v.modes.decckm)
        self.assertEqual("".join(v.text()).strip(), "")

    def test_style_capabilities(self):
        from console_ui import vt as m
        c = self.caps
        table = (("bold", m.BOLD), ("dim", m.DIM), ("blink", m.BLINK), ("rev", m.REVERSE),
                 ("smso", m.REVERSE), ("smul", m.UNDERLINE), ("sitm", m.ITALIC),
                 ("invis", m.HIDDEN), ("smxx", m.STRIKE))
        for name, bit in table:
            v = fresh()
            v.feed(c[name][0])
            self.assertEqual(v.styles[v._sid], (0, 0, bit, 0, 0), name)
        for on, off in (("smso", "rmso"), ("smul", "rmul"), ("sitm", "ritm"), ("smxx", "rmxx")):
            v = fresh()
            v.feed(c[on][0] + c[off][0])
            self.assertEqual(v._sid, 0, off)
        v = fresh()
        v.feed(c["bold"][0] + c["smul"][0] + c["setaf"][1] + c["sgr0"][0])
        self.assertEqual(v._sid, 0)
        want = [m.COLOR_INDEX | n for n in (0, 1, 7, 8, 9, 15, 16, 100, 255)]
        for i, colour in enumerate(want):
            v = fresh()
            v.feed(c["setaf"][i] + c["setab"][i])
            self.assertEqual(v.styles[v._sid], (colour, colour, 0, 0, 0))
            v.feed(c["op"][0])
            self.assertEqual(v._sid, 0)
        # sgr: standout, underline, reverse, blink, dim, bold, invis, protect, altcharset
        bits = (m.REVERSE, m.UNDERLINE, m.REVERSE, m.BLINK, m.DIM, m.BOLD, m.HIDDEN, 0, 0)
        for i in range(9):
            v = fresh()
            v.feed(c["sgr"][2 + i] + b"q")
            self.assertEqual(v.styles[v._sid][2], bits[i], i)
            self.assertEqual(v._rows[4][0][9], "─" if i == 8 else "q")
        v = fresh()
        v.feed(c["sgr"][1] + c["sgr"][0] + b"q")
        self.assertEqual((v._sid, v._rows[4][0][9]), (0, "q"))

    def test_line_drawing_map(self):
        c = self.caps
        acsc = c["acsc"][0].decode("ascii")
        want = {"q": "─", "x": "│", "l": "┌", "k": "┐", "m": "└",
                "j": "┘", "t": "├", "u": "┤", "v": "┴", "w": "┬",
                "n": "┼", "a": "▒", "`": "◆", "~": "·", "f": "°",
                "g": "±", "y": "≤", "z": "≥", "{": "π", "|": "≠",
                "}": "£", "o": "⎺", "p": "⎻", "r": "⎼", "s": "⎽"}
        for i in range(0, len(acsc), 2):
            vt100, sent = acsc[i], acsc[i + 1]
            v = Vt(10, 2)
            v.feed(c["smacs"][0] + sent.encode() + c["rmacs"][0] + sent.encode())
            self.assertEqual(v._rows[0][0][1], sent)
            self.assertNotEqual(v._rows[0][0][0], sent, vt100)
            if vt100 in want:
                self.assertEqual(v._rows[0][0][0], want[vt100], vt100)
        self.assertGreaterEqual(len(acsc), 50)

    def test_queries_and_strings(self):
        c = self.caps
        out = []
        got = []
        v = Vt(80, 24, on_reply=out.append, on_clipboard=lambda s, d: got.append((s, d)))
        v.feed(c["cup"][1] + c["u7"][0] + c["u9"][0])
        self.assertEqual(out, [b"\x1b[3;4R", b"\x1b[?62;22c"])
        self.assertTrue(re.fullmatch(rb"\x1b\[(\d+);(\d+)R", out[0]))       # the shape of u6
        self.assertTrue(re.fullmatch(rb"\x1b\[\?[;0-9]*c", out[1]))         # the shape of u8
        v.feed(c["Ms"][0])
        self.assertEqual(got, [("c", b"hi")])
        v.feed(c["Cs"][0] + c["Cr"][0] + c["oc"][0] + c["initc"][0])
        self.assertEqual((v.unknown, len(out)), (0, 2))


if __name__ == "__main__":
    unittest.main()
