"""
Text widgets after the 2026-10 review: display-column geometry for wide and
combining glyphs, paste, undo/redo, selection, word navigation, the hardware
cursor hook, the shared field chrome and the extended on_click signature.

Headless: draw / on_key / on_click / on_drag / on_paste against a FakeApp.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui import widgets_data as WD  # noqa: E402
from console_ui import widgets_ext as WE  # noqa: E402
from console_ui import widgets_input as WI  # noqa: E402
from console_ui import widgets_layout as WL  # noqa: E402
from console_ui.widgets import (  # noqa: E402
    clean_paste, col_of, index_at_col, slice_cols, split_shift, word_left,
    word_right,
)

CJK = "日本語abc"          # 3 wide + 3 narrow = 9 columns, 6 code points
COMB = "éx"         # e + combining acute + x: 2 columns, 3 code points


class FakeApp:
    def focused(self):
        return None


def row(scr, x, y, w):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(w))


def caret_x(scr, y, x0, w):
    """Column of the accent-background caret cell on row ``y``, or None."""
    for k in range(w):
        if scr.bg[scr._i(x0 + k, y)] == "accent":
            return x0 + k
    return None


class TestColumnHelpers(unittest.TestCase):
    def test_col_of_and_index_at_col(self):
        self.assertEqual([col_of(CJK, i) for i in range(7)], [0, 2, 4, 6, 7, 8, 9])
        self.assertEqual(index_at_col(CJK, 0), 0)
        self.assertEqual(index_at_col(CJK, 1), 0)      # second cell of 日
        self.assertEqual(index_at_col(CJK, 2), 1)
        self.assertEqual(index_at_col(CJK, 6), 3)
        self.assertEqual(index_at_col(CJK, 99), 6)
        self.assertEqual(col_of(COMB, 2), 1)           # the mark costs nothing
        self.assertEqual(index_at_col(COMB, 1), 2)     # lands after the mark

    def test_slice_cols(self):
        self.assertEqual(slice_cols(CJK, 2, 4), "本語")
        self.assertEqual(slice_cols(CJK, 1, 3), " 本")   # cut 日 → one blank
        self.assertEqual(slice_cols("abcdef", 2, 3), "cde")
        self.assertEqual(slice_cols("abcdef", 2), "cdef")

    def test_words_and_shift(self):
        s = "foo  bar baz"
        self.assertEqual(word_right(s, 0), 5)
        self.assertEqual(word_right(s, 5), 9)
        self.assertEqual(word_right(s, 9), 12)
        self.assertEqual(word_left(s, 12), 9)
        self.assertEqual(word_left(s, 9), 5)
        self.assertEqual(word_left(s, 4), 0)
        self.assertEqual(split_shift("SHIFT_LEFT"), ("LEFT", True))
        self.assertEqual(split_shift("CTRL_SHIFT_RIGHT"), ("CTRL_RIGHT", True))
        self.assertEqual(split_shift("CTRL_LEFT"), ("CTRL_LEFT", False))

    def test_clean_paste(self):
        self.assertEqual(clean_paste("a\r\nb\rc\td\x07e"), "a b c de")
        self.assertEqual(clean_paste("a\nb", newline="\n"), "a\nb")


class TestTextInputWide(unittest.TestCase):
    def test_caret_in_columns_and_clipping(self):
        ti = W.TextInput(0, 0, 8, value=CJK)       # inner = 6 columns
        ti.caret = 3                                # after 語 → column 6
        scr = Screen(20, 1)
        ti.draw(scr, None, FakeApp(), True)
        # caret column 6 does not fit in 6 columns: the view scrolls by 1 and
        # the half-cut 日 becomes a blank; nothing passes the right edge.
        self.assertEqual(scr.ch[scr._i(7, 0)], "▕")
        self.assertEqual(caret_x(scr, 0, 1, 6), 6)
        # Screen stores a wide glyph in two cells (glyph + "" placeholder),
        # so six columns read as ' ', 本, '', 語, ''.
        self.assertEqual(row(scr, 1, 0, 5), " 本語")
        self.assertEqual(scr.ch[scr._i(6, 0)], "a")   # the char under the caret
        ti.caret = 0
        ti.draw(scr, None, FakeApp(), True)
        self.assertEqual(row(scr, 1, 0, 6), "日本語")
        self.assertEqual(caret_x(scr, 0, 1, 6), 1)
        self.assertEqual(scr.ch[scr._i(7, 0)], "▕")

    def test_click_maps_columns_to_code_points(self):
        ti = W.TextInput(0, 0, 14, value=CJK)
        ti.caret = 0
        ti.on_click(FakeApp(), 1 + 4, 0)           # column 4 → index 2 (語)
        self.assertEqual(ti.caret, 2)
        ti.on_click(FakeApp(), 1 + 1, 0)           # second cell of 日 → 0
        self.assertEqual(ti.caret, 0)
        ti.on_click(FakeApp(), 1 + 7, 0)           # 'b'
        self.assertEqual(ti.caret, 4)
        ti.on_click(FakeApp(), 12, 0)              # past the end
        self.assertEqual(ti.caret, 6)

    def test_combining_mark_travels_with_its_base(self):
        ti = W.TextInput(0, 0, 10, value=COMB)
        ti.caret = 0
        ti.on_key("RIGHT", FakeApp())
        self.assertEqual(ti.caret, 2)              # skips the mark
        ti.on_key("LEFT", FakeApp())
        self.assertEqual(ti.caret, 0)
        ti.caret = 3
        ti.on_key("BACKSPACE", FakeApp())
        self.assertEqual(ti.value, "é")
        ti.on_key("BACKSPACE", FakeApp())
        self.assertEqual(ti.value, "")             # base and mark go together
        scr = Screen(20, 1)
        ti.value, ti.caret = COMB, 3
        ti.draw(scr, None, FakeApp(), True)
        self.assertEqual(caret_x(scr, 0, 1, 8), 3)  # 2 columns of text, then caret

    def test_labelled_field_click(self):
        ti = W.TextInput(0, 0, 20, value="abc", label="Host")
        ti.on_click(FakeApp(), ti._label_w() + 1 + 2, 0)
        self.assertEqual(ti.caret, 2)


class TestTextInputEditing(unittest.TestCase):
    def test_paste_single_line(self):
        changes = []
        si = WE.SearchInput(0, 0, 20, value="ab",
                            on_change=lambda v, a: changes.append(v))
        si.caret = 1
        self.assertTrue(si.on_paste("1\n2\r\n3", FakeApp()))
        self.assertEqual(si.value, "a1 2 3b")
        self.assertEqual(si.caret, 6)
        self.assertEqual(changes, ["a1 2 3b"])
        si.on_key("CTRL_Z", FakeApp())
        self.assertEqual((si.value, si.caret), ("ab", 1))   # one undo step

    def test_a_selection_of_nothing_takes_no_letter(self):
        """Shift with a key that does not move the caret, or that brings it
        back to where the selection began."""
        app = FakeApp()
        for value, caret, keys in (("", 0, ["SHIFT_HOME"]), ("", 0, ["SHIFT_LEFT"]),
                                   ("", 0, ["SHIFT_END"]), ("ab", 2, ["SHIFT_RIGHT"]),
                                   ("ab", 0, ["CTRL_SHIFT_LEFT"]),
                                   ("ab", 1, ["SHIFT_LEFT", "SHIFT_RIGHT"])):
            with self.subTest(value=value, keys=keys):
                ti = W.TextInput(0, 0, 20, value=value)
                ti.caret = caret
                for key in keys + ["x", "y", "z"]:
                    ti.on_key(key, app)
                self.assertEqual(ti.value, value[:caret] + "xyz" + value[caret:])
                self.assertEqual(ti.caret, caret + 3)
        ti = W.TextInput(0, 0, 20, value="ab")
        for key in ("SHIFT_LEFT", "x"):
            ti.on_key(key, app)
        self.assertEqual(ti.value, "ax")

    def test_password_paste_and_copy(self):
        pw = WI.PasswordInput(0, 0, 20, value="")
        pw.on_paste("s3cret", FakeApp())
        self.assertEqual(pw.value, "s3cret")
        pw.on_key("SHIFT_HOME", FakeApp())
        self.assertEqual(pw.copy_text(), "")             # masked: nothing leaves
        pw.reveal(True)
        self.assertEqual(pw.copy_text(), "s3cret")

    def test_combobox_paste_fires_on_change(self):
        seen = []
        cb = WI.ComboBox(0, 0, 20, options=["x"], value="",
                         on_change=lambda v, a: seen.append(v))
        cb.on_paste("hel\nlo", FakeApp())
        self.assertEqual((cb.value, seen), ("hel lo", ["hel lo"]))

    def test_undo_coalesces_typing_and_redo(self):
        ti = W.TextInput(0, 0, 20, value="")
        app = FakeApp()
        for ch in "abc":
            ti.on_key(ch, app)
        ti.on_key("LEFT", app)                 # breaks the group
        ti.on_key("X", app)
        self.assertEqual(ti.value, "abXc")
        ti.on_key("CTRL_Z", app)
        self.assertEqual(ti.value, "abc")
        ti.on_key("CTRL_Z", app)
        self.assertEqual(ti.value, "")         # "abc" was one step
        ti.on_key("CTRL_Y", app)
        self.assertEqual(ti.value, "abc")
        ti.on_key("CTRL_Y", app)
        self.assertEqual((ti.value, ti.caret), ("abXc", 3))
        self.assertFalse(ti.redo())

    def test_selection_keys_and_replace(self):
        ti = W.TextInput(0, 0, 20, value="hello world")
        app = FakeApp()
        ti.on_key("HOME", app)
        ti.on_key("CTRL_RIGHT", app)
        self.assertEqual(ti.caret, 6)
        ti.on_key("CTRL_SHIFT_RIGHT", app)
        self.assertEqual((ti.selection(), ti.copy_text()), ((6, 11), "world"))
        ti.on_key("SHIFT_LEFT", app)
        self.assertEqual(ti.copy_text(), "worl")
        ti.on_key("W", app)                    # typing replaces the selection
        self.assertEqual(ti.value, "hello Wd")
        self.assertIsNone(ti.selection())
        ti.on_key("SHIFT_HOME", app)
        ti.on_key("BACKSPACE", app)
        self.assertEqual(ti.value, "d")
        ti.on_key("CTRL_Z", app)
        self.assertEqual(ti.value, "hello Wd")
        ti.on_key("END", app)
        ti.on_key("CTRL_LEFT", app)
        self.assertEqual(ti.caret, 6)
        ti.on_key("SHIFT_END", app)
        ti.on_key("DELETE", app)
        self.assertEqual(ti.value, "hello ")
        self.assertEqual(ti.copy_text(), "")

    def test_selection_is_drawn_and_mouse_drag_selects(self):
        ti = W.TextInput(0, 0, 12, value="abcdef")
        app = FakeApp()
        ti.on_click(app, 2, 0)                 # caret 1
        ti.on_drag(app, 5, 0)                  # caret 4, anchor 1
        self.assertEqual(ti.copy_text(), "bcd")
        scr = Screen(20, 1)
        ti.draw(scr, None, app, True)
        self.assertEqual([scr.bg[scr._i(x, 0)] for x in range(2, 5)], ["selBg"] * 3)
        self.assertEqual(caret_x(scr, 0, 1, 10), 5)

    def test_default_hooks_on_widget(self):
        w = W.Widget(0, 0)
        self.assertFalse(w.on_paste("x", FakeApp()))
        self.assertIsNone(w.context_menu(FakeApp(), 0, 0))
        self.assertEqual(w.copy_text(), "")
        W.Button(0, 0, "b").on_click(FakeApp(), 0, 0, 2)   # btn accepted


class TestMaskedInput(unittest.TestCase):
    def test_paste_goes_through_the_mask(self):
        seen = []
        mi = WI.MaskedInput(0, 0, mask="999.999", on_change=lambda v, a: seen.append(v))
        mi.on_paste("12.34x5", FakeApp())
        self.assertEqual(mi.value, "12_.345")
        self.assertEqual(seen, ["12_.345"])

    def test_click_and_caret_in_columns(self):
        mi = WI.MaskedInput(0, 0, w=12, mask="XX-99", value="日本")
        self.assertEqual(mi.value, "日本-__")
        mi.on_click(FakeApp(), 1 + 5, 0)       # column 5 = first digit slot
        self.assertEqual(mi.caret, 3)
        scr = Screen(20, 1)
        mi.draw(scr, None, FakeApp(), True)
        self.assertEqual(caret_x(scr, 0, 1, 10), 1 + 5)
        # the default width is the mask's: wide content is clipped, the
        # caret past the edge is simply not drawn
        narrow = WI.MaskedInput(0, 0, mask="XX-99", value="日本")
        narrow.caret = 3
        scr = Screen(20, 1)
        narrow.draw(scr, None, FakeApp(), True)
        self.assertIsNone(caret_x(scr, 0, 1, 5))
        self.assertEqual(scr.ch[scr._i(6, 0)], "▕")


class TestTextArea(unittest.TestCase):
    def test_wide_caret_and_click(self):
        ta = WI.TextArea(0, 0, 12, 4, text=CJK + "\nxy", wrap=False)
        app = FakeApp()
        ta.on_click(app, 1 + 4, 1)             # column 4 → 語
        self.assertEqual((ta.row, ta.col), (0, 2))
        scr = Screen(20, 4)
        ta.draw(scr, None, app, True)
        self.assertEqual(caret_x(scr, 1, 1, 10), 1 + 4)
        ta.on_key("END", app)
        ta.draw(scr, None, app, True)
        self.assertEqual(caret_x(scr, 1, 1, 10), 1 + 9)
        self.assertEqual(scr.ch[scr._i(0, 1)], "│")    # frame intact

    def test_nowrap_hscroll_is_in_columns(self):
        ta = WI.TextArea(0, 0, 6, 3, text=CJK, wrap=False)   # inner 4 columns
        ta.col = 6
        scr = Screen(10, 3)
        ta.draw(scr, None, FakeApp(), True)
        self.assertEqual(ta.hscroll, 6)
        self.assertEqual(row(scr, 1, 1, 4), "abc ")
        self.assertEqual(caret_x(scr, 1, 1, 4), 4)

    def test_paste_multi_line_one_undo_step(self):
        seen = []
        ta = WI.TextArea(0, 0, 20, 5, text="ab\ncd",
                         on_change=lambda t, a: seen.append(t))
        ta.row, ta.col = 0, 1
        self.assertTrue(ta.on_paste("1\n2\n3", FakeApp()))
        self.assertEqual(ta.lines, ["a1", "2", "3b", "cd"])
        self.assertEqual((ta.row, ta.col), (2, 1))
        self.assertEqual(seen, ["a1\n2\n3b\ncd"])
        ta.on_key("CTRL_Z", FakeApp())
        self.assertEqual(ta.lines, ["ab", "cd"])
        self.assertEqual((ta.row, ta.col), (0, 1))
        ta.on_key("CTRL_Y", FakeApp())
        self.assertEqual(ta.lines, ["a1", "2", "3b", "cd"])

    def test_read_only_refuses_paste_and_undo_keys(self):
        ta = WI.TextArea(0, 0, 20, 5, text="ab", read_only=True)
        self.assertFalse(ta.on_paste("x", FakeApp()))
        self.assertFalse(ta.on_key("CTRL_Z", FakeApp()))
        self.assertEqual(ta.text, "ab")

    def test_typing_coalesces_undo(self):
        ta = WI.TextArea(0, 0, 20, 5)
        app = FakeApp()
        for ch in "abc":
            ta.on_key(ch, app)
        ta.on_key("ENTER", app)
        ta.on_key("d", app)
        self.assertEqual(ta.lines, ["abc", "d"])
        ta.on_key("CTRL_Z", app)
        self.assertEqual(ta.lines, ["abc", ""])
        ta.on_key("CTRL_Z", app)
        self.assertEqual(ta.lines, ["abc"])
        ta.on_key("CTRL_Z", app)
        self.assertEqual(ta.lines, [""])

    def test_selection_across_lines(self):
        ta = WI.TextArea(0, 0, 20, 5, text="hello world\nsecond line")
        app = FakeApp()
        ta.on_key("CTRL_RIGHT", app)
        self.assertEqual(ta.col, 6)
        ta.on_key("SHIFT_DOWN", app)
        self.assertEqual(ta.copy_text(), "world\nsecond")
        ta.on_key("CTRL_SHIFT_RIGHT", app)
        self.assertEqual(ta.copy_text(), "world\nsecond ")
        ta.on_key("CTRL_SHIFT_RIGHT", app)
        self.assertEqual(ta.copy_text(), "world\nsecond line")
        ta.on_key("X", app)
        self.assertEqual(ta.lines, ["hello X"])
        ta.on_key("CTRL_Z", app)
        self.assertEqual(ta.lines, ["hello world", "second line"])
        # word navigation crosses line ends
        ta.row, ta.col = 0, 11
        ta.on_key("CTRL_RIGHT", app)
        self.assertEqual((ta.row, ta.col), (1, 0))
        ta.on_key("CTRL_LEFT", app)
        self.assertEqual((ta.row, ta.col), (0, 11))
        ta.on_key("CTRL_LEFT", app)
        self.assertEqual((ta.row, ta.col), (0, 6))

    def test_selection_drawn_and_drag(self):
        ta = WI.TextArea(0, 0, 20, 5, text="abcdef\nghij")
        app = FakeApp()
        ta.on_click(app, 2, 1)
        ta.on_drag(app, 3, 2)
        self.assertEqual(ta.copy_text(), "bcdef\ngh")
        scr = Screen(20, 5)
        ta.draw(scr, None, app, True)
        self.assertEqual(scr.bg[scr._i(2, 1)], "selBg")    # 'b'
        self.assertEqual(scr.bg[scr._i(7, 1)], "selBg")    # the newline cell
        self.assertEqual(scr.bg[scr._i(1, 2)], "selBg")    # 'g'
        self.assertEqual(scr.bg[scr._i(3, 2)], "accent")   # caret after 'h'
        self.assertNotEqual(scr.bg[scr._i(4, 2)], "selBg")

    def test_backspace_removes_selection(self):
        ta = WI.TextArea(0, 0, 20, 5, text="abc")
        app = FakeApp()
        ta.on_key("END", app)
        ta.on_key("SHIFT_LEFT", app)
        ta.on_key("SHIFT_LEFT", app)
        ta.on_key("BACKSPACE", app)
        self.assertEqual(ta.text, "a")


class TestHardwareCursor(unittest.TestCase):
    def _cursor(self, w, focused=True, rows=4):
        scr = Screen(30, rows)
        scr.cursor = None
        w.draw(scr, None, FakeApp(), focused)
        return scr.cursor

    def test_text_widgets_place_the_cursor_when_focused(self):
        ti = W.TextInput(2, 0, 10, value="ab")
        self.assertEqual(self._cursor(ti), (2 + 1 + 2, 0))
        self.assertIsNone(self._cursor(ti, focused=False))
        ta = WI.TextArea(0, 0, 10, 4, text="ab\nc")
        ta.row, ta.col = 1, 1
        self.assertEqual(self._cursor(ta), (2, 2))
        mi = WI.MaskedInput(0, 0, mask="99")
        self.assertEqual(self._cursor(mi), (1, 0))
        tp = WI.TimePicker(0, 0)
        tp.seg = 1
        self.assertEqual(self._cursor(tp), (4, 0))
        pg = WD.PropertyGrid(0, 0, 20, 3, [("k", "v", "text")])
        pg.activate(FakeApp())
        self.assertEqual(self._cursor(pg), (pg._key_w() + 1, 0))

    def test_focused_input_places_the_hardware_cursor(self):
        scr = Screen(20, 1)
        W.TextInput(0, 0, 10, value="ab").draw(scr, None, FakeApp(), True)
        self.assertIsNotNone(scr.cursor)
        scr2 = Screen(20, 1)
        W.TextInput(0, 0, 10, value="ab").draw(scr2, None, FakeApp(), False)
        self.assertIsNone(scr2.cursor)


class TestContainerForwarding(unittest.TestCase):
    def test_button_and_context_menu_reach_the_child(self):
        calls = []

        class Probe(W.Widget):
            def on_click(self, app, lx, ly, btn=0):
                calls.append(("click", lx, ly, btn))

            def context_menu(self, app, lx, ly):
                return [{"label": "at %d,%d" % (lx, ly)}]

        p = Probe(3, 1, 4, 1)
        c = WL.Collapsible(0, 0, 10, title="t", children=[p], open=True)
        app = FakeApp()
        c.on_click(app, 4, 1, 2)
        c.on_click(app, 5, 1)
        self.assertEqual(calls, [("click", 1, 0, 2), ("click", 2, 0, 0)])
        self.assertEqual(c.context_menu(app, 6, 1), [{"label": "at 3,0"}])
        self.assertIsNone(c.context_menu(app, 0, 1))


if __name__ == "__main__":
    unittest.main()
