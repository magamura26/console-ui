"""The help window: Markdown pages with links, Back, a contents list and a
search (``console_ui.help_window``). The pages are made up, in a folder of the
test."""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.help_window import HelpBook, HelpWindow, help_rect, help_window  # noqa: E402

FILLER = "\n\n".join("line %d of the filler" % n for n in range(40))
PAGES = {
    "index.md": "# Start\n\nSee [the copy](files.md#copy) or [find](find.md), "
                "[outside](https://example.invalid/x), [nowhere](gone.md).\n\n"
                "## Below\n\n" + FILLER + "\n",
    "files.md": "# Files\n\n" + FILLER + "\n\n## Copy\n\nA kumquat is copied.\n\n" + FILLER +
                "\n\n## Move\n\nBack to [Start](index.md) or [up](#copy).\n",
    "find.md": "# Find\n\nLook for a **Kumquat**, or two kumquats.\n",
}
SIZE = (100, 30)


class HelpCase(unittest.TestCase):
    def setUp(self):
        i18n.load("en")
        self.addCleanup(i18n.load, "en")
        self.dir = tempfile.mkdtemp(prefix="conui-help-")
        self.addCleanup(shutil.rmtree, self.dir)
        self.write("en", PAGES)

    def write(self, code, pages, context=None):
        folder = pathlib.Path(self.dir, "help", code)
        folder.mkdir(parents=True, exist_ok=True)
        for name, said in pages.items():
            (folder / name).write_text(said, encoding="utf-8")
        if context is not None:
            (folder.parent / "context.json").write_text(json.dumps(context), encoding="utf-8")

    def book(self, **kw):
        return HelpBook(pathlib.Path(self.dir), **kw)

    def window(self, page="index.md", anchor="", size=SIZE, **kw):
        self.app = App(cols=size[0], rows=size[1])
        win = HelpWindow(self.app, self.book(**kw))
        self.assertTrue(win.go(page, anchor))
        return win

    def press(self, win, *keys):
        for key in keys:
            win.handle(key)

    def rows(self, win):
        scr = self.app.screen
        scr.clear()
        win.draw(scr)
        return ["".join(scr.ch[y * scr.cols:(y + 1) * scr.cols]) for y in range(scr.rows)]

    def heading_on_top(self, win):
        return [said for _l, said, row in win.view.headings if row == win.view.top]


