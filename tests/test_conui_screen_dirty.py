"""
Headless tests for Screen dirty tracking and the run-coalesced renderer (A2).

Same Windows strategy as the other TUI tests: stub termios/tty before any
console_ui import. Imports ONLY console_ui.screen (plus the package root for
the attribute re-exports).
"""
import os
import re
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import console_ui  # noqa: E402
from console_ui import screen as screen_mod  # noqa: E402
from console_ui.screen import (  # noqa: E402
    BLINK, BOLD, DIM, ITALIC, REVERSE, STRIKE, UNDERLINE, Screen, display_width,
)
sys.path.insert(0, os.path.join(REPO, "tests"))
from wire_interp import painted  # noqa: E402

# Literal hex works as a role because render() does palette.get(role, role).
PAL = {"text": "#c0c0c0", "bg": "#000000", "desktopBg": "#101010",
       "accent": "#ff8800", "winBg": "#202020", "shadow": "#080808"}
Screen.color_mode = "truecolor"   # pin: SGR byte assertions below are truecolor

_ESC = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_MOVE = re.compile(r"\x1b\[(\d*)(?:;(\d*))?([HCDGd])$")


def _plain(out):
    """Strip every escape sequence, leaving only the glyphs written. (Blank
    cells may be erased instead of written: ``painted`` counts cells.)"""
    return _ESC.sub("", out)


def _cups(out):
    """Every cell the stream moved the cursor to, 1-indexed (row, col):
    the absolute moves (CUP) and the short ones (CUF, CUB, CHA, VPA), whose
    target is counted from the last move and the glyphs written since. Two
    moves with nothing between them count as one. (For streams of narrow
    glyphs, which is what these tests write.)"""
    found = []
    row = col = None
    moved = False                   # the last thing seen was a move
    at = 0
    for m in _ESC.finditer(out):
        if m.start() > at:
            col += m.start() - at   # text: one column per glyph
            moved = False
        at = m.end()
        mv = _MOVE.match(m.group(0))
        if mv is None:
            if m.group(0)[-1] in "XK":      # an erase paints and stays
                moved = False
            continue
        a, b, kind = mv.groups()
        n = int(a) if a else 1
        if kind == "H":
            row, col = n, int(b) if b else 1
        elif kind == "C":
            col += n
        elif kind == "D":
            col -= n
        elif kind == "G":
            col = n
        else:
            row = n
        if moved:
            found[-1] = (row, col)
        else:
            found.append((row, col))
        moved = True
    return found


def _clean(cols=20, rows=6):
    """A Screen that has been rendered once, so nothing is dirty. On the
    full wire, whatever TERM and CONUI_NO_* say."""
    scr = Screen(cols, rows)
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    scr.render(PAL)
    return scr


class TestDirtyBits(unittest.TestCase):
    def test_fresh_screen_all_dirty(self):
        scr = Screen(10, 4)
        self.assertEqual(len(scr._dirty), 40)
        self.assertTrue(all(scr._dirty))

    def test_render_clears_dirty(self):
        scr = Screen(10, 4)
        scr.put(3, 2, "X", "accent", "winBg")
        scr.render(PAL)
        self.assertEqual(len(scr._dirty), 40)
        self.assertFalse(any(scr._dirty))

    def test_put_new_value_marks_only_that_cell(self):
        scr = _clean(10, 4)
        scr.put(3, 2, "X", "accent", "winBg")
        self.assertEqual(bytes(scr._dirty).count(1), 1)
        self.assertEqual(scr._dirty[scr._i(3, 2)], 1)

    def test_identical_put_leaves_dirty_untouched(self):
        scr = _clean(10, 4)
        scr.put(3, 2, "X", "accent", "winBg", BOLD)
        scr.render(PAL)
        scr.put(3, 2, "X", "accent", "winBg", BOLD)
        self.assertFalse(any(scr._dirty))
        # Defaults after resize are " " / "text" / "bg" / 0: re-putting them
        # with fg/bg omitted is also a no-op.
        scr.put(0, 0, " ")
        self.assertFalse(any(scr._dirty))

    def test_put_changing_only_attr_marks_dirty(self):
        scr = _clean(10, 4)
        scr.put(1, 1, " ", None, None, UNDERLINE)
        self.assertEqual(scr._dirty[scr._i(1, 1)], 1)

    def test_put_out_of_range_ignored(self):
        scr = _clean(10, 4)
        scr.put(10, 0, "X")
        scr.put(0, 4, "X")
        scr.put(-1, 0, "X")
        self.assertFalse(any(scr._dirty))

    def test_resize_marks_all_dirty_and_resets_prev(self):
        scr = _clean(10, 4)
        self.assertIsNotNone(scr._prev)
        scr.resize(8, 3)
        self.assertEqual(len(scr._dirty), 24)
        self.assertTrue(all(scr._dirty))
        self.assertIsNone(scr._prev)

    def test_clear_marks_changed_cells_only(self):
        scr = _clean(10, 4)
        scr.clear("text", "desktopBg")       # bg "bg" -> "desktopBg": all change
        self.assertTrue(all(scr._dirty))
        scr.render(PAL)
        scr.clear("text", "desktopBg")       # already clear: nothing changes
        self.assertFalse(any(scr._dirty))
        scr.put(2, 2, "X", "accent", "winBg")
        scr.render(PAL)
        scr.clear("text", "desktopBg")       # only the one cell differs
        self.assertEqual(bytes(scr._dirty).count(1), 1)
        self.assertEqual(scr._dirty[scr._i(2, 2)], 1)

    def test_shadow_cell_marks_only_on_change(self):
        scr = _clean(10, 4)
        scr._shadow_cell(4, 2)
        self.assertEqual(bytes(scr._dirty).count(1), 1)
        scr.render(PAL)
        scr._shadow_cell(4, 2)
        self.assertFalse(any(scr._dirty))
        scr._shadow_cell(10, 2)              # out of range: ignored
        self.assertFalse(any(scr._dirty))

    def test_mark_all_dirty(self):
        scr = _clean(10, 4)
        scr.mark_all_dirty()
        self.assertEqual(len(scr._dirty), 40)
        self.assertTrue(all(scr._dirty))
        out = scr.render(PAL)
        self.assertEqual(painted(out, 10, 4), 40)


