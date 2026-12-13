"""
No control character reaches a cell, so none reaches the terminal: whatever
text a widget is given, ``Screen`` stores a blank for the whitespace controls
and U+FFFD for every other C0 / DEL / C1 character. The window title is
cleaned the same way.
"""
import os
import random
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

from console_ui import App  # noqa: E402
from console_ui.screen import PLAIN_TABLE, Screen, clean, display_width  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui.transport import Transport  # noqa: E402
from console_ui.widgets import Button, DataTable, Label, ListBox, Panel  # noqa: E402
from console_ui.widgets_ext import TextView  # noqa: E402

MARK = "�"
CONTROLS = [chr(c) for c in list(range(0x20)) + list(range(0x7f, 0xa0))]
BLANKED = "\t\n\r\x0b\x0c"


def _bad(text):
    return [ch for ch in text if ord(ch) < 32 or 127 <= ord(ch) < 160]


def _row(scr, y, n=None):
    return scr.ch[y * scr.cols:y * scr.cols + (scr.cols if n is None else n)]


class TestClean(unittest.TestCase):
    def test_every_control_character_is_replaced_by_one_character(self):
        for ch in CONTROLS:
            self.assertEqual(clean("a" + ch + "b"),
                             "a" + (" " if ch in BLANKED else MARK) + "b", repr(ch))

    def test_text_without_controls_comes_back_as_it_is(self):
        for text in ("", "plain", "é ü 日本語", "a b", "👨‍👩‍👧", "é",
                     "❤️", "soft­hyphen", " ", "🇩🇪", "─│┌┐"):
            self.assertEqual(clean(text), text)
        text = "plain ascii"
        self.assertIs(clean(text), text)                     # no copy when clean

    def test_it_keeps_the_width_and_can_be_applied_twice(self):
        text = "a\x1b[31m\tb\x9b0m\x7f日本"
        once = clean(text)
        self.assertEqual(len(once), len(text))
        self.assertEqual(display_width(once), display_width(text))
        self.assertEqual(clean(once), once)
        self.assertEqual(_bad(once), [])

    def test_the_mark_has_a_plain_ascii_form(self):
        self.assertEqual(PLAIN_TABLE[ord(MARK)], "?")


class TestPrimitives(unittest.TestCase):
    def setUp(self):
        self.scr = Screen(20, 4)

    def test_text(self):
        self.scr.text(0, 0, "a\x1b]0;evil\x07b\tc\x9b2J")
        self.assertEqual("".join(_row(self.scr, 0, 16)),
                         "a" + MARK + "]0;evil" + MARK + "b c" + MARK + "2J")

    def test_text_keeps_its_columns(self):
        self.scr.text(0, 0, "ab\x1bcd")
        self.scr.text(0, 1, "ab?cd")
        self.assertEqual([c == MARK for c in _row(self.scr, 0, 5)],
                         [False, False, True, False, False])
        self.assertEqual(_row(self.scr, 0, 2) + _row(self.scr, 0, 5)[3:],
                         _row(self.scr, 1, 2) + _row(self.scr, 1, 5)[3:])

    def test_text_with_a_clip_and_wide_glyphs(self):
        self.scr.text(0, 0, "日\x1b本\n語 and more text", clip=8, ellipsis=True)
        self.assertEqual(_bad("".join(_row(self.scr, 0))), [])
        self.assertEqual(_row(self.scr, 0, 8), ["日", "", MARK, "本", "", " ", "…", " "])

    def test_put(self):
        for x, ch in enumerate(["\x1b", "\n", "\x9b", "\x00", "x", "\x7f"]):
            self.scr.put(x, 0, ch)
        self.assertEqual(_row(self.scr, 0, 6), [MARK, " ", MARK, MARK, "x", MARK])

    def test_put_a_cluster_that_hides_a_control(self):
        self.scr.put(0, 0, "é\x1b")
        self.assertEqual(_bad(self.scr.ch[0]), [])
        self.scr.put(1, 0, "a")
        self.scr.put(2, 0, "́")                          # a combining mark alone
        self.assertEqual(self.scr.ch[1], "á")

    def test_fill_and_lines(self):
        self.scr.fill(0, 0, 4, 2, "\x1b")
        self.scr.hline(0, 2, 4, "\x07")
        self.scr.vline(10, 0, 3, "\x9b")
        self.scr.vline(11, 0, 3, "\n")
        self.assertEqual(_row(self.scr, 0, 4), [MARK] * 4)
        self.assertEqual(_row(self.scr, 1, 4), [MARK] * 4)
        self.assertEqual(_row(self.scr, 2, 4), [MARK] * 4)
        self.assertEqual([self.scr.ch[y * 20 + 10] for y in range(3)], [MARK] * 3)
        self.assertEqual([self.scr.ch[y * 20 + 11] for y in range(3)], [" "] * 3)

    def test_the_other_ways_to_write_text(self):
        self.scr.text_spans(0, 0, [("a\x1b", "accent", None, 0), ("\x9bb", None, None, 0)])
        self.scr.text_center(0, 1, 20, "mid\x1bdle")
        self.scr.text_right(0, 2, 20, "right\x07")
        self.scr.rule(0, 3, 20, "ti\x1btle")
        self.assertEqual(_bad("".join(self.scr.ch)), [])
        self.assertEqual("".join(_row(self.scr, 0, 4)), "a" + MARK + MARK + "b")

    def test_good_text_is_stored_as_it_was(self):
        cases = ["plain", "é ü ñ", "a b", "─│┌┐ ░▓█", "⣿⠁"]
        for y, text in enumerate(cases[:4]):
            self.scr.text(0, y, text)
            self.assertEqual("".join(_row(self.scr, y, len(text))), text)
        self.scr.text(0, 0, "日本語")
        self.assertEqual(_row(self.scr, 0, 6), ["日", "", "本", "", "語", ""])
        self.scr.text(0, 1, "👨‍👩‍👧 é")
        self.assertEqual(self.scr.ch[20], "👨‍👩‍👧")
        self.assertEqual(self.scr.ch[23], "é")

    def test_nothing_gets_through_whatever_is_drawn(self):
        rng = random.Random(11)
        alphabet = CONTROLS + list("abc é日本👍") + ["é", "‍", "️"]
        scr = Screen(30, 10)
        for _ in range(600):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 12)))
            x, y = rng.randint(-3, 31), rng.randint(-1, 10)
            how = rng.randint(0, 4)
            if how == 0:
                scr.text(x, y, text, clip=rng.choice([None, 5, 40]))
            elif how == 1:
                scr.put(x, y, text[0])
            elif how == 2:
                scr.fill(x, y, 4, 2, text[0])
            elif how == 3:
                scr.vline(x, y, 3, text[0])
            else:
                scr.text_spans(x, y, [(text, None, None, 0)], clip=7)
        self.assertEqual(_bad("".join(scr.ch)), [])


