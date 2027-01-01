"""
U10.2 / U10.3 (conmux plan): ``EditorView`` (``console_ui/widgets_edit.py``).

Checked through the widget's keys (and the harness where a loop is needed):
every editing command (typing, overwrite, Enter with auto-indent, Backspace
and Delete across CRLF pairs and multi-byte characters, smart unindent, Tab
with spaces or a tab, indenting and unindenting a selection), cursor moves
(characters, words, smart Home, End, lines with the goal column, pages, the
ends of the file), stream and column selection, the editor's clipboard and
OSC 52, search (text, regex, hex, next / previous), replace step by step
and replace-all (sliced, with progress and cancel, one undo group, editing
held while it runs), go to (line, line:column, percent, offset, counting a
large file in slices), save round trips for LF, CRLF and mixed line endings
in UTF-8 (with and without BOM), Latin-1 and CP1250, the modified flag,
read-only mode, the pending-read path over a fake remote source (blank rows
and "loading", keys held in order until the blocks arrive), undo grouping,
syntax colours drawn through theme roles, the mouse, and a 1 GiB source
that is opened and edited at its end without being read.
"""
import os
import random
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.bytesource import PENDING, BlockSource, ByteSource, BytesSource  # noqa: E402
from console_ui.editbuf import EditBuffer  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui import widgets_edit  # noqa: E402
from console_ui.widgets_edit import EditorView  # noqa: E402

COLS, ROWS = 64, 16
VX, VY, VW, VH = 2, 1, 58, 12
IW, VIS = VW - 2, VH - 3


