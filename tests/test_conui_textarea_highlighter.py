"""TextArea highlighter hook, driven with a fake highlighter."""
import os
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

from console_ui.screen import Screen, BOLD
from console_ui.widgets_input import TextArea

from test_conui_widgets import FakeApp


class FakeHL:
    def __init__(self, rules=None, attach=True):
        self.rules = rules or {}      # line index -> [(s, e, role)]
        self.calls = []
        self.attached = []
        if attach:
            self.attach = self._attach

    def _attach(self, get_line, line_count):
        self.attached.append((get_line, line_count))

    def spans(self, index, text):
        return list(self.rules.get(index, []))

    def style(self, role):
        return {"kw": "#ff0000", "str": ("#00ff00", BOLD), "none": None}[role]

    def invalidate(self, index):
        self.calls.append(index)


def draw(ta, focused=False, cols=40, rows=12):
    scr = Screen(cols, rows)
    ta.draw(scr, 0.0, FakeApp(), focused)
    return scr


def fg(scr, x, y):
    return scr.fg[scr._i(x, y)]


class TestHighlighter(unittest.TestCase):
    def test_none_is_identical(self):
        a = TextArea(0, 0, w=20, h=6, text="def x():\n  return 'é'")
        b = TextArea(0, 0, w=20, h=6, text="def x():\n  return 'é'")
        b.highlighter = FakeHL()          # no spans: same frame as None
        sa, sb = draw(a), draw(b)
        self.assertEqual(list(sa.ch), list(sb.ch))
        self.assertEqual(list(sa.fg), list(sb.fg))
        self.assertEqual(list(sa.at), list(sb.at))
        self.assertIsNone(a.highlighter)

    def test_spans_painted(self):
        ta = TextArea(0, 0, w=20, h=5, text="def x 'a'")
        ta.highlighter = FakeHL({0: [(0, 3, "kw"), (6, 9, "str"), (4, 5, "none")]})
        s = draw(ta)
        self.assertEqual(fg(s, 1, 1), "#ff0000")
        self.assertEqual(fg(s, 3, 1), "#ff0000")
        self.assertEqual(fg(s, 4, 1), "inputFg")
        self.assertEqual(fg(s, 5, 1), "inputFg")
        self.assertEqual(fg(s, 7, 1), "#00ff00")
        self.assertTrue(s.at[s._i(7, 1)] & BOLD)
        self.assertFalse(s.at[s._i(1, 1)] & BOLD)

    def test_selection_wins(self):
        ta = TextArea(0, 0, w=20, h=5, text="abcdef")
        ta.highlighter = FakeHL({0: [(0, 6, "kw")]})
        ta.sel_anchor = (0, 1)
        ta.row, ta.col = 0, 3
        s = draw(ta)
        self.assertEqual(fg(s, 1, 1), "#ff0000")
        self.assertEqual(fg(s, 2, 1), "selFg")
        self.assertEqual(fg(s, 3, 1), "selFg")
        self.assertEqual(fg(s, 4, 1), "#ff0000")

    def test_wrapped_line(self):
        ta = TextArea(0, 0, w=12, h=6, text="hello world foo")
        ta.highlighter = FakeHL({0: [(6, 11, "kw"), (12, 15, "str")]})
        s = draw(ta)
        self.assertEqual(fg(s, 1, 1), "inputFg")           # "hello"
        self.assertEqual(fg(s, 1, 2), "#ff0000")           # "world"
        self.assertEqual(fg(s, 5, 2), "#ff0000")
        self.assertEqual(fg(s, 7, 2), "#00ff00")           # "foo"

    def test_hscroll_and_wide(self):
        ta = TextArea(0, 0, w=10, h=4, text="日本語abcdefghij", wrap=False)
        ta.highlighter = FakeHL({0: [(0, 3, "kw"), (3, 6, "str")]})
        s = draw(ta)                       # cols 0-5 kw, 6-8 str, inner w 8
        self.assertEqual(fg(s, 1, 1), "#ff0000")
        self.assertEqual(fg(s, 6, 1), "#ff0000")
        self.assertEqual(fg(s, 7, 1), "#00ff00")
        ta.row, ta.col = 0, 13
        ta._ensure()
        self.assertGreater(ta.hscroll, 0)
        s = draw(ta)                       # must not raise, str span scrolled
        self.assertEqual(fg(s, 1, 1), "inputFg")

    def test_attach_once(self):
        hl = FakeHL()
        ta = TextArea(0, 0, text="a\nb")
        ta.highlighter = hl
        self.assertEqual(len(hl.attached), 1)
        get_line, count = hl.attached[0]
        self.assertEqual((get_line(1), count()), ("b", 2))
        ta.row = 0
        ta.on_key("x", FakeApp())
        self.assertEqual(len(hl.attached), 1)
        ta.highlighter = FakeHL(attach=False)    # no attach: fine
        ta.highlighter = None
        self.assertIsNone(ta.highlighter)

    def test_invalidate_edits(self):
        app = FakeApp()
        ta = TextArea(0, 0, w=30, h=8, text="one\ntwo\nthree")
        hl = ta.highlighter = FakeHL()
        ta.row, ta.col = 1, 3
        ta.on_key("x", app)                         # insert in line 1
        self.assertEqual(hl.calls, [1])
        del hl.calls[:]
        ta.on_key("BACKSPACE", app)                 # delete char
        self.assertEqual(hl.calls, [1])
        del hl.calls[:]
        ta.on_key("ENTER", app)                     # split at end of line 1
        self.assertEqual(hl.calls, [2])             # new empty line 2
        del hl.calls[:]
        ta.on_key("BACKSPACE", app)                 # join
        self.assertEqual(hl.calls, [2])
        del hl.calls[:]
        ta.on_paste("A\nB\nC", app)                 # paste three lines
        self.assertEqual(hl.calls, [1, 2, 3])
        del hl.calls[:]
        ta.undo()
        self.assertEqual(hl.calls, [1])
        del hl.calls[:]
        ta.redo()
        self.assertEqual(hl.calls, [1, 2, 3])
        del hl.calls[:]
        ta.set_text("fresh\ntext")
        self.assertEqual(hl.calls, [0])
        del hl.calls[:]
        ta.text = "again"
        self.assertEqual(hl.calls, [0])
        del hl.calls[:]
        ta.on_key("LEFT", app)                      # navigation: nothing
        self.assertEqual(hl.calls, [])

    def test_selection_delete_invalidates(self):
        app = FakeApp()
        ta = TextArea(0, 0, w=30, h=8, text="aaa\nbbb\nccc")
        hl = ta.highlighter = FakeHL()
        ta.sel_anchor = (0, 1)
        ta.row, ta.col = 2, 1
        ta.on_key("DELETE", app)
        self.assertEqual(ta.lines, ["acc"])
        self.assertEqual(hl.calls, [0])


if __name__ == "__main__":
    unittest.main()
