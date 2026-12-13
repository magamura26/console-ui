"""
The Containers page (demo/features/containers.py): the tab strip takes
every position, the nested split panes resize by drag and remember their
ratios, the scroll view scrolls and follows the focus, the accordion keeps
one section open, and the alignment matrix puts each chip where its two
settings say. Headless: nothing reaches a terminal.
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
from demo.features import containers  # noqa: E402
from demo.kit.widgets import focus as focus_on  # noqa: E402


class ContainersTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self.app = demo.build(100, 30, static=True, page="containers")
        self.page = self.app.pm.current
        check.frame(self.app)

    def tearDown(self):
        i18n.reset()

    def frame(self):
        return check.frame(self.app)

    def test_four_tabs(self):
        self.assertIsInstance(self.page, containers.ContainersPage)
        self.assertEqual(len(self.page.tabs.pages), 4)
        for i in range(4):
            self.page.tabs.select(i, self.app)
            self.assertEqual(check.bounds_problems(self.app), [])
            self.frame()
            self.assertEqual(check.bounds_problems(self.app), [])

    def test_the_strip_takes_every_position_and_keeps_it(self):
        tabs = self.page.tabs
        tabs.select(2, self.app)
        self.frame()
        for i, value in enumerate(containers.POSITIONS):
            with self.subTest(position=value):
                self.page.position.select(i, self.app)
                self.assertEqual(tabs.position, value)
                frame = self.frame()
                row = tabs.y + tabs.h - 1 if value == "bottom" else tabs.y
                self.assertEqual(tabs.strip_y(), row)
                self.assertIn("Frames", frame.row(row))
        self.page.position.select(1, self.app)
        self.app.pm.refresh()
        self.assertEqual(self.page.tabs.position, "bottom")
        self.assertEqual(self.page.tabs.sel, 2)

    def test_dragging_the_outer_divider_moves_all_three_panes(self):
        outer, inner = self.page.outer, self.page.inner
        nav, editor, console = self.page.panes
        before = (nav.w, editor.w, console.w)
        d = outer._div
        outer.on_click(self.app, d, 3)                 # press on the divider
        outer.on_drag(self.app, d + 10, 3)
        outer.on_release(self.app, d + 10, 3)
        self.frame()
        self.assertEqual(nav.w, before[0] + 10)
        self.assertEqual(editor.w, before[1] - 10)     # the nested pane followed
        self.assertEqual(console.w, editor.w)
        self.app.on_tick()
        self.assertAlmostEqual(self.page.state["split_a"], round(outer.ratio, 3))
        self.assertIn("%d×%d" % (nav.w, nav.h), nav.title)
        # the inner divider too, and both survive a remount
        d = inner._div
        inner.on_click(self.app, 3, d)
        inner.on_drag(self.app, 3, d - 4)
        inner.on_release(self.app, 3, d - 4)
        self.app.on_tick()
        a, b = self.page.state["split_a"], self.page.state["split_b"]
        self.app.pm.refresh()
        self.assertAlmostEqual(self.page.outer.ratio, a, places=2)
        self.assertAlmostEqual(self.page.inner.ratio, b, places=2)

    def test_the_scroll_view_scrolls_and_follows_the_focus(self):
        self.page.tabs.select(1, self.app)
        self.frame()
        view = self.page.scroll
        self.assertEqual(view.top, 0)
        self.assertGreater(view.content_height(), view.viewport()[1])
        view.on_wheel(1, self.app)
        self.app.on_tick()
        self.assertEqual(view.top, 3)
        self.assertIn("4", self.page.scroll_note.spans[0][0])
        last_row = view.body[0].body[-1]
        box = last_row.body[0]
        self.assertTrue(focus_on(self.app, box))
        self.frame()
        self.assertEqual(view.top, view.max_scroll())  # chased to the last row
        self.app.on_tick()
        self.assertEqual(self.page.state["scroll"], view.top)

    def test_the_accordion_keeps_one_section_open(self):
        self.page.tabs.select(1, self.app)
        self.frame()
        folds = {f.key: f for f in self.page.folds}
        self.assertTrue(folds["general"].open)
        folds["network"].on_key("ENTER", self.app)
        self.assertTrue(folds["network"].open)
        self.assertEqual([k for k, f in folds.items() if f.open], ["network"])
        self.assertEqual(self.page.state["fold"], "network")
        frame = self.frame()
        self.assertIsNotNone(frame.find("cm01.internal"))
        folds["network"].on_key("ENTER", self.app)
        self.assertEqual([k for k, f in folds.items() if f.open], [])
        self.app.pm.refresh()
        self.assertEqual([f.key for f in self.page.folds if f.open], [])

    def test_the_alignment_matrix(self):
        self.page.tabs.select(3, self.app)
        self.frame()
        grid = self.page.tabs.pages[3][1][0]
        matrix = grid.body[3]
        boxes = list(matrix.children())
        self.assertEqual(len(boxes), 9)
        for box in boxes:
            v, h = box.justify, box.align
            chip = box.children()[0]
            ix, iy, iw, ih = box.inner_rect()
            want_x = {"start": ix, "center": ix + (iw - chip.w) // 2, "end": ix + iw - chip.w}[h]
            want_y = {"start": iy, "center": iy + (ih - chip.h) // 2, "end": iy + ih - chip.h}[v]
            with self.subTest(justify=v, align=h):
                self.assertEqual((chip.x, chip.y), (want_x, want_y))
        self.assertEqual({(b.justify, b.align) for b in boxes},
                         {(v, h) for v in containers.ALIGNS for h in containers.ALIGNS})


if __name__ == "__main__":
    unittest.main()