class SynthSource(ByteSource):
    def __init__(self, size, pattern=b"0123456789abcdef" * 4 + b"\n"):
        self._size = size
        self.pat = pattern
        self.bytes_read = 0

    def read(self, off, n):
        end = min(off + n, self._size)
        if off < 0 or off >= end:
            return b""
        L = len(self.pat)
        k = off % L
        d = (self.pat * ((end - off + k) // L + 2))[k:k + end - off]
        self.bytes_read += len(d)
        return d


def _ed(data=b"", **kw):
    if isinstance(data, str):
        data = data.encode("utf-8")
    src = data if isinstance(data, ByteSource) else BytesSource(data)
    kw.setdefault("syntax", None)
    return EditorView(VX, VY, VW, VH, source=src, **kw)


def _app(view):
    app = App(cols=COLS, rows=ROWS)
    app.intro = None
    app.add(view)
    app._focus_widget(view)
    return app


def _draw(view, focused=True):
    scr = Screen(COLS, ROWS)
    view.draw(scr, 0, None, focused)
    return scr


def _row(scr, r):
    i = (VY + 1 + r) * scr.cols + VX + 1
    return "".join(scr.ch[i:i + IW])


def _cell(scr, r, col):
    i = (VY + 1 + r) * scr.cols + VX + 1 + col
    return scr.ch[i], scr.fg[i], scr.bg[i]


def _status(scr):
    i = (VY + 1 + VIS) * scr.cols + VX + 1
    return "".join(scr.ch[i:i + IW])


def _keys(view, *keys):
    for k in keys:
        view.on_key(k, None)


def _text(view):
    return view.buffer.read(0, view.buffer.size)


def setUpModule():
    i18n.set("en")


def tearDownModule():
    widgets_edit._CLIP.update(text=None, block=False)


# ---------------------------------------------------------------------------
# drawing and moving
# ---------------------------------------------------------------------------
class DrawTests(unittest.TestCase):
    def test_lines_status_and_caret(self):
        v = _ed(b"first line\nsecond\n\tthird\n")
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "first line")
        self.assertEqual(_row(scr, 2).rstrip(), "        third")
        st = _status(scr)
        self.assertIn("Ln 1, Col 1", st)
        self.assertIn("UTF-8", st)
        self.assertIn("LF", st)
        self.assertIn("INS", st)
        self.assertEqual(_cell(scr, 0, 0)[2], "accent")       # the caret
        _keys(v, "DOWN", "DOWN", "END")
        scr = _draw(v)
        self.assertIn("Ln 3, Col 14", _status(scr))
        v.overwrite = True
        self.assertIn("OVR", _status(_draw(v)))

    def test_line_endings_and_encoding_are_detected(self):
        self.assertEqual(_ed(b"a\r\nb\r\n").newline, "\r\n")
        self.assertIn("CRLF", _status(_draw(_ed(b"a\r\nb\r\n"))))
        m = _ed(b"a\r\nb\nc\r\n")
        self.assertTrue(m.mixed)
        self.assertIn("mixed", _status(_draw(m)))
        self.assertEqual(_ed("café x".encode("latin-1")).encoding, "latin-1")
        b = _ed(b"\xef\xbb\xbfhello\n")
        self.assertEqual((b.bom, b.cursor), (3, 3))
        self.assertEqual(_row(_draw(b), 0).rstrip(), "hello")
        _keys(b, "LEFT", "CTRL_HOME", "BACKSPACE")
        self.assertEqual(b.cursor, 3)
        self.assertEqual(_text(b), b"\xef\xbb\xbfhello\n")

    def test_scrolls_down_and_sideways_with_the_cursor(self):
        data = b"".join(b"line %02d %s\n" % (i, b"x" * (i * 3)) for i in range(40))
        v = _ed(data)
        for _ in range(20):
            v.on_key("DOWN", None)
        scr = _draw(v)
        self.assertTrue(_row(scr, VIS - 1).startswith("line 20"))
        _keys(v, "END")
        scr = _draw(v)
        self.assertGreater(v.hscroll, 0)
        self.assertNotIn("line 20", _row(scr, VIS - 1))
        _keys(v, "HOME")
        self.assertEqual(v.hscroll, 0)
        _keys(v, "CTRL_END")
        self.assertEqual(v.cursor, len(data))
        scr = _draw(v)
        self.assertEqual(_row(scr, VIS - 1).strip(), "")      # the empty last line
        _keys(v, "CTRL_HOME")
        self.assertEqual((v.cursor, v.top), (0, 0))

    def test_moves_never_stop_inside_a_character_or_a_crlf(self):
        data = "aé中\U0001F600\r\nb\tc\r\n".encode("utf-8")
        v = _ed(data)
        stops = [v.cursor]
        for _ in range(12):
            v.on_key("RIGHT", None)
            stops.append(v.cursor)
        want = [0, 1, 3, 6, 10, 12, 13, 14, 15, 17, 17, 17, 17]
        self.assertEqual(stops, want)
        back = []
        for _ in range(9):
            v.on_key("LEFT", None)
            back.append(v.cursor)
        self.assertEqual(back, [15, 14, 13, 12, 10, 6, 3, 1, 0])

    def test_up_down_keep_the_goal_column_across_wide_glyphs(self):
        data = "abcdefgh\nab\n中文字xy\nabcdefgh\n".encode("utf-8")
        v = _ed(data)
        _keys(v, "END", "LEFT", "LEFT")       # column 6
        _keys(v, "DOWN")
        self.assertEqual(v.cursor, data.index(b"ab\n") + 2)
        _keys(v, "DOWN")                      # column 6 of the wide line: x
        self.assertEqual(v.buffer.read(v.cursor, 1), b"x")
        _keys(v, "DOWN")
        self.assertEqual(v.cursor, data.rindex(b"abcdefgh") + 6)
        _keys(v, "UP", "UP", "UP")
        self.assertEqual(v.cursor, 6)

    def test_words_home_end_and_pages(self):
        data = b"    alpha beta  gamma\n" + b"".join(b"row %d\n" % i for i in range(60))
        v = _ed(data)
        _keys(v, "HOME")
        self.assertEqual(v.cursor, 4)          # smart home: first non-blank
        _keys(v, "HOME")
        self.assertEqual(v.cursor, 0)
        _keys(v, "HOME", "CTRL_RIGHT")
        self.assertEqual(v.cursor, 10)
        _keys(v, "CTRL_RIGHT", "CTRL_RIGHT")
        self.assertEqual(v.cursor, 21)
        _keys(v, "CTRL_RIGHT")
        self.assertEqual(v.cursor, 22)          # next line
        _keys(v, "CTRL_LEFT", "CTRL_LEFT")
        self.assertEqual(v.cursor, 16)
        _keys(v, "CTRL_HOME", "PGDN")
        self.assertEqual(v.buffer.line_of(v.cursor), VIS)
        self.assertGreater(v.top, 0)
        _keys(v, "PGUP")
        self.assertEqual(v.buffer.line_of(v.cursor), 1)


# ---------------------------------------------------------------------------
# editing
# ---------------------------------------------------------------------------
class EditTests(unittest.TestCase):
    def test_typing_enter_auto_indent_in_a_crlf_file(self):
        v = _ed(b"def f():\r\n    pass\r\n")
        _keys(v, "DOWN", "END", "ENTER", "x", "=", "1")
        self.assertEqual(_text(v), b"def f():\r\n    pass\r\n    x=1\r\n")
        _keys(v, "HOME", "HOME", "ENTER")
        self.assertEqual(_text(v), b"def f():\r\n    pass\r\n\r\n    x=1\r\n")

    def test_backspace_and_delete_join_crlf_lines_and_whole_characters(self):
        v = _ed("ab\r\n中c\r\n".encode("utf-8"))
        _keys(v, "DOWN", "BACKSPACE")
        self.assertEqual(_text(v), "ab中c\r\n".encode("utf-8"))
        _keys(v, "DELETE")
        self.assertEqual(_text(v), b"abc\r\n")
        _keys(v, "END", "DELETE")
        self.assertEqual(_text(v), b"abc")
        _keys(v, "DELETE")
        self.assertEqual(_text(v), b"abc")

    def test_tabs_or_spaces_and_smart_unindent(self):
        v = _ed(b"x\n", use_tabs=False, indent_size=4)
        _keys(v, "a", "TAB")
        self.assertEqual(_text(v), b"a   x\n")
        _keys(v, "HOME", "TAB", "TAB")
        self.assertEqual(_text(v), b"        a   x\n")
        _keys(v, "BACKSPACE")
        self.assertEqual(_text(v), b"    a   x\n")
        t = _ed(b"x\n", use_tabs=True)
        _keys(t, "TAB")
        self.assertEqual(_text(t), b"\tx\n")
        self.assertTrue(_ed(b"\tone\n\ttwo\n").use_tabs)

    def test_indent_and_unindent_a_selection(self):
        v = _ed(b"a\nb\n\nc\n", use_tabs=False, indent_size=2)
        _keys(v, "SHIFT_DOWN", "SHIFT_DOWN", "SHIFT_DOWN", "SHIFT_END", "TAB")
        self.assertEqual(_text(v), b"  a\n  b\n\n  c\n")
        self.assertEqual(v.selection(), (0, len(_text(v)) - 1))
        _keys(v, "BACKTAB")
        self.assertEqual(_text(v), b"a\nb\n\nc\n")
        _keys(v, "CTRL_Z")
        self.assertEqual(_text(v), b"  a\n  b\n\n  c\n")

    def test_overwrite_mode(self):
        v = _ed(b"abcd\n")
        _keys(v, "INSERT", "X", "Y")
        self.assertEqual(_text(v), b"XYcd\n")
        _keys(v, "END", "Z")
        self.assertEqual(_text(v), b"XYcdZ\n")

    def test_encoding_of_typed_text(self):
        v = _ed("x\n".encode("cp1250"), encoding="cp1250")
        _keys(v, "ő")
        self.assertEqual(_text(v), "őx\n".encode("cp1250"))
        lat = _ed(b"x\n", encoding="latin-1")
        _keys(lat, "中")
        self.assertEqual(_text(lat), b"x\n")
        self.assertIn("cannot hold", lat.message)

    def test_undo_groups(self):
        v = _ed(b"\n")
        _keys(v, "a", "b", "c", "SPACE" if False else " ", "d")
        self.assertEqual(v.buffer.undo_depth, 1)
        _keys(v, "BACKSPACE", "BACKSPACE")
        self.assertEqual(v.buffer.undo_depth, 2)
        _keys(v, "LEFT", "x")
        self.assertEqual(v.buffer.undo_depth, 3)
        _keys(v, "ENTER", "y")
        self.assertEqual(v.buffer.undo_depth, 5)
        self.assertEqual(_text(v), b"abx\nyc\n")
        _keys(v, "CTRL_Z", "CTRL_Z")
        self.assertEqual(_text(v), b"abxc\n")
        _keys(v, "CTRL_Z")
        self.assertEqual(_text(v), b"abc\n")
        _keys(v, "CTRL_Z")
        self.assertEqual(_text(v), b"abc d\n")
        _keys(v, "CTRL_Y", "CTRL_SHIFT_Z")
        self.assertEqual(_text(v), b"abxc\n")

    def test_on_change_and_modified(self):
        seen = []
        v = _ed(b"x\n", on_change=lambda view, app: seen.append(view.size))
        _keys(v, "RIGHT")
        self.assertEqual(seen, [])
        _keys(v, "a")
        self.assertEqual(seen, [3])
        self.assertIn("modified", _status(_draw(v)))
        _keys(v, "CTRL_Z")
        self.assertNotIn("modified", _status(_draw(v)))


# ---------------------------------------------------------------------------
# selection and clipboard
# ---------------------------------------------------------------------------
class SelectionTests(unittest.TestCase):
    def setUp(self):
        widgets_edit._CLIP.update(text=None, block=False)

    def test_stream_selection_replace_copy_cut_paste(self):
        v = _ed(b"hello world\nsecond\n")
        _keys(v, "SHIFT_RIGHT", "SHIFT_RIGHT", "SHIFT_RIGHT", "SHIFT_RIGHT", "SHIFT_RIGHT")
        self.assertEqual(v.selection(), (0, 5))
        scr = _draw(v)
        self.assertEqual(_cell(scr, 0, 1)[1:], ("selFg", "selBg"))
        self.assertEqual(v.copy_text(), "hello")
        _keys(v, "J")
        self.assertEqual(_text(v), b"J world\nsecond\n")
        _keys(v, "SHIFT_END", "CTRL_X")
        self.assertEqual(_text(v), b"J\nsecond\n")
        _keys(v, "DOWN", "END", "CTRL_V")
        self.assertEqual(_text(v), b"J\nsecond world\n")
        _keys(v, "CTRL_A")
        self.assertEqual(v.selection(), (0, v.size))
        _keys(v, "ESCAPE")
        self.assertIsNone(v.selection())
        _keys(v, "CTRL_HOME", "SHIFT_DOWN", "DELETE")
        self.assertEqual(_text(v), b"second world\n")

    def test_shift_arrows_across_lines_and_arrow_to_edge(self):
        v = _ed(b"ab\r\ncd\r\n")
        _keys(v, "RIGHT", "SHIFT_DOWN")
        self.assertEqual(v.selection(), (1, 5))
        self.assertEqual(v.copy_text(), "b\r\nc")
        _keys(v, "LEFT")
        self.assertEqual((v.cursor, v.selection()), (1, None))

    def test_paste_line_breaks_become_the_files(self):
        v = _ed(b"x\r\n")
        v.on_paste("one\ntwo\r\nthree", None)
        self.assertEqual(_text(v), b"one\r\ntwo\r\nthreex\r\n")
        self.assertEqual(v.buffer.undo_depth, 1)

    def test_column_block_copy_delete_type_and_paste(self):
        v = _ed(b"abcdef\nghijkl\nmn\nopqrst\n")
        _keys(v, "RIGHT", "ALT_SHIFT_DOWN", "ALT_SHIFT_DOWN", "ALT_SHIFT_DOWN",
              "ALT_SHIFT_RIGHT", "ALT_SHIFT_RIGHT")
        self.assertEqual(v.buffer.mode, 1)
        self.assertEqual(v.block(), (0, 17, 1, 3))
        self.assertIsNone(v.selection())
        scr = _draw(v)
        self.assertEqual(_cell(scr, 1, 1)[1:], ("selFg", "selBg"))
        self.assertEqual(_cell(scr, 1, 3)[2], "winBg2")
        self.assertEqual(v.copy_text(), "bc\nhi\nn\npq")
        self.assertTrue(widgets_edit._CLIP["block"])
        _keys(v, "DELETE")
        self.assertEqual(_text(v), b"adef\ngjkl\nm\norst\n")
        _keys(v, "X")                       # a zero-width block types down the column
        self.assertEqual(_text(v), b"aXdef\ngXjkl\nmX\noXrst\n")
        _keys(v, "Y")
        self.assertEqual(_text(v), b"aXYdef\ngXYjkl\nmXY\noXYrst\n")
        _keys(v, "BACKSPACE")
        self.assertEqual(_text(v), b"aXdef\ngXjkl\nmX\noXrst\n")
        _keys(v, "CTRL_Z", "CTRL_Z", "CTRL_Z", "CTRL_Z")
        self.assertEqual(_text(v), b"abcdef\nghijkl\nmn\nopqrst\n")
        # paste the block at the end of the second line: padded, and new lines
        _keys(v, "CTRL_HOME", "DOWN", "DOWN", "DOWN", "END", "CTRL_V")
        self.assertEqual(_text(v), b"abcdef\nghijkl\nmn\nopqrstbc\n      hi\n      n\n      pq")

    def test_copy_goes_out_through_osc52(self):
        v = _ed(b"copy me\n")
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        frames = h.run([["SHIFT_END"], ["CTRL_INSERT"]])
        ansi = "".join(f.ansi for f in frames)
        self.assertIn("\x1b]52;c;", ansi)
        self.assertEqual(widgets_edit._CLIP["text"], "copy me")

    def test_copy_limit(self):
        v = _ed(b"x" * 5000)
        v.copy_limit = 1000
        _keys(v, "SHIFT_END")
        self.assertEqual(v.copy_text(), "")
        self.assertIn("too large", v.message)


# ---------------------------------------------------------------------------
# search, replace, go to
# ---------------------------------------------------------------------------
class SearchTests(unittest.TestCase):
    def test_find_next_prev_regex_hex(self):
        data = b"".join(b"line %03d%s\n" % (i, b" hit" if i in (50, 120) else b"") for i in range(200))
        v = _ed(data)
        self.assertTrue(v.search("hit"))
        off = data.index(b"hit")
        self.assertEqual(v.selection(), (off, off + 3))
        scr = _draw(v)
        self.assertIn("line 050 hit", "".join(_row(scr, r) for r in range(VIS)))
        v.find_next()
        off2 = data.index(b"hit", off + 1)
        self.assertEqual(v.selection(), (off2, off2 + 3))
        v.find_prev()
        self.assertEqual(v.selection(), (off, off + 3))
        v.find_prev()
        self.assertIn("not found", v.message)
        v.search(r"line 1\d9", mode="regex")
        self.assertEqual(_text(v)[v.selection()[0]:v.selection()[1]], b"line 109")
        v.search("68 69 74", mode="hex")
        self.assertEqual(v.selection(), (off2, off2 + 3))
        self.assertFalse(v.search("(", mode="regex"))

    def test_replace_next_and_all(self):
        v = _ed(b"cat dog cat bird cat\n")
        v.replace_next("cat", "lion")
        self.assertEqual(v.selection(), (0, 3))           # first found, not replaced yet
        v.replace_next()
        self.assertEqual(_text(v), b"lion dog cat bird cat\n")
        self.assertEqual(v.selection(), (9, 12))
        v.replace_all("cat", "é")
        self.assertEqual(_text(v), "lion dog é bird é\n".encode())
        self.assertIn("replaced 2", v.message)
        _keys(v, "CTRL_Z")
        self.assertEqual(_text(v), b"lion dog cat bird cat\n")
        v.replace_all(r"(\w+) (\w+)", r"\2 \1", mode="regex")
        self.assertEqual(_text(v), b"dog lion bird cat cat\n")

    def test_sliced_replace_all_with_progress_cancel_and_held_edits(self):
        data = b"".join(b"%06d foo\n" % i for i in range(60000))
        v = _ed(data)
        v.slice_budget = 0.0
        v.search_chunk = 4096
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([[]], max_ticks=0)
        v.replace_all("foo", "bar")
        h.run([[]], max_ticks=2)
        self.assertEqual(v.busy, "replace")
        self.assertGreater(v.progress, 0.0)
        frames = h.run([["x"]], max_ticks=0)
        self.assertIn("replacing", frames[-1].text())
        self.assertEqual(_text(v), data)                 # nothing changed yet, x refused
        h.run([["ESCAPE"]], max_ticks=1)
        self.assertIsNone(v.busy)
        self.assertEqual(_text(v), data)
        v.replace_all("foo", "bar")
        h.run([[]], max_ticks=4000)
        self.assertIsNone(v.busy)
        self.assertEqual(_text(v), data.replace(b"foo", b"bar"))
        self.assertEqual(v.buffer.undo_depth, 1)
        self.assertIn("replaced 60", v.message)

    def test_prompts_through_the_harness(self):
        v = _ed(b"alpha beta alpha\n")
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["CTRL_F7"] + list("alpha") + ["ENTER"] + list("A") + ["ENTER", "ENTER"]],
              max_ticks=3)
        self.assertEqual(_text(v), b"A beta A\n")
        h.run([["CTRL_HOME", "F7"] + ["BACKSPACE"] * 5 + list("beta") + ["ENTER"]], max_ticks=2)
        self.assertEqual(v.selection(), (2, 6))
        h.run([["ALT_F8", "1", ":", "3", "ENTER"]], max_ticks=2)
        self.assertEqual(v.cursor, 2)

    def test_a_wrong_replacement_replaces_nothing(self):
        """In the box Enter does not leave it; a call is refused before the
        job starts, and an error while it runs ends the job."""
        said = i18n.t("viewer.regex.group") + " (character 2)"
        v = _ed(b"alpha beta alpha\n")
        h = Harness(_app(v), size=(COLS, ROWS))
        frames = h.run([[k] for k in ["CTRL_F7"] + list("re:(al)") + ["ENTER"] + list("\\3")
                        + ["ENTER", "BACKSPACE", "1", "!", "ENTER", "ENTER"]], max_ticks=3)
        wrong = [f for f in frames if f.find(said)]
        self.assertEqual(len(wrong), 2)                     # typed, and after Enter
        x, y = wrong[1].find("\\3")
        self.assertEqual(wrong[1].row(y + 1)[x + 1], "▲")
        self.assertEqual((_text(v), v.busy), (b"al!pha beta al!pha\n", None))
        for repl, error in (("\\2", said), ("\\g<x>", i18n.t("viewer.regex.group")),
                            ("é\\q", i18n.t("editor.replace.bad.escape") + " (character 2)"),
                            ("\\g1", i18n.t("editor.replace.bad.name") + " (character 3)")):
            with self.subTest(repl=repl):
                self.assertFalse(v.replace_all("(al)", repl, mode="regex"))
                self.assertEqual(v.message, i18n.t("editor.not_replaced", error=error))
                self.assertEqual((_text(v), v.busy), (b"al!pha beta al!pha\n", None))
        counts = []
        with mock.patch("console_ui.searchbox.replacement_error", lambda *a: None):
            self.assertTrue(v.replace_all("(al)", "\\2", mode="regex",
                                          on_done=lambda view, n: counts.append(n)))
        h.run([[]], max_ticks=3)
        self.assertIn("nothing replaced: invalid group reference 2", v.message)
        self.assertEqual((_text(v), v.busy, counts), (b"al!pha beta al!pha\n", None, [0]))

    def test_a_wrong_replacement_step_by_step(self):
        """Refused before the first change; right again, it goes on."""
        v = _ed(b"alpha beta alpha\n")
        v.search("(al)", mode="regex")
        self.assertEqual(v.selection(), (0, 2))
        self.assertFalse(v.replace_next("(al)", "\\3", mode="regex"))
        self.assertIn(i18n.t("viewer.regex.group"), v.message)
        self.assertEqual((_text(v), v.selection(), v.busy), (b"alpha beta alpha\n", (0, 2), None))
        self.assertFalse(v.replace_next())                  # the same again
        self.assertEqual(_text(v), b"alpha beta alpha\n")
        self.assertTrue(v.replace_next("(al)", "\\1!", mode="regex"))
        self.assertEqual((_text(v), v.selection()), (b"al!pha beta alpha\n", (12, 14)))
        self.assertTrue(v.replace_next("al", "\\3"))        # no template in a plain replace
        self.assertEqual(_text(v), b"al!pha beta \\3pha\n")

    def test_goto_forms(self):
        data = b"".join(b"L%d\n" % i for i in range(1, 1001))
        v = _ed(data)
        v.goto("500")
        self.assertEqual(v.buffer.read(v.cursor, 5), b"L500\n")
        v.goto("10:2")
        self.assertEqual(v.buffer.read(v.cursor, 2), b"10")
        v.goto("@5")
        self.assertEqual(v.cursor, 5)
        v.goto("0x10")
        self.assertEqual(v.cursor, 16)
        v.goto("50%")
        self.assertEqual(v.buffer.line_of(v.cursor), v.buffer.line_of(len(data) // 2))
        self.assertFalse(v.goto("abc"))
        self.assertIn("not a line", v.message)

    def test_goto_line_counts_a_large_file_in_slices(self):
        src = SynthSource(12 << 20)
        v = _ed(src)
        v.slice_budget = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([[]], max_ticks=0)
        v.goto_line(150000)
        h.run([[]], max_ticks=1)
        self.assertEqual(v.busy, "count")
        h.run([[]], max_ticks=200)
        self.assertIsNone(v.busy)
        self.assertEqual(v.cursor, 149999 * 65)
        self.assertEqual(v.position(), (150000, 1))


# ---------------------------------------------------------------------------
# save round trips
# ---------------------------------------------------------------------------
class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conui-edit-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _round_trip(self, raw, encoding, nl, text, want):
        path = os.path.join(self.tmp, "f.txt")
        with open(path, "wb") as fh:
            fh.write(raw)
        v = EditorView(0, 0, 40, 10, path=path)
        self.assertEqual(v.encoding, encoding)
        self.assertEqual(v.newline, nl)
        _keys(v, "DOWN", "END", "ENTER")
        for ch in text:
            v.on_key(ch, None)
        self.assertTrue(v.modified)
        out = os.path.join(self.tmp, "out.txt")
        done = []
        self.assertTrue(v.save_path(out, on_done=lambda view, job: done.append(job)))
        self.assertTrue(done and done[0].error is None)
        self.assertFalse(v.modified)
        with open(out, "rb") as fh:
            got = fh.read()
        self.assertEqual(got, want)
        v.close()
        w = EditorView(0, 0, 40, 10, path=out)
        self.assertEqual((w.encoding, w.newline), (encoding, nl))
        w.close()

    def test_lf_utf8(self):
        self._round_trip(b"one\ntwo\nthree\n", "utf-8", "\n", "zé",
                         "one\ntwo\nzé\nthree\n".encode())

    def test_crlf_utf8(self):
        self._round_trip(b"one\r\ntwo\r\nthree\r\n", "utf-8", "\r\n", "∑",
                         "one\r\ntwo\r\n∑\r\nthree\r\n".encode())

    def test_mixed_keeps_every_line_end(self):
        self._round_trip(b"a\r\nb\nc\r\nd\r\ne\n", "utf-8", "\r\n", "X",
                         b"a\r\nb\r\nX\nc\r\nd\r\ne\n")

    def test_utf8_bom(self):
        self._round_trip(b"\xef\xbb\xbfone\ntwo\n", "utf-8", "\n", "y",
                         b"\xef\xbb\xbfone\ntwo\ny\n")

    def test_latin1(self):
        self._round_trip("café\r\nnaïve\r\n".encode("latin-1"), "latin-1", "\r\n",
                         "ü", "café\r\nnaïve\r\nü\r\n".encode("latin-1"))

    def test_cp1250_chosen(self):
        path = os.path.join(self.tmp, "c.txt")
        with open(path, "wb") as fh:
            fh.write("őr\n".encode("cp1250"))
        v = EditorView(0, 0, 40, 10, path=path, encoding="cp1250")
        _keys(v, "END", "ű")
        v.save_path()
        v.close()
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), "őrű\n".encode("cp1250"))

    def test_save_through_a_writer_and_f2(self):
        v = _ed(b"abc\n")
        _keys(v, "x")
        chunks = []
        v.save(chunks.append)
        self.assertEqual(b"".join(chunks), b"xabc\n")
        self.assertIn("saved 5", v.message)
        _keys(v, "F2")
        self.assertIn("nowhere", v.message)
        calls = []
        v.on_save = calls.append
        _keys(v, "F2")
        self.assertEqual(calls, [v])


