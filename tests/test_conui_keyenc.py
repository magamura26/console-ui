"""
Tests for console_ui/keyenc.py, key encoding (conmux group U2.1): the table of
xterm ctlseqs "PC-Style Function Keys" in normal and application mode, the
kitty CSI u forms, the Modes object, names that cannot be encoded, and the
guarantee that keyenc imports nothing from the UI. Mouse, paste and focus are
in test_conui_keyenc_input.py, the round-trip fuzz in
test_conui_keyenc_fuzz.py.
"""
import os
import subprocess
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
from console_ui import keyenc  # noqa: E402
from console_ui.keyenc import Modes, encode_key  # noqa: E402

E = b"\x1b"


def decode(data):
    return keyboard.decode_bytes(bytearray(data), flush=True)


class TestModes(unittest.TestCase):
    def test_defaults_are_a_reset_terminal(self):
        m = Modes()
        self.assertEqual(m.as_dict(), {
            "decckm": False, "keypad": False, "bracketed_paste": False,
            "mouse_mode": 0, "mouse_sgr": False, "focus_events": False,
            "kitty_flags": 0})
        self.assertEqual(repr(m), "Modes()")

    def test_constructor_coerces_and_validates(self):
        m = Modes(decckm=1, mouse_mode=1003, kitty_flags=True)
        self.assertIs(m.decckm, True)
        self.assertEqual((m.mouse_mode, m.kitty_flags), (1003, 1))
        for bad in (1, 7, 1001, "1000", None):
            with self.assertRaises(ValueError):
                Modes(mouse_mode=bad)

    def test_equality_copy_reset_repr(self):
        a = Modes(decckm=True, mouse_mode=1002, mouse_sgr=True)
        b = a.copy()
        self.assertEqual(a, b)
        self.assertIsNot(a, b)
        b.mouse_sgr = False
        self.assertNotEqual(a, b)
        self.assertEqual(repr(a), "Modes(decckm=True, mouse_mode=1002, mouse_sgr=True)")
        a.reset()
        self.assertEqual(a, Modes())
        self.assertNotEqual(a, 5)
        with self.assertRaises(TypeError):
            hash(a)

    def test_fields_are_assignable_and_unknown_ones_are_not(self):
        m = Modes()
        m.kitty_flags = 9
        self.assertEqual(encode_key("a", m), b"\x1b[97u")
        with self.assertRaises(AttributeError):
            m.nonsense = 1

    def test_dict_none_and_foreign_objects_as_modes(self):
        self.assertEqual(encode_key("UP", None), E + b"[A")
        self.assertEqual(encode_key("UP", {}), E + b"[A")
        self.assertEqual(encode_key("UP", {"decckm": True}), E + b"OA")
        foreign = types.SimpleNamespace(decckm=True, extra=1)
        self.assertEqual(encode_key("UP", foreign), E + b"OA")
        with self.assertRaises(TypeError):
            encode_key("UP", {"bogus": 1})


