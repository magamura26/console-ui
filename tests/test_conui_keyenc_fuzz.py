"""
Round-trip tests for console_ui/keyenc.py (conmux group U2.3):
``keyboard.decode_bytes(encode_key(k)) == [k]`` for every key name the decoder
can produce, in every mode that matters, with each place where decoding is
lossy by nature written down as an exact equivalence class (``legacy_expect``
and ``kitty_expect`` below), plus 10 000 random mouse events (SGR through the
real decoder, the byte forms through a reader written here), 10 000 random
pastes and a random-name property test: whatever ``encode_key`` emits is
either nothing or something the decoder reads without ``"UNKNOWN"`` (the
documented exceptions: application cursor keys, keypad names, legacy Alt plus
a non-ASCII character).

The set of names is not typed in: it is every distinct string the decoder
returns for single bytes, ESC + byte, SS3, CSI letters and ``~`` keys with
every modifier parameter 1..16 and CSI u for code points 0..0x24f plus samples
up to U+10FFFF with every modifier parameter, and plain UTF-8 characters.
"""
import collections
import os
import random
import re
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

from console_ui import keyboard, keynames  # noqa: E402
from console_ui.keyenc import (Modes, encode_focus, encode_key,  # noqa: E402
                               encode_mouse, encode_paste)

SEED = 20261211


def decode(data):
    return keyboard.decode_bytes(bytearray(data), flush=True)


# ---------------------------------------------------------------------------
# Every name the decoder can produce
# ---------------------------------------------------------------------------

_NAMES = []


def reachable_names():
    """Sorted list of the distinct key names (strings other than "UNKNOWN")
    the decoder returns over a systematic corpus of input bytes."""
    if _NAMES:
        return _NAMES
    found = set()

    def add(data):
        for e in decode(data):
            if isinstance(e, str):
                found.add(e)

    for b in range(0x80):
        add(bytes([b]))
        add(b"\x1b" + bytes([b]))
    for b in range(0x20, 0x7f):
        add(b"\x1bO" + bytes([b]))
    mods = range(1, 17)
    for f in b"ABCDHFZPQRSIO":
        f = bytes([f])
        add(b"\x1b[" + f)
        add(b"\x1b[1" + f)
        for m in mods:
            add(b"\x1b[1;%d" % m + f)
    for n in range(1, 31):
        add(b"\x1b[%d~" % n)
        for m in mods:
            add(b"\x1b[%d;%d~" % (n, m))
    cps = list(range(0, 0x250)) + [0x3b1, 0x20ac, 0x1c5, 0x130, 0xdf, 0xd7ff,
                                   0xe000, 0xf8ff, 0x1f600, 0x10ffff]
    for cp in cps:
        add(b"\x1b[%du" % cp)
        for m in mods:
            add(b"\x1b[%d;%du" % (cp, m))
        if cp >= 0x20 and not 0xd800 <= cp <= 0xdfff:
            add(chr(cp).encode("utf-8"))
    found.discard("UNKNOWN")
    found.add("EOF")
    _NAMES.extend(sorted(found))
    return _NAMES


# ---------------------------------------------------------------------------
# The equivalence classes
# ---------------------------------------------------------------------------

_SPLIT = re.compile(r"((?:CTRL_|ALT_|SHIFT_)*)(.*)\Z", re.S)
_NAV = frozenset(["UP", "DOWN", "LEFT", "RIGHT", "HOME", "END", "INSERT",
                  "DELETE", "PGUP", "PGDN", "BACKTAB"]
                 + ["F%d" % i for i in range(1, 13)])
_ARROWS = frozenset(["UP", "DOWN", "LEFT", "RIGHT"])
_C0KEYS = ("ENTER", "TAB", "BACKSPACE", "ESCAPE")
_CTRL_PUNCT = {"@": 0, " ": 0, "[": 27, "\\": 28, "]": 29, "^": 30, "_": 31,
               "?": 127}