# ---------------------------------------------------------------------------
# read-only, pending reads, large files
# ---------------------------------------------------------------------------
class ReadOnlyTests(unittest.TestCase):
    def test_navigation_copy_search_work_edits_do_not(self):
        widgets_edit._CLIP.update(text=None, block=False)
        v = _ed(b"abc def\nxyz\n", read_only=True)
        for k in ("a", "ENTER", "BACKSPACE", "DELETE", "CTRL_Z", "CTRL_V"):
            v.on_key(k, None)
        self.assertTrue(v.on_paste("zz", None))
        self.assertEqual(_text(v), b"abc def\nxyz\n")
        self.assertIn("read-only", v.message)
        _keys(v, "DOWN", "SHIFT_END")
        self.assertEqual(v.copy_text(), "xyz")
        _keys(v, "CTRL_HOME")
        v.search("def")
        self.assertEqual(v.selection(), (4, 7))
        self.assertFalse(v.replace_all("abc", "q"))
        self.assertIn("read-only", _status(_draw(v)))

    def test_utf16_opens_read_only(self):
        v = _ed(b"\xff\xfea\x00\n\x00")
        self.assertTrue(v.read_only)
        self.assertIn("UTF-16", v.message)


def _remote(data, block=256):
    asked = []
    src = BlockSource(lambda off, n: asked.append((off, n)), len(data), block_size=block,
                      cache_blocks=1024)

    def deliver():
        while asked:
            off, n = asked.pop(0)
            src.deliver(off, data[off:off + n])

    src.deliver_all = deliver
    src.asked = asked
    return src


