"""
widgets_layout.ScrollView: children in content coordinates, a scratch
Screen blitted into the viewport, scrollbar / wheel / PgUp-PgDn scrolling,
mouse routing offset by scroll_y, focus chase.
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
from console_ui.widgets_layout import ScrollView  # noqa: E402


class FlatApp:
    """A host with a flattened focus ring, like the real App."""

    def __init__(self, ring):
        self.ring = list(ring)
        self.focus_idx = 0

    def _focus_ring(self):
        return self.ring

    def focused(self):
        return self.ring[self.focus_idx] if self.ring else None


class FakeApp:
    def focused(self):
        return None


def row_text(scr, x, y, w):
    return "".join(scr.ch[scr._i(x + k, y)] for k in range(w))


def build():
    labels = [W.Label(0, i * 2, "row %02d" % i) for i in range(10)]   # rows 0..18
    btn = W.Button(0, 20, "&Go")                                          # row 20
    sv = ScrollView(2, 1, 20, 8, children=labels + [btn])                # 6 content rows
    return sv, labels, btn


class TestGeometry(unittest.TestCase):
    def test_content_height_and_clamp(self):
        sv, _labels, _btn = build()
        self.assertEqual(sv.viewport(), (18, 6))
        self.assertEqual(sv.content_height(), 21)
        self.assertEqual(sv.max_scroll(), 15)
        sv.scroll_y = 99
        sv.draw(Screen(40, 12), None, FakeApp(), False)
        self.assertEqual(sv.scroll_y, 15)
        empty = ScrollView(0, 0, 10, 5)
        self.assertEqual(empty.content_height(), 3)
        self.assertEqual(empty.max_scroll(), 0)
        empty.draw(Screen(40, 12), None, FakeApp(), False)

    def test_spec_round_trip(self):
        sv, _l, _b = build()
        sv.scroll_y = 4
        d = sv.to_spec()
        self.assertEqual(d["scroll_y"], 4)
        self.assertEqual(len(d["children"]), 11)
        back = W.Widget.from_spec(d)
        self.assertIsInstance(back, ScrollView)
        self.assertEqual((back.scroll_y, len(back.body)), (4, 11))


class TestDraw(unittest.TestCase):
    def test_blit_shows_the_window_from_scroll_y(self):
        sv, _l, _b = build()
        scr = Screen(40, 12)
        sv.draw(scr, None, FakeApp(), False)
        self.assertEqual(row_text(scr, 3, 2, 6), "row 00")
        self.assertEqual(row_text(scr, 3, 4, 6), "row 01")
        self.assertEqual(scr.ch[scr._i(2, 1)], "┌")
        self.assertEqual(scr.ch[scr._i(21, 1)], "▲")       # scrollbar on the frame
        sv.scroll_y = 16                                     # clamped to 15
        sv.draw(scr, None, FakeApp(), False)
        self.assertEqual(sv.scroll_y, 15)
        self.assertEqual(row_text(scr, 3, 2, 6), "      ")   # content row 15
        self.assertEqual(row_text(scr, 3, 3, 6), "row 08")
        self.assertEqual(row_text(scr, 3, 5, 6), "row 09")
        self.assertEqual(row_text(scr, 3, 7, 6), "  Go  ")
        self.assertEqual(scr.ch[scr._i(2, 8)], "└")          # nothing past the frame
        # the scratch background is the window colour, not Screen's default
        self.assertEqual(scr.bg[scr._i(10, 3)], "winBg")

    def test_dirty_cells_are_flagged_outside_frame_mode(self):
        sv, _l, _b = build()
        scr = Screen(40, 12)
        sv.draw(scr, None, FakeApp(), False)
        scr._dirty = bytearray(len(scr.ch))
        sv.scroll_y = 2
        sv.draw(scr, None, FakeApp(), False)
        self.assertEqual(scr._dirty[scr._i(3, 2)], 1)
        self.assertEqual(scr._dirty[scr._i(30, 2)], 0)

    def test_cursor_is_translated(self):
        ti = W.TextInput(0, 10, 10, value="ab")
        sv = ScrollView(0, 0, 14, 5, children=[ti])
        app = FlatApp([ti])
        scr = Screen(40, 10)
        scr.cursor = None
        sv.draw(scr, None, app, False)
        # focused child at content row 10 is chased into the 3-row viewport
        self.assertEqual(sv.scroll_y, 8)
        self.assertEqual(scr.cursor, (1 + 1 + 2, 1 + 2))


class TestScrolling(unittest.TestCase):
    def test_wheel_and_keys(self):
        sv, _l, _b = build()
        app = FakeApp()
        self.assertTrue(sv.on_wheel(1, app))
        self.assertEqual(sv.scroll_y, 3)
        sv.on_wheel(-1, app)
        self.assertEqual(sv.scroll_y, 0)
        self.assertTrue(sv.on_key("PGDN", app))
        self.assertEqual(sv.scroll_y, 6)
        sv.on_key("PGDN", app)
        sv.on_key("PGDN", app)
        self.assertEqual(sv.scroll_y, 15)
        sv.on_key("PGUP", app)
        self.assertEqual(sv.scroll_y, 9)

    def test_scrollbar_click_and_drag(self):
        sv, _l, _b = build()
        app = FakeApp()
        sv.draw(Screen(40, 12), None, app, False)
        sx = sv.w - 1
        sv.on_click(app, sx, sv.h - 2)            # trough below the thumb
        self.assertEqual(sv.scroll_y, 6)
        sv.on_click(app, sx, 0)                   # ▲
        self.assertEqual(sv.scroll_y, 5)
        sv.scroll_y = 0
        sv.on_click(app, sx, 1)                   # thumb
        sv.on_drag(app, sx, sv.h - 2)
        self.assertEqual(sv.scroll_y, 15)
        sv.on_release(app, sx, sv.h - 2)
        self.assertIsNone(sv._sb_drag)

    def test_focus_chase(self):
        sv, labels, btn = build()
        app = FlatApp(labels + [btn])
        scr = Screen(40, 12)
        sv.draw(scr, None, app, False)
        self.assertEqual(sv.scroll_y, 0)
        app.focus_idx = len(labels)               # the button at content row 20
        sv.draw(scr, None, app, False)
        self.assertEqual(sv.scroll_y, 15)
        self.assertEqual(row_text(scr, 3, 7, 6), "► Go ◄")   # focused, visible
        app.focus_idx = 0
        sv.draw(scr, None, app, False)
        self.assertEqual(sv.scroll_y, 0)
        self.assertEqual(sv.children(), tuple(labels + [btn]))


class TestMouseRouting(unittest.TestCase):
    def test_clicks_offset_by_scroll_y(self):
        hits = []
        sv, _l, btn = build()
        btn.on_activate = lambda a: hits.append("go")
        cb = W.Checkbox(4, 21, "c")
        sv.body.append(cb)
        app = FlatApp(sv.body)
        sv.scroll_y = 16                          # button on viewport row 4
        sv.on_click(app, 1 + 1, 1 + 4)
        self.assertEqual(hits, ["go"])
        self.assertIs(app.focused(), btn)
        sv.on_click(app, 1 + 5, 1 + 5)            # checkbox at content (4, 21)
        self.assertTrue(cb.checked)
        sv.on_click(app, 0, 3)                    # frame: nothing
        self.assertIsNone(sv._mouse_child)
        sv.on_click(app, 5, 1 + 1)                # blank content row 17
        self.assertEqual(hits, ["go"])

    def test_drag_and_release_reach_the_pressed_child(self):
        sl = W.Slider(0, 30, 50, w=16)
        sv = ScrollView(0, 0, 20, 6, children=[sl])
        app = FlatApp([sl])
        sv.scroll_y = 30
        sv.on_click(app, 1 + 0, 1)
        self.assertEqual(sl.value, 0)
        sv.on_drag(app, 1 + 9, 1)
        self.assertEqual(sl.value, 100)
        sv.on_release(app, 1 + 9, 1)
        self.assertIsNone(sv._mouse_child)


if __name__ == "__main__":
    unittest.main()