def _is_c0(c):
    return len(c) == 1 and (ord(c) < 0x20 or ord(c) == 0x7f)


def kitty_expect(name, m):
    """``(class, events)``: what ``decode(encode_key(name, m))`` must be when
    the pane enabled kitty flag 1 or 8. Classes:
    ``same``        reads back as ``name``;
    ``arrow-ss3``   an unmodified arrow in application mode: ESC O A, which the
                    decoder cannot read ("UNKNOWN");
    ``spelling``    a spelling only the decoder's CSI u branch makes
                    (``ALT_CTRL_A``, ``SHIFT_CTRL_A``, ``ALT_\\x01``,
                    ``ALT_\\r``) for the key it stands for (``CTRL_ALT_A``,
                    ``CTRL_A``, ``ALT_ENTER``);
    ``dropped``     no key: modified focus names, a "character" of two code
                    points (``ALT_`` + the lower case of U+0130);
    ``focus-off``   FOCUS_IN / FOCUS_OUT while 1004 is off: nothing."""
    pre, base = _SPLIT.match(name).groups()
    ctrl, alt, shift = "CTRL_" in pre, "ALT_" in pre, "SHIFT_" in pre
    if name in ("EOF",):
        return "dropped", []
    if base in ("FOCUS_IN", "FOCUS_OUT"):
        if pre:
            return "dropped", []
        return ("same", [name]) if m.focus_events else ("focus-off", [])
    if not pre and name in _ARROWS and m.decckm:
        return "arrow-ss3", ["UNKNOWN"]
    if base in _NAV or base in _C0KEYS:
        return "same", [name]
    if len(base) != 1:
        return "dropped", []
    if alt and _is_c0(base):
        if base in "\r\n":
            return "spelling", [keynames.modified("ENTER", ctrl, alt, shift)]
        if base == "\t":
            return "spelling", [keynames.modified("TAB", ctrl, alt, shift)]
        if base in "\x08\x7f":
            return "spelling", [keynames.modified("BACKSPACE", ctrl, alt, shift)]
        return "spelling", [keynames.modified(chr(ord(base) + 64), True, alt, False)]
    if ctrl and "A" <= base <= "Z" and (alt or shift):
        return "spelling", [keynames.modified(base, True, alt, False)]
    return "same", [name]


