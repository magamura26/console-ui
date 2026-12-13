"""
The guide browser page: the contents from SUMMARY.md, relative links with
anchors, outside links as toasts, Back / Forward, the full-text search in a
worker and opening a hit at its line, Open file, and a missing guide.

Most tests use a small guide written to a temporary folder, so they do not
depend on the wording of docs/guide/en; one test reads the real one.
Headless: nothing reaches a terminal, and every worker is joined.
"""
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import guide as gd  # noqa: E402

SIZE = (100, 30)

FILES = {
    "SUMMARY.md": "# Summary\n\n- [Start](index.md)\n\n# Part one\n\n"
                  "- [Alpha](one/alpha.md)\n  - [Alpha detail](one/detail.md)\n"
                  "- [Beta](one/beta.md)\n\n# Part two\n\n- [Gamma](two/gamma.md)\n",
    "index.md": "# Start\n\nWelcome. Read [Alpha](one/alpha.md#second-part) next.\n",
    "one/alpha.md": "# Alpha\n\n" + "Filler line.\n\n" * 30 +
                    "## Second part\n\nSee [Gamma](../two/gamma.md) and "
                    "[the web](https://example.org/x).\n",
    "one/detail.md": "# Alpha detail\n\nNothing to see.\n",
    "one/beta.md": "# Beta\n\nThe word quokkaberry appears only here.\n\n" +
                   "Padding paragraph.\n\n" * 40 + "And quokkaberry again, far down.\n",
    "two/gamma.md": "# Gamma\n\nBack to [Start](../index.md).\n",
}


def _write_guide():
    root = tempfile.mkdtemp()
    for name, text in FILES.items():
        path = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    return root


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _settle(app, page):
    """Wait for the running search and let the loop deliver its result."""
    w = page.worker
    if w is not None:
        w.thread.join(10)
        Harness(app, size=(app.cols, app.rows)).run([[]], max_ticks=1)


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.root = _write_guide()
        self._patch = mock.patch.object(gd.GuidePage, "root", self.root)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        shutil.rmtree(self.root, ignore_errors=True)
        i18n.reset()

    def build(self, cols=SIZE[0], rows=SIZE[1]):
        app = demo.build(cols, rows, static=True, page="guide")
        _frame(app)
        return app, app.pm.current

    def path(self, name):
        return os.path.normpath(os.path.join(self.root, *name.split("/")))


# --------------------------------------------------------------------------- #
class RealGuideTests(unittest.TestCase):
    def test_the_tree_has_as_many_leaves_as_summary_has_links(self):
        summary = os.path.join(gd.GUIDE, "SUMMARY.md")
        if not os.path.isfile(summary):
            self.skipTest("no docs/guide/en/SUMMARY.md")
        with open(summary, encoding="utf-8") as fh:
            links = re.findall(r"\[[^\]]+\]\([^)]+\)", fh.read())
        i18n.reset()
        try:
            app = demo.build(*SIZE, static=True, page="guide")
            frame = _frame(app)
            page = app.pm.current
            self.assertEqual(len(gd.leaves(page.tree.roots)), len(links))
            self.assertEqual(len(page.pages()), len(links))
            for path, _title in page.pages():
                self.assertTrue(os.path.isfile(path), path)
            self.assertIsNotNone(frame.find(i18n.t("demo.guide.contents")))
        finally:
            i18n.reset()


class ContentsTests(_Base):
    def test_summary_sections_and_nesting(self):
        roots = gd.read_summary(self.root)
        self.assertEqual([e.title for e in roots], ["Start", "Part one", "Part two"])
        self.assertIsNone(roots[1].path)                    # a section, not a page
        alpha = roots[1].kids[0]
        self.assertEqual(alpha.title, "Alpha")
        self.assertEqual([k.title for k in alpha.kids], ["Alpha detail"])
        self.assertEqual(len(gd.leaves(roots)), 5)

    def test_first_frame_shows_the_first_page(self):
        app, page = self.build()
        frame = _frame(app)
        self.assertEqual(page.state["path"], self.path("index.md"))
        self.assertIsNotNone(frame.find("Welcome. Read Alpha next."))
        self.assertIsNotNone(frame.find("Part one"))
        self.assertIs(app.focused(), page.view)

    def test_moving_in_the_tree_shows_the_page(self):
        app, page = self.build()
        rows = page.tree.rows()
        idx = [i for i, r in enumerate(rows) if r[0].title == "Beta"][0]
        page.tree.sel = idx - 1
        page.tree.on_key("DOWN", app)
        self.assertEqual(page.state["path"], self.path("one/beta.md"))
        self.assertEqual(page.view.title, "Beta")


