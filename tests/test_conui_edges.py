"""Zero-inset windows, including the final ANSI and graphics output."""
import ctypes
import unittest
from unittest.mock import patch

from console_ui import BOLD, UNDERLINE, EDGE_TOP, EDGE_BOTTOM, EDGE_LEFT, EDGE_RIGHT, Screen
from console_ui import keyboard, keyboard_win, vt  # load the platform dispatcher first
from console_ui.screen import resolve_edge_protocol
from console_ui.widgets import Label, Widget
from console_ui.widgets_window import Desk, Window

PAL = {"text": "#ffeecc", "winBg": "#182840", "borderFocus": "#ffffff"}


class EdgeCells(unittest.TestCase):
    def test_perimeter_clipping_and_dirty(self):
        s = Screen(6, 4)
        s.edge_protocol = "ansi"
        s.fill(0, 0, 6, 4, "X", "text", "winBg", BOLD)
        s.render(PAL)
        with s.clip(1, 1, 3, 3):
            s.edges(0, 0, 4, 3)
        self.assertEqual(s.edge_cells(), [(9, EDGE_RIGHT), (13, EDGE_BOTTOM),
                                          (14, EDGE_BOTTOM), (15, EDGE_RIGHT | EDGE_BOTTOM)])
        self.assertTrue(all(a & BOLD for a in s.at))
        self.assertEqual([i for i, d in enumerate(s._dirty) if d], [9, 13, 14, 15])
        s.edges(2, 1, 1, 1)
        self.assertEqual(s.at[8], BOLD | EDGE_TOP | EDGE_BOTTOM | EDGE_LEFT | EDGE_RIGHT)
        s.render(PAL)
        s.edges(2, 1, 1, 1)
        s.edges(-100, 1, 0, 0)
        self.assertFalse(any(s._dirty))
        self.assertEqual(s.ch, ["X"] * 24)

    def test_wire_replays_blank_edges_wide_glyph_and_underline(self):
        for lean, wire in ((False, None), (True, "2.14"), (True, None)):
            with self.subTest(lean=lean, wire=wire):
                s = Screen(24, 3)
                s.edge_protocol = "ansi"
                s.lean, s.wire, s.use_erase, s.use_rep = lean, wire, True, False
                s.text(0, 0, "A", at=BOLD)
                s.text(22, 0, "字")
                s.put(1, 1, "X", at=EDGE_BOTTOM)
                s.put(2, 1, "Y", at=UNDERLINE | EDGE_LEFT)
                s.put(3, 1, "Z", at=EDGE_RIGHT)
                s.edges(0, 0, 24, 3)
                term = vt.PyVt(24, 3)
                term.feed(s.render(PAL).encode())
                def attrs(row):
                    return [term.styles[i][2] for i in term._rows[row][1][:24]]
                self.assertEqual(attrs(0), [BOLD | vt.OVERLINE] + [vt.OVERLINE] * 23)
                self.assertEqual(attrs(1)[1:4], [UNDERLINE, UNDERLINE, 0])
                self.assertEqual(attrs(2), [UNDERLINE] * 24)
                s.clear()
                term.feed(s.render(PAL).encode())
                self.assertFalse(any(any(attrs(y)) for y in range(3)))

    def test_edges_retain_hyperlinks(self):
        s = Screen(6, 2)
        s.hyperlinks = True
        s.text(0, 0, "link")
        s.link(0, 0, 4, "https://example.org")
        s.edges(0, 0, 6, 2)
        self.assertIn("https://example.org", s.render(PAL))

    def test_protocol_selection(self):
        self.assertEqual(resolve_edge_protocol({"TERM": "xterm-kitty"}), "kitty")
        self.assertEqual(resolve_edge_protocol({"TERM": "tmux-256color", "KITTY_WINDOW_ID": "1"}), "ansi")
        self.assertEqual(resolve_edge_protocol({"CONUI_EDGES": "ansi", "TERM": "xterm-kitty"}), "ansi")
        self.assertEqual(resolve_edge_protocol({}), "ansi")

    def test_side_overlays_follow_final_cells_and_cleanup(self):
        s = Screen(9, 5)
        s.edge_protocol, s.plain = "kitty", False
        s.edges(0, 0, 9, 5)
        s.fill(0, 1, 4, 3, "X")
        first = s.render(PAL)
        self.assertEqual(first.count("a=t,f=100"), 3)
        self.assertEqual(sorted(v[0] for v in s._gfx_shown.values()),
                         [(0, 0, 1, 1), (0, 4, 1, 1), (8, 0, 1, 5)])
        self.assertNotIn("_G", s.render(PAL))
        s.clear()
        s.edges(1, 1, 4, 2)
        moved = s.render(PAL)
        self.assertEqual(moved.count("a=d,d=I"), 3)
        self.assertEqual(moved.count("a=t,f=100"), 2)
        s.graphics_enabled = False
        self.assertEqual(s.render(PAL).count("a=d,d=I"), 2)
        s.graphics_enabled = True
        self.assertEqual(s.render(PAL).count("a=t,f=100"), 2)
        self.assertEqual(s.drop_graphics().count("a=d,d=I"), 2)

    def test_console_attributes_preserve_existing_flags(self):
        class Kernel:
            written = []

            def GetStdHandle(self, which):
                return 1

            def GetConsoleScreenBufferInfo(self, handle, info):
                rect = info._obj.srWindow
                rect.Left, rect.Top, rect.Right, rect.Bottom = 2, 5, 5, 7
                return True

            def GetConsoleMode(self, handle, mode):
                mode._obj.value = 0x10
                return True

            def ReadConsoleOutputAttribute(self, handle, attrs, n, coord, count):
                attrs[:] = [0x4007] * n
                count._obj.value = n
                return True

            def WriteConsoleOutputAttribute(self, handle, attrs, n, coord, count):
                self.written.append((coord.X, coord.Y, list(attrs)))
                return True

        s = Screen(4, 3)
        s.edges(0, 0, 4, 3)
        with patch.object(ctypes, "windll", create=True) as dll:
            dll.kernel32 = Kernel()
            keyboard_win.paint_edges(s)
        self.assertEqual(Kernel.written, [(2, 5, [0x4c07, 0x4407, 0x4407, 0x5407]),
                                          (2, 6, [0x4807]), (5, 6, [0x5007]),
                                          (2, 7, [0xc807, 0xc007, 0xc007, 0xd007])])