def legacy_expect(name, m):
    """``(class, events)`` for the legacy encodings (no kitty flag 1 or 8).
    Classes:
    ``same``          reads back as ``name``;
    ``arrow-ss3``     as above;
    ``ctrl-alias``    Ctrl+H / I / J / M are the bytes of BACKSPACE / TAB /
                      ENTER, Ctrl+[ is ESCAPE, Ctrl+? is BACKSPACE;
    ``no-modifier``   Ctrl / Shift on ENTER, TAB, BACKSPACE, ESCAPE: no byte
                      for it, the key reads back unmodified;
    ``alt-control``   Alt + control byte (ESC ESC for Alt+Escape): the decoder
                      names it ``ALT_`` + the raw character;
    ``alt-case``      Alt+letter: ESC + the letter, the decoder lower-cases it;
    ``alt-non-ascii`` ESC + UTF-8: lead byte as latin-1 + one UNKNOWN per
                      continuation byte;
    ``dropped``       no legacy encoding (Ctrl+digit, Alt + ``[ ] ^ _ O P``,
                      modified focus names ...): nothing is sent;
    ``focus-off``     FOCUS_IN / FOCUS_OUT while 1004 is off."""
    pre, base = _SPLIT.match(name).groups()
    ctrl, alt = "CTRL_" in pre, "ALT_" in pre
    if name == "EOF":
        return "dropped", []
    if base in ("FOCUS_IN", "FOCUS_OUT"):
        if pre:
            return "dropped", []
        return ("same", [name]) if m.focus_events else ("focus-off", [])
    if not pre and name in _ARROWS and m.decckm:
        return "arrow-ss3", ["UNKNOWN"]
    if base in _NAV:
        return "same", [name]
    if base in _C0KEYS:
        if alt:
            if base == "ESCAPE":
                return "alt-control", ["ESCAPE", "ESCAPE"]
            if base == "BACKSPACE" and ctrl:              # Ctrl+Backspace is ^H
                return "alt-control", ["ALT_\x08"]
            return "alt-control", ["ALT_" + {"ENTER": "\r", "TAB": "\t",
                                             "BACKSPACE": "\x7f"}[base]]
        return ("same" if not pre else "no-modifier"), [base]
    if len(base) != 1:
        return "dropped", []
    if _is_c0(base):
        if not alt:
            return "same", [name]
        if base in "\r\n":
            return "alt-control", ["ALT_\r"]
        if base == "\t":
            return "alt-control", ["ALT_\t"]
        if base in "\x08\x7f":
            return "alt-control", ["ALT_\x7f"]
        return "same", [name]
    if ctrl:
        u = base.upper()
        if len(u) == 1 and "A" <= u <= "Z":
            n = ord(u) - 64
        elif base in _CTRL_PUNCT:
            n = _CTRL_PUNCT[base]
        else:
            return "dropped", []
        if alt:
            if n == 27:
                return "alt-control", ["ESCAPE", "ESCAPE"]
            return "alt-control", ["ALT_" + chr(n)]
        if n in (8, 127):
            return "ctrl-alias", ["BACKSPACE"]
        if n == 9:
            return "ctrl-alias", ["TAB"]
        if n in (10, 13):
            return "ctrl-alias", ["ENTER"]
        if n == 27:
            return "ctrl-alias", ["ESCAPE"]
        if n == 0 or n >= 28:
            return "ctrl-alias", [chr(n)]
        if name == "CTRL_" + chr(n + 64):
            return "same", [name]
        return "ctrl-alias", ["CTRL_" + chr(n + 64)]
    if alt:
        if ord(base) < 128:
            if base in "[]^_OP":
                return "dropped", []
            return ("same", [name]) if base == base.lower() else ("alt-case", ["ALT_" + base.lower()])
        b = base.encode("utf-8")
        return "alt-non-ascii", ["ALT_" + chr(b[0]).lower()] + ["UNKNOWN"] * (len(b) - 1)
    return "same", [name]


def mode_matrix():
    out = []
    for flags in (0, 2, 4, 16, 2 | 4 | 16, 1, 1 | 2, 8, 9, 31):
        for decckm in (False, True):
            for focus in (False, True):
                out.append(Modes(kitty_flags=flags, decckm=decckm,
                                 focus_events=focus))
    return out


def expect_for(name, m):
    return (kitty_expect if m.kitty_flags & 9 else legacy_expect)(name, m)


class TestNameSet(unittest.TestCase):
    def test_the_corpus_covers_the_documented_names(self):
        names = set(reachable_names())
        for base in ("UP", "DOWN", "LEFT", "RIGHT", "HOME", "END", "INSERT",
                     "DELETE", "PGUP", "PGDN", "F1", "F2", "F3", "F4", "F5",
                     "F6", "F7", "F8", "F9", "F10", "F11", "F12"):
            for c in (False, True):
                for a in (False, True):
                    for s in (False, True):
                        self.assertIn(keynames.modified(base, c, a, s), names)
        for n in ("ENTER", "TAB", "BACKTAB", "BACKSPACE", "ESCAPE", "CTRL_C",
                  "CTRL_A", "CTRL_Z", "FOCUS_IN", "FOCUS_OUT", "SHIFT_ENTER",
                  "CTRL_TAB", "ALT_x", "ALT_A", "CTRL_ALT_A", "EOF", "\x00",
                  "\x1c", " ", "~", "é", "€", "\U0001f600"):
            self.assertIn(n, names)
        for o in range(0x20, 0x7f):
            self.assertIn(chr(o), names)
        self.assertGreater(len(names), 2000)
        self.assertNotIn("UNKNOWN", names)

    def test_classes_are_exactly_these(self):
        seen = collections.Counter()
        for m in mode_matrix():
            for n in reachable_names():
                seen[(m.kitty_flags & 9 != 0, expect_for(n, m)[0])] += 1
        self.assertEqual(sorted(set(k for k in seen)), sorted([
            (False, "alt-case"), (False, "alt-control"), (False, "alt-non-ascii"),
            (False, "arrow-ss3"), (False, "ctrl-alias"), (False, "dropped"),
            (False, "focus-off"), (False, "no-modifier"), (False, "same"),
            (True, "arrow-ss3"), (True, "dropped"), (True, "focus-off"),
            (True, "same"), (True, "spelling")]))