# (name, bytes) with Modes() (a freshly reset terminal)
NORMAL = [
    # cursor keys, normal mode: CSI A..D, CSI H, CSI F
    ("UP", E + b"[A"), ("DOWN", E + b"[B"), ("RIGHT", E + b"[C"),
    ("LEFT", E + b"[D"), ("HOME", E + b"[H"), ("END", E + b"[F"),
    # F1-F4 SS3 P..S, F5-F12 CSI n ~
    ("F1", E + b"OP"), ("F2", E + b"OQ"), ("F3", E + b"OR"), ("F4", E + b"OS"),
    ("F5", E + b"[15~"), ("F6", E + b"[17~"), ("F7", E + b"[18~"),
    ("F8", E + b"[19~"), ("F9", E + b"[20~"), ("F10", E + b"[21~"),
    ("F11", E + b"[23~"), ("F12", E + b"[24~"),
    ("INSERT", E + b"[2~"), ("DELETE", E + b"[3~"),
    ("PGUP", E + b"[5~"), ("PGDN", E + b"[6~"),
    # modifier parameter: 1 + shift(1) + alt(2) + ctrl(4)
    ("SHIFT_UP", E + b"[1;2A"), ("ALT_UP", E + b"[1;3A"),
    ("ALT_SHIFT_UP", E + b"[1;4A"), ("CTRL_UP", E + b"[1;5A"),
    ("CTRL_SHIFT_UP", E + b"[1;6A"), ("CTRL_ALT_UP", E + b"[1;7A"),
    ("CTRL_ALT_SHIFT_UP", E + b"[1;8A"),
    ("CTRL_RIGHT", E + b"[1;5C"), ("CTRL_LEFT", E + b"[1;5D"),
    ("SHIFT_DOWN", E + b"[1;2B"), ("CTRL_HOME", E + b"[1;5H"),
    ("ALT_END", E + b"[1;3F"),
    ("SHIFT_F1", E + b"[1;2P"), ("CTRL_F2", E + b"[1;5Q"),
    ("ALT_F3", E + b"[1;3R"), ("CTRL_SHIFT_F4", E + b"[1;6S"),
    ("CTRL_F5", E + b"[15;5~"), ("SHIFT_F12", E + b"[24;2~"),
    ("ALT_F10", E + b"[21;3~"), ("CTRL_ALT_F6", E + b"[17;7~"),
    ("CTRL_DELETE", E + b"[3;5~"), ("SHIFT_INSERT", E + b"[2;2~"),
    ("ALT_PGUP", E + b"[5;3~"), ("CTRL_PGDN", E + b"[6;5~"),
    # Shift+Tab
    ("BACKTAB", E + b"[Z"), ("CTRL_BACKTAB", E + b"[1;6Z"),
    ("ALT_BACKTAB", E + b"[1;4Z"), ("CTRL_ALT_BACKTAB", E + b"[1;8Z"),
    # C0
    ("ENTER", b"\r"), ("TAB", b"\t"), ("BACKSPACE", b"\x7f"),
    ("ESCAPE", b"\x1b"),
    ("CTRL_A", b"\x01"), ("CTRL_B", b"\x02"), ("CTRL_C", b"\x03"),
    ("CTRL_Z", b"\x1a"), ("CTRL_[", b"\x1b"), ("CTRL_\\", b"\x1c"),
    ("CTRL_]", b"\x1d"), ("CTRL_^", b"\x1e"), ("CTRL__", b"\x1f"),
    ("CTRL_ ", b"\x00"), ("CTRL_@", b"\x00"), ("CTRL_?", b"\x7f"),
    ("CTRL_H", b"\x08"), ("CTRL_I", b"\t"), ("CTRL_J", b"\n"),
    ("CTRL_M", b"\r"), ("CTRL_a", b"\x01"),
    ("CTRL_BACKSPACE", b"\x08"),
    # Alt = ESC prefix
    ("ALT_x", E + b"x"), ("ALT_X", E + b"X"), ("ALT_1", E + b"1"),
    ("ALT_ ", E + b" "), ("ALT_ENTER", E + b"\r"), ("ALT_TAB", E + b"\t"),
    ("ALT_BACKSPACE", E + b"\x7f"), ("ALT_ESCAPE", E + b"\x1b"),
    ("CTRL_ALT_A", E + b"\x01"), ("ALT_CTRL_A", E + b"\x01"),
    ("ALT_\x01", E + b"\x01"),
    # text
    ("a", b"a"), ("A", b"A"), (" ", b" "), ("~", b"~"), ("\x00", b"\x00"),
    ("\x1c", b"\x1c"), ("\x1f", b"\x1f"),
    ("é", b"\xc3\xa9"), ("€", b"\xe2\x82\xac"),
    ("\U0001f600", b"\xf0\x9f\x98\x80"),
    ("SHIFT_a", b"A"),
    # no legacy encoding for these modifiers: the key without them
    ("SHIFT_ENTER", b"\r"), ("CTRL_ENTER", b"\r"), ("CTRL_TAB", b"\t"),
    ("SHIFT_BACKSPACE", b"\x7f"), ("SHIFT_ESCAPE", b"\x1b"),
    ("CTRL_ESCAPE", b"\x1b"),
]

