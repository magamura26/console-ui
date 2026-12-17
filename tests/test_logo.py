"""
The product logos (``console_ui.logo``) and the About box that shows them.

The packing is compared with the cells of the owner's logo archive for
ConsoleUI and CONVU at 16 pixels (written out below as data: glyphs, then
one palette letter a cell for the foreground and the background). Every
logo loads at every size with rows of the right width; ``fit`` picks the
largest size for a space; the ``Logo`` widget paints its cells into a real
frame through the test harness and takes no focus; a logo or size that is
not there raises.

The About box (``App.about``) shows ``LOGO`` left of ``about_lines()``: 32
pixels on a screen of 100 x 30 cells or more, 16 below that, none when the
box would not fit; Enter and Esc close it. ``message_box`` paints what it
always painted. Headless: nothing reaches a terminal.
"""
import inspect
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs, keyboard, logo  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402

#: Palette letters of the expected cells below.
COLOUR = {".": "#070807", "L": "#D6FF3C", "M": "#7EE0C6", "T": "#FFC34D",
          "V": "#7FD0FF", "W": "#ECE7D8"}

#: ConsoleUI/ConsoleUI-16x16-pixels.json of the logo archive.
CONSOLEUI_16 = (
    ("     ▄▄     ▄▄  ", "WWWWWLLWWWWWLLWW", "................"),
    ("     ███▄▄▄███  ", "WWWWWLLLLLLLLLWW", "................"),
    ("    ▄█▀████▀██▄ ", "WWWWLLLLLLLLLLLW", "................"),
    (" ▄▄ ██▄████▄███ ", "WLLWLLLLLLLLLLLW", "................"),
    (" █▀ █ ▄       █ ", "WLLWLWLWWWWWWWLW", "................"),
    (" █▄ █ ▄▀ ▄▄▄  █ ", "WLLWLWLLWLLLWWLW", "................"),
    ("  ▀▀▀▄▄▄▄▄▄▄▄▄▀ ", "WWLLLLLLLLLLLLLW", "................"),
    ("     ▀▀  ▀▀ ▀▀  ", "WWWWWLLWWLLWLLWW", "................"),
)

#: CONVU/CONVU-16x16-pixels.json of the logo archive (row 6 holds cells of
#: two colours: ivory over blue).
CONVU_16 = (
    ("     ▄▄     ▄▄  ", "WWWWWVVWWWWWVVWW", "................"),
    ("     ███▄▄▄███  ", "WWWWWVVVVVVVVVWW", "................"),
    ("    ▄█▀████▀██▄ ", "WWWWVVVVVVVVVVVW", "................"),
    (" ▄▄ ██▄████▄███ ", "WVVWVVVVVVVVVVVW", "................"),
    (" █▀ █ ▀▀▀▀▀▀  █ ", "WVVWVWWWWWWWWWVW", "................"),
    (" █▄ █ ▀▀▀▀▀   █ ", "WVVWVWWWWWWWWWVW", "................"),
    ("  ▀▀▀▄▀▀▀▄▄▄▄▄▀ ", "WWVVVVWWWVVVVVVW", "......VVV......."),
    ("     ▀▀  ▀▀ ▀▀  ", "WWWWWVVWWVVWVVWW", "................"),
)


def expected(rows):
    return [[(g, COLOUR[f], COLOUR[b]) for g, f, b in zip(*row)] for row in rows]


def find_logo(scr, name, size):
    """``(x, y)`` where the whole logo ``name`` at ``size`` is on ``scr``
    (a ``Screen`` or a ``testing.Frame``), else None."""
    want = logo.cells(name, size)
    cell = scr.cell if hasattr(scr, "cell") else (
        lambda x, y: (scr.ch[scr._i(x, y)], scr.fg[scr._i(x, y)], scr.bg[scr._i(x, y)]))
    first = want[0]
    for y in range(scr.rows - len(want) + 1):
        for x in range(scr.cols - size + 1):
            if any(tuple(cell(x + c, y)[:3]) != first[c] for c in range(size)):
                continue
            if all(tuple(cell(x + c, y + r)[:3]) == want[r][c]
                   for r in range(1, len(want)) for c in range(size)):
                return x, y
    return None


def any_logo(scr):
    """The first ``(name, size)`` of any logo on ``scr``, else None."""
    for name in logo.names():
        for size in logo.sizes(name):
            if size <= scr.cols and find_logo(scr, name, size):
                return name, size
    return None