class TestKeyRoundTrip(unittest.TestCase):
    def check(self, m):
        bad = []
        for n in reachable_names():
            cls, want = expect_for(n, m)
            enc = encode_key(n, m)
            got = decode(enc)
            if got != want:
                bad.append((n, cls, enc, got, want))
            if cls == "dropped" or cls == "focus-off":
                if enc != b"":
                    bad.append((n, cls, enc, "should be empty", want))
        return bad

    def test_every_name_in_every_mode(self):
        total = 0
        mismatches = []
        for m in mode_matrix():
            mismatches += [(repr(m),) + b for b in self.check(m)]
            total += len(reachable_names())
        self.maxDiff = None
        self.assertEqual(mismatches[:10], [])
        self.assertGreater(total, 80000)

    def test_kitty_modes_read_back_every_real_key_as_itself(self):
        # the only departures in kitty mode are decoder-only spellings, the
        # unreadable application-mode arrows and non-keys
        m = Modes(kitty_flags=1, focus_events=True)
        changed = [(n, decode(encode_key(n, m)))
                   for n in reachable_names() if decode(encode_key(n, m)) != [n]]
        classes = collections.Counter(kitty_expect(n, m)[0] for n, _ in changed)
        self.assertEqual(set(classes), {"spelling", "dropped"})
        for n, got in changed:
            if kitty_expect(n, m)[0] == "spelling":
                self.assertEqual(len(got), 1)
                self.assertNotEqual(got[0], "UNKNOWN")

    def test_ctrl_h_i_j_m_are_distinct_keys_only_with_kitty(self):
        for n, legacy in (("CTRL_H", "BACKSPACE"), ("CTRL_I", "TAB"),
                          ("CTRL_J", "ENTER"), ("CTRL_M", "ENTER")):
            self.assertEqual(decode(encode_key(n, Modes())), [legacy])
            self.assertEqual(decode(encode_key(n, Modes(kitty_flags=1))), [n])

    def test_legacy_class_sizes(self):
        sizes = collections.Counter(legacy_expect(n, Modes(focus_events=True))[0]
                                    for n in reachable_names())
        self.assertGreater(sizes["same"], 800)       # 875 of 2200 on 3.12
        for cls in ("ctrl-alias", "no-modifier", "alt-control", "alt-case",
                    "alt-non-ascii", "dropped"):
            self.assertGreater(sizes[cls], 0, cls)

    def test_random_names_never_produce_unknown(self):
        """Whatever the encoder emits for an arbitrary name is nothing or a
        sequence the decoder reads as keys, not "UNKNOWN" (except the
        documented classes)."""
        rnd = random.Random(SEED)
        bases = (sorted(_NAV) + list(_C0KEYS)
                 + ["FOCUS_IN", "KP_5", "KP_ENTER", "KP_PLUS", "NOPE", "F13", ""])
        chars = [chr(c) for c in range(0x20, 0x7f)] + [
            "é", "É", "ß", "İ", "ǅ", "€",
            "\U0001f600", "", "\x00", "\x1b", "\x7f", "\r", "\t", "\x01",
            "\x1c", "\ud800"]
        bad = []
        n_checked = 0
        for _ in range(10000):
            parts = [p for p in ("CTRL_", "ALT_", "SHIFT_") if rnd.random() < 0.4]
            rnd.shuffle(parts)
            base = rnd.choice(bases) if rnd.random() < 0.5 else rnd.choice(chars)
            name = "".join(parts) + base
            m = Modes(kitty_flags=rnd.choice((0, 1, 8, 9)), decckm=rnd.random() < .5,
                      keypad=rnd.random() < .5, focus_events=rnd.random() < .5)
            enc = encode_key(name, m)
            self.assertIsInstance(enc, bytes)
            events = decode(enc)
            n_checked += 1
            if "UNKNOWN" in events:
                # ESC + UTF-8: legacy mode, or a code point CSI u cannot carry
                legacy_alt_utf8 = ("ALT_" in parts and len(base) == 1
                                   and ord(base) > (0xdfff if m.kitty_flags & 9 else 127))
                app_arrow = (not parts and base in _ARROWS and m.decckm)
                keypad = base.startswith("KP_") and m.keypad
                if not (legacy_alt_utf8 or app_arrow or keypad):
                    bad.append((name, m, enc, events))
        self.assertEqual(bad[:5], [])
        self.assertEqual(n_checked, 10000)


