"""
Alpha shadows: a shadow darkens what lies under it and keeps the glyphs.
``shadow_style = "solid"`` gives the flat ``shadow``-colored blocks.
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

from console_ui import intro  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import (BOLD, SHADOW_KEEP, Screen,  # noqa: E402
                               resolve_color)

PAL = {"text": "#c86432", "winBg": "#ffffff", "shadow": "#010203"}


def _filled(cols=12, rows=6):
    scr = Screen(cols, rows)
    scr.clear("text", "winBg")
    for y in range(rows):
        scr.text(0, y, "x" * cols, "text", "winBg", BOLD)
    return scr


def _cell(scr, x, y):
    i = scr._i(x, y)
    return scr.ch[i], scr.fg[i], scr.bg[i], scr.at[i]


def _shaded(hex_color):
    return tuple(int(int(hex_color[i:i + 2], 16) * SHADOW_KEEP) for i in (1, 3, 5))


class AlphaShadowTests(unittest.TestCase):
    def test_alpha_is_the_default(self):
        self.assertEqual(Screen(4, 4).shadow_style, "alpha")
        self.assertEqual(App(cols=20, rows=5).shadow_style, "alpha")

    def test_glyphs_and_attributes_stay_and_colors_darken(self):
        scr = _filled()
        scr.shadow(1, 1, 5, 3)
        ch, fg, bg, at = _cell(scr, 6, 2)
        self.assertEqual((ch, at), ("x", BOLD))
        self.assertEqual(resolve_color(PAL, fg), _shaded(PAL["text"]))
        self.assertEqual(resolve_color(PAL, bg), _shaded(PAL["winBg"]))

    def test_covers_the_same_cells_as_a_solid_shadow(self):
        def touched(style):
            scr = _filled()
            before = list(scr.bg)
            scr.shadow_style = style
            scr.shadow(1, 1, 5, 3)
            return [i for i, b in enumerate(scr.bg) if b != before[i]]

        self.assertEqual(touched("alpha"), touched("solid"))
        self.assertTrue(touched("alpha"))

    def test_overlapping_shadows_do_not_stack(self):
        scr = _filled()
        scr.shadow(1, 1, 5, 3)
        once = _cell(scr, 6, 2)
        scr.shadow(1, 1, 5, 3)
        self.assertEqual(_cell(scr, 6, 2), once)

    def test_solid_style_is_the_flat_block(self):
        scr = _filled()
        scr.shadow_style = "solid"
        scr.shadow(1, 1, 5, 3)
        self.assertEqual(_cell(scr, 6, 2), (" ", "shadow", "shadow", 0))

    def test_literal_hex_cells_darken_too(self):
        scr = Screen(8, 4)
        scr.fill(0, 0, 8, 4, "▀", "#804020", "#204080")
        scr.shadow(0, 0, 3, 2)
        _, fg, bg, _ = _cell(scr, 3, 1)
        self.assertEqual(resolve_color(PAL, fg), _shaded("#804020"))
        self.assertEqual(resolve_color(PAL, bg), _shaded("#204080"))

    def test_render_sends_the_darkened_color(self):
        scr = _filled()
        scr.shadow(1, 1, 5, 3)
        scr.color_mode = "truecolor"
        out = scr.render(PAL, full=True)
        self.assertIn("48;2;%d;%d;%d" % _shaded(PAL["winBg"]), out)

    def test_clip_is_honoured(self):
        scr = _filled()
        with scr.clip(0, 0, 4, 6):
            scr.shadow(1, 1, 5, 3)
        self.assertEqual(_cell(scr, 6, 2)[2], "winBg")

    def test_wide_glyph_inside_the_shadow_survives(self):
        scr = _filled()
        scr.text(2, 4, "漢", "text", "winBg")
        scr.shadow(0, 1, 8, 3)
        self.assertEqual((_cell(scr, 2, 4)[0], _cell(scr, 3, 4)[0]), ("漢", ""))
        self.assertNotEqual(_cell(scr, 2, 4)[2], "winBg")

    def test_wide_glyph_cut_by_the_edge_is_blanked(self):
        scr = _filled()
        scr.text(1, 4, "漢", "text", "winBg")      # cells 1|2, shadow from 2
        scr.shadow(0, 1, 8, 3)
        self.assertEqual((_cell(scr, 1, 4)[0], _cell(scr, 2, 4)[0]), (" ", " "))
        self.assertEqual(_cell(scr, 1, 4)[2], "winBg")

    def test_fade_palette_blends_shaded_colors(self):
        scr = _filled()
        scr.shadow(1, 1, 5, 3)
        bg = _cell(scr, 6, 2)[2]
        full = intro.FadePalette(PAL, "#000000", 1.0)
        self.assertEqual(resolve_color(full, bg), _shaded(PAL["winBg"]))
        start = intro.FadePalette(PAL, "#000000", 0.0)
        self.assertEqual(resolve_color(start, bg), (0, 0, 0))

    def test_app_style_switches_the_composed_frame(self):
        app = App(cols=20, rows=8)
        app.overlay = lambda scr: scr.shadow(1, 1, 5, 3)
        app._compose(app.screen)
        i = app.screen._i(6, 2)
        self.assertNotEqual(app.screen.bg[i], "shadow")
        app.shadow_style = "solid"
        app._compose(app.screen)
        self.assertEqual(app.screen.bg[i], "shadow")

    def test_unknown_style_is_rejected(self):
        with self.assertRaises(ValueError):
            App(cols=20, rows=5).shadow_style = "blurry"


if __name__ == "__main__":
    unittest.main()