class TestRenderRuns(unittest.TestCase):
    def test_first_render_paints_every_cell(self):
        scr = Screen(20, 6)
        out = scr.render(PAL)
        self.assertEqual(painted(out, 20, 6), 120)
        self.assertEqual(_cups(out), [(y + 1, 1) for y in range(6)])
        self.assertIs(scr._prev, True)

    def test_no_change_frame_is_tiny(self):
        scr = _clean(20, 6)
        out = scr.render(PAL)
        self.assertEqual(_plain(out), "")
        self.assertEqual(_cups(out), [])
        self.assertEqual(out, "")                # nothing changed: nothing sent

    def test_full_true_forces_every_cell(self):
        scr = _clean(20, 6)
        out = scr.render(PAL, full=True)
        self.assertEqual(painted(out, 20, 6), 120)
        self.assertEqual(len(_cups(out)), 6)

    def test_prev_none_forces_every_cell(self):
        scr = _clean(20, 6)
        scr._prev = None                     # what App.set_theme does
        out = scr.render(PAL)
        self.assertEqual(painted(out, 20, 6), 120)
        self.assertEqual(len(_cups(out)), 6)
        self.assertIs(scr._prev, True)

    def test_single_run_one_cursor_move(self):
        scr = _clean(20, 6)
        for x in range(5, 10):
            scr.put(x, 3, "X", "accent", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out.count("\x1b[4;6H"), 1)
        self.assertEqual(_cups(out), [(4, 6)])
        self.assertEqual(_plain(out), "XXXXX")
        self.assertTrue(out.endswith("\x1b[0m"))

    def test_gap_splits_runs(self):
        scr = _clean(20, 6)
        scr.put(2, 1, "A", "accent", "winBg")
        scr.put(3, 1, "B", "accent", "winBg")
        scr.put(9, 1, "C", "accent", "winBg")
        out = scr.render(PAL)
        self.assertEqual(_cups(out), [(2, 3), (2, 10)])
        self.assertEqual(_plain(out), "ABC")
        self.assertEqual(out.count("\x1b[0m"), 1)      # lean: one reset per frame

    def test_run_to_row_end(self):
        scr = _clean(8, 2)
        for x in range(5, 8):
            scr.put(x, 1, "Z", "accent", "winBg")
        out = scr.render(PAL)
        self.assertEqual(_cups(out), [(2, 6)])
        self.assertEqual(_plain(out), "ZZZ")

    def test_sgr_emitted_only_on_change_within_run(self):
        scr = _clean(20, 6)
        for x in range(0, 4):
            scr.put(x, 0, "a", "accent", "winBg")
        for x in range(4, 8):
            scr.put(x, 0, "b", "text", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out.count("\x1b[0;38;2;"), 1)  # run opens with a full SGR...
        self.assertEqual(out.count("\x1b[38;2;"), 1)    # ...then a fg-only delta
        self.assertEqual(_plain(out), "aaaabbbb")

    def test_sgr_state_is_carried_between_runs_of_a_frame(self):
        # Two runs with identical colors: the first opens with a full SGR
        # (the state a frame starts in is not known), the second with
        # nothing, because this frame set the state itself.
        scr = _clean(20, 6)
        scr.put(1, 0, "A", "accent", "winBg")
        scr.put(5, 0, "B", "accent", "winBg")
        out = scr.render(PAL)
        self.assertEqual(out.count("\x1b[0;38;2;"), 1)
        self.assertEqual(out.count("m"), 2)             # that SGR and the closing reset
        # ...but not into the next frame: "\x1b[0m" closed this one
        scr.put(9, 0, "C", "accent", "winBg")
        self.assertEqual(scr.render(PAL).count("\x1b[0;38;2;"), 1)

    def test_without_carry_every_run_opens_with_a_full_sgr(self):
        # carry_sgr = False (and the 2.14 wire): as before
        for switch in ({"carry_sgr": False}, {"wire": "2.14"}):
            scr = _clean(20, 6)
            for name, value in switch.items():
                setattr(scr, name, value)
            scr.put(1, 0, "A", "accent", "winBg")
            scr.put(5, 0, "B", "accent", "winBg")
            self.assertEqual(scr.render(PAL).count("\x1b[0;38;2;"), 2, switch)

    def test_truecolor_from_palette(self):
        scr = _clean(4, 1)
        scr.put(0, 0, "X", "accent", "winBg")
        out = scr.render(PAL)
        self.assertIn("\x1b[0;38;2;255;136;0;48;2;32;32;32m", out)

    def test_one_cell_change_is_small(self):
        scr = _clean(140, 70)
        scr.put(70, 35, "X", "accent", "winBg")
        out = scr.render(PAL)
        self.assertLess(len(out.encode("utf-8")), 60)