class Window(HelpCase):
    def test_the_size(self):
        self.assertEqual(help_rect(100, 40), (20, 6, 60, 28))
        self.assertEqual(help_rect(50, 12), (5, 1, 40, 10))
        self.assertEqual(help_rect(30, 8), (0, 0, 30, 8))
        win = self.window()
        self.assertEqual(win.geometry(self.app.screen), (20, 4, 60, 21))
        rows = self.rows(win)
        self.assertIn("Help: Start", rows[4])
        self.assertIn("F2 Contents", rows[24])
        self.assertIn("F7 Search", rows[24])

    def test_a_link_goes_to_its_heading_and_back(self):
        win = self.window()
        self.press(win, "DOWN", "DOWN", "TAB", "ENTER")
        self.assertEqual(win.page, "files.md")
        self.assertEqual(self.heading_on_top(win), ["Copy"])
        self.press(win, "BACKSPACE")
        self.assertEqual((win.page, win.view.top), ("index.md", 2))
        self.press(win, "ALT_RIGHT")
        self.assertEqual((win.page, self.heading_on_top(win)), ("files.md", ["Copy"]))
        # a link in the page has its way back too
        self.press(win, "END", "BACKTAB", "ENTER")
        self.assertEqual((win.page, self.heading_on_top(win)), ("files.md", ["Copy"]))
        self.press(win, "ALT_LEFT")
        self.assertEqual(win.page, "files.md")
        self.assertNotEqual(self.heading_on_top(win), ["Copy"])

    def test_a_link_out_of_the_help_opens_nothing(self):
        win = self.window()
        self.press(win, "TAB", "TAB", "TAB", "ENTER")
        self.assertEqual((win.page, len(win.trail)), ("index.md", 1))
        self.assertIn("https://example.invalid/x", self.rows(win)[24])
        self.assertIsNone(win.view._links)              # no hyperlink of the terminal
        self.press(win, "TAB", "ENTER")
        self.assertIn("gone.md", self.rows(win)[24])
        self.assertEqual(win.page, "index.md")
        for url in ("../en/find.md", "/find.md", "//host/find.md", "en\\find.md"):
            win.follow(url)
            self.assertEqual(win.page, "index.md", url)

    def test_the_contents(self):
        win = self.window()
        self.press(win, "F2")
        self.assertEqual([str(item).strip() for item in win.list.items],
                         ["Start", "Below", "Files", "Find"])
        self.press(win, "DOWN", "ENTER")
        self.assertEqual((win.page, self.heading_on_top(win)), ("index.md", ["Below"]))
        self.press(win, "TAB", "DOWN", "ENTER")
        self.assertEqual(win.page, "files.md")
        self.assertEqual([str(item).strip() for item in win.list.items],
                         ["Start", "Files", "Copy", "Move", "Find"])
        self.press(win, "F2", "F2")
        self.assertEqual((win.side, win.over), (None, False))
        self.press(win, "ESCAPE")
        self.assertTrue(win.over)

    def test_a_search_over_all_pages(self):
        win = self.window()
        self.press(win, "F7", *"kumquat")
        self.press(win, "ENTER")
        self.assertEqual([(hit.page, hit.heading, hit.nth) for hit in win.hits],
                         [("files.md", "Copy", 0), ("find.md", "Find", 0)])
        self.press(win, "ENTER")
        self.assertEqual(win.page, "files.md")
        self.assertTrue(any("A kumquat is copied" in row for row in self.rows(win)))
        self.assertTrue(win.view.highlight.search("KUMQUAT"))
        self.press(win, "F7", *"xyzzy")
        self.press(win, "ENTER")
        self.assertEqual(win.hits, [])
        self.assertIn("xyzzy", self.rows(win)[24])

    def test_the_mouse(self):
        win = self.window()
        x, y, w, h = win.geometry(self.app.screen)
        self.rows(win)
        for at, _end, key, _label, _on, _fn in win.buttons(w):
            if key == "F2":
                win.handle(("MOUSE_DOWN", x + at, y + h - 1, 0))
                win.handle(("MOUSE_UP", x + at, y + h - 1, 0))
        self.assertEqual(win.side, "contents")
        win.handle(("MOUSE_DOWN", x + 3, y + 3, 0))     # the third row: Files
        self.assertEqual(win.page, "files.md")
        # moved by the title, sized by the corner, and not under the least size
        win.handle(("MOUSE_DOWN", x + 5, y, 0))
        win.handle(("MOUSE_DRAG", x + 2, y - 2, 0))
        win.handle(("MOUSE_UP", x + 2, y - 2, 0))
        self.assertEqual(win.geometry(self.app.screen), (x - 3, y - 2, w, h))
        win.handle(("MOUSE_DOWN", x - 3 + w - 1, y - 2 + h - 1, 0))
        win.handle(("MOUSE_DRAG", x, y, 0))
        win.handle(("MOUSE_UP", x, y, 0))
        self.assertEqual(win.geometry(self.app.screen), (x - 3, y - 2, 40, 10))
        win.handle(("MOUSE_DOWN", 0, 29, 0))            # beside it: nothing
        self.assertFalse(win.over)

    def test_another_width_keeps_the_place(self):
        win = self.window("files.md", "move")
        self.rows(win)
        win.win.size = (90, 28)
        rows = self.rows(win)
        self.assertTrue(any("Back to Start" in row for row in rows))

    def test_the_smallest_terminal(self):
        win = self.window(size=(24, 6))
        self.press(win, "F2")
        self.assertEqual(len(self.rows(win)), 6)
        self.press(win, "ESCAPE", "F7", "a", "ENTER")
        self.rows(win)
        self.assertEqual(win.side, "hits")

    def test_it_is_shown_until_it_is_closed(self):
        self.app = App(cols=SIZE[0], rows=SIZE[1])
        self.write("en", {}, {"here": "find.md#find", "there": "gone.md"})
        seen = []

        def modal(handle, draw):
            draw(self.app.screen)
            seen.append(handle.__self__.page)
            self.assertIsNone(handle("ESCAPE"))
        self.app.modal = modal
        help_window(self.app, self.book(), ("nothing", "here"))
        help_window(self.app, self.book(), ("there", "here"))
        help_window(self.app, self.book())
        self.assertEqual(seen, ["find.md", "index.md", "index.md"])


