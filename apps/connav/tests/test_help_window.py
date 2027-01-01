"""The help window of F1: made-up pages and a made-up table in the folder of the
test, and a check of the real pages of ``help/`` when that folder is there."""
import json
import os
import pathlib
import re
import unittest
import warnings

from console_ui.help_window import HelpWindow

from apps.connav import app as app_module
from apps.connav import text
from apps.connav.app import ConnavApp
from apps.connav.ui import help as pages
from apps.connav.ui.help import HelpBook

from screen_support import ScreenCase
from test_compare_screens import CompareCase

FILL = "\n\n".join("line %d" % n for n in range(60))
PAGES = {
    "index.md": "# First page\n\n[Keys](bindings.md)\n",
    "panels.md": "# Panels\n\n" + FILL + "\n\n## Two panels\n\nThe panels.\n\n" + FILL,
    "work.md": "# Work\n\n" + "\n\n".join("## %s\n\n%s" % (name, FILL) for name in (
        "Results", "Compared", "Find form", "Desk", "Copy", "Attributes")),
}
TABLE = {
    "help.win.CommanderPanels": "panels.md#two-panels", "help.win.PaneWindow": "work.md#desk",
    "help.win.ResultsWindow": "work.md#results", "help.win.CompareWindow": "work.md#compared",
    "help.page.find": "work.md#find-form", "help.page.copy": "work.md#copy",
    "help.page.attributes": "work.md#attributes",
    "help.win.DocumentWindow": "gone.md#x",
}