class LinkTests(_Base):
    def test_a_relative_link_with_an_anchor_opens_the_page_there(self):
        app, page = self.build()
        self.assertTrue(page.follow("one/alpha.md#second-part", app))
        self.assertEqual(page.state["path"], self.path("one/alpha.md"))
        self.assertGreater(page.view.top, 0)
        frame = _frame(app)
        self.assertIsNotNone(frame.find("Second part"))
        # from inside one/, ../two/gamma.md resolves against this page's folder
        self.assertTrue(page.follow("../two/gamma.md", app))
        self.assertEqual(page.state["path"], self.path("two/gamma.md"))

    def test_back_and_forward(self):
        app, page = self.build()
        page.follow("one/alpha.md#second-part", app)
        top = page.view.top
        page.follow("../two/gamma.md", app)
        self.assertFalse(page.back_btn.disabled)
        app._dispatch("BACKSPACE")
        self.assertEqual(page.state["path"], self.path("one/alpha.md"))
        self.assertEqual(page.view.top, top)
        page.back(app)
        self.assertEqual(page.state["path"], self.path("index.md"))
        self.assertTrue(page.back_btn.disabled)
        page.forward(app)
        self.assertEqual(page.state["path"], self.path("one/alpha.md"))

    def test_an_outside_address_is_a_toast(self):
        app, page = self.build()
        self.assertFalse(page.follow("https://example.org/x", app))
        self.assertEqual(page.state["path"], self.path("index.md"))
        self.assertTrue(any("example.org" in t[0] for t in app._toasts))

    def test_a_link_to_a_missing_page_is_a_toast(self):
        app, page = self.build()
        self.assertFalse(page.follow("nowhere.md", app))
        self.assertEqual(page.state["path"], self.path("index.md"))
        self.assertTrue(app._toasts)

    def test_open_file_shows_any_markdown_file(self):
        app, page = self.build()
        other = os.path.join(self.root, "loose.md")
        with open(other, "w", encoding="utf-8") as fh:
            fh.write("# Loose file\n\nNot in the contents.\n")
        with mock.patch.object(app, "file_dialog", return_value=other) as dlg:
            page.open_file(app)
        self.assertEqual(dlg.call_args[1]["mode"], "open")
        self.assertEqual(page.state["path"], os.path.abspath(other))
        self.assertEqual(page.view.title, "Loose file")


class SearchTests(_Base):
    def test_a_word_in_one_page_lists_that_page(self):
        app, page = self.build()
        worker = page.start_search("quokkaberry")
        self.assertIsNotNone(worker)
        _settle(app, page)
        self.assertIsNone(page.worker)
        hits = page.state["hits"]
        self.assertEqual({h.path for h in hits}, {self.path("one/beta.md")})
        self.assertEqual(len(hits), 2)
        self.assertEqual(page.tabs.sel, 1)                  # the results tab
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.guide.results.n", n=2)))
        self.assertIsNotNone(frame.find(i18n.t("demo.guide.found", n=2, pages=1)))
        self.assertFalse(worker.thread.is_alive())

    def test_choosing_a_hit_opens_the_page_at_the_match(self):
        app, page = self.build()
        page.start_search("quokkaberry")
        _settle(app, page)
        items = page.hits.items
        second = [i for i, it in enumerate(items) if isinstance(it, gd.Hit)][1]
        page._hit_entered(second, app)
        self.assertEqual(page.state["path"], self.path("one/beta.md"))
        self.assertGreater(page.view.top, 10)               # far down the page
        self.assertIsNotNone(page.view.highlight)
        frame = _frame(app)
        found = frame.find("quokkaberry again")
        self.assertIsNotNone(found)
        x, y = found
        self.assertEqual(frame.cell(x + 4, y)[1], "hotkey")  # the word is marked
        self.assertIs(app.focused(), page.view)

    def test_no_match_says_so(self):
        app, page = self.build()
        page.start_search("zzzz-not-there")
        _settle(app, page)
        self.assertEqual(page.state["hits"], [])
        self.assertIsNotNone(_frame(app).find(i18n.t("demo.guide.nomatch")))

    def test_leaving_cancels_a_running_search(self):
        app, page = self.build()
        worker = page.start_search("Filler")
        app.nav.escape()                                    # back to Home
        self.assertTrue(worker.cancelled)
        self.assertIsNone(page.worker)
        worker.thread.join(10)
        self.assertFalse(worker.thread.is_alive())

    def test_grep_stops_when_cancelled(self):
        class W:
            cancelled = True
        self.assertIsNone(gd.grep(W(), [(self.path("index.md"), "Start")], "welcome"))
        hits = gd.grep(None, [(self.path("index.md"), "Start")], "WELCOME")
        self.assertEqual([(h.line, h.n) for h in hits], [(3, 0)])


class MissingGuideTests(unittest.TestCase):
    def test_a_missing_guide_says_so(self):
        empty = tempfile.mkdtemp()
        i18n.reset()
        try:
            with mock.patch.object(gd.GuidePage, "root", os.path.join(empty, "none")):
                app = demo.build(*SIZE, static=True, page="guide")
                frame = _frame(app)
            self.assertIsNotNone(frame.find("The guide is missing"))
        finally:
            shutil.rmtree(empty)
            i18n.reset()


if __name__ == "__main__":
    unittest.main()
