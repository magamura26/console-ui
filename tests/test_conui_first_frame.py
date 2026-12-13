"""
The first frame of ``App.run()`` paints every cell, whatever was painted
before: ``run()`` enters the alternate screen, which is blank, so a frame
drawn earlier (``repaint()`` before ``run()``, a ``run()`` that ended) is
not what the terminal shows.
"""
import asyncio
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App, i18n  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui.widgets import Button, Label, TextInput  # noqa: E402

SHOW = "\x1b[?25h"


def build(focus_field=False):
    tp = PipeTransport(60, 16)
    app = App(cols=60, rows=16, transport=tp)
    app.tick_interval = 0.01
    app.intro, app.intro_fade = None, False
    app.screen.color_mode = "truecolor"
    app.screen.wire = None
    app.add(Label(2, 2, "caption here"))
    field = TextInput(2, 4, w=12, value="abc")
    app.add(field)
    app.add(Button(2, 7, "Go"))
    if focus_field:
        app._focus_widget(field)
    return app, tp


def run_one_tick(app, tp):
    """``run()`` until the first tick; what it wrote."""
    tp.clear()
    app.on_tick = app.quit
    app.run()
    del app.on_tick
    return tp.text()


class FirstFrame(unittest.TestCase):
    def setUp(self):
        self._lang = i18n.lang
        i18n.set("en")
        self.addCleanup(i18n.set, self._lang)

    def test_run_after_repaint_paints_everything(self):
        plain, tp0 = build()
        want = run_one_tick(plain, tp0)
        self.assertIn("caption here", want)
        app, tp = build()
        app.repaint()                       # e.g. a page shown before run()
        self.assertIn("caption here", tp.text())
        got = run_one_tick(app, tp)
        self.assertEqual(got, want)

    def test_run_after_repaint_shows_the_cursor_again(self):
        plain, tp0 = build(True)
        want = run_one_tick(plain, tp0)
        self.assertIn(SHOW, want)
        app, tp = build(True)
        app.repaint()
        self.assertEqual(run_one_tick(app, tp), want)

    def test_a_second_run_paints_everything(self):
        app, tp = build()
        first = run_one_tick(app, tp)
        self.assertIn("caption here", first)
        second = run_one_tick(app, tp)
        self.assertEqual(second, first)

    def test_run_async_after_repaint_paints_everything(self):
        plain, tp0 = build()
        want = run_one_tick(plain, tp0)
        app, tp = build()
        app.repaint()
        tp.clear()
        app.on_tick = app.quit
        asyncio.run(app.run_async())
        self.assertEqual(tp.text(), want)

    def test_the_switch_keeps_the_earlier_frame_state(self):
        app, tp = build()
        app.run_paints_all = False
        app.repaint()
        self.assertNotIn("caption here", run_one_tick(app, tp))

    def test_repaint_outside_run_still_sends_only_what_changed(self):
        app, tp = build()
        app.repaint()
        tp.clear()
        app.repaint()
        self.assertEqual(tp.text(), "")


if __name__ == "__main__":
    unittest.main()