class TestWhatTheTerminalGets(unittest.TestCase):
    """The bytes of a frame hold the renderer's own escape sequences and
    nothing a text could have smuggled in."""

    PAYLOADS = ["\x1b]0;owned\x07", "\x1b[2J\x1b[H", "\x9b31m", "\x1bP1$q\x1b\\",
                "\x1b]52;c;ZXZpbA==\x07", "\x07\x07", "\x1b[?1049l", "\x9d0;t\x9c",
                "line\r\nbreak", "\x1bc"]

    def _render(self, draw):
        scr = Screen(60, 8)
        draw(scr)
        return scr.render(THEMES["syard"], full=True)

    def test_a_payload_in_text_is_not_in_the_output(self):
        for payload in self.PAYLOADS:
            out = self._render(lambda scr: scr.text(1, 1, "safe " + payload + " text"))
            self.assertIn("safe", out)
            for needle in ("]0;owned\x07", "\x1b[2J", "\x9b", "\x1bP1", "\x1b]52",
                           "\x07", "\x1b[?1049l", "\x9d", "\x9c", "\r", "\n", "\x1bc"):
                if needle in payload:
                    self.assertNotIn(needle, out, repr(payload))
            # every ESC that is left starts one of the renderer's own sequences
            pieces = out.split("\x1b")[1:]
            self.assertTrue(all(p[:1] == "[" for p in pieces), repr(payload))

    def test_plain_mode_too(self):
        scr = Screen(40, 3)
        scr.text(0, 0, "a\x1b]0;x\x07b")
        out = scr.render(THEMES["syard"], full=True).translate(PLAIN_TABLE)
        self.assertNotIn(MARK, out)
        self.assertIn("a?]0;x?b", out)


class TestWidgets(unittest.TestCase):
    """End to end: hostile strings in ordinary widgets."""

    EVIL = "x\x1b]0;owned\x07y\x9b2Jz"

    def test_a_page_of_widgets_draws_no_control_character(self):
        app = App(cols=90, rows=30)
        app.add(Label(1, 2, self.EVIL))
        app.add(Button(1, 4, self.EVIL))
        app.add(Panel(30, 2, 30, 5, self.EVIL))
        app.add(ListBox(1, 8, [self.EVIL, "ok"], w=26, h=5))
        app.add(TextView(30, 8, 30, 6, lines=[self.EVIL, "tab\there"], title=self.EVIL))
        app.add(DataTable(1, 15, [{"title": self.EVIL, "w": 20}, {"title": "B", "w": 8}],
                          [[self.EVIL, 1], ["ok", 2]], w=50, h=8, footer=self.EVIL))
        app.flash(self.EVIL)
        app._compose(app.screen)
        self.assertEqual(_bad("".join(app.screen.ch)), [])
        out = app.screen.render(app.palette, full=True)
        self.assertNotIn("]0;owned\x07", out)
        self.assertNotIn("\x9b", out)
        self.assertNotIn("\x07", out)
        self.assertIn(MARK, out)                             # shown, not hidden


class _Capture(Transport):
    def __init__(self):
        self.out = []

    def write(self, s):
        self.out.append(s)

    def flush(self):
        pass


class TestTitle(unittest.TestCase):
    def test_the_title_cannot_end_its_own_sequence(self):
        for title in ("plain", "a\x1b\\b", "a\x07b", "a\x9cb", "a\x1b]0;x\x07", "a\nb\tc",
                      "\x9b31m", "日本 é"):
            t = _Capture()
            t.set_title(title)
            out = "".join(t.out)
            self.assertTrue(out.startswith("\x1b]2;") and out.endswith("\x1b\\"), repr(title))
            self.assertEqual(_bad(out[4:-2]), [], repr(title))
        t = _Capture()
        t.set_title("日本 é plain")
        self.assertEqual("".join(t.out), "\x1b]2;日本 é plain\x1b\\")


if __name__ == "__main__":
    unittest.main()