class Pages(CompareCase):
    """F1 with a folder of pages."""

    def setUp(self):
        super().setUp()
        self.put("l/a", b"one"), self.put("r/a", b"two")
        self.source = pathlib.Path(self.path("source"))
        self.pages("en", PAGES)
        (self.source / "help" / "context.json").write_text(json.dumps(TABLE), encoding="utf-8")
        was = ConnavApp.HELP_SOURCE
        self.addCleanup(setattr, ConnavApp, "HELP_SOURCE", was)
        ConnavApp.HELP_SOURCE = self.source

    def pages(self, code, said):
        folder = self.source / "help" / code
        folder.mkdir(parents=True)
        for name, page in said.items():
            (folder / name).write_text(page, encoding="utf-8")

    def looked(self, s):
        """The help windows that open from now on, as (page, heading on top)."""
        out = []

        class Seen(HelpWindow):
            def run(self):
                out.append((self.page, [said for _l, said, row in self.view.headings
                                        if row == self.view.top]))
                super().run()
        module = __import__("console_ui.help_window", fromlist=["_"])
        self.addCleanup(setattr, module, "HelpWindow", HelpWindow)
        module.HelpWindow = Seen
        return out

    def test_f1_opens_at_the_heading_of_what_is_in_front(self):
        s = self.panels()
        seen = self.looked(s)
        s.play("F1", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("The panels."))
        self.assertIsNotNone(s.shots[-1].find("F2 " + "Contents"))
        s.play("ALT_F7", "F1", s.shot, "ESCAPE", "ENTER")
        self.assertIsNotNone(s.shots[-1].find("Find form"))
        s.play("F1", "ESCAPE", "ESCAPE")                # the results
        s, _win = self.compared(s)
        s.play("F1", "ESCAPE", "ESCAPE")
        s.play(s.to("a"), "F5", "F1", "ESCAPE", "ESCAPE")
        self.assertIsNone(s.app.overlay)
        s.play("CTRL_A", s.when(lambda: s.app.overlay is not None), "F1", "ESCAPE", "ESCAPE")
        s.play("F3", "F1", "ESCAPE", "ESCAPE")
        s.play("ALT_F9", "F1", "ESCAPE")
        self.assertEqual(seen, [
            ("panels.md", ["Two panels"]), ("work.md", ["Find form"]), ("work.md", ["Results"]),
            ("work.md", ["Compared"]), ("work.md", ["Copy"]),
            ("work.md", ["Attributes"]), ("index.md", ["First page"]),
            ("work.md", ["Desk"])])

    def test_the_size_follows_the_mouse_and_the_terminal(self):
        s = self.panels()
        cols, rows = self.SIZE
        w, h = max(40, cols * 60 // 100), max(10, rows * 70 // 100)
        x, y = (cols - w) // 2, (rows - h) // 2
        corner = ("MOUSE_DOWN", x + w - 1, y + h - 1, 0)
        boxes = []

        def look(s):
            boxes.append(s.app.overlay.__closure__ and [
                cell.cell_contents for cell in s.app.overlay.__closure__
                if isinstance(cell.cell_contents, HelpWindow)][0].geometry(s.app.screen))
        s.play("F1", look, corner, ("MOUSE_DRAG", x + w - 3, y + h - 2, 0),
               ("MOUSE_UP", x + w - 3, y + h - 2, 0), look, ("RESIZE", 44, 12), look, "ESCAPE")
        self.assertEqual(boxes[:2], [(x, y, w, h), (x, y, max(40, w - 2), max(10, h - 1))])
        bx, by, bw, bh = boxes[2]
        self.assertTrue(bx >= 0 and by >= 0 and bx + bw <= 44 and by + bh <= 12, boxes)

    def test_the_page_of_the_keys(self):
        s = self.panels()
        book = pages.book(s.app)
        self.assertEqual(book.check(), [
            "en: context help.win.DocumentWindow: gone.md#x: no page gone.md"])
        said = re.sub(r"\\(.)", r"\1", book.read(pages.BINDINGS))
        rows = {line for line in said.splitlines() if line.startswith("| ")}
        for aid, _line in s.app.help_rows():
            if aid is not None:
                self.assertIn("| %s | %s |" % s.app.key_entry(aid), rows, aid)
        self.assertIn(text.t("help.unsent"), said)
        s.play("F1", "F2", "END", "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("help.bindings")))

    def test_without_a_page_the_help_of_before(self):
        self.no_help_pages()
        s = self.panels()
        seen = self.looked(s)
        s.play("F1", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("Folder history"))
        s.play("ALT_F7", "F1", s.shot, "ESCAPE")        # nothing in a dialog, as before
        self.assertIsNotNone(s.shots[-1].find(text.t("find.files.title")))
        self.assertEqual(seen, [])


class Names(unittest.TestCase):
    def test_every_window_and_command_group_is_known(self):
        from apps.connav.ui import (compare_view, desk, duplicates_view, pair_view, results,
                                    screen, shellview, viewer)
        for module in (compare_view, desk, duplicates_view, pair_view, results, screen, shellview,
                       viewer):
            for name, cls in vars(module).items():
                if getattr(cls, "__module__", "") == module.__name__ and isinstance(cls, type) \
                        and "kind" in vars(cls) and name not in ("PaneWindow", "WaitingView"):
                    self.assertIn(name, pages.WINDOWS)
        self.assertEqual(len(pages.names()), len(set(pages.names())))
        self.assertEqual(pages.of_dialog("file.copy_here"), ("help.page.copy",))
        self.assertEqual(pages.of_dialog("file.wipe"), ("help.page.delete",))
        self.assertEqual(pages.of_dialog("connav.quit"), ())


class RealPages(unittest.TestCase):
    """The pages that ConNAV ships: every language folder there is."""

    def test_every_link_and_every_context_leads_somewhere(self):
        package = app_module.__package__
        book = HelpBook(package, extra={pages.BINDINGS: "# Keys\n"})
        if not book:
            self.skipTest("there is no page below apps/connav/help yet")
        self.assertEqual(book.check(), [])
        table = set(book.context())
        for said, found in (("ConNAV never asks for", table - set(pages.names())),
                            ("no line in the table for", set(pages.names()) - table)):
            if found:
                warnings.warn("help/context.json: %s %s" % (said, ", ".join(sorted(found))))


class OwnPages(ScreenCase):
    """F1 with the pages that ConNAV ships."""

    #: A key that no command has at the start.
    KEY, SAID = "CTRL_ALT_F5", "Ctrl+Alt+F5"

    def test_f1_and_the_keys_the_user_has_now(self):
        s = self.screen()
        book = pages.book(s.app)
        if not book:
            self.skipTest("there is no page below apps/connav/help yet")
        self.assertNotIn(self.SAID, book.read(pages.BINDINGS))
        s.app.keymap.bind("panel.swap", self.KEY)
        page, _heading = book.find(pages.here(s.app))

        def down_to_the_keys(_screen):
            window, = [cell.cell_contents for cell in s.app.overlay.__closure__
                       if isinstance(cell.cell_contents, HelpWindow)]
            down = window.rows.index((pages.BINDINGS, "")) - window.list.sel
            s._batches.insert(0, ["DOWN" if down > 0 else "UP"] * abs(down))
        s.play("F1", s.shot, "F2", down_to_the_keys, s.shot, "ENTER", s.shot,
               "F7", *self.SAID, "ENTER", s.shot, "ENTER", s.shot, "ESCAPE")
        first, contents, keys, hits, line = s.shots[-5:]
        self.assertIsNotNone(first.find("Help: " + book.title(page)))
        for shot in (contents, keys, hits):
            self.assertIsNotNone(shot.find(text.t("help.bindings")), shot.text())
        self.assertIsNotNone(keys.find("Help: " + text.t("help.bindings")))
        rows = [row for row in line.text().split("\n") if self.SAID in row and "Swap" in row]
        self.assertTrue(rows, line.text())
        self.assertNotIn("Ctrl+U", "".join(rows))
        self.assertIsNone(s.app.overlay)

    def test_every_heading_of_the_first_page_can_be_picked(self):
        s = self.screen()
        book = pages.book(s.app)
        if not book:
            self.skipTest("there is no page below apps/connav/help yet")
        window, picked = HelpWindow(s.app, book), []
        window.go(book.first)
        window.show_contents()
        ours = [row for row in window.rows if row[0] == book.first and row[1] != ""]
        self.assertGreater(len(ours), 1)                # the owner's second heading is one
        for row in ours:
            window.draw(s.app.screen)
            at = window.rows.index(row)
            window.list.top = min(at, max(0, len(window.rows) - window.list.h))
            window.handle(("MOUSE_DOWN", window.list.x + 1,
                           window.list.y + at - window.list.top, 0))
            window.handle(("MOUSE_UP", 0, 0, 0))
            window.draw(s.app.screen)
            line = window.view.headings[row[1]][2] - window.view.top
            self.assertTrue(0 <= line < window.view.h, row)
            cell = s.app.screen._i(window.view.x, window.view.y + line)
            self.assertEqual(s.app.screen.bg[cell], "selBg", row)
            picked.append(window.rows[window.list.sel])
        self.assertEqual(picked, ours)


def large(case):
    return type(case.__name__ + "Large", (case,), {"SIZE": (160, 50), "__module__": __name__})


PagesLarge, OwnPagesLarge = large(Pages), large(OwnPages)

if __name__ == "__main__":
    unittest.main()