class PendingTests(unittest.TestCase):
    def test_blank_rows_then_text_and_held_keys_in_order(self):
        data = b"".join(b"row %03d\n" % i for i in range(300))
        src = _remote(data)
        v = _ed(src)
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).strip(), "")
        self.assertIn("loading", _status(scr))
        _keys(v, "DOWN", "DOWN", "x", "END", "y")
        self.assertEqual(v.buffer.read(0, 0), b"")
        while src.asked:
            src.deliver_all()
            v._apply_source_event(v._st.bsrc, "data")
        scr = _draw(v)
        self.assertEqual(_row(scr, 0).rstrip(), "row 000")
        model = bytearray(data)
        model[16:16] = b"x"
        model[16 + 8:16 + 8] = b"y"
        got = v.buffer.read(0, 40)
        self.assertEqual(got, bytes(model[:40]))
        self.assertNotIn("loading", _status(scr))

    def test_through_the_loop_with_post(self):
        data = b"".join(b"line %d\n" % i for i in range(200))
        src = _remote(data)
        v = _ed(src)
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        h.run([["DOWN", "z"]], max_ticks=1)
        self.assertEqual(v.size, len(data))      # z waits behind DOWN
        src.deliver_all()
        frames = h.run([[]], max_ticks=3)
        src.deliver_all()
        frames = h.run([[]], max_ticks=3)
        self.assertEqual(v.buffer.read(0, 14), b"line 0\nzline 1"[:14])
        self.assertIn("zline 1", frames[-1].text())

    def test_search_waits_for_blocks(self):
        data = b"".join(b"entry %04d\n" % i for i in range(2000)) + b"needle\n"
        src = _remote(data, block=4096)
        v = _ed(src)
        v.search("needle")
        self.assertEqual(v.busy, "search")
        rounds = 0
        while v.busy and rounds < 100:
            src.deliver_all()
            v._apply_source_event(v._st.bsrc, "data")
            rounds += 1
        self.assertEqual(v.selection(), (len(data) - 7, len(data) - 1))


