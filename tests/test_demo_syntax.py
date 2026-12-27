"""
The syntax page: it builds, and draws one frame per language at 120x40 on a
dark and on a light theme with coloured code in the editor; picking a
language swaps the sample and keeps what was typed in the one left; the
status line names the language, the lines and the tokenizer; the Markdown
fences are coloured; the three string tables build the page.

Headless: nothing reaches a terminal.
"""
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

import demo  # noqa: E402
from console_ui import i18n, syntax  # noqa: E402
from console_ui.screen import resolve_color  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.features import _syntax_samples as samples  # noqa: E402
from demo.features.syntax import DEFAULT, engine_name  # noqa: E402

SIZE = (120, 40)
THEMES = ("syard", "github-light")


def _build(theme="syard", size=SIZE):
    app = demo.build(size[0], size[1], static=True, page="syntax")
    app.set_theme(theme)
    return app, app.pm.current, Harness(app, size=size)


def _fgs(frame, rect):
    """The foreground values of the cells of ``rect`` that hold a glyph."""
    x, y, w, h = rect
    out = set()
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            ch, fg, _bg, _at = frame.cell(xx, yy)
            if ch.strip():
                out.add(fg)
    return out


def _rect(widget):
    return widget.x, widget.y, widget.w, widget.h


class SyntaxPageTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def test_the_page_opens_on_python_with_numbers_and_a_highlighter(self):
        app, page, h = _build()
        h.frame()
        self.assertEqual(page.state["lang"], DEFAULT)
        self.assertTrue(page.editor.line_numbers)
        self.assertIsNotNone(page.editor.highlighter)
        self.assertEqual(page.editor.text, samples.sample("python"))
        self.assertEqual(list(page.names), list(syntax.languages()))

    def test_every_shipped_language_has_a_sample(self):
        for name in syntax.languages():
            with self.subTest(language=name):
                self.assertIn(name, samples.SAMPLES)
                self.assertGreater(len(samples.sample(name).split("\n")), 3)

    def test_one_frame_per_language_on_two_themes_with_colour(self):
        for theme in THEMES:
            app, page, h = _build(theme)
            h.frame()
            for i, name in enumerate(page.names):
                with self.subTest(theme=theme, language=name):
                    page.langs.sel = i
                    page._pick(i, app)
                    coloured = h.frame()
                    self.assertEqual(page.state["lang"], name)
                    rect = _rect(page.editor)
                    shown = _fgs(coloured, rect)
                    page.editor.highlighter = None
                    plain = _fgs(h.frame(), rect)
                    # with a highlighter some glyph has a colour the plain text lacks
                    self.assertTrue(shown - plain, (name, shown, plain))
                    self.assertGreater(len(shown), len(plain))
                    page.editor.highlighter = syntax.Highlighter(name, app=app)

    def test_picking_a_language_shows_its_sample_and_keeps_the_edit(self):
        app, page, h = _build()
        h.frame()
        page.editor.set_text("x = 1\nprint(x)")
        page._edited(page.editor.text, app)
        names = list(page.names)
        page._pick(names.index("rust"), app)
        self.assertEqual(page.editor.text, samples.sample("rust"))
        page._pick(names.index("python"), app)
        self.assertEqual(page.editor.text, "x = 1\nprint(x)")

    def test_typing_updates_the_line_count_in_the_status(self):
        app, page, h = _build()
        h.frame()
        n = len(page.editor.lines)
        page.editor.set_text(page.editor.text + "\nprint(1)")
        page._edited(page.editor.text, app)
        text = h.frame().text()
        self.assertIn("python", text)
        self.assertIn("%d lines" % (n + 1), text)
        page.editor.set_text("one")
        page._edited("one", app)
        self.assertIn("1 line ", h.frame().text())

    def test_the_status_names_the_tokenizer(self):
        app, page, h = _build()
        text = h.frame().text()
        self.assertIn(engine_name().capitalize(), text)

    def test_fenced_code_in_markdown_is_coloured(self):
        app, page, h = _build()
        frame = h.frame()
        fgs = _fgs(frame, _rect(page.md))
        self.assertGreater(len(fgs), 3)
        # the python fence's `def` sits in the text; its colour is not the prose colour
        y = next(yy for yy in range(frame.rows) if "def greet" in frame.row(yy))
        x = frame.row(y).index("def greet")
        prose_y = next(yy for yy in range(frame.rows) if "Python:" in frame.row(yy))
        self.assertNotEqual(frame.cell(x, y)[1], frame.cell(frame.row(prose_y).index("Python:"),
                                                              prose_y)[1])

    def test_the_page_follows_a_theme_switch(self):
        app, page, h = _build("syard")
        h.frame()
        rect = _rect(page.editor)
        role = syntax.style_for(app.palette, "syn.keyword")[0]
        dark = resolve_color(app.palette, role)
        app.set_theme("github-light")
        light = resolve_color(app.palette, syntax.style_for(app.palette, "syn.keyword")[0])
        # a cell holds the role, the palette turns it into this theme's colour
        self.assertNotEqual(dark, light)
        self.assertGreater(len(_fgs(h.frame(), rect)), 2)

    def test_the_page_builds_in_every_language_of_the_demo(self):
        for code in ("en", "hu", "de", "es", "fr"):
            with self.subTest(language=code):
                i18n.reset()
                i18n.set(code)
                app, page, h = _build()
                self.assertIn(i18n.t("demo.syntax.hint")[:12], h.frame().text())
        i18n.reset()

    def test_a_small_terminal_shows_the_size_card(self):
        app, page, h = _build(size=(50, 14))
        self.assertTrue(page.guarded)
        h.frame()

    def test_a_wide_terminal_puts_the_markdown_beside_the_editor(self):
        app, page, h = _build(size=(140, 40))
        h.frame()
        self.assertEqual(page.md.y, page.editor.y)
        self.assertGreater(page.md.x, page.editor.x)


if __name__ == "__main__":
    unittest.main()
