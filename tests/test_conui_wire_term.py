"""
The wire features follow the terminal: ``screen.resolve_wire_features``
decides ``use_erase``, ``short_moves``, ``carry_sgr`` and ``sync_output``
from ``TERM`` in one place, and one variable per feature lets an operator
switch it without code.

ECH is VT220, CHA and VPA are later, the SGR codes that switch one
attribute off are not VT100: an old terminal type gets none of the
savings, which leaves the sequences of the 2.14 wire.
"""
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

from console_ui import screen as screen_mod  # noqa: E402
from console_ui.screen import (  # noqa: E402
    BOLD, UNDERLINE, WIRE_FEATURES, Screen, resolve_use_erase, resolve_wire_features,
    term_class,
)
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import Terminal, mismatches  # noqa: E402

PAL = THEMES["syard"]
ALL = {"use_erase": True, "short_moves": True, "carry_sgr": True, "sync_output": True}
NONE = dict.fromkeys(ALL, False)
NO_ERASE = dict(ALL, use_erase=False)

MINIMAL = ["vt100", "vt102", "vt52", "vt220", "vt100-w", "ansi", "ansi-m", "ansi.sys",
           "pcansi", "dumb", " dumb ", "DUMB", "cons25", "cons25r", "eterm", "eterm-color",
           "Eterm", "sun", "sun-color", "unknown"]
SCREEN = ["screen", "screen-256color", "screen.xterm-256color", "SCREEN.xterm"]
FULL = ["linux", "xterm", "xterm-256color", "xterm-kitty", "xterm-direct", "tmux",
        "tmux-256color", "rxvt", "rxvt-unicode-256color", "putty", "putty-256color",
        "alacritty", "kitty", "wezterm", "foot", "foot-extra", "konsole", "konsole-256color",
        "vte", "vte-256color", "st", "st-256color", "ms-terminal", "cygwin"]
#: Names that are not known here, or that only look like an old one.
UNKNOWN = ["", "ghostty", "contour", "dumber", "sunny", "answer", "vtx", "console"]


class TestTermTable(unittest.TestCase):
    def test_classes(self):
        for names, kind in ((MINIMAL, "minimal"), (SCREEN, "screen"), (FULL, "full"),
                            (UNKNOWN, "full")):
            for term in names:
                self.assertEqual(term_class(term), kind, term)
        self.assertEqual(term_class(None), "full")

    def test_features(self):
        for names, want in ((MINIMAL, NONE), (SCREEN, NO_ERASE), (FULL, ALL), (UNKNOWN, ALL)):
            for term in names:
                self.assertEqual(resolve_wire_features({"TERM": term}), want, term)
        self.assertEqual(resolve_wire_features({}), ALL)       # no TERM: Windows consoles

    def test_resolve_use_erase_is_the_same_decision(self):
        for term in MINIMAL + SCREEN + FULL + UNKNOWN:
            self.assertIs(resolve_use_erase({"TERM": term}),
                          resolve_wire_features({"TERM": term})["use_erase"], term)
        self.assertIs(resolve_use_erase({"TERM": "xterm", "CONUI_NO_ERASE": "1"}), False)

    def test_the_feature_names_are_screen_attributes(self):
        self.assertEqual([a for a, _v in WIRE_FEATURES],
                         ["use_erase", "short_moves", "carry_sgr", "sync_output"])
        for attr, var in WIRE_FEATURES:
            self.assertIsInstance(getattr(Screen, attr), bool)
            self.assertTrue(var.startswith("CONUI_NO_"), var)

    def test_class_defaults_follow_the_environment(self):
        for attr, on in resolve_wire_features().items():
            self.assertEqual(Screen.__dict__[attr], on, attr)