class Picked(HelpCase):
    """A heading or a match in the last screenful cannot come to the top row."""
    SIZE = (80, 24)
    PARTS = 4                   # five rows each: more than a screen, less than two

    def setUp(self):
        super().setUp()
        shutil.rmtree(pathlib.Path(self.dir, "help"))
        self.write("en", {
            "index.md": "# Start\n\n[the end](short.md#part-%d)\n" % self.PARTS,
            "short.md": "# Short\n\n" + "\n\n".join(
                "## Part %d\n\nA kumquat and part %d." % (n, n)
                for n in range(1, self.PARTS + 1)) + "\n"})

    def window(self, *args, **kw):
        return super().window(*args, size=self.SIZE, **kw)

    def marked(self, win):
        """What is drawn as selected in the text."""
        self.rows(win)
        scr, view = self.app.screen, win.view
        out = []
        for y in range(view.y, view.y + view.h):
            at = [scr._i(x, y) for x in range(view.x, view.x + view.w - 1)]
            if any(scr.bg[i] == "selBg" for i in at):
                out.append("".join(scr.ch[i] for i in at if scr.bg[i] == "selBg"))
        return out

    def click(self, win, row):
        self.rows(win)
        at = (win.list.x + 2, win.list.y + row - win.list.top, 0)
        win.handle(("MOUSE_DOWN",) + at)
        win.handle(("MOUSE_UP",) + at)

    def at_the_end(self):
        """The page, entered by the link to its last heading, with its contents."""
        win = self.window()
        self.press(win, "TAB", "ENTER")
        rows = len(win.view._rows())
        self.assertTrue(win.view.h < rows < 2 * win.view.h, (win.view.h, rows))
        self.assertEqual(win.view.top, rows - win.view.h)
        self.assertEqual(self.marked(win), ["Part %d" % self.PARTS])
        self.assertEqual(len(win.trail), 2)
        self.press(win, "F2")
        self.assertEqual(self.said(win), "Part %d" % self.PARTS)
        return win

    def said(self, win):
        self.rows(win)
        return str(win.list.items[win.list.sel]).strip()

    def test_the_last_headings_by_mouse_and_by_enter(self):
        win = self.at_the_end()
        self.rows(win)
        last, top = win.list.sel, win.view.top
        for row, name in ((last - 1, "Part %d" % (self.PARTS - 1)), (last, "Part %d" % self.PARTS)):
            self.click(win, row)
            self.assertEqual((self.said(win), self.marked(win), win.view.top), (name, [name], top))
        self.press(win, "TAB", "UP", "ENTER")
        name = "Part %d" % (self.PARTS - 1)
        self.assertEqual((self.said(win), self.marked(win), win.view.top), (name, [name], top))
        self.press(win, "TAB", "DOWN", "ENTER")
        self.assertEqual(self.marked(win), ["Part %d" % self.PARTS])
        # four picks at one place: one step back leaves the page
        self.assertEqual(len(win.trail), 2)
        self.press(win, "BACKSPACE")
        self.assertEqual((win.page, self.marked(win)), ("index.md", []))
        self.press(win, "ALT_RIGHT")
        self.assertEqual((win.page, win.view.top), ("short.md", top))

    def test_a_pick_that_moves_the_text_has_its_way_back(self):
        win = self.window("short.md")
        self.press(win, "F2", "END", "ENTER")
        end = win.view.top
        self.assertEqual(self.said(win), "Part %d" % self.PARTS)
        self.click(win, win.list.sel - 1)
        self.assertEqual((len(win.trail), win.view.top), (2, end))
        self.press(win, "BACKSPACE")
        self.assertEqual((win.page, win.view.top, win.at), ("short.md", 0, 0))
        # what is ahead stays when a pick changes nothing
        self.click(win, 1)                              # the page itself, at its top
        self.assertEqual((win.at, len(win.trail)), (0, 2))

    def test_a_scroll_by_hand_gives_the_row_up(self):
        win = self.at_the_end()
        self.click(win, win.list.sel)
        self.press(win, "HOME", "F2")
        self.assertEqual(self.said(win), "Short")
        # the mark in the text stays on its line until the next pick
        self.press(win, "TAB", "END")
        self.assertEqual(self.marked(win), ["Part %d" % self.PARTS])

    def test_another_size_keeps_the_mark_in_sight(self):
        win = self.at_the_end()
        win.win.size = (40, 10)
        self.assertEqual(self.marked(win), ["Part %d" % self.PARTS])
        self.assertEqual(self.said(win), "Part %d" % self.PARTS)

    def test_a_heading_of_two_rows(self):
        self.write("en", {"long.md": "# Long\n\n## " + "many words " * 12 + "end\n\ntext\n"})
        win = self.window("long.md", 1)
        rows = self.marked(win)
        self.assertGreater(len(rows), 1)
        self.assertEqual(" ".join(rows), "many words " * 12 + "end")

    def test_the_hits_of_a_search(self):
        win = self.at_the_end()
        self.press(win, "F7", *"kumquat")
        self.press(win, "ENTER", "END", "ENTER")
        self.assertEqual((win.list.sel, self.marked(win)), (self.PARTS - 1, ["kumquat"]))
        place = win.view.top, len(win.trail)
        y = win.view._spans(win.view._rows())[0][0]
        self.press(win, "TAB", "UP", "ENTER")
        self.assertEqual((win.list.sel, self.marked(win)), (self.PARTS - 2, ["kumquat"]))
        self.assertLess(win.view._spans(win.view._rows())[0][0], y)
        self.assertEqual((win.view.top, len(win.trail)), place)