# Application cursor keys (DECCKM): SS3 instead of CSI when unmodified.
APP_CURSOR = [
    ("UP", E + b"OA"), ("DOWN", E + b"OB"), ("RIGHT", E + b"OC"),
    ("LEFT", E + b"OD"), ("HOME", E + b"OH"), ("END", E + b"OF"),
    # unchanged by DECCKM
    ("F1", E + b"OP"), ("F5", E + b"[15~"), ("DELETE", E + b"[3~"),
    ("BACKTAB", E + b"[Z"),
    # modified keys stay CSI 1 ; m X
    ("CTRL_UP", E + b"[1;5A"), ("SHIFT_HOME", E + b"[1;2H"),
    ("ALT_LEFT", E + b"[1;3D"), ("CTRL_END", E + b"[1;5F"),
]

# kitty keyboard protocol, flag 1 (disambiguate escape codes)
KITTY_1 = [
    ("ESCAPE", E + b"[27u"), ("SHIFT_ESCAPE", E + b"[27;2u"),
    ("ENTER", b"\r"), ("TAB", b"\t"), ("BACKSPACE", b"\x7f"),
    ("SHIFT_ENTER", E + b"[13;2u"), ("CTRL_ENTER", E + b"[13;5u"),
    ("ALT_ENTER", E + b"[13;3u"), ("CTRL_TAB", E + b"[9;5u"),
    ("ALT_TAB", E + b"[9;3u"), ("CTRL_BACKSPACE", E + b"[127;5u"),
    ("ALT_BACKSPACE", E + b"[127;3u"), ("ALT_ESCAPE", E + b"[27;3u"),
    ("BACKTAB", E + b"[Z"),
    ("CTRL_A", E + b"[97;5u"), ("CTRL_C", E + b"[99;5u"),
    ("CTRL_H", E + b"[104;5u"), ("CTRL_I", E + b"[105;5u"),
    ("CTRL_M", E + b"[109;5u"), ("CTRL_ ", E + b"[32;5u"),
    ("CTRL_1", E + b"[49;5u"), ("CTRL_\\", E + b"[92;5u"),
    ("ALT_x", E + b"[120;3u"), ("ALT_X", E + b"[120;4u"),
    ("ALT_;", E + b"[59;3u"), ("ALT_é", E + b"[233;3u"),
    ("CTRL_ALT_A", E + b"[97;7u"), ("CTRL_ALT_;", E + b"[59;7u"),
    # text stays text
    ("a", b"a"), ("A", b"A"), ("é", b"\xc3\xa9"),
    ("\U0001f600", b"\xf0\x9f\x98\x80"),
    # cursor / function / edit keys are unchanged
    ("UP", E + b"[A"), ("CTRL_UP", E + b"[1;5A"), ("F1", E + b"OP"),
    ("CTRL_F5", E + b"[15;5~"), ("DELETE", E + b"[3~"),
    # a pane that is asked for ESC [ code u cannot be fed raw control bytes
    # for Alt+C0 keys: they are the key they stand for
    ("ALT_\r", E + b"[13;3u"), ("ALT_\x01", E + b"[97;7u"),
]

# kitty flag 8 (report all keys as escape codes)
KITTY_8 = [
    ("a", E + b"[97u"), ("A", E + b"[97;2u"), (" ", E + b"[32u"),
    ("!", E + b"[33u"), ("é", E + b"[233u"), ("É", E + b"[233;2u"),
    ("ENTER", E + b"[13u"), ("TAB", E + b"[9u"), ("BACKSPACE", E + b"[127u"),
    ("ESCAPE", E + b"[27u"), ("CTRL_A", E + b"[97;5u"),
    ("UP", E + b"[A"), ("F1", E + b"OP"), ("BACKTAB", E + b"[Z"),
    # a code point the decoder cannot read as CSI u stays text
    ("\U0001f600", b"\xf0\x9f\x98\x80"),
    # control-byte names are the byte
    ("\x00", b"\x00"), ("\x1c", b"\x1c"),
]