class LineNumberTests(unittest.TestCase):
    def test_lines_of_a_medium_file_are_counted_in_the_background(self):
        src = SynthSource(12 << 20)
        v = _ed(src)
        v.slice_budget = 0.0
        app = _app(v)
        h = Harness(app, size=(COLS, ROWS))
        frames = h.run([["CTRL_END"]], max_ticks=1)
        self.assertEqual(v.busy, "count")
        frames = h.run([[]], max_ticks=300)
        self.assertIsNone(v.busy)
        n = (12 << 20) // 65 + 1
        self.assertEqual(v.position()[0], n)
        self.assertIn("Ln %s," % "{:,}".format(n), frames[-1].text())


class HugeTests(unittest.TestCase):
    def test_a_gigabyte_opens_and_edits_at_the_end_without_reading_it(self):
        src = SynthSource(1 << 30)
        v = _ed(src)
        _draw(v)
        _keys(v, "CTRL_END", "E", "N", "D")
        scr = _draw(v)
        self.assertLess(src.bytes_read, 1 << 20)
        self.assertEqual(v.buffer.read(v.size - 3, 3), b"END")
        self.assertIn("Ln ?", _status(scr))
        self.assertIn("END", "".join(_row(scr, r) for r in range(VIS)))


# ---------------------------------------------------------------------------
# mouse, keys through the app
# ---------------------------------------------------------------------------
class MouseAndKeyTests(unittest.TestCase):
    def test_click_drag_and_wheel(self):
        data = b"".join(b"line %02d\n" % i for i in range(50))
        v = _ed(data)
        _draw(v)
        v.on_click(None, 1 + 3, 1 + 2)
        self.assertEqual(v.cursor, data.index(b"line 02") + 3)
        v.on_drag(None, 1 + 5, 1 + 4)
        self.assertEqual(v.selection(), (data.index(b"line 02") + 3, data.index(b"line 04") + 5))
        v.on_wheel(1, None)
        self.assertEqual(v.top, data.index(b"line 03"))

    def test_tab_reaches_the_editor_through_capture(self):
        v = _ed(b"x\n", use_tabs=True)
        app = _app(v)
        app.key_capture = v.capture
        h = Harness(app, size=(COLS, ROWS))
        h.run([["TAB"]])
        self.assertEqual(_text(v), b"\tx\n")


