"""
Scrollbar clicks / thumb drags and the shared ``_nav`` helper.

Drives the widgets headlessly (draw / on_click / on_drag / on_key) against a
tiny FakeApp; imports only console_ui.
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
from console_ui import widgets_input as WI  # noqa: E402
from console_ui.widgets import _nav, scrollbar_hit, scrollbar_thumb  # noqa: E402


class FakeApp:
    zebra = True
    palette = None

    def focused(self):
        return None


def _cols():
    return [{"title": "A", "w": 6}, {"title": "B", "w": 6}]


def _rows(n=40):
    return [[i, "r%d" % i] for i in range(n)]


class TestNav(unittest.TestCase):
    def test_clamps(self):
        self.assertEqual(_nav("DOWN", 0, 5, 3), 1)
        self.assertEqual(_nav("DOWN", 4, 5, 3), 4)
        self.assertEqual(_nav("UP", 0, 5, 3), 0)
        self.assertEqual(_nav("HOME", 3, 5, 3), 0)
        self.assertEqual(_nav("END", 0, 5, 3), 4)
        self.assertEqual(_nav("PGDN", 0, 5, 3), 3)
        self.assertEqual(_nav("PGUP", 4, 5, 3), 1)
        self.assertIsNone(_nav("x", 0, 5, 3))

    def test_empty_model_stays_at_zero(self):
        for k in ("DOWN", "UP", "HOME", "END", "PGDN", "PGUP"):
            self.assertEqual(_nav(k, 0, 0, 3), 0)

    def test_table_gains_paging_keys(self):
        t = W.Table(0, 0, _cols(), _rows(), w=20, h=8)
        app = FakeApp()
        self.assertTrue(t.on_key("END", app))
        self.assertEqual(t.sel, 39)
        self.assertTrue(t.on_key("PGUP", app))
        self.assertEqual(t.sel, 39 - t._vis())
        self.assertTrue(t.on_key("HOME", app))
        self.assertEqual(t.sel, 0)
        self.assertTrue(t.on_key("PGDN", app))
        self.assertEqual(t.sel, t._vis())
        self.assertFalse(t.on_key("ENTER", app))     # no on_activate on Table

    def test_datatable_reuses_table_handlers(self):
        seen = []
        dt = W.DataTable(0, 0, _cols(), _rows(), w=20, h=8,
                         on_select=lambda i, a: seen.append(i),
                         on_activate=lambda i, a: seen.append(("act", i)))
        app = FakeApp()
        dt.on_key("DOWN", app)
        dt.on_key("ENTER", app)
        dt.on_click(app, 2, 3)
        dt.on_wheel(1, app)
        self.assertEqual(seen, [1, ("act", 1), 0, 1])
        self.assertIs(W.DataTable.on_click, W.Table.on_click)
        self.assertIs(W.DataTable.on_wheel, W.Table.on_wheel)
        self.assertIs(W.DataTable.on_drag, W.Table.on_drag)


class TestScrollbarGeometry(unittest.TestCase):
    def test_thumb_matches_drawn_cells(self):
        scr = Screen(10, 20)
        W.draw_scrollbar(scr, 3, 2, 12, 100, 10, 45)
        track, th, ty = scrollbar_thumb(12, 100, 10, 45)
        col = [scr.ch[scr._i(3, 2 + 1 + r)] for r in range(track)]
        self.assertEqual(col.count("█"), th)
        self.assertEqual(col.index("█"), ty)

    def test_hit_regions(self):
        # 12-row bar: arrows at rows 0 and 11, track rows 1..10
        _, th, ty = scrollbar_thumb(12, 100, 10, 45)
        sy = 5
        self.assertEqual(scrollbar_hit(7, sy, 7, sy, 12, 100, 10, 45), "up")
        self.assertEqual(scrollbar_hit(7, sy + 11, 7, sy, 12, 100, 10, 45), "down")
        self.assertEqual(scrollbar_hit(7, sy + 1, 7, sy, 12, 100, 10, 45), "pgup")
        self.assertEqual(scrollbar_hit(7, sy + 1 + ty, 7, sy, 12, 100, 10, 45), "thumb")
        self.assertEqual(scrollbar_hit(7, sy + 10, 7, sy, 12, 100, 10, 45), "pgdn")
        self.assertIsNone(scrollbar_hit(6, sy + 3, 7, sy, 12, 100, 10, 45))
        self.assertIsNone(scrollbar_hit(7, sy + 12, 7, sy, 12, 100, 10, 45))


class TestScrollbarClicks(unittest.TestCase):
    """Every list-like widget: a click on its scrollbar column pages the
    view without selecting a row or firing on_select."""

    def _check(self, w, total, vis, span, on_select_log=None):
        app = FakeApp()
        scr = Screen(120, 60)
        w.draw(scr, None, app, True)
        sx, sy, sh = span
        lx = sx - w.x
        # below the thumb (thumb starts at the top while top == 0)
        _, th, _ = scrollbar_thumb(sh, total, vis, 0)
        w.on_click(app, lx, sy - w.y + 1 + th)
        self.assertEqual(w.top, vis, type(w).__name__)
        # the ▲ arrow steps one row back
        w.on_click(app, lx, sy - w.y)
        self.assertEqual(w.top, vis - 1)
        # the ▼ arrow forward again
        w.on_click(app, lx, sy - w.y + sh - 1)
        self.assertEqual(w.top, vis)
        # above the thumb pages up, clamped at 0
        w.on_click(app, lx, sy - w.y + 1)
        self.assertEqual(w.top, 0)
        if on_select_log is not None:
            self.assertEqual(on_select_log, [])
        # a thumb press + drag to the bottom of the track scrolls to the end
        w.on_click(app, lx, sy - w.y + 1)
        self.assertIsNotNone(w._sb_drag)
        w.on_drag(app, lx, sy - w.y + sh - 2)
        self.assertEqual(w.top, total - vis)
        w.on_release(app, lx, sy - w.y + sh - 2)
        self.assertIsNone(w._sb_drag)
        if on_select_log is not None:
            self.assertEqual(on_select_log, [])
        w.draw(scr, None, app, True)       # the draw must not undo the scroll
        self.assertEqual(w.top, total - vis)

    def test_listbox(self):
        log = []
        lb = W.ListBox(2, 2, ["i%d" % i for i in range(40)], w=20, h=12,
                       on_select=lambda i, a: log.append(i))
        self._check(lb, 40, lb._vis(), lb.scrollbar_span(), log)

    def test_table_and_datatable(self):
        for cls in (W.Table, W.DataTable):
            t = cls(2, 2, _cols(), _rows(), w=24, h=12)
            log = []
            t.on_select = lambda i, a: log.append(i)
            self._check(t, 40, t._vis(), t._scroll_span(), log)

    def test_tree(self):
        log = []
        tr = WD.Tree(2, 2, 30, 10, roots=["n%d" % i for i in range(40)],
                     on_select=lambda n, a: log.append(n))
        self._check(tr, 40, tr._vis(), tr.scrollbar_span(), log)

    def test_checklist(self):
        cl = WI.CheckList(2, 2, ["i%d" % i for i in range(40)], w=20, h=12)
        self._check(cl, 40, cl._vis(), cl.scrollbar_span())
        self.assertEqual(cl.checked, set())

    def test_propertygrid(self):
        log = []
        pg = WD.PropertyGrid(2, 2, 40, 10,
                             [("k%d" % i, i, "bool") for i in range(40)],
                             on_change=lambda *a: log.append(a))
        self._check(pg, 40, pg.h, pg.scrollbar_span())
        self.assertEqual(log, [])            # no row was activated

    def test_hexview(self):
        hv = WD.HexView(2, 2, 40, 10, bytes(range(256)) * 2)
        self._check(hv, hv.total_rows(), hv._vis(), hv.scrollbar_span())

    def test_thumb_click_alone_does_nothing(self):
        lb = W.ListBox(0, 0, ["i%d" % i for i in range(40)], w=20, h=12)
        app = FakeApp()
        lb.on_click(app, 19, 1)              # thumb sits at the top of the track
        self.assertEqual((lb.top, lb.sel), (0, 0))
        lb.on_drag(app, 19, 1)
        self.assertEqual(lb.top, 0)

    def test_row_click_still_selects(self):
        log = []
        lb = W.ListBox(0, 0, ["a", "b", "c"], w=20, h=6,
                       on_select=lambda i, a: log.append(i))
        lb.on_click(FakeApp(), 3, 2)
        self.assertEqual((lb.sel, log), (1, [1]))


class TestFramelessViewsHonourFrame(unittest.TestCase):
    """Tree / PropertyGrid / HexView take their geometry from
    Widget.frame_inset()/scrollbar_span(): frameless by default, boxed on
    request."""

    def _draw(self, w):
        scr = Screen(60, 20)
        w.draw(scr, None, FakeApp(), True)
        return scr

    def test_default_is_frameless(self):
        for w in (WD.Tree(0, 0, 20, 5, roots=["a"]),
                  WD.PropertyGrid(0, 0, 20, 5, [("k", 1, "int")]),
                  WD.HexView(0, 0, 30, 5, b"abc")):
            self.assertEqual(w.frame, "none")
            self.assertEqual(w.frame_inset(), (0, 0, w.w, w.h))

    def test_box_frame_insets_the_content(self):
        tr = WD.Tree(0, 0, 20, 5, roots=["alpha", "beta"])
        tr.frame = "box"
        scr = self._draw(tr)
        self.assertEqual(scr.ch[scr._i(0, 0)], "┌")
        self.assertEqual("".join(scr.ch[scr._i(1 + k, 1)] for k in range(7)), "▸ alpha")
        self.assertIn(scr.ch[scr._i(19, 1)], "░▓")      # scrollbar in the border column
        tr.on_click(FakeApp(), 3, 2)                       # row 1 inside the box
        self.assertEqual(tr.sel, 1)
        hv = WD.HexView(0, 0, 40, 5, bytes(range(64)))
        hv.frame = "box"
        self.assertEqual(hv.per_row(), (40 - 2 - 1 - 13) // 4)
        scr = self._draw(hv)
        self.assertEqual("".join(scr.ch[scr._i(1 + k, 1)] for k in range(8)), "00000000")
        pg = WD.PropertyGrid(0, 0, 30, 5, [("key", "v", "text")])
        pg.frame = "rule"
        scr = self._draw(pg)
        self.assertEqual(pg._vis(), 4)
        self.assertEqual("".join(scr.ch[scr._i(k, 1)] for k in range(3)), "key")


if __name__ == "__main__":
    unittest.main()