class PickedLarge(Picked):
    SIZE, PARTS = (160, 50), 10


class Book(HelpCase):
    def test_a_page_a_language_lacks_is_the_english_one(self):
        self.write("de", {"find.md": "# Suchen\n\nEtwas\n"})
        book = self.book(lang="de")
        self.assertEqual(book.pages, ["index.md", "files.md", "find.md"])
        self.assertEqual([book.title(page) for page in book.pages], ["Start", "Files", "Suchen"])
        self.assertEqual(self.book(lang="fr").title("find.md"), "Find")
        self.assertEqual(self.book().languages(), ["de", "en"])

    def test_a_page_made_at_run_time(self):
        made = []
        book = self.book(extra={"own.md": lambda: made.append(1) or "# Own\n\nkumquat\n"})
        self.assertEqual(book.pages[-1], "own.md")
        self.assertEqual(book.title("own.md"), "Own")
        self.assertEqual([hit.page for hit in book.search("kumquat")],
                         ["files.md", "find.md", "own.md"])
        self.assertTrue(made)

    def test_without_pages(self):
        for source in (pathlib.Path(self.dir, "none"), "console_ui"):
            book = HelpBook(source, extra={"own.md": "# Own"})
            self.assertFalse(book)
            self.assertEqual((book.languages(), book.context(), book.check()), ([], {}, []))

    def test_what_the_check_finds(self):
        self.assertEqual(self.book().check(), ["en/index.md: link gone.md: no page gone.md"])
        self.write("en", {"index.md": "[a](files.md#nothing) [b](find.md#find) [c](#x)\n"},
                   {"one": "find.md#find", "two": "find.md#nope", "three": "none.md"})
        self.write("de", {"own.md": "# Nur hier\n"})
        self.assertEqual(self.book().check(), [
            "de/own.md: English has no such page",
            "de: context two: find.md#nope: no heading #nope in find.md",
            "de: context three: none.md: no page none.md",
            "en/index.md: link files.md#nothing: no heading #nothing in files.md",
            "en/index.md: link #x: no heading #x in index.md",
            "en: context two: find.md#nope: no heading #nope in find.md",
            "en: context three: none.md: no page none.md"])


if __name__ == "__main__":
    unittest.main()