class TestTables(unittest.TestCase):
    def check(self, table, modes):
        bad = [(k, keyenc.encode_key(k, modes), want)
               for k, want in table if encode_key(k, modes) != want]
        self.assertEqual(bad, [])

    def test_normal_mode(self):
        self.check(NORMAL, Modes())

    def test_application_cursor_keys(self):
        self.check(APP_CURSOR, Modes(decckm=True))

    def test_kitty_disambiguate(self):
        self.check(KITTY_1, Modes(kitty_flags=1))

    def test_kitty_flags_that_change_nothing_here(self):
        # 2 report event types, 4 alternate keys, 16 associated text: presses
        # only, so the legacy encodings stand (no disambiguate, no flag 8)
        for flags in (2, 4, 16, 2 | 4 | 16):
            self.check(NORMAL, Modes(kitty_flags=flags))

    def test_kitty_flags_around_flag_1_keep_the_csi_u_forms(self):
        for flags in (1 | 2, 1 | 4, 1 | 16, 1 | 2 | 4 | 16):
            self.check(KITTY_1, Modes(kitty_flags=flags))

    def test_kitty_all_keys_as_escape_codes(self):
        for flags in (8, 9, 8 | 2 | 4 | 16 | 1):
            self.check(KITTY_8, Modes(kitty_flags=flags))

    def test_kitty_and_decckm_together(self):
        m = Modes(kitty_flags=1, decckm=True)
        self.assertEqual(encode_key("UP", m), E + b"OA")
        self.assertEqual(encode_key("CTRL_UP", m), E + b"[1;5A")
        self.assertEqual(encode_key("CTRL_A", m), E + b"[97;5u")

    def test_every_function_key_and_modifier_prefix_order(self):
        for n in range(1, 13):
            for pre, mod in (("", None), ("SHIFT_", 2), ("ALT_", 3), ("CTRL_", 5),
                             ("CTRL_SHIFT_", 6), ("CTRL_ALT_", 7),
                             ("CTRL_ALT_SHIFT_", 8), ("ALT_SHIFT_", 4)):
                b = encode_key("%sF%d" % (pre, n))
                if mod is None:
                    self.assertTrue(b.startswith(E + (b"O" if n < 5 else b"[")), n)
                else:
                    self.assertIn(b";%d" % mod, b)
                self.assertEqual(decode(b), ["%sF%d" % (pre, n)])

    def test_prefixes_are_accepted_in_any_order(self):
        self.assertEqual(encode_key("SHIFT_CTRL_UP"), encode_key("CTRL_SHIFT_UP"))
        self.assertEqual(encode_key("ALT_CTRL_RIGHT"), E + b"[1;7C")
        self.assertEqual(encode_key("SHIFT_TAB"), E + b"[Z")

    def test_a_prefix_cannot_repeat(self):
        for n in ("CTRL_CTRL_A", "ALT_ALT_x", "CTRL_ALT_ALT_UP"):
            self.assertEqual(encode_key(n), b"")

    def test_upper_case_letter_is_shift_plus_letter_under_alt(self):
        self.assertEqual(encode_key("ALT_A", Modes(kitty_flags=1)), E + b"[97;4u")
        self.assertEqual(encode_key("ALT_a", Modes(kitty_flags=1)), E + b"[97;3u")
        # Ctrl: the spelling's case is not Shift
        self.assertEqual(encode_key("CTRL_A", Modes(kitty_flags=1)), E + b"[97;5u")
        self.assertEqual(encode_key("CTRL_SHIFT_A", Modes(kitty_flags=1)),
                         E + b"[97;6u")

    def test_text_that_is_not_a_cased_letter(self):
        # a char with no one-character upper/lower: no Shift is invented
        m = Modes(kitty_flags=1)
        self.assertEqual(encode_key("ALT_ß", m), E + b"[223;3u")
        self.assertEqual(decode(encode_key("ALT_ß", m)), ["ALT_ß"])
        # title-case digraph: the decoder reads it back as the lower-case form
        self.assertEqual(decode(encode_key("ALT_ǅ", m)), ["ALT_ǆ"])