def open_box(app, fn, keys):
    """Run the modal ``fn`` with ``keys``; returns ``(screen painted with
    the box as first shown, repaints)``. A read after the last key fails:
    the box must have closed on its own."""
    shots = []
    pending = list(keys)

    def repaint():
        scr = Screen(app.cols, app.rows)
        scr.clear()
        if app.overlay is not None:
            app.overlay(scr)
        shots.append(scr)

    def pump(*a, **k):
        if not pending:
            raise AssertionError("the box is still open after %r" % (keys,))
        return [pending.pop(0)]

    orig_repaint, orig_pump = app.repaint, keyboard.pump_input
    app.repaint, keyboard.pump_input = repaint, pump
    try:
        fn()
    finally:
        app.repaint, keyboard.pump_input = orig_repaint, orig_pump
    return shots[0], len(shots)


def text(scr):
    return "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                     for y in range(scr.rows))


# --------------------------------------------------------------------------- #
class DataTests(unittest.TestCase):
    def test_packing_equals_the_archive(self):
        self.assertEqual(logo.cells("ConsoleUI", 16), expected(CONSOLEUI_16))
        self.assertEqual(logo.cells("CONVU", 16), expected(CONVU_16))

    def test_names_and_sizes(self):
        self.assertEqual(logo.names(), ["ConsoleUI", "CONMUX", "CONTHEME", "CONVU"])
        for name in logo.names():
            self.assertEqual(logo.sizes(name), [16, 32, 64])

    def test_every_logo_loads_with_rows_of_the_right_width(self):
        glyphs = {" ", "█", "▀", "▄"}
        colours = set(logo.PALETTE.values())
        for name in logo.names():
            for size in logo.sizes(name):
                with self.subTest(name=name, size=size):
                    rows = logo.cells(name, size)
                    self.assertEqual(len(rows), size // 2)
                    for row in rows:
                        self.assertEqual(len(row), size)
                        for g, fg, bg in row:
                            self.assertIn(g, glyphs)
                            self.assertIn(fg, colours)
                            self.assertIn(bg, colours)

    def test_a_size_may_be_given_as_text(self):
        self.assertIs(logo.cells("CONMUX", "32"), logo.cells("CONMUX", 32))

    def test_fit(self):
        self.assertEqual(logo.fit("ConsoleUI", 16, 8), 16)
        self.assertEqual(logo.fit("ConsoleUI", 40, 15), 16)
        self.assertEqual(logo.fit("ConsoleUI", 40, 16), 32)
        self.assertEqual(logo.fit("ConsoleUI", 200, 60), 64)
        self.assertIsNone(logo.fit("ConsoleUI", 15, 8))
        self.assertIsNone(logo.fit("ConsoleUI", 16, 7))

    def test_errors(self):
        with self.assertRaises(KeyError) as cm:
            logo.cells("conmux", 16)
        self.assertIn("CONMUX", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            logo.cells("CONVU", 128)
        self.assertIn("16, 32, 64", str(cm.exception))
        with self.assertRaises(ValueError):
            logo.cells("CONVU", "big")
        with self.assertRaises(KeyError):
            logo.sizes("nope")
        with self.assertRaises(KeyError):
            logo.fit("nope", 80, 24)
        with self.assertRaises(KeyError):
            logo.Logo(0, 0, "nope")
        with self.assertRaises(ValueError):
            logo.Logo(0, 0, "CONVU", 20)


class WidgetTests(unittest.TestCase):
    def test_the_widget_paints_its_cells(self):
        app = App(cols=40, rows=12)
        mark = app.add(logo.Logo(3, 2, "CONVU"))
        self.assertEqual((mark.w, mark.h), (16, 8))
        self.assertFalse(mark.focusable)
        self.assertNotIn(mark, app.focus_list)
        frame = Harness(app, size=(40, 12)).frame()
        self.assertEqual(find_logo(frame, "CONVU", 16), (3, 2))
        self.assertEqual(frame.cell(3 + 6, 2 + 6)[:3], ("▀", COLOUR["W"], COLOUR["V"]))

    def test_the_widget_at_32_pixels(self):
        app = App(cols=40, rows=20)
        app.add(logo.Logo(1, 1, "CONTHEME", size=32))
        frame = Harness(app, size=(40, 20)).frame()
        self.assertEqual(find_logo(frame, "CONTHEME", 32), (1, 1))


class AboutBoxTests(unittest.TestCase):
    def test_a_large_screen_shows_the_32_pixel_logo(self):
        app = App(cols=120, rows=36, system_menu=True)
        self.assertEqual(app.LOGO, "ConsoleUI")
        scr, _ = open_box(app, app.about, ["ENTER"])
        at = find_logo(scr, "ConsoleUI", 32)
        self.assertIsNotNone(at)
        import console_ui
        line = "console_ui v%s" % console_ui.__version__
        self.assertIn(line, text(scr))
        row = [y for y in range(scr.rows) if line in text(scr).split("\n")[y]][0]
        self.assertTrue(at[1] <= row < at[1] + 16)            # beside the logo
        self.assertGreater(text(scr).split("\n")[row].index(line), at[0] + 32)
        self.assertNotIn("ℹ", text(scr))                       # the logo replaces the icon

    def test_an_80_by_24_screen_shows_the_16_pixel_logo(self):
        app = App(cols=80, rows=24, system_menu=True)
        scr, _ = open_box(app, app.about, ["ENTER"])
        self.assertIsNotNone(find_logo(scr, "ConsoleUI", 16))
        self.assertIsNone(find_logo(scr, "ConsoleUI", 32))

    def test_wide_but_short_screen_keeps_the_small_logo(self):
        app = App(cols=160, rows=29, system_menu=True)
        scr, _ = open_box(app, app.about, ["ENTER"])
        self.assertEqual(any_logo(scr), ("ConsoleUI", 16))

    def test_a_tiny_screen_shows_no_logo(self):
        app = App(cols=40, rows=12, system_menu=True)
        scr, _ = open_box(app, app.about, ["ENTER"])
        self.assertIsNone(any_logo(scr))
        self.assertIn("ℹ", text(scr))                          # the box as before
        import console_ui
        self.assertIn("console_ui v%s" % console_ui.__version__, text(scr))

    def test_no_logo_when_logo_is_none(self):
        app = App(cols=120, rows=36, system_menu=True)
        app.LOGO = None
        scr, _ = open_box(app, app.about, ["ENTER"])
        self.assertIsNone(any_logo(scr))
        self.assertIn("ℹ", text(scr))

    def test_enter_and_escape_close_it(self):
        for key in ("ENTER", "ESCAPE", " "):
            with self.subTest(key=key):
                app = App(cols=120, rows=36, system_menu=True)
                _scr, shown = open_box(app, app.about, [key])
                self.assertEqual(shown, 1)

    def test_about_lines_of_a_subclass(self):
        class Mine(App):
            LOGO = "CONMUX"

            def about_lines(self):
                return ["Mine 1.0", "second line"]

        app = Mine(cols=100, rows=30, system_menu=True)
        scr, _ = open_box(app, app.about, ["ENTER"])
        self.assertIsNotNone(find_logo(scr, "CONMUX", 32))
        self.assertIn("Mine 1.0", text(scr))
        self.assertIn("second line", text(scr))


class MessageBoxTests(unittest.TestCase):
    def test_message_box_shows_no_logo(self):
        app = App(cols=120, rows=36, system_menu=True)
        scr, _ = open_box(app, lambda: app.message_box("info", "About", ["one line"]),
                          ["ENTER"])
        self.assertIsNone(any_logo(scr))
        rows = text(scr).split("\n")
        y = [i for i, r in enumerate(rows) if "one line" in r][0]
        # the geometry of before: the icon two cells in, the text four, the
        # box max(title + 8, longest line + 6 + 1, 24) wide, lines + 5 high
        x0 = rows[y].index("ℹ") - 2
        self.assertEqual(rows[y].index("one line"), x0 + 5)
        self.assertEqual(rows[y - 2][x0], "┌")
        self.assertEqual(rows[y - 2][x0 + 23], "┐")
        self.assertEqual(rows[y + 3][x0], "└")

    def test_the_old_parameters_keep_their_places(self):
        params = list(inspect.signature(dialogs.buttons_box).parameters.values())
        self.assertEqual([p.name for p in params[:13]],
                         ["app", "title", "lines", "buttons", "default", "icon", "role",
                          "hotkeys", "escape", "pad", "min_w", "fill", "logo"])
        self.assertIs(params[12].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIsNone(params[12].default)
        self.assertEqual(list(inspect.signature(App.message_box).parameters),
                         ["self", "kind", "title", "lines", "buttons"])


if __name__ == "__main__":
    unittest.main()
