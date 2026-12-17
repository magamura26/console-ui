"""
The text page: regions in the tagged view act when followed, the search
highlights both views and counts, the reveal effects replay (and stay off in
a static app), the duration is clamped, Markdown links and the outline.

Headless: nothing reaches a terminal.
"""
import os
import sys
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

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402

SIZE = (100, 30)


def _build(static=True):
    app = demo.build(*SIZE, static=static, page="text")
    return app, app.pm.current


class TextPageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app, self.page = _build()

    def test_the_tagged_view_has_regions_that_act(self):
        ids = self.page.tagged.region_ids()
        self.assertEqual(ids, ["toast", "theme", "markdown", "ansi"])
        with mock.patch.object(self.app, "toast") as toast:
            self.page.tagged.on_region("toast", self.app)
        toast.assert_called_once()
        self.page.tagged.on_region("markdown", self.app)
        self.assertEqual(self.page.tabs.sel, 2)
        self.assertIn("markdown", self.page.status.spans[0][0])

    def test_the_ansi_view_keeps_the_text_and_drops_the_escapes(self):
        text = Harness(self.app, size=SIZE).frame().text()
        self.assertIn("19 PASSED, 1 failed", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("[0m", text)

    def test_the_search_highlights_both_views_and_counts(self):
        self.page.search.value = "PASSED"
        self.page._find("PASSED", self.app)
        self.assertIsNotNone(self.page.tagged.highlight)
        self.assertIs(self.page.tagged.highlight, self.page.ansi.highlight)
        self.assertTrue(self.page.tagged.highlight.search("passed"))     # any case
        self.assertIn("matches", self.page.status.spans[0][0])
        self.page._find("", self.app)
        self.assertIsNone(self.page.ansi.highlight)

    def test_the_reveal_stays_off_in_a_static_app(self):
        self.page.tabs.select(1, self.app)
        self.assertFalse(any(v.animating for v in self.page.views))

    def test_replay_starts_every_effect_and_the_duration_is_clamped(self):
        app, page = _build(static=False)
        page.tabs.select(1, app)
        Harness(app, size=SIZE).frame()
        page.replay(app)
        self.assertTrue(all(v.animating for v in page.views))
        for _ in range(40):
            page.set_duration(0.1)
        self.assertEqual(page.state["duration"], 3.0)
        for _ in range(40):
            page.set_duration(-0.1)
        self.assertEqual(page.state["duration"], 0.1)
        self.assertEqual([v.reveal_duration for v in page.views], [0.1] * 4)

    def test_markdown_links_and_the_outline(self):
        self.page.tabs.select(2, self.app)
        Harness(self.app, size=SIZE).frame()
        md = self.page.md
        self.assertIn("https://example.org/guide", md.links)
        with mock.patch.object(self.app, "toast") as toast:
            md.on_region(str(md.links.index("https://example.org/guide")), self.app)
        toast.assert_called_once()
        md.on_region(str(md.links.index("#tables")), self.app)   # an anchor scrolls
        self.assertGreater(md.top, 0)
        md.scroll_to(0)
        self.page._heading(len(self.page.outline.items) - 1, self.app)
        self.assertGreater(md.top, 0)


class DiffTabTests(unittest.TestCase):
    """The Diff tab shows both files: its box takes the tab's area."""

    def setUp(self):
        i18n.reset()
        self.app, self.page = _build()

    def test_the_diff_tab_draws_both_sides(self):
        last = len(self.page.tabs.pages) - 1
        self.page.tabs.select(last, self.app)
        text = Harness(self.app, size=SIZE).frame().dump()
        for want in ("old.txt", "new.txt", "def total(items):", "def total(items, tax=0):",
                     "print(len(items))"):
            self.assertIn(want, text)

    def test_every_tab_draws_something_inside_its_frame(self):
        for idx in range(len(self.page.tabs.pages)):
            self.page.tabs.select(idx, self.app)
            rows = Harness(self.app, size=SIZE).frame().dump().splitlines()
            inner = "".join(r[2:-2] for r in rows[3:-3])
            self.assertTrue(inner.strip(), "tab %d is empty" % idx)


if __name__ == "__main__":
    unittest.main()