class TestAttributes(unittest.TestCase):
    def test_flag_values(self):
        self.assertEqual((BOLD, UNDERLINE), (1, 2))
        self.assertEqual((ITALIC, REVERSE, DIM, BLINK, STRIKE), (4, 8, 16, 32, 64))

    def test_package_exports(self):
        for name in ("BOLD", "UNDERLINE", "ITALIC", "REVERSE", "DIM", "BLINK", "STRIKE"):
            self.assertIn(name, console_ui.__all__)
            self.assertIs(getattr(console_ui, name), getattr(screen_mod, name))

    def _render_with(self, at):
        scr = _clean(4, 1)
        scr.put(0, 0, "A", "text", "bg", at)
        return scr.render(PAL)

    def test_each_attribute_emits_its_sgr(self):
        codes = {BOLD: 1, UNDERLINE: 4, ITALIC: 3, REVERSE: 7, DIM: 2, BLINK: 5, STRIKE: 9}
        for flag, code in codes.items():
            out = self._render_with(flag)
            self.assertIn("\x1b[%dm" % code, out, "flag %d" % flag)
            for other_flag, other_code in codes.items():
                if other_flag != flag:
                    self.assertNotIn("\x1b[%dm" % other_code, out,
                                     "flag %d leaked SGR %d" % (flag, other_code))

    def test_no_attribute_emits_no_extra_sgr(self):
        out = self._render_with(0)
        for code in (1, 2, 3, 4, 5, 7, 9):
            self.assertNotIn("\x1b[%dm" % code, out)

    def test_combined_attributes(self):
        out = self._render_with(BOLD | REVERSE | STRIKE)
        for code in (1, 7, 9):
            self.assertIn("\x1b[%dm" % code, out)
        for code in (2, 3, 4, 5):
            self.assertNotIn("\x1b[%dm" % code, out)


class TestDisplayWidth(unittest.TestCase):
    def test_wide(self):
        self.assertEqual(display_width("日本"), 4)
        self.assertEqual(Screen.display_width("日本"), 4)

    def test_ascii(self):
        self.assertEqual(display_width("abc"), 3)
        self.assertEqual(display_width(""), 0)

    def test_combining_is_zero(self):
        self.assertEqual(display_width("é"), 1)

    def test_mixed_and_non_str(self):
        self.assertEqual(display_width("a日b"), 4)
        self.assertEqual(display_width(123), 3)

    def test_fullwidth(self):
        self.assertEqual(display_width("Ａ"), 2)   # FULLWIDTH LATIN CAPITAL A



class TestUnknownRoleRenders(unittest.TestCase):
    def test_fresh_screen_renders_without_a_theme_role_for_bg(self):
        # resize() defaults bg to "bg", which no theme defines; render must
        # still produce a frame (black background) rather than raise.
        scr = Screen(4, 2)
        out = scr.render(PAL)
        self.assertIn("48;2;0;0;0m", out)
        self.assertEqual(out.count("\x1b[0m"), 1)

    def test_unknown_role_and_literal_hex(self):
        scr = Screen(3, 1)
        scr.put(0, 0, "a", "noSuchRole", "#102030")
        out = scr.render(PAL)
        self.assertIn("38;2;0;0;0;48;2;16;32;48m", out)

if __name__ == "__main__":
    unittest.main()