class TestKeypad(unittest.TestCase):
    def test_application_keypad(self):
        m = Modes(keypad=True)
        want = {"KP_0": b"p", "KP_1": b"q", "KP_5": b"u", "KP_9": b"y",
                "KP_ENTER": b"M", "KP_PLUS": b"k", "KP_MINUS": b"m",
                "KP_MULTIPLY": b"j", "KP_DIVIDE": b"o", "KP_DECIMAL": b"n",
                "KP_EQUAL": b"X", "KP_SEPARATOR": b"l"}
        for name, final in want.items():
            self.assertEqual(encode_key(name, m), E + b"O" + final, name)

    def test_normal_keypad_is_the_character(self):
        want = {"KP_0": b"0", "KP_7": b"7", "KP_ENTER": b"\r", "KP_PLUS": b"+",
                "KP_MINUS": b"-", "KP_MULTIPLY": b"*", "KP_DIVIDE": b"/",
                "KP_DECIMAL": b".", "KP_EQUAL": b"=", "KP_SEPARATOR": b","}
        for name, b in want.items():
            self.assertEqual(encode_key(name, Modes()), b, name)

    def test_modified_keypad_keys_are_their_character_with_the_modifier(self):
        m = Modes(keypad=True)
        self.assertEqual(encode_key("ALT_KP_5", m), E + b"5")
        self.assertEqual(encode_key("CTRL_KP_ENTER", m), b"\r")
        self.assertEqual(encode_key("ALT_KP_ENTER", Modes(kitty_flags=1)),
                         E + b"[13;3u")

    def test_keypad_mode_does_not_touch_other_keys(self):
        m = Modes(keypad=True)
        for name, b in NORMAL:
            self.assertEqual(encode_key(name, m), b, name)

    def test_main_keyboard_digits_are_not_keypad_keys(self):
        self.assertEqual(encode_key("5", Modes(keypad=True)), b"5")


class TestUnencodable(unittest.TestCase):
    def test_names_that_are_not_keys(self):
        for n in ("UNKNOWN", "EOF", "PASTE", "RESIZE", "", "CTRL_", "ALT_",
                  "F0", "F13", "CTRL_F13", "HYPER_a", "ctrl_a", "UPP", "KP_X",
                  "CTRL_FOCUS_IN", "ALT_FOCUS_OUT", "SHIFT_UNKNOWN", "ESC"):
            self.assertEqual(encode_key(n), b"", n)
            self.assertEqual(encode_key(n, Modes(kitty_flags=9)), b"", n)

    def test_values_that_are_not_names(self):
        for v in (None, 5, 1.5, b"a", ("MOUSE_DOWN", 1, 2, 0), ["UP"], True):
            self.assertEqual(encode_key(v), b"")

    def test_lone_surrogates(self):
        self.assertEqual(encode_key("\ud800"), b"")
        self.assertEqual(encode_key("ALT_\udc00"), b"")
        self.assertEqual(encode_key("ALT_\ud800", Modes(kitty_flags=1)), b"")

    def test_legacy_drops_what_it_cannot_say(self):
        for n in ("CTRL_1", "CTRL_;", "CTRL_é", "CTRL_ALT_1", "CTRL_.",
                  "ALT_[", "ALT_]", "ALT_^", "ALT__", "ALT_O", "ALT_P",
                  "CTRL_ALT_é"):
            self.assertEqual(encode_key(n), b"", n)

    def test_alt_with_a_pane_introducer_is_dropped_but_not_its_lower_case(self):
        for c in "op":
            self.assertEqual(encode_key("ALT_" + c), E + c.encode(), c)
        for c in "OP[]^_":
            self.assertEqual(encode_key("ALT_" + c), b"", c)

    def test_kitty_can_say_them(self):
        m = Modes(kitty_flags=1)
        self.assertEqual(encode_key("ALT_[", m), E + b"[91;3u")
        self.assertEqual(encode_key("ALT_O", m), E + b"[111;4u")
        self.assertEqual(decode(encode_key("ALT_[", m)), ["ALT_["])
        self.assertEqual(decode(encode_key("CTRL_1", m)), ["CTRL_1"])

    def test_code_points_csi_u_cannot_carry_fall_back_to_legacy(self):
        m = Modes(kitty_flags=1)
        self.assertEqual(encode_key("ALT_\U0001f600", m),
                         E + "\U0001f600".encode("utf-8"))
        self.assertEqual(encode_key("CTRL_\U0001f600", m), b"")
        self.assertEqual(encode_key("ALT_", m), E + "".encode("utf-8"))