# ---------------------------------------------------------------------------
# Mouse
# ---------------------------------------------------------------------------

BUTTON_KINDS = ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_DRAG")
ALL_KINDS = BUTTON_KINDS + ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN", "MOUSE_MOVE")
REPORTED = {
    0: (),
    9: ("MOUSE_DOWN",),
    1000: ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"),
    1002: ("MOUSE_DOWN", "MOUSE_UP", "MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN",
           "MOUSE_DRAG"),
    1003: ALL_KINDS,
}


def random_mouse_event(rnd):
    kind = rnd.choice(ALL_KINDS)
    r = rnd.random()
    hi = 40 if r < 0.5 else 250 if r < 0.9 else 5000
    x, y = rnd.randrange(hi), rnd.randrange(hi)
    btn = rnd.randrange(3) if kind in BUTTON_KINDS else None
    return (kind, x, y, btn)


def read_byte_report(data):
    """Reader for ESC [ M cb cx cy (not in keyboard.py, which asks for 1006):
    ``(kind, x, y, btn)`` with ``btn`` None for a release (the report has no
    button)."""
    assert data[:3] == b"\x1b[M" and len(data) == 6, data
    cb, cx, cy = data[3] - 32, data[4] - 33, data[5] - 33
    if cb & 64:
        return ("MOUSE_WHEEL_DOWN" if cb & 1 else "MOUSE_WHEEL_UP", cx, cy, None)
    low = cb & 3
    if cb & 32:
        if low == 3:
            return ("MOUSE_MOVE", cx, cy, None)
        return ("MOUSE_DRAG", cx, cy, low)
    if low == 3:
        return ("MOUSE_UP", cx, cy, None)
    return ("MOUSE_DOWN", cx, cy, low)


class TestMouseFuzz(unittest.TestCase):
    def test_sgr_round_trip_10000_events(self):
        rnd = random.Random(SEED + 1)
        reported = skipped = mismatches = 0
        for _ in range(10000):
            e = random_mouse_event(rnd)
            mode = rnd.choice((0, 9, 1000, 1002, 1003))
            m = Modes(mouse_mode=mode, mouse_sgr=True)
            enc = encode_mouse(e, m)
            if e[0] in REPORTED[mode]:
                reported += 1
                if decode(enc) != [e]:
                    mismatches += 1
            else:
                skipped += 1
                if enc != b"":
                    mismatches += 1
        self.assertEqual(mismatches, 0)
        self.assertEqual(reported + skipped, 10000)
        self.assertGreater(reported, 3000)
        self.assertGreater(skipped, 1000)

    def test_byte_form_10000_events(self):
        """Not readable by keyboard.py; read by the table in this file. Class:
        a release carries no button; cells above 222 are dropped."""
        rnd = random.Random(SEED + 2)
        reported = dropped_far = mismatches = 0
        for _ in range(10000):
            e = random_mouse_event(rnd)
            mode = rnd.choice((9, 1000, 1002, 1003))
            enc = encode_mouse(e, Modes(mouse_mode=mode))
            if e[0] not in REPORTED[mode] or e[1] > 222 or e[2] > 222:
                if enc != b"":
                    mismatches += 1
                if e[0] in REPORTED[mode]:
                    dropped_far += 1
                continue
            reported += 1
            want = (e[0], e[1], e[2], None if e[0] == "MOUSE_UP" else e[3])
            if read_byte_report(enc) != want:
                mismatches += 1
        self.assertEqual(mismatches, 0)
        self.assertGreater(reported, 3000)
        self.assertGreater(dropped_far, 0)

    def test_every_cell_up_to_the_byte_limit(self):
        m = Modes(mouse_mode=1000)
        for v in range(0, 223):
            self.assertEqual(read_byte_report(encode_mouse(("MOUSE_DOWN", v, 222 - v, 1), m)),
                             ("MOUSE_DOWN", v, 222 - v, 1))
        self.assertEqual(encode_mouse(("MOUSE_DOWN", 223, 0, 0), m), b"")


