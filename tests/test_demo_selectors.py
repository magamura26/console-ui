"""
The Selectors page (demo/features/selectors.py): every selection widget
feeds the one sentence at the bottom (the ones without callbacks through
tick), the fuzzy search filters and marks the image list, the tree reads a
branch only when it opens, and the selections survive a remount.
Headless: nothing reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from demo.features import selectors  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402


class FuzzyTests(unittest.TestCase):
    def test_letters_in_order_with_gaps(self):
        self.assertEqual(selectors.fuzzy("pgs", "postgres"), [0, 4, 7])
        self.assertEqual(selectors.fuzzy("PG", "postgres"), [0, 4])
        self.assertIsNone(selectors.fuzzy("gp", "postgres"))
        self.assertEqual(selectors.fuzzy("", "nginx"), [])


class SelectorsTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="selectors")
        self.page = self.app.pm.current
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def sentence(self):
        self.app.on_tick()
        return self.page.sentence.plain()

    def keys(self, key, *keys):
        self.assertTrue(focus_on(self.app, self.page.w[key]), key)
        for k in keys:
            self.app._dispatch(k)

    def test_the_first_sentence(self):
        text = self.sentence()
        self.assertTrue(text.startswith("One L server in Frankfurt running Debian 12 with "
                                        "postgres, billed monthly."), text)
        self.assertIn("Add-ons: Backups and Monitoring.", text)
        self.assertIn("IPv6 on, auto-renew off.", text)
        self.assertIn("subnet public (10.0.1.0/24)", text)
        self.assertIn("open ports 22/tcp, 443/tcp.", text)
        self.assertIsNotNone(check.frame(self.app).find("One L server in Frankfurt"))

    def test_every_selector_feeds_the_sentence(self):
        w = self.page.w
        self.keys("size", "LEFT", "LEFT")                       # Segmented
        self.assertIn("One S server", self.sentence())
        self.keys("region", "DOWN", "DOWN")                     # RadioGroup, polled
        self.assertIn("in Tokyo", self.sentence())
        w["system"].sel = 3                                     # what the popup sets
        self.assertIn("running FreeBSD 14", self.sentence())
        self.keys("ipv6", " ")                                  # Checkbox, polled
        self.assertIn("IPv6 off", self.sentence())
        self.keys("renew", " ")                                 # Toggle, polled
        self.assertIn("auto-renew on", self.sentence())
        self.keys("billing", "DOWN")                            # ListBox
        self.assertIn("billed yearly", self.sentence())
        self.keys("addons", "DOWN", "DOWN", " ")                # CheckList
        self.assertIn("Backups and Monitoring and Static IP", self.sentence())
        self.keys("ports", "DOWN", " ")                         # CheckTable
        self.assertIn("22/tcp, 80/tcp, 443/tcp", self.sentence())

    def test_the_fuzzy_search_filters_and_marks(self):
        self.keys("query", "g", "f", "n")
        box = self.page.w["image"]
        self.assertEqual(box.items, ["grafana"])
        self.assertIn("with grafana,", self.sentence())
        marked = [text for text, role in self.page.render_image("grafana") if role]
        self.assertEqual(marked, ["g", "f", "n"])
        self.keys("query", "BACKSPACE", "BACKSPACE", "BACKSPACE", "p", "g", "s")
        self.assertEqual(box.items[0], "postgres")
        self.keys("query", "z", "z", "z")
        self.assertEqual(box.items, [])
        self.assertIn("with no image,", self.sentence())

    def test_the_tree_reads_a_branch_when_it_opens(self):
        tree = self.page.w["subnet"]
        read = self.page.loaded
        self.assertEqual(read, 1)                               # vpc-main, opened at start
        self.keys("subnet", "RIGHT")                            # open "public"
        self.assertEqual(self.page.loaded, read + 1)
        self.keys("subnet", "DOWN")
        self.assertEqual(tree.selected().name, "web-1")
        self.assertIn("host web-1 (10.0.1.10) in subnet public", self.sentence())
        self.assertIsNotNone(check.frame(self.app).find("2 branches read"))
        self.keys("subnet", "LEFT", "LEFT", "RIGHT")            # close, reopen: cached
        self.assertEqual(self.page.loaded, read + 1)

    def test_selections_survive_a_remount(self):
        self.keys("size", "RIGHT")
        self.keys("region", "UP")
        self.keys("renew", " ")
        self.keys("query", "r", "e")
        self.keys("subnet", "DOWN", "DOWN")
        before = self.sentence()
        self.app.pm.refresh()
        page = self.app.pm.current
        self.assertIs(page, self.page)
        self.assertEqual(self.sentence(), before)
        self.assertEqual(page.w["query"].value, "re")
        self.assertTrue(page.w["renew"].on)


if __name__ == "__main__":
    unittest.main()