class TestReadBack(unittest.TestCase):
    """The decoder reads the encodings back (the exhaustive version, with the
    exact equivalence classes, is test_conui_keyenc_fuzz.py)."""

    def test_table_entries_the_decoder_can_read(self):
        lossy = {"CTRL_H", "CTRL_I", "CTRL_J", "CTRL_M", "CTRL_a", "SHIFT_a",
                 "SHIFT_ENTER", "CTRL_ENTER", "CTRL_TAB", "SHIFT_BACKSPACE",
                 "SHIFT_ESCAPE", "CTRL_ESCAPE", "CTRL_BACKSPACE", "ALT_X",
                 "ALT_ENTER", "ALT_TAB", "ALT_BACKSPACE", "ALT_ESCAPE",
                 "CTRL_ALT_A", "ALT_CTRL_A", "CTRL_[", "CTRL_@", "CTRL_ ",
                 "CTRL_?", "CTRL_\\", "CTRL_]", "CTRL_^",
                 "CTRL__"}
        for name, b in NORMAL:
            if name in lossy:
                continue
            self.assertEqual(decode(b), [name], name)

    def test_kitty_table_entries_read_back(self):
        for name, b in KITTY_1:
            if name in ("ALT_\r", "ALT_\x01", "ALT_X"):
                continue                    # aliases, see the fuzz test
            self.assertEqual(decode(b), [name], name)

    def test_application_cursor_keys_that_the_decoder_cannot_read(self):
        m = Modes(decckm=True)
        for n in ("UP", "DOWN", "LEFT", "RIGHT"):
            self.assertEqual(decode(encode_key(n, m)), ["UNKNOWN"], n)
        for n in ("HOME", "END", "CTRL_UP", "SHIFT_HOME"):
            self.assertEqual(decode(encode_key(n, m)), [n], n)


class TestSelfContained(unittest.TestCase):
    def test_imports_nothing_from_the_ui_or_the_package(self):
        import ast
        path = os.path.join(REPO, "console_ui", "keyenc.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        mods = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative import")
                mods.append(node.module)
        self.assertEqual([m for m in mods if m.split(".")[0] in
                          ("console_ui", "keyboard", "keynames")], [])
        stdlib = getattr(sys, "stdlib_module_names", None)
        for m in mods:
            if stdlib is not None:
                self.assertIn(m.split(".")[0], stdlib)

    def test_loading_it_alone_loads_no_console_ui(self):
        code = (
            "import sys, importlib.util\n"
            "spec = importlib.util.spec_from_file_location('keyenc_alone', %r)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "print(sorted(m for m in sys.modules if m.startswith('console_ui')))\n"
            "print(mod.encode_key('UP'))\n"
            % os.path.join(REPO, "console_ui", "keyenc.py"))
        out = subprocess.check_output([sys.executable, "-c", code], cwd=REPO)
        self.assertEqual(out.decode().splitlines()[0], "[]")

    def test_spelling_copy_matches_keynames(self):
        names = ["UP", "TAB", "BACKTAB", "ENTER", "F5", "A", "_"]
        for n in names:
            for c in (False, True):
                for a in (False, True):
                    for s in (False, True):
                        self.assertEqual(keyenc._spell(n, c, a, s),
                                         keynames.modified(n, c, a, s))
        self.assertEqual(keyenc.MOUSE_MODES, (0, 9, 1000, 1002, 1003))


if __name__ == "__main__":
    unittest.main()