# ---------------------------------------------------------------------------
# Paste and focus
# ---------------------------------------------------------------------------

END = "\x1b[201~"
PIECES = ["a", "b", "z", " ", "\n", "\r", "\r\n", "\t", "\x1b", "[", "2", "0",
          "1", "~", ";", "\x1b[201~", "\x1b[200~", "\x1b[2", "01~", "é",
          "€", "\U0001f600", "\x03", "\x7f", "rm -rf /", "\x9b", "�"]


def random_text(rnd):
    return "".join(rnd.choice(PIECES) for _ in range(rnd.randrange(0, 14)))


def expected_bracketed(text):
    t = text.replace("\r\n", "\r").replace("\n", "\r")
    while END in t:
        t = t.replace(END, "")
    return t


class TestPasteFuzz(unittest.TestCase):
    def test_10000_random_pastes(self):
        rnd = random.Random(SEED + 3)
        n_bracketed = n_plain = bad = 0
        for _ in range(10000):
            text = random_text(rnd)
            if rnd.random() < 0.5:
                n_bracketed += 1
                m = Modes(bracketed_paste=True)
                out = encode_paste(text, m)
                body = expected_bracketed(text)
                if not body:
                    ok = out == b""
                else:
                    events = decode(out)
                    want = body.replace("\r", "\n")
                    ok = (out.startswith(b"\x1b[200~")
                          and out.find(b"\x1b[201~") == len(out) - 6
                          and events == [("PASTE", want)]
                          and END not in want)
            else:
                n_plain += 1
                out = encode_paste(text, Modes())
                want = text.replace("\r\n", "\r").replace("\n", "\r").replace("\x1b", "")
                ok = (b"\x1b" not in out and out == want.encode("utf-8")
                      and all(isinstance(e, str) for e in decode(out)))
            if not ok:
                bad += 1
        self.assertEqual(bad, 0)
        self.assertEqual(n_bracketed + n_plain, 10000)
        self.assertGreater(n_bracketed, 4000)

    def test_paste_never_ends_the_bracket_early(self):
        rnd = random.Random(SEED + 4)
        m = Modes(bracketed_paste=True)
        for _ in range(3000):
            text = "".join(rnd.choice(["\x1b", "[", "2", "0", "1", "~", "x"])
                           for _ in range(rnd.randrange(1, 24)))
            out = encode_paste(text, m)
            if out:
                self.assertEqual(out.count(b"\x1b[201~"), 1, text)
                self.assertEqual(len(decode(out)), 1, text)

    def test_focus_both_ways(self):
        m = Modes(focus_events=True)
        for gained, name in ((True, "FOCUS_IN"), (False, "FOCUS_OUT")):
            self.assertEqual(decode(encode_focus(gained, m)), [name])
            self.assertEqual(encode_focus(gained, m), encode_key(name, m))


if __name__ == "__main__":
    unittest.main()