class TestEnvSwitches(unittest.TestCase):
    def test_each_variable_switches_its_feature_off(self):
        for attr, var in WIRE_FEATURES:
            for value in ("1", "true", "yes", "on", " On ", "TRUE"):
                got = resolve_wire_features({"TERM": "xterm-256color", var: value})
                self.assertEqual(got, dict(ALL, **{attr: False}), (var, value))

    def test_a_false_value_switches_it_on_whatever_term_says(self):
        for attr, var in WIRE_FEATURES:
            for value in ("0", "false", "no", "off", " OFF "):
                got = resolve_wire_features({"TERM": "vt100", var: value})
                self.assertEqual(got, dict(NONE, **{attr: True}), (var, value))
        self.assertEqual(resolve_wire_features({"TERM": "screen", "CONUI_NO_ERASE": "0"}), ALL)

    def test_any_other_value_leaves_it_to_term(self):
        for value in ("", " ", "maybe", "2"):
            for attr, var in WIRE_FEATURES:
                self.assertEqual(resolve_wire_features({"TERM": "xterm", var: value}), ALL)
                self.assertEqual(resolve_wire_features({"TERM": "dumb", var: value}), NONE)

    def test_all_four_together(self):
        env = {"TERM": "xterm", "CONUI_NO_ERASE": "1", "CONUI_NO_SHORT_MOVES": "1",
               "CONUI_NO_SYNC": "1", "CONUI_NO_CARRY": "1"}
        self.assertEqual(resolve_wire_features(env), NONE)

    def test_the_class_takes_them_at_import(self):
        code = ("from console_ui.screen import Screen;"
                "print(Screen.use_erase, Screen.short_moves, Screen.carry_sgr, "
                "Screen.sync_output)")
        for extra, want in (({"TERM": "vt100"}, "False False False False"),
                            ({"TERM": "screen-256color"}, "False True True True"),
                            ({"TERM": "xterm-256color"}, "True True True True"),
                            ({"TERM": "xterm-256color", "CONUI_NO_SYNC": "1"},
                             "True True True False"),
                            ({"TERM": "xterm-256color", "CONUI_NO_SHORT_MOVES": "yes",
                              "CONUI_NO_CARRY": "1"}, "True False False True")):
            env = {k: v for k, v in os.environ.items()
                   if k != "TERM" and not k.startswith("CONUI_")}
            env.update(extra)
            out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.stdout.strip(), want, (extra, out.stderr))


class TestMinimalStream(unittest.TestCase):
    """What a terminal of the "minimal" class is sent."""

    def frames(self, features):
        scr = Screen(60, 8)
        scr.color_mode = "16"
        scr.wire = None
        scr.lean = True
        scr.plain = False
        scr.use_rep = False
        scr.sync_min = 100
        for attr, on in features.items():
            setattr(scr, attr, on)
        term = Terminal(60, 8)
        out = []
        scr.fill(0, 0, 60, 8, " ", "text", "winBg")
        for y in range(8):
            scr.text(2, y, "row %d" % y, "text", "winBg", BOLD if y % 2 else 0)
        out.append(scr.render(PAL))
        scr.text(2, 1, "ab", "accent", "winBg", UNDERLINE)       # attributes change
        scr.text(10, 1, "cd", "text", "winBg")                   # same row, to the right
        scr.text(12, 2, "ef", "text", "winBg")                   # the row below
        scr.fill(20, 4, 30, 1, " ", "text", "winBg2")            # a stretch of blanks
        scr.cursor = (20, 2)
        out.append(scr.render(PAL))
        for s in out:
            term.feed(s)
        self.assertEqual(mismatches(term, scr, PAL), [])
        return "".join(out)

    def test_only_cup_and_full_sgr(self):
        s = self.frames(resolve_wire_features({"TERM": "vt100"}))
        finals = set(re.findall(r"\x1b\[[0-9;?]*([A-Za-z])", s))
        self.assertEqual(finals, {"H", "m", "h"})               # h: show the cursor
        self.assertNotIn("\x1b[?2026", s)
        for seq in re.findall(r"\x1b\[([0-9;]*)H", s):
            self.assertRegex(seq, r"^\d+;\d+$")                 # row and column, always
        # no SGR parameter that switches one attribute off
        for params in re.findall(r"\x1b\[([0-9;]*)m", s):
            self.assertFalse({"22", "23", "24", "25", "27", "29"} & set(params.split(";")),
                             params)

    def test_a_full_terminal_uses_the_savings(self):
        s = self.frames(resolve_wire_features({"TERM": "xterm-256color"}))
        finals = set(re.findall(r"\x1b\[[0-9;?]*([A-Za-z])", s))
        self.assertTrue({"C", "d", "X"} <= finals, finals)       # CUF, VPA, ECH
        self.assertIn("\x1b[?2026h", s)
        # the underline is switched off on its own
        self.assertTrue(any("24" in p.split(";")
                            for p in re.findall(r"\x1b\[([0-9;]*)m", s)))

    def test_screen_keeps_the_moves_and_writes_the_blanks(self):
        s = self.frames(resolve_wire_features({"TERM": "screen-256color"}))
        finals = set(re.findall(r"\x1b\[[0-9;?]*([A-Za-z])", s))
        self.assertTrue({"C", "d"} <= finals, finals)
        self.assertFalse({"X", "K"} & finals, finals)

    def test_the_minimal_stream_is_the_longer_one(self):
        # the same cells either way; the minimal stream is the longer one
        full = self.frames(resolve_wire_features({"TERM": "xterm"}))
        minimal = self.frames(resolve_wire_features({"TERM": "ansi"}))
        self.assertGreater(len(minimal), len(full))


class TestModuleNames(unittest.TestCase):
    def test_public_names(self):
        for name in ("resolve_wire_features", "term_class", "WIRE_FEATURES",
                     "resolve_use_erase"):
            self.assertTrue(hasattr(screen_mod, name), name)


if __name__ == "__main__":
    unittest.main()