class WindowEdges(unittest.TestCase):
    def test_geometry_and_spec(self):
        for mode, expected in (("classic", (1, 1, 18, 5)), ("box", (1, 1, 18, 5)),
                               ("rule", (0, 1, 20, 6)), ("edge", (0, 0, 20, 7)),
                               ("none", (0, 0, 20, 7))):
            child = Label(0, 0, "ABC")
            win = Window("k", "Title", child, (0, 0, 20, 7), frame=mode)
            desk = Desk([win], taskbar=False)
            desk.w, desk.h = 20, 7
            s = Screen(20, 7)
            desk.draw(s, PAL, None, True)
            self.assertEqual((child.x, child.y, child.w, child.h), expected)
            self.assertEqual(Widget.from_spec(desk.to_spec()).active().frame, mode)
            self.assertEqual(bool(s.edge_cells()), mode == "edge")
            if mode in ("edge", "none"):
                self.assertEqual(s.ch[:3], list("ABC"))
            if mode in ("rule", "box"):
                self.assertIn("Title", "".join(s.ch[:20]))
        with self.assertRaises(ValueError):
            win.frame = "invalid"

    def test_mouse_corners_and_one_cell(self):
        child = Label(0, 0, "X")
        win = Window("k", "Title", child, (0, 0, 20, 7), frame="edge")
        desk = Desk([win], taskbar=False)
        desk.w, desk.h = 20, 7
        desk.layout()
        with patch.object(child, "on_click") as click:
            for x, y in ((0, 0), (17, 0), (19, 6)):
                desk.on_click(None, x, y)
                click.assert_called_with(None, x, y)
                self.assertEqual(desk._grab[0], "child")
                self.assertTrue(win.open)
        desk.w = desk.h = 1
        s = Screen(1, 1)
        desk.draw(s, PAL, None, True)
        self.assertEqual(s.ch, ["X"])
        self.assertEqual(s.at[0] & 0x3c00, 0x3c00)