# ---------------------------------------------------------------------------
# colours (console_ui.syntax)
# ---------------------------------------------------------------------------
class ColourTests(unittest.TestCase):
    def test_syntax_roles_are_drawn(self):
        from console_ui.syntax import style_for
        v = EditorView(VX, VY, VW, VH, source=BytesSource(b'def f():\n    return "s"  # c\n'),
                       title="x.py")
        self.assertEqual(v.syntax, "python")
        scr = _draw(v, focused=False)
        self.assertEqual(_cell(scr, 0, 0)[1], "accent")          # def
        self.assertEqual(_cell(scr, 1, 11)[1], "success")        # "s"
        # the syntax comment colour (the conmux colourer used "textDim")
        fg, at = style_for(None, "syn.comment")
        i = (VY + 2) * scr.cols + VX + 1 + 16                    # # c
        self.assertEqual((scr.fg[i], scr.at[i]), (fg, at))
        v.set_syntax(None)
        self.assertEqual(_cell(_draw(v, focused=False), 0, 0)[1], "text")


# ---------------------------------------------------------------------------
# caret shapes and the jump trail
# ---------------------------------------------------------------------------
class CaretTests(unittest.TestCase):
    def _at(self, scr, r, col):
        return scr.at[(VY + 1 + r) * scr.cols + VX + 1 + col]

    def test_insert_caret_underline_and_overwrite_block(self):
        from console_ui.screen import UNDERLINE
        v = _ed(b"abc\n")
        self.assertEqual(_cell(_draw(v), 0, 0)[2], "accent")     # block by default
        v.insert_caret = "underline"
        scr = _draw(v)
        ch, fg, bg = _cell(scr, 0, 0)
        self.assertEqual((ch, fg), ("a", "accent"))
        self.assertNotEqual(bg, "accent")
        self.assertTrue(self._at(scr, 0, 0) & UNDERLINE)
        v.overwrite = True
        self.assertEqual(_cell(_draw(v), 0, 0)[2], "accent")

    def _trail_view(self):
        data = b"".join(b"line %02d %s\n" % (i, b"x" * 40) for i in range(12))
        v = _ed(data)
        v.trail = True
        now = [0.0]
        v.clock = lambda: now[0]
        _draw(v)
        return v, data, now

    def _glyphs(self, scr):
        out = []
        for r in range(VIS):
            for col in range(IW):
                ch = _cell(scr, r, col)[0]
                if ch in "\u2588\u2593\u2592\u2591\u00b7":
                    out.append((col, r, ch))
        return out

    def test_a_jump_draws_a_trail_that_ends(self):
        v, data, now = self._trail_view()
        self.assertFalse(v.animating)
        v.goto_offset(data.index(b"line 08") + 30)
        scr = _draw(v)
        self.assertTrue(v.animating)
        self.assertEqual(self._glyphs(scr), [(0, 0, "\u2588")])
        now[0] = v.trail_time / 2
        got = self._glyphs(_draw(v))
        self.assertEqual([g for _c, _r, g in got if g == "\u2588"], ["\u2588"])
        self.assertTrue(all(0 < c < 30 and 0 < r < 8 for c, r, _g in got))
        now[0] = v.trail_time
        self.assertEqual(self._glyphs(_draw(v)), [])
        self.assertFalse(v.animating)

    def test_short_moves_and_edits_draw_no_trail(self):
        v, data, now = self._trail_view()
        _keys(v, "DOWN")
        _draw(v)
        self.assertFalse(v.animating)
        _keys(v, "END")                         # a jump along the row
        _draw(v)
        self.assertTrue(v.animating)
        now[0] = 1.0
        _draw(v)
        _keys(v, "ENTER", "ENTER", "ENTER")     # an edit: no trail
        _draw(v)
        self.assertFalse(v.animating)

    def test_no_trail_unless_asked_or_unfocused(self):
        data = b"".join(b"line %02d\n" % i for i in range(12))
        v = _ed(data)
        _draw(v)
        v.goto_offset(data.index(b"line 09"))
        _draw(v)
        self.assertFalse(v.animating)
        v.trail = True
        _draw(v, focused=False)
        v.goto_offset(0)
        _draw(v, focused=False)
        self.assertFalse(v.animating)


if __name__ == "__main__":
    unittest.main()
